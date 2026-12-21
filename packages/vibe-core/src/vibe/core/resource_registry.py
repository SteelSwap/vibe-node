"""Control.ResourceRegistry -- linked threads, allocated resources and ordered shutdown.

Contract module (M7 rework plan §2.2, S8b row; §2.3 #13). m7.8.16 implements
it and replaces the node's unsupervised ``daemon=True`` threads: an exception
in any linked thread or task is re-raised in the thread that owns the
registry, so the node process exits non-zero instead of lingering, as a
Haskell node does when a ``forkLinkedThread`` thread dies.

Haskell sources:

* ``Control.ResourceRegistry`` from the ``resource-registry`` package (a
  dependency of ouroboros-consensus 5.5.0.0). **It is not vendored**, so its
  semantics are taken from its uses in ouroboros-consensus (``withRegistry``,
  ``allocate``, ``release``, ``forkLinkedThread``, ``cancelThread``,
  ``waitThread``, ``closeRegistry``) and from its Haddock documentation.
* ``Ouroboros.Consensus.Util.STM`` (``STM.hs`` below =
  vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
  Ouroboros/Consensus/Util/STM.hs): ``Watcher`` and the linked watcher threads
  (the mempool's ledger-sync thread, the forging threads).
* ``link`` and ``withAsync`` from ``Control.Monad.Class.MonadAsync``
  (io-classes; not vendored), used by ``withWatcher``.

**asyncio.** Haskell has only threads. vibe also runs asyncio event loops
(one per network thread), so the registry also links asyncio tasks
(:meth:`ResourceRegistry.fork_linked_task`), with the same semantics: the
task's exception is re-raised in the registry's owner. This is the only
member without a Haskell counterpart; the deviation is recorded in
``docs/specs/gaps/block_production.md`` (approved 2026-12-21).

**STM readers.** A :class:`Watcher`'s ``w_reader`` is an STM action; in vibe it
is a function of a ``vibe.core.stm.Transaction`` (typed ``Any`` because a
contract may not import ``vibe.core.stm``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, NoReturn, Protocol

__haskell_api__ = "Control.ResourceRegistry"

__all__ = [
    "ExceptionInLinkedThread",
    "ResourceKey",
    "ResourceRegistry",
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

_STUB = "lands in m7.8.16-thread-supervisor"


class ExceptionInLinkedThread(Exception):
    """An exception from a linked thread, re-raised in the registry's owner.

    ``label`` is the thread's label (``forkLinkedThread``'s ``String``
    argument, e.g. ``"NodeKernel.blockForging"``); ``exception`` is the
    original exception, also set as ``__cause__``.

    Haskell: ``Control.ResourceRegistry.ExceptionInLinkedThread`` (resource-registry;
    not vendored).
    """

    def __init__(self, label: str, exception: BaseException) -> None:
        super().__init__(f"exception in linked thread {label!r}: {exception!r}")
        self.label = label
        self.exception = exception
        self.__cause__ = exception


@dataclass(frozen=True, slots=True)
class ResourceKey:
    """Handle to a resource allocated in a registry, used to release it early.

    Haskell: ``Control.ResourceRegistry.ResourceKey m`` (opaque; resource-registry).
    """

    resource_id: int


class Thread[A](Protocol):
    """A thread forked in a registry; it is cancelled when the registry closes.

    Haskell: ``Control.ResourceRegistry.Thread m a`` with ``cancelThread`` and
    ``waitThread`` (resource-registry).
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


class ResourceRegistry(Protocol):
    """A scope owning resources and threads, released in reverse order on close.

    Semantics (resource-registry):

    * resources are released in the reverse order of allocation, once each,
      when the registry closes or when released early by key;
    * a thread forked with :meth:`fork_linked_thread` is cancelled on close,
      and if it terminates with an exception that exception is re-raised in
      the registry's owner thread as :class:`ExceptionInLinkedThread`;
    * a closed registry refuses new allocations.

    Haskell: ``Control.ResourceRegistry.ResourceRegistry m`` (resource-registry).
    """

    def allocate[R](
        self, alloc: Callable[[int], R], free: Callable[[R], None]
    ) -> tuple[ResourceKey, R]:
        """``allocate``: run ``alloc`` and register ``free`` to run at close.

        ``alloc`` receives the new resource's ``ResourceId`` (an ``int``;
        ouroboros-consensus ignores it, e.g. ``allocate registry (const
        allocater) finalizer`` at STM.hs:185). Allocation is exception-safe:
        ``free`` is registered atomically with the allocation.
        """
        ...

    def release(self, key: ResourceKey) -> None:
        """``release``: free the resource now (no-op if already freed)."""
        ...

    def unsafe_release(self, key: ResourceKey) -> None:
        """``unsafeRelease``: free the resource without checking the caller's thread."""
        ...

    def release_all(self) -> None:
        """``releaseAll``: free every resource, newest first, leaving the registry open."""
        ...

    def fork_thread[A](self, label: str, body: Callable[[], A]) -> Thread[A]:
        """``forkThread``: a thread owned by the registry, not linked."""
        ...

    def fork_linked_thread[A](self, label: str, body: Callable[[], A]) -> Thread[A]:
        """``forkLinkedThread``: a thread owned by and linked to the registry.

        Its exception is re-raised in the registry's owner. Used for every
        long-running node thread (forging, mempool sync, ChainSel, network).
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
        """
        ...

    def close_registry(self) -> None:
        """``closeRegistry``: cancel the threads, then free the resources, newest first."""
        ...


def with_registry() -> AbstractContextManager[ResourceRegistry]:
    """``withRegistry``: a registry for the ``with`` block, closed on exit.

    The registry's owner is the thread that entered the block; linked-thread
    exceptions are re-raised there.
    """
    raise NotImplementedError(f"with_registry {_STUB}")


def link(thread: Thread[Any]) -> None:
    """``link``: re-raise ``thread``'s exception in the calling thread.

    Haskell: ``Control.Monad.Class.MonadAsync.link`` (io-classes; not vendored).
    """
    raise NotImplementedError(f"link {_STUB}")


def with_async[A, B](action: Callable[[], A], inner: Callable[[Thread[A]], B]) -> B:
    """``withAsync``: run ``action`` in a thread for the duration of ``inner``, then cancel it.

    Haskell: ``Control.Monad.Class.MonadAsync.withAsync`` (io-classes; not vendored).
    """
    raise NotImplementedError(f"with_async {_STUB}")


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


def fork_linked_watcher[A, FP](
    registry: ResourceRegistry, label: str, watcher: Watcher[A, FP]
) -> Thread[NoReturn]:
    """``forkLinkedWatcher``: run ``watcher`` forever in a linked thread.

    If ``w_initial`` is ``None`` the watcher first notifies with the current
    value; then it blocks until the fingerprint changes, notifies, repeats.

    Haskell: STM.hs:154-166 (``runWatcher`` STM.hs:124-151).
    """
    raise NotImplementedError(f"fork_linked_watcher {_STUB}")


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
    raise NotImplementedError(f"fork_linked_watcher_allocate {_STUB}")


def fork_linked_watcher_finalize[A, FP](
    registry: ResourceRegistry,
    label: str,
    watcher: Watcher[A, FP],
    finalizer: Callable[[], None],
) -> Thread[NoReturn]:
    """``forkLinkedWatcherFinalize``: a linked watcher thread that runs ``finalizer`` on exit.

    Haskell: STM.hs:188-202.
    """
    raise NotImplementedError(f"fork_linked_watcher_finalize {_STUB}")


def with_watcher[A, FP, R](label: str, watcher: Watcher[A, FP], inner: Callable[[], R]) -> R:
    """``withWatcher``: run ``watcher`` in a linked ``with_async`` thread around ``inner``.

    Haskell: STM.hs:204-221.
    """
    raise NotImplementedError(f"with_watcher {_STUB}")
