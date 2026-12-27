# Roadmap & Milestones

This page summarizes the project milestones tracked in [Plane](https://plane.so). All work items, priorities, and dependencies live in Plane — this page provides a public-facing summary for full transparency.

## Phase Overview

| Phase | Status | Description |
|-------|--------|-------------|
| **Phase 0 — Development Architecture** | :material-check-circle: Complete | Knowledge base, search infrastructure, MCP integrations, CLI, docs |
| **Phase 1 — Research & Analysis** | :material-check-circle: Complete | 2,046 rules, 1,567 gaps, architecture blueprint, test strategy |
| **Phase 2 — Serialization & Networking** | :material-check-circle: Complete | CBOR decoders, multiplexer, handshake, chain-sync — 643 tests, Haskell test parity |
| **Phase 3 — Chain Sync & Storage** | :material-check-circle: Complete | Block-fetch, Arrow+Dict storage, Byron-Mary ledger, Mithril import, crash recovery — 1,264 tests |
| **Phase 4 — Ledger & Consensus** | :material-check-circle: Complete | UTxO ledger rules, Plutus evaluation, Ouroboros Praos, VRF/KES — 3,415 tests |
| **Phase 5 — Block Production & N2C** | :material-check-circle: Complete | Block forging, mempool, N2C miniprotocols, Haskell block acceptance — 4,290+ tests |
| **Phase 6 — Hardening** | :material-swap-horizontal: Folded into M7 | First block accepted on preview (2026-06-02); Haskell-fidelity review (2026-12-20). Its open items moved into the M7 rework |
| **M7 — Haskell-Fidelity Rework** | :material-progress-clock: In progress | Repair every system to mirror cardano-node 11.2.4, verified against Haskell; 13 parallel sessions |

---

## Phase 0 — Development Architecture :material-check-circle:{ .green }

**Status: COMPLETE** — All 9 modules delivered across 4 waves.

Phase 0 produced zero node code. It built the complete development infrastructure so that every subsequent phase has searchable specs, indexed Haskell source, a live Cardano node for conformance testing, and MCP integrations for Agent Millenial to consult during implementation.

| Module | Description | Status |
|--------|-------------|--------|
| M0.1 — Docker Compose Stack | ParadeDB, Ollama, Mithril, cardano-node, Ogmios, PaddleOCR | :material-check-circle: Complete |
| M0.2 — Submodules & Schema | 6 git submodules, 7+ database tables, SQLModel models | :material-check-circle: Complete |
| M0.3 — Spec Ingestion | LaTeX, Markdown, CDDL, Literate Agda, PDF via PaddleOCR sidecar | :material-check-circle: Complete |
| M0.4 — Code Indexing | tree-sitter Haskell + Agda, content-hash dedup, versioned tags | :material-check-circle: Complete |
| M0.5 — GitHub Ingestion | Issues, PRs, comments via GraphQL from 7 repos | :material-check-circle: Complete |
| M0.6 — Search & Indexes | BM25 + HNSW indexes, RRF fusion, composable search templates | :material-check-circle: Complete |
| M0.7 — MCP Integrations | Search MCP (6 tools) + CrystalDB MCP for raw SQL | :material-check-circle: Complete |
| M0.8 — CLI | infra, ingest, db subcommands with full coverage | :material-check-circle: Complete |
| M0.9 — Documentation | 4-tab MkDocs site, SteelSwap branding, devlog | :material-check-circle: Complete |

See [Phase 0 Tasks](tasks.md) for the full breakdown of 56 tasks across these modules.

---

## Phase 1 — Research & Analysis :material-check-circle:{ .green }

**Status: COMPLETE** — 2,046 spec rules extracted, 1,567 gaps QA-validated, architecture blueprint finalized.

Phase 1 used the Phase 0 knowledge base to perform deep research into the Cardano specs and Haskell codebase. The output is a complete architectural design for the Python node, informed by spec analysis and gap documentation.

| Module | Wave | Description | Status |
|--------|------|-------------|--------|
| M1.1 — Subsystem Decomposition | 1 | 10 subsystems, boundaries, specs, dependency graph, phase sequencing | :material-check-circle: Complete |
| M1.2 — Public-Facing Documentation | 2 | 11 "How It Works" pages with SVG infographics | :material-check-circle: Complete |
| M1.3 — Cross-Referencing Infrastructure | 2 | DB tables, PydanticAI pipeline, QA validation pipeline, CLI | :material-check-circle: Complete |
| M1.4 — Spec Rule Extraction | 3 | 2,046 rules extracted across all 10 subsystems | :material-check-circle: Complete |
| M1.5 — Haskell Code & Discussion Mapping | 3 | 7,152 cross-references, 1,567 gaps (425 critical, 427 important) | :material-check-circle: Complete |
| M1.6 — Library Audit | 3 | pycardano (USE), uplc (USE), PyArrow+DuckDB, per-subsystem evaluation | :material-check-circle: Complete |
| M1.7 — Data Architecture | 3 | Arrow+Dict (86x faster than LMDB), benchmarks at 1M UTxOs, crash recovery design | :material-check-circle: Complete |
| M1.8 — Test Strategy & Specifications | 4 | 5-type taxonomy, 17,453 auto-generated test specs, per-phase test gates | :material-check-circle: Complete |
| M1.9 — Architecture Blueprint | 5 | Phase 2-6 roadmap with parallel tracks, risk register, Mithril/recovery design | :material-check-circle: Complete |

### Phase 1 Research Output

| Metric | Count |
|--------|-------|
| Spec rules extracted | 2,032 |
| Cross-references (spec ↔ code) | 12,012 |
| — Implementation links | 6,156 |
| — Test links | 5,075 |
| Gap analysis entries (QA-validated) | 1,491 |
| Critical gaps | 419 |
| Important gaps | 539 |
| Proposed Python test specifications | 16,646 |
| Haskell test functions indexed | 11,611 |
| Haskell test functions linked to specs | 1,453 |
| Subsystems fully analyzed | 10 of 10 |

---

## Phase 2 — Serialization & Networking :material-check-circle:{ .green }

**Status: COMPLETE** — vibe-node talks to Cardano. 643 tests, 1,000-block gate passed, full Haskell test parity.

Phase 2 built the serialization and networking foundation: CBOR block decoders, the Ouroboros multiplexer, typed protocol framework, and the handshake + chain-sync miniprotocols. The gate test proved end-to-end: connect to a real Haskell cardano-node, negotiate version 15, and sync 1,000 block headers.

| Module | Description | Status |
|--------|-------------|--------|
| M2.1 — CBOR Block Decoder | Block header/body decoder (all eras), pycardano evaluation, CBOR property tests | :material-check-circle: Complete |
| M2.2 — TCP Multiplexer | Segment framing, async TCP bearer, mux/demux with fair scheduling and qMax | :material-check-circle: Complete |
| M2.3 — Typed Protocol Framework | Agency model, PeerRole, typed state transitions, protocol runner with codec | :material-check-circle: Complete |
| M2.4 — Handshake Protocol | CBOR messages, FSM, version negotiation (pureHandshake), N2N v14/v15 | :material-check-circle: Complete |
| M2.5 — Chain-Sync Client | CBOR messages, FSM, client with find_intersection/request_next, sync loop | :material-check-circle: Complete |
| M2.6 — Conformance Test Harness | Ogmios fixtures, block metadata conformance, integration tests | :material-check-circle: Complete |

### Phase 2 Test Output

| Category | Tests |
|----------|-------|
| Unit tests | 399 |
| Property tests (Hypothesis) | 59 |
| Conformance tests (Ogmios) | 8 |
| Integration tests (live cardano-node) | 8 |
| Haskell test parity | 70 |
| Test gap fills | 87 |
| **Total** | **643** (was 12 before Phase 2) |

### Pipeline Improvements

Phase 2 also improved the research pipeline:
- Split code search into production vs test code (`is_test` column)
- Keyword search for Haskell test functions (golden*, prop_*, roundTrip*, ts_*)
- Continuation search — automatically fetches deeper when >60% of candidates link
- `vibe-node research extract-rules all` and `qa-validate all` for batch processing
- `vibe-node research reset` for clean re-extraction

---

## Phase 3 — Chain Sync & Storage :material-check-circle:{ .green }

**Status: COMPLETE** — vibe-node syncs the chain. 1,264 tests, real preprod benchmark.

Phase 3 built the storage engine, block-fetch protocol, Byron through Mary ledger rules, Mithril snapshot import, and crash recovery. The full preprod benchmark proved we can import 4.5M blocks and hold 3.96M UTxOs in an Arrow table with 1.72s cold start.

| Module | Description | Status |
|--------|-------------|--------|
| M3.1 — Block-Fetch Client | CBOR messages, FSM, client, integration test | :material-check-circle: Complete |
| M3.2 — Storage Abstractions | AppendStore, KeyValueStore, StateStore protocols | :material-check-circle: Complete |
| M3.3 — ImmutableDB | Chunked flat files, primary/secondary indexes, iterators, DeleteAfter | :material-check-circle: Complete |
| M3.4 — VolatileDB | Hash-indexed blocks, successor map, GC, disk persistence | :material-check-circle: Complete |
| M3.5 — LedgerDB | Arrow table + dict UTxO, diff layer, snapshot/restore, rollback | :material-check-circle: Complete |
| M3.6 — Byron Ledger | Byron types, UTXO rules, fee calculation | :material-check-circle: Complete |
| M3.7 — Shelley-Mary Ledger | UTXO/UTXOW, delegation, timelocks, multi-asset | :material-check-circle: Complete |
| M3.8 — ChainDB Coordinator | Block routing, chain selection, GC, wipe volatile | :material-check-circle: Complete |
| M3.9 — Mithril Import | Parse Haskell chunks, import UTxO state | :material-check-circle: Complete |
| M3.10 — Crash Recovery | Arrow IPC snapshots, diff replay, cold start <3s | :material-check-circle: Complete |

### Phase 3 Benchmark (Real Preprod)

| Metric | Value |
|--------|-------|
| Chain size | 4,523,663 blocks, 13.86 GiB |
| UTxO count | 3,959,509 |
| Arrow IPC size | 642 MiB (22% smaller than Haskell's 826 MiB) |
| Cold start | 1.72 seconds |
| Lookup latency | 0.70 μs/op |
| Arrow+dict RSS | 1.8 GiB |
| Parse throughput | 15,208 blocks/s |

### Phase 3 Test Output

| Category | Tests |
|----------|-------|
| Unit tests | 1,168 |
| Property tests (Hypothesis) | 71 |
| Conformance tests (Ogmios) | 12 |
| Integration tests (live node) | 13 |
| **Total** | **1,264** |

---

## Phase 4 — Ledger & Consensus :material-check-circle:{ .green }

**Status: COMPLETE** — 12 modules delivered across 3 waves. 3,415 tests passing.

Phase 4 built the full ledger validation (Alonzo through Conway), Ouroboros Praos consensus with VRF/KES verification, Plutus script evaluation via uplc, the remaining N2N miniprotocols, and a 3-node devnet. Exhaustive Haskell test audit across all phases identified and filled ~900 test gaps. Security fix: SPO default vote protocol-version-dependent behavior (VNODE-280).

| Module | Wave | Description | Status |
|--------|------|-------------|--------|
| M4.1 — VRF (libsodium FFI) | 1 | pybind11 wrapping IOG libsodium fork, ECVRF-ED25519-SHA512-Elligator2 | :material-check-circle: Complete |
| M4.2 — KES | 1 | Sum-composition over Ed25519 via cryptography library | :material-check-circle: Complete |
| M4.3 — Alonzo Ledger | 1 | Collateral, datums, script integrity hash, two-phase validation, 6 UTXOW rules | :material-check-circle: Complete |
| M4.4 — Plutus Integration | 1 | uplc bridge, ScriptContext V1/V2/V3, cost model, ExUnits, UPLC conformance | :material-check-circle: Complete |
| M4.5 — Tx-Submission Protocol | 1 | N2N tx-submission miniprotocol (protocol ID 4) | :material-check-circle: Complete |
| M4.6 — Keep-Alive Protocol | 1 | N2N keep-alive miniprotocol (protocol ID 8) | :material-check-circle: Complete |
| M4.7 — Babbage-Conway Ledger | 2 | Inline datums, reference scripts, governance, DRep delegation, enactment | :material-check-circle: Complete |
| M4.8 — Ouroboros Praos | 2 | Chain selection, leader election, block header verification, mutation testing | :material-check-circle: Complete |
| M4.9 — Epoch Boundary | 2 | Stake snapshots, rewards, nonce evolution, protocol params | :material-check-circle: Complete |
| M4.10 — Hard Fork Combinator | 3 | Era transitions Byron→Conway, state translation, PastHorizonError | :material-check-circle: Complete |
| M4.11 — Conformance Suite | 3 | Full-era ledger conformance, UPLC conformance (999 test cases) | :material-check-circle: Complete |
| M4.12 — Devnet Integration | 3 | 3-node devnet, genesis files, monitoring | :material-check-circle: Complete |

---

## Phase 5 — Block Production & Full Node Integration :material-check-circle:{ .green }

**Status: COMPLETE** — 28 modules delivered across 7 waves. 4,045+ tests passing.

Phase 5 built block production (VRF leader election, KES-signed forging), the mempool, all N2C miniprotocols, all N2N server/responder implementations, the full node main loop (`vibe-node serve`), pipelining, and the complete integration wiring that connects every subsystem into a working node. The 3-node private devnet runs with vibe-node forging blocks alongside 2 Haskell nodes with bidirectional communication.

| Module | Wave | Description | Status |
|--------|------|-------------|--------|
| M5.1 — Mempool | 1 | TxValidator protocol, capacity management, re-validation, eviction | :material-check-circle: Complete |
| M5.2 — Block Forging | 1 | VRF leader check, KES-signed Babbage+ header, block body construction | :material-check-circle: Complete |
| M5.3 — Local Chain-Sync (N2C) | 1 | Server with ChainDB follower, full block streaming | :material-check-circle: Complete |
| M5.4 — Local Tx-Submission (N2C) | 1 | Server with mempool integration, era-tagged CBOR | :material-check-circle: Complete |
| M5.5 — Local State-Query (N2C) | 1 | Server with LedgerDB queries, acquire/release pattern | :material-check-circle: Complete |
| M5.6 — Local Tx-Monitor (N2C) | 1 | Server with mempool snapshot, has-tx, sizes | :material-check-circle: Complete |
| M5.7 — Node Main Loop | 2 | run_node(), SlotClock, PeerManager, signal handling | :material-check-circle: Complete |
| M5.8 — Pipelining | 2 | PipelinedRunner, chain-sync 300 in-flight, block-fetch 100 | :material-check-circle: Complete |
| M5.9 — Devnet Genesis Fix | 2 | Hex addresses, genDelegs, VRF hashes, TraceDispatcher config | :material-check-circle: Complete |
| M5.13 — N2N Protocol Servers | 4 | Handshake responder, chain-sync server, block-fetch server, keep-alive server, tx-submission server | :material-check-circle: Complete |
| M5.14 — Storage Integration | 5 | ChainDB stack in run_node(), forged blocks persisted | :material-check-circle: Complete |
| M5.15 — Sync & Validation Pipeline | 5 | chain-sync → block-fetch → validate → store | :material-check-circle: Complete |
| M5.16 — Inbound Connection Handlers | 6 | N2N + N2C servers on inbound connections, shared state | :material-check-circle: Complete |
| M5.17 — Forge-to-Announce Pipeline | 6 | NodeKernel, chain-sync/block-fetch servers serve forged blocks | :material-check-circle: Complete |
| M5.18 — KES Key Deserialization | 4 | 608-byte Sum6KES format, deterministic keygen from seed | :material-check-circle: Complete |
| M5.19 — Persistent Block-Fetch | 4 | Continuous mode from asyncio.Queue, no protocol reset | :material-check-circle: Complete |
| M5.20 — Block Validation in Sync | 5 | Era-aware validate_block() on every received block | :material-check-circle: Complete |
| M5.21 — Ledger State Application | 5 | UTxO consumed/created tracking via LedgerDB.apply_block() | :material-check-circle: Complete |
| M5.22 — Epoch Nonce | 4 | Genesis hash seed, VRF accumulation, epoch boundary evolution | :material-check-circle: Complete |
| M5.23 — N2C Server Wiring | 4 | N2C handshake (v16-20), all 4 local servers on Unix socket | :material-check-circle: Complete |
| M5.25 — Stake Distribution | 7 | Genesis stake parsing, per-pool relative stake for leader check | :material-check-circle: Complete |
| M5.26 — KES Key Evolution | 7 | Period tracking, evolution on boundary, expiry detection | :material-check-circle: Complete |
| M5.27 — Mithril Snapshot Import | 7 | --mithril-snapshot CLI, startup import, known_points from tip | :material-check-circle: Complete |
| M5.28 — Strict Block Validation | 7 | Reject invalid blocks, protocol params from genesis, --permissive-validation | :material-check-circle: Complete |

### Phase 5 — CLI & Node Entry Points

The node is launched via `vibe-node serve` with full configuration:

```bash
vibe-node serve \
  --network-magic 42 \
  --genesis-dir infra/devnet/genesis \
  --peers localhost:30001,localhost:30002 \
  --vrf-key keys/pool3/vrf.skey \
  --cold-skey keys/pool3/cold.skey \
  --port 3001
```

All options support environment variables (`VIBE_*`) for Docker deployment.

### Phase 5 — Devnet Results

The 3-node private devnet (2 Haskell + 1 vibe-node) demonstrates:

- Bidirectional handshake v14 between all nodes
- vibe-node syncs 1,896+ headers from Haskell peers
- vibe-node forges 7+ blocks per minute via VRF leader election
- Haskell nodes connect inbound to vibe-node and handshake successfully
- All 3 nodes running, healthy, producing blocks on the same chain

### Phase 5 Test Output

| Category | Tests |
|----------|-------|
| Unit tests | 3,200+ |
| Property tests (Hypothesis) | 200+ |
| Conformance tests | 100+ |
| Integration tests | 50+ |
| KES/VRF crypto | 130+ |
| **Total** | **4,045+** |

---

## Phase 6 — Hardening :material-swap-horizontal:

**Status: FOLDED INTO M7.** The 2026-12-20 [Haskell-fidelity review](haskell-fidelity-review.md) found that the node mirrors the Haskell node in names only, so the open Phase 6 items continue inside the [M7 rework](#m7-haskell-fidelity-rework-material-progress-clock) (soak and memory: `m7.0.13`; power loss: `m7.0.14`; devnet tip agreement: `m7.0.7`; Haskell conformance: the m7.0 oracle lane).

Progress since March 2026 (details in the [2026-06-02](devlog/2026-06-02-first-accepted-forge.md) and [2026-12-20](devlog/2026-12-20-state-of-the-node.md) devlog entries):

- **2026-06-02:** first vibe-node block accepted on preview, after the KES `expandHashWith` fix (VNODE-417).
- **June 2026:** Phase 2B kernel surface, era-aware Praos nonce bootstrap (VNODE-420), PV11 support (VNODE-419), and Mithril-anchor replay. Stake and nonce are still oracle-assisted.
- **2026-12-20:** Haskell-fidelity review: 289 verified findings (112 critical). Work continues as M7.

| Module | Description | Status |
|--------|-------------|--------|
| M5.10 — Devnet 48h Test | Continuous 48-hour devnet run, tip agreement monitoring | :material-swap-horizontal: Moved to M7 |
| M5.11 — Preprod Block Production | Produce valid blocks on preprod testnet | :material-swap-horizontal: Moved to M7 |
| M5.12 — Haskell Conformance Verification | Full end-to-end comparison against Haskell node | :material-swap-horizontal: Moved to M7 |
| M6.1 — Power-loss Recovery | Verify crash recovery with kill -9 during sync | :material-swap-horizontal: Moved to M7 |
| M6.2 — Memory Optimization | Match or beat Haskell node memory usage | :material-swap-horizontal: Moved to M7 |
| M6.3 — 10-Day Soak Test | 10 continuous days of tip agreement within 2160 slots | :material-swap-horizontal: Moved to M7 |

---

## M7 — Haskell-Fidelity Rework :material-progress-clock:

**Status: IN PROGRESS** (started 2026-12-21). The [Haskell-fidelity review](haskell-fidelity-review.md) compared every subsystem with cardano-node 11.2.4 and found 289 divergences. M7 repairs each system so that it mirrors the Haskell node's structures and behaviour, and verifies every module against Haskell (golden bytes, Haskell test vectors or a live 11.2.4 node), never against itself. The full plan, with waves, the dependency graph, the validation gate and the checkpoints, is on the [M7 rework plan](rework-plan.md) page. Work items are tracked in Plane (project VNODE, one Plane module per system or lane).

### Node target: 11.2.4, with 11.3 on a watch list

The repair target is **cardano-node 11.2.4**, the latest stable release; the oracle, the goldens and the devnet are pinned to it. cardano-node 11.3.0 was published on 2026-12-21 as a **pre-release** ("not intended to be run on mainnet"). We track it on a watch list (Plane VNODE-598) that maps each change to the modules it touches. Modules are designed so that switching is cheap, but none implements 11.3 behaviour. We move when an 11.3.x becomes the stable release (the upgrade track in the [rework plan](rework-plan.md)).

| 11.3 change | Modules it touches |
|---|---|
| Ledger snapshot on-disk format | M7.6.4, Mithril import (M7.2.7, M7.4.19) |
| Configuration format 4 | M7.2.9, M7.3.7 |
| Prepared forging | M7.8.15, M7.8.18 |
| High-throughput mempool | M7.8.7, M7.8.9 |
| Predicate-failure ordering; `TooManyExUnits` and `BodyRefScriptsSizeTooBig` move to LEDGERS | the M7.4 rule modules, the 0.9/0.10 differentials |
| Header minor protocol version 11.7 | M7.1.5, M7.3.9, M7.8.15 |
| Tx-submission V2 | M7.7.6, M7.7.11 |
| N2N V16/V17 (experimental) | M7.7.4 |
| N2C V24 (experimental), `DebugChainDepState` encoding | M7.8.1, M7.8.6, M7.8.13, M7.3.3 |
| Dijkstra era and Leios (testnets only) | M7.3.2, M7.3.15, storage layout, M7.5.5 |

### Snapshot, 2026-12-22

From the kickoff (#155) to #219 (00:41 UTC on 2026-12-23), 60 PRs merged. Following `docs/status/` on `main`, 43 of the 148 repair modules are merged, 7 of them marked verified against Haskell. The denominators below are recounted from `docs/status/registry.toml` (its `kind = "repair"` entries per system), so they include m7.0.10c (gen-header), m7.0.6b (devnet short slot), m7.4.1b (binary-reader cutover), m7.1.5b (TPraos headers), m7.8.16b (registry masked locks) and m7.0.7b (tip-monitor chain-sync follower), registered after the snapshot: 154 repair modules, 20 of them in m7.0, 16 in m7.1, 30 in m7.4 and 20 in m7.8. The generated tables below stay current; this snapshot is the state at the [2026-12-22 devlog entry](devlog/2026-12-22-m7-rework-day-two.md).

| System | Merged / repair modules | Merged modules |
|---|---|---|
| m7.0 Conformance | 11 / 20 | 0 kickoff, 1 vendor bump 11.2.4, 2 oracle toolbox, 3 test layout, 4 golden corpus, 5 CDDL sidecar, 6 devnet 11.2.4 (verified), 8 ledger oracle decode, 10 ledger oracle apply-tx, 10b oracle extras, 13 soak memory |
| m7.1 Serialization & Crypto | 3 / 16 | 0 contracts, 1 binary decoder (on the cbor2 fork), 2 DSIGN libsodium (verified) |
| m7.2 Storage & Node Runtime | 8 / 13 | 0 contracts, 1 ImmutableDB chunks and index, 2 validate on open, 3 append and cache, 4 iterator, 5 VolatileDB port, 8 checked DB, 9 node config |
| m7.3 Consensus & HFC | 5 / 19 | 0a/0b contracts, 1 dead-code removal, 2 CardanoEra index (verified), 3 PraosState (verified) |
| m7.4 Ledger | 6 / 30 | 0a/0b contracts, 1 STS base types, 2 Conway pparams, 3 Conway governance types, 4 ledger state (with the sqlite StateMap, #200) |
| m7.5 Plutus | 3 / 14 | 0 contracts and oracle sidecar, 2 Plutus Data, 3 versions and param names (all verified) |
| m7.6 ChainDB & LedgerDB | 2 / 8 | 1 contracts, 2 fragment diff and Paths |
| m7.7 Network (N2N) | 2 / 14 | 0 contracts, 1 network API types |
| m7.8 N2C, Mempool, Forge & Kernel | 3 / 20 | 0a/0b contracts, 16 thread supervisor |

**In flight (open PRs, 00:41 UTC on 2026-12-23):** LedgerDB V2 core (#209), LedgerDB V2 storage-model traces (#220), stake snapshots and DRep pulser state in the sqlite store (#208), MemoBytes and coders (#213), VolatileDB cutover (#218), the KES hot key and forge fields (#222), and crypto builtins in the uplc fork (uplc #14).

**Validation is not on yet.** Until checkpoint C2 the node never rejects a block, header or transaction on ledger or header grounds; the merged modules are libraries and storage under the old live path.

The tables below are generated at build time from `docs/status/` (one file per merged module).

<!-- m7:summary-table -->

??? note "Every M7 module (generated)"

    <!-- m7:modules-table -->

### Split parts and held work (2026-12-24)

Since 2026-12-24 a module may be split into parts (`a`, `b`, ...), each with its own Plane card and each checked against Haskell on its own; the module is done only when every part is ([rework plan](rework-plan.md), rule 4). Parts get no `registry.toml` row and no status file, so the generated tables below do not show them. This list does. States are Plane's on 2026-12-24.

| Card | Part or follow-up | Lane | State |
|---|---|---|---|
| VNODE-640 | M7.1.5b TPraos block headers (Shelley to Alonzo) | S1 | In Progress (merged, #252) |
| VNODE-674 | M7.1.4c fork decoders accept what Haskell accepts (pycardano fork #16, merged on the fork) | S1 | In Progress |
| VNODE-686 | M7.1.4d fork decoders refuse what Haskell refuses (indefinite bytes, `30([n, null])`) | S1 | In Progress |
| VNODE-687 | M7.1.4e pre-Conway decode coverage in the fork (genesis delegation, MIR, `PParamsUpdate`) | S1 | In Progress |
| VNODE-682 | M7.1.10a script integrity hash over the original bytes | S1 | Todo |
| VNODE-715 | M7.1.10b witness-set differential, `WitVKey` and bootstrap witnesses, native scripts through `dec_timelock` (LTX-3, CRYPTO-14) | S1 | In Progress |
| VNODE-679 | M7.1.12a block-body segments and the body hash for every Shelley-based era | S1 | In Progress |
| VNODE-685 | M7.1.1 follow-up: `Term`-keyed maps with a NaN key | S1 | Todo (low) |
| VNODE-645 | M7.3.8b Praos envelope checks | S3a | In Progress |
| VNODE-646 | M7.3.8c block-body integrity checks | S3a | In Progress (needs M7.1.12a) |
| VNODE-747 | M7.3.8d Byron block integrity (`verifyBlockIntegrity`, `blockMatchesHeader`) as a library | S3a | In Progress |
| VNODE-647 | M7.3.9a Praos header crypto checks | S3a | In Progress |
| VNODE-683 | M7.3.9b real-chain and live-node evidence for the header checks | S3a | Backlog (local half built on `m7.3.9b-praos-header-evidence`; the preview run done in wave R; preprod, the PV 11 preview tail and the live-node mutations blocked on ops data) |
| VNODE-648 | M7.3.11a protocol ledger view and forecast bounds | S3a | In Progress |
| VNODE-649 | M7.3.13a HFC `WrongEra` handling and the `PerasState` codec | S3b | In Progress |
| VNODE-680 | M7.3.13b `ExtLedgerState` tick-then-apply as a library | S3b | In Progress |
| VNODE-681 | M7.3.14a `decode_ext_ledger_state` as a library | S3b | In Progress |
| VNODE-650 | M7.3.17a hard-fork blockchain time and the in-future check (library) | S3b | In Progress |
| VNODE-684 | M7.3.17b hard-fork time wiring at the call sites | S3b | Backlog (after 3.14 and 3.16) |
| VNODE-642 | M7.0.6b short devnet slot | S0b | In Progress |
| VNODE-643 | M7.0.7b chain-sync follower for the tip monitor | S0b | In Progress |
| VNODE-664 | M7.2.13a Byron block, header and EBB codecs | S2 | In Progress |
| VNODE-665 | M7.2.10a topology file parsing | S2 | In Progress |
| VNODE-677 | M7.2.10c aeson's JSON syntax-error texts | S2 | Todo (low) |
| VNODE-666 | M7.2.11a resource stats and the resource tracer | S2 | In Progress |
| VNODE-678 | M7.4.15a typed `nesRu` codecs | S4b | In Progress |
| VNODE-662 | M7.4.16b DRep pulser, ratification half | S4b | Backlog |
| VNODE-651 | M7.6.4a LedgerDB snapshot container | S6 | In Progress |
| VNODE-652 | M7.6.5a ChainDB iterator | S6 | In Progress |
| VNODE-667 | M7.6.5b ChainDB follower | S6 | In Progress |
| VNODE-676 | M7.6.5c iterator replay against Haskell's ChainDB traces | S6 | Todo |
| VNODE-671 | M7.7.4a negotiated mini-protocols and ingress budgets | S7 | In Progress |
| VNODE-653 | M7.7.5a peer-sharing codec, keep-alive limits, PeerGSV | S7 | In Progress |
| VNODE-672 | M7.7.6a TxSubmission2 codec and inbound V1 | S7 | In Progress |
| VNODE-644 | M7.7 NET-15a sync over inbound duplex connections | S7 | Backlog |
| VNODE-654 | M7.8.1a N2C V23 handshake framework and codecs | S8a | In Progress |
| VNODE-668 | M7.8.1b the N2C socket server on V23 | S8a | In Progress |
| VNODE-655 | M7.8.2a parametric N2C protocol ports | S8a | In Progress |
| VNODE-656 | M7.8.6a LSQ query codec, top level and HFC | S8a | In Progress |
| VNODE-669 | M7.8.6b Shelley `BlockQuery` tags with M7.1.4 arguments | S8a | In Progress |
| VNODE-675 | M7.8.6c Conway `BlockQuery` tags with M7.1.9 arguments | S8a | Todo |
| VNODE-670 | M7.8.12a result codecs for the top-level and hard-fork queries | S8a | In Progress |
| VNODE-657 | M7.8.3a `TxSeq`, tx measures and mempool capacity | S8b | In Progress |
| VNODE-658 | M7.8.5a `mkCurrentBlockContext` as pure functions | S8b | In Progress |
| VNODE-659 | M7.8.5b block context call sites | S8b | In Progress |
| VNODE-673 | M7.8.7a Mempool `Impl` core as a library | S8b | In Progress |
| VNODE-641 | M7.8.16b masked lock delivery in the thread supervisor | S8b | In Progress |
| VNODE-660 | M7.8.16b part b: the ledger store's locks | S8b | In Progress |
| VNODE-663 | M7.8.16b part c: `ResourceRegistry.allocate()` masked | S8b | In Progress |

**Planned parts with no card yet.** Each stays on its parent's card until Elder files it:

| Part | Parent card | What it holds |
|---|---|---|
| M7.1.12b | VNODE-534 (M7.1.12) | the Conway tx decode inside bodies, the TxId gate, the full preview-history check, after M7.1.11 |
| M7.3.13c | VNODE-516 (M7.3.13) | the devnet wrong-era block check, at the `m7.int.c2` rehearsal |
| M7.3.14b | VNODE-523 (M7.3.14) | the Mithril nonce-bootstrap deletions and the live protocol-state comparison, after M7.2.7 and M7.8.7 |

**Held for later.** The lanes audited on 2026-12-24 keep a "Held for later" table on their subsystem page, with the reason, the owner card and what unblocks each item: [S1](subsystems/serialization.md#held-for-later-s1), [S3a and S3b](subsystems/consensus.md#held-for-later-s3a-and-s3b), [S5](subsystems/plutus.md#held-for-later-s5). Two items span lanes:

- **The ledger-oracle image queue.** The e3 image (pinned by PR #263) holds `envelope_checks`/`verify_header_integrity` (M7.3.8b), `ledger_view_forecast`/`protocol_ledger_view` (M7.3.11a) and `translate_era`/`translate_chain_dep_state` (M7.3.15). Two groups of ops are still written in `infra/ledger-oracle` but not in a pinned image, so the tests that need them skip with a reason: `map_term`/`set_term` (VNODE-624) and the `RealPoint` ops (VNODE-637). Elder decides the build order. No card owns that rebuild and re-pin yet; the nearest card, VNODE-612, covers second builds of the existing images for the devnet host, not new ops.
- **Backlog and blocked cards.** VNODE-683 (3.9b: the local half is built in wave K; the preview/preprod run and the live-node mutations are blocked on ops data), VNODE-684 (3.17b, after 3.14 and 3.16), VNODE-644 (NET-15a), VNODE-662 (4.16b), VNODE-685 (NaN `Term` keys, low), VNODE-661 (an `n2c-query` decode kind for the oracle, low), VNODE-639 (KES agent and mlocked KES memory, NEW, low), VNODE-595 (native CEK plan, B6, low) and VNODE-620 (the plutus-oracle sidecar in the toolbox, low).
- **Untriaged Phase 1 gaps.** The numbered critical gaps at the top of the per-subsystem gap pages that still say `Our status: TODO` (25 serialization, 70 consensus, 24 Plutus in the audited lanes) have no owner card.

### Held off, with owner and tracking

Everything M7 holds off is listed here, with the module and lane that owns it, its Plane work item, the gap entry or
doc line that records it, and what it waits for. Each lane keeps its own subsection (Elder, 2026-12-24).

#### S0/S4

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| Short-slot wrapper limits: direct paths to the real docker, `HOME` and other `DOCKER_*`/`COMPOSE_*` variables, compose anonymous volumes and `compose rm` without `-v`, volumes stamped with a run's label, cross-run `docker run` options, daemon-wide commands, the inspect-to-command race | M7.0.6b, S0b | VNODE-642 | [devnet README](https://github.com/SteelSwap/vibe-node/blob/main/infra/devnet/README.md), "What the wrapper keeps, and its limits" | Kept by decision ("not a sandbox"); reopened only by a new decision |
| The 2.5 h tip-monitor acceptance pass (30 s proven-fork bar), then removing the `cli`/`ping` modes | M7.0.7b, S0b | VNODE-643 | devnet README, "The tip monitor" | A short-slot smoke run with a vibe image from `main` |
| The ledger store's two-throw residual | M7.8.16b part b, S4 (first-throw window: `resource_registry`, S8) | VNODE-660 | [storage gap](../specs/gaps/storage.md) | Kept by decision; Python cannot run a handler masked |
| The writer reopen's `busy_timeout=0` sliced retry | M7.8.16b part b, S4 | VNODE-660 | storage gap; ledger record (Q39 part b) | If the residual ever matters in practice |
| Traceback-held cursors: the registry's deferred raise; an exception a caller keeps | `resource_registry`, S8; S4 | VNODE-660 | storage gap; ledger record | S8 clears its `deferred` locals (asked) |
| The read path's nested lock holds (about +0.38 µs a pair) | store and views, S4 | none, by decision | ledger record (Q39 follow-ups) | A store or sync benchmark shows lock overhead |
| An unmap error leaves the writer mapped; a group built inside a top-level in-place load stays registered after its rollback | snapshots and `StateStore.building`, S4 | VNODE-660 | ledger record (final follow-ups) | Recorded by decision (Elder, 2026-12-25); no card |
| The epoch boundary's builds wrapped in `StateStore.bulk_section` (no production caller yet) | M7.4.23a, S4b | VNODE-688 | `state_store.snapshots` module docstring | M7.4.23 |
| `StateStore.close()` also closing leased scan connections (Q44) | VNODE-597, S4 | VNODE-597 | ledger record | VNODE-597's pinned, paged reads |
| A node-to-client state-query decode kind in the ledger oracle | M7.0.8, S0a | VNODE-661 | [oracle README](https://github.com/SteelSwap/vibe-node/blob/main/infra/ledger-oracle/README.md), "Decode kinds" | Low priority; the next oracle image after it is asked for |
| Term-keyed map order and chunk-boundary oracle table (`map_term`/`set_term` in image e4) | M7.1.1, S1 | VNODE-624 | [serialization gaps](../specs/gaps/serialization.md): "maps keyed by a CBOR `Term` kept wire order, not `Ord Term` order" and "`Term` kept an indefinite-length string as one chunk"; skip reason in `test_term_ord.py` | A codec re-encodes a generic `Term` or folds a `Term`-keyed map, or the next S1 slot |
| Haskell-produced RealPoint vectors (`encode_real_point`/`decode_real_point`, `decode_snapshot_envelope` in image e4) | M7.3.0a, S3a | VNODE-637 | [oracle README](https://github.com/SteelSwap/vibe-node/blob/main/infra/ledger-oracle/README.md), "RealPoint endpoints"; [consensus subsystem](subsystems/consensus.md); skip reason in `test_real_point.py` | The next S3a PR |
| `predictFuturePParams` | M7.4.23a, S4b (moved from M7.4.24, Elder 2026-12-25) | VNODE-688; VNODE-581 (comment) | ledger record, wave F decisions | M7.4.23a |
| Gov-state queries on a snapshot-loaded state (`queryGovState`, `queryConstitution(Hash)`, the DRep, SPO and registered-DRep stake distributions, the committee query, `queryProposals`, `queryRatifyState`) raise `NotImplementedError` | M7.4.3, S4b (needs M7.1.4, S1) | VNODE-572 (comment) | ledger record (M7.4.20, Open) | The typed gov hook in the `NewEpochState` codec |
| `queryRatifyState`, and the committee query when it needs the next committee, on a still-pulsing pulser (runs RATIFY) | M7.4.17, S4b | VNODE-662 | ledger record (M7.4.20, Open) | RATIFY is ported |
| `GetNonMyopicMemberRewards` end to end over LSQ on the devnet (the function is checked against Haskell's) | M7.8.12, M7.8.13, S8a | VNODE-572 (comment) | [ledger gaps](../specs/gaps/ledger.md), `GetNonMyopicMemberRewards` | S8a's N2C codecs |
| The 24 `itGoldenToJSON` query goldens (`ledger-api/conway/json`) | M7.8.13, S8a (Elder, 2026-12-25) | VNODE-556; VNODE-572 (comment) | divergence register; ledger record (M7.4.20, Open) | S8a's LSQ result codecs |
| `GetStakePools`, `GetStakeDistribution2`, `GetRewardInfoPools`, `GetRewardProvenance` (`Wallet.hs`, answered by consensus) | M7.4.20b, S4b | VNODE-695 | ledger record (M7.4.20, Open) | M7.4.20b |
| The M7.4.17 stubs (`default_stake_pool_vote`, `get_ratify_state`) | M7.4.16b, S4b | VNODE-662 | ledger record, wave F decisions | M7.4.17 |
| Haskell's #5014 Imp specs | M7.4.23, S4b | VNODE-577 | ledger record, wave F decisions | M7.4.23 |
| A store-loaded `StoredPulserGovState` feeding `fresh_drep_pulser` | M7.4.3, S4b | VNODE-491 | ledger record, wave F decisions | The typed gov-state codec (needs M7.1.4 and M7.1.9) |
| Leios committee selection with a non-zero size | 11.3 watch list | VNODE-598 | [ledger gaps](../specs/gaps/ledger.md), `selectLeiosCommittee` | The Dijkstra planning pass |
| M7.4.14's pledge-influence term (a0 > 0) | M7.4.15, S4b | VNODE-539 | ledger record, wave F decisions | M7.4.15's end-to-end reward balances |
| A `Complete` reward update produced by Haskell's own pulser, and the memory of a decoded pulser balance | M7.4.15b, S4b | VNODE-692 | ledger record (M7.4.15a) | M7.4.15b |
| Stale references to the deleted ppm-tolerance NES test; the "Forward references (not on main yet)" list in `ledger_state.py`'s docstring | done in this S4 wave (M7.4.20/M7.4.10 integration) | none, housekeeping by decision | ledger record, wave F decisions | Done |
| LEDGER/MEMPOOL failure nesting (DELEG/POOL's, and GOV's `ConwayGovFailure` wrap with `GovEnv` on the post-CERTS state, Ledger.hs:405-428); `ShelleyProtocolParams` and the legacy validators, with the flat-file fee, UTXO and timelock helpers and their tests (`shelley.py`, `allegra_mary.py`, `alonzo.py`, `babbage.py`), which M7.4.5, M7.4.6 and M7.4.7 replace | M7.4.21, S4 (Elder, 2026-12-25) | VNODE-513 (comment); M7.4.21's card | ledger record (M7.4.10, Deferred); `gov_standin` docstring | M7.4.21 |
| The certificate decoder (the vectors hand-encode certificates), including the decode-stage rejection of two byte-identical certificates | M7.1.9, S1 | VNODE-513 (comment) | ledger record (M7.4.10, Deferred) | M7.1.9 |
| The live certificate path (`ledger/delegation.py`, lenient) and the rest of `shelley_delegation.py` | M7.4.26, S4 | VNODE-513 (comment) | ledger record (M7.4.10, "Not wired") | M7.4.26 |
| Untranscribed Imp cases: Conway DelegSpec "unregistered and reregistered DRep" (M7.4.11, M7.4.17), "Delegate vote and unregister after hardfork" (M7.4.17, M7.4.23, M7.4.15), "Transition creates the delegations" (M7.4.18); Shelley PoolSpec "owner w/o a vkey witness" (M7.4.8); "Two Pools" and Babbage PoolSpec (M7.4.15) | as named, S4 | VNODE-513 (comment) | ledger record (M7.4.10, Deferred) | Each owner module |
| Pre-Conway DELEGS/DELPL and Shelley DELEG | DEFER-LOW | VNODE-513 (comment) | [ledger gaps](../specs/gaps/ledger.md), entry 108 | Pre-Conway validation is scheduled |
| EPOCH-M1's live verdict | M7.4.26, S4 (split, Elder 2026-12-25) | VNODE-513 (comment) | ledger record (M7.4.10, Deferred) | M7.4.26 |
| Freezing the PV 9 (bootstrap) DELEG/POOL vectors | done in this S4 wave (Elder, 2026-12-25) | VNODE-513 (comment) | ledger record (M7.4.10, Verification) | Done |
| Live-node verdicts for the tx differential (`cardano-cli` submit for decodable bytes, `n2c_submit.py` for the rest) and the node1 = node2 and oracle = node controls on 10k transactions | M7.0.9, S0a | VNODE-552 | this table; [testing](../reference/testing.md), "Tx differential (m7.0.9)" | A devnet-run slot and a scaled `apply_tx_corpus.py` |
| Re-signed ledger mutations (fee, value, certificates, including a signed short pool-metadata hash so EVID-3 gets a full ledger verdict) and the 10k-transaction scale-up | M7.0.9, S0a (shares `apply_tx_corpus.py` with M7.0.10) | VNODE-552 | this table | A devnet run under the lock |
| PV 11 and script-transaction corpus for the C2 gate | M7.0.9 with S0b's profiles | VNODE-552 (VNODE-184 question) | this table | A PV 11 snapshot or profile; Elder's answer on script-tx sourcing |
| `MempoolImplSink`'s stand-in fail-closed instances, swapped for M7.8.7c's node adapter | M7.8.7c, S8b | VNODE-551 | `txdiff._fail_closed_instances` docstring | #268 / M7.8.7c merges |
| The tx differential compares `ApplyTxErr` by failure class, not bytes | M7.4.21, S4a | none | `txdiff` module docstring | `ApplyTxError.to_cbor` lands |
| Haskell's `elapsed_ns` for `apply_tx` (timing reference, optional) | ledger-oracle image, S0a | none | this table | The next oracle image |
| `txdiff.devnet_globals` copies `test_ledger_apply_tx_vectors._devnet_globals` | M7.0.9, S0a | none | this table | Any time (style only) |
| Rework plan C2 says the short-signature mutations give identical "ApplyTxErr bytes"; the undecodable ones have none | S0 lane owner | none | this table | Wording only |
| A Haskell-vs-Haskell ChainDB control on a chain captured from two live 11.2.4 nodes, devnet-captured forks, and an ImmutableDB with transactions (non-empty bodies swapped within one chain) | M7.0.11c, S0a | VNODE-748 | this table | A long devnet-run slot |
| Re-signed header mutations (a valid KES signature over a wrong VRF, opcert counter, body size or hash, or blockNo + 1000) | M7.0.11c, S0a | VNODE-748 | this table | A KES and VRF signing path (seeded gen-header, or test keys kept with the chain) |
| db-analyser validate-all-blocks cross-check of the block chain | M7.0.11c, S0a | VNODE-748 | this table | M7.2.7 merges |
| Mithril A→B block replay | M7.0.11c, S0a | VNODE-748 | this table | M7.2.7 merges |
| The legacy ChainDB sink's five strict xfails in the chain-selection differential: `reverse` and `interleaved_reverse` (CDB-08), `invalid_body`, `invalid_kes` and `invalid_first` (CDB-01) | M7.6.9, S6 | VNODE-566 | `divergences/conformance.toml` | The cutover retires the legacy ChainDB |
| The chain-selection differential through the full ChainSel (a `VibeChainSelSink` adapter; today `ChainSelLibrarySink` drives M7.6.6a's library and agrees on all 380 scenarios) | M7.6.6b, S6 | VNODE-548 | `chaindb-ledgerdb.md` (module 6.6 split) | 6.6b lands the adapter |
| The chain-selection library sink with the real Conway ledger instead of the scenario stand-in | M7.4.25, S4a | VNODE-529 | `chainsel_library.py` module docstring | 4.25's glue |
| `blockdiff`'s `LegacyChainDBSink` and `oracle.chaos`'s `.arrow` file names (frozen by the C2 manifest) | M7.0.11 / M7.0.14, S0 | VNODE-560 / VNODE-482 | the C2 cutover manifest (#278) | C2: re-point them at the cutover stores |
| `gov_vectors` and `real_point_vectors` not re-checked against the e6 image | M7.4.12, S4 / M7.0.10 | VNODE-521 / VNODE-637 | 0.11b report | the real-point golden is frozen |
| `script_context_vectors --check` compares the recorded image ID (its 924 cases equal the golden) | M7.5.9a, S5 | VNODE-555 (comment) | this table | the check compares `cases` only |
| C1's 6 h `relay-steady` run (`--duration 21600`) | m7.int.c1, S0b | none (checkpoint) | infra/devnet/README.md, Scenarios | the C1 rehearsal |
| The `relay-bridge` vibe pass: the legacy peer manager runs chain-sync from its first peer only | M7.7.12, S7 | VNODE-567 (comment) | results/m7.0.12/README.md | 7.12 wires a chain-sync client per peer |
| Scenarios s1 (vibe forges, Haskell adopts), s2 (cardano-cli against vibe), s3 (PV 10→11 through governance), s5 (blocks over 64 KiB and a max-size block), s6 (tx-submission both ways), and the N2C V23 judge in the C1 battery | M7.0.12b, S0b, with M7.8.15 / M7.8.17 / M7.4.17 + M7.3.17 / M7.7.7 + M7.7.9 / M7.7.6 + M7.7.11 / M7.8.1 | VNODE-749 | infra/devnet/README.md held-off list | each partner module lands |
| s4 degraded links (delay and loss): decided, no `NET_ADMIN` or iproute2 sidecar image until a need shows up; partitions as network disconnects model ThreadNet's `Partition` | M7.0.12b, S0b | VNODE-749 | infra/devnet/README.md held-off list | a scenario needs degraded links (then a question for Elder: a privileged capability on the devnet host) |
| Provenance records the evidence gate registers: `state_query/query.meta.json` (M7.4.20), `mempool/capacity_devnet.json` (M7.8.3a), `network/n2c_sessions.meta.json` (M7.8.14), `node/genesis/*.json` (M7.3.7), `hfc-telescope/preview-past-bounds.json` (M7.3.12), `network_oracle/vectors/mux_teardown.json` (M7.7.4) | each named module | VNODE-572, 657, 562, 510, 512, 460 (comments) | `divergences/conformance.toml` | each is re-frozen or re-captured with a pinned image or `--version` |
| `test_snap_rotation.py:163` asserts the legacy `total_stake` (EVID-11, diagnostic only) | M7.8.18, S8b | VNODE-586 (comment) | `divergences/conformance.toml` | 8.18 deletes the legacy copy |
| Evidence-gate follow-ups: provenance outside the evidence roots and per file, module-level skips, unmarked tests, the pin-list union, dormant `require_frozen`, the `git rev` substring match, and a lane for the `tcp` tests | M7.0.15b, S0b | VNODE-750 | `docs/reference/testing.md` | the scope is settled |
| `tests.yml` builds libsodium through the shim, not by calling `build-sodium.sh`: decided, the shim stays and `tests.yml` is unchanged | M7.0.15b, S0b | VNODE-750 | `docs/reference/testing.md` | `tests.yml` is next edited |
| A future-slot block case (ChainSync's InFutureCheck, not `apply_block`) | M7.7.13, S7 | none | this table | M7.7.13 |
| `LibraryExtLedgerSink` with real tables (the snapshot's tables, then the block's key sets) | M7.3.13 / M7.6.3b | none | `blockdiff.py` adapter; `conformance.toml` notes | `protocol_info_cardano` (M7.3.16), then the HFC `ExtLedgerState` apply |
| `compare_verdicts` goes from depth 2 to the era error constructors | M7.4.22 / M7.4.25, S4 | none | `blockdiff.py` docstring | vibe ports the BBODY/LEDGERS errors |
| H2: the praos nonce cache is empty after a power cut, and the nonce is unknown after a post-restart rollback | M7.6.9, S6 | VNODE-710 | [power-loss results](https://github.com/SteelSwap/vibe-node/blob/main/infra/devnet/results/m7.0.14/README.md), caveat 1 | M7.6.9 retires the cache, or C2 starts |
| H3: vibe keeps running after a storage `FsError` (Haskell's ChainDB stops the node with exit 1) | runtime (M7.8.x supervisor / M7.2.8 exit mapping) | VNODE-711 | power-loss results, caveat 2 | A runtime module picks it up |
| Re-run the 50 vibe power-loss cycles on the Haskell-format stores | M7.0.14, S0b | VNODE-482 | power-loss results, caveat 3 | #230 (M7.2.7) and M7.3.8 merge |
| The power-loss devnet evidence predates a12bd210's fault-arming change | M7.0.14, S0b | VNODE-482 | this table | The next VNODE-482 run confirms it |
| A devnet snapshot policy so `ledger-snapshot` cuts can fire | S0b tooling | VNODE-482 (comment) | power-loss results | Wanted |
| vibe's nonce digest after recovery against Haskell's `query protocol-state` | S0b / S6 | VNODE-482 (comment) | this table | vibe can be queried for it |
| Nightly 50-cycle runs, an on-demand 1,000-cycle run, and a `tests/integration/devnet/test_power_loss.py` wrapper | M7.0.14, S0b | VNODE-482 | this table | A scheduler exists |
| `host-run.sh` does not tag or count the chaos images | S0 devnet-run | none | this table | Low priority |
| MEMPOOL's pre-PV 11 unelected-committee `ConwayMempoolFailure` (mempool only; block validation must not run it) | M7.4.21, S4a (live mempool M7.8.9) | M7.4.21's card | ledger gaps, "before PV 11, votes by unelected committee members"; `gov_standin` | The real MEMPOOL ports Mempool.hs:115-143 |
| GovSpec's EPOCH/RATIFY/ENACT parts, not transcribed | M7.4.17, S4b | M7.4.17's card | `test_gov_spec_imp` docstring | RATIFY/ENACT are ported |
| `gov_vectors.account_address_codec()` lends account-address bytes (a scoped patch of the `serialise_account_address` stub) | M7.1.4b, S1 (#265) | none | `gov_vectors` docstring | #265 merges; the patch then does nothing |
| A frozen gov vector for a vote in the action's last epoch (an action with `expiresAfter` equal to the snapshot epoch; today a GovSpec.hs:798-810 transcription) | M7.4.12, S4b | VNODE-521 | this table | Optional; the next `gov_vectors` freeze |
| Fold `eras/conway/tx_fee.py` into `eras/conway/tx.py`; `ConwayTx.size()` calls `size_alonzo_tx` | M7.4.5, S4a | VNODE-457 | `tx_fee.py` docstring | M7.1.11 merges |
| `get_min_fee_tx` over a typed transaction (`sizeTxF`, `getTotalExUnits`) | M7.4.5, S4a | VNODE-457 | [ledger record](subsystems/ledger.md), "Fees and minimum UTxO" | M7.1.11 and M7.1.10 merge |
| `getMinCoinTxOut` (re-serialised at the parameters' PV) | M7.4.5, S4a | VNODE-457 | `eras/babbage/tx_out.py` docstring | M7.1.8's `BabbageTxOut` encoder |
| The `CompactTxOut` reference-script accessor (MemPack tag 5, original script size) | M7.4.4, S4b | VNODE-457 | `eras/conway/utxo.py` docstring | S4b adds it |
| New apply_tx oracle cases: reference-script tiers, multi-asset, inline-datum and reference-script outputs, redeemer and collateral variants, reference-input overlap at PV 10 against PV 11, native-script-locked spends | M7.4.5/M7.4.6/M7.4.7, S4a | VNODE-713 (with VNODE-457/463/469) | ledger record, "Conway UTXO" | An edited-NES devnet snapshot, as #267 did |
| An apply_tx row with collateral exactly at `collateralPercentage` (today a hand case on Alonzo/Rules/Utxo.hs:356) | M7.4.6, S4a | VNODE-463 | this table | With the new apply_tx oracle cases |
| Optional oracle ops `min_fee`, `min_coin_txout`, `scripts_needed`, `eval_timelock` (cardano-ledger-api, already in the 11.2.4 set) | S0a (ledger oracle) | VNODE-713 | this table | When wanted; the apply_tx route gives the same numbers |
| Voting and withdrawing scripts needed (`Ord` of `Voter` and `AccountAddress`); swap `_cred_script_hash` | M7.4.7, S4a | VNODE-469 | `eras/conway/utxo.py` docstring | #265 merges |
| Spending and minting scripts needed; scripts provided | M7.4.7, S4a | VNODE-469 | `eras/conway/utxo.py` docstring | #265, M7.1.8 and M7.1.11 merge |
| `validate_timelock` on real witnesses (`WitVKey.key_hash`) | M7.1.4, S1 (#265) | none | `eras/allegra/tx.py` | #265 merges |
| The CBOR of the 9 `TxOut`/`Value`/`Addr`/`AccountAddress` UTXO failures; swap `_enc_tx_in` for #265's encoder | M7.4.6, S4a | VNODE-463 | `rules/utxo.py` docstring | M7.1.8 and #265 merge |
| Value conservation (consumed and produced, with deposits, refunds, donation, withdrawals) | M7.4.6, S4a | VNODE-463 | ledger record, "Conway UTXO" | M7.1.8 and M7.4.11 merge |
| Output min, too-big and bootstrap-attribute checks; `WrongNetwork`, `WrongNetworkWithdrawal` | M7.4.6, S4a | VNODE-463 | ledger record, "Conway UTXO" | M7.1.8 and #265 merge |
| `OutsideForecast` | M7.4.6, S4a | VNODE-463 | ledger record, "Conway UTXO" | M7.3.0b's `EpochInfo` |
| `validateTotalCollateral` parts 3-4 (`ScriptsNotPaid`, `CollateralContainsNonADA`) and the `feesOK` composition | M7.4.6, S4a | VNODE-463 | ledger record, "Conway UTXO" | #265, M7.1.8 and M7.1.10 merge |
| `babbageUtxoValidation` composed as one UTXO step (`conwayUtxoTransition`'s UTXOS, `updateUTxOState` and the donation are done in M7.4.9a; the step still raises) | M7.4.6, S4a (composed on M7.4.21's branch) | VNODE-463 | `eras/conway/rules/utxo.py` docstring; ledger record, "Conway UTXO" | wave N's S4a integration merges |
| UTXOW tests run UTXO through a stand-in (`StubUTXO` in `test_conway_utxow.py`); drop it once `babbageUtxoValidation` composes | M7.4.21, S4a | VNODE-515 | `test_conway_utxow.py` docstring | the row above closes |
| `MissingRedeemers` CBOR for a certifying purpose raises (`eras/conway/rules/utxow.py`) | M7.1.9, S1 | VNODE-514 | `utxow.py` `_enc_purpose_item`; ledger record (M7.4.8) | a `ConwayTxCert` encoder lands |
| Phase 2: `asatPlutusScriptsWithContext`, the real evaluator in PHASE2, `CollectError` and `PlutusWithContext` CBOR | M7.4.9b (S4a) on M7.5.10 (S5) | VNODE-497 | `eras/alonzo/plutus/evaluate.py`, `eras/alonzo/rules/utxos.py`; ledger record | 5.10's evaluator lands |
| The language of an in-state reference script (the seam takes any tag-5 output as Plutus) | M7.4.4, S4b | none | `eras/alonzo/plutus/evaluate.py` docstring | a `CompactTxOut` reference-script accessor |
| `inject_failure` has no `InjectRuleFailure "UTXOW"` instances for UTXO-family failures (`Conway/Rules/Utxow.hs:146-165`); no caller passes one yet | M7.4.21, S4a | VNODE-515 | `utxow.py` `inject_failure` | LEDGER wires UTXOW's UTXO failures |
| `run_test` builds non-static UTXOW tests eagerly, so under `ValidateNone` the witness and integrity helpers still run (no verdict change) | M7.4.21, S4a | VNODE-515 | `utxow.py` | reapply is wired |
| GovCertSpec "vote counted / discarded" at PV 10; "cannot vote until elected" (vote half); CertsSpec "wrong network" | M7.4.17 / M7.4.12 / M7.4.6, S4 | none | `test_govcert_spec_imp.py` docstring | RATIFY, and the GOV and UTXO Imp harnesses |
| BBODY keeps local `_txouts`/`_coll_outs` (wire outputs) for the PV 11 reference-script fold; use `babbage/collateral.coll_outs` and `txouts` | M7.4.25, S4a | VNODE-529 | `eras/conway/rules/bbody.py` | the block's UTxO keys are restored before BBODY |
| The block's UTxO keys (tables) restored before BBODY | M7.4.25, S4a | VNODE-529 | ledger record (M7.4.22) | 4.25's glue |

#### S2/S6/S7/S8

Wave F (PR #259), wave G (PR #268), wave H (PR #272), wave I and wave N. Gap entries are under [Specifications → Gaps](../specs/gap-analysis.md). Rows that a wave finished are gone; the rest name what is left.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| Byron canonical-primitive and `decodeCrcProtected` failure texts (the key and signature texts are verified) | M7.2.13 follow-up, S2 | VNODE-590 | [serialization gaps](../specs/gaps/serialization.md): "Byron failure texts from cardano-crypto and cborg are partly verified" | crafted ledger-oracle cases |
| Byron blocks and headers on the network path: the BHFC-1 residual (its decode and storage half closed by M7.2.13) | M7.1.14, S1 (with M7.6.7's ChainDB, S6) | VNODE-553, VNODE-558 | [storage gaps](../specs/gaps/storage.md): "the pre-M7.6 ChainDB copies to the ImmutableDB inline and stores no Byron block" | the legacy serialization removal deletes the old network decoders; genesis sync passes block 0 after it (a Mithril start is unaffected) |
| aeson's JSON syntax-error texts, for topology and genesis files (S4 consumes) | M7.2.10c, S2 | VNODE-677 | [networking gaps](../specs/gaps/networking.md): "topology file: aeson's JSON syntax error texts"; [genesis entry](../specs/gap-analysis.md) | Elder's sign-off (error text only, held off under the scope rule) |
| RSS reported only on Linux, and none of Haskell's other fourteen resource fields | M7.2.11, S2 (kept) | VNODE-589 | [gap analysis](../specs/gap-analysis.md): "the Resources tracer reports RSS only, and nothing off Linux" | kept by decision (2026-12-24) |
| Metrics endpoint beyond `Mem.resident`: the vibe-only `/health` route, HTTP/1.0 framing (11.2.4 is HTTP/1.1 with content negotiation), Haskell's other metrics, the `Resources` trace message, the refusal texts, and unknown tracing backends accepted where 11.2.4 refuses them | trace-dispatcher alignment (not scheduled), S2 | VNODE-589 | [gap analysis](../specs/gap-analysis.md): "Observability — stdlib logging and a home-made metrics endpoint instead of trace-dispatcher" | a trace-dispatcher port |
| Topology: the start-up peer-snapshot checks and their refusals, the SIGHUP re-read, SRV access points; `behindFirewall` roots are dialled and DNS names lose aeson's trailing dot | NET-15 peer selection (kept), S7 | none (NET-15) | [networking gaps](../specs/gaps/networking.md): "topology: the start-up peer-snapshot checks and the `SIGHUP` re-read are not ported" | a peer-selection governor port |
| ChainDB iterator: Haskell's real answers for the three `IteratorBlockGCed` cases (traces record only the model's), and the `nextInImmutableDBRetry` done-with-points-left branch (unit test only) | M7.6.5, S6 (the exporter: S0a) | VNODE-542, VNODE-700 | [storage gaps](../specs/gaps/storage.md): "ChainDB iterators: one shared `IteratorEnv`" | a new exporter image that records the real ChainDB answers |
| The k = 2160 C2-soak RSS gate; replaying UTxO-bearing real preview blocks over `ExtLedgerState` (needs `neededTxInsForBlock` of a raw block); the full `TxOut` encoder for `GetUTxOWhole`; AVVM deletions for a non-empty Shelley-to-Allegra stash (DEFER-LOW) | M7.6.3, S6 (M7.4.25, M7.1.8, M7.3.15) | VNODE-697 | `docs/status/m7.6.3.toml`; [ChainDB and LedgerDB subsystem](subsystems/chaindb-ledgerdb.md) | the C2 soak; M7.4.25 |
| Forge block context over the pre-port ChainDB fragment (residual 1) | M7.6.9, S6 (m7.6.9a froze the deletion list and the callers) | VNODE-566, VNODE-734 | [block production gaps](../specs/gaps/block_production.md): "the block context comes from `mkCurrentBlockContext`" | ChainDB cutover |
| ChainDB snapshot runner and `intTryTakeSnapshot` (M7.6.7c); the args from the `TopLevelConfig` contract. M7.6.7b built the rest as a library: `open_db_internal`, the `ChainDB` and `Internal` records, `closeDB`, `addBlockRunner`, `ledgerDbTaskWatcher`, `launch_bg_tasks`, `withFuse`, `getIsValid`, `getChainSelStarvation`, `getHeaderStateHistory`, `waitForImmutableBlock` and the `switchTo` race fix, replayed through the records over 882 q-s-m cases (closes STOR-IV-1, CDB-04, RUN-8, STOR-IV-M4 and CDB-18 in library form; the node wiring is M7.6.9) | M7.6.7c, S6 (M7.3.17) | VNODE-558 | [ChainDB and LedgerDB subsystem](subsystems/chaindb-ledgerdb.md): the 6.7 sections | M7.6.4d (the snapshot policy and queue; the Cardano codec is 6.4c's); M7.3.17 |
| The node runs the ported ChainSel, background copy and GC; the legacy `_maybe_advance_immutable`, `advance_immutable` and 2k-capped `get_blocks` callers are deleted | M7.6.9, S6 (m7.6.9a froze the deletion list and the callers) | VNODE-566, VNODE-734 | [storage gaps](../specs/gaps/storage.md): "the pre-M7.6 ChainDB copies to the ImmutableDB inline" | the C2 cutover |
| The Praos nonce cache `praos_state.cache.json` is renamed in without an fsync: empty after 19 of 20 power cuts, and a fork switch after the restart could not compute the nonce. Retire it for the LedgerDB's `ChainDepState` (Haskell keeps no separate cache). A C2 entry gate: header validation does not go live while the cache is the nonce source | M7.6.9, S6 (the entry gate is `test_gate_no_nonce_cache`, m7.6.9a) | VNODE-710 | `infra/devnet/results/m7.0.14/README.md` caveat 1 (M7.0.14) | the cutover, before C2 |
| A storage `FsError` is logged ("Block process error") and the node runs on; Haskell's ChainDB runners are linked threads (`Background.hs:114`, `:143`), so the node exits 1 | M7.6.7b and M7.6.9, S6 (M7.2.8b ends the node on a storage failure in the block processors and the snapshot loop; the legacy ChainSel runner thread, a `sqlite3.OperationalError` from the StateStore and the non-storage catch-alls remain) | VNODE-711 | `infra/devnet/results/m7.0.14/README.md` caveat 2 (M7.0.14) | the runners on M7.8.16 linked threads; the legacy catch-alls deleted; the M7.0.14 run A re-run on the devnet |
| `mkPunishThisThread` throws to the calling OS thread, so each peer's block-fetch client must run in its own thread | M7.6.9 and M7.7.12, S6/S7 | VNODE-701 | [storage gaps](../specs/gaps/storage.md): "`mkPunishThisThread` targets the whole calling thread" | the block-fetch wiring |
| Block-fetch initiator queue without Haskell's byte budget | M7.7.12, S7 (the decision is ported in M7.7.10) | VNODE-567 | [networking gaps](../specs/gaps/networking.md): "the block-fetch client runs without Haskell's initiator budget" | the fetch decision bounds bytes in flight |
| `n2n_apps.py` (`mkApps`) and the per-connection TaskGroup runner; deleting the pre-M7.7.4b N2N handshake helpers that only test peers still use | M7.7.4d or M7.7.12, S7 | VNODE-460 | [networking gaps](../specs/gaps/networking.md): "the handshake channel stays registered, and initiators start on demand" | the next N2N survey |
| Offering N2N V16 when `ExperimentalProtocolsEnabled` is set (vibe offers V14 and V15, as a default 11.2.4 node) | M7.7.4, S7 | VNODE-460 | [N2N gaps](../specs/gaps/miniprotocols_n2n.md): "V16, TxSubmission inbound V2, Peras object diffusion and Leios are not offered" | config plumbing for the flag |
| Initiators start on demand, not eagerly | M7.7.3, S7 | VNODE-452 | [networking gaps](../specs/gaps/networking.md): same entry | the protocol runner |
| Shared range queue replaced by the M7.7.10 fetch decision (the decision loop, `FetchClientRegistry` and `KeepAliveRegistry` are a library since m7.7.12a; `_RangeTracker` is deleted at the cutover); its live differential against two Haskell nodes | M7.7.12, S7 | VNODE-567, VNODE-726 | [networking gaps](../specs/gaps/networking.md): "the m7.7.10 fetch decision is not yet the node's decision" | C2 wiring |
| Fetch-decision peer tiebreak for socket addresses (hashable's address instance; `Int` is the default) | M7.7.12, S7 | VNODE-567 | [networking gaps](../specs/gaps/networking.md): "the fetch decision's peer tiebreak hashes through a hook" | the decision loop's real peer type |
| Genesis fetch decision and the Peras-weighted fragment comparison | not scheduled (not in 11.2.4) | none | [networking gaps](../specs/gaps/networking.md): "the m7.7.10 fetch decision … ports no Genesis or Peras branch" | a node release that enables them |
| Transactions pulled over N2N tx-submission reach the M7 mempool, which rejects them all | M7.8.9, S8b | VNODE-573 | [N2N gaps](../specs/gaps/miniprotocols_n2n.md): "transactions pulled over tx-submission reach a mempool that rejects them all" | M7.8.9 |
| Tx-submission responder on duplex outbound connections; `TxSubmissionInitDelay` and `TxSubmissionLogicVersion` threaded through | M7.7.12, S7 | VNODE-567 | [N2N gaps](../specs/gaps/miniprotocols_n2n.md): "the tx-submission inbound waits 60 s after MsgInit" | C2 wiring |
| `TxSubmissionLogicV2` (a V2 config runs V1) | M7.7.11, S7 | VNODE-557 | [N2N gaps](../specs/gaps/miniprotocols_n2n.md): same entry | after M7.7.12 |
| Interim `WireGenTx`/`WireGenTxId` (envelope and TxId only) | M7.1.13, S1 | VNODE-543 | [N2N gaps](../specs/gaps/miniprotocols_n2n.md): "decoded only as far as their envelope and TxId" | the GenTx codecs |
| NET-18 packet capture | M7.7.6, S7 | VNODE-474 | [N2N gaps](../specs/gaps/miniprotocols_n2n.md) | a devnet run under the lock |
| New chain-sync client wired in; strict Shelley-era header decoders registered in production | M7.7.12, S7 | VNODE-567 | [networking gaps](../specs/gaps/networking.md): "the m7.7.8 chain-sync client is not yet the node's client" | C2 wiring |
| The M7 chain-sync and block-fetch servers (m7.7.7b/c) and block-fetch client (m7.7.9b) replace the live ones; the legacy servers, `BlockFetchClient`, `run_block_fetch_pipelined` and the lenient codecs are deleted; the client gets a `TVar` control message (it polls every 50 ms meanwhile); ChainDB `getPoint` and `getSerialisedHeaderWithPoint` filled | M7.7.12, S7 | VNODE-567 | [networking gaps](../specs/gaps/networking.md): "the live chain-sync and block-fetch message codecs accept points and tips that Haskell rejects" and the block-fetch client entries | the C2 cutover |
| The servers follow `SelectedChain`; 11.2.4 serves `TentativeChain` with diffusion pipelining | M7.7.12, S7 (with M7.6.9) | VNODE-567 | [consensus gaps](../specs/gaps/consensus.md): "Praos mode only: no Genesis mode, GSM, Peras behaviour, block-diffusion pipelining or checkpoint enforcement" | the tentative header on the live path |
| Dijkstra `blockMatchesHeader`, and Byron and Dijkstra `estimateBlockSize`, fail closed (Byron `blockMatchesHeader` answers since M7.3.8d; the Byron receive path is the wave O row for M7.7.9) | M7.7.9 (Byron), the Dijkstra upgrade track | VNODE-590 | [networking gaps](../specs/gaps/networking.md): "block-fetch client: Byron and Dijkstra pairs fail closed" | the Byron consensus block |
| Chain-sync header validation and invalid-block checks | M7.7.13, S7 | VNODE-574 | [networking gaps](../specs/gaps/networking.md): same entry | after the C2 train (M7.7.12) |
| Devnet checks: chain-sync client (m7.7.8, the vibe half after m7.7.12; the Haskell half is captured), block-fetch refetch from another peer (7.4a, LIVE-1/LIVE-10), N2C listener (8.1b), forge block context (8.5b), the legacy chain-sync server soak (7.7.7d: no `RolledBackPastIntersection`, `InvalidRollForward` or `StMustReply` time-outs in the Haskell logs), N2N responders on demand (7.7.4c: `n2n_both_ways.sh` past 3373 s), vibe-forged Conway blocks adopted (8.8a), the KES-period run past `kesEndPeriod` (8.15a, closes CPH-14 and FORGE-5) | lanes S7, S8a, S8b | VNODE-496, VNODE-671, VNODE-668, VNODE-579, VNODE-716, VNODE-460, VNODE-723, VNODE-724 | the gap entries above; `docs/status/m7.7.8.toml`; [mempool gaps](../specs/gaps/mempool.md): "Capacity: twice a block body less the overhead" | a devnet run under the lock |
| Shutdown on SIGTERM closes the event loop with the legacy tasks still pending (`Task was destroyed but it is pending!` for `shared-block-processor`, `snapshot-loop`, `cs-server-*`; seen at 2 of 3 stops in the M7.7.7e `relay-restart` run, which passed): Haskell's `ResourceRegistry` closes every forked thread before it exits | M7.7.12 (the peer manager and the legacy servers), M7.6.9 (the snapshot loop), S7/S6 | VNODE-735 | `infra/devnet/results/m7.0.12/vibe-7.7.7e/README.md` | the legacy paths' deletion |
| The 24 `itGoldenToJSON` ledger-api query goldens (strict xfails, EVID-5) | M7.8.13, S8a | VNODE-556 | `tests/conformance/divergences/ledger-state.toml` | S8a's LSQ result codecs |
| The LSQ server (built in m7.8.12b) wired into the N2C mux, `network/local_statequery*.py` deleted; the era-level answers; `DebugLedgerConfig` | M7.8.12 wiring (S8a), M7.8.13, M7.4.27 (DEFER-LOW) | VNODE-546, VNODE-556, VNODE-584 | [N2C gaps](../specs/gaps/miniprotocols_n2c.md): "LocalStateQuery fails closed on the queries vibe cannot answer yet" | the ChainDB cutover; M7.8.13 (the Shelley result codec for the golden-covered queries is a library since m7.8.13a; 24 constructors are left to later parts) |
| LedgerDB snapshots for the Cardano block, what is left after M7.6.4c (the Cardano `SnapshotCodec` through `initialize` and a Haskell database opened in place): 6.4d, `tryTakeSnapshot`, `SnapshotPolicy`/`defaultSnapshotPolicy`, `SnapshotRequestQueue`, `ConfiguredSnapshotPolicy` and `sanityCheckSnapshotPolicyArgs` (Snapshots.hs:535-1000, V2.hs:357-441); 6.4e, the sqlite store restore | M7.6.4d, M7.6.4e, S6 | VNODE-730 | [ChainDB and LedgerDB subsystem](subsystems/chaindb-ledgerdb.md) | after M7.6.4c |
| The Cardano ChainSel config on the live path; `mkAddFetchedBlock` with the Cardano pipelining punishment; the ledger half of CDB-01 | M7.6.9, M7.4.25, S6 | VNODE-731 | [consensus gaps](../specs/gaps/consensus.md) | the era ledgers, then the C2 cutover |
| cardano-cli 11.2.4 against the running vibe node: the transcript differential (`n2c_cli --diff`, 53 strict xfails in `n2c.toml`, N2C-16; the wave O integration deleted the 4 GenTx-payload rows that M7.1.13's codecs pass) and the Haskell half of the handshake differential (EVID-1). vibe holds a version-query connection 20 s after `MsgQueryReply`; 11.2.4 closes it at once (no verdict change) | M7.8.17, M7.8.1, S8a | VNODE-728, VNODE-727 | [N2C gaps](../specs/gaps/miniprotocols_n2c.md): "after `MsgQueryReply` the node closes the connection at once" | the N2C wiring (8.10b, 8.12, 8.13); a devnet capture |
| LocalTxMonitor: a live session with transactions in the mempool and the `cardano-cli query tx-mempool` differential; `MsgAcquired` carries the interim ledger's slot | M7.8.11, M7.8.9, S8a/S8b | VNODE-732 | [N2C gaps](../specs/gaps/miniprotocols_n2c.md): the LocalTxMonitor entry | a devnet run; M7.8.9 |
| The live N2C bad-prefix differential (a wrong head followed by silence closes the connection at once); prefix checks inside the payloads consensus decodes | M7.8.2, S8a | VNODE-729 | [N2C subsystem](subsystems/miniprotocols-n2c.md#prefix-checks-m782b) | the N2C wiring and a devnet run |
| Local chain-sync: `chainSyncBlocksServer` composed from the m7.7.7b server, registered as mini-protocol 5, the pre-M7 local chain-sync deleted; the differential against the live session (captured) | M7.8.14b, S8a | VNODE-562 | [N2C gaps](../specs/gaps/miniprotocols_n2c.md): "local chain-sync's `header` is `any`" | the ChainDB cutover |
| LocalTxSubmission wired into the N2C mux; per-era `ApplyTxError` payloads; other-era `GenTx` envelopes (`matchTx` re-decode) | M7.8.10b (S8a), M7.4.21, M7.8.9 | VNODE-531, VNODE-573 | [N2C gaps](../specs/gaps/miniprotocols_n2c.md): "LocalTxSubmission's `rejectReason` is `int`" | the cutover; M7.4.21; `matchTx` decided 2026-12-25 (re-decode over N2C and N2N): the hard fork dispatch is a library since m7.8.9a (VNODE-717), the per-era `GenTx` codecs come with M7.1.13, live at C2 |
| `Result_Byron` and the minimal `ByronGetUpdateInterfaceState` | M7.4.27, S4 (DEFER-LOW) | VNODE-584 | [N2C subsystem](subsystems/miniprotocols-n2c.md#localstatequery-result-codecs-m7812a) | Byron ledger |
| `serialise` and sop-extras vendored read-only, so the transcribed texts are checked | M7.0.1 follow-up, S0 | VNODE-437 | [N2C gaps](../specs/gaps/miniprotocols_n2c.md): "the LocalStateQuery `result` is `any`" | can start now |
| Mempool hard timeout judged after validation | M7.8.7, S8b (kept) | VNODE-551 | [mempool gaps](../specs/gaps/mempool.md): "the hard timeout is checked after validation" | kept by decision (2026-12-24) |
| The M7 mempool opened in the node fails closed: it rejects every transaction | M7.8.7c, S8b | VNODE-551 | [mempool gaps](../specs/gaps/mempool.md): "the M7 mempool fails closed in the node until the Cardano instance lands" | M7.8.9 (VNODE-573) |
| The mempool follows an interim ledger at Origin, not the LedgerDB tip (MEMP-3, RUN-M2), and takes its capacity from the config's protocol parameters (MEMP-6) | M7.8.9, S8b | VNODE-573 | [mempool gaps](../specs/gaps/mempool.md): "the node's mempool does not follow the LedgerDB tip yet" | M7.8.9 |
| Mempool timeouts and `MempoolCapacityBytesOverride` from the node configuration (defaults meanwhile) | M7.2.9 follow-up, S2 | VNODE-587 | [mempool subsystem](subsystems/mempool.md) | a config field for them |
| N2N transactions with a short signature: Haskell fails the `GenTx` decode and disconnects; vibe's interim codec decodes them and the mempool rejects them, with no disconnect | M7.1.11, M7.1.15, S1 | VNODE-526, VNODE-561, VNODE-543 | [N2N gaps](../specs/gaps/miniprotocols_n2n.md): "tx-submission transactions are decoded only as far as their envelope and TxId" | the real `GenTx` decoders (M7.1.13) |
| Mempool and FIFO locks survive one asynchronous throw, not two; the STM commit is safe at CPython's delivery points only | vibe.core (kept), S8b | VNODE-641 | [mempool gaps](../specs/gaps/mempool.md): "the state and FIFO locks are masked brackets that survive one throw, not two" | kept |
| The GenTxId goldens of VNODE-551's acceptance | M7.8.7c or M7.8.9, S8b | VNODE-551, VNODE-573 | same entry | the GenTx codecs, M7.1.13 (VNODE-543) |
| Byron `verifyBlockIntegrity` for ImmutableDB validation: the library is done (M7.3.8d, `consensus.byron.integrity`); a Byron block without a matching CRC fails closed until the storage call sites pass it a `ByronBlockConfig` | library M7.3.8d (S3a); wiring M7.2.7b (S2) | VNODE-747 | [storage gaps](../specs/gaps/storage.md): "ImmutableDB validation fails closed until the block integrity check lands" | M7.2.7b wires it (S1/S3/S5 wave O table) |
| Forge at a Byron tip in the forge slot (residual 2) | M7.4.27, S4 (DEFER-LOW) | VNODE-584 | [block production gaps](../specs/gaps/block_production.md) | Byron ledger |
| Legacy chain-sync server (the ImmutableDB streaming and the initial `RollBackward`s repaired by M7.7.7e, VNODE-735; verified by the seed-7 devnet battery, 5 of 6 scenarios ok, see `infra/devnet/results/m7.0.12/vibe-7.7.7e/`; `relay-bridge` waits for M7.7.12's chain-sync from every upstream peer, NET-7): a missing block closes the connection, not the node; the ImmutableDB is read under the follower view lock; the legacy block-fetch server answers `MsgNoBlocks` where Haskell's throws; the ImmutableDB tip is read in two calls and before the VolatileDB path (spurious `MsgNoBlocks` or `MsgAwaitReply` in a race); the end-point slot check and the Byron EBB-tip case; Byron headers without Byron's context, now reachable from genesis on Byron chains (preprod, mainnet; not the devnet) | M7.7.12 (the server), M7.6.9 (the file), S6/S7 | VNODE-716, VNODE-735 | [networking gaps](../specs/gaps/networking.md), the M7.7.7d entry | the C2 cutover |
| Tx-submission outbound (`txSubmissionOutbound`, a library since m7.7.11a) swapped into the live initiator bundle; a `TVar` control message | M7.7.11b, M7.7.12, S7 | VNODE-722 | [N2N gaps](../specs/gaps/miniprotocols_n2n.md), the m7.7.11a entries | after M7.8.9 and M7.7.12 (C2 train) |
| N2N driver pushes its unread trailing bytes back to the ingress queue at a clean end (`pushBackIngressQueue`); initiators' `StartEagerly` and the end-of-run `UnexpectedIngress` check | M7.7.4d (S7), M7.7.3 | VNODE-460, VNODE-452 | [networking gaps](../specs/gaps/networking.md): "vibe starts N2N responders eagerly" | the per-connection runner |
| TPraos-era forging (`forgeTPraosFields`, `tpraosCheckCanForge`); the records raise `NotImplementedError` naming m7.8.8b | M7.8.8b, S8b | VNODE-723 | [block production gaps](../specs/gaps/block_production.md) | M7.8.8b |
| The forge loop's interim `forge_era` and `forge_block` adapter (the loop holds no ticked HFC ledger state; two `praos_shared_block_forging` ports; slotsPerKESPeriod read from `NodeConfig` and from the genesis, the same file in the node). `forge_era` is right only while gates 3 and 4 skip slots outside the tip's epoch | M7.8.15, S8b | VNODE-579 | [block production gaps](../specs/gaps/block_production.md): the adapter entry | the `forkBlockForging` port drives the hard fork record |
| Forged blocks take typed `ShelleyValidatedTx`s, and `rematchValidatedTxs` re-decodes a tx of another Shelley-based era (it raises meanwhile; Haskell forges no block either) | M7.8.9, M7.1.13, S8b/S1 | VNODE-723, VNODE-543 | [block production gaps](../specs/gaps/block_production.md) | the GenTx codecs |
| `TraceForgeEvent` reason texts checked against a Haskell emitter; `TraceNoLedgerState`, `TraceForgeTickedLedgerState`, `TraceForgingMempoolSnapshot`, `TraceForgedInvalidBlock` and `TraceAdoptionThreadDied` emitted; `Forge.StateInfo` and the KES metrics | M7.8.15 later parts, S8b | VNODE-724 | [block production gaps](../specs/gaps/block_production.md): the `TraceForgeEvent` entry | FORGE-1, MEMP-5, FORGE-4 |
| The preview sync-only node runs without the legacy Praos and stake oracle files (deleted by m7.8.18a) | preview deployment, S8b | VNODE-725 | the m7.8.18a PR | decided 2026-12-26 (both reads removed now): no preview redeploy before M7.6.9 unless Elder asks |
| Devlog pages without a `mkdocs.yml` nav entry: `2026-12-26-m7-6-4c-cardano-snapshot-codec.md`, `2026-12-25-storage-failure-exit.md` (the devlog index links them; review nits) | the coordinator, docs | none | this table | a nav line each under Development Log |
| `vibe.core.resource_registry` `_run_watcher` with `w_initial=None` reads with the default `max_retries=1000`, so it raises `RuntimeError` after about 1000 retries where STM `retry` blocks without bound; `ledger_db_task_watcher` works around it with a sentinel initial fingerprint | M7.8.16, S8 | VNODE-660 | [storage gaps](../specs/gaps/storage.md): "the ported ChainDB background tasks take explicit effects, codecs and a lock-based `cdbChain`" (the task watcher) | `resource_registry` passes `max_retries=stm.BLOCKING` on the first read |
| `FollowerEnv._wake` calls `call_soon_threadsafe` without catching `RuntimeError` for a closed loop (`chain_sel_types._wake_all` does), and each timed-out or cancelled `ChainVar.wait_async` leaves its waiter registered until the next `cdbChain` write, which would then raise inside `ChainVar.write` on the runner or copy thread (review nit; unreachable until 6.9 wires `waitForImmutableBlock` and followers on per-connection loops) | M7.6.5b (follower_impl), M7.6.7 (chain_sel_types), S6 | VNODE-542, VNODE-558 | this table | before 6.9: catch `RuntimeError` in `_wake`; drop the waiter on timeout or cancel |
| `test_gate_boot_through_open_db` stays a strict xfail: `impl.open_db` exists, the legacy symbols are still defined | M7.6.9, S6 | VNODE-566 | `c2_cutover_manifest.toml` | 6.9 deletes the legacy symbols |
| The ChainDB record's `chain_sel_async` raises `NotImplementedError`: the LoE and `ChainSelReprocessLoEBlocks` are not ported (plan §7.2) | not scheduled | none | rework plan §7.2 | the LoE is ported |
| ChainDB tests (review nits): no test pins `waitForImmutableBlock`'s `>=` boundary (Query.hs:517-519; a target at the copied ImmutableDB tip slot); the `switchTo` race regression relies on a fixed `t.join(0.3)` window (it can pass by accident on the base code under load, never fail falsely) | M7.6.7, S6 | VNODE-558 | this table | the next edit of `chain_db/test_impl.py` |
| Devnet checks, M7.6.7b: the M7.0.14 run A re-run (needs the node to boot through `open_db`, 6.9); a kill-cycle restart with more than k volatile blocks (here only the library reopen over k+3 blocks); `waitForImmutableBlock` served to the ledger peers' `getImmutableBlockPoint` (Node.hs:626-641, wired at 6.9) | S6, S0b | VNODE-558, VNODE-711 | [ChainDB and LedgerDB subsystem](subsystems/chaindb-ledgerdb.md): the 6.7b section | the 6.9 cutover; a devnet run under the lock |
| ~~A corrupted, non-bytes table value in a tables file: `read_incremental` maps only `DecoderError` to `ReadFailed`, so `initialize` stops where Haskell deletes the temporary snapshot and tries the next (API.hs:626-630), unless M7.1.8's CBOR `TxOut` decoder raises `DecoderError` on it (not checked; review nit). L11 itself, a well-formed CBOR `TxOut` in the tables, loads since M7.1.8 (its strict xfail was deleted when M7.6.4c merged onto main). 11.2.4 and Mithril write MemPack only~~ Done (M7.1.8 status refresh, branch `m7.1.8b-value-txout-status`): damage L12 (`ledger_snapshot_cases.L12`, 14 values that are neither MemPack bytes nor a `TxOut`) is `ReadFailed` through `load_snapshot` for each, and through `initialize` (3 of them) the temporary `1812` is deleted, traced, and `1293_db-analyser` replays to Haskell's 1812 header state (API.hs:634-639); a decoder raising anything but `DecoderError` fails all 17 tests | M7.1.8 value-txout, S1 | VNODE-511 | [storage gaps](../specs/gaps/storage.md): the CBOR-TxOut entry (closed by M7.1.8) | done |
| Test only, no verdict: damage L12 (a corrupted table value) is transcribed from the Haskell decoders (`decShareCBOR`, `decodeBabbageTxOut`, `decodeTxOut`); `test_ledger_snapshot_container.py` runs L1-L11 through the pinned ledger oracle, not L12 | M7.1.8 value-txout, S1 (oracle lane S0a) | VNODE-511 | `ledger_snapshot_cases.py` docstring | the ledger-oracle image is available again (Docker) |
| `read_incremental` (`snapshots.py`) turns only `DecoderError` into `ReadFailed`: a typed decoder raising another exception (for example `UnsupportedEra` for a Dijkstra telescope, where Haskell has a Dijkstra arm) stops `initialize` instead of skipping the snapshot; no 11.2.4 network or committed snapshot reaches it | M7.6.4, S6 | VNODE-730 | this table | Dijkstra support / an upgrade-track era addition |
| A restore holds about two copies of the UTxO at its peak: `_Tables.__init__` does `dict(values)` (`v2/in_memory.py`), and the `cardano_snapshot` docstring says only the handle holds it (memory only) | M7.6.4 (6.4b/6.4e), S6 | VNODE-730 | this table | memory work on `in_memory.py`, or the 6.4e store restore |
| `cardano_snapshot_get_tip` detects Origin with `getattr(pt, "slot", None)`, not an `Origin` check, so an unexpected shape reads as Origin instead of raising (review nit) | M7.6.4, S6 | VNODE-730 | this table | the next edit of `consensus/ledger/snapshot.py` |
| Devnet checks, M7.6.4c: after 6.9, open in place a stopped 11.2.4 devnet node's `db/` (its unsuffixed snapshots at the policy's slots) and check vibe's `InitLog` names the snapshot Haskell would pick and the replay reaches its ImmutableDB tip; the reverse, an 11.2.4 node restarted on a `ledger/` vibe wrote with `cardano_snapshot_codec`, traces `InitFromSnapshot` and agrees on the tip; an opt-in local run of a fresh preview Mithril snapshot through `open_db` (`VIBE_PREVIEW_SNAPSHOT`, not written); the snapshot cadence and trim against a Haskell node's `ledger/` (6.4d) | S6 | VNODE-730 | `docs/development/devlog/2026-12-26-m7-6-4c-cardano-snapshot-codec.md` | the 6.9 cutover; 6.4d; a devnet run under the lock |
| `HardForkBlock` has no `get_header()`: the extended ledger, `ReapplyOnlyEraLedger` and the forker's tick call it, so the 6.9b codec decodes into `HardForkDbBlock`, a subclass adding `getHeader` (Block.hs:58-60), whose dataclass `__eq__` never equals a `HardForkBlock` with the same fields (review nit; nothing compares blocks by value) | M7.7.12b (addFetchedBlock), else the M7.6.9 cutover, S7/S6 | VNODE-567 | this table | `HardForkBlock.get_header`; then `HardForkDbBlock` collapses into it |
| Forged blocks carry no envelope bytes (`forging.py` builds `HardForkBlock(era, blk)`), so `HardForkVolatileCodec.encode_disk` and `get_binary_block_info` raise `ValueError` for them | M7.6.9 cutover, with the M7.8 forge owner, S6/S8b | VNODE-566 | this table | the cutover wires the forge loop to `addBlockAsync` |
| `ChainSelSink` hand-builds its `TopLevelConfig` (`_devnet_top_level_config`) and hand-assembles the ChainSel CDB, LedgerDB and VolatileDB, a minimal `openDBInternal`; its ledger half is the reapply-only placeholder (from db-analyser's slot-0 snapshot; `digests()` raises), and the premise test never compares slot 0's pool distribution with epochs 1 and 2 (review nit; equal on the frozen chain) | M7.3.16 (`pinfo_config`), M7.6.7b's `open_db` (merged), M7.4.25, S6 | VNODE-566, VNODE-731 | [ChainDB and LedgerDB subsystem](subsystems/chaindb-ledgerdb.md): the 6.9b section | M7.3.16; the sink moves onto `open_db`; M7.4.22/M7.4.25 |
| `blockdiff.vibe_err_path` inserts an era name after any exception with an int `.era`, not only the three FromEra constructors the oracle's `extErrPath` handles (Ledger.hs:648-665; review nit, no such class on the block path today) | M7.6.9, S6 | VNODE-566 | this table | gate it on the FromEra class names |
| Devnet checks, M7.6.9b: 20 `kill -9` and LazyFS power-loss runs with the nonce from the LedgerDB and no cache file, each followed by a post-restart fork switch giving Haskell's nonce (VNODE-710, RUN-M1); an 11.2.4 node block-fetching from vibe across the immutable boundary; the 0.11 block differential with forks deeper than 1 and body mutations on a devnet-produced chain dir, then the 5-day C2 soak; the first cutover boot on the preview host's database | S6, S0b (m7.int.c2) | VNODE-566, VNODE-710 | [ChainDB and LedgerDB subsystem](subsystems/chaindb-ledgerdb.md): the 6.9b section | the cutover's `open_db` boot on m7.int.c2 |

#### S1/S3/S5

Wave G (PR #265). Each lane keeps a "Held for later" table on its subsystem page, with the reason, the owner card and what unblocks each item: [S1](subsystems/serialization.md#held-for-later-s1), [S3a and S3b](subsystems/consensus.md#held-for-later-s3a-and-s3b) and [S5](subsystems/plutus.md#held-for-later-s5). The part cards, the planned parts with no card, the ledger-oracle image queue, the Backlog cards and the untriaged Phase 1 gaps are in [Split parts and held work](#split-parts-and-held-work-2026-12-24) above.

Wave H (M7.1.12a, M7.3.8c, M7.3.13b, M7.3.14a on vibe; M7.1.4d and M7.1.4e on the pycardano and cbor2 forks).

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| `forge/block.py` builds and hashes its own block body (a duplicate of the M7.1.12a constructor and body hash) | M7.8.8 shelley-block-forging (S8b) | VNODE-679 comment | `gap-analysis.md` P1 "Body hash" / "Forged block body not segregated"; `dependency-audit.md`; `how-it-works/block-production.md` | M7.8.8 switches the forge to `mk_alonzo_block_body` |
| Strict Conway tx-part decoders inside the block body: done in wave K (M7.1.12b registers Conway's `TX_PARTS`; the three `Block_Conway` divergence entries are deleted) | M7.1.12b (S1) | VNODE-719 | `gaps/serialization.md` "block-body transactions are kept as their parts' original bytes" (Conway closed) | done |
| ~~Rest of M7.1.12 (wave K): the full-preview-history C2 gate (0 decode failures, every header hash equal to Haskell's ImmutableDB index hash, the previously failing 4,985-block set, the full-history decode benchmark) and `docs/status/m7.1.12.toml`. The TxId gate on the fixture chunks and `from_txs` over typed txs are done (M7.1.12b)~~ Done in wave R for preview (M7.1.12, branch `m7.1.12-block-body-integrity-forge`): every block of a preview ImmutableDB (chunks 00000-20780, 3,558,963 blocks, tip slot 89,771,093) decodes strictly with 0 failures, every header hash is its secondary-index entry's and db-analyser 11.2.4's, every block passes `verify_block_integrity` and re-encodes to its bytes, and every per-era counter and digest equals db-analyser's; `docs/status/m7.1.12.toml` written. The previously failing 4,985-block bootstrap set was never listed in the repository: the 0-failure walk covers whatever part of it lies at slots up to 89,771,093. The benchmark is row "Speed, no verdict" below (M7.1.14) | M7.1.12 (S1) | VNODE-534 (part card VNODE-719) | `tests/conformance/vectors/serialization/preview-history/summary.json`; `test_header_preview.py` | done; the preprod and PV 11 remainder is the wave R row below |
| Strict Shelley to Babbage tx-part decoders | M7.1.15a pre-conway-tx-decoders (S1) | VNODE-721 | same gap entry; `ledger/eras/block.py` `_TX_PARTS_OWNER` | done in M7.1.15a (registered at import) |
| Node behaviour when Haskell's `alignedValidFlags` throws (unsorted or repeated IsValid indices: the strict block value is bottom, and `mk_shelley_block` raises `AlignedValidFlagsError`) | M7.2.2 imm-validate-open, M7.2.7 imm-cutover, M7.4.22 bbody-ledgers-api, M7.7.9 blockfetch-client | VNODE-679 comments | `gaps/serialization.md` IsValid entry | those modules measure Haskell's reaction (oracle or devnet) |
| Swapped-body verdict against a live 11.2.4 devnet node | devnet lane (M7.0.6) | VNODE-646 comment | PR #264 body; `development/subsystems/consensus.md` | a devnet run |
| Wire `verify_block_integrity` into the ImmutableDB (`integrity_unavailable`) and VolatileDB (`cardano_check_integrity`) | M7.2.2 imm-validate-open, M7.2.7 imm-cutover (S2) | VNODE-646 comment | `gaps/storage.md` (two entries) | the storage modules wire it |
| Receive-path body check (CPH-M1) and the BBODY body-size check | M7.7.9 blockfetch-client, M7.4.22 bbody-ledgers-api | VNODE-646 comment | PR #264 "Not done here"; `pipelines/block-production-validation.md` | those modules call `block_matches_header` / BBODY |
| ~~`docs/status/m7.3.8.toml` (whole-module status)~~ Done in wave X (branch `m7.3.x-status-closeouts`): written as `merged`, with one evidence entry per part (3.8a-d, PRs #248, #253, #266, #286); the open acceptance items are the wave X rows below | M7.3.8 (S3a) | VNODE-570 | `docs/status/m7.3.8.toml` | done |
| TPraos Praos-view and envelope validation for Shelley to Alonzo headers | M7.3.18 tpraos-validation | VNODE-646 comment | `consensus/shelley/block.py` `get_header` docstring | M7.3.18 lands |
| `getHeader` of a raw `CardanoBlock` in `consensus.ledger.extended._get_header`: done for the Shelley-based eras in M7.3.8e (branch `m7.3.8e-getheader-cardano-block`; the era block decoded at `eraProtVerLow`, then `mkShelleyBlock` and the combinator's `getHeader`; a decoded `HardForkBlock` without `get_header()` goes through the same combinator `getHeader`, Byron included). Held: a raw **Byron** `CardanoBlock` raises `ByronBlockNotSupported`, because its decode needs the Byron codec config's epoch slots, which `_get_header` is not given (the Byron ledger is DEFER-LOW too) | M7.4.27 (DEFER-LOW, S4) | VNODE-584 (VNODE-646 / VNODE-680 for the done part) | 3.8e gap entry in `gaps/consensus.md`; `extended._get_header` docstring | the Byron ledger lands and the extended ledger is handed the Byron codec config |
| M7.3.14b: start the node from the snapshot `HeaderState`; delete the nonce bootstrap in `sync/mithril.py`, `node/run.py` and the praos diagnostics; live protocol-state check | M7.3.14b (S3b) | VNODE-523 | 3.14a gap entry in `gaps/consensus.md`; `development/subsystems/consensus.md` "Left:" | after M7.2.7 and M7.8.7 |
| Cross-era-boundary HFC ledger tick (`EpochInfo` of the unextended state, `TransitionInfo` of the extended one) has no Haskell vector; two mutations survive | ledger lane (pre-Conway `PParams`/governance state), then S3b adds the test | ledger lane card | 3.13b gap entry in `gaps/consensus.md` | Babbage `singleEraTransition` (pre-Conway pparams) decodes |
| M7.3.13c: devnet wrong-era block check | M7.3.13c (S3b, m7.int.c2) | VNODE-516 comment | 3.13b gap entry; `development/subsystems/consensus.md` | the C2 devnet run |
| Era ledger registration (the Conway `ShelleyBlock` ledger in `era_ledger`) | ledger glue, M7.4.25 | M7.4.25 card | 3.13b gap entry; `ledger.py` `NotImplementedError` message | M7.4.25 lands |
| TPraos tick and ledger view; `tpraosInitialNonce` for the Byron-to-Shelley translation | M7.3.18 tpraos-validation | M7.3.18 card | 3.13b gap entry; `protocol.py` / `ledger.py` messages | M7.3.18 lands |
| Babbage ledger view (the pre-Conway governance state cannot be decoded, so the Babbage replay was dropped) | ledger lane (pre-Conway `PParams`/governance state) | ledger lane card | 3.13b gap entry; test comment | pre-Conway governance state decodes |
| `snapshot_codec` reader becomes a consumer of `consensus.ledger.snapshot`; re-own the two `ledger-state.toml` entries (`test_a_malformed_ann_tip_is_refused`, `test_a_malformed_peras_state_is_refused`) | ledger lane, M7.4.19 | M7.4.19 card | 3.14a gap entry; PR #262 body | the ledger lane switches to it |
| Live use of tick-then-apply (ChainDB cutover) | M7.6.9 | M7.6.9 card | 3.13b gap entry; architecture doc | the C2 cutover |
| Byron `ExtLedgerState` / `AnnTip` (`TipInfoIsEBB`) | M7.4.27 byron-ledger-pbft (DEFER-LOW) | existing Byron card | `consensus.toml` CDDL entry; `byron-deferred.toml` | Byron codecs land |
| Dijkstra `ExtLedgerState` | upgrade track | VNODE-598 | `consensus.toml` | the upgrade track |
| ~~Repin vibe onto the merge commits of pycardano#23 and uplc#23 (the cbor2 6.3.0.post1 bump). The release is out and vibe branch `m7.1.4d-refuse-like-haskell` pins the two PR heads (`0890d5b`, `2e35233`)~~ Done in wave S's catch-up with `main`: both fork PRs merged, and vibe pins their merge commits (pycardano `d90657b`, uplc `a87125d1`; the same trees as the PR heads) | vibe branch `m7.1.4d-refuse-like-haskell` | VNODE-686 | `pyproject.toml`, `vendor/pins.toml`; VNODE-686 comment | Elder merges pycardano#23 and uplc#23 |
| The pycardano fork's macOS CI jobs on pycardano#23 were cancelled before they ran ("not acquired by Runner", GitHub runner capacity), so only one macOS run passed; the ubuntu jobs and uplc#23 are green. Elder's call of 2026-12-26: sidestep it for now and look into it in a few days | pycardano fork lane | none | this row; the wave S PR body | someone re-runs or reworks the fork's macOS matrix, from 2026-12-29 |
| ~~The rest of the VNODE-686 repin, after wave O (PR #286) lands: the 6.3.0.post1 pin carries fork PRs #20 to #22 too, so once `main` has #286's fork-vector and mutation-base changes, this branch's merge of `main` deletes about 102 strict xfails that then XPASS (every one a verdict that now agrees with Haskell: the 1489-asset bound, Babbage PlutusV3 and null-key outputs, deep Plutus data and native scripts, reference tags) and updates the checks that change at the repin (13 native-script and tag mutant checks in `test_tx_wits.py` and `test_pre_conway_native_scripts.py`, four counts and mutants in `test_conway_block.py`, the standalone-output text test, and #286's `test_dijkstra_gentx.py` tally, whose 50 "inherited" rows of Plutus data nested past 400 levels now agree, so its `inherited == 50` becomes 0), and marks the older "null denominator" gap entry and its M7.1.4d bullet in `gaps/serialization.md` closed by the 6.3.0.post1 entry. Measured on a local merge of this branch with #286 (no verdict disagreement in the ledger and serialization tests)~~ Done: #286 itself repinned onto fork main 796d8a8 and deleted those strict xfails and updated those checks, so wave S's catch-up with `main` found nothing left to delete; the ledger and serialization tests pass on the merge with no XPASS | vibe branch `m7.1.4d-refuse-like-haskell` | VNODE-686 | VNODE-686 comments (2026-12-26) | #286 merges and this branch merges `main` |
| Text only, script references: Haskell wraps the inner error as `Script: DecoderErrorDeserialiseFailure "Script" (...)`; pycardano gives the inner text alone | pycardano fork lane | VNODE-686 | pycardano PR #19 body; `test_refuse_like_haskell.py` comment | nested decode errors carry offsets |
| Text only, tags inside tag 30: a malformed tag's own error comes first because decoding is bottom-up | pycardano and cbor2 fork lanes | VNODE-686 | pycardano PR #19 and cbor2 PR #4 bodies; cbor2 versionhistory | tag-30 contents are decoded top-down |
| Text only, tag 55799 (or any unexpected tag) outside rationals: the field refuses with its own text, not cborg's ("expected word", "expected bytes", ...); around the outputs a `TypeError` escapes `from_cbor` | pycardano fork lane | VNODE-686 | pycardano PR #19 body; `_UNEXPECTED_TAG_TEXT` in `test_refuse_like_haskell.py`; VNODE-686 comment | field decoders give cborg's type-error texts and raise `DeserializeException` |
| ~~Byte strings inside genesis delegation and MIR certificates, and pre-Conway update proposals (`PParamsUpdate`; the 55799 sweep's only 4 disagreements, all in Babbage update proposals)~~ Done in wave O (M7.1.4e repin onto pycardano fork main 049db84, branch `m7.1.4e-pre-conway-decode-coverage`): fork main's `PENDING_VERDICT` is empty, and the fork's 1207 pre-Conway rows (66 genesis delegation, 156 MIR, 481 update proposals among them) agree through vibe's era decoders. | M7.1.4e (pycardano PR #18) | VNODE-687 | `PENDING_VERDICT` in `test_haskell_oracle_conway.py`; pycardano PR #19 body; VNODE-686 comment | pycardano PR #18 merges |
| Version 12 and later accept indefinite byte and text strings; unreachable in pycardano, which decodes at most version 11. vibe's own version-12 decoder (m7.1.13b, `ledger/eras/dijkstra/tx.py`) now covers the Dijkstra `GenTx` envelope; the transaction inside still goes through Conway's decoder, so Dijkstra-only indefinite strings are the residual below | upgrade track | VNODE-686 | `_strict.DEFINITE_BYTES_UNTIL` and `definite_text` docstrings; pycardano PR #19 body | the upgrade track raises `MAX_DECODE_PROTOCOL_VERSION` |
| MIR-map credential error texts (Haskell names the role, `(Int,(Credential Staking))`, and its wrong-size text is `decodeHash`'s); verdicts already match | pycardano fork lane (credential class) | VNODE-687 comment (Elder to decide card or comment) | fork `test_haskell_pre_conway.py` `TEXT_NOT_MATCHED`; pycardano PR #18 body | the credential class gets role-named decode texts |
| ~~Drop the local indefinite-bytes check on MIR credentials~~ Done in wave O (M7.1.4e repin onto pycardano fork main 049db84, branch `m7.1.4e-pre-conway-decode-coverage`): fork main (the #18 and #19 merge, ba4063a) leaves the MIR credential to `StakeCredential`'s own definite-bytes decoder; no local check is left. | M7.1.4d (pycardano fork) | VNODE-686 | `certificate.py` comment in `_decode_mir_target`; pycardano PR #18 body | M7.1.4d's credential-wide check merges |
| ~~Real preview transactions with MIR or genesis delegation, the vibe repin, differential tests, and gap entries in `gaps/serialization.md`~~ Done in wave O (M7.1.4e repin onto pycardano fork main 049db84, branch `m7.1.4e-pre-conway-decode-coverage`): the repin, the 20 probe and 21 golden strict xfails deleted, the differentials and the gap entries. The fixtures hold no real preview or preprod transaction with either certificate (the preview chunks 00000-00001 carry certificates 0, 2 and 3; the preprod chunks are Byron), so the evidence is cardano-ledger's five era `tx.cbor` goldens (one genesis delegation, three MIR in both target forms and an update each) and the fork's frozen 11.2.4 rows. | M7.1.4e vibe lane (branch `m7.1.4e-pre-conway-decode-coverage`) | VNODE-687 | VNODE-687 description and comment | Elder merges pycardano PR #18 |
| Fork-only verdict: the pycardano fork keeps its own tag-30 decoder (`_strict.decode_rational` in its `semantic_decoders`), which sees the elements after cbor2 has resolved their tags, so it bypasses 6.3.0.post1's head checks: `Tx.from_cbor` alone accepts the 26 rows of `conway_rationals.oracle.jsonl` with a longer bignum tag head (`d8 02`, `d9 00 02`, ...) that Haskell refuses. vibe's Conway verdict is Haskell's on all 1476 rows, because vibe's own certificate, proposal and `PParamsUpdate` decoders refuse them; pre-Conway pool margins still take the fork's verdict | pycardano fork lane (M7.1.4d tail) | VNODE-686 | `gaps/serialization.md` "cbor2 6.3.0.post1" entry; `test_conway_rationals.py` docstring | the fork drops tag 30 from its `semantic_decoders` and maps cbor2's `error decoding rational:` texts |
| Drop pycardano PR #18's local byte check on update-proposal rationals (`check_update_integers`) once the row above lands; keep the MIR `DeltaCoin` check | M7.1.4d (cbor2 fork) | VNODE-686 | `update.py` `check_update_integers`; VNODE-687 and VNODE-686 comments | the row above merges |

Wave K, M7.1.12b conway-tx-in-block (VNODE-719). The strict block codec decodes Conway transaction parts with Haskell's verdict on every oracle row; these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| ~~The full-preview-history C2 gate and `docs/status/m7.1.12.toml`~~ Done in wave R for preview (M7.1.12): see the "Rest of M7.1.12" row above | M7.1.12 (S1) | VNODE-534 | the "Rest of M7.1.12" row above | done |
| Speed, no verdict: the typed Conway block decode runs at 14.9 MB/s on the fixture chunks, 6.5x slower than `cbor2pure.loads` of the same bytes (97.6 MB/s); about 70% is the fork's `from_cbor` of bodies and witness sets. 1.14's gate allows 20% | M7.1.14 legacy-serialization-removal (regression gate), pycardano fork lane | VNODE-553 | `development/subsystems/serialization.md` (1.12b table); `benchmarks/block_decode/conway_block_decode.py` | the gate's full-history benchmark runs, or the fork's decoders are made faster |
| ~~`decode_alonzo_tx_wits` (`conway/tx_wits.py`) is still the M7.1.10 stub; block-level oracle rows for the part checks~~ Done in M7.1.10c (wave O, branch `m7.1.10c-block-part-rows`): the stub is deleted (no caller; the block's witness-set part is `decode_conway_tx_wits`), and `conway_block.oracle.jsonl` gains the `part-mutation` group, 148 rows of M7.1.10b's classes inside four real preview transactions (native scripts out of `Int` / `Word64` at witness key 1, in the auxiliary data and in a reference script; `WitVKey` and `BootstrapWitness` fields in indefinite chunks; aux data under tags 258, 260 and 55799; tag 55799 around the witness set). 124 give Haskell's block verdict through `decode_disk_block_strict` (two mutants caught); the 24 deep-script rows are strict xfails on the fork (VNODE-686, the 1.10b deep-script row). The verdict half was the wave K integration's | M7.1.10b txwits-witvkey (S1) | VNODE-715 | `conway/tx.py` `decode_conway_tx_wits` docstring | the oracle's block op is pinned (e5, with #273): `conway_block_vectors` gains the mutations; the stub goes with M7.1.10's status file |
| No live path runs the strict block codec yet (storage and the network still use the legacy decode) | M7.1.14, M7.2.2/M7.2.7, M7.7.9 | VNODE-553 | `conway/block_body.py` module docstring; `gaps/serialization.md` | those modules switch to `decode_disk_block_strict` / `decode_n2n_block_strict` |

Wave I (M7.1.8 value-txout on vibe; the fork branch `m7.1.8-multiasset-compact-bound` on pycardano).

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| ~~Verdict: the pinned fork has no `isMultiAssetSmallEnough` bound (1489 assets under one policy, in an output or the mint, decode; Haskell refuses them), and it takes a PlutusV3 reference script in a Babbage output. Fixed on fork branch `m7.1.8-multiasset-compact-bound` (fac103f, PR not opened yet); 10 of the 16 strict xfails~~ Done by the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up), fork PR #20: the strict xfails XPASSed and were deleted | pycardano fork lane, then the M7.1.4d repin | VNODE-686 | `gaps/serialization.md` "no MultiAsset size bound"; `divergences/serialization.toml` (m7.1.8 block); serialization S1 "Held for later" | the fork PR merges and vibe repins; the entries then XPASS and are deleted |
| ~~Verdict: an asset name given as indefinite-length bytes (Haskell: "expected string"). Already fixed on fork main by PR #19; the other 6 of the 16 strict xfails~~ Done in wave O (M7.1.4e repin onto pycardano fork main 049db84, branch `m7.1.4e-pre-conway-decode-coverage`): the 6 strict xfails XPASSed and were deleted. | M7.1.4d repin | VNODE-686 | `divergences/serialization.toml` (m7.1.8 block) | vibe repins onto fork main |
| ~~Verdict (wave I review): a null under output key 2 (datum) or 3 (reference script) decodes as "absent" in the fork; Haskell runs the field's decoder on it and refuses ("expected list len or indef", "expected tag"). The same fork rule accepted a null under body keys 7, 11, 15, 16 and Alonzo auxiliary-data keys 2-4 (M7.1.11's rows). Fixed on fork branch `m7.1.8-multiasset-compact-bound` (c277475: `MapCBORSerializable` refuses a null under an optional key on the decode path); 12 of the review's 24 strict xfails~~ Done by the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up), fork PR #20: the entries XPASSed and were deleted | pycardano fork lane, then the M7.1.4d repin | VNODE-686 | `gaps/serialization.md` "a null under an optional map key"; `divergences/serialization.toml` (wave I review block) | the fork PR merges and vibe repins |
| ~~Verdict (wave I review): an inline datum or a reference script whose tag 24 wraps indefinite-length bytes (Haskell: "expected bytes"). Already fixed on fork main by PR #19; the other 12 of the review's 24 strict xfails. The wave K review of M7.1.10b refuses the reference-script form in vibe's own walker (`tx_out.check_native_script_ref`, which also reads tag 24 at an 8-byte head), so the 3 `test_output_verdict_is_haskells` reference-script rows were deleted; 9 remain (the datum form, and the fork facade's `test_container_verdict_is_haskells` rows)~~ Done in wave O (M7.1.4e repin onto pycardano fork main 049db84, branch `m7.1.4e-pre-conway-decode-coverage`): the 9 remaining strict xfails XPASSed and were deleted. | M7.1.4d repin | VNODE-686 | `divergences/serialization.toml` (wave I review block) | vibe repins onto fork main |
| Text only: the fork reports a TxOut failure at the output's start with its own message, not at the byte where cborg stopped | pycardano fork lane | VNODE-686 comment | `gaps/serialization.md` "reported at the output's start"; `conway/tx_out.py` `decode_tx_out_bytes` docstring | the fork's decoders carry offsets |
| Encode only: `TxOut.to_cbor()` of a decoded output whose inline datum is a CBOR list raises `TypeError` (vibe writes outputs from `original_cbor`) | pycardano fork lane | none (no verdict) | `test_tx_out.py` `_check_accepted` docstring; serialization S1 "Held for later" | something re-encodes a decoded output |
| In-state memory of decoded transient TxOuts | none expected: the UTxO keeps `CompactTxOut` (MemPack bytes); a decoded `TxOut` lives only as long as its transaction | none | `benchmarks/value_types` (the `pycardano` txout row is now the facade `TxOut`) | a memory soak shows otherwise |
| Verdict evidence for M7.1.8's acceptance item 2 ("every output in the real-chain corpus decodes"): the card's corpus is the preview history plus a preprod sample. Wave R (#288) covers preview chunks 00000-20780 (tip slot 89,771,093); there is no preprod TxOut sample (the preprod ImmutableDB fixture is Byron chunks 00000-00003) and no PV 11 preview tail. `docs/status/m7.1.8.toml` stays `merged` until both are walked (the same `preview_history` walk the M7.1.12 and M7.1.15 rows below wait for) | M7.1.8 value-txout, S1 | VNODE-511 | `docs/status/m7.1.8.toml` summary | a preprod or post-May-2026 preview ImmutableDB is available (Elder decides), then the status goes to `verified` |
| Pre-Babbage output forms in a ledger state: a CBOR `TxOut` in an Allegra, Mary or Alonzo `UTxOState` raises `NotImplementedError`; pre-Conway txs decode through the fork at their version | M7.1.15 pre-conway-tx-decoders | VNODE-561 | `ledger_state_codec._dec_cbor_tx_out`; serialization S1 "Held for later" | M7.1.15 |

Wave I, M7.1.9 certs-governance (VNODE-514). The decoders it adds give Haskell's verdict and offset on every oracle row; these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| Two Python types for each certificate, vote and proposal: the pycardano fork's classes (what the facade `Tx` holds) and vibe's dataclasses in `tx_cert.py` and `procedures.py` (canonical); the test converts one into the other field by field | Elder (shared core types) | VNODE-599 | `test_certs_governance.py` converters (`from_fork_cert`, `from_fork_proposal`); this row | Elder decides VNODE-599 |
| ~~Text only: a fixed-size hash of the wrong length (Haskell `decodeHash`: `Number of bytes mismatch. Expected N number of bytes, but got M`; vibe `decode_fixed_sized`: `expected N bytes, got M`)~~ Done in wave X (M7.1.1b, branch `m7.1.1b-decoder-error-texts`): `decode_fixed_sized` gives `packedBytesSizeGuard`'s text, and the three rows left `TEXT_ONLY` | M7.1.1 binary decoder (S1) | VNODE-465 | `gaps/serialization.md` "Conway certificate, vote and proposal decode failures" | done |
| Text only: the `Url`/`DnsName` size text (`textSizeN` appends `show` of the text), the `BoundedRatio` text (`show` of the rational) and the `ProtVer` bound text (`Version 13`) | M7.4.1 base types (S4) | VNODE-445 | `gaps/serialization.md` "Conway certificate, vote and proposal decode failures"; `TEXT_ONLY` in `test_certs_governance.py` | M7.4.1 ports the three texts |
| Text only: `PParamsUpdate`'s `decodeSparseKeyed` texts (duplicate key, unknown key, the protocol-version key) inside a `ParameterChange` | M7.4.2 protocol parameters (S4) | VNODE-453 | `gaps/serialization.md` "Conway certificate, vote and proposal decode failures"; `TEXT_ONLY` in `test_certs_governance.py` | M7.4.2 ports the texts |
| Text only: a credential's unknown-key text names its role (`(Int,(Credential Staking))`) | M7.1.4 credentials, pycardano fork lane | VNODE-687 comment | `gaps/serialization.md` "Conway certificate, vote and proposal decode failures"; `TEXT_ONLY` in `test_certs_governance.py`; fork `TEXT_NOT_MATCHED` | the credential decoder gets role-named texts |
| The pycardano fork holds an IPv6 relay address as `inet_pton` of the wire bytes, where Haskell reads four little-endian `Word32`s (`IPv6` in `State/StakePool.hs`); representation only, the bytes and verdicts agree | pycardano fork lane | VNODE-599 | `_ipv6` in `test_certs_governance.py` | the shared-types decision (VNODE-599) |
| Pre-Conway certificates (the Shelley `TxCert`, with genesis delegation and MIR) at versions 2 to 8; the corpus walk skips the fork's version-7 rows The M7.1.4e half is done (wave O): the fork decodes the Shelley `TxCert` at versions 2 to 8, checked through M7.1.15's era decoders on the fork's 1207 pre-Conway rows; the field-level walk stays Conway-only. | M7.1.15 pre-conway-tx-decoders; M7.1.4e on the fork | VNODE-561, VNODE-687 | `_fork_rows` docstring in `test_certs_governance.py`; the genesis delegation and MIR gap entry | M7.1.15 lands |
| M7.8.6c: the Conway `BlockQuery` argument tags (queries that carry credentials, `GovActionId`s, pool ids or DReps) decode their arguments with these decoders | M7.8.6c (S8a) | VNODE-675 | VNODE-514 comment; this row | M7.1.9 merges; then M7.8.6c builds them |
| Until C2 the live node validates with the legacy flat ledger (`ledger/{shelley,allegra_mary,alonzo,babbage,conway}.py`), which accepts some txs and blocks that Haskell rejects. Example: the flat ledger runs no GOV check, so it has no `ppuWellFormed` (M7.4.12 removed `ledger/conway.py`'s `validate_proposal` stand-in, which had none either), and a malformed `ParameterChange` is accepted live; the ported GOV rule refuses it (`rules/gov.py` `action_well_formed` calls `pp_u_well_formed` where `Gov.hs` runs `actionWellFormed`). By the live-path rule nothing is patched there. Closed when the ported rules go live at the cutover (M7.4.25 glue + M7.6.9 ChainSel; tx path M7.8.9). The files are deleted at M7.4.21/M7.4.26 | M7.6.9 (S6) with M7.4.25 (S4a) | VNODE-514 comment; PR #281 | `gaps/serialization.md` "an empty `PParamsUpdate` in a `ParameterChange` decodes, and GOV refuses it" | C2 |

Wave I, M7.1.11 conway-tx (VNODE-526). `decode_conway_tx` gives the 11.2.4 oracle's verdict, TxId, size and auxiliary-data hash on 1738 rows once the fork branches below are pinned. It also wires M7.1.9's body decoders on keys 4, 19 and 20 (that row is gone from the table above). These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| ~~Verdict: the pinned fork refuses Plutus data nested past 400 levels (cbor2's `max_depth`, then recursion; Haskell accepts 15,000) and takes values under tags 25, 28, 29 and 256, which cbor2 resolves itself (Haskell refuses them). Fixed on fork branch `m7.1.11-data-nesting-depth` (3bc13de, PR not opened yet); 25 of the 32 strict xfails (M7.1.10b's walkers refuse the 4 reference-tag rows around the witness set and auxiliary data)~~ Done by the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up), fork PR #21: the 25 entries XPASSed and were deleted | pycardano fork lane, then the M7.1.4d repin | VNODE-686 | `gaps/serialization.md` "refuses deep Plutus data and takes tags cbor2 resolves itself"; `divergences/serialization.toml` (m7.1.11 block); serialization S1 "Held for later" | the fork PR merges and vibe repins; the entries then XPASS and are deleted |
| ~~Verdict: tag 55799 around a ledger value and indefinite-length bytes in script, datum and hash fields. Already fixed on fork main by PR #19; the other 7 of the 32 strict xfails (M7.1.10b refuses tag 55799 around the witness set and auxiliary data, and a native script's key hash in chunks)~~ Done in wave O (M7.1.4e repin onto pycardano fork main 049db84, branch `m7.1.4e-pre-conway-decode-coverage`): the 7 strict xfails XPASSed and were deleted. | M7.1.4d repin | VNODE-686 | `divergences/serialization.toml` (m7.1.11 block) | vibe repins onto fork main |
| ~~Verdict (wave I review): a null under an optional key decodes as an absent field in the pinned fork: body keys 7, 11, 15, 16, the collateral return's datum, Alonzo auxiliary-data keys 2-4 (Haskell refuses each: "expected bytes", "expected word8", "expected list len or indef"). 8 probes added, 8 strict xfails. Fixed on fork branch `m7.1.8-multiasset-compact-bound` (c277475), which M7.1.8's row above also needs~~ Done by the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up), fork PR #20: the 8 entries XPASSed and were deleted | pycardano fork lane, then the M7.1.4d repin | VNODE-686 | `gaps/serialization.md` "a null under an optional map key"; `divergences/serialization.toml` (wave I review of m7.1.11) | the fork PR merges and vibe repins |
| ~~Verdict, outside this module: the fork's `NativeScript` takes a `RequireMOf` count outside `Int` and a negative or bignum slot (Haskell: `expected int`, `expected word`), and recurses on a script nested 2000 deep (Haskell accepts). The integer bounds are fixed vibe-side by M7.1.10b (`dec_timelock` over every native script; 5 strict xfails deleted); fork side, fork branch `m7.1.10b-native-script-depth` (fee502c) refuses them too (wave O). The deep scripts moved to the wave K row below~~ Done: vibe runs the fork fix since the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up), fork PR #22 | M7.1.10b (S1), then the pycardano fork lane | VNODE-715 | `gaps/serialization.md` "`NativeScript` takes out-of-range integers" | done for the bounds, vibe-side and on the fork branch; the deep scripts: see wave K, M7.1.10b |
| Text only: a fork refusal is reported at the transaction's start with the fork's text, not at cborg's offset | pycardano fork lane | VNODE-686 comment | `gaps/serialization.md` "Conway transaction decode failures"; `conway/tx.py` `decode_conway_tx` docstring | the fork's decoders carry offsets |
| Encode only: re-encoding very deep Plutus data in the fork still recurses (cbor2's encoder, `RawPlutusData.to_primitive`); vibe hashes and sends the original bytes | pycardano fork lane | none (no verdict) | fork commit 3bc13de message; this row | something re-encodes a decoded deep datum |
| Conway transactions inside block bodies (the block decoder keeps tx parts as original bytes): done in wave K, M7.1.12b | M7.1.12b (S1) | VNODE-719 | `gaps/serialization.md` "block-body transactions are kept as their parts' original bytes" (Conway closed) | done |
| Pre-Conway transactions (Shelley to Babbage) still decode through the fork alone; the fork's 177 pre-Conway verdicts are not checked here | M7.1.15 pre-conway-tx-decoders | VNODE-561 | `test_conway_tx.py` `test_the_fork_verdicts_agree` | M7.1.15 |
| Live call sites still use the legacy decode and `tx_id`: N2C local tx-submission (7.6), the mempool (8.7), forging (8.9) and tx-submission (8.10) | M7.6, M7.8.7, M7.8.9, M7.8.10 | their cards | `conway/tx.py` module docstring | each module switches to `decode_conway_tx` |
| Two Python types for each certificate, vote and proposal (fork and vibe); `ConwayTxBodyRaw` holds vibe's | Elder (shared core types) | VNODE-599 | M7.1.9 row above | Elder decides VNODE-599 |

Wave I (M7.1.10a, the script integrity hash over the original redeemer and datum bytes; VNODE-682).

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| 1.10b: `WitVKey`, bootstrap witnesses and the witness-set differential, with the LTX-3 and CRYPTO-14 accounting. Built by M7.1.10b (VNODE-715); its own held items are in the wave K table below (the real-chain `script_data_hash` sweep and so `docs/status/m7.1.10.toml`) | M7.1.10b (S1) | VNODE-715 | `gaps/serialization.md` "witness sets: `WitVKey`, `BootstrapWitness` and the native scripts" | done; see wave K |
| Devnet check: a Plutus tx accepted by the devnet's Haskell nodes has the `script_data_hash` vibe recomputes (through the 11.2.4 oracle, M7.5.10's 43 `applyTx` transactions already pass `PPViewHashesDontMatch`) | devnet lane M7.0.6 with M7.5.10 (wave K table below) | VNODE-571 | strict xfail `test_devnet_script_data_hash_agrees_with_haskell` in `tests/plutus/test_cost_models_haskell.py` | Plutus transactions run on the devnet |
| UTXOW calls `mk_script_integrity` (`ppViewHashesMatch`, with `plutusLanguagesUsed`); today only the legacy validators check the hash | M7.4.8 conway-utxow (S4a) | M7.4.8 card | `ledger/eras/alonzo/script_integrity.py` docstring | M7.4.8 ports UTXOW |
| Dead duplicate: `compute_script_integrity_hash` in `ledger/alonzo_types.py` (no importer left; the forbidden-imports guard refuses new ones) | S4a (legacy validators) | none, cleanup with the legacy module | `RETIRED_NAMES` in `tests/binary/test_forbidden_imports.py` | S4a deletes it (or `alonzo_types.py`) |
| ~~`legacy_cbor`'s deep-encode comments and test docstring still give `compute_script_integrity_hash` as a reason for the deep stacks~~ Done in M7.1.14a (wave K): they now give the live re-encodes of decoded peer and disk data | M7.1.14a (S1) | VNODE-714 | `serialization/legacy_cbor.py` comment; `tests/serialization/test_legacy_cbor_deep_encode.py` docstring | done |
| Exception type only: the pycardano fork refuses a tag-258 list of redeemers with a `TypeError`, not `DeserializeException` (Haskell: "expected list len or indef"; the verdict agrees) | pycardano fork lane | none yet (nearest: VNODE-686) | `_vibe_accepts` in `tests/ledger/eras/alonzo/test_script_integrity.py`; row `tagged_list_form` | the fork's redeemer decoder raises `DeserializeException` |
| The hash in an Alonzo or Babbage ledger (the empty redeemers `80`, an empty datum list left out) is checked against the Haskell source only; the oracle has no pre-Conway snapshot | ledger-oracle snapshots (S0a) | none | `gaps/serialization.md` entry above; `test_empty_redeemers_follow_the_era`, `test_empty_datum_list_is_omitted` | a pre-Conway snapshot for the oracle's `apply_tx` |

Wave K, M7.1.10b txwits (VNODE-715; LTX-3, CRYPTO-14). `decode_conway_tx` gives the 11.2.4 oracle's verdict on 109 of the 119 rows of the witness-set differential (6 reference-script head rows added by the wave K review) (`conway_tx.oracle.jsonl`, group `witness`) and on M7.1.10a's 43 Conway rows; it decodes every native script with `dec_timelock` and every `WitVKey` and `BootstrapWitness` with Haskell's record and fixed-size decoders. These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| ~~Verdict: a native script nested 2000 or 15,000 deep, in the witness set, the auxiliary data or a reference script, is accepted by Haskell and refused by vibe: the pinned fork stops at cbor2's `max_depth` of 400 before vibe's check runs, and `NativeScript.from_primitive` recurses past Python's limit. 35 strict xfails (10 in `test_tx_wits.py`, 1 in `test_conway_tx.py`, and 24 in `test_conway_block.py`, M7.1.10c's block-level rows). Fixed on fork branch `m7.1.10b-native-script-depth` (fee502c and 9e38dc7, stacked on `m7.1.11-data-nesting-depth`; PR not opened yet): an iterative `NativeScript` decode that also refuses counts outside `Int`, bad slots and a non-list sub-script field as Haskell does (198 frozen oracle rows). With vibe pointed at it in a throwaway environment the 11 XPASS and the witness group (119 rows) and the 97 pre-Conway native-script rows still agree (wave O); the wave O review measured the 24 block-level rows the same way, with M7.1.4e merged: all 24 XPASS~~ Done by the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up), fork PR #22: the 35 strict xfails XPASSed and were deleted | pycardano fork lane, then the M7.1.4d repin | VNODE-686 (fork branch comment) | `gaps/serialization.md` "`NativeScript` takes out-of-range integers and stops at deep nesting"; `divergences/serialization.toml` (m7.1.10b and m7.1.10c blocks) | the fork PR merges and vibe repins (VNODE-686); the entries then XPASS and are deleted |
| Encode only (wave O): in the fork, re-encoding a decoded deep native script still recurses (`NativeScript.to_cbor` and `hash`, and `Transaction.id` or `to_cbor` of a transaction carrying one: the memo check re-encodes through `validate` and the encoder; stock cbor2's C encoder crashes on such a primitive). Decoding is iterative; vibe hashes and writes the original bytes | pycardano fork lane | none (no verdict) | fork commit fee502c message; `test_accepted_rows_keep_haskells_bytes` in the fork's `test_haskell_native_script.py` | something re-encodes a decoded deep script |
| Text only (wave O): the fork's `AuxiliaryData` reports a tag-259 auxiliary-data failure as `Couldn't parse auxiliary data: ...`, where Haskell gives the inner decoder's text (`expected int`, `expected word`, ...); the verdicts agree | pycardano fork lane | VNODE-686 comment | `_fork_text_matches` in the fork's `test_haskell_native_script.py` | the fork's `AuxiliaryData` decodes tag 259 without trying each form |
| ~~At the repin of the native-script fork fix (wave O): 17 vibe tests change with no verdict change. 12 `test_mutant_is_caught` cases of `test_tx_wits.py` and `test_pre_conway_native_scripts.py` (the mutants that skip vibe's second native-script decode no longer catch anything), `test_a_standalone_output_checks_its_reference_script` (the fork's text comes first) and, in `test_conway_block.py`, the floor of 75 refused witness rows (69: the deep rows are accepted) `test_block_parts_without_vibes_checks_would_differ`, and M7.1.10c's two block-level mutants (`test_part_checks_switched_off_are_caught`, `test_body_reference_script_check_switched_off_is_caught`: the fork refuses the out-of-range scripts itself). Measured with vibe's `pycardano` at fork 9e38dc7 in a throwaway environment~~ Done at the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up): the 17 were retargeted (no verdict changed): the mutants now assert the fork alone keeps Haskell's verdict, the witness-row floor is 65 (69 measured), the standalone reference-script test matches the fork's `expected int` | S1, with the cleanup row below | VNODE-686 comment | `gaps/serialization.md` "`NativeScript` takes out-of-range integers and stops at deep nesting" | vibe repins onto the fork fix: drop or retarget them with the cleanup below |
| Cleanup after the fork fix: once the fork's `NativeScript` refuses the out-of-range counts and slots and the repinned fork refuses indefinite-length bytes in `WitVKey` and `BootstrapWitness`, vibe's second decode (`tx_wits.check_tx_wits`, `tx._check_aux_native_scripts`, `tx_out.check_native_script_ref`) is redundant and can be dropped. Wave O: the repinned fork (PR #19) refuses the indefinite-length vkey, bootstrap chain code and reference-script bytes with vibe's checks off (`test_the_fork_now_refuses_indefinite_bytes_too`, `test_the_fork_now_refuses_indefinite_script_bytes_too`), so those checks are a second layer now. Since the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up) the `NativeScript` half is a second layer too (fork PR #22: the mutants that drop `check_tx_wits`, `_check_aux_native_scripts` and `check_native_script_ref` change no verdict; `test_the_fork_now_refuses_these_too`, `test_the_fork_now_refuses_native_scripts_too` and the two block-level mutants pin it). | S1 | VNODE-686 comment | `conway/tx.py` module docstring; this row | can start now: drop the checks with their mutant tests (the witness group, the pre-Conway native-script rows and the block-level part rows must still agree) |
| The real-chain `script_data_hash` sweep: recompute the hash of the 184 Plutus transactions of the preview chunks 30380-30382 (epoch 1519). Missing: preview's cost models at that epoch (no frozen pparams in the repository; the oracle has no preview snapshot) and the languages of the reference scripts the transactions spend (the UTxO). Their witness sets decode and their spans are the fork's memoized bytes (`test_preview_plutus_witness_sets`). With it, `docs/status/m7.1.10.toml` | ledger-oracle snapshots (S0a), then M7.1.10b | VNODE-715 | `gaps/serialization.md` "the script integrity hash is over the witness set's original redeemer and datum bytes"; `test_tx_wits.py` docstring | a preview ledger snapshot for the oracle (its `GetCurrentPParams` and the UTxO of the spent reference inputs), or frozen preview pparams for epoch 1519 |
| ~~Text only: vibe's refusals in the witness set, auxiliary data and reference scripts carry vibe's offset and text (`expected 32 bytes, got N` where Haskell says `PinnedSizedBytes 32: wrong length, ...`; a reference script's inner failure as `Script: ...`)~~ Vibe's half done in wave X (M7.1.1b): `check_tx_wits` gives Haskell's offset and whole text on all 29 witness rows it refuses itself (`test_vibes_own_witness_decoders_give_haskells_text_and_offset`). What is left is the fork's: `decode_conway_tx` reports the fork's offset and text because the fork judges first, the S1 row "1.11: a Conway tx decode failure is reported at the tx's start with the fork's text" (pycardano fork lane, VNODE-686 comment); the reference script's `Script: ...` wrapper is `tx_out`'s, with that row | M7.1.1 binary decoder (S1); the rest the pycardano fork lane | VNODE-465; VNODE-686 comment | `gaps/serialization.md` "witness sets: ..." entry | done for vibe's decoders; the rest when the fork's decoders carry offsets |

Wave I, M7.3.15 era-translation checks (VNODE-530; BHFC-5, BHFC-9).

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| Devnet: the `PraosState` at slot 0 equals `cardano-cli query protocol-state`, and the Babbage-to-Conway `NewEpochState` equals the oracle dump after the devnet fork epoch; then `docs/status/m7.3.15.toml` | devnet lane M7.0.6, with M7.3.16's capture | VNODE-530 | `development/subsystems/consensus.md` S3b 3.15 row; `gaps/consensus.md` "vibe's era translations return no table diff" | a devnet run with M7.3.16's capture |
| The golden `LedgerState_Byron` row of `translate_era` (Byron to Shelley, the only row with `diff_inserts`): its Byron CVS holds a non-empty UTxO, so vibe raises `ByronUTxONotTranslated` | M7.4.27 byron-ledger-pbft (DEFER-LOW) | VNODE-584 | `gaps/consensus.md` "the Byron to Shelley translation handles only an empty Byron UTxO"; `infra/ledger-oracle/README.md` "Inputs that cannot be checked" | the Byron ledger codec lands |

Wave I, M7.3.11b (VNODE-709, branch `m7.3.11b-ledger-view-live`): the forge loop's live ledger view.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The future-branch slots of `test_ledger_view_forecast_vectors.py` (the library's `futureForecast`, TICKF) and the TICKF pparams half of the kernel's next-epoch view | M7.4.24 tick-tickf-forecast (ledger lane) | VNODE-581 | `gaps/consensus.md` "the Praos ledger view is checked at the ledger tip only" and "the forge loop's ledger view comes from one held ledger state" | M7.4.24 lands TICKF |
| The kernel's range exit (`TraceNoLedgerView` past `maxFor` of a ledger state block application advances; interim D-I2 answers from the one held state, the forge loop applies the bound against `bcPrevPoint`) | M7.4.25 shelley-ledger-glue, M7.6.9 ChainDB cutover | M7.4.25 card, VNODE-566 | `gaps/consensus.md` "the forge loop's ledger view comes from one held ledger state" | the held `ExtLedgerState` is the forker's at `bcPrevPoint` |
| Exactness of the leader-check stake from the second epoch after the held state (the boundary hook's input is the legacy stake copy) | M7.4.23a epoch-newepoch-core, M7.4.15b, per-block application (M7.4.25, M7.6.9) | M7.4.23a card, M7.4.15b card, VNODE-566 | same gap entry; `consensus/snap.mark_pool_distr` docstring | the ledger's own NEWEPOCH runs on applied blocks |
| The chain-sync client's ledger view (header validation of peer headers reads no ledger view yet) | M7.7.13 (S7) | M7.7.13 card | same gap entry; `development/subsystems/consensus.md` S3a held row | M7.7.13 calls the forecast |
| Cross-era ledger views (the kernel refuses a non-Praos held state and assumes no later era) | M7.3.18 tpraos-validation (S3a) | VNODE-585 | `gaps/consensus.md` cross-era entry | M7.3.18 lands |
| The f < 1 devnet election rate (3.11b acceptance 4 and 5). The empty-DB feed itself is built by M7.3.16 (`run.py` calls `NodeKernel.set_ext_ledger_state` with `pInfoInitLedger`, `initial_pool_stakes` deleted) | devnet lane, with M7.3.16's devnet run | VNODE-540 | `gaps/block_production.md` leader-check entry; `gaps/consensus.md` `protocolInfoCardano` entry | a devnet run from an empty database under the devnet lock; vibe-node leads only in epochs 0 and 1 of a genesis start (it fails closed from epoch 2, M7.3.16c, the M7.3.16b rewards row) |
| EPOCH-M2 stays open (live inbound header use: M7.6.9 / M7.7.13, the counters). 3.9b's own rows are in the wave K table below | M7.3.11 (S3a, the registry owner of EPOCH-M2), closed by M7.6.9 / M7.7.13's inbound header use | VNODE-709, VNODE-566, M7.7.13 card | this row; `development/subsystems/consensus.md` S3a 3.11b held row, item (4) | the node validates inbound headers |
| The Mithril boot's snapshot choice beyond the ledger view (review): `bootstrap_ext_ledger_state` returns `None` when the newest ledger snapshot does not decode, where Haskell's `initialize` tries the next one (`tryNewestFirst`, LedgerDB/API.hs:559-637); `bootstrap_protocol_params` and `bootstrap_delegation_state` still take the lexicographic-max snapshot directory, so with more than one snapshot the legacy stake copy can come from another snapshot than the held state. Forge-side only (no view means no forging); no inbound verdict reads either | M7.6.x LedgerDB `initialize` (the Mithril boot path's replacement), M7.8.18 (deletes the legacy copy) | VNODE-566 (M7.6.9) | `sync/mithril.py` `bootstrap_ext_ledger_state` docstring | the LedgerDB opens the snapshot itself |
| `ledger.delegation.compute_pool_stake_distribution` has no `src` caller since 3.11b deleted `update_stake_distribution` (only `tests/ledger/test_delegation_state.py` uses it); delete it with its tests (cleanup, review) | M7.8.18 (legacy stake copy) | M7.8.18 card | this row | M7.8.18 deletes the legacy copy |

Wave I, M7.3.16 (VNODE-540, branch `m7.3.16-cardano-initial-state`, closes BHFC-7): the genesis `ExtLedgerState` of an empty-DB start.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The 48 h devnet sync from slot 0 next to both Haskell nodes (vibe started from an empty database, same tip throughout), the live `query` comparisons of the genesis state, and `docs/status/m7.3.16.toml` | devnet lane (M7.0.6 `conway` profile), with M7.3.16 | VNODE-540 | `development/subsystems/consensus.md` 3.16 held row; `gaps/consensus.md` `protocolInfoCardano` entry | a devnet run under the devnet lock |
| The direct oracle check of `pInfoInitLedger` (op `init_ext_ledger_state`: Haskell's genesis `ExtLedgerState` as disk CBOR plus digests); `test_init_ext_ledger_state_equals_the_oracles` skips naming VNODE-540 | oracle image (Elder's image order), then M7.3.16 | VNODE-540 | `tests/conformance/consensus/test_cardano_initial_state_vectors.py`; `gaps/consensus.md` `protocolInfoCardano` entry | the op is in a pinned ledger-oracle image |
| AVVM balances in the Byron genesis UTxO (`makeRedeemAddress`, the redeem verification key); `genesis_utxo` returns a lazy UTxO that raises `AvvmBalancesNotBuilt` when read | M7.4.27 byron-ledger-pbft (S4) | VNODE-584 | `gaps/consensus.md` Byron to Shelley entry; `ledger/eras/byron/chain/genesis_utxo.py` | M7.4.27 lands |
| Byron-from-genesis replay (a Byron-start profile; mainnet and preprod from genesis) | DEFER-LOW | VNODE-584 | `gaps/consensus.md` Byron to Shelley entry | Elder's go-ahead |
| The `run.py` file order: 3.16 changes the empty-DB branch of `node/run.py`, which 3.14b (Mithril nonce-bootstrap deletions) and 3.17b (`BlockchainTime` call sites) also touch | M7.3.14b, M7.3.17b (S3a, S3b) | VNODE-523, VNODE-684 | `development/subsystems/consensus.md` 3.16 held row | 3.14b and 3.17b merge main after 3.16 merges |
| The PBft and TPraos partial consensus configs, and the block, codec and storage configs of `TopLevelConfig` (`None` in `protocol_info_cardano`; nothing on the empty-DB path reads them) | M7.3.18 (TPraos), M7.4.27 (PBft), the config owners | VNODE-585, VNODE-584 | `gaps/consensus.md` `protocolInfoCardano` entry | their owners build them |
| The interim genesis stake seed (M7.3.16b, Elder-approved 2026-12-26; closes the review finding that an empty-DB start's sigma was 0 from epoch 2, the strict xfail `test_forge_sigma_from_epoch_2_of_a_genesis_start` now passes): on an empty database `node/run.py`'s `seed_legacy_stake_copy_from_genesis` seeds the kernel's legacy stake copy from `pInfoInitLedger`, so the epoch-boundary hook rotates from the genesis distribution as SNAP does and epoch 2's `PoolDistr` is Haskell's exactly on a chain with no transaction before the first boundary's first block (not otherwise: M7.3.16c review, so the forge does not lead on it). A no-op on a non-empty database. Delete it with the copy, together with the forge's fail-closed gate (M7.3.16c, next row) | m7.6.9 (S6), with m7.4.23a (S4b) | VNODE-746, VNODE-566 | `gaps/consensus.md` "an empty-DB start seeds the legacy stake copy from pInfoInitLedger"; `seed_legacy_stake_copy_from_genesis` docstring | C2: the ledger's own boundary (M7.4.23a, M7.4.15b) runs on applied blocks and the M7.4.25 / M7.6.9 cutover lands |
| Rewards in the leader-check stake from epoch 3 of a genesis start (found building M7.3.16b): the legacy copy has no reward accounting, so from epoch 3 its stake lacks the balances NEWEPOCH credits before SNAP (measured on the `epoch-boundary/chain` devnet: vibe's sigma 1/3 for every pool, Haskell's 208378334509/625299855060 for one pool in epoch 3 and 0.333185 in epoch 4). **The forge now fails closed** (M7.3.16c, Elder's decision of 2026-12-26, a deliberate liveness-only divergence): `NodeKernel.leader_stake_unproven` lets the forge lead only on the held state's pool distribution (its epoch and the next one), never on the legacy copy: besides the missing rewards, the copy's epoch 2 already differs from Haskell's once a transaction reaches the chain before the first boundary's first block (the Arrow LedgerDB of an empty start has no genesis UTxO, so spent genesis outputs are never debited; the boundary hook runs after the new epoch's first block; found by the M7.3.16c review, which withdrew the build's trust in a genesis-seeded copy before epoch 3). From epoch 2 of a genesis start, from the second epoch after a Mithril or replay state, and on every slot of a restart on an existing database, the slot is not ours (`TraceNodeNotLeader`, one `forge.FailClosed` warning per epoch), so vibe-node can no longer forge a block Haskell rejects for `VRFLeaderValueTooBig`; it forges in fewer slots. No restart extension of the seed is planned (withdrawn). No inbound verdict reads the view. The view itself stays wrong: pinned by the strict xfail `test_sigma_at_epochs_3_and_4_of_a_genesis_start_is_haskells`. Deletion: the gate and the seed go together at C2; M7.8.18 deletes the legacy copy | M7.6.9 (S6) / C2, with M7.4.23a epoch-newepoch-core and M7.4.15b | VNODE-566, VNODE-746 | `gaps/consensus.md` "the forge fails closed when its leader-check stake is not the ledger's" (deliberate deviations) and the M7.3.16b entry; `tests/conformance/consensus/test_cardano_initial_state_vectors.py` section (6) | C2: the ledger's own NEWEPOCH runs on applied blocks (M7.4.23a, M7.4.15b) and the M7.4.25 / M7.6.9 cutover lands |

Wave I, M7.5.9a txinfo-common-v1v2 (VNODE-555). The PlutusV1/V2 translation for Babbage and Conway; it closes no finding (the V1/V2 half of PLU-11/PLU-12, which close in M7.5.9b).

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The Alonzo and Babbage `EraPlutusContext` instances (`mkSupportedLanguage`, `mkTxInfoResult`, `lookupTxInfoResult`) and the Alonzo era's own V1 `toPlutusTxInfo`; 5.9a built Babbage's two `toPlutusTxInfo` functions | M7.5.11 txinfo-alonzo-babbage-eras (S5), DEFER-LOW | VNODE-575 | `subsystems/plutus.md` "Held for later (S5)"; `divergences/plutus.toml` (alonzo and babbage `translations.cbor`) | Elder's go-ahead |
| Wiring the V1/V2 translation into UTXOS (`collectPlutusScriptsWithContext` builds the contexts with it) | M7.4.9b (S4) | M7.4.9b's card | `subsystems/plutus.md` "Held for later (S5)" | 5.10 merges, then 4.9b |
| ~~Genesis-delegation and MIR certificates in Babbage transactions (90 of the Babbage golden's 100 V1/V2 instances carry one; 10 are compared byte for byte)~~ Done in wave O (M7.1.4e repin onto pycardano fork main 049db84, branch `m7.1.4e-pre-conway-decode-coverage`): the 90 instances decode; `trans_tx_cert` gives `DCertGenesis` / `DCertMir` (Alonzo TxInfo.hs:429-438), all 100 Babbage instances give Haskell's `TxInfo` bytes, and the 990 new `ScriptContext` cases were frozen from the e4 oracle (folded in: S5's `ledger/eras/alonzo/plutus/tx_info.py`). | M7.1.15 pre-conway-tx-decoders (S1) | VNODE-561 | `gaps/plutus.md` "Babbage transactions with genesis-delegation or MIR certificates could not be translated (fixed)" | M7.1.15 decodes them |
| A ledger-oracle op that runs `toPlutusTxInfo` on a transaction and UTxO, so the V1-restriction `ContextError`s are a live Haskell answer (today: the Haskell source's order and values) | ledger-oracle image queue | VNODE-555 comment | `test_context_error_live` (skipped); `gaps/plutus.md` script-context section | the op is in a pinned image |
| Text only: `TimeTranslationPastHorizon` carries vibe's `PastHorizonException` text, and no `ContextError` CBOR encoder yet (5.9b held the encoder, wave K below) | M7.8.10 (the N2C text and the encoder), with M7.1.9's encoders | VNODE-531 | `gaps/plutus.md` "`TimeTranslationPastHorizon` carries vibe's `PastHorizonException` text" | `TxCert`, `PlutusPurpose` and `VotingProcedures` encoders exist |

Wave I, M7.5.9b fork half (VNODE-564): the PlutusLedgerApi.V3 types in the uplc fork (branch `m7.5.9b-txinfo-v3`, uplc#22). The vibe half and the Conway `translations.cbor` xfail (PLU-11), held here in wave I, were built in wave K (below); these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The live V3 reject battery and the debug-blob differential (`PlutusWithContext`) | M7.5.10 (S5) | the M7.5.10 card | VNODE-564 acceptance | M7.5.10's codec merges and the devnet is available |
| Oracle op `plutus.ledger_api_from_data` at type `V3.TxInfo` (evidence only: V3 `TxInfo` FromData is checked today only inside a `ScriptContext`) | ledger-oracle lane | VNODE-564 | uplc fork divergence entry 7 | a new oracle image is pinned |

Wave K, M7.1.13a gentx-codecs (VNODE-718, part of VNODE-543; branch `m7.1.13a-gentx-codecs`). `serialization/gentx.py` has the `GenTx`/`GenTxId` registry, the Conway codec and the `matchTx` pieces; `decode_gentx` gives the 11.2.4 oracle's verdict, offset, era and TxId on 1179 rows (`gentx.oracle.jsonl`). An enabler: it closes no finding, and these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| Byron `GenTx` and `GenTxId` payloads are not decoded as `decodeByronGenTx`/`decodeByronGenTxId`: after `enforceSize "MempoolPayload" 2` the decoder raises `ByronBlockNotSupported` (a `NotImplementedError`), never a verdict. Byron transactions are not submitted on any network we target | M7.4.27 (Byron ledger) / M7.2.13 (Byron codecs) | the M7.4.27 card | `gentx.py` `_byron_gentx`; `divergences/serialization.toml` (Byron GenTx entries) | the Byron codecs register |
| The live paths still use the interim codecs: N2N tx-submission's `WireGenTx` (`network/txsubmission/cardano_codec.py`), the mempool's ids and wire size (`mempool/node_ledger.py`), the HFC `matchTx` (`consensus/hardfork/combinator/mempool.py` `_redecode_in_era`, which still raises between two Shelley-based eras) and N2C local tx-submission's `MsgSubmitTx` (the default codec already decodes with `decode_gentx`; the server and mux wiring are M7.8.10's) | M7.6 (LTX-MISS-2), M7.8.7 (SER-13, MEMP-4, CRYPTO-M2, LTX-MISS-3), M7.8.9 (`matchTx`, EVID-3), M7.8.10 (SER-6, BHFC-M1) | their cards | `gaps/serialization.md` "matchTx decodes another era's GenTx again"; `how-it-works/mempool.md` | each module switches to `decode_gentx`, `gentx_id`, `encode_gentx` and `rematch_gentx` |
| ~~Registry eras with no codec~~ Done in the wave K merge: every Shelley-based era is registered. M7.1.15a registered Shelley, Allegra, Mary, Alonzo and Babbage (indices 1-5; its GenTx/GenTxId golden and CDDL strict xfails were deleted, the `Block_*` and `tx.cbor` ones re-owned to M7.1.4e) and M7.1.13b registered Dijkstra (its 4 golden and 1 CDDL entries deleted; the 4 oracle rows under the Dijkstra index decode). `test_gentx.py::test_every_shelley_based_era_is_registered` holds it; an unregistered era still raises `NotImplementedError` naming the owner (`test_an_unregistered_era_names_its_owner`) | M7.1.15a, M7.1.13b | VNODE-721, VNODE-720 | `gentx.py` `_OWNER` | done |

Wave K, M7.1.13b dijkstra-gentx (VNODE-720, part of VNODE-543; branch `m7.1.13b-dijkstra-gentx`). `ledger/eras/dijkstra/tx.py` registers era index 7 in the `GenTx` registry, decode-only. It reads Dijkstra's envelope at version 12, decodes Dijkstra's re-encoding with Conway's decoder (`matchTx`'s `de`), and applies the ten refusals Dijkstra adds (D1-D10). On 2430 of 2525 transactions it gives the 11.2.4 oracle's verdict, TxId, re-encoding and offset. It refuses the 43 residual ones (Haskell refuses them with `WrongEra`), and 52 inherit Conway-decoder disagreements (third row). All 600 devnet `apply_tx` rows match ([gap](../specs/gaps/serialization.md#serialization-a-dijkstra-gentx-is-refused-where-conways-decoder-accepts-and-dijkstra-only-content-is-a-decode-failure)). The four `GenTx_Dijkstra`/`GenTxId_Dijkstra` golden and one CDDL strict xfails XPASS and are deleted, and Dijkstra leaves the M7.1.13a row above. It is an enabler: it closes no finding, and these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The residual: a Dijkstra transaction of Dijkstra-only content (guards, PlutusV4, body keys 23-27, indefinite strings and tuples, pool BLS keys, `PParamsUpdate` keys 34-56, cardano-ledger's Dijkstra `golden/tx.cbor`) is a decode failure in vibe. Haskell decodes it and its Conway mempool answers `WrongEra` (`err_cbor` `8282076844696a6b73747261820666436f6e776179`). The verdict is the same, but once wired the session differs: N2C gets a closed connection instead of `MsgRejectTx`, and N2N a protocol error instead of a quiet drop. 43 oracle rows and 50 devnet `apply_tx` rows | upgrade track (full Dijkstra decoder) | VNODE-598 | `gaps/serialization.md` (the Dijkstra GenTx entry); `ledger/eras/dijkstra/tx.py` docstring; `test_dijkstra_gentx.py` (`residual`) | the upgrade track's Dijkstra decoder replaces `_conway`'s refusal with Dijkstra's own decode, keeping Conway's decode for `matchTx` |
| Dijkstra blocks and headers (and the era's queries, results, `ApplyTxErr` and disk values) stay `UnsupportedEra` | upgrade track | VNODE-598 | `divergences/serialization.toml` and `consensus.toml` (the `BHFC-13` upgrade-track entries) | the upgrade track |
| ~~Verdict, outside this module: 52 rows of the Dijkstra corpus inherit vibe's Conway decoder's disagreements with Haskell. 50 hold Plutus data nested past 400 levels, which the pinned fork refuses. 2 hold an indefinite-length vkey in a vkey witness (the probe `residual: indefinite-length vkey`), which the pinned fork accepts and Haskell's Conway decoder refuses with `expected bytes` at version 9. That is a new confirmed field of the known indefinite-bytes gap; M7.1.10b's `check_tx_wits` refuses it, so with M7.1.10b merged the count is 50 (`test_dijkstra_gentx.py` checks either). The wave K review's structural fuzz (300 mutations of the Conway-accepted probes under index 7, e4 oracle) adds the other direction of the same gap: an input's TxId (body keys 0 and 13), a datum's bytes or a PlutusV3 script given as indefinite-length bytes is decoded by Haskell's Dijkstra decoder (version 12) and refused by its Conway decoder, so Haskell answers `WrongEra`, while vibe's Conway decoder (the pinned fork) accepts the re-encoding and would hand the transaction to the Conway ledger (9 of 300 rows; the M7.1.10b walker already covers the vkey, bootstrap and native-script fields) Wave O: the indefinite-bytes half is done by the M7.1.4e repin (the vkey rows agree, `test_dijkstra_gentx.py` checks `inherited == 50`; the fuzz direction now refuses at Conway's decode, the residual class, same verdict); the 50 deep-data rows wait on `m7.1.11-data-nesting-depth`.~~ Done by the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up): the 50 deep-data rows agree (fork PR #21); `test_dijkstra_gentx.py` checks `inherited == 0` | M7.1.4d repin (pycardano fork lane) | VNODE-686 | `gaps/serialization.md` "the pycardano fork accepts indefinite-length byte strings in hash and bytes fields"; the `inherited == 52` count in `test_dijkstra_gentx.py` | the repin onto fork main (PR #19) and `m7.1.11-data-nesting-depth`; re-check the vkey case, then lower the count |


Wave K, M7.1.15a pre-conway-tx-decoders (VNODE-721, part of VNODE-561; branch `m7.1.15a-pre-conway-tx-decoders`). Shelley to Babbage transactions decode as each era's own Haskell decoder does at its `eraProtVerLow`, registered in the `GenTx` registry (indices 1-5) and as the eras' block tx parts. The checks: 5805 oracle rows as `tx` and `gentx`, 97 native-script rows (added by the wave K review, which wired `dec_timelock` into the era walks: the fork took out-of-range `RequireMOf` counts and slots), 2398 `matchTx` rows (Babbage `GenTx`s on the Conway devnet ledger), and the preview fixture's 432 Alonzo blocks. 21 golden and 5 CDDL strict xfails flipped. An enabler: it closes no finding, and these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The 1.15 full-history gate: every pre-Conway tx in the ~~preview and~~ preprod history decodes with Haskell's TxIds ~~(the fixture holds only 2 Alonzo txs)~~. Preview done in wave R (M7.1.15, branch `m7.1.15-pre-conway-tx-decoders`): every Alonzo and Babbage block (13,012 and 2,330,997), transaction (4 and 4,820,144) and output (7 and 18,559,703, plus 1,105,105 collateral returns) decodes byte-faithfully with the era decoders at `eraProtVerLow`, 0 failures, equal to db-analyser 11.2.4; the 5,836 pre-Conway sample transactions have Haskell's TxIds as `tx` and as `gentx` (e4). The preprod history, Shelley to Mary (preview has none) and the PV 11 tail are the wave R M7.1.15 row below | M7.1.15 pre-conway-tx-decoders | VNODE-561 | `subsystems/serialization.md` held table; `preview-history/summary.json` | preview done; the rest is the wave R row below |
| A pre-Babbage `TxOut` in a ledger state (`ledger_state_codec._dec_cbor_tx_out` raises `NotImplementedError` for a `ShelleyTxOut` with a Mary value and for an `AlonzoTxOut`) | M7.1.15 | VNODE-561 | `subsystems/serialization.md` held table (1.8 row) | M7.1.15 decodes pre-Babbage UTxO states (no Mithril start needs one) |
| ~~Verdict: pre-Conway genesis delegation and MIR certificates and protocol-parameter updates have no verdict (`NotImplementedError` naming VNODE-687): 20 probe rows, the 5 `tx.cbor` goldens, 15 `Block_*` goldens and the Alonzo `block.cbor`, all strict xfails~~ Done in wave O (M7.1.4e repin onto pycardano fork main 049db84, branch `m7.1.4e-pre-conway-decode-coverage`): all 41 strict xfails deleted (20 probe entries: 10 rows, a genesis delegation and an update per era, as `tx` and `gentx`; 21 goldens: 5 `tx.cbor`, 15 `Block_*`, the Alonzo `block.cbor`). | M7.1.4e repin (vibe lane, branch `m7.1.4e-pre-conway-decode-coverage`) | VNODE-687 | `divergences/serialization.toml` (m7.1.15a block, golden entries re-owned); `gaps/serialization.md` "Shelley to Babbage transactions" | Elder merges pycardano PR #18 and the pin moves |
| The ledger oracle's `apply_tx` takes no Shelley, Allegra, Mary or Alonzo `GenTx`, so `matchTx` end to end is checked for Babbage only (4 skipped tests name the card). The op source and its spec are written for the oracle lane | the oracle lane | VNODE-721 | `test_pre_conway_tx.py::test_match_tx_other_eras_need_the_oracle_op` | a new image with the op; then `run_apply` takes an era |
| ~~Verdict: the 1.11 fork-defect classes also apply to these eras (18 probe rows, strict xfails): indefinite-length asset names, the 1489-asset compact bound, a PlutusV3 reference script in Babbage, and Plutus data nested 450 deep. The wave K review's structural fuzz (1500 mutations of the accepted probes, all five eras, against the e4 oracle as `gentx`) found the indefinite-bytes class is wider here than the asset names: an input's TxId, the auxiliary-data hash, key hashes and script bytes given as indefinite-length bytes or text are accepted by the pinned fork and refused by Haskell (`expected bytes` / `expected string`, definite below 12) in every era (60 rows), and they survive `matchTx`, since Conway's decoder is the same fork. No other class was found (the other 5 were the deep data) Wave O: the indefinite-bytes class is done by the M7.1.4e repin (the 6 asset-name strict xfails deleted; fork PR #19 reads every bytes field definite below 12); 12 strict xfails remain (the 1489-asset bound, a PlutusV3 reference script in Babbage, data nested 450 deep).~~ Done by the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up): the 12 remaining strict xfails XPASSed and were deleted | M7.1.4d repin | VNODE-686 | `divergences/serialization.toml` (m7.1.15a block); `gaps/serialization.md` fork-defect entries | the VNODE-686 repin |
| The Alonzo node-issue-4228 block's minimum fee (`alonzoMinFeeTx` = 1006053). The block now decodes at `eraProtVerHigh`; the fee half of Haskell's test is not run | M7.4.5 fees-minutxo | VNODE-561 comment | `golden.py` `DECODE_GAPS` | M7.4.5 adds an Alonzo fee function |
| A pre-Conway decode failure found by the fork reports the fork's offset and text (the table walk's refusals carry Haskell's offsets) | M7.1.4d / M7.1.4e (text only) | VNODE-686 | `gaps/serialization.md` "Shelley to Babbage transactions" | the fork's failure texts are Haskell's |

Wave O, M7.1.4 part 1.4e vibe half (VNODE-687, branch `m7.1.4e-pre-conway-decode-coverage`): the pycardano pin moves from 91a27fc (fork PR #16) to fork main 049db84 (PRs #17, #18 and #19); cbor2 stays at 6.1.5.post5. M7.1.15a's `NotImplementedError` for genesis delegation, MIR and update proposals is gone (the fork decodes them); 69 strict xfails XPASSed and were deleted (41 VNODE-687, 28 fork main / PR #19). Agreeing with the e4 oracle's frozen tables: `pre_conway_tx` 5799 of 5805 rows as `tx` and `gentx`, `gentx` 1179 of 1179, `conway_tx` 1815 of 1857 (probes, mutations and the witness group), `tx_out` 253 of 265, `certs_governance` 367 of 367 (verdict and offset; 14 text-only), `dijkstra_gentx` 2475 of 2525 (the 50 deep-data rows inherited), and the fork's own 2778 frozen verdicts all agree through vibe's decoders. Folded in: S5's `trans_tx_cert` now gives `DCertGenesis` / `DCertMir`, so all 100 Babbage translation instances are compared byte for byte (990 `ScriptContext` cases added from the e4 oracle). These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The rest of the VNODE-686 repin: cbor2 6.3.0.post1 and dropping vibe's tag-30 `semantic_decoders` override. The cbor2 half is done in wave S (M7.1.4d, the catch-up with `main`): vibe pins cbor2 6.3.0.post1 with the merge commits of pycardano#23 (`d90657b`) and uplc#23 (`a87125d1`), which bump the forks' cbor2 index to the same release; the tag-30 override stays held (the "Fork-only verdict" row of the wave H table). The pycardano half is done: the repin onto pycardano fork main 796d8a8 (2026-12-26, PR #286 catch-up) brings fork PRs #20, #21 and #22 on cbor2 6.1.5.post5 (fork main pins the same cbor2 index), and their strict xfails XPASSed and were deleted | cbor2 fork lane, then S1 | VNODE-686 | `pyproject.toml` (the cbor2 index); `gaps/serialization.md` "the cbor2 fork decodes a tag-30 rational with a null denominator" | the cbor2 release exists |
| Text and offset only: a bignum where a tag-30 rational is due. Haskell's `assertTag 30` peeks the token and fails at its start with "Expected tag" (Plain.hs:180-189); vibe's `BoundedRatio.decode` reads the tag and fails after it with "Expected tag 30" (fork row `s7 rational bignum as pool margin`, new with fork PR #19; the verdict agrees). The binary layer's `assert_tag` is already Haskell's (wave X moved the row from VNODE-465 to M7.4.1's card) | M7.4.1 (`ledger/core/base_types.py` `BoundedRatio.decode`) | VNODE-445 | `OFFSET_ONLY` in `test_certs_governance.py` | the decoder calls `assert_tag` |
| Re-freeze the pre-Conway mutation corpus from the whole era `tx.cbor` goldens: its base still drops the update and the genesis delegation and MIR certificates, as chosen when the fork could not decode them (the whole goldens and the probes are checked) | M7.1.15 pre-conway-tx-decoders | VNODE-561 | `pre_conway_tx_vectors._ledger_golden_without_unjudgeable` docstring | the next re-freeze of `pre_conway_tx.oracle.jsonl` |

Wave K, M7.1.14a legacy-serialization dead code and import ratchet (VNODE-714, part of VNODE-553; branch `m7.1.14a-legacy-dead-code`). It deleted what no src path reached in `serialization/{block,transaction,legacy_cbor}.py` and froze their importers (`LEGACY_SERIALIZATION_IMPORTERS` in `tests/binary/test_forbidden_imports.py`: may only shrink). It closes no finding on its own, and it is not a cutover, so it needs no `m7.int.c3` rehearsal. One row per live legacy path, each naming the replacement it waits for:

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| `node/peer_manager.py`: legacy header, block and body decode (`decode_block_header_raw`, `block_hash`, `decode_block_header_from_array`, `decode_block_body_from_array`; the header and tx-body re-encodes). Closes BHFC-1's network residual, SER-1, SER-16 | M7.7.12 n2n-diffusion-wiring / M7.7.8 chainsync-client (S7, the receive path) | VNODE-553 (module card) | `LEGACY_SERIALIZATION_IMPORTERS`; serialization subsystem 1.14a paragraph | the receive path decodes through `ledger/eras/block.py` and keeps the original bytes |
| `storage/chaindb.py`: `decode_block_header_raw` for the VRF tie-break and a header re-encode. Closes CRYPTO-6, CPH-17 | M7.6.9 chaindb-cutover (S6) | VNODE-553 (module card) | `LEGACY_SERIALIZATION_IMPORTERS` | M7.6.9 |
| `vibe-tools` `conformance/blockdiff.py` (wave J's M7.0.11a block differential, merged from main in wave K): its legacy-ChainDB adapter passes the header as `legacy_cbor.CBORTag(24, ...)`, the one importer the ratchet gained in the merge. Tooling only, no verdict | M7.6.9 chaindb-cutover (S6), with M7.0.11 | VNODE-553 (module card) | `LEGACY_SERIALIZATION_IMPORTERS` | M7.6.9 switches the adapter to the new ChainDB |
| `sync/replay.py`: `decode_block_body_from_array` (tx ids from re-encoded bodies) and a header re-encode. Closes LTX-6, EPOCH-07, SER-2, CRYPTO-5, EVID-MISS-2 | M7.6.9 chaindb-cutover (S6) | VNODE-553 (module card) | `LEGACY_SERIALIZATION_IMPORTERS` | M7.6.9 |
| `node/run.py` and `sync/mithril.py`: legacy header decode at boot and in the Mithril nonce bootstrap. Closes STOR-IV-5. `run.py`'s thread-stack comment (`run_node`) also still gives nested Plutus Data as the reason for the 64 MiB stacks; text only, it rides with the next `run.py` change | M7.3.14b mithril-nonce-bootstrap deletions (S3b) / M7.6.9 (S6) | VNODE-523, VNODE-553 | `LEGACY_SERIALIZATION_IMPORTERS`; `legacy_cbor.py` deep-stack comment | 3.14b deletes the bootstrap and 6.9 the boot re-decode |
| `consensus/shelley/select_view_bridge.py`: the chain-order view from `decode_block_header`/`decode_block_header_raw` | S3 / M7.6.9 | VNODE-553 (module card) | `LEGACY_SERIALIZATION_IMPORTERS` | the bridge reads the strict header (`ledger/eras/block.py`) |
| `ledger/byron.py`: `legacy_cbor.CBORTag` and `dumps` in the legacy Byron types | M7.4.27 byron-ledger-pbft (S4) | VNODE-584 | `LEGACY_SERIALIZATION_IMPORTERS` | M7.4.27 lands |
| `legacy_cbor` as the codec of the legacy modules (network codecs, forge, node, legacy ledger, `testing/chain_blocks.py`; 25 src files reach the three modules, the two legacy decoders included). Closes SER-M2 | M7.4.26 ledger-legacy-removal / M7.1.14 final, with each codec's owner (the dependency-audit table) | VNODE-553 | `docs/reference/dependency-audit.md` "Modules on `legacy_cbor`" | every codec user is off it |
| The remaining 1.14 work: delete `serialization/block.py`, `serialization/transaction.py` and `legacy_cbor.py`, their tests and benchmarks, extend the guard to every surviving path, and re-run the full-preview-history decode check (closes SER-12 and the rest of the list above with the last path) | M7.1.14 (S1) | VNODE-553 | VNODE-553 card | M7.6.9, M7.7.12, M7.8.9, M7.2.7, M7.8.7, M7.1.12 and M7.1.13 merge, then the `m7.int.c3` rehearsal |

Wave K, M7.3.9b local half (VNODE-683, branch `m7.3.9b-praos-header-evidence`; advances CPH-1, EPOCH-19, CRYPTO-2, CRYPTO-4 and CRYPTO-10, which close with the rows below). Built with Haskell-forged data: the replay harness, a six-epoch `db-synthesizer` chain (161 headers, zero rejections, seven db-analyser `HeaderState`s equal byte for byte, every ledger view equal to the e4 oracle's), ten mutation checks, and the 3.9 cleanup. These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| ~~The preview replay: every header of the last 3 or more epochs from a db-analyser snapshot, zero rejections, and the final `HeaderState` equal to `db-analyser --store-ledger` at the final slot~~ Done in wave R for preview (8,814 headers, epochs 1036-1039, 0 rejections, every `HeaderState` equal; see the wave R M7.3.9b table below). The preprod half moved to that table. The harness takes a replay directory unchanged (`start` naming the first snapshot); `test_live_chain_last_epochs_replay_equals_db_analyser` reads it from `VIBE_PREVIEW_HEADER_REPLAY` / `VIBE_PREPROD_HEADER_REPLAY` and skips naming VNODE-683 | M7.3.9b (S3a) | VNODE-683 | `development/subsystems/consensus.md` S3a 3.9b row; `tests/conformance/consensus/test_praos_header_replay.py` | preview done; preprod in the wave R table |
| The crafted mutations of real headers (truncated KES signature, foreign VRF output, OCert counter +2 and −1, KES period past `maxKESEvo`, unregistered VRF key) sent to a live 11.2.4 node, with the same `PraosValidationErr` constructor from vibe and Haskell. vibe's own verdicts for the mutation kinds are pinned by the replay's mutation checks | devnet lane M7.0.6, with M7.3.9b | VNODE-683 | same subsystem row | a devnet run under the devnet lock |
| `docs/status/m7.3.9.toml` (M7.3.9 is done only when 3.9a and 3.9b are) | M7.3.9b (S3a) | VNODE-576, VNODE-683 | same subsystem row | the two rows above |

Wave K, M7.5.9b txinfo-conway-v3, vibe half (VNODE-564): the PlutusV3 translation for Conway (branch `m7.5.9b-txinfo-conway-v3`), closing PLU-11 and PLU-12. The two M7.5.10 and ledger-oracle rows of the fork half above stay as they are. No `docs/status/m7.5.9b.toml` yet: the card's live cardano-cli checks need the devnet.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| Text only: the `ConwayContextError` CBOR encoder (`encode_conway_context_error` raises; tags 8 to 15 need `TxCert`, `PlutusPurpose AsItem`/`AsIx` and `VotingProcedures` encoders) | M7.8.10 (N2C `ApplyTxErr`), with M7.1.9's encoders | VNODE-531 | `gaps/plutus.md` "the `ConwayContextError` CBOR encoder is not ported"; the function's docstring | those encoders exist |
| A ledger-oracle op `plutus.tx_info` (`toPlutusTxInfo` on a transaction, its UTxO and a protocol version, answering the `TxInfo` `Data` or the `ContextError`), so the PV 11 disjointness error and the V1/V2 rejections are live Haskell answers (today: the Haskell source's order and values) | ledger-oracle lane | VNODE-564 comment (the op spec) | `test_context_error_live` in `test_txinfo_v3.py` and `test_txinfo_v1v2.py` (skipped); `gaps/plutus.md` "PlutusV3 reference inputs must be disjoint from the inputs" | the op is in a pinned image |
| A per-case `check_gap` for `ledger/translations`: `CHECK_GAPS` still lists the whole kind, though the Conway case now recomputes as Haskell does | conformance tooling, with M7.5.11 | VNODE-575 | `gap-analysis.md` "the ledger translations goldens are round-tripped but the TxInfo is not recomputed"; `test-matrix.md` | M7.5.11 recomputes Alonzo and Babbage (then the kind leaves `CHECK_GAPS`) |

Wave K, M7.5.10 ledger-evaluate (VNODE-571, branch `m7.5.10-ledger-evaluate`, closes CRYPTO-17 and PLU-15): the ledger's phase 2 for Conway (`ledger/eras/alonzo/plutus/collect.py`, `ConwayPlutusEvaluator`), checked on 52 transactions through the 11.2.4 node's `applyTx`. It is not wired into any live path. No `docs/status/m7.5.10.toml` yet: the live devnet battery remains.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The live cardano-cli battery on the devnet: Plutus transactions submitted to the devnet's Haskell nodes and to vibe, including the devnet `script_data_hash` strict xfail and the deep `NamedDeBruijn` printer layouts | devnet lane M7.0.6 with M7.5.10 | VNODE-571 | strict xfail in `tests/plutus/test_cost_models_haskell.py`; `gaps/plutus.md` "the ported printer is verified on a finite set of layouts"; `subsystems/plutus.md` "Held for later (S5)" | a devnet run |
| A cost-model `ParameterChange` enacted through governance (proposal, DRep and committee votes, ratification, enactment at the epoch boundary), then a script affordable only under the new model; 5.10 shows the same verdicts with the protocol parameters before and after as two derived snapshots | ledger-oracle lane, with M7.5.10 | VNODE-571 (the oracle-op spec) | `tests/plutus/ledger/test_phase2_haskell.py` module docstring (`cost_model_change_before`/`_after`) | the oracle applies blocks, or governance actions, to a snapshot with known DRep, pool and committee keys |
| Text only: the `pretty pwcArgs` lines of the `PlutusFailure` text (`script_failure_message` raises); the header lines and the base64 blob already equal Haskell's | M7.8.10 (N2C `ApplyTxErr`) | VNODE-531 | `gaps/plutus.md` "the `PlutusFailure` text stops before the script's arguments" | plutus-ledger-api's `Pretty` instances are ported (best in the uplc fork) |
| Text only: `CollectError` payloads for certifying, voting and proposing purposes and for `BadTranslation` (`encode_collect_error` raises for them; `NoRedeemer` for spending, minting and withdrawing, `NoWitness` and `NoCostModel` are written and `NoCostModel` matches Haskell's bytes) | M7.8.10, with M7.1.9's encoders | VNODE-531 | `encode_collect_error` docstring (`ledger/core/plutus/evaluate.py`) | the `TxCert`, `Voter` and `ProposalProcedure` encoders exist |
| Wiring `ConwayPlutusEvaluator` into UTXOS in place of 4.9a's pending seam, bridging 4.9a's `ConwayTx` and in-state `UTxO` (`CompactTxOut`) to the facade `Tx` and `TxOut` the translation reads; 4.9a's `conway/utxo.py` scripts-needed helpers and 5.10's private ones must become one | M7.4.9b (S4a) | M7.4.9b card | `collect.py` module docstring; `subsystems/plutus.md` "Held for later (S5)" | 4.9a merges and 4.9b swaps the seam |
| Text only, found merging #284 into wave O: with 5.10's `encode_plutus_with_context` in, 4.9a's UTXOS vector `r01-failing-script-flagged-valid` gives Haskell's verdict and message unsubstituted, but the `PlutusFailure` base64 reconstruction encodes the fake evaluator's `PlutusWithContext` (placeholder script arguments, 28 bytes; Haskell's 1568 carry the transaction's `ScriptContext`). Strict xfail `test_failed_unexpectedly_unsubstituted_is_haskells_bytes` (LTX-12); 4.9a's "needs module 5.10" test is replaced by it and by `test_failed_unexpectedly_unsubstituted_gives_haskells_verdict` | M7.4.9b (S4a) | M7.4.9b card | `divergences/ledger-tx.toml`; `tests/conformance/test_utxos_matches_haskell.py` | 4.9b's collect builds the real `PlutusWithContext` (the row above) |
| The skipped `test_context_error_live` of 5.9a/5.9b can now reach Haskell's `ContextError` through `applyTx` on a derived snapshot (`tests/plutus/ledger/phase2_fixture.py`), as 5.10's `BadTranslation` cases do (the V1 inline-datum one and, since the wave K review, the PV 11 reference-input overlap), without the `plutus.tx_info` op | M7.5.9a/M7.5.9b (S5) | VNODE-555, VNODE-564 | `test_txinfo_v1v2.py`, `test_txinfo_v3.py` skip reasons | Elder picks the route (fixture or op) |

Wave K, M7.5.6 part 5.6 (VNODE-479, branch `m7.5.6b-cek-differential`; closes the verification of PLU-13 and PLU-14): the random-term differential in the uplc fork (theeldermillenial/uplc#20, merged; in vibe's `vendor/uplc` pin, c425ecff, since the wave K upkeep). Every one of its 2702 terms agrees with the plutus 1.71.0.0 `uplc`; these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The timing gate on the devnet host (the benchmark is uplc#20's `benchmarks/cek_max_budget.py`; M7.5.12 starts only if it fails) | devnet lane (M7.0.6) with M7.5.6 (S5) | VNODE-479; M7.5.12 is VNODE-578 | `docs/status/m7.5.6.toml` summary; `subsystems/plutus.md` "Timing feasibility" and "Held for later (S5)" | a devnet run under the devnet-run lock |
| Text only: the fork prints the BLS12-381 builtin names with the enum's capitals (`bls12_381_G1_Add`, `bls12_381_finalVerify` as `bls12_381_FinalVerify`); Haskell prints `bls12_381_G1_add`, `bls12_381_millerLoop` and so on. The parser reads both, flat is unaffected and no verdict changes; it shows only in printed terms (an evaluation error's cause, `uplc` output) | uplc fork lane, M7.5.1 core-ast-flat (S5) | VNODE-443 (comment) | this row; `tests/test_random_term_differential.py` `_same_result` folds builtin names | the fork prints Haskell's builtin names (`uplc.ast._dumps_term`) |

Wave O, M7.3.8d byron-block-integrity (VNODE-747, branch `m7.3.8d-byron-block-integrity`): Byron's `verifyHeaderSignature`, `verifyHeaderIntegrity`, `verifyBlockIntegrity` and `blockMatchesHeader` as a library, and the combinator's `blockMatchesHeader` for a Byron pair. All 46 Haskell-written preprod Byron blocks and the consensus goldens pass; 19 signatures judged by db-analyser 11.2.4 (every key class, small-order and mixed-order included) and 53 rows (mutations and multi-transaction Merkle roots, whose `blockMatchesHeader` is measured with ouroboros-consensus's own) get Haskell's verdict ([gap](../specs/gaps/consensus.md), "Byron block integrity"). It closes no finding on its own; these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| The live oracle rows: a Byron branch of the ledger-oracle `block_integrity` op (inputs the disk block, `byron_epoch_slots`, `protocol_magic`; outputs `matches_header`, `header_signature`, `header_integrity`, `integrity`) | oracle lane (ledger-oracle image queue) | VNODE-747 | `test_byron_integrity.py::test_rows_agree_with_the_oracle` (skips naming the card); the op spec handed to the oracle lane | the op is in a pinned image |
| The storage call site: `cardano_check_integrity` takes a `ByronBlockConfig` (`byron_block_config` of the Byron genesis) and runs `verify_block_integrity` for era 0; flip its strict Byron xfail | M7.2.7b imm-cutover (S2) | VNODE-747 comment | `gaps/storage.md` (ImmutableDB and VolatileDB integrity entries) | M7.2.7b lands |
| The receive path: `hard_fork_block` builds a Byron `HardForkBlock` (and `get_header_fields` answers for it), so `read_cardano_block` and the client's body check take Byron blocks; `estimate_block_size` of a Byron header | M7.7.9 blockfetch-client (S7) | VNODE-705 comment | `gaps/networking.md` "Byron and Dijkstra pairs fail closed" | M7.7.9 takes Byron blocks |
| The Byron PBFT header check must verify with `ledger.eras.byron.signing.verify_signature_raw` (the measured `CC.verify` rules), not `crypto.dsign.ed25519_verify` | M7.4.27 byron-ledger-pbft (S4, DEFER-LOW) | VNODE-584 comment | `gaps/consensus.md` "Byron block integrity" | M7.4.27 lands |
| Two Byron configs share the name `ByronBlockConfig` (`consensus.byron.integrity`, the integrity config; `consensus.config.supports_node`, the partial `ConfigSupportsNode` one); merge them into one `BlockConfig ByronBlock` | M7.4.27 byron-ledger-pbft (S4) | VNODE-584 comment | `consensus/byron/integrity.py` `ByronBlockConfig` docstring | M7.4.27 builds the Byron `TopLevelConfig` |

Wave R, M7.1.12 part 1.12 C2 gate (VNODE-534, branch `m7.1.12-block-body-integrity-forge`; closes LTX-16 and SER-15). The full preview history decodes with vibe's strict codecs and agrees with db-analyser 11.2.4 on every block (`python -m vibe.tools.oracle.preview_history`; `tests/conformance/vectors/serialization/preview-history/`). These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| M7.1.12 C2 gate on preprod (the plan's preprod sample) and on the PV 11 / van Rossem preview tail (post-May-2026 blocks) | M7.1.12 (S1) | VNODE-534 | `summary.json` provenance (chunks 00000-20780, tip slot 89,771,093); `test_full_preview_history` skip | a preprod or post-May-2026 preview ImmutableDB is available (Elder decides) |
| Haskell TxIds for every tx (block_txids oracle op; the sample covers 7,434 of 5,889,774) | ledger-oracle lane (S0a) with M7.1.12 | VNODE-534 | `test_preview_history_every_txid_is_haskells` skip reason; oracle README "Not built yet" line | a pinned oracle image with the op |

Wave R, M7.1.15 part 1.15 full-history gate (VNODE-561, branch `m7.1.15-pre-conway-tx-decoders`; an enabler, it closes no finding). Every Alonzo and Babbage block, transaction and output of the preview history decodes with the era decoders and agrees with db-analyser 11.2.4 (`python -m vibe.tools.oracle.preview_history --pre-conway`; the `txouts` rows of `preview-history/summary.json` and `preview-history/pre_conway_tx.oracle.jsonl`). These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| M7.1.15 full-history gate for Shelley, Allegra and Mary (no blocks on preview) and the preprod history, plus the PV 11 preview tail | M7.1.15 (S1) | VNODE-561 | `summary.json` provenance; `test_preview_pre_conway_history` skip | a preprod or post-May-2026 preview ImmutableDB is available (Elder decides) |
| Haskell TxIds for every pre-Conway tx (the `block_txids` op specified for VNODE-534; the sample covers 5,836 of 4,820,148) | ledger-oracle lane (S0a) with M7.1.15 | VNODE-561 | `test_preview_pre_conway_every_txid_is_haskells` skip reason; the VNODE-534 op spec | a pinned oracle image with the op |
| Tooling, no verdict: `pre_conway_tx_vectors --check` in a fresh worktree redraws a different Hypothesis mutation corpus (3,302 of 5,805 rows differ in name and patch; the apply rows are identical), so it reports DIFFERENT although the frozen rows' answers are e4's (`test_frozen_vectors_are_the_live_oracles` passes) | M7.1.15 (S1) | VNODE-561 | `subsystems/serialization.md` (1.15a evidence) | the row-747 re-freeze; make the draw independent of the loaded modules or compare answers only |

Wave R, M7.3.9b part 3.9b, the preview replay (VNODE-683, branch `m7.3.9b-praos-header-evidence`; advances CPH-1, EPOCH-19, CRYPTO-2, CRYPTO-4 and CRYPTO-10, which close with the rows below and the two wave K rows still held). Every one of the 8,814 Conway headers of preview epochs 1036-1038 and the head of 1039 validates from a db-analyser 11.2.4 snapshot at the first block of epoch 1036, and the `HeaderState` at each of the six later snapshots, the final slot 89,771,093 included, equals db-analyser's byte for byte (`tests/conformance/vectors/consensus/praos-header-replay-preview/`). These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| M7.3.9b replay on preprod and on the PV 11 / van Rossem preview tail (post-May-2026 headers, minor version 11.7; the "Header minor protocol version 11.7" row) | M7.3.9b (S3a) | VNODE-683 | the `[preprod]` skip of `test_live_chain_last_epochs_replay_equals_db_analyser`; `subsystems/consensus.md` 3.9b row | a preprod or post-May-2026 preview ImmutableDB is available (Elder decides) |
| Test only, no verdict (the code matches Haskell): nothing pins the strict `<` of `reupdateChainDepState`'s candidate-nonce cut-off (`slot + praosRandomnessStabilisationWindow < firstSlotNextEpoch`, Praos.hs:519). A `<=` mutant of `reupdate_chain_dep_state` survives the consensus tests and this preview replay, because no header of epochs 1036-1039 sits exactly on a cut-off slot (the nearest are 2, 6 and 18 slots away). A header at exactly `firstSlotNextEpoch - window` would freeze the candidate in Haskell and not in the mutant, so every VRF check of the next epoch would differ | M7.3.3 praos-state (S3a) | VNODE-541 | this table (wave R review of M7.3.9b) | a unit test of `reupdate_chain_dep_state` at the cut-off slot and one before it, when Elder reopens test hardening |
| The replay from `Origin` (the preview run starts at epoch 1036): the Alonzo-era TPraos headers and a Babbage-era ledger view (the pre-Conway governance-state decode) | M7.3.18 tpraos-validation (DEFER-LOW) and the ledger lane (pre-Conway `PParams`/governance state; the 3.13b "Babbage ledger view" row) | VNODE-585, VNODE-683 | `vibe.tools.oracle.praos_header_replay` docstring; `subsystems/consensus.md` 3.9b (a) on preview | M7.3.18 and the pre-Conway governance-state decode land |

Wave X, M7.1.1b decoder-error texts (VNODE-465, branch `m7.1.1b-decoder-error-texts`; completes SER-5). The binary layer's failures carry Haskell's whole texts: the `Buildable DecoderError` instance (`build_decoder_error`, every error's `str()`, so every `cborError` path), the derived `Show` (`show_decoder_error`), `guardFixedSized` and `packedBytesSizeGuard` (`decode_fixed_sized`), `decodeSparseKeyed`, nested CBOR's label and offset, and cborg's indefinite-start texts. All 466 failure rows of the primitive oracle table, the 85 refused Praos and 180 of the 185 refused TPraos header rows compare whole; the three `decodeHash` rows left `TEXT_ONLY` in `test_certs_governance.py`, and `check_tx_wits` gives Haskell's offset and text on the 29 witness rows it refuses itself. `docs/status/m7.1.1.toml` stays *merged*: one acceptance item of the card is still open, the LIVE-9 preview blocks as goldens (first row). These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| Acceptance (LIVE-9, the card's 2026-12-21 addition): the three preview blocks with deep values as raw golden vectors: #4,661,680 (slot 122,726,746, a 500-deep redeemer datum) and the blocks at slots 127,055,999 and 127,062,625 (metadata 16,053 and 4,000 deep). The behaviour is covered (20,000-deep synthetic items in `test_reader_robustness.py`, the 100,000-deep Data oracle cases); the real bytes are not in the repository, and the wave R preview history stops before them (the PV 11 tail) | M7.1.1 binary decoder (S1); VNODE-619 holds the first block for M7.5.2's Data decoder | VNODE-465 | the card's LIVE-9 comment; this row | the block bytes from the preview host, or a post-May-2026 preview ImmutableDB; then `m7.1.1.toml` becomes *verified* |
| Text only: a VRF output in indefinite-length chunks below version 12. Haskell's `DecCBOR (OutputVRF v)` reads a `ByteArray` (`expected string`); vibe's `CertifiedVRF.decode` reads bytes (`expected bytes`), same verdict and offset (TPraos row `preview/eta_output_chunked`, versions 2 to 6) | M7.1.5 Praos headers (S1; `crypto/vrf.py` `CertifiedVRF.decode`) | VNODE-503 | `gaps/serialization.md` "a VRF output in indefinite-length chunks"; `TEXT_ONLY` in `tpraos/test_header_oracle.py` | the output is read with `decode_byte_array` |
| Text only: decoders outside the binary layer that `fail` with their own words still say what they said: `BoundedRatio.decode`'s "Rational: size mismatch" and "Denominator cannot be zero" (M7.4.1), and `consensus/protocol/praos.py`'s OCert-counter key and nonce hashes (`PackedBytes 28: wrong length, ...` where Haskell's `praos_state_decode.oracle.jsonl` rows `counters_key_27/29` and `nonce_hash_31/33` say `Number of bytes mismatch. Expected N number of bytes, but got M`; M7.3.3 Praos state). Found by the wave X review: `consensus/protocol/pbft_state.py`'s PBFT key hash says `AbstractHash: expected 28 bytes, got N`, where Haskell's `DecCBOR (AbstractHash algo a)` runs `cborError (DecoderErrorCustom "AbstractHash" "Bytes not expected length")` (cardano-ledger eras/byron/crypto Hashing.hs:155-165; M7.3.15); `ledger/core/state_codec.py`'s BLS point says `decodeFixedSized: expected N bytes, got M`, where Haskell's `failDecodeBLS` says `VerKeyDSIGN BLS12381DSIGN: deserialisation failed (...)` (cardano-base-leios BLS12381/Internal.hs:112-114, 403-412; the Leios committee, upgrade track); and `crypto/text_envelope.py` reads the Ed25519 and VRF keys of a key file with the hash text (`decode_fixed_sized` without a type), where their `guardFixedSized` names the type (`PinnedSizedBytes 32`, `VerKey`; key files only, M7.1.2). The verdicts and offsets agree; each can now call `fixed_size_failure` or raise the typed `DecoderError` | M7.4.1 base types (S4); M7.3.3 Praos state (S3); M7.3.15 era translations (S3); upgrade track; M7.1.2 text envelopes (S1) | VNODE-445; VNODE-541; VNODE-530; VNODE-598; VNODE-472 | this row | a test of that decoder compares whole texts |

Wave X, status close-outs for M7.3.1 (VNODE-532), M7.3.8 (VNODE-570) and M7.3.13 (VNODE-516) (branch `m7.3.x-status-closeouts`). M7.3.1's narrowed grep gate is a test (`packages/vibe-cardano/tests/consensus/test_dead_code_gate.py`) and `docs/status/m7.3.1.toml` is `verified`. `docs/status/m7.3.8.toml` (closes CPH-2, CPH-15 and BHFC-M3 in library form) and `docs/status/m7.3.13.toml` (closes CPH-4 and BHFC-12 in library form) are `merged`; M7.3.13's open items are the wave H rows above (M7.3.13c's devnet wrong-era block, the cross-era ledger tick vector, era ledger registration, live use). These items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| M7.3.8's crafted-header check against a live 11.2.4 devnet node: `UnexpectedBlockNo`, `UnexpectedSlotNo`, `UnexpectedPrevHash`, `HeaderSizeTooLarge` and `BlockSizeTooLarge` with the same error class as Haskell (the swapped body is the wave H row above). Needs a crafted-header injector that serves such headers to a live node; none exists in `infra/devnet` yet (3.9b (b)'s live mutations need the same tool) | M7.3.8b (S3a), with the devnet lane M7.0.6 | VNODE-645 | `docs/status/m7.3.8.toml`; [consensus subsystem](subsystems/consensus.md#held-for-later-s3a-and-s3b) 3.8b row | the injector is built and a devnet run under the lock |
| Haskell verdicts for the crafted generic-envelope mutations (block number, slot, previous hash, checkpoint) of M7.3.8a: no ledger-oracle op answers `validateHeader` on its own, so these tests are supporting only (the Haskell-adopted preview chain passing the envelope is the direct evidence) | M7.3.8a (S3a), with the oracle lane | VNODE-570 | [consensus subsystem](subsystems/consensus.md#header-validation-m738a) "Header validation (m7.3.8a)" evidence; [consensus gaps](../specs/gaps/consensus.md) "header validation has no Byron `TipInfoIsEBB` rules" | an op in a pinned ledger-oracle image (Elder's image order), or the devnet row above |
| CPH-M1 (no `blockMatchesHeader` on the receive path): stays open on `m7.3.8.toml`. The library is done for Shelley-based and Byron blocks; the call sites are the wave H row "Receive-path body check (CPH-M1) and the BBODY body-size check" above | M7.7.9 blockfetch-client, M7.4.22 bbody-ledgers-api | VNODE-646 comment | `docs/status/m7.3.8.toml` summary | those modules call `block_matches_header` / BBODY |

Wave X, M7.5.5b builtins-crypto, the Ed25519 half of the card's follow-ups (VNODE-467, branch `m7.5.5d-uplc-ed25519-corpus`; CRYPTO-9 is already closed). The uplc fork's `verifyEd25519Signature` gives the IOG libsodium `dbb48cce` verdict on all 103,110 cases of M7.1.2's corpus and, as programs, under every variant A to G (`packages/vibe-cardano/tests/plutus/test_ed25519_builtin_haskell_corpus.py`); no fork patch was needed. `docs/status/m7.5.5b.toml` stays *merged*; these items stay held.

| Item | Owner (module/lane) | Plane | Where recorded | Unblocks when |
|---|---|---|---|---|
| pyblst built against blst 0.3.15, the version cardano-node 11.2.4 links (its wheel bundles 0.3.16): the pin is approved, but it needs a new pyblst fork | M7.5.5b builtins-crypto (S5), uplc fork lane | VNODE-467, comment of 2026-12-23 | `subsystems/plutus.md` "Held for later (S5)"; `library-audit.md` "Plutus crypto bindings"; `docs/status/m7.5.5b.toml` | Elder approves the pyblst fork, and the uplc fork pins it |
| `blsDeserialize` for the cardano-base serde vectors (strict xfail; no 11.2.4 builtin decodes an uncompressed point) | M7.5.5b builtins-crypto (S5) | VNODE-467 | `subsystems/plutus.md` "Held for later (S5)"; `docs/status/m7.5.5b.toml` | pyblst or the fork gains `blst_p{1,2}_deserialize` |

---

## Acceptance Criteria

The final deliverable must satisfy all of [Pi Lanningham's challenge criteria](../about/challenge.md), verified over a 10-day testing window:

1. Sync from a recent mainnet Mithril snapshot or genesis to tip
2. Produce valid blocks accepted by other nodes on preview/preprod
3. Implement all node-to-node and node-to-client miniprotocols
4. Run in a private devnet alongside 2 Haskell nodes
5. Match or beat Haskell node memory usage over 10 days
6. Agree on tip selection within 2160 slots for 10 continuous days
7. Recover from power-loss without human intervention
8. Agree with the Haskell node on all block/transaction validity and chain-tip selection
