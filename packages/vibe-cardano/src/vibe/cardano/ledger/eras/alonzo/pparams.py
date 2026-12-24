"""Cardano.Ledger.Alonzo.PParams -- the Alonzo protocol parameters, their update and upgrade.

``PParams AlonzoEra`` = ``AlonzoPParams Identity AlonzoEra``; the update is
``AlonzoPParams StrictMaybe AlonzoEra``. Mary parameters upgrade with the
Alonzo genesis values (``upgradeAlonzoPParams``): the Shelley
``minUTxOValue`` is dropped and the Plutus fields are added, the cost models
being ``{PlutusV1}``. A proposed Mary update upgrades with ``def`` arguments
(no new field set; Alonzo/Translation.hs ``TranslateEra AlonzoEra ProposedPPUpdates``).

Haskell: ``Cardano.Ledger.Alonzo.PParams``
(vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/PParams.hs,
``PParams.hs`` below): the record (:240-300), ``eraPParams`` (:343-368),
``CoinPerWord`` (:400-402), ``emptyAlonzoPParams`` (:469-497),
``upgradeAlonzoPParams`` (:588-621), the Alonzo ``PParam`` entries (:654-707).

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, Self

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    EpochInterval,
    Nonce,
    NonNegativeInterval,
    ProtVer,
    UnitInterval,
    _Encoder,
)
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.plutus.cost_models import CostModels, mk_cost_models
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits, Prices
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.conway.pparams import _COST_MODELS, _Codec, _typed, _word
from vibe.cardano.ledger.eras.shelley.pparams import (
    COMMON_HEAD,
    D_FIELD,
    EXTRA_ENTROPY_FIELD,
    MIN_POOL_COST_FIELD,
    EraPParam,
    PParamsRecord,
    PParamsUpdateRecord,
    ShelleyPParams,
    ShelleyPParamsUpdate,
    era_pparams,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.eras.alonzo.genesis import AlonzoGenesis


__all__ = [
    "ALONZO_PPARAMS",
    "ALONZO_TAIL",
    "AlonzoPParams",
    "AlonzoPParamsUpdate",
    "CoinPerWord",
    "shared_fields",
    "upgrade_alonzo_pparams",
    "upgrade_alonzo_pparams_update",
]

_ALONZO_PROT_VER_LOW, _ALONZO_PROT_VER_HIGH = 5, 6


@dataclass(frozen=True, order=True, slots=True)
class CoinPerWord:
    """``newtype CoinPerWord = CoinPerWord {unCoinPerWord :: Coin}`` (PParams.hs:400-402).

    CBOR: the ``Coin`` (newtype-derived).
    """

    un_coin_per_word: Coin

    def enc_cbor(self, e: _Encoder) -> None:
        self.un_coin_per_word.enc_cbor(e)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        return cls(Coin.decode(d))

    def to_json(self) -> int:
        return self.un_coin_per_word.un_coin

    @classmethod
    def from_json(cls, v: object) -> Self:
        return cls(Coin.from_json(v))


#: The Plutus-era fields after the UTxO cost, tags 18-24 (PParams.hs:662-707); Babbage keeps them.
ALONZO_TAIL: tuple[tuple[str, int, _Codec], ...] = (
    ("cost_models", 18, _COST_MODELS),
    ("prices", 19, _typed(Prices)),
    ("max_tx_ex_units", 20, _typed(OrdExUnits)),
    ("max_block_ex_units", 21, _typed(OrdExUnits)),
    ("max_val_size", 22, _word(32)),
    ("collateral_percentage", 23, _word(16)),
    ("max_collateral_inputs", 24, _word(16)),
)


#: ``eraPParams @AlonzoEra`` (PParams.hs:343-368).
ALONZO_PPARAMS: tuple[EraPParam, ...] = era_pparams(
    "app_",
    (
        *COMMON_HEAD,
        D_FIELD,
        EXTRA_ENTROPY_FIELD,
        ("protocol_version", 14, _typed(ProtVer)),
        MIN_POOL_COST_FIELD,
        ("coins_per_u_tx_o_word", 17, _typed(CoinPerWord)),
        *ALONZO_TAIL,
    ),
)


@dataclass(frozen=True, slots=True)
class AlonzoPParams(PParamsRecord):
    """``PParams AlonzoEra`` = ``AlonzoPParams Identity AlonzoEra``: the ``app*`` fields in snake_case."""

    app_tx_fee_per_byte: CoinPerByte
    app_tx_fee_fixed: CompactCoin
    app_max_b_b_size: int  # Word32
    app_max_tx_size: int  # Word32
    app_max_b_h_size: int  # Word16
    app_key_deposit: CompactCoin
    app_pool_deposit: CompactCoin
    app_e_max: EpochInterval
    app_n_opt: int  # Word16
    app_a0: NonNegativeInterval
    app_rho: UnitInterval
    app_tau: UnitInterval
    app_d: UnitInterval
    app_extra_entropy: Nonce
    app_protocol_version: ProtVer
    app_min_pool_cost: CompactCoin
    app_coins_per_u_tx_o_word: CoinPerWord
    app_cost_models: CostModels
    app_prices: Prices
    app_max_tx_ex_units: OrdExUnits
    app_max_block_ex_units: OrdExUnits
    app_max_val_size: int  # Word32
    app_collateral_percentage: int  # Word16
    app_max_collateral_inputs: int  # Word16

    ERA_PPARAMS: ClassVar[tuple[EraPParam, ...]] = ALONZO_PPARAMS
    TYPE_NAME: ClassVar[str] = "PParams AlonzoEra"
    PROT_VER_LOW: ClassVar[int] = _ALONZO_PROT_VER_LOW

    @classmethod
    def empty(cls) -> AlonzoPParams:
        """``emptyAlonzoPParams @AlonzoEra`` (PParams.hs:469-497)."""
        z = CompactCoin(0)
        nn0 = NonNegativeInterval.min_bound()
        return cls(
            app_tx_fee_per_byte=CoinPerByte(z),
            app_tx_fee_fixed=z,
            app_max_b_b_size=0,
            app_max_tx_size=2048,
            app_max_b_h_size=0,
            app_key_deposit=z,
            app_pool_deposit=z,
            app_e_max=EpochInterval(0),
            app_n_opt=100,
            app_a0=nn0,
            app_rho=UnitInterval.min_bound(),
            app_tau=UnitInterval.min_bound(),
            app_d=UnitInterval.min_bound(),
            app_extra_entropy=NEUTRAL_NONCE,
            app_protocol_version=ProtVer(_ALONZO_PROT_VER_LOW, 0),
            app_min_pool_cost=z,
            app_coins_per_u_tx_o_word=CoinPerWord(Coin(0)),
            app_cost_models=CostModels(),
            app_prices=Prices(nn0, nn0),
            app_max_tx_ex_units=OrdExUnits(ExUnits(0, 0)),
            app_max_block_ex_units=OrdExUnits(ExUnits(0, 0)),
            app_max_val_size=0,
            app_collateral_percentage=150,
            app_max_collateral_inputs=5,
        )


@dataclass(frozen=True, slots=True)
class AlonzoPParamsUpdate(PParamsUpdateRecord):
    """``PParamsUpdate AlonzoEra`` = ``AlonzoPParams StrictMaybe AlonzoEra`` (``None`` = ``SNothing``)."""

    app_tx_fee_per_byte: CoinPerByte | None = None
    app_tx_fee_fixed: CompactCoin | None = None
    app_max_b_b_size: int | None = None
    app_max_tx_size: int | None = None
    app_max_b_h_size: int | None = None
    app_key_deposit: CompactCoin | None = None
    app_pool_deposit: CompactCoin | None = None
    app_e_max: EpochInterval | None = None
    app_n_opt: int | None = None
    app_a0: NonNegativeInterval | None = None
    app_rho: UnitInterval | None = None
    app_tau: UnitInterval | None = None
    app_d: UnitInterval | None = None
    app_extra_entropy: Nonce | None = None
    app_protocol_version: ProtVer | None = None
    app_min_pool_cost: CompactCoin | None = None
    app_coins_per_u_tx_o_word: CoinPerWord | None = None
    app_cost_models: CostModels | None = None
    app_prices: Prices | None = None
    app_max_tx_ex_units: OrdExUnits | None = None
    app_max_block_ex_units: OrdExUnits | None = None
    app_max_val_size: int | None = None
    app_collateral_percentage: int | None = None
    app_max_collateral_inputs: int | None = None

    ERA_PPARAMS: ClassVar[tuple[EraPParam, ...]] = ALONZO_PPARAMS
    TYPE_NAME: ClassVar[str] = "PParamsUpdate AlonzoEra"
    PROT_VER_LOW: ClassVar[int] = _ALONZO_PROT_VER_LOW
    PROT_VER_HIGH: ClassVar[int] = _ALONZO_PROT_VER_HIGH


def shared_fields(
    src: object, src_prefix: str, dst_prefix: str, names: tuple[str, ...]
) -> dict[str, object]:
    """The fields ``names`` of ``src`` renamed from ``src_prefix`` to ``dst_prefix`` (a record upgrade's copies)."""
    return {dst_prefix + n: getattr(src, src_prefix + n) for n in names}


#: The fields ``upgradeAlonzoPParams`` copies from ``ShelleyPParams`` (all but ``minUTxOValue``).
_FROM_SHELLEY = (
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
    "d",
    "extra_entropy",
    "protocol_version",
    "min_pool_cost",
)


def upgrade_alonzo_pparams(ag: AlonzoGenesis, pp: ShelleyPParams) -> AlonzoPParams:
    """``upgradeAlonzoPParams`` at ``f = Identity`` (PParams.hs:588-621), the Alonzo genesis as arguments.

    ``translateEra (AlonzoGenesisWrapper upgradeArgs _) = pure . upgradePParams
    upgradeArgs`` (Alonzo/Translation.hs): the cost models are
    ``mkCostModels (Map.singleton PlutusV1 v1)``, the execution-unit limits
    are wrapped in ``OrdExUnits``.
    """
    return AlonzoPParams(
        **shared_fields(pp, "spp_", "app_", _FROM_SHELLEY),
        app_coins_per_u_tx_o_word=CoinPerWord(ag.ag_coins_per_utxo_word),
        app_cost_models=mk_cost_models({Language.PlutusV1: ag.ag_plutus_v1_cost_model}),
        app_prices=ag.ag_prices,
        app_max_tx_ex_units=OrdExUnits(ag.ag_max_tx_ex_units),
        app_max_block_ex_units=OrdExUnits(ag.ag_max_block_ex_units),
        app_max_val_size=ag.ag_max_val_size,
        app_collateral_percentage=ag.ag_collateral_percentage,
        app_max_collateral_inputs=ag.ag_max_collateral_inputs,
    )


def upgrade_alonzo_pparams_update(ppu: ShelleyPParamsUpdate) -> AlonzoPParamsUpdate:
    """``upgradePParamsUpdate def``: ``upgradeAlonzoPParams`` at ``f = StrictMaybe`` with every argument ``SNothing``.

    The Shelley fields are kept, ``minUTxOValue`` is dropped, the Alonzo fields
    are unset (``def :: UpgradeAlonzoPParams StrictMaybe``, PParams.hs:441-452).
    """
    return AlonzoPParamsUpdate(**shared_fields(ppu, "spp_", "app_", _FROM_SHELLEY))
