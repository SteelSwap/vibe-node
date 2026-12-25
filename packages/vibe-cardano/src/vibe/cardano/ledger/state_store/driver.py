"""The store and its maintenance loop, owned by one ``ResourceRegistry`` (M7.8.16c, VNODE-613).

:func:`open_with_maintenance` is the one way the node opens the ledger store. It
allocates the store in the given registry, with :meth:`StateStore.close` as its
release, and then forks :meth:`StateStore.run_maintenance` as a linked thread
labelled ``"ledgerdb-maintenance"``. This is the recipe stated in
``run_maintenance``'s docstring.

**Haskell counterpart.** ``launchBgTasks`` (ouroboros-consensus
``Storage/ChainDB/Impl/Background.hs:107-115`` at 88ae3dbc, the 11.2.4 pin) forks the
LedgerDB's maintenance in the ChainDB's registry as a linked thread
(``forkLinkedWatcher cdbRegistry "ChainDB.ledgerDbTaskWatcher"``, the watcher body is
``ledgerDbTaskWatcher`` at :325-331). It runs next to the copy-to-ImmutableDB and GC
runners, which are ``forkLinkedThread cdbRegistry`` (:143).
"Linked" means that a failure in the thread is re-raised in the registry's owner,
so the node goes down instead of running on without maintenance. That is the
intended behaviour here too: an error inside a maintenance step propagates.

**Shutdown.** Leaving the registry (``close_registry``, ``_release_all_by``)
cancels every thread, newest first, within one ``THREAD_CANCEL_GRACE_S``. Only
then does it release the resources, newest first. So the loop has been cancelled
before ``store.close`` runs. An idle loop ends within one wait slice. A loop
inside a long checkpoint is abandoned after the grace, and ``close`` then waits
for that checkpoint (the store's ``_maint_lock``). Without a registry close, call
``store.stop_maintenance()`` and then ``thread.wait_thread()``.

The store's own tests cover the loop's behaviour under cancellation, a stop that
races the fork, two drivers, the wrong order and SIGKILL:
``tests/ledger/test_state_store_cancellation.py`` and
``test_state_store_driver_review.py``. The tests of this module cover the helper's
contract: ``tests/ledger/test_state_store_driver.py``.
"""

from __future__ import annotations

from pathlib import Path

from vibe.cardano.ledger.state_store.store import StateStore
from vibe.core.resource_registry import ResourceKey, ResourceRegistry, Thread

__all__ = ["MAINTENANCE_THREAD_LABEL", "open_with_maintenance"]

MAINTENANCE_THREAD_LABEL = "ledgerdb-maintenance"
"""The maintenance thread's registry label. Haskell's is ``ChainDB.ledgerDbTaskWatcher``."""


def open_with_maintenance(
    registry: ResourceRegistry,
    state_dir: Path | str,
    *,
    release_bulk_pages: bool = True,
) -> tuple[ResourceKey, StateStore, Thread[None]]:
    """Open the store of ``state_dir`` in ``registry`` and fork its maintenance loop.

    Returns ``(key, store, thread)``. ``key`` releases the store early: release
    it only after stopping the loop (``store.stop_maintenance()``, then
    ``thread.wait_thread()``), or the loop returns by itself when the store
    closes. The store is allocated first and the loop is forked after it, as
    ``launchBgTasks`` forks its runners after the ChainDB is open.

    If ``StateStore.open`` raises, nothing is forked and the exception
    propagates. The registry has nothing to release either: ``allocate``
    registers the release only for a value it got. If ``fork_linked_thread``
    raises after the allocate (the registry is closing, or the call is off the
    owner's thread), the store stays allocated until the registry closes. That
    matches Haskell, where ``launchBgTasks`` runs after the ChainDB's resources
    are already in ``cdbRegistry``.
    """
    key, store = registry.allocate(
        lambda _rid: StateStore.open(state_dir, release_bulk_pages=release_bulk_pages),
        StateStore.close,
    )
    thread = registry.fork_linked_thread(MAINTENANCE_THREAD_LABEL, store.run_maintenance)
    return key, store, thread
