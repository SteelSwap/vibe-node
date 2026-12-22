"""Control.ResourceRegistry -- linked threads, allocated resources and ordered shutdown.

Contract module (M7 rework plan §2.2 and §2.3 #13), implemented by
m7.8.16. An exception in any linked thread or task is re-raised in the thread
that owns the registry, so the node process exits non-zero instead of running
on with a dead thread, as a Haskell node does when a ``forkLinkedThread``
thread dies.

Haskell sources. The first two are not vendored; they are cited at the
versions cardano-node 11.2.4 builds with (Hackage source tarballs, paths
inside them):

* ``RR`` = resource-registry 0.4.0.0, ``src/Control/ResourceRegistry.hs``
  (ouroboros-consensus 5.5.0.0 depends on ``resource-registry ^>=0.4``).
* ``MA`` = io-classes 1.8.0.1, ``src/Control/Monad/Class/MonadAsync.hs``
  (``link``, ``withAsync``, ``ExceptionInLinkedThread``, ``AsyncCancelled``).
* ``STM.hs`` = vendor/ouroboros-consensus/ouroboros-consensus/src/
  ouroboros-consensus/Ouroboros/Consensus/Util/STM.hs (the watchers).
* ``TopLevel.hs`` = vendor/cardano-node/cardano-node/src/Cardano/Node/
  Handlers/TopLevel.hs (how the node's exit status follows from the exception).

How the Haskell semantics map onto CPython
------------------------------------------

**Asynchronous exceptions.** ``throwTo`` becomes
``PyThreadState_SetAsyncExc``: the exception is raised in the target thread
at its next bytecode. A thread blocked in a C call (``Event.wait()`` without
a timeout, a socket read) sees it only when the call returns. The main thread
is woken at once: the first :func:`with_registry` entered by the main thread
installs a no-op ``SIGUSR2`` handler for the rest of the process (if
``SIGUSR2`` has no handler yet), and a delivery to the main thread sends it
``SIGUSR2`` so that its blocking call returns. cardano-node uses ``SIGHUP``,
``SIGTERM`` and ``SIGINT``, and its diffusion layer ``SIGUSR1`` (the peer
state dump, vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/
Diffusion/Handlers.hs:58-61); nothing uses ``SIGUSR2``. ``vibe.core.stm.atomically``
is woken too (``vibe.core.stm.wake_retrying``), so a thread waiting in STM
``retry`` sees the exception at once.

**Asynchronous exceptions are ``SystemExit`` subclasses.** Haskell's
``ExceptionInLinkedThread`` and ``AsyncCancelled`` are asynchronous
exceptions (MA:447-449): handlers for ordinary exceptions do not catch them.
``SystemExit`` is the only Python exception family that ``except Exception``
misses *and* that asyncio re-raises out of tasks, callbacks and
``asyncio.run``. The exception's ``code`` gives the exit status the Haskell
node gives (TopLevel.hs:135-161, 190-195): ``0`` when the linked thread
exited with ``ExitSuccess`` (``SystemExit(0)`` or ``SystemExit()``),
otherwise the exception's text, which Python prints before exiting with
status 1.

**Threads are daemon threads.** GHC ends every other thread when ``main``
returns; Python's ``daemon=True`` does the same. What the node lacked was the
link, not a non-daemon flag.

**Cancellation is bounded.** ``cancelThread`` waits for the thread to end
(RR:1278-1279). A CPython thread blocked in a C call cannot be interrupted, so
:meth:`Thread.cancel_thread` waits at most :data:`THREAD_CANCEL_GRACE_S`, and
closing a registry waits at most that long for all of its threads together.
A thread still running after that is abandoned and ends with the process.
Without the bound, one thread blocked in a socket read would keep a crashed
node alive.

**No masking.** Haskell allocates and closes with asynchronous exceptions
masked. CPython cannot mask, so the registry defers instead: once its owner
starts closing it, failures of its linked threads are recorded, not thrown,
and :func:`with_registry` raises the first one after closing. Releasing goes
on past an exception raised during a release, as ``releaseResources`` does
(RR:703-731). CPython also cannot interrupt a commit in
``vibe.core.stm.atomically``: an asynchronous exception can land between two
TVar writes, so state left by an interrupted owner must not be persisted on
the way out.

**A swallowed failure is raised again (vibe-only).** Haskell's ``linkTo``
throws once (RR:1538-1582); an owner that catches the exception and carries
on keeps running. vibe re-raises the registry's first linked failure when the
:func:`with_registry` block exits, unless it is already propagating, so a
stray ``except BaseException`` cannot keep a node with a dead thread alive
(recorded in ``docs/specs/gaps/block_production.md``).

**asyncio.** Haskell has only threads. vibe also runs asyncio event loops, so
:meth:`ResourceRegistry.fork_linked_task` links asyncio tasks with the same
semantics. It is the only member without a Haskell counterpart; the
deviation is recorded in ``docs/specs/gaps/block_production.md`` and was
approved on 2026-12-21. The bounded cancel and the re-raise above are
recorded there too.

**STM readers.** A :class:`Watcher`'s ``w_reader`` is an STM action; in vibe
it is a function of a ``vibe.core.stm.Transaction`` (typed ``Any``: a
contract imports ``vibe.core.stm`` only inside functions).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import signal
import sys
import threading
import time
import traceback
from collections.abc import Callable, Coroutine
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, NoReturn, Protocol

__haskell_api__ = "Control.ResourceRegistry"

__all__ = [
    "THREAD_CANCEL_GRACE_S",
    "AsyncCancelled",
    "Context",
    "ExceptionInLinkedThread",
    "RegistryClosedException",
    "ResourceKey",
    "ResourceRegistry",
    "ResourceRegistryClosedFromWrongThread",
    "ResourceRegistryThreadException",
    "ResourceRegistryUsedFromUntrackedThread",
    "Thread",
    "Watcher",
    "fork_linked_watcher",
    "fork_linked_watcher_allocate",
    "fork_linked_watcher_finalize",
    "link",
    "with_async",
    "with_registry",
    "with_watcher",
]

THREAD_CANCEL_GRACE_S = 1.0
"""Seconds that cancelling waits for one thread, or for all of a registry's threads.

vibe-only: Haskell's ``cancelThread`` waits without bound (RR:1278-1279); see
the module docstring.
"""

_WAKE_SIGNAL = getattr(signal, "SIGUSR2", None)

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class AsyncCancelled(SystemExit):
    """The exception :meth:`Thread.cancel_thread` raises in the cancelled thread.

    A thread that ends with it does not take its registry down: links skip it.

    Haskell: ``Control.Concurrent.Async.AsyncCancelled``, re-exported by
    MA:14,45; links skip it via ``isCancel`` (MA:495-498, RR:1569-1572).
    """

    def __init__(self) -> None:
        super().__init__("AsyncCancelled")


class ExceptionInLinkedThread(SystemExit):
    """An exception from a linked thread, re-raised in the registry's owner.

    ``label`` names the linked thread: the label it was forked with, which is
    also its Python thread name (Haskell records ``show threadId``).
    ``exception`` is the original exception, also set as ``__cause__``.

    ``code`` is the process exit status if nothing catches it: ``0`` when the
    linked thread raised a plain ``SystemExit`` with status ``0`` or ``None``
    (TopLevel.hs:158-160 turns ``ExceptionInLinkedThread _ ExitSuccess`` into
    ``ExitSuccess``), otherwise this exception's text, which Python prints
    before exiting with status 1 (TopLevel.hs:161 rethrows to GHC's top
    handler, which does the same).

    Haskell: ``data ExceptionInLinkedThread = ExceptionInLinkedThread String
    SomeException``, an asynchronous exception (MA:437-449).
    """

    def __init__(self, label: str, exception: BaseException) -> None:
        exit_success = (
            isinstance(exception, SystemExit)
            and not isinstance(exception, (ExceptionInLinkedThread, AsyncCancelled))
            and exception.code in (None, 0)
        )
        super().__init__(
            0
            if exit_success
            else f"ExceptionInLinkedThread {label!r} {_show_exception(exception)}"
        )
        self.label = label
        self.exception = exception
        self.__cause__ = exception


def _show_exception(exception: BaseException) -> str:
    """``repr(exception)``, or a fallback if its ``__repr__`` raises.

    The text is built in the dying thread while it delivers its failure; an
    error here would lose the failure and leave the node running.
    """
    try:
        return repr(exception)
    except Exception:
        return f"<{type(exception).__qualname__}: repr failed>"


@dataclass(frozen=True, slots=True)
class Context:
    """Where a registry or resource was created: call stack, thread id and label.

    Haskell: ``data Context m = Context { contextCallStack, contextThreadId,
    contextThreadLabel }`` (RR:1504-1512), filled by ``captureContext``
    (RR:1525-1529).
    """

    context_call_stack: traceback.StackSummary = field(repr=False)
    context_thread_id: int
    context_thread_label: str | None


def _capture_context() -> Context:
    stack = traceback.extract_stack(sys._getframe(2), limit=6)
    return Context(stack, threading.get_ident(), threading.current_thread().name)


class RegistryClosedException(Exception):
    """An allocation in a registry that is already closed.

    Haskell: ``data RegistryClosedException = RegistryClosedException
    { registryClosedRegistryContext, registryClosedCloseCallStack,
    registryClosedAllocContext }`` (RR:581-600).
    """

    def __init__(
        self,
        registry_closed_registry_context: Context,
        registry_closed_close_call_stack: traceback.StackSummary,
        registry_closed_alloc_context: Context,
    ) -> None:
        super().__init__(
            "allocation in a closed registry (created in thread "
            f"{registry_closed_registry_context.context_thread_label!r}, allocating in "
            f"thread {registry_closed_alloc_context.context_thread_label!r})"
        )
        self.registry_closed_registry_context = registry_closed_registry_context
        self.registry_closed_close_call_stack = registry_closed_close_call_stack
        self.registry_closed_alloc_context = registry_closed_alloc_context


class ResourceRegistryThreadException(Exception):
    """A registry used from the wrong thread: a bug in the caller.

    Haskell: ``data ResourceRegistryThreadException`` (RR:1477-1496). Its two
    constructors are the subclasses below; both carry
    ``resource_registry_created_in`` and ``resource_registry_used_in``.
    """

    def __init__(
        self, resource_registry_created_in: Context, resource_registry_used_in: Context
    ) -> None:
        super().__init__(
            f"{type(self).__name__}: registry created in thread "
            f"{resource_registry_created_in.context_thread_label!r}, used in thread "
            f"{resource_registry_used_in.context_thread_label!r}"
        )
        self.resource_registry_created_in = resource_registry_created_in
        self.resource_registry_used_in = resource_registry_used_in


class ResourceRegistryUsedFromUntrackedThread(ResourceRegistryThreadException):
    """Allocation or release from a thread that is neither the owner nor forked by the registry.

    Haskell: constructor ``ResourceRegistryUsedFromUntrackedThread``
    (RR:1478-1486), thrown by ``ensureKnownThread`` (RR:1451-1472).
    """


class ResourceRegistryClosedFromWrongThread(ResourceRegistryThreadException):
    """``close_registry`` or ``release_all`` from a thread other than the owner.

    Haskell: constructor ``ResourceRegistryClosedFromWrongThread``
    (RR:1487-1493), thrown by ``releaseAllBy`` (RR:657-671).
    """


_ASYNC = (ExceptionInLinkedThread, AsyncCancelled)

# ---------------------------------------------------------------------------
# throwTo
# ---------------------------------------------------------------------------

# Reentrant: an asynchronous exception can arrive while a thread holds it.
_pending_lock = threading.RLock()
_pending: dict[int, BaseException] = {}


class _AsyncExceptionCarrier(BaseException):
    """Raised by CPython in the target thread; turns into the pending exception.

    ``PyThreadState_SetAsyncExc`` takes an exception *class* and instantiates
    it in the target thread; ``__new__`` returns the instance that
    :func:`_throw_to` left for that thread.
    """

    def __new__(cls, *args: object) -> BaseException:  # type: ignore[misc]
        with _pending_lock:
            exc = _pending.pop(threading.get_ident(), None)
        return exc if exc is not None else RuntimeError("stray asynchronous exception")


_set_async_exc = ctypes.pythonapi.PyThreadState_SetAsyncExc


def _throw_to(ident: int, exc: BaseException) -> None:
    """``throwTo``: raise ``exc`` in thread ``ident`` (at once if it is this thread).

    Throwing to a thread that has ended does nothing, as in Haskell.
    """
    if ident == threading.get_ident():
        raise exc
    with _pending_lock:
        _pending[ident] = exc
    if _set_async_exc(ctypes.c_ulong(ident), ctypes.py_object(_AsyncExceptionCarrier)) == 0:
        with _pending_lock:
            _pending.pop(ident, None)
        return
    main = threading.main_thread().ident
    if ident == main and _wake_installed and _WAKE_SIGNAL is not None:
        signal.pthread_kill(main, _WAKE_SIGNAL)
    from vibe.core.stm import wake_retrying

    wake_retrying()


def _clear_async_exc(ident: int) -> None:
    """Drop the exception :func:`_throw_to` left pending for thread ``ident``, if any."""
    _set_async_exc(ctypes.c_ulong(ident), None)
    with _pending_lock:
        _pending.pop(ident, None)


_wake_lock = threading.Lock()
_wake_installed = False


def _wake(signum: int, frame: object) -> None:
    """No-op ``SIGUSR2`` handler: it only makes the main thread's blocking call return."""


def _install_main_wake() -> None:
    """Install the wake handler, once per process, if ``SIGUSR2`` is unhandled.

    Only the main thread can install it. It stays installed: restoring the
    default action (terminate) could kill the process if a wake signal were
    still in flight.
    """
    global _wake_installed
    if _WAKE_SIGNAL is None or threading.current_thread() is not threading.main_thread():
        return
    with _wake_lock:
        if not _wake_installed and signal.getsignal(_WAKE_SIGNAL) is signal.SIG_DFL:
            signal.signal(_WAKE_SIGNAL, _wake)
            _wake_installed = True


# ---------------------------------------------------------------------------
# Threads
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResourceKey:
    """Handle to a resource allocated in a registry, used to release it early.

    ``resource_id`` is the ``ResourceId``: 1 for a registry's first resource,
    then counting up (RR:432-435, ``initState`` RR:617-627).

    Haskell: ``data ResourceKey m = ResourceKey !(ResourceRegistry m)
    !ResourceId`` (RR:418); the registry is the one whose ``release`` is called.
    """

    resource_id: int


class Thread[A](Protocol):
    """A thread forked in a registry; it is cancelled when the registry closes.

    Haskell: ``Control.ResourceRegistry.Thread m a`` with ``cancelThread`` and
    ``waitThread`` (RR:1259-1289).
    """

    @property
    def thread_label(self) -> str:
        """The label given when the thread was forked."""
        ...

    def cancel_thread(self) -> None:
        """``cancelThread``: cancel the thread and wait for it to terminate."""
        ...

    def wait_thread(self) -> A:
        """``waitThread``: wait for the result; re-raises the thread's exception."""
        ...


_NEW, _IN_BODY, _DONE = 0, 1, 2


class _OSThread[A]:
    """A daemon thread with ``Async`` semantics: a result, ``cancel`` and ``link``.

    The body's outcome is recorded and never reaches ``threading.excepthook``.
    ``on_start`` and ``on_exit`` run in the thread around the body (the
    registry uses them to track the thread, RR:1330-1359).

    A cancel is thrown only while the body runs, under ``_lock``; a cancel
    requested before that stops the body from running at all. Every step of
    ``_run`` that a thrown cancel can reach is inside its ``try``.
    """

    def __init__(
        self,
        label: str,
        body: Callable[[], A],
        on_start: Callable[[], None] | None = None,
        on_exit: Callable[[], None] | None = None,
    ) -> None:
        self._label = label
        self._body = body
        self._on_start = on_start
        self._on_exit = on_exit
        self._lock = threading.Lock()
        self._state = _NEW
        self._cancel_requested = False
        self._cancel_thrown = False
        self._done = threading.Event()
        self._result: A | None = None
        self._exception: BaseException | None = None
        self._links: list[Callable[[BaseException], None]] = []
        self._thread = threading.Thread(target=self._run, name=label, daemon=True)

    def start(self) -> None:
        self._thread.start()

    @property
    def thread_label(self) -> str:
        return self._label

    def _run(self) -> None:
        result: A | None = None
        exception: BaseException | None = None
        entered = False
        while True:
            try:
                if not entered:
                    entered = True
                    with self._lock:
                        cancelled = self._cancel_requested
                        if not cancelled:
                            self._state = _IN_BODY
                    if cancelled:
                        exception = AsyncCancelled()
                    else:
                        try:
                            if self._on_start is not None:
                                self._on_start()
                            result = self._body()
                        except BaseException as exc:  # recorded and linked, as an Async does
                            exception = exc
                with self._lock:
                    self._state = _DONE
                    thrown = self._cancel_thrown
                if thrown:  # it may not have arrived yet
                    _clear_async_exc(threading.get_ident())
                break
            except AsyncCancelled as arrived:  # a cancel thrown as the body ended
                entered = True
                if exception is None:
                    exception = arrived
        self._result, self._exception = result, exception
        try:
            if self._on_exit is not None:
                self._on_exit()
        finally:
            with self._lock:
                self._done.set()
                links, self._links = self._links, []
            if exception is not None and not isinstance(exception, AsyncCancelled):
                for deliver in links:
                    deliver(exception)

    def add_link(self, deliver: Callable[[BaseException], None]) -> None:
        """Call ``deliver(exc)`` when the thread ends with an exception other than a cancel.

        If it already has, deliver now: linking after the failure still
        raises (RR:1438-1441).
        """
        with self._lock:
            if not self._done.is_set():
                self._links.append(deliver)
                return
        exc = self._exception
        if exc is not None and not isinstance(exc, AsyncCancelled):
            deliver(exc)

    def cancel_thread(self, deadline: float | None = None) -> None:
        """``uninterruptibleCancel``: raise :class:`AsyncCancelled` in the thread and wait.

        Waits until ``deadline`` (a ``time.monotonic()`` value), by default
        :data:`THREAD_CANCEL_GRACE_S` from now.
        """
        if deadline is None:
            deadline = time.monotonic() + THREAD_CANCEL_GRACE_S
        with self._lock:
            if self._state != _DONE and not self._cancel_requested:
                self._cancel_requested = True
                ident = self._thread.ident
                if self._state == _IN_BODY and ident is not None:
                    # Under the lock, so that _run sees _cancel_thrown only
                    # once the exception is pending and can clear it.
                    self._cancel_thrown = True
                    _throw_to(ident, AsyncCancelled())
        self._done.wait(max(0.0, deadline - time.monotonic()))

    def wait_thread(self) -> A:
        self._done.wait()
        if self._exception is not None:
            raise self._exception
        return self._result  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# The registry
# ---------------------------------------------------------------------------


class ResourceRegistry(Protocol):
    """A scope owning resources and threads, released in reverse order on close.

    Semantics (resource-registry):

    * resources are released in the reverse order of allocation, once each,
      when the registry closes or when released early by key (RR:389-391,
      673-701);
    * a thread forked with :meth:`fork_linked_thread` is cancelled on close,
      and if it terminates with an exception that exception is re-raised in
      the registry's owner thread as :class:`ExceptionInLinkedThread`
      (RR:1425-1449, 1538-1567);
    * a closed registry refuses new allocations (RR:581-600);
    * only the owner and the threads the registry forked may allocate or
      release (RR:1451-1472), and only the owner may close it (RR:657-671).

    Haskell: ``data ResourceRegistry m = ResourceRegistry { registryContext,
    registryState }`` (RR:304-310).
    """

    def allocate[R](
        self, alloc: Callable[[int], R], free: Callable[[R], None]
    ) -> tuple[ResourceKey, R]:
        """``allocate``: run ``alloc`` and register ``free`` to run at close.

        ``alloc`` receives the new resource's ``ResourceId`` (an ``int``;
        ouroboros-consensus ignores it, e.g. ``allocate registry (const
        allocater) finalizer`` at STM.hs:185). If the registry closed while
        ``alloc`` ran, ``free`` runs at once and :class:`RegistryClosedException`
        is raised (RR:1096-1153).
        """
        ...

    def release(self, key: ResourceKey) -> None:
        """``release``: free the resource now (no-op if already freed) (RR:1181-1188)."""
        ...

    def unsafe_release(self, key: ResourceKey) -> None:
        """``unsafeRelease``: ``release`` without checking the caller's thread (RR:1202-1216)."""
        ...

    def release_all(self) -> None:
        """``releaseAll``: free every resource, newest first, leaving the registry open.

        Owner thread only (RR:1221-1225, 657-671).
        """
        ...

    def fork_thread[A](self, label: str, body: Callable[[], A]) -> Thread[A]:
        """``forkThread``: a thread owned by the registry, not linked (RR:1312-1359)."""
        ...

    def fork_linked_thread[A](self, label: str, body: Callable[[], A]) -> Thread[A]:
        """``forkLinkedThread``: a thread owned by and linked to the registry.

        Its exception is re-raised in the registry's owner (RR:1431-1449).
        Used for every long-running node thread (forging, mempool sync,
        ChainSel, network).
        """
        ...

    def fork_linked_task[A](
        self,
        loop: asyncio.AbstractEventLoop,
        label: str,
        coro: Coroutine[Any, Any, A],
    ) -> asyncio.Task[A]:
        """vibe-only: an asyncio task on ``loop``, linked like :meth:`fork_linked_thread`.

        No Haskell counterpart (Haskell has no event loops); module docstring.
        Releasing the task, or closing the registry, cancels it.
        """
        ...

    def close_registry(self) -> None:
        """``closeRegistry``: cancel the threads, then free the resources, newest first.

        Owner thread only; a no-op if already closed (RR:648-701).
        """
        ...


@dataclass(slots=True)
class _Resource:
    context: Context
    release: Callable[[], object]


def _on_loop(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


class _Registry:
    """The implementation of :class:`ResourceRegistry` (``RegistryState``, RR:347-383)."""

    def __init__(self) -> None:
        self._context = _capture_context()
        self._lock = threading.Lock()
        self._known_threads: set[int] = set()
        # registryReleaseThreads, keyed by ResourceId so that threads that
        # have ended drop out (Haskell keeps their no-op entries).
        self._release_threads: dict[int, _OSThread[Any]] = {}
        self._resources: dict[int, _Resource] = {}  # insertion order = age
        self._next_key = 1
        self._closed: traceback.StackSummary | None = None
        self._closing = False
        self._first_failure: ExceptionInLinkedThread | None = None
        self._failure_thrown = False

    @property
    def owner(self) -> int:
        """``registryThread`` (RR:1074-1075)."""
        return self._context.context_thread_id

    # -- helpers ------------------------------------------------------------

    def _ensure_known_thread(self, context: Context) -> None:
        tid = context.context_thread_id
        if tid == self.owner:
            return
        with self._lock:
            known = tid in self._known_threads
        if not known:
            raise ResourceRegistryUsedFromUntrackedThread(self._context, context)

    def _throw_registry_closed(self, context: Context) -> NoReturn:
        assert self._closed is not None
        raise RegistryClosedException(self._context, self._closed, context)

    def _remove(self, rid: int) -> _Resource | None:
        with self._lock:
            self._release_threads.pop(rid, None)
            return self._resources.pop(rid, None)

    def _deliver(self, label: str, exc: BaseException) -> None:
        """``linkTo (registryThread rr)``: throw to the owner (RR:1425-1426, 1538-1567).

        Only the first failure is thrown; while the registry is closing it is
        kept for :func:`with_registry` to raise.
        """
        failure = ExceptionInLinkedThread(label, exc)
        with self._lock:
            if self._first_failure is not None:
                return
            self._first_failure = failure
            if self._closing:
                return
            # Under the lock, so that with_registry sees _failure_thrown only
            # once the exception is pending and can clear it.
            self._failure_thrown = True
            _throw_to(self.owner, failure)

    # -- allocation ---------------------------------------------------------

    def _allocate_with[R](
        self, context: Context, alloc: Callable[[int], R], free: Callable[[R], object]
    ) -> tuple[ResourceKey, R]:
        """``allocateEither`` (RR:1109-1153)."""
        self._ensure_known_thread(context)
        with self._lock:
            if self._closed is not None:
                self._throw_registry_closed(context)
            key = self._next_key
            self._next_key += 1
        a = alloc(key)
        with self._lock:
            inserted = self._closed is None
            if inserted:
                self._resources[key] = _Resource(context, lambda: free(a))
        if not inserted:
            free(a)
            self._throw_registry_closed(context)
        return ResourceKey(key), a

    def allocate[R](
        self, alloc: Callable[[int], R], free: Callable[[R], None]
    ) -> tuple[ResourceKey, R]:
        return self._allocate_with(_capture_context(), alloc, free)

    def release(self, key: ResourceKey) -> None:
        self._ensure_known_thread(_capture_context())
        self.unsafe_release(key)

    def unsafe_release(self, key: ResourceKey) -> None:
        resource = self._remove(key.resource_id)
        if resource is not None:
            resource.release()

    # -- closing ------------------------------------------------------------

    def _release_all_by(self, close: bool) -> None:
        """``releaseAllBy`` then ``unsafeReleaseAllBy`` (RR:657-701)."""
        context = _capture_context()
        if context.context_thread_id != self.owner:
            raise ResourceRegistryClosedFromWrongThread(self._context, context)
        failures: list[BaseException] = []
        # The threads first, newest first, within one shared deadline.
        deadline = time.monotonic() + THREAD_CANCEL_GRACE_S
        with self._lock:
            threads = list(reversed(self._release_threads.items()))
        for rid, thread in threads:
            try:
                self._remove(rid)
                thread.cancel_thread(deadline)
            except BaseException as exc:  # rethrown below, as releaseResources does
                failures.append(exc)
        with self._lock:
            already_closed = self._closed is not None
            if not already_closed and close:
                self._closed = context.context_call_stack
            keys = [] if already_closed else list(reversed(self._resources))
        for rid in keys:
            try:
                self.unsafe_release(ResourceKey(rid))
            except BaseException as exc:  # rethrown below
                failures.append(exc)
        if failures:
            # releaseResources prefers asynchronous exceptions (RR:719-731).
            asynchronous = [e for e in failures if not isinstance(e, Exception)]
            raise (asynchronous or failures)[0]

    def release_all(self) -> None:
        self._release_all_by(close=False)

    def close_registry(self) -> None:
        self._release_all_by(close=True)

    # -- threads and tasks --------------------------------------------------

    def _fork[A](self, label: str, body: Callable[[], A], linked: bool) -> _OSThread[A]:
        """``forkThread`` (RR:1312-1359), plus ``linkToRegistry`` when ``linked``."""
        context = _capture_context()

        def alloc(rid: int) -> _OSThread[A]:
            def on_start() -> None:
                with self._lock:
                    self._known_threads.add(threading.get_ident())

            def on_exit() -> None:
                with self._lock:
                    self._known_threads.discard(threading.get_ident())
                self._remove(rid)

            return _OSThread(label, body, on_start=on_start, on_exit=on_exit)

        key, thread = self._allocate_with(context, alloc, lambda t: t.cancel_thread())
        with self._lock:
            self._release_threads[key.resource_id] = thread
        if linked:
            thread.add_link(lambda exc: self._deliver(label, exc))
        # Started only once registered, so it cannot end before it is tracked.
        thread.start()
        return thread

    def fork_thread[A](self, label: str, body: Callable[[], A]) -> Thread[A]:
        return self._fork(label, body, linked=False)

    def fork_linked_thread[A](self, label: str, body: Callable[[], A]) -> Thread[A]:
        return self._fork(label, body, linked=True)

    def fork_linked_task[A](
        self,
        loop: asyncio.AbstractEventLoop,
        label: str,
        coro: Coroutine[Any, Any, A],
    ) -> asyncio.Task[A]:
        context = _capture_context()
        done = threading.Event()
        state: dict[str, Any] = {"rid": None, "done": False}

        def on_done(task: asyncio.Task[A]) -> None:
            done.set()
            with self._lock:
                state["done"] = True
                rid = state["rid"]
            if rid is not None:
                self._remove(rid)
            if not task.cancelled() and (exc := task.exception()) is not None:
                self._deliver(label, exc)

        def create() -> asyncio.Task[A]:
            task = loop.create_task(coro, name=label)
            task.add_done_callback(on_done)
            return task

        def alloc(rid: int) -> asyncio.Task[A]:
            with self._lock:
                state["rid"] = rid
            if _on_loop(loop) or not loop.is_running():
                return create()
            created: concurrent.futures.Future[asyncio.Task[A]] = concurrent.futures.Future()

            def run() -> None:
                try:
                    created.set_result(create())
                except BaseException as exc:
                    created.set_exception(exc)

            loop.call_soon_threadsafe(run)
            return created.result()

        def free(task: asyncio.Task[A]) -> None:
            if task.done():
                return
            if _on_loop(loop) or not loop.is_running():
                task.cancel()
                return
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:  # the loop has closed
                return
            done.wait(THREAD_CANCEL_GRACE_S)

        key, task = self._allocate_with(context, alloc, free)
        with self._lock:
            finished = state["done"]
        if finished:
            self._remove(key.resource_id)
        return task


class _WithRegistry(AbstractContextManager[ResourceRegistry]):
    def __enter__(self) -> ResourceRegistry:
        import vibe.core.stm  # noqa: F401 -- loaded now, not first by _throw_to under a lock

        self._registry = _Registry()
        _install_main_wake()
        return self._registry

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        registry = self._registry
        # Stop deliveries; drop a thrown failure that has not arrived yet (it
        # is raised below instead). A delivery may land while we do this.
        while True:
            try:
                with registry._lock:
                    registry._closing = True
                    thrown = registry._failure_thrown
                if thrown:
                    _clear_async_exc(registry.owner)
                break
            except ExceptionInLinkedThread as arrived:
                if arrived is not registry._first_failure:
                    raise
        close_exc: BaseException | None = None
        try:
            registry.close_registry()
        except BaseException as e:
            close_exc = e
        failure = registry._first_failure
        if failure is not None and not (_in_chain(exc, failure) or _in_chain(close_exc, failure)):
            # Haskell delivers the pending throwTo once closeRegistry's mask
            # ends, so the linked failure replaces whatever was propagating.
            failure.__context__ = close_exc or exc
            raise failure
        if close_exc is not None:
            raise close_exc
        return False


def _in_chain(exc: BaseException | None, target: BaseException) -> bool:
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if exc is target:
            return True
        seen.add(id(exc))
        exc = exc.__context__ or exc.__cause__
    return False


def with_registry() -> AbstractContextManager[ResourceRegistry]:
    """``withRegistry``: a registry for the ``with`` block, closed on exit (RR:733-737).

    The owner is the thread that enters the block. A linked thread's failure
    is raised there as :class:`ExceptionInLinkedThread`; if it arrives while
    the block is already leaving (normally or with another exception), it is
    raised once the registry is closed. If the block caught and swallowed it,
    it is raised again on exit (vibe-only; module docstring).
    """
    return _WithRegistry()


def link(thread: Thread[Any]) -> None:
    """``link``: re-raise ``thread``'s exception in the calling thread.

    ``thread`` must come from this module (a registry or :func:`with_async`).
    A cancelled thread does not raise (MA:452-454).

    Haskell: ``Control.Monad.Class.MonadAsync.link`` (MA:452-473).
    """
    if not isinstance(thread, _OSThread):
        raise TypeError(f"link needs a thread from vibe.core.resource_registry, got {thread!r}")
    target = threading.get_ident()
    label = thread.thread_label
    thread.add_link(lambda exc: _throw_to(target, ExceptionInLinkedThread(label, exc)))


def _with_async[A, B](label: str, action: Callable[[], A], inner: Callable[[Thread[A]], B]) -> B:
    thread = _OSThread(label, action)
    thread.start()
    try:
        return inner(thread)
    finally:
        thread.cancel_thread()


def with_async[A, B](action: Callable[[], A], inner: Callable[[Thread[A]], B]) -> B:
    """``withAsync``: run ``action`` in a thread for the duration of ``inner``, then cancel it.

    Haskell: ``Control.Monad.Class.MonadAsync.withAsync`` (MA:227-230).
    """
    return _with_async("withAsync", action, inner)


# ---------------------------------------------------------------------------
# Watchers (Ouroboros.Consensus.Util.STM)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Watcher[A, FP]:
    """A thread spec that watches an STM value and reacts when its fingerprint changes.

    Under load some intermediate values may be skipped: ``w_notify`` sees
    the latest value, not every change.

    Haskell: ``data Watcher m a fp = Watcher { wFingerprint, wInitial, wNotify, wReader }``
    (STM.hs:104-122).
    """

    w_fingerprint: Callable[[A], FP]
    w_initial: FP | None
    w_notify: Callable[[A], None]
    w_reader: Callable[[Any], A]


def _run_watcher[A, FP](watcher: Watcher[A, FP]) -> NoReturn:
    """``runWatcher`` (STM.hs:124-151) with ``blockUntilChanged`` (STM.hs:47-56)."""
    from vibe.core.stm import RetryTransaction, atomically

    fingerprint = watcher.w_fingerprint
    if watcher.w_initial is None:
        a = atomically(watcher.w_reader)
        watcher.w_notify(a)
        fp = fingerprint(a)
    else:
        fp = watcher.w_initial
    while True:

        def block_until_changed(tx: Any, fp: FP = fp) -> tuple[A, FP]:
            a = watcher.w_reader(tx)
            new_fp = fingerprint(a)
            if new_fp == fp:
                raise RetryTransaction
            return a, new_fp

        # STM's retry blocks without bound; atomically's default stops at 1000.
        a, fp = atomically(block_until_changed, max_retries=sys.maxsize)
        watcher.w_notify(a)


def fork_linked_watcher[A, FP](
    registry: ResourceRegistry, label: str, watcher: Watcher[A, FP]
) -> Thread[NoReturn]:
    """``forkLinkedWatcher``: run ``watcher`` forever in a linked thread.

    If ``w_initial`` is ``None`` the watcher first notifies with the current
    value; then it blocks until the fingerprint changes, notifies, repeats.

    Haskell: STM.hs:154-166 (``runWatcher`` STM.hs:124-151).
    """
    return registry.fork_linked_thread(label, lambda: _run_watcher(watcher))


def fork_linked_watcher_allocate[R, A, FP](
    registry: ResourceRegistry,
    label: str,
    allocater: Callable[[], R],
    finalizer: Callable[[R], None],
    watcher: Callable[[R], Watcher[A, FP]],
) -> Thread[NoReturn]:
    """``forkLinkedWatcherAllocate``: allocate a resource in the thread, then watch with it.

    The resource is finalized however the watcher ends. The node's forging
    thread uses it: the resource is the ``BlockForging`` (its KES key),
    finalized by ``finalize`` (NodeKernel.hs:539-570).

    Haskell: STM.hs:168-186.
    """

    def body() -> NoReturn:
        key, resource = registry.allocate(lambda _rid: allocater(), finalizer)
        try:
            _run_watcher(watcher(resource))
        finally:
            registry.release(key)

    return registry.fork_linked_thread(label, body)


def fork_linked_watcher_finalize[A, FP](
    registry: ResourceRegistry,
    label: str,
    watcher: Watcher[A, FP],
    finalizer: Callable[[], None],
) -> Thread[NoReturn]:
    """``forkLinkedWatcherFinalize``: a linked watcher thread that runs ``finalizer`` on exit.

    Haskell: STM.hs:188-202.
    """

    def body() -> NoReturn:
        try:
            _run_watcher(watcher)
        finally:
            finalizer()

    return registry.fork_linked_thread(label, body)


def with_watcher[A, FP, R](label: str, watcher: Watcher[A, FP], inner: Callable[[], R]) -> R:
    """``withWatcher``: run ``watcher`` in a linked ``with_async`` thread around ``inner``.

    Haskell: STM.hs:204-221.
    """

    def run_inner(thread: Thread[NoReturn]) -> R:
        link(thread)
        return inner()

    return _with_async(label, lambda: _run_watcher(watcher), run_inner)
