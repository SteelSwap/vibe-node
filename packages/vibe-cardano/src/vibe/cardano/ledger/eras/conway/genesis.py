"""The Conway genesis: the typed ``ConwayGenesis`` record and its JSON decoder.

Haskell: ``Cardano.Ledger.Conway.Genesis``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Genesis.hs,
cited as ``Genesis.hs``): ``ConwayExtraConfig`` (:87-103), ``ConwayGenesis``
(:105-112) and its ``FromJSON`` instance (:156-165); the upgrade parameters
``UpgradeConwayPParams`` and their ``FromJSON``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:747-758,
1083-1096); ``Constitution`` and ``Committee``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance/Procedures.hs:656-662,
1025-1029); ``Anchor`` (BaseTypes.hs:1020-1024); ``FromJSONKey Credential``
(``parseCredential``, Credential.hs:170-190).

The values of ``delegs`` and ``initialDReps`` (``Delegatee`` and
``DRepState`` JSON) are kept as JSON values until m7.4.18, which injects
them; their keys are decoded (gap "Genesis files: injection payloads are not
schema-checked", docs/specs/gap-analysis.md).

Created by plan module m7.3.7 (rework plan §2.3 #10); m7.4.18 owns it
afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import EpochInterval, NonNegativeInterval, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.genesis_json import (
    InjectionData,
    NoInjection,
    parse_hash,
    parse_injection_data,
    parse_list_map,
    parse_map,
    parse_word,
)
from vibe.cardano.ledger.core.plutus.cost_models import CostModel, _guard_number_of_parameters
from vibe.cardano.ledger.core.plutus.cost_models import _parse_int64_list as _int64_list
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds

__haskell_api__ = "Cardano.Ledger.Conway.Genesis"

__all__ = [
    "Anchor",
    "Committee",
    "Constitution",
    "ConwayExtraConfig",
    "ConwayGenesis",
    "Credential",
    "UpgradeConwayPParams",
    "conway_genesis_from_json",
    "parse_credential",
]

_WORD16 = parse_word(16)
_WORD64 = parse_word(64)
_HASH28 = 28
_HASH32 = 32


# ---------------------------------------------------------------------------
# Credentials, anchors, constitution, committee
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True, slots=True)
class Credential:
    """``Credential kr``: ``KeyHashObj`` (``is_script = False``) or ``ScriptHashObj``.

    Haskell: ``Cardano.Ledger.Credential.Credential``; here only as a genesis
    key (``credToText``/``parseCredential``, Credential.hs:170-195).
    """

    is_script: bool
    hash: bytes


def parse_credential(text: str) -> Credential:
    """``parseCredential`` (Credential.hs:173-190): ``keyHash-<hex>`` or ``scriptHash-<hex>``.

    ``T.splitOn "-"`` must give exactly two parts; the hash goes through
    ``hashFromTextAsHex`` (28 bytes).
    """
    parts = text.split("-")
    if len(parts) == 2 and parts[0] in ("keyHash", "scriptHash"):
        h = parts[1]
        if _is_hex(h) and len(h) == 2 * _HASH28:
            return Credential(parts[0] == "scriptHash", bytes.fromhex(h))
        raise a.JsonParseError(f"Invalid hash: {a.show_text(h)}")
    raise a.JsonParseError(f"Invalid credential: {a.show_text(text)}")


def _is_hex(s: str) -> bool:
    return len(s) % 2 == 0 and all(c in "0123456789abcdefABCDEF" for c in s)


def _text(v: object) -> str:
    if not isinstance(v, str):
        raise a.JsonParseError(
            f"parsing Text failed, expected String, but encountered {a._kind(v)}"
        )
    return v


@dataclass(frozen=True, slots=True)
class Anchor:
    """``Anchor {anchorUrl, anchorDataHash}`` (BaseTypes.hs:1020-1024).

    ``url`` is the ``Url`` text (its JSON is the plain ``Text``, newtype-derived,
    BaseTypes.hs:675-677); ``data_hash`` the 32-byte ``SafeHash``.
    """

    url: str
    data_hash: bytes

    @classmethod
    def from_json(cls, v: object) -> Anchor:
        o = a.with_object("Anchor", v)
        return cls(
            url=a.field(o, "url", _text), data_hash=a.field(o, "dataHash", parse_hash(_HASH32))
        )


@dataclass(frozen=True, slots=True)
class Constitution:
    """``Constitution {constitutionAnchor, constitutionGuardrailsScriptHash}`` (Procedures.hs:1025-1029)."""

    anchor: Anchor
    guardrails_script_hash: bytes | None

    @classmethod
    def from_json(cls, v: object) -> Constitution:
        o = a.with_object("Constitution", v)
        return cls(
            anchor=a.field(o, "anchor", Anchor.from_json),
            guardrails_script_hash=a.field_maybe(o, "script", parse_hash(_HASH28)),
        )


@dataclass(frozen=True, slots=True)
class Committee:
    """``Committee {committeeMembers, committeeThreshold}`` (Procedures.hs:656-662).

    ``members`` maps each cold credential to its expiry epoch (``Map``, so in
    key order).
    """

    members: dict[Credential, int]
    threshold: UnitInterval

    @classmethod
    def from_json(cls, v: object) -> Committee:
        o = a.with_object("Committee", v)
        return cls(
            members=a.field(o, "members", parse_map(parse_credential, _WORD64)),
            threshold=a.field(o, "threshold", UnitInterval.from_json),
        )


# ---------------------------------------------------------------------------
# UpgradeConwayPParams
# ---------------------------------------------------------------------------


def _plutus_v3_cost_model(v: object) -> CostModel:
    """``parseCostModelAsArray False PlutusV3 =<< o .: "plutusV3CostModel"`` (PParams.hs:1096).

    The ``.:`` only parses an ``Array`` (aeson ``withArray "Vector"``); the
    elements and the 251-parameter guard run after it, outside the key, so
    their errors are reported at the object's path.
    """
    return CostModel(Language.PlutusV3, _int64_list(v))


@dataclass(frozen=True, slots=True)
class UpgradeConwayPParams:
    """The parameters Conway adds on top of Babbage's (``UpgradeConwayPParams Identity``).

    Haskell: PParams.hs:747-758; field names are the ``ucpp*`` fields in snake_case.
    """

    pool_voting_thresholds: PoolVotingThresholds
    drep_voting_thresholds: DRepVotingThresholds
    committee_min_size: int
    committee_max_term_length: EpochInterval
    gov_action_lifetime: EpochInterval
    gov_action_deposit: Coin
    drep_deposit: Coin
    drep_activity: EpochInterval
    min_fee_ref_script_cost_per_byte: NonNegativeInterval
    plutus_v3_cost_model: CostModel

    @classmethod
    def from_json(cls, v: object) -> UpgradeConwayPParams:
        """``parseJSON`` (PParams.hs:1083-1096), fields in this order."""
        o = a.with_object("UpgradeConwayPParams", v)
        f = a.field
        pvt = f(o, "poolVotingThresholds", PoolVotingThresholds.from_json)
        dvt = f(o, "dRepVotingThresholds", DRepVotingThresholds.from_json)
        cms = f(o, "committeeMinSize", _WORD16)
        cmtl = f(o, "committeeMaxTermLength", EpochInterval.from_json)
        gal = f(o, "govActionLifetime", EpochInterval.from_json)
        gad = f(o, "govActionDeposit", Coin.from_json)
        dd = f(o, "dRepDeposit", Coin.from_json)
        da = f(o, "dRepActivity", EpochInterval.from_json)
        mfr = f(o, "minFeeRefScriptCostPerByte", NonNegativeInterval.from_json)
        raw = f(o, "plutusV3CostModel", lambda x: a.with_array("Vector", x))
        cm = _plutus_v3_cost_model(raw)
        _guard_number_of_parameters(Language.PlutusV3, len(raw))
        return cls(pvt, dvt, cms, cmtl, gal, gad, dd, da, mfr, cm)


# ---------------------------------------------------------------------------
# ConwayGenesis
# ---------------------------------------------------------------------------


def _raw(v: object) -> object:
    return v


@dataclass(frozen=True, slots=True)
class ConwayExtraConfig:
    """``ConwayExtraConfig {cecDelegs, cecInitialDReps}`` (Genesis.hs:87-103)."""

    delegs: InjectionData
    initial_dreps: InjectionData

    @classmethod
    def from_json(cls, v: object) -> ConwayExtraConfig:
        o = a.with_object("ConwayExtraConfig", v)
        p = parse_injection_data(parse_credential, _raw)
        delegs = a.field_maybe(o, "delegs", p)
        dreps = a.field_maybe(o, "initialDReps", p)
        return cls(
            delegs=NoInjection() if delegs is None else delegs,
            initial_dreps=NoInjection() if dreps is None else dreps,
        )


@dataclass(frozen=True, slots=True)
class ConwayGenesis:
    """The Conway genesis file, typed (Genesis.hs:105-112; ``cg*`` fields in snake_case).

    ``cg_delegs`` and ``cg_initial_dreps`` are ``ListMap``s (key order) whose
    values stay JSON (module docstring).
    """

    cg_upgrade_pparams: UpgradeConwayPParams
    cg_constitution: Constitution
    cg_committee: Committee
    cg_delegs: tuple[tuple[Credential, object], ...]
    cg_initial_dreps: tuple[tuple[Credential, object], ...]
    cg_extra_config: ConwayExtraConfig | None

    @classmethod
    def from_json(cls, v: object) -> ConwayGenesis:
        return conway_genesis_from_json(v)


def conway_genesis_from_json(v: object) -> ConwayGenesis:
    """``parseJSON :: ConwayGenesis`` (Genesis.hs:156-165), in Haskell's ``do`` order.

    The upgrade parameters are parsed from the same object
    (``parseJSON (Object obj)``), so their keys sit at the top level.
    """
    o = a.with_object("ConwayGenesis", v)
    upgrade = UpgradeConwayPParams.from_json(o)
    constitution = a.field(o, "constitution", Constitution.from_json)
    committee = a.field(o, "committee", Committee.from_json)
    list_map = parse_list_map(parse_credential, _raw)
    delegs = a.field_maybe(o, "delegs", list_map) or ()
    dreps = a.field_maybe(o, "initialDReps", list_map) or ()
    extra = a.field_maybe(o, "extraConfig", ConwayExtraConfig.from_json)
    return ConwayGenesis(upgrade, constitution, committee, delegs, dreps, extra)
