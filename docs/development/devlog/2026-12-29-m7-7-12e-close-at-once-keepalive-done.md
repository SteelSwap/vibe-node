# 2026-12-29 — Keep-alive's `MsgDone` was sent; the test's peer was cancelled before it read it (M7.7.12e)

**Previous entry:** [2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)

## The problem

`packages/vibe-cardano/tests/node/test_n2n_apps.py::test_close_at_once_tears_the_connection_down` failed about once a day on CI runners (2 to 4 cores, `pytest -n auto`). The failing line was:

```python
assert ("KeepAliveDone", None) in peer.served_log, outs
```

In the failing run all three apps had ended with `AsyncCancelled`: block fetch, then chain-sync, then keep-alive. The peer's log had the three `RollForward`s and the three `Block`s but no `KeepAliveDone`. The question was whether our close path can cancel keep-alive before it sends `MsgDone`, where Haskell's order would not allow that.

## What Haskell guarantees

On `closePeerConnection`, Haskell's keep-alive client, its registry and the mux run in this order (ouroboros-network f4bf3dd0):

1. `keepAliveClient` reads `Terminate` in `decisionSTM`, the transaction that races the next ping's `registerDelay` after each pong. It answers `SendMsgDone` (`ouroboros-network/lib/Ouroboros/Network/KeepAlive.hs:42-103`).
2. The driver's `send` appends the bytes to the protocol's Wanton and queues a demand for the muxer in one transaction. Once `send` returns, the bytes are the muxer's to write (`muxChannel`, `network-mux/src/Network/Mux.hs:850-900`).
3. Only then does the client return. `bracketKeepAliveClient`'s `unregister` throws `AsyncCancelled` to the peer's fetch client if it is still registered (`ouroboros-network/lib/Ouroboros/Network/KeepAlive/Registry.hs:43-96`).
4. A thread killed that way shuts the mux down (`miniProtocolKilled`, `network-mux/src/Network/Mux.hs:547-579`). `cancelGroup` stops the mini-protocol threads, not the muxer. The monitor then waits up to 2 s for the egress queue to drain before it lets the job pool stop the muxer. `Mux.stop` does the same (`monitor`'s `CmdShutdown` branch, `network-mux/src/Network/Mux.hs:730-742`).

So `MsgDone` is queued before anything can kill the mux, and the muxer gets to write it. The test's requirement is Haskell's.

## What we found

The node does the same. Keep-alive's `send` runs on the mux loop (`LoopChannel`) and queues the demand. That wakes the muxer task in the same loop turn, before keep-alive's thread even learns that the send returned. The runner's `_close_mux` reaches the mux loop later, so the muxer has already written `MsgDone` to the bearer. Neither suspected ordering happened: keep-alive was not cancelled before it sent (a), and the mux did not stop with `MsgDone` still queued (b).

The harness lost it. `Peer.overview` ran the peer's side as a linked thread of the connection's own registry. Once the node's runner returned, that registry closed and cancelled the peer's thread. A real peer is another process and reads every byte that reached its socket before it sees the close. The harness peer could be cancelled before it had a turn:

```mermaid
sequenceDiagram
    participant KA as keep-alive (node)
    participant MX as node mux loop
    participant R as runner / overview
    participant P as peer loop (harness)
    KA->>MX: send MsgDone (queued)
    MX->>P: muxer writes MsgDone to the pipe
    Note over P: no CPU turn yet
    KA->>R: unregister kills the fetch client; the runner cancels, closes the mux
    R->>P: registry close: AsyncCancelled to the peer's thread
    P-->>P: demuxer delivers MsgDone, but the cancel reaches the peer's main first
    P-->>P: keep-alive server cancelled before it handles MsgDone
```

A forced interleaving reproduces the CI failure exactly. It stalls the peer's loop from the first teardown message (`MsgClientDone` or `MsgDone`) until the overview throws to it. The result was 5 of 5 failures, each with all three apps `AsyncCancelled` and no `KeepAliveDone`. The event trace shows the node writing `8102` (`MsgDone`) before it closes, and the peer reading it after the throw.

## What changed

- `n2n_harness.py`, `Peer.overview`: after the runner returns, the overview waits (in 50 ms slices, up to `PEER_END_WAIT`, 5 s) for the peer's side to read the close and end by itself. Only then does its registry close. The runner always closes the bearer last, so the peer reads what the node wrote, then the close, and ends in milliseconds. Haskell's own peer simulator has no such window: its servers use `createConnectedChannels`, with no mux and no bearer to close.
- `test_n2n_apps.py`: the close-at-once docstring now gives the Haskell order above. It explains why `KeepAliveDone` is required in every branch. The assertion is unchanged. The sibling test, `test_terminate_ends_the_apps_and_leaves_nothing_behind`, asserts the same thing and had the same window. The harness fix covers it.
- No node code changed. One mux difference came up along the way and is now recorded in the networking gap entry on the mux's job structure. vibe's `Multiplexer.close` cancels the muxer at once, without Haskell's drain of up to 2 s. A mini-protocol's end also does not wait for its Wanton to empty (`miniProtocolJob`, `network-mux/src/Network/Mux.hs:321-396`, the wait at :386). Neither applies here, since the runner closes only after the muxer has taken the bytes. A muxer blocked in a socket `drain` at the close could drop a queued message, though, where Haskell would wait.

## Verification

- With the fix, the forced interleaving passes 10 of 10. The peer's keep-alive server returns after the node's close, and the peer ends by itself: nothing throws to it.
- A mutant keep-alive that never sends `MsgDone` fails both teardown tests on the `KeepAliveDone` assertion.
- `test_close_at_once_tears_the_connection_down`, 300 runs without load: 0 failures (239 runs took the kill branch, 61 the clean one).
- The same 300 runs under load (a busy-loop process on every core, two GIL-holding threads in the test process, a 1 ms switch interval): 0 failures (243 kill branch, 57 clean).
- `test_terminate_ends_the_apps_and_leaves_nothing_behind`, 100 runs: 0 failures.
- The N2N app, runner, keep-alive, registry and mux tests (`pytest -n 4`): 587 passed.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The first forced stall, a sleep after the peer read `MsgDone`, did not fail the test. | The keep-alive server's wake-up was then queued ahead of the cancel. The stall has to start before the peer's demuxer reads anything of the teardown. |
| The test module's existing `Network/Mux.hs:547-575` citation resolved to ouroboros-network's framework `Mux.hs` in the citation audit. | It is now the full `network-mux/src/Network/Mux.hs:547-579` path. |
