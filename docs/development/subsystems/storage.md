# Storage

## Overview
Persistent chain state management. The largest module namespace in the consensus layer (540 functions). ImmutableDB for finalized blocks, VolatileDB for recent forks, LedgerDB for state snapshots, ChainDB as coordinator.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| ouroboros-consensus storage docs | See [specs index](../../specs/index.md) |

## Haskell Package Structure
`Ouroboros.Consensus.Storage` (540 functions) — the largest module namespace in ouroboros-consensus.

## Module Decomposition

The storage layer mirrors `Ouroboros.Consensus.Storage` one database per package. Each package has an `api.py` **contract**: the Haskell record of operations as a `typing.Protocol`, its types and errors as dataclasses and enums, with the Haskell file and line next to each. Consumers and fakes import only the contract; the implementation lands behind it.

```mermaid
flowchart LR
    subgraph contracts["Contracts (vibe.cardano.storage.*.api)"]
        FS["fs.api<br/>System.FS.API.HasFS"]
        IMM["immutable_db.api<br/>ImmutableDB.API"]
        VOL["volatile_db.api<br/>VolatileDB.API"]
    end
    IMM --> FS
    VOL --> FS
    VOL -- "BlockComponent" --> IMM
    ChainDB["ChainDB (M7.6)"] --> IMM
    ChainDB --> VOL
    LedgerDB["LedgerDB (M7.6)"] --> FS
    Fakes["testing/fakes: FakeImmutableDB,<br/>FakeVolatileDB, SimHasFS"] -.implements.-> contracts
```

| Python contract | Haskell module | Record | Implemented by |
|---|---|---|---|
| `vibe.cardano.storage.fs.api` | `System.FS.API` (fs-api 0.4.0.0) | `HasFS` (24 fields) | M7.2.1, M7.2.5 |
| `vibe.cardano.storage.immutable_db.api` | `Ouroboros.Consensus.Storage.ImmutableDB.API` (+ `Storage.Common`) | `ImmutableDB`, `Iterator` | M7.2.1–M7.2.4; node cutover M7.2.7 |
| `vibe.cardano.storage.volatile_db.api` | `Ouroboros.Consensus.Storage.VolatileDB.API` | `VolatileDB` | M7.2.5; node cutover M7.2.6 |
| `vibe.cardano.node.db_lock`, `db_marker`, `recovery` | `Ouroboros.Consensus.Node.{DbLock,DbMarker,Recovery}` | (functions) | M7.2.8 |

Rules the contracts follow (gaps recorded in [Storage gaps](../../specs/gaps/storage.md#storage-api-shape-of-the-python-storage-contracts)):

- Names are the Haskell names in snake case with the record prefix dropped (`tipSlotNo` → `slot_no`, `iteratorNext` → `next`).
- `Either e a` results are returned as `a | e`; expected misses (`MissingBlock`, `SeekBlockError`) are values, API misuse and unexpected failures are raised, as in Haskell.
- Points, chain hashes, anchors, `WithOrigin` and `MaxSlotNo` are the network contract's types (`vibe.cardano.network.block`, `anchored_fragment`); `RealPoint` (a slot and a hash, never genesis) is `vibe.cardano.consensus.block.real_point.RealPoint`, a type of its own, converted to and from the network `Point` with `real_point_to_point` and `point_to_with_origin_real_point`.
- `STM` getters are synchronous snapshot methods; `getIsMember`-style accessors return a function over the snapshot.

The pre-M7 implementations (`chaindb`, `immutable`, `volatile`, `ledger`) stay in place until their replacement modules land. `vibe.cardano.storage` and `vibe.cardano.node` no longer re-export anything: import from the submodule.

## Library Recommendations

See **[Data Architecture](../data-architecture.md)** for the design and its rationale (technology decisions A1 to A7 and the single sqlite store, 2026-12-22).

| Component | Engine | Python Package |
|-----------|--------|---------------|
| UTxO tables (LedgerDB) | V2 table handles: the tables at the anchor in the node's single sqlite ledger store (34-byte `TxIn` keys, `TxOut` bytes), one in-RAM diff per state for the last *k* states; an in-memory reference backend for tests | stdlib `sqlite3` (follow-up to PR #200) |
| Volatile blocks (VolatileDB) | Haskell's `blocks-N.dat` files; no block bytes in RAM | stdlib `io` |
| Immutable blocks (ImmutableDB) | Haskell's chunk, primary and secondary files; Mithril database opened in place; index read through `mmap` | stdlib `io` / `mmap` |
| Ledger snapshots | Haskell's state format (module 6.4) | stdlib `io` |

## Test Strategy

- **Contract conformance** (`tests/conformance/storage/test_storage_runtime_contracts.py`, `golden` marker): reads the Haskell record and constructor definitions from the vendored 11.2.4 sources (and from a frozen fs-api 0.4.0.0 excerpt, since fs-api is not vendored) and checks that every contract field, constructor and constant matches, in order, and that the fakes implement exactly the record.
- **Behaviour** is verified by the implementing modules against Haskell-written databases (ImmutableDB chunk/primary/secondary files, VolatileDB files, the `lock`, `protocolMagicId` and `clean` markers).

## Phase Assignment
**Implementation Phase:** 3
