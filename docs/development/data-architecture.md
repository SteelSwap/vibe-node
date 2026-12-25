# Data Architecture

!!! info "Measured follow-up (A1, A3, A8)"
    The UTxO-store comparison behind A1 is in [UTxO Store Benchmarks (A1)](benchmarks/utxo-store.md).
    The value-type, disk-map and small-map measurements behind A3 and A8 are in
    [Value-Type Benchmarks (A8)](benchmarks/value-types.md).

This page explains how vibe-node stores the chain and the ledger state, and why. The binding constraint is acceptance criterion 6: **match or beat the Haskell node's average memory over 10 days.** The measure is the node container's total cgroup v2 `memory.current`, page cache included (decided 2026-12-22; VmRSS and anon/file are recorded as breakdowns, see [Memory Measurement](preview-sync-benchmark.md)). Memory is pass/fail, so the storage design is chosen to keep as little as possible resident, in the process or in the page cache charged to the container, while every structure and every observable behaviour mirrors the Haskell node.

!!! note "Decisions of 2026-12-22: one sqlite store"
    Elder Millenial's technology decisions (rows A1 to A7, C2 and C4 in the [rework plan](rework-plan.md#technology-decisions-2026-12-22)) settle what this page builds on. The LedgerDB is **synchronous and thread-safe** (C2). It keeps **k states with shared structure, never undo journals** (C4). And the ledger has **one store technology**: on the evidence of the [UTxO store benchmarks](benchmarks/utxo-store.md), Elder chose **stdlib `sqlite3` for the UTxO tables** (A1), and by decision 1 of the same day the node keeps every large ledger table, the UTxO tables, the large account and delegation maps (VNODE-18), the mark/set/go stake snapshots and the DRep pulser's delegator sets, in one sqlite store under `<db>/ledger/`. No new dependency. Porting Haskell's in-memory backend as Python dicts would make every UTxO entry a resident Python object, which is the wrong trade for criterion 6. The 2026-03 benchmark that first chose Arrow is summarized, with its limits, at the end.

## What the Haskell node does (the comparison point)

cardano-node 11.2.4 has exactly two LedgerDB backends, both "V2":

- **`V2InMemory`** (the default): the whole UTxO set lives in RAM.
- **`V2LSM`** (opt-in): the UTxO set lives on disk in an LSM tree (`lsm-tree`).

```haskell
-- cardano-node 11.2.4, cardano-node/src/Cardano/Node/Configuration/LedgerDB.hs:39-41
data LedgerDbSelectorFlag =
    V2InMemory
  | V2LSM ...

-- cardano-node/src/Cardano/Node/Configuration/POM.hs:543
backend  <- o .:? "Backend" .!= "V2InMemory"
```

**There is no LMDB backend in 11.2.4.** The older UTxO-HD `V1LMDB` backing store existed in cardano-node 10.x, but it was removed: ouroboros-consensus 5.5.0.0 (the version 11.2.4 builds against) keeps only `Storage/LedgerDB/{API,Args,Forker,Snapshots,TraceEvent,V2}` and `V2/{Backend,Forker,InMemory,LedgerSeq}`, plus the LSM backend in the package's public `lsm` sub-library (`src/ouroboros-consensus-lsm/.../V2/LSM.hs`).

In `V2InMemory`, the LedgerDB is a `LedgerSeq`: one `StateRef` per block over the last *k* = 2160 blocks, anchored at the immutable tip. Each `StateRef` pairs an `ExtLedgerState` with a `LedgerTablesHandle` (`V2/LedgerSeq.hs:76-138`: `duplicate`, `duplicateWithDiffs`, `read`, `readRange`, `takeHandleSnapshot`). The in-memory handle holds a complete persistent `Data.Map TxIn TxOut` (`V2/InMemory.hs:75-102`; compact `TxOut`s, structurally shared between states); the LSM handle (`V2/LSM.hs:214-237`) keeps the table on disk and duplicates it as an `lsm-tree` table. Snapshots are written as `<slot>/state`, `<slot>/tables` and `<slot>/meta` (`V2/InMemory.hs`, `implTakeSnapshot`). **In `V2InMemory` everything is resident**, so the memory of a Haskell `V2InMemory` node's container is the number vibe-node must match or beat (the C2 memory gate in the rework plan).

## Why the tables live in sqlite

A Python object costs far more than a compact GHC heap value. A `dict[TxIn, bytes]` holding the full UTxO set costs about 200 to 250 bytes per entry before the `TxOut` bytes themselves, and all of it is resident. At preview, preprod or mainnet scale that alone would put vibe-node behind `V2InMemory` on memory, measured as the node's cgroup `memory.current` with the page cache included (the strictest reading of criterion 6).

So vibe-node does not copy `V2InMemory`'s residency: **it keeps the tables at the LedgerSeq anchor on disk in the ledger store and only the last *k* blocks' changes in RAM**, which is the shape of Haskell's opt-in `V2LSM` backend. The [UTxO store benchmarks](benchmarks/utxo-store.md) compared a memory-mapped Arrow file with sqlite at the preview UTxO's real size and at 2x and 4x, on Linux, with the memory split by `/proc` and the cgroup:

- **Committed memory is a wash:** a sparse-index Arrow file held 7-9 MB of anonymous memory, sqlite 13 MB (its 16 MiB page cache), at 2.8M to 11.2M entries.
- **The page charging separates them:** a mapped file counts every touched page in the process's RSS until it calls `madvise`, and at 20x preview's block rates the mapping refilled to the whole 2 GB file between two flushes. sqlite reads through the page cache, so its resident memory stays at its own cache size. Under criterion 6's measure (`memory.current`) the page cache of the store file counts either way, so the store's own cache and any `mmap_size` are set deliberately and measured.
- **The code we do not write:** sqlite gives in-place updates and a crash-safe WAL; an Arrow file needs a run and compaction layer and a crash-recovery protocol of our own.
- **The cost:** slower lookups (5-8 µs warm, about 150 µs cold at 4x, against 2-3 µs), a full copy of the tables per ledger snapshot (3-6 s and 2.45 GB at 4x, which is also what Haskell's default backend writes per snapshot), and about 17 % more disk.

vibe-node keeps Haskell's **structure** and changes only the **representation** of the bulk table: the sequence of *k* states anchored at the immutable tip, each a handle on the tables plus differences, is Haskell's `LedgerSeq`, and only the backend of the tables differs. This is a documented, kept deviation: see [Storage gaps: UTxO tables in the single sqlite store](../specs/gaps/storage.md#ledgerdb-utxo-tables-in-the-nodes-single-sqlite-store-with-diff-layers-and-pinned-generations-v2-handle-semantics-kept).

## The V2 LedgerDB (module 6.3)

The LedgerDB is a port of ouroboros-consensus 5.5.0.0's V2 LedgerDB, generic over the ledger type (`vibe.cardano.storage.ledger_db.v2`):

```mermaid
graph TB
    subgraph "Haskell 11.2.4 (V2InMemory)"
        HSeq["LedgerSeq<br/>StateRefs of the last k blocks, anchored at the immutable tip"]
        HMap["Per StateRef: a LedgerTablesHandle on a<br/>full persistent Data.Map TxIn TxOut<br/>(all in RAM, structurally shared)"]
        HSS["NewEpochState: mark/set/go SnapShots (VMaps),<br/>DRep pulser, accounts (all in RAM)"]
        HSnap["Snapshot: &lt;slot&gt;/state + &lt;slot&gt;/tables"]
        HSeq --> HMap
        HSeq --> HSS
        HSeq -. "takeSnapshot" .-> HSnap
    end

    subgraph "vibe-node"
        VSeq["LedgerSeq<br/>StateRefs of the last k blocks, anchored at the immutable tip"]
        VH["Per StateRef: a LedgerTablesHandle<br/>(immutable, O(1) duplicate;<br/>each forker pins its version)"]
        VMem["Reference backend (in memory, tests):<br/>one base dict at the anchor + one diff per state"]
        VDiff["Node backend (sqlite, M7.6.3a; not yet under the LedgerDB):<br/>one in-RAM diff per state above the anchor"]
        VBase["One sqlite database (db/ledger/), one version label:<br/>UTxO table keyed by TxIn, full TxOut bytes;<br/>accounts, instant stake, delegations, DReps;<br/>mark/set/go stake tables; pulser delegator sets"]
        VPD["In RAM: PoolDistr and per-pool aggregates"]
        VSnap["Snapshot: state in Haskell's format<br/>+ its own copy of the tables"]
        VSeq --> VH
        VH --> VMem
        VH -.-> VDiff
        VDiff -.-> VBase
        VBase -- "SQL aggregation at the epoch boundary" --> VPD
        VSeq -. "takeSnapshot" .-> VSnap
    end

    HSeq -. "same structure and behaviour" .-> VSeq
    HMap -. "different backend (kept deviation)" .-> VBase
    HSS -. "same NES shape and CBOR" .-> VBase

    style VMem fill:#ffa64d,color:#fff
    style VDiff fill:#ffa64d,color:#fff
    style VBase fill:#4a9eff,color:#fff
    style VPD fill:#ff6b9d,color:#fff
```

- **`LedgerSeq`**: an immutable anchored sequence of `StateRef`s (a ledger state without tables plus a table handle), measured by tip slot. Rollback, pruning and `getPastLedgerAt` are the Haskell functions.
- **Forkers**: a forker holds a private `LedgerSeq`; `forker_push` duplicates the tip handle with the block's diffs, and `forker_commit(txn)` joins the fork onto the LedgerDB's sequence inside the caller's publish transaction and returns the cleanup that closes the orphaned handles.
- **Validation**: `validate_fork` rolls back, then applies or reapplies each block (reapply if it was applied before), exactly as `Ouroboros.Consensus.Storage.LedgerDB.Forker.validate`.
- **Concurrency**: published values are read without a lock; a reader that opens a state takes the `open_handles_lock` read side, while garbage collection, commit cleanup and `close_db` take the write side. The lock order is L0 `chain_sel_lock` → L1 `open_handles_lock` → L2 publish lock → L3 leaf locks. Async callers (LocalStateQuery, the mempool) cross into the LedgerDB with one `asyncio.to_thread` per query or transaction.
- **Backends**: `v2/backend.py` mirrors Haskell's `Backend` class. The in-memory reference backend has `V2InMemory`'s semantics: a version tree with one base dict at the anchor and one diff per state, the base moved forward after garbage collection, every held handle still reading its own version. Its memory test (1 000 000 entries, k = 432) bounds it at 1.1× one plain base dict plus one plain diff dict per state (measured 1.001×).

## The single sqlite ledger store

| Component | Haskell 11.2.4 | vibe-node (decided) | Decision |
|---|---|---|---|
| **UTxO tables** | A `LedgerTablesHandle` per `StateRef` on a full persistent `Data.Map`, all in RAM (`V2InMemory`); on disk in `V2LSM` | V2 handles over a `utxo` table in the sqlite ledger store, keyed by the 34-byte `TxIn` (tx id + index big-endian, Haskell's `Ord TxIn`) and holding the tables at the anchor as full `TxOut` bytes (MemPack); one in-RAM diff per state above it; each forker pins its version, as V2's duplicated handles do (no V1-style diffs over a backing store) | A1, decision 1 |
| **UTxO in `NewEpochState`** | Empty (V2 keeps the UTxO in the tables) | Empty too: the UTxO is read through the tables, never copied into NES | A2 (HAMT rejected) |
| **Accounts, instant stake, delegations, DReps, delegator sets** | `Data.Map`s inside `NewEpochState`, in RAM | Same NES shape and CBOR; the big maps are tables in the same sqlite store, with the last *k* blocks' changes as in-memory diffs (VNODE-18, M7.4.4b) | A3 |
| **Stake snapshots (mark, set, go)** | `SnapShots` of `VMap`s in RAM, interned across mark, set and go when decoded (cardano-ledger `Cardano/Ledger/State/SnapShots.hs:316-325, 529-536, 555-563`) | sqlite tables built by SQL aggregation from the account and instant-stake tables at the epoch boundary and rotated mark to set to go by renaming; only `PoolDistr` and the per-pool aggregates stay in RAM; the NES CBOR is unchanged (M7.4.4c) | A3 (decided 2026-12-22) |
| **DRep pulser delegator sets** | `dpDRepState` / `psDRepState` maps of `DRepState`, each with a `drepDelegs` set, in RAM (`Conway/Governance/DRepPulser.hs:98-103, 250-283`) | The per-DRep delegator sets live in the sqlite store (M7.4.4c) | A3 (decided 2026-12-22) |
| **Small maps (pools, protocol parameters)** | `Data.Map`s and records in RAM | Plain containers, copy-on-write across the *k* states; no `immutables` | A3, A8 |
| **Rollback** | Drop `StateRef`s from the `LedgerSeq` | The same: drop states and their handles and diffs (no undo journals) | C4 |
| **Ledger snapshots** | `<slot>/state` + `<slot>/tables` | Read Haskell's snapshots for the Mithril boot; write the state in Haskell's format, each snapshot with its own copy of the tables (module 6.4) | A7 |
| **ImmutableDB** | Chunk, primary and secondary index files; an LRU cache of chunk indexes | Haskell's on-disk format; the Mithril database is opened in place; index files read through Python `mmap` with a small cache (VNODE-20) | A4, A6 |
| **VolatileDB** | `blocks-N.dat` files; block bytes are not kept in RAM | Haskell's files and layout; no block bytes in RAM, optionally a small LRU (VNODE-17) | A5 |
| **State publication** | STM transactions | One immutable value swapped under one lock; the ChainDB swaps the chain and the ledger together under the chain-selection lock | C3 |

The LedgerDB contracts (`vibe.cardano.storage.ledger_db.api`, module 6.1) and the V2 core (module 6.3a, VNODE-696) implement the LedgerDB side of this design. The account half of the store is PR #200 (`vibe.cardano.ledger.state_store`). The UTxO group (`v2/sqlite_backend.py`, M7.6.3a) implements the V2 backend seam (`TableBase`, `PinnedBase`, `TableBackend`, `PinRegistry` in `v2/backend.py`) on top of it, so one sqlite file, one commit and one generation label cover every table; it uses the reference `PinRegistry` until VNODE-597's shared one exists. Module 6.4 (VNODE-535) imports Haskell's tables file into it, and module 6.9 (VNODE-566) deletes the Arrow storage code. The layered table handle that reads the LedgerDB's tables through the backend is not built yet: the V2 core still answers from the in-memory backend, and its state-machine tests mirror each fold into the sqlite backend and check the store there. The seam fixes these rules (recorded in the [storage gap entry](../specs/gaps/storage.md#ledgerdb-utxo-tables-in-the-nodes-single-sqlite-store-with-diff-layers-and-pinned-generations-v2-handle-semantics-kept)), and a conformance kit (`vibe.cardano.testing.table_backend_kit`) checks them for any store and any pin registry, over any table group (the node's store, and the account-map and delegator-set group that VNODE-597 runs it over):

- **One commit, one label.** The compactor's commit is #200's `StateStore.flush` extended with the UTxO overlay: one `BEGIN IMMEDIATE` transaction (WAL, `synchronous=FULL`) writes the UTxO overlay, the anchor state's account maps, the stake-snapshot groups the anchor names and the label. It is given the anchor's whole `StateRef`, because the account maps and the groups live in the anchor's state. The backend may fold only every N blocks, and may skip a fold while the store is busy (`try_commit` does not wait for the store lock, which M7.4.4c's epoch-boundary SNAP holds for seconds) and catch up on the next call. A fold never changes an answer: the `LedgerSeq` still prunes to *k* in memory exactly as V2 does, and a crash after skipped folds recovers to the last committed label.
- **Pin by pre-images, through one registry.** A state held after a newer commit (an LSQ acquire, a forker) reads its old version through pre-images kept in RAM: the old values of the rows each later commit changed. They live in one `PinRegistry`, the shape of VNODE-597's shared pin module: `capture(new_gen, table, rows)` inside each commit, `pin(gen)`, `pre_images(pin_gen, seen_gen, table, keys)`, `merge_range(...)` and `release(pin)`. The UTxO, the account maps and the delegator sets all use it, and the sqlite UTxO backend implements no pre-image code of its own. Set rows use composite `owner || member` keys whose owner part is fixed-length or length-prefixed.
- **Every commit captures; no pin waits.** Each commit hands the registry the old rows of the keys it touches, whether or not anything is pinned, and the registry never drops the newest captured generation until a newer one is captured. So a pin the store admits while a commit on its base is in flight still finds that commit's pre-images, with no commit-begin or commit-end signal. `pin`, `release` and every read take only the registry's own lock: none waits for a commit's fsync or for the store lock, which M7.4.4c's epoch-boundary SNAP holds for seconds. Keeping nothing unless an older generation is pinned (conditional capture) would lose those pre-images; the kit reproduces it with such a registry and with one that drops the newest generation once its last pin closes.
- **No read transaction outlives one call.** Each `TableBase` read is one short read transaction per batch that reads the label *C* with its rows; the registry then corrects the rows for `seen_gen = C`, so a commit landing in between changes nothing. No reader holds the WAL open, so its growth stays bounded under the cgroup `memory.current` measure. #200's `StateStore.scan()` holds one read transaction across its generator, and every full iteration of a #200 map view goes through it today (snapshot state encoding, whole-state LSQ answers), so VNODE-597 pages it by key the same way. The stated exception left is the epoch-boundary active-stake pass: bounded, internal, once per boundary.

```mermaid
sequenceDiagram
    participant K as Compactor
    participant S as PinRegistry (RAM)
    participant DB as sqlite (WAL)
    participant R as Reader of version g (LSQ)
    K->>S: pin(g): a counter under the registry's own lock, never waiting for a commit or SNAP
    K->>DB: commit g+1 under the store lock: BEGIN IMMEDIATE, UTxO + accounts + groups + label
    K->>S: capture(g+1, table, old rows of the touched keys), pinned or not, before COMMIT
    K->>DB: COMMIT, then record g+1 as the newest and release the store lock
    R->>DB: short read: label C = g+1 and the rows, in one transaction
    R->>S: pre_images(g, seen_gen=C) or merge_range(...): the oldest pre-image wins
    Note over R: answer = version g, exactly
    K->>S: release(pin) once nothing reads g: pre-images no older pin needs are dropped, except the newest commit's
```

**DuckDB is not used.** Nothing in the node needs it; local-state queries are answered the way the Haskell node answers them.

## Where the code is today

On `main`, the running node still uses the pre-M7 store, `packages/vibe-cardano/src/vibe/cardano/storage/ledger.py`: a pyarrow `Table` with a **lossy schema** (address as a string, coin only, datum hash), read fully into RAM, plus a `dict[TxIn → row]` index and a `deque(maxlen=k)` of block diffs, with Arrow IPC snapshots named `ledgerdb-snapshot-N.arrow`. The V2 core and the sqlite UTxO backend (module 6.3a, VNODE-696) are in `packages/vibe-cardano/src/vibe/cardano/storage/ledger_db/` and are not wired into the node; module 6.4 adds snapshots and replay, and module 6.9 switches the node over and deletes the old store with the rest of the Arrow storage code (VNODE-566).

## Access patterns

A Cardano node performs seven fundamental data operations:

| # | Operation | Frequency | Pattern |
|---|-----------|-----------|---------|
| 1 | **UTxO lookup** by TxIn (tx id + index) | Per transaction input | Point read |
| 2 | **UTxO lookup** by address | Per node-to-client query | Scan |
| 3 | **Block append** to immutable storage | Every block | Sequential write |
| 4 | **Block apply**: consume and create UTxOs | Every block | Batch delete and insert |
| 5 | **Rollback** of up to *k* blocks | Fork switches | Drop recent states |
| 6 | **Ledger state snapshot** for crash recovery | Periodic | Full write to disk |
| 7 | **Stake distribution snapshot** | Epoch boundary | Full scan of delegations |

Operations 1 and 4 dominate during sync. The design serves them from the diffs first (recent changes, small and in RAM) and then from the sqlite UTxO table at the anchor, one batched read per block; the table's B-tree is the index, so no index is kept in RAM. Operation 7 is SQL aggregation over the account and instant-stake tables into the mark snapshot table, at the epoch boundary (M7.4.4c).

## Mithril Snapshot Import

[Mithril](https://mithril.network/) snapshots are tarballs of the **Haskell node's database directory**, in the Haskell node's own formats.

```mermaid
graph LR
    M["Mithril snapshot<br/>(Haskell db/ directory)"] --> IMM["ImmutableDB<br/>opened in place (A6)"]
    M --> SNAP["Ledger snapshot<br/>&lt;slot&gt;/state + tables (A7)"]
    SNAP --> NES["ExtLedgerState<br/>decoded in Haskell's format"]
    SNAP --> UTXO["UTxO tables<br/>streamed once into the sqlite ledger store"]

    style M fill:#9b59b6,color:#fff
    style UTXO fill:#4a9eff,color:#fff
```

1. **ImmutableDB:** the chunk, primary and secondary files are read in place. There is no copy-and-convert step and only one copy on disk (A6).
2. **Ledger state:** vibe-node reads Haskell's snapshot (state file plus tables) and decodes the `ExtLedgerState` in Haskell's format (A7). Haskell's `tables` file is streamed once into the sqlite ledger store's UTxO table (module 6.4, VNODE-535).
3. **VolatileDB:** Haskell's `blocks-N.dat` files are opened as they are (A5).

## Crash Recovery

The node must recover from power loss at any time without human intervention (criterion 8). Recovery follows the Haskell node. The run shell (`Ouroboros.Consensus.Node.stdWithCheckedDB`, see the [node reference](../node-reference/cardano/node/index.md#run-shell)) checks the `protocolMagicId` marker, takes the `lock` and looks for the `clean` marker. Without `clean` (power loss, `kill -9`, a corruption error), the ChainDB is opened with `ValidateAllChunks` for the ImmutableDB and `ValidateAll` for the VolatileDB. Then: open the ChainDB, validate the ImmutableDB's chunks, open the VolatileDB, restore the newest valid ledger snapshot and replay the immutable blocks after it to rebuild the `LedgerSeq`, then run initial chain selection. `clean` is removed once the ChainDB is open and written back on any shutdown that is not a corruption.

```mermaid
graph TB
    START["Node starts"] --> MARK{"clean marker<br/>present?"}
    MARK -- "Yes" --> IMMV["Open ImmutableDB<br/>validate the most recent chunk"]
    MARK -- "No" --> IMMA["Open ImmutableDB<br/>validate every chunk"]
    IMMV --> VOL["Open VolatileDB"]
    IMMA --> VOLA["Open VolatileDB<br/>validate every block"]
    VOL --> SNAP{"Valid ledger snapshot<br/>on disk?"}
    VOLA --> SNAP
    SNAP -- "Yes" --> LOAD["Restore snapshot<br/>(state + tables: the ledger store's if its label<br/>is the snapshot's point, else the snapshot's own copy)"]
    SNAP -- "No" --> GEN["Initial ledger state<br/>(genesis / epoch-0 devnet)"]
    LOAD --> REPLAY["Replay immutable blocks<br/>after the snapshot"]
    GEN --> REPLAY
    REPLAY --> SEL["Initial chain selection<br/>over the VolatileDB"]
    SEL --> TIP["Remove clean, resume at the selected tip"]

    style LOAD fill:#4a9eff,color:#fff
```

If the newest snapshot cannot be read (for example because the power failed while it was being written), it is skipped and an older one is used, as the Haskell node does. The tables stay on disk: if the ledger store's label is the snapshot's point, the store's tables are used in place; otherwise the store is rebuilt from the snapshot's own copy of the tables (a mismatch is repaired, never refused). Neither path loads the tables into RAM, so start-up cost is dominated by the replay from the snapshot point, as in the Haskell node.

## sqlite UTxO backend measurements

`tests/benchmark/test_bench_sqlite_utxo_backend.py` measures the sqlite UTxO backend (M7.6.3a) on a store of 1,000,000 entries (34-byte `TxIn` keys, 40 to 120-byte values, about the size of MemPack `TxOut`s; 130.5 MiB on disk, built in 2.4 s in one transaction). Each phase runs in a fresh interpreter. The numbers are from one local development run (Python 3.14.9, sqlite 3.54.1) whose `fsync` did not flush the drive's write cache, so a run where `fsync` reaches the disk will show slower commits; the cgroup split (`memory.current`, `anon`, `file`) is printed by the same script where cgroups exist but was not measured in this run. They are reported, not gated: the commit gate at mainnet rates comes after VNODE-597 adds the account maps' pre-images to the same commit.

**Commits** (200 commits of a mainnet-sized block's overlay: 300 inputs spent and 600 outputs created; WAL, `synchronous=FULL`; the base pinned around each commit, as the compactor does):

| Commit | p50 | p99 | mean |
|---|---|---|---|
| as built (old rows read and captured) | 3.69 ms | 28.75 ms | 10.09 ms |
| without the pre-image `SELECT` and capture | 2.73 ms | 42.19 ms | 9.72 ms |
| empty (only the label and `COMMIT`) | 0.04 ms | 0.09 ms | 0.04 ms |

The pre-image `SELECT` costs about 1 ms of the median commit. sqlite's automatic WAL checkpoints (every 1,000 pages), which both variants pay, are about half of the mean: in two further runs of each variant with `wal_autocheckpoint=0` the means fell from 10.5-15.3 ms to 5.3-7.9 ms. They are not the whole tail: without them the p99 still ranged from 20 to 104 ms between runs, and with them from 33 to 153 ms, so the rest of the tail varies from run to run on this machine (likely `fsync` latency; not measured).

**Reads** (warm; one short read transaction per call that reads the label first):

| Read | p50 | p99 |
|---|---|---|
| `get_many`, one key | 9.1 µs | 15.5 µs |
| `get_many`, a block's 300 inputs | 0.82 ms (2.7 µs per key) | 3.52 ms |
| `range_after`, 1,000 rows | 0.37 ms | 0.48 ms |
| the same through a pin one commit behind: 300 inputs | 0.76 ms | 2.53 ms |
| the same through a pin one commit behind: 1,000 rows | 0.38 ms | 0.50 ms |

A single-key read is dominated by the transaction (`BEGIN`, the label, the `SELECT`, `COMMIT`); batched reads cost under 3 µs a key.

**Memory** (growth of the process footprint the script reads, which counts compressed pages, and `tracemalloc`'s live Python bytes, over the interpreter at start):

| Held | Footprint | Python heap |
|---|---|---|
| the backend open on the 1M-entry store, after 60,000 reads | 4.1 MiB | 0.0 MiB |
| the same plus k = 432 block diffs (388,800 entries) | 112.8 MiB | 68.0 MiB |
| the store after 432 commits whose bases all stay pinned (388,782 pre-image rows) | 222.4 MiB | 121.0 MiB |
| for comparison, a dict of the 1M entries plus the 432 diffs (the in-memory backend's shape) | 386.5 MiB | 279.7 MiB |

The store itself costs only its page caches: the 1M-entry table is on disk, not in RAM. The diffs above the anchor cost the same in any backend (about 180 bytes of Python heap per entry). A pin that is never released keeps every later commit's pre-images, about 326 bytes of heap per row in the reference registry (121.0 MiB over 388,782 rows), so a pinned forker or LSQ acquire costs memory in proportion to the blocks committed since it; that is the cost a held Haskell InMemory handle has too (see the [storage gap entry](../specs/gaps/storage.md#ledgerdb-utxo-tables-in-the-nodes-single-sqlite-store-with-diff-layers-and-pinned-generations-v2-handle-semantics-kept)). The dict of the whole UTxO costs about 210 bytes of heap per entry, all resident.

```bash
.venv/bin/python tests/benchmark/test_bench_sqlite_utxo_backend.py 1000000
```

## History: the 2026-03 storage benchmark

In March 2026 (milestone M1.7) five Python storage candidates were benchmarked on 1M synthetic UTxOs: DuckDB, SQLite, LMDB through the `py-lmdb` binding, Lance and Arrow with a Python dict index. Arrow with a dict won on speed and was adopted.

Those numbers support no decision on this page. The "LMDB" column measured the Python `py-lmdb` binding, **not the Haskell node**: cardano-node 11.2.4 has no LMDB backend at all (see above), so the benchmark says nothing about Haskell's memory or speed. The schema was the lossy coin-only one and the index a fully resident dict, both of which the decided design removes, and the memory figures are process peaks across all engines.

| Engine | Bulk insert (1M) | Lookup (μs/op) | Block apply (ms/block) | RSS (peak) | Disk |
|--------|-----------------|----------------|------------------------|-----|------|
| Arrow + dict | 0.325 s | 0.23 | 0.37 | 1,461 MiB | 176 MiB |
| Arrow + NumPy hash index | 0.899 s | 1.74 | 1.12 | 1,461 MiB | 176 MiB |
| LMDB (`py-lmdb`) | 2.514 s | 2.12 | 31.85 | 1,064 MiB | 322 MiB |
| SQLite | 3.769 s | 3.88 | 38.37 | 1,461 MiB | 274 MiB |

*(1M synthetic UTxOs, 10K lookups, 100 block-apply cycles of 300 mutations each, Python 3.14. RSS is `ru_maxrss`, the peak across all runs in one process, so it is not a per-engine figure.)*

The same benchmark measured the index alone. The sqlite design keeps no index in RAM (the B-tree is the index):

| Index type | Bytes per entry | Lookup |
|------------|----------------|--------|
| Python `dict` | 99 B | 0.23 μs |
| NumPy open-addressing hash table (VNODE-19) | 22 B | 1.74 μs |

What we learned: raw speed was the wrong thing to optimize. Block apply at 0.37 ms or 1.12 ms is far inside a slot with any engine, while resident memory per entry decides criterion 6. The 2026-12 [UTxO store benchmarks](benchmarks/utxo-store.md) measured what this one could not, the memory split on Linux at the preview UTxO's real size and at 2x and 4x, and that comparison decided A1 for sqlite.

### Running the benchmarks

```bash
# Storage engine comparison (1M UTxOs):
uv run --with pyarrow --with lmdb --with numpy \
    python benchmarks/data_architecture/bench_storage.py

# Hash index memory comparison (adjustable scale):
uv run --with numpy python benchmarks/data_architecture/bench_dict_memory.py --scale 5000000
```

Source: `benchmarks/data_architecture/` in the repository root.
