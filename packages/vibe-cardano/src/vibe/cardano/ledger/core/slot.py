"""Slot arithmetic of the ledger rules: ``Cardano.Ledger.Slot``.

Ports, at the cardano-node 11.2.4 pins, the functions TICK and BBODY need from
``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Slot.hs``
(``Slot.hs`` below):

* :func:`slot_minus_duration`: ``(*-)`` (Slot.hs:63-64);
* :func:`slot_to_epoch_boundary`: ``slotToEpochBoundary`` (Slot.hs:93-97);
* :func:`get_the_slot_of_no_return`: ``getTheSlotOfNoReturn`` (Slot.hs:102-114);
* :func:`is_overlay_slot`: ``isOverlaySlot`` (Slot.hs:117-130).

Epochs are found only through the ``EpochInfo`` in ``Globals`` (``epochInfoPure``),
never by dividing a slot by an epoch length: the epoch size can change at an era
boundary. The epoch info is the HFC ``EpochInfo`` of the consensus layer
(``vibe.cardano.consensus.hardfork.history``). Where Haskell's ``epochInfoPure``
throws (a slot past the forecast horizon), the
:class:`~vibe.cardano.consensus.hardfork.history.epoch_info.EpochInfo` raises
``PastHorizonException``; it is not caught here.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals

__all__ = [
    "get_the_slot_of_no_return",
    "is_overlay_slot",
    "slot_minus_duration",
    "slot_to_epoch_boundary",
]


def slot_minus_duration(slot: int, duration: int) -> int:
    """``SlotNo s *- Duration d = SlotNo (if s > d then s - d else 0)``: saturating at 0.

    Haskell: Cardano.Ledger.Slot.(*-) (Slot.hs:63-64).
    """
    return slot - duration if slot > duration else 0


def slot_to_epoch_boundary(globals_: Any, slot: int) -> tuple[int, int]:
    """``(first slot of slot's epoch, slot's epoch)``.

    Haskell: ``slotToEpochBoundary`` (Slot.hs:93-97): ``epochInfoEpoch ei slot``
    then ``epochInfoFirst ei epoch``, over ``asks epochInfoPure``.
    """
    ei = globals_.epoch_info
    epoch = ei.epoch_info_epoch(slot)
    return ei.epoch_info_first(epoch), epoch


def get_the_slot_of_no_return(globals_: Globals, slot: int) -> tuple[int, int, int]:
    """``(epochNo, pointOfNoReturn, nextEpochNo)`` of ``slot``.

    ``epochNo = epochInfoEpoch ei slot``, ``nextEpochNo = succ epochNo`` and
    ``pointOfNoReturn = epochInfoFirst ei nextEpochNo *- Duration (2 * stabilityWindow)``:
    two stability windows before the end of the epoch (``stabilityWindow``, not the
    randomness stabilisation window), at 0 when that is before slot 0. The ``EpochInfo``
    may raise ``PastHorizonException`` (``epochInfoPure`` turns it into an error).

    Haskell: Cardano.Ledger.Slot.getTheSlotOfNoReturn (Slot.hs:102-114).
    """
    ei = globals_.epoch_info
    epoch_no = ei.epoch_info_epoch(slot)
    next_epoch_no = epoch_no + 1
    first_slot_next_epoch = ei.epoch_info_first(next_epoch_no)
    point_of_no_return = slot_minus_duration(first_slot_next_epoch, 2 * globals_.stability_window)
    return epoch_no, point_of_no_return, next_epoch_no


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
