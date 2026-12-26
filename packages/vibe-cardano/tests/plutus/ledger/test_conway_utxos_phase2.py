"""Conway UTXOS with the real phase 2 (M7.4.9b): collect, evaluate, judge.

Haskell (cardano-ledger 8af7a3a9):

* ``conwayEvalScriptsTxValid`` / ``utxosTransition`` (Conway/Rules/Utxos.hs:214-264) on
  ``expectScriptsToPass`` and ``babbageEvalScriptsTxInvalid``
  (Babbage/Rules/Utxos.hs:130-155, 192-222);
* ``collectPlutusScriptsWithContext`` and ``evalPlutusScripts``
  (Alonzo/Plutus/Evaluate.hs:83-119, 187-206);
* the lazy ``asatPlutusScriptsWithContext`` field (Alonzo/Tx.hs:607-617) and the
  ``?!:`` predicate that is not forced under ``ValidateNone``
  (small-steps Control/State/Transition/Extended.hs:715-717);
* ``PlutusFailure Text ByteString``'s lazy fields (Alonzo/Rules/Utxos.hs:259-261).

Every verdict here is the real evaluator's, on transactions built by the phase-2
fixture over the committed snapshot's ``PParams``; the Haskell oracle's verdicts for the
same shapes are tests/conformance/test_utxos_phase2_matches_haskell.py.
"""

from __future__ import annotations

from typing import Any

import pytest

from vibe.cardano.ledger.core.plutus.evaluate import Fails, Passes, ScriptFailure
from vibe.cardano.ledger.eras.alonzo.plutus import collect as C
from vibe.cardano.ledger.eras.alonzo.plutus import evaluate as seam
from vibe.cardano.ledger.eras.alonzo.rules import utxos as alonzo
from vibe.cardano.ledger.eras.alonzo.tx import mk_alonzo_st_ann_tx
from vibe.cardano.ledger.eras.conway.rules import utxos as conway
from vibe.cardano.ledger.small_steps import (
    GLOBAL_ASSERTION_POLICY,
    TRC,
    ApplySTSOpts,
    EventPolicy,
    STSFailures,
    ValidateAll,
    ValidateNone,
    apply_sts_opts_either,
)

from . import phase2_cases as P
from . import phase2_fixture as F

SNAP = F.offline_snapshot(P.outputs())


def _ann(tx_bytes: bytes) -> Any:
    tx = F.conway_tx(tx_bytes)
    return mk_alonzo_st_ann_tx(
        P.epoch_info(), P.SYSTEM_START, SNAP.pparams, SNAP.state_utxo, {}, tx
    )


def _utxos(st_ann_tx: Any, validation: Any = None) -> Any:
    opts = ApplySTSOpts(
        GLOBAL_ASSERTION_POLICY, validation or ValidateAll(), EventPolicy.EVENT_POLICY_RETURN
    )
    return apply_sts_opts_either(conway.UTXOS, opts, TRC(None, None, st_ann_tx))


def test_the_seam_is_the_real_evaluator() -> None:
    assert isinstance(seam.PHASE2, C.ConwayPlutusEvaluator)


# -- the four branches, with real scripts ---------------------------------------------


def test_a_passing_script_on_a_valid_tx_emits_the_success_event() -> None:
    ann = _ann(P.tx(SNAP, [P.Use(P.MINT_ALWAYS[P.V3])]))
    (pwc,) = ann.plutus_scripts_with_context
    assert _utxos(ann) == (None, (conway.SuccessfulPlutusScriptsEvent((pwc,)),))


def test_a_failing_script_on_a_valid_tx_is_failed_unexpectedly() -> None:
    ann = _ann(P.tx(SNAP, [P.Use(P.V3_FAIL)]))
    got = _utxos(ann)
    assert isinstance(got, STSFailures)
    (f,) = got.failures
    assert isinstance(f, conway.ValidationTagMismatch) and f.is_valid is True
    assert isinstance(f.description, alonzo.FailedUnexpectedly)
    (desc,) = f.description.failures
    assert isinstance(desc, alonzo.PlutusFailure)


def test_a_failing_script_on_an_invalid_tx_emits_both_events() -> None:
    ann = _ann(P.tx(SNAP, [P.Use(P.V3_FAIL)], is_valid=False))
    (pwc,) = ann.plutus_scripts_with_context
    assert _utxos(ann) == (None, (conway.FailedPlutusScriptsEvent((pwc,)),))


def test_a_passing_script_on_an_invalid_tx_is_passed_unexpectedly() -> None:
    ann = _ann(P.tx(SNAP, [P.Use(P.MINT_ALWAYS[P.V3])], is_valid=False))
    got = _utxos(ann)
    assert isinstance(got, STSFailures)
    assert got.failures == (conway.ValidationTagMismatch(False, alonzo.PassedUnexpectedly()),)


def test_a_transaction_without_scripts_collects_nothing() -> None:
    ann = _ann(P.tx(SNAP, []))
    assert ann.plutus_scripts_with_context == ()
    assert _utxos(ann) == (None, ())


def test_the_two_failing_scripts_keep_their_order() -> None:
    """``evalPlutusScripts`` stops at the first failure in collect's order (Evaluate.hs:187-206)."""
    ann = _ann(P.tx(SNAP, [P.Use(P.V3_FAIL, spend="fail_a"), P.Use(P.V3_FAIL_B, spend="fail_b")]))
    pwcs = ann.plutus_scripts_with_context
    assert len(pwcs) == 2
    result = seam.eval_plutus_scripts(pwcs)
    assert isinstance(result, Fails)
    assert result.failures[0].plutus == pwcs[0]


# -- laziness: Haskell's thunks, ported -----------------------------------------------


@pytest.fixture
def collect_calls(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    real = seam.collect_plutus_scripts_with_context

    def counting(*a: Any) -> Any:
        calls.append(1)
        return real(*a)

    monkeypatch.setattr(seam, "collect_plutus_scripts_with_context", counting)
    return calls


def test_the_annotation_does_not_collect_until_read(collect_calls: list[int]) -> None:
    ann = _ann(P.tx(SNAP, [P.Use(P.MINT_ALWAYS[P.V3])]))
    assert collect_calls == []
    first = ann.plutus_scripts_with_context
    assert ann.plutus_scripts_with_context is first
    assert collect_calls == [1]


def test_a_reapplication_never_collects(collect_calls: list[int]) -> None:
    """``ValidateNone``: no predicate is forced, so the TxInfo is never built."""
    ann = _ann(P.tx(SNAP, [P.Use(P.MINT_ALWAYS[P.V3])]))
    assert _utxos(ann, ValidateNone()) == (None, ())
    assert collect_calls == []


def test_a_validation_collects_once(collect_calls: list[int]) -> None:
    ann = _ann(P.tx(SNAP, [P.Use(P.MINT_ALWAYS[P.V3])]))
    _utxos(ann)
    assert collect_calls == [1]


def test_a_plutus_failure_does_not_build_its_text_until_read() -> None:
    """The text of a failure (``show (pretty pwcArgs)``, M7.8.10) is read only by the encoder."""
    ann = _ann(P.tx(SNAP, [P.Use(P.V3_FAIL)]))
    result = seam.eval_plutus_scripts(ann.plutus_scripts_with_context)
    assert isinstance(result, Fails)
    (failure,) = result.failures
    assert isinstance(failure, ScriptFailure)
    desc = alonzo.script_failure_to_failure_description(failure)  # does not raise
    assert len(desc.reconstruction) > 100
    with pytest.raises(NotImplementedError, match="pretty pwcArgs"):
        _ = desc.message


def test_an_eager_plutus_failure_is_its_values() -> None:
    a = alonzo.PlutusFailure("m", b"QUJD")
    b = alonzo.PlutusFailure(lambda: "m", lambda: b"QUJD")
    assert a == b and hash(a) == hash(b)
    assert (a.message, a.reconstruction) == ("m", b"QUJD")


def test_passes_is_the_evaluators_answer_for_nothing() -> None:
    assert isinstance(seam.eval_plutus_scripts(()), Passes)
