# Mempool

Transaction mempool: the contract copied from Haskell's `Ouroboros.Consensus.Mempool.API`, the ledger interface it is generic over, and the current implementation.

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

### The Conway tx measure

The Conway `TxMeasure` and block capacity from `Ouroboros.Consensus.Shelley.Ledger.Mempool` (M7.8.3).

::: vibe.cardano.consensus.shelley.mempool
    options:
      show_source: false
      members_order: source

### Mempool (current implementation)

The pre-M7 mempool. M7.8.7 (Haskell's `InternalState` design) replaces it behind the contract above, on the TxSeq and capacity of M7.8.3.

::: vibe.cardano.mempool.mempool
    options:
      show_source: false
      members_order: source
