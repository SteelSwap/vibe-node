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
  (`getPerasWeightSnapshot` … `getTimeResolutionContextHandle`) are
  NEW capabilities (plan §7.2). The LoE type and `GetLoEFragment` came with
  6.10 ([below](#limit-on-eagerness-in-chainsel-610-vnode-789)). `rollback_exceeds_suffix` drops Haskell's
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
| 6.4 snapshots and replay | `LedgerDB.Snapshots`, `LedgerDB.API.initialize`, `LedgerDB` (`openDB`), the snapshot parts of `V2`, `V2.InMemory`, `V2.Backend` | `ledger_db/snapshots.py` (6.4a), `ledger_db/api.py` `initialize`, `ledger_db/open_db.py`, `ledger_db/v2/{impl,in_memory,backend}.py` (6.4b), `consensus/ledger/snapshot.py` `cardano_snapshot_codec` and `consensus/shelley/snapshot_codec.py` `read_tables_with_hint` / `encode_tables_with_hint` (6.4c), `ledger_db/snapshot_policy.py` and `v2/impl.py` `try_take_snapshot` (6.4d) |
| 6.5 follower and iterator | `ChainDB.Impl.{Follower,Iterator}` | `chain_db/follower.py`, `chain_db/follower_impl.py`, `chain_db/iterator.py`, `chain_db/iterator_impl.py` |
| 6.6 ChainSel | `ChainDB.Impl.ChainSel`, its parts of `.Types`, `.BlockCache`, `Block.SupportsDiffusionPipelining` | `chain_db/chain_sel.py`, `chain_db/chain_sel_types.py`, `chain_db/block_cache.py`, `consensus/block/supports_diffusion_pipelining.py` (6.6a, generic; not wired into the node) |
| 6.7 open, background, query | `ChainDB.Impl`, `.Impl.Types`, `.Background`, `.Query`, `.Args` | `chain_db/types.py`, `args.py`, `background.py`, `query.py` (6.7a); `chain_db/impl.py` (6.7b) |
| 6.9 cutover | `Node.openChainDB`, `ChainDB.Impl.openDB`; the disk codec of `HardForkBlock` (`Cardano/Node.hs:159-248`, `HardFork/Combinator/Serialisation/SerialiseDisk.hs:33-91`); `mkForDiffusionPipelining` | manifest and gates landed (6.9a; the manifest's lists are inline in `chain_db/test_c2_cutover_manifest.py` since 6.9d); the VolatileDB codec of the ported ChainDB's block, `volatile_db/hard_fork_codec.py`, and the acceptance sink over the ported ChainSel, `vibe.tools.conformance.blockdiff.ChainSelSink` (6.9b, neither wired into the node); the open path `node/chain_db_open.py`, the ImmutableDB codec `HardForkImmutableCodec`, `cdbChain` as a `vibe.core.stm` TVar and `chain_db/invalid_block_punishment.py` (6.9c, library; the sink runs on it); ~~cutover pending~~ cutover done (6.9d): the running node uses the new ChainDB and the legacy `storage/{chaindb,ledger,ledger_seq,chain_follower}.py` are deleted |

Until 6.9 the running node still uses the legacy `vibe.cardano.storage.chaindb`
and `vibe.cardano.storage.ledger`; the contracts and the V2 core change no
runtime behaviour.

The block differential (m7.0.11a, "Block differential" in
[the testing guide](../../reference/testing.md#block-differential-m7011a))
measures the legacy ChainDB against Haskell's verdicts on a db-synthesizer
chain: it reaches Haskell's tip after every valid block and ignores a
duplicate as Haskell does, but adopts each block whose KES signature Haskell
rejects (`InvalidKesSignatureOCERT`), because it validates nothing
(EVID-MISS-1). That test is a strict xfail owned by the 6.9 cutover; the
same harness's chain sink is the acceptance check for 6.6 and 6.9. Since 6.9b a
second chain sink runs that harness on the ported ChainSel, which rejects every
one of those blocks with Haskell's constructor path (see 6.9b below).

The chain-selection differential (m7.0.11 part b, "Chain-selection
differential" in
[the testing guide](../../reference/testing.md#chain-selection-differential-m7011-part-b))
puts 380 block sequences over seven forks of one 11.2.4 chain to a real
Haskell ChainDB (the ledger oracle's ChainDB sessions) and to the legacy
ChainDB, and compares the tip after every block. The legacy ChainDB agrees on
every valid sequence: a longer fork, a shorter one, a fork deeper than `k`,
equal-length ties (both orders), duplicates and all forks interleaved. It
disagrees when a block arrives before its predecessor (it selects the
disconnected block; Haskell waits: CDB-08) and on every sequence with an
invalid block on the better fork (it adopts the block; Haskell's
`validateCandidate` rejects it and its invalid set then ignores a genuine
block of the same hash: CDB-01, CDB-11). Those kinds are strict xfails owned
by the 6.9 cutover, so they are the acceptance check for 6.2, 6.6 and 6.9 on
the Cardano block type.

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
| `tests/storage/ledger_db_snapshots/test_cardano_codec.py` | the Cardano `SnapshotCodec` (6.4c): db-analyser 11.2.4's ten snapshots load and are rewritten byte for byte; ledger-level damage L1-L10 fails where `loadSnapshot` fails (confirmed by the ledger oracle) |
| `tests/storage/ledger_db_v2/test_open_in_place.py` | `ChainDB.Impl.openDBInternal`'s `LedgerDB.openDB` call on the db-synthesizer 11.2.4 devnet database (6.4c): the snapshot Haskell would pick, the delete and keep rules on Cardano snapshots, and the replay to the header state Haskell wrote at the tip; the `ConfiguredSnapshotPolicy` traced at the open (6.4d) |
| `tests/storage/ledger_db_v2/test_snapshot_policy.py` | the snapshot policy (6.4d): `SnapshotPolicySanityCheck`'s eight properties as fixed cases, `defaultSnapshotPolicy`'s selector and rate limit, `snapshotPolicyMismatches`, the `SnapshotRequestQueue`, and `tryTakeSnapshot` driven as the ChainDB's watcher drives it, against the `expectedSnapshots` model of Haskell's `ChainDB.LedgerSnapshots` test |
| `tests/storage/ledger_db_snapshots/test_sqlite_restore.py` | the sqlite store restore (6.4e): db-analyser 11.2.4's ten snapshots restore into the ledger store with the in-memory restore's table and state and are written back byte for byte; the damage cases (container, L1-L12, `Origin`, a checksum mismatch after the last row) answer as `loadSnapshot` and leave the store unchanged; a 60,000-entry table restores without the UTxO `dict` |

`try_take_snapshot`, the snapshot policy and the request queue are module 6.4d (below), the
sqlite (store) restore 6.4e (below);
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

The preview replays use the test fake `EnvelopeOnlyEraLedger`
(`vibe.cardano.testing.fakes.era_ledger`: no ledger rules; the golden ledger state the
replays start from has no UTxO for real rules to run on) and reapply the blocks as ChainSel's previously-applied set makes Haskell
do; a first application is rejected by the golden ledger state's protocol parameters
(`maxBlockHeaderSize` 0), which is itself the Haskell order (ledger, then header). Still to
do: the k = 2160 RSS gate in the C2 soak, the live LocalStateQuery switch to read-only forkers
(M7.8.12b) and the ChainSel use of `ValidateExceededRollBack` on the live path (6.9, which
deletes the legacy `chaindb.py` rollback path). The replay of UTxO-bearing preview blocks
with the era ledgers is done by M7.4.25: from a db-analyser 11.2.4 preview snapshot, 1,211
Conway blocks (543 with Plutus scripts) through `ExtLedgerApplyBlock` end in db-analyser's
`state` and `tables` files byte for byte, in both modes
(`tests/conformance/differential/block/test_preview_replay.py`, ledger record M7.4.25).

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
snapshots until 6.9.

Module 6.4 part c (m7.6.4c) adds the Cardano `SnapshotCodec`,
`consensus/ledger/snapshot.py` `cardano_snapshot_codec()`: 3.14a's typed `ExtLedgerState`
disk codec and the Cardano tables codec, split into the map-only `read_tables_with_hint` /
`encode_tables_with_hint` that the LedgerDB's `valuesMK*` wraps
(`consensus/shelley/snapshot_codec.py`). The ten db-analyser 11.2.4 snapshots in the repo
load and are rewritten byte for byte; ledger-level damage fails where Haskell's
`loadSnapshot` fails (the pinned ledger oracle agrees on all ten cases and on the 72
container cases run with this codec); and the db-synthesizer devnet database opens in
place through `open_db`, picks Haskell's snapshot and replays the ImmutableDB to the
header state Haskell wrote at the tip; see
[Ledger Database](../../specs/storage/ledgerdb.md#vibe-node-the-cardano-snapshot-codec-and-opening-a-haskell-database-in-place-m764c).
This closes CDB-16 and RUN-3 in library form and EVID-13, and adds Cardano-block evidence
to CDB-07, RUN-10 and RUN-11. Left after it: 6.4d (below) and 6.4e (the sqlite store
restore).

Module 6.4 part d (m7.6.4d, VNODE-730) ports the snapshot policy and the request queue,
`ledger_db/snapshot_policy.py`: `SnapshotPolicyArgs` with `mithrilSnapshotPolicyArgs` as
the default (interval `40 k` slots from offset 0, rate limit 10 minutes, delay 5 minutes
to 6 hours, keep 2), `defaultSnapshotPolicy` and its selector, `SnapshotPolicyInfo` and
`snapshotPolicyMismatches`, `sanityCheckSnapshotPolicyArgs` with the `SanityCheckIssue`
texts, and the one-slot `SnapshotRequestQueue` (`tryEnqueueSnapshotRequest`,
`withSnapshotRequest`, `tryWithSnapshotRequest`) on `vibe.core.stm`
(Snapshots.hs:515-1076). `LedgerDbArgs.lgr_snapshot_policy_args` is typed and defaults to
`defaultSnapshotPolicyArgs`, as Haskell's `defaultArgs`; the node configuration's resolved
policy dict converts with `snapshot_policy_args_from_config`. In `v2/impl.py`,
`mkLedgerDb` builds the policy, traces `ConfiguredSnapshotPolicy` with the slot length of
the tip's era (from the `hardForkSummary`) and creates the queue, and `try_take_snapshot`
is `implTryTakeSnapshot` (V2.hs:357-441): under the L1 read lock it drops the volatile
suffix, gives the selector the distinct immutable tip slots and the time since the last
completed request, duplicates the handle of the newest state at or before each chosen
slot and enqueues the request; the server's `write_snapshots` takes the snapshots, closes
the handles, records the time, trims and traces `SnapshotRequestCompleted`. Nothing serves
the queue yet: `Background.snapshotRunner` (the random delay, `SnapshotRequestDelayed`) is
6.7c, and the node still runs the legacy snapshot loop until 6.9. Checked against
Haskell's own tests: the `SnapshotPolicySanityCheck` properties as fixed cases, and
`ChainDB.LedgerSnapshots`'s `expectedSnapshots` model, which the snapshots
`tryTakeSnapshot` requests equal without a rate limit and are a subset of with one, on
fixed chains and policies.

Module 6.4 part e (m7.6.4e, VNODE-730) restores a Haskell snapshot into the node's
ledger store, `v2/sqlite_snapshot.py`. `restore_snapshot_into_store` is the in-memory
`loadSnapshot` (V2/InMemory.hs:227-275) with the store as the target: the same checks in
the same order (`ReadSnapshotIsLegacy`, the `meta` errors, `MetadataBackendMismatch`, the
`state` file's `ReadSnapshotFailed`, `InitFailureGenesis`, the `tables` file's
`ReadSnapshotFailed`, `ReadSnapshotDataCorruption`) inside one `StateStore.loading(body,
fresh=True)`. The `state` is decoded with the store, so its large `NewEpochState` maps
stream into the staging file; the `tables` file streams into the `utxo` table entry by
entry (`stream_tables_with_hint`, the Cardano `decodeTablesWithHint` with its arms,
version gates and messages), in `_LOAD_BATCH` batches with `toTxInBytes`/`toTxOutBytes`,
as `yieldInMemoryS` feeds `sinkLsmS` (InMemory.hs:349-413, LSM.hs:831-876); the CRC runs
as the decoder advances; and the backend's `utxo_schema`, `rows:utxo` and the label
`GenLabel(slot, hash, gen_no)` are written into the same file. Only if every check passes
is the staging file renamed over the store, and the `SqliteTableBackend` is opened after
the swap. `sqlite_take_snapshot` writes a store version back as an in-memory snapshot: the
`tables` file from the backend's key-ordered batches in pieces
(`encode_tables_with_hint_chunks`, `implTakeHandleSnapshot`'s bytes, written as
`sinkInMemoryS` writes them).

```mermaid
flowchart TD
    M["meta: legacy, read, backend"] -->|fails| F1["SnapshotFailure (store untouched)"]
    M --> L["StateStore.loading(fresh=True): staging file"]
    L --> S["state: decode with the store<br/>(maps stream in)"]
    S -->|ReadFailed / TrailingBytes| X["discard staging"]
    S -->|Origin| X
    S --> T["tables: entry by entry<br/>into utxo, running CRC"]
    T -->|ReadFailed / TrailingBytes| X
    T --> C{"crcOfConcat = meta?"}
    C -->|no| X
    C -->|yes| W["rows:utxo, utxo_schema, label"] --> R["rename over the store;<br/>open SqliteTableBackend"]
    X --> F2["the same SnapshotFailure as load_snapshot"]
```

Checked against Haskell's own files: the ten db-analyser 11.2.4 snapshots restore to the
in-memory restore's table (every key and value, read back through the backend and
`fromTxOutBytes`), a state that encodes as the in-memory one, and the label of the
snapshot's point, and `sqlite_take_snapshot` with suffix `db-analyser` writes the three
files db-analyser wrote. Every damaged snapshot (L1-L12, a flipped key and an off-by-one
checksum found after the last row, truncated or trailing `state` and `tables` bytes, an
empty `tables`, `meta` failures, a legacy file, `Origin`, a missing `tables` file's
`FsError`) answers exactly what `load_snapshot` answers and leaves the label, the UTxO
rows and the account rows as they were. Damage inside the Conway gov state answers the
same from both restores too since M7.4.3b: `load_snapshot` decodes the gov state in place
into a typed `ConwayGovState`, and with a store the `state` decoder decodes every field
with the same typed decoders and streams the pulser's `psDRepState` into the store, as
Haskell's `decShareCBOR` decodes the whole `ConwayGovState`. So each of the four set tags
there (three `drepDelegs`, the `RatifyState`'s `rsExpired`) tagged 259 (well-formed
CBOR) is `ReadSnapshotFailed` from both, with Haskell's `allowTag 258` text and file
offset (`test_a_bad_set_tag_in_the_gov_state_fails_both_restores`); the EPOCH-10
strict-xfail divergence of the in-memory load is deleted. A seeded 1500-flip fuzz of the
gov state gives both restores the same answer, text and offset in every case. The store backend's `openStateRefFromSnapshot` and
`snapshotManager` came with the layered table handle in M7.6.9d step 3 (the section
"the servers, the serve thread and the sqlite store backend" below), so `initialize`
restores into the store when the sqlite backend is selected
([storage gap](../../specs/gaps/storage.md#storage-ledgerdb-the-sqlite-store-backend-restores-a-snapshot-into-the-store-on-every-open)).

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

Left out, as the plan says: Peras weights (empty) and `ChainSelAddPerasCert`. The Limit on
Eagerness, `chainSelAsync` and `ChainSelReprocessLoEBlocks` came with 6.10
([below](#limit-on-eagerness-in-chainsel-610-vnode-789)). Not wired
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
(`tests/conformance/storage/chaindb_sm_replay.py`; `ChainSelReplay` in 6.6a, the record-driven
`ChainDbReplay` since 6.7b) runs every `AddBlock` through the ported `add_block_async`,
`chain_sel_sync` and `initial_chain_selection` instead of moving `cdbChain` to the model's choice,
and after every command compares the full selected chain with Haskell's. Over the 882 cases every answer equals Haskell's: 14,159 `AddBlock`, 1,290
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

### Limit on Eagerness in ChainSel (6.10, VNODE-789)

The Limit on Eagerness (LoE) is the ChainDB half of Ouroboros Genesis: chain selection never
selects more than `k` blocks past the fragment every peer agrees on. The whole design (GSM, GDD,
LoP, CSJ, Devoted BlockFetch) is in [Genesis mode](../genesis-mode.md); this module is its
"LoE in ChainSel" row. It is a library change only. Nothing in the running node sets an LoE
(the default stays `LoEDisabled`, as in Haskell's `defaultArgs`, Args.hs:136), so the node
behaves as before; M7.3.19d wires the GSM-driven action in.

| Haskell (ouroboros-consensus at the pin) | vibe |
|---|---|
| `data LoE a = LoEDisabled \| LoEEnabled !a`, `GetLoEFragment` (API.hs:1141-1152) | `chain_db/api.py`: `LoEDisabled`, `LoEEnabled`, `LoE`, `LOE_DISABLED`, `GetLoEFragment` (they replace the old `"LoEDisabled"` string) |
| `cdbsLoE` (Args.hs:91-93, :136), `cdbLoE` (Types.hs:374) | `ChainDbSpecificArgs.loe`, `ChainDbEnv.loe` (`cdb_loe`) |
| `sanitizeLoEFrag`, `trimToLoE` (ChainSel.hs:795-850) | `chain_sel.sanitize_loe_frag`, `chain_sel.trim_to_loe` (same `error` texts, as `RuntimeError`) |
| `constructPreferableCandidates` (ChainSel.hs:707-782) | reads the LoE once per call, traces `ChainSelectionLoEDebug` (the fragment's `hwtHeader`s), trims every diff **before** the preference filter |
| `initialChainSelection` k-cap (ChainSel.hs:199-210; Impl.hs:219-230) | `initial_chain_selection(..., loe)`: `maximal_candidates(succs_of, k)` when enabled; `open_db` reads the LoE once and passes `void` of it |
| `ChainSelReprocessLoEBlocks`, `addReprocessLoEBlocks`, `getChainSelMessage`, `closeChainSelQueue`, `processedChainSelMessage` (Types.hs:610-774) | `chain_sel_types.py`: the message, a queue write with no point, no starvation end for it, the promise filled on close |
| the reprocess arm of `chainSelSync` (ChainSel.hs:377-418) | `chain_sel._reprocess_loe_blocks`: every successor of the anchor and of the selection not on it, in Haskell's order, through one `chainSelection` with no punishment |
| `triggerChainSelectionAsync`, `chainSelAsync` (ChainSel.hs:333-337; Impl.hs:296) | `chain_sel.trigger_chain_selection_async`; `ChainDbRecord.chain_sel_async` (it raised `NotImplementedError` before) |
| `addBlockRunner` (Background.hs:682-720) | traces `PoppedReprocessLoEBlocksFromQueue`; on an exception fills the reprocess promise |

```mermaid
flowchart LR
    D[diffs from the paths] --> T[trimToLoE each diff<br/>k past the LoE tip,<br/>or the shared prefix]
    L[cdbLoE, read once] --> S[sanitizeLoEFrag<br/>against the selection's anchor] --> T
    S --> DBG[trace ChainSelectionLoEDebug]
    T --> P[preferAnchoredCandidate filter] --> C[chainSelection]
    R[ChainSelReprocessLoEBlocks<br/>no point, no starvation end] --> RP[every successor not selected] --> T
```

Checked by the unit tests in
`packages/vibe-cardano/tests/storage/chain_db/test_chain_sel_loe.py`, each citing the Haskell
lines it follows: the type and defaults, both `sanitizeLoEFrag` cases, `trimToLoE`'s branches
and preconditions, the k-ahead stop under `Empty AnchorGenesis`, the trace stripping
`HeaderWithTime`, the trim before preference, the reprocess (postponed blocks adopted, one
`chainSelection` for every candidate, `loePoints` order, FIFO, no starvation end, the promise on
close and on a runner exception), the k-cap of the initial selection and of a reopen, and
`chain_sel_async` through the record. A 40-seed property test compares `trim_to_loe` with a port
of the Haskell ChainDB model's `trimToLoE` (`storage-test/.../ChainDB/Model.hs:599-640`), used as
a specification, not as Haskell output. Mutations (`take_oldest(k+1)`, no trim, no initial cap,
reversed successor order) each fail tests.

**The Haskell answers are frozen, and vibe agrees on every one.** `chainsel_diff` has the LoE
operations (`set_loe`, `add`, `restart`, `trigger_reprocess`), `build_loe_scenarios` (the 380
frozen scenarios × four LoE values: `Empty AnchorGenesis`, which `sanitizeLoEFrag` turns into
the immutable tip, the first half of the common prefix, the first leaf's prefix one block past
the fork point, and the common prefix), a
codec, `run_vibe_loe` and `blockdiff.ChainSelLoESink` (the node's `openChainDB` with `cdbsLoE`
set through `customiseArgs`). The ledger oracle's e8 source (M7.0.16c, VNODE-807 T3;
`infra/ledger-oracle/src/LedgerOracle/ChainDB.hs`) answers the same operations on a real
ChainDB: `chaindb_open` with `loe` opens with `openDBInternal args False`
(`Storage/ChainDB/Impl.hs:141-381` at ouroboros-consensus `88ae3dbc`) and a forked
`intAddBlockRunner`, its `cdbsLoE` (`Impl/Args.hs:91-93`) reading a TVar that
`chaindb_set_loe` writes; `chaindb_trigger_reprocess` is `triggerChainSelection`
(`API.hs:631-633`), waited for; `chaindb_restart` is `intCopyToImmutableDB`, close, an enabled
LoE reset to `LoEEnabled (Empty AnchorGenesis)`, and reopen with the same TVar, as the peer
simulator's `lifecycleStop`/`mkChainDb` (`PeerSimulator/NodeLifecycle.hs:135-185`, `:248-270`,
the reset at `:266-268`); `ChainSelLoESink.restart` resets its LoE the same way. Every answer of such a session carries
its `ChainSelectionLoEDebug` events (`Impl/Types.hs:943-944`). The fragment's `HeaderWithTime`
slot times come from the Shelley-based eras' one slot length, which chain selection never reads
(see "LoE sessions" in `infra/ledger-oracle/README.md`).
`vibe.tools.oracle.chaindb_loe_vectors --freeze` records the 1,520 scenarios into
`tests/conformance/vectors/chaindb/loe-scenarios.jsonl` with Haskell-vs-Haskell controls in its
meta. e8 is pinned for amd64 only (there is no arm64 e8 pin), and the file was frozen with it
on 2026-12-30 (52,832 ops, 0 failed sessions, the controls holding).
`tests/conformance/differential/chainsel/test_chainsel_loe_differential.py` compares the tip,
the invalid set and the `ChainSelectionLoEDebug` events after every operation, for all four
LoE values, and vibe's sink gives Haskell's answer on every one; reading the file needs no
image. Its vibe-only tests (builder, codec, the sink on two linear forks) run too. Two behaviours the scenarios probably do not reach,
`sanitizeLoEFrag`'s fallback and an enabled LoE moving before a reprocess, are VNODE-812
(M7.0.16d).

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

Module 6.7 is split in three. M7.6.7a is the half of the ChainDB that needs no chain
selection; 6.7b (`openDBInternal`, the `ChainDB` and `Internal` records, `addBlockRunner` and
the rest of `launchBgTasks`, below) followed ChainSel (6.6); 6.7c (the snapshot runner and
`intTryTakeSnapshot`, below) serves the LedgerDB's snapshot queue that `tryTakeSnapshot` fills
(6.4d; `initialize` and `openDBInternal` are 6.4b's, the Cardano snapshot codec 6.4c's).

* `chain_db/types.py`: `ChainDbEnv` (`Impl.Types.ChainDbEnv`) and the
  `TraceCopyToImmutableDBEvent` and `TraceGCEvent` constructors. The followers'
  `FollowerEnv` and the iterators' `IteratorEnv` are views of it: they share its lock, its
  ImmutableDB and VolatileDB handles, and the one copy of `cdbChain`. Since 6.7b
  `InternalChain` with `checkInternalChain` and `InvalidBlocks` / `InvalidBlockInfo` are the
  ones in `chain_sel_types.py`, and `ChainDbEnv` is the only environment (it also satisfies
  ChainSel's `ChainSelDb`).
* `chain_db/background.py`: `copyToImmutableDB`, `copyToImmutableDBRunner` with the
  `LedgerDbTasksTrigger`, `garbageCollectBlocks`, and the whole GC schedule (`newGcSchedule`,
  `scheduleGC`, `computeTimeForGC`, `roundUpToInterval`, `gcScheduleRunner`,
  `dumpGcSchedule`). The runners start as ResourceRegistry linked threads under Haskell's
  labels (`launch_bg_tasks` since 6.7b).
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
| `packages/vibe-cardano/tests/storage/chain_db/test_query.py` | every branch of the copy, the GC and the queries over the real ImmutableDB and VolatileDB, and a slot battle where only the selected fork is copied (the runners as linked threads moved to `test_impl.py` in 6.7b) |
| `tests/conformance/storage/test_chaindb_background_traces.py` | the 853 pass-3 q-s-m cases with copies or queries, replayed with vibe's copy and GC (`tests/conformance/storage/chaindb_sm_background.py`): the ImmutableDB equals the model's after every `PersistBlks`, the six queries equal the model's answers, `cdbChain` stays anchored at the ImmutableDB tip, and no selected block is collected; 286 copied blocks had a competing block at the same height in the VolatileDB |

The running node still copies blocks with the legacy `ChainDB._maybe_advance_immutable`;
the cutover is 6.9.

### ChainDB open, records and runners (6.7b, VNODE-558)

`chain_db/impl.py` is `Ouroboros.Consensus.Storage.ChainDB.Impl`: `with_db`, `open_db` and
`open_db_internal` (`openDBInternal`, `Impl.hs:141-390`), `mk_ledger_db_get_volatile_suffix`,
`is_open`, `close_db` and `chunk_index_of_point`, and `ChainDbRecord`, the `API.ChainDB` record
over a `ChainDbHandle` whose every field goes through `getEnv`, so a closed ChainDB raises
`ClosedDBError` from all of them. `Internal` gives the tests `intCopyToImmutableDB`,
`intGarbageCollect` (the VolatileDB, `cdbInvalid` and the LedgerDB), `intAddBlockRunner` on its
own fuse and `intKillBgThreads`. `background.py` adds `addBlockRunner` (one `withFuse` round per
block: take the message masked, run `chainSelSync`, and on any failure fail the block's promises
and close the queue), `ledgerDbTaskWatcher` and `launch_bg_tasks`; `query.py` adds
`getIsValid`, `getChainSelStarvation`, `getHeaderStateHistory` and `waitForImmutableBlock`;
`consensus/util/fuse.py` ports `Fuse` and `withFuse`.

```mermaid
sequenceDiagram
    participant Open as open_db_internal
    participant Imm as ImmutableDB
    participant Vol as VolatileDB
    participant Ldb as LedgerDB
    participant CS as initialChainSelection
    participant Env as ChainDbEnv and record
    participant Bg as launch_bg_tasks
    Open->>Imm: openDB, getTip (OpenedImmutableDB tip, chunk)
    Open->>Vol: openDB, getMaxSlotNo (OpenedVolatileDB)
    Open->>Ldb: openDB: initialize, replay the ImmutableDB; volatile suffix = id
    Open->>CS: from the ImmutableDB tip over the VolatileDB
    CS-->>Open: the selected chain
    Open->>Env: cdbChain (with slot times), cdbInvalid, queue, fuse
    Open->>Ldb: setGetCurrentChain: suffix = anchorNewest (length getCurrentChain)
    Open->>Env: handle, ChainDB record, Internal; trace OpenedDB anchor, head
    Open->>Bg: addBlockRunner, ledgerDbTaskWatcher, (vibe: LedgerDB.storeMaintenance), GC schedule, copy runner, snapshot runner (6.7c)
    Open->>Env: allocate in cdbsRegistry (closing it runs closeDB)
```

`switchTo` now reads `cdbChain` inside the section that publishes it (under the `cdbChain`
lock), so a copy on its own thread lands wholly before or after a fork switch, as with Haskell's
one transaction (`ChainSel.hs:907-958`); before, the copied headers could be written back. The
LedgerDB's volatile suffix keeps every state while the ChainDB opens and the length of
`getCurrentChain` after, so a restart with more than `k` volatile blocks keeps their states and
the copy runner then moves the surplus to the ImmutableDB (STOR-IV-M4, CDB-18). The snapshot
runner and `intTryTakeSnapshot` are 6.7c's (next section); the node calls `open_db` only from 6.9.

Verification:

| Test | What it checks |
|---|---|
| `tests/conformance/storage/test_chaindb_chainsel_traces.py` | the 882 pass-3 q-s-m cases replayed as Haskell's q-s-m runs them (`StateMachine.hs:446-559`): `open_db_internal(args, False)` with `intAddBlockRunner` in a linked thread, every command through the record or `Internal` (`ChainDbReplay`). All answers equal Haskell's: 14,159 `AddBlock`, 1,290 `GetCurrentChain`, 1,246 `GetTipBlock`, 1,237 `GetTipPoint`, 1,243 `GetIsValid`, 1,240 `GetMaxSlotNo`, 1,011 `GetBlockComponent`, 349 `GetGCedBlockComponent`, 1,248 `PersistBlks` and 1,350 `PersistBlksThenGC` (vibe's ImmutableDB equals the model's after each), 770 `Close`, 725 `WipeVolatileDB`, 365 `UpdateLedgerSnapshots` on a closed ChainDB, all follower and iterator answers, and 4,220 selected-chain comparisons with `cdbChain` anchored at the ImmutableDB tip after every step; since 6.7c the 886 `UpdateLedgerSnapshots` on an open ChainDB are `intTryTakeSnapshot` and answer Haskell's `Unit` (none selects a snapshot: the default 80-slot interval is past every case's immutable tip, slot 47 at most). With `getIsValid` answering `True` for an invalid block 130 cases fail; with `getMaxSlotNo` ignoring the VolatileDB 345 fail |
| `packages/vibe-cardano/tests/storage/chain_db/test_impl.py` | the open trace order (`Impl.hs:165-231, 364-368`) and `ClosedDB`; `closeDB` idempotent, `ClosedDBError` from every record and `Internal` field, the registry closing the ChainDB, the LedgerDB closed when opening fails after it; `mkLedgerDbGetVolatileSuffix` (`id`, then `anchorNewest (length getCurrentChain)`) and a reopen over `k + 3` volatile blocks whose one copy moves 3; `getIsValid`'s three answers; `waitForImmutableBlock` (waits on `Origin` and an older tip, returns the next occupied slot, the `Impossible` error); `withFuse`, two runners on one fuse, a failing `chainSelSync` (the block's promises, `"Queue flushed"`, the blown fuse), a cancel while waiting; `launch_bg_tasks`' labels and kill order, the watcher's `tryTakeSnapshot` then `garbageCollect`, a runner's exception in the registry owner; the `switchTo` race, which fails without the fix (since 6.7c it waits until the copy has finished or met the `cdbChain` lock, not a 0.3 s window); `waitForImmutableBlock`'s `>=` at the tip's own slot (6.7c); the watcher over the real LedgerDB's `tryTakeSnapshot` |
| `packages/vibe-cardano/tests/storage/chain_db/test_chain_sel.py`, `test_chain_sel_cardano.py`, `test_query.py`, `tests/conformance/storage/test_chaindb_background_traces.py` | the 6.6 and 6.7a tests over the one `ChainDbEnv` (the 148-block preview run among them) |

### ChainDB snapshot runner and `intTryTakeSnapshot` (6.7c, VNODE-558)

`chain_db/background.py` adds `snapshotRunner` (Background.hs:347-400),
`mkRandomSnapshotDelay` (:422-435) and `tryServeSnapshotRequestNow` (:402-420), and
`launch_bg_tasks` forks `ChainDB.snapshotRunner` as the fifth linked thread of `cdbRegistry`
and cancels it last in `cdbKillBgThreads`, as `launchBgTasks` does (:96-143).
`Internal.int_try_take_snapshot` is `intTryTakeSnapshot` (Impl.hs:354-359): the LedgerDB's
`tryTakeSnapshot`, then the request served at once, without a copy or a delay.

The runner parks on the LedgerDB's `SnapshotRequestQueue` (`withSnapshotRequest`, M7.6.4d's
API, unchanged) and serves one request at a time: `copyToImmutableDB` first (the LedgerDB
assumes every snapshot is of an immutable block), then `cdbDelaySnapshots` (asked per
request), a whole-second delay drawn from `cdbSnapshotDelayRNG` in the queue's delay range,
`SnapshotRequestDelayed (requested at, delay, slots)` on the ChainDB tracer, `threadDelay`
through the ChainDB's `IOLike` (the one the GC schedule already takes), and the request's
`writeSnapshots`. The delay draw uses Python's `random.Random`
([gap entry](../../specs/gaps/storage.md#storage-chaindb-the-snapshot-delay-is-drawn-with-pythons-randomrandom-not-stdgen)).

```mermaid
sequenceDiagram
    participant Copy as copyToImmutableDBRunner
    participant W as ledgerDbTaskWatcher
    participant L as LedgerDB
    participant Q as SnapshotRequestQueue
    participant R as snapshotRunner (6.7c)
    Copy->>W: trigger: the new ImmutableDB tip slot
    W->>L: tryTakeSnapshot (select, duplicate, enqueue)
    W->>L: garbageCollect slot
    R->>Q: withSnapshotRequest (waits, then busy)
    R->>Copy: copyToImmutableDB (nothing left, usually)
    R->>R: cdbDelaySnapshots? draw a delay in the range
    R->>R: trace SnapshotRequestDelayed, threadDelay
    R->>L: writeSnapshots: take, close, record, trim, SnapshotRequestCompleted
    R->>Q: release (finally)
```

**`closeDB` with a request in flight.** `closeDB` runs `cdbKillBgThreads` before it closes
the three databases (Impl.hs:430-466). The kill ends with the snapshot thread's
`cancelThread`, which throws `AsyncCancelled` and waits (Background.hs:132-141); vibe's waits
at most 1 s, so a write stuck in a long C call past that can still be running while `closeDB`
closes the databases ([kernel gap](../../specs/gaps/block_production.md#kernel-cancelling-a-thread-waits-at-most-1-s)). A runner
waiting on the empty queue takes nothing. A runner inside the copy, the delay or the write
abandons its request: `writeSnapshots` does not run (or stops where the cancel lands, its
duplicated handles not closed, as in Haskell's `write`), and `withSnapshotRequest`'s
`finally` frees the queue (Snapshots.hs:1034-1042). Nothing drains the queue: a request
still pending stays pending, unserved.

**What the model test showed.** A slot can be requested twice. After the watcher's
`garbageCollect slot`, the newest state before `slot` stays as the anchor (`prune`'s
`splitAtMeasure`, V2/LedgerSeq.hs:285-290), so the next `tryTakeSnapshot` selects it again;
`takeSnapshot` then skips the snapshot already on disk (V2/InMemory.hs:203-210) and the
request completes without a `TookSnapshot`. Haskell does the same, and its test counts
`TookSnapshot`s, as ours does.

Verification:

| Test | What it checks against Haskell |
|---|---|
| `packages/vibe-cardano/tests/node/test_chain_db_open.py::test_the_watcher_queue_and_runner_take_haskells_model_snapshots` | `prop_ledgerSnapshots` (LedgerSnapshots.hs) on four fixed policies over the frozen 11.2.4 devnet chain: block 0 in the ImmutableDB, the LedgerDB from `0_db-analyser`, blocks 1 to 108 through chain selection, the five threads on a simulated clock. `checkTestOutcome`: the immutable tip, strictly increasing snapshots, `min (length actual) num` on disk, the rate limit, `actual == expectedSnapshots` without a rate limit (16 snapshots for interval 100) and a subset with one, and each request written exactly its delay after it was traced, the delay in the range. The snapshots at 671 and 1293 carry db-analyser's header state, byte for byte |
| `test_chain_db_open.py::test_open_chain_db_serves_the_snapshot_requests_on_the_real_clock` | `open_chain_db` itself (`openDBInternal args True`, the real clock): with `cdbsDelaySnapshots = False` or a 0-0 range the snapshots follow the model and `closeDB` stops all five threads |
| `test_chain_db_open.py::test_open_chain_db_without_a_snapshot_delay_rng_is_refused_before_opening` and `test_impl.py::test_launch_needs_a_snapshot_delay_rng` | `cdbsSnapshotDelayRNG = noDefault` (Args.hs:137): `open_chain_db`, `openDBInternal args True` and `launch_bg_tasks` refuse a missing RNG before anything is traced, opened or forked; with the background threads off the ChainDB opens |
| `test_chain_db_open.py::test_int_try_take_snapshot_writes_what_the_ledger_dbs_own_try_take_snapshot_writes` | two ChainDBs over the chain: `intTryTakeSnapshot` and the LedgerDB's own `try_take_snapshot` plus `tryWithSnapshotRequest` leave identical `ledger/` directories, byte for byte, with the model's snapshots, nothing in flight after each call; `intTryTakeSnapshot` never copies and never traces a delay |
| `packages/vibe-cardano/tests/storage/chain_db/test_snapshot_runner.py` | on the TestBlock ChainDB and a simulated clock: delays drawn per request in four ranges, traced with the request's time and slots and waited exactly; `cdbDelaySnapshots = False` gives 0 and draws nothing; floored bounds, an inverted range, no RNG; copy, trace, delay, write, one request at a time, a second refused while busy; `closeDB` inside a delay (the runner killed last, nothing written, the queue freed, no request put back) and while waiting (a later request stays pending); a failing `writeSnapshots` reaching the registry owner as `ExceptionInLinkedThread` with the queue freed; the trace carrying the request's own time, not the serving time; `floor`, not truncation, of a negative minimum; `intTryTakeSnapshot` takes then serves the request that call queued (nothing left in flight), without copy or delay, and raises `ClosedDBError` when closed |
| `tests/conformance/storage/test_chaindb_chainsel_traces.py` | the 886 open `UpdateLedgerSnapshots` steps answer Haskell's `Unit` |

Planted mutants, each caught: no `threadDelay`; a delay of 0 always; the write before the
delay; the copy after the write; the trace after the delay; the runner not cancelled at
close; the runner not launched; `intTryTakeSnapshot` without the serve, without
`tryTakeSnapshot`, with a copy first, or doing nothing. After the review, also: `intTryTakeSnapshot`
serving before it takes; a swallowed `writeSnapshots` failure; the trace reading the clock
instead of `snapshotRequestedAt`; `int` instead of `floor`; and either missing
`cdbsSnapshotDelayRNG` check (`open_db_internal` and `launch_bg_tasks` refuse a ChainDB
without the RNG before opening or forking, the run-time stand-in for `noDefault`,
Args.hs:137). The two test nits of the 6.7b review
are fixed (milestones table): `waitForImmutableBlock`'s `>=` (a `>` mutant is caught) and the
`switchTo` race without a time window (a `switchTo` that reads `cdbChain` outside its lock is
caught).

Not yet measured: the cadence and trim against a running 11.2.4 node's `ledger/`, which
needs the 6.9d boot.

### ChainDB cutover (6.9): plan, manifest and gates (6.9a, VNODE-566, VNODE-710)

The cutover (plan module 6.9, Plane VNODE-566) swaps the running node onto the ported
ChainDB and deletes the pre-port storage stack. It cannot land yet: its open path needs
pieces that are not merged. Part 6.9a lands what can land now, without touching a product
file: the deletion list made executable, and the C2 entry gates the cutover PR turns on.

**The Haskell open path, and where each step stands in vibe.** Citations are
ouroboros-consensus `88ae3dbc` and cardano-node `20629111`.

```mermaid
flowchart TD
    A["handleSimpleNode<br/>cardano-node Run.hs:302-496<br/><i>vibe: node/run.py run_node (live, legacy boot)</i>"]
    B["Node.run / runWith<br/>Node.hs:405, 467-540<br/><i>vibe: run_shell (live)</i>"]
    C["llrnWithCheckedDB, ensureValidateAll on an unclean shutdown<br/>Node.hs:482, 516-522<br/><i>vibe: std_with_checked_db (merged, M7.2.8)</i>"]
    D["openChainDB<br/>Node.hs:850-883<br/><i>vibe: node/chain_db_open.py open_chain_db (6.9c, library; the boot calls it at 6.9d)</i>"]
    E["ChainDB.openDB -> openDBInternal<br/>ChainDB/Impl.hs:125-381<br/><i>vibe: chain_db/impl.py open_db (6.7b built; not called by the node until 6.9)</i>"]
    F["ImmutableDB.openDB<br/>ChainDB/Impl.hs:167<br/><i>vibe: immutable_db/impl.py open_db (2.7 cutover pending)</i>"]
    G["VolatileDB.openDB<br/>ChainDB/Impl.hs:177<br/><i>vibe: volatile_db/impl.py open_db (live since 2.6)</i>"]
    H["LedgerDB.openDB -> initialize<br/>LedgerDB.hs:50-147, LedgerDB/API.hs:532-658<br/><i>vibe: ledger_db/api.py initialize (6.4b), Cardano codec (6.4c)</i>"]
    I["initialChainSelection<br/>ChainDB/Impl/ChainSel.hs:115-180<br/><i>vibe: chain_db/chain_sel.py initial_chain_selection (6.6a merged; Cardano instances 6.6b)</i>"]
    J["launchBgTasks: addBlockRunner, copy, GC, ledgerDbTaskWatcher<br/>ChainDB/Impl/Background.hs:96-143<br/><i>vibe: background.py launch_bg_tasks (6.7a, 6.7b); snapshotRunner 6.7c</i>"]
    A --> B --> C --> D --> E
    E --> F
    E --> G
    E --> H
    E --> I
    E --> J
    classDef built fill:#e8f5e9,stroke:#2e7d32
    class D,E,J built
```

**The manifest.** (Deleted in M7.6.9d step 4 with its growth guard; the gates keep the
names inline, see below.) `c2_cutover_manifest.toml`, next to the gate test, listed every legacy module, attribute, on-disk file name and boot symbol the cutover deletes.
For each one it names the Haskell structure that replaces it, the vibe replacement, and,
for each product user, the module that switches that user. The manifest is the source of
the table below; if they disagree, the manifest wins. Every user is switched in the cutover
PR itself, except the Mithril import (2.7) and two praos diagnostics scripts (3.14): the
legacy ChainDB, ledger and follower are deleted in that PR, so every caller needs at least a
minimal swap there. 8.15 and 8.18 later delete what is left of `forge_loop.py` and
`kernel.py`.

| Legacy piece | Kind | Haskell structure | Vibe replacement | Users (module that switches each) |
|---|---|---|---|---|
| `vibe.cardano.storage.chaindb` | module | Storage.ChainDB.Impl.openDBInternal (Storage/ChainDB/Impl.hs:141-381): ImmutableDB + VolatileDB + LedgerDB, initialChainSelection, the CDB env and the API.ChainDB record (Storage/ChainDB/API.hs:179-260) | vibe.cardano.storage.chain_db.impl.open_db (6.7b) over chain_db.{chain_sel,background,query,follower_impl,iterator_impl,types} | `node.run` (m7.6.9); `devnet.killcheck` (m7.6.9); `conformance.blockdiff` (m7.6.9) |
| `vibe.cardano.storage.ledger_seq` | module | Storage.LedgerDB.V2.LedgerSeq: one AnchoredSeq of StateRef (ExtLedgerState, tables handle) (Storage/LedgerDB/V2/LedgerSeq.hs:161-186) | vibe.cardano.storage.ledger_db.v2.ledger_seq (6.3a/b) | `node.run` (m7.6.9) |
| `vibe.cardano.storage.chain_follower` | module | Storage.ChainDB.Impl.Follower.newFollower / followerClose (Storage/ChainDB/Impl/Follower.hs:92-165) | vibe.cardano.storage.chain_db.follower_impl (6.5) through ChainDB.new_follower | none outside the legacy set |
| `vibe.cardano.storage.ledger` | module | the UTxO lives in the LedgerTables of the ExtLedgerState in the LedgerDB V2 (Storage/LedgerDB/V2/InMemory.hs:75-90, the tables handle of Storage/LedgerDB/V2/LedgerSeq.hs:161-164); snapshots via implTakeSnapshot (V2/InMemory.hs:190-227) | vibe.cardano.storage.ledger_db.v2.{in_memory,sqlite_backend} under vibe.cardano.storage.ledger_db.v2.impl | `node.run` (m7.6.9); `devnet.killcheck` (m7.6.9); `conformance.blockdiff` (m7.6.9) |
| `vibe.cardano.node.ledger_updater` | module | none: ChainSel validates the candidate through LedgerDB.validateFork (Storage/ChainDB/Impl/ChainSel.hs:1305) and switchTo commits the forker (ChainSel.hs:884-903); the one ExtLedgerState is read with getCurrentLedger (Storage/ChainDB/API.hs:248) | vibe.cardano.storage.chain_db.chain_sel (6.6a/b) with ledger_db.v2.forker; consumers read ChainDB.get_current_ledger | `node.forge_loop` (m7.6.9); `node.peer_manager` (m7.6.9) |
| `vibe.cardano.sync.replay` | module | Storage.LedgerDB.API.initialize and replayStartingWith (Storage/LedgerDB/API.hs:532-658, 664-678): replay from the newest usable snapshot, no checkpoint file | vibe.cardano.storage.ledger_db.api.initialize (6.4b/c) | `node.run` (m7.6.9) |
| `vibe.core.storage.interfaces` | module | Storage.ChainDB.API: the ChainDB record (Storage/ChainDB/API.hs:179-260) | vibe.cardano.storage.chain_db.api (6.1) | `storage` (m7.6.9) |
| `vibe.core.storage.memory` | module | none in the node: Haskell's in-memory ChainDB exists only as the q-s-m reference model of the storage tests | vibe.cardano.testing.fakes.chain_db.FakeChainDB (6.1) | `storage` (m7.6.9) |
| `_ledger_seq` | attribute | LedgerDB V2 keeps its LedgerSeq private in the LedgerDB env; nobody outside writes it (Storage/LedgerDB/V2/LedgerSeq.hs:183-185) | vibe.cardano.storage.ledger_db.v2.impl (forkers only) | `node.run` (m7.6.9) |
| `praos_nonce_tvar` | attribute | headerStateChainDep . headerState of ChainDB.getCurrentLedger (Storage/ChainDB/API.hs:248; HeaderValidation.hs:185-187) | ChainDB.get_current_ledger().header_state.chain_dep (vibe.cardano.storage.chain_db.api) | `node.forge_loop` (m7.6.9); `node.kernel` (m7.6.9); `node.run` (m7.6.9) |
| `praos_state_tvar` | attribute | headerStateChainDep of the ExtLedgerState (HeaderValidation.hs:185-187); the per-point history is getHeaderStateHistory (Storage/ChainDB/API.hs:258) | ChainDB.get_current_ledger / get_header_state_history (vibe.cardano.storage.chain_db.api) | `node.forge_loop` (m7.6.9); `node.kernel` (m7.6.9); `node.run` (m7.6.9) |
| `fragment_tvar` | attribute | cdbChain (Storage/ChainDB/Impl/Types.hs:300), read with getCurrentChain (Storage/ChainDB/API.hs:207) | ChainDB.get_current_chain (vibe.cardano.storage.chain_db.query) | `node.forge_loop` (m7.6.9); `node.run` (m7.6.9) |
| `tip_tvar` | attribute | getTipPoint (Storage/ChainDB/API.hs:299), derived from cdbChain | ChainDB.get_tip_point (vibe.cardano.storage.chain_db.query) | `node.forge_loop` (m7.6.9) |
| `add_block_inline` | attribute | none: every block goes through addBlockAsync (Storage/ChainDB/Impl/ChainSel.hs:292-299) and addBlockRunner (Storage/ChainDB/Impl/Background.hs:670-682) | ChainDB.add_block_async (vibe.cardano.storage.chain_db.api) | `node.forge_loop` (m7.6.9); `testing.chain_blocks` (m7.6.9) |
| `set_immutable_tip` | attribute | none: the chain is anchored at the ImmutableDB tip by openDBInternal / initialChainSelection (Storage/ChainDB/Impl/ChainSel.hs:115-180) and copyToImmutableDB (Background.hs:161-205) | vibe.cardano.storage.chain_db.background.copy_to_immutable_db (6.7a) under open_db | `node.run` (m7.6.9) |
| `init_praos_state` | attribute | none: the ChainDepState comes from the LedgerDB initialize (Storage/LedgerDB/API.hs:532-658), inside the ExtLedgerState | vibe.cardano.storage.ledger_db.api.initialize (6.4b/c) | `node.run` (m7.6.9) |
| `start_chain_sel_runner` | attribute | launchBgTasks forks addBlockRunner as a linked thread (Storage/ChainDB/Impl/Background.hs:96-143) | vibe.cardano.storage.chain_db.impl.open_db launching the background tasks (6.7b) | `node.run` (m7.6.9); `conformance.blockdiff` (m7.6.9) |
| `stop_chain_sel_runner` | attribute | closeDB (Storage/ChainDB/Impl.hs:430-437); the runner is a ResourceRegistry linked thread | ChainDB.close_db (vibe.cardano.storage.chain_db.api) | `node.run` (m7.6.9); `conformance.blockdiff` (m7.6.9) |
| `close_follower` | attribute | followerClose of the Follower record (Storage/ChainDB/API.hs:1018; Storage/ChainDB/Impl/Follower.hs:164-165) | Follower.follower_close (vibe.cardano.storage.chain_db.follower_impl) | `node.miniprotocol_bundle` (m7.6.9) |
| `apply_adopted_block` | attribute | none: a block's ledger effects are applied once, in LedgerDB.validateFork from chainSelectionForBlock (Storage/ChainDB/Impl/ChainSel.hs:618-632, 1305) | vibe.cardano.storage.chain_db.chain_sel (6.6a/b) | `node.forge_loop` (m7.6.9); `node.peer_manager` (m7.6.9) |
| `replay_cred_stakes` | attribute | none: stake distributions are part of the ledger state replayed by LedgerDB initialize (Storage/LedgerDB/API.hs:532-658) | vibe.cardano.storage.ledger_db.api.initialize (6.4b/c) | `node.run` (m7.6.9) |
| `_cred_stakes` | attribute | none: the stake distribution is read from the ExtLedgerState of getCurrentLedger (Storage/ChainDB/API.hs:248; Ledger/Extended.hs:120-125) | ChainDB.get_current_ledger (vibe.cardano.storage.chain_db.api) | `node.kernel` (m7.6.9); `node.run` (m7.6.9) |
| `PERSIST_FILENAME` | attribute | none: ChainDepState is serialised only inside the ledger snapshot (encodeExtLedgerState, Ledger/Extended.hs:411-433 -> encodeHeaderState, HeaderValidation.hs:728-739) | the LedgerDB snapshot (vibe.cardano.storage.ledger_db.snapshots.take_snapshot) | `consensus.praos_state` (m7.6.9; the module itself deleted at M7.3.14c); `node.run` (m7.6.9); `devnet.killcheck` (m7.6.9) |
| `LEGACY_FILENAME` | attribute | none: there is no nonce oracle file (Ledger/Extended.hs:411-433) | the LedgerDB snapshot (vibe.cardano.storage.ledger_db.snapshots) | none left (M7.8.18a removed the file; the entry still flags a new use) |
| `praos_state.cache.json` | file name | none: ChainDepState lives in the LedgerDB snapshot (Ledger/Extended.hs:411-433); the cache is renamed into place without an fsync, so a power cut can leave it empty (VNODE-710) | the LedgerDB snapshot in ledger/ (vibe.cardano.storage.ledger_db.snapshots) | `consensus.praos_state` (m7.6.9; the module itself deleted at M7.3.14c); `devnet.killcheck` (m7.6.9); `diagnostics/diagnose_live.py` (m7.6.9); `diagnostics/diagnose_praos_divergence.py` and `diagnostics/diagnose_inspect_tvar.py` deleted at M7.2.7b, `diagnostics/diagnose_freeze.py` at M7.3.14b |
| `praos_state.json` | file name | none: there is no nonce oracle file (Ledger/Extended.hs:411-433) | the LedgerDB snapshot in ledger/ | none left (M7.8.18a removed the file; the entry still flags a new use) |
| `replay.checkpoint.json` | file name | none: a restart replays from the newest usable snapshot (Storage/LedgerDB/API.hs:532-658, tryNewestFirst 586-639) | vibe.cardano.storage.ledger_db.api.initialize (6.4b/c) | `node.run` (m7.6.9) |
| `ledger-snapshots` | file name | the LedgerDB lists only its ledger/ mount, newest number first (defaultListSnapshots, Storage/LedgerDB/Snapshots.hs:318-323); unknown names are ignored | vibe.cardano.storage.ledger_db.snapshots.default_list_snapshots (6.4a) | `node.run` (m7.6.9); `oracle.chaos` (m7.6.9) |
| `.arrow` | file name | snapshots are ledger/<slot>[_suffix] directories named by the state's tip slot (implTakeSnapshot, Storage/LedgerDB/V2/InMemory.hs:190-227) | vibe.cardano.storage.ledger_db.snapshots.take_snapshot (6.4a) | `node.run` (m7.6.9); `oracle.chaos` (m7.6.9) |
| `run.py` boot symbols: `_legacy_open_chain_db_and_ledger`, `_legacy_async_init`, `_legacy_replay_cred_stakes`, `_reconcile_praos_cache`, `_restore_selected_chain`, `_snapshot_loop`, `STALE_PRAOS_CACHE_SUFFIX` | definition | Node.runWith (ouroboros-consensus-diffusion Ouroboros/Consensus/Node.hs:467-540) -> openChainDB (Node.hs:850-883) -> ChainDB.openDB (Storage/ChainDB/Impl.hs:125-139); snapshots by ledgerDbTaskWatcher (Storage/ChainDB/Impl/Background.hs:325-341) and LedgerDB.tryTakeSnapshot (Storage/LedgerDB/API.hs:334) | vibe.cardano.storage.chain_db.impl.open_db (6.7b) called from the node's openChainDB | defined in `node.run` (m7.6.9) |

**The growth guard and the gates.** (Done in M7.6.9d step 4: the manifest and the
growth guard are deleted, the gates carry the legacy names as constants and all six
pass with no xfail marker.)
`packages/vibe-cardano/tests/storage/chain_db/test_c2_cutover_manifest.py` scans every
`*.py` under `packages/{vibe-cardano,vibe-core,vibe-tools}/src` and `infra/` by AST. It walks
every node, so the legacy boot's function-level imports count; it resolves relative imports;
it reads `from P import N` as module `P.N` when that is a module; and it counts string
constants (the `importlib.import_module` and `getattr` routes, and any file name outside a
docstring). Uses inside another legacy module are not counted. A new use that is not in the
manifest fails CI, and the message prints the Haskell replacement and the TOML line to add. A
use that has disappeared only warns, so another lane that removes a use never breaks CI. A
non-legacy reuse of a listed name goes in an `[[allow]]` entry with a reason.

The six C2 entry gates are `xfail(strict=True, raises=AssertionError)`. Each asserts one
structural fact of the Haskell node that is false on main today. If a gate passes early, the
strict XPASS fails CI:

| Gate | Findings | Haskell fact |
|---|---|---|
| `test_gate_one_ledger_state` | CDB-03, RUN-2, EPOCH-08, EPOCH-09, LIVE-2 | one `ExtLedgerState` LedgerSeq (`LedgerDB/V2/LedgerSeq.hs:161-186`; `Ledger/Extended.hs:120-125`), read with `getCurrentLedger` (`ChainDB/API.hs:248`) |
| `test_gate_no_nonce_cache` | RUN-M1, VNODE-710 | `ChainDepState` is `headerStateChainDep` (`HeaderValidation.hs:185-187`), written only inside the ledger snapshot (`encodeExtLedgerState`, `Ledger/Extended.hs:411-433` -> `encodeHeaderState`, `HeaderValidation.hs:728-739`) |
| `test_gate_snapshots_only_through_ledger_db` | LIVE-3, LIVE-4, EPOCH-17, EPOCH-06 | `defaultListSnapshots` sorts by `Down . dsNumber` (`LedgerDB/Snapshots.hs:318-323`); `implTakeSnapshot` names by the tip slot (`LedgerDB/V2/InMemory.hs:190-227`); replay from the newest snapshot in `initialize` (`LedgerDB/API.hs:532-658`) |
| `test_gate_blocks_only_through_chain_sel` | EVID-MISS-1, CDB-03 | every block enters through `addBlockAsync` (`ChainSel.hs:292-299`), `addBlockRunner` (`Background.hs:670-682`) and `chainSelSync` (`ChainSel.hs:419-486`) |
| `test_gate_boot_through_open_db` | RUN-2, RUN-M1 | `openChainDB` (`Node.hs:850-883`) -> `ChainDB.openDB` (`ChainDB/Impl.hs:125-139`); no legacy boot symbol in `node/run.py`, and `chain_db/impl.py` defines `open_db` |
| `test_gate_forge_leads_from_the_ledger_db` | EPOCH-08, EPOCH-09 | `forge` reads the `ExtLedgerState` from a LedgerDB forker (`roforkerGetLedgerState`, `NodeKernel/Forge.hs:96`), forecasts the ledger view (`Forge.hs:100, 335-356`) and ticks its `headerStateChainDep` (`Forge.hs:102, 368-373`); no module in `vibe.cardano.node` or `vibe.cardano.forge` reads a kernel stake or nonce global or a ChainDB Praos TVar (the whole packages are scanned, so a leader check that moves file is still seen) |

`test_gate_no_nonce_cache` is the VNODE-710 C2 entry gate: header validation does not go live
while `praos_state.cache.json` is the nonce source. The cache is written to a temporary file
and renamed in without an fsync, so in the M7.0.14 power-loss runs it was empty after 19 of
20 cuts. The gates are a floor, not proof. Dynamically built names escape the scan, and short
generic names (`ledger_db`, `immutable_db`) are not tracked. The cutover's behavioural tests
remain the acceptance.

`test_gate_forge_leads_from_the_ledger_db` holds a verdict condition for the window between 6.9 and the deletions in 8.15 and 8.18: once the swap stops updating the kernel and ChainDB copies, no forge decision may read them, or vibe would forge on stale stake and nonces. If the cutover keeps the copies and feeds them from the LedgerDB tip instead, it replaces this gate with a test of that feed.

**Blockers.** The cutover needs, all unmerged on the 6.9a base: 6.4b/c (`initialize`), 6.6b
(the Cardano ChainSel instances), 6.7b (`openDBInternal`, the `ChainDB` record,
`addBlockRunner`, the snapshot runner, the LedgerDB task watcher; held on 6.4b/c and M7.3.17),
2.7 (the ImmutableDB cutover and the Mithril import), 3.13 (HFC apply on `ExtLedgerState`),
3.14 (the header state in the snapshot), 3.16 (the initial `ExtLedgerState` for an epoch-0
devnet), and 3.17 (HFC time, `HeaderWithTime`). In the C2 train it goes first, followed by
8.9, 7.12 and 7.11, merged back to back.

**Runbook for the cutover PR.** Steps 1-5 are done in M7.6.9d (steps 1-4 of its
sections below); step 6 is deferred to the `m7.int.c2` rehearsal.

1. ~~Merge origin/main and run `test_c2_cutover_manifest.py -rxX`: the scan must still be a
   subset of the manifest, and the manifest is the full list of callers to switch.~~
   Done in M7.6.9d.
2. ~~Swap the boot seam: `node/run.py` opens the ChainDB through `openChainDB` ->
   `chain_db.impl.open_db` inside `std_with_checked_db`, and the LedgerDB through
   `initialize`. Delete every `[[symbol]]` name.~~ Done in M7.6.9d step 1.
3. ~~Swap each consumer listed under `users`, the minimal swap only: `peer_manager.py`
   (rework plan: 6.9 owns the minimal swap so main stays importable after 6.9 alone),
   `forge_loop.py`, `kernel.py`, `miniprotocol_bundle.py`, `testing/chain_blocks.py`,
   `vibe.core.storage`, `vibe.tools.devnet.killcheck`, the cache constants in
   `consensus/praos_state.py`, and the two diagnostics scripts that name the cache.~~
   Done in M7.6.9d steps 2-4.
4. ~~Delete the legacy modules, then the legacy tests that import them. On the 6.9a base,
   `rg -l -t py 'storage\.(chaindb|ledger_seq|chain_follower|ledger)\b|ledger_updater|sync\.replay|vibe\.core\.storage\.(interfaces|memory)' tests packages/*/tests`
   lists 37 files. `tests/contracts/test_api_layering.py` only names `storage.chaindb` in a
   fixture string and stays. `serialization/test_legacy_cbor_set_tag.py` imports a
   `sync.replay` helper and goes with it.~~ Done in M7.6.9d step 4 (the set-tag test
   keeps its tx-hash half).
5. ~~Delete the xfail markers of the six gates, the manifest, and the growth-guard and
   manifest tests. Keep the gates and the scanner self-tests.~~ Done in M7.6.9d step 4.
6. Run the deferred devnet checks (below) on `m7.int.c2`. Deferred: the M7.0.14 rerun and
   the `m7.int.c2` rehearsal.

**Deferred to the cutover and the `m7.int.c2` rehearsal (devnet):** 20 kill -9 and LazyFS
power-loss runs with the nonce coming from the LedgerDB and no cache file, each followed by a
fork switch after the restart that gives Haskell's nonce (VNODE-710, RUN-M1); a Haskell
11.2.4 node block-fetching from vibe across the immutable boundary; the 0.11 block
differential, which since 6.9b runs on the ported ChainSel for valid, duplicate and
KES-flipped blocks, with forks deeper than 1 (devnet-produced forks) and the body mutations
(after M7.4.22/M7.4.25) still to come; the 5-day C2 soak; and the
first cutover boot on the preview host's existing database. On that boot the legacy
`ledger-snapshots/`, `praos_state.cache.json`, `replay.checkpoint.json` and pre-cutover
`volatile/<hash>.block` files are ignored, as Haskell ignores unknown names: the LedgerDB
lists only `ledger/` (`Snapshots.hs:318-323`).

### ChainDB cutover (6.9): the block differential on the ported ChainSel (6.9b)

Part 6.9b gives the cutover its acceptance harness now, on the ported block path, without
touching the live one. Two pieces are new, and neither is wired into the node:

* **The ported ChainDB's block codec.** `storage/volatile_db/hard_fork_codec.py` is the
  `VolatileDbCodec` of `HardForkBlock`, the block type block fetch delivers and the ported
  ChainDB stores. It is built on M7.1.7's strict HFC disk codec: `encodeDiskHfcBlock`,
  `decodeDiskHfcBlock` and `getHfcBinaryBlockInfo` (`Cardano/Node.hs:159-248`), the nested
  context (`SerialiseDisk.hs:33-35`, `Cardano/Node.hs:209-222`), and `decodeDiskDep` of a
  Shelley-based header (`SerialiseDisk.hs:83-91` over `decodeShelleyHeader`,
  `Shelley/Ledger/Block.hs:347-357`). It decodes into `HardForkDbBlock`, a `HardForkBlock`
  with `getHeader` (`HardFork/Combinator/Block.hs:58-60`) as a method, because the extended
  ledger and the LedgerDB forker call `blk.get_header()`. (6.9c moved `get_header` onto
  `HardForkBlock` itself and removed `HardForkDbBlock`.) A Byron block raises
  `ByronBlockNotSupported`. That is not a `DecoderError`, so the VolatileDB parser lets it out
  and the open stops instead of truncating, the same as the legacy adapter. (Since M7.7.9c a
  Byron block decodes once `register_byron_codecs` has run, as the node does at boot; see
  the 6.9c limits below.) The live
  VolatileDB keeps `CardanoVolatileCodec` until the cutover; 6.7b's `open_db` and the cutover
  take the new codec.
* **The chain sink over ChainSel.** `vibe.tools.conformance.blockdiff.ChainSelSink` is a test
  adapter. It assembles the minimum of `openDBInternal`: the `TopLevelConfig` (the
  `pInfoConfig` fields ChainSel and header validation read, `Cardano/Node.hs:495-1052`,
  hand-built until M7.3.16), the V2 LedgerDB on db-analyser's slot-0 `ExtLedgerState`, the
  VolatileDB with the new codec on an in-memory file system, an ImmutableDB stand-in holding
  block 0 as its tip, and a `ChainDbEnv` (M7.6.7b's one record) anchored there. It feeds
  the frozen 11.2.4 devnet chain of the block differential through `addBlockAsync` and one
  `chainSelSync` round per block. 6.9c replaced the assembly with `chain_db_open` (below).

`ext_ledger.get_block_key_sets` now returns the empty set for a `HardForkBlock` whose body has
no transactions. That is `neededTxInsForBlock` over an empty `txSeqBlockBodyL` (cardano-ledger
`Block.hs:99-109`). A body with transactions still raises, naming M7.4.25.

```mermaid
sequenceDiagram
    participant T as test (frozen 11.2.4 chain)
    participant C as HardForkVolatileCodec
    participant S as ChainSel (chain_sel.py)
    participant V as VolatileDB
    participant L as LedgerDB V2 forker
    T->>C: disk block bytes
    C->>S: HardForkBlock -> addBlockAsync (CS:292-299)
    S->>S: chainSelSync: olderThanImmTip, isMember, cdbInvalid (CS:419-486)
    S->>V: putBlock (encodeDiskHfcBlock)
    S->>L: validateCandidate -> validateFork (CS:1292-1345)
    L->>L: tickThenApply: ledger (placeholder), then validateHeader
    alt valid
        L-->>S: ValidateSuccessful
        S-->>T: new tip (AddedToCurrentChain); HeaderState in the LedgerDB
    else KES flipped
        L-->>S: InvalidBlock e pt (InvalidKesSignatureOCERT)
        S-->>T: tip unchanged; addInvalidBlock; punish BlockItself
    end
```

**Verification** (all offline, on Haskell-written data):

| Test | What it checks against Haskell |
|---|---|
| `test_hard_fork_codec.py::test_codec_reproduces_haskells_index_for_every_block` | for each of the 109 blocks: `encode_disk(decode_disk(raw)) == raw`; `(headerOffset, headerSize)`, header hash, slot, block number and previous hash equal Haskell's secondary index and `chain.json`; the nested context equals `reconstructHfcNestedCtxt` of the prefix; `decodeDiskDep` of the header bytes gives the header hash |
| `test_hard_fork_codec.py::test_codec_refuses_what_haskells_decoder_refuses` | trailing bytes, a 3-item envelope and tag 9 fail as `decodeDiskHfcBlock` does |
| `test_hard_fork_codec.py::test_volatile_db_round_trips_the_chain_across_files` | 14 files of 8 blocks, closed and reopened: every block parses back with the same block info, successors, raw block and raw header |
| `test_hard_fork_codec.py::test_a_byron_block_*` | the vendored `Block_Byron_regular` golden raises `ByronBlockNotSupported` while no Byron decoder is registered, and a file holding one stops the open with the file left whole (since M7.7.9c the Byron goldens also round-trip once registered: `test_byron_golden_blocks_round_trip`) |
| `test_block_key_sets.py` | every devnet block reads no keys; the grafted `foreign-body.cbor` block (with transactions) and the raw `CardanoBlock` still raise naming M7.4.25 |
| ~~`test_block_differential.py::test_ledger_placeholder_premise_holds`~~ | ~~from Haskell's data: every block is empty, UTxO and protocol-parameter digests are constant, and each epoch-3 block passes `doValidateVRFSignature` on both the slot-0 and Haskell's epoch-3 pool distribution~~ Deleted in M7.6.9d: the sink runs the real Conway ledger, so the placeholder has no premise to check |
| `test_block_differential.py::test_chain_sel_sink_valid_chain` | block 0 is `IgnoreBlockOlderThanImmTip` (CS:433-434); each of the other 108 blocks becomes the tip, as Haskell's 108 `valid` verdicts imply |
| `test_block_differential.py::test_chain_sel_sink_duplicates` | the exact ignore sequence: `IgnoreBlockOlderThanImmTip` for block 0, `IgnoreBlockAlreadyInVolatileDB` for the others; past `k` the immutable block number is the anchor of the newest `k` (CS:428), not the ImmutableDB tip |
| `test_block_differential.py::test_chain_sel_sink_rejects_kes_flips` | all 108 flips rejected: `InvalidBlock e pt` at the flipped point with `e`'s constructor path equal to the frozen Haskell `err_path` in full (`ExtValidationErrorHeader`/`HeaderProtocolError`/`HardForkValidationErrFromEra`/`conway`/`InvalidKesSignatureOCERT`), punishment `BlockItself` (CS:1331-1340) |
| `test_block_differential.py::test_chain_sel_sink_readd_of_an_invalid_block` | a rejected block given again is `IgnoreBlockAlreadyInVolatileDB` (CS:435-447), with no second punishment |
| `test_block_differential.py::test_chain_sel_sink_ledger_state_matches_db_analyser` (renamed in M7.6.9d from `..._header_state_...`) | `encodeHeaderState` of the LedgerDB's current state equals db-analyser's at slots 671, 1293 and 1812 (blocks 51, 84, 108), across the epoch 0/1, 1/2 and 2/3 boundaries; since M7.6.9d also the whole `ExtLedgerState` file, byte for byte; no nonce cache is involved |

The legacy sink's `test_chain_sink_rejects_kes_flips` was the registered EVID-MISS-1 strict
xfail and `test_legacy_sink_holds_no_ext_ledger_state` the negative control for the
header-state test; M7.6.9d deleted both with the legacy sink. Mutation checks, each run once: ChainSel adopting without
`validateCandidate` fails the KES-flip and header-state tests; a forker that reapplies new
blocks (`revalidateHeader`) fails the KES-flip test; `olderThanImmTip` on the ImmutableDB tip
instead of the fragment anchor fails the duplicates test. A codec that re-encodes the decoded
value instead of writing the envelope's bytes still round-trips every devnet block, because
Haskell's `encodeShelleyBlock` writes the memoised header and body bytes under a canonical
list head and so does vibe's `encode_block`.

**What this de-risks, and what it does not close.** It closes no finding on the live path:
every m7.6.9 finding closes at the cutover, when the legacy stack is deleted and the gates
turn on. In library form, it shows the header half of EVID-MISS-1: the ported ChainSel
rejects every KES-invalid block the legacy ChainDB adopts. The body half (BBODY, LEDGERS)
waits for M7.4.22 and M7.4.25. It also shows the target structure of RUN-M1 and CDB-03: the
`ChainDepState` is read from the LedgerDB's single `ExtLedgerState`, and it equals Haskell's
at three snapshots.

**Limits.** ~~The ledger half is the reapply-only placeholder, so `digests` raises until
M7.4.25.~~ Since M7.6.9d the sink applies the real Conway ledger; `digests` still raises,
because the ledger digests are compared by `LibraryExtLedgerSink`. The sink starts from db-analyser's slot-0 snapshot, not from genesis through
`protocol_info_cardano`. The body mutations and forks deeper than 1 are not in its scenarios.

### ChainDB cutover (6.9): the open path and the block-path prerequisites (6.9c, VNODE-757)

Part 6.9c builds, as library code, every piece the cutover's boot and block path need that
6.9a and 6.9b did not. The node does not call any of it yet. `node/run.py`, `peer_manager.py`,
`forge_loop.py`, `kernel.py` and the mempool are untouched, all six C2 gates stay strict
xfails, and `test_gate_boot_through_open_db` stays red. It moves RUN-2, RUN-M1, EPOCH-17 and
CDB-03 forward in library form. They close live at the 6.9d cutover.

**What is built, each piece traced to Haskell** (ouroboros-consensus `88ae3dbc`):

| Piece | Haskell | Vibe |
|---|---|---|
| `openChainDB`: `completeChainDbArgs` over the node's chunk info and integrity check, `customiseArgs`, `ChainDB.openDB` | `Node.hs:850-883` | `node/chain_db_open.py` `open_chain_db` (and `open_chain_db_internal`, which returns `Internal` and can leave the background threads off) |
| `stdMkChainDbHasFS`, `updateChainDbDefaults`, `maybeValidateAll` | `Node.hs:1035-1040`, `:1154-1164`, `:516-522` | `std_mk_chain_db_has_fs`, `update_chain_db_defaults`, `maybe_validate_all` |
| `nodeImmutableDbChunkInfo`, `nodeCheckIntegrity` of the hard fork block, `CardanoStorageConfig` | `HardFork/Combinator/Node/InitStorage.hs:21-41`; `Cardano/Node.hs:866-876` | `cardano_storage_config`, ~~`hard_fork_check_integrity`~~ (since M7.6.9d the one `init_storage.node_check_integrity`, Byron included) |
| `updateTracer`, `updateSnapshotPolicyArgs`, `updateQueryBatchSize`; `ensureValidateAll` over both functors | `ChainDB/Impl/Args.hs:162-175, 249-278` | `chain_db/args.py`; `TraceLedgerDBEvent`, `TraceImmutableDBEvent`, `TraceVolatileDBEvent` (`Impl/Types.hs:810-812`) in `chain_db/types.py` |
| The ImmutableDB's view of the hard fork block's disk instances, and the followers' `unnest` | `Cardano/Node.hs:159-248`; `ImmutableDB/Impl.hs:196-202`; `Follower.hs:342-348` | `volatile_db/hard_fork_codec.py` `HardForkImmutableCodec`, `unnest_header` |
| `getHeader` of the hard fork block; `headerIsEBB` of its header | `HardFork/Combinator/Block.hs:58-60, 73-77` | `HardForkBlock.get_header`, `HardForkHeader.header_is_ebb`; `HardForkDbBlock` is gone |
| Forged blocks carry their envelope bytes | `encodeDiskHfcBlock`, `getHfcBinaryBlockInfo` (`Cardano/Node.hs:159-248`) of a forged `ShelleyBlock` | `hardForkForgeBlock` (`combinator/forging.py`) returns `HardForkBlock(era, blk, era_block_envelope(...))`; `forge_loop.py` untouched |
| `cdbChain :: StrictTVar`, written in `switchTo`'s transaction and by `copyToImmutableDB`; `getEnvSTM` reading the handle's `varState` in the caller's transaction | `Impl/Types.hs:300`, `:167-168`, `:224-233`; `ChainSel.hs:884-903`; `Background.hs:200-212` | `ChainVar` holds a `vibe.core.stm.TVar`; each write is one commit. `getCurrentChain`, `getCurrentChainWithTime`, `getTipPoint` and `getMaxSlotNo` take an optional transaction, on `ChainDbRecord` and in the `api.ChainDB` contract. The handle's state is a `TVar` too, so `closeDB` invalidates a reader's transaction and wakes one in `retry` with `ClosedDBError`. |
| `mkForDiffusionPipelining` | `API/Types/InvalidBlockPunishment.hs:64-87` | `chain_db/invalid_block_punishment.py`, generic over a `BlockSupportsDiffusionPipelining` (6.6b's Cardano instance) |

```mermaid
flowchart LR
    P["protocol_info_cardano(env)<br/>pInfoConfig, pInfoInitLedger"] --> O
    S["cardano_storage_config<br/>chunk info, slotsPerKESPeriod"] --> O
    D["update_chain_db_defaults(defaultArgs)<br/>tracer, validate override"] --> O
    O["open_chain_db<br/>Node.hs:850-883"] --> C["complete_chain_db_args<br/>Args.hs:177-247"]
    C --> X["customise: maybe_validate_all, ..."]
    X --> I["open_db_internal<br/>ChainDB/Impl.hs:141-390"]
    I --> IM["ImmutableDB<br/>HardForkImmutableCodec"]
    I --> VO["VolatileDB<br/>HardForkVolatileCodec"]
    I --> LG["LedgerDB V2 in memory<br/>cardano_snapshot_codec"]
    I --> CS["initialChainSelection<br/>Cardano ChainSel config"]
```

**What 6.9d does with it.** The cutover's boot calls `open_chain_db` inside
`std_with_checked_db`. It passes the node's registry, `std_mk_chain_db_has_fs` of the
database path for both file systems, `protocol_info_cardano`'s config and genesis state,
`cardano_storage_config` of the protocol parameters, `update_chain_db_defaults` of the
node's tracer and validation override, and `maybe_validate_all` of the clean-shutdown
answer. At shutdown the registry runs `close_db` (VNODE-711). It reads
`get_current_ledger` where the legacy boot read the nonce cache and the stake copies.

Then the block path swaps over:

* Fetched blocks go through block fetch's `mkAddFetchedBlock`, which M7.7.12c owns
  (`client_interface.py`), not `peer_manager.py`. It allocates one
  `mk_for_diffusion_pipelining(CARDANO_DIFFUSION_PIPELINING)` and hands
  `add_block_async` Haskell's `branch` over the `Invalidity`
  (`ClientInterface.hs:176-229`):
  * `BlockPrefix` disconnects, always;
  * `BlockItself` disconnects under `DiffusionPipeliningOff`;
  * under `DiffusionPipeliningOn`, `BlockItself` gets
    `for_diffusion_pipelining(bcfg, blk.get_header(), disconnect)`.

  Block fetch never passes `no_punishment`. Blocks decode with `HardForkVolatileCodec`.
* The live forge loop forges through `praos_block_forging`, which returns `forge/block.py`'s
  `ForgedBlock(block, cbor, era, shelley_block)`, not a `HardForkBlock`. Only
  `HardForkBlockForging.forge_block` (`combinator/forging.py`) builds the envelope. So 6.9d
  does one of two things before `add_block_async(no_punishment, ...)`:
  * wraps the forge's block as `HardForkBlock(int(forged.era), forged.shelley_block,
    era_block_envelope(forged.era, forged.shelley_block))`;
  * or waits for M7.8.15 (VNODE-579), which moves the forge onto `hard_fork_block_forging`.
* `default_chain_db_view` reads the chain inside the decision loop's transaction:
  `lambda tx: chain_db.get_current_chain(tx)`, and the same for
  `get_current_chain_with_time` and `get_max_slot_no`. `get_is_fetched` and
  `get_chain_sel_starvation` stay lock-guarded calls. The view lives on wave N-a's branch
  (M7.7.12c), so whichever of N-a and 6.9c merges onto main second applies the change.

**Runbook steps this shortens.**

* Step 2 (swap the boot seam) is now one call to `open_chain_db` instead of building the
  arguments, codecs, chunk info and integrity check in `run.py`.
* Step 3's block-fetch swap no longer needs a block type, a codec or the pipelining
  punishment. The forge swap still needs the one-line `HardForkBlock` wrap above, until
  M7.8.15.
* The 0.11 block differential (step 6) already runs on the opened ChainDB.

**Verification** (offline, on Haskell-written data):

| Test | What it checks against Haskell |
|---|---|
| `node/test_chain_db_open.py::test_open_in_place_replays_from_1293_to_haskells_1812_header_state` | The frozen 11.2.4 devnet database is opened in place through a read-only view, with `1812_db-analyser` hidden. `initialize` takes 1293 (`tryNewestFirst`, `LedgerDB/API.hs:586-639`) and replays one `ReplayedBlock` per block to `chain.json`'s tip. `encodeHeaderState` of the LedgerDB tip equals db-analyser's at slot 1812. The open traces come in Haskell's order, `cdbChain` is empty at the ImmutableDB tip, and the stores return `HardForkBlock`. |
| `node/test_chain_db_open.py::test_open_in_place_at_the_newest_snapshot_replays_nothing` | With all four snapshots visible, 1812 loads and nothing is replayed. |
| `node/test_chain_db_open.py::test_open_chain_db_launches_the_background_threads_and_closes` | `open_chain_db` (`openDBInternal args True`) starts `launchBgTasks`' four threads, returns what `customise` returned, and `close_db` stops them. |
| `node/test_chain_db_open.py::test_maybe_validate_all_after_an_unclean_shutdown_validates_every_chunk` | After an unclean shutdown both stores validate everything and all 109 blocks stay. The only write is Haskell's own: `RewriteSecondaryIndex 0`, with the same bytes (`fixupEBB` reads chunk 0's first entry as `EBB 0`, `Validation.hs:450-455, 547-553`). The files come out byte for byte. |
| `node/test_chain_db_open.py::test_the_read_only_view_refuses_the_validate_all_rewrite` | Negative control: in place, that rewrite is refused. |
| `node/test_chain_db_open.py` (others) | The chunk info is 50 slots; `updateChainDbDefaults`, `stdMkChainDbHasFS` and the genesis table split work; `nodeCheckIntegrity` passes every Haskell block and fails a flipped KES byte (~~and raises for Byron~~; since M7.6.9d it passes the 46 preprod Byron blocks and fails a bumped signature byte). |
| `volatile_db/test_hard_fork_codec.py::test_the_immutable_codec_rewrites_haskells_chunks_byte_for_byte` | Appending the 109 decoded blocks writes db-synthesizer's 37 chunk, primary and secondary files byte for byte. A `ValidateAllChunks` reopen (integrity always `False`, so the CRCs alone decide) streams them back with their headers. |
| `forge/test_forge_shelley_block_golden.py::test_hard_fork_forging_reforges_every_db_synthesizer_block` | Each of the 1,125 Haskell-forged db-synthesizer blocks, reforged through `HardForkBlockForging`, encodes through `HardForkVolatileCodec` to Haskell's disk bytes. `getHfcBinaryBlockInfo` equals the `headerOffset`/`headerSize` in Haskell's secondary index. |
| `test_block_differential.py::test_chain_sel_sink_followers_serve_haskells_headers` | A follower of the opened ChainDB answers `GetRawHeader`, `GetNestedCtxt` and `GetHeaderSize` with Haskell's header slice and the Conway context. Block 0 comes from the ImmutableDB and blocks 1 to 8 from memory through `unnest_header`. |
| `consensus/test_hfc_forging.py::test_a_forged_block_round_trips_through_the_chain_db_codec` | A forged Babbage and Conway block encodes to `disk_block_bytes`. `getHfcBinaryBlockInfo` is `(3, header size)` and slices the memoised header. The VolatileDB serves the raw block and the raw header. |
| `storage/chain_db/test_chain_var_stm.py` | STM and committed reads agree. For each of the four `cdbChain` readers, a switch invalidates a transaction that read it and steps the version once, and a retrying reader wakes well inside the 1 s recheck. `close_db` invalidates a reader's transaction and wakes a retrying one with `ClosedDBError` (`getEnvSTM`). Both writers commit under the lock, after the LedgerDB commit. Mutations each fail a test: a write that bypasses the commit, each reader dropping `tx`, the handle state read outside the transaction, and a close that is not a commit. |
| `tests/conformance/storage/test_chaindb_chainsel_traces.py` | The 882 Haskell q-s-m traces still replay, with 883 passed. |
| `consensus/test_for_diffusion_pipelining.py` | A Haskell-written Conway header is forgiven once and punished on repeat, with the `Invalidity` given. Each allocation has its own state, and the transaction runs at `enact`. With the seeded `prop_cardanoDiffusionPipeliningSubsequenceConsistency` generator (300 examples), every sublist is forgiven and a repeat is punished. |
| `test_block_differential.py` (the `chain_sel_sink` tests) | The sink is now opened by `open_chain_db_internal` over `protocol_info_cardano`. Valid chain, duplicates, 108 KES flips, re-add of an invalid block and db-analyser header states at blocks 51, 84 and 108 all pass unchanged. A new test checks the open traces and the slot-0 state. |

**Limits and what stays for 6.9d.**

* `protocol_info_cardano` leaves `configStorage` unset, so the storage config is an explicit
  argument.
* ~~The background threads' snapshot path still raises in V2 (6.7c).~~ Done in 6.7c:
  `open_chain_db` with its five background threads grows the devnet chain from block 0
  and writes the snapshots Haskell's `LedgerSnapshots` model predicts (next section).
  The sink and the replay tests still open without background threads, as Haskell's
  q-s-m does. 6.9d's boot must pass `snapshot_delay_rng` (a `random.Random`):
  `open_chain_db` refuses to open without one.
* `default_chain_db_view` lives on the unmerged wave N-a branch (M7.7.12c). Whichever of
  the two merges second makes it read `chain_db.get_current_chain(tx)`,
  `get_current_chain_with_time(tx)` and `get_max_slot_no(tx)` in the transaction. It also
  binds N-a's `mk_pipelining_punishment` as
  `lambda _tx: mk_for_diffusion_pipelining(CARDANO_DIFFUSION_PIPELINING)`.
* ~~`HardForkImmutableCodec`, the integrity check and `unnest_header` refuse Byron~~ Since
  M7.7.9c (VNODE-705) the codecs and `unnest_header` take Byron blocks and EBBs:
  `HardForkBlock` wraps the `ByronBlock` of Byron's registered decoders, `getHeader`,
  `headerIsEBB`, `headerPrevHash`, `unnest`, `decodeDiskDep` and `getHfcBinaryBlockInfo`
  answer as Haskell's (the 46 preprod Byron blocks append to the files cardano-node wrote
  and open under `ValidateAllChunks` to db-analyser's rows,
  `immutable_db/test_byron_hard_fork_codec.py`). ~~Still refused: `hard_fork_check_integrity`
  of a Byron block (`ByronBlockNotSupported`; the ported check is
  `consensus.byron.integrity`, but `cardano_storage_config` builds no Byron `BlockConfig`
  yet)~~ Done in M7.6.9d: `cardano_storage_config` builds the Byron `BlockConfig` from the
  Byron genesis and the one `init_storage.node_check_integrity` checks a Byron
  `HardForkBlock` with `consensus.byron.integrity` (the 14 cardano-node-written preprod
  databases of `immutable_db/test_byron_node_integrity.py` open through the HFC codecs to
  Haskell's files). Still refused: the Byron ledger (M7.4.27), so a database with Byron
  blocks opens only if replay never applies one (a Shelley-era snapshot).
* The ledger half of the sink is still the reapply-only placeholder (M7.4.25).

### ChainDB cutover (6.9): the boot through `open_chain_db` (6.9d step 1, VNODE-566)

Step 1 of the cutover moves the node's boot onto the ported ChainDB. `node/run.py` keeps
the run shell (signal handlers, the shutdown mask, `NodeThreads`) and replaces the legacy
boot (the nonce cache, the Mithril snapshot choice, the replay checkpoint, the Arrow
snapshot loop, `_close_chain_db`) with Haskell's `runWith` order (ouroboros-consensus
`88ae3dbc`, `ouroboros-consensus-diffusion/.../Ouroboros/Consensus/Node.hs`):

```mermaid
sequenceDiagram
    participant M as run_shell (main thread)
    participant C as std_with_checked_db
    participant R as with_registry
    participant O as _open_node
    participant T as node threads
    M->>C: check marker, lock (Node.hs:822-848)
    C->>R: registry (Node.hs:483)
    R->>O: split_gen x4, new_has_been_caught_up (:661-664, :514)
    O->>O: sanity-check the snapshot policy (:526-529)
    O->>O: open_chain_db, customise = delay_snapshots . maybe_validate_all (:531-545, :850-883)
    O-->>C: continue_with_clean_chain_db: remove the marker (:547)
    O->>T: record PreSyncing, fork receive, serve, forge on the registry
    Note over M,T: SIGTERM or a linked failure ends the wait
    M->>T: stop the node threads
    R->>R: close_registry: closeDB after the threads (LIFO)
    C->>C: write the clean marker (unless the exception requires recovery)
```

| Piece | Haskell | Vibe |
|---|---|---|
| `runWith`'s storage half | `Node.hs:481-547` | `run.run_with(db_path, magic, open_node)`; `run_shell` installs the handlers first |
| The ChainDB arguments | `Node.hs:531-545`, `:850-883`, `:1035-1040`, `:1154-1164` | `_open_node`: `update_chain_db_defaults(default_args(), tracer, snapshot_policy_args, query_batch_size)` (the configuration's `LedgerDB.QueryBatchSize`, `srnQueryBatchSize`, since the M7.6.9d review), `std_mk_chain_db_has_fs`, `cardano_storage_config`, the era ledgers registered before the open |
| The snapshot policy and its sanity check | `Node.hs:526-529` (traces each issue, never fails) | `NodeConfig.snapshot_policy_args` from the configuration file; each issue is logged as a warning |
| The RNG split | `Node.hs:661-664`, `newStdGen` at `:1101` | `chain_db_open.split_gen` (gap: storage, "No splitGen in Python") |
| `HasBeenCaughtUp`, `delaySnapshotsOnceCaughtUp` | `Node/GSM.hs:575-605`; `Node.hs:896-907`; `NodeKernel.hs:486-495` | `node/gsm.py` (the whole GSM is a library since M7.3.19b, not yet run: [consensus](consensus.md#the-genesis-state-machine-library-m7319b)); `chain_db_open.delay_snapshots_once_caught_up`; the boot records `PreSyncing` (gap: consensus, "The ChainDB never delays its snapshots: no GSM records CaughtUp") |
| `closeDB` on the registry, after the node's threads | `withRegistry` frees LIFO; `openDBInternal` allocates `closeDB` | `open_db_internal`'s `registry.allocate`; `_run_threads_until_exception` stops the threads, then closes the registry |
| A failure while ending | the first exception wins (`bracket`'s release does not replace it) | a ChainDB linked thread that fails while it is cancelled is logged and the first exception is re-raised |
| The add-block trace line | `Tracing/ChainDB.hs:699-775` | `node/chain_db_trace.py` (gap: storage, "The add-block trace line is vibe's format") |
| One `nodeCheckIntegrity` and one chunk info | `HardFork/Combinator/Node/InitStorage.hs:21-41` | `init_storage.node_check_integrity(cfg, HardForkBlock)`; `cardano_storage_config` |

**Verification** (offline, on Haskell-written data):

| Test | What it checks |
|---|---|
| `node/test_node_boot.py::test_three_boots_through_open_chain_db` | Three boots of the production `_open_node` over a writable copy of the frozen 11.2.4 devnet database (stub node threads). The first start (no marker) validates every chunk, traces the open in Haskell's order, reaches db-analyser's header state at slot 1812 byte for byte (replayed from 1293), and after `SIGTERM` stops the node thread, then `closeDB`, then writes the marker. The clean start validates only the last chunk; a failing ChainDB linked thread reaches the main thread and leaves no marker (with Haskell's `FsResourceDoesNotExist` from the second marker removal). The next start validates everything again. Planted legacy files (`ledger-snapshots/x.arrow`, an empty and a garbage `praos_state.cache.json`, `replay.checkpoint.json`, a `volatile/<hash>.block`) are never read or rewritten. |
| `node/test_run_shell.py` | The run shell in a subprocess: `SIGTERM` and `SIGINT` paths, the marker after `closeDB`, `ValidateAll` after an unclean stop, and a ChainDB thread failing while it is stopped leaves the `SIGTERM` exit clean. |
| `node/test_gsm.py`, `node/test_chain_db_open.py::test_close_db_stops_a_snapshot_runner_waiting_for_the_gsm` | `HasBeenCaughtUp` is sticky; the delay blocks until the first record; `close_db` stops a runner blocked there; `split_gen` is deterministic. |
| `node/test_chain_db_trace.py` | The trace line of an extension, a genesis extension and a switch, and the environment switch. |
| `ledger_db_v2/test_initialize.py::test_a_corrupt_newest_snapshot_falls_back_to_the_next_one_whole` | `tryNewestFirst`: the newest snapshot fails to read and is deleted, the next loads and replays to the goal. |
| `chain_db/test_chain_sel_cardano.py`, the three M7.0.14 tie cases | Same-slot siblings of two issuers on an empty chain: the lower VRF wins in either order. A five-block branch beats a one-block sibling that sorts first. Tips more than five slots apart under `RestrictedVRFTiebreaker 5`: the current chain stays. |

The M7.0.14 regression boot (condition 1) ran `open_chain_db` over a copy of the power-loss
run's database in scratch. It selected the chain anchored at slot 22821 (block 743)
through block 748 at slot 22894 and kept the lower-VRF block of the two same-slot blocks of
block 744 (hashes `ed2cd84a...` over `d302fcec...`, different issuers). A resync to the
Haskell nodes' tip cannot be checked offline.

**Left for the next steps.** ~~The node kernel, the forge loop and the servers still read the
legacy attributes, so the node does not run end to end until step 2 moves them onto the
ChainDB API. All six C2 gates stay strict xfails.~~ Step 2 (next section) moves the block
path, the kernel and the forge onto the ChainDB API; the servers follow. The legacy adapter
`cardano_check_integrity` stays while the legacy-storage tools open the legacy ChainDB.

### ChainDB cutover (6.9): the block path and the forge (6.9d step 2, VNODE-566)

Step 2 puts every block the node receives or forges through the ported `addBlockAsync`
and gives the forge its block context, ledger view and chain-dependent state from the
ported ChainDB, as Haskell's `forge` does (ouroboros-consensus `88ae3dbc`,
`ouroboros-consensus-diffusion/.../NodeKernel/Forge.hs:72-375`). The kernel's ledger
globals (the held `ExtLedgerState`, its ledger view, the pool distributions, the
nonces, the protocol-parameter queue and the fail-closed gate) are deleted.

```mermaid
flowchart LR
    subgraph receive["receive thread (legacy PeerManager)"]
        W["MsgBlock bytes"] --> D["decode_fetched_block<br/>(decodeNodeToNode)"]
        D --> A["addFetchedBlock<br/>(per connection)"]
    end
    subgraph forge["forge thread"]
        BC["getBlockContext"] --> FK["forker at bcPrevPoint"]
        FK --> LV["ledgerViewForecastAt"]
        LV --> TC["tickChainDepState"]
        TC --> CL["checkShouldForge<br/>(HFC checkIsLeader)"]
        CL --> FB["forgeBlock"]
        FB --> AB["addBlockToChainDB<br/>(noPunishment, wait)"]
    end
    A --> Q["addBlockAsync"]
    AB --> Q
    Q --> CS["ChainSel (addBlockRunner)"]
    CS -. "invalid: punish" .-> P["close that peer's connection<br/>(interim, call_soon_threadsafe)"]
```

| Piece | Haskell | Vibe |
|---|---|---|
| Fetched-block decode | `decodeNodeToNode` = `unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)` (`HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:118-123`) | `peer_manager.decode_fetched_block`: the strict disk envelope over the whole tag-24 payload, a `HardForkBlock` |
| Adding a fetched block | `mkAddFetchedBlock` / `mkAddFetchedBlock_` (`MiniProtocol/BlockFetch/ClientInterface.hs:176-230`), allocated per peer (`BlockFetch/ClientRegistry.hs:116-117`) | `PeerManager._mk_add_fetched_block` over `mk_block_fetch_consensus_interface` with `DiffusionPipeliningOn` and `mkForDiffusionPipelining` of the Cardano block |
| `disconnect` | `mkPunishThisThread` (`InvalidBlockPunishment.hs:48-53`) | interim `_CloseConnectionPunishment` through the interface's vibe-only `mk_disconnect` (gap: storage, "the legacy `PeerManager` punishes an invalid block by closing the peer's connection") |
| Known points | `findIntersectionTop` (`MiniProtocol/ChainSync/Client.hs:1000-1064`), `mkOffsets` (:2045-2049) | `run.known_points`, read at each connect |
| Block context | `getBlockContext`, `mkCurrentBlockContext` (`Forge.hs:162-261`) | `forge_loop.get_block_context` over `get_current_chain` |
| Ledger state at the predecessor | `withReadOnlyForkerAtPoint (SpecificPoint bcPrevPoint)` (`Forge.hs:91-98`) | `chain_db.with_read_only_forker_at_point`; `TraceNoLedgerState` / `TraceLedgerState` |
| Ledger view | `getLedgerView` (`Forge.hs:327-356`), HFC `ledgerViewForecastAt` (`HardFork/Combinator/Ledger.hs:475-620`) | `forge_loop.get_ledger_view`, `hardfork.combinator.ledger.ledger_view_forecast_at` (the current era only, gap: consensus, "the forge loop's ledger view is the forecast from the ledger state at bcPrevPoint") |
| Chain-dependent state | `getTickedChainDepState` (`Forge.hs:358-375`), HFC `tickChainDepState` (`HardFork/Combinator/Protocol.hs:198-240`) | `forge_loop.get_ticked_chain_dep_state` |
| Leader check | HFC `checkIsLeader` (`Protocol.hs:258-306`) | `node/forge.HardForkLeaderCheck` over `hardfork.combinator.protocol.check` |
| Adding the forged block | `addBlockToChainDB` (`Forge.hs:274-323`): `noPunishment`, wait for `blockProcessed`, `getIsInvalidBlock` | `forge_loop.add_block_to_chain_db` on the forge thread's own event loop; `TraceAdoptedBlock`, `TraceDidntAdoptBlock`, `TraceForgedInvalidBlock` |

**Verification** (offline; the real ChainDB is the node's own `_open_node` over the frozen
11.2.4 devnet database):

| Test | What it checks |
|---|---|
| `node/test_kernel_ledger_view.py` | The forecast over the node's ChainDB, its LedgerDB replayed by vibe from db-analyser's state at slot 0, equals Haskell's `nesPd` at the tip and Haskell's mark distribution past the boundary; `OutsideForecastRange (1812, 2113, slot)`; `PointNotOnChain`; the real loop's trace order. |
| `node/test_self_forge_apply.py` | A block no ledger elects, added from the forge thread's loop: ChainSel marks it invalid, the forge traces `TraceForgedInvalidBlock` with that reason, the tip stays at 1812; the adopted and not-adopted outcomes. |
| `node/test_forge_loop_block_context.py`, `node/test_forge_loop_nonce.py`, `node/test_forge_loop_gates.py`, `node/test_forge_loop_hotkey.py`, `node/test_forge_leader_oracle.py` | The block context on the devnet ChainDB and on a fresh one (genesis); the nonce of the ticked chain-dependent state; the interim gates; the HotKey; the 600 `checkIsLeader` oracle answers through `HardForkLeaderCheck`. |
| `node/test_peer_manager_add_fetched.py` | A fetched block reaches the ported ChainSel (marked invalid; its first invalid tip header is forgiven under pipelining, so the connection stays); an invalid prefix enacted on another thread closes only the sender's connection and the shared processor keeps running; the pipelining punishment forgives one invalid tip header and punishes a repeat, per connection; the known points include the anchor, are read at each connect, and over the devnet ChainDB are the ImmutableDB tip. The file was deleted with `PeerManager` at M7.7.12c; its add-block case moved to `node/test_kernel_cardano.py`. |
| `node/test_storage_failure_exit.py` | Any exception out of `addFetchedBlock` ends both block processors (the catch-all is deleted). These processor cases were deleted with the processors and `PeerManager` at M7.7.12c. |
| `conformance/consensus/test_cardano_initial_state_vectors.py` (4), (5) | The forecast from `pInfoInitLedger` (1/3 per pool below 300, `OutsideForecastRange` from 300) and, on a second genesis-started devnet chain, Haskell's whole `nesPd` of epochs 2, 3 and 4 (the strict xfail of epochs 3 and 4 passes). |
| `storage/chain_db/test_c2_cutover_manifest.py` | `test_gate_forge_leads_from_the_ledger_db` passes (its strict xfail removed); the manifest drops the forge loop's, the kernel's, the peer manager's and `run.py`'s legacy uses. |

**Left.** The servers and the tools still read the legacy ChainDB (the later steps of
6.9d); the five other C2 gates stay strict xfails. The fetch decision and the per-peer
threads are M7.7.12c's. The forge loop keeps FORGE-6 gates 3 and 4 and its interim
ticked state for the merge with M7.8.15. The forecast is the current era's only
(M7.3.18).

### ChainDB cutover (6.9): the servers, the serve thread and the sqlite store backend (6.9d step 3, VNODE-566)

Step 3 serves the ported ChainDB on every responder and links the servers to the
node's registry, as Haskell's diffusion does (ouroboros-consensus `88ae3dbc`,
`ouroboros-consensus-diffusion/.../Network/NodeToNode.hs`, `NodeToClient.hs`;
ouroboros-network `ouroboros-network/lib/Ouroboros/Network/Diffusion.hs:268-275`).

```mermaid
flowchart TB
    subgraph serve["serve thread (vibe-serve)"]
        R["diffusion-remote<br/>run_n2n_server"] --> C["connection handler<br/>(awaited on stop)"]
        C --> CS["cs-server: run_chain_sync_headers_server"]
        C --> BF["bf-server: run_block_fetch_server"]
        L["diffusion-local<br/>run_n2c_server"] --> LC["local chain-sync<br/>run_local_chain_sync_server"]
        L --> LSQ["local state-query<br/>(pInfoConfig, ChainDB)"]
    end
    R -. "linked task: failure ends the node" .-> REG["node registry (main thread)"]
    L -. "linked task" .-> REG
    CS --> DB["ported ChainDB"]
    BF --> DB
    LC --> DB
    LSQ --> DB
```

| Piece | Haskell | Vibe |
|---|---|---|
| N2N chain-sync responder | `aChainSyncServer` (`NodeToNode.hs:858-883`) | `miniprotocol_bundle.launch_responder_bundle`: `run_chain_sync_headers_server` over the ChainDB's `SelectedChain` follower, restarted after `MsgDone` |
| N2N block-fetch responder | `aBlockFetchServer` (`NodeToNode.hs:918-933`) | `run_block_fetch_server` over the ChainDB's iterators |
| N2C local chain-sync | `aChainSyncServer` (`NodeToClient.hs:438-453`) | `inbound_server._n2c_responders`: `run_local_chain_sync_server` |
| N2C local state-query | `aStateQueryServer` (`NodeToClient.hs:467-479`), `mkNodeToClientApps nodeKernelArgs nodeKernel` (`Node.hs:713-717`) | the serve thread passes `pInfoConfig` and the ChainDB; the fail-closed shim is deleted |
| Remote and local threads | `Async.race` of the remote and local diffusion threads, labels `diffusion-local` (:337) and `diffusion-remote` (:428) | `_run_serve_thread` forks both through `NodeThreads.fork_linked_task`: a failure reaches the main thread as `ExceptionInLinkedThread` (KERN-1) |
| Threads closed before exit | `withRegistry` closes every thread it forked | the servers await their connection handlers, which await their mini-protocol tasks; `PeerManager.stop` awaits the block processors; the serve loop runs `_cancel_remaining_tasks` before it closes; no shutdown-watcher tasks |

**Verification.** `node/test_serve_thread.py`: a raising N2N or N2C server ends the
node through the registry with its label; at a stop with a live N2N connection (handshake
done, keep-alive answered) and an N2C connection in its handshake, no task is pending
before the loop's final cancel, and no `Task was destroyed` is logged.
`node/test_responder_on_demand.py` and `node/test_responder_restart.py` run the
responders over the ported follower API. `network/n2c/test_n2c_server_cutover.py`
checks protocol 7's wiring to the ChainDB's view and the config.
`storage/chain_db/test_c2_cutover_manifest.py`: `test_gate_boot_through_open_db` passes.
`network/test_chainsync_client.py`: a one-block chain over the ImmutableDB tip offers
the tip and the anchor (`[744, 743]` at `k = 5`, `selectPoints`,
`AnchoredFragment.hs:392-398`).

**The sqlite store backend under the LedgerDB.** `v2/sqlite_handle.py` is the layered
table handle of handle-style note §3.3, in the shape of Haskell's on-disk V2 backend
(ouroboros-consensus `ouroboros-consensus-lsm/.../V2/LSM.hs:214-742`):

```mermaid
flowchart LR
    subgraph handles["LedgerSeq states (k)"]
        A["anchor<br/>layers: ()"] --> B["state +1<br/>layers: (d1)"] --> C["state +2<br/>layers: (d1, d2)"]
    end
    F["forker on a pruned state<br/>layers: (d0)"] -. "pin on version g" .-> G["store version g<br/>(pre-images in RAM)"]
    A -- "pin on version g+1" --> H["store version g+1<br/>utxo table, label = anchor tip"]
    B --> H
    C --> H
```

| Piece | Haskell | Vibe |
|---|---|---|
| Handle | `newLSMLedgerTablesHandle` (LSM.hs:214-238) | `SqliteHandle`: a shared pin on a store version plus a tuple of diff layers (34-byte keys, MemPack values, `None` deleted) |
| `duplicate` | `implDuplicate` (:246-260) | shares the pin and the layers, O(1) |
| `duplicateWithDiffs` | `implDuplicateWithDiffs` (:262-302), values `toTxOutBytes st1` | one more layer, values written with the state after the block; no `upgradeTables` (the read-era decode is the upgrade) |
| `read`, `readRange`, `readAll` | `implRead`, `implReadRange`, `implReadAll` (:304-379) | layers newest first, then one `get_many` on the pinned version; ranges merge the folded layers with the version's `range_after` pages; decoded with `fromTxOutBytes` in the reading state's era |
| `takeHandleSnapshot` | LSM saves into its session (:381-392) | the in-memory `tables` file from the merged layers and version (`sqlite_take_handle_snapshot`), so either node restores it |
| `openStateRefFromSnapshot` | LSM `loadSnapshot` (:542-591); in-memory `loadSnapshot` (V2/InMemory.hs:227-275) | `restore_snapshot_into_store` (M7.6.4e), failures returned unchanged, then a handle on the restored version |
| `createAndPopulateStateRefFromGenesis` | `tableFromValuesMK` (:593-614) | an emptied store (fresh load) holding the genesis UTxO at the genesis label |
| `mkResources` | LSM's (:701-720) | `SqliteArgs.mk_resources(tracer, ledger_dir)`: `StateStore.open(<db>/ledger)`; the ChainDB passes the directory (gap entry "a backend gets the LedgerDB's directory") |
| `compact_to` (vibe-only) | none | the anchor's layers folded and `try_commit`-ed at the anchor's tip and the next generation; the anchor's descendants move onto the new version; a busy store skips the fold |

`NodeConfig.ledger_db_backend` selects it (`"sqlite"`; `"in-memory"` stays the default
until m7.int.c2 makes the sqlite one the preview boot's).

**Verification.** `storage/ledger_db_v2/test_sqlite_handle.py`: the kit's new handle checks
(`run_handle_kit`, eight random scripts plus a held handle across twelve folds) against
the in-memory backend; through `SqliteArgs`, `initialize` over the devnet chain loads the
same snapshot as the in-memory backend, reaches db-analyser's 1812 header state (from 1812,
and replaying from 1293 with folds) and gives the same `GetUTxOWhole` digest; a damaged
temporary snapshot is skipped and deleted alike; an exception inside a restore leaves the
store's version; a snapshot of a restored handle is db-analyser's files byte for byte.
`node/test_node_boot.py`: the whole node (the real threads, no peers, no forging) on each
backend serves a local chain-sync client (the intersection at Origin, the initial
rollback, the first block under `tag 24`), stops on `SIGTERM` with status 0, writes the
`clean` marker and leaves no task pending.

**Left.** The sqlite backend as the preview default (m7.int.c2); the account maps in the
fold's commit and the shared pin registry (VNODE-597); ~~the legacy ChainDB and its tools
(the later steps of 6.9d)~~ (deleted in step 4, next section).

### ChainDB cutover (6.9): the legacy storage deleted and the gates closed (6.9d step 4, VNODE-566)

Step 4 ends the cutover. The node has run on the ported ChainDB since step 3; step 4 moves
the last non-node users onto it, deletes the legacy storage with the tests that only it
had, and turns the six C2 gates into plain passing tests. What the node does now, end to
end:

```mermaid
flowchart LR
    subgraph boot["boot (node/run.py _open_node)"]
        O["open_chain_db<br/>openChainDB, Node.hs:850-883"] --> I["openDBInternal<br/>ImmutableDB, VolatileDB,<br/>LedgerDB initialize"]
        I --> S["initialChainSelection<br/>ChainSel.hs:115-180"]
        S --> BG["launchBgTasks<br/>addBlockRunner, copy, GC,<br/>snapshotRunner, watcher"]
    end
    P["block-fetch client<br/>and forge"] -- "addBlockAsync" --> BG
    BG --> SRV["servers: chain-sync,<br/>block-fetch, N2C"]
```

| Piece | Haskell | Vibe since step 4 |
|---|---|---|
| Boot | `openChainDB` (Node.hs:850-883) over `openDBInternal` (ChainDB/Impl.hs) | `node/chain_db_open.open_chain_db`; no legacy start-up path is left |
| Ledger state on start | LedgerDB `initialize`, `tryNewestFirst` (LedgerDB/API.hs:532-658) | `ledger_db/api.py` `initialize`; the nonces are the `ChainDepState` of its states (no nonce cache, no `cred_stakes` replay) |
| Initial chain | `initialChainSelection` (ChainSel.hs:115-180) | `chain_db/chain_sel.py` (the greedy legacy walk is deleted) |
| Block path | `addBlockAsync`, `chainSelSync` (ChainSel.hs:433-457) | the block processors and the forge (step 2) |
| Copy and GC | `copyToImmutableDB` (Background.hs:184-224), `garbageCollectBlocks` with `gcDelay` 60 s (Args.hs:105-139) | `chain_db/background.py`, linked threads |
| Servers | `aChainSyncServer`, `aBlockFetchServer`, the N2C apps | the ported follower and iterators (step 3) |
| Kill-cycle checker | none (a devnet harness) | `vibe.tools.devnet.killcheck` over `open_chain_db_internal` (no background threads, `ValidateAll`), reporting the `ledger/` snapshots and the `InitLog` of the reopen |
| Block differential sink | db-analyser, e5's `apply_block` | `blockdiff.ChainSelSink`, the node's ChainDB over the real ledgers |

**Deleted.** The legacy storage: `storage/chaindb.py`, `storage/ledger.py`,
`storage/ledger_seq.py`, `storage/chain_follower.py`, `node/ledger_updater.py`,
`node/kernel.py`, `sync/replay.py`, the whole `vibe.core.storage` package, and the dead
`consensus/shelley/select_view_bridge.py` and `consensus/journal.py`. The nonce cache's
`PraosState.save`/`load` and `PERSIST_FILENAME`; `chain_blocks`' legacy `add` helpers;
`blockdiff.LegacyChainDBSink`; the library sink's envelope-only ledger stand-in;
`c2_cutover_manifest.toml` with its growth guard (the gates keep the lists inline); the 23
`m7.6.9` strict xfails of `tests/conformance/divergences/conformance.toml`; the stale
entries of the serialization ratchet, the layout allowlist and the evidence gate.

**Deleted tests and their ported equivalents.** Every Haskell-observable check of a
deleted test has a ported equivalent that runs the node's code against Haskell:

| Deleted | Ported equivalent |
|---|---|
| the legacy ChainDB tests (`storage/test_chaindb*`, `tests/unit/test_chaindb*`) | `storage/chain_db/` (`test_chain_sel`, `test_chain_sel_cardano`, `test_impl`, `test_follower`, `test_query`), `tests/conformance/storage/test_chaindb_*_traces`, the chain-selection differential (forks and live captures against Haskell) |
| `storage/test_chaindb_sigkill.py` | `storage/test_killcheck.py::test_sigkill_never_loses_an_added_block` (the child, `chain_db_sigkill_child.py`, adds through `open_chain_db`) |
| the nonce tests (`test_chaindb_nonce`, `test_praos_state*`, `test_praos_long_walk`) | `test_praos_chain_dep_state.py`, `test_ext_ledger_tick_apply.py`, `test_chain_sel_cardano.py` (ends in Haskell's `PraosState`), and the block differential's `ExtLedgerState` byte match |
| the LedgerDB, `LedgerSeq` and replay tests, `test_cred_stakes_rollback` | `storage/ledger_db_v2/` (`test_initialize`, `test_v2_ledger_seq`, `test_v2_forker`) and `storage/ledger_db_snapshots/` |
| the chain follower tests | `storage/chain_db/test_follower.py` |
| `test_select_view_bridge.py` | `test_chain_sel_cardano.py`, `tests/conformance/consensus/test_hfc_chain_order_vectors.py`, `test_chain_order_vectors.py` |
| the legacy chain-sync header wrapper case | the golden adapters `cardano/n2n/Header` and `SerialisedHeader` |
| the legacy copy-failure cases | `chain_db/test_impl.py::test_a_failing_background_thread_reaches_the_registry_owner`, `node/test_storage_failure_exit.py::test_a_linked_runner_fs_error_is_classified_as_haskell_does` |
| the graceful-shutdown reopen | the `test_impl.py` reopen tests and `test_killcheck.py`'s restart tests |
| the kernel delegation cases | `tests/conformance/test_deleg_pool_matches_haskell.py` |
| `test_storage_interfaces.py` | none needed: it checked the deleted `vibe.core.storage` abstraction, which has no Haskell counterpart |

**Verification.**

| Test | What it checks |
|---|---|
| `storage/chain_db/test_c2_cutover_manifest.py` | All six gates pass with no xfail marker: no product file imports a legacy module, uses a legacy attribute or names a legacy file; the boot goes through `open_chain_db`; the forge leads from the LedgerDB; no nonce cache. The scanners' self-tests check that each gate fails on a planted use. |
| `storage/test_killcheck.py` | Over a database the child process writes through `open_chain_db` (a small `volMaxBlocksPerFile` and no `gcDelay`, so blocks reach the ImmutableDB): the process-kill invariant, the power-loss cut and bad-block cases, the lost-block report, and the `InitLog` (`replay_from`, the replayed blocks, the invalid snapshots). The slow case SIGKILLs the child 20 times. |
| `tests/conformance/differential/block/test_block_differential.py::test_chain_sel_sink_ledger_state_matches_db_analyser` | The node's ChainDB, after the devnet chain, holds db-analyser's `ExtLedgerState` byte for byte at slots 671, 1293 and 1812. |
| `tests/conformance/differential/chainsel/test_chainsel_differential.py`, `test_chainsel_live_capture.py` | `ChainSelSink` gives Haskell's tip and invalid set on every kind, `body_swap` included (CDB-01, CDB-08 closed), and since M7.0.11f Haskell's chain-selection trace events and `written` flag after every block (`IgnoreBlockOlderThanImmTip`, `IgnoreBlockAlreadyInVolatileDB`, `StoreButDontChange`, the switches, `InvalidBlock` with its error); restarted after each of the 380 scenarios, it gives Haskell's post-restart tip, current chain and invalid set (`chaindb_reopen`, M7.6.6d), the 73 restarts that pick the other equal-length tip included. |
| `node/test_node_boot.py` | The whole node boots through `open_chain_db`, ignores planted legacy files, serves a local chain-sync client and stops cleanly. |

**The M7.0.14 regression (condition 3).** The power-loss run at seed 1414 wedged the legacy
relay at block 744. Over a copy of that run's database, the step-4 killcheck
(`--mode power-loss`, `open_chain_db_internal`) reopens the ImmutableDB at slot 22821
(block 743), replays the ledger from genesis over the 744 stored blocks, and restores the
chain through block 748 (slot 22894, hash `89549502...`) with block 744 `ed2cd84a...` over
its same-slot sibling `d302fcec...`, as Haskell's `initialChainSelection` would. The verdict
is a pass: only block 749 (slot 22918) is lost, which was never fsynced. The two legacy
defects are rows of the milestones table: the greedy initial selection (closed by
deletion) and the FindIntersect anchor (fixed for the PeerManager, owned by M7.7.12c).

**Limits.** RUN-M1 (a fork switch after a restart computes Haskell's nonce) stays open:
there is no offline post-restart fork-switch nonce test, and the live check is the
M7.0.14 rerun's. The devnet checks of M7.6.4c and M7.6.7b (an 11.2.4 node's `db/` opened in
place, the snapshot cadence against a running node, the kill-cycle restart with more than k
volatile blocks) and the M7.0.14 50-cycle rerun at seed 1414 need the devnet and are rows
of the milestones table. `sync/mithril.py`'s readers are no longer called by the node;
M7.4.26 deleted the positional stake, delegation and protocol-parameter reads and the
anchor marker, M7.3.14b deleted the nonce bootstrap, and `bootstrap_ext_ledger_state` goes
with M7.8.18.
