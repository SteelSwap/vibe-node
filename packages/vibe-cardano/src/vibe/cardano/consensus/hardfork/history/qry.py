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
valid range includes the era's end bound (Qry.hs:596-604); ``EpochInfo`` is
built from those.

The Peras round queries (``slotToPerasRoundNo`` and friends, Qry.hs:671-765)
are NEW (rework plan §7.2) and not part of this contract.

Contract module (rework plan §2.2, S3b row). Implementation: plan module 3.4
(m7.3.4-hfc-history).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength
from vibe.cardano.consensus.hardfork.history.summary import EraSummary, Summary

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


def run_query_era_indexed[T](qry: Qry[T], summary: Summary) -> tuple[int, T]:
    """``runQueryEraIndexed``: the answer and the index of the era that gave it.

    Raises :class:`PastHorizonException` when no era answers.

    Haskell: ``runQueryEraIndexed`` (Qry.hs:496-519).
    """
    raise NotImplementedError("run_query_era_indexed lands in m7.3.4-hfc-history")


def run_query[T](qry: Qry[T], summary: Summary) -> T:
    """``runQuery``: evaluate ``qry`` in the first era that can answer it.

    Raises :class:`PastHorizonException` when no era answers.

    Haskell: ``runQuery`` (Qry.hs:534-539).
    """
    raise NotImplementedError("run_query lands in m7.3.4-hfc-history")


def mk_interpreter(summary: Summary) -> Interpreter:
    """``mkInterpreter`` (Qry.hs:563-564)."""
    return Interpreter(summary)


def interpret_query[T](interpreter: Interpreter, qry: Qry[T]) -> T:
    """``interpretQuery``: :func:`run_query` against the interpreter's summary (Qry.hs:566-572)."""
    raise NotImplementedError("interpret_query lands in m7.3.4-hfc-history")


def unsafe_extend_safe_zone(interpreter: Interpreter) -> Interpreter:
    """``unsafeExtendSafeZone``: make the last era unbounded (Qry.hs:584-591). Strongly discouraged."""
    raise NotImplementedError("unsafe_extend_safe_zone lands in m7.3.4-hfc-history")


def wallclock_to_slot(t: RelativeTime) -> Qry[tuple[int, Fraction, Fraction]]:
    """``wallclockToSlot``: ``(slot, time spent in the slot, time left in the slot)``.

    Haskell: ``wallclockToSlot`` (Qry.hs:606-617).
    """
    raise NotImplementedError("wallclock_to_slot lands in m7.3.4-hfc-history")


def slot_to_wallclock(slot: int) -> Qry[tuple[RelativeTime, SlotLength]]:
    """``slotToWallclock``: the slot's onset and its length (Qry.hs:622-625)."""
    raise NotImplementedError("slot_to_wallclock lands in m7.3.4-hfc-history")


def slot_to_slot_length(slot: int) -> Qry[SlotLength]:
    """``slotToSlotLength`` (Qry.hs:627-630)."""
    raise NotImplementedError("slot_to_slot_length lands in m7.3.4-hfc-history")


def slot_to_epoch_(slot: int) -> Qry[tuple[int, int]]:
    """``slotToEpoch'``: ``(epoch, slot in epoch)``; answers at the era's end bound (Qry.hs:632-634)."""
    raise NotImplementedError("slot_to_epoch_ lands in m7.3.4-hfc-history")


def slot_to_epoch(slot: int) -> Qry[tuple[int, int, int]]:
    """``slotToEpoch``: ``(epoch, slot in epoch, slots left in epoch)`` (Qry.hs:640-651)."""
    raise NotImplementedError("slot_to_epoch lands in m7.3.4-hfc-history")


def epoch_to_slot_(epoch: int) -> Qry[int]:
    """``epochToSlot'``: first slot of the epoch; answers at the era's end bound (Qry.hs:653-655)."""
    raise NotImplementedError("epoch_to_slot_ lands in m7.3.4-hfc-history")


def epoch_to_slot(epoch: int) -> Qry[tuple[int, int]]:
    """``epochToSlot``: ``(first slot, epoch size)`` (Qry.hs:660-662)."""
    raise NotImplementedError("epoch_to_slot lands in m7.3.4-hfc-history")


def epoch_to_size(epoch: int) -> Qry[int]:
    """``epochToSize``: slots in the epoch (Qry.hs:664-666)."""
    raise NotImplementedError("epoch_to_size lands in m7.3.4-hfc-history")


def slot_to_genesis_window(slot: int) -> Qry[int]:
    """``slotToGenesisWindow``: the era's ``GenesisWindow`` in slots.

    Haskell exposes it as an ``Expr`` (Qry.hs:813-815); here it is wrapped as a
    single-expression :class:`Qry`, which is how Haskell callers run it
    (``qryFromExpr``).
    """
    raise NotImplementedError("slot_to_genesis_window lands in m7.3.4-hfc-history")


def encode_interpreter(interpreter: Interpreter) -> bytes:
    """``Serialise (Interpreter xs)``: the summary's CBOR (Qry.hs:558)."""
    raise NotImplementedError("encode_interpreter lands in m7.3.4-hfc-history")


def decode_interpreter(data: bytes, n_eras: int) -> Interpreter:
    """``Serialise (Interpreter xs)`` decode; see ``decode_summary`` for ``n_eras`` (Qry.hs:558)."""
    raise NotImplementedError("decode_interpreter lands in m7.3.4-hfc-history")
