"""The ``finish`` wait of ``chain_db_sigkill_child.py``: copy and GC done before the close.

:func:`wait_for_copy_and_gc` on fake tips, GC events and copy-runner states with a fake
clock: it returns at once when the copy and its GC are done, waits for events that arrive
later, accepts a tip no GC was scheduled for only once the copy runner is parked and no GC
is pending, and on a timeout names the condition that was unmet with its values.
:func:`thread_waits_in` on real threads. :class:`GcLog` records the slots of the ChainDB's
``TraceGCEvent`` after the node's tracer ran.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from .chain_db_sigkill_child import GcLog, thread_waits_in, wait_for_copy_and_gc

ORIGIN = "origin"


def _slot(pt: object) -> int | None:
    return None if pt == ORIGIN else pt[0]  # type: ignore[index]


class _Clock:
    """A fake monotonic clock; ``sleep`` advances it and runs the step due at that time."""

    def __init__(self, steps: dict[float, Callable[[], None]] | None = None) -> None:
        self.now = 0.0
        self.steps = dict(steps or {})
        self.sleeps = 0

    def clock(self) -> float:
        return self.now

    def sleep(self, d: float) -> None:
        self.sleeps += 1
        self.now = round(self.now + d, 6)
        for at in sorted(t for t in self.steps if t <= self.now):
            self.steps.pop(at)()


def _wait(
    tip: list, anchor: list, log: GcLog, clk: _Clock, parked: list | None = None, **kw: float
) -> str | None:
    state = [False] if parked is None else parked
    return wait_for_copy_and_gc(
        lambda: tip[0],
        lambda: anchor[0],
        _slot,
        log,
        lambda: state[0],
        clock=clk.clock,
        sleep=clk.sleep,
        **kw,
    )


def _log(scheduled: list[int], performed: list[int]) -> GcLog:
    log = GcLog()
    log.scheduled[:] = scheduled
    log.performed[:] = performed
    return log


def test_done_when_copied_and_collected() -> None:
    clk = _Clock()
    assert _wait([(90, "h")], [(90, "h")], _log([80, 90], [80, 90]), clk) is None
    assert clk.sleeps == 0


def test_done_at_origin_without_any_gc() -> None:
    clk = _Clock()
    assert _wait([ORIGIN], [ORIGIN], _log([], []), clk) is None
    assert clk.sleeps == 0


def test_waits_for_the_copy_then_the_gc() -> None:
    tip, anchor = [(80, "a")], [(90, "h")]
    log = _log([80], [80])

    def copied() -> None:
        tip[0] = (90, "h")
        log.scheduled.append(90)

    clk = _Clock({0.05: copied, 0.1: lambda: log.performed.append(90)})
    assert _wait(tip, anchor, log, clk) is None
    assert 0.1 <= clk.now < 0.11  # done at the PerformedGC


def test_a_tip_no_gc_was_scheduled_for_is_done_once_the_copy_runner_is_parked() -> None:
    """The snapshot runner copied the last blocks: no GC for the tip slot will come."""
    parked = [False]
    clk = _Clock({0.05: lambda: parked.__setitem__(0, True)})
    assert _wait([(95, "h")], [(95, "h")], _log([80, 90], [80, 90]), clk, parked) is None
    assert 0.05 <= clk.now < 0.06


def test_a_copy_runner_still_in_its_round_is_waited_for() -> None:
    """Woken during the snapshot runner's copy, the copy runner copies nothing and
    schedules the GC for the tip: the wait takes that GC, however late it comes.
    """
    log = _log([80, 90], [80, 90])
    clk = _Clock({5.0: lambda: log.scheduled.append(95), 5.5: lambda: log.performed.append(95)})
    assert _wait([(95, "h")], [(95, "h")], log, clk, [False]) is None
    assert 5.5 <= clk.now < 5.51


def test_not_parked_times_out_and_says_so() -> None:
    clk = _Clock()
    unmet = _wait([(95, "h")], [(95, "h")], _log([80, 90], [80, 90]), clk, [False], timeout=1.0)
    assert unmet is not None
    assert "PerformedGC slot 90 is below the ImmutableDB tip slot 95" in unmet
    assert "copy runner parked: False" in unmet


def test_the_copy_runner_is_asked_only_once_the_copy_is_done() -> None:
    asked: list[float] = []
    clk = _Clock()

    def parked() -> bool:
        asked.append(clk.now)
        return True

    unmet = wait_for_copy_and_gc(
        lambda: (80, "a"),
        lambda: (95, "h"),
        _slot,
        _log([80], [80]),
        parked,
        timeout=0.1,
        clock=clk.clock,
        sleep=clk.sleep,
    )
    assert unmet is not None and asked == []


def test_a_pending_gc_is_never_taken_for_done() -> None:
    clk = _Clock()
    unmet = _wait([(95, "h")], [(95, "h")], _log([80, 90], [80]), clk, [True], timeout=1.0)
    assert unmet is not None
    assert "PerformedGC slot 80 is below the ImmutableDB tip slot 95" in unmet
    assert "last ScheduledGC slot 90" in unmet
    assert "copy runner parked: True" in unmet
    assert "anchor" not in unmet
    assert clk.now >= 1.0


def test_timeout_names_the_copy_with_both_points() -> None:
    clk = _Clock()
    unmet = _wait([(80, "a")], [(95, "h")], _log([80], [80]), clk, timeout=1.0)
    assert unmet is not None
    assert "ImmutableDB tip (80, 'a') is not the current chain's anchor (95, 'h')" in unmet
    assert "PerformedGC" not in unmet  # the GC for the ImmutableDB tip's slot did run


def test_timeout_names_both_conditions() -> None:
    clk = _Clock()
    unmet = _wait([(80, "a")], [(95, "h")], _log([70], [60]), clk, timeout=1.0)
    assert unmet is not None
    assert unmet.startswith("copy and GC not done within 1.0 s: ")
    assert "is not the current chain's anchor" in unmet
    assert "PerformedGC slot 60 is below the ImmutableDB tip slot 80" in unmet


def _waits(cond: threading.Condition, stop: threading.Event) -> None:
    with cond:
        while not stop.is_set():
            cond.wait(timeout=0.05)


def _spins(stop: threading.Event) -> None:
    while not stop.is_set():
        time.sleep(0.001)


def test_thread_waits_in_sees_only_a_condition_wait_of_the_caller() -> None:
    cond, stop = threading.Condition(), threading.Event()
    waiter = threading.Thread(target=_waits, args=(cond, stop), name="settle-test-waiter")
    spinner = threading.Thread(target=_spins, args=(stop,), name="settle-test-spinner")
    waiter.start()
    spinner.start()
    try:
        deadline = time.monotonic() + 10
        while not thread_waits_in("settle-test-waiter", _waits.__code__):
            assert time.monotonic() < deadline, "the waiter never seen in Condition.wait"
            time.sleep(0.01)
        assert not thread_waits_in("settle-test-waiter", _spins.__code__)
        assert not thread_waits_in("settle-test-spinner", _spins.__code__)
        assert not thread_waits_in("no-such-thread", _waits.__code__)
    finally:
        stop.set()
        waiter.join()
        spinner.join()
    assert not thread_waits_in("settle-test-waiter", _waits.__code__)


def test_gc_log_records_after_the_inner_tracer() -> None:
    from vibe.cardano.storage.chain_db.types import (
        PerformedGC,
        ScheduledGC,
        TraceCopyToImmutableDBEvent,
        TraceGCEvent,
    )

    log = GcLog()
    seen: list[tuple[object, int, int]] = []
    trace = log.tracer(lambda ev: seen.append((ev, len(log.scheduled), len(log.performed))))
    events = [
        TraceGCEvent(ScheduledGC(90, 123)),
        TraceCopyToImmutableDBEvent(None),  # type: ignore[arg-type]
        TraceGCEvent(PerformedGC(90)),
    ]
    for ev in events:
        trace(ev)
    assert [ev for ev, _, _ in seen] == events
    # The inner tracer ran before each event was recorded.
    assert [(s, p) for _, s, p in seen] == [(0, 0), (1, 0), (1, 0)]
    assert log.scheduled == [90] and log.performed == [90]
