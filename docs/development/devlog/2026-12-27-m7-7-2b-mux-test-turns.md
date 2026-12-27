# 2026-12-27 — The mux tests wait in turns, not seconds (M7.7.2b, VNODE-760)

**Previous entry:** [2026-12-26 — A Haskell database opens in place](2026-12-26-m7-6-4c-cardano-snapshot-codec.md)

## The problem

`tests/unit/test_mux.py::TestFullDuplex::test_bidirectional_communication` failed twice on CI in the same place, in a suite run that does not touch the mux. Line 502 raised `TimeoutError`:

```python
seg = await asyncio.wait_for(bearer_init.outbound.get(), timeout=1.0)
```

That line waits 1 s for the initiator's first segment. In the CI log, none of the four xdist workers printed a line for about 1.5 s around the failure. The runner had stopped the process.

## Root cause: the test's wall clock, not the mux

The path from `send` to the bearer has no timer and no I/O. `send` queues a demand on the egress queue. The muxer task wakes on the queue's event, builds one batch and hands it to `write_many` (Egress.hs:177-230, with `egress_interval` 0). The test's bearer is a pair of in-memory queues. So the segment is ready a few event-loop turns after `send`, however loaded the machine is.

A wall-clock deadline breaks that in one specific case. Suppose the process stalls for 1 s or more after the test starts its `wait_for` but before the muxer's first step. When the loop comes back, the expired timer is moved to the ready queue behind the muxer's step, in the same turn. The muxer writes the segment and queues the test task's wake-up, and then the timer cancels that task. The next turn throws `CancelledError` into a task whose result is already there, and `wait_for` turns it into `TimeoutError`.

```mermaid
sequenceDiagram
    participant T as test task
    participant L as event loop
    participant M as muxer task
    T->>L: wait_for(outbound.get(), 1.0): timer at t+1 s
    Note over L: process stalled for 1 s or more
    L->>M: run the muxer's step (queued before the stall)
    M->>T: segment written, wake-up queued
    L->>T: expired timer: cancel the task
    T-->>T: next turn: CancelledError, then TimeoutError
```

| Injected stall | Old test | New test |
|---|---|---|
| 1.05 s blocking sleep in the first `Multiplexer.run` step (before the muxer runs) | `TimeoutError`, 3 of 3 | passes, 3 of 3 |
| 1.05 s blocking sleep inside `write_many` (the muxer is already running) | passes | passes |

The second row is why the stall has to land before the muxer's step. Inside `write_many`, the test's wake-up is queued before the timer is.

## What changed

Every wait in the file is now `await settle(aw)`. `settle` fails if `aw` is not done within 100 event-loop turns (`SETTLE_TURNS`). That is logical time: a stalled process cannot fail a mux that delivers, and a mux that never delivers fails in about 2 ms instead of after a second. The most any wait in the file takes is 13 turns. The paths have no timer and no I/O, so that count does not grow with load.

- All 55 waits in `tests/unit/test_mux.py` change, the 1 s and the 2 s ones alike. Each had the same window, so fixing only line 502 would have left 54 copies of the cause.
- The one wall-clock wait in `packages/vibe-core/tests/multiplexer/test_mux.py` changes too.
- No window was widened. No wall-clock bound decides network-mux's own bidirectional test, `prop_mux_snd_recv_bi` (test/Test/Mux.hs:472-639 at ouroboros-network f4bf3dd0). Its exchanges block on its queues, and its queue bearer is built with an SDU timeout of -1. Its one `timeout 10` caps a wait for the mux counters to settle, and its result is discarded (`_ <- timeout 10 ...`): the counters are then checked by value, so an expired wait fails nothing by itself. The Haskell-derived on-demand tests in `packages/vibe-core/tests/multiplexer/test_on_demand_start.py` already wait in turns (`_settle`).
- No node code changed.

The stall itself is a separate question, being chased in the suite that showed it. The two CI failures hit the same worker after the same sequence of files, which points to a deterministic pause in that worker, such as a full garbage collection, rather than runner noise. The test is now immune to it either way.

## Verification

- 50 loaded runs (8 busy loops beside `pytest -n 6`) of `tests/unit/test_mux.py` and `packages/vibe-core/tests/multiplexer/`: 228 tests each, 0 failures.
- The injected stall fails the old test 3 of 3 and passes the new one 3 of 3.
- Three mux mutants fail the new test in about 2 ms each: a muxer that never hands its batch to the bearer, one that hands it over only after 150 turns, and a demuxer that never receives an injected segment.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The first injection, a stall inside `write_many`, did not reproduce the failure. | Reading asyncio's `_run_once` showed why: the wake-up was queued before the timer. A stall before the muxer's first step reproduces it every time. |
