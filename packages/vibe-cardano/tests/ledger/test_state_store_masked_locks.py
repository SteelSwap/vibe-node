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
"""

from __future__ import annotations

import random
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.changelog import Lineage, StaleVersionError
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE
from vibe.core.resource_registry import (
    ExceptionInLinkedThread,
    MaskedLock,
    _deferred,
    with_registry,
)

from .test_state_store import _cred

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
    tmp_path: Path, seed: int
) -> None:
    """The acceptance of question 39: 150 runs per seed (``_store_lock_stress.py``).

    Each run must end with ``ExceptionInLinkedThread`` on the owner within 2 s of the
    failure, with ``_lock``, ``_maint_lock`` and every scan lock free, no maintenance
    driver left and the store closed; the last run, uncaught, ends the process with
    status 1 (TopLevel.hs:151-161).
    """
    result = subprocess.run(
        [sys.executable, str(_PROGRAM), str(seed), "150", str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=280,
    )
    err = result.stderr
    assert "HUNG" not in err, err[-6000:]
    assert "BROKEN" not in err, err[-6000:]
    assert result.returncode == 1, err[-6000:]
    assert "ExceptionInLinkedThread 'crasher' ZeroDivisionError('boom')" in err, err[-6000:]
    worst = dict(kv.split("=") for kv in err.split("WORST ")[1].splitlines()[0].split())
    assert {"loop", "wait-lock", "wait-scan", "wait-maint", "close-waits"} <= set(worst), worst
    assert all(float(t) < EXIT_BOUND_S for t in worst.values()), worst
