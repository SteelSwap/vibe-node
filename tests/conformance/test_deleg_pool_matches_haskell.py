"""DELEG and POOL against the 11.2.4 ledger's ``applyTx``, at PV 10 and PV 11 (m7.4.10).

The vectors (tests/conformance/vectors/ledger/deleg-pool/) were frozen by
``python -m vibe.tools.oracle.deleg_pool_vectors --run``: the ledger oracle loaded an
edited devnet snapshot per protocol version, ticked it to the mempool's slot
(``pre.nes.cbor`` is that ticked state) and applied each case's certificate-only
transaction to it. vibe decodes ``pre``, runs the case's certificates through its
DELEG and POOL (inside the test-only MEMPOOL > LEDGER > CERTS > CERT stand-ins of
``vibe.tools.oracle.certs_standin``; those rules are M7.4.11's and M7.4.21's) and must
give Haskell's verdict, the same failures as bytes in the same order, and for an
accepted transaction the same ``CertState`` bytes.

Every rejection must be CERTS failures only (the transactions are balanced and signed),
so the comparison covers the whole ``ApplyTxError``. Not compared: what UTXOW, UTXO and
GOV do to an accepted transaction (the UTxO, the fees and the deposit pot; M7.4.6,
M7.4.8, M7.4.21).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.core.state.state_map import StateMap, StateSet
from vibe.cardano.ledger.eras.conway.state.cert_state import enc_conway_cert_state
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
from vibe.cardano.ledger.state_store.store import StateStore
from vibe.tools.oracle import deleg_pool_vectors as vectors
from vibe.tools.oracle.certs_standin import apply_certs, enc_ledger_failure

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parent / "vectors/ledger/deleg-pool"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
CONWAY = nes_codec.CONWAY


def _file(rel: str) -> bytes:
    data = (VECTORS / rel).read_bytes()
    assert hashlib.sha256(data).hexdigest() == META["sha256"][rel], rel
    return data


def _rows(pv: int) -> list[dict[str, Any]]:
    return [json.loads(line) for line in _file(f"pv{pv}/cases.jsonl").decode().splitlines()]


CASES = [(pv, r["name"]) for pv in META.get("pvs", []) for r in _rows(pv)]


def _row(pv: int, name: str) -> dict[str, Any]:
    return next(r for r in _rows(pv) if r["name"] == name)


def haskell_failures(err_cbor: bytes) -> list[bytes]:
    """The ``ApplyTxError``'s failures, each as its bytes: ``[[6, [f, ...]]]``
    (the hard-fork envelope at NodeToClientV_23; era index 6 is Conway).
    """
    d = VersionedDecoder(err_cbor, CONWAY.version)
    assert d.decode_list_len() == 1
    assert d.decode_list_len() == 2
    assert d.decode_word() == 6
    n = d.decode_list_len()
    return [d.with_slice(lambda d: d.skip_term())[1] for _ in range(n)]


def _bytes(fn: Any, v: Any) -> bytes:
    e = Encoder(CONWAY.version)
    fn(e, v)
    return e.result()


def _check(pv: int, name: str, store: Any = None) -> Any:
    row = _row(pv, name)
    pre = nes_codec.decode_new_epoch_state(_file(f"pv{pv}/pre.nes.cbor"), CONWAY, store)
    pp = cur_pparams_epoch_state(pre.nes_es)
    assert pp.cpp_protocol_version.major == pv
    cs = pre.nes_es.es_l_state.ls_cert_state
    # The frozen transaction is exactly this spec's (the keys and signatures are
    # deterministic), so the certificates vibe judges are the ones Haskell judged.
    assert vectors.build_tx(row["certs"], cs).hex() == row["tx"]
    got, failures, _ = apply_certs(pp, pre.nes_el, cs, vectors.typed_certs(row["certs"]))
    assert (not failures) == row["accepted"], (row["era_err_text"], failures)
    if row["accepted"]:
        assert _bytes(enc_conway_cert_state, got).hex() == row["post_cert_state"]
    else:
        assert row["stage"] == "applyTx"
        want = haskell_failures(bytes.fromhex(row["err_cbor"]))
        assert all(f[:2] == b"\x82\x02" for f in want), "only ConwayCertsFailure"
        assert [_bytes(enc_ledger_failure, f) for f in failures] == want
    return pre, got


@pytest.mark.parametrize(("pv", "name"), CASES)
def test_deleg_pool_equals_the_ledger(pv: int, name: str) -> None:
    _check(pv, name)


@pytest.mark.parametrize(("pv", "name"), [c for c in CASES if _row(*c)["accepted"]])
def test_deleg_pool_on_the_state_store_takes_point_updates(
    pv: int, name: str, tmp_path: Path
) -> None:
    """The same, with the accounts, the DReps and every delegator set in a ``StateStore``.

    The rules must keep each store-backed map and set in the store (``with_delta`` /
    ``apply_delta``, one row per ``Set.insert`` / ``Set.delete``, Deleg.hs:346, 368, 280-281,
    347, 373): a set rebuilt in memory (a ``frozenset``) fails here. A pool registered by
    the transaction itself starts with an in-memory empty set (``mempty``, Pool.hs:275).
    """
    with StateStore.open(tmp_path) as store:
        pre, got = _check(pv, name, store)
        cs0 = pre.nes_es.es_l_state.ls_cert_state
        assert isinstance(cs0.dstate.ds_accounts.ca_states, StateMap)
        assert type(got.dstate.ds_accounts.ca_states) is type(cs0.dstate.ds_accounts.ca_states)
        assert type(got.vstate.vs_dreps) is type(cs0.vstate.vs_dreps)
        for pid, sps in got.pstate.ps_stake_pools.items():
            if pid in cs0.pstate.ps_stake_pools:
                assert isinstance(sps.sps_delegators, StateSet), pid
        for d, st in got.vstate.vs_dreps.items():
            assert isinstance(st.drep_delegs, StateSet), d


def test_the_vectors_are_not_vacuous() -> None:
    """All three PVs, every DELEG and POOL failure constructor, and the PV 10 and 11 gates."""
    if not CASES:
        pytest.skip("deleg-pool vectors not recorded")
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert sorted(META["pvs"]) == [9, 10, 11]
    texts = {pv: " ".join(r["era_err_text"] or "" for r in _rows(pv)) for pv in META["pvs"]}
    for ctor in (
        "DelegAccountAlreadyRegistered",
        "StakeKeyNotRegisteredDELEG",
        "StakeKeyHasNonZeroAccountBalanceDELEG",
        "DelegateeDRepNotRegisteredDELEG",
        "DelegateeStakePoolNotRegisteredDELEG",
        "StakePoolNotRegisteredOnKeyPOOL",
        "StakePoolRetirementWrongEpochPOOL",
        "StakePoolCostTooLowPOOL",
        "WrongNetworkPOOL",
        "PoolMedataHashTooBig",
    ):
        assert ctor in texts[10] and ctor in texts[11], ctor
        # The bootstrap phase has no DRep check on a delegation (Deleg.hs:228).
        assert (ctor in texts[9]) == (ctor != "DelegateeDRepNotRegisteredDELEG"), ctor
    # hardforkConwayDELEGIncorrectDepositsAndRefunds and
    # hardforkConwayDisallowDuplicatedVRFKeys: PV 11 only.
    for ctor in ("DepositIncorrectDELEG", "RefundIncorrectDELEG", "VRFKeyHashAlreadyRegistered"):
        assert ctor not in texts[10] and ctor in texts[11], ctor
    assert "IncorrectDepositDELEG" in texts[10] and "IncorrectDepositDELEG" not in texts[11]
    assert "IncorrectDepositDELEG" in texts[9]
    for ctor in ("DepositIncorrectDELEG", "RefundIncorrectDELEG", "VRFKeyHashAlreadyRegistered"):
        assert ctor not in texts[9], ctor
    for pv in META["pvs"]:
        rows = _rows(pv)
        assert (
            sum(r["accepted"] for r in rows) >= 20 and sum(not r["accepted"] for r in rows) >= 20
        )
