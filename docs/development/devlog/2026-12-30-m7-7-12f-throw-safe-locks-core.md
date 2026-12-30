# 2026-12-30 — A throw can no longer leave the registry's locks held or hit the wrong thread (M7.7.12f core pieces)

**Previous entry:** [2026-12-29 — Keep-alive's `MsgDone` was sent; the test's peer was cancelled before it read it](2026-12-29-m7-7-12e-close-at-once-keepalive-done.md)

## The problem

After the M7.7.12c cutover, a locks survey went through every place where an asynchronous throw (a registry cancel, a linked failure, the invalid-block punishment) or a raising signal handler can land between a lock's acquire and the handler that releases it. CPython raises such a throw at the check that ends a call. In `with lock:` that check runs after the C acquire has returned and before the `with` block starts, so the release never runs. GHC has no such window: `withMVar` and `bracket` take and put under `mask`, and a `throwTo` to a masked thread waits.

The survey found 28 sites. The core pieces, built here, are the ones in the registry and the kernel that the other lanes build on.

## What changed

```mermaid
flowchart LR
    A["core-A: ThreadId<br/>(punishment, keep-alive, fetch-client cancels)"] --> X["throw only while the target<br/>is in its body, under its lock"]
    B["core-B: signal relay<br/>(SIGTERM, SIGINT)"] --> Y["handler queues the exception;<br/>vibe-signals throwTos main"]
    C["core-C: MaskedCondition, masked fork,<br/>masked with_registry exit"] --> Z["no lock left held;<br/>registry always closed"]
```

- **core-A, thread handles.** The punishment captured `threading.get_ident()`. The OS reuses an ident as soon as its thread ends, so a punishment thrown after its peer's thread had gone hit whichever thread got the ident next: 200 of 200 times in the survey. A `ThreadId` now pins the registry thread itself and throws only while it is in its body, as Haskell's unique `ThreadId` and its no-op `throwTo` to a finished thread do. The keep-alive and fetch-client registries use it too.
- **core-B, signals.** The node's handlers raised `SystemExit` or `KeyboardInterrupt` in the main thread at any bytecode, past every mask. In 60 seeded trials per primitive a lock was left held, or the main thread masked for good, dozens of times. Now a handler puts the exception on a queue, and a relay thread delivers it with the registry's `throwTo`, which is what cardano-node's handler thread does to the main thread (`TopLevel.hs:101-121`).
- **core-C, registry and timer internals.** The timer's process-wide lock (left held every time a waiting caller was cancelled) is a new `MaskedCondition`. A thread's `_done` is a masked event, and `cancel_thread` waits for it uninterruptibly. Forks start masked, so a throw cannot leave `Thread.start`'s process-wide `_active_limbo_lock` held. `with_registry`'s exit masks itself before its first check point. A throw that lands at the exit's entry, before its first statement, is caught by the carrier, which runs the exit itself.

## Dead ends

- **The first `MaskedCondition` lost wake-ups.** Its interruptible wait slept in 50 ms slices. When a notify raced the end of a slice, CPython handed it to the waiter that had just timed out, and the wait then slept another slice and missed it. A seeded race test with 1 ms slices lost 12 of 200 wake-ups. The wait now reports a wake-up at a slice's end, and the caller rechecks its predicate, as after any condition-variable wake.
- **The first `Thread.start` probe lied.** A fresh thread started to check the limbo lock got the dead forker's ident, and so "owned" the leaked `RLock`. The test now reads the lock's own state.
- **The stale-ident test skipped after other tests (review).** It started plain threads one at a time, ending each that missed the old ident. The ended thread's stack was then, it seems, the next one handed out (on macOS), so once other tests had run in the process, no new thread ever got the old ident and the test skipped without checking anything. Threads that miss are now kept running until the search ends. In the same order, the test now fails on the old code and passes on the new.
- **A test the regression run missed (review).** `test_blockfetch_client_interface.py` ran its fetch clients on plain threads. The new `my_thread_id()` refuses those, so 5 tests failed. Their runners now run on registry threads, as the node's fetch clients do. No assertion changed.

## Verification

Each fix has a test that fails on the code before it and passes after: `test_throw_safe_handles.py` and `test_signal_relay.py` (`packages/vibe-cardano/tests/node/`), and `test_throw_safe_core.py` and `test_masked_condition.py` (`packages/vibe-core/tests/`). The registry, kernel, network, node and ChainDB suites that use these paths pass (1197 tests). The gap entry is [Kernel — throw-safe thread handles, signals and registry internals](../../specs/gaps/block_production.md#kernel-throw-safe-thread-handles-signals-and-registry-internals-m7712f-core-pieces).

## What is left

The rest of the survey's sites belong to the lanes, built in the same module and each with its own entry: the storage locks ([S6](2026-12-30-m7-7-12f-throw-safe-locks-storage.md)), the codec registration locks, `ControlMessageVar` and the app outcome recording ([S7](2026-12-30-m7-7-12f-throw-safe-locks-network.md)), and the logging handler locks, the run-shell waits and `legacy_cbor`'s stack-size lock ([S2 and S8](2026-12-30-m7-7-12f-throw-safe-locks-runtime.md)). asyncio's own internals are out of scope (D5). The Genesis leaky bucket must throw through a core-A `ThreadId` once it is wired (D6).
