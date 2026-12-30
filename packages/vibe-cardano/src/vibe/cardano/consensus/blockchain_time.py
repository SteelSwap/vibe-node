"""Blockchain time: wall-clock types, ``SystemTime``, ``BlockchainTime`` and its HFC implementation.

Haskell (paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``):

* ``BlockchainTime/API.hs`` — ``BlockchainTime`` (:28-34), ``CurrentSlot`` (:36-46),
  ``knownSlotWatcher`` (:57-77);
* ``BlockchainTime/WallClock/Types.hs`` — ``SystemTime`` (:56-69),
  ``WithArrivalTime`` (:76-82), ``addRelTime``/``diffRelTime`` (:43-47), and the
  re-exports of ``Cardano.Slotting.Time`` (``SystemStart``, ``RelativeTime``,
  ``SlotLength``; vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/Time.hs:61-165);
* ``BlockchainTime/WallClock/HardFork.hs`` — ``HardForkBlockchainTimeArgs``
  (:46-65), ``hardForkBlockchainTime`` (:68-151), ``getCurrentSlot'`` (:158-176);
* ``BlockchainTime/WallClock/Default.hs`` — ``defaultSystemTime`` (:12-21),
  ``waitForSystemStart`` (:23-33);
* ``BlockchainTime/WallClock/Util.hs`` — ``SystemClockMovedBackException`` (:65-71).

Time is exact. ``NominalDiffTime`` (picosecond fixed point in Haskell) is a
``fractions.Fraction`` of seconds here, never a float, so slot ↔ time
arithmetic matches Haskell bit for bit (CPH-6, brief consensus-hfc module 4).

Haskell's ``STM m a`` reads become methods that take an optional
``vibe.core.stm.Transaction``: inside it when given (so a consumer can block
on them in its own transaction, as ``knownSlotWatcher`` does), otherwise a
one-read transaction of their own. ``m a`` actions become ``async`` methods
(the same mapping as the ChainDB/LedgerDB contracts, whose ``cdbChain``
readers take the same optional ``tx``).

Contract module (rework plan §2.2, S3b row): imports only the standard library
and other contract modules at import time; the implementation imports the rest
lazily. Implementation: plan module 3.17, part 3.17a
(m7.3.17a-hardfork-time-library: ``hard_fork_blockchain_time`` and its loop);
part 3.17b (m7.3.17b-hardfork-time-wiring) added ``default_system_time``,
``known_slot_watcher`` and the ``tx`` form of ``get_current_slot``, and wired
them into the node (``vibe.cardano.node.run``, ``vibe.cardano.node.forge_loop``)
in place of the deleted ``slot_arithmetic`` module and ``SlotClock``.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    # Type-only: consensus.hardfork.history imports this module at import time.
    from vibe.cardano.consensus.hardfork.combinator.state import HardForkLedgerConfig
    from vibe.core.resource_registry import ResourceRegistry, Watcher

__haskell_api__ = "Ouroboros.Consensus.BlockchainTime"

# --- Consumed contract types -------------------------------------------------
# Defined once by their owners (plan §2.2): ``ResourceRegistry`` is
# vibe.core.resource_registry's (m7.8.0b); ``LedgerConfig blk`` is the hard fork
# block's (m7.3.12).
type LedgerConfig = HardForkLedgerConfig
type Tracer = Callable[[Any], None]  # trace sink; trace namespaces are NEW (EVID-14)
type Transaction = Any  # vibe.core.stm.Transaction (an STM read's optional tx)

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
    "TraceBlockchainTimeEvent",
    "TraceCurrentSlotUnknown",
    "TraceStartTimeInTheFuture",
    "TraceSystemClockMovedBack",
    "WithArrivalTime",
    "add_rel_time",
    "check_valid_clock_change",
    "default_system_time",
    "diff_rel_time",
    "from_relative_time",
    "get_current_slot_",
    "hard_fork_blockchain_time",
    "known_slot_watcher",
    "map_trace_blockchain_time_event",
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
    (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/Time.hs:121-165);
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
    """``slotLengthToMillisec``: truncating, as Haskell's ``truncate`` (Time.hs:156-165)."""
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
    (.../BlockchainTime/API.hs:28-34). ``getCurrentSlot`` is an ``STM`` read:
    inside ``tx`` when one is given (a consumer's own transaction, which may
    ``retry`` on it), otherwise a transaction of its own; it never blocks.
    """

    def get_current_slot(self, tx: Transaction | None = None) -> CurrentSlot:
        """``getCurrentSlot``: the current slot, or :data:`CURRENT_SLOT_UNKNOWN`."""
        ...


def known_slot_watcher(btime: BlockchainTime, notify: Callable[[int], None]) -> Watcher[int, int]:
    """``knownSlotWatcher``: a watcher that runs ``notify`` on each change of the known slot.

    ``wFingerprint = id``, ``wInitial = Nothing`` (the first known slot is
    notified at once), and the reader ``retry`` s while the slot is
    :data:`CURRENT_SLOT_UNKNOWN`, so ``notify`` is not called until the
    current slot becomes known. Under load a slot may be skipped: ``notify``
    sees the latest slot, not every one.

    Haskell: ``knownSlotWatcher`` (.../BlockchainTime/API.hs:57-77); the
    watcher runs with ``runWatcher`` (``vibe.core.resource_registry``,
    Util/STM.hs:124-151).
    """
    from vibe.core.resource_registry import Watcher
    from vibe.core.stm import RetryTransaction

    def get_current_slot_(tx: Transaction) -> int:
        slot = btime.get_current_slot(tx)
        if isinstance(slot, CurrentSlotUnknown):
            raise RetryTransaction
        return slot

    return Watcher(
        w_fingerprint=lambda slot: slot,
        w_initial=None,
        w_notify=notify,
        w_reader=get_current_slot_,
    )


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
    ``hardForkSummary`` (``hardForkBlockchainTime``'s ``summarize``, HardFork.hs:76-77,
    101-102). ``max_clock_rewind`` is seconds.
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


@dataclass(frozen=True, slots=True)
class TraceStartTimeInTheFuture:
    """The system start is in the future; the clock waits ``delay`` seconds for it.

    Haskell: ``TraceStartTimeInTheFuture SystemStart NominalDiffTime``
    (.../BlockchainTime/WallClock/Util.hs:30-34). Emitted by the
    :class:`SystemTime` implementation's ``system_time_wait``
    (``defaultSystemTime``), not by :func:`hard_fork_blockchain_time`.
    """

    system_start: SystemStart
    delay: Fraction


@dataclass(frozen=True, slots=True)
class TraceCurrentSlotUnknown[T]:
    """The wall clock is past the horizon of the tip's ``Summary`` (normal while syncing).

    Haskell: ``TraceCurrentSlotUnknown t PastHorizonException``
    (.../BlockchainTime/WallClock/Util.hs:35-48), traced by ``getCurrentSlot'``
    (HardFork.hs:166-172) with ``t = RelativeTime``. ``past_horizon`` is the
    ``hardfork.history.PastHorizonException``.
    """

    time: T
    past_horizon: Exception


@dataclass(frozen=True, slots=True)
class TraceSystemClockMovedBack[T]:
    """The clock moved back within ``max_clock_rewind``; the slot is kept, not decreased.

    Haskell: ``TraceSystemClockMovedBack t t`` (.../BlockchainTime/WallClock/Util.hs:49-60),
    traced by ``checkValidClockChange`` (HardFork.hs:125-149) with ``t = RelativeTime``.
    """

    previous_time: T
    new_time: T


type TraceBlockchainTimeEvent[T] = (
    TraceStartTimeInTheFuture | TraceCurrentSlotUnknown[T] | TraceSystemClockMovedBack[T]
)
"""Haskell ``TraceBlockchainTimeEvent t`` (.../BlockchainTime/WallClock/Util.hs:25-61):
``hardForkBlockchainTime`` traces it at ``t = RelativeTime``."""


def map_trace_blockchain_time_event[T, U](
    f: Callable[[T], U], ev: TraceBlockchainTimeEvent[T]
) -> TraceBlockchainTimeEvent[U]:
    """``fmap f`` of a :data:`TraceBlockchainTimeEvent`: ``f`` applied to each of its times.

    Haskell: the derived ``Functor (TraceBlockchainTimeEvent)``
    (.../BlockchainTime/WallClock/Util.hs:59); ``runWith``
    (ouroboros-consensus-diffusion Ouroboros/Consensus/Node.hs:467-481) maps
    ``fromRelativeTime systemStart`` over the events of its
    ``hardForkBlockchainTime`` so that its tracer logs UTC times (the
    ``hfbtTracer`` it passes, lines 558-561 of that file).
    ``TraceStartTimeInTheFuture`` holds no ``t`` and is returned as it is.
    """
    if isinstance(ev, TraceCurrentSlotUnknown):
        return TraceCurrentSlotUnknown(f(ev.time), ev.past_horizon)
    if isinstance(ev, TraceSystemClockMovedBack):
        return TraceSystemClockMovedBack(f(ev.previous_time), f(ev.new_time))
    return ev


# ---------------------------------------------------------------------------
# BlockchainTime.WallClock.Default
# ---------------------------------------------------------------------------


class _DefaultSystemTime:
    """The :class:`SystemTime` of :func:`default_system_time`: the OS clock."""

    __slots__ = ("start", "tracer")

    def __init__(self, start: SystemStart, tracer: Tracer) -> None:
        self.start = start
        self.tracer = tracer

    async def system_time_current(self) -> RelativeTime:
        """``systemTimeCurrent`` (Types.hs:57) as ``defaultSystemTime`` (Default.hs:17-21) sets it.

        The field is set on line 19: ``toRelativeTime start <$> getCurrentTime``.
        """
        return to_relative_time(self.start, datetime.now(UTC))

    async def system_time_wait(self) -> None:
        """``systemTimeWait`` (Types.hs:63) as ``defaultSystemTime`` (Default.hs:17-21) sets it.

        The field is set on line 20: ``waitForSystemStart start tracer``.

        ``waitForSystemStart`` (Default.hs:23-33): when the system start is in
        the future, trace :class:`TraceStartTimeInTheFuture` with the delay
        and sleep for it.
        """
        import asyncio

        now = datetime.now(UTC)
        if self.start.utc > now:
            delay = to_relative_time(SystemStart(now), self.start.utc).seconds
            self.tracer(TraceStartTimeInTheFuture(self.start, delay))
            await asyncio.sleep(_nominal_delay_seconds(delay))


def default_system_time(start: SystemStart, tracer: Tracer) -> SystemTime:
    """``defaultSystemTime``: the wall clock as time since ``start``.

    ``system_time_current`` reads the OS clock (``getCurrentTime``) and
    subtracts the system start; ``system_time_wait`` returns once the clock
    has reached the system start, tracing :class:`TraceStartTimeInTheFuture`
    first when it has to wait. ``tracer`` gets the start-time event (Haskell's
    ``blockchainTimeTracer``, ``TraceBlockchainTimeEvent UTCTime``).

    Haskell: ``defaultSystemTime`` and ``waitForSystemStart``
    (.../BlockchainTime/WallClock/Default.hs:12-33).
    """
    return _DefaultSystemTime(start, tracer)


async def get_current_slot_(
    tracer: Tracer,
    system_time: SystemTime,
    run: Any,
    get_backoff_delay: Callable[[], Awaitable[BackoffDelay]],
) -> tuple[CurrentSlot, RelativeTime, Fraction]:
    """``getCurrentSlot'``: the current slot, the current time and the delay until the next slot.

    ``run`` is a ``hardfork.history.RunWithCachedSummary``. When
    ``wallclockToSlot now`` is past the horizon even after refreshing the
    summary, the slot is :data:`CURRENT_SLOT_UNKNOWN` (traced as
    :class:`TraceCurrentSlotUnknown`) and the delay is the backoff delay;
    otherwise the delay is the time left in the slot.

    Haskell: ``getCurrentSlot'`` (.../BlockchainTime/WallClock/HardFork.hs:158-176).
    """
    from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException, wallclock_to_slot

    now = await system_time.system_time_current()
    try:
        slot, _in_slot, time_left = run.cached_run_query(wallclock_to_slot(now))
    except PastHorizonException as ex:
        # give up for now and back off; see BackoffDelay
        tracer(TraceCurrentSlotUnknown(now, ex))
        delay = await get_backoff_delay()
        return CURRENT_SLOT_UNKNOWN, now, delay.seconds
    return slot, now, time_left


def check_valid_clock_change(
    tracer: Tracer,
    max_clock_rewind: Fraction,
    prev: tuple[CurrentSlot, RelativeTime],
    new: tuple[CurrentSlot, RelativeTime],
) -> CurrentSlot:
    """``checkValidClockChange``: the slot to publish after a tick; the slot never decreases.

    * unknown → known, known → unknown, unknown → unknown: the new value;
    * known ``m`` → known ``n`` with ``m < n``: ``n`` (a skipped slot under load
      is fine);
    * ``m >= n`` and ``prev_time - new_time <= max_clock_rewind``: trace
      :class:`TraceSystemClockMovedBack` and keep ``m``;
    * otherwise raise :class:`SystemClockMovedBackException` (fatal).

    Haskell: the ``where``-bound ``checkValidClockChange`` of
    ``hardForkBlockchainTime`` (.../BlockchainTime/WallClock/HardFork.hs:121-151),
    top level here so that it can be tested on its own.
    """
    prev_slot, prev_time = prev
    new_slot, new_time = new
    if isinstance(prev_slot, CurrentSlotUnknown) or isinstance(new_slot, CurrentSlotUnknown):
        return new_slot
    if prev_slot < new_slot:
        return new_slot
    if diff_rel_time(prev_time, new_time) <= max_clock_rewind:
        tracer(TraceSystemClockMovedBack(prev_time, new_time))
        return prev_slot
    raise SystemClockMovedBackException(prev_slot, new_slot)


def _nominal_delay_seconds(delay: Fraction) -> float:
    """``threadDelay . nominalDelay``: the delay as seconds for ``asyncio.sleep``.

    Only the length of a sleep becomes a float; every slot and time
    computation stays exact. A negative delay sleeps 0, as ``threadDelay``
    of a negative duration returns at once.
    """
    return float(delay) if delay > 0 else 0.0


class _HardForkBlockchainTime:
    """The :class:`BlockchainTime` returned by :func:`hard_fork_blockchain_time`.

    Haskell: ``BlockchainTime { getCurrentSlot = readTVar slotVar }``, as
    ``hardForkBlockchainTime`` returns it
    (.../BlockchainTime/WallClock/HardFork.hs:76-89). ``slot_var`` is a
    ``vibe.core.stm.TVar``; :meth:`get_current_slot` reads it inside the
    caller's transaction when given one.
    """

    __slots__ = ("slot_var",)

    def __init__(self, slot_var: Any) -> None:
        self.slot_var = slot_var

    def get_current_slot(self, tx: Transaction | None = None) -> CurrentSlot:
        if tx is not None:
            return tx.read(self.slot_var)  # type: ignore[no-any-return]
        from vibe.core.stm import atomically

        return atomically(lambda t: t.read(self.slot_var))


async def hard_fork_blockchain_time(args: HardForkBlockchainTimeArgs) -> BlockchainTime:
    """Start the hard-fork-aware clock and return its :class:`BlockchainTime`.

    In Haskell's order: build a ``RunWithCachedSummary`` over
    ``hardForkSummary cfg <$> getLedgerState``, wait for the system start,
    compute the first slot with :func:`get_current_slot_`, then fork a linked
    task that sleeps until the next slot onset (or the backoff delay),
    recomputes the slot, passes it through :func:`check_valid_clock_change`
    and publishes it. Past the safe zone the slot becomes
    :data:`CURRENT_SLOT_UNKNOWN` and the task backs off; the slot never
    decreases (a rewind within ``max_clock_rewind`` keeps the previous slot;
    a larger one raises :class:`SystemClockMovedBackException`, which the
    registry re-raises in its owner).

    ``hardForkSummary`` is the hard fork block's
    (``vibe.cardano.consensus.hardfork.combinator.ledger.hard_fork_summary``),
    the one ``HasHardForkHistory`` instance vibe has (Cardano blocks).
    Haskell's ``forkLinkedThread`` becomes the registry's
    ``fork_linked_task`` on the running event loop, because
    :class:`SystemTime` is asynchronous here.

    Haskell: ``hardForkBlockchainTime``
    (.../BlockchainTime/WallClock/HardFork.hs:68-151).
    """
    import asyncio

    from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
    from vibe.cardano.consensus.hardfork.history.caching import run_with_cached_summary
    from vibe.core.stm import TVar, atomically

    cfg = args.ledger_config
    run = run_with_cached_summary(lambda: hard_fork_summary(cfg, args.get_ledger_state()))
    await args.system_time.system_time_wait()

    first_slot, now, first_delay = await get_current_slot_(
        args.tracer, args.system_time, run, args.backoff_delay
    )
    slot_var = TVar(first_slot)

    async def loop(prev_slot: CurrentSlot, prev_time: RelativeTime, delay: Fraction) -> None:
        while True:
            await asyncio.sleep(_nominal_delay_seconds(delay))
            new_slot, new_time, new_delay = await get_current_slot_(
                args.tracer, args.system_time, run, args.backoff_delay
            )
            published = check_valid_clock_change(
                args.tracer, args.max_clock_rewind, (prev_slot, prev_time), (new_slot, new_time)
            )
            atomically(lambda tx, s=published: tx.write(slot_var, s))
            prev_slot, prev_time, delay = published, new_time, new_delay

    args.registry.fork_linked_task(
        asyncio.get_running_loop(), "hardForkBlockchainTime", loop(first_slot, now, first_delay)
    )
    return _HardForkBlockchainTime(slot_var)
