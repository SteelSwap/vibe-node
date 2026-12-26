"""Slot arithmetic of the ledger rules: ``Cardano.Ledger.Slot``.

Ports, at the cardano-node 11.2.4 pins, the two functions BBODY needs from
``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Slot.hs``
(``Slot.hs`` below):

* :func:`slot_to_epoch_boundary`: ``slotToEpochBoundary`` (Slot.hs:93-97);
* :func:`is_overlay_slot`: ``isOverlaySlot`` (Slot.hs:117-130).

The epoch info is the ``Globals``' (``epochInfoPure``): the HFC
``EpochInfo`` of the consensus layer (``vibe.cardano.consensus.hardfork.history``).
Where Haskell's ``epochInfoPure`` throws (a slot past the forecast horizon), the
:class:`~vibe.cardano.consensus.hardfork.history.epoch_info.EpochInfo` raises
``PastHorizonException``; it is not caught here.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

__all__ = ["is_overlay_slot", "slot_to_epoch_boundary"]


def slot_to_epoch_boundary(globals_: Any, slot: int) -> tuple[int, int]:
    """``(first slot of slot's epoch, slot's epoch)``.

    Haskell: ``slotToEpochBoundary`` (Slot.hs:93-97): ``epochInfoEpoch ei slot``
    then ``epochInfoFirst ei epoch``, over ``asks epochInfoPure``.
    """
    ei = globals_.epoch_info
    epoch = ei.epoch_info_epoch(slot)
    return ei.epoch_info_first(epoch), epoch


def is_overlay_slot(first_slot: int, d: Fraction, slot: int) -> bool:
    """Whether ``slot`` is an overlay slot of the epoch starting at ``first_slot``.

    ``step s < step (s + 1)`` with ``s = slot - first_slot`` and ``step x =
    ceiling (x * d)``. With ``d = 0`` (every era from Babbage, ``ppDG = minBound``)
    no slot is an overlay slot.

    Haskell: ``isOverlaySlot`` (Slot.hs:117-130). ``slot -* firstSlotNo`` is a
    ``Duration`` (``Word64``) subtraction; the callers pass a slot inside the epoch,
    so it is non-negative.
    """
    s = Fraction(slot - first_slot)

    def step(x: Fraction) -> int:
        return math.ceil(x * d)

    return step(s) < step(s + 1)
