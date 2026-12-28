# 2026-12-28 — A Haskell snapshot restores into the ledger store (M7.6.4e, VNODE-730)

**Previous entry:** [2026-12-26 — When the LedgerDB asks for a snapshot](2026-12-26-m7-6-4d-snapshot-policy.md)

## The problem

After 6.4a-d the V2 LedgerDB could read a Haskell snapshot only into the in-memory
reference backend. The node's UTxO lives elsewhere: in the sqlite UTxO group of the single
ledger store (`v2/sqlite_backend.py`, on PR #200's `StateStore`). That backend had no
restore. Its docstring said a restore "must rebuild the tables and the UTxO together and
open the backend after it", and nothing did. The in-memory path also held about two copies
of the UTxO at its peak: the decoder's `dict` and the handle's copy of it.

A node that cannot restore its own store from a snapshot replays from genesis after every
restart, and a Mithril boot has nothing to load the UTxO into.

## What Haskell does

The in-memory backend's `loadSnapshot` (V2/InMemory.hs:227-275) checks, in this order:

1. a file at the snapshot's path (`ReadSnapshotIsLegacy`);
2. the `meta` file, and its backend;
3. the `state` file (`ReadSnapshotFailed`);
4. `Origin` (`InitFailureGenesis`);
5. the `tables` file (`ReadSnapshotFailed`);
6. `crcOfConcat` against `meta` (`ReadSnapshotDataCorruption`).

Haskell has no function that restores an in-memory snapshot into an on-disk table. It does
have the pieces: cardano-node's snapshot conversion streams an in-memory `tables` file
entry by entry (`yieldInMemoryS`, InMemory.hs:349-413) into an LSM table in chunks of
inserts with `toTxInBytes`/`toTxOutBytes` (`sinkLsmS`, LSM.hs:831-876).

## What changed

```mermaid
flowchart LR
    F["ledger/1349_db-analyser<br/>state, tables, meta"] --> R["restore_snapshot_into_store<br/>(loadSnapshot's checks)"]
    R --> L["StateStore.loading(fresh=True)<br/>staging file"]
    L --> S["state maps<br/>(decode with the store)"]
    L --> U["utxo table<br/>(entry by entry)"]
    L --> M["rows:utxo, label"]
    S & U & M --> W["rename over the store"] --> B["SqliteTableBackend<br/>opened after"]
    B --> T["sqlite_take_snapshot<br/>(write back)"]
```

- `storage/ledger_db/v2/sqlite_snapshot.py` (new):
  - `restore_snapshot_into_store` is `loadSnapshot` with the store as the target. The
    whole restore is one `StateStore.loading(body, fresh=True)`, so a snapshot that fails
    any check never touches the store, even the CRC check that comes after the last row.
  - `sqlite_take_snapshot` writes a store version back as an in-memory snapshot. The
    `tables` file is written piece by piece from the backend's key-ordered batches.
- `consensus/shelley/snapshot_codec.py`: `stream_tables_with_hint` is the Cardano
  `decodeTablesWithHint` read entry by entry, with the same arms, version gates and
  messages. `encode_tables_with_hint_chunks` is its encoder in pieces, and
  `encode_tables_with_hint` now joins those pieces.
- `consensus/ledger/snapshot.py`: `cardano_store_snapshot_codec()`.
- `storage/ledger_db/snapshots.py`: `_read_incremental_over` takes the running CRC, so the
  restore never reads the file's pages twice.

The LedgerDB does not call this yet. The store backend still has no `Resources` methods,
because the layered table handle that would put the store under the LedgerDB is not built.
So `initialize` keeps restoring through the in-memory backend until then.

## Verification

All the evidence was written by Haskell: the ten db-analyser 11.2.4 snapshots the M7.6.4c
tests use. `packages/vibe-cardano/tests/storage/ledger_db_snapshots/test_sqlite_restore.py`
has 57 tests (one a strict xfail, below):

- Each snapshot restores to the in-memory restore's table. Every key and value matches, and
  each reads back through the backend's `fromTxOutBytes` as the in-memory `CompactTxOut`.
  The state encodes as the in-memory one, and the label is the snapshot's point.
- `sqlite_take_snapshot` with suffix `db-analyser` writes the three files db-analyser wrote,
  byte for byte.
- Every damage case outside the Conway gov state answers exactly what `load_snapshot`
  answers, and the store's label,
  UTxO rows and account rows are unchanged afterwards. The cases are L1-L12, a flipped key
  with the original checksum, an off-by-one checksum, truncated or trailing `state` and
  `tables` bytes, an empty `tables`, three `meta` failures, `Origin`, and a missing
  `tables` file (the same `FsError`).
- Inside the Conway gov state the two restores differ. With a store
  the `state` decoder decodes the gov state's pulser `psDRepState`, as Haskell decodes the
  whole gov state; `load_snapshot` keeps the gov state as one undecoded term. A
  `drepDelegs` set tagged 259 instead of 258 is `ReadSnapshotFailed` from the store
  restore (Haskell's `allowTag 258`) and loads in memory. The in-memory answer disagrees
  with Haskell, so it is a strict-xfail divergence (`chaindb.toml`, EPOCH-10, owner M7.4.3,
  whose typing of the gov state at load is held to C2); the store answer has its own test.
- A 60,000-entry table restores with chunk commits every 5,000 rows. Its peak Python
  allocation beyond the input is 4.2 MB, against 33.5 MB for the in-memory restore. A
  checksum mismatch at the end discards a staging file that already holds committed
  chunks.
- Four mutants fail the tests: a sink that lists the entries first (the memory test), no
  CRC check (3 tests), a wrong running CRC (55), and a failure that commits the staging file
  instead of discarding it (31).

## Issues Encountered & Fixed

| Issue | Fix |
|---|---|
| The flipped-key case first restored successfully: `write_case` recomputes the checksum over the damaged bytes by default. | The case passes the original snapshot's checksum, so only the data changed. |
| Review found the module and these docs claiming the store restore answers every snapshot as `load_snapshot`. That is false inside the Conway gov state: the store path decodes `psDRepState`, the in-memory path keeps the gov state undecoded. A tag-259 `drepDelegs` set loads in memory and fails here; a random byte-flip fuzz (1 to 3 flips, 1,500 cases) gave 20 cases where both fail with different texts. | The store path is the one that fails where Haskell fails, so the code stays. The claims are narrowed to what was tested, the storage gap entry records the difference, and the tag-259 case is tested both ways: the store restore refuses it as Haskell does, and the in-memory `load_snapshot`, which accepts it, is a strict-xfail divergence (`chaindb.toml`, EPOCH-10, owner M7.4.3; its typing of the gov state at load is held to C2), so the PR that fixes it sees the XPASS. |
| The restore's peak memory still grew with the table: 6.5 MB at 30,000 entries, 9.7 MB at 60,000. `tracemalloc` traced the growth to cbor2's `CBORTokenReader`, which copies a mapped input onto the heap (an 8 MB `mmap` allocates 8 MB). | This one is outside this module, and the in-memory restore makes the same copy. The test now compares the memory beyond the input's bytes, and the copy is reported as a finding. Note that `load.release_behind` cannot drop pages the reader has already copied. |

Still pending: the store backend's `openStateRefFromSnapshot` and `snapshotManager`, which
need the layered table handle; and the devnet checks of M7.6.4c, after 6.9.
