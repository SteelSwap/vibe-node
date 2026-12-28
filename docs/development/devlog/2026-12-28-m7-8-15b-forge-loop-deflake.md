# 2026-12-28 — A held view, waited for, not slept for (M7.8.15b, VNODE-579)

**Previous entry:** [2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)

## The problem

`test_kernel_ledger_view.py::test_forge_loop_forges_again_once_a_view_is_held` failed once in a loaded `-n 6` full suite and passed alone. It checks that `exitEarly` after `TraceNoLedgerView` ends only the slot, not the forge thread (`forge`, ouroboros-consensus-diffusion `NodeKernel/Forge.hs:343-351` at the pinned 11.2.4 sources): after slots with no ledger view, the next slot with one is checked and forged, on the same thread.

The test started the real forge loop (50 ms slots) with the kernel holding a view, then, from the test thread, removed the view, slept 0.3 s, put it back and slept 0.5 s. The milestones table recorded the suspected cause as the two windows: under load no slot might land in one of them.

## Root cause: the start race (measured)

Thirty runs of the old test beside 16 busy loops failed 3 times. All three failures were the same assertion, and none was a window too short:

```
assert 104 > 110
 where 104 = min([104, 111, 112, ...])   # run.forged; max(missing) = 110
```

The loop thread forged its first slot on the held view before the test thread got the CPU back to remove it. That forged slot comes before the missing ones, so `min(forged) > max(missing)` fails. The node behaved as Haskell's does; the test raced its own setup.

## What changed

```mermaid
sequenceDiagram
    participant T as test
    participant L as forge loop thread
    Note over T: kernel.ledger_view = no_view (before the loop starts)
    T->>L: start
    L->>L: slot s: NoHeldLedgerView -> TraceNoLedgerView, exitEarly
    L-->>T: record (wait_for_trace "NoLedgerView")
    T->>T: kernel.ledger_view = held
    L->>L: slot s' > s: TraceLedgerView, NodeIsLeader, ForgedBlock
    L-->>T: TraceDidntAdoptBlock (the harness adopts nothing)
    T->>L: shutdown, join
```

- The kernel holds no view from the loop's first slot, so no slot can be forged before a missing one.
- The test waits on the loop's own traces instead of sleeping: a `TraceNoLedgerView` whose reason is `NoHeldLedgerView`, then the forged block's `TraceDidntAdoptBlock` (traced after `add_block_inline`, so the forged slot is recorded when the wait returns). `_TraceLog` is the `_Records` handler with a condition variable that `emit` notifies.
- The only time bound is `TRACE_WAIT`, 300 slots (15 s): it stops a broken loop from hanging the test and decides nothing in a passing run. Two waits stay well under CI's 60 s per-test timeout.
- `_run_forge_loop` now sets the shutdown event and joins the thread in its `finally`, so a failed wait does not leave the loop running.

The file's other running-loop tests still run the loop for fixed wall-clock windows (0.6 s, and 0.8 s for the once-per-epoch warning). They were not part of this item and were not seen to fail.

## Verification

- The new test, 30 runs beside 6 busy loops: 0 failures. 30 runs beside 16 busy loops: 0 failures. The old test beside 16: 3 of 30 fail.
- Mutant: the loop's `continue` after `TraceNoLedgerView` made a `return` (`exitEarly` ending the thread). The test fails on its second wait ("no DidntAdoptBlock trace within 15.0 s").
- The whole file passes.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The recorded suspicion (windows too short under load) did not match the measured failures (a slot forged before the view was removed). | The kernel starts without a view; the windows are replaced by trace waits. |
| A failure inside `during` left the forge thread running, because shutdown was set only on the success path. | Shutdown and join moved into the harness's `finally`. |
