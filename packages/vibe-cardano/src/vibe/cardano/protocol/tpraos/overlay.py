"""The overlay schedule: ``Cardano.Protocol.TPraos.Rules.Overlay`` (schedule half).

While the decentralisation parameter ``d`` is above 0 (Shelley through
Alonzo), a share of each epoch's slots belongs to the genesis delegates (the
"overlay" slots of the OBFT schedule). This module classifies a slot:
``Nothing`` (``None``) for a Praos slot, ``NonActiveSlot`` for an overlay slot
nobody may fill, or ``ActiveSlot gk`` for an overlay slot of genesis key
``gk``. The TPraos leader check (``checkIsLeader``,
:func:`vibe.cardano.consensus.protocol.tpraos.tpraos_check_is_leader`) reads
it; the OVERLAY transition rule that validates headers against it is TPraos
validation (plan module 3.18).

Every quantity is an exact rational (:class:`fractions.Fraction`), as
Haskell's ``Rational``: ``position = ceiling ((slot - firstSlot) * d)`` and
``ascInv = floor (1 / f)``. The genesis key of an active slot is
``Set.elemAt`` of the key set, i.e. the keys in ascending byte order.

Haskell: vendor/cardano-ledger-protocol (pin 526942ec)
libs/cardano-protocol-tpraos/src/Cardano/Protocol/TPraos/Rules/Overlay.hs:
``OBftSlot`` (:293-296), ``classifyOverlaySlot`` (:314-332),
``lookupInOverlaySchedule`` (:334-344). ``isOverlaySlot`` is cardano-ledger
libs/cardano-ledger-core/src/Cardano/Ledger/Slot.hs:117-130
(:func:`vibe.cardano.ledger.core.slot.is_overlay_slot`).
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.ledger.core.slot import is_overlay_slot

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import ActiveSlotCoeff, UnitInterval

__all__ = [
    "NON_ACTIVE_SLOT",
    "ActiveSlot",
    "NonActiveSlot",
    "OBftSlot",
    "classify_overlay_slot",
    "lookup_in_overlay_schedule",
]


@dataclass(frozen=True, slots=True)
class NonActiveSlot:
    """An overlay slot in which nobody may produce a block.

    Haskell: constructor ``NonActiveSlot`` of ``data OBftSlot`` (Overlay.hs:293-296).
    """


@dataclass(frozen=True, slots=True)
class ActiveSlot:
    """An overlay slot that belongs to one genesis key.

    Haskell: constructor ``ActiveSlot !(KeyHash GenesisRole)`` (Overlay.hs:293-296).

    Attributes:
        genesis_key_hash: The genesis key whose delegate may forge in the slot.
    """

    genesis_key_hash: bytes


NON_ACTIVE_SLOT = NonActiveSlot()

type OBftSlot = NonActiveSlot | ActiveSlot
"""Haskell: ``data OBftSlot = NonActiveSlot | ActiveSlot !(KeyHash GenesisRole)`` (Overlay.hs:293-296)."""


def _ratio(x: UnitInterval | Fraction) -> Fraction:
    """``unboundRational`` of a bounded ratio; a plain ``Fraction`` passes through."""
    if isinstance(x, Fraction):
        return x
    return x.unbound_rational()


def classify_overlay_slot(
    first_slot: int,
    gkeys: Iterable[bytes],
    d: UnitInterval | Fraction,
    asc: ActiveSlotCoeff,
    slot: int,
) -> OBftSlot:
    """Classify an overlay slot: ``NonActiveSlot`` or the genesis key that owns it.

    ``position = ceiling ((slot -* firstSlotNo) * d)``; the slot is active iff
    ``position mod ascInv == 0`` with ``ascInv = floor (1 / activeSlotVal f)``;
    an active slot belongs to ``Set.elemAt genesisIdx gkeys`` with
    ``genesisIdx = (position div ascInv) mod length gkeys`` (``NonActiveSlot``
    if that index is out of range, which ``mod`` never gives).

    Haskell: ``classifyOverlaySlot`` (Overlay.hs:314-332).

    Raises:
        ZeroDivisionError: an active slot with no genesis keys (Haskell's
            ``mod`` by zero throws ``divide by zero``).
    """
    keys = sorted({bytes(k) for k in gkeys})
    position = math.ceil(Fraction(slot - first_slot) * _ratio(d))
    asc_inv = math.floor(1 / asc.val.unbound_rational())
    if position % asc_inv != 0:
        return NON_ACTIVE_SLOT
    genesis_idx = (position // asc_inv) % len(keys)
    if genesis_idx < len(keys):
        return ActiveSlot(keys[genesis_idx])
    return NON_ACTIVE_SLOT


def lookup_in_overlay_schedule(
    first_slot: int,
    gkeys: Iterable[bytes],
    d: UnitInterval | Fraction,
    asc: ActiveSlotCoeff,
    slot: int,
) -> OBftSlot | None:
    """``Just`` the overlay classification of an overlay slot, ``Nothing`` (``None``) otherwise.

    Haskell: ``lookupInOverlaySchedule`` (Overlay.hs:334-344): ``if
    isOverlaySlot firstSlotNo dval slot then Just (classifyOverlaySlot ...)
    else Nothing``.
    """
    if is_overlay_slot(first_slot, _ratio(d), slot):
        return classify_overlay_slot(first_slot, gkeys, d, asc, slot)
    return None
