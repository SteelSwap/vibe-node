"""The JSON decoders of :mod:`vibe.cardano.ledger.eras.conway.genesis` (its ``FromJSON`` instances).

Kept out of the contract module, which may import only the standard library
and other contracts (rework plan §2.1); the contract's ``from_json`` methods
import these lazily. Haskell references are in the contract's docstring.
"""

from __future__ import annotations

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core._ledger_json import (
    parse_anchor,
    parse_credential_key,
    parse_drep,
    parse_drep_state,
    parse_key_hash,
)
from vibe.cardano.ledger.core.base_types import EpochInterval, NonNegativeInterval, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.genesis_json import (
    parse_hash,
    parse_injection_data,
    parse_list_map,
    parse_map,
    parse_word,
)
from vibe.cardano.ledger.core.keys import ScriptHash
from vibe.cardano.ledger.core.plutus.cost_models import parse_cost_model_as_array
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.conway.genesis import (
    Committee,
    Constitution,
    ConwayExtraConfig,
    ConwayGenesis,
    UpgradeConwayPParams,
)
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds
from vibe.cardano.ledger.eras.conway.tx_cert import (
    Delegatee,
    DelegStake,
    DelegStakeVote,
    DelegVote,
)
from vibe.cardano.ledger.eras.shelley.genesis import NoInjection

_WORD16 = parse_word(16)


_WORD64 = parse_word(64)


_HASH28 = 28


parse_credential = parse_credential_key


def constitution_from_json(v: object) -> Constitution:
    """``parseJSON :: Constitution era`` (Procedures.hs:1025-1029): ``anchor``, then ``script`` (``.:?``)."""
    o = a.with_object("Constitution", v)
    anchor = a.field(o, "anchor", parse_anchor)
    script = a.field_maybe(o, "script", parse_hash(_HASH28))
    return Constitution(
        anchor=anchor, guardrails_script_hash=None if script is None else ScriptHash(script)
    )


def committee_from_json(v: object) -> Committee:
    """``parseJSON :: Committee era`` (Procedures.hs:656-662): ``members`` (a ``Map``), ``threshold``."""
    o = a.with_object("Committee", v)
    return Committee(
        committee_members=a.field(o, "members", parse_map(parse_credential_key, _WORD64)),
        committee_threshold=a.field(o, "threshold", UnitInterval.from_json),
    )


def delegatee_from_json(v: object) -> Delegatee:
    """``parseJSON :: Delegatee`` (TxCert.hs:401-409): ``poolId`` and ``dRep``, both ``.:?``.

    Other keys (the ``kind`` that ``toJSON`` writes) are ignored.
    """
    o = a.with_object("Delegatee", v)
    pool_id = a.field_maybe(o, "poolId", parse_key_hash)
    drep = a.field_maybe(o, "dRep", parse_drep)
    if pool_id is not None and drep is None:
        return DelegStake(pool_id)
    if pool_id is None and drep is not None:
        return DelegVote(drep)
    if pool_id is not None and drep is not None:
        return DelegStakeVote(pool_id, drep)
    raise a.JsonParseError("Object does not contain a dRep or a poolId field")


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
    # ``parseCostModelAsArray False PlutusV3 =<< o .: "plutusV3CostModel"``
    # (PParams.hs:1096): the ``.:`` only parses an ``Array`` (aeson ``withArray
    # "Vector"``); the elements, ``validateCostModel`` and the 251-parameter
    # guard run after it, outside the key, so their errors carry the object's path.
    raw = f(o, "plutusV3CostModel", lambda x: a.with_array("Vector", x))
    cm = parse_cost_model_as_array(False, Language.PlutusV3, raw)
    return UpgradeConwayPParams(pvt, dvt, cms, cmtl, gal, gad, dd, da, mfr, cm)


def conway_extra_config_from_json(v: object) -> ConwayExtraConfig:
    """``parseJSON :: ConwayExtraConfig`` (Genesis.hs:96-103): ``delegs``, ``initialDReps`` (``.:?``)."""
    o = a.with_object("ConwayExtraConfig", v)
    delegs = a.field_maybe(
        o, "delegs", parse_injection_data(parse_credential, delegatee_from_json)
    )
    dreps = a.field_maybe(
        o, "initialDReps", parse_injection_data(parse_credential, parse_drep_state)
    )
    return ConwayExtraConfig(
        cec_delegs=NoInjection() if delegs is None else delegs,
        cec_initial_dreps=NoInjection() if dreps is None else dreps,
    )


def conway_genesis_from_json(v: object) -> ConwayGenesis:
    """``parseJSON :: ConwayGenesis`` (Genesis.hs:156-165), in Haskell's ``do`` order.

    The upgrade parameters are parsed from the same object
    (``parseJSON (Object obj)``), so their keys sit at the top level.
    """
    o = a.with_object("ConwayGenesis", v)
    upgrade = UpgradeConwayPParams.from_json(o)
    constitution = a.field(o, "constitution", constitution_from_json)
    committee = a.field(o, "committee", committee_from_json)
    delegs = (
        a.field_maybe(o, "delegs", parse_list_map(parse_credential, delegatee_from_json)) or ()
    )
    dreps = (
        a.field_maybe(o, "initialDReps", parse_list_map(parse_credential, parse_drep_state)) or ()
    )
    extra = a.field_maybe(o, "extraConfig", ConwayExtraConfig.from_json)
    return ConwayGenesis(upgrade, constitution, committee, delegs, dreps, extra)
