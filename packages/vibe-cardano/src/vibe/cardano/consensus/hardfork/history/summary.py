"""Era summaries: the bounds of each era and the ``Summary`` that time conversions run against.

Haskell: ``Ouroboros.Consensus.HardFork.History.Summary``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/History/Summary.hs): ``Bound`` (:90-101),
``initBound`` (:103-110), ``mkEraEnd``/``mkUpperBound`` (:116-157),
``slotToEpochBound`` (:164-171), ``EraSummary`` (:214-223), ``EraEnd``
(:226-239), ``Summary`` (:247-249), ``neverForksSummary`` (:256-272),
``summaryBounds`` (:279-281), ``Shape``/``Transitions`` (:348-375),
``summarize`` (:400-459), ``invariantSummary`` (:487-567) and the CBOR
instances (:573-679).

``Summary`` is the value the node derives from its ledger state
(``hardForkSummary``) and sends to clients inside ``GetInterpreter``; its CBOR
must therefore match Haskell byte for byte. ``Bound`` encodes four fields
(the fourth is ``boundNextPerasRound``, always 0 in Cardano) and decodes three
or four.

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.4
(m7.3.4-hfc-history).
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength
from vibe.cardano.consensus.hardfork.history.era_params import EraParams

__haskell_api__ = "Ouroboros.Consensus.HardFork.History.Summary"

__all__ = [
    "Bound",
    "EraEnd",
    "EraSummary",
    "INIT_BOUND",
    "Shape",
    "Summary",
    "Transitions",
    "decode_summary",
    "encode_summary",
    "invariant_summary",
    "mk_era_end",
    "mk_upper_bound",
    "never_forks_summary",
    "slot_to_epoch_bound",
    "summarize",
    "summary_bounds",
]


@dataclass(frozen=True, slots=True)
class Bound:
    """A point at which an era starts or ends: time, slot, epoch and Peras round.

    Haskell: ``Ouroboros.Consensus.HardFork.History.Summary.Bound``
    (Summary.hs:90-101). CBOR ``[time, slot, epoch, nextPerasRound]``; the
    decoder accepts the 3-field pre-Peras form with round 0 (Summary.hs:573-601).
    """

    bound_time: RelativeTime
    bound_slot: int
    bound_epoch: int
    bound_next_peras_round: int = 0


INIT_BOUND = Bound(RelativeTime(Fraction(0)), 0, 0, 0)
"""``initBound``: the start of the first era (Summary.hs:103-110)."""

type EraEnd = Bound | None
"""Haskell ``EraEnd``: ``EraEnd !Bound`` or ``EraUnbounded`` (``None``) (Summary.hs:226-239).

CBOR: the ``Bound``, or ``null`` for ``EraUnbounded`` (Summary.hs:603-612).
"""


@dataclass(frozen=True, slots=True)
class EraSummary:
    """One era: where it starts, where it ends (if known) and its parameters.

    Haskell: ``EraSummary`` (Summary.hs:214-223). CBOR ``[start, end, params]``
    (Summary.hs:614-628).
    """

    era_start: Bound
    era_end: EraEnd
    era_params: EraParams


@dataclass(frozen=True, slots=True)
class Summary:
    """Non-empty list of :class:`EraSummary`, oldest era first.

    The last era's end is either a known transition plus its safe zone, or
    ``None`` (unbounded). Time conversions beyond the last end raise
    ``PastHorizonException``.

    Haskell: ``newtype Summary xs = Summary (NonEmpty xs EraSummary)``
    (Summary.hs:247-249). CBOR: the list of era summaries; the decoder takes at
    most as many as there are eras (Summary.hs:630-679).
    """

    eras: tuple[EraSummary, ...]

    def __post_init__(self) -> None:
        if not self.eras:
            raise ValueError("Summary: expected at least one era summary")


@dataclass(frozen=True, slots=True)
class Shape:
    """The :class:`EraParams` of every era the node knows (``Exactly xs EraParams``).

    Haskell: ``newtype Shape xs = Shape (Exactly xs EraParams)`` (Summary.hs:348-354).
    """

    eras: tuple[EraParams, ...]


@dataclass(frozen=True, slots=True)
class Transitions:
    """Known transition epochs, at most one fewer than the number of eras.

    Haskell: ``Transitions :: AtMost xs EpochNo -> Transitions (x ': xs)``
    (Summary.hs:365-375).
    """

    epochs: tuple[int, ...]


def mk_upper_bound(params: EraParams, lo: Bound, hi_epoch: int) -> Bound:
    """``mkUpperBound``: the bound ``hi_epoch`` epochs into an era starting at ``lo``.

    Haskell: ``mkUpperBound`` (Summary.hs:126-157).
    """
    raise NotImplementedError("mk_upper_bound lands in m7.3.4-hfc-history")


def mk_era_end(params: EraParams, lo: Bound, epoch: int | None) -> EraEnd:
    """``mkEraEnd``: ``None`` (unbounded) or the upper bound at ``epoch`` (Summary.hs:116-123)."""
    raise NotImplementedError("mk_era_end lands in m7.3.4-hfc-history")


def slot_to_epoch_bound(params: EraParams, lo: Bound, hi_slot: int) -> int:
    """``slotToEpochBound``: the first epoch boundary at or after ``hi_slot`` (Summary.hs:164-171)."""
    raise NotImplementedError("slot_to_epoch_bound lands in m7.3.4-hfc-history")


def never_forks_summary(
    epoch_size: int, slot_length: SlotLength, genesis_window: int, peras_round_length: int | None
) -> Summary:
    """``neverForksSummary``: one unbounded era with an indefinite safe zone (Summary.hs:256-272)."""
    raise NotImplementedError("never_forks_summary lands in m7.3.4-hfc-history")


def summary_bounds(summary: Summary) -> tuple[Bound, EraEnd]:
    """``summaryBounds``: the first era's start and the last era's end (Summary.hs:279-281)."""
    raise NotImplementedError("summary_bounds lands in m7.3.4-hfc-history")


def summarize(ledger_tip: int | None, shape: Shape, transitions: Transitions) -> Summary:
    """``summarize``: build a :class:`Summary` from the shape and the known transitions.

    ``ledger_tip`` is ``WithOrigin SlotNo`` (``None`` = Origin). The final era
    ends a safe zone after ``max(next ledger_tip, era start)``, rounded up to an
    epoch boundary; with ``UnsafeIndefiniteSafeZone`` it is unbounded. Haskell
    calls this the reference implementation; the node reads its summary off
    the ``HardForkState`` instead (``reconstructSummaryLedger``, plan module 3.12).

    Haskell: ``summarize`` (Summary.hs:400-459).
    """
    raise NotImplementedError("summarize lands in m7.3.4-hfc-history")


def invariant_summary(summary: Summary) -> str | None:
    """``invariantSummary``: ``None`` if the summary is well formed, else Haskell's message.

    Checks bounds line up, only the final era is unbounded, eras are non-empty,
    and end slot/time follow from the epoch count (INV-1b, INV-2b).

    Haskell: ``invariantSummary`` (Summary.hs:487-567).
    """
    raise NotImplementedError("invariant_summary lands in m7.3.4-hfc-history")


def encode_summary(summary: Summary) -> bytes:
    """``Serialise (Summary xs)`` encode: the CBOR list of era summaries (Summary.hs:630-631)."""
    raise NotImplementedError("encode_summary lands in m7.3.4-hfc-history")


def decode_summary(data: bytes, n_eras: int) -> Summary:
    """``Serialise (Summary xs)`` decode, keeping at most ``n_eras`` summaries (Summary.hs:669-679).

    ``n_eras`` is the length of the era list (``lengthSList``): 8 for
    ``CardanoEras`` in 11.2.4.
    """
    raise NotImplementedError("decode_summary lands in m7.3.4-hfc-history")
