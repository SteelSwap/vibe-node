# 2026-12-30 — Logging, the deep-stack encode, lazy imports and the run shell's waits survive a throw (M7.7.12f S2 and S8)

**Plane:** M7.7.12f (throw-safe locks). **Branch:** `m7.7.12f-runtime`, on the core pieces (`m7.7.12f-throw-safe-locks`).

## The problem

The locks survey of 2026-12-30 found four sites on the node's runtime paths where an asynchronous throw (a registry cancel, a linked failure, the relayed `SIGTERM`) could land right after a bare lock's acquire and leave the lock held: CPython raises the throw at the check that ends the acquire's call, before the `with` block starts, so the release never runs. Each one turns into a thread that waits without end, and most of them into an exit hang:

| Row | Site | What a leaked lock froze |
|---|---|---|
| 5 | the logging handlers' `RLock` | every later log line, `logging.shutdown()` at exit included |
| 21 | `legacy_cbor`'s deep-stack lock and `stack_size` | every later deep encode; or every new thread with a 256 MB stack |
| 22 | a first import on a worker thread | the next thread to import the module |
| 23 | the `BlockchainTime` hand-over `Future`, `NodeThreads`' `stopped` events | the slot loop's thread, or a node thread at shutdown |

## What changed

```mermaid
flowchart LR
    L["logging handlers"] --> L2["MaskedHandlerLock:<br/>re-entrant MaskedLock (D4 (a))"]
    C["legacy_cbor deep-stack retry"] --> C2["lock, set and restore<br/>under masked()"]
    I["first imports on workers"] --> I2["_WORKER_LAZY_MODULES<br/>pre-imported on main"]
    R["hand-over Future, stopped Events"] --> R2["TMVar and TVars,<br/>waited with STM timeout (D3 (b))"]
```

- **Logging (row 5).** `configure_logging`'s handlers create a `MaskedHandlerLock`: Elder's D4 (a), a `MaskedLock(reentrant=True)` with the `acquire`, `release` and `_at_fork_reinit` that `logging` calls. Only the acquire and release are masked; the write itself can still be cancelled.
- **The deep-stack encode (row 21).** The lock is a `MaskedLock`, and the whole set-start-restore section runs in `masked()`.
- **Lazy imports (row 22).** `_preimport_modules` imports 159 more modules: every module the mempool, the N2C servers, the N2N inbound bundle, the ledger rules and the Plutus evaluation reach through imports, top-level and function-local alike (the review found that following function-local imports only missed 31, the LSQ query answering among them). A test recomputes that closure from the sources in a fresh interpreter, so a new lazy import on those paths fails the suite until it is added.
- **The run shell's waits (row 23).** The hand-over is a `TMVar`, and each node thread's end is a `TVar` its registry thread writes in its (masked) done callback. The main thread waits for both with STM `timeout`, which a throw interrupts at once and which takes no lock a throw can leave behind.

## Dead ends

- **A retry loop could not hit the window.** The first hand-over test held the `Future`'s lock at random moments and waited for the main thread to block entering it. The main thread spends almost all its time inside `Condition.wait`, so it blocked in the `finally` re-acquire instead (which releases on the way out) and the test never reached the leaking window. The test now pauses the waiting thread with a `sys.settrace` hook at the `call` of `__enter__` on the chosen lock, takes the lock, and lets it go on: it blocks in exactly that acquire every time.
- **The base run hung in teardown.** On the code before the fix the test fixture's `FileHandler.close()` waited for the handler lock the dead thread owned, which is row 5 itself. The fixture now gives such a handler a fresh lock before closing it.
- **Two import gates failed at integration.** The lane's targeted runs did not include them. `test_throw_safe_runtime.py` imports `legacy_cbor`, because row 21's lock lives there, so it joins the legacy importers ratchet next to `test_legacy_cbor_deep_encode.py`. The pre-import list names the legacy tx-submission module that the N2N inbound bundle imports lazily, and the M7.7.11b pending scan counts that name as a use; the run shell is now an allowed user, and M7.7.11b drops the name when it deletes the module.

## Verification

`packages/vibe-cardano/tests/node/test_throw_safe_runtime.py`: on the code before the fix 9 of its 12 tests fail, each with the leak it targets ("the handler's lock was left held", "the process-wide stack size was left at 268435456", "217 modules are left to a lazy import", "the slot loop's thread could not hand over", "the thread could not record its end"); after it, 12 of 12 pass in about 3.5 s per run. The gap entry is [Kernel — throw-safe runtime](../../specs/gaps/block_production.md#kernel-throw-safe-runtime-logging-the-deep-stack-encode-lazy-imports-and-the-run-shells-waits-m7712f-s2-and-s8).

## What is left

The S6 (storage) and S7 (network) sites of the survey. Handlers that are not ours keep `logging`'s bare lock, and the hand-over between threads is still vibe-only (Haskell runs `hardForkBlockchainTime` in the main thread).
