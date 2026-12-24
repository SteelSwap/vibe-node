# Miniprotocols (Node-to-Node)

## Overview
Chain-sync, block-fetch, tx-submission, and keep-alive state machines for inter-node communication.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| ouroboros-network miniprotocol specs | See [specs index](../../specs/index.md) |

## Haskell Package Structure
ouroboros-network-protocols (518 functions), ouroboros-network (877 functions). Key namespace: `Ouroboros.Network.Protocol` (399 functions).

## Module Decomposition
- Chain-sync client/server
- Block-fetch client/server
- Tx-submission client/server
- Keep-alive
- Peer sharing

## Contracts

Every N2N component is built against five contract modules (m7.7.0). They copy
the Haskell API records field by field, so a consumer in another subsystem can
code against them before the implementation lands. A test
(`packages/vibe-cardano/tests/network/test_network_contracts.py`) reads the
vendored Haskell sources and fails if a field, constructor or export drifts.

```mermaid
flowchart LR
    subgraph contracts["network contracts (m7.7.0)"]
        B["block<br/>Point, Tip, ChainHash"]
        AF["anchored_fragment<br/>AnchoredFragment"]
        MUX["mux.api<br/>MiniProtocolLimits, ProtocolRunner"]
        BFI["blockfetch.consensus_interface<br/>BlockFetchConsensusInterface"]
        TXM["txsubmission.mempool<br/>TxSubmissionMempoolReader/Writer"]
    end
    AF --> B
    BFI --> AF
    ChainDB["ChainDB / Follower"] --> AF
    ChainDB --> BFI
    Mempool["Mempool (getMempoolReader/Writer)"] -. implements .-> TXM
    Consensus["mkBlockFetchConsensusInterface"] -. implements .-> BFI
    N2C["N2C protocols"] --> MUX
    N2C --> B
```

| Contract | Haskell | Implemented by |
|---|---|---|
| `network/block.py` | `Ouroboros.Network.Block` | value types here; codecs m7.7.1 |
| `network/anchored_fragment.py` | `Ouroboros.Network.AnchoredFragment` / `AnchoredSeq` | m7.7.1 |
| `network/mux/api.py` | `Network.Mux.Types`, `Network.Mux`, `Protocol.Limits`, `Driver.Limits` | m7.7.2 (mux), m7.7.3 (driver) |
| `network/blockfetch/consensus_interface.py` | `Ouroboros.Network.BlockFetch.ConsensusInterface` | consensus side, wired by m7.7.12 |
| `network/txsubmission/mempool.py` | `TxSubmission.Mempool.Reader`, `TxSubmissionMempoolWriter` | mempool (m7.8.7) |

`Tip` keeps the wire layout of `encodeTip` (`[point, blockNo]`, with Haskell's
`TipGenesis` as `Tip(ORIGIN, 0)`); `Point` is Haskell's `BlockPoint` and
`ORIGIN` its `GenesisPoint`. The codecs for block-fetch and tx-submission live
in `network/blockfetch/codec.py` and `network/txsubmission/codec.py`.

## Driver limits (m7.7.3)

Every N2N mini-protocol runs under per-state byte and time limits, as consensus
runs them with `runPeerWithLimits` and its pipelined and `Rnd` variants
(ouroboros-consensus `Network/NodeToNode.hs:835-971`). A peer that grows a
message past its state's byte limit, or stays silent past its time limit, is
disconnected with `ExceededSizeLimit` or `ExceededTimeLimit`. Malformed CBOR, and
any token the state's Haskell decoder rejects (a wrong key, a wrong field type),
is a `DecoderFailure` as soon as that token arrives, as `cborg`'s incremental
decoder fails it: the codecs' prefix checks follow the `case (key, len, stok)` of
each `Codec.hs`. Any of these failures ends the whole connection, not just the
mini-protocol, as Haskell's mux does (network-mux `Network/Mux.hs:614-621`), and
the peer manager reconnects. The driver itself (framing, prefix checks,
accounting, pipelining and teardown) is described in
[Protocols](../../node-reference/core/protocols.md).

```mermaid
sequenceDiagram
    participant P as peer
    participant R as ChannelReader
    participant C as prefix check (Codec.hs decode)
    participant M as connection
    P->>R: 82 05 (then silence)
    R->>C: head: array, length 2
    R->>C: head: uint 5
    C-->>R: fail: unexpected key (5, 2)
    R-->>M: DecoderFailure (state token)
    M->>M: failure event: tear down bearer, mux, every mini-protocol
```

| Protocol | State token | Byte limit | Time limit | Haskell |
|---|---|---|---|---|
| chain-sync | `StIdle` | 65535 | idle timeout (3373 s; none if configured 0) | ChainSync/Codec.hs:39-51, TimeLimits.hs:43-87 |
| | `StIntersect` | 65535 | 10 s | |
| | `StNext StCanAwait` | 65535 | 10 s | |
| | `StNext StMustReply` | 65535 | untrusted: uniform 601-911 s; trusted: none | |
| block-fetch | `BFIdle` | 65535 | none | BlockFetch/Codec.hs:34-68 |
| | `BFBusy` | 65535 | 60 s | |
| | `BFStreaming` | 2500000 | 60 s | |
| tx-submission | `StInit` | 65535 | none | TxSubmission2/Codec.hs:46-88 |
| | `StIdle` | 65535 | none | |
| | `StTxIds StBlocking` | 2500000 | none | |
| | `StTxIds StNonBlocking` | 2500000 | 10 s | |
| | `StTxs` | 2500000 | 10 s | |

Messages of the 65535-byte states that cannot grow (block-fetch `BFBusy`'s
`[2]` and `[3]`, tx-submission `StInit`'s `[6]`) can never reach the size limit:
anything longer fails to decode first, in Haskell and in vibe.

The tx-submission encoders write the lists of `MsgReplyTxIds`, `MsgRequestTxs`
and `MsgReplyTxs` with indefinite length, as Haskell's `encodeTxSubmission2` does
(`TxSubmission2/Codec.hs:329-356`). They used to write definite-length lists,
which Haskell's `decodeListLenIndef` rejects.

Keep-alive and peer sharing have their own tables (m7.7.5a, below) and still
enforce their time limits in their runners, not through this driver; moving
them onto it is the rest of m7.7.5. Node-to-client protocols
run without limits, as Haskell runs them with `runPeer`
(ouroboros-consensus `Network/NodeToClient.hs:448-487`).

The chain-sync server always treats its peer as untrusted (`IsNotTrustable`,
NodeToNode.hs:875-880). The client takes `peer_trustable` from its caller. The
topology plumbing that sets it is not wired yet, so every peer is untrusted for
now. The tables are checked against the vendored Haskell sources line by line in
`packages/vibe-cardano/tests/network/test_n2n_driver_limits.py`, which also ports
the five chain-sync time-limit properties of
`Cardano.Network.Protocol.ChainSync.Codec.TimeLimits.Test`.

## Keep-alive and peer sharing (M7.7.5a, VNODE-653)

Each protocol is one type-and-codec module plus a runners module, so the
import paths stay as they were:

| vibe module | Haskell |
|---|---|
| `network/keepalive.py` | `Protocol.KeepAlive.Type`, `Protocol.KeepAlive.Codec` (`codecKeepAlive_v2`, `byteLimitsKeepAlive`, `timeLimitsKeepAlive`) |
| `network/keepalive_protocol.py` | `Protocol.KeepAlive.Client` (`keepAliveClientPeer`), `Network.KeepAlive` (`keepAliveClient`, `keepAliveServer`) |
| `network/peersharing.py` | `Protocol.PeerSharing.Type`, `Protocol.PeerSharing.Codec` (`codecPeerSharing`, limits), `PeerSelection.PeerSharing.Codec` (`encodeRemoteAddress`, `decodeRemoteAddress`) |
| `network/peersharing_protocol.py` | `Network.PeerSharing` (`peerSharingClient`, `peerSharingServer`, `PeerSharingProtocolViolation`) |
| `network/peer_gsv.py` | `Network.DeltaQ` (`GSV`, `PeerGSV`, `defaultGSV`, `fromSample`, `gsvRequestResponseDuration`), `Network.KeepAlive.Registry` (`dqRegistry` half) |

What the build changed:

- **Bytes.** Both codecs write and read cborg tokens (`binary.Encoder`,
  `binary.CborReader`), not `cbor2` objects. An IPv4 peer is the
  `HostAddress` word as the Haskell node holds it: 127.0.0.1 goes on the wire
  as `0x0100007f`. A non-empty peer list is indefinite-length (`encodeListWith`),
  the empty one `80`. The decoders follow Haskell case by case: keep-alive
  checks the list length and reads the cookie with `decodeWord16`, peer sharing
  ignores the declared lengths. So a bignum cookie, an indefinite address
  list or a port above 65535 now fail, as they do in Haskell. The encoder takes IP
  literals only: the old `inet_aton` path also accepted forms such as `127.1`.
  The server leaves out a peer that is not an IP literal, such as a topology
  hostname, so a hostname can no longer stop the responder (NET-16).
- **Limits.** `KEEP_ALIVE_TIME_LIMITS` (StClient 97 s, StServer 60 s),
  `KEEP_ALIVE_BYTE_LIMITS` (65535), `PEER_SHARING_TIME_LIMITS` (StIdle
  forever, StBusy 60 s) and `PEER_SHARING_BYTE_LIMITS` (5752) satisfy the
  `mux.api` `ProtocolTimeLimits`/`ProtocolSizeLimits` protocols. The runners
  enforce the receive time limit themselves and raise `ExceededTimeLimit`;
  moving them onto the m7.7.3 driver, which also brings the byte limits, is
  the rest of m7.7.5. The keep-alive server's first wait in each run has no limit: Haskell
  starts the responder `StartOnDemandAny` (cardano-diffusion
  `NodeToNode.hs:318-321`), so its thread and `runPeerWithLimits` timer exist
  only once ingress data arrives (network-mux `Mux.hs:592-605, 750-770`), and
  the inbound governor restarts it the same way after `MsgDone`. An idle or
  restarted responder therefore never times out. The unlimited first wait stands
  in for the mux's on-demand start (m7.7.2); it waits for keep-alive's own data,
  where Haskell also starts it on data for any other on-demand responder. A
  timeout fails the whole connection, as any mini-protocol failure does
  (`run_miniprotocol`, m7.7.3; network-mux `Mux.hs:607-621`).
- **Client.** The keep-alive interval defaults to Haskell's 10 s and the pong
  wait to 60 s. The first ping goes out even when the stop event is already
  set, as `keepAliveClient` opens with `SendMsgKeepAlive` and reads
  `Terminate` only after a pong (`KeepAlive.hs:55-59, 94-103`). A peer-sharing reply with more peers than requested is
  `PeerSharingProtocolViolation`, where it used to be truncated silently.
- **PeerGSV.** Each keep-alive round trip can feed a `PeerGSVRegistry`
  (`gsv_registry=`, `gsv_peer=`). The arithmetic is Haskell's `Pico` arithmetic
  in whole picoseconds, with the 1000 s EWMA. Nothing in the node passes a
  registry yet; the block-fetch decision logic is its consumer.

```mermaid
sequenceDiagram
    participant C as keep-alive client
    participant S as keep-alive server
    participant R as PeerGSVRegistry
    C->>S: MsgKeepAlive cookie (StClient to StServer)
    Note over C: waits at most 60 s (StServer)
    S->>C: MsgKeepAliveResponse cookie
    C->>R: add_sample(start, end): G = rtt / 2, EWMA over 1000 s
    Note over C: sleeps 10 s (KeepAliveInterval)
    Note over S: no timer before the first ping (StartOnDemandAny), then at most 97 s for the next (StClient)
    C->>S: MsgDone on stop
```

The gap entries "peer-sharing IPv4 addresses were byte-reversed" and
"peer-sharing decoders and leftover bytes" in
[the networking gaps](../../specs/gaps/networking.md) record what is fixed and
what is still open.

## Chain-sync client (m7.7.8, VNODE-496)

The consensus side of chain-sync, one client per upstream peer, is a port of
ouroboros-consensus `Ouroboros.Consensus.MiniProtocol.ChainSync.Client` and
`Client.State` (pin 88ae3dbc), with the pipelining decision of
ouroboros-network `Protocol.ChainSync.PipelineDecision`:

| vibe module | Haskell |
|---|---|
| `network/chainsync_client.py` | `chainSyncClient`, `bracketChainSyncClient`, `mkOffsets`, `ChainSyncClientResult`, `ChainSyncClientException`, `TraceChainSyncClientEvent` |
| `network/chainsync_client_state.py` | `ChainSyncState`, `ChainSyncClientHandle`, `ChainSyncClientHandleCollection` |
| `network/pipeline_decision.py` | `pipelineDecisionLowHighMark`, `pipelineDecisionMax`/`Min`, `constantPipelineDecision` |

```mermaid
stateDiagram-v2
    [*] --> FindIntersection: connect
    FindIntersection --> Known: MsgIntersectFound (candidate = our fragment rolled back to it)
    FindIntersection --> Done: MsgIntersectNotFound / ForkTooDeep
    Known --> Known: MsgRollForward (append, setCandidate)
    Known --> Known: MsgRollBackward within the candidate
    Known --> Drain: MsgRollBackward past the anchor
    Known --> Drain: control message Terminate
    Known --> FindIntersection: our chain no longer intersects (after draining)
    Drain --> Done: RolledBackPastIntersection / AskedToTerminate
    Done --> [*]: MsgDone
```

- **Points at every connect.** `findIntersection` reads `getCurrentChain` and
  `getHeaderStateHistory` each time it runs and sends
  `AF.selectPoints (mkOffsets k (AF.length ourFrag))`. For k = 2160 the
  offsets are `[0,1,2,3,5,…,1597,2160]`. An empty chain gives `[0,0]`, so it
  sends Origin twice. Nothing is cached between connections, which is the fix
  for the frozen points of LIVE-11/NET-14.
- **Wire bytes.** `MsgFindIntersect` carries its points as Haskell's
  `encodeList` writes them: `80` when empty, otherwise `9f … ff`
  (ChainSync/Codec.hs:124-125, 204-207). The shared encoder
  `chainsync.encode_find_intersect` changed for every caller, the server
  tests included.
- **Headers.** `ChainSyncClientCodec` decodes `MsgRollForward` with the strict
  `NS` header codec (`cardano_block.decode_n2n_header_strict`). The header
  keeps its original bytes, and its hash is the hash of those bytes (SER-M1).
  A header that does not decode is a `DecoderFailure`, which closes the
  connection.
- **Pipelining.** `pipelineDecisionLowHighMark 200 300` is the node's default
  (cardano-diffusion `NodeToNode.hs:218-221`). At most 300 `MsgRequestNext`
  are in flight. Once 300 are out, the client collects back down to 200
  before it pipelines again (NET-13). `CollectOrPipeline` polls with the
  runner's new `try_collect()`, Haskell's `Collect (Just k')`
  (typed-protocols `Driver.hs:315-322`).
- **Ends.** As in Haskell, an unknown intersection, a rollback past the
  candidate's anchor, losing the intersection with our own chain, and a
  `Terminate` control message all end the client cleanly, with `MsgDone`
  and a `ChainSyncClientResult`. An invalid intersection or an invalid header
  raises a `ChainSyncClientException` and disconnects.
- **Not ported yet.** Header validation (`checkTime`, `checkKnownInvalid`,
  `validateHeader`) sits behind the `HeaderChecks` hooks and comes with
  m7.7.13. Chain-sync jumping, the limit-on-patience bucket and the
  historicity check run as Haskell runs them in Praos mode: disabled, and
  `noCheck` (Genesis.hs:116-119, Node.hs:576-579). The invalid-block watcher
  is not ported. See [the networking gaps](../../specs/gaps/networking.md).
- **Not wired yet.** The node still syncs with the legacy
  `chainsync_protocol.run_chain_sync`. The peer manager starts it with the
  points it computed at startup and a fixed `250 × peers` depth. Moving the
  node onto `chain_sync_client` and `bracket_chain_sync_client`, and deleting
  the legacy loop, is m7.7.12. It also needs the strict Shelley-era header
  decoders registered in production, which so far only the golden adapter
  does.

Tests: `packages/vibe-cardano/tests/network/test_chainsync_client.py` (the
client against an in-memory server with Haskell's replies, `prop_chainSync`'s
outcome checks, and the vendored `Header_*` goldens through the codec),
`test_pipeline_decision.py` (every branch, the haddock example of
`pipelineDecisionMax`) and `test_chainsync_find_intersect_encoding.py`. The
devnet checks are `tests/conformance/test_chainsync_client_devnet_vectors.py`,
fed by `tests/conformance/network_oracle/capture_chainsync_client.py`. They
skip until a run captures their vectors.

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 2
