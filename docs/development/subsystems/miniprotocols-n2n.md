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

## Library Recommendations
*To be populated during Phase 1 analysis (M1.8)*

## Test Strategy
*To be populated during Phase 1 analysis (M1.8)*

## Phase Assignment
**Implementation Phase:** 2
