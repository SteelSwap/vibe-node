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
| `vibe.cardano.storage.fs.api` | `System.FS.API` (fs-api 0.4.0.0); `System.FS.BlockIO.API` (blockio 0.2.1.0) | `HasFS` (24 fields); `HasBlockIO`, only its two synchronisation fields (`h_synchronise`, `synchronise_directory`), used to fsync the DB marker | M7.2.1, M7.2.5; `HasBlockIO` M7.2.8c (VNODE-808) |
| `vibe.cardano.storage.immutable_db.api` | `Ouroboros.Consensus.Storage.ImmutableDB.API` (+ `Storage.Common`) | `ImmutableDB`, `Iterator` | M7.2.1–M7.2.4; node cutover M7.2.7 (on main since M7.2.7b) |
| `vibe.cardano.storage.volatile_db.api` | `Ouroboros.Consensus.Storage.VolatileDB.API` | `VolatileDB` | M7.2.5; node cutover M7.2.6 |
| `vibe.cardano.node.db_lock`, `db_marker`, `recovery` | `Ouroboros.Consensus.Node.{DbLock,DbMarker,Recovery}` | (functions; a new marker is fsynced, and a cut marker alone in the root is written again, which Haskell does not do: [gap](../../specs/gaps/storage.md#storage-the-db-marker-is-fsynced-when-it-is-created)) | M7.2.8; the fsync M7.2.8c (VNODE-808) |

Rules the contracts follow (gaps recorded in [Storage gaps](../../specs/gaps/storage.md#storage-api-shape-of-the-python-storage-contracts)):

- Names are the Haskell names in snake case with the record prefix dropped (`tipSlotNo` → `slot_no`, `iteratorNext` → `next`).
- `Either e a` results are returned as `a | e`; expected misses (`MissingBlock`, `SeekBlockError`) are values, API misuse and unexpected failures are raised, as in Haskell.
- Points, chain hashes, anchors, `WithOrigin` and `MaxSlotNo` are the network contract's types (`vibe.cardano.network.block`, `anchored_fragment`); `RealPoint` (a slot and a hash, never genesis) is `vibe.cardano.consensus.block.real_point.RealPoint`, a type of its own, converted to and from the network `Point` with `real_point_to_point` and `point_to_with_origin_real_point`.
- `STM` getters are synchronous snapshot methods; `getIsMember`-style accessors return a function over the snapshot.

The pre-M7 implementations (`chaindb`, `ledger`) stay in place until their replacement modules land; the pre-M7 VolatileDB and ImmutableDB are deleted (M7.2.6, M7.2.7), and the pre-M7 ChainDB runs on the Haskell-format stores, the ImmutableDB opened in place on a Mithril or Haskell database. `vibe.cardano.storage` and `vibe.cardano.node` no longer re-export anything: import from the submodule.

### The node's storage open (M7.2.7b, VNODE-480)

Since M7.2.7b the node opens both stores as Haskell's `openChainDB` does (ouroboros-consensus-diffusion `Ouroboros/Consensus/Node.hs:869-879`; `completeChainDbArgs`, `Storage/ChainDB/Impl/Args.hs:185-246`):

- `<db>/immutable` is opened **in place** (a Mithril download or a stopped Haskell node's database; nothing is copied), with `node_immutable_db_chunk_info(config)`: the Byron genesis's `kEpochSlots` (`nodeImmutableDbChunkInfo` of the first era, `HardFork/Combinator/Node/InitStorage.hs:21-28`, `Byron/Node.hs:313-319`), 21600 on preprod and mainnet, 4320 on preview, 50 on the devnet.
- Both stores get the same `nodeCheckIntegrity` predicate, `volatile_db.cardano_codec.cardano_check_integrity(slotsPerKESPeriod, byron)`, over `consensus/hardfork/combinator/init_storage.py` `node_check_integrity` (m7.2.6b's module, M7.2.7b's body), which dispatches on the era as the hard fork combinator does (`HardFork/Combinator/Node/InitStorage.hs:31-41`):
    - Shelley-based blocks: `consensus.shelley.integrity.verify_block_integrity` (KES signature and body hash). An Alonzo-family body with unsorted IsValid indices raises `AlignedValidFlagsError` out of the open, as Haskell's open throws.
    - Byron blocks and EBBs (disk tags 0 and 1): `consensus.byron.integrity.verify_block_integrity` (M7.3.8d) with the Byron `BlockConfig` that `node_byron_block_config(config)` builds from the Byron genesis, as `protocolInfoByron` builds `ByronStorageConfig (mkByronConfig compactedGenesisConfig ...)` (`Byron/Node.hs:236, 255-257`): the genesis protocol magic and `kEpochSlots` = `10 k` (`Byron/Ledger/Config.hs:59-66`). A main block passes when its block signature verifies, its header's protocol magic is the genesis's and its body matches the header's proof; an EBB always passes (`Byron/Ledger/Integrity.hs:58-68`). One config serves both stores (since wave S2b).
- After an unclean stop the policies are **applied**, not only logged: `ValidateAllChunks` and `ValidateAll` (`ensureValidateAll`, Args.hs:162-175).

```mermaid
flowchart TD
    Start["run_shell: no clean marker"] --> EVA["ChainDbArgs.ensure_validate_all()"]
    EVA --> IMM["_open_immutable_db(&lt;db&gt;/immutable, chunk info, ValidateAllChunks, spkp, byron)"]
    EVA --> VOL["_open_volatile_db(&lt;db&gt;/volatile, spkp, ValidateAll, byron)"]
    IMM --> CE{"secondary entry CRC matches?"}
    CE -- yes --> Keep["keep block (no integrity call)"]
    CE -- "no / missing" --> NCI{"cardano_check_integrity: era of the disk tag"}
    VOL --> NCI
    NCI -- "tags 2-7" --> SH["Shelley verify_block_integrity: KES signature, body hash"]
    NCI -- "tags 0, 1" --> BY["Byron verify_block_integrity: signature, protocol magic, body proof; EBB always True"]
    SH -- True --> Keep
    BY -- True --> Keep
    SH -- False --> Trunc["truncate at the block (ChunkErrCorrupt / BlockCorruptedErr)"]
    BY -- False --> Trunc
```

Evidence (`packages/vibe-cardano/tests/`): `storage/immutable_db/test_node_inplace_boot.py` (in-place boot of the Haskell-written preview chunks, db-analyser 11.2.4 rows after the node appends; the boot with a flipped KES-signature byte in the older chunk 00000 keeps the database after a clean stop and truncates it there after an unclean stop, so the `ValidateAllChunks` policy is shown to reach the store), `storage/immutable_db/test_node_integrity.py` (a chunk whose `.secondary` was deleted is rebuilt byte-equal to Haskell's; a flipped KES-signature byte truncates there; the preprod Byron chunks stream db-analyser's 46 rows under both policies; chunk geometry and the Byron `BlockConfig` from the Byron genesis, not the NodeConfig's magic and `k`; the node's own call site gives both openers the same Byron config), `storage/immutable_db/test_byron_node_integrity.py` (14 preprod Byron databases opened by cardano-node 11.2.4 itself after an unclean stop, frozen by `capture_byron_node_integrity.py`: with every secondary index removed all 46 Byron blocks are checked and kept; a changed CRC on the EBB, a main block or the last block keeps the block; a bumped signature byte or protocol magic truncates there, in either store, and so does a bumped body byte under an intact header; each case's input files are pinned by SHA-256; a corrupted EBB is kept and the chunk cut after it; the node's opens leave the same files and tips and trace the same validation events), `storage/volatile_db/test_fixture.py` (the Haskell-written `blocks-6.dat` survives `ValidateAll`, about 0.6 s for its 774 blocks; a flipped signature truncates at that block; through the node's boot the flipped file is kept after a clean stop, `NoValidation`, and truncated after an unclean stop, `ValidateAll`), `node/test_storage_failure_exit.py` (a `FileSystemError` from the chunk append ends the node with a storage exit reason, so no `clean` marker).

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
