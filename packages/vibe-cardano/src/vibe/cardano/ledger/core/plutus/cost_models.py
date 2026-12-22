"""Cost models, execution units and language views: the ledger side of Plutus costing.

Contract module (rework plan §2.2, S5 row; §2.3 conflict #3: this is the one
``CostModel``/``CostModels``/``ExUnits`` type in the repo). It covers three
Haskell modules, grouped as the ledger consumes them:

* ``Cardano.Ledger.Plutus.CostModels``:
  ``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/CostModels.hs``
  (``CostModels.hs`` below).
* ``Cardano.Ledger.Plutus.ExUnits`` (``ExUnits`` only; ``Prices`` arrives with
  5.8 once ledger 4.1's ``NonNegativeInterval`` exists):
  ``.../Cardano/Ledger/Plutus/ExUnits.hs``.
* The language view used by the script-integrity hash,
  ``Cardano.Ledger.Alonzo.PParams.{LangDepView,getLanguageView,encodeLangViews}``:
  ``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/PParams.hs:531-585``.
  ``getLanguageView`` reads only the cost models and the major protocol
  version from ``PParams``, so it takes those two values here, which keeps this
  contract independent of ledger 4.2's ``PParams`` type.

Real here: the value types. Every function is a stub implemented by module 5.8
(``m7.5.8-ledger-language-costmodels``), which verifies it against the
``pparams.json``/``tx.cbor`` goldens and ``script_data_hash`` of golden txs.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType

from vibe.cardano.ledger.core.plutus.language import Language

__haskell_api__ = "Cardano.Ledger.Plutus.CostModels"

__all__ = [
    "CostModel",
    "CostModelApplyError",
    "CostModelApplyWarn",
    "CostModels",
    "CostModelsUpdate",
    "ExUnits",
    "LangDepView",
    "cost_model_init_param_count",
    "cost_model_param_names",
    "decode_cost_models",
    "decode_cost_models_failing",
    "decode_cost_models_lenient",
    "empty_cost_models",
    "encode_cost_model",
    "encode_cost_models",
    "encode_lang_views",
    "flatten_cost_models",
    "get_cost_model_evaluation_context",
    "get_language_view",
    "mk_cost_model",
    "mk_cost_model_lazy",
    "mk_cost_models",
    "mk_cost_models_lenient",
    "point_wise_ex_units",
    "update_cost_models",
]

_TODO_5_8 = "m7.5.8-ledger-language-costmodels implements this"


class CostModelApplyError(Exception):
    """Applying cost-model parameters to the Plutus evaluator failed.

    Haskell: ``PlutusCore.Evaluation.Machine.CostModelInterface.CostModelApplyError``
    (``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Evaluation/Machine/CostModelInterface.hs:244-252``):
    ``CMUnknownParamError Text | CMInternalReadError | CMInternalWriteError String``.
    Defined here, once, because ``mkCostModel`` returns it; plutus-ledger-api's
    ``mkEvaluationContext`` (5.7) raises this same class. ``kind`` is the
    constructor name and ``detail`` its payload.
    """

    def __init__(self, kind: str, detail: str = "") -> None:
        if kind not in ("CMUnknownParamError", "CMInternalReadError", "CMInternalWriteError"):
            raise ValueError(f"unknown CostModelApplyError constructor {kind!r}")
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail


@dataclass(frozen=True, slots=True)
class CostModelApplyWarn:
    """A non-fatal warning: the ledger supplied more or fewer parameters than expected.

    Haskell: ``PlutusCore.Evaluation.Machine.CostModelInterface.CostModelApplyWarn``
    (``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Evaluation/Machine/CostModelInterface.hs:255-259``):
    ``CMTooManyParamsWarn {cmExpected, cmActual} | CMTooFewParamsWarn {cmExpected, cmActual}``.
    Defined next to :class:`CostModelApplyError` so the ledger and
    plutus-ledger-api share one type; ``tagWithParamNames``
    (``vibe.cardano.plutus.ledger_api.param_name``) emits it and
    ``mkEvaluationContext`` (5.7) returns it. ``kind`` is the constructor name.
    """

    kind: str
    expected: int
    actual: int

    def __post_init__(self) -> None:
        if self.kind not in ("CMTooManyParamsWarn", "CMTooFewParamsWarn"):
            raise ValueError(f"unknown CostModelApplyWarn constructor {self.kind!r}")

    def __str__(self) -> str:
        """Haskell's ``Pretty CostModelApplyWarn`` text (CostModelInterface.hs:272-286)."""
        what = "Too many" if self.kind == "CMTooManyParamsWarn" else "Too few"
        return (
            f"applyParams warn: {what} cost model parameters passed, expected "
            f"{self.expected} but got {self.actual}"
        )


@dataclass(frozen=True, slots=True)
class ExUnits:
    """Execution units: memory and CPU steps (ExUnits.hs:104, pattern ``ExUnits`` :140-144).

    Both are ``Natural``. Haskell deliberately has no ``Ord`` instance
    (ExUnits.hs:86); compare with :func:`point_wise_ex_units`.
    """

    mem: int
    steps: int


def point_wise_ex_units(op: Callable[[int, int], bool], a: ExUnits, b: ExUnits) -> bool:
    """``pointWiseExUnits op a b = op memA memB && op stepsA stepsB`` (ExUnits.hs:152-153).

    Implemented by m7.5.8-ledger-language-costmodels.
    """
    raise NotImplementedError(_TODO_5_8)


@dataclass(frozen=True, slots=True)
class CostModel:
    """A language's cost-model parameters and the evaluation context built from them.

    Haskell: ``data CostModel`` (CostModels.hs:170-182). ``params`` is
    ``cmValues``: the parameters exactly as supplied, in ``ParamName`` order,
    kept for re-serialisation even when their count differs from what the
    evaluator expects (Conway allows that). ``evaluation_context`` is
    ``cmEvaluationContext``: the plutus-ledger-api ``EvaluationContext`` (5.7)
    or the :class:`CostModelApplyError` that building it raised. As in Haskell's
    ``Eq``/``Ord`` instances (CostModels.hs:187-197), it takes no part in
    equality or hashing.

    Build values only with :func:`mk_cost_model` or :func:`mk_cost_model_lazy`.
    """

    language: Language
    params: tuple[int, ...]
    evaluation_context: object = field(default=None, compare=False, hash=False, repr=False)


def mk_cost_model(lang: Language, params: Sequence[int]) -> CostModel:
    """Build a cost model, raising :class:`CostModelApplyError` if the evaluator rejects it.

    Haskell: ``mkCostModel`` (CostModels.hs:344-347), through
    ``PlutusLedgerApi.V<n>.mkEvaluationContext``; ``PlutusV4`` uses the V3
    context (:357).
    """
    raise NotImplementedError(_TODO_5_8)


def mk_cost_model_lazy(lang: Language, params: Sequence[int]) -> CostModel:
    """Build a cost model and keep any :class:`CostModelApplyError` inside it.

    Haskell: ``mkCostModelLazy`` (CostModels.hs:349-359).
    """
    raise NotImplementedError(_TODO_5_8)


def get_cost_model_evaluation_context(cm: CostModel) -> object:
    """The ``EvaluationContext``, or raise the stored :class:`CostModelApplyError`.

    Haskell: ``getCostModelEvaluationContext`` (CostModels.hs:367-368).
    """
    raise NotImplementedError(_TODO_5_8)


def cost_model_param_names(lang: Language) -> tuple[str, ...]:
    """Parameter names in on-chain (``ParamName`` enum) order, with V1's six legacy names.

    Haskell: ``costModelParamNames`` (CostModels.hs:287-289), ``plutusV1ParamNames``
    (:313-326), ``plutusVXParamNames`` (:328-332).
    """
    raise NotImplementedError(_TODO_5_8)


def cost_model_init_param_count(lang: Language) -> int:
    """Parameter count when the language was introduced (166 / 175 / 251 / 251).

    Haskell: ``costModelInitParamCount`` (CostModels.hs:299-308).
    """
    raise NotImplementedError(_TODO_5_8)


def encode_cost_model(cm: CostModel) -> bytes:
    """Definite-length CBOR list of the parameters (``encodeCostModel``, CostModels.hs:566-567).

    This is the ``PParams`` encoding, not the language-view one.
    """
    raise NotImplementedError(_TODO_5_8)


def _frozen_map(m: Mapping) -> Mapping:
    return MappingProxyType(dict(m))


@dataclass(frozen=True, slots=True)
class CostModels:
    """The protocol parameter ``costmdls``: valid models plus models for unknown languages.

    Haskell: ``data CostModels`` (CostModels.hs:447-451): ``_costModelsValid ::
    Map Language CostModel`` and ``_costModelsUnknown :: Map Word8 [Int64]``.
    Both maps are stored read-only.
    """

    valid: Mapping[Language, CostModel] = field(default_factory=dict)
    unknown: Mapping[int, tuple[int, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "valid", _frozen_map(self.valid))
        object.__setattr__(
            self, "unknown", _frozen_map({k: tuple(v) for k, v in self.unknown.items()})
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, CostModels):
            return NotImplemented
        return dict(self.valid) == dict(other.valid) and dict(self.unknown) == dict(other.unknown)

    def __hash__(self) -> int:
        return hash(
            (
                tuple(sorted(self.valid.items())),
                tuple(sorted(self.unknown.items())),
            )
        )


@dataclass(frozen=True, slots=True)
class CostModelsUpdate:
    """``newtype CostModelsUpdate = CostModelsUpdate CostModels`` (CostModels.hs:456-458)."""

    cost_models: CostModels


def empty_cost_models() -> CostModels:
    """``emptyCostModels`` (CostModels.hs:466-467)."""
    return CostModels()


def mk_cost_models(valid: Mapping[Language, CostModel]) -> CostModels:
    """``mkCostModels``: all-valid cost models (CostModels.hs:487-488)."""
    return CostModels(valid=valid)


def mk_cost_models_lenient(raw: Mapping[int, Sequence[int]]) -> CostModels:
    """Sort raw ``Word8 -> [Int64]`` models into valid and unknown; fail on a bad known one.

    Haskell: ``mkCostModelsLenient`` (CostModels.hs:495-509). Raises
    ``ValueError`` (``MonadFail``) with ``"CostModel construction failure: ..."``.
    """
    raise NotImplementedError(_TODO_5_8)


def flatten_cost_models(cms: CostModels) -> Mapping[int, tuple[int, ...]]:
    """Valid and unknown models as one ``Word8 -> [Int64]`` map (CostModels.hs:524-529)."""
    raise NotImplementedError(_TODO_5_8)


def update_cost_models(old: CostModels, update: CostModelsUpdate) -> CostModels:
    """Overwrite ``old`` with the languages present in ``update`` (CostModels.hs:473-485)."""
    raise NotImplementedError(_TODO_5_8)


def encode_cost_models(cms: CostModels) -> bytes:
    """``EncCBOR CostModels = encCBOR . flattenCostModels`` (CostModels.hs:548-549)."""
    raise NotImplementedError(_TODO_5_8)


# The three decoders below take the serialization layer's ``Decoder``
# (``vibe.cardano.binary.decoding``, contract 1.0); it is typed ``object`` until
# that contract merges, after which 5.8 tightens the annotation.


def decode_cost_models(decoder: object) -> CostModels:
    """``DecCBOR CostModels``: lenient from protocol version 9, failing before.

    Haskell: ``decodeCostModels`` (CostModels.hs:383-389).
    """
    raise NotImplementedError(_TODO_5_8)


def decode_cost_models_lenient(decoder: object) -> CostModels:
    """``decodeCostModelsLenient = decCBOR >>= mkCostModelsLenient`` (CostModels.hs:370-372)."""
    raise NotImplementedError(_TODO_5_8)


def decode_cost_models_failing(decoder: object) -> CostModels:
    """Pre-PV9 decoding: exact parameter counts, V1/V2 only (CostModels.hs:378-381, :391-420)."""
    raise NotImplementedError(_TODO_5_8)


@dataclass(frozen=True, slots=True, order=True)
class LangDepView:
    """One language's entry in the script-integrity hash preimage.

    Haskell: ``data LangDepView = LangDepView {tag :: ByteString, params :: ByteString}``
    (Alonzo/PParams.hs:535-536): the canonically encoded language tag and its
    canonically encoded cost-model parameters.
    """

    tag: bytes
    params: bytes


def get_language_view(pv_major: int, cost_models: CostModels, lang: Language) -> LangDepView:
    """The language view of ``lang`` under the given cost models.

    Haskell: ``getLanguageView pp lang`` (Alonzo/PParams.hs:554-573), with
    ``pv_major = pvMajor (pp ^. ppProtocolVersionL)`` and
    ``cost_models = pp ^. ppCostModelsL``. PlutusV1 keeps its historical quirks:
    the tag is serialised twice and the parameters are an indefinite-length list
    wrapped in a bytestring (``encodeCostModel``, :538-552). A language with no
    valid cost model encodes CBOR ``null``.
    """
    raise NotImplementedError(_TODO_5_8)


def encode_lang_views(views: frozenset[LangDepView]) -> bytes:
    """A CBOR map of the views, keys in short-lex order of their encoded tag.

    Haskell: ``encodeLangViews`` (Alonzo/PParams.hs:575-585).
    """
    raise NotImplementedError(_TODO_5_8)
