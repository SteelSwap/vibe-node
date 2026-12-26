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
| `Shelley.Ledger.Mempool`, `HardFork.Combinator.Mempool`, `HardFork.Combinator.InjectTxs` | the Cardano/Conway `LedgerSupportsMempool` instance and HFC dispatch | `vibe.cardano.mempool.node_ledger` (`txId`, `txWireSize`; fails closed until 8.9); HFC `apply_tx`, `tx_measure_phase1`/`tx_measure_phase2` in `vibe.cardano.consensus.hardfork.combinator.mempool`, `matchTx` and the `GenTx` codec registry in `...combinator.inject_txs`, the Cardano measure injections in `...hardfork.cardano.can_hard_fork` (library, 8.9a) | 8.7c, 8.9 |
| `NodeKernel.getMempoolReader` / `getMempoolWriter` | the mempool as seen by N2N TxSubmission | `vibe.cardano.node.kernel_api` (contract), `vibe.cardano.mempool.tx_submission` | 8.0b → 8.7b, wired 8.7c |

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
Three library modules, used by the 8.7 mempool and the 8.9 Conway instance. Since 8.7c the node's mempool computes its capacity with them; until 8.9 its unit comes from the configured protocol parameters, not the ledger state at the tip (MEMP-6).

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
Four modules port `Mempool.Impl.Common`, `Update`, `Query` and `Init` function by function, for any block type. Each docstring names its Haskell function and lines. Since 8.7c they are the node's mempool (below); the pre-M7 `vibe.cardano.mempool.mempool` is deleted.

| Haskell | vibe | Notes |
|---|---|---|
| `Impl.Common`: `InternalState`, `ValidatedTxWithDiffs`, `MempoolEnv`, `LedgerInterface`, `MempoolLedgerDBView`, `initMempoolEnv`, `tickLedgerState`, `validateNewTransaction`, `revalidateTxsFor`, `revalidateTxsFor'`, `computeSnapshot`, `snapshotFromIS`, `snapshotFromTxSeq`, `TraceEventMempool` | `vibe.cardano.mempool.internal_state` | the block's class instances travel as one `MempoolInstances` object; the monad's clock is a `MempoolClock` (wall clock in the node, simulated in tests) |
| `Update`: `implAddTx`, `doAddTx`, `pureTryAddTx`, `implRemoveTxsEvenIfValid`, `implSyncWithLedger`, `syncDeltaCap` = 256, `syncMaxIters` = 8 | `vibe.cardano.mempool.update` | two FIFO `MVar ()` (`FifoMVar.with_mvar`, first come first served like GHC's `MVar`); the state is one `TMVar` taken with `withTMVarAnd`; all are masked brackets since 8.7c |
| `Query.implGetSnapshotFor` | `vibe.cardano.mempool.query` | reuses the cached input values when only the slot differs |
| `Init`: `openMempool`, `openMempoolWithoutSyncThread`, `mkMempool`, `forkSyncStateOnTipPointChange` | `vibe.cardano.mempool.init` | `MempoolImpl` is the `Mempool` record; the sync watcher is a `fork_linked_watcher` on the LedgerDB tip |
| `Util.STM`: `withTMVar`, `withTMVarAnd`; stm's `TMVar`, `check` | `vibe.core.stm` (additions) | `BLOCKING` lets a transaction `retry` without the default 1000-attempt limit; a masked `retry` is interruptible (8.7c) |
| GHC `mask_`, io-classes `generalBracket` | `vibe.core.resource_registry.masked`, `general_bracket` (8.7c) | a throw to a masked thread waits for the unmask or an interruptible wait |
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

**Verified against Haskell.** A new exporter image, `vibe-node/mempool-traces:11.2.4-m787a` (`infra/ledger-oracle/mempool-traces`, README "Mempool traces"), runs ouroboros-consensus 5.5.0.0's own mempool (`openMempoolWithoutSyncThread`) over the mock UTxO ledger and consensus-test's mocked LedgerDB, in `IOSim`, on 60 scripts (2,365 steps: production and test adds from local and remote, removals, ledger moves, syncs, snapshots, `getSnapshotFor`, capacity, capacity overrides, size limits, soft and hard timeouts, a blocked production add). `tests/conformance/test_mempool_traces.py` replays every step on the Python port and requires every result, every trace event in order, every snapshot field and the tx bytes to equal Haskell's (`python -m vibe.tools.oracle.mempool_trace_vectors` regenerates the vectors; `--check` compares). The concurrent paths a script cannot reach (a production add blocking on its retry guard, the FIFO order and the local client's priority, the sync's off-lock delta loop, its retries when the tip moves, when a removal races it or when the forker cannot be opened, the capacity-change trace, the forker swap, the watcher) are unit tests in `packages/vibe-cardano/tests/mempool/test_mempool_impl.py`, each citing the Haskell lines it derives from, plus a Hypothesis port of `prop_Mempool_timeout`. `test_mempool_fairness.py` ports consensus-test's `Mempool.Fairness` (small vs large txs within 20%); it fails without the FIFOs. **Not yet verified:** the Cardano instance (8.9); `TraceMempoolCapacityChanged` and `TraceMempoolTipMovedBetweenSTMBlocks` never occur over the mock ledger, so those are checked against the Haskell code only. Deviations are in the [mempool gap entries](../../specs/gaps/mempool.md#mempool-the-hard-timeout-is-checked-after-validation-not-enforced-by-interruption).

## TxSubmission's reader and writer (M7.8.7b)
`vibe.cardano.mempool.tx_submission` ports the "TxSubmission integration" section of `Ouroboros.Consensus.NodeKernel` (NodeKernel.hs:576-634, ouroboros-consensus 5.5.0.0), and `vibe.cardano.node.kernel_api.get_mempool_reader(mempool, inst, registry)` / `get_mempool_writer(mempool, inst, registry)` return its two adapters. Both are generic: `inst` carries the block's `txForgetValidated`, `txId` and `txWireSize` (`TxSubmissionInstances`). The node gives them the Cardano ones (M7.8.7c, below).

| Haskell | vibe | Notes |
|---|---|---|
| `getMempoolReader`: `mempoolZeroIdx = zeroTicketNo`, `mempoolGetSnapshot = convertSnapshot <$> getSnapshot mempool` | `MempoolReader`, `MempoolReaderSnapshot` | `mempoolTxIdsAfter` gives `(txId, ticket, txWireSize)` of each `snapshotTxsAfter` entry; lookups and `snapshotHasTx` are passed through. NodeToNode.hs maps `txForgetValidated` over it (`map_tx_submission_mempool_reader`). `mempool_get_snapshot` is a coroutine since 8.7c: a read that must wait runs in a registry thread (`atomically_off_loop`) |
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
* the reader waits for a writer holding the state (Init.hs:116), and since 8.7c another coroutine keeps running meanwhile; cancelling the waiting read ends its thread.

**Not verified here:** the Cardano instance (M7.8.9). Deviations: [adds in a registry thread](../../specs/gaps/mempool.md#mempool-txsubmission-adds-run-in-a-registry-thread-not-in-the-inbounds-own-thread), and [a read that must wait runs in a registry thread](../../specs/gaps/mempool.md#mempool-a-mempool-read-that-must-wait-runs-in-a-registry-thread-off-the-event-loop).

**Decisions (Elder, 2026-12-25).** When M7.8.7c opens the M7 mempool in the node, it **fails closed**: it rejects every transaction until the Cardano instance, M7.8.9 (VNODE-573), lands. This replaces the rework plan's rule that the node rejects nothing before the validation cutover. The TxSubmission reader becomes awaitable, and the registry gains a public masked-section API for the mempool's locks. See the [gap entry](../../specs/gaps/mempool.md#mempool-the-m7-mempool-fails-closed-in-the-node-until-the-cardano-instance-lands).

## The mempool in the node (M7.8.7c)
`run.py` opens the M7 mempool in `_start_node_threads` with `vibe.cardano.mempool.node_ledger.open_node_mempool(threads.registry, ...)`: `openMempool` with the node's registry, so the sync watcher (`Mempool.syncStateOnTipPointChange`) is a linked watcher whose failure takes the node down, as `initNodeKernel` does (NodeKernel.hs:499-506, Init.hs:54-82). The N2N responder bundle and the N2C servers then use it:

| Haskell | vibe | Notes |
|---|---|---|
| the Cardano `HasTxId`, `txWireSize`, `txForgetValidated` | `node_ledger.CardanoTxSubmissionInstances` | the interim wire `GenTxId` (body hash); `txWireSize` = HFC 2 bytes + CBOR-in-CBOR (Byron: payload + 2) |
| the Cardano `LedgerSupportsMempool`, `TxLimits` | `node_ledger.FailClosedCardanoMempool` | `txMeasurePhase1` rejects every tx (`MempoolFailClosed`); no ledger tables |
| `chainDBLedgerInterface` | `node_ledger.InterimNodeLedger` | a `TVar` at `Origin` that nothing writes: the slot stays 0 (MEMP-3, RUN-M2 open until 8.9) |
| `NodeToNode.hs:364-374`: the V1 inbound's reader and writer | `node.miniprotocol_bundle` | `map_tx_submission_mempool_reader(txForgetValidated, get_mempool_reader(...))`, `get_mempool_writer(...)`, over a registry of the connection's own |
| `localTxSubmissionServer`: `addLocalTxs` | `consensus/miniprotocol/local_tx_submission/server.py` (M7.8.10, was `node_ledger.submit_local_tx`) | the add runs in a registry thread; the reject is `encodeNodeToClient` of the `ApplyTxErr`, and a fail-closed refusal gets no reply (`node_ledger.MempoolFailClosedNoReply`); see [N2C](miniprotocols-n2c.md#wired-into-the-node-m7810b) |
| `localTxMonitorServer` | `consensus/miniprotocol/local_tx_monitor/server.py` (M7.8.11a, was `node_ledger.TxMonitorSession`) | acquire = capacity and snapshot in one read, slot = `snapshotSlotNo`; `NextTx`, `HasTx`, `GetSizes` on the acquired snapshot, `GetMeasures` on the remaining cursor, `AwaitAcquire` until `not isSameSnapshot`; see [N2C](miniprotocols-n2c.md#localtxmonitor-server-m7811a) |

```mermaid
flowchart LR
  subgraph node registry
    W["sync watcher<br/>(linked)"]
  end
  IL["InterimNodeLedger<br/>(TVar at Origin)"] -- "tip point" --> W
  W -- "implSyncWithLedger" --> MP["MempoolImpl<br/>(FailClosedCardanoMempool)"]
  subgraph per N2N connection
    IN["V1 inbound"] -- "await mempool_get_snapshot" --> RD["reader"]
    IN -- "mempool_add_txs" --> WR["writer"]
  end
  RD --> MP
  WR -- "add_tx remote (thread)" --> MP
  subgraph per N2C connection
    LTS["LocalTxSubmission"] -- "add_tx local (thread)" --> MP
    LTM["LocalTxMonitor"] -- "acquire" --> MP
  end
  MP -- "MempoolTxRejected (every tx)" --> WR
```

**Verified against Haskell.** `packages/vibe-cardano/tests/mempool/test_mempool_node_wiring.py`:

* the node's `txId` of each Shelley-based `GenTx` golden of `CardanoNodeToNodeVersion2` is its `GenTxId` golden, and every era's `txWireSize` is the golden's length; `wrapCBORinCBOROverhead` at each CBOR head size;
* the twelve m7.0.10b devnet submissions (`tests/conformance/vectors/ledger/n2c_submit.jsonl`): the node's id is the recorded body hash, and 11.2.4's `gentx_txid` where it decoded the tx;
* failing closed: every golden and every devnet submission is rejected, remote and local, over N2N (a full V1 inbound session over the Cardano codec that ends at `MsgDone` with no error) and N2C, and the snapshot stays empty;
* with a test-only instance that accepts every tx, `snapshotHasTx`, the reader's `mempoolHasTx` and LocalTxMonitor's `HasTx` (through the M7.8.11a server and codec) find the Conway golden by its golden id, `NextTx` and `GetSizes` report it, and the monitor answers from the acquired snapshot;
* the watcher, over a test-driven ledger `TVar`: slot 0 at `Origin`, tip slot + 1 after a tip change, `TraceMempoolSynced` per sync and `TraceMempoolSyncNotNeeded` when nothing changed; its failure reaches the registry's owner;
* the bundle hands the inbound the node's reader and writer over its own registry, closed when the server ends.

The masked locks: `packages/vibe-core/tests/test_masked_sections.py` (`mask_`, interruptible masked `retry`, `generalBracket`'s exit cases and masking states) and `packages/vibe-cardano/tests/mempool/test_mempool_masked_locks.py` throw `AsyncCancelled` at every bytecode of `with_tmvar_and`, `with_mvar` and a whole remote and local `addTx`, and require the state `TMVar` full and both FIFOs free after every run. Deviations: [fails closed](../../specs/gaps/mempool.md#mempool-the-m7-mempool-fails-closed-in-the-node-until-the-cardano-instance-lands), [does not follow the LedgerDB tip yet](../../specs/gaps/mempool.md#mempool-the-nodes-mempool-does-not-follow-the-ledgerdb-tip-yet), [masked brackets survive one throw](../../specs/gaps/mempool.md#mempool-the-state-and-fifo-locks-are-masked-brackets-that-survive-one-throw-not-two).

**Pending (devnet):** with two Haskell 11.2.4 nodes on the `conway` profile, vibe pulls their transactions over N2N and rejects them with no disconnect and no mux error; `cardano-cli conway transaction submit` to vibe is rejected; keep-alive and chain-sync of the other peers do not stall. `MsgAcquired`'s slot will be 0, not the tip slot + 1, until M7.8.9.

## The Conway LedgerSupportsMempool instance (M7.8.9b)

`vibe.cardano.consensus.shelley.mempool`, the module of `Ouroboros.Consensus.Shelley.Ledger.Mempool` that already held the 8.3 measures, now holds the rest of the Conway instance of `ShelleyBlock`. It runs over M7.4.21's ledger API (`vibe.cardano.ledger.api.mempool`) and calls it the way `applyShelleyTx` and `reapplyShelleyTx` do. Ticking, `getTip` and the hard-fork dispatch belong to 8.9c, and the node wiring to 8.9d. The node still runs the fail-closed interim instance of 8.7c.

| Haskell (ouroboros-consensus 88ae3dbc) | vibe | Notes |
|---|---|---|
| `GenTx (ShelleyBlock proto era) = ShelleyTx !TxId !(Tx TopTx era)`, `mkShelleyTx` (Mempool.hs:135-140, 226-230) | `serialization.gentx.GenTx` at era 6, `mk_shelley_tx` | the HFC `NS` tag is folded into the value |
| `ShelleyValidatedTx !TxId !(ValidatedTx era)`, its `Eq` on the txid, `mkShelleyValidatedTx` (:144-167, 232-239) | `ShelleyValidatedTx(tx_id, vtx)`, `mk_shelley_validated_tx` | frozen; `__eq__` and `__hash__` use `tx_id` only |
| `applyShelleyTx` (:305-341): `stowLedgerTables`, `mkMempoolEnv`/`mkMempoolState`, `applyShelleyBasedTx`, `theLedgerLens`, `unstowLedgerTables`, `calculateDifference`, `trackingToDiffs` | `ConwayLedgerSupportsMempool.apply_tx` | `ValuesMK` in, `DiffMK` out (`storage.ledger_db.diff.diff`) |
| `reapplyShelleyTx` (:343-372): `SL.reapplyValidatedTx` | `reapply_tx` | `ValuesMK` out |
| `reapplyTxs` class default (SupportsMempool.hs:184-201) | `reapply_txs` | a left fold; the invalidated come out newest first; the tables are forgotten |
| `applyAlonzoBasedTx` (Eras.hs:233-275) | `apply_alonzo_based_tx` | `DoNotIntervene` sets `Phase2Valid` first; on `isIncorrectClaimedFlag` it applies again with `Phase2Invalid` |
| `isIncorrectClaimedFlag @ConwayEra` (Eras.hs:338-352) | `is_incorrect_claimed_flag` | true only for a single `ConwayUtxowFailure (UtxoFailure (UtxosFailure (ValidationTagMismatch _ _)))` |
| `txMeasureAlonzo` with `V.Validation` and `runValidation` (:376-396, 635-668) | `tx_measure_alonzo`, `Validation`, `lift_a2`, `run_validation` | both errors are kept, in order: `MaxTxSizeUTxO` then `ExUnitsTooBigUTxO` |
| `txMeasureRefScripts` (:755-786) | `tx_measure_ref_scripts` | `txNonDistinctRefScriptsSize` over the `ValuesMK` must be at most 200 KiB, else `ConwayTxRefScriptsSizeTooBig` |
| `wrapCBORinCBOROverhead`, `txWireSize` (:531-549, 893) | `wrap_cbor_in_cbor_overhead`, `tx_wire_size` | the one definition; 8.7c's `node_ledger` imports it |
| `getTransactionKeySets = allInputsTxBodyF` (:219-223) | `get_transaction_key_sets` | spend, collateral and reference inputs |
| `mkMempoolApplyTxError` via `mkEraMkMempoolApplyTxError` (:224; Eras.hs:177-215) | `mk_mempool_apply_tx_error` | Conway: `ConwayMempoolFailure txt`; pre-Conway: `None` (Haskell's `Nothing`) |
| `blockCapacityTxMeasure` (:896) | `block_capacity_tx_measure` | 8.3's `block_capacity_tx_measure_conway` of the ticked pparams |
| `show (ShelleyTxId i)` = `condense` (:302-312) | `show_tx_id` | `txid: TxId {unTxId = SafeHash "<hex>"}`, the soft-timeout text |
| `Forge.hs:78-79` `extractTx (ShelleyValidatedTx _ vtx) = SL.extractValidatedTx vtx` | `forge.block._extract_tx` | `ConwayTx.seg_wit_tx()` of `extract_validated_tx(vtx)` |

```mermaid
flowchart LR
  P1["txMeasurePhase1<br/>(EmptyMK)"] --> K["getTransactionKeySets<br/>+ forker read"]
  K --> D["applyMempoolDiffs<br/>(ValuesMK)"]
  D --> P2["txMeasurePhase2"]
  P2 --> A["applyTx = applyShelleyTx<br/>stow, MEMPOOL/LEDGER, unstow"]
  A -- "DiffMK, ShelleyValidatedTx" --> M["mempool state<br/>(prependMempoolDiffs)"]
  A -. "NotImplementedError<br/>(Plutus, m7.4.9b)" .-> F["MempoolFailClosed"]
```

**Failing closed.** Some ledger rules are not ported yet, and the ledger raises `NotImplementedError` at them: a transaction that provides a Plutus script (m7.4.9b). There the instance raises `ApplyTxErrException(MempoolFailClosed(reason))`, and the reason names the owner. The transaction is not accepted, it gets no made-up ledger error, and the add thread does not crash. The node's LocalTxSubmission encoder already answers `MempoolFailClosed` with no reply. The pre-Conway Shelley-based eras get `PreConwayLedgerSupportsMempool`, which fails closed on every transaction (DEFER-LOW).

**Gov state once per ticked state.** A ticked state loaded through the `StateStore` holds a `StoredPulserGovState`, and a state read from a snapshot holds an `UndecodedGovState`. The ledger API's `typed_gov_state` decodes either with `decode_conway_gov_state`. The instance keeps a one-entry identity cache, so each ticked state is decoded once, not once per transaction, and the states the instance returns already hold the typed value. This folds in the [StoredPulserGovState gap](../../specs/gaps/ledger.md#ledger-the-mempool-reads-a-stored-pulser-gov-state-by-decoding-it-once-per-ticked-state).

**Verified against Haskell (11.2.4, oracle image e4).**

* `tests/conformance/differential/tx/test_tx_corpus_consensus.py` runs the gate corpus through the instance in `pureTryAddTx`'s step order (phase 1, `applyMempoolDiffs` of the transaction's keys, phase 2, `applyTx`) at PV 10 and PV 11:
    * 7,916 decodable non-Plutus cases per PV give Haskell's stage, mempool step, TxId and era-local `ApplyTxError` bytes. This includes the 120 `txMeasure` cases per PV (`MaxTxSizeUTxO`, `ExUnitsTooBigUTxO`, `ConwayTxRefScriptsSizeTooBig`, and the one-byte-over `ref_size_over_by_one`).
    * 244 (PV 10) and 247 (PV 11) frozen post-`applyTx` states match byte for byte: the `DiffMK` applied to the anchor's table and stowed back.
    * `reapplyTx` and `reapplyTxs` of every accepted case give the `applyTx` state.
    * The 430 Plutus cases per PV fail closed, with no wrong verdict. Their Haskell verdicts are strict xfails owned by m7.4.9b.
    * EVID-3: the 20 signed 31-byte pool-metadata-hash registrations are admitted, as Haskell admits them.
    * A `StateStore`-backed state (`StoredPulserGovState`) gives the same verdicts and is decoded once.
* `DoNotIntervene`: `do_not_intervene.jsonl.gz` freezes the oracle's `apply_tx` with `intervene: false` on the 90 decodable is-valid-false cases per PV. vibe matches all 60 non-Plutus cases per PV, and `mut_is_valid_false` flips from rejected to accepted. The 30 `plutus_is_valid_false` cases are a strict xfail owned by m7.4.9b.
* `tests/conformance/test_ledger_apply_tx_vectors.py::test_vibe_mempool_instance_gives_the_haskell_verdicts`: the 500 EVID-6 devnet submissions give the same verdict, at the same stage, with the same `err_cbor`.
* `ConwayMempoolFailure`: each of the frozen single-constructor rejections (`[[7, text]]`) equals the instance's `mk_mempool_apply_tx_error` of the same text, byte for byte.
* `packages/vibe-cardano/tests/consensus/test_shelley_mempool_instance.py` covers the `Validation` order, `isIncorrectClaimedFlag` on constructed errors, the intervene arms, the fail-closed arm, `show_tx_id`, the head sizes of `wrapCBORinCBOROverhead`, and the table operations.
* `packages/vibe-cardano/tests/forge/test_block.py::test_forge_takes_typed_shelley_validated_txs`: a Haskell-written preview block forged again from `ShelleyValidatedTx`s gives the same body, size and hash.

Deviations: [Plutus and pre-Conway fail closed](../../specs/gaps/mempool.md#mempool-the-conway-instance-fails-closed-where-the-ledger-is-not-ported), [`txWireSize` of the re-encoding](../../specs/gaps/mempool.md#mempool-txwiresize-is-the-re-encodings-size-the-interim-node-instance-uses-the-bytes).

## Test Strategy
The contract is checked field by field against the vendored Haskell records. 8.3 is checked against a live 11.2.4 node's `capacityInBytes` and the ported Haskell properties (section above). The generic mempool (8.7a) is replayed against Haskell's own mempool over the mock ledger and checked against ports of Haskell's mempool tests (section above); TxSubmission's reader and writer (8.7b) are checked over the same Haskell scripts, and the node wiring (8.7c) against the consensus goldens and the m7.0.10b devnet run (sections above). The Conway instance (8.9b) is verified against the 11.2.4 oracle on the gate corpus and the EVID-6 vectors (section above). The node-level Cardano mempool (8.9d) is to be verified by the tx differential (m7.0.9): its `mempool` sink runs `MempoolImpl` over the fail-closed ledger on every decodable mutation and corpus kind, each pair a strict xfail owned by M7.8.9 in `tests/conformance/divergences/mempool-forge.toml` (see the [Testing Guide](../../reference/testing.md#tx-differential-m709)). `FakeMempool` (allow-list) in `vibe.cardano.testing.fakes.mempool` is for consumer unit tests only and never counts as Haskell verification.

## Phase Assignment
**Implementation Phase:** 4; repaired in M7 (lane M7.8b).
