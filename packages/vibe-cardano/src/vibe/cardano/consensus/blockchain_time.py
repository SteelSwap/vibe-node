"""Blockchain time: wall-clock types, ``SystemTime``, ``BlockchainTime`` and its HFC implementation.

Haskell (paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``):

* ``BlockchainTime/API.hs`` — ``BlockchainTime`` (:28-34), ``CurrentSlot`` (:36-46),
  ``knownSlotWatcher`` (:57-77);
* ``BlockchainTime/WallClock/Types.hs`` — ``SystemTime`` (:56-69),
  ``WithArrivalTime`` (:76-82), ``addRelTime``/``diffRelTime`` (:43-47), and the
  re-exports of ``Cardano.Slotting.Time`` (``SystemStart``, ``RelativeTime``,
  ``SlotLength``; vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/Time.hs:61-166);
* ``BlockchainTime/WallClock/HardFork.hs`` — ``HardForkBlockchainTimeArgs``
  (:46-65), ``hardForkBlockchainTime`` (:68-151), ``getCurrentSlot'`` (:158-176);
* ``BlockchainTime/WallClock/Util.hs`` — ``SystemClockMovedBackException`` (:65-71).

Time is exact. ``NominalDiffTime`` (picosecond fixed point in Haskell) is a
``fractions.Fraction`` of seconds here, never a float, so slot ↔ time
arithmetic matches Haskell bit for bit (CPH-6, brief consensus-hfc module 4).

Haskell's ``STM m a`` reads become plain methods returning a consistent
snapshot; ``m a`` actions become ``async`` methods (the same mapping as the
ChainDB/LedgerDB contracts).

Contract module (rework plan §2.2, S3b row): imports only the standard library
and other contract modules. Implementation: plan module 3.17
(m7.3.17-hardfork-time-wiring), which replaces ``slot_arithmetic.SlotClock``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import Any, Protocol

__haskell_api__ = "Ouroboros.Consensus.BlockchainTime"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2); typing.Any until those merge.
type ResourceRegistry = Any  # vibe.core.resource_registry (m7.8.0b)
type LedgerConfig = Any  # HardForkLedgerConfig (consensus.hardfork.combinator.state)
type Tracer = Callable[[Any], None]  # trace sink; trace namespaces are NEW (EVID-14)

__all__ = [
    "BackoffDelay",
    "BlockchainTime",
    "CurrentSlot",
    "CurrentSlotUnknown",
    "CURRENT_SLOT_UNKNOWN",
    "HardForkBlockchainTimeArgs",
    "RelativeTime",
    "SlotLength",
    "SystemClockMovedBackException",
    "SystemStart",
    "SystemTime",
    "WithArrivalTime",
    "add_rel_time",
    "diff_rel_time",
    "from_relative_time",
    "hard_fork_blockchain_time",
    "slot_length_from_millisec",
    "slot_length_from_sec",
    "slot_length_to_millisec",
    "to_relative_time",
]


# ---------------------------------------------------------------------------
# Cardano.Slotting.Time (re-exported by BlockchainTime.WallClock.Types)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SystemStart:
    """UTC time of slot 0 (the genesis ``systemStart``).

    Haskell: ``Cardano.Slotting.Time.SystemStart``
    (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/Time.hs:61).
    ``utc`` must be timezone-aware UTC.
    """

    utc: datetime

    def __post_init__(self) -> None:
        if self.utc.tzinfo is None or self.utc.utcoffset() != timedelta(0):
            raise ValueError("SystemStart must be an aware UTC datetime")


@dataclass(frozen=True, slots=True, order=True)
class RelativeTime:
    """Seconds since :class:`SystemStart`, exact.

    Haskell: ``Cardano.Slotting.Time.RelativeTime``
    (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/Time.hs:75-89);
    its CBOR is ``nominalDiffTimeToSeconds`` (a ``Pico``), implemented with the
    ``Bound`` codec in plan module 3.4.
    """

    seconds: Fraction


@dataclass(frozen=True, slots=True, order=True)
class SlotLength:
    """Length of a slot in seconds, exact.

    Haskell: ``Cardano.Slotting.Time.SlotLength``
    (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/Time.hs:121-166);
    CBOR is the length in whole milliseconds (``slotLengthToMillisec``).
    """

    seconds: Fraction


def add_rel_time(delta: Fraction, t: RelativeTime) -> RelativeTime:
    """``addRelTime``: shift a relative time by ``delta`` seconds.

    Haskell: ``addRelTime`` = ``addRelativeTime`` (WallClock/Types.hs:43-44;
    Cardano/Slotting/Time.hs:91-92).
    """
    return RelativeTime(t.seconds + delta)


def diff_rel_time(t1: RelativeTime, t2: RelativeTime) -> Fraction:
    """``diffRelTime t1 t2 = t1 - t2`` in seconds.

    Haskell: ``diffRelTime`` = ``diffRelativeTime`` (WallClock/Types.hs:46-47;
    Cardano/Slotting/Time.hs:94-95).
    """
    return t1.seconds - t2.seconds


def to_relative_time(start: SystemStart, utc: datetime) -> RelativeTime:
    """``toRelativeTime``: UTC time → seconds since system start.

    Haskell: ``Cardano.Slotting.Time.toRelativeTime`` (Time.hs:97-100). Exact to
    the microsecond resolution of ``datetime``.
    """
    delta = utc - start.utc
    micros = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    return RelativeTime(Fraction(micros, 1_000_000))


def from_relative_time(start: SystemStart, t: RelativeTime) -> datetime:
    """``fromRelativeTime``: seconds since system start → UTC time.

    Haskell: ``Cardano.Slotting.Time.fromRelativeTime`` (Time.hs:102-103).
    ``datetime`` holds microseconds, so finer fractions are truncated.
    """
    micros = (t.seconds * 1_000_000).__floor__()
    return (start.utc + timedelta(microseconds=micros)).astimezone(UTC)


def slot_length_from_sec(s: int) -> SlotLength:
    """``slotLengthFromSec`` (Cardano/Slotting/Time.hs:139-140)."""
    return SlotLength(Fraction(s))


def slot_length_from_millisec(ms: int) -> SlotLength:
    """``slotLengthFromMillisec`` (Cardano/Slotting/Time.hs:145-154)."""
    return SlotLength(Fraction(ms, 1000))


def slot_length_to_millisec(sl: SlotLength) -> int:
    """``slotLengthToMillisec``: truncating, as Haskell's ``truncate`` (Time.hs:156-166)."""
    return int(sl.seconds * 1000)


# ---------------------------------------------------------------------------
# BlockchainTime.WallClock.Types
# ---------------------------------------------------------------------------


class SystemTime(Protocol):
    """Source of the current time, as a :class:`RelativeTime`.

    Haskell: ``Ouroboros.Consensus.BlockchainTime.WallClock.Types.SystemTime``
    (.../BlockchainTime/WallClock/Types.hs:56-69). ``defaultSystemTime`` reads
    the OS clock and subtracts the system start; tests use
    ``vibe.cardano.testing.fakes.clock.FakeClock``.
    """

    async def system_time_current(self) -> RelativeTime:
        """``systemTimeCurrent``: the current time since system start."""
        ...

    async def system_time_wait(self) -> None:
        """``systemTimeWait``: block until the wall clock reaches the system start."""
        ...


@dataclass(frozen=True, slots=True)
class WithArrivalTime[A]:
    """An object with the time it arrived.

    Haskell: ``WithArrivalTime`` (.../BlockchainTime/WallClock/Types.hs:76-82).
    """

    arrival_time: RelativeTime
    value: A


# ---------------------------------------------------------------------------
# BlockchainTime.API
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CurrentSlotUnknown:
    """The current slot is not known (the ledger tip is too far behind the clock).

    Haskell: ``CurrentSlotUnknown`` (.../BlockchainTime/API.hs:36-46). Happens
    only while syncing: the wall clock is past the safe zone of the tip's
    ``Summary``.
    """


CURRENT_SLOT_UNKNOWN = CurrentSlotUnknown()

type CurrentSlot = int | CurrentSlotUnknown
"""Haskell ``CurrentSlot``: ``CurrentSlot !SlotNo`` is a plain ``int`` slot number."""


class BlockchainTime(Protocol):
    """The node's single global notion of the current slot.

    Haskell: ``Ouroboros.Consensus.BlockchainTime.API.BlockchainTime``
    (.../BlockchainTime/API.hs:28-34). ``getCurrentSlot`` is an ``STM`` read,
    so here it is a plain method that never blocks.
    """

    def get_current_slot(self) -> CurrentSlot:
        """``getCurrentSlot``: the current slot, or :data:`CURRENT_SLOT_UNKNOWN`."""
        ...


# ---------------------------------------------------------------------------
# BlockchainTime.WallClock.HardFork
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BackoffDelay:
    """How long to wait before retrying when the current slot is unknown.

    Haskell: ``newtype BackoffDelay = BackoffDelay NominalDiffTime``
    (.../BlockchainTime/WallClock/HardFork.hs:44); seconds.
    """

    seconds: Fraction


@dataclass(frozen=True, slots=True)
class HardForkBlockchainTimeArgs:
    """Arguments of :func:`hard_fork_blockchain_time`.

    Haskell: ``HardForkBlockchainTimeArgs``
    (.../BlockchainTime/WallClock/HardFork.hs:46-65). ``get_ledger_state`` is
    ``hfbtGetLedgerState :: STM m (LedgerState blk EmptyMK)`` (the tip's HFC
    ledger state); ``ledger_config`` is ``hfbtLedgerConfig`` (for Cardano the
    ``HardForkLedgerConfig``), which the clock passes with that state to
    ``hardForkSummary`` (HardFork.hs:77, 101-102). ``max_clock_rewind`` is seconds.
    """

    backoff_delay: Callable[[], Awaitable[BackoffDelay]]
    get_ledger_state: Callable[[], Any]
    ledger_config: LedgerConfig
    registry: ResourceRegistry
    system_time: SystemTime
    tracer: Tracer
    max_clock_rewind: Fraction


class SystemClockMovedBackException(Exception):
    """The wall clock moved back further than ``max_clock_rewind``; fatal.

    Haskell: ``SystemClockMovedBack !SlotNo !SlotNo``
    (.../BlockchainTime/WallClock/Util.hs:65-71), thrown by
    ``hardForkBlockchainTime``'s ``checkValidClockChange`` (HardFork.hs:121-151).
    """

    def __init__(self, previous_slot: int, new_slot: int) -> None:
        super().__init__(f"SystemClockMovedBack {previous_slot} {new_slot}")
        self.previous_slot = previous_slot
        self.new_slot = new_slot


async def hard_fork_blockchain_time(args: HardForkBlockchainTimeArgs) -> BlockchainTime:
    """Start the hard-fork-aware clock and return its :class:`BlockchainTime`.

    Waits for the system start, computes the first slot with
    ``wallclockToSlot`` against the tip's ``Summary``, and forks a linked
    thread that wakes at each slot onset, recomputes the slot and publishes
    it. Past the safe zone the slot becomes :data:`CURRENT_SLOT_UNKNOWN` and
    the thread backs off; the slot never decreases (a small clock rewind keeps
    the previous slot; a larger one raises
    :class:`SystemClockMovedBackException`).

    Haskell: ``hardForkBlockchainTime`` and ``getCurrentSlot'``
    (.../BlockchainTime/WallClock/HardFork.hs:68-176).
    """
    raise NotImplementedError("hard_fork_blockchain_time lands in m7.3.17-hardfork-time-wiring")
