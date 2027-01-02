"""The V2 LedgerDB: environment, forkers by target, validation, garbage collection.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2.hs,
pin ``release-ouroboros-consensus-5.5.0.0``; line numbers below refer to that file).

Every method is synchronous and thread-safe. Published values (the
``LedgerSeq`` in a :class:`~vibe.cardano.storage.ledger_db.v2.publish.PublishCell`,
the previously-applied set) are read without a lock; opening a state
reference takes the L1 read lock (``ldbOpenHandlesLock``) so the handle it
duplicates cannot be closed under it; garbage collection, commit cleanup and
``close_db`` take the L1 write lock (lock order in
:mod:`~vibe.cardano.storage.ledger_db.v2.locks`).

Snapshots (m7.6.4b): ``mkInitDb``'s ``initFromSnapshot`` opens a backend
``StateRef`` from a snapshot, and the ``TestInternals`` take, wipe and truncate
snapshots through the ``SnapshotManager``. ``initialize`` and its replay are in
:mod:`vibe.cardano.storage.ledger_db.api`, the opener in
:mod:`vibe.cardano.storage.ledger_db.open_db`. Since m7.6.4d ``mkLedgerDb``
builds the ``SnapshotPolicy`` (``defaultSnapshotPolicy k lgrSnapshotPolicyArgs``),
traces ``ConfiguredSnapshotPolicy`` and creates the ``SnapshotRequestQueue``,
and ``tryTakeSnapshot`` selects immutable states and enqueues a request
(:mod:`vibe.cardano.storage.ledger_db.snapshot_policy`). The thread serving
the queue is the ChainDB's ``snapshotRunner`` (``chain_db.background.snapshot_runner``, m7.6.7c).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.fs.api import AllowExisting, AppendMode, with_file
from vibe.cardano.storage.ledger_db import snapshots as sn
from vibe.cardano.storage.ledger_db.api import (
    Diff,
    DiskSnapshot,
    ExceededRollback,
    GetForkerError,
    ImmutableTip,
    LedgerDbCfg,
    LedgerDbClosedDBError,
    LedgerDbPruneBeforeSlot,
    PointNotOnChain,
    PointTooOld,
    SnapshotFailure,
    SpecificPoint,
    StateRef,
    SuccessForkerAction,
    Target,
    TraceValidateEvent,
    ValidateArgs,
    ValidateResult,
    VolatileTip,
    WhereToTakeSnapshot,
    with_tip_forker,
)
from vibe.cardano.storage.ledger_db.args import (
    GetVolatileSuffix,
    LedgerDbArgs,
    default_query_batch_size,
)
from vibe.cardano.storage.ledger_db.forker import ApplyBlock, ForkerKey, validate
from vibe.cardano.storage.ledger_db.snapshot_policy import (
    ConfiguredSnapshotPolicy,
    SnapshotPolicy,
    SnapshotRequest,
    SnapshotRequestCompleted,
    SnapshotRequestQueue,
    SnapshotSelectorContext,
    default_snapshot_policy,
    new_snapshot_request_queue,
    snapshot_policy_info,
    snapshot_request_in_flight,
    try_enqueue_snapshot_request,
)
from vibe.cardano.storage.ledger_db.v2.backend import Resources
from vibe.cardano.storage.ledger_db.v2.forker import V2Forker
from vibe.cardano.storage.ledger_db.v2.ledger_seq import (
    LedgerSeq,
    close_ledger_seq,
    empty,
    prune,
    prune_to_imm_tip_only,
    reapply_then_push,
    tip_slot_measure,
)
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, ordered
from vibe.cardano.storage.ledger_db.v2.publish import CellTxn, PublishCell
from vibe.core.rwlock import RWLock

if TYPE_CHECKING:
    from vibe.cardano.consensus.blockchain_time import SlotLength

__all__ = [
    "NO_SNAPSHOTS",
    "LedgerDBEnv",
    "NoSnapshotManagerError",
    "V2InitDB",
    "V2LedgerDB",
    "V2TestInternals",
]


class NoSnapshotManagerError(Exception):
    """vibe-only: a snapshot was taken on a LedgerDB built without a ``SnapshotManager``.

    Haskell's ``mkInitDb`` always receives one; :data:`NO_SNAPSHOTS` stands in
    for the test callers that build a LedgerDB without snapshots.
    """


def _refuse_take(_suffix: str | None, _st: Any) -> None:
    raise NoSnapshotManagerError("this LedgerDB was built without a snapshot manager")


NO_SNAPSHOTS: sn.SnapshotManager[Any] = sn.SnapshotManager(
    list_snapshots=list,
    delete_snapshot_if_temporary=lambda _ds: None,
    take_snapshot=_refuse_take,
)
"""vibe-only: a ``SnapshotManager`` that lists nothing and refuses to take a snapshot."""


class LedgerDBEnv[L]:
    """The open LedgerDB's state.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerDBEnv`` (V2.hs:466-507).
    """

    def __init__(
        self,
        lseq: LedgerSeq[L],
        cfg: LedgerDbCfg,
        resolve_block: Callable[[RealPoint], Any],
        query_batch_size: int,
        resources: Resources[L],
        get_volatile_suffix: GetVolatileSuffix,
        tracer: Callable[[Any], None],
        has_fs: Any = None,
        *,
        snapshot_policy: SnapshotPolicy,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.seq: PublishCell[LedgerSeq[L]] = PublishCell(lseq)
        self.has_fs = has_fs  # ``ldbHasFS``
        self.prev_applied: frozenset[RealPoint] = frozenset()
        self.prev_applied_lock = threading.Lock()
        self.next_forker_key = 0
        self.next_forker_key_lock = threading.Lock()
        self.tracer = tracer
        self.cfg = cfg
        self.resolve_block = resolve_block
        self.query_batch_size = query_batch_size
        self.open_handles_lock = RWLock()
        self.resources = resources
        self.get_volatile_suffix = get_volatile_suffix
        self.snapshot_policy = snapshot_policy  # ``ldbSnapshotPolicy``
        # ``getMonotonicTime`` (IOLike); a test passes a fake clock.
        self.clock = clock
        # ``ldbLastSuccessfulSnapshotRequestedAt``: ``Nothing`` until a request completes.
        self.last_successful_snapshot_requested_at: float | None = None
        self.last_snapshot_lock = threading.Lock()

    @property
    def ops(self) -> ApplyBlock[L, Any]:
        """The ledger's ``ApplyBlock`` dictionary (``ledgerDbCfg``)."""
        return self.cfg.ledger_db_cfg


class V2LedgerDB[L, Blk, Hdr]:
    """The V2 LedgerDB record (``implMkLedgerDb``) over a ``LedgerDBHandle``.

    ``snap_manager`` and ``snapshot_queue`` are ``implMkLedgerDb``'s other two
    arguments; without a queue, one is made with the delay range of the
    environment's policy, as ``mkLedgerDb`` does.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implMkLedgerDb`` (V2.hs:168-196).
    """

    def __init__(
        self,
        env: LedgerDBEnv[L],
        snap_manager: sn.SnapshotManager[Any] = NO_SNAPSHOTS,
        snapshot_queue: SnapshotRequestQueue | None = None,
    ) -> None:
        self._env: LedgerDBEnv[L] | None = env
        self._state_lock = threading.Lock()
        self._snap_manager = snap_manager
        if snapshot_queue is None:
            snapshot_queue = new_snapshot_request_queue(
                env.snapshot_policy.on_disk_snapshot_delay_range
            )
        self._snapshot_queue = snapshot_queue

    # --- handle -------------------------------------------------------------------

    def _get_env(self) -> LedgerDBEnv[L]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.getEnv`` (V2.hs:550-559)."""
        env = self._env
        if env is None:
            raise LedgerDbClosedDBError("the LedgerDB is closed")
        return env

    def _volatile(self, env: LedgerDBEnv[L]) -> LedgerSeq[L]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.getVolatileLedgerSeq`` (V2.hs:594-599)."""
        cut = env.get_volatile_suffix.get_volatile_suffix()
        return cut(env.seq.value)

    @property
    def env(self) -> LedgerDBEnv[L]:
        """vibe-only: the open environment (tests and the ChainDB wiring)."""
        return self._get_env()

    @contextmanager
    def publish_txn(self) -> Iterator[CellTxn[LedgerSeq[L]]]:
        """vibe-only: a transaction on the LedgerDB's own cell, for ``forker_commit``.

        The ChainDB (6.6) publishes through its own cell instead.
        """
        with self._get_env().seq.transaction() as txn:
            yield txn

    # --- STM reads ------------------------------------------------------------------

    def get_volatile_tip(self) -> L:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implGetVolatileTip`` (V2.hs:263-267)."""
        return self._volatile(self._get_env()).current()

    def get_immutable_tip(self) -> L:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implGetImmutableTip`` (V2.hs:269-273)."""
        return self._volatile(self._get_env()).anchor()

    def get_past_ledger_state(self, point: Any) -> L | None:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implGetPastLedgerState`` (V2.hs:275-284)."""
        return self._volatile(self._get_env()).get_past_ledger_at(point)

    def get_header_state_history(self) -> Any:
        """The volatile sequence's header states, anchor included, each with its tip's slot time.

        The times come from one ``hardForkSummary`` of the current (tip) state's
        ledger state, which covers every tip slot of the sequence (Property 17.1
        of the Consensus report, as the Haskell comment says). The ledger config
        is the ``ExtLedgerCfg``'s ``configLedger``, which the V2 LedgerDB holds in
        its ``ApplyBlock`` dictionary (``ext_ledger_cfg``, :mod:`..ext_ledger`).
        Only an ``ExtLedgerState`` LedgerDB has header states.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implGetHeaderStateHistory`` (V2.hs:286-308).
        """
        return self.header_state_history_reader()()

    def header_state_history_reader(self) -> Callable[[], Any]:
        """vibe-only: read the volatile sequence now; build its :meth:`get_header_state_history` when called.

        The read is the STM half of ``implGetHeaderStateHistory`` (one
        reference to the immutable ``LedgerSeq``); the build, a pure function
        of that sequence, runs outside whatever lock the caller read it
        under. The ChainDB reads it together with ``cdbChain``
        (:func:`vibe.cardano.storage.chain_db.query.get_current_chain_and_header_state_history`).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implGetHeaderStateHistory`` (V2.hs:286-308).
        """
        from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
        from vibe.cardano.consensus.header_validation import (
            HeaderStateHistory,
            mk_header_state_with_time_from_summary,
        )

        env = self._get_env()
        lseq = self._volatile(env)
        ledger_cfg = env.ops.ext_ledger_cfg.top_level_config.ledger  # type: ignore[attr-defined]

        def build() -> Any:
            summary = hard_fork_summary(ledger_cfg, lseq.current().ledger_state)  # type: ignore[attr-defined]

            def with_time(st: Any) -> Any:
                return mk_header_state_with_time_from_summary(summary, st.header_state)

            return HeaderStateHistory(
                with_time(lseq.anchor()), tuple(with_time(r.state) for r in lseq.refs)
            )

        return build

    def get_prev_applied(self) -> AbstractSet[RealPoint]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implGetPrevApplied`` (V2.hs:343-344)."""
        return self._get_env().prev_applied

    # --- state refs and forkers -------------------------------------------------------

    def _open_state_ref(
        self, env: LedgerDBEnv[L], project: Callable[[LedgerSeq[L]], StateRef[L] | GetForkerError]
    ) -> StateRef[L] | GetForkerError:
        """Project a ``StateRef`` from the volatile sequence and duplicate its handle.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.openStateRef`` (V2.hs:609-619).
        """
        with ordered(LockLevel.L1_OPEN_HANDLES, env.open_handles_lock.read()):
            st = project(self._volatile(env))
            if isinstance(st, (PointNotOnChain, PointTooOld)):
                return st
            return StateRef(st.state, st.tables.duplicate())

    @contextmanager
    def _with_state_ref(
        self, env: LedgerDBEnv[L], project: Callable[[LedgerSeq[L]], StateRef[L]]
    ) -> Iterator[StateRef[L]]:
        """``openStateRef``, then close the duplicated handle however the body ends.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.withStateRef`` (V2.hs:623-633), at ``t ~ Solo``.
        """
        st = self._open_state_ref(env, project)
        assert isinstance(st, StateRef)
        try:
            yield st
        finally:
            st.tables.close()

    def _open_state_ref_at_target(
        self, env: LedgerDBEnv[L], target: int | Target
    ) -> StateRef[L] | GetForkerError:
        """``target`` is a ``Target`` or a number of blocks to roll back from the tip.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.openStateRefAtTarget`` (V2.hs:635-665).
        """

        def project(lseq: LedgerSeq[L]) -> StateRef[L] | GetForkerError:
            if isinstance(target, VolatileTip):
                return lseq.current_handle()
            if isinstance(target, ImmutableTip):
                return lseq.anchor_handle()
            if isinstance(target, SpecificPoint):
                pt = target.point
                rolled = lseq.rollback(pt)
                if rolled is None:
                    if tip_slot_measure(pt) < tip_slot_measure(lseq.anchor_tip()):
                        return PointTooOld(None)
                    return PointNotOnChain()
                return rolled.current_handle()
            n = target
            rolled_n = lseq.rollback_n(n)
            if rolled_n is None:
                return PointTooOld(
                    ExceededRollback(rollback_maximum=lseq.max_rollback(), rollback_requested=n)
                )
            return rolled_n.current_handle()

        return self._open_state_ref(env, project)

    def _new_forker(self, env: LedgerDBEnv[L], st: StateRef[L]) -> V2Forker[L]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.newForker`` (V2.hs:714-747)."""
        with ordered(LockLevel.L3_LEAF, env.next_forker_key_lock):
            key = ForkerKey(env.next_forker_key)
            env.next_forker_key = (env.next_forker_key + 1) % 65536  # Word16
        return V2Forker(
            env.ops.get_tip,
            st,
            key,
            env.open_handles_lock,
            env.query_batch_size,
            env.tracer,
        )

    def open_forker_at_target(self, target: Target) -> V2Forker[L] | GetForkerError:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.openNewForkerAtTarget`` (V2.hs:667-679)."""
        env = self._get_env()
        st = self._open_state_ref_at_target(env, target)
        if isinstance(st, (PointNotOnChain, PointTooOld)):
            return st
        return self._new_forker(env, st)

    def with_forker_by_rollback[R](
        self, n: int, k: Callable[[V2Forker[L]], R]
    ) -> R | GetForkerError:
        """Run ``k`` on a forker ``n`` blocks back from the tip, closing it afterwards.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.withForkerByRollback`` (V2.hs:681-697).
        """
        env = self._get_env()
        st = self._open_state_ref_at_target(env, n)
        if isinstance(st, (PointNotOnChain, PointTooOld)):
            return st
        frk = self._new_forker(env, st)
        try:
            return k(frk)
        finally:
            frk.forker_close()

    # --- validation and GC ---------------------------------------------------------------

    def _add_prev_applied(self, env: LedgerDBEnv[L], points: Sequence[RealPoint]) -> None:
        if not points:
            return
        with ordered(LockLevel.L3_LEAF, env.prev_applied_lock):
            env.prev_applied = env.prev_applied | frozenset(points)

    def validate_fork(
        self,
        trace: Callable[[TraceValidateEvent], None],
        block_cache: Mapping[bytes, Blk],
        num_rollbacks: int,
        hdrs: Sequence[Hdr],
        on_success: SuccessForkerAction[L],
    ) -> ValidateResult:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implValidate`` (V2.hs:310-341)."""
        env = self._get_env()
        return validate(
            env.cfg.ledger_db_cfg_compute_ledger_events,
            ValidateArgs(
                resolve=env.resolve_block,
                validate_config=env.cfg.ledger_db_cfg,
                add_prev_applied=lambda ps: self._add_prev_applied(env, ps),
                prev_applied=lambda: env.prev_applied,
                with_forker_at_from_tip=self.with_forker_by_rollback,
                on_success=on_success,
                trace=trace,
                block_cache=block_cache,
                num_rollbacks=num_rollbacks,
                hdrs=hdrs,
            ),
        )

    def garbage_collect(self, slot: int) -> None:
        """Forget previously-applied points and states older than ``slot``.

        The prune is swapped in under the L1 write lock and its handles closed
        after it; then the backend is given the new anchor's ``StateRef``
        (state and tables) to fold up to, which it may defer
        (:meth:`~vibe.cardano.storage.ledger_db.v2.backend.Resources.compact_to`).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implGarbageCollect`` (V2.hs:348-355).
        """
        env = self._get_env()
        with ordered(LockLevel.L3_LEAF, env.prev_applied_lock):
            env.prev_applied = frozenset(p for p in env.prev_applied if p.slot >= slot)
        with ordered(LockLevel.L1_OPEN_HANDLES, env.open_handles_lock.write()):
            close = env.seq.modify(lambda s: prune(LedgerDbPruneBeforeSlot(slot), s))
        close()
        env.resources.compact_to(env.seq.value.anchor_handle())

    def backend_maintenance(self) -> Callable[[], None] | None:
        """The backend's background job (:meth:`Resources.maintenance`), for ``launch_bg_tasks``.

        vibe-only: no field of Haskell's ``LedgerDB`` record (API.hs:290-353).
        """
        return self._get_env().resources.maintenance()

    def try_take_snapshot(self) -> None:
        """Select the immutable states the policy wants snapshotted and enqueue a request.

        Nothing happens while a request is queued or being served
        (``snapshotRequestInFlight``). Otherwise, under the L1 read lock (the
        sequence cannot be garbage-collected meanwhile), the volatile suffix
        is dropped, the selector gets the distinct tip slots of the anchor and
        the remaining states (``Origin`` left out) and the time since the
        last completed request, and for each chosen slot the anchor of
        ``prune (LedgerDbPruneBeforeSlot (slot + 1))``, the newest immutable
        state at or before that slot, is duplicated. The request is enqueued
        with :func:`try_enqueue_snapshot_request`; if another request got in
        first, the duplicated handles are closed. Nothing is written here:
        the queue's server runs ``write_snapshots`` (the ChainDB's
        ``snapshotRunner``, m7.6.7c), which takes the snapshots without a
        suffix, closes the handles, records the request time as the last
        successful one, trims to ``onDiskNumSnapshots`` and traces
        ``SnapshotRequestCompleted``.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implTryTakeSnapshot`` (V2.hs:357-441).
        """
        env = self._get_env()
        queue = self._snapshot_queue
        if snapshot_request_in_flight(queue):
            return
        now = env.clock()
        with ordered(LockLevel.L3_LEAF, env.last_snapshot_lock):
            last = env.last_successful_snapshot_requested_at
        time_since_last = None if last is None else now - last
        handles: list[tuple[int, StateRef[L]]] = []
        with ordered(LockLevel.L1_OPEN_HANDLES, env.open_handles_lock.read()):
            states = env.seq.value
            vol_suffix = env.get_volatile_suffix.get_volatile_suffix()(states)
            lseq = states.drop_newest(len(vol_suffix))
            immutable_slots: list[int] = []
            for st in (lseq.anchor(), *(r.state for r in lseq.refs)):
                m = tip_slot_measure(lseq.get_tip(st))
                # ``nubOrd`` (EBBs share a slot with their successor) without ``Origin``.
                if m >= 0 and m not in immutable_slots[-1:]:
                    immutable_slots.append(m)
            snapshot_slots = env.snapshot_policy.on_disk_snapshot_selector(
                SnapshotSelectorContext(time_since_last, tuple(immutable_slots))
            )
            for slot in snapshot_slots:
                _close, kept = prune(LedgerDbPruneBeforeSlot(slot + 1), lseq)
                ref = kept.anchor_handle()
                handles.append((slot, StateRef(ref.state, ref.tables.duplicate())))
        if not handles:
            return
        enqueued = try_enqueue_snapshot_request(
            queue,
            SnapshotRequest(
                requested_at=now,
                slots=tuple(slot for slot, _ in handles),
                write_snapshots=lambda: self._write_snapshots(env, now, handles),
            ),
        )
        if not enqueued:
            # A request got in after the check: nobody will serve ours.
            for _slot, h in handles:
                h.tables.close()

    def _write_snapshots(
        self, env: LedgerDBEnv[L], now: float, handles: Sequence[tuple[int, StateRef[L]]]
    ) -> None:
        """Take the snapshots, close their handles, then record, trim and trace.

        Like Haskell's, it does not bracket the handles: an exception before
        they are closed ends the node anyway.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implTryTakeSnapshot``'s ``write`` (V2.hs:422-433).
        """
        from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent

        for _slot, h in handles:
            self._snap_manager.take_snapshot(None, h)
            h.tables.close()
        with ordered(LockLevel.L3_LEAF, env.last_snapshot_lock):
            env.last_successful_snapshot_requested_at = now
        sn.trim_snapshots(
            self._snap_manager.list_snapshots,
            self._snap_manager.delete_snapshot_if_temporary,
            env.snapshot_policy.on_disk_num_snapshots,
        )
        env.tracer(LedgerDBSnapshotEvent(SnapshotRequestCompleted()))

    @property
    def snapshot_request_queue(self) -> SnapshotRequestQueue:
        """The queue ``try_take_snapshot`` puts its requests on; usable after ``close_db``.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.snapshotRequestQueue`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:343-346), set by ``implMkLedgerDb`` (V2.hs:193).
        """
        return self._snapshot_queue

    def close_db(self) -> None:
        """Close every handle of the sequence and release the backend; idempotent.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implCloseDB`` (V2.hs:443-459).
        """
        with ordered(LockLevel.L3_LEAF, self._state_lock):
            env, self._env = self._env, None
        if env is None:
            return
        with ordered(LockLevel.L1_OPEN_HANDLES, env.open_handles_lock.write()):
            close_ledger_seq(env.seq.value)
        env.resources.release_resources()


class V2TestInternals[L, Blk]:
    """Test-only operations of a V2 LedgerDB.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.mkInternals`` (V2.hs:198-252).
    """

    __test__ = False

    def __init__(
        self, ldb: V2LedgerDB[L, Blk, Any], snap_manager: sn.SnapshotManager[Any] = NO_SNAPSHOTS
    ) -> None:
        self._ldb = ldb
        self._snap_manager = snap_manager

    def _prune_ledger_seq(self, env: LedgerDBEnv[L]) -> None:
        close = env.seq.modify(prune_to_imm_tip_only)
        close()
        env.resources.compact_to(env.seq.value.anchor_handle())

    def _push_and_commit(self, frk: Any, state: L, diffs: Diff) -> None:
        frk.forker_push(state, diffs)
        with self._ldb.publish_txn() as txn:
            cleanup = frk.forker_commit(txn)
        cleanup()

    def wipe_ledger_db(self) -> None:
        """Delete every temporary snapshot (``destroySnapshots``); permanent ones stay.

        Like Haskell's it does not look at the LedgerDB, so it works after close.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.mkInternals`` ``wipeLedgerDB = destroySnapshots snapManager`` (V2.hs:219).
        """
        sn.destroy_snapshots(self._snap_manager)

    def take_snapshot_now(self, where: WhereToTakeSnapshot, suffix: str | None) -> None:
        """Snapshot the anchor (``TakeAtImmutableTip``) or the tip (``TakeAtVolatileTip``) now.

        The state's handle is duplicated for the write and closed afterwards
        (``withStateRef``), so the handle count is unchanged. Nothing is
        written at ``Origin`` or when the name is listed already.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.mkInternals`` ``takeSnapshotNOW`` (V2.hs:209-218).
        """
        env = self._ldb.env

        def select(lseq: LedgerSeq[L]) -> StateRef[L]:
            if where is WhereToTakeSnapshot.TakeAtImmutableTip:
                return lseq.anchor_handle()
            return lseq.current_handle()

        with self._ldb._with_state_ref(env, select) as st:
            self._snap_manager.take_snapshot(suffix, st)

    def push(self, state: L, diffs: Diff) -> None:
        """Push on the tip, commit, and prune to the tip only.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.push`` (V2.hs:221-227), in ``mkInternals``.
        """
        env = self._ldb.env
        with with_tip_forker(self._ldb) as frk:
            self._push_and_commit(frk, state, diffs)
            self._prune_ledger_seq(env)

    def reapply_then_push_now(self, blk: Blk) -> None:
        """Reapply ``blk`` on the tip, commit, and prune to the tip only.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.reapplyThenPushNOW`` (V2.hs:228-243), in ``mkInternals``.
        """
        env = self._ldb.env
        with with_tip_forker(self._ldb) as frk:
            st = frk.forker_get_ledger_state()
            vals = frk.forker_read_tables(env.ops.get_block_key_sets(blk))
            st2, diffs = env.ops.tick_then_reapply(
                env.cfg.ledger_db_cfg_compute_ledger_events, blk, st, vals
            )
            self._push_and_commit(frk, st2, diffs)
            self._prune_ledger_seq(env)

    def truncate_snapshots(self) -> None:
        """Truncate the ``state`` file of every listed snapshot to zero bytes.

        Only ``state``: ``tables`` and ``meta`` are kept. The file is opened
        ``AppendMode AllowExisting``, so a snapshot without one gets an empty
        ``state``.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implIntTruncateSnapshots`` (V2.hs:257-261), ``truncateSnapshots`` (V2.hs:220).
        """
        fs = self._ldb.env.has_fs

        def truncate(ds: Any) -> None:
            with with_file(
                fs, sn.snapshot_to_state_path(ds), AppendMode(AllowExisting.ALLOW_EXISTING)
            ) as h:
                fs.h_truncate(h, 0)

        sn.snapshots_map_m_(self._snap_manager, truncate)

    def close_ledger_db(self) -> None:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.implCloseDB`` (V2.hs:443-459)."""
        self._ldb.close_db()

    def get_num_ledger_tables_handles(self) -> int:
        """One handle for the anchor plus one per state.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.getNumLedgerTablesHandles`` (V2.hs:244-247), in ``mkInternals``.
        """
        return 1 + self._ldb.env.seq.value.max_rollback()


class V2InitDB[L, Blk]:
    """How the V2 LedgerDB is built at startup.

    ``project_ledger_state`` is ``ledgerState`` (``currentTip = ledgerState .
    current``); for a ledger type without the projection it is the identity.
    ``snap_manager`` is the ``SnapshotManager`` ``mkInitDb`` receives; the
    default (:data:`NO_SNAPSHOTS`) serves the callers that never snapshot.
    ``clock`` is the LedgerDB's ``getMonotonicTime`` (a test passes a fake
    one). ``slot_length_at_tip`` is ``slotLengthAtTip`` (V2.hs:150-161): by
    default the last era's slot length in the ``hardForkSummary`` of the
    tip's ledger state, for the ``ExtLedgerState`` dictionary
    (:class:`~vibe.cardano.storage.ledger_db.ext_ledger.ExtLedgerApplyBlock`);
    for a test ledger without a hard-fork history it is ``None`` unless one is
    given.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.mkInitDb`` (V2.hs:76-166).
    """

    def __init__(
        self,
        args: LedgerDbArgs,
        resolve_block: Callable[[RealPoint], Blk],
        get_volatile_suffix: GetVolatileSuffix,
        resources: Resources[L],
        project_ledger_state: Callable[[L], Any] = lambda s: s,
        *,
        snap_manager: sn.SnapshotManager[Any] = NO_SNAPSHOTS,
        clock: Callable[[], float] = time.monotonic,
        slot_length_at_tip: Callable[[L], SlotLength | None] | None = None,
    ) -> None:
        self._args = args
        self._resolve = resolve_block
        self._get_volatile_suffix = get_volatile_suffix
        self._resources = resources
        self._project = project_ledger_state
        self._snap_manager = snap_manager
        self._clock = clock
        self._slot_length_at_tip = slot_length_at_tip

    @property
    def _ops(self) -> ApplyBlock[L, Blk]:
        return self._args.lgr_config.ledger_db_cfg

    def init_from_genesis(self) -> LedgerSeq[L]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.initFromGenesis`` (V2.hs:93-96), in ``mkInitDb``."""
        state, values = self._args.lgr_genesis()
        sr = self._resources.create_and_populate_state_ref_from_genesis(state, values)
        return empty(self._ops.get_tip, sr)

    def init_from_snapshot(
        self, snapshot: DiskSnapshot
    ) -> SnapshotFailure | tuple[LedgerSeq[L], RealPoint]:
        """``openStateRefFromSnapshot v2Tracer codec lgrHasFS res ds``, then a one-state ``LedgerSeq``.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.initFromSnapshot`` (V2.hs:97-106), in ``mkInitDb``.
        """
        a = self._args
        res = self._resources.open_state_ref_from_snapshot(
            a.lgr_tracer, a.lgr_snapshot_codec, a.lgr_has_fs, snapshot
        )
        if not isinstance(res, tuple):
            return res
        sr, pt = res
        return empty(self._ops.get_tip, sr), pt

    def init_reapply_block(self, cfg: LedgerDbCfg, blk: Blk, db: LedgerSeq[L]) -> LedgerSeq[L]:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.reapplyThenPush`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:235-245)."""
        new = reapply_then_push(cfg, blk, db)
        self._resources.compact_to(new.anchor_handle())
        return new

    def current_tip(self, db: LedgerSeq[L]) -> Any:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.currentTip`` (V2.hs:108), in ``mkInitDb``."""
        return self._project(db.current())

    def _slot_length_at(self, state: L) -> SlotLength | None:
        """``slotLengthAtTip``: the last era's ``eraSlotLength`` in the tip's ``hardForkSummary``.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.mkInitDb``'s ``slotLengthAtTip`` (V2.hs:150-161).
        """
        if self._slot_length_at_tip is not None:
            return self._slot_length_at_tip(state)
        from vibe.cardano.storage.ledger_db.ext_ledger import ExtLedgerApplyBlock

        ops = self._ops
        if not isinstance(ops, ExtLedgerApplyBlock):
            return None
        from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary

        ledger_cfg = ops.ext_ledger_cfg.top_level_config.ledger
        summary = hard_fork_summary(ledger_cfg, state.ledger_state)  # type: ignore[attr-defined]
        return summary.eras[-1].era_params.era_slot_length

    def mk_ledger_db(
        self, db: LedgerSeq[L]
    ) -> tuple[V2LedgerDB[L, Blk, Any], V2TestInternals[L, Blk]]:
        """Build the environment, the snapshot policy and queue, and the LedgerDB record.

        ``ConfiguredSnapshotPolicy`` (the policy info with the slot length at
        the tip) is traced on the LedgerDB tracer before the queue is made.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.mkLedgerDb`` (V2.hs:109-145), in ``mkInitDb``.
        """
        from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent

        a = self._args
        k = a.lgr_config.ledger_db_cfg_sec_param
        snapshot_policy = default_snapshot_policy(k, a.lgr_snapshot_policy_args)
        a.lgr_tracer(
            LedgerDBSnapshotEvent(
                ConfiguredSnapshotPolicy(
                    snapshot_policy_info(
                        k, a.lgr_snapshot_policy_args, self._slot_length_at(db.current())
                    )
                )
            )
        )
        snapshot_queue = new_snapshot_request_queue(snapshot_policy.on_disk_snapshot_delay_range)
        env = LedgerDBEnv(
            db,
            a.lgr_config,
            self._resolve,
            default_query_batch_size(a.lgr_query_batch_size),
            self._resources,
            self._get_volatile_suffix,
            a.lgr_tracer,
            a.lgr_has_fs,
            snapshot_policy=snapshot_policy,
            clock=self._clock,
        )
        ldb: V2LedgerDB[L, Blk, Any] = V2LedgerDB(env, self._snap_manager, snapshot_queue)
        # ``implMkLedgerDb h snapManager snapshotQueue``: the internals reach the manager.
        return ldb, V2TestInternals(ldb, self._snap_manager)
