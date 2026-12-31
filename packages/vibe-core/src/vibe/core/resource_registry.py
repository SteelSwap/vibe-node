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
* ``RAWLock.hs`` = ouroboros-consensus/src/ouroboros-consensus/Ouroboros/
  Consensus/Util/MonadSTM/RAWLock.hs in the vendored ouroboros-consensus
  history at the parent of commit ``9913ef54b`` ("Use hackage ``rawlock``"),
  the in-tree source of the ``rawlock`` package the pin uses
  (``withWriteAccess`` RAWLock.hs:185-198 is a ``generalBracket``).
* ``bracket``, ``mask``, ``withMVar`` and ``withMVarMasked`` are GHC base's
  ``Control.Exception`` and ``Control.Concurrent.MVar`` (not vendored):
  ``bracket before after thing = mask $ \\restore -> do { a <- before;
  r <- restore (thing a) `onException` after a; _ <- after a; return r }``,
  and ``withMVar m io = mask $ \\restore -> do { a <- takeMVar m;
  b <- restore (io a) `onException` putMVar m a; putMVar m a; return b }``.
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

**Masking (m7.8.16b, VNODE-641).** CPython has no ``mask``, so this module
keeps one: a per-thread mask depth that only its own ``throwTo`` honours.
:func:`_throw_to` to a masked thread does not call
``PyThreadState_SetAsyncExc``; it leaves the exception pending, and the
thread raises it itself at its next unmasked point, as GHC delivers a
``throwTo`` to a masked thread once it unmasks (``mask``, base
``Control.Exception``). Entering a mask also takes back an exception already
thrown but not yet arrived, so that it cannot land inside. Masked code here
is the registry's own locked sections and the acquire and release of a
:class:`MaskedLock`, which store and kernel code use instead of a bare
``threading.Lock``: acquire and release masked, the body unmasked, as
``withMVar`` (``bracket``) and ``RAWLock.withWriteAccess`` (``generalBracket``)
do. So a linked failure can no longer leave such a lock held (#208's open
question 39). Under ``mask`` a *blocking* Haskell operation is still
interruptible; here only a :class:`MaskedLock` acquire that has to wait is,
polling every :data:`_ACQUIRE_POLL_S`. :meth:`ResourceRegistry.allocate`
runs ``alloc`` and the registration masked, as ``allocateEither`` does
(``mask_``, RR:1118-1153), so a throw lands either before the resource is made
or after it is registered, never in between, where nothing would free it
(m7.8.16b part c); like Haskell's, ``alloc`` must therefore be fast or block
only in an interruptible wait. :func:`masked` (``mask_``) and
:func:`general_bracket` (``generalBracket``) are the public masked sections
(m7.8.7c): ``vibe.core.stm.with_tmvar_and`` and the mempool's FIFO locks run
on them, and a masked thread blocked in an STM ``retry`` is interruptible
there, as GHC's ``retry`` is under ``mask`` (``vibe.core.stm.atomically``
raises the deferred throw instead of waiting, and :func:`_throw_to` wakes the
retrying transactions for a deferred throw too). Everything else is
unmasked, as before: STM commits (an
exception can land between two TVar writes of ``vibe.core.stm.atomically``,
so state left by an interrupted owner must not be persisted on the way out)
and signal handlers (a handler that raises, such as SIGINT's default, can
still land just after a lock's acquire). The bookkeeping takes no lock (a
global one starves throwers under the GIL); it relies on the GIL making each
dict and set step atomic, so it needs a GIL build of CPython. The carrier
CPython raises in the target takes its exception masked as well, so two
throws racing to one thread bring one exception (the second), never a
carrier with nothing in flight. Closing is masked, as ``closeRegistry`` and
``releaseAllHelper`` are (``mask_``): a throw to the owner while it closes is
raised once every thread has been cancelled and waited for and every resource
freed. A step that a waiting :class:`MaskedLock` acquire lets a throw
interrupt is retried, so cancelling stays uninterruptible
(``uninterruptibleCancel``) and the throw cannot skip a thread. Failures of
the registry's own linked threads are not thrown at all once its owner starts
closing it: they are recorded, and :func:`with_registry` raises the first one
after closing. Releasing goes on past an exception raised during a release,
as ``releaseResources`` does (RR:703-731).

**An exception being handled keeps a throw waiting (m7.8.16c, VNODE-660).**
GHC runs every ``catch`` handler masked: ``generalBracket``'s handler runs the
release and then ``throwIO e``, and the next handler up is masked too, so a
``throwTo`` that arrives while a release cleans up after ``e`` waits until the
handler that catches ``e`` returns, and never arrives if the thread finishes
masked. network-mux relies on it to keep a mini-protocol's own failure
(``network-mux/src/Network/Mux.hs:1036-1047``). When an exception leaves a
:func:`general_bracket` with a throw deferred, the throw is *held* for that
exception (:func:`_pop_mask_holding`) and taken at the first unmasked point
after the thread stops handling it, or by the held-throw watcher; an
exception the release raises still replaces ``e``. :func:`general_bracket`'s
handler and :class:`_OSThread`'s outcome recording mask themselves before any
eval-breaker point, and the runner ends masked, so a linked thread's outcome
is ``e``. :func:`masked` and :meth:`MaskedLock.masked` keep raising a throw
deferred inside them in place of a propagating exception (``asyncio_run`` and
the ledger store's redo pattern depend on it). The remaining windows are in
``docs/specs/gaps/block_production.md`` (the kernel's masking entry).

**A throw that lands in a callback is delivered again (vibe-only).** GHC
never loses a ``throwTo``. CPython does not propagate an exception raised in
a weakref callback (``threading`` runs them as its Thread objects are
freed), a ``__del__`` or a gc callback: it hands it to
``sys.unraisablehook`` and carries on. An asynchronous exception that lands
in one would be dropped, and an owner in a loop would never stop. So
:func:`_throw_to` marks the exception with its target, and the first throw
installs a ``sys.unraisablehook`` (chained to the one in place) that throws
a marked exception swallowed in its own target thread to that thread again,
from a short-lived helper thread. It lands after the callback; a throw from
the target itself would land inside the hook and be swallowed again (CPython
checks for pending exceptions as soon as a C call returns). The exception is
not reported as ignored. The helper throws through :func:`_throw_to`, so the
mask holds for it as for any throw: a target that is masked by then (in a
:class:`MaskedLock` acquire, release or masked block, or a ``bracket``
acquire) gets it when the mask ends, never inside a lock operation. It did
arrive, so a linked thread whose body returns
before it lands again still ends with it; a throw that has not yet arrived when
the body ends is dropped, as before (GHC's ``cancel`` of a thread that is
finishing returns either result). The hook stays installed for the rest of the
process, wrapping the hook that was in place (a later replacement is wrapped in
turn at the next throw). At interpreter shutdown no helper thread can start, so
a throw swallowed then goes to the previous hook and is reported as ignored:
that is expected, not a regression. Each throw needs its own exception
instance: the mark names one target thread.

**A swallowed failure is raised again (vibe-only).** Haskell's ``linkTo``
throws once (RR:1538-1582); an owner that catches the exception and carries
on keeps running. vibe re-raises the registry's first linked failure when the
:func:`with_registry` block exits, unless it is already propagating, so a
stray ``except BaseException`` cannot keep a node with a dead thread alive
(recorded in ``docs/specs/gaps/block_production.md``).

**asyncio.** Haskell has only threads. vibe also runs asyncio event loops, so
:meth:`ResourceRegistry.fork_linked_task` links asyncio tasks with the same
semantics. It is the only registry member without a Haskell counterpart; the
deviation is recorded in ``docs/specs/gaps/block_production.md`` and was
approved on 2026-12-21. The bounded cancel and the re-raise above are
recorded there too. asyncio is not safe against an exception raised at an
arbitrary bytecode: a cancel landing inside it can leave a task that is never
woken, and ``asyncio.run``'s shut-down then waits for it forever. A thread
whose body runs an event loop therefore runs it with :func:`asyncio_run`
(vibe-only): masked, with the loop as the interruptible wait, so that a
throw cancels the loop's main task and is raised once the loop has shut down.

**STM readers.** A :class:`Watcher`'s ``w_reader`` is an STM action; in vibe
it is a function of a ``vibe.core.stm.Transaction`` (typed ``Any``: a
contract imports ``vibe.core.stm`` only inside functions).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import ctypes
import queue
import signal
import sys
import threading
import time
import traceback
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import AbstractContextManager, asynccontextmanager
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, NoReturn, Protocol

__haskell_api__ = "Control.ResourceRegistry"

__all__ = [
    "THREAD_CANCEL_GRACE_S",
    "AsyncCancelled",
    "AsyncThrowTarget",
    "Context",
    "ExceptionInLinkedThread",
    "ExitCaseException",
    "ExitCaseSuccess",
    "MaskedCondition",
    "MaskedLock",
    "RegistryClosedException",
    "ResourceKey",
    "ResourceRegistry",
    "ResourceRegistryClosedFromWrongThread",
    "ResourceRegistryThreadException",
    "ResourceRegistryUsedFromUntrackedThread",
    "Thread",
    "ThreadId",
    "Watcher",
    "asyncio_run",
    "fork_linked_watcher",
    "fork_linked_watcher_allocate",
    "fork_linked_watcher_finalize",
    "general_bracket",
    "install_signal_relay",
    "link",
    "masked",
    "my_thread_id",
    "thread_id",
    "throw_to_main_from_signal",
    "with_async",
    "with_registry",
    "with_watcher",
    "with_watcher_async",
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

# No lock guards the tables below: a global lock taken on every mask change
# starves other threads (CPython hands a released lock straight back to the
# thread that keeps the GIL), so a thread in a tight ``with lock:`` loop could
# hold off the very throw meant for it. Each step is instead one atomic dict
# or set operation under the GIL, and a thread that changes its own mask
# depth first waits for throws to it that are under way (``_throwing``).
#
# Exceptions thrown and not yet raised, per target thread: handed to
# PyThreadState_SetAsyncExc ("in flight"), or kept for a masked thread to
# raise itself when it unmasks ("deferred"). Two tables, so that taking one
# kind never takes the other.
_in_flight: dict[int, BaseException] = {}
_deferred: dict[int, BaseException] = {}
# Per-thread mask depth (``mask`` nests); written only by the thread itself;
# a thread at depth 0 has no entry.
_mask_depth: dict[int, int] = {}
# target thread -> the threads now inside ``_throw_to`` towards it.
_throwing: dict[int, set[int]] = {}
# Per-thread wake-up for a deferred throw, set while the thread runs an event
# loop under :func:`asyncio_run`: the loop is its interruptible wait.
_interrupters: dict[int, Callable[[], None]] = {}
# m7.8.16c (VNODE-660): a thread whose deferred throw is held by the handler
# of an exception that left a bracket while the throw was pending (GHC base:
# ``catch`` runs its handler masked, so the throw waits for the handler to
# end). Maps the thread to ``(that exception, its threading.Thread)``; written
# by the thread itself, deleted by it or by the held-throw watcher. A throw
# to a thread with an entry is deferred, as to a masked thread. See
# :func:`_pop_mask_holding`.
_held: dict[int, tuple[BaseException, threading.Thread]] = {}
# Threads of this module (``_OSThread``) whose outcome is recorded and that
# end masked: a throw to them is dropped, as GHC's ``throwTo`` to a thread
# that finishes masked returns without delivering.
_ending: set[int] = set()

_ACQUIRE_POLL_S = 0.05
"""How often a masked :class:`MaskedLock` acquire that has to wait checks for a deferred exception.

vibe-only. Under Haskell's ``mask`` a blocking ``takeMVar`` or STM ``retry``
is interruptible at once; CPython cannot interrupt a lock wait, so the wait
is cut into slices and the thread looks for a deferred exception between
them. The wait still ends as soon as the lock is free.
"""


class _StrayAsyncException(SystemExit):
    """What a carrier that finds nothing in flight raises: a bug in this module.

    :func:`_throw_to` and its consumers keep a pending carrier and its
    in-flight exception together, so this should never be raised. It is a
    ``SystemExit``, as the module's asynchronous exceptions are, so that an
    ``except Exception`` (``runInLoop``'s retry) cannot turn a lost throw into
    an error it swallows and carries on from.
    """

    def __init__(self) -> None:
        super().__init__("stray asynchronous exception")


class _AsyncExceptionCarrier(BaseException):
    """Raised by CPython in the target thread; turns into the in-flight exception.

    ``PyThreadState_SetAsyncExc`` takes an exception *class* and instantiates
    it in the target thread; ``__new__`` returns the instance that
    :func:`_throw_to` left for that thread.

    A second throw can put its exception in flight before the first throw's
    carrier lands, and call ``PyThreadState_SetAsyncExc`` after: that carrier
    takes the second exception, and the second call leaves another carrier
    with nothing in flight. So ``__new__`` takes its exception masked, as
    :func:`_mask_push` takes one back: a throw that starts meanwhile defers,
    throws under way finish first, and what they left pending is cleared. A
    throw deferred meanwhile is raised in place of the in-flight one, as a
    second throw replaces a first that has not arrived.
    """

    def __new__(cls, *args: object) -> BaseException:  # type: ignore[misc]
        me = threading.get_ident()
        depth = _mask_depth.get(me, 0)
        _mask_depth[me] = depth + 1
        exc: BaseException | None = None
        try:
            _await_throwers(me)
            _set_async_exc(ctypes.c_ulong(me), None)
            exc = _in_flight.pop(me, None)
        finally:
            _set_depth(me, depth)
            late = _take_late_throw(me) if depth == 0 else None
            if late is not None:
                try:
                    raise late
                finally:
                    late = exc = None  # no frame cycle: see _take_deferred
        if exc is None:
            return _StrayAsyncException()
        _arrived(me, exc)
        if depth == 0:
            landed = sys._getframe(1)
            if landed.f_code is _WITH_REGISTRY_EXIT_CODE and landed.f_lasti == 0:
                # Landed on the entry (RESUME) of with_registry's __exit__,
                # the one point before its mask: run the exit here instead
                # (M7.7.12f row 19, see _exit_where_landed).
                return _exit_where_landed(landed, exc)
        return exc


def _arrived(me: int, exc: BaseException) -> None:
    if _swallowed.get(me) is exc:
        del _swallowed[me]  # it arrives again; a callback that swallows it re-records it


def _take_late_throw(me: int) -> BaseException | None:
    """After a thread lowered its mask depth to 0: take a throw it deferred meanwhile."""
    late = _take_unmasked(me)
    if late is not None:
        _arrived(me, late)
    return late


_set_async_exc = ctypes.pythonapi.PyThreadState_SetAsyncExc
_CARRIER = ctypes.py_object(_AsyncExceptionCarrier)

_CHAIN_LIMIT = 64
"""How far :func:`_chain_holds` follows ``__context__`` (a guard against a cycle)."""


def _chain_holds(exc: BaseException | None, holder: BaseException) -> bool:
    """Whether ``holder`` is ``exc`` or in its ``__context__`` chain.

    Python sets ``__context__`` to the exception being handled when another is
    raised, so an exception raised by a handler of ``holder`` (or by a handler
    of that one) leads back to it. GHC: a handler that throws propagates its
    exception still masked, so the throw a handler holds stays held until the
    last handler of the chain returns.
    """
    for _ in range(_CHAIN_LIMIT):
        if exc is None:
            return False
        if exc is holder:
            return True
        exc = exc.__context__
    return False


def _take_unmasked(me: int) -> BaseException | None:
    """At an unmasked point of this thread: take its deferred throw, unless a handler holds it.

    GHC base: a ``throwTo`` pending while a ``catch`` handler runs is delivered
    when the handler returns (the handler is masked). Here the handler is
    plain Python code, so the throw stays held while this thread is still
    handling the exception that left the bracket (``sys.exception()`` leads
    back to it), and is taken at the first unmasked point after that.

    A hold left by an ended thread whose ident this thread reuses holds
    nothing here: the hold is dropped and whatever is deferred is taken, so
    that a throw meant for this thread is not lost. This is a defence only:
    :class:`_HoldEnds` drops a hold as its thread ends, before the ident can
    be reused. GHC never reuses a ``ThreadId``.
    """
    _await_throwers(me)
    entry = _held.get(me)
    if entry is not None:
        if entry[1] is threading.current_thread() and _chain_holds(sys.exception(), entry[0]):
            return None
        _held.pop(me, None)
    return _deferred.pop(me, None)


def _take_back_in_flight(me: int) -> None:
    """Masked now: take back an exception thrown to this thread before the mask, not yet arrived.

    Throws under way finish first; one in flight is cleared from CPython and
    deferred, so that it cannot land inside the mask.
    """
    _await_throwers(me)
    if me in _in_flight:
        _set_async_exc(ctypes.c_ulong(me), None)
        # Nothing can land from here on.
        exc = _in_flight.pop(me, None)
        if exc is not None:
            _deferred[me] = exc


def _await_throwers(me: int) -> None:
    """Wait until no ``_throw_to`` towards this thread is half done (a few bytecodes each)."""
    while _throwing.get(me):
        time.sleep(0)  # hands the GIL to the thrower


def _mask_push() -> None:
    """Enter ``mask`` in this thread: from here on a ``throwTo`` to it is deferred.

    The depth is raised first, so every throw that reads it from then on
    defers. A throw that read it before is under way; once it is done, an
    exception it put in flight is taken back from CPython and deferred, so
    that it cannot land inside the mask. Until that take-back it may still
    land here; then the depth is put back and it is raised: it arrived just
    before the mask, which Haskell allows too.
    """
    me = threading.get_ident()
    depth = _mask_depth.get(me, 0)
    _mask_depth[me] = depth + 1
    try:
        if depth == 0:
            _await_throwers(me)
            if me in _in_flight:
                _set_async_exc(ctypes.c_ulong(me), None)
                # Nothing can land from here on.
                exc = _in_flight.pop(me, None)
                if exc is not None:
                    _deferred[me] = exc
    except BaseException:
        _set_depth(me, depth)
        raise


def _set_depth(me: int, depth: int) -> None:
    if depth:
        _mask_depth[me] = depth
    else:
        del _mask_depth[me]


def _mask_pop() -> BaseException | None:
    """Leave one level of ``mask``; return the deferred exception if this unmasks the thread.

    The caller raises the returned exception: GHC delivers a pending
    ``throwTo`` as soon as the target unmasks. A throw under way when the
    depth reaches 0 finishes first, so its exception is either returned
    (it saw the thread masked) or in flight. From the moment the depth is 0
    an exception may land in the caller.

    A throw held by a handler (:func:`_pop_mask_holding`) is not returned
    while the thread still handles the exception that holds it
    (:func:`_take_unmasked`): the handler is masked in GHC, and a ``mask``
    nested in it ends still masked.
    """
    me = threading.get_ident()
    depth = _mask_depth[me] - 1
    _set_depth(me, depth)
    if depth:
        return None
    return _take_unmasked(me)


def _take_deferred() -> BaseException | None:
    """Take this masked thread's deferred exception, for an interruptible wait to raise.

    No frame cycle. Every place that raises a deferred exception (here, at
    an unmask, at an interrupted wait), or another exception it holds in a
    local (``_throw_to`` to the calling thread, the registry's rethrows,
    ``wait_thread``), does it as ``try: raise exc`` / ``finally: exc = None``
    (dropping ``self`` too where that reaches the exception). The raise puts
    the frame in the exception's traceback; a local still holding the
    exception would close a reference cycle, so after the caller has caught
    and dropped the exception, every frame of the traceback, and what those
    frames hold (a SQLite cursor in a frame below, so a later ``DROP TABLE``
    fails with "database table is locked"), would live on until the cyclic
    collector runs. ``_OSThread._run`` clears its locals as it ends for the
    same reason: the exception it records holds its frame.

    Haskell has no counterpart to the cycle: a GHC exception value holds no
    stack frames. The masking itself is GHC base ``Control.Exception``'s
    ``mask``/``throwTo``: a ``throwTo`` to a masked thread is raised when it
    unmasks, or when it blocks in an interruptible operation. Clearing the
    local changes neither the raise site in the traceback nor the chaining:
    ``__context__`` is set by the ``raise`` itself, before the ``finally``.

    A throw held by a handler is taken too: under GHC's masked handler a
    blocking operation is interruptible all the same.
    """
    me = threading.get_ident()
    _await_throwers(me)
    exc = _deferred.pop(me, None)
    if exc is not None:
        _held.pop(me, None)
    return exc


class _Mask:
    """``mask_``: run a ``with`` block with ``throwTo`` to this thread deferred.

    On leaving, the deferred exception, if any, is raised (replacing one that
    is propagating, as GHC's delivery at the unmask point does). Holds no
    resource, so an exception landing before :func:`_mask_push` takes effect,
    or after :func:`_mask_pop`, leaves nothing behind. Stateless: one
    instance serves every thread.
    """

    __slots__ = ()

    def __enter__(self) -> None:
        _mask_push()

    def __exit__(self, *exc_info: object) -> None:
        deferred = _mask_pop()
        if deferred is not None:
            try:
                raise deferred
            finally:
                deferred = None  # no frame cycle: see _take_deferred


_MASK = _Mask()


_THROW_TARGET_ATTR = "_vibe_throw_target"
# Exceptions a callback swallowed, per target thread, that a helper of
# _redelivering_hook is about to throw again. _clear_async_exc drops the entry,
# so a target that has cleared its throws (with_registry's exit) is not hit late.
_rethrow_pending: dict[int, BaseException] = {}
# Exceptions that arrived in a thread and were swallowed by a callback, not yet
# arrived again. Read and written only by the thread itself (the hook, the
# carrier and Thread._run all run in it): a linked thread whose body ends
# before the throw lands again still ends with it (it did arrive).
_swallowed: dict[int, BaseException] = {}
_redeliver_install_lock = threading.Lock()


_THROW_AGAIN_DELAY_S = 0.001
"""How long the helper of :func:`_redelivering_hook` waits before throwing again.

vibe-only. The target is still in the hook when the helper starts
(``Thread.start`` waits for it); the pause lets the hook return first, so
the exception lands in the target's own code.
"""


def _throw_again_soon(ident: int, exc: BaseException) -> None:
    time.sleep(_THROW_AGAIN_DELAY_S)
    _throw_to(ident, exc, again=True)


def _redelivering_hook(
    previous: Callable[[Any], object],
) -> Callable[[Any], object]:
    """A ``sys.unraisablehook`` that throws a swallowed ``throwTo`` to its target again.

    The hook runs in the thread whose callback swallowed the exception. If
    :func:`_throw_to` meant the exception for this thread, a helper thread
    throws it again; anything else goes to ``previous``. Should the helper's
    throw still land in the hook, it is caught and thrown once more: every
    call between starting a helper and returning is inside the ``try``.
    """

    def hook(unraisable: Any) -> None:
        exc = unraisable.exc_value
        me = threading.get_ident()
        if exc is None or getattr(exc, _THROW_TARGET_ATTR, None) != me:
            previous(unraisable)
            return
        _swallowed[me] = exc
        while exc is not None:
            _rethrow_pending[me] = exc
            try:
                threading.Thread(
                    target=_throw_again_soon,
                    args=(me, exc),
                    name="vibe-throw-again",
                    daemon=True,
                ).start()
                return
            except RuntimeError:  # no new threads at interpreter shutdown
                _rethrow_pending.pop(me, None)
                break
            except BaseException as again:  # the throw landed in here
                if getattr(again, _THROW_TARGET_ATTR, None) != me:
                    raise
                exc = again
                _swallowed[me] = exc
        previous(unraisable)

    hook.__vibe_redelivers__ = True  # type: ignore[attr-defined]
    return hook


def _ensure_redelivering_hook() -> None:
    """Install :func:`_redelivering_hook` unless it is the hook in place."""
    if getattr(sys.unraisablehook, "__vibe_redelivers__", False):
        return
    # Masked: a throw cannot land just after the bare acquire (M7.7.12f row 20).
    with _MASK, _redeliver_install_lock:
        current = sys.unraisablehook
        if not getattr(current, "__vibe_redelivers__", False):
            sys.unraisablehook = _redelivering_hook(current)


def _throw_to(ident: int, exc: BaseException, *, again: bool = False) -> None:
    """``throwTo``: raise ``exc`` in thread ``ident`` (at once if it is this thread).

    Throwing to a thread that has ended does nothing, as in Haskell. A thread
    that is masked gets the exception when it unmasks, when a masked
    :class:`MaskedLock` acquire of it has to wait, or, running an
    :func:`asyncio_run` loop, from that loop (GHC base ``throwTo`` and
    ``mask``: the exception is delivered when the target is unmasked or in an
    interruptible operation). The thrower runs masked itself, so that an
    exception thrown to it cannot cut a throw in half. As before, a second
    throw to a thread that has not yet received the first replaces it.

    ``again`` is :func:`_redelivering_hook`'s helper throwing a swallowed
    exception once more: it throws only if that exception is still pending
    for the target (nothing cleared it meanwhile).

    A target whose handler holds a throw (:func:`_pop_mask_holding`) is
    masked as far as this is concerned, as GHC's handler is; a target that
    is ending masked (``_OSThread``, its outcome recorded) drops the throw,
    as GHC's ``throwTo`` returns once a masked target has finished.

    The target's state is read in one step right before
    ``PyThreadState_SetAsyncExc``: membership tests and a dict store, no
    eval-breaker point (a call, a backward jump, a function entry) between
    them and the call, so no other thread runs in between under the GIL. A
    thread that masks itself with a plain store of its depth
    (:func:`general_bracket`'s handler, ``_OSThread._run``'s outcome) is
    therefore never reached by a carrier set after that store (m7.8.16c).
    """
    # Marked first, so that a callback that swallows it gives it back to the
    # target (see "A throw that lands in a callback is delivered again"). The
    # mark names one thread: never throw the same instance to two threads.
    setattr(exc, _THROW_TARGET_ATTR, ident)
    _ensure_redelivering_hook()
    me = threading.get_ident()
    if ident == me:
        try:
            raise exc
        finally:
            exc = None  # type: ignore[assignment]  # no frame cycle: see _take_deferred
    with _MASK:
        # Registered before the depth is read, so that a target that changes
        # its depth after the read waits for this throw to finish.
        throwers = _throwing.setdefault(ident, set())
        throwers.add(me)
        deferred = False
        try:
            if again:
                if _rethrow_pending.get(ident) is not exc:
                    return  # the target cleared its throws meanwhile
                del _rethrow_pending[ident]
            target = ctypes.c_ulong(ident)
            # From here to the call: no eval-breaker point (see above).
            if ident in _ending:
                return  # recorded and ending masked: dropped
            if ident in _mask_depth or ident in _held:
                _deferred[ident] = exc  # the target raises it itself
                deferred = True
            else:
                _in_flight[ident] = exc
                if _set_async_exc(target, _CARRIER) == 0:
                    _in_flight.pop(ident, None)  # the thread has ended
                    return
        finally:
            throwers.discard(me)
        main = threading.main_thread().ident
        if not deferred and ident == main and _wake_installed and _WAKE_SIGNAL is not None:
            signal.pthread_kill(main, _WAKE_SIGNAL)
        if deferred and (interrupt := _interrupters.get(ident)) is not None:
            interrupt()  # a masked target in an asyncio_run loop (interruptible there)
        # Also for a deferred throw: a masked target blocked in STM ``retry``
        # is in an interruptible wait and raises it there (m7.8.7c).
        from vibe.core.stm import wake_retrying

        wake_retrying()


def _clear_async_exc(ident: int) -> None:
    """Drop the exception :func:`_throw_to` left for this thread, in flight or deferred.

    ``ident`` must be the calling thread's (both callers clear their own).
    Throws under way finish first, so each is dropped whole.
    """
    assert ident == threading.get_ident()
    # First, so that a helper about to throw a swallowed exception again
    # either finds it gone or is a thrower the wait below sees through.
    _rethrow_pending.pop(ident, None)
    _swallowed.pop(ident, None)
    # Masked meanwhile, as the carrier takes its exception: a throw starting
    # now defers instead of leaving a carrier pending after the clear, with
    # nothing in flight; it is dropped with the rest.
    depth = _mask_depth.get(ident, 0)
    _mask_depth[ident] = depth + 1
    try:
        _await_throwers(ident)
        _set_async_exc(ctypes.c_ulong(ident), None)
        _in_flight.pop(ident, None)
    finally:
        _set_depth(ident, depth)
        _await_throwers(ident)
        _held.pop(ident, None)  # first: a throw after it is in flight, after the clear
        _deferred.pop(ident, None)


def _acquire_interruptibly(lock: threading.Lock | threading.RLock) -> None:
    """Acquire ``lock`` in a masked thread; raise a deferred exception if it has to wait.

    GHC base: under ``mask`` a ``takeMVar`` that blocks is interruptible, one
    that finds the MVar full is not. So a free lock is taken even with an
    exception deferred (it is raised at the next unmask), while a wait ends
    with the exception and without the lock. Waits in slices of
    :data:`_ACQUIRE_POLL_S`. Raises only while the lock is not held: nothing
    can land in a masked thread.
    """
    if lock.acquire(blocking=False):
        return
    while True:
        deferred = _take_deferred()
        if deferred is not None:
            try:
                raise deferred
            finally:
                deferred = None  # no frame cycle: see _take_deferred
        if lock.acquire(timeout=_ACQUIRE_POLL_S):
            return


class _MaskedSection:
    """``withMVarMasked``: hold a :class:`MaskedLock` with the whole block masked."""

    __slots__ = ("_lock",)

    def __init__(self, lock: threading.Lock | threading.RLock) -> None:
        self._lock = lock

    def __enter__(self) -> None:
        _mask_push()
        try:
            _acquire_interruptibly(self._lock)
        except BaseException:
            # Usually the deferred exception that interrupted the wait; if
            # something else did (a signal handler's), the deferred one wins.
            deferred = _mask_pop()
            if deferred is not None:
                try:
                    raise deferred
                finally:
                    deferred = None  # no frame cycle: see _take_deferred
            raise

    def __exit__(self, *exc_info: object) -> None:
        # Masked here, so nothing lands before the release.
        self._lock.release()
        deferred = _mask_pop()
        if deferred is not None:
            try:
                raise deferred
            finally:
                deferred = None  # no frame cycle: see _take_deferred


class _InstanceExit:
    """``MaskedLock.__exit__``: the bare lock's C ``__exit__``, on an instance only.

    The ``with`` statement looks ``__exit__`` up on the instance (before
    ``__enter__`` runs) and gets the bare lock's own ``__exit__``, so the
    release is one C call. Looked up on the class, as
    ``contextlib.ExitStack.enter_context`` does before it calls ``__enter__``,
    it raises ``AttributeError``, which ``enter_context`` turns into a
    ``TypeError`` before the lock is taken. As a plain property, the class
    lookup gave the property object, ``enter_context`` took the lock, and then
    failed to push the exit and left the lock held.
    """

    __slots__ = ()

    def __get__(
        self, obj: MaskedLock | None, objtype: type | None = None
    ) -> Callable[..., object]:
        if obj is None:
            raise AttributeError(
                "MaskedLock.__exit__ is per instance: use the lock in a with statement only"
            )
        return obj._lock.__exit__


class MaskedLock:
    """A lock whose acquire and release are masked against ``throwTo``: ``withMVar`` for vibe.

    ``with lock:`` is Haskell's ``withMVar lock (\\() -> body)``, a
    ``bracket``: the acquire runs masked (interruptibly: a wait ends with a
    linked failure or a cancel and without the lock), the body runs with the
    caller's masking state restored (unmasked, unless the caller is itself
    masked), and the release runs whatever ends the body. So an
    asynchronous exception from this module (``ExceptionInLinkedThread``,
    ``AsyncCancelled``) can never leave the lock held, which it can with a
    bare ``threading.Lock`` (it lands right after ``acquire`` returns, before
    the ``with`` body starts, and ``__exit__`` never runs). Store and kernel
    code use this instead of a bare lock, as ouroboros-consensus guards its
    ChainDB and LedgerDB state with ``RAWLock.withWriteAccess``
    (``generalBracket``, RAWLock.hs:185-198; ``copyToImmutableDB``,
    ChainDB/Impl/Background.hs:171; ``implGarbageCollect``,
    LedgerDB/V2.hs:353; ``implForkerCommit``, LedgerDB/V2/Forker.hs:161).

    ``with lock.masked():`` is ``withMVarMasked``: the body runs masked too,
    and an exception thrown meanwhile is raised once the lock is released.
    The registry's own locks use it: they guard state that Haskell keeps in
    a ``StrictTVar`` and updates with ``atomically``, which an asynchronous
    exception cannot cut in half. A masked body must not block (only the
    acquire is interruptible here), and must be short, since it holds up the
    node's exit by as long as it runs.

    ``reentrant=True`` wraps a ``threading.RLock`` (vibe-only: an MVar is not
    re-entrant; for code that already relies on an ``RLock``).

    Use it in a ``with`` statement only. ``__exit__`` is the bare lock's own
    C ``__exit__``, so that the release is one C call: an exception due when
    the body ends can land only after it. A Python ``__exit__`` would let it
    land on entry, before the release. The ``with`` statement looks
    ``__exit__`` up on the instance; looked up on the class it raises
    ``AttributeError`` (:class:`_InstanceExit`), so that
    ``contextlib.ExitStack.enter_context``, which looks it up on the class
    before calling ``__enter__``, refuses the lock before taking it.

    The probes, for code that cannot wait in a cleanup (a finaliser):
    :meth:`try_acquire` and :meth:`release` (``tryTakeMVar`` and
    ``putMVar``: never waiting, and bare, not masked, so the caller restores
    the count itself whatever lands), and, for a re-entrant lock only,
    :meth:`owned`, :meth:`held` and :meth:`release_to` (vibe-only: an MVar has
    no owner). They read the ``RLock``'s own CPython probes
    (``_is_owned``, ``_recursion_count``), here and nowhere else.
    """

    __slots__ = ("_lock", "_masked", "_reentrant")

    def __init__(self, *, reentrant: bool = False) -> None:
        self._lock: threading.Lock | threading.RLock = (
            threading.RLock() if reentrant else threading.Lock()
        )
        self._masked = _MaskedSection(self._lock)
        self._reentrant = reentrant

    def __enter__(self) -> MaskedLock:
        _mask_push()
        try:
            _acquire_interruptibly(self._lock)
        except BaseException:
            # Usually the deferred exception that interrupted the wait; if
            # something else did (a signal handler's), the deferred one wins.
            deferred = _mask_pop()
            if deferred is not None:
                try:
                    raise deferred
                finally:
                    deferred = None  # no frame cycle: see _take_deferred
            raise
        try:
            # ``restore``: back to the caller's masking state for the body.
            # An exception deferred during the acquire is delivered here, or
            # one thrown from now on lands here; ``onException`` releases.
            deferred = _mask_pop()
            if deferred is not None:
                try:
                    raise deferred
                finally:
                    deferred = None  # no frame cycle: see _take_deferred
        except BaseException:
            self._lock.release()  # first: one C call, nothing lands before it
            raise
        return self

    __exit__ = _InstanceExit()

    def masked(self) -> AbstractContextManager[None]:
        """``withMVarMasked``: hold the lock with the whole block masked."""
        return self._masked

    def locked(self) -> bool:
        """Whether some thread holds the lock."""
        return self._lock.locked()

    def try_acquire(self) -> bool:
        """``tryTakeMVar``: take the lock (once more) if that needs no wait; never waits.

        Bare, not masked, as ``tryTakeMVar`` is: an exception can land right
        after it returns ``True``, so the caller undoes the hold itself
        whatever lands (:meth:`release`, or :meth:`release_to` the count it
        started with, in a ``finally``).
        """
        return self._lock.acquire(blocking=False)

    def release(self) -> None:
        """Release one hold taken by :meth:`try_acquire` (bare, one C call)."""
        self._lock.release()

    def owned(self) -> bool:
        """Whether this thread holds the lock (re-entrant locks only)."""
        return self._rlock()._is_owned()  # type: ignore[attr-defined]

    def held(self) -> int:
        """How many times this thread holds the lock (re-entrant locks only)."""
        return self._rlock()._recursion_count()  # type: ignore[attr-defined, no-any-return]

    def release_to(self, keep: int) -> None:
        """Release the lock until this thread holds it ``keep`` times (re-entrant locks only)."""
        lock = self._rlock()
        while lock._recursion_count() > keep:  # type: ignore[attr-defined]
            lock.release()

    def _rlock(self) -> threading.RLock:
        if not self._reentrant:
            raise TypeError("owned, held and release_to need MaskedLock(reentrant=True)")
        return self._lock  # type: ignore[return-value]


class MaskedCondition(MaskedLock):
    """A condition variable on a :class:`MaskedLock`: ``withMVar`` plus a wait a throw cannot break.

    ``with cond:`` and ``with cond.masked():`` hold the lock exactly as a
    :class:`MaskedLock` does. :meth:`wait`, :meth:`wait_for`, :meth:`notify`
    and :meth:`notify_all` are ``threading.Condition`` 's, called with the lock
    held. A bare ``threading.Condition`` is not safe against ``throwTo``: its
    ``__enter__``/``__exit__`` are Python functions (a throw lands after the
    C acquire, before the ``with`` body, and the lock stays held), and so is
    ``wait``, which releases the lock and takes it back in a ``finally`` a
    throw can cut short (M7.7.12f survey: ``timer._lock`` left held every
    time, row 4). Here the wait runs masked from the release to the re-take,
    so it always returns, or raises, with the lock held again, and the
    ``with`` statement's release (the lock's C ``__exit__``) frees it.

    The wait is interruptible, as a blocking wait under GHC's ``mask`` is: it
    waits in slices of :data:`_ACQUIRE_POLL_S` and raises a throw deferred
    meanwhile (with the lock held again). ``interruptible=False`` waits with
    the throw deferred instead, for a thread no throw targets (the timer
    thread) or a wait Haskell runs under ``uninterruptibleMask``. A throw
    that arrives while an unmasked caller waits is raised as the wait returns.

    D3 (a), Elder 2026-12-30: this helper serves only the ``RAWLock``
    internals and the timer thread; where Haskell has a ``TVar`` and our site
    mirrors one, the site waits with STM ``retry`` on that ``TVar`` instead.

    Haskell: an ``MVar ()`` lock with a wait on a ``TVar`` (``atomically $
    readTVar v >>= check``), the shape ``RAWLock`` (RAWLock.hs:185-198) and
    the timer manager's ``registerDelay`` have; GHC base ``mask``.
    """

    __slots__ = ("_cond",)

    def __init__(self, *, reentrant: bool = False) -> None:
        super().__init__(reentrant=reentrant)
        self._cond = threading.Condition(self._lock)

    def wait(self, timeout: float | None = None, *, interruptible: bool = True) -> bool:
        """``threading.Condition.wait`` with the lock held: ``False`` only once ``timeout`` has passed.

        Masked from before the release to after the re-take. Interruptible
        (the default): raises a throw deferred during the wait, lock held,
        and may return ``True`` without a notify (a spurious wake-up, at
        most every :data:`_ACQUIRE_POLL_S`), so wait in a loop that rechecks
        the predicate, or use :meth:`wait_for`. ``interruptible=False`` is
        one plain ``Condition.wait``.
        """
        _mask_push()
        try:
            notified = self._wait_masked(timeout, interruptible)
        except BaseException:
            deferred = _mask_pop()
            if deferred is not None:
                try:
                    raise deferred
                finally:
                    deferred = None  # no frame cycle: see _take_deferred
            raise
        _pop_mask_raising()
        return notified

    def _wait_masked(self, timeout: float | None, interruptible: bool) -> bool:
        cond = self._cond
        if not interruptible:
            return cond.wait(timeout)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            deferred = _take_deferred()
            if deferred is not None:
                try:
                    raise deferred
                finally:
                    deferred = None  # no frame cycle: see _take_deferred
            if deadline is None:
                slice_s = _ACQUIRE_POLL_S
            else:
                slice_s = deadline - time.monotonic()
                if slice_s <= 0:
                    return False
                slice_s = min(slice_s, _ACQUIRE_POLL_S)
            if cond.wait(slice_s):
                return True
            # The slice ended. A notify that raced its end went to this wait
            # anyway (CPython's Condition hands it to a waiter that has timed
            # out but is still listed), so it would be lost if we waited
            # again: report a wake-up, spurious as a condvar's may be, and
            # let the caller recheck its predicate. Only a throw that arrived
            # meanwhile, or the caller's own deadline, ends it otherwise.
            deferred = _take_deferred()
            if deferred is not None:
                try:
                    raise deferred
                finally:
                    deferred = None  # no frame cycle: see _take_deferred
            return deadline is None or time.monotonic() < deadline

    def wait_for(
        self,
        predicate: Callable[[], Any],
        timeout: float | None = None,
        *,
        interruptible: bool = True,
    ) -> Any:
        """``threading.Condition.wait_for`` over :meth:`wait`: the predicate's last value."""
        end: float | None = None
        wait_s = timeout
        result = predicate()
        while not result:
            if wait_s is not None:
                if end is None:
                    end = time.monotonic() + wait_s
                else:
                    wait_s = end - time.monotonic()
                    if wait_s <= 0:
                        break
            self.wait(wait_s, interruptible=interruptible)
            result = predicate()
        return result

    def notify(self, n: int = 1) -> None:
        """Wake up to ``n`` waiters (lock held), masked so a throw cannot cut the hand-off short."""
        with _MASK:
            self._cond.notify(n)

    def notify_all(self) -> None:
        """Wake every waiter (lock held), masked."""
        with _MASK:
            self._cond.notify_all()


class _MaskedEvent:
    """``threading.Event`` that a throw cannot wedge: an ``_OSThread``'s ``_done`` (M7.7.12f row 8).

    A bare ``Event`` waits under its own ``Condition``: a throw that lands
    in ``wait`` just after its lock's acquire left that lock held by the
    waiter (16 of 200 in the survey), and the ending thread's masked
    ``_done.set()`` then waited for it forever. Here :meth:`set` and the
    uninterruptible wait take the lock masked with no wait a throw could
    interrupt (its holders run a few bytecodes), and the interruptible wait
    is :class:`MaskedCondition` 's.

    Haskell: ``async`` 's result ``TMVar``: ``putTMVar`` when the thread
    ends, ``readTMVar`` in ``waitCatch`` (an STM ``retry``, interruptible;
    under ``uninterruptibleCancel`` it is not).
    """

    __slots__ = ("_cond", "_flag")

    def __init__(self) -> None:
        self._cond = MaskedCondition()
        self._flag = False

    def is_set(self) -> bool:
        return self._flag

    def set(self) -> None:
        cond = self._cond
        with _MASK:
            cond._lock.acquire()
            try:
                self._flag = True
                cond._cond.notify_all()
            finally:
                cond._lock.release()

    def wait(self, timeout: float | None = None, *, interruptible: bool = True) -> bool:
        """Wait until set or ``timeout``; return whether set.

        ``interruptible=False``: the whole wait is masked and a throw that
        arrives meanwhile is raised once it ends (``uninterruptibleMask``);
        ``True``: raised in the wait, as GHC's ``readTMVar`` is interruptible.
        """
        if self._flag:
            return True
        cond = self._cond
        if interruptible:
            with cond:
                return bool(cond.wait_for(self.is_set, timeout))
        with _MASK:
            cond._lock.acquire()
            try:
                return cond._cond.wait_for(self.is_set, timeout)
            finally:
                cond._lock.release()


# ---------------------------------------------------------------------------
# Masked sections: mask_ and generalBracket (public, m7.8.7c)
# ---------------------------------------------------------------------------


def masked() -> AbstractContextManager[None]:
    """``mask_``: run a ``with`` block with ``throwTo`` to this thread deferred.

    A throw that arrives meanwhile is raised as the block ends (replacing an
    exception that is propagating, as GHC's delivery at the unmask does). A
    blocking STM ``retry`` inside the block is interruptible, as under GHC's
    ``mask``: ``vibe.core.stm.atomically`` raises the deferred exception
    instead of waiting, and only when it would wait, so nothing is taken.
    Nests; an inner block inside an outer one ends still masked.

    Haskell: ``mask_`` (GHC base ``Control.Exception``). The block must not
    block outside an STM ``retry`` or a :class:`MaskedLock` acquire, and must
    be short: a throw waits for it.
    """
    return _MASK


@dataclass(frozen=True, slots=True)
class ExitCaseSuccess[B]:
    """``ExitCaseSuccess b``: the ``use`` of :func:`general_bracket` returned ``value``."""

    value: B


@dataclass(frozen=True, slots=True)
class ExitCaseException:
    """``ExitCaseException e``: the ``use`` of :func:`general_bracket` raised ``exception``."""

    exception: BaseException


def _pop_mask_raising() -> None:
    """Leave one level of mask; raise the throw deferred meanwhile, if this unmasks the thread."""
    deferred = _mask_pop()
    if deferred is not None:
        try:
            raise deferred
        finally:
            deferred = None  # no frame cycle: see _take_deferred


def _pop_mask_holding(exc: BaseException) -> None:
    """Leave one level of mask while ``exc`` propagates out of it; keep a deferred throw pending.

    GHC base ``Control.Exception``: an exception that leaves a ``mask``
    (``generalBracket``'s ``throwIO e`` after the release, an exception the
    release or the acquire raises) unwinds to the next ``catch``, and every
    ``catch`` runs its handler masked. A ``throwTo`` that arrived meanwhile
    is therefore not delivered in place of ``exc``: it waits until the
    handler that catches ``exc`` returns (or, if that handler throws, until
    the last handler of the chain does), and it is never delivered if the
    thread finishes masked. ``network-mux`` relies on it: a mini-protocol
    that kills a sibling while it cleans up after its own failure must
    rethrow its own exception, which the mux keeps for the layer above
    (vendor/ouroboros-network/network-mux/src/Network/Mux.hs:1036-1047 and
    536-546).

    So when this unmasks the thread with a throw deferred, the throw is held
    for ``exc`` (``_held``) instead of being raised: it is taken at the
    thread's first unmasked point after the thread has stopped handling
    ``exc`` (:func:`_take_unmasked`), at an interruptible wait before that,
    or by the held-throw watcher (:func:`_watch_held`) once the handler is
    over; a thread that ends meanwhile drops it. Throws that arrive while
    the hold lasts are deferred too. If the caller is itself masked, the
    throw stays deferred for the caller's mask, as in GHC. A hold the
    thread already has for an exception it still handles is kept: ``exc``
    was raised while handling it.

    The hold is recorded before the depth drops, and dropped again (when no
    throw turned out to be deferred) with a membership test and a dict
    delete, no eval-breaker point between: a throw that saw the hold is
    always held.
    """
    me = threading.get_ident()
    depth = _mask_depth[me] - 1
    if depth:
        _mask_depth[me] = depth
        return
    current = threading.current_thread()
    prior = _held.get(me)
    if prior is not None and prior[1] is not current:
        prior = None  # left by an ended thread with this ident (see _take_unmasked)
    mine = prior is None or not _chain_holds(sys.exception(), prior[0])
    if mine:
        _held[me] = (exc, current)
    del _mask_depth[me]
    _await_throwers(me)
    if mine and me not in _deferred:
        _held.pop(me, None)  # nothing to hold; no eval-breaker point since the test
    elif mine:
        _drop_hold_at_end(me)
        _ensure_held_watcher()


def _run_unmasked[R, B](use: Callable[[R], B], resource: R, box: list[B]) -> None:
    """``unmasked (use resource)``: ``use`` in the caller's masking state, then masked again.

    The result goes into ``box`` (one C call) before the mask is entered
    again, so that a throw landing between the two leaves the result behind
    for the release to see.
    """
    _pop_mask_raising()
    box.append(use(resource))
    _mask_push()


def general_bracket[R, B, C](
    acquire: Callable[[], R],
    release: Callable[[R, ExitCaseSuccess[B] | ExitCaseException], C],
    use: Callable[[R], B],
) -> tuple[B, C]:
    """``generalBracket``: ``acquire`` and ``release`` masked, ``use`` in the caller's state.

    ``acquire`` runs masked; a blocking STM ``retry`` in it is interruptible,
    so a throw ends a wait with nothing acquired. ``use`` runs with the
    caller's masking state restored; a throw that was deferred during the
    acquire is delivered as it starts. ``release`` runs masked with
    :class:`ExitCaseSuccess` of the result, or :class:`ExitCaseException` of
    the exception ``use`` raised, which is then re-raised. Returns ``(use's
    result, release's result)``.

    A throw that arrives during the release (or is handed back to the mask
    by an uninterruptible wait in it) is raised once the release is done if
    ``use`` returned. If ``use`` raised ``e``, ``e`` is re-raised and the
    throw stays pending until the handler that catches ``e`` is done
    (:func:`_pop_mask_holding`, m7.8.16c): the catcher sees ``e``, as in
    GHC. An exception the release itself raises (for example the throw,
    raised by an interruptible wait in the release) replaces ``e``, as
    ``bracketFetchClient``'s ``onException`` rethrows the exception that
    interrupted its wait (ClientRegistry.hs:186-191); a throw still deferred
    then is held for it in the same way. The same holds for an exception
    from ``acquire``.

    Haskell: ``generalBracket`` (io-classes ``Control.Monad.Class.MonadThrow``):
    ``mask $ \\unmasked -> do { resource <- acquire; b <- unmasked (use
    resource) `catch` \\e -> do { _ <- release resource (ExitCaseException e);
    throwIO e }; c <- release resource (ExitCaseSuccess b); return (b, c) }``.
    There is no ``ExitCaseAbort`` (no monad transformer can abort here).

    **What a throw can do (vibe-only).** CPython cannot re-mask atomically as
    a function returns, so between ``use`` returning and the mask being
    entered again a throw can still land. ``use``'s result is then already
    recorded, and the release sees :class:`ExitCaseSuccess` of it before the
    exception is re-raised: the state is the one Haskell would leave. The
    handler masks again with a plain store of the depth as its first
    statement (m7.8.16c): no eval-breaker point lies between the handler's
    first bytecode and that store, so CPython cannot deliver another throw
    there, and one whose carrier was already pending (set while a C call in
    ``use`` that then raised was running) is cleared by a C call before the
    next such point. So no throw can skip the release. Python ``finally``
    blocks and ``with`` exits inside ``use`` still run unmasked, and a throw
    landing in one replaces the exception it is cleaning up after
    (``docs/specs/gaps/block_production.md``, "cancellation exceptions
    derive from ``SystemExit``").
    """
    me = threading.get_ident()
    c_me = ctypes.c_ulong(me)
    base = _mask_depth.get(me, 0)
    _mask_push()
    try:
        resource = acquire()
    except BaseException as failed:
        _pop_mask_holding(failed)
        raise
    box: list[B] = []
    try:
        _run_unmasked(use, resource, box)
    except BaseException as exc:
        # GHC's ``catch`` runs this handler masked. Here the depth is back at
        # ``base`` (``_run_unmasked`` lowers it before ``use`` and raises it
        # again only after); the plain store below masks the thread with no
        # eval-breaker point before it, and a carrier already pending is
        # cleared by the C call before the next one.
        _mask_depth[me] = base + 1
        if me in _in_flight:
            _set_async_exc(c_me, None)
            _take_back_in_flight(me)
        try:
            release(resource, ExitCaseSuccess(box[0]) if box else ExitCaseException(exc))
        except BaseException as raised:
            _pop_mask_holding(raised)
            raise
        _pop_mask_holding(exc)
        raise
    try:
        c = release(resource, ExitCaseSuccess(box[0]))
    except BaseException as raised:
        _pop_mask_holding(raised)
        raise
    _pop_mask_raising()
    return box[0], c


def _hand_back_to_mask(exc: BaseException) -> None:
    """End an ``uninterruptibleMask`` section: give the throw it held back to the enclosing mask.

    GHC base: a ``throwTo`` that arrives under ``uninterruptibleMask`` stays
    pending when the section ends inside a ``mask`` (a bracket's release):
    it is delivered at the next unmasked point or interruptible wait, not
    where the section ends. So in a masked thread (or one whose handler
    holds a throw) ``exc`` is deferred again, and the enclosing
    :func:`general_bracket` raises it after a successful release or holds it
    for the exception it re-raises. A throw deferred since is newer and
    replaces it, as a second throw replaces a first that has not arrived. In
    an unmasked thread the section ends at an unmasked point: ``exc`` is
    raised now.

    Used by ``vibe.cardano.network.keepalive_registry._Uninterruptible``
    (``unregister`` of ``bracketKeepAliveClient``, KeepAlive/Registry.hs:67,
    and of ``bracketFetchClient``, BlockFetch/ClientRegistry.hs:161).
    """
    me = threading.get_ident()
    if me in _mask_depth or me in _held:
        _await_throwers(me)
        if me not in _deferred:
            _deferred[me] = exc
        return
    try:
        raise exc
    finally:
        exc = None  # type: ignore[assignment]  # no frame cycle: see _take_deferred


class _HoldEnds:
    """Drops the calling thread's held throw when the thread ends (m7.8.16c).

    GHC base: a ``throwTo`` to a thread that has finished returns without
    delivering, and a ``ThreadId`` is never reused. CPython reuses a thread
    ident as soon as the OS thread is gone, and a plain ``threading.Thread``
    can end while it still handles the exception that holds a throw. A hold
    left behind would make :func:`_throw_to` defer a throw meant for a new
    thread with that ident, and the watcher would then drop it (wave 8.16c
    review F2). So :func:`_pop_mask_holding` puts one of these in the
    thread's :data:`_hold_end` slot: CPython clears a thread's
    ``threading.local`` data as the thread state is cleared, in the ending
    thread itself and before its ``join`` returns, so before the ident can be
    reused. ``_OSThread`` threads drop their holds in ``_run`` already.
    """

    __slots__ = ("ident",)

    def __init__(self, ident: int) -> None:
        self.ident = ident

    def __del__(self) -> None:
        ident = self.ident
        held = _held
        if held is None or ident not in held:  # None: module globals cleared at shutdown
            return
        # Ending: a throw from here on is dropped, as to a finished thread.
        _ending.add(ident)
        try:
            _await_throwers(ident)
            _held.pop(ident, None)
            _deferred.pop(ident, None)
        finally:
            _ending.discard(ident)


_hold_end = threading.local()
"""Per thread: the :class:`_HoldEnds` that drops its hold as it ends (set on its first hold)."""


def _drop_hold_at_end(me: int) -> None:
    """Make sure this thread's hold is dropped when the thread ends (see :class:`_HoldEnds`)."""
    if getattr(_hold_end, "sentinel", None) is None:
        _hold_end.sentinel = _HoldEnds(me)


# The held-throw watcher (m7.8.16c): one daemon thread, started on demand.
_held_wake = threading.Event()
_held_watcher_lock = threading.Lock()
_held_watcher: threading.Thread | None = None

_HELD_POLL_MIN_S = 0.0005
_HELD_POLL_MAX_S = 0.02
"""How often the held-throw watcher looks at a held throw: from 0.5 ms, doubling to 20 ms.

vibe-only. GHC delivers a held throw the moment the handler returns; a
Python handler gives no such signal, so a thread that leaves the handler and
then reaches none of this module's unmasked points (a mask's end, an
interruptible wait) gets the throw from the watcher, this much later.
"""

_HELD_IDLE_S = 1.0
"""How long the watcher waits for a new hold before it ends (it is started again on demand)."""


def _ensure_held_watcher() -> None:
    """Wake the held-throw watcher, starting it if it is not running."""
    global _held_watcher
    _held_wake.set()
    with _held_watcher_lock:
        if _held_watcher is not None and _held_watcher.is_alive():
            return
        watcher = threading.Thread(target=_watch_held, name="vibe-held-throws", daemon=True)
        try:
            watcher.start()
        except RuntimeError:  # no new threads at interpreter shutdown
            return
        _held_watcher = watcher


def _watch_held() -> None:
    """Deliver held throws whose handler is over, to threads that reach no unmasked point.

    Looks at each held thread's handled exception (``sys._current_exceptions``):
    once it no longer leads back to the exception that holds the throw, and
    the thread is not masked, the throw is thrown to it again, through
    :func:`_throw_to`. It lands at the thread's next eval-breaker point, as
    any throw to an unmasked thread. A held thread that has ended drops its
    throw (GHC: a ``throwTo`` to a finished thread returns). Ends after
    :data:`_HELD_IDLE_S` with nothing held.
    """
    global _held_watcher
    delay = _HELD_POLL_MIN_S
    while True:
        _held_wake.clear()
        if not _held:
            if not _held_wake.wait(_HELD_IDLE_S):
                with _held_watcher_lock:
                    if not _held and not _held_wake.is_set():
                        _held_watcher = None
                        return
            delay = _HELD_POLL_MIN_S
            continue
        time.sleep(delay)
        delay = min(delay * 2, _HELD_POLL_MAX_S)
        # The holds first, then the snapshot: a hold made between the two
        # would be judged against a snapshot from before its thread raised
        # the exception that holds it, and thrown into that thread's handler
        # (wave 8.16c review F1). A hold listed here was made before the
        # snapshot, while its thread handled the holding exception.
        entries = list(_held.items())
        handled = sys._current_exceptions()
        for ident, entry in entries:
            _settle_held(ident, entry, handled.get(ident))
        entries = []
        handled = {}


def _settle_held(
    ident: int, entry: tuple[BaseException, threading.Thread], handled: BaseException | None
) -> None:
    """One look of the watcher at one held throw (see :func:`_watch_held`)."""
    holder, thread = entry
    if not thread.is_alive():
        # A fallback: :class:`_HoldEnds` drops a hold as its thread ends,
        # before the ident can be reused. Should a hold outlive its thread
        # anyway, a throw deferred under this ident may be meant for a new
        # thread that reuses it (wave 8.16c review F2): it is thrown again,
        # which delivers it to a live owner of the ident and drops it if none.
        if _held.get(ident) is entry:
            _held.pop(ident, None)
            exc = _deferred.pop(ident, None)
            if exc is not None:
                _throw_to(ident, exc)
        return
    if ident in _mask_depth or _chain_holds(handled, holder):
        return
    if _held.get(ident) is not entry:
        return
    exc = _deferred.pop(ident, None)
    _held.pop(ident, None)
    if exc is not None:
        _throw_to(ident, exc)


def _masked_interrupt_pending() -> bool:
    """Whether this thread is masked and holds a deferred throw (for ``vibe.core.stm``'s ``retry``).

    Read under ``vibe.core.stm``'s retry lock, before the thread waits:
    :func:`_throw_to` stores the exception and then wakes the retrying
    transactions under the same lock, so no wake-up is lost.

    A thread whose handler holds a throw counts as masked (GHC runs the
    handler masked, and a blocking ``retry`` there is interruptible).
    """
    me = threading.get_ident()
    return (me in _mask_depth or me in _held) and me in _deferred


def _raise_masked_interrupt() -> None:
    """Raise this masked thread's deferred throw: GHC's interruptible ``retry`` under ``mask``."""
    deferred = _take_deferred()
    if deferred is not None:
        try:
            raise deferred
        finally:
            deferred = None  # no frame cycle: see _take_deferred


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
    # Masked: a throw cannot land just after the bare acquire (M7.7.12f row 20).
    with _MASK, _wake_lock:
        if not _wake_installed and signal.getsignal(_WAKE_SIGNAL) is signal.SIG_DFL:
            signal.signal(_WAKE_SIGNAL, _wake)
            _wake_installed = True


# ---------------------------------------------------------------------------
# Signals: the handler hands its exception to a relay thread (M7.7.12f core-B)
# ---------------------------------------------------------------------------

# (target ident, exception) pairs from signal handlers. A C SimpleQueue: its
# put is reentrant, safe in a signal handler (CPython documents it for
# handlers, ``__del__`` methods and weakref callbacks).
_signal_queue: queue.SimpleQueue[tuple[int, BaseException]] = queue.SimpleQueue()
_signal_relay: threading.Thread | None = None
_signal_relay_lock = threading.Lock()


def _relay_signals() -> None:
    """The ``vibe-signals`` thread: ``throwTo`` each exception a signal handler queued."""
    while True:
        ident, exc = _signal_queue.get()
        try:
            _throw_to(ident, exc)
        except BaseException:  # a bug here must not stop later signals
            traceback.print_exc()
        exc = None  # type: ignore[assignment]  # keep no throw alive between signals


def install_signal_relay() -> None:
    """Start the ``vibe-signals`` relay thread (once per process) and the main thread's wake-up.

    Call it from the main thread before installing a handler that uses
    :func:`throw_to_main_from_signal`: a handler cannot start a thread.

    Haskell: GHC runs a signal handler as a thread of its own, which does
    ``throwTo`` to the main thread (cardano-node's ``installSigTermHandler``
    and ``throwSigTerm``, vendor/cardano-node/cardano-node/src/Cardano/Node/
    Handlers/TopLevel.hs:101-121; GHC's ``install_interrupt_handler`` for
    ``SIGINT``). The relay is that thread.
    """
    global _signal_relay
    with _MASK, _signal_relay_lock:
        if _signal_relay is None or not _signal_relay.is_alive():
            relay = threading.Thread(target=_relay_signals, name="vibe-signals", daemon=True)
            relay.start()
            _signal_relay = relay
    _install_main_wake()


def throw_to_main_from_signal(exc: BaseException) -> None:
    """For a signal handler: ``throwTo`` the main thread ``exc``, from the relay thread.

    CPython runs a Python signal handler in the main thread, at any
    eval-breaker point, and an exception it raises bypasses every mask of
    this module: the survey (M7.7.12f row 2) left the STM commit lock held
    after 44 and 50 of 300 ``SIGTERM`` s, a :class:`MaskedLock` held after 37
    and 42, and the main thread masked for good after 32 to 45. So the
    handler no longer raises: it queues ``exc`` and returns, and the
    ``vibe-signals`` relay throws it to the main thread through
    :func:`_throw_to`, which waits while the main thread is masked and wakes
    it (``SIGUSR2``) when it blocks, as GHC's ``throwTo`` to a masked thread
    waits for it to unmask or block interruptibly.

    Without the relay (:func:`install_signal_relay` not called) ``exc`` is
    raised here, as a raising handler did before.
    """
    relay = _signal_relay
    if relay is None or not relay.is_alive():
        raise exc
    main = threading.main_thread().ident
    assert main is not None
    _signal_queue.put((main, exc))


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

    def add_done_callback(self, callback: Callable[[], None]) -> None:
        """Call ``callback()`` once :meth:`wait_thread` would return (vibe-only).

        ``waitThread`` for a waiter that must not block, such as a coroutine
        on the event loop: ``callback`` runs in the ending thread when the
        thread has ended in the registry's sense, i.e. after ``body'``'s
        ``finally unregisterThread`` removed its resource (RR:1333-1337) and
        its outcome is recorded (``async``'s ``try action >>= putTMVar``), or
        at once in the caller if that has already happened. ``callback``
        reads the outcome with :meth:`wait_thread`, which then does not
        block; it must not raise.
        """
        ...


_NEW, _IN_BODY, _DONE = 0, 1, 2


class _OSThread[A]:
    """A daemon thread with ``Async`` semantics: a result, ``cancel`` and ``link``.

    The body's outcome is recorded and never reaches ``threading.excepthook``.
    ``on_start`` and ``on_exit`` run in the thread around the body (the
    registry uses them to track the thread, RR:1330-1359). ``_done`` is set,
    and :meth:`add_done_callback`'s callbacks run, only after ``on_exit``: a
    waiter sees the thread's resource gone, as a ``waitThread`` in Haskell
    returns only once ``body'``'s ``finally unregisterThread`` ran
    (RR:1289, 1333-1337). The OS thread itself leaves
    ``threading.enumerate()`` a moment later, which nothing in Haskell can
    observe: count the registry's resources (:meth:`ResourceRegistry.count_resources`)
    instead.

    A cancel is thrown only while the body runs, under ``_lock``; a cancel
    requested before that stops the body from running at all. Every step of
    ``_run`` that a thrown cancel can reach is inside its ``try``. The outcome
    is recorded masked and the thread ends masked, as an ``Async``'s does
    (``_run``).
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
        self._lock = MaskedLock()
        self._state = _NEW
        self._cancel_requested = False
        # Masked set and waits (M7.7.12f row 8): a bare Event's lock could be
        # left held by a waiter a throw hit, and the masked set waited forever.
        self._done = _MaskedEvent()
        self._result: A | None = None
        self._exception: BaseException | None = None
        self._links: list[Callable[[BaseException], None]] = []
        self._ended: list[Callable[[], None]] = []  # add_done_callback's
        self._thread = threading.Thread(target=self._run, name=label, daemon=True)

    def start(self) -> None:
        self._thread.start()

    @property
    def thread_label(self) -> str:
        return self._label

    def _run(self) -> None:
        """Run the body, record its outcome masked, then end masked (m7.8.16c).

        Haskell: ``async`` (io-classes ``MonadAsync``) forks with ``mask $
        \\restore -> fork $ try (restore action) >>= putTMVar var``, and
        resource-registry's ``forkThread`` wraps the body the same way
        (RR:1312-1359). The ``try`` handler runs masked, so the outcome is
        the exception the body raised, and a ``throwTo`` that arrives once
        the body is over (a teardown's cancel, a sibling's kill) is never
        delivered: the thread finishes masked and ``throwTo`` returns.

        Here the outcome is recorded first and the thread masked next, with
        two plain stores and no eval-breaker point before them; a carrier
        already pending then is cleared by a C call. From the ``_DONE``
        transition on the thread is ``_ending``: :func:`_throw_to` drops a
        throw to it, and what is pending is cleared. A throw that lands in
        the body's own last bytecodes, before the body's frame is left,
        still ends the thread with that throw, as one that lands just before
        ``restore`` returns does in Haskell. The body runs at depth 0: a new
        thread starts unmasked and every masked section of this module ends
        where it began.
        """
        me = threading.get_ident()
        c_me = ctypes.c_ulong(me)
        result: A | None = None
        exception: BaseException | None = None
        entered = False
        _current_os_thread.thread = self  # what my_thread_id() names (M7.7.12f core-A)
        while True:
            try:
                if not entered:
                    entered = True
                    with self._lock.masked():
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
                            _mask_depth[me] = 1  # masked from here: no eval-breaker point before
                if me not in _mask_depth:
                    _mask_depth[me] = 1
                if me in _in_flight:  # thrown before the mask, not arrived: taken back
                    _set_async_exc(c_me, None)
                    _take_back_in_flight(me)
                with self._lock.masked():
                    self._state = _DONE
                # A throw that arrived and that a callback swallowed is the
                # thread's outcome even if the body ended before it landed again.
                swallowed = _swallowed.pop(me, None)
                # Ending masked: throws from here on are dropped, pending ones cleared.
                _ending.add(me)
                _clear_async_exc(me)
                if swallowed is not None and exception is None:
                    exception = swallowed
                break
            except BaseException as arrived:  # a throw as the body ended, before the mask
                entered = True
                if me not in _mask_depth:
                    _mask_depth[me] = 1
                if exception is None:
                    exception = arrived
        self._result, self._exception = result, exception
        try:
            if self._on_exit is not None:
                self._on_exit()
        finally:
            try:
                with self._lock.masked():
                    self._done.set()
                    links, self._links = self._links, []
                    ended, self._ended = self._ended, []
                try:
                    # After on_exit (unregisterThread) and the outcome: what a
                    # waitThread sees (add_done_callback, RR:1289, 1333-1337).
                    for callback in ended:
                        callback()
                finally:
                    if exception is not None and not isinstance(exception, AsyncCancelled):
                        for deliver in links:
                            deliver(exception)
            finally:
                # The recorded exception's traceback holds this frame: its
                # locals must not reach the exception again (the thread, the
                # exception itself, a delivery that reaches the registry's
                # ``_first_failure``), or the owner's frames where the failure
                # landed outlive it (see _take_deferred).
                exception = swallowed = deliver = links = None  # type: ignore[assignment]
                ended = callback = None  # type: ignore[assignment]
                _current_os_thread.thread = None
                del self
                _clear_async_exc(me)
                _mask_depth.pop(me, None)
                _ending.discard(me)

    def add_link(self, deliver: Callable[[BaseException], None]) -> None:
        """Call ``deliver(exc)`` when the thread ends with an exception other than a cancel.

        If it already has, deliver now: linking after the failure still
        raises (RR:1438-1441).
        """
        with self._lock.masked():
            if not self._done.is_set():
                self._links.append(deliver)
                return
        exc = self._exception
        if exc is not None and not isinstance(exc, AsyncCancelled):
            deliver(exc)

    def add_done_callback(self, callback: Callable[[], None]) -> None:
        """See :meth:`Thread.add_done_callback`: run in ``_run`` after ``_done`` is set.

        Under ``_lock``, as ``_run`` sets ``_done`` and takes the list, so a
        callback is either taken by ``_run`` or called here, never lost.
        """
        with self._lock.masked():
            if not self._done.is_set():
                self._ended.append(callback)
                return
        callback()

    def cancel_thread(self, deadline: float | None = None) -> None:
        """``uninterruptibleCancel``: raise :class:`AsyncCancelled` in the thread and wait.

        Waits until ``deadline`` (a ``time.monotonic()`` value), by default
        :data:`THREAD_CANCEL_GRACE_S` from now.
        """
        if deadline is None:
            deadline = time.monotonic() + THREAD_CANCEL_GRACE_S
        with self._lock.masked():
            if self._state != _DONE and not self._cancel_requested:
                self._cancel_requested = True
                ident = self._thread.ident
                if self._state == _IN_BODY and ident is not None:
                    # Under the lock: once _run has set _DONE it ends masked
                    # and drops a throw (m7.8.16c), so none is left behind.
                    _throw_to(ident, AsyncCancelled())
        # uninterruptibleCancel: the wait is masked (a throw to the caller is
        # raised once it ends) and cannot be cut short (M7.7.12f row 8).
        self._done.wait(max(0.0, deadline - time.monotonic()), interruptible=False)

    def wait_thread(self) -> A:
        self._done.wait()
        exc = self._exception
        if exc is not None:
            try:
                raise exc
            finally:
                # No frame cycle (see _take_deferred): ``self`` keeps ``exc``.
                exc = None
                del self
        return self._result  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# ThreadId: myThreadId and throwTo on a pinned thread (M7.7.12f core-A)
# ---------------------------------------------------------------------------

# The _OSThread the calling thread runs, set by _OSThread._run for its whole run.
_current_os_thread = threading.local()


class ThreadId:
    """``ThreadId``: one thread forked by this module, for :meth:`throw_to` to reach later.

    GHC never reuses a ``ThreadId``, and ``throwTo`` to a thread that has
    finished returns without delivering (GHC base ``Control.Concurrent``).
    CPython reuses an OS thread ident as soon as the thread is gone, so a
    bare ident kept for a later throw can name a new, innocent thread: the
    M7.7.12f survey measured 200 of 200 deliveries of a punishment to the new
    owner of a dead fetch thread's ident (row 1), and the fetch and
    keep-alive registries kept idents the same way (row 24).

    So the handle pins the thread itself (the module's ``_OSThread``) and
    throws only while the thread runs its body, under the thread's lock, as
    :meth:`Thread.cancel_thread` does. ``_run`` leaves the body state under
    that lock before the OS thread can end, so the ident is the thread's own
    for the whole throw. Once the body is over the throw is dropped, as
    ``throwTo`` to a finished thread is (the thread then ends masked, m7.8.16c).

    Only threads this module forks have one (registry threads, ``with_async``
    and watcher threads): :func:`my_thread_id` refuses any other caller
    (D2, Elder 2026-12-30). Equal handles name the same thread.

    Haskell: ``ThreadId`` with ``myThreadId`` and ``throwTo`` (GHC base,
    through io-classes ``MonadFork``/``MonadThrow``); resource-registry's
    ``threadId :: Thread m a -> ThreadId m`` (:func:`thread_id`).
    """

    __slots__ = ("_thread",)

    def __init__(self, thread: _OSThread[Any]) -> None:
        self._thread = thread

    @property
    def ident(self) -> int | None:
        """The OS ident while the thread runs (for logs and tests; never throw to it directly)."""
        return self._thread._thread.ident

    @property
    def thread_label(self) -> str:
        """The label the thread was forked with."""
        return self._thread._label

    def throw_to(self, exc: BaseException) -> None:
        """``throwTo tid exc``: raise ``exc`` in the thread if it still runs its body; else nothing.

        To the calling thread itself it raises at once, as GHC's ``throwTo``
        to ``myThreadId`` does. Otherwise the thread's lock is taken without
        a wait a throw could interrupt (its holders run a few bytecodes,
        masked), so a caller under ``uninterruptibleMask`` (the registries'
        ``unregister``) cannot be cut off before the throw; a throw to the
        caller meanwhile is raised as the mask ends. Each throw needs its own
        exception instance.
        """
        thread = self._thread
        if thread._thread is threading.current_thread():
            try:
                raise exc
            finally:
                exc = None  # type: ignore[assignment]  # no frame cycle: see _take_deferred
        with _MASK:
            lock = thread._lock._lock
            lock.acquire()
            try:
                ident = thread._thread.ident
                if thread._state == _IN_BODY and ident is not None:
                    # Under the lock: _run cannot reach _DONE, so the OS
                    # thread (and its ident) is this thread's throughout.
                    _throw_to(ident, exc)
            finally:
                lock.release()

    def __eq__(self, other: object) -> bool:
        return isinstance(other, ThreadId) and other._thread is self._thread

    def __hash__(self) -> int:
        return id(self._thread)

    def __repr__(self) -> str:
        return f"ThreadId({self._thread._label!r})"


def my_thread_id() -> ThreadId:
    """``myThreadId``: the calling thread, which must be one this module forked.

    Raises ``AssertionError`` in any other thread (the main thread, a plain
    ``threading.Thread``): its ident could be reused once it ends, so no
    handle to it is safe to keep (D2, Elder 2026-12-30). The node's callers,
    the block-fetch, chain-sync and keep-alive apps, all run in registry
    threads (``InitiatorConnection._fork``).
    """
    thread = getattr(_current_os_thread, "thread", None)
    if thread is None:
        raise AssertionError(
            "my_thread_id: the calling thread was not forked by vibe.core.resource_registry"
            " (a registry thread, with_async or a watcher); its ident is not safe to keep"
        )
    return ThreadId(thread)


def thread_id(thread: Thread[Any]) -> ThreadId:
    """``threadId``: the :class:`ThreadId` of a thread forked by this module.

    Haskell: resource-registry 0.4's ``threadId`` (io-classes ``asyncThreadId``).
    """
    if not isinstance(thread, _OSThread):
        raise TypeError(
            f"thread_id needs a thread from vibe.core.resource_registry, got {thread!r}"
        )
    return ThreadId(thread)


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
        is raised (RR:1096-1153). ``alloc`` runs with ``throwTo`` to this
        thread masked, as in Haskell: it must be fast, or wait only in an
        interruptible operation such as a :class:`MaskedLock` acquire.
        """
        ...

    def release(self, key: ResourceKey) -> None:
        """``release``: free the resource now (no-op if already freed) (RR:1181-1188)."""
        ...

    def unsafe_release(self, key: ResourceKey) -> None:
        """``unsafeRelease``: ``release`` without checking the caller's thread (RR:1202-1216)."""
        ...

    def count_resources(self) -> int:
        """``countResources``: how many resources are allocated now, a forked thread
        until it has ended included (RR:1077-1084; for tests, as there).
        """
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


def _uninterruptibly[R](failures: list[BaseException], step: Callable[[], R]) -> R | None:
    """Run ``step`` of a masked close until nothing interrupts it (``uninterruptibleCancel``).

    Masked, ``step`` is interrupted only where a :class:`MaskedLock` acquire
    has to wait (it raises the deferred throw there, and takes it) or by a
    signal handler that raises. Each such exception is recorded in
    ``failures`` and ``step`` runs again; each throw interrupts once. An
    ordinary ``Exception`` from ``step`` itself is recorded and gives ``None``.
    """
    while True:
        try:
            return step()
        except Exception as exc:  # rethrown by the close, as releaseResources does
            failures.append(exc)
            return None
        except BaseException as exc:  # an interrupt: recorded, and the step retried
            failures.append(exc)


def _on_loop(loop: asyncio.AbstractEventLoop) -> bool:
    try:
        return asyncio.get_running_loop() is loop
    except RuntimeError:
        return False


class _Registry:
    """The implementation of :class:`ResourceRegistry` (``RegistryState``, RR:347-383)."""

    def __init__(self) -> None:
        self._context = _capture_context()
        self._lock = MaskedLock()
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
        with self._lock.masked():
            known = tid in self._known_threads
        if not known:
            raise ResourceRegistryUsedFromUntrackedThread(self._context, context)

    def _throw_registry_closed(self, context: Context) -> NoReturn:
        assert self._closed is not None
        raise RegistryClosedException(self._context, self._closed, context)

    def _remove(self, rid: int) -> _Resource | None:
        with self._lock.masked():
            self._release_threads.pop(rid, None)
            return self._resources.pop(rid, None)

    def _deliver(self, label: str, exc: BaseException) -> None:
        """``linkTo (registryThread rr)``: throw to the owner (RR:1425-1426, 1538-1567).

        Only the first failure is thrown; while the registry is closing it is
        kept for :func:`with_registry` to raise.
        """
        failure = ExceptionInLinkedThread(label, exc)
        with self._lock.masked():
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
        """``allocateEither`` (RR:1109-1153).

        ``alloc``, the registration and the free after a close run under
        ``mask_`` (RR:1127): a throw to this thread waits until the resource
        is registered (or freed), then lands as the mask ends.
        """
        self._ensure_known_thread(context)
        with self._lock.masked():
            if self._closed is not None:
                self._throw_registry_closed(context)
            key = self._next_key
            self._next_key += 1
        with _MASK:
            a = alloc(key)
            with self._lock.masked():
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
        """``releaseAllBy`` then ``unsafeReleaseAllBy`` (RR:657-701), masked.

        ``closeRegistry`` and ``releaseAllHelper`` run under ``mask_``, and
        ``cancelThread`` is ``uninterruptibleCancel``: a throw to the owner
        meanwhile is raised once every thread has been cancelled and waited
        for and every resource freed. Here the masked registry and thread
        locks are still interruptible while their acquire waits; a step a
        throw interrupts that way is retried, so the throw cannot skip a
        thread's cancel or a resource's release.
        """
        context = _capture_context()
        if context.context_thread_id != self.owner:
            raise ResourceRegistryClosedFromWrongThread(self._context, context)
        failures: list[BaseException] = []

        def threads_newest_first() -> list[tuple[int, _OSThread[Any]]]:
            with self._lock.masked():
                return list(reversed(self._release_threads.items()))

        def close_and_list_resources() -> list[int]:
            with self._lock.masked():
                already_closed = self._closed is not None
                if not already_closed and close:
                    self._closed = context.context_call_stack
                return [] if already_closed else list(reversed(self._resources))

        with _MASK:
            # The threads first, newest first, within one shared deadline.
            deadline = time.monotonic() + THREAD_CANCEL_GRACE_S
            for rid, thread in _uninterruptibly(failures, threads_newest_first) or ():
                _uninterruptibly(failures, lambda rid=rid: self._remove(rid))
                _uninterruptibly(failures, lambda thread=thread: thread.cancel_thread(deadline))
            for rid in _uninterruptibly(failures, close_and_list_resources) or ():
                resource = _uninterruptibly(failures, lambda rid=rid: self._remove(rid))
                if resource is not None:
                    try:
                        resource.release()
                    except BaseException as exc:  # rethrown below, as releaseResources does
                        failures.append(exc)
            if failures:
                # releaseResources prefers asynchronous exceptions (RR:719-731).
                asynchronous = [e for e in failures if not isinstance(e, Exception)]
                try:
                    raise (asynchronous or failures)[0]
                finally:
                    # No frame cycle (see _take_deferred): the lists hold the exception.
                    failures = asynchronous = []

    def count_resources(self) -> int:
        """``countResources`` (RR:1077-1084).

        A thread's resource is removed by the thread itself as it ends
        (``body' rid``'s ``finally unregisterThread``, RR:1333-1337; here
        ``_fork``'s ``on_exit``), before :meth:`Thread.cancel_thread` and
        :meth:`Thread.wait_thread` return and before
        :meth:`Thread.add_done_callback`'s callbacks run.
        """
        with self._lock.masked():
            return len(self._resources)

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
                with self._lock.masked():
                    self._known_threads.add(threading.get_ident())

            def on_exit() -> None:
                with self._lock.masked():
                    self._known_threads.discard(threading.get_ident())
                self._remove(rid)

            return _OSThread(label, body, on_start=on_start, on_exit=on_exit)

        # forkThread forks under mask_ (RR:1312-1359): from the allocation to
        # the start nothing can land, so a throw can neither leave an
        # allocated thread unstarted nor land inside Thread.start (its
        # _active_limbo_lock and _started Event, M7.7.12f row 18). A throw
        # that arrives meanwhile is raised once the thread runs.
        with _MASK:
            key, thread = self._allocate_with(context, alloc, lambda t: t.cancel_thread())
            with self._lock.masked():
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
            with self._lock.masked():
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
            with self._lock.masked():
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
        with self._lock.masked():
            finished = state["done"]
        if finished:
            self._remove(key.resource_id)
        return task


class _WithRegistry(AbstractContextManager[ResourceRegistry]):
    """``withRegistry``: ``bracket newRegistry closeRegistry`` (RR:733-737).

    The release runs masked, as ``bracket`` 's does. ``__exit__`` masks the
    owner with plain loads and stores as its first statement, before any
    eval-breaker point, as :func:`general_bracket` 's handler does; the one
    point before that store is the function's own entry (its ``RESUME``),
    where a throw that was already pending lands. The carrier then runs the
    exit itself (:func:`_exit_where_landed`), so the registry is closed
    however the throw arrives (M7.7.12f row 19). Before, a throw at that
    entry, or any throw other than the registry's own failure in the
    pre-close loop, left the registry open with its threads running.
    """

    def __enter__(self) -> ResourceRegistry:
        import vibe.core.stm  # noqa: F401 -- loaded now, not first by _throw_to under a lock

        registry = _Registry()
        self._registry = registry
        self._owner = registry.owner
        self._c_owner = ctypes.c_ulong(registry.owner)
        _install_main_wake()
        return registry

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> bool:
        # Masked first, with no eval-breaker point before the store (plain
        # loads, membership tests, a dict store): GHC's bracket release runs
        # masked. A carrier already pending is cleared by the C call below
        # before the next such point and deferred.
        me = self._owner
        if me in _mask_depth:
            _mask_depth[me] = _mask_depth[me] + 1
        else:
            _mask_depth[me] = 1
        if me in _in_flight:
            _set_async_exc(self._c_owner, None)
            _take_back_in_flight(me)
        try:
            return self._exit_masked(exc, None)
        finally:
            # No frame cycle (see _take_deferred): an exception raised by the
            # exit has this frame in its traceback, and ``self`` reaches the
            # registry's ``_first_failure``.
            exc = tb = None
            del self

    def _exit_masked(self, exc: BaseException | None, arrived: BaseException | None) -> bool:
        """The exit with this thread masked one level by the caller; that level ends here.

        Marks the registry closing (no linked failure is thrown from then
        on), drops a thrown failure that has not arrived (raised below
        instead), closes the registry, then ends the mask. What leaves, in
        order: the registry's first linked failure, unless it already is
        what propagates (Haskell delivers the pending ``throwTo`` once
        ``closeRegistry`` 's mask ends, so it replaces whatever was
        propagating); else a throw from elsewhere that arrived meanwhile
        (``arrived``, one that interrupted a wait, or one deferred until the
        mask's end), delivered after the close as GHC delivers a ``throwTo``
        at the unmask; else what the close raised; else ``exc`` propagates.
        """
        registry = self._registry
        me = self._owner
        interrupts: list[BaseException] = [] if arrived is None else [arrived]

        def mark_closing() -> bool:
            with registry._lock.masked():
                registry._closing = True
                return registry._failure_thrown

        thrown = _uninterruptibly(interrupts, mark_closing)
        if thrown:
            # The failure was thrown and has not arrived: drop it, it is raised
            # below (as _clear_async_exc did, but only that throw: one from
            # elsewhere stays pending for the end of the mask).
            first = registry._first_failure
            if _rethrow_pending.get(me) is first:
                _rethrow_pending.pop(me, None)
            if _swallowed.get(me) is first:
                _swallowed.pop(me, None)
            _await_throwers(me)
            if _deferred.get(me) is first:
                _held.pop(me, None)  # first: a throw after it is deferred, as to a masked thread
                _deferred.pop(me, None)
            first = None
        close_exc: BaseException | None = None
        try:
            registry.close_registry()
        except BaseException as e:
            close_exc = e
        failure = registry._first_failure
        deferred = _mask_pop()
        outside = [e for e in interrupts if e is not failure]
        if deferred is not None and deferred is not failure:
            outside.append(deferred)
        outcome: BaseException | None = None
        if failure is not None and not (_in_chain(exc, failure) or _in_chain(close_exc, failure)):
            outcome = failure
        elif outside:
            outcome = outside[-1]
        elif close_exc is not None:
            outcome = close_exc
        if outcome is None:
            return False
        if outcome is not exc and outcome is not close_exc:
            outcome.__context__ = close_exc or exc
        try:
            raise outcome
        finally:
            # No frame cycle (see _take_deferred): ``outcome`` and the
            # registry (its ``_first_failure``, reached through ``self``
            # too) hold the exception.
            outcome = failure = close_exc = exc = arrived = deferred = None  # type: ignore[assignment]
            interrupts = outside = []
            registry = None  # type: ignore[assignment]
            del self


_WITH_REGISTRY_EXIT_CODE = _WithRegistry.__exit__.__code__


def _exit_where_landed(frame: Any, thrown: BaseException) -> BaseException:
    """A throw landed on ``_WithRegistry.__exit__`` 's entry: close the registry, then raise.

    CPython checks for a pending asynchronous exception at every function
    entry (``RESUME``), so a throw set just before the ``with`` statement
    calls ``__exit__`` lands there, before ``__exit__`` 's first statement
    can mask the thread, and ``__exit__`` never runs: the registry stayed
    open (M7.7.12f row 19). The carrier (running in the owner, at that
    entry) calls this instead of returning the throw: it masks the thread
    as ``__exit__`` would, runs the exit with the throw as one that arrived
    meanwhile, and returns what the exit raises, which the carrier hands to
    CPython to raise at the entry. So the registry is closed, and the throw
    (or the registry's first failure) leaves afterwards, as from GHC's
    masked ``bracket`` release.
    """
    local = frame.f_locals
    cm: _WithRegistry = local["self"]
    exc: BaseException | None = local["exc"]
    local = None  # type: ignore[assignment]
    _mask_push()
    try:
        cm._exit_masked(exc, thrown)
    except BaseException as outcome:
        return outcome
    finally:
        cm = exc = frame = None  # type: ignore[assignment]
    return thrown  # pragma: no cover - an arrived throw always leaves the exit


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
    started = False
    try:
        with _MASK:  # withAsync forks masked (MA:227-230; M7.7.12f row 18)
            thread.start()
            started = True
        return inner(thread)
    finally:
        if started:
            thread.cancel_thread()


def with_async[A, B](action: Callable[[], A], inner: Callable[[Thread[A]], B]) -> B:
    """``withAsync``: run ``action`` in a thread for the duration of ``inner``, then cancel it.

    Haskell: ``Control.Monad.Class.MonadAsync.withAsync`` (MA:227-230).
    """
    return _with_async("withAsync", action, inner)


def asyncio_run[A](main: Coroutine[Any, Any, A]) -> A:
    """``asyncio.run(main)`` for a thread a registry may cancel (vibe-only).

    asyncio is not safe against an exception raised at an arbitrary bytecode.
    A cancel that landed in ``call_soon`` while a future scheduled the wake-up
    of the task waiting on it left the future done and the task never woken;
    ``asyncio.run``'s clean-up then waited for that task forever, in a
    ``select`` without a timeout, so the thread outlived its registry.

    So the loop runs masked: a ``throwTo`` to this thread is deferred, and
    the loop is the interruptible wait, as a blocking operation is under
    GHC's ``mask``. The deferred throw cancels ``main``'s task (through
    ``call_soon_threadsafe``, which wakes the loop), the loop shuts down as
    for any cancelled ``asyncio.run``, and the throw is then raised as the mask
    ends, in place of the ``CancelledError``. A throw that arrives before the
    loop runs ``main`` stops it from starting. A throw that arrives while
    ``asyncio.run`` cleans up, or one that ``main`` swallows, is raised as the
    mask ends too. A blocking :class:`MaskedLock` acquire or STM ``retry``
    inside the loop is interruptible as in any masked section.

    No Haskell counterpart: Haskell has no event loops. A thread forked with
    ``fork_linked_thread`` whose body runs an event loop uses this in place of
    ``asyncio.run``, so that the registry's cancel ends it, as
    ``cancelThread`` (``uninterruptibleCancel``, RR:1278-1279) ends a thread.
    """
    me = threading.get_ident()

    async def interruptible() -> A:
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        assert task is not None

        def interrupt() -> None:  # on the loop, between two callbacks
            if me in _deferred:
                task.cancel()

        def wake() -> None:  # in the thrower, after it deferred its throw
            try:
                loop.call_soon_threadsafe(interrupt)
            except RuntimeError:  # the loop has closed: the mask's end raises it
                pass

        # Registered before the check below; _throw_to stores the throw before
        # it looks for the wake-up, so one of the two sees the other.
        _interrupters[me] = wake
        try:
            if me in _deferred:
                main.close()
                raise asyncio.CancelledError
            return await main
        finally:
            del _interrupters[me]

    with _MASK:
        return asyncio.run(interruptible())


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
    """``runWatcher`` (STM.hs:124-151) with ``blockUntilChanged`` (STM.hs:47-56).

    Both reads wait as GHC's ``atomically`` does, without bound
    (:data:`vibe.core.stm.BLOCKING`): the first read for ``wInitial = Nothing``
    (``a <- atomically getA``, STM.hs:132-136) may ``retry`` too, as
    ``ledgerDbTaskWatcher``'s ``blockUntilJust`` does while the trigger is
    ``Origin`` (Background.hs:331-335). :func:`atomically`'s default of 1000
    attempts would end the watcher with ``RuntimeError`` after 1000 commits
    anywhere, since every commit wakes every retrying transaction. It would
    also end it after about 1000 s with no commits at all: a blocked
    ``retry`` re-checks every second (``_retry_cond.wait(timeout=1.0)``) and
    :func:`atomically` counts each re-check as an attempt.
    """
    from vibe.core.stm import BLOCKING, RetryTransaction, atomically

    fingerprint = watcher.w_fingerprint
    if watcher.w_initial is None:
        a = atomically(watcher.w_reader, max_retries=BLOCKING)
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

        a, fp = atomically(block_until_changed, max_retries=BLOCKING)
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


# ---------------------------------------------------------------------------
# throwTo and withWatcher for a coroutine (vibe-only)
# ---------------------------------------------------------------------------


class AsyncThrowTarget:
    """``throwTo`` the asyncio task that made it, from any thread (vibe-only).

    Haskell has only threads: ``throwTo tid e`` raises ``e`` in ``tid`` at
    once, wherever it is blocked. A coroutine cannot take an exception at an
    arbitrary bytecode (see :func:`asyncio_run`), so here the exception is
    recorded and the task is cancelled; the code that made the target turns
    the task's ``CancelledError`` into the recorded exception with
    :meth:`reraise`. Every wait of such a task must therefore be an
    ``await`` (cancellable), not a blocking call on the loop's thread.

    :meth:`throw_to` may be called from any thread: on the target's loop it
    cancels at once, from another thread through ``call_soon_threadsafe``. A
    throw after :meth:`close`, or once the loop has closed, is dropped, as a
    ``throwTo`` to a thread that has finished does nothing. Only the first
    throw is kept: the task is already unwinding when a second arrives.

    Make it inside the task (it reads the running loop and the current task).
    """

    __slots__ = ("_loop", "_open", "_task", "_thrown")

    def __init__(self) -> None:
        self._loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        if task is None:  # pragma: no cover - always made inside a task
            raise RuntimeError("AsyncThrowTarget must be made inside a task")
        self._task = task
        self._thrown: BaseException | None = None
        self._open = True

    def throw_to(self, exc: BaseException) -> None:
        """Raise ``exc`` in the target task: record it and cancel the task. Any thread."""
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self._loop:
            self._deliver(exc)
            return
        try:
            self._loop.call_soon_threadsafe(self._deliver, exc)
        except RuntimeError:  # the loop has closed: the target is gone
            pass

    def _deliver(self, exc: BaseException) -> None:
        """On the target's loop: record the first throw and cancel the task."""
        if self._open and self._thrown is None:
            self._thrown = exc
            self._task.cancel()

    @property
    def thrown(self) -> BaseException | None:
        """The exception thrown to the task, if one was."""
        return self._thrown

    def reraise(self) -> None:
        """Raise the thrown exception, if any (call it where the task's ``CancelledError`` lands)."""
        exc = self._thrown
        if exc is not None:
            raise exc from None

    def close(self) -> None:
        """Stop taking throws: the task has left the code that handles them. On the loop."""
        self._open = False


@asynccontextmanager
async def with_watcher_async[A, FP](
    label: str, watcher: Watcher[A, FP], target: AsyncThrowTarget
) -> AsyncIterator[Thread[NoReturn]]:
    """:func:`with_watcher` around a block of a coroutine (vibe-only).

    The watcher runs in a thread of its own for the duration of the block, as
    ``withWatcher`` runs it in a ``withAsync`` thread (STM.hs:204-221). The
    ``link`` re-raises the watcher's exception as :class:`ExceptionInLinkedThread`
    in the task that owns ``target`` (:meth:`AsyncThrowTarget.throw_to`): the
    task is cancelled and its owner raises the exception with
    :meth:`AsyncThrowTarget.reraise`. On exit the thread is cancelled and
    waited for, as ``withAsync``'s ``uninterruptibleCancel``.
    """
    thread: _OSThread[NoReturn] = _OSThread(label, lambda: _run_watcher(watcher))
    thread.start()
    thread.add_link(lambda exc: target.throw_to(ExceptionInLinkedThread(label, exc)))
    try:
        yield thread
    finally:
        thread.cancel_thread()
