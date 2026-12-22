"""Cardano.Ledger.Conway.PParams -- Conway protocol parameters and updates.

Contract module (M7 rework plan §2.2, S4a row; §2.3 conflict 18), filled in by
m7.4.2-conway-pparams. The single definition of ``ConwayPParams``
(``PParams ConwayEra``), ``PParamsUpdate`` (``PParamsUpdate ConwayEra``),
``PoolVotingThresholds``, ``DRepVotingThresholds`` and the parameter groups
(``PPGroups``). Serialization 1.9 consumes ``PParamsUpdate`` inside
``ParameterChange``; nobody keeps a copy.

Haskell: ``Cardano.Ledger.Conway.PParams``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs,
``PParams.hs`` below), driven by the era-generic codecs of
``Cardano.Ledger.Core.PParams``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/PParams.hs,
``Core/PParams.hs`` below). The per-parameter names and update tags come
from ``Cardano.Ledger.{Shelley,Alonzo,Babbage}.PParams``
(vendor/cardano-ledger/eras/{shelley,alonzo,babbage}/impl/src/Cardano/Ledger/*/PParams.hs).

Haskell's higher-kinded ``ConwayPParams f era`` is two Python classes:
``f = Identity`` → :class:`ConwayPParams` (every field present) and
``f = StrictMaybe`` → :class:`PParamsUpdate` (every field optional, ``None`` =
``SNothing``; ``cppProtocolVersion`` is ``HKDNoUpdate`` so the update has no
such field). Field names are the Haskell record fields in snake_case. The
``THKD ('PPGroups …)`` annotation of each field is :data:`PP_GROUPS`.

Every codec is driven by one table, :data:`ERA_PPARAMS`, the port of
``eraPParams`` (PParams.hs:863-895): its order is the CBOR array order of
``PParams`` (Core/PParams.hs:204-219), the key order of their JSON
(``KeyValuePairs``, Core/PParams.hs:763-773) and the order of the
``PParamsUpdate`` map (Core/PParams.hs:250-262).

``CostModels`` (S5's type, ``vibe.cardano.ledger.core.plutus.cost_models``)
is carried here only through its raw ``Map Word8 [Int64]`` codec, which is
what Conway decodes (``decodeCostModelsLenientLazy`` from protocol version 9,
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/CostModels.hs:383-389).
Cost-model *evaluation* (the ``EvaluationContext``) is S5's (m7.5.8); the
``CostModel`` values built here carry none, like Haskell's lazily built ones
before first use.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, replace
from typing import Any, ClassVar, NamedTuple, Self

from vibe.cardano.ledger.core.base_types import (
    EpochInterval,
    NonNegativeInterval,
    ProtVer,
    UnitInterval,
    _aeson,
    _cbor,
    _full,
)
from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.plutus.cost_models import CostModel, CostModels
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits, Prices
from vibe.cardano.ledger.core.plutus.language import Language, language_to_text, mk_language_enum

__haskell_api__ = "Cardano.Ledger.Conway.PParams"

__all__ = [
    "ERA_PPARAMS",
    "MAX_REF_SCRIPT_SIZE_PER_BLOCK",
    "MAX_REF_SCRIPT_SIZE_PER_TX",
    "PP_GROUPS",
    "REF_SCRIPT_COST_MULTIPLIER",
    "REF_SCRIPT_COST_STRIDE",
    "ConwayPParams",
    "DRepGroup",
    "DRepVotingThresholds",
    "PPGroups",
    "PParam",
    "PParamsUpdate",
    "PoolVotingThresholds",
    "StakePoolGroup",
    "modified_pp_groups",
    "pp_u_well_formed",
]

_Reader = Any
_WORD8_MAX = 2**8 - 1
_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1

#: ``eraProtVerLow @ConwayEra``: the protocol version of ``emptyConwayPParams``.
_CONWAY_PROT_VER_LOW = 9

#: ``lengthThreshold`` of the variable-length list and map encoders
#: (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs:456-468).
_LENGTH_THRESHOLD = 23


def _decode_error(msg: str) -> Exception:
    return _cbor().CborDecodeError(msg)


# ---------------------------------------------------------------------------
# Reference-script constants (ConwayEraPParams getters, PParams.hs:982-985)
# ---------------------------------------------------------------------------

#: ``ppMaxRefScriptSizePerTxG`` = 200 KiB.
MAX_REF_SCRIPT_SIZE_PER_TX = 200 * 1024
#: ``ppMaxRefScriptSizePerBlockG`` = 1 MiB.
MAX_REF_SCRIPT_SIZE_PER_BLOCK = 1024 * 1024
#: ``ppRefScriptCostMultiplierG`` = ``boundRational 1.2``: the ``PositiveInterval`` 6/5,
#: as ``(numerator, denominator)``.
REF_SCRIPT_COST_MULTIPLIER = (6, 5)
#: ``ppRefScriptCostStrideG`` = ``knownNonZeroBounded @25_600``.
REF_SCRIPT_COST_STRIDE = 25_600


# ---------------------------------------------------------------------------
# Parameter groups (PParams.hs:535-633)
# ---------------------------------------------------------------------------


class DRepGroup(enum.IntEnum):
    """``DRepGroup`` (PParams.hs:539-545); ``Ord`` is constructor order."""

    NetworkGroup = 0
    EconomicGroup = 1
    TechnicalGroup = 2
    GovGroup = 3


class StakePoolGroup(enum.IntEnum):
    """``StakePoolGroup`` (PParams.hs:547-550); ``Ord`` is constructor order."""

    SecurityGroup = 0
    NoStakePoolGroup = 1


@dataclass(frozen=True, order=True, slots=True)
class PPGroups:
    """``data PPGroups = PPGroups DRepGroup StakePoolGroup`` (PParams.hs:535-537)."""

    drep_group: DRepGroup
    stake_pool_group: StakePoolGroup


_N, _E, _T, _G = (
    DRepGroup.NetworkGroup,
    DRepGroup.EconomicGroup,
    DRepGroup.TechnicalGroup,
    DRepGroup.GovGroup,
)
_SEC, _NOSPO = StakePoolGroup.SecurityGroup, StakePoolGroup.NoStakePoolGroup


# ---------------------------------------------------------------------------
# Voting thresholds
# ---------------------------------------------------------------------------


def _decode_record(r: _Reader, name: str, arity: int, body: Callable[[], Any]) -> Any:
    """``decodeRecordNamed name (const arity)``: definite ``arity`` or indefinite + break.

    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:644-698.
    """
    n = r.decode_list_len_or_indef()
    out = body()
    r.end_list_like(name, n, arity)
    return out


class _Thresholds:
    """Codecs shared by the two threshold records (every field a ``UnitInterval``)."""

    __slots__ = ()
    #: JSON key of each field, in record order.
    _JSON_KEYS: ClassVar[tuple[str, ...]]

    def _values(self) -> list[UnitInterval]:
        return [getattr(self, f.name) for f in fields(self)]  # type: ignore[arg-type]

    def to_cbor(self) -> bytes:
        """``encCBOR``: ``encodeListLen n``, then each field in record order."""
        vals = self._values()
        return _cbor().enc_list_len(len(vals)) + b"".join(v.to_cbor() for v in vals)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decodeRecordNamed`` of the fields in record order."""
        n = len(cls._JSON_KEYS)
        return _decode_record(
            r, cls.__name__, n, lambda: cls(*[UnitInterval.decode(r) for _ in range(n)])
        )

    def to_json(self) -> dict[str, object]:
        """``toJSON`` = ``object [...]``: aeson's ``KeyMap`` prints the keys sorted."""
        pairs = zip(self._JSON_KEYS, self._values(), strict=True)
        return {k: v.to_json() for k, v in sorted(pairs, key=lambda kv: kv[0])}

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON``: every key required, each a ``UnitInterval``."""
        a = _aeson()
        o = a.with_object(cls.__name__, v)
        return cls(*[UnitInterval.from_json(a.required(o, k)) for k in cls._JSON_KEYS])

    @classmethod
    def default(cls) -> Self:
        """``def``: every threshold is ``def = minBound`` = 0 (BaseTypes.hs:563-564)."""
        z = UnitInterval.min_bound()
        return cls(*[z for _ in cls._JSON_KEYS])


@dataclass(frozen=True, order=True, slots=True)
class PoolVotingThresholds(_Thresholds):
    """``PoolVotingThresholds`` (PParams.hs:305-312): SPO vote thresholds.

    CBOR: a 5-element list in field order (PParams.hs:358-375). JSON:
    PParams.hs:337-356.
    """

    pvt_motion_no_confidence: UnitInterval
    pvt_committee_normal: UnitInterval
    pvt_committee_no_confidence: UnitInterval
    pvt_hard_fork_initiation: UnitInterval
    pvt_p_p_security_group: UnitInterval

    _JSON_KEYS: ClassVar[tuple[str, ...]] = (
        "motionNoConfidence",
        "committeeNormal",
        "committeeNoConfidence",
        "hardForkInitiation",
        "ppSecurityGroup",
    )


@dataclass(frozen=True, order=True, slots=True)
class DRepVotingThresholds(_Thresholds):
    """``DRepVotingThresholds`` (PParams.hs:395-407): DRep vote thresholds.

    CBOR: a 10-element list in field order (PParams.hs:506-533). JSON:
    PParams.hs:417-446.
    """

    dvt_motion_no_confidence: UnitInterval
    dvt_committee_normal: UnitInterval
    dvt_committee_no_confidence: UnitInterval
    dvt_update_to_constitution: UnitInterval
    dvt_hard_fork_initiation: UnitInterval
    dvt_p_p_network_group: UnitInterval
    dvt_p_p_economic_group: UnitInterval
    dvt_p_p_technical_group: UnitInterval
    dvt_p_p_gov_group: UnitInterval
    dvt_treasury_withdrawal: UnitInterval

    _JSON_KEYS: ClassVar[tuple[str, ...]] = (
        "motionNoConfidence",
        "committeeNormal",
        "committeeNoConfidence",
        "updateToConstitution",
        "hardForkInitiation",
        "ppNetworkGroup",
        "ppEconomicGroup",
        "ppTechnicalGroup",
        "ppGovGroup",
        "treasuryWithdrawal",
    )


# ---------------------------------------------------------------------------
# CostModels: the raw Map Word8 [Int64] codec (CostModels.hs, cited as such)
# ---------------------------------------------------------------------------


def _flatten_cost_models(cms: CostModels) -> dict[int, tuple[int, ...]]:
    """``flattenCostModels``: valid and unknown models as one ``Word8 -> [Int64]`` map (CostModels.hs:524-529)."""
    out = {int(k): tuple(v) for k, v in cms.unknown.items()}
    for lang, cm in cms.valid.items():
        out[int(lang)] = tuple(cm.params)
    return out


def _cost_models_lenient_lazy(raw: Mapping[int, tuple[int, ...]]) -> CostModels:
    """``mkCostModelsLenientLazy`` (CostModels.hs:511-518): known languages valid, others unknown.

    ``mkCostModelLazy`` defers the evaluation context, which S5 (m7.5.8)
    builds; here a ``CostModel`` is ``(language, params)`` with none.
    """
    valid: dict[Language, CostModel] = {}
    unknown: dict[int, tuple[int, ...]] = {}
    for k, v in raw.items():
        lang = mk_language_enum(k)
        if lang is None:
            unknown[k] = tuple(v)
        else:
            valid[lang] = CostModel(lang, tuple(v))
    return CostModels(valid=valid, unknown=unknown)


def _update_cost_models(old: CostModels, new: CostModels) -> CostModels:
    """``updateCostModels old (CostModelsUpdate new)`` (CostModels.hs:473-485).

    Valid models of ``new`` replace those of ``old`` language by language;
    unknown ones are unioned (``new`` wins), then any unknown entry whose index
    now has a valid model is dropped.
    """
    valid = {**old.valid, **new.valid}
    unknown = {**old.unknown, **new.unknown}
    for lang in valid:
        unknown.pop(int(lang), None)
    return CostModels(valid=valid, unknown=unknown)


def _encode_int64_list(xs: tuple[int, ...]) -> bytes:
    """``encCBOR :: [Int64]`` = ``encodeList``: definite up to 23 elements, else indefinite.

    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs:499-508.
    """
    c = _cbor()
    body = b"".join(c.enc_integer(x) for x in xs)
    if len(xs) <= _LENGTH_THRESHOLD:
        return c.enc_list_len(len(xs)) + body
    return c.enc_list_len_indef() + body + c.enc_break()


def _encode_cost_models(cms: CostModels) -> bytes:
    """``encCBOR = encCBOR . flattenCostModels`` (CostModels.hs:548-549).

    ``encodeMap`` (Encoder.hs:397-408): keys ascending; definite up to 23
    entries, else indefinite.
    """
    c = _cbor()
    flat = _flatten_cost_models(cms)
    body = b"".join(c.enc_uint(k) + _encode_int64_list(flat[k]) for k in sorted(flat))
    if len(flat) <= _LENGTH_THRESHOLD:
        return c.enc_map_len(len(flat)) + body
    return c.enc_map_len_indef() + body + c.enc_break()


def _decode_int64_list(r: _Reader) -> tuple[int, ...]:
    """``decCBOR :: [Int64]`` = ``decodeList decodeInt64``: definite or indefinite (Decoder.hs:537-543)."""
    n = r.decode_list_len_or_indef()
    out: list[int] = []
    if n is None:
        while not r.decode_break_or():
            out.append(r.decode_int64())
    else:
        for _ in range(n):
            out.append(r.decode_int64())
    return tuple(out)


def _decode_cost_models(r: _Reader) -> CostModels:
    """``decCBOR :: CostModels`` = ``decodeCostModels`` (CostModels.hs:383-389).

    From protocol version 9 (all of Conway) this is
    ``decodeCostModelsLenientLazy``: ``decCBOR :: Map Word8 [Int64]``
    (``decodeMapLikeEnforceNoDuplicates``: definite or indefinite, a repeated
    key fails; Decoder.hs:800-846, 1033-1053), then
    :func:`_cost_models_lenient_lazy`. The pre-9 ``decodeCostModelsFailing``
    checks parameter counts against the evaluator and belongs to S5 (m7.5.8).
    """
    if r.version < 9:
        raise NotImplementedError("decodeCostModelsFailing (PV < 9) belongs to m7.5.8")
    n = r.decode_map_len_or_indef()
    entries: list[tuple[int, tuple[int, ...]]] = []

    def entry() -> None:
        k = r.decode_word(_WORD8_MAX)
        entries.append((k, _decode_int64_list(r)))

    if n is None:
        while not r.decode_break_or():
            entry()
    else:
        for _ in range(n):
            entry()
    raw = dict(entries)
    if len(raw) != len(entries):
        raise _decode_error(
            f"Final number of elements: {len(raw)} does not match the total count "
            f"that was decoded: {len(entries)}"
        )
    return _cost_models_lenient_lazy(raw)


def _cost_models_to_json(cms: CostModels) -> dict[str, object]:
    """``toJSON :: CostModels`` (CostModels.hs:557-564).

    Valid models keyed by language name, plus ``"Unknown"`` (keys are
    ``show`` of the ``Word8``) when there are unknown ones. Both are ``Map
    Text`` values, so the keys come out sorted.
    """
    out: dict[str, object] = {
        language_to_text(lang): list(cm.params) for lang, cm in cms.valid.items()
    }
    if cms.unknown:
        unk = {str(k): list(v) for k, v in cms.unknown.items()}
        out["Unknown"] = dict(sorted(unk.items()))
    return dict(sorted(out.items()))


def _parse_int64_array(v: object) -> tuple[int, ...]:
    a = _aeson()
    return tuple(
        a.parse_bounded_integral(x, _INT64_MIN, _INT64_MAX, "Int64")
        for x in a.with_array("[Int64]", v)
    )


def _cost_models_from_json(v: object) -> CostModels:
    """``parseJSON :: CostModels`` = ``parseCostModels True []`` (CostModels.hs:204-237).

    Each non-native language present by name is an array of ``Int64``
    (``parseCostModelAsArray``); ``"Unknown"`` is a ``Word8``-keyed map run
    through ``mkCostModelsLenient``; the two are combined with
    ``updateCostModels``. ``validateCostModel`` (``mkCostModel``) also builds
    the evaluation context, which is S5's (m7.5.8); for an array the Plutus
    side accepts any parameter count (too many or too few only warn,
    vendor/plutus/plutus-ledger-api/src/PlutusLedgerApi/Common/ParamName.hs:86-112),
    so nothing more is checked here. The object form (named parameters,
    ``parseCostModelAsMap``) needs S5's parameter-name tables.
    """
    a = _aeson()
    o = a.with_object("CostModels", v)
    valid: dict[Language, CostModel] = {}
    for lang in Language:
        present, val = a.optional(o, language_to_text(lang))
        if not present:
            continue
        if isinstance(val, dict):
            raise NotImplementedError(
                "named-parameter cost models (parseCostModelAsMap) need m7.5.8's parameter names"
            )
        if not isinstance(val, list):
            raise a.JsonParseError(f"Expected either an Array or an Object, but got: {val!r}")
        valid[lang] = CostModel(lang, _parse_int64_array(val))
    present, unk = a.optional(o, "Unknown")
    raw: dict[int, tuple[int, ...]] = {}
    if present and unk is not None:  # ``.:? "Unknown" .!= mempty``: null is absent
        for k, xs in a.with_object("Map Word8 [Int64]", unk).items():
            raw[a.parse_word_key(k, 8)] = _parse_int64_array(xs)
    return _update_cost_models(CostModels(valid=valid), _cost_models_lenient_lazy(raw))


# ---------------------------------------------------------------------------
# eraPParams
# ---------------------------------------------------------------------------


class _Codec(NamedTuple):
    enc: Callable[[Any], bytes]
    dec: Callable[[_Reader], Any]
    to_json: Callable[[Any], Any]
    from_json: Callable[[Any], Any]


def _word(bits: int) -> _Codec:
    """``Word16``/``Word32``: ``encodeWordN`` / ``decodeWordN``; JSON ``parseBoundedIntegral``."""
    hi = 2**bits - 1
    return _Codec(
        enc=lambda v: _cbor().enc_uint(v),
        dec=lambda r: r.decode_word(hi),
        to_json=lambda v: v,
        from_json=lambda v: _aeson().parse_bounded_integral(v, 0, hi, f"Word{bits}"),
    )


def _typed(cls: Any) -> _Codec:
    return _Codec(
        enc=lambda v: v.to_cbor(),
        dec=cls.decode,
        to_json=lambda v: v.to_json(),
        from_json=cls.from_json,
    )


_COST_MODELS = _Codec(
    enc=_encode_cost_models,
    dec=_decode_cost_models,
    to_json=_cost_models_to_json,
    from_json=_cost_models_from_json,
)


class PParam(NamedTuple):
    """One entry of ``eraPParams``: ``PParam {ppName, ppLens, ppUpdate}`` (Core/PParams.hs:828-848).

    ``attr`` is the record field (``ppLens``), ``name`` the JSON key
    (``ppName``), ``tag`` the ``PParamUpdate`` tag (``None`` when the
    parameter has no update), ``group`` its ``THKD`` group.
    """

    attr: str
    name: str
    tag: int | None
    group: PPGroups | None
    codec: _Codec


def _pp(attr: str, name: str, tag: int, d: DRepGroup, s: StakePoolGroup, codec: _Codec) -> PParam:
    return PParam(attr, name, tag, PPGroups(d, s), codec)


#: ``eraPParams @ConwayEra`` (PParams.hs:863-895), with the names and tags of
#: Shelley/PParams.hs:371-523, Alonzo/PParams.hs:654-707,
#: Babbage/PParams.hs:406-411 and PParams.hs:1267-1345, and the groups of the
#: record (PParams.hs:644-711).
ERA_PPARAMS: tuple[PParam, ...] = (
    _pp("cpp_tx_fee_per_byte", "txFeePerByte", 0, _E, _SEC, _typed(CoinPerByte)),
    _pp("cpp_tx_fee_fixed", "txFeeFixed", 1, _E, _SEC, _typed(CompactCoin)),
    _pp("cpp_max_b_b_size", "maxBlockBodySize", 2, _N, _SEC, _word(32)),
    _pp("cpp_max_tx_size", "maxTxSize", 3, _N, _SEC, _word(32)),
    _pp("cpp_max_b_h_size", "maxBlockHeaderSize", 4, _N, _SEC, _word(16)),
    _pp("cpp_key_deposit", "stakeAddressDeposit", 5, _E, _NOSPO, _typed(CompactCoin)),
    _pp("cpp_pool_deposit", "stakePoolDeposit", 6, _E, _NOSPO, _typed(CompactCoin)),
    _pp("cpp_e_max", "poolRetireMaxEpoch", 7, _T, _NOSPO, _typed(EpochInterval)),
    _pp("cpp_n_opt", "stakePoolTargetNum", 8, _T, _NOSPO, _word(16)),
    _pp("cpp_a0", "poolPledgeInfluence", 9, _T, _NOSPO, _typed(NonNegativeInterval)),
    _pp("cpp_rho", "monetaryExpansion", 10, _E, _NOSPO, _typed(UnitInterval)),
    _pp("cpp_tau", "treasuryCut", 11, _E, _NOSPO, _typed(UnitInterval)),
    PParam("cpp_protocol_version", "protocolVersion", None, None, _typed(ProtVer)),
    _pp("cpp_min_pool_cost", "minPoolCost", 16, _E, _NOSPO, _typed(CompactCoin)),
    _pp("cpp_coins_per_u_tx_o_byte", "utxoCostPerByte", 17, _E, _SEC, _typed(CoinPerByte)),
    _pp("cpp_cost_models", "costModels", 18, _T, _NOSPO, _COST_MODELS),
    _pp("cpp_prices", "executionUnitPrices", 19, _E, _NOSPO, _typed(Prices)),
    _pp("cpp_max_tx_ex_units", "maxTxExecutionUnits", 20, _N, _NOSPO, _typed(OrdExUnits)),
    _pp("cpp_max_block_ex_units", "maxBlockExecutionUnits", 21, _N, _SEC, _typed(OrdExUnits)),
    _pp("cpp_max_val_size", "maxValueSize", 22, _N, _SEC, _word(32)),
    _pp("cpp_collateral_percentage", "collateralPercentage", 23, _T, _NOSPO, _word(16)),
    _pp("cpp_max_collateral_inputs", "maxCollateralInputs", 24, _N, _NOSPO, _word(16)),
    _pp(
        "cpp_pool_voting_thresholds",
        "poolVotingThresholds",
        25,
        _G,
        _NOSPO,
        _typed(PoolVotingThresholds),
    ),
    _pp(
        "cpp_d_rep_voting_thresholds",
        "dRepVotingThresholds",
        26,
        _G,
        _NOSPO,
        _typed(DRepVotingThresholds),
    ),
    _pp("cpp_committee_min_size", "committeeMinSize", 27, _G, _NOSPO, _word(16)),
    _pp(
        "cpp_committee_max_term_length",
        "committeeMaxTermLength",
        28,
        _G,
        _NOSPO,
        _typed(EpochInterval),
    ),
    _pp("cpp_gov_action_lifetime", "govActionLifetime", 29, _G, _NOSPO, _typed(EpochInterval)),
    _pp("cpp_gov_action_deposit", "govActionDeposit", 30, _G, _SEC, _typed(CompactCoin)),
    _pp("cpp_d_rep_deposit", "dRepDeposit", 31, _G, _NOSPO, _typed(CompactCoin)),
    _pp("cpp_d_rep_activity", "dRepActivity", 32, _G, _NOSPO, _typed(EpochInterval)),
    _pp(
        "cpp_min_fee_ref_script_cost_per_byte",
        "minFeeRefScriptCostPerByte",
        33,
        _E,
        _SEC,
        _typed(NonNegativeInterval),
    ),
)

#: The ``THKD ('PPGroups d s)`` group of every updatable field (PParams.hs:644-711).
PP_GROUPS: Mapping[str, PPGroups] = {p.attr: p.group for p in ERA_PPARAMS if p.group is not None}

_UPDATABLE = tuple(p for p in ERA_PPARAMS if p.tag is not None)
_BY_TAG = {p.tag: p for p in _UPDATABLE}


# ---------------------------------------------------------------------------
# ConwayPParams
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ConwayPParams:
    """``PParams ConwayEra`` = ``ConwayPParams Identity ConwayEra`` (PParams.hs:644-711).

    Field order is the record's, which is also ``eraPParams`` order. ``Eq`` is
    structural, like the derived Haskell instance.
    """

    cpp_tx_fee_per_byte: CoinPerByte
    cpp_tx_fee_fixed: CompactCoin
    cpp_max_b_b_size: int  # Word32
    cpp_max_tx_size: int  # Word32
    cpp_max_b_h_size: int  # Word16
    cpp_key_deposit: CompactCoin
    cpp_pool_deposit: CompactCoin
    cpp_e_max: EpochInterval
    cpp_n_opt: int  # Word16
    cpp_a0: NonNegativeInterval
    cpp_rho: UnitInterval
    cpp_tau: UnitInterval
    cpp_protocol_version: ProtVer
    cpp_min_pool_cost: CompactCoin
    cpp_coins_per_u_tx_o_byte: CoinPerByte
    cpp_cost_models: CostModels
    cpp_prices: Prices
    cpp_max_tx_ex_units: OrdExUnits
    cpp_max_block_ex_units: OrdExUnits
    cpp_max_val_size: int  # Word32
    cpp_collateral_percentage: int  # Word16
    cpp_max_collateral_inputs: int  # Word16
    cpp_pool_voting_thresholds: PoolVotingThresholds
    cpp_d_rep_voting_thresholds: DRepVotingThresholds
    cpp_committee_min_size: int  # Word16
    cpp_committee_max_term_length: EpochInterval
    cpp_gov_action_lifetime: EpochInterval
    cpp_gov_action_deposit: CompactCoin
    cpp_d_rep_deposit: CompactCoin
    cpp_d_rep_activity: EpochInterval
    cpp_min_fee_ref_script_cost_per_byte: NonNegativeInterval

    @classmethod
    def empty(cls) -> ConwayPParams:
        """``emptyConwayPParams`` (``def`` = ``emptyPParams``, PParams.hs:987-1023)."""
        z = CompactCoin(0)
        e0 = EpochInterval(0)
        nn0 = NonNegativeInterval.min_bound()
        u0 = UnitInterval.min_bound()
        return cls(
            cpp_tx_fee_per_byte=CoinPerByte(z),
            cpp_tx_fee_fixed=z,
            cpp_max_b_b_size=0,
            cpp_max_tx_size=2048,
            cpp_max_b_h_size=0,
            cpp_key_deposit=z,
            cpp_pool_deposit=z,
            cpp_e_max=e0,
            cpp_n_opt=100,
            cpp_a0=nn0,
            cpp_rho=u0,
            cpp_tau=u0,
            cpp_protocol_version=ProtVer(_CONWAY_PROT_VER_LOW, 0),
            cpp_min_pool_cost=z,
            cpp_coins_per_u_tx_o_byte=CoinPerByte(z),
            cpp_cost_models=CostModels(),
            cpp_prices=Prices(nn0, nn0),
            cpp_max_tx_ex_units=OrdExUnits(ExUnits(0, 0)),
            cpp_max_block_ex_units=OrdExUnits(ExUnits(0, 0)),
            cpp_max_val_size=0,
            cpp_collateral_percentage=150,
            cpp_max_collateral_inputs=5,
            cpp_pool_voting_thresholds=PoolVotingThresholds.default(),
            cpp_d_rep_voting_thresholds=DRepVotingThresholds.default(),
            cpp_committee_min_size=0,
            cpp_committee_max_term_length=e0,
            cpp_gov_action_lifetime=e0,
            cpp_gov_action_deposit=z,
            cpp_d_rep_deposit=z,
            cpp_d_rep_activity=e0,
            cpp_min_fee_ref_script_cost_per_byte=nn0,
        )

    def to_cbor(self) -> bytes:
        """``encCBOR``: ``encodeListLen 31``, then each ``eraPParams`` field (Core/PParams.hs:204-209)."""
        c = _cbor()
        return c.enc_list_len(len(ERA_PPARAMS)) + b"".join(
            p.codec.enc(getattr(self, p.attr)) for p in ERA_PPARAMS
        )

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR`` over the whole input at major protocol version ``version``."""
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decodeRecordNamed "PParams ConwayEra" (const 31)``, fields in order (Core/PParams.hs:211-219)."""
        return _decode_record(
            r,
            "PParams ConwayEra",
            len(ERA_PPARAMS),
            lambda: cls(**{p.attr: p.codec.dec(r) for p in ERA_PPARAMS}),
        )

    def to_json(self) -> dict[str, object]:
        """``toJSON`` via ``KeyValuePairs``: every parameter by ``ppName``, in ``eraPParams`` order.

        Core/PParams.hs:191-195, 763-767; ``toEncoding = pairs`` keeps that
        order (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:1051-1055).
        """
        return {p.name: p.codec.to_json(getattr(self, p.attr)) for p in ERA_PPARAMS}

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON`` (Core/PParams.hs:197-202): every ``ppName`` key is required."""
        a = _aeson()
        o = a.with_object("PParams ConwayEra", v)
        return cls(**{p.attr: p.codec.from_json(a.required(o, p.name)) for p in ERA_PPARAMS})

    def apply_pp_update(self, ppu: PParamsUpdate) -> ConwayPParams:
        """``applyPPUpdates`` = ``conwayApplyPPUpdates`` (PParams.hs:831-832, 1184-1232).

        Every field the update sets replaces the current value, except
        ``costModels``, which is merged with ``updateCostModels``. The
        protocol version never changes through an update.
        """
        changes: dict[str, Any] = {}
        for p in _UPDATABLE:
            new = getattr(ppu, p.attr)
            if new is None:
                continue
            if p.attr == "cpp_cost_models":
                new = _update_cost_models(self.cpp_cost_models, new)
            changes[p.attr] = new
        return replace(self, **changes)


# ---------------------------------------------------------------------------
# PParamsUpdate
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PParamsUpdate:
    """``PParamsUpdate ConwayEra`` = ``ConwayPParams StrictMaybe ConwayEra``.

    Same fields as :class:`ConwayPParams` minus ``cpp_protocol_version``; each
    is ``None`` (``SNothing``) unless the update sets it. ``PParamsUpdate()`` is
    ``emptyConwayPParamsUpdate`` (PParams.hs:1025-1060). CBOR is a map from
    each set parameter's update tag to its value.
    """

    cpp_tx_fee_per_byte: CoinPerByte | None = None
    cpp_tx_fee_fixed: CompactCoin | None = None
    cpp_max_b_b_size: int | None = None
    cpp_max_tx_size: int | None = None
    cpp_max_b_h_size: int | None = None
    cpp_key_deposit: CompactCoin | None = None
    cpp_pool_deposit: CompactCoin | None = None
    cpp_e_max: EpochInterval | None = None
    cpp_n_opt: int | None = None
    cpp_a0: NonNegativeInterval | None = None
    cpp_rho: UnitInterval | None = None
    cpp_tau: UnitInterval | None = None
    cpp_min_pool_cost: CompactCoin | None = None
    cpp_coins_per_u_tx_o_byte: CoinPerByte | None = None
    cpp_cost_models: CostModels | None = None
    cpp_prices: Prices | None = None
    cpp_max_tx_ex_units: OrdExUnits | None = None
    cpp_max_block_ex_units: OrdExUnits | None = None
    cpp_max_val_size: int | None = None
    cpp_collateral_percentage: int | None = None
    cpp_max_collateral_inputs: int | None = None
    cpp_pool_voting_thresholds: PoolVotingThresholds | None = None
    cpp_d_rep_voting_thresholds: DRepVotingThresholds | None = None
    cpp_committee_min_size: int | None = None
    cpp_committee_max_term_length: EpochInterval | None = None
    cpp_gov_action_lifetime: EpochInterval | None = None
    cpp_gov_action_deposit: CompactCoin | None = None
    cpp_d_rep_deposit: CompactCoin | None = None
    cpp_d_rep_activity: EpochInterval | None = None
    cpp_min_fee_ref_script_cost_per_byte: NonNegativeInterval | None = None

    def is_empty(self) -> bool:
        """``ppu == emptyPParamsUpdate``: no field set."""
        return all(getattr(self, f.name) is None for f in fields(self))

    def to_cbor(self) -> bytes:
        """``encCBOR`` (Core/PParams.hs:250-262): ``encodeMapLen n``, then ``tag ↦ value`` per set field.

        Entries follow ``eraPParams`` order (ascending tags); the map length is
        always definite.
        """
        c = _cbor()
        entries = [
            c.enc_uint(p.tag) + p.codec.enc(getattr(self, p.attr))
            for p in _UPDATABLE
            if getattr(self, p.attr) is not None
        ]
        return c.enc_map_len(len(entries)) + b"".join(entries)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decCBOR`` (Core/PParams.hs:264-300): ``SparseKeyed`` over the update tags.

        A definite or indefinite map (``decodeSparse``,
        vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:545-597):
        each key is a ``Word``; a key seen twice fails ("Duplicate key"), a
        key that is not a Conway update tag fails (``invalidField``), each
        value is that parameter's ``decCBOR``. No key is required, so ``{}``
        decodes to the empty update (which ``ppuWellFormed`` then rejects).
        From version 12 Haskell switches to ``decodeSparseKeyed``
        (Decoding/Decoder.hs:1219-1278), which accepts and rejects the same
        inputs; Conway decodes at 9-11 only (``ProtVerHigh ConwayEra = 11``).
        """
        n = r.decode_map_len_or_indef()
        seen: set[int] = set()
        vals: dict[str, Any] = {}

        def field() -> None:
            tag = r.decode_word()
            if tag in seen:
                raise _decode_error(
                    f"Duplicate key: {tag} while decoding type PParamsUpdate ConwayEra"
                )
            p = _BY_TAG.get(tag)
            if p is None:
                raise _decode_error(f"Invalid field: {tag}")
            seen.add(tag)
            vals[p.attr] = p.codec.dec(r)

        if n is None:
            while not r.decode_break_or():
                field()
        else:
            for _ in range(n):
                field()
        return cls(**vals)

    def to_json(self) -> dict[str, object]:
        """``toJSON`` via ``KeyValuePairs``: set fields only, in ``eraPParams`` order (Core/PParams.hs:769-773)."""
        return {
            p.name: p.codec.to_json(getattr(self, p.attr))
            for p in _UPDATABLE
            if getattr(self, p.attr) is not None
        }

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON`` (Core/PParams.hs:313-323): each ``ppName`` key is optional (``.:!``).

        A present key is parsed even for a parameter with no update: a
        ``protocolVersion`` key must be a valid ``ProtVer`` and is then
        ignored (``setPpu = const id``).
        """
        a = _aeson()
        o = a.with_object("PParamsUpdate ConwayEra", v)
        vals: dict[str, Any] = {}
        for p in ERA_PPARAMS:
            present, x = a.optional(o, p.name)
            if not present:
                continue
            parsed = p.codec.from_json(x)
            if p.tag is not None:
                vals[p.attr] = parsed
        return cls(**vals)

    def modified_pp_groups(self) -> frozenset[PPGroups]:
        """``modifiedPPGroups`` (PParams.hs:174-182)."""
        return modified_pp_groups(self)


def modified_pp_groups(ppu: PParamsUpdate) -> frozenset[PPGroups]:
    """``modifiedPPGroups``: the group of every field ``ppu`` sets.

    The generic ``collectModifiedPPGroups`` over the record (PParams.hs:174-182,
    1234-1257) applies ``ppGroup`` (PParams.hs:626-633) to each ``THKD`` field:
    ``SNothing`` contributes nothing, ``SJust`` its ``PPGroups``.
    """
    return frozenset(PP_GROUPS[p.attr] for p in _UPDATABLE if getattr(ppu, p.attr) is not None)


def pp_u_well_formed(pv: ProtVer, ppu: PParamsUpdate) -> bool:
    """``ppuWellFormed``: the GOV-rule well-formedness check of a parameter update.

    Haskell: Cardano.Ledger.Conway.PParams.ppuWellFormed (``ConwayEraPParams
    ConwayEra`` instance, PParams.hs:935-963), called by the GOV rule for a
    ``ParameterChange``
    (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Gov.hs:398).
    Each listed field, when set, must be non-zero; ``coinsPerUTxOByte`` only
    outside the bootstrap phase (PV 9); the update must not be empty; and from
    PV 11 ``nOpt`` must not be zero.
    """
    from vibe.cardano.ledger.eras.conway.era import (
        hardfork_conway_bootstrap_phase,
        ppu_well_formed_checks_n_opt,
    )

    def is_valid(attr: str, ok: Callable[[Any], bool]) -> bool:
        x = getattr(ppu, attr)
        return x is None or ok(x)

    def nz(x: int) -> bool:
        return x != 0

    def nz_epochs(x: EpochInterval) -> bool:
        return x != EpochInterval(0)

    def nz_coin(x: CompactCoin) -> bool:
        return x != CompactCoin(0)

    return all(
        (
            # Numbers
            is_valid("cpp_max_b_b_size", nz),
            is_valid("cpp_max_tx_size", nz),
            is_valid("cpp_max_b_h_size", nz),
            is_valid("cpp_max_val_size", nz),
            is_valid("cpp_collateral_percentage", nz),
            is_valid("cpp_committee_max_term_length", nz_epochs),
            is_valid("cpp_gov_action_lifetime", nz_epochs),
            # Coins
            is_valid("cpp_pool_deposit", nz_coin),
            is_valid("cpp_gov_action_deposit", nz_coin),
            is_valid("cpp_d_rep_deposit", nz_coin),
            hardfork_conway_bootstrap_phase(pv)
            or is_valid("cpp_coins_per_u_tx_o_byte", lambda x: nz_coin(x.un_coin_per_byte)),
            not ppu.is_empty(),
            not ppu_well_formed_checks_n_opt(pv) or is_valid("cpp_n_opt", nz),
        )
    )
