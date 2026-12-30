"""A manual clock and action runner for the leaky bucket's tests (M7.7.14a).

Haskell runs the bucket's tests under IOSim (``runSimOrThrow``), whose clock
only moves when every thread is blocked
(ouroboros-consensus ``ouroboros-consensus/test/infra-test/Test/Ouroboros/Consensus/Util/LeakyBucket/Tests.hs:199-201``).
M7.2.14 (VNODE-803) brings vibe's injectable clock with that driver; until
then this test-only clock plays its part for the one other thread the bucket
has, the leaker:

* time moves only in :meth:`ManualClock.thread_delay`, called by the action;
* a delay due within the wait (strictly before its end, as IOSim resumes the
  action first at the wait's own end: :meth:`ManualClock.thread_delay`) is
  fired at its deadline, oldest first, and if
  it is the timer the leaker is waiting on, the action waits for the leaker's
  reaction (a new timer, or ``on_empty``) before time moves on, as IOSim runs
  every thread at an instant before advancing;
* after the action changes the configuration (:meth:`ManualClock.await_reaction`)
  it waits for the leaker the same way.

Every reaction is counted in a :class:`vibe.core.stm.TVar`, and the waits are
blocking STM transactions, so an ``EmptyBucket`` the leaker throws into the
action's thread ends them (``wake_retrying``). A throwing ``on_empty`` is
followed by a wait that only that exception ends.

Load it with :func:`load` (test helpers here are not a package).
"""

from __future__ import annotations

import importlib.util
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.util.leaky_bucket import (
    PICOSECONDS_PER_SECOND,
    Config,
    Handlers,
    State,
    fill_,
    run_against_bucket,
    set_paused_,
    update_config_,
)
from vibe.core.stm import BLOCKING, RetryTransaction, Transaction, TVar, atomically

PS = PICOSECONDS_PER_SECOND


def seconds(s: str | int | Fraction) -> int:
    """A ``DiffTime`` literal (``0.5``, ``1.4``) in picoseconds, exactly."""
    return int(Fraction(s) * PS)


class EmptyBucket(Exception):
    """The test's ``EmptyBucket`` (Tests.hs:125-128)."""

    def __eq__(self, other: object) -> bool:
        return isinstance(other, EmptyBucket)

    def __hash__(self) -> int:
        return hash("EmptyBucket")


class NoPlumberException(Exception):
    """The test's ``NoPlumberException`` (Tests.hs:325-328)."""


@dataclass
class _Delay:
    deadline: int
    seq: int
    var: TVar


@dataclass
class ManualClock:
    """A :class:`~vibe.cardano.consensus.util.leaky_bucket.BucketClock` that moves only when told.

    Times are picoseconds from 0 (IOSim starts at ``Time 0``).
    """

    now: int = 0
    delays: list[_Delay] = field(default_factory=list)
    registered: list[int] = field(default_factory=list)  # microseconds asked, in order
    _seq: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock)
    reactions: TVar = field(default_factory=lambda: TVar(0))
    empties: TVar = field(default_factory=lambda: TVar(0))
    _forever: TVar = field(default_factory=lambda: TVar(False))

    # -- BucketClock ---------------------------------------------------------

    def get_monotonic_time(self) -> int:
        return self.now

    def register_delay(self, microseconds: int) -> TVar:
        assert microseconds > 0, "the leaker never registers a non-positive delay (LB:380-383)"
        var = TVar(False)
        with self._lock:
            self._seq += 1
            self.delays.append(_Delay(self.now + microseconds * 1_000_000, self._seq, var))
            self.registered.append(microseconds)
        _bump(self.reactions)
        return var

    # -- the action's side ---------------------------------------------------

    def counters(self) -> tuple[int, int]:
        return self.reactions.value, self.empties.value

    def await_reaction(self, before: tuple[int, int], throws: bool) -> str:
        """Wait until the leaker registered a timer or ran ``on_empty`` since ``before``.

        Returns ``"timer"`` or ``"empty"``. After an ``on_empty`` that throws,
        it waits until the exception arrives (it never returns then).
        """

        def ready(tx: Transaction) -> str:
            if tx.read(self.empties) > before[1]:
                return "empty"
            if tx.read(self.reactions) > before[0]:
                return "timer"
            raise RetryTransaction

        kind = atomically(ready, max_retries=BLOCKING)
        if kind == "empty" and throws:
            self.block_forever()
        return kind

    def block_forever(self) -> None:
        """Wait for an asynchronous exception (an STM wait nothing ends)."""

        def wait(tx: Transaction) -> None:
            if not tx.read(self._forever):
                raise RetryTransaction

        atomically(wait, max_retries=BLOCKING)

    def thread_delay(self, d: int, throws: bool) -> None:
        """``threadDelay d`` under the manual clock (``d`` in picoseconds).

        Which timers fire before the action resumes, as IOSim orders one
        instant: every timer due before ``target``, and every timer already
        due at the current instant (the leaker it woke is runnable, so it runs
        as soon as the action blocks again, even for ``threadDelay 0``). A
        timer due exactly at ``target`` does not: the action's own delay ends
        at that instant too, and IOSim resumes the action first, so it may act
        (or end, and cancel the leaker) before the leaker's snapshot. That is
        the "exact same time (courtesy of IOSim)" T:298-304 keeps
        ``prop_noRefill`` away from; the frozen M7.0.16 answers
        ``leaky-bucket-run`` rows 0, 11 and 13 show it (the action waits to
        the very instant the bucket empties and ends with level 0, no
        ``EmptyBucket``, ``onEmpty`` never run).
        """
        target = self.now + d
        while True:
            with self._lock:
                due = [x for x in self.delays if x.deadline < target or x.deadline <= self.now]
                if not due:
                    self.now = target
                    return
                nxt = min(due, key=lambda x: (x.deadline, x.seq))
                self.delays.remove(nxt)
                current = nxt.seq == self._seq
                self.now = nxt.deadline
            before = self.counters()
            atomically(lambda tx, v=nxt.var: tx.write(v, True))
            if current:
                self.await_reaction(before, throws)


def _bump(var: TVar) -> None:
    atomically(lambda tx: tx.write(var, tx.read(var) + 1))


def mk_config(
    clock: ManualClock, capacity: Fraction | int, rate: Fraction | int, throw_on_empty: bool
) -> Config:
    """``mkConfig`` (Tests.hs:131-141), with ``on_empty`` counted on the clock."""

    def on_empty() -> None:
        _bump(clock.empties)
        if throw_on_empty:
            raise EmptyBucket

    return Config(
        capacity=Fraction(capacity),
        rate=Fraction(rate),
        fill_on_overflow=True,
        on_empty=on_empty,
    )


@dataclass
class Sim:
    """An action's view of a bucket under a :class:`ManualClock`."""

    clock: ManualClock
    handlers: Handlers
    throws: bool

    def wait(self, d: int) -> None:
        self.clock.thread_delay(d, self.throws)

    def fill(self, r: Fraction | int) -> None:
        fill_(self.handlers, Fraction(r), self.clock)

    def set_paused(self, p: bool) -> None:
        set_paused_(self.handlers, p, self.clock)

    def set_config(self, config: Config, throws: bool, react: bool = True) -> None:
        """``updateConfig' handlers (\\(l, _) -> (l, config))``, then wait for the leaker's reaction.

        With a positive new rate the leaker always reacts (Note [Leaky bucket
        design], LB:304-338): a waiting leaker sees a new version, a leaker
        blocked after ``on_empty`` sees a new generation.
        """
        before = self.clock.counters()
        update_config_(self.handlers, lambda lc: (lc[0], config), self.clock)
        self.throws = throws
        if react:
            self.clock.await_reaction(before, throws)


def run(
    config: Config,
    throws: bool,
    action: Callable[[Sim], Any],
    clock: ManualClock,
    started: bool = True,
) -> tuple[str, Any]:
    """``runAgainstBucket config action`` on its own thread, under ``clock``.

    Returns ``("ok", (State, result))`` or ``("exc", exception)``. ``started``:
    the configuration's rate is positive, so the leaker's first reaction is
    awaited before the action starts.
    """
    out: list[tuple[str, Any]] = []
    before = clock.counters()

    def body(handlers: Handlers) -> Any:
        sim = Sim(clock, handlers, throws)
        if started:
            clock.await_reaction(before, throws)
        return action(sim)

    def thread_main() -> None:
        try:
            out.append(("ok", run_against_bucket(config, body, clock)))
        except BaseException as e:  # noqa: BLE001 - the outcome is the test's subject
            out.append(("exc", e))

    t = threading.Thread(target=thread_main, name="leaky-bucket-action", daemon=True)
    t.start()
    t.join(30)
    assert not t.is_alive(), "the action did not end (a lost leaker reaction?)"
    return out[0]


def state_tuple(state: State) -> tuple[Fraction, int, bool]:
    """``stateToTestState`` (Tests.hs:165-167): level, time and paused."""
    return state.level, state.time, state.paused


def load(name: str = "vibe_tests_leaky_bucket_sim") -> Any:
    """This module, loaded by path (test helpers are not importable as a package)."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, Path(__file__))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod
