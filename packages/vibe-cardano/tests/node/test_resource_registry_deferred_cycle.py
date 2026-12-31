"""A deferred or kept exception that the registry raises does not keep the caller's frames alive.

M7.8.16b roll-in (VNODE-641). The registry raises several exceptions from a
local of its own frame: a ``throwTo`` deferred while the thread was masked
(``_Mask.__exit__``, ``_acquire_interruptibly``, ``_MaskedSection.__enter__``
and ``__exit__``, ``MaskedLock.__enter__``), a ``throwTo`` to the calling
thread itself (``_throw_to``), the release failure ``releaseResources``
rethrows (``_Registry._release_all_by``), the linked failure or close
failure ``with_registry`` raises on exit (``_WithRegistry.__exit__``), and
the exception a failed thread keeps for ``wait_thread`` (``_OSThread._run``
records it from a frame that its traceback holds). The raise puts that frame
in the exception's traceback while the local still holds the exception: a
reference cycle. After the caller has caught and
dropped the exception, every frame of the traceback, and whatever those
frames hold (a SQLite cursor in a frame below the raise, so a later
``DROP TABLE`` fails with "database table is locked"), stays alive until the
cyclic collector runs.

GHC has no counterpart: a Haskell exception value holds no stack frames, so
an exception that ``mask``/``throwTo`` deliver late (GHC base
``Control.Exception``: a ``throwTo`` to a masked thread is raised when it
unmasks or blocks interruptibly) is freed with its last reference. The
expectation transcribed from Haskell is therefore: once the caller drops the
exception, nothing it reached is kept. Each test runs with the cyclic
collector disabled, triggers one raise site through the registry's API,
catches and drops the exception, and checks that a weak reference to an
object held only by the caller's frame is dead without ``gc.collect()``.
Each also checks that the traceback still names the raise site and that the
exception chaining (``__context__``) is what GHC's delivery gives.

The masking cases are exact: a throw from another thread to a masked thread
is deferred (``_throw_to``), and the test waits for the thrower before the
thread unmasks, so the raise always happens at the site under test.
"""

from __future__ import annotations

import gc
import signal
import threading
import time
import traceback
import weakref
from collections.abc import Callable, Iterator

import pytest

from vibe.core import resource_registry
from vibe.core.resource_registry import (
    _MASK,
    ExceptionInLinkedThread,
    MaskedLock,
    _mask_depth,
    _throw_to,
    link,
    with_registry,
)

pytestmark = pytest.mark.conformance

_REGISTRY_FILE = resource_registry.__file__


class Stop(BaseException):
    """The exception thrown to the thread under test (asynchronous, as ``AsyncCancelled`` is)."""


class Interrupt(BaseException):
    """Another exception that ends a masked wait (a signal handler's)."""


class _Sentinel:
    """An object only the caller's frame holds."""


Site = Callable[[list["weakref.ref[_Sentinel]"]], None]


@pytest.fixture(autouse=True)
def _no_mask_left() -> Iterator[None]:
    yield
    assert threading.get_ident() not in _mask_depth, "a test left the thread masked"


def _throw_from_another_thread(target: int, make: Callable[[], BaseException]) -> None:
    """``throwTo target`` from a helper thread, and wait for the helper.

    The exception is made in the helper, so no frame of the test holds it.
    The caller is masked, so the throw is deferred, not in flight.
    """
    helper = threading.Thread(target=lambda: _throw_to(target, make()), name="thrower")
    helper.start()
    helper.join(5)
    assert not helper.is_alive()


def _summary(exc: BaseException) -> tuple[list[tuple[str, str, str]], type | None]:
    """The traceback entries (file, function, source line) and the type of ``__context__``.

    Keeps no frame: ``extract_tb`` copies names and lines only.
    """
    entries = [
        (f.filename, f.name, (f.line or "").strip())
        for f in traceback.extract_tb(exc.__traceback__)
    ]
    context = type(exc.__context__) if exc.__context__ is not None else None
    return entries, context


def _raise_and_drop(
    site: Site, expected: type[BaseException]
) -> tuple[list[tuple[str, str, str]], type | None, bool]:
    """Run ``site`` with the collector off, catch and drop ``expected``; return what it left.

    Returns the traceback summary, the ``__context__`` type and whether the
    caller's sentinel was freed without a collection.
    """
    refs: list[weakref.ref[_Sentinel]] = []
    enabled = gc.isenabled()
    gc.disable()
    try:
        try:
            site(refs)
        except expected as exc:
            entries, context = _summary(exc)
        else:  # pragma: no cover -- every site raises
            pytest.fail(f"{site.__name__} did not raise {expected.__name__}")
        assert len(refs) == 1
        freed = refs[0]() is None
    finally:
        if enabled:
            gc.enable()
    gc.collect()  # tidy up whatever a failing run left
    return entries, context, freed


def _assert_raised_at(entries: list[tuple[str, str, str]], function: str, line: str) -> None:
    """The traceback still shows the registry's raise site."""
    assert (_REGISTRY_FILE, function, line) in entries, entries


# ---------------------------------------------------------------------------
# A throw deferred in a masked thread
# ---------------------------------------------------------------------------


def _mask_exit(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    me = threading.get_ident()
    with _MASK:
        _throw_from_another_thread(me, Stop)


def _mask_exit_replacing(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    me = threading.get_ident()
    with _MASK:
        _throw_from_another_thread(me, Stop)
        raise ValueError("propagating as the mask ends")


def test_mask_exit_frees_the_caller_once_the_deferred_throw_is_dropped() -> None:
    """``_Mask.__exit__`` (``mask_``): the throw is delivered as the thread unmasks."""
    entries, context, freed = _raise_and_drop(_mask_exit, Stop)
    _assert_raised_at(entries, "__exit__", "raise deferred")
    assert context is None
    assert freed, "the deferred exception's traceback kept the caller's frame alive"


def test_mask_exit_replaces_the_propagating_exception_and_frees_the_caller() -> None:
    """GHC delivers the pending ``throwTo`` at the unmask, replacing what propagates.

    The replaced exception stays reachable as ``__context__``, as before.
    """
    entries, context, freed = _raise_and_drop(_mask_exit_replacing, Stop)
    _assert_raised_at(entries, "__exit__", "raise deferred")
    assert context is ValueError
    assert freed


def _masked_section_exit(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    lock = MaskedLock()
    me = threading.get_ident()
    with lock.masked():
        _throw_from_another_thread(me, Stop)


def test_masked_section_exit_frees_the_caller() -> None:
    """``_MaskedSection.__exit__`` (``withMVarMasked``): raised once the lock is released."""
    entries, context, freed = _raise_and_drop(_masked_section_exit, Stop)
    _assert_raised_at(entries, "__exit__", "raise deferred")
    assert context is None
    assert freed


class _HeldLock:
    """A lock that another thread holds until the test ends."""

    def __init__(self, lock: MaskedLock) -> None:
        self.lock = lock
        self._holding = threading.Event()
        self._release = threading.Event()
        self._thread = threading.Thread(target=self._hold, name="holder")

    def _hold(self) -> None:
        with self.lock:
            self._holding.set()
            self._release.wait(10)

    def __enter__(self) -> _HeldLock:
        self._thread.start()
        assert self._holding.wait(5)
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._release.set()
        self._thread.join(5)


def _waiting_acquire(masked: bool) -> Site:
    def site(refs: list[weakref.ref[_Sentinel]]) -> None:
        sentinel = _Sentinel()
        refs.append(weakref.ref(sentinel))
        me = threading.get_ident()
        lock = MaskedLock()
        with _HeldLock(lock):

            def throw_once_waiting() -> None:
                deadline = time.monotonic() + 5
                while me not in _mask_depth and time.monotonic() < deadline:
                    time.sleep(0.001)
                time.sleep(0.05)  # the owner is in the wait's slices
                _throw_to(me, Stop())

            thrower = threading.Thread(target=throw_once_waiting, name="thrower")
            thrower.start()
            try:
                if masked:
                    with lock.masked():
                        pass  # pragma: no cover -- the wait is interrupted
                else:
                    with lock:
                        pass  # pragma: no cover -- the wait is interrupted
            finally:
                thrower.join(5)

    site.__name__ = f"waiting_acquire_{'masked' if masked else 'plain'}"
    return site


@pytest.mark.parametrize("masked", [True, False], ids=["masked", "plain"])
def test_an_interrupted_wait_frees_the_caller(masked: bool) -> None:
    """``_acquire_interruptibly``: a ``takeMVar`` that blocks under ``mask`` is interruptible.

    The owner waits for a lock another thread holds; the throw deferred
    meanwhile ends the wait without the lock (GHC base ``mask``).
    """
    entries, context, freed = _raise_and_drop(_waiting_acquire(masked), Stop)
    _assert_raised_at(entries, "_acquire_interruptibly", "raise deferred")
    assert context is None
    assert freed


def _signal_during_wait(masked: bool) -> Site:
    """A signal handler ends the wait while a throw is deferred: the deferred one wins."""

    def site(refs: list[weakref.ref[_Sentinel]]) -> None:
        sentinel = _Sentinel()
        refs.append(weakref.ref(sentinel))
        me = threading.get_ident()
        lock = MaskedLock()

        def handler(signum: int, frame: object) -> None:
            # Runs in this (masked) thread: the helper's throw is deferred.
            _throw_from_another_thread(me, Stop)
            raise Interrupt

        previous = signal.signal(signal.SIGUSR1, handler)
        try:
            with _HeldLock(lock):

                def signal_once_waiting() -> None:
                    deadline = time.monotonic() + 5
                    while me not in _mask_depth and time.monotonic() < deadline:
                        time.sleep(0.001)
                    time.sleep(0.05)
                    signal.pthread_kill(me, signal.SIGUSR1)

                sender = threading.Thread(target=signal_once_waiting, name="signaller")
                sender.start()
                try:
                    if masked:
                        with lock.masked():
                            pass  # pragma: no cover -- the wait is interrupted
                    else:
                        with lock:
                            pass  # pragma: no cover -- the wait is interrupted
                finally:
                    sender.join(5)
        finally:
            signal.signal(signal.SIGUSR1, previous)

    site.__name__ = f"signal_during_wait_{'masked' if masked else 'plain'}"
    return site


@pytest.mark.skipif(not hasattr(signal, "pthread_kill"), reason="needs pthread_kill")
@pytest.mark.parametrize("masked", [True, False], ids=["masked", "plain"])
def test_a_wait_ended_by_another_exception_raises_the_deferred_one_and_frees_the_caller(
    masked: bool,
) -> None:
    """``_MaskedSection.__enter__`` / ``MaskedLock.__enter__``: their ``except`` branch.

    Something other than the deferred throw ends the wait (here a signal
    handler, which runs in the masked thread as GHC's would not); the
    deferred throw is then delivered at the unmask and replaces it.
    """
    if threading.current_thread() is not threading.main_thread():  # pragma: no cover
        pytest.skip("signal handlers run in the main thread only")
    entries, context, freed = _raise_and_drop(_signal_during_wait(masked), Stop)
    _assert_raised_at(entries, "__enter__", "raise deferred")
    assert context is Interrupt
    assert freed


class _LockThatDefersAThrow:
    """A lock whose free acquire coincides with a throw: the throw is deferred meanwhile.

    Stands in for the window between ``MaskedLock.__enter__``'s mask and its
    ``restore``, where a ``throwTo`` is deferred while a free lock is taken.
    """

    def __init__(self, target: int) -> None:
        self._target = target
        self._inner = threading.Lock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        _throw_from_another_thread(self._target, Stop)
        return self._inner.acquire(blocking, timeout)

    def release(self) -> None:
        self._inner.release()

    def locked(self) -> bool:
        return self._inner.locked()

    def __exit__(self, *exc_info: object) -> None:  # pragma: no cover -- the body never runs
        self._inner.release()


def _restore_after_free_acquire(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    lock = MaskedLock()
    lock._lock = _LockThatDefersAThrow(threading.get_ident())  # type: ignore[assignment]
    try:
        with lock:
            pass  # pragma: no cover -- the throw arrives at restore
    finally:
        assert not lock.locked(), "onException did not release"
        del lock


def test_a_throw_deferred_during_a_free_acquire_frees_the_caller() -> None:
    """``MaskedLock.__enter__`` at ``restore`` (``withMVar``): delivered; ``onException`` releases."""
    entries, context, freed = _raise_and_drop(_restore_after_free_acquire, Stop)
    _assert_raised_at(entries, "__enter__", "raise deferred")
    assert context is None
    assert freed


# ---------------------------------------------------------------------------
# A throw to the calling thread, and the registry's own rethrows
# ---------------------------------------------------------------------------


def _link_to_a_failed_thread(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    with with_registry() as registry:
        thread = registry.fork_thread("crasher", _crash)
        del registry
        thread._done.wait(5)  # type: ignore[attr-defined]
        link(thread)  # the failure is thrown to this thread at once


def _crash() -> None:
    raise ZeroDivisionError("boom")


def _crash_soon() -> None:
    time.sleep(0.05)  # after the owner is in its ``try``
    raise ZeroDivisionError("boom")


def test_link_to_a_failed_thread_frees_the_caller() -> None:
    """``_throw_to`` to the calling thread raises at once (``throwTo`` to ``myThreadId``).

    ``link`` on a thread that has already failed throws its failure to the
    caller from the caller itself (MA:452-473).
    """
    entries, context, freed = _raise_and_drop(_link_to_a_failed_thread, ExceptionInLinkedThread)
    _assert_raised_at(entries, "_throw_to", "raise exc")
    assert freed


def _free_raising(n: int) -> None:
    raise Stop if n else ValueError("sync")


def _release_all_failing(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    with with_registry() as registry:
        for n in range(2):
            registry.allocate(lambda _rid, n=n: n, _free_raising)
        try:
            registry.release_all()
        finally:
            del registry


def test_a_rethrown_release_failure_frees_the_caller() -> None:
    """``releaseResources`` (RR:703-731) rethrows one failure, an asynchronous one first."""
    entries, context, freed = _raise_and_drop(_release_all_failing, Stop)
    _assert_raised_at(entries, "_release_all_by", "raise (asynchronous or failures)[0]")
    assert freed


def _close_failing(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    with with_registry() as registry:
        registry.allocate(lambda _rid: 1, _free_raising)
        del registry


def test_a_failure_of_the_close_frees_the_caller() -> None:
    """``withRegistry`` (RR:733-737): a release failure of the close is raised on exit."""
    entries, context, freed = _raise_and_drop(_close_failing, Stop)
    # M7.7.12f row 19: with_registry's exit runs masked in _exit_masked, which raises it.
    _assert_raised_at(entries, "_exit_masked", "raise outcome")
    assert freed


def _swallowed_linked_failure(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    with with_registry() as registry:
        registry.fork_linked_thread("crasher", _crash_soon)
        del registry
        try:
            time.sleep(5)
        except ExceptionInLinkedThread:
            pass  # swallowed: raised again on leaving the block


def test_a_swallowed_linked_failure_raised_on_exit_frees_the_caller() -> None:
    """``withRegistry``: a linked failure the block swallowed is raised once the registry closes.

    (vibe-only re-raise; recorded in docs/specs/gaps/block_production.md.)
    """
    entries, context, freed = _raise_and_drop(_swallowed_linked_failure, ExceptionInLinkedThread)
    # M7.7.12f row 19: with_registry's exit runs masked in _exit_masked, which raises it.
    _assert_raised_at(entries, "_exit_masked", "raise outcome")
    assert freed


def _linked_failure(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    with with_registry() as registry:
        registry.fork_linked_thread("crasher", _crash_soon)
        del registry
        time.sleep(5)  # pragma: no cover -- the failure lands here


def test_a_linked_failure_frees_the_owner_once_dropped() -> None:
    """``forkLinkedThread`` (RR:1538-1567): the failed thread keeps its exception, not the owner.

    The thread records the exception its body ended with (``_OSThread._run``,
    as an ``Async`` does), so that exception's traceback holds ``_run``'s
    frame. A local of that frame holding the thread, the exception or the
    delivery (which reaches the registry and its ``_first_failure``) would
    make a cycle that keeps the owner's frames, where the failure landed,
    alive after the owner dropped the failure.
    """
    entries, context, freed = _raise_and_drop(_linked_failure, ExceptionInLinkedThread)
    assert any(name == "_linked_failure" for _file, name, _line in entries), entries
    assert freed


def _wait_for_a_failed_thread(refs: list[weakref.ref[_Sentinel]]) -> None:
    sentinel = _Sentinel()
    refs.append(weakref.ref(sentinel))
    with with_registry() as registry:
        fork = registry.fork_thread
        del registry
        fork("crasher", _crash).wait_thread()  # no local of this frame holds the thread


def test_waiting_for_a_failed_thread_frees_the_caller() -> None:
    """``wait`` (MA): rethrows the exception the thread ended with.

    The thread keeps that exception (an ``Async`` keeps its result), so the
    caller's frames stay alive as long as the thread does; once both are
    dropped, nothing is left.
    """
    entries, context, freed = _raise_and_drop(_wait_for_a_failed_thread, ZeroDivisionError)
    _assert_raised_at(entries, "wait_thread", "raise exc")
    assert freed
