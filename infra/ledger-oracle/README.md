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
compares them with the release notes. That test's whole run (goldens, header
list lengths, the cardano-cli cross-check) is frozen in
`tests/conformance/vectors/oracle-decode/` by
`python -m vibe.tools.oracle.decode_vectors` (`--check` re-runs it) and
checked offline by `tests/conformance/test_ledger_oracle_decode_vectors.py`.

ouroboros-consensus 5.5.0.0 is a single package with public sublibraries; the
former `ouroboros-consensus-cardano` and `ouroboros-consensus-protocol`
packages no longer exist, which is why the release notes list no separate
version for them.

## Build (reproducible)

```bash
# from the repository root; build natively (arm64 or amd64), never emulated
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --output type=image,name=vibe-node/ledger-oracle:11.2.4,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/ledger-oracle:11.2.4   # compare with the pins below
docker run --rm vibe-node/ledger-oracle:11.2.4 --version
```

As with the toolbox image (`infra/haskell-oracle/README.md`), the containerd
image store ends this build with `ERROR: exporter option "rewrite-timestamp"
conflicts with "unpack"` **after** `naming to ... done`; the image is complete.
Do not rely on the exit status: compare the image ID.

The build is reproducible: the base image is pinned by digest, every apt
package comes from one snapshot.debian.org timestamp (`DEBIAN_SNAPSHOT`), the
C libraries are pinned by git revision and the Haskell packages by the freeze
file and index-state, apt's and ldconfig's logs and caches are deleted in the
layer that writes them, file times are clamped to `SOURCE_DATE_EPOCH` (the
11.2.4 release time, as for the toolbox) by `rewrite-timestamp`, and
`--provenance=false` leaves out the attestation (it embeds a timestamp).
GHC 9.6.7 compiles the oracle to the same binary on every build. Two builds
with the `build` and `runtime` stages uncached (`--no-cache-filter
build,runtime`) gave the same image ID.

### Pinned image

| Arch | Image ID (containerd image store: manifest digest) | Image ID (classic store: config digest) |
|------|-----------------------------------------------------|------------------------------------------|
| arm64 (m7.0.10b) | `sha256:cc1471885dd7d1aca648e84d304e09314a3afae9350ec95c84a3c3a3c4fec573` | `sha256:ef03a1933eec903c5e68c1df7afff09533431ec6745566c616d603ca217b9ed1` |
| arm64 (m7.1.3: `encode_primitive`, Coders decoders) | `sha256:2d9f6beccffbb6f984c679bdccac08dd644b86beeb2f6c3b814b894aa2bcd04f` | `sha256:3c1ae9383757969d800a953abea53bb7c03b3e3e0a89002c0338e10cd7b7dad0` |
| arm64 (m7.3.6: m7.1.3 + `leader_value`, `check_is_leader`) | `sha256:23fb2c03665be3b5b091ff3b1d3343137e6d4f3d23dbafeac342c037aae90dd8` | `sha256:d3546dc3f767e5495a4a60a93a1a8d930140d75a3677ce76b80d594c9760981c` |
| arm64 (m7.3.12: m7.3.6 + `summary`) | `sha256:e3949e62817bb893123dc6d908d567ddceb18f27827cf80e5bf0f7bfe4f5d9ae` | `sha256:3397fc3dfff2388c6901256e7f949d8bfed7afc508f34eeebf99ffd9c897a44e` |
| arm64 (m7.0.10c: m7.3.12 + `gen-header`, `gen-header-seeded`) | `sha256:df7a7c36640bea8bfbce62bd99dfcbe5a438bc6d17900999382a878e7672db20` | `sha256:e5118f0f8faa6f4a578aad0fd3071d90696e30e324c7b43a7f23dda516b3a47c` |
| arm64 (m7.5.7: m7.0.10c + `plutus.*`, ghcup pinned) | `sha256:a947ed9ac6f94febf87e5112101471aada818a669c4d319fedb395c2363433ee` | `sha256:24a6d0ce15e973d316d8ab155fb47617e7786615c1fd4603664d3e33b58504ba` |
| arm64 (m7.5.7r: m7.5.7 + m7.5.9a's `plutus.tx_info_to_data` shape, `plutus.ledger_api_from_data`) | `sha256:60b91defdec2f1d17af63328d6a69f54485777afbd4a42d362223fcfc862510e` | `sha256:bacd49319d7d4c2978b93fe86453528adebe6029573a758fbf0cd466dca886e6` |
| arm64 (e3: m7.5.7r + `envelope_checks`, `verify_header_integrity`, `ledger_view_forecast`, `protocol_ledger_view`, `translate_era`, `translate_chain_dep_state`) | `sha256:04ad95cf9927c106081debb205aef13eafb5d07d161f9b4778f1af704d723f85` | `sha256:254d7f27bb1e91f3d6e10f891425f8c8bdbf7e7d52e3991b91cd0f65d1f1c5ab` |
| arm64 (e4: e3 + `block_integrity` (m7.3.8c), `encode_real_point`/`decode_real_point`/`decode_snapshot_envelope` (VNODE-637), `map_term`/`set_term` (VNODE-624)) | `sha256:0d75268a21b0d6b1be8c1976c1e2716e454c3d78e5931f2dcd16845bba9ab30f` | `sha256:cc7754fdd61fc673bc5b18deb2cf9a1516e5e5f15018dc44b5ca25876b86714f` |
| arm64 (e5: e4 + `apply_block` (m7.0.11a)) | `sha256:f75505101b61bb5812cc71b2eb3a2e532f8b89841119dee4d2adff782fbc3060` | `sha256:79cf65c86805dacb025671758eaf63b6cdd9d3a86d6fdfe10a66735868b5c60e` |
| arm64 (e6: e5 + the `chaindb_*` session ops (m7.0.11 part b)) | `sha256:56c884a4f9039bd6bbd31a7f7c1dddc2b70a1bb34a7a079ebf74378bf1d5b900` | `sha256:c0c024df525f2e2b6467d6a7adae794f6d61079f4293f6c37d54af63f64cc7d9` |
| arm64 (e7: e6 + `block_txids` (VNODE-534), `digests_ext` and `apply_block`'s `ext_digest`, `scripts_needed` (VNODE-713) (m7.0.11c)) | `sha256:47a3d1a8243b86be85a667e4cd2ee9d50016db488ff852fb62c06473e1246b6c` | `sha256:13c243d8bf7c334fb74b3a3196ac60eb4b3259dd5f3eb4ba84c41db9aa0964a8` |
| amd64 (e7: the same source, two builds by a BuildKit builder of its own, OCI and Docker exports loaded (`scripts/build_e7_oci.sh`, m7.0.11c)) | `sha256:38c9e803aa90c5fea4cd11e2c82fe64fe43262618dde805b7f447c275f0cbb49` | `sha256:b6c7702c35b4dc253ff974958ed79f6a4be684693264bb46e2522add2fc8c173` |
| amd64 (e8: e7 + the LoE sessions (M7.0.16c); two builds on the deps image `sha256:414a8371…` (`scripts/build_e8.sh`); no arm64 e8) | none (built on the classic store only) | `sha256:dc511eb95cc808175eedcd40d6e6522cfe0fb8ffb4d220f4cb5265258b843182` |

The m7.1.3 build answers every frozen vector of the earlier one identically
(`primitive_table --check`: 904 rows, `encode_vectors --check`: 86,
`n2c_vectors --check`: 12 steps, `apply_tx_vectors --check`: 500 vectors) and
writes the 585 rows of `coders_table --check`; two builds, the second with
`--no-cache-filter build,runtime`, gave the same ID. Both stay pinned: the
vectors frozen before m7.1.3 record the earlier ID. (A draft m7.1.3 build,
before `half`/`float` used `double2Float`, was never recorded by a merged
vector and is not pinned.) The m7.1.3 cabal change rebuilds the `deps` stage
the storage-traces exporter builds from; the exporter's ID is unchanged
(`sha256:452a1fbc…`, two builds) and `storage_traces --check` is identical.

The m7.3.6 build is the m7.1.3 source plus `LedgerOracle.Leader` (the
`leader_value` and `check_is_leader` endpoints, below) and the
`non-integral` dependency they need. It answers every frozen vector of the
two earlier builds identically (`primitive_table --check`: 904 rows,
`encode_vectors --check`: 86, `coders_table --check`: 585,
`n2c_vectors --check`: 12 steps, `apply_tx_vectors --check`: 500 vectors,
`praos_state_vectors --check`: 44) and writes the 12,000 + 600 rows of
`leader_vectors` (`--check` compares them); two builds, the second with `--no-cache-filter
build,runtime`, gave the same ID. All three stay pinned: the earlier vectors
record the earlier IDs. (A draft m7.3.6 build made before m7.1.3 merged,
`sha256:97c0e7cd…`, answered the same leader tables byte for byte; the
tables now record the m7.3.6 ID, so no vector records the draft and it is
not pinned.)
The m7.3.6 cabal change rebuilds the `deps` stage again; the storage-traces
and hfc-history exporters built from it keep their pinned IDs
(`sha256:9ed286a8…`, `sha256:e1e90193…`).

The m7.3.12 build is the m7.3.6 source plus the `summary` op (below). It
changes only `src/LedgerOracle/Ledger.hs`, not the cabal files, so the `deps`
stage and every exporter built from it are unchanged. It answers every frozen
vector of the earlier builds identically (`primitive_table --check`: 904
rows, `encode_vectors --check`: 86, `coders_table --check`: 585,
`n2c_vectors --check`: 12 steps, `apply_tx_vectors --check`: 500 vectors,
`leader_vectors --check`: 12,000 + 600 rows, `praos_state_vectors --check`:
44) and writes the HFC summary vectors (`hfc_summary_vectors --check`
compares them); two builds, the second with `--no-cache-filter
build,runtime`, gave the same ID. All four stay pinned: the earlier vectors
record the earlier IDs.

The m7.0.10c build is the m7.3.12 source plus Haskell's `gen-header` and our
`gen-header-seeded` (the `gen-header-deps` and `gen-header-build` stages,
"Header generator (gen-header, m7.0.10c)" below), with the `summaryOp`
haddock corrected. The `deps` stage is unchanged, so every exporter built
from it keeps its pinned ID. It was built as `vibe-node/ledger-oracle:11.2.4-m7010c`
and again, with `--no-cache-filter build,gen-header-deps,gen-header-build,runtime`
(all four stages re-ran), as `11.2.4-m7010c-b`: the same ID. It answers every
frozen vector of the earlier builds identically (`primitive_table --check`:
904 rows, `encode_vectors --check`: 86, `coders_table --check`: 585,
`n2c_vectors --check`: 12 steps, `apply_tx_vectors --check`: 500 vectors,
`leader_vectors --check`: 12,000 + 600 rows, `praos_state_vectors --check`:
44, `hfc_summary_vectors --check`: 6; no file changed) and wrote the gen-header vectors (below). All five stay
pinned: the earlier vectors record the earlier IDs. The shared
`vibe-node/ledger-oracle:11.2.4` tag is moved to this ID only after the
module merges.

The m7.5.7 build is the m7.0.10c source plus `LedgerOracle.Plutus` (the
`plutus.*` endpoints, "Plutus ledger-API endpoints (m7.5.7)" below; the
cabal file adds the module and `prettyprinter`, already in the build plan,
so `cabal build --only-dependencies` is "Up to date"), with the toolchain
stage's ghcup download pinned to version 0.2.7.1 by URL and SHA-256 (the
same ghcup binary the unversioned URL served before) and the
`encodeQueryHardForkResult` citation corrected to `Query.hs:577-581`. The
toolchain stage was rebuilt from scratch. It was built as
`vibe-node/ledger-oracle:11.2.4-m757`, again from the final sources as
`11.2.4-m757b`, and with `--no-cache-filter build,gen-header-deps,gen-header-build,runtime`
as `11.2.4-m757-c`: the same ID each time. It answers every frozen vector
of the earlier builds identically (`primitive_table --check`: 904 rows,
`encode_vectors --check`: 86, `coders_table --check`: 585,
`n2c_vectors --check`: 12 steps, `apply_tx_vectors --check`: 500 vectors,
`leader_vectors --check`: 12,000 + 600 rows, `praos_state_vectors --check`:
44, `hfc_summary_vectors --check`: 6, `cost_model_vectors --check`: 52,
`header_vectors --check`: 132, `envelope_vectors --check`: 201,
`genheader_vectors --check`: the three files regenerated byte for byte; no
file changed). All six
stay pinned: the earlier vectors record the earlier IDs.

The m7.5.7r build is the m7.5.7 source with `plutus.tx_info_to_data` in the
request and answer shape module m7.5.9a's recorder uses (`tx_info` in,
`version` `"PV1"` to `"PV4"` and `error` out) and m7.5.9a's
`plutus.ledger_api_from_data`; nothing else changed, so the toolchain and
`deps` stages came from the cache. It was built as
`vibe-node/ledger-oracle:11.2.4-m757r` and, with `--no-cache-filter
build,gen-header-deps,gen-header-build,runtime`, as `11.2.4-m757r-c`: the same
ID. It answers every frozen vector of the earlier builds identically (the
same eleven `--check` runs and `genheader_vectors` as for m7.5.7; no file
changed), the requests of the uplc fork's `ledger_api_1.71.0.0.golden.json`
identically except the `Ptr` addresses inside flat failure texts, which
differ from one run to the next of the same image too (`docs/specs/gaps/plutus.md`,
"flat failure text inside `CBORDeserialiseError` is not reproducible"), and
the 300 `translations.cbor` instances with the same `data`. The m7.5.7
image stays pinned because the uplc fork's golden records it. All seven stay
pinned.

The e3 build is the m7.5.7r source plus wave E3's three op modules:
`LedgerOracle.Envelope` (m7.3.8b: `envelope_checks`,
`verify_header_integrity`), the `ledger_view_forecast` and
`protocol_ledger_view` ops in `LedgerOracle.Ledger` (m7.3.11a) and
`LedgerOracle.Translate` (m7.3.15: `translate_era`,
`translate_chain_dep_state`). The cabal file only lists the two new modules;
no package or version changed, so `cabal build --only-dependencies` is "Up to
date" and the toolchain stage came from the cache. The sources had never
been compiled, and GHC 9.6.7 needed four type fixes, none of which changes
an answer: the ledger view's minor version is parsed as `Word32` (`pvMinor`'s
type in cardano-ledger-core 1.23.0.0), `Ledger.hs` enables
`AllowAmbiguousTypes` for its `@era`-applied helpers, `Translate.hs` imports
`Decoder` from `Codec.CBOR.Decoding`, and its `epoch` is parsed as `Word64`
(`EpochNo`'s field). It was built as `vibe-node/ledger-oracle:11.2.4-e3` and,
with `--no-cache-filter build,gen-header-deps,gen-header-build,runtime`, as
`11.2.4-e3-c`: the same ID. It answers every frozen vector of the earlier
builds identically (the same eleven `--check` runs and `genheader_vectors`
as for m7.5.7; no file changed) and wrote the ledger-view forecast vectors
("Ledger-state endpoints" below). All eight stay pinned.

The e4 build is the e3 source plus `LedgerOracle.BlockIntegrity` (m7.3.8c:
`block_integrity`), `LedgerOracle.RealPoint` (VNODE-637: `encode_real_point`,
`decode_real_point`, `decode_snapshot_envelope`) and the `map_term` and
`set_term` primitive decoders in `LedgerOracle.Primitive` (VNODE-624). No
package or version changed, so the `deps` stage came from the cache and the
freeze file is unchanged. `RealPoint.hs` had never been compiled, and GHC
9.6.7 rejected its `NotOrigin` (not in scope there); it now uses
cardano-slotting's `At`, the constructor consensus's `pattern NotOrigin t =
Cardano.At t` stands for (`Ouroboros/Consensus/Block/Abstract.hs:325-326`),
which changes no answer. It was built as `vibe-node/ledger-oracle:11.2.4-e4`
and, with `--no-cache-filter build,gen-header-deps,gen-header-build,runtime`,
as `11.2.4-e4-c`: the same ID. It answers every frozen vector of the earlier
builds identically, and no file changed (`primitive_table --check`: 904 rows,
`encode_vectors --check`: 86, `coders_table --check`: 597,
`n2c_vectors --check`: 12 steps, `apply_tx_vectors --check`: 500 vectors,
`leader_vectors --check`: 12,000 + 600 rows, `praos_state_vectors --check`:
44, `hfc_summary_vectors --check`: 6, `cost_model_vectors --check`: 52,
`header_vectors --check`: 132 Praos and 310 TPraos rows,
`envelope_vectors --check`: 201, `genheader_vectors --check`: the three files
regenerated byte for byte, `genheader_crafted --check`: 23,000 samples,
`ledger_view_forecast_vectors --check`: 2, `block_body_vectors --check`: 202,
`drep_pulser_vectors --check`: 3, `epoch_boundary_vectors --check`: 9 cases,
`era_translation_vectors --check`: 11, `nes_ru_probe_vectors --check`: 41,
`plutus_script_vectors --check`: 151, `reward_info_vectors --check`: 2).
`tests/conformance/consensus/test_block_integrity_oracle.py` passes live
against it (319 requests). The RealPoint and `Term`-keyed map tables are not
recorded from it yet (held off, `docs/development/milestones.md`). All nine
stay pinned.

The e5 build is the e4 source plus the `apply_block` op in
`LedgerOracle.Ledger` (m7.0.11a, VNODE-560: "Block application endpoint"
below). No package or version changed, so the `deps` stage came from the
cache and the freeze file is unchanged. It was built as
`vibe-node/ledger-oracle:11.2.4-e5` and, with `--no-cache-filter
build,gen-header-deps,gen-header-build,runtime`, as `11.2.4-e5-c`: the same
ID. It answers every frozen vector of the earlier builds identically, and no
file changed (`primitive_table --check`: 904 rows, `encode_vectors --check`:
86, `coders_table --check`: 597, `n2c_vectors --check`: 12 steps,
`apply_tx_vectors --check`: 500 vectors, `leader_vectors --check`: 12,000 +
600 rows, `praos_state_vectors --check`: 44, `hfc_summary_vectors --check`: 6,
`cost_model_vectors --check`: 52, `header_vectors --check`: 132 Praos and 310
TPraos rows, `envelope_vectors --check`: 201, `genheader_vectors --check`: the
three files regenerated byte for byte, `genheader_crafted --check`: 23,000
samples, `ledger_view_forecast_vectors --check`: 2, `block_body_vectors
--check`: 202, `drep_pulser_vectors --check`: 3, `epoch_boundary_vectors
--check`: 9 cases, `era_translation_vectors --check`: 11,
`nes_ru_probe_vectors --check`: 41, `plutus_script_vectors --check`: 151,
`reward_info_vectors --check`: 2). `test_block_integrity_oracle.py` passes
live against it. The block verdicts (`block_vectors`, 659 cases) are frozen
from it. All ten stay pinned.

The e6 build is the e5 source plus the ChainDB session ops in the new
`LedgerOracle.ChainDB` (m7.0.11 part b, VNODE-712: "ChainDB session
endpoints" below) and their dispatch in `LedgerOracle.Rpc`. The cabal file
adds that module and two dependencies, `directory` (1.3.8.5) and `random`
(1.3.1), both already in the freeze file (cardano-node 11.2.4's set), so the
freeze file is unchanged; the `deps` stage re-ran on the changed cabal file
and built nothing new. It was built as `vibe-node/ledger-oracle:11.2.4-e6`
and, with `--no-cache-filter build,gen-header-deps,gen-header-build,runtime`,
as `11.2.4-e6-c`: the same ID (`sha256:56c884a4…`; config digest
`sha256:c0c024df…`, from `docker save | tar -xO manifest.json`). It answers
every frozen vector of the earlier builds identically, and no file changed
(`primitive_table --check`: 904 rows, `encode_vectors --check`: 86,
`coders_table --check`: 597, `n2c_vectors --check`: 12 steps,
`apply_tx_vectors --check`: 500 vectors, `leader_vectors --check`: 12,000 +
600 rows, `praos_state_vectors --check`: 44, `hfc_summary_vectors --check`: 6,
`cost_model_vectors --check`: 52, `header_vectors --check`: 132 rows,
`envelope_vectors --check`: 201, `genheader_vectors --check`: the three files
regenerated byte for byte, `genheader_crafted --check`: 23,000 samples,
`ledger_view_forecast_vectors --check`: 2, `block_body_vectors --check`: 202,
`drep_pulser_vectors --check`: 3, `epoch_boundary_vectors --check`: 9 cases,
`era_translation_vectors --check`: 11, `nes_ru_probe_vectors --check`: 41,
`plutus_script_vectors --check`: 151, `reward_info_vectors --check`: 2,
`block_vectors --check`: 659 cases and the control, `certs_governance_vectors
--check`: 367, `conway_tx_vectors --check`: 1,738, `datum_memo_probe_vectors
--check`: 18, `deleg_pool_vectors --check`: 67 cases at 3 protocol versions,
`script_integrity_vectors --check`: 52, `tx_out_vectors --check`: 265, and
`script_context_vectors`' 924 cases equal apart from the recorded image ID).
The chain-selection scenarios (`chaindb_vectors`, 380 scenarios, 3,097
blocks given) are frozen from it. All eleven stay pinned.

The e7 build is the e6 source plus `block_txids` (VNODE-534 for M7.1.12,
reused by M7.1.15 VNODE-561: "Block transactions endpoint" below) in the new
`LedgerOracle.BlockTxIds`, `digests_ext` with `apply_block`'s `ext_digest`
option in `LedgerOracle.Ledger` (the `ExtLedgerState` digest without the
UTxO: "Ledger-state endpoints" below), and `scripts_needed` (VNODE-713, for
M7.4.7's direct comparison of vibe's `get_conway_scripts_needed`: "Scripts
needed endpoint" below) in the new `LedgerOracle.ScriptsNeeded` (m7.0.11c).
`BlockIntegrity` now exports its `decodeBlock`, which `block_txids` reuses,
and `Ledger` its `decodeEraTx` (`apply_tx`'s transaction decoder, lifted out
of `decodeGenTx` unchanged), which `scripts_needed` reuses. Every other op
answers as in e6 (the `version` op's `ops` list grows by the three names). No
package is added: the new modules' imports come from `cardano-ledger-core`,
`cardano-ledger-alonzo`, `cardano-ledger-conway`, `cardano-ledger-binary`,
`cardano-crypto-class`, `ouroboros-consensus:cardano`, `containers` and
`microlens`, all already in `build-depends`, so the freeze file is unchanged;
the `deps` stage re-ran on the changed cabal file and built nothing new. It
was built natively, from the repository root, as
`vibe-node/ledger-oracle:11.2.4-e7` and, with `--no-cache-filter
build,gen-header-deps,gen-header-build,runtime`, as `11.2.4-e7-c`: the same
ID (`sha256:47a3d1a8…`; config digest `sha256:13c243d8…`, from `docker save
| tar -xO manifest.json`):

```bash
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --output type=image,name=vibe-node/ledger-oracle:11.2.4-e7,rewrite-timestamp=true \
  infra/ledger-oracle
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --no-cache-filter build,gen-header-deps,gen-header-build,runtime \
  --output type=image,name=vibe-node/ledger-oracle:11.2.4-e7-c,rewrite-timestamp=true \
  infra/ledger-oracle
```

It answers every frozen vector of the earlier builds identically, and no
file changed (`primitive_table --check`: 904 rows, `encode_vectors --check`:
86, `coders_table --check`: 597, `n2c_vectors --check`: 12 steps,
`apply_tx_vectors --check`: 500 vectors, `leader_vectors --check`: 12,000 +
600 rows, `praos_state_vectors --check`: 44, `hfc_summary_vectors --check`:
6, `cost_model_vectors --check`: 52, `header_vectors --check`: 132 Praos and
310 TPraos rows, `envelope_vectors --check`: 201, `genheader_vectors
--check`: the three files regenerated byte for byte, `genheader_crafted
--check`: 23,000 samples, `ledger_view_forecast_vectors --check`: 2,
`block_body_vectors --check`: 202, `drep_pulser_vectors --check`: 3,
`epoch_boundary_vectors --check`: 9 cases, `era_translation_vectors
--check`: 11, `nes_ru_probe_vectors --check`: 41, `plutus_script_vectors
--check`: 151, `reward_info_vectors --check`: 2, `block_vectors --check`:
659 cases and the control, and with `--chain devnet-conway-tx-chain` 379
cases and the control, `certs_governance_vectors --check`: 367,
`datum_memo_probe_vectors --check`: 18, `deleg_pool_vectors --check`: 67
cases at 3 protocol versions, `script_integrity_vectors --check`: 52,
`tx_out_vectors --check`: 265, `script_context_vectors`' 924 cases equal
apart from the recorded image ID, `chaindb_vectors --check`: 380 scenarios
and the controls, and `replay_vectors --check` of `devnet-replay` (108
blocks) and `tx-chain-replay` (63 blocks): every block, the end state and the
control). `conway_tx_vectors`' 1,857 frozen rows, each asked again from its
own stored input (a mutation's base and patch, a preview transaction by
index, a probe's or witness row's CBOR), all answer identically too; its
`--check` itself reports a difference because it redraws the mutation corpus,
and on this source 18 of the 1,000 Hypothesis draws differ from the frozen
ones (the 51 bases are unchanged). That is not the image: e3 (the build that
froze those rows), e6 and e7 give the same redrawn rows byte for byte. The
draw mixes in constants from the loaded local modules (the tool's docstring),
and a source change since the freeze moved it; the tests read the frozen
patches. `tests/conformance/differential/block/test_e7_ops_oracle_live.py`
(marker `oracle`) passes against it, all 9 tests: `block_txids` against the
producer's transaction ids in `devnet-conway-tx-chain/chain.json`,
`digests_ext` and `ext_digest` against e5's frozen per-block
`ext_ledger_state_sha256` and the snapshots' `state` files, `scripts_needed`
against vibe's `get_conway_scripts_needed` on a hand-built transaction and
the tx chain's 16 transactions. All twelve stay pinned.

**The amd64 e7 pin (m7.0.11c).** A first amd64 build of the e7 source, made
natively on the devnet host with the two commands above
(`scripts/build_e7_native.sh`, a Docker daemon with the classic image
store), did not reproduce: `11.2.4-e7` was
`sha256:66cca6c9…` and `11.2.4-e7-c` `sha256:07af9711…` (config digests,
shortened here because every full digest in this README counts as a pin for
the evidence gate). Every file the
runtime stage copies was the same in both: `ledger-oracle`
`c9fb15a2…`, `gen-header` `cc179674…`, `gen-header-seeded` `8892be54…`,
`gen-header/versions.json` `be68bfc8…`, `libsodium.so.23.3.0` `3a0c58ff…`,
`libsecp256k1.so.2.0.2` `e395bbdf…` (SHA-256). What differed was the file
times: they were the build's own, not `SOURCE_DATE_EPOCH`, so every layer
after the base differed. The classic store's exporter does not apply
`rewrite-timestamp=true`; the containerd image store (which the arm64 pins
were built on) and BuildKit's own exporters do. Neither ID was pinned, and
both images are gone.

The pinned amd64 build is `scripts/build_e7_oci.sh` (run through the devnet
lock, long slot). It creates a `docker-container` BuildKit builder of its own
(`moby/buildkit:v0.23.2`, the BuildKit of the arm64 pins), builds e7 twice
in it with the README's flags (the plain build, then `--no-cache-filter
build,gen-header-deps,gen-header-build,runtime`), each build writing two
archives from the same solve, `--output type=oci,dest=…,rewrite-timestamp=true`
and `--output type=docker,dest=…,rewrite-timestamp=true` (the classic store's
`docker load` needs the Docker archive's `manifest.json`; it refuses an OCI
layout alone), removes the builder, `docker load`s the Docker archives and
compares. On 2026-12-27 both builds gave OCI manifest `sha256:38c9e803…`,
config `sha256:b6c7702c…` in the OCI and the Docker archive, and loaded image
ID `sha256:b6c7702c…` (the full digests are in the table; the Docker
archive's manifest, the same image in Docker media types, is
`sha256:54b9d9c6…`). The build ran with buildx 0.23.0 against Docker 28.1.1;
`--version` answers `ledger-oracle for cardano-node 11.2.4 (ghc-9.6.7)`.

`scripts/oracle_checks_devnet.sh` runs the frozen-vector `--check` modes and
the oracle-marked conformance tests on the devnet host (`infra/devnet/devnet-run
--slot long … -- infra/ledger-oracle/scripts/oracle_checks_devnet.sh`), in the
shipped commit's devnet-tests image, against `VIBE_LEDGER_ORACLE_IMAGE`
(default `11.2.4-e7`); `ALLOW_UNPINNED=1` lets a build that is not pinned
answer (never a freeze). With the unpinned amd64 build above, every answer the
checks compare was the arm64 pins' byte for byte: `block_vectors --check`
(659 cases and the control; with `--chain devnet-conway-tx-chain` 379 and the
control), `replay_vectors --check` of `devnet-replay` (108 blocks) and
`tx-chain-replay` (63 blocks, the end state and the control),
`scripts_needed_haskell cases --check`, `scripts_needed_cases --check` and
`chaindb_vectors --check`; of the
oracle tests, `test_e7_ops_oracle_live.py` (`block_txids`, `digests_ext`,
`apply_block`'s `ext_digest`, `scripts_needed`; 9), the envelope tests and the
state tests that run unpinned passed. The tests that need a pinned image
skipped or (the three that check the pin) failed, as they must.

With the pinned amd64 build (`sha256:b6c7702c…`, 2026-12-27; no
`ALLOW_UNPINNED`), the same checks again give every frozen answer byte for
byte: `block_vectors --check` (659 and the control; tx chain 379 and the
control), both `replay_vectors --check`, `scripts_needed_haskell cases
--check`, `scripts_needed_cases --check` and `chaindb_vectors --check` (380
scenarios and the controls). The oracle tests all pass (32; the one skip is
`test_hfc_summary_vectors.py`'s preview-state case, which needs a preview
snapshot). `utxo_order_cases --check` differs on the one row of the finding
below, and only there, equal with the unit IDs masked. The same run froze
M7.4.6's block-tail cases (`BBODY_FREEZE=1`) and M7.4.23's tick-only
boundaries (`HFPV11_FREEZE=1`) with this image.

**e8 (M7.0.16c, VNODE-807 T3): amd64 only.** e8 is the e7 source plus the
LoE sessions ("LoE sessions" above): `chaindb_open`'s `loe` flag and the ops
`chaindb_set_loe`, `chaindb_trigger_reprocess` and `chaindb_restart`, all in
`LedgerOracle.ChainDB`. Every other op answers as in e7, an e6/e7 ChainDB
session included (its answers gain no field), and the `version` op's `ops`
list grows by the three names. No package is added: the new imports come from
`base`, `aeson`, `ouroboros-consensus` and `ouroboros-network:api`, all
already in `build-depends`, so the freeze file is unchanged.

e8 is built on the devnet host's classic image store by
`scripts/build_e8.sh`, the way genesis-traces is pinned ("Genesis traces",
`build_genesis_traces.sh`): twice on top of the deps image
`vibe-node/ledger-oracle-deps:11.2.4-m7010`
(`sha256:414a8371…`, the full ID in the Base row of "Genesis traces"),
the base genesis-traces is pinned on, the second time with the `build`
stage (the oracle's own compile, the only source e8 changes) uncached, and
the two image IDs compared. As `build_genesis_traces.sh` uncaches only
`gt-build`, the gen-header stages (e7's source and dependencies) and the
runtime's apt layer stay cached: uncaching them would fetch their package
tarballs and apt packages again on every build. `OFFLINE=1` builds with
`--network none`, so a layer the host's build cache lacks fails instead of
downloading. The script never builds the deps image and never downloads GHC or
the dependency set: it refuses (exit 3) when the deps image is missing or
when its build-plan files (`cabal.project`, the freeze file,
`ledger-oracle.cabal`, which the `build` stage compiles against, since the
`deps` stage is replaced by the image) are not the tree's, and warns when the
deps image is not `414a8371…`.

```bash
infra/devnet/devnet-run --slot long --purpose 'M7.0.16c amd64 ledger-oracle e8 build' \
    --duration 3h -- infra/ledger-oracle/scripts/build_e8.sh

# The builds the script runs, from the repository root (the second adds
# --no-cache-filter build and is named ...-e8-rebuild):
docker buildx build --progress=plain --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --target runtime \
  --build-context deps=docker-image://vibe-node/ledger-oracle-deps:11.2.4-m7010 \
  --output type=image,name=vibe-node/ledger-oracle:11.2.4-e8,rewrite-timestamp=true \
  infra/ledger-oracle
```

**So e8's reproducibility is shown on top of that pinned deps image, not from
the toolchain up.** The e7 builds above (`build_e7_oci.sh`, the arm64 pins)
built their own `deps` stage from the toolchain and are the toolchain-level
proof for e7's deps stage; this README does not establish that `414a8371…`
equals that stage ("Genesis traces" notes that it differs from the
`3989755b…` "Mempool traces" records). That gap is VNODE-813. The deps ID is
recorded as e8's base wherever its pin is described: here, in
`vibe.tools.oracle.ledger` (`LOE_SESSION_BASE_DEPS_IMAGE_ID`), and in
`loe-scenarios.meta.json` (`oracle.base_deps_image_id`).

Built 2026-12-30 on the devnet host (Docker 29.5.0, buildx 0.34.0, classic
store), on the deps image `sha256:414a8371…`: build 1 and build 2 (the
`build` stage uncached) both gave `sha256:dc511eb95cc808175eedcd40d6e6522cfe0fb8ffb4d220f4cb5265258b843182`, the
amd64 pin in the table above. The build fetched the packages listed under
"Downloads of the M7.0.16c builds" below.

#### Downloads of the M7.0.16c builds

The e8 build and the genesis-traces build ("Genesis traces", 2026-12-30) were
the first on the devnet host whose build cache lacked their package layers.
So each fetched them once, with Elder Millenial's approval for this list. Every
Haskell tarball was checked against the SHA-256 in its repository's signed
index (`01-index.tar`, TUF-verified by `cabal update` against the root keys
in `cabal.project`), and the SHA-256s below are read from those indexes in
the deps image. The three CHaP tarballs `gt-build` and `gen-header-build`
read are also checked against the Dockerfiles' pins.

| Package | Repository | SHA-256 | Fetched by |
|---------|------------|---------|------------|
| `fgl-5.8.3.1` | Hackage | `02f71384d3f286f8473a58c55ed3ca040f4d142ca4badf5c024ab077bc40362f` | genesis-traces `gt-deps` |
| `generics-sop-0.5.1.4` | Hackage | `616a1c2176097469f9514e76d979fffdbc12d569f44fd01deb14377c7888797e` | `gt-deps` |
| `graphviz-2999.20.2.1` | Hackage | `8ffc0fa59e01de47f9802ed1ca486c6d000babb51d7da7cd17c85ef068d7b382` | `gt-deps` |
| `pipes-4.3.16` | Hackage | `f4e16ecf010fd681a56e6216ab1bd429f3c9bc962ec032e32cfd23e374e97498` | `gt-deps` |
| `polyparse-1.13.1` | Hackage | `395b89ed9901e9b19eaa652d2a17b9d1ed04c111b2cd92b8996868bea642bfd6` | `gt-deps` |
| `quickcheck-dynamic-4.0.1` | Hackage | `f0d62e0b91d6e529511ab54b8986c211fbae951cf63fe3102fa9b757fd988044` | `gt-deps` |
| `quickcheck-state-machine-0.10.4` | Hackage | `7d226a623b27978a7b8a65e88a442a6dbb6c7f55a48ed803eedbd7eab049303e` | `gt-deps` |
| `tasty-rerun-1.1.20` | Hackage | `7e8a2d0be2df0e1c864bc8b5f4e7ecb261d112981e68e1b0186f611faa44a55f` | `gt-deps` |
| `typed-protocols-1.2.2.0` | Hackage | `68bc6ef1832fd378e21928718a0fdf2c6979db79c7473c7e7a2d5aed13387036` | `gt-deps` |
| `void-0.7.4` | Hackage | `61ff790961edb34fd653e62f9f37020792f416f329b12e87549169e7f624fdf9` | `gt-deps` |
| `with-utf8-1.1.0.0` | Hackage | `a4b8d0f7c88c554c40e3c63371176fe5610db80c12756d3c57728e0a75bfe106` | e8 `gen-header-deps`, `gt-deps` |
| `wl-pprint-text-1.2.0.2` | Hackage | `9215778d58ab9f71a4b8b5fb75c06438ff6ea7319a31eb6e97b4f67520dfb12b` | `gt-deps` |
| `ouroboros-consensus-5.5.0.0` | CHaP | `d0cfbdb5e4ba5608e93d0e54810609be39b0bbaf6a9f4a21fefe9506a1fa3a92` | e8 `gen-header-build`, `gt-deps` |
| `ouroboros-network-2.1.1.0` | CHaP | `b3b048ba492f5522c7bafc473bf8e491018d4e6c5ea70d4649ecf7a5cc4c3649` | `gt-deps` |
| `cardano-diffusion-1.4.1.0` | CHaP | `891571c311cd540dd91d8646855b3ed87e6d0ff88db3bb511b4a3d830d778744` | `gt-build` (both builds: it is uncached in build 2) |

- The Debian base `debian:bookworm-slim@sha256:8fc23199…`, both Dockerfiles'
  `DEBIAN_IMAGE` (pulled by that digest into the build cache).
- apt, from `snapshot.debian.org` at `20261215T000000Z` (the three `InRelease`
  files and their `Packages` indexes, checked by apt against
  `debian-archive-keyring`). The e8 runtime fetched `ca-certificates`
  `20250419~deb12u2` (161 kB), `libnuma1` `2.0.16-1` (21.0 kB) and
  `liburing2` `2.3-3` (12.6 kB); its other packages and all of
  genesis-traces' were already in the base image.
- Not in the pre-approved list, pulled in as dependencies of
  `ca-certificates`: `libssl3` and `openssl` `3.0.22-1~deb12u2` (2040 kB and
  1442 kB, `bookworm-security`). apt checked them against the signed
  `bookworm-security` index of the same snapshot at build time. Their SHA-256
  is not recorded because the build deletes its apt lists; a rebuild from the
  same snapshot gets the same check.

**There is no arm64 e8 pin**
(`vibe.tools.oracle.ledger.LOE_SESSION_PIN_ARCHES`): an arm64 machine's
newest pin is e7, which lacks the LoE ops, so the LoE recorder refuses to
start there and the oracle test that needs the ops skips, naming the missing
pin. The e8 pin (amd64, classic store, with its base) is in the table above
and in `PINNED_IMAGES`. On 2026-12-30 every frozen ledger and ChainDB
vector's `--check` reproduced on it (`block_vectors` 659 and the tx chain's
379, both `replay_vectors`, `chaindb_vectors` 380 scenarios and the controls,
both `scripts_needed` checks), and the oracle tests passed (33; the two skips are the preview-state case and
the live LoE test, which needs the file this run froze; `chaindb_loe_vectors
--check` is the same comparison and agrees). `utxo_order_cases --check` differs on the one row of
the finding below and only there: the two answers differ only in the GHC unit
IDs and are equal with those masked, as for e7's amd64 build. With e8,
`LOE_FREEZE=1` froze `tests/conformance/vectors/chaindb/loe-scenarios.jsonl`
(1,520 scenarios, 0 failed sessions, the controls holding), and its `--check`
agrees.

**Finding (cross-arch, m7.0.11c; owner M7.8.10's text row):**
`utxo_order_cases --check` differs on one of its 23 cases, at both PVs:
`plutus-upper-bound-past-horizon`, Haskell's `CollectErrors
(TimeTranslationPastHorizon …)`. Its error bytes and text embed `PastHorizon`'s
`HasCallStack`, whose `srcLocPackage` fields carry the GHC unit IDs of
`ouroboros-consensus-5.5.0.0`, `cardano-slotting-0.2.2.0` and one more package
(`<name>-<version>-<64 hex>`). Those IDs differ between the arm64 and amd64
builds; with every 64-hex unit ID masked, the two answers are equal byte for
byte (7,329 bytes), and every other row is identical. So Haskell's own bytes for
this failure depend on the build: they are not a cross-build fact, and the
frozen arm64 bytes stay as they are (not refrozen).

The ghcup pin changes the toolchain stage's instructions, and every image
here is built on that stage. The exporter images (storage-traces,
hfc-history, consensus-traces) were pinned from builds before m7.5.7, so a
rebuild of one of them from this source is expected to give a new ID (not
measured yet). Their pins stay what their frozen vectors record; an exporter
is re-pinned when it is next rebuilt.

Built with Docker 28.3.2 (BuildKit 0.23.2). `vibe.tools.oracle.ledger.PINNED_IMAGES`
holds the same values. The Python client refuses any other image
(`require_pinned`) and then runs the image by the ID it checked, never by the
tag: a local tag such as `vibe-node/ledger-oracle:11.2.4` can name any build
(and can be re-pointed between the check and `docker run`), so a stale build
cannot answer for 11.2.4. Set `VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1` only
while developing a new endpoint: such a build answers questions, but every
generator refuses to write its output (`require_freezable`, before
`apply_tx_vectors --run`/`--record-image`, `primitive_table`,
`encode_vectors`, `coders_table`, `leader_vectors`, `praos_state_vectors`, `hfc_summary_vectors` and `n2c_vectors --run` write anything). The generators
record `oracle.image_id` in every `*.meta.json`, and an offline test checks
each recorded ID is a pin. Changing anything under
`infra/ledger-oracle/` changes the image ID: rebuild, add the new ID here and
in `PINNED_IMAGES`, and re-check the frozen vectors with it
(`apply_tx_vectors --check --record-image`, `primitive_table --check`,
`encode_vectors --check`, `coders_table --check`, `leader_vectors --check`,
`n2c_vectors --check`, `praos_state_vectors --check`,
`hfc_summary_vectors --check`). The oracle runs where the tests run, never on
the devnet host.
Distribute like the toolbox: rebuild, or `docker save` / `docker load` and
compare the ID.

The Dockerfile has four stages: `toolchain` (GHC, cabal, the three C
libraries), `deps` (`cabal build --only-dependencies`, the slow layer: about 25
minutes on a cold cache), `build` (the oracle itself, a minute) and
`runtime` (a slim image with the binary and two shared libraries). The
dependency build uses a BuildKit cache mount for the cabal store, so a failed
or interrupted build resumes where it stopped. It runs `cabal -j4`; more
parallel GHCs can run out of memory on the ledger packages.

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
| `digests_ext` | only the `ExtLedgerState` file digest (and the chain-dependent state) of a state, without encoding the UTxO (below; m7.0.11c, from the e7 image) |
| `summary` | `hardForkSummary` of a loaded state, as `GetInterpreter` encodes it (below) |
| `ledger_view_forecast` | `ledgerViewForecastAt` of a loaded state at given slots: the ledger view or `OutsideForecastRange` (below; from the e3 image) |
| `protocol_ledger_view` | `protocolLedgerView` of a ticked state (below; from the e3 image) |
| `apply_block` | the LedgerDB forker's `tickThenApply` (or `tickThenReapply`) of one disk-encoded block on a held state: Haskell's block verdict, and on acceptance a new state id ("Block application endpoint" below; m7.0.11a, from the e5 image; `ext_digest` from the e7 image) |
| `chaindb_open`, `chaindb_add_block`, `chaindb_tip`, `chaindb_reopen`, `chaindb_blocks`, `chaindb_close` | a session on a real ChainDB: blocks given one at a time to Haskell's chain selection, its tip, current chain and invalid blocks read back, a restart, the selected chain streamed ("ChainDB session endpoints" below; m7.0.11 part b, from the e6 image) |
| `chaindb_set_loe`, `chaindb_trigger_reprocess`, `chaindb_restart` (and `chaindb_open`'s `loe`) | an LoE session: a ChainDB whose `cdbsLoE` reads a TVar the client writes, the reprocessing of postponed blocks, a restart that copies to the ImmutableDB first; every answer carries the `ChainSelectionLoEDebug` events ("LoE sessions" below; M7.0.16c, from the e8 image, amd64 only) |
| `drop_state` | free a state |
| `translate_era` | `translateLedgerStateWith` of `hardForkEraTranslation` out of a disk-encoded Cardano ledger state's era ("Era translation" below; from the e3 image) |
| `translate_chain_dep_state` | `translateWith` of `translateChainDepState hardForkEraTranslation` out of a disk-encoded chain-dependent state's era (from the e3 image) |
| `encode` | Haskell's `serialize' version` of a value given as JSON or CBOR (below) |
| `encode_primitive` | `serialize' version` of one cardano-ledger-binary encoder or Coders encoder applied to a JSON value (below) |
| `update_cost_models` | `updateCostModels` of two cost-model maps (below) |
| `leader_value` | `checkLeaderNatValue` of a bounded natural, a stake and an active slot coefficient, with its intermediate `FixedPoint` values (below) |
| `check_is_leader` | `checkIsLeader` of `Praos StandardCrypto` on a VRF key, cold key, slot, epoch nonce and pool distribution (below) |
| `envelope_checks` | the Praos `envelopeChecks` of a header against a `MaxMajorProtVer` and a ledger view's protocol version and size limits (below; m7.3.8b, from the e3 image) |
| `verify_header_integrity` | the Praos `verifyHeaderIntegrity` (the header's KES signature) of a header (below; m7.3.8b, from the e3 image) |
| `block_integrity` | `blockMatchesHeader` and `verifyBlockIntegrity` of a disk-encoded Shelley-based block (below; m7.3.8c, from the e4 image) |
| `block_txids` | every transaction of a disk-encoded Shelley-based block as the node holds it: `txIdTx`, `sizeTxF`, the output count, the phase-2 flag ("Block transactions endpoint" below; VNODE-534, from the e7 image) |
| `scripts_needed` | `getScriptsNeeded` of a Conway transaction's body over a given UTxO: every needed script's purpose, index, item and hash in Haskell's order, and `getScriptsHashesNeeded` ("Scripts needed endpoint" below; VNODE-713, from the e7 image) |
| `encode_real_point`, `decode_real_point` | the Cardano block's `RealPoint` codec, alone or in `WithOrigin` ("RealPoint endpoints" below; VNODE-637, from the e4 image) |
| `decode_snapshot_envelope` | the LedgerDB snapshot `state` file's envelope up to the ledger state (below; VNODE-637, from the e4 image) |
| `plutus.deserialise_script` | plutus-ledger-api 1.71.0.0 `deserialiseScript` of a script at a ledger language and protocol version (below) |
| `plutus.mk_evaluation_context` | `V<n>.mkEvaluationContext` of a cost-model parameter list: its warnings or error (below) |
| `plutus.evaluate_script` | `evaluateScriptRestricting` / `evaluateScriptCounting` of a script on `Data` arguments: logs, budget, `EvaluationError` (below) |
| `plutus.tx_info_to_data` | `serialise (toData txInfo)` of one `translations.cbor` instance's `tiResult` (below) |
| `plutus.ledger_api_from_data` | `fromData @T` of a `Data` for a V1-V3 `ScriptContext` or V1/V2 `TxInfo`, and `toData` of the result (below) |
| `version` | linked package versions, compiler, supported kinds, eras, primitive decoders, encode types, primitive encoders and ops |
| `ping` | `{"ok": true}` |
| `gen-header` | `ok: false`: gen-header is its own executable in this image (`--entrypoint gen-header`; "Header generator (gen-header)" below) |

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
| `n2c-gentx` | `decodeNodeToClient` of `GenTx (CardanoBlock StandardCrypto)` at `CardanoNodeToClientVersion19` (`NodeToClientV_23`; HFC `SerialiseNodeToClient.hs:362-367`, `Cardano/Node.hs:303-316`): the decoder LocalTxSubmission runs on `MsgSubmitTx`. The bytes are `[era_index, #6.24(tx)]` (`AcrossEras.hs:128-138`, `Shelley/Ledger/Mempool.hs:280-290`) | `toRawTxIdHash . txId` |
| `n2c-apply-tx-err` | `decodeNodeToClient` of `HardForkApplyTxErr` at `CardanoNodeToClientVersion19` (`SerialiseNodeToClient.hs:383-388`): the payload of `MsgRejectTx`. `era_index` is the error's era, -1 for a wrong-era error; `value_text` is its `show` | none |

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

Not built yet: a decode kind for node-to-client state-query messages
(VNODE-661, lane S0a, low priority).

Not built yet: `block_txids`, every transaction of a disk-encoded block as the
node holds it (`decodeDisk` of `CardanoBlock`, then per transaction `txIdTx`,
`sizeTxF` and the output count), so Haskell's TxId for each of the preview
history's transactions takes one request per block (VNODE-534, M7.1.12's C2
gate, lane S0a with M7.1.12; M7.1.15 reuses it). Until it is built, the gate
compares a stratified sample through the `tx` decode kind
(`tests/conformance/vectors/serialization/preview-history/oracle_sample.jsonl`).

All decoders are full decoders: trailing bytes are an error, exactly as in
`decodeFullDecoder` (`Decoding.hs:109-127`). A Haskell exception during a
decode becomes `ok: false` with the exception text.

## Encoders (`encode`, `update_cost_models`)

```json
{"id": 1, "op": "encode", "type": "blocks_made", "version": 9, "value": {"<28-byte pool hash hex>": 7}}
{"id": 1, "ok": true, "type": "blocks_made", "cbor": "a1581c…07", "json": {"…": 7}}
{"id": 2, "op": "encode", "type": "pparams", "version": 9, "value_cbor": "981f…"}
{"id": 3, "op": "update_cost_models", "version": 9, "old": {"0": [1, 2]}, "update": {"9": [3]}}
```

`encode` builds a value of `type` with the type's own `FromJSON` (`value`) or
`decodeFullDecoder version` (`value_cbor`) and answers `serialize' version`
(cardano-ledger-binary `Encoding.hs:56-57`) plus `json`, the type's `ToJSON`
of what it encoded. It shows what the goldens and the memoised-bytes oracle
cannot: the bytes Haskell writes for a value it constructed, including the
switch to indefinite length above 23 entries (`encodeMap`, `encodeSet`,
`encodeList`; `variableMapLenEncoding`/`variableListLenEncoding`,
`Encoding/Encoder.hs:397-508`). Types (`LedgerOracle.Encode.codecs`, era types
at Conway):

| `type` | Haskell value | Encoder |
|---|---|---|
| `blocks_made` | `BlocksMade` (`BaseTypes.hs:917-922`) | newtype-derived `encodeMap` |
| `pparams` | `PParams ConwayEra` | `encodeListLen 31` and the fields (`Core/PParams.hs:204-209`) |
| `pparams_update` | `PParamsUpdate ConwayEra` | `encodeMapLen count` of the set fields (`Core/PParams.hs:250-262`): always definite |
| `voting_procedures` | `VotingProcedures ConwayEra` (`Governance/Procedures.hs:431-435`) | nested `encodeMap` |
| `committee_votes`, `drep_votes` | `Map (Credential HotCommitteeRole) Vote`, `Map (Credential DRepRole) Vote` (a `GovActionState`'s vote maps) | `encodeMap` |
| `cost_models` | `CostModels` | `encCBOR . flattenCostModels` (`Plutus/CostModels.hs:548-549`) |

`update_cost_models` builds both sides as the version-9+ decoder builds them
(`mkCostModelsLenientLazy`, `CostModels.hs:511-518`), runs `updateCostModels
old (CostModelsUpdate update)` (`CostModels.hs:469-483`: the update's valid
models win, an unknown model is dropped once a valid model for its language
exists) and answers `result`, `old` and `update` (`valid`, `valid_names`,
`unknown`, `flat`) and `cbor`. A request it cannot answer (unknown type, JSON
the type's `FromJSON` refuses, CBOR that does not decode, an unsupported
version) is an error object.

`python -m vibe.tools.oracle.encode_vectors` freezes 86 encodings into
`packages/vibe-cardano/tests/ledger/golden/encode.oracle.jsonl` (`--check`
compares); `packages/vibe-cardano/tests/ledger/core/test_encode_oracle.py`
checks vibe's `BlocksMade` against them offline. The PParams, governance and
cost-model rows wait for those encoders (m7.4.2, m7.4.3).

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

The `coders_*` decoders (module m7.1.3, `src/LedgerOracle/Coders.hs`) are
Coders decoders (`Decoding/Coders.hs`) of the ledger-binary test suite's types
(`test/Test/Cardano/Ledger/Binary/Vintage/Coders.hs`: `Two`, `Test`, `Three`,
`Bigger`, `M` sparse and with virtual constructors) and four more for the
remaining coders (`fieldGuarded`/`ofield`/`invalidField`, `Summands` and `D`
as fields, `FromGroup`, `TagD`, `ApplyErr`, `Map`); the next section has their
encoders.

`python -m vibe.tools.oracle.primitive_table` sends the whole corpus and
writes `packages/vibe-cardano/tests/binary/golden/primitive_decoders.oracle.jsonl`
(`--check` compares instead); `test_decoder_oracle.py` checks the corpus and
vibe's decoder against that frozen table offline.

`map_term` and `set_term` (VNODE-624; first in the e4 image) are
`decodeMap decodeTerm decodeTerm` and `decodeSet decodeTerm`. Each key, value
or element is answered as `{"term": …, "cbor": hex}`, the hex being
cborg's `encodeTerm` of it, so the answer shows the `Ord Term` order and which
of two equal keys survived, chunks included. They answer
`packages/vibe-cardano/tests/binary/term_ord_corpus.py`:
`python -m vibe.tools.oracle.primitive_table --corpus
packages/vibe-cardano/tests/binary/term_ord_corpus.py --out
packages/vibe-cardano/tests/binary/golden/term_ord.oracle.jsonl`, checked by
`test_term_ord.py`. That table is not recorded yet: it is held off
(`docs/development/milestones.md`, "Held off, with owner and tracking", S0/S4),
so the oracle half of `test_term_ord.py` still skips.

## Primitive encoders (`encode_primitive`)

```json
{"id": 1, "op": "encode_primitive", "encoder": "set", "version": 9, "value": [3, 1, 2]}
{"id": 1, "ok": true, "encoder": "set", "cbor": "d9010283010203"}
```

`serialize' (mkVersion64 version)` (cardano-ledger-binary 1.10.1.0,
`Encoding.hs:56-57`) of one encoder applied to a JSON value, so the bytes are
cborg 0.2.10.0's. The encoders (`LedgerOracle.Coders.encoders`, listed in
`version` as `primitive_encoders`): `encodeInteger`, `Natural`, `encodeWord*`,
`encodeInt*`, `encodeBytes` (hex), `encodeString`, `encodeBool`,
`encodeNull`, `encodeUndef`, `encodeSimple`, `encodeTag` (`[tag, integer]`),
`encodeFloat16`, `encodeFloat`, `encodeDouble` (a number, or `"nan"`,
`"inf"`, `"-inf"`, `"-0"`: a JSON number loses the sign of zero),
`encodeListLen`, `encodeMapLen`, `encodePreEncoded`, `term` (hex, read with
`decodeTerm` at `version` and written with `encodeTerm`), the containers
`encodeList`, `encodeStrictSeq`, `encodeSet`, `encodeMap` (`[[k, v], ...]`),
`encodeFoldableEncoder`, `encodeFoldableAsDefLenList`,
`encodeFoldableAsIndefLenList`, `encodeFoldableMapEncoder`, `encodeMaybe`,
`encodeStrictMaybe`, `encodeNullMaybe`, `encodeNullStrictMaybe`,
`encodeTuple`, `Rational` (`encodeRatio`), `encodeRatioNoTag`,
`encodeRatioWithTag`, `encodeVersion`, `encodeIPv4`, `encodeIPv6` (dotted or
colon strings), `encodeNestedCbor`, and the Coders encoders (`Encoding/Coders.hs`:
`Rec`, `Sum`, `Keyed`, `Key`, `Omit`, `OmitC`, `Tag`, `ToGroup`, `E`,
`encodeKeyedStrictMaybe`) of the `coders_*` types. A value the encoder's parser
refuses (out of range for a bounded type, a zero denominator) is an error
object.

`half` and `float` take a JSON double, but `encodeFloat16` and `encodeFloat`
take a Haskell `Float`, so the oracle converts with `GHC.Float.double2Float`
(IEEE round-to-nearest-even; never `realToFrac`, which keeps NaN and `-0`
only when GHC's `realToFrac/Double->Float` rewrite rule fires). The `half`
reference is therefore double -> `Float` -> cborg's `floatToWord16`
(`Half.toHalf`), and a client must round the same way: double -> float32 ->
half, not double -> half, or a double just off a half-way point comes out one
half ulp away. vibe's `Encoder.encode_float16` does this, and the corpus's
`half-dr-*` cases are doubles where the two routes differ. Add new `half`
values with this in mind.

`python -m vibe.tools.oracle.coders_table` sends the m7.1.3 corpus
(`packages/vibe-cardano/tests/binary/coders_corpus.py`: encoder cases, Coders
decoder cases, and non-canonical Conway transactions for the `decode`
endpoint's `hash_from_original_bytes`) and writes
`packages/vibe-cardano/tests/binary/golden/coders.oracle.jsonl` (`--check`
compares); `test_encoder_oracle.py`, `test_coders_oracle.py` and
`test_memo_bytes.py` check vibe against it offline.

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
| `{"op": "digests_ext", "state": id}` | SHA-256 of `encodeL (encodeDiskExtLedgerState ccfg)` of the unticked state, the bytes the V2 LedgerDB writes as a snapshot's `state` file (`writeExtLedgerState`, `Storage/LedgerDB/Snapshots.hs:401-414, 467-469`; `V2/InMemory.hs:218`). The UTxO is in the `tables` file, so nothing here encodes it: `digests` encodes the whole UTxO (about 20 s and 6 GB a call on a preview-sized ledger), this does not. Any era, Byron included; a ticked state is an error object. m7.0.11c; from the e7 image | `{era, ext_ledger_state_sha256, praos_state_cbor, tip_slot, tip_hash}`; the two digests are `digests`' fields of the same names |
| `{"op": "summary", "state": id}` | `hardForkSummary (configLedger cfg)` of the unticked state: the HFC instance's `reconstructSummaryLedger` of the config and the telescope (`HardFork/Combinator/Ledger.hs:326-331`), wrapped by `mkInterpreter` and written with `Serialise (Interpreter xs)` (`HardFork/History/Qry.hs:558-564`, `History/Summary.hs:573-632`), the bytes of a LocalStateQuery `GetInterpreter` answer (`HardFork/Combinator/Ledger/Query.hs:577-581`). A ticked state is an error object | `{interpreter_cbor, era, tip_slot, tip_hash}` |
| `{"op": "ledger_view_forecast", "state": id, "slots": [s, ...]}` | `ledgerViewForecastAt (configLedger cfg)` of the unticked state (the HFC instance, `HardFork/Combinator/Ledger.hs:475-520`: per era `ledgerViewForecastAt`, `ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/SupportsProtocol.hs:51-77,100-127`, through `mkHardForkForecast`), then `forecastFor` at each slot (what ChainSync runs on a candidate header). A ticked state is an error object. Added for plan module 3.11a; first in the e3 image | `{forecast_at, views}`; each view `{slot, ok: true, era, protocol, pool_distr_cbor, max_header_size, max_body_size, protocol_version}` (TPraos eras add `d`, `extra_entropy_cbor`, `gen_delegs_cbor`) or `{slot, ok: false, outside: {at, max_for, for}}`, the fields of `OutsideForecastRange` (`Forecast.hs:78-89`; `at` null for Origin) |
| `{"op": "protocol_ledger_view", "state": id}` | `protocolLedgerView (configLedger cfg)` of a ticked state (`tick`'s): `HardFork/Combinator/Ledger.hs:450-473`, per era `SupportsProtocol.hs:46-47,86-98`. An unticked state is an error object. Plan module 3.11a; first in the e3 image | `{slot, era, protocol, pool_distr_cbor, max_header_size, max_body_size, protocol_version}` as in `ledger_view_forecast` |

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

`pool_distr_cbor` in the two ledger-view answers is the view's `PoolDistr`
encoded as `digests` encodes `nesPd` (`EncCBOR` at the era's `eraProtVerLow`).
Their vectors are frozen by `python -m vibe.tools.oracle.ledger_view_forecast_vectors`
(`--check` compares) into `tests/conformance/vectors/consensus/ledger-view-forecast/`,
written with the e3 image; `tests/conformance/consensus/test_ledger_view_forecast_vectors.py`
compares vibe with them offline.

The Python client (`load_snapshot`, `tick`, `apply_tx_detailed`, `apply_tx`,
`digests_detailed`, `digests`, `drop_state`) bind-mounts the snapshot and
config directories read-only into the container (`mounts=`).

## Block application endpoint (m7.0.11a)

`apply_block` is what the node does to a block it adds to a chain: the
LedgerDB forker's `applyBlock` (ouroboros-consensus 5.5.0.0,
`Storage/LedgerDB/Forker.hs:424-457`). It reads the block's own keys from the
held state's tables (`getBlockKeySets`, `Ledger/Abstract.hs:149`, then the
in-memory backend's restriction), runs `tickThenApply` for `ApplyVal` or
`tickThenReapply` for `ReapplyVal` (`Ledger/Abstract.hs:244-262`, through
`tickThenApplyLedgerResult` at `:202-221`) on the `ExtLedgerState`, and on
acceptance applies the diffs to the tables (`applyDiffs`). The extended
ledger runs the ledger rules first and then `validateHeader`
(`Ledger/Extended.hs:266-333`; `HeaderValidation.hs:514-534`: the envelope,
then the protocol's `updateChainDepState`), so a block failing both reports
the ledger error. The source is `applyBlockOp` in
`src/LedgerOracle/Ledger.hs`; first in the e5 image.

```json
{"op": "apply_block", "state": 3, "block": "8207…", "mode": "validate", "digests": true}
{"ok": true, "accepted": true, "state": 4, "mode": "validate", "era": "conway", "block_slot": 23, "block_no": 2, "block_hash": "…", "tip_slot": 23, "tip_hash": "…", "digests": {…}}
{"ok": true, "accepted": false, "stage": "tickThenApply", "err_text": "ExtValidationErrorHeader (…)", "err_path": ["ExtValidationErrorHeader", "HeaderProtocolError", "HardForkValidationErrFromEra", "conway", "InvalidKesSignatureOCERT"], "era_err_text": "…", "block_slot": 23, "block_no": 2, "block_hash": "…"}
```

* `state` must be an unticked state (`load_snapshot`'s or an earlier
  `apply_block`'s); the op ticks it to the block's slot itself, as the forker
  does. The held state is unchanged; an accepted block gets a new id.
* `block` is a disk-encoded `CardanoBlock`, decoded with `decodeDisk` as the
  ChainDB reads it (`Storage/Serialisation.hs`; the HFC instance,
  `HardFork/Combinator/Serialisation/SerialiseDisk.hs:52-58`). Bytes that do
  not decode, or bytes left after the block, are the verdict `{accepted:
  false, stage: "decode", err_text}`: the ChainDB never stores such a block.
* `mode` is `validate` (`ApplyVal`, every check) or `reapply` (`ReapplyVal`,
  the replay of a block already validated: `ValidateNone`, so it accepts a
  block whose body or KES signature was changed; use it only on valid
  blocks).
* `digests: true` adds the `digests` op's answer for the new state (without
  `nes_cbor`).
* `ext_digest: true` (from the e7 image) adds `ext_ledger_state_sha256` of
  the new state, the `digests_ext` hash, computed from the encoding the op
  already forces; it never encodes the UTxO, so a preview replay can digest
  every block. Without it the answer is e6's, byte for byte.
* `ExtValidationError` (`Ledger/Extended.hs:94-115`) has `Show` and `Eq` but
  no CBOR codec, so a rejection is `err_text` (its `show`) and `err_path`: the
  constructors from the outside in, naming the era where the HFC wraps one
  (`HardForkLedgerErrorFromEra`, `HardForkValidationErrFromEra`,
  `HardForkEnvelopeErrFromEra`), then the leading constructors of the era's
  error read from its `show` (descending only into parenthesised, listed or
  record arguments). `era_err_text` is the `show` of the era's own error.
  A differential test compares a prefix of `err_path`.

`python -m vibe.tools.oracle.block_vectors` freezes the verdicts of a
db-synthesizer chain and its mutations into `tests/conformance/vectors/block/`
(`--check` compares and writes nothing; `--chain devnet-conway-tx-chain` does
the same for m7.4.25's chain with transactions, from
`infra/devnet/scripts/tx_block_chain.py`, and `--chain devnet-live-chain` for
M7.0.11c's ImmutableDB of two live nodes, `chaindb_capture.sh`, whose cases
add `body_swap`: a block with the body of another block of the same chain,
both with transactions; frozen with e5, `sha256:f7550510…`);
`tests/conformance/differential/block/` compares vibe with them offline
("Block differential" in `docs/reference/testing.md`).

## ChainDB session endpoints (m7.0.11 part b)

The `chaindb_*` ops hold a real ChainDB open across requests, so a block
sequence goes through Haskell's own chain selection one block at a time. The
source is `src/LedgerOracle/ChainDB.hs`; first in the e6 image. Haskell
counterparts (ouroboros-consensus 5.5.0.0):

| Op | What it runs |
|----|--------------|
| `chaindb_open` | the node's `openChainDB` (`ouroboros-consensus-diffusion/.../Node.hs:869-883`): `completeChainDbArgs` (`Storage/ChainDB/Impl/Args.hs:177-247`) of the configuration's `ProtocolInfo` (read as db-analyser reads it), the storage config's chunk info and integrity check (`Node/InitStorage.hs:14-25`), `stdMkChainDbHasFS`'s file systems (`Node.hs:1035-1040`) under a fresh directory, the in-memory V2 LedgerDB; then `ChainDB.openDB` (`Storage/ChainDB/Impl.hs:125-139`), whose `initialChainSelection` (`ChainSel.hs:115-290`) runs on open. With `from`, the `immutable/` and `volatile/` directories of an existing ChainDB are copied in first. |
| `chaindb_add_block` | `addBlockAsync` with `noPunishment`, then `blockWrittenToDisk` and `blockProcessed` (`Storage/ChainDB/API.hs:180-204, 543-591`): the background `chainSelSync` (`ChainSel.hs:419-485`: older than the immutable tip, already in the VolatileDB, known invalid, `putBlock`, `chainSelectionForBlock`) has run when the answer is written |
| `chaindb_tip` | `getTipPoint`, `getTipBlockNo`, `getCurrentChain` (the last `k` headers and their anchor, `Query.hs:141-151`), and `getIsInvalidBlock` (`Query.hs:258-270`) of every block given to the session |
| `chaindb_reopen` | `closeDB`, then `openDB` on the same directory: a restart |
| `chaindb_blocks` | `streamAll` of `GetRawBlock` and `GetHeader` (`API.hs:907-913`): the selected chain from genesis, as the ChainDB serves it |
| `chaindb_close` | `closeDB`, `closeRegistry`, the directory removed |

```json
{"op": "chaindb_open", "config": "/…/env/configuration.yaml"}
{"ok": true, "session": 1, "k": 5, "copied": [], "events": [], "tip_slot": null, "tip_hash": null, "tip_block_no": null, "anchor": null, "chain": [], "invalid": []}
{"op": "chaindb_add_block", "session": 1, "block": "8207…"}
{"ok": true, "given": true, "written": true, "processed": null, "block_slot": 10, "block_no": 0, "block_hash": "…", "in_fragment": true, "valid": true, "block_invalid": null, "events": [{"ev": "TryAddToCurrentChain", "slot": 10, "hash": "…"}, {"ev": "AddedToCurrentChain", "tip_slot": 10, "tip_hash": "…"}, {"ev": "ValidCandidate", "phase": "add", "tip_slot": 10, "tip_hash": "…"}], "tip_slot": 10, …}
```

* `written` is `blockWrittenToDisk` (false when the block is older than the
  immutable tip); `valid` is `getIsValid` of the block (`null`: not
  validated yet, for instance stored on a fork that was not preferred);
  `block_invalid` is the block's `getIsInvalidBlock` entry (`err_path` and
  `err_text`, as for `apply_block`), keyed by hash: a block with the hash of
  one found invalid is ignored (`IgnoreInvalidBlock`, or
  `IgnoreBlockAlreadyInVolatileDB` when the invalid one was stored).
* `events` are the chain-selection trace events since the last answer
  (`TraceAddBlockEvent`, `Storage/ChainDB/Impl/Types.hs:903-990`, and the
  validation events of initial chain selection): the constructor, the block's
  point, the new tip, and for `InvalidBlock` the error path.
* `invalid` lists every block given to the session whose hash the ChainDB
  knows is invalid. The invalid set is in memory: after `chaindb_reopen` it
  holds only what the restart's initial chain selection found.
* Paths (`config`, `from`) must lie under a directory given to the client's
  `mounts`. The session directory is in the container's temporary directory.

`python -m vibe.tools.oracle.chaindb_vectors` freezes the outcomes of the
chain-selection scenarios into `tests/conformance/vectors/chaindb/` (`--run
DIR` first adopts the forks `infra/devnet/scripts/fork_chains.py` forged;
`--check` compares and writes nothing); `tests/conformance/differential/chainsel/`
compares vibe with them offline ("Chain-selection differential" in
`docs/reference/testing.md`).

**Live forks (M7.0.11c).** `--capture DIR` adopts the output of
`infra/devnet/scripts/chaindb_capture.sh` (two live 11.2.4 devnet nodes under
a transaction load, partitioned three times): `chaindb_open` with `from` over
each node's stopped ChainDB and `chaindb_blocks` of node 1's give the `final`
chain and its recorded tip, and each node's chain at each split, as it served
it over chain-sync, is a fork with the node's own tip as its recorded tip.
`--fixture devnet-live-forks` freezes (and `--check`s) its scenarios, with
`body_swap` (a block carrying another block's non-empty body), into
`live-scenarios.jsonl`; its meta's `control.live` adds node 2's ChainDB
against node 1's, the served bytes against the ChainDB's, and each round's
live heal against the oracle's `pair` outcomes. Frozen with e6
(`sha256:56c884a4…`); every control holds.

### LoE sessions (M7.0.16c, VNODE-807 T3; the e8 image)

`chaindb_open` with `"loe": true` opens an LoE session, the ChainDB the
Limit-on-Eagerness differential (M7.6.10) compares vibe's
`ChainSelLoESink` with. It differs from a plain session in three ways, each
as the upstream drivers of a ChainDB with an LoE do it (ouroboros-consensus
5.5.0.0 at `88ae3dbc`; a short path is under
`ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/`;
`Impl.hs`, `Impl/…` and `API.hs` are under its `Storage/ChainDB/`, and
`ChainSel.hs` is `Storage/ChainDB/Impl/ChainSel.hs`):

* it opens with `openDBInternal args False` (`Impl.hs:141-381`):
  no background threads, so nothing copies to the ImmutableDB, collects
  garbage or takes snapshots on its own, and a forked `intAddBlockRunner`
  (`Impl/Types.hs:412-433`) serves the chain-selection queue, as the
  ChainDB state-machine test's `open`
  (`ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/StateMachine.hs:444-451`)
  and the peer simulator's `mkChainDb`
  (`ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/PeerSimulator/NodeLifecycle.hs:135-185`)
  do. The runner is not linked to the RPC thread: if chain selection throws,
  the session's next ops answer an error object ("the chain selection runner
  died: …") and the oracle goes on;
* its `cdbsLoE` (`Impl/Args.hs:91-93`) reads a `StrictTVar` holding an
  `LoE (AnchoredFragment (HeaderWithTime blk))`, which starts `LoEDisabled`
  and outlives a restart (which resets an enabled LoE to
  `LoEEnabled (Empty AnchorGenesis)`, below), as Genesis mode's `mkGenesisNodeKernelArgs` reads its
  LoE from a TVar (`ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Genesis.hs:217-248`);
* every answer of the session carries `loe_debug`: the
  `ChainSelectionLoEDebug curChain loe` events (`Impl/Types.hs:943-944`,
  traced by `constructPreferableCandidates`, `Impl/ChainSel.hs:730-733`)
  since the last answer, oldest first. They are traced whether or not the LoE
  is enabled, so they are kept apart from `events`, which stays what it is
  for every session.

| Op | What it runs |
|----|--------------|
| `chaindb_set_loe` | writes the TVar and nothing else: `loe` is `null` (`LoEDisabled`) or `{anchor, blocks}`, disk-encoded blocks as hex (`anchor` `null` for `AnchorGenesis`), whose headers (`getHeader`) make the fragment. The q-s-m's `UpdateLoE` writes its TVar and then triggers chain selection (`StateMachine.hs:529-534`); here the trigger is its own op |
| `chaindb_trigger_reprocess` | `triggerChainSelection` (`API.hs:631-633`), waiting until the runner has handled its `ChainSelReprocessLoEBlocks` (`ChainSel.hs:377-418`) |
| `chaindb_restart` | `intCopyToImmutableDB` (`Impl/Background.hs:161-230`: the blocks more than `k` deep on the selection go to the ImmutableDB), the runner cancelled, `closeDB`, an enabled LoE reset to `LoEEnabled (Empty AnchorGenesis)` (a disabled one stays disabled), then `openDBInternal` and a runner again with the same TVar: the peer simulator's `lifecycleStop` (copy, release, then `case lrLoEVar of LoEEnabled var -> modifyTVar var (const (AF.Empty AF.AnchorGenesis))`, `NodeLifecycle.hs:248-270`, the reset at :266-268; a Genesis node's TVar starts at that value too, `Node/Genesis.hs:226-233`) and `mkChainDb`. The reopened ChainDB's `initialChainSelection` reads only whether the LoE is enabled (`void initialLoE`, `Impl.hs:219`, :229) and keeps at most `k` blocks past the ImmutableDB tip when it is (`ChainSel.hs:199-210`). `chaindb_reopen` does not copy or reset |

`chaindb_add_block` on an LoE session waits for `blockProcessed` as on any
session. Each answer has the state fields of `chaindb_tip` (and `events` for
the trigger and the restart).

The restart's reset is not visible in the scenarios recorded below, whose
order is `set_loe` (enabled), the blocks, `chaindb_restart`, `set_loe`
disabled, `trigger_reprocess`: between the restart and the `set_loe` that
disables the LoE, only the reopened ChainDB's `initialChainSelection` reads
the TVar, and only whether it is enabled (`void initialLoE`, `Impl.hs:219`,
:229), which the reset keeps. Chain selection proper reads the fragment
(`cdbLoE`, `ChainSel.hs:730`) only on an add or a reprocess, and the copy to
the ImmutableDB does not read it. Rows that use the LoE after a restart
(VNODE-812) would see the reset.

```json
{"op": "chaindb_open", "config": "/…/env/configuration.yaml", "loe": true}
{"ok": true, "session": 1, "k": 5, "copied": [], "events": [], "tip_slot": null, "tip_hash": null, "tip_block_no": null, "anchor": null, "chain": [], "invalid": [], "loe": true, "loe_debug": []}
{"op": "chaindb_set_loe", "session": 1, "loe": {"anchor": null, "blocks": ["8206…", "8206…"]}}
{"ok": true, "tip_slot": null, "tip_hash": null, "tip_block_no": null, "anchor": null, "chain": [], "invalid": [], "loe_debug": []}
{"op": "chaindb_add_block", "session": 1, "block": "8206…"}
{"ok": true, "given": true, "written": true, …, "loe_debug": [{"cur": [null, null], "loe": {"anchor": null, "blocks": ["<hash 0>", "<hash 1>"]}}]}
{"op": "chaindb_restart", "session": 1}
{"ok": true, "events": [{"ev": "ValidCandidate", "phase": "init", …}], "tip_slot": …, "loe_debug": []}
{"op": "chaindb_set_loe", "session": 1, "loe": null}
{"op": "chaindb_trigger_reprocess", "session": 1}
{"ok": true, "events": […], "tip_slot": …, "loe_debug": [{"cur": [null, "<head hash>"], "loe": null}, …]}
```

A `loe_debug` event is `{cur: [anchor, head], loe}`: the current chain's
anchor and head hashes (`null` for genesis) and the sanitised LoE
(`sanitizeLoEFrag`, `ChainSel.hs:795-806`) as `{anchor, blocks}` by header
hash, or `null` for `LoEDisabled`.

**The slot times of the fragment.** The TVar holds `HeaderWithTime`s, but
chain selection never reads `hwtSlotRelativeTime`: it maps `hwtHeader` over
the fragment for the trace (`ChainSel.hs:730-733`), and `sanitizeLoEFrag`
and `trimToLoE` work on points (`splitAfterPoint`, `intersect`,
`ChainSel.hs:795-850`). So `chaindb_set_loe` does not call
`mkHeaderWithTime` (`HeaderValidation.hs:649-666`), whose summary needs a
ledger state able to translate the slot (`PastHorizon` otherwise): the time
of slot `s` is `s × L`, `L` the one slot length every Shelley-based era of
the configuration's `Shape` has (`LedgerOracle.ChainDB.loeSlotTime`; a
configuration whose Shelley-based eras differ is refused). That is the
hard-fork combinator's own answer when the Byron era holds no slot, as in
`devnet-conway-forks`: every `Test<Era>HardForkAtEpoch` is 0 (Byron's
`slotDuration` of 1 s never applies) and the Shelley genesis' `slotLength`
is 0.1 s (`test_chaindb_loe_vectors.py` checks both). The upstream tests
attach times from the configuration alone too (`attachSlotTime`,
`ouroboros-consensus/src/unstable-consensus-testlib/Test/Util/Header.hs:43-56`).

`python -m vibe.tools.oracle.chaindb_loe_vectors --freeze` records the LoE
scenarios of `build_loe_scenarios` (the 380 base scenarios of
`devnet-conway-forks` × the LoE values `genesis`, `behind`, `prefix`,
`common`: `set_loe`, every block, `restart`, `set_loe` disabled,
`trigger_reprocess`; 1,520 sessions, 52,832 ops) into
`tests/conformance/vectors/chaindb/loe-scenarios.jsonl` and
`loe-scenarios.meta.json`; `--check` compares and writes nothing; `--only ID …`
(ids, or prefixes ending in `/`) is a dry run. A session that fails is
reported and the run goes on, but nothing is frozen then. Its meta's controls
(Haskell against Haskell) count: under `common` a linear fork's tip after
each block equals the frozen base row's (`scenarios.jsonl`); under `genesis`
no tip before the restart passes block `k - 1`; and, without an expectation,
whether the final tip is the base scenario's. e8 is pinned for amd64 only, so
the freeze runs on the devnet host: `oracle_checks_devnet.sh` with
`LOE_FREEZE=1` (or `LOE_DRY="loe/genesis/linear/p2"` for an unwritten run).
`tests/conformance/differential/chainsel/test_chainsel_loe_differential.py`
compares vibe with the frozen rows, and
`test_chainsel_oracle_live.py::test_frozen_loe_outcomes_match_the_oracle`
re-asks them from the image (it skips on an image without the ops, naming the
missing arm64 e8 pin).

**Coverage gaps (VNODE-812, "M7.0.16d LoE coverage: rows reaching
sanitizeLoEFrag's fallback and UpdateLoE before reprocessing").** The
scenarios are the consumer's, unchanged, and two behaviours are probably not
reached by them: `sanitizeLoEFrag`'s `Nothing` branch (an LoE fragment that
does not contain the current chain's anchor, `ChainSel.hs:801-806`), and an
enabled LoE that advances before a reprocess (every row disables the LoE
before its only `trigger_reprocess`; the q-s-m's `UpdateLoE` moves an
enabled fragment and triggers at once, `StateMachine.hs:529-534`). VNODE-812
owns rows for both.

## Re-signed header mutations (M7.0.11c)

A byte-level mutation of a Praos header breaks its KES signature, so
`apply_block` and the ChainDB session answer `InvalidKesSignatureOCERT` and
never reach the field that changed. `vibe.tools.conformance.resign` re-signs
a mutated header with the pool's own keys, so Haskell's verdict is on the
mutation itself. It needs no new op: the mutant is an ordinary disk block for
`apply_block` and `chaindb_add_block`.

The signing is vibe's port of the forge (no new crypto): `forge_praos_fields`
(`forgePraosFields`, `Ouroboros/Consensus/Protocol/Praos.hs:172-205`) over a
KES `HotKey` (`instantiatePraosCredentials`, `mkHotKey`, `evolveKey`) evolved
to the period of the header's slot, the VRF output `evalCertified () (mkInputVRF
slot eta0) skVRF` (`Praos/VRF.hs:64-78`), an opcert re-issued with the cold
key when its counter or start period changes (`OCertSignable`), and the
`Header` pattern's memoization at `pvMajor`. Ed25519, Sum6KES and the
ietfdraft03 VRF proof are deterministic, so the strict control is byte
equality: every block of the chain, re-signed with no mutation, is its own
bytes, and so are 5,000 of M7.0.10c's frozen `gen-header` headers (all but
`MutateKESKey`, signed by another key, and `MutateKESPeriodBefore`, past the
key's last period).

The keys come with the chain: `infra/devnet/scripts/block_chain.py
--keep-keys` keeps each pool's `cold.skey`, `vrf.skey`, `kes.skey`,
`opcert.cert` (and the verification keys and counter) in `keys/pool<i>/`, as
cardano-cli wrote them for `cardano-testnet create-env`. They are throwaway
test keys of a chain no network runs. The epoch nonce of each epoch is read
from the chain's db-analyser snapshot in that epoch (`praosStateEpochNonce`).

The API, for other harnesses (the crafted-header injector, M7.4.6, the block
corpus):

| Name | What it is |
|---|---|
| `ResignChain(dir)` | a frozen chain with `keys/`: `.blocks`, `.signer`, `.nonces`, `.nonce_at(slot)`, `.check()` (the strict control), `.context(i)`, `.mutant(i, kind)` |
| `PoolKeys.load(dir)`, `seeded_pool(seed)` | one pool's cold, VRF and KES keys and opcert (cardano-cli's files, checked: the opcert is the cold key's and certifies the KES key), or keys derived from a seed (an unregistered pool) |
| `Signer(pools, slots_per_kes_period, max_kes_evolutions, epoch_length)` | the pools by cold key and the genesis KES parameters |
| `Forge` and `forge_header(f, signer)` | the inputs of `forgePraosFields` for one header (fields, pool, opcert, VRF result, an optional `override` of the signed body) and the signed `Header` |
| `forge_of(header, signer, eta0)` | the honest inputs that reproduce a header |
| `certified_vrf(sk, slot, eta0)`, `issue_ocert(pool, ocert, n=, kes_period=)` | the VRF result for a slot, an opcert signed again |
| `MUTATIONS`, `mutant_block(...)`, `replace_header(...)` | the catalogue (below) and the disk block around a new header |

| Mutation | What changes | Haskell's verdict (frozen, 103 blocks each) |
|---|---|---|
| `rs_block_no` | block number + 1000 | `HeaderEnvelopeError UnexpectedBlockNo` |
| `rs_slot` | slot + 1 (− 1 at an epoch's last slot), VRF evaluated again | `VRFLeaderValueTooBig` 99, accepted 4 |
| `rs_slot_stale_vrf` | slot moved as above, the old VRF proof kept | `VRFKeyBadProof` |
| `rs_prev_hash` | the grandparent's hash (genesis for block 1) | `HeaderEnvelopeError UnexpectedPrevHash` |
| `rs_body_hash` | body hash, last bit flipped | `InvalidBodyHashBBODY` |
| `rs_body_size` | body size + 1 | `WrongBlockBodySizeBBODY` |
| `rs_pv_major` | protocol version 11.6 to 12.6 | accepted |
| `rs_pv_minor` | protocol version 11.6 to 11.7 | accepted |
| `rs_ocert_n1` | opcert counter + 1, issued again | accepted (the counter is updated) |
| `rs_ocert_n2` | opcert counter + 2, issued again | `CounterOverIncrementedOCERT` |
| `rs_ocert_period` | opcert start period + 1, issued again | `KESBeforeStartOCERT` |
| `rs_ocert_unsigned` | opcert counter + 1, the old cold signature | `InvalidSignatureOCERT` |
| `rs_issuer_other` | another kept pool's cold key, VRF, opcert and KES key | `VRFLeaderValueTooBig` 102, accepted 1 |
| `rs_issuer_unregistered` | a seeded pool no genesis registers | `NoCounterForKeyHashOCERT` |
| `rs_vrf_vk_other` | another pool's VRF key, the issuer's proof | `VRFKeyWrongVRFKey` |

No case is `InvalidKesSignatureOCERT`: every mutant's KES signature verifies
at its period, but `rs_ocert_period`'s, whose opcert starts after the slot
(`KESBeforeStartOCERT` comes first).

`python -m vibe.tools.oracle.resign_vectors --run DIR` adopts `block_chain.py
--keep-keys`'s output into `tests/conformance/vectors/block/devnet-resign-chain/`
(with `chain.meta.json`, naming every file and the devnet-init image) and
freezes `resign-verdicts.jsonl` (`apply_block`, 1,648 cases: every mutation of
blocks 1 to 103 and the chain's own blocks, with state digests for every
accepted one) and `../chaindb/resign-scenarios.jsonl` (156 ChainDB sessions:
the 13 header-level mutations of block 1 and every 20th block, before and
after the genuine block, then the next block). `--check` recomputes both and
writes nothing. They were frozen with the pinned e7 image; `--check` with
the pinned e5 (blocks) and e6 (scenarios) images gives the same bytes.
`tests/conformance/differential/block/test_resigned_headers.py` compares vibe
with them offline ("Re-signed header mutations" in `docs/reference/testing.md`).

## Era translation (`translate_era`, `translate_chain_dep_state`; m7.3.15)

The ops are in `src/LedgerOracle/Translate.hs`, dispatched from `Rpc.hs`,
and first built in the e3 image ("Pinned image").

Both ops run the Cardano `CanHardFork` instance's own `hardForkEraTranslation`
(`Ouroboros/Consensus/Cardano/CanHardFork.hs:139-174`) for the boundary out of
the current era of the input. Each op builds both eras' configs the way the HFC
does: `InPairs.requiringBoth` of the completed per-era configs. Nothing here
re-implements a translation.

| Request | Haskell code path | Answer |
|---|---|---|
| `{"op": "translate_era", "config": CONFIG, "cbor": HEX, "epoch": N}` | `decodeDisk` of `LedgerState (CardanoBlock StandardCrypto) EmptyMK` under the config's codec config. Then `translateLedgerStateWith` at epoch `N` of the pair out of the current era. The pairs are `requiringBoth (completeLedgerConfig'' (epochInfoLedger cfg st)) (translateLedgerState hardForkEraTranslation)`, which is `extendToSlot`'s `translateLS` (`HardFork/Combinator/State.hs:327-330`). | `{from_era, to_era, ledger_state_cbor, nes_cbor, diff_inserts, diff_deletes}` |
| `{"op": "translate_chain_dep_state", "config": CONFIG, "cbor": HEX, "epoch": N}` | `decodeDisk` of `HardForkChainDepState (CardanoEras StandardCrypto)`. Then `translateWith` at `N` of `requiringBoth (completeConsensusConfig'' ei) (translateChainDepState hardForkEraTranslation)`, which is `translateConsensus` (`HardFork/Combinator/Protocol.hs:426-436`). No chain-dep translation reads `ei`, so a fixed epoch info stands in for it. | `{from_era, to_era, chain_dep_state_cbor}` |

The answer fields:

- **`CONFIG`** is a node `configuration.yaml`, read the way `load_snapshot`
  reads it (`mkProtocolInfo`). The translation contexts come from its genesis
  files: the Alonzo genesis for Mary→Alonzo, the Conway genesis for
  Babbage→Conway, and the Shelley genesis and `tpraosInitialNonce` for
  Byron→Shelley.
- **`HEX`** is the hard-fork value in its disk encoding: the bytes of the golden
  files `ouroboros-consensus-cardano/golden/cardano/disk/LedgerState_<Era>` and
  `ChainDepState_<Era>`.
- **`ledger_state_cbor`** is `encodeShelleyLedgerState` of the translated
  per-era state after `forgetLedgerTables`.
- **`nes_cbor`** is the `NewEpochState` at the new era's `eraProtVerLow`.
- **`diff_inserts` and `diff_deletes`** count the translation's own UTxO table
  diff. Byron→Shelley gives the inserts. Shelley→Allegra gives the AVVM
  deletes. Every other boundary has no diff (`noNewTickingDiffs`).
- **`chain_dep_state_cbor`** is the `Serialise` encoding of the translated
  per-era `TPraosState` or `PraosState`, the bytes inside the disk telescope.

`python -m vibe.tools.oracle.era_translation_vectors` asks these (`--check`
compares) and writes `tests/conformance/vectors/consensus/era-translation/vectors.json`:

- every golden `LedgerState_{Shelley,Allegra,Mary,Alonzo,Babbage}` through
  `translate_era` at epoch `nes_el + 1`, under
  `tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml`;
- every golden `ChainDepState_{Byron,Shelley,Allegra,Mary,Alonzo,Babbage}`
  through `translate_chain_dep_state` under the same configuration.

`tests/conformance/test_era_translation_vectors.py` compares vibe's
`cardano_ledger_translations` and `cardano_chain_dep_state_translations`
byte for byte against these vectors.

The file is frozen from the pinned e3 image (M7.4.15a, VNODE-678) and all
eleven rows equal vibe's bytes. Until M7.4.15a the `LedgerState_Babbage` row
differed: vibe kept `nesRu` as the undecoded Babbage bytes, so the empty
`FreeVars.fvAddrsRew` set stayed `80` where Haskell writes Conway's `d9 0102 80`.
The typed `nesRu` codecs (`ledger/eras/shelley/reward_update.py`) now write it at
the new era's version (`docs/specs/gaps/ledger.md`).

`python -m vibe.tools.oracle.nes_ru_probe_vectors` (`--check` compares) writes
`tests/conformance/vectors/consensus/era-translation/nes_ru_probes.json`: 41 probes, each
the golden `LedgerState_Babbage` with its `nesRu` replaced (a `Complete` update,
non-empty and unsorted maps and sets, duplicates, indefinite and wrong-length
records, an unknown tag, out-of-range numbers), sent to `translate_era` at epoch 1.
Each row keeps Haskell's translated state or its decode error.
`tests/conformance/test_nes_ru_probe_vectors.py` checks that vibe gives the same state,
or refuses at the same byte.

`python -m vibe.tools.oracle.datum_memo_probe_vectors` (`--check` compares) writes
`tests/conformance/vectors/consensus/era-translation/datum_memo_probes.json`: 18 probes,
each the golden `LedgerState_Alonzo` or `LedgerState_Babbage` with its `utxosUtxo`
replaced by MemPack outputs (datum hashes, inline datums with non-canonical CBOR, an
inline datum that is not `Data`, native and Plutus reference scripts, and unknown or
wrong-era tags), sent to `translate_era` at epoch 1. Each row keeps Haskell's translated
state with its diff counts, or its decode error.
`tests/conformance/test_datum_memo_probe_vectors.py` checks that vibe writes the same
bytes (`upgradeTxOut` keeps the memoised datum and script bytes) or refuses at the same byte.

Inputs that cannot be checked with these ops:

- **A non-empty Byron UTxO.** The golden `LedgerState_Byron` has one. vibe
  raises `ByronUTxONotTranslated` (DEFER-LOW, m7.4.27), and the vector records
  Haskell's answer as a divergence.
- **Conway→Dijkstra.** This is the upgrade track (decision D1): vibe raises
  `UnsupportedEra`.

## HFC summary vectors (m7.3.12)

`python -m vibe.tools.oracle.hfc_summary_vectors` loads the two db-analyser
11.2.4 snapshots of the Conway devnet (`tests/conformance/vectors/ledger/devnet-conway*/snapshot`)
and asks `summary` with each one's own configuration, and with the first
one's configuration plus `TestDijkstraHardForkAtEpoch` 2, 3, 5 and 1000 (a
known transition out of Conway, `Cardano/Node/Protocol/Cardano.hs:256-260`;
db-analyser builds the triggers the same way, `Cardano/Tools/Config.hs:248-287`).
It freezes the answers in
`tests/conformance/vectors/consensus/hfc-summary/summary.oracle.jsonl`
(`--check` compares); `tests/conformance/consensus/test_hfc_summary_vectors.py`
requires vibe's `encode_interpreter(mk_interpreter(hard_fork_summary(cfg, st)))`
of the same `state` file and configuration to be the same bytes, offline.

These are the node's own answer bytes, and they do not depend on the N2C
version. The node answers `GetInterpreter` in `interpretQueryHardFork` with
`History.mkInterpreter $ hardForkSummary cfg st` (ouroboros-consensus
88ae3dbc, `HardFork/Combinator/Ledger/Query.hs:540-551`, the case at
`:548-549`), and encodes every `QueryHardFork` answer with
`encodeBlockQueryResult _ _ (QueryHardFork qry) = encodeQueryHardForkResult qry`
(`HardFork/Combinator/Serialisation/SerialiseNodeToClient.hs:512`), which
ignores both version arguments.

`--preview-state PATH` adds a row for a preview LedgerDB V2 `state` file that
is not in the repository. The one on the local machine was written before
cardano-node 10.7: its `meta` has no `tablesCodecVersion`, its tables are
`tables/tvar`, and its pool state is the pre-ledger-core-1.23 layout. The
generator offers its `state` byte for byte with an empty `tables` file and a
recomputed `meta`; 11.2.4 still rejects the `state`
(`DeserialiseFailure 1026645 "Number of bytes mismatch. Expected 32 number of
bytes, but got 28"`), and the row freezes that verdict. The offline test, with
`VIBE_PREVIEW_V2_STATE` set, checks that vibe rejects the same file at the
same byte for the same reason. A post-10.7 preview relay snapshot (slot
131397079) loads in 11.2.4, and its summary equals vibe's byte for byte; the
run is recorded in `docs/specs/gaps/consensus.md` (2026-12-23).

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

## DRep pulser vectors (m7.4.16)

`python -m vibe.tools.oracle.drep_pulser_vectors` (`--check` compares) freezes
Haskell's DRep pulser over states built for it, in
`tests/conformance/vectors/ledger/drep-pulser/ticked.oracle.jsonl` (with
`ticked.oracle.meta.json`, which records the image). The oracle loads the
Conway devnet's db-analyser snapshot (slot 1349, epoch 2), with vibe-built
`NewEpochState`s spliced in, and ticks it to slot 1500, the first slot of
epoch 3 (`tick`: TICK, NEWEPOCH and EPOCH, ending with
`setFreshDRepPulsingState`, `Conway/Rules/Epoch.hs:376`). `digests` with `nes`
then answers the `NewEpochState`, whose encoder finishes the pulser
(`finishDRepPulser`, `DRepPulser.hs:468-472`). Three cases: `control` (the
devnet state), `synthetic` (more DReps, accounts delegating to every kind of
DRep and pool, `InfoAction` proposals) and `word64` (balances near `2^64`,
so the `CompactCoin` sums wrap). The generator's docstring has the details.
`tests/conformance/test_ledger_drep_pulser_vectors.py` rebuilds the pulser
with vibe from the same states and requires vibe's `psDRepDistr`,
`psPoolDistr`, `psDRepState` and `psProposals` to be Haskell's bytes.

**The RATIFY half (m7.4.16b).** `python -m vibe.tools.oracle.drep_pulser_ratify_vectors`
(`--check` compares) freezes five more states by the same route, built with the
RATIFY vectors' world (`ratify_vectors`) into
`tests/conformance/vectors/ledger/drep-pulser-ratify/`: `drep_active_stake`,
`spo_active_stake` and `spo_active_stake_low` put UTxO stake, reward balances and
returned proposal deposits exactly on a DRep or SPO threshold (the conway Imp
`Active voting stake` claims). `spo_default_abstain` checks a pool's `AlwaysAbstain`
default vote, and `ratify_priority_order` checks that `runConwayRatify` sorts the
proposals by priority. Frozen with `vibe-node/ledger-oracle:11.2.4`
(`sha256:04ad95cf9927c106081debb205aef13eafb5d07d161f9b4778f1af704d723f85`).
`tests/conformance/test_ledger_drep_pulser_ratify.py` pulses vibe's own pulser over
these and every DRep pulser and RATIFY vector. After each pulse it requires the
`RatifyState`, the `ConwayGovState` and the whole `NewEpochState` to be Haskell's bytes.

## Raw N2C submission: the short-signature case (m7.0.10b)

`cardano-cli transaction submit` decodes the transaction file before it
connects and refuses a 63-byte vkey signature, so the seven such transactions
of the corpus above never reached the node. `scripts/n2c_submit.py` (stdlib
only) speaks the wire protocol itself: one N2C connection per transaction to a
peerless, non-forging 11.2.4 node, handshake at `NodeToClientV_23`, then
LocalTxSubmission `MsgSubmitTx` with the GenTx encoded as Haskell encodes it
(`[0, [6, #6.24(tx)]]`; the file's docstring cites every layer). It records
the node's answer, its trace lines, the mempool (`query tx-mempool`) and the
tip after each step. Controls built in the same run (a valid transaction `V`,
its flipped- and short-signature copies, `V` again) prove the frames reach
the mempool when the GenTx decodes.

1. `infra/devnet/devnet-run --purpose "…" --duration 20m -- infra/ledger-oracle/scripts/n2c_submit_devnet.sh`
   on the devnet host.
2. Copy `$DEVNET_LOG_DIR/<project>-n2c/` back (the script has already deleted
   the databases and every key).
3. `python -m vibe.tools.oracle.n2c_vectors --run <dir> --commit <shipped commit> --toolbox-id <pinned toolbox ID devnet-run printed>`
   replays every step through the oracle (`n2c-gentx`, `apply_tx` on the
   run's snapshot ticked to `S + 1`, `n2c-apply-tx-err` on the node's reject
   reasons) and freezes `tests/conformance/vectors/ledger/n2c_submit.jsonl`,
   `n2c_submit.meta.json` and `devnet-conway-n2c/` only if the node and the
   oracle agree on every step. `--check` replays the fixture.

Result of the 2026-12-22 run: for all nine 63-byte-signature frames the node
closed the connection (`Net.Mux.Local.ExceptionExit`, `DecoderFailure
(LocalTxSubmission …) … DeserialiseFailure … "PinnedSizedBytes 64: wrong
length, expected 64 bytes but got 63"`), sent no `MsgRejectTx`, added nothing
to the mempool and kept running; the oracle's `n2c-gentx` fails at the same
place (offset + 2 for the `MsgSubmitTx` head). `V` got `MsgAcceptTx`; the
flipped copy and `V` again got `MsgRejectTx` whose reason bytes equal the
oracle's `err_cbor`. `tests/conformance/test_ledger_n2c_submit_vectors.py`
checks all of it offline, and ties the bytes to Haskell: the client's own
encoders (imported from `n2c_submit.py`) reproduce every frozen frame, the
V23 `MsgProposeVersions`, and consensus' golden
`CardanoNodeToClientVersion19/GenTx_Conway` byte for byte; the comparison
gate (`n2c_vectors.agree`) passes every frozen step and flags each mutated one
(an answer to a short signature, another codec offset, other reason bytes, a
mempool change, an exited node).

## Storage-model traces (m7.0.10b)

vibe's ChainDB and LedgerDB code is checked against what **Haskell's own
storage-test models** answer, not against Python ports of them. A second
program, `storage-traces/` (`exe:storage-traces`), compiles
ouroboros-consensus 5.5.0.0's `Test.Ouroboros.Storage.ChainDB.Paths`
(storage-test) against `unstable-consensus-testlib` (the storage
`TestBlock`) and the library's `Ouroboros.Consensus.Storage.ChainDB.Impl.Paths`.
It runs their generators with fixed seeds and prints one JSON case per line.
Pass 1 covers the ChainDB `Paths` functions. Pass 2 adds the LedgerDB V2
state machine.

Design:

- **Same build plan.** `storage-traces.project` imports `cabal.project`
  and `cabal.project.freeze`, so every package the oracle links resolves to
  the same version and flags. The exporter adds only test libraries the
  11.2.4 plan already pins (QuickCheck 2.18.0.0, tasty 1.5.4,
  quickcheck-state-machine 0.10.4, fs-sim 0.5.0.1, `unstable-consensus-testlib`),
  with one exception for pass 2: quickcheck-dynamic, which the node does not
  link and the freeze therefore does not pin. `storage-traces.project` pins it
  to 4.0.1, the newest release in the `^>=4` range that storage-test asks for
  at the oracle's index-state.
- **A separate image.** Three Dockerfile stages (`storage-traces-deps`,
  `storage-traces-build`, `storage-traces`) start from the oracle's `deps`
  stage. They come before `runtime`, so the default target and the pinned
  ledger-oracle image ID are unchanged. A rebuild after this change gave
  `sha256:cc147188…` again. Keeping the oracle executable separate means a
  change to the exporter never re-pins the oracle.
- **Haskell's code, unchanged.** The test module comes from the
  `ouroboros-consensus-5.5.0.0` tarball that the `deps` stage fetched from
  CHaP: the tarball the library itself is built from, covered by the
  index signature. The build checks its SHA-256 (`PATHS_TEST_SHA256`). The
  module is byte-identical to `vendor/ouroboros-consensus` at `88ae3dbc`;
  `tests/conformance/storage/test_chaindb_paths_vectors.py` checks the
  vendored file against the same hash. The only edit removes the export list
  `(tests)`, so that the exporter can import `ReachableSetup`, its
  `Arbitrary` instance and the generators. The build fails if any other line
  would change. The build then runs Haskell's own `prop_isReachable` (1,000
  tests, fixed replay seed) through the module's tasty tree. Nothing in this
  repository re-implements `isReachable`, `computePath` or
  `maximalCandidates`. `app/Main.hs` only picks the inputs of the two
  functions that have no Haskell generator, adds the `isReachable` inputs
  that Haskell's own generator never makes (below), and writes JSON.

```bash
# from the repository root; reuses the oracle's toolchain/deps layers (a few minutes warm)
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --target storage-traces \
  --output type=image,name=vibe-node/storage-traces:11.2.4,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/storage-traces:11.2.4   # compare with the pin below
python -m vibe.tools.oracle.storage_traces            # write the vectors (pinned image only)
python -m vibe.tools.oracle.storage_traces --check    # regenerate and compare byte for byte
```

The same `rewrite-timestamp` / `unpack` error as above ends the build after
the image is named, so compare the image ID, not the exit status. Two builds
with `--no-cache-filter storage-traces-build,storage-traces` gave the same ID.
The pin below is the pass-2 build (it replaces pass 1's `sha256:452a1fbc…`;
the pass-1 vectors regenerate byte for byte, only their metas' image ID
changes). After this change the default target still builds the pinned
ledger-oracle image `sha256:cc147188…`.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
|------|-----------------------------------------------|------------------------------------------|
| arm64 | `sha256:9ed286a89de766959256e87ea715dc04de34f11f36d3036eca5b6c8691690d43` | `sha256:c1aadbfd1e7d9280399ef89487bea0b5745910ce26f3c257641a7211c3cb4d50` |

`vibe.tools.oracle.storage_traces.PINNED_IMAGES` holds the same values. The
generator runs the image by its checked ID, with `--network none`, and
writes nothing unless the ID is pinned. `VIBE_STORAGE_TRACES_ALLOW_UNPINNED=1`
allows `--check` against a development build.

`storage-traces paths KIND SEED0 COUNT SIZES` prints case `i` from
`unGen gen (mkQCGen (SEED0 + i)) (i mod SIZES)`. With `SIZES` = 100,
the sizes cycle through 0..99, QuickCheck's own schedule for a 100-test run.
`storage-traces version --json` gives the linked versions, and
`storage-traces tasty` runs the module's own test tree.

The vectors, in `tests/conformance/vectors/storage/chaindb-paths/`:

| File | Cases | Seeds | What Haskell computed |
|---|---|---|---|
| `is_reachable.jsonl` | 300 | 545000000 + i | `ReachableSetup` exactly as its `Arbitrary` instance makes it (current chain, fork tip, the `LookupBlockInfo` map, the expected `ChainDiff`), and `isReachable`'s answer; `prop_isReachable` holds on all 300 |
| `is_reachable_extra.jsonl` | 150 | 545050000 + i | `isReachable` on what `ReachableSetup` never makes, built from Haskell's generators: blocks missing from the `LookupBlockInfo` map (P itself in some cases), a connected fork without its intersection block, and forks of a chain from genesis that branch off below the current chain's anchor or start at genesis themselves. Haskell's generator stores every block and never forks below the anchor, so without this file four branches of `isReachable` (Impl/Paths.hs:445-482: `StoppedAt` matching the anchor or a chain block, a walk older than the anchor, `StoppedAtGenesis` with a chain not anchored at genesis) would have no case |
| `compute_path.jsonl` | 300 | 545100000 + i | a block-info map (a `ReachableSetup`'s, or a chain from genesis with a fork, from `genChainHelper` / `generateFork`; a quarter of the blocks removed in a third of the cases), `StreamFrom` / `StreamTo`, and `computePath`'s `Maybe Path` |
| `maximal_candidates.jsonl` | 200 | 545200000 + i | a chain and 0–4 forks (`generateChain`, `generateFork`; some blocks removed in a quarter of the cases), the successor index, `B`, an optional size limit, and `maximalCandidates`' list in Haskell's order |

Each `.meta.json` records the exporter image ID, GHC and linked versions,
the freeze file, the ouroboros-consensus commit, the module hashes, the
seeds, the case count, the file's SHA-256, a coverage summary and the JSON
form. The coverage summary counts reachable and unreachable cases, chains
and forks anchored at genesis, full rollbacks, forks shorter than the
rollback, EBB fork tips, the extra `isReachable` situations above, every
`Path` constructor, size limit 0, trimmed and duplicate candidates, and
candidates not in length order. The JSON form, lossless for the storage `TestBlock`:

- **hash**: the `TestHeaderHash` `Int` that hashable computes for the
  header, as a JSON integer. Its `Ord` is signed `Int` order, which fixes
  every `Set` and `Map` order (`maximalCandidates` successors, `block_info`
  lists).
- **chain hash**: `"genesis"` or a hash.
- **point**: `"origin"` or `{"slot", "hash"}`.
- **anchor**: `"genesis"` or `{"slot", "hash", "block_no"}`.
- **header**: every `TestHeader` field: `hash`, `prev`, `body_hash`, `slot`,
  `block_no`, `chain_length`, and `ebb` (null or the EBB epoch).
- **block info**: `VolatileDB.BlockInfo`, in ascending hash order.
- **fragments and `ChainDiff` suffixes**: `{"anchor", "headers"}`, oldest
  first.
- **`StreamFrom`**: `{"inclusive": real_point}` or `{"exclusive": point}`.
- **`Path`**: null, `{"tag": "NotInVolatileDB", "end"}`,
  `{"tag": "CompletelyInVolatileDB", "points"}` or
  `{"tag": "PartiallyInVolatileDB", "predecessor", "points"}`.

Objects have sorted keys (aeson, `ordered-keymap`). These are the conventions
of the LedgerDB V2 trace replayer: points are `"origin"` or `{"slot",
"hash"}`. The storage `TestBlock` hashes are integers, not that `TestBlock`'s
hash paths.

The offline test `tests/conformance/storage/test_chaindb_paths_vectors.py`
(default CI, no Docker) checks the following:

- the files match their metas;
- every case has the documented form;
- Haskell's answers agree with their own inputs.

It does **not** run vibe's code. The replay of every case against
`vibe.cardano.storage.chain_db.paths` belongs to module 6.2 (PR #214).

### Pass 2: the LedgerDB V2 state machine

The exporter also compiles storage-test's
`Test.Ouroboros.Storage.LedgerDB.StateMachine` and its
`StateMachine/TestBlock.hs` from the same tarball. This is the
quickcheck-dynamic `StateModel` test of the LedgerDB. The build checks both
SHA-256s (`LDB_SM_TEST_SHA256`, `LDB_TB_TEST_SHA256`) and the hashes of the
library modules the traces exercise: `LedgerDB/V2.hs`, `V2/Forker.hs`,
`V2/InMemory.hs`, `V2/LedgerSeq.hs`, `LedgerDB/Forker.hs`, `LedgerDB/API.hs`
and the testlib's `Test/Util/TestBlock.hs`. They are byte-identical to
`vendor/ouroboros-consensus` at `88ae3dbc`. The only edits drop the two export
lists, and the build fails if anything else would change. The build then
runs Haskell's own `InMemV2` property (100,000 tests, fixed replay seed).

**Backend: in memory only.** The traces use `inMemV2TestArguments`
(`V2.InMemory.InMemArgs`) on fs-sim's simulated file system (`simulatedFS`),
as Haskell's `InMemV2` property does. The test module imports the LSM
backend, so lsm-tree, blockio and liburing are linked (the image installs
`liburing2`), but the LSM property is never run and no trace uses it.

**How a trace is made.** Nothing in this repository re-implements the
model or the LedgerDB. `storage-traces ledgerdb-v2 KIND SEED0 COUNT SIZES`
runs `app/LedgerDBV2.hs`, which does three things for case `i`
(seed `SEED0 + i`, size `i mod SIZES`):

1. It takes the command list from quickcheck-dynamic's own generator
   (`generateActionsWithOptions defaultOptions`, which is
   `arbitrary :: Gen (Actions Model)`).
2. It runs Haskell's property `prop_sequential` on that list with
   `quickCheckWithResult` and records whether it held.
3. It runs the list again through quickcheck-dynamic's `runSteps` loop with
   Haskell's `perform`, `nextState` and postconditions, in the environment
   `prop_sequential` builds. It prints one JSON line per command with
   Haskell's response.

Each case prints a header line (`case`, `seed`, `size`, `steps`,
`property_holds`, `postconditions_held`, `handles_balanced`,
`rejected_by_precondition`), then its command lines.
`vibe.tools.oracle.ledgerdb_v2_traces` writes one JSONL file per trace and one
`.meta.json` per batch holding the headers. The V2 replayer of PR #209 replays
each file as one run from `Init`. The simulated file system is in memory, so
the runs are deterministic: two runs give identical bytes (`--check`).

The batches:

| Batch | Directory | Cases | Seeds | Commands |
|---|---|---|---|---|
| `state_machine` | `ledgerdb-v2/` | 200 | 545300000 + i | Haskell's generator and property, unchanged |
| `negative` | `ledgerdb-v2/` | 100 | 545310000 + i | the same generator. The `ValidateAndCommit` commands that `arbitraryAction` makes with a rollback past the limit (StateMachine.hs:326-330) fail Haskell's `precondition`. quickcheck-dynamic's default `validFailingAction` is `False`, so Haskell's own runs drop them, and `ValidateExceededRollBack` never happens there. In this batch they run as quickcheck-dynamic negative actions (`XModel`: every other method is Haskell's), checked by Haskell's `postconditionOnFailure` |
| `forks` | `ledgerdb-v2/` | 100 | 545320000 + i | `negative` plus forks. Haskell's `genBlocks` only makes fork number 0 (TestBlock.hs:313-333), so its runs never switch to *different* blocks: a rollback re-pushes the same blocks. Here, in half of the `ValidateAndCommit` commands, the first new block takes fork number 1–3, by `modifyFork`'s rule and producing its own point's token as `genBlock` does |
| `invalid` | `ledgerdb-v2-invalid/` | 100 | 545330000 + i | `forks` plus, in half of the `ValidateAndCommit` commands, one more block marked `Invalid` (fork number 7). The command is negative. `perform` calls `error` on `ValidateLedgerError` (StateMachine.hs:647); the exporter catches it and records the message as the response. Haskell's `nextState` keeps the model (`modelUpdateLedger`), and the trace records that |

The `invalid` traces sit in their own directory because they use two
fields the #209 replayer does not read yet (`"valid": false` and
`"resp": "invalid"`).

The trace form extends the one PR #209's replayer reads (`Init`,
`ValidateAndCommit`, `GetState`, `DropAndRestore`, `OpenAndCloseForker`, and
the snapshot commands `WipeLedgerDB`, `TruncateSnapshots` and
`ForceTakeSnapshot` as they are). It only adds fields:

- `salt` on `Init` and `DropAndRestore`: the LSM salt, unused in memory;
- per block, `valid` and `tx` (`consumed`, `produced`), the single
  transaction of the storage-test `TestBlock`;
- `resp: "invalid"` and `error` (perform's message, naming the last valid
  point);
- `haskell_model_unchanged` on refused `Invalid` commands;
- on every line, `polarity` (`+`, or `-` for a negative action), `post`
  (the postcondition), `precondition` (quickcheck-dynamic's
  `computePrecondition`) and `handles` (`getNumLedgerTablesHandles` and the
  handle count from the trace events, after the command);
- `fs`: every file of the simulated file system with its size, after the
  commands that touch it.

Points are `"origin"` or `{"slot", "hash"}`, the `TestHash` path newest
first.

**Coverage.** Each batch meta's `coverage` counts the commands by the
LedgerDB branch they take:

- `ValidateAndCommit`: `ok`, `exceeded` (beyond k, past the immutable tip,
  beyond the whole chain), `invalid` (the only block or after valid ones,
  with a rollback), no blocks;
- the rollback: 0, inside the volatile part, to the immutable tip, exactly
  k;
- the immutable tip advancing;
- a switch to the same or to other blocks, and blocks pushed again after a
  rollback;
- `DropAndRestore`: 0, inside the volatile part, to the immutable tip, with
  an intact, a truncated or no snapshot on disk;
- snapshots: written, not written at origin, already there;
- truncate and wipe, with and without snapshots;
- every k from 1 to 6.

A small tracker follows the chain each trace implies only to classify the
commands. Every `GetState` checks it against Haskell's answer
(`tracker_mismatch` is 0 everywhere).

In Haskell's own runs (`state_machine`), every branch has cases except
`exceeded` and the switch to other blocks. Those are what the
supplementary batches add. The invalid-block branch exists only in
`invalid`.

Some LedgerDB branches cannot be reached by any sequence of Haskell's
commands in this harness, so no batch has them (an independent audit
found 0 cases for each):

- `initialize`'s `InitFailureTooRecent` (API.hs:579-612). The harness's
  replay goal is the newest block ever put in `dbBlocks`
  (StateMachine.hs:537). Every snapshot is taken at the immutable tip,
  which is one of those blocks, so no snapshot is ahead of the goal.
- Falling back from a damaged newest snapshot to an intact older one.
  `TruncateSnapshots` empties the `state` file of every snapshot
  (V2.hs:257-261), and the immutable tip only moves forward, so any intact
  snapshot is always newer than the damaged ones. The missing-metadata,
  wrong-backend and legacy-snapshot cases need files no command writes.
- Trimming old snapshots. `ForceTakeSnapshot` is `takeSnapshotNOW`
  (V2.hs:209-218), which takes a snapshot and never trims; only
  `implTryTakeSnapshot` trims (V2.hs:431).

These need a different harness (a real ImmutableDB, damaged files), not
more seeds.

The offline test `tests/conformance/storage/test_ledger_db_v2_vectors.py`
(default CI, no Docker) checks the following:

- the files match the batch metas;
- every line has the documented form;
- Haskell's property and postconditions held on every case, with balanced
  handles after every command;
- each block extends its parent;
- an invalid command's error names the block before the `Invalid` one;
- each response follows from the lines before it: `exceeded` exactly when
  the rollback is longer than the volatile part, `GetState` the tips of
  the implied chain, the snapshot files after the snapshot commands. A
  replayer needs nothing beyond the trace;
- the coverage minimums;
- the vendored module hashes and the Dockerfile and README pins.

It does **not** run vibe's code. The replay belongs to PR #209 (module 6.3,
`tests/conformance/storage/test_ledger_db_v2_haskell_traces.py`).

## Storage-model traces, pass 3: the ChainDB state machine (m7.6.5b)

Pass 3 freezes **Haskell's own ChainDB q-s-m model**
(`Test.Ouroboros.Storage.ChainDB.StateMachine` and `.Model`, storage-test of
ouroboros-consensus 5.5.0.0) as JSONL traces: command sequences from
Haskell's own generator, the model's response to each (the response the
real ChainDB is checked to give, by the q-s-m postcondition), and the model
after each step: its selected chain, its ImmutableDB and the tip of its
immutable prefix. It is the acceptance source for the followers (6.5b,
`tests/conformance/storage/test_chaindb_follower_traces.py`) and for chain
selection and the ChainDB (6.6, 6.7).

Design:

- **Its own image.** `storage-traces/chaindb-sm/` has its own Dockerfile,
  cabal file and project file, and builds `FROM` the cached
  `vibe-node/ledger-oracle-deps:11.2.4-m7010` image (whose `cabal.project`
  and freeze equal this directory's). Neither the ledger oracle nor the
  pass 1/2 `storage-traces` image changes. `chaindb-sm-traces.project`
  imports `cabal.project` and `cabal.project.freeze` and pins
  quickcheck-dynamic 4.0.1 as pass 2 does.
- **Haskell's code, unchanged but for one line.** The six storage-test
  modules come from the CHaP tarball the library is built from, checked by
  SHA-256 together with the library modules whose behaviour the traces
  record (`Impl/Follower.hs`, `Impl/ChainSel.hs`, `Impl/Background.hs`,
  the testlib's storage `TestBlock`). The hashes are
  `vibe.tools.oracle.chaindb_sm_traces.HASKELL_MODULES`, checked again
  against `vendor/ouroboros-consensus` by the replay test. The only edit
  replaces `StateMachine.hs`'s export list (lines 33-80) with `where`; the
  build fails if the diff is anything else. The build then runs Haskell's
  own `prop_sequential` tree (200 tests, fixed replay seed).
- **What the exporter adds.** `app/Main.hs` generates
  `(genSecurityParam, arbitrary SmallChunkInfo, generateCommands (smUnused LoEDisabled k chunkInfo))`
  from `mkQCGen seed`, walks the model with `lockstep` / `toMock`, runs the
  same commands against the real ChainDB as `runCmdsLockstep` does
  (`real_ok`), and writes JSON. **Choices:** LoE disabled, and
  `AddPerasCert`, `AddPerasVote` and `GetLatestPerasCertOnChainRound`
  removed from the generator with `suchThat`, because 11.2.4 runs neither
  (block bodies may still carry a mock Peras certificate from `genBody`).

```bash
# from the repository root; reuses the cached deps image
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  -f infra/ledger-oracle/storage-traces/chaindb-sm/Dockerfile \
  --output type=image,name=vibe-node/chaindb-sm-traces:11.2.4-m765b,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/chaindb-sm-traces:11.2.4-m765b   # compare with the pin below
python -m vibe.tools.oracle.chaindb_sm_traces            # write the traces (pinned image only)
python -m vibe.tools.oracle.chaindb_sm_traces --check    # regenerate and compare byte for byte
```

As above, the `rewrite-timestamp` / `unpack` error ends the build after the
image is named; compare the image ID.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
| --- | --- | --- |
| arm64 | `sha256:e87cc6327c697ec498fea74e7d451ca67cf942788c4fd66cd478bfa331856172` | `sha256:afc5d0cc3dea7704e7a4a94290484149a3a99051789949954678c7d9d5680765` |

The same IDs are `vibe.tools.oracle.chaindb_sm_traces.PINNED_IMAGES`.

| Batch | Files | Cases kept | Seeds | Kept |
| --- | --- | --- | --- | --- |
| `all` | `all_00.jsonl`, `all_01.jsonl` | 187 of 200 | 545400000 + i, size i mod 100 | every case with a command |
| `followers` | `followers_00.jsonl` … `followers_05.jsonl` | 531 of 3000 | 545410000 + i, size i mod 100 | cases with a `FollowerInstruction` or `FollowerForward` that does not fail (Haskell's generator rarely reaches a follower) |
| `iterators` (m7.6.5c) | `iterators_00.jsonl` … `iterators_03.jsonl` | 164 of 240000 | 545840000 + i, size i mod 100 | cases with an `IteratorNextGCed` that neither fails nor is exhausted, after a `PersistBlksThenGC` since its iterator's `Stream` (`iterator_relevant`), cut after their last iterator command; the seed window was picked from a search of 600,000 cases to hold the rarest GC branches |

The `iterators` batch uses the same image with other generator arguments
(`chaindb-sm 545840000 240000 100`); no image was built for it. Its
replay is `tests/conformance/storage/test_chaindb_iterator_traces.py`.
`python -m vibe.tools.oracle.chaindb_sm_traces --batch iterators` regenerates
it alone (the exporter's output is read as a stream).

Each file holds, per case, a header line (seed, size, `k`, chunk size,
`real_ok`) and one line per command; `all.meta.json`,
`followers.meta.json` and `iterators.meta.json` record the image, the generation rule, the JSON form,
each file's SHA-256 and the coverage of commands and responses. A
`TestHeaderHash` is an `Int`; blocks carry their `EncodeDisk` bytes.

## Storage-model traces, pass 4: the GC schedule (m7.6.7a)

Pass 4 adds storage-test's `Test.Ouroboros.Storage.ChainDB.GcSchedule` to the
`storage-traces` exporter (`storage-traces/app/GcSchedule.hs`). The test
models the ChainDB's VolatileDB garbage-collection schedule, and its
`runGcSchedule` runs the library's real `newGcSchedule`, `scheduleGC`,
`gcScheduleRunner` and `dumpGcSchedule` (`ChainDB/Impl/Background.hs:564-662`)
in io-sim. The exporter draws Haskell's own `TestSetup` (`arbitrary`,
GcSchedule.hs:430-458) from fixed seeds and prints, per case, the real
schedule's queue after every block and every GC it ran (picoseconds), the
model's summaries and GCs, and QuickCheck's verdict on the test's four
properties for that case.

- **Haskell's code, unchanged.** `GcSchedule.hs` comes from the same
  5.5.0.0 tarball, checked by SHA-256 (`GC_TEST_SHA256`) together with the
  library module it runs (`GC_LIB_SHA256`, `Impl/Background.hs`). The only
  edit drops the export list `( example, tests )`; the build compares the
  diff with the expected one (`cmp`) and fails on any other change. The
  build then runs the module's own tasty tree (`queueLength`, `overlap`,
  `unnecessaryOverlap`, `model vs impl`; 1,000 tests each, replay seed
  20261225). io-sim 1.8.0.1 and time 1.12.2 come from the freeze.
- **Its own tag.** The pass-4 build is tagged
  `vibe-node/storage-traces:11.2.4-m767a`; the pass-1/2 pin above
  (`vibe-node/storage-traces:11.2.4`) stays on its build. The pass-1 vectors
  regenerate byte for byte from the pass-4 image too (`paths`; checked
  once at this change), and the `version --json` output that the pass-1/2
  metas record is unchanged (pass 4 adds `version --json gc-schedule`).

```bash
# from the repository root; reuses the deps layers (a few minutes warm)
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --target storage-traces \
  --build-context deps=docker-image://vibe-node/ledger-oracle-deps:11.2.4-m7010 \
  --output type=image,name=vibe-node/storage-traces:11.2.4-m767a,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/storage-traces:11.2.4-m767a   # compare with the pin below
python -m vibe.tools.oracle.gc_schedule_vectors            # write the vectors (pinned image only)
python -m vibe.tools.oracle.gc_schedule_vectors --check    # regenerate and compare byte for byte
```

As for the other passes, the `rewrite-timestamp` / `unpack` error ends the
build after the image is named; compare the image ID.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
|------|-----------------------------------------------|------------------------------------------|
| arm64 | `sha256:4625dfafc5d8b7737b21a200724139187c695f2f55aba4d546d269854f3459ee` | `sha256:d15826f67068ecb023b12b751822f566e48169017d8faedb1877e648697cbf27` |

`vibe.tools.oracle.gc_schedule_vectors.PINNED_IMAGES` holds the same values.
`storage-traces gc-schedule SEED0 COUNT SIZES` prints case `i` from
`unGen arbitrary (mkQCGen (SEED0 + i)) (i mod SIZES)`;
`storage-traces tasty-gc-schedule` runs the module's own tree.

The vectors, in `tests/conformance/vectors/storage/gc-schedule/` (four part
files, 25 cases each, 5.3 MB): 100 cases from seed 20261225, sizes 0..99
(49,500 blocks, 2,235 GCs). `model vs impl`, `overlap` and
`unnecessaryOverlap` hold on all 100; `queueLength` holds on the 37 with
`gcDelay >= gcInterval` and discards the rest, as its `==>` does. One case
has a zero delay, where a GC falls due at the arrival time itself. The replay
is `packages/vibe-cardano/tests/storage/chain_db/test_gc_schedule.py`: vibe's
`schedule_gc` and `gc_schedule_runner` on a simulated clock must give the
same queues and the same GCs at the same picosecond times.

## HFC history vectors (m7.3.4)

The port of `Ouroboros.Consensus.HardFork.History`
(`vibe.cardano.consensus.hardfork.history`) is checked against what Haskell
itself answers. A third program, `hfc-history/` (`exe:hfc-history`), links
the ouroboros-consensus 5.5.0.0 library and compiles its own
`Test.Consensus.HardFork.Infra` (consensus-test), the generators of
Haskell's History and Summary property tests, unchanged. It prints one JSON
case per line.

Design, as for the storage traces:

- **Same build plan.** `hfc-history.project` imports `cabal.project` and
  `cabal.project.freeze`. The exporter adds only QuickCheck 2.18.0.0, which
  the 11.2.4 plan already pins.
- **A separate image.** Three Dockerfile stages (`hfc-history-deps`,
  `hfc-history-build`, `hfc-history`) start from the oracle's `deps` stage,
  before `runtime`: a rebuild of the default target gave the pinned
  `sha256:cc147188…` again.
- **Haskell's code, unchanged.** `Infra.hs` comes from the
  `ouroboros-consensus-5.5.0.0` tarball. The `deps` stage's store already
  holds the library, so cabal may not have kept the tarball: the build
  fetches it from CHaP when it is missing, checks its SHA-256 against CHaP's
  signed index (`01-index.tar`, verified by `cabal update`) and the pin
  `d0cfbdb5…`, then checks `Infra.hs` (`51924c36…`). The file is
  byte-identical to `vendor/ouroboros-consensus` at `88ae3dbc`;
  `tests/conformance/consensus/test_hfc_history_vectors.py` checks the
  vendored file and the four library modules (`EraParams.hs`, `Summary.hs`,
  `Qry.hs`, `EpochInfo.hs`) against the hashes in the meta files. Nothing in
  this repository re-implements a Haskell generator: `app/Main.hs` picks the
  query arguments, the transitions and ledger tip given to `summarize`, the
  field moved in a mutated summary, the network-shaped era parameters and
  the hand-written CBOR inputs, and writes JSON.

```bash
# from the repository root; reuses the oracle's toolchain/deps layers (a few minutes warm)
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --target hfc-history \
  --output type=image,name=vibe-node/hfc-history:11.2.4,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/hfc-history:11.2.4   # compare with the pin below
python -m vibe.tools.oracle.hfc_history            # write the vectors (pinned image only)
python -m vibe.tools.oracle.hfc_history --check    # regenerate and compare byte for byte
```

As above, the `rewrite-timestamp` / `unpack` error can end the build after
the image is named, so compare the image ID, not the exit status. Two builds
with `--no-cache-filter hfc-history-build,hfc-history` gave the same ID.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
|------|-----------------------------------------------|------------------------------------------|
| arm64 | `sha256:e1e9019370ac509e21bdd3f61816b0e0a1055b7ac5be595489397a313ef69587` | `sha256:594ef607e04e9d0ccb2242888826ef36dadda4a33bfe173ffbeeb781b47a901b` |

`vibe.tools.oracle.hfc_history.PINNED_IMAGES` holds the same values. The
generator runs the image by its checked ID, with `--network none`, and
writes nothing unless the ID is pinned. `VIBE_HFC_HISTORY_ALLOW_UNPINNED=1`
allows `--check` against a development build.

`hfc-history (summary|summarize|invariant) SEED0 COUNT SIZES` prints case
`i` from `unGen gen (mkQCGen (SEED0 + i)) (i mod SIZES)`;
`hfc-history network` and `hfc-history codec` print fixed cases;
`hfc-history version --json` gives the linked versions.

The vectors, in `tests/conformance/vectors/consensus/hfc-history/`:

| File | Cases | Seeds | What Haskell computed |
|---|---|---|---|
| `summary.jsonl` | 300 | 507000000 + i | a `genSummary` summary (1 to 4 eras, some Peras-enabled), its bytes, `invariantSummary`, and every query at every slot and epoch up to two past the horizon and at each bound time, its picosecond neighbours and 40 random times: `slotToEpoch`, `slotToEpoch'`, `slotToWallclock`, `slotToSlotLength`, `slotToGenesisWindow`, `epochToSlot`, `epochToSlot'`, `epochToSize`, `wallclockToSlot` with `runQueryEraIndexed`'s era index or `PastHorizon`, and the five `summaryToEpochInfo` functions |
| `summarize.jsonl` | 200 | 507100000 + i | `summarize` of a `genShape` shape, transitions for the first k eras and a ledger tip (Origin in a fifth of the cases), then the same queries |
| `invariant.jsonl` | 600 | 507200000 + i | a `genSummary` summary with one era's start or end time, slot or epoch, or its epoch size, moved by ±1, ±2 or ±10 (or its end made unbounded or equal to its start), and `invariantSummary`'s verdict and message: 361 hold, 239 fail |
| `network.jsonl` | 6 | fixed | mainnet-shaped (transitions at epochs 208, 236, 251, 290, 365, 507) and preprod-shaped (4, 5, 6, 7, 12, 163) Byron..Conway summaries from `summarize`, two preprod tips before the transitions are known, and a devnet shape with every era at epoch 0 (whose empty eras `invariantSummary` rejects), with queries around every bound and the horizon |
| `codec.jsonl` | 77 | fixed | `Bound`, `SafeZone`, `EraParams`, `EraEnd`, `EraSummary` and `Summary` (1, 2 and 7 eras) inputs, valid and malformed: the decoder's verdict, the re-encoding, the trailing bytes, and `deserialiseOrFail`'s verdict on the whole input (it ignores trailing bytes) |

Each `.meta.json` records the exporter image ID, GHC and linked versions,
the freeze file, the ouroboros-consensus commit, the module hashes, the
seeds, the case count, the file's SHA-256, a coverage summary and the JSON
form. Times are integers of picoseconds. The replay is
`tests/conformance/consensus/test_hfc_history_replay.py`.

## HotKey vectors (m7.3.10)

vibe's KES hot key (`vibe.cardano.consensus.protocol.hotkey`) is checked
against what **Haskell's own `HotKey`** does, not against a Python model of
it. A third program, `hotkey-vectors/` (`exe:hotkey-vectors`), links
ouroboros-consensus 5.5.0.0's `protocol` sublibrary and drives
`Ouroboros.Consensus.Protocol.Ledger.HotKey` (through
`instantiatePraosCredentials`, the node's own path for key files, and
`mkHotKeyAtEvolution` / `mkEmptyHotKey`), `praosCheckCanForge` and
`forgePraosFields` over the cardano-cli fixtures in
`packages/vibe-cardano/tests/crypto/fixtures/cardano-cli` (the KES sign key,
both opcerts and the cold verification key). Each step calls the library
function and records its result, or the `error` it raised, and the key's
`getInfo`, `kesAbsolutePeriod`, `isPoisoned` and `getOCertMaybe` after it.
Nothing re-implements `evolveKey`; `app/Main.hs` only chooses the calls.

- **Same build plan, no network.** `hotkey-vectors.project` imports
  `cabal.project` and `cabal.project.freeze`. The script compiles the exporter
  inside the oracle's `deps` image with `--network none`, so every package
  must already be the one ledger-oracle links. It adds no Dockerfile stage and
  changes no pinned image.
- **Scenarios** (14, 111 steps): the full life of a key with
  `maxKESEvolutions = 62` (before the start, the start, every Sum6KES tree
  boundary at evolutions 15/16, 31/32, 47/48, the last period, the end period,
  far past it, moving backwards); `maxKESEvolutions` 0, 2, 64 and 65 (65 hits
  `"Could not update KES key"` past Sum6KES's 64 periods); a key made at
  evolution 5; an empty (poisoned) key; `finalize` on a static key (a no-op:
  the key still signs); `praosCheckCanForge` around the start period with
  129,600 and 100 slots per KES period; `forgePraosFields` before and after
  poisoning.

```bash
# from the repository root: the oracle's deps stage (cached), then the vectors
docker buildx build --target deps -t vibe-node/ledger-oracle-deps:11.2.4 infra/ledger-oracle
infra/ledger-oracle/scripts/gen-hotkey-vectors.sh           # write the vectors
infra/ledger-oracle/scripts/gen-hotkey-vectors.sh --check   # regenerate and compare byte for byte
```

The script writes `tests/conformance/vectors/consensus/hotkey/hotkey.json`
(the exporter's JSON with sorted keys) and `hotkey.meta.json` (the `deps`
image ID, GHC, the freeze-file, exporter and fixture hashes, the scenario and
step counts, the SHA-256 of the raw output and of the file). `DEPS_IMAGE`
selects another tag of the `deps` stage. Two runs gave the same file.
`packages/vibe-cardano/tests/consensus/test_hotkey.py` (default CI, no Docker)
replays every step against vibe's hot key and requires the same result, error
message and state.

## State-query vectors (m7.4.20)

vibe's ledger state queries (`vibe.cardano.ledger.api.state_query`, with the
wallet's `getNonMyopicMemberRewards`, PoolRank's query-side ranking and, since
M7.4.20b, the wallet's `poolsByTotalStakeFraction`, which answers
`GetStakeDistribution2`) are
checked against what **Haskell's own query functions** answer for the same
`NewEpochState`. `query-vectors/` (`exe:query-vectors`) links
cardano-ledger-api 1.15.0.0 and cardano-ledger-shelley 1.20.0.1. It decodes
each Conway `NewEpochState` and each argument with the ledger's `DecCBOR` at
Conway's `eraProtVerHigh` (11), calls the
`Cardano.Ledger.Api.State.Query` function named by the request (or
`PoolRank.percentile'`, or `Shelley.API.Wallet.poolsByTotalStakeFraction` with
`maxLovelaceSupply` as its argument), and prints the hex of the answer's `EncCBOR`.
Nothing re-implements a query: `app/Main.hs` only parses the request.

- **Same build plan, no network.** `query-vectors.project` imports
  `cabal.project` and `cabal.project.freeze`, and the script compiles the
  exporter inside the oracle's `deps` image with `--network none`, as for the
  HotKey vectors. It adds no Dockerfile stage and changes no pinned image.
- **The inputs are vibe's.**
  `packages/vibe-cardano/tests/ledger/api/query_vector_cases.py` builds the
  states from one seed and encodes them with vibe's `NewEpochState` codec.
  Haskell decoding them is itself a check of that encoder. The states are 70:
  7 aimed at boundaries Haskell decides (the PV 11 change of
  `queryStakeSnapshots` with a `Word64` wrap, `updateDormantDRepExpiry` at
  `expiry + dormant == epoch` and past `Word64`, committee terms ending this
  epoch), 30 random ones for every query, 30 with delegating pools and
  self-delegating owners for `getNonMyopicMemberRewards`, and 3 for
  `poolsByTotalStakeFraction` (M7.4.20b: no instant stake, pools with no stake,
  stake to an unregistered pool). That makes 1,593 queries over 20 functions:
  1,392 over the 19 `Query.hs` functions, and 201 of `poolsByTotalStakeFraction`
  (every state at the default supply; the non-myopic and the 3 aimed states also
  at supplies that put the total stake at 0, 1, the active stake and -1). There
  are also 163 `percentile'` likelihoods (empty, short, over-long, extreme, and
  real decayed ones). The M7.4.20b cases are appended after every earlier draw,
  so the earlier states, requests and answers did not move. No state holds proposals,
  because encoding a `GovActionState` waits for m7.1.4.

```bash
# from the repository root, after uv sync: the oracle's deps stage (cached), then the vectors
docker buildx build --target deps -t vibe-node/ledger-oracle-deps:11.2.4 infra/ledger-oracle
infra/ledger-oracle/scripts/gen-query-vectors.sh           # write the vectors
infra/ledger-oracle/scripts/gen-query-vectors.sh --check   # regenerate and compare byte for byte
```

The script writes `tests/conformance/vectors/ledger/state_query/query.json`
(states, requests and Haskell's answers) and `query.meta.json` (the `deps`
image ID, GHC, the freeze-file, exporter and cases-module hashes, the counts,
and the SHA-256 of the raw output and of the file). It stops if Haskell fails
any request. `packages/vibe-cardano/tests/ledger/api/test_query_vectors.py`
(default CI, no Docker) rebuilds the states and requires them to encode to the
stored bytes. It then requires every vibe answer to equal Haskell's byte for
byte, and every `percentile'` to match bit for bit.

The frozen vectors name a pinned `deps` stage (M7.4.20c, EVID-4). They were
first written with a local `vibe-node/ledger-oracle-deps:11.2.4` build that
nothing pins. On 2026-12-29 `--check` with
`DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010`, the stage the Mempool
traces pin below, gave `query.json` byte for byte (the raw output's SHA-256 is
unchanged), and the write run recorded that image's ID in `query.meta.json`.

## Consensus traces: Praos chain order (m7.3.5)

vibe's Praos chain order (`comparePraos`, `preferCandidate` on `SelectView`,
the per-era `VRFTiebreakerFlavor`) is checked against what Haskell's library
answers. A third program, `consensus-traces/` (`exe:consensus-traces`), links
ouroboros-consensus 5.5.0.0's `protocol` and `cardano` sublibraries and
compiles protocol-test's `Test.Consensus.Protocol.Praos.SelectView`
unchanged, for its `Arbitrary (SelectView (Praos c))` generator and its two
tasty properties.

- **Same build plan.** `consensus-traces.project` imports `cabal.project`
  and `cabal.project.freeze`; it adds only test libraries the 11.2.4 plan
  already pins. `app/Test/Cardano/Ledger/Core/Arbitrary.hs` is a shim with no
  instances of its own: SelectView.hs imports that ledger testlib module only
  for the `Arbitrary` instances it re-exports from cardano-slotting's and
  cardano-crypto-class's testlibs, which the shim imports, so the plutus and
  Byron testlibs are not built.
- **A separate image.** Three stages (`consensus-traces-deps`,
  `consensus-traces-build`, `consensus-traces`) come before `runtime`, so the
  ledger-oracle and storage-traces pins are unchanged.
- **Haskell's code, unchanged.** SelectView.hs comes from the
  `ouroboros-consensus-5.5.0.0` CHaP tarball; the build checks its SHA-256
  (`c0ca2a93…`), the same as `vendor/ouroboros-consensus` at `88ae3dbc`
  (checked again by the test). The build runs its tasty tests ("Eq & Ord",
  "Consistency with Ord"; 1,000 tests each, replay seed 20261222).
  `comparePraos` itself is not exported; the exporter calls
  `preferCandidate` on `PraosTiebreakerView`, which is `comparePraos`
  (Common.hs:267-270).

```bash
# from the repository root; reuses the oracle's toolchain/deps layers
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --target consensus-traces \
  --output type=image,name=vibe-node/consensus-traces:11.2.4,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/consensus-traces:11.2.4   # compare with the pin below
python -m vibe.tools.oracle.consensus_traces            # write the vectors (pinned image only)
python -m vibe.tools.oracle.consensus_traces --check    # regenerate and compare byte for byte
```

As above, the build ends with the `rewrite-timestamp` / `unpack` error after
naming the image. Two builds with
`--no-cache-filter consensus-traces-build,consensus-traces` gave the same ID.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
|------|-----------------------------------------------|------------------------------------------|
| arm64 | `sha256:fb435e885ac95a5436ed4aca50897f1a9cff30e6469060b7454a1b928889e6f9` | `sha256:30705c0b2fdd444080a63076f502963749bdb0a561b6053a1e13a3bb62db5c94` |

`vibe.tools.oracle.consensus_traces.PINNED_IMAGES` holds the same values;
`VIBE_CONSENSUS_TRACES_ALLOW_UNPINNED=1` allows `--check` against a
development build.

Commands: `chain-order MODE SEED0 COUNT SIZES` prints case `i` from
`unGen gen (mkQCGen (SEED0 + i)) (1 + i mod SIZES)`, where ours, the
candidate and the flavor are Haskell's `arbitrary`; for modes other than
`any` the candidate is redrawn at the same size until it has ours's block
number (`equal-block-no`), also its slot (`equal-slot`), also its issuer
(`equal-issuer-and-slot`). `chain-order-named` prints 36 fixed cases under
`Unrestricted`, `Restricted 5` and `Restricted 0`: the Common.hs:213-228
transitivity triple in every order, forks 2 and 10 slots apart, slot
distances 5 and 6, the same issuer and slot with issue number ±1 or equal,
longer and shorter candidates, identical tips and VRF byte order.
`era-flavors` reads a Shelley genesis on stdin and prints
`shelleyVRFTiebreakerFlavor (mkShelleyBlockConfig …)` for Shelley to
Dijkstra. Each case records `prefer_candidate` (on `SelectView`),
`compare_praos`, and the two total `Ord`s (`compare`, `compare_tiebreaker`).

The vectors, in `tests/conformance/vectors/consensus/chain-order/`:
`select_view_any` (400), `select_view_equal_block_no` (800),
`select_view_equal_slot` (500), `select_view_equal_issuer_and_slot` (300),
`named` (108) and `era_flavors` (7). Each `.meta.json` records the image ID,
versions, seeds, counts, the file's SHA-256, a coverage summary (every
`ShouldSwitch` reason and `ShouldNotSwitch` ordering, restricted ties out of
the window, `Ord`-less-but-no-switch cases) and the JSON form.
`tests/conformance/consensus/test_chain_order_vectors.py` (default CI, no
Docker) replays every case against vibe's code.

## Mempool traces (m7.8.7a)

vibe's generic mempool (`vibe.cardano.mempool.{internal_state,update,query,init}`)
is checked against Haskell's own mempool, step by step. `mempool-traces/`
(`exe:mempool-traces`) opens ouroboros-consensus 5.5.0.0's mempool with
`openMempoolWithoutSyncThread` over the `unstable-mock-block` UTxO ledger
and a mocked `LedgerInterface`, exactly as consensus-test's
`withTestMempoolWithTimeoutConfig` does (`Test/Consensus/Mempool.hs:780-817`),
and runs each input script in `IOSim` (`runSimOrThrow`), so the injected
durations of `testTryAddTx` are exact and every answer is deterministic.

- **Its own Dockerfile and image.** `mempool-traces/Dockerfile` builds
  `FROM` the oracle's `deps` stage (a local tag, `DEPS_IMAGE`); the
  ledger-oracle image and the other exporters are not changed.
  `mempool-traces.project` imports `cabal.project` and
  `cabal.project.freeze` and adds the exporter; the extra libraries
  (`unstable-mock-block`, `unstable-consensus-testlib`, `io-sim`,
  QuickCheck) come from the same 11.2.4 plan.
- **Haskell's code, unchanged.** consensus-test's
  `Test.Consensus.Mempool.Util` (the test block `SimpleBftBlock
  SimpleMockCrypto BftMockCrypto`, `testInitLedger`, `mkTestLedgerConfig`,
  `applyTxToLedger`, `bumpTip`) is copied from the `ouroboros-consensus-5.5.0.0`
  CHaP tarball the library is built from; the build checks its SHA-256
  (`b91ce9f8…`, the same as `vendor/ouroboros-consensus` at `88ae3dbc`,
  checked again by the replay test) and those of the library modules under
  test (`Mempool/{API,Capacity,Init,Query,TxSeq,Update,Impl/Common}.hs`,
  `Ledger/SupportsMempool.hs`, `Mock/Ledger/{Block,State,UTxO,Address}.hs`).
  `app/Main.hs` only parses scripts, calls the `Mempool` record's fields and
  writes JSON.

```bash
# from the repository root; needs the local deps tag (DEPS_IMAGE)
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  -f infra/ledger-oracle/mempool-traces/Dockerfile \
  --output type=image,name=vibe-node/mempool-traces:11.2.4-m787a,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/mempool-traces:11.2.4-m787a   # compare with the pin below
python -m vibe.tools.oracle.mempool_trace_vectors            # write the vectors (pinned image only)
python -m vibe.tools.oracle.mempool_trace_vectors --check    # regenerate and compare byte for byte
```

As above, the build ends with the `rewrite-timestamp` / `unpack` error after
naming the image. Two builds that recompiled the exporter gave the same ID.
The build used `DEPS_IMAGE=vibe-node/ledger-oracle-deps:11.2.4-m7010`, image ID
`sha256:3989755b0321da8c9115f2f9ec4d9fa3be1d61b1fe63786b504c568bf392a15a`
(its `cabal.project` and freeze file are the repository's; its
`ledger-oracle.cabal` predates later endpoint additions). A deps stage built
from today's Dockerfile differs in that layer, so the image ID differs too;
the exporter's answers do not depend on it, and `--check` is the test.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
|------|-----------------------------------------------|------------------------------------------|
| arm64 | `sha256:c68645a3a051fea2e2969a0e1f0656354041e7f0ce3891549efbcfd0d1f716c5` | `sha256:c1275feea3139ec9acb8a73ef3b923f2bd262ca9429a28ebad7140a93484d425` |

`vibe.tools.oracle.mempool_trace_vectors.PINNED_IMAGES` holds the same
values; `VIBE_MEMPOOL_TRACES_ALLOW_UNPINNED=1` allows `--check` against a
development build.

Commands: `run` reads one script per stdin line, `{"name", "max_tx_size",
"capacity_override", "timeouts_ms": null | [soft, hard, capacity], "steps"}`.
Steps: `add` (production `addTx`, under a one-hour simulated `timeout`, so a
tx that does not fit answers `"blocked"`), `try_add` (`testTryAddTx` with
`dt_ms`), `remove` (`removeTxsEvenIfValid`), `apply_to_ledger`
(`applyTxToLedger` on the mocked LedgerDB tip), `bump_tip`, `sync`
(`testSyncWithLedger`), `snapshot` (`getSnapshot`), `snapshot_for`
(`getSnapshotFor` the tip ticked to the slot after it plus an offset) and
`capacity` (`getCapacity`). Txs are `{"expiry": null | slot, "ins": [[txid,
ix]], "outs": [[addr, amount]]}`, built with `mkSimpleGenTx`. Each step
answers its result, every trace event in order and the LedgerDB tip; a
snapshot is every `MempoolSnapshot` field (txs with tickets and sizes,
`snapshotTxsAfter` and `snapshotLookupTx` for every ticket up to two past
the newest, `snapshotHasTx` for every tx named so far, size, slot, state
hash, point, `snapshotPartition` at eight block limits). Each script also
answers the `serialise` bytes of every tx it named. `--version` and
`version --json` print the library versions.

The vectors are `tests/conformance/vectors/mempool/traces.jsonl` (60
scripts, 2,365 steps: 12 named scripts for the branches, then 48 seeded
random walks) with `traces.meta.json` (image ID, versions, seed, SHA-256,
coverage of every result kind and trace event, the JSON form).
`tests/conformance/test_mempool_traces.py` (default CI, no Docker) replays
every step on vibe's mempool over the Python port of the mock ledger.

## Fetch-decision traces (m7.7.10)

The `fetch-decision-traces` image runs **Haskell's own Praos block-fetch
decision**: ouroboros-network 2.1.1.0's `fetchDecisions`
(`BlockFetch/Decision.hs:251-318`) and each of its exported stages, the
DeltaQ helpers (`calculatePeerFetchInFlightLimits`, `comparePeerGSV`,
`comparePeerGSV'`, the two response estimates), `hashWithSalt` and the
consensus fragment comparison (`compareAnchoredFragments`,
`preferAnchoredCandidate`, ouroboros-consensus 5.5.0.0). It reads decision
inputs as JSON lines and writes Haskell's answers. It is the acceptance
source for `network/blockfetch_decision.py`
(`tests/conformance/network/test_fetch_decision_vectors.py`).

Design:

- **Its own image.** `fetch-decision-traces/` has its own Dockerfile, cabal
  file and project file and builds `FROM` the cached
  `vibe-node/ledger-oracle-deps:11.2.4-m7010` image.
  `fetch-decision-traces.project` imports `cabal.project` and
  `cabal.project.freeze`, so the libraries are the ones cardano-node 11.2.4
  links. No other image changes.
- **Haskell's code, unchanged.** The exporter calls the library functions
  themselves. The build checks by SHA-256 the CHaP tarballs' copies of the
  sources whose behaviour the vectors record: `Decision.hs`, `DeltaQ.hs`,
  `ClientState.hs`, the network `DeltaQ.hs`, `Hashable.hs`,
  `ConsensusInterface.hs`, `AnchoredSeq.hs`, `AnchoredFragment.hs`, and the
  consensus `Util/AnchoredFragment.hs` and `ClientInterface.hs`. The hashes
  are `vibe.tools.oracle.fetch_decision_traces.HASKELL_SOURCES`, checked
  again against `vendor/` by the replay test. The build also prints
  hashable 1.5.1.0's `hashInt` and `Mix.hs`, the peer tiebreak's hash.
- **What the exporter adds.** `app/Main.hs` defines a test header (an `Int`
  hash, slot, block number, issuer, opcert number, VRF output and size) with
  `BlockProtocol = Praos StandardCrypto`. Its `tiebreakerView` builds a
  `PraosTiebreakerView` as the Shelley block does (the issuer is the
  Ed25519 key of a fixed seed, the VRF output `mkTestOutputVRF n`), and
  `projectChainOrderConfig` gives the VRF tiebreaker flavor of the case. Its `ChainComparison` repeats `readChainComparison`
  (`ClientInterface.hs:235-293`) with an empty Peras weight snapshot. A
  second comparison that calls every candidate plausible reaches
  `FetchDeclineChainIntersectionTooDeep`. GSVs are
  `ballisticGSV g s (degenerateDistribution v)`. The inputs are generated
  in Python, from fixed seeds (`generate_case`), and record the policy
  (requests, concurrency and salt) per case.

```bash
# from the repository root; reuses the cached deps image
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  -f infra/ledger-oracle/fetch-decision-traces/Dockerfile \
  --output type=image,name=vibe-node/fetch-decision-traces:11.2.4-m7710,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/fetch-decision-traces:11.2.4-m7710   # compare with the pin below
python -m vibe.tools.oracle.fetch_decision_traces            # write the vectors (pinned image only)
python -m vibe.tools.oracle.fetch_decision_traces --check    # regenerate and compare byte for byte
```

As above, the `rewrite-timestamp` / `unpack` error ends the build after the
image is named; compare the image ID. Three builds that each compiled the
exporter from scratch gave the same IDs.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
| --- | --- | --- |
| arm64 | `sha256:f6a484489275c02dca110300b435c7a761eb5b37963e0b0ac1fdcaf8b056144d` | `sha256:309021971da03fef700ab9853b53a4af8b3f40bdeb85f8abfa5b8c7f9b6625c6` |

The same IDs are `vibe.tools.oracle.fetch_decision_traces.PINNED_IMAGES`.
The vectors are `tests/conformance/vectors/network/fetch-decision/`:
600 mixed cases in four part files (`decisions_*.jsonl`) and 120
peer-order cases (`gsv-order_00.jsonl`: 6 to 12 peers whose G values lie
within 5% of each other, so that the order depends on GHC's `sortBy`),
each batch with a `.meta.json` (image ID, linked package versions, source
hashes, the generation rule, file hashes and the coverage of every decline
and stage).

## Genesis traces (M7.0.16)

The `genesis-traces` image runs **Haskell's own Genesis code and Genesis
tests** from the cardano-node 11.2.4 build plan (ouroboros-consensus
5.5.0.0, ouroboros-network 2.1.1.0, cardano-diffusion 1.4.1.0). It is the
evidence source for the Genesis libraries
(`docs/development/genesis-mode.md`; Elder's Q6 decision: one image for the
pure-function vectors, the peer-simulator scenarios and the configuration).
The vector formats are in `tests/conformance/vectors/genesis/README.md`.

**Status: built and pinned (amd64, classic store).** Two builds on the
devnet host (the second with `gt-build` uncached) gave the same image ID, and
Haskell's own Genesis, GSM and leaky-bucket tasty trees passed in the image
(43 tests). The IDs are under "Pinned build" below and in
`vibe.tools.oracle.genesis_traces.PINNED_IMAGES`.

Design:

- **Its own image.** `genesis-traces/` has its own Dockerfile, cabal file and
  project file. It builds `FROM` the cached
  `vibe-node/ledger-oracle-deps:11.2.4-m7010` image, like the fetch-decision
  and storage-model exporters. `genesis-traces.project` imports
  `cabal.project` and `cabal.project.freeze` and pins quickcheck-dynamic
  4.0.1, the one library the GSM test needs that the 11.2.4 freeze does not
  pin. No other image changes.
- **The release tarballs, fetched and checked by the build.** `cabal update`
  fetches only the package index, and the deps stage may build against a
  cache mount that already holds the store, so cabal need not have kept the
  ouroboros-consensus 5.5.0.0, ouroboros-network 2.1.1.0 and
  cardano-diffusion 1.4.1.0 tarballs. The `gt-build` stage reads each
  tarball's SHA-256 from CHaP's signed index (`01-index.tar`, verified by
  `cabal update`), requires it to equal the Dockerfile's pin, uses the
  tarball cabal kept or downloads it from CHaP, and checks its bytes. Any
  failure stops the build with a message naming the package.
- **Haskell's tests, compiled with five checked edits.** `vendor_upstream.sh`
  takes those unpacked tarballs and checks by SHA-256 the 51 test modules
  it copies (`upstream-copy.sha256`: the whole
  consensus-diffusion-test module set and the leaky bucket's
  `LeakyBucket/Tests.hs`) and the 20 library modules whose behaviour the
  vectors record (`upstream-check.sha256`). It then makes five export-list
  edits:
    - `GSM.hs` and `LeakyBucket/Tests.hs` export everything;
    - `DensityDisconnect.hs` drops its export list;
    - `Setup.hs` also exports `runGenesisTest`;
    - `TestSuite.hs` also exports `TestSuiteData (..)`.

  It checks every result against `upstream-edited.sha256`. The same source
  hashes are `vibe.tools.oracle.genesis_traces.haskell_sources()`, checked
  against `vendor/` by `packages/vibe-tools/tests/oracle/test_genesis_traces.py`,
  which also runs the script on `vendor/`. The build then runs the
  three upstream trees (Genesis, GSM, leaky bucket) with 10 base QuickCheck
  tests on replay seed 20261229.
- **What the exporter adds** (`app/GenesisTraces/*.hs`, each function citing
  its Haskell counterpart):
    - `config`: cardano-node's `FromJSON GenesisConfigFlags`
      (`Orphans.hs:49-59`), copied verbatim because cardano-node is not on
      CHaP, then POM.hs's `ConsensusMode` steps and `mkGenesisConfig`;
    - `leaky-bucket`: the bucket in IOSim, with the state after every
      action prefix and every `onEmpty` time;
    - `gsm`: the GSM in IOSim, driven by the GSM test's own `GsmView`,
      model, generator and `perform`;
    - `gdd`: `sharedCandidatePrefix` and `densityDisconnect`;
    - `outbound-state`: `readAssociationMode` and
      `outboundConnectionsState`;
    - `fetch-genesis`: `fetchDecisionsGenesisM` in IOSim, on the
      fetch-decision exporter's header type and case form, copied;
    - `peer-sim`: each Genesis `TestSuite` scenario through `runGenesisTest`,
      the test's own verdict (`holds`, `discarded` or `fails`; a draw the
      scenario's generator discards is recorded as discarded, as QuickCheck
      counts it), and the CSJ events of the run (the CSJ roles, the GDD's
      disconnections and the dynamo rotations are traced elsewhere and never
      reach the `StateView`'s trace);
    - `csj-governor` (M7.0.16c): scripts that drive the jumping governor
      at its hook level (`mkJumping`'s hooks, `registerClient`,
      `unregisterClient`, `rotateDynamo`), each call in the ChainSync
      client's transaction shape, over a handle collection in IOSim, with
      every peer's jumping state after each call;
    - `tasty`: the upstream trees.

```bash
# On the devnet host only (heavy): builds twice, the second time with gt-build
# uncached, and compares the image IDs.
infra/devnet/devnet-run --slot long --purpose 'M7.0.16 genesis-traces image build' \
    --duration 4h -- infra/ledger-oracle/scripts/build_genesis_traces.sh

# The build the script runs, from the repository root:
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  -f infra/ledger-oracle/genesis-traces/Dockerfile \
  --output type=image,name=vibe-node/genesis-traces:11.2.4-m7016c,rewrite-timestamp=true \
  infra/ledger-oracle
```

### Pinned build

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
|------|-----------------------------------------------|------------------------------------------|
| amd64 (M7.0.16c: + `csj-governor`; `vibe-node/genesis-traces:11.2.4-m7016c`) | none (built on the classic store only) | `sha256:4347594e611eb173bef7eab7868a96c8afccf4ca9937000db857d1c6841d722c` |
| Base `vibe-node/ledger-oracle-deps:11.2.4-m7010` (classic store) | `sha256:414a83719408ee94749e869bd8e2edb9ffd9ca98a10aca147c995b9e52423592` | |

The first build (M7.0.16, tagged `11.2.4-m7016`, `sha256:9aca8e80…`; the
full ID is `genesis_traces.FIRST_FREEZE_IMAGE`) lacks `csj-governor` and is no
longer pinned: the earlier families' metas name it as `data_unchanged_since`.
The M7.0.16c build above is tagged `11.2.4-m7016c`, so `11.2.4-m7016` still
names the first build wherever it is loaded.

The deps image the build ran on is not the
`sha256:3989755b…` that "Mempool traces" records: that is the expected case
(a deps stage built from today's Dockerfile differs in that layer;
`build_genesis_traces.sh` warns and does not fail). The genesis-traces
answers do not depend on it, and `--check` is the test.

`genesis-traces --version` of the pinned image:

```json
{"compiler":"ghc 9.6.7","exporter":"genesis-traces","linked":{"QuickCheck":"2.18.0.0","aeson":"2.2.5.1","base":"4.18.3.0","cardano-diffusion":"1.4.1.0","cardano-ledger-core":"1.23.0.0","io-classes":"1.8.0.1","io-sim":"1.8.0.1","ouroboros-consensus":"5.5.0.0","ouroboros-network":"2.1.1.0","quickcheck-dynamic":"4.0.1","random":"1.3.1","tasty":"1.5.4"}}
```

Then, to freeze the vectors:

1. Record the two IDs, the containerd manifest digest and the classic config
   digest, in `genesis_traces.PINNED_IMAGES` and in a table here.
2. Run `python -m vibe.tools.oracle.genesis_traces` (pinned image only) and
   then `--check` (regenerate and compare byte for byte).
3. In the consumer test, replace the `require_frozen` calls with direct
   reads.

Done 2026-12-30 for the first build (the classic config digest only; it has
no containerd manifest digest): run 1 wrote every family, run 2 (`--check`)
found every file and meta identical, and the consumer reads the files
directly. The vectors and the lane replays' results are in
`tests/conformance/vectors/genesis/README.md`.

The `csj-governor` subcommand (M7.0.16c) is not in that first build. The
M7.0.16c build in the table above adds it. It was built twice on the devnet
host on the same deps image with the same ID, and its own `tasty` run passed
(All 43 tests passed); its downloads are listed under "Downloads of the
M7.0.16c builds" above. That build re-froze every family
(`oracle_checks_devnet.sh` with `GT_FREEZE=1`). The earlier families' data
came out byte for byte the same (`genesis_traces.FIRST_FREEZE_FILES`; the
writer refuses a family whose data differs, and it refused none), so only
their metas changed (the new image, and the first one as
`data_unchanged_since`). `csj-governor.jsonl` (17 scripts) is new, and
`--check` found every family identical. `python -m
vibe.tools.oracle.genesis_traces --family csj-governor` writes that family
alone.

As for the other exporters, the containerd store may end a build with the
`rewrite-timestamp` / `unpack` error after the image is named. Compare the
image ID.

`build_genesis_traces.sh` prints the ID of the deps image it builds on and
warns, without failing, when that is not the ID recorded for
`vibe-node/ledger-oracle-deps:11.2.4-m7010` under "Mempool traces" above
(`sha256:3989755b…`). Record the deps ID next to the genesis-traces IDs.

Known limits:

- **Other stages still assume cabal kept the tarballs.** The first devnet
  build of this image failed because the deps stage's store came from the
  BuildKit cache mount, so `/root/.cabal/packages` held the indexes but none
  of the three tarballs. `gt-build` now fetches and checks
  the tarballs itself. The ledger oracle's `storage-traces-build` stage
  (`Dockerfile`, `CONSENSUS_TARBALL` at line 235) makes the same
  assumption, as do `consensus-traces-build` in the same file and the
  blockfetch-client, fetch-decision, mempool, peer-hash, tx-submission
  outbound and ChainDB state-machine (`storage-traces/chaindb-sm`)
  exporters, which read `CONSENSUS_TARBALL` / `NETWORK_TARBALL`
  straight from `/root/.cabal/packages` with no fallback (the
  `hfc-history-build`, `gen-header-build` and N2N server stages already
  fetch and check). They are unchanged here; a deps image built against a
  warm cache mount would make them fail the same way.

## Peer-hash traces (m7.7.12d)

The `peer-hash-traces` image writes **Haskell's hash and order of the
node's N2N peer type**, `ConnectionId SockAddr`: hashable 1.5.1.0's
`hashWithSalt` through ouroboros-network 2.1.1.0's generic
`Hashable (ConnectionId a)` instance and its `Hashable SockAddr` instance
(`framework/lib/Ouroboros/Network/Socket.hs:219-222`), the IPv4
`HostAddress` that network 3.2.9.0's `tupleToHostAddress` builds, and
`compare` of two addresses (the derived `Ord SockAddr`) and of two
connection ids (`Ord (ConnectionId addr)`: the remote address first). The
block-fetch decision's peer tiebreak hashes this type (`comparePeerGSV`)
and lists peers in its order. It is the acceptance source for
`network/connection_id.py`
(`tests/conformance/network/test_peer_hash_vectors.py`).

Design:

- **Its own image**, built `FROM` the cached
  `vibe-node/ledger-oracle-deps:11.2.4-m7010` image like the fetch-decision
  exporter, so no other image changes. `peer-hash-traces.project` imports
  `cabal.project` and `cabal.project.freeze`.
- **Haskell's code, unchanged.** `app/Main.hs` only reads JSON and calls
  `hashWithSalt` and `compare`. The build checks by SHA-256 the CHaP
  tarball's `ConnectionId.hs` and `Socket.hs` (the same hashes as
  `vendor/ouroboros-network`, checked again by the replay test) and
  hashable's `Class.hs` and `Generic/Instances.hs` and network's
  `Types.hsc`, fetched with `cabal get`
  (`vibe.tools.oracle.peer_hash_traces.HASKELL_SOURCES`, `HACKAGE_SOURCES`).
- **The host's byte order shows.** `HostAddress` is `ntohl` of the octets,
  so on a little-endian host (arm64, as in the image IDs below, and x86-64) the first
  octet is the low byte, and both the hash and the order of IPv4 peers
  follow that word. The vectors record it (`host_address`).
- **The inputs** are 400 seeded cases (`generate_case`): IPv4 addresses in
  `192.0.2.0/24`, IPv6 in `2001:db8::/32`, Unix socket names, edge ports
  and salts, and second connection ids that share the remote address, the
  local one, everything or nothing. Then 20 loopback cases
  (`loopback_cases`): IPv4 pairs in `127.0.0.0/8` that vary the second,
  third and fourth octets, chosen so that the `HostAddress` word and the
  octets order them oppositely. Only these tell Haskell's word order from
  octet order, since in `192.0.2.0/24` only the last octet varies.

```bash
# from the repository root; reuses the cached deps image
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  -f infra/ledger-oracle/peer-hash-traces/Dockerfile \
  --output type=image,name=vibe-node/peer-hash-traces:11.2.4-m77712d,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/peer-hash-traces:11.2.4-m77712d   # compare with the pin below
python -m vibe.tools.oracle.peer_hash_traces            # write the vectors (pinned image only)
python -m vibe.tools.oracle.peer_hash_traces --check    # regenerate and compare byte for byte
```

As above, the `rewrite-timestamp` / `unpack` error ends the build after the
image is named; compare the image ID. A second build with the exporter's
stages uncached (`--no-cache-filter ph-deps,ph-build`) gave the same IDs.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
| --- | --- | --- |
| arm64 | `sha256:a01172258467912a6d1a6d064498bbded2f3e25595e243b8d5858040ce8d9639` | `sha256:caa0dd7145271975cbb48887017a1d30d42ee92723c55f69067447294f6369ff` |

The same IDs are `vibe.tools.oracle.peer_hash_traces.PINNED_IMAGES`. The
vectors are `tests/conformance/vectors/network/peer-hash/connection_id.jsonl`
with its `.meta.json` (image ID, sources, generation rule, file hash and
coverage).

## N2N server traces (m7.7.7b, m7.7.7c)

The `n2n-server-traces` image runs **Haskell's own chain-sync and
block-fetch servers**: `immdb-server` (ouroboros-consensus-cardano
5.5.0.0, `app/immdb-server.hs` with `Cardano.Tools.ImmDBServer`) serves an
ImmutableDB with consensus's `chainSyncServerForFollower`
(`MiniProtocol/ChainSync/Server.hs:99-166`) over an ImmutableDB follower and
`blockFetchServer'` (`MiniProtocol/BlockFetch/Server.hs:72-147`) over
`ImmutableDB.stream`, with `cChainSyncCodecSerialised` and
`cBlockFetchCodecSerialised` from `defaultCodecs`. The image also carries
`db-synthesizer` and `db-immutaliser`, which build the fixture database. It
is the acceptance source for `network/chainsync_server.py`,
`network/chainsync_codec.py`, `network/blockfetch_server.py` and
`network/blockfetch/server_codec.py`
(`tests/conformance/network/test_chainsync_server_vectors.py`,
`test_blockfetch_server_vectors.py`).

Design:

- **Its own image.** `n2n-server-traces/` has its own Dockerfile, cabal
  file and project file and builds `FROM` the cached
  `vibe-node/ledger-oracle-deps:11.2.4-m7010` image.
  `n2n-server-traces.project` imports `cabal.project` and
  `cabal.project.freeze`; every library the three executables need is in
  the freeze, so no exception is needed. No other image changes.
- **Haskell's code, unchanged.** The three `app/` mains are compiled from
  the ouroboros-consensus 5.5.0.0 CHaP tarball (checked against the SHA-256
  in CHaP's signed index). The build checks by SHA-256 those mains and the
  library modules whose behaviour the vectors record: `ImmDBServer`'s
  `MiniProtocols.hs` and `Diffusion.hs`, consensus's ChainSync and
  BlockFetch `Server.hs`, and network's ChainSync and BlockFetch `Codec.hs`
  and `Server.hs` (ouroboros-network 2.1.1.0). Each hash equals the
  vendored file's; the replay tests check them against `vendor/` again.
- **The fixture.** `db-synthesizer` over the vendored tools-test
  configuration (`test/tools-test/disk/config`: every era at epoch 0, so
  Conway blocks, forged with the test credentials `bulk-creds-k2.json`) to
  slot 21800, then `db-immutaliser`: 1125 blocks, tip slot 21765, the last
  eight in chunk 1. Two runs gave the same bytes. The six files are
  `tests/conformance/vectors/network/n2n-servers/immutable/`; no real keys
  and no network data.
- **The capture.** `immdb-server` listens on 127.0.0.1 only, so
  `n2n-server-traces/capture.sh capture` starts it (over the fixture and
  over an empty database) and runs the stdlib-only
  `tests/conformance/network_oracle/capture_n2n_servers.py` with the image's
  python3 in the same container. The script walks the chain once, then runs
  each chain-sync and block-fetch script on its own connection and records
  every server message. `immdb-server` stops the whole mux when any
  mini-protocol ends and never closes the socket (`simpleMuxCallback`,
  `Socket.hs:558-561`; `Server/Simple.hs:129-155`), so how a connection
  ended is read from a keep-alive probe and the server's
  `ConnectionHandlerException` trace: `running`, `ended` or `failed`, with
  cborg's offset and message for a decoder failure.

```bash
# from the repository root; reuses the cached deps image
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  -f infra/ledger-oracle/n2n-server-traces/Dockerfile \
  --output type=image,name=vibe-node/n2n-server-traces:11.2.4-m777b,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/n2n-server-traces:11.2.4-m777b   # compare with the pin below
infra/ledger-oracle/n2n-server-traces/capture.sh check     # re-synthesize, compare with the committed fixture
infra/ledger-oracle/n2n-server-traces/capture.sh capture   # write .../n2n-servers/traces.json
```

As above, the `rewrite-timestamp` / `unpack` error ends the build after the
image is named; compare the image ID.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
| --- | --- | --- |
| arm64 | `sha256:d0de8458c6aecf9ded99bf8ce63a03c44049ec5b3e6f5278cf6ecdba5a596b96` | `sha256:9fa86d7ee2b76f6737ffda0845cf52c31d842f7572037b81639dc6ec1f29d786` |

The same IDs, the linked package versions, the source hashes, the
configuration and fixture hashes and the hash of `traces.json` are
`tests/conformance/vectors/network/n2n-servers/traces.meta.json`.

## Block-fetch client traces (m7.7.9b)

The `blockfetch-client-traces` image runs **Haskell's own block-fetch
client and the checks it calls**: ouroboros-network 2.1.1.0's
`blockFetchClient` (`BlockFetch/Client.hs:72-296`) with
`addNewFetchRequest` and the `ClientState` actions, and ouroboros-consensus
5.5.0.0's `blockMatchesHeader` (the hard fork combinator's,
`HardFork/Combinator/Block.hs:62-71`) and `estimateBlockSize`. It reads
cases as JSON lines and writes what Haskell does. It is the acceptance
source for `network/blockfetch_client.py` and the block-fetch half of
`consensus/miniprotocol/blockfetch/client_interface.py`
(`tests/conformance/network/test_blockfetch_client_vectors.py`).

Design:

- **Its own image.** `blockfetch-client-traces/` has its own Dockerfile,
  cabal file and project file and builds `FROM` the cached
  `vibe-node/ledger-oracle-deps:11.2.4-m7010` image (io-sim 1.8.0.1 and
  typed-protocols 1.2.2.0 are in its store). The project file imports
  `cabal.project` and `cabal.project.freeze`. No other image changes.
- **Haskell's code, unchanged.** The build checks by SHA-256 the CHaP
  tarballs' copies of `Client.hs`, `ClientState.hs`, `BlockFetch/DeltaQ.hs`,
  `TMergeVar.hs`, `ControlMessage.hs`, the combinator's `Block.hs` and
  `Serialisation/Common.hs`, `ClientInterface.hs`, and Shelley's
  `Ledger/Block.hs` and `Node/Serialisation.hs`. The hashes are
  `vibe.tools.oracle.blockfetch_client_traces.HASKELL_SOURCES`, checked again
  against `vendor/` by the replay test.
- **`client` mode.** `app/Main.hs` defines a header (`Int` hash, slot,
  block number, size, and the body it names) and a block (a header and a
  body); its `blockMatchesHeader` compares the bodies, as Shelley's compares
  the body hash. A scripted server (typed-protocols `Server`) answers each
  `MsgRequestRange` with the case's next reply. The client runs in io-sim,
  joined by `connectPipelined []`. Requests are posted with
  `addNewFetchRequest`, before the start or from the tracer after a given
  receiver event; the control message turns to `Terminate` once the last
  request is acknowledged. Every `TraceFetchClientState` event is written
  with the state it carries, then every `addFetchedBlock` call, the outcome
  (`done` or the `BlockFetchProtocolFailure` constructor) and the final
  state.
- **`golden` mode.** Each case is an N2N header and block
  (`CardanoNodeToNodeVersion2`). The exporter decodes both with
  `decodeNodeToNode` and forces, one at a time, `blockPoint` of each,
  `blockMatchesHeader` and `estimateBlockSize`, reporting a value or the
  exception (and whether it is an `ErrorCall`), so a value that is bottom is
  reported where it throws.

```bash
# from the repository root; reuses the cached deps image
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  -f infra/ledger-oracle/blockfetch-client-traces/Dockerfile \
  --output type=image,name=vibe-node/blockfetch-client-traces:11.2.4-m779b,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/blockfetch-client-traces:11.2.4-m779b   # compare with the pin below
python -m vibe.tools.oracle.blockfetch_client_traces            # write the vectors (pinned image only)
python -m vibe.tools.oracle.blockfetch_client_traces --check    # regenerate and compare byte for byte
```

As above, the `rewrite-timestamp` / `unpack` error ends the build after the
image is named; compare the image ID. Two builds that each compiled the
exporter from scratch gave the same IDs.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
| --- | --- | --- |
| arm64 | `sha256:34542e0af22804f809d61d417fe5aabf0b6129173e89ff839bcbae956731ce02` | `sha256:11291b116dca27d8f008016dd6038da3191866d9a370db6fd0014ed5b1904f29` |

The same IDs are `vibe.tools.oracle.blockfetch_client_traces.PINNED_IMAGES`.
The vectors are `tests/conformance/vectors/network/blockfetch-client/`:
`client.jsonl` (323 runs: one scenario per receive branch and status
transition, then 300 seeded random ones), `golden.jsonl` (114 pairs: the
vendored goldens, every cross-era pair, and preview ImmutableDB fixture pairs
with the next block, the next block's body, and IsValid lists made
`[1, 0]` and `[0, 0]`; the bytes are kept by hash and rebuilt by
`golden_cases()`), and `blockfetch-client.meta.json` (image ID, linked
package versions, source hashes, file hashes and the coverage).

## Tx-submission outbound traces (m7.7.11a)

The `txsubmission-outbound-traces` image runs **Haskell's own
tx-submission outbound side**: ouroboros-network 2.1.1.0's
`txSubmissionOutbound` (`TxSubmission/Outbound.hs:85-255`) over
`Mempool.Simple.getReader fst snd` (`TxSubmission/Mempool/Simple.hs:89-125`),
with the control message in a `TVar` read as `ControlMessageSTM`, under
io-sim's `runSim`. It reads scripted request sequences as JSON lines and
writes every answer. It is the acceptance source for
`network/txsubmission/outbound.py`
(`tests/conformance/network/test_txsubmission_outbound_vectors.py`).

Design:

- **Its own image.** `txsubmission-outbound-traces/` has its own
  Dockerfile, cabal file and project file and builds `FROM` the cached
  `vibe-node/ledger-oracle-deps:11.2.4-m7010` image (ouroboros-network
  2.1.1.0 and io-sim 1.8.0.1 are in its store). The project file imports
  `cabal.project` and `cabal.project.freeze`. No other image changes.
- **Haskell's code, unchanged.** The build checks by SHA-256 the CHaP
  tarball's copies of `Outbound.hs`, `Mempool/Simple.hs`, `Mempool/Reader.hs`,
  `ControlMessage.hs`, `TxSubmission2/Client.hs` and `TxSubmission2/Type.hs`
  (the `Quiet` `show` of `NumTxIdsToReq`/`NumTxIdsToAck` in the error
  text). The hashes are
  `vibe.tools.oracle.txsubmission_outbound_traces.HASKELL_SOURCES`, checked
  again against `vendor/` by the replay test. They equal the vendored pin
  f4bf3dd0.
- **What the exporter adds.** `app/Main.hs` drives the client through its
  `ClientStIdle` record, as the library's own test `runRequests` does
  (`Test/Ouroboros/Network/TxSubmission/Outbound.hs:136-170`). A tx is
  `(Int, SizeInBytes)`. Mempool changes between requests (`add`, `remove`,
  `readd` as the test's `reAddAnnounced`, `terminate`) are single
  transactions on the mempool's or the control message's `TVar`. A blocking
  request may carry `then` changes, which a thread forked before it applies
  in one transaction after `threadDelay 1`. They wake a waiting request, and
  the output records whether simulated time passed before the answer
  (`waited`). An error is written with its constructor, `show` and
  `displayException`, and ends the case.

```bash
# from the repository root; reuses the cached deps image
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  -f infra/ledger-oracle/txsubmission-outbound-traces/Dockerfile \
  --output type=image,name=vibe-node/txsubmission-outbound-traces:11.2.4-m7711a,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/txsubmission-outbound-traces:11.2.4-m7711a   # compare with the pin below
python -m vibe.tools.oracle.txsubmission_outbound_traces            # write the vectors (pinned image only)
python -m vibe.tools.oracle.txsubmission_outbound_traces --check    # regenerate and compare byte for byte
```

As above, the `rewrite-timestamp` / `unpack` error ends the build after the
image is named; compare the image ID. Two builds that each compiled the
exporter from scratch gave the same IDs.

| Arch | Image ID (containerd store: manifest digest) | Image ID (classic store: config digest) |
| --- | --- | --- |
| arm64 | `sha256:6bff9f64784df5a317b63585a76d0b213ab3873e2db9833e33cc8820458c676d` | `sha256:7a9565a93963423abf71e8cc5e1e5809731d12915c12c3375a110917f4c4202b` |

The same IDs are `vibe.tools.oracle.txsubmission_outbound_traces.PINNED_IMAGES`.
The vectors are `tests/conformance/vectors/network/txsubmission-outbound/`:
`cases.jsonl` (643 cases: 43 hand-written, one for each check and branch of
`recvMsgRequestTxIds` and `recvMsgRequestTxs`, then 600 seeded ones) and
`meta.json` (image ID, linked package versions, source hashes, the
generation rule, the file hash and the coverage of every error, `MsgDone`,
woken waits and omitted removed transactions).

## Header generator (gen-header, m7.0.10c)

Module 3.9 (Praos header validation) is checked against headers that
**Haskell's own generator** made and **Haskell's own validator** judged. The
runtime image carries ouroboros-consensus 5.5.0.0's `executable gen-header`
(`ouroboros-consensus.cabal:2216-2232`) as `/usr/local/bin/gen-header`, next
to `ledger-oracle`; run it with `--entrypoint gen-header`. Paths below are
under `vendor/ouroboros-consensus` at `88ae3dbc`.

- **Same build plan.** `gen-header.project` imports `cabal.project` and
  `cabal.project.freeze`. gen-header's dependencies (`base`,
  `cardano-crypto-class`, `optparse-applicative`,
  `ouroboros-consensus:unstable-cardano-tools`, `with-utf8`; cabal
  `:2220-2225`) are all in the 11.2.4 freeze file: optparse-applicative
  0.19.0.0 and with-utf8 1.1.0.0 are the only packages the oracle did not
  already link. No package outside cardano-node 11.2.4's plan is added.
- **Haskell's code, unchanged.** Two stages start from `deps`:
  `gen-header-deps` builds the two extra packages, and `gen-header-build`
  takes `ouroboros-consensus-cardano/app/gen-header.hs` and
  `app/GenHeader/Parsers.hs` from the `ouroboros-consensus-5.5.0.0` tarball.
  As for hfc-history, the tarball is fetched from CHaP when cabal did not keep
  it, and checked against CHaP's signed index and the pin `d0cfbdb5…`. The
  stage checks the two files' SHA-256, and those of the library modules whose
  code answers: `Cardano/Tools/Headers.hs`, the Praos header generators
  (`unstable-protocol-testlib/.../Praos/Header.hs`) and `Protocol/Praos.hs`.
  It then compiles the two files with Haskell's `common-exe` options. The only
  file of ours is `gen-header/app/Paths_ouroboros_consensus.hs`. It stands in
  for the module cabal generates inside the ouroboros-consensus package: the
  wrapper package is named `gen-header`, so cabal generates
  `Paths_gen_header` instead. It gives the same `version`, from cabal's
  `VERSION_ouroboros_consensus` macro. `gen-header --help` prints `version:
  5.5.0.0`, and the build fails otherwise.
  `/usr/local/share/gen-header/versions.json` records the compiler and the
  versions the plan resolved for ouroboros-consensus, cardano-protocol(-tpraos),
  cardano-ledger-core/-binary, cardano-crypto-class/-praos, QuickCheck,
  optparse-applicative and with-utf8. The client checks them.
- **Commands.** `generate --count N` prints `generateSamples N`
  (`Praos/Header.hs:127-128`): one `genContext` (`:408-420`) and `N`
  `genMutatedHeader` pairs (`:150-154`), as a JSON array of `[context,
  {"header": hex, "mutation": name}]`. `validate` reads such an array on
  stdin and prints `show` of each `ValidationResult`
  (`Cardano/Tools/Headers.hs:70-86`): `Valid m`, or `Invalid m "message"`.
  Validation is `doValidateKESSignature` then `doValidateVRFSignature`
  (`Protocol/Praos.hs:576-668`). The pool distribution gives the context's
  cold key all the stake and the context's VRF key (`Headers.hs:97-112`).
  `Valid m` means the header validated (`NoMutation`), or failed with the
  error `expectedError m` requires (`Praos/Header.hs:240-260`).
  `MutateKESKey` expects `InvalidKesSignatureOCERT`, `MutateColdKey`
  `InvalidSignatureOCERT`, `MutateKESPeriod` `KESBeforeStartOCERT`,
  `MutateKESPeriodBefore` `KESAfterEndOCERT`, `MutateCounterOver1`
  `CounterOverIncrementedOCERT` and `MutateCounterUnder`
  `CounterTooSmallOCERT`.
- **What Haskell does not expose.** gen-header has no seed option and no
  mutation option (`GenHeader/Parsers.hs:59-74`: only `--count`). QuickCheck's
  `generate` draws a fresh seed on every call. `genMutation`
  (`Praos/Header.hs:262-279`) picks each header's mutation, with weight 4 for
  `NoMutation` and 1 for each of the others. It draws `MutateCounterOver1`
  only when the certificate counter is above 10. QuickCheck's size is the
  count, and at a count of 100 or more `arbitrary :: Word64` spans the whole
  range. With smaller counts, slots and block numbers are small.

### Seeded exporter (`gen-header-seeded`, ours)

Without a seed, frozen vectors could only be re-validated, never
regenerated. So the image also carries `/usr/local/bin/gen-header-seeded`,
built from **our** `gen-header/seeded/Main.hs` (the second executable of
`gen-header/gen-header.cabal`, Elder's decision of 2026-12-23). It calls
Haskell's generator and adds no generator logic of its own:

- Haskell's `generate --count N` prints `generateSamples N`, and
  `generateSamples n = generate (resize n genSample)`
  (`Praos/Header.hs:127-128`). QuickCheck 2.18.0.0 (the freeze's version)
  defines `generate (MkGen g) = do r <- newQCGen; return (g r 30)`
  (`src/Test/QuickCheck/Gen.hs:233-239`, "The size passed to the generator
  is always 30").
- `gen-header-seeded --seed S --count N` evaluates `unGen (resize N
  genSample) (mkQCGen S) 30`. `unGen` is the field of `newtype Gen`
  (`Gen.hs:66-69`). `mkQCGen n = QCGen (mkSMGen (fromIntegral n))`
  (`src/Test/QuickCheck/Random.hs:86-91`) makes a splitmix seed. `resize`
  replaces the size, as in `generateSamples` (`Gen.hs:144-146`). This is
  `generate` with `newQCGen` replaced by `mkQCGen S`.
- It prints the `Sample` exactly as `run` does (`LBS.putStr $ Json.encode
  sample <> "\n"`, `Cardano/Tools/Headers.hs:67-69`), with Haskell's own
  `ToJSON` instances. So Haskell's unchanged `gen-header validate` reads and
  judges it.
- Its dependencies are all in the 11.2.4 freeze file: `aeson`, `bytestring`,
  `QuickCheck` and `ouroboros-consensus:unstable-protocol-testlib` are
  already in the oracle's plan, and the rest are gen-header's. The seed's
  meaning is fixed by those versions (QuickCheck 2.18.0.0, splitmix 0.1.3.2,
  random 1.3.1).
- Both executables build with Haskell's `common-exe` options on top of
  `common-lib`'s ten warnings (`ouroboros-consensus.cabal:87-92`, `:48-61`),
  `-Wunused-packages` included. Both compile without warnings.

The `gen-header-build` stage checks that the same seed prints the same bytes,
that another seed prints other bytes, and that `validate` calls all 12
samples of seed 1 `Valid`. The runtime stage validates seed 0.

```bash
# the pinned build (the "Build (reproducible)" command, with this module's tags)
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --output type=image,name=vibe-node/ledger-oracle:11.2.4-m7010c,rewrite-timestamp=true \
  infra/ledger-oracle
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --no-cache-filter build,gen-header-deps,gen-header-build,runtime \
  --output type=image,name=vibe-node/ledger-oracle:11.2.4-m7010c-b,rewrite-timestamp=true \
  infra/ledger-oracle
docker image inspect --format '{{.Id}}' vibe-node/ledger-oracle:11.2.4-m7010c   # sha256:df7a7c36…, both tags
docker run --rm --entrypoint gen-header vibe-node/ledger-oracle:11.2.4-m7010c generate --count 100 \
  | docker run --rm -i --entrypoint gen-header vibe-node/ledger-oracle:11.2.4-m7010c validate
docker run --rm --entrypoint gen-header-seeded vibe-node/ledger-oracle:11.2.4-m7010c --seed 1 --count 100 \
  | docker run --rm -i --entrypoint gen-header vibe-node/ledger-oracle:11.2.4-m7010c validate
```

### Python client and vectors

From Python, `vibe.tools.oracle.genheader.GenHeader` runs the image by the ID
`require_pinned` checked. Its `generate`, `generate_seeded`, `validate` and
`version` parse the output strictly. Any of these raises `GenHeaderError`:

- an unknown or missing JSON field, or a duplicate key;
- an unknown `Mutation` constructor;
- upper-case or odd-length hex, or a key of the wrong size;
- an `activeSlotCoeff` that is not a decimal number in (0, 1];
- a `validate` line that is neither form, or that is for another mutation
  than the sample sent;
- a line count that differs from the sample count;
- a seed outside 0 to 2^63 - 1 (`mkQCGen` takes a 64-bit `Int`).

The client writes a sample back as Haskell's JSON byte for byte. That
includes aeson's exponent form for an `activeSlotCoeff` below 0.1 (`3/100`
is `3.0e-2`, not `0.03`; `formatScientific Generic`), which the review of
this module caught and pinned with the dev build's text for all 100 values.
The seeded exporter's output parses exactly as `generate`'s does (a recorded
fixture of each, and a live test on both).

`vibe.tools.oracle.genheader_vectors` builds module 3.9's vectors:

1. It runs batch `b` as `gen-header-seeded --seed (base_seed + b) --count
   100` (`base_seed` 0), then Haskell's `validate` on it, until every
   mutation has 1,000 samples that Haskell calls `Valid`. Every batch's
   parsed samples must re-encode to exactly the bytes `gen-header-seeded`
   printed, so what `validate` reads and the files hold is Haskell's draw,
   not a lossy copy that `--check` would only compare with itself.
2. It keeps the first 1,000 of each, in generation order, with the expected
   `PraosValidationErr` constructor.
3. It keeps every `Invalid` sample too, with Haskell's message.

It writes `contexts.jsonl` (one context per batch, without `ocertCounters`),
`samples.jsonl.gz` and `invalid.jsonl`, each with a `.meta.json`. The
samples are gzipped reproducibly: level 9, mtime 0 and no file name, so the
header is always `1f8b 0800 00000000 02ff` and the same content gives the
same `.gz` bytes. Every meta records the seed of each batch
(`generation.seeds`), the SHA-256 of `seeded/Main.hs`, and the SHA-256 and
size of the content. The samples meta also records them for the `.gz` bytes.

- `--run` refuses an unpinned image, before it generates anything.
- `--check` regenerates every batch from its recorded seed and re-runs
  `validate` on it. The three files and the `.gz` must come out byte for
  byte, with the same generation counts. It then re-runs `validate` on the
  frozen samples as read back from the files and requires identical
  verdicts. It also holds every row to what `--run` writes (exact fields,
  lowercase hex, a known batch, and `expected_error` equal to
  `expectedError`'s constructor for the row's mutation), so an edited row
  fails even when its meta's hashes are rewritten too.
- `--preview DIR` is for dev builds, with
  `VIBE_LEDGER_ORACLE_ALLOW_UNPINNED=1`. It writes to a scratch directory
  outside the repository's `tests/` and `packages/`.

`validate` checks only that the expected `PraosValidationErr` **constructor**
matched (`expectedError`, `Praos/Header.hs:240-260`). The error's fields are
not compared, so module 3.9 compares constructors only from these vectors.
Elder accepted this on 2026-12-23. It is recorded in
`docs/specs/gap-analysis.md`.

**Frozen vectors (m7.0.10c, pinned).** `tests/conformance/vectors/consensus/gen-header/`
was written by `--run --image vibe-node/ledger-oracle:11.2.4-m7010c` (the
pinned `sha256:df7a7c36…`), which each meta records:

| File | Rows | Bytes | SHA-256 |
|---|---|---|---|
| `contexts.jsonl` | 104 (seeds 0 to 103) | 178,018 | `d32120dfe9d07d1cb9f8eb97512fe90ea9c1544c70087a3989febf8c97139c76` |
| `samples.jsonl.gz` | 7,000 (1,000 per `Mutation`) | 3,755,069 | `46fdea831059c611090c5712e1cb97cf6954d919444d3a6f14f46e7d84b00c7d` |
| (its content) | | 13,659,250 | `f52c0a9d3f8d69518ddfcab81d9a1bbbe38be022019044736440da650906165f` |
| `invalid.jsonl` | 0 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` |

The 104 batches drew 10,400 headers. Haskell's `validate` called every one
`Valid`: all 4,111 `NoMutation` headers were accepted, and every mutated
header was rejected with `expectedError`'s constructor (MutateKESKey 1,023,
MutateColdKey 1,025, MutateKESPeriod 1,095, MutateKESPeriodBefore 1,033,
MutateCounterOver1 1,108, MutateCounterUnder 1,005). The data files are
byte-identical to the dev build's `--preview` run; only the metas' image
fields differ. `--check --image vibe-node/ledger-oracle:11.2.4-m7010c-b`
regenerated all 104 batches from their seeds: the three files and the `.gz`
came out byte-identical, and re-validating the 7,000 frozen samples gave
identical verdicts (4 min 33 s).

`tests/conformance/consensus/test_genheader_vectors.py` reads them offline (no
Docker, no Haskell): every file against its meta (the content's and the
`.gz`'s SHA-256 and size, and the `.gz` equal to `gzip_bytes` of the
content), the m7.0.10c pin, the seeds, batch size and per-mutation count,
the seeded exporter's SHA-256, a strict parse of every row, the recomputed
coverage, and Haskell's `Valid` verdict with `expectedError`'s constructor on
every row. vibe's side is `test_vibe_validates_the_headers_like_haskell`: it
runs `Headers.hs`'s `validate` with vibe's code (the same all-stake pool
distribution, `do_validate_kes_signature` then `do_validate_vrf_signature`
on `validate_view(mk_shelley_header(decode_header(...)))`) and requires
Haskell's verdict on every header. Those functions are stubs, so the test is
a strict xfail (CPH-1, owner `m7.3.9-praos-header-checks`,
`tests/conformance/divergences/consensus.toml`). It calls the checks
directly; nothing here changes what the node accepts. vibe's pool keys
already match: the VRF key hash vibe derives from every context is the
`vrfVKeyHash` Haskell printed. vibe's header decoder (m7.1.5) already reads
every header too (`test_vibe_decodes_every_header_like_haskell`): it
memoizes exactly the frozen bytes, the issuer and VRF keys hash to the
context's, and the canonical re-encoding of the body (the KES message) is
the body's own bytes. `mk_shelley_header` landed with m7.3.8a and the two
checks with m7.3.9a, so the strict xfail now stops only at `validate_view`
(m7.3.5). `test_praos_checks_give_haskells_verdicts` runs the same
comparison through a test-side `protocolHeaderView` and passes on all 7,000.

**Haskell's errors with their fields (m7.3.9a, pinned).** `Valid m` names
only the constructor, and no mutation reaches the VRF checks.
`vibe.tools.oracle.genheader_crafted` asks the same `gen-header validate`
for the rest: it labels every sample `NoMutation`, so a rejection is printed
as `Invalid NoMutation "<show err>"` (Headers.hs:85), the error with all its
fields. Its samples are built deterministically from the frozen ones
(`EDITS`): the 6,000 mutated samples relabelled, and each of the 1,000
`NoMutation` samples with one edit to its context (another cold key, with
the counter following it or not; no counters; another VRF key; another
nonce; `activeSlotCoeff` 1/100 and 1; `maxKESEvo` 0 and `2^64 - c0`, which
wraps `c0 + maxKESEvo` to 0 as a `Word`; `slotsPerKESPeriod` 1, `2^64 - 1`
and one less, with `maxKESEvo` widened, for a KES evolution far from 0) or
to its header bytes (the first byte of the leaf Ed25519 signature, the last
byte of the KES signature, the first byte of the opcert signature), or
re-issued under a new opcert with counter `2^64 - 1`, signed by the
context's cold key and a fresh KES key, with the last counter seen `2^64 - 1`
(`m + 1` wraps to 0 as a `Word64`: `CounterOverIncrementedOCERT`) or one
less (accepted).
`--run --image vibe-node/ledger-oracle:11.2.4-m7010c` wrote
`tests/conformance/vectors/consensus/gen-header-crafted/verdicts.jsonl.gz`
(23,000 rows; content 6,177,791 bytes, SHA-256
`1639c33fa947ace0bdcbffde18b679749edc3112fb0c9dded0d70aac9c7f3164`; `.gz`
1,569,466 bytes, SHA-256
`d77f1d3db711362eb0ccb58a15ca4cdf50e6c5d3c3a7e7cd13c6dc5a295e3ada`) and
its meta, whose `coverage` gives Haskell's tally per edit. Each row records
the SHA-256 of the exact JSON `validate` read. `--check` rebuilds every
sample, re-validates, and requires the file byte for byte (it did, 47 s).
`test_praos_checks_give_haskells_errors_field_for_field` rebuilds each
sample, checks its SHA-256, runs vibe's checks, and requires Haskell's
`show` of the error, rendered from vibe's error value, on every row.

## Python client

`packages/vibe-tools/src/vibe/tools/oracle/ledger.py`
(`SubprocessLedgerOracle`) starts `docker run -i … serve` and implements
`LedgerOracle.decode`, `load_snapshot`, `tick`, `apply_tx` and `digests` from
the oracle contract (`vibe.tools.oracle.types`), plus `encode`,
`encode_primitive` and `update_cost_models`, and for the e7 ops `block_txids`/`block_txids_detailed`,
`digests_ext`, `apply_block_detailed(..., ext_digest=True)` and
`scripts_needed`/`scripts_needed_detailed` (`ScriptsNeededAnswer`, `ScriptNeeded`), and for the e8
LoE sessions `chaindb_open(..., loe=True)`, `chaindb_set_loe`, `chaindb_trigger_reprocess` and
`chaindb_restart`. It refuses an image that is not pinned and runs the
checked ID (above); its `image_id` is what the vector generators record. Override the image with
`VIBE_LEDGER_ORACLE_IMAGE`.

Both pipes are buffered (`bufsize=-1`, m7.0.11c): an answer is read in
pipe-sized chunks. The client used `bufsize=0` before, whose `readline()`
makes one system call per byte (measured: a 4 MB answer line took 1.47 s that
way and 0.017 s buffered), so a preview `nes_cbor` of over a gigabyte of hex
was out of reach (M7.0.11c's preview re-freeze then read 51 preview
`nes_cbor` answers through it on the devnet host, `preview_replay_devnet.sh`).
The change touches no request or answer: the frozen devnet
replays (`replay_vectors --check` of `devnet-replay` and `tx-chain-replay`
with e5), `block_vectors --check` (both chains, e5) and `chaindb_vectors
--check` (e6) agree through it.

Answers are matched to requests by `id`. A request interrupted between its
write and its answer (a pytest-timeout, a KeyboardInterrupt) leaves its answer,
or half a line, in a pipe; the next request resynchronises instead of failing
"out-of-order answer": it ends a half-written request line, then drops lines
with a null or smaller `id` until its own answer. The process is kept, because
it holds `load_snapshot`/`tick` state. An answer with a larger `id`, or a
stray line when no request was interrupted, is still an error.

## Scope

This image serves the decode endpoints of m7.0.8, the `decode_primitive`
and ledger-state endpoints of m7.0.10, the N2C decode kinds and the
encoders of m7.0.10b, `encode_primitive` and the Coders decoders of
m7.1.3, the leader endpoints of m7.3.6 (below), Haskell's own
`gen-header` executable with our seeded exporter (m7.0.10c), and the
`plutus.*` ledger-API endpoints of m7.5.7 (below). `apply_block`
(m7.0.11) and the remaining extras of m7.0.10b extend this same program; the
storage-model traces are
the separate `storage-traces` image (above);
a consumer module may add an endpoint here in its own PR. Snapshots are the
v1 in-memory format; LSM snapshots go through `snapshot-converter` first.

## Leader endpoints (m7.3.6)

`LedgerOracle.Leader` answers the Praos leader lottery with the 11.2.4
libraries themselves. Rationals are `[numerator, denominator]`; naturals and
raw `FixedPoint` values (the `Integer` inside `MkFixed`, value × 10^34) are
JSON integers.

```json
{"op": "leader_value", "cert_nat": 0, "cert_nat_max": 115792089237316195423570985008687907853269984665640564039457584007913129639936, "sigma": [1, 2], "f": [1, 20]}
{"ok": true, "leader": true, "f_is_one": false, "active_slot_log": -512932943875505334261962382072846, "recip_q": 10000000000000000000000000000000000, "x": 256466471937752667130981191036423, "taylor": {"result": "BELOW", "approx": 10256466471937752667130981191036423, "iterations": 1}}
```

* `leader` is `checkLeaderNatValue (assertBoundedNatural cert_nat_max cert_nat)
  sigma (mkActiveSlotCoeff f)` (cardano-protocol 0.2.0.3,
  `Cardano/Protocol/TPraos/BlockHeader.hs:377-406`). `f` must be a
  `PositiveUnitInterval`.
* `active_slot_log`, `recip_q`, `x` and `taylor` (`taylorExpCmp 3 recip_q x`:
  `ABOVE`/`BELOW`/`MaxReached`, the sum and the iteration count) are the
  function's `where` clause, rebuilt with the same library functions, so a
  disagreement can be traced to one step.

`check_is_leader` takes `vrf_sign_key` (the 64-byte raw `PraosVRF` key),
`cold_vk` (32 bytes), `slot`, `epoch_nonce` (32-byte hex or `null` for
`NeutralNonce`), `f`, `pool_distr` (`[[pool key hash, [n, d], vrf key hash],
...]`) and `total_active_stake`, and runs the `ConsensusProtocol` method
`checkIsLeader` (ouroboros-consensus 5.5.0.0, `Protocol/Praos.hs:408-430`).
The config and ticked state carry exactly those values; their other fields
are ones `checkIsLeader` does not read. The answer has `is_leader`,
`is_leader_vrf_res` (`[output, proof]` or `null`), `input_vrf`
(`mkInputVRF`), `vrf_output` and `vrf_proof` (`evalCertified`),
`leader_value` (`vrfLeaderValue`) and `cold_key_hash`.

`python -m vibe.tools.oracle.leader_vectors` freezes 12,000 `leader_value`
and 600 `check_is_leader` answers under
`packages/vibe-cardano/tests/consensus/protocol/golden/`;
`--check` compares a live run with them.

## Envelope endpoints (m7.3.8b)

First built in the e3 image ("Pinned image").
`tests/conformance/consensus/test_envelope_oracle.py` asks it live (marker
`oracle`) and skips where the image or Docker is absent.

`LedgerOracle.Envelope` answers the two Praos header checks of plan module
3.8b with the 11.2.4 libraries. Both decode `header` (hex) as the node does,
`decodeFullAnnotator` at `header_version` (default 9, Conway's
`eraProtVerLow`); a header that does not decode is an error object, not a
verdict.

```json
{"op": "envelope_checks", "header": "828a…", "max_major_pv": 11, "ledger_protocol_version": [12, 0], "max_header_size": 1100, "max_body_size": 65536}
{"ok": true, "accepted": false, "error": {"constructor": "ObsoleteNode", "fields": [12, 11]}, "show": "ObsoleteNode …"}
{"op": "verify_header_integrity", "header": "828a…", "slots_per_kes_period": 129600}
{"ok": true, "valid": true}
```

* `envelope_checks` runs the class method `envelopeChecks` of
  `ProtocolHeaderSupportsEnvelope (Praos StandardCrypto)`
  (`ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/Praos.hs:58-75`
  at ouroboros-consensus 88ae3dbc), the body of the Shelley block's
  `additionalEnvelopeChecks` (`Shelley/Ledger/Ledger.hs:746-752`). The
  `PraosConfig` carries `max_major_pv` as `praosMaxMajorPV`; the
  `PraosLedgerView` carries `ledger_protocol_version`, `max_header_size`
  (`Word16`) and `max_body_size` (`Word32`) and an empty pool distribution.
  Every other field is one `envelopeChecks` never reads. `accepted` is
  `Right ()`; otherwise `error` is the `EnvelopeError`
  (`Shelley/Protocol/EnvelopeChecks.hs:19-63`): `ObsoleteNode` with the
  ledger major and the max, `HeaderSizeTooLarge` with the header's original
  byte length and `max_header_size`, `BlockSizeTooLarge` with the header's
  `hbBodySize` and `max_body_size`. `show` is Haskell's `show`.
* `verify_header_integrity` runs the class method `verifyHeaderIntegrity` of
  `ProtocolHeaderSupportsKES (Praos StandardCrypto)` (`Praos.hs:80-96`),
  which `Shelley/Ledger/Integrity.hs` re-exports: `verifySignedKES` of the
  body's `SignableRepresentation` with the opcert's hot key, at
  `slot div slots_per_kes_period - ocertKESPeriod` (0 when negative).
  `slots_per_kes_period` must be positive (Haskell's `div` would raise).

The requests the tests send are the ones in "Envelope oracle requests" of
`tests/conformance/consensus/test_envelope_oracle.py`.

## Block integrity endpoint (m7.3.8c)

The source is `src/LedgerOracle/BlockIntegrity.hs`, dispatched from `Rpc.hs`
(VNODE-646), first built in the e4 image ("Pinned image").
`tests/conformance/consensus/test_block_integrity_oracle.py` asks it live
(marker `oracle`) and skips where the image or Docker is absent.

```json
{"op": "block_integrity", "block": "8206…", "slots_per_kes_period": 129600}
{"ok": true, "era": 6, "matches_header": false, "integrity": false}
```

`block` is a disk-encoded `CardanoBlock` (the `disk-block` decode kind's
input), decoded with `decodeDisk` as the ChainDB does; `byron_epoch_slots`
(default 21600) is only for the codec config. Decoding does not check the
body hash, so a header paired with another body decodes and gets a verdict.
For a Shelley-based era block:

* `matches_header` is the class method `blockMatchesHeader (getHeader blk) blk`
  of `GetHeader (ShelleyBlock proto era)`
  (`ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:211-223`
  at 88ae3dbc): `SL.hashBlockBody body == pHeaderBodyHash header`;
* `integrity` is `verifyBlockIntegrity slots_per_kes_period blk`
  (`Shelley/Ledger/Integrity.hs:15-22`): the protocol's
  `verifyHeaderIntegrity` (TPraos for Shelley to Alonzo, Praos for Babbage
  and Conway), then `blockMatchesHeader`.

A block that does not decode, bytes left after it, a Byron block or
`slots_per_kes_period` 0 is an error object.

## Block transactions endpoint (VNODE-534)

The source is `src/LedgerOracle/BlockTxIds.hs`, dispatched from `Rpc.hs`;
from the e7 image. `tests/conformance/differential/block/test_e7_ops_oracle_live.py`
asks it live (marker `oracle`) and skips on a pinned image without the op.

```json
{"op": "block_txids", "block": "8206…"}
{"ok": true, "era": 6, "header_hash": "…", "txs": [{"txid": "…", "size": 312, "outputs": 2, "is_valid": true}, …]}
```

`block` is a disk-encoded `CardanoBlock`, decoded with `decodeDisk` as the
ChainDB does (`HardFork/Combinator/Serialisation/SerialiseDisk.hs:52-58` at
88ae3dbc; the same decoder as `block_integrity`); `byron_epoch_slots`
(default 21600) is only for the codec config. The body's transactions are
walked in block order with `txSeqBlockBodyL`, as db-analyser walks them
(`unstable-cardano-tools/Cardano/Tools/DBAnalyser/Block/Shelley.hs:52-61`):

* `txid` is `txIdTx` (cardano-ledger-core `Core.hs:671-675`, the hash of the
  body's memoised bytes);
* `size` is `tx ^. sizeTxF` (`Core.hs:200`; `Shelley/Tx.hs:168-176`,
  `Alonzo/Tx.hs:377`), db-analyser's `blockTxSizes` per transaction;
* `outputs` is `length (tx ^. bodyTxL . outputsTxBodyL)`, db-analyser's
  `countTxOutputs` per transaction;
* `is_valid` (Alonzo onwards) is `isPhase2ValidTxL` (`Alonzo/Tx.hs:314-333`);
  Shelley to Mary transactions have no flag and the field is absent.

`header_hash` is `shelleyBlockHeaderHash` (`Shelley/Ledger/Block.hs:144-160`).
A block that does not decode, bytes left after it, or a Byron block is an
error object. One request per block, pipelined with the client's
`request_many`, gives the TxIds of a whole ImmutableDB the way Haskell holds
them, where the `decode` kind `tx` needs one request per transaction.

## Scripts needed endpoint (VNODE-713)

The source is `src/LedgerOracle/ScriptsNeeded.hs`, dispatched from `Rpc.hs`;
from the e7 image. It answers Haskell's `getScriptsNeeded` for M7.4.7's direct
comparison: `test_e7_ops_oracle_live.py` (marker `oracle`) asks it and vibe's
`get_conway_scripts_needed` the same questions and skips on a pinned image
without the op.

```json
{"op": "scripts_needed", "tx": "84a6…", "utxo": "a3…"}
{"ok": true, "era": "conway", "scripts_needed": [{"purpose": "spending", "tag": 0, "index": 2, "item": "825820…00", "script_hash": "…"}, …], "script_hashes": ["…", …]}
```

* `tx` is a Conway transaction, decoded as `apply_tx` decodes one
  (`decodeEraTx`: `decodeFullAnnotator` at Conway's `eraProtVerLow`, 9, all
  of the bytes). Conway only: Dijkstra's rule is not Conway's.
* `utxo` is the CBOR of a `UTxO ConwayEra`, decoded with its own `DecCBOR`
  (cardano-ledger-core `State/UTxO.hs:114-128`: a map of `TxIn` to `TxOut`,
  no duplicate keys from version 9). It is what `serialize' eraProtVerLow`
  writes, and what `digests`' `utxo_sha256` hashes; the Python side writes it
  with `vibe.tools.conformance.blockdiff._enc_utxo`. Only the entries of the
  spent inputs matter (`getSpendingScriptsNeeded` looks nothing else up).
* The answer is `getScriptsNeeded` (`EraUTxO`, `State/UTxO.hs:275`), Conway's
  `getConwayScriptsNeeded` (`eras/conway/impl/src/Cardano/Ledger/Conway/UTxO.hs:62-105,128`):
  spending, withdrawing, certifying, minting, voting, then proposing, each
  indexed over its whole collection (`zipAsIxItem`,
  `eras/alonzo/impl/src/Cardano/Ledger/Alonzo/UTxO.hs:364-411`). It needs no
  ledger state. Each entry of `AlonzoScriptsNeeded` (`Alonzo/UTxO.hs:102-103`)
  is a `ConwayPlutusPurpose AsIxItem` (`Conway/Scripts.hs:202-209`): `purpose`
  names the constructor, `tag` is its redeemer tag (0 to 5 in constructor
  order), `index` the `AsIxItem` index, `item` the item's `EncCBOR` at version
  9 (a `TxIn`, `PolicyID`, `TxCert`, `AccountAddress`, `Voter` or
  `ProposalProcedure`), `script_hash` the hash. `script_hashes` is
  `getScriptsHashesNeeded` of the same list (`Alonzo/UTxO.hs:241-242`),
  ascending.
* A transaction or a UTxO that does not decode, or bytes left after either,
  is an error object (`error_text` starts `tx: ` or `utxo: `).

## RealPoint endpoints (VNODE-637)

The ops are in `src/LedgerOracle/RealPoint.hs`, dispatched from `Rpc.hs`,
and first built in the e4 image ("Pinned image"). Their vectors were frozen on
2026-12-28 (M7.3.0a): `packages/vibe-cardano/tests/consensus/golden/real_point.oracle.jsonl`,
198 rows, written on the devnet host by the pinned amd64 e7 build
(`sha256:b6c7702c…`, which carries e4's ops) through
`RP_FREEZE=1 scripts/oracle_checks_devnet.sh`, whose `--check` step then agreed.
`test_real_point.py` reads them directly; vibe agrees on every row.

`LedgerOracle.RealPoint` answers the Cardano block's `RealPoint` codec with the
11.2.4 libraries (ouroboros-consensus 88ae3dbc). The block is `CardanoBlock
StandardCrypto` and the hash codec is `Serialise (HeaderHash blk)`, that is
`OneEraHash`'s, which is `ShortByteString`'s
(`HardFork/Combinator/AcrossEras.hs:436-437`): the one the LedgerDB passes as
`decHash` (`readExtLedgerState … decode`, `Storage/LedgerDB/V2/InMemory.hs:257`).

```json
{"op": "encode_real_point", "point": {"slot": 1000, "hash": "0001…1f"}, "with_origin": true}
{"ok": true, "cbor": "8182…"}
{"op": "decode_real_point", "cbor": "8201582000…"}
{"ok": true, "accepted": true, "consumed": 36, "origin": false, "point": {"slot": 1, "hash": "00…"}}
{"op": "decode_snapshot_envelope", "cbor": "838000"}
{"ok": true, "accepted": true, "consumed": 3}
```

| `op` | Request | Haskell | Answer |
|---|---|---|---|
| `encode_real_point` | `point` (`{slot: Word64, hash: HEX}`, or `null` for `Origin`), `with_origin` (default `false`) | `encodeRealPoint encode` (`Block/RealPoint.hs:78-86`); with `with_origin`, `encodeWithOrigin` of it (`Util/CBOR.hs:344-345`, cardano-binary `encodeMaybe`). A `null` point needs `with_origin` | `{cbor}` |
| `decode_real_point` | `cbor`, `with_origin` (default `false`) | cborg `deserialiseFromBytes` of `decodeRealPoint decode` (`RealPoint.hs:88-93`); with `with_origin`, of `decodeWithOrigin` of it (`Util/CBOR.hs:347-348`, cardano-binary `decodeMaybe`) | `{accepted: true, consumed, origin, point}` or `{accepted: false, error_offset, error}` (`show` of the `DeserialiseFailure`) |
| `decode_snapshot_envelope` | `cbor` | cborg `deserialiseFromBytes` of `decodeLBackwardsCompatible (Proxy @blk) (pure ()) decode` (`Storage/LedgerDB/Snapshots.hs:486-511`): the envelope of a LedgerDB `state` file up to the ledger state, `[1, …]` or the old format's tip (`decodeWithOrigin (decodeRealPoint decodeHash)`) and chain length | `{accepted: true, consumed}` or `{accepted: false, error_offset, error}` |

`consumed` is the number of bytes read: cborg leaves the bytes after the value
over, which is not an error here.

`python -m vibe.tools.oracle.real_point_vectors` freezes the answers to its
corpus (spelled-out bytes: points at every CBOR head width, short and empty
hashes, non-shortest heads, indefinite and wrong-length lists and byte
strings, wrong types, truncations, leftovers, and the snapshot envelope's
versioned and old-format starts) into
`packages/vibe-cardano/tests/consensus/golden/real_point.oracle.jsonl`, with
the pinned image ID in `real_point.oracle.meta.json`; `--check` compares.
`packages/vibe-cardano/tests/consensus/test_real_point.py` checks vibe's
`encode_real_point`, `decode_real_point` and the Cardano snapshot envelope
reader against every row. Until the file exists those tests skip with the
reason "VNODE-637: RealPoint oracle vectors not frozen".

## Plutus ledger-API endpoints (m7.5.7)

`LedgerOracle.Plutus` answers with plutus-ledger-api and plutus-core
1.71.0.0, the versions cardano-node 11.2.4 links (paths under
`vendor/plutus`, pin 261766ad). Ledger languages are `"PlutusV1"` to
`"PlutusV4"`; `pv` is the major protocol version; scripts and `Data` are hex.
Every answer echoes `id`. A request the oracle cannot parse (or, for
`plutus.evaluate_script`, cost-model parameters `mkEvaluationContext`
rejects) gets the usual `error_text` object.

```json
{"id": "d/1", "op": "plutus.deserialise_script", "ll": "PlutusV3", "pv": 10, "hex": "450101004981"}
{"id": "d/1", "ok": true, "plc_version": [1, 1, 0]}
{"id": "d/2", "op": "plutus.deserialise_script", "ll": "PlutusV3", "pv": 10, "hex": "5f450101004981ff"}
{"id": "d/2", "ok": false, "show": "CBORDeserialiseError (DeserialiseFailureInfo {dfOffset = 0, dfReason = ExpectedBytes})", "pretty": "Failed to deserialise a script: CBOR deserialisation failed at the offset 0 for the following reason: the bytes inside the input are malformed."}
```

| `op` | Request | Haskell | Answer |
|---|---|---|---|
| `plutus.deserialise_script` | `ll`, `pv`, `hex` | `deserialiseScript ll (MajorProtocolVersion pv)` (`plutus-ledger-api/src/PlutusLedgerApi/Common/SerialisedScript.hs:244-278`): the language check, `scriptCBORDecoder` (:195-239, cborg's `decodeBytes` inside `decodeViaFlatWith`) and the remainder check | `{ok: true, plc_version: [a, b, c]}` or `{ok: false, show, pretty}` (`show e`, `show (pretty e)` of the `ScriptDecodeError`) |
| `plutus.mk_evaluation_context` | `ll`, `params` (`[Int64]`) | `runExcept (runWriterT (V<n>.mkEvaluationContext params))` (`PlutusLedgerApi/V<n>/EvaluationContext.hs`) | `{ok: true, warnings: [show (pretty w)]}` or `{ok: false, show, pretty}` of the `CostModelApplyError` |
| `plutus.evaluate_script` | `ll`, `pv`, `hex`, `args` (`Data` CBOR, decoded with `Data`'s `Serialise`), `budget` (`[cpu, mem]` or `null`), `verbose`, `params` | `mkEvaluationContext params`, `deserialiseScript`, then `evaluateScriptRestricting ll pv mode ctx (ExBudget cpu mem)` or, with `budget: null`, `evaluateScriptCounting` (`Common/Eval.hs:254-304`); `mode` is `Verbose` or `Quiet` | `{decoded, decode_show, logs, ok, budget, show}`: `decoded: false` with `show` of the `ScriptDecodeError` in `decode_show`, or the logs and either the budget used (`ok: true`) or `show` of the `EvaluationError` |
| `plutus.tx_info_to_data` (m7.5.7r shape) | `tx_info`: the sixth field (`tiResult`) of one `TranslationInstance` in a cardano-ledger `eras/*/impl/golden/translations.cbor` | decodes the `VersionedTxInfo` with the generic `Serialise` instances of cardano-ledger-alonzo's testlib (`Test/Cardano/Ledger/Alonzo/Translation/TranslationInstance.hs:44-203`, declared again in `Plutus.hs`; the oracle does not link the testlib), then `serialise (toData txInfo)`, the `serialiseData` bytes of the `TxInfo` | `{ok: true, version, data}` (`version` `"PV1"` to `"PV4"`, the `TxInfoPV<n>` constructor) or `{ok: false, error}` (`show` of the `DeserialiseFailure`). The m7.5.7 image took `cbor` and answered `ll` / `show` |
| `plutus.ledger_api_from_data` (m7.5.7r) | `type` (`V1.ScriptContext`, `V2.ScriptContext`, `V3.ScriptContext`, `V1.TxInfo`, `V2.TxInfo`), `data` (`Data` CBOR) | `fromData @T d`, which is `fromBuiltinData (BuiltinData d)` (`plutus-tx/src/PlutusTx/IsData/Class.hs:224-225`) with the instances `makeIsDataSchemaIndexed` derives (`PlutusLedgerApi/V<n>/Contexts.hs`) | `{ok: true, parsed: false}` for `Nothing`, or `{ok: true, parsed: true, data}` with `serialise (toData x)`; an unknown `type` is the `error_text` object |

The uplc fork's `tests/oracle/record_ledger_api.py` (uplc#18) writes the
requests for its `ledger_api_1.71.0.0.golden.json`: `write <dir>`, then
`docker run --rm -i <pinned image> serve < <dir>/requests.jsonl >
<dir>/answers.jsonl`, then `record <dir> <image id>`. m7.5.9a's
`tests/oracle/record_ledger_api_v1v2.py` (fork branch `m7.5.9a-txinfo-v1v2`)
records its `ledger_api_v1v2_1.71.0.0.golden.json` from the last two ops on
the m7.5.7r image the same way (`record <dir>`).
`packages/vibe-cardano/tests/plutus/test_script_cbor_layer_haskell.py`
holds `plutus.deserialise_script` answers for the outer CBOR layer of
`is_valid_plutus`. The live check of the evaluation path (a V3 script
returning `(con integer 1)` is rejected and the same script as V2 accepted)
needs the devnet: devnet verification pending.

