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
| `Shelley.Ledger.Mempool`, `HardFork.Combinator.Mempool`, `HardFork.Combinator.InjectTxs` | the Cardano/Conway `LedgerSupportsMempool` instance and HFC dispatch | `vibe.cardano.mempool.node_ledger` (`txId` = `gentx_id`, `txWireSize` over `gentx.GenTx` since 8.7d; `CardanoMempoolInstances` and `open_node_mempool` over a `LedgerInterface` since 8.9d, [section](#the-cardano-mempool-instance-m789d); the interim fail-closed instance until C2); the HFC `LedgerSupportsMempool`, `TxLimits` and `HasTxId` in `vibe.cardano.consensus.hardfork.combinator.mempool` (8.9a measures, 8.9c the rest), `matchTx` and `rematchValidatedTxs` over the real `GenTx` codecs in `...combinator.inject_txs` (8.9c), the Cardano measure injections in `...hardfork.cardano.can_hard_fork` (library; [hard fork instance](#the-hard-fork-instance-m789a-m789c)) | 8.7c, 8.7d, 8.9b-d |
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

**Decisions (Elder, 2026-12-25).** When M7.8.7c opens the M7 mempool in the node, it **fails closed**: it rejects every transaction until the Cardano instance, M7.8.9 (VNODE-573), lands (it did: see the next section). This replaces the rework plan's rule that the node rejects nothing before the validation cutover. The TxSubmission reader becomes awaitable, and the registry gains a public masked-section API for the mempool's locks. See the [gap entry](../../specs/gaps/mempool.md#mempool-the-nodes-mempool-refuses-per-tx-where-the-ledger-cannot-judge).

## The mempool in the node (M7.8.7c; over the ChainDB's ledger since M7.8.9)
`run.py` opens the M7 mempool in `_start_node_threads` as `initNodeKernel` does (NodeKernel.hs:499-506):

```python
open_node_mempool(
    threads.registry,
    chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, chain_db),
    config.protocol_info.pinfo_config.ledger,      # configLedger
    capacity_override=config.mempool_capacity_override,  # Run.hs:525
    timeout_config=config.mempool_timeout_config,        # Run.hs:411-414
    tracer=_trace_mempool,
)
```

`openMempool` with the node's registry, so the sync watcher (`Mempool.syncStateOnTipPointChange`) is a linked watcher whose failure takes the node down (Init.hs:54-82). The capacity override and the three timeouts come from the configuration file (`MempoolCapacityBytesOverride`, `MempoolTimeoutSoft`/`Hard`/`Capacity`) through `NodeConfig`. The N2N responder bundle and the N2C servers then use it:

| Haskell | vibe | Notes |
|---|---|---|
| the Cardano `HasTxId` | `node_ledger.CardanoTxSubmissionInstances.tx_id` = `gentx.gentx_id` (since 8.7d; the interim wire `GenTxId` before) | `HardForkGenTxId` of the era's `ShelleyTxId` (HardFork/Combinator/Mempool.hs:567-573, Shelley/Ledger/Mempool.hs:255-256): the body hash; `Eq`/`Ord` on the hash only (AcrossEras.hs:449-463) |
| the Cardano `txWireSize`, `txForgetValidated` | `node_ledger.tx_wire_size`, `CardanoTxSubmissionInstances` | HFC 2 bytes (Mempool.hs:314-326) + `wrapCBORinCBOROverhead (tx ^. wireSizeTxF)`, the length of Haskell's re-encoding since 8.7d (Shelley/Ledger/Mempool.hs:531-549; ledger Core.hs:677-690); Byron: payload + 2 (Byron/Ledger/Mempool.hs:150-157) |
| the Cardano `LedgerSupportsMempool`, `TxLimits` | `node_ledger.CARDANO_MEMPOOL_INSTANCES` (`CardanoMempoolInstances`, M7.8.9d) | the HFC instance over Conway's; a tx the ledger cannot judge is refused per tx (`MempoolFailClosed`); a tip vibe cannot tick (before Conway) gives `UnjudgedEraTickedState`, which refuses every tx ([gap](../../specs/gaps/mempool.md#mempool-a-tip-in-an-era-vibe-cannot-tick)). Until M7.8.9: `FailClosedCardanoMempool`, every tx refused |
| `chainDBLedgerInterface` | `internal_state.chain_db_ledger_interface` over the M7 ChainDB (M7.8.7e) | the LedgerDB tip; slot = tip slot + 1. Until M7.8.9: `InterimNodeLedger`, a `TVar` at `Origin`, slot 0 |
| `NodeToNode.hs:345, 373-374`: the V1 inbound's reader and writer | `node.miniprotocol_bundle` | `map_tx_submission_mempool_reader(txForgetValidated, get_mempool_reader(...))`, `get_mempool_writer(...)` with `CARDANO_MEMPOOL_INSTANCES`, over a registry of the connection's own |
| `localTxSubmissionServer`: `addLocalTxs` | `consensus/miniprotocol/local_tx_submission/server.py` (M7.8.10, was `node_ledger.submit_local_tx`) | the add runs in a registry thread; the reject is `encodeNodeToClient` of the `ApplyTxErr` at the agreed block version (`node_codec_local_tx_submission`, NodeToClient.hs:209-213, 242), and a per-tx refusal gets no reply (`node_ledger.MempoolFailClosedNoReply`); see [N2C](miniprotocols-n2c.md#wired-into-the-node-m7810b) |
| `localTxMonitorServer` | `consensus/miniprotocol/local_tx_monitor/server.py` (M7.8.11a, was `node_ledger.TxMonitorSession`) | acquire = capacity and snapshot in one read, slot = `snapshotSlotNo`; `NextTx`, `HasTx`, `GetSizes` on the acquired snapshot, `GetMeasures` on the remaining cursor, `AwaitAcquire` until `not isSameSnapshot`; see [N2C](miniprotocols-n2c.md#localtxmonitor-server-m7811a) |

```mermaid
flowchart LR
  subgraph node registry
    W["sync watcher<br/>(linked)"]
  end
  IL["chain_db_ledger_interface<br/>(LedgerDB tip of the M7 ChainDB)"] -- "tip point" --> W
  W -- "implSyncWithLedger" --> MP["MempoolImpl<br/>(CARDANO_MEMPOOL_INSTANCES)"]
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
  MP -- "MempoolTxAdded / MempoolTxRejected" --> WR
```

**Verified against Haskell (since M7.8.9).**

* `packages/vibe-cardano/tests/network/n2c/test_local_tx_submission_live.py`: the node's ChainDB, its LedgerDB at the state a live 11.2.4 node held (the `1358_db-analyser` snapshot), and `open_node_mempool` as `run.py` calls it. The 12 frames that node received get its answers byte for byte, in its order (`MsgAcceptTx`, two `MsgRejectTx` with its `ApplyTxErr`, nine closes), and the mempool after each is the node's (1 tx, 204 bytes, slot 1359). The N2N writer adds into the same mempool and the reader serves the validated tx with its `txWireSize`. Over the N2C socket: `test_n2c_server_cutover.py`;
* `tests/conformance/differential/tx/test_cardano_mempool.py::test_node_wiring_revalidates_on_a_new_tip`: the linked watcher, over `chain_db_ledger_interface`, revalidates when the ChainDB's tip moves to Haskell's new-tip state: 203 kept and 15 dropped, with Haskell's `ApplyTxErr` bytes;
* `packages/vibe-cardano/tests/mempool/test_mempool_unjudged_era.py`: at the official preview genesis tip (Alonzo) the mempool opens, syncs and refuses per tx, and an override capacity does not divide by zero;
* `packages/vibe-cardano/tests/node/test_entry_point.py`: the configured capacity override and timeouts reach `open_node_mempool`, with the ChainDB's ledger interface and `configLedger`.

**Consumer tests (`packages/vibe-cardano/tests/mempool/test_mempool_node_wiring.py`).** These run over the stand-in ledger and instances of `vibe.cardano.testing.fakes.mempool_ledger` (a fixed tip with no ledger state; the stand-in refuses every tx, or with `accept=True` accepts every tx), never in the node:

* `txId` and `txWireSize` against the goldens and the devnet run: `test_mempool_gentx.py` (M7.8.7d, below);
* refusing: every golden and every devnet submission 11.2.4 decoded is refused, remote and local, over N2N (a full V1 inbound session over the Cardano codec that ends at `MsgDone` with no error; the Byron golden too) and N2C (the Shelley-based ones), and the snapshot stays empty;
* with the stand-in that accepts every tx, `snapshotHasTx`, the reader's `mempoolHasTx` and LocalTxMonitor's `HasTx` (through the M7.8.11a server and codec) find the Conway golden by its golden id, `NextTx` and `GetSizes` report it, and the monitor answers from the acquired snapshot;
* the watcher, over a test-driven ledger `TVar`: slot 0 at `Origin`, tip slot + 1 after a tip change, `TraceMempoolSynced` per sync and `TraceMempoolSyncNotNeeded` when nothing changed; its failure reaches the registry's owner;
* the bundle hands the inbound the node's reader and writer over its own registry, closed when the server ends.

The masked locks: `packages/vibe-core/tests/test_masked_sections.py` (`mask_`, interruptible masked `retry`, `generalBracket`'s exit cases and masking states) and `packages/vibe-cardano/tests/mempool/test_mempool_masked_locks.py` throw `AsyncCancelled` at every bytecode of `with_tmvar_and`, `with_mvar` and a whole remote and local `addTx`, and require the state `TMVar` full and both FIFOs free after every run. Deviations: [fails closed](../../specs/gaps/mempool.md#mempool-the-nodes-mempool-refuses-per-tx-where-the-ledger-cannot-judge), [sees a new LedgerDB tip at the watcher's next re-run](../../specs/gaps/mempool.md#mempool-the-nodes-mempool-sees-a-new-ledgerdb-tip-at-the-watchers-next-re-run), [masked brackets survive one throw](../../specs/gaps/mempool.md#mempool-the-state-and-fifo-locks-are-masked-brackets-that-survive-one-throw-not-two).

**Pending (devnet):** with two Haskell 11.2.4 nodes on the `conway` profile, vibe pulls their transactions over N2N and gives each the ledger's verdict with no disconnect and no mux error; the `cardano-cli conway transaction submit` differential against a running vibe node; keep-alive and chain-sync of the other peers do not stall; the `applyTx` timing gate through `MempoolImpl` (milestones). vibe still relays no transaction: outbound tx-submission is M7.7.11b. A first `applyTx` imports the Conway rule modules, so `run.py` pre-imports them at start; with no bytecode cache the first one took 1.27 s, past the 1 s soft timeout.

## The mempool over the M7 ChainDB (M7.8.7e)
`vibe.cardano.mempool.internal_state.chain_db_ledger_interface(inst, chain_db)` is `chainDBLedgerInterface` (`Mempool/Impl/Common.hs:247-263`), the ledger interface `initNodeKernel` opens the mempool with (`NodeKernel.hs:499-506`). Its STM read is `getCurrentLedger` (`Query.hs:312-314`): the `ExtLedgerState` at the LedgerDB tip, of which the view keeps `ledgerState`. Its forker action is `openReadOnlyForkerAtPoint (SpecificPoint (getTip st))` (`Query.hs:347-352`) at the point of exactly that state, seen through `ledgerStateReadOnlyForker` (`Forker.hs:204-221`), or the `GetForkerError` unchanged when the state has left the LedgerDB meanwhile. The LedgerDB's `ReadOnlyForker` is synchronous (decision C2), so the mempool takes it as it is: no bridge.

```mermaid
sequenceDiagram
  participant CS as ChainSel (addBlockRunner)
  participant LDB as LedgerDB (V2)
  participant W as sync watcher
  participant MP as mempool (implSyncWithLedger)
  CS->>LDB: forkerCommit (new tip)
  W->>LDB: getCurrentLedger (STM read): tip point changed
  W->>MP: implSyncWithLedger
  MP->>LDB: getCurrentLedger: ledgerState st, slot = tip slot + 1
  MP->>LDB: openReadOnlyForkerAtPoint (SpecificPoint (getTip st))
  alt the tip moved in between
    LDB-->>MP: PointNotOnChain / PointTooOld
    MP->>MP: TraceMempoolTipMovedBetweenSTMBlocks, sync again
  else
    LDB-->>MP: forker at st
    MP->>LDB: roforkerReadTables (the txs' inputs)
    MP->>MP: revalidate; TraceMempoolRemoveTxs for the invalid ones
    MP->>MP: commit; swap in the new forker, close the old one
  end
```

It was a library until the mempool cutover: since M7.8.9 the node opens its mempool with `open_node_mempool(registry, chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, <M7 ChainDB>), <HFC LedgerConfig>)`, and `InterimNodeLedger` and the fail-closed instances are deleted. The C2 cutover gate (`packages/vibe-cardano/tests/storage/chain_db/test_c2_cutover_manifest.py::test_gate_node_mempool_over_the_chain_db`) checks the call and that no interim name comes back.

One difference in the STM read: Haskell's `getCurrentLedger` reads a `TVar`, so the watcher's `retry` wakes the moment the tip changes. vibe's LedgerDB publishes its tip in a lock-guarded cell outside `vibe.core.stm`, so that read is not in the watcher's read set. The watcher still wakes at once on a switch: ChainSel sets the cell and, in the same publish, commits `cdbChain`, a `vibe.core.stm` `TVar` whose commit wakes every waiter (measured: an adoption and its sync in under 0.1 s over a real M7 ChainDB). Only a lost-wakeup race is left, in which the watcher reads the old tip and the commit lands before it starts waiting; it then waits for `atomically`'s 1 s re-check ([gap entry](../../specs/gaps/mempool.md#mempool-the-nodes-mempool-sees-a-new-ledgerdb-tip-at-the-watchers-next-re-run)).

**Checked against the Haskell code.** `packages/vibe-cardano/tests/mempool/test_mempool_chain_db_ledger.py` opens a real M7 ChainDB (ImmutableDB and VolatileDB over an in-memory file system, a V2 LedgerDB, ChainSel, `k = 2`) over the storage `TestBlock` carrying mock UTxO transactions, with the mock ledger's `ApplyBlock` (`Mock/Ledger/Block.hs:422-443`), so the mempool runs with `SimpleBlockMempool`, the instance the 60 Haskell mempool traces replay against. Each test cites its Haskell lines:

* the interface: the view's state is `ledgerState` of `getCurrentLedger`, the STM read opens nothing, the forker opens at `SpecificPoint` of that state and reads the LedgerDB's tables, and the same view's action answers `PointNotOnChain` once ChainSel has switched to another fork;
* the watcher, through `openMempool`: after each block ChainSel adopts, the snapshot's slot is the tip slot + 1 and its hash the tip's; the sync opens one forker at the tip's point and swaps it in, closing the old one (`Update.hs:682`); the txs a block invalidates (a conflicting spend, a tx spending that tx's output, a tx the block includes) are dropped in one `TraceMempoolRemoveTxs`, newest first, and the valid ones are kept (the `SyncLedger` postcondition of consensus-test's `Mempool/StateMachine.hs:726-730`); an empty block drops nothing;
* a fork switch between the STM read and the forker open: the sync traces `TraceMempoolTipMovedBetweenSTMBlocks` and starts again at the new tip (`Update.hs:563-579`); `initMempoolEnv` retries without a trace (`Common.hs:304-312`). Checked against the Haskell code only, as 8.7a's sync tests;
* five planted faults (the forker at `VolatileTip`, the point read when the forker opens, the error wrapped as a forker, the `ExtLedgerState` not projected, the forker not projected) each fail one of those checks.

The 60 m7.8.7a traces (`vibe-node/mempool-traces:11.2.4-m787a`) still replay byte for byte. **Not here:** the Cardano end-to-end check (oracle `apply_block`, then `apply_tx`) is 8.9d's; the capacity from the ticked ledger (MEMP-6) is 8.9b/8.9d's; the live swap is M7.8.9's (above).

## The hard-fork GenTx in the mempool and N2N TxSubmission (M7.8.7d)
Since 8.7d the node's mempool, N2N TxSubmission2 and LocalTxMonitor carry the production hard-fork `GenTx`/`GenTxId` of `vibe.cardano.serialization.gentx` (M7.1.13, M7.1.15a, M7.1.13b): the era's ledger transaction decoded in full, its id from the body's original bytes. The interim `WireGenTx`/`WireGenTxId` envelope codec, which read only the envelope and the body hash, is deleted; N2C LocalTxSubmission already decoded with `gentx` (8.10b), so one transaction type now reaches the mempool. Closes SER-13, MEMP-4, CRYPTO-M2 and LTX-MISS-3 (the mempool's `TxId` is the body hash of the production `GenTx`, as `ShelleyTxId` is) and LTX-MISS-2 (the N2N inbound hands the mempool decoded `GenTx`s of the mempool's own type, through 8.7b's reader and writer).

| Haskell (ouroboros-consensus 88ae3dbc) | vibe | Notes |
|---|---|---|
| `TxId (GenTx (HardForkBlock xs))`, `Eq`/`Ord (OneEraGenTxId xs)` (HardFork/Combinator/Mempool.hs:559-575, AcrossEras.hs:449-463) | `gentx.GenTxId` | compared, ordered and hashed by the 32-byte hash, the era ignored (`compareCardanoGenTxId`); Byron ids keep their constructor tag (`byron_tag`) |
| `encodeByronGenTxId`/`decodeByronGenTxId` (Byron/Ledger/Mempool.hs:365-386) | `gentx.encode_gentxid`/`decode_gentxid` | `[0, [tag, hash]]`; needs no Byron ledger codec, so it is ported (folded in) |
| `txId` of the HFC `GenTx` (Mempool.hs:567-573) | `gentx.gentx_id` | Byron: the payload's constructor gives the id's |
| `wireSizeTxF` (cardano-ledger 8af7a3a9 Core.hs:677-690) | `gentx.wire_size_tx` | the length of the era's `toCBOR` (`toCBORForMempoolSubmission` for Alonzo on): a three-item tx counts its is-valid flag |
| `decodeNodeToNode` of `GenTx` (SerialiseNodeToNode.hs:153-158) | `cardano_codec.decode_node_to_node_gentx` | Shelley-based: `gentx.decode_gentx_in_era`; Byron: the `MempoolPayload` envelope, the payload as received and its id (`byronIdTx` etc., Byron/Ledger/Mempool.hs:272-282), held under M7.4.27 |
| `cTxSubmission2Codec` (Network/NodeToNode.hs:488-493) | `cardano_codec_tx_submission2()` | same name and signature; `codec_tx_submission2(encode_gentxid, decode_gentxid, encode_gentx, decode_node_to_node_gentx)` |
| `cTxMonitorCodec` (Network/NodeToClient.hs:224-233) | `default_codec_local_tx_monitor` | defaults `decode_gentx`/`decode_gentxid` and their encoders |

```mermaid
flowchart LR
  P["N2N peer: MsgReplyTxs"] --> D{"decode_node_to_node_gentx<br/>(gentx, era's eraProtVerLow)"}
  D -- "does not decode<br/>(63-byte signature, ...)" --> F["DecoderFailure:<br/>the connection closes"]
  D -- "Shelley-based GenTx" --> W["writer: add_tx remote"]
  D -- "Byron MempoolPayload<br/>(envelope only, M7.4.27)" --> W
  W --> MP["MempoolImpl<br/>txId = gentx_id<br/>txWireSize = HFC + wireSizeTxF"]
  MP -- "MempoolTxRejected<br/>(every tx until 8.9)" --> T["traced; the session goes on"]
```

**Interface kept stable.** `vibe.cardano.mempool.tx_submission.MempoolReader` (`mempool_zero_idx`, `async mempool_get_snapshot`, `mempool_get_snapshot_stm`) and `MempoolReaderSnapshot` (`mempool_tx_ids_after(idx) -> [(txid, ticket, wire_size)]`, `mempool_lookup_tx`, `mempool_has_tx`), reached through `vibe.cardano.node.kernel_api.get_mempool_reader`/`get_mempool_writer` and `map_tx_submission_mempool_reader`, keep their method names and shapes. Only the element types change, from `WireGenTx`/`WireGenTxId` to `gentx.GenTx`/`GenTxId`, and `cardano_codec_tx_submission2` keeps its name and signature, so the outbound swap (7.7.11b) plugs in unchanged.

**Malformed input over N2N.** A `GenTx` that does not decode (a 63-byte signature, a duplicate map key, trailing bytes in the CBOR-in-CBOR) is now a decoder failure of the TxSubmission2 message: the runner raises `DecoderFailure` and the connection closes, as `runPeerWithLimits` and the mux do in Haskell (Driver/Limits.hs:139-141, network-mux Mux.hs:607-621). Before 8.7d vibe decoded the envelope, and the mempool rejected the transaction with no disconnect.

**Verified against Haskell.** `packages/vibe-cardano/tests/mempool/test_mempool_gentx.py`:

* the 8 `GenTx_*`/`GenTxId_*` goldens of `CardanoNodeToNodeVersion2`: for the 7 Shelley-based eras `txId` of the decoded `GenTx` is the `GenTxId` golden, and for all 8 `txWireSize` is the golden's length and the re-encoding is the golden. Byron's `GenTxId` golden is not its `GenTx`'s `txId` in Haskell either (`exampleGenTx = ByronTx CC.exampleTxId ...`, Byron/Examples.hs:262-266): vibe's id is the 11.2.4 oracle's `gentx` answer, `376293e1...`;
* `txWireSize` of a three-item Conway tx is one byte more than received (Haskell's four-item re-encoding);
* the 12 m7.0.10b devnet submissions: the 3 that 11.2.4 decoded have its `gentx_txid`; the 9 short signatures do not decode;
* 184 undecodable frames (the 9 short signatures, the 168 frozen differential mutations of 14 kinds and the 7 corpus short signatures Haskell's GenTx codec refused) end a full V1 inbound session over the node's codec, reader and writer in `DecoderFailure`, and through the responder bundle a short signature fails the connection while a decodable tx does not; the 3 decodable controls and the Byron golden are rejected by the fail-closed mempool and the session ends at `MsgDone`;
* the live oracle's N2N `gentx` kind (`vibe-node/ledger-oracle:11.2.4-e4`) decodes exactly the 3 + 8 frames vibe decodes, with vibe's ids and eras, and refuses the other 184 (skips without the image);
* the 8.7b reader/writer replay of the 60 Haskell scripts and `test_mempool_traces.py` still pass (the mock block keeps its own instances); the LocalTxMonitor codec round-trips the frozen m7.8.2a and m7.8.11a sessions.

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

**Gov state once per ticked state.** A ticked state loaded through the `StateStore` holds a `StoredPulserGovState`; a state read from a snapshot holds a typed `ConwayGovState` since M7.4.3b (an `UndecodedGovState` before, and still when a caller builds one). The ledger API's `typed_gov_state` gives the store-held one its typed view and decodes an undecoded one with `decode_conway_gov_state`. The instance keeps a one-entry identity cache, so each ticked state is decoded once, not once per transaction, and the states the instance returns already hold the typed value. This folds in the [StoredPulserGovState gap](../../specs/gaps/ledger.md#ledger-the-mempool-reads-a-stored-pulser-gov-state-by-decoding-it-once-per-ticked-state).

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

## The hard fork instance (M7.8.9a, M7.8.9c)

`vibe.cardano.consensus.hardfork.combinator.mempool` is the `LedgerSupportsMempool`, `TxLimits` and `HasTxId` instance of the hard fork block (`HardFork/Combinator/Mempool.hs:120-575` at ouroboros-consensus 88ae3dbc), as module functions and as one object, `HardForkLedgerSupportsMempool`. It is a library. 8.9d builds the node's Cardano instances on it ([section below](#the-cardano-mempool-instance-m789d)). Since the C2 cutover (M7.8.9) the node's run opens its mempool over these instances on the M7 ChainDB; the interim `FailClosedCardanoMempool` is deleted.

| Haskell (`Mempool.hs`) | vibe | Notes |
|---|---|---|
| `applyTx = applyHelper` (:127, :477-557) | `apply_tx` | `matchTx` first; `WrongEra` before any era code; the era's error `HardForkApplyTxErrFromEra`, its validated tx `HardForkValidatedGenTx` |
| `reapplyTxs` (:132-222) | `reapply_txs` | `rematchValidatedTxs`; untranslatable txs first as `WrongEra`; `ReapplyTxs`: the era's `reapplyTxs` at `Discard`, diffs and extra passed through; `ApplyTxs`: `foldApplyTxs` (`applyTx DoNotIntervene`, `applyDiffs`, `forgetLedgerTables`) |
| `txForgetValidated`, `getTransactionKeySets` (:224-240) | `tx_forget_validated`, `get_transaction_key_sets` | dispatched to the tx's own era; table injection is the identity (vibe's table values carry no era) |
| `prependMempoolDiffs`, `applyMempoolDiffs` (:249-294) | `prepend_mempool_diffs`, `apply_mempool_diffs` | the current era's; two states of different eras are Haskell's `error` |
| `mkMempoolApplyTxError` (:296-305) | `mk_mempool_apply_tx_error` | the current era's, injected |
| `txWireSize` (:314-326) | `tx_wire_size` | the era's `wrapCBORinCBOROverhead (wireSizeTxF)` plus 2: the length of the `GenTx` golden of every era |
| `blockCapacityTxMeasure`, `txMeasurePhase1/2` (:328-435) | `block_capacity_tx_measure`, `tx_measure_phase1/2` | the era's measure through `hardForkInjTxMeasurePhase1/2` |
| `HasTxId` (:567-573) | `tx_id` | `gentx_id`: the `GenTxId` golden of every era |
| `InjectTxs.matchTx` (:215-247), `rematchValidatedTxs` (:75-213) | `inject_txs.match_tx`, `inject_txs.rematch_validated_txs` | `serialization.gentx.rematch_gentx`: `ser` in the tx's era, `de` in the ledger's |

**Era instances.** Haskell picks each era's instance by type; vibe looks it up by `CardanoEras` index in a table (`era_ledger_supports_mempool`), in the style of the HFC ledger's `era_ledger`. Conway's instance and the fail-closed ones of Shelley to Babbage are 8.9b's. Since 8.9d the table fills itself with them on first use, and an index outside `CardanoEras` is a `ValueError`. Byron is DEFER-LOW and Dijkstra the upgrade track. Tests install fakes with `with_era_ledger_supports_mempool`, which no `src` module calls (a test checks it).

```mermaid
flowchart TD
  TX["GenTx of era i"] --> M{"matchTx: i = ledger era?"}
  M -- yes --> A["era applyTx"]
  M -- no --> R["ser: toCBOR in era i<br/>de: fromCBOR in the ledger era"]
  R -- "decodes, no bytes left" --> A
  R -- "DecoderError or leftover" --> W["HardForkApplyTxErrWrongEra"]
  A -- "ApplyTxErr" --> F["HardForkApplyTxErrFromEra"]
  A -- ok --> V["HardForkValidatedGenTx"]
  VT["validated txs (reapplyTxs, forge)"] --> RM{"rematchValidatedTxs"}
  RM -- "ledger era: kept" --> RA["ReapplyTxs: era reapplyTxs"]
  RM -- "other era, decodes" --> AP["ApplyTxs: era applyTx in full<br/>(the forge: error, no block)"]
  RM -- "other era, does not decode" --> RJ["WrongEra (the forge: error, no block)"]
```

**Verified against Haskell.** `matchTx` at a Conway ledger on the vendored `GenTx` goldens of all seven Shelley-based eras (each re-decodes) and on four one-field mutants Conway's body decoder refuses (empty withdrawals, mint or required signers; each `WrongEra`), and at a Babbage ledger on three cases (the Conway golden's tag-258 inputs are refused below version 9): 14 verdicts, each the e4 ledger oracle's `decode` (`tests/consensus/test_hfc_match_tx.py`). `txWireSize` and `txId` equal the `GenTx`/`GenTxId` goldens of all seven eras. The HFC `reapplyTxs` gives the injected verdicts of a stand-in Conway `reapplyTxs` on all 3,732 (PV 10) and 3,776 (PV 11) accepted M7.4.21 corpus cases, at the same state and across the protocol-version change, where the 57 and 101 rejections carry Haskell's error bytes (`tests/conformance/differential/tx/test_hfc_reapply_corpus.py`). The real run with 8.9b's instance is 8.9d's revalidation differential. The ApplyTxErr_WrongEra goldens still come out byte for byte.

## The Cardano mempool instance (M7.8.9d)

`vibe.cardano.mempool.node_ledger.CardanoMempoolInstances` holds the `MempoolInstances` of `CardanoBlock`. These are the class instances that the generic mempool resolves from the block type in Haskell, gathered into one object (`CARDANO_MEMPOOL_INSTANCES`).

| Haskell | vibe | Notes |
|---|---|---|
| `LedgerSupportsMempool (HardForkBlock xs)` (`HardFork/Combinator/Mempool.hs:120-305`) | `apply_tx`, `reapply_txs`, `get_transaction_key_sets`, `prepend_mempool_diffs`, `apply_mempool_diffs`, `mk_mempool_apply_tx_error` | 8.9c's functions. A `HardForkApplyTxErr` is raised as `ApplyTxErrException`. An era's `MempoolFailClosed` is taken out of its `HardForkApplyTxErrFromEra`, and an era dispatch with no ledger (Byron, Dijkstra) becomes a `MempoolFailClosed`: a per-tx refusal, never a verdict |
| `TxLimits (HardForkBlock xs)` (:328-435) | `tx_measure_phase1/2`, `block_capacity_tx_measure`, `tx_measure_zero` | the capacity is `blockCapacityTxMeasure` of the ticked tip (MEMP-6); zero is `TxMeasure(AlonzoMeasure.zero, RefScriptSize.zero)` |
| `HasTxId`, `txWireSize`, `txForgetValidated` (:224-229, :314-326, :567-573) | `tx_id`, `tx_wire_size`, `tx_forget_validated` | `node_ledger.tx_wire_size` and `CardanoTxSubmissionInstances.tx_id` now delegate to the HFC functions, so there is one definition |
| `Show (TxId (GenTx (HardForkBlock xs)))` (derived, :559-562; `condense` of the Shelley id, `Shelley/Ledger/Mempool.hs:298-305`) | `show_tx_id` | text only: the soft-timeout error |
| `IsLedger`'s `applyChainTick` (`HardFork/Combinator/Ledger.hs:165-209`), called by `tickLedgerState` (`Mempool/Impl/Common.hs:338-358`) | `apply_chain_tick` | the HFC tick with `OmitLedgerEvents`. The Conway era tick is the era ledger's, which plan module 4.25 registers (`ShelleyBlock`'s `IsLedger`) |
| `GetTip` (`HardFork/Combinator/Ledger.hs:136-140`) | `get_tip` | the current era's tip, ticked (`untickedShelleyLedgerTip`) or not |
| `minimumPossibleSlotNo` (`HardFork/Combinator/Block.hs:242-244`) | `minimum_possible_slot_no` | `SlotNo 0`, Byron's |
| `HasLedgerTables (LedgerState (HardForkBlock xs))` | `project/with/forget_ledger_tables`, keys, values and diffs | the UTxO table of the current era's state; injecting and ejecting is the identity (vibe's values carry no era) |

`open_node_mempool(registry, ledger, cfg, ...)` is `openMempool` for the node (`NodeKernel.hs:499-506`; `Init.hs:31-50`):

- Given a `LedgerInterface` and the HFC `LedgerConfig`, it opens `MempoolImpl` over `CARDANO_MEMPOOL_INSTANCES`, with the sync watcher linked to the registry. Anything else is a `TypeError`.
- Until M7.8.9 it also had an interim arm, given protocol parameters, that opened the fail-closed mempool the node ran. M7.8.9 deleted that arm, and the node's run now makes the first call with `chain_db_ledger_interface(<M7 ChainDB>)`.

```mermaid
flowchart LR
  subgraph node ["node run (since M7.8.9)"]
    RUN["chain_db_ledger_interface(CARDANO_MEMPOOL_INSTANCES, chain_db)"]
  end
  subgraph lib ["library (8.9d)"]
    OPEN["open_node_mempool(reg, LedgerInterface, HFC LedgerConfig)"] --> MI["MempoolImpl"]
    MI --> CMI["CardanoMempoolInstances"]
    CMI --> HFC["HFC LedgerSupportsMempool / TxLimits (8.9c)"]
    CMI --> TICK["HFC applyChainTick (era tick: M7.4.25)"]
    HFC --> CONWAY["ConwayLedgerSupportsMempool (8.9b)"]
    HFC --> PRE["Shelley..Babbage: MempoolFailClosed (DEFER-LOW)"]
    TICK -. "pre-Conway tip: tick raises" .-> UNJ["UnjudgedEraTickedState<br/>(every tx MempoolFailClosed)"]
    CONWAY -- "Plutus (m7.4.9b)" --> CLOSED["MempoolFailClosed: no verdict<br/>N2C: no reply"]
  end
  RUN --> OPEN
```

**Verified against Haskell.** The evidence is in `tests/conformance/differential/tx/test_cardano_mempool.py`, `test_tx_differential.py` and `vibe.tools.conformance.cardano_mempool`.

*Harness.* `MempoolImpl` runs over `CardanoMempoolInstances` on frozen Haskell states:

- A `LedgerInterface` whose LedgerDB tip is the devnet-conway snapshot's hard fork telescope. Its Conway era holds the oracle's ticked `NewEpochState` at slot 1350, with the UTxO unstowed into an in-memory table that a read-only forker reads.
- The Conway tick is a frozen stand-in that returns that state for slot 1350 only.
- The FIFOs and timeouts run on a simulated clock.

*Results.*

| Check | Result |
|---|---|
| Gate corpus, PV 10 and PV 11, each case against the mempool state before its base | all 8727 decodable non-Plutus cases per PV give Haskell's stage, TxId and era-local `ApplyTxError` bytes (4371 and 4495 accepted, 4356 and 4232 rejected; 811 of them are generator version 3's, M7.4.21d). Since M7.4.9b the 430 Plutus cases per PV give Haskell's verdicts too, and their bytes but `plutus_extra_redeemer`'s `BadTranslation` payload (M7.8.10, PLU-1) |
| Gate corpus version-3 rows through the node's LocalTxSubmission server (M7.4.21d) | all 811 per PV (the G2 unsigned-witness kinds, G7's datum, reference-script and auxiliary-data kinds, C-04's withdrawing and proposing purposes, and the setup transaction) get Haskell's reply: `MsgAcceptTx`, or `MsgRejectTx` with Haskell's `[[6, ApplyTxError]]` bytes at `CardanoNodeToClientVersion19` (`test_n2c_server_matches_haskell_on_version_3`) |
| Tx differential (m7.0.9), `mempool` and `n2c` sinks over the same mempool, 39 kinds each | 278 accepted and 491 rejected per sink, with Haskell's `[[6, ApplyTxError]]` bytes at `NodeToClientV_23`; the N2C sink also has 175 undecodable connection closes. The 78 strict xfails turned XPASS and were deleted |
| Revalidation (`implSyncWithLedger`) | the mempool holds the corpus's 218 accepted txs. The LedgerDB tip moves to Haskell's state with every fifth of them applied. vibe keeps the same 203 txs in order and drops the same 15, with the same `ApplyTxErr` bytes (`tests/conformance/vectors/mempool/revalidation_devnet.json`, frozen from the pinned e4 image) |
| LocalTxMonitor after the 218 | `GetSizes` is 218 txs and `Σ(sizeTxF + 4)` bytes against a capacity of `2 × (maxBlockBodySize − 1024)`; `GetMeasures` is zero ExUnits and zero reference-script bytes against twice `maxBlockExUnits` and 2 MiB |

The revalidation with a real block (`apply_block`) waits on an oracle op, VNODE-755.

*Mutation checks.* Each of these changes one input and breaks the result:

- a tip one slot earlier reaches the tick as slot 1349;
- halving `maxBlockBodySize` halves the capacity;
- revalidating on the start state keeps everything;
- an era's `MempoolFailClosed`, wrapped or not, gets no N2C reply.

## Test Strategy
The contract is checked field by field against the vendored Haskell records. 8.3 is checked against a live 11.2.4 node's `capacityInBytes` and the ported Haskell properties (section above). The generic mempool (8.7a) is replayed against Haskell's own mempool over the mock ledger and checked against ports of Haskell's mempool tests (section above); TxSubmission's reader and writer (8.7b) are checked over the same Haskell scripts, the node wiring (8.7c) against the consensus goldens and the m7.0.10b devnet run, and the ChainDB ledger interface (8.7e) over a real M7 ChainDB against the Haskell code (sections above). The Conway instance (8.9b) is verified against the 11.2.4 oracle on the gate corpus and the EVID-6 vectors (section above). The node-level Cardano mempool (8.9d) is verified by the tx differential (m7.0.9), the gate corpus, a revalidation differential and LocalTxMonitor's sizes. Its `mempool` and `n2c` sinks run `MempoolImpl` over `CardanoMempoolInstances` and agree on every kind. Only the Plutus kinds wait, as strict xfails owned by m7.4.9b (see the [section above](#the-cardano-mempool-instance-m789d) and the [Testing Guide](../../reference/testing.md#tx-differential-m709)). `FakeMempool` (allow-list) in `vibe.cardano.testing.fakes.mempool` is for consumer unit tests only and never counts as Haskell verification.

## Phase Assignment
**Implementation Phase:** 4; repaired in M7 (lane M7.8b).
