"""Throw-safe registry and timer internals (M7.7.12f core-C: survey rows 4, 8, 18, 19 and 20).

Haskell: GHC base ``mask``, ``bracket``, ``withMVar`` and ``throwTo``
(not vendored): a ``throwTo`` to a masked thread waits until it unmasks or
blocks interruptibly, so no lock acquire or release can be cut in half.
resource-registry 0.4's ``forkThread`` forks under ``mask_`` (RR:1312-1359),
``closeRegistry`` runs masked and ``withRegistry`` is a ``bracket``
(RR:648-737); ``cancelThread`` is ``uninterruptibleCancel`` (RR:1278-1279);
io-classes ``registerDelay`` hands its deadline to the timer manager.

CPython raises an asynchronous exception at the eval-breaker check that ends
a call, so a throw that is pending while a thread blocks in a bare lock's C
acquire lands right after the acquire returns, before the ``with`` body, and
``__exit__`` never runs. Pattern P1 of the survey forces exactly that: hold
the site's real lock, let the target block in the real code path's acquire,
throw, release, then check that the lock can still be taken. Each test is
deterministic and ends within about a second; it cleans up a leaked lock so
that a failure cannot spill into other tests.
"""

from __future__ import annotations

import ctypes
import functools
import operator
import os
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from vibe.core import resource_registry as rr
from vibe.core import timer
from vibe.core.resource_registry import AsyncCancelled, with_registry
from vibe.core.stm import RetryTransaction

pytestmark = pytest.mark.unit


class _Holder:
    """A thread that holds ``lock`` (a ``with`` context) until released."""

    def __init__(self, lock: Any) -> None:
        self.holding = threading.Event()
        self.release = threading.Event()

        def run() -> None:
            with lock:
                self.holding.set()
                self.release.wait(5)

        self.thread = threading.Thread(target=run, name="holder", daemon=True)
        self.thread.start()
        assert self.holding.wait(2)

    def let_go(self) -> None:
        self.release.set()
        self.thread.join(2)


class _Target:
    """A plain thread running ``fn``; records the exception it ended with."""

    def __init__(self, fn: Callable[[], Any], name: str = "target") -> None:
        self.error: BaseException | None = None
        self.started = threading.Event()

        def run() -> None:
            self.started.set()
            try:
                fn()
            except BaseException as exc:  # noqa: BLE001 - the thrown cancel is what we expect
                self.error = exc

        self.thread = threading.Thread(target=run, name=name, daemon=True)
        self.thread.start()
        assert self.started.wait(2)

    @property
    def ident(self) -> int:
        ident = self.thread.ident
        assert ident is not None
        return ident


def _takes_within(lock: Any, bound: float) -> bool:
    """Whether a fresh thread can take ``lock`` (``with``) within ``bound`` seconds (P1 step 6)."""
    took = threading.Event()

    def take() -> None:
        with lock:
            took.set()

    threading.Thread(target=take, name="fresh", daemon=True).start()
    return took.wait(bound)


def _free_leaked(inner: Any) -> None:
    """Release a bare lock a dead thread left held, so later tests are not wedged."""
    if inner.locked():
        inner.release()


# ---------------------------------------------------------------------------
# Row 4: the timer's process-wide lock
# ---------------------------------------------------------------------------


def test_a_throw_to_a_register_delay_blocked_on_the_timer_lock_leaves_it_free() -> None:
    """P1 on ``timer._lock`` through the real ``register_delay``.

    Haskell: ``registerDelay`` (io-classes ``MonadTimer``) cannot leave the
    timer manager wedged: its hand-off is an ``MVar``/STM operation that a
    ``throwTo`` interrupts only before it takes effect (``mask``). Survey
    row 4: the bare ``Condition`` was left held every time, and every later
    ``register_delay`` and ``timeout`` in the process blocked.
    """
    timer.register_delay(3600)  # the timer thread runs, waiting on a far deadline
    holder = _Holder(timer._lock)
    target = _Target(lambda: timer.register_delay(3600), "register_delay caller")
    time.sleep(0.05)  # the target is blocked in the lock's acquire
    rr._throw_to(target.ident, AsyncCancelled())
    time.sleep(0.02)
    holder.let_go()
    target.thread.join(2)
    free = _takes_within(timer._lock, 1.0)
    if not free:
        _free_leaked(timer._lock._lock)
    assert isinstance(target.error, AsyncCancelled)
    assert free, "the timer lock was left held by the cancelled caller"
    # And the timer still works for everyone else: a 50 ms timeout fires.
    assert timer.timeout(0.05, _never) is None


def _never(_tx: Any) -> Any:
    raise RetryTransaction


# ---------------------------------------------------------------------------
# Row 8: cancel_thread's wait on the thread's _done
# ---------------------------------------------------------------------------


def test_a_throw_to_an_unmasked_canceller_cannot_wedge_the_ending_thread() -> None:
    """P1 on ``_OSThread._done``: the canceller is thrown to while it waits for the thread.

    Haskell: ``cancelThread`` is ``uninterruptibleCancel`` (RR:1278-1279):
    the wait for the thread's result runs under ``uninterruptibleMask`` and
    a throw to the canceller arrives after it. Survey row 8: a bare
    ``Event`` 's lock was left held by the canceller (16 of 200), and the
    cancelled thread's masked ``_done.set()`` waited for it forever.
    """
    stop = threading.Event()

    def worker() -> None:
        # Finishes its work before it ends, so it does not race the canceller
        # for _done's lock: the canceller is the one blocked in its acquire.
        while not stop.is_set():
            try:
                time.sleep(0.001)
            except AsyncCancelled:
                pass

    with with_registry() as reg:
        thread: Any = reg.fork_thread("worker", worker)
        holder = _Holder(thread._done._cond)
        canceller = _Target(lambda: thread.cancel_thread(time.monotonic() + 5), "canceller")
        time.sleep(0.1)  # the canceller threw to the worker and blocks on _done's lock
        rr._throw_to(canceller.ident, AsyncCancelled())
        time.sleep(0.02)
        holder.let_go()
        time.sleep(0.05)
        stop.set()  # now the worker ends and sets _done
        deadline = time.monotonic() + 1.0
        while not thread._done.is_set() and time.monotonic() < deadline:
            time.sleep(0.01)
        done = thread._done.is_set()
        if not done:
            _free_leaked(thread._done._cond._lock)
        canceller.thread.join(2)
    assert done, "the cancelled thread could not set _done: its lock was left held"
    assert isinstance(canceller.error, AsyncCancelled)  # delivered after the wait


# ---------------------------------------------------------------------------
# Row 19: a throw landing on with_registry's __exit__ entry
# ---------------------------------------------------------------------------


def test_a_throw_landing_on_the_registry_exit_entry_still_closes_the_registry() -> None:
    """A throw pending as ``with_registry`` 's ``__exit__`` is called lands at its entry (``RESUME``).

    Haskell: ``withRegistry`` is ``bracket newRegistry closeRegistry``
    (RR:733-737): the close runs masked, and a ``throwTo`` that arrives then
    (a parent registry's cancel, T1a) is raised after it. Survey row 19: the
    throw landed before ``__exit__`` 's first statement and the registry was
    never closed. The test sets the carrier exactly as ``_throw_to`` does
    for an unmasked target, from C code that then calls ``__exit__`` with no
    eval-breaker point between, so the carrier lands at the entry.
    """
    freed: list[str] = []
    stop = threading.Event()
    cm = with_registry()
    reg = cm.__enter__()
    reg.allocate(lambda _rid: "resource", freed.append)

    def worker() -> None:
        while not stop.is_set():
            time.sleep(0.001)

    thread: Any = reg.fork_thread("worker", worker)
    me = threading.get_ident()
    exc = AsyncCancelled()
    setattr(exc, rr._THROW_TARGET_ATTR, me)
    set_carrier = functools.partial(rr._set_async_exc, ctypes.c_ulong(me), rr._CARRIER)
    call_exit = functools.partial(cm.__exit__, None, None, None)
    raised: BaseException | None = None
    rr._in_flight[me] = exc  # _throw_to's step for an unmasked target, then the carrier
    try:
        list(map(operator.call, [set_carrier, call_exit]))
    except BaseException as e:  # noqa: BLE001 - checked below
        raised = e
    closed = freed == ["resource"]
    if not closed:
        cm.__exit__(None, None, None)  # close it now, for the other tests
    stop.set()
    assert raised is exc, f"expected the thrown cancel, got {raised!r}"
    assert closed, "the throw at __exit__'s entry left the registry open"
    assert thread._done.is_set()


def test_with_registry_exit_starts_with_its_resume() -> None:
    """The carrier recognises the entry by ``f_lasti == 0``: ``RESUME`` must be the first instruction."""
    import opcode

    code = rr._WithRegistry.__exit__.__code__
    assert code.co_code[0] == opcode.opmap["RESUME"]
    assert not code.co_cellvars and not code.co_freevars


# ---------------------------------------------------------------------------
# Rows 18 and 20: Thread.start's limbo lock and the main-thread wake lock
# ---------------------------------------------------------------------------

_FORK_AND_INSTALL = """
import os, sys, threading, time
import vibe.core.resource_registry as rr

class Stop(SystemExit):
    pass

def hold(lock, holding, release):
    with lock:
        holding.set()
        release.wait(5)

out = []

# Row 20: _install_main_wake blocked on _wake_lock in the main thread, then thrown to.
holding, release = threading.Event(), threading.Event()
h = threading.Thread(target=hold, args=(rr._wake_lock, holding, release), daemon=True)
h.start()
holding.wait(2)
main = threading.get_ident()

def throw_then_release():
    time.sleep(0.1)
    rr._throw_to(main, Stop())
    time.sleep(0.02)
    release.set()

threading.Thread(target=throw_then_release, daemon=True).start()
try:
    rr._install_main_wake()
    out.append("no-throw")
except Stop:
    out.append("thrown")
out.append("wake-lock-held" if rr._wake_lock.locked() else "wake-lock-free")
# Row 18: a fork blocked in Thread.start's _active_limbo_lock, then thrown to.
go = threading.Event()
caught = []

def forker():
    go.wait(5)
    try:
        with rr.with_registry() as reg:
            reg.fork_thread("child", lambda: time.sleep(0.01))
    except BaseException as exc:
        caught.append(type(exc).__name__)

f = threading.Thread(target=forker, daemon=True)
f.start()
holding, release = threading.Event(), threading.Event()
h = threading.Thread(target=hold, args=(threading._active_limbo_lock, holding, release), daemon=True)
h.start()
holding.wait(2)
go.set()
time.sleep(0.1)  # the forker blocks in Thread.start on the limbo lock
rr._throw_to(f.ident, rr.AsyncCancelled())
time.sleep(0.02)
release.set()
f.join(3)
# The RLock's own state, not a probe start: a new thread can get the dead
# forker's ident and would then "own" a leaked RLock (CPython reuses idents).
deadline = time.monotonic() + 1.0
while "unlocked" not in repr(threading._active_limbo_lock) and time.monotonic() < deadline:
    time.sleep(0.01)
out.append("limbo-free" if "unlocked" in repr(threading._active_limbo_lock) else "limbo-held")
out.append("caught-" + ",".join(caught))

print(" ".join(out), flush=True)
os._exit(0)
"""


def test_fork_and_the_wake_install_leave_no_global_lock_held() -> None:
    """P1 on ``threading._active_limbo_lock`` (row 18) and ``_wake_lock`` (row 20), in a child process.

    Haskell: ``forkThread`` forks under ``mask_`` (RR:1312-1359); GHC's
    ``forkIO`` cannot be cut half way. A leaked limbo lock would block every
    later ``Thread.start`` in the process, so this runs in a child.
    """
    proc = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(_FORK_AND_INSTALL)],
        capture_output=True,
        text=True,
        timeout=30,
        env={**os.environ, "PYTHONHASHSEED": "0"},
    )
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert proc.stdout.split() == [
        "thrown",
        "wake-lock-free",
        "limbo-free",
        "caught-AsyncCancelled",
    ], (proc.stdout, proc.stderr[-3000:])
