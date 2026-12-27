"""``registerDelay`` and ``timeout`` over :mod:`vibe.core.stm`.

Haskell: io-classes ``Control.Monad.Class.MonadTimer.SI`` (``registerDelay``,
``timeout``), as the block-fetch logic uses them: ``fetchLogicIteration``
arms the bulk-sync grace period with ``registerDelay`` and reads the ``TVar``
inside its blocking transaction (ouroboros-network
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:150-156``), and
``bracketFetchClient.unregister`` waits for the chain-sync client with
``timeout timeoutLimit $ atomically $ readTMVar doneVar``
(``.../BlockFetch/ClientRegistry.hs:185-196``).

Times are seconds (``DiffTime``), as floats.

How it maps onto CPython. GHC's timer manager sets the ``TVar`` from its own
thread, and the write wakes every transaction blocked in ``retry`` on it.
Here one daemon thread keeps a heap of deadlines and commits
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

from vibe.core.stm import BLOCKING, RetryTransaction, Transaction, TVar, atomically

__all__ = ["register_delay", "timeout"]


class _DelayVar(TVar):
    """A ``TVar[bool]`` the timer thread can hold weakly (``TVar`` has no ``__weakref__`` slot)."""

    __slots__ = ("__weakref__",)


_lock = threading.Condition(threading.Lock())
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
        with _lock:
            while not _heap:
                _lock.wait()
            deadline, _, ref = _heap[0]
            now = time.monotonic()
            if now < deadline:
                _lock.wait(deadline - now)
                continue
            heapq.heappop(_heap)
        var = ref()
        if var is not None:
            _fire(var)


def register_delay(seconds: float) -> TVar:
    """``registerDelay d``: a ``TVar`` that is ``False`` now and ``True`` once ``d`` has passed.

    A non-positive ``d`` gives a ``TVar`` that is ``True`` at once.

    Haskell: ``registerDelay`` (io-classes ``Control.Monad.Class.MonadTimer.SI``).
    """
    global _thread
    var = _DelayVar(seconds <= 0)
    if seconds <= 0:
        return var
    deadline = time.monotonic() + seconds
    with _lock:
        heapq.heappush(_heap, (deadline, next(_seq), weakref.ref(var)))
        if _thread is None:
            _thread = threading.Thread(target=_run, name="vibe-timer", daemon=True)
            _thread.start()
        _lock.notify()
    return var


class _TimedOut:
    __slots__ = ()


_TIMED_OUT = _TimedOut()


def timeout[A](seconds: float, stm: Callable[[Transaction], A]) -> A | None:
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
    delay = register_delay(seconds)

    def run(tx: Transaction) -> A | _TimedOut:
        try:
            return stm(tx)
        except RetryTransaction:
            if tx.read(delay):
                return _TIMED_OUT
            raise

    result = atomically(run, max_retries=BLOCKING)
    return None if isinstance(result, _TimedOut) else result
