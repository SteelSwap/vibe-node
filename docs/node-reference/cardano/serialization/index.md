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

### Encoder

`Encoder`, the port of `cardano-ledger-binary`'s encoder (`Cardano.Ledger.Binary.Encoding` and `Encoding.Encoder`): the range-checked token writers, `serialize` / `serialize_encoding` (`serialize'`), and the version-gated container encoders (`encode_set`, `encode_map`, `encode_list`, the variable length rule). Tokens are written by `cbor2.CBOREncoder` from Elder's cbor2 6.x fork; the bytes are cborg 0.2.10.0's.

::: vibe.cardano.binary.encoder
    options:
      show_source: false
      members_order: source

### Coders

The `Encode`/`Decode` coders of `Cardano.Ledger.Binary.Coders`: records (`Rec`/`RecD`), sums (`Sum`/`SumD`/`Summands`), sparse records (`Keyed`/`SparseKeyed` with `field`, `ofield`, `field_guarded`, `invalid_field`), tags, virtual fields and `ApplyErr`.

::: vibe.cardano.binary.coders
    options:
      show_source: false
      members_order: source

### Groups

`CBORGroup` and the `EncCBORGroup`/`DecCBORGroup` protocols of `Cardano.Ledger.Binary.Group`: fields written inline in an enclosing list.

::: vibe.cardano.binary.group
    options:
      show_source: false
      members_order: source

### MemoBytes

`MemoBytes`, a decoded value with the bytes it was decoded from, and the original-bytes hashing of `Cardano.Ledger.MemoBytes` and `Cardano.Ledger.Hashes` (`SafeHash`, `hash_annotated`).

::: vibe.cardano.binary.memo_bytes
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

### Legacy CBOR codec

`legacy_cbor`, the generic CBOR codec of the legacy modules (network codecs, `serialization/block.py` and `transaction.py`, forge, node, storage, sync, legacy ledger and Plutus glue). It keeps, on Elder's cbor2 6.x fork, what those modules saw at runtime from the `cbor2pure` 5.8 codec as patched by pycardano (tag 258 as `CBORTag(258, [...])` in wire order, indefinite-length types with their chunks, `raw_tags`, no nesting limit, `ValueError`/`EOFError` errors); module 1.1c replaced `cbor2pure` with it. Its docstring lists what changed from the deployed node, starting with indefinite arrays, which are now `list` subclasses that re-encode indefinite. New code uses the versioned decoder above instead; each legacy module moves off it in its own rework module.

::: vibe.cardano.serialization.legacy_cbor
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
