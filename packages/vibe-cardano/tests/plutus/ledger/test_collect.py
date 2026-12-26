"""``collectPlutusScriptsWithContext`` for Conway (module 5.10): which scripts, in which order.

Haskell, at the 11.2.4 pin 8af7a3a9:

* ``getConwayScriptsNeeded`` (Conway/UTxO.hs:62-105): spending, withdrawing,
  certifying (``getScriptWitnessConwayTxCert``, Conway/TxCert.hs:808-830), minting,
  voting, proposing; each item indexed by its position in its whole collection (the
  one copy is UTXOW's ``conway/utxo.py``, read through ``collect.get_scripts_needed``
  since M7.4.9b, over the ledger's ``ConwayTx`` and in-state UTxO);
* ``scriptsWithContextFromLedgerTxInfoWithResult`` and its ``merge``
  (Alonzo/Plutus/Evaluate.hs:142-184): results come back reversed, every
  ``NoRedeemer`` is collected, and after the first failure no ``NoCostModel`` or
  ``BadTranslation`` is computed;
* ``evalPlutusScripts`` (:187-206) runs every script.

UTXOW rejects a transaction with a missing redeemer before UTXOS runs, so the
``NoRedeemer`` and merge-order cases are not reachable through ``applyTx`` and are
pinned here; the reachable ones are ``test_phase2_haskell.py``.
"""

from __future__ import annotations

import dataclasses

import pytest

from vibe.cardano.ledger.core.plutus.cost_models import CostModels
from vibe.cardano.ledger.core.plutus.evaluate import (
    CollectErrors,
    Fails,
    NoCostModel,
    NoRedeemer,
    PlutusWithContext,
    encode_collect_error,
)
from vibe.cardano.ledger.eras.alonzo.plutus import collect as C
from vibe.cardano.ledger.eras.alonzo.plutus.context import PurposeTag

from . import phase2_cases as P
from . import phase2_fixture as F
from .phase2_cases import ALWAYS, MINT_ALWAYS, V1, V2, V3, V3_FAIL, V3_FAIL_B, V3_INTEGER, Use


def _snap(drop: tuple = ()) -> F.Snapshot:
    snap = F.offline_snapshot(P.outputs())
    if drop:
        cms = snap.pparams.cpp_cost_models
        valid = {k: v for k, v in cms.valid.items() if k not in drop}
        pp = dataclasses.replace(
            snap.pparams, cpp_cost_models=CostModels(valid, dict(cms.unknown))
        )
        snap = F.Snapshot(snap.path, pp, snap.utxo)
    return snap


def _collect(
    snap: F.Snapshot, uses: list[Use], **kw
) -> tuple[PlutusWithContext, ...] | CollectErrors:
    tx = P.tx(snap, uses, **kw)
    return C.collect_plutus_scripts_with_context(
        P.epoch_info(), P.SYSTEM_START, snap.pparams, F.conway_tx(tx), snap.state_utxo
    )


def _needed(snap: F.Snapshot, uses: list[Use], **kw) -> list:
    tx = P.tx(snap, uses, **kw)
    return C.get_scripts_needed(snap.state_utxo, F.conway_tx(tx))


def test_contexts_come_back_in_reverse_order_of_the_needed_scripts() -> None:
    snap = _snap()
    uses = [Use(ALWAYS[V1], spend="v1"), Use(ALWAYS[V2], spend="v2"), Use(MINT_ALWAYS[V3])]
    needed = _needed(snap, uses)
    assert [p.tag for p, _ in needed] == [PurposeTag.SPENDING] * 2 + [PurposeTag.MINTING]
    got = _collect(snap, uses)
    assert isinstance(got, tuple)
    assert [p.script_hash for p in got] == [h for _, h in reversed(needed)]


def test_every_no_redeemer_is_collected_and_nothing_after_the_first_failure(monkeypatch) -> None:
    snap = _snap(drop=(V1,))
    calls: list[bytes] = []
    real = C.mk_plutus_with_context

    def spy(script, *a, **k):  # noqa: ANN001, ANN002, ANN003, ANN202
        calls.append(script.script_hash)
        return real(script, *a, **k)

    monkeypatch.setattr(C, "mk_plutus_with_context", spy)
    uses = [
        Use(ALWAYS[V3], spend="v3"),  # passes collection
        Use(ALWAYS[V1], spend="v1"),  # NoCostModel PlutusV1
        Use(V3_FAIL, spend="fail_a", redeemer=False),
        Use(V3_INTEGER),  # has a redeemer, after the failure: never translated
        Use(V3_FAIL_B, redeemer=False),
    ]
    needed = _needed(snap, uses)
    got = _collect(snap, uses)
    assert isinstance(got, CollectErrors)

    # Haskell's merge, step by step, over the needed list (Evaluate.hs:169-184).
    missing = {V3_FAIL.hash, V3_FAIL_B.hash}
    expect: list = []
    failed = False
    translated: list[bytes] = []
    for purpose, h in needed:
        if h in missing:  # gg (Left a) _: always collected
            expect = [NoRedeemer(purpose.to_as_item())] + (expect if failed else [])
            failed = True
        elif failed:  # gg (Right _) (Left cs) = Left cs: nothing computed
            continue
        elif h == ALWAYS[V1].hash:
            expect, failed = [NoCostModel(V1)], True
        else:
            translated.append(h)
    assert list(got.errors) == expect
    assert calls == translated
    assert sum(isinstance(e, NoRedeemer) for e in got.errors) == 2


def test_no_cost_model_before_a_missing_redeemer_is_kept() -> None:
    """Spending comes before minting: ``[NoRedeemer mint, NoCostModel PlutusV1]``."""
    snap = _snap(drop=(V1,))
    got = _collect(snap, [Use(ALWAYS[V1], spend="v1"), Use(V3_FAIL_B, redeemer=False)])
    assert isinstance(got, CollectErrors)
    assert [type(e) for e in got.errors] == [NoRedeemer, NoCostModel]
    assert got.errors[0].purpose.tag == PurposeTag.MINTING


def test_a_missing_redeemer_first_stops_the_cost_model_lookup() -> None:
    """``gg (Right _) (Left cs) = Left cs``: the PlutusV1 script after it is never looked at."""
    snap = _snap(drop=(V1,))
    got = _collect(snap, [Use(V3_FAIL, spend="fail_a", redeemer=False), Use(MINT_ALWAYS[V1])])
    assert isinstance(got, CollectErrors)
    assert [type(e) for e in got.errors] == [NoRedeemer]
    assert got.errors[0].purpose.tag == PurposeTag.SPENDING


def test_a_failure_drops_the_contexts_collected_before_it() -> None:
    snap = _snap(drop=(V1,))
    got = _collect(snap, [Use(ALWAYS[V3], spend="v3"), Use(MINT_ALWAYS[V1])])
    assert got == CollectErrors((NoCostModel(V1),))
    assert encode_collect_error(NoCostModel(V1)) == bytes([0x82, 0x02, 0x00])


def test_no_redeemer_encodes_its_purpose_as_item() -> None:
    snap = _snap()
    got = _collect(snap, [Use(MINT_ALWAYS[V3], redeemer=False)])
    assert isinstance(got, CollectErrors)
    (err,) = got.errors
    assert isinstance(err, NoRedeemer)
    pid = MINT_ALWAYS[V3].hash
    # [0, [1, policy]]: Sum tag 0, ConwayMinting tag 1 with its AsItem.
    assert encode_collect_error(err) == bytes([0x82, 0x00, 0x82, 0x01, 0x58, 0x1C]) + pid


def test_eval_runs_every_script_and_keeps_every_failure() -> None:
    snap = _snap()
    uses = [Use(V3_FAIL, spend="fail_a"), Use(V3_FAIL_B, spend="fail_b"), Use(V3_INTEGER)]
    got = _collect(snap, uses)
    assert isinstance(got, tuple)
    result = C.eval_plutus_scripts(got)
    assert isinstance(result, Fails)
    assert [f.plutus.script_hash for f in result.failures] == [p.script_hash for p in got]
    assert result.pwcs == ()


def test_evaluator_class_is_the_protocol() -> None:
    from vibe.cardano.ledger.core.plutus.evaluate import PlutusEvaluator

    ev: PlutusEvaluator = C.ConwayPlutusEvaluator()
    snap = _snap()
    tx = F.conway_tx(P.tx(snap, [Use(MINT_ALWAYS[V3])]))
    pwcs = ev.collect_plutus_scripts_with_context(
        P.epoch_info(), P.SYSTEM_START, snap.pparams, tx, snap.state_utxo
    )
    assert isinstance(pwcs, tuple)
    assert type(ev.eval_plutus_scripts(pwcs)).__name__ == "Passes"


# --- getConwayScriptsNeeded over every purpose ------------------------------------------


def _h(n: int) -> bytes:
    return bytes([n]) * 28


def test_scripts_needed_order_and_indices_over_all_purposes() -> None:
    """Spending, withdrawing, certifying, minting, voting, proposing; key credentials skipped."""
    snap = _snap()
    script_cred = lambda h: [1, h]  # noqa: E731
    key_cred = lambda h: [0, h]  # noqa: E731
    extra = {
        4: [
            [7, script_cred(_h(0x31)), 2_000_000],  # ConwayRegCert with a deposit: needed
            [0, script_cred(_h(0x32))],  # RegCert without a deposit: no witness
            [8, key_cred(_h(0x33)), 2_000_000],  # a key credential: no script
            [9, script_cred(_h(0x34)), [2]],  # ConwayDelegCert (vote abstain): needed
            [4, _h(0x35), 7],  # RetirePool: never a script
            [16, script_cred(_h(0x36)), 500_000_000, None],  # RegDRep: needed
        ],
        5: {bytes([0xF0]) + _h(0x21): 0, bytes([0xE0]) + _h(0x22): 0},
        19: {
            (4, _h(0x41)): {(bytes(32), 0): [1, None]},  # a stake pool: never a script
            (3, _h(0x42)): {(bytes(32), 0): [1, None]},  # a DRep script: needed
            (1, _h(0x43)): {(bytes(32), 0): [1, None]},  # a committee script: needed
        },
        20: [
            [0, bytes([0xE0]) + _h(0x51), [6], ["", bytes(32)]],  # InfoAction: no script
            [
                0,
                bytes([0xE0]) + _h(0x52),
                [0, None, {0: 44}, _h(0x53)],  # ParameterChange with a guardrails script
                ["", bytes(32)],
            ],
        ],
    }
    uses = [Use(ALWAYS[V2], spend="v2"), Use(MINT_ALWAYS[V3])]
    needed = _needed(snap, uses, extra_body=extra)
    got = [(int(p.tag), int(p.index), h) for p, h in needed]
    spend_ix = sorted(
        [P.KEY_IN, P.SPEND_IN["v2"]], key=lambda t: (bytes(t.transaction_id), int(t.index))
    ).index(P.SPEND_IN["v2"])
    assert got == [
        (0, spend_ix, ALWAYS[V2].hash),
        (3, 0, _h(0x21)),  # the script account sorts first (ScriptHashObj < KeyHashObj)
        (2, 0, _h(0x31)),
        (2, 3, _h(0x34)),
        (2, 5, _h(0x36)),
        (1, 0, MINT_ALWAYS[V3].hash),
        (4, 0, _h(0x43)),  # CommitteeVoter < DRepVoter < StakePoolVoter
        (4, 1, _h(0x42)),
        (5, 1, _h(0x53)),
    ]


@pytest.mark.parametrize("deposit", [None, 2_000_000])
def test_reg_cert_needs_a_witness_only_with_a_deposit(deposit) -> None:  # noqa: ANN001
    from vibe.cardano.ledger.core.credential import script_hash_obj
    from vibe.cardano.ledger.eras.conway.tx_cert import ConwayRegCert
    from vibe.cardano.ledger.eras.conway.utxo import get_script_witness_conway_tx_cert

    cert = ConwayRegCert(script_hash_obj(_h(1)), deposit)
    got = get_script_witness_conway_tx_cert(cert)
    assert (None if got is None else bytes(got)) == (None if deposit is None else _h(1))


def test_evaluator_takes_the_globals_system_start() -> None:
    """``Globals.systemStart`` (a ``SystemStart``; vibe's ``Globals`` holds the bare UTC
    ``datetime``) reaches the TxInfo's slot-to-POSIX translation of a validity interval.

    Regression (m7.4.25 transaction chain): LEDGERS passes ``globals.system_start``
    through ``mkStAnnTx`` to the M7.4.9b evaluator, and a Plutus transaction with an
    ``invalid_hereafter`` raised ``AttributeError`` there. The contexts equal those
    built from the same instant as POSIX seconds.
    """
    from datetime import UTC, datetime

    ev = C.ConwayPlutusEvaluator()
    snap = _snap()
    tx = F.conway_tx(P.tx(snap, [Use(MINT_ALWAYS[V3])], extra_body={3: 400}))
    start = datetime.fromtimestamp(int(P.SYSTEM_START), tz=UTC)
    got = ev.collect_plutus_scripts_with_context(
        P.epoch_info(), start, snap.pparams, tx, snap.state_utxo
    )
    want = ev.collect_plutus_scripts_with_context(
        P.epoch_info(), P.SYSTEM_START, snap.pparams, tx, snap.state_utxo
    )
    assert isinstance(got, tuple) and isinstance(want, tuple) and len(got) == 1
    assert got[0].args == want[0].args  # the redeemer and the script context, with its range
