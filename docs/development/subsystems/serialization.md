# CBOR / Serialization

## Overview
Binary encoding and decoding for blocks, transactions, headers, and protocol messages using CBOR. Each era has its own CDDL schema defining the wire format. The Haskell node, not the CDDL, is the oracle: where they differ (version-gated decoders, duplicate-key rules, set tags) we follow the Haskell decoder for the protocol version in force.

Two rules shape every type in this subsystem:

- **Hashes are over original bytes.** A transaction id, a header hash, a script integrity hash and an auxiliary-data hash are Blake2b-256 of the bytes the value was decoded from, never of a re-encoding. The Haskell node keeps these bytes in `MemoBytes`; vibe does the same.
- **Decoding is version-indexed.** The same bytes can decode differently (or fail) depending on the protocol version the decoder runs at. Blocks and transactions on disk and on the wire are decoded at their era's lowest protocol version (`eraProtVerLow`: Conway is 9), not at the chain's current one.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| CDDL schemas per era (byron.cddl, shelley.cddl, etc.) | See [specs index](../../specs/index.md) |

## Haskell Package Structure
`libs/cardano-ledger-binary` (version-indexed decoder, `Annotator`, `MemoBytes`), `libs/cardano-ledger-core` (credentials, addresses, `TxIn`, keys), the era packages (`eras/<era>/impl`, one per era holding types and codecs), `libs/cardano-protocol` (Praos headers and operational certificates), `cardano-crypto-class` / `cardano-crypto-praos` (DSIGN, KES, VRF), and in ouroboros-consensus the hard-fork-combinator serialisation (`NS` envelopes, CBOR-in-CBOR, `SerialiseHFC` for `CardanoEras`).

## Module Decomposition

The M7 rework (rework plan, `docs/development/rework-plan.md`, §2.2) splits the subsystem along the Haskell package lines. Each path below is a *contract module*: it carries `__haskell_api__`, imports only the standard library and other contracts, and its stubs are filled in place by the module named in the stub.

```mermaid
flowchart TD
    subgraph binary["binary (cardano-ledger-binary)"]
        rdr["reader.py, term.py<br/>cborg tokens, decodeTerm"]
        vdec["decoder.py<br/>Binary.Decoding.Decoder"]
        dec["decoding.py<br/>Cardano.Ledger.Binary.Decoding"]
        memo["memo_bytes.py<br/>Cardano.Ledger.MemoBytes"]
    end
    subgraph crypto["crypto (cardano-crypto-class / -praos)"]
        dsign["dsign.py<br/>Cardano.Crypto.DSIGN.Class"]
        kes["kes.py<br/>Cardano.Crypto.KES.Class"]
        vrf["vrf.py<br/>Cardano.Crypto.VRF.Class"]
    end
    subgraph core["ledger/core (cardano-ledger-core)"]
        keys["keys.py<br/>Cardano.Ledger.Keys"]
        cred["credential.py<br/>Cardano.Ledger.Credential"]
        addr["address.py<br/>Cardano.Ledger.Address"]
        txin["tx_in.py<br/>Cardano.Ledger.TxIn"]
    end
    subgraph conway["ledger/eras/conway (cardano-ledger-conway)"]
        gov["governance/procedures.py"]
        cert["tx_cert.py"]
        out["tx_out.py (BabbageTxOut)"]
        body["tx_body.py"]
        wits["tx_wits.py (AlonzoTxWits)"]
        tx["tx.py (AlonzoTx)"]
    end
    subgraph protocol["protocol (cardano-protocol)"]
        hdr["praos/header.py<br/>Cardano.Protocol.Praos.BlockHeader"]
        thdr["tpraos/header.py<br/>Cardano.Protocol.TPraos.BlockHeader"]
    end
    subgraph ser["serialization (ouroboros-consensus HFC)"]
        ns["ns.py<br/>NS envelope"]
        blk["cardano_block.py<br/>SerialiseHFC CardanoEras"]
        gentx["gentx.py<br/>GenTx / GenTxId"]
    end
    rdr --> vdec -.->|"implements Decoder"| dec
    dec --> memo
    memo --> keys
    keys --> cred --> addr
    memo --> txin
    addr --> gov --> cert
    addr --> out
    cert --> body
    out --> body
    gov --> body
    keys --> wits
    body --> tx
    wits --> tx
    vrf --> hdr
    memo --> hdr
    vrf --> thdr
    memo --> thdr
    thdr -->|"PrevHash"| hdr
    hdr -->|"OCert"| thdr
    txin --> gentx
    dec --> ns
    dec --> blk
```

| Contract | Haskell module (11.2.4 pins) | Filled by |
|---|---|---|
| `binary/decoding.py` | `Cardano.Ledger.Binary.Decoding` | 1.1 binary-decoder (done; implementation in `binary/{reader,term,decoder}.py`, below) |
| `binary/memo_bytes.py` | `Cardano.Ledger.MemoBytes` | 1.3 memobytes-coders (done; with `binary/{encoder,coders,group}.py`, below) |
| `crypto/dsign.py` | `Cardano.Crypto.DSIGN.Class` (Ed25519) | 1.2 dsign-libsodium |
| `crypto/kes.py` | `Cardano.Crypto.KES.Class` (Sum6KES) | implemented; 1.2 moves its Ed25519 leaf onto `dsign` |
| `crypto/vrf.py` | `Cardano.Crypto.VRF.Class` (PraosVRF) | implemented (native extension, loaded on first use); 1.2 fills the new stubs |
| `ledger/core/{keys,credential,address,tx_in}.py` | `Cardano.Ledger.{Keys,Credential,Address,TxIn}` | 1.4 ledger-core-types (done: the wire types are the pycardano fork's, below) |
| `protocol/praos/header.py` | `Cardano.Protocol.Praos.BlockHeader`, `Cardano.Protocol.TPraos.OCert` | 1.5 shelley-headers |
| `protocol/tpraos/header.py` | `Cardano.Protocol.TPraos.BlockHeader` | 1.5b tpraos-headers |
| `serialization/{ns,cardano_block}.py` | `O.C.HardFork.Combinator.AcrossEras`, `O.C.Cardano.Node` (`SerialiseHFC`) | 1.7 cardano-envelope-codecs |
| `ledger/eras/conway/tx_out.py` | `Cardano.Ledger.Babbage.TxOut` | 1.8 value-txout (done: the wire `TxOut` is the pycardano fork's, below) |
| `ledger/eras/conway/{tx_cert,governance/procedures}.py` | `Cardano.Ledger.Conway.{TxCert,Governance.Procedures}` | 1.9 certs-governance |
| `ledger/eras/conway/tx_wits.py` | `Cardano.Ledger.Alonzo.TxWits` (`check_tx_wits`: keys 0, 1 and 2 over the original bytes; `WitVKey`, `BootstrapWitness`) | 1.10b (done: the witness-set differential and the native scripts through `dec_timelock`, LTX-3 and CRYPTO-14, and the real-chain `script_data_hash` sweep, 184 of 184 preview transactions; [gap](../../specs/gaps/serialization.md#serialization-witness-sets-witvkey-bootstrapwitness-and-the-native-scripts-decode-as-haskell-decodes-them-ltx-3-crypto-14)); 1.10c (done: Haskell's block-level verdicts on those checks inside real Conway blocks, and the `decode_alonzo_tx_wits` stub deleted; [gap](../../specs/gaps/serialization.md#serialization-block-body-transactions-are-kept-as-their-parts-original-bytes-until-the-eras-transaction-decoders-register)) |
| `ledger/eras/alonzo/script_integrity.py` | `Cardano.Ledger.Alonzo.Tx` (`ScriptIntegrity`, `hashScriptIntegrity`, `mkScriptIntegrity`) | 1.10a (done: the hash over the witness set's original redeemer and datum bytes, SER-11; [gap](../../specs/gaps/serialization.md#serialization-the-script-integrity-hash-is-over-the-witness-sets-original-redeemer-and-datum-bytes)); the spans are framed with `skip_well_formed`, so a chunked-bignum redeemer or datum is hashed as Haskell hashes it ([gap](../../specs/gaps/serialization.md#serialization-the-script-integrity-spans-and-the-txinfo-read-a-chunked-bignum-data-as-haskells-typed-decoders-do)) |
| `ledger/eras/conway/{tx_body,tx}.py` | `Cardano.Ledger.Conway.TxBody`, `Cardano.Ledger.Alonzo.Tx` | 1.11 conway-tx |
| `serialization/gentx.py` | `O.C.Shelley.Ledger.Mempool` (`GenTx`, `mkShelleyTx`), `O.C.HardFork.Combinator.InjectTxs` (`matchTx`), `O.N.Block` (`fromSerialised`) | 1.13a gentx-codecs (done: the registry, the Conway codec, the `matchTx` pieces; [gap](../../specs/gaps/serialization.md#serialization-a-gentx-decode-failure-has-haskells-verdict-and-offset-the-text-inside-tag-24-is-the-forks)); 1.15a Shelley to Babbage (done, below); 1.13b Dijkstra (done, decode-only: `ledger/eras/dijkstra/tx.py`, [gap](../../specs/gaps/serialization.md#serialization-a-dijkstra-gentx-is-refused-where-conways-decoder-accepts-and-dijkstra-only-content-is-a-decode-failure)) |
| `ledger/eras/{shelley,allegra,mary,alonzo,babbage}/tx.py` | `Cardano.Ledger.{Shelley,Allegra,Mary,Alonzo,Babbage}.{TxBody,TxWits,TxAuxData,Tx}` | 1.15a pre-conway-tx-decoders (done: the `GenTx` and block tx parts, below); 1.15 the full-history gate (preview done in wave R, below; preprod held) |

**Wire types from the pycardano fork (m7.1.4).** The ledger's shared hash, credential,
input and witness types are the pycardano fork's lean, immutable types, re-exported by
`vibe.cardano.core_types` under their Haskell names (only that module imports pycardano;
`tests/contracts/test_core_types_facade.py` enforces it):

| Haskell | vibe name (`vibe.cardano.core_types`) | pycardano fork type |
|---|---|---|
| `KeyHash r` (`Keys/Internal.hs:135-137`; the role is a phantom) | `KeyHash` | `VerificationKeyHash` |
| `ScriptHash` (`Hashes.hs:175-177`) | `ScriptHash` | `ScriptHash` |
| `TxId`, `DataHash`, `TxAuxDataHash`, `ScriptIntegrityHash`, `VRFVerKeyHash` | same names | `TransactionId`, `DatumHash`, `AuxiliaryDataHash`, `ScriptDataHash`, `VrfKeyHash` |
| `Credential kr = ScriptHashObj \| KeyHashObj` (`Credential.hs:84-101`) | `Credential`, built with `key_hash_obj`/`script_hash_obj` (`ledger/core/credential.py`) | `StakeCredential` |
| `TxIn !TxId !TxIx` (`TxIn.hs:76-80`) | `TxIn` | `TransactionInput` |
| `WitVKey`, `BootstrapWitness` (`Keys/WitVKey.hs`, `Keys/Bootstrap.hs`) | `WitVKey`, `BootstrapWitness` | `VerificationKeyWitness`, `BootstrapWitness` |
| `Addr` bytes (`decodeAddrStateLenientT`, `Address.hs:655-675`) | `Address` (parser only; vibe keeps its `Addr` records and the compact bytes) | `Address` |
| `Tx ConwayEra` | `Tx` | `Transaction` |

Semantics vibe relies on (pinned by `packages/vibe-cardano/tests/ledger/core/test_core_types_swap.py`):
a hash is a `bytes` subclass and equals its raw bytes (decision E3); credentials compare
role-blind (decision E2), a key hash and a script hash with the same bytes differ, and
they sort as Haskell's derived `Ord` (script hashes first, `cred_ord`); `TxIn` sorts by
`(TxId, TxIx)`. In-state standalone hashes stay exact `bytes` (decision E6), so the
sqlite row encodings and the ledger-state goldens are byte-identical. `decode_credential`
and `decode_tx_in` are vibe's (`Summands`/`RecordNamed` through `vibe.cardano.binary`),
building the fork types. `from_cbor_both_addr` and `from_cbor_account_address` read the
address bytes with `decode_byte_array` (cborg's `decodeByteArray`, `expected string` on
anything but a definite byte string below version 12). A malformed address fails inside the decoder (`DeserialiseFailure`, Haskell's text and offset); the ledger-state codec's account address uses the same port. The pin is the fork's `main` at
35268a67 (fork PRs #15 to #26; M7.1.4e moved it from 91a27fc, the #16 merge, to 049db84,
the #19 merge, wave O's catch-up with main moved it on to the #22 merge, 796d8a8,
M7.1.4d to the #23 merge, d90657b, the cbor2 6.3.0.post1 index bump, and wave R2 to the
#25 merge: #24, metadata at any nesting depth, M7.1.12, and #25, tag 30 left to cbor2,
M7.1.4d; then to the #26 merge, 35268a67, which loads the fork's chain-context backends,
CIP modules and transaction builder lazily, an off-plan import-cost trim, VNODE-782); the
[dependency audit](../../reference/dependency-audit.md#cbor2-6x-fork) has it.

What the fork's PRs give vibe, and how it is checked against Haskell
(`packages/vibe-cardano/tests/ledger/core/test_fork_record_differential.py`, which reads
the fork's frozen `conway_tx_decode.json`, 2778 verdicts of the 11.2.4 ledger: 1500 to
PR #16, 1278 added by PRs #18 and #19):

| Fork PR | What changed | vibe path checked |
|---|---|---|
| #15 | lean, immutable hash, credential and `TxIn` types; Haskell's address decoder and its error texts, Byron attributes included | facade `Tx` on every row; `from_cbor_both_addr`/`from_cbor_account_address` on the 408 refused address rows (Haskell's `DeserialiseFailure`: same text and offset) and on the Byron addresses of the 94 accepted Byron rows; the CIP-19 test vectors |
| #16 | Haskell's three record decoders (`decodeRecordSum`, `decodeRecordNamed`, `RecD`) on the tx, certificate and governance path, `invalidKey` texts, legacy outputs per era, repeated map keys | facade `Tx`; the mempool admission path (`LedgerTxValidator`, `Mempool.add_tx`) on every Conway row; vibe's `decode_credential`/`decode_tx_in` on the 50 stage-6 record forms (constructor and fields of Haskell's error) |
| #17 | upstream pycardano sync | the whole facade suite |
| #18 (M7.1.4e) | genesis delegation and MIR certificates (`TxCert.hs` tags 5 and 6), the `Update` of body key 6 with each era's `PParamsUpdate` (`PParams.hs`, the eras' `eraPParams`) | facade `Tx` on every row, the six Babbage certificate rows with Haskell's TxId; M7.1.15's era decoders on the 1207 pre-Conway rows (`test_pre_conway_tx.py`) |
| #19 (M7.1.4d part) | indefinite byte and text strings and tag 55799 refused below version 12, malformed tag-30 rationals refused, `decodeInteger`'s bignum rules for MIR deltas and update rationals | `decode_conway_tx` on the 1571 Conway rows; the tx-out, Conway-tx and pre-Conway strict xfails it fixed (28, deleted) |

**Values and outputs (m7.1.8).** The facade also re-exports the fork's `TxOut`
(`TransactionOutput`), `Value`, `MultiAsset`, `TxBody`, `TxWits`, `TxAuxData` and
`original_cbor` (design D-I1). `BabbageTxOut` and `ConwayTxOut` are that `TxOut`;
`decode_babbage_tx_out` hands the next CBOR item to the fork at the decoder's version
(`decodeBabbageTxOut fromCborBothAddr`, Babbage `TxOut.hs:555-676`), and
`SizedTxOut.size` is the item's length (`decodeSized`, `Sized.hs:63-71`). vibe has no
second output decoder. The in-state form stays `CompactTxOut` (MemPack). The converter
`tx_out_from_wire` is `mkTxOut` (Babbage `TxOut.hs:436-472`), and it rebuilds every
shape of a Haskell LedgerDB's entries byte for byte. A ledger state's `TxOut` may also
be CBOR rather than MemPack (`DecShareCBOR`). The Shelley form is
`[CompactAddr, CompactForm Coin]`. The Babbage and Conway form is
`decodeBabbageTxOut fromCborBackwardsBothAddr`, which reads the address leniently at
every version and keeps the consumed bytes as they are. Shelley's stashed AVVM
addresses are a typed `UTxO ShelleyEra`. The oracle differential has 265 rows
(`txbody` and `tx` kinds, Conway at 9 and Babbage at 7), and vibe agrees on all of
them with no strict xfail left. The M7.1.4e repin onto fork main deleted the rows with
an indefinite-length asset name or tag 24 over indefinite bytes; the repin onto fork
main 796d8a8 (#286) deleted the rest (the compact bound, the Babbage PlutusV3 reference
script, a null datum or reference-script key). On the real chain, wave R's preview
walk (#288, `preview-history/summary.json`) decodes every one of the 19,664,815
Alonzo and Babbage outputs and collateral returns on its own, equal to db-analyser
11.2.4's counts and digests, and every Conway output inside the 1,069,626 strictly
decoded Conway transactions. A tables value that is neither MemPack bytes nor a `TxOut`
(damage L12) is `ReadFailed`, and `initialize` deletes the snapshot and uses the next.
`docs/status/m7.1.8.toml` stays *merged*: the card's real-chain corpus also names a
preprod sample, which the repo does not have, and the preview history now has a PV 11
tail past wave R's tip. Both are held (milestones, the wave I table).

Held for later (each is in the
[credential gap entry](../../specs/gaps/serialization.md#serialization-credentials-are-pycardanos-role-blind-records-haskells-roles-are-phantoms)):

- **M7.1.4d (VNODE-686):** the cbor2 fork still decodes `30([n, null])` (pycardano's
  own rational decoder refuses it since PR #19, so vibe's verdict is Haskell's), and the
  repin onto fork PRs #20 and #21 with cbor2 6.3.0.post1. The indefinite-length byte
  strings are refused since the M7.1.4e repin onto fork main (PR #19).
- **M7.1.4e (VNODE-687):** done by the repin onto fork main 049db84: genesis
  delegation and MIR certificates and the pre-Conway `PParamsUpdate` decode as Haskell
  decodes them.
- **Texts only:** an unknown credential tag (Haskell's `invalidKey` names the role) and
  the fork's text gaps listed in fork PR #16; the verdicts agree.
- **Other systems:** the legacy block-body decoder's tx ids (it hashes a re-encoded body;
  M7.1.14 removes it) and the mempool's whole-transaction `tx_id` (M7.8.7).

Types owned by other systems appear in these contracts as plain placeholders (`int` for `Coin`, `SlotNo`, `EpochNo` and the network id; `(major, minor)` for `ProtVer`; `object` for `PParamsUpdate`, `StakePoolParams`, `MaryValue`, `Datum`, `Script` and the era blocks) until their owners' contracts merge; each placeholder's docstring names the eventual type and owner.

### The binary decoder

Module 1.1 ports the decoding half of `cardano-ledger-binary` and the cborg token layer under it. Every later codec in this subsystem is written against it.

| vibe module | Haskell counterpart | What it does |
|---|---|---|
| `binary/reader.py` (`CborReader`) | cborg `Codec.CBOR.Decoding` primitives, as `Decoder.hs:1368-1724` lifts them | Token reader over `bytes` with byte offsets, on top of `cbor2.CBORTokenReader` (cbor2 6.x fork, Rust core; module 1.1c), which parses each head and a definite string's payload. Checks the expected token type on the initial byte first, as cborg does, and keeps by hand the forms cborg accepts but RFC 8949 does not (`0xf8` followed by a byte below 32). Accepts non-canonical argument widths (only `decode_word_canonical` rejects them), range-checks `Word8`..`Int64`, rejects additional info 28-31 where a definite argument is needed, reads bignums (tags 2/3) only in `decode_integer`, rejects invalid UTF-8. Failures carry cborg's offset and message, not cbor2's: a head cut short or a token of the wrong type fails at the token's start (cborg needs the whole head before it checks the type), a definite string cut short in its payload fails after its head with `end of input`, a length beyond `maxBound :: Int` is `expected bytes`/`expected string`, bad UTF-8 is `invalid UTF8`. |
| `binary/term.py` (`decode_term`) | cborg `decodeTerm` / `Codec.CBOR.Term` | Generic term decoder with cborg's constructors (`TInt`/`TInteger`, `TBytesI`, `TListI`, `TMapI`, `THalf` ...). Iterative: an explicit stack, no recursion, so the 16,053-deep metadata on preview decodes (LIVE-9). `skip_term` uses the same loop without building values, and refuses what `decode_term` refuses at the same offset (an indefinite map's item-count parity is kept in both modes). An indefinite string keeps its non-empty chunks, as cborg's lazy strings do, and `Term` carries cborg's derived `Eq` and `Ord` (`compare_term`), so `Term`-keyed maps and sets order as `Data.Map` does (VNODE-624). |
| `binary/decoder.py` (`VersionedDecoder`) | `Cardano.Ledger.Binary.Decoding.Decoder` | The reader plus a protocol `Version` and the version-gated combinators. |
| `binary/decoding.py` | `Cardano.Ledger.Binary.Decoding`, cardano-binary `Cardano.Binary.FromCBOR` (`DecoderError`) | The contract: `DecoderError` constructors with Haskell's texts (`build_decoder_error` is the `Buildable` instance and every error's `str()`; `show_decoder_error` the derived `Show`), the fixed-size failure texts (`fixed_size_failure`: `packedBytesSizeGuard` for hashes, `guardFixedSized` for the named key, VRF and KES types), `decode_full_decoder` / `decode_full_annotator`, nested CBOR (tag 24), `with_slice` (the `Annotator` original-bytes slice). |

`decode_full_decoder(version, label, f, data)` behaves like Haskell's `decodeFullDecoder` (`Decoding.hs:109-127`): any failure inside `f` becomes `DecoderErrorDeserialiseFailure label`, and bytes left after `f` become `DecoderErrorLeftover`. Inner errors (size mismatch, canonicity, unknown tag) are kept as the Python `__cause__`, so differential tests can still see the class, and the failure's message is the inner error's `Buildable` text, as `cborError` makes it.

The version gates follow `Decoder.hs` exactly. Shelley-based eras decode at their `eraProtVerLow` (Conway is 9), so the rows that matter today are 2-8 and 9+:

| Combinator | v < 2 | v 2-8 | v 9-11 | v 12+ |
|---|---|---|---|---|
| `decode_bytes`, `decode_string` | definite | definite | definite | definite or indefinite |
| `decode_set` | tag 258 required, definite, strictly ascending | no tag 258, duplicates collapse, last wins | tag 258 optional, duplicates fail | same as 9 |
| `decode_map` | definite, strictly ascending keys | duplicates collapse, last wins | duplicates fail | same as 9 |
| `decode_list` | indefinite only | either | either | either |
| `decode_maybe` | `[]` / `[x]` exact length | any length form | any length form | any length form |
| `decode_rational` | `[n, d]` exact, `d > 0` | `[n, d]` any form, `d != 0` | optional tag 30 | optional tag 30 |

Duplicates are found by decoded value, as Haskell's `Set`/`Map` do, so `01` and `18 01` are the same element. Where duplicates collapse (v 2-8), the last entry on the wire wins, key and value both: `Map.fromList` and `Set.fromList` insert left to right and containers' `insert` replaces an equal key or element with the new one. A decoded map iterates in ascending key order at every version, whatever the wire order, because a Haskell `Map` does (`toList`, folds and re-encoding all walk it in `Ord` order). cborg `Term` keys use the ported derived `Ord Term` (`binary/term.py`); a NaN float key at version 2 or later is the one case where the order, the duplicate collapse and so the version-9 duplicate verdict can differ from `Data.Map`'s (gap entry). No ledger decoder uses `Term` map keys. The decoder never rejects for depth or size: cborg has no such limit, and the network layer's per-message byte limits are the only bounds the Haskell node applies.

Decode speed (CPython 3.14, seven Haskell-produced blocks from the consensus and ledger goldens, 92,855 bytes, best of five): `cbor2pure.loads` 51 MB/s, `decode_term` 23 MB/s, `skip_term` 39 MB/s. The `cbor2pure` figure, measured before module 1.1c removed it, is the baseline for module 1.14's regression gate (the rebuilt path may be at most 20% slower end to end); typed codecs decode straight from the reader and do not build a generic term first.

Module 1.1c moved the head parsing onto the cbor2 fork's token reader. On the mainnet Alonzo block from cardano-node issue 4228 (69,661 bytes; ledger golden `hex-block-node-issue-4228.cbor`) and the eight consensus disk-block goldens, best of five runs of 100 decodes each, CPython 3.14, both readers on the same machine:

| Input | Bytes | `decode_term`, pure-Python reader | `decode_term`, cbor2 token reader | `skip_term`, before | `skip_term`, after |
|---|---|---|---|---|---|
| Mainnet Alonzo block (issue 4228) | 69,661 | 2,322 µs (30.0 MB/s) | 1,973 µs (35.3 MB/s) | 1,354 µs | 1,031 µs |
| `disk/Block_Conway` | 7,910 | 889 µs (8.9 MB/s) | 759 µs (10.4 MB/s) | 498 µs | 379 µs |
| `disk/Block_Babbage` | 3,837 | 291 µs (13.2 MB/s) | 241 µs (15.9 MB/s) | 161 µs | 132 µs |
| `disk/Block_Shelley` | 2,519 | 126 µs (20.1 MB/s) | 106 µs (23.7 MB/s) | 73 µs | 58 µs |

Across all nine blocks `decode_term` takes 9 to 17% less time and `skip_term` 7 to 24% less. Mapping failures to cborg's offsets (the head check before each typed read) left the Alonzo and Conway timings within about 3% of these, inside run-to-run noise. Per-token dispatch in Python still dominates. Peak RSS of the benchmark process went from 20.9 MiB to 22.1 MiB (the Rust extension module), and the allocations of one decoded mainnet block stayed at 402 KiB.

Module 1.12b measured the strict Conway block decode with typed transaction parts (`benchmarks/block_decode/conway_block_decode.py`): the 460 Conway blocks of the preview fixture chunks 30380-30382 (1,422,044 bytes, 418 transactions), best of five passes, CPython 3.14, one machine. `cbor2pure.loads` of the same bytes (cbor2pure 5.8.0, the 1.1 baseline, run in its own environment) is the reference:

| Decode | Time | MB/s | vs `cbor2pure.loads` |
|---|---|---|---|
| `cbor2pure.loads` (generic term, no checks) | 14.6 ms | 97.6 | 1.0x |
| `skip_term` (well-formedness walk) | 13.3 ms | 106.8 | 0.9x |
| strict block, raw parts (1.12a: header, segments, index checks) | 30.9 ms | 46.0 | 2.1x |
| strict block, typed Conway parts (1.12b) | 95.2 ms | 14.9 | 6.5x |

About 70% of the typed decode is the pycardano fork's `from_cbor` of the bodies and witness sets (cProfile). The typed decode is not yet within 1.14's 20% bound of the baseline; the full-history benchmark of the C2 gate is held with it (milestones, S1/S3/S5, wave K).

#### The C2 gate over the full preview history (M7.1.12, wave R)

Module 1.12's gate walks every block of a preview ImmutableDB that a 10.x Haskell node wrote (chunks 00000-20780, 3,558,963 blocks up to the immutable tip at slot 89,771,093) with vibe's strict codecs, and compares the result with db-analyser 11.2.4 over the same chunks (`python -m vibe.tools.oracle.preview_history`; frozen in `tests/conformance/vectors/serialization/preview-history/`). For each chunk the walker checks the primary index against the secondary entries. For each block it checks the CRC-32, the strict disk decode with every era's part decoders, the header slice, size and hash against the entry, the slot, the `hbPrev` link and block number, `verifyBlockIntegrity` (TPraos for Alonzo, Praos for Babbage and Conway) and the byte-identical re-encoding. For each transaction it checks the TxId over the body's slice, each typed part's original bytes, the `[body, wits, flag, aux]` re-encoding, `sizeTxF` and the output count. Preview hard-forks through Alonzo at epoch 0, so the chain has no Byron, Shelley, Allegra or Mary blocks. M7.1.15 adds a check on every pre-Conway output to the same walk (the 1.15 section below).

| Era (disk tag) | Blocks | First and last slot | Transactions | Outputs | `sizeTxF` total (bytes) | Failures |
|---|---|---|---|---|---|---|
| Alonzo (5) | 13,012 | 0 to 259,180 | 4 | 7 | 4,420 | 0 |
| Babbage (6) | 2,330,997 | 259,215 to 55,814,394 | 4,820,144 | 18,559,703 | 6,842,195,057 | 0 |
| Conway (7) | 1,214,954 | 55,814,440 to 89,771,093 | 1,069,626 | 4,103,660 | 1,561,789,487 | 0 |

Babbage starts in chunk 60 and Conway in chunk 12920. Every per-era counter, and the SHA-256 of the `(blockNo, slot, headerHash)` listing and of the `(blockNo, slot, txs, txBytes, outputs, headerSize, blockSize)` rows, equals db-analyser's (`--show-slot-block-no`, `--show-block-txs-size`, `--count-tx-outputs`, `--show-block-header-size`; Analysis.hs:321-407 at ouroboros-consensus 88ae3dbc). db-analyser prints no TxIds, so the pinned e4 ledger oracle (`decode` kind `tx`) answered a stratified sample of 7,434 transactions (every transaction of the first non-empty block of every 10th chunk, of the first era's chunks, so all four Alonzo transactions, and of the two era-change chunks). Every TxId and re-encoding is vibe's. A `block_txids` op would answer every transaction (held off; milestones, S1/S3/S5).

Throughput of the walk, measured with 14 worker processes on one machine (per process; the speed bound is M7.1.14's, no verdict here):

| Era | Bytes | Strict decode MB/s | Whole walk MB/s (decode and every check) |
|---|---|---|---|
| Alonzo | 13,100,621 | 20.1 | 1.4 |
| Babbage | 8,849,274,845 | 6.0 | 2.8 |
| Conway | 2,611,045,681 | 6.3 | 2.2 |

The walk took 319 s of wall time. db-analyser's four streams took 830 to 1,163 s each, run in parallel. The header checks (KES and VRF crypto in `verifyBlockIntegrity`) are most of the walk's time on small blocks.

#### The PV 11 preview tail (M7.1.12, wave R2)

The gate was run again over a preview ImmutableDB that a cardano-node 11.2.4 extended from the old tip to slot 131,648,911 (chunks 00000-30474, 4,998,033 blocks, tip block 4,998,032). Chunks 00000-20779 are the earlier DB's bytes; the 11.2.4 node appended to chunk 20780, so the whole history was walked again, and db-analyser 11.2.4 (`vibe-devnet-init:11.2.4`, image `sha256:e68ae13f...`) ran its four streams over it again. The tail crosses the van Rossem hard fork (protocol version 11, May 2026). The walk now also splits every row by the major of the protocol version each header announces (`hbProtVer`). The majors interleave for about twenty epochs around each intra-era hard fork, because a node announces its own software's version, so the split is per block. db-analyser prints no version: its rows are bucketed with the walk's `blockNo` to major map.

**Result at the first freeze: vibe refused two blocks Haskell adopted** (fixed by the repin onto fork main 4781d47a, below). Blocks 4,821,137 (slot 127,055,999) and 4,821,415 (slot 127,062,625), both epoch 1470 and major 11, each carry a transaction whose auxiliary data nests metadata lists about 16,050 and 4,000 deep (TxIds `ede279c9...`, a 16,384-byte transaction, and `bf46b724...`). The e4 oracle decodes both, with their TxIds and byte-identical re-encodings. vibe's block-body part decoder and `decode_conway_tx` both refused them: the pycardano fork's metadata decode (`_normalize_immutable`, `_check_metadatum`) recursed once per level and stopped at about 989 levels. This was a block and transaction validity disagreement ([gap](../../specs/gaps/serialization.md#serialization-the-pycardano-forks-metadata-decode-stops-at-pythons-recursion-limit-haskells-has-no-depth-bound), now fixed). Every other block passed every check. The table is the frozen summary since the repin: every row is db-analyser's.

| Era (disk tag) | Blocks (vibe / db-analyser) | First and last slot | Transactions | Outputs | `sizeTxF` total (bytes) | Refused |
|---|---|---|---|---|---|---|
| Alonzo (5) | 13,012 / 13,012 | 0 to 259,180 | 4 | 7 | 4,420 | 0 |
| Babbage (6) | 2,330,997 / 2,330,997 | 259,215 to 55,814,394 | 4,820,144 | 18,559,703 | 6,842,195,057 | 0 |
| Conway (7) | 2,654,024 / 2,654,024 | 55,814,440 to 131,648,911 | 2,381,183 | 8,825,496 | 3,847,293,798 | 0 |

The Alonzo and Babbage rows are byte for byte the earlier freeze's, and `--pre-conway --check` gives 0 differences. Per header major (every digest equal to db-analyser's in each major; at the first freeze db-analyser's rows of the two refused blocks, 19 transactions, 36 outputs and 51,114 bytes, had no major and major 11 had 739,398 blocks):

| Major | Blocks | Eras | First block (slot, epoch) | Last block (slot, epoch) | Transactions | Outputs | `sizeTxF` total (bytes) |
|---|---|---|---|---|---|---|---|
| 6 | 12,952 | Alonzo | 20 (400, 0) | 13,011 (259,180, 2) | 0 | 0 | 0 |
| 7 | 21,757 | Alonzo 60, Babbage 21,697 | 0 (0, 0) | 88,801 (1,899,617, 21) | 2,850 | 6,734 | 3,719,240 |
| 8 | 1,419,196 | Babbage | 13,012 (259,215, 3) | 2,344,008 (55,814,394, 645) | 3,848,570 | 13,340,223 | 5,214,741,911 |
| 9 | 1,132,282 | Babbage 889,550, Conway 242,732 | 720,261 (16,273,085, 188) | 2,645,975 (64,195,073, 742) | 1,149,848 | 5,953,028 | 1,843,885,893 |
| 10 | 1,667,855 | Babbage 554, Conway 1,667,301 | 2,234,093 (52,873,445, 611) | 4,372,303 (114,562,573, 1325) | 1,490,410 | 5,449,237 | 2,173,533,395 |
| 11 | 739,400 | Conway | 4,200,964 (109,853,590, 1271) | 4,998,012 (131,648,510, 1523) | 707,105 | 2,627,702 | 1,450,298,105 |
| 12 | 4,591 | Conway | 4,259,486 (111,472,002, 1290) | 4,998,032 (131,648,911, 1523) | 2,548 | 8,282 | 3,314,731 |

The first major-11 header is block 4,200,964 (hash `4c7dd0a5b34c250a0fd7f9f5354dca2315ff1d8d8127e244292145cc0da9c4ae`, chunk 25429), the last major-10 header block 4,372,303 (`b1ee2a23...`) and the first major-12 header block 4,259,486 (`990f4404...`). Minor versions in the tail run up to 5,849,153; `ProtVer`'s minor is a `Word32` in Haskell and in vibe, and every header decodes. The e4 oracle sample grew to 10,390 transactions (the earlier 7,434 unchanged) with Conway protocol-version strata: per major 6 of 7, 4,410 of 8, 1,861 of 9, 2,593 of 10, 1,424 of 11 and 96 of 12. Every TxId and re-encoding is vibe's. The previously failing 4,985-block bootstrap set (about 4.3 million blocks deep) lies wholly below the new tip, so the walk covers it: every block below 4,821,137 decodes.

With the fork's two helpers made iterative (a local fork patch; the fork's own 8,945 tests pass on it, and 40,000 generated metadata items and 20,000 nested values give the recursive helpers' results), the whole walk agrees with db-analyser: 4,998,033 blocks and 7,201,331 transactions, 0 refusals, every per-era and per-major counter and digest equal (major 11: 739,400 blocks). The two deep transactions decode with Haskell's TxIds. The patch merged as theeldermillenial/pycardano#24; vibe pins fork main at the #25 merge (4781d47a) since wave R2, and the summary is frozen again from a fresh walk (656 s on 14 processes): 4,998,033 blocks, 7,201,331 transactions, 0 refusals, 0 link breaks, every per-era, per-major and whole-chain counter and digest db-analyser's, and the vibe sample's digest unchanged (so the e4 oracle sample stands). `test_preview_history_gate_holds` and `test_deep_metadata_transaction_decodes_as_haskells` pass; their strict xfails are deleted.

The walk took 514 s of wall time with 14 processes (strict decode: Alonzo 23.3, Babbage 6.4, Conway 6.4 MB/s per process; whole walk 1.6, 2.1 and 2.3 MB/s; no verdict, M7.1.14's bound). db-analyser's four streams took 1,078 to 1,492 s each, in parallel.

#### Slicing transaction parts (m7.1.12c)

A transaction part kept as a raw slice (`block_body.raw_item`, `RAW_TX_PARTS`, `SegWitTx.from_tx_bytes`, `AlonzoSegWitTx.from_tx_bytes`) is cut with `Decoder.skip_well_formed` (RFC 8949 well-formedness), not with `skip_term` (cborg `decodeTerm`). Haskell cuts each part with `withSlice` over the era's typed decoder, and plutus-core `decodeData` reads a bignum over an indefinite byte string, which `decodeTerm` refuses and which plutus-core writes for every integer above 64 bytes (`c2 5f 58 40 ... ff`). `skip_term` stays where Haskell itself runs `decodeTerm` (raw `Term` fields). The regression is the preview Babbage block at slot 7995211 (`tests/ledger/eras/test_chunked_bignum_slices.py`; the gap entry "block-body transactions are kept as their parts' original bytes", "The slice rule").

### MemoBytes, the encoder and the Coders

Module 1.3 fills the `MemoBytes` contract and adds the encoding half of `cardano-ledger-binary`, which every later codec writes with.

| vibe module | Haskell counterpart | What it does |
|---|---|---|
| `binary/memo_bytes.py` (`MemoBytes`, `decode_memoized`, `mk_memoized`, `memo_bytes`, `decode_memo_bytes`, `hash_annotated`) | `Cardano.Ledger.MemoBytes.Internal`, `Cardano.Ledger.Hashes` (`SafeToHash`, `HashAnnotated`) | A decoded value and the exact bytes it was decoded from (`decode_memoized` takes them with `with_slice`, the `decodeMemoized` of `Internal.hs:302-306`). `safe_hash()` is Blake2b-256 of those bytes; re-encoding writes them back unchanged (`encodePreEncoded`). The bytes are always a `bytes` copy (`mkMemoBytesForce`), so a memo never keeps a block buffer alive. `Eq` compares bytes and value, `Ord` bytes first, `contents_eq` values only, as in Haskell. |
| `binary/encoder.py` (`Encoder`, `serialize`, `serialize_encoding`) | `Cardano.Ledger.Binary.Encoding`, `Encoding.Encoder`; cborg `Codec.CBOR.Write` | Range-checked token writers (`encode_word8` .. `encode_int64`, `encode_integer` with tag 2/3 bignums outside 64 bits, the three float widths with cborg's single NaN `f9 7e00` (a half rounds double -> float32 -> half, because `encodeFloat16` takes a `Float`: GHC's `double2Float`, then cborg's `floatToWord16`), simple values, tags) on `cbor2.CBOREncoder` from the cbor2 6.x fork (tech decision B2), and the version-gated container encoders. `encode_map`/`encode_set` stream a map or set that already scans in the requested `Ord` (a store-held `StateMap`/`StateSet`, the `OrderedMap`/`OrderedSet` protocols) instead of sorting a copy, and `encode_map_ascending` writes `n` entries from an ascending stream (the UTxO table), as `Map.foldMapWithKey` walks a map (Encoder.hs:397-408). `encode_term` is cborg's `encodeTerm`, iterative. Since M7.4.1b it is the ledger's only encoder: the interim `ledger/core/_encoder.py` (`Enc`) is deleted. |
| `binary/coders.py` | `Cardano.Ledger.Binary.Coders` (`Encoding.Coders`, `Decoding.Coders`) | `Rec`/`RecD`, `Sum`/`SumD`/`Summands`, `Keyed`/`SparseKeyed` with `field`, `ofield`, `field_guarded`, `invalid_field`, `Key`, `Omit`, `OmitC`, `Emit`, `Tag`/`TagD`, `ApplyErr`, `MapE`/`MapD`, `ToGroup`/`FromGroup`. The field count comes from the coder chain (`gsize`, `hsize`), so a record's length cannot drift from its fields. |
| `binary/group.py` | `Cardano.Ledger.Binary.Group` | `CBORGroup` and the `EncCBORGroup`/`DecCBORGroup` protocols: fields written inline in an enclosing list (the operational certificate inside a header body). |

The encoder's version gates:

| Encoder | v < 2 | v 2-8 | v 9+ |
|---|---|---|---|
| `encode_map` | definite | definite up to 23 entries, else indefinite | same as 2-8 |
| `encode_set` | tag 258, definite | no tag, the 23-entry rule | tag 258, the 23-entry rule |
| `encode_list` | indefinite | the 23-entry rule | same as 2-8 |
| `encode_seq`, `encode_foldable_encoder` | the 23-entry rule | same | same |
| `encode_ratio` (`Rational`) | `[n, d]` | `[n, d]` | tag 30, `[n, d]` |

Two Coders rules are easy to get wrong and are checked against the oracle. `RecD` reads its list header and checks the field count *before* decoding the fields (`decodeRecordNamed "RecD" (const n) (pure ...)`, Decoding/Coders.hs), so an indefinite-length record fails with `Excess terms in array` unless it has no fields, while a `Summands` sum may be indefinite. And a `RecD` nested as a field adds no list of its own: its fields are inlined into the enclosing record.

### Three block encodings

| Where | Encoding | Haskell |
|---|---|---|
| ImmutableDB / VolatileDB | `[tag, era_block]`, tag 0 = Byron EBB, 1 = Byron, 2 = Shelley ... 7 = Conway, 8 = Dijkstra | `encodeDiskHfcBlock` / `decodeDiskHfcBlock` |
| Block-fetch (N2N), local chain-sync (N2C) | the disk encoding wrapped in CBOR-in-CBOR (tag 24) | `wrapCBORinCBOR (encodeDiskHfcBlock ccfg)` |
| Chain-sync headers, tx-submission (N2N and N2C) | `NS`: `[era_index, payload]`, 0 = Byron ... 6 = Conway, 7 = Dijkstra; Shelley-based headers and transactions are CBOR-in-CBOR inside | `encodeNS` via `dispatchEncoder` |

The envelope codecs in `serialization/cardano_block.py` never judge the era block with
`decodeTerm` rules (m7.1.12c). Haskell has no envelope-only block decoder: its
`decodeDiskHfcBlock` runs the era's typed decoder, and that decoder accepts what
`decodeTerm` refuses. The real case is plutus-core's bignum over indefinite byte chunks
(`c2 5f 58 40 ... ff`), which `encodeInteger` writes for a Plutus integer of more than
64 bytes. The preview Babbage block at slot 7995211 carries two of them in a redeemer.
So the lazy `decode_disk_block` slices the era block with `CborReader.skip_well_formed`.
`encode_disk_block` walks the items of an indefinite-headed (`0x9f`) era block the same
way and writes them back under a definite head, as `encodeShelleyBlock = toEraCBOR @era`
does from the memoised parts (Shelley/Ledger/Block.hs:314-318). Before this change a
received `0x9f`-headed copy of that block passed `decode_disk_block_strict` but raised
`DeserialiseFailure 1828 "expected integer"` at the VolatileDB put. `skip_well_formed`
reports input that ends inside the item where cborg does: it walks the item's tokens
again and fails at the token the input is cut in, not at the item's start. That keeps
the frozen truncation rows exact (for example `disk/Byron_regular/truncated` at 861).
`binary_block_info` still uses `skip_term` over the header, because no header Haskell
accepts holds a bignum. The evidence is
`tests/serialization/test_cardano_block_bignum_datum.py`, checked against 757 frozen
verdicts of the pinned 11.2.4 ledger oracle. The rows cover the real block, its
`0x9f`-headed copy, a synthetic variant with such a bignum also in a witness datum,
cuts of the block, and cuts of a copy whose metadata text is invalid UTF-8 (cut past
that text, Haskell and vibe fail at the text with `invalid UTF8`, not at the cut). Each
row checks the verdict, the error offset, the header hash and Haskell's re-encode.
Because the lazy decode no longer applies `decodeTerm` rules, it also passes an era
block whose text is invalid UTF-8 when the input is whole; every Haskell era decoder
refuses that text (cborg `decodeString`). This is the envelope-only contract (it judges
no era payload); `decode_disk_block_strict` gives Haskell's verdict.

### Byron blocks (m7.2.13a)

The Byron block decoders are ported module by module, outside the contract table (they carry no `__haskell_api__`):

| vibe module | Haskell counterpart (cardano-ledger `eras/byron/ledger/impl`, ouroboros-consensus-cardano `src/byron`) |
|---|---|
| `ledger/eras/byron/binary.py` | `Cardano.Ledger.Binary.Decoding.Drop`, `decodeNestedCbor*`, the canonical primitives, `Cardano.Chain.Common.CBOR` (`decodeCrcProtected`); it re-exports the binary layer's `Buildable DecoderError` (`build_decoder_error`) |
| `ledger/eras/byron/crypto.py` | `Cardano.Crypto.Hashing` (`AbstractHash`), `Cardano.Crypto.Signing` (keys and signatures, redeem keys), `ProtocolMagicId` |
| `ledger/eras/byron/chain/{common,slotting,utxo,delegation,update,ssc}.py` | `Cardano.Chain.{Common,Slotting,UTxO,Delegation,Update,Ssc}` |
| `ledger/eras/byron/chain/block/{header,body,proof,boundary,block}.py` | `Cardano.Chain.Block.{Header,Body,Proof,Boundary,Block}` (`decCBORAHeader`, `decCBORABoundaryHeader`, `decCBORABlock`, `decCBORABoundaryBlock`, `decCBORABlockOrBoundary`) |
| `consensus/byron/serialisation.py` | `Ouroboros.Consensus.Byron.Ledger.{Block,Serialisation}`, `Byron.Node.Serialisation`, `Storage.Serialisation` (`GenDepPair`) |

They run at `byronProtVer` (1) and check structure only: no signature, witness or body proof is verified, as in Haskell. `register_byron_codecs(ByronCodecConfig(epoch_slots))` installs them in the strict codecs; `run_node` registers its Byron genesis's epoch size once at boot (m7.2.13b), with the HFC codecs and with the storage adapter (`register_byron_codec_config`), so the ImmutableDB and VolatileDB parse Byron chunks and block files as Haskell's do. Evidence: the Byron consensus goldens round-trip with the example's slot, block number and hash; the Byron ledger goldens of every block part decode in full; all 101 Byron rows of the envelope oracle table give the 11.2.4 node's verdict through the strict codecs (`packages/vibe-cardano/tests/{consensus/test_byron_serialisation.py,ledger/eras/byron/test_chain_block.py,serialization/test_cardano_envelopes.py}`); 46 preprod Byron blocks written by the 11.2.4 node, and 3,598 corrupted copies of their chunks replayed against db-analyser, check the storage side (m7.2.13b, `packages/vibe-cardano/tests/storage/{immutable_db/test_byron_chunks.py,volatile_db/test_byron_blocks.py}`). The open points (the canonical-primitive and `decodeCrcProtected` failure texts, the process-wide epoch size) are in the [gap analysis](../../specs/gaps/serialization.md).

The legacy `serialization/block.py` and `serialization/transaction.py` decoders stay until module 1.14 (legacy-serialization-removal) deletes them; new code imports the contracts above.

**Part 1.14a (VNODE-714): dead code out, importers frozen.** Everything in the three legacy modules that no src path reaches is gone, with the tests that only exercised it: `transaction.py`'s bytes-level `decode_block_body` and `decode_block_transactions`, and `legacy_cbor`'s `canonical` encoding and its unused re-exports (`CBORDecodeError`, `CBOREncodeError`, `CBORPreEncoded`, `CBORSimpleValue`, `undefined`). What remains is live: `decode_block_body_from_array` and its helpers (`peer_manager.py`, `replay.py`), the three header decoders and `block_hash` (`select_view_bridge.py`, `chaindb.py`, `peer_manager.py`, `run.py`, `mithril.py`), and `legacy_cbor` as the legacy modules' codec. Each of those re-encodes a decoded value to hash it, where Haskell hashes the bytes it decoded (`txIdTxBody`, Core.hs:674-675; Praos `headerHash`, BlockHeader.hs:169-172; both `hashAnnotated` over `MemoBytes` `originalBytes`, MemoBytes/Internal.hs:200), so the findings they carry (STOR-IV-5, CPH-17, LTX-6, EPOCH-07, SER-1, SER-2, SER-12, SER-16, SER-M2, CRYPTO-5, CRYPTO-6, EVID-MISS-2, BHFC-1's network residual) stay open until their owners' cutovers land. 1.14a is an enabler, not a cutover, so it needs no `m7.int.c3` rehearsal. `packages/vibe-cardano/tests/binary/test_forbidden_imports.py` keeps the deleted names out (imports and attribute use) and freezes the 60 files that reach the three modules (25 under `src/`): the set may only shrink, and a file that stops importing must leave the table. Mutation checks: re-adding a deleted re-export fails `test_deleted_legacy_names_are_gone`, a new importer in a rebuilt module fails `test_legacy_serialization_importers_only_shrink`, and the scanner sees all nine import spellings it is tested with.

### Conway certificates, votes and proposals (m7.1.9)

The decoders behind the Conway body's keys 4 (certificates), 19 (voting procedures)
and 20 (proposal procedures) are vibe's, through `vibe.cardano.binary`, and build the
vibe dataclasses in `ledger/eras/conway/tx_cert.py` and
`ledger/eras/conway/governance/procedures.py`. Each takes the caller's `Decoder` at the
caller's version.

| vibe function | Haskell counterpart (cardano-ledger at the 11.2.4 pin) |
|---|---|
| `decode_conway_tx_cert` | `DecCBOR (ConwayTxCert era)` and `conwayTxCertDelegDecoder` (`Conway/TxCert.hs:720-778`); tags 0 to 4 are `shelleyTxCertDelegDecoder` and `poolTxCertDecoder` |
| `state_codec.dec_stake_pool_params_flat` | `decodeStakePoolParamsFlat` (`State/StakePool.hs:731`), the pool registration payload |
| `decode_voter`, `decode_voting_procedure`, `decode_voting_procedures` | `DecCBOR Voter`, `VotingProcedure`, `VotingProcedures` (`Conway/Governance/Procedures.hs:384, 495, 447`) |
| `decode_proposal_procedure`, `decode_gov_action` | `DecCBOR (ProposalProcedure era)`, `DecCBOR (GovAction era)` (`Procedures.hs:567, 935`) |

The leaves are shared with the governance state codecs: `_wire.py`'s anchor, vote,
`GovActionId`, constitution and `DRep` decoders, m7.4.2's `PParamsUpdate.decode`,
m7.4.1's `UnitInterval`, `Url` and `ProtVer` codecs, m7.1.4's credential and account
address decoders. Set and map order, and the duplicate rules, are
`decodeSetLikeEnforceNoDuplicates`/`decodeMapLikeEnforceNoDuplicates` at version 9 and
later. The body's non-empty guards and the `OSet` for keys 4 and 20 are m7.1.11's `decode_body_field`.

Checked by `packages/vibe-cardano/tests/ledger/eras/conway/test_certs_governance.py`
against `packages/vibe-cardano/tests/ledger/golden/certs_governance.oracle.jsonl`, which
the pinned 11.2.4 ledger oracle wrote (`python -m vibe.tools.oracle.certs_governance_vectors`):

- **Oracle differential:** 121 cases (64 accepted, 57 refused) at versions 9, 10 and 11,
  each answered through the oracle's `txbody` and `tx` kinds: same verdict, same
  offset, and Haskell's whole text except where a leaf decoder another module owns words
  it differently ([gap](../../specs/gaps/serialization.md#serialization-conway-certificate-vote-and-proposal-decode-failures-same-verdict-and-offset-some-texts-differ)).
  The pycardano fork's whole-transaction decode gives the same verdict on every row.
- **Corpora:** every certificate, vote and proposal of the fork's 400 accepted Conway
  vectors (107 certificates, 18 votes, 62 proposals), cardano-ledger's Conway golden
  `tx.cbor` (19, 3, 7), the 493 `apply_tx.jsonl` transactions and the 418 preview chunk
  transactions decodes and equals the fork's value, converted field by field; the 291
  refused fork rows whose failure lies inside these fields are refused by vibe too.
- **Goldens:** the gov-state goldens `queryProposals` and `queryRatifyState` decode and
  re-encode byte for byte (their strict xfails are gone); the `pparams.json` and
  `pparams-update.json` Conway goldens encode as the oracle's `encode` op writes them.
- **Mutations:** eight mutants of the decoders' key branches (the record-sum size
  check, the 128-byte `Url` bound, a 32-byte pool metadata hash, duplicate map keys,
  `DRep` tag 4, the voter tag 5 refusal, the empty inner vote map, the hard-fork
  version bound) each fail the rows they must fail.

The encoder is `governance/_wire.py`'s `encode_conway_tx_cert`, a writer on the
caller's `Encoder` (`enc_tx_cert` gives the bytes at version 9). It is ported from
`EncCBOR (ConwayTxCert era)` (`Conway/TxCert.hs:783-787`), `EncCBOR ConwayDelegCert`
(`Conway/TxCert.hs:491-537`), `encodeShelleyDelegCert` and `encodePoolCert`
(`Shelley/TxCert.hs:477-497`) and `EncCBOR ConwayGovCert` (`Conway/TxCert.hs:647-673`).
A registration or unregistration without a deposit, and a stake-only delegation, take
their Shelley tags 0, 1 and 2. The pool registration writes the flat pool parameters
from `state_codec.stake_pool_params_flat_encoding` (`withStakePoolParamsFlatEncoding`,
`State/StakePool.hs:701-725`): 9 fields, or 10 from version 12 when the pool has a
BLS key. Checked by `packages/vibe-cardano/tests/ledger/eras/conway/test_tx_cert_encoder.py`
against bytes Haskell's encoder wrote:

- **Goldens:** each of the 19 certificates of the Conway golden `tx.cbor` (written at
  version 9) and the 1644 of `translations.cbor` (100 generated transactions written at
  version 11) is decoded and written again, byte for byte. Between them they hold every
  constructor (tags 0 to 4 and 7 to 18), both anchor forms, and pools with more than 23
  owners and relays (the indefinite-length forms).
- **Round trip:** the 111 certificates of the fork's accepted Conway vectors decode back
  to the same value. 65 come back byte for byte; the other 46 are hand-made forms the
  decoder accepts and the encoder does not write (indefinite arrays, a margin not in
  lowest terms, an owner set without tag 258).
- **UTXOW:** a `MissingRedeemers` of a certifying purpose is one of the items of
  Haskell's frozen `ApplyTxError` bytes on all 48 scripts-needed cases that report one
  (`tests/conformance/differential/tx/test_scripts_needed_oracle.py`).
- **Mutations:** six mutants (the tag 12 and 13 lengths, the null anchor, the pool
  array length, the retirement epoch, the Shelley-form match) each fail these tests.

### Conway transactions (m7.1.11)

A Conway transaction is decoded by the pycardano fork's `Tx.from_cbor` at the decoder's
version (design D-I1). `ledger/eras/conway/tx.py` and `tx_body.py` are views over that
facade value, named as Haskell names them. They add what the fork lacks.

| vibe | Haskell counterpart (cardano-ledger at the 11.2.4 pin) |
|---|---|
| `decode_conway_tx`, `ConwayTx` | `DecCBOR (AlonzoTx era)`, 3 or 4 items, the flag optional (`Alonzo/Tx.hs:577-604`); `MkConwayTx` (`Conway/Tx.hs:64-67, 152-153`) |
| `ConwayTx.tx_id`, `ConwayTxBody.tx_id` | `txIdTx`/`txIdTxBody`: Blake2b-256 of the body's `originalBytes` (`Core.hs:671-675`) |
| `ConwayTx.size` | `sizeAlonzoTxF`, the size of `toCBORForSizeComputation`: a 3-item list without the flag (`Alonzo/Tx.hs:377-385, 485-496`; `Conway/Tx.hs:88`) |
| `ConwayTx.aux_data_hash` | `hashTxAuxData` over the original bytes (`Core.hs:506-507`) |
| `ConwayTx.to_cbor` | `toCBORForMempoolSubmission`: always 4 items, the flag included (`Alonzo/Tx.hs:530-566`) |
| `conway_tx_body_view`, `ConwayTxBodyRaw` | `DecCBOR ConwayTxBodyRaw` (`Conway/TxBody.hs:182-291`): keys 4, 19 and 20 through m7.1.9's decoders with the `fieldGuarded` non-empty checks and the `OSet` keep-first rule; outputs as m7.1.8's `SizedTxOut`; absent fields as `basicConwayTxBodyRaw` |
| `decode_conway_gen_tx_payload`, `decode_conway_gen_tx_id_payload` | the Conway `GenTx`/`GenTxId` payloads (`mkShelleyTx`: the tag-24 bytes decoded in full at `eraProtVerLow`); m7.1.13 registers them in its `GenTx` codecs |

The bytes handed to the fork are found with `CborReader.skip_well_formed` (RFC 8949
well-formedness only, folded into m7.1.1's reader). `skip_term` follows cborg's
`decodeTerm`. That rule set refuses a bignum over indefinite byte chunks, which
plutus-core's `decodeData` accepts, so the oracle rows with such a datum showed the
difference. On input that ends inside the item, `skip_well_formed` fails at the
offset cborg's typed decoder reports, at the token the input ends in (m7.1.12c).

Checked by `packages/vibe-cardano/tests/ledger/eras/conway/test_conway_tx.py` against
`packages/vibe-cardano/tests/ledger/golden/conway_tx.oracle.jsonl`, which the pinned
11.2.4 ledger oracle wrote (`python -m vibe.tools.oracle.conway_tx_vectors`; `--check`
regenerates identically):

- **Probes:** 320 encodings, all at version 9. They cover the review's probe list, the
  transaction forms, `PlutusCore.Data` rules in the four places a transaction holds
  data (inline datum, witness datum, redeemer list and map; PLU-M3), the witness set and
  auxiliary data, and five tags around six ledger values. The wave I review added 8: a
  null under an optional body, collateral-return or auxiliary-data key.
- **Mutations:** 1000 distinct mutations of 51 Haskell-written transactions, drawn by
  Hypothesis from a fixed seed. Byte edits, tx-level edits and body-key edits.
- **Preview:** the 418 Conway transactions of the preview chunks 30380-30382.
- **Witness** (M7.1.10b, checked by `test_tx_wits.py`): 119 rows asked of the e4 image
  (the e3 image gives the same answers on the whole file): the `WitVKey` and
  `BootstrapWitness` field sizes, counts and byte-string forms, the non-empty and
  duplicate rules, the redeemer and datum forms, and 13 native scripts (the `RequireMOf`
  count at the `Int` bounds, slots at the `Word64` bounds and negative, 2000 and 15,000
  deep) in each of the five places a Conway transaction carries one: witness key 1,
  the Allegra and Alonzo auxiliary data, an output's and the collateral return's
  reference script, plus 6 rows (wave K review) of the heads around a reference script:
  tag 24 at an 8-byte head and tag 24 around indefinite-length bytes.
  `decode_conway_tx` decodes those keys a second time with vibe's decoders over the
  original bytes, so all 119 rows agree (the 10 deep-script rows were strict xfails until
  the repin onto fork main 796d8a8, pycardano PR #22). Since that repin the ten mutants
  that each remove one of the vibe-side checks change no verdict: the fork refuses the
  same rows itself, so those checks are a second layer (the S1/S3/S5 cleanup row).
- **Inside a block** (M7.1.10c, checked by `test_conway_block.py`): the same classes
  placed inside four real Conway transactions of the preview chunks, 148 rows of
  `conway_block.oracle.jsonl` (group `part-mutation`, kind `disk-block`, e4 image):
  the out-of-range and deep native scripts at witness key 1, in the auxiliary data and
  in a reference script, the chunked `WitVKey` and `BootstrapWitness` fields, the
  auxiliary data under tags 258, 260 and 55799, and tag 55799 around the witness set.
  `decode_disk_block_strict` gives Haskell's block verdict on 124 (56 accepted, 92
  refused in all), and on the 24 deep-script rows too since the repin onto fork main
  796d8a8. Switching off the part decoders' second decode, or the body's
  reference-script check, changes no verdict since that repin.
- **Real-chain `script_data_hash`** (M7.1.10b, wave R2, checked by `test_tx_wits.py`):
  the 184 Plutus transactions of the preview chunks (epoch 1519, all PV 11 headers).
  Vibe's `mk_script_integrity_tx` gives every body's key 11. It uses the languages
  `st_ann_tx_fields` finds over Haskell's UTxO and the cost models of epoch 1519's
  `PParams`, both frozen in `tests/conformance/vectors/ledger/preview-epoch-1519-script-data-hash`.

```mermaid
flowchart LR
  DBA["db-analyser 11.2.4<br/>snapshot at slot 131,241,582"] -->|tables| DEC["decode_snapshot_tables<br/>3,205,905 entries"]
  DEC -->|"EncCBOR UTxO, SHA-256"| EQ{"= oracle utxo_sha256"}
  DEC -->|"228 spent, collateral<br/>and reference outputs"| SW
  ORA["e4 oracle digests<br/>epoch 1519 snapshot"] -->|pparams_cbor| SW["st_ann_tx_fields<br/>mk_script_integrity_tx"]
  SW -->|"184 of 184"| K11["body key 11"]
```

Every accepted row has Haskell's TxId, re-encoding, `sizeTxF` and auxiliary-data hash,
and every refused row is refused. No row of `test_conway_tx.py` is a strict xfail since
the repin onto fork main 796d8a8 (pycardano PRs #20 to #22; 41 at the 049db84 pin, 53
before M7.1.10b), each one was a fork defect ([gap](../../specs/gaps/serialization.md#serialization-the-pycardano-fork-refuses-deep-plutus-data-and-takes-tags-cbor2-resolves-itself);
the review's 8 null-key rows: [gap](../../specs/gaps/serialization.md#serialization-the-pycardano-fork-read-a-null-under-an-optional-map-key-as-an-absent-field)).
At that pin all 1730 build rows agree, the 8 review rows included. Also checked: the
fork's 1500 frozen verdicts (400 accepted and 923 refused Conway rows agree, with
TxIds; 177 pre-Conway rows are M7.1.15's), m7.1.6's 127 Conway rows (of its 151) wrapped in a transaction,
the Conway `GenTx` golden whose TxId is `GenTxId_Conway`, the typed body of the
`tx.cbor` golden (19 certificates, 3 voters, 7 proposals), and six mutants of the
original-bytes rules.

### Shelley to Babbage transactions (m7.1.15a)

Each pre-Conway era decodes its transactions as its own Haskell decoder does, at its
`eraProtVerLow` (Shelley 2, Allegra 3, Mary 4, Alonzo 5, Babbage 7). The same decoders
serve the `GenTx` registry (indices 1-5) and the eras' block `TxPartDecoders`. They are
registered when `serialization/gentx.py` and `ledger/eras/block.py` are imported. This
matters to the mempool even with a Mithril start: `matchTx` re-encodes a Babbage
`GenTx` and decodes it as Conway, so a Babbage transaction that vibe accepts and
Haskell's Babbage decoder refuses is a tx-validity disagreement.

The fork's part decoders (design D-I1) are shared by every era and gated by version,
so they allow more than one era's own table. `EraTxRules` (in `shelley/tx.py`) holds
what each era adds, and `_body_shape`, `_wits_shape` and `_aux_shape` check it over the
raw map before the fork decodes the same bytes:

```mermaid
flowchart LR
    raw["tx bytes"] --> env["envelope: ShelleyTx 3 items (RecD)<br/>or AlonzoTx 3/4 items (flag optional)"]
    env --> body["body map"] --> rules["EraTxRules: SparseKeyed keys,<br/>required keys, null rule, Allegra unit mint,<br/>coin-only outputs, certificates 5/6"]
    env --> wits["witness map"] --> wrules["witness keys, Plutus language<br/>per era (mkPlutusScript)"]
    env --> aux["aux data"] --> arules["forms per era,<br/>tag 259 guardPlutus"]
    rules --> fork["pycardano fork from_cbor<br/>at eraProtVerLow"]
    wrules --> fork
    arules --> fork
    fork --> tx["ShelleyTx / AlonzoTx<br/>(original bytes: TxId, size, to_cbor)"]
```

| vibe | Haskell counterpart (cardano-ledger at the 11.2.4 pin) |
|---|---|
| `decode_shelley_tx`, `ShelleyTx` (Shelley, Allegra, Mary) | `DecCBOR (Annotator (ShelleyTx l era))`: `RecD` of exactly 3 items, aux by `decodeNullStrictMaybe` (`Shelley/Tx.hs:185-197`); `EncCBOR`, the parts' original bytes (`:294-303`) |
| `decode_alonzo_tx`, `AlonzoTx` (Alonzo, Babbage) | `DecCBOR (Annotator (AlonzoTx l era))`: 3 or 4 items, the flag found by `peekTokenType` (`Alonzo/Tx.hs:577-604`); `toCBORForMempoolSubmission` (`:540-564`); `sizeAlonzoTxF` without the flag (`:485-496`) |
| `SHELLEY.body_keys`, `required` | `boxBody` of `ShelleyTxBodyRaw`, keys 0-7, ttl (3) required (`Shelley/TxBody.hs`) |
| `ALLEGRA`, `MARY` | `AllegraTxBodyRaw` keys 0-9, ttl optional; Allegra's key 9 is `()` (`decodeNull`, so `9: null` decodes); Mary's key 9 is the mint (`Allegra/TxBody.hs`, `Mary/TxBody.hs`) |
| `ALONZO`, `BABBAGE` | `bodyFields` of `AlonzoTxBodyRaw` {0-9, 11, 13, 14, 15} and `BabbageTxBodyRaw` (+16, 17, 18) (`Alonzo/TxBody.hs:472-498`, `Babbage/TxBody.hs`) |
| `_sparse_keys` | `decodeSparse` / `applyField`: `duplicateKey`, `invalidField` ("(Int,Void)"), `unusedRequiredKeys` (`Coders.hs:545-581, 634-654`) |
| null rule | no body field decoder accepts `null`: each reads its own type (Allegra's `()` aside) |
| `coin_only` | `Value era = Coin` in Shelley and Allegra: `decodeWord64` refuses `[coin, multiasset]` |
| `wits_keys`, `unsupported_plutus_wits` | `ShelleyTxWitsRaw` keys 0-2; `AlonzoTxWits` keys 0-7, where `mkPlutusScript` refuses a PlutusV2 script in Alonzo and a PlutusV3 script in Babbage, per element (an empty list decodes) (`Alonzo/TxWits.hs:668-693, 748-781`) |
| `aux_forms`, `AUX_PLUTUS_KEYS` | Shelley: a metadata map; Allegra and Mary: also `[metadata, scripts]`; Alonzo on: also tag 259, whose `guardPlutus` checks each language's version before its value (`Alonzo/TxAuxData.hs:261-300`) |
| `PreConwayTxBody.tx_id` | `txIdTxBody`: Blake2b-256 of the body's original bytes |
| `_native_scripts`, `_check_ref_script`, `BABBAGE.ref_scripts` (wave K review) | every native script through `dec_timelock`: Allegra's `Timelock` (`Allegra/Scripts.hs:246-287`) and Shelley's `MultiSig` (`Shelley/Scripts.hs:271-285`), whose `RequireMOf` count is an `Int` and slots `Word64`, at witness key 1, in `[metadata, scripts]` and in tag-259 key 1; Babbage's key-3 reference script as `decodeCIC` reads it (`Babbage/TxOut.hs:778-785`: `decodeNestedCborBytes`, any tag head, definite bytes). The pinned fork takes the out-of-range integers; checked by `test_pre_conway_native_scripts.py` (97 oracle rows) |

Genesis delegation and MIR certificates (key 4, tags 5 and 6) and the protocol-parameter
update (key 6) are the fork's decoders since the M7.1.4e repin onto fork main 049db84
(pycardano PR #18: `DecCBOR (ShelleyTxCert era)` tags 5 and 6, `TxCert.hs:524-535`;
`DecCBOR (Update era)` and `ProposedPPUpdates`, `PParams.hs:269-271, 292-313`, over each
era's `PParamsUpdate`). The table walk reads both keys as raw items; before the repin it
raised `NotImplementedError` (no verdict) for them.

vibe also decodes the certificates field by field itself, as Conway's `decode_conway_tx_cert`
does (M7.1.15, branch `m7.1.12-m7.1.15-txid-freeze`): `ledger/eras/shelley/tx_cert.py`
ports `DecCBOR (ShelleyTxCert era)` (`decodeRecordSum "ShelleyTxCert"`, `TxCert.hs:518-537`:
the delegation and pool decoders Conway shares, the genesis delegation's three hashes, the
MIR certificate with its pot, target and `DeltaCoin` integers, and `invalidKey` naming the
decoder version's era). `test_pre_conway_certs.py` runs it on key 4 of the fork's frozen
verdicts at versions 2 to 8: the 326 certificates of the 536 accepted transactions equal
the fork's, and the 195 rows Haskell refuses inside key 4 fail at Haskell's offset with
Haskell's text, but for 9 unknown credential tags inside MIR maps, whose text is the
known role-blind credential gap ([gap](../../specs/gaps/serialization.md#serialization-credentials-are-pycardanos-role-blind-records-haskells-roles-are-phantoms)).
The decoder runs over the whole transaction, as Haskell's does: a record short of its
fields reads on into the witness set and fails there.

A CBOR `TxOut` in a pre-Babbage ledger state (`ledger_state_codec._dec_cbor_tx_out`) is the
era's body output decoder at the state's version, since `decShareCBOR` of `ShelleyTxOut`
and `AlonzoTxOut` falls back to the `decCBOR` the body runs on key 1. Over the frozen
corpus every output of a Shelley to Alonzo transaction Haskell accepts decodes there to
the transaction decoder's output, and every output inside which Haskell's decoder failed
is refused (`test_the_state_tx_out_decoder_is_the_body_outputs`).

Checked by `packages/vibe-cardano/tests/ledger/eras/test_pre_conway_tx.py` against two
files the pinned 11.2.4 oracle wrote (`python -m vibe.tools.oracle.pre_conway_tx_vectors`).
The frozen rows' answers are the pinned oracle's (the amd64 e7 build since the M7.1.15 re-freeze, whose `decode` op is e4's; `test_frozen_vectors_are_the_live_oracles`).
The mutation corpus was a Hypothesis `@seed` draw, and in a fresh worktree (wave R) it
drew a different corpus (3,302 of 5,805 rows differ in name and patch): Hypothesis mixes
integer constants it finds in the loaded local modules into its choices
(`_get_local_constants`). Since M7.1.15 the draw is `random.Random` from each era's seed,
over the whole era `tx.cbor` goldens (their update and genesis-delegation and MIR
certificates included), and `test_the_frozen_mutations_are_the_generators` redraws it in
the test process; the file below is re-frozen from that draw:

- **`pre_conway_tx.oracle.jsonl`, 5805 rows.** Each row is asked as `tx` at the era's
  `eraProtVerLow` and as `gentx` (the hard-fork envelope). Per era (1160 or 1161 rows):
  - about 160 probes: cross-era keys 0-25, every body key and witness key as `null`, a
    missing ttl, 3 against 4 items, the flag, multi-asset before Mary, `MultiSig`
    against `Timelock`, Plutus scripts by language, the aux forms and tag-259 keys, and
    the 1.11 probe classes;
  - 1000 seeded mutations of Haskell-written transactions;
  - the 2 Alonzo transactions of the preview chunks 00000-00001.

  Every accepted row has Haskell's TxId, re-encoding and `sizeTxF`; every refused row is
  refused. 6 probe rows (12 strict xfails, `tx` and `gentx`) were fork defects the Conway
  rows carried too (the 1489-asset bound, a PlutusV3 reference script in Babbage, data
  nested 450 deep); they XPASSed at the repin onto fork main 796d8a8 and were deleted.
  The M7.1.4e repin deleted 26 strict xfails: 20
  on the genesis delegation and update rows that had no verdict (10 rows) and 6 on the
  indefinite asset-name rows (3 rows).
- **The fork's frozen pre-Conway verdicts, 1207 rows** (`conway_tx_decode.json` at
  versions 2 to 8; 66 genesis delegation, 156 MIR and 481 update-proposal rows among
  them): all agree through the era decoders, 536 accepted with Haskell's TxId and 671
  refused. Decoding them at a neighbouring era's version gets wrong verdicts
  (`test_the_era_version_gates_its_update_and_certificates`), so the version gate is
  load-bearing.
- **`pre_conway_apply_tx.oracle.jsonl`, 2398 rows: `matchTx` end to end.** Each accepted
  Conway `apply_tx` vector is turned into 11 Babbage transactions:
  - as is (Babbage refuses tag 258 at version 7);
  - with its sets untagged;
  - plus forms that Babbage takes and Conway refuses: empty certificates, withdrawals,
    mint, collateral, required signers or reference inputs, and a duplicate input;
  - plus Conway keys 19 and 22.

  Each is applied as a `GenTxBabbage` to the Conway devnet ledger. Haskell's `decode`
  refusal comes exactly when vibe's Babbage decoder refuses (654 rows). `WrongEra` comes
  exactly when `rematch_gentx(tx, 6)` is `None` (1526 rows). The rest (218) matched to
  Conway and were refused by its rules with the same TxId, and the `ApplyTxErr` CBOR is
  recorded. Shelley, Allegra, Mary and Alonzo rows wait on the oracle's `apply_tx` op
  (VNODE-721).
- **The block side:** the 432 Alonzo blocks of the preview fixture decode through the
  strict codec with the registered parts, their TxIds are the oracle's, and
  `verify_block_integrity` holds.
- **Other checks:**
  - the fork's 177 frozen pre-Conway verdicts (169 agree with TxIds, 8 have no verdict
    yet);
  - every `GenTx_<Era>`/`GenTxId_<Era>` golden at N2N V2 and N2C V19, including the CDDL
    lane;
  - the Alonzo node-issue-4228 block at `eraProtVerHigh`;
  - 19 mutants, one per era rule, each of which gets some frozen probe wrong.

#### The full preview history (M7.1.15, wave R)

Part 1.15 runs the M7.1.12 walker (`vibe.tools.oracle.preview_history`, the C2 gate
above) over the pre-Conway blocks of the same preview ImmutableDB:
`--pre-conway` walks the chunks up to the first one that starts in Conway (00000-12919)
and checks only the blocks of disk tags 2 to 6. Preview hard-forks through Alonzo at
epoch 0, so on this chain those are Alonzo (tag 5, decoded at version 5) and Babbage
(tag 6, version 7); Shelley, Allegra and Mary have no blocks and stay with preprod.
Each block gets the C2 checks with its era's registered part decoders. 1.15 adds a check
on every output, because a TxOut decoder that loses bytes would still pass the TxId check:

```mermaid
flowchart LR
    body["tx body slice<br/>(TxId = blake2b-256)"] --> k1["key 1 items"] & k16["key 16<br/>(collateral return)"]
    k1 --> s["each output's slice"]
    k16 --> s
    s --> a["the decoded body's output:<br/>original bytes = slice"]
    s --> b["decode_tx_out_bytes at eraProtVerLow:<br/>equal output, original bytes = slice"]
    s --> c["datum hash, inline datum, reference script<br/>read from the bytes = the decoded output's"]
```

The Haskell counterparts are `DecCBOR (AlonzoTxOut era)` (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/TxOut.hs)
and `decodeBabbageTxOut` (Babbage/TxOut.hs:555-616, the `Datum` summands 0 and 1 and key 3's
`decodeCIC "Script"`, :778-785). Each output keeps its bytes (`Sized`, `MemoBytes`), so an
output is a slice of the body that Haskell hashed for the TxId.

| Era (disk tag, version) | Blocks | Transactions | Outputs | Collateral returns | Array / map form | Datum hashes | Inline datums | Reference scripts | Output bytes | Failures |
|---|---|---|---|---|---|---|---|---|---|---|
| Alonzo (5, 5) | 13,012 | 4 | 7 | 0 | 7 / 0 | 0 | 0 | 0 | 371 | 0 |
| Babbage (6, 7) | 2,330,997 | 4,820,144 | 18,559,703 | 1,105,105 | 8,288,366 / 11,376,442 | 232,484 | 6,154,219 | 22,497 | 2,760,514,260 | 0 |

Every per-era counter and digest equals db-analyser 11.2.4's: the block listing, and per
block the tx count, the `sizeTxF` sum, the output count (`outputsTxBodyL`,
Block/Shelley.hs:52-61), the header size and the block size. 19,664,815 output checks
passed. The `txouts` row of each era in `summary.json` freezes these counts and the
SHA-256 of every output's bytes in chain order (db-analyser prints no outputs, so that
digest has no Haskell half). The walk took 291 s with 14 processes.

TxIds: the pinned e4 oracle answered the 5,836 pre-Conway rows of the C2 gate's sample
(all 4 Alonzo transactions and 5,832 Babbage ones). Each was asked as `tx` at
`eraProtVerLow` and as `gentx`, the path a submitted transaction takes. These are the
`preview-history` group of `pre_conway_tx_vectors`
(`tests/conformance/vectors/serialization/preview-history/pre_conway_tx.oracle.jsonl`;
each row keeps the transaction's length and Blake2b-256, not its bytes). Haskell accepts
all 5,836 with the walk's TxId, the right era index and a re-encoding that is the bytes
(27 s). With `VIBE_PREVIEW_IMMUTABLE` set, the tests rebuild each transaction from the
chunks and require vibe's standalone era decoders to give Haskell's verdict, TxId,
re-encoding and `sizeTxF`, and vibe's `GenTx` decoder Haskell's era index and TxId. They
also walk the pre-Conway history again. There were no disagreements, so no decoder changed.

On the PV 11 tail DB (wave R2, branch `m7.1.15-pv11-preview-tail`; the DB of the PV 11
section above, chunks 00000-30474 to slot 131,648,911): the tail holds no pre-Conway
block. Disk tags never decrease, the first Conway chunk is still 12920, and the
whole walk's per-major split puts every Alonzo and Babbage block at a header major of
at most 10 (majors 11 and 12 are Conway only; the last Babbage block, slot 55,814,394,
is long before the first major-11 header at slot 109,853,590). So the gate gains no
blocks, and the check is that the history it covers is unchanged on the new DB.
`--pre-conway --check` now also compares the walk's pre-Conway blocks per header major
with the full walk's and the DB's era-change chunks with the frozen ones. It gives 0
differences: the Alonzo and Babbage rows, `txouts` rows included, are the frozen ones
(13,012 and 2,330,997 blocks; 4 and 4,820,144 transactions; 7 and 18,559,703 outputs;
1,105,105 collateral returns; 19,664,815 output checks), equal to db-analyser 11.2.4's
(352 s with 14 processes). By protocol version: PV 10 and below holds every pre-Conway
block (major 6: Alonzo 12,952; 7: Alonzo 60, Babbage 21,697; 8: Babbage 1,419,196; 9:
Babbage 889,550; 10: Babbage 554), and the PV 11 tail 0. db-analyser prints no protocol
version, so this split is vibe's header decode; the wave R2 review re-derived it with a
plain CBOR decode of every header slice the ImmutableDB's secondary index names (all
4,998,033 header hashes equal the index's): the same blocks per disk tag and major (Conway
major 11 has 739,400, the walk's 739,398 plus the two blocks it refuses), the same
era-change chunks from a per-block scan, no pre-Conway tag after chunk 12920, and the same
first major-11 block (4,200,964, slot 109,853,590). The 5,836 sampled TxIds are
unchanged (e4), so no db-analyser or oracle run was needed; the env-gated tests
(`VIBE_PREVIEW_IMMUTABLE`) rebuild them from this DB and pass.
Haskell's TxId for every one of the 4,820,148 transactions waits on the `block_txids`
op (held, milestones S1/S3/S5).

### Dijkstra GenTx, decode-only (m7.1.13b)

The node speaks N2N V2 and N2C V19, where Haskell enables Dijkstra, so a transaction
can arrive under era index 7 while the ledger is Conway. Haskell decodes it with
Dijkstra's decoder (version 12), and `matchTx` hands Conway the bytes Dijkstra writes
back. `ledger/eras/dijkstra/tx.py` is that path and no more. It is registered at index 7
of the `GenTx` registry, and blocks and headers of the era stay `UnsupportedEra`.

```mermaid
flowchart LR
    G["GenTx [7, tag24(tx)]"] --> E["Dijkstra envelope (v12)<br/>3 items, or 4 with flag true"]
    E --> C["Conway decode (v9) of<br/>[body, wits, aux / null]"]
    C -->|refuses| R["decode failure<br/>(Haskell: WrongEra if Dijkstra accepts)"]
    C -->|accepts| W["D1-D10 over the original bytes<br/>body, witnesses, flag, annotator"]
    W -->|a rule fails| F["Haskell's failure and offset"]
    W -->|clean| T["DijkstraTx: TxId = body hash,<br/>to_cbor = 3 items"]
    T -->|rematch_gentx 6| CT["ConwayTx for the ledger"]
```

| vibe | Haskell counterpart (cardano-ledger at the 11.2.4 pin) |
|---|---|
| `decode_dijkstra_tx`, the envelope | `decodeDijkstraTopTx` (`Dijkstra/Tx.hs:152-175`), `decodeRecordNamed "DijkstraTx"` |
| `DijkstraTx.to_cbor` | `toCBORForMempoolSubmission` (`Dijkstra/Tx.hs:500-514`): three items, `OmitC` flag |
| `DijkstraTx.tx_id` | `txIdTx` over the body's original bytes (`Core.hs:671-672`) |
| `_conway` | `matchTx`'s `de` (`InjectTxs.hs:216-246`) with Conway's `fromCBOR` (m7.1.11's `decode_conway_tx`) |
| `_check_body`, `_check_wits` | the version-12 branches of the Alonzo witness decoders, `DijkstraTxCert`, `decodeMultiAsset`, `BoundedRatio`, `ChainCode` (table in the [gap](../../specs/gaps/serialization.md#serialization-a-dijkstra-gentx-is-refused-where-conways-decoder-accepts-and-dijkstra-only-content-is-a-decode-failure)) |

A transaction of Dijkstra-only content (guards, PlutusV4, body keys 23-27, indefinite
strings, pool BLS keys) is a decode failure here. Haskell decodes it and its Conway
mempool answers `WrongEra`, so the transaction is refused either way, but the session
is not the same: vibe's decode failure closes the connection where Haskell replies.
This residual is compared case by case (M7.1.13c): each of the 45 oracle rows and 49
devnet `apply_tx` rows on which Haskell answers `WrongEra` asserts Haskell's outcome
and is a registered strict xfail (BHFC-13, upgrade track VNODE-598). Checked by
`packages/vibe-cardano/tests/serialization/test_dijkstra_gentx.py` against two frozen
11.2.4 ledger-oracle files (`python -m vibe.tools.oracle.dijkstra_gentx_vectors`).
`dijkstra_gentx.oracle.jsonl` holds 2525 transactions: the rule probes, every Conway-accepted
corpus transaction in both forms, and 480 planted rules. `dijkstra_apply_tx.oracle.jsonl`
holds the devnet's 500 transactions applied under index 7, each beside its re-encoding
applied as Conway.

### The legacy codec

Module 1.1c removed `cbor2pure`. The legacy modules (network codecs, `serialization/`, forge, node, storage, sync, the legacy ledger and Plutus glue, about 29 files) now import `vibe.cardano.serialization.legacy_cbor`, which reproduces on the cbor2 6.x fork what they saw at runtime. That is `cbor2pure` 5.8 *as patched by pycardano 0.19.2*, which the node always imported: tag 258 stays `CBORTag(258, [...])` in wire order, indefinite maps and strings keep their framing and chunks, `raw_tags` works, decoding has no nesting limit, and errors are still `ValueError`/`EOFError`. It does change some behaviour, each change pinned with its count by `packages/vibe-cardano/tests/serialization/test_legacy_cbor.py` against a 6,433-row golden recorded in `main`'s environment with pycardano imported: an indefinite array is now `IndefiniteArray`, a `list` subclass, where `main` had `IndefiniteFrozenList` (not a list), so the codecs check `type(msg) is list` to keep rejecting a message sent as an indefinite array, as Haskell's `decodeListLen` does; such arrays now re-encode indefinite, where `main` could not encode them and the tx-hash fallbacks wrote them definite; and a few malformed inputs change verdict or error class. Encoding runs on the cbor2 fork's iterative encoder (6.1.5.post5, fork PR #3): definite arrays, maps and tags nest without using the C stack, so preview's 16,053-level metadata and a block-sized item encode from an 8 MB thread, and the encoder refuses anything deeper than its `max_depth` of 100,000 levels (arrays, maps and tags; a set counts two) with a `CBOREncodeValueError`, which no valid item reaches (a block body is at most 90,112 bytes). `legacy_cbor`'s own encoders for indefinite containers are Python hooks that re-enter the encoder per level, so a chain of them, as in nested Plutus Data constructors, still recurses on the C stack (about 3,800 levels in 8 MB in the build measured; a transaction can nest about 4,000 constructors). For those the node keeps 64 MiB thread stacks and `dumps` keeps its retry on a 256 MiB thread. Both are deleted when module 1.14 (VNODE-553) removes `legacy_cbor`; VNODE-623 moved that deletion into 1.14's cleanup. The full list, and which module removes each user, is in the [dependency audit](../../reference/dependency-audit.md#cbor2-6x-fork). It is a bridge, not Haskell's semantics: the typed codecs of the rework modules replace it.

## Test Strategy
Every codec is checked against bytes the Haskell node produced or accepted (the golden corpus and the oracle toolbox of the conformance system), never against a vibe round-trip alone. The contract layer itself is checked by `tests/contracts/test_api_layering.py`: each planned contract path must exist, carry `__haskell_api__` and import only the standard library and other contracts.

The binary decoder's tests live in `packages/vibe-cardano/tests/binary/` (marker `serialization`):

- **Haskell goldens** (`test_haskell_goldens.py`, marker `golden`): all of the CBOR goldens vendored with ouroboros-consensus-cardano and cardano-ledger (about 470 files: blocks, headers, ledger states, transactions, queries, Byron payloads) decode in full, and re-encoding the decoded term the cborg way gives back the same bytes. The `with_slice` body of each Shelley-based `GenTx` golden hashes to the TxId in the matching `GenTxId` golden.
- **Decoder corpus** (`primitive_corpus.py`): about 200 crafted inputs (about 770 input-version pairs over protocol versions 1, 2, 8, 9 and 12), with the result Haskell's `decodeFullDecoder` gives. Each verdict cites its source: a `Decoder.hs` line, a doctest, or a ledger-binary test (`Failure.hs`, `Success.hs`, `Vintage/Failure.hs`). The same table exports as JSON lines for the decode oracle. The rows once marked `oracle_pending` (non-canonical bignums, half-float NaN, two-byte simple values below 32) depend on cborg internals that are not vendored. Their verdicts were read from the cborg release the 11.2.4 build plan resolves (cborg-0.2.10.0, `Codec/CBOR/Read.hs`), and the ledger oracle's `decode_primitive` run (module m7.0.10, `docs/status/m7.0.10.toml`) confirmed every one of them, so no row is marked any more (`test_decoder_oracle.py` checks this against the frozen verdicts); the field stays for future questions.
- **Robustness** (`test_reader_robustness.py`): 20,000-deep lists, maps and tags decode and skip (LIVE-9), and a fixed-seed Hypothesis fuzz checks that arbitrary bytes only ever raise `DecoderError`.
- **Oracle fuzz** (`test_decode_term_oracle_fuzz.py`, `oracle` marker): byte soup, structured items with non-canonical heads and cborg-only forms, and mutations of the vendored goldens go through the 11.2.4 ledger oracle's `decodeTerm` in one batch, and `decode_term` must give the same term or the same failure. A failure must match down to the byte offset and cborg's message (the oracle's `DeserialiseFailure 10 "end of input"` text), and the structured generator makes definite strings cut short in their head or payload, alone or inside arrays, tags, bignums and indefinite strings. The first 1.1c version compared only the failure kind; review found that its failures carried cbor2's offset and English text (a string cut short in its payload failed at its head, not after it), which a kind-only fuzz cannot see. After the fix, runs of 200,000 (seed 20261222) and 50,000 (seeds 1, 777, 4242) inputs give 0 disagreements in verdict, offset or message, and the default 3,000-input batch reports 760 disagreements against the unfixed reader. With `0xf8 nn` below 32 rejected as RFC 8949 says, the kind-only test reported 11 disagreements in 3,000, so the by-hand case in the reader is what Haskell does.
- **Failure text** (`test_decoder_oracle.py::test_failure_offset_and_message_match_oracle`, offline): every `DeserialiseFailure` row of the frozen oracle table (466 rows) must have Haskell's offset and Haskell's whole message, the cborg primitives' and the ledger-binary decoders' alike (`Canonicity violation while decoding Set`, `Size mismatch when decoding Record R.\nExpected 3, but found 2.`, `Fixed2: wrong length, expected 2 bytes but got 1`, `R: Missing required field(s): "a": 0`; module 1.1b ported them, [gap](../../specs/gaps/serialization.md#serialization-cardano-ledger-binary-failure-messages-are-worded-differently-from-haskells-closed)). `test_leftover_bytes_match_oracle` checks the bytes of the 14 `Leftover` rows. The Praos and TPraos header oracle tests compare Haskell's whole `Show DecoderError` the same way.
- **Indefinite-string chunks in `decode_term`**: the same review pass found that `decode_term` read the chunks of an indefinite string through the versioned `decode_bytes`/`decode_string`, which take an indefinite string from protocol version 12, so at version 12 `5f5f4101ffff` (an indefinite byte string nested in another) decoded, where cborg's `decodeTerm` fails with `expected bytes` at 1 at every version. The pure-Python reader on `main` had the same bug. The chunks are now read with the plain `CborReader` methods, and the corpus has the case (`term-nested-indef-chunk`).
- **`skip_term` on indefinite maps** (`test_skip_term_parity.py`, M7.1.1, found in the M7.1.12c review): `skip_term` (`decode_term(build=False)`) counted a map's items only when it built them, so it accepted an indefinite map that ends after a key (`bf 00 ff`, `bf 00 01 02 ff`, `82 bf 00 ff 00`, `9f bf 00 ff ff`), which cborg's `decodeTerm` refuses with `unexpected break` at the break (`decodeMapIndefLen` reads the value with `decodeTerm`, which peeks the break; cborg-0.2.10.0 `Term.hs:197, 244-250`). Each indefinite list or map frame now keeps the parity of its item count in one int, in both modes. 411 inputs (the review's four, seven controls, 400 generated small terms with even and odd indefinite maps, lists and tags nested in each other) are frozen from the pinned e4 oracle's `decodeTerm` (`golden/skip_term_parity.oracle.jsonl`, 185 refused, 226 accepted), and both modes give each verdict, offset and message. The oracle fuzz now checks `skip_term`'s verdict too. Three planted mutants (no parity check in skip mode, the failure one byte late, the count kept only when building) fail 187 tests each.
- **Encoder table** (`test_encoder_oracle.py`, module 1.3): 378 encoder cases at 519 (case, version) pairs, written by the 11.2.4 ledger oracle's new `encode_primitive` endpoint (`LedgerOracle.Coders`, cardano-ledger-binary 1.10.1.0 and cborg 0.2.10.0) and frozen in `golden/coders.oracle.jsonl`: integers at every head-width boundary and as bignums, every bounded integer type at its limits, byte and text strings, the three float widths (NaN, infinities, signed zeros, overflow, and `half-dr-*`: doubles where rounding through float32 picks a different half than rounding directly), simple values, tags, the list/set/map/sequence length rules at versions 1, 2, 8, 9 and 12, the `Maybe`/`StrictMaybe` forms, ratios, versions, IP addresses, nested CBOR, `Term` (with the chunks of indefinite strings, empty chunks dropped), and the Coders encoders of the ledger-binary test types. vibe writes the same bytes for every row (the one `Term` xfail was cleared by VNODE-624). The Haskell goldens are re-encoded with the same `encode_term` (it replaced the test-local re-encoder).
- **`Term`-keyed maps** (`test_term_ord.py`, VNODE-624): 25 `decodeMap decodeTerm decodeTerm` / `decodeSet decodeTerm` cases (`term_ord_corpus.py`) whose expected order, surviving key and verdict are read from cborg's derived `Ord Term` and the ledger-binary container decoders: one key per constructor, ints, bytes, code-point text order, lists, tags, maps as keys, `TInt 0` against `TInteger 0`, equal-content chunked strings (collapse at 2-8, failure from 9), signed zeros, and NaN keys below version 2. vibe matches every case. The `map_term`/`set_term` decoders are in the pinned e4 ledger-oracle image; the oracle table is held off (milestones "Held off" S0/S4), so that half skips.
- **Coders table** (`test_coders_oracle.py`, module 1.3): 61 inputs (63 rows) decoded by the ledger-binary test suite's Coders types (`Vintage/Coders.hs`: `Two`, `Test`, `Three`, `Bigger`, `M` sparse and with virtual constructors) and four more (guarded and optional sparse fields, `Summands` and `D` as fields, `FromGroup`, `TagD`, `ApplyErr`, `Map`). vibe's verdict, failure offset and, where Haskell raises one, the `DecoderErrorCustom` label and message or the size-mismatch numbers equal Haskell's on every row.
- **Original bytes** (`test_memo_bytes.py`, module 1.3): 15 Conway transactions and bodies written non-canonically (widened heads, an indefinite map, an untagged set, reordered keys) go through the oracle's `decode`, whose `hash_from_original_bytes` is the `TxId` Haskell computes; vibe's `decode_memoized` keeps exactly the body bytes and hashes them to the same `TxId`, and the seven variants have seven different `TxId`s. The memoized body of each `GenTx` golden hashes to its `GenTxId` golden.
- **Guard** (`packages/vibe-cardano/tests/binary/test_forbidden_imports.py`): the rebuilt modules may not import `cbor2`, `cbor2pure`, `pycardano`, `nacl` or `cryptography`, either at module level or lazily. Each module that rebuilds a file adds it to the guard's list. The exceptions (`ALLOWED`) are `nacl` in `crypto/dsign.py`, the single Ed25519 entry point (tech decision B4), `cbor2` in `binary/reader.py`, the single user of the cbor2 fork's token reader (tech decision B1, module 1.1c), and `cbor2` in `binary/encoder.py`, the single user of its `CBOREncoder` (tech decision B2, module 1.3); `cryptography` has no exception. Since module 1.1c the guard also covers the whole repository: no file may import `cbor2pure` (or the `cbor` and `flynn` packages), both `pyproject.toml` files must pin `cbor2==6.3.0.post1` from the fork (6.1.5.post5 until M7.1.4d), and `uv.lock` and the installed distribution must be the fork's.
- **Tag-30 rationals** (`packages/vibe-cardano/tests/ledger/eras/conway/test_conway_rationals.py`, M7.1.4d, VNODE-686): 1476 whole Conway transactions frozen from the 11.2.4 ledger oracle (`python -m vibe.tools.oracle.rational_vectors`), each with one rational in a pool margin, a committee threshold, a pool or DRep voting threshold, or the `ParameterChange` ratio rho or a0: 46 forms in every place (`30([n, null])`, `30([null, d])`, `30([n, 0])`, floats, wrong lengths, bignum heads, tags, bounds) and a fixed-seed sweep of 1200. `decode_conway_tx` gives Haskell's verdict, error class and TxId on every row, and cbor2 6.3.0.post1 alone gives Haskell's verdict and text on the 1102 rows with a one-byte tag-30 head. The pycardano fork's own tag-30 decoder still bypasses cbor2's bignum-head check (fork-only; see the [gap entry](../../specs/gaps/serialization.md)).

## Phase Assignment
**Implementation Phase:** M7.1 (serialization + crypto system of the rework plan)

## Held for later (S1)

Work in this lane that is known but held, as of 2026-12-24. Every row names the Plane card that owns it, or says it has none. A part named "no card yet" stays on its parent module's card. The [M7 milestones](../milestones.md#split-parts-and-held-work-2026-12-24) list the part cards across all lanes.

| Held item | Why it is held | Owner | Unblocked when |
|---|---|---|---|
| Done (M7.1.4e repin onto fork main 049db84, 2026-12-26): indefinite-length byte strings in hash and bytes fields are refused ([gap](../../specs/gaps/serialization.md#serialization-the-pycardano-fork-accepts-indefinite-length-byte-strings-in-hash-and-bytes-fields)), and genesis delegation and MIR certificates and the `PParamsUpdate` inside `Update` decode ([gap](../../specs/gaps/serialization.md#serialization-the-pycardano-fork-does-not-decode-genesis-delegation-or-mir-certificates)); 69 strict xfails deleted | done | VNODE-687 (M7.1.4e) and VNODE-686's PR #19 share | done |
| The cbor2 fork accepts `30([n, null])` ([gap](../../specs/gaps/serialization.md#serialization-the-cbor2-fork-decodes-a-tag-30-rational-with-a-null-denominator)); pycardano's own rational decoder refuses it since PR #19, so vibe's verdict is Haskell's | the fix is in another repository | VNODE-686 (M7.1.4d), In Progress | a cbor2 fork release (6.3.0.post1), then the three forks are bumped together with fork PRs #20 and #21 |
| A bignum where a tag-30 rational is due: vibe's `BoundedRatio.decode` fails after the tag ("Expected tag 30"), Haskell's `assertTag` at its start ("Expected tag"); fork row `s7 rational bignum as pool margin` (`OFFSET_ONLY` in `test_certs_governance.py`). The binary layer's `assert_tag` is already Haskell's; `BoundedRatio.decode` does not call it | text and offset only, the verdict agrees | VNODE-445 (M7.4.1's decoder, with its `BoundedRatio` text row; moved from VNODE-465 in module 1.1b) | the decoder calls `assert_tag` (or peeks the token type first) |
| The vibe repin onto the merged fork PRs #15 and #16 (branch `m7.1.4b-core-types-swap`, in the wave G PR): the fork's 1500 frozen 11.2.4 tx-decode verdicts through the facade `Tx` and mempool admission, the address and record differentials, and the 418 Conway transactions of three preview chunks (the `m7.1.4` status file lists the evidence) | in review | VNODE-492 (M7.1.4) and VNODE-674 (M7.1.4c) | the wave G PR merges |
| Fork decode texts that differ while the verdict agrees: the withdrawal amount's `<what>:` prefix, credential role names, nested texts, short arrays; vibe's own `expected bytes` where Haskell says `expected string` ([gap](../../specs/gaps/serialization.md#serialization-some-pycardano-fork-decode-failures-are-worded-differently-from-haskells-the-verdicts-agree)) | text only; decode failures reach traces only | no card yet | a test compares whole texts, or an N2C reply carries one |
| ~~cardano-ledger-binary failure texts: 81 oracle rows worded differently~~ Done in module 1.1b (wave X, branch `m7.1.1b-decoder-error-texts`): all 466 failure rows compare whole ([gap](../../specs/gaps/serialization.md#serialization-cardano-ledger-binary-failure-messages-are-worded-differently-from-haskells-closed)) | done | VNODE-465 (M7.1.1) | done |
| LIVE-9's three preview blocks (#4,661,680 and the blocks at slots 127,055,999 and 127,062,625) as raw golden vectors, the last open acceptance item of m7.1.1, so it stays *merged* | the bytes are not in the repository; the behaviour is covered by the 20,000-deep robustness tests | VNODE-465 (M7.1.1) | the block bytes from the preview host, or a post-May-2026 preview ImmutableDB |
| A VRF output in indefinite-length chunks: vibe's `CertifiedVRF.decode` says `expected bytes`, Haskell's `ByteArray` read says `expected string` (TPraos oracle row `preview/eta_output_chunked`, `TEXT_ONLY` in `tpraos/test_header_oracle.py`; [gap](../../specs/gaps/serialization.md#serialization-a-vrf-output-in-indefinite-length-chunks-vibe-says-expected-bytes-haskell-expected-string)) | text only, the verdict and offset agree | VNODE-503 (M7.1.5) | the output is read with `decode_byte_array` |
| `Term`-keyed maps with a NaN key ([gap](../../specs/gaps/serialization.md#serialization-a-term-keyed-map-with-a-nan-key-order-and-duplicates-differ-from-datamaps-tree)) | no ledger decoder uses `Term` keys | VNODE-685, Todo (low) | a codec folds over or re-encodes a `Term`-keyed map |
| The oracle half of `test_term_ord.py` (`map_term`, `set_term`) | the oracle op is written but not in a pinned image | no card for the image rebuild (see the [milestones](../milestones.md#split-parts-and-held-work-2026-12-24)) | a rebuilt, pinned ledger-oracle image |
| `legacy_cbor`'s 64 MiB thread stacks and 256 MiB retry | the `Indefinite*` encoder hooks still recurse on the C stack, and the live re-encodes of decoded peer and disk data (`_tx_hash`, the header re-encodes) reach `dumps` with no schema check, so depth is bounded only by size (1.14a corrected the stated reason: no live path re-encodes Plutus Data now) | VNODE-553 (M7.1.14), comment on the card | 1.14 removes `legacy_cbor` |
| ~~1.10b (VNODE-715): the real-chain `script_data_hash` sweep over the 184 Plutus transactions of the preview chunks 30380-30382, and so `docs/status/m7.1.10.toml` (the native scripts nested 2000 and 15,000 deep are done: their 35 strict xfails XPASSed at the repin onto pycardano fork main 796d8a8, fork PR #22, and were deleted; [gap](../../specs/gaps/serialization.md#serialization-the-pycardano-forks-nativescript-takes-out-of-range-integers-and-stops-at-deep-nesting))~~ Done in wave R2 (branch `m7.1.10b-preview-script-data-hash-sweep`): 184 of 184 agree, with epoch 1519's pparams and the spent outputs frozen from Haskell (the oracle's `pparams_cbor`; a db-analyser 11.2.4 snapshot's UTxO whose read equals the oracle's `utxo_sha256`); `docs/status/m7.1.10.toml` is written ([gap](../../specs/gaps/serialization.md#serialization-the-script-integrity-hash-is-over-the-witness-sets-original-redeemer-and-datum-bytes)) | done | VNODE-715 | done |
| ~~1.12b's C2 gate: the full-preview-history check (`test_full_preview_history`, skipped: 0 decode failures, every header hash equal to Haskell's ImmutableDB index hash, the previously failing 4,985-block set) and the full-history decode benchmark; then `docs/status/m7.1.12.toml`~~ Done for preview in wave R (M7.1.12, branch `m7.1.12-block-body-integrity-forge`): 3,558,963 blocks, 0 failures, equal to db-analyser 11.2.4 per era (the C2 gate section above). The PV 11 preview tail was walked in wave R2 (the PV 11 tail section above: 4,998,031 of 4,998,033 blocks agree with db-analyser 11.2.4 per era and per header major; the two deep-metadata blocks vibe refuses are a new held row). Still held: the preprod sample, the two deep-metadata blocks (the fork's metadata decode), and Haskell's TxId for every transaction (a `block_txids` oracle op; the sample covers 10,390). The speed bound stays with M7.1.14 | preprod ImmutableDB; the fork repin; the oracle op | VNODE-534 | milestones, S1/S3/S5 (wave R and R2) |
| GenTx codecs, after m7.1.13a (VNODE-718: the registry, the Conway codec and the `matchTx` pieces, 1179 oracle rows), m7.1.15a (Shelley to Babbage, VNODE-721) and m7.1.13b (VNODE-720: Dijkstra, decode-only): a Dijkstra transaction of Dijkstra-only content is a decode failure where Haskell answers `WrongEra`, and the full Dijkstra decoder is the upgrade track's (VNODE-598); Byron is M7.4.27's; the live paths switch in M7.6, M7.8.7, M7.8.9 and M7.8.10 ([gap](../../specs/gaps/serialization.md#serialization-matchtx-decodes-another-eras-gentx-again-as-a-transaction-of-the-ledgers-era)) | the era codecs and the wiring are other modules' | VNODE-598 (upgrade track), the wiring modules' cards | each registers with `register_gentx_era` or switches to `decode_gentx` |
| ~~1.11: tx verdicts the pinned fork gets wrong, 25 strict xfails in `serialization.toml` (39 before M7.1.10b's walkers refused 7 and the M7.1.4e repin onto fork main fixed 7: tag 55799 (2) and indefinite-length bytes (5)): Plutus data nested past 400 levels (21), tags 28 and 256 that cbor2 resolves itself (4) ([gap](../../specs/gaps/serialization.md#serialization-the-pycardano-fork-refuses-deep-plutus-data-and-takes-tags-cbor2-resolves-itself))~~ Done: the 25 entries XPASSed at the repin onto pycardano fork main 796d8a8 (fork PR #21, 2026-12-26) and were deleted | the fixes are on fork branch `m7.1.11-data-nesting-depth` (3bc13de), PR not opened | VNODE-686 (M7.1.4d repin) | the fork PR merges and vibe repins; the entries then XPASS and are deleted |
| 1.11: a Conway tx decode failure is reported at the tx's start with the fork's text ([gap](../../specs/gaps/serialization.md#serialization-conway-transaction-decode-failures-same-verdict-the-offset-and-text-are-the-forks)) | text only, the verdicts agree | pycardano fork lane (VNODE-686 comment) | the fork's decoders carry offsets |
| The other strict xfails that wait for S1 modules: none left. M7.4.23a cleared the two Mithril `NewEpochState` typed gov-state checks (the `_wire` `DRepState` leaf now delegates to the voting state's port). The m7.1.4 repin cleared the two genesis `initialFunds` bad-address start-ups and the `queryGovState` golden; m7.1.9 cleared the `queryProposals` and `queryRatifyState` goldens (its proposal decoders), and m7.1.8 deleted its CDB-16 row (the CBOR `TxOut` in a `UTxOState`) | done | none | done |
| ~~1.8: output verdicts the pinned fork gets wrong, 12 oracle rows and 22 strict xfails in `serialization.toml` (the M7.1.4e repin onto fork main deleted 15: (a) an asset name given as indefinite-length bytes and (e) tag 24 over indefinite bytes in an inline datum or reference script, both fixed by fork PR #19). Left: (d) a null under output key 2 or 3, fixed on the fork branch at c277475 ([gap](../../specs/gaps/serialization.md#serialization-the-pycardano-fork-read-a-null-under-an-optional-map-key-as-an-absent-field)). (b) A multi-asset map over `isMultiAssetSmallEnough` (`44*assets + 28*policies > 65535`, Mary `Value.hs:331-341, 743-745`), in an output or in the mint; 1489 assets under one policy fit in a 16 KiB tx. (c) A PlutusV3 reference script in a Babbage output ([gap](../../specs/gaps/serialization.md#serialization-the-pycardano-fork-has-no-multiasset-size-bound-and-takes-plutusv3-reference-scripts-in-babbage))~~ Done: the 22 entries XPASSed at the repin onto pycardano fork main 796d8a8 (fork PR #20, 2026-12-26) and were deleted | the fixes are on fork branch `m7.1.8-multiasset-compact-bound`, whose PR is not opened yet | VNODE-686 (M7.1.4d repin) | the fork PR merges and vibe repins; the 22 entries then XPASS and are deleted |
| 1.8: failure offsets inside an output. vibe reports the output's start and the fork's text; Haskell reports the offset where cborg stopped ([gap](../../specs/gaps/serialization.md#serialization-a-txout-decode-failure-is-reported-at-the-outputs-start-not-where-haskell-stopped)) | text only, the verdicts agree; the fork tracks no offsets | pycardano fork lane (VNODE-686 comment) | the fork's decoders carry offsets |
| 1.8: `TxOut.to_cbor()` of a decoded output whose inline datum is a CBOR list raises `TypeError` | encode only; vibe writes outputs from `original_cbor`, and no verdict re-encodes an output | pycardano fork lane | something re-encodes a decoded output |
| ~~1.8: a CBOR `TxOut` in an Allegra, Mary or Alonzo `UTxOState` (`ShelleyTxOut` with a Mary value, `AlonzoTxOut`) raises `NotImplementedError`~~ Done by M7.1.15 (branch `m7.1.12-m7.1.15-txid-freeze`) | done | VNODE-561 (M7.1.15) | done |
| 1.15: the full-history gate, so that every pre-Conway tx of the ~~preview and~~ preprod histories decodes with Haskell's TxIds. Done for preview in wave R (the M7.1.15 section above): every Alonzo and Babbage block, transaction and output, 0 failures, equal to db-analyser 11.2.4; 5,836 sampled TxIds equal to Haskell's. ~~The PV 11 preview tail~~ checked in wave R2 (it holds no pre-Conway block; the history is unchanged on the new DB, the M7.1.15 section above). Still held: preprod (with Shelley, Allegra and Mary) and every TxId (the `block_txids` op) | a preprod ImmutableDB; the oracle op | VNODE-561 (M7.1.15) | milestones, S1/S3/S5 (wave R, M7.1.15) |
| 1.15a: `matchTx` rows for Shelley, Allegra, Mary and Alonzo `GenTx`s | the oracle's `apply_tx` takes Babbage, Conway and Dijkstra only | the oracle lane (VNODE-721) | the image has the op; then `run_apply` takes an era |
| 1.15a: the 4228 block's minimum fee (1006053) | `alonzoMinFeeTx` is M7.4.5's, not on the base | VNODE-561 comment (M7.4.5 fees-minutxo) | M7.4.5 lands an Alonzo fee function |
| Dijkstra goldens and the draft-13 batch VRF vectors (14 xfails) | not in cardano-node 11.2.4 | upgrade track, VNODE-598 | an 11.3.x becomes the stable release |
| Devnet verification of M7.1.6 | no devnet slot | VNODE-506 (M7.1.6) | a devnet run |
| One shared core-types package for vibe and the forks | Backlog idea, not M7 scope | VNODE-599, In Progress (low) | Elder's call |
| The 25 numbered critical gaps at the top of the [serialization gap page](../../specs/gaps/serialization.md) still marked `Our status: TODO` (Phase 1 pipeline, M6.10 audit) | never triaged against the M7 modules | no card yet | each is closed, given an owner, or marked not applicable |
