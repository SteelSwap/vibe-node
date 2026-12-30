"""Time and epoch queries against a ``Summary``, the ``Interpreter`` and ``PastHorizonException``.

Haskell: ``Ouroboros.Consensus.HardFork.History.Qry``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/HardFork/History/Qry.hs): ``Qry`` (:169-187),
``PastHorizonException`` (:456-466), ``runQuery`` (:534-539) on top of
``runQueryEraIndexed`` (:496-519), ``Interpreter`` (:555-564),
``interpretQuery`` (:566-572), ``unsafeExtendSafeZone`` (:584-591) and the
specific queries ``wallclockToSlot`` … ``epochToSize`` (:606-666).

A :class:`Qry` is evaluated against *one* era at a time: ``run_query`` tries
the eras oldest first and returns the first era's answer; if no era can answer
it raises :class:`PastHorizonException`. The primed queries
(``slot_to_epoch_``, ``epoch_to_slot_``) do not read era parameters, so their
valid range includes the era's end bound (Qry.hs:632-634, 653-655, as the note on the
primed forms above ``wallclockToSlot`` says); ``EpochInfo`` is built from those.

The Peras round queries (``slotToPerasRoundNo`` and friends, Qry.hs:671-765)
are NEW (rework plan §7.2) and not part of this contract.

Implemented by plan module 3.4 (m7.3.4-hfc-history); verified against the
``hfc-history`` exporter's vectors (Haskell's ``runQueryEraIndexed`` over
Haskell's own generators; tests/conformance/consensus/test_hfc_history_replay.py)
and the N2C ``Result_HardFork`` golden.

``PastHorizonException.past_horizon_expression`` is a readable name of the
query, not Haskell's ``show`` of the PHOAS expression (diagnostic only).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength
from vibe.cardano.consensus.hardfork.history.summary import (
    EraSummary,
    Summary,
    decode_summary,
    encode_summary,
)

__haskell_api__ = "Ouroboros.Consensus.HardFork.History.Qry"

__all__ = [
    "Interpreter",
    "PastHorizonException",
    "Qry",
    "decode_interpreter",
    "encode_interpreter",
    "epoch_to_size",
    "epoch_to_slot",
    "epoch_to_slot_",
    "interpret_query",
    "mk_interpreter",
    "run_query",
    "run_query_era_indexed",
    "slot_to_epoch",
    "slot_to_epoch_",
    "slot_to_genesis_window",
    "slot_to_slot_length",
    "slot_to_wallclock",
    "unsafe_extend_safe_zone",
    "wallclock_to_slot",
]


@dataclass(frozen=True, slots=True)
class Qry[T]:
    """A query that can be answered from a single :class:`EraSummary`.

    ``eval_in_era`` returns ``None`` when the era cannot answer (the argument
    is outside the era's bounds), which is Haskell's ``evalExprInEra`` returning
    ``Nothing`` (Qry.hs:263); ``expression`` is the printable form Haskell
    keeps in ``PastHorizonException`` (``Some ClosedExpr``).

    Haskell: ``data Qry a = QPure a | QExpr (ClosedExpr a) (a -> Qry b)``
    (Qry.hs:169-187). Every query of this module is a single expression, so one
    era answers the whole query, as Haskell requires.
    """

    expression: str
    eval_in_era: Callable[[EraSummary], T | None]


class PastHorizonException(Exception):
    """A conversion fell past the horizon: no era of the summary can answer it.

    The horizon is the end of the last era of the :class:`Summary` (a known
    transition, or the safe zone after the ledger tip). Callers treat it as
    "not yet knowable", never as a validity verdict.

    Haskell: ``PastHorizonException`` = ``PastHorizon { pastHorizonCallStack,
    pastHorizonExpression, pastHorizonSummary }`` (Qry.hs:456-466).
    """

    def __init__(self, expression: str, summary: tuple[EraSummary, ...]) -> None:
        super().__init__(f"PastHorizon {expression}")
        self.past_horizon_expression = expression
        self.past_horizon_summary = summary


@dataclass(frozen=True, slots=True)
class Interpreter:
    """A :class:`Summary` packaged for clients (the ``GetInterpreter`` query result).

    Haskell: ``newtype Interpreter xs = Interpreter (Summary xs)``, with
    ``Serialise`` derived from the summary's (Qry.hs:555-558).
    """

    summary: Summary


# ---------------------------------------------------------------------------
# evalExprInEra (Qry.hs:259-447): one function per Expr constructor used by
# the queries below. ``None`` is Haskell's ``Nothing`` (this era cannot answer).
# The guards are Haskell's exactly: the AbsToRel conversions check the lower
# bound, the RelToAbs conversions treat the upper bound as inclusive (the
# proof at Qry.hs:60-151), and the era-parameter lookups treat it as exclusive.
# ---------------------------------------------------------------------------


def _abs_to_rel_time(era: EraSummary, t: Fraction) -> Fraction | None:
    """``EAbsToRelTime``: ``t >= boundTime eraStart`` (``evalExprInEra``'s ``go``, Qry.hs:301-304)."""
    start = era.era_start.bound_time.seconds
    return t - start if t >= start else None


def _abs_to_rel_slot(era: EraSummary, s: int) -> int | None:
    """``EAbsToRelSlot``: ``s >= boundSlot eraStart`` (``evalExprInEra``'s ``go``, Qry.hs:305-308)."""
    start = era.era_start.bound_slot
    return s - start if s >= start else None


def _abs_to_rel_epoch(era: EraSummary, e: int) -> int | None:
    """``EAbsToRelEpoch``: ``e >= boundEpoch eraStart`` (``evalExprInEra``'s ``go``, Qry.hs:309-312)."""
    start = era.era_start.bound_epoch
    return e - start if e >= start else None


def _rel_to_abs_time(era: EraSummary, t_in_era: Fraction) -> Fraction | None:
    """``ERelToAbsTime``: ``absTime <= boundTime end`` (``evalExprInEra``'s ``go``, Qry.hs:325-329)."""
    abs_time = t_in_era + era.era_start.bound_time.seconds
    end = era.era_end
    if end is not None and not abs_time <= end.bound_time.seconds:
        return None
    return abs_time


def _rel_to_abs_slot(era: EraSummary, s_in_era: int, t_in_slot: Fraction) -> int | None:
    """``ERelToAbsSlot``: before the end slot, or at it with no time into the slot.

    Haskell: ``evalExprInEra``'s ``go``, Qry.hs:330-336.
    """
    abs_slot = s_in_era + era.era_start.bound_slot
    end = era.era_end
    if end is not None and not (
        abs_slot < end.bound_slot or (abs_slot == end.bound_slot and t_in_slot == 0)
    ):
        return None
    return abs_slot


def _rel_to_abs_epoch(era: EraSummary, e_in_era: int, s_in_epoch: int) -> int | None:
    """``ERelToAbsEpoch``: before the end epoch, or at it at slot 0 of the epoch.

    Haskell: ``evalExprInEra``'s ``go``, Qry.hs:337-343.
    """
    abs_epoch = e_in_era + era.era_start.bound_epoch
    end = era.era_end
    if end is not None and not (
        abs_epoch < end.bound_epoch or (abs_epoch == end.bound_epoch and s_in_epoch == 0)
    ):
        return None
    return abs_epoch


def _rel_time_to_slot(era: EraSummary, t_in_era: Fraction) -> tuple[int, Fraction]:
    """``ERelTimeToSlot``: ``getTimeInEra t `divMod'` slotLen``, exact.

    Haskell: ``evalExprInEra``'s ``go``, Qry.hs:366-368.
    """
    slot_len = era.era_params.era_slot_length.seconds
    q = (t_in_era / slot_len).__floor__()
    return q, t_in_era - q * slot_len


def _rel_slot_to_time(era: EraSummary, s_in_era: int) -> Fraction:
    """``ERelSlotToTime``: ``fromIntegral s * slotLen`` (``evalExprInEra``'s ``go``, Qry.hs:369-371)."""
    return s_in_era * era.era_params.era_slot_length.seconds


def _rel_slot_to_epoch(era: EraSummary, s_in_era: int) -> tuple[int, int]:
    """``ERelSlotToEpoch``: ``s `divMod` epochSize`` (``evalExprInEra``'s ``go``, Qry.hs:372-374)."""
    return divmod(s_in_era, era.era_params.era_epoch_size)


def _rel_epoch_to_slot(era: EraSummary, e_in_era: int) -> int:
    """``ERelEpochToSlot``: ``e * epochSize`` (``evalExprInEra``'s ``go``, Qry.hs:375-377)."""
    return e_in_era * era.era_params.era_epoch_size


def _slot_in_era(era: EraSummary, s: int) -> bool:
    """The ``ESlotLength``/``EGenesisWindow`` guard: start <= s < end, end exclusive.

    Haskell: ``evalExprInEra``'s ``go``, Qry.hs:425-429, 435-439.
    """
    end = era.era_end
    return s >= era.era_start.bound_slot and (end is None or s < end.bound_slot)


def _epoch_size(era: EraSummary, e: int) -> int | None:
    """``EEpochSize``: start <= e < end epoch, end exclusive (``evalExprInEra``'s ``go``, Qry.hs:430-434)."""
    end = era.era_end
    if e >= era.era_start.bound_epoch and (end is None or e < end.bound_epoch):
        return era.era_params.era_epoch_size
    return None


# --- The supporting expressions (Qry.hs:767-821) ----------------------------


def _wallclock_to_slot_expr(
    era: EraSummary, t: Fraction
) -> tuple[Fraction, tuple[int, SlotLength]] | None:
    """``wallclockToSlotExpr`` (Qry.hs:767-773)."""
    t_in_era = _abs_to_rel_time(era, t)
    if t_in_era is None:
        return None
    s_in_era, t_in_slot = _rel_time_to_slot(era, t_in_era)
    abs_slot = _rel_to_abs_slot(era, s_in_era, t_in_slot)
    if abs_slot is None or not _slot_in_era(era, abs_slot):
        return None
    return t_in_slot, (abs_slot, era.era_params.era_slot_length)


def _slot_to_wallclock_expr(era: EraSummary, s: int) -> tuple[RelativeTime, SlotLength] | None:
    """``slotToWallclockExpr`` (Qry.hs:775-779)."""
    s_in_era = _abs_to_rel_slot(era, s)
    if s_in_era is None:
        return None
    abs_time = _rel_to_abs_time(era, _rel_slot_to_time(era, s_in_era))
    if abs_time is None or not _slot_in_era(era, s):
        return None
    return RelativeTime(abs_time), era.era_params.era_slot_length


def _slot_to_slot_length_expr(era: EraSummary, s: int) -> SlotLength | None:
    """``slotToSlotLengthExpr = ESlotLength (ELit s)`` (Qry.hs:781-782)."""
    return era.era_params.era_slot_length if _slot_in_era(era, s) else None


def _slot_to_epoch_expr_(era: EraSummary, s: int) -> tuple[int, int] | None:
    """``slotToEpochExpr'`` (Qry.hs:784-787)."""
    s_in_era = _abs_to_rel_slot(era, s)
    if s_in_era is None:
        return None
    e_in_era, s_in_epoch = _rel_slot_to_epoch(era, s_in_era)
    abs_epoch = _rel_to_abs_epoch(era, e_in_era, s_in_epoch)
    if abs_epoch is None:
        return None
    return abs_epoch, s_in_epoch


def _epoch_to_slot_expr_(era: EraSummary, e: int) -> int | None:
    """``epochToSlotExpr'`` (Qry.hs:796-802)."""
    e_in_era = _abs_to_rel_epoch(era, e)
    if e_in_era is None:
        return None
    return _rel_to_abs_slot(era, _rel_epoch_to_slot(era, e_in_era), Fraction(0))


# ---------------------------------------------------------------------------
# Running queries (Qry.hs:496-539)
# ---------------------------------------------------------------------------


def run_query_era_indexed[T](qry: Qry[T], summary: Summary) -> tuple[int, T]:
    """``runQueryEraIndexed``: the answer and the index of the era that gave it.

    The eras are tried oldest first; the first that answers wins (several
    queries have inclusive upper bounds, so an answer at an era boundary may
    come from the earlier era, as in Haskell). Raises
    :class:`PastHorizonException`, carrying the whole summary, when no era
    answers.

    Haskell: ``runQueryEraIndexed`` (Qry.hs:496-519).
    """
    for i, era in enumerate(summary.eras):
        answer = qry.eval_in_era(era)
        if answer is not None:
            return i, answer
    raise PastHorizonException(qry.expression, summary.eras)


def run_query[T](qry: Qry[T], summary: Summary) -> T:
    """``runQuery``: evaluate ``qry`` in the first era that can answer it.

    Raises :class:`PastHorizonException` when no era answers.

    Haskell: ``runQuery`` (Qry.hs:534-539).
    """
    return run_query_era_indexed(qry, summary)[1]


def mk_interpreter(summary: Summary) -> Interpreter:
    """``mkInterpreter`` (Qry.hs:563-564)."""
    return Interpreter(summary)


def interpret_query[T](interpreter: Interpreter, qry: Qry[T]) -> T:
    """``interpretQuery``: :func:`run_query` against the interpreter's summary (Qry.hs:566-572)."""
    return run_query(qry, interpreter.summary)


def unsafe_extend_safe_zone(interpreter: Interpreter) -> Interpreter:
    """``unsafeExtendSafeZone``: make the last era unbounded (Qry.hs:584-591). Strongly discouraged."""
    eras = interpreter.summary.eras
    last = eras[-1]
    return Interpreter(Summary((*eras[:-1], EraSummary(last.era_start, None, last.era_params))))


# ---------------------------------------------------------------------------
# Specific queries (Qry.hs:595-666). Each is a single expression, evaluated
# against one era.
# ---------------------------------------------------------------------------


def _just[A, B](f: Callable[[A], B], x: A | None) -> B | None:
    return None if x is None else f(x)


def wallclock_to_slot(t: RelativeTime) -> Qry[tuple[int, Fraction, Fraction]]:
    """``wallclockToSlot``: ``(slot, time spent in the slot, time left in the slot)``.

    Haskell: ``wallclockToSlot`` (Qry.hs:606-617).
    """

    def aux(x: tuple[Fraction, tuple[int, SlotLength]]) -> tuple[int, Fraction, Fraction]:
        t_in_slot, (abs_slot, slot_len) = x
        return abs_slot, t_in_slot, slot_len.seconds - t_in_slot

    return Qry(
        f"wallclockToSlot {t.seconds}",
        lambda era: _just(aux, _wallclock_to_slot_expr(era, t.seconds)),
    )


def slot_to_wallclock(slot: int) -> Qry[tuple[RelativeTime, SlotLength]]:
    """``slotToWallclock``: the slot's onset and its length (Qry.hs:622-625)."""
    return Qry(f"slotToWallclock {slot}", lambda era: _slot_to_wallclock_expr(era, slot))


def slot_to_slot_length(slot: int) -> Qry[SlotLength]:
    """``slotToSlotLength`` (Qry.hs:627-630)."""
    return Qry(f"slotToSlotLength {slot}", lambda era: _slot_to_slot_length_expr(era, slot))


def slot_to_epoch_(slot: int) -> Qry[tuple[int, int]]:
    """``slotToEpoch'``: ``(epoch, slot in epoch)``; answers at the era's end bound (Qry.hs:632-634)."""
    return Qry(f"slotToEpoch' {slot}", lambda era: _slot_to_epoch_expr_(era, slot))


def slot_to_epoch(slot: int) -> Qry[tuple[int, int, int]]:
    """``slotToEpoch``: ``(epoch, slot in epoch, slots left in epoch)`` (Qry.hs:640-651).

    ``slotToEpochExpr`` (Qry.hs:789-794) pairs ``slotToEpochExpr'`` with
    ``EEpochSize`` of the resulting epoch, whose guard has an exclusive upper
    bound, so the era's end slot is answered by the next era.
    """

    def ev(era: EraSummary) -> tuple[int, int, int] | None:
        x = _slot_to_epoch_expr_(era, slot)
        if x is None:
            return None
        size = _epoch_size(era, x[0])
        if size is None:
            return None
        return x[0], x[1], size - x[1]

    return Qry(f"slotToEpoch {slot}", ev)


def epoch_to_slot_(epoch: int) -> Qry[int]:
    """``epochToSlot'``: first slot of the epoch; answers at the era's end bound (Qry.hs:653-655)."""
    return Qry(f"epochToSlot' {epoch}", lambda era: _epoch_to_slot_expr_(era, epoch))


def epoch_to_slot(epoch: int) -> Qry[tuple[int, int]]:
    """``epochToSlot``: ``(first slot, epoch size)`` (Qry.hs:660-662, ``epochToSlotExpr`` :804-806)."""

    def ev(era: EraSummary) -> tuple[int, int] | None:
        first = _epoch_to_slot_expr_(era, epoch)
        if first is None:
            return None
        size = _epoch_size(era, epoch)
        if size is None:
            return None
        return first, size

    return Qry(f"epochToSlot {epoch}", ev)


def epoch_to_size(epoch: int) -> Qry[int]:
    """``epochToSize``: slots in the epoch (Qry.hs:664-666, ``EEpochSize`` :808-810)."""
    return Qry(f"epochToSize {epoch}", lambda era: _epoch_size(era, epoch))


def slot_to_genesis_window(slot: int) -> Qry[int]:
    """``slotToGenesisWindow``: the era's ``GenesisWindow`` in slots.

    Haskell exposes it as an ``Expr``, ``slotToGenesisWindow`` (Qry.hs:813-815), whose
    ``EGenesisWindow`` has the guard of ``ESlotLength`` (``evalExprInEra``'s ``go``,
    Qry.hs:435-439); here it is wrapped as a
    single-expression :class:`Qry`, which is how Haskell callers run it
    (``qryFromExpr``).
    """
    return Qry(
        f"slotToGenesisWindow {slot}",
        lambda era: era.era_params.era_genesis_win if _slot_in_era(era, slot) else None,
    )


def encode_interpreter(interpreter: Interpreter) -> bytes:
    """``Serialise (Interpreter xs)``: the summary's CBOR (Qry.hs:558)."""
    return encode_summary(interpreter.summary)


def decode_interpreter(data: bytes, n_eras: int) -> Interpreter:
    """``Serialise (Interpreter xs)`` decode; see ``decode_summary`` for ``n_eras`` (Qry.hs:558)."""
    return Interpreter(decode_summary(data, n_eras))
