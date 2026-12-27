"""GenesisSpec ``prop "Upgrades"`` (m7.4.18): ``upgradePParams`` from Babbage to Conway.

Source (cardano-ledger 8af7a3a9): eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/
GenesisSpec.hs:28 (``prop "Upgrades" propConwayPParamsUpgrade``) and :43-60 (the
property): for any ``UpgradeConwayPParams Identity`` and any ``PParams BabbageEra``, the
upgraded parameters carry the pool and DRep thresholds, the committee sizes, the
governance-action lifetime and deposit, the DRep deposit and activity and the
reference-script fee from the upgrade, and ``costModelsValid`` holds the upgrade's
PlutusV3 cost model. The function is ``upgradeConwayPParams`` (eras/conway/impl/src/
Cardano/Ledger/Conway/PParams.hs:1098-1140), ported as
``eras.conway.translation.upgrade_conway_pparams``; the Babbage fields it keeps (the
``THKD bpp*`` lines, :1106-1131) are checked too.

The generators follow the ``Arbitrary`` instances' ranges: the numeric fields their
Word16/Word32/Word64 bounds, the intervals ``boundRational`` values, the cost models
any subset of the Plutus languages with Int64 parameters (``genValidCostModel``'s
parameter count is not what the property reads: equality is on ``cmValues``).
"""

from __future__ import annotations

import dataclasses
from fractions import Fraction
from typing import Any

from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.ledger.core.base_types import (
    EpochInterval,
    NonNegativeInterval,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin
from vibe.cardano.ledger.core.plutus.cost_models import mk_cost_model_lazy, mk_cost_models
from vibe.cardano.ledger.core.plutus.ex_units import ExUnits, OrdExUnits, Prices
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
from vibe.cardano.ledger.eras.conway.genesis import UpgradeConwayPParams
from vibe.cardano.ledger.eras.conway.pparams import DRepVotingThresholds, PoolVotingThresholds
from vibe.cardano.ledger.eras.conway.translation import upgrade_conway_pparams

W16, W32, W64 = 2**16 - 1, 2**32 - 1, 2**64 - 1
LANGS = (Language.PlutusV1, Language.PlutusV2, Language.PlutusV3)


def _bounded(cls: Any, hi: int | None) -> st.SearchStrategy[Any]:
    num = st.integers(0, W64 if hi is None else 1_000)
    den = st.integers(1, 1_000)

    def build(n: int, d: int) -> Any:
        v = cls.bound_rational(Fraction(n, d) if hi is None else Fraction(min(n, d), d))
        assert v is not None
        return v

    return st.builds(build, num, den)


UNIT = _bounded(UnitInterval, 1)
NON_NEG = _bounded(NonNegativeInterval, None)
COMPACT = st.integers(0, W64).map(CompactCoin)
EPOCHS = st.integers(0, W32).map(EpochInterval)


def _cost_model(lang: Language) -> st.SearchStrategy[Any]:
    return st.lists(st.integers(-(2**63), 2**63 - 1), min_size=0, max_size=12).map(
        lambda ps: mk_cost_model_lazy(lang, ps)
    )


@st.composite
def cost_models(draw: st.DrawFn) -> Any:
    langs = draw(st.lists(st.sampled_from(LANGS), unique=True))
    return mk_cost_models({lang: draw(_cost_model(lang)) for lang in langs})


@st.composite
def babbage_pparams(draw: st.DrawFn) -> BabbagePParams:
    """``Arbitrary (PParams BabbageEra)``: every ``bpp*`` field."""
    return BabbagePParams(
        bpp_tx_fee_per_byte=CoinPerByte(draw(COMPACT)),
        bpp_tx_fee_fixed=draw(COMPACT),
        bpp_max_b_b_size=draw(st.integers(0, W32)),
        bpp_max_tx_size=draw(st.integers(0, W32)),
        bpp_max_b_h_size=draw(st.integers(0, W16)),
        bpp_key_deposit=draw(COMPACT),
        bpp_pool_deposit=draw(COMPACT),
        bpp_e_max=draw(EPOCHS),
        bpp_n_opt=draw(st.integers(0, W16)),
        bpp_a0=draw(NON_NEG),
        bpp_rho=draw(UNIT),
        bpp_tau=draw(UNIT),
        bpp_protocol_version=ProtVer(draw(st.integers(7, 8)), draw(st.integers(0, 10))),
        bpp_min_pool_cost=draw(COMPACT),
        bpp_coins_per_u_tx_o_byte=CoinPerByte(draw(COMPACT)),
        bpp_cost_models=draw(cost_models()),
        bpp_prices=Prices(draw(NON_NEG), draw(NON_NEG)),
        bpp_max_tx_ex_units=OrdExUnits(
            ExUnits(draw(st.integers(0, W64)), draw(st.integers(0, W64)))
        ),
        bpp_max_block_ex_units=OrdExUnits(
            ExUnits(draw(st.integers(0, W64)), draw(st.integers(0, W64)))
        ),
        bpp_max_val_size=draw(st.integers(0, W32)),
        bpp_collateral_percentage=draw(st.integers(0, W16)),
        bpp_max_collateral_inputs=draw(st.integers(0, W16)),
    )


@st.composite
def upgrade_conway(draw: st.DrawFn) -> UpgradeConwayPParams:
    """``Arbitrary (UpgradeConwayPParams Identity)``."""
    return UpgradeConwayPParams(
        pool_voting_thresholds=PoolVotingThresholds(*(draw(UNIT) for _ in range(5))),
        drep_voting_thresholds=DRepVotingThresholds(*(draw(UNIT) for _ in range(10))),
        committee_min_size=draw(st.integers(0, W16)),
        committee_max_term_length=draw(EPOCHS),
        gov_action_lifetime=draw(EPOCHS),
        gov_action_deposit=Coin(draw(st.integers(0, W64))),
        drep_deposit=Coin(draw(st.integers(0, W64))),
        drep_activity=draw(EPOCHS),
        min_fee_ref_script_cost_per_byte=draw(NON_NEG),
        plutus_v3_cost_model=draw(_cost_model(Language.PlutusV3)),
    )


#: The Babbage fields ``upgradeConwayPParams`` keeps (``THKD bpp*``, PParams.hs:1106-1131).
KEPT = [
    f.name.removeprefix("bpp_")
    for f in dataclasses.fields(BabbagePParams)
    if f.name.startswith("bpp_") and f.name != "bpp_cost_models"
]


@settings(max_examples=300, deadline=None)
@given(upgrade_conway(), babbage_pparams())
def test_conway_pparams_upgrade(ppu: UpgradeConwayPParams, pp: BabbagePParams) -> None:
    """``propConwayPParamsUpgrade`` (GenesisSpec.hs:43-60)."""
    pp2 = upgrade_conway_pparams(ppu, pp)
    assert pp2.cpp_pool_voting_thresholds == ppu.pool_voting_thresholds
    assert pp2.cpp_d_rep_voting_thresholds == ppu.drep_voting_thresholds
    assert pp2.cpp_committee_min_size == ppu.committee_min_size
    assert pp2.cpp_committee_max_term_length == ppu.committee_max_term_length
    assert pp2.cpp_gov_action_lifetime == ppu.gov_action_lifetime
    assert pp2.cpp_gov_action_deposit == CompactCoin(ppu.gov_action_deposit.un_coin)
    assert pp2.cpp_d_rep_deposit == CompactCoin(ppu.drep_deposit.un_coin)
    assert pp2.cpp_d_rep_activity == ppu.drep_activity
    assert pp2.cpp_min_fee_ref_script_cost_per_byte == ppu.min_fee_ref_script_cost_per_byte
    valid = pp2.cpp_cost_models.valid  # costModelsValid
    assert valid.get(Language.PlutusV3) == ppu.plutus_v3_cost_model
    # the other languages are Babbage's (``updateCostModels``: the update wins per key)
    old = pp.bpp_cost_models.valid
    for lang in (Language.PlutusV1, Language.PlutusV2):
        assert valid.get(lang) == old.get(lang)
    for name in KEPT:
        assert getattr(pp2, "cpp_" + name) == getattr(pp, "bpp_" + name), name
