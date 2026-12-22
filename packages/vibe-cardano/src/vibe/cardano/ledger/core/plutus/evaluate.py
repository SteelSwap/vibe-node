"""Phase-2 script evaluation as the ledger calls it: inputs, results and the evaluator Protocol.

Contract module (rework plan §2.2, S5 row). Mirrors two Haskell modules:

* ``Cardano.Ledger.Plutus.Evaluate``
  (``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Evaluate.hs``,
  ``Evaluate.hs`` below): ``PlutusWithContext``, ``ScriptFailure``,
  ``ScriptResult``, ``runPlutusScript``, ``evaluatePlutusWithContext`` and the
  ``PlutusWithContext`` CBOR used in ``PlutusFailure`` debug blobs.
* The call surface of ``Cardano.Ledger.Alonzo.Plutus.Evaluate``
  (``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Plutus/Evaluate.hs:83-190``)
  and ``CollectError`` from ``Cardano.Ledger.Alonzo.Plutus.Context``
  (``.../Alonzo/Plutus/Context.hs:389-420``), gathered in the
  :class:`PlutusEvaluator` Protocol that the UTXOS rule (ledger 4.9a/4.9b)
  calls. Module 5.10 publishes the real evaluator; nothing wires it into a
  live path before checkpoint C2 (plan §4.4).

Real here: the value types and the ``ScriptResult`` monoid. Stubs: evaluation
and the CBOR codecs (module 5.10, ``m7.5.10-ledger-evaluate``).

Ledger types that other systems own and whose contracts have not merged yet
(``EpochInfo``, ``SystemStart``, ``PParams``, ``Tx``, ``UTxO``,
``PlutusPurpose``, ``ScriptHash``) are typed ``object`` and named in each
docstring; the owning contracts tighten them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from vibe.cardano.ledger.core.plutus.cost_models import CostModel
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
from vibe.cardano.ledger.core.plutus.language import Language, PlutusArgs, PlutusRunnable

__haskell_api__ = "Cardano.Ledger.Plutus.Evaluate"

__all__ = [
    "BadTranslation",
    "CollectError",
    "CollectErrors",
    "Fails",
    "NoCostModel",
    "NoRedeemer",
    "NoWitness",
    "Passes",
    "PlutusEvaluator",
    "PlutusWithContext",
    "ScriptFailure",
    "ScriptResult",
    "decode_plutus_with_context",
    "encode_collect_error",
    "encode_plutus_with_context",
    "evaluate_plutus_with_context",
    "run_plutus_script",
    "script_fail",
    "script_pass",
    "script_result_append",
    "script_results_concat",
]

_TODO_5_10 = "m7.5.10-ledger-evaluate implements this"


@dataclass(frozen=True, slots=True)
class PlutusWithContext:
    """Everything the ledger hands Plutus to run one script (Evaluate.hs:97-116).

    * ``protocol_version``: ``pwcProtocolVersion``, the major protocol version
      that drives deserialisation, builtin availability and the semantics
      variant.
    * ``script``: ``pwcScript``, the script and its decoded form.
    * ``args``: ``pwcArgs``, redeemer, optional datum and script context.
    * ``ex_units``: ``pwcExUnits``, the redeemer's budget.
    * ``cost_model``: ``pwcLanguageCostModel``, whose language matches the
      script's (``LanguageCostModel l`` carries the same values and
      evaluation context as :class:`CostModel`).

    Equality follows Haskell's hand-written ``Eq`` (Evaluate.hs:128-141):
    the cost model's evaluation context is ignored.
    """

    protocol_version: int
    script: PlutusRunnable
    args: PlutusArgs
    ex_units: ExUnits
    cost_model: CostModel

    @property
    def script_hash(self) -> bytes:
        """``pwcScriptHash`` (Evaluate.hs:143-144)."""
        return self.script.script_hash


@dataclass(frozen=True, slots=True)
class ScriptFailure:
    """``ScriptFailure { scriptFailureMessage, scriptFailurePlutus }`` (Evaluate.hs:146-150)."""

    message: str
    plutus: PlutusWithContext


@dataclass(frozen=True, slots=True)
class Passes:
    """``Passes [PlutusWithContext]``: every script ran within budget (Evaluate.hs:152-153)."""

    pwcs: tuple[PlutusWithContext, ...] = ()


@dataclass(frozen=True, slots=True)
class Fails:
    """``Fails [PlutusWithContext] (NonEmpty ScriptFailure)`` (Evaluate.hs:154)."""

    pwcs: tuple[PlutusWithContext, ...]
    failures: tuple[ScriptFailure, ...]

    def __post_init__(self) -> None:
        if not self.failures:
            raise ValueError("Fails needs a non-empty list of failures (NonEmpty)")


ScriptResult = Passes | Fails


def script_pass(pwc: PlutusWithContext) -> ScriptResult:
    """``scriptPass pwc = Passes [pwc]`` (Evaluate.hs:157-158)."""
    return Passes((pwc,))


def script_fail(failure: ScriptFailure) -> ScriptResult:
    """``scriptFail sf = Fails [] (pure sf)`` (Evaluate.hs:160-161)."""
    return Fails((), (failure,))


def script_result_append(a: ScriptResult, b: ScriptResult) -> ScriptResult:
    """``(<>)`` of the ``Semigroup ScriptResult`` instance (Evaluate.hs:174-178)."""
    if isinstance(a, Passes) and isinstance(b, Passes):
        return Passes(a.pwcs + b.pwcs)
    failures = (a.failures if isinstance(a, Fails) else ()) + (
        b.failures if isinstance(b, Fails) else ()
    )
    return Fails(a.pwcs + b.pwcs, failures)


def script_results_concat(results: Sequence[ScriptResult]) -> ScriptResult:
    """``mconcat``, with ``mempty = Passes []`` (Evaluate.hs:180-181)."""
    acc: ScriptResult = Passes()
    for r in results:
        acc = script_result_append(acc, r)
    return acc


def run_plutus_script(pwc: PlutusWithContext) -> ScriptResult:
    """Run one script in restricting mode and explain any failure.

    Haskell: ``runPlutusScript`` (Evaluate.hs:371-381) and
    ``explainPlutusEvaluationError`` (:402-420).
    """
    raise NotImplementedError(_TODO_5_10)


def evaluate_plutus_with_context(
    verbose: bool, pwc: PlutusWithContext
) -> tuple[list[str], object]:
    """Logs and either the plutus ``EvaluationError`` or the spent ``ExBudget``.

    Haskell: ``evaluatePlutusWithContext`` (Evaluate.hs:383-393).
    """
    raise NotImplementedError(_TODO_5_10)


def encode_plutus_with_context(pwc: PlutusWithContext) -> bytes:
    """``ToCBOR PlutusWithContext``: the base64 debug blob inside ``PlutusFailure``.

    Haskell: Evaluate.hs:186-193 (a 5-element list: protocol version, script,
    args, ex units, cost model, each encoded at that protocol version).
    """
    raise NotImplementedError(_TODO_5_10)


def decode_plutus_with_context(raw: bytes) -> PlutusWithContext:
    """``FromCBOR PlutusWithContext`` (Evaluate.hs:195-203)."""
    raise NotImplementedError(_TODO_5_10)


# --- CollectError (Cardano.Ledger.Alonzo.Plutus.Context:389-420) -------------


@dataclass(frozen=True, slots=True)
class NoRedeemer:
    """``NoRedeemer (PlutusPurpose AsItem era)``; CBOR sum tag 0 (Context.hs:390, :413).

    ``purpose`` is the era's ``PlutusPurpose AsItem`` (ledger 4.0a/1.10 types).
    """

    purpose: object


@dataclass(frozen=True, slots=True)
class NoWitness:
    """``NoWitness ScriptHash``; CBOR sum tag 1 (Context.hs:391, :414)."""

    script_hash: bytes


@dataclass(frozen=True, slots=True)
class NoCostModel:
    """``NoCostModel Language``; CBOR sum tag 2 (Context.hs:392, :415)."""

    language: Language


@dataclass(frozen=True, slots=True)
class BadTranslation:
    """``BadTranslation (ContextError era)``; CBOR sum tag 3 (Context.hs:393, :416).

    For Conway the payload is a
    :class:`vibe.cardano.ledger.eras.conway.tx_info.ConwayContextError`.
    """

    error: object


CollectError = NoRedeemer | NoWitness | NoCostModel | BadTranslation


@dataclass(frozen=True, slots=True)
class CollectErrors:
    """The ``Left (NonEmpty (CollectError era))`` of ``collectPlutusScriptsWithContext``."""

    errors: tuple[CollectError, ...]

    def __post_init__(self) -> None:
        if not self.errors:
            raise ValueError("CollectErrors needs at least one error (NonEmpty)")


def encode_collect_error(err: CollectError) -> bytes:
    """``EncCBOR (CollectError era)`` (Context.hs:412-416), for ``ApplyTxErr`` bytes on N2C."""
    raise NotImplementedError(_TODO_5_10)


class PlutusEvaluator(Protocol):
    """What the UTXOS rule calls to run phase 2.

    Haskell has these as plain functions of ``Cardano.Ledger.Alonzo.Plutus.Evaluate``;
    the Protocol lets ledger tests substitute
    :class:`vibe.cardano.testing.fakes.plutus.FakePlutusEvaluator`. UTXOS
    calls them only on ``applyTx``/``applyBlock`` of new blocks, never on
    reapply (``when2Phase``, ``Alonzo/Rules/Utxos.hs``).
    """

    def collect_plutus_scripts_with_context(
        self,
        epoch_info: object,
        system_start: object,
        pparams: object,
        tx: object,
        utxo: object,
    ) -> tuple[PlutusWithContext, ...] | CollectErrors:
        """Pair every needed Plutus script with its redeemer, cost model and context.

        Haskell: ``collectPlutusScriptsWithContext epochInfo systemStart pp tx utxo``
        (Alonzo/Plutus/Evaluate.hs:83-119). ``epoch_info`` is HFC 3.4's
        ``EpochInfo``, ``system_start`` its ``SystemStart``, ``pparams`` ledger
        4.2's ``PParams``, ``tx`` serialization 1.11's ``ConwayTx`` and ``utxo``
        ledger 4.4's ``UTxO``.

        The result follows ``merge`` (:169-184) exactly, and its order reaches
        the ``CollectErrors`` bytes of ``ApplyTxErr``:

        * Both lists come out in **reverse** order of ``ltiScriptsUsed``
          (each step conses onto the accumulator).
        * Every ``NoRedeemer`` is collected.
        * ``NoCostModel`` and ``BadTranslation`` are only computed for a
          script whose redeemer was found while no failure has been seen
          yet; once the accumulator is a failure, later scripts with a
          redeemer are skipped without computing their errors.
        """
        ...

    def eval_plutus_scripts(self, pwcs: Sequence[PlutusWithContext]) -> ScriptResult:
        """Run the scripts in order; all must pass.

        Haskell: ``evalPlutusScripts`` (Alonzo/Plutus/Evaluate.hs:187-188).
        """
        ...
