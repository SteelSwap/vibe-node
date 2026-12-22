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

### Mempool (current implementation)

The pre-M7 mempool. M7.8.3 (TxSeq and capacity) and M7.8.7 (Haskell's `InternalState` design) replace it behind the contract above.

::: vibe.cardano.mempool.mempool
    options:
      show_source: false
      members_order: source
