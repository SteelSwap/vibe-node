"""Ouroboros.Consensus.Mempool.Capacity -- the mempool capacity from the ledger and the override.

Haskell: ``Ouroboros.Consensus.Mempool.Capacity``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Mempool/Capacity.hs,
``Capacity.hs`` below; ouroboros-consensus 5.5.0.0 at the 11.2.4 pin). The
types it defines (``MempoolCapacityBytesOverride``, ``mkCapacityBytesOverride``,
``MempoolSize``) are in the mempool contract, :mod:`vibe.cardano.mempool.api`;
this module is ``computeMempoolCapacity``.

The capacity is a whole number of *units*, one unit being what one forging
opportunity takes from the mempool: ``blockCapacityTxMeasure`` of the ticked
ledger state. Without an override it is two units. An override in bytes is
rounded up to whole units (rounding down if the ``Word32`` sum overflows), and
never less than one. Every component of the measure is multiplied (byte size,
ExUnits, reference-script bytes for Conway), not just the byte size.

**Leios.** Haskell's unit is ``blockCapacityTxMeasure cfg st `plus`
mempoolEbReservation (ebCapacityTxMeasure cfg st)`` (Capacity.hs:74-76). The
endorser-block members of ``TxLimits`` are NEW (plan §7.2) and absent from the
contract. In every era before Dijkstra ``ebCapacityTxMeasure`` is ``zero`` and
``mempoolEbReservation`` is ``id`` (ouroboros-consensus-cardano
src/shelley/Ouroboros/Consensus/Shelley/Ledger/Mempool.hs:887-903 for
Conway), so the sum is the block capacity alone: that is the unit here.
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.consensus.ledger.supports_mempool import TxLimits
from vibe.cardano.mempool.api import (
    MempoolCapacityBytesOverride,
    NoMempoolCapacityBytesOverride,
)

__all__ = [
    "compute_mempool_capacity",
    "mempool_capacity_from_unit",
    "mempool_capacity_unit_count",
]

_WORD32 = 1 << 32


def mempool_capacity_unit_count(
    one_unit_bytes: int,
    override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
) -> int:
    """``unitCount``: how many block capacities the mempool holds (Capacity.hs:79-87).

    ``NoMempoolCapacityBytesOverride`` gives 2. ``MempoolCapacityBytesOverride x``
    gives ``max 1`` of ``x`` rounded up to whole units, computed at ``Word32``:
    when ``x + oneUnitBytes`` overflows it rounds down instead.

    Raises:
        ZeroDivisionError: an override with a zero-byte unit; Haskell's
            ``div`` throws ``DivideByZero`` there.
    """
    if isinstance(override, NoMempoolCapacityBytesOverride):
        return 2
    x = override.bytes.un_byte_size32
    u = one_unit_bytes
    if (x + u) % _WORD32 < x:  # x + oneUnitBytes < x: the Word32 sum overflowed
        n = x // u
    else:
        n = ((x + u - 1) % _WORD32) // u
    return max(1, n)


def _stimes(n: int, x: Any) -> Any:
    """``stimes n`` for the ``(zero, plus)`` semigroup (``SemigroupViaMeasure``, Capacity.hs:89-94).

    ``n`` is at least 1. Repeated squaring, as ``stimes`` does: ``plus`` is
    associative, so the result is the ``n``-fold sum, and modular components
    (``IgnoringOverflow ByteSize32``) wrap exactly as Haskell's do.
    """
    if n < 1:
        raise ValueError("stimes: positive multiplier expected")
    result = None
    base = x
    while n:
        if n & 1:
            result = base if result is None else result.plus(base)
        n >>= 1
        if n:
            base = base.plus(base)
    return result


def mempool_capacity_from_unit(
    one_unit: Any,
    override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
) -> Any:
    """``stimes unitCount oneUnit``: the capacity for a given one-unit ``TxMeasure`` (Capacity.hs:71-90).

    ``one_unit`` is any measure with ``plus`` and ``tx_measure_byte_size``
    (``HasByteSize``); the unit count reads its byte size (Capacity.hs:77).
    """
    one_unit_bytes = one_unit.tx_measure_byte_size().un_byte_size32
    return _stimes(mempool_capacity_unit_count(one_unit_bytes, override), one_unit)


def compute_mempool_capacity(
    limits: TxLimits[Any, Any, Any, Any, Any, Any],
    cfg: Any,
    st: Any,
    override: NoMempoolCapacityBytesOverride | MempoolCapacityBytesOverride,
) -> Any:
    """``computeMempoolCapacity cfg st override``: the mempool capacity as a ``TxMeasure blk``.

    ``limits`` is the block type's ``TxLimits`` instance (Python has no
    type classes); ``st`` is the ticked ledger state. The unit is
    ``blockCapacityTxMeasure cfg st`` (the Leios reservation is zero for
    Conway, module docstring).

    Haskell: Capacity.hs:56-90.
    """
    return mempool_capacity_from_unit(limits.block_capacity_tx_measure(cfg, st), override)
