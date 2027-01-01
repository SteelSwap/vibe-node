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
| *(none: Haskell has no event loops)* | `asyncio_run` | an event loop in a thread a registry cancels (the `PrometheusSimple` endpoint) |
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
| `mask`: a `throwTo` to a masked thread waits until it unmasks (or blocks) | no masking | a per-thread mask depth that the registry's own `throwTo` honours: a throw to a masked thread is deferred and the thread raises it itself when it unmasks (m7.8.16b) |
| `withMVar` / `RAWLock.withWriteAccess` (`bracket`): acquire and release masked, body unmasked | a failure landing just after a bare `threading.Lock` acquire leaves it held | `MaskedLock`: `with lock:` is `withMVar`, `with lock.masked():` is `withMVarMasked`; the registry's own locks use the masked form |
| `atomically` is never cut inside its commit: a `throwTo` lands before the transaction, after it, or while it blocks in `retry` | a failure landing just after the commit lock's C `acquire` (inside `threading.Condition.__enter__`) left `vibe.core.stm`'s commit lock held for good, so every later `atomically` in the process blocked (a CI hang of 2026-12-30, after the M7.7.12c cutover had live threads take `throwTo`) | `atomically`, `wake_retrying` and `set_retry_observer` run masked once the registry is loaded, with `retry` still interruptible; a throw during a transaction is raised when it ends, committed or not (M7.7.12c, `packages/vibe-core/tests/test_stm_async_exceptions.py`; about 0.5 µs more per transaction) |
| `closeRegistry` runs with exceptions masked; `cancelThread` is `uninterruptibleCancel` | no masking | the close is masked: a throw to the owner is raised after every thread is cancelled and waited for and every resource freed, and a close step a waiting lock acquire lets it interrupt is retried; the registry's own linked failures are recorded and raised after the close (m7.2.11c) |
| a thread blocked in an interruptible operation receives a `throwTo` | asyncio is not safe against an exception at an arbitrary bytecode: a cancel inside it can wedge `asyncio.run`'s shut-down | `asyncio_run` runs the loop masked; a throw cancels the loop's main task and is raised once the loop has shut down (m7.2.11c) |
| `atomically` has no retry limit: a `retry` blocks until a `TVar` it read changes | `vibe.core.stm.atomically` gives up after `max_retries` attempts (default 1000), and every commit wakes every retrying transaction | both of a watcher's reads pass `max_retries=BLOCKING`: the change loop and, for `w_initial=None`, the first read (`runWatcher`, STM.hs:132-136; M7.8.16e) |
| `linkTo` throws once; an owner that swallows it runs on | `except BaseException:` swallows it easily | the first linked failure is raised again when the `with_registry` block exits (deviation recorded in `docs/specs/gaps/block_production.md`) |

### Masked locks (m7.8.16b, VNODE-641)

Haskell guards shared ChainDB and LedgerDB state with `RAWLock.withWriteAccess` (for example `copyToImmutableDB`, `ChainDB/Impl/Background.hs:171`, and `implGarbageCollect`, `LedgerDB/V2.hs:353`), and other state with `withMVar`. Both are a `bracket`: acquire masked, body with the caller's masking state restored, release masked. GHC delivers a `throwTo` to a masked thread only when it unmasks or blocks, so a linked failure can never leave such a lock held.

With a bare `threading.Lock`, CPython can raise the failure right after the acquire returns, before the `with` body starts, so `__exit__` never runs and the lock stays held. When it was the registry's own lock, the close then deadlocked: in 150-run stress runs on the old code, two of three seeds hung. `vibe.core.resource_registry.MaskedLock` closes that hole:

```mermaid
sequenceDiagram
    participant O as owner thread
    participant L as MaskedLock
    participant T as linked thread
    O->>O: mask (depth 1)
    O->>L: acquire (interruptible: a wait ends with a deferred failure, without the lock)
    T--xT: body raises E
    T->>O: throwTo ExceptionInLinkedThread: O is masked, so deferred
    O->>O: restore (depth 0): deferred failure raised here
    O->>L: onException: release (one C call)
    O--xO: ExceptionInLinkedThread propagates, lock free
```

* `with lock:` is `withMVar`. A failure during the body interrupts it, and the lock is released by the bare lock's own C `__exit__`, so nothing can land between the end of the body and the release.
* `with lock.masked():` is `withMVarMasked`. The whole section is masked and the failure is raised once the lock is released. The registry uses it for its own state, which Haskell updates with `atomically`.
* Under Haskell's `mask`, a blocking operation is still interruptible. Here only a `MaskedLock` acquire that has to wait is: it waits in 50 ms slices and checks for a deferred failure between them.
* An acquire of a free lock is not interruptible, as a `takeMVar` on a full MVar never blocks. Inside an enclosing masked section, `restore` returns to that masked state, so `with lock:` takes the free lock and runs its body masked, and a failure already deferred arrives only when the enclosing section ends.
* Use a `MaskedLock` in a `with` statement only. `contextlib.ExitStack.enter_context` refuses it with `TypeError` before taking it: the lock's `__exit__` exists on instances only, and `enter_context` looks it up on the class first. Before that guard, `enter_context` took the lock and then failed, leaving it held.
* For cleanup that must never wait (a finaliser), `try_acquire()` and `release()` are `tryTakeMVar` and `putMVar`: never waiting, and bare, so the caller restores the count whatever lands. A re-entrant lock also has `owned()`, `held()` and `release_to(keep)`. They are vibe-only, since an MVar has no owner.
* `ResourceRegistry.allocate` runs `alloc` and the registration masked, as `allocateEither` does (`mask_`): a failure lands before the resource is made or after it is registered, never in between, so nothing is made and lost. Like Haskell's, `alloc` must be fast or wait only in an interruptible `MaskedLock` acquire.
* What stays unmasked: STM commits and signal handlers.
* A deferred failure is raised as `try: raise deferred` / `finally: deferred = None`, and so are the registry's other rethrows (`_throw_to` to the calling thread, the release and close failures, `wait_thread`), and a registry thread clears its locals as it ends. A local that still held the exception would make a cycle with its traceback, and the caller's frames, with any SQLite cursor they hold, would outlive the dropped exception until the next collection. GHC exceptions hold no frames, so Haskell has no counterpart; `test_resource_registry_deferred_cycle.py` checks every site with the collector off.

Fault injection runs in `packages/vibe-cardano/tests/node/test_resource_registry.py`. A linked thread fails while the owner is waiting for, holding or releasing a lock, with the owner on the main thread or on a worker. In every run the owner gets `ExceptionInLinkedThread` within 2 s and the lock is free afterwards. A separate subprocess stress test exits with status 1. Another stress test allocates in a tight loop while a linked thread fails at a random moment: no resource leaks in 450 runs (27 leaked in 150 runs unmasked), and a throw that arrives during `alloc` lands with the resource registered. The ledger store's locks move onto `MaskedLock` in a follow-up to #208 (its open question 39).

The node's thread start-up in `run.py` moves onto the registry in the runtime's thread section (plan module 8.16's wiring step, after module 2.8 creates that section).

::: vibe.core.resource_registry
    options:
      show_source: false
      members_order: source
