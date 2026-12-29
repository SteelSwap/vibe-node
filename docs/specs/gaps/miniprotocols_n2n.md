# Miniprotocols (N2N) — Critical Gap Analysis

**4 critical gaps** (plus the m7.7.3 and m7.7.6a entries at the end) where the spec and Haskell diverge in consensus-affecting ways.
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

**Haskell does:** `timeLimitsChainSync` (cardano-diffusion `Cardano/Network/Protocol/ChainSync/Codec/TimeLimits.hs:43-87`): (1) the idle timeout is the `ChainSyncIdleTimeout` argument, or none for `ChainSyncNoIdleTimeout`. Its default is `defaultChainSyncIdleTimeout = ChainSyncIdleTimeout 3373` (cardano-diffusion `Diffusion/Configuration.hs:80-81`), and cardano-node maps a configured 0 to no timeout (`Run.hs:538-542`). (2) The `MustReply` timeout for an untrusted peer is `randomR (minChainSyncTimeout, maxChainSyncTimeout)`, which is 601-911 s (`ChainSync/Codec.hs:56-63`). A comment at `TimeLimits.hs:78-79` still says "135 - 269", but the code uses the constants. For a trustable peer there is no `MustReply` timeout.

**Delta:** The idle timeout default is 3373 s, not the spec's 3673 s, and it is configurable and can be disabled. The `MustReply` range agrees with the spec (601-911 s). This entry first read the stale Haskell comment and said 135-269 s, which was wrong. The spec does not say that trustable peers skip the `MustReply` timeout in its table, only in the surrounding text.

**Implications:** We follow the Haskell code: `time_limits_chain_sync(idle_timeout, peer_trustable)` in `network/chainsync_protocol.py`, default idle 3373 s, `MustReply` 601-911 s for untrusted peers and none for trusted ones. `packages/vibe-cardano/tests/network/test_n2n_driver_limits.py` reads the constants from the vendored Haskell and ports the five properties of `ChainSync/Codec/TimeLimits/Test.hs`.

**Our status:** closed by m7.7.3 (VNODE-452). Still open: no caller passes `peer_trustable=True` yet (the topology plumbing is not wired, so every peer is untrusted), and the idle timeout is not yet read from the node configuration.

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

**Delta:** the node offers only V14 and V15 (`network/handshake/node_to_node_versions.py`: `limit_to_latest_released_version` with in-development versions off, as `limitToLatestReleasedVersion` without `ExperimentalProtocolsEnabled`). Since M7.7.4b (VNODE-691) it decodes a 5-field V16 entry, so a Haskell peer that offers V16 negotiates V15 with it; the table can include V16 (`enable_in_development_versions=True`), but nothing sets that. There is no TxSubmission V2, ObjectDiffusion or Leios code.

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

## Miniprotocols (N2N) — what the head-by-head check leaves to the full decode

**Spec reference:** none (the spec does not define the driver). Haskell: `Ouroboros.Network.Driver.Limits.runDecoderWithLimit` (`Driver/Limits.hs:281-331`) running the codec's incremental `cborg` decoder
**Era:** all
**Spec says:** a violated size limit SHOULD tear the connection down.
**Haskell does:** It feeds each chunk to the codec's decoder as it arrives. The decoder fails (`DecodeFail`, thrown as `DecoderFailure`) on the first token that is wrong for the message, even while the item is far from complete: `decodeListLen`, `decodeWord` and the `case (key, len, stok)` of `ChainSync/Codec.hs:145-193`, `BlockFetch/Codec.hs:111-137` and `TxSubmission2/Codec.hs:388-458`, then the inner decoders (`decodePoint`, `decodeTip`, `decodeList`, `decodeBool`, `decodeWord16`, `decodeListLenIndef`, ...). While it is partial and the bytes fed exceed the limit it fails with `ExceededSizeLimit`. A `cborg` decoder does not stop at an array's declared end, so after a top-level `[]` it reads the key from the next item.
**Delta:** `ChannelReader` (`vibe/core/protocols/runner.py`) frames one CBOR item with `CborItemScanner` and sends every item head, as soon as it has arrived, to the codec's prefix check (`chain_sync_prefix_check`, `block_fetch_prefix_check`, `tx_submission_prefix_check`, written with the `cborg` primitives of `vibe/core/protocols/cbor_prefix.py` and the `decodePoint`/`decodeTip` of `network/block_prefix.py`). It fails on the same token as Haskell for everything the network layer decodes: the message key and length per state, points, tips, the lists of points and transaction ids, the `MsgRequestTxIds` fields and the empty blocking reply, and it reads past a top-level `[]` as Haskell does. Three things remain. (1) The parts the network codecs hand to consensus decoders (headers, blocks, header hashes, transaction ids and transactions) are passed over and checked only by the full decode once the item has ended; a wrong token inside one of them followed by silence fails at once in Haskell but waits in vibe until the item ends, the time limit fires, or the size limit is passed. (2) The check sees a head only once its argument bytes have arrived; if `cborg` rejects a wrong major type from the initial byte alone, a peer that sends that byte alone and then goes silent is disconnected by Haskell and not by vibe. (3) The node-to-client codecs have the same check (m7.8.2b); the same two limits (1) and (2) apply to them.
**Implications:** For every state of chain-sync, block-fetch and tx-submission, vibe disconnects on exactly the malformed prefixes Haskell does, at the same token, except inside the consensus-decoded parts. The devnet differential (`infra/ledger-oracle/scripts/n2n_limits_probe.py`) checks the bad-key, byte-string-head and `[]` cases against Haskell 11.2.4. Closing (1) needs head-by-head forms of the consensus decoders, for N2N and N2C alike.
**Discovered during:** m7.7.3 (VNODE-452), corrected after review: the first version of this entry said no disconnect differed, which was wrong

---

## Miniprotocols (N2N) — the legacy pipelined block-fetch client started its timer when it started reading

**Spec reference:** none. Haskell: `runPipelinedPeerWithLimits` (`Driver/Limits.hs:497-522`), with its receiver on a thread of its own
**Era:** all
**Spec says:** `BFBusy` and `BFStreaming` time out after 60 s.
**Haskell does:** The receiver thread starts each wait as soon as the previous message is decoded.
**Delta:** `run_block_fetch_pipelined` reads with `ChannelReader` in a loop that also hands each block to the block queue, and the queue is bounded. While `block_queue.put` waits for space, the next 60 s wait has not started yet. Our timer can therefore start later than Haskell's, never earlier. A slow peer is disconnected no sooner than Haskell would disconnect it.
**Implications:** We never disconnected a peer that Haskell keeps.
**Our status:** closed at M7.7.12c (VNODE-567): `run_block_fetch_pipelined` is deleted with the legacy `PeerManager`. The node's block-fetch client is the m7.7.9b port (`network/blockfetch_client.py`), which sends with `ProtocolRunner.send_pipelined` and collects through the runner's own reader, as Haskell's `blockFetchClient` runs on `runPipelinedPeerWithLimits`. The Delta above describes the deleted client.
**Discovered during:** m7.7.3 (VNODE-452)

---

## Miniprotocols (N2N) — the tx-submission inbound waits 60 s after MsgInit, which the spec does not mention

**Spec reference:** Ouroboros network spec (`docs/network-spec/miniprotocols.tex`), section "Tx-Submission mini-protocol", "Maximum number of unacknowledged transaction identifiers" and "Timeouts per state"
**Era:** all
**Spec says:** The window of unacknowledged txids is 10, and exceeding it is a protocol error. The spec gives per-state timeouts, but no wait before the server's first request.
**Haskell does:** `txSubmissionInbound` (V1, the 11.2.4 default) runs `threadDelay` of the `TxSubmissionInitDelay` before its first `MsgRequestTxIds` (`TxSubmission/Inbound/V1.hs:139-143`). The default is `TxSubmissionInitDelay 60` (`Inbound/V2/Types.hs:856-857`; cardano-node `POM.hs:844-845`), and the devnet measured 60.04 s. The window is `maxUnacknowledgedTxIds = 10` (`Inbound/V2/Policy.hs:94`), passed to V1 by consensus (`Network/NodeToNode.hs:362-375`). V1 asks for at most 3 txids and 2 transactions per request (`V1.hs:149-150`).
**Delta:** The 60 s wait is Haskell-only. The window of 10 agrees with the spec.
**Implications:** `network/txsubmission/inbound_v1.py` waits `init_delay` (60 s by default) after `MsgInit`. The responder bundle passes `tx_submission_init_delay=60.0`. The node configuration already parses `TxSubmissionInitDelay` and `TxSubmissionLogicVersion` (`node/pom.py`, `node/configuration.py`), but neither value reaches the bundle yet: the wiring is in `node/run.py`, `node/inbound_server.py` and `node/peer_manager.py`, outside this build. `TxSubmissionLogicV2` is not implemented, so a V2 configuration still runs V1. The three NET-19 strict xfails in `tests/conformance/divergences/network.toml` stay until `n2n_limits_devnet.sh` recaptures `tests/conformance/vectors/network/n2n_limits/vibe.json` against this code.
**Our status:** matches Haskell's default. Threading the configured `TxSubmissionInitDelay` and `TxSubmissionLogicVersion` into the bundle is M7.7.12 (VNODE-567); `TxSubmissionLogicV2` is M7.7.11 (VNODE-557). The NET-19 recapture ran on the devnet on 2026-12-25 against 11.2.4: vibe now sends its first `MsgRequestTxIds` 60.04 s after `MsgInit`, and its tx-submission messages in all three cases are byte-identical to Haskell's. `tests/conformance/vectors/network/n2n_limits/vibe.json` is the new capture, and the three NET-19 strict xfails are gone.
**Discovered during:** m7.7.6a (VNODE-672), finding NET-19

---

## Miniprotocols (N2N) — tx-submission transactions are decoded only as far as their envelope and TxId (resolved in m7.8.7d; Byron residual)

**Spec reference:** Ouroboros network spec, "Tx-Submission mini-protocol", CDDL `tx-submission2.cddl` (`txId` and `tx` are `any` there; Cardano's are in `cardano-diffusion/protocols/cddl/specs/txsubmission2/`)
**Era:** all
**Spec says:** `txId` and `tx` are opaque to the protocol.
**Haskell does:** Consensus decodes each `GenTx` in full when the message is decoded. For the Shelley-based eras that is `unwrapCBORinCBOR` of the era's ledger transaction decoder at `eraProtVerLow` (`Shelley/Ledger/Mempool.hs:285-290`), so a malformed transaction fails the whole `MsgReplyTxs` and tears the connection down. `GenTxId` is a 32-byte hash checked by `packedBytesSizeGuard`. Byron `GenTx` is decoded and then canonicalised (`Byron/Ledger/Mempool.hs:346-363`), and its id is hashed over the canonical bytes.
**Delta:** Resolved for the Shelley-based eras in m7.8.7d (VNODE-751). `cardano_codec_tx_submission2` now decodes with `serialization/gentx.py` (m7.1.13, m7.1.15a, m7.1.13b): the era's ledger decoder at `eraProtVerLow`, all bytes consumed, the TxId from the body's original bytes; `GenTxId` with `DecCBOR TxId` (Byron: `decodeByronGenTxId`, ported). The interim `WireGenTx`/`WireGenTxId` are deleted. What remains is Byron's `GenTx`: Byron's ledger codecs are M7.4.27 (DEFER-LOW), so vibe checks the `MempoolPayload` envelope (a definite 2-item list, a `Word8` tag up to 3), keeps the payload as received and hashes it as received (`byronIdTx` over the `TxAux`'s first field, the others over the whole payload), where Haskell decodes the payload in full and hashes its canonical re-encoding. The text of a `GenTxId` of the wrong size differs from `packedBytesSizeGuard`'s (error text only). Before that, the interim codec checked only the envelope and the body's TxId; M7.1.12c (G4) made it skip the transaction's fields as well-formed CBOR (RFC 8949 section 3, `skip_well_formed`) instead of with cborg `decodeTerm`'s rules, because Haskell's typed decoder (from Alonzo the `AlonzoTx` decoder, cardano-ledger `eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:587`) reads redeemers and datums with plutus-core `decodeData`, which takes a bignum over an indefinite chunked byte string (`decodeBoundedBigInteger`, plutus `plutus-core/plutus-core/src/PlutusCore/Data.hs:232-245`), the form plutus-core writes for an integer above 64 bytes, and `decodeTerm` refuses it: preview transaction `2977beac...` (Babbage block 376687, slot 7995211), with a datum `c2 5f 58 40 ...` in its witnesses, was refused ("DeserialiseFailure 437 \"expected integer\"") where a Haskell peer accepts and relays it. The production decoders read `Data` with `decodeData`'s rules and frame the other parts the same way, so the full decode keeps that fix.
**Implications:** A Shelley-based transaction Haskell's decoder refuses (a 63-byte signature, a duplicate map key, trailing bytes) now fails `MsgReplyTxs` and closes the connection in vibe as in Haskell: 184 undecodable frames over a full V1 inbound session end in `DecoderFailure` (`packages/vibe-cardano/tests/mempool/test_mempool_gentx.py`), and the 11.2.4 oracle's N2N `gentx` kind refuses the same 184. A well-formed Byron `GenTx` decodes in both and is rejected by the mempool with no disconnect (Haskell: `HardForkApplyTxErrWrongEra` on a Conway ledger, `InjectTxs.hs:215-247`); its id is the oracle's on the `GenTx_Byron` golden. Residual (held under M7.4.27): a 2-item Byron payload that is not a real Byron transaction passes vibe's envelope check, where Haskell's decoder fails and disconnects; a non-canonical Byron payload hashes to a different id, so the inbound's requested-id check could differ. No network we target carries Byron transactions. Pre-Conway residual (VNODE-687, closed by M7.1.4e): until the pycardano repin a Shelley-to-Babbage `GenTx` carrying a genesis delegation or MIR certificate or a protocol-parameter update made the era decoder raise `NotImplementedError`, which the codec reported as a decode failure, so vibe closed the connection where Haskell decodes the frame and its Conway mempool answers `WrongEra`; such a frame now decodes, as in Haskell. The chunked-bignum checks of M7.1.12c (`packages/vibe-cardano/tests/network/test_txsubmission_bignum_data.py`, the pinned 11.2.4 ledger oracle's `gentx` verdicts and TxIds) pass through the full decoder: the preview block's transactions and the Conway datum and redeemer decode with Haskell's TxIds, and the `0xf8 nn` simple values, the indefinite map ending after a key and the indefinite chunk are refused at Haskell's byte offsets. The two Dijkstra cases, a datum inside a sub-transaction (body key 23), the interim codec passed and the full decode refuses: Dijkstra-only content is the known Dijkstra `GenTx` residual (upgrade track, VNODE-598; [serialization gaps](serialization.md#serialization-a-dijkstra-gentx-is-refused-where-conways-decoder-accepts-and-dijkstra-only-content-is-a-decode-failure)), held as strict xfails in `tests/conformance/divergences/network.toml`.
**Our status:** resolved by m7.8.7d for the Shelley-based eras; the pre-Conway decode residual (VNODE-687) closed with M7.1.4e's pycardano repin (the Babbage golden `tx.cbor` now decodes as `GenTx` index 5); the Byron residual is held under M7.4.27 (docs/development/milestones.md, wave Q held-off table).
**Discovered during:** m7.7.6a (VNODE-672)

---

## Miniprotocols (N2N) — transactions pulled over tx-submission reached a mempool that rejected them all (until M7.8.9)

**Spec reference:** none (mempool integration is not in the network spec). Haskell: `getMempoolReader`/`getMempoolWriter` (ouroboros-consensus `Ouroboros/Consensus/NodeKernel.hs:576-640`), wired into the V1 inbound by `Ouroboros/Consensus/Network/NodeToNode.hs:364-374`
**Era:** all
**Spec says:** nothing.
**Haskell does:** The inbound adds each acknowledged transaction to the validating mempool through `mempoolAddTxs`. It skips txids whose transactions are already there (`mempoolHasTx`).
**Delta:** Since M7.8.7c the responder bundle runs the inbound with `mapTxSubmissionMempoolReader txForgetValidated (getMempoolReader mempool)` and `getMempoolWriter mempool` over the node's mempool, each connection with a registry of its own for the threads the reads and adds run in. The old path, `mempool.add_tx` of raw message bytes, is gone (LTX-MISS-2). Until M7.8.9 the node's mempool refused every transaction, which the inbound only traces, so the connection carried on. Since M7.8.9 it runs over the ChainDB's ledger with the block's instances (`NodeToNode.hs:345, 373-374`), and refuses per transaction only what the ledger cannot judge ([mempool gap](mempool.md#mempool-the-nodes-mempool-refuses-per-tx-where-the-ledger-cannot-judge)). Until M7.7.12c the legacy peer manager's duplex responder passed `mempool=None`, so on outbound connections the tx-submission responder did not run at all; since the cutover `StaticPeerConnector` launches the responder bundle on a duplex outbound connection with the node's mempool, as Haskell runs it on every duplex connection.
**Implications:** Until M7.8.9 a transaction submitted to a Haskell peer was pulled by vibe and rejected, where Haskell's mempool would take a valid one; now a Conway transaction gets the ledger's verdict (`test_n2n_inbound_reader_and_writer_reach_the_live_mempool`). Since M7.7.11b vibe relays the transactions its mempool accepted, over the outbound tx-submission client on the connections it dials. The duplex gating is the connector's (`node/static_peers.py`).
**Our status:** the writer is wired (M7.8.7c, VNODE-551); the `applyTx` mempool is live since M7.8.9 (VNODE-573). The responder on duplex outbound connections runs since M7.7.12c (VNODE-567).
**Discovered during:** m7.7.6a (VNODE-672)

---

## Miniprotocols (N2N) — only full tx-submission decode failures are logged with their bytes

**Spec reference:** none (diagnostics)
**Era:** all
**Spec says:** nothing.
**Haskell does:** It traces the `DeserialiseFailure` through the mux tracer, without the message bytes.
**Delta:** `TxSubmissionCodec.decode` logs the hex of every message whose full decode fails (finding NET-18). That covers a bad txid, a bad transaction, a trailing byte, or a key that does not fit the state. A message the head-by-head prefix check rejects first, such as a wrong key, raises `DecoderFailure` in `ChannelReader` without the bytes.
**Implications:** This affects diagnostics only. The 44- and 84-byte failures of NET-18 have the size of a `MsgReplyTxIds` with one or two Conway `GenTxId`s. Both shapes now decode (`test_net18_44_and_84_byte_reply_tx_ids_decode`). A packet capture on the devnet is still needed to confirm that hypothesis.
**Our status:** kept (diagnostics only). The devnet packet capture for NET-18 is owed by lane S7 under M7.7.6 (VNODE-474).
**Discovered during:** m7.7.6a (VNODE-672), finding NET-18

---

## Miniprotocols (N2N) — the node relayed no transactions: its tx-submission outbound announced none (resolved in M7.7.11b)

**Spec reference:** Ouroboros network spec (`docs/network-spec/miniprotocols.tex`), section "Tx-Submission mini-protocol" (the client side offers the transactions of its mempool). Haskell: `hTxSubmissionClient = txSubmissionOutbound tracer (NumTxIdsToAck maxUnacknowledgedTxIds) (mapTxSubmissionMempoolReader txForgetValidated $ getMempoolReader getMempool) version controlMessageSTM` (ouroboros-consensus 88ae3dbc, `Ouroboros/Consensus/Network/NodeToNode.hs:336-347`), run by `aTxSubmission2Client` under `runPeerWithLimits` (NodeToNode.hs:935-956)
**Era:** all
**Spec says:** the client announces the txids of its mempool and sends the transactions the server asks for.
**Haskell does:** every N2N initiator connection runs `txSubmissionOutbound` (ouroboros-network f4bf3dd0, `TxSubmission/Outbound.hs:85-255`) over the node's mempool reader, so a transaction in a Haskell node's mempool reaches every peer that pulls it.
**Delta:** ~~the initiator bundle and the peer manager still run the stub loop of `network/txsubmission_protocol.py`, whose callbacks announce nothing.~~ None since M7.7.11b: every outbound connection runs `aTxSubmission2Client` (`node/n2n_apps.py`, `N2NInitiatorApps.a_tx_submission_client`), `tx_submission_outbound` with `maxUnacknowledgedTxIds = 10` over `node_tx_submission_reader` (`mapTxSubmissionMempoolReader txForgetValidated $ getMempoolReader getMempool` of the M7.8.9 mempool), as a hot initiator on a thread of its own (Elder, 2026-12-29). The stub module is deleted, and the N2N cutover gate (`test_n2n_cutover_manifest.py`) keeps it out. Checked in process: `test_tx_submission_client_relays_the_mempool_and_ends_on_terminate` (`tests/node/test_n2n_apps.py`) runs the app on its thread over a real mux against the V1 inbound, which receives the mempool's transactions in order, wakes on two added later, and reads `MsgDone` after `Terminate`. M7.7.11a's library checks (Haskell's six outbound properties, 643 cases Haskell's own outbound answered) still hold for the code that runs.
**Implications:** until M7.7.11b a transaction submitted to vibe over N2C reached the Haskell nodes only inside a block vibe forged. Relaying is not a validity verdict, but now every request of a Haskell inbound is checked by the ported code, and a wrong error, or no error, would tear down or keep a connection where Haskell would not.
**Our status:** fixed in M7.7.11b (VNODE-557; finding NET-11), in the C2 train after M7.8.9 and M7.7.12c, so vibe never relays a transaction it has not validated. Owed on the devnet: a transaction submitted to vibe in both Haskell mempools and in a block a Haskell node forged, a load run with no `TxSubmissionProtocolError` in the Haskell logs, and scenario s6 of the M7.0.12b battery.
**Discovered during:** M7.7.11a (finding NET-11)

---

## Miniprotocols (N2N) — the tx-submission outbound saw `Terminate` at its next STM re-run, not at once (resolved in M7.7.11b)

**Spec reference:** none (the control message is not in the spec). Haskell: `timeoutWithControlMessage` (ouroboros-network f4bf3dd0, `ouroboros-network/api/lib/Ouroboros/Network/ControlMessage.hs:43-55`), used by the blocking branch of `txSubmissionOutbound` (`TxSubmission/Outbound.hs:164-172`)
**Era:** all
**Spec says:** nothing.
**Haskell does:** the blocking `MsgRequestTxIds` waits in one STM transaction that reads the `ControlMessageSTM` and, `orElse`, the mempool snapshot. The control message is backed by a `TVar`, so a `Terminate` wakes the waiting thread at once and it answers `MsgDone`.
**Delta:** ~~vibe's control message is a callable (`vibe.cardano.network.chainsync_client.ControlMessage`), not a `TVar`. The waiting transaction (`network/txsubmission/outbound.py`, in a registry thread through `atomically_off_loop`) re-reads it only when it re-runs: on any `TVar` commit in the process, or at `vibe.core.stm.atomically`'s 1 s re-check. A setter that calls `vibe.core.stm.wake_retrying()` makes it immediate (the tests do). `Terminate` still wins over available transactions, as the left branch of `orElse` does.~~ None in the node since M7.7.11b: the node's client gets the connection's hot `ControlMessageVar`, which the blocking transaction reads with `readTVar` (`network/txsubmission/outbound.py`), so a `Terminate` written while it waits wakes it at once, as in Haskell. A plain callable (the library's own tests) is still read when the transaction runs.
**Implications:** wire behaviour is identical: `MsgDone` after a blocking request. Without `wake_retrying()` the `MsgDone` can come up to 1 s later than Haskell's. No verdict depends on it.
**Our status:** fixed in M7.7.11b (VNODE-557): the node passes the `TVar`-backed control message.
**Discovered during:** M7.7.11a

---

## Miniprotocols (N2N) — vibe relays transactions only on the connections it dials

**Spec reference:** none (connection reuse is a diffusion-layer choice). Haskell: `nodeToNodeProtocols` runs `txSubmissionProtocol` as a hot initiator (ouroboros-network f4bf3dd0, `cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:259-334`); the peer state actions start the hot initiators when the outbound governor promotes a peer (`activatePeerConnection`, `ouroboros-network/lib/Ouroboros/Network/PeerSelection/PeerStateActions.hs:952-982`), on the connection the connection manager gives it, which may be an inbound duplex one.
**Era:** all
**Spec says:** nothing.
**Haskell does:** a node runs the tx-submission client only towards a peer its governor made hot. If that peer had dialled it, the connection manager reuses the inbound duplex connection, so the client runs there; a peer that only dials in and is never promoted gets no transactions.
**Delta:** vibe's static connector always dials every peer of its topology on a connection of its own, even a peer that has already dialled vibe and even a `behindFirewall` local root: it has no duplex-connection reuse (`node/static_peers.py`, module docstring; [networking gaps](networking.md), NET-15a). The tx-submission client runs on that dialled connection (M7.7.11b). On an inbound duplex connection vibe runs only the keep-alive client (`miniprotocol_bundle.launch_initiator_bundle`, a pre-existing vibe-only choice) and no tx-submission client: before M7.7.11b it ran a stub that announced nothing.
**Implications:** a root that dials vibe first still gets vibe's transactions, over vibe's own outbound connection (two TCP connections per pair, where Haskell would reuse one); no dial is deduplicated, so none are stranded. A peer that only dials in and is not in vibe's topology gets none, as from a Haskell node whose governor never promotes it. Relaying is not a validity verdict. When NET-15a ports the connection manager's reuse (`acquireOutboundConnectionImpl`, ouroboros-network `framework/lib/Ouroboros/Network/ConnectionManager/Core.hs:1264-1397`), the hot initiators, the tx-submission client included, must start on the reused inbound connection once the peer is promoted, with a test of the client starting there.
**Our status:** kept until NET-15a (VNODE-644) ports duplex reuse and the governor; vibe has no outbound governor ([networking gaps](networking.md), "no peer-selection governor, connection manager or inbound governor: static peers only").
**Discovered during:** M7.7.11b (VNODE-557)
