# Network

Ouroboros miniprotocol implementations — both node-to-node (N2N) and node-to-client (N2C).

## Contracts

The network contract modules (M7 rework module m7.7.0). Each copies a Haskell
API record or type field by field and is the only definition of its types;
other packages import them from these paths. `block` and `anchored_fragment`
are implemented in place (m7.7.1, below); the other stubs raise
`NotImplementedError` until their implementing modules fill them.

| Module | Haskell module | Key types |
|---|---|---|
| `vibe.cardano.network.block` | `Ouroboros.Network.Block`, `ChainRange` of `Ouroboros.Network.Protocol.BlockFetch.Type` | `Point`, `Tip`, `ChainHash`, `ChainUpdate`, `ChainRange`, `MaxSlotNo`, `HasHeader`, their CBOR codecs |
| `vibe.cardano.network.anchored_fragment` | `Ouroboros.Network.AnchoredFragment` | `AnchoredFragment`, `Anchor` |
| `vibe.cardano.network.mux.api` | `Network.Mux`, `Ouroboros.Network.Protocol.Limits`, `Ouroboros.Network.Driver.Limits` | `MiniProtocolLimits`, `MiniProtocolInfo`, `ByteChannel`, `Mux`, `ProtocolRunner` |
| `vibe.cardano.network.blockfetch.consensus_interface` | `Ouroboros.Network.BlockFetch.ConsensusInterface` | `BlockFetchConsensusInterface`, `FetchMode`, `WithFingerprint`, `ChainSelStarvation` |
| `vibe.cardano.network.txsubmission.mempool` | `Ouroboros.Network.TxSubmission.Mempool.Reader`, `TxSubmissionMempoolWriter` | `TxSubmissionMempoolReader`, `TxSubmissionMempoolWriter`, `MempoolSnapshot` |

### Points, tips and anchored fragments (m7.7.1)

`vibe.cardano.network.block` holds the chain's abstract view: `Point`
(`BlockPoint`) and `ORIGIN` (`GenesisPoint`), `Tip`, `ChainHash`,
`ChainUpdate`, `ChainRange` and `MaxSlotNo`, with their codecs. Each codec
comes as `encode_*` (bytes of one value), `read_*` (one value from an open
decoder, for use inside a message codec) and `decode_*` (a whole byte string).
They are Haskell's `encodePoint`/`decodePoint`, `encodeTip`/`decodeTip` and
`encodeChainHash`/`decodeChainHash` instantiated, as every Cardano codec is,
with `encodeRawHash`/`decodeRawHash`, so they keep cborg's rules:

| Input | Result |
|---|---|
| `[]` | `ORIGIN` |
| `[slot, hash]` with a definite list and a 32-byte definite byte string | `Point(slot, hash)` |
| a slot or block number written wider than necessary (`0x1b 00..09`) | accepted, as `decodeWord64` does |
| an indefinite list, an indefinite byte string, a list of any other length, a hash that is not 32 bytes | `DecoderErrorDeserialiseFailure` |
| a genesis tip with any block number | `TIP_GENESIS`; `encode_tip` always writes block number 0 |
| bytes left over after the value | `DecoderErrorLeftover` |

The tests check the codecs with a structural check of pinned CDDL rules
(`point = [] / [ slotno, hash ]` in the consensus `base.cddl`; the chain-sync
and block-fetch message shapes), the points inside the Haskell `GetLedgerTip`
goldens, and an independent CBOR encoder. Two further checks are written and
skip until their tools exist: validation of the same encodings by the m7.0.5
CDDL sidecar (the validator Haskell's own CDDL tests use), and a differential
decode of every point and tip case against the Haskell codec through the
ledger oracle, which does not yet have point and tip decode kinds.
The chain-sync and block-fetch message codecs do not use these codecs yet
and accept points and tips Haskell rejects; that is a
[recorded gap](../../../specs/gaps/networking.md#networking-the-live-chain-sync-and-block-fetch-message-codecs-accept-points-and-tips-that-haskell-rejects).

`vibe.cardano.network.anchored_fragment` holds `AnchoredFragment`, the
k-suffix that ChainDB's current chain, the chain-sync candidates and the
block-fetch decision share. It is immutable, generic over the block or header
type, and stored as a persistent tree that keeps Haskell's `AnchoredSeq`
measures (minimum slot, maximum slot, size) in every node:

```mermaid
flowchart TB
    F["AnchoredFragment<br/>anchor + root"] --> N1["node: size, min slot, max slot, height"]
    N1 --> N2["node"]
    N1 --> L3["leaf: up to 64 blocks<br/>+ unboxed slot column"]
    N2 --> L1["leaf"]
    N2 --> L2["leaf"]
    F2["fragment after rollback + add_block"] --> N1b["new node"]
    N1b --> N2
    N1b --> L3b["new leaf (copy of one leaf)"]
```

A rollback or an extension copies one leaf and the nodes on one path; the old
and new fragments share the rest. For k = 2160 the tree costs 21.4 to 21.5
bytes a block beyond the blocks themselves, in steady state and across fork
switches. Every split is found with the same monotone
predicate Haskell passes to the finger tree, so the results are Haskell's, edge
cases included. The tree itself is a recorded deviation (see the
[networking gaps](../../../specs/gaps/networking.md#networking-anchoredfragment-sits-on-an-avl-rope-with-chunked-leaves-not-a-strictfingertree)).
The tests port the Haskell property suite
(`Test.Ouroboros.Network.AnchoredFragment`) with its generators.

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
