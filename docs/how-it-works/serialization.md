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

When vibe-node creates a value itself (a block it forges, for example) there are no received bytes, so it writes them with its encoder. The encoder writes exactly the bytes the Haskell node's CBOR library (cborg) writes: the shortest integer heads, the same choice between fixed and open-ended lengths at each protocol version, the same float widths. Both rules are checked against the Haskell node: the encoder against 519 encodings produced by the Haskell libraries and the 468 CBOR golden files shipped with them, and the hashes against transaction IDs the Haskell ledger computes over deliberately non-canonical transactions.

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

vibe-node keeps exactly one copy of this numbering, in `vibe.cardano.consensus.hardfork.cardano.eras`, and every decoder, the forge and the node-to-client codecs convert through it. A Dijkstra index raises `UnsupportedEra` instead of being treated as Conway (the storage adapter still reads a stored tag-8 block with the Conway layout, a recorded gap until the Dijkstra upgrade), and a Byron block is decoded by the Byron codec (m7.2.13a) with the epoch size the node takes from its Byron genesis at boot (m7.2.13b); a path that has no epoch size raises `ByronBlockNotSupported` instead of misreading it. The numbers are checked against the Haskell node's own golden files and against its live decoders: Haskell rejects exactly the tags and indices that vibe calls unknown.

## Era Envelopes

A block or header never travels bare. The Haskell node's hard-fork combinator wraps it in an **envelope** that names its era, and the shape of that envelope depends on where the bytes go. vibe-node ports the three shapes from `ouroboros-consensus-cardano` (`Ouroboros.Consensus.Cardano.Node` and the HFC serialisation modules) in `vibe.cardano.serialization.cardano_block` and `vibe.cardano.serialization.ns`:

- **On disk** (ImmutableDB and VolatileDB) a block is `[block tag, era block]`, with the block tag from the table above (`encodeDiskHfcBlock` / `decodeDiskHfcBlock`).
- **In block-fetch and local chain-sync** it is the same disk bytes wrapped in CBOR tag 24, "CBOR in CBOR" (`wrapCBORinCBOR`). That way a relay can pass the block on without decoding it.
- **In chain-sync** a header is an `NS` (n-ary sum): `[era index, tag 24(header bytes)]` (`encodeNS`, `dispatchEncoder`). A Byron header also carries its nested context, `[[0 = EBB | 1 = main, block size], tag 24(header bytes)]`, because Byron's header decoder needs the size of the whole block.

```mermaid
flowchart TB
  subgraph Disk["ImmutableDB / VolatileDB"]
    D["[ block tag 0..8 , era block ]"]
  end
  subgraph Fetch["block-fetch, local chain-sync"]
    W["tag 24 ( disk bytes )"]
  end
  subgraph Sync["chain-sync header"]
    H["[ era index 0..7 , tag 24 ( header ) ]"]
    B["Byron: [ era index 0 , [ [0|1, block size] , tag 24 ( header ) ] ]"]
  end
  D -->|wrapCBORinCBOR| W
  D -->|"binary_block_info: header at byte 3"| H
  D -.->|"reconstruct_nested_ctxt (first 2 bytes)"| B
```

The envelope codecs decode only the envelope. The era's block or header stays as the exact bytes received (a slice of the input). The strict codecs then run the era's decoder, looked up in a per-era registry that the era's own module fills: the Shelley-family headers (m7.1.5, m7.1.5b), the Shelley-based blocks with their body segments (m7.1.12a), the transactions inside them (Conway m7.1.12b, the earlier eras m7.1.15) and Byron (m7.2.13a, installed with `register_byron_codecs` for one epoch size, because a Byron decoder must know how many slots an epoch has to turn `[epoch, slot]` into a slot number). Conway's transaction decoders are registered (m7.1.12b), so a Conway block with a bad transaction part cannot be decoded, as in Haskell. Until an earlier era's transaction decoders are registered, a block with transactions stops at its first transaction part with an error naming the owner; the body hash and size never need them, because they are computed from the segments' original bytes. They run it exactly where the Haskell node does: right after the tag on disk, and inside the tag-24 wrapper on the wire, so an error is reported at the same byte offset. Until an era's decoder is registered, the strict codecs raise an error that names the module that will provide it. A Dijkstra envelope decodes, but its payload raises `UnsupportedEra`.

Writing follows what the Haskell node writes, which is not always what it read. Headers and Byron blocks are written from the bytes received. A Shelley-era block, though, keeps no bytes of its own in Haskell: its list head is written fresh, in the shortest form. So a block that arrives with a padded or indefinite-length list head is stored and passed on with a one-byte head, by Haskell and by vibe-node alike.

For storage the module also ports `getHfcBinaryBlockInfo`, which locates the header inside a stored block. The header always starts at byte 3 of the written bytes: one byte for the `[` of the envelope, one for the block tag, and one for the era block's own list head. `reconstruct_nested_ctxt` recovers the header context from the block's first two bytes, as the ImmutableDB's index does.

All of this is checked against the Haskell node:

- every block and header golden of the Cardano HFC decodes to the era its file names and re-encodes byte for byte, Byron and Dijkstra included;
- 201 mutated envelopes (wrong list lengths, unknown tags and indices, non-shortest heads, trailing bytes, a missing tag 24, padded or indefinite era list heads) get the verdict, the error and the failure offset that the 11.2.4 node's `decodeDiskHfcBlock` and node-to-node decoders give, and the blocks Haskell accepts are written back byte for byte as the 11.2.4 ledger re-encodes them;
- on the Haskell-written preview ImmutableDB chunks, the header position vibe computes is the one in the secondary index that Haskell wrote, and the header bytes hash to the index's header hash.

### Byron blocks

A Byron block is decoded in full, as the Haskell node decodes it: the header (protocol magic, previous hash, body proof, `[epoch, slot]`, the block issuer's key, the chain difficulty, the delegation signature, the protocol and software versions) and the body (transactions with their witnesses, the deprecated shared-seed payload, which is checked and dropped, delegation certificates, update proposals and votes). Nothing is verified: Haskell's decoders do not check a signature either; that is the Byron ledger's job. The decoders live in `vibe.cardano.ledger.eras.byron.chain` (one module per Haskell `Cardano.Chain.*` module) and the consensus view of the block (its slot, its hash and the header with the block-size hint) in `vibe.cardano.consensus.byron.serialisation`.

Two things are particular to Byron:

- **The hash is not of the header alone.** A Byron header hash is Blake2b-256 of `0x82 0x01` (or `0x82 0x00` for an EBB) followed by the header's bytes: the hash of the `[1, header]` pair the original Byron node hashed.
- **A slot needs the epoch size.** A main block stores `[epoch, slot in epoch]` and an EBB only its epoch, so decoding needs the number of slots per epoch (`10 * k` of the Byron genesis), which Haskell takes from the codec config.

Checked against Haskell: the Byron consensus goldens (disk, node-to-node and node-to-client blocks, headers and serialised forms) decode and re-encode byte for byte and give the example's slot, block number and hash; every Byron ledger golden of a block part decodes in full; and all 101 Byron rows of the envelope oracle table (padded list heads and tags included) get the 11.2.4 node's verdict, offset and error when the whole decoder runs.

## How It Connects

- Every message in the [**miniprotocols**](miniprotocols.md) is serialized to CBOR before being sent over [**networking**](networking.md) connections.
- The [**ledger**](ledger.md) depends on exact serialization for transaction and block hash computation.
- [**Storage**](storage.md) writes CBOR-encoded blocks to disk.
- [**Block production**](block-production.md) must serialize new blocks identically to how other nodes would expect them.
