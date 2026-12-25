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
| 6.4 snapshots and replay | `LedgerDB.Snapshots`, `LedgerDB.API.initialize` | `ledger_db/snapshots.py` |
| 6.5 follower and iterator | `ChainDB.Impl.{Follower,Iterator}` | `chain_db/follower.py`, `chain_db/follower_impl.py`, `chain_db/iterator.py`, `chain_db/iterator_impl.py` |
| 6.6 ChainSel | `ChainDB.Impl.ChainSel` | `chain_db/chain_sel.py` |
| 6.7 open, background, query | `ChainDB.Impl`, `.Background`, `.Query`, `.Args` | `chain_db/impl.py`, `background.py`, `query.py` |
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
| `tests/conformance/storage/test_ledger_db_v2_haskell_traces.py` | Haskell's own state-machine traces from plan 0.10b: 376 with valid blocks and 94 with invalid ones (`InvalidBlock` at Haskell's base point, chain unchanged); snapshot commands are not checked until 6.4, so a trace that has them passes as "agreed except snapshots" |

The snapshot actions of the Haskell state machine, `try_take_snapshot` and
`initialize`'s replay are module 6.4; `get_header_state_history` is 6.3b's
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
The `StateRef` operations, `initialize` and replay (part 2) wait for 6.3.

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
