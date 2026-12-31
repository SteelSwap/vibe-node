"""``registerDelay``, ``threadDelay``, ``timeout`` and the monotonic and wall clocks, over an injectable :class:`Clock`.

Haskell: io-classes ``Control.Monad.Class.MonadTimer.SI`` (``registerDelay``,
``threadDelay``, ``timeout``) and ``Control.Monad.Class.MonadTime.SI``
(``getMonotonicTime``, ``getCurrentTime``), as the block-fetch logic uses
them: ``fetchLogicIteration`` arms the bulk-sync grace period with
``registerDelay`` and reads the ``TVar`` inside its blocking transaction
(ouroboros-network
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:150-156``), and
``bracketFetchClient.unregister`` waits for the chain-sync client with
``timeout timeoutLimit $ atomically $ readTMVar doneVar``
(``.../BlockFetch/ClientRegistry.hs:185-196``).

Times passed in are seconds (``DiffTime``), as ``int``, ``float`` or
``Fraction``. Times read are nanoseconds (``int``): GHC's ``getMonotonicTime``
is ``getMonotonicTimeNSec`` scaled to a ``Time``, so nanoseconds lose nothing
the real clock has, and integer arithmetic keeps simulated time exact.

The clock (M7.2.14). Haskell's consensus code is written against a monad
``m``: ``IOLike m`` (ouroboros-consensus
``Ouroboros/Consensus/Util/IOLike.hs:86-114``) gathers ``MonadDelay``,
``MonadMonotonicTime`` and the rest. The node runs it in ``IO`` (``instance
IOLike IO``, IOLike.hs:121), the tests in io-sim's ``IOSim s``, whose clock
moves only when every thread is blocked (``instance IOLike (IOSim s)``,
``unstable-consensus-testlib/Test/Util/Orphans/IOLike.hs:9``). The GSM
(``Node/GSM.hs:231-437``) and the leaky bucket
(``Ouroboros/Consensus/Util/LeakyBucket.hs:430-438``, ``atomicallyWithMonotonicTime``)
are among the code that relies on that. Python has no monad to swap, so the
time primitives take a :class:`Clock` instead:

* :data:`REAL_CLOCK` is ``IO``: ``time.monotonic_ns``, ``time.time_ns``,
  ``time.sleep`` and the timer thread below. Every function here defaults to
  it, and with it each behaves exactly as before the clock existed.
* ``vibe.core.sim_clock.SimClock`` is the ``IOSim`` role: virtual time that
  moves only when the test driver advances it, after the threads it runs have
  all blocked.

Only code that needs simulated time takes a ``clock`` argument (the Genesis
components, M7.3.19). Call sites that pass none are unchanged.

How the real clock maps onto CPython. GHC's timer manager sets the ``TVar``
from its own thread, and the write wakes every transaction blocked in
``retry`` on it. Here one daemon thread keeps a heap of deadlines and commits
``writeTVar v True`` through :func:`vibe.core.stm.atomically` when each is
due; the commit wakes the retrying transactions. The heap holds only weak
references: a delay ``TVar`` nobody holds any more (the block-fetch loop
drops its grace ``TVar`` after every iteration) is never written, which is
not observable, since nothing can read it. Haskell's ``registerDelay`` has
no cancel either.
"""

from __future__ import annotations

import heapq
import itertools
import threading
import time
import weakref
from collections.abc import Callable
from fractions import Fraction
from typing import Protocol

from vibe.core.resource_registry import MaskedCondition
from vibe.core.stm import BLOCKING, RetryTransaction, Transaction, TVar, atomically

__all__ = [
    "REAL_CLOCK",
    "Clock",
    "RealClock",
    "Seconds",
    "atomically_with_monotonic_time",
    "get_current_time_ns",
    "get_monotonic_time_ns",
    "register_delay",
    "thread_delay",
    "timeout",
]

type Seconds = int | float | Fraction
"""A ``DiffTime`` argument, in seconds."""


class Clock(Protocol):
    """The time primitives of ``IOLike m`` that the Genesis code uses.

    Haskell: the ``MonadMonotonicTime``, ``MonadTime``, ``MonadDelay`` and
    ``MonadTimer`` classes of io-classes, gathered by ``IOLike``
    (ouroboros-consensus ``Ouroboros/Consensus/Util/IOLike.hs:86-114``).
    """

    def monotonic_ns(self) -> int:
        """``getMonotonicTime``, in nanoseconds since an arbitrary origin."""
        ...

    def wall_clock_ns(self) -> int:
        """``getCurrentTime``, in nanoseconds since the POSIX epoch."""
        ...

    def register_delay(self, seconds: Seconds) -> TVar:
        """``registerDelay d``: a ``TVar`` that is ``False`` now and ``True`` once ``d`` has passed."""
        ...

    def thread_delay(self, seconds: Seconds) -> None:
        """``threadDelay d``: block the calling thread for ``d``."""
        ...


# ---------------------------------------------------------------------------
# The real clock (IO)
# ---------------------------------------------------------------------------


class _DelayVar(TVar):
    """A ``TVar[bool]`` the timer thread can hold weakly (``TVar`` has no ``__weakref__`` slot)."""

    __slots__ = ("__weakref__",)


# A MaskedCondition, not a bare Condition (M7.7.12f row 4): this lock is
# process-wide, and a throw that landed just after a bare acquire (a
# Connection thread's register_delay, a cancelled fetch client) left it held,
# so every later register_delay and timeout in the process blocked, masked
# releases included. Callers hold it masked; the timer thread's waits are
# masked too (D3 (a), Elder 2026-12-30). GHC's timer manager keeps its
# queue in its own thread and hands work to it without such a lock.
_lock = MaskedCondition()
_heap: list[tuple[float, int, weakref.ref[_DelayVar]]] = []
_seq = itertools.count()
_thread: threading.Thread | None = None


def _fire(var: _DelayVar) -> None:
    def write(tx: Transaction) -> None:
        tx.write(var, True)

    atomically(write)


def _run() -> None:
    """The timer thread: commit ``True`` into each live delay ``TVar`` once it is due."""
    while True:
        # Masked: no throw targets this thread, so its waits need not poll
        # for one (interruptible=False); nothing can cut them short either.
        with _lock.masked():
            while not _heap:
                _lock.wait(interruptible=False)
            deadline, _, ref = _heap[0]
            now = time.monotonic()
            if now < deadline:
                _lock.wait(deadline - now, interruptible=False)
                continue
            heapq.heappop(_heap)
        var = ref()
        if var is not None:
            _fire(var)


def _real_register_delay(seconds: Seconds) -> TVar:
    """``registerDelay`` in ``IO``: the timer thread writes the ``TVar`` when ``seconds`` has passed."""
    global _thread
    var = _DelayVar(seconds <= 0)
    if seconds <= 0:
        return var
    deadline = time.monotonic() + float(seconds)
    # withMVarMasked: the acquire is interruptible (a throw ends a wait with
    # nothing taken), the push and the wake-up are masked (M7.7.12f row 4).
    with _lock.masked():
        heapq.heappush(_heap, (deadline, next(_seq), weakref.ref(var)))
        if _thread is None:
            _thread = threading.Thread(target=_run, name="vibe-timer", daemon=True)
            _thread.start()
        _lock.notify()
    return var


_MAX_SLEEP_CHUNK = Fraction(86_400)
"""The longest single ``time.sleep`` of :meth:`RealClock.thread_delay`: one day."""


class RealClock:
    """The wall and monotonic clocks of the operating system: ``IOLike IO``.

    Haskell: ``instance IOLike IO`` (ouroboros-consensus
    ``Ouroboros/Consensus/Util/IOLike.hs:121``), whose time primitives are
    GHC's (``getMonotonicTimeNSec``, ``getCurrentTime``, the timer manager).
    """

    __slots__ = ()

    def monotonic_ns(self) -> int:
        """``getMonotonicTime``: ``time.monotonic_ns()``."""
        return time.monotonic_ns()

    def wall_clock_ns(self) -> int:
        """``getCurrentTime``: ``time.time_ns()``."""
        return time.time_ns()

    def register_delay(self, seconds: Seconds) -> TVar:
        """``registerDelay``: one daemon timer thread writes the ``TVar`` (see the module docstring)."""
        return _real_register_delay(seconds)

    def thread_delay(self, seconds: Seconds) -> None:
        """``threadDelay``: ``time.sleep``; a non-positive delay returns at once.

        A delay longer than :data:`_MAX_SLEEP_CHUNK` sleeps in chunks of it.
        GHC's ``threadDelay`` accepts any ``Int`` microseconds, and the GSM
        sleeps ``threadDelay maxBound`` (about 292,000 years) when the node has
        no age limit (``Node/GSM.hs:354``), but ``time.sleep`` raises
        ``OverflowError`` past about 292 years (its ``PyTime_t`` nanoseconds).
        """
        remaining = Fraction(seconds)
        while remaining > 0:
            chunk = min(remaining, _MAX_SLEEP_CHUNK)
            time.sleep(float(chunk))
            remaining -= chunk

    def __repr__(self) -> str:
        return "REAL_CLOCK"


REAL_CLOCK = RealClock()
"""The default :class:`Clock` of every function here: the operating system's."""


def _clock(clock: Clock | None) -> Clock:
    return REAL_CLOCK if clock is None else clock


# ---------------------------------------------------------------------------
# The primitives, over a clock
# ---------------------------------------------------------------------------


def register_delay(seconds: Seconds, clock: Clock | None = None) -> TVar:
    """``registerDelay d``: a ``TVar`` that is ``False`` now and ``True`` once ``d`` has passed.

    A non-positive ``d`` gives a ``TVar`` that is ``True`` at once.

    Haskell: ``registerDelay`` (io-classes ``Control.Monad.Class.MonadTimer.SI``).
    """
    if clock is None or clock is REAL_CLOCK:
        return _real_register_delay(seconds)
    return clock.register_delay(seconds)


def thread_delay(seconds: Seconds, clock: Clock | None = None) -> None:
    """``threadDelay d``: block the calling thread until ``d`` has passed on ``clock``.

    Haskell: ``threadDelay`` (io-classes ``Control.Monad.Class.MonadTimer.SI``).
    """
    _clock(clock).thread_delay(seconds)


def get_monotonic_time_ns(clock: Clock | None = None) -> int:
    """``getMonotonicTime``, in nanoseconds.

    Haskell: ``getMonotonicTime`` (io-classes ``Control.Monad.Class.MonadTime.SI``).
    """
    return _clock(clock).monotonic_ns()


def get_current_time_ns(clock: Clock | None = None) -> int:
    """``getCurrentTime``, in nanoseconds since the POSIX epoch.

    Haskell: ``getCurrentTime`` (io-classes ``Control.Monad.Class.MonadTime``).
    """
    return _clock(clock).wall_clock_ns()


def atomically_with_monotonic_time[A](
    f: Callable[[Transaction, int], A],
    clock: Clock | None = None,
    max_retries: int = 1000,
) -> A:
    """``atomicallyWithMonotonicTime f = atomically . f =<< getMonotonicTime``.

    Reads the monotonic time (nanoseconds) once, before the transaction, and
    runs ``f(tx, now)`` atomically: a re-run after a conflict or a ``retry``
    sees the same ``now``, as Haskell's does.

    Haskell: ``atomicallyWithMonotonicTime`` (ouroboros-consensus
    ``Ouroboros/Consensus/Util/LeakyBucket.hs:430-438``); the NodeKernel's
    ``writeGsmState`` is one (``Ouroboros/Consensus/NodeKernel.hs:318-323``).
    """
    now = get_monotonic_time_ns(clock)
    return atomically(lambda tx: f(tx, now), max_retries=max_retries)


class _TimedOut:
    __slots__ = ()


_TIMED_OUT = _TimedOut()


def timeout[A](
    seconds: Seconds, stm: Callable[[Transaction], A], clock: Clock | None = None
) -> A | None:
    """``timeout d (atomically stm)``: the transaction's result, or ``None`` once ``d`` has passed.

    ``d == 0`` gives ``None`` at once and ``d < 0`` waits without bound, as
    ``timeout`` does. ``stm`` may ``retry`` (for example ``readTMVar``); it is
    run in one blocking transaction together with the delay ``TVar``, so the
    wait ends when either is ready. Two restrictions follow from that: ``stm``
    must not write before it retries (an ``orElse`` would roll the write back;
    here it would stay), and it must not return ``None``, which means the time
    ran out.

    Haskell: ``timeout`` (io-classes ``Control.Monad.Class.MonadTimer.SI``)
    over ``atomically``.
    """
    if seconds == 0:
        return None
    if seconds < 0:
        return atomically(stm, max_retries=BLOCKING)
    delay = register_delay(seconds, clock)

    def run(tx: Transaction) -> A | _TimedOut:
        try:
            return stm(tx)
        except RetryTransaction:
            if tx.read(delay):
                return _TIMED_OUT
            raise

    result = atomically(run, max_retries=BLOCKING)
    return None if isinstance(result, _TimedOut) else result
