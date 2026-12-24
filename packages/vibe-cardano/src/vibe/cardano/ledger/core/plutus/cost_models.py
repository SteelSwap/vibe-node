"""Cost models and language views: the ledger side of Plutus costing.

This is the one ``CostModel``/``CostModels`` type in the repo (rework plan
§2.3 conflict #3; Elder's 2026-12-23 decision 4: vibe 5.8 owns ``CostModels``,
and the pycardano decoder hands the cost-model bytes to the decoders here). It
covers two Haskell modules, grouped as the ledger consumes them:

* ``Cardano.Ledger.Plutus.CostModels`` (cardano-ledger-core 1.23, the
  cardano-node 11.2.4 package set):
  ``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/CostModels.hs``
  (``CostModels.hs`` below).
* The language view of the script-integrity hash,
  ``Cardano.Ledger.Alonzo.PParams.{LangDepView,getLanguageView,encodeLangViews}``:
  ``vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/PParams.hs:531-585``
  (``Alonzo/PParams.hs`` below). ``getLanguageView`` reads only the cost
  models and the major protocol version from ``PParams``, so it takes those
  two values here, which keeps this module independent of the ``PParams`` type.

``ExUnits``, ``Prices`` and ``OrdExUnits`` (``Cardano.Ledger.Plutus.ExUnits``)
live in :mod:`vibe.cardano.ledger.core.plutus.ex_units` (rework plan §11.1).
``CostModelApplyWarn`` (plutus-core ``CostModelInterface``) has one owner, the
uplc fork, through :mod:`vibe.cardano.core_types`.

The evaluation context. Haskell's ``mkCostModel`` runs plutus-ledger-api's
``mkEvaluationContext``: ``tagWithParamNames`` (pair the values with the
version's ``ParamName`` list; too many or too few only warn, missing ones are
``maxBound``) and then ``applyCostModelParams`` onto every semantics variant's
default cost model. The first half is the uplc fork's ``tag_with_param_names``
and is done here. The second half, and the ``EvaluationContext`` type, are
module 5.7's (plutus-ledger-api evaluation); until 5.7 lands the context is a
:class:`PendingEvaluationContext` (see the TODO on it). With plutus 1.71 the
parameter count never makes ``mkEvaluationContext`` fail
(``PlutusLedgerApi.Common.ParamName.tagWithParamNames``,
vendor/plutus/plutus-ledger-api/src/PlutusLedgerApi/Common/ParamName.hs:86-112),
so what the decoders and parsers here accept and reject is already Haskell's.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, NoReturn

from vibe.cardano.ledger.core.plutus.language import Language, non_native_languages

if TYPE_CHECKING:
    from vibe.cardano.binary.decoding import Decoder
    from vibe.cardano.core_types import CostModelApplyWarn

__haskell_api__ = "Cardano.Ledger.Plutus.CostModels"

#: ``vibe.cardano.binary.encoder.Encoder`` (an implementation module, which a
#: contract may not import even for typing).
Encoder = Any

__all__ = [
    "CostModel",
    "CostModelApplyError",
    "CostModels",
    "CostModelsUpdate",
    "LangDepView",
    "PendingEvaluationContext",
    "cost_model_from_map",
    "cost_model_init_param_count",
    "cost_model_init_param_names",
    "cost_model_param_names",
    "cost_model_to_map",
    "cost_models_to_json",
    "decode_cost_model",
    "decode_cost_models",
    "decode_cost_models_failing",
    "decode_cost_models_lenient",
    "decode_cost_models_lenient_lazy",
    "empty_cost_models",
    "encode_cost_model",
    "encode_cost_models",
    "encode_lang_views",
    "flatten_cost_models",
    "get_cost_model_evaluation_context",
    "get_language_view",
    "guard_number_of_parameters",
    "mk_cost_model",
    "mk_cost_model_lazy",
    "mk_cost_models",
    "mk_cost_models_lenient",
    "mk_cost_models_lenient_lazy",
    "parse_cost_model_as_array",
    "parse_cost_model_as_map",
    "parse_cost_models",
    "update_cost_models",
    "validate_cost_model",
]

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


class CostModelApplyError(Exception):
    """Applying cost-model parameters to the Plutus evaluator failed.

    Haskell: ``PlutusCore.Evaluation.Machine.CostModelInterface.CostModelApplyError``
    (``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Evaluation/Machine/CostModelInterface.hs:244-252``):
    ``CMUnknownParamError Text | CMInternalReadError | CMInternalWriteError String``.
    Defined here, once, because ``mkCostModel`` returns it; plutus-ledger-api's
    ``mkEvaluationContext`` (5.7) raises this same class. ``kind`` is the
    constructor name and ``detail`` its payload. ``str()`` is the derived
    ``Show`` text, which the ledger embeds in its ``fail`` messages
    (``validateCostModel``, ``mkCostModelsLenient``, ``decodeCostModelLegacy``).
    """

    def __init__(self, kind: str, detail: str = "") -> None:
        if kind not in ("CMUnknownParamError", "CMInternalReadError", "CMInternalWriteError"):
            raise ValueError(f"unknown CostModelApplyError constructor {kind!r}")
        super().__init__(kind, detail)
        self.kind = kind
        self.detail = detail

    def __str__(self) -> str:
        if self.kind == "CMInternalReadError":
            return self.kind
        from vibe.cardano.ledger.core import _aeson as a

        return f"{self.kind} {a.show_text(self.detail)}"


@dataclass(frozen=True, slots=True)
class PendingEvaluationContext:
    """The part of ``mkEvaluationContext`` that runs before ``applyCostModelParams``.

    ``tagWithParamNames`` then ``toCostModelParams``
    (``PlutusLedgerApi.V<n>.EvaluationContext.mkEvaluationContext``,
    vendor/plutus/plutus-ledger-api/src/PlutusLedgerApi/V1/EvaluationContext.hs):
    ``cost_model_params`` is plutus-core's ``CostModelParams`` (``Map Text
    Int64``: every name of the version's ``ParamName`` enum, a missing value
    filled with ``maxBound``) and ``warnings`` the ``CostModelApplyWarn`` list
    the ``WriterT`` collected. ``ledger_language`` is plutus-ledger-api's
    language index (PlutusV3 for the ledger's PlutusV4, CostModels.hs:357).

    TODO(m7.5.7, m7.5.10): replace with plutus-ledger-api's ``EvaluationContext``
    (``mkDynEvaluationContext``: ``applyCostModelParams`` per semantics variant),
    which 5.7 adds to the uplc fork; then ``mk_cost_model`` also returns its
    ``CostModelApplyError``. Nothing evaluates a script before 5.10.
    """

    ledger_language: int
    cost_model_params: Mapping[str, int]
    warnings: tuple[CostModelApplyWarn, ...]


def _check_int64_list(params: Sequence[int]) -> tuple[int, ...]:
    """``[Int64]``: Haskell cannot hold anything else, so a caller passing it is a bug."""
    out = tuple(params)
    for x in out:
        if type(x) is not int or not _INT64_MIN <= x <= _INT64_MAX:
            raise ValueError(f"cost model parameter {x!r} is not an Int64")
    return out


def _mk_evaluation_context(lang: Language, params: tuple[int, ...]) -> PendingEvaluationContext:
    """``PlutusLedgerApi.V<n>.mkEvaluationContext`` up to ``applyCostModelParams`` (CostModels.hs:349-359)."""
    from vibe.cardano.core_types import (
        PlutusLedgerLanguage,
        tag_with_param_names,
        to_cost_model_params,
    )

    # ``PlutusV4 -> PV3.mkEvaluationContext`` (CostModels.hs:357).
    ll = PlutusLedgerLanguage(min(int(lang), int(Language.PlutusV3)))
    tagged, warnings = tag_with_param_names(ll, params)
    return PendingEvaluationContext(
        ledger_language=int(ll),
        cost_model_params=MappingProxyType(to_cost_model_params(tagged)),
        warnings=tuple(warnings),
    )


@dataclass(frozen=True, slots=True)
class CostModel:
    """A language's cost-model parameters and the evaluation context built from them.

    Haskell: ``data CostModel`` (CostModels.hs:170-182). ``params`` is
    ``cmValues``: the parameters exactly as supplied, in ``ParamName`` order,
    kept for re-serialisation even when their count differs from what the
    evaluator expects (Conway allows that). ``evaluation_context`` is
    ``cmEvaluationContext``: the evaluation context
    (:class:`PendingEvaluationContext` until 5.7) or the
    :class:`CostModelApplyError` that building it raised. As in Haskell's
    ``Eq``/``Ord`` instances (CostModels.hs:187-197), it takes no part in
    equality, ordering or hashing.

    Build values only with :func:`mk_cost_model` or :func:`mk_cost_model_lazy`.
    """

    language: Language
    params: tuple[int, ...]
    evaluation_context: object = field(default=None, compare=False, hash=False, repr=False)

    def __lt__(self, other: CostModel) -> bool:
        """``compare l1 l2 <> compare x y`` (CostModels.hs:195-196)."""
        return (int(self.language), self.params) < (int(other.language), other.params)


def mk_cost_model_lazy(lang: Language, params: Sequence[int]) -> CostModel:
    """Build a cost model and keep any :class:`CostModelApplyError` inside it.

    Haskell: ``mkCostModelLazy`` (CostModels.hs:349-359).
    """
    lang = Language(lang)
    values = _check_int64_list(params)
    ctx: object
    try:
        ctx = _mk_evaluation_context(lang, values)
    except CostModelApplyError as e:  # pragma: no cover - only 5.7's applyCostModelParams raises
        ctx = e
    return CostModel(lang, values, ctx)


def get_cost_model_evaluation_context(cm: CostModel) -> object:
    """The evaluation context, or raise the stored :class:`CostModelApplyError`.

    Haskell: ``getCostModelEvaluationContext`` (CostModels.hs:367-368).
    """
    ctx = cm.evaluation_context
    if isinstance(ctx, CostModelApplyError):
        raise ctx
    if ctx is None:
        raise ValueError("CostModel built without mk_cost_model / mk_cost_model_lazy")
    return ctx


def mk_cost_model(lang: Language, params: Sequence[int]) -> CostModel:
    """Build a cost model, raising :class:`CostModelApplyError` if the evaluator rejects it.

    Haskell: ``mkCostModel`` (CostModels.hs:344-347), through
    ``PlutusLedgerApi.V<n>.mkEvaluationContext``; ``PlutusV4`` uses the V3
    context (:357).
    """
    cm = mk_cost_model_lazy(lang, params)
    get_cost_model_evaluation_context(cm)
    return cm


def validate_cost_model(lang: Language, params: Sequence[int]) -> CostModel:
    """``validateCostModel`` (CostModels.hs:334-338): ``mkCostModel``, failing with ``show err``.

    Raises ``ValueError`` (``MonadFail``) with the ``Show`` text of the error.
    """
    try:
        return mk_cost_model(lang, params)
    except CostModelApplyError as e:
        raise ValueError(str(e)) from e


def cost_model_param_names(lang: Language) -> tuple[str, ...]:
    """Parameter names in on-chain (``ParamName`` enum) order, with V1's six legacy names.

    Haskell: ``costModelParamNames`` (CostModels.hs:287-289), ``plutusV1ParamNames``
    (:313-326), ``plutusVXParamNames`` (:328-332). The plutus-side names are
    ``param_names`` from the core-types facade (the uplc fork's
    ``uplc.ledger_api.param_name``: ``showParamName`` over each version's
    ``ParamName`` enum; PlutusV4 uses V3's, :332).
    """
    from vibe.cardano.core_types import param_names

    names = param_names(Language.PlutusV3 if lang == Language.PlutusV4 else lang)
    if lang == Language.PlutusV1:
        return tuple(_V1_OLD_NAMES.get(n, n) for n in names)
    return names


#: ``plutusV1ParamNames``'s ``oldNewMapping`` (CostModels.hs:317-326): the names
#: Alonzo genesis files use for six PlutusV1 parameters.
_V1_OLD_NAMES = {
    "blake2b_256-cpu-arguments-intercept": "blake2b-cpu-arguments-intercept",
    "blake2b_256-cpu-arguments-slope": "blake2b-cpu-arguments-slope",
    "blake2b_256-memory-arguments": "blake2b-memory-arguments",
    "verifyEd25519Signature-cpu-arguments-intercept": "verifySignature-cpu-arguments-intercept",
    "verifyEd25519Signature-cpu-arguments-slope": "verifySignature-cpu-arguments-slope",
    "verifyEd25519Signature-memory-arguments": "verifySignature-memory-arguments",
}

_INIT_PARAM_COUNT = {
    Language.PlutusV1: 166,
    Language.PlutusV2: 175,
    Language.PlutusV3: 251,
    Language.PlutusV4: 251,
}


def cost_model_init_param_count(lang: Language) -> int:
    """Parameter count when the language was introduced (166 / 175 / 251 / 251).

    Haskell: ``costModelInitParamCount`` (CostModels.hs:299-308).
    """
    return _INIT_PARAM_COUNT[lang]


def cost_model_init_param_names(lang: Language) -> tuple[str, ...]:
    """``costModelInitParamNames``: the first ``costModelInitParamCount`` names (CostModels.hs:291-294)."""
    return cost_model_param_names(lang)[: cost_model_init_param_count(lang)]


def cost_model_to_map(cm: CostModel) -> dict[str, int]:
    """``costModelToMap``: ``zip (costModelParamNames lang) values`` as a ``Map`` (CostModels.hs:283-285)."""
    return dict(sorted(zip(cost_model_param_names(cm.language), cm.params, strict=False)))


# --- JSON (CostModels.hs:200-281, 551-564) -----------------------------------


def parse_cost_models(is_lenient: bool, languages: Sequence[Language], v: object) -> CostModels:
    """``parseCostModels isLenient languages`` (CostModels.hs:207-231).

    ``withObject "CostModels"``; each language in ``languages`` (all of them
    when empty, ``nonNativeLanguages``) is ``.:? (show lang)`` and parsed by
    ``parseCostModel``; a lenient parse also reads ``"Unknown"``
    (``.:? "Unknown" .!= mempty``, then ``mkCostModelsLenient``); the two are
    combined with ``updateCostModels``. Raises ``JsonParseError`` with
    Haskell's messages.
    """
    from vibe.cardano.ledger.core import _aeson as a

    o = a.with_object("CostModels", v)
    valid: dict[Language, CostModel] = {}
    for lang in languages or non_native_languages():
        # ``o .:? show lang`` reads a ``Value``; the cost model is parsed
        # outside that key, so its failures carry the object's path.
        raw = a.field_maybe(o, lang.name, lambda x: x)
        if raw is not None:
            valid[lang] = _parse_cost_model(is_lenient, lang, raw)
    unknown = CostModels()
    if is_lenient:
        raw = a.field_maybe(o, "Unknown", _parse_unknown) or {}
        try:
            unknown = mk_cost_models_lenient(raw)
        except ValueError as e:
            raise a.JsonParseError(str(e)) from e
    return update_cost_models(mk_cost_models(valid), CostModelsUpdate(unknown))


def _parse_int64(v: object) -> int:
    from vibe.cardano.ledger.core import _aeson as a

    return a.parse_bounded_integral(v, _INT64_MIN, _INT64_MAX, "Int64")


def _parse_int64_list(v: object) -> tuple[int, ...]:
    """``parseJSON :: [Int64]``."""
    from vibe.cardano.ledger.core import _aeson as a

    items = a.with_array("[a]", v)
    return tuple(a.element(i, x, _parse_int64) for i, x in enumerate(items))


def _parse_unknown(v: object) -> dict[int, tuple[int, ...]]:
    """``parseJSON :: Map Word8 [Int64]``: keys as numbers (``FromJSONKey Word8``)."""
    from vibe.cardano.ledger.core import _aeson as a

    o = a.with_object("Map", v)
    out: dict[int, tuple[int, ...]] = {}
    for k in sorted(o):
        key = a.under_key(k, k, lambda t: a.parse_word_key(t, 8))
        out[key] = a.under_key(k, o[k], _parse_int64_list)
    return out


def guard_number_of_parameters(lang: Language, supplied: int) -> None:
    """``guardNumberOfParameters`` (CostModels.hs:261-270): exactly ``costModelInitParamCount``.

    Raises ``JsonParseError`` (``MonadFail`` in aeson's ``Parser``).
    """
    from vibe.cardano.ledger.core import _aeson as a

    expected = cost_model_init_param_count(lang)
    if supplied != expected:
        raise a.JsonParseError(
            f"Number of parameters supplied {supplied} does not match the expected number "
            f"of {expected}"
        )


def _validate_json(lang: Language, params: Sequence[int]) -> CostModel:
    from vibe.cardano.ledger.core import _aeson as a

    try:
        return validate_cost_model(lang, params)
    except ValueError as e:
        raise a.JsonParseError(str(e)) from e


def parse_cost_model_as_map(
    is_lenient: bool, lang: Language, m: Mapping[str, object]
) -> CostModel:
    """``parseCostModelAsMap`` (CostModels.hs:248-252): named parameters, then the count guard."""
    from vibe.cardano.ledger.core import _aeson as a

    cm_map = {k: a.under_key(k, m[k], _parse_int64) for k in sorted(m)}  # Map Text Int64
    cm = cost_model_from_map(lang, cm_map)
    if not is_lenient:
        guard_number_of_parameters(lang, len(m))
    return cm


def parse_cost_model_as_array(
    is_lenient: bool, lang: Language, arr: Sequence[object]
) -> CostModel:
    """``parseCostModelAsArray`` (CostModels.hs:254-258): ``validateCostModel``, then the count guard."""
    cm = _validate_json(lang, _parse_int64_list(list(arr)))
    if not is_lenient:
        guard_number_of_parameters(lang, len(arr))
    return cm


def _parse_cost_model(is_lenient: bool, lang: Language, v: object) -> CostModel:
    """``parseCostModel`` (CostModels.hs:239-246): an object of named parameters or an array."""
    from vibe.cardano.ledger.core import _aeson as a

    if isinstance(v, dict):
        return parse_cost_model_as_map(is_lenient, lang, v)
    if isinstance(v, list):
        return parse_cost_model_as_array(is_lenient, lang, v)
    raise a.JsonParseError(f"Expected either an Array or an Object, but got: {a.show_value(v)}")


def cost_model_from_map(lang: Language, cm_map: Mapping[str, int]) -> CostModel:
    """``costModelFromMap`` (CostModels.hs:271-281): the init parameter names looked up in order.

    Every missing name is reported (``validationToEither``), one line each
    under ``"Cost model language: " ++ show lang``, joined by ``unlines``;
    then ``validateCostModel``.
    """
    from vibe.cardano.ledger.core import _aeson as a

    names = cost_model_init_param_names(lang)
    missing = [n for n in names if n not in cm_map]
    if missing:
        lines = [f"Cost model language: {lang.name}"] + [
            f"  Parameter name missing from cost model: {a.show_text(n)}" for n in missing
        ]
        raise a.JsonParseError("".join(line + "\n" for line in lines))
    return _validate_json(lang, [cm_map[n] for n in names])


def cost_models_to_json(cms: CostModels) -> dict[str, object]:
    """``toJSON :: CostModels`` (CostModels.hs:557-564).

    Valid models keyed by language name (``toJSON = toJSON . getCostModelParams``),
    plus ``"Unknown"`` (keys are ``show`` of the ``Word8``) when there are
    unknown ones. Both are ``Map Text`` values, so the keys come out sorted.
    """
    out: dict[str, object] = {lang.name: list(cm.params) for lang, cm in cms.valid.items()}
    if cms.unknown:
        unk = {str(k): list(v) for k, v in cms.unknown.items()}
        out["Unknown"] = dict(sorted(unk.items()))
    return dict(sorted(out.items()))


# --- CostModels ----------------------------------------------------------------


def _frozen_map(m: Mapping) -> Mapping:
    return MappingProxyType(dict(sorted(m.items())))


@dataclass(frozen=True, slots=True)
class CostModels:
    """The protocol parameter ``costmdls``: valid models plus models for unknown languages.

    Haskell: ``data CostModels`` (CostModels.hs:447-451): ``_costModelsValid ::
    Map Language CostModel`` and ``_costModelsUnknown :: Map Word8 [Int64]``.
    Both maps are stored read-only, in ascending key order like a ``Map``.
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

    def enc_cbor(self, e: Encoder) -> None:
        """``encCBOR = encCBOR . flattenCostModels`` (CostModels.hs:548-549)."""
        _enc_flat_cost_models(e, flatten_cost_models(self))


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


def update_cost_models(old: CostModels, update: CostModelsUpdate) -> CostModels:
    """Overwrite ``old`` with the languages present in ``update`` (CostModels.hs:473-485).

    ``newValid = Map.union modValid oldValid``; unknown models are
    ``Map.union modUnk oldUnk``, minus every index that now has a valid model.
    """
    new = update.cost_models
    valid = {**old.valid, **new.valid}
    unknown = {**old.unknown, **new.unknown}
    for lang in valid:
        unknown.pop(int(lang), None)
    return CostModels(valid=valid, unknown=unknown)


def _known_language(w8: int) -> Language | None:
    """``mkLanguageEnum (fromIntegral langW8)`` (Language.hs:296-302)."""
    from vibe.cardano.ledger.core.plutus.language import mk_language_enum

    return mk_language_enum(w8)


def mk_cost_models_lenient(raw: Mapping[int, Sequence[int]]) -> CostModels:
    """Sort raw ``Word8 -> [Int64]`` models into valid and unknown; fail on a bad known one.

    Haskell: ``mkCostModelsLenient`` (CostModels.hs:495-509). Raises
    ``ValueError`` (``MonadFail``) with ``"CostModel construction failure: ..."``.
    """
    valid: dict[Language, CostModel] = {}
    unknown: dict[int, tuple[int, ...]] = {}
    # ``Map.foldrWithKey`` with a monadic accumulator: each step runs the fold
    # of the larger keys first, so the largest key is built (and fails) first.
    for k in sorted(raw, reverse=True):
        lang = _known_language(k)
        if lang is None:
            unknown[k] = _check_int64_list(raw[k])
            continue
        try:
            valid[lang] = mk_cost_model(lang, raw[k])
        except CostModelApplyError as e:
            raise ValueError(f"CostModel construction failure: {e}") from e
    return CostModels(valid=valid, unknown=unknown)


def mk_cost_models_lenient_lazy(raw: Mapping[int, Sequence[int]]) -> CostModels:
    """``mkCostModelsLenientLazy`` (CostModels.hs:511-518): known languages valid, others unknown."""
    valid: dict[Language, CostModel] = {}
    unknown: dict[int, tuple[int, ...]] = {}
    for k in sorted(raw):
        lang = _known_language(k)
        if lang is None:
            unknown[k] = _check_int64_list(raw[k])
        else:
            valid[lang] = mk_cost_model_lazy(lang, raw[k])
    return CostModels(valid=valid, unknown=unknown)


def flatten_cost_models(cms: CostModels) -> dict[int, tuple[int, ...]]:
    """Valid and unknown models as one ``Word8 -> [Int64]`` map (CostModels.hs:524-529)."""
    out = {int(k): tuple(v) for k, v in cms.unknown.items()}
    for lang, cm in cms.valid.items():
        out[int(lang)] = tuple(cm.params)
    return dict(sorted(out.items()))


# --- CBOR encoding (CostModels.hs:544-567) -------------------------------------


def _enc_int64(e: Encoder, x: int) -> None:
    e.encode_int64(x)


def _enc_flat_cost_models(e: Encoder, flat: Mapping[int, Sequence[int]]) -> None:
    """``encCBOR :: Map Word8 [Int64]`` = ``encodeMap encCBOR encCBOR``, ``encodeList`` values."""
    from vibe.cardano.binary.encoder import encode_list, encode_map

    encode_map(
        e,
        lambda e, k: e.encode_word8(k),
        lambda e, v: encode_list(e, _enc_int64, v),
        flat,
    )


def encode_cost_model(cm: CostModel) -> bytes:
    """Definite-length CBOR list of the parameters (``encodeCostModel``, CostModels.hs:566-567).

    ``encodeFoldableAsDefLenList encCBOR . getCostModelParams``: the encoding
    of one cost model, not the language-view one (:func:`get_language_view`).
    It does not depend on the version.
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import encode_foldable_as_def_len_list, serialize_encoding

    return serialize_encoding(
        Version(9), lambda e: encode_foldable_as_def_len_list(e, _enc_int64, cm.params)
    )


def encode_cost_models(cms: CostModels, version: int = 9) -> bytes:
    """``serialize' version`` of ``encCBOR . flattenCostModels`` (CostModels.hs:548-549).

    ``encodeMap`` and ``encodeList`` (cardano-ledger-binary Encoder.hs:444-456,
    519-526): keys ascending, each container definite up to 23 entries and
    indefinite above. That rule holds for every version from 2, so the bytes
    are the same at every protocol version that has cost models (5 on).
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize_encoding

    return serialize_encoding(Version(version), cms.enc_cbor)


# --- CBOR decoding (CostModels.hs:370-440) -------------------------------------
#
# The decoders take the serialization layer's ``Decoder``
# (``vibe.cardano.binary.decoding``, contract 1.0, implemented by m7.1.1).


def _fail(d: Decoder, e: Exception) -> NoReturn:
    d.fail(str(e))
    raise AssertionError("unreachable")  # pragma: no cover


def _decode_int64_list(d: Decoder) -> tuple[int, ...]:
    """``decCBOR :: [Int64]`` = ``decodeList decCBOR`` (Decoder.hs:537-543)."""
    from vibe.cardano.binary.decoder import decode_list

    return tuple(decode_list(d, lambda d: d.decode_int64()))


def _decode_raw_cost_models(d: Decoder) -> dict[int, tuple[int, ...]]:
    """``decCBOR :: Map Word8 [Int64]`` = ``decodeMap decodeWord8 decCBOR`` (Decoder.hs:791-821)."""
    from vibe.cardano.binary.decoder import decode_map

    return decode_map(d, lambda d: d.decode_word8(), _decode_int64_list)


def _decode_language(d: Decoder) -> Language:
    """``decCBOR :: Language`` = ``decodeEnumBounded`` (Language.hs:332-334, Decoder.hs:701-709)."""
    n = d.decode_int()
    if not int(min(Language)) <= n <= int(max(Language)):
        d.fail(f"Failed to decode an Enum: {n} for TypeRep: Language")
    return Language(n)


def decode_cost_models_lenient_lazy(d: Decoder) -> CostModels:
    """``decodeCostModelsLenientLazy = mkCostModelsLenientLazy <$> decCBOR`` (CostModels.hs:374-376)."""
    return mk_cost_models_lenient_lazy(_decode_raw_cost_models(d))


def decode_cost_models_lenient(d: Decoder) -> CostModels:
    """``decodeCostModelsLenient = decCBOR >>= mkCostModelsLenient`` (CostModels.hs:370-372)."""
    raw = _decode_raw_cost_models(d)
    try:
        return mk_cost_models_lenient(raw)
    except ValueError as e:
        _fail(d, e)


def _decode_cost_model_legacy(d: Decoder, lang: Language) -> CostModel:
    """``decodeCostModelLegacy`` (CostModels.hs:391-409): V1/V2 only, exact init counts."""
    if lang > Language.PlutusV2:
        d.fail(f"Legacy CostModel decoding is not supported for {lang.name} language version")
    values = _decode_int64_list(d)
    expected = cost_model_init_param_count(lang)
    if len(values) != expected:
        d.fail(
            f"Expected array with {expected} entries, but encoded array has {len(values)} entries."
        )
    try:
        return mk_cost_model(lang, values)
    except CostModelApplyError as e:
        _fail(d, e)


def decode_cost_models_failing(d: Decoder) -> CostModels:
    """Pre-PV9 decoding: exact parameter counts, V1/V2 only (CostModels.hs:378-381, :391-409).

    ``CostModels <$> decodeMapByKey decCBOR decodeCostModelLegacy <*> pure mempty``.
    """
    from vibe.cardano.binary.decoder import decode_map_by_key

    return CostModels(valid=decode_map_by_key(d, _decode_language, _decode_cost_model_legacy))


def decode_cost_models(d: Decoder) -> CostModels:
    """``DecCBOR CostModels``: lenient (lazy) from protocol version 9, failing before.

    Haskell: ``decodeCostModels`` (CostModels.hs:383-389), the ``DecCBOR``
    instance (:544-546).
    """
    if d.version >= 9:
        return decode_cost_models_lenient_lazy(d)
    return decode_cost_models_failing(d)


def decode_cost_model(d: Decoder, lang: Language) -> CostModel:
    """``decodeCostModel lang`` (CostModels.hs:421-440): one language's list.

    From version 9 any length (``mkCostModel``, failing with ``show e``);
    before, ``decodeCostModelLegacy``.
    """
    if d.version < 9:
        return _decode_cost_model_legacy(d, lang)
    values = _decode_int64_list(d)
    try:
        return mk_cost_model(lang, values)
    except CostModelApplyError as e:
        _fail(d, e)


# --- Language views (Alonzo/PParams.hs:531-585) --------------------------------


@dataclass(frozen=True, slots=True, order=True)
class LangDepView:
    """One language's entry in the script-integrity hash preimage.

    Haskell: ``data LangDepView = LangDepView {tag :: ByteString, params :: ByteString}``
    (Alonzo/PParams.hs:535-536): the canonically encoded language tag and its
    canonically encoded cost-model parameters. ``Ord`` is the derived one
    (``tag``, then ``params``).
    """

    tag: bytes
    params: bytes


def _encode_cost_model_for_view(e: Encoder, cm: CostModel) -> None:
    """``encodeCostModel`` of Alonzo/PParams.hs:538-552 (not ``CostModels.encodeCostModel``).

    PlutusV1 keeps the indefinite-length list of the Alonzo era; every later
    language uses a definite-length list.
    """
    from vibe.cardano.binary.encoder import (
        encode_foldable_as_def_len_list,
        encode_foldable_as_indef_len_list,
    )

    if cm.language == Language.PlutusV1:
        encode_foldable_as_indef_len_list(e, _enc_int64, cm.params)
    else:
        encode_foldable_as_def_len_list(e, _enc_int64, cm.params)


def get_language_view(pv_major: int, cost_models: CostModels, lang: Language) -> LangDepView:
    """The language view of ``lang`` under the given cost models.

    Haskell: ``getLanguageView pp lang`` (Alonzo/PParams.hs:554-573), with
    ``pv_major = pvMajor (pp ^. ppProtocolVersionL)`` and
    ``cost_models = pp ^. ppCostModelsL``. Only ``costModelsValid`` is read.
    ``costModelEncoding = serialize' version (maybe encodeNull encodeCostModel cm)``:
    a language with no valid cost model encodes CBOR ``null``.

    * PlutusV1 keeps two historical bugs: the tag is ``serialize'`` of the
      ``serialize'``d language (a CBOR bytestring holding ``0x00``) and the
      parameters are ``serialize'`` of ``costModelEncoding`` (a CBOR bytestring
      holding the indefinite-length list).
    * PlutusV2 and later: ``serialize' version lang`` and ``costModelEncoding``.
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize_encoding

    lang = Language(lang)
    version = Version(pv_major)
    cm = cost_models.valid.get(lang)

    def cost_model_encoding(e: Encoder) -> None:
        if cm is None:
            e.encode_null()
        else:
            _encode_cost_model_for_view(e, cm)

    encoded_params = serialize_encoding(version, cost_model_encoding)
    # ``encCBOR :: Language`` = ``encodeEnum`` = ``encodeInt . fromEnum`` (Language.hs:329-330).
    encoded_lang = serialize_encoding(version, lambda e: e.encode_int(int(lang)))
    if lang == Language.PlutusV1:
        return LangDepView(
            tag=serialize_encoding(version, lambda e: e.encode_bytes(encoded_lang)),
            params=serialize_encoding(version, lambda e: e.encode_bytes(encoded_params)),
        )
    return LangDepView(tag=encoded_lang, params=encoded_params)


def _short_lex(view: LangDepView) -> tuple[int, bytes]:
    """``shortLex `on` tag`` (Alonzo/PParams.hs:581-585): shorter first, then bytewise."""
    return len(view.tag), view.tag


def encode_lang_views(views: Iterable[LangDepView]) -> bytes:
    """A definite CBOR map of the views, keys in short-lex order of their encoded tag.

    Haskell: ``encodeLangViews`` (Alonzo/PParams.hs:575-585): ``encodeMapLen n``
    then each ``(tag, params)`` pre-encoded, ``sortBy (shortLex `on` tag)`` over
    the ``Set``'s ascending elements (``sortBy`` is stable). The argument is a
    ``Set``: equal views count once.
    """
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import serialize_encoding

    ascending = sorted(sorted(set(views)), key=_short_lex)

    def encoding(e: Encoder) -> None:
        e.encode_map_len(len(ascending))
        for v in ascending:
            e.encode_pre_encoded(v.tag)
            e.encode_pre_encoded(v.params)

    return serialize_encoding(Version(9), encoding)
