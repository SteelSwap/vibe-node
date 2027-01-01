# Development Log

The development log captures the journey — what we built, what we tried, what failed, and what we learned. Radical transparency means the dead ends get documented too.

Each entry is organized by phase, with specific module and work item details.

---

## M7: Haskell-Fidelity Rework

- **[2026-12-30 — A throw can no longer leave a storage lock held for `close_db` to wait on](2026-12-30-m7-7-12f-throw-safe-locks-storage.md)** (M7.7.12f lane S6)
    - The VolatileDB `RAWLock` is a `general_bracket` over a `MaskedCondition`; the plain storage locks are `MaskedLock`s
    - `copyToImmutableDB`'s wait and `PromiseVar.read_blocking` are STM `retry`s; the queue and promise sections run masked
    - The index cache's load count and the parallel readers' pool can no longer be left counted or holding `concurrent.futures`' global lock
- **[2026-12-30 — A throw can no longer wedge a connection's codecs, watchers, outcome or mux](2026-12-30-m7-7-12f-throw-safe-locks-network.md)** (M7.7.12f, lane S7)
    - The codecs take no lock once the decoders are registered; the control message and fetch request watcher locks are `MaskedLock`s
    - An app's outcome is written in a masked bracket release, as network-mux's job pool does; the mux close waits in STM, not on a future's lock
- **[2026-12-30 — Logging, the deep-stack encode, lazy imports and the run shell's waits survive a throw](2026-12-30-m7-7-12f-throw-safe-locks-runtime.md)** (M7.7.12f S2 and S8)
    - The logging handlers get a masked re-entrant lock (D4 (a)); `legacy_cbor`'s deep-stack section runs masked
    - 159 modules the worker paths import lazily are pre-imported on main; the run shell's hand-over and stop waits are STM
- **[2026-12-30 — A throw can no longer leave the registry's locks held or hit the wrong thread](2026-12-30-m7-7-12f-throw-safe-locks-core.md)** (M7.7.12f)
    - The locks survey: CPython raises a throw after a `with` statement's acquire and before its body, so the release never runs; GHC's `withMVar` has no such window
    - Thread handles pin the thread, not its reused ident; signals reach the main thread as a relay thread's `throwTo`, as cardano-node's handler does
    - The timer lock, `_done`, `Thread.start` and `with_registry`'s exit survive a throw; `MaskedCondition` is the masked condition helper for the lanes
- **[2026-12-28 — The node runs on the ported ChainDB, and the legacy storage is gone](2026-12-28-m7-6-9d-chaindb-cutover.md)** (M7.6.9d, VNODE-566)
    - The boot goes through `openChainDB`, the block path and the forge through `addBlockAsync`, and the servers read the ported follower and iterators
    - The legacy ChainDB, LedgerDB, follower, kernel, replay and nonce cache are deleted; the six C2 gates pass with no xfail
    - Over a copy of the seed-1414 power-loss database the node restores Haskell's chain through block 748
- **[2026-12-29 — Keep-alive's `MsgDone` was sent; the test's peer was cancelled before it read it](2026-12-29-m7-7-12e-close-at-once-keepalive-done.md)** (M7.7.12e)
    - A once-a-day CI flake of `test_close_at_once_tears_the_connection_down`: all three apps `AsyncCancelled`, no `KeepAliveDone` at the peer
    - Haskell queues `MsgDone` before keep-alive's `unregister` can kill the mux, and the mux drains its egress up to 2 s; vibe's muxer writes it before the runner's close, as the event trace shows
    - The harness cancelled the peer's thread as the node's connection ended; it now lets the peer read the close and end by itself (forced interleaving: 5 of 5 failures before, 10 of 10 passes after)
- **[2026-12-29 — A waited-for thread is gone from the registry](2026-12-29-m7-8-11b-ltm-acquire-cancel.md)** (M7.8.11b)
    - `count_resources()` ports `countResources`; the CI-flaky LocalTxMonitor acquire test counts resources instead of OS threads
    - The thread bridge hands over the outcome only after the thread has unregistered, as `waitThread` sees it
- **[2026-12-29 — Haskell's open and Haskell's stream, judged apart](2026-12-29-m7-2-2b-db-analyser-older-chunk-cases.md)** (M7.2.2b)
    - Haskell's tip comes from a db-analyser run with no analysis (`OnlyValidation`), which opens and repairs but streams nothing
    - Under `minimum-block-validation` a damaged chunk 0 fails Haskell's stream, not its open; vibe opens and fails its stream the same way
    - Every case runs and is judged; 116 of 116 case-policy pairs agree with db-analyser 11.2.4
- **[2026-12-28 — The refused lock attempt exits, as the node does](2026-12-28-m7-2-8b-lock-test-child-process.md)** (M7.2.8b)
- **[2026-12-28 — The integrity check answers only for decoder errors](2026-12-28-m7-2-7c-review-nits.md)** (M7.2.7c, VNODE-480)
    - `node_check_integrity` answers `False` only for a `DecoderError`; other exceptions propagate; the envelope decode is guarded too
    - Stale docstrings in `immutable_db/impl.py` and `node/exit.py` and a dead test `delenv` cleaned up
- **[2026-12-28 — The kill checker opens the copy as the node does](2026-12-28-m7-2-6c-killcheck-parent-of.md)** (M7.2.6c, VNODE-698)
    - The copy's VolatileDB opens with `ValidateAll`, the ImmutableDB with the node's chunk size, both with the Byron genesis's codec and `BlockConfig`
    - `parent_of` reads the ImmutableDB copy when a block's VolatileDB file is gone, so #218's unlinked restarts can join
    - Checked on Haskell-written preview and preprod fixtures; seven planted mutants each fail a test
- **[2026-12-28 — A watcher's first read waits like Haskell's](2026-12-28-m7-8-16e-watcher-first-read.md)** (M7.8.16e, VNODE-660)
    - `runWatcher`'s first read for `wInitial = Nothing` no longer gives up after 1000 wake-ups; the ChainDB's LedgerDB watcher starts from `Nothing`, as Haskell's
    - 1,100 wakes of the first read pass, and kill the watcher on the old code
- **[2026-12-28 — A held view, waited for, not slept for](2026-12-28-m7-8-15b-forge-loop-deflake.md)** (M7.8.15b, VNODE-579)
    - The load flake of `test_forge_loop_forges_again_once_a_view_is_held` was its start race: the loop forged on the held view before the test removed it
    - The kernel holds no view from the first slot; the test waits on the loop's `TraceNoLedgerView` and then its forged block's trace
    - Old test: 3 of 30 runs fail under 16 busy loops; new test: 0 of 60 under 6 and 16; a mutant that ends the thread on a missing view fails
- **[2026-12-28 — Three review nits on the LocalStateQuery listener](2026-12-28-m7-8-12d-review-nits.md)** (M7.8.12d, VNODE-546)
    - The N2C page no longer lists the deleted `test_running_listener_query_tip` as failing
    - The LocalStateQuery server tests use the node's codec, `default_codec_local_state_query(V19)`
    - The fail-closed warning is logged once when the listener starts, not once per connection
- **[2026-12-28 — A version query ends the connection](2026-12-28-m7-8-1d-version-query-close.md)** (M7.8.1d, VNODE-486)
    - After `MsgQueryReply` the N2C listener closes the socket at once, as 11.2.4's server does on the connection manager's `Disconnected`
    - The 20 s `handshake_QUERY_SHUTDOWN_DELAY` only keeps Haskell's handler thread alive; one strict xfail deleted, two wait on the vibe-half re-capture
- **[2026-12-28 — The chain-sync client takes its time limits](2026-12-28-m7-7-8b-chainsync-time-limits.md)** (M7.7.8b, VNODE-496)
    - `chain_sync_client` takes `time_limits`; `mk_initiator_apps` takes `chain_sync_timeouts`, Haskell's `chainSyncTimeouts` of `mkApps`, applied to the peer's `PeerTrustable`
    - The `ChainSync kills BlockFetch` test passes its scaled limits instead of monkeypatching
- **[2026-12-28 — The mux owns its runs, and hands back what they did not read](2026-12-28-m7-7-4d-mux-job-pool-pushback.md)** (M7.7.4d, M7.8.1, VNODE-460)
    - Each mini-protocol run is a job of the mux's pool (`runMiniProtocol`, `withJobPool`): a throw fails the mux, the mux's end cancels the rest
    - At a clean end the run's trailing bytes go back to the front of the ingress queue (`pushBackIngressQueue`), so `82 02 00` and `81 03 ff ff` close the connection as on a Haskell node
    - The end-of-run `UnexpectedIngress` check for `StartEagerly` directions, ready for the initiators
- **[2026-12-28 — The whole UTxO, a chunk at a time, off the event loop](2026-12-28-m7-8-13c-lsq-traverse-worker.md)** (M7.8.13c, VNODE-556)
    - `GetUTxOWhole`, `GetUTxOByAddress` and `GetCBOR` of either: Haskell's range-read loop through the forker, `anachrony` for an earlier era
    - Answered in a worker thread of the run's registry; the worker ends before the forker closes when the connection drops
    - The ledger oracle's UTxO digest of a devnet snapshot, and cardano-cli's `query utxo` sessions byte for byte over the listener
- **[2026-12-28 — A Haskell snapshot restores into the ledger store](2026-12-28-m7-6-4e-sqlite-store-restore.md)** (M7.6.4e, VNODE-730)
    - `restore_snapshot_into_store`: `loadSnapshot`'s checks and failures, one fresh load of the state's maps, the streamed `utxo` table and the label
    - `sqlite_take_snapshot` writes a store version back; db-analyser 11.2.4's ten snapshots round-trip byte for byte
    - Every damage case answers as `load_snapshot` and leaves the store unchanged; no UTxO `dict` on the way
- **[2026-12-28 — Peer sharing refuses a 2^63 list length at its head](2026-12-28-m7-7-5d-peer-sharing-list-len-bound.md)** (M7.7.5d, NET-16, VNODE-653)
    - The decoder-framed peer-sharing check took any `Word64` list length; cborg reads it into an `Int` and fails above 2^63-1 at the head (oracle row `list-len-too-big`)
    - The message, peer-list and address lengths now carry the bound: a bare `9b 80 ..` is a `DecoderFailure` at once instead of a wait
- **[2026-12-28 — Shelley to Alonzo blocks are forged as Haskell forges them](2026-12-28-m7-8-8b-tpraos-forging.md)** (M7.8.8b, VNODE-723)
    - `forgeTPraosFields`, `tpraosCheckCanForge` and the TPraos `mkHeader` ported; the Shelley family forges the three-segment body
    - The four consensus golden TPraos headers re-signed byte for byte from the ledger examples' seeds; 432 Haskell-written preview Alonzo blocks re-forged byte for byte
    - The "forge builds its own body" row was already done by M7.8.8a: struck with evidence
    - 2026-12-29: the TPraos `checkIsLeader` and overlay schedule ported as library functions, and the branch merged onto current main for the C2 cutover
- **[2026-12-27 — The mux tests wait in turns, not seconds](2026-12-27-m7-7-2b-mux-test-turns.md)** (M7.7.2b, VNODE-760)
    - A CI load flake of the full-duplex mux test, traced to its 1 s wall-clock wait, not to the mux: a stall before the muxer's step lets the expired timer cancel a waiter whose segment is already queued
    - The 56 waits in the mux tests are now bounded in event-loop turns; 0 failures in 50 loaded runs; an injected stall fails the old test 3 of 3
- **[2026-12-27 — The forge-loop tests tick their own slots](2026-12-27-m7-8-5c-forge-loop-slot-ticks.md)** (M7.8.5c, VNODE-658/659)
    - A loaded-suite flake of the forecast-edge sibling test, traced to its 0.6 s wall-clock window and a wall-clock tip, not to the loop
    - The running-loop tests now drive the loop through explicit slot ticks; 0 failures in 1,200 loaded executions; an injected stall fails the old helper 120 of 120
- **[2026-12-27 — The snapshot runner serves the LedgerDB's queue](2026-12-27-m7-6-7c-snapshot-runner.md)** (M7.6.7c, VNODE-558)
    - `snapshotRunner` is the ChainDB's fifth background thread: copy, a random delay, `SnapshotRequestDelayed`, write
    - `intTryTakeSnapshot` is the LedgerDB's `tryTakeSnapshot`, then the request served at once
    - Checked against Haskell's `LedgerSnapshots` model through a ChainDB over the frozen devnet chain
- **[2026-12-26 — When the LedgerDB asks for a snapshot](2026-12-26-m7-6-4d-snapshot-policy.md)** (M7.6.4d, VNODE-730)
    - `SnapshotPolicy`, `defaultSnapshotPolicy` (Mithril's default), `sanityCheckSnapshotPolicyArgs` and the one-request `SnapshotRequestQueue`
    - `tryTakeSnapshot` selects immutable states and enqueues; the 6.7c runner will serve it
    - Checked against Haskell's `SnapshotPolicySanityCheck` properties and the `ChainDB.LedgerSnapshots` model
- **[2026-12-26 — Every Shelley-era query result is Haskell's](2026-12-26-m7-8-13b-shelley-results.md)** (M7.8.13b, VNODE-556)
    - All 37 Shelley `BlockQuery` result constructors; the Conway-only ones refuse earlier eras
    - Checked against the ledger-api and consensus goldens, the ledger tx outputs and 22 frozen cardano-cli replies, `GetCBOR` payloads opened
    - The 24 `itGoldenToJSON` ledger-api goldens print byte for byte
- **[2026-12-28 — The store's lock tests stop timing the disk](2026-12-28-m7-8-16d-store-tests-on-ram.md)** (M7.8.16d, VNODE-761)
    - Every stuck frame was a sqlite sync (13 per open, 0.44 s each on a loaded disk), none a held lock
    - Lock-liveness tests run on `/dev/shm`; durability tests stay on disk; a stranded-lock mutant still hangs
- **[2026-12-26 — A failure survives the cancel that arrives while it is cleaned up](2026-12-26-m7-8-16c-in-flight-exception.md)** (M7.8.16c, VNODE-660)
    - A throw that reaches a bracket's release during `e`'s cleanup waits for `e`'s handler, as GHC's masked `catch` makes it; a linked thread ends with `e`
    - Both sites fixed: `general_bracket`'s unmask and the registries' `uninterruptibleMask` wait (`hand_back`)
    - Eleven scenarios against GHC's semantics, a GHC program whose GHC 9.6.7 vector vibe matches in all 11; review fixes for the watcher's snapshot order and holds left by ended threads
- **[2026-12-26 — Byron blocks inside the hard fork block](2026-12-26-m7-7-9c-byron-hard-fork-block.md)** (M7.7.9c, VNODE-705, VNODE-590)
    - Block fetch takes Byron blocks and EBBs; `estimateBlockSize` of a Byron header is its size hint with no wrapper bytes (Haskell's 869 and 94)
    - The ported ChainDB's codecs take the 46 preprod Byron blocks: Haskell's index, db-analyser's rows, cardano-node's files
- **[2026-12-26 — A Haskell database opens in place](2026-12-26-m7-6-4c-cardano-snapshot-codec.md)** (M7.6.4c, VNODE-730)
    - The Cardano `SnapshotCodec`: db-analyser 11.2.4's ten snapshots load and are rewritten byte for byte
    - Ledger-level snapshot damage fails where Haskell's `loadSnapshot` fails (the ledger oracle agrees on every case)
    - The db-synthesizer devnet database opens in place and replays to Haskell's header state at the tip
- **[2026-12-25 — The ImmutableDB cutover lands, with Haskell's integrity check](2026-12-25-imm-cutover-on-main.md)** (M7.2.7b, VNODE-480)
    - #230 merged onto main; both stores get `nodeCheckIntegrity` and the `ensureValidateAll` policies; Byron fallback deleted
    - Chunk size from the Byron genesis; Haskell-written files and db-analyser 11.2.4 as the oracle; devnet checks pending
- **[2026-12-25 — M7.8.10b: LocalTxSubmission goes live on the N2C socket](2026-12-25-m7-8-10b-lts-wiring.md)** (VNODE-531)
    - Mini-protocol 6 runs Haskell's `aTxSubmissionServer` over the node mempool; the pre-M7 server and its text reasons are deleted
    - While the mempool fails closed a decodable tx gets no reply (decided by Elder, 2026-12-26)
- **[2026-12-25 — M7.8.15a: the forge's leadership step becomes Haskell's](2026-12-25-m7-8-15a-forge-leadership.md)**
    - `checkShouldForge`, the Praos `BlockForging` and the `HotKey` drive every slot; `TraceForgeEvent` texts at Haskell's severities
    - No forging before the opcert's start or past `maxKESEvolutions`; the thread survives an expired key; an absent pool has sigma 0 (EPOCH-M4)
- **[2026-12-25 — A storage failure ends the node](2026-12-25-storage-failure-exit.md)** (M7.2.8b, VNODE-711)
    - The block processors and the snapshot loop are linked tasks; storage failures in the legacy catch-alls are re-raised
    - Answers M7.0.14 caveat 2: vibe-node ran on after an `FsError` where the Haskell control exited 1
    - Haskell-derived subprocess tests: exit 1, no `clean` after a corruption, `ValidateAll` on restart; the devnet re-run is pending

- **[2026-12-22 — M7 rework, day two](2026-12-22-m7-rework-day-two.md)**
    - 60 PRs merged from the kickoff to #219; 43 of 148 repair modules merged, 7 verified against Haskell
    - Storage wave (ImmutableDB, VolatileDB, sqlite StateMap), cbor2 fork 6.1.5.post5, PraosState, ChainDB Paths agrees with Haskell on 950 cases
    - Memory sampler validated in a 16.5 h devnet dry run (not the criterion-6 number)
    - 11.2.4 stays the target, 11.3 on a watch list; one owner per type; lessons on stacked PRs and source discipline

## Phase 6: Hardening & Public Testnet

- **[2026-12-20 — State of the node after six months](2026-12-20-state-of-the-node.md)**
    - June 3–13 recap: VRFKeyBadProof (VNODE-420), era-aware nonce bootstrap, oracle rollback, replay stake over-count
    - Why the June 10–13 forges were most likely invalid (replay-derived stake 0.1685% vs true 0.0344%)
    - What changed upstream (PV11 on mainnet, PV12 coming, N2C V23 only) and in the challenge ($20k, one submission)
    - Cleanup: key hygiene, June work committed, root tests and lint green, Haskell Fidelity Mandate
- **[2026-06-02 — First accepted forge](2026-06-02-first-accepted-forge.md)**
    - First vibe-node block accepted into preview's canonical chain (slot 113745455)
    - KES seed expansion fixed to match Haskell `expandHashWith`
    - Adversarial audit: 16 gaps beyond the named workarounds, 8-step plan

## Phase 5: Block Production & Haskell Acceptance

- **[Phase 5 — Block Production & Haskell Acceptance](phase5.md)** (M5.1–M5.33)
    - Block forging (VRF leader election, KES-signed headers, operational certificates)
    - Mempool with tx validation, capacity enforcement, block selection
    - All N2N server protocols (chain-sync, block-fetch, tx-submission, keep-alive)
    - All N2C miniprotocols (local chain-sync, local tx-submission, local state-query, local tx-monitor)
    - **Haskell block acceptance** — forged blocks pass VRF, KES, header format, and chain validation
    - 9 critical bugs found and fixed via systematic Haskell comparison
    - 4,290+ tests, 3-node devnet with bidirectional block production

## Phase 4: Ledger & Consensus

- **[Phase 4 — Ledger & Consensus](phase4.md)** (M4.1–M4.12)
    - VRF (libsodium FFI via pybind11), KES (sum-composition over Ed25519)
    - Alonzo through Conway ledger rules, Plutus integration via uplc
    - Ouroboros Praos consensus, epoch boundary, hard fork combinator
    - Tx-submission + keep-alive miniprotocols, 3-node devnet

## Phase 3: Chain Sync & Storage

- **[Phase 3 — Chain Sync & Storage](phase3.md)** (M3.1–M3.10)
    - Block-fetch client, Arrow+Dict storage engine (ImmutableDB, VolatileDB, LedgerDB, ChainDB)
    - Byron through Mary ledger rules (UTXO, delegation, timelocks, multi-asset)
    - Mithril snapshot import, crash recovery (Arrow IPC + diff replay)
    - 1,264 tests, real preprod benchmark (3.96M UTxOs, 1.72s cold start)

## Phase 2: Serialization & Networking

- **[Phase 2 — Serialization & Networking](phase2.md)** (M2.1–M2.6)
    - CBOR block decoder (all eras), TCP multiplexer, typed protocol framework
    - Handshake + chain-sync miniprotocols — first communication with Cardano
    - 491 tests, 1,000-block gate test passed
    - Pipeline improvements: is_test tagging, split search, continuation, batch CLI

## Phase 1: Research & Analysis

- **[Phase 1 — Research & Analysis](phase1.md)** (M1.1–M1.9)
    - 2,046 spec rules extracted, 1,567 QA-validated gaps, 7,152 cross-references
    - Architecture: Arrow+Dict storage, pycardano, uplc, 3-track parallel roadmap
    - Monorepo restructure: vibe-core / vibe-cardano / vibe-tools workspace
    - Test strategy: 5-type taxonomy, 17,453 auto-generated test specs

## Phase 0: Development Architecture

- **[Phase 0 — Development Architecture](phase0.md)** (M0.1–M0.9)
    - Wave 1: Docker Compose stack, git submodules, database schema, documentation site
    - Wave 2: Spec ingestion, code indexing, GitHub issues/PRs, CLI commands
    - Wave 3: BM25/HNSW indexes, search templates, 6-tool FastMCP server, CrystalDB integration
