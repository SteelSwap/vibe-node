"""M7.4.4c follow-up 5 (VNODE-596): the maintenance driver under registry cancellation.

S6 (M7.6.3) runs ``StateStore.run_maintenance`` as a linked thread of the LedgerDB's
``ResourceRegistry`` (``fork_linked_thread``, ``vibe.core.resource_registry``). Closing the
registry cancels its threads first and releases its resources (the store's ``close``)
after (``_release_all_by``). A cancel is ``AsyncCancelled``, thrown into the thread with
``PyThreadState_SetAsyncExc`` (``_throw_to``). CPython delivers it at the thread's next
eval-breaker check: the start of a Python function, the return of a call to a C function,
or a backward jump. Haskell masks asynchronous exceptions around ``bracket``'s acquire and
release; CPython cannot (the registry's module docstring), so every one of those points
must leave the store consistent. Measured (``benchmarks/state_store/async_with_probe.py``,
CPython 3.14): a cancel landing in a tight ``with lock: pass`` loop leaves the lock held,
by a thread that has ended, in 1.6-1.7% of 1,000 random landings (``Lock`` and ``RLock``).

These tests check that:

* an ``AsyncCancelled`` landing inside the driver's attach or detach leaves no driver
  registered and the automatic checkpoint matching the state;
* a registry cancel ends an idle loop well within ``THREAD_CANCEL_GRACE_S``, and
  ``stop_maintenance`` ends it at once;
* an ``AsyncCancelled`` injected at every eval-breaker point of the loop thread in turn
  (``sys.monitoring``: Python function starts, returns from C calls, backward jumps; in
  the store module and ``threading``), and one thrown through the registry's own
  ``cancel_thread`` and ``_throw_to`` at random delays while tip flushes, a scan and a
  boundary backlog are in flight, each leave: no driver, the automatic checkpoint on, no
  store lock held, a wake that never blocks, the next tip flush folding the backlog,
  rows equal to the reference, ``integrity_check`` ok, and a new driver that attaches and
  completes a step;
* a cancel that outlives the grace (a step inside a long checkpoint) still leaves a
  consistent store once it lands, with the store open or closed by the registry;
* S6's recipe (the store allocated in the registry with ``close`` as its release, the
  loop forked as a linked thread) shuts down within a few tens of ms when idle.
"""

from __future__ import annotations

import gc
import random
import sqlite3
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
from vibe.cardano.ledger.state_store import store as store_mod
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE
from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot
from vibe.core.resource_registry import (
    THREAD_CANCEL_GRACE_S,
    AsyncCancelled,
    _throw_to,
    with_registry,
)

from .test_state_store import _cred
from .test_state_store_maintenance import _active, _autocheckpoint, _size, _tip, _wait_for

_AUTO = store_mod._AUTOCHECKPOINT_PAGES
_STORE_FILE = store_mod.__file__
_THREADING_FILE = threading.__file__


def _bounded[T](fn: Callable[[], T], what: str, timeout: float = 5.0) -> T:
    """Run ``fn`` on a daemon thread; fail (instead of hanging) if it does not return."""
    out: list[Any] = []

    def run() -> None:
        try:
            out.append(("ok", fn()))
        except BaseException as e:  # reported below
            out.append(("err", e))

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    assert out, f"{what}: blocked for {timeout} s (a lock left held?)"
    kind, value = out[0]
    if kind == "err":
        raise value
    return value  # type: ignore[no-any-return]


def _assert_free(lock: Any) -> None:
    """No thread holds ``lock``: another thread takes and releases it within 2 s.

    m7.8.16b part b: the store's locks are ``MaskedLock``s, used in a ``with`` statement
    only (no ``acquire``/``release``); from another thread, so that a lock left held by
    this one counts too.
    """

    def take() -> None:
        with lock:
            pass

    _bounded(take, "a store lock was left held", 2.0)


def _seed_map(store: StateStore, rng: random.Random) -> Any:
    m = store.empty_map(INSTANT_STAKE)
    for _ in range(100):
        m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
    store.flush([m], label=b"v0")
    return m


def _backlog(store: StateStore, rng: random.Random, rows: int) -> tuple[Any, Iterator[Any]]:
    """A boundary build with a scan open across it: a backlog pending, the scan returned."""
    small = _materialize_snap_shot(store, _active(rng, 50), {})
    scan = small.ss_active_stake.un_active_stake.ordered_rows()
    next(scan)  # a reader's read transaction pins the WAL

    def builds():
        big = _materialize_snap_shot(store, _active(rng, rows), {})
        return big

    big = store.bulk_section(builds)
    assert store.maintenance_pending
    return (big, small), scan


def _stop_loop(store: StateStore, stop: threading.Event, t: threading.Thread) -> None:
    stop.set()
    _bounded(store._maint_wake.set, "the wake")
    t.join(5)
    assert not t.is_alive(), "the loop did not return"


def _assert_consistent(
    store: StateStore,
    m: Any,
    rng: random.Random,
    *,
    scans: tuple[Iterator[Any], ...] = (),
    new_driver: bool = True,
) -> Any:
    """The invariants after a driver thread ended by any means (see the module docstring)."""
    locks = [store._lock, store._maint_lock, *store._scan_locks.values()]
    for lk in locks:
        _assert_free(lk)
    assert not store._maint_drivers, "a driver was left registered"
    # review of follow-up 5: a step mark left set would keep a dead driver live (_tip_fold)
    assert not store._maint_in_step, "a step was left marked as in its checkpoint section"
    assert _autocheckpoint(store) == _AUTO, "the automatic checkpoint was left off"
    _bounded(store._maint_wake.set, "the wake")
    for scan in scans:
        sum(1 for _ in scan)  # the reader ends
    m = _bounded(lambda: _tip(store, m, rng, b"after-cancel"), "the next tip flush")
    assert not store.maintenance_pending, "the next tip flush did not fold the backlog"
    assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    if not new_driver:
        return m
    assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # a new driver attaches and completes a step
    _groups, scan = _backlog(store, rng, 1_000)
    stop = threading.Event()
    errors: list[BaseException] = []

    def body() -> None:
        try:
            store.run_maintenance(stop, poll=0.05)
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    t = threading.Thread(target=body, daemon=True)
    t.start()
    try:
        _wait_for(lambda: bool(store._maint_drivers), "the new driver never attached", 5)
        _wait_for(lambda: _autocheckpoint(store) == 0, "the new driver's checkpoint off", 5)
        sum(1 for _ in scan)  # the reader ends: the loop is woken
        _wait_for(lambda: not store.maintenance_pending, "the new driver never folded it", 5)
    finally:
        _stop_loop(store, stop, t)
    assert not errors and not store._maint_drivers
    assert _autocheckpoint(store) == _AUTO
    return m


# -- 1. attach and detach ---------------------------------------------------------------------


@pytest.mark.parametrize("where", ["attach", "detach"])
def test_an_asynchronous_exception_in_attach_or_detach_leaves_no_driver(
    ram_store_dir: Path, where: str
) -> None:
    """``AsyncCancelled`` landing inside the driver's registration (or its undo).

    The automatic checkpoint is set in the same locked section as the driver count. Before
    follow-up 5 the attach ran before the loop's ``try``: a cancel landing after the count
    went up (here: as that section's PRAGMA starts) left the store believing a driver ran,
    so no tip flush folded the backlog, for good (question 31's unbounded WAL again). A
    cancel landing as the detach's PRAGMA starts left the count right but the automatic
    checkpoint off, with the same effect.
    """
    rng = random.Random(131)
    store = StateStore.open(ram_store_dir)
    try:
        m = _seed_map(store, rng)
        _groups, scan = _backlog(store, rng, 2_000)
        loop: list[int] = []
        calls = {"n": 0}
        real = store._sync_autocheckpoint

        def sync() -> None:
            if loop and threading.get_ident() == loop[0]:
                calls["n"] += 1
                # the first call is the attach's, the last the detach's
                if (where == "attach" and calls["n"] == 1) or (
                    where == "detach" and calls["n"] == 2
                ):
                    raise AsyncCancelled()  # lands as the PRAGMA's call starts
            real()

        store._sync_autocheckpoint = sync  # type: ignore[method-assign]
        stop = threading.Event()
        errors: list[BaseException] = []

        def body() -> None:
            loop.append(threading.get_ident())
            try:
                store.run_maintenance(stop, poll=0.02)
            except BaseException as e:
                errors.append(e)

        t = threading.Thread(target=body, daemon=True)
        t.start()
        if where == "detach":
            _wait_for(lambda: bool(store._maint_drivers), "the driver never attached")
            stop.set()
            store._maint_wake.set()
        t.join(5)
        assert not t.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], AsyncCancelled), errors
        del store._sync_autocheckpoint
        _assert_consistent(store, m, rng, scans=(scan,))
    finally:
        store.close()


# -- 2. stopping: the registry's cancel and stop_maintenance ----------------------------------


def test_a_registry_cancel_ends_an_idle_loop_well_within_the_grace(ram_store_dir: Path) -> None:
    """``cancel_thread`` waits at most ``THREAD_CANCEL_GRACE_S`` (1 s), and so does the close.

    Before follow-up 5 the idle loop waited ``_MAINTENANCE_POLL_S`` = 1.0 s inside one C
    call, which an asynchronous exception cannot interrupt: a cancel that arrived just
    after a wake timed out and the registry abandoned the thread. The loop now waits in
    slices of ``_MAINTENANCE_CANCEL_SLICE_S``.
    """
    rng = random.Random(137)
    store = StateStore.open(ram_store_dir)
    try:
        m = _seed_map(store, rng)
        with with_registry() as rr:
            th = rr.fork_linked_thread("ledgerdb-maintenance", store.run_maintenance)
            _wait_for(lambda: bool(store._maint_drivers), "the driver never attached")
            store._maint_wake.set()  # the loop starts a fresh 1 s wait
            time.sleep(0.02)
            t0 = time.monotonic()
            th.cancel_thread()
            took = time.monotonic() - t0
        assert th._done.is_set(), "the cancel was abandoned after the grace"  # type: ignore[attr-defined]
        assert took < 0.25 * THREAD_CANCEL_GRACE_S, took
        with pytest.raises(AsyncCancelled):
            th.wait_thread()
        _assert_consistent(store, m, rng, new_driver=False)
    finally:
        store.close()


def test_stop_maintenance_ends_the_loop_at_once(ram_store_dir: Path) -> None:
    """``stop_maintenance`` is the public stop: it wakes the loop, which returns at once.

    It does not wait for the loop (call ``wait_thread`` for that); a step in progress
    finishes first. Review of follow-up 5: the stop is sticky, so a loop started after it
    returns at once (a loop forked just before the call may start after it;
    ``test_state_store_driver_review.py``).
    """
    rng = random.Random(139)
    store = StateStore.open(ram_store_dir)
    try:
        m = _seed_map(store, rng)
        t = threading.Thread(target=store.run_maintenance, kwargs={"poll": 30.0}, daemon=True)
        t.start()
        _wait_for(lambda: bool(store._maint_drivers), "the driver never attached")
        time.sleep(0.02)
        t0 = time.monotonic()
        store.stop_maintenance()
        call = time.monotonic() - t0
        t.join(5)
        took = time.monotonic() - t0
        assert not t.is_alive()
        # measured idle (load 25-37): the call 0.008-0.025 ms, the loop gone 0.05-0.21 ms; the bounds
        # leave room for a loaded machine (the poll is 30 s)
        assert call < 0.05, call
        assert took < 0.25, took
        _assert_consistent(store, m, rng, new_driver=False)
        late = threading.Thread(target=store.run_maintenance, kwargs={"poll": 30.0}, daemon=True)
        late.start()
        late.join(1)
        assert not late.is_alive(), "a loop started after the stop ran on"
        assert not store._maint_drivers
    finally:
        store.close()


# -- 3. every eval-breaker point of the loop thread, in turn ---------------------------------

_TOOL = (
    4  # a sys.monitoring tool id (0, 1, 2 and 5 are the debugger, coverage, profiler, optimizer)
)


class _Injector:
    """Raise ``AsyncCancelled`` at the ``k``-th eval-breaker point of one thread.

    The points CPython delivers an asynchronous exception at: a Python function's start
    (``RESUME``), the return of a call to a C function (``CALL``'s check), a backward jump.
    ``sys.monitoring`` reports them as ``PY_START``, ``C_RETURN`` and ``JUMP`` (a raise in
    the callback is raised at that instruction, as a delivered exception is); only those in
    the store module and ``threading`` are counted.
    """

    def __init__(self) -> None:
        self.k = 0
        self.n = 0
        self.ident = 0
        self.fired = False
        self.where = ""

    def arm(self, k: int, ident: int) -> None:
        self.k, self.n, self.ident, self.fired = k, 0, ident, False

    def _hit(self, code: Any, kind: str, offset: int) -> None:
        if self.fired or threading.get_ident() != self.ident:
            return
        if code.co_filename not in (_STORE_FILE, _THREADING_FILE):
            return
        self.n += 1
        if self.n == self.k:
            self.fired = True
            line = next((p[0] for o, p in enumerate(code.co_positions()) if 2 * o == offset), 0)
            self.where = f"{kind} in {code.co_qualname} (line {line}, offset {offset})"
            raise AsyncCancelled()

    @contextmanager
    def installed(self) -> Iterator[None]:
        mon = sys.monitoring
        if mon.get_tool(_TOOL) is not None:
            pytest.skip("sys.monitoring tool id in use")
        ev = mon.events
        mon.use_tool_id(_TOOL, "async-cancel-injector")
        try:
            mon.register_callback(
                _TOOL, ev.PY_START, lambda code, off: self._hit(code, "PY_START", off)
            )
            mon.register_callback(
                _TOOL,
                ev.C_RETURN,
                lambda code, off, f, a: self._hit(
                    code, f"C_RETURN {getattr(f, '__qualname__', f)}", off
                ),
            )
            mon.register_callback(
                _TOOL, ev.JUMP, lambda code, off, dest: self._hit(code, "JUMP", off)
            )
            mon.register_callback(_TOOL, ev.CALL, lambda code, off, f, a: None)
            mon.register_callback(_TOOL, ev.C_RAISE, lambda code, off, f, a: None)
            mon.set_events(_TOOL, ev.PY_START | ev.C_RETURN | ev.C_RAISE | ev.CALL | ev.JUMP)
            yield
        finally:
            mon.set_events(_TOOL, 0)
            for e in (ev.PY_START, ev.C_RETURN, ev.JUMP, ev.CALL, ev.C_RAISE):
                mon.register_callback(_TOOL, e, None)
            mon.free_tool_id(_TOOL)


def _injected_run(
    store: StateStore, rng: random.Random, inj: _Injector, k: int, pinned: bool
) -> tuple[bool, BaseException | None, Iterator[Any] | None]:
    """One driver run with a backlog pending, ``AsyncCancelled`` at its ``k``-th point.

    ``pinned``: the reader still pins the WAL for the first steps (the re-arm path), then
    ends; otherwise it ended before the loop starts (the fold path). The loop is stopped
    once the backlog is folded. Returns (fired, the loop's exception, the reader if open).
    """
    _groups, scan = _backlog(store, rng, 1_000)
    if not pinned:
        sum(1 for _ in scan)
    stop = threading.Event()
    errors: list[BaseException] = []
    started = threading.Event()

    def body() -> None:
        started.set()
        inj.arm(k, threading.get_ident())  # counted from here: the test's frames are not
        try:
            store.run_maintenance(stop, poll=0.02)
        except BaseException as e:
            errors.append(e)
        inj.ident = 0  # the loop has ended: the thread's own exit is not the store's

    t = threading.Thread(target=body, daemon=True)
    t.start()
    started.wait(5)
    reader: Iterator[Any] | None = scan if pinned else None
    deadline = time.monotonic() + 5
    if pinned:
        while t.is_alive() and time.monotonic() < deadline and inj.n < 150:
            time.sleep(0.001)  # a few pinned steps (or the cancel) first
        if t.is_alive():
            sum(1 for _ in scan)  # the reader ends: the loop folds
            reader = None
    while t.is_alive() and store.maintenance_pending and time.monotonic() < deadline:
        time.sleep(0.001)
    stop.set()
    store._maint_wake.set()
    t.join(5)
    assert not t.is_alive(), "the loop did not return"
    return inj.fired, (errors[0] if errors else None), reader


# CI's per-test ``--timeout=60`` cut the re-arm sweep short on the runner (from 1c80175c
# on), and the timeout's exception, raised inside the sweep, failed later tests on the same
# worker; the sweep's own budget below is its runaway guard (follow-up 7)
@pytest.mark.timeout(600)
@pytest.mark.parametrize("pinned", [False, True])
def test_an_asynchronous_exception_at_every_point_of_the_loop_leaves_the_store_consistent(
    ram_store_dir: Path, pinned: bool
) -> None:
    """``AsyncCancelled`` at each eval-breaker point of ``run_maintenance`` in turn.

    The points of one run: the attach, the wait, the step (its locked sections, the
    connection, both checkpoints, the re-arm when pinned, the completion and the page
    drop), the stop and the detach. Each run ends with the thread cancelled there; the
    store must then pass every invariant (``_assert_consistent``). A full check, with a
    new driver and ``integrity_check``, runs every eighth point and at the end.
    """
    rng = random.Random(149 + pinned)
    inj = _Injector()
    store = StateStore.open(ram_store_dir)
    try:
        m = _seed_map(store, rng)
        k, fired_at = 0, 0
        # a runaway guard, not a timing bound: the re-arm sweep (about 250 points) took 28-99 s
        # alone at host load 38-67 and ran out of a 120 s budget at load 90 (follow-up 7)
        budget = time.monotonic() + 600
        with inj.installed():
            while time.monotonic() < budget:
                k += 1
                fired, err, reader = _injected_run(store, rng, inj, k, pinned)
                if not fired:
                    assert err is None, err
                    m = _assert_consistent(store, m, rng, new_driver=False)
                    break  # past the run's last point
                assert isinstance(err, AsyncCancelled), (k, inj.where, err)
                fired_at += 1
                scans = (reader,) if reader is not None else ()
                try:
                    m = _assert_consistent(store, m, rng, scans=scans, new_driver=k % 8 == 0)
                except AssertionError as e:
                    raise AssertionError(f"point {k}: {inj.where}: {e}") from e
            else:  # pragma: no cover - the budget is generous
                pytest.fail(f"the sweep did not finish in its budget (k = {k})")
        assert fired_at >= 40, fired_at  # the run really had that many points
        m = _assert_consistent(store, m, rng)
    finally:
        store.close()


# -- 4. the registry's own cancellation at random delays -------------------------------------


def test_registry_cancellation_at_random_delays_leaves_the_store_consistent(
    ram_store_dir: Path,
) -> None:
    """``cancel_thread`` and ``_throw_to`` into a running loop, many seeds, time-bounded.

    Tip flushes run on their own thread (every 0-3 ms), a scan pins the WAL for a random
    time, and a boundary backlog is pending; the cancel arrives after a random delay
    (mostly under 30 ms, sometimes up to 300 ms). The loop polls at 0-20 ms, so the delays
    land in its waits, its steps and its re-arms alike.
    """
    rng = random.Random(151)
    store = StateStore.open(ram_store_dir)
    try:
        m = _seed_map(store, rng)
        budget = time.monotonic() + 20
        seeds = 0
        while time.monotonic() < budget or seeds < 20:
            seeds += 1
            srng = random.Random(rng.getrandbits(32))
            _groups, scan = _backlog(store, srng, srng.choice((500, 2_000, 8_000)))
            state = {"m": m, "stop": False}
            flushes_done = threading.Event()

            def flusher(state: dict[str, Any] = state, frng: random.Random = srng) -> None:
                i = 0
                try:
                    while not state["stop"]:
                        state["m"] = _tip(store, state["m"], frng, f"t{i}".encode())
                        i += 1
                        time.sleep(frng.random() * 0.003)
                finally:
                    flushes_done.set()

            ft = threading.Thread(target=flusher, daemon=True)
            ft.start()
            reader_until = time.monotonic() + srng.random() * 0.05
            poll = srng.random() * 0.02
            with with_registry() as rr:
                th = rr.fork_linked_thread(
                    "ledgerdb-maintenance", lambda p=poll: store.run_maintenance(poll=p)
                )
                delay = srng.random() * (0.3 if srng.random() < 0.1 else 0.03)
                t_end = time.monotonic() + delay
                while time.monotonic() < t_end:
                    if scan is not None and time.monotonic() >= reader_until:
                        sum(1 for _ in scan)
                        scan = None
                    time.sleep(0.001)
                if srng.random() < 0.5:
                    th.cancel_thread()
                else:
                    ident = th._thread.ident  # type: ignore[attr-defined]
                    if ident is not None:
                        _throw_to(ident, AsyncCancelled())
                    th._done.wait(THREAD_CANCEL_GRACE_S)  # type: ignore[attr-defined]
                assert th._done.wait(5)  # type: ignore[attr-defined]
            state["stop"] = True
            assert flushes_done.wait(10), "the tip flushes blocked"
            m = state["m"]
            try:
                th.wait_thread()
            except AsyncCancelled:
                pass
            scans = (scan,) if scan is not None else ()
            m = _assert_consistent(store, m, rng, scans=scans, new_driver=seeds % 5 == 0)
        m = _assert_consistent(store, m, rng)
    finally:
        store.close()


# -- 5. a cancel that outlives the grace -------------------------------------------------------


@pytest.mark.parametrize("then", ["store-open", "registry-closes-store"])
def test_a_cancel_abandoned_after_the_grace_still_leaves_a_consistent_store(
    ram_store_dir: Path, monkeypatch: pytest.MonkeyPatch, then: str
) -> None:
    """The step is inside a checkpoint longer than ``THREAD_CANCEL_GRACE_S`` when cancelled.

    A cancel cannot interrupt a C call (here the step's checkpoint, slowed to 1.5 s), so
    ``cancel_thread`` gives up after the grace and the registry moves on. The exception
    lands when the call returns; the store must then be consistent. ``registry-closes-store``:
    the store is the registry's resource, so its ``close`` runs while the step is still in
    the checkpoint (it waits for the step), and the reopened store must be intact.
    """
    rng = random.Random(157)
    real = store_mod._wal_checkpoint
    slow = {"on": False}

    def slow_checkpoint(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
        if slow["on"] and db is store._maint_db:
            slow["on"] = False
            time.sleep(1.5)  # a C call: the cancel lands once it returns
        return real(db, mode)

    monkeypatch.setattr(store_mod, "_wal_checkpoint", slow_checkpoint)
    if then == "store-open":
        store = StateStore.open(ram_store_dir)
        m = _seed_map(store, rng)
        try:
            _groups, scan = _backlog(store, rng, 2_000)
            sum(1 for _ in scan)
            with with_registry() as rr:
                slow["on"] = True
                th = rr.fork_linked_thread(
                    "ledgerdb-maintenance", lambda: store.run_maintenance(poll=30.0)
                )
                _wait_for(lambda: not slow["on"], "the step never started")
                t0 = time.monotonic()
                th.cancel_thread()
                assert time.monotonic() - t0 >= 0.9 * THREAD_CANCEL_GRACE_S
                assert not th._done.is_set()  # type: ignore[attr-defined]  # abandoned
            assert th._done.wait(5)  # type: ignore[attr-defined]  # the cancel landed
            with pytest.raises(AsyncCancelled):
                th.wait_thread()
            _assert_consistent(store, m, rng)
        finally:
            store.close()
        return
    with with_registry() as rr:
        _key, store = rr.allocate(lambda _rid: StateStore.open(ram_store_dir), StateStore.close)
        m = _seed_map(store, rng)
        _groups, scan = _backlog(store, rng, 2_000)
        sum(1 for _ in scan)
        expected = dict(m.items())  # read now: the registry closes the store
        slow["on"] = True
        th = rr.fork_linked_thread(
            "ledgerdb-maintenance", lambda: store.run_maintenance(poll=30.0)
        )
        _wait_for(lambda: not slow["on"], "the step never started")
    assert th._done.wait(5)  # type: ignore[attr-defined]
    with StateStore.open(ram_store_dir) as reopened:
        assert dict(reopened.anchor_map(INSTANT_STAKE).items()) == expected
        assert reopened._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        # the open folded what was left (its own small commit follows)
        assert _size(Path(f"{reopened.path}-wal")) < 1 << 20


# -- 6. S6's recipe ----------------------------------------------------------------------------


def test_the_s6_recipe_shuts_down_cleanly(tmp_path: Path) -> None:
    """The store allocated in the registry (``close`` its release), the loop a linked thread.

    Leaving the registry cancels the loop first, then closes the store
    (``_release_all_by``: threads newest first within one grace, then resources newest
    first). An idle loop ends within a slice, so the whole shutdown takes tens of ms; the
    reopened store is intact.
    """
    rng = random.Random(163)
    with with_registry() as rr:
        _key, store = rr.allocate(lambda _rid: StateStore.open(tmp_path), StateStore.close)
        th = rr.fork_linked_thread("ledgerdb-maintenance", store.run_maintenance)
        m = _seed_map(store, rng)
        _groups, scan = _backlog(store, rng, 2_000)
        for i in range(5):
            m = _tip(store, m, rng, f"tip-{i}".encode())
        sum(1 for _ in scan)
        _wait_for(lambda: not store.maintenance_pending, "the loop never folded it")
        expected = dict(m.items())  # read now: the registry closes the store
        t0 = time.monotonic()
    took = time.monotonic() - t0
    assert th._done.is_set()  # type: ignore[attr-defined]
    assert took < 0.25 * THREAD_CANCEL_GRACE_S, took
    with pytest.raises(AsyncCancelled):
        th.wait_thread()
    with StateStore.open(tmp_path) as reopened:
        assert dict(reopened.anchor_map(INSTANT_STAKE).items()) == expected
        assert reopened._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# -- 7. a cancel that lands in a finaliser (question 41) ---------------------------------------


@pytest.mark.parametrize("finaliser_s", [0.3, 1.5], ids=["inside-the-grace", "past-the-grace"])
def test_a_cancel_swallowed_by_a_lease_finaliser_ends_the_loop_at_close(
    ram_store_dir: Path, monkeypatch: pytest.MonkeyPatch, finaliser_s: float
) -> None:
    """Question 41, pinned exactly (superseded by m7.8.16b: the cancel is no longer lost).

    The cyclic garbage collector runs finalisers on whatever thread it collects on, the
    maintenance loop's included. CPython swallows an exception raised in a finaliser
    ("Exception ignored in", ``sys.unraisablehook``). Elder accepted on 2026-12-23 that a
    registry cancel landing there was lost. Since m7.8.16b the registry throws a swallowed
    throw to its target again, after the finaliser, as GHC never loses a ``throwTo``: the
    loop ends with ``AsyncCancelled`` inside ``THREAD_CANCEL_GRACE_S``, nothing is
    reported as ignored, it holds no store lock and leaves no driver, and then the
    registry releases the store. The finaliser itself is still cut off. Here it is a
    scan's ``ReaderLease`` (a scan never started, in a reference cycle, collected on the
    loop thread), slowed by a C call so that the cancel lands at its return, inside it,
    before it releases the connection. Two lengths: inside the grace, the loop ends
    before the registry would give up on it; past the grace (``past-the-grace``), the
    registry abandons it first, as any thread blocked in C, and the cancel still
    arrives: it is the thread's outcome even if the loop returns at its closed-store
    check before it lands again (it did arrive; only CPython swallowed it). That
    lease's connection is then never released:
    it stays leased, in its read transaction, and ``close`` (which closes only idle
    connections) leaves it so. It pins the WAL past ``close``: a ``TRUNCATE`` checkpoint by
    another connection is refused as busy, and a reopen of the file in the same process
    starts with a backlog pending. Only collecting the closed store object (or a fresh
    load's swap before the close, ``_close_readers``) closes it.
    """
    rng = random.Random(263)
    swallowed: list[Any] = []
    monkeypatch.setattr(sys, "unraisablehook", lambda u: swallowed.append(u.exc_type))
    go, entered = threading.Event(), threading.Event()
    gc_was_enabled = gc.isenabled()
    gc.disable()  # the cycle is collected only where the test says: on the loop thread
    leased: list[sqlite3.Connection] = []
    try:
        with with_registry() as rr:
            _key, store = rr.allocate(
                lambda _rid: StateStore.open(ram_store_dir), StateStore.close
            )
            m = _seed_map(store, rng)
            real_runs, real_release = store._maintenance_runs, store._release_nowait

            def runs(stop: threading.Event | None) -> bool:
                if go.is_set():  # on the loop thread, between two wait slices
                    go.clear()
                    gc.collect()
                return real_runs(stop)

            def release_slowly(db: sqlite3.Connection) -> None:
                entered.set()
                time.sleep(finaliser_s)  # a C call: the cancel lands at its return, in it
                real_release(db)

            store._maintenance_runs = runs  # type: ignore[method-assign]
            store._release_nowait = release_slowly  # type: ignore[method-assign]
            th = rr.fork_linked_thread(
                "ledgerdb-maintenance", lambda: store.run_maintenance(poll=0.05)
            )
            _wait_for(lambda: bool(store._maint_drivers), "the driver never attached")
            cycle: list[Any] = [store.anchor_map(INSTANT_STAKE).ordered_items()]
            cycle.append(cycle)  # the scan's lease: only the cyclic collector frees it
            del cycle
            leased = [db for db in store._open_readers if db not in store._readers]
            assert len(leased) == 1 and leased[0].in_transaction
            m = _tip(store, m, rng, b"after-the-scan")  # a frame the reader's snapshot pins
            expected = dict(m.items())  # read now: the registry closes the store
            go.set()
            assert entered.wait(5), "the finaliser never ran on the loop thread"
            t0 = time.monotonic()
        # leaving the registry: the cancel (swallowed in the finaliser, thrown again after
        # it), then ``store.close``
        ended_after = time.monotonic() - t0
        assert th._done.wait(5), "the loop did not end"  # type: ignore[attr-defined]
        with pytest.raises(AsyncCancelled):
            th.wait_thread()  # the cancel was delivered after the finaliser
        if finaliser_s < THREAD_CANCEL_GRACE_S:
            # Delivered, not abandoned at >= 1.0 x grace; the slack over the 0.3 s C call
            # keeps it from flaking on a loaded machine.
            assert ended_after < 0.9 * THREAD_CANCEL_GRACE_S
        else:
            assert ended_after >= 0.9 * THREAD_CANCEL_GRACE_S  # abandoned after the grace
        assert swallowed == []  # nothing reported as ignored
        assert store._closed and not store._maint_drivers and not store._maint_in_step
        for lk in (store._lock, store._maint_lock):
            _assert_free(lk)
        db = leased[0]
        assert db in store._open_readers and db not in store._released
        assert db.in_transaction, "the lease's connection was released after all"
        other = sqlite3.connect(store.path)
        try:
            assert other.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 1
            with StateStore.open(ram_store_dir) as reopened:  # the same process: still pinned
                assert reopened.maintenance_pending
                assert dict(reopened.anchor_map(INSTANT_STAKE).items()) == expected
        finally:
            other.close()
    finally:
        for db in leased:
            db.close()
        if gc_was_enabled:
            gc.enable()
