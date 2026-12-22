# Ledger oracle (cardano-node 11.2.4 libraries)

A small Haskell program that links the **exact library set of cardano-node
11.2.4** and answers decode and ledger-state questions for vibe-node's
conformance tests. It is
a test oracle, not node code: vibe-node never runs it, and nothing in it is
ported into the Python node. It exists so that "does Haskell accept these
bytes, and what hash does it compute?" has an answer that comes from the
Haskell libraries themselves rather than from pycardano or from our own
decoders.

| Library | Version | Source of the pin |
|---|---|---|
| GHC | 9.6.7 | `vendor/cardano-node/nix/haskell.nix:26` (`ghc967`, the release compiler) |
| cabal-install | 3.16.1.0 | `vendor/cardano-node/.github/workflows/haskell.yml:45` |
| CHaP / Hackage index-state | 2026-12-08T17:20:28Z / 2026-09-29T11:48:37Z | `vendor/cardano-node/cabal.project:15-17` |
| every Haskell package | as resolved for cardano-node 11.2.4 | `cabal.project.freeze` (generated, see below) |
| cardano-ledger-conway, -core, -binary | 1.24.0.2, 1.23.0.0, 1.10.1.0 | 11.2.4 release notes, "Package changelogs" |
| cardano-protocol | 0.2.0.3 | 11.2.4 release notes |
| ouroboros-consensus (incl. the `cardano` and `protocol` sublibraries) | 5.5.0.0 | 11.2.4 release notes |
| libsodium (IOG VRF fork) | rev `dbb48cce` | `vendor/cardano-node/flake.lock`, node `sodium_2` |
| secp256k1 | v0.3.2 (`acf5c55a`) | `flake.lock`, node `secp256k1_2` |
| blst | v0.3.15 (`6d960cd0`) | `flake.lock`, node `blst_2` |

`cabal.project` repeats the release-notes pins as explicit `constraints:` so a
reader can check them without opening the freeze file. `ledger-oracle
--version` prints the versions the solver actually linked (cabal's
`VERSION_<pkg>` macros); `tests/conformance/test_ledger_oracle_decode.py`
compares them with the release notes.

ouroboros-consensus 5.5.0.0 is a single package with public sublibraries; the
former `ouroboros-consensus-cardano` and `ouroboros-consensus-protocol`
packages no longer exist, which is why the release notes list no separate
version for them.

## Build

```bash
# from the repository root; build natively (arm64 or amd64), never emulated
docker build --provenance=false -t vibe-node/ledger-oracle:11.2.4 infra/ledger-oracle
docker run --rm vibe-node/ledger-oracle:11.2.4 --version
```

`--provenance=false` keeps the image ID stable across rebuilds of the same
sources (a provenance attestation embeds a timestamp), so test runs can cite
the ID. The Dockerfile has four stages: `toolchain` (GHC, cabal, the three C
libraries), `deps` (`cabal build --only-dependencies`, the slow layer: about 25
minutes on a cold cache), `build` (the oracle itself, a minute) and
`runtime` (a slim image with the binary and two shared libraries). The
dependency build uses a BuildKit cache mount for the cabal store, so a failed
or interrupted build resumes where it stopped. It runs `cabal -j4`, which
needs about 8 GB of memory for the Docker VM; more parallel GHCs run out of
memory on the ledger packages.

### Regenerating the freeze file

`cabal.project.freeze` is `cabal freeze` of cardano-node 11.2.4's own
`cabal.project` (with the node's local packages removed), solved inside the
toolchain image. Regenerate it after bumping `vendor/cardano-node`:

```bash
docker build --target toolchain -t vibe-node/ledger-oracle-toolchain:11.2.4 infra/ledger-oracle
infra/ledger-oracle/scripts/gen-freeze.sh
```

## Protocol

JSON lines on stdin/stdout (`ledger-oracle serve`, the image's default
command). One request object per line; one answer per line, in order. Every
answer echoes the request's `id`.

A decode answer always carries `hash_from_original_bytes` (null when Haskell
rejects); `ok: false` there is Haskell's verdict on the bytes. A request the
oracle cannot answer (unknown `op`, `kind` or `era`, no `era` for a ledger
kind, bad hex, a protocol version the ledger has no decoder for) gets an error
object instead, `{"id", "ok": false, "error_text"}` with no other keys, and the
Python client raises `LedgerOracleError` on it, so a differential test fails
closed rather than counting it as a rejection.

```json
{"id": 1, "op": "decode", "kind": "tx", "era": "conway", "protocol_version": [10, 0], "cbor": "84a4..."}
{"id": 1, "ok": true, "hash_from_original_bytes": "…", "hash_kind": "txid (…)", "canonical_reencode": "84a4…", "error_text": null, "decoder_version": 10, "era_index": null, "extra": {}}
```

| `op` | Answer |
|---|---|
| `decode` | Haskell's verdict and hash for `cbor` decoded as `kind` |
| `decode_primitive` | `decodeFullDecoder` of one cardano-ledger-binary primitive decoder (below) |
| `load_snapshot` | a ledger snapshot loaded into memory: a state id (below) |
| `tick` | that state ticked to a slot, as the mempool ticks: a new state id |
| `apply_tx` | the mempool's verdict on a transaction; when accepted, a new state id |
| `digests` | hashes and encodings of a state's ledger |
| `drop_state` | free a state |
| `version` | linked package versions, compiler, supported kinds, eras, primitive decoders and ops |
| `ping` | `{"ok": true}` |
| `gen-header` | not built yet: `ok: false` (planned for m7.0.10b, oracle-extras) |

### Decode kinds

| `kind` | Haskell code path (paths under `vendor/`) | `hash_from_original_bytes` |
|---|---|---|
| `tx` | `decodeFullAnnotator` of `Tx TopTx era` (cardano-ledger-binary `Decoding.hs:171-179`) | tx id (`txIdTx`, cardano-ledger-core `Core.hs:672`); Dijkstra also returns `extra.hash_tx` (`hashTx`, `Dijkstra/Tx.hs:449-470`) |
| `txbody` | `decodeFullAnnotator` of `TxBody TopTx era` | tx id (`txIdTxBody`, `Core.hs:674-675`) |
| `witnesses` | `decodeFullAnnotator` of `TxWits era` | blake2b-256 of the re-encoded witness set (memoised, so the original bytes) |
| `auxdata` | `decodeFullAnnotator` of `TxAuxData era` | `hashTxAuxData` (`Core.hs:506-507`) |
| `header` | `Cardano.Protocol.TPraos.BlockHeader.BHeader` (Shelley to Alonzo) or `Cardano.Protocol.Praos.BlockHeader.Header` (Babbage on), cardano-protocol 0.2.0.3 | `bhHash` / `headerHash` (`Praos/BlockHeader.hs:172-175`) |
| `block` | `decodeFullAnnotator` of `Block h era` (the bare era block) | header hash |
| `gentx` | `decodeNodeToNode` of `GenTx (CardanoBlock StandardCrypto)` (HFC, `SerialiseNodeToNode.hs:154-159`) | `toRawTxIdHash . txId` |
| `n2n-block` | `decodeNodeToNode` of `CardanoBlock` (`SerialiseNodeToNode.hs:118-123`: tag 24 around the disk encoding) | `blockHash` |
| `n2n-header` | `decodeNodeToNode` of `Header (CardanoBlock …)` (`SerialiseNodeToNode.hs:125-130`) | `headerHash` |
| `disk-block` | `decodeDisk` of `CardanoBlock` (`SerialiseDisk.hs:52-58`, what the ImmutableDB and VolatileDB parsers run) | `blockHash` |

The ledger kinds take an `era` (`shelley` … `dijkstra`) and an optional
`protocol_version` `[major, minor]`; only the major is a ledger decoder
`Version`. Without it the era's `eraProtVerLow` is used, which is what the
node does: the consensus codecs always decode with `eraProtVerLow` of the era
in the hard-fork tag (`eraDecoder @era` in
`ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:320-327`),
whatever protocol version the header carries. The consensus kinds ignore
`era` and `protocol_version` and report the HFC `era_index` (0 Byron, 1
Shelley, …, 6 Conway, 7 Dijkstra). `byron_epoch_slots` (default 21600)
configures the Byron codec; it changes only the slot derived for an EBB.

All decoders are full decoders: trailing bytes are an error, exactly as in
`decodeFullDecoder` (`Decoding.hs:109-127`). A Haskell exception during a
decode becomes `ok: false` with the exception text.

## Primitive decoders (`decode_primitive`)

```json
{"id": 1, "op": "decode_primitive", "decoder": "set_int", "version": 9, "cbor": "d9010282 0101"}
{"id": 1, "ok": false, "error": {"kind": "DeserialiseFailure", "text": "DeserialiseFailure 5 \"Final number of elements …\""}}
```

`decodeFullDecoder (mkVersion64 version) label <decoder> bytes`
(cardano-ledger-binary 1.10.1.0, `Cardano/Ledger/Binary/Decoding.hs:109-127`)
for the 35 decoders of the m7.1.1 corpus
(`packages/vibe-cardano/tests/binary/primitive_corpus.py`): the cborg-level
words and integers (`decodeWord*`, `decodeInt*`, `decodeInteger`,
`decodeNatural`, `decodeDouble`, `decodeFloat`, `decodeSimple`, …), the
version-gated containers (`decodeSet`, `decodeMap`, `decodeList`,
`decodeNonEmptyList`, `decodeMaybe`, `decodeStrictMaybe`, `decodeEither`,
`decodeRational`), the record helpers (`decodeRecordNamed`,
`decodeRecordSum`, `decodeSparse`), `decodeNestedCbor`, `decodeTerm`, and a
2-byte `FixedSizeCodec` read (cardano-binary 1.9.1.0). The table and the JSON
forms of the values are in `src/LedgerOracle/Primitive.hs`. The answer is
`{"ok": true, "value": …}` or `{"ok": false, "error": {"kind":
"DeserialiseFailure" | "Leftover", "text": …}}`.

`python -m vibe.tools.oracle.primitive_table` sends the whole corpus and
writes `packages/vibe-cardano/tests/binary/golden/primitive_decoders.oracle.jsonl`
(`--check` compares instead); `test_decoder_oracle.py` checks the corpus and
vibe's decoder against that frozen table offline.

## Ledger-state endpoints

The state the oracle holds is the node's own: an `ExtLedgerState
(CardanoBlock StandardCrypto)` plus its UTxO table, in the consensus 5.5
in-memory LedgerDB backend. States are numbered; every op that changes a state
returns a new id and leaves the old one valid.

| Request | Haskell code path (ouroboros-consensus 5.5.0.0 unless noted) | Answer |
|---|---|---|
| `{"op": "load_snapshot", "path": DIR, "config": CONFIG}` | `snapshotFromPath` (`Storage/LedgerDB/Snapshots.hs:305`) and the V2 `Mem` backend's `openStateRefFromSnapshot` (`Storage/LedgerDB/V2/InMemory.hs:231-275`), then `readAll` of the tables (`V2/LedgerSeq.hs:126`). `CONFIG` is a node `configuration.yaml`, read as `db-analyser` reads it (`Cardano.Tools.DBAnalyser.Block.Cardano.mkProtocolInfo`, unstable-cardano-tools) | `{state, era, tip_slot, tip_hash}` |
| `{"op": "tick", "state": id, "slot": s?}` | `applyChainTick OmitLedgerEvents` to `s`, default the tip slot + 1: the mempool's `tickLedgerState` (`Mempool/Impl/Common.hs:338-358`) | `{state, slot}` |
| `{"op": "apply_tx", "state": id, "cbor": hex, "intervene": true?}` | decode as the node does (`decodeFullAnnotator` at the era's `eraProtVerLow`, `mkShelleyTx`), then `pureTryAddTx`'s steps: `txMeasure` phase 1 on the ticked state, `applyMempoolDiffs` of the tx's keys, phase 2, `applyTx` (`Mempool/Update.hs:209-347`, `Mempool/Impl/Common.hs:383-405`). `intervene` is `Intervene` (a local client) or `DoNotIntervene` (a peer) | accepted: `{accepted: true, txid, state}`; rejected: `{accepted: false, stage, err_text, era_err_text, err_cbor, n2c_version}` |
| `{"op": "digests", "state": id, "nes": false?}` | see below | the digests |

`stage` says where a rejection came from: `decode` (the bytes are not a
transaction of the era; `err_text` is the `DecoderError`), `txMeasurePhase1`
(the measure check: Conway reports an oversized transaction as
`MaxTxSizeUTxO`), `txMeasurePhase2` (the measure that needs the UTxO: from Conway,
`ConwayTxRefScriptsSizeTooBig`, `Shelley/Ledger/Mempool.hs:780-786`), `applyTx` (a ledger predicate failure). As in
the node, `apply_tx` reads only the transaction's own keys from the loaded
snapshot (`roforkerReadTables`, `Mempool/Update.hs:239`; the in-memory
backend's `implRead`, `V2/InMemory.hs:118-119`) and then the mempool's diffs.
`err_text` is the `show` of the HFC `ApplyTxErr`; `era_err_text` is the
`show` of the era's `ApplyTxError`, the text `cardano-cli transaction submit`
prints; `err_cbor` is `encodeNodeToClient` of the `ApplyTxErr` at
`CardanoNodeToClientVersion19` (`NodeToClientV_23`), the bytes LocalTxSubmission
sends in `MsgRejectTx`. Accepted transactions' diffs are kept
(`prependMempoolDiffs`), so applying to the returned state threads them like
the mempool. The soft timeout (`MempoolTxTooSlow`) depends on wall-clock time
and is not modelled.

`digests` of the current (Shelley-based) era's `NewEpochState` with the UTxO
stowed back into it (`stowLedgerTables`, `Shelley/Ledger/Ledger.hs:422-490`),
each encoded with the ledger's `EncCBOR` at the era's `eraProtVerLow`:

| Key | Content |
|---|---|
| `ext_ledger_state_sha256` | SHA-256 of the `ExtLedgerState` encoded as the snapshot `state` file is written (`encodeL (encodeDiskExtLedgerState …)`, `Snapshots.hs:401-414, 467`); null for a ticked state |
| `utxo_sha256`, `utxo_size` | SHA-256 of the `UTxO` (a map in `TxIn` order) and its size |
| `pparams_cbor` | the current `PParams` |
| `pool_distr_cbor` | `nesPd`, the pool distribution leader election uses |
| `praos_state_cbor` | the chain-dependent protocol state (`PraosState`/`TPraosState`), its `Serialise` encoding; null for a ticked state |
| `gov_state_sha256` | SHA-256 of the era's `GovState` |
| `nes_cbor` | only with `"nes": true`: the whole `NewEpochState` |

The Python client (`load_snapshot`, `tick`, `apply_tx_detailed`, `apply_tx`,
`digests_detailed`, `digests`, `drop_state`) bind-mounts the snapshot and
config directories read-only into the container (`mounts=`).

## Ledger-rule vectors (EVID-6)

`tests/conformance/vectors/ledger/apply_tx.jsonl` holds 500 devnet
transactions with the 11.2.4 verdict on each, agreed by the oracle and a live
cardano-node 11.2.4; `tests/conformance/test_ledger_apply_tx_vectors.py`
runs them offline. To regenerate:

1. `infra/devnet/devnet-run --purpose "…" --duration 20m -- infra/ledger-oracle/scripts/apply_tx_devnet.sh`
   on the devnet host. In one network-less container of the devnet-init image
   (`scripts/apply_tx_corpus.py all`) it creates a `conway` environment,
   forges a chain with `db-synthesizer`, stores the ledger snapshot at the
   ImmutableDB tip `S` with `db-analyser --store-ledger`, builds the corpus
   with `cardano-cli conway transaction build-raw`/`sign`, and submits every
   transaction to a non-forging, peerless cardano-node opened on that
   ImmutableDB (tip `S`, so its mempool ticks to `S + 1`).
2. Copy `$DEVNET_LOG_DIR/<project>-applytx/` back from the host.
3. `scripts/apply_tx_corpus.py roundtrip --out <dir>` in the devnet-init
   image with `--security-opt seccomp=unconfined` (lsm-tree's io_uring):
   `snapshot-converter` Mem → LSM → Mem.
4. `python -m vibe.tools.oracle.apply_tx_vectors --run <dir>` replays the run
   through the oracle, requires every verdict and error text to equal the
   node's, requires the round-tripped snapshot's digests to equal the
   original's, and freezes the vectors, the snapshot and the genesis files
   (no keys). `--check` replays the committed fixture instead.

## Python client

`packages/vibe-tools/src/vibe/tools/oracle/ledger.py`
(`SubprocessLedgerOracle`) starts `docker run -i … serve` and implements
`LedgerOracle.decode`, `load_snapshot`, `tick`, `apply_tx` and `digests` from
the oracle contract (`vibe.tools.oracle.types`). Override the image with
`VIBE_LEDGER_ORACLE_IMAGE`.

## Scope

This image serves the decode endpoints of m7.0.8 and the `decode_primitive`
and ledger-state endpoints of m7.0.10. `apply_block` (m7.0.11) and the extras
of m7.0.10b (`gen-header`, storage-model traces, …) extend this same program;
a consumer module may add an endpoint here in its own PR. Snapshots are the
v1 in-memory format; LSM snapshots go through `snapshot-converter` first.
