# Network

Ouroboros miniprotocol implementations — both node-to-node (N2N) and node-to-client (N2C).

## Contracts

The network contract modules (M7 rework module m7.7.0). Each copies a Haskell
API record or type field by field and is the only definition of its types;
other packages import them from these paths. Stubs raise
`NotImplementedError` until the implementing module (m7.7.1–m7.7.3) fills them.

| Module | Haskell module | Key types |
|---|---|---|
| `vibe.cardano.network.block` | `Ouroboros.Network.Block` | `Point`, `Tip`, `ChainHash`, `ChainUpdate`, `MaxSlotNo`, `HasHeader` |
| `vibe.cardano.network.anchored_fragment` | `Ouroboros.Network.AnchoredFragment` | `AnchoredFragment`, `Anchor` |
| `vibe.cardano.network.mux.api` | `Network.Mux`, `Ouroboros.Network.Protocol.Limits`, `Ouroboros.Network.Driver.Limits` | `MiniProtocolLimits`, `MiniProtocolInfo`, `ByteChannel`, `Mux`, `ProtocolRunner` |
| `vibe.cardano.network.blockfetch.consensus_interface` | `Ouroboros.Network.BlockFetch.ConsensusInterface` | `BlockFetchConsensusInterface`, `FetchMode`, `WithFingerprint`, `ChainSelStarvation` |
| `vibe.cardano.network.txsubmission.mempool` | `Ouroboros.Network.TxSubmission.Mempool.Reader`, `TxSubmissionMempoolWriter` | `TxSubmissionMempoolReader`, `TxSubmissionMempoolWriter`, `MempoolSnapshot` |

::: vibe.cardano.network.block
    options:
      show_source: false
      members_order: source

::: vibe.cardano.network.anchored_fragment
    options:
      show_source: false
      members_order: source

::: vibe.cardano.network.mux.api
    options:
      show_source: false
      members_order: source

::: vibe.cardano.network.blockfetch.consensus_interface
    options:
      show_source: false
      members_order: source

::: vibe.cardano.network.txsubmission.mempool
    options:
      show_source: false
      members_order: source

## Protocols

### Handshake

Version negotiation on new connections. Establishes protocol version and network magic.

::: vibe.cardano.network.handshake
    options:
      show_source: false
      members_order: source

### Chain-Sync

Header-based chain synchronization — roll forward/backward with intersection finding.

::: vibe.cardano.network.chainsync
    options:
      show_source: false
      members_order: source

### Block-Fetch

Range-based block body fetching — request ranges of blocks by point, receive streaming responses.

::: vibe.cardano.network.blockfetch.codec
    options:
      show_source: false
      members_order: source

### Tx-Submission

Pull-based transaction submission — server requests tx IDs and bodies from the client.

::: vibe.cardano.network.txsubmission.codec
    options:
      show_source: false
      members_order: source

### Keep-Alive

Periodic ping/pong to detect dead connections.

::: vibe.cardano.network.keepalive
    options:
      show_source: false
      members_order: source
