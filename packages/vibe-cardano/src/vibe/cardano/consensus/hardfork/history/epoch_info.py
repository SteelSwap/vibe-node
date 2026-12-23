"""``EpochInfo``: epoch sizes, first slots and slot times, possibly varying per era.

Every slot ↔ epoch ↔ time conversion in vibe goes through an :class:`EpochInfo`
(no ``slot // epoch_length``; CPH-6, RUN-6). Two implementations exist:

* :func:`summary_to_epoch_info` — the HFC one, built from a ``Summary``; every
  method raises :class:`PastHorizonException` beyond the summary's horizon
  (Haskell's ``EpochInfo (Except PastHorizonException)``);
* :func:`fixed_epoch_info` — one epoch size and slot length for all time
  (Haskell ``fixedEpochInfo``), a real implementation for tests, fakes and the
  interim callers that plan module 3.17 later switches to ``epoch_info_ledger``.

Haskell:

* ``Cardano.Slotting.EpochInfo.API.EpochInfo``
  (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/EpochInfo/API.hs:39-71)
  and ``epochInfoRange`` (:78-85);
* ``Cardano.Slotting.EpochInfo.Impl.fixedEpochInfo``
  (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/EpochInfo/Impl.hs:21-47);
* ``Ouroboros.Consensus.HardFork.History.EpochInfo``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/HardFork/History/EpochInfo.hs): ``summaryToEpochInfo``
  (:22-23), ``interpreterToEpochInfo`` (:26-40), ``dummyEpochInfo`` (:45-53).

The ``EpochInfo`` record's fields ``epochInfoSize_`` … ``epochInfoSlotLength_``
become the methods below. Haskell's monad parameter becomes "may raise
:class:`PastHorizonException`".

The HFC ``EpochInfo`` is implemented by plan module 3.4 (m7.3.4-hfc-history).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NoReturn, Protocol

from vibe.cardano.consensus.blockchain_time import RelativeTime, SlotLength
from vibe.cardano.consensus.hardfork.history.qry import (
    Interpreter,
    epoch_to_size,
    epoch_to_slot_,
    interpret_query,
    mk_interpreter,
    slot_to_epoch_,
    slot_to_slot_length,
    slot_to_wallclock,
)
from vibe.cardano.consensus.hardfork.history.summary import Summary

__haskell_api__ = "Ouroboros.Consensus.HardFork.History.EpochInfo"

__all__ = [
    "DummyEpochInfo",
    "EpochInfo",
    "FixedEpochInfo",
    "InterpreterEpochInfo",
    "dummy_epoch_info",
    "epoch_info_range",
    "fixed_epoch_info",
    "fixed_epoch_info_epoch",
    "fixed_epoch_info_first",
    "interpreter_to_epoch_info",
    "summary_to_epoch_info",
]


class EpochInfo(Protocol):
    """Information about epochs: their sizes, first slots and slot times.

    Each method may raise ``PastHorizonException`` (HFC implementation) when
    the answer lies beyond what the ledger state can know.

    Haskell: ``Cardano.Slotting.EpochInfo.API.EpochInfo``
    (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/EpochInfo/API.hs:39-71).
    """

    def epoch_info_size(self, epoch: int) -> int:
        """``epochInfoSize_``: number of slots in ``epoch``."""
        ...

    def epoch_info_first(self, epoch: int) -> int:
        """``epochInfoFirst_``: first slot of ``epoch``."""
        ...

    def epoch_info_epoch(self, slot: int) -> int:
        """``epochInfoEpoch_``: the epoch containing ``slot``."""
        ...

    def epoch_info_slot_to_relative_time(self, slot: int) -> RelativeTime:
        """``epochInfoSlotToRelativeTime_``: the onset of ``slot`` since system start."""
        ...

    def epoch_info_slot_length(self, slot: int) -> SlotLength:
        """``epochInfoSlotLength_``: the length of ``slot``."""
        ...


def epoch_info_range(ei: EpochInfo, epoch: int) -> tuple[int, int]:
    """``epochInfoRange``: first and last slot of ``epoch`` (API.hs:78-85)."""
    first = ei.epoch_info_first(epoch)
    return first, first + ei.epoch_info_size(epoch) - 1


def fixed_epoch_info_first(epoch_size: int, epoch: int) -> int:
    """``fixedEpochInfoFirst``: ``epoch * size`` (Impl.hs:37-39)."""
    return epoch * epoch_size


def fixed_epoch_info_epoch(epoch_size: int, slot: int) -> int:
    """``fixedEpochInfoEpoch``: ``slot div size`` (Impl.hs:45-47)."""
    return slot // epoch_size


@dataclass(frozen=True, slots=True)
class FixedEpochInfo:
    """The :class:`EpochInfo` of a chain whose epoch size and slot length never change.

    Haskell: ``fixedEpochInfo`` (Cardano/Slotting/EpochInfo/Impl.hs:21-31).
    It never raises ``PastHorizonException``. Like Haskell it does not check
    the epoch size: with size 0, ``epoch_info_epoch`` fails with a division by
    zero, as ``div`` does in ``fixedEpochInfoEpoch``.
    """

    epoch_size: int
    slot_length: SlotLength

    def epoch_info_size(self, epoch: int) -> int:
        """``epochInfoSize_ = \\_ -> return (EpochSize size)``."""
        return self.epoch_size

    def epoch_info_first(self, epoch: int) -> int:
        """``epochInfoFirst_ = fixedEpochInfoFirst``."""
        return fixed_epoch_info_first(self.epoch_size, epoch)

    def epoch_info_epoch(self, slot: int) -> int:
        """``epochInfoEpoch_ = fixedEpochInfoEpoch``."""
        return fixed_epoch_info_epoch(self.epoch_size, slot)

    def epoch_info_slot_to_relative_time(self, slot: int) -> RelativeTime:
        """``RelativeTime (fromIntegral slot * getSlotLength slotLength)``."""
        return RelativeTime(slot * self.slot_length.seconds)

    def epoch_info_slot_length(self, slot: int) -> SlotLength:
        """``const (pure slotLength)``."""
        return self.slot_length


def fixed_epoch_info(epoch_size: int, slot_length: SlotLength) -> FixedEpochInfo:
    """``fixedEpochInfo``: one epoch size and one slot length for all time.

    Haskell: ``Cardano.Slotting.EpochInfo.Impl.fixedEpochInfo``
    (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/EpochInfo/Impl.hs:21-31).
    """
    return FixedEpochInfo(epoch_size, slot_length)


@dataclass(frozen=True, slots=True)
class InterpreterEpochInfo:
    """The HFC :class:`EpochInfo` of one :class:`Interpreter` (a ledger-state snapshot).

    Each method runs one query against the summary and raises
    ``PastHorizonException`` when no era answers.

    Haskell: the record built by ``interpreterToEpochInfo``
    (HardFork/History/EpochInfo.hs:26-40).
    """

    interpreter: Interpreter

    def epoch_info_size(self, epoch: int) -> int:
        """``epochInfoSize_ = interpretQuery' . epochToSize``."""
        return interpret_query(self.interpreter, epoch_to_size(epoch))

    def epoch_info_first(self, epoch: int) -> int:
        """``epochInfoFirst_ = interpretQuery' . epochToSlot'``."""
        return interpret_query(self.interpreter, epoch_to_slot_(epoch))

    def epoch_info_epoch(self, slot: int) -> int:
        """``epochInfoEpoch_ = interpretQuery' . fmap fst . slotToEpoch'``."""
        return interpret_query(self.interpreter, slot_to_epoch_(slot))[0]

    def epoch_info_slot_to_relative_time(self, slot: int) -> RelativeTime:
        """``epochInfoSlotToRelativeTime_ = interpretQuery' . fmap fst . slotToWallclock``."""
        return interpret_query(self.interpreter, slot_to_wallclock(slot))[0]

    def epoch_info_slot_length(self, slot: int) -> SlotLength:
        """``epochInfoSlotLength_ = interpretQuery' . slotToSlotLength``."""
        return interpret_query(self.interpreter, slot_to_slot_length(slot))


def interpreter_to_epoch_info(interpreter: Interpreter) -> EpochInfo:
    """``interpreterToEpochInfo``: an :class:`EpochInfo` that answers with the primed queries.

    ``epoch_info_size`` = ``epochToSize``, ``epoch_info_first`` =
    ``epochToSlot'``, ``epoch_info_epoch`` = ``fst <$> slotToEpoch'``,
    ``epoch_info_slot_to_relative_time`` = ``fst <$> slotToWallclock``,
    ``epoch_info_slot_length`` = ``slotToSlotLength``; each raises
    ``PastHorizonException`` past the horizon.

    Haskell: ``interpreterToEpochInfo`` (HardFork/History/EpochInfo.hs:26-40).
    """
    return InterpreterEpochInfo(interpreter)


def summary_to_epoch_info(summary: Summary) -> EpochInfo:
    """``summaryToEpochInfo = interpreterToEpochInfo . mkInterpreter`` (EpochInfo.hs:22-23).

    A snapshot of one ledger state's knowledge: do not store it.
    """
    return interpreter_to_epoch_info(mk_interpreter(summary))


class DummyEpochInfo:
    """``dummyEpochInfo``: every method fails (a placeholder before a summary exists).

    Haskell: ``dummyEpochInfo`` (EpochInfo.hs:45-53), whose fields call
    ``error "dummyEpochInfo used"``.
    """

    __slots__ = ()

    def _fail(self, _x: int) -> NoReturn:
        raise RuntimeError("dummyEpochInfo used")

    epoch_info_size = _fail
    epoch_info_first = _fail
    epoch_info_epoch = _fail
    epoch_info_slot_to_relative_time = _fail
    epoch_info_slot_length = _fail


def dummy_epoch_info() -> EpochInfo:
    """``dummyEpochInfo``: every method raises (a placeholder before a summary exists).

    Haskell: ``dummyEpochInfo`` (EpochInfo.hs:45-53), which calls ``error``.
    """
    return DummyEpochInfo()  # type: ignore[return-value]
