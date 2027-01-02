"""ChainDB background tasks: the chain-selection runner, copying, the GC schedule, the LedgerDB watcher.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Background``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs,
cited below as ``Background.hs``). Plan module 6.7, parts a, b and c
(m7.6.7a, m7.6.7b, m7.6.7c):

* :func:`launch_bg_tasks` (``launchBgTasks``, :96-143): its five threads as
  ``forkLinkedThread`` threads of ``cdbRegistry``, in Haskell order, and
  ``cdbKillBgThreads``;
* :func:`snapshot_runner` (``snapshotRunner``, :347-400) with
  :func:`mk_random_snapshot_delay` (``mkRandomSnapshotDelay``, :422-435),
  serving the LedgerDB's ``SnapshotRequestQueue`` (m7.6.4d), and
  :func:`try_serve_snapshot_request_now` (``tryServeSnapshotRequestNow``,
  :402-420), which ``Internal``'s ``intTryTakeSnapshot`` uses;
* :func:`add_block_runner` (``addBlockRunner``, :668-722): the
  chain-selection loop, under the chain-selection fuse;
* :func:`copy_to_immutable_db` (``copyToImmutableDB``, :161-227): the oldest
  headers of ``cdbChain`` beyond its volatile suffix (``getCurrentChain``)
  are copied, oldest first, from the VolatileDB to the ImmutableDB and
  removed from the front of ``cdbChain``. The blocks are the selected
  chain's own, so a fork's block at the same height is never copied
  (findings STOR-IV-1, CDB-04, RUN-8). Every exception propagates: a missing
  or corrupt block, or an ImmutableDB that refuses the append, stops the
  thread, and its registry link stops the node, as Haskell's does;
* :func:`copy_to_immutable_db_runner` (``copyToImmutableDBRunner``,
  :258-297) with :class:`LedgerDbTasksTrigger` (:303-319) and
  :func:`ledger_db_task_watcher` (``ledgerDbTaskWatcher``, :321-341);
* :func:`garbage_collect_blocks` (``garbageCollectBlocks``, :453-458): the
  VolatileDB's GC (blocks with a slot strictly below) and the pruning of
  ``cdbInvalid``;
* the GC schedule (:476-662): :class:`GcSchedule`, :class:`ScheduledGc`,
  :class:`GcParams`, :func:`new_gc_schedule`, :func:`schedule_gc`,
  :func:`compute_time_for_gc`, :func:`round_up_to_interval`,
  :func:`gc_schedule_runner` and :func:`dump_gc_schedule`.

None of these takes ``cdbChainSelLock``: the copy, the VolatileDB GC and the
LedgerDB GC run concurrently with chain selection, as in Haskell. The copy's
``cdbChain`` writes and chain selection's ``switchTo`` are each one section
under the ``cdbChain`` lock (the followers' lock), so neither undoes the
other.

Python shape. Haskell's functions are polymorphic in an ``IOLike m``; the GC
schedule's three effects (``getMonotonicTime``, ``threadDelay``,
``atomically``) are an :class:`IOLike` value here, :data:`REAL_IO` in the
node and a simulated clock in the tests, as Haskell's test runs the same
code in io-sim (GcSchedule.hs test, :353-397). ``Time`` and ``DiffTime`` are
integer picoseconds (``DiffTime``'s resolution), so the rounding of
``computeTimeForGC`` is exact. The queue is a ``vibe.core.stm`` ``TVar``
holding a tuple. ``chainSelSync`` is a coroutine (a punishment may be
enacted), so :func:`add_block_runner`'s thread owns one ``asyncio.Runner``
and runs each block's chain selection on it. ``Peras`` GC
(``garbageCollectPeras``) is absent: 11.2.4 runs no Peras.
"""

# Haskell counterpart: Ouroboros.Consensus.Storage.ChainDB.Impl.Background.
# An implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, NoReturn

from vibe.cardano.consensus.block.real_point import block_real_point
from vibe.cardano.consensus.util.fuse import Fuse, with_fuse
from vibe.cardano.network.block import ORIGIN, Origin, Point, PointOrOrigin
from vibe.cardano.network.blockfetch.consensus_interface import WithFingerprint
from vibe.cardano.storage.chain_db.api import FailedToAddBlock
from vibe.cardano.storage.chain_db.chain_sel import chain_sel_sync
from vibe.cardano.storage.chain_db.chain_sel_types import (
    AddBlockTraceEvent,
    ChainSelMessage,
    ChainSelReprocessLoEBlocks,
    ChainSelStarvationTraceEvent,
    InternalChain,
    PoppedBlockFromQueue,
    PoppedReprocessLoEBlocksFromQueue,
    PoppingFromQueue,
    close_chain_sel_queue,
    get_chain_sel_message,
    processed_chain_sel_message,
)
from vibe.cardano.storage.chain_db.query import get_current_chain
from vibe.cardano.storage.chain_db.types import (
    NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB,
    ChainDbEnv,
    CopiedBlockToImmutableDB,
    PerformedGC,
    ScheduledGC,
    TraceCopyToImmutableDBEvent,
    TraceGCEvent,
    TraceLedgerDBEvent,
)
from vibe.cardano.storage.immutable_db.api import BlockComponent, get_tip_slot
from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent
from vibe.cardano.storage.ledger_db.snapshot_policy import (
    SnapshotDelayRange,
    SnapshotRequest,
    SnapshotRequestDelayed,
    try_with_snapshot_request,
    with_snapshot_request,
)
from vibe.cardano.storage.volatile_db.api import get_known_block_component
from vibe.core import stm
from vibe.core.resource_registry import (
    ExitCaseException,
    ExitCaseSuccess,
    Watcher,
    fork_linked_watcher,
    general_bracket,
    masked,
)
from vibe.core.stm import TVar

__all__ = [
    "PICOSECONDS_PER_SECOND",
    "REAL_IO",
    "GcParams",
    "GcSchedule",
    "IOLike",
    "LedgerDbTasksTrigger",
    "add_block_runner",
    "ScheduledGc",
    "compute_time_for_gc",
    "copy_to_immutable_db",
    "copy_to_immutable_db_runner",
    "copy_and_trigger",
    "dump_gc_schedule",
    "garbage_collect_blocks",
    "gc_schedule_runner",
    "launch_bg_tasks",
    "ledger_db_task_watcher",
    "mk_random_snapshot_delay",
    "new_gc_schedule",
    "new_ledger_db_tasks_trigger",
    "round_up_to_interval",
    "schedule_gc",
    "seconds_to_diff_time",
    "snapshot_runner",
    "trigger_ledger_db_tasks",
    "try_serve_snapshot_request_now",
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
    cvar = cdb.cdb_chain
    with cvar.lock:
        ic = cvar.read()
        if ic.ic_without_time.null() or ic.ic_with_time.null():
            raise AssertionError("header to remove not on the current chain")
        hdr = ic.ic_without_time.to_oldest_first()[0]
        if _header_point(hdr) != pt:
            raise AssertionError("header to remove not on the current chain")
        cvar.write(
            InternalChain(ic.ic_without_time.split_at(1)[1], ic.ic_with_time.split_at(1)[1])
        )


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
    with cdb.cdb_immutable_db_lock:
        with cdb.cdb_chain.lock:
            cur_chain = cdb.cdb_chain.read().ic_without_time
            cur_chain_vol_suffix = get_current_chain(cdb)
            nb_to_copy = max(0, cur_chain.length() - cur_chain_vol_suffix.length())
            to_copy = [
                _header_point(h) for h in cur_chain.take_oldest(nb_to_copy).to_oldest_first()
            ]
        if not to_copy:
            # Only reachable when called by hand (the tests): the runner
            # waits for blocks to copy (Background.hs:183-188).
            cdb.cdb_tracer(TraceCopyToImmutableDBEvent(NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB))
        for pt in to_copy:
            # ``slotNoAtImmutableDBTip <- atomically $ ImmutableDB.getTipSlot``
            # (Background.hs:194 at 88ae3dbc) is a statement of its own: only the
            # ``assert (pointSlot pt >= slotNoAtImmutableDBTip)`` after it
            # (:195, ``Control.Exception.assert``) is dropped under ``-O``. The read
            # stays, so a closed ImmutableDB fails here with ``ClosedDBError``, as
            # in Haskell, before the VolatileDB is read (M7.6.9g).
            get_tip_slot(cdb.cdb_immutable_db)
            blk = get_known_block_component(
                cdb.cdb_volatile_db, BlockComponent.GET_VERIFIED_BLOCK, pt.hash
            )
            # Only this thread appends, so the tip cannot have moved.
            cdb.cdb_immutable_db.append_block(blk)
            # Haskell's own TODO: the ``cdbChain`` invariant is broken
            # between the append and this line.
            _remove_from_chain(cdb, pt)
            cdb.cdb_tracer(TraceCopyToImmutableDBEvent(CopiedBlockToImmutableDB(pt)))
        return get_tip_slot(cdb.cdb_immutable_db)


# ---------------------------------------------------------------------------
# LedgerDB maintenance trigger (Background.hs:299-319)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LedgerDbTasksTrigger:
    """The ImmutableDB tip slot after the last copy, watched by :func:`ledger_db_task_watcher`.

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
        return True if ic.ic_without_time.length() > get_current_chain(cdb).length() else None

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
    cdb.cdb_chain.wait(_has_blocks_to_copy(cdb))
    gc_slot_no = copy_to_immutable_db(cdb)
    trigger_ledger_db_tasks(ledger_db_tasks_trigger, gc_slot_no, io)
    if isinstance(gc_slot_no, Origin):  # ``scheduleGC' Origin = return ()``
        return
    schedule_gc(
        lambda ev: cdb.cdb_tracer(TraceGCEvent(ev)),
        gc_slot_no,
        GcParams(gc_delay=cdb.cdb_gc_delay, gc_interval=cdb.cdb_gc_interval),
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
# Writing LedgerDB snapshots (Background.hs:343-435)
# ---------------------------------------------------------------------------


def mk_random_snapshot_delay(cdb: ChainDbEnv[Any, Any], sdr: SnapshotDelayRange) -> int:
    """Draw the delay before writing a requested snapshot: whole seconds in the range, both ends included.

    The bounds are floored to whole seconds and the draw is uniform between
    them (``uniformR (floor minimumDelay, floor maximumDelay)``, an
    ``Integer`` then ``fromInteger`` to a ``DiffTime``, so whole seconds).
    ``cdbSnapshotDelayRNG`` holds a ``random.Random`` (vibe's stand-in for
    ``StdGen``; see docs/specs/gaps/storage.md, "the snapshot delay is drawn
    with Python's ``random.Random``"); the snapshot runner is its one user,
    so the draw needs no transaction. A range whose minimum exceeds its
    maximum, which ``sanityCheckSnapshotPolicyArgs`` reports as
    ``SnapshotDelayRangeInverted`` ("sampled from an inverted range",
    Block/SupportsSanityCheck.hs:81-89), is sampled between its two ends.

    Haskell: ``mkRandomSnapshotDelay`` (Background.hs:422-435), ``stateTVar
    cdbSnapshotDelayRNG randomSnapshotDelay``.
    """
    lo = math.floor(sdr.minimum_delay)
    hi = math.floor(sdr.maximum_delay)
    rng = cdb.cdb_snapshot_delay_rng.read()
    if rng is None:
        # ``cdbsSnapshotDelayRNG = noDefault`` (Args.hs:137): Haskell cannot
        # open a ChainDB without one; vibe's argument record defaults to None,
        # which ``open_db_internal`` and ``launch_bg_tasks`` refuse up front.
        raise ValueError("cdbsSnapshotDelayRNG has no default: pass a random.Random")
    return rng.randint(min(lo, hi), max(lo, hi))  # type: ignore[no-any-return]


def snapshot_runner(cdb: ChainDbEnv[Any, Any], io: IOLike = REAL_IO) -> NoReturn:
    """Serve the LedgerDB's snapshot requests one at a time, forever.

    Parked on the LedgerDB's ``SnapshotRequestQueue`` until a request is
    there (``withSnapshotRequest``, which keeps the queue occupied until the
    request is served or the serving raises). Serving one: copy the immutable
    blocks to the ImmutableDB first (the LedgerDB assumes every snapshot is
    of an immutable block), ask ``cdbDelaySnapshots`` whether to delay
    (asked for every request; it may block), draw the delay
    (:func:`mk_random_snapshot_delay` over the queue's delay range, read
    once), trace ``SnapshotRequestDelayed`` with the request's time, the
    delay and its slots, wait the delay out (``threadDelay``), then run the
    request's ``writeSnapshots`` (write, close the handles, record the time,
    trim, trace ``SnapshotRequestCompleted``).

    A cancel (``closeDB``'s ``cdbKillBgThreads``) ends the runner wherever it
    is: waiting for a request, nothing is taken; during the copy, the delay
    or the write, the request is abandoned unwritten (its duplicated handles
    are not closed, as in Haskell's ``write``) and ``withSnapshotRequest``'s
    ``finally`` frees the queue. A request still pending in the queue stays
    there: nothing drains it.

    ``io.thread_delay`` takes picoseconds; the delay is whole seconds
    (``DiffTime``), the unit of ``SnapshotRequestDelayed``.

    Haskell: ``snapshotRunner`` (Background.hs:347-400).
    """
    queue = cdb.cdb_ledger_db.snapshot_request_queue
    # ``delayRange = LedgerDB.snapshotQueueDelayRange queue``: fixed by the
    # policy the LedgerDB was opened with, so read once.
    delay_range = queue.delay_range

    def serve(req: SnapshotRequest) -> None:
        copy_to_immutable_db(cdb)  # ``void $ copyToImmutableDB cdb``
        delay = mk_random_snapshot_delay(cdb, delay_range) if cdb.cdb_delay_snapshots() else 0
        cdb.cdb_tracer(
            TraceLedgerDBEvent(
                LedgerDBSnapshotEvent(SnapshotRequestDelayed(req.requested_at, delay, req.slots))
            )
        )
        io.thread_delay(seconds_to_diff_time(delay))
        req.write_snapshots()

    while True:
        with_snapshot_request(queue, serve)


def try_serve_snapshot_request_now(cdb: ChainDbEnv[Any, Any]) -> None:
    """Serve the queued snapshot request, if any, at once: no copy, no delay; return when there is none.

    For ``Internal``'s ``intTryTakeSnapshot``: the q-s-m tests run without a
    snapshot runner, whose requests would otherwise stay unserved.

    Haskell: ``tryServeSnapshotRequestNow`` (Background.hs:402-420),
    ``tryWithSnapshotRequest (snapshotRequestQueue cdbLedgerDB) writeSnapshots``.
    """
    try_with_snapshot_request(
        cdb.cdb_ledger_db.snapshot_request_queue, lambda req: req.write_snapshots()
    )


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
    cdb.cdb_volatile_db.garbage_collect(slot_no)
    # ``modifyTVar cdbInvalid (fmap (Map.filter ((>= slotNo) . invalidBlockSlotNo)))``:
    # ``fmap`` keeps the fingerprint.
    cdb.cdb_invalid.modify(
        lambda w: WithFingerprint(
            {
                h: info
                for h, info in w.forget_fingerprint.items()
                if info.invalid_block_slot_no >= slot_no
            },
            w.get_fingerprint,
        )
    )
    cdb.cdb_tracer(TraceGCEvent(PerformedGC(slot_no)))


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
# The LedgerDB maintenance watcher (Background.hs:321-341)
# ---------------------------------------------------------------------------


def ledger_db_task_watcher(
    cdb: ChainDbEnv[Any, Any], trigger: LedgerDbTasksTrigger
) -> Watcher[int, int]:
    """Run the LedgerDB's maintenance whenever the trigger's slot changes.

    The reader blocks until the trigger is not ``Origin``
    (``blockUntilJust``); each new slot asks the LedgerDB for a snapshot
    (``tryTakeSnapshot``, which only hands a request to the snapshot runner)
    and then garbage-collects its states older than the slot.

    ``w_initial`` is ``None`` (Haskell's ``Nothing``): the first read waits
    without bound for a slot and notifies it (``runWatcher``, STM.hs:132-136).

    Haskell: ``ledgerDbTaskWatcher`` (Background.hs:321-341), ``wFingerprint = id``.
    """
    ldb = cdb.cdb_ledger_db

    def reader(tx: stm.Transaction) -> int:
        slot = tx.read(trigger.var)
        if isinstance(slot, Origin):
            raise stm.RetryTransaction  # ``blockUntilJust`` of ``withOriginToMaybe``
        return slot  # type: ignore[no-any-return]

    def notify(slot_no: int) -> None:
        ldb.try_take_snapshot()
        ldb.garbage_collect(slot_no)

    return Watcher(
        w_fingerprint=lambda slot: slot, w_initial=None, w_notify=notify, w_reader=reader
    )


# ---------------------------------------------------------------------------
# Adding blocks to the ChainDB (Background.hs:664-722)
# ---------------------------------------------------------------------------


def add_block_runner(fuse: Fuse, cdb: ChainDbEnv[Any, Any]) -> NoReturn:
    """Forever: take the oldest queued message and run chain selection for it, under ``fuse``.

    Each round traces ``PoppingFromQueue``, then, with full load on the fuse
    (a second runner on the same fuse raises ``FuseBlownException``), takes
    a message (``getChainSelMessage``, tracing the starvation), traces
    ``PoppedBlockFromQueue`` (``PoppedReprocessLoEBlocksFromQueue`` for a
    reprocessing of LoE-postponed blocks) and runs ``chainSelSync`` and
    ``processedChainSelMessage`` for it. If that raises, or the thread is
    cancelled meanwhile, a block's ``varBlockWrittenToDisk`` gets ``False``
    and its ``varBlockProcessed`` ``FailedToAddBlock "Failed to add block
    synchronously"`` (a reprocess message's ``varProcessed`` gets ``()``),
    unless already filled; the queue is closed (every queued message's
    promise is delivered) and the exception is re-raised; the fuse then stays
    blown (``withFuse``'s WARNING).

    The message is taken masked (``bracketOnError``'s acquire); the wait for
    one stays interruptible (an STM ``retry``), so a cancel while the queue
    is empty ends the runner with nothing taken and nothing closed.

    Python shape: the body of a thread (``cdbRegistry``'s linked thread in
    :func:`launch_bg_tasks`). The thread owns one ``asyncio.Runner`` and runs
    each ``chain_sel_sync`` coroutine on it; promise variables wake their
    waiters on any loop.

    Haskell: ``addBlockRunner`` (Background.hs:668-722), its ``bracketOnError``
    inside ``withFuse``.
    """
    queue = cdb.cdb_chain_sel_queue

    def trace(ev: Any) -> None:
        cdb.cdb_tracer(AddBlockTraceEvent(ev))

    def starvation_tracer(ev: Any) -> None:
        cdb.cdb_tracer(ChainSelStarvationTraceEvent(ev))

    runner = asyncio.Runner()
    try:
        # The loop is built and closed masked: a cancel landing inside either
        # would leave a half-built loop for the garbage collector.
        with masked():
            runner.get_loop()

        def acquire() -> ChainSelMessage:
            return get_chain_sel_message(starvation_tracer, cdb.cdb_chain_sel_starvation, queue)

        def release(
            msg: ChainSelMessage, exit_case: ExitCaseSuccess[None] | ExitCaseException
        ) -> None:
            if isinstance(exit_case, ExitCaseSuccess):
                return  # ``bracketOnError``: nothing to release on success
            if isinstance(msg, ChainSelReprocessLoEBlocks):
                msg.var_processed.try_put(None)
            else:
                bta = msg.block_to_add
                bta.var_block_written_to_disk.try_put(False)
                bta.var_block_processed.try_put(
                    FailedToAddBlock("Failed to add block synchronously")
                )
            close_chain_sel_queue(queue)

        def use(msg: ChainSelMessage) -> None:
            if isinstance(msg, ChainSelReprocessLoEBlocks):
                trace(PoppedReprocessLoEBlocksFromQueue())
            else:
                trace(PoppedBlockFromQueue(block_real_point(msg.block_to_add.block_to_add)))
            runner.run(chain_sel_sync(cdb, msg))
            processed_chain_sel_message(queue, msg)

        while True:
            trace(PoppingFromQueue())
            with_fuse(fuse, lambda: general_bracket(acquire, release, use))
    finally:
        with masked():
            runner.close()


# ---------------------------------------------------------------------------
# Launching the background threads (Background.hs:96-143)
# ---------------------------------------------------------------------------


def launch_bg_tasks(cdb: ChainDbEnv[Any, Any], io: IOLike = REAL_IO) -> None:
    """Fork the ChainDB's background threads as linked threads of ``cdbRegistry``.

    In Haskell order: ``ChainDB.addBlockRunner`` (on ``cdbChainSelFuse``),
    ``ChainDB.ledgerDbTaskWatcher`` (a linked watcher of the LedgerDB tasks
    trigger), ``ChainDB.gcBlocksAndPerasScheduleRunner`` (the GC schedule,
    collecting with ``garbageCollectBlocks``),
    ``ChainDB.copyToImmutableDBRunner`` and ``ChainDB.snapshotRunner``; then
    ``cdbKillBgThreads`` becomes the action that cancels them in that order
    (each ``cancelThread`` waits for its thread to end). vibe-only: when the
    LedgerDB's backend has a job of its own (``backend_maintenance``, the sqlite
    store's maintenance loop), it is forked after the watcher as
    ``LedgerDB.storeMaintenance`` and cancelled after it. A failure in any of
    them is re-raised in the registry's owner (``forkLinkedThread``).

    Haskell: ``launchBgTasks`` (Background.hs:96-143), ``launch = fmap
    cancelThread .: forkLinkedThread cdbRegistry``. ``garbageCollectPeras``
    is absent (no Peras).
    """
    registry = cdb.cdb_registry
    if registry is None:
        raise ValueError("launchBgTasks needs cdbRegistry")
    if cdb.cdb_snapshot_delay_rng.read() is None:
        # ``cdbsSnapshotDelayRNG = noDefault`` (Args.hs:137): Haskell's
        # ``openDB`` does not type-check without one. Refuse before any
        # thread is forked, not at the snapshot runner's first delayed request.
        raise ValueError("launchBgTasks needs cdbsSnapshotDelayRNG (a random.Random)")

    def launch(label: str, body: Callable[[], Any]) -> Callable[[], None]:
        return registry.fork_linked_thread(label, body).cancel_thread  # type: ignore[no-any-return]

    add_block_thread = launch(
        "ChainDB.addBlockRunner", lambda: add_block_runner(cdb.cdb_chain_sel_fuse, cdb)
    )
    ledger_db_tasks_trigger = new_ledger_db_tasks_trigger()
    ledger_db_maintenance_thread = fork_linked_watcher(
        registry,
        "ChainDB.ledgerDbTaskWatcher",
        ledger_db_task_watcher(cdb, ledger_db_tasks_trigger),
    )
    # vibe-only: the LedgerDB backend's own job (the sqlite store's ``run_maintenance``:
    # the WAL folds and the reap of retired groups, VNODE-780), a linked thread of
    # ``cdbRegistry`` like the watcher whose work it finishes, cancelled with it, so
    # ``closeDB`` stops it before the LedgerDB releases the store. None in memory.
    # ``backend_maintenance`` is the V2 LedgerDB's own method, not a field of Haskell's
    # ``LedgerDB`` record (API.hs:290-353), so the contract type leaves it out and a
    # LedgerDB without it has no job.
    backend = getattr(cdb.cdb_ledger_db, "backend_maintenance", None)
    store_body = None if backend is None else backend()
    store_maintenance_thread = (
        None if store_body is None else launch("LedgerDB.storeMaintenance", store_body)
    )
    gc_schedule = new_gc_schedule()
    gc_thread = launch(
        "ChainDB.gcBlocksAndPerasScheduleRunner",
        lambda: gc_schedule_runner(
            gc_schedule, lambda slot: garbage_collect_blocks(cdb, slot), io
        ),
    )
    copy_to_immutable_db_thread = launch(
        "ChainDB.copyToImmutableDBRunner",
        lambda: copy_to_immutable_db_runner(cdb, ledger_db_tasks_trigger, gc_schedule, io),
    )
    snapshot_thread = launch("ChainDB.snapshotRunner", lambda: snapshot_runner(cdb, io))

    def kill_bg_threads() -> None:
        add_block_thread()
        ledger_db_maintenance_thread.cancel_thread()
        if store_maintenance_thread is not None:
            store_maintenance_thread()
        gc_thread()
        copy_to_immutable_db_thread()
        snapshot_thread()

    cdb.cdb_kill_bg_threads.write(kill_bg_threads)
