# vibe-node

[![Code: AGPL-3.0](https://img.shields.io/badge/Code-AGPL--3.0-blue.svg)](LICENSE)
[![Data: CC-BY-SA-4.0](https://img.shields.io/badge/Data-CC--BY--SA--4.0-lightgrey.svg)](LICENSE-DATA)
[![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-blue.svg)](https://www.python.org/downloads/)
[![Built with AI](https://img.shields.io/badge/built%20with-AI%20%28vibe%20coded%29-ff6d00.svg)]()
[![Cardano](https://img.shields.io/badge/Cardano-node-0033AD.svg)](https://cardano.org)
[![Tests](https://img.shields.io/badge/tests-4%2C290%20passing-brightgreen.svg)]()
[![Version](https://img.shields.io/badge/version-v0.5.0-blue.svg)]()

A vibe-coded, spec-compliant Cardano node written in Python. **v0.5.0: The vibes are valid.**

---

## What is this?

**vibe-node** is a from-scratch Cardano node built entirely through AI-assisted development in response to [Pi Lanningham's open challenge](https://x.com/Quantumplation). Every commit is public. Every prompt is visible. Every decision is documented.

This is not just a node — it's a public education in vibe coding with extreme precision.

## Current Status

> **M7 — Haskell-fidelity rework: IN PROGRESS** (started 2026-12-21).
> The [2026-12-20 Haskell-fidelity review](docs/development/haskell-fidelity-review.md) compared every subsystem with cardano-node 11.2.4 and found 289 divergences (112 critical): the node mirrors the Haskell node's structure in name more than in behaviour. M7 repairs each system to mirror 11.2.4 and verifies it against Haskell; see the [rework plan](docs/development/rework-plan.md).
>
> On **2026-06-02** a vibe-node block was **accepted into Cardano preview's canonical chain** by a Haskell cardano-node ([slot 113745455](https://preview.cardanoscan.io/block/ca500642af1c3c4d1454905098eeb184b00633e091f6ed7916e81f976c0089a2)). That forge still relied on hand-seeded Praos-nonce and stake-distribution files; deriving both from our own ledger state is the current work. See the [2026-12-20 devlog](docs/development/devlog/2026-12-20-state-of-the-node.md) for the full picture.

### What the node can do

These are the capabilities the code has today. The [Haskell-fidelity review](docs/development/haskell-fidelity-review.md) found that many of them only approximate the Haskell node. For example, ledger validation never rejects a block or transaction today. The M7 rework fixes that system by system.

- **Sync** from genesis or from a Mithril snapshot opened in place (`--database-path` is the Mithril download), following the chain tip via pipelined chain-sync + block-fetch
- **Forge blocks** via VRF leader election with KES-signed headers and operational certificates
- **Validate** all-era blocks (Byron through Conway) with full ledger rules, Plutus evaluation, and UTxO tracking
- **Store** blocks in the Haskell node's on-disk format: the ImmutableDB (chunk, primary and secondary files) and VolatileDB (`blocks-N.dat`) are ports of Haskell's, so a Haskell or Mithril database opens in place, with Haskell's crash recovery (`clean` marker; after an unclean stop `ValidateAllChunks` and `ValidateAll`, checking each block without a matching checksum with its KES signature and body hash; Byron blocks still lack that check). Since the M7.6.9d cutover the ChainDB (chain selection, the background copy and garbage collection, followers and iterators) and the LedgerDB V2 (ledger-state snapshots in `ledger/`, the rollback window, `initialize` on start) are ports of Haskell's too.
- **Communicate** via all N2N miniprotocols (handshake, chain-sync, block-fetch, tx-submission, keep-alive) — both client and server
- **Serve** local clients via all N2C miniprotocols (local chain-sync, local tx-submission, local state-query, local tx-monitor)
- **Manage** a mempool with transaction validation, capacity enforcement, and block selection
- **Run** in a 3-node private devnet with 2 Haskell nodes — bidirectional chain-sync, block-fetch, and block production
- **Produce blocks accepted by Haskell nodes** — VRF (Praos mkInputVRF), KES signatures, Babbage/Conway header format, and chain selection all validated

### Known gaps (honest list)

- **Live checks of the ChainDB cutover are pending.** Stake and nonces are now the LedgerDB's ledger states, as in Haskell (the `cred_stakes` replay and the nonce cache are deleted), but the devnet re-runs (the 50 power-loss cycles, a fork switch after a restart) have not run on the new storage yet.
- **Behind upstream.** Mainnet is on PV11 and PV12 (Dijkstra) is coming. cardano-node 11.2.4 speaks only N2C V23, and we offer V16–V20.
- **Structural fidelity.** The Haskell-fidelity review (2026-12-20) found 289 divergences from cardano-node 11.2.4 across all 14 subsystems; the M7 rework repairs them.
- **Not yet done:** 10-day soak, memory comparison over 10 days, PV12 support.

### What's next: the M7 rework

M7 runs in parallel sessions, one per system or lane, and each module is verified against Haskell 11.2.4. Validation goes live in one step at checkpoint C2, never half-enabled. The rows below are updated at each checkpoint; the live per-module status is on the [milestones page](docs/development/milestones.md#m7-haskell-fidelity-rework).

| System | Scope | Findings to close | Status |
|--------|-------|-------------------|--------|
| m7.0 Conformance | Haskell 11.2.4 oracle, goldens, CDDL, devnet, tip monitor, memory soak, power-loss chaos, CI | 14 | Wave 0: kickoff |
| m7.1 Serialization & Crypto | Strict decoders, original-bytes hashing, libsodium, Conway wire types | 25 | Wave 0: contracts |
| m7.2 Storage & Node Runtime | Haskell-format ImmutableDB/VolatileDB, Mithril in place, config, topology | 26 | Wave 0: contracts |
| m7.3 Consensus & HFC | Praos state and header checks, HFC history, telescope, ExtLedgerState | 46 | Wave 0: contracts |
| m7.4 Ledger | Conway STS rules, ledger state, governance, epoch boundary | 41 | Wave 0: contracts |
| m7.5 Plutus | UPLC 1.71: CEK, costing, builtins, TxInfo, ledger evaluation | 18 | Wave 0: contracts |
| m7.6 ChainDB & LedgerDB | LedgerDB V2, snapshots, followers, ChainSel | 36 | Wave 0: contracts |
| m7.7 Network (N2N) | Mux limits, handshake, chain-sync, block-fetch, tx-submission, diffusion | 27 | Wave 0: contracts |
| m7.8 N2C, Mempool, Forge & Kernel | N2C V23, LSQ, mempool with timeouts, forging, NodeKernel | 53 | Wave 0: contracts |

### Phase Summary

| Phase | Status | Highlights |
|-------|--------|------------|
| **Phase 0** — Dev Architecture | Complete | Knowledge base, search infra, MCP, CLI, docs |
| **Phase 1** — Research & Analysis | Complete | 2,046 rules, 1,567 gaps, architecture blueprint |
| **Phase 2** — Serialization & Networking | Complete | CBOR decoders, multiplexer, handshake, chain-sync — 643 tests |
| **Phase 3** — Chain Sync & Storage | Complete | Block-fetch, Arrow+Dict storage, Byron-Mary ledger, Mithril, crash recovery — 1,264 tests |
| **Phase 4** — Ledger & Consensus | Complete | VRF/KES, Alonzo-Conway ledger, Plutus, Praos consensus, HFC, devnet — 3,415 tests |
| **Phase 5** — Block Production & N2C | Complete | Block forging, mempool, N2C miniprotocols, Haskell block acceptance, 3-node devnet — 4,290+ tests |
| **Phase 6** — Hardening & Public Testnet | Folded into M7 | First block accepted on preview (2026-06-02); Haskell-fidelity review (2026-12-20) |
| **M7** — Haskell-Fidelity Rework | In progress | Repair every system to mirror cardano-node 11.2.4, verified against Haskell |

### Benchmarks (Real Preprod)

| Metric | Value |
|--------|-------|
| Chain size | 4,523,663 blocks, 13.86 GiB |
| UTxO count | 3,959,509 |
| Arrow IPC size | 642 MiB (22% smaller than Haskell's 826 MiB) |
| Cold start | 1.72 seconds |
| Lookup latency | 0.70 us/op |
| Parse throughput | 15,208 blocks/s |

### Memory measurement (criterion 6)

`vibe.tools.oracle.memsampler` samples the current RSS, the cgroup memory and `docker stats` of the real node processes (the python process for vibe-node, never a `uv` wrapper; `cardano-node` for Haskell) every 10 s, on the devnet and on the preview deployment, and summarises mean/p50/p95/max per node. Methodology and results: [Memory Measurement](docs/development/preview-sync-benchmark.md).

## Quick Start

```bash
# Clone with submodules (vendor/libsodium-iog is the libsodium cardano-node pins)
git clone --recurse-submodules https://github.com/SteelSwap/vibe-node.git
cd vibe-node

# Install; this also compiles libsodium and the mandatory _sodium extension
# (the Praos VRF; Ed25519 is PyNaCl). Needs a C/C++ compiler, make and autotools,
# git (pycardano comes from a pinned fork commit; cbor2 installs from the
# fork's release wheels) and a Rust toolchain (cargo): pyblst, the BLS12-381
# binding, builds from source from a pinned fork commit with blst 0.3.15.
uv sync
./scripts/build-sodium.sh   # checks the extension loads (rebuilds if it does not)

# The Plutus secp256k1 builtins need libsecp256k1 0.3.2, the version cardano-node
# 11.2.4 links (the uplc fork's install_secp256k1.sh builds it). If it is not on
# the default loader path, export PYSECP_SO=<path to the shared library>.
# Details: docs/reference/testing.md, "Crypto libraries for the Plutus builtins".

# Run the full test suite (~4,000+ tests)
uv run pytest

# Fetch the official preview files. vibe-node runs Praos mode only, so make a copy
# of config.json with ConsensusMode PraosMode (every genesis hash still applies).
mkdir -p preview && for f in config.json topology.json checkpoints.json byron-genesis.json \
    shelley-genesis.json alonzo-genesis.json conway-genesis.json; do
  curl -sSfo "preview/$f" "https://book.play.dev.cardano.org/environments/preview/$f"; done
sed 's/"ConsensusMode": *"GenesisMode"/"ConsensusMode": "PraosMode"/' preview/config.json > preview/config-praos.json

# Start the node: the `cardano-node run` command line, with the official config.json,
# topology.json and genesis files (docs/reference/cli-reference.md). The node dials
# the topology's local and public roots and its bootstrapPeers. --database-path is a
# Haskell-layout database: an empty directory syncs from genesis, and a Mithril download
# (the `db/` directory mithril-client writes) or a stopped Haskell node's database is
# opened in place, read-write, and synced from its tip. Use a copy if you want to keep
# the original.
.venv/bin/python -m vibe.cardano.node run --config preview/config-praos.json \
  --topology preview/topology.json --database-path preview/db --socket-path preview/node.socket

# Start the private devnet (2 Haskell 11.2.4 nodes; see infra/devnet/README.md)
docker buildx build --provenance=false --build-arg SOURCE_DATE_EPOCH=1797288911 \
  --output type=image,name=vibe-node/haskell-oracle:11.2.4,rewrite-timestamp=true infra/haskell-oracle
docker compose -f infra/devnet/docker-compose.yml -p vibe-devnet up -d
```

### Key dependencies

| Dependency | Source | Used for |
|---|---|---|
| cbor2 6.x | [Elder's fork](https://github.com/theeldermillenial/cbor2) (`cardano/6.1.5`, Rust core), pinned `==6.3.0.post1` from its [release wheels](https://github.com/theeldermillenial/cbor2/releases/tag/6.3.0.post1), the only CBOR library | the cborg token layer of `vibe.cardano.binary`, and `legacy_cbor` for modules not yet rebuilt |
| pycardano | [Elder's fork](https://github.com/theeldermillenial/pycardano), pinned commit | legacy transaction and address types (being replaced by the M7 rework) |
| uplc | [Elder's fork](https://github.com/theeldermillenial/uplc), `vendor/uplc` submodule | Plutus 1.71 evaluation |
| PyNaCl, libsodium-iog | PyPI; `vendor/libsodium-iog` submodule | Ed25519; Praos VRF (`_sodium` extension) |
| PyArrow | PyPI | none since the M7.6.9d cutover deleted the legacy LedgerDB; the pin goes with the next lock update |

`cbor2pure` and the PyPI `cbor2` are forbidden; [dependency audit](docs/reference/dependency-audit.md) has the details and the pins.

## Architecture

```
vibe-node monorepo (uv workspace)
├── packages/
│   ├── vibe-core/        # Protocol-agnostic: multiplexer, typed protocols, pipelining
│   ├── vibe-cardano/     # Cardano-specific: serialization, network, ledger, storage, crypto, forge, mempool
│   └── vibe-tools/       # Dev infrastructure: ingestion, search, MCP, CLI
├── vendor/
│   └── libsodium-iog/    # IOG libsodium fork (VRF extensions)
├── infra/
│   ├── devnet/           # 3-node private devnet (Docker Compose)
│   └── preview-sync/     # Preview testnet sync benchmark (vs Haskell)
├── docs/                 # MkDocs Material site
└── tests/                # Cross-package conformance, devnet, and benchmark tests
```

### Node Components

| Component | Description |
|-----------|-------------|
| **Multiplexer** | Segment framing, async TCP bearer, fair scheduling |
| **Miniprotocols** | All N2N (5) and N2C (4) protocols — client and server |
| **Pipelining** | PipelinedRunner with backpressure (chain-sync: 300, block-fetch: 100) |
| **Ledger** | Byron through Conway validation, Plutus V1/V2/V3 via uplc |
| **Consensus** | Ouroboros Praos: VRF leader election, KES signing, chain selection |
| **Storage** | ChainDB (ImmutableDB + VolatileDB + LedgerDB V2), Haskell-format ledger snapshots |
| **Mempool** | Transaction validation, capacity management, block selection |
| **Block Forge** | VRF proof, KES-signed header, operational certificate |
| **Node Main** | `run` with the `cardano-node run` flags and `config.json` (both 11.2.4 dialects), typed, hash-checked genesis files refused with cardano-node 11.2.4's own errors (160 of 166 recorded cases identical), leader credentials from `--shelley-*`, graceful shutdown |

## Documentation

Full documentation is built with [MkDocs Material](https://squidfunk.github.io/mkdocs-material/):

```bash
uv run mkdocs serve
```

- **[About](docs/about/index.md)** — The challenge, methodology, toolchain, and how we build
- **[Specifications](docs/specs/index.md)** — Cardano specs and gap analysis
- **[Development](docs/development/index.md)** — Roadmap, milestones, and progress
- **[Reference](docs/reference/index.md)** — CLI, schema, architecture, and pipeline docs

## Licensing

This project uses a dual-license structure to reflect the two distinct work products it produces.

| Component | License | File |
|-----------|---------|------|
| Source code | [AGPL-3.0](LICENSE) | `LICENSE` |
| Database contents | [CC-BY-SA-4.0](LICENSE-DATA) | `LICENSE-DATA` |

**Source code** (everything under `packages/`, `tests/`, `infra/`, configuration files, CLI tooling, ingestion pipelines, etc.) is licensed under the GNU Affero General Public License v3.0.

**Database contents** (the populated knowledge base produced by the ingestion pipelines — spec extractions, cross-references, test specifications, embeddings, and all other derived data) are a separate work product licensed under the Creative Commons Attribution-ShareAlike 4.0 International License. If you redistribute or build upon the database contents, you must provide attribution and share under the same or a compatible license.

Relicensing of either component may be available on request. Contact SteelSwap for details.

&copy; 2026 SteelSwap
