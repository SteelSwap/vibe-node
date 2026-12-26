"""M7.8.16c (VNODE-613): ``open_with_maintenance``, the store and its maintenance loop in one registry.

The loop's behaviour under cancellation, stops, two drivers, the wrong order and
SIGKILL is covered by #208's store tests (test_state_store_cancellation.py,
test_state_store_driver_review.py). These tests cover what the helper adds:

* the store is allocated and one linked loop labelled ``ledgerdb-maintenance`` is
  forked. The loop folds a backlog once its reader ends, and leaving the registry
  ends the loop before ``store.close`` runs;
* a failing ``StateStore.open`` forks nothing and leaves nothing to release;
* an error inside a maintenance step reaches the registry's owner as
  ``ExceptionInLinkedThread``, as ``forkLinkedThread`` does in Haskell
  (``launchBgTasks``, ChainDB/Impl/Background.hs:107-115 at 88ae3dbc), and the store is still
  closed at its last commit.
"""

from __future__ import annotations

import random
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store import store as store_mod
from vibe.cardano.ledger.state_store.driver import (
    MAINTENANCE_THREAD_LABEL,
    open_with_maintenance,
)
from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE
from vibe.core.resource_registry import (
    AsyncCancelled,
    ExceptionInLinkedThread,
    with_registry,
)

from .test_state_store_cancellation import _backlog, _seed_map
from .test_state_store_maintenance import _tip, _wait_for


def _reopened_contents(state_dir: Path) -> dict[Any, Any]:
    with StateStore.open(state_dir) as reopened:
        assert reopened._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return dict(reopened.anchor_map(INSTANT_STAKE).items())


def test_the_helper_forks_one_linked_loop_that_ends_before_the_store_closes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(613)
    loop_done_at_close: list[bool] = []
    real_close = StateStore.close
    threads: list[Any] = []

    def close(self: StateStore) -> None:
        loop_done_at_close.append(threads[0]._done.is_set())
        real_close(self)

    monkeypatch.setattr(StateStore, "close", close)
    with with_registry() as rr:
        _key, store, th = open_with_maintenance(rr, tmp_path)
        threads.append(th)
        assert th.thread_label == MAINTENANCE_THREAD_LABEL
        assert [t.thread_label for t in rr._release_threads.values()] == [  # type: ignore[attr-defined]
            MAINTENANCE_THREAD_LABEL
        ]
        m = _seed_map(store, rng)
        _groups, scan = _backlog(store, rng, 2_000)
        m = _tip(store, m, rng, b"tip-0")
        sum(1 for _ in scan)  # the reader ends: the loop, not a tip flush, folds the backlog
        _wait_for(lambda: not store.maintenance_pending, "the loop never folded the backlog")
        expected = dict(m.items())
    assert loop_done_at_close == [True]
    with pytest.raises(AsyncCancelled):
        th.wait_thread()
    assert _reopened_contents(tmp_path) == expected


def test_a_failing_open_forks_nothing_and_leaves_nothing_to_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(cls: type[StateStore], state_dir: Any, **_kw: Any) -> StateStore:
        raise OSError("no space left on device")

    monkeypatch.setattr(StateStore, "open", classmethod(refuse))
    with with_registry() as rr:
        with pytest.raises(OSError, match="no space left"):
            open_with_maintenance(rr, tmp_path)
        assert not rr._release_threads  # type: ignore[attr-defined]
        assert not rr._resources  # type: ignore[attr-defined]


def test_an_error_in_a_maintenance_step_takes_the_owner_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rng = random.Random(1613)
    real = store_mod._wal_checkpoint
    armed = threading.Event()  # set once the expected state is committed
    failed = threading.Event()

    def fail_once_in_the_loop(db: sqlite3.Connection, mode: str) -> tuple[int, int, int]:
        in_the_loop = threading.current_thread().name == MAINTENANCE_THREAD_LABEL
        if in_the_loop and armed.is_set() and not failed.is_set():
            failed.set()
            raise sqlite3.OperationalError("disk I/O error")
        return real(db, mode)

    monkeypatch.setattr(store_mod, "_wal_checkpoint", fail_once_in_the_loop)
    with pytest.raises(ExceptionInLinkedThread) as info:
        with with_registry() as rr:
            _key, store, _th = open_with_maintenance(rr, tmp_path)
            m = _seed_map(store, rng)
            _groups, scan = _backlog(store, rng, 2_000)
            expected = dict(_tip(store, m, rng, b"tip-0").items())
            # The loop may already step (and retry) while the reader pins the WAL. Fail
            # only a step taken after the expected state is committed.
            armed.set()
            sum(1 for _ in scan)  # the reader ends: the loop steps and fails
            time.sleep(5)  # the failure is delivered here
    assert failed.is_set()
    assert info.value.label == MAINTENANCE_THREAD_LABEL
    assert isinstance(info.value.exception, sqlite3.OperationalError)
    assert _reopened_contents(tmp_path) == expected
