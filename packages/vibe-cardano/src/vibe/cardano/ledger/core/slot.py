"""Slot arithmetic of the ledger rules: ``Cardano.Ledger.Slot``.

Epochs are found only through the ``EpochInfo`` in ``Globals`` (``epochInfoPure``),
never by dividing a slot by an epoch length: the epoch size can change at an era
boundary.

Haskell: Cardano.Ledger.Slot
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Slot.hs):
``(*-)`` :63-64, ``getTheSlotOfNoReturn`` :102-114.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals

__all__ = ["get_the_slot_of_no_return", "slot_minus_duration"]


def slot_minus_duration(slot: int, duration: int) -> int:
    """``SlotNo s *- Duration d = SlotNo (if s > d then s - d else 0)``: saturating at 0.

    Haskell: Cardano.Ledger.Slot.(*-) (Slot.hs:63-64).
    """
    return slot - duration if slot > duration else 0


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
