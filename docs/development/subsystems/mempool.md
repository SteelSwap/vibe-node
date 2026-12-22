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
| `Mempool.Impl.Common`, `Update`, `Init`, `Query` | `InternalState`, `addTx` with two FIFOs, ledger sync watcher, `getSnapshotFor` | `vibe.cardano.mempool.{internal_state,update,init}` | 8.7 |
| `Shelley.Ledger.Mempool`, `HardFork.Combinator.Mempool` | the Cardano/Conway `LedgerSupportsMempool` instance and HFC dispatch | (ledger glue) | 8.9 |
| `NodeKernel.getMempoolReader` / `getMempoolWriter` | the mempool as seen by N2N TxSubmission | `vibe.cardano.node.kernel_api` (contract) | 8.0b → 8.7 |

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

## Test Strategy
The contract is checked field by field against the vendored Haskell records. The implementation (8.3, 8.7, 8.9) is verified against Haskell's mempool tests and the 11.2.4 oracle (identical verdicts and `ApplyTxErr` bytes). `FakeMempool` (allow-list) in `vibe.cardano.testing.fakes.mempool` is for consumer unit tests only and never counts as Haskell verification.

## Phase Assignment
**Implementation Phase:** 4; repaired in M7 (lane M7.8b).
