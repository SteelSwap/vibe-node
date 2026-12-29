# Mempool

Transaction mempool: the contract copied from Haskell's `Ouroboros.Consensus.Mempool.API`, the ledger interface it is generic over, the port of the mempool itself, and the node's interim Cardano instances.

## Modules

### Mempool API (contract)

The `Mempool` record, its results, snapshot, measures and timeouts, copied field by field from `Ouroboros.Consensus.Mempool.API` (ouroboros-consensus 5.5.0.0).

::: vibe.cardano.mempool.api
    options:
      show_source: false
      members_order: source

### Ledger support for the mempool (contract)

`LedgerSupportsMempool`, `TxLimits` and the tx-measure types, copied from `Ouroboros.Consensus.Ledger.SupportsMempool`.

::: vibe.cardano.consensus.ledger.supports_mempool
    options:
      show_source: false
      members_order: source

### TxSeq

The mempool's sequence of ticketed transactions, ported from `Ouroboros.Consensus.Mempool.TxSeq` (M7.8.3).

::: vibe.cardano.mempool.txseq
    options:
      show_source: false
      members_order: source

### Capacity

`computeMempoolCapacity` from `Ouroboros.Consensus.Mempool.Capacity` (M7.8.3): the capacity in whole block units, from the ticked ledger and the `MempoolCapacityBytesOverride`.

::: vibe.cardano.mempool.capacity
    options:
      show_source: false
      members_order: source

### The Conway mempool instance

The Conway `LedgerSupportsMempool` and `TxLimits` instance of `ShelleyBlock` from `Ouroboros.Consensus.Shelley.Ledger.Mempool`: the `TxMeasure` and block capacity (M7.8.3), and `ShelleyValidatedTx`, `applyShelleyTx`, `reapplyShelleyTx`, the measures' `Validation` and `txWireSize` (M7.8.9b).

::: vibe.cardano.consensus.shelley.mempool
    options:
      show_source: false
      members_order: source

### The mempool

`openMempool` and the mempool record from `Ouroboros.Consensus.Mempool.Init` (M7.8.7), over the internal state, updates and queries of `Mempool.Impl.Common`, `Update` and `Query`.

::: vibe.cardano.mempool.init
    options:
      show_source: false
      members_order: source

### TxSubmission's view of the mempool

`getMempoolReader` and `getMempoolWriter` from `Ouroboros.Consensus.NodeKernel` (M7.8.7b, M7.8.7c), and the bridge that runs their blocking STM and adds off the event loop.

::: vibe.cardano.mempool.tx_submission
    options:
      show_source: false
      members_order: source

### The node's mempool instances

The Cardano `txId` and `txWireSize` the node's mempool uses, and the ledger instances that reject every transaction until the Cardano ledger rules land (M7.8.7c, M7.8.9).

::: vibe.cardano.mempool.node_ledger
    options:
      show_source: false
      members_order: source
