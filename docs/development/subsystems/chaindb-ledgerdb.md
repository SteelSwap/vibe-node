# ChainDB and LedgerDB

## Overview

The ChainDB is the node's single owner of chain state. It combines the
ImmutableDB (blocks more than k deep), the VolatileDB (recent blocks on every
fork) and the LedgerDB (the ledger states of the last k blocks), and it runs
chain selection: every block from a peer or from the forge goes in through
`add_block_async`, and only chain selection changes the selected chain and the
ledger state.

vibe mirrors the Haskell node's storage layer from ouroboros-consensus 5.5.0.0
(cardano-node 11.2.4). In the M7 rework the work is split into plan modules
6.1 to 6.9. Module 6.1 publishes the **contracts**: the Haskell records copied
field by field as Python `typing.Protocol` classes and frozen dataclasses, so
that other systems (network, N2C, mempool, forging) can code against them
before the implementations land.

```mermaid
flowchart LR
  subgraph ChainDB["ChainDB (chain_db.api.ChainDB)"]
    CS["ChainSel<br/>add_block_async → validate_fork → switch"]
    IMM[("ImmutableDB")]
    VOL[("VolatileDB")]
    LDB["LedgerDB<br/>(ledger_db.api.LedgerDB)"]
    CS --> VOL
    CS --> LDB
    CS -- copy blocks > k deep --> IMM
  end
  BF["BlockFetch client"] -- add_block_async --> CS
  FORGE["Forge loop"] -- add_block_async --> CS
  CSS["ChainSync servers"] -- new_follower --> ChainDB
  BFS["BlockFetch server"] -- stream --> ChainDB
  MP["Mempool, LocalStateQuery, forging"] -- read-only forkers --> ChainDB
```

## Contract modules (plan module 6.1)

| Haskell module (11.2.4 pins) | Python contract | Main symbols |
|---|---|---|
| `Ouroboros.Consensus.Storage.ChainDB.API` (`ChainDB` record, API.hs:179-522) | `vibe.cardano.storage.chain_db.api` | `ChainDB`, `AddBlockPromise`, `AddBlockResult`, `ChainSelectionPromise`, `WithPoint`, `ChainDbError`, `ChainDbFailure`, `add_block`, `get_current_tip`, `get_serialised_block_with_point`, `stream_all`, `trigger_chain_selection` |
| `…ChainDB.API.Types.InvalidBlockPunishment` | `vibe.cardano.storage.chain_db.api` | `InvalidBlockPunishment`, `Invalidity`, `no_punishment`, `branch` |
| `…ChainDB.API` (followers) | `vibe.cardano.storage.chain_db.follower` | `Follower`, `ChainType`, `traverse_follower` |
| `…ChainDB.API` (iterators) | `vibe.cardano.storage.chain_db.iterator` | `Iterator`, `IteratorResult`, `UnknownRange`, `empty_iterator`, `traverse_iterator` |
| `Ouroboros.Consensus.Fragment.Diff` | `vibe.cardano.storage.chain_db.chain_diff` | `ChainDiff`, `diff`, `apply`, `extend`, `truncate` |
| `Ouroboros.Consensus.Storage.LedgerDB.API`, `.Forker`, `.V2.LedgerSeq`, `.Snapshots` (types) | `vibe.cardano.storage.ledger_db.api` | `LedgerDB`, `Forker`, `ReadOnlyForker`, `Target`, `GetForkerError`, `ValidateResult`, `validate`, `LedgerTablesHandle`, `StateRef`, `InitDB`, `InitLog`, `initialize`, `DiskSnapshot` |

Fakes for consumer unit tests: `vibe.cardano.testing.fakes.chain_db.FakeChainDB`
(one selected chain held in memory) and
`vibe.cardano.testing.fakes.ledger_db.FakeLedgerDB` (a fixed list of ledger
states, loadable from golden `ExtLedgerState` bytes). A test that uses a fake
never counts as verified against Haskell.

### How the Haskell records map to Python

- **Names.** Every record field keeps its Haskell name in `snake_case`
  (`forkerReadTables` → `forker_read_tables`, `closeDB` → `close_db`).
- **Effects.** A field of type `STM m a` that only reads is a plain method
  returning a consistent snapshot. The LedgerDB is synchronous and
  thread-safe (decision C2): every field of the LedgerDB records
  (`LedgerDB`, `TestInternals`, `InitDB`, the forkers, `LedgerTablesHandle`)
  is a plain method, and so are the ChainDB fields that only open or read
  LedgerDB forkers (`allocInRegistryReadOnlyForkerAtPoint`,
  `openReadOnlyForkerAtPoint`, `getStatistics`); async callers use
  `asyncio.to_thread`. Any other ChainDB field of type `m a`, or an `STM`
  field that waits (`blockWrittenToDisk`, `blockProcessed`), is an `async`
  method. `forkerCommit` takes the caller's `PublishTxn` and returns a
  synchronous cleanup. Continuation brackets (`withTipForker`,
  `withReadOnlyForkerAtPoint`) are `contextlib` context managers; a pure
  value field (`tablesSize`) is a property.
- **Type parameters.** `blk` and `Header blk` are the type parameters `Blk`
  and `Hdr`; the LedgerDB's `l` is `L`. A state with table diffs
  (`l blk DiffMK`) is passed as `(state, diffs)`.
- **Sum types.** Each constructor is a frozen dataclass and the type is a
  `type` alias of their union (`GetForkerError = PointNotOnChain | PointTooOld`).
  Exceptions (`ChainDbError`, `LedgerDbError`) are exception classes.
- **Left out on purpose.** The Peras fields of the `ChainDB` record
  (`getPerasWeightSnapshot` … `getTimeResolutionContextHandle`) and LoE are
  NEW capabilities (plan §7.2). `rollback_exceeds_suffix` drops Haskell's
  `PerasWeightSnapshot` argument: it is empty on every 11.2.4 network, so a
  fragment's weight is its length. Types the Haskell modules only re-export
  (`BlockComponent`, `StreamFrom`, `StreamTo`, `SeekBlockError`) belong to the
  storage contract (m7.2.0); replay and forker trace types come with 6.3 and
  6.4; the snapshot-converter streaming types are not used by the node.
- **Helper functions.** The functions the Haskell modules export next to the
  records (`getCurrentTip`, `streamAll`, `getSerialisedBlockWithPoint`,
  `validate`, `initialize`, …) are present. Those that need a type from an
  unmerged contract raise `NotImplementedError` naming the module that fills
  them in.

### Consumed types

The contracts use types that other systems define once (plan §2.2):
`Point`, `MaxSlotNo`, `ChainUpdate`, `AnchoredFragment`, `WithFingerprint`
and `ChainSelStarvation` (network, m7.7.0); `BlockComponent`, `StreamFrom`,
`StreamTo`, `SeekBlockError` and `FsError` (storage, m7.2.0);
`HeaderStateHistory` and `HeaderWithTime` (consensus, m7.3.0a);
`ExtLedgerState` and `ExtValidationError` (consensus, m7.3.0b); `TxIn`
(serialization, m7.1.0); the resource registry (m7.8.0b). Until those
contracts merge, each appears in the contract module as a commented
`typing.Any` placeholder naming its owner, and is replaced by an import when
the owner lands.

### Verification

`packages/vibe-cardano/tests/storage/test_chain_db_ledger_db_contract.py`
(marker `golden`) reads the vendored Haskell sources and checks, for 22
records and 20 sum types, that every field and constructor is present with
the Haskell name and the effect mapping above, that the fakes implement every
member, that every name in the export lists of `ChainDB.API`,
`Fragment.Diff`, `LedgerDB.API` and `LedgerDB.Forker` is in the contracts or
on a short exclusion list with its reason, and that every `Haskell:`
citation in the contracts resolves to the cited symbol in the cited line
range.

## Implementation modules

| Plan module | Haskell counterpart | Python target |
|---|---|---|
| 6.2 fragment diff and paths | `Fragment.Diff`, `ChainDB.Impl.Paths` | `chain_db/chain_diff.py`, `chain_db/paths.py` |
| 6.3 LedgerDB V2 core | `LedgerDB.V2`, `.V2.{LedgerSeq,Forker,InMemory,Backend}`, `LedgerDB.Forker`, `LedgerDB.Args`, `Ledger.Tables.Diff` | `ledger_db/v2/`, `ledger_db/{forker,args,diff,ext_ledger}.py` (6.3a and 6.3b; not wired into the node until 6.9) |
| 6.4 snapshots and replay | `LedgerDB.Snapshots`, `LedgerDB.API.initialize`, `LedgerDB` (`openDB`), the snapshot parts of `V2`, `V2.InMemory`, `V2.Backend` | `ledger_db/snapshots.py` (6.4a), `ledger_db/api.py` `initialize`, `ledger_db/open_db.py`, `ledger_db/v2/{impl,in_memory,backend}.py` (6.4b) |
| 6.5 follower and iterator | `ChainDB.Impl.{Follower,Iterator}` | `chain_db/follower.py`, `chain_db/follower_impl.py`, `chain_db/iterator.py`, `chain_db/iterator_impl.py` |
| 6.6 ChainSel | `ChainDB.Impl.ChainSel`, its parts of `.Types`, `.BlockCache`, `Block.SupportsDiffusionPipelining` | `chain_db/chain_sel.py`, `chain_db/chain_sel_types.py`, `chain_db/block_cache.py`, `consensus/block/supports_diffusion_pipelining.py` (6.6a, generic; not wired into the node) |
| 6.7 open, background, query | `ChainDB.Impl`, `.Impl.Types`, `.Background`, `.Query`, `.Args` | `chain_db/types.py`, `args.py`, `background.py`, `query.py` (6.7a); `chain_db/impl.py` (6.7b) |
| 6.9 cutover | — | the running node uses the new ChainDB; legacy `storage/{chaindb,ledger,ledger_seq,chain_follower}.py` are deleted |

Until 6.9 the running node still uses the legacy `vibe.cardano.storage.chaindb`
and `vibe.cardano.storage.ledger`; the contracts and the V2 core change no
runtime behaviour.

Module 6.2 is implemented: `chain_db/chain_diff.py` (all of `Fragment.Diff`) and
`chain_db/paths.py` (all of `ChainDB.Impl.Paths`), on the network `AnchoredFragment`.
They are not called on the live path until ChainSel (6.6) and the cutover (6.9), which
deletes the legacy `ChainDB._compute_chain_diff`, `_walk_chain`, `_best_candidate_from`
and `_is_reachable_from_chain`.

### LedgerDB V2 core (6.3a, VNODE-696)

Module 6.3 is split in two. M7.6.3a (VNODE-696, PR #209) is the V2 core below; its
acceptance is what it proves: the plan 0.10b LedgerDB trace replay (valid and invalid
blocks), the diff algebra, the 1M-entry / k=432 memory test, the concurrency and leak
tests, and the reference and sqlite UTxO backends (the backend conformance kit, a SIGKILL
durability test and the state-machine tests with every fold mirrored into the store).
M7.6.3b (VNODE-697) takes the rest: the `ExtLedgerState` verification, the era-boundary
`TxOut` and `GetUTxOWhole` goldens, and the k=2160 C2-soak RSS gate; it starts after
M7.3.13b.

The V2 LedgerDB is generic over the ledger type: the ledger configuration in
`LedgerDbCfg.ledger_db_cfg` is the `ApplyBlock` dictionary (`get_tip`,
`get_block_key_sets`, `tick_then_apply`, `tick_then_reapply`, `ledger_error`),
which Haskell resolves by type class. Its tests run it on a port of the
Haskell `TestBlock` ledger (`vibe.cardano.testing.ledger_db_test_block`):

| Test | Haskell counterpart |
|---|---|
| `tests/storage/ledger_db_v2/test_state_machine.py` | `Test.Ouroboros.Storage.LedgerDB.StateMachine` (`Init`, `GetState`, `ValidateAndCommit`, `OpenAndCloseForker`, `DropAndRestore`, `checkNoLeakedHandles`) |
| `tests/storage/ledger_db_v2/test_diff.py` | `Test.Consensus.Ledger.Tables.Diff` |
| `tests/storage/ledger_db_v2/test_in_memory_handle.py` | `V2.InMemory` semantics against full dicts |
| `tests/storage/ledger_db_v2/test_v2_forker.py`, `test_v2_ledger_seq.py` | `openStateRefAtTarget`, `implForkerCommit`, `validate`, `LedgerSeq` (including several states at one slot) |
| `tests/storage/ledger_db_v2/test_chain_db_forker_registry.py` | `ChainDB.Impl.Query.getReadOnlyForkerAtPoint`'s registry use (key released on `PointNotOnChain` / `PointTooOld`) |
| `tests/storage/ledger_db_v2/test_concurrency.py` | the STM and `RAWLock` guarantees (consistent views, held handles, lock order) |
| `tests/storage/ledger_db_v2/test_memory.py` | criterion 6: one base plus one diff per state |
| `tests/conformance/storage/test_ledger_db_v2_haskell_traces.py` | Haskell's own state-machine traces from plan 0.10b: 376 with valid blocks and 94 with invalid ones (`InvalidBlock` at Haskell's base point, chain unchanged). Every command is checked, the snapshot commands included (6.4b): after each line the two handle counts Haskell recorded, and after each command that touches the disk the file listing with every file's size (5,180 listings, 1,459 of them non-empty, with 2,126 `meta` files); `Init` and `DropAndRestore` open through `openDBInternal` |
| `tests/storage/ledger_db_v2/test_initialize.py` | `initialize`'s snapshot decisions transcribed from `API.hs` (too recent, skip-not-delete, delete-then-trace, the `InitLog` nesting, the stream's critical error) and the V2 snapshot internals |

`try_take_snapshot`, the snapshot policy and the request queue are module 6.4c;
`get_header_state_history` is 6.3b's
(next section). The sqlite UTxO backend of the single
ledger store (`v2/sqlite_backend.py`) implements `v2/backend.py`'s seam on PR #200's
`StateStore`: its UTxO rows are written by `StateStore.flush`'s `in_txn` callback, inside
the flush's one transaction and under the store lock, before the label and the anchor
groups (`flush(groups=)`) are recorded.

### LedgerDB V2 on `ExtLedgerState` (6.3b, VNODE-697)

M7.6.3b runs the V2 core on the Cardano ledger type. `ledger_db/ext_ledger.py` is the
`ApplyBlock` dictionary for `ExtLedgerState (HardForkBlock (CardanoEras c))`
(`Ledger/Extended.hs:371-405` over `Ledger/Abstract.hs:202-262`), over 3.13b's tick and
apply in `consensus/ledger/extended.py`:

* `get_tip` is `castPoint . getTip . ledgerState`, the HFC `getTip` of the tip era
  (`shelleyTipToPoint`, Byron's `getByronTip`);
* `get_block_key_sets` is the HFC dispatch: empty for Byron, `neededTxInsForBlock` for a
  Shelley-based block (a raw `CardanoBlock` raises, naming M7.4.25, which brings the era
  transaction decoders);
* `tick_then_apply` / `tick_then_reapply` follow `tickThenApplyLedgerResult`: tick with the
  tables forgotten, `applyDiffForKeys` of the forker's values with the tick's diffs, apply
  (ledger rules, then `validateHeader`) or reapply, then the block's difference and
  `prependDiffs`; `ledger_error` is `ExtValidationError`.

The same module has the hard fork table instances the backends use: `upgrade_tables`
(`CanUpgradeLedgerTables`, `extendTables` when the tip eras differ) and the Cardano
`IndexedMemPack` of `TxOut` (`indexed_unpack_tx_out`, which unpacks in the reading state's
era and refuses Byron with Haskell's `"unpacking a byron txout"`). The in-memory backend's
`duplicate_with_diffs` runs `upgradeTables st0 st1` before the diffs
(`InMemory.hs:131-152`); the sqlite backend, like Haskell's LSM backend, has no
`upgradeTables` and decodes each value for the reading state's era (`to_tx_out_bytes` /
`from_tx_out_bytes`, `LSM.hs:141-156`). In `api.py`, `forker_current_point`,
`current_point`, `ledger_state_read_only_forker` and `config_ledger_db` are filled in, and
`v2/impl.py` has `get_header_state_history` (`V2.hs:286-308`).

```mermaid
flowchart LR
    F["forker: read the block's keys<br/>(tip state's era)"] --> T["tick, tables forgotten<br/>(HFC tick, ledger view, header tick)"]
    T --> K["applyDiffForKeys<br/>values + tick diffs"]
    K --> A{"previously applied?"}
    A -- no --> AP["apply: ledger rules,<br/>then validateHeader"]
    A -- yes --> RA["reapply: no checks"]
    AP --> D["diff(values, values after)<br/>prependDiffs tick"]
    RA --> D
    D --> P["forker_push:<br/>duplicate_with_diffs(st0, st1, diffs)"]
    P --> U{"tip eras differ?"}
    U -- "in memory" --> UP["upgradeTables, then applyDiff"]
    U -- "sqlite" --> RE["stored as written;<br/>read-era decode"]
```

What it is checked against:

| Test | Haskell evidence | Result |
|---|---|---|
| `tests/storage/ledger_db_v2/test_ext_ledger_state.py` | preview `PraosState`s a Haskell node wrote at slots 89765262, 89766608 and 89771093 (and 89735034 / 89743744 from 11.2.4) and the original headers between them | the ImmutableDB replay ends in Haskell's slot-89766608 state; `validateFork` over 148 more blocks, across the epoch 1038/1039 boundary, ends in the 11.2.4 slot-89771093 state; 282 blocks of epoch 1038 at k = 432 end in the slot-89743744 state |
| same | `openStateRefAtTarget`, `validate`, `ledgerStateReadOnlyForker`, `implGetHeaderStateHistory` | a read-only forker at every one of the 101 points of the window returns that point's state and its `LedgerState` (CDB-17); a point older than the anchor is `PointTooOld Nothing`, one off the chain `PointNotOnChain`; k + 1 rollbacks are `ValidateExceededRollBack (ExceededRollback k (k+1))` with nothing changed (CDB-M2); a block not applied before is fully validated and rejected with the base and block points; the header state history's times are the Haskell Conway start `Bound` plus one second per slot |
| `tests/conformance/storage/test_ledger_db_v2_txout_upgrade.py` | the golden `LedgerState_{Shelley..Babbage}` and the 11.2.4 oracle's `translate_era` of each (image `04ad95cf`) | the era-E MemPack bytes, read in era E+1 through both backends, equal the UTxO of Haskell's translated state byte for byte; Byron and too-new constructors fail as Haskell's do |
| `tests/conformance/storage/test_ledger_db_v2_utxo_whole.py` | the 11.2.4 devnet snapshot at slot 1349 and the oracle's `digests` of it | the whole `utxo` table read from the sqlite backend in `Ord TxIn` order and encoded as the ledger's `UTxO` map has `utxo_sha256` `ca3992c9…` and `utxo_size` 9 |

The preview replays use the test-only `ReapplyOnlyEraLedger` (no ledger rules, plan module
4.25 brings them) and reapply the blocks as ChainSel's previously-applied set makes Haskell
do; a first application is rejected by the golden ledger state's protocol parameters
(`maxBlockHeaderSize` 0), which is itself the Haskell order (ledger, then header). Still to
do: the replay of UTxO-bearing preview blocks with the era ledgers (after M7.4.25), the
k = 2160 RSS gate in the C2 soak, the live LocalStateQuery switch to read-only forkers
(M7.8.12b) and the ChainSel use of `ValidateExceededRollBack` on the live path (6.9, which
deletes the legacy `chaindb.py` rollback path).

Module 6.4 part a (VNODE-651) is implemented: `ledger_db/snapshots.py` reads and
writes the `ledger/<slot>[_<suffix>]/` container exactly as 11.2.4 does (names and
listing, `meta`, `crcOfConcat`, the `encodeL` envelope, `readIncremental`, the
`tables` wrapper, and `loadSnapshot`'s checks and `implTakeSnapshot`'s writes in
Haskell's order), with the ledger codecs behind a `SnapshotCodec` seam. It is
checked against the pinned ledger oracle's own `loadSnapshot` on 72 damaged
snapshots (`tests/conformance/storage/test_ledger_snapshot_container.py`); see
[Ledger Database](../../specs/storage/ledgerdb.md#vibe-node-the-snapshot-container-m764a).

Module 6.4 part b (m7.6.4b) ports the initialisation flow, generic over the ledger
through the `SnapshotCodec`:

* `ledger_db/api.py`: `initialize` (`tryNewestFirst`, `snapshotTooRecent`, the skip and
  delete rules, the `InitLog` accumulator) and `replay_starting_with` (`streamAll` over the
  ImmutableDB `StreamAPI`, `initReapplyBlock`, `inspectLedger`, the `ReplayedBlock` trace),
  with the replay trace types;
* `ledger_db/open_db.py`: `openDB`, `doOpenDB` and `openDBInternal` (`LedgerDB.hs`);
* `ledger_db/snapshots.py`: the `SnapshotManager` record, `snapshotsMapM_`,
  `destroySnapshots` and the `InvalidSnapshot` trace;
* `ledger_db/v2/in_memory.py`: `takeHandleSnapshot`, `openStateRefFromSnapshot`
  (`loadSnapshot` plus a fresh handle) and the backend's `snapshotManager`; the backend
  seam (`v2/backend.py`) takes Haskell's arguments;
* `ledger_db/v2/impl.py`: `mkInitDb`'s `initFromSnapshot`, `withStateRef` and the test
  internals `takeSnapshotNOW`, `wipeLedgerDB` (temporary snapshots only) and
  `truncateSnapshots` (the `state` file only).

```mermaid
flowchart TD
    L[listSnapshots, newest first] --> N{snapshot left?}
    N -- no --> G[trace ReplayFromGenesis<br/>initFromGenesis<br/>replay from Origin]
    N -- yes --> R{too recent?<br/>goal Origin, or slot above the goal<br/>or equal to it at an EBB}
    R -- yes --> D1[delete if temporary<br/>trace InvalidSnapshot TooRecent] --> N
    R -- no --> I[initFromSnapshot]
    I -- loads --> S[trace ReplayFromSnapshot<br/>replay from its tip]
    I -- "no meta, foreign backend, legacy file" --> K[trace InvalidSnapshot<br/>keep the snapshot] --> N
    I -- "any other failure" --> D2[delete if temporary<br/>then trace InvalidSnapshot] --> N
```

The checks are Haskell's own: the 470 state-machine traces now replay every
`ForceTakeSnapshot`, `TruncateSnapshots`, `WipeLedgerDB` and `DropAndRestore` with
Haskell's file listings and sizes, through a test-only `TestBlock` snapshot codec
(`testing/ledger_db_test_block_codec.py`); see
[Ledger Database](../../specs/storage/ledgerdb.md#vibe-node-initialize-and-replay-m764b).
This closes CDB-07, RUN-10 and RUN-11 in library form; the node still runs the legacy
snapshots until 6.9. Left for 6.4c: the Cardano `SnapshotCodec` through `initialize`, the
Mithril snapshot opened in place, the sqlite (store) restore, the snapshot policy and
the request queue (CDB-16, RUN-3, EVID-13).

Module 6.5 is implemented in three parts. The iterator half is m7.6.5a (VNODE-652): `chain_db/iterator_impl.py` ports all of
`ChainDB.Impl.Iterator` (`newIterator`, `implIteratorNext`, `implIteratorClose`,
`closeAllIterators`, `computePathVolatileDB`) and the iterator parts of `ChainDB.Impl.Types`
(`IteratorKey`, `TraceIteratorEvent`) over the M7.2 ImmutableDB and VolatileDB. It sits next
to the contract `chain_db/iterator.py` because a contract may not import `chain_db/paths.py`,
and `chain_db/impl.py` is 6.7's name for `ChainDB.Impl`. The eight unit cases of Haskell's
`Test.Ouroboros.Storage.ChainDB.Iterator` (#773 twice, #1435 cases 1 to 6) pass over the real
DBs, and ranges of the Haskell-written preview ImmutableDB chunks and `blocks-6.dat` stream byte
for byte, across the immutable/volatile boundary too
(`packages/vibe-cardano/tests/storage/chain_db/test_iterator.py`).

The follower half is m7.6.5b (VNODE-667): `chain_db/follower_impl.py` ports all of
`ChainDB.Impl.Follower` (`newFollower`, `instructionHelper` with `rollForwardImmutableDB` and
`instructionSTM`, `forward`, `switchFork`, `closeAllFollowers`), the follower parts of
`ChainDB.Impl.Types` (`FollowerKey`, `FollowerHandle`, `FollowerState`, `FollowerRollState`,
`TraceFollowerEvent`) and `Query.getAnyBlockComponent`, over a `FollowerEnv` holding
`cdbChain`, `cdbTentativeHeader`, the follower map and the two DBs; the contract's
`traverse_follower` is filled in. In-memory followers serve each header's original bytes
(`unnest` + `encodeDiskDep`). Checked two ways: Haskell's follower unit cases
(`followerInstructionOnEmptyChain`, `followerSwitchesToNewChain`, issue 4183) and issue 3999
(an iterator case) over the real DBs (`packages/vibe-cardano/tests/storage/chain_db/test_follower.py`),
and a replay of 718 cases of Haskell's own ChainDB q-s-m model (pass 3 of the storage-model
traces, `tests/conformance/vectors/storage/chaindb-sm/`): the replay moves `cdbChain` to the
model's selection the way `switchTo` and `copyToImmutableDB` do and every `NewFollower`,
`FollowerInstruction`, `FollowerForward` and `FollowerClose` answer equals Haskell's
(`tests/conformance/storage/test_chaindb_follower_traces.py`). The same traces are the
acceptance source for chain selection (6.6) and the ChainDB (6.7). Not done yet: the
`fromChainDbEnv` / `ChainDB.stream` / `ChainDB.newFollower` wiring (6.7), the switch of the
chain-sync servers from the legacy `chain_follower.py` (6.9), and the live check of a Haskell
node block-fetching across the boundary (6.9).

m7.6.5c (VNODE-676) checks the iterators against the same traces. The replay, shared with the
followers (`tests/conformance/storage/chaindb_sm_replay.py`), now also stores a block only when
`chainSelSync` would (not when it is no newer than the anchor of `getCurrentChain`), closes the
VolatileDB on `Close` and reopens it from its files on `Reopen`, so later garbage collections see
Haskell's file layout. A third batch, `iterators`, comes from the same image with other generator
arguments: of 240,000 generated cases it keeps the 164 where an iterator may read a block that a
VolatileDB garbage collection removed, cut after their last iterator command (2.6 MB). Over all
three batches (386 cases) every `Stream` (645), `IteratorNext` (71), `IteratorNextGCed` (302) and
`IteratorClose` (20) answer equals Haskell's, compared as Haskell's `postcondition` does
(`tests/conformance/storage/test_chaindb_iterator_traces.py`), including 20 VolatileDB misses
retried from the ImmutableDB and one switch back to the VolatileDB. No difference was found, so
`iterator_impl.py` did not change. Two branches stay code-checked only (see the gap entry
"ChainDB iterators" in [storage gaps](../../specs/gaps/storage.md)): an `IteratorBlockGCed`
answer, which Haskell's own comparison accepts loosely, and the retry iterator reaching the
ImmutableDB tip with points left, which no trace reaches.

```mermaid
stateDiagram-v2
    [*] --> InImmutableDB: end <= immutable tip, or path fits onto the tip
    [*] --> InVolatileDB: path completely in the VolatileDB
    InImmutableDB --> InImmutableDB: NotDone
    InImmutableDB --> InVolatileDB: DoneAfter / Done with SwitchToVolatileDBFrom
    InImmutableDB --> Closed: DoneAfter / Done otherwise
    InVolatileDB --> InVolatileDB: block read, points left
    InVolatileDB --> Closed: last point read
    InVolatileDB --> InImmutableDBRetry: block missing, found in the ImmutableDB
    InVolatileDB --> InVolatileDB: block missing everywhere (IteratorBlockGCed)
    InImmutableDBRetry --> InImmutableDBRetry: copied block, more to come
    InImmutableDBRetry --> InVolatileDB: copied block was the ImmutableDB tip, or mismatch after progress
    InImmutableDBRetry --> Closed: last point, or mismatch at once (IteratorBlockGCed)
    Closed --> [*]
```

### ChainSel (6.6a, VNODE-701)

Module 6.6 is split in two. m7.6.6a (VNODE-701) is the generic chain selection below; 6.6b is
the Cardano instances (see
[ChainSel's Cardano instances](#chainsels-cardano-instances-66b)). `chain_db/chain_sel.py`
ports `ChainDB.Impl.ChainSel` of ouroboros-consensus 5.5.0.0 without Cardano code: `addBlockAsync`, the `ChainSelAddBlock` arm of
`chainSelSync`, `chainSelectionForBlock`, `constructPreferableCandidates` (over the 6.2 paths),
`chainSelection` and `validateCandidate` (over the V2 LedgerDB's `validate_fork`),
`switchTo`, `initialChainSelection`, `getKnownHeaderThroughCache`, `mkChainSelEnv`,
`isPipelineable`, `ignoreInvalid`, `ignoreInvalidSuc`, `compareChainDiffs` and
`olderThanImmTip`. Its parts of `ChainDB.Impl.Types` (the chain-selection queue, `BlockToAdd`,
`InternalChain`, `InvalidBlocks`, the `TraceAddBlockEvent`, `TraceInitChainSelEvent`,
`TraceValidationEvent` and `TracePipeliningEvent` constructors) are in
`chain_db/chain_sel_types.py`, `ChainDB.Impl.BlockCache` is `chain_db/block_cache.py`, and the
`BlockSupportsDiffusionPipelining` class with its two instances
(`DisableDiffusionPipelining`, `SelectViewDiffusionPipelining`) is
`consensus/block/supports_diffusion_pipelining.py`. `mkPunishThisThread` throws
`PeerSentAnInvalidBlockException` to the peer thread through the resource registry's
asynchronous exceptions (m7.8.16). The storage `TestBlock` and its `ExtLedgerState` (BFT mock
protocol, the envelope checks with `UnexpectedEBBInSlot`, the Peras certificate rule) moved to
`vibe.cardano.testing.chain_db_test_block` so the conformance replays and the unit tests share
one block.

Left out, as the plan says: Limit on Eagerness (the candidate is never trimmed), Peras weights
(empty), `chainSelAsync` with `ChainSelReprocessLoEBlocks`, and `ChainSelAddPerasCert`. Not wired
into the node yet: 6.7 opens the ChainDB and runs `addBlockRunner`, 6.9 switches the node over.

```mermaid
flowchart TD
    Q[ChainSelQueue: getChainSelMessage] --> A{olderThanImmTip?<br/>an EBB at the tip's block number is not}
    A -- yes --> A1[trace IgnoreBlockOlderThanImmTip<br/>written = False]
    A -- no --> B{in the VolatileDB?}
    B -- yes --> B1[trace IgnoreBlockAlreadyInVolatileDB<br/>written = True]
    B -- no --> C{in cdbInvalid?}
    C -- yes --> C1[trace IgnoreInvalidBlock<br/>punish BlockItself<br/>written = False]
    C -- no --> D[VolatileDB.putBlock<br/>written = True]
    D --> E[chainSelectionForBlock]
    E --> F{fits the tip?}
    F -- yes --> G[extend with maximal successor chains]
    F -- no --> H{reachable from the current chain?}
    H -- yes --> I[fork diff + successors<br/>drop if rollback exceeds suffix]
    H -- no --> S[StoreButDontChange]
    G --> P{preferCandidate?}
    I --> P
    P -- none --> S
    P -- some --> L[chainSelection: best first<br/>set tentative header if pipelineable]
    L --> V[validateCandidate: LedgerDB.validateFork]
    V -- invalid --> X[addInvalidBlock, punish by slot rule<br/>clear tentative header: trap<br/>truncate, retry the rest]
    X --> L
    V -- valid prefix or full --> W[switchTo under chain_sel_lock:<br/>cdbChain, forker commit, tentative header,<br/>followers switchFork in one PublishTxn]
    W --> R[processed = SuccesfullyAddedBlock new tip]
    S --> R
    A1 --> R
    B1 --> R
    C1 --> R
```

Each block runs to the end under the LedgerDB's L0 `chain_sel_lock`, as Haskell's single
`addBlockRunner` thread does. `switchTo` stages the forker commit and the chain, tentative-header
and follower updates in one LedgerDB `PublishTxn`, so a reader never sees the chain and the
ledger tip disagree, and only followers whose read pointer is on the old suffix are rolled back
(finding CDB-14). `initialChainSelection` anchors at the ImmutableDB's `getTipAnchor`, so an empty
VolatileDB gives the empty chain at the immutable tip, not Origin (STOR-IV-8).

Checked two ways. The replay of Haskell's own ChainDB q-s-m traces
(`tests/conformance/storage/chaindb_sm_replay.py`, `ChainSelReplay`) now runs every `AddBlock`
through the ported `add_block_async`, `chain_sel_sync` and `initial_chain_selection` instead of
moving `cdbChain` to the model's choice, and after every command compares the full selected chain
with Haskell's. Over the 882 cases every answer equals Haskell's: 14,159 `AddBlock`, 1,290
`GetCurrentChain`, 1,246 `GetTipBlock`, 1,243 `GetIsValid`, 1,237 `GetTipPoint` and 725
`WipeVolatileDB`, plus the 4,220 chain comparisons and all follower and iterator answers
(`tests/conformance/storage/test_chaindb_chainsel_traces.py`). A reversed hash tie-break fails 257
cases, and dropping the Peras certificate rule fails 485. The unit tests
(`packages/vibe-cardano/tests/storage/chain_db/test_chain_sel.py`) cover each branch the traces
cannot isolate: the `olderThanImmTip` EBB case, the known-invalid short-circuit, the three
punishment cases of `validateCandidate` (`BlockItself`, `BlockPrefix`, none for an EBB's
successor), the re-checks of `chainSelectionForBlock`, the tentative-header trap and
`OutdatedTentativeHeader`, the queue's starvation edges and flush, and Haskell's
`followerSwitchesToNewChain` and issue 4183 with vibe's chain selection choosing the chain. With
the invalid-block map, `olderThanImmTip` or the EBB envelope check removed, the unit tests fail.
The legacy `tests/unit/test_chaindb_out_of_order.py` and
`packages/vibe-cardano/tests/storage/test_chaindb_gaps2.py` stay: they test the legacy
`storage/chaindb.py`, which runs the node until 6.9.

### ChainSel's Cardano instances (6.6b)

m7.6.6b gives the generic ChainSel the Haskell node's Cardano chain order, select view and
diffusion-pipelining criterion over typed `HardForkHeader`s. One factory,
`cardano_chain_sel_config(top_level_config)` in `consensus/hardfork/cardano/chain_sel.py`,
builds the `ChainSelConfig` that 6.7b's `openDBInternal` passes to the ChainDB; 7.7.12's
`mkAddFetchedBlock` and `PraosChainComparison` take its select view and pipelining dictionary
too. It is a library port: the node runs the legacy `storage/chaindb.py` (with the interim
`select_view_bridge.py`) until the 6.9 cutover.

| Haskell (ouroboros-consensus 5.5.0.0) | vibe |
|---|---|
| `HardFork.Combinator.Protocol.ChainSel`: `AcrossEraTiebreaker`, `AcrossEraMode`, `OneEraReasonForSwitch`, `acrossEras`, `acrossEraSelection` | `consensus/hardfork/combinator/protocol_chain_sel.py` |
| `HardFork.Combinator.Protocol`: `HardForkTiebreakerView` with its `Ord` and `ChainOrder`, `tiebreakerView`, `projectChainOrderConfig` | `protocol_chain_sel.py` (placement gap entry in `docs/specs/gaps/storage.md`) |
| `HardFork.Combinator.Node.DiffusionPipelining` | `consensus/hardfork/combinator/diffusion_pipelining.py` |
| `Shelley.Node.DiffusionPipelining`: `HotIdentity`, `ShelleyTentativeHeaderState`, `ShelleyTentativeHeaderView` and the instance | `consensus/shelley/diffusion_pipelining.py` |
| `Protocol.PBFT`: `PBftTiebreakerView`, `mkPBftTiebreakerView`, its `Ord`, `SimpleChainOrder` | `consensus/protocol/pbft.py` |
| `Shelley.Protocol.TPraos`: `pHeaderIssuer`, `pHeaderIssueNo`, `pTieBreakVRFValue` (the leader VRF) | `consensus/shelley/block.py` (`tiebreaker_view`, `select_view` take both headers) |
| `Cardano.CanHardFork`: `hardForkChainSel`; `HardFork.Combinator.Block`: `getHeader`, `headerIsEBB`; Byron's `SelectViewDiffusionPipelining` | `consensus/hardfork/cardano/chain_sel.py` |

The across-era rule is the subtle part. Two equally long chains in different Shelley-based eras
use the later era's chain-order config, and the reason is tagged with the later era. Byron and a
Shelley-based era have no tiebreaker between them.

```mermaid
flowchart TD
    S[preferCandidate on two HFC select views] --> L{block numbers differ?}
    L -- yes --> LO[the longer wins: Longer]
    L -- no --> E{same era?}
    E -- yes --> EO[the era's own ChainOrder with its config<br/>reason tagged with that era]
    E -- no --> B{one of them Byron?}
    B -- yes --> BO[NoTiebreakerAcrossEras:<br/>EQ, ShouldNotSwitch EQ]
    B -- no --> SO[SameTiebreakerAcrossEras:<br/>comparePraos with the LATER era's flavor<br/>on ours, cand; reason tagged with the later era]
```

The Shelley pipelining state keeps the block number of the last trap header and the hot
identities (cold key hash and opcert issue number) that sent traps at it. The HFC wraps it per
era and starts over from the era's initial state when the view's era is later; a view from an
earlier era is never pipelined.

```mermaid
stateDiagram-v2
    [*] --> Origin: initialTentativeHeaderState (Origin, empty set)
    Origin --> Trap: any header (GT): (bno, {id})
    Trap --> Trap: same bno, new id (EQ): insert id
    Trap --> Refused: same bno, known id (EQ) or lower bno (LT)
    Trap --> Trap: higher bno (GT): reset to (bno', {id})
    Refused --> Trap: state unchanged, the header is not pipelined
```

Verification:

| Check | Evidence | Test |
|---|---|---|
| Same-era chain order: `preferCandidate` and `compare` on every exported case, each era with its Haskell flavor | Haskell-written vectors (pinned `consensus-traces:11.2.4`) | `tests/conformance/consensus/test_hfc_chain_order_vectors.py` |
| Across eras: the later era's config and reason tag, both argument orders, all 15 Shelley-based pairs | the same vectors | same |
| Byron against Shelley: `EQ` / `ShouldNotSwitch EQ`; Byron's `SimpleChainOrder` | ChainSel.hs:144-149, PBFT.hs:144-170 | same |
| The Shelley criterion's five branches; `tentativeHeaderView` of a Conway and an Alonzo (TPraos) header; the TPraos tiebreak is the leader VRF | SDP:84-111, TPraos.hs:127-139, Haskell-written headers | `packages/vibe-cardano/tests/consensus/test_shelley_diffusion_pipelining.py` |
| `prop_cardanoDiffusionPipeliningSubsequenceConsistency`, fixed seed | the Haskell generator, transcribed | same |
| HFC pipelining: same era, later era from its initial state, earlier era refused | HDP:61-123 | `packages/vibe-cardano/tests/consensus/test_hfc_diffusion_pipelining.py` |
| ChainSel adopts 148 preview blocks and ends in the `PraosState` an 11.2.4 node wrote at slot 89771093 | preview fixtures | `packages/vibe-cardano/tests/storage/chain_db/test_chain_sel_cardano.py` |
| CDB-02: a header claiming `tip + 1000` is tried, pipelined, rejected with `UnexpectedBlockNo`, kept as a trap, punished `BlockItself`; the real next header is adopted and not pipelined | HeaderValidation.hs:368-397, CS:1216-1226, CS:1331-1340 | same |
| CDB-M1 / STOR-IV-M1: a `HigherOCert` sibling, and a lower-VRF sibling 3 slots apart, are switched to and selected again after a restart | CS:115-266 | same |
| CDB-11: a re-added block is `IgnoreBlockAlreadyInVolatileDB`, with no `validateFork` | CS:435-437 | same |

Two Haskell behaviours the tests pin, both easy to get wrong. First, a block that turned out
invalid is in the VolatileDB already (it is stored before it is validated), so adding it again is
`IgnoreBlockAlreadyInVolatileDB`, not `IgnoreInvalidBlock`. That arm fires only once the
VolatileDB no longer holds the block. Second, a restart can change the tip. Six slots apart,
Conway's `RestrictedVRFTiebreaker 5` does not switch to a lower-VRF sibling, so the node stays on
`A`. But `initialChainSelection` sorts its candidates by the total `Ord`, which is the
unrestricted order, and takes the first valid one, so after a restart Haskell selects the
lower-VRF `B`. vibe does the same.

Each mutant was run once and was killed: an HFC that accepts an earlier-era view, a Shelley `EQ`
branch that ignores the identity set, a `GT` branch that keeps the old identities, the earlier
era's config across eras, the reason tagged with the earlier era, the across-era arguments
flipped, a Byron/Shelley pair given the shared tiebreaker, the TPraos tiebreak on the nonce VRF,
a select view without a tiebreaker, and a ChainSel that adopts without `validateCandidate`. The
earlier-era and identity-set mutants are killed by the transcribed unit tests: the
subsequence-consistency property cannot kill a more permissive criterion.

Deferred to 6.9 (or 7.7.12): the 0.11 block differential (forks deeper than 1, duplicate and
invalid blocks), the live CDB-M1 kill-cycle restart on a VRF-tie fork against the Haskell
node's tip, `TentativeChain` followers pipelining to a Haskell peer, and the per-peer
pipelining punishment in block fetch. Byron headers stay DEFER-LOW (gap entry in
`docs/specs/gaps/consensus.md`). The Cardano `InspectLedger` (protocol-update and era
warnings) is trace-only and keeps ChainSel's default of no events.

### ChainDB environment, copy, GC and queries (6.7a, VNODE-702)

Module 6.7 is split in two. M7.6.7a is the half of the ChainDB that needs no chain
selection; 6.7b (`openDBInternal`, the `ChainDB` record, the rest of `launchBgTasks`, the
snapshot runner) waits for ChainSel (6.6) and the LedgerDB's Cardano snapshot codec and
snapshot policy (6.4c; `initialize` and `openDBInternal` are 6.4b's).

* `chain_db/types.py`: `ChainDbEnv` (`Impl.Types.ChainDbEnv`), `InternalChain` with
  `checkInternalChain`, `InvalidBlocks` / `InvalidBlockInfo`, and the
  `TraceCopyToImmutableDBEvent` and `TraceGCEvent` constructors. The followers'
  `FollowerEnv` and the iterators' `IteratorEnv` are views of it: they share its lock, its
  ImmutableDB and VolatileDB handles, and the one copy of `cdbChain`.
* `chain_db/background.py`: `copyToImmutableDB`, `copyToImmutableDBRunner` with the
  `LedgerDbTasksTrigger`, `garbageCollectBlocks`, and the whole GC schedule (`newGcSchedule`,
  `scheduleGC`, `computeTimeForGC`, `roundUpToInterval`, `gcScheduleRunner`,
  `dumpGcSchedule`). The two runners start as ResourceRegistry linked threads under Haskell's
  labels (`launch_copy_and_gc_tasks`, the two lines of `launchBgTasks` they need).
* The node does not run these yet. Its legacy stand-ins, the block processors and the
  ledger snapshot loop, are linked tasks of the node's registry as of M7.2.8b (VNODE-711),
  under the `ChainDB.addBlockRunner` and `ChainDB.snapshotRunner` labels, and a storage
  failure in them, in the inline copy to the ImmutableDB or in the forge loop's store ends
  the node with exit status 1 ([gap entry](../../specs/gaps/storage.md#storage-the-legacy-block-processor-catches-every-non-storage-exception)).
* `chain_db/query.py`: `getCurrentChain(WithTime)`, `getTipBlock`, `getTipHeader`,
  `getTipPoint`, `getBlockComponent`, `getIsFetched`, `getIsInvalidBlock`, `getMaxSlotNo`, the
  LedgerDB queries and read-only forkers, `getStatistics`, `getAnyKnownBlock(Component)` and
  `mustExist`.
* `chain_db/args.py`: `ChainDbSpecificArgs` with Haskell's defaults (`gcDelay` 60 s,
  `gcInterval` 10 s, 10 blocks to add), `defaultArgs`, `ensureValidateAll`,
  `completeChainDbArgs` with the `immutable`, `volatile`, `ledger` and `gsm` mount points.

The copy follows `cdbChain`, not block numbers: the blocks copied are the oldest headers of
the selected chain beyond its newest `k`, read from the VolatileDB by hash, so a fork's block
at the same height never reaches the ImmutableDB (findings STOR-IV-1, CDB-04, RUN-8). The
chain is anchored at the ImmutableDB's own tip (`getTipAnchor`, with its block number), never
at a header-less entry (STOR-IV-M4, CDB-18).

```mermaid
sequenceDiagram
    participant CS as ChainSel (6.6)
    participant Chain as cdbChain
    participant Copy as copyToImmutableDBRunner
    participant Imm as ImmutableDB
    participant Vol as VolatileDB
    participant Gc as gcScheduleRunner
    CS->>Chain: write the new selection
    Copy->>Chain: wait until length > k
    Copy->>Vol: GetVerifiedBlock (by hash) for each old header
    Copy->>Imm: appendBlock
    Copy->>Chain: removeFromChain (re-anchor at the ImmutableDB tip)
    Copy->>Gc: scheduleGC slot at now + gcDelay, rounded up to gcInterval
    Gc->>Gc: sleep until the scheduled time
    Gc->>Vol: garbageCollect slot (files whose blocks are all older)
```

Verification:

| Test | What it checks |
|---|---|
| `packages/vibe-cardano/tests/storage/chain_db/test_gc_schedule.py` | Haskell's own `GcSchedule` test: 100 `TestSetup` cases (49,500 blocks) run through Haskell's real `scheduleGC` / `gcScheduleRunner` in io-sim (vectors from the `storage-traces` image at the `11.2.4-m767a` tag) give the same queue after every block and the same GCs at the same picosecond times when vibe's schedule runs on a simulated clock; `prop_queueLength`, `prop_overlap` and `prop_unnecessaryOverlap` transcribed and checked on vibe's run; the `roundUpToInterval` doctest and the 8:43 batching example of `Background.hs` |
| `packages/vibe-cardano/tests/storage/chain_db/test_query.py` | every branch of the copy, the GC and the queries over the real ImmutableDB and VolatileDB, a slot battle where only the selected fork is copied, and the runners as linked threads |
| `tests/conformance/storage/test_chaindb_background_traces.py` | the 853 pass-3 q-s-m cases with copies or queries, replayed with vibe's copy and GC (`tests/conformance/storage/chaindb_sm_background.py`): the ImmutableDB equals the model's after every `PersistBlks`, the six queries equal the model's answers, `cdbChain` stays anchored at the ImmutableDB tip, and no selected block is collected; 286 copied blocks had a competing block at the same height in the VolatileDB |

The running node still copies blocks with the legacy `ChainDB._maybe_advance_immutable`;
the cutover is 6.9.
