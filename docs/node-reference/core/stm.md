# Software Transactional Memory

Python STM implementation — optimistic concurrency with automatic retry for shared state consistency across threads.

Used by the forge loop to read tip + nonce + stake atomically, and by the peer manager / chain follower for thread-safe access to ChainDB state.

::: vibe.core.stm
    options:
      show_source: false
      members_order: source

## Resource registry (contract)

Linked threads and tasks, allocated resources and ordered shutdown, after Haskell's `Control.ResourceRegistry` (not vendored: semantics from its uses in ouroboros-consensus) and the watchers of `Ouroboros.Consensus.Util.STM`. An exception in any linked thread is re-raised in the registry's owner, so the node exits non-zero instead of running on with a dead thread. M7.8.16 implements it.

| Haskell | Python | Used for |
|---|---|---|
| `withRegistry` | `with_registry()` | the node's top-level scope |
| `allocate` / `release` / `releaseAll` / `closeRegistry` | `ResourceRegistry.allocate` / `release` / `release_all` / `close_registry` | resources freed newest first |
| `forkLinkedThread` / `forkThread` | `ResourceRegistry.fork_linked_thread` / `fork_thread` | forge, mempool sync, ChainSel, network threads |
| *(none: Haskell has no event loops)* | `ResourceRegistry.fork_linked_task` | asyncio tasks of the network threads |
| `cancelThread` / `waitThread` | `Thread.cancel_thread` / `wait_thread` | |
| `ExceptionInLinkedThread` | `ExceptionInLinkedThread` | re-raised in the owner |
| `Watcher`, `forkLinkedWatcher`, `forkLinkedWatcherAllocate`, `forkLinkedWatcherFinalize`, `withWatcher` (`Util/STM.hs`) | same names in snake_case | mempool ledger sync; one forging thread per credential |
| `link`, `withAsync` (io-classes) | `link`, `with_async` | `withWatcher` |

::: vibe.core.resource_registry
    options:
      show_source: false
      members_order: source
