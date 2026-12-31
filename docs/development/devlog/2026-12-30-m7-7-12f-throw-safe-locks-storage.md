# 2026-12-30 — A throw can no longer leave a storage lock held for `close_db` to wait on (M7.7.12f lane S6)

**Previous entry:** [2026-12-30 — A throw can no longer leave the registry's locks held or hit the wrong thread](2026-12-30-m7-7-12f-throw-safe-locks-core.md)

## The problem

The locks survey (2026-12-30) found the same window in the storage layer as in the registry. CPython raises an asynchronous throw at the check that ends a call, so a throw that is pending while a thread blocks in a bare lock's acquire lands just after the acquire returns, before the `with` body, and the lock stays held. In storage the throwers are the teardown cancels of the ChainDB's background threads and readers, and a signal relayed to the main thread during start-up or replay. The victim is `close_db` on the main thread, which takes the same locks: a clean shutdown becomes an exit hang.

Haskell has no such window. Its storage locks are `MVar`s and `SVar`s taken under `mask`, `RAWLock` accesses (a `bracket` and two `generalBracket`s), or STM transactions, which a `throwTo` cannot cut in half.

## What changed

```mermaid
flowchart LR
    R["VolatileDB RAWLock (6a)"] --> GB["general_bracket over a MaskedCondition<br/>(D3 a)"]
    M["VolatileDB mutex, ImmutableDB lock,<br/>iterator lock, in-memory open lock,<br/>Var, file handles (6c-6e, 10, 12, 13)"] --> ML["MaskedLock (withMVar)"]
    F["followers' lock and cdbChain wait (6b, 14)"] --> STM["re-entrant MaskedLock;<br/>STM retry on the cdbChain TVar (D3 b)"]
    Q["chain-sel queue, promises (13)"] --> MS["masked sections;<br/>STM retry for read_blocking"]
    C["index cache load count (11)"] --> TV["TVar counted in a general_bracket"]
    P["parallel readers' pool (15)"] --> MP["pool runs masked"]
```

- **The VolatileDB `RAWLock`.** Each access is now a `general_bracket` that takes the action as a function, as Haskell's `withReadAccess`, `withAppendAccess` and `withWriteAccess` are. The internal lock and its wait are the core's `MaskedCondition`. The release takes the lock without being interruptible, since Haskell's release is one `atomically` with no `retry`.
- **The plain locks.** The VolatileDB mutex, the ImmutableDB's `SVar` lock, its iterators' locks, the in-memory LedgerDB's open-handle lock, `Var` and the file handles' `MVar (Maybe Fd)` are `MaskedLock`s. The handles' `fd()` `@contextmanager` is gone: a `with` on the lock and an `open_fd` call inside it replace it.
- **The followers, the iterators and `cdbChain`.** `FollowerEnv.lock` is a re-entrant `MaskedLock`, and so (found in review) is the ChainDB iterators' `IteratorEnv.lock`, which `closeDB`'s `close_all_iterators` takes on the main thread; `implIteratorClose`'s section runs masked, as its one `atomically` cannot be cut in half. `copyToImmutableDB`'s wait for blocks to copy is an STM `retry` on the `cdbChain` `TVar` that already existed, not a `threading.Condition` over the followers' lock.
- **The chain-selection queue and the promises.** The sections that stand for one Haskell transaction run masked. `PromiseVar.read_blocking` waits with an STM `retry`, so a throw now interrupts it, as it does `readTMVar`.
- **The index cache.** A miss counts its file load in a `TVar` from a masked acquire to a masked release. Before, the miss trace ran between the count and the `try` that lowered it, and a throw there left `close` waiting with no timeout.
- **The parallel readers' pool.** It runs masked from its first `submit` to its shutdown. This matters beyond storage: a throw in `submit` left `concurrent.futures`' process-wide lock held, which blocks every later `asyncio.to_thread` in the process.

## Dead ends

- **A `@contextmanager` cannot be made safe.** `with lk.read():` calls the generator through contextlib's Python `__enter__`. A throw that lands at the end of that call is outside the `with` statement's handler, so the generator stays suspended with the access counted. The registry thread's saved exception then keeps the frame alive, so garbage collection does not close the generator either. The accesses had to become functions, as the ledger store's sections already did (Elder's decision 1, 2026-12-24).
- **The first promise test expected the wrong value.** A cancelled `try_put` blocked on the promise's lock often still completed its put. The throw arrived while the acquire waited, and the acquire took the free lock before its next check for a deferred throw. That is GHC's behaviour too, since a blocked `takeMVar` under `mask` may complete before the exception is raised. The test now accepts a put that happened whole or not at all, never a half.

## Verification

`packages/vibe-cardano/tests/storage/test_throw_safe_storage.py` has 19 tests, P1 of the survey through the real code path: hold the site's real lock, block the target in its acquire, throw, let go, then check that the lock and the teardown call that takes it go through within a second. On the code before the fix all 19 fail. Each is a lock left held, a `close` that hangs, a `read_blocking` that ignores the throw, or a closed handle still registered. After the fix all 19 pass, five runs out of five, in about 2 s. The review added three of them: the iterator environment's lock, `implIteratorClose`'s section, and a throw deferred while `InMemoryHandle.close` waits for its leaf lock, which was raised as that leaf section's mask ended and skipped the separate masked unregister. The storage, LedgerDB, ledger store and local chain-sync suites that use these paths pass. The gap entry is [Storage — throw-safe storage locks](../../specs/gaps/storage.md#storage-throw-safe-storage-locks-m7712f-lane-s6).

## What is left

An acquire that has to wait under `mask` stays interruptible, as GHC's is, so a throw can still skip `InMemoryHandle.close`'s unregister while another thread holds the lock. The handle then leaves the weak registry when it is collected. The DBs' poisoning handlers still run unmasked, where Haskell runs them in a masked release. The asyncio waiters are out of scope (D5). The sqlite LedgerDB flavor gets this audit before it is selectable (D6).
