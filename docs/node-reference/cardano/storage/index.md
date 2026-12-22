# Storage

Chain storage — the ChainDB architecture with VolatileDB, ImmutableDB, and LedgerDB.

## Architecture

```
ChainDB
├── VolatileDB     — recent blocks (last k), in-memory with on-disk backing
├── ImmutableDB    — finalized blocks, per-epoch chunk files with own-format indexes
│                    (the Haskell-format immutable_db package replaces them in M7.2.7)
├── LedgerDB       — ledger states of the last k blocks (V2: LedgerSeq of
│                    state + table handle), periodic snapshots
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

## ImmutableDB format and chunk geometry

The `immutable_db` package keeps Haskell's on-disk format byte for byte (technology decision
A6), so a Mithril-restored `db/immutable/` opens in place and either node can read what the
other wrote. The node switches to it from `vibe.cardano.storage.immutable` (below) in the
cutover module M7.2.7.
The codecs live in `vibe.cardano.storage.immutable_db`, one module per Haskell module of
`Ouroboros.Consensus.Storage.ImmutableDB` (ouroboros-consensus 5.5.0.0):

| Module | Haskell | What it does |
|---|---|---|
| `chunks` | `Chunks.Internal`, `Chunks.Layout` | Slot ↔ (chunk, relative slot), EBB slots, Cardano chunk size |
| `primary` | `Impl.Index.Primary` | `.primary` codec and queries (`filledSlots`, `nextFilledSlot`, `truncateToSlot`, `unfinalise`, `backfill`, ...) |
| `secondary` | `Impl.Index.Secondary` | `.secondary` entry codec, `readEntries`, `readAllEntries`, `appendEntry`, `truncateToEntry` |
| `index` | `Impl.Index` | The `Index` record and `fileBackedIndex` (the cached index is M7.2.3) |
| `types`, `util` | `Impl.Types`, `Impl.Util` | `BlockOrEBB`, `ValidationPolicy`, `ChunkFileError`; file names `NNNNN.chunk/.primary/.secondary` |
| `state`, `impl` | `Impl.State`, `Impl` | `OpenState`, `ImmutableDbArgs`; the DB operations arrive in M7.2.2 (open, tip, close), M7.2.3 (append, reads) and M7.2.4 (streams) |

Every file operation goes through the `HasFS` record. `vibe.cardano.storage.fs.io` is the real
file system (`System.FS.IO.ioHasFS`): raw file descriptors, no user-space buffering and no
`fsync`, as in Haskell. The read-only index functions also take any bytes-like buffer
(`*_in` variants), so index files can be read through `mmap` (decision A4).

### Chunk geometry

A Cardano node uses one chunk size for the whole chain: **10·k slots**, with one extra slot for
an epoch boundary block (EBB). The hard-fork combinator takes the chunk info of the first era,
Byron, whose epoch is `kEpochSlots k = 10·k`; Shelley fixes the same 10·k so a Shelley-only net
has the same layout. Preview (k = 432) has 4320-slot chunks; mainnet (k = 2160) has 21600-slot
chunks, one per Byron epoch.

Relative slot 0 of every chunk is reserved for an EBB. The regular block of slot `s` goes to
chunk `s div 10k`, relative slot `s mod 10k + 1`. An EBB of epoch `e` goes to relative slot 0
of chunk `e` and shares its slot with the chunk's first regular slot, which it precedes.

### Files of one chunk

```mermaid
flowchart LR
    subgraph P["NNNNN.primary"]
        direction TB
        PV["version byte = 1"]
        P0["offset[0] = 0"]
        P1["offset[1] (end of slot 0)"]
        PN["... offset[i+1] (end of slot i) ..."]
        PV --- P0 --- P1 --- PN
    end
    subgraph S["NNNNN.secondary (56 bytes per block)"]
        direction TB
        E0["entry 0: block_offset u64 · header_offset u16 · header_size u16 ·<br/>CRC-32 u32 · header_hash 32 B · slot or epoch u64"]
        E1["entry 1"]
        EN["..."]
        E0 --- E1 --- EN
    end
    subgraph C["NNNNN.chunk"]
        direction TB
        B0["block 0: [era tag, [header, body ...]]"]
        B1["block 1"]
        BN["..."]
        B0 --- B1 --- BN
    end
    PN -- "slot i filled iff offset[i] ≠ offset[i+1];<br/>offset[i] is its entry's position" --> E1
    E1 -- "block_offset; size = next entry's<br/>block_offset (or file size) − this one" --> B1
    E1 -. "header = block[header_offset : + header_size]<br/>hash = Blake2b-256(header)" .-> B1
```

* **Primary index**: a version byte (1), then one big-endian `Word32` per relative slot plus one.
  Slot `i` is filled when `offset[i] ≠ offset[i+1]`, and its secondary entry starts at
  `offset[i]`. A finished chunk is padded to the end ("finalised"), so a 10·k chunk always has
  10·k + 2 offsets (17 289 bytes on preview).
* **Secondary index**: one 56-byte big-endian entry per block, in slot order. Block sizes are
  not stored; they come from the next entry's offset, or the chunk file's size for the last one.
  The last field is the slot, or the epoch for an EBB (only a chunk's first entry can be one).
* **Chunk file**: the blocks' disk encodings, back to back: `[era tag, block]`. For every
  Shelley-based era the header starts at offset 3 (the 2-byte `[tag,` envelope plus the
  block's own list head) and the header hash is Blake2b-256 of that slice. Byron also slices
  from offset 3, but its hash covers `[tag, header]`, so the envelope is put back first.
* **CRC**: CRC-32 of the whole block (fs-api's `computeCRC`, the same function as Python's
  `zlib.crc32`).

### How it is verified

The tests in `packages/vibe-cardano/tests/storage/immutable_db/` use chunk triples written by
Haskell (`tests/fixtures/haskell-db/preview/immutable`: preview Mithril snapshot chunks 0-1 and
preview chain chunks written by cardano-node 11.2.4): every primary and secondary file
re-encodes byte for byte, rebuilding the primary index by appending offsets reproduces it, every
one of the 892 blocks matches its CRC and header hash, and the header slices chain by slot and
prev-hash. Haskell's golden disk blocks (`golden/cardano/disk/Block_*`) confirm the header
offset for every era and Byron's hash envelope. Preview has no EBBs, so EBB geometry is
checked on generated data, together with the ported `Primary.hs` and `Chunks.hs` properties.

The chunk assertions of `Chunks.Internal` (`assertSameChunk`, `assertWithinBounds`,
`assertChunkCanContainEBB`) follow Haskell's `asserts` cabal flag: off by default, as in
cardano-node release builds, and on in the tests, as in the ouroboros-consensus test builds.
With them off, an oversized `.primary` file in a chunk that validation skips gives the same
out-of-range relative slots Haskell gives, instead of an error.

::: vibe.cardano.storage.immutable_db.chunks
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.primary
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.secondary
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.index
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.types
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.util
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.state
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.immutable_db.impl
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.fs.io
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

### LedgerDB V2 core

The V2 LedgerDB of ouroboros-consensus 5.5.0.0 (`Ouroboros.Consensus.Storage.LedgerDB.V2`,
`.V2.LedgerSeq`, `.V2.Forker`, `.V2.InMemory`, `.V2.Backend`, `.Forker`, `.Args`),
generic over the ledger type. It is not wired into the running node until
module 6.9; the snapshot and replay half is module 6.4.

```mermaid
flowchart LR
    subgraph LDB["V2LedgerDB (impl)"]
        cell["PublishCell: LedgerSeq<br/>(ldbSeq)"]
        prev["previously applied<br/>(ldbPrevApplied)"]
        l1["open_handles_lock (L1)"]
    end
    seq["LedgerSeq<br/>anchor + k StateRefs"] --> ref["StateRef<br/>state + table handle"]
    ref --> h["LedgerTablesHandle"]
    h --> mem["in-memory backend<br/>base dict + diff per state"]
    h -.-> sql["sqlite UTxO group<br/>(follow-up)"]
    cell --> seq
    forker["Forker<br/>private LedgerSeq"] -- "forker_commit(txn)" --> cell
    LDB -- "open_forker_at_target" --> forker
```

- **Everything is synchronous and thread-safe.** Readers take no lock on
  published values; opening a state reference takes the `open_handles_lock`
  read side so its handle cannot be closed under it; garbage collection,
  commit cleanup and `close_db` take the write side. The lock order is
  L0 `chain_sel_lock` → L1 `open_handles_lock` → L2 publish lock → L3 leaf
  locks, checked at run time (`v2/locks.py`).
- **Commit through a publish transaction.** `forker_commit(txn)` stages the
  new `LedgerSeq` in the caller's transaction and returns the cleanup; the
  ChainDB (6.6) passes its own transaction so the chain and the ledger switch
  together.
- **One base, one diff per state.** The in-memory backend keeps the tables
  at the anchor as one dict and each newer state as a diff against its
  parent; garbage collection moves the base forward. A held handle keeps
  reading its own version, and a handle dropped without `close` pins
  nothing (the resources hold handles weakly; its finalizer queues a
  `TraceLedgerTablesHandleLeaked`). The memory test (1 000 000 entries, k = 432)
  bounds it at 1.1× one plain base dict plus one plain diff dict per state
  (measured 1.001×).
- **The backend seam.** `backend.py` names Haskell's `Backend` class methods
  (`mk_resources`, `release_resources`,
  `create_and_populate_state_ref_from_genesis`,
  `open_state_ref_from_snapshot`), the vibe-only `compact_to(anchor)` (given
  the anchor's whole `StateRef`; a backend may defer a fold, or skip it while
  the store is busy and catch up on the next call, which is invisible above
  the seam because the `LedgerSeq` still prunes to *k* in memory) and the
  store interface (`TableBase`, `PinnedBase`, `TableBackend`, `PinRegistry`)
  that the sqlite UTxO group of the single ledger store implements in a
  follow-up to the account store of PR #200. One commit writes the UTxO
  overlay, the anchor's account maps, its stake-snapshot groups and the
  label in one transaction; a pinned base is kept readable by pre-images in
  RAM, never by a held read transaction.
- **The pin registry.** `PinRegistry` is the shape of f6's shared pin module
  (VNODE-597), used by every table and by the sqlite UTxO backend, which has
  no pre-image code of its own: `capture(new_gen, table, rows)` inside each
  commit, `pin(gen)`, `pre_images(pin_gen, seen_gen, table, keys)` (a missing
  key is unchanged, `ABSENT` was inserted since the pin, bytes are the value
  at the pin; the oldest pre-image wins), `merge_range(...)` over a key
  window or one set owner's `Prefix`, and `release(pin)`. Set rows are
  `owner || member` keys with a fixed-length or length-prefixed owner. Every
  commit captures, pinned or not, and the registry keeps the newest captured
  generation until a newer one is captured, so a pin admitted while a commit
  is in flight is served; `pin`, `release` and the reads never wait for a
  commit or for the store lock (which M7.4.4c's SNAP holds for seconds).
  Readers read the label *C* inside their short read transaction and pass
  `seen_gen = C`. The one-call rule covers `TableBase` reads; #200's
  `StateStore.scan()`, through which every full iteration of a map view
  runs today, is paged the same way by the sqlite follow-up, leaving the
  epoch-boundary active-stake pass as the stated exception (bounded,
  internal, once per boundary).
- **The seam's conformance kit.** `reference_store.py` is an in-memory store
  over a transaction-recording fake database plus the reference
  `PinRegistry`, and `vibe.cardano.testing.table_backend_kit` checks any
  store and any registry against the seam, generic over table groups (a
  group names its tables, plain maps or composite-key sets, and which ones
  the overlay carries), so VNODE-597 runs it unchanged over the account-map
  and delegator-set tables. For stores: a crash after each write of a commit
  leaves exactly the old or the new labelled version, two commits on one
  base have one winner, pinned reads are unchanged by later and concurrent
  commits, a pin taken inside a commit (from another thread or the
  committing one) reads the base as committed, a commit landing
  between a read's row fetch and its pre-image lookup changes no answer, no
  read transaction outlives one call, and skipped folds change no answer and,
  after a crash on the catch-up, recover to the last label and replay to the
  anchor. For registries: the three outcomes per key, the oldest
  pre-image winning, answers stable under later commits, a commit in flight
  keeping its pre-images for a late pin, and a set-owner prefix collision.
  Broken stores and registries (a
  two-transaction commit, a read-transaction pin, a registry that captures
  nothing, conditional capture, a registry that drops a commit in flight, a
  base check outside the write transaction, a registry that
  ignores `seen_gen`, newest-wins pre-images, a `try_commit` that ignores a
  busy store, raw-concatenated set keys) fail it. Its account-row checks read
  through `TableBase`, so they model the rule #200's map views must follow;
  a skipped check waits for the real views.

::: vibe.cardano.storage.ledger_db.v2.impl
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.ledger_seq
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.forker
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.forker
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.in_memory
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.backend
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.reference_store
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.locks
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.v2.publish
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.args
    options:
      show_source: false
      members_order: source

::: vibe.cardano.storage.ledger_db.diff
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

The ImmutableDB module the node runs, `vibe.cardano.storage.immutable`, uses vibe-node's own on-disk format: one chunk file per epoch, a primary index of big-endian `uint64` offsets, a hash-keyed secondary index and no CRC. Blocks are moved here once they're deeper than k in the chain. The cutover module M7.2.7 replaces it with the Haskell-format `immutable_db` package above.

::: vibe.cardano.storage.immutable
    options:
      show_source: false
      members_order: source

### Ledger DB

The legacy UTxO state storage the running node still uses, with periodic
snapshots for crash recovery. Module 6.9 replaces it with the V2 LedgerDB above.

::: vibe.cardano.storage.ledger
    options:
      show_source: false
      members_order: source
