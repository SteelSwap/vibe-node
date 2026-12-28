# 2026-12-28 — The chain-sync client takes its time limits (M7.7.8b, VNODE-496)

**Previous entry:** [2026-12-28 — The mux owns its runs, and hands back what they did not read](2026-12-28-m7-7-4d-mux-job-pool-pushback.md)

## The problem

Haskell's `mkApps` takes the chain-sync time limits as an argument,
`chainSyncTimeouts :: PeerTrustable -> ProtocolTimeLimitsWithRnd ...`
(ouroboros-consensus `Network/NodeToNode.hs:785-787`). `aChainSyncClient` applies it to
the connection's `PeerTrustable` and hands the result to `runPipelinedPeerWithLimitsRnd`
(`NodeToNode.hs:840`). The node passes `timeLimitsChainSync llrnChainSyncIdleTimeout`
(`Ouroboros/Consensus/Node.hs:700`); the ThreadNet tests pass `waitForever` limits
(`Test/ThreadNet/Network.hs:1118-1119`).

Our `chain_sync_client` built `time_limits_chain_sync(idle_timeout, peer_trustable)` itself,
so no caller could give it other limits. The `ChainSync kills BlockFetch` test
(`LinkedThreads.hs:61-117`), which needs a `shortWait` scaled from 10 s to 0.5 s, had to
monkeypatch `time_limits_chain_sync` in the client's module (a held-off row in the
milestones).

## What changed

```mermaid
flowchart LR
    N["the node: timeLimitsChainSync idle<br/>(Node.hs:700)"] --> M["mk_initiator_apps(chain_sync_timeouts=...)<br/>mkApps (NTN:785-787)"]
    T["a test: scaled limits"] --> M
    M --> A["a_chain_sync_client<br/>chain_sync_timeouts(eic_extra_flags) (NTN:840)"]
    A --> C["chain_sync_client(time_limits=...)"]
    C --> R["ProtocolRunner: the driver enforces them"]
```

* `chain_sync_client` takes `time_limits` (a `ProtocolTimeLimitsWithRnd`) in place of
  `peer_trustable` and `idle_timeout`. Without one it uses the node's limits for an
  untrusted peer, `time_limits_chain_sync(3373, False)`, what it used before.
* `mk_initiator_apps` takes `chain_sync_timeouts`, a function from `PeerTrustable` to the
  limits, in place of `chain_sync_idle_timeout`. Without one it is
  `functools.partial(time_limits_chain_sync, 3373)`. `a_chain_sync_client` applies it to
  the context's `eic_extra_flags`.
* The test harness's `Node` passes `chain_sync_timeouts` to `mk_initiator_apps`, and the
  `ChainSync kills BlockFetch` test gives it the scaled limits. It no longer monkeypatches.

The chain-sync server is unchanged: it still runs the legacy server path, under
`time_limits_chain_sync(idle_timeout, False)`, `chainSyncTimeouts IsNotTrustable`
(`NodeToNode.hs:880`), until the responder half of `mkApps` is ported.

## Checks

| Check | Result |
|---|---|
| A server that never answers `MsgFindIntersect`, the client given 0.2 s limits | `ExceededTimeLimit` in `StIntersect`, the limits asked once for that state |
| `a_chain_sync_client` for a trustable and an untrusted peer | the client gets `chainSyncTimeouts True` and `chainSyncTimeouts False`; the default gives 3373 s in `StIdle`, none in `StMustReply` for a trustable peer, 601 to 911 s for an untrusted one |
| `ChainSync kills BlockFetch`, the limits through the harness | passes, with no monkeypatch |
| Mutants: the client ignores `time_limits`; the app always passes `False` | each fails its test (the kill test then waits out the real 10 s `shortWait` and fails) |
