# Mempool

## Overview
Transaction staging area, mirroring Haskell's `Ouroboros.Consensus.Mempool`. The mempool is a **list** of transactions validated strictly in order, starting from the ledger state at the current chain tip (ticked to the next slot). A new transaction is validated against the state after all transactions already in the mempool. There is no eviction and no fee ordering: when the mempool is full, `addTx` **blocks** until there is room, and the forge takes the longest prefix that fits a block. When the chain tip changes, a background watcher revalidates every transaction and drops the ones that became invalid.

## Governing Specs
| Spec Source | Key Sections |
|-------------|-------------|
| ouroboros-consensus mempool docs | See [specs index](../../specs/index.md) |

## Haskell Package Structure
Part of ouroboros-consensus (5.5.0.0 for cardano-node 11.2.4), under `Ouroboros/Consensus/`:

| Haskell module | Role | vibe module | M7 module |
|---|---|---|---|
| `Mempool.API` | the `Mempool` record, results, snapshot, measures, timeouts | `vibe.cardano.mempool.api` (contract) | 8.0b |
| `Ledger.SupportsMempool` | `LedgerSupportsMempool`, `TxLimits`, `TxMeasure`, `ByteSize32` | `vibe.cardano.consensus.ledger.supports_mempool` (contract) | 8.0b |
| `Mempool.TxSeq`, `Mempool.Capacity` | ticketed tx sequence; capacity from the ticked ledger | `vibe.cardano.mempool.{txseq,capacity}` | 8.3 |
| `Mempool.Impl.Common`, `Update`, `Init`, `Query` | `InternalState`, `addTx` with two FIFOs, ledger sync watcher, `getSnapshotFor` | `vibe.cardano.mempool.{internal_state,update,query,init}` | 8.7a (library), 8.7c (node wiring) |
| `Shelley.Ledger.Mempool`, `HardFork.Combinator.Mempool` | the Cardano/Conway `LedgerSupportsMempool` instance and HFC dispatch | (ledger glue) | 8.9 |
| `NodeKernel.getMempoolReader` / `getMempoolWriter` | the mempool as seen by N2N TxSubmission | `vibe.cardano.node.kernel_api` (contract), `vibe.cardano.mempool.tx_submission` | 8.0b → 8.7b |

## Contract (M7.8.0b)
The contract copies the Haskell records and classes field by field, in order; `packages/vibe-cardano/tests/mempool/test_contract_haskell_records.py` checks every field, method, constructor and export against the vendored Haskell sources.

| Haskell (`Mempool.API`) | Python (`vibe.cardano.mempool.api`) | Notes |
|---|---|---|
| `addTx :: AddTxOnBehalfOf -> GenTx blk -> m (MempoolAddTxResult blk)` | `Mempool.add_tx(on_behalf_of, tx)` | blocks until the tx fits; raises `ExnMempoolTimeout` past the hard timeout |
| `removeTxsEvenIfValid :: NonEmpty (GenTxId blk) -> m ()` | `Mempool.remove_txs_even_if_valid(txids)` | used by the forge when its own block is invalid |
| `getSnapshot :: STM m (MempoolSnapshot blk)` | `Mempool.get_snapshot(stm)` | STM read inside the caller's `atomically` |
| `getSnapshotFor :: SlotNo -> TickedLedgerState blk DiffMK -> (... -> m (LedgerTables blk ValuesMK)) -> m (MempoolSnapshot blk)` | `Mempool.get_snapshot_for(slot, ticked, read_tables)` | the forge's view |
| `getCapacity :: STM m (TxMeasure blk)` | `Mempool.get_capacity(stm)` | 2x a block's tx capacity unless overridden |
| `testTryAddTx`, `testSyncWithLedger` | `Mempool.test_try_add_tx`, `Mempool.test_sync_with_ledger` | tests only |
| `MempoolAddTxResult` (`MempoolTxAdded`, `MempoolTxRejected`) | `MempoolTxAdded`, `MempoolTxRejected` | no separate duplicate or capacity errors |
| `MempoolSnapshot` (9 fields) | `MempoolSnapshot` Protocol | `snapshot_partition` takes the block capacity and returns the block part only |
| `MempoolMeasure`, `DiffTimeMeasure` | same names | componentwise `Measure`; no `mmTxEbMeasure` |
| `MempoolTimeoutConfig {soft, hard, capacity}` | `MempoolTimeoutConfig` | defaults `MEMPOOL_TIMEOUT_DEFAULTS` = (1 s, 1.5 s, 5 s) from cardano-node `POM.hs`; on by default |
| `MempoolCapacityBytesOverride`, `MempoolSize` (`Mempool.Capacity`) | same names | |

The Haskell type families (`GenTx blk`, `Validated (GenTx blk)`, `ApplyTxErr blk`, `TxMeasure blk`, ...) become type parameters of the Python Protocols. `Except (ApplyTxErr blk)` results raise `ApplyTxErrException`.

The Leios members of the 11.2.4 sources are NEW (rework plan §7.2) and deliberately absent: `TxEbMeasure`, `txEbMeasure`, `ebCapacityTxMeasure` and `mempoolEbReservation` (`TxLimits`, `SupportsMempool.hs:462-495`), `mmTxEbMeasure` (`MempoolMeasure`, `API.hs:474`) and the endorser-block half of `snapshotPartition` (`API.hs:440-452`). For Conway they change nothing: the endorser-block capacity is zero, the reservation is the identity, and the Haskell forge requires an empty endorser-block part (`NodeKernel/Forge.hs:477-489`).

## TxSeq, capacity and the Conway measure (M7.8.3)
Three library modules, used by the 8.7 mempool and the 8.9 Conway instance. Nothing in the running node calls them yet: the pre-M7 `vibe.cardano.mempool.mempool` keeps its flat byte capacity (`MempoolConfig.capacity_bytes`, 180224 by default) until 8.7 replaces it.

| Haskell | vibe | Notes |
|---|---|---|
| `Mempool.TxSeq` (`TicketNo`, `zeroTicketNo`, `TxTicket`, `TxSeqMeasure`, `TxSeq` with `Empty`/`:>`/`:<`, `lookupByTicketNo`, `splitAfterTicketNo`, `splitAfterTxSize`, `splitAfterTxSizeOn`, `splitAfterTxSizeSpec`, `fromList`, `toList`, `toTuples`, `toSize`) | `vibe.cardano.mempool.txseq` | an immutable tuple with the cached measure, not a finger tree ([kept deviation](../../specs/gaps/mempool.md#mempool-txseq-is-an-ordered-structure-with-cumulative-measures-not-a-finger-tree)); `mempty` has the inverted ticket bounds; `Measure.<=` is the lattice order (`measure_le`) |
| `Mempool.Capacity.computeMempoolCapacity` | `vibe.cardano.mempool.capacity.compute_mempool_capacity` | 2 units by default; an override is rounded up to whole units at `Word32` (down if the sum overflows), at least 1; every component of the measure is multiplied |
| `Shelley.Ledger.Mempool`: `AlonzoMeasure`, `RefScriptSize`, `fixedBlockBodyOverhead`, `perTxOverhead`, `txsMaxBytes`, `txInBlockSize`, `blockCapacityAlonzoMeasure`, `blockCapacityConwayMeasure` | `vibe.cardano.consensus.shelley.mempool` | the Conway `TxMeasure` is `TxMeasure(AlonzoMeasure(bytes, ExUnits), RefScriptSize)`; one unit is `(maxBlockBodySize - 1024, maxBlockExUnits)` and 1 MiB of reference scripts; a tx costs its size plus 4 bytes |

```mermaid
flowchart LR
  PP["ticked ledger PParams"] --> U["one unit = blockCapacityTxMeasure<br/>(maxBlockBodySize - 1024, maxBlockExUnits, 1 MiB)"]
  O["MempoolCapacityBytesOverride<br/>(config.json)"] --> N{"unitCount"}
  U --> N
  N -- "no override" --> N2["2"]
  N -- "x bytes" --> NX["max 1 (ceil (x / unit bytes))<br/>floor if x + unit overflows Word32"]
  N2 --> C["capacity = stimes unitCount unit"]
  NX --> C
  C --> G["getCapacity / LocalTxMonitor GetSizes capacityInBytes<br/>and GetMeasures (every component)"]
```

**Verified against Haskell.** The byte capacity matches `capacityInBytes` from a live cardano-node 11.2.4 (`cardano-cli conway query tx-mempool info`) in twelve cases: the default at the devnet `conway` profile and at preview's `maxBlockBodySize`, and overrides on every branch of `unitCount`. The capture is `python -m vibe.tools.oracle.mempool_capacity_vectors` (a peerless node in a network-less container of the oracle image), the frozen answers are `tests/conformance/vectors/mempool/capacity.json`, and `packages/vibe-cardano/tests/mempool/test_capacity.py` compares. The devnet node's `capacityInBytes` matches too, against its own `query protocol-parameters` (`capacity_devnet.json`, from `infra/ledger-oracle/scripts/mempool_capacity_devnet.sh`). The TxSeq tests port `prop_TxSeq_*` from `Test.Consensus.Mempool`, and the capacity tests port `prop_Mempool_getCapacity`.

**Every component, against `GetMeasures` (M7.8.3b).** The ExUnits and reference-script components are checked against the bytes of a live node's LocalTxMonitor `MsgReplyGetMeasures`, built the way `mkMeasuresMap` builds it (`MiniProtocol/LocalTxMonitor/Server.hs:105-152`) and encoded with vibe's codec. Without an override the node is the frozen m7.8.2a devnet session (`tests/conformance/vectors/network/n2c_sessions.jsonl`, step 2): `transaction_bytes` 129024, `ex_units_memory` 124000000, `ex_units_steps` 40000000000 and `reference_scripts_bytes` 2097152, two units of the `conway` profile's 65536-byte body, `(62000000, 20000000000)` ExUnits and 1 MiB. That session records no protocol parameters, so the test first shows from the repo that they are those of `capacity_devnet.json`: both captures run `init_env.py --profile conway`, the frozen `devnet-conway` genesis carries the same limits, the session's chain comes from `db-synthesizer`, which forges no transactions (`genTxs _ _ _ _ = pure []`), so no governance action can change a parameter, and both nodes report the same `capacityInBytes`. The comparison fails on a capacity that multiplies only the byte size. The override cases come from a live cardano-node 11.2.4 too. `tests/conformance/mempool_oracle/capture_mempool_measures.py`, run with `infra/devnet/devnet-run`, records in one node run per case `MsgReplyGetSizes`, `MsgReplyGetMeasures` and `query protocol-parameters`, with no override (the environment's own configuration and a legacy one) and with overrides of 1, 300000, 2^32 - 64511 and 2^32 - 1 bytes. The last two round down to 66575 and 66576 units, where the reference-script bytes wrap at `Word32` and the ExUnits do not. The frozen answers are `tests/conformance/vectors/mempool/measures_devnet.json` (six cases, captured 2026-12-25), and `test_every_capacity_component_matches_cardano_node` matches every component in all six, the `Word32` wrap included.

```mermaid
flowchart LR
  N2N[TxSubmission inbound] -- "getMempoolWriter: addTxs (remote)" --> MP[Mempool]
  N2C[LocalTxSubmission] -- "addLocalTxs (local)" --> MP
  MP -- "applyTx / reapplyTx" --> L[LedgerSupportsMempool]
  CDB[ChainDB tip changes] -- "sync watcher: revalidate" --> MP
  MP -- "getSnapshotFor + snapshotPartition" --> F[Forge]
  MP -- "getSnapshot" --> LTM[LocalTxMonitor]
  MP -- "getMempoolReader" --> OUT[TxSubmission outbound]
```

## The generic mempool (M7.8.7a)
Four modules port `Mempool.Impl.Common`, `Update`, `Query` and `Init` function by function, for any block type. Each docstring names its Haskell function and lines. The node does not use them yet: wiring them into the node kernel in place of the pre-M7 `vibe.cardano.mempool.mempool` is 8.7c.

| Haskell | vibe | Notes |
|---|---|---|
| `Impl.Common`: `InternalState`, `ValidatedTxWithDiffs`, `MempoolEnv`, `LedgerInterface`, `MempoolLedgerDBView`, `initMempoolEnv`, `tickLedgerState`, `validateNewTransaction`, `revalidateTxsFor`, `revalidateTxsFor'`, `computeSnapshot`, `snapshotFromIS`, `snapshotFromTxSeq`, `TraceEventMempool` | `vibe.cardano.mempool.internal_state` | the block's class instances travel as one `MempoolInstances` object; the monad's clock is a `MempoolClock` (wall clock in the node, simulated in tests) |
| `Update`: `implAddTx`, `doAddTx`, `pureTryAddTx`, `implRemoveTxsEvenIfValid`, `implSyncWithLedger`, `syncDeltaCap` = 256, `syncMaxIters` = 8 | `vibe.cardano.mempool.update` | two FIFO `MVar ()` (`FifoMVar`, first come first served like GHC's `MVar`); the state is one `TMVar` taken with `withTMVarAnd` |
| `Query.implGetSnapshotFor` | `vibe.cardano.mempool.query` | reuses the cached input values when only the slot differs |
| `Init`: `openMempool`, `openMempoolWithoutSyncThread`, `mkMempool`, `forkSyncStateOnTipPointChange` | `vibe.cardano.mempool.init` | `MempoolImpl` is the `Mempool` record; the sync watcher is a `fork_linked_watcher` on the LedgerDB tip |
| `Util.STM`: `withTMVar`, `withTMVarAnd`; stm's `TMVar`, `check` | `vibe.core.stm` (additions) | `BLOCKING` lets a transaction `retry` without the default 1000-attempt limit |
| `unstable-mock-block` UTxO ledger, consensus-test `Mempool.Util` | `vibe.cardano.testing.mock_ledger` (test fixture) | the ledger Haskell's own mempool tests run on; its tx bytes and ids are checked against Haskell's |

```mermaid
flowchart TD
  A["add_tx(remote)"] --> RF["remote FIFO"] --> AF["shared FIFO"]
  L["add_tx(local)"] --> AF
  AF --> T["trace AttemptingAdd; take state TMVar<br/>(retry: wait until the size changes)"]
  T --> P1{"phase-1 measure"}
  P1 -- "error" --> RJ["rejected (ledger)"]
  P1 -- "does not fit" --> W["put back; production: retry, test: None"]
  P1 --> R["read inputs from the forker"]
  R --> P2{"pureTryAddTx: phase 2, overflow,<br/>capacity, timeout capacity"}
  P2 -- "does not fit" --> W
  P2 --> V["applyTx (timed)"]
  V --> TO{"past hard? past soft?"}
  TO -- "hard, remote" --> X["ExnMempoolTimeout"]
  TO -- "hard local / soft" --> SR["rejected: MempoolTxTooSlow"]
  TO -- "in time" --> OK["added: append ticket, prepend diffs"]
```

```mermaid
sequenceDiagram
  participant W as sync watcher
  participant S as state TMVar
  participant DB as LedgerDB view
  W->>DB: tip hash, slot after tip
  W->>S: readTMVar (no lock)
  alt same tip and slot
    W-->>W: TraceMempoolSyncNotNeeded
  else changed
    W->>DB: open forker (error: TipMovedBetweenSTMBlocks, retry)
    W->>W: revalidate all txs off the lock
    loop while delta > 256 and fewer than 8 rounds
      W->>S: readTMVar; stale (tip moved, tx removed)? close forker, retry
      W->>W: reapply txs added since (by ticket)
    end
    W->>S: take (with LedgerDB view in the same transaction)
    W->>W: stale? close, put back, retry; else reapply residual
    W-->>W: TraceMempoolRemoveTxs / CapacityChanged
    W->>S: put new state; swap forker (close old)
  end
```

**Verified against Haskell.** A new exporter image, `vibe-node/mempool-traces:11.2.4-m787a` (`infra/ledger-oracle/mempool-traces`, README "Mempool traces"), runs ouroboros-consensus 5.5.0.0's own mempool (`openMempoolWithoutSyncThread`) over the mock UTxO ledger and consensus-test's mocked LedgerDB, in `IOSim`, on 60 scripts (2,365 steps: production and test adds from local and remote, removals, ledger moves, syncs, snapshots, `getSnapshotFor`, capacity, capacity overrides, size limits, soft and hard timeouts, a blocked production add). `tests/conformance/test_mempool_traces.py` replays every step on the Python port and requires every result, every trace event in order, every snapshot field and the tx bytes to equal Haskell's (`python -m vibe.tools.oracle.mempool_trace_vectors` regenerates the vectors; `--check` compares). The concurrent paths a script cannot reach (a production add blocking on its retry guard, the FIFO order and the local client's priority, the sync's off-lock delta loop, its retries when the tip moves, when a removal races it or when the forker cannot be opened, the capacity-change trace, the forker swap, the watcher) are unit tests in `packages/vibe-cardano/tests/mempool/test_mempool_impl.py`, each citing the Haskell lines it derives from, plus a Hypothesis port of `prop_Mempool_timeout`. `test_mempool_fairness.py` ports consensus-test's `Mempool.Fairness` (small vs large txs within 20%); it fails without the FIFOs. **Not yet verified:** the Cardano instance (8.9) and the node wiring (8.7c); `TraceMempoolCapacityChanged` and `TraceMempoolTipMovedBetweenSTMBlocks` never occur over the mock ledger, so those are checked against the Haskell code only. Deviations are in the [mempool gap entries](../../specs/gaps/mempool.md#mempool-the-hard-timeout-is-checked-after-validation-not-enforced-by-interruption).

## TxSubmission's reader and writer (M7.8.7b)
`vibe.cardano.mempool.tx_submission` ports the "TxSubmission integration" section of `Ouroboros.Consensus.NodeKernel` (NodeKernel.hs:576-634, ouroboros-consensus 5.5.0.0), and `vibe.cardano.node.kernel_api.get_mempool_reader(mempool, inst)` / `get_mempool_writer(mempool, inst, registry)` return its two adapters. Both are generic: `inst` carries the block's `txForgetValidated`, `txId` and `txWireSize` (`TxSubmissionInstances`). No Cardano `GenTxId` is involved. The node does not use them yet (library only); M7.8.7c wires them.

| Haskell | vibe | Notes |
|---|---|---|
| `getMempoolReader`: `mempoolZeroIdx = zeroTicketNo`, `mempoolGetSnapshot = convertSnapshot <$> getSnapshot mempool` | `MempoolReader`, `MempoolReaderSnapshot` | `mempoolTxIdsAfter` gives `(txId, ticket, txWireSize)` of each `snapshotTxsAfter` entry; lookups and `snapshotHasTx` are passed through. NodeToNode.hs maps `txForgetValidated` over it (`map_tx_submission_mempool_reader`) |
| `getMempoolWriter`: `txId`, `mempoolAddTxs = partitionTxIds <$> addTxs mempool txs` | `MempoolWriter`, `partition_tx_ids` | `addTxs` adds for a remote peer, one tx after another; a rejection keeps only its id (`(txid, ())`) |
| the inbound thread itself runs `addTxs` | `call_in_registry_thread` (vibe-only) | each batch runs in a thread of a `ResourceRegistry`, awaited without blocking the event loop |

```mermaid
sequenceDiagram
  participant I as TxSubmission inbound (coroutine)
  participant W as MempoolWriter
  participant R as ResourceRegistry
  participant T as add thread
  participant M as MempoolImpl
  I->>W: mempool_add_txs(txs)
  W->>R: fork_thread (not linked)
  R->>T: start
  T->>M: add_tx(remote) for each tx (FIFOs, may block)
  alt all added or rejected
    T-->>I: results, then partitionTxIds
  else ExnMempoolTimeout (hard limit)
    T-->>I: exception: the inbound ends, the connection goes down
  else the inbound is cancelled (peer gone)
    I->>T: cancel_thread through the registry (AsyncCancelled)
    T->>M: unwinds: state and FIFOs released
    T-->>I: ended; CancelledError propagates
  else the registry closes
    R->>T: cancel_thread (AsyncCancelled)
    T->>M: unwinds: state and FIFOs released
    R-->>I: the inbound is cancelled (CancelledError); other coroutines run on
  end
```

**Verified against Haskell.** `packages/vibe-cardano/tests/mempool/test_mempool_reader_writer.py` replays 8.7a's 60 Haskell scripts (`tests/conformance/vectors/mempool/traces.jsonl`, from `vibe-node/mempool-traces:11.2.4-m787a`, ouroboros-consensus's own mempool over the mock ledger). Every remote production add goes through the writer: 119 added, 227 rejected, once one at a time and once in batches, which checks the `mapM` order. Every one of the 141 `getSnapshot` steps is read through the reader. The writer's partition must equal Haskell's `addTx` results. The reader must give, for every ticket, the `(txId, ticket, txWireSize)` triples, lookups and `snapshotHasTx` answers of Haskell's snapshot. For the mock block the wire size is the measured size Haskell's snapshot records (`Mock/Ledger/Block.hs:636, 644-647, 709-710`, `State.hs:148-155`). Haskell's one blocked remote add (`fill_then_block`) is sent through the writer, must still be blocked after Haskell's trace, and is then cancelled; the cancel must leave both FIFOs free. Further tests, with expectations transcribed from the Haskell code:

* the hard timeout raises `ExnMempoolTimeout` out of `mempoolAddTxs` and stops the batch (Update.hs:284-292, API.hs:360);
* the timeout ends m7.7.6a's V1 inbound running over a real mempool (V1.hs:310-329), after `TraceTxSubmissionCollected` and before `TraceTxSubmissionProcessed`;
* a clean inbound session adds the valid txs, only traces the rejection, and does not fetch a tx the mempool already has (`acknowledgeTxIds`, V1.hs:345-402);
* cancelling two blocked adds (one holding both FIFOs, one queued) frees both FIFOs through the registry, and a second cancel does not end the coroutine before its thread; closing the registry frees them too and cancels only the awaiting coroutine (`CancelledError`), while the event loop and an unrelated coroutine keep running (`closeRegistry` ends only the threads it owns, RR:1312-1359), also when the thread is cancelled before its body runs;
* the reader waits for a writer holding the state (Init.hs:116).

**Not verified here:** the Cardano instance (M7.8.9) and the GenTxId goldens (below). No live behaviour changes, because nothing in the node calls the adapters. Deviations: [adds in a registry thread](../../specs/gaps/mempool.md#mempool-txsubmission-adds-run-in-a-registry-thread-not-in-the-inbounds-own-thread), and [the reader waits on the event loop](../../specs/gaps/mempool.md#mempool-the-txsubmission-reader-waits-on-the-event-loop) (open, to decide before M7.8.7c).

**Decisions (Elder, 2026-12-25).** When M7.8.7c opens the M7 mempool in the node, it **fails closed**: it rejects every transaction until the Cardano instance, M7.8.9 (VNODE-573), lands. This replaces the rework plan's rule that the node rejects nothing before the validation cutover. Owner: M7.8.7c, VNODE-551. The GenTxId goldens of VNODE-551's acceptance move to M7.8.7c or M7.8.9, once the GenTx codecs (M7.1.13) land. See the [gap entry](../../specs/gaps/mempool.md#mempool-the-m7-mempool-fails-closed-in-the-node-until-the-cardano-instance-lands).

## Test Strategy
The contract is checked field by field against the vendored Haskell records. 8.3 is checked against a live 11.2.4 node's `capacityInBytes` and the ported Haskell properties (section above). The generic mempool (8.7a) is replayed against Haskell's own mempool over the mock ledger and checked against ports of Haskell's mempool tests (section above); TxSubmission's reader and writer (8.7b) are checked over the same Haskell scripts (section above). The Cardano instance (8.9) is to be verified against the 11.2.4 oracle (identical verdicts and `ApplyTxErr` bytes). `FakeMempool` (allow-list) in `vibe.cardano.testing.fakes.mempool` is for consumer unit tests only and never counts as Haskell verification.

## Phase Assignment
**Implementation Phase:** 4; repaired in M7 (lane M7.8b).
