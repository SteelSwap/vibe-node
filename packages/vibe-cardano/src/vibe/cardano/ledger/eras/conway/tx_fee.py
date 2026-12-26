"""Conway's minimum fee: ``getConwayMinFeeTx`` and ``tierRefScriptFee``.

The fee part of ``Cardano.Ledger.Conway.Tx``
(``vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Tx.hs``, ``Tx.hs``
below) at the cardano-node 11.2.4 pins. It sits apart from
:mod:`vibe.cardano.ledger.eras.conway.tx` (the ``ConwayTx`` contract that m7.1.11
fills) only to keep the two modules' files apart; it folds into ``tx.py`` once
m7.1.11 merges.

Conway's ``getMinFeeTx`` (Tx.hs:94) is ``alonzoMinFeeTx`` plus a reference-script fee
that grows by a factor of ``ppRefScriptCostMultiplierG`` (6/5) every
``ppRefScriptCostStrideG`` (25 600) bytes. The ``UTxO``-aware wrapper
``getConwayMinFeeTxUtxo`` is in :mod:`vibe.cardano.ledger.eras.conway.utxo`.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.eras.alonzo.tx import alonzo_min_fee_tx
from vibe.cardano.ledger.eras.conway.pparams import (
    REF_SCRIPT_COST_MULTIPLIER,
    REF_SCRIPT_COST_STRIDE,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__all__ = ["get_conway_min_fee_tx", "tier_ref_script_fee"]


def tier_ref_script_fee(
    multiplier: Fraction, size_increment: int, base_fee: Fraction, size: int
) -> Coin:
    """The reference-script fee: a price per byte that grows by tiers.

    Each full tier of ``size_increment`` bytes costs ``size_increment × price``; the
    price is then multiplied by ``multiplier``. The remainder, fewer than
    ``size_increment`` bytes, costs ``remainder × price``. The sum is exact
    (``Rational``) and rounded down once, at the end.

    Haskell: ``tierRefScriptFee`` (Tx.hs:126-145), the strict accumulator loop
    ``go acc curTierPrice n``, written as a loop here too.

    Raises:
        ValueError: ``multiplier <= 0`` or ``size_increment <= 0`` (Haskell's
            ``error "Size increment and multiplier must be positive"``).
    """
    if multiplier <= 0 or size_increment <= 0:
        raise ValueError("Size increment and multiplier must be positive")
    acc = Fraction(0)
    cur_tier_price = Fraction(base_fee)
    n = size
    step = Fraction(size_increment)
    while n >= size_increment:
        acc += step * cur_tier_price
        cur_tier_price *= multiplier
        n -= size_increment
    # ``Coin $ floor (acc + toRational n * curTierPrice)``; ``floor`` of a Rational.
    return Coin(math.floor(acc + n * cur_tier_price))


def get_conway_min_fee_tx(
    pp: ConwayPParams, size: int, total_ex_units: ExUnits, ref_scripts_size: int
) -> Coin:
    """Conway's minimum fee: ``alonzoMinFeeTx pp tx <+> refScriptsFee``.

    ``refScriptsFee = tierRefScriptFee (unboundRational ppRefScriptCostMultiplierG)
    (unNonZero ppRefScriptCostStrideG) (unboundRational ppMinFeeRefScriptCostPerByteL)
    refScriptsSize``. Both getters are constants in Conway (PParams.hs:984-985).

    Haskell: ``getConwayMinFeeTx pp tx refScriptsSize`` (Tx.hs:105-122). Haskell
    takes the transaction; until m7.1.11 and m7.1.10 land, the caller passes its
    ``sizeTxF`` and ``getTotalExUnits``.

    Args:
        pp: Conway protocol parameters.
        size: ``tx ^. sizeTxF``
            (:func:`vibe.cardano.ledger.eras.alonzo.tx.size_alonzo_tx`).
        total_ex_units: ``getTotalExUnits tx``.
        ref_scripts_size: ``txNonDistinctRefScriptsSize utxo tx``
            (:func:`vibe.cardano.ledger.eras.conway.utxo.tx_non_distinct_ref_scripts_size`).
    """
    num, den = REF_SCRIPT_COST_MULTIPLIER
    ref_scripts_fee = tier_ref_script_fee(
        Fraction(num, den),
        REF_SCRIPT_COST_STRIDE,
        pp.cpp_min_fee_ref_script_cost_per_byte.unbound_rational(),
        ref_scripts_size,
    )
    return alonzo_min_fee_tx(pp, size, total_ex_units) + ref_scripts_fee
