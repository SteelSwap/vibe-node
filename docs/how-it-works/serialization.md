# Serialization (CBOR)

Every block you've ever synced, every transaction you've ever submitted, and every message between nodes has been serialized into bytes and back. Serialization is the invisible translator that lets the entire network speak the same language.

## What It Does

Serialization is the process of converting structured data — transactions, blocks, protocol messages — into compact binary bytes that can be sent over the network or stored on disk. Deserialization is the reverse: turning those bytes back into structured data the node can work with.

Cardano uses a format called **CBOR** (Concise Binary Object Representation). CBOR is like JSON's compact cousin — it can represent the same kinds of data (numbers, strings, arrays, maps) but in a fraction of the space. A transaction that might be hundreds of characters in a human-readable format compresses down to a tight sequence of bytes.

Why does compactness matter? Because every byte has a cost. More bytes means more bandwidth to transfer blocks between nodes, more disk space to store the blockchain, and slower sync times. Over millions of blocks, the savings add up enormously.

![Serialization](../assets/how-it-works/serialization.svg)

## Why Bit-Perfect Encoding Matters

Here's something that surprises people: on Cardano, the exact bytes of a serialized block matter, not just the data they represent. Two different CBOR encodings of the same transaction produce different hashes — and block hashes are how the chain links together. If a node serializes a block differently than the original producer, the hash won't match, and the block will be rejected.

This means serialization isn't just "nice to have." It's a consensus-critical component. Get one byte wrong and the chain breaks. Every node must produce bit-identical encoding for the same data, following the exact same CBOR conventions defined in the Cardano specification.

## Which Era Is This? Two Numbers for One Era

Cardano has had seven eras so far (Byron, Shelley, Allegra, Mary, Alonzo, Babbage, Conway), and every block, header, transaction and query on the wire says which era it belongs to. It does so with one of two numbers, and mixing them up is an easy off-by-one bug:

- The **era index** is an era's position in the list of eras: Byron = 0 … Conway = 6. Headers in chain-sync, transactions in tx-submission, local state queries and era-mismatch errors all carry it.
- The **block tag** is the first number of a stored or fetched block. Byron has two kinds of block, so it has two tags: 0 for an epoch boundary block (EBB) and 1 for a main block. Every later era gets its era index + 1.

| Era | Era index | Block tag |
|---|---|---|
| Byron | 0 | 0 (EBB), 1 (main block) |
| Shelley | 1 | 2 |
| Allegra | 2 | 3 |
| Mary | 3 | 4 |
| Alonzo | 4 | 5 |
| Babbage | 5 | 6 |
| Conway | 6 | 7 |
| Dijkstra (protocol version 12, not supported yet) | 7 | 8 |

```mermaid
flowchart LR
  T["block tag<br/>(disk, block-fetch)"] -->|era_of_block_tag| E["CardanoEra<br/>era index 0..6"]
  N["era index<br/>(headers, txs, queries)"] -->|era_of_index| E
  E -->|block_tag_of_era| T
  E -->|ERA_NAMES| S["era name<br/>(era-mismatch errors)"]
```

vibe-node keeps exactly one copy of this numbering, in `vibe.cardano.consensus.hardfork.cardano.eras`, and every decoder, the forge and the node-to-client codecs convert through it. A Dijkstra index raises `UnsupportedEra` instead of being treated as Conway (the storage adapter still reads a stored tag-8 block with the Conway layout, a recorded gap until the Dijkstra upgrade), and a Byron block or header raises `ByronBlockNotSupported` instead of being misread, until the Byron codec lands. The numbers are checked against the Haskell node's own golden files and against its live decoders: Haskell rejects exactly the tags and indices that vibe calls unknown.

## How It Connects

- Every message in the [**miniprotocols**](miniprotocols.md) is serialized to CBOR before being sent over [**networking**](networking.md) connections.
- The [**ledger**](ledger.md) depends on exact serialization for transaction and block hash computation.
- [**Storage**](storage.md) writes CBOR-encoded blocks to disk.
- [**Block production**](block-production.md) must serialize new blocks identically to how other nodes would expect them.
