# 2026-12-28 — The mux owns its runs, and hands back what they did not read (M7.7.4d, VNODE-460)

**Previous entry:** [2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)

## The problem

A responder ends when the peer sends `MsgDone`. If the peer sent more bytes in the same SDU, the driver has already read them: they sit in its receive buffer as the trailing input of the last decode. Haskell's mux does not drop them. The run returns `runPeerWithLimits`'s `(a, Maybe trailing)` (`Ouroboros/Network/Driver/Limits.hs:400-425`), and the mini-protocol job pushes `trailing` back to the front of the ingress queue in its last transaction (`pushBackIngressQueue`, network-mux `Network/Mux.hs:390-393`). The inbound governor restarts the responder, and the new run reads those bytes first.

vibe's runs dropped them. Two cases were known:

| Bytes on one SDU | Haskell 11.2.4 | vibe before M7.7.4d |
|---|---|---|
| peer sharing `82 02 00` (`MsgDone`, then `00`) | the restarted responder fails on `00`, the connection closes | `00` dropped, the connection stays open |
| local tx-submission `81 03 ff ff` (`MsgDone`, then `ff ff`) | the connection closes | `ff ff` dropped, the connection stays open |

No Haskell client sends after `MsgDone` in the same SDU, so nothing live hit this. But the challenge is adversarial: a disagreement on a malformed input is a disagreement.

The same job structure was missing in two more ways. The mux did not own the runs, so it could not cancel them when it stopped or failed (`withJobPool`, Mux.hs:280-290). And nothing made the end-of-run check: a `StartEagerly` direction that ends with bytes left is `UnexpectedIngress` (Mux.hs:374-380).

## What changed

`MiniProtocolChannel.run_mini_protocol` is `runMiniProtocol` (Mux.hs:930-1060). Each run is a job of the mux's `JobPool`, a port of `Control.Concurrent.JobPool` (`withJobPool`, `forkJob`, `closeJobPool`):

```mermaid
flowchart TD
    A["run_mini_protocol(action)"] --> B["job in the mux's JobPool"]
    B --> C["start by the start mode<br/>(on demand: first SDU)"]
    C --> D["action(channel) -> (result, trailing)"]
    D -->|clean end| E{"StartEagerly with<br/>bytes left?"}
    E -->|yes| F["UnexpectedIngress"]
    E -->|no| G["StatusIdle; push trailing back<br/>to the front of the ingress queue"]
    G --> H["completion: result"]
    D -->|throws| I["completion: the exception;<br/>the mux fails (MiniProtocolException)"]
    F --> I
    J["the mux stops or fails"] --> K["closeJobPool: runs cancelled,<br/>oldest first, before the channels close;<br/>completion: MuxShutdown"]
```

- `IngressQueue.push_back` is `pushBackIngressQueue` (`Types.hs:400-405`). Haskell's `recv` takes the whole queue at once, so everything a run took and did not use is its remainder. vibe's `recv` hands out one SDU per call, so the remainder is the driver's trailing bytes plus the SDUs the run never reached. Both go back in front of the queue and into its byte count, as Haskell's do.
- `ProtocolRunner.trailing` is the driver's final `Maybe bytes`. The five N2N servers (keep-alive, peer sharing, chain-sync, block-fetch, tx-submission inbound) now return it.
- `launch_responder_bundle` runs every N2N responder through `run_mini_protocol`. A run that throws fails the mux, and the connection ends even if no other task is watching.
- `Multiplexer.run` also waits on the pool's first failure. When the mux ends, it cancels the runs still going, each waited for, before it closes any channel. That is the order m7.7.12d found in `closeJobPool`.

`82 02 00` now fails the restarted peer-sharing responder and closes the connection, as on a Haskell node. Because the behaviour now matches, a passing test pins it (`test_peer_sharing_done_then_garbage_fails_the_connection_as_haskell`), not a strict xfail.

## The N2C responders on the same job (M7.8.1)

The N2C push-back row of the milestones is the same fix on the local socket. `_n2c_responder` now runs each responder through `run_mini_protocol` on its channel. The local tx-submission, state-query and tx-monitor wrappers return what their `runPeer` ports already returned: the result and the bytes after `MsgDone`. So `81 03 ff ff` on local tx-submission and `81 00 ff` on local tx-monitor close the connection, as on a Haskell node. `81 00 81 01` (`MsgDone`, then `MsgAcquire`) gets `MsgAcquired` from the restarted run. Two more things follow from the job:

- The N2C responders now start on demand, as their `StartOnDemand` registrations say (`NodeToClient.hs:147-189`).
- A responder that throws fails the mux through the pool.

The pre-M7 local chain-sync body returns no trailing bytes. Its port, wired in by M7.8.14c, will return them.

## Not ported, and why

- The job does not wait for its Wanton to drain before it marks the direction idle (Mux.hs:386). A restart can begin while the last reply is still queued; the bytes keep their order on the wire.
- A run cancelled from outside the mux kills its direction but does not end the mux (`CmdMiniProtocolKilled`, Mux.hs:397-436). Nothing outside the pool holds a run's task.
- The initiators still run as tasks of their own and are registered `StartOnDemand`. Their move to `StartEagerly` and onto the job pool belongs to M7.7.3 and the m7.7.12c cutover. The end-of-run check is ready for them.
- Deleting the pre-M7.7.4b handshake helpers stays with m7.7.12c. Their last users include the fake Haskell peer of `test_outbound_n2n_connection.py`, which belongs to the `peer_manager` path that the cutover replaces.

## Verification

- `packages/vibe-core/tests/multiplexer/test_mini_protocol_job.py`: the push-back's order and byte count, a restart on pushed-back bytes, `UnexpectedIngress` from the remainder and from late ingress, `ProtocolAlreadyRunning`, a throwing run failing a running mux and cancelling a blocked sibling with `MuxShutdown`, `closeJobPool`'s oldest-first order, and a peer close. Three more pin a job cancelled before its first step: forked in the turn the mux closes, cancelled from outside, and a restart loop ended by a peer close. Each fails without the job's done callback.
- `packages/vibe-cardano/tests/node/test_responder_push_back.py`: the N2N bundle on a real mux. `82 02 00` fails the connection, `82 02 82 00 05` and a keep-alive `MsgDone` + ping in one SDU are answered by the restarted run, and closing the mux cancels a run mid-protocol.
- With `push_back` stubbed to a no-op, 5 of these tests fail. With the job's `JobPool.fail` call removed, the 3 tests that expect a failed mux fail.
- Every wait in these tests is bounded in event-loop turns, not seconds (the M7.7.2b rule).
- `packages/vibe-cardano/tests/network/n2c/test_n2c_server_cutover.py`: the N2C listener on a Unix socket. `81 03 ff ff` and `81 00 ff` close the connection, and `81 00 81 01` is answered. All three fail with `push_back` stubbed out.

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| `test_responder_restart.py` expected cancelling the bundle's tasks to close the chain-sync follower of the run in progress | The mux owns the run now: the test registers its channels on a mux and closes it, as the connection handler does |
| N2C runs needed a `(result, trailing)` from the wrappers that dropped it | The local tx-submission, state-query and tx-monitor wrappers return what their `runPeer` ports already returned |
| Review finding R1: a job cancelled before its first step never runs its body, so its handlers never set the completion, and `wait()` and a restart loop blocked forever | A done callback on the job's task (`MiniProtocolChannel._job_ended`) answers `MuxShutdown` when the completion is still empty, kills the direction if the mux is not closing, and frees the direction. Haskell answers from the mux status (`completionAction`, Mux.hs:992-1003) |
