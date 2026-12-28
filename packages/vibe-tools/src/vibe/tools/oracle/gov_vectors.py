"""Proposals and votes through the 11.2.4 ledger's ``applyTx``, frozen as vectors.

Module m7.4.12. The devnet-conway snapshot (tests/conformance/vectors/ledger/devnet-conway/,
tip slot 1349, epoch 2) is edited into a set-up state once per protocol version (9.0,
the Conway bootstrap phase, 10.0 and 11.0): a governance-action lifetime of 6 epochs;
two registered accounts (``s1``, ``s2``); the DRep ``d1``; the pool ``p1``; a committee
of ``c1``, ``c2`` and ``c4`` (threshold 1/2) whose hot keys are ``h1`` and ``h2`` (``c4``
resigned), plus ``h3`` authorized by the non-member ``c3``; a constitution whose
guardrails script is the native script ``RequireAllOf []``; and eight active proposals
``G0``-``G7`` (see :data:`SEEDS`; ``G1`` is expired, ``G0`` carries a ``d1`` vote). The
ledger oracle loads the edited snapshot, ticks it to the mempool's slot (the slot after
the tip, still epoch 2) and applies each case's transaction to that ticked state,
independently (``applyTx``, ``WhetherToIntervene = Intervene``).

Each case is one transaction holding the case's proposal and voting procedures and no
certificates, balanced (the inputs pay the fee, the change and the proposals' deposits,
``conwayProposalsDeposits``: the parameter's deposit per proposal) and signed by every key it names, with the native script of
every guardrails hash a proposal carries (UTXOW needs it for the proposing purpose), so
the only failures are GOV's, plus MEMPOOL's own unelected-committee check before PV 11
(Conway Rules/Mempool.hs:126-140). The procedures are hand-encoded here (Conway
``EncCBOR`` of ``ProposalProcedure`` and ``VotingProcedures``), and the offline test
also decodes them back with M7.1.9's decoders.

Frozen per protocol version under tests/conformance/vectors/ledger/gov/pv<N>/:
``pre.nes.cbor`` (the ticked state's ``NewEpochState``) and ``cases.jsonl`` (per case: the
spec, the transaction, the verdict, the ``ApplyTxErr`` CBOR, and for an accepted case
the post state's ``Proposals`` bytes). The offline test
tests/conformance/test_gov_matches_haskell.py runs vibe's GOV on ``pre`` and must give
the same verdict, the same failures as bytes in the same order, and the same
``Proposals`` bytes. One case at PV 11 (``a20``, a hard fork to major 13) is refused
while decoding (``decodeProtVer``, BaseTypes.hs:254-264): no rule runs, and the test
checks that M7.1.9's decoder refuses it too.

Usage (needs the oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.gov_vectors --run     # compute and freeze
    python -m vibe.tools.oracle.gov_vectors --check   # recompute, compare bytes
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses as dc
import functools
import hashlib
import json
import shutil
import sys
import tempfile
import zlib
from collections.abc import Callable, Iterator, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

REPO = Path(__file__).resolve().parents[6]
LEDGER = REPO / "tests/conformance/vectors/ledger"
FIXTURE = LEDGER / "devnet-conway"
VECTORS = LEDGER / "gov"
META = VECTORS / "meta.json"
PVS = (9, 10, 11)

E = 2  # the epoch of the ticked state (slot 1350)
LIFETIME = 6
GOV_DEPOSIT = 1_000_000  # the devnet's govActionDeposit, unchanged
KEY_DEPOSIT = 400_000
POOL_DEPOSIT = 500_000_000
DREP_DEPOSIT = 1_000_000
FEE = 1_000_000
FUNDS = 1_000_000_000_000
FUND_TXID = b"\xf1" * 32
SEED_TXID = b"\xa0" * 32

#: ``RequireAllOf []`` and ``RequireMOf 0 []``: native scripts that always succeed, the
#: constitution's guardrails script and a wrong one (Allegra Scripts.hs ``Timelock``
#: CBOR: ``[1, []]`` and ``[3, 0, []]``).
GUARD_SCRIPT = bytes.fromhex("8201" + "80")
WRONG_SCRIPT = bytes.fromhex("830300" + "80")


# -- keys, credentials, scripts -----------------------------------------------------------


def seed(name: str) -> bytes:
    return hashlib.blake2b(b"vibe-m7.4.12/" + name.encode(), digest_size=32).digest()


def vkey(name: str) -> bytes:
    from vibe.cardano.crypto.dsign import ed25519_derive_vk, gen_key_dsign

    return bytes(ed25519_derive_vk(gen_key_dsign(seed(name))))


def sign(name: str, msg: bytes) -> bytes:
    from vibe.cardano.crypto.dsign import ed25519_sign, gen_key_dsign

    return bytes(ed25519_sign(gen_key_dsign(seed(name)), msg))


def kh(name: str) -> Any:
    """The key hash of ``name``'s verification key (``hashKey``, Blake2b-224)."""
    from vibe.cardano.core_types import KeyHash

    return KeyHash(hashlib.blake2b(vkey(name), digest_size=28).digest())


def cred(name: str) -> Any:
    try:  # the lean core types (M7.1.4b)
        from vibe.cardano.ledger.core.credential import key_hash_obj  # type: ignore[attr-defined]

        return key_hash_obj(bytes(kh(name)))
    except ImportError:
        from vibe.cardano.ledger.core.credential import key_hash_obj

        return key_hash_obj(kh(name))


def native_script_hash(script: bytes) -> Any:
    """``hashScript`` of a ``Timelock``: Blake2b-224 of the tag 0 then the script bytes."""
    from vibe.cardano.core_types import ScriptHash

    return ScriptHash(hashlib.blake2b(b"\x00" + script, digest_size=28).digest())


GUARD = native_script_hash(GUARD_SCRIPT)
WRONG = native_script_hash(WRONG_SCRIPT)


def account(name: str, network: int = 0) -> Any:
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.base_types import Network

    return AccountAddress(Network(network), AccountId(cred(name)))


@contextlib.contextmanager
def account_address_codec() -> Iterator[None]:
    """Lend the account-address bytes while M7.1.4b's port is not on the branch.

    ``serialise_account_address`` (Address.hs:146-148, ``putAccountAddress`` :306-316:
    header ``0b111s000n``, then the 28-byte hash) is a stub until M7.1.4b lands; the
    governance encoders (``_wire.enc_account_address``) call it. Inside the block the
    stub is replaced and restored afterwards; with the port present nothing changes.
    """
    from vibe.cardano.ledger.core import address
    from vibe.cardano.ledger.core.state_codec import cred_ord

    stub = address.serialise_account_address
    try:
        stub(account("probe"))
        yield
        return
    except NotImplementedError:
        pass

    def serialise_account_address(a: Any) -> bytes:
        is_key, h = cred_ord(a.account_id.credential)
        return bytes([0xE0 | (0x10 if is_key == 0 else 0) | (int(a.network_id) & 1)]) + bytes(h)

    address.serialise_account_address = serialise_account_address  # type: ignore[assignment]
    try:
        yield
    finally:
        address.serialise_account_address = stub  # type: ignore[assignment]


def _with_account_address_codec(fn: F) -> F:
    @functools.wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        with account_address_codec():
            return fn(*args, **kwargs)

    return wrapped  # type: ignore[return-value]


# -- the set-up governance state ----------------------------------------------------------


def anchor(tag: str) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor

    return Anchor(f"https://vibe.example/{tag}", hashlib.blake2b(tag.encode()).digest()[:32])


def gaid(spec: str) -> Any:
    """``"G3"`` is a seeded action; ``"G3:99"`` an id of the seeds' transaction that does
    not exist (``GovActionIx`` 99).
    """
    from vibe.cardano.core_types import TxId
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovActionId

    ix = int(spec.split(":")[1]) if ":" in spec else int(spec[1:])
    return GovActionId(TxId(SEED_TXID), ix)  # type: ignore[arg-type]


def _prev(spec: str | None) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import GovPurposeId

    return None if spec is None else GovPurposeId(gaid(spec))


def _policy(spec: str | None) -> Any:
    return {None: None, "guard": GUARD, "wrong": WRONG}[spec]


def _ppu(fields: dict[str, int]) -> Any:
    from vibe.cardano.ledger.core.base_types import EpochInterval
    from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
    from vibe.cardano.ledger.eras.conway.pparams import PParamsUpdate

    conv = {
        "fee_per_byte": ("cpp_tx_fee_per_byte", lambda v: CoinPerByte(CompactCoin(v))),
        "key_deposit": ("cpp_key_deposit", CompactCoin),
        "max_tx_size": ("cpp_max_tx_size", int),
        "coins_per_utxo_byte": (
            "cpp_coins_per_u_tx_o_byte",
            lambda v: CoinPerByte(CompactCoin(v)),
        ),
        "n_opt": ("cpp_n_opt", int),
        "committee_min_size": ("cpp_committee_min_size", int),
        # The rest of ppuWellFormed's fields (PParams.hs:935-963).
        "max_b_b_size": ("cpp_max_b_b_size", int),
        "max_b_h_size": ("cpp_max_b_h_size", int),
        "max_val_size": ("cpp_max_val_size", int),
        "collateral_percentage": ("cpp_collateral_percentage", int),
        "committee_max_term_length": ("cpp_committee_max_term_length", EpochInterval),
        "gov_action_lifetime": ("cpp_gov_action_lifetime", EpochInterval),
        "pool_deposit": ("cpp_pool_deposit", CompactCoin),
        "gov_action_deposit": ("cpp_gov_action_deposit", CompactCoin),
        "d_rep_deposit": ("cpp_d_rep_deposit", CompactCoin),
    }
    return PParamsUpdate(**{conv[k][0]: conv[k][1](v) for k, v in fields.items()})


def gov_action(spec: Sequence[Any], pv: int) -> Any:
    """The typed ``GovAction`` of an action spec (see :data:`CASES`)."""
    from vibe.cardano.ledger.core.base_types import ProtVer, UnitInterval
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        Constitution,
        HardForkInitiation,
        InfoAction,
        NewConstitution,
        NoConfidence,
        ParameterChange,
        TreasuryWithdrawals,
        UpdateCommittee,
    )

    match spec[0]:
        case "info":
            return InfoAction()
        case "nc":
            return NoConfidence(_prev(spec[1]))
        case "uc":
            u = UnitInterval.bound_rational(Fraction(spec[4][0], spec[4][1]))
            return UpdateCommittee(
                _prev(spec[1]),
                frozenset(cred(n) for n in spec[2]),
                {cred(n): ep for n, ep in spec[3].items()},
                u,  # type: ignore[arg-type]
            )
        case "const":
            return NewConstitution(
                _prev(spec[1]), Constitution(anchor("constitution"), _policy(spec[2]))
            )
        case "hf":
            return HardForkInitiation(_prev(spec[1]), ProtVer(pv + spec[2], spec[3]))
        case "pc":
            return ParameterChange(_prev(spec[1]), _ppu(spec[2]), _policy(spec[3]))
        case "tw":
            return TreasuryWithdrawals(
                {account(n, net): amt for n, net, amt in spec[1]}, _policy(spec[2])
            )
    raise ValueError(spec)


def proposal(spec: dict[str, Any], pv: int) -> Any:
    """The typed ``ProposalProcedure`` of a proposal spec: ``{"a": action, "dep": deposit,
    "ret": [name, network]}`` (defaults: the parameter's deposit, ``s1`` on Testnet).
    """
    from vibe.cardano.ledger.eras.conway.governance.procedures import ProposalProcedure

    ret = spec.get("ret", ["s1", 0])
    # ``pProcDeposit`` is an ``int``, as the procedures module holds every ``Coin``
    # and as its decoder gives it back.
    return ProposalProcedure(
        spec.get("dep", GOV_DEPOSIT),
        account(ret[0], ret[1]),
        gov_action(spec["a"], pv),
        anchor("proposal"),
    )


def voter(spec: Sequence[str]) -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        CommitteeVoter,
        DRepVoter,
        StakePoolVoter,
    )

    kind, name = spec
    if kind == "cc":
        return CommitteeVoter(cred(name))
    if kind == "drep":
        return DRepVoter(cred(name))
    return StakePoolVoter(kh(name))


def voting_procedures(votes: Sequence[Sequence[Any]]) -> Any:
    """``[[voter, action id, vote], ...]`` as ``VotingProcedures`` (no anchors)."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        Vote,
        VotingProcedure,
        VotingProcedures,
    )

    out: dict[Any, dict[Any, Any]] = {}
    for v, g, vote in votes:
        out.setdefault(voter(v), {})[gaid(g)] = VotingProcedure(Vote(vote), None)
    return VotingProcedures(out)


#: The seeded proposals ``G0``-``G7`` of the seeds' transaction, in this order: action
#: spec, proposed-in epoch, expires-after epoch.
SEEDS: list[tuple[list[Any], int, int]] = [
    (["info"], E, E + LIFETIME),  # G0, with a d1 vote
    (["info"], 0, 1),  # G1, expired
    (["uc", None, [], {"x9": 50}, [1, 2]], E, E + LIFETIME),  # G2
    (["const", None, "guard"], E, E + LIFETIME),  # G3
    (["tw", [["s2", 0, 1000]], "guard"], E, E + LIFETIME),  # G4
    (["pc", None, {"key_deposit": 500_000}, "guard"], E, E + LIFETIME),  # G5 (no SPO group)
    (["hf", None, 0, 1], E, E + LIFETIME),  # G6: (pv, 1)
    (["pc", "G5", {"fee_per_byte": 50}, "guard"], E, E + LIFETIME),  # G7 (security group)
]


def seeded_proposals(pv: int) -> Any:
    """The seeded ``Proposals`` (``mkProposals`` with no enacted roots)."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import Vote
    from vibe.cardano.ledger.eras.conway.governance.proposals import (
        GovActionState,
        GovRelation,
        mk_proposals,
    )

    gass = []
    for ix, (spec, proposed, expires) in enumerate(SEEDS):
        drep_votes = {cred("d1"): Vote.VOTE_NO} if ix == 0 else {}
        gass.append(
            GovActionState(
                gaid(f"G{ix}"), {}, drep_votes, {}, proposal({"a": spec}, pv), proposed, expires
            )
        )
    return mk_proposals(GovRelation(None, None, None, None), gass)


def committee() -> Any:
    from vibe.cardano.ledger.core.base_types import UnitInterval
    from vibe.cardano.ledger.eras.conway.governance.state import Committee

    u = UnitInterval.bound_rational(Fraction(1, 2))
    return Committee({cred("c1"): 100, cred("c2"): 100, cred("c4"): 100}, u)  # type: ignore[arg-type]


def committee_state() -> Any:
    from vibe.cardano.ledger.core.state.cert_state import (
        CommitteeHotCredential,
        CommitteeMemberResigned,
        CommitteeState,
    )

    return CommitteeState(
        {
            cred("c1"): CommitteeHotCredential(cred("h1")),
            cred("c2"): CommitteeHotCredential(cred("h2")),
            cred("c3"): CommitteeHotCredential(cred("h3")),
            cred("c4"): CommitteeMemberResigned(None),
        }
    )


def constitution() -> Any:
    from vibe.cardano.ledger.eras.conway.governance.procedures import Constitution

    return Constitution(anchor("constitution-0"), GUARD)


@_with_account_address_codec
def gov_fields(pv: int) -> dict[int, bytes]:
    """The ``ConwayGovState`` fields this module sets (Governance.hs:341-356):
    0 proposals, 1 committee (``StrictMaybe``), 2 constitution.
    """
    from vibe.cardano.ledger.eras.conway.governance import _wire
    from vibe.cardano.ledger.eras.conway.governance.proposals import encode_proposals
    from vibe.cardano.ledger.eras.conway.governance.state import encode_committee

    return {
        0: encode_proposals(seeded_proposals(pv)),
        1: _wire.enc_strict_maybe(committee(), encode_committee),
        2: _wire.enc_constitution(constitution()),
    }


def split_gov_state(raw: bytes) -> list[bytes]:
    """The seven field slices of a ``ConwayGovState`` record (``encodeListLen 7``)."""
    from vibe.cardano.binary.decoder import VersionedDecoder

    if raw[:1] != b"\x87":
        raise ValueError("ConwayGovState is a 7-field record")
    d = VersionedDecoder(raw, 11)
    d.decode_list_len()
    fields = [d.with_slice(lambda d: d.skip_term())[1] for _ in range(7)]
    if b"\x87" + b"".join(fields) != raw:
        raise ValueError("ConwayGovState does not split into its fields")
    return fields


def gov_state_slice(nes_cbor: bytes) -> bytes:
    """The ``ConwayGovState`` bytes inside a ``NewEpochState``: ``nesEs`` (field 3), its
    ``esLState`` (field 1), its ``lsUTxOState`` (field 1), its ``utxosGovState`` (field 3)
    (Shelley LedgerState/Types.hs ``EncCBOR`` of each record).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(nes_cbor, 11)
    d.decode_list_len()
    for _ in range(3):
        d.skip_term()
    d.decode_list_len()
    d.skip_term()  # esChainAccountState
    d.decode_list_len()
    d.skip_term()  # lsCertState
    d.decode_list_len()
    for _ in range(3):  # utxo, deposited, fees
        d.skip_term()
    return d.with_slice(lambda d: d.skip_term())[1]


def proposals_slice(nes_cbor: bytes) -> bytes:
    return split_gov_state(gov_state_slice(nes_cbor))[0]


def _pool_params(name: str) -> Any:
    from vibe.cardano.core_types import VRFVerKeyHash
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.base_types import Network, UnitInterval
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams

    return StakePoolParams(
        spp_id=kh(name),
        spp_vrf=VRFVerKeyHash(hashlib.blake2b(b"vrf/" + name.encode()).digest()[:32]),
        spp_bls_key=None,
        spp_pledge=Coin(0),
        spp_cost=Coin(170_000_000),
        spp_margin=UnitInterval.bound_rational(Fraction(1, 20)),  # type: ignore[arg-type]
        spp_account_address=AccountAddress(Network.TESTNET, AccountId(cred("s1"))),
        spp_owners=frozenset(),
        spp_relays=(),
        spp_metadata=None,
    )


def setup_nes(nes: Any, pv: int) -> Any:
    """The set-up ``NewEpochState`` (see the module doc)."""
    from vibe.cardano.ledger.core.base_types import EpochInterval, ProtVer, unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
    from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState

    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    pp = dc.replace(
        cur_pparams_epoch_state(es),
        cpp_protocol_version=ProtVer(pv, 0),
        cpp_key_deposit=CompactCoin(KEY_DEPOSIT),
        cpp_gov_action_lifetime=EpochInterval(LIFETIME),
        cpp_gov_action_deposit=CompactCoin(GOV_DEPOSIT),
    )
    pp_bytes = pp.to_cbor()
    if ConwayPParams.from_cbor(pp_bytes, 11) != pp:
        raise ValueError("ConwayPParams does not round-trip")
    gov = us.utxos_gov_state
    if not isinstance(gov, UndecodedGovState):
        raise TypeError(type(gov).__name__)
    fields = split_gov_state(gov.raw)
    for i, b in gov_fields(pv).items():
        fields[i] = b
    fields[3] = pp_bytes
    gov2 = dc.replace(gov, raw=b"\x87" + b"".join(fields))

    cs = ls.ls_cert_state
    accounts = cs.dstate.ds_accounts.with_delta(
        {
            cred(n): ConwayAccountState(CompactCoin(0), CompactCoin(KEY_DEPOSIT), None, None)
            for n in ("s1", "s2")
        }
    )
    pools = dict(cs.pstate.ps_stake_pools)
    pools[kh("p1")] = mk_stake_pool_state(
        0, CompactCoin(POOL_DEPOSIT), frozenset(), _pool_params("p1")
    )
    pools = {k: pools[k] for k in sorted(pools, key=bytes)}
    vrfs = dict(cs.pstate.ps_vrf_key_hashes)
    if pv >= 11:  # oldPopulateVRFKeyHashes on entering PV 11 (Conway Rules/HardFork.hs:104-115)
        counts: dict[Any, int] = {}
        for s in pools.values():
            counts[s.sps_vrf] = counts.get(s.sps_vrf, 0) + 1
        for p in cs.pstate.ps_future_stake_pool_params.values():
            counts[p.spp_vrf] = counts.get(p.spp_vrf, 0) + 1
        vrfs = {
            k: unsafe_non_zero(n) for k, n in sorted(counts.items(), key=lambda kv: bytes(kv[0]))
        }
    ps2 = dc.replace(cs.pstate, ps_stake_pools=pools, ps_vrf_key_hashes=vrfs)
    dreps = cs.vstate.vs_dreps.copy()
    dreps.apply_delta({cred("d1"): DRepState(100, None, CompactCoin(DREP_DEPOSIT), frozenset())})
    vs2 = dc.replace(cs.vstate, vs_dreps=dreps, vs_committee_state=committee_state())
    cs2 = dc.replace(
        cs,
        conway_cert_d_state=dc.replace(cs.dstate, ds_accounts=accounts),
        conway_cert_p_state=ps2,
        conway_cert_v_state=vs2,
    )
    added = 2 * KEY_DEPOSIT + POOL_DEPOSIT + DREP_DEPOSIT + len(SEEDS) * GOV_DEPOSIT
    us2 = dc.replace(us, utxos_gov_state=gov2, utxos_deposited=us.utxos_deposited + Coin(added))
    ls2 = dc.replace(ls, ls_cert_state=cs2, ls_utxo_state=us2)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=ls2))


def pay_address() -> bytes:
    """An enterprise testnet address of the ``pay`` key (header 0x60)."""
    return b"\x60" + bytes(kh("pay"))


def write_setup_snapshot(src: Path, dst: Path, pv: int) -> Path:
    """``src``'s snapshot with the set-up state and the funding output."""
    from vibe.cardano.consensus.ledger.tables import InMemoryUTxOTables, iter_tables
    from vibe.cardano.consensus.shelley.snapshot_codec import (
        decode_snapshot_state,
        decode_snapshot_tables,
        encode_snapshot_state,
        encode_snapshot_tables,
    )
    from vibe.cardano.core_types import TxId, TxIn
    from vibe.cardano.ledger.core.tx_out import mk_tx_out

    data = (src / "state").read_bytes()
    st = decode_snapshot_state(data)
    if encode_snapshot_state(st) != data:
        raise ValueError(f"{src.name}: the state file does not round-trip")
    cur = st.ledger_state.current
    sls = cur.current_state
    sls2 = dc.replace(sls, shelley_ledger_state=setup_nes(sls.shelley_ledger_state, pv))
    ledger = dc.replace(st.ledger_state, current=dc.replace(cur, current_state=sls2))
    new = encode_snapshot_state(dc.replace(st, ledger_state=ledger))
    tdata = (src / "tables").read_bytes()
    tables = decode_snapshot_tables(st.ledger_state, tdata)
    if encode_snapshot_tables(st.ledger_state, tables) != tdata:
        raise ValueError(f"{src.name}: the tables file does not round-trip")
    entries = dict(iter_tables(tables))
    entries[TxIn(TxId(FUND_TXID), 0)] = mk_tx_out(pay_address(), FUNDS)  # type: ignore[arg-type]
    tnew = encode_snapshot_tables(ledger, InMemoryUTxOTables(entries))
    out = dst / src.name
    out.mkdir(parents=True)
    (out / "state").write_bytes(new)
    (out / "tables").write_bytes(tnew)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(new)}{zlib.crc32(tnew)}".encode())
    (out / "meta").write_text(json.dumps(meta))
    return out


# -- the transaction ----------------------------------------------------------------------


def signal(case: dict[str, Any], pv: int) -> tuple[list[Any], Any]:
    """The case's typed proposals (in order) and voting procedures."""
    return [proposal(p, pv) for p in case.get("props", [])], voting_procedures(
        case.get("votes", [])
    )


def _signers(case: dict[str, Any]) -> list[str]:
    names = {"pay"}
    for (_kind, name), _g, _v in case.get("votes", []):
        names.add(name)
    return sorted(names)


def _scripts(props: Sequence[Any]) -> list[bytes]:
    """The native scripts of the proposals' guardrails hashes (the proposing purposes)."""
    from vibe.cardano.ledger.eras.conway.governance.procedures import (
        ParameterChange,
        TreasuryWithdrawals,
    )

    hashes = {
        p.gov_action.guardrails_script_hash
        for p in props
        if isinstance(p.gov_action, ParameterChange | TreasuryWithdrawals)
    }
    return [s for h, s in ((GUARD, GUARD_SCRIPT), (WRONG, WRONG_SCRIPT)) if h in hashes]


@_with_account_address_codec
def tx_body(case: dict[str, Any], pv: int) -> bytes:
    """``[inputs, outputs, fee, 19: votes, 20: proposals]`` spending the funding output
    (Conway TxBody.hs:600-616; field 20 is an ``OSet``: tag 258 then the list).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.eras.conway.governance import _wire

    props, vps = signal(case, pv)
    # ``conwayProposalsDeposits``: the parameter's deposit per proposal, whatever each
    # proposal says (Conway TxBody.hs:382-390).
    change = FUNDS - FEE - GOV_DEPOSIT * len(props)
    n = 3 + (1 if vps.procedures else 0) + (1 if props else 0)
    b = Encoder(Version(11))
    b.encode_map_len(n)
    (
        b.encode_word(0),
        b.encode_tag(258),
        b.encode_list_len(1),
        b.encode_list_len(2),
        b.encode_bytes(FUND_TXID),
        b.encode_word(0),
    )
    (
        b.encode_word(1),
        b.encode_list_len(1),
        b.encode_list_len(2),
        b.encode_bytes(pay_address()),
        b.encode_word(change),
    )
    b.encode_word(2), b.encode_word(FEE)
    if vps.procedures:
        b.encode_word(19), b.encode_pre_encoded(_wire.enc_voting_procedures(vps))
    if props:
        b.encode_word(20), b.encode_tag(258), b.encode_list_len(len(props))
        for p in props:
            b.encode_pre_encoded(_wire.enc_proposal_procedure(p))
    return b.result()


def build_tx(case: dict[str, Any], pv: int) -> bytes:
    """``[body, {0: vkey witnesses, 1: native scripts}, true, null]``."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    body = tx_body(case, pv)
    txid = hashlib.blake2b(body, digest_size=32).digest()
    names = _signers(case)
    scripts = _scripts(signal(case, pv)[0])
    t = Encoder(Version(11))
    t.encode_list_len(4)
    t.encode_pre_encoded(body)
    t.encode_map_len(2 if scripts else 1)
    t.encode_word(0), t.encode_tag(258), t.encode_list_len(len(names))
    for n in names:
        t.encode_list_len(2), t.encode_bytes(vkey(n)), t.encode_bytes(sign(n, txid))
    if scripts:
        t.encode_word(1), t.encode_tag(258), t.encode_list_len(len(scripts))
        for s in scripts:
            t.encode_pre_encoded(s)
    t.encode_bool(True), t.encode_null()
    return t.result()


def tx_id(case: dict[str, Any], pv: int) -> Any:
    from vibe.cardano.core_types import TxId

    return TxId(hashlib.blake2b(tx_body(case, pv), digest_size=32).digest())  # type: ignore[arg-type]


# -- the cases ----------------------------------------------------------------------------
#
# A case is ``{"props": [proposal spec, ...], "votes": [[voter, action id, vote], ...]}``.
# Action specs: ["info"] ["nc", prev] ["uc", prev, [removed], {added: epoch}, [n, d]]
# ["const", prev, policy] ["hf", prev, major offset from the PV, minor]
# ["pc", prev, {field: value}, policy] ["tw", [[name, network, amount], ...], policy];
# prev is null or a seeded id ("G5", or "G6:99" for a missing one); policy is null,
# "guard" (the constitution's) or "wrong". Voters: ["cc", hot] ["drep", d] ["spo", pool].


def _p(a: list[Any], **kw: Any) -> dict[str, Any]:
    return {"a": a, **kw}


FEE_PPU = {"fee_per_byte": 44}

CASES: list[tuple[str, dict[str, Any]]] = [
    # Proposals: deposits, return accounts, network ids
    ("a01-info", {"props": [_p(["info"])]}),
    ("a02-info-deposit-short", {"props": [_p(["info"], dep=GOV_DEPOSIT - 1)]}),
    ("a03-info-return-unregistered", {"props": [_p(["info"], ret=["n1", 0])]}),
    ("a04-info-return-mainnet", {"props": [_p(["info"], ret=["s1", 1])]}),
    ("a05-info-return-unregistered-mainnet", {"props": [_p(["info"], ret=["n1", 1])]}),
    # NoConfidence and UpdateCommittee
    ("a06-nc-root", {"props": [_p(["nc", None])]}),
    ("a07-nc-after-update-committee", {"props": [_p(["nc", "G2"])]}),
    ("a08-nc-after-constitution", {"props": [_p(["nc", "G3"])]}),
    (
        "a09-uc-conflict-and-expiry",
        {"props": [_p(["uc", None, ["x1"], {"x1": 3, "x2": E}, [1, 2]])]},
    ),
    ("a10-uc", {"props": [_p(["uc", "G2", [], {"x1": 20}, [2, 3]])]}),
    # NewConstitution
    ("a11-const-root", {"props": [_p(["const", None, "guard"])]}),
    ("a12-const-after-g3", {"props": [_p(["const", "G3", None])]}),
    # HardForkInitiation and pvCanFollow
    ("a13-hf-root-minor", {"props": [_p(["hf", None, 0, 1])]}),
    ("a14-hf-root-major", {"props": [_p(["hf", None, 1, 0])]}),
    ("a15-hf-root-minor-skip", {"props": [_p(["hf", None, 0, 2])]}),
    ("a16-hf-root-major-minor-5", {"props": [_p(["hf", None, 1, 5])]}),
    ("a17-hf-after-g6-minor", {"props": [_p(["hf", "G6", 0, 2])]}),
    ("a18-hf-after-g6-major", {"props": [_p(["hf", "G6", 1, 0])]}),
    ("a19-hf-after-g6-minor-skip", {"props": [_p(["hf", "G6", 0, 3])]}),
    ("a20-hf-after-g6-two-majors", {"props": [_p(["hf", "G6", 2, 0])]}),
    ("a21-hf-after-info", {"props": [_p(["hf", "G0", 0, 2])]}),
    ("a22-hf-after-missing", {"props": [_p(["hf", "G6:99", 0, 2])]}),
    ("a23-hf-root-same-version", {"props": [_p(["hf", None, 0, 0])]}),
    # ParameterChange: guardrails, well-formedness, ancestry
    ("a24-pc", {"props": [_p(["pc", None, FEE_PPU, "guard"])]}),
    ("a25-pc-no-policy", {"props": [_p(["pc", None, FEE_PPU, None])]}),
    ("a26-pc-wrong-policy", {"props": [_p(["pc", None, FEE_PPU, "wrong"])]}),
    ("a27-pc-max-tx-size-zero", {"props": [_p(["pc", None, {"max_tx_size": 0}, "guard"])]}),
    ("a28-pc-empty", {"props": [_p(["pc", None, {}, "guard"])]}),
    ("a29-pc-after-g5", {"props": [_p(["pc", "G5", FEE_PPU, "guard"])]}),
    ("a30-pc-after-g7", {"props": [_p(["pc", "G7", FEE_PPU, "guard"])]}),
    ("a31-pc-after-info", {"props": [_p(["pc", "G0", FEE_PPU, "guard"])]}),
    (
        "a32-pc-coins-per-utxo-byte-zero",
        {"props": [_p(["pc", None, {"coins_per_utxo_byte": 0}, "guard"])]},
    ),
    ("a33-pc-n-opt-zero", {"props": [_p(["pc", None, {"n_opt": 0}, "guard"])]}),
    # TreasuryWithdrawals
    ("a34-tw", {"props": [_p(["tw", [["s2", 0, 1000]], "guard"])]}),
    ("a35-tw-empty", {"props": [_p(["tw", [], "guard"])]}),
    ("a36-tw-unregistered", {"props": [_p(["tw", [["n1", 0, 5], ["s2", 0, 0]], "guard"])]}),
    ("a37-tw-mainnet", {"props": [_p(["tw", [["s2", 1, 7]], "guard"])]}),
    (
        "a38-tw-everything",
        {"props": [_p(["tw", [["n1", 1, 0], ["n2", 1, 0], ["s2", 0, 0]], "wrong"])]},
    ),
    # Several proposals: the order of the failures across proposals
    (
        "a39-three-proposals",
        {
            "props": [
                _p(["info"]),
                _p(["info"], dep=1),
                _p(["hf", None, 0, 2]),
            ]
        },
    ),
    (
        "a40-every-proposal-check",
        {"props": [_p(["nc", "G3"], dep=7, ret=["n1", 1])]},
    ),
    # Votes
    ("v01-drep-on-info-replaces", {"votes": [[["drep", "d1"], "G0", 1]]}),
    ("v02-drep-on-pc", {"votes": [[["drep", "d1"], "G5", 1]]}),
    ("v03-cc-on-info", {"votes": [[["cc", "h1"], "G0", 2]]}),
    ("v04-cc-on-update-committee", {"votes": [[["cc", "h1"], "G2", 1]]}),
    ("v05-spo-on-constitution", {"votes": [[["spo", "p1"], "G3", 1]]}),
    ("v06-spo-on-pc-no-spo-group", {"votes": [[["spo", "p1"], "G5", 1]]}),
    ("v07-spo-on-pc-security-group", {"votes": [[["spo", "p1"], "G7", 0]]}),
    ("v08-spo-on-withdrawal", {"votes": [[["spo", "p1"], "G4", 1]]}),
    ("v09-drep-on-expired", {"votes": [[["drep", "d1"], "G1", 1]]}),
    ("v10-unknown-drep", {"votes": [[["drep", "d9"], "G0", 1]]}),
    ("v11-unknown-cc", {"votes": [[["cc", "h9"], "G0", 1]]}),
    ("v12-unelected-cc", {"votes": [[["cc", "h3"], "G0", 1]]}),
    ("v13-missing-action", {"votes": [[["drep", "d1"], "G0:99", 1]]}),
    ("v14-cc-on-constitution", {"votes": [[["cc", "h2"], "G3", 1]]}),
    ("v15-cc-on-hard-fork", {"votes": [[["cc", "h2"], "G6", 1]]}),
    ("v16-unknown-pool", {"votes": [[["spo", "q9"], "G0", 1]]}),
    (
        "v17-many-voters",
        {
            "votes": [
                [["drep", "d1"], "G0", 1],
                [["drep", "d1"], "G5", 0],
                [["drep", "d1"], "G0:98", 1],
                [["spo", "p1"], "G3", 1],
                [["spo", "p1"], "G7", 1],
                [["cc", "h1"], "G2", 0],
                [["cc", "h1"], "G1", 1],
                [["drep", "d9"], "G0", 2],
                [["spo", "q9"], "G4", 2],
            ]
        },
    ),
    (
        "v18-proposal-and-votes",
        {
            "props": [_p(["hf", None, 0, 2]), _p(["info"])],
            "votes": [[["drep", "d9"], "G0", 1], [["cc", "h1"], "G4", 1]],
        },
    ),
    (
        "v19-unelected-and-unknown-cc",
        {"votes": [[["cc", "h3"], "G0", 1], [["cc", "h9"], "G6", 1], [["cc", "h1"], "G6", 1]]},
    ),
    # ppuWellFormed, one field at a time (PParams.hs:935-963; GOV's actionWellFormed,
    # Gov.hs:393-399, run at :502): each field set to zero, then a control with
    # every one of them non-zero.
    ("w01-pc-max-b-b-size-zero", {"props": [_p(["pc", None, {"max_b_b_size": 0}, "guard"])]}),
    ("w02-pc-max-b-h-size-zero", {"props": [_p(["pc", None, {"max_b_h_size": 0}, "guard"])]}),
    ("w03-pc-max-val-size-zero", {"props": [_p(["pc", None, {"max_val_size": 0}, "guard"])]}),
    (
        "w04-pc-collateral-percentage-zero",
        {"props": [_p(["pc", None, {"collateral_percentage": 0}, "guard"])]},
    ),
    (
        "w05-pc-committee-max-term-length-zero",
        {"props": [_p(["pc", None, {"committee_max_term_length": 0}, "guard"])]},
    ),
    (
        "w06-pc-gov-action-lifetime-zero",
        {"props": [_p(["pc", None, {"gov_action_lifetime": 0}, "guard"])]},
    ),
    ("w07-pc-pool-deposit-zero", {"props": [_p(["pc", None, {"pool_deposit": 0}, "guard"])]}),
    (
        "w08-pc-gov-action-deposit-zero",
        {"props": [_p(["pc", None, {"gov_action_deposit": 0}, "guard"])]},
    ),
    ("w09-pc-d-rep-deposit-zero", {"props": [_p(["pc", None, {"d_rep_deposit": 0}, "guard"])]}),
    (
        "w10-pc-well-formed-fields",
        {
            "props": [
                _p(
                    [
                        "pc",
                        None,
                        {
                            "max_b_b_size": 90112,
                            "max_b_h_size": 1100,
                            "max_val_size": 5000,
                            "collateral_percentage": 150,
                            "committee_max_term_length": 146,
                            "gov_action_lifetime": 6,
                            "pool_deposit": 500000000,
                            "gov_action_deposit": 100000000000,
                            "d_rep_deposit": 500000000,
                        },
                        "guard",
                    ]
                )
            ]
        },
    ),
]


# -- running the oracle -----------------------------------------------------------------------


@_with_account_address_codec
def compute(image: str | None = None) -> tuple[dict[int, dict[str, Any]], str, object]:
    """Every case at every protocol version: ``{pv: {"pre": bytes, "rows": [...]}}``."""
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    snap = FIXTURE / "snapshot" / json.loads((FIXTURE / "chain.json").read_text())["snapshot"]
    cfg = str((FIXTURE / "env/configuration.yaml").resolve())
    work = Path(tempfile.mkdtemp(prefix="vibe-gov-"))
    out: dict[int, dict[str, Any]] = {}
    kw = {} if image is None else {"image": image}
    try:
        with SubprocessLedgerOracle(
            mounts=[str(FIXTURE.resolve()), str(work.resolve())], **kw
        ) as oracle:
            for pv in PVS:
                path = write_setup_snapshot(snap, work / f"pv{pv}", pv)
                s = oracle.load_snapshot(str(path.resolve()), cfg)
                t = oracle.tick(s)
                pre = bytes.fromhex(str(oracle.digests_detailed(t, nes=True)["nes_cbor"]))
                pre_nes = nes_codec.decode_new_epoch_state(pre, nes_codec.CONWAY)
                if pre_nes.nes_el != E:
                    raise ValueError(f"the ticked state is in epoch {pre_nes.nes_el}, not {E}")
                rows = []
                for name, case in CASES:
                    tx = build_tx(case, pv)
                    a = oracle.apply_tx_detailed(t, tx, intervene=True)
                    row: dict[str, Any] = {
                        "name": name,
                        "case": case,
                        "tx": tx.hex(),
                        "accepted": a.accepted,
                        "stage": a.stage,
                        "era_err_text": a.era_err_text,
                        "err_cbor": None if a.err_cbor is None else a.err_cbor.hex(),
                    }
                    if a.accepted:
                        assert a.state_id is not None
                        post = bytes.fromhex(
                            str(oracle.digests_detailed(a.state_id, nes=True)["nes_cbor"])
                        )
                        row["post_proposals"] = proposals_slice(post).hex()
                        oracle.drop_state(a.state_id)
                    rows.append(row)
                oracle.drop_state(t)
                oracle.drop_state(s)
                out[pv] = {"pre": pre, "rows": rows}
            iid = oracle.image_id
            target = oracle.version().get("target")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out, require_freezable(iid), target


def _rows_bytes(rows: list[dict[str, Any]]) -> bytes:
    return "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--run", action="store_true", help="compute every case and freeze it")
    g.add_argument("--check", action="store_true", help="recompute and compare with the vectors")
    p.add_argument("--image", help="oracle image (default: VIBE_LEDGER_ORACLE_IMAGE or the pin)")
    args = p.parse_args(argv)
    got, iid, target = compute(args.image)
    files = {
        f"pv{pv}/{f}": data
        for pv, v in got.items()
        for f, data in (("pre.nes.cbor", v["pre"]), ("cases.jsonl", _rows_bytes(v["rows"])))
    }
    if args.check:
        bad = [
            f
            for f, data in files.items()
            if not (VECTORS / f).exists() or (VECTORS / f).read_bytes() != data
        ]
        meta = json.loads(META.read_text())
        print(
            f"{len(CASES)} cases x {len(PVS)} PVs; image {iid} "
            f"(frozen with {meta['oracle']['image_id']})"
        )
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    for f, data in files.items():
        (VECTORS / f).parent.mkdir(parents=True, exist_ok=True)
        (VECTORS / f).write_bytes(data)
    summary = {
        f"pv{pv}": {
            "accepted": sum(r["accepted"] for r in v["rows"]),
            "rejected": sum(not r["accepted"] for r in v["rows"]),
        }
        for pv, v in got.items()
    }
    meta = {
        "oracle": {"image_id": iid, "target": target},
        "fixture": str(FIXTURE.relative_to(REPO)),
        "pvs": list(PVS),
        "cases": [name for name, _ in CASES],
        "summary": summary,
        "sha256": {f: hashlib.sha256(data).hexdigest() for f, data in files.items()},
    }
    META.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(CASES)} cases x {len(PVS)} PVs into {VECTORS.relative_to(REPO)}: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
