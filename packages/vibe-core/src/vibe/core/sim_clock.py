"""``SimClock``: simulated time for tests, the role io-sim's ``IOSim`` plays in the Haskell tests.

Haskell: the consensus tests run the code under test in io-sim's ``IOSim s``
(``instance IOLike (IOSim s)``, ouroboros-consensus
``unstable-consensus-testlib/Test/Util/Orphans/IOLike.hs:9``). IOSim's clock
does not move while any thread can run; when every thread is blocked it jumps
to the next timer. The GSM's own test (``Test/Consensus/GSM.hs``, consensus-test
of ouroboros-consensus-diffusion) relies on that: ``TimePasses`` is a
``threadDelay`` (GSM.hs test :488-490), and ``yieldSeveralTimes`` after each
command lets the GSM thread's transactions settle first (:978-986, Note [Why
yield after the command] :988-1021).

A :class:`SimClock` is a :class:`vibe.core.timer.Clock` whose time is a
counter of nanoseconds, together with a driver:

* :meth:`SimClock.fork` starts a *tracked* thread (a real OS thread).
* A tracked thread blocks only in :meth:`SimClock.thread_delay` or in an STM
  ``retry`` (``vibe.core.stm.atomically``, including :func:`vibe.core.timer.timeout`
  and a ``register_delay`` ``TVar`` read in a transaction). The clock learns of
  the second through ``vibe.core.stm.set_retry_observer``.
* :meth:`SimClock.run_until_quiescent` waits (in real time) until every live
  tracked thread is blocked: the "yield until nothing can run" of a test step.
* :meth:`SimClock.advance` runs until quiescent, then moves time to each due
  timer in turn, firing it (a ``registerDelay`` ``TVar`` is written ``True``,
  a ``threadDelay`` sleeper is released) and running until quiescent again,
  until the target time. :meth:`SimClock.run` does the same with no target, as
  ``runSim`` does, until a main thread returns; when everything is blocked and
  no timer is pending it raises :class:`SimDeadlock`.

What is deterministic, and what is not. Simulated time is exact and depends
only on the timers: a timeout fires at its deadline however slow the machine
is, and nothing fires early or late. The interleaving of threads that are
runnable at the same simulated instant is the operating system's, not a
fixed schedule as IOSim's (and IOSimPOR's exploration of schedules has no
counterpart). A test that depends on such an ordering must order the threads
itself, as the Haskell tests do with ``boringDur`` (GSM.hs test :1090-1120).

Limits. A tracked thread that blocks any other way (a lock held elsewhere, a
socket, ``time.sleep``, ``asyncio``) looks runnable, so
:meth:`run_until_quiescent` waits until its real-time limit and raises
:class:`SimStuck`. A transaction must not read the clock's time and retry on
it: only a ``TVar`` change wakes a ``retry``, as in Haskell, where time cannot
be read inside ``STM`` at all.

One :class:`SimClock` may be active per process at a time (the STM hook is
global); use it as a context manager.

Implementation module (no contract marker).
"""

from __future__ import annotations

import enum
import heapq
import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from types import TracebackType
from typing import Any

from vibe.core import stm
from vibe.core.stm import Transaction, TVar
from vibe.core.timer import Seconds

__all__ = [
    "SimClock",
    "SimDeadlock",
    "SimStuck",
    "SimThread",
    "SimThreadFailed",
    "SimThreadKilled",
    "seconds_to_ns",
]

_NS_PER_S = 1_000_000_000


def seconds_to_ns(seconds: Seconds) -> int:
    """A ``DiffTime`` in seconds as whole nanoseconds, rounded to the nearest."""
    if isinstance(seconds, int):
        return seconds * _NS_PER_S
    return round(Fraction(seconds) * _NS_PER_S)


class SimThreadKilled(BaseException):
    """Raised in a tracked thread when its :class:`SimClock` closes (io-sim kills leftover threads).

    A ``BaseException``, so the thread's own ``except Exception`` does not
    swallow it.
    """


class SimDeadlock(RuntimeError):
    """Every tracked thread is blocked and no timer is pending (IOSim's ``FailureDeadlock``)."""


class SimStuck(RuntimeError):
    """A tracked thread stayed runnable for longer than the real-time limit."""


class SimThreadFailed(RuntimeError):
    """A tracked thread ended with an exception nobody collected, reported at close."""


class _State(enum.Enum):
    RUNNING = "running"
    SLEEPING = "sleeping"
    RETRY_BLOCKED = "retry-blocked"
    DONE = "done"


@dataclass(eq=False, slots=True)
class SimThread:
    """A thread run by a :class:`SimClock` (``async`` under ``IOSim``)."""

    label: str
    _state: _State = _State.RUNNING
    _wake: threading.Event | None = None
    _thread: threading.Thread | None = None
    _result: Any = None
    _exception: BaseException | None = None
    _collected: bool = False
    _killed: bool = False

    @property
    def done(self) -> bool:
        """Whether the thread has ended (``poll`` is not ``Nothing``)."""
        return self._state is _State.DONE

    @property
    def killed(self) -> bool:
        """Whether the thread ended because the clock closed."""
        return self._killed

    @property
    def exception(self) -> BaseException | None:
        """The exception the thread ended with, if any (not :class:`SimThreadKilled`)."""
        self._collected = True
        return self._exception

    def result(self) -> Any:
        """The thread's return value; re-raises its exception (``wait``)."""
        if not self.done:
            raise RuntimeError(f"sim thread {self.label!r} has not ended")
        self._collected = True
        if self._exception is not None:
            raise self._exception
        return self._result


_SLEEPER = 0
_DELAY_VAR = 1


class SimClock:
    """Simulated monotonic and wall clocks with a "run until quiescent, then advance" driver.

    Both clocks start at 0 ns (IOSim's ``Time 0``) unless ``start_wall_ns``
    sets the wall clock's origin. ``quiescence_timeout`` is the real-time limit
    of one :meth:`run_until_quiescent`.
    """

    def __init__(self, *, start_wall_ns: int = 0, quiescence_timeout: float = 30.0) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._now_ns = 0
        self._start_wall_ns = start_wall_ns
        self._timers: list[tuple[int, int, int, Any]] = []
        self._seq = itertools.count()
        self._threads: list[SimThread] = []
        self._by_ident: dict[int, SimThread] = {}
        self._quiescence_timeout = quiescence_timeout
        self._active = False
        self._closed = False

    # -- lifecycle ----------------------------------------------------------------

    def __enter__(self) -> SimClock:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close(check=exc_type is None)

    def start(self) -> None:
        """Install the clock's STM observer; fails if another clock is active."""
        if self._closed:
            raise RuntimeError("SimClock is closed")
        previous = stm.set_retry_observer(self)
        if previous is not None and previous is not self:
            stm.set_retry_observer(previous)
            raise RuntimeError("another SimClock is already active in this process")
        self._active = True

    def close(self, *, check: bool = True) -> None:
        """Kill every tracked thread still alive, remove the STM observer, report failures.

        Sleepers are released and threads blocked in ``retry`` are woken; each
        raises :class:`SimThreadKilled` as it resumes. With ``check``, a thread
        that ended with an exception nobody read (:attr:`SimThread.exception`
        or :meth:`SimThread.result`) or that could not be stopped raises
        :class:`SimThreadFailed`.
        """
        if self._closed:
            return
        with self._cond:
            self._closed = True
            for t in self._threads:
                if t._state is _State.SLEEPING and t._wake is not None:
                    t._state = _State.RUNNING
                    t._wake.set()
            threads = list(self._threads)
        stm.wake_retrying()
        stuck = []
        for t in threads:
            if t._thread is not None:
                t._thread.join(timeout=5.0)
                if t._thread.is_alive():
                    stuck.append(t.label)
        if self._active:
            current = stm.set_retry_observer(None)
            if current is not None and current is not self:
                stm.set_retry_observer(current)
            self._active = False
        if not check:
            return
        failed = [
            f"{t.label}: {t._exception!r}"
            for t in threads
            if t._exception is not None and not t._collected
        ]
        if stuck or failed:
            raise SimThreadFailed(f"stuck threads {stuck}, uncollected failures {failed}")

    # -- the Clock protocol ---------------------------------------------------------

    def monotonic_ns(self) -> int:
        """``getMonotonicTime``: the simulated time in nanoseconds."""
        return self._now_ns

    def wall_clock_ns(self) -> int:
        """``getCurrentTime``: ``start_wall_ns`` plus the simulated time."""
        return self._start_wall_ns + self._now_ns

    def register_delay(self, seconds: Seconds) -> TVar:
        """``registerDelay``: a ``TVar`` the driver writes ``True`` when time reaches the deadline."""
        ns = seconds_to_ns(seconds)
        var = TVar(ns <= 0)
        if ns > 0:
            with self._cond:
                heapq.heappush(self._timers, (self._now_ns + ns, next(self._seq), _DELAY_VAR, var))
        return var

    def thread_delay(self, seconds: Seconds) -> None:
        """``threadDelay``: block the calling tracked thread until time reaches the deadline."""
        me = self._current()
        ns = seconds_to_ns(seconds)
        if ns <= 0:
            self._check_killed()
            return
        wake = threading.Event()
        with self._cond:
            if self._closed:
                raise SimThreadKilled
            heapq.heappush(self._timers, (self._now_ns + ns, next(self._seq), _SLEEPER, me))
            me._wake = wake
            me._state = _State.SLEEPING
            self._cond.notify_all()
        wake.wait()
        self._check_killed()

    # -- the STM observer (vibe.core.stm.RetryObserver) -------------------------------

    def retry_blocked(self) -> None:
        """A thread is about to wait in ``retry``."""
        t = self._by_ident.get(threading.get_ident())
        if t is not None:
            with self._cond:
                t._state = _State.RETRY_BLOCKED
                self._cond.notify_all()

    def retry_woken(self) -> None:
        """A thread's ``retry`` wait ended; a tracked thread of a closed clock is killed."""
        t = self._by_ident.get(threading.get_ident())
        if t is None:
            return
        with self._cond:
            if t._state is _State.RETRY_BLOCKED:
                t._state = _State.RUNNING
            closed = self._closed
        if closed:
            raise SimThreadKilled

    def waking_all(self) -> None:
        """A commit is about to wake every ``retry`` waiter: they are all runnable again."""
        with self._cond:
            for t in self._threads:
                if t._state is _State.RETRY_BLOCKED:
                    t._state = _State.RUNNING

    # -- the driver -------------------------------------------------------------------

    @property
    def now(self) -> Fraction:
        """The simulated time in seconds, exactly."""
        return Fraction(self._now_ns, _NS_PER_S)

    def fork[A](self, body: Callable[[], A], label: str = "sim-thread") -> SimThread:
        """Start ``body`` in a tracked thread (``async``/``forkIO`` under ``IOSim``)."""
        if not self._active or self._closed:
            raise RuntimeError("SimClock is not active: use it as a context manager")
        t = SimThread(label)
        ready = threading.Event()

        def main() -> None:
            with self._cond:
                self._by_ident[threading.get_ident()] = t
            ready.set()
            try:
                t._result = body()
            except SimThreadKilled:
                t._killed = True
            except BaseException as exc:  # noqa: BLE001 (reported by close or result)
                t._exception = exc
            finally:
                with self._cond:
                    t._state = _State.DONE
                    self._by_ident.pop(threading.get_ident(), None)
                    self._cond.notify_all()

        th = threading.Thread(target=main, name=f"sim:{label}", daemon=True)
        t._thread = th
        with self._cond:
            self._threads.append(t)
        th.start()
        ready.wait()
        return t

    def run_until_quiescent(self) -> None:
        """Wait (in real time) until every live tracked thread is blocked or done."""
        deadline = time.monotonic() + self._quiescence_timeout
        with self._cond:
            while True:
                running = [t.label for t in self._threads if t._state is _State.RUNNING]
                if not running:
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SimStuck(
                        f"threads still runnable after {self._quiescence_timeout} s: {running}"
                    )
                self._cond.wait(remaining)

    def next_timer_ns(self) -> int | None:
        """The earliest pending deadline, if any."""
        with self._cond:
            return self._timers[0][0] if self._timers else None

    def advance(self, seconds: Seconds) -> None:
        """``threadDelay`` of the driver: let ``seconds`` pass, firing each timer at its deadline.

        Runs until quiescent first, then for each pending deadline up to the
        target: set the time to it, fire every timer due then, run until
        quiescent. Finally the time is the target.
        """
        self._advance_to(self._now_ns + seconds_to_ns(seconds))

    def advance_to(self, t: Seconds) -> None:
        """:meth:`advance` to the absolute simulated time ``t`` (seconds), which must not be past."""
        target = seconds_to_ns(t)
        if target < self._now_ns:
            raise ValueError(f"advance_to({t}) is in the past (now {self.now})")
        self._advance_to(target)

    def _advance_to(self, target_ns: int) -> None:
        self.run_until_quiescent()
        while True:
            due = self.next_timer_ns()
            if due is None or due > target_ns:
                break
            self._fire_due(due)
            self.run_until_quiescent()
        with self._cond:
            self._now_ns = max(self._now_ns, target_ns)

    def run[A](self, main: Callable[[], A], label: str = "main") -> A:
        """Run ``main`` in a tracked thread until it returns, advancing time as ``runSim`` does.

        Raises :class:`SimDeadlock` when every tracked thread is blocked, no
        timer is pending, and ``main`` has not returned.
        """
        m = self.fork(main, label)
        while True:
            self.run_until_quiescent()
            if m.done:
                return m.result()  # type: ignore[no-any-return]
            due = self.next_timer_ns()
            if due is None:
                raise SimDeadlock(f"{label!r} is blocked and no timer is pending")
            self._fire_due(due)

    # -- internals --------------------------------------------------------------------

    def _current(self) -> SimThread:
        t = self._by_ident.get(threading.get_ident())
        if t is None:
            raise RuntimeError(
                "SimClock.thread_delay from a thread it does not track: "
                "fork the thread with SimClock.fork, or advance time with SimClock.advance"
            )
        return t

    def _check_killed(self) -> None:
        if self._closed:
            raise SimThreadKilled

    def _fire_due(self, due_ns: int) -> None:
        """Set the time to ``due_ns`` and fire every timer due then, all at that instant.

        The delay ``TVar``s are written in one transaction, then the sleepers
        are released: io-sim fires every timer due at a time before any thread
        runs at it.
        """
        vars_: list[TVar] = []
        sleepers: list[SimThread] = []
        with self._cond:
            self._now_ns = due_ns
            while self._timers and self._timers[0][0] <= due_ns:
                _, _, kind, payload = heapq.heappop(self._timers)
                if kind == _DELAY_VAR:
                    vars_.append(payload)
                else:
                    sleepers.append(payload)
        if vars_:

            def write(tx: Transaction) -> None:
                for v in vars_:
                    tx.write(v, True)

            stm.atomically(write)
        with self._cond:
            for t in sleepers:
                t._state = _State.RUNNING
                if t._wake is not None:
                    t._wake.set()
