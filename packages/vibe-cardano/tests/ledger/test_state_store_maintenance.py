"""M7.4.4c follow-up 3 (VNODE-596, PR question 17): the boundary's WAL backlog off the tip path.

A scan open across the epoch boundary's bulk builds makes the boundary's ``TRUNCATE``
checkpoint partial (it stops at the reader's end mark, https://www.sqlite.org/wal.html,
"Concurrency"). The whole build (about 929 MiB of WAL at 5.2 M accounts) is then still in
the WAL when the reader ends, and before this fix the next tip flush checkpointed it: the
redone release did, and so did SQLite's automatic checkpoint, which runs PASSIVE inside the
``COMMIT`` that finds the WAL at 1,000 pages or more (wal.html, "Automatic Checkpoint").
That flush took 3.9-5.7 s instead of about 0.05 s.

The store now hands that backlog to a maintenance step (``StateStore.maintain``, or the
``run_maintenance`` loop a linked thread runs) on its own connection, outside the store
lock, while a driver is attached (follow-up 4: with none, the next tip flush folds it as
before; the tests that call ``maintain`` themselves attach one with ``_driven``). These
tests check that:

* a tip flush after a partial boundary release does not write the boundary's pages into
  the database file (the file does not grow), and the maintenance step then does;
* the step never waits for a reader, returns ``False`` while one pins the WAL, and
  completes (checkpoint, truncation, the once-per-boundary page drop, the automatic
  checkpoint restored) once it has gone; tip flushes on another thread run meanwhile;
* the loop body wakes when the reader ends, and stops when the store closes;
* a fresh load or a close while the step is pending leaves nothing behind;
* a SIGKILL inside the step (mid-copy, after the copy, after the truncation) leaves the
  store exactly at its last commit (criterion 8);
* follow-up 4 (PR question 31): with no driver the next tip flush folds the backlog; a
  driver that never completes cannot leave the WAL growing past ``MAINTENANCE_WAL_GROWTH``
  plus one flush; a driver that exits restores the automatic checkpoint.
"""

from __future__ import annotations

import hashlib
import os
import random
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store import store as store_mod
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE
from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot

from .test_state_store import _cred


def _active(rng: random.Random, n: int) -> dict[Any, Any]:
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.credential import KeyHashObj
    from vibe.cardano.ledger.core.keys import KeyHash
    from vibe.cardano.ledger.core.state.stake import StakeWithDelegation

    return {
        KeyHashObj(KeyHash(rng.randbytes(28))): StakeWithDelegation(
            unsafe_non_zero(CompactCoin(rng.randrange(1, 1 << 40))), KeyHash(rng.randbytes(28))
        )
        for _ in range(n)
    }


def _tip(store: StateStore, m: Any, rng: random.Random, label: bytes) -> Any:
    """One tip flush: a few changed instant-stake entries (a block's worth, small)."""
    m = m.copy()
    for _ in range(20):
        m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
    store.flush([m], label=label)
    return m


def _boundary_with_a_reader(
    store: StateStore, rng: random.Random, rows: int
) -> tuple[Any, Any, Any]:
    """A tip anchor, then a boundary build with a scan open across it (the scan returned)."""
    m = store.empty_map(INSTANT_STAKE)
    for _ in range(100):
        m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
    store.flush([m], label=b"v0")
    small = _materialize_snap_shot(store, _active(rng, 50), {})
    scan = small.ss_active_stake.un_active_stake.ordered_rows()
    next(scan)  # a reader's read transaction pins the WAL

    def builds():
        big = _materialize_snap_shot(store, _active(rng, rows), {})
        return big

    big = store.bulk_section(builds)
    return m, big, scan


def _size(p: Path) -> int:
    return p.stat().st_size if p.exists() else 0


@contextmanager
def _driven(store: StateStore) -> Iterator[None]:
    """A maintenance driver attached, as S6's linked ``run_maintenance`` thread will be.

    Follow-up 4: only while one is attached does a pending backlog leave the tip path
    alone (with none, the next tip flush folds it). These tests call ``maintain``
    themselves, so they attach the driver the loop would register, without its thread.
    """
    driver = store._attach_maintenance_driver()
    try:
        yield
    finally:
        store._detach_maintenance_driver(driver)


def test_a_tip_flush_after_a_partial_boundary_release_does_not_checkpoint_the_boundary(
    tmp_path: Path,
) -> None:
    """The failing test of question 17: the tip flush carried the boundary's checkpoint.

    The boundary's build is in the WAL only (its pages are not in the database file yet).
    A flush that checkpoints it writes those pages into the file, so the file grows by
    about the build's size; a tip flush that does not leaves the file as it is (its own
    frames stay in the WAL). The maintenance step then writes them.
    """
    rng = random.Random(41)
    with StateStore.open(tmp_path) as store, _driven(store):
        db, wal = store.path, Path(f"{store.path}-wal")
        m, big, scan = _boundary_with_a_reader(store, rng, 40_000)
        backlog = _size(wal)
        assert backlog > 4 << 20  # the boundary's build, still in the WAL
        file0 = _size(db)
        assert sum(1 for _ in scan) > 0  # the reader ends
        for i in range(3):
            t0 = time.perf_counter()
            m = _tip(store, m, rng, f"tip-{i}".encode())
            assert time.perf_counter() - t0 < 2.0
        grew = _size(db) - file0
        assert grew < 256 << 10, grew  # no tip flush wrote the boundary's pages
        assert store.maintenance_pending
        assert store.maintain() is True
        assert not store.maintenance_pending
        assert _size(db) - file0 > backlog // 2  # the step wrote them
        assert _size(wal) == 0  # and truncated the WAL
        assert len(big.ss_active_stake.un_active_stake) == 40_000
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())


def test_maintenance_never_waits_for_a_reader_and_completes_once_it_has_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a reader pins the WAL the step returns ``False`` at once and changes nothing.

    Once it has gone the step completes: every frame in the file, the WAL truncated, the
    boundary's page drop done once (the drop the partial release could not finish), and
    SQLite's automatic checkpoint back on the writer, so later tip flushes keep the WAL
    small as before.
    """
    rng = random.Random(43)
    drops: list[Path] = []
    with StateStore.open(tmp_path) as store, _driven(store):
        wal = Path(f"{store.path}-wal")
        auto = store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0]
        assert auto > 0
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(1)
        store.flush([m], label=b"v0")
        small = _materialize_snap_shot(store, _active(rng, 50), {})
        scan = small.ss_active_stake.un_active_stake.ordered_rows()
        next(scan)
        monkeypatch.setattr(store_mod, "_drop_cached", drops.append)
        store.bulk_section(lambda: _materialize_snap_shot(store, _active(rng, 20_000), {}))
        n_drops = len(drops)  # the partial release's own drop (unchanged)
        assert store.maintenance_pending
        assert store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == 0
        m = _tip(store, m, rng, b"tip-0")
        t0 = time.perf_counter()
        assert store.maintain() is False  # the reader still pins the WAL
        assert time.perf_counter() - t0 < 1.0
        assert store.maintenance_pending and len(drops) == n_drops
        assert sum(1 for _ in scan) > 0  # the reader ends
        m = _tip(store, m, rng, b"tip-1")
        assert store.maintain() is True
        assert _size(wal) == 0
        assert drops[n_drops:] == [store.path]  # the boundary's drop, completed once
        assert store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] == auto
        assert store.maintain() is True  # nothing pending: a no-op
        m = _tip(store, m, rng, b"tip-2")
        assert drops[n_drops:] == [store.path]
        assert store.label == b"tip-2"
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())


def test_the_maintenance_loop_wakes_when_the_reader_ends_while_tip_flushes_run(
    tmp_path: Path,
) -> None:
    """``run_maintenance``, the body a linked thread runs (S6 forks it in its registry).

    Tip flushes go on, on this thread, while the loop's checkpoint copies the backlog on
    its own connection: none of them waits for it, every value stays readable, and the
    loop finishes the backlog soon after the reader ends (it is woken, not left to its
    poll) and returns when the store closes.
    """
    rng = random.Random(47)
    store = StateStore.open(tmp_path)
    wal = Path(f"{store.path}-wal")
    m, _big, scan = _boundary_with_a_reader(store, rng, 40_000)
    errors: list[BaseException] = []

    def body() -> None:
        try:
            store.run_maintenance(poll=30.0)  # a long poll: only a wake ends the wait
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    t = threading.Thread(target=body, name="state-store-maintenance")
    t.start()
    try:
        for i in range(5):
            m = _tip(store, m, rng, f"before-{i}".encode())
        assert store.maintenance_pending
        assert sum(1 for _ in scan) > 0  # the reader ends: the loop is woken
        deadline = time.monotonic() + 20
        i = 0
        while store.maintenance_pending and time.monotonic() < deadline:
            m = _tip(store, m, rng, f"during-{i}".encode())
            time.sleep(0.002)  # tip flushes come seconds apart; leave the writer lock free
            i += 1
        assert not store.maintenance_pending
        m = _tip(store, m, rng, b"after")
        assert _size(wal) <= store_mod.JOURNAL_SIZE_LIMIT
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        store.close()
        t.join(10)
    assert not t.is_alive() and not errors


def test_a_fresh_load_or_a_close_with_maintenance_pending_leaves_nothing_behind(
    tmp_path: Path,
) -> None:
    """A fresh load replaces the file (and its WAL): the pending step is dropped with it.

    The new writer has SQLite's automatic checkpoint on, the step is a no-op, and a close
    with the step pending closes its connection too.
    """
    rng = random.Random(53)
    with StateStore.open(tmp_path / "a") as store:
        _m, _big, scan = _boundary_with_a_reader(store, rng, 5_000)
        assert sum(1 for _ in scan) > 0
        assert store.maintenance_pending
        store.loading(lambda: None, fresh=True)
        assert not store.maintenance_pending
        assert store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] > 0
        assert store.maintain() is True
    with StateStore.open(tmp_path / "b") as store:
        _m, _big, scan = _boundary_with_a_reader(store, rng, 5_000)
        assert store.maintain() is False  # opens the step's connection; the reader pins
    assert store.maintain() is True  # closed: nothing to do
    del scan
    with StateStore.open(tmp_path / "b") as store:
        assert store.label == b"v0"


def test_the_step_s_truncate_never_copies_a_large_write_under_the_writer_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of follow-up 3: a large commit during the step's copy stays off the writer lock.

    The step's ``TRUNCATE`` takes the writer lock and then copies every frame its PASSIVE
    copy did not reach (wal_checkpoint_v2.html: RESTART and TRUNCATE checkpoint "all
    frames in the log"). A tip writer waits for that copy on its busy handler (5 s, under
    the store lock) and fails with ``database is locked`` past it. Frames committed while
    a seconds-long PASSIVE copy runs are not "a few" when the commit is large: the
    boundary's reward flush, or a second build, while the step folds the first backlog.
    The fix runs PASSIVE again until a pass copies at most ``_TAIL_FRAMES``, so the
    ``TRUNCATE`` only finds that short tail. Measured: the database file growth inside the
    step's ``TRUNCATE`` (the pages it wrote while holding the writer lock).
    """
    rng = random.Random(67)
    with StateStore.open(tmp_path) as store, _driven(store):
        m, _big, scan = _boundary_with_a_reader(store, rng, 40_000)
        assert sum(1 for _ in scan) > 0
        real = store_mod._wal_checkpoint
        grew: list[int] = []
        landed: list[int] = []

        def hooked(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
            if db is not store._maint_db:
                return real(db, mode)
            if mode == "TRUNCATE":
                f0 = _size(store.path)
                out = real(db, mode)
                grew.append(_size(store.path) - f0)
                return out
            out = real(db, mode)
            if not landed:  # a large commit lands while the copy runs (here: right at its end)
                big = m.copy()
                for _ in range(150_000):
                    big[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
                store.flush([big], label=b"large")
                landed.append(len(big))
            return out

        monkeypatch.setattr(store_mod, "_wal_checkpoint", hooked)
        deadline = time.monotonic() + 30
        while not store.maintain():
            assert time.monotonic() < deadline
        assert landed  # the large commit landed during the copy
        assert grew, "the step never reached its TRUNCATE"
        assert max(grew) < 1 << 20, (grew, landed)  # only a short tail under the writer lock
        assert _size(Path(f"{store.path}-wal")) == 0
        assert store.label == b"large"
        assert len(store.anchor_map(INSTANT_STAKE)) == landed[0]


def test_a_maintenance_error_goes_up_from_the_step_and_keeps_it_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An I/O error in the step is raised by it (a linked thread then takes the node down).

    Nothing committed changes, tip flushes go on, and a later step completes the backlog.
    """
    rng = random.Random(59)
    with StateStore.open(tmp_path) as store, _driven(store):
        m, _big, scan = _boundary_with_a_reader(store, rng, 5_000)
        assert sum(1 for _ in scan) > 0
        real = store_mod._wal_checkpoint

        def fail(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(store_mod, "_wal_checkpoint", fail)
        with pytest.raises(sqlite3.OperationalError, match="disk I/O error"):
            store.maintain()
        monkeypatch.setattr(store_mod, "_wal_checkpoint", real)
        assert store.maintenance_pending
        m = _tip(store, m, rng, b"tip")
        assert store.maintain() is True
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())


# -- SIGKILL inside the maintenance step ------------------------------------------------------

_CHILD = textwrap.dedent(
    """
    import hashlib, os, random, signal, sys, threading, time
    from pathlib import Path
    sys.path.insert(0, sys.argv[3])
    from ledger.test_state_store_maintenance import _boundary_with_a_reader, _digest, _tip
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store import store as st

    path, mode = sys.argv[1], sys.argv[2]
    kill = lambda: os.kill(os.getpid(), signal.SIGKILL)
    rng = random.Random(61)
    store = StateStore.open(path)
    store._attach_maintenance_driver()  # as the linked thread would (follow-up 4)
    m, big, scan = _boundary_with_a_reader(store, rng, 150_000)
    sum(1 for _ in scan)  # the reader ends
    gid = big.ss_active_stake.un_active_stake.group.gid
    m = _tip(store, m, rng, b"v1")
    store.flush([], label=b"v1", groups=[gid])
    print("v1", gid, _digest(store, gid), flush=True)
    real = st._wal_checkpoint
    db = Path(store.path)

    def hooked(conn, ckpt):
        if mode == "copy" and ckpt == "PASSIVE":
            size0, done = db.stat().st_size, threading.Event()

            def watch():  # SIGKILL once the copy has started writing into the file
                while not done.is_set():
                    if db.stat().st_size > size0 + (1 << 20):
                        print("mid", flush=True)
                        kill()

            threading.Thread(target=watch, daemon=True).start()
            out = real(conn, ckpt)
            done.set()
            print("late", flush=True)
            kill()
        out = real(conn, ckpt)
        if (mode, ckpt) in (("copied", "PASSIVE"), ("truncated", "TRUNCATE")):
            kill()
        return out

    st._wal_checkpoint = hooked
    store.maintain()
    print("not killed", flush=True)
    """
)


def _digest(store: StateStore, gid: int) -> str:
    from vibe.cardano.ledger.state_store.snapshots import stored_snap_shot

    snap = stored_snap_shot(store.open_group(gid))
    h = hashlib.sha256()
    for row in snap.ss_active_stake.un_active_stake.ordered_rows():
        h.update(repr(row).encode())
    for kb, v in store.anchor_map(INSTANT_STAKE).ordered_items():
        h.update(repr((kb, v)).encode())
    return h.hexdigest()[:24]


@pytest.mark.parametrize("mode", ["copy", "copied", "truncated"])
def test_sigkill_inside_the_maintenance_step_leaves_the_last_commit(
    tmp_path: Path, mode: str
) -> None:
    """The step only checkpoints: a kill at any point of it leaves the store at ``v1``.

    ``copy``: mid-copy (the PASSIVE checkpoint has written part of the backlog into the
    database file); ``copied``: the copy complete, the WAL not yet reset; ``truncated``:
    the WAL truncated, the automatic checkpoint not yet restored nor the pages dropped.
    SQLite's recovery replays the WAL over a partly written file (wal.html: the WAL is
    synced before content moves into the database, and the database is synced before the
    WAL is reset), so every committed row and the boundary's group read back as they were.
    """
    d = tmp_path / "db"
    tests_dir = str(Path(__file__).resolve().parents[1])
    p = subprocess.run(
        [sys.executable, "-c", _CHILD, str(d), mode, tests_dir],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert p.returncode == -9, p.stdout[-2000:] + p.stderr[-2000:]
    lines = p.stdout.split()
    if mode == "copy":
        assert "mid" in lines, p.stdout  # the kill landed inside the copy
    _tag, gid, digest = p.stdout.splitlines()[0].split()
    with StateStore.open(d) as store:
        assert store.label == b"v1"
        assert store.anchor_groups() == [int(gid)]
        assert _digest(store, int(gid)) == digest
        assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert not store.maintenance_pending
        assert store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0] > 0
    assert os.path.exists(d)


_CHILD_PENDING = textwrap.dedent(
    """
    import os, random, signal, sys
    sys.path.insert(0, sys.argv[2])
    from ledger.test_state_store_maintenance import _boundary_with_a_reader, _tip
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE

    store = StateStore.open(sys.argv[1])
    store._attach_maintenance_driver()  # the crash lands while a driver is attached
    rng = random.Random(71)
    m, big, scan = _boundary_with_a_reader(store, rng, 60_000)
    sum(1 for _ in scan)  # the reader ends; no step runs before the crash
    m = _tip(store, m, rng, b"v1")
    # the anchor refers to every group, so the next open retires none (and writes nothing)
    store.flush([], label=b"v1", groups=store.group_ids())
    assert store.maintenance_pending
    print(len(store.anchor_map(INSTANT_STAKE)), flush=True)
    os.kill(os.getpid(), signal.SIGKILL)
    """
)


def test_a_backlog_a_crash_left_is_folded_by_the_open_not_by_the_first_tip_flush(
    tmp_path: Path,
) -> None:
    """Review of follow-up 3: a crash (SIGKILL, power loss) while a backlog is pending.

    The pending flag is in memory only, so the reopened store's writer has SQLite's
    automatic checkpoint on and a WAL that still holds the whole boundary backlog: after a
    crash SQLite reconstructs the WAL index from the WAL (fileformat2.html, 4.6) and copies
    no frame. When
    the open has nothing to write, the first commit that reaches the automatic checkpoint
    is the first tip flush, which then copied the backlog (about 929 MiB at 5.2 M
    accounts). The open now folds a WAL left by a crash on the boot path; the first tip
    flush finds an empty WAL.
    """
    d = tmp_path / "db"
    tests_dir = str(Path(__file__).resolve().parents[1])
    p = subprocess.run(
        [sys.executable, "-c", _CHILD_PENDING, str(d), tests_dir],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert p.returncode == -9, p.stdout[-2000:] + p.stderr[-2000:]
    n = int(p.stdout.split()[0])
    wal = Path(f"{d / store_mod.FILE_NAME}-wal")
    assert _size(wal) > 4 << 20  # the crash left the backlog in the WAL
    with StateStore.open(d) as store:
        assert store.label == b"v1"
        assert _size(wal) == 0  # folded (and truncated) by the open
        file0 = _size(store.path)
        _tip(store, store.anchor_map(INSTANT_STAKE), random.Random(73), b"v2")
        assert _size(store.path) - file0 < 256 << 10  # the tip flush copied no backlog
        assert len(store.anchor_map(INSTANT_STAKE)) >= n
        assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# -- follow-up 4 (PR question 31): the WAL stays bounded whether or not a driver runs ---------


def _autocheckpoint(store: StateStore) -> int:
    with store._lock:
        return int(store._db.execute("PRAGMA wal_autocheckpoint").fetchone()[0])


def _wait_for(cond: Any, what: str, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, what
        time.sleep(0.005)


def test_without_a_driver_the_next_tip_flush_folds_the_backlog_as_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of follow-up 3, question 31: nothing in the node runs ``run_maintenance`` yet.

    With the automatic checkpoint off and no step to fold the backlog, the WAL kept every
    tip flush's frames (about 22 MiB per mainnet-like block) and its cached pages until
    the next boundary. With no driver attached the store keeps follow-up 2's behaviour:
    the automatic checkpoint stays on and the next tip flush that finds no reader folds
    the backlog (``TRUNCATE``, then the boundary's page drop, once).
    """
    rng = random.Random(83)
    drops: list[Path] = []
    with StateStore.open(tmp_path) as store:
        wal = Path(f"{store.path}-wal")
        monkeypatch.setattr(store_mod, "_drop_cached", drops.append)
        m, big, scan = _boundary_with_a_reader(store, rng, 40_000)
        n_drops = len(drops)
        assert store.maintenance_pending
        assert _autocheckpoint(store) == store_mod._AUTOCHECKPOINT_PAGES
        m = _tip(store, m, rng, b"pinned")  # the reader still pins: nothing can fold
        assert store.maintenance_pending
        assert sum(1 for _ in scan) > 0  # the reader ends
        m = _tip(store, m, rng, b"tip-0")
        assert not store.maintenance_pending
        assert _size(wal) == 0  # folded and truncated by that flush
        assert drops[n_drops:] == [store.path]  # the boundary's drop, once
        for i in range(1, 20):
            m = _tip(store, m, rng, f"tip-{i}".encode())
            assert _size(wal) <= store_mod.JOURNAL_SIZE_LIMIT
        assert drops[n_drops:] == [store.path]
        assert len(big.ss_active_stake.un_active_stake) == 40_000
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())


def test_a_stuck_driver_cannot_leave_the_wal_growing_past_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A driver is attached but its step never completes (stuck behind something).

    The automatic checkpoint is off while it is attached, so without a bound the WAL grows
    by every tip flush. Once the WAL has grown past ``MAINTENANCE_WAL_GROWTH`` since the
    backlog was handed over, the tip path takes the backlog back: the automatic checkpoint
    goes back on and that flush folds it. After every flush the WAL is at most the bound
    plus one flush past the hand-over size.
    """
    bound = 1 << 20
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", bound, raising=False)
    # follow-up 5: the bound is a liveness test; this driver never passes a checkpoint, so
    # with no liveness window it is stale at once (the window's own test is below)
    monkeypatch.setattr(store_mod, "MAINTENANCE_LIVENESS_S", 0.0, raising=False)
    rng = random.Random(89)
    store = StateStore.open(tmp_path)
    wal = Path(f"{store.path}-wal")
    real = store_mod._wal_checkpoint

    def stuck(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
        if db is store._maint_db:
            return 1, -1, -1  # the step never completes
        return real(db, mode)

    monkeypatch.setattr(store_mod, "_wal_checkpoint", stuck)
    stop = threading.Event()
    t = threading.Thread(target=store.run_maintenance, args=(stop,), kwargs={"poll": 0.05})
    t.start()
    try:
        m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
        _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
        base = _size(wal)
        assert sum(1 for _ in scan) > 0  # the reader ends; the step still never completes
        deltas: list[int] = []
        folded: int | None = None
        for i in range(80):
            w0 = _size(wal)
            m = m.copy()
            for _ in range(400):
                m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
            store.flush([m], label=f"tip-{i}".encode())
            w1 = _size(wal)
            if w1 > w0:
                deltas.append(w1 - w0)
            if store.maintenance_pending:
                assert w1 <= base + bound + max(deltas, default=0), (i, w1 - base, deltas[-3:])
            else:  # folded: SQLite's own automatic checkpoint keeps the WAL small again
                assert w1 <= store_mod.JOURNAL_SIZE_LIMIT, (i, w1)
                folded = folded if folded is not None else i
        assert folded is not None and folded > 0  # not on the first flush: past the bound
        assert not store.maintenance_pending  # the tip path folded it past the bound
        assert _autocheckpoint(store) == store_mod._AUTOCHECKPOINT_PAGES
        assert _size(wal) <= store_mod.JOURNAL_SIZE_LIMIT
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        stop.set()
        store._maint_wake.set()
        t.join(10)
        store.close()
    assert not t.is_alive()


@pytest.mark.parametrize("how", ["stop", "error"])
def test_a_driver_that_exits_restores_the_automatic_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """``run_maintenance`` registers itself in a ``try``/``finally``: its exit detaches it.

    A loop stopped (``stop`` set) or raising (an I/O error in the step) leaves the store
    with no driver, so the automatic checkpoint goes back on and the next tip flush folds
    the backlog, as with no driver at all.
    """
    rng = random.Random(97)
    store = StateStore.open(tmp_path)
    wal = Path(f"{store.path}-wal")
    stop = threading.Event()
    errors: list[BaseException] = []

    def body() -> None:
        try:
            store.run_maintenance(stop, poll=0.05)
        except BaseException as e:
            errors.append(e)

    t = threading.Thread(target=body)
    t.start()
    try:
        m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
        _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
        if how == "stop":
            stop.set()
        else:
            real = store_mod._wal_checkpoint

            def fail(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
                if db is store._maint_db:
                    raise sqlite3.OperationalError("disk I/O error")
                return real(db, mode)

            monkeypatch.setattr(store_mod, "_wal_checkpoint", fail)
        store._maint_wake.set()
        t.join(10)
        assert not t.is_alive()
        if how == "error":
            assert len(errors) == 1 and "disk I/O error" in str(errors[0])
        else:
            assert not errors
        assert store.maintenance_pending
        assert _autocheckpoint(store) == store_mod._AUTOCHECKPOINT_PAGES
        assert sum(1 for _ in scan) > 0  # the reader ends
        m = _tip(store, m, rng, b"tip")
        assert not store.maintenance_pending
        assert _size(wal) == 0
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        stop.set()
        store._maint_wake.set()
        t.join(10)
        store.close()


# -- follow-up 4 (PR question 32): a lease's finaliser never blocks on the store lock ---------


def _unstarted_scan(store: StateStore, rng: random.Random) -> list[Any]:
    """A scan whose generator never started: only its lease holds the read transaction."""
    m = store.empty_map(INSTANT_STAKE)
    for _ in range(50):
        m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
    store.flush([m], label=b"v0")
    return [store.scan(store.anchor_map(INSTANT_STAKE).node)]


def test_a_lease_finalised_by_the_step_while_close_waits_for_it_does_not_deadlock(
    tmp_path: Path,
) -> None:
    """``ReaderLease.__del__`` on a thread that holds ``_maint_lock`` (the step).

    The cyclic GC can run a finaliser on any thread. ``close()`` holds ``_lock`` and waits
    for ``_maint_lock``; a finaliser that then waited for ``_lock`` on the step's thread
    would keep ``_maint_lock`` forever. The finaliser now never waits: it queues the
    release, and the next holder of the lock (here ``close``) drains it.
    """
    store = StateStore.open(tmp_path)
    holder = _unstarted_scan(store, random.Random(101))
    holds, closing = threading.Event(), threading.Event()

    def step() -> None:  # stands in for ``maintain`` between its checkpoints
        with store._maint_lock:
            holds.set()
            closing.wait(10)
            time.sleep(0.2)  # ``close`` now holds ``_lock`` and waits for ``_maint_lock``
            holder.pop()  # the lease is finalised on this thread

    def closer() -> None:
        closing.set()
        store.close()

    ts = threading.Thread(target=step, daemon=True)
    ts.start()
    assert holds.wait(10)
    tc = threading.Thread(target=closer, daemon=True)
    tc.start()
    ts.join(10)
    tc.join(10)
    assert not ts.is_alive() and not tc.is_alive(), "deadlock: finaliser vs close()"
    assert not store._open_readers  # the queued release was drained: its connection closed


def test_a_lease_finalised_inside_a_scan_step_while_a_swap_waits_does_not_deadlock(
    tmp_path: Path,
) -> None:
    """``ReaderLease.__del__`` on a thread that holds another scan's lock (``_fetch``).

    A fresh load's swap holds ``_lock`` and waits for every scan lock (``_close_readers``).
    A finaliser run inside another scan's step that then waited for ``_lock`` would keep
    that scan lock forever. The finaliser queues the release instead.
    """
    rng = random.Random(103)
    store = StateStore.open(tmp_path)
    holder = _unstarted_scan(store, rng)
    before = set(store._open_readers)
    other = store.scan(store.anchor_map(INSTANT_STAKE).node)
    (x_db,) = set(store._open_readers) - before
    holds, swapping = threading.Event(), threading.Event()

    def scan_step() -> None:  # stands in for ``_fetch`` on the other scan
        with store._scan_locks[x_db]:
            holds.set()
            swapping.wait(10)
            time.sleep(0.2)  # the swap now holds ``_lock`` and waits for this scan lock
            holder.pop()  # the lease is finalised on this thread

    def swap() -> None:
        swapping.set()
        store.loading(lambda: None, fresh=True)

    ts = threading.Thread(target=scan_step, daemon=True)
    ts.start()
    assert holds.wait(10)
    tw = threading.Thread(target=swap, daemon=True)
    tw.start()
    ts.join(10)
    tw.join(10)
    assert not ts.is_alive() and not tw.is_alive(), "deadlock: finaliser vs the swap"
    del other
    store.flush([], label=b"after")  # the next locked operation drains the queued release
    assert not store._open_readers
    store.close()


# -- review of follow-up 4: the bound counts only growth a step could have folded -------------


def _pinned_tip_flushes(store: StateStore, m: Any, rng: random.Random, n: int, step: bool) -> Any:
    """``n`` tip flushes of 400 changes while a reader pins the WAL (each about 0.1 MiB here).

    With ``step`` the driver's step runs between them, as ``run_maintenance`` retries it (at
    most ``poll`` apart); it returns ``False`` every time, the reader pinning the WAL.
    """
    for i in range(n):
        m = m.copy()
        for _ in range(400):
            m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
        store.flush([m], label=f"pinned-{i}".encode())
        if step:
            assert store.maintain() is False
    return m


def test_a_long_reader_does_not_hand_the_backlog_to_the_tip_path_while_a_driver_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of follow-up 4: the bound must not count WAL growth while a reader pins it.

    While a reader pins the WAL neither the step nor the tip path can fold the backlog
    (wal.html, "Concurrency"), so growth meanwhile says nothing about the driver. Counted
    against ``MAINTENANCE_WAL_GROWTH`` it turned the automatic checkpoint back on, and the
    first tip ``COMMIT`` after the reader ended copied the whole backlog: follow-up 3's
    question 17 (3.9-5.7 s at 5.2 M accounts) with a healthy driver attached. The driver's
    step here is retried while the reader pins, as the loop does; the tip flushes after the
    reader ends must not write the boundary's pages into the file.
    """
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", 1 << 20, raising=False)
    rng = random.Random(107)
    with StateStore.open(tmp_path) as store, _driven(store):
        db = store.path
        m, _big, scan = _boundary_with_a_reader(store, rng, 40_000)
        base = _size(Path(f"{db}-wal"))
        m = _pinned_tip_flushes(store, m, rng, 40, step=True)
        assert _size(Path(f"{db}-wal")) - base > 2 << 20  # past the (patched) bound, pinned
        file0 = _size(db)
        assert sum(1 for _ in scan) > 0  # the reader ends
        for i in range(3):
            m = _tip(store, m, rng, f"tip-{i}".encode())
        grew = _size(db) - file0
        assert grew < 256 << 10, grew  # no tip flush wrote the boundary's pages
        assert store.maintenance_pending
        assert _autocheckpoint(store) == 0
        assert store.maintain() is True  # the step folds it
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())


def test_a_long_reader_with_the_loop_running_leaves_the_backlog_to_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same with ``run_maintenance`` on its own thread (S6's linked thread).

    The loop retries the step while the reader pins (10 ms doubling up to ``poll``); the
    reader then ends on the tip thread, which flushes at once. That flush must not copy the
    backlog (the file must not grow by the boundary's pages); the loop folds it.
    """
    # 3 MiB, about 30 of these flushes: the loop's retries (at most 20 ms apart here) re-arm
    # it many times over, scheduling noise included (measured: up to 14 flushes between two)
    bound = 3 << 20
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", bound, raising=False)
    rng = random.Random(109)
    store = StateStore.open(tmp_path)
    stop = threading.Event()
    errors: list[BaseException] = []

    def body() -> None:
        try:
            store.run_maintenance(stop, poll=0.02)
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    t = threading.Thread(target=body)
    t.start()
    try:
        m, _big, scan = _boundary_with_a_reader(store, rng, 40_000)
        _wait_for(lambda: _autocheckpoint(store) == 0, "the driver never attached")
        base = _size(Path(f"{store.path}-wal"))
        for _ in range(70):
            m = _pinned_tip_flushes(store, m, rng, 1, step=False)
            time.sleep(0.005)  # the loop retries meanwhile, the reader still pinning
        assert _size(Path(f"{store.path}-wal")) - base > 2 * bound
        # The loop's own copy runs outside the store lock, concurrently with the flush, and
        # would grow the file too: hold its checkpoint lock so only the tip path can write.
        with store._maint_lock:
            file0 = _size(store.path)
            assert sum(1 for _ in scan) > 0  # the reader ends; the loop is woken
            m = _tip(store, m, rng, b"tip-0")  # the tip thread flushes at once
            grew = _size(store.path) - file0
        assert grew < 256 << 10, grew  # that flush did not copy the backlog
        _wait_for(lambda: not store.maintenance_pending, "the loop never folded it")
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
    finally:
        stop.set()
        store._maint_wake.set()
        t.join(10)
        store.close()
    assert not t.is_alive() and not errors


def test_a_large_flush_while_a_reader_pins_does_not_keep_the_bound_tripped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A single flush past ``MAINTENANCE_WAL_GROWTH`` while the reader still pins the WAL.

    The boundary's reward flush can land right after the builds, before the driver has
    run a step and while the reader that made the release partial still pins the WAL. It
    trips the bound, but no one can fold then; the driver's next step finds the reader and
    re-arms the bound (the automatic checkpoint off again), so the tip flushes after the
    reader ends leave the backlog to the step.
    """
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", 1 << 20, raising=False)
    rng = random.Random(113)
    with StateStore.open(tmp_path) as store, _driven(store):
        m, _big, scan = _boundary_with_a_reader(store, rng, 40_000)
        base = _size(Path(f"{store.path}-wal"))
        m = m.copy()
        for _ in range(30_000):  # a reward-flush-sized write, past the (patched) bound
            m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
        store.flush([m], label=b"rewards")
        assert _size(Path(f"{store.path}-wal")) - base > 1 << 20
        assert store.maintenance_pending  # the reader pins: nothing could fold
        assert store.maintain() is False  # the driver's step: the reader still pins
        assert _autocheckpoint(store) == 0  # re-armed: the backlog is the step's again
        file0 = _size(store.path)
        assert sum(1 for _ in scan) > 0  # the reader ends
        m = _tip(store, m, rng, b"tip-0")
        assert _size(store.path) - file0 < 256 << 10  # the tip flush copied no backlog
        assert store.maintain() is True
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())


@pytest.mark.parametrize("then", ["fresh-load", "close"])
def test_a_queued_release_drained_after_the_file_was_replaced_or_closed(
    tmp_path: Path, then: str
) -> None:
    """Review of follow-up 4: a release queued by a finaliser, drained after a swap or a close.

    The queued connection was the old file's: the swap closed it (``_close_readers``), so
    its drain must neither raise nor put it back in the pool, and a close must close it.
    """
    rng = random.Random(127)
    store = StateStore.open(tmp_path)
    holder = _unstarted_scan(store, rng)
    held, done = threading.Event(), threading.Event()

    def hold() -> None:  # another thread inside a locked operation
        with store._lock:
            held.set()
            done.wait(10)

    t = threading.Thread(target=hold, daemon=True)
    t.start()
    assert held.wait(10)
    holder.pop()  # finalised here while ``_lock`` is held elsewhere: queued
    assert len(store._released) == 1
    (queued,) = store._released
    done.set()
    t.join(10)
    if then == "fresh-load":
        store.loading(lambda: None, fresh=True)
        store.flush([], label=b"after")  # drains the stale release
        assert not store._released and queued not in store._readers
        assert not store._open_readers
        m = store.empty_map(INSTANT_STAKE)
        m[_cred(rng)] = CompactCoin(7)
        store.flush([m], label=b"next")
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
        assert not store._released
        store.close()
    else:
        store.close()
        assert not store._released
    with pytest.raises(sqlite3.ProgrammingError):
        queued.execute("SELECT 1")  # the queued connection is closed, not leaked


# -- follow-up 5 (PR question 36): the bound is a liveness test, not a size test -------------


def _reward_sized_map(m: Any, rng: random.Random, n: int) -> Any:
    m = m.copy()
    for _ in range(n):  # every account's balance, as ``applyRUpd`` credits rewards
        m[_cred(rng)] = CompactCoin(rng.randrange(1, 1 << 40))
    return m


def _reward_sized_flush(store: StateStore, m: Any, rng: random.Random, n: int) -> Any:
    m = _reward_sized_map(m, rng, n)
    store.flush([m], label=b"rewards")
    return m


@pytest.mark.parametrize("pinned", [False, True])
def test_a_reward_sized_flush_does_not_hand_a_healthy_driver_s_backlog_to_the_tip_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pinned: bool
) -> None:
    """Question 36: a single flush past ``MAINTENANCE_WAL_GROWTH`` with a healthy driver.

    Conway's NEWEPOCH applies the reward update (``updateRewards``, ``applyRUpdFiltered``)
    before EPOCH and so before SNAP (cardano-ledger 8af7a3a915,
    ``eras/conway/impl/src/Cardano/Ledger/Conway/Rules/NewEpoch.hs:168-175``;
    ``Epoch.hs:290``), so the reward flush lands right after the hand-over. A full one
    appends 250.2 MiB of WAL at 2.6 M delegated accounts and 500.3 MiB at 5.2 M (quiet
    re-run). Counted as size alone it tripped the bound, and with no reader left that
    flush folded the 906 MiB backlog itself (25.6-27.0 s at 5.2 M). Here the driver passed
    a checkpoint just before (pinned by the reader, or not yet run), so it is live: the
    flush wakes it and leaves the backlog alone, and its next step folds it. The bound is
    patched to 1 MiB; the flush is 30,000 entries (several MiB).
    """
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", 1 << 20, raising=False)
    rng = random.Random(167 + pinned)
    with StateStore.open(tmp_path) as store, _driven(store):
        m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
        base = _size(Path(f"{store.path}-wal"))
        assert store.maintain() is False  # the driver's step: pinned, it passed a checkpoint
        if not pinned:
            assert sum(1 for _ in scan) > 0  # the reader ends before the driver's next step
        store._maint_wake.clear()
        file0 = _size(store.path)
        m = _reward_sized_flush(store, m, rng, 30_000)
        assert _size(Path(f"{store.path}-wal")) - base > 1 << 20  # past the bound
        assert _size(store.path) - file0 < 256 << 10  # that flush copied no backlog
        assert store.maintenance_pending
        assert _autocheckpoint(store) == 0  # still the driver's
        assert store._maint_wake.is_set()  # the driver was woken for a fold attempt
        if pinned:
            assert sum(1 for _ in scan) > 0
        m = _tip(store, m, rng, b"tip-0")
        assert _size(store.path) - file0 < 256 << 10  # nor did the next tip flush
        assert store.maintain() is True  # the driver's step folds it
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())


def test_a_stale_driver_past_the_bound_hands_the_backlog_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other side of the liveness test: no progress for ``MAINTENANCE_LIVENESS_S``.

    The driver is attached but has passed no checkpoint for longer than the window
    (patched to 0.5 s): a flush past the bound turns the automatic checkpoint back on and
    folds the backlog itself, as follow-up 4's stuck driver. Liveness is judged as of the
    flush's start, so the reward-sized flush right after a pass stays the driver's however
    long the flush itself takes.
    """
    monkeypatch.setattr(store_mod, "MAINTENANCE_WAL_GROWTH", 1 << 20, raising=False)
    monkeypatch.setattr(store_mod, "MAINTENANCE_LIVENESS_S", 0.5, raising=False)
    rng = random.Random(173)
    with StateStore.open(tmp_path) as store, _driven(store):
        m, _big, scan = _boundary_with_a_reader(store, rng, 20_000)
        assert sum(1 for _ in scan) > 0
        # the rows are built before the driver's last pass: on a loaded runner building
        # 30,000 of them outlasted the 0.5 s window, and the flush found the driver stale
        # (CI at d5e81e1b); only the flush's start is judged
        m = _reward_sized_map(m, rng, 30_000)
        store._note_progress()  # the driver's last pass
        store.flush([m], label=b"rewards")  # within the window: left to the driver
        assert store.maintenance_pending and _autocheckpoint(store) == 0
        time.sleep(0.6)  # the driver passes no checkpoint for longer than the window
        m = _tip(store, m, rng, b"tip-0")
        assert not store.maintenance_pending  # handed back and folded by that flush
        assert _autocheckpoint(store) == store_mod._AUTOCHECKPOINT_PAGES
        assert _size(Path(f"{store.path}-wal")) == 0
        assert dict(store.anchor_map(INSTANT_STAKE).items()) == dict(m.items())
