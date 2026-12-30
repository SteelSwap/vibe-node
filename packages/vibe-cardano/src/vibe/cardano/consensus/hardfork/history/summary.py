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

Implemented by plan module 3.4 (m7.3.4-hfc-history); verified against the
N2C ``Result_HardFork`` golden and the ``hfc-history`` exporter's vectors
(``summarize``, ``invariantSummary`` and the codecs over Haskell's own
generators; tests/conformance/consensus/test_hfc_history_replay.py).
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from vibe.cardano.binary.decoding import Decoder, DecoderErrorCustom, TokenType
from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength
from vibe.cardano.consensus.hardfork.history.era_params import (
    UNSAFE_INDEFINITE_SAFE_ZONE,
    EraParams,
    StandardSafeZone,
    _serialise,
    decode_era_params_from,
    deserialise_or_fail,
    encode_era_params_into,
)

# The codecs write through the binary ``Encoder`` (vibe.cardano.binary.encoder),
# not a contract module, which ``_serialise`` imports when it runs (plan §2.1).

__haskell_api__ = "Ouroboros.Consensus.HardFork.History.Summary"

__all__ = [
    "Bound",
    "EraEnd",
    "EraSummary",
    "INIT_BOUND",
    "Shape",
    "Summary",
    "Transitions",
    "decode_bound_from",
    "decode_era_end_from",
    "decode_era_summary_from",
    "decode_relative_time_from",
    "decode_summary",
    "decode_summary_from",
    "encode_bound_into",
    "encode_era_end_into",
    "encode_era_summary_into",
    "encode_relative_time_into",
    "encode_summary",
    "encode_summary_into",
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

CBOR (``Serialise EraEnd``): the ``Bound``, or ``null`` for ``EraUnbounded`` (Summary.hs:603-612).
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


def _count(to: int, fr: int, what: str) -> int:
    """``countSlots``/``countEpochs`` (Util.hs:33-43): ``to - fr``, requiring ``to >= fr``.

    Haskell only ``assert``s this (off in release builds, where ``Word64``
    would wrap); every caller in this module guarantees it, so a violation is
    a bug and raises here.
    """
    if to < fr:
        raise ValueError(f"{what}: {to} < {fr}")
    return to - fr


def mk_upper_bound(params: EraParams, lo: Bound, hi_epoch: int) -> Bound:
    """``mkUpperBound``: the bound ``hi_epoch`` epochs into an era starting at ``lo``.

    Slot and time advance by whole epochs of the era; the next Peras round
    advances by ``slots div roundLength`` only when the era has Peras enabled,
    else it stays at ``lo``'s (always the case for Cardano eras in 11.2.4).

    Haskell: ``mkUpperBound`` (Summary.hs:126-157).
    """
    in_era_epochs = _count(hi_epoch, lo.bound_epoch, "mkUpperBound")
    in_era_slots = in_era_epochs * params.era_epoch_size
    peras = params.era_peras_round_length
    next_round = lo.bound_next_peras_round + (0 if peras is None else in_era_slots // peras)
    return Bound(
        bound_time=RelativeTime(
            lo.bound_time.seconds + in_era_slots * params.era_slot_length.seconds
        ),
        bound_slot=lo.bound_slot + in_era_slots,
        bound_epoch=hi_epoch,
        bound_next_peras_round=next_round,
    )


def mk_era_end(params: EraParams, lo: Bound, epoch: int | None) -> EraEnd:
    """``mkEraEnd``: ``None`` (unbounded) or the upper bound at ``epoch`` (Summary.hs:116-123)."""
    return None if epoch is None else mk_upper_bound(params, lo, epoch)


def slot_to_epoch_bound(params: EraParams, lo: Bound, hi_slot: int) -> int:
    """``slotToEpochBound``: the first epoch boundary at or after ``hi_slot`` (Summary.hs:164-171)."""
    slots = _count(hi_slot, lo.bound_slot, "slotToEpochBound")
    epochs, in_epoch = divmod(slots, params.era_epoch_size)
    return lo.bound_epoch + (epochs if in_epoch == 0 else epochs + 1)


def never_forks_summary(
    epoch_size: int, slot_length: SlotLength, genesis_window: int, peras_round_length: int | None
) -> Summary:
    """``neverForksSummary``: one unbounded era with an indefinite safe zone (Summary.hs:256-272)."""
    params = EraParams(
        era_epoch_size=epoch_size,
        era_slot_length=slot_length,
        era_safe_zone=UNSAFE_INDEFINITE_SAFE_ZONE,
        era_genesis_win=genesis_window,
        era_peras_round_length=peras_round_length,
    )
    return Summary((EraSummary(INIT_BOUND, None, params),))


def summary_bounds(summary: Summary) -> tuple[Bound, EraEnd]:
    """``summaryBounds``: the first era's start and the last era's end (Summary.hs:279-281)."""
    return summary.eras[0].era_start, summary.eras[-1].era_end


def summarize(ledger_tip: int | None, shape: Shape, transitions: Transitions) -> Summary:
    """``summarize``: build a :class:`Summary` from the shape and the known transitions.

    ``ledger_tip`` is ``WithOrigin SlotNo`` (``None`` = Origin). Every era with
    a known transition ends at it; the first era without one is the last
    summary, ending a safe zone after ``max(next ledger_tip, era start)``,
    rounded up to an epoch boundary (``next Origin = 0``, ``next s = s + 1``:
    the bound is exclusive), or unbounded under ``UnsafeIndefiniteSafeZone``.
    Haskell calls this the reference implementation; the node reads its
    summary off the ``HardForkState`` instead (``reconstructSummaryLedger``,
    plan module 3.12).

    Haskell: ``summarize`` (Summary.hs:400-459).
    """
    if not shape.eras:
        raise ValueError("summarize: the shape has no eras")
    if len(transitions.epochs) > len(shape.eras) - 1:
        raise ValueError("summarize: more transitions than era boundaries")
    next_tip = 0 if ledger_tip is None else ledger_tip + 1
    out: list[EraSummary] = []
    lo = INIT_BOUND
    for i, params in enumerate(shape.eras):
        if i < len(transitions.epochs):
            # CASE (ii): the transition out of this era is known.
            hi = mk_upper_bound(params, lo, transitions.epochs[i])
            out.append(EraSummary(lo, hi, params))
            lo = hi
            continue
        # CASE (i) or (iii): the final era of the summary.
        zone = params.era_safe_zone
        end: EraEnd
        if isinstance(zone, StandardSafeZone):
            from_slot = max(next_tip, lo.bound_slot) + zone.safe_from_tip
            end = mk_upper_bound(params, lo, slot_to_epoch_bound(params, lo, from_slot))
        else:
            end = None
        out.append(EraSummary(lo, end, params))
        break
    return Summary(tuple(out))


def invariant_summary(summary: Summary) -> str | None:
    """``invariantSummary``: ``None`` if the summary is well formed, else the failure.

    Checks, era by era: bounds line up, only the final era is unbounded, eras
    are non-empty, the end slot and time follow from the epoch count (INV-1b,
    INV-2b), and a Peras round length divides the epoch size. The messages
    follow Haskell's wording; Haskell embeds ``show`` of the values, which
    here is Python's ``repr``.

    Haskell: ``invariantSummary`` (Summary.hs:487-567).
    """
    eras = summary.eras
    prev_end = eras[0].era_start
    for i, cur in enumerate(eras):
        if cur.era_start != prev_end:
            return (
                f"Bounds don't line up: end of previous era {prev_end!r}"
                f" /= start of current era {cur.era_start!r}"
            )
        end = cur.era_end
        if end is None:
            if i != len(eras) - 1:
                return "Unbounded non-final era"
            continue
        params = cur.era_params
        if not end.bound_epoch > cur.era_start.bound_epoch:
            return "Empty era"
        slots_in_era = (end.bound_epoch - cur.era_start.bound_epoch) * params.era_epoch_size
        if end.bound_slot != cur.era_start.bound_slot + slots_in_era:
            return f"Invalid final boundSlot in {cur!r} (INV-1b)"
        time_in_era = slots_in_era * params.era_slot_length.seconds
        if end.bound_time.seconds != cur.era_start.bound_time.seconds + time_in_era:
            return f"Invalid final boundTime in {cur!r} (INV-2b)"
        peras = params.era_peras_round_length
        if peras is not None and params.era_epoch_size % peras != 0:
            return f"Invalid Peras round length {cur!r} (Peras round length does not divide epoch size)"
        prev_end = end
    return None


# ---------------------------------------------------------------------------
# Serialisation (Summary.hs:573-679). ``Serialise`` (cborg), not versioned.
# ---------------------------------------------------------------------------

_PICO = 10**12


def encode_relative_time_into(buf: bytearray, t: RelativeTime) -> None:
    """``Serialise RelativeTime``: the time in whole picoseconds, as an ``Integer``.

    Haskell: ``toCBOR = toCBOR . nominalDiffTimeToSeconds`` (a ``Pico``, whose
    ``ToCBOR`` is the ``Integer`` inside ``MkFixed``; cardano-slotting
    Cardano/Slotting/Time.hs:81-89, cardano-binary ``ToCBOR.hs:503-504``). Times past
    ``2^64`` ps (about 213 days) become CBOR bignums, as cborg's
    ``encodeInteger`` writes them. ``NominalDiffTime`` cannot hold a finer
    value, so a time that is not a whole number of picoseconds is a bug here.
    """
    ps = t.seconds * _PICO
    if ps.denominator != 1:
        raise ValueError(f"RelativeTime {t.seconds} is not a whole number of picoseconds")
    buf += _serialise(lambda e: e.encode_integer(ps.numerator))


def decode_relative_time_from(r: Decoder) -> RelativeTime:
    """``fromCBOR = RelativeTime . secondsToNominalDiffTime <$> fromCBOR``: picoseconds.

    Haskell: cardano-slotting Cardano/Slotting/Time.hs:84-85.
    """
    return RelativeTime(Fraction(r.decode_integer(), _PICO))


def encode_bound_into(buf: bytearray, b: Bound) -> None:
    """``Serialise Bound`` encode: ``[time, slot, epoch, nextPerasRound]`` (Summary.hs:573-581)."""

    def tail(e: Any) -> None:
        e.encode_word64(b.bound_slot)
        e.encode_word64(b.bound_epoch)
        e.encode_word64(b.bound_next_peras_round)

    buf += _serialise(lambda e: e.encode_list_len(4))
    encode_relative_time_into(buf, b.bound_time)
    buf += _serialise(tail)


def decode_bound_from(r: Decoder) -> Bound:
    """``Serialise Bound`` ``decode`` (Summary.hs:583-601).

    The three common fields are decoded first; length 3 is the pre-Peras form
    (next round 0), 4 reads the round, anything else fails
    (``DecoderErrorCustom "Bound" "unexpected list length"``).
    """
    n = r.decode_list_len()
    time = decode_relative_time_from(r)
    slot = r.decode_word64()
    epoch = r.decode_word64()
    if n == 3:
        peras_round = 0
    elif n == 4:
        peras_round = r.decode_word64()
    else:
        raise DecoderErrorCustom("Bound", "unexpected list length")
    return Bound(time, slot, epoch, peras_round)


def encode_era_end_into(buf: bytearray, end: EraEnd) -> None:
    """``Serialise EraEnd``: ``null`` for ``EraUnbounded``, else the bound (Summary.hs:603-605)."""
    if end is None:
        buf += _serialise(lambda e: e.encode_null())
    else:
        encode_bound_into(buf, end)


def decode_era_end_from(r: Decoder) -> EraEnd:
    """``Serialise EraEnd`` ``decode``: ``peekTokenType`` ``TypeNull`` is unbounded (Summary.hs:607-612)."""
    if r.peek_token_type() is TokenType.NULL:
        r.decode_null()
        return None
    return decode_bound_from(r)


def encode_era_summary_into(buf: bytearray, s: EraSummary) -> None:
    """``Serialise EraSummary`` encode: ``[start, end, params]`` (Summary.hs:614-621)."""
    buf += _serialise(lambda e: e.encode_list_len(3))
    encode_bound_into(buf, s.era_start)
    encode_era_end_into(buf, s.era_end)
    encode_era_params_into(buf, s.era_params)


def decode_era_summary_from(r: Decoder) -> EraSummary:
    """``Serialise EraSummary`` ``decode``: ``enforceSize "EraSummary" 3`` (Summary.hs:623-628)."""
    n = r.decode_list_len()
    if n != 3:
        r.fail(f"EraSummary: expected list of length 3, got {n}")
    start = decode_bound_from(r)
    end = decode_era_end_from(r)
    return EraSummary(start, end, decode_era_params_from(r))


def encode_summary_into(buf: bytearray, summary: Summary) -> None:
    """``encode (toList eraSummaries)`` (Summary.hs:631).

    ``Serialise [a]`` (serialise's ``defaultEncodeList``) writes a non-empty
    list as an *indefinite* array (``0x9f`` … ``0xff``); a summary is never
    empty. Checked against the ``Result_HardFork`` golden.
    """
    buf += _serialise(lambda e: e.encode_list_len_indef())
    for era in summary.eras:
        encode_era_summary_into(buf, era)
    buf += _serialise(lambda e: e.encode_break())


def decode_summary_from(r: Decoder, n_eras: int) -> Summary:
    """``Serialise (Summary xs)`` ``decode`` (Summary.hs:669-679).

    ``Serialise [a]`` decodes a definite or an indefinite array, every element
    in full; then all but the first ``n_eras`` summaries are dropped (a server
    that knows later eras than we do), and an empty list fails.
    """
    n = r.decode_list_len_or_indef()
    items: list[EraSummary] = []
    if n is None:
        while not r.decode_break_or():
            items.append(decode_era_summary_from(r))
    else:
        for _ in range(n):
            items.append(decode_era_summary_from(r))
    kept = items[:n_eras]
    if not kept:
        r.fail("Summary: expected at least one era summary")
    return Summary(tuple(kept))


def encode_summary(summary: Summary) -> bytes:
    """``Serialise (Summary xs)`` encode: the CBOR list of era summaries (Summary.hs:630-631)."""
    buf = bytearray()
    encode_summary_into(buf, summary)
    return bytes(buf)


def decode_summary(data: bytes, n_eras: int) -> Summary:
    """``Serialise (Summary xs)`` ``decode``, keeping at most ``n_eras`` summaries (Summary.hs:669-679).

    ``n_eras`` is the length of the era list (``lengthSList``): 8 for
    ``CardanoEras`` in 11.2.4. Trailing bytes are ignored, as
    ``deserialiseOrFail`` ignores them.
    """
    return deserialise_or_fail(data, lambda r: decode_summary_from(r, n_eras))
