# Miniprotocols

When you check your wallet balance or submit a transaction, your wallet and its node are having a structured conversation. These conversations follow strict rules called miniprotocols — and the same kind of conversations happen between nodes on the network.

## What They Are

Miniprotocols are the language that Cardano nodes speak. Each one is a turn-based exchange: one side sends a message, the other responds, and they alternate. Think of it like a polite conversation where nobody interrupts. This turn-based design makes the protocols predictable, testable, and impossible to deadlock.

There are two families of miniprotocols. **Node-to-Node (N2N)** protocols are used between peers on the network — the conversations that keep the blockchain in sync across the world. **Node-to-Client (N2C)** protocols are used locally between a node and the wallets or applications connected to it.

## Node-to-Node Protocols

These are the conversations happening between every pair of connected nodes:

- **Chain-Sync** — "What blocks do you have that I don't?" One node follows the other's chain tip, asking for new block headers as they appear. This is how nodes stay up to date.
- **Block-Fetch** — "Send me the full contents of these blocks." After chain-sync identifies new blocks, block-fetch downloads the actual block data.
- **Tx-Submission** — "I have a new transaction. Want it?" Nodes share unconfirmed transactions with each other so they spread across the network before being included in a block.
- **Keep-Alive** — A periodic heartbeat that keeps connections from timing out during quiet periods. Every 10 seconds one side sends a random number and the other echoes it back. The Haskell node disconnects a peer that stays silent too long: 60 seconds for an echo, or 97 seconds for the next ping once the first one has arrived (an idle connection that has not started pinging runs no clock). Our node applies the same limits; closing the whole connection when one runs out is still to come. The round-trip time is also a measurement: half of it is the node's running estimate of how far away that peer is, which block-fetch uses to decide whom to ask for blocks.
- **Peer-Sharing** — "Who else do you know?" A node can ask a peer for up to 255 addresses of other nodes, if both sides agreed to it in the handshake. Each address travels as numbers exactly as the Haskell node lays them out in memory, so an IPv4 address goes on the wire with its bytes in reverse order. Get that wrong and every shared address points somewhere else.

## Node-to-Client Protocols

These are the conversations between your node and your wallet or application:

- **Local Chain-Sync** — Similar to N2N chain-sync, but optimized for local use. Your wallet uses this to follow the chain and know about new blocks.
- **Local Tx-Submission** — How your wallet sends a signed transaction to the node. The node validates it and, if it passes, adds it to the mempool.
- **Local State-Query** — "What's the current state of...?" Your wallet asks questions like "what's my UTxO set?" or "what are the current protocol parameters?" The node looks up the answer from its ledger state.
- **Local Tx-Monitor** — "What's in the mempool right now?" Lets applications watch for pending transactions before they're included in a block.

Before any of these can run, the client and the node shake hands over the Unix socket. The client lists the versions it speaks; the node picks the newest one both know, or explains in exact Haskell wording why it can't. Cardano-node 11.2.4 speaks a single local version, `NodeToClientV_23`, and so does vibe-node, so `cardano-cli` 11.2.4 can talk to it. The answer is byte for byte the Haskell node's, checked on 38 proposals recorded from a real 11.2.4 node, broken ones included. Two rules come from the Haskell connection handler. A client that only asks which versions the node has gets its answer, and the node hangs up 20 seconds later. And once the handshake is done, if any one of the four protocols on that connection fails (for example on bytes it can't decode), the node closes the whole connection, as the Haskell node does.

![Miniprotocols](../assets/how-it-works/miniprotocols.svg)

Two nodes shake hands the same way before anything else runs on a TCP connection. The handshake happens before the connection is split into channels, exactly as the Haskell node does it. A Haskell 11.2.4 node offers node-to-node versions 14 and 15, and vibe-node offers the same two. Some peers, such as `cardano-cli ping`, also offer version 16, which carries a fifth field. Vibe-node understands that offer and picks 15. A peer that only asks which versions are on offer gets vibe-node's list. If the two sides disagree on the network, the peer gets the Haskell node's wording for the refusal. After the handshake, a second handshake message on the same connection is an error that closes it. `cardano-cli` 11.2.4 `ping` has been run against vibe-node, and its answers are recorded.

## Envelopes: How a Block Says Which Era It Is

Blocks and headers from every era since Byron travel over the same protocols, so each one comes in an envelope that names its era (see [Era Envelopes](serialization.md#era-envelopes)):

| Protocol | What is carried | Envelope |
|---|---|---|
| Chain-Sync (N2N) | a header | `[era index, tag 24(header)]`; a Byron header also carries `[EBB or main, block size]` |
| Block-Fetch (N2N), Local Chain-Sync (N2C) | a whole block | `tag 24([block tag, block])`, the stored block wrapped in CBOR-in-CBOR |
| Tx-Submission, Local Tx-Submission | a transaction (`GenTx`) and its id (`GenTxId`) | `[era index, tag 24(tx)]` from Shelley on, `[era index, txid]` for the id; Byron's is `[0, [kind, payload]]` |

The tag-24 wrapper lets a node pass bytes on without decoding them. It also means the inner bytes must be exactly one CBOR item: the Haskell node rejects a block or header with trailing bytes inside the wrapper ("trailing bytes in CBOR-in-CBOR"), and vibe-node's strict codecs reject the same blocks and headers with the same error at the same byte offset, because they run the era's decoder inside the wrapper just as Haskell does. For headers the check therefore goes live as soon as the era header decoders are registered (m7.1.5, Byron m7.2.13). These envelopes are the same at every N2N and N2C version the Haskell node speaks today (N2N 14 to 16, N2C up to 23).

Transactions get the same treatment ([m7.1.13a](../specs/gaps/serialization.md#serialization-a-gentx-decode-failure-has-haskells-verdict-and-offset-the-text-inside-tag-24-is-the-forks), `serialization/gentx.py`):

- **The era index picks the decoder.** The bytes inside tag 24 are decoded as a transaction of the era the index names, at that era's lowest protocol version (Conway: 9), and must be used up exactly. A broken envelope or transaction (a 63-byte signature, a wrong tag, an index of 8 or more, trailing bytes) is a decode failure: on local tx-submission the Haskell node closes the connection and sends no `MsgRejectTx`, and on tx-submission it disconnects the peer. vibe-node fails the same bytes at the same offset (checked against the 11.2.4 node on 1179 envelopes and mutations).
- **The id is computed, not sent.** A transaction's id is the hash of its body's original bytes. The `GenTxId` on the wire is just `[era index, 32 bytes]`.
- **What goes out is re-encoded.** A node writes a transaction back as its era encodes it, not as it arrived. A Conway transaction always goes out as four items with the validity flag, so a three-item transaction comes back one byte longer. Its id is unchanged.
- **A transaction from another era.** If the index names an era other than the ledger's, Haskell re-encodes the transaction in its own era and decodes those bytes as the ledger's era (`matchTx`). Only if that fails is it `WrongEra`. vibe-node's hard fork mempool instance does this with the real codecs (M7.8.9c); the node's mempool switches to it at the M7.8.9 cutover.

```mermaid
flowchart LR
    W["[era, tag 24(bytes)]"] --> N{era index}
    N -->|0| B["Byron: [kind, payload]<br/>(Byron codecs, M7.4.27)"]
    N -->|1-7| D["decode bytes as that era's tx<br/>at its lowest version,<br/>all bytes used"]
    N -->|8+| F["decode failure"]
    D -->|fails| F
    D --> T["GenTx = (era, txId of body bytes, tx)"]
    T -->|other era than the ledger| M["matchTx: re-encode in its era,<br/>decode as the ledger's era"]
    M -->|fails| WE["WrongEra"]
```

## How It Connects

- Miniprotocols run over TCP connections managed by the [**networking**](networking.md) layer, which multiplexes multiple protocols on a single connection.
- Every message is packed and unpacked by [**serialization**](serialization.md) using CBOR encoding.
- Chain-sync and block-fetch feed blocks into [**consensus**](consensus.md) for chain selection.
- Tx-submission feeds transactions into the [**mempool**](mempool.md).
- State-query reads from the [**ledger**](ledger.md) state.
