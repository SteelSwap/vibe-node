"""Ouroboros.Consensus.Mempool.Update -- adding, removing and syncing (m7.8.7a).

Haskell: ``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Mempool/Update.hs``
(``Update.hs`` below; ouroboros-consensus 5.5.0.0, cardano-node 11.2.4), over
:mod:`vibe.cardano.mempool.internal_state` (``Impl/Common.hs``).

**Locks.** The state is one ``TMVar`` (``mp_env_state_var``), taken by every
writer with ``withTMVar``/``withTMVarAnd`` (``vibe.core.stm.with_tmvar_and``)
and read by readers. Adders first queue in one or two FIFO ``MVar ()``
(:class:`FifoMVar`): GHC serves blocked ``takeMVar`` callers in arrival
order, and that order is what makes the mempool fair to large txs
(``Test.Consensus.Mempool.Fairness``). All three are brackets on
``vibe.core.resource_registry.general_bracket`` (m7.8.7c): taken and given
back masked, so a cancel of the adding thread cannot leave one held, and
interruptible while they wait.

**Timeouts.** Haskell runs the validation under ``timeout mempoolTimeoutHard``,
which interrupts it. Python cannot interrupt a running computation, so the
hard limit is checked once the validation returns (and, for the test path's
injected duration, the simulated delay stops at the limit, as Haskell's
``timeout`` cuts its ``threadDelay``). ``docs/specs/gaps/mempool.md``
records the difference.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.ledger.supports_mempool import (
    ApplyTxErrException,
    TxMeasure,
    WhetherToIntervene,
)
from vibe.cardano.mempool.api import (
    AddTxOnBehalfOf,
    DiffTimeMeasure,
    ExnMempoolTimeout,
    ForgeInUnknownSlot,
    MempoolMeasure,
    MempoolSize,
    MempoolTxAdded,
    MempoolTxRejected,
)
from vibe.cardano.mempool.internal_state import (
    FallingEdgeWith,
    InternalState,
    MempoolEnv,
    MempoolForker,
    MempoolRejectedByLedger,
    MempoolRejectedByTimeoutSoft,
    RevalidateTxsResult,
    RisingEdge,
    TraceMempoolAddedTx,
    TraceMempoolAttemptingAdd,
    TraceMempoolCapacityChanged,
    TraceMempoolManuallyRemovedTxs,
    TraceMempoolRejectedTx,
    TraceMempoolRemoveTxs,
    TraceMempoolSynced,
    TraceMempoolSyncNotNeeded,
    TraceMempoolTipMovedBetweenSTMBlocks,
    is_forker_error,
    is_mempool_size,
    mempool_measure_zero,
    revalidate_txs_for,
    revalidate_txs_for_delta,
    show_diff_time,
    tick_ledger_state,
    validate_new_transaction,
)
from vibe.cardano.mempool.txseq import measure_le, split_after_ticket_no, to_list, to_size
from vibe.cardano.network.block import point_hash
from vibe.core.resource_registry import general_bracket
from vibe.core.stm import (
    BLOCKING,
    TMVar,
    Transaction,
    TVar,
    atomically,
    check,
    read_tmvar,
    with_tmvar,
    with_tmvar_and,
)

__haskell_module__ = "Ouroboros.Consensus.Mempool.Update"

__all__ = [
    "PRODUCTION_ADD_TX",
    "SYNC_DELTA_CAP",
    "SYNC_MAX_ITERS",
    "FifoMVar",
    "ForkerVar",
    "NotEnoughSpaceLeft",
    "NotProcessed",
    "Processed",
    "ProductionAddTx",
    "TestingAddTx",
    "TransactionProcessed",
    "do_add_tx",
    "impl_add_tx",
    "impl_remove_txs_even_if_valid",
    "impl_sync_with_ledger",
    "pure_try_add_tx",
]

#: ``syncDeltaCap``: at most this many delta txs are reapplied under the lock (Update.hs:514-520).
SYNC_DELTA_CAP = 256
#: ``syncMaxIters``: rounds of off-lock delta revalidation before committing anyway (Update.hs:522-527).
SYNC_MAX_ITERS = 8


# ---------------------------------------------------------------------------
# MVars
# ---------------------------------------------------------------------------


class FifoMVar:
    """An ``MVar ()`` used as a lock, served first come first served, as GHC serves ``takeMVar``.

    :meth:`with_mvar` is ``withMVar fifo $ \\() -> body``. A waiter queues a
    ticket and blocks in an STM ``retry`` until the lock is free and its
    ticket is first. Haskell: ``withMVar`` of ``StrictMVar`` (io-classes
    ``strict-mvar``) on the two FIFOs of ``MempoolEnv`` (Common.hs:285-286).

    ``withMVar`` is a bracket (GHC base: ``mask $ \\restore -> do { a <-
    takeMVar m; b <- restore (io a) `onException` putMVar m a; putMVar m a;
    return b }``), so here it is ``vibe.core.resource_registry.general_bracket``
    (m7.8.7c): the take and the put run masked, the body unmasked. A ``throwTo``
    (a cancel, a linked failure) that arrives while the lock is being taken or
    given back lands once that is done, and the lock is given back whatever
    the body does. The wait is interruptible, as a blocking ``takeMVar`` is
    under ``mask``: the throw ends it and the waiter leaves the queue.
    """

    __slots__ = ("_next", "_state")

    def __init__(self) -> None:
        # (held, queue of waiting tickets)
        self._state = TVar((False, ()))
        # ``next`` of an ``itertools.count`` is one C call: no lock needed.
        self._next = itertools.count()

    def with_mvar[A](self, body: Callable[[], A]) -> A:
        """``withMVar fifo (\\() -> body)``: hold the lock while ``body`` runs."""
        return general_bracket(self._take, self._put, lambda _: body())[0]

    def _take(self) -> None:
        """``takeMVar``, masked: queue, then wait (interruptibly) to be first and the lock free."""
        ticket = next(self._next)

        def enqueue(tx: Transaction) -> None:
            held, queue = tx.read(self._state)
            tx.write(self._state, (held, (*queue, ticket)))

        def acquire(tx: Transaction) -> None:
            held, queue = tx.read(self._state)
            check(not held and queue[0] == ticket)
            tx.write(self._state, (True, queue[1:]))

        def leave(tx: Transaction) -> None:
            held, queue = tx.read(self._state)
            tx.write(self._state, (held, tuple(t for t in queue if t != ticket)))

        atomically(enqueue, max_retries=BLOCKING)
        try:
            atomically(acquire, max_retries=BLOCKING)
        except BaseException:
            # Interrupted while waiting (or a signal handler raised): nothing is
            # held; leave the queue so the next waiter is not held up.
            atomically(leave, max_retries=BLOCKING)
            raise

    def _put(self, _resource: None, _exit_case: object) -> None:
        """``putMVar fifo ()``, masked."""

        def release(tx: Transaction) -> None:
            _, queue = tx.read(self._state)
            tx.write(self._state, (False, queue))

        atomically(release, max_retries=BLOCKING)


class ForkerVar:
    """The ``StrictMVar m (ReadOnlyForker m LedgerState blk)`` of ``MempoolEnv`` (Common.hs:270).

    :meth:`read` is ``readMVar``; :meth:`swap` is ``modifyMVar_`` closing the
    old forker (Update.hs:682). The ``MVar`` is a ``TMVar``, and ``swap`` is
    ``vibe.core.stm.with_tmvar``, a ``generalBracket`` as ``modifyMVar_`` is
    one (m7.8.7c): a cancel during the swap leaves a forker in the variable,
    the new one if the old was closed, the old one if not.
    """

    __slots__ = ("_var",)

    def __init__(self, forker: MempoolForker) -> None:
        self._var = TMVar(forker)

    def read(self) -> MempoolForker:
        """``readMVar``: waits while a swap holds the variable."""
        return atomically(lambda tx: read_tmvar(tx, self._var), max_retries=BLOCKING)

    def swap(self, new: MempoolForker) -> None:
        """``modifyMVar_ forkerMVar (\\frkOld -> roforkerClose frkOld >> pure new)``."""

        def close_old(old: MempoolForker) -> tuple[None, MempoolForker]:
            old.roforker_close()
            return None, new

        with_tmvar(self._var, close_old)


# ---------------------------------------------------------------------------
# Adding transactions
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ProductionAddTx:
    """``ProductionAddTx :: WhichAddTx Identity``: block until the tx fits (API.hs:338-344)."""


#: ``ProductionAddTx``.
PRODUCTION_ADD_TX = ProductionAddTx()


@dataclass(frozen=True, slots=True)
class TestingAddTx:
    """``TestingAddTx :: DiffTime -> WhichAddTx Maybe``: pretend validation took ``duration`` (API.hs:338-344).

    Returns ``None`` instead of blocking when the tx does not fit.
    """

    __test__ = False  # not a pytest test class

    duration: Any


@dataclass(frozen=True, slots=True)
class TransactionProcessed:
    """``TransactionProcessingResult (Maybe (InternalState blk)) (MempoolAddTxResult blk) (TraceEventMempool blk)``.

    The new state if the tx was added, the result, and the event to trace
    (Update.hs:147-156).
    """

    new_state: InternalState | None
    result: Any
    event: Any


@dataclass(frozen=True, slots=True)
class NotEnoughSpaceLeft:
    """``NotEnoughSpaceLeft``: the tx does not fit now (Update.hs:135-137)."""


@dataclass(frozen=True, slots=True)
class NotProcessed:
    """``NotProcessed (TransactionProcessed blk)``: rejected by its phase-2 measure, not validated (Update.hs:138-140)."""

    outcome: TransactionProcessed


@dataclass(frozen=True, slots=True)
class Processed:
    """``Processed (DiffTimeMeasure -> TransactionProcessed blk)``: validated (Update.hs:141-145)."""

    mk_result: Callable[[DiffTimeMeasure], TransactionProcessed]


_NOT_ENOUGH_SPACE_LEFT = NotEnoughSpaceLeft()
_REJECTED_BY_LEDGER = MempoolRejectedByLedger()


def impl_add_tx(
    mp_env: MempoolEnv,
    caller: ProductionAddTx | TestingAddTx,
    onbehalf: AddTxOnBehalfOf,
    tx: Any,
) -> Any:
    """``implAddTx``: queue in the FIFOs, add, trace the outcome (Update.hs:60-132).

    A remote peer's add holds the remote FIFO and then the shared one; a
    local client's only the shared one, so it overtakes queued remote adds.
    Remote adds do not intervene (``DoNotIntervene``), local ones do.
    Returns the ``MempoolAddTxResult``; for :class:`TestingAddTx`, ``None``
    when the tx did not fit.

    Raises:
        ExnMempoolTimeout: validation exceeded the hard timeout and the tx
            could not be soft-rejected.
    """
    all_fifo = mp_env.mp_env_add_txs_all_fifo
    if onbehalf is AddTxOnBehalfOf.ADD_TX_FOR_REMOTE_PEER:
        wti = WhetherToIntervene.DO_NOT_INTERVENE
        return mp_env.mp_env_add_txs_remote_fifo.with_mvar(
            lambda: all_fifo.with_mvar(lambda: _impl_add_tx_inner(mp_env, caller, wti, tx))
        )
    wti = WhetherToIntervene.INTERVENE
    return all_fifo.with_mvar(lambda: _impl_add_tx_inner(mp_env, caller, wti, tx))


def _impl_add_tx_inner(
    mp_env: MempoolEnv, caller: ProductionAddTx | TestingAddTx, wti: WhetherToIntervene, tx: Any
) -> Any:
    """``implAddTx'`` (Update.hs:118-127)."""
    x = do_add_tx(mp_env, caller, wti, tx)
    if x is None:
        return None
    mp_env.mp_env_tracer(x.event)
    return x.result


def do_add_tx(
    mp_env: MempoolEnv, caller: ProductionAddTx | TestingAddTx, wti: WhetherToIntervene, tx: Any
) -> TransactionProcessed | None:
    """``doAddTx``: try to add ``tx``; a production add retries until the tx fits (Update.hs:158-320).

    Every attempt traces ``TraceMempoolAttemptingAdd``. A retry waits (STM
    ``retry``) until the mempool size differs from the size it saw.
    """
    prev_size: MempoolSize | None = None
    while True:
        mp_env.mp_env_tracer(TraceMempoolAttemptingAdd(tx))

        def additional_check(
            _tx: Transaction, is_: InternalState, prev: MempoolSize | None = prev_size
        ) -> None:
            if prev is not None:
                check(is_mempool_size(is_) != prev)

        e_res = with_tmvar_and(
            mp_env.mp_env_state_var,
            additional_check,
            lambda is_, _guarded: _add_tx_locked(mp_env, caller, wti, tx, is_),
        )
        if isinstance(e_res, MempoolSize):
            if isinstance(caller, TestingAddTx):
                return None
            prev_size = e_res
            continue
        return e_res


def _add_tx_locked(
    mp_env: MempoolEnv,
    caller: ProductionAddTx | TestingAddTx,
    wti: WhetherToIntervene,
    tx: Any,
    is_: InternalState,
) -> tuple[TransactionProcessed | MempoolSize, InternalState]:
    """The body of ``doAddTx'`` under the state lock (Update.hs:207-316).

    Returns ``(Left size | Right outcome, state to put back)``; a
    :class:`MempoolSize` is the ``Left`` (does not fit).
    """
    inst = mp_env.mp_env_instances
    cfg = mp_env.mp_env_ledger_cfg
    to_cfg = mp_env.mp_env_timeout_config
    clock = mp_env.mp_env_clock
    try:
        txsz1 = inst.tx_measure_phase1(cfg, inst.forget_ledger_tables(is_.is_ledger_state), tx)
    except ApplyTxErrException as e:
        outcome = TransactionProcessed(
            None,
            MempoolTxRejected(tx, e.err),
            TraceMempoolRejectedTx(tx, e.err, _REJECTED_BY_LEDGER, is_mempool_size(is_)),
        )
        return outcome, is_
    zero = mempool_measure_zero(inst)
    p1_only = TxMeasure(txsz1, zero.mm_tx_measure.tm_phase2)
    current_size = to_size(is_.is_txs)
    if not measure_le(current_size, current_size.plus(MempoolMeasure(p1_only, zero.mm_diff_time))):
        return is_mempool_size(is_), is_
    if not measure_le(current_size.mm_tx_measure.plus(p1_only), is_.is_capacity):
        return is_mempool_size(is_), is_

    frkr = mp_env.mp_env_forker.read()
    tbs = frkr.roforker_read_tables(inst.get_transaction_key_sets(tx))
    before = clock.get_monotonic_time()
    x = pure_try_add_tx(mp_env, cfg, wti, tx, is_, tbs, txsz1)
    timed_out = False
    if to_cfg is not None and clock.get_monotonic_time() - before > to_cfg.mempool_timeout_hard:
        # ``timeout`` would have interrupted the validation (module docstring).
        timed_out = True
    elif isinstance(caller, TestingAddTx) and isinstance(x, Processed):
        sofar = clock.get_monotonic_time() - before
        delay = caller.duration - min(caller.duration, sofar)
        if to_cfg is not None and sofar + delay > to_cfg.mempool_timeout_hard:
            # ``timeout`` ends the ``threadDelay`` at the hard limit.
            clock.thread_delay(to_cfg.mempool_timeout_hard - sofar)
            timed_out = True
        else:
            clock.thread_delay(delay)
    dur = clock.get_monotonic_time() - before

    def mb_timeout_soft_tx_err() -> Any | None:
        txt = f"MempoolTxTooSlow ({show_diff_time(dur)}) {inst.show_tx_id(inst.tx_id(tx))}"
        return inst.mk_mempool_apply_tx_error(is_.is_ledger_state, txt)

    def reject_because_of_timeout_soft(txerr: Any) -> tuple[TransactionProcessed, InternalState]:
        outcome = TransactionProcessed(
            None,
            MempoolTxRejected(tx, txerr),
            TraceMempoolRejectedTx(
                tx, txerr, MempoolRejectedByTimeoutSoft(dur), is_mempool_size(is_)
            ),
        )
        return outcome, is_

    if timed_out:
        if wti is WhetherToIntervene.INTERVENE:
            txerr = mb_timeout_soft_tx_err()
            if txerr is not None:
                return reject_because_of_timeout_soft(txerr)
        raise ExnMempoolTimeout(dur, tx)
    if to_cfg is not None and dur > to_cfg.mempool_timeout_soft:
        txerr = mb_timeout_soft_tx_err()
        if txerr is not None:
            return reject_because_of_timeout_soft(txerr)
    if isinstance(x, NotEnoughSpaceLeft):
        return is_mempool_size(is_), is_
    if isinstance(x, NotProcessed):
        new_state = x.outcome.new_state
        return x.outcome, is_ if new_state is None else new_state
    measured = DiffTimeMeasure.finite(caller.duration if isinstance(caller, TestingAddTx) else dur)
    outcome = x.mk_result(measured)
    return outcome, is_ if outcome.new_state is None else outcome.new_state


def pure_try_add_tx(
    mp_env: MempoolEnv,
    cfg: Any,
    wti: WhetherToIntervene,
    tx: Any,
    is_: InternalState,
    values: Any,
    p1_tx_measure: Any,
) -> NotEnoughSpaceLeft | NotProcessed | Processed:
    """``pureTryAddTx``: measure phase 2, check every capacity, validate (Update.hs:322-454).

    The tx is added iff no component of the mempool capacity would be
    overrun; the cumulative validation time may exceed the timeout capacity
    by one tx (only the time already in the mempool is compared).
    """
    inst = mp_env.mp_env_instances
    to_cfg = mp_env.mp_env_timeout_config
    st = inst.apply_mempool_diffs(values, inst.get_transaction_key_sets(tx), is_.is_ledger_state)
    try:
        txsz = inst.tx_measure_phase2(cfg, st, tx)
    except ApplyTxErrException as e:
        return NotProcessed(
            TransactionProcessed(
                None,
                MempoolTxRejected(tx, e.err),
                TraceMempoolRejectedTx(tx, e.err, _REJECTED_BY_LEDGER, is_mempool_size(is_)),
            )
        )
    full_measure = TxMeasure(p1_tx_measure, txsz)
    current_size = to_size(is_.is_txs)
    if not measure_le(
        current_size, current_size.plus(MempoolMeasure(full_measure, DiffTimeMeasure(0)))
    ):
        return _NOT_ENOUGH_SPACE_LEFT
    if not measure_le(current_size.mm_tx_measure.plus(full_measure), is_.is_capacity):
        return _NOT_ENOUGH_SPACE_LEFT
    if to_cfg is not None and not measure_le(
        current_size.mm_diff_time, DiffTimeMeasure.finite(to_cfg.mempool_timeout_capacity)
    ):
        return _NOT_ENOUGH_SPACE_LEFT
    result, extend, ok = validate_new_transaction(
        inst, cfg, wti, tx, full_measure, values, st, is_
    )
    if not ok:
        err = result

        def rejected(_dur: DiffTimeMeasure) -> TransactionProcessed:
            return TransactionProcessed(
                None,
                MempoolTxRejected(tx, err),
                TraceMempoolRejectedTx(tx, err, _REJECTED_BY_LEDGER, is_mempool_size(is_)),
            )

        return Processed(rejected)
    vtx, df = result

    def added(dur: DiffTimeMeasure) -> TransactionProcessed:
        is2 = extend(dur)
        return TransactionProcessed(
            is2,
            MempoolTxAdded(vtx, df),
            TraceMempoolAddedTx(vtx, is_mempool_size(is_), is_mempool_size(is2)),
        )

    return Processed(added)


# ---------------------------------------------------------------------------
# Removing transactions
# ---------------------------------------------------------------------------


def impl_remove_txs_even_if_valid(mp_env: MempoolEnv, to_remove: Sequence[Any]) -> None:
    """``implRemoveTxsEvenIfValid``: drop these txs and revalidate the rest (Update.hs:460-508).

    The kept txs are reapplied (keeping their tickets) on the mempool's
    ledger state with its diffs emptied; txs that depended on a removed one
    become invalid and leave too. The removal counter is bumped iff a tx
    left. Traces ``TraceMempoolManuallyRemovedTxs``.

    Raises:
        ValueError: ``to_remove`` is empty (Haskell's argument is ``NonEmpty``).
    """
    ids = tuple(to_remove)
    if not ids:
        raise ValueError("removeTxsEvenIfValid needs a non-empty list of tx ids")
    inst = mp_env.mp_env_instances
    remove_set = frozenset(ids)

    def body(is_: InternalState) -> tuple[None, InternalState]:
        to_keep = [
            t
            for t in to_list(is_.is_txs)
            if inst.tx_id(inst.tx_forget_validated(t.tx_ticket_tx.validated_tx)) not in remove_set
        ]
        new_gen = (
            is_.is_removal_counter + 1
            if len(to_keep) < len(is_.is_txs)
            else is_.is_removal_counter
        )
        frkr = mp_env.mp_env_forker.read()
        res = revalidate_txs_for(
            inst,
            frkr,
            mp_env.mp_env_capacity_override,
            mp_env.mp_env_ledger_cfg,
            is_.is_slot_no,
            inst.with_ledger_tables(is_.is_ledger_state, inst.empty_diffs()),
            is_.is_last_ticket_no,
            new_gen,
            to_keep,
        )
        is2 = res.new_internal_state
        mp_env.mp_env_tracer(
            TraceMempoolManuallyRemovedTxs(
                ids, tuple(r.get_invalidated for r in res.removed_txs), is_mempool_size(is2)
            )
        )
        return None, is2

    with_tmvar(mp_env.mp_env_state_var, body)


# ---------------------------------------------------------------------------
# Syncing with the ledger
# ---------------------------------------------------------------------------


def impl_sync_with_ledger[R](
    project_result: Callable[[InternalState], R], mp_env: MempoolEnv
) -> R:
    """``implSyncWithLedger``: revalidate the mempool against the LedgerDB tip (Update.hs:529-692).

    Enclosed in ``TraceMempoolSynced`` (rising edge, then falling edge with
    the elapsed time). If the tip's hash and the slot after it equal the
    mempool's, traces ``TraceMempoolSyncNotNeeded``. Otherwise, off the lock,
    reads the inputs of a snapshot of the mempool and revalidates it at the
    new tip; then catches up with the txs added meanwhile (by ticket) until at
    most :data:`SYNC_DELTA_CAP` remain or :data:`SYNC_MAX_ITERS` rounds
    passed; then, under the lock, reapplies the residual and commits,
    tracing ``TraceMempoolRemoveTxs`` (if any tx became invalid) and
    ``TraceMempoolCapacityChanged`` (if the capacity changed), and swaps in
    the new forker. If the tip moved or a tx was force-removed meanwhile,
    the forker is closed and the whole sync starts again.
    """
    clock = mp_env.mp_env_clock
    trcr = mp_env.mp_env_tracer
    before = clock.get_monotonic_time()
    trcr(TraceMempoolSynced(RisingEdge()))
    res = _go_sync(project_result, mp_env)
    after = clock.get_monotonic_time()
    trcr(TraceMempoolSynced(FallingEdgeWith(after - before)))
    return res


def _go_sync[R](project_result: Callable[[InternalState], R], mp_env: MempoolEnv) -> R:
    """``goSync`` (Update.hs:562-598)."""
    inst = mp_env.mp_env_instances
    cfg = mp_env.mp_env_ledger_cfg
    trcr = mp_env.mp_env_tracer
    ldgr = mp_env.mp_env_ledger
    istate = mp_env.mp_env_state_var
    while True:

        def check_todo(tx: Transaction) -> tuple[Any, ...]:
            """``checkTodo`` (Update.hs:600-609)."""
            view = ldgr.get_current_ledger_state(tx)
            is0 = read_tmvar(tx, istate)
            ls0 = view.mld_view_state
            tip_hash0 = point_hash(inst.get_tip(ls0))
            slot, ls2 = tick_ledger_state(inst, cfg, ForgeInUnknownSlot(ls0))
            if point_hash(is0.is_tip) == tip_hash0 and is0.is_slot_no == slot:
                return (is0,)
            return (view.mld_view_get_forker, is0, slot, ls2, tip_hash0)

        todo = atomically(check_todo, max_retries=BLOCKING)
        if len(todo) == 1:
            (is0,) = todo
            trcr(TraceMempoolSyncNotNeeded(is0.is_tip))
            return project_result(is0)
        get_forker, is0, slot, ls, tip_hash0 = todo
        frk = get_forker()
        if is_forker_error(frk):
            trcr(TraceMempoolTipMovedBetweenSTMBlocks())
            continue
        seed = revalidate_txs_for(
            inst,
            frk,
            mp_env.mp_env_capacity_override,
            cfg,
            slot,
            ls,
            is0.is_last_ticket_no,
            is0.is_removal_counter,
            to_list(is0.is_txs),
        )
        done, r = _revalidate_deltas(project_result, mp_env, frk, tip_hash0, slot, seed)
        if done:
            return r  # type: ignore[return-value]


def _delta_after(cand: InternalState, is_: InternalState) -> list[Any]:
    """``deltaAfter``: the tickets of ``is_`` after ``cand``'s last ticket (Update.hs:611-612)."""
    return to_list(split_after_ticket_no(is_.is_txs, cand.is_last_ticket_no)[1])


def _revalidate_deltas[R](
    project_result: Callable[[InternalState], R],
    mp_env: MempoolEnv,
    frk: MempoolForker,
    tip_hash0: Any,
    slot: int,
    acc: RevalidateTxsResult,
) -> tuple[bool, R | None]:
    """``revalidateDeltas``: catch up off the lock, then commit under it (Update.hs:614-683).

    Returns ``(False, None)`` (Haskell's ``Nothing``: retry the sync) when
    the candidate went stale; the forker is then closed.
    """
    inst = mp_env.mp_env_instances
    cfg = mp_env.mp_env_ledger_cfg
    override = mp_env.mp_env_capacity_override
    trcr = mp_env.mp_env_tracer
    ldgr = mp_env.mp_env_ledger
    istate = mp_env.mp_env_state_var

    def stale(cand: InternalState, is_now: InternalState, cur_tip_hash: Any) -> bool:
        return cur_tip_hash != tip_hash0 or is_now.is_removal_counter != cand.is_removal_counter

    iter_n = 0
    while True:
        cand = acc.new_internal_state

        def read_now(tx: Transaction) -> tuple[InternalState, Any]:
            is_now = read_tmvar(tx, istate)
            view = ldgr.get_current_ledger_state(tx)
            return is_now, point_hash(inst.get_tip(view.mld_view_state))

        is_now, cur_tip_hash = atomically(read_now, max_retries=BLOCKING)
        if stale(cand, is_now, cur_tip_hash):
            frk.roforker_close()
            return False, None
        delta_tickets = _delta_after(cand, is_now)
        if len(delta_tickets) > SYNC_DELTA_CAP and iter_n < SYNC_MAX_ITERS:
            acc = revalidate_txs_for_delta(
                inst, frk, override, cfg, slot, acc, is_now.is_last_ticket_no, delta_tickets
            )
            iter_n += 1
            continue

        def commit(
            is_locked: InternalState, view: Any, acc: RevalidateTxsResult = acc
        ) -> tuple[Any, InternalState]:
            cand = acc.new_internal_state
            if stale(cand, is_locked, point_hash(inst.get_tip(view.mld_view_state))):
                frk.roforker_close()
                return (False, None), is_locked
            res_tickets = _delta_after(cand, is_locked)
            final = revalidate_txs_for_delta(
                inst, frk, override, cfg, slot, acc, is_locked.is_last_ticket_no, res_tickets
            )
            is_final = final.new_internal_state
            if final.removed_txs:
                trcr(
                    TraceMempoolRemoveTxs(
                        tuple((x.get_invalidated, x.get_reason) for x in final.removed_txs),
                        is_mempool_size(is_final),
                    )
                )
            if is_locked.is_capacity != is_final.is_capacity:
                trcr(TraceMempoolCapacityChanged(is_locked.is_capacity, is_final.is_capacity))
            mp_env.mp_env_forker.swap(frk)
            return (True, project_result(is_final)), is_final

        return with_tmvar_and(istate, lambda tx, _is: ldgr.get_current_ledger_state(tx), commit)
