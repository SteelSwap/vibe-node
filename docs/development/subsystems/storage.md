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
| UTxO tables (LedgerDB) | V2 table handles over a sqlite table in the node's single ledger store, keyed by the 34-byte `TxIn` (tx id + index big-endian, Haskell's `Ord TxIn`) and holding the full `TxOut` bytes (MemPack); the tables at the anchor are in the store, one in-RAM diff per state for the last *k* states; each forker pins its version, as V2 duplicates a `LedgerTablesHandle`; an in-memory reference backend for tests (A1; modules 6.3 and 6.4, Arrow code deleted by 6.9) | stdlib `sqlite3` (the sqlite UTxO backend builds on PR #200's store) |
| Volatile blocks (VolatileDB) | Haskell's `blocks-N.dat` files; no block bytes in RAM | stdlib `io` |
| Immutable blocks (ImmutableDB) | Haskell's chunk, primary and secondary files; Mithril database opened in place; index read through `mmap` | stdlib `io` / `mmap` |
| Ledger snapshots | Haskell's state format; each snapshot carries its own copy of the sqlite tables (module 6.4) | stdlib `io` / `sqlite3` |

## Test Strategy

- **Contract conformance** (`tests/conformance/storage/test_storage_runtime_contracts.py`, `golden` marker): reads the Haskell record and constructor definitions from the vendored 11.2.4 sources (and from a frozen fs-api 0.4.0.0 excerpt, since fs-api is not vendored) and checks that every contract field, constructor and constant matches, in order, and that the fakes implement exactly the record.
- **Behaviour** is verified by the implementing modules against Haskell-written databases (ImmutableDB chunk/primary/secondary files, VolatileDB files, the `lock`, `protocolMagicId` and `clean` markers).
- **Byron chunks** (m7.2.13b, `packages/vibe-cardano/tests/storage/immutable_db/test_byron_chunks.py`, `volatile_db/test_byron_blocks.py`): preprod chunks `00000`-`00003` as cardano-node 11.2.4 wrote them (46 Byron blocks, the genesis EBB included; `tests/fixtures/haskell-db/preprod/`) parse to Haskell's secondary entries, and 3,598 corrupted copies (every byte of three blocks bumped by one, sampled bytes of the rest, every block cut in its middle) are replayed against `db-analyser --db-validation validate-all-blocks --verbose` 11.2.4: `ValidateAllChunks` gives db-analyser's trace, tip and files byte for byte, and the VolatileDB parser stops at the block where Haskell's decoder failed. The capture script (`capture_byron_db_analyser.py`) records the vectors from the pinned oracle image. The epoch size comes from the Byron genesis, registered once by `run_node` (`packages/vibe-cardano/tests/node/test_byron_codec_boot.py`).
- **Block integrity after an unclean stop** (m7.2.6b, `packages/vibe-cardano/tests/storage/volatile_db/test_integrity.py`, `test_crash_cut.py`, `packages/vibe-cardano/tests/node/test_volatile_validate_all.py`, `packages/vibe-cardano/tests/storage/immutable_db/test_validation_corpus.py`): the Cardano `nodeCheckIntegrity` (`consensus/hardfork/combinator/init_storage.py`, the era dispatch of `HardFork/Combinator/Node/InitStorage.hs:32-41` over Shelley's `verifyBlockIntegrity`) is true on all 774 blocks of the Haskell-written `blocks-6.dat` and on all 892 blocks of the preview ImmutableDB fixture, and false on a flipped KES-signature byte and a swapped body, so `ValidateAll` keeps the Haskell file byte for byte and cuts a damaged one at the damaged block (`Truncate (BlockCorruptedErr hash)`, Parser.hs:98-107). Bodies the 11.2.4 decoder rejects (the frozen `block_body.oracle.jsonl` verdicts) answer `False`, the ones it throws on raise. The run shell opens the VolatileDB with the policy `maybeValidateAll` chose. The ImmutableDB corpus gave Haskell's tip and files on all 10,731 cases with the real check as with the oracle check; the suite keeps the cases the check decides. Live against 11.2.4: the `block_integrity` oracle op agrees with the storage check on every request (`tests/conformance/consensus/test_block_integrity_oracle.py`); the VolatileDB corruption differential with the new flipped-signature and swapped-body cases needs the Linux oracle host.

```mermaid
flowchart LR
    M{"clean marker?"} -- "missing" --> E["ChainDbArgs.ensure_validate_all<br/>(Args.hs:162-175)"]
    M -- "present" --> N["NoValidation"]
    E --> O["_open_volatile_db(VALIDATE_ALL)<br/>(Node.hs:869-879)"]
    N --> O2["_open_volatile_db(NO_VALIDATION)"]
    O --> P["parse_block_file<br/>(Parser.hs:68-107)"]
    P --> C["node_check_integrity<br/>(InitStorage.hs:32-41)"]
    C -- "True" --> K["keep the block"]
    C -- "False" --> T["Truncate (BlockCorruptedErr hash)<br/>file cut at the block"]
```

## Phase Assignment
**Implementation Phase:** 3
