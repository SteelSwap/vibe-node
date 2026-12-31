"""The ``finish`` wait of ``chain_db_sigkill_child.py``: copy and GC done before the close.

:func:`wait_for_copy_and_gc` on fake tips and GC events with a fake clock: it returns
at once when the copy and its GC are done, waits for events that arrive later, accepts
a tip no GC was scheduled for only after the state held still, and on a timeout names
the condition that was unmet with both values. :class:`GcLog` records the slots of the
ChainDB's ``TraceGCEvent`` after the node's tracer ran.
"""

from __future__ import annotations

from collections.abc import Callable

from .chain_db_sigkill_child import GcLog, wait_for_copy_and_gc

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


def _wait(tip: list, anchor: list, log: GcLog, clk: _Clock, **kw: float) -> str | None:
    return wait_for_copy_and_gc(
        lambda: tip[0],
        lambda: anchor[0],
        _slot,
        log,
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
    assert _wait(tip, anchor, log, clk, stable=0.2) is None
    assert 0.1 <= clk.now < 0.2  # done at the PerformedGC, not after the stable period


def test_a_tip_no_gc_was_scheduled_for_is_done_once_stable() -> None:
    """The snapshot runner copied the last blocks: no GC for the tip slot will come."""
    clk = _Clock()
    assert _wait([(95, "h")], [(95, "h")], _log([80, 90], [80, 90]), clk, stable=0.2) is None
    assert 0.2 <= clk.now < 0.25


def test_a_pending_gc_is_never_taken_for_done() -> None:
    clk = _Clock()
    unmet = _wait([(95, "h")], [(95, "h")], _log([80, 90], [80]), clk, timeout=1.0)
    assert unmet is not None
    assert "PerformedGC slot 80 is below the ImmutableDB tip slot 95" in unmet
    assert "last ScheduledGC slot 90" in unmet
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
