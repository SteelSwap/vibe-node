"""``StateStore``: one SQLite file holding the anchor of the large ledger-state maps.

Decision A3 (VNODE-18, Elder 2026-12-22): the account maps (accounts, instant stake,
the DReps, the Shelley-era pointer maps) and the pools' and DReps' delegator sets live
in stdlib ``sqlite3``. The records of ``NewEpochState`` keep their Haskell shape and
CBOR; only the containers behind their ``StateMap``/``StateSet`` fields change.

* **Anchor and diffs.** SQLite holds one version, the anchor (the last flushed one).
  Every newer version is an in-memory diff (``changelog``). ``flush`` writes the
  cumulative diff up to a chosen version in ONE transaction and makes it the anchor;
  versions older than that become unreadable (``StaleVersionError``). That is the
  removed LedgerDB V1's behaviour, not V2's (a V2 forker keeps its duplicated handle
  readable). Decision 1 (2026-12-22) pins versions per forker the V2 way; M7.6.3's
  pinned read views remove ``StaleVersionError``, building on this load/anchor/flush.
  The LedgerDB decides what to flush (the immutable tip: a version k blocks back).
* **Crash safety (criterion 8).** WAL journal, ``synchronous=FULL``: a flush commits
  atomically and is durable once ``flush`` returns, so the store is always exactly one
  flushed version, tagged with the caller's ``label`` (the LedgerDB's point). A crash
  mid-flush leaves the previous version and label. Flushes are batched (how often
  is S6's choice; the removed V1 flushed every 100 immutable blocks, ``V1/Args.hs:26-30``
  at ouroboros-consensus@48e3c4c0d4^; V2 has no flush, it prunes whole states), so the fsync per commit costs nothing measurable; ``NORMAL`` would make a committed
  flush undone by power loss, and the store would then disagree with a LedgerDB
  snapshot written after it.
* **Loading.** A ``NewEpochState`` decoded with a store streams the big maps into it
  (``load_map``/``load_set``); no full map is built in memory. A *fresh* load (the
  whole state, ``loading(body, fresh=True)``) is written to a staging file next to the store
  (``<store>.loading``: no journal, no fsync, a commit every ``LOAD_CHUNK_ROWS`` rows,
  so neither a WAL nor SQLite's dirty pages grow with the state). Only after the whole
  input decoded is the staging file fsynced, renamed over the store and the directory
  fsynced. A crash at any point leaves either the old store (and a staging file that
  ``StateStore`` deletes when it opens) or the new one; a decode error deletes the
  staging file and leaves the old store untouched. A failure after the rename (the
  directory fsync) raises ``FsError``, as an fs-api operation would; every failure
  before it keeps the old store and goes up as it was raised (``OSError``,
  ``sqlite3.Error``, or ``RuntimeError`` when the old WAL cannot be folded back).
* **Reads.** A point read looks up the diffs and reads the writer connection under one
  hold of the store lock, so a flush on another thread cannot move the anchor between
  the two. Scans (``scan``) run on their own read connection in a read transaction, so
  a scan sees one snapshot even if a flush commits meanwhile (WAL readers do not block
  the writer). A scan of the DReps checks, row by row, that the delegator rows its
  ``DRepState`` views will read were not rewritten since the scan began; if they were,
  it raises ``StaleVersionError`` instead of yielding a newer version's set.
  ``scan`` holds ONE read transaction for the whole scan, until it is exhausted or
  dropped. That is not exempt from #209's rule that no read transaction outlives one
  call: every full iteration of a map or set view goes through it (``views``:
  ``ordered_items``, ``ordered`` and the iterators built on them), and so does the
  ledger CBOR encoder (``encode_map`` and ``encode_set`` in ``binary/encoder.py`` stream a
  ``StateMap``/``StateSet`` in ``Ord`` through those methods). VNODE-597 (pinned, paged
  reads: one short read transaction per batch, with pre-images) converts them. The
  frozen groups' streams (``snapshots._scan``) also hold one transaction per stream;
  their tables never change, so they can page by key. Only two readers keep one
  transaction by design, each bounded by one epoch-boundary computation: the
  active-stake pass (``ledger._active_stake``) and the SNAP aggregation's parallel
  readers (``snapshots._read_parallel``).

* **Frozen table groups (M7.4.4c).** A stake snapshot (mark/set/go) or a DRep pulser
  input is immutable once built, so it is not a diff over the anchor: it is a *group* of
  physical tables (``g<gid>_<name>``) written once, in one transaction, and registered in
  ``frozen_groups``. A ledger-state version refers to its groups through
  ``snapshots.FrozenGroup`` handles; "rotating" mark → set → go is the next version
  pointing at the same groups in other positions (the rename lives in the version's
  mapping, not in the schema), so a rollback across an epoch boundary still finds the
  previous mark, set and go. A flush records the anchor's groups (``meta`` ``groups``)
  in the same transaction as its rows and retires every registered group that neither
  the new anchor nor any live handle refers to: its registry row goes, its tables join
  ``dead_tables``, and the reap deletes up to ``REAP_ROWS`` of their rows a step (a
  ``DROP TABLE`` reads every page of the table, seconds for millions of rows, so it is
  spread over steps instead of stalling one). The reap is a step of the maintenance
  loop (``run_maintenance``), off the tip path, as Haskell's ``garbageCollect`` runs in
  the ChainDB's ``ledgerDbTaskWatcher`` and closes the pruned handles after it lets go
  of the LedgerDB's lock (VNODE-780, M7.4.4d); a store with no loop attached reaps in
  each flush instead, as it folds the WAL there (``_tip_fold``). On open, groups the anchor does not
  refer to (built by versions a crash discarded) are retired the same way. See
  ``snapshots``.
* **Maintenance (follow-up 3, PR #208 question 17).** A scan open across the boundary's
  builds leaves the builds in the WAL (about 0.9 GB at 5.2 M accounts). While a
  ``run_maintenance`` loop is attached (a linked thread runs it), no tip flush checkpoints
  that backlog: SQLite's automatic checkpoint is off on the writer while it is pending,
  and ``maintain`` (one step) checkpoints it on its own connection outside the store
  lock, PASSIVE first, then a no-wait ``TRUNCATE``, then the boundary's page drop. Lock
  order: ``_lock`` -> ``_maint_lock``; ``maintain`` never holds both. Follow-up 4
  (question 31): with no loop attached the next tip flush folds it, as before follow-up
  3, and with one attached a WAL grown ``MAINTENANCE_WAL_GROWTH`` past the hand-over is
  folded by the tip path too, so the WAL is never left unbounded (growth while a reader
  pins the WAL does not count: the step re-arms the bound, review of follow-up 4).
  Follow-up 5 (S6's driver API): past the bound only a driver that has passed no
  checkpoint for ``MAINTENANCE_LIVENESS_S`` and is not inside its step's checkpoint
  section (review of follow-up 5) loses the backlog (a liveness test, question 36);
  ``run_maintenance`` and ``maintain`` leave the store consistent whatever bytecode a
  registry's ``AsyncCancelled`` lands at (no lock left held, the driver unregistered, the
  automatic checkpoint set), the loop waits in ``_MAINTENANCE_CANCEL_SLICE_S`` slices so a
  cancel ends it well within the registry's grace, and ``stop_maintenance`` stops every loop
  at once and for good (sticky, review of follow-up 5). Follow-up 7 (Elder's decisions on
  PR #208 questions 40-43, 2026-12-23): the liveness window stays 10 s of time, not a flush
  count; a cancel swallowed by a finaliser is accepted as documented in ``run_maintenance``;
  the stop stays sticky; a driver inside a hung checkpoint stays live, and the store logs a
  warning once that section has made no progress for ``MAINTENANCE_STALL_WARN_S``.
* **Locks (m7.8.16b part b, VNODE-660; PR #208 question 39).** ``_lock`` (the store),
  ``_maint_lock`` (one maintenance step at a time) and each scan connection's scan lock are
  ``MaskedLock`` locks (``vibe.core.resource_registry``), re-entrant (``_StoreLock``), as
  ouroboros-consensus guards LedgerDB and ChainDB state with ``RAWLock.withReadAccess`` and
  ``withWriteAccess``, a ``bracket`` and a ``generalBracket`` (RAWLock.hs:161-165, 189-198 at
  the parent of ouroboros-consensus 9913ef54b; used by ``implGarbageCollect``,
  LedgerDB/V2.hs:353, ``openStateRef``, V2.hs:614-619, ``implForkerCommit``,
  V2/Forker.hs:161, and ``copyToImmutableDB``, ChainDB/Impl/Background.hs:171, at 88ae3dbc).
  The acquire and the release are masked, so a linked failure or a cancel can no longer
  land just after a lock is taken and leave it held. Before part b it could, on the tip
  path (the owner) and on every worker. ``with lock:`` (body unmasked) is the default,
  wherever the Haskell body is ordinary IO: point reads, a scan's statements, loads,
  builds, the flush's writes, the maintenance step's checkpoints. ``with lock.masked():``
  only where Haskell changes a ``TVar`` with ``atomically``, which no ``throwTo`` cuts: the
  flush's ``COMMIT`` with its move of the anchors (``flush``); a scan connection's
  lease-out, the pool's pop and its ``ReaderLease`` (``_lease``, ``bracket``'s masked
  acquire), and its hand-back (``_release``); the maintenance step's re-arm and completion
  (``_maintain_step``); one connection's close in ``_close_readers``. A masked body holds
  only attribute and dict updates and C calls that cannot be interrupted anyway (a commit,
  a PRAGMA, a close), so it delays an exit only by its few bytecodes (the anchors' move
  after a 200,000-key flush: 22 ms). Every acquire that has to wait is interruptible: the
  wait ends with the failure and without the lock. The callers that wait in cleanup cope:
  an interrupted hand-back queues its connection in ``_released`` (the next holder of
  ``_lock`` releases it), an interrupted ``close`` is finished by the next ``close`` (the
  registry's release of the store), and an interrupted ``_close_readers`` leaves each
  connection either closed and gone from the pool or untouched. A release that has to wait
  for a scan lock still waits for its holder (a step, a fresh load's close of that
  connection), as Haskell's ``bracket`` release does.

  Review of part b: a masked section entered from unmasked code is not entered at once (a
  throw can land at ``masked()``'s start), so whatever must be undone if it does not run
  stays inside a ``try`` that undoes it. The flush's ``BEGIN`` and its masked commit are in
  the ``try`` whose handler rolls back unless ``committed``; a group build's ``COMMIT`` and
  registration are one masked section, likewise; an in-place load's ``BEGIN`` is in its
  ``try``. And a release lets go of a connection only where it is held elsewhere: an
  explicit ``ReaderLease.release`` keeps it in the lease until the masked hand-back (or
  the queueing) clears it, and ``_drain_released`` leaves it queued until the hand-back
  takes it out (``_release``). The finaliser's path is question 41's, unchanged.

  Follow-ups to the review (Elder, 2026-12-24): a rollback handler's own cleanup runs in
  the redo pattern (below), so a throw landing in it while an ordinary error is handled is
  raised after the ``ROLLBACK``, not in place of it: the outcome of a Haskell ``bracket``
  release, which runs masked (``withStateRef``, LedgerDB/V2.hs:629-633, and
  ``withForkerByRollback``, V2.hs:693-697, at 88ae3dbc). That covers the flush, a build,
  an in-place load, and a fresh load with its swap, whose file generation moves with the
  rename (``_staged_load``). Two masked sections more, in the swap (``_swap_in``): the
  writer's close with the flag that records it, and the rename with the move of the file
  generation, each a C call and an attribute store, masked as the flush's commit is. They
  have no Haskell counterpart (the LedgerDB opens from a snapshot only at startup). A scan
  connection ``snapshots._read_parallel`` mapped is unmapped by its hand-back, whichever
  path gives it back (``_mapped``).

  Final follow-ups (Elder's decisions, 2026-12-24): the sections that hold ``_lock`` across
  their caller's work take that work as a function, ``loading(body, ...)``,
  ``building(kind, ddl, body)``, ``bulk_section(body)`` (and ``snapshots._mapped_reads``),
  as Haskell's ``bracket`` takes its body as a continuation. As ``@contextmanager``
  generators a throw in contextlib's own frames left the generator suspended with the lock
  held and the transaction open (``loading``). A fresh load's failed swap that keeps the
  old store hands its maintenance backlog back on every path, not only "WAL busy"
  (``_swap_in``); the load's handler puts the old writer back before any point a throw can
  land at (``_staged_load``); and the redo pattern no longer keeps the exception in a cycle
  with its own frame (below).

  Lock order, unchanged: ``_lock`` -> ``_maint_lock`` (``_stop_maintenance``, from
  ``close`` and a fresh load's swap); ``_lock`` -> a scan lock (``_drain_released`` and a
  scan's error path into ``_release``, ``_close_readers``); ``maintain`` takes
  ``_maint_lock`` and ``_lock`` one at a time, never nested; ``_fetch`` and
  ``_read_parallel``'s statements take a scan lock alone; ``_maint_lock`` and the scan locks
  never nest in each other. A lease finaliser only *tries* a scan lock and then ``_lock``,
  never waiting (``_release_nowait``: the store's only bare acquires, since ``MaskedLock``
  has no no-wait acquire). Masked sections nest only ``_lock`` inside ``_lock``.
  ``_Wake``'s lock stays a bare ``threading.Lock`` (a flag with no body).

  Overhead (uncontended, one thread, CPython 3.14, a 10,000-key store, median of 7): a
  ``with`` pair 0.045 (``RLock``) -> 0.42 us; ``next_serial`` 0.11 -> 0.48 us; a point read
  of the anchor (three nested pairs: the view, the lineage's lookup, the anchor read) 2.95
  -> 4.37 us; a read the diff answers 0.51 -> 1.30 us; a 20-key tip flush 250 -> 335 us; a
  10,000-row scan 10.9 ms, unchanged.

One file per state directory (``FILE_NAME``); the store is a value passed around, not a
global. Haskell has no counterpart file: its maps are in-memory ``Data.Map``s
(docs/specs/gaps/ledger.md, "sqlite under the account maps").

* **Where it lives, and who opens it.** The state directory is the LedgerDB's
  directory, ``<db>/ledger/`` (Haskell mounts the LedgerDB there,
  ``ChainDB/Impl/Args.hs:225``, ``RelativeMountPoint "ledger"``). The store takes no
  lock of its own: the DB root's ``lock`` file (``withLockDB``, ``DbLock.hs:28-38``,
  taken around the whole node run at ``Node.hs:845``; ``with_lock_db`` in vibe, #205)
  covers the tree, so one process owns the store. Inside that process only the
  LedgerDB opens it (once S6 wires it). A tool or test that opens a real DB directory
  must hold ``with_lock_db`` too (stricter than Haskell, where db-analyser takes no
  lock).
* **Names.** Haskell lists snapshots as the ``<number>[_suffix]`` entries of that
  directory (``snapshotFromPath``/``defaultListSnapshots``, ``Snapshots.hs:305-323``).
  ``FILE_NAME``, the staging name and SQLite's ``-wal``/``-shm``/``-journal`` siblings
  start with a letter, so none of them can be taken for a snapshot.
* **Label mismatch on reopen.** If ``label`` is not the point of the snapshot being
  restored (for example the new store survived a failed directory fsync), the store
  is repaired, never refused: rebuilt from the snapshot, or that snapshot is treated
  as invalid and the next older one (in the end genesis) is tried, as
  ``tryNewestFirst`` does (``LedgerDB/API.hs:586-653``). That logic belongs to the
  LedgerDB's open path (M7.6.3/M7.6.9), not to this module.
"""

from __future__ import annotations

import errno
import itertools
import logging
import os
import sqlite3
import threading
import time
import weakref
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence, Set
from contextlib import nullcontext, suppress
from pathlib import Path
from typing import Any

from vibe.cardano.ledger.state_store.changelog import DELETED, Lineage, Node, StaleVersionError
from vibe.cardano.ledger.state_store.rows import MAP_TABLES, SET_TABLES, MapTable, SetTable
from vibe.cardano.ledger.state_store.views import SqliteStateMap, SqliteStateSet
from vibe.cardano.storage.fs.api import FsError, FsErrorPath, FsErrorType, FsPath, MountPoint
from vibe.core.resource_registry import MaskedLock

__all__ = ["FILE_NAME", "LOAD_CHUNK_ROWS", "SCHEMA_VERSION", "ReaderLease", "StateStore"]

logger = logging.getLogger(__name__)

FILE_NAME = "ledger-state-maps.sqlite"
# 2: frozen table groups (stake snapshots, DRep pulser inputs; M7.4.4c); 3: the ``pool_ids``
# dictionary, whose ids the groups' pool columns hold; 4: ids in ``active`` only, the DRep
# pulser's ``accounts`` copy holds pool key hashes (Elder, 2026-12-23)
SCHEMA_VERSION = 4
STAGING_SUFFIX = ".loading"  # a fresh load's file, renamed over the store when complete
REAP_ROWS = 250_000  # rows of retired group tables one reap step deletes (``StateStore._reap``)
LOAD_CHUNK_ROWS = 100_000  # rows per commit of a fresh load (bounds SQLite's dirty pages)
_LOAD_BATCH = 8192  # rows per executemany of a fresh load
_SIDE_FILES = ("-wal", "-shm", "-journal")
_PAGE_CACHE_KIB = 16 * 1024  # writer page cache (A8: 16 MiB)
# The WAL's size once it is reset (``journal_size_limit``). SQLite reuses the WAL from its
# start but never shrinks it, so after a big transaction whose TRUNCATE checkpoint a
# reader made partial (an epoch boundary's builds: about 0.9 GB at 5.2 M accounts) the
# file, and its pages in the page cache, would stay that large until the next boundary.
# Above a 100-block flush (a few MiB) and a flush's reap of retired tables.
JOURNAL_SIZE_LIMIT = 64 << 20
_READER_CACHE_KIB = 2 * 1024
_FETCH = 4096
_IN_CHUNK = 500  # bound parameters per IN (...) query

# (lineage, flushed version, table name, owner, rows changed, keys written)
_Done = tuple[Lineage | None, Node | None, str, bytes, bool, Iterable[bytes]]


_BUSY_TIMEOUT_MS = 5000  # sqlite3.connect's default timeout, restored after a no-wait checkpoint
# SQLite's automatic checkpoint threshold (its default, ``SQLITE_DEFAULT_WAL_AUTOCHECKPOINT``),
# set explicitly so the writer can be put back to it after a maintenance step
# (``StateStore.maintain``); 0 turns it off (https://www.sqlite.org/pragma.html#pragma_wal_autocheckpoint)
_AUTOCHECKPOINT_PAGES = 1000
# ``maintain``: its no-wait ``TRUNCATE`` (which holds the writer lock while it copies) runs only
# once a PASSIVE pass copied at most this many frames, so it finds a short tail; at most
# ``_PASSIVE_PASSES`` passes per step (a step that does not converge returns ``False``)
_TAIL_FRAMES = _AUTOCHECKPOINT_PAGES
_PASSIVE_PASSES = 8
_MAINTENANCE_POLL_S = 1.0  # ``run_maintenance``: the longest wait between two steps
# Follow-up 5: ``run_maintenance`` waits in slices this long. An asynchronous exception (the
# registry's ``AsyncCancelled``) cannot interrupt a C call, so one 1 s wait made a cancel wait
# up to ``_MAINTENANCE_POLL_S`` = ``THREAD_CANCEL_GRACE_S`` (1 s, ``vibe.core.resource_registry``)
# and time out; a slice bounds it. Measured: 2.5 ms of CPU per 5 s idle (0.05%).
_MAINTENANCE_CANCEL_SLICE_S = 0.05
# Follow-up 4 (PR #208 question 31): how far the WAL may grow past its size at the hand-over
# while a driver is attached but its step has not completed (stuck, or behind a reader that
# has gone). Past it the tip path takes the backlog back: the automatic checkpoint goes on and
# that flush folds it, so a driver that never completes still bounds the WAL at the hand-over
# size plus this plus one flush. 256 MiB, from the Linux harness (``maintenance_probe.py
# --window 5``, 1 M-UTxO store, 2.6 M / 5.2 M accounts; linux_maintenance_fu4_q28.json):
# * a mainnet-like tip flush appends 22.3-24.2 MiB of WAL, so this is about 10 of them (at
#   one flush per block, minutes; S6's flushes are batched, so longer);
# * a working step (0.4-1.7 s with a tip flush every 0.1 s) let the WAL grow 45-69 MiB, so a
#   working driver stays well under it;
# * the extra cached WAL it allows is under a quarter of the smallest backlog measured
#   (453 MiB of WAL, 1.06 GB of ``memory.current`` at 2.6 M accounts), and 4x
#   ``JOURNAL_SIZE_LIMIT``.
# A slow step can pass it (a step re-reading a dropped WAL took 2.3-5.1 s and the WAL grew
# 260-539 MiB meanwhile): the tip path's no-wait fold then returns busy at once while the
# step's PASSIVE holds the checkpoint lock (wal_checkpoint_v2.html), and between passes it
# copies only frames the step has not reached (those runs: no error, tip flushes p50
# 0.10-0.11 s, max 0.22-0.43 s).
# Review of follow-up 4: growth while a reader pins the WAL does not count. No checkpoint can
# fold the backlog then, so a step that finds the WAL pinned re-arms the bound from the WAL's
# size at that moment (``_rearm_wal_bound``); otherwise a long reader tripped it and the first
# tip ``COMMIT`` after the reader ended copied the whole backlog with a healthy driver attached.
# Follow-up 5 (PR #208 question 36): the bound is a liveness test, not a size test. Past it
# the tip path takes the backlog back only from a driver that has made no progress (a
# checkpoint pass that was not refused as busy) for ``MAINTENANCE_LIVENESS_S`` before the
# flush started; a healthy driver is woken instead. A full reward flush appends 250.2 MiB at
# 2.6 M delegated accounts and 500.3 MiB at 5.2 M (quiet re-run), so a size test alone
# handed a healthy driver's backlog to that one flush.
MAINTENANCE_WAL_GROWTH = 256 << 20
# A healthy driver passes a checkpoint at least every ``_MAINTENANCE_POLL_S`` (1 s) plus a
# pass (0.3-2.0 s on the 44M-UTxO store at 2.6-5.2 M accounts; 5.9 s at most in follow-up 4's
# slowed WAL-drop runs), so 10 s is a healthy driver's worst gap with margin. Non-decisive.
# A stale driver then bounds the WAL at the hand-over size plus ``MAINTENANCE_WAL_GROWTH``
# plus the flushes of 10 s: about one flush at one flush per block, possibly a hundred or more
# while syncing. Follow-up 7 (PR #208 question 40, Elder 2026-12-23): the window stays a time
# window. A flush-count window (for example 10 flushes) was rejected: it would bound the WAL
# tighter while syncing, but it could misjudge a healthy driver as stale when the driver is
# blocked behind one long flush (that flush holds the store lock the step needs to finish,
# while the flushes queued behind it count up).
MAINTENANCE_LIVENESS_S = 10.0
# Follow-up 7 (PR #208 question 43, Elder 2026-12-23: accept, with a warning). A driver inside
# its step's checkpoint section is live however long the section runs (``_tip_fold``), so a
# checkpoint call that never returns (an I/O hang) keeps the backlog the driver's for good,
# and no ceiling takes it away: the hung call holds SQLite's checkpoint lock, so nothing could
# fold around it anyway, and the tip's own writes would wait on the same disk. Once one
# section has made no checkpoint progress (no pass returned, ``_maint_marks`` unchanged) for
# this long, the store logs one warning per stall. The check runs on a thread of its own
# (``_watch_for_stalls``), never on the tip path, and takes no lock: the hung thread cannot
# run it. It reads and changes no state a decision uses.
MAINTENANCE_STALL_WARN_S = 10 * MAINTENANCE_LIVENESS_S
_MAINTENANCE_RETRY_S = 0.01  # ``run_maintenance``: the first retry after an incomplete step


def _watch_for_stalls(ref: weakref.ReferenceType[StateStore]) -> None:
    """The store's stall watch: one warning per stalled checkpoint section (question 43).

    Follow-up 7. Started at the store's first hand-over (``_begin_maintenance``), as a daemon
    thread; it ends within one slice of the store's close, or once the store is collected.
    If the thread cannot start, the store logs that once and runs without it
    (``_start_stall_watch``; review of follow-up 7).
    Every slice (a tenth of ``MAINTENANCE_STALL_WARN_S``, at most ``_MAINTENANCE_POLL_S``) it
    reads, without a lock, whether a step is inside its checkpoint section
    (``_maint_in_step``) and the section's progress mark (``_maint_marks``: bumped when a
    section starts and after each pass that was not refused as busy). The stall is timed
    from the slice that first saw the current mark, so it is never overstated, and the
    warning comes at most two slices after the stall passes the ceiling (one slice to see
    the mark, one to see it past the ceiling; 1 s each at the default ceiling, plus any
    scheduling delay). Past the ceiling it logs a warning,
    once for that mark: a section that progresses and stalls again warns again. The step
    makes no extra call for this (a counter bump is not a point an asynchronous exception
    can land at; the injection sweep's points are unchanged). Store-internal, no Haskell
    counterpart (Haskell's maps are in RAM; docs/specs/gaps/ledger.md, "sqlite under the
    account maps"). It only logs: liveness (``_tip_fold``) reads neither its state nor
    anything it writes.
    """
    seen, since, warned = -1, 0.0, -1
    while True:
        ceiling = MAINTENANCE_STALL_WARN_S
        time.sleep(min(_MAINTENANCE_POLL_S, ceiling / 10))
        store = ref()
        if store is None or store._closed:
            return
        in_step, mark = store._maint_in_step, store._maint_marks
        now = time.monotonic()
        if not in_step:
            seen = -1
        elif mark != seen:
            seen, since = mark, now
        elif now - since > ceiling and mark != warned:
            warned = mark
            logger.warning(
                "%r: a maintenance checkpoint section has made no progress for %.1f s "
                "(warning ceiling %.1f s); its driver stays live and keeps the backlog",
                store,
                now - since,
                ceiling,
            )
        del store


class _StoreLock(MaskedLock):
    """A store lock: ``MaskedLock(reentrant=True)`` (m7.8.16b part b, VNODE-660; #208's Q39).

    ``with lock:`` is ``withMVar`` (a ``bracket``): the acquire and the release are masked
    against the registry's ``throwTo`` (``ExceptionInLinkedThread``, ``AsyncCancelled``) and
    the body runs unmasked, so an asynchronous exception can never land between the acquire
    and the body and leave the lock held. With the bare ``threading.RLock`` locks before part
    b it could: 1.6-2.1% of 1,000 random landings in a tight ``with`` loop left the lock held
    by a thread that had ended (CPython 3.14, ``benchmarks/state_store/async_with_probe.py``).
    ``with lock.masked():`` is ``withMVarMasked``: the whole block masked, for the few
    sections whose state Haskell keeps in a ``TVar`` and changes with ``atomically`` (the
    module docstring, "Locks"). Re-entrant because the store re-enters ``_lock`` throughout
    (a view's read takes it, then the lineage's lookup and the anchor read take it again).

    The three methods below are the only ones that touch the bare ``RLock``
    (``MaskedLock._lock``): a lease finaliser's no-wait probe (``_release_nowait``), which
    must never wait for a lock, and ``run_maintenance``'s refusal to start under a store
    lock. ``MaskedLock`` has no non-blocking acquire, and a waiting one would deadlock the
    finaliser (question 32).
    """

    __slots__ = ()

    def __init__(self) -> None:
        super().__init__(reentrant=True)

    def owned(self) -> bool:
        """Whether this thread holds the lock."""
        return self._lock._is_owned()  # type: ignore[union-attr]

    def try_acquire(self) -> bool:
        """Take the lock once more if no other thread holds it; never waits.

        Bare, not masked: the caller restores the count it started with on the way out,
        whatever lands where (``release_to``, in ``_release_nowait``'s redo).
        """
        return self._lock.acquire(blocking=False)

    def held(self) -> int:
        """How many times this thread holds the lock."""
        return self._lock._recursion_count()  # type: ignore[union-attr]

    def release_to(self, keep: int) -> None:
        """Release the lock until this thread holds it ``keep`` times."""
        while self._lock._recursion_count() > keep:  # type: ignore[union-attr]
            self._lock.release()


# The redo pattern (follow-up 5). Cleanup that must finish even if an asynchronous exception
# lands in it is written inline, never as a call to a helper: the exception can land at the
# helper's very start, before any ``try`` of its own, and the cleanup would then never run
# (the injection sweep found exactly that, ``test_state_store_cancellation.py``). Inline:
#
#     landed = None              # no eval-breaker check before the ``try``
#     while True:
#         try:
#             cleanup()          # idempotent
#         except Exception:      # an ordinary error: it goes up (the asynchronous one first)
#             if landed is None:
#                 raise
#         except BaseException as e:
#             landed = e         # an asynchronous exception landed in it: redo it
#             continue
#         break
#     if landed is not None:
#         try:
#             raise landed
#         finally:
#             landed = None      # no cycle: this frame is in ``landed``'s traceback
#
# Without the last ``finally`` the local held the exception whose traceback holds this frame,
# a cycle: once the caller dropped the exception, the frames below stayed alive until a
# collection, and with them any writer cursor a frame's local held in a statement not run to
# its end, so a ``DROP TABLE`` (a flush's reap) failed with "database table is locked" (VNODE-660
# final follow-ups, Elder's decision 4, 2026-12-24). Two cases stay, recorded with their
# owners in the gap entry named below: a throw deferred in a masked section is raised by the
# registry's ``_MaskedSection.__exit__`` from a local of its own frame, the same cycle (the
# registry's, lane S8); and a caller that keeps the exception (a registry ``Thread`` keeps its
# body's for ``wait_thread``) keeps those frames alive whatever this does (accepted).
#
# One registry throws at most once to a thread. ``_OSThread.cancel_thread`` throws one
# ``AsyncCancelled`` (``_cancel_requested``, vibe/core/resource_registry.py:940-946), and
# ``ResourceRegistry._deliver`` throws only the first linked failure to the owner
# (``_first_failure``); a failure arriving while the registry closes is kept, not thrown
# (resource_registry.py:1098-1114). A second throw can still reach a store thread: from
# module-level ``link()``, which throws once per linked thread that fails, with no dedup
# (resource_registry.py:1351-1363); as a worker's ``AsyncCancelled`` from its registry plus
# a failure from another registry or a ``link()``; or from the redelivery helper, which
# throws again an exception a callback swallowed (``_redelivering_hook`` and
# ``_throw_again_soon``, resource_registry.py:505-550). The second can then land at the
# ``continue`` (a backward jump, outside the ``try``) and skip the redo (adversarial review
# of the VNODE-660 follow-ups, 2026-12-24). So the rollback handlers (flush, build, both
# loads) run their cleanup as ``with self._lock.masked(): cleanup()`` inside the ``try``,
# as a ``bracket`` release runs masked (``withStateRef``, LedgerDB/V2.hs:629-633 at
# 88ae3dbc). A throw during the cleanup then waits for it to end. Each cleanup is a few
# attribute stores and C calls that never wait (``ROLLBACK``, a close, an unlink). What is
# left needs a first throw before the mask holds (in ``MaskedLock.masked()`` itself), then
# a second at the ``continue``. The writer's reopen in ``_swap_in`` stays unmasked, because
# it can wait in SQLite's busy handler. Measured by the two-throw sweep
# (``test_state_store_masked_locks``): 95 such cases in a flush, 35 in a build, 35 in an in-place
# load, each leaving the write transaction open or only the caches ahead; 250 in a fresh
# load, 215 leaving the staging file and 35 the writer closed after the rename. A fresh
# load's handler puts the old writer back first, with plain attribute stores
# (``_staged_load``), so none leaves the writer on the staging file (65 did before the
# final follow-ups, Elder's decision 3, 2026-12-24). Both are accepted and recorded (the gap entry
# "the ledger store's rollback cleanup cannot run masked from the moment a throw lands",
# docs/specs/gaps/storage.md): Python cannot run a handler masked, as GHC runs ``catch``
# handlers, and the worst they leave is what a crash at that point leaves, as long as
# nothing uses the store again in that process (the thread is ending).


class _Wake:
    """``run_maintenance``'s wake-up: a flag whose every operation is one C call.

    Follow-up 5. ``threading.Event.wait`` runs Python code around its condition's lock, and
    an asynchronous exception landing there can leave that lock held; ``set`` (called under
    the store lock by tip flushes and scans) would then block for good. Here the flag is a
    plain lock, held while the flag is clear: ``set`` releases it, ``wait`` acquires it
    (consuming the wake), and there is nothing else to leave held.

    It stays a bare ``threading.Lock``, not a ``MaskedLock`` (m7.8.16b part b): it guards no
    state and has no ``with`` body; "held" is the flag's clear state, which ``set`` ends from
    any thread. An exception landing just after ``wait``'s acquire only consumes a wake, on a
    loop that is ending anyway, and ``set`` never waits.
    """

    __slots__ = ("_lock",)

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._lock.acquire()

    def set(self) -> None:
        with suppress(RuntimeError):  # already set
            self._lock.release()

    def clear(self) -> None:
        self._lock.acquire(blocking=False)

    def is_set(self) -> bool:
        return not self._lock.locked()

    def wait(self, timeout: float) -> bool:
        """Wait at most ``timeout`` seconds for a wake; ``True`` (and the wake consumed) if set."""
        return self._lock.acquire(timeout=max(0.0, timeout))


def _connect(path: Path, cache_kib: int) -> sqlite3.Connection:
    db = sqlite3.connect(
        path, isolation_level=None, check_same_thread=False, timeout=_BUSY_TIMEOUT_MS / 1000
    )
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute(f"PRAGMA cache_size=-{cache_kib}")
    db.execute(f"PRAGMA journal_size_limit={JOURNAL_SIZE_LIMIT}")
    db.execute(f"PRAGMA wal_autocheckpoint={_AUTOCHECKPOINT_PAGES}")
    return db


def _wal_checkpoint(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
    """``PRAGMA wal_checkpoint(mode)`` with the busy handler off: (busy, log, checkpointed).

    ``sqlite3_wal_checkpoint_v2`` (https://www.sqlite.org/c3ref/wal_checkpoint_v2.html):
    PASSIVE never invokes the busy handler; TRUNCATE (RESTART, plus truncating the WAL to
    zero bytes) with no busy handler takes the writer lock only if it is free and
    returns ``busy`` instead of waiting for a writer or a reader, checkpointing what it
    can as PASSIVE does. Any mode returns ``busy`` at once if another connection holds
    the checkpoint lock. ``log`` is the WAL's frame count and ``checkpointed`` the frames
    already in the database file (-1 when the file is not in WAL mode).
    """
    db.execute("PRAGMA busy_timeout=0")
    try:
        busy, log, done = db.execute(f"PRAGMA wal_checkpoint({mode})").fetchone()
    finally:
        db.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
    return int(busy), int(log), int(done)


def _passive_until_short(
    db: sqlite3.Connection, progress: Callable[[], None] | None = None
) -> tuple[bool, bool]:
    """PASSIVE checkpoints until one copies at most ``_TAIL_FRAMES``: (short, pinned).

    ``short``: the last pass was short. ``pinned``: a pass found frames it could not copy
    with nothing busy, so a reader pins the WAL (no checkpoint by anyone can fold it then).

    Each pass copies the frames in the WAL when it started (``log``; frames committed
    during the pass are the next one's). A pass that copied few frames was short, so few
    frames were committed during it and the ``TRUNCATE`` after it, which copies the rest
    while holding the writer lock, finds a short tail. The first pass's copy is unknown
    (it may be the whole backlog), so there are at least two. A writer may rewind a WAL
    that is fully checkpointed and has no reader (wal.html, "Concurrency"); a smaller
    ``log`` then counts the frames since the rewind.

    ``progress`` is called after every pass that was not refused as busy (the driver's
    liveness, ``MAINTENANCE_LIVENESS_S``).
    """
    prev = -1
    for _ in range(_PASSIVE_PASSES):
        busy, log, done = _wal_checkpoint(db, "PASSIVE")
        if not busy and progress is not None:
            progress()
        if busy or log != done:
            return False, not busy and log != done
        if prev >= 0 and (log - prev if log >= prev else log) <= _TAIL_FRAMES:
            return True, False
        prev = log
    return False, False


def _connect_staging(path: Path) -> sqlite3.Connection:
    """A fresh load's file: no journal and no fsync until it is complete.

    Nothing reads it before the rename, and a crash or a failed decode discards it, so
    it needs neither a rollback journal nor a WAL (``journal_mode=OFF``: pages go
    straight to the file, written once).
    """
    db = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    db.execute(f"PRAGMA cache_size=-{_PAGE_CACHE_KIB}")
    return db


def _init_schema(db: sqlite3.Connection, path: Path) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value BLOB) WITHOUT ROWID")
    db.execute(
        "CREATE TABLE IF NOT EXISTS frozen_groups (gid INTEGER PRIMARY KEY, kind TEXT NOT NULL,"
        " tables TEXT NOT NULL, total TEXT, size INTEGER)"  # a stake group's sum and row count
    )
    db.execute("CREATE TABLE IF NOT EXISTS dead_tables (name TEXT PRIMARY KEY) WITHOUT ROWID")
    # pool key hash -> a small id for the frozen groups' pool columns; append-only, never
    # renumbered, so every group can always resolve the ids it holds
    db.execute(
        "CREATE TABLE IF NOT EXISTS pool_ids (id INTEGER PRIMARY KEY, pool BLOB NOT NULL UNIQUE)"
    )
    for t in (*MAP_TABLES, *SET_TABLES):
        db.execute(t.ddl())
    r = db.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
    if r is None:
        db.execute("INSERT INTO meta VALUES ('schema', ?)", (SCHEMA_VERSION,))
    elif r[0] != SCHEMA_VERSION:
        raise RuntimeError(f"{path}: schema {r[0]}, expected {SCHEMA_VERSION}")


def _remove_db_files(path: Path) -> None:
    for suffix in ("", *_SIDE_FILES):
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _fsync_path(path: Path, *, directory: bool = False) -> None:
    fd = os.open(path, os.O_RDONLY | (getattr(os, "O_DIRECTORY", 0) if directory else 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


_ERRNO_FS_ERROR_TYPE: dict[int, FsErrorType] = {
    errno.EACCES: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.EPERM: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.EROFS: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.ENOSPC: FsErrorType.FS_DEVICE_FULL,
    errno.EMFILE: FsErrorType.FS_TOO_MANY_OPEN_FILES,
    errno.ENFILE: FsErrorType.FS_TOO_MANY_OPEN_FILES,
    errno.ENOENT: FsErrorType.FS_RESOURCE_DOES_NOT_EXIST,
    errno.ENXIO: FsErrorType.FS_RESOURCE_DOES_NOT_EXIST,
    errno.EEXIST: FsErrorType.FS_RESOURCE_ALREADY_EXIST,
    errno.EBUSY: FsErrorType.FS_RESOURCE_ALREADY_IN_USE,
    errno.EISDIR: FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE,
    errno.ENOTDIR: FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE,
    errno.EINVAL: FsErrorType.FS_INVALID_ARGUMENT,
    errno.EBADF: FsErrorType.FS_INVALID_ARGUMENT,
    errno.ENAMETOOLONG: FsErrorType.FS_INVALID_ARGUMENT,
    errno.ELOOP: FsErrorType.FS_INVALID_ARGUMENT,
}
"""fs-api's ``ioToFsErrorType`` (``System.FS.API.Types``, Types.hs:421-463, fs-api 0.4.0.0)
for the errnos an ``open``/``fsync``/``rename`` can raise: its errno guards first, then
its guards on the ``IOErrorType`` GHC's ``errnoToIOError`` gives the errno (``EIO`` is
``HardwareFault``, so ``FsOther``). Any other errno is ``FsOther``. M7.2.1's real-disk
``HasFS`` carries the full table (``storage.fs.io.io_to_fs_error_type``); this subset
goes when that lands."""


def _fs_error(e: OSError, path: Path) -> FsError:
    """``e`` as fs-api's ``ioToFsError`` would raise it for ``path`` (Types.hs:395-408).

    The mount point is the store's directory (the LedgerDB's ``<db>/ledger``,
    ``ChainDB/Impl/Args.hs:225``) and the path the store file's name in it.
    """
    kind = FsErrorType.FS_OTHER if e.errno is None else _ERRNO_FS_ERROR_TYPE.get(e.errno)
    return FsError(
        kind or FsErrorType.FS_OTHER,
        FsErrorPath(MountPoint(str(path.parent)), FsPath((path.name,))),
        e.strerror or str(e),
        e.errno,
        False,
    )


def _drop_cached(path: Path) -> None:
    """Drop ``path``'s clean pages from the page cache (Linux; a no-op elsewhere).

    A fresh load writes each page once and never reads it back (keys arrive in key
    order), so the pages it wrote need not stay cached. Dirty pages are not dropped:
    the call starts their writeback and a later call drops them.
    """
    if hasattr(os, "posix_fadvise"):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)


class StateStore:
    """The SQLite anchor of the large ledger-state maps, plus the bookkeeping of their versions."""

    def __init__(self, path: Path | str, *, release_bulk_pages: bool = True) -> None:
        self._path = Path(path)
        # store-internal: drop the file's cached pages after a bulk build (the boundary's
        # release, ``_release_bulk_pages``); off, the WAL is still checkpointed and
        # truncated. On by default; the off case exists to measure the drop against.
        self._drop_bulk_pages = release_bulk_pages
        self._staging_path = Path(f"{self._path}{STAGING_SUFFIX}")
        _remove_db_files(self._staging_path)  # a fresh load a crash interrupted
        self._db = _connect(self._path, _PAGE_CACHE_KIB)
        # the store lock (``withMVar``, m7.8.16b part b; the module docstring, "Locks")
        self._lock = _StoreLock()
        self._readers: list[sqlite3.Connection] = []  # idle scan connections
        # every scan connection, idle or leased, with the cursor of its current scan
        self._open_readers: dict[sqlite3.Connection, sqlite3.Cursor | None] = {}
        # per scan connection: held while its scan thread steps or ends it, so a swap
        # on another thread never closes a cursor in the middle of a step. Re-entrant: a lease
        # finalised on the thread stepping that scan releases it at once (``_release_nowait``)
        self._scan_locks: dict[sqlite3.Connection, _StoreLock] = {}
        # follow-up 4 (question 32): scan connections whose lease was finalised while a lock
        # its release needs was held elsewhere (``_release_nowait``); the next holder of
        # ``_lock`` releases them (``_drain_released``). A deque: appends need no lock.
        self._released: deque[sqlite3.Connection] = deque()
        # follow-up 2 (Elder, 2026-12-24): scan connections ``snapshots._read_parallel`` maps
        # (``mmap_size``); their hand-back unmaps them (``_release``). Set operations are one
        # C call each: added by the lease's holder, discarded under the scan lock.
        self._mapped: set[sqlite3.Connection] = set()
        self._staging = False  # a fresh load is writing the staging file
        self._staged_rows = 0  # rows since the staging file's last commit
        # a fresh load's input progress: where the decoder is (set by the streaming
        # decoders, ``load``) and who is told after each staged batch (``loading``)
        self._position: Callable[[], int] | None = None
        self._consumed: Callable[[int], None] | None = None
        self._serial = 0
        self._epoch = 0
        self._gens: dict[tuple[str, bytes], int] = {}
        self._owners: dict[str, set[bytes]] = {}
        self._in_load = 0
        self._closed = False
        self._close_done = False  # ``close`` ran to its end (an interrupted one is finished later)
        # frozen table groups: the file they live in (bumped when a fresh load swaps the
        # file) and the live handles, weakly, by (file generation, gid)
        self._file_gen = 0
        self._next_file_gen = 1
        self._next_gid = 1
        self._defer_release = 0
        self._release_pending = False
        self._checkpoint_retry = False  # a ``checkpoint`` was partial (a reader): redo it
        # the boundary's WAL backlog, left by a release a reader made partial: checkpointed
        # by ``maintain`` on its own connection, outside ``_lock``, never by a tip flush
        self._maint_pending = False
        # one step at a time; taken after ``_lock``. Never re-entered; a ``_StoreLock`` (not a
        # plain ``MaskedLock``) for its owner probe: ``run_maintenance`` refuses to start under it
        self._maint_lock = _StoreLock()
        self._maint_db: sqlite3.Connection | None = None
        self._maint_token = 0  # bumped when the file is replaced or the store closed
        self._maint_seq = 0  # bumped by every partial release (a step finishes only its own)
        self._maint_wake = _Wake()  # ``run_maintenance``: a step may now complete
        # follow-up 4 (question 31): the ``run_maintenance`` loops running for this store, each
        # registered in the loop's own ``try``/``finally``; with none, a tip flush folds the
        # backlog as before follow-up 3. ``_maint_wal_base``: the WAL's size at the hand-over;
        # ``_maint_overflow``: it grew ``MAINTENANCE_WAL_GROWTH`` past that, the tip path folds
        # Follow-up 5: one token per running loop (a set, so that registering and
        # unregistering are idempotent and can be redone after an asynchronous exception);
        # ``_maint_progress_at``: when a driver last made progress (a checkpoint pass not
        # refused as busy) or the backlog was handed over, ``time.monotonic()``.
        # Review of follow-up 5: ``_maint_in_step``, the thread id of the step inside its
        # checkpoint section (0: none), so a driver in a long pass is never judged stale;
        # ``_maint_stopped``, set for good by ``stop_maintenance`` (sticky, so a loop that
        # starts after the call returns at once instead of missing it)
        self._maint_drivers: set[object] = set()
        self._maint_wal_base = 0
        self._maint_overflow = False
        self._maint_progress_at = 0.0
        self._maint_in_step = 0
        self._maint_stopped = False
        # Follow-up 7 (question 43): a progress mark, bumped when a step enters its checkpoint
        # section and after each pass not refused as busy, and the store's stall watch
        # (``_watch_for_stalls``), started at the first hand-over. Read by the watch only.
        self._maint_marks = 0
        self._maint_watch: threading.Thread | None = None
        self._wal_path = Path(f"{self._path}-wal")
        self._groups: weakref.WeakValueDictionary[tuple[int, int], Any] = (
            weakref.WeakValueDictionary()
        )
        # ``pool_ids`` read back: (file generation, id -> the pool's ``KeyHash``, one
        # object per pool), one tuple so a reader without the lock never pairs one
        # file's ids with another's generation. Replaced (never emptied in place: the hit
        # path takes no lock) by every rollback, so an id a rolled-back transaction
        # assigned is never read back as that pool.
        self._pool_names: tuple[int, dict[int, Any]] = (-1, {})
        with self._lock:
            # A WAL a crash left (a boundary backlog no maintenance step had folded yet:
            # ``_maint_pending`` is in memory only) is folded here, on the boot path. After a
            # crash SQLite only reconstructs the WAL index from the WAL
            # (https://www.sqlite.org/fileformat2.html, 4.6 "WAL-Index Format"); it copies no
            # frame (measured: the reopened index's backfill count is 0), so otherwise the first
            # commit to reach the automatic checkpoint (the first tip flush, when the open
            # writes nothing) copied the backlog. No reader exists yet; one in another process
            # makes it partial, and the maintenance step (or, with no driver attached, the next
            # tip flush) folds the rest.
            if not self._checkpoint_nowait():
                self._begin_maintenance()
            _init_schema(self._db, self._path)
            # groups no version can refer to any more: built after the anchor by versions
            # a crash (or a shutdown before their flush) discarded
            self._db.execute("BEGIN IMMEDIATE")
            try:
                self._collect_groups(set(self.anchor_groups()))
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    @classmethod
    def open(cls, state_dir: Path | str, *, release_bulk_pages: bool = True) -> StateStore:
        """The store of a state directory (created if missing)."""
        d = Path(state_dir)
        d.mkdir(parents=True, exist_ok=True)
        return cls(d / FILE_NAME, release_bulk_pages=release_bulk_pages)

    @property
    def path(self) -> Path:
        return self._path

    # -- bookkeeping used by the changelog -----------------------------------------------

    def next_serial(self) -> int:
        with self._lock:
            self._serial += 1
            return self._serial

    def stamp(self, name: str, owner: bytes) -> tuple[int, int]:
        """(reload epoch, flush generation) of a table or of one owner's rows."""
        return (self._epoch, self._gens.get((name, owner), 0))

    # -- meta ----------------------------------------------------------------------------

    def _meta(self, key: str) -> Any:
        r = self._db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return None if r is None else r[0]

    @property
    def label(self) -> bytes | None:
        """The caller's tag of the flushed version (the LedgerDB point), or ``None``."""
        with self._lock:
            v = self._meta("label")
        return None if v is None else bytes(v)

    def set_label(self, label: bytes | None) -> None:
        with self._lock:
            self._set_label(label)

    def _set_label(self, label: bytes | None) -> None:
        if label is None:
            self._db.execute("DELETE FROM meta WHERE key = 'label'")
        else:
            self._db.execute("INSERT OR REPLACE INTO meta VALUES ('label', ?)", (label,))

    # -- views ---------------------------------------------------------------------------

    def anchor_map(self, table: MapTable) -> SqliteStateMap[Any, Any]:
        """The flushed version of a whole-table map (a new lineage)."""
        lin = Lineage(self, table, b"", fresh=False)
        return SqliteStateMap(lin.anchor, table)

    def empty_map(self, table: MapTable) -> SqliteStateMap[Any, Any]:
        """An empty map whose first flush replaces the whole table."""
        lin = Lineage(self, table, b"", fresh=True)
        return SqliteStateMap(lin.anchor, table)

    def anchor_set(self, table: SetTable, owner: bytes) -> SqliteStateSet[Any]:
        """The flushed version of one owner's set (a new lineage)."""
        lin = Lineage(self, table, owner, fresh=False)
        return SqliteStateSet(lin.anchor, table)

    def empty_set(self, table: SetTable, owner: bytes) -> SqliteStateSet[Any]:
        """An empty set for ``owner`` whose first flush replaces that owner's rows."""
        lin = Lineage(self, table, owner, fresh=True)
        return SqliteStateSet(lin.anchor, table)

    # -- point reads (anchor) ------------------------------------------------------------

    def read_value(self, table: MapTable, kb: bytes) -> Any:
        cols = ", ".join(c.split()[0] for c in table.columns)
        with self._lock:
            r = self._db.execute(
                f"SELECT {cols} FROM {table.name} WHERE key = ?", (kb,)
            ).fetchone()
        return DELETED if r is None else table.from_row(self, kb, r)

    def has_key(self, table: MapTable, kb: bytes) -> bool:
        with self._lock:
            r = self._db.execute(f"SELECT 1 FROM {table.name} WHERE key = ?", (kb,)).fetchone()
        return r is not None

    def has_member(self, table: SetTable, owner: bytes, mb: bytes) -> bool:
        with self._lock:
            r = self._db.execute(
                f"SELECT 1 FROM {table.name} WHERE owner = ? AND member = ?", (owner, mb)
            ).fetchone()
        return r is not None

    def existing_keys(self, table: MapTable, kbs: Sequence[bytes]) -> set[bytes]:
        """The keys of ``kbs`` present in the anchor (batched point reads)."""
        out: set[bytes] = set()
        with self._lock:
            for i in range(0, len(kbs), _IN_CHUNK):
                chunk = kbs[i : i + _IN_CHUNK]
                q = f"SELECT key FROM {table.name} WHERE key IN ({','.join('?' * len(chunk))})"
                out.update(r[0] for r in self._db.execute(q, chunk))
        return out

    def existing_members(self, table: SetTable, owner: bytes, mbs: Sequence[bytes]) -> set[bytes]:
        """The members of ``mbs`` in ``owner``'s anchor rows (batched)."""
        out: set[bytes] = set()
        with self._lock:
            for i in range(0, len(mbs), _IN_CHUNK):
                chunk = mbs[i : i + _IN_CHUNK]
                q = (
                    f"SELECT member FROM {table.name} WHERE owner = ?"
                    f" AND member IN ({','.join('?' * len(chunk))})"
                )
                out.update(r[0] for r in self._db.execute(q, (owner, *chunk)))
        return out

    def count_rows(self, table: MapTable | SetTable, owner: bytes) -> int:
        with self._lock:
            if isinstance(table, SetTable):
                r = self._db.execute(
                    f"SELECT count(*) FROM {table.name} WHERE owner = ?", (owner,)
                ).fetchone()
            else:
                r = self._db.execute(f"SELECT count(*) FROM {table.name}").fetchone()
        return int(r[0])

    # -- scans ---------------------------------------------------------------------------

    def _reader(self) -> sqlite3.Connection:
        if self._staging:
            # the rows being loaded are in the staging file, not where a reader looks
            raise RuntimeError("scan during a snapshot load")
        if self._readers:
            return self._readers.pop()
        db = _connect(self._path, _READER_CACHE_KIB)
        db.execute("PRAGMA query_only=1")
        self._open_readers[db] = None
        self._scan_locks[db] = _StoreLock()
        return db

    def _lease(self) -> tuple[ReaderLease, sqlite3.Connection]:
        """Lease a scan connection: the pool's pop and the lease that gives it back, masked.

        ``bracket``'s acquire runs masked (``withStateRef``, LedgerDB/V2.hs:623-633 at
        ouroboros-consensus 88ae3dbc; Haskell's ``allocate`` too), so no asynchronous
        exception lands between taking the connection and creating its lease: once this
        returns, ``release`` the lease, or drop it and its finaliser gives the connection
        back. Before part b a landing there lost the connection, leased and in its read
        transaction for good (it pinned the WAL). Under ``_lock`` (re-entered here).
        """
        with self._lock.masked():
            db = self._reader()
            return ReaderLease(self, db), db

    def _track(self, db: sqlite3.Connection, cur: sqlite3.Cursor) -> None:
        """Record a leased reader's scan cursor (``_close_readers`` must reset it)."""
        if db in self._open_readers:
            self._open_readers[db] = cur

    def _fetch(self, db: sqlite3.Connection, cur: sqlite3.Cursor, n: int) -> list[Any]:
        """The next ``n`` rows of a leased scan, stepped under its connection's lock.

        ``_close_readers`` (a fresh load's swap, on the loading thread) takes the same
        lock before it closes the cursor, so the close never lands while this thread is
        inside ``sqlite3_step``: CPython's cursor is not safe against that (a close from
        another thread during the step that returns ``SQLITE_DONE`` crashes the process;
        one during a row step is refused with "Recursive use of cursors", which left the
        connection open and pinning the WAL). Once closed, the next fetch raises
        ``sqlite3.ProgrammingError``: the scan fails instead of mixing in the new file.
        """
        lock = self._scan_locks.get(db)
        if lock is None:
            raise sqlite3.ProgrammingError("scan closed: a fresh load replaced the store")
        with lock:
            return cur.fetchmany(n)

    def scan(self, n: Node) -> Iterator[tuple[bytes, Any]]:
        """Every entry of version ``n`` in key order: the anchor's rows merged with its diffs.

        The diffs and the read snapshot are taken together under the lock, so a flush
        committed while the scan runs does not change what it yields.

        Store-internal. Today one scan holds one read transaction on its own connection
        until it is exhausted or dropped. It is NOT exempt from #209's rule that no read
        transaction outlives one call: every full iteration of a ``SqliteStateMap`` or
        ``SqliteStateSet`` comes here (``views``: ``ordered_items``, ``ordered``, and
        ``__iter__``/``keys``/``items``/``values`` on top of them), including the ledger
        CBOR encoder's (``encode_map`` and ``encode_set`` in ``binary/encoder.py`` stream a
        store view through ``ordered_items``/``ordered``). VNODE-597 (pinned, paged reads:
        one short read transaction per batch, with pre-images) converts this method.
        Only the epoch-boundary active-stake pass (``ledger._active_stake``, which has its
        own reader) and SNAP's bounded aggregation readers (``snapshots._read_parallel``)
        keep one transaction by design.
        """
        lin = n.lineage
        table = lin.table
        with self._lock:
            self._check_open()
            self._drain_released()
            over = sorted(lin.cumulative(n).items())
            if lin.fresh:
                return _merge(iter(()), over, None, self, None)
            pin = self._pin(table)
            lease, db = self._lease()
            try:
                db.execute("BEGIN")
                if isinstance(table, SetTable):
                    cur = db.execute(
                        f"SELECT member FROM {table.name} WHERE owner = ? ORDER BY member",
                        (lin.owner,),
                    )
                    convert = None
                else:
                    cols = ", ".join(c.split()[0] for c in table.columns)
                    cur = db.execute(f"SELECT key, {cols} FROM {table.name} ORDER BY key")
                    convert = table
                self._track(db, cur)
                first = cur.fetchmany(_FETCH)  # pins the read snapshot now
            except BaseException:
                lease.release()
                raise
        rows = _rows(first, lambda: self._fetch(db, cur, _FETCH))
        return _merge(rows, over, convert, self, lease, pin)

    def _pin(self, table: MapTable | SetTable) -> tuple[int, str, dict[bytes, int]] | None:
        """For a table whose rows hold views of a nested set: the generations they had."""
        nested = getattr(table, "nested", None)
        if nested is None:
            return None
        name = nested.name
        return (self._epoch, name, {o: g for (t, o), g in self._gens.items() if t == name})

    def _release(
        self,
        db: sqlite3.Connection,
        lease: ReaderLease | None = None,
        *,
        queued: bool = False,
    ) -> None:
        """Give a leased scan connection back to the pool (or close it): ``bracket``'s release.

        Its read transaction ends under the connection's scan lock, then the pool's
        hand-back runs masked (``with _lock.masked()``, m7.8.16b part b): the connection is
        either back in the pool (or closed) or still queued, never lost between the two.
        Both acquires are interruptible: if a linked failure or a cancel ends either wait
        (or lands between them) before the hand-back, the connection is queued in
        ``_released`` and the next holder of ``_lock`` releases it (``_drain_released``), as
        a finalised lease's is (question 32). A second release of a queued connection is
        the same steps: no transaction left to end, then the hand-back.

        Review of part b: nothing is let go of before it is held elsewhere. ``lease`` (an
        explicit ``ReaderLease.release``) keeps the connection until the masked hand-back
        or the queueing clears it, so a throw landing as this call starts leaves it with
        the lease, whose finaliser then gives it back. ``queued`` (``_drain_released``, a
        finaliser's ``_release_nowait``): the connection stays in ``_released`` until the
        masked hand-back takes it out; every such release runs under ``_lock``, so no two
        threads release one queued connection at once.
        """
        broken = False
        try:
            with self._scan_locks.get(db) or nullcontext():
                if db.in_transaction:
                    db.execute("COMMIT")
                # follow-up 2 (Elder, 2026-12-24): a mapped connection (``_read_parallel``) is
                # unmapped by its hand-back, the finaliser's and a queued one's included, so
                # none goes back to the pool mapped whatever interrupted the reads; redone
                # if this release is (it stays in ``_mapped`` until the reset has run)
                if db in self._mapped:
                    db.execute("PRAGMA mmap_size=0")
                    self._mapped.discard(db)
        except sqlite3.Error:  # closed under the scan (a fresh load swapped the file)
            broken = True
        except BaseException:
            if not queued:
                self._queue_release(db, lease)
            raise
        handed = False
        try:
            with self._lock.masked():
                handed = True
                if queued:
                    with suppress(ValueError):
                        self._released.remove(db)
                elif lease is not None:
                    lease._db = None
                if broken or self._closed or db not in self._open_readers:
                    self._open_readers.pop(db, None)
                    self._scan_locks.pop(db, None)
                    self._mapped.discard(db)
                    db.close()
                else:
                    self._open_readers[db] = None
                    self._readers.append(db)
                if self._maint_pending:  # this reader may have been the one pinning the WAL
                    self._maint_wake.set()
        except BaseException:
            if not handed and not queued:
                self._queue_release(db, lease)
            raise

    def _queue_release(self, db: sqlite3.Connection, lease: ReaderLease | None) -> None:
        """Queue ``db`` for the next holder of ``_lock``, taking it from ``lease`` first.

        The lease's slot is cleared and the connection appended with no point between them
        where an asynchronous exception can land (an attribute store, then one C call); a
        throw landing as this call starts leaves the connection with the lease.
        """
        if lease is not None:
            lease._db = None
        self._released.append(db)

    def _release_nowait(self, db: sqlite3.Connection) -> None:
        """A lease's finaliser: release ``db`` now only if no lock has to be waited for.

        Follow-up 4 (PR #208 question 32). The cyclic GC runs ``ReaderLease.__del__`` on
        whatever thread it is collecting on, which may hold ``_maint_lock`` (the step) or
        another scan's lock (``_fetch``) while a thread holding ``_lock`` waits for that lock
        (``close``, a fresh load's swap: the order is ``_lock`` -> ``_maint_lock`` and
        ``_lock`` -> scan lock). Waiting for ``_lock`` there would deadlock both, so this
        only tries the scan lock and ``_lock``; if either is held elsewhere the connection
        is queued and the next holder of ``_lock`` releases it (``_drain_released``). Both
        locks are re-entrant, so a finaliser run on the thread that holds them releases at
        once, as before. Until then the queued connection keeps its read transaction, as a
        lease not yet collected does.

        The only bare acquires of the store's locks (m7.8.16b part b): ``MaskedLock`` has no
        no-wait acquire (``_StoreLock.try_acquire``). So this keeps follow-up 5's
        restoration: the counts each lock had are restored on the way out, whatever lands
        where, in the redo pattern.
        """
        slock = self._scan_locks.get(db)
        # Follow-up 5: the counts each lock had, restored on the way out whatever lands where
        # (a finaliser runs on any thread, a cancelled maintenance loop's included)
        keep_scan = slock.held() if slock is not None else 0
        keep = self._lock.held()
        try:
            if slock is not None and not slock.try_acquire():
                self._released.append(db)
                return
            if not self._lock.try_acquire():
                self._released.append(db)
                return
            self._release(db)  # not ``queued``: no other thread holds it (question 41's cut)
        finally:
            landed: BaseException | None = None  # the redo pattern (top of the module)
            while True:
                try:
                    self._restore_held(slock, keep_scan, keep)
                except Exception:
                    if landed is None:
                        raise
                except BaseException as e:
                    landed = e
                    continue
                break
            if landed is not None:
                try:
                    raise landed
                finally:
                    landed = None  # no cycle through this frame (the redo pattern)

    def _restore_held(self, slock: _StoreLock | None, keep_scan: int, keep: int) -> None:
        self._lock.release_to(keep)
        if slock is not None:
            slock.release_to(keep_scan)

    def _drain_released(self) -> None:
        """Release the connections finalised leases queued (under ``_lock``).

        Review of part b: each stays queued until its masked hand-back takes it out
        (``_release(queued=True)``); popped first, a throw landing as ``_release`` started
        lost it, leased and in its read transaction (pinning the WAL) for good.
        """
        while self._released:
            try:
                db = self._released[0]
            except IndexError:  # appended and drained elsewhere meanwhile
                return
            # takes the scan lock after ``_lock``: the lock order
            self._release(db, queued=True)

    def _close_readers(self) -> None:
        """Close every scan connection, idle or leased (a leased scan then fails).

        A connection whose scan cursor is still alive only closes when that cursor is
        finalized (``sqlite3_close_v2``), and a pending read keeps its snapshot even
        after ``ROLLBACK``, so it would still pin the WAL: the cursor is closed first
        (which resets its statement), then the transaction ended, then the connection.
        Each under that connection's scan lock (``_fetch``): a scan on another thread
        finishes its current step first. The items are copied first: a lease collected
        during the loop releases its connection, which changes the dict.

        m7.8.16b part b: one connection at a time, masked (``_lock`` re-entered; the caller
        holds it). The wait for a scan lock is interruptible, so a linked failure can end
        the loop part way (the swap then keeps the old store); each connection is either
        closed and gone from the pool or untouched, never closed and still pooled.
        """
        for db, cur in list(self._open_readers.items()):
            with self._lock.masked():
                with self._scan_locks.get(db) or nullcontext():
                    if cur is not None:
                        with suppress(sqlite3.Error):
                            cur.close()
                    with suppress(sqlite3.Error):
                        if db.in_transaction:
                            db.execute("ROLLBACK")
                    db.close()
                self._open_readers.pop(db, None)
                self._scan_locks.pop(db, None)
                self._mapped.discard(db)
                if db in self._readers:
                    self._readers.remove(db)
        self._open_readers.clear()
        self._scan_locks.clear()
        self._mapped.clear()
        self._readers.clear()

    # -- loading (snapshot decode) -------------------------------------------------------

    def loading[T](
        self,
        body: Callable[[], T],
        *,
        fresh: bool,
        position: Callable[[], int] | None = None,
        consumed: Callable[[int], None] | None = None,
    ) -> T:
        """Run ``body()`` as a snapshot load, atomic: it replaces the store only if ``body`` returns.

        Returns what ``body`` returns. ``fresh``: the whole state is loaded into an empty
        store, written to the staging file and swapped in at the end (see the module
        docstring); the label is cleared. Otherwise (one table or one owner's set replaced in
        place) it is one transaction on the store. A ``loading`` inside ``body`` joins the
        outer load. Any failure leaves the store as it was; every view made before the load
        is invalidated either way.

        Input progress (a fresh load only): ``position`` (the decoder's ``offset``, given
        by the streaming decoders for their body) is read after every batch written to
        the staging file and passed to ``consumed`` (given by whoever owns the input,
        ``load.release_behind``: it drops the snapshot's pages the decoder has passed).
        Both hold for their body only.

        The body is a function, not a ``with`` block (m7.8.16b part b, Elder's decision 1,
        2026-12-24): Haskell's shape, a ``bracket`` whose body is a continuation
        (``withStateRef``, LedgerDB/V2.hs:623-633, and ``withForkerByRollback``,
        V2.hs:693-697, at 88ae3dbc). As a ``@contextmanager`` the load held ``_lock`` and its
        transaction across a ``yield``, and contextlib's ``__enter__``/``__exit__`` are Python
        frames a throw can land in before the generator is resumed: the generator then stayed
        suspended with the lock held (by a thread that may have ended) and the transaction
        open until it was collected. Now ``with self._lock:`` takes the lock (its release is
        the lock's C ``__exit__``) and every frame between it and the rollback handler is the
        store's own and on the stack, so a throw anywhere unwinds through the handler.
        """
        with self._lock:
            self._check_open()
            joined = self._in_load > 0
            saved = self._position, self._consumed
            try:
                if position is not None:
                    self._position = position
                if consumed is not None:
                    self._consumed = consumed
                if joined:
                    self._in_load += 1
                    try:
                        result = body()
                    finally:
                        self._in_load -= 1
                elif fresh:
                    result = self._staged_load(body)
                else:
                    result = self._in_place_load(body)
            finally:
                self._position, self._consumed = saved
        if not joined and not fresh:
            self.checkpoint()
        return result

    def _in_place_load[T](self, body: Callable[[], T]) -> T:
        """One table or one owner's set replaced in one transaction on the store (under ``_lock``).

        Follow-up 1 (Elder, 2026-12-24): the ``COMMIT`` is inside the ``try`` too (in the
        ``else`` a failed one left the transaction open), and the rollback is redone if an
        asynchronous exception lands in it. After a throw at the ``COMMIT``'s return the
        load is durable and only the caches are dropped: nothing else moves at the commit.
        """
        self._in_load = 1
        try:
            # review of m7.8.16b part b: ``BEGIN`` inside the ``try``; before it, a throw
            # landing at its return left the transaction open and ``_in_load`` set, and every
            # later flush raised "flush during a load"
            self._db.execute("BEGIN IMMEDIATE")
            self._invalidate()
            result = body()
            self._db.execute("COMMIT")
        except BaseException:
            landed: BaseException | None = None  # the redo pattern (top of the module)
            while True:
                try:
                    with self._lock.masked():  # a ``bracket`` release (the redo pattern)
                        self._forget_pool_names()
                        if self._db.in_transaction:
                            self._db.execute("ROLLBACK")
                        self._invalidate()
                except Exception:
                    if landed is None:
                        raise
                except BaseException as e:
                    landed = e
                    continue
                break
            if landed is not None:
                try:
                    raise landed
                finally:
                    landed = None  # no cycle through this frame (the redo pattern)
            raise
        finally:
            self._in_load = 0
        return result

    def _staged_load[T](self, body: Callable[[], T]) -> T:
        """A fresh load into the staging file, swapped in only if ``body`` returns (under ``_lock``).

        Follow-up 1 (Elder, 2026-12-24): one handler covers the load and the swap, redone if
        an asynchronous exception lands in it (the redo pattern). Unless the file was
        renamed, the old store stays as it was: its writer, its file generation (so its
        groups still read; before, a swap that failed, as on "WAL busy", left the new
        generation on the old file), no staging file, every view of the load invalidated.
        The swap moves the generation to the new file in the same masked section as the
        rename (``_swap_in``), so "renamed" is exactly ``self._file_gen == new_gen`` once the
        generation is back on the old file (``swapping``).

        Elder's decision 3 (2026-12-24): the handler's first statement puts the old writer
        and its generation back, with plain attribute stores, before any point a throw can
        land at (a C call's return, a function's start, a backward jump), so even a cleanup
        that two throws cut short (the residual, the module comment above ``_Wake``) leaves
        the writer on the store's file. On 78db443d that store was in the masked cleanup, and
        65 of the 250 residual cases of the fresh-load sweep left the writer on the staging
        connection, its reads disagreeing with every reader's.
        """
        stage = self._staging_path
        _remove_db_files(stage)
        live, live_gen = self._db, self._file_gen
        new_gen = self._next_file_gen
        sdb: sqlite3.Connection | None = None
        swapping = False
        try:
            # inside the ``try`` (follow-up 1): a connect that failed part way left the
            # staging file behind
            sdb = _connect_staging(stage)
            _init_schema(sdb, stage)
            sdb.execute("BEGIN")
            self._db, self._staging, self._staged_rows = sdb, True, 0
            self._file_gen, self._next_file_gen = new_gen, new_gen + 1
            self._in_load = 1
            self._invalidate()
            result = body()
            # every group this load built is part of the loaded state: the anchor's
            gids = [r[0] for r in sdb.execute("SELECT gid FROM frozen_groups ORDER BY gid")]
            self._set_anchor_groups(gids)
            sdb.execute("COMMIT")
            # the old store again until the rename (attribute stores: nothing lands between)
            self._db, self._file_gen, self._staging, self._in_load = live, live_gen, False, 0
            swapping = True
            self._swap_in(sdb, stage, new_gen)
        except BaseException:
            # decision 3: the old writer back first, with no point before it (once swapping,
            # ``_swap_in`` keeps the writer)
            if not swapping:
                self._db, self._file_gen = live, live_gen
            if not (swapping and self._file_gen == new_gen):  # not renamed: the old store
                landed: BaseException | None = None  # the redo pattern (top of the module)
                while True:
                    try:
                        with self._lock.masked():  # a ``bracket`` release (the redo pattern)
                            self._forget_pool_names()
                            if sdb is not None:
                                sdb.close()
                            _remove_db_files(stage)
                            self._invalidate()
                    except Exception:
                        if landed is None:
                            raise
                    except BaseException as e:
                        landed = e
                        continue
                    break
                if landed is not None:
                    try:
                        raise landed
                    finally:
                        landed = None  # no cycle through this frame (the redo pattern)
            raise
        finally:
            self._in_load = 0
            self._staging = False
        return result

    def _swap_in(self, sdb: sqlite3.Connection, stage: Path, new_gen: int) -> None:
        """Make the complete staging file the store: fsync, rename, fsync the directory.

        Before the rename the old store's WAL is folded back and every connection to it
        closed, so no WAL or shared-memory file of the old database is left beside the
        new one (SQLite would replay a leftover WAL into the new file).

        An ``OSError`` before the rename keeps the old store (the caller, ``_staged_load``,
        deletes the staging file); one after it (the directory fsync) leaves the new store
        open and raises ``FsError`` (``_fs_error``), chained from the ``OSError``.

        Follow-up 1 (Elder, 2026-12-24): the rename and the move of the file generation
        (``new_gen``) are one masked section, as are the writer's close and its flag: each
        is one C call and an attribute store, and a throw landing between them (at the C
        call's return) made the caller clean up a store that had been swapped, or left the
        closed writer in place. The writer's reopen is redone if a throw lands in it (the
        redo pattern): skipped, every later call failed on a closed connection.

        Elder's decision 2 (2026-12-24): every failure that keeps the old store hands its
        pending backlog back to maintenance (``_begin_maintenance``), in the ``finally``
        after the reopen. On 78db443d only "WAL busy" did; a throw or an error between
        ``_stop_maintenance`` and the busy check, or an ``OSError`` at the directory fsync
        before the rename, kept the old store with its backlog dropped (no step would fold it
        or drop its pages). ``pending`` is read before the stop, which clears it.
        """
        pending = self._maint_pending
        live, closed = self._db, False
        try:
            sdb.execute("PRAGMA journal_mode=WAL")  # the store's mode, kept in the header
            sdb.close()
            for suffix in _SIDE_FILES:
                Path(f"{stage}{suffix}").unlink(missing_ok=True)
            _fsync_path(stage)
            _drop_cached(stage)
            # the old file's pending maintenance goes with it: its WAL is folded back below
            self._stop_maintenance()
            self._close_readers()
            busy = live.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            if busy:  # a reader outside this store pins the WAL: keep the old store
                raise RuntimeError(f"{self._path}: WAL busy, the load was not swapped in")
            with self._lock.masked():
                live.close()
                closed = True
            for suffix in _SIDE_FILES:  # empty after the checkpoint and the last close
                Path(f"{self._path}{suffix}").unlink(missing_ok=True)
            # the removals are durable before the rename can be: after a power loss the
            # new file must never come back beside the old WAL (SQLite would replay it)
            _fsync_path(self._path.parent, directory=True)
            with self._lock.masked():
                os.replace(stage, self._path)
                self._file_gen = new_gen
            _fsync_path(self._path.parent, directory=True)
        except OSError as e:
            if self._file_gen != new_gen:  # the old store is intact: the error goes up as it is
                raise
            # The new store is in place but the rename may not be durable, so after a
            # power loss the old file can come back. An ``FsError``, as any fs-api
            # operation would raise: the node maps it to DatabaseCorruption (or DiskFull
            # / InsufficientPermissions, ``Exit.hs:141-145``). The clean marker is only
            # withheld for DatabaseCorruption (``Recovery.hs:66-74``), so the label is
            # checked against the snapshot on every open, not only an unclean one.
            raise _fs_error(e, self._path) from e
        finally:  # the new store, or the old one if the rename did not happen
            landed: BaseException | None = None  # the redo pattern (top of the module)
            while True:
                try:
                    if closed and self._db is live:
                        self._db = _connect(self._path, _PAGE_CACHE_KIB)
                    # decision 2: the old store kept and its backlog stopped: hand it back
                    # (idempotent: once handed back it is pending)
                    if pending and self._file_gen != new_gen and not self._maint_pending:
                        with self._lock.masked():
                            if not self._maint_pending:
                                self._begin_maintenance()
                except Exception:
                    if landed is None:
                        raise
                except BaseException as e:
                    landed = e
                    continue
                break
            if landed is not None:
                try:
                    raise landed
                finally:
                    landed = None  # no cycle through this frame (the redo pattern)

    def _invalidate(self) -> None:
        self._epoch += 1
        self._gens.clear()
        self._owners.clear()

    def load_map(self, table: MapTable, entries: Iterable[tuple[bytes, Any]]) -> int:
        """Replace ``table`` with ``entries`` (key blob, value); return the number of keys.

        Equal keys: the last one wins (``INSERT OR REPLACE``), as in ``Map.fromList``.
        """
        cols = len(table.columns)
        to_row = table.to_row
        sql = f"INSERT OR REPLACE INTO {table.name} VALUES (?{', ?' * cols})"

        def load() -> int:
            self._db.execute(f"DELETE FROM {table.name}")
            self._insert_rows(sql, ((kb, *to_row(v)) for kb, v in entries))
            if table.nested is not None:
                self._owners.pop(table.nested.name, None)
            return self.count_rows(table, b"")

        return self.loading(load, fresh=False)

    def load_set(self, table: SetTable, owner: bytes, members: Iterable[bytes]) -> int:
        """Replace ``owner``'s rows of ``table`` with ``members``; return the number kept."""

        def load() -> int:
            self._db.execute(f"DELETE FROM {table.name} WHERE owner = ?", (owner,))
            n = self._insert_rows(
                f"INSERT OR IGNORE INTO {table.name} VALUES (?, ?)", ((owner, m) for m in members)
            )
            self._owners.pop(table.name, None)
            return n if n >= 0 else self.count_rows(table, owner)

        return self.loading(load, fresh=False)

    def _insert_rows(self, sql: str, rows: Iterable[tuple[Any, ...]]) -> int:
        """``executemany``; in a fresh load, committed every ``LOAD_CHUNK_ROWS`` rows.

        Returns the rows changed (``rowcount``), or -1 if SQLite did not say.
        """
        cur = self._db.cursor()
        if not self._staging:
            cur.executemany(sql, rows)
            return cur.rowcount
        total = 0
        for batch in itertools.batched(rows, _LOAD_BATCH):
            cur.executemany(sql, batch)
            total = -1 if cur.rowcount < 0 or total < 0 else total + cur.rowcount
            self._staged_rows += len(batch)
            if self._staged_rows >= LOAD_CHUNK_ROWS:
                self._commit_chunk()
            if self._consumed is not None and self._position is not None:
                self._consumed(self._position())  # the input is consumed up to here
        return total

    def _commit_chunk(self) -> None:
        """End a fresh load's chunk: commit (no fsync), drop written pages from the cache."""
        self._db.execute("COMMIT")
        self._db.execute("BEGIN")
        self._staged_rows = 0
        _drop_cached(self._staging_path)

    # -- flush ---------------------------------------------------------------------------

    def flush(
        self,
        maps: Sequence[SqliteStateMap[Any, Any]] = (),
        sets: Mapping[SetTable, Mapping[bytes, Set[Any]]] | None = None,
        *,
        label: bytes | None = None,
        complete_sets: bool = True,
        groups: Iterable[int] | None = None,
        in_txn: Callable[[sqlite3.Connection], None] | None = None,
    ) -> None:
        """Write the given versions to SQLite in one transaction and make them the anchors.

        ``maps``: store-backed map versions (nested DRep delegator sets included).
        ``sets``: per relation, owner -> that owner's set in the flushed state (a view of
        this store, or any ``Set``, which replaces the owner's rows). With
        ``complete_sets`` every owner on disk that is not listed loses its rows (a
        retired pool). ``label`` tags the new anchor. ``groups``: the frozen table groups
        the new anchor refers to (its stake snapshots and DRep pulser tables; ``None``
        keeps the recorded ones). In the same transaction every registered group that
        neither the anchor nor a live handle refers to is dropped. ``in_txn`` (the sqlite
        UTxO backend, M7.6.3a) is called once with the writer connection, after the maps
        and sets and immediately before the label, so its writes commit or roll back with
        them; an exception from it rolls the whole flush back. The callback runs under the
        store lock, inside the commit transaction (before the anchor groups are recorded and
        the unreferenced groups collected and reaped), and must not open other connections
        or write ``meta``'s ``groups`` row (``groups`` does).

        Design provenance: the removed V1's ``flushLedgerDB`` = ``splitForFlushing`` +
        ``bsWrite`` (see ``changelog``). V2, the pinned flavour, has no flush; a version a
        forker pins must stay readable after a flush passes it (decision 1, M7.6.3).
        """
        with self._lock:
            started = time.monotonic()  # the driver's liveness is judged as of now (_tip_fold)
            self._check_open()
            if self._in_load:
                raise RuntimeError("flush during a load")
            self._drain_released()
            done: list[_Done] = []
            committed = False
            retired: list[int] = []
            # review of part b: ``BEGIN`` inside the ``try`` (a throw landing at its return left
            # the write transaction open, holding SQLite's write lock, and every later flush
            # failed at its ``BEGIN``), and the masked commit section too (``committed``)
            try:
                self._db.execute("BEGIN IMMEDIATE")
                for m in maps:
                    self._flush_map(m, done)
                for table, owners in (sets or {}).items():
                    for owner, s in owners.items():
                        done.append(self._flush_set(table, owner, s))
                    if complete_sets:
                        gone = self._disk_owners(table) - set(owners)
                        self._db.cursor().executemany(
                            f"DELETE FROM {table.name} WHERE owner = ?", ((o,) for o in gone)
                        )
                        for o in gone:
                            done.append((None, None, table.name, o, True, ()))
                        self._owners[table.name] = set(owners)
                if in_txn is not None:
                    in_txn(self._db)
                if label is not None:
                    self._set_label(label)
                if groups is not None:
                    self._set_anchor_groups(groups)
                retired = self._collect_groups(set(self.anchor_groups()))
                # The reap is the maintenance loop's (``reap_step``) while one is attached, as
                # Haskell's ``garbageCollect`` is the ``ledgerDbTaskWatcher``'s
                # (ChainDB/Impl/Background.hs:107-115, 321-342 at 88ae3dbc), off the commit; a
                # store with no loop reaps here, as it folds the WAL here (``_tip_fold``), so a
                # store nobody maintains never keeps its retired rows for good.
                if not self._maint_drivers:
                    self._reap(REAP_ROWS)
                # The commit and the move of the anchors as one masked section (m7.8.16b part b):
                # once the commit is durable the anchors must move before anything can raise, or
                # a version older than the new anchor would read its rows through stale diffs
                # instead of raising ``StaleVersionError``. Unmasked, an asynchronous exception
                # landing at the commit's return did exactly that, and the ``ROLLBACK`` after it
                # raised "no transaction is active" in place of the linked failure. The in-memory
                # switch is Haskell's ``atomically`` (the changelog's in ``flushLedgerDB``,
                # LedgerDB/V1.hs:481-494 at ouroboros-consensus@48e3c4c0d4^, inside the unmasked
                # body of ``withWriteLock``; the forker's in ``implForkerCommit``,
                # LedgerDB/V2/Forker.hs:127-161 at 88ae3dbc), which no ``throwTo`` can cut. Haskell
                # switches before its disk write; the store commits first (crash safety), so the
                # commit joins the uncuttable step. Measured: the anchors' move takes 0.006 ms
                # after a 20-key flush and 22 ms after a 200,000-key one (about 0.11 us a key).
                with self._lock.masked():
                    self._db.execute("COMMIT")
                    committed = True
                    bumped: set[tuple[str, bytes]] = set()
                    for _lin, _n, name, owner, changed, _keys in done:
                        if changed and (name, owner) not in bumped:
                            bumped.add((name, owner))
                            self._gens[(name, owner)] = self._gens.get((name, owner), 0) + 1
                    for lin, n, name, owner, _changed, keys in done:
                        if lin is not None and n is not None:
                            lin.advance_anchor(n, keys, self.stamp(name, owner))
            except BaseException:
                # not committed: a throw anywhere before the masked section, or an error of
                # the ``COMMIT`` itself; committed: the deferred throw, raised as the masked
                # section ends, after the anchors' move
                if not committed:
                    # follow-up 1 (Elder, 2026-12-24): the rollback in the redo pattern, so a
                    # throw landing in it (at ``_abort_flush``'s start, say) while an ordinary
                    # error is handled is raised after the rollback, not in place of it
                    landed: BaseException | None = None  # the redo pattern (top of the module)
                    while True:
                        try:
                            with self._lock.masked():  # a ``bracket`` release (the redo pattern)
                                self._abort_flush()
                        except Exception:
                            if landed is None:
                                raise
                        except BaseException as e:
                            landed = e
                            continue
                        break
                    if landed is not None:
                        try:
                            raise landed
                        finally:
                            landed = None  # no cycle through this frame (the redo pattern)
                raise
            # The boundary's WAL backlog is folded here only when no maintenance driver will
            # (none attached, or the WAL grew past ``MAINTENANCE_WAL_GROWTH``: ``_tip_fold``);
            # a partial ``checkpoint()`` with no backlog behind it is redone on the tip path.
            if retired and self._maint_drivers:
                self._maint_wake.set()  # a driver's next step reaps them (``reap_step``)
            drop = False
            if self._maint_pending:
                drop = self._tip_fold(started)
            elif self._checkpoint_retry:
                self._checkpoint_retry = not self._checkpoint_nowait()
        if drop:
            _drop_cached(self._path)  # the boundary's page drop, once, outside the lock

    def _abort_flush(self) -> None:
        """A flush that did not commit: roll its transaction back (under ``_lock``).

        Idempotent: the flush's handler redoes it if an asynchronous exception lands in it.
        """
        self._forget_pool_names()
        if self._db.in_transaction:
            self._db.execute("ROLLBACK")
        self._owners.clear()

    def _tip_fold(self, started: float) -> bool:
        """A tip flush with a backlog pending (under ``_lock``, after the commit): fold it here
        unless a driver will. Returns whether the boundary's page drop is now due.

        Follow-up 4 (PR #208 question 31). With a ``run_maintenance`` loop attached the step
        folds the backlog off the tip path and this only checks the bound: past
        ``MAINTENANCE_WAL_GROWTH`` of WAL growth since the hand-over (or since the last step
        that found a reader pinning the WAL, ``_rearm_wal_bound``) the tip path takes the
        backlog back (the automatic checkpoint on, then the fold below). With no driver it is
        follow-up 2's redone release: a no-wait ``TRUNCATE`` after every flush until one
        completes, then the boundary's page drop. Inside a bulk section the section's end
        releases instead, as before.

        Follow-up 5 (question 36): past the bound the backlog goes back to the tip path only
        if the driver has made no progress (``_maint_progress_at``) for
        ``MAINTENANCE_LIVENESS_S`` before this flush ``started`` (the store lock was taken).
        A healthy driver is woken instead: a single large flush (the boundary's reward
        flush, 500 MiB of WAL at 5.2 M accounts) no longer trips the bound on its own. As of
        the flush's start, because a driver cannot finish a step while the flush holds the
        store lock. Reaching the bound never refuses or blocks a commit; it only ever leads
        to a fold attempt, the driver's or the no-wait one below.

        Review of follow-up 5: a driver inside its step's checkpoint section
        (``_maint_in_step``) is live however long the section has run. A pass copies the
        whole backlog first (906 MiB at 5.2 M accounts) and may take longer than the window
        on a slow disk; judged by its last completed pass it looked stale mid-copy, and the
        backlog went back to the tip path for good (``_maint_overflow`` stays set), whose
        ``COMMIT`` then copied what the driver had not reached whenever it won SQLite's
        checkpoint lock between two passes. While a pass runs no other connection can
        checkpoint anyway (it holds that lock), so handing the backlog back gains nothing.
        A driver that never reaches a checkpoint (blocked outside the section) is still
        judged by its last pass.
        """
        if self._maint_drivers and not self._maint_overflow:
            if self._wal_bytes() - self._maint_wal_base <= MAINTENANCE_WAL_GROWTH:
                return False  # the driver's step folds it
            if self._maint_in_step or started - self._maint_progress_at <= MAINTENANCE_LIVENESS_S:
                self._maint_wake.set()  # a healthy driver: its next step folds it
                return False
            self._maint_overflow = True
            self._sync_autocheckpoint()
        if self._defer_release or not self._checkpoint_nowait():
            return False  # a bulk section, or a reader still pins the WAL: the next flush
        self._checkpoint_retry = False
        drop = self._drop_bulk_pages
        self._end_maintenance()
        return drop

    def _wal_bytes(self) -> int:
        try:
            return self._wal_path.stat().st_size
        except FileNotFoundError:
            return 0

    def _flush_map(self, m: SqliteStateMap[Any, Any], done: list[_Done]) -> None:
        if not isinstance(m, SqliteStateMap) or m.node.lineage.store is not self:
            raise TypeError(f"not a map of this store: {m!r}")
        n = m.node
        lin = n.lineage
        table: MapTable = lin.table
        cum = lin.cumulative(n)
        db = self._db
        nested = table.nested
        if lin.fresh:
            db.execute(f"DELETE FROM {table.name}")
            if nested is not None:
                # every owner's rows go: views of them (held in older values) go stale
                for o in self._disk_owners(nested):
                    done.append((None, None, nested.name, o, True, ()))
                db.execute(f"DELETE FROM {nested.name}")
                self._owners.pop(nested.name, None)
        dels = [(kb,) for kb, v in cum.items() if v is DELETED]
        cols = len(table.columns)
        to_row = table.to_row
        db.cursor().executemany(f"DELETE FROM {table.name} WHERE key = ?", dels)
        db.cursor().executemany(
            f"INSERT OR REPLACE INTO {table.name} VALUES (?{', ?' * cols})",
            ((kb, *to_row(v)) for kb, v in cum.items() if v is not DELETED),
        )
        if nested is not None and table.nested_set is not None:
            for kb, v in cum.items():
                if v is DELETED:
                    db.execute(f"DELETE FROM {nested.name} WHERE owner = ?", (kb,))
                    done.append((None, None, nested.name, kb, True, ()))
                else:
                    done.append(self._flush_set(nested, kb, table.nested_set(v)))
        done.append((lin, n, table.name, b"", lin.fresh or bool(cum), cum.keys()))

    def _flush_set(self, table: SetTable, owner: bytes, s: Set[Any]) -> _Done:
        db = self._db
        if (
            isinstance(s, SqliteStateSet)
            and s.node.lineage.store is self
            and s.table is table
            and s.owner == owner
        ):
            n = s.node
            lin = n.lineage
            cum = lin.cumulative(n)
            if lin.fresh:
                db.execute(f"DELETE FROM {table.name} WHERE owner = ?", (owner,))
            db.cursor().executemany(
                f"DELETE FROM {table.name} WHERE owner = ? AND member = ?",
                ((owner, mb) for mb, v in cum.items() if v is DELETED),
            )
            db.cursor().executemany(
                f"INSERT OR IGNORE INTO {table.name} VALUES (?, ?)",
                ((owner, mb) for mb, v in cum.items() if v is not DELETED),
            )
            return (lin, n, table.name, owner, lin.fresh or bool(cum), cum.keys())
        db.execute(f"DELETE FROM {table.name} WHERE owner = ?", (owner,))
        member_blob = table.member_blob
        db.cursor().executemany(
            f"INSERT OR IGNORE INTO {table.name} VALUES (?, ?)",
            ((owner, member_blob(x)) for x in s),
        )
        return (None, None, table.name, owner, True, ())

    def _disk_owners(self, table: SetTable) -> set[bytes]:
        o = self._owners.get(table.name)
        if o is None:
            o = {r[0] for r in self._db.execute(f"SELECT DISTINCT owner FROM {table.name}")}
            self._owners[table.name] = o
        return o

    # -- frozen table groups (stake snapshots, DRep pulser inputs) ------------------------

    def anchor_groups(self) -> list[int]:
        """The frozen groups the anchor (the last flushed version) refers to."""
        with self._lock:
            v = self._meta("groups")
        return [int(x) for x in bytes(v).split()] if v else []

    def _set_anchor_groups(self, gids: Iterable[int]) -> None:
        val = " ".join(str(g) for g in sorted(set(gids))).encode()
        self._db.execute("INSERT OR REPLACE INTO meta VALUES ('groups', ?)", (val,))

    def group_ids(self) -> list[int]:
        """Every registered group, live or not yet collected."""
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT gid FROM frozen_groups ORDER BY gid")]

    def _collect_groups(self, keep: Set[int]) -> list[int]:
        """Retire the registered groups not in ``keep`` and without a live handle.

        Runs inside the caller's write transaction. A handle is live while some version
        (a ``NewEpochState`` the LedgerDB, a forker or a test still holds) refers to it.
        A retired group's registry row is deleted and its tables join ``dead_tables``,
        whose rows ``_reap`` deletes over the following flushes.
        """
        gen = self._file_gen
        retired = []
        for gid, tables in self._db.execute("SELECT gid, tables FROM frozen_groups").fetchall():
            if gid in keep or self._groups.get((gen, gid)) is not None:
                continue
            self._db.executemany(
                "INSERT OR IGNORE INTO dead_tables VALUES (?)", ((t,) for t in str(tables).split())
            )
            self._db.execute("DELETE FROM frozen_groups WHERE gid = ?", (gid,))
            retired.append(gid)
        return retired

    def _reap(self, budget: int) -> int:
        """Delete up to ``budget`` rows of retired group tables; drop the emptied tables.

        Runs inside the caller's write transaction (``reap_step``'s, or a flush's when no
        maintenance loop is attached). Rows go in primary-key order (a
        prefix of the b-tree, so its leaf pages are freed in order); a table with no
        more than the remaining budget is dropped. Returns the rows deleted.
        """
        done = 0
        for (name,) in self._db.execute("SELECT name FROM dead_tables ORDER BY name").fetchall():
            if done >= budget:
                break
            exists = self._db.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
            ).fetchone()
            if exists is None:
                self._db.execute("DELETE FROM dead_tables WHERE name = ?", (name,))
                continue
            info = self._db.execute(f"PRAGMA table_info({name})").fetchall()
            pk = ", ".join(r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5]))
            left = budget - done
            nth = self._db.execute(
                f"SELECT {pk} FROM {name} ORDER BY {pk} LIMIT 1 OFFSET ?", (left,)
            ).fetchone()
            if nth is None:  # at most ``left`` rows remain: drop the table
                n = int(self._db.execute(f"SELECT count(*) FROM {name}").fetchone()[0])
                self._db.execute(f"DROP TABLE {name}")
                self._db.execute("DELETE FROM dead_tables WHERE name = ?", (name,))
                done += n
                continue
            marks = ", ".join("?" * len(nth))
            cur = self._db.execute(f"DELETE FROM {name} WHERE ({pk}) < ({marks})", nth)
            done += cur.rowcount
        return done

    def dead_tables(self) -> list[str]:
        """Tables of retired groups whose rows are not all deleted yet."""
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT name FROM dead_tables ORDER BY name")]

    def reap_step(self, budget: int | None = None) -> bool:
        """One reap step: delete up to ``budget`` rows (default ``REAP_ROWS``, read at the
        call) of retired group tables in their own transaction; ``True`` when no retired
        table is left.

        Haskell: ``implGarbageCollect`` (Storage/LedgerDB/V2.hs:348-355 at 88ae3dbc) prunes the
        ``LedgerSeq`` under ``ldbOpenHandlesLock`` and closes the pruned handles after it lets
        go (``Monad.join``); the ChainDB runs it in ``ledgerDbTaskWatcher``
        (ChainDB/Impl/Background.hs:107-115, 321-342), a linked watcher, never on the commit.
        Here the pruning is the flush's (``_collect_groups``, in its transaction) and the
        closing is this step, run by ``run_maintenance``. The rows are the store's, in one
        SQLite file with one writer, so the step writes on the writer connection under the
        store lock: a second connection would leave a tip flush behind SQLite's 5 s busy
        handler while a step runs, and one chunk of a cold reap took 13.9-32.8 s (M7.4.4,
        2026-12-29), so the flush would fail instead of waiting. The step's budget is the
        flush's was; tuning it waits with the commit gates (VNODE-780). A crash in a step
        loses nothing: the transaction is rolled back and the rows are reaped again.

        Not during a load (the store's connection is the staging file's). An asynchronous
        exception anywhere rolls the step back (the redo pattern, as ``flush``).
        """
        with self._lock:
            if self._closed or self._in_load or self._staging:
                return True
            if self._db.execute("SELECT 1 FROM dead_tables LIMIT 1").fetchone() is None:
                return True
            committed = False
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._reap(REAP_ROWS if budget is None else budget)
                with self._lock.masked():
                    self._db.execute("COMMIT")
                    committed = True
            except BaseException:
                if not committed:
                    landed: BaseException | None = None  # the redo pattern (top of the module)
                    while True:
                        try:
                            with self._lock.masked():  # a ``bracket`` release (the redo pattern)
                                if self._db.in_transaction:
                                    self._db.execute("ROLLBACK")
                        except Exception:
                            if landed is None:
                                raise
                        except BaseException as e:
                            landed = e
                            continue
                        break
                    if landed is not None:
                        try:
                            raise landed
                        finally:
                            landed = None  # no cycle through this frame (the redo pattern)
                raise
            return self._db.execute("SELECT 1 FROM dead_tables LIMIT 1").fetchone() is None

    def bulk_section[T](self, body: Callable[[], T]) -> T:
        """Run ``body()`` with ``_release_bulk_pages`` deferred to its end; return its result.

        The epoch boundary builds the new mark and the DRep pulser's copies back to
        back; the second reads the pages (accounts, instant stake) the first had cached,
        so the WAL checkpoint and the page-cache drop happen once, at the end. ``body``
        runs without ``_lock`` (its builds take it).

        A function, not a ``@contextmanager`` (Elder's decision 1, 2026-12-24; ``loading``):
        a throw in contextlib's frames left the generator suspended and the count raised,
        so no later build released its pages. The count is lowered in the redo pattern,
        masked, so a throw landing as the body ends cannot skip it.
        """
        entered = False
        try:
            with self._lock:
                self._defer_release += 1
                entered = True
            return body()
        finally:
            landed: BaseException | None = None  # the redo pattern (top of the module)
            while True:
                try:
                    with self._lock.masked():
                        if entered:
                            self._defer_release -= 1
                            entered = False
                except Exception:
                    if landed is None:
                        raise
                except BaseException as e:
                    landed = e
                    continue
                break
            if landed is not None:
                try:
                    raise landed
                finally:
                    landed = None  # no cycle through this frame (the redo pattern)
            with self._lock:
                if self._defer_release == 0 and self._release_pending:
                    self._release_pending = False
                    self._release_bulk_pages()

    def building[T](
        self,
        kind: str,
        ddl: Mapping[str, str],
        body: Callable[[Any], T],
        *,
        release: bool = True,
    ) -> T:
        """Create one frozen group's tables and run ``body(group)`` to fill them; its result.

        ``ddl``: table name suffix -> column definitions (``g<gid>_<suffix>``). One
        transaction (or the enclosing load's): a failure leaves no trace of the group.
        ``release``: afterwards, checkpoint the WAL and drop the file's cached pages
        (``_release_bulk_pages``); a caller that reads the new rows next does it later.
        A caller that needs the group afterwards returns it from ``body``.

        A function, not a ``@contextmanager`` (Elder's decision 1, 2026-12-24; ``loading``):
        a throw as contextlib's ``__enter__`` returned from the generator left ``_lock`` held
        and the build's transaction open (point 6 of the contextlib sweep on 25f0225d).
        """
        from vibe.cardano.ledger.state_store.snapshots import FrozenGroup

        with self._lock:
            self._check_open()
            own = self._in_load == 0
            committed = False
            try:
                # review of m7.8.16b part b: ``BEGIN`` inside the ``try``, and the commit with
                # the group's registration as one masked section, as the flush's (a throw at
                # the ``COMMIT``'s return made the ``ROLLBACK`` raise "no transaction is
                # active" in place of the throw, and left the committed group unregistered)
                if own:
                    self._db.execute("BEGIN IMMEDIATE")
                # never reuse the id of a group whose tables may still exist: registered
                # groups and retired ones not yet reaped (``dead_tables``: after a restart
                # the open retires the groups of versions it discarded, and the replay
                # rebuilds them before flushes have reaped the old tables); in this
                # process, never reuse an id at all (a dropped group's id stays retired)
                r = self._db.execute(
                    "SELECT coalesce(max(m), 0) + 1 FROM (SELECT max(gid) AS m FROM frozen_groups"
                    " UNION ALL SELECT max(CAST(substr(name, 2, instr(name, '_') - 2) AS INTEGER))"
                    " FROM dead_tables)"
                )
                gid = max(int(r.fetchone()[0]), self._next_gid)
                self._next_gid = gid + 1
                names = {suffix: f"g{gid}_{suffix}" for suffix in ddl}
                for suffix, cols in ddl.items():
                    self._db.execute(f"CREATE TABLE {names[suffix]} ({cols}) WITHOUT ROWID")
                self._db.execute(
                    "INSERT INTO frozen_groups VALUES (?, ?, ?, NULL, NULL)",
                    (gid, kind, " ".join(names.values())),
                )
                g = FrozenGroup(self, gid, kind, self._file_gen, names)
                result = body(g)
                with self._lock.masked():
                    if own:
                        self._db.execute("COMMIT")
                    committed = True
                    self._groups[(self._file_gen, gid)] = g
            except BaseException:
                if own and not committed:
                    # follow-up 1 (Elder, 2026-12-24): redone if a throw lands in it, as the
                    # flush's
                    landed: BaseException | None = None  # the redo pattern (top of the module)
                    while True:
                        try:
                            with self._lock.masked():  # a ``bracket`` release (the redo pattern)
                                self._forget_pool_names()
                                if self._db.in_transaction:
                                    self._db.execute("ROLLBACK")
                        except Exception:
                            if landed is None:
                                raise
                        except BaseException as e:
                            landed = e
                            continue
                        break
                    if landed is not None:
                        try:
                            raise landed
                        finally:
                            landed = None  # no cycle through this frame (the redo pattern)
                raise
            if own and release:
                self._release_bulk_pages()
        return result

    def _release_bulk_pages(self) -> None:
        """After a bulk transaction (a group built or dropped): checkpoint the WAL into the
        database and truncate it, then drop the file's clean pages from the page cache.

        A group's rows are written once and read rarely, and the node's memory is
        measured as cgroup ``memory.current``, which counts the page cache (decision 1):
        without this the pages of the WAL (as large as the transaction) and of the new
        tables stay charged until the kernel needs them (the same reasoning as a fresh
        load's ``_drop_cached``). The account pages the next blocks read come back on
        demand.

        A reader pinning the WAL makes the checkpoint partial, never an error, and never a
        wait: the busy handler (the connection's 5 s timeout, during which the store's
        lock is held) is off for it. The build's frames then stay in the WAL (a
        checkpoint stops at the oldest reader's end mark, https://www.sqlite.org/wal.html,
        "Concurrency"), and the rest of the release (the checkpoint, the truncation and
        the page drop after them) is handed to ``maintain``, which runs off the tip path
        (``_begin_maintenance``) when a ``run_maintenance`` loop is attached. Before
        follow-up 3 the next tip flush redid it, and SQLite's automatic checkpoint inside
        that flush's ``COMMIT`` copied the backlog too: 3.9-5.7 s at 5.2 M accounts (PR
        #208 question 17). With no loop attached that is still what happens
        (``_tip_fold``, follow-up 4): the WAL is then bounded by the next flush that finds
        no reader instead of growing until the next boundary.
        """
        if self._defer_release:
            self._release_pending = True
            return
        done = self._checkpoint_nowait()
        if self._drop_bulk_pages:
            _drop_cached(self._path)
        if self._staging:  # the staging file has no WAL; the live file's state is kept
            return
        if done:
            self._checkpoint_retry = False
            self._end_maintenance()  # a backlog left by an earlier boundary is folded too
        else:
            self._begin_maintenance()

    def open_group(self, gid: int) -> Any:
        """A handle on registered group ``gid`` (the anchor's, after a restart)."""
        from vibe.cardano.ledger.state_store.snapshots import FrozenGroup

        with self._lock:
            self._check_open()
            h = self._groups.get((self._file_gen, gid))
            if h is not None:
                return h
            r = self._db.execute(
                "SELECT kind, tables FROM frozen_groups WHERE gid = ?", (gid,)
            ).fetchone()
            if r is None:
                raise KeyError(f"no frozen group {gid}")
            names = {t.split("_", 1)[1]: t for t in str(r[1]).split()}
            h = FrozenGroup(self, gid, r[0], self._file_gen, names)
            self._groups[(self._file_gen, gid)] = h
            return h

    def set_group_totals(self, gid: int, total: int, size: int) -> None:
        """Record a group's ``Integer`` sum and row count, in the transaction that built it.

        A restart then reattaches the anchor's stake snapshots without scanning their
        tables (``snapshots.stored_snap_shot``): a scan would read every page and leave it
        in the page cache, which cgroup ``memory.current`` counts (decision 1).
        """
        with self._lock:
            self._db.execute(
                "UPDATE frozen_groups SET total = ?, size = ? WHERE gid = ?",
                (str(total), size, gid),
            )

    def group_totals(self, gid: int) -> tuple[int, int]:
        """The sum and row count ``set_group_totals`` recorded for group ``gid``."""
        with self._lock:
            self._check_open()
            r = self._db.execute(
                "SELECT total, size FROM frozen_groups WHERE gid = ?", (gid,)
            ).fetchone()
        if r is None or r[0] is None:
            raise KeyError(f"frozen group {gid} has no recorded totals")
        return int(r[0]), int(r[1])

    # -- the pool-id dictionary of the frozen groups' pool columns -----------------------

    def assign_pool_ids(self, pools: Iterable[bytes]) -> None:
        """Give each pool of ``pools`` (28-byte key hashes) an id in ``pool_ids``, if it has none.

        Inside the caller's write transaction (a group's build or a load): the ids commit
        with the rows that use them, and a rollback discards both. A group's pool column
        holds ``coalesce(id, hash)``: a pool the dictionary lacks keeps its hash, so the
        column is always exact (``pool_name``).
        """
        self._db.executemany(
            "INSERT OR IGNORE INTO pool_ids (pool) VALUES (?)", ((bytes(p),) for p in pools)
        )

    def pool_name(self, v: int | bytes, gen: int | None = None) -> Any:
        """The pool ``KeyHash`` a group's pool column holds (an id, or the hash itself).

        ``gen``: the file generation of the group the value was read from. An id means a
        pool of *that* file's ``pool_ids``, and a fresh load starts a new file with its
        own numbering, so a value of a replaced file raises ``StaleVersionError`` (as the
        group's other reads do) instead of naming whatever pool the new file gave that id.
        """
        if not isinstance(v, int):
            return v
        if gen is not None and gen != self._file_gen:
            raise StaleVersionError("frozen group: the store file was replaced (fresh load)")
        cached_gen, names = self._pool_names
        if cached_gen == self._file_gen and (k := names.get(v)) is not None:
            return k
        with self._lock:
            self._check_open()
            if gen is not None:
                self.check_group(gen)
            rows = self._db.execute("SELECT id, pool FROM pool_ids").fetchall()
            cached_gen, old = self._pool_names
            if cached_gen != self._file_gen:
                old = {}
            names = {i: old.get(i) or p for i, p in rows}
            self._pool_names = (self._file_gen, names)
        return names[v]

    def _forget_pool_names(self) -> None:
        """Drop the ``pool_ids`` cache (a rollback): replaced, never emptied in place."""
        self._pool_names = (-1, {})

    def check_group(self, gen: int) -> None:
        """Raise ``StaleVersionError`` unless a group of file generation ``gen`` is readable."""
        self._check_open()
        if gen != self._file_gen:
            raise StaleVersionError("frozen group: the store file was replaced (fresh load)")

    # -- housekeeping --------------------------------------------------------------------

    def checkpoint(self) -> bool:
        """Fold the WAL back into the database file and truncate it; ``True`` if it did.

        It never waits for a reader: the store's lock is held, so a busy wait (the
        connection's 5 s timeout) would stall every point read and flush with it. A
        reader pinning the WAL (a scan's read transaction) makes it partial; it returns
        ``False`` and is redone after each flush until one completes
        (``_checkpoint_retry``), unless a boundary backlog is pending, which ``maintain``
        folds (and so this one with it). An explicit call is the caller's choice to pay
        for the whole WAL, so a call that completes also completes a pending maintenance
        step (the page drop included).
        """
        with self._lock:
            if self._closed or self._in_load:
                return False
            self._drain_released()  # a queued lease may be the reader pinning the WAL
            done = self._checkpoint_nowait()
            self._checkpoint_retry = not done
            drop = done and self._maint_pending and self._drop_bulk_pages
            if done:
                self._end_maintenance()
        if drop:
            _drop_cached(self._path)
        return done

    def _checkpoint_nowait(self) -> bool:
        """A ``TRUNCATE`` checkpoint with the busy handler off; ``True`` if it completed."""
        return not _wal_checkpoint(self._db, "TRUNCATE")[0]

    # -- maintenance: the boundary's WAL backlog, off the tip path -------------------------

    @property
    def maintenance_pending(self) -> bool:
        """A boundary release was partial: its backlog waits for ``maintain``.

        With no driver attached, the next tip flush that finds no reader folds it instead.
        """
        return self._maint_pending

    def _begin_maintenance(self) -> None:
        """Hand the WAL backlog to ``maintain`` (under ``_lock``, on the writer).

        While a driver is attached (``run_maintenance``), SQLite's automatic checkpoint is
        turned off on the writer while the backlog is pending: it runs PASSIVE inside every
        ``COMMIT`` that finds the WAL at 1,000 pages or more (wal.html, "Automatic
        Checkpoint"), and the WAL keeps its frame count until it is reset, so the first tip
        ``COMMIT`` after the reader ends would copy the whole backlog (measured: a 153 MiB
        backlog went into the file inside one small commit). The tip's commits only append
        to the WAL meanwhile, which they do anyway: a WAL is not rewound before every frame
        in it is checkpointed (wal.html, "Concurrency"). With no driver it stays on and the
        next tip flush folds the backlog (``_tip_fold``, follow-up 4).
        """
        self._maint_pending = True
        self._maint_overflow = False
        self._maint_wal_base = self._wal_bytes()
        self._maint_progress_at = time.monotonic()  # a driver gets the liveness window to start
        self._maint_seq += 1
        self._sync_autocheckpoint()
        self._maint_wake.set()
        if self._maint_watch is None:  # follow-up 7: one stall watch per store, from now on
            self._start_stall_watch()

    def _start_stall_watch(self) -> None:
        """Start the store's stall watch (``_watch_for_stalls``; under ``_lock``, once per store).

        Review of follow-up 7: the watch is diagnostics only, so it must never change an
        outcome. This runs on the writer (a boundary release, the open's fold of a
        crash-left WAL), and ``Thread.start`` raises when the process cannot create a
        thread; that error left a committed boundary's ``bulk_section`` as a failure. A start
        that fails is logged once and not retried (the thread object stays, so later
        hand-overs skip it); the store then runs without a stall watch, liveness unchanged.
        ``test_a_stall_watch_that_cannot_start_never_fails_a_hand_over``.
        """
        self._maint_watch = threading.Thread(
            target=_watch_for_stalls,
            args=(weakref.ref(self),),
            name="state-store-stall-watch",
            daemon=True,
        )
        try:
            self._maint_watch.start()
        except Exception as e:  # diagnostics never fail the hand-over
            logger.warning(
                "%r: the maintenance stall watch could not start (%s); hung checkpoint "
                "sections will not be reported, liveness is unchanged",
                self,
                e,
            )

    def _end_maintenance(self) -> None:
        """The backlog is in the file: SQLite's automatic checkpoint back on (under ``_lock``)."""
        if self._maint_pending:
            self._maint_pending = False
            self._maint_overflow = False
            self._sync_autocheckpoint()

    def _sync_autocheckpoint(self) -> None:
        """Set the writer's automatic checkpoint for the current state (under ``_lock``).

        Off only while a backlog is pending, a driver is attached and the WAL has not grown
        past ``MAINTENANCE_WAL_GROWTH``; on (SQLite's default) otherwise. Run on every
        change of those, never per flush. Not on a closed store, nor during a fresh load
        (``self._db`` is then the staging file's; the swap sets the live writer's).
        """
        if self._closed or self._staging:
            return
        off = self._maint_pending and bool(self._maint_drivers) and not self._maint_overflow
        self._db.execute(f"PRAGMA wal_autocheckpoint={0 if off else _AUTOCHECKPOINT_PAGES}")

    def _rearm_wal_bound(self) -> None:
        """A step found a reader pinning the WAL (under ``_lock``): measure the bound from now.

        Review of follow-up 4. While a reader pins the WAL no checkpoint can fold the
        backlog, the step's nor the tip path's (wal.html, "Concurrency"), so the WAL growth
        meanwhile says nothing about the driver. Counted against ``MAINTENANCE_WAL_GROWTH``
        it turned the automatic checkpoint back on, and the first tip ``COMMIT`` after the
        reader ended copied the whole backlog with a healthy driver attached (question 17's
        stall). So a step that finds the WAL pinned moves the bound's base to the WAL's
        size now and, if a flush had tripped the bound meanwhile (the boundary's reward
        flush during the pin), turns the automatic checkpoint back off. A driver that makes
        no step (stuck) never re-arms it, nor does a step that fails for any other reason.
        """
        self._maint_wal_base = self._wal_bytes()
        if self._maint_overflow:
            self._maint_overflow = False
            self._sync_autocheckpoint()

    def _attach_maintenance_driver(self, driver: object | None = None) -> object:
        """A ``run_maintenance`` loop starts: the step, not the tip path, folds a backlog.

        Registers ``driver`` (a fresh token if ``None``) and returns it. Idempotent, and the
        automatic checkpoint is set in the same locked section, so a redo after an
        asynchronous exception leaves one registration (follow-up 5).
        """
        driver = object() if driver is None else driver
        with self._lock:
            self._maint_drivers.add(driver)
            if self._maint_pending:  # a driver that attaches late gets the liveness window
                self._maint_progress_at = time.monotonic()
            self._sync_autocheckpoint()
        self._maint_wake.set()  # look at once: a backlog may already be pending
        return driver

    def _detach_maintenance_driver(self, driver: object | None = None) -> None:
        """A ``run_maintenance`` loop ends (stop, close or an error): the tip path folds again.

        Idempotent (``None``: any one registration, for tests and probes that attach by hand).
        """
        with self._lock:
            if driver is not None:
                self._maint_drivers.discard(driver)
            elif self._maint_drivers:
                self._maint_drivers.pop()
            self._sync_autocheckpoint()

    def _end_driver(self, driver: object) -> None:
        """``run_maintenance``'s exit, by any means: the step's mark cleared, then detach.

        The loop thread holds no store lock between its sections (``run_maintenance``
        refuses to start under one). Until m7.8.16b part b an asynchronous exception that
        landed just after a ``with`` acquired one could leave it held, and this released
        it; with ``MaskedLock`` that cannot happen (the module docstring, "Locks").
        """
        self._leave_step()
        self._detach_maintenance_driver(driver)

    def _leave_step(self) -> None:
        """This thread's step has left its checkpoint section (``_maint_in_step``).

        Idempotent; it never clears another driver's mark, which may have been set since.
        """
        if self._maint_in_step == threading.get_ident():
            self._maint_in_step = 0

    def _note_progress(self) -> None:
        """A driver's checkpoint pass was not refused as busy (no lock: attribute stores only).

        ``_maint_marks`` is the stall watch's (follow-up 7); liveness reads only
        ``_maint_progress_at``.
        """
        self._maint_progress_at = time.monotonic()
        self._maint_marks += 1

    def stop_maintenance(self) -> None:
        """End this store's maintenance loops for good; never blocks.

        Every ``run_maintenance`` loop of this store returns: one that is waiting at once,
        one inside a step when the step ends (a step is not interrupted: its checkpoint is
        one C call, up to seconds). It does not wait for them: ``Thread.wait_thread`` (or
        ``join``) does. The stop is sticky (review of follow-up 5): a loop that starts
        afterwards, including one forked before the call whose thread had not yet reached
        ``run_maintenance``, returns at once, so ``stop_maintenance(); thread.wait_thread()``
        never hangs. Follow-up 5's stop was a generation the loop read as it started and
        such a loop missed it. With no driver left the tip path folds a pending backlog
        again (``_tip_fold``). ``close`` stops every loop too. A loop that must be stopped
        and later restarted on the same store takes its own ``stop`` event instead;
        ``stop.set()`` is seen within ``_MAINTENANCE_CANCEL_SLICE_S``.

        Why sticky (follow-up 7, PR #208 question 42, Elder 2026-12-23: keep it): S6 never
        restarts a loop on the same store (the LedgerDB stops the loop only to shut down),
        and a loop that must be replaced uses its own ``stop`` event, which a sticky stop
        leaves free. A stop that a starting loop cleared would bring back the race it fixed
        (a loop forked just before the call must still see it).
        """
        self._maint_stopped = True
        self._maint_wake.set()

    def _stop_maintenance(self) -> bool:
        """Before the file is replaced or closed (under ``_lock``): end the step for good.

        Waits for a step in progress (``_maint_lock``, taken after ``_lock``: the order is
        ``_lock`` -> ``_maint_lock``, and ``maintain`` never takes ``_lock`` while it holds
        ``_maint_lock``), closes its connection and invalidates its token. Returns whether
        a step was pending.
        """
        with self._maint_lock:
            self._maint_token += 1
            if self._maint_db is not None:
                self._maint_db.close()
                self._maint_db = None
        pending = self._maint_pending
        if not self._closed:
            self._end_maintenance()
        self._maint_pending = False
        self._maint_wake.set()
        return pending

    def maintain(self) -> bool:
        """One maintenance step; ``True`` when nothing is left pending.

        The boundary's backlog (a release a reader made partial) is checkpointed here, on
        a connection of its own and **outside the store lock**, so tip flushes and point
        reads go on meanwhile; ``flush`` never does it. Store-internal policy, no Haskell
        counterpart (Haskell's maps are in RAM, docs/specs/gaps/ledger.md, "sqlite under
        the account maps"). One step:

        1. ``PASSIVE`` checkpoint (wal_checkpoint_v2.html): copies every frame no reader
           still needs into the database file, without the writer lock (writers only
           append to the WAL, so they run meanwhile, wal.html "Concurrency") and without
           ever waiting: a reader that pins the WAL leaves it partial and the step returns
           ``False``, after re-arming the WAL bound (``_rearm_wal_bound``, review of
           follow-up 4). This is the long part (seconds at 5.2 M accounts).
           PASSIVE runs again until a pass copies at most ``_TAIL_FRAMES`` frames
           (``_passive_until_short``): a large commit that landed during the copy (the
           boundary's reward flush, a second build) is copied by a further pass, still
           without the writer lock (review of follow-up 3).
        2. Then a ``TRUNCATE`` checkpoint with no busy handler: it takes the writer lock
           only if free, copies the short tail committed since the last pass, rewinds the
           WAL and truncates it to zero bytes. A tip writer that wants the lock meanwhile
           waits for that short copy (its 5 s busy handler); if a writer or reader is
           busy, the step returns ``False`` and the next one retries.
        3. Under the store lock: SQLite's automatic checkpoint back on the writer, the
           pending flag cleared; then, outside it, the boundary's page drop
           (``_drop_cached``, the once-per-boundary drop the partial release could not
           finish: it only evicts clean cached pages, ``posix_fadvise(2)``, and leaves
           dirty or mapped ones, so no reader's data is lost, only re-read).

        Crash safety: a checkpoint never changes committed content. The WAL is synced
        before content moves into the database and the database is synced before the WAL
        is reset (wal.html, "Checkpoint"; ``synchronous=FULL`` on this connection too), and
        a crash before the reset replays the WAL over the file on the next open; the SIGKILL
        tests kill it mid-copy, after the copy and after the truncation.

        **Who calls it.** Nothing is wired into the node yet. The LedgerDB (S6, M7.6.3) runs
        ``run_maintenance`` in a linked thread of its ``ResourceRegistry``
        (``fork_linked_thread``, #177), as Haskell's ChainDB runs its background jobs
        (``launchBgTasks``, ``ChainDB/Impl/Background.hs``), so an error in the step takes
        the node down instead of dying silently. A caller may also call ``maintain``
        directly off the tip path (idle time, shutdown). Not under the store lock: the
        step takes ``_lock`` itself, only between its checkpoints. Follow-up 4: only a
        running ``run_maintenance`` turns the tip path's fold off (``_tip_fold``); a
        direct ``maintain`` call is a step, not a driver.

        Lock order: ``_lock`` -> ``_maint_lock`` (``_stop_maintenance``); this method takes
        ``_maint_lock`` alone (around its connection and the two checkpoints) and ``_lock``
        alone (to re-arm and to finish), never one inside the other, and its SQLite locks
        never wait. It starts without the store lock (follow-up 5): a driver keeps passing
        checkpoints, and so stays live (``MAINTENANCE_LIVENESS_S``), while a long flush holds
        the store lock. A finaliser's queued release is drained by the next tip flush, scan,
        ``checkpoint()`` or ``close`` (it was drained here too until follow-up 5; the loop
        thread now touches no lease).

        **Asynchronous exceptions** (follow-up 5): an ``AsyncCancelled`` (or any exception)
        landing anywhere in the step leaves the store consistent. The step holds no state
        of its own between its sections: the pending flag, the re-arm and the completion
        are changed only under ``_lock`` (the re-arm and the completion masked, m7.8.16b part
        b), a checkpoint never changes committed content, no store lock can be left held
        (``MaskedLock``), and on the way out the automatic checkpoint is set again for the
        current state. An interrupted
        completion can skip the boundary's page drop (memory only: the kernel reclaims the
        pages); the next step or tip fold finishes an interrupted fold.
        """
        try:
            return self._maintain_step()
        except BaseException:
            landed: BaseException | None = None  # the redo pattern (top of the module)
            while True:
                try:
                    self._unwind_step()
                except Exception:
                    if landed is None:
                        raise
                except BaseException as e:
                    landed = e
                    continue
                break
            if landed is not None:
                try:
                    raise landed from None
                finally:
                    landed = None  # no cycle through this frame (the redo pattern)
            raise

    def _unwind_step(self) -> None:
        """``maintain`` left by an exception: the step's mark cleared, the checkpoint reset."""
        self._leave_step()
        with self._lock:
            with suppress(sqlite3.Error):  # the original error matters more
                self._sync_autocheckpoint()

    def _maintain_step(self) -> bool:
        # Read without the store lock; the token is checked again under ``_maint_lock`` and the
        # sequence under ``_lock`` before anything is changed. The token first: a swap or a
        # close bumps it before it clears the pending flag (``_stop_maintenance``).
        token, seq = self._maint_token, self._maint_seq
        if self._closed or not self._maint_pending:
            return True
        with self._maint_lock:
            if token != self._maint_token or self._closed:  # the file was replaced or closed
                return True
            if self._maint_db is None:
                self._maint_db = _connect(self._path, _READER_CACHE_KIB)
            db = self._maint_db
            # live while here (``_tip_fold``); an exception leaving early is cleared by
            # ``maintain``'s unwind (``_leave_step``). The stall watch's mark first (follow-up 7,
            # question 43; a counter, no call), so the watch never takes this section for an
            # older one
            self._maint_marks += 1
            self._maint_in_step = threading.get_ident()
            complete, pinned = _passive_until_short(db, self._note_progress)
            if complete:
                complete = not _wal_checkpoint(db, "TRUNCATE")[0]
            self._maint_in_step = 0
        if not complete:
            if pinned:  # nothing could fold it: re-arm the bound (review of follow-up 4)
                # masked (m7.8.16b part b): the base and the automatic checkpoint move together
                with self._lock.masked():
                    if token == self._maint_token and not self._closed and self._maint_pending:
                        self._rearm_wal_bound()
            return False
        # masked (m7.8.16b part b): the pending flag and the automatic checkpoint change
        # together, as Haskell's background jobs change their ``TVar``s with ``atomically``
        with self._lock.masked():
            if token != self._maint_token or self._closed:
                return True
            if self._staging:  # ``self._db`` is the staging file's; the swap ends the step
                return False
            if seq != self._maint_seq:  # another partial release meanwhile: its frames may
                return False  # be past this step's copy; the next step takes them
            drop = self._drop_bulk_pages and self._maint_pending
            self._checkpoint_retry = False
            self._end_maintenance()
        if drop:
            _drop_cached(self._path)
        return True

    def run_maintenance(
        self, stop: threading.Event | None = None, *, poll: float = _MAINTENANCE_POLL_S
    ) -> None:
        """The body of the store's maintenance thread: ``maintain`` whenever it may complete.

        Wakes when a release hands over a backlog, when a scan ends (the reader that pinned
        the WAL may be gone) and when a flush finds the WAL past ``MAINTENANCE_WAL_GROWTH``.
        A step left incomplete (a reader, or a tip writer holding the writer lock at its
        final ``TRUNCATE``) is retried after 10 ms, doubling up to ``poll`` seconds, so a
        step that only missed a short write lands between two flushes; the wait while idle
        is ``poll``. Returns when the store closes, ``stop_maintenance`` is called or
        ``stop`` is set. An error in a step goes up (a linked thread then takes the node
        down). Never call it under the store lock (it refuses).

        **S6's recipe (stable API, follow-up 5).** In the LedgerDB's ``ResourceRegistry``
        (``vibe.core.resource_registry``):

        1. ``key, store = registry.allocate(lambda _rid: StateStore.open(state_dir),
           StateStore.close)``;
        2. ``thread = registry.fork_linked_thread("ledgerdb-maintenance",
           store.run_maintenance)``.

        Shutdown is the registry's close (``_release_all_by``): it cancels the threads
        first, newest first, within one ``THREAD_CANCEL_GRACE_S`` (1 s), then releases the
        resources newest first, so ``store.close`` runs after the loop has been cancelled.
        An idle loop ends within ``_MAINTENANCE_CANCEL_SLICE_S`` (it waits in slices: a
        cancel cannot interrupt a C call). A loop inside a step ends when the step's
        current checkpoint returns: past the grace the registry abandons the thread and
        closes the store, whose ``close`` waits for that checkpoint (``_maint_lock``),
        and the exception lands after it. To stop the loop without the registry, call
        ``stop_maintenance()`` and then ``thread.wait_thread()``: the stop is sticky, so it
        also stops a loop whose thread had not yet started (review of follow-up 5).

        Order does not matter for the registry's close: it cancels every thread before it
        releases any resource, so a loop forked before the store was allocated is still
        cancelled before ``store.close``. A store in an inner registry closed under a loop
        of an outer one ends the loop by itself (it returns, so nothing is delivered).
        Not covered: a leased scan that is never released (question 37) pins the WAL, and
        the driver, live (its passes are not refused), re-arms the bound behind it, so the
        WAL grows until the lease goes or the store closes.

        **Guarantees** under an ``AsyncCancelled`` (or any exception) landing at any point,
        attach and detach included: once the thread has ended, no driver of it is
        registered, the automatic checkpoint matches the state (on with no driver), no
        store lock is held by it, the next tip flush that finds no reader folds a pending
        backlog, committed rows are unchanged, and a new loop can attach and complete a
        step. It relies on the registry throwing one ``AsyncCancelled`` per thread
        (``_OSThread.cancel_thread``).

        **A cancel that lands in a finaliser** (follow-up 7, PR #208 question 41; the
        accepted loss is superseded by m7.8.16b). The cyclic garbage collector runs
        finalisers on whatever thread it collects on, this one included, and CPython
        swallows an exception raised in one ("Exception ignored in",
        ``sys.unraisablehook``). The registry throws such a swallowed cancel to the loop
        again, after the finaliser (``vibe.core.resource_registry``, "A throw that lands
        in a callback is delivered again"), so the loop ends with ``AsyncCancelled``,
        holding no store lock, with no driver left; if it returns first (a finaliser in a
        C call past the grace: the registry has abandoned it and closed the store), the
        cancel is still its outcome. The finaliser itself is cut off. If that finaliser was a scan
        lease's (``ReaderLease.__del__``) and the cancel landed before the release, the
        lease's connection is never released: it stays leased in its read transaction and
        pins the WAL. ``close`` closes only idle connections, so the pin outlives the
        close (a same-process reopen of the file starts with a backlog pending) until the
        closed store object is collected, or a fresh load's swap closes it first
        (``_close_readers``). It never leaves a lock held.
        ``test_a_cancel_swallowed_by_a_lease_finaliser_ends_the_loop_at_close``.

        **A hung checkpoint** (follow-up 7, question 43, Elder 2026-12-23: accept, with a
        warning). A step inside its checkpoint section is live however long the call runs,
        so a call that never returns keeps the backlog this driver's for good and no
        ceiling takes it away. Once the section has made no progress for
        ``MAINTENANCE_STALL_WARN_S`` (10 x ``MAINTENANCE_LIVENESS_S``), the store's stall
        watch (``_watch_for_stalls``, its own thread, no lock) logs one warning per stall.
        """
        if self._lock.owned() or self._maint_lock.owned():
            raise RuntimeError("run_maintenance under the store lock")
        driver = object()
        # Follow-up 4 (question 31): the loop is registered as the store's driver for exactly
        # as long as it runs. While it is, a pending backlog leaves the automatic checkpoint
        # off and the tip path to this loop; once it returns or raises, the next tip flush
        # folds the backlog again, so a driver that exits never leaves the WAL unbounded.
        # Follow-up 5: the attach is inside the ``try`` and the exit redone if interrupted, so
        # an asynchronous exception anywhere, attach and detach included, unregisters it.
        try:
            self._attach_maintenance_driver(driver)
            wait, retry = poll, _MAINTENANCE_RETRY_S
            while True:
                self._wait_for_wake(wait, stop)
                if not self._maintenance_runs(stop):
                    # pass the wake on: ``_Wake`` wakes one waiter, and every other loop of
                    # this store must see the stop (or the close) at once too
                    self._maint_wake.set()
                    return
                done = self.maintain()
                # ``garbageCollect`` after the snapshot request (``wNotify``,
                # Background.hs:337-342): the reap, a step at a time, between the folds
                done = self.reap_step() and done
                if done:
                    wait, retry = poll, _MAINTENANCE_RETRY_S
                else:
                    wait, retry = retry, min(retry * 2, poll)
        finally:
            landed: BaseException | None = None  # the redo pattern (top of the module)
            while True:
                try:
                    self._end_driver(driver)
                except Exception:
                    if landed is None:
                        raise
                except BaseException as e:
                    landed = e
                    continue
                break
            if landed is not None:
                try:
                    raise landed
                finally:
                    landed = None  # no cycle through this frame (the redo pattern)

    def _maintenance_runs(self, stop: threading.Event | None) -> bool:
        return not self._closed and not self._maint_stopped and (stop is None or not stop.is_set())

    def _wait_for_wake(self, wait: float, stop: threading.Event | None) -> None:
        """Wait at most ``wait`` seconds for a wake, in slices (a cancel lands between them)."""
        end = time.monotonic() + wait
        while self._maintenance_runs(stop):
            left = end - time.monotonic()
            if left <= 0 or self._maint_wake.wait(min(left, _MAINTENANCE_CANCEL_SLICE_S)):
                return

    def disk_bytes(self) -> int:
        """Database plus WAL and shared-memory files, in bytes."""
        total = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self._path}{suffix}")
            if p.exists():
                total += os.path.getsize(p)
        return total

    def _check_open(self) -> None:
        if self._closed:
            raise RuntimeError(f"{self._path}: store is closed")

    def close(self) -> None:
        """Close the store: end maintenance, close every idle connection and the writer.

        m7.8.16b part b: the waits in it are interruptible (``MaskedLock``: ``_lock``, then
        ``_maint_lock`` for a step in progress), so a linked failure can end a ``close`` part
        way, with the store already marked closed. A later call finishes it (every step is
        idempotent), which is what the registry's release of the store does next.
        """
        with self._lock:
            if self._close_done:
                return
            if not self._closed:
                self._closed = True
                self._epoch += 1
            self._stop_maintenance()  # wakes ``run_maintenance``, which then returns
            self._drain_released()  # closed now: each queued connection is closed
            for db in self._readers:
                db.close()
            self._readers.clear()
            self._db.close()
            self._close_done = True

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"StateStore({self._path.name})"


class ReaderLease:
    """A scan's read connection, given back to the pool exactly once.

    A generator's ``finally`` never runs if the generator is dropped before its first
    ``next`` (``zip`` over an empty map and a store map does that), which would leave
    the connection in its read transaction, pinning the WAL, until the garbage
    collector closed it. The lease also gives it back when it is collected; that path
    never waits for a lock (``StateStore._release_nowait``, follow-up 4), while an explicit
    ``release`` (the scan's own ``finally``) does, as before.
    """

    __slots__ = ("_db", "_store")

    def __init__(self, store: StateStore, db: sqlite3.Connection) -> None:
        self._store = store
        self._db: sqlite3.Connection | None = db

    def release(self) -> None:
        db = self._db
        if db is not None:
            # the lease keeps ``db`` until the release has handed it back or queued it
            # (review of m7.8.16b part b: cleared first, a throw landing as the call started
            # lost it in its read transaction)
            self._store._release(db, self)

    def __del__(self) -> None:
        db, self._db = self._db, None
        if db is not None:
            self._store._release_nowait(db)


def _rows(first: list[Any], fetch: Callable[[], list[Any]]) -> Iterator[Any]:
    batch = first
    while batch:
        yield from batch
        batch = fetch()


def _merge(
    rows: Iterator[Any],
    over: list[tuple[bytes, Any]],
    table: MapTable | None,
    store: StateStore,
    lease: ReaderLease | None,
    pin: tuple[int, str, dict[bytes, int]] | None = None,
) -> Iterator[tuple[bytes, Any]]:
    """Anchor rows (ascending key) merged with the cumulative diff (ascending key).

    ``pin`` (a table with nested sets, ``StateStore._pin``): a row's value holds a view
    of its owner's nested rows as they are when the value is built. Built after a flush
    that rewrote them, that view would show a newer version than the scan's, so the
    scan raises ``StaleVersionError`` instead (as the removed V1's ``RewindReadFwdError``
    did; see ``changelog`` for V2's behaviour).
    """
    try:
        from_row = None if table is None else table.from_row
        i = 0
        n_over = len(over)
        row = next(rows, None)
        while row is not None or i < n_over:
            if row is not None and (i >= n_over or row[0] < over[i][0]):
                kb = row[0]
                if from_row is None:
                    v: Any = True
                elif pin is None:
                    v = from_row(store, kb, row[1:])
                else:
                    with store._lock:
                        epoch, name, gens = pin
                        if store._epoch != epoch or store._gens.get((name, kb), 0) != gens.get(
                            kb, 0
                        ):
                            raise StaleVersionError(
                                f"{name}: rewritten by a flush while the scan ran"
                            )
                        v = from_row(store, kb, row[1:])
                yield kb, v
                row = next(rows, None)
                continue
            kb, v = over[i]
            i += 1
            if row is not None and row[0] == kb:
                row = next(rows, None)
            if v is not DELETED:
                yield kb, v
    finally:
        if lease is not None:
            lease.release()
