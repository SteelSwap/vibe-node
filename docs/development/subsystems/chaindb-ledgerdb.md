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
  returning a consistent snapshot; a field of type `m a`, or an `STM` field
  that waits (`blockWrittenToDisk`, `blockProcessed`), is an `async` method;
  the `withReadOnlyForkerAtPoint` bracket is an async context manager; a pure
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
| 6.3 LedgerDB V2 core | `LedgerDB.V2.{LedgerSeq,Forker,InMemory}`, `LedgerDB.Forker` | `ledger_db/v2/` |
| 6.4 snapshots and replay | `LedgerDB.Snapshots`, `LedgerDB.API.initialize` | `ledger_db/snapshots.py` |
| 6.5 follower and iterator | `ChainDB.Impl.{Follower,Iterator}` | `chain_db/follower.py`, `chain_db/follower_impl.py`, `chain_db/iterator.py`, `chain_db/iterator_impl.py` |
| 6.6 ChainSel | `ChainDB.Impl.ChainSel` | `chain_db/chain_sel.py` |
| 6.7 open, background, query | `ChainDB.Impl`, `.Background`, `.Query`, `.Args` | `chain_db/impl.py`, `background.py`, `query.py` |
| 6.9 cutover | — | the running node uses the new ChainDB; legacy `storage/{chaindb,ledger,ledger_seq,chain_follower}.py` are deleted |

Until 6.9 the running node still uses the legacy `vibe.cardano.storage.chaindb`
and `vibe.cardano.storage.ledger`; the contracts change no runtime behaviour.
Module 6.2 is implemented: `chain_db/chain_diff.py` (all of `Fragment.Diff`) and
`chain_db/paths.py` (all of `ChainDB.Impl.Paths`), on the network `AnchoredFragment`.
They are not called on the live path until ChainSel (6.6) and the cutover (6.9), which
deletes the legacy `ChainDB._compute_chain_diff`, `_walk_chain`, `_best_candidate_from`
and `_is_reachable_from_chain`.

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
