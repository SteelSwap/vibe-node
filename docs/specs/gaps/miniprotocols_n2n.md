**Haskell does:** `timeLimitsChainSync` (cardano-diffusion `Cardano/Network/Protocol/ChainSync/Codec/TimeLimits.hs:43-87`): (1) the idle timeout is the `ChainSyncIdleTimeout` argument, or none for `ChainSyncNoIdleTimeout`. Its default is `defaultChainSyncIdleTimeout = ChainSyncIdleTimeout 3373` (cardano-diffusion `Diffusion/Configuration.hs:80-81`), and cardano-node maps a configured 0 to no timeout (`Run.hs:538-542`). (2) The `MustReply` timeout for an untrusted peer is `randomR (minChainSyncTimeout, maxChainSyncTimeout)`, which is 601-911 s (`ChainSync/Codec.hs:56-63`). A comment at `TimeLimits.hs:78-79` still says "135 - 269", but the code uses the constants. For a trustable peer there is no `MustReply` timeout.

**Delta:** The idle timeout default is 3373 s, not the spec's 3673 s, and it is configurable and can be disabled. The `MustReply` range agrees with the spec (601-911 s). This entry first read the stale Haskell comment and said 135-269 s, which was wrong. The spec does not say that trustable peers skip the `MustReply` timeout in its table, only in the surrounding text.

**Implications:** We follow the Haskell code: `time_limits_chain_sync(idle_timeout, peer_trustable)` in `network/chainsync_protocol.py`, default idle 3373 s, `MustReply` 601-911 s for untrusted peers and none for trusted ones. `packages/vibe-cardano/tests/network/test_n2n_driver_limits.py` reads the constants from the vendored Haskell and ports the five properties of `ChainSync/Codec/TimeLimits/Test.hs`.

**Our status:** closed by m7.7.3 (VNODE-452). Still open: no caller passes `peer_trustable=True` yet (the topology plumbing is not wired, so every peer is untrusted), and the idle timeout is not yet read from the node configuration.

# Miniprotocols (N2N) — Critical Gap Analysis

**4 critical gaps** (plus the m7.7.3 entries at the end) where the spec and Haskell diverge in consensus-affecting ways.
Each gap must be matched to Haskell behavior exactly.

**Severity:** critical = must match Haskell behavior exactly (consensus-affecting)

---

## 1. 8d786236

**Era:** multi-era

**Spec says:** The consumer sends RequestNext and the producer responds with exactly one of three outcomes: RollForward (with header and tip), RollBackward (with point and tip), or AwaitReply (indicating the consumer is at the tip). After AwaitReply, the producer eventually sends either RollForward or RollBackward.

**Haskell does:** The implementation correctly handles all three responses. However, after MsgAwaitReply, it runs the stAwait callback as a side-effect and then enters a second Await state that only accepts MsgRollForward or MsgRollBackward (not another MsgAwaitReply). This means the protocol enforces that after AwaitReply, the next message must be either RollForward or RollBackward — AwaitReply cannot be repeated 

**Delta:** The two-phase await handling after MsgAwaitReply is an implementation detail not explicitly spelled out in the high-level spec description but is consistent with the typed protocol state machine. After AwaitReply, the server transitions to StNext (not StIdle), so only RollForward/RollBackward are valid next messages. A Python implementation must replicate this two-phase state transition.

**Implications:** Python implementation must model the state machine such that after receiving AwaitReply, the client enters a restricted state where only RollForward or RollBackward are accepted (not another AwaitReply or RequestNext). The stAwait callback must be invoked as a side-effect before waiting for the follow-up response.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 2. 993e2631

**Era:** multi-era

**Spec says:** The producer replies with a message containing the next block AND the head-point of the producer's chain, and advances the read-pointer to the next block. The consumer-driven request-response pattern continues until the read-pointer reaches the end of the producer's chain.

**Haskell does:** The client implementation receives `header` and `_pHead` in `recvMsgRollForward` but ignores the producer's head-point (`_pHead` is unused). It also checks a `controlMessageSTM` after each block to decide whether to terminate or continue, which is an additional termination mechanism not described in the spec. The `addBlock` function uses `shiftAnchoredFragment 50` which caps the candidate chain fr

**Delta:** 1) The producer head-point delivered with each RollForward message is discarded by the consumer implementation, so the consumer never knows how far behind it is. 2) Termination is driven by an external control message STM rather than by the read-pointer reaching the chain head. 3) The candidate chain fragment is artificially capped at 50 blocks via shiftAnchoredFragment. 4) Rollback failure is unhandled (partial pattern match).

**Implications:** Python implementation should: (1) make use of the producer head-point from RollForward messages (e.g., for progress tracking or deciding when steady-state is reached); (2) implement the spec's termination condition (read-pointer reaches chain head) as the primary loop exit, with external termination as an addition; (3) not silently cap chain fragment length unless explicitly designed; (4) handle rollback failure gracefully rather than crashing.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 3. f2b0cd39

**Era:** multi-era

**Spec says:** The Chain-Sync mini-protocol timeouts are: 3673s for idle state, 10s for intersect state, random between 601s and 911s for MustReply state, and 10s for CanAwait state. If a timeout is violated, the connection SHOULD be torn down.

**Haskell does:** The implementation differs from the spec in several ways: (1) The idle timeout is parameterized via ChainSyncIdleTimeout and can be Nothing (disabled), not hardcoded to 3673s. (2) The MustReply random timeout range is 135-269s (based on minChainSyncTimeout/maxChainSyncTimeout) for non-trustable peers, not 601-911s as the spec states. For trustable peers, the MustReply timeout is completely disable

**Delta:** The MustReply random timeout range in the implementation (135-269s) does not match the spec's stated range (601-911s). The spec range may refer to a different version or different parameters. Additionally, the idle timeout is configurable rather than fixed at 3673s, and trustable peers bypass the MustReply timeout entirely (not mentioned in spec).

**Implications:** Python implementation must decide which timeout range to use. The spec says 601-911s but the actual Haskell code uses 135-269s. The Python implementation should match the Haskell code (135-269s) for interoperability, but document the spec discrepancy. Must also handle the trustable/non-trustable peer distinction and the configurable idle timeout.

**Our status:** TODO

**Discovered during:** Phase 1 pipeline + M6.10 audit

---

## 4. fb165bf3

**Era:** multi-era

**Spec says:** Once a mini-protocol is in execution, it must enforce its own set of timeouts. Each mini-protocol (Handshake, Chain-Sync, Block-Fetch, Tx-Submission, Keep-Alive, Peer-Share) has dedicated timeout values specified in a table.

**Haskell does:** Every state of every N2N mini-protocol has a byte limit and a time limit (`Ouroboros.Network.Protocol.Limits`, `ProtocolSizeLimits`/`ProtocolTimeLimits`), enforced by the driver (`Ouroboros.Network.Driver.Limits.runDecoderWithLimit`, `Driver/Limits.hs:281-331`, with the timeout over the whole decode). Chain-sync's time limits are state-dependent, trust-dependent and randomized: `Intersect` and `CanAwait` use `shortWait`, `Idle` uses the idle timeout, and `MustReply` has no timeout for a trustable peer and a timeout drawn uniformly from [601 s, 911 s] (`minChainSyncTimeout`/`maxChainSyncTimeout`, `ChainSync/Codec.hs:56-63`) for an untrusted one. The draw threads a `StdGen` through the run (`runPipelinedPeerWithLimitsRnd`, `Driver/Limits.hs:460-487`).

**Delta:** The spec's per-protocol tables hide the state tokens that Haskell keys its limits by (`SingNext SingCanAwait` vs `SingNext SingMustReply`, `SingTxIds SingBlocking` vs `SingNonBlocking`), and the per-connection random draw. This entry first said 135-269 s, from the stale comment at `TimeLimits.hs:78-79`. The code uses 601-911 s.

**Implications:** `ProtocolRunner` keys limits by `Protocol.state_token`, threads a `random.Random` through `ProtocolTimeLimitsWithRnd`, and raises `ExceededSizeLimit`/`ExceededTimeLimit` as Haskell does. Chain-sync, block-fetch and tx-submission run with the Haskell tables (m7.7.3). Keep-alive and peer-sharing follow in m7.7.5.

**Our status:** closed by m7.7.3 (VNODE-452) for chain-sync, block-fetch and tx-submission. The live differential against Haskell 11.2.4 is pending the devnet run.

**Discovered during:** Phase 1 pipeline + M6.10 audit

---


## Deliberate deviations (vibe-node vs Haskell)

The entry below comes from the kept-divergence review of 2026-12-21. The status values are defined in the [gap analysis](../gap-analysis.md#deliberate-deviations-found-in-the-2026-12-21-review).

## Miniprotocols (N2N) — V16, TxSubmission inbound V2, Peras object diffusion and Leios are not offered

**Spec reference:** none beyond the protocol definitions; Haskell: cardano-diffusion 1.4.1.0 `NodeToNode/Version.hs` (V14, V15 and V16, with V16 offered only when `ExperimentalProtocolsEnabled` is set), TxSubmission inbound V2, ObjectDiffusion.

**Era:** all

**Spec says:** nothing about which versions a node offers.

**Haskell does:** offers V16 and the experimental protocols when `ExperimentalProtocolsEnabled: true`, which the 11.2.4 `testnet-template-config.json` sets.

**Delta:** `network/handshake/codec.py` offers only V14 and V15. Module 7.4 decodes V16 but never offers it. There is no TxSubmission V2, ObjectDiffusion or Leios code.

**Implications:** Haskell negotiates down to V15, so interoperation works. But the challenge requires every mini-protocol the Haskell node implements at claim time, and the default testnet configuration turns experimental protocols on, so the upgrade track must add whatever the target release needs.

**Status:** kept by decision until the upgrade track (NEW items in the rework plan).

**Discovered during:** M7 kept-divergence review (2026-12-21)

---

## Miniprotocols (N2N) — chain-sync idle timeout is 3373 s, not 3673 s

**Spec reference:** Ouroboros network spec (`docs/network-spec/miniprotocols.tex`), chain-sync "Node-to-node timeouts per state", table `chain-sync-timeouts`
**Era:** all
**Spec says:** `StIdle` times out after 3673 s.
**Haskell does:** `defaultChainSyncIdleTimeout = ChainSyncIdleTimeout 3373` (cardano-diffusion `Cardano/Network/Diffusion/Configuration.hs:80-81`), passed to `timeLimitsChainSync` (ouroboros-consensus `Node.hs:700`). cardano-node reads `ChainSyncIdleTimeout` from the configuration and maps 0 to `NoIdleTimeout` (`Run.hs:538-542`).
**Delta:** 300 s shorter by default, and configurable.
**Implications:** `DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT = 3373.0` in `network/chainsync_protocol.py`. Wiring the configuration key is still open.
**Discovered during:** m7.7.3 (VNODE-452)

---

## Miniprotocols (N2N) — tx-submission StInit and StIdle size limit is 65535, not 5760

**Spec reference:** Ouroboros network spec (`docs/network-spec/miniprotocols.tex`), tx-submission "Size limits per state", table `tx-submission-size-limits`
**Era:** all
**Spec says:** `StInit` and `StIdle` allow 5760 bytes.
**Haskell does:** `byteLimitsTxSubmission2` gives both `smallByteLimit` = 65535 (`TxSubmission2/Codec.hs:46-59`, `Protocol/Limits.hs`). The other states (2,500,000 bytes) and all time limits agree with the spec.
**Delta:** Haskell accepts `MsgInit`, `MsgRequestTxIds`, `MsgRequestTxs` and `MsgDone` up to 65535 bytes, where the spec says 5760.
**Implications:** We use 65535. Before m7.7.3 our table also gave `StTxIds` 65535 bytes and used 27 s and 60 s timeouts. All three were wrong and are fixed.
**Discovered during:** m7.7.3 (VNODE-452)

---

## Miniprotocols (N2N) — the driver frames a CBOR item, then decodes it

**Spec reference:** none (the spec does not define the driver). Haskell: `Ouroboros.Network.Driver.Limits.runDecoderWithLimit` (`Driver/Limits.hs:281-331`)
**Era:** all
**Spec says:** a violated size limit SHOULD tear the connection down.
**Haskell does:** It feeds chunks to the codec's incremental `cborg` decoder. It fails with `ExceededSizeLimit` while the decoder is partial and the bytes fed exceed the limit, and with `DecoderFailure` as soon as the bytes cannot be the message.
**Delta:** `ChannelReader` (`vibe/core/protocols/runner.py`) first frames one well-formed CBOR item with `CborItemScanner`, using the same size accounting, then runs our codec on it. Bytes that are well-formed CBOR but not a valid message are seen as `DecoderFailure` only once the whole item has arrived. Haskell may fail earlier, on the first wrong token. In both cases the connection is torn down. The error is the same (`DecoderFailure`) unless the item would also have grown past the size limit before it ended, in which case we report `ExceededSizeLimit` where Haskell may already have failed to decode. The end of the connection is the same.
**Implications:** No difference in which peers are disconnected, but the reason in the trace can differ for oversized malformed messages. Recorded so the devnet differential does not mistake it for a new divergence.
**Discovered during:** m7.7.3 (VNODE-452)

---

## Miniprotocols (N2N) — the pipelined block-fetch client starts its timer when it starts reading

**Spec reference:** none. Haskell: `runPipelinedPeerWithLimits` (`Driver/Limits.hs:497-522`), with its receiver on a thread of its own
**Era:** all
**Spec says:** `BFBusy` and `BFStreaming` time out after 60 s.
**Haskell does:** The receiver thread starts each wait as soon as the previous message is decoded.
**Delta:** `run_block_fetch_pipelined` reads with `ChannelReader` in a loop that also hands each block to the block queue, and the queue is bounded. While `block_queue.put` waits for space, the next 60 s wait has not started yet. Our timer can therefore start later than Haskell's, never earlier. A slow peer is disconnected no sooner than Haskell would disconnect it.
**Implications:** We never disconnect a peer that Haskell keeps. Moving this client onto `ProtocolRunner.send_pipelined`/`collect` (m7.7.9, with the tag-24 block codec) removes the delta.
**Discovered during:** m7.7.3 (VNODE-452)
