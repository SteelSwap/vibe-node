"""Conway's UTXOS rule: ``ConwayUtxosPredFailure``, ``ConwayUtxosEvent`` and ``utxosTransition``.

Ports, at the cardano-node 11.2.4 pins (cardano-ledger 8af7a3a9),
vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Utxos.hs
(``Utxos.hs`` below):

* ``ConwayUtxosPredFailure`` (:53-65): ``ValidationTagMismatch`` (tag 0) and
  ``CollectErrors`` (tag 1), with ``EncCBOR`` (:110-120): ``Sum C tag``, i.e.
  ``[tag, fields…]``;
* ``ConwayUtxosEvent`` (:67-70) and the injections from the Alonzo types
  (``alonzoToConwayUtxosPredFailure``, ``alonzoToConwayUtxosEvent``, :90-108; Conway's
  PPUP is ``VoidEraRule``, so ``UpdateFailure`` and ``AlonzoPpupToUtxosEvent`` cannot
  occur);
* the rule, :class:`UTXOS` (``instance STS (UTXOS era)``, :163-189): ``Environment = ()``,
  ``State = ()``, ``Signal = StAnnTx TopTx era``
  (:class:`~vibe.cardano.ledger.eras.alonzo.tx.AlonzoStAnnTx`), ``BaseM = ShelleyBase``,
  one transition rule, ``utxosTransition`` (:214-231): ``Phase2Valid`` runs
  ``conwayEvalScriptsTxValid`` (:233-249, which is ``Babbage.expectScriptsToPass``) and
  ``Phase2Invalid`` runs ``Babbage.babbageEvalScriptsTxInvalid``.

At this pin UTXOS only judges the scripts; it changes no state. The state update for both
branches is UTXO's ``Babbage.updateUTxOState`` after it
(:func:`vibe.cardano.ledger.eras.babbage.rules.utxo.update_utxo_state`, called from
``conwayUtxoTransition``, Conway/Rules/Utxo.hs:236-256), and UTXO embeds UTXOS
(``Embed (UTXOS era) (UTXO era)``: ``wrapFailed = UtxosFailure``, ``wrapEvent =
Alonzo.UtxosEvent``, Conway/Rules/Utxo.hs:302-310; :func:`embed_utxos_failure`,
:func:`embed_utxos_event`).

Phase 2 itself is behind one seam, :mod:`vibe.cardano.ledger.eras.alonzo.plutus.evaluate`,
whose :data:`~vibe.cardano.ledger.eras.alonzo.plutus.evaluate.PHASE2` is Conway's real
``collectPlutusScriptsWithContext``/``evalPlutusScripts``
(:class:`~vibe.cardano.ledger.eras.alonzo.plutus.collect.ConwayPlutusEvaluator`, M7.4.9b
over M7.5.10). The annotation's ``asatPlutusScriptsWithContext`` is built lazily, when
UTXOS's collect check first reads it, so a reapplication (``ValidateNone``) never builds
a ``TxInfo``.

Nothing on the live path calls this module before checkpoint C2.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.ledger.eras.alonzo.rules import utxos as alonzo
from vibe.cardano.ledger.small_steps import STS, Rule

__all__ = [
    "UTXOS",
    "CollectErrors",
    "ConwayUtxosEvent",
    "ConwayUtxosPredFailure",
    "FailedPlutusScriptsEvent",
    "SuccessfulPlutusScriptsEvent",
    "ValidationTagMismatch",
    "alonzo_to_conway_utxos_event",
    "alonzo_to_conway_utxos_pred_failure",
    "conway_eval_scripts_tx_valid",
    "embed_utxos_event",
    "embed_utxos_failure",
    "utxos_transition",
]


# ---------------------------------------------------------------------------
# ConwayUtxosPredFailure (Utxos.hs:53-65), CBOR (Utxos.hs:110-120)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ValidationTagMismatch:
    """``ValidationTagMismatch IsPhase2Valid Alonzo.TagMismatchDescription``: tag 0.

    ``is_valid`` is the transaction's flag; ``description`` an
    :data:`~vibe.cardano.ledger.eras.alonzo.rules.utxos.TagMismatchDescription`.
    ``Sum ValidationTagMismatch 0 !> To v !> To descr``: ``[0, bool, description]``.
    """

    TAG: ClassVar[int] = 0
    is_valid: bool
    description: alonzo.TagMismatchDescription

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(3)
        e.encode_word(self.TAG)
        e.encode_bool(self.is_valid)
        self.description.enc_cbor(e)


@dataclass(frozen=True, slots=True)
class CollectErrors:
    """``CollectErrors (NonEmpty (CollectError era))``: tag 1, ``[1, [errors…]]``.

    The errors' CBOR is module 5.10's ``encode_collect_error`` (Alonzo/Plutus/Context.hs:412-416).
    """

    TAG: ClassVar[int] = 1
    errors: tuple[Any, ...]

    def __post_init__(self) -> None:
        if not self.errors:
            raise ValueError("CollectErrors holds a NonEmpty list")

    def enc_cbor(self, e: Encoder) -> None:
        e.encode_list_len(2)
        e.encode_word(self.TAG)
        alonzo.enc_collect_errors(e, self.errors)


ConwayUtxosPredFailure = ValidationTagMismatch | CollectErrors
"""``data ConwayUtxosPredFailure era`` (Utxos.hs:53-65), ``TAG`` 0-1."""


def enc_conway_utxos_pred_failure(e: Encoder, f: ConwayUtxosPredFailure) -> None:
    """``EncCBOR (ConwayUtxosPredFailure era)`` (Utxos.hs:110-120)."""
    f.enc_cbor(e)


# ---------------------------------------------------------------------------
# ConwayUtxosEvent (Utxos.hs:67-70) and the Alonzo injections (Utxos.hs:90-108)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SuccessfulPlutusScriptsEvent:
    """``SuccessfulPlutusScriptsEvent (NonEmpty PlutusWithContext)``."""

    pwcs: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class FailedPlutusScriptsEvent:
    """``FailedPlutusScriptsEvent (NonEmpty PlutusWithContext)``."""

    pwcs: tuple[Any, ...]


ConwayUtxosEvent = SuccessfulPlutusScriptsEvent | FailedPlutusScriptsEvent
"""``data ConwayUtxosEvent era`` (Utxos.hs:67-70)."""


def alonzo_to_conway_utxos_pred_failure(
    f: alonzo.AlonzoUtxosPredFailure,
) -> ConwayUtxosPredFailure:
    """``alonzoToConwayUtxosPredFailure`` (Utxos.hs:90-98).

    ``UpdateFailure`` carries ``EraRuleFailure "PPUP" ConwayEra``, which is void
    (``absurdEraRule``): it cannot be built for Conway.
    """
    match f:
        case alonzo.ValidationTagMismatch(is_valid, description):
            return ValidationTagMismatch(is_valid, description)
        case alonzo.CollectErrors(errors):
            return CollectErrors(errors)
    raise TypeError(f"no Conway UTXOS failure for {type(f).__name__} (PPUP is void in Conway)")


def alonzo_to_conway_utxos_event(ev: alonzo.AlonzoUtxosEvent) -> ConwayUtxosEvent:
    """``alonzoToConwayUtxosEvent`` (Utxos.hs:100-108); the PPUP event is void in Conway."""
    match ev:
        case alonzo.SuccessfulPlutusScriptsEvent(pwcs):
            return SuccessfulPlutusScriptsEvent(pwcs)
        case alonzo.FailedPlutusScriptsEvent(pwcs):
            return FailedPlutusScriptsEvent(pwcs)
    raise TypeError(f"no Conway UTXOS event for {type(ev).__name__} (PPUP is void in Conway)")


# ---------------------------------------------------------------------------
# The rule (Utxos.hs:163-249)
# ---------------------------------------------------------------------------


def conway_eval_scripts_tx_valid(r: Rule) -> None:
    """``conwayEvalScriptsTxValid`` (Utxos.hs:233-249): ``Babbage.expectScriptsToPass stAnnTx``
    between the ``validBegin``/``validEnd`` trace events (event log only).
    """
    from vibe.cardano.ledger.eras.babbage.rules.utxos import expect_scripts_to_pass

    expect_scripts_to_pass(
        r,
        r.judgment_context().signal,
        alonzo_to_conway_utxos_pred_failure,
        alonzo_to_conway_utxos_event,
    )


def utxos_transition(r: Rule) -> None:
    """``utxosTransition`` (Utxos.hs:214-231): branch on ``tx ^. isPhase2ValidTxL``."""
    from vibe.cardano.ledger.eras.babbage.rules.utxos import babbage_eval_scripts_tx_invalid

    st_ann_tx = r.judgment_context().signal
    if st_ann_tx.tx.is_valid:
        conway_eval_scripts_tx_valid(r)
        return
    babbage_eval_scripts_tx_invalid(
        r, st_ann_tx, alonzo_to_conway_utxos_pred_failure, alonzo_to_conway_utxos_event
    )


class UTXOS(STS):
    """``instance STS (UTXOS ConwayEra)`` (Utxos.hs:163-189).

    ``Environment = ()`` and ``State = ()`` (pass ``None``), ``Signal = StAnnTx TopTx
    era``, ``PredicateFailure = ConwayUtxosPredFailure``, ``Event = ConwayUtxosEvent``;
    one transition rule, no initial rules, no assertions. The result is ``()`` (``None``).
    """

    name = "UTXOS"

    @classmethod
    def transition_rules(cls) -> Sequence[Callable[[Rule], Any]]:
        return (utxos_transition,)


def embed_utxos_failure(f: ConwayUtxosPredFailure) -> Any:
    """``wrapFailed = UtxosFailure`` of ``Embed (UTXOS era) (UTXO era)`` (Conway/Rules/Utxo.hs:302-310)."""
    from vibe.cardano.ledger.eras.conway.rules.utxo import UtxosFailure

    return UtxosFailure(f)


def embed_utxos_event(ev: ConwayUtxosEvent) -> Any:
    """``wrapEvent = Alonzo.UtxosEvent`` (Conway/Rules/Utxo.hs:302-310)."""
    from vibe.cardano.ledger.eras.alonzo.rules.utxo import UtxosEvent

    return UtxosEvent(ev)
