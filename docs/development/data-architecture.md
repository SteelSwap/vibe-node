# Data Architecture

!!! info "Measured follow-up (A8)"
    The value-type, disk-map and small-map measurements behind these decisions (A1,
    A3, A8) are in [Value-Type Benchmarks (A8)](benchmarks/value-types.md).

This page explains how vibe-node stores the chain and the ledger state, and why. The binding constraint is acceptance criterion 6: **match or beat the Haskell node's average memory (RSS) over 10 days.** Memory is pass/fail, so the storage design is chosen to keep as little as possible resident in RAM, while every structure and every observable behaviour mirrors the Haskell node.

!!! note "Decision of 2026-12-22: Arrow stays"
    Elder Millenial's technology decisions (rows A1 to A7 and C4 in the [rework plan](rework-plan.md#technology-decisions-2026-12-22)) keep Apache Arrow as the UTxO storage engine. The earlier M7 plan wanted to delete it in favour of a Python-dict port of Haskell's in-memory backend. That would have made every UTxO entry a resident Python object, which is the wrong trade for criterion 6. This page describes the decided design. The 2026-03 benchmark that first chose Arrow is kept, with corrections, at the end.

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

**There is no LMDB backend in 11.2.4.** The older UTxO-HD `V1LMDB` backing store existed in cardano-node 10.x, but it was removed: ouroboros-consensus 5.5.0.0 (the version 11.2.4 builds against) keeps only `Storage/LedgerDB/{API,Args,Forker,Snapshots,TraceEvent,V2}` and `V2/{Backend,Forker,InMemory,LedgerSeq}`. Earlier versions of this page said that "Arrow replaces LMDB" and compared vibe-node with "Haskell (LMDB)". Both claims were wrong for the node the evaluator runs, and both are corrected below.

In `V2InMemory`, the LedgerDB is a `LedgerSeq`: one `StateRef` per block over the last *k* = 2160 blocks, anchored at the immutable tip. Each `StateRef` pairs an `ExtLedgerState` with a `LedgerTablesHandle` holding a complete persistent `Data.Map TxIn TxOut` (compact `TxOut`s, structurally shared between states). Snapshots are written as `<slot>/state`, `<slot>/tables` and `<slot>/meta` (`V2/InMemory.hs`, `implTakeSnapshot`). **Everything is resident**, so the RSS of a Haskell `V2InMemory` node is the number vibe-node must match or beat (the C2 memory gate in the rework plan).

## Why Arrow stays

A Python object costs far more than a compact GHC heap value. A `dict[TxIn, bytes]` holding the full UTxO set costs about 200 to 250 bytes per entry before the `TxOut` bytes themselves, and all of it is resident. At preview, preprod or mainnet scale that alone would put vibe-node behind `V2InMemory` on RSS.

So vibe-node does the opposite of copying `V2InMemory`'s residency: **it keeps the bulk of the UTxO set on disk in a memory-mapped Arrow file and keeps only a small hot set in RAM.** Only the pages a lookup actually touches become resident, and they are clean, file-backed pages the kernel can drop under pressure. The structure (a sequence of *k* states anchored at the immutable tip, each a base plus differences) is still Haskell's `LedgerSeq`. Only the representation of the base table differs. This is a documented, kept deviation: see [Storage gaps: LedgerDB UTxO tables on a memory-mapped Arrow file](../specs/gaps/storage.md#storage-ledgerdb-utxo-tables-on-a-memory-mapped-arrow-file-instead-of-v2inmemorys-in-ram-datamap).

## The decided design

```mermaid
graph TB
    subgraph "Haskell 11.2.4 (V2InMemory)"
        HSeq["LedgerSeq<br/>k StateRefs, anchored at the immutable tip"]
        HMap["Per StateRef: full persistent Data.Map TxIn TxOut<br/>(all in RAM, structurally shared)"]
        HSnap["Snapshot: &lt;slot&gt;/state + &lt;slot&gt;/tables"]
        HSeq --> HMap
        HSeq -. "takeSnapshot" .-> HSnap
    end

    subgraph "vibe-node"
        VSeq["LedgerSeq<br/>k StateRefs, anchored at the immutable tip"]
        VBase["Base UTxO table at the anchor<br/>memory-mapped Arrow file, sorted by TxIn,<br/>full TxOut bytes (on disk)"]
        VIdx["Compact NumPy index<br/>(VNODE-19, not a Python dict)"]
        VDiff["Small diff dicts<br/>one per state, last k states"]
        VSnap["Snapshot: state in Haskell's format<br/>+ UTxO tables as our Arrow file"]
        VSeq --> VDiff
        VDiff --> VBase
        VIdx --> VBase
        VSeq -. "takeSnapshot" .-> VSnap
    end

    HSeq -. "same structure" .-> VSeq
    HMap -. "different representation (kept deviation)" .-> VBase

    style VBase fill:#4a9eff,color:#fff
    style VIdx fill:#ff6b9d,color:#fff
    style VDiff fill:#ffa64d,color:#fff
```

| Component | Haskell 11.2.4 | vibe-node (decided) | Decision |
|---|---|---|---|
| **UTxO tables** | Full persistent `Data.Map` per `StateRef`, all in RAM (`V2InMemory`) | Memory-mapped Arrow file sorted by TxIn, holding full `TxOut` bytes; a compact NumPy index; small diff dicts for the last *k* states | A1 |
| **UTxO in `NewEpochState`** | Empty (V2 keeps the UTxO in the tables) | Empty too: the UTxO is read through the tables, never copied into NES | A2 (HAMT rejected) |
| **Accounts, instant stake, DReps** | `Data.Map`s inside `NewEpochState`, in RAM | Same NES shape and CBOR; the big maps are disk-backed and loaded at epoch boundaries (VNODE-18); small maps may be HAMTs | A3 |
| **Rollback** | Drop `StateRef`s from the `LedgerSeq` | Drop states and their diffs (no undo journals) | C4 |
| **Ledger snapshots** | `<slot>/state` + `<slot>/tables` | Read Haskell's snapshots for the Mithril boot; write the state in Haskell's format, with the UTxO tables as our Arrow file | A7 |
| **ImmutableDB** | Chunk, primary and secondary index files; an LRU cache of chunk indexes | Haskell's on-disk format; the Mithril database is opened in place; index files read through mmap with a small cache (VNODE-20) | A4, A6 |
| **VolatileDB** | `blocks-N.dat` files; block bytes are not kept in RAM | Haskell's files and layout; no block bytes in RAM, optionally a small LRU (VNODE-17) | A5 |
| **State publication** | STM transactions | One immutable snapshot swapped under the chain-selection lock | C3 |

The LedgerDB contracts (`vibe.cardano.storage.ledger_db.api`, module 6.1) and the V2 core (module 6.3) implement this. How diffs that fall below the anchor are folded into a new base file, and the exact `TxOut` byte format the tables store, are settled in 6.3 and recorded in the storage gap entry.

**DuckDB is not used.** Earlier versions of this page proposed DuckDB as a zero-copy analytics layer over the Arrow table. It was never a dependency and nothing in the node needs it. Local-state queries are answered the way the Haskell node answers them.

## Where the code is today

On `main`, `packages/vibe-cardano/src/vibe/cardano/storage/ledger.py` still holds the pre-M7 store: a pyarrow `Table` with a **lossy schema** (address as a string, coin only, datum hash), read fully into RAM, plus a `dict[TxIn → row]` index and a `deque(maxlen=k)` of block diffs, with Arrow IPC snapshots named `ledgerdb-snapshot-N.arrow`. That store is replaced by the design above in modules 6.3, 6.4 and 6.9. The lossy schema and the in-RAM `read_all` load are the parts that go; Arrow itself stays.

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

Operations 1 and 4 dominate during sync. The design serves them from the diff dicts first (recent changes, small and in RAM) and then from the memory-mapped base through the compact index.

## Mithril Snapshot Import

[Mithril](https://mithril.network/) snapshots are tarballs of the **Haskell node's database directory**, in the Haskell node's own formats.

```mermaid
graph LR
    M["Mithril snapshot<br/>(Haskell db/ directory)"] --> IMM["ImmutableDB<br/>opened in place (A6)"]
    M --> SNAP["Ledger snapshot<br/>&lt;slot&gt;/state + tables (A7)"]
    SNAP --> NES["ExtLedgerState<br/>decoded in Haskell's format"]
    SNAP --> UTXO["UTxO tables<br/>written once as our Arrow file"]

    style M fill:#9b59b6,color:#fff
    style UTXO fill:#4a9eff,color:#fff
```

1. **ImmutableDB:** the chunk, primary and secondary files are read in place. There is no copy-and-convert step and only one copy on disk (A6).
2. **Ledger state:** vibe-node reads Haskell's snapshot (state file plus tables) and decodes the `ExtLedgerState` in Haskell's format (A7). The UTxO tables are written once into the memory-mapped Arrow base file.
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
    SNAP -- "Yes" --> LOAD["Restore snapshot<br/>(state + Arrow UTxO tables, memory-mapped)"]
    SNAP -- "No" --> GEN["Initial ledger state<br/>(genesis / epoch-0 devnet)"]
    LOAD --> REPLAY["Replay immutable blocks<br/>after the snapshot"]
    GEN --> REPLAY
    REPLAY --> SEL["Initial chain selection<br/>over the VolatileDB"]
    SEL --> TIP["Remove clean, resume at the selected tip"]

    style LOAD fill:#4a9eff,color:#fff
```

If the newest snapshot cannot be read (for example because the power failed while it was being written), it is skipped and an older one is used, as the Haskell node does. Restoring the base table is a memory map, not a load, so start-up cost is dominated by the replay from the snapshot point, as in the Haskell node.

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

The same benchmark measured the index alone, which is why the decided design uses a NumPy index rather than a dict:

| Index type | Bytes per entry | Lookup |
|------------|----------------|--------|
| Python `dict` | 99 B | 0.23 μs |
| NumPy open-addressing hash table (VNODE-19) | 22 B | 1.74 μs |

What we learned: raw speed was the wrong thing to optimize. Block apply at 0.37 ms or 1.12 ms is far inside a slot either way, while per-entry memory decides criterion 6.

### Running the benchmarks

```bash
# Storage engine comparison (1M UTxOs):
uv run --with pyarrow --with lmdb --with numpy \
    python benchmarks/data_architecture/bench_storage.py

# Hash index memory comparison (adjustable scale):
uv run --with numpy python benchmarks/data_architecture/bench_dict_memory.py --scale 5000000
```

Source: `benchmarks/data_architecture/` in the repository root.
