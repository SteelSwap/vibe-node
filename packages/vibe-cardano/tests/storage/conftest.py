"""Fixtures shared by the storage tests."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from vibe.cardano.storage.ledger_db.v2 import locks


@pytest.fixture(autouse=True)
def _no_lock_level_left_held() -> Iterator[None]:
    """Each test starts with no LedgerDB lock level held on the main thread.

    The levels a thread holds live in a thread-local, and pytest runs every
    test on one thread. A registry cancel cannot leave a level held (the
    sections are masked), but pytest-timeout raises from a signal handler,
    which no mask defers: a test it stops inside a section would leave the
    level held for every later test on the worker, each then failing with
    ``LockOrderViolation``. The fixture clears it after each test and
    reports it as an error of the test that left it.
    """
    yield
    left = locks.held_levels()
    locks._held.stack = []
    assert left == (), f"the test left LedgerDB lock levels held: {[lv.name for lv in left]}"
