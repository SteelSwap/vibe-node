"""VNODE-780 (M7.4.4d): the reap of retired groups is a maintenance step, off the commit.

Haskell's ``garbageCollect`` runs in the ChainDB's ``ledgerDbTaskWatcher``, a linked
watcher (ChainDB/Impl/Background.hs:107-115, 321-342 at 88ae3dbc), and closes the pruned
handles after it lets go of the LedgerDB's lock (``implGarbageCollect``,
Storage/LedgerDB/V2.hs:348-355). The store's counterpart: a flush retires the groups in
its transaction (``_collect_groups``) and the maintenance loop deletes their rows
(``reap_step``). A store with no loop attached still reaps in each flush, as it still
folds the WAL there.

A retired table is planted in the store's own schema (a ``g<gid>_active`` table listed in
``dead_tables``), so these tests need no ledger state.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from vibe.cardano.ledger.state_store import store as store_mod
from vibe.cardano.ledger.state_store.store import StateStore


def _plant(store: StateStore, name: str = "g999_active", rows: int = 7) -> None:
    """A retired group's table with ``rows`` rows, listed in ``dead_tables``."""
    with store._lock:
        store._db.execute("BEGIN IMMEDIATE")
        store._db.execute(f"CREATE TABLE {name} (k INTEGER PRIMARY KEY, v BLOB)")
        store._db.executemany(
            f"INSERT INTO {name} VALUES (?, ?)", ((i, b"x") for i in range(rows))
        )
        store._db.execute("INSERT INTO dead_tables VALUES (?)", (name,))
        store._db.execute("COMMIT")


def _rows(store: StateStore, name: str = "g999_active") -> int | None:
    with store._lock:
        exists = store._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
        if exists is None:
            return None
        return int(store._db.execute(f"SELECT count(*) FROM {name}").fetchone()[0])


def _wait(cond: object, timeout: float = 10.0) -> None:
    end = time.monotonic() + timeout
    while not cond():  # type: ignore[operator]
        if time.monotonic() > end:
            raise AssertionError("timed out")
        time.sleep(0.01)


def test_without_a_loop_a_flush_reaps_a_budget_of_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No maintenance loop attached: the flush reaps, ``REAP_ROWS`` rows at a time."""
    monkeypatch.setattr(store_mod, "REAP_ROWS", 3)
    with StateStore.open(tmp_path) as store:
        _plant(store)
        store.flush([], label=b"v0")
        assert _rows(store) == 4
        store.flush([], label=b"v0")
        assert _rows(store) == 1
        store.flush([], label=b"v0")  # at most the budget left: the table goes
        assert _rows(store) is None and store.dead_tables() == []


def test_with_a_loop_the_reap_is_the_loops_never_the_flushs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While ``run_maintenance`` runs, a flush leaves the retired rows and the loop reaps them."""
    monkeypatch.setattr(store_mod, "REAP_ROWS", 2)
    with StateStore.open(tmp_path) as store:
        reapers: list[str] = []
        real = store._reap

        def reap(budget: int) -> int:
            reapers.append(threading.current_thread().name)
            return real(budget)

        monkeypatch.setattr(store, "_reap", reap)
        loop = threading.Thread(target=store.run_maintenance, name="maintenance")
        loop.start()
        try:
            _wait(lambda: bool(store._maint_drivers))
            _plant(store)
            store.flush([], label=b"v0")  # wakes the loop (no group retired: the loop polls)
            _wait(lambda: not store.dead_tables())
            assert _rows(store) is None
            assert reapers and set(reapers) == {"maintenance"}
        finally:
            store.stop_maintenance()
            loop.join(10)
        assert not loop.is_alive() and not store._maint_drivers
        # the loop is gone: the flush reaps again
        _plant(store, "g998_active", rows=3)
        store.flush([], label=b"v0")
        assert _rows(store, "g998_active") == 1
        assert reapers[-1] == threading.current_thread().name


def test_a_failed_reap_step_rolls_back_and_the_store_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An exception inside the step (after some rows are deleted) rolls them back."""
    with StateStore.open(tmp_path) as store:
        _plant(store)
        real = store._reap

        def boom(budget: int) -> int:
            real(2)
            raise KeyboardInterrupt  # an asynchronous exception's stand-in

        monkeypatch.setattr(store, "_reap", boom)
        with pytest.raises(KeyboardInterrupt):
            store.reap_step()
        assert not store._db.in_transaction
        assert _rows(store) == 7 and store.dead_tables() == ["g999_active"]
        monkeypatch.setattr(store, "_reap", real)
        assert store.reap_step(budget=100) is True
        assert _rows(store) is None
        store.flush([], label=b"v0")  # the writer is free


def test_a_reap_step_with_nothing_retired_or_a_closed_store_is_done(tmp_path: Path) -> None:
    store = StateStore.open(tmp_path)
    assert store.reap_step() is True
    _plant(store)
    assert store.reap_step(budget=3) is False  # rows are left
    assert _rows(store) == 4
    store.close()
    assert store.reap_step() is True
