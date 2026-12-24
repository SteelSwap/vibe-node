"""``Cardano.Chain.Slotting``: epoch and slot numbers of the Byron chain.

Haskell (``CS`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Slotting):
``EpochAndSlotCount`` and its decoder (CS/EpochAndSlotCount.hs:38-43, 65-68),
``toSlotNumber`` (:71-77), ``flattenEpochNumber`` (:80-81); ``EpochNumber``
and ``SlotCount`` are ``Word64`` newtypes (CS/EpochNumber.hs:33-35, 68-69;
CS/SlotCount.hs:15-19); ``EpochSlots`` (CS/EpochSlots.hs:27-30) is the
number of slots in an epoch, ``10 * k`` from the Byron genesis.

``Word64`` arithmetic wraps modulo 2^64, as Haskell's does.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoder import enforce_size
from vibe.cardano.binary.decoding import Decoder

__all__ = [
    "EpochAndSlotCount",
    "decode_epoch_and_slot_count",
    "flatten_epoch_number",
    "to_slot_number",
]

_WORD64 = 1 << 64


@dataclass(frozen=True, slots=True)
class EpochAndSlotCount:
    """``EpochAndSlotCount { epochNo, slotCount }`` (CS/EpochAndSlotCount.hs:38-43)."""

    epoch: int
    slot_count: int


def decode_epoch_and_slot_count(d: Decoder) -> EpochAndSlotCount:
    """``enforceSize "EpochAndSlotCount" 2``, two ``Word64`` (CS/EpochAndSlotCount.hs:65-68)."""
    enforce_size(d, "EpochAndSlotCount", 2)
    return EpochAndSlotCount(d.decode_word64(), d.decode_word64())


def flatten_epoch_number(epoch_slots: int, epoch: int) -> int:
    """``flattenEpochNumber es (EpochNumber i) = SlotNumber (i * unEpochSlots es)``
    (CS/EpochAndSlotCount.hs:80-81); also ``boundaryBlockSlot`` (Chain/Block/Block.hs:533-539).
    """
    return (epoch * epoch_slots) % _WORD64


def to_slot_number(epoch_slots: int, eas: EpochAndSlotCount) -> int:
    """``toSlotNumber`` (CS/EpochAndSlotCount.hs:71-77)."""
    return (flatten_epoch_number(epoch_slots, eas.epoch) + eas.slot_count) % _WORD64
