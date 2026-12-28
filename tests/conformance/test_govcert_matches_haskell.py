"""CERTS, CERT, GOVCERT and LEDGER's withdrawal checks against 11.2.4's ``applyTx`` (m7.4.11).

The vectors (tests/conformance/vectors/ledger/govcert/) were frozen by
``python -m vibe.tools.oracle.govcert_vectors --run``: the ledger oracle loaded an edited
devnet snapshot per protocol version (DReps with delegators and an old deposit, accounts
with balances and DRep delegations, three dormant epochs, m7.4.12's committee and
proposals), ticked it to the mempool's slot (``pre.nes.cbor`` is that ticked state) and
applied each case's transaction of certificates, withdrawals, votes and proposals to it.

vibe decodes each frozen transaction with its own decoder (``decode_conway_tx``, m7.1.9:
the certificates in body order, the withdrawals, the procedures, the phase-2 flag), takes
the certificate state from ``pre`` and the committee, proposals and constitution from the
set-up spec (checked here to be exactly the bytes in ``pre``), runs the transaction
through the test-only MEMPOOL > LEDGER stand-ins of ``vibe.tools.oracle.certs_standin``
around vibe's CERTS and GOV (those two rules are M7.4.21's), and must give Haskell's
verdict, the same failures as bytes in the same order, and for an accepted transaction
the same ``CertState`` and ``Proposals`` bytes. UTXOW is not run: the transactions are
balanced and signed, and the one UTXO failure (``WrongNetworkWithdrawal``, a case marked
``utxo``) is left out of the comparison and checked to be the only one.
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
from vibe.cardano.ledger.eras.conway.governance.proposals import encode_proposals
from vibe.cardano.ledger.eras.conway.state.cert_state import enc_conway_cert_state
from vibe.cardano.ledger.eras.conway.tx import decode_conway_tx
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
from vibe.cardano.ledger.state_store.store import StateStore
from vibe.tools.oracle import gov_vectors as gv
from vibe.tools.oracle import govcert_vectors as vectors
from vibe.tools.oracle.certs_standin import LedgerSignal, apply_ledger, enc_ledger_failure

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

VECTORS = Path(__file__).resolve().parent / "vectors/ledger/govcert"
META = json.loads((VECTORS / "meta.json").read_text()) if (VECTORS / "meta.json").exists() else {}
CONWAY = nes_codec.CONWAY

#: ``ConwayGovCertPredFailure``'s constructors (Conway Rules/GovCert.hs:108-118).
GOVCERT_CTORS = (
    "ConwayDRepAlreadyRegistered",
    "ConwayDRepNotRegistered",
    "ConwayDRepIncorrectDeposit",
    "ConwayCommitteeHasPreviouslyResigned",
    "ConwayDRepIncorrectRefund",
    "ConwayCommitteeIsUnknown",
)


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


def check_row(pv: int, row: dict[str, Any], pre_cbor: bytes, store: Any = None) -> tuple[Any, Any]:
    """Run vibe on one frozen case; returns ``(pre, post cert state)``."""
    fields = gv.split_gov_state(gv.gov_state_slice(pre_cbor))
    for i, b in gv.gov_fields(pv).items():
        assert fields[i] == b, f"ConwayGovState field {i}"
    pre = nes_codec.decode_new_epoch_state(pre_cbor, CONWAY, store)
    pp = cur_pparams_epoch_state(pre.nes_es)
    assert pp.cpp_protocol_version.major == pv
    cs = pre.nes_es.es_l_state.ls_cert_state
    tx_bytes = bytes.fromhex(row["tx"])
    # The frozen transaction is exactly this spec's (the keys and signatures are
    # deterministic); vibe judges what its decoder reads from it.
    assert vectors.build_tx(row["case"], pv) == tx_bytes
    tx = decode_conway_tx(VersionedDecoder(tx_bytes, pv))
    body = tx.body.raw
    assert list(body.certs) == vectors.typed_certs(row["case"].get("certs", []))
    sig = LedgerSignal(
        certs=tuple(body.certs),
        withdrawals=body.withdrawals,
        voting_procedures=body.voting_procedures,
        proposal_procedures=tuple(body.proposal_procedures),
        is_valid=tx.is_valid,
    )
    got, props, failures, _ = apply_ledger(
        pp,
        pre.nes_el,
        cs,
        sig,
        committee=gv.committee(),
        proposals=gv.seeded_proposals(pv),
        guardrails_script_hash=gv.constitution().guardrails_script_hash,
        tx_id=tx.tx_id(),
    )
    assert (not failures) == row["accepted"], (row["era_err_text"], failures)
    if row["accepted"]:
        assert _bytes(enc_conway_cert_state, got).hex() == row["post_cert_state"]
        assert encode_proposals(props).hex() == row["post_proposals"]
    else:
        assert row["stage"] == "applyTx"
        want = haskell_failures(bytes.fromhex(row["err_cbor"]))
        utxow = [f for f in want if f[:2] == b"\x82\x01"]
        if row["case"].get("utxo"):
            assert len(utxow) == 1 and "WrongNetworkWithdrawal" in row["era_err_text"]
            want = [f for f in want if f[:2] != b"\x82\x01"]
        else:
            assert not utxow, "UTXOW failures only in a case marked utxo"
        assert [_bytes(enc_ledger_failure, f) for f in failures] == want
    return pre, got


def _check(pv: int, name: str, store: Any = None) -> tuple[Any, Any]:
    with gv.account_address_codec():
        return check_row(pv, _row(pv, name), _file(f"pv{pv}/pre.nes.cbor"), store)


@pytest.mark.parametrize(("pv", "name"), CASES)
def test_govcert_equals_the_ledger(pv: int, name: str) -> None:
    _check(pv, name)


@pytest.mark.parametrize(("pv", "name"), [c for c in CASES if _row(*c)["accepted"]])
def test_govcert_on_the_state_store_takes_point_updates(
    pv: int, name: str, tmp_path: Path
) -> None:
    """The same, with the accounts and the DReps in a ``StateStore``: GOVCERT, the
    withdrawal drain and the DRep-expiry updates must keep each store-backed map and set
    in the store (``with_delta`` / ``apply_delta``); a DRep registered by the transaction
    starts with an in-memory empty ``drepDelegs`` (``mempty``, GovCert.hs:225).
    """
    with StateStore.open(tmp_path) as store:
        pre, got = _check(pv, name, store)
        cs0 = pre.nes_es.es_l_state.ls_cert_state
        assert isinstance(cs0.dstate.ds_accounts.ca_states, StateMap)
        assert type(got.dstate.ds_accounts.ca_states) is type(cs0.dstate.ds_accounts.ca_states)
        assert type(got.vstate.vs_dreps) is type(cs0.vstate.vs_dreps)
        for d, st in got.vstate.vs_dreps.items():
            if d in cs0.vstate.vs_dreps:
                assert isinstance(st.drep_delegs, StateSet), d


def test_the_vectors_are_not_vacuous() -> None:
    """All three PVs; every GOVCERT constructor; the withdrawal failures and their gate."""
    if not CASES:
        pytest.skip("govcert vectors not recorded")
    assert META["oracle"]["target"] == "cardano-node 11.2.4"
    assert sorted(META["pvs"]) == [9, 10, 11]
    texts = {pv: " ".join(r["era_err_text"] or "" for r in _rows(pv)) for pv in META["pvs"]}
    for pv in META["pvs"]:
        for ctor in (
            *GOVCERT_CTORS,
            "ConwayWithdrawalsMissingAccounts",
            "ConwayIncompleteWithdrawals",
            "StakeKeyHasNonZeroAccountBalanceDELEG",
        ):
            assert ctor in texts[pv], (pv, ctor)
    # validateWithdrawalsDelegated: not in the bootstrap phase (Ledger.hs:393-394).
    assert "ConwayWdrlNotDelegatedToDRep" not in texts[9]
    assert (
        "ConwayWdrlNotDelegatedToDRep" in texts[10] and "ConwayWdrlNotDelegatedToDRep" in texts[11]
    )
    for pv in META["pvs"]:
        rows = _rows(pv)
        assert (
            sum(r["accepted"] for r in rows) >= 25 and sum(not r["accepted"] for r in rows) >= 25
        )
