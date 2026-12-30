"""The injectable clock (``vibe.core.timer``) and its simulated driver (``vibe.core.sim_clock``), M7.2.14.

Expectations come from the io-classes semantics the Haskell code relies on,
under ``IO`` and under io-sim's ``IOSim`` (``instance IOLike (IOSim s)``,
ouroboros-consensus ``unstable-consensus-testlib/Test/Util/Orphans/IOLike.hs:9``):

* ``registerDelay d`` gives a ``TVar`` that is ``False`` until ``d`` has
  passed and ``True`` from then on; ``d <= 0`` is ``True`` at once.
* ``threadDelay d`` blocks the thread for ``d``.
* ``timeout d (atomically stm)`` is ``Nothing`` once ``d`` has passed,
  ``Just`` the result if the transaction commits first.
* Under IOSim, time moves only when every thread is blocked, to the next
  timer; timers fire at their deadline exactly; ``runSim`` fails with a
  deadlock when every thread is blocked and no timer is pending.
* ``atomicallyWithMonotonicTime f = atomically . f =<< getMonotonicTime``
  (ouroboros-consensus ``Ouroboros/Consensus/Util/LeakyBucket.hs:430-438``).

These are semantics tests of a test driver, not Haskell evidence: the clock's
Haskell evidence is the Genesis replays that run under it (M7.3.19b, M7.7.14a).
"""

from __future__ import annotations

import threading
import time
from fractions import Fraction

import pytest

from vibe.core import stm, timer
from vibe.core.sim_clock import (
    SimClock,
    SimDeadlock,
    SimStuck,
    SimThreadFailed,
    seconds_to_ns,
)
from vibe.core.stm import BLOCKING, TMVar, TVar, atomically, check, put_tmvar, read_tmvar
from vibe.core.timer import (
    REAL_CLOCK,
    atomically_with_monotonic_time,
    get_current_time_ns,
    get_monotonic_time_ns,
    register_delay,
    thread_delay,
    timeout,
)

S = 1_000_000_000


def _wait_true(var: TVar) -> None:
    atomically(lambda tx: check(tx.read(var)), max_retries=BLOCKING)


# --- The default clock is the real one, unchanged --------------------------------------------


def test_default_clock_is_real_and_no_observer_is_installed() -> None:
    assert stm._retry_observer is None
    v = register_delay(0.01)
    assert isinstance(v, timer._DelayVar)  # the real timer thread's TVar, as before M7.2.14
    assert v.value is False
    _wait_true(v)
    assert register_delay(0).value is True
    assert register_delay(-1, REAL_CLOCK).value is True


def test_real_clock_reads_the_os_clocks() -> None:
    a = time.monotonic_ns()
    m = get_monotonic_time_ns()
    b = time.monotonic_ns()
    assert a <= m <= b
    w = get_current_time_ns(REAL_CLOCK)
    assert abs(w - time.time_ns()) < 5 * S
    start = time.monotonic()
    thread_delay(0.02)
    thread_delay(0)
    thread_delay(-3)
    assert time.monotonic() - start >= 0.02


def test_real_timeout_unchanged() -> None:
    empty = TMVar()
    start = time.monotonic()
    assert timeout(0.05, lambda tx: read_tmvar(tx, empty)) is None
    assert time.monotonic() - start >= 0.05
    full = TMVar(7)
    assert timeout(5, lambda tx: read_tmvar(tx, full)) == 7
    assert timeout(0, lambda tx: read_tmvar(tx, full)) is None


def test_real_thread_delay_of_max_bound_does_not_overflow(monkeypatch: pytest.MonkeyPatch) -> None:
    """``threadDelay maxBound`` (the GSM with no age limit, ``Node/GSM.hs:354``) sleeps in chunks.

    A single ``time.sleep`` of ``maxBound`` microseconds raises ``OverflowError``.
    """
    slept: list[float] = []

    class _Stop(Exception):
        pass

    def fake_sleep(s: float) -> None:
        slept.append(s)
        if len(slept) == 3:
            raise _Stop

    monkeypatch.setattr(timer.time, "sleep", fake_sleep)
    with pytest.raises(_Stop):
        REAL_CLOCK.thread_delay(Fraction(2**63 - 1, 10**6))
    assert slept == [86_400.0, 86_400.0, 86_400.0]
    slept.clear()
    REAL_CLOCK.thread_delay(Fraction(3, 2))
    REAL_CLOCK.thread_delay(0)
    REAL_CLOCK.thread_delay(-1)
    assert slept == [1.5]


def test_atomically_with_monotonic_time_reads_the_time_once_before_the_transaction() -> None:
    v = TVar(0)
    seen: list[int] = []

    def f(tx: stm.Transaction, now: int) -> int:
        seen.append(now)
        tx.write(v, now)
        return now

    now = atomically_with_monotonic_time(f)
    assert v.value == now == seen[0]


# --- SimClock: timers fire at their deadline, time moves only when told -----------------------


def test_register_delay_fires_exactly_at_its_deadline() -> None:
    with SimClock() as sim:
        fired_at: list[int] = []

        def body() -> None:
            v = register_delay(1, sim)
            _wait_true(v)
            fired_at.append(sim.monotonic_ns())

        t = sim.fork(body, "waiter")
        sim.advance(Fraction(999, 1000))
        assert not t.done and fired_at == []
        sim.advance(Fraction(1, 1000))
        sim.run_until_quiescent()
        assert t.done and fired_at == [1 * S]
        assert sim.monotonic_ns() == 1 * S


def test_thread_delay_blocks_until_the_simulated_deadline() -> None:
    with SimClock() as sim:
        woke: list[int] = []

        def body() -> None:
            thread_delay(5, sim)
            woke.append(sim.monotonic_ns())

        t = sim.fork(body, "sleeper")
        sim.advance(Fraction(49, 10))
        assert not t.done
        sim.advance(Fraction(1, 10))
        sim.run_until_quiescent()
        assert woke == [5 * S] and t.done


def test_timers_fire_in_deadline_order_each_at_its_own_time() -> None:
    with SimClock() as sim:
        log: list[tuple[str, int]] = []

        def sleeper(name: str, d: float) -> None:
            thread_delay(d, sim)
            log.append((name, sim.monotonic_ns()))

        for name, d in (("c", 3.0), ("a", 1.0), ("b", 2.0)):
            sim.fork(lambda n=name, dd=d: sleeper(n, dd), name)
        sim.advance(10)
        assert log == [("a", 1 * S), ("b", 2 * S), ("c", 3 * S)]
        assert sim.monotonic_ns() == 10 * S


def test_timeout_under_the_sim_clock() -> None:
    with SimClock() as sim:
        empty = TMVar()
        results: list[object] = []

        def expires() -> None:
            results.append((timeout(2, lambda tx: read_tmvar(tx, empty), sim), sim.monotonic_ns()))

        sim.fork(expires, "expires")
        sim.advance(5)
        assert results == [(None, 2 * S)]

        later = TMVar()
        got: list[object] = []

        def answered() -> None:
            got.append((timeout(2, lambda tx: read_tmvar(tx, later), sim), sim.monotonic_ns()))

        sim.fork(answered, "answered")
        sim.advance(1)  # now 6 s; the timeout is due at 7 s
        atomically(lambda tx: put_tmvar(tx, later, "x"))
        sim.run_until_quiescent()
        assert got == [("x", 6 * S)]


def test_run_advances_like_run_sim_and_takes_little_real_time() -> None:
    with SimClock() as sim:

        def main() -> int:
            total = 0
            for _ in range(200):
                thread_delay(60, sim)
                total += 1
            return total

        start = time.monotonic()
        assert sim.run(main) == 200
        assert sim.monotonic_ns() == 200 * 60 * S  # 200 simulated minutes
        assert time.monotonic() - start < 20


def test_run_reports_a_deadlock() -> None:
    with SimClock() as sim:
        never = TVar(False)
        with pytest.raises(SimDeadlock):
            sim.run(lambda: atomically(lambda tx: check(tx.read(never)), max_retries=BLOCKING))


def test_a_thread_that_does_not_block_on_the_clock_is_reported() -> None:
    with SimClock(quiescence_timeout=0.3) as sim:
        stop = threading.Event()
        sim.fork(lambda: stop.wait(10), "real-wait")
        with pytest.raises(SimStuck):
            sim.run_until_quiescent()
        stop.set()


def test_close_kills_sleepers_and_retry_waiters() -> None:
    sim = SimClock()
    with sim:
        never = TVar(False)
        a = sim.fork(lambda: thread_delay(1000, sim), "sleeper")
        b = sim.fork(
            lambda: atomically(lambda tx: check(tx.read(never)), max_retries=BLOCKING), "waiter"
        )
        sim.run_until_quiescent()
    assert a.done and a.killed
    assert b.done and b.killed
    assert stm._retry_observer is None


def test_an_uncollected_thread_failure_is_reported_at_close() -> None:
    sim = SimClock()
    with pytest.raises(SimThreadFailed, match="boom"):
        with sim:

            def fail() -> None:
                raise ValueError("boom")

            sim.fork(fail, "failing")
            sim.run_until_quiescent()


def test_a_collected_failure_is_not_reported() -> None:
    with SimClock() as sim:
        t = sim.fork(lambda: 1 / 0, "div")
        sim.run_until_quiescent()
        assert isinstance(t.exception, ZeroDivisionError)


def test_wall_clock_and_monotonic_move_together() -> None:
    with SimClock(start_wall_ns=1_700_000_000 * S) as sim:
        sim.advance(Fraction(3, 2))
        assert sim.monotonic_ns() == 1_500_000_000
        assert get_current_time_ns(sim) == 1_700_000_000 * S + 1_500_000_000
        assert sim.now == Fraction(3, 2)


def test_atomically_with_monotonic_time_reads_the_sim_time() -> None:
    with SimClock() as sim:
        sim.advance(7)
        assert atomically_with_monotonic_time(lambda tx, now: now, sim) == 7 * S


def test_durations_are_exact_nanoseconds() -> None:
    assert seconds_to_ns(1) == S
    assert seconds_to_ns(Fraction(1, 3)) == 333_333_333
    assert seconds_to_ns(0.1) == 100_000_000
    with SimClock() as sim:
        v = register_delay(Fraction(1, 3), sim)
        assert sim.next_timer_ns() == 333_333_333
        sim.advance(Fraction(1, 3))
        assert v.value is True


def test_non_positive_delays() -> None:
    with SimClock() as sim:
        assert register_delay(0, sim).value is True
        assert register_delay(-1, sim).value is True
        assert sim.next_timer_ns() is None
        assert sim.run(lambda: thread_delay(0, sim)) is None
        assert sim.monotonic_ns() == 0


def test_thread_delay_from_an_untracked_thread_is_refused() -> None:
    with SimClock() as sim:
        with pytest.raises(RuntimeError, match="does not track"):
            sim.thread_delay(1)


def test_only_one_sim_clock_at_a_time() -> None:
    with SimClock():
        with pytest.raises(RuntimeError, match="already active"):
            SimClock().start()
    assert stm._retry_observer is None


def test_advance_to_refuses_the_past() -> None:
    with SimClock() as sim:
        sim.advance(2)
        with pytest.raises(ValueError):
            sim.advance_to(1)
        sim.advance_to(5)
        assert sim.now == 5


def test_a_commit_by_the_driver_wakes_a_retry_waiter_before_quiescence() -> None:
    """A tracked thread blocked in ``retry`` is runnable again as soon as a commit can wake it."""
    with SimClock() as sim:
        flag = TVar(0)
        seen: list[int] = []

        def body() -> None:
            for want in (1, 2, 3):
                atomically(lambda tx, w=want: check(tx.read(flag) >= w), max_retries=BLOCKING)
                seen.append(want)

        sim.fork(body, "waiter")
        for n in (1, 2, 3):
            atomically(lambda tx, n=n: tx.write(flag, n))
            sim.run_until_quiescent()
            assert seen == list(range(1, n + 1))
