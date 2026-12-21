# Software Transactional Memory

Python STM implementation — optimistic concurrency with automatic retry for shared state consistency across threads.

Used by the forge loop to read tip + nonce + stake atomically, and by the peer manager / chain follower for thread-safe access to ChainDB state.

::: vibe.core.stm
    options:
      show_source: false
      members_order: source

## Resource registry (thread supervisor)

Linked threads and tasks, allocated resources and ordered shutdown, after Haskell's `Control.ResourceRegistry` (resource-registry 0.4.0.0), `link`/`withAsync` (io-classes 1.8.0.1) and the watchers of `Ouroboros.Consensus.Util.STM`. Neither package is vendored; the module docstring cites both at the versions cardano-node 11.2.4 builds with.

An exception in a linked thread or task is re-raised in the thread that created the registry. Uncaught there, it ends the process the way cardano-node's top-level handler does (`Cardano.Node.Handlers.TopLevel`): status 1 with the exception printed, or status 0 if the linked thread exited with `ExitSuccess` (`SystemExit(0)`).

```mermaid
sequenceDiagram
    participant Main as owner (main thread)
    participant Reg as ResourceRegistry
    participant T as linked thread
    Main->>Reg: with_registry()
    Main->>Reg: fork_linked_thread("NodeKernel.blockForging", body)
    Reg->>T: start (daemon thread, tracked)
    T--xT: body raises E
    T->>Main: throwTo ExceptionInLinkedThread(label, E) (+ SIGUSR2 wake)
    Main->>Reg: leave with-block: close_registry()
    Reg->>T: cancel other threads (AsyncCancelled), newest first
    Reg->>Reg: free resources, newest first
    Main--xMain: uncaught: exit status 1
```

| Haskell | Python | Used for |
|---|---|---|
| `withRegistry` | `with_registry()` | the node's top-level scope |
| `allocate` / `release` / `unsafeRelease` / `releaseAll` / `closeRegistry` | `ResourceRegistry.allocate` / `release` / `unsafe_release` / `release_all` / `close_registry` | resources freed newest first, once each |
| `forkLinkedThread` / `forkThread` | `ResourceRegistry.fork_linked_thread` / `fork_thread` | forge, mempool sync, ChainSel, network threads |
| *(none: Haskell has no event loops)* | `ResourceRegistry.fork_linked_task` | asyncio tasks of the network threads |
| `cancelThread` / `waitThread` | `Thread.cancel_thread` / `wait_thread` | |
| `ExceptionInLinkedThread`, `AsyncCancelled` | `ExceptionInLinkedThread`, `AsyncCancelled` | asynchronous exceptions |
| `RegistryClosedException`, `ResourceRegistryThreadException` | same names; the two constructors are subclasses | misuse of a registry |
| `Watcher`, `forkLinkedWatcher`, `forkLinkedWatcherAllocate`, `forkLinkedWatcherFinalize`, `withWatcher` (`Util/STM.hs`) | same names in snake_case | mempool ledger sync; one forging thread per credential |
| `link`, `withAsync` (io-classes) | `link`, `with_async` | `withWatcher` |

**Where CPython differs, and what the registry does about it** (details in the module docstring):

| Haskell | CPython | vibe |
|---|---|---|
| `throwTo` interrupts any thread, even one blocked | `PyThreadState_SetAsyncExc` fires at the next bytecode only | the main thread is woken with a no-op `SIGUSR2`; STM `retry` waiters are woken; other C calls are not interruptible |
| asynchronous exceptions escape ordinary handlers | no such class | `ExceptionInLinkedThread` and `AsyncCancelled` subclass `SystemExit`, which `except Exception` and asyncio do not swallow |
| `cancelThread` waits until the thread ends | a thread blocked in C cannot be cancelled | waits at most `THREAD_CANCEL_GRACE_S` (1 s) per thread or per registry close; a stuck thread is abandoned and ends with the process (threads are daemon threads, as GHC threads end when `main` returns) |
| `closeRegistry` runs with exceptions masked | no masking | once closing starts, failures are recorded and raised after the close |
| `linkTo` throws once; an owner that swallows it runs on | `except BaseException:` swallows it easily | the first linked failure is raised again when the `with_registry` block exits (deviation recorded in `docs/specs/gaps/block_production.md`) |

The node's thread start-up in `run.py` moves onto the registry in the runtime's thread section (plan module 8.16's wiring step, after module 2.8 creates that section).

::: vibe.core.resource_registry
    options:
      show_source: false
      members_order: source
