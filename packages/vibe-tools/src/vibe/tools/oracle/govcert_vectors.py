"""GOVCERT certificates and withdrawals through the 11.2.4 ledger's ``applyTx``, as vectors.

Module m7.4.11. The devnet-conway snapshot (tests/conformance/vectors/ledger/devnet-conway/,
tip slot 1349, epoch 2) is edited into a set-up state once per protocol version (9.0, the
Conway bootstrap phase, 10.0 and 11.0). The governance state is m7.4.12's set-up
(``gov_vectors.gov_fields``: the committee ``c1``, ``c2``, ``c4``, the constitution, and the
proposals ``G0``-``G7``, of which ``G2`` is an ``UpdateCommittee`` adding ``x9``); the
committee state is ``c1`` -> ``h1``, ``c2`` -> ``h2``, ``c3`` -> ``h3`` (not a member),
``c4`` resigned. On top of it:

* parameters: DRep deposit 2 ADA, DRep activity 20 epochs, key deposit 400 000;
* three DReps: ``d1`` (expiry 100, delegated by ``s1`` and ``s7``), ``d2`` (expiry 1,
  ``drepDelegs`` ``s2``, ``s3``, ``s7`` and the unregistered ``n5``: ``s7``'s entry is a
  stale reverse delegation, as the PV 9 re-delegation leaves), ``d3`` (expiry 50, an old
  1.5 ADA deposit);
* seven accounts: ``s1`` (to ``d1``), ``s2`` (3 ADA, to ``d2``), ``s3`` (to ``d2``), ``s4``
  (4 ADA, no DRep), ``s5`` (2.5 ADA, always abstain), ``s6`` (1 ADA, always no
  confidence), ``s7`` (to ``d1``);
* three dormant epochs (``vsNumDormantEpochs = 3``), so the DRep-expiry updates LEDGER
  makes before CERTS (Conway Rules/Ledger.hs:399-403) are visible.

The ledger oracle loads the edited snapshot, ticks it to the mempool's slot (the slot
after the tip, still epoch 2) and applies each case's transaction to that ticked state,
independently (``applyTx``, ``WhetherToIntervene = Intervene``). Each transaction holds the
case's certificates, withdrawals, votes and proposals, balanced the way Haskell counts
(``conwayTotalDepositsTxCerts`` / ``conwayTotalRefundsTxCerts``, Conway TxCert.hs:863-904;
``conwayProposalsDeposits``; the withdrawals are consumed) and signed by every key it
names, so every failure is LEDGER's (CERTS, GOV, the withdrawal checks) or MEMPOOL's,
except a withdrawal on the wrong network (UTXO's ``WrongNetworkWithdrawal``, marked
``"utxo": true`` in the case).

Frozen per protocol version under tests/conformance/vectors/ledger/govcert/pv<N>/:
``pre.nes.cbor`` (the ticked state's ``NewEpochState``) and ``cases.jsonl`` (per case: the
spec, the transaction, the verdict, the ``ApplyTxErr`` CBOR, and for an accepted case the
post state's ``CertState`` and ``Proposals`` bytes). The offline test
tests/conformance/test_govcert_matches_haskell.py decodes each frozen transaction with
vibe's decoder (m7.1.9), runs it through vibe's CERTS and GOV inside the test-only LEDGER
stand-in on ``pre`` and must give the same verdict, the same failures as bytes in the same
order, and the same post-state bytes.

A second, separately frozen set (``--set order``, tests/conformance/vectors/ledger/
govcert-order/, wave V) holds :data:`ORDER_CASES`: an account's ``UnRegDepositTxCert`` and
``RegDepositTxCert`` in both orders in one transaction, valid and failing (the card's
``[UnReg, Reg]`` and ``[Reg, UnReg]`` differential; DELEG, Conway Rules/Deleg.hs). Frozen
sets are never rewritten, so new cases go into a new set.

Usage (needs the oracle image, see infra/ledger-oracle/README.md)::

    python -m vibe.tools.oracle.govcert_vectors --run     # compute and freeze
    python -m vibe.tools.oracle.govcert_vectors --check   # recompute, compare bytes
    python -m vibe.tools.oracle.govcert_vectors --set order --run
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
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vibe.tools.oracle import gov_vectors as gv
from vibe.tools.oracle.gov_vectors import account, anchor, cred, kh, sign, vkey

REPO = Path(__file__).resolve().parents[6]
LEDGER = REPO / "tests/conformance/vectors/ledger"
FIXTURE = LEDGER / "devnet-conway"
VECTORS = LEDGER / "govcert"
META = VECTORS / "meta.json"
VECTORS_ORDER = LEDGER / "govcert-order"
PVS = (9, 10, 11)

E = gv.E  # the epoch of the ticked state (slot 1350)
KEY_DEPOSIT = gv.KEY_DEPOSIT
GOV_DEPOSIT = gv.GOV_DEPOSIT
POOL_DEPOSIT = gv.POOL_DEPOSIT
DREP_DEPOSIT = 2_000_000
OLD_DREP_DEPOSIT = 1_500_000
DREP_ACTIVITY = 20
DORMANT = 3
FEE = 1_000_000
FUNDS = 1_000_000_000_000
FUND_TXID = b"\xf2" * 32

#: The set-up accounts: name -> (balance, DRep delegation spec or None).
ACCOUNTS: dict[str, tuple[int, list[Any] | None]] = {
    "s1": (0, ["key", "d1"]),
    "s2": (3_000_000, ["key", "d2"]),
    "s3": (0, ["key", "d2"]),
    "s4": (4_000_000, None),
    "s5": (2_500_000, ["abstain"]),
    "s6": (1_000_000, ["noconf"]),
    "s7": (0, ["key", "d1"]),
}

#: The set-up DReps: name -> (expiry, deposit, drepDelegs).
DREPS: dict[str, tuple[int, int, tuple[str, ...]]] = {
    "d1": (100, DREP_DEPOSIT, ("s1", "s7")),
    "d2": (1, DREP_DEPOSIT, ("s2", "s3", "s7", "n5")),
    "d3": (50, OLD_DREP_DEPOSIT, ()),
}


# -- the case spec ----------------------------------------------------------------------------
#
# A case is ``{"certs": [...], "wdrls": [[name, network, amount], ...], "votes": [...],
# "props": [...], "utxo": bool}``; votes and proposals are m7.4.12's specs
# (``gov_vectors``). Certificates:
#   ["regdrep", d, deposit, anchor|null]  ["unregdrep", d, refund]  ["updrep", d, anchor|null]
#   ["auth", cold, hot]  ["resign", cold, anchor|null]
#   ["reg", c, deposit]  ["unreg", c, refund]  ["deleg", c, drep]
# an anchor is a tag (``gov_vectors.anchor``); a DRep ["key", d] | ["abstain"] | ["noconf"].


def drep(spec: Sequence[Any]) -> Any:
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        DRepAlwaysAbstain,
        DRepAlwaysNoConfidence,
        DRepKeyHash,
    )

    match spec[0]:
        case "key":
            return DRepKeyHash(kh(spec[1]))
        case "abstain":
            return DRepAlwaysAbstain()
        case "noconf":
            return DRepAlwaysNoConfidence()
    raise ValueError(spec)


def _anchor(tag: str | None) -> Any:
    return None if tag is None else anchor(tag)


def typed_certs(specs: Sequence[Sequence[Any]]) -> list[Any]:
    """The typed ``ConwayTxCert`` values (eras/conway/tx_cert.py) of a case's spec."""
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        ConwayAuthCommitteeHotKey,
        ConwayDelegCert,
        ConwayRegCert,
        ConwayRegDRep,
        ConwayResignCommitteeColdKey,
        ConwayUnRegCert,
        ConwayUnRegDRep,
        ConwayUpdateDRep,
        DelegVote,
    )

    out: list[Any] = []
    for s in specs:
        match s[0]:
            case "regdrep":
                out.append(ConwayRegDRep(cred(s[1]), s[2], _anchor(s[3])))
            case "unregdrep":
                out.append(ConwayUnRegDRep(cred(s[1]), s[2]))
            case "updrep":
                out.append(ConwayUpdateDRep(cred(s[1]), _anchor(s[2])))
            case "auth":
                out.append(ConwayAuthCommitteeHotKey(cred(s[1]), cred(s[2])))
            case "resign":
                out.append(ConwayResignCommitteeColdKey(cred(s[1]), _anchor(s[2])))
            case "reg":
                out.append(ConwayRegCert(cred(s[1]), s[2]))
            case "unreg":
                out.append(ConwayUnRegCert(cred(s[1]), s[2]))
            case "deleg":
                out.append(ConwayDelegCert(cred(s[1]), DelegVote(drep(s[2]))))
            case _:
                raise ValueError(s)
    return out


def withdrawals(case: dict[str, Any]) -> dict[Any, int]:
    return {account(n, net): amt for n, net, amt in case.get("wdrls", [])}


def enc_cert(e: Any, c: Any) -> None:
    """``EncCBOR ConwayTxCert`` (Conway TxCert.hs:743-790) of the certificates used here:
    the DELEG tags 7, 8, 9 and the GOVCERT tags 14-18 (cddl ``certificate``,
    eras/conway/impl/cddl-files/conway.cddl).
    """
    from vibe.cardano.binary.encoder import encode_null_maybe
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state_codec import (
        enc_anchor,
        enc_coin,
        enc_credential,
        enc_drep,
    )
    from vibe.cardano.ledger.eras.conway.tx_cert import (
        ConwayAuthCommitteeHotKey,
        ConwayDelegCert,
        ConwayRegCert,
        ConwayRegDRep,
        ConwayResignCommitteeColdKey,
        ConwayUnRegCert,
        ConwayUnRegDRep,
        ConwayUpdateDRep,
    )

    match c:
        case ConwayRegCert(cr, dep) if dep is not None:
            e.encode_list_len(3), e.encode_word(7), enc_credential(e, cr), enc_coin(e, Coin(dep))
        case ConwayUnRegCert(cr, dep) if dep is not None:
            e.encode_list_len(3), e.encode_word(8), enc_credential(e, cr), enc_coin(e, Coin(dep))
        case ConwayDelegCert(cr, d):
            e.encode_list_len(3), e.encode_word(9), enc_credential(e, cr), enc_drep(e, d.drep)
        case ConwayAuthCommitteeHotKey(cold, hot):
            (
                e.encode_list_len(3),
                e.encode_word(14),
                enc_credential(e, cold),
                enc_credential(e, hot),
            )
        case ConwayResignCommitteeColdKey(cold, a):
            (
                e.encode_list_len(3),
                e.encode_word(15),
                enc_credential(e, cold),
                encode_null_maybe(e, enc_anchor, a),
            )
        case ConwayRegDRep(cr, dep, a):
            e.encode_list_len(4), e.encode_word(16), enc_credential(e, cr), enc_coin(e, Coin(dep))
            encode_null_maybe(e, enc_anchor, a)
        case ConwayUnRegDRep(cr, dep):
            e.encode_list_len(3), e.encode_word(17), enc_credential(e, cr), enc_coin(e, Coin(dep))
        case ConwayUpdateDRep(cr, a):
            (
                e.encode_list_len(3),
                e.encode_word(18),
                enc_credential(e, cr),
                encode_null_maybe(e, enc_anchor, a),
            )
        case _:
            raise TypeError(c)


def balance(case: dict[str, Any]) -> tuple[int, int]:
    """``(deposits, refunds)`` of the certificates and proposals, as the ledger counts them.

    The key deposit per ``reg`` (all are of unregistered credentials here), the stored
    deposit per ``unreg`` (Shelley TxCert.hs:670-720); the DRep deposit parameter per
    ``RegDRep``; the certificate's refund per ``UnRegDRep`` (Conway TxCert.hs:874-904);
    the gov-action deposit parameter per proposal (``conwayProposalsDeposits``).
    """
    deposits = refunds = 0
    for s in case.get("certs", []):
        match s[0]:
            case "reg":
                deposits += KEY_DEPOSIT
            case "unreg":
                refunds += KEY_DEPOSIT
            case "regdrep":
                deposits += DREP_DEPOSIT
            case "unregdrep":
                refunds += s[2]
    if "refunds" in case:  # set where a certificate refunds other than the above
        refunds = case["refunds"]
    return deposits + GOV_DEPOSIT * len(case.get("props", [])), refunds


def signers(case: dict[str, Any]) -> list[str]:
    """Every key a case names (extra vkey witnesses are allowed; the needed ones are there)."""
    names = {"pay"}
    for s in case.get("certs", []):
        names.add(s[1])
    for n, _net, _amt in case.get("wdrls", []):
        names.add(n)
    for (_kind, name), _g, _v in case.get("votes", []):
        names.add(name)
    return sorted(names)


def pay_address() -> bytes:
    """An enterprise testnet address of the ``pay`` key (header 0x60)."""
    return b"\x60" + bytes(kh("pay"))


@gv._with_account_address_codec
def tx_body(case: dict[str, Any], pv: int) -> bytes:
    """``{0: inputs, 1: outputs, 2: fee, 4: certs, 5: withdrawals, 19: votes, 20: proposals}``
    spending the funding output (Conway TxBody.hs:600-616; the certificates and the
    proposals are ``OSet``: tag 258 then the list; the withdrawals a map in ``Map`` order).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.core.address import serialise_account_address
    from vibe.cardano.ledger.eras.conway.governance import _wire
    from vibe.cardano.ledger.eras.conway.governance._wire import account_address_key

    props, vps = gv.signal(case, pv)
    certs = typed_certs(case.get("certs", []))
    wd = withdrawals(case)
    deposits, refunds = balance(case)
    change = FUNDS - FEE - deposits + refunds + sum(wd.values())
    n = 3 + sum(map(bool, (certs, wd, vps.procedures, props)))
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
    if certs:
        b.encode_word(4), b.encode_tag(258), b.encode_list_len(len(certs))
        for c in certs:
            enc_cert(b, c)
    if wd:
        b.encode_word(5), b.encode_map_len(len(wd))
        for a in sorted(wd, key=account_address_key):
            b.encode_bytes(serialise_account_address(a)), b.encode_word(wd[a])
    if vps.procedures:
        b.encode_word(19), b.encode_pre_encoded(_wire.enc_voting_procedures(vps))
    if props:
        b.encode_word(20), b.encode_tag(258), b.encode_list_len(len(props))
        for p in props:
            b.encode_pre_encoded(_wire.enc_proposal_procedure(p))
    return b.result()


def build_tx(case: dict[str, Any], pv: int) -> bytes:
    """``[body, {0: vkey witnesses}, true, null]``."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder

    body = tx_body(case, pv)
    txid = hashlib.blake2b(body, digest_size=32).digest()
    names = signers(case)
    t = Encoder(Version(11))
    t.encode_list_len(4)
    t.encode_pre_encoded(body)
    t.encode_map_len(1), t.encode_word(0), t.encode_tag(258), t.encode_list_len(len(names))
    for n in names:
        t.encode_list_len(2), t.encode_bytes(vkey(n)), t.encode_bytes(sign(n, txid))
    t.encode_bool(True), t.encode_null()
    return t.result()


# -- the set-up state -------------------------------------------------------------------------


def setup_nes(nes: Any, pv: int) -> Any:
    """The set-up ``NewEpochState`` (see the module doc)."""
    from vibe.cardano.ledger.core.base_types import EpochInterval, ProtVer
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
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
        cpp_gov_action_lifetime=EpochInterval(gv.LIFETIME),
        cpp_gov_action_deposit=CompactCoin(GOV_DEPOSIT),
        cpp_d_rep_deposit=CompactCoin(DREP_DEPOSIT),
        cpp_d_rep_activity=EpochInterval(DREP_ACTIVITY),
    )
    pp_bytes = pp.to_cbor()
    if ConwayPParams.from_cbor(pp_bytes, 11) != pp:
        raise ValueError("ConwayPParams does not round-trip")
    gov = us.utxos_gov_state
    if not isinstance(gov, UndecodedGovState):
        raise TypeError(type(gov).__name__)
    fields = gv.split_gov_state(gov.raw)
    for i, b in gv.gov_fields(pv).items():
        fields[i] = b
    fields[3] = pp_bytes
    gov2 = dc.replace(gov, raw=b"\x87" + b"".join(fields))

    cs = ls.ls_cert_state
    accounts = cs.dstate.ds_accounts.with_delta(
        {
            cred(n): ConwayAccountState(
                CompactCoin(bal), CompactCoin(KEY_DEPOSIT), None, None if d is None else drep(d)
            )
            for n, (bal, d) in ACCOUNTS.items()
        }
    )
    dreps = cs.vstate.vs_dreps.copy()
    dreps.apply_delta(
        {
            cred(n): DRepState(exp, None, CompactCoin(dep), frozenset(cred(c) for c in delegs))
            for n, (exp, dep, delegs) in DREPS.items()
        }
    )
    vs2 = dc.replace(
        cs.vstate,
        vs_dreps=dreps,
        vs_committee_state=gv.committee_state(),
        vs_num_dormant_epochs=DORMANT,
    )
    cs2 = dc.replace(
        cs,
        conway_cert_d_state=dc.replace(cs.dstate, ds_accounts=accounts),
        conway_cert_v_state=vs2,
    )
    added = (
        len(ACCOUNTS) * KEY_DEPOSIT
        + sum(dep for _e, dep, _d in DREPS.values())
        + len(gv.SEEDS) * GOV_DEPOSIT
    )
    us2 = dc.replace(us, utxos_gov_state=gov2, utxos_deposited=us.utxos_deposited + Coin(added))
    ls2 = dc.replace(ls, ls_cert_state=cs2, ls_utxo_state=us2)
    return dc.replace(nes, nes_es=dc.replace(es, es_l_state=ls2))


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


def cert_state_slice(nes_cbor: bytes) -> bytes:
    """The ``CertState`` bytes inside a ``NewEpochState`` (``deleg_pool_vectors``)."""
    from vibe.tools.oracle.deleg_pool_vectors import cert_state_slice as slice_

    return slice_(nes_cbor)


# -- the cases ----------------------------------------------------------------------------------

D = DREP_DEPOSIT
K = KEY_DEPOSIT
INFO = [{"a": ["info"]}]


def _c(*certs: list[Any], **kw: Any) -> dict[str, Any]:
    return {"certs": list(certs), **kw}


CASES: list[tuple[str, dict[str, Any]]] = [
    # DRep registration (GovCert.hs:212-232)
    ("r01-regdrep", _c(["regdrep", "n1", D, None])),
    ("r02-regdrep-anchor", _c(["regdrep", "n1", D, "drep-n1"])),
    ("r03-regdrep-wrong-deposit", _c(["regdrep", "n1", D + 1, None])),
    ("r04-regdrep-zero-deposit", _c(["regdrep", "n1", 0, None])),
    ("r05-regdrep-already-registered", _c(["regdrep", "d1", D, None])),
    ("r06-regdrep-registered-wrong-deposit", _c(["regdrep", "d1", D - 1, "x"])),
    ("r07-regdrep-twice", _c(["regdrep", "n1", D, None], ["regdrep", "n1", D, "again"])),
    # DRep unregistration (GovCert.hs:233-256)
    ("r08-unregdrep-old-deposit", _c(["unregdrep", "d3", OLD_DREP_DEPOSIT])),
    ("r09-unregdrep-current-deposit-for-old", _c(["unregdrep", "d3", D])),
    ("r10-unregdrep-unregistered", _c(["unregdrep", "n1", D])),
    ("r11-unregdrep-clears-delegations", _c(["unregdrep", "d1", D])),
    ("r12-unregdrep-clears-stale-delegations", _c(["unregdrep", "d2", D])),
    ("r13-unregdrep-twice", _c(["unregdrep", "d1", D], ["unregdrep", "d1", 0])),
    (
        "r14-unregdrep-wrong-refund-then-reg",
        _c(["unregdrep", "d3", 7], ["regdrep", "d3", D, None]),
    ),
    # DRep update (GovCert.hs:257-273)
    ("r15-updrep", _c(["updrep", "d1", "drep-d1"])),
    ("r16-updrep-expired", _c(["updrep", "d2", None])),
    ("r17-updrep-unregistered", _c(["updrep", "n1", None])),
    (
        "r18-reg-update-unreg",
        _c(["regdrep", "n1", D, None], ["updrep", "n1", "u"], ["unregdrep", "n1", D]),
    ),
    ("r19-unreg-then-update", _c(["unregdrep", "d1", D], ["updrep", "d1", None])),
    # Committee hot keys and resignations (GovCert.hs:190-208, 274-276)
    ("c01-auth-member", _c(["auth", "c1", "h5"])),
    ("c02-auth-member-same-hot-key", _c(["auth", "c2", "h2"])),
    ("c03-auth-non-member-with-hot-key", _c(["auth", "c3", "h6"])),
    ("c04-auth-resigned-member", _c(["auth", "c4", "h7"])),
    ("c05-auth-proposed-member", _c(["auth", "x9", "h8"])),
    ("c06-auth-unknown", _c(["auth", "n1", "h9"])),
    ("c07-resign-member", _c(["resign", "c1", None])),
    ("c08-resign-member-anchor", _c(["resign", "c2", "resign-c2"])),
    ("c09-resign-resigned", _c(["resign", "c4", None])),
    ("c10-resign-unknown", _c(["resign", "n1", None])),
    ("c11-resign-proposed-member", _c(["resign", "x9", None])),
    ("c12-resign-non-member", _c(["resign", "c3", None])),
    ("c13-resign-then-auth", _c(["resign", "c2", None], ["auth", "c2", "h5"])),
    (
        "c14-three-unknown-or-resigned",
        _c(["auth", "c3", "h5"], ["auth", "c4", "h6"], ["resign", "n1", None]),
    ),
    ("c15-auth-then-resign-proposed", _c(["auth", "x9", "h8"], ["resign", "x9", None])),
    # CERTS order: later certificates see earlier ones; failures across certificates
    (
        "o01-every-govcert-tag-and-deleg",
        _c(
            ["reg", "n2", K],
            ["regdrep", "n1", D, "drep-n1"],
            ["deleg", "n2", ["key", "n1"]],
            ["updrep", "n1", None],
            ["auth", "c1", "h5"],
            ["resign", "c2", None],
            ["unregdrep", "d3", OLD_DREP_DEPOSIT],
        ),
    ),
    (
        "o02-five-failures",
        _c(
            ["regdrep", "d1", 1, None],
            ["unregdrep", "n1", D],
            ["auth", "n2", "h1"],
            ["updrep", "n3", None],
        ),
    ),
    (
        "o03-deleg-and-govcert-failures",
        _c(["deleg", "s4", ["key", "d9"]], ["unregdrep", "d2", 1], ["regdrep", "d2", D, None]),
    ),
    ("o04-reg-then-delegate", _c(["regdrep", "n1", D, None], ["deleg", "s4", ["key", "n1"]])),
    ("o05-delegate-then-reg", _c(["deleg", "s4", ["key", "n1"]], ["regdrep", "n1", D, None])),
    ("o06-unreg-then-delegate", _c(["unregdrep", "d1", D], ["deleg", "s4", ["key", "d1"]])),
    ("o07-redelegate-then-unreg-old", _c(["deleg", "s1", ["key", "d3"]], ["unregdrep", "d1", D])),
    (
        "o08-unreg-account-then-unreg-drep",
        _c(["unreg", "s1", K], ["unregdrep", "d1", D]),
    ),
    # Withdrawals (LEDGER, Ledger.hs:388-403; Account.hs:198-278)
    ("w01-withdraw-full", {"wdrls": [["s2", 0, 3_000_000]]}),
    ("w02-withdraw-not-drep-delegated", {"wdrls": [["s4", 0, 4_000_000]]}),
    ("w03-withdraw-partial", {"wdrls": [["s2", 0, 1_000_000]]}),
    ("w04-withdraw-unregistered", {"wdrls": [["n1", 0, 0]]}),
    ("w05-withdraw-wrong-network", {"wdrls": [["s2", 1, 3_000_000]], "utxo": True}),
    ("w06-withdraw-abstain", {"wdrls": [["s5", 0, 2_500_000]]}),
    ("w07-withdraw-no-confidence", {"wdrls": [["s6", 0, 1_000_000]]}),
    ("w08-withdraw-zero-balance", {"wdrls": [["s3", 0, 0]]}),
    ("w09-withdraw-then-unreg", {"wdrls": [["s2", 0, 3_000_000]], "certs": [["unreg", "s2", K]]}),
    ("w10-unreg-with-balance", _c(["unreg", "s2", K])),
    (
        "w11-every-withdrawal-failure",
        {"wdrls": [["s2", 0, 3_000_001], ["s4", 0, 4_000_000], ["n1", 0, 5], ["n2", 0, 0]]},
    ),
    (
        "w12-withdraw-then-unreg-drep",
        {"wdrls": [["s2", 0, 3_000_000]], "certs": [["unregdrep", "d2", D]]},
    ),
    (
        "w13-delegate-in-the-same-tx",
        {"wdrls": [["s4", 0, 4_000_000]], "certs": [["deleg", "s4", ["key", "d1"]]]},
    ),
    (
        "w14-withdraw-and-cert-failures",
        {"wdrls": [["s2", 0, 1], ["n1", 0, 0]], "certs": [["regdrep", "d1", D, None]]},
    ),
    # DRep expiries LEDGER updates before CERTS (Certs.hs:227-307)
    ("v01-drep-vote", {"votes": [[["drep", "d1"], "G0", 1]]}),
    ("v02-proposal-dormant-bump", {"props": INFO}),
    ("v03-proposal-and-vote", {"props": INFO, "votes": [[["drep", "d2"], "G0", 1]]}),
    (
        "v04-vote-and-regdrep",
        {"votes": [[["drep", "d1"], "G0", 0]], "certs": [["regdrep", "n1", D, None]]},
    ),
    ("v05-vote-unregistered-drep", {"votes": [[["drep", "d9"], "G0", 1]]}),
    (
        "v06-vote-and-unregdrep",
        {"votes": [[["drep", "d1"], "G0", 1]], "certs": [["unregdrep", "d1", D]]},
    ),
    ("v07-proposal-and-updrep", {"props": INFO, "certs": [["updrep", "d2", None]]}),
    ("v08-proposal-and-regdrep", {"props": INFO, "certs": [["regdrep", "n1", D, None]]}),
    (
        "v09-two-drep-votes-and-cc-vote",
        {
            "votes": [
                [["drep", "d1"], "G0", 1],
                [["drep", "d3"], "G2", 0],
                [["cc", "h1"], "G0", 1],
            ]
        },
    ),
]


#: Account registration orderings in one transaction (DELEG, Conway Rules/Deleg.hs): the
#: ``[UnReg, Reg]`` and ``[Reg, UnReg]`` differential of M7.4.11's card. ``s1`` (no
#: balance, delegated to ``d1``), ``s3`` (no balance, to ``d2``) and ``s4`` (4 ADA, no
#: DRep) are registered; ``n2`` is not. (Three identical certificates in one transaction
#: are not a case: the certificates' ``OSet`` rejects a duplicate at decoding.)
ORDER_CASES: list[tuple[str, dict[str, Any]]] = [
    ("u01-unreg-then-reg", _c(["unreg", "s1", K], ["reg", "s1", K])),
    ("u02-reg-then-unreg-new", _c(["reg", "n2", K], ["unreg", "n2", K])),
    # an unregistered account's UnReg refunds nothing (``lookupDeposit`` fails)
    ("u03-unreg-unregistered-then-reg", _c(["unreg", "n2", K], ["reg", "n2", K], refunds=0)),
    ("u04-reg-registered-then-unreg", _c(["reg", "s1", K], ["unreg", "s1", K])),
    ("u05-unreg-with-balance-then-reg", _c(["unreg", "s4", K], ["reg", "s4", K])),
    ("u06-unreg-then-reg-expired-drep", _c(["unreg", "s3", K], ["reg", "s3", K])),
    (
        "u07-unreg-reg-then-delegate",
        _c(["unreg", "s1", K], ["reg", "s1", K], ["deleg", "s1", ["key", "d1"]]),
    ),
    ("u08-unreg-then-reg-wrong-deposit", _c(["unreg", "s1", K], ["reg", "s1", K + 1])),
    ("u09-unreg-wrong-refund-then-reg", _c(["unreg", "s1", K - 1], ["reg", "s1", K])),
]

SETS: dict[str, tuple[Path, list[tuple[str, dict[str, Any]]]]] = {
    "govcert": (VECTORS, CASES),
    "order": (VECTORS_ORDER, ORDER_CASES),
}


# -- running the oracle -----------------------------------------------------------------------


def compute(
    image: str | None = None, cases: Sequence[tuple[str, dict[str, Any]]] = CASES
) -> tuple[dict[int, dict[str, Any]], str, object]:
    """Every case at every protocol version: ``{pv: {"pre": bytes, "rows": [...]}}``."""
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
    from vibe.tools.oracle.ledger import SubprocessLedgerOracle, require_freezable

    snap = FIXTURE / "snapshot" / json.loads((FIXTURE / "chain.json").read_text())["snapshot"]
    cfg = str((FIXTURE / "env/configuration.yaml").resolve())
    work = Path(tempfile.mkdtemp(prefix="vibe-govcert-"))
    out: dict[int, dict[str, Any]] = {}
    kw = {} if image is None else {"image": image}
    try:
        with (
            gv.account_address_codec(),
            SubprocessLedgerOracle(
                mounts=[str(FIXTURE.resolve()), str(work.resolve())], **kw
            ) as oracle,
        ):
            for pv in PVS:
                path = write_setup_snapshot(snap, work / f"pv{pv}", pv)
                s = oracle.load_snapshot(str(path.resolve()), cfg)
                t = oracle.tick(s)
                pre = bytes.fromhex(str(oracle.digests_detailed(t, nes=True)["nes_cbor"]))
                pre_nes = nes_codec.decode_new_epoch_state(pre, nes_codec.CONWAY)
                if pre_nes.nes_el != E:
                    raise ValueError(f"the ticked state is in epoch {pre_nes.nes_el}, not {E}")
                rows = []
                for name, case in cases:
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
                        row["post_cert_state"] = cert_state_slice(post).hex()
                        row["post_proposals"] = gv.proposals_slice(post).hex()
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
    p.add_argument("--set", choices=sorted(SETS), default="govcert", help="the vector set")
    args = p.parse_args(argv)
    vectors, cases = SETS[args.set]
    meta_path = vectors / "meta.json"
    got, iid, target = compute(args.image, cases)
    files = {
        f"pv{pv}/{f}": data
        for pv, v in got.items()
        for f, data in (("pre.nes.cbor", v["pre"]), ("cases.jsonl", _rows_bytes(v["rows"])))
    }
    if args.check:
        bad = [
            f
            for f, data in files.items()
            if not (vectors / f).exists() or (vectors / f).read_bytes() != data
        ]
        meta = json.loads(meta_path.read_text())
        print(
            f"{len(cases)} cases x {len(PVS)} PVs; image {iid} "
            f"(frozen with {meta['oracle']['image_id']})"
        )
        if bad:
            print("differ:", *bad, sep="\n  ")
            return 1
        print("every vector agrees")
        return 0
    if meta_path.exists():
        raise SystemExit(
            f"{vectors.relative_to(REPO)} is frozen; frozen vectors are never rewritten"
        )
    for f, data in files.items():
        (vectors / f).parent.mkdir(parents=True, exist_ok=True)
        (vectors / f).write_bytes(data)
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
        "cases": [name for name, _ in cases],
        "summary": summary,
        "sha256": {f: hashlib.sha256(data).hexdigest() for f, data in files.items()},
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"froze {len(cases)} cases x {len(PVS)} PVs into {vectors.relative_to(REPO)}: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
