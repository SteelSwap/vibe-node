"""The Alonzo genesis: the typed ``AlonzoGenesis`` record and its JSON decoder.

Haskell: ``Cardano.Ledger.Alonzo.Genesis``
(vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Genesis.hs,
cited as ``Genesis.hs``): ``AlonzoGenesis`` (the ``AlonzoGenesisWrapper``
over ``UpgradeAlonzoPParams Identity`` and the ``AlonzoGenesis`` pattern,
:82-170), ``AlonzoExtraConfig`` (:92-115) and the ``FromJSON`` instance
(:222-243). The cost models are read by
:func:`vibe.cardano.ledger.core.plutus.cost_models.parse_cost_models`
(``parseCostModels``): strictly for PlutusV1 only in ``costModels``
(``parseCostModels False [PlutusV1]``: other languages there are ignored, and
the PlutusV1 model must have exactly 166 parameters), leniently for every
language in ``extraConfig.costModels``.

Created by plan module m7.3.7 (rework plan §2.3 #10); m7.4.18 owns it
afterwards.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.ledger.core import _aeson as a
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.genesis_json import parse_word
from vibe.cardano.ledger.core.plutus.cost_models import CostModel, CostModels, parse_cost_models
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, Prices
from vibe.cardano.ledger.core.plutus.language import Language

__haskell_api__ = "Cardano.Ledger.Alonzo.Genesis"

__all__ = ["AlonzoExtraConfig", "AlonzoGenesis", "alonzo_genesis_from_json"]

_WORD32 = parse_word(32)
_WORD16 = parse_word(16)


@dataclass(frozen=True, slots=True)
class AlonzoExtraConfig:
    """``newtype AlonzoExtraConfig {aecCostModels :: Maybe CostModels}`` (Genesis.hs:92-115).

    JSON: ``costModels`` is ``.:?`` and, when present, ``parseCostModels True []``.
    """

    aec_cost_models: CostModels | None

    @classmethod
    def from_json(cls, v: object) -> AlonzoExtraConfig:
        o = a.with_object("Extra Config", v)
        return cls(a.field_maybe(o, "costModels", lambda x: parse_cost_models(True, (), x)))


@dataclass(frozen=True, slots=True)
class AlonzoGenesis:
    """The Alonzo genesis file, typed: the ``AlonzoGenesis`` pattern's fields in snake_case.

    ``ag_coins_per_utxo_word`` is the ``CoinPerWord`` (a ``Coin``).
    """

    ag_coins_per_utxo_word: Coin
    ag_plutus_v1_cost_model: CostModel
    ag_prices: Prices
    ag_max_tx_ex_units: ExUnits
    ag_max_block_ex_units: ExUnits
    ag_max_val_size: int
    ag_collateral_percentage: int
    ag_max_collateral_inputs: int
    ag_extra_config: AlonzoExtraConfig | None

    @classmethod
    def from_json(cls, v: object) -> AlonzoGenesis:
        return alonzo_genesis_from_json(v)


def alonzo_genesis_from_json(v: object) -> AlonzoGenesis:
    """``parseJSON :: AlonzoGenesis`` (Genesis.hs:222-243), in Haskell's ``do`` order.

    The PlutusV1 check comes last, after every other field has parsed.
    """
    o = a.with_object("Alonzo Genesis", v)
    f = a.field
    coins = f(o, "lovelacePerUTxOWord", Coin.from_json)
    # ``parseCostModels False [PlutusV1] =<< o .: "costModels"``: parsed outside the key.
    cms = parse_cost_models(False, (Language.PlutusV1,), f(o, "costModels", lambda x: x))
    prices = f(o, "executionPrices", Prices.from_json)
    max_tx = f(o, "maxTxExUnits", ExUnits.from_json)
    max_block = f(o, "maxBlockExUnits", ExUnits.from_json)
    max_val = f(o, "maxValueSize", _WORD32)
    collateral = f(o, "collateralPercentage", _WORD16)
    max_collateral = f(o, "maxCollateralInputs", _WORD16)
    extra = a.field_maybe(o, "extraConfig", AlonzoExtraConfig.from_json)
    valid = dict(cms.valid)
    if not valid:
        raise a.JsonParseError('Expected "PlutusV1" cost model to be supplied')
    return AlonzoGenesis(
        ag_coins_per_utxo_word=coins,
        ag_plutus_v1_cost_model=valid[Language.PlutusV1],
        ag_prices=prices,
        ag_max_tx_ex_units=max_tx,
        ag_max_block_ex_units=max_block,
        ag_max_val_size=max_val,
        ag_collateral_percentage=collateral,
        ag_max_collateral_inputs=max_collateral,
        ag_extra_config=extra,
    )
