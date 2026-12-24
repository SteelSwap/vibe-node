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

Keep-alive and peer-sharing get their tables in m7.7.5. Node-to-client protocols
run without limits, as Haskell runs them with `runPeer`
(ouroboros-consensus `Network/NodeToClient.hs:448-487`).

The chain-sync server always treats its peer as untrusted (`IsNotTrustable`,
NodeToNode.hs:875-880). The client takes `peer_trustable` from its caller. The
topology plumbing that sets it is not wired yet, so every peer is untrusted for
now. The tables are checked against the vendored Haskell sources line by line in
`packages/vibe-cardano/tests/network/test_n2n_driver_limits.py`, which also ports
the five chain-sync time-limit properties of
`Cardano.Network.Protocol.ChainSync.Codec.TimeLimits.Test`.

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 2
