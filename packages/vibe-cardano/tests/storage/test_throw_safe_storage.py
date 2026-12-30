"""Throw-safe storage locks (M7.7.12f lane S6: survey rows 6a-6e and 10-15).

Haskell: the storage layer has no bare lock a ``throwTo`` can leave taken.
``withMVar``, ``modifyMVar`` and ``bracket`` take and put back under ``mask``
(GHC base ``Control.Exception``); ``Control.RAWLock``'s accesses are a
``bracket`` and two ``generalBracket``\\ s (in-tree RAWLock.hs:158-198 at the
parent of ouroboros-consensus 9913ef54b); ``cdbChain``, ``cdbFollowers``, the
chain-selection queue and the promise variables are ``StrictTVar``\\ s and
``StrictTMVar``\\ s (ChainDB/Impl/Types.hs:255-300, 576-797), whose waits are
STM ``retry`` (interruptible) and whose commits a ``throwTo`` cannot cut in
half; fs-api's ``withOpenHandle`` is a ``withMVar`` (Handle.hs:52-62).

CPython raises an asynchronous exception at the eval-breaker check that ends
a call, so a throw pending while a thread blocks in a bare lock's C acquire
lands right after the acquire returns, before the ``with`` body: the lock
stays held, and ``close_db`` at teardown (the main thread) waits for it for
ever. Pattern P1 of the survey forces exactly that through the real code
path: hold the site's real lock, let the target block in its acquire, throw
``AsyncCancelled`` to it, let go, then check from a fresh thread that the lock
(and the teardown call that takes it) still goes through within a bound.
Every test frees what a failure leaks, so that a failure cannot spill into
the tests after it. Deterministic, no randomness; each ends within about a
second.
"""

from __future__ import annotations

import concurrent.futures.thread as cf_thread
import random
import sys
import threading
import time
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store import snapshots as snapshots_mod
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.storage.chain_db import iterator_impl
from vibe.cardano.storage.chain_db.chain_sel_types import (
    ChainVar,
    InternalChain,
    PromiseVar,
    Var,
    close_chain_sel_queue,
    new_chain_sel_queue,
)
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv
from vibe.cardano.storage.chain_db.iterator_impl import (
    CLOSED,
    STREAM_ALL,
    IteratorEnv,
    IteratorKey,
    close_all_iterators,
)
from vibe.cardano.storage.fs.api import AllowExisting, MountPoint, ReadMode, WriteMode, mk_fs_path
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    StreamFromInclusive,
    StreamToInclusive,
)
from vibe.cardano.storage.immutable_db.cache import TracePastChunkMiss
from vibe.cardano.storage.immutable_db.iterator import ImmutableDBIterator
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryResources
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.core import resource_registry as rr
from vibe.core.resource_registry import AsyncCancelled

from .immutable_db.haskell_db import entries_of
from .immutable_db.imm_db import index_of, open_fixture_db
from .volatile_db.synthetic_block import synthetic_chain

pytestmark = pytest.mark.unit

_BOUND_S = 1.0
"""How long a fresh thread may take for a lock or a teardown call (P1 step 6)."""


# ---------------------------------------------------------------------------
# P1 helpers
# ---------------------------------------------------------------------------


class _Holder:
    """A thread that holds ``lock`` (a ``with`` context) until :meth:`let_go`."""

    def __init__(self, lock: Any) -> None:
        self.holding = threading.Event()
        self._release = threading.Event()

        def run() -> None:
            with lock:
                self.holding.set()
                self._release.wait(5)

        self.thread = threading.Thread(target=run, name="holder", daemon=True)
        self.thread.start()
        assert self.holding.wait(2)

    def let_go(self) -> None:
        self._release.set()
        self.thread.join(2)


class _Target:
    """A plain thread running ``fn``; records the exception it ended with."""

    def __init__(self, fn: Callable[[], Any], name: str = "target") -> None:
        self.error: BaseException | None = None
        self.result: Any = None

        def run() -> None:
            try:
                self.result = fn()
            except BaseException as exc:  # noqa: BLE001 - the thrown cancel is what we expect
                self.error = exc

        self.thread = threading.Thread(target=run, name=name, daemon=True)
        self.thread.start()

    @property
    def ident(self) -> int:
        ident = self.thread.ident
        assert ident is not None
        return ident

    def wait_in(self, name: str) -> None:
        """Wait until ``name`` is on the target's stack, then a little longer (it blocks)."""
        end = time.monotonic() + 2
        while time.monotonic() < end:
            frame = sys._current_frames().get(self.ident)
            while frame is not None:
                if frame.f_code.co_name == name:
                    time.sleep(0.05)
                    return
                frame = frame.f_back
            time.sleep(0.001)
        raise AssertionError(f"the target never reached {name}")

    def throw(self) -> None:
        rr._throw_to(self.ident, AsyncCancelled())

    def join(self) -> None:
        self.thread.join(2)
        assert not self.thread.is_alive(), "the target did not end"


def _within(fn: Callable[[], Any], bound: float = _BOUND_S) -> bool:
    """Whether ``fn`` returns (or raises) on a fresh daemon thread within ``bound`` seconds."""
    done = threading.Event()

    def run() -> None:
        try:
            fn()
        finally:
            done.set()

    threading.Thread(target=run, name="fresh", daemon=True).start()
    return done.wait(bound)


def _takes_within(lock: Any, bound: float = _BOUND_S) -> bool:
    """Whether a fresh thread can take ``lock`` (``with``) within ``bound`` seconds."""

    def take() -> None:
        with lock:
            pass

    return _within(take, bound)


def _free_leaked(inner: Any) -> None:
    """Release a bare ``Lock`` a dead thread left held, so later tests are not wedged."""
    if inner.locked():
        inner.release()


def _p1(lock: Any, target_fn: Callable[[], Any], site: str) -> _Target:
    """P1 steps 1-5: hold ``lock``, block the target in ``site``'s acquire, throw, let go."""
    holder = _Holder(lock)
    target = _Target(target_fn)
    target.wait_in(site)
    target.throw()
    time.sleep(0.02)
    holder.let_go()
    target.join()
    return target


# ---------------------------------------------------------------------------
# Rows 6a and 6d: the VolatileDB's RAWLock and mutex
# ---------------------------------------------------------------------------


def _volatile_db() -> tuple[Any, list[Any]]:
    db = open_db(
        VolatileDbArgs(
            check_integrity=lambda _b: True,
            codec=CardanoVolatileCodec(),
            has_fs=SimHasFS(),
            max_blocks_per_file=mk_blocks_per_file(1000),
            tracer=lambda _ev: None,
        )
    )
    blocks = list(synthetic_chain(3))
    for b in blocks:
        db.put_block(b)
    return db, blocks


def test_a_throw_to_a_reader_blocked_on_the_raw_lock_leaves_close_db_free() -> None:
    """P1 on the VolatileDB ``RAWLock``'s internal lock through a real block read.

    Haskell: ``withReadAccess`` is a ``bracket`` whose acquire is one
    ``atomically`` (RAWLock.hs:158-165, 254-260), so a ``throwTo`` either
    finds no access taken or finds it released. Survey row 6a: the
    ``Condition`` under the ``@contextmanager`` was left held (36 of 100 runs
    of the teardown repro) and ``close_db``'s ``write()`` hung.
    """
    db, blocks = _volatile_db()
    lock = db._env.lock
    target = _p1(
        lock._cond,
        lambda: db.get_block_component(BlockComponent.GET_RAW_BLOCK, blocks[1].header.hash),
        "get_block_component",
    )
    freed = _within(db.close_db)
    if not freed:
        _free_leaked(getattr(lock._cond, "_lock", lock._cond))
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "close_db hung on the RAWLock the cancelled reader left held"
    assert lock._readers == 0 and not lock._appender and not lock._writer


def test_a_throw_to_an_appender_blocked_on_the_raw_lock_leaves_close_db_free() -> None:
    """P1 on the ``RAWLock``'s internal lock through a real ``put_block`` (append access).

    Haskell: ``withAppendAccess`` is a ``generalBracket`` (RAWLock.hs:167-183,
    273-299); ``putBlockImpl`` appends with it (VolatileDB/Impl.hs:174-243).
    """
    db, _blocks = _volatile_db()
    lock = db._env.lock
    (extra,) = [b for i, b in enumerate(synthetic_chain(4)) if i == 3]
    target = _p1(lock._cond, lambda: db.put_block(extra), "put_block")
    freed = _within(db.close_db)
    if not freed:
        _free_leaked(getattr(lock._cond, "_lock", lock._cond))
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "close_db hung on the RAWLock the cancelled appender left held"
    assert lock._readers == 0 and not lock._appender and not lock._writer


def test_a_throw_to_a_getter_blocked_on_the_volatile_mutex_leaves_close_db_free() -> None:
    """P1 on ``VolatileDBEnv.mutex`` through the real ``get_max_slot_no`` getter.

    Haskell: the getters read the state in one STM transaction
    (``getterSTM``, VolatileDB/Impl.hs:605-616), which leaves nothing taken.
    Survey row 6d: a bare ``Lock`` left held by the cancelled getter, and
    ``close_db`` (which takes it) hung.
    """
    db, _blocks = _volatile_db()
    mutex = db._env.mutex
    target = _p1(mutex, db.get_max_slot_no, "get_max_slot_no")
    freed = _within(db.close_db)
    if not freed:
        _free_leaked(getattr(mutex, "_lock", mutex))
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "close_db hung on the mutex the cancelled getter left held"


# ---------------------------------------------------------------------------
# Rows 6e, 10, 11 and 12: the ImmutableDB and the real file system
# ---------------------------------------------------------------------------


def test_a_throw_to_a_closer_blocked_on_the_immutable_db_lock_leaves_it_free(
    tmp_path: Path,
) -> None:
    """P1 on ``ImmutableDBEnv.lock`` (the ``StrictSVar``) through the real ``close_db``.

    Haskell: ``closeDBImpl`` takes the state with ``modifySVar`` (masked,
    ImmutableDB/Impl.hs:305-322). Survey row 6e: a bare ``Lock`` left held by
    a cancelled taker, and the next ``close_db`` hung.
    """
    db = open_fixture_db(tmp_path, (0, 1))
    lock = db.env.lock
    target = _p1(lock, db.close_db, "close_db")
    freed = _within(db.close_db)
    if not freed:
        _free_leaked(getattr(lock, "_lock", lock))
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "close_db hung on the lock a cancelled close left held"


def test_a_throw_to_an_iterator_step_blocked_on_its_lock_leaves_close_free(
    tmp_path: Path,
) -> None:
    """P1 on an ImmutableDB iterator's ``_lock`` through the real ``next``.

    Haskell: the iterator's state is a ``StrictTVar`` (``iteratorNextImpl``,
    ``iteratorCloseImpl``, ImmutableDB/Impl/Iterator.hs:430-515), so a cancelled
    step leaves nothing taken. Survey row 10: a bare ``Lock``; the cancelled
    step left it held and ``close_all_iterators`` at teardown hung.
    """
    db = open_fixture_db(tmp_path, (0, 1))
    first, last = entries_of(0)[0], entries_of(1)[-1]
    it = db.stream(
        BlockComponent.GET_HASH,
        StreamFromInclusive(RealPoint(first.block_or_ebb.slot, first.header_hash)),  # type: ignore[union-attr]
        StreamToInclusive(RealPoint(last.block_or_ebb.slot, last.header_hash)),  # type: ignore[union-attr]
    )
    assert isinstance(it, ImmutableDBIterator)
    lock = it._lock
    target = _p1(lock, it.next, "next")
    freed = _within(it.close)
    if not freed:
        _free_leaked(getattr(lock, "_lock", lock))
    db.close_db()
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "the iterator's close hung on the lock the cancelled step left held"


def test_a_throw_in_a_cache_miss_trace_leaves_no_load_for_close_to_wait_on(
    tmp_path: Path,
) -> None:
    """The ImmutableDB index cache's ``_loading`` count, with a throw in the miss trace.

    Haskell: ``getChunkInfo`` (ImmutableDB/Impl/Index/Cache.hs:614-672) has
    no count; ours counts the misses that map files outside the lock so that
    ``close`` waits for them. Survey row 11: the count was raised, then the
    trace ran outside the ``try`` that lowers it, so a throw there left it
    raised and ``close`` (no timeout) hung. The tracer here throws to its own
    thread on the miss, as a teardown cancel landing in the trace would.
    """
    db = open_fixture_db(tmp_path, (0, 1))
    index = index_of(db)  # current chunk 1: chunk 0 is a past-chunk miss

    def tracer(ev: object) -> None:
        if isinstance(ev, TracePastChunkMiss):
            rr._throw_to(threading.get_ident(), AsyncCancelled())

    index.tracer = tracer
    target = _Target(lambda: index.read_first_filled_slot(0))
    target.join()
    index.tracer = None
    closed = _within(index.close)
    assert isinstance(target.error, AsyncCancelled)
    assert closed, "the cache's close waited for a load the throw left counted"
    db.close_db()


def test_a_throw_to_a_read_blocked_on_a_file_handle_leaves_close_free(tmp_path: Path) -> None:
    """P1 on ``HandleOS._lock`` (fs-api's ``MVar (Maybe Fd)``) through the real ``h_get_some``.

    Haskell: ``withOpenHandle`` is ``withMVar`` (System/FS/IO/Handle.hs:52-62),
    so a cancelled operation puts the descriptor back. Survey row 12: the
    ``fd()`` ``@contextmanager`` held a bare ``Lock``; the cancelled read left
    it held and the handle's close hung.
    """
    fs = io_has_fs(MountPoint(str(tmp_path)))
    path = mk_fs_path(["f"])
    h = fs.h_open(path, WriteMode(AllowExisting.MUST_BE_NEW))
    fs.h_put_some(h, b"abc")
    fs.h_close(h)
    h = fs.h_open(path, ReadMode())
    raw = h.handle_raw
    target = _p1(raw._lock, lambda: fs.h_get_some(h, 1), "h_get_some")
    closed = _within(lambda: fs.h_close(h))
    if not closed:
        _free_leaked(getattr(raw._lock, "_lock", raw._lock))
        fs.h_close(h)
    assert isinstance(target.error, AsyncCancelled)
    assert closed, "the handle's close hung on the lock the cancelled read left held"


# ---------------------------------------------------------------------------
# Rows 6b, 13 and 14: cdbChain, the followers, the queue and the promises
# ---------------------------------------------------------------------------


def _chain_var() -> ChainVar[Any]:
    empty: AnchoredFragment[Any] = AnchoredFragment.empty(ANCHOR_GENESIS)
    env: FollowerEnv[Any, Any] = FollowerEnv(None, None, unnest=lambda _h: (None, b""))  # type: ignore[arg-type]
    return ChainVar(env, InternalChain(empty, empty))


def test_a_throw_to_a_cdb_chain_writer_blocked_on_the_follower_lock_leaves_it_free() -> None:
    """P1 on ``FollowerEnv.lock`` (the ChainDB's ``cdbChain`` sections) through ``ChainVar.write``.

    Haskell: ``writeTVar cdbChain`` inside ``atomically``
    (ChainDB/Impl/ChainSel.hs:907-958, Background.hs:161-227), which a
    ``throwTo`` cannot cut in half. Survey row 6b: a bare ``RLock`` left
    owned by the cancelled writer, and ``close_all_followers`` at teardown
    hung. A re-entrant lock owned by a dead thread cannot be released from
    another, so a failure here leaves it (the variable is this test's own).
    """
    var = _chain_var()
    target = _p1(var.lock, lambda: var.write(var.read()), "write")
    assert isinstance(target.error, AsyncCancelled)
    assert _takes_within(var.lock), "the follower lock was left owned by the cancelled writer"


def test_a_throw_to_a_cdb_chain_waiter_ends_its_wait_and_leaves_the_lock_free() -> None:
    """``ChainVar.wait`` (``copyToImmutableDB``'s wait on ``cdbChain``), thrown into.

    Haskell: ``atomically $ readTVar cdbChain >>= check ...``
    (Background.hs:270-279), an STM ``retry`` that a ``throwTo`` interrupts at
    once and that holds nothing. Survey rows 6b and 14: a ``Condition`` over
    ``FollowerEnv.lock``; a waiter that took the lock just as the throw was
    pending left it owned for good (every later ``cdbChain`` write blocked).
    Here the lock is held while the waiter starts, so it blocks entering the
    old ``Condition``; after the fix it never takes the lock.
    """
    var = _chain_var()
    holder = _Holder(var.lock)
    target = _Target(lambda: var.wait(lambda _ic: None))
    target.wait_in("wait")
    target.throw()
    time.sleep(0.02)
    holder.let_go()
    target.join()
    assert isinstance(target.error, AsyncCancelled)
    assert _takes_within(var.lock), "the follower lock was left owned by the cancelled waiter"
    # And the variable still works: a write wakes a new waiter.
    woke = _Target(lambda: var.wait(lambda ic: ic if ic.ic_without_time.length() >= 0 else None))
    woke.join()
    assert woke.error is None


def test_a_throw_to_a_var_writer_blocked_on_its_lock_leaves_it_free() -> None:
    """P1 on ``Var._lock`` (a ``StrictTVar``'s writers) through ``Var.write``.

    Haskell: ``atomically (writeTVar v x)``. Survey row 13: a bare ``Lock``.
    """
    var: Var[int] = Var(0)
    target = _p1(var._lock, lambda: var.write(1), "write")
    freed = _takes_within(var._lock)
    if not freed:
        _free_leaked(getattr(var._lock, "_lock", var._lock))
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "the Var's lock was left held by the cancelled writer"


def test_a_throw_to_a_queue_reader_blocked_on_its_lock_leaves_close_free() -> None:
    """P1 on ``ChainSelQueue._lock`` through ``try_read`` (chain selection's ``getChainSelMessage``).

    Haskell: ``tryReadTBQueue`` and ``closeChainSelQueue``'s
    ``flushTBQueue`` are STM (ChainDB/Impl/Types.hs:710-759). Survey row 13:
    a leaked bare lock blocked the masked ``close_chain_sel_queue`` with no
    way to interrupt it.
    """
    queue = new_chain_sel_queue(4)
    target = _p1(queue._lock, queue.try_read, "try_read")
    closed = _within(lambda: close_chain_sel_queue(queue))
    if not closed:
        _free_leaked(getattr(queue._lock, "_lock", queue._lock))
    assert isinstance(target.error, AsyncCancelled)
    assert closed, "close_chain_sel_queue hung on the lock the cancelled reader left held"


def test_a_throw_to_a_promise_putter_blocked_on_its_lock_leaves_it_free() -> None:
    """P1 on ``PromiseVar._lock`` through ``try_put`` (``deliverProcessed``).

    Haskell: ``tryPutTMVar`` inside ``atomically``. Survey row 13.
    """
    promise: PromiseVar[int] = PromiseVar()
    target = _p1(promise._lock, lambda: promise.try_put(1), "try_put")
    fresh: list[bool] = []
    freed = _within(lambda: fresh.append(promise.try_put(2)))
    if not freed:
        _free_leaked(getattr(promise._lock, "_lock", promise._lock))
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "the promise's lock was left held by the cancelled putter"
    # The cancelled put either happened whole (GHC: a blocked ``takeMVar``
    # under ``mask`` may complete before the throw is raised) or not at all.
    assert (promise.read_blocking(0), fresh[0]) in ((1, False), (2, True))


def test_a_throw_to_a_thread_blocked_reading_a_promise_ends_its_wait() -> None:
    """``PromiseVar.read_blocking`` is interruptible, as ``readTMVar`` (an STM ``retry``) is.

    Haskell: ``atomically (readTMVar v)``; a ``throwTo`` interrupts the
    ``retry`` at once. Survey row 13: the ``threading.Event`` wait could not
    be interrupted at all (the throw waited for the put), and a throw landing
    in the ``Event``'s ``Condition`` as the put woke it could leave that lock
    held.
    """
    promise: PromiseVar[int] = PromiseVar()
    target = _Target(promise.read_blocking)
    target.wait_in("read_blocking")
    target.throw()
    target.thread.join(0.5)
    ended = not target.thread.is_alive()
    if not ended:
        promise.try_put(0)  # let the old wait end
        target.join()
    assert ended, "the blocked read_blocking ignored the throw"
    assert isinstance(target.error, AsyncCancelled)
    assert promise.try_put(3) and promise.read_blocking(0) == 3


# ---------------------------------------------------------------------------
# Row 6c: the in-memory LedgerDB's open-handle registry
# ---------------------------------------------------------------------------


def test_a_throw_to_a_handle_registration_blocked_on_the_open_lock_leaves_it_free() -> None:
    """P1 on ``InMemoryResources._open_lock`` through a real ``duplicate`` (``_register``).

    Haskell: the in-memory handle's bookkeeping is ``atomically``
    (V2/InMemory.hs:75-103). Survey row 6c: a bare ``Lock``; left held, every
    handle opened or closed afterwards (``close_ledger_seq`` at ``close_db``)
    hung.
    """
    res = InMemoryResources(lambda _ev: None, None)
    ref = res.create_and_populate_state_ref_from_genesis(None, {})
    lock = res._open_lock
    target = _p1(lock, ref.tables.duplicate, "_register")
    freed = _within(lambda: res.open_handles)
    if not freed:
        _free_leaked(getattr(lock, "_lock", lock))
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "the open-handle lock was left held by the cancelled registration"


class _ThrowingDetach:
    """A finaliser stand-in whose ``detach`` throws to the calling thread as it returns."""

    def __init__(self, real: Any) -> None:
        self._real = real

    def detach(self) -> Any:
        out = self._real.detach()
        target = threading.get_ident()
        # Thrown from another thread, so it lands in ``close`` itself at its
        # next eval-breaker point (or waits for its mask), not here.
        thrower = threading.Thread(target=rr._throw_to, args=(target, AsyncCancelled()))
        thrower.start()
        thrower.join()
        return out


def test_a_throw_between_a_handles_close_and_its_unregister_still_unregisters_it() -> None:
    """``InMemoryHandle.close``: the finaliser's detach and the unregister run masked together.

    Haskell: ``close`` (V2/LedgerSeq.hs:89-90) drops the handle in one
    ``atomically``. Survey row 6c: ``_unregister`` ran after the masked
    section, unmasked, so a throw that landed after the finaliser was
    detached left the closed handle registered (counted open for good, no
    finaliser to report it). The throw here arrives during the detach.
    """
    res = InMemoryResources(lambda _ev: None, None)
    ref = res.create_and_populate_state_ref_from_genesis(None, {})
    h = ref.tables
    h._finalizer = _ThrowingDetach(h._finalizer)  # type: ignore[attr-defined]
    target = _Target(h.close)
    target.join()
    assert isinstance(target.error, AsyncCancelled)
    assert h.closed
    assert res.open_handles == 0, "the closed handle stayed registered"


def test_a_throw_deferred_in_a_handles_leaf_section_still_unregisters_it() -> None:
    """``InMemoryHandle.close``: a throw that arrives in the leaf section waits for the unregister.

    Haskell: ``close`` (V2/LedgerSeq.hs:89-90) drops the handle in one
    ``atomically``, which a ``throwTo`` cannot cut in half. Survey row 6c,
    review of lane S6: the throw, deferred while the closer waited for the
    table's leaf lock (a bare acquire inside ``ordered``'s mask, not
    interruptible), was raised as that section's mask ended, before the
    separate masked unregister: the closed handle stayed registered and its
    finaliser armed. P1: hold the leaf lock, let the close block on it,
    throw, let go.
    """
    res = InMemoryResources(lambda _ev: None, None)
    ref = res.create_and_populate_state_ref_from_genesis(None, {})
    h = ref.tables
    before = res.open_handles
    target = _p1(h._tables.lock, h.close, "close")  # type: ignore[attr-defined]
    assert isinstance(target.error, AsyncCancelled)
    assert h.closed
    assert res.open_handles == before - 1, "the closed handle stayed registered"


# ---------------------------------------------------------------------------
# Row 6b (review): the ChainDB iterators' environment
# ---------------------------------------------------------------------------


def test_a_throw_to_an_iterator_closer_blocked_on_the_iterator_env_lock_leaves_it_free() -> None:
    """P1 on ``IteratorEnv.lock`` (``cdbIterators``) through the real ``close_all_iterators``.

    Haskell: ``closeAllIterators`` reads ``cdbIterators`` in one ``atomically``
    (ChainDB/Impl/Iterator.hs:832-839; ``itIterators`` and
    ``itNextIteratorKey`` are ``StrictTVar``\\ s, :214-225), which leaves
    nothing taken. Survey row 6b lists this module's sections; review of lane
    S6: a bare ``Lock`` left held by a cancelled taker, and ``closeDB``'s
    ``close_all_iterators`` on the main thread at teardown hung.
    """
    env: IteratorEnv[Any] = IteratorEnv(None, None)  # type: ignore[arg-type]
    lock = env.lock
    target = _p1(lock, lambda: close_all_iterators(env), "close_all_iterators")
    freed = _within(lambda: close_all_iterators(env))
    if not freed:
        _free_leaked(getattr(lock, "_lock", lock))
    assert isinstance(target.error, AsyncCancelled)
    assert freed, "close_all_iterators hung on the lock a cancelled closer left held"


def test_a_throw_in_an_iterator_close_leaves_it_closed_and_unregistered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``implIteratorClose``: the map removal and the state change are one step.

    Haskell: one ``atomically`` drops the key from ``itIterators``, reads
    the ImmutableDB iterator out of the state and writes ``Closed``
    (ChainDB/Impl/Iterator.hs:506-520). Review of lane S6: the section ran
    unmasked, so a throw landing after the state read left the iterator out
    of the map with its state (and ImmutableDB iterator) still open. The
    throw here arrives from another thread as the state read returns.
    """
    env: IteratorEnv[Any] = IteratorEnv(None, None)  # type: ignore[arg-type]
    key = IteratorKey(0)
    env.iterators[key] = lambda: None
    real = iterator_impl._iterator_state_immutable_it

    def throwing(state: Any) -> Any:
        out = real(state)
        me = threading.get_ident()
        thrower = threading.Thread(target=rr._throw_to, args=(me, AsyncCancelled()))
        thrower.start()
        thrower.join()
        return out

    monkeypatch.setattr(iterator_impl, "_iterator_state_immutable_it", throwing)
    it = types.SimpleNamespace(_state=STREAM_ALL)
    target = _Target(lambda: iterator_impl._impl_iterator_close(it, key, env))  # type: ignore[arg-type]
    target.join()
    assert isinstance(target.error, AsyncCancelled)
    assert key not in env.iterators
    assert it._state is CLOSED, "the iterator left the map with its state still open"


# ---------------------------------------------------------------------------
# Row 15: the epoch-boundary parallel readers' thread pool
# ---------------------------------------------------------------------------


def _store(tmp_path: Path) -> StateStore:
    rng = random.Random(20261230)
    store = StateStore.open(tmp_path)
    m = store.empty_map(INSTANT_STAKE)
    for _ in range(8):
        m[key_hash_obj(rng.randbytes(28))] = CompactCoin(rng.randrange(1, 1 << 40))
    store.flush([m], label=b"v0")
    return store


def test_a_throw_to_parallel_reads_blocked_in_the_pools_submit_leaves_the_global_lock_free(
    tmp_path: Path,
) -> None:
    """P1 on ``concurrent.futures``' process-wide ``_global_shutdown_lock`` through ``_read_parallel``.

    Haskell: ``mapConcurrently`` forks with ``withAsync`` under ``mask``
    and cancels and waits for its children whatever ends it. Survey row 15:
    a throw that landed in the pool's ``submit`` left the global lock held,
    and every later ``submit`` in the process (each ``asyncio.to_thread``)
    blocked. After the fix the pool runs masked: the throw is raised once the
    reads are done and the pool has shut down, and every reader is back.
    """
    store = _store(tmp_path)
    q = (f"SELECT count(*) FROM {INSTANT_STAKE.name}", ())
    try:
        target = _p1(
            cf_thread._global_shutdown_lock,
            lambda: snapshots_mod._read_parallel(store, [q, q]),
            "_read_parallel",
        )
        freed = _takes_within(cf_thread._global_shutdown_lock)
        if not freed:
            _free_leaked(cf_thread._global_shutdown_lock)
        assert isinstance(target.error, AsyncCancelled)
        assert freed, "the pool's submit left concurrent.futures' global lock held"
        for db in store._open_readers:
            assert db in store._readers, "a reader left leased"
        assert snapshots_mod._read_parallel(store, [q, q]) == [[(8,)], [(8,)]]
    finally:
        store.close()
