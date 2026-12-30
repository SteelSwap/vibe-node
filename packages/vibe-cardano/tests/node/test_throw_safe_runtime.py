"""Throw-safe locks in the node's runtime (M7.7.12f lane S2/S8: survey rows 5 and 21).

Haskell: GHC base ``mask``, ``bracket``, ``withMVar`` and ``throwTo`` (not
vendored): a ``throwTo`` to a masked thread waits until it unmasks or blocks
interruptibly, so no lock acquire or release can be cut in half, and an STM
transaction is never interrupted half-way.

CPython raises an asynchronous exception at the eval-breaker check that ends
a call, so a throw that is pending while a thread blocks in a bare lock's C
acquire lands right after the acquire returns, before the ``with`` body, and
``__exit__`` never runs. Pattern P1 of the survey forces exactly that: hold
the site's real lock, let the target block in the real code path's acquire,
throw, release, then check that the lock can still be taken (and that the
thread that needs it next is not wedged). Each test is deterministic and
ends within about a second on the fixed code.
"""

from __future__ import annotations

import io
import logging
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.node.logging_config import configure_logging
from vibe.cardano.serialization import legacy_cbor
from vibe.core import resource_registry as rr
from vibe.core.resource_registry import AsyncCancelled, masked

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


def _finishes_within(fn: Callable[[], Any], bound: float) -> bool:
    """Whether ``fn`` returns within ``bound`` seconds on a daemon thread (P1 step 7)."""
    done = threading.Event()

    def run() -> None:
        fn()
        done.set()

    threading.Thread(target=run, name="after", daemon=True).start()
    return done.wait(bound)


def _throw_soon(ident: int, exc: BaseException) -> threading.Thread:
    """``_throw_to`` from a helper thread: the throw's STM wake may wait for a lock the test holds."""
    thrower = threading.Thread(target=rr._throw_to, args=(ident, exc), name="thrower", daemon=True)
    thrower.start()
    return thrower


# ---------------------------------------------------------------------------
# Row 5: the logging handlers' I/O lock (D4 (a))
# ---------------------------------------------------------------------------


@pytest.fixture
def our_handlers(tmp_path: Path) -> Iterator[list[logging.Handler]]:
    """``configure_logging`` 's stderr and error-file handlers; the root logger is restored after."""
    root = logging.getLogger()
    saved, level = root.handlers[:], root.level
    try:
        configure_logging(level=logging.INFO, fmt="text", error_log_path=str(tmp_path / "err.log"))
        handlers = root.handlers[:]
        handlers[0].setStream(io.StringIO())  # type: ignore[attr-defined]
        yield handlers
    finally:
        for handler in root.handlers:
            if handler not in saved:
                if not _takes_within(handler.lock, 0.2):
                    # Owned by a dead thread (the failure under test): a fresh lock, so
                    # that this close and logging.shutdown() at exit do not hang.
                    handler.createLock()
                handler.close()
        root.handlers[:] = saved
        root.setLevel(level)


def _log_error() -> None:
    logging.getLogger("vibe.test.m7712f").error("a line both handlers write")


def _acquire_and_release(handler: logging.Handler) -> Callable[[], None]:
    def run() -> None:
        handler.acquire()
        try:
            pass
        finally:
            handler.release()

    return run


@pytest.mark.parametrize("which", ["stderr", "error file"])
@pytest.mark.parametrize("entry", ["handle", "acquire"])
def test_a_throw_to_a_logger_blocked_on_the_handler_lock_leaves_it_free(
    our_handlers: list[logging.Handler], which: str, entry: str
) -> None:
    """P1 on a handler's I/O lock through ``Handler.handle`` (a log line) and ``Handler.acquire``.

    Haskell: trace output goes through GHC ``Handle`` operations, whose
    ``withHandle_`` takes and puts the handle's ``MVar`` under ``mask``
    (``withMVar``), so a ``throwTo`` cannot leave a ``Handle`` locked. Survey
    row 5: the bare ``RLock`` was left owned by a dead thread, and every later
    log line through the handler, ``logging.shutdown()`` included, blocked.
    """
    handler = our_handlers[0 if which == "stderr" else 1]
    holder = _Holder(handler.lock)
    fn = _log_error if entry == "handle" else _acquire_and_release(handler)
    target = _Target(fn, "logging thread")
    time.sleep(0.05)  # the target is blocked in the lock's acquire
    rr._throw_to(target.ident, AsyncCancelled())
    time.sleep(0.02)
    holder.let_go()
    target.thread.join(2)
    assert isinstance(target.error, AsyncCancelled)
    assert _takes_within(handler.lock, 1.0), (
        "the handler's lock was left held by the cancelled thread"
    )
    assert _finishes_within(_log_error, 1.0), "a later log line blocked"
    assert _finishes_within(handler.flush, 1.0), "the handler's flush (logging.shutdown) blocked"


def test_a_log_line_in_a_masked_section_waits_for_the_lock_and_never_raises_the_deferred_throw(
    our_handlers: list[logging.Handler],
) -> None:
    """A masked caller's log line waits for a busy handler and returns; the throw comes at the unmask.

    The handler lock's wait is not interruptible (vibe-only, unlike
    ``MaskedLock`` 's ``with``), so a log line in a release cannot raise a
    deferred throw and cut the release short. Haskell: ``uninterruptibleMask_``
    around a short critical wait; the throw is delivered as the mask ends
    (GHC base ``mask``).
    """
    handler = our_handlers[0]
    logged = threading.Event()

    def masked_logger() -> None:
        with masked():
            _log_error()
            logged.set()

    holder = _Holder(handler.lock)
    target = _Target(masked_logger, "masked logger")
    time.sleep(0.05)  # the target is blocked in the lock's acquire, masked
    rr._throw_to(target.ident, AsyncCancelled())
    time.sleep(0.1)  # longer than an interruptible wait's poll slice
    assert not logged.is_set()
    holder.let_go()
    target.thread.join(2)
    assert logged.is_set(), "the log line raised the deferred throw inside the masked section"
    assert isinstance(target.error, AsyncCancelled)
    assert _takes_within(handler.lock, 1.0)


def test_our_handlers_lock_is_reentrant_and_survives_a_fork_reinit(
    our_handlers: list[logging.Handler],
) -> None:
    """``setStream`` and ``close`` call ``flush`` with the lock held; ``os.fork`` re-inits it.

    Haskell: a ``Handle`` 's lock is not re-entrant, but ``hFlush`` inside
    ``withHandle_`` works on the handle it already holds; the re-entrant lock
    is CPython ``logging`` 's own contract (``Handler.createLock``).
    """
    for handler in our_handlers:
        with handler.lock:
            handler.acquire()
            handler.release()
            handler.flush()
        handler._at_fork_reinit()  # type: ignore[attr-defined]
        assert _takes_within(handler.lock, 1.0)


# ---------------------------------------------------------------------------
# Row 21: legacy_cbor's deep-stack retry
# ---------------------------------------------------------------------------


def _bare(lock: Any) -> Any:
    return getattr(lock, "_lock", lock)


def test_a_throw_to_a_deep_encode_blocked_on_its_lock_leaves_it_free() -> None:
    """P1 on ``_deep_stack_lock`` through the real ``_dumps_on_deep_stack``.

    Haskell: ``withMVarMasked`` (GHC base): the take is interruptible while it
    waits and ends without the ``MVar``; GHC grows a thread's stack on the
    heap, so there is no process-wide stack setting to guard. Survey row 21:
    the bare ``Lock`` was left held, so every later deep encode, on any N2C or
    N2N worker, blocked.
    """
    lock = legacy_cbor._deep_stack_lock
    stack = threading.stack_size()
    holder = _Holder(lock)
    target = _Target(lambda: legacy_cbor._dumps_on_deep_stack([1, 2]), "deep encoder")
    time.sleep(0.05)  # the target is blocked in the lock's acquire
    rr._throw_to(target.ident, AsyncCancelled())
    time.sleep(0.02)
    holder.let_go()
    target.thread.join(2)
    free = _takes_within(lock, 1.0)
    if not free and _bare(lock).locked():
        _bare(lock).release()  # a plain Lock: freed so that later tests are not wedged
    assert isinstance(target.error, AsyncCancelled)
    assert free, "the deep-stack lock was left held by the cancelled encoder"
    assert threading.stack_size() == stack
    assert legacy_cbor._dumps_on_deep_stack([1, 2]) == legacy_cbor.dumps([1, 2])


def test_a_throw_between_the_stack_size_set_and_its_try_still_restores_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A throw that lands just after ``stack_size(256 MB)`` returns: the setting is restored.

    The throw is made to land there: ``threading.stack_size`` is wrapped so
    that, once it has set the deep stack, a helper thread throws to the
    encoder and is joined, and the throw lands in that join, before the
    ``try`` whose ``finally`` restores the size. Haskell: ``mask_`` around a
    set-and-restore (GHC base ``bracket_``); GHC has no process-wide stack
    size. Survey row 21: unmasked, every thread started afterwards got a
    256 MB stack.
    """
    real = threading.stack_size
    before = real()
    thrown: list[bool] = []

    def stack_size(*size: int) -> int:
        previous = real(*size)
        if size == (legacy_cbor.DEEP_ENCODE_STACK_SIZE,) and not thrown:
            thrown.append(True)
            _throw_soon(threading.get_ident(), AsyncCancelled()).join(2)
        return previous

    monkeypatch.setattr(threading, "stack_size", stack_size)
    target = _Target(lambda: legacy_cbor._dumps_on_deep_stack([3]), "deep encoder")
    target.thread.join(2)
    after = real()
    real(before)  # put it back whatever happened, before asserting
    monkeypatch.undo()
    assert thrown
    assert isinstance(target.error, AsyncCancelled)
    assert after == before, f"the process-wide stack size was left at {after} (was {before})"
    assert _takes_within(legacy_cbor._deep_stack_lock, 1.0)
