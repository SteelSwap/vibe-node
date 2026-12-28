# 2026-12-28 — A version query ends the connection (M7.8.1d, VNODE-486)

**Previous entry:** [2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)

## The problem

`cardano-cli ping --mode query` asks the node which N2C versions it speaks. The node answers with
`MsgQueryReply`, and the connection is over. vibe's listener wrote the same reply bytes as 11.2.4, but then held
the socket for 20 s before closing it. The m7.8.17a capture of cardano-cli against a live 11.2.4 node shows the
node's end closing in the same millisecond as the reply. Three strict xfails recorded the gap (EVID-1, N2C-16).

## Why the Haskell code reads like a hold

Read on its own, the connection handler looks like a 20 s hold:

```mermaid
sequenceDiagram
  participant C as cardano-cli
  participant S as Server accept loop
  participant CM as ConnectionManager
  participant H as connection handler thread
  C->>H: MsgProposeVersions (query = True)
  H->>C: MsgQueryReply
  H->>CM: promise: HandshakeConnectionQuery
  Note over H: threadDelay handshake_QUERY_SHUTDOWN_DELAY (20 s)
  CM->>CM: terminateInboundWithErrorOrQuery: connection removed
  CM->>S: Disconnected
  S->>C: close snocket socket (at once)
```

`makeConnectionHandler` writes `HandshakeConnectionQuery` to its promise and sleeps 20 s
(`ConnectionHandler.hs:475-479`). The connection manager is waiting on that promise. It removes the connection
(`ConnectionManager/Core.hs:903-905`) and returns `Disconnected`, and the server's accept loop closes the socket
when it gets `Disconnected` (`Server.hs:241-248`). The sleeping thread is still alive, but nothing can observe it.
The N2C local server goes through the same `Server.with` and connection manager (`ouroboros-network/lib/Ouroboros/Network/Diffusion.hs:345-403`).

## What changed

`run_n2c_server` returns from the connection handler right after `MsgQueryReply`, so its `finally` closes the
bearer. Python has no handler thread that needs to keep sleeping. `HANDSHAKE_QUERY_SHUTDOWN_DELAY_S` stays: the
N2N listener still uses it. That listener has the same Haskell path, but changing it is outside this item.

## Checks

| Check | Result |
|---|---|
| `test_n2c_cli_vectors.py::test_version_query_connection_closes_like_haskell` (the capture's close order, against the running listener) | passes; its strict xfail is deleted |
| `test_n2c_server_cutover.py::test_query_reply_closes_the_connection` (row `query` of the raw 11.2.4 capture; it replaces the hold-then-close test) | passes |
| Mutant: the 20 s sleep put back | both tests above fail |
| `test_cli_connection_ends_like_haskell[ping-query]`, `[ping-query-text]` under `--runxfail` | still fail: the frozen vibe half (`n2c_cli_vibe.json`) was captured before the fix |

## Held off

The two cli-differential close-order xfails stay until the vibe half of the cardano-cli handshake transcripts is
re-captured. That needs cardano-cli in Docker against the running listener, so it is devnet window 3's job. The
status file also drops its stale line saying the Haskell half was still pending: commit 1f36cd35 froze it, and the
cross-half comparisons run.
