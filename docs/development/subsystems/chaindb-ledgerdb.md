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
| 6.3 LedgerDB V2 core | `LedgerDB.V2`, `.V2.{LedgerSeq,Forker,InMemory,Backend}`, `LedgerDB.Forker`, `LedgerDB.Args`, `Ledger.Tables.Diff` | `ledger_db/v2/`, `ledger_db/{forker,args,diff}.py` (merged; not wired into the node) |
| 6.4 snapshots and replay | `LedgerDB.Snapshots`, `LedgerDB.API.initialize` | `ledger_db/snapshots.py` |
| 6.5 follower and iterator | `ChainDB.Impl.{Follower,Iterator}` | `chain_db/follower.py`, `chain_db/iterator.py` |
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

### LedgerDB V2 core (6.3)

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
`initialize`'s replay are module 6.4; `get_header_state_history` needs the
ExtLedgerState header state (m7.3.13). The sqlite UTxO backend of the single
ledger store implements `v2/backend.py`'s seam in a follow-up to PR #200.
