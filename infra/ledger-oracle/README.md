# Ledger oracle (cardano-node 11.2.4 libraries)

A small Haskell program that links the **exact library set of cardano-node
11.2.4** and answers decode questions for vibe-node's conformance tests. It is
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
| `version` | linked package versions, compiler, supported kinds and eras |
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

## Python client

`packages/vibe-tools/src/vibe/tools/oracle/ledger.py`
(`SubprocessLedgerOracle`) starts `docker run -i … serve` and implements
`LedgerOracle.decode` from the oracle contract
(`vibe.tools.oracle.types`). Override the image with
`VIBE_LEDGER_ORACLE_IMAGE`.

## Scope

This image serves the decode endpoints of m7.0.8. The ledger-state endpoints
(`load_snapshot`, `tick`, `apply_tx`, `digests`: m7.0.10; `apply_block`:
m7.0.11) and the extras of m7.0.10b (`gen-header`, storage-model traces, …)
extend this same program; a consumer module may add an endpoint here in its
own PR.
