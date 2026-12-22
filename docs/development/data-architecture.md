# Data Architecture

!!! info "Measured follow-up (A8)"
    The value-type, disk-map and small-map measurements behind these decisions (A1,
    A3, A8) are in [Value-Type Benchmarks (A8)](benchmarks/value-types.md).

This page explains how vibe-node stores the chain and the ledger state, and why. The binding constraint is acceptance criterion 6: **match or beat the Haskell node's average memory (RSS) over 10 days.** Memory is pass/fail, so the storage design is chosen to keep as little as possible resident in RAM, while every structure and every observable behaviour mirrors the Haskell node.

!!! note "Decisions of 2026-12-22"
    Elder Millenial's technology decisions (rows A1 to A7, C2 and C4 in the [rework plan](rework-plan.md#technology-decisions-2026-12-22)) settle three things this page builds on. The LedgerDB is **synchronous and thread-safe** (C2). It keeps **k states with shared structure, never undo journals** (C4). And the node keeps its large ledger tables, the UTxO set and the big account maps, in **one sqlite store** under `<db>/ledger/` (decision 1 of the same day; the UTxO is not an Arrow file).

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

**There is no LMDB backend in 11.2.4.** The older UTxO-HD `V1LMDB` backing store existed in cardano-node 10.x, but it was removed: ouroboros-consensus 5.5.0.0 (the version 11.2.4 builds against) keeps only `Storage/LedgerDB/{API,Args,Forker,Snapshots,TraceEvent,V2}` and `V2/{Backend,Forker,InMemory,LedgerSeq}`.

In `V2InMemory`, the LedgerDB is a `LedgerSeq`: one `StateRef` per block over the last *k* = 2160 blocks, anchored at the immutable tip. Each `StateRef` pairs an `ExtLedgerState` with a `LedgerTablesHandle` holding a complete persistent `Data.Map TxIn TxOut` (compact `TxOut`s, structurally shared between states). Snapshots are written as `<slot>/state`, `<slot>/tables` and `<slot>/meta` (`V2/InMemory.hs`, `implTakeSnapshot`). **Everything is resident**, so the RSS of a Haskell `V2InMemory` node is the number vibe-node must match or beat (the C2 memory gate in the rework plan).

## Why vibe-node does not copy `V2InMemory`'s residency

A Python object costs far more than a compact GHC heap value. A `dict[TxIn, bytes]` holding the full UTxO set costs about 200 to 250 bytes per entry before the `TxOut` bytes themselves, and all of it is resident. At preview, preprod or mainnet scale that alone would put vibe-node behind `V2InMemory` on memory, measured as the node's cgroup `memory.current` with the page cache included (the strictest reading of criterion 6).

So vibe-node keeps Haskell's **structure** and changes only the **representation** of the bulk table: the tables at the LedgerSeq anchor live on disk in the ledger store, and only the changes of the last *k* blocks are in RAM. This is a documented, kept deviation: see [Storage gaps: UTxO tables in the single sqlite store](../specs/gaps/storage.md#ledgerdb-utxo-tables-in-the-nodes-single-sqlite-store-with-diff-layers-and-pinned-generations-v2-handle-semantics-kept).

## The V2 LedgerDB (module 6.3)

The LedgerDB is a port of ouroboros-consensus 5.5.0.0's V2 LedgerDB, generic over the ledger type (`vibe.cardano.storage.ledger_db.v2`):

```mermaid
graph TB
    subgraph "Haskell 11.2.4 (V2InMemory)"
        HSeq["LedgerSeq<br/>StateRefs of the last k blocks, anchored at the immutable tip"]
        HMap["Per StateRef: a LedgerTablesHandle on a full persistent Data.Map<br/>(all in RAM, structurally shared)"]
        HSeq --> HMap
    end

    subgraph "vibe-node"
        VSeq["LedgerSeq<br/>StateRefs of the last k blocks, anchored at the immutable tip"]
        VH["Per StateRef: a LedgerTablesHandle<br/>(immutable, O(1) duplicate)"]
        VMem["Reference backend (in memory):<br/>one base dict at the anchor + one diff per state"]
        VSql["Node backend (follow-up):<br/>base in the sqlite ledger store + one diff per state"]
        VSeq --> VH
        VH --> VMem
        VH -.-> VSql
    end

    HSeq -. "same structure and behaviour" .-> VSeq

    style VMem fill:#ffa64d,color:#fff
    style VSql fill:#4a9eff,color:#fff
```

- **`LedgerSeq`**: an immutable anchored sequence of `StateRef`s (a ledger state without tables plus a table handle), measured by tip slot. Rollback, pruning and `getPastLedgerAt` are the Haskell functions.
- **Forkers**: a forker holds a private `LedgerSeq`; `forker_push` duplicates the tip handle with the block's diffs, and `forker_commit(txn)` joins the fork onto the LedgerDB's sequence inside the caller's publish transaction and returns the cleanup that closes the orphaned handles.
- **Validation**: `validate_fork` rolls back, then applies or reapplies each block (reapply if it was applied before), exactly as `Ouroboros.Consensus.Storage.LedgerDB.Forker.validate`.
- **Concurrency**: published values are read without a lock; a reader that opens a state takes the `open_handles_lock` read side, while garbage collection, commit cleanup and `close_db` take the write side. The lock order is L0 `chain_sel_lock` → L1 `open_handles_lock` → L2 publish lock → L3 leaf locks. Async callers (LocalStateQuery, the mempool) cross into the LedgerDB with one `asyncio.to_thread` per query or transaction.
- **Backends**: `v2/backend.py` mirrors Haskell's `Backend` class. The in-memory reference backend has `V2InMemory`'s semantics: a version tree with one base dict at the anchor and one diff per state, the base moved forward after garbage collection, every held handle still reading its own version. Its memory test (1 000 000 entries, k = 432) bounds it at 1.1× one plain base dict plus one plain diff dict per state (measured 1.001×).

## The single sqlite ledger store

| Component | Haskell 11.2.4 | vibe-node (decided) | Decision |
|---|---|---|---|
| **UTxO tables** | Full persistent `Data.Map` per `StateRef`, all in RAM (`V2InMemory`) | V2 handles over a `utxo` table in the sqlite ledger store, holding the tables at the anchor as original `TxOut` bytes keyed by 34-byte `TxIn`; one in-RAM diff per state above it | A1, decision 1 |
| **UTxO in `NewEpochState`** | Empty (V2 keeps the UTxO in the tables) | Empty too: the UTxO is read through the tables, never copied into NES | A2 (HAMT rejected) |
| **Accounts, instant stake, DReps, delegator sets** | `Data.Map`s inside `NewEpochState`, in RAM | Same NES shape and CBOR; the big maps are tables in the same sqlite store, with the last *k* blocks' changes as in-memory diffs | A3 |
| **Rollback** | Drop `StateRef`s from the `LedgerSeq` | The same: drop states and their handles (no undo journals) | C4 |
| **Ledger snapshots** | `<slot>/state` + `<slot>/tables` | Read Haskell's snapshots for the Mithril boot; write the state in Haskell's format (module 6.4) | A7 |
| **ImmutableDB** | Chunk, primary and secondary index files; an LRU cache of chunk indexes | Haskell's on-disk format; the Mithril database is opened in place; index files read through mmap with a small cache (VNODE-20) | A4, A6 |
| **VolatileDB** | `blocks-N.dat` files; block bytes are not kept in RAM | Haskell's files and layout; no block bytes in RAM, optionally a small LRU (VNODE-17) | A5 |
| **State publication** | STM transactions | One immutable value swapped under one lock; the ChainDB swaps the chain and the ledger together under the chain-selection lock | C3 |

The account half of the store is PR #200 (`vibe.cardano.ledger.state_store`). The UTxO group is a follow-up that implements the V2 backend seam (`TableBase`, `PinnedBase`, `TableBackend`, `PinRegistry` in `v2/backend.py`) on top of it, so one sqlite file, one commit and one generation label cover every table. Until it lands, the V2 core runs over the in-memory reference backend in tests only. The seam fixes these rules, and a conformance kit (`vibe.cardano.testing.table_backend_kit`) checks them for any store and any pin registry, over any table group (the node's store, and the account-map and delegator-set group that VNODE-597 runs it over):

- **One commit, one label.** The compactor's commit is #200's `StateStore.flush` extended with the UTxO overlay: one `BEGIN IMMEDIATE` transaction (WAL, `synchronous=FULL`) writes the UTxO overlay, the anchor state's account maps, the stake-snapshot groups the anchor names and the label. It is given the anchor's whole `StateRef`, because the account maps and the groups live in the anchor's state. The backend may fold only every N blocks, and may skip a fold while the store is busy (`try_commit` does not wait for the store lock, which M7.4.4c's epoch-boundary SNAP holds for seconds) and catch up on the next call. A fold never changes an answer: the `LedgerSeq` still prunes to *k* in memory exactly as V2 does, and a crash after skipped folds recovers to the last committed label.
- **Pin by pre-images, through one registry.** A state held after a newer commit (an LSQ acquire, a forker) reads its old version through pre-images kept in RAM: the old values of the rows each later commit changed. They live in one `PinRegistry`, the shape of f6's shared pin module (VNODE-597): `capture(new_gen, table, rows)` inside each commit, `pin(gen)`, `pre_images(pin_gen, seen_gen, table, keys)`, `merge_range(...)` and `release(pin)`. The UTxO, the account maps and the delegator sets all use it, and the sqlite UTxO backend implements no pre-image code of its own. Set rows use composite `owner || member` keys whose owner part is fixed-length or length-prefixed.
- **Every commit captures; no pin waits.** Each commit hands the registry the old rows of the keys it touches, whether or not anything is pinned, and the registry never drops the newest captured generation until a newer one is captured. So a pin the store admits while a commit on its base is in flight still finds that commit's pre-images, with no commit-begin or commit-end signal. `pin`, `release` and every read take only the registry's own lock: none waits for a commit's fsync or for the store lock, which M7.4.4c's epoch-boundary SNAP holds for seconds. Keeping nothing unless an older generation is pinned (conditional capture) would lose those pre-images; the kit reproduces it with such a registry and with one that drops the newest generation once its last pin closes.
- **No read transaction outlives one call.** Each `TableBase` read is one short read transaction per batch that reads the label *C* with its rows; the registry then corrects the rows for `seen_gen = C`, so a commit landing in between changes nothing. No reader holds the WAL open, so its growth stays bounded under the cgroup `memory.current` measure. #200's `StateStore.scan()` holds one read transaction across its generator, and every full iteration of a #200 map view goes through it today (snapshot state encoding, whole-state LSQ answers), so the sqlite follow-up pages it by key the same way. The stated exception left is the epoch-boundary active-stake pass: bounded, internal, once per boundary.

```mermaid
sequenceDiagram
    participant K as Compactor
    participant S as PinRegistry (RAM)
    participant DB as sqlite (WAL)
    participant R as Reader of version g (LSQ)
    K->>S: pin(g): a counter under the registry's own lock; never waits for a commit or SNAP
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

On `main`, the running node still uses the pre-M7 store, `packages/vibe-cardano/src/vibe/cardano/storage/ledger.py`: a pyarrow `Table` with a **lossy schema** (address as a string, coin only, datum hash), read fully into RAM, plus a `dict[TxIn → row]` index and a `deque(maxlen=k)` of block diffs, with Arrow IPC snapshots named `ledgerdb-snapshot-N.arrow`. The V2 core (module 6.3) is in `packages/vibe-cardano/src/vibe/cardano/storage/ledger_db/` and is not wired into the node; module 6.4 adds snapshots and replay, and module 6.9 switches the node over and deletes the old store.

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

Operations 1 and 4 dominate during sync. The design serves them from the diffs first (recent changes, small and in RAM) and then from the base at the anchor in the ledger store, one batched read per block.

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
2. **Ledger state:** vibe-node reads Haskell's snapshot (state file plus tables) and decodes the `ExtLedgerState` in Haskell's format (A7). The UTxO tables are streamed once into the sqlite ledger store (module 6.4).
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
    SNAP -- "Yes" --> LOAD["Restore snapshot<br/>(state + the ledger store's tables)"]
    SNAP -- "No" --> GEN["Initial ledger state<br/>(genesis / epoch-0 devnet)"]
    LOAD --> REPLAY["Replay immutable blocks<br/>after the snapshot"]
    GEN --> REPLAY
    REPLAY --> SEL["Initial chain selection<br/>over the VolatileDB"]
    SEL --> TIP["Remove clean, resume at the selected tip"]

    style LOAD fill:#4a9eff,color:#fff
```

If the newest snapshot cannot be read (for example because the power failed while it was being written), it is skipped and an older one is used, as the Haskell node does. The base tables are already on disk in the ledger store, so start-up cost is dominated by the replay from the snapshot point, as in the Haskell node.

## History: the 2026-03 storage benchmark

In March 2026 (milestone M1.7) five Python storage candidates were benchmarked on 1M synthetic UTxOs, and Arrow with a Python dict index was adopted for speed. Those numbers no longer support any decision on this page: the "LMDB" column measured the Python `py-lmdb` binding, not the Haskell node (11.2.4 has no LMDB backend), the schema was the lossy coin-only one, and the memory figures were process peaks across all engines. The lesson stands: raw speed was the wrong thing to optimise, because block apply is far inside a slot with any engine, while resident memory per entry decides criterion 6. The scripts remain in `benchmarks/data_architecture/`.
