# 2026-12-27 — The forge-loop tests tick their own slots (M7.8.5c, VNODE-658/659)

**Previous entry:** [2026-12-26 — A Haskell database opens in place](2026-12-26-m7-6-4c-cardano-snapshot-codec.md)

## The problem

`test_loop_sibling_inside_the_parents_forecast_range_is_forged` (M7.8.5 block context) forged nothing once in a loaded `-n 6` full-suite run, which took 27 minutes instead of 15. It passes when run alone. The test checks one edge of the forecast range. The tip is in the forge slot and its parent is `swindow` slots before it, so the sibling's ledger view (forecast from the parent) still covers the slot, and the loop must forge.

## Root cause: the test's clock, not the loop (mechanism shown, trigger inferred)

The running-loop tests in `test_forge_loop_block_context.py` share one helper. It started the real forge loop, slept 0.6 s of wall time and then shut it down. The fake ChainDB's tip was computed from the wall clock on every read. So the result depended on two things the node does not control:

1. the forge thread had to start and finish at least one slot inside the 0.6 s window;
2. the loop's read of its slot and its read of the chain had to fall in the same 50 ms wall-clock slot.

Under 8 busy loops beside `pytest -n 6` the flake did not show: 0 failures in 560 runs. A temporary trace in the loop recorded about 13,000 slot decisions under that load. None of them read the chain in a later slot than it read the clock, so case 2 was never seen without injection; it would have to hit all 12 slots for the test to forge nothing. The first decision came at most 0.11 s after the thread started, against the 0.6 s window. Which path hit the original full-suite run was not observed. It was most likely case 1, a forge-thread stall of half a second or more in a run that took almost twice as long as usual, but that is an inference. What the injection shows is that either case produces the observed failure (`assert []`), every time:

| Injected stall | What the loop traced | Old helper | New helper |
|---|---|---|---|
| 60 ms between reading the slot and reading the chain | `TraceBlockFromFuture(current_slot=103, tip_slot=104)` in every slot | 60 of 60 runs fail | 60 of 60 pass |
| 0.7 s while the loop starts | the test stopped the loop before its first slot | 60 of 60 runs fail | 60 of 60 pass |

The loop itself behaves as Haskell's does. `forkBlockForging` runs `forge` on `knownSlotWatcher` (NodeKernel.hs:545-560, BlockchainTime/API.hs:57-70 at 88ae3dbc). That watcher reads the latest slot after each `notify` (`blockUntilChanged`, Util/STM.hs:135-156), so a slow forge skips slots there too. A chain whose tip is past the forge slot gives `TraceBlockFromFuture` (Forge.hs:226-250). This is not a node bug.

## What changed

```mermaid
sequenceDiagram
    participant T as test (_SlotTicks)
    participant L as forge loop thread
    L->>T: block_received_event.wait()  (slot decided, waiting)
    T->>T: slot += 1
    T-->>L: wake
    L->>L: wall_clock_to_slot -> slot; getBlockContext on the tip at slot - lag
    L->>T: wait() again
    Note over T,L: after the last tick: wait for the decision, then shutdown
```

- `_run_loop` now drives the loop through 12 slots that the test ticks itself (`_SlotTicks`). The loop's `wall_clock_to_slot` returns the ticked slot, and its `block_received_event` wakes only on a tick. The test moves to the next slot only after the loop is back in its wait, so every ticked slot is decided exactly once, on the chain as it is in that slot, however late the thread runs. Haskell's ThreadNet tests also drive their nodes from a mock clock (`OracularClock`, Test/ThreadNet/Network.hs:352-362).
- The fake tip trails the ticked slot instead of the wall clock.
- No time window was widened. The only timeout is a 60 s bound that catches a hung loop and decides nothing.
- All eight running-loop tests in the file use the helper. The "forges nothing" tests (tip from the future, parent one slot outside the forecast range, no protocol parameters) used to pass even if the loop never ran. Now they prove that it checked 12 slots.

Two follow-ups are left open. `test_forge_loop_gates.py`, `test_forge_loop_hotkey.py` and `test_forge_loop_nonce.py` still run the loop for fixed wall-clock windows, so they carry the same kind of risk; when they move to ticks, one test must keep the loop's real slot-boundary timeout covered, because `_SlotTicks.wait` ignores it. And the review of this change found a small node gap that the ticker does not pin: the loop never decides the slot it starts in, where Haskell's `knownSlotWatcher` does (`wInitial = Nothing`, BlockchainTime/API.hs:67; `runWatcher`, Util/STM.hs:135-137). It is recorded in the [forge-loop gap entry](../../specs/gaps/block_production.md#forging-the-forge-loop-skips-slots-that-haskells-forge-loop-checks) for the M7.8.15 port.

## Verification

- 50 loaded runs of the test, each repeating it 24 times: 1,200 executions, 0 failures.
- With the injected stalls, the old helper fails 120 of 120 loaded runs and the new one passes 120 of 120.
- A node mutant that moves the forecast bound by one slot (`slot >= max_for - 1`) still fails the test, so the test still detects that edge.
- The whole file: 10 loaded runs, each repeating it twice, all pass. The four `test_forge_loop*.py` files: 5 loaded runs and one unloaded run, all pass.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The first version of the ticker ticked twice before the loop woke, because the waiting flag was still set from the previous slot. | The test ticks only when the loop is waiting and the last tick has been consumed. |
