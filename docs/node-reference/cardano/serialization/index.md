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

### Ledger core types (credentials, inputs, keys, addresses)

`Cardano.Ledger.{Credential,TxIn,Keys,Address}`, module m7.1.4. The values are the pycardano fork's lean types, re-exported by `vibe.cardano.core_types` under their Haskell names (`KeyHash`, `ScriptHash`, `Credential`, `TxIn`, `TxId`, `WitVKey`, `BootstrapWitness`); these modules hold vibe's constructors, predicates, Haskell `Ord` keys and CBOR decoders over them, and the address records with their byte codecs.

```mermaid
flowchart LR
    W["[0, keyhash28] / [1, scripthash28]"] -->|"decode_credential<br/>(Summands, decodeRecordSum)"| C["Credential<br/>_CODE tag + _raw bytes"]
    C -->|"cred_ord: (1 - tag, bytes)"| O["Haskell derived Ord<br/>ScriptHashObj first"]
    T["[txid32, word16]"] -->|"decode_tx_in<br/>(decodeRecordNamed)"| I["TxIn<br/>_txid bytes + index"]
    A["address bytes"] -->|"decode_addr<br/>(fork's strict parser)"| R["ShelleyAddr / AddrBootstrap"]
    R -->|"serialise_addr (putAddr)"| A
```

::: vibe.cardano.ledger.core.credential
    options:
      show_source: false
      members_order: source

::: vibe.cardano.ledger.core.tx_in
    options:
      show_source: false
      members_order: source

::: vibe.cardano.ledger.core.keys
    options:
      show_source: false
      members_order: source

::: vibe.cardano.ledger.core.address
    options:
      show_source: false
      members_order: source

### Praos block headers

The Babbage and Conway header (`Cardano.Protocol.Praos.BlockHeader`) and the operational certificate (`Cardano.Protocol.TPraos.OCert`), module m7.1.5. A header is memoized: what is *hashed* and what is *KES-signed* are different bytes.

```mermaid
flowchart LR
    W["header bytes as received<br/>[header_body, kes_signature]"] -->|"decode_header<br/>(eraProtVerLow: Babbage 7, Conway 9)"| H["Header<br/>MemoBytes of HeaderRaw"]
    W -->|"Blake2b-256 of the original bytes<br/>header_hash"| HH["header hash<br/>(chain hash, prev_hash of the next block)"]
    H --> B["HeaderBody<br/>10 fields, OCert and ProtVer as CBOR groups"]
    B -->|"serialize' pvMajor body<br/>signable_representation"| S["canonical body bytes"]
    S -->|"verifySignedKES hot_vk (kesPeriod slot - c0)"| K["448-byte KES signature"]
    B --> O["OCert: vk_hot, n, c0, sigma"]
    O -->|"vk_hot ‖ word64BE n ‖ word64BE c0<br/>ocert_signable"| C["cold-key Ed25519 signature"]
```

Below decoder version 12 the header and its body are `RecD` records: a definite list of exactly 2 (10) items, never an indefinite list. The OCert and the protocol version are `groupRecord`s, which accept either. From version 12 every record accepts an indefinite list. The oracle table `packages/vibe-cardano/tests/protocol/golden/praos_header.oracle.jsonl` (132 rows) records Haskell's verdict for each of these rules. `TPraos` headers (Shelley to Alonzo) are below.

::: vibe.cardano.protocol.praos.header
    options:
      show_source: false
      members_order: source

### TPraos block headers

The Shelley, Allegra, Mary and Alonzo header (`Cardano.Protocol.TPraos.BlockHeader`), module m7.1.5b. It is memoized like the Praos header, with the same `OCert`, but its body is one flat list of 15 items (the OCert's four fields and the protocol version's two are written inline, as CBOR groups) and it carries two VRF results: the nonce contribution (`eta`) and the leader value (`leader`), each proved over its own seed.

```mermaid
flowchart LR
    W["header bytes as received<br/>[header_body, kes_signature]"] -->|"decode_bheader<br/>(eraProtVerLow: Shelley 2, Allegra 3,<br/>Mary 4, Alonzo 5)"| H["BHeader<br/>MemoBytes of BHeaderRaw"]
    W -->|"Blake2b-256 of the original bytes<br/>bh_hash"| HH["header hash"]
    H --> B["BHBody: 9 fields +<br/>4 OCert fields + 2 ProtVer fields"]
    B -->|"serialize' pvMajor body<br/>signable_representation"| S["canonical body bytes"]
    S -->|"verifySignedKES hot_vk (kesPeriod slot - c0)"| K["448-byte KES signature"]
    B --> E["eta: VRF over mk_seed(SEED_ETA, slot, epoch nonce)"]
    B --> L["leader: VRF over mk_seed(SEED_L, slot, epoch nonce)"]
```

The body and the header are `decodeRecordNamed` records at every decoder version: an indefinite list is accepted, and a definite list's length is checked after its fields are read, so a list one item short fails on the item that follows it. There is no `RecD` path and no version-12 switch. The oracle table `packages/vibe-cardano/tests/protocol/golden/tpraos_header.oracle.jsonl` (310 rows, versions 2 to 6) records Haskell's verdict for each rule; the first 432 headers of preview (ImmutableDB chunks 00000 and 00001) decode to their secondary-index hashes, and their KES, OCert and both VRF proofs verify. Validating a TPraos header (the nonce and leader checks, the overlay schedule) is module m7.3.18.

::: vibe.cardano.protocol.tpraos.header
    options:
      show_source: false
      members_order: source

### Plutus data and datums

`Data`, `BinaryData` and `Datum` of `Cardano.Ledger.Plutus.Data`, module m7.1.6. The value is plutus-core `Data`, decoded and encoded by the uplc fork's codec through `vibe.cardano.core_types`; the ledger wrappers keep the bytes it was decoded from, and `hash_data` / `hash_binary_data` are Blake2b-256 of those bytes.

```mermaid
flowchart LR
    W["datum bytes as received"] -->|"dec_data (withSlice)"| D["Data<br/>MemoBytes of PlutusData"]
    T["#6.24(bytes)"] -->|"decodeNestedCborBytes, then makeBinaryData<br/>(decode_data on the whole payload)"| B["BinaryData<br/>the payload bytes"]
    D -->|"Blake2b-256 of the original bytes"| H["DataHash"]
    B -->|"Blake2b-256 of the payload"| H
    O["output key 2: [0, hash32] / [1, #6.24(bytes)]"] -->|"dec_datum (Summands / decodeRecordSum)"| DT["DatumHash / InlineDatum"]
```

::: vibe.cardano.ledger.core.plutus.data
    options:
      show_source: false
      members_order: source

### Native scripts (Allegra)

`Timelock` and `ValidityInterval` of `Cardano.Ledger.Allegra.Scripts`, module m7.1.6: the six constructors with their tags and arities, decoded iteratively and memoized over their original bytes (inner scripts carry no bytes, as in Haskell's `decodeNoBytesTimelock`).

::: vibe.cardano.ledger.eras.allegra.scripts
    options:
      show_source: false
      members_order: source

### Scripts (Alonzo to Conway)

`AlonzoScript` of `Cardano.Ledger.Alonzo.Scripts`, module m7.1.6: a native script or a Plutus script of a language the era supports (Alonzo V1, Babbage V1-V2, Conway V1-V3), and `hash_script` = Blake2b-224 of the prefix tag and the original bytes. The 11.2.4 oracle table `packages/vibe-cardano/tests/ledger/golden/plutus_data_scripts.oracle.jsonl` (151 rows) records Haskell's verdicts for datums and scripts in witness sets and outputs.

::: vibe.cardano.ledger.eras.alonzo.scripts
    options:
      show_source: false
      members_order: source

### Legacy CBOR codec

`legacy_cbor`, the generic CBOR codec of the legacy modules (network codecs, `serialization/block.py` and `transaction.py`, forge, node, storage, sync, legacy ledger and Plutus glue). It keeps, on Elder's cbor2 6.x fork, what those modules saw at runtime from the `cbor2pure` 5.8 codec as patched by pycardano (tag 258 as `CBORTag(258, [...])` in wire order, indefinite-length types with their chunks, `raw_tags`, no nesting limit, `ValueError`/`EOFError` errors); module 1.1c replaced `cbor2pure` with it. Its docstring lists what changed from the deployed node, starting with indefinite arrays, which are now `list` subclasses that re-encode indefinite. New code uses the versioned decoder above instead; each legacy module moves off it in its own rework module. Part m7.1.14a deleted what no src path used: `dumps(canonical=True)` and the re-exports `CBORDecodeError`, `CBOREncodeError`, `CBORPreEncoded`, `CBORSimpleValue` and `undefined`.

::: vibe.cardano.serialization.legacy_cbor
    options:
      show_source: false
      members_order: source

### Block (legacy)

The legacy header decoders (`decode_block_header`, `decode_block_header_from_array`, `decode_block_header_raw`) and `block_hash`, Shelley through Conway; Byron raises `ByronBlockNotSupported`. No src path calls them since the M7.7.12c diffusion cutover deleted `node/peer_manager.py`, the last caller (`select_view_bridge.py` and `storage/chaindb.py` went at the M7.6.9d ChainDB cutover); `node/run.py` still pre-imports the module. The strict decoders are `vibe.cardano.ledger.eras.block` and `serialization/cardano_block.py`. Deleted with the module by M7.1.14.

::: vibe.cardano.serialization.block
    options:
      show_source: false
      members_order: source

### Transaction (legacy)

`decode_block_body_from_array`, the legacy body decode of an already-decoded block array, and the helpers it uses (`_tx_hash` re-encodes each decoded tx body to hash it, where Haskell's `txIdTxBody` hashes the original bytes). Its src callers are gone (`sync/replay.py` at the M7.6.9d ChainDB cutover, `node/peer_manager.py` at the M7.7.12c diffusion cutover); `serialization/block.py` still imports `_normalize_cbor_types` from it. The bytes-level `decode_block_body` and `decode_block_transactions` had no src caller and were deleted in part m7.1.14a. Deleted with the module by M7.1.14.

::: vibe.cardano.serialization.transaction
    options:
      show_source: false
      members_order: source
