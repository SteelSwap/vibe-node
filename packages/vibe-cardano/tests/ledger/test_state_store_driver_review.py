"""M7.4.4c, adversarial review of follow-up 5 (VNODE-596): S6's driver API, used hostilely.

Follow-up 5 made ``StateStore.run_maintenance`` the stable body of S6's linked maintenance
thread (``ResourceRegistry.fork_linked_thread``, ``vibe.core.resource_registry``), with
``stop_maintenance`` as its public stop. The review drives that API as a careless or hostile
LedgerDB would and checks what follow-up 5's own tests do not:

* a ``stop_maintenance`` that races the fork (the loop thread has not reached
  ``run_maintenance`` yet) still stops it: the stop is sticky for the store's life, so
  ``stop_maintenance(); thread.wait_thread()`` never hangs;
* with two loops, one stop (or a close) ends both at once, not one per wait slice;
* two linked drivers, one cancelled through the registry: the other keeps the backlog;
* an abandoned cancel (``cancel_thread`` timing out) with a replacement driver forked at
  once: the old one's late exception never unregisters the new one;
* the wrong order (the loop forked before the store is allocated in the registry, or the
  store in an inner registry and the loop in an outer one) still shuts down cleanly;
* the registry closing the store while a scan of the owner's is open;
* ``stop_maintenance`` racing ``close`` and a fresh load;
* the liveness bound (question 36): a slow but progressing driver (checkpoint passes longer
  than ``MAINTENANCE_LIVENESS_S``) with large tip flushes never has its backlog handed to
  the tip path; a driver that makes no progress outside a checkpoint still does;
* SIGKILL at the attach, the re-arm, the fold, the page drop and the detach of a real loop
  thread: the reopened store is at its last commit, ``integrity_check`` ok, nothing pending.

The registry is the real one (``with_registry``, ``fork_linked_thread``) wherever a thread
is involved, except where a plain thread is the point (a loop started late).
"""

from __future__ import annotations

import logging
import os
import random
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store import store as store_mod
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE, cred_key
from vibe.core.resource_registry import (
    THREAD_CANCEL_GRACE_S,
    AsyncCancelled,
    with_registry,
)

from .test_state_store import _cred
from .test_state_store_cancellation import _assert_consistent, _backlog, _bounded, _seed_map
from .test_state_store_maintenance import (
    _autocheckpoint,
    _boundary_with_a_reader,
    _digest,
    _reward_sized_flush,
    _size,
    _tip,
    _wait_for,
)

_AUTO = store_mod._AUTOCHECKPOINT_PAGES


def _done(th: Any, timeout: float) -> bool:
    return bool(th._done.wait(timeout))


def _drain_or_error(it: Any) -> int:
    try:
        return sum(1 for _ in it)
    except sqlite3.Error:
        return -1


# -- 1. the stop: sticky, and seen by every loop --------------------------------------------


def test_a_stop_that_races_the_fork_still_stops_the_loop(tmp_path: Path) -> None:
    """``stop_maintenance()`` before the forked loop has reached ``run_maintenance``.

    A LedgerDB that forks the loop and shuts down at once (a failed start) calls
    ``stop_maintenance()`` and then ``wait_thread()``. The loop thread may not have run a
    single instruction of ``run_maintenance`` yet (measured before the fix: 2 of 200 forks
    with ``sys.setswitchinterval(1e-6)``). Follow-up 5's stop was a generation the loop read
    as it started, so a loop that started after the call missed it and ran on, and
    ``wait_thread`` hung until something closed the store. Here the late start is made
    certain: the loop starts only after the stop. It must return at once.
    """
    store = StateStore.open(tmp_path)
    try:
        go = threading.Event()

        def body() -> None:
            go.wait(5)  # the OS has not scheduled the loop thread yet
            store.run_maintenance(poll=30.0)

        with with_registry() as rr:
            th = rr.fork_linked_thread("ledgerdb-maintenance", body)
            store.stop_maintenance()  # the LedgerDB's shutdown, right after the fork
            go.set()
            stopped = _done(th, 2.0)  # what wait_thread would do, bounded
        assert stopped, "the loop missed a stop issued before it started"
        th.wait_thread()  # returned, not cancelled
        assert not store._maint_drivers
    finally:
        store.close()


def test_one_stop_or_close_ends_every_loop_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two loops on one store (a LedgerDB that forked the driver twice).

    ``_Wake`` hands one wake to one waiter, so a stop woke one loop and the other saw it
    only at the end of its wait slice. With the slice patched to 5 s the second loop must
    still end at once: a loop that returns passes the wake on.
    """
    monkeypatch.setattr(store_mod, "_MAINTENANCE_CANCEL_SLICE_S", 5.0, raising=False)
    for how in ("stop", "close"):
        store = StateStore.open(tmp_path / how)
        try:
            with with_registry() as rr:
                ths = [
                    rr.fork_linked_thread(f"m{i}", lambda: store.run_maintenance(poll=30.0))
                    for i in range(2)
                ]
                _wait_for(lambda: len(store._maint_drivers) == 2, "the drivers never attached")
                time.sleep(0.02)  # both waiting
                t0 = time.monotonic()
                store.stop_maintenance() if how == "stop" else store.close()
                ended = [_done(th, 2.0) for th in ths]
                took = time.monotonic() - t0
            assert all(ended), (how, ended)
            assert took < 1.0, (how, took)  # not one slice per loop
            for th in ths:
                th.wait_thread()
            assert not store._maint_drivers
        finally:
            store.close()


def test_the_stop_stays_sticky_and_a_restart_takes_per_loop_stop_events(tmp_path: Path) -> None:
    """Question 42 (Elder, 2026-12-23: keep the sticky stop, as built).

    S6 never restarts a loop on the same store; a loop that must be stopped and replaced
    takes its own ``stop`` event. Pinned here: two loops in turn on one store, each stopped
    by its own event, each attaching and folding a backlog (so a per-loop stop is a
    restart, not an end); then ``stop_maintenance()`` is final for the store, so a later
    loop returns at once with no ``stop`` and with a fresh, unset one alike; with no driver
    left, the next tip flush folds a backlog as before.
    """
    rng = random.Random(269)
    store = StateStore.open(tmp_path)
    try:
        m = _seed_map(store, rng)
        for i in range(2):
            stop = threading.Event()
            t = threading.Thread(
                target=store.run_maintenance, args=(stop,), kwargs={"poll": 30.0}, daemon=True
            )
            t.start()
            _wait_for(lambda: bool(store._maint_drivers), f"loop {i} never attached")
            _groups, scan = _backlog(store, rng, 1_000)
            sum(1 for _ in scan)  # the reader ends: the loop is woken and folds
            _wait_for(lambda: not store.maintenance_pending, f"loop {i} never folded it")
            stop.set()
            t.join(2)
            assert not t.is_alive(), f"loop {i} missed its own stop"
            assert not store._maint_drivers
        store.stop_maintenance()
        for late_stop in (None, threading.Event()):
            t = threading.Thread(
                target=store.run_maintenance,
                args=(late_stop,),
                kwargs={"poll": 30.0},
                daemon=True,
            )
            t.start()
            t.join(1)
            assert not t.is_alive(), f"a loop started after the stop ran on ({late_stop!r})"
            assert not store._maint_drivers
        _groups, scan = _backlog(store, rng, 1_000)
        sum(1 for _ in scan)
        m = _tip(store, m, rng, b"tip-after-stop")
        assert not store.maintenance_pending, "with no driver the tip path did not fold it"
        assert _autocheckpoint(store) == _AUTO
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        store.close()


# -- 2. two drivers, an abandoned cancel and its replacement --------------------------------


def test_two_linked_drivers_one_cancelled_the_other_keeps_the_backlog(ram_store_dir: Path) -> None:
    rng = random.Random(211)
    store = StateStore.open(ram_store_dir)
    try:
        m = _seed_map(store, rng)
        with with_registry() as rr:
            a = rr.fork_linked_thread("a", lambda: store.run_maintenance(poll=0.02))
            b = rr.fork_linked_thread("b", lambda: store.run_maintenance(poll=0.02))
            _wait_for(lambda: len(store._maint_drivers) == 2, "the drivers never attached")
            _groups, scan = _backlog(store, rng, 2_000)
            a.cancel_thread()
            assert _done(a, 0), "the cancel of an idle loop timed out"
            with pytest.raises(AsyncCancelled):
                a.wait_thread()
            assert len(store._maint_drivers) == 1  # b's registration survives
            assert _autocheckpoint(store) == 0  # the backlog is still the driver's
            m = _tip(store, m, rng, b"tip-0")
            assert store.maintenance_pending  # the tip path left it to b
            sum(1 for _ in scan)
            _wait_for(lambda: not store.maintenance_pending, "b never folded it")
            store.stop_maintenance()
            assert _done(b, 2.0)
        b.wait_thread()
        _assert_consistent(store, m, rng, new_driver=False)
    finally:
        store.close()


def test_an_abandoned_cancel_never_unregisters_its_replacement(
    ram_store_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``cancel_thread`` times out (the step is in a 1.5 s checkpoint) and the LedgerDB forks
    a new driver at once, in a new registry. The old loop's exception lands later; its exit
    must unregister only itself, so the new driver keeps the backlog and folds the next one.
    """
    rng = random.Random(223)
    real = store_mod._wal_checkpoint
    slow = {"on": False}

    def slow_checkpoint(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
        if slow["on"] and db is store._maint_db:
            slow["on"] = False
            time.sleep(1.5)
        return real(db, mode)

    monkeypatch.setattr(store_mod, "_wal_checkpoint", slow_checkpoint)
    store = StateStore.open(ram_store_dir)
    try:
        m = _seed_map(store, rng)
        _groups, scan = _backlog(store, rng, 2_000)
        sum(1 for _ in scan)
        with with_registry() as old:
            slow["on"] = True
            th = old.fork_linked_thread("old", lambda: store.run_maintenance(poll=30.0))
            _wait_for(lambda: not slow["on"], "the step never started")
        assert not _done(th, 0), "the old loop should still be inside its checkpoint"
        with with_registry() as new:
            nth = new.fork_linked_thread("new", lambda: store.run_maintenance(poll=0.02))
            assert _done(th, 5), "the old loop's cancel never landed"
            with pytest.raises(AsyncCancelled):
                th.wait_thread()
            _wait_for(lambda: len(store._maint_drivers) == 1, "the new driver is not alone")
            _groups, scan = _backlog(store, rng, 2_000)
            assert _autocheckpoint(store) == 0  # the new driver's backlog
            sum(1 for _ in scan)
            _wait_for(lambda: not store.maintenance_pending, "the new driver never folded")
        assert _done(nth, 0)
        _assert_consistent(store, m, rng, new_driver=False)
    finally:
        store.close()


# -- 3. the wrong order, nested registries, and a scan open across the close ----------------


@pytest.mark.parametrize("order", ["forked-before-allocated", "store-in-inner-registry"])
def test_the_wrong_order_still_shuts_down_cleanly(tmp_path: Path, order: str) -> None:
    """``forked-before-allocated``: the loop forked, then the store allocated (newest first
    would release the store first, but ``_release_all_by`` cancels every thread before it
    releases any resource, resource_registry.py:733-752, so the order does not matter).
    ``store-in-inner-registry``: the inner registry closes the store while the outer one's
    loop runs; the loop sees the close and returns by itself (no failure is delivered).
    """
    rng = random.Random(227)
    with with_registry() as outer:
        if order == "forked-before-allocated":
            store = StateStore.open(tmp_path)
            th = outer.fork_linked_thread("ledgerdb-maintenance", store.run_maintenance)
            outer.allocate(lambda _rid: store, StateStore.close)
            m = _seed_map(store, rng)
            _groups, scan = _backlog(store, rng, 2_000)
            sum(1 for _ in scan)
            _wait_for(lambda: not store.maintenance_pending, "the loop never folded it")
            expected = dict(m.items())
        else:
            with with_registry() as inner:
                _k, store = inner.allocate(
                    lambda _rid: StateStore.open(tmp_path), StateStore.close
                )
                th = outer.fork_linked_thread("ledgerdb-maintenance", store.run_maintenance)
                m = _seed_map(store, rng)
                _groups, scan = _backlog(store, rng, 2_000)
                sum(1 for _ in scan)
                _wait_for(lambda: not store.maintenance_pending, "the loop never folded it")
                expected = dict(m.items())
            assert _done(th, 1.0), "the loop did not return when its store closed"
            th.wait_thread()  # returned normally: nothing to deliver to the owner
        t0 = time.monotonic()
    assert time.monotonic() - t0 < THREAD_CANCEL_GRACE_S
    assert _done(th, 0)
    with StateStore.open(tmp_path) as reopened:
        assert dict(reopened.anchor_map(INSTANT_STAKE).items()) == expected
        assert reopened._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_the_registry_closes_the_store_while_a_scan_is_open(ram_store_dir: Path) -> None:
    """The owner keeps a scan open (pinning a backlog) across the registry's close.

    The close cancels the loop, then closes the store: neither waits for the scan. The scan
    keeps its own connection; once it is dropped the connection closes. The reopened store
    folds the backlog on its boot path and is intact.
    """
    rng = random.Random(229)
    with with_registry() as rr:
        _k, store = rr.allocate(lambda _rid: StateStore.open(ram_store_dir), StateStore.close)
        th = rr.fork_linked_thread("ledgerdb-maintenance", store.run_maintenance)
        m = _seed_map(store, rng)
        _groups, scan = _backlog(store, rng, 2_000)
        assert store.maintenance_pending
        expected = dict(m.items())
        t0 = time.monotonic()
    assert time.monotonic() - t0 < 0.5 * THREAD_CANCEL_GRACE_S
    assert _done(th, 0)
    with pytest.raises(AsyncCancelled):
        th.wait_thread()
    # the scan's snapshot is still readable, or it fails cleanly; it must not hang or crash
    _bounded(lambda s=scan: _drain_or_error(s), "the scan after the close")
    del scan, _groups
    with StateStore.open(ram_store_dir) as reopened:
        assert not reopened.maintenance_pending
        assert _size(Path(f"{reopened.path}-wal")) < 1 << 20  # folded by the open
        assert dict(reopened.anchor_map(INSTANT_STAKE).items()) == expected
        assert reopened._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_stop_maintenance_racing_close_and_a_fresh_load(ram_store_dir: Path) -> None:
    """``stop_maintenance`` hammered on one thread, a fresh load then ``close`` on another.

    A loop runs meanwhile. Nothing deadlocks, the loop ends, and the store reopens with
    the loaded state.
    """
    rng = random.Random(233)
    store = StateStore.open(ram_store_dir)
    _seed_map(store, rng)
    _groups, scan = _backlog(store, rng, 2_000)
    sum(1 for _ in scan)
    entries = sorted(
        (cred_key(_cred(rng)), CompactCoin(rng.randrange(1, 1 << 40))) for _ in range(500)
    )
    stopping = threading.Event()

    def hammer() -> None:
        while not stopping.is_set():
            store.stop_maintenance()
            time.sleep(0.0005)

    with with_registry() as rr:
        th = rr.fork_linked_thread("ledgerdb-maintenance", store.run_maintenance)
        hm = threading.Thread(target=hammer, daemon=True)
        hm.start()

        def load_and_close() -> None:
            def load():
                store.load_map(INSTANT_STAKE, iter(entries))
                store.set_label(b"loaded")

            store.loading(load, fresh=True)
            store.close()

        _bounded(load_and_close, "the fresh load and close", timeout=10)
        stopping.set()
        hm.join(5)
        assert _done(th, 2.0), "the loop did not end"
    th.wait_thread()
    with StateStore.open(ram_store_dir) as reopened:
        assert reopened.label == b"loaded"
        assert reopened.count_rows(INSTANT_STAKE, b"") == len(entries)
        assert reopened._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# -- 4. the liveness bound (question 36) ------------------------------------------------------


def test_a_slow_but_progressing_driver_keeps_its_backlog_through_large_flushes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each checkpoint pass of the driver takes longer than ``MAINTENANCE_LIVENESS_S``.

    A real first pass copies the whole backlog (906 MiB at 5.2 M accounts; seconds on a
    fast disk, more on a slow one) and holds SQLite's checkpoint lock throughout, so no
    other connection can fold anything meanwhile. Follow-up 5 noted progress only when a
    pass returned, so a flush past the bound in a pass longer than the window judged the
    driver stale and handed the backlog to the tip path for good (the automatic checkpoint
    back on: the next tip ``COMMIT`` that won the checkpoint lock between two passes copied
    what the driver had not yet). A driver inside a checkpoint is working, not stuck: the
    backlog must stay the driver's, and the driver must fold it. Window 0.25 s, passes
    0.5 s, bound 1 MiB, a several-MiB tip flush every 20 ms for 2 s.
    """
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", 1 << 20, raising=False)
    monkeypatch.setattr(store_mod, "MAINTENANCE_LIVENESS_S", 0.25, raising=False)
    real = store_mod._wal_checkpoint

    def slow(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
        if "store" in box and db is box["store"]._maint_db and mode == "PASSIVE":
            time.sleep(0.5)  # a long copy (a C call, as the real one)
        return real(db, mode)

    monkeypatch.setattr(store_mod, "_wal_checkpoint", slow)
    rng = random.Random(239)
    box: dict[str, StateStore] = {}
    store = box["store"] = StateStore.open(tmp_path)
    tripped: list[float] = []
    real_tip_fold = store._tip_fold

    def watched(started: float) -> bool:
        was = store._maint_pending
        out = real_tip_fold(started)
        if store._maint_overflow or (was and not store._maint_pending):  # handed back
            tripped.append(time.monotonic())
        return out

    store._tip_fold = watched  # type: ignore[method-assign]
    try:
        with with_registry() as rr:
            th = rr.fork_linked_thread(
                "ledgerdb-maintenance", lambda: store.run_maintenance(poll=0.05)
            )
            m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
            _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
            sum(1 for _ in scan)  # the reader ends: the driver's passes begin
            end = time.monotonic() + 2.0
            i = 0
            while time.monotonic() < end:
                m = _reward_sized_flush(store, m, rng, 3_000)
                i += 1
                time.sleep(0.02)
            assert not tripped, f"handed to the tip path after {i} flushes"
            _wait_for(lambda: not store.maintenance_pending, "the driver never folded it", 20)
            assert not tripped
            assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
        assert _done(th, 0)
    finally:
        del store._tip_fold
        store.close()


def test_a_driver_making_no_progress_outside_a_checkpoint_is_still_bounded(
    ram_store_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other side: a driver attached that never gets to a checkpoint.

    Its thread is parked on ``_maint_lock`` (held by the test). Past the window and the
    bound the tip path takes the backlog back and folds it, as follow-up 4's stuck driver.
    """
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", 1 << 20, raising=False)
    monkeypatch.setattr(store_mod, "MAINTENANCE_LIVENESS_S", 0.25, raising=False)
    rng = random.Random(241)
    store = StateStore.open(ram_store_dir)
    try:
        with with_registry() as rr:
            th = rr.fork_linked_thread(
                "ledgerdb-maintenance", lambda: store.run_maintenance(poll=0.05)
            )
            m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
            _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
            held = threading.Event()
            release = threading.Event()

            def park() -> None:
                with store._maint_lock:
                    held.set()
                    release.wait(10)

            pt = threading.Thread(target=park, daemon=True)
            pt.start()
            held.wait(5)
            sum(1 for _ in scan)
            time.sleep(0.4)  # longer than the window: no pass since the hand-over
            m = _reward_sized_flush(store, m, rng, 30_000)
            m = _tip(store, m, rng, b"tip-0")
            assert not store.maintenance_pending, "a stuck driver kept the backlog"
            assert _autocheckpoint(store) == _AUTO
            release.set()
            pt.join(5)
            assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
        assert _done(th, 0)
    finally:
        store.close()


# -- 5. SIGKILL at each phase of a real loop thread -------------------------------------------

_CHILD = textwrap.dedent(
    """
    import os, random, signal, sys, threading
    sys.path.insert(0, sys.argv[3])
    from ledger.test_state_store_maintenance import _boundary_with_a_reader, _digest, _tip
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store import store as st
    from vibe.core.resource_registry import with_registry

    path, point = sys.argv[1], sys.argv[2]
    kill = lambda: os.kill(os.getpid(), signal.SIGKILL)
    loop = []
    S = st.StateStore

    def on_loop():
        return loop and threading.get_ident() == loop[0]

    def hook(name, after=True):
        real = getattr(S, name)

        def wrapped(self, *a, **k):
            if on_loop() and not after:
                kill()
            out = real(self, *a, **k)
            if on_loop():
                kill()
            return out

        setattr(S, name, wrapped)

    rng = random.Random(251)
    store = StateStore.open(path)
    m, big, scan = _boundary_with_a_reader(store, rng, 60_000)
    gid = big.ss_active_stake.un_active_stake.group.gid
    m = _tip(store, m, rng, b"v1")
    store.flush([], label=b"v1", groups=[gid])
    print("v1", gid, _digest(store, gid), flush=True)
    if point == "attach":
        hook("_attach_maintenance_driver")
    elif point == "rearm":
        hook("_rearm_wal_bound")
    elif point == "fold":
        hook("_end_maintenance")
    elif point == "drop":
        real_drop = st._drop_cached
        def drop(p):
            real_drop(p)
            if on_loop():
                kill()
        st._drop_cached = drop
    elif point == "detach":
        hook("_detach_maintenance_driver", after=False)

    def body():
        loop.append(threading.get_ident())
        store.run_maintenance(poll=0.02)

    with with_registry() as rr:
        th = rr.fork_linked_thread("ledgerdb-maintenance", body)
        if point == "rearm":
            import time; time.sleep(0.3)  # pinned steps re-arm
        sum(1 for _ in scan)  # the reader ends: the loop folds
        import time
        deadline = time.monotonic() + 30
        while store.maintenance_pending and time.monotonic() < deadline:
            time.sleep(0.01)
        if point in ("fold", "drop"):
            # the step clears the pending flag before its kill point (the fold's return, the
            # page drop outside the lock); leaving the registry now would cancel the loop
            # first (CI, 1c80175c and 86219f51: "not killed"), so give it time to get there
            time.sleep(5)
        if point == "detach":
            store.stop_maintenance()
            th._done.wait(5)
    print("not killed", flush=True)
    """
)


@pytest.mark.parametrize("point", ["attach", "rearm", "fold", "drop", "detach"])
def test_sigkill_at_each_phase_of_the_loop_leaves_the_last_commit(
    tmp_path: Path, point: str
) -> None:
    d = tmp_path / "db"
    tests_dir = str(Path(__file__).resolve().parents[1])
    p = subprocess.run(
        [sys.executable, "-c", _CHILD, str(d), point, tests_dir],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert p.returncode == -9, p.stdout[-2000:] + p.stderr[-2000:]
    _tag, gid, digest = p.stdout.splitlines()[0].split()
    with StateStore.open(d) as store:
        assert store.label == b"v1"
        assert store.anchor_groups() == [int(gid)]
        assert _digest(store, int(gid)) == digest
        assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not store.maintenance_pending
        assert _autocheckpoint(store) == _AUTO
        assert _size(Path(f"{store.path}-wal")) < 1 << 20  # folded by the open
    assert os.path.exists(d)


# -- 6. a hung checkpoint section: live for ever, with one warning (question 43) -------------


def _stalls(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.name == store_mod.__name__ and r.levelno == logging.WARNING and "no progress" in r.msg
    ]


def _hang_the_step(
    monkeypatch: pytest.MonkeyPatch, box: dict[str, Any]
) -> tuple[threading.Event, threading.Event]:
    """While ``box["hang"]``, the driver's PASSIVE pass blocks until ``release`` (an I/O hang).

    The real checkpoint is one C call; a hang there (a stalled disk) never returns to
    Python, so neither ``_note_progress`` nor any check on the loop thread runs.

    Every real PASSIVE pass of the driver is recorded in ``box["passes"]`` as
    ``(busy, log, checkpointed)``. The ``box["hang"]`` check and the real call are not one
    step as far as the test thread is concerned: any thread switch between them (and the
    sqlite3 module drops the GIL around the call) lets a pass that read the flag unset start
    its copy after the test has moved on. A test that needs the backlog still in the WAL
    while the step hangs holds the step (``entered``) before it lets any reader go.
    """
    entered, release = threading.Event(), threading.Event()
    real = store_mod._wal_checkpoint
    passes: list[tuple[int, int, int]] = box.setdefault("passes", [])

    def hung(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
        s = box.get("store")
        if box.get("hang") and s is not None and db is s._maint_db and mode == "PASSIVE":
            entered.set()
            release.wait(30)
        out = real(db, mode)
        if s is not None and db is s._maint_db and mode == "PASSIVE":
            passes.append(out)
        return out

    monkeypatch.setattr(store_mod, "_wal_checkpoint", hung)
    return entered, release


def test_a_hung_checkpoint_section_warns_once_per_stall_after_the_ceiling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Question 43 (Elder, 2026-12-23: accept, with a warning).

    A driver inside a checkpoint that never returns stays live (``_maint_in_step``), and no
    ceiling takes its backlog away. Once that section has made no checkpoint progress for
    ``MAINTENANCE_STALL_WARN_S`` (10 x ``MAINTENANCE_LIVENESS_S``; patched to 0.6 s), the
    store logs one warning: none before the ceiling, exactly one however long the stall
    lasts, and one more for a second, separate stall.
    """
    ceiling = 0.6
    monkeypatch.setattr(store_mod, "MAINTENANCE_STALL_WARN_S", ceiling, raising=False)
    caplog.set_level(logging.WARNING, logger=store_mod.__name__)
    box: dict[str, Any] = {}
    entered, release = _hang_the_step(monkeypatch, box)
    rng = random.Random(271)
    store = box["store"] = StateStore.open(tmp_path)
    try:
        with with_registry() as rr:
            rr.fork_linked_thread("ledgerdb-maintenance", lambda: store.run_maintenance(poll=0.05))
            m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
            _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
            for stall in (1, 2):
                if stall == 2:
                    _groups, scan = _backlog(store, rng, 2_000)
                entered.clear()
                release.clear()
                box["hang"] = True
                sum(1 for _ in scan)  # the reader ends: the step's pass begins, and hangs
                assert entered.wait(5), "the step never reached its checkpoint"
                time.sleep(ceiling / 2)
                assert len(_stalls(caplog)) == stall - 1, "warned before the ceiling"
                _wait_for(lambda: len(_stalls(caplog)) == stall, "never warned", 10)
                time.sleep(4 * ceiling)  # the stall goes on: no second warning for it
                assert len(_stalls(caplog)) == stall, "warned more than once for one stall"
                record = _stalls(caplog)[-1]
                assert record.args is not None and record.args[1] >= ceiling  # type: ignore[index]
                assert store._maint_in_step, "the warning took the driver out of its section"
                assert store.maintenance_pending and _autocheckpoint(store) == 0
                box["hang"] = False
                release.set()
                _wait_for(lambda: not store.maintenance_pending, "the driver never folded it", 20)
                assert len(_stalls(caplog)) == stall
            assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        release.set()
        store.close()


def test_a_long_but_progressing_checkpoint_section_never_warns(
    ram_store_dir: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A section longer than the ceiling whose passes keep progressing: no warning.

    Each step's section runs ``_PASSIVE_PASSES`` passes (patched to 24; ``_TAIL_FRAMES``
    patched so no pass counts as short), each at least 0.1 s long, so a section lasts 2.4 s
    or more against a 2.0 s ceiling; every pass is progress (``_note_progress``), so the time
    without progress never exceeds one pass.

    One pass is the hook's sleep plus the real PASSIVE copy, and the first pass of a section
    copies the whole backlog, so the ceiling must stay well above the slowest such copy. It
    was 0.6 s against 0.2 s passes, and the store rightly warned when the first copy took
    0.93 s under load (8 busy loops, ``-n 6``, the whole file: 4 of 60 runs; 2 of 50 runs of
    the file), so the 0.2 s pass took 1.13 s without progress (VNODE-660, wave 8.16c).
    """
    ceiling = 2.0
    monkeypatch.setattr(store_mod, "MAINTENANCE_STALL_WARN_S", ceiling, raising=False)
    monkeypatch.setattr(store_mod, "_TAIL_FRAMES", -1)
    monkeypatch.setattr(store_mod, "_PASSIVE_PASSES", 24)
    caplog.set_level(logging.WARNING, logger=store_mod.__name__)
    real = store_mod._wal_checkpoint
    box: dict[str, StateStore] = {}
    passes: list[float] = []

    def slow(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
        if "store" in box and db is box["store"]._maint_db and mode == "PASSIVE":
            passes.append(time.monotonic())
            time.sleep(0.1)  # a long copy that returns, and so progresses
        return real(db, mode)

    monkeypatch.setattr(store_mod, "_wal_checkpoint", slow)
    rng = random.Random(277)
    store = box["store"] = StateStore.open(ram_store_dir)
    try:
        with with_registry() as rr:
            rr.fork_linked_thread("ledgerdb-maintenance", lambda: store.run_maintenance(poll=0.05))
            m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
            _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
            sum(1 for _ in scan)
            n = store_mod._PASSIVE_PASSES
            _wait_for(lambda: len(passes) >= 2 * n, "two long sections never ran", 40)
            assert passes[n - 1] + 0.1 - passes[0] > ceiling  # one section outlasted it
            assert _stalls(caplog) == [], "a progressing section was reported as stalled"
            monkeypatch.setattr(store_mod, "_TAIL_FRAMES", store_mod._AUTOCHECKPOINT_PAGES)
            _wait_for(lambda: not store.maintenance_pending, "the driver never folded it", 20)
            assert _stalls(caplog) == []
            assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        store.close()


def _liveness_inputs(store: StateStore) -> tuple[Any, ...]:
    return (
        store._maint_pending,
        frozenset(store._maint_drivers),
        store._maint_overflow,
        store._maint_wal_base,
        store._maint_progress_at,
        store._maint_in_step,
        _autocheckpoint(store),
    )


@pytest.mark.parametrize("warning", ["on", "off"])
def test_the_stall_warning_never_changes_a_liveness_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, warning: str
) -> None:
    """The same hung section, with the warning reached (``on``) or never (``off``).

    Window 0.25 s, bound 1 MiB, ceiling 0.5 s (``off``: never reached). Once the hung
    section is past the ceiling (and has warned, ``on``), large reward-sized and tip flushes
    go past the bound. Both runs must decide the same, as before the warning existed: the
    driver is live (inside its section), so the backlog stays its own (no tip fold, the
    automatic checkpoint off, the bound not tripped, the driver woken); after the release
    it folds. Every input of that decision (``_tip_fold``'s) is the same before and after the
    warning. Any decision the warning code took (clearing the step mark, tripping the bound,
    moving the progress time, turning the checkpoint on, folding) fails the ``on`` run.

    The step is held at its hung pass while the scan still pins the WAL, and only then does
    the scan end, so the whole backlog is still in the WAL when the flushes come. Ending the
    scan first raced the driver (VNODE-660, a CI flake of the ``off`` run, 1 in 150 runs
    under load here): a pass that had read the hang flag unset started its real PASSIVE
    just after the scan ended and copied every frame (``log == checkpointed``), the next pass
    hung, and the first reward flush found the WAL fully checkpointed and rewound it
    (wal.html, "Concurrency"), so it wrote over the old frames, the WAL file did not grow,
    the bound was not passed and the store rightly woke no one. The store's decision was
    right for that state; the test had lost its premise.
    """
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", 1 << 20, raising=False)
    monkeypatch.setattr(store_mod, "MAINTENANCE_LIVENESS_S", 0.25, raising=False)
    ceiling = 0.5 if warning == "on" else 1e9
    monkeypatch.setattr(store_mod, "MAINTENANCE_STALL_WARN_S", ceiling, raising=False)
    caplog.set_level(logging.WARNING, logger=store_mod.__name__)
    box: dict[str, Any] = {}
    entered, release = _hang_the_step(monkeypatch, box)
    rng = random.Random(281)
    store = box["store"] = StateStore.open(tmp_path)
    decisions: list[tuple[bool, bool, int, bool, bool]] = []
    try:
        with with_registry() as rr:
            rr.fork_linked_thread("ledgerdb-maintenance", lambda: store.run_maintenance(poll=0.05))
            m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
            _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
            box["hang"] = True
            # held at its pass with the scan still open: every real pass so far was pinned
            assert entered.wait(5), "the step never reached its checkpoint"
            sum(1 for _ in scan)  # the reader ends; the held step can copy nothing meanwhile
            copied = list(box["passes"])
            assert not any(not busy and log == done for busy, log, done in copied), copied
            inputs = _liveness_inputs(store)  # what ``_tip_fold`` reads, before the warning
            if warning == "on":
                _wait_for(lambda: len(_stalls(caplog)) == 1, "never warned", 10)
            else:
                time.sleep(0.5 + 0.3)  # as long as the ``on`` run waits for its warning
            assert _liveness_inputs(store) == inputs, "the warning changed a liveness input"
            file0 = _size(store.path)
            for i in range(3):
                store._maint_wake.clear()
                m = _reward_sized_flush(store, m, rng, 30_000)
                m = _tip(store, m, rng, f"tip-{i}".encode())
                decisions.append(
                    (
                        store.maintenance_pending,
                        store._maint_overflow,
                        _autocheckpoint(store),
                        bool(store._maint_in_step),
                        store._maint_wake.is_set(),
                    )
                )
            assert decisions == [(True, False, 0, True, True)] * 3, decisions
            assert _size(store.path) - file0 < 256 << 10, "a tip flush folded the backlog"
            assert len(_stalls(caplog)) == (1 if warning == "on" else 0)
            box["hang"] = False
            release.set()
            _wait_for(lambda: not store.maintenance_pending, "the driver never folded it", 20)
            assert _autocheckpoint(store) == _AUTO
            assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        release.set()
        store.close()


# -- 7. adversarial review of follow-up 7 ----------------------------------------------------


def test_a_stall_watch_that_cannot_start_never_fails_a_hand_over(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The stall watch is diagnostics only: a thread that cannot start changes no outcome.

    The watch is started at the store's first hand-over, on the writer (a boundary release,
    the open's fold of a crash-left WAL). ``Thread.start`` raises ``RuntimeError`` when the
    process cannot create a thread; before the guard that error left the boundary's
    ``bulk_section`` (the build already committed) as if the release had failed. Now the
    hand-over completes, the store logs that it has no stall watch, never retries per
    hand-over, and the backlog is folded as before (here by the tip path: no driver).
    """
    caplog.set_level(logging.WARNING, logger=store_mod.__name__)
    real_start = threading.Thread.start
    tries: list[str] = []

    def start(self: threading.Thread) -> None:
        if self.name == "state-store-stall-watch":
            tries.append(self.name)
            raise RuntimeError("can't start new thread")
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    rng = random.Random(283)
    store = StateStore.open(tmp_path)
    try:
        m, _big, scan = _boundary_with_a_reader(store, rng, 2_000)  # raised here before
        assert store.maintenance_pending, "the hand-over did not happen"
        assert tries == ["state-store-stall-watch"]
        sum(1 for _ in scan)
        m = _tip(store, m, rng, b"tip-after")
        assert not store.maintenance_pending, "the tip path did not fold the backlog"
        _groups, scan = _backlog(store, rng, 1_000)  # a second hand-over: no second try
        assert store.maintenance_pending
        assert tries == ["state-store-stall-watch"]
        sum(1 for _ in scan)
        m = _tip(store, m, rng, b"tip-after-2")
        assert not store.maintenance_pending
        assert [r for r in caplog.records if "stall watch" in r.getMessage()], caplog.records
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        store.close()


def test_a_section_that_progresses_then_stalls_again_warns_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Two stalls inside one checkpoint section: the first pass hangs, returns, and the
    second pass of the same section hangs too. The returned pass is progress, so the
    second stall is a separate one and warns once more: two warnings, never three.

    The first pass is held while the scan still pins the WAL, and only then does the scan
    end (as in ``test_the_stall_warning_never_changes_a_liveness_decision``). Ending it first
    let a pass that had read the hang flag unset copy the whole backlog (the scan already
    gone); the hung pass after it then found nothing new, was short, and the section ended
    before a second pass ("pass 2 never ran": 3 of 3 runs with that window forced).
    """
    ceiling = 0.6
    monkeypatch.setattr(store_mod, "MAINTENANCE_STALL_WARN_S", ceiling, raising=False)
    caplog.set_level(logging.WARNING, logger=store_mod.__name__)
    real = store_mod._wal_checkpoint
    box: dict[str, Any] = {}
    gates = [threading.Event(), threading.Event()]
    entered = [threading.Event(), threading.Event()]
    sections: list[int] = []

    def hung(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
        s = box.get("store")
        if box.get("hang") and s is not None and db is s._maint_db and mode == "PASSIVE":
            i = box["passes"]
            box["passes"] = i + 1
            sections.append(s._maint_in_step)
            if i < 2:
                entered[i].set()
                gates[i].wait(30)
        return real(db, mode)

    monkeypatch.setattr(store_mod, "_wal_checkpoint", hung)
    rng = random.Random(293)
    store = box["store"] = StateStore.open(tmp_path)
    try:
        with with_registry() as rr:
            rr.fork_linked_thread("ledgerdb-maintenance", lambda: store.run_maintenance(poll=0.05))
            m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
            _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
            box["passes"], box["hang"] = 0, True
            # held at its first pass with the scan still open: every real pass so far was pinned
            assert entered[0].wait(5), "pass 1 never ran"
            sum(1 for _ in scan)  # the reader ends; the held pass copies the backlog once let go
            for i in range(2):
                assert entered[i].wait(5), f"pass {i + 1} never ran"
                time.sleep(ceiling / 2)
                assert len(_stalls(caplog)) == i, f"stall {i + 1} warned before the ceiling"
                _wait_for(lambda i=i: len(_stalls(caplog)) == i + 1, f"stall {i + 1}", 10)
                time.sleep(3 * ceiling)
                assert len(_stalls(caplog)) == i + 1, f"stall {i + 1} warned twice"
                gates[i].set()
            _wait_for(lambda: not store.maintenance_pending, "the driver never folded it", 20)
            assert len(_stalls(caplog)) == 2
            assert len(set(sections[:2])) == 1 and sections[0], "not one section"
            assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        for g in gates:
            g.set()
        store.close()


def test_a_stop_during_a_step_ends_the_loop_after_it_and_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Question 42, the path the sticky-stop test does not take: ``stop_maintenance`` while
    the loop is inside a step. The step is not interrupted (it finishes its fold); the loop
    returns right after it; a loop started later returns at once, and so does the stopped
    store's next one with a fresh ``stop`` event.
    """
    box: dict[str, Any] = {}
    entered, release = _hang_the_step(monkeypatch, box)
    rng = random.Random(307)
    store = box["store"] = StateStore.open(tmp_path)
    try:
        t = threading.Thread(
            target=store.run_maintenance, kwargs={"poll": 30.0}, name="loop", daemon=True
        )
        t.start()
        _wait_for(lambda: bool(store._maint_drivers), "the loop never attached")
        m, _big, scan = _boundary_with_a_reader(store, rng, 2_000)
        box["hang"] = True
        sum(1 for _ in scan)
        assert entered.wait(5), "the step never reached its checkpoint"
        store.stop_maintenance()
        time.sleep(0.2)
        assert t.is_alive() and store._maint_in_step, "the stop interrupted the step"
        box["hang"] = False
        release.set()
        t.join(5)
        assert not t.is_alive(), "the loop went on after the step"
        assert not store.maintenance_pending, "the step did not finish its fold"
        assert not store._maint_drivers and not store._maint_in_step
        for late_stop in (None, threading.Event()):
            late = threading.Thread(
                target=store.run_maintenance, args=(late_stop,), kwargs={"poll": 30.0}, daemon=True
            )
            late.start()
            late.join(1)
            assert not late.is_alive(), f"a loop after the stop ran on ({late_stop!r})"
        assert not store._maint_drivers
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        release.set()
        store.close()
