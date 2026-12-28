"""DELEG and POOL certificates through the 11.2.4 ledger's ``applyTx``, frozen as vectors.

Module m7.4.10. The devnet-conway snapshot (tests/conformance/vectors/ledger/devnet-conway/,
tip slot 1349, epoch 2) is edited into a set-up state, once per protocol version (9.0,
the Conway bootstrap phase, 10.0 and 11.0): protocol parameters that make deposits and costs visible (key deposit
400 000, pool deposit 500 ADA, minimum pool cost 170 ADA), four accounts (``s1``
delegated to pool ``p1`` and DRep ``d1``; ``s2`` with a 5 ADA balance; ``s3`` plain;
``s4`` holding a 300 000 deposit from older parameters), three pools (``p3`` retiring)
with 500 ADA deposits, the DRep ``d1``, and a funding output. At PV 11 the
``psVRFKeyHashes`` counts are those the HARDFORK rule leaves on entering PV 11
(``oldPopulateVRFKeyHashes``, Conway Rules/HardFork.hs:104-115). The ledger oracle
loads the edited snapshot, ticks it to the mempool's slot (the slot after the tip),
and applies each case's transaction to that ticked state, independently, as the
mempool of a local client would (``applyTx``, ``WhetherToIntervene = Intervene``).

Each case is one transaction holding the case's certificates, balanced the way
Haskell counts deposits and refunds (``conwayTotalDepositsTxCerts`` /
``conwayTotalRefundsTxCerts``, Conway TxCert.hs:863-904, over Shelley TxCert.hs:670-720)
and signed by every key it names, so the only failures are CERTS'. The certificates are
hand-encoded here (Conway ``EncCBOR ConwayTxCert``, Conway TxCert.hs): vibe's
certificate decoder is m7.1.9's, still a stub.

Frozen per protocol version under tests/conformance/vectors/ledger/deleg-pool/pv<N>/:
``pre.nes.cbor`` (the ticked state's ``NewEpochState``) and ``cases.jsonl`` (per case:
the certificate spec, the transaction, the verdict, the ``ApplyTxErr`` CBOR, and for an
accepted case the post state's ``CertState`` bytes). The offline test
tests/conformance/test_deleg_pool_matches_haskell.py runs vibe's DELEG and POOL on
``pre`` and must give the same verdict, the same failure bytes in the same order, and
the same ``CertState`` bytes.

Usage (needs the oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.deleg_pool_vectors --run     # compute and freeze
    python -m vibe.tools.oracle.deleg_pool_vectors --check   # recompute, compare bytes
"""

from __future__ import annotations

import argparse
import dataclasses as dc
import hashlib
import json
import shutil
import sys
import tempfile
import zlib
from collections.abc import Iterable, Sequence
from fractions import Fraction
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[6]
LEDGER = REPO / "tests/conformance/vectors/ledger"
FIXTURE = LEDGER / "devnet-conway"
VECTORS = LEDGER / "deleg-pool"
META = VECTORS / "meta.json"
PVS = (9, 10, 11)

KEY_DEPOSIT = 400_000
POOL_DEPOSIT = 500_000_000
MIN_POOL_COST = 170_000_000
OLD_DEPOSIT = 300_000
DREP_DEPOSIT = 1_000_000
S2_BALANCE = 5_000_000
P3_RETIRE = 5
FEE = 300_000
FUNDS = 1_000_000_000_000
FUND_TXID = b"\xf0" * 32

# -- keys and names ---------------------------------------------------------------------------


def seed(name: str) -> bytes:
    return hashlib.blake2b(b"vibe-m7.4.10/" + name.encode(), digest_size=32).digest()


def vkey(name: str) -> bytes:
    from vibe.cardano.crypto.dsign import ed25519_derive_vk, gen_key_dsign

    return bytes(ed25519_derive_vk(gen_key_dsign(seed(name))))


def kh(name: str) -> Any:
    """The key hash of ``name``'s verification key (``hashKey``, Blake2b-224)."""
    from vibe.cardano.core_types import KeyHash

    return KeyHash(hashlib.blake2b(vkey(name), digest_size=28).digest())


def vrf(name: str) -> Any:
    from vibe.cardano.core_types import VRFVerKeyHash

    return VRFVerKeyHash(hashlib.blake2b(b"vrf/" + name.encode(), digest_size=32).digest())


def sign(name: str, msg: bytes) -> bytes:
    from vibe.cardano.crypto.dsign import ed25519_sign, gen_key_dsign

    return bytes(ed25519_sign(gen_key_dsign(seed(name)), msg))


def cred(name: str) -> Any:
    from vibe.cardano.ledger.core.credential import key_hash_obj

    return key_hash_obj(kh(name))


def script_cred(name: str) -> Any:
    from vibe.cardano.core_types import ScriptHash
    from vibe.cardano.ledger.core.credential import script_hash_obj

    return script_hash_obj(
        ScriptHash(hashlib.blake2b(b"script/" + name.encode(), digest_size=28).digest())
    )


# -- the certificate spec ------------------------------------------------------------------
#
# A case's certificates are JSON lists, so they freeze with the vectors:
#   ["reg", c, deposit|null]   ["unreg", c, refund|null]   ["deleg", c, delegatee]
#   ["regdeleg", c, delegatee, deposit]
#   ["regpool", {"pool", "vrf", "cost", "network", "metadata": size|null, "account"}]
#   ["retire", pool, epoch]
# a delegatee is ["stake", pool] | ["vote", drep] | ["stakevote", pool, drep]; a DRep is
# ["key", name] | ["script", name] | ["abstain"] | ["noconf"]. Every name is a key.


def _drep(spec: Sequence[Any]) -> Any:
    from vibe.cardano.ledger.core.credential import credential_hash
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        DRepAlwaysAbstain,
        DRepAlwaysNoConfidence,
        DRepKeyHash,
        DRepScriptHash,
    )

    match spec[0]:
        case "key":
            return DRepKeyHash(kh(spec[1]))
        case "script":
            return DRepScriptHash(credential_hash(script_cred(spec[1])))
        case "abstain":
            return DRepAlwaysAbstain()
        case "noconf":
            return DRepAlwaysNoConfidence()
    raise ValueError(spec)


def _delegatee(spec: Sequence[Any]) -> Any:
    from vibe.cardano.ledger.eras.conway.tx_cert import DelegStake, DelegStakeVote, DelegVote

    match spec[0]:
        case "stake":
            return DelegStake(kh(spec[1]))
        case "vote":
            return DelegVote(_drep(spec[1]))
        case "stakevote":
            return DelegStakeVote(kh(spec[1]), _drep(spec[2]))
    raise ValueError(spec)


def pool_params(p: dict[str, Any]) -> Any:
    """A ``RegPool``'s parameters: no owners, no relays, margin 1/20, pledge 0."""
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.core.base_types import UnitInterval, Url
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.stake_pool import PoolMetadata, StakePoolParams

    md = p.get("metadata")
    return StakePoolParams(
        spp_id=kh(p["pool"]),
        spp_vrf=vrf(p["vrf"]),
        spp_bls_key=None,
        spp_pledge=Coin(0),
        spp_cost=Coin(p.get("cost", MIN_POOL_COST)),
        spp_margin=UnitInterval.bound_rational(Fraction(1, 20)),
        spp_account_address=AccountAddress(
            p.get("network", 0), AccountId(cred(p.get("account", "s3")))
        ),
        spp_owners=frozenset(),
        spp_relays=(),
        spp_metadata=None
        if md is None
        else PoolMetadata(Url("https://pool.example/m.json"), bytes([0xAB]) * md),
    )


def typed_certs(specs: Iterable[Sequence[Any]]) -> list[Any]:
    """The typed ``ConwayTxCert`` values (eras/conway/tx_cert.py) of a case's spec."""
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        ConwayDelegCert,
        ConwayRegCert,
        ConwayRegDelegCert,
        ConwayUnRegCert,
        RegPool,
        RetirePool,
    )

    out: list[Any] = []
    for s in specs:
        match s[0]:
            case "reg":
                out.append(ConwayRegCert(cred(s[1]), s[2]))
            case "unreg":
                out.append(ConwayUnRegCert(cred(s[1]), s[2]))
            case "deleg":
                out.append(ConwayDelegCert(cred(s[1]), _delegatee(s[2])))
            case "regdeleg":
                out.append(ConwayRegDelegCert(cred(s[1]), _delegatee(s[2]), s[3]))
            case "regpool":
                out.append(RegPool(pool_params(s[1])))
            case "retire":
                out.append(RetirePool(kh(s[1]), s[2]))
            case _:
                raise ValueError(s)
    return out


def signers(specs: Iterable[Sequence[Any]]) -> list[str]:
    """Every key a case names (extra vkey witnesses are allowed; the needed ones are there)."""
    names = {"pay"}
    for s in specs:
        if s[0] in ("reg", "unreg", "deleg", "regdeleg"):
            names.add(s[1])
        elif s[0] == "regpool":
            names.add(s[1]["pool"])
        elif s[0] == "retire":
            names.add(s[1])
    return sorted(names)


# -- CBOR: certificates and the transaction (hand-encoded; the decoder is m7.1.9's) -------


def enc_cert(e: Any, c: Any) -> None:
    """``EncCBOR ConwayTxCert`` (Conway TxCert.hs): the Conway certificate tags 0-13."""
    from vibe.cardano.binary.encoder import encode_null_maybe, encode_set
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state_codec import (
        enc_account_address,
        enc_coin,
        enc_credential,
        enc_drep,
        enc_pool_metadata,
        enc_unit_interval,
    )
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        ConwayDelegCert,
        ConwayRegCert,
        ConwayRegDelegCert,
        ConwayUnRegCert,
        DelegStake,
        DelegStakeVote,
        RegPool,
        RetirePool,
    )

    def deleg_tail(d: Any) -> None:
        if isinstance(d, DelegStake):
            e.encode_bytes(d.pool_id)
        elif isinstance(d, DelegStakeVote):
            e.encode_bytes(d.pool_id)
            enc_drep(e, d.drep)
        else:
            enc_drep(e, d.drep)

    def deleg_tag(d: Any, base: int) -> int:
        return base + (
            0 if isinstance(d, DelegStake) else 1 if not isinstance(d, DelegStakeVote) else 2
        )

    match c:
        case ConwayRegCert(cr, None):
            e.encode_list_len(2), e.encode_word(0), enc_credential(e, cr)
        case ConwayRegCert(cr, dep):
            e.encode_list_len(3), e.encode_word(7), enc_credential(e, cr), enc_coin(e, Coin(dep))
        case ConwayUnRegCert(cr, None):
            e.encode_list_len(2), e.encode_word(1), enc_credential(e, cr)
        case ConwayUnRegCert(cr, dep):
            e.encode_list_len(3), e.encode_word(8), enc_credential(e, cr), enc_coin(e, Coin(dep))
        case ConwayDelegCert(cr, d):
            tag = {DelegStake: 2, DelegStakeVote: 10}.get(type(d), 9)
            e.encode_list_len(4 if tag == 10 else 3), e.encode_word(tag), enc_credential(e, cr)
            deleg_tail(d)
        case ConwayRegDelegCert(cr, d, dep):
            tag = deleg_tag(d, 11)
            e.encode_list_len(5 if tag == 13 else 4), e.encode_word(tag), enc_credential(e, cr)
            deleg_tail(d)
            enc_coin(e, Coin(dep))
        case RegPool(p):
            # [3, poolParams as a group] (encCBORGroup, State/StakePool.hs)
            e.encode_list_len(10), e.encode_word(3)
            e.encode_bytes(p.spp_id), e.encode_bytes(p.spp_vrf)
            enc_coin(e, p.spp_pledge), enc_coin(e, p.spp_cost)
            enc_unit_interval(e, p.spp_margin)
            enc_account_address(e, p.spp_account_address)
            encode_set(e, lambda e, k: e.encode_bytes(k), p.spp_owners)
            e.encode_list_len(0)
            encode_null_maybe(e, enc_pool_metadata, p.spp_metadata)
        case RetirePool(pid, ep):
            e.encode_list_len(3), e.encode_word(4), e.encode_bytes(pid), e.encode_word(ep)
        case _:
            raise TypeError(c)


def cert_bytes(certs: Sequence[Any]) -> list[bytes]:
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    out = []
    for c in certs:
        e = Encoder(Version(11))
        enc_cert(e, c)
        out.append(e.result())
    return out


def balance(specs: Sequence[Sequence[Any]], cs: Any) -> tuple[int, int]:
    """``(deposits, refunds)`` of the certificates, as the ledger counts them.

    ``shelleyTotalDepositsTxCerts`` (Shelley TxCert.hs:670-690): the key deposit per
    registration (the parameter, not the certificate's field), the pool deposit per
    pool not registered and not registered earlier in the certificates.
    ``shelleyTotalRefundsTxCerts`` (:692-720): the key deposit for a credential
    registered earlier in the same certificates, else the stored deposit.
    """
    pools = cs.pstate.ps_stake_pools
    accounts = cs.dstate.ds_accounts.accounts_map
    deposits, new_pools = 0, set()
    regs: set[Any] = set()
    refunds = 0
    for s in specs:
        if s[0] in ("reg", "regdeleg"):
            deposits += KEY_DEPOSIT
            regs.add(cred(s[1]))
        elif s[0] == "regpool":
            p = kh(s[1]["pool"])
            if p not in pools and p not in new_pools:
                new_pools.add(p)
        elif s[0] == "unreg":
            c = cred(s[1])
            if c in regs:
                regs.discard(c)
                refunds += KEY_DEPOSIT
            elif c in accounts:
                refunds += accounts[c].deposit.un_compact_coin
    return deposits + POOL_DEPOSIT * len(new_pools), refunds


def pay_address() -> bytes:
    """An enterprise testnet address of the ``pay`` key (header 0x60)."""
    return b"\x60" + kh("pay")


def build_tx(specs: Sequence[Sequence[Any]], cs: Any) -> bytes:
    """``[body, {0: vkey witnesses}, true, null]`` spending the funding output."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    deposits, refunds = balance(specs, cs)
    change = FUNDS - FEE - deposits + refunds
    certs = cert_bytes(typed_certs(specs))
    b = Encoder(Version(11))
    b.encode_map_len(4)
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
    b.encode_word(4), b.encode_tag(258), b.encode_list_len(len(certs))
    for c in certs:
        b.encode_pre_encoded(c)
    body = b.result()
    txid = hashlib.blake2b(body, digest_size=32).digest()
    names = signers(specs)
    t = Encoder(Version(11))
    t.encode_list_len(4)
    t.encode_pre_encoded(body)
    t.encode_map_len(1), t.encode_word(0), t.encode_tag(258), t.encode_list_len(len(names))
    for n in names:
        t.encode_list_len(2), t.encode_bytes(vkey(n)), t.encode_bytes(sign(n, txid))
    t.encode_bool(True), t.encode_null()
    return t.result()


# -- the set-up state -----------------------------------------------------------------------


def _splice_cur_pparams(raw: bytes, pp_bytes: bytes) -> bytes:
    """The ``ConwayGovState`` record (Governance.hs:341-356) with ``cgsCurPParams`` replaced."""
    from vibe.cardano.binary.decoder import VersionedDecoder

    if raw[:1] != b"\x87":  # encodeListLen 7
        raise ValueError("ConwayGovState is a 7-field record")
    d = VersionedDecoder(raw, 11)
    d.decode_list_len()
    fields = [d.with_slice(lambda d: d.skip_term())[1] for _ in range(7)]
    if b"\x87" + b"".join(fields) != raw:
        raise ValueError("ConwayGovState does not split into its fields")
    fields[3] = pp_bytes
    return b"\x87" + b"".join(fields)


def setup_nes(nes: Any, pv: int) -> Any:
    """The set-up ``NewEpochState``: parameters, accounts, pools, DRep (see the module doc)."""
    from vibe.cardano.ledger.core.base_types import ProtVer, unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
    from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState
    from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
    from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState

    es = nes.nes_es
    ls = es.es_l_state
    us = ls.ls_utxo_state
    pp = dc.replace(
        cur_pparams_epoch_state(es),
        cpp_protocol_version=ProtVer(pv, 0),
        cpp_key_deposit=CompactCoin(KEY_DEPOSIT),
        cpp_pool_deposit=CompactCoin(POOL_DEPOSIT),
        cpp_min_pool_cost=CompactCoin(MIN_POOL_COST),
    )
    pp_bytes = pp.to_cbor()
    if ConwayPParams.from_cbor(pp_bytes, 11) != pp:
        raise ValueError("ConwayPParams does not round-trip")
    gov = us.utxos_gov_state
    if not isinstance(gov, UndecodedGovState):
        raise TypeError(type(gov).__name__)
    gov2 = dc.replace(gov, raw=_splice_cur_pparams(gov.raw, pp_bytes))
    cs = ls.ls_cert_state
    d1 = cred("d1")
    accounts = cs.dstate.ds_accounts.with_delta(
        {
            cred("s1"): ConwayAccountState(
                CompactCoin(0), CompactCoin(KEY_DEPOSIT), kh("p1"), DRepKeyHash(kh("d1"))
            ),
            cred("s2"): ConwayAccountState(
                CompactCoin(S2_BALANCE), CompactCoin(KEY_DEPOSIT), None, None
            ),
            cred("s3"): ConwayAccountState(CompactCoin(0), CompactCoin(KEY_DEPOSIT), None, None),
            cred("s4"): ConwayAccountState(CompactCoin(0), CompactCoin(OLD_DEPOSIT), None, None),
        }
    )
    pools = dict(cs.pstate.ps_stake_pools)
    for name in ("p1", "p2", "p3"):
        spp = pool_params({"pool": name, "vrf": name})
        delegs = frozenset({cred("s1")}) if name == "p1" else frozenset()
        pools[kh(name)] = mk_stake_pool_state(0, CompactCoin(POOL_DEPOSIT), delegs, spp)
    pools = {k: pools[k] for k in sorted(pools, key=bytes)}
    vrfs = dict(cs.pstate.ps_vrf_key_hashes)
    if pv >= 11:  # oldPopulateVRFKeyHashes (HardFork.hs:104-115)
        counts: dict[Any, int] = {}
        for s in pools.values():
            counts[s.sps_vrf] = counts.get(s.sps_vrf, 0) + 1
        for p in cs.pstate.ps_future_stake_pool_params.values():
            counts[p.spp_vrf] = counts.get(p.spp_vrf, 0) + 1
        vrfs = {
            k: unsafe_non_zero(n) for k, n in sorted(counts.items(), key=lambda kv: bytes(kv[0]))
        }
    ps2 = dc.replace(
        cs.pstate,
        ps_stake_pools=pools,
        ps_retiring={**cs.pstate.ps_retiring, kh("p3"): P3_RETIRE},
        ps_vrf_key_hashes=vrfs,
    )
    dreps = cs.vstate.vs_dreps.copy()
    dreps.apply_delta(
        {d1: DRepState(100, None, CompactCoin(DREP_DEPOSIT), frozenset({cred("s1")}))}
    )
    vs2 = dc.replace(cs.vstate, vs_dreps=dreps)
    cs2 = dc.replace(
        cs,
        conway_cert_d_state=dc.replace(cs.dstate, ds_accounts=accounts),
        conway_cert_p_state=ps2,
        conway_cert_v_state=vs2,
    )
    added = 3 * KEY_DEPOSIT + OLD_DEPOSIT + 3 * POOL_DEPOSIT + DREP_DEPOSIT
    us2 = dc.replace(us, utxos_gov_state=gov2, utxos_deposited=us.utxos_deposited + Coin(added))
    ls2 = dc.replace(ls, ls_cert_state=cs2, ls_utxo_state=us2)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=ls2))


def write_setup_snapshot(
    src: Path, dst: Path, pv: int, extra_outputs: Sequence[tuple[bytes, int]] = ()
) -> Path:
    """``src``'s snapshot with the set-up state and the funding output (cf.
    epoch_boundary_mutations.write_mutated_snapshot).

    ``extra_outputs`` (module m7.4.9a's collateral outputs): ``(address, coin)`` pairs
    added as ``FUND_TXID#1``, ``FUND_TXID#2``, … next to the funding output ``#0``.
    """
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
        raise ValueError(f"{src}: the state file does not round-trip")
    cur = st.ledger_state.current
    sls = cur.current_state
    sls2 = dc.replace(sls, shelley_ledger_state=setup_nes(sls.shelley_ledger_state, pv))
    ledger = dc.replace(st.ledger_state, current=dc.replace(cur, current_state=sls2))
    new = encode_snapshot_state(dc.replace(st, ledger_state=ledger))
    tdata = (src / "tables").read_bytes()
    tables = decode_snapshot_tables(st.ledger_state, tdata)
    if encode_snapshot_tables(st.ledger_state, tables) != tdata:
        raise ValueError(f"{src}: the tables file does not round-trip")
    entries = dict(iter_tables(tables))
    entries[TxIn(TxId(FUND_TXID), 0)] = mk_tx_out(pay_address(), FUNDS)
    for ix, (addr, coin) in enumerate(extra_outputs, start=1):
        entries[TxIn(TxId(FUND_TXID), ix)] = mk_tx_out(addr, coin)
    tnew = encode_snapshot_tables(ledger, InMemoryUTxOTables(entries))
    out = dst / src.name
    out.mkdir(parents=True)
    (out / "state").write_bytes(new)
    (out / "tables").write_bytes(tnew)
    meta = json.loads((src / "meta").read_text())
    meta["checksum"] = zlib.crc32(f"{zlib.crc32(new)}{zlib.crc32(tnew)}".encode())
    (out / "meta").write_text(json.dumps(meta))
    return out


def cert_state_slice(nes_cbor: bytes) -> bytes:
    """The ``CertState`` bytes inside a ``NewEpochState``: ``nesEs`` (field 4), its
    ``esLState`` (field 2), its ``lsCertState`` (field 1)
    (Shelley LedgerState/Types.hs: ``EncCBOR NewEpochState``, ``EpochState``, ``LedgerState``).
    """
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(nes_cbor, 11)
    d.decode_list_len()
    for _ in range(3):
        d.skip_term()
    d.decode_list_len()
    d.skip_term()  # esChainAccountState
    d.decode_list_len()
    return d.with_slice(lambda d: d.skip_term())[1]


# -- the cases ----------------------------------------------------------------------------------


def _rp(pool: str, **kw: Any) -> list[Any]:
    return ["regpool", {"pool": pool, "vrf": kw.pop("vrf", pool), **kw}]


K = KEY_DEPOSIT
E = 2  # the epoch of the ticked state (slot 1350)
EMAX = 18

CASES: list[tuple[str, list[list[Any]]]] = [
    # DELEG: registration
    ("d01-reg-no-deposit", [["reg", "n1", None]]),
    ("d02-reg-deposit", [["reg", "n1", K]]),
    ("d03-reg-wrong-deposit", [["reg", "n1", K + 1]]),
    ("d04-reg-already-registered", [["reg", "s3", None]]),
    ("d05-reg-wrong-deposit-already-registered", [["reg", "s3", 0]]),
    ("d06-reg-then-reg", [["reg", "n1", None], ["reg", "n1", K]]),
    # DELEG: unregistration
    ("d07-unreg-no-refund", [["unreg", "s3", None]]),
    ("d08-unreg-refund", [["unreg", "s3", K]]),
    ("d09-unreg-wrong-refund", [["unreg", "s3", K - 1]]),
    ("d10-unreg-old-deposit-with-key-deposit", [["unreg", "s4", K]]),
    ("d11-unreg-old-deposit", [["unreg", "s4", OLD_DEPOSIT]]),
    ("d12-unreg-balance", [["unreg", "s2", None]]),
    ("d13-unreg-balance-wrong-refund", [["unreg", "s2", 7]]),
    ("d14-unreg-unregistered", [["unreg", "n1", 5]]),
    ("d15-unreg-delegated", [["unreg", "s1", K]]),
    # DELEG: delegation
    ("d16-deleg-stake", [["deleg", "s3", ["stake", "p1"]]]),
    ("d17-redeleg-stake", [["deleg", "s1", ["stake", "p2"]]]),
    ("d18-deleg-retiring-pool", [["deleg", "s1", ["stake", "p3"]]]),
    ("d19-deleg-unregistered-pool", [["deleg", "s3", ["stake", "q9"]]]),
    ("d20-deleg-unregistered-cred-and-pool", [["deleg", "n1", ["stake", "q9"]]]),
    ("d21-deleg-vote", [["deleg", "s3", ["vote", ["key", "d1"]]]]),
    ("d22-deleg-vote-unregistered-drep", [["deleg", "s3", ["vote", ["key", "d9"]]]]),
    ("d23-deleg-vote-abstain", [["deleg", "s1", ["vote", ["abstain"]]]]),
    ("d24-deleg-vote-no-confidence", [["deleg", "s3", ["vote", ["noconf"]]]]),
    (
        "d25-deleg-stakevote-both-unregistered",
        [["deleg", "s3", ["stakevote", "q9", ["key", "d9"]]]],
    ),
    ("d26-redeleg-same", [["deleg", "s1", ["stakevote", "p1", ["key", "d1"]]]]),
    # DELEG: register and delegate
    ("d27-regdeleg-stake", [["regdeleg", "n1", ["stake", "p1"], K]]),
    ("d28-regdeleg-stakevote", [["regdeleg", "n1", ["stakevote", "p2", ["key", "d1"]], K]]),
    (
        "d29-regdeleg-three-failures",
        [["regdeleg", "s3", ["stakevote", "q9", ["script", "d8"]], K + 2]],
    ),
    ("d30-regdeleg-vote-script-drep", [["regdeleg", "n1", ["vote", ["script", "d8"]], K]]),
    (
        "d31-reg-deleg-unreg",
        [["reg", "n1", K], ["deleg", "n1", ["stake", "p1"]], ["unreg", "n1", K]],
    ),
    ("d32-unreg-then-deleg", [["unreg", "s3", K], ["deleg", "s3", ["stake", "p1"]]]),
    # POOL: registration
    ("p01-regpool", [_rp("q1")]),
    ("p02-regpool-cost-too-low", [_rp("q1", cost=MIN_POOL_COST - 1)]),
    ("p03-regpool-wrong-network", [_rp("q1", network=1)]),
    ("p04-regpool-metadata-too-big", [_rp("q1", metadata=33)]),
    ("p05-regpool-metadata-32", [_rp("q1", metadata=32)]),
    ("p06-regpool-duplicate-vrf", [_rp("q1", vrf="p1")]),
    ("p07-regpool-every-failure", [_rp("q1", vrf="p2", cost=1, network=1, metadata=40)]),
    ("p08-regpool-twice-same-vrf", [_rp("q1", vrf="v1"), _rp("q2", vrf="v1")]),
    ("p09-regpool-then-deleg", [_rp("q1"), ["deleg", "s3", ["stake", "q1"]]]),
    # POOL: re-registration
    ("p10-reregpool-same-vrf", [_rp("p1")]),
    ("p11-reregpool-other-pools-vrf", [_rp("p1", vrf="p2")]),
    ("p12-reregpool-fresh-vrf", [_rp("p1", vrf="v2")]),
    ("p13-reregpool-retiring", [_rp("p3")]),
    ("p14-reregpool-twice-fresh-vrfs", [_rp("p2", vrf="v3"), _rp("p2", vrf="v4")]),
    # POOL: retirement
    ("p15-retire", [["retire", "p2", E + 1]]),
    ("p16-retire-max", [["retire", "p2", E + EMAX]]),
    ("p17-retire-current-epoch", [["retire", "p2", E]]),
    ("p18-retire-too-late", [["retire", "p2", E + EMAX + 1]]),
    ("p19-retire-unregistered", [["retire", "q9", E + 1]]),
    ("p20-retire-unregistered-bad-epoch", [["retire", "q9", E]]),
    ("p21-retire-then-rereg", [["retire", "p2", E + 3], _rp("p2")]),
    ("p22-retire-again", [["retire", "p3", E + 7]]),
    # Adversarial review: a failed certificate still changes the state the next one is
    # judged against (every check is ``?!``, Deleg.hs:236-304, Pool.hs:229-324).
    ("d33-bad-reg-then-unreg", [["reg", "n1", K + 1], ["unreg", "n1", K]]),
    ("d34-bad-reg-then-bad-unreg", [["reg", "n1", K + 1], ["unreg", "n1", K + 1]]),
    (
        "d35-failures-across-certs",
        [["reg", "s3", K + 1], ["deleg", "s3", ["stake", "q9"]], ["unreg", "s2", 1]],
    ),
    (
        "m01-pool-and-deleg-failures",
        [
            _rp("q1", vrf="p2", cost=1, network=1, metadata=40),
            ["retire", "q9", E],
            ["reg", "s3", 1],
            ["unreg", "s2", 9],
        ],
    ),
    # Adversarial review: POOL boundaries and VRF bookkeeping inside one transaction.
    ("p23-cost-exact-min", [_rp("q1", cost=MIN_POOL_COST)]),
    ("p24-retire-max-word", [["retire", "p2", 2**64 - 1]]),
    ("p25-reregpool-retiring-cost-too-low", [_rp("p3", cost=1)]),
    ("p26-reregpool-retiring-pools-vrf", [_rp("p1", vrf="p3")]),
    (
        "p27-reregpool-same-fresh-vrf-twice",
        [_rp("p1", vrf="v5"), _rp("p1", vrf="v5", cost=MIN_POOL_COST + 1)],
    ),
    ("p28-regpool-reregistered-pools-fresh-vrf", [_rp("p1", vrf="v6"), _rp("q1", vrf="v6")]),
    # The bootstrap phase (PV 9): no DRep check on a vote delegation (Deleg.hs:228), and
    # the re-delegation keeps the old DRep's stale reverse delegation (``pvMajor pv < 10``,
    # Deleg.hs:291, 301; ledger issue 4772). From PV 10 the first two are rejected.
    ("b01-redeleg-vote-unregistered-drep", [["deleg", "s1", ["vote", ["key", "d9"]]]]),
    (
        "b02-redeleg-vote-unregistered-drep-then-unreg",
        [["deleg", "s1", ["vote", ["key", "d9"]]], ["unreg", "s1", K]],
    ),
    (
        "b03-redeleg-vote-abstain-then-back",
        [["deleg", "s1", ["vote", ["abstain"]]], ["deleg", "s1", ["vote", ["key", "d1"]]]],
    ),
]


# -- running the oracle -----------------------------------------------------------------------


def compute(image: str | None = None) -> tuple[dict[int, dict[str, Any]], str, object]:
    """Every case at every protocol version: ``{pv: {"pre": bytes, "rows": [...]}}``."""
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    snap = FIXTURE / "snapshot" / json.loads((FIXTURE / "chain.json").read_text())["snapshot"]
    cfg = str((FIXTURE / "env/configuration.yaml").resolve())
    work = Path(tempfile.mkdtemp(prefix="vibe-deleg-pool-"))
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
                cs = pre_nes.nes_es.es_l_state.ls_cert_state
                rows = []
                for name, specs in CASES:
                    tx = build_tx(specs, cs)
                    a = oracle.apply_tx_detailed(t, tx, intervene=True)
                    row: dict[str, Any] = {
                        "name": name,
                        "certs": specs,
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
                        row["post_cert_state"] = cert_state_slice(post).hex()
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
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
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
            f"{len(CASES)} cases x {len(PVS)} PVs; image {iid} (frozen with {meta['oracle']['image_id']})"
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
