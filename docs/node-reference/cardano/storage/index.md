# Storage

Chain storage — the ChainDB architecture with VolatileDB, ImmutableDB, and LedgerDB.

## Architecture

```
ChainDB
├── VolatileDB     — recent blocks (last k), in-memory with on-disk backing
├── ImmutableDB    — finalized blocks, epoch-based Arrow IPC files
├── LedgerDB       — UTxO state, periodic snapshots
├── Chain Fragment — last k blocks of the selected chain (in-memory)
└── Followers      — per-client chain-sync state machines
```

## Contracts

The M7 storage contracts: the Haskell records as typed Python protocols. Implementations land behind them; see [Storage](../../../development/subsystems/storage.md#module-decomposition).

### ImmutableDB contract

::: vibe.cardano.storage.immutable_db.api
    options:
      show_source: false
      members_order: source

### VolatileDB contract

::: vibe.cardano.storage.volatile_db.api
    options:
      show_source: false
      members_order: source

### File-system contract

::: vibe.cardano.storage.fs.api
    options:
      show_source: false
      members_order: source

## ChainDB/LedgerDB API

The contracts copied from the Haskell records (`Ouroboros.Consensus.Storage.ChainDB.API`
and `Ouroboros.Consensus.Storage.LedgerDB.API`, ouroboros-consensus 5.5.0.0). Other
systems code against these; the implementations land in M7 rework modules 6.2–6.9.
See [ChainDB and LedgerDB](../../../development/subsystems/chaindb-ledgerdb.md) for the
Haskell-to-Python mapping.

### ChainDB API

::: vibe.cardano.storage.chain_db.api
    options:
      show_source: false
      members_order: source

### Follower

::: vibe.cardano.storage.chain_db.follower
    options:
      show_source: false
      members_order: source

### Iterator

::: vibe.cardano.storage.chain_db.iterator
    options:
      show_source: false
      members_order: source

### ChainDiff

::: vibe.cardano.storage.chain_db.chain_diff
    options:
      show_source: false
      members_order: source

### LedgerDB API

::: vibe.cardano.storage.ledger_db.api
    options:
      show_source: false
      members_order: source

## Modules

### ChainDB

Top-level storage coordinator — chain selection, block addition, tip management, follower registry. Uses STM TVars for cross-thread consistency.

::: vibe.cardano.storage.chaindb
    options:
      show_source: false
      members_order: source

### Chain Follower

Per-client chain-sync state machine — tracks read position, detects fork switches, produces roll-forward/roll-backward instructions.

::: vibe.cardano.storage.chain_follower
    options:
      show_source: false
      members_order: source

### Volatile DB

In-memory block storage for recent (non-finalized) blocks. Keyed by block hash with predecessor index for chain traversal.

::: vibe.cardano.storage.volatile
    options:
      show_source: false
      members_order: source

### Immutable DB

Epoch-based archival storage using Arrow IPC format. Blocks are moved here once they're deeper than k in the chain.

::: vibe.cardano.storage.immutable
    options:
      show_source: false
      members_order: source

### Ledger DB

UTxO state storage with periodic snapshots for crash recovery.

::: vibe.cardano.storage.ledger
    options:
      show_source: false
      members_order: source
