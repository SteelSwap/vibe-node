# 2026-12-29 — A waited-for thread is gone from the registry (M7.8.11b)

**Previous entry:** [2026-12-28 — The refused lock attempt exits, as the node does](2026-12-28-m7-2-8b-lock-test-child-process.md)

## The problem

`test_mempool_node_wiring.py::test_tx_monitor_acquire_waits_off_the_loop_while_the_state_is_held` failed once on
GitHub CI (2-4 cores, `pytest -n auto`) at `assert waiting() == []`, right after the LocalTxMonitor server was
cancelled. One OS thread labelled `LocalTxMonitorServer.acquire` was still in `threading.enumerate()`. It did not
fail in 500 local runs under CPU and GIL load.

## Root cause: the test checked something Haskell cannot see

The server's `MsgAcquire` read waits on the held mempool state in a registry thread
(`atomically_off_loop` → `call_in_registry_thread`). Cancelling the server cancels that thread and waits for it:
`_OSThread.cancel_thread` returns once `_done` is set, and `_done` is set after the registry's `on_exit` has removed
the thread's resource. That is Haskell's order: `cancelThread = uninterruptibleCancel . threadAsync`
(resource-registry 0.4.0.0, `Control/ResourceRegistry.hs`, RR:1278-1279) waits for the `Async`'s result, which is
put only after `body'`'s `finally unregisterThread` (RR:1333-1337).

After `_done.set()` the OS thread still runs a few statements and `threading`'s own bootstrap before it leaves
`threading.enumerate()`. Nothing in Haskell can observe when a finished thread's runtime object goes away. The test's
check was stronger than Haskell's guarantee, and on a busy runner it raced those last statements. The STM wait was
not the cause: the cancel's `_throw_to` calls `vibe.core.stm.wake_retrying()`, so the 1 s grace is never reached.

## A real gap behind it

Reading the bridge turned up an ordering difference. `call_in_registry_thread`'s body posted the result to the
awaiting coroutine from *inside* the body, before the thread's `on_exit` unregistered it. In Haskell a waiter
(`waitThread = wait . threadAsync`, RR:1289) gets the result only after `unregisterThread` has run. So a coroutine
could run on while the registry still counted the thread.

```mermaid
sequenceDiagram
    participant C as coroutine (event loop)
    participant T as registry thread
    participant R as registry
    C->>R: allocate key, fork_thread(action)
    T->>T: action() (the waiting atomically)
    T->>R: on_exit: remove the thread's resource (unregisterThread)
    T->>T: record outcome, _done.set()
    T-->>C: add_done_callback: post wait_thread()'s outcome
    C->>R: release key
    Note over C,R: count_resources() is back to the base
```

## What changed

- `ResourceRegistry.count_resources()` ports `countResources` (RR:1077-1084), "primarily for the benefit of
  testing", as there.
- `Thread.add_done_callback(callback)` is a vibe-only extension of the `Thread` protocol: `waitThread` for a waiter
  that must not block. `_OSThread._run` runs the callbacks after `on_exit` and `_done.set()`; one added later runs at
  once. The test fakes that wrap a `Thread` delegate it.
- `call_in_registry_thread` forks the action itself and settles its future from that callback with the thread's
  recorded outcome (`wait_thread()`). Cancel still waits for the thread; a registry close still cancels the
  coroutine and never hands it `AsyncCancelled`; a thread cancelled before its action runs now ends the wait through
  its own `AsyncCancelled` outcome, and the allocated key still ends it if a thread outlives the cancel grace.
- The flaky test checks threads the way Haskell can: `count_resources()` is the base plus two while an acquire waits
  (its thread and the bridge's key), the base again once the reply arrives, and the base after the server is
  cancelled. An `enumerate()` check that the waiting read is on an OS thread stays.
- The other "no thread is left" checks on the bridge's threads (`test_mempool_reader_writer.py`, the LocalTxMonitor
  server's `test_closing_while_await_acquire_waits_leaves_no_thread`) join the OS threads before checking them. The
  callback now runs after `_done.set()`, which widened the same race: one of them failed on the first run.

## Verification

- New `test_the_coroutine_gets_the_outcome_only_once_the_thread_is_unregistered` (result and exception): the
  thread's unregistering is slowed by 0.2 s. Run against the pre-fix bridge (a scratch copy) both cases fail with
  the thread still counted; with the fix both pass.
- New `test_a_waiter_sees_the_thread_unregistered` in the registry tests: `countResources` while the thread runs,
  and `cancel_thread`, `wait_thread` and both callback paths see it gone.
- The flaky test, 200 runs in a loop: 0 failures; six such loops in parallel: 0 failures.
- The registry, STM, mempool, N2C, TxSubmission and ChainDB test sets pass.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| `enumerate()` after a cancel races the thread's last statements, which Haskell cannot observe. | The flaky test counts the registry's resources; the other no-thread checks join first. |
| The bridge handed over the result before the thread unregistered itself. | The outcome goes through `add_done_callback`, after `on_exit`, as `waitThread` sees it. |
| Moving the post after `_done.set()` made a reader-writer no-thread check fail on the first run. | That check, and the others like it, join the threads first. |
