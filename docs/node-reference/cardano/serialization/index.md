# Serialization

CBOR encoding and decoding for all Cardano eras — blocks, headers, transactions, and witnesses.

## Modules

### Binary decoding

The port of `cardano-ledger-binary`'s decoder: the `Decoder` contract, the `DecoderError` constructors and `decode_full_decoder` / `decode_full_annotator` (`Cardano.Ledger.Binary.Decoding`).

::: vibe.cardano.binary.decoding
    options:
      show_source: false
      members_order: source

### Versioned decoder

`VersionedDecoder` and the version-gated combinators of `Cardano.Ledger.Binary.Decoding.Decoder` (sets, maps, lists, maybes, rationals, records, sparse-keyed maps).

::: vibe.cardano.binary.decoder
    options:
      show_source: false
      members_order: source

### CBOR token reader

`CborReader`, the cborg-compatible token layer the versioned decoder is built on. Heads are parsed by `cbor2.CBORTokenReader` from Elder's cbor2 6.x fork (Rust core); the cborg rules that differ from RFC 8949 (the `TokenType` table, one-byte bignum tags, `0xf8` below 32, expected-type checks, and cborg's failure offsets and messages) stay in this module.

::: vibe.cardano.binary.reader
    options:
      show_source: false
      members_order: source

### Generic terms

`decode_term`, the iterative port of cborg's `decodeTerm`, and the `Term` value it returns.

::: vibe.cardano.binary.term
    options:
      show_source: false
      members_order: source

### Block

Block and header CBOR decoding across all eras (Byron through Conway). Includes block hash computation.

::: vibe.cardano.serialization.block
    options:
      show_source: false
      members_order: source

### Transaction

Transaction body and witness set decoding. Handles multi-era transaction formats.

::: vibe.cardano.serialization.transaction
    options:
      show_source: false
      members_order: source
