"""The Babbage UTXOS script checks Conway's UTXOS runs: ``expectScriptsToPass`` and the invalid branch.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9), from
vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/Rules/Utxos.hs
(``Utxos.hs`` below):

* :func:`expect_scripts_to_pass`: ``expectScriptsToPass`` (:130-155), the phase-2-valid
  check: the collect step must succeed, then (labelled ``2phase``, and only while the
  rule has no failure) every script must pass, else ``ValidationTagMismatch
  Phase2Valid (FailedUnexpectedly …)``;
* :func:`babbage_eval_scripts_tx_invalid`: ``babbageEvalScriptsTxInvalid`` (:192-222),
  the phase-2-invalid check: the scripts must fail, else ``ValidationTagMismatch
  Phase2Invalid PassedUnexpectedly``.

Both are generic in Haskell over ``InjectRuleFailure "UTXOS" AlonzoUtxosPredFailure era``
and ``InjectRuleEvent "UTXOS" AlonzoUtxosEvent era``; the caller passes the era's
injections (Conway's: ``alonzoToConwayUtxosPredFailure``/``alonzoToConwayUtxosEvent``,
Conway/Rules/Utxos.hs:90-108). Unlike Alonzo's ``scriptsTransition`` (Alonzo
Rules/Utxos.hs:168-187), every ``CollectError`` is kept, ``BadTranslation`` included
(``?!:`` on the whole ``Either``).

The scripts come from the transaction's annotation (``plutusScriptsWithContextStAnnTx``,
Alonzo/UTxO.hs:206-214), read lazily (the collect check is a ``Predicate`` clause, skipped
unforced under ``ValidateNone``), and run through the phase-2 seam
(:func:`vibe.cardano.ledger.eras.alonzo.plutus.evaluate.eval_plutus_scripts`, Conway's
real evaluator since M7.4.9b). Babbage's
own ``utxosTransition`` and ``babbageEvalScriptsTxValid`` (:104-126, :157-190) run the PPUP
sub-rule for Babbage and are not ported.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.ledger.core.plutus.evaluate import CollectErrors as CollectResultErrors
from vibe.cardano.ledger.core.plutus.evaluate import Fails, Passes
from vibe.cardano.ledger.eras.alonzo.rules import utxos as alonzo
from vibe.cardano.ledger.small_steps import Rule

__all__ = ["babbage_eval_scripts_tx_invalid", "expect_scripts_to_pass"]

Inject = Callable[[Any], Any]


def _collect_left(scripts_with_context: Any) -> tuple[Any, ...] | None:
    """The ``Left`` errors of ``plutusScriptsWithContextStAnnTx``, ``None`` for ``Right``."""
    if isinstance(scripts_with_context, CollectResultErrors):
        return scripts_with_context.errors
    return None


def expect_scripts_to_pass(
    r: Rule, st_ann_tx: Any, inject_failure: Inject, inject_event: Inject
) -> None:
    """``expectScriptsToPass stAnnTx`` (Utxos.hs:130-155).

    ``(() <$ scriptsWithContextEither) ?!: (injectFailure . Alonzo.CollectErrors)``, then
    ``when2Phase $ whenFailureFree $ forM_ scriptsWithContextEither``: on ``Fails _ fs``
    the failure ``ValidationTagMismatch (tx ^. isPhase2ValidTxL) (FailedUnexpectedly
    (scriptFailureToFailureDescription <$> fs))``; on ``Passes ps`` one
    ``SuccessfulPlutusScriptsEvent ps`` when ``ps`` is not empty.
    """
    from vibe.cardano.ledger.eras.alonzo.plutus.evaluate import eval_plutus_scripts

    tx = st_ann_tx.tx
    # The annotation's field is lazy: read only when the predicate or the labelled clause runs.
    r.check_either(
        lambda: _collect_left(st_ann_tx.plutus_scripts_with_context),
        lambda errs: inject_failure(alonzo.CollectErrors(tuple(errs))),
    )

    def evaluate() -> None:
        swc = st_ann_tx.plutus_scripts_with_context
        if _collect_left(swc) is not None:  # forM_ over a Left does nothing
            return
        res = eval_plutus_scripts(tuple(swc))
        if isinstance(res, Fails):
            descriptions = tuple(
                alonzo.script_failure_to_failure_description(f) for f in res.failures
            )
            r.fail_because(
                inject_failure(
                    alonzo.ValidationTagMismatch(
                        tx.is_valid, alonzo.FailedUnexpectedly(descriptions)
                    )
                )
            )
        elif isinstance(res, Passes) and res.pwcs:
            r.tell_event(inject_event(alonzo.SuccessfulPlutusScriptsEvent(res.pwcs)))

    alonzo.when_2phase(r, lambda: r.when_failure_free(evaluate))


def babbage_eval_scripts_tx_invalid(
    r: Rule, st_ann_tx: Any, inject_failure: Inject, inject_event: Inject
) -> None:
    """``babbageEvalScriptsTxInvalid stAnnTx`` (Utxos.hs:192-222).

    The collect step as in :func:`expect_scripts_to_pass`; then, labelled and only
    while failure-free: ``Passes _`` is ``ValidationTagMismatch (tx ^. isPhase2ValidTxL)
    PassedUnexpectedly``; ``Fails ps fs`` emits ``SuccessfulPlutusScriptsEvent ps`` (when
    ``ps`` is not empty), then ``FailedPlutusScriptsEvent (scriptFailurePlutus <$> fs)``.

    With no Plutus script the scripts "pass" (``evalPlutusScripts [] = Passes []``): an
    ``IsValid False`` transaction without scripts fails here.
    """
    from vibe.cardano.ledger.eras.alonzo.plutus.evaluate import eval_plutus_scripts

    tx = st_ann_tx.tx
    r.check_either(
        lambda: _collect_left(st_ann_tx.plutus_scripts_with_context),
        lambda errs: inject_failure(alonzo.CollectErrors(tuple(errs))),
    )

    def evaluate() -> None:
        swc = st_ann_tx.plutus_scripts_with_context
        if _collect_left(swc) is not None:
            return
        res = eval_plutus_scripts(tuple(swc))
        if isinstance(res, Passes):
            r.fail_because(
                inject_failure(
                    alonzo.ValidationTagMismatch(tx.is_valid, alonzo.PassedUnexpectedly())
                )
            )
            return
        if res.pwcs:
            r.tell_event(inject_event(alonzo.SuccessfulPlutusScriptsEvent(res.pwcs)))
        r.tell_event(
            inject_event(alonzo.FailedPlutusScriptsEvent(tuple(f.plutus for f in res.failures)))
        )

    alonzo.when_2phase(r, lambda: r.when_failure_free(evaluate))
