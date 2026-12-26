"""ChainDB background tasks: copying to the ImmutableDB and the VolatileDB GC schedule.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Background``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs,
cited below as ``Background.hs``). Plan module 6.7, part a (m7.6.7a):

* :func:`copy_to_immutable_db` (``copyToImmutableDB``, :161-227): the oldest
  headers of ``cdbChain`` beyond its volatile suffix (``getCurrentChain``)
  are copied, oldest first, from the VolatileDB to the ImmutableDB and
  removed from the front of ``cdbChain``. The blocks are the selected
  chain's own, so a fork's block at the same height is never copied
  (findings STOR-IV-1, CDB-04, RUN-8). Every exception propagates: a missing
  or corrupt block, or an ImmutableDB that refuses the append, stops the
  thread, and its registry link stops the node, as Haskell's does.
* :func:`copy_to_immutable_db_runner` (``copyToImmutableDBRunner``,
  :258-297) with :class:`LedgerDbTasksTrigger` (:303-319);
* :func:`garbage_collect_blocks` (``garbageCollectBlocks``, :453-458): the
  VolatileDB's GC (blocks with a slot strictly below) and the pruning of
  ``cdbInvalid``;
* the GC schedule (:476-662): :class:`GcSchedule`, :class:`ScheduledGc`,
  :class:`GcParams`, :func:`new_gc_schedule`, :func:`schedule_gc`,
  :func:`compute_time_for_gc`, :func:`round_up_to_interval`,
  :func:`gc_schedule_runner` and :func:`dump_gc_schedule`;
* :func:`launch_copy_and_gc_tasks`: the two ``launch`` lines of
  ``launchBgTasks`` (:117-126) that these runners need, as
  ``forkLinkedThread`` threads of ``cdbRegistry``. The rest of
  ``launchBgTasks`` (``addBlockRunner``, ``ledgerDbTaskWatcher``,
  ``snapshotRunner``) needs chain selection and the LedgerDB snapshot queue
  and is plan module 6.7b's.

Python shape. Haskell's functions are polymorphic in an ``IOLike m``; the GC
schedule's three effects (``getMonotonicTime``, ``threadDelay``,
``atomically``) are an :class:`IOLike` value here, :data:`REAL_IO` in the
node and a simulated clock in the tests, as Haskell's test runs the same
code in io-sim (GcSchedule.hs test, :353-397). ``Time`` and ``DiffTime`` are
integer picoseconds (``DiffTime``'s resolution), so the rounding of
``computeTimeForGC`` is exact. The queue is a ``vibe.core.stm`` ``TVar``
holding a tuple. ``Peras`` GC (``garbageCollectPeras``) is absent: 11.2.4 runs
no Peras.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NoReturn

from vibe.cardano.network.block import ORIGIN, Origin, Point, PointOrOrigin
from vibe.cardano.storage.chain_db.query import get_current_chain
from vibe.cardano.storage.chain_db.types import (
    NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB,
    ChainDbEnv,
    CopiedBlockToImmutableDB,
    InternalChain,
    PerformedGC,
    ScheduledGC,
    TraceCopyToImmutableDBEvent,
    TraceGCEvent,
)
from vibe.cardano.storage.immutable_db.api import BlockComponent, get_tip_slot
from vibe.cardano.storage.volatile_db.api import get_known_block_component
from vibe.core import stm
from vibe.core.stm import TVar

__all__ = [
    "PICOSECONDS_PER_SECOND",
    "REAL_IO",
    "GcParams",
    "GcSchedule",
    "IOLike",
    "LedgerDbTasksTrigger",
    "ScheduledGc",
    "compute_time_for_gc",
    "copy_to_immutable_db",
    "copy_to_immutable_db_runner",
    "copy_and_trigger",
    "dump_gc_schedule",
    "garbage_collect_blocks",
    "gc_schedule_runner",
    "launch_copy_and_gc_tasks",
    "new_gc_schedule",
    "new_ledger_db_tasks_trigger",
    "round_up_to_interval",
    "schedule_gc",
    "seconds_to_diff_time",
    "trigger_ledger_db_tasks",
]

#: ``DiffTime`` has picosecond resolution (``diffTimeToPicoseconds``).
PICOSECONDS_PER_SECOND = 10**12


def seconds_to_diff_time(seconds: int) -> int:
    """``secondsToDiffTime``, as picoseconds."""
    return seconds * PICOSECONDS_PER_SECOND


# ---------------------------------------------------------------------------
# The effects (IOLike m)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IOLike:
    """The three ``IOLike m`` operations the GC schedule uses.

    * ``get_monotonic_time()``: ``getMonotonicTime``, picoseconds;
    * ``thread_delay(d)``: ``threadDelay``, picoseconds (``d <= 0`` returns);
    * ``atomically(f)``: ``atomically`` over a ``vibe.core.stm`` transaction;
      ``f`` may ``retry`` (``vibe.core.stm.check``), which blocks until a
      ``TVar`` it read changes.

    Haskell: the ``IOLike m`` constraint of ``scheduleGC`` and
    ``gcScheduleRunner`` (Background.hs:567-575, :621-627), ``MonadMonotonicTime``,
    ``MonadDelay`` and ``MonadSTM`` (io-classes).
    """

    get_monotonic_time: Callable[[], int]
    thread_delay: Callable[[int], None]
    atomically: Callable[[Callable[[stm.Transaction], Any]], Any]


#: How long one slice of :func:`_real_thread_delay` sleeps, in seconds.
_DELAY_SLICE_S = 0.1


def _real_monotonic_time() -> int:
    return time.monotonic_ns() * 1000


def _real_thread_delay(d: int) -> None:
    """``threadDelay`` for an OS thread: sleep in slices, so that a cancel lands within one.

    A CPython thread cannot be interrupted inside a C ``sleep``, while
    ``threadDelay`` is interruptible; the registry's ``AsyncCancelled``
    lands between slices (the same rule as ``node/resources.py``).
    """
    deadline = time.monotonic_ns() * 1000 + d
    while (left := deadline - time.monotonic_ns() * 1000) > 0:
        time.sleep(min(left / PICOSECONDS_PER_SECOND, _DELAY_SLICE_S))


def _real_atomically(f: Callable[[stm.Transaction], Any]) -> Any:
    return stm.atomically(f, max_retries=stm.BLOCKING)


#: The node's ``IO``.
REAL_IO = IOLike(_real_monotonic_time, _real_thread_delay, _real_atomically)


# ---------------------------------------------------------------------------
# Copying blocks from the VolatileDB to the ImmutableDB (Background.hs:145-227)
# ---------------------------------------------------------------------------


def _header_point(hdr: Any) -> Point:
    f = hdr.get_header_fields()
    return Point(slot=f.slot, hash=f.hash)


def _remove_from_chain(cdb: ChainDbEnv[Any, Any], pt: Point) -> None:
    """Remove the oldest header of ``cdbChain``, which must be at ``pt``.

    The chain may have been extended in the meantime; only this thread
    removes headers from it, so the precondition cannot fail unless the
    caller broke it.

    Haskell: ``removeFromChain`` (Background.hs:214-227).
    """
    with cdb.lock:
        ic = cdb.chain
        if ic.without_time.null() or ic.with_time.null():
            raise AssertionError("header to remove not on the current chain")
        hdr = ic.without_time.to_oldest_first()[0]
        if _header_point(hdr) != pt:
            raise AssertionError("header to remove not on the current chain")
        cdb.write_chain(InternalChain(ic.without_time.split_at(1)[1], ic.with_time.split_at(1)[1]))


def copy_to_immutable_db(cdb: ChainDbEnv[Any, Any]) -> PointOrOrigin | int:
    """Copy the blocks older than the immutable tip to the ImmutableDB; the new ImmutableDB tip slot.

    The headers to copy are those of ``cdbChain`` that are not in
    ``getCurrentChain`` (its volatile suffix), oldest first. Each block is
    read from the VolatileDB with ``GetVerifiedBlock`` (a corrupt block
    raises), appended, and its header removed from the front of
    ``cdbChain``. The VolatileDB keeps the blocks: garbage collection is
    scheduled separately. Returns the ImmutableDB tip slot (``ORIGIN`` or an
    ``int``), for that collection.

    Haskell: ``copyToImmutableDB`` (Background.hs:161-212), under
    ``withWriteAccess cdbImmutableDBLock``.
    """
    with cdb.immutable_db_lock:
        with cdb.lock:
            cur_chain = cdb.chain.without_time
            cur_chain_vol_suffix = get_current_chain(cdb)
            nb_to_copy = max(0, cur_chain.length() - cur_chain_vol_suffix.length())
            to_copy = [
                _header_point(h) for h in cur_chain.take_oldest(nb_to_copy).to_oldest_first()
            ]
        if not to_copy:
            # Only reachable when called by hand (the tests): the runner
            # waits for blocks to copy (Background.hs:183-188).
            cdb.tracer(TraceCopyToImmutableDBEvent(NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB))
        for pt in to_copy:
            # Haskell reads the tip slot here only for ``assert (pointSlot pt
            # >= slotNoAtImmutableDBTip)`` (Background.hs:189-195,
            # ``Control.Exception.assert``), which GHC drops under ``-O``;
            # ``appendBlock`` refuses an append not newer than the tip.
            blk = get_known_block_component(
                cdb.volatile_db, BlockComponent.GET_VERIFIED_BLOCK, pt.hash
            )
            # Only this thread appends, so the tip cannot have moved.
            cdb.immutable_db.append_block(blk)
            # Haskell's own TODO: the ``cdbChain`` invariant is broken
            # between the append and this line.
            _remove_from_chain(cdb, pt)
            cdb.tracer(TraceCopyToImmutableDBEvent(CopiedBlockToImmutableDB(pt)))
        return get_tip_slot(cdb.immutable_db)


# ---------------------------------------------------------------------------
# LedgerDB maintenance trigger (Background.hs:299-319)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LedgerDbTasksTrigger:
    """The ImmutableDB tip slot after the last copy, watched by ``ledgerDbTaskWatcher`` (6.7b).

    Haskell: ``newtype LedgerDbTasksTrigger m = LedgerDbTasksTrigger
    (StrictTVar m (WithOrigin SlotNo))`` (Background.hs:303-306).
    """

    var: TVar


def new_ledger_db_tasks_trigger() -> LedgerDbTasksTrigger:
    """``newLedgerDbTasksTrigger = LedgerDbTasksTrigger <$> newTVarIO Origin`` (Background.hs:308-309)."""
    return LedgerDbTasksTrigger(TVar(ORIGIN))


def trigger_ledger_db_tasks(
    trigger: LedgerDbTasksTrigger, slot: PointOrOrigin | int, io: IOLike = REAL_IO
) -> None:
    """``triggerLedgerDbTasks (LedgerDbTasksTrigger varSt) = atomically . writeTVar varSt`` (Background.hs:311-319)."""
    io.atomically(lambda tx: tx.write(trigger.var, slot))


# ---------------------------------------------------------------------------
# Copy to ImmutableDB runner (Background.hs:229-297)
# ---------------------------------------------------------------------------


def _has_blocks_to_copy(cdb: ChainDbEnv[Any, Any]) -> Callable[[InternalChain[Any]], bool | None]:
    def ready(ic: InternalChain[Any]) -> bool | None:
        # ``check $ AF.length curChain > AF.length curChainVolSuffix``
        return True if ic.without_time.length() > get_current_chain(cdb).length() else None

    return ready


def copy_and_trigger(
    cdb: ChainDbEnv[Any, Any],
    ledger_db_tasks_trigger: LedgerDbTasksTrigger,
    gc_schedule: GcSchedule,
    io: IOLike = REAL_IO,
) -> None:
    """One round of the runner: wait for immutable blocks, copy them, trigger, schedule the GC.

    Haskell: ``copyAndTrigger`` and ``scheduleGC'`` (Background.hs:270-297).
    """
    cdb.wait_chain(_has_blocks_to_copy(cdb))
    gc_slot_no = copy_to_immutable_db(cdb)
    trigger_ledger_db_tasks(ledger_db_tasks_trigger, gc_slot_no, io)
    if isinstance(gc_slot_no, Origin):  # ``scheduleGC' Origin = return ()``
        return
    schedule_gc(
        lambda ev: cdb.tracer(TraceGCEvent(ev)),
        gc_slot_no,
        GcParams(gc_delay=cdb.gc_delay, gc_interval=cdb.gc_interval),
        gc_schedule,
        io,
    )


def copy_to_immutable_db_runner(
    cdb: ChainDbEnv[Any, Any],
    ledger_db_tasks_trigger: LedgerDbTasksTrigger,
    gc_schedule: GcSchedule,
    io: IOLike = REAL_IO,
) -> NoReturn:
    """``forever copyAndTrigger``: copy newly immutable blocks, then trigger the LedgerDB and schedule the GC.

    The copy is synchronous: when it returns the blocks are written (not
    necessarily flushed). No GC state is stored: after a restart the next
    scheduled GC implies every earlier one, since a GC is "everything older
    than slot s".

    Haskell: ``copyToImmutableDBRunner`` (Background.hs:258-297).
    """
    while True:
        copy_and_trigger(cdb, ledger_db_tasks_trigger, gc_schedule, io)


# ---------------------------------------------------------------------------
# Executing garbage collection (Background.hs:437-458)
# ---------------------------------------------------------------------------


def garbage_collect_blocks(cdb: ChainDbEnv[Any, Any], slot_no: int) -> None:
    """GC the VolatileDB below ``slot_no`` and forget invalid blocks older than it.

    The VolatileDB removes blocks with a slot strictly less than ``slot_no``
    (an EBB shares its slot with the block after it). ``cdbInvalid`` keeps the
    entries with a slot ``>= slot_no``, and its fingerprint does not change.
    The blocks to collect must already be in the ImmutableDB if they are on
    the selected chain: the schedule's delay guarantees it.

    Haskell: ``garbageCollectBlocks`` (Background.hs:453-458).
    """
    cdb.volatile_db.garbage_collect(slot_no)
    cdb.modify_invalid(
        lambda m: {h: info for h, info in m.items() if info.invalid_block_slot_no >= slot_no}
    )
    cdb.tracer(TraceGCEvent(PerformedGC(slot_no)))


# ---------------------------------------------------------------------------
# Scheduling garbage collections (Background.hs:472-662)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ScheduledGc:
    """A GC for ``scheduled_gc_slot`` at ``scheduled_gc_time`` (picoseconds).

    Haskell: ``ScheduledGc { scheduledGcTime, scheduledGcSlot }`` (Background.hs:544-550).
    """

    scheduled_gc_time: int
    scheduled_gc_slot: int


@dataclass(frozen=True, slots=True)
class GcParams:
    """How long after a copy to collect (``gcDelay``) and the batching interval (``gcInterval``), in picoseconds.

    Haskell: ``GcParams { gcDelay, gcInterval }`` (Background.hs:555-562).
    """

    gc_delay: int
    gc_interval: int


@dataclass(frozen=True, slots=True)
class GcSchedule:
    """The queue of scheduled GCs: enqueued at the right, dequeued from the left.

    Times are monotonically increasing; consecutive schedules that round to
    the same time are batched into one entry, so the queue holds at most
    ``ceil(gcDelay / gcInterval) + 1`` entries.

    Haskell: ``newtype GcSchedule m = GcSchedule (StrictTVar m (StrictSeq
    ScheduledGc))`` (Background.hs:476-542); a tuple in a ``TVar`` here.
    """

    var_queue: TVar


def new_gc_schedule() -> GcSchedule:
    """``newGcSchedule = GcSchedule <$> newTVarIO Seq.empty`` (Background.hs:564-565)."""
    return GcSchedule(TVar(()))


def round_up_to_interval(interval: int, x: int) -> int:
    """``x`` rounded up to a multiple of ``interval`` (``interval > 0``).

    ``[round_up_to_interval(5, n) for n in range(1, 16)]`` is
    ``[5]*5 + [10]*5 + [15]*5`` and ``round_up_to_interval(5, 0) == 0``.

    Haskell: ``roundUpToInterval`` (Background.hs:603-619), ``divMod``.
    """
    d, m = divmod(x, interval)
    return d * interval if m == 0 else (d + 1) * interval


def compute_time_for_gc(gc_params: GcParams, now: int) -> int:
    """``now + gcDelay`` rounded up to the next ``gcInterval`` (rounding down would GC too early).

    Haskell: ``computeTimeForGC`` (Background.hs:588-601), on
    ``diffTimeToPicoseconds``.
    """
    return round_up_to_interval(gc_params.gc_interval, now + gc_params.gc_delay)


def schedule_gc(
    tracer: Callable[[ScheduledGC], None],
    slot_no: int,
    gc_params: GcParams,
    gc_schedule: GcSchedule,
    io: IOLike = REAL_IO,
) -> None:
    """Schedule a GC for ``slot_no`` at ``compute_time_for_gc(now)``, batching with the last entry.

    If the last entry has the same time, it is replaced by the new one (same
    interval: one GC); otherwise the entry is appended.

    Haskell: ``scheduleGC`` (Background.hs:567-586).
    """
    time_scheduled_for_gc = compute_time_for_gc(gc_params, io.get_monotonic_time())
    new = ScheduledGc(time_scheduled_for_gc, slot_no)

    def modify(tx: stm.Transaction) -> None:
        queue: tuple[ScheduledGc, ...] = tx.read(gc_schedule.var_queue)
        if queue and queue[-1].scheduled_gc_time == time_scheduled_for_gc:
            tx.write(gc_schedule.var_queue, (*queue[:-1], new))  # same interval: batch it
        else:
            tx.write(gc_schedule.var_queue, (*queue, new))  # different interval or empty

    io.atomically(modify)
    tracer(ScheduledGC(slot_no, time_scheduled_for_gc))


def gc_schedule_runner(
    gc_schedule: GcSchedule, run_gc: Callable[[int], None], io: IOLike = REAL_IO
) -> NoReturn:
    """Forever: peek at the head, wait until its time, pop it, run the GC for its slot.

    The slot popped may differ from the one peeked, because of batching.
    The GC runs synchronously.

    Haskell: ``gcScheduleRunner`` (Background.hs:621-655).
    """

    def peek(tx: stm.Transaction) -> int:
        queue: tuple[ScheduledGc, ...] = tx.read(gc_schedule.var_queue)
        stm.check(bool(queue))  # ``Seq.Empty -> retry``
        return queue[0].scheduled_gc_time

    def pop(tx: stm.Transaction) -> int:
        queue: tuple[ScheduledGc, ...] = tx.read(gc_schedule.var_queue)
        if not queue:
            # We peeked and are the only one removing entries.
            raise AssertionError("queue empty after waiting")
        tx.write(gc_schedule.var_queue, queue[1:])
        return queue[0].scheduled_gc_slot

    while True:
        time_scheduled_for_gc = io.atomically(peek)
        current_time = io.get_monotonic_time()
        io.thread_delay(max(0, time_scheduled_for_gc - current_time))
        slot_no = io.atomically(pop)
        run_gc(slot_no)


def dump_gc_schedule(tx: stm.Transaction, gc_schedule: GcSchedule) -> list[ScheduledGc]:
    """The queue's entries, head first, unchanged (for tests).

    Haskell: ``dumpGcSchedule`` (Background.hs:657-662), an ``STM`` action.
    """
    return list(tx.read(gc_schedule.var_queue))


# ---------------------------------------------------------------------------
# Launching the two runners (Background.hs:96-143, the GC and copy lines)
# ---------------------------------------------------------------------------


def launch_copy_and_gc_tasks(
    cdb: ChainDbEnv[Any, Any], io: IOLike = REAL_IO
) -> tuple[LedgerDbTasksTrigger, Callable[[], None]]:
    """Fork the GC schedule runner and the copy runner as linked threads of ``cdbRegistry``.

    Returns the LedgerDB tasks trigger (for ``ledgerDbTaskWatcher``, 6.7b)
    and the action that cancels both threads (part of ``cdbKillBgThreads``).
    A failure in either thread is re-raised in the registry's owner.

    Haskell: the ``gcSchedule`` and ``copyToImmutableDBThread`` lines of
    ``launchBgTasks`` (Background.hs:112-126), ``launch = fmap cancelThread
    .: forkLinkedThread cdbRegistry`` (:142-143). The GC callback is
    ``garbageCollectBlocks`` (``garbageCollectPeras`` is absent: no Peras).
    """
    registry = cdb.registry
    if registry is None:
        raise ValueError("launch_copy_and_gc_tasks needs cdbRegistry")
    trigger = new_ledger_db_tasks_trigger()
    gc_schedule = new_gc_schedule()
    gc_thread = registry.fork_linked_thread(
        "ChainDB.gcBlocksAndPerasScheduleRunner",
        lambda: gc_schedule_runner(
            gc_schedule, lambda slot: garbage_collect_blocks(cdb, slot), io
        ),
    )
    copy_thread = registry.fork_linked_thread(
        "ChainDB.copyToImmutableDBRunner",
        lambda: copy_to_immutable_db_runner(cdb, trigger, gc_schedule, io),
    )

    def kill() -> None:
        gc_thread.cancel_thread()
        copy_thread.cancel_thread()

    return trigger, kill
