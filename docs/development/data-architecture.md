# Data Architecture

!!! info "Measured follow-up (A1, A3, A8)"
    The UTxO-store comparison behind A1 is in [UTxO Store Benchmarks (A1)](benchmarks/utxo-store.md).
    The value-type, disk-map and small-map measurements behind A3 and A8 are in
    [Value-Type Benchmarks (A8)](benchmarks/value-types.md).

This page explains how vibe-node stores the chain and the ledger state, and why. The binding constraint is acceptance criterion 6: **match or beat the Haskell node's average memory over 10 days.** The measure is the node container's total cgroup v2 `memory.current`, page cache included (decided 2026-12-22; VmRSS and anon/file are recorded as breakdowns, see [Memory Measurement](preview-sync-benchmark.md)). Memory is pass/fail, so the storage design is chosen to keep as little as possible resident, in the process or in the page cache charged to the container, while every structure and every observable behaviour mirrors the Haskell node.

!!! note "Decision of 2026-12-22: one sqlite store"
    Elder Millenial's technology decisions (rows A1 to A7 and C4 in the [rework plan](rework-plan.md#technology-decisions-2026-12-22)) first kept Apache Arrow as the UTxO storage engine. After the [UTxO store benchmarks](benchmarks/utxo-store.md), Elder chose **stdlib `sqlite3` for the UTxO tables** on 2026-12-22, so the ledger has one store technology: the UTxO tables, the large account and delegation maps (VNODE-18), the mark/set/go stake snapshots and the DRep pulser's delegator sets all live in sqlite. No new dependency. The earlier M7 plan wanted a Python-dict port of Haskell's in-memory backend; that would have made every UTxO entry a resident Python object, which is the wrong trade for criterion 6. The 2026-03 benchmark that first chose Arrow is kept, with corrections, at the end.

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

**There is no LMDB backend in 11.2.4.** The older UTxO-HD `V1LMDB` backing store existed in cardano-node 10.x, but it was removed: ouroboros-consensus 5.5.0.0 (the version 11.2.4 builds against) keeps only `Storage/LedgerDB/{API,Args,Forker,Snapshots,TraceEvent,V2}` and `V2/{Backend,Forker,InMemory,LedgerSeq}`, plus the LSM backend in the package's public `lsm` sub-library (`src/ouroboros-consensus-lsm/.../V2/LSM.hs`). Earlier versions of this page said that "Arrow replaces LMDB" and compared vibe-node with "Haskell (LMDB)". Both claims were wrong for the node the evaluator runs, and both are corrected below.

In `V2InMemory`, the LedgerDB is a `LedgerSeq`: one `StateRef` per block over the last *k* = 2160 blocks, anchored at the immutable tip. Each `StateRef` pairs an `ExtLedgerState` with a `LedgerTablesHandle` (`V2/LedgerSeq.hs:76-138`: `duplicate`, `duplicateWithDiffs`, `read`, `readRange`, `takeHandleSnapshot`). The in-memory handle holds a complete persistent `Data.Map TxIn TxOut` (`V2/InMemory.hs:75-102`; compact `TxOut`s, structurally shared between states); the LSM handle (`V2/LSM.hs:214-237`) keeps the table on disk and duplicates it as an `lsm-tree` table. Snapshots are written as `<slot>/state`, `<slot>/tables` and `<slot>/meta` (`V2/InMemory.hs`, `implTakeSnapshot`). **In `V2InMemory` everything is resident**, so the memory of a Haskell `V2InMemory` node's container is the number vibe-node must match or beat (the C2 memory gate in the rework plan).

## Why sqlite

A Python object costs far more than a compact GHC heap value. A `dict[TxIn, bytes]` holding the full UTxO set costs about 200 to 250 bytes per entry before the `TxOut` bytes themselves, and all of it is resident. At preview, preprod or mainnet scale that alone would put vibe-node behind `V2InMemory`.

So vibe-node does the opposite of copying `V2InMemory`'s residency: **it keeps the UTxO set on disk and keeps only the last *k* blocks' changes in RAM**, which is the shape of Haskell's opt-in `V2LSM` backend. The [UTxO store benchmarks](benchmarks/utxo-store.md) compared a memory-mapped Arrow file (the earlier A1 design) with sqlite at the preview UTxO's real size and at 2x and 4x, on Linux, with the memory split by `/proc` and the cgroup:

- **Committed memory is a wash:** a sparse-index Arrow file held 7-9 MB of anonymous memory, sqlite 13 MB (its 16 MiB page cache), at 2.8M to 11.2M entries.
- **The page charging separates them:** a mapped file counts every touched page in the process's RSS until it calls `madvise`, and at 20x preview's block rates the mapping refilled to the whole 2 GB file between two flushes. sqlite reads through the page cache, so its resident memory stays at its own cache size. Under criterion 6's measure (`memory.current`) the page cache of the store file counts either way, so the store's own cache and any `mmap_size` are set deliberately and measured.
- **The code we do not write:** sqlite gives in-place updates and a crash-safe WAL; an Arrow file needs a run and compaction layer and a crash-recovery protocol of our own.
- **The cost:** slower lookups (5-8 µs warm, about 150 µs cold at 4x, against 2-3 µs), a full copy of the tables per ledger snapshot (3-6 s and 2.45 GB at 4x, which is also what Haskell's default backend writes per snapshot), and about 17 % more disk.

The structure (a sequence of *k* states anchored at the immutable tip, each a handle on the tables plus differences) is still Haskell's `LedgerSeq`. Only the backend of the tables differs. This is a documented, kept deviation: see [Storage gaps: LedgerDB UTxO tables in sqlite](../specs/gaps/storage.md#storage-ledgerdb-utxo-tables-in-a-sqlite-store-instead-of-v2inmemorys-in-ram-datamap).

## The decided design

```mermaid
graph TB
    subgraph "Haskell 11.2.4 (V2InMemory)"
        HSeq["LedgerSeq<br/>k StateRefs, anchored at the immutable tip"]
        HMap["Per StateRef: LedgerTablesHandle on a<br/>full persistent Data.Map TxIn TxOut<br/>(all in RAM, structurally shared)"]
        HSS["NewEpochState: mark/set/go SnapShots (VMaps),<br/>DRep pulser, accounts (all in RAM)"]
        HSnap["Snapshot: &lt;slot&gt;/state + &lt;slot&gt;/tables"]
        HSeq --> HMap
        HSeq --> HSS
        HSeq -. "takeSnapshot" .-> HSnap
    end

    subgraph "vibe-node"
        VSeq["LedgerSeq<br/>k StateRefs, anchored at the immutable tip"]
        VBase["one sqlite database (db/ledger/), one version label<br/>UTxO table keyed by TxIn, full TxOut bytes;<br/>accounts, instant stake, delegations, DReps;<br/>mark/set/go stake tables; pulser delegator sets"]
        VDiff["Small diff dicts<br/>one per state, last k states<br/>(each forker pins its version, as V2 duplicates a handle)"]
        VPD["In RAM: PoolDistr and per-pool aggregates"]
        VSnap["Snapshot: state in Haskell's format<br/>+ its own copy of the tables"]
        VSeq --> VDiff
        VDiff --> VBase
        VBase -- "SQL aggregation at the epoch boundary" --> VPD
        VSeq -. "takeSnapshot" .-> VSnap
    end

    HSeq -. "same structure" .-> VSeq
    HMap -. "different backend (kept deviation)" .-> VBase
    HSS -. "same NES shape and CBOR" .-> VBase

    style VBase fill:#4a9eff,color:#fff
    style VPD fill:#ff6b9d,color:#fff
    style VDiff fill:#ffa64d,color:#fff
```

| Component | Haskell 11.2.4 | vibe-node (decided) | Decision |
|---|---|---|---|
| **UTxO tables** | A `LedgerTablesHandle` per `StateRef` on a full persistent `Data.Map`, all in RAM (`V2InMemory`); on disk in `V2LSM` | A stdlib `sqlite3` table keyed by `TxIn` (tx id + index big-endian, Haskell's `Ord TxIn`) holding the full `TxOut` bytes; small diff dicts for the last *k* states; each forker pins its version, as V2's duplicated handles do (no V1-style diffs over a backing store) | A1 (revised 2026-12-22) |
| **UTxO in `NewEpochState`** | Empty (V2 keeps the UTxO in the tables) | Empty too: the UTxO is read through the tables, never copied into NES | A2 (HAMT rejected) |
| **Accounts, instant stake, delegations, DReps** | `Data.Map`s inside `NewEpochState`, in RAM | Same NES shape and CBOR; the big maps live in the sqlite store, the last *k* blocks' changes in RAM (VNODE-18, M7.4.4b) | A3 |
| **Stake snapshots (mark, set, go)** | `SnapShots` of `VMap`s in RAM, interned across mark, set and go when decoded (cardano-ledger `Cardano/Ledger/State/SnapShots.hs:316-325, 529-536, 555-563`) | sqlite tables built by SQL aggregation from the account and instant-stake tables at the epoch boundary and rotated mark to set to go by renaming; only `PoolDistr` and the per-pool aggregates stay in RAM; the NES CBOR is unchanged (M7.4.4c) | A3 (decided 2026-12-22) |
| **DRep pulser delegator sets** | `dpDRepState` / `psDRepState` maps of `DRepState`, each with a `drepDelegs` set, in RAM (`Conway/Governance/DRepPulser.hs:98-103, 250-283`) | The per-DRep delegator sets live in the sqlite store (M7.4.4c) | A3 (decided 2026-12-22) |
| **Small maps (pools, protocol parameters)** | `Data.Map`s and records in RAM | Plain containers, copy-on-write across the *k* states; no `immutables` | A3, A8 |
| **Rollback** | Drop `StateRef`s from the `LedgerSeq` | Drop states and their diffs (no undo journals) | C4 |
| **Ledger snapshots** | `<slot>/state` + `<slot>/tables` | Read Haskell's snapshots for the Mithril boot; write the state in Haskell's format, each snapshot with its own copy of the tables | A7 |
| **ImmutableDB** | Chunk, primary and secondary index files; an LRU cache of chunk indexes | Haskell's on-disk format; the Mithril database is opened in place; index files read through Python `mmap` with a small cache (VNODE-20) | A4, A6 |
| **VolatileDB** | `blocks-N.dat` files; block bytes are not kept in RAM | Haskell's files and layout; no block bytes in RAM, optionally a small LRU (VNODE-17) | A5 |
| **State publication** | STM transactions | One immutable snapshot swapped under the chain-selection lock | C3 |

The LedgerDB contracts (`vibe.cardano.storage.ledger_db.api`, module 6.1) and the V2 core (module 6.3) implement this: 6.3 (VNODE-528) builds the table-group and backend seam on the sqlite store, 6.4 (VNODE-535) imports Haskell's tables file, and 6.9 (VNODE-566) deletes the Arrow storage code. How diffs that fall below the anchor are flushed into the store, and the exact `TxOut` byte format the tables store, are settled in 6.3 and recorded in the storage gap entry.

**DuckDB is not used.** Earlier versions of this page proposed DuckDB as a zero-copy analytics layer over the Arrow table. It was never a dependency and nothing in the node needs it. Local-state queries are answered the way the Haskell node answers them.

## Where the code is today

On `main`, `packages/vibe-cardano/src/vibe/cardano/storage/ledger.py` still holds the pre-M7 store: a pyarrow `Table` with a **lossy schema** (address as a string, coin only, datum hash), read fully into RAM, plus a `dict[TxIn → row]` index and a `deque(maxlen=k)` of block diffs, with Arrow IPC snapshots named `ledgerdb-snapshot-N.arrow`. That store is replaced by the design above in modules 6.3, 6.4 and 6.9, and the Arrow storage code goes with it (VNODE-566).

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

Operations 1 and 4 dominate during sync. The design serves them from the diff dicts first (recent changes, small and in RAM) and then from the sqlite UTxO table, whose B-tree is the index (no index in RAM). Operation 7 is SQL aggregation over the account and instant-stake tables into the mark snapshot table, at the epoch boundary (M7.4.4c).

## Mithril Snapshot Import

[Mithril](https://mithril.network/) snapshots are tarballs of the **Haskell node's database directory**, in the Haskell node's own formats.

```mermaid
graph LR
    M["Mithril snapshot<br/>(Haskell db/ directory)"] --> IMM["ImmutableDB<br/>opened in place (A6)"]
    M --> SNAP["Ledger snapshot<br/>&lt;slot&gt;/state + tables (A7)"]
    SNAP --> NES["ExtLedgerState<br/>decoded in Haskell's format"]
    SNAP --> UTXO["UTxO tables<br/>imported once into the sqlite store"]

    style M fill:#9b59b6,color:#fff
    style UTXO fill:#4a9eff,color:#fff
```

1. **ImmutableDB:** the chunk, primary and secondary files are read in place. There is no copy-and-convert step and only one copy on disk (A6).
2. **Ledger state:** vibe-node reads Haskell's snapshot (state file plus tables) and decodes the `ExtLedgerState` in Haskell's format (A7). Haskell's tables file is imported once into the sqlite UTxO table (module 6.4, VNODE-535).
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
    SNAP -- "Yes" --> LOAD["Restore snapshot<br/>(state + the snapshot's own sqlite tables)"]
    SNAP -- "No" --> GEN["Initial ledger state<br/>(genesis / epoch-0 devnet)"]
    LOAD --> REPLAY["Replay immutable blocks<br/>after the snapshot"]
    GEN --> REPLAY
    REPLAY --> SEL["Initial chain selection<br/>over the VolatileDB"]
    SEL --> TIP["Remove clean, resume at the selected tip"]

    style LOAD fill:#4a9eff,color:#fff
```

If the newest snapshot cannot be read (for example because the power failed while it was being written), it is skipped and an older one is used, as the Haskell node does. Restoring the tables opens the snapshot's own sqlite tables; nothing is loaded into RAM, so start-up cost is dominated by the replay from the snapshot point, as in the Haskell node.

## History: the 2026-03 benchmark (corrected)

In March 2026 (milestone M1.7) we benchmarked five Python storage candidates on 1M synthetic UTxOs: DuckDB, SQLite, LMDB through the `py-lmdb` binding, Lance and Arrow with a Python dict index. Arrow with a dict won on speed and was adopted.

**Corrections.** The "LMDB" column below measured the Python `py-lmdb` binding, **not the Haskell node.** The original table labelled it "Haskell (LMDB)". cardano-node 11.2.4 has no LMDB backend at all (see above), so the benchmark says nothing about Haskell's memory or speed. The memory projections the page used to make were also based on the lossy coin-only schema and a fully resident dict, both of which the decided design removes.

| Engine | Bulk insert (1M) | Lookup (μs/op) | Block apply (ms/block) | RSS (peak) | Disk |
|--------|-----------------|----------------|------------------------|-----|------|
| Arrow + dict | 0.325 s | 0.23 | 0.37 | 1,461 MiB | 176 MiB |
| Arrow + NumPy hash index | 0.899 s | 1.74 | 1.12 | 1,461 MiB | 176 MiB |
| LMDB (`py-lmdb`) | 2.514 s | 2.12 | 31.85 | 1,064 MiB | 322 MiB |
| SQLite | 3.769 s | 3.88 | 38.37 | 1,461 MiB | 274 MiB |

*(1M synthetic UTxOs, 10K lookups, 100 block-apply cycles of 300 mutations each, Python 3.14. RSS is `ru_maxrss`, the peak across all runs in one process, so it is not a per-engine figure.)*

The same benchmark measured the index alone, which is why the earlier A1 design used a NumPy index rather than a dict (the sqlite design keeps no index in RAM: the B-tree is the index):

| Index type | Bytes per entry | Lookup |
|------------|----------------|--------|
| Python `dict` | 99 B | 0.23 μs |
| NumPy open-addressing hash table (VNODE-19) | 22 B | 1.74 μs |

What we learned: raw speed was the wrong thing to optimize. Block apply at 0.37 ms or 1.12 ms is far inside a slot either way, while per-entry memory decides criterion 6. The 2026-12 [UTxO store benchmarks](benchmarks/utxo-store.md) measured what this one could not, the memory split on Linux at the preview UTxO's real size and at 2x and 4x, and that comparison decided A1 for sqlite.

### Running the benchmarks

```bash
# Storage engine comparison (1M UTxOs):
uv run --with pyarrow --with lmdb --with numpy \
    python benchmarks/data_architecture/bench_storage.py

# Hash index memory comparison (adjustable scale):
uv run --with numpy python benchmarks/data_architecture/bench_dict_memory.py --scale 5000000
```

Source: `benchmarks/data_architecture/` in the repository root.
