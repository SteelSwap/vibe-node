"""M7.8.16b part b (VNODE-660): the store's locks are ``MaskedLock``s (PR #208 question 39).

Question 39: an asynchronous exception (the registry's ``ExceptionInLinkedThread`` on the
owner, ``AsyncCancelled`` on a worker) could land just after a ``with`` statement took a
store lock, before the body's handler covered it, and leave the lock held for good. Part a
(VNODE-641) gave the registry a mask and ``MaskedLock``: ``with lock:`` is ``withMVar``
(acquire and release masked, the acquire interruptible while it waits, the body unmasked)
and ``with lock.masked():`` is ``withMVarMasked``. Part b puts the store's ``_lock``,
``_maint_lock`` and scan locks on it (``state_store.store``, module docstring, "Locks").

* The acceptance (``_store_lock_stress.py``, run in a subprocess as part a's registry
  stress is): a linked failure at random points of acquiring, holding and releasing each
  store lock, on the owner (main thread or a worker) and on the workers (the maintenance
  loop, a reader), and while the owner or the loop waits for a held lock; 150 runs per
  seed, three seeds. Every run ends within 2 s with every lock free; the last exits 1.
  Before part b each phase failed at its first run: a lock left held, a hang, or a
  ``sqlite3.OperationalError`` ("cannot rollback") in place of the linked failure.
* The sections part b masks, each pinned: the flush's commit and its move of the anchors;
  a scan connection's hand-back (queued, never lost, when its wait is interrupted); and a
  ``close`` interrupted while it waits for a step, which a second ``close`` finishes.
* The review's sweeps (``_ThrowInjector``): a throw at every eval-breaker point in turn,
  deferred where the thread is masked as ``_throw_to`` defers it, through a tip flush, a
  scan, a group build, an in-place load and the maintenance loop. The first four failed on
  0baa3b39: a write transaction left open (a throw between the flush's ``try`` and its
  masked commit, or at a ``BEGIN``'s return before the ``try``) and a scan connection lost
  in its read transaction (a throw as ``_release`` started, after the lease had let go).
* Elder's follow-ups to the review (2026-12-24, ``_ErrorThenThrow``): each SQLite or
  file-system step of a flush, a group build, an in-place load and a fresh load (with its
  swap) fails in turn, and for each a throw lands at every point after it, so in the
  rollback handler's own cleanup. And a throw at every point of ``_read_parallel``'s
  ``finally``. On 3f635c2e they left the write transaction open, the owner cache stale, the
  staging file behind, the new file generation on a store not swapped, and readers back in
  the pool still mapped.
* The registry owners' review of the follow-ups (2026-12-24): a throw at every point of a
  fresh load, the file at the store's path, the file generation, the writer and a reader
  checked to agree after each. It fails with the review's mutation M4 (the rename and the
  generation's move outside ``_swap_in``'s masked section) at the rename's return.
* Elder's final follow-ups (2026-12-24): a throw at every point of each store section,
  contextlib's frames included, with the exception kept alive (the sections take their
  body as a function now); a failed swap that keeps the old store resumes its maintenance;
  the two-throw residual never leaves the writer on the staging file; a dropped exception
  leaves no writer cursor alive. Each failed first on 78db443d.
* The adversarial review of the final follow-ups (2026-12-24): a throw at every point of
  the new mark's pools transaction (``snap_shot_from_instant_stake``), and an error then a
  throw there, failed first on f2d257f1 (the transaction left open, the throw replaced by
  "database table is locked"); decision 2 on the "WAL busy" path and on every failure path
  of a fresh load with a backlog.
"""

from __future__ import annotations

import contextlib
import errno
import gc
import inspect
import json
import random
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store import snapshots as _snapshots_mod
from vibe.cardano.ledger.state_store import store as _store_mod
from vibe.cardano.ledger.state_store.changelog import Lineage, StaleVersionError
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE, POOL_DELEGATORS
from vibe.core import resource_registry as _rr_mod
from vibe.core.resource_registry import (
    AsyncCancelled,
    ExceptionInLinkedThread,
    MaskedLock,
    _deferred,
    with_registry,
)

from .test_state_store import _cred, _needs_devnet

_PROGRAM = Path(__file__).with_name("_store_lock_stress.py")
EXIT_BOUND_S = 2.0  # plan module 8.16: a crashed node thread ends the process within 2 s


def _seeded(tmp_path: Path, seed: int) -> tuple[StateStore, Any, list[Any]]:
    rng = random.Random(seed)
    store = StateStore.open(tmp_path)
    m = store.empty_map(INSTANT_STAKE)
    keys = [_cred(rng) for _ in range(60)]
    for k in keys:
        m[k] = CompactCoin(rng.randrange(1, 1 << 40))
    store.flush([m], label=b"v0")
    return store, m, keys


def _crash_after(delay: float) -> Callable[[], None]:
    def crash() -> None:
        time.sleep(delay)
        raise ZeroDivisionError("boom")

    return crash


def _idle() -> None:
    """Wait for the failure in short C calls, so it lands on a worker thread too."""
    end = time.monotonic() + 5
    while time.monotonic() < end:
        time.sleep(0.001)


def _on_worker(body: Callable[[], None]) -> tuple[BaseException | None, float]:
    """Run ``body`` (which owns a registry) on a worker; its exception and how long it ran."""
    out: dict[str, Any] = {"exc": None}

    def run() -> None:
        start = time.monotonic()
        try:
            body()
        except BaseException as exc:
            out["exc"] = exc
        out["elapsed"] = time.monotonic() - start

    worker = threading.Thread(target=run, name="registry-owner", daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the registry owner hung"
    return out["exc"], out["elapsed"]


def _holder(lock: Any) -> tuple[threading.Event, threading.Event]:
    """A plain thread holding ``lock`` until the returned ``release`` event (5 s at most)."""
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with lock:
            held.set()
            release.wait(5)

    threading.Thread(target=hold, daemon=True).start()
    assert held.wait(5)
    return held, release


def test_every_store_lock_is_a_reentrant_masked_lock(tmp_path: Path) -> None:
    store, _m, _keys = _seeded(tmp_path, 1)
    try:
        scan = store.anchor_map(INSTANT_STAKE).ordered_items()
        next(scan)  # a leased scan connection, with its scan lock
        locks = [store._lock, store._maint_lock, *store._scan_locks.values()]
        assert len(locks) >= 3
        for lk in locks:
            assert isinstance(lk, MaskedLock)
            with lk:
                with lk:  # re-entrant, as the RLocks before part b were
                    assert lk.owned()  # type: ignore[attr-defined]
            assert not lk.locked()
        del scan
    finally:
        store.close()


@pytest.mark.parametrize("which", ["_lock", "_maint_lock"])
def test_run_maintenance_refuses_to_start_under_a_store_lock(tmp_path: Path, which: str) -> None:
    store, _m, _keys = _seeded(tmp_path, 2)
    try:
        with getattr(store, which):
            with pytest.raises(RuntimeError, match="under the store lock"):
                store.run_maintenance(poll=0.01)
        assert not store._maint_drivers
    finally:
        store.close()


def test_a_linked_failure_during_a_flush_commit_arrives_after_the_anchors_move(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit and the anchors' move are one masked section (Haskell's ``atomically``).

    The failure is thrown while the flush moves its anchors (after the commit): it is
    deferred, and delivered once the section has released the lock. So the new anchor is
    both durable and current. Before part b it landed there: the anchors stayed behind
    the committed rows, and the flush's ``ROLLBACK`` raised ``sqlite3.OperationalError``
    ("no transaction is active") in place of the linked failure.
    """
    store, m, keys = _seeded(tmp_path, 3)
    me = threading.get_ident()
    go = threading.Event()
    deferred_seen: list[bool] = []
    real = Lineage.advance_anchor

    def advance(self: Lineage, *args: Any) -> None:
        go.set()
        deadline = time.monotonic() + 5
        while me not in _deferred and time.monotonic() < deadline:
            time.sleep(0.001)
        deferred_seen.append(me in _deferred)
        real(self, *args)

    monkeypatch.setattr(Lineage, "advance_anchor", advance)

    def crash() -> None:
        assert go.wait(5)
        raise ZeroDivisionError("boom")

    m2 = m.copy()
    m2[keys[0]] = CompactCoin(7)
    try:
        with pytest.raises(ExceptionInLinkedThread) as info:
            with with_registry() as rr:
                rr.fork_linked_thread("crasher", crash)
                store.flush([m2], label=b"v1")
                time.sleep(5)  # pragma: no cover - the failure arrives first
        assert isinstance(info.value.exception, ZeroDivisionError)
        assert deferred_seen == [True], "the failure landed inside the masked section"
        monkeypatch.undo()
        assert not store._lock.locked()
        assert store.label == b"v1"
        assert m2[keys[0]] == CompactCoin(7)  # the anchor moved: the new version reads
        with pytest.raises(StaleVersionError):
            m[keys[0]]  # the version below the new anchor is stale, as after any flush
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m2.items())
    finally:
        store.close()


def test_a_scan_whose_hand_back_is_interrupted_queues_its_connection(tmp_path: Path) -> None:
    """A scan ends while another thread holds ``_lock``; the linked failure ends the wait.

    The release ended the read transaction first (so nothing pins the WAL), then waited
    to hand the connection back to the pool. The wait is interruptible now: the owner
    exits at once and the connection is queued in ``_released``; the next holder of
    ``_lock`` (here ``checkpoint``) gives it back. Before part b the wait could not be
    interrupted: the owner stayed blocked until the holder let go.
    """
    store, _m, _keys = _seeded(tmp_path, 4)
    try:
        scan = store.anchor_map(INSTANT_STAKE).ordered_items()
        next(scan)
        (db,) = [d for d in store._open_readers if d not in store._readers]
        _held, release = _holder(store._lock)
        try:

            def owner() -> None:
                with with_registry() as rr:
                    rr.fork_linked_thread("crasher", _crash_after(0.05))
                    for _kv in scan:  # its end: the lease's release waits for ``_lock``
                        pass
                    _idle()

            exc, elapsed = _on_worker(owner)
            assert isinstance(exc, ExceptionInLinkedThread), exc
            assert elapsed < 1.0, elapsed
            assert db in store._released and db not in store._readers
            assert not db.in_transaction
        finally:
            release.set()
        assert store.checkpoint()  # drained: back in the pool, and nothing pins the WAL
        assert db in store._readers and not store._released
        assert store._open_readers[db] is None
    finally:
        store.close()


def test_a_close_interrupted_while_it_waits_for_a_step_is_finished_by_the_next(
    tmp_path: Path,
) -> None:
    """``close`` waits for a step in progress (``_maint_lock``), now interruptibly.

    The linked failure ends the wait with the store marked closed but its connections
    open; the registry's release of the store (or any later ``close``) finishes it. Before
    part b the wait could not be interrupted, and a second ``close`` returned at once,
    leaving the writer open.
    """
    store, _m, _keys = _seeded(tmp_path, 5)
    _held, release = _holder(store._maint_lock)
    try:

        def owner() -> None:
            with with_registry() as rr:
                rr.fork_linked_thread("crasher", _crash_after(0.05))
                store.close()
                _idle()

        exc, elapsed = _on_worker(owner)
        assert isinstance(exc, ExceptionInLinkedThread), exc
        assert elapsed < 1.0, elapsed
        assert store._closed and not store._close_done
    finally:
        release.set()
    store.close()
    assert store._close_done
    with pytest.raises(sqlite3.ProgrammingError):
        store._db.execute("SELECT 1")


# CI runs tests under ``--timeout=60``; a seed takes 10-20 s here, the marker leaves room for
# a slow runner (the program's own watchdog bounds every run at 10 s)
@pytest.mark.timeout(300)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_a_linked_failure_at_any_point_of_a_store_lock_never_strands_it(
    ram_store_dir: Path, seed: int
) -> None:
    """The acceptance of question 39: 150 runs per seed (``_store_lock_stress.py``).

    Each run must end with ``ExceptionInLinkedThread`` on the owner within 2 s of the
    failure, with ``_lock``, ``_maint_lock`` and every scan lock free, no maintenance
    driver left and the store closed; the last run, uncaught, ends the process with
    status 1 (TopLevel.hs:151-161).
    """
    try:
        result = subprocess.run(
            [sys.executable, str(_PROGRAM), str(seed), "150", str(ram_store_dir)],
            capture_output=True,
            text=True,
            timeout=280,
        )
    except subprocess.TimeoutExpired as exc:
        tail = (exc.stderr or b"").decode(errors="replace")[-6000:]  # bytes, even with text=True
        pytest.fail(f"TIMING: the 280 s bound on the whole 150-run program tripped\n{tail}")
    err = result.stderr

    def tagged(tag: str) -> str:
        return next((ln for ln in err.splitlines() if ln.startswith(tag)), "")

    # Each failure names the bound or check that tripped. HUNG and OVER-BOUND are wall-clock
    # bounds, which a loaded machine can exceed without a stranded lock; BROKEN is a wrong
    # outcome or a lock left held, whatever the load.
    assert not tagged("HUNG"), (
        f"the program's 10 s per-run watchdog tripped (a run did not end: a stranded lock "
        f"or a stall): {tagged('HUNG')}\n{err[-6000:]}"
    )
    assert not tagged("OVER-BOUND"), (
        f"TIMING: the plan's {EXIT_BOUND_S} s exit bound tripped: {tagged('OVER-BOUND')}"
    )
    assert not tagged("BROKEN"), f"a check failed: {tagged('BROKEN')}\n{err[-6000:]}"
    assert result.returncode == 1, f"exit status {result.returncode}\n{err[-6000:]}"
    assert "ExceptionInLinkedThread 'crasher' ZeroDivisionError('boom')" in err, err[-6000:]
    worst = dict(kv.split("=") for kv in err.split("WORST ")[1].splitlines()[0].split())
    assert {"loop", "wait-lock", "wait-scan", "wait-maint", "close-waits"} <= set(worst), worst
    over = {p: t for p, t in worst.items() if float(t) >= EXIT_BOUND_S}
    assert not over, f"TIMING: the plan's {EXIT_BOUND_S} s exit bound tripped in {over}"


# -- review: a throw at every eval-breaker point, as the registry's ``_throw_to`` delivers it ---

_MON_TOOL = 4  # a sys.monitoring tool id (as ``test_state_store_cancellation``'s injector)
# The largest sweeps run as this many tests, each taking every ``_SHARDS``-th point
# (``_sweep``'s ``shard``), so xdist spreads them over its workers; together they cover
# every point, as one test did.
_SHARDS = 4
_SHARD_IDS = [f"shard{s}" for s in range(_SHARDS)]
_SWEEP_FILES = frozenset(
    {
        *(str(p) for p in Path(_store_mod.__file__).parent.glob("*.py")),
        _rr_mod.__file__,
        threading.__file__,
    }
)


class _ThrowInjector:
    """``AsyncCancelled`` thrown to this thread at its ``k``-th eval-breaker point, masks kept.

    ``test_state_store_cancellation``'s injector raises at the point whatever the thread's
    masking state; this one does what ``_throw_to`` does there (``resource_registry``): an
    unmasked thread gets the exception at that point (a Python function's start, the
    return of a C call, a backward jump: where CPython delivers ``PyThreadState_SetAsyncExc``;
    the other injector counts forward jumps too, where nothing is delivered),
    a masked one has it deferred, to be raised when it unmasks or when a masked acquire has
    to wait. Points are counted in the state-store modules, the registry and ``threading``.
    """

    def __init__(self) -> None:
        self.k = 0
        self.n = 0
        self.ident = 0
        self.fired = False
        self.where = ""
        self.armed = 0  # the thread of the last ``arm``
        self.gate: Callable[[], bool] | None = None  # count only the points where it holds
        self.files: frozenset[str] = _SWEEP_FILES  # the files whose points are counted

    def arm(self, k: int, ident: int | None = None) -> None:
        ident = threading.get_ident() if ident is None else ident
        self.k, self.n, self.ident, self.fired = k, 0, ident, False
        self.armed = ident

    def disarm(self) -> None:
        self.ident = 0

    def _hit(self, code: Any, kind: str, offset: int) -> None:
        me = self.ident
        if self.fired or not me or threading.get_ident() != me:
            return
        if code.co_filename not in self.files or _in_finaliser():
            return
        if self.gate is not None and not self.gate():
            return
        self.n += 1
        if self.n != self.k:
            return
        self.fired = True
        line = next((p[0] for o, p in enumerate(code.co_positions()) if 2 * o == offset), 0)
        self.where = f"{kind} in {code.co_qualname} (line {line})"
        exc = AsyncCancelled()
        if _rr_mod._mask_depth.get(me):
            self.where += " (deferred: masked)"
            _deferred[me] = exc
            return
        raise exc

    def _call(self, code: Any, offset: int, f: Any, arg0: Any) -> None:
        """A ``CALL`` event: nothing here (``_ErrorThenThrow`` fails a store step at it)."""

    @contextmanager
    def installed(self) -> Iterator[None]:
        mon = sys.monitoring
        if mon.get_tool(_MON_TOOL) is not None:
            pytest.skip("sys.monitoring tool id in use")
        ev = mon.events
        mon.use_tool_id(_MON_TOOL, "masked-throw-injector")
        try:
            mon.register_callback(
                _MON_TOOL, ev.PY_START, lambda code, off: self._hit(code, "PY_START", off)
            )
            mon.register_callback(
                _MON_TOOL,
                ev.C_RETURN,
                lambda code, off, f, a: self._hit(
                    code, f"C_RETURN {getattr(f, '__qualname__', f)}", off
                ),
            )
            # backward jumps only: CPython checks for an asynchronous exception at
            # ``JUMP_BACKWARD``, never at a forward jump (whose destination may be a ``with``
            # statement's exit, where no exception can land before the ``__exit__`` call)
            mon.register_callback(
                _MON_TOOL,
                ev.JUMP,
                lambda code, off, dest: self._hit(code, "JUMP", off) if dest < off else None,
            )
            mon.register_callback(_MON_TOOL, ev.CALL, self._call)
            mon.register_callback(_MON_TOOL, ev.C_RAISE, lambda code, off, f, a: None)
            mon.set_events(_MON_TOOL, ev.PY_START | ev.C_RETURN | ev.C_RAISE | ev.CALL | ev.JUMP)
            yield
        finally:
            mon.set_events(_MON_TOOL, 0)
            for e in (ev.PY_START, ev.C_RETURN, ev.JUMP, ev.CALL, ev.C_RAISE):
                mon.register_callback(_MON_TOOL, e, None)
            mon.free_tool_id(_MON_TOOL)


def _in_finaliser() -> bool:
    """Whether a lease finaliser is on this thread's stack (its points are not counted).

    A throw landing in a finaliser is swallowed by CPython and thrown again by the
    registry (question 41, pinned by ``test_state_store_cancellation``); the lease's
    connection is then not released, as accepted there. The sweeps here cover the paths
    that do not end in a finaliser.
    """
    f: Any = sys._getframe(2)
    while f is not None:
        if f.f_code.co_qualname == "ReaderLease.__del__":
            return True
        f = f.f_back
    return False


def _in_finally_of(fn: Callable[..., Any]) -> Callable[[], bool]:
    """A gate: whether this thread is in ``fn``'s ``finally`` (in it, or in what it calls)."""
    lines, start = inspect.getsourcelines(fn)
    # the function body's own ``finally`` (the outermost; a redo inside it has its own)
    at = [
        (len(ln) - len(ln.lstrip()), i) for i, ln in enumerate(lines) if ln.strip() == "finally:"
    ]
    outer = min(d for d, _i in at)
    first = start + max(i for d, i in at if d == outer)
    code = fn.__code__

    def gate() -> bool:
        f: Any = sys._getframe(1)
        while f is not None:
            if f.f_code is code:
                return f.f_lineno >= first
            f = f.f_back
        return False

    return gate


def _sweep[T](
    run: Callable[[int], T],
    check: Callable[[bool, str], None],
    *,
    gate: Callable[[], bool] | None = None,
    files: frozenset[str] = _SWEEP_FILES,
    shard: tuple[int, int] = (0, 1),
) -> int:
    """``run(k)`` with a throw at its ``k``-th point, for k = 1, 2, ... past its last point.

    ``gate``: only the points where it holds are counted (``_in_finally_of``). ``files``:
    the files whose points are counted. ``shard`` = (s, n): only the points k with
    k = s + 1 (mod n), so n tests (``_SHARDS``) together cover every point and xdist can run
    them on different workers. Returns the number of points, whichever the shard: the run
    past the last point counts every point it passes (``inj.n``).
    """
    inj = _ThrowInjector()
    inj.gate = gate
    inj.files = files
    me = threading.get_ident()
    s, n_shards = shard
    with inj.installed():
        for k in range(1 + s, 100_000, n_shards):
            inj.arm(k)
            try:
                run(k)
            except AsyncCancelled:
                pass
            finally:
                inj.disarm()
            assert _deferred.pop(me, None) is None, f"point {k}: {inj.where}: left deferred"
            assert not _rr_mod._mask_depth.get(me), f"point {k}: {inj.where}: left masked"
            try:
                check(inj.fired, inj.where)
            except AssertionError as e:
                raise AssertionError(f"point {k}: {inj.where}: {e}") from e
            if not inj.fired:
                return inj.n
    raise AssertionError("the sweep never ran past its last point")  # pragma: no cover


@pytest.mark.timeout(600)
def test_a_throw_at_every_point_of_a_tip_flush_leaves_the_writer_consistent(
    tmp_path: Path,
) -> None:
    """Review of part b: the flush, thrown into at each point, commits whole or not at all.

    After every point: no write transaction left open on the writer (it would hold
    SQLite's write lock and fail every later ``BEGIN IMMEDIATE``), ``_lock`` free, the
    anchor either the old version or the new one (label and rows agree), a version below
    a moved anchor stale, and the next flush works. Fails on 0baa3b39: a throw landing
    between the flush's ``try`` and its masked commit section left the transaction open.
    """
    store, m, keys = _seeded(tmp_path, 6)
    state: dict[str, Any] = {"base": m, "label": b"v0"}
    try:

        def run(k: int) -> None:
            state["new"] = None  # a throw may land before the new version exists
            new = state["base"].copy()
            new[keys[k % len(keys)]] = CompactCoin(k)
            state["new"] = new
            store.flush([new], label=b"k%d" % k)

        def check(fired: bool, where: str) -> None:
            assert not store._db.in_transaction, "the flush left its write transaction open"
            assert not store._lock.locked(), "_lock left held"
            old, new = state["base"], state["new"]
            label = store.label
            on_disk = dict(store.anchor_map(INSTANT_STAKE).items())
            if label == state["label"]:  # not committed: the old version still reads
                assert on_disk == dict(old.items())
            else:
                assert new is not None
                assert on_disk == dict(new.items()), "committed rows differ from the new version"
                with pytest.raises(StaleVersionError):
                    old[keys[0]]  # the anchor moved past it
                state["base"], state["label"] = new, label
            nxt = state["base"].copy()  # the next flush works
            nxt[keys[1]] = CompactCoin(1)
            store.flush([nxt], label=b"next")
            state["base"], state["label"] = nxt, b"next"

        assert _sweep(run, check) >= 50
    finally:
        store.close()


@pytest.mark.timeout(600)
@pytest.mark.fresh_heap
def test_a_throw_at_every_point_of_a_scan_never_loses_its_connection(tmp_path: Path) -> None:
    """Review of part b: a scan thrown into at each point gives its connection back.

    The scan is opened, stepped to its end and released on this thread with a throw at
    its ``k``-th point. After the next holder of ``_lock`` (a ``count_rows``-free locked
    read: ``checkpoint``) has drained the queue, every scan connection is idle in the
    pool, none is in a read transaction (one would pin the WAL for good), and every lock
    is free.
    """
    store, _m, _keys = _seeded(tmp_path, 7)
    try:

        def run(k: int) -> None:
            it = store.anchor_map(INSTANT_STAKE).ordered_items()
            try:
                for _kv in it:
                    pass
            finally:
                del it

        def check(fired: bool, where: str) -> None:
            gc.collect()
            store.checkpoint()  # a holder of ``_lock``: drains ``_released``
            assert not store._released
            for db in store._open_readers:
                assert db in store._readers, "a scan connection left leased"
                assert not db.in_transaction, "a scan connection left in its read transaction"
            assert not store._lock.locked()
            for lk in store._scan_locks.values():
                assert not lk.locked()

        assert _sweep(run, check) >= 30
    finally:
        store.close()


@pytest.mark.timeout(600)
@pytest.mark.parametrize("what", ["building", "load_map"])
def test_a_throw_at_every_point_of_a_build_or_an_in_place_load_ends_its_transaction(
    tmp_path: Path, what: str
) -> None:
    """Review of part b: a group build and an in-place load, thrown into at each point.

    The flush's two holes have twins: a build committed inside its ``try`` (a throw at the
    ``COMMIT``'s return made its ``ROLLBACK`` raise "no transaction is active" in place of
    the throw), and an in-place load began its transaction before its ``try`` (a throw
    there left it open with ``_in_load`` set, so every later flush raised "flush during a
    load"). After every point: no transaction open, no load in progress, ``_lock`` free,
    only an ``AsyncCancelled`` (or nothing) raised, and the next flush works.
    """
    store, _m, keys = _seeded(tmp_path, 8)
    blobs = [r[0] for r in store._db.execute(f"SELECT key FROM {INSTANT_STAKE.name} LIMIT 5")]
    raised: list[BaseException] = []
    try:

        def run(k: int) -> None:
            try:
                if what == "building":
                    store.building("stake", _snapshots_mod.STAKE_DDL, lambda g: None)
                else:
                    store.load_map(INSTANT_STAKE, [(kb, CompactCoin(k)) for kb in blobs])
            except AsyncCancelled:
                raise
            except BaseException as e:
                raised.append(e)

        def check(fired: bool, where: str) -> None:
            assert not raised, f"raised in place of the throw: {raised[0]!r}"
            assert not store._db.in_transaction, "the transaction was left open"
            assert store._in_load == 0, "the load was left in progress"
            assert not store._lock.locked(), "_lock left held"
            nxt = store.anchor_map(INSTANT_STAKE).copy()  # the next flush works
            nxt[keys[0]] = CompactCoin(1)
            store.flush([nxt], label=b"next")
            assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(nxt.items())

        assert _sweep(run, check) >= 20
    finally:
        store.close()


@pytest.mark.timeout(600)
def test_a_throw_at_every_point_of_the_maintenance_loop_with_its_masks_kept(
    ram_store_dir: Path,
) -> None:
    """Review of part b: ``test_state_store_cancellation``'s loop sweep, masks kept.

    That sweep raises at each point whatever the thread's masking state; this one throws
    as the registry does (deferred inside a masked section, delivered as it ends), and
    counts the registry's own points too (a ``MaskedLock``'s enter and exit, unmasked on
    either side). Each run must end with the ``AsyncCancelled``, nothing left deferred,
    and the store passing every invariant of that sweep (``_assert_consistent``). It passes
    on bfd6004f too, whose loop undid a lock left held on its way out (``_release_held``):
    it guards part b's removal of that undo.
    """
    from .test_state_store_cancellation import _assert_consistent, _injected_run, _seed_map

    rng = random.Random(311)
    inj = _ThrowInjector()
    store = StateStore.open(ram_store_dir)
    try:
        m = _seed_map(store, rng)
        k, fired_at = 0, 0
        budget = time.monotonic() + 500  # a runaway guard (the other sweep's note)
        with inj.installed():
            while time.monotonic() < budget:
                k += 1
                run = _injected_run(store, rng, inj, k, False)  # type: ignore[arg-type]
                fired, err, _reader = run
                left = _deferred.pop(inj.armed, None)
                assert left is None, f"point {k}: {inj.where}: left deferred"
                if not fired:
                    assert err is None, err
                    m = _assert_consistent(store, m, rng, new_driver=False)
                    break
                assert isinstance(err, AsyncCancelled), (k, inj.where, err)
                fired_at += 1
                try:
                    m = _assert_consistent(store, m, rng, new_driver=k % 8 == 0)
                except AssertionError as e:
                    raise AssertionError(f"point {k}: {inj.where}: {e}") from e
            else:  # pragma: no cover - the budget is generous
                pytest.fail(f"the sweep did not finish in its budget (k = {k})")
        assert fired_at >= 40, fired_at
        m = _assert_consistent(store, m, rng)
    finally:
        store.close()


# -- follow-ups (Elder, 2026-12-24): an ordinary error, then a throw inside its handler -------

_STORE_FILES = frozenset(str(p) for p in Path(_store_mod.__file__).parent.glob("*.py"))
_OS_STEPS = frozenset({"replace", "fsync", "open"})


class _InjectedError(sqlite3.OperationalError):
    """The ordinary error: a store statement fails (a full disk, an I/O error)."""


class _InjectedOSError(OSError):
    """The ordinary error of a file-system step (a fresh load's rename or fsync)."""


class _ErrorThenThrow(_ThrowInjector):
    """An ordinary error at the ``j``-th step, then a throw at the ``k``-th point after it.

    A step is a call the state-store modules make to SQLite (a ``Connection`` or ``Cursor``
    method) or to the file system (``os.replace``, ``os.fsync``, ``os.open``). The error
    replaces the call (it never runs), as a failing statement or rename would. The writer's
    reopen after a swap (``_connect``) is not a step: if the store file cannot be opened
    there is no store left to be consistent. From the error on, the points are
    ``_ThrowInjector``'s, so the throw lands at every point of the error's handler (and of
    the unwinding after it) in turn, deferred where the thread is masked, as ``_throw_to``
    defers it.
    """

    def __init__(self) -> None:
        super().__init__()
        self.j = 0
        self.steps = 0
        self.error: BaseException | None = None
        self.error_where = ""

    def arm_error(self, j: int, k: int) -> None:
        self.arm(k)
        self.ident = 0  # until ``go``: only the operation's own steps and points count
        self.j, self.steps, self.error, self.error_where = j, 0, None, ""

    def go(self) -> None:
        self.ident = self.armed

    def _hit(self, code: Any, kind: str, offset: int) -> None:
        if self.error is not None:
            super()._hit(code, kind, offset)

    def _call(self, code: Any, offset: int, f: Any, arg0: Any) -> None:
        me = self.ident
        if self.error is not None or not me or threading.get_ident() != me:
            return
        if code.co_filename not in _STORE_FILES or code.co_name == "_connect":
            return
        owner = getattr(f, "__objclass__", None)
        if owner is sqlite3.Connection or owner is sqlite3.Cursor:
            err: BaseException = _InjectedError(f"injected at {f.__name__}")
        elif getattr(f, "__module__", None) == "posix" and f.__name__ in _OS_STEPS:
            err = _InjectedOSError(errno.EIO, f"injected at os.{f.__name__}")
        else:
            return
        if _in_finaliser():
            return
        self.steps += 1
        if self.steps != self.j:
            return
        self.error = err
        line = next((p[0] for o, p in enumerate(code.co_positions()) if 2 * o == offset), 0)
        self.error_where = f"{f.__name__} in {code.co_qualname} (line {line})"
        raise err


def _caused_by(exc: BaseException, err: BaseException) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if seen is err:
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def _error_sweep(
    run: Callable[[_ErrorThenThrow], None],
    check: Callable[[_ErrorThenThrow], None],
    shard: tuple[int, int] = (0, 1),
) -> tuple[int, int]:
    """Every interleaving of one ordinary error and one throw in ``run``.

    For j = 1, 2, ... past the last step, the ``j``-th step fails; for k = 1, 2, ... past
    the last point after it, a throw lands at the ``k``-th (``run`` calls ``inj.go()`` just
    before the operation). Each run must raise the throw if it was delivered (GHC's delivery
    at the unmask point replaces the exception being handled), else the error (or nothing,
    where the store handles it), leave nothing deferred or masked, and pass ``check``.
    Returns the steps and the (step, point) pairs with a throw delivered. ``shard`` = (s, n):
    for each step only the points k = s + 1 (mod n), as in ``_sweep``; the pairs returned
    are still all of them (each step's run past its last point counts its points).
    """
    inj = _ErrorThenThrow()
    s, n_shards = shard
    me = threading.get_ident()
    pairs = 0
    with inj.installed():
        for j in range(1, 10_000):
            for k in range(1 + s, 100_000, n_shards):
                inj.arm_error(j, k)
                raised: BaseException | None = None
                try:
                    run(inj)
                except BaseException as e:
                    raised = e
                finally:
                    inj.disarm()
                at = f"step {j} ({inj.error_where or '-'}), point {k} ({inj.where or '-'})"
                if inj.steps < j:  # past the last step: nothing failed, nothing thrown
                    assert raised is None, f"{at}: {raised!r}"
                    return j - 1, pairs
                assert _deferred.pop(me, None) is None, f"{at}: left deferred"
                assert not _rr_mod._mask_depth.get(me), f"{at}: left masked"
                if inj.fired:
                    ok = isinstance(raised, AsyncCancelled)
                else:
                    ok = raised is None or _caused_by(raised, inj.error)
                verdict = f"{at}: raised {raised!r} (the throw {'was' if inj.fired else 'was not'} delivered)"
                # The tracebacks hold the operation's frames, and their cursors a statement in
                # progress on the writer ("table is locked" for the next ``DROP TABLE``): the
                # caller of a store that raised drops them, so the sweep does too.
                inj.error = None
                del raised
                gc.collect()
                assert ok, verdict
                try:
                    check(inj)
                except AssertionError as e:
                    raise AssertionError(f"{at}: {e}") from e
                if not inj.fired:
                    pairs += inj.n  # this step's points, every shard's
                    break
    raise AssertionError("the sweep never ran past its last step")  # pragma: no cover


def _assert_writer_consistent(store: StateStore) -> None:
    """No transaction, load or lock left; every cache the store keeps agrees with its rows."""
    assert not store._db.in_transaction, "the write transaction was left open"
    assert store._in_load == 0, "the load was left in progress"
    assert not store._staging, "the store was left staging"
    assert not store._staging_path.exists(), "the staging file was left behind"
    assert not store._lock.locked(), "_lock left held"
    db = store._db
    for name, owners in store._owners.items():
        on_disk = {r[0] for r in db.execute(f"SELECT DISTINCT owner FROM {name}")}
        assert owners == on_disk, f"the {name} owner cache disagrees with its rows"
    gen, names = store._pool_names
    if gen == store._file_gen:
        on_disk = dict(db.execute("SELECT id, pool FROM pool_ids").fetchall())
        assert {i: bytes(k) for i, k in names.items()} == on_disk, "the pool-name cache"
    frozen = {r[0]: str(r[1]).split() for r in db.execute("SELECT gid, tables FROM frozen_groups")}
    for (g, gid), _h in list(store._groups.items()):
        if g == store._file_gen:
            assert gid in frozen, f"group {gid} registered but not in frozen_groups"
    owned = {t for ts in frozen.values() for t in ts}
    owned |= {r[0] for r in db.execute("SELECT name FROM dead_tables")}
    for (t,) in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'"):
        if t[:1] == "g" and "_" in t and t[1 : t.index("_")].isdigit():
            assert t in owned, f"table {t} of no group: a failed build left a trace"


def _next_flush_works(store: StateStore, keys: list[Any]) -> Any:
    nxt = store.anchor_map(INSTANT_STAKE).copy()
    nxt[keys[1]] = CompactCoin(1)
    store.flush([nxt], label=b"next")
    assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(nxt.items())
    return nxt


def _instant_stake(store: StateStore) -> dict[bytes, Any]:
    return dict(store.anchor_map(INSTANT_STAKE).items())


def _rows_of(store: StateStore) -> dict[bytes, int]:
    """The writer's ``instant_stake`` rows as they are on disk (key blob -> coin)."""
    return dict(store._db.execute(f"SELECT key, coin FROM {INSTANT_STAKE.name}").fetchall())


@pytest.mark.timeout(900)
@pytest.mark.fresh_heap
def test_an_error_then_a_throw_in_its_handler_never_leaves_a_flush_half_done(
    tmp_path: Path,
) -> None:
    """Elder's follow-up 1 (2026-12-24), the flush: an ordinary error, then a throw.

    Each statement of the flush fails in turn (``_ErrorThenThrow``) and, for each, a throw
    lands at every point after it: in the rollback handler, at the start of
    ``_abort_flush`` (``_forget_pool_names``) included. After every pair the writer has no
    transaction open, the anchor is the old version or the new one (rows and label agree,
    a version below a moved anchor stale), the caches agree with the rows, the throw is
    what surfaces when it was delivered, and the next flush works.
    """
    store, m, keys = _seeded(tmp_path, 9)
    owner = b"\x01" * 28
    state: dict[str, Any] = {"base": m, "label": b"v0", "n": 0}
    try:

        def run(inj: _ErrorThenThrow) -> None:
            state["n"] += 1
            n = state["n"]
            new = state["base"].copy()
            new[keys[n % len(keys)]] = CompactCoin(n)
            state["new"] = new
            members = set(keys[: 1 + n % 4])
            inj.go()
            store.flush([new], {POOL_DELEGATORS: {owner: members}}, label=b"n%d" % n)

        def check(inj: _ErrorThenThrow) -> None:
            _assert_writer_consistent(store)
            old, new = state["base"], state["new"]
            label = store.label
            if label == state["label"]:  # not committed: the old version still reads
                assert _instant_stake(store) == dict(old.items())
            else:
                assert _instant_stake(store) == dict(new.items()), "committed rows differ"
                with pytest.raises(StaleVersionError):
                    old[keys[0]]  # the anchor moved past it
            state["base"], state["label"] = _next_flush_works(store, keys), b"next"

        steps, pairs = _error_sweep(run, check)
        assert steps >= 15 and pairs >= 60, (steps, pairs)
    finally:
        store.close()


@pytest.mark.timeout(900)
@pytest.mark.fresh_heap
def test_an_error_then_a_throw_in_its_handler_never_leaves_a_build_half_done(
    tmp_path: Path,
) -> None:
    """Elder's follow-up 1 (2026-12-24), a group build: an ordinary error, then a throw.

    After every pair: no transaction open, the group either registered and in
    ``frozen_groups`` or without a trace (no table of it left), and the next flush works.
    """
    store, _m, keys = _seeded(tmp_path, 10)
    try:

        def fill(g: Any) -> None:
            store._db.execute(
                f"INSERT INTO {g.tables['pools']} VALUES (?, ?)", (b"\x02" * 28, b"s")
            )

        def run(inj: _ErrorThenThrow) -> None:
            inj.go()
            store.building("stake", _snapshots_mod.STAKE_DDL, fill)

        def check(inj: _ErrorThenThrow) -> None:
            _assert_writer_consistent(store)
            _next_flush_works(store, keys)

        steps, pairs = _error_sweep(run, check)
        assert steps >= 8 and pairs >= 20, (steps, pairs)
    finally:
        store.close()


@pytest.mark.timeout(900)
@pytest.mark.fresh_heap
def test_an_error_then_a_throw_in_its_handler_never_leaves_an_in_place_load_half_done(
    tmp_path: Path,
) -> None:
    """Elder's follow-up 1 (2026-12-24), an in-place load: an ordinary error, then a throw.

    After every pair: no transaction open, ``_in_load`` clear, the table either as it was
    or as loaded, and the next flush works.
    """
    store, _m, keys = _seeded(tmp_path, 11)
    blobs = [r[0] for r in store._db.execute(f"SELECT key FROM {INSTANT_STAKE.name} LIMIT 5")]
    state: dict[str, Any] = {"n": 0}
    try:

        def run(inj: _ErrorThenThrow) -> None:
            state["n"] += 1
            n = state["n"]
            state["before"] = _rows_of(store)
            state["loaded"] = {kb: n for kb in blobs}
            inj.go()
            store.load_map(INSTANT_STAKE, [(kb, CompactCoin(n)) for kb in blobs])

        def check(inj: _ErrorThenThrow) -> None:
            _assert_writer_consistent(store)
            assert _rows_of(store) in (state["before"], state["loaded"]), "a partial load"
            _next_flush_works(store, keys)

        steps, pairs = _error_sweep(run, check)
        assert steps >= 8 and pairs >= 30, (steps, pairs)
    finally:
        store.close()


@pytest.mark.timeout(900)
@pytest.mark.fresh_heap
@pytest.mark.parametrize("shard", range(_SHARDS), ids=_SHARD_IDS)
def test_an_error_then_a_throw_in_its_handler_never_leaves_a_fresh_load_half_done(
    tmp_path: Path, shard: int
) -> None:
    """Elder's follow-up 1 (2026-12-24), a fresh load and its swap: an error, then a throw.

    The load writes the staging file (a table and a group), commits it and swaps it in
    (``_swap_in``). After every pair: either the old store (its rows, its label, its file
    generation, so a group of the old file is still readable) or the new one (the loaded
    rows, no label, a new generation); no transaction open on the writer, no staging file
    left, the writer open, and the next flush works.
    """
    store, _m, keys = _seeded(tmp_path, 12)
    blobs = [r[0] for r in store._db.execute(f"SELECT key FROM {INSTANT_STAKE.name} LIMIT 5")]
    state: dict[str, Any] = {"n": 0}

    def anchor_group() -> Any:
        def fill(g):
            pass
            return g

        g = store.building("stake", _snapshots_mod.STAKE_DDL, fill)
        store.flush([], groups=[g.gid])
        return g

    state["group"] = anchor_group()
    try:

        def run(inj: _ErrorThenThrow) -> None:
            state["n"] += 1
            n = state["n"]
            state["before"], state["label"] = _rows_of(store), store.label
            state["gen"] = store._file_gen
            state["loaded"] = {kb: n for kb in blobs}
            inj.go()

            def load():
                store.load_map(INSTANT_STAKE, [(kb, CompactCoin(n)) for kb in blobs])
                store.building("stake", _snapshots_mod.STAKE_DDL, lambda g: None)

            store.loading(load, fresh=True)

        def check(inj: _ErrorThenThrow) -> None:
            store._db.execute("SELECT 1")  # the writer is open
            _assert_writer_consistent(store)
            if store._file_gen == state["gen"]:  # the old store, whole
                assert _rows_of(store) == state["before"], "the old rows changed"
                assert store.label == state["label"]
                state["group"].check()  # the old file's group still reads
            else:
                assert _rows_of(store) == state["loaded"], "the new store is not the load"
                assert store.label is None
                with pytest.raises(StaleVersionError):
                    state["group"].check()
                state["group"] = anchor_group()
            _next_flush_works(store, keys)

        steps, pairs = _error_sweep(run, check, (shard, _SHARDS))
        assert steps >= 10 and pairs >= 100, (steps, pairs)
    finally:
        store.close()


@pytest.mark.timeout(600)
@pytest.mark.fresh_heap
def test_a_throw_at_every_point_of_parallel_reads_unmaps_and_returns_every_reader(
    tmp_path: Path,
) -> None:
    """Elder's follow-up 2 (2026-12-24): ``_read_parallel``'s readers, thrown into anywhere.

    Three mapped readers, with a throw at every point of the call, its ``finally`` (each
    reader's hand-back) included. Before the fix a throw in one ``lease.release()`` left the
    rest to their finalisers, which gave them back to the pool still mapped
    (``mmap_size`` on: the store file's pages in the reader's address space for good).
    After every point: each scan connection idle in the pool, unmapped (its ``mmap_size``
    read back), in no read transaction, and nothing pinning the WAL (a frame flushed now
    folds back whole).
    """
    store, _m, keys = _seeded(tmp_path, 13)
    q = (f"SELECT count(*) FROM {INSTANT_STAKE.name}", ())
    try:

        def run(k: int) -> None:
            assert _snapshots_mod._read_parallel(store, [q, q, q]) == [[(60,)]] * 3
            assert k > 1, "the first point of the finally was never reached"

        def check(fired: bool, where: str) -> None:
            gc.collect()
            store.checkpoint()  # a holder of ``_lock``: drains ``_released``
            assert not store._released
            for db in store._open_readers:
                assert db in store._readers, "a reader left leased"
                assert not db.in_transaction, "a reader left in its read transaction"
                assert db.execute("PRAGMA mmap_size").fetchone()[0] == 0, "returned mapped"
            assert not store._lock.locked()
            for lk in store._scan_locks.values():
                assert not lk.locked()
            nxt = store.anchor_map(INSTANT_STAKE).copy()
            nxt[keys[2]] = CompactCoin(2)
            store.flush([nxt], label=b"next")
            assert store.checkpoint(), "a reader pins the WAL"

        assert _sweep(run, check, gate=_in_finally_of(_snapshots_mod._read_parallel)) >= 20
    finally:
        store.close()


# -- the registry owners' review (2026-12-24): one throw at every point of a fresh load -----

_MARK_KEY = b"\x02" * 28  # the one row of each marked group's ``pools`` table


def _on_disk(path: Path, sql: str) -> list[Any]:
    """``sql`` on a connection of its own to ``path``: what the store file holds now."""
    db = sqlite3.connect(path)
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


@pytest.mark.timeout(900)
def test_a_throw_at_every_point_of_a_fresh_load_keeps_the_generation_on_its_file(
    tmp_path: Path,
) -> None:
    """Registry owners' review: the rename and the move of the generation are one step.

    A fresh load (a table and a marked group, committed and swapped in by ``_swap_in``)
    with one throw at every point in turn, masks kept (``_ThrowInjector``). After every
    point the file at the store's path, the file generation (``_file_gen``), the writer and
    a reader agree: all the old store, or all the new one. The anchor's group is the one
    of that file, it passes its check and both the writer and a reader read its marker
    row, the other file's group is stale, every registered group of the generation is in
    the file's ``frozen_groups``, and the next flush works.

    The review's mutation M4 survived every test before this one: with ``os.replace`` and
    ``self._file_gen = new_gen`` outside ``_swap_in``'s masked section, a throw at the
    rename's return left the generation on the old file. ``_swap_in``'s ``finally``
    reopened the writer on the new file, and ``_staged_load``'s handler, seeing
    ``_file_gen != new_gen``, took "not renamed" and kept the old generation, so the old
    file's groups read as valid on a file that no longer holds them. With M4 applied this
    sweep fails at point 333 of 363, the throw at ``os.replace``'s return ("a new file
    under the old generation"); on the real code it passes at every point. One throw per
    run and no collection, so it runs in process.
    """
    store, _m, keys = _seeded(tmp_path, 16)
    blobs = [r[0] for r in store._db.execute(f"SELECT key FROM {INSTANT_STAKE.name} LIMIT 5")]
    state: dict[str, Any] = {"n": 0}

    def anchored_group(mark: bytes) -> None:
        def fill(g):
            store._db.execute(f"INSERT INTO {g.tables['pools']} VALUES (?, ?)", (_MARK_KEY, mark))
            return g

        g = store.building("stake", _snapshots_mod.STAKE_DDL, fill)
        store.flush([], groups=[g.gid])
        state["group"], state["mark"] = g, mark

    def before_next() -> None:  # outside the run: a throw lands only in the load
        state["n"] += 1
        state["before"], state["label"] = _rows_of(store), store.label
        state["gen"], state["new"] = store._file_gen, None
        state["loaded"] = {kb: state["n"] for kb in blobs}

    anchored_group(b"old0")
    before_next()
    try:

        def run(k: int) -> None:
            n = state["n"]

            def load():
                store.load_map(INSTANT_STAKE, [(kb, CompactCoin(n)) for kb in blobs])

                def fill(g):
                    state["new"] = g
                    store._db.execute(
                        f"INSERT INTO {g.tables['pools']} VALUES (?, ?)", (_MARK_KEY, b"new%d" % n)
                    )

                store.building("stake", _snapshots_mod.STAKE_DDL, fill)

            store.loading(load, fresh=True)

        def check(fired: bool, where: str) -> None:
            store._db.execute("SELECT 1")  # the writer is open
            rows_sql = f"SELECT key, coin FROM {INSTANT_STAKE.name}"
            on_disk = dict(_on_disk(store._path, rows_sql))
            swapped = on_disk == state["loaded"]
            assert swapped or on_disk == state["before"], "the file is neither store"
            old_g, new_g = state["group"], state["new"]
            if swapped:
                assert store._file_gen != state["gen"], "a new file under the old generation"
                assert store.label is None
                want, live, stale, mark = state["loaded"], new_g, old_g, b"new%d" % state["n"]
            else:
                assert store._file_gen == state["gen"], "the old file under a new generation"
                assert store.label == state["label"]
                want, live, stale, mark = state["before"], old_g, new_g, state["mark"]
            assert _rows_of(store) == want, "the writer has the other file open"
            # and each group registered under the generation is in that file
            _assert_writer_consistent(store)
            (read,) = _snapshots_mod._read_parallel(store, [(rows_sql, ())])
            assert dict(read) == want, "a reader has the other file open"
            assert store.anchor_groups() == [live.gid], "the anchor's groups are another file's"
            live.check()
            assert store.open_group(live.gid) is live, "the registered handle is another"
            mark_sql = f"SELECT key, snap FROM {live.tables['pools']}"
            assert store._db.execute(mark_sql).fetchall() == [(_MARK_KEY, mark)]
            assert _snapshots_mod._read_parallel(store, [(mark_sql, ())]) == [[(_MARK_KEY, mark)]]
            if stale is not None:
                with pytest.raises(StaleVersionError):
                    stale.check()
            _next_flush_works(store, keys)
            if swapped:
                anchored_group(b"old%d" % state["n"])
            before_next()

        assert _sweep(run, check) >= 300
    finally:
        store.close()


# -- adversarial review of the follow-ups (2026-12-24): two throws, the second in the redo ---

# The residual: a first throw in the registry's mask entry (``MaskedLock.masked()`` before the
# mask holds), or in the writer's reopen after a swap (``_connect``: unmasked, since the open
# can wait in SQLite's busy handler), then a second at the redo's jump back, outside its ``try``.
_RESIDUAL = frozenset({"MaskedLock.masked", "_MaskedSection.__enter__", "_mask_push", "_connect"})
_SECOND_WITHIN = 12  # the second throw: each of the 12 points after the first (the redo's)


class _TwoThrows(_ErrorThenThrow):
    """``_ErrorThenThrow``, then a second throw ``d`` points after the first (masks kept)."""

    def __init__(self) -> None:
        super().__init__()
        self.d = 0
        self.n2 = 0
        self.second = False
        self.where2 = ""

    def arm_two(self, j: int, k: int, d: int) -> None:
        self.arm_error(j, k)
        self.d, self.n2, self.second, self.where2 = d, 0, False, ""

    def _hit(self, code: Any, kind: str, offset: int) -> None:
        if self.error is None:
            return
        if not self.fired:
            super()._hit(code, kind, offset)
            return
        me = self.ident
        if self.second or not me or threading.get_ident() != me:
            return
        if code.co_filename not in self.files or _in_finaliser():
            return
        self.n2 += 1
        if self.n2 != self.d:
            return
        self.second = True
        line = next((p[0] for o, p in enumerate(code.co_positions()) if 2 * o == offset), 0)
        self.where2 = f"{kind} in {code.co_qualname} (line {line})"
        exc = AsyncCancelled()
        if _rr_mod._mask_depth.get(me):
            self.where2 += " (deferred: masked)"
            _deferred[me] = exc
            return
        raise exc


def _repair(store: StateStore) -> None:
    """Undo what the residual left, as the next open would.

    An open transaction, a staging file, the writer closed, or the writer left on the
    staging file under the new generation (a fresh load whose cleanup never put the old
    writer back; on 78db443d only, the sweep now fails on it): the next open has the file at
    the store's path open, under a generation of its own.
    """
    try:
        writer_file = Path(store._db.execute("PRAGMA database_list").fetchone()[2])
    except sqlite3.ProgrammingError:  # the reopen after a swap was skipped
        store._db = _store_mod._connect(store._path, _store_mod._PAGE_CACHE_KIB)
    else:
        if writer_file.name != store._path.name:  # left on the staging file
            store._db.close()  # its transaction, if open, is rolled back
            store._db = _store_mod._connect(store._path, _store_mod._PAGE_CACHE_KIB)
            store._file_gen, store._next_file_gen = store._next_file_gen, store._next_file_gen + 1
    if store._db.in_transaction:
        store._db.execute("ROLLBACK")
    _store_mod._remove_db_files(store._staging_path)
    store._forget_pool_names()
    store._invalidate()


def _assert_on_the_store_file(store: StateStore) -> None:
    """The writer has the file at the store's path open, and a reader reads what it reads."""
    writer_file = Path(store._db.execute("PRAGMA database_list").fetchone()[2])
    assert writer_file.name == store._path.name, f"the writer is on {writer_file.name}"
    sql = f"SELECT key, coin FROM {INSTANT_STAKE.name}"
    (read,) = _snapshots_mod._read_parallel(store, [(sql, ())])
    assert dict(read) == _rows_of(store), "a reader reads another file than the writer"


@pytest.mark.timeout(900)
@pytest.mark.parametrize("what", ["flush", "build", "in-place load", "fresh load"])
@pytest.mark.parametrize("shard", range(_SHARDS), ids=_SHARD_IDS)
def test_an_error_then_two_throws_never_leave_a_rollback_half_done(
    tmp_path: Path, what: str, shard: int
) -> None:
    """Adversarial review of the follow-ups: an ordinary error, a throw, then a second throw.

    The second throw lands at each of the 12 points after the first. These cover the rest of
    the handler and the redo itself, its jump back included (the jump is the first point
    after a throw the redo caught). One registry throws at most once to a thread: one
    ``AsyncCancelled`` to a worker (``cancel_thread``, vibe/core/resource_registry.py:940-946)
    and only the first linked failure to its owner (``_deliver``'s ``_first_failure``; one
    arriving while the registry closes is kept, not thrown, resource_registry.py:1098-1114).
    A second throw still reaches a store thread from module-level ``link()``, which throws
    once per linked thread that fails, with no dedup (resource_registry.py:1351-1363); as a
    worker's ``AsyncCancelled`` plus a failure from another registry or a ``link()``; or from
    the redelivery helper, which throws again an exception a callback swallowed
    (``_redelivering_hook``, resource_registry.py:505-550). Unmasked, the redo's cleanup
    could take the first throw anywhere in it, and a second then landed at the loop's jump
    back (``continue``), outside its ``try``. That skipped the cleanup and left the write
    transaction open, or for a fresh load the staging file behind. It failed on 25f0225d
    for every operation, with the first throw at the cleanup's start (``_abort_flush``,
    ``_forget_pool_names``) and the second at the jump: a flush at step 4, a build and an
    in-place load at step 2, a fresh load at step 1.

    The cleanup now runs masked (``MaskedLock.masked()``), as a ``bracket`` release does
    (LedgerDB/V2.hs:629-633 at 88ae3dbc), so a throw during it waits for it to end. What is
    left is ``_RESIDUAL``: a first throw in the registry's mask entry itself, before the
    mask holds, or in the writer's reopen after a swap, then a second at the jump. The
    reopen stays unmasked because the open can wait in SQLite's busy handler for up to its
    5 s timeout, past the 2 s exit bound. The residual needs two throws within a few
    bytecodes, so it is counted here, not failed: accepted and recorded (Elder, 2026-12-24;
    the gap entry "the ledger store's rollback cleanup cannot run masked from the moment a
    throw lands", docs/specs/gaps/storage.md), since what it leaves is what a crash there
    leaves, and ``_repair`` undoes it as the next open would. After a repair the writer must
    be on the store's file and a reader must read what it reads: before the review of these
    follow-ups (2026-12-24), ``_repair`` left a writer that the residual had left on the
    staging connection where it was. The rest of the sweep then ran on a staging file
    ``_repair`` had just unlinked, and what the residuals left was miscounted (105 writers
    on the staging file, 40 of them committed; repaired, 65, none committed). Every other
    pair must leave the writer consistent and surface a throw.

    Elder's decision 3 (2026-12-24): a fresh load's handler puts the old writer and its
    generation back first, with plain attribute stores, so no residual case may leave the
    writer on the staging file any more. The sweep records what each case left
    (``_residual_left``) and fails on one that does. Measured: a flush 95 of 4,777 pairs
    (90 the transaction open, 5 only the caches), a build 35 of 1,645 (30, 5), an in-place
    load 35 of 1,801 (30, 5), a fresh load 250 of 16,491 (215 the staging file only, 35 the
    writer closed after the rename; on 78db443d 150, 65 the writer on the staging file, 35).

    Each run ends with a collection (the tracebacks hold cursors), so the sweep runs in a
    subprocess, as the lock stress does. A collection costs as much as the heap, and an
    xdist worker's heap is a whole suite's. Each operation runs as ``_SHARDS`` tests, each
    taking every ``_SHARDS``-th first throw (``_two_throw_sweep``'s ``shard``); the counts
    above are the shards' sums.
    """
    code = (
        "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
        "import ledger.test_state_store_masked_locks as t; "
        "import json; p, r, left = t._two_throw_sweep(Path(sys.argv[2]), sys.argv[3], "
        "(int(sys.argv[4]), int(sys.argv[5]))); "
        "print('RESULT', p, r, json.dumps(left))"
    )
    tests = str(Path(__file__).parents[1])
    result = subprocess.run(
        [sys.executable, "-c", code, tests, str(tmp_path), what, str(shard), str(_SHARDS)],
        capture_output=True,
        text=True,
        timeout=850,
    )
    assert result.returncode == 0, (result.stdout + result.stderr)[-6000:]
    out = result.stdout.split("RESULT")[1].split(None, 2)
    pairs, residual, left = int(out[0]), int(out[1]), json.loads(out[2])
    assert pairs >= 40, (pairs, residual, left)
    assert sum(left.values()) == residual, left
    # Elder's decision 3 (2026-12-24): the handler puts the old writer back first, with plain
    # attribute stores, so no residual leaves the writer on the staging file (65 of 250 did)
    assert not left.get(_ON_STAGING), (pairs, residual, left)


_ON_STAGING = "the writer on the staging file, its transaction open"


def _residual_left(store: StateStore) -> str:
    """What a residual case left, before ``_repair`` undoes it (the gap entry's breakdown)."""
    try:
        writer_file = Path(store._db.execute("PRAGMA database_list").fetchone()[2])
    except sqlite3.ProgrammingError:
        return "the writer closed after the rename"
    if writer_file.name != store._path.name:
        return _ON_STAGING
    if store._staging_path.exists():
        return "the staging file" + (", the transaction open" if store._db.in_transaction else "")
    if store._db.in_transaction:
        return "the transaction open"
    return "only the caches"


def _two_throw_sweep(
    tmp_path: Path, what: str, shard: tuple[int, int] = (0, 1)
) -> tuple[int, int, dict[str, int]]:
    """The sweep of ``test_an_error_then_two_throws_never_leave_a_rollback_half_done``.

    Returns the pairs checked, the residual cases and what each left (``_residual_left``).
    ``shard`` = (s, n): for each step only the first throws at points k = s + 1 (mod n), as
    in ``_sweep``; the counts returned are this shard's.
    """
    s, n_shards = shard
    store, m, keys = _seeded(tmp_path, 15)
    blobs = [r[0] for r in store._db.execute(f"SELECT key FROM {INSTANT_STAKE.name} LIMIT 5")]
    owner = b"\x01" * 28
    state: dict[str, Any] = {"n": 0}

    def op() -> None:
        state["n"] += 1
        n = state["n"]
        if what == "flush":
            new = store.anchor_map(INSTANT_STAKE).copy()
            new[keys[n % len(keys)]] = CompactCoin(n)
            store.flush(
                [new], {POOL_DELEGATORS: {owner: set(keys[: 1 + n % 4])}}, label=b"n%d" % n
            )
        elif what == "build":
            store.building("stake", _snapshots_mod.STAKE_DDL, lambda g: None)
        elif what == "in-place load":
            store.load_map(INSTANT_STAKE, [(kb, CompactCoin(n)) for kb in blobs])
        else:

            def load():
                store.load_map(INSTANT_STAKE, [(kb, CompactCoin(n)) for kb in blobs])
                store.building("stake", _snapshots_mod.STAKE_DDL, lambda g: None)

            store.loading(load, fresh=True)

    inj = _TwoThrows()
    me = threading.get_ident()
    pairs = residual = 0
    left: dict[str, int] = {}
    try:
        with inj.installed():
            for j in range(1, 10_000):
                for k in range(1 + s, 10_000, n_shards):
                    for d in range(1, _SECOND_WITHIN + 1):
                        inj.arm_two(j, k, d)
                        raised: BaseException | None = None
                        try:
                            inj.go()
                            op()
                        except BaseException as e:
                            raised = e
                        finally:
                            inj.disarm()
                        if inj.steps < j:
                            break
                        at = (
                            f"step {j} ({inj.error_where}), point {k} ({inj.where or '-'}), "
                            f"then {d} ({inj.where2 or '-'})"
                        )
                        assert _deferred.pop(me, None) is None, f"{at}: left deferred"
                        assert not _rr_mod._mask_depth.get(me), f"{at}: left masked"
                        ok = not inj.fired or isinstance(raised, AsyncCancelled)
                        inj.error = None
                        del raised
                        gc.collect()  # the tracebacks hold cursors (``_error_sweep``)
                        assert ok, f"{at}: the throw did not surface"
                        first_in_entry = inj.where.split(" in ")[-1].split(" (")[0] in _RESIDUAL
                        if inj.second and first_in_entry and inj.where2.startswith("JUMP"):
                            residual += 1
                            kind = _residual_left(store)
                            left[kind] = left.get(kind, 0) + 1
                            _repair(store)
                            try:
                                _assert_on_the_store_file(store)
                            except AssertionError as e:
                                raise AssertionError(f"{at}: repaired: {e}") from e
                        else:
                            try:
                                _assert_writer_consistent(store)
                            except (AssertionError, sqlite3.Error) as e:
                                raise AssertionError(f"{at}: {e}") from e
                            if inj.second:
                                pairs += 1
                        _next_flush_works(store, keys)
                        if not inj.second:
                            break
                    if inj.steps < j or not inj.fired:
                        break
                if inj.steps < j:
                    break
    finally:
        store.close()
    return pairs, residual, left


# -- adversarial review of the follow-ups (2026-12-24): a throw in contextlib's frames -------

_CONTEXTLIB_FILES = frozenset({contextlib.__file__})
_SECTIONS = ["in-place load", "fresh load", "build", "bulk section", "mapped reads"]


@pytest.mark.timeout(600)
@pytest.mark.parametrize("what", _SECTIONS)
@pytest.mark.fresh_heap
def test_a_throw_in_contextlib_frames_of_a_store_section_leaves_nothing_held(
    tmp_path: Path, what: str
) -> None:
    """A throw at every point of a store section, contextlib's frames included, kept alive.

    Until Elder's decision 1 (2026-12-24) ``loading``, ``building``, ``bulk_section`` and
    ``snapshots._mapped_reads`` were ``@contextmanager`` generators that held ``_lock`` (and
    the write transaction, the raised count, the writer's map) across their ``yield``.
    ``_GeneratorContextManager.__enter__`` and ``__exit__`` are Python frames: a throw could
    land at ``__exit__``'s start, or as ``__enter__``'s ``next(gen)`` returned, before the
    generator was resumed or the ``with`` covered it. The generator then stayed suspended,
    holding all of it, for as long as the exception's traceback lived (it holds
    ``__exit__``'s frame, whose ``self`` holds the generator), and a registry thread's
    exception lives on in its ``Thread`` (``_run`` keeps it for ``wait_thread``). On a
    registry worker the lock was then held by a thread that had ended, and a flush on any
    other thread waited for good. Haskell's ``bracket`` (``withStateRef``,
    LedgerDB/V2.hs:623-633, and ``withForkerByRollback``, V2.hs:693-697, at 88ae3dbc) takes
    the body as a continuation, so no such frame exists between its masked acquire, the body
    and its masked release; the store now takes the body as a function the same way.

    The throw lands at every point of the store's modules, the registry, ``threading`` and
    contextlib (``_SWEEP_FILES`` plus contextlib), masks kept, and the exception is kept as
    the registry keeps it while the state is read: no lock held, no transaction open, no
    load in progress, no staging, the bulk count back to zero, the writer unmapped and on
    the store's file. Only then is the exception dropped and the next flush run. Failed on
    25f0225d and on 78db443d (the same code), where this test was a strict xfail swept over
    contextlib's frames only: a build at point 6 (``next``'s return in ``__enter__``),
    ``_lock`` held; both loads at point 11, the transaction open and ``_in_load`` set.
    """
    store, _m, keys = _seeded(tmp_path, 14)
    blobs = [r[0] for r in store._db.execute(f"SELECT key FROM {INSTANT_STAKE.name} LIMIT 5")]
    kept: list[BaseException] = []
    try:

        def build() -> None:
            store.building("stake", _snapshots_mod.STAKE_DDL, lambda g: None)

        def run(k: int) -> None:
            try:
                if what == "in-place load":
                    store.load_map(INSTANT_STAKE, [(kb, CompactCoin(k)) for kb in blobs])
                elif what == "fresh load":
                    store.loading(
                        lambda: store.load_map(
                            INSTANT_STAKE, [(kb, CompactCoin(k)) for kb in blobs]
                        ),
                        fresh=True,
                    )
                elif what == "build":
                    build()
                elif what == "bulk section":
                    store.bulk_section(build)
                else:
                    _snapshots_mod._mapped_reads(store, build)
            except AsyncCancelled as e:
                kept.append(e)  # as ``Thread._run`` keeps a registry thread's exception
                raise

        def check(fired: bool, where: str) -> None:
            assert not store._lock.locked(), "_lock left held"
            assert not store._db.in_transaction, "the transaction was left open"
            assert not store._in_load, "the load was left in progress"
            assert not store._staging, "the store was left staging"
            assert not store._staging_path.exists(), "the staging file was left behind"
            assert store._defer_release == 0, "the bulk section's count was left raised"
            assert store._db.execute("PRAGMA mmap_size").fetchone()[0] == 0, "left mapped"
            _assert_on_the_store_file(store)
            kept.clear()
            gc.collect()  # the tracebacks hold cursors (``_error_sweep``)
            _next_flush_works(store, keys)

        assert _sweep(run, check, files=_SWEEP_FILES | _CONTEXTLIB_FILES) >= 10
    finally:
        kept.clear()
        gc.collect()
        store.close()


# -- Elder's final follow-ups of part b (2026-12-24) -----------------------------------------


def _with_backlog(tmp_path: Path, seed: int) -> StateStore:
    """A store whose boundary release a reader made partial: a backlog for ``maintain``.

    The reader (a connection of its own, in a read transaction) is gone afterwards, so a
    step can fold the backlog.
    """
    rng = random.Random(seed)
    store, _m, _keys = _seeded(tmp_path, seed)
    reader = sqlite3.connect(store.path, isolation_level=None)
    reader.execute("BEGIN")
    reader.execute(f"SELECT count(*) FROM {INSTANT_STAKE.name}").fetchone()  # pins the WAL

    def fill(g: Any) -> None:
        store._db.executemany(
            f"INSERT INTO {g.tables['pools']} VALUES (?, ?)",
            ((rng.randbytes(28), b"s" * 64) for _ in range(2_000)),
        )

    try:
        store.bulk_section(lambda: store.building("stake", _snapshots_mod.STAKE_DDL, fill))
    finally:
        reader.close()
    assert store.maintenance_pending, "the boundary release was not handed to maintenance"
    return store


def _swap_failures() -> dict[str, Callable[[pytest.MonkeyPatch, StateStore], type[BaseException]]]:
    def close_readers_error(mp: pytest.MonkeyPatch, store: StateStore) -> type[BaseException]:
        def fail() -> None:
            raise _InjectedError("injected at _close_readers")

        mp.setattr(store, "_close_readers", fail)
        return _InjectedError

    def throw_after_the_stop(mp: pytest.MonkeyPatch, store: StateStore) -> type[BaseException]:
        real = store._stop_maintenance

        def stop() -> bool:
            real()
            raise AsyncCancelled()  # lands as the stop returns, before the busy check

        mp.setattr(store, "_stop_maintenance", stop)
        return AsyncCancelled

    def dir_fsync_before_the_rename(
        mp: pytest.MonkeyPatch, store: StateStore
    ) -> type[BaseException]:
        real = _store_mod._fsync_path

        def fsync(path: Path, *, directory: bool = False) -> None:
            if directory and store._staging_path.exists():
                raise _InjectedOSError(errno.EIO, "injected at the directory fsync")
            real(path, directory=directory)

        mp.setattr(_store_mod, "_fsync_path", fsync)
        return _InjectedOSError

    return {
        "close-readers error": close_readers_error,
        "throw after the stop": throw_after_the_stop,
        "dir fsync before the rename": dir_fsync_before_the_rename,
    }


@pytest.mark.parametrize("where", list(_swap_failures()))
def test_a_failed_swap_that_keeps_the_old_store_resumes_its_maintenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Elder's decision 2 (2026-12-24): every failed swap that keeps the old store restarts
    the old store's maintenance, as the "WAL busy" path does.

    ``_swap_in`` stops maintenance (``_stop_maintenance``: the step's token invalidated, the
    backlog no longer pending) before it folds the old WAL back. On 78db443d only the "WAL
    busy" path handed the backlog back (``_begin_maintenance``); an error closing the
    readers, a throw after the stop, or an ``OSError`` at the directory fsync before the
    rename kept the old store with its backlog dropped: no step would ever fold it or drop
    its pages, and with a driver attached the writer's automatic checkpoint stayed as the
    stop left it. After each failure here: the old store, its backlog pending again with
    the automatic checkpoint off (a driver is attached), and a step folds it.
    """
    store = _with_backlog(tmp_path, 31)
    driver = store._attach_maintenance_driver()
    try:
        gen, label = store._file_gen, store.label
        assert store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        raised = _swap_failures()[where](monkeypatch, store)
        with pytest.raises(raised):
            store.loading(
                lambda: store.load_map(INSTANT_STAKE, [(b"\x03" * 29, CompactCoin(3))]), fresh=True
            )
        monkeypatch.undo()
        assert store._file_gen == gen and store.label == label, "the old store was not kept"
        assert not store._staging_path.exists()
        assert store.maintenance_pending, "the old store's backlog was dropped"
        assert store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        assert store.maintain() is True, "a step did not fold the backlog"
        assert not store.maintenance_pending
    finally:
        store._detach_maintenance_driver(driver)
        store.close()


class _NoCycleThrows(_ErrorThenThrow):
    """``_ErrorThenThrow`` without cycles of its own.

    Its ``_hit`` and ``_call`` raise from a frame that holds the exception in a local
    (``exc``, ``err``), a cycle a real ``_throw_to`` (a C call) and a real failing statement
    do not make. Here the traceback is cut below the injector's frame.
    """

    def _hit(self, code: Any, kind: str, offset: int) -> None:
        try:
            super()._hit(code, kind, offset)
        except BaseException as e:
            raise e.with_traceback(None) from None

    def _call(self, code: Any, offset: int, f: Any, arg0: Any) -> None:
        try:
            super()._call(code, offset, f, arg0)
        except BaseException as e:
            self.error = e
            raise e.with_traceback(None) from None


def _drop_and_checkpoint_work(store: StateStore) -> bool:
    """A ``DROP TABLE`` and a ``TRUNCATE`` checkpoint on the writer (a statement in progress
    on it makes the first fail with "database table is locked", the second partial).
    """
    try:
        store._db.execute("CREATE TABLE IF NOT EXISTS _probe (x)")
        store._db.execute("DROP TABLE _probe")
        return not store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
    except sqlite3.OperationalError:
        return False


@pytest.mark.timeout(600)
@pytest.mark.parametrize("what", ["build", "in-place load"])
@pytest.mark.fresh_heap
def test_a_rollback_redone_after_a_throw_leaves_no_cursor_alive_once_dropped(
    tmp_path: Path, what: str
) -> None:
    """Elder's decision 4 (2026-12-24): the redo's local no longer keeps the frames alive.

    An ordinary error at each step (one at a cursor's ``fetchone`` leaves that cursor's
    statement in progress, in a local of the failing frame), then a throw at each point
    after it. Once the caller has dropped what the store raised, with the collector off, a
    ``DROP TABLE`` and a checkpoint on the writer must work. On 78db443d they failed
    wherever the throw landed in the rollback's redo before its mask held (8 pairs for each
    operation: the build's ``SELECT`` of the next group id, the in-place load's
    ``count_rows``): the redo's ``landed`` local held the exception whose traceback holds
    the frame, a cycle, so the frames and their cursors lived until a collection.

    Left, recorded with its owner (docs/specs/gaps/storage.md, "the ledger store's rollback
    cleanup cannot run masked from the moment a throw lands"): a throw deferred in a masked
    section is raised by the registry's ``_MaskedSection.__exit__`` from a local of its own
    frame (``deferred``), the same cycle, outside the store (``vibe.core.resource_registry``,
    the S8 lane's); and a caller that keeps the exception keeps the frames whatever the store
    does. Those pairs are counted, not failed.
    """
    store, _m, keys = _seeded(tmp_path, 17)
    blobs = [r[0] for r in store._db.execute(f"SELECT key FROM {INSTANT_STAKE.name} LIMIT 5")]
    inj = _NoCycleThrows()
    me = threading.get_ident()
    pairs = deferred = 0
    try:
        with inj.installed():
            for j in range(1, 10_000):
                for k in range(1, 100_000):
                    inj.arm_error(j, k)
                    raised: BaseException | None = None
                    try:
                        inj.go()
                        if what == "build":
                            store.building("stake", _snapshots_mod.STAKE_DDL, lambda g: None)
                        else:
                            store.load_map(INSTANT_STAKE, [(kb, CompactCoin(k)) for kb in blobs])
                    except BaseException as e:
                        raised = e
                    finally:
                        inj.disarm()
                    if inj.steps < j:
                        break
                    at = f"step {j} ({inj.error_where}), point {k} ({inj.where or '-'})"
                    assert _deferred.pop(me, None) is None, f"{at}: left deferred"
                    fired, where = inj.fired, inj.where
                    inj.error = None
                    gc.disable()
                    try:
                        del raised
                        ok = _drop_and_checkpoint_work(store)
                    finally:
                        gc.enable()
                    if fired and "(deferred: masked)" in where:
                        deferred += 0 if ok else 1
                    else:
                        assert ok, f"{at}: a cursor outlived the dropped exception"
                    pairs += 1
                    gc.collect()
                    _next_flush_works(store, keys)
                    if not fired:
                        break
                if inj.steps < j:
                    break
    finally:
        store.close()
    assert pairs >= 100, (pairs, deferred)


# -- adversarial review of the final follow-ups (2026-12-24) ---------------------------------


@pytest.mark.timeout(120)
def test_a_wal_busy_swap_resumes_the_old_stores_maintenance(tmp_path: Path) -> None:
    """Review of the final follow-ups: the "WAL busy" path still hands the backlog back.

    Decision 2 moved its ``_begin_maintenance`` from the busy branch into ``_swap_in``'s
    ``finally``; no test failed when that ``finally`` was removed (the review's mutation M2
    failed only the three cases of
    ``test_a_failed_swap_that_keeps_the_old_store_resumes_its_maintenance``), so the path the
    hand-back was first written for went unpinned.
    """
    store = _with_backlog(tmp_path, 31)
    driver = store._attach_maintenance_driver()
    other = sqlite3.connect(store.path, isolation_level=None)
    try:
        gen = store._file_gen
        other.execute("BEGIN")
        other.execute(f"SELECT count(*) FROM {INSTANT_STAKE.name}").fetchone()
        m = store.anchor_map(INSTANT_STAKE).copy()
        m[_cred(random.Random(7))] = CompactCoin(7)
        store.flush([m], label=b"pinned")  # a frame the pinned reader keeps in the WAL
        with pytest.raises(RuntimeError, match="WAL busy"):
            store.loading(
                lambda: store.load_map(INSTANT_STAKE, [(b"\x03" * 29, CompactCoin(3))]), fresh=True
            )
        other.close()
        assert store._file_gen == gen and store.label == b"pinned", "the old store was not kept"
        assert store.maintenance_pending, "the old store's backlog was dropped"
        assert store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        assert store.maintain() is True, "a step did not fold the backlog"
        assert not store.maintenance_pending
    finally:
        other.close()
        store._detach_maintenance_driver(driver)
        store.close()


@pytest.mark.timeout(900)
@pytest.mark.fresh_heap
@pytest.mark.parametrize("shard", range(_SHARDS), ids=_SHARD_IDS)
def test_an_error_then_a_throw_in_a_fresh_load_never_drops_the_old_stores_backlog(
    tmp_path: Path, shard: int
) -> None:
    """Review of the final follow-ups: decision 2 on every failure path, not three of them.

    Each SQLite or file-system step of a fresh load (its swap included) fails in turn, and a
    throw lands at every point after it (``_error_sweep``), on a store with a backlog and a
    driver attached. Whenever the old store is kept its backlog must be pending again, the
    writer's automatic checkpoint off, and a step must fold it; a store swapped in has none.
    Passes on the final follow-ups (40 steps, 1,418 pairs measured); fails with the review's
    mutation M2 (no hand-back in ``_swap_in``'s ``finally``).
    """
    cur: dict[str, Any] = {}
    n = 0

    def run(inj: _ErrorThenThrow) -> None:
        nonlocal n
        n += 1
        store = _with_backlog(tmp_path / f"s{n}", 31)
        cur.update(store=store, driver=store._attach_maintenance_driver(), gen=store._file_gen)
        inj.go()
        store.loading(
            lambda: store.load_map(INSTANT_STAKE, [(b"\x03" * 29, CompactCoin(3))]), fresh=True
        )

    def check(inj: _ErrorThenThrow) -> None:
        store = cur["store"]
        try:
            if store._file_gen == cur["gen"]:  # the old store kept
                assert store.maintenance_pending, "the old store's backlog was dropped"
                assert store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
                assert store.maintain() is True, "a step did not fold the backlog"
            else:
                assert not store.maintenance_pending, "the new store has a backlog"
        finally:
            store._detach_maintenance_driver(cur["driver"])
            store.close()

    steps, pairs = _error_sweep(run, check, (shard, _SHARDS))
    assert steps >= 30 and pairs >= 1_000, (steps, pairs)


def _writer_can_begin(store: StateStore) -> None:
    """A write transaction can start on the writer (a flush would move the version SNAP reads)."""
    store._db.execute("BEGIN IMMEDIATE")
    store._db.execute("ROLLBACK")


def _in_frame_of(fn: Callable[..., Any]) -> Callable[[], bool]:
    """A gate: whether the point is in ``fn``'s own frame (not in what it calls)."""
    code = fn.__code__
    here = __file__

    def gate() -> bool:
        f: Any = sys._getframe(1)
        while f is not None and f.f_code.co_filename == here:
            f = f.f_back
        return f is not None and f.f_code is code

    return gate


@_needs_devnet
@pytest.mark.timeout(600)
@pytest.mark.fresh_heap
def test_a_throw_at_every_point_of_the_new_marks_pools_transaction_ends_it(
    tmp_path: Path,
) -> None:
    """Review of the final follow-ups: the new mark's step 3 is a section too.

    ``snap_shot_from_instant_stake`` (SNAP's new mark, every epoch boundary) holds ``_lock``,
    builds the group in ``_mapped_reads(store, building(...))``, then writes the per-pool
    snapshots in a transaction of its own. That transaction's ``BEGIN IMMEDIATE`` was before
    its ``try``, and its ``ROLLBACK`` unmasked and not redone, the shape the review of part b
    fixed in ``building`` and ``_in_place_load``. A throw at the ``BEGIN``'s return left the
    write transaction open, and the ``finally``'s ``_release_bulk_pages`` then raised
    ``sqlite3.OperationalError`` ("database table is locked") in place of the throw: the
    cancel was lost and every later ``BEGIN IMMEDIATE`` on the writer failed. Failed on
    f2d257f1 at point 3 (``C_RETURN Connection.execute``, the ``BEGIN``). The throw lands at
    every point of the function's own frame (the build's points are swept by the other
    tests), masks kept, and the state is checked with the exception kept alive.
    """
    from .test_stake_snapshot_adversarial import _world

    w, _ = _world(tmp_path, 21, 2)
    store, s = w.store, w.sys[-1]
    kept: list[BaseException] = []
    try:

        def run(k: int) -> None:
            try:
                _snapshots_mod.rotate_snapshots(
                    store, s.nes_es.es_snapshots, s.nes_es.es_l_state, 101
                )
            except AsyncCancelled as e:
                kept.append(e)
                raise
            except BaseException as e:
                raise AssertionError(f"the throw was replaced by {e!r}") from e

        def check(fired: bool, where: str) -> None:
            assert not store._lock.locked(), "_lock left held"
            assert not store._db.in_transaction, "the transaction was left open"
            assert store._db.execute("PRAGMA mmap_size").fetchone()[0] == 0, "left mapped"
            assert store._defer_release == 0
            kept.clear()
            gc.collect()  # the tracebacks hold cursors (``_error_sweep``)
            _writer_can_begin(store)

        gate = _in_frame_of(_snapshots_mod.snap_shot_from_instant_stake)
        assert _sweep(run, check, gate=gate) >= 6
    finally:
        kept.clear()
        gc.collect()
        store.close()


class _StepsIn(_ErrorThenThrow):
    """``_ErrorThenThrow`` whose failing steps are only those made from ``codes``' frames."""

    def __init__(self, codes: frozenset[Any]) -> None:
        super().__init__()
        self.codes = codes

    def _call(self, code: Any, offset: int, f: Any, arg0: Any) -> None:
        if code in self.codes:
            super()._call(code, offset, f, arg0)


@_needs_devnet
@pytest.mark.timeout(600)
@pytest.mark.fresh_heap
def test_an_error_then_a_throw_in_the_new_marks_pools_transaction_never_leaves_it_open(
    tmp_path: Path,
) -> None:
    """Review of the final follow-ups: step 3's rollback is redone, as ``building``'s is.

    Each SQLite step of ``snap_shot_from_instant_stake``'s own frame and of ``_write_pools``
    fails in turn (the checkpoint, the ``BEGIN``, the pools' insert, the ``COMMIT``), then a
    throw lands at every point after it. The throw (else the error) must surface, with no
    transaction left open and the next flush working.
    """
    from .test_stake_snapshot_adversarial import _world

    w, _ = _world(tmp_path, 21, 2)
    store, s = w.store, w.sys[-1]
    codes = frozenset(
        {
            _snapshots_mod.snap_shot_from_instant_stake.__code__,
            _snapshots_mod._write_pools.__code__,
        }
    )
    inj = _StepsIn(codes)
    me = threading.get_ident()
    pairs = 0
    try:
        with inj.installed():
            for j in range(1, 100):
                for k in range(1, 100_000):
                    inj.arm_error(j, k)
                    raised: BaseException | None = None
                    try:
                        inj.go()
                        _snapshots_mod.rotate_snapshots(
                            store, s.nes_es.es_snapshots, s.nes_es.es_l_state, 101
                        )
                    except BaseException as e:
                        raised = e
                    finally:
                        inj.disarm()
                    if inj.steps < j:
                        assert raised is None, raised
                        break
                    at = f"step {j} ({inj.error_where}), point {k} ({inj.where or '-'})"
                    assert _deferred.pop(me, None) is None, f"{at}: left deferred"
                    assert not _rr_mod._mask_depth.get(me), f"{at}: left masked"
                    if inj.fired:
                        ok = isinstance(raised, AsyncCancelled)
                    else:
                        ok = raised is not None and _caused_by(raised, inj.error)
                    verdict = f"{at}: raised {raised!r}"
                    inj.error = None
                    del raised
                    gc.collect()
                    assert ok, verdict
                    assert not store._db.in_transaction, f"{at}: the transaction was left open"
                    assert not store._lock.locked(), f"{at}: _lock left held"
                    _writer_can_begin(store)
                    if not inj.fired:
                        break
                    pairs += 1
                if inj.steps < j:
                    break
    finally:
        store.close()
    assert j >= 4 and pairs >= 20, (j, pairs)


@_needs_devnet
def test_the_new_marks_pools_transaction_never_rolls_back_a_transaction_it_did_not_begin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 3 never rolls back a transaction it did not begin.

    Its handler rolls back whatever transaction is open, so one already open before its
    ``BEGIN IMMEDIATE`` is refused, never rolled back. Unreachable today (step 3 runs under
    ``_lock``, outside loads, after ``building`` committed); the test opens one between
    steps 2 and 3.
    """
    from .test_stake_snapshot_adversarial import _world

    w, _ = _world(tmp_path, 21, 2)
    store, s = w.store, w.sys[-1]
    real = _snapshots_mod._reset_stake_pools_snap_shot

    def opening(*args, **kwargs):  # type: ignore[no-untyped-def]
        out = real(*args, **kwargs)
        store._db.execute("BEGIN")
        return out

    monkeypatch.setattr(_snapshots_mod, "_reset_stake_pools_snap_shot", opening)
    try:
        with pytest.raises(RuntimeError, match="already open"):
            _snapshots_mod.rotate_snapshots(store, s.nes_es.es_snapshots, s.nes_es.es_l_state, 101)
        assert store._db.in_transaction, "a transaction step 3 did not begin was rolled back"
        store._db.execute("ROLLBACK")
    finally:
        store.close()
