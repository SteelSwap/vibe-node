"""``MaskedCondition``: the masked condition variable of M7.7.12f core-C (D3 (a), Elder 2026-12-30).

Haskell: a lock taken with ``withMVar`` (GHC base ``mask``: acquire and
release masked, an acquire that blocks interruptible) and a wait that, like a
blocking STM ``retry`` under ``mask``, is interruptible: a ``throwTo`` ends
it. The helper serves the ``RAWLock`` internals (in-tree
``Ouroboros/Consensus/Util/MonadSTM/RAWLock.hs:185-198`` at the parent of
vendored ouroboros-consensus ``9913ef54b``) and the timer thread; the sites
where Haskell has a ``TVar`` wait with STM ``retry`` instead.

Each test is P1-shaped where it can be (survey pattern: a blocked acquire
with a throw pending), uses the real class, and ends within about a second.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from vibe.core import resource_registry as rr
from vibe.core.resource_registry import AsyncCancelled, MaskedCondition, masked

pytestmark = pytest.mark.unit


def _in_thread(fn: Any) -> tuple[threading.Thread, dict[str, Any]]:
    box: dict[str, Any] = {}

    def run() -> None:
        box["ident"] = threading.get_ident()
        try:
            box["result"] = fn()
        except BaseException as exc:  # noqa: BLE001 - recorded for the test
            box["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 2
    while "ident" not in box and time.monotonic() < deadline:
        time.sleep(0.001)
    return thread, box


def _free_within(cond: MaskedCondition, bound: float) -> bool:
    took = threading.Event()

    def take() -> None:
        with cond:
            took.set()

    threading.Thread(target=take, daemon=True).start()
    return took.wait(bound)


def test_wait_returns_on_notify_and_on_timeout() -> None:
    """``Condition`` semantics: ``True`` when notified, ``False`` when the timeout passes."""
    cond = MaskedCondition()
    flag: list[bool] = []

    def waiter() -> bool:
        with cond:
            return bool(cond.wait_for(lambda: flag, 2.0))

    thread, box = _in_thread(waiter)
    time.sleep(0.02)
    with cond:
        flag.append(True)
        cond.notify_all()
    thread.join(2)
    assert box.get("result") is True
    with cond:
        t0 = time.monotonic()
        assert cond.wait(0.05) is False
        assert time.monotonic() - t0 >= 0.04
    assert not cond.locked()


def test_a_blocked_acquire_thrown_to_leaves_the_lock_free() -> None:
    """P1 on ``with cond:``: the acquire is masked and interruptible (``withMVar``'s ``takeMVar``)."""
    cond = MaskedCondition()
    release = threading.Event()
    holding = threading.Event()

    def hold() -> None:
        with cond:
            holding.set()
            release.wait(5)

    threading.Thread(target=hold, daemon=True).start()
    assert holding.wait(2)

    def blocked() -> None:
        with cond:
            pass

    thread, box = _in_thread(blocked)
    time.sleep(0.05)
    rr._throw_to(box["ident"], AsyncCancelled())
    time.sleep(0.02)
    release.set()
    thread.join(2)
    assert isinstance(box.get("error"), AsyncCancelled)
    assert _free_within(cond, 1.0)


def test_an_interruptible_wait_raises_a_throw_with_the_lock_back_and_frees_it() -> None:
    """A throw ends the wait (GHC: a blocking ``retry`` under ``mask`` is interruptible).

    The lock is held again when the exception leaves ``wait``, and the
    ``with`` statement's C release frees it.
    """
    cond = MaskedCondition()
    seen: dict[str, Any] = {}

    def waiter() -> None:
        with cond:
            try:
                while True:  # nothing notifies: only the throw ends it (wake-ups may be spurious)
                    cond.wait()
            finally:
                seen["held_after"] = cond.owned() if cond._reentrant else cond.locked()

    thread, box = _in_thread(waiter)
    time.sleep(0.05)
    t0 = time.monotonic()
    rr._throw_to(box["ident"], AsyncCancelled())
    thread.join(2)
    assert isinstance(box.get("error"), AsyncCancelled)
    assert time.monotonic() - t0 < 0.5  # within a poll slice or so
    assert seen["held_after"] is True
    assert _free_within(cond, 1.0)


def test_an_uninterruptible_wait_keeps_the_throw_until_the_mask_ends() -> None:
    """``interruptible=False`` under ``masked()``: the throw arrives when the mask ends."""
    cond = MaskedCondition()
    order: list[str] = []

    def waiter() -> None:
        with masked():
            with cond.masked():
                cond.wait(0.3, interruptible=False)
                order.append("wait-ended")
            order.append("mask-still-on")
        order.append("unreachable")

    thread, box = _in_thread(waiter)
    time.sleep(0.05)
    rr._throw_to(box["ident"], AsyncCancelled())
    thread.join(2)
    assert order == ["wait-ended", "mask-still-on"]
    assert isinstance(box.get("error"), AsyncCancelled)
    assert _free_within(cond, 1.0)


def test_a_reentrant_condition_waits_with_its_recursion() -> None:
    """``reentrant=True`` wraps an ``RLock``: a wait at depth 2 gives the lock up fully and takes it back."""
    cond = MaskedCondition(reentrant=True)
    flag: list[bool] = []

    def waiter() -> int:
        with cond, cond:
            cond.wait_for(lambda: flag, 2.0)
            return cond.held()

    thread, box = _in_thread(waiter)
    time.sleep(0.05)
    with cond:  # free: the waiter gave up both holds while waiting
        flag.append(True)
        cond.notify()
    thread.join(2)
    assert box.get("result") == 2


def test_a_notify_racing_the_end_of_a_wait_slice_is_not_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A notify that lands as an interruptible wait's slice ends still wakes the waiter.

    Haskell: a blocking STM ``retry`` wakes on every write to a ``TVar`` it
    read, so a waiter can never miss the write it waits for. CPython hands
    such a notify to the timed-out waiter that is still listed; a wait that
    then waited a further slice lost it until its own deadline. Slices of
    1 ms make the race happen in most of the 200 seeded rounds.
    """
    import random

    monkeypatch.setattr(rr, "_ACQUIRE_POLL_S", 0.001)
    rng = random.Random(20261230)
    cond = MaskedCondition()
    rounds = 200
    ready = threading.Semaphore(0)
    state = {"posted": 0, "seen": 0}

    def waiter() -> int:
        slow = 0
        for i in range(1, rounds + 1):
            with cond:
                ready.release()
                t0 = time.monotonic()
                cond.wait_for(lambda i=i: state["posted"] >= i, 1.0)
                if time.monotonic() - t0 > 0.5:
                    slow += 1
                state["seen"] = i
        return slow

    thread, box = _in_thread(waiter)
    for _ in range(rounds):
        assert ready.acquire(timeout=5)
        time.sleep(rng.uniform(0, 0.002))
        with cond:
            state["posted"] += 1
            cond.notify()
    thread.join(10)
    assert state["seen"] == rounds
    assert box.get("result") == 0, f"{box.get('result')} of {rounds} wake-ups were lost"
