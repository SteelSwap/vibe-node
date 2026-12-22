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

## Why We Keep the Original Bytes

CBOR lets the same value be written in more than one way. The number 23 can be one byte (`17`) or two (`18 17`); a list can announce its length up front or end with a "break" marker; map entries can come in any order. The Haskell node accepts all of these when it decodes a transaction, and then hashes **the bytes it received**, never a fresh re-encoding. A transaction's ID is the hash of its body exactly as the submitter wrote it.

So vibe-node does the same. When a transaction body, a witness set, a script or a block header is decoded, the decoder keeps the exact slice of bytes it read next to the decoded value. This pairing is called `MemoBytes`, after the Haskell type it copies (`Cardano.Ledger.MemoBytes`). Every hash is taken over the kept bytes, and when the value is sent on, the kept bytes are written back unchanged.

```mermaid
flowchart LR
    wire["bytes from a peer<br/>(maybe non-canonical)"] --> dec["decoder<br/>with_slice"]
    dec --> memo["MemoBytes<br/>value + original bytes"]
    memo --> hash["TxId / script hash<br/>= blake2b-256(original bytes)"]
    memo --> out["re-send: the same bytes<br/>(encodePreEncoded)"]
    build["value vibe builds<br/>(forging, tests)"] --> enc["encoder<br/>(cborg's canonical bytes)"]
    enc --> memo2["MemoBytes<br/>value + those bytes"]
    memo2 --> hash
```

If vibe-node re-encoded instead, two differently written copies of one transaction would get the same ID in vibe-node and different IDs in the Haskell node, and the nodes would disagree about which transaction a block contains.

When vibe-node creates a value itself (a block it forges, for example) there are no received bytes, so it writes them with its encoder. The encoder writes exactly the bytes the Haskell node's CBOR library (cborg) writes: the shortest integer heads, the same choice between fixed and open-ended lengths at each protocol version, the same float widths. Both rules are checked against the Haskell node: the encoder against 502 encodings produced by the Haskell libraries and the 468 CBOR golden files shipped with them, and the hashes against transaction IDs the Haskell ledger computes over deliberately non-canonical transactions.

## How It Connects

- Every message in the [**miniprotocols**](miniprotocols.md) is serialized to CBOR before being sent over [**networking**](networking.md) connections.
- The [**ledger**](ledger.md) depends on exact serialization for transaction and block hash computation.
- [**Storage**](storage.md) writes CBOR-encoded blocks to disk.
- [**Block production**](block-production.md) must serialize new blocks identically to how other nodes would expect them.
