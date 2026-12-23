"""The JSON decoders of :mod:`vibe.cardano.ledger.eras.conway.genesis` (its ``FromJSON`` instances).

Kept out of the contract module, which may import only the standard library
and other contracts (rework plan §2.1); the contract's ``from_json`` methods
import these lazily. Haskell references are in the contract's docstring.
"""

from __future__ import annotations

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.base_types import EpochInterval, NonNegativeInterval, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.genesis_json import (
    parse_hash,
    parse_injection_data,
    parse_list_map,
    parse_map,
    parse_word,
)
from vibe.cardano.ledger.core.plutus.cost_models import CostModel, _guard_number_of_parameters
from vibe.cardano.ledger.core.plutus.cost_models import _parse_int64_list as _int64_list
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.conway.genesis import (
    Anchor,
    Committee,
    Constitution,
    ConwayExtraConfig,
    ConwayGenesis,
    Credential,
    UpgradeConwayPParams,
)
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds
from vibe.cardano.ledger.eras.shelley.genesis import NoInjection

_WORD16 = parse_word(16)


_WORD64 = parse_word(64)


_HASH28 = 28


_HASH32 = 32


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


def anchor_from_json(v: object) -> Anchor:
    o = a.with_object("Anchor", v)
    return Anchor(
        url=a.field(o, "url", _text), data_hash=a.field(o, "dataHash", parse_hash(_HASH32))
    )


def constitution_from_json(v: object) -> Constitution:
    o = a.with_object("Constitution", v)
    return Constitution(
        anchor=a.field(o, "anchor", Anchor.from_json),
        guardrails_script_hash=a.field_maybe(o, "script", parse_hash(_HASH28)),
    )


def committee_from_json(v: object) -> Committee:
    o = a.with_object("Committee", v)
    return Committee(
        members=a.field(o, "members", parse_map(parse_credential, _WORD64)),
        threshold=a.field(o, "threshold", UnitInterval.from_json),
    )


def _plutus_v3_cost_model(v: object) -> CostModel:
    """``parseCostModelAsArray False PlutusV3 =<< o .: "plutusV3CostModel"`` (PParams.hs:1096).

    The ``.:`` only parses an ``Array`` (aeson ``withArray "Vector"``); the
    elements and the 251-parameter guard run after it, outside the key, so
    their errors are reported at the object's path.
    """
    return CostModel(Language.PlutusV3, _int64_list(v))


def upgrade_conway_p_params_from_json(v: object) -> UpgradeConwayPParams:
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
    return UpgradeConwayPParams(pvt, dvt, cms, cmtl, gal, gad, dd, da, mfr, cm)


def _raw(v: object) -> object:
    return v


def conway_extra_config_from_json(v: object) -> ConwayExtraConfig:
    o = a.with_object("ConwayExtraConfig", v)
    p = parse_injection_data(parse_credential, _raw)
    delegs = a.field_maybe(o, "delegs", p)
    dreps = a.field_maybe(o, "initialDReps", p)
    return ConwayExtraConfig(
        delegs=NoInjection() if delegs is None else delegs,
        initial_dreps=NoInjection() if dreps is None else dreps,
    )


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
