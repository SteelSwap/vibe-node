"""Cardano.Ledger.Babbage.PParams -- the Babbage protocol parameters, their update and upgrade.

``PParams BabbageEra`` = ``BabbagePParams Identity BabbageEra``. Alonzo
parameters upgrade with ``upgradeBabbagePParams True``
(``UpgradePParams f BabbageEra = ()``): ``d`` and ``extraEntropy`` are
dropped and ``coinsPerUTxOWord`` becomes ``coinsPerUTxOByte``, rounded down
(``coinsPerUTxOWordToCoinsPerUTxOByte``). The same function upgrades a
proposed update (``upgradePParamsHKD`` is one function for both ``f``).

Haskell: ``Cardano.Ledger.Babbage.PParams``
(vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/PParams.hs,
``PParams.hs`` below): the record, ``EraPParams BabbageEra`` (:173-227),
``emptyBabbagePParams`` (:263-288), ``upgradeBabbagePParams`` (:317-354),
``coinsPerUTxOWordToCoinsPerUTxOByte`` (:391-392), ``ppCoinsPerUTxOByte`` (:406-411).

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from vibe.cardano.ledger.core.base_types import (
    EpochInterval,
    NonNegativeInterval,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.plutus.cost_models import CostModels
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits, Prices
from vibe.cardano.ledger.eras.alonzo.pparams import (
    ALONZO_TAIL,
    AlonzoPParams,
    AlonzoPParamsUpdate,
    CoinPerWord,
    shared_fields,
)
from vibe.cardano.ledger.eras.conway.pparams import _typed
from vibe.cardano.ledger.eras.shelley.pparams import (
    COMMON_HEAD,
    MIN_POOL_COST_FIELD,
    EraPParam,
    PParamsRecord,
    PParamsUpdateRecord,
    era_pparams,
)

__all__ = [
    "BABBAGE_PPARAMS",
    "BabbagePParams",
    "BabbagePParamsUpdate",
    "coins_per_u_tx_o_word_to_coins_per_u_tx_o_byte",
    "upgrade_babbage_pparams",
    "upgrade_babbage_pparams_update",
]

_BABBAGE_PROT_VER_LOW, _BABBAGE_PROT_VER_HIGH = 7, 8

#: ``eraPParams @BabbageEra`` (PParams.hs:204-227).
BABBAGE_PPARAMS: tuple[EraPParam, ...] = era_pparams(
    "bpp_",
    (
        *COMMON_HEAD,
        ("protocol_version", 14, _typed(ProtVer)),
        MIN_POOL_COST_FIELD,
        ("coins_per_u_tx_o_byte", 17, _typed(CoinPerByte)),
        *ALONZO_TAIL,
    ),
)


@dataclass(frozen=True, slots=True)
class BabbagePParams(PParamsRecord):
    """``PParams BabbageEra`` = ``BabbagePParams Identity BabbageEra``: the ``bpp*`` fields in snake_case."""

    bpp_tx_fee_per_byte: CoinPerByte
    bpp_tx_fee_fixed: CompactCoin
    bpp_max_b_b_size: int  # Word32
    bpp_max_tx_size: int  # Word32
    bpp_max_b_h_size: int  # Word16
    bpp_key_deposit: CompactCoin
    bpp_pool_deposit: CompactCoin
    bpp_e_max: EpochInterval
    bpp_n_opt: int  # Word16
    bpp_a0: NonNegativeInterval
    bpp_rho: UnitInterval
    bpp_tau: UnitInterval
    bpp_protocol_version: ProtVer
    bpp_min_pool_cost: CompactCoin
    bpp_coins_per_u_tx_o_byte: CoinPerByte
    bpp_cost_models: CostModels
    bpp_prices: Prices
    bpp_max_tx_ex_units: OrdExUnits
    bpp_max_block_ex_units: OrdExUnits
    bpp_max_val_size: int  # Word32
    bpp_collateral_percentage: int  # Word16
    bpp_max_collateral_inputs: int  # Word16

    ERA_PPARAMS: ClassVar[tuple[EraPParam, ...]] = BABBAGE_PPARAMS
    TYPE_NAME: ClassVar[str] = "PParams BabbageEra"
    PROT_VER_LOW: ClassVar[int] = _BABBAGE_PROT_VER_LOW

    @classmethod
    def empty(cls) -> BabbagePParams:
        """``emptyBabbagePParams @BabbageEra`` (PParams.hs:263-288)."""
        z = CompactCoin(0)
        nn0 = NonNegativeInterval.min_bound()
        return cls(
            bpp_tx_fee_per_byte=CoinPerByte(z),
            bpp_tx_fee_fixed=z,
            bpp_max_b_b_size=0,
            bpp_max_tx_size=2048,
            bpp_max_b_h_size=0,
            bpp_key_deposit=z,
            bpp_pool_deposit=z,
            bpp_e_max=EpochInterval(0),
            bpp_n_opt=100,
            bpp_a0=nn0,
            bpp_rho=UnitInterval.min_bound(),
            bpp_tau=UnitInterval.min_bound(),
            bpp_protocol_version=ProtVer(_BABBAGE_PROT_VER_LOW, 0),
            bpp_min_pool_cost=z,
            bpp_coins_per_u_tx_o_byte=CoinPerByte(z),
            bpp_cost_models=CostModels(),
            bpp_prices=Prices(nn0, nn0),
            bpp_max_tx_ex_units=OrdExUnits(ExUnits(0, 0)),
            bpp_max_block_ex_units=OrdExUnits(ExUnits(0, 0)),
            bpp_max_val_size=0,
            bpp_collateral_percentage=150,
            bpp_max_collateral_inputs=5,
        )


@dataclass(frozen=True, slots=True)
class BabbagePParamsUpdate(PParamsUpdateRecord):
    """``PParamsUpdate BabbageEra`` = ``BabbagePParams StrictMaybe BabbageEra`` (``None`` = ``SNothing``)."""

    bpp_tx_fee_per_byte: CoinPerByte | None = None
    bpp_tx_fee_fixed: CompactCoin | None = None
    bpp_max_b_b_size: int | None = None
    bpp_max_tx_size: int | None = None
    bpp_max_b_h_size: int | None = None
    bpp_key_deposit: CompactCoin | None = None
    bpp_pool_deposit: CompactCoin | None = None
    bpp_e_max: EpochInterval | None = None
    bpp_n_opt: int | None = None
    bpp_a0: NonNegativeInterval | None = None
    bpp_rho: UnitInterval | None = None
    bpp_tau: UnitInterval | None = None
    bpp_protocol_version: ProtVer | None = None
    bpp_min_pool_cost: CompactCoin | None = None
    bpp_coins_per_u_tx_o_byte: CoinPerByte | None = None
    bpp_cost_models: CostModels | None = None
    bpp_prices: Prices | None = None
    bpp_max_tx_ex_units: OrdExUnits | None = None
    bpp_max_block_ex_units: OrdExUnits | None = None
    bpp_max_val_size: int | None = None
    bpp_collateral_percentage: int | None = None
    bpp_max_collateral_inputs: int | None = None

    ERA_PPARAMS: ClassVar[tuple[EraPParam, ...]] = BABBAGE_PPARAMS
    TYPE_NAME: ClassVar[str] = "PParamsUpdate BabbageEra"
    PROT_VER_LOW: ClassVar[int] = _BABBAGE_PROT_VER_LOW
    PROT_VER_HIGH: ClassVar[int] = _BABBAGE_PROT_VER_HIGH


def coins_per_u_tx_o_word_to_coins_per_u_tx_o_byte(c: CoinPerWord) -> CoinPerByte:
    """``coinsPerUTxOWordToCoinsPerUTxOByte`` (PParams.hs:391-392): ``c `div` 8``.

    ``CompactCoin . fromIntegral``: the ``Integer`` quotient narrowed to
    ``Word64`` wraps modulo 2^64 (a negative ``Coin`` gives a large value).
    """
    return CoinPerByte(CompactCoin((c.un_coin_per_word.un_coin // 8) % 2**64))


#: The fields ``upgradeBabbagePParams`` copies from ``AlonzoPParams``.
_FROM_ALONZO = (
    "tx_fee_per_byte",
    "tx_fee_fixed",
    "max_b_b_size",
    "max_tx_size",
    "max_b_h_size",
    "key_deposit",
    "pool_deposit",
    "e_max",
    "n_opt",
    "a0",
    "rho",
    "tau",
    "protocol_version",
    "min_pool_cost",
    "cost_models",
    "prices",
    "max_tx_ex_units",
    "max_block_ex_units",
    "max_val_size",
    "collateral_percentage",
    "max_collateral_inputs",
)


def upgrade_babbage_pparams(pp: AlonzoPParams) -> BabbagePParams:
    """``upgradeBabbagePParams True`` at ``f = Identity`` (PParams.hs:317-354)."""
    return BabbagePParams(
        **shared_fields(pp, "app_", "bpp_", _FROM_ALONZO),
        bpp_coins_per_u_tx_o_byte=coins_per_u_tx_o_word_to_coins_per_u_tx_o_byte(
            pp.app_coins_per_u_tx_o_word
        ),
    )


def upgrade_babbage_pparams_update(ppu: AlonzoPParamsUpdate) -> BabbagePParamsUpdate:
    """``upgradeBabbagePParams True`` at ``f = StrictMaybe`` (``upgradePParamsUpdate ()``)."""
    word = ppu.app_coins_per_u_tx_o_word
    return BabbagePParamsUpdate(
        **shared_fields(ppu, "app_", "bpp_", _FROM_ALONZO),
        bpp_coins_per_u_tx_o_byte=(
            None if word is None else coins_per_u_tx_o_word_to_coins_per_u_tx_o_byte(word)
        ),
    )
