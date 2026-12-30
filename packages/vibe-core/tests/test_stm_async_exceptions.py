"""``atomically`` against ``throwTo``: an asynchronous exception never leaves an STM lock held.

GHC base: an asynchronous exception reaches a thread in ``atomically`` only
between transactions, or while it blocks in ``retry``; it never cuts a commit
in half. vibe delivers ``throwTo`` with ``PyThreadState_SetAsyncExc``
(``vibe.core.resource_registry._throw_to``), which lands at the target's next
eval-breaker point. One of those is the return of the C ``acquire`` inside
``threading.Condition.__enter__``: the commit lock is then taken, the ``with``
block never starts, and nothing releases it. Every later ``atomically`` in
the process then waits forever (the CI hang of 2026-12-30 in
``test_local_tx_submission_wiring.py``). ``atomically`` therefore runs masked,
with its ``retry`` still interruptible, as ``mask`` makes it under GHC.
"""

from __future__ import annotations

import threading
import time

import pytest

from vibe.core import stm
from vibe.core.resource_registry import AsyncCancelled, _throw_to, masked

ROUNDS = 300


def _release_leaked(*locks: threading.Lock) -> list[str]:
    """Release locks no live thread holds; name them, so the failure says which leaked."""
    leaked = []
    for name, lock in zip(("commit lock", "TVar lock"), locks, strict=True):
        if lock.locked():
            leaked.append(name)
            lock.release()
    return leaked


def test_a_throw_into_a_committing_thread_leaves_no_lock_held() -> None:
    tv = stm.TVar(0)

    def bump(tx: stm.Transaction) -> None:
        tx.write(tv, tx.read(tv) + 1)

    def worker(started: threading.Event) -> None:
        started.set()
        try:
            while True:
                stm.atomically(bump)
        except AsyncCancelled:
            pass

    for i in range(ROUNDS):
        started = threading.Event()
        t = threading.Thread(target=worker, args=(started,), daemon=True)
        t.start()
        started.wait()
        # Deterministic spread of landing points over the transaction's few microseconds.
        time.sleep((i % 25) * 0.00004)
        _throw_to(t.ident, AsyncCancelled())
        t.join(10)
        assert not t.is_alive(), f"round {i}: the worker did not end after the throw"
        leaked = _release_leaked(stm._commit_lock, tv._lock)
        assert not leaked, f"round {i}: {', '.join(leaked)} held after its only user ended"


def test_a_throw_into_a_thread_blocked_in_retry_ends_its_wait() -> None:
    """``atomically`` runs masked, and its ``retry`` stays interruptible (GHC ``mask``)."""
    gate = stm.TVar(False)
    blocked = threading.Event()
    outcome: list[BaseException] = []

    def wait_open(tx: stm.Transaction) -> None:
        blocked.set()
        stm.check(tx.read(gate))

    def worker() -> None:
        try:
            stm.atomically(wait_open, max_retries=stm.BLOCKING)
        except BaseException as e:  # noqa: BLE001 - the test records what ended the wait
            outcome.append(e)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    assert blocked.wait(5)
    time.sleep(0.05)  # in the retry wait by now
    t0 = time.monotonic()
    _throw_to(t.ident, AsyncCancelled())
    t.join(5)
    assert not t.is_alive()
    assert len(outcome) == 1 and isinstance(outcome[0], AsyncCancelled)
    assert time.monotonic() - t0 < 0.9, "the throw waited for the 1 s re-check"
    assert not stm._commit_lock.locked()


def test_a_throw_during_a_transaction_lands_after_it_commits() -> None:
    """A throw that arrives while the transaction runs is raised once it has committed.

    vibe's timing: GHC would abort an unmasked transaction instead. Both are
    outcomes GHC allows (the throw could have arrived just after the commit),
    and neither leaves half a commit.
    """
    tv = stm.TVar(0)
    inside = threading.Event()
    go = threading.Event()
    outcome: list[BaseException] = []

    def slow_bump(tx: stm.Transaction) -> None:
        v = tx.read(tv)
        inside.set()
        go.wait(5)
        tx.write(tv, v + 1)

    def worker() -> None:
        try:
            stm.atomically(slow_bump)
        except BaseException as e:  # noqa: BLE001 - the test records what ended the run
            outcome.append(e)

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    assert inside.wait(5)
    _throw_to(t.ident, AsyncCancelled())
    go.set()
    t.join(5)
    assert not t.is_alive()
    assert tv.value == 1, "the transaction committed before the throw was raised"
    assert len(outcome) == 1 and isinstance(outcome[0], AsyncCancelled)


def test_atomically_nests_in_an_outer_mask() -> None:
    """Inside ``masked()`` a transaction leaves the thread masked (the inner mask nests)."""
    tv = stm.TVar(0)
    with masked():
        stm.atomically(lambda tx: tx.write(tv, 1))
        from vibe.core import resource_registry

        assert threading.get_ident() in resource_registry._mask_depth
    assert tv.value == 1


@pytest.mark.parametrize("n", [1, 2])
def test_wake_retrying_and_set_retry_observer_leave_no_lock_held(n: int) -> None:
    for _ in range(n):
        stm.wake_retrying()
        previous = stm.set_retry_observer(None)
        stm.set_retry_observer(previous)
    assert not stm._commit_lock.locked()
