# Value-Type and Disk-Map Benchmarks (A8)

These numbers decide how the node holds its hottest values before m7.4.4 settles the
ledger-state representations. They answer Elder's decision **A8** ("benchmark the hot
value types now") and feed **A1** (UTxO tables), **A3** (disk-backed account maps,
VNODE-18) and the small-map question. Plane: VNODE-95, 96, 97, 98, 99 and VNODE-15.

!!! note "Measurements, not adoptions"
    Every library measured here (msgspec, attrs, immutables, lmdb, pydantic) is a
    benchmark-only dependency (`[dependency-groups] benchmark`, or a scratch
    interpreter for lmdb). Node code adopts no store or library from this page until
    Elder approves it.

!!! info "Elder's decisions on these numbers (2026-12-22)"
    * **VNODE-18 store: stdlib `sqlite3`** for the large account maps (accounts,
      instant stake, delegations, DReps) **and the pools' delegator sets**, behind the
      `Mapping` interface; the last k blocks' changes stay as in-memory diffs and are
      flushed in batches. No new dependency.
    * **msgspec: rejected.** Frozen `slots` dataclasses stay the convention.
    * **No `immutables` anywhere.**
    * **A1 (UTxO): sqlite too** (decided later on 2026-12-22). A1 first kept a
      memory-mapped Arrow file unless a UTxO-scale comparison said otherwise; that
      comparison, measured on Linux, is [UTxO Store Benchmarks (A1)](utxo-store.md),
      together with the account-map scaling at 1.3M, 2.6M and 5.2M accounts, and on
      it Elder chose sqlite for the UTxO tables. The mark/set/go stake snapshots and
      the DRep pulser's delegator sets go in the same store (M7.4.4c).
    * **Memory measure:** criterion 6 is judged on the node container's total cgroup
      v2 `memory.current`, page cache included; `VmRSS` and `anon`/`file` are
      breakdowns ([Memory Measurement](../preview-sync-benchmark.md)).

## How to run

One command, read-only on the database it is given:

```bash
uv run --group benchmark python benchmarks/value_types/run_all.py \
    --db <haskell cardano-node db dir> [--lmdb-python <python with lmdb>]
python benchmarks/value_types/report.py   # the tables below, from results/*.json
```

The database is any Haskell node `db/` directory with an ImmutableDB and a
`utxohd-mem` ledger snapshot (`ledger/<slot>/state` and `ledger/<slot>/tables/tvar`).
Nothing from it is copied into the repository: the scripts record counts, sizes and
timings only. Raw results are in `benchmarks/value_types/results/`. The scripts are
not part of CI; the one test (`tests/benchmark/test_memprof.py`) sits in the
benchmark tree that the default suite skips.

## The data

A preview database written by a Haskell node (Conway era, snapshot at slot
89,766,608):

* **UTxO**: all 2,811,789 entries of the snapshot's tables file. The benchmark's
  MemPack reader (`_mempack.py`, a transcription of the `MemPack` instances cited in
  its docstring) unpacks every entry and re-packs it to the same bytes, so the
  structured candidates are built from real outputs of every constructor shape.
* **Ledger state**: 33,956 accounts, 520 stake pools and 7,409 DReps from the
  snapshot's `state` file.
* **Blocks**: the newest 50,087 blocks of the ImmutableDB (3,558,963 blocks in all).

Where mainnet scale matters (the account maps), the workload is synthesised from the
real shapes: balances, deposits and the pool/DRep delegation mix of the real accounts,
and stake amounts from the real per-credential stake summed out of the UTxO.

## 1. Hot types (VNODE-99)

The node's block path is mid-rework (contracts only), so instead of profiling today's
code `hot_types.py` counts the values each real block makes the node build, whatever
their representation. Between blocks the node also holds the resident populations
from the snapshot.

Scanned 50,087 newest blocks (all Conway, era tag 7); UTxO deletes per block mean 2.67 (max 224), inserts mean 3.5 (max 653).

| value built per block | count / block |
|---|---|
| MultiAsset entry | 6.77 |
| Coin | 4.329 |
| TxOut | 3.497 |
| TxIn (spent) | 2.67 |
| TxIn (reference) | 2.094 |
| Redeemer | 1.746 |
| Datum (in output) | 1.649 |
| Header | 1.0 |
| VKeyWitness | 0.936 |
| MultiAsset entry (mint) | 0.889 |
| TxBody | 0.813 |
| TxIn (collateral) | 0.626 |
| Datum (witness) | 0.422 |
| KeyHash (required signer) | 0.174 |
| Script (witness) | 0.116 |
| TxCert | 0.045 |
| Account write (cert) | 0.03 |
| Withdrawal (RewardAccount) | 0.018 |
| Account write (withdrawal) | 0.018 |
| Cert: reg_cert | 0.015 |
| Cert: reg_drep_cert | 0.011 |
| Cert: vote_deleg_cert | 0.011 |

| resident between blocks (snapshot slot 89766608) | count |
|---|---|
| UTxO entries (TxIn + TxOut) | 2,811,789 |
| mean MemPack TxOut size | 148.7 B |
| accounts | 33,956 |
| stake pools | 520 |
| DReps | 7,409 |
| ImmutableDB blocks (one index entry each) | 3,558,963 |

On a block path the most-built values are multi-asset entries, coins, `TxOut`s and
`TxIn`s (spent, reference and collateral). What stays resident is dominated by far by
the UTxO (`TxIn` -> `TxOut`, 2.8M on preview; see [Data Architecture](../data-architecture.md)
for mainnet) and by one index entry per block (3.6M preview blocks). Accounts are the
next population (34k on preview, about 1.3M on mainnet). Account writes on preview are
rare (0.05 per block from certificates and withdrawals), but the instant stake changes
with every UTxO change (6 per block here, many more on mainnet). Pool registrations
come at about 0.001 per block (`results/hot_types.json`).

## 2. Value types (VNODE-98, VNODE-97)

Five types, each with the fields Haskell keeps:

| type | Haskell | fields |
|---|---|---|
| `txin` | `data TxIn = TxIn !TxId !TxIx`, `MemPack TxIn` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs:70-80) | tx id (32 B), index (Word16) |
| `txout` | `BabbageTxOut` compact constructors, `MemPack` tags 0-5 (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:193-215) | tag, compact address, coin, packed multi-asset, datum, script |
| `credential` | `Credential`, `MemPack` tag + 28-byte hash (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Credential.hs:105-120) | tag, hash |
| `account` | `ConwayAccountState` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/Account.hs:60-80; CBOR 127-134) | balance, deposit, pool, DRep |
| `header` | ImmutableDB secondary-index `Entry` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ImmutableDB/Impl/Index/Secondary.hs:97-104) | block offset, header offset, header size, CRC, hash, slot |

Candidates: `tuple`; `namedtuple`; `dataclass` (frozen, slots); `attrs` (frozen,
slots); `msgspec` (`Struct`, frozen, `array_like`); `msgspec_nogc` (the same with
`gc=False`); `packed` (a `bytes` subclass with `__slots__ = ()` over the Haskell byte
layout, fields read through properties); `bytes` (plain `bytes` over the same layout,
fields read by module-level functions); `pycardano` (its own class, from
`vendor/pycardano` at the pinned commit of Elder's fork, where it has one); `pydantic`
(reference row only).

Method: every (type, candidate) runs in three fresh interpreters over 1,000,000 real
values; the tables show the median, with the min-max over the three runs where they
differ. **B requested (tracemalloc)** is what the build asked the allocator for,
fields included. pymalloc hands out blocks in 16-byte steps, so **B footprint** (every
traced allocation of a 200,000-instance build rounded up to 16 bytes) is the real heap
cost and the decision metric; it agrees with the RSS column to within 1-25 B for
`txin`, `credential`, `account` and `header`. For `txout`, the largest builds, RSS moved
by up to 160 B between runs and fell below the footprint because the shared machine
swapped pages out during the runs, so RSS is not used to rank there.
**GC-tracked objects / instance** counts what the cyclic garbage collector has to
walk, and the next column times one full `gc.collect()` with all 1,000,000 instances
alive (CPython untracks tuples that hold only atomic values, so their count is 0).
Timings are the best of five runs over 200,000 values. "Wire" is the Haskell byte layout (MemPack for
`txin`/`txout`/`credential`, a fixed record for `account`, the 56-byte secondary entry
for `header`). The CBOR round trip decodes with `vibe.cardano.binary` and encodes with
`legacy_cbor` (the cbor2 6.x fork; decision B2); every round trip is checked to give back the same bytes.

#### `txin` (1,000,000 instances, median of 3 fresh interpreters)

| candidate | B requested (tracemalloc) | B footprint (16-B blocks; min-max) | B RSS (min-max) | GC-tracked objects / instance | full gc.collect() with N alive (ms) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tuple | 129.3 | 144.2 | 144.9 | 0.0 | 8.4 | 36.2 | 148.0 | 22.9 (`index`) | 35.0 | 49.4 | 209.1 | 3420.4 |
| namedtuple | 137.3 | 160.2 | 161.0 | 1.0 | 115.9 | 111.4 | 226.1 | 28.1 (`index`) | 49.8 | 57.0 | 311.1 | 3741.7 |
| dataclass | 113.3 | 128.2 | 128.9 (123.0-128.9) | 1.0 | 35.0 | 146.7 | 280.4 | 23.5 (`index`) | 92.3 | 149.5 | 376.0 | 4714.5 |
| attrs | 129.3 | 144.2 | 144.9 | 1.0 | 36.8 | 142.0 | 265.2 | 22.8 (`index`) | 87.1 | 149.5 | 354.9 | 3607.9 |
| msgspec | 113.3 | 128.2 | 128.9 | 0.0 | 7.9 | 38.4 | 152.7 | 22.8 (`index`) | 41.0 | 66.1 | 243.9 | 3481.6 |
| msgspec_nogc | 97.3 | 112.2 | 112.8 | 0.0 | 7.0 | 30.5 | 145.3 | 22.5 (`index`) | 40.5 | 65.8 | 247.1 | 3450.6 |
| packed | 88.0 | 96.0 | 96.5 | 1.0 | 23.0 | 154.1 | 67.4 | 87.6 (`index`) | 35.6 | 40.3 | 260.4 | 3906.5 |
| bytes | 67.0 | 80.0 | 80.4 | 0.0 | 5.7 | 85.5 | 81.8 | 91.2 (`index`) | 33.6 | 35.1 | 491.6 | 3928.9 |
| pycardano | 233.3 | 256.2 | 257.4 | 2.0 | 117.2 | 149.6 | 248.4 | 23.2 (`index`) | 203.7 | 344.6 | 326.9 | 3606.1 |
| pydantic | 561.3 | 592.2 | 598.0 (563.8-598.0) | 3.0 | 179.8 | 946.4 | 1011.2 | 42.8 (`index`) | 134.6 | 439.3 | 985.3 | 4916.6 |

#### `txout` (1,000,000 instances, median of 3 fresh interpreters)

| candidate | B requested (tracemalloc) | B footprint (16-B blocks; min-max) | B RSS (min-max) | GC-tracked objects / instance | full gc.collect() with N alive (ms) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tuple | 317.4 | 323.3 | 288.2 (261.6-332.1) | 0.0 | 16.9 | 74.5 | 800.6 | 23.5 (`coin`) |  |  | 1515.4 |  |
| namedtuple | 325.4 | 339.3 | 195.9 (188.6-348.7) | 1.0 | 67.8 | 161.1 | 936.9 | 27.9 (`coin`) |  |  | 1619.4 |  |
| dataclass | 301.4 | 307.3 | 265.0 (155.9-316.1) | 1.0 | 60.8 | 358.7 | 1108.1 | 22.3 (`coin`) |  |  | 1890.1 |  |
| attrs | 317.4 | 323.3 | 175.4 (174.8-288.3) | 1.0 | 73.5 | 300.2 | 1038.6 | 22.3 (`coin`) |  |  | 1799.4 |  |
| msgspec | 301.4 | 307.3 | 316.1 | 0.0 | 15.3 | 69.2 | 808.3 | 22.1 (`coin`) |  |  | 1574.5 |  |
| msgspec_nogc | 285.4 | 291.3 | 300.0 (300.0-300.1) | 0.0 | 14.3 | 57.7 | 778.4 | 21.8 (`coin`) |  |  | 1526.8 |  |
| packed | 201.9 | 208.2 | 217.6 | 1.0 | 66.5 | 844.7 | 83.1 | 270.5 (`coin`) |  |  | 3855.0 |  |
| bytes | 181.8 | 191.7 | 200.8 (200.8-200.9) | 0.0 | 17.4 | 771.5 | 113.1 | 286.6 (`coin`) |  |  | 4188.4 |  |
| pycardano | 1196.4 | 1257.7 | 1112.7 (1101.2-1112.9) | 8.1 | 562.1 | 4989.8 | 6151.3 | 23.7 (`coin`) |  |  |  |  |
| pydantic | 1317.4 | 1331.3 | 1251.4 (1209.2-1362.7) | 3.0 | 252.1 | 1276.7 | 2050.5 | 40.9 (`coin`) |  |  | 2677.3 |  |

#### `credential` (1,000,000 instances, median of 3 fresh interpreters)

| candidate | B requested (tracemalloc) | B footprint (16-B blocks; min-max) | B RSS (min-max) | GC-tracked objects / instance | full gc.collect() with N alive (ms) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tuple | 125.0 | 128.0 | 128.6 (128.6-128.7) | 0.0 | 6.7 | 37.4 | 103.6 | 21.6 (`hash`) | 37.8 | 52.9 | 181.7 | 3466.5 |
| namedtuple | 133.0 | 144.0 | 144.6 (144.6-144.7) | 1.0 | 37.4 | 109.9 | 184.1 | 28.1 (`hash`) | 37.0 | 55.8 | 291.0 | 3612.3 |
| dataclass | 109.0 | 112.0 | 112.5 (112.5-112.6) | 1.0 | 32.7 | 138.1 | 211.9 | 21.9 (`hash`) | 85.1 | 148.0 | 325.0 | 3648.4 |
| attrs | 125.0 | 128.0 | 128.6 | 1.0 | 54.6 | 149.4 | 218.1 | 21.0 (`hash`) | 93.5 | 150.4 | 329.9 | 3687.4 |
| msgspec | 109.0 | 112.0 | 112.6 | 0.0 | 7.9 | 39.0 | 106.4 | 22.8 (`hash`) | 43.3 | 61.0 | 215.4 | 3483.7 |
| msgspec_nogc | 93.0 | 96.0 | 96.5 (96.4-96.5) | 0.0 | 6.5 | 29.9 | 97.0 | 22.3 (`hash`) | 41.7 | 62.2 | 207.9 | 3480.5 |
| packed | 80.0 | 80.0 | 80.4 | 1.0 | 21.0 | 162.3 | 65.6 | 45.5 (`hash`) | 35.4 | 41.9 | 228.2 | 3745.3 |
| bytes | 62.0 | 64.0 | 64.3 (64.3-64.4) | 0.0 | 5.2 | 105.0 | 85.3 | 53.5 (`hash`) | 34.8 | 34.9 | 472.2 | 4052.9 |
| pycardano | 229.0 | 240.0 | 241.0 (237.4-241.0) | 2.0 | 93.5 | 209.7 | 254.1 | 22.4 (`hash`) | 75255.2 | 76235.1 | 361.3 | 3739.4 |
| pydantic | 557.0 | 576.0 | 581.6 | 3.0 | 145.7 | 688.9 | 739.8 | 37.4 (`hash`) | 120.7 | 398.9 | 805.9 | 4320.8 |

#### `account` (1,000,000 instances, median of 3 fresh interpreters)

| candidate | B requested (tracemalloc) | B footprint (16-B blocks; min-max) | B RSS (min-max) | GC-tracked objects / instance | full gc.collect() with N alive (ms) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tuple | 155.9 | 157.2 | 157.8 (157.8-157.9) | 0.0 | 9.1 | 53.1 | 278.7 | 26.7 (`balance`) |  |  | 544.3 | 4432.0 |
| namedtuple | 163.9 | 173.2 | 173.9 | 1.0 | 45.4 | 126.5 | 357.9 | 29.9 (`balance`) |  |  | 673.2 | 4581.3 |
| dataclass | 139.9 | 141.2 | 141.8 | 1.0 | 40.9 | 250.7 | 489.5 | 24.9 (`balance`) |  |  | 812.5 | 4768.7 |
| attrs | 155.9 | 157.2 | 157.9 | 1.0 | 44.0 | 218.5 | 457.5 | 25.1 (`balance`) |  |  | 774.5 | 4701.4 |
| msgspec | 139.9 | 141.2 | 141.8 | 0.0 | 9.1 | 50.8 | 271.8 | 26.7 (`balance`) |  |  | 576.4 | 4475.8 |
| msgspec_nogc | 123.9 | 125.2 | 125.7 (125.7-125.8) | 0.0 | 7.8 | 41.6 | 261.1 | 26.0 (`balance`) |  |  | 561.3 | 4491.2 |
| packed | 128.0 | 128.0 | 129.1 | 1.0 | 30.3 | 353.6 | 60.4 | 90.8 (`balance`) |  |  | 828.0 | 5402.3 |
| bytes | 107.0 | 112.0 | 113.1 | 0.0 | 6.9 | 284.9 | 82.6 | 98.5 (`balance`) |  |  | 1080.4 | 5551.7 |
| pycardano | no such type in this library |  |  |  |  |  |  |  |  |  |  |  |
| pydantic | 571.9 | 589.2 | 594.8 | 3.0 | 157.2 | 839.0 | 1049.8 | 42.3 (`balance`) |  |  | 1332.4 | 5505.9 |

#### `header` (1,000,000 instances, median of 3 fresh interpreters)

| candidate | B requested (tracemalloc) | B footprint (16-B blocks; min-max) | B RSS (min-max) | GC-tracked objects / instance | full gc.collect() with N alive (ms) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| tuple | 284.8 | 303.8 | 305.1 | 0.0 | 10.0 | 54.2 | 452.2 | 23.5 (`slot`) |  |  | 678.7 |  |
| namedtuple | 292.8 | 319.8 | 321.7 | 1.0 | 59.3 | 128.2 | 550.4 | 28.4 (`slot`) |  |  | 867.0 |  |
| dataclass | 268.8 | 287.8 | 289.0 | 1.0 | 129.9 | 318.2 | 739.6 | 23.1 (`slot`) |  |  | 1072.1 |  |
| attrs | 284.8 | 303.8 | 305.1 (305.0-305.1) | 1.0 | 55.0 | 262.5 | 702.7 | 23.3 (`slot`) |  |  | 1013.5 |  |
| msgspec | 268.8 | 287.8 | 289.0 | 0.0 | 13.3 | 50.3 | 455.9 | 23.8 (`slot`) |  |  | 784.3 |  |
| msgspec_nogc | 252.8 | 271.8 | 272.9 (272.9-273.0) | 0.0 | 9.4 | 42.1 | 447.2 | 22.3 (`slot`) |  |  | 781.8 |  |
| packed | 112.0 | 112.0 | 113.1 | 1.0 | 21.6 | 320.2 | 61.8 | 86.8 (`slot`) |  |  | 841.4 |  |
| bytes | 89.0 | 96.0 | 96.5 | 0.0 | 6.1 | 261.6 | 81.8 | 94.3 (`slot`) |  |  | 1119.6 |  |
| pycardano | no such type in this library |  |  |  |  |  |  |  |  |  |  |  |
| pydantic | 1284.8 | 1311.8 | 1335.5 | 3.0 | 197.3 | 1125.4 | 1563.7 | 38.9 (`slot`) |  |  | 1757.1 |  |

What the numbers say:

* **Plain `bytes` over the Haskell layout is the smallest representation of every
  type**, 16 B below the `bytes` subclass (`packed`): a subclass is a heap type, so
  each instance carries a GC header and is tracked by the cyclic collector. Footprint
  per `TxIn` 80 B (packed 96 B, slots dataclass 128 B, tuple 144 B, pycardano 256 B);
  per `TxOut` 192 B (packed 208 B, best structured 291-323 B, pycardano 1,258 B); per
  `Credential` 64 B; per `header` entry 96 B against 272-320 B as objects.
* **Garbage-collector cost follows tracking, not size.** With 1,000,000 `TxOut`s
  alive, one full `gc.collect()` takes 17 ms for plain bytes (untracked), 61-74 ms for
  the packed subclass, the slots dataclass and attrs (one tracked object each) and
  562 ms for pycardano (8 tracked objects per output). CPython untracks tuples of
  atomic values and msgspec untracks structs whose fields cannot hold references, so
  both stay near the plain-bytes figure.
* **Bytes cost on field reads.** Reading a field through a property or a module
  function costs about 90 ns for `TxIn`'s index and 270-290 ns for `TxOut`'s coin
  (MemPack must be walked), against about 22 ns for an attribute. Built from the wire,
  bytes are the fastest (60-115 ns: the wire *is* the value) against 97-1,110 ns for
  the structured candidates.
* **As dict keys**, bytes (subclass or plain) and tuples are the fastest (bytes cache
  their hash): 35-53 ns per lookup, against about 150 ns for a frozen `dataclass` or
  `attrs` class, which hashes and compares in Python.
* **msgspec** measured as the fastest structured candidate (the size of a slots
  dataclass, 16 B less with `gc=False`, tuple-fast to build). **Elder rejected it
  (2026-12-22): frozen slots dataclasses stay the convention** for structured records;
  the numbers are kept here as the record of what was measured.
* **pycardano's classes** cost 2-5x the memory and hash slowly:
  `TransactionInput.__hash__` hashes `str(transaction_id) + str(index)` and
  `StakeCredential.__hash__` CBOR-encodes the credential on every call (about 75 µs
  per dict operation). They are fine at the edges (building and signing transactions)
  but not as keys of resident state; the hash fixes belong in the pycardano fork (B3).
* **pydantic** costs 4-5x the memory of a dataclass; reference only.

## 3. Disk-backed maps for the account state (VNODE-18, A3)

`disk_maps.py` holds the large account maps (accounts, and the instant stake per
credential) at mainnet scale in each candidate store, applies the same reads and
writes to each, and computes the epoch-boundary stake distribution (pool and DRep)
the way `snapShotFromInstantStake` does (active stake = instant stake + reward
balance, grouped by the account's delegation;
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:619;
instant stake: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/State/Stake.hs:57-60).
Every store must produce the same distribution as the in-RAM dict, before and after
compaction (checked by digest).

* `dict`: today's in-RAM baseline (Python dicts of tuples).
* `sqlite`: stdlib `sqlite3`, WAL, `synchronous=NORMAL`, `WITHOUT ROWID` tables with
  blob keys, a 16 MiB page cache; the distribution is one SQL `GROUP BY`. With
  `NORMAL` a commit is not fsynced; the WAL is fsynced at each checkpoint, so a power
  loss can drop the latest commits but leaves a consistent file.
* `sqlite_full`: the same with `synchronous=FULL` and `fullfsync=ON`: every commit is
  durable (macOS `F_FULLFSYNC`; `fullfsync` is a no-op on Linux, where `fsync` is
  already a full flush). The upper bound of a durable flush.
* `sqlite_idx`: `sqlite` plus partial indexes on the pool and DRep columns, so each
  pool's `spsDelegators` and each DRep's `drepDelegs` (see section 4) can be read from
  the account rows instead of being held in RAM.
* `arrow`: one sorted Arrow IPC file per map, memory-mapped with zero-copy numpy views,
  plus a delta dict for writes since the last compaction; the distribution is
  vectorised in numpy; compaction rewrites the files at the epoch boundary.
* `lmdb`: reference only, from a scratch interpreter, opened with `sync=False,
  metasync=False` (no fsync per commit, comparable to `sqlite`).

Each store is built by one process and measured by a fresh one, so its file is in the
OS page cache: the reads are **warm**. A cold read after a reboot adds a disk read per
page miss. The dataset delegates accounts to pools uniformly (123 delegators in the
largest pool), so the per-pool delegator read below is for a small pool.

Dataset: 1,300,000 accounts, 1,039,583 instant-stake entries, 3,000 pools, 1,500 DReps (shapes from 33,956 real accounts and 261,686 real stake credentials).

| metric | dict | sqlite | arrow | lmdb |
|---|---|---|---|---|
| RSS idle (MB) | 344.7 | 0.7 | 164.7 | 0.2 |
| RSS after reads (MB) | 345.0 | 20.7 | 164.8 | 139.8 |
| peak RSS in scan (MB) | 345.1 | 4.7 | 279.0 | 254.6 |
| RSS at end (MB) | 345.1 | 30.6 | 778.2 | 254.5 |
| point read (µs) | 0.64 | 3.0 | 2.52 | 2.17 |
| account write (µs) | 2.17 | 27.25 | 2.83 | 15.2 |
| stake write (µs) | 0.71 | 22.65 | 0.32 | 12.3 |
| stake write, one batch + commit per block (µs) | 0.42 | 22.27 | 0.13 | 18.23 |
| stake write, commit per 100 blocks (µs) | 0.42 | 10.83 | 0.15 | 10.69 |
| stake distribution (s) | 0.46 | 0.65 | 0.71 | 3.66 |
| compaction (s) | 0.0 | 0.0 | 0.48 | 0.2 |
| bulk build (s) |  | 2.72 | 0.47 | 0.89 |
| on disk (MB) |  | 240.9 | 163.1 | 187.4 |
| same distribution as dict | True | True | True | True |

What the numbers say:

* Every store rebuilds the stake distribution well inside VNODE-18's 5 s budget at
  1.3M accounts (sqlite 0.65 s in one SQL query, Arrow 0.7 s vectorised plus 0.5 s
  compaction, lmdb 1.3-3.7 s in a Python cursor loop; the dicts take 0.5 s), and every
  store gives the same distribution as the dicts.
* **sqlite keeps the resident set bounded by its page cache**: under 1 MB idle and
  about 20-50 MB after the point reads and through the epoch scan (earlier runs:
  49 MB peak), against about 345 MB for the dicts. Its cost is writes: about 22-27 µs
  per row when every block commits, 10.8 µs when commits come every 100 blocks (the
  LedgerDB keeps the last k blocks' changes in memory anyway, so only changes that
  can no longer roll back need to reach the store). Point reads take about 3 µs.
* **Durability costs about 3x per commit.** With every commit fsynced (`sqlite_full`)
  a per-block commit costs 75 µs per row instead of 23 µs; flushed every 100 blocks it
  costs 14.7 µs instead of 10.4 µs. Because the store only receives changes older than
  k blocks, it can commit in large batches and record the slot of the last flush in
  the same transaction: after a power loss the node reopens a consistent file at that
  slot and replays forward, as Haskell replays from its newest snapshot.
* **The in-RAM diffs in front of the store are part of the cost.** The last k = 2160
  blocks' instant-stake changes stay in RAM until they can no longer roll back: 2 MB at
  preview's 6 changes per block, 33 MB at 100 per block (about 160 B per entry), on
  top of the store's own figures.
* **Indexing the delegation columns** (`sqlite_idx`) makes per-pool delegator sets
  cheap to read (0.1 ms for one small pool, 0.11 s for all 384,202 delegator rows in
  key order, which is what encoding the snapshot needs; both scale linearly) but costs
  70 MB more on disk, about 2x per account write (59 µs against 32 µs), and the query
  planner then answers the stake distribution through the index (2.1 s against
  0.7 s; still inside the 5 s budget, and fixable with a planner hint). This is a
  **trade-off, not a decision**: partial indexes on the account rows against, for
  example, a separate `(pool, credential)` table written by the same flush. M7.4.4b,
  which builds the store, measures both on its real write path before choosing.
* **Timings move between runs.** lmdb measured 12-18 µs per write and 3.7 s per
  distribution in the first run and 2-7 µs and 1.3 s in the second, on the same
  machine under a load of 10-25. The ranking of resident memory does not move.
* **A memory-mapped file is not free in RSS.** On this machine the Arrow store was
  resident at its full file size (165 MB) as soon as it opened (its pages were in the
  page cache from the build), and the naive compaction in the benchmark held extra
  copies (778 MB at the end). lmdb's resident set grows with every page touched
  (140-352 MB). The kernel can drop clean file pages under pressure, but until it does
  they count, so a store whose working set is a bounded cache is the safer fit. Since
  2026-12-22 criterion 6 is judged on the container's cgroup `memory.current` (page
  cache included), so the page cache that sqlite's reads fill is charged to the
  container too (as reclaimable file pages), and the gap to lmdb narrows there.
* RSS deltas below zero in the raw results (`sqlite_idx`) are the shared machine
  swapping pages out mid-run; the sqlite figures that are positive agree with its
  16 MiB page cache plus the Python result dicts.

## 4. Small maps: dict vs `immutables.Map` over k = 2160 states

`small_maps.py` keeps the last 2160 versions of the pool map (3,000 real pool
parameter records, resampled) and of the protocol parameters (31 fields) while blocks
apply updates.

The pinned ledger's pool map is not only parameters. `StakePoolState` carries
`spsDelegators :: Set (Credential Staking)`
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:162-183,
encoded in the NES at :221-234; added in cardano-ledger-core 1.19), and every
delegation change edits two of those sets (`unDelegReDelegStakePool`,
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:290-306).
`DRepState` keeps the same kind of set, `drepDelegs`
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:166-170).
So "3,000 pools" holds every pool-delegated credential, about a million on mainnet. The
preview snapshot used here predates the field (its pool values have 9 fields), so a
second scenario rebuilds it: 1.3M delegators over 3,000 pools, per-pool sizes
resampled from preview's real (heavily skewed) delegator counts, and each delegation
change moves a delegator from a pool to another, both picked in proportion to size. `dict_copy` copies the dict for every block; `dict_cow` lets
consecutive states share one dict and copies it only when a block changes it;
`hamt` is `immutables.Map`.

| map | updates / block | approach | distinct maps in k states | MB for k states (tracemalloc) | RSS delta (MB) | apply (µs / block) | lookup (ns) |
|---|---|---|---|---|---|---|---|
| pools | 0.001 | dict_copy | 2160 | 303.95 | 485.1 | 19.12 | 15.9 |
| pools | 0.001 | dict_cow | 3 | 0.44 | 0.6 | 0.04 | 16.0 |
| pools | 0.001 | hamt | 3 | 0.14 | 0.2 | 0.48 | 29.9 |
| pools | 0.01 | dict_copy | 2160 | 303.95 | 488.6 | 20.23 | 16.5 |
| pools | 0.01 | dict_cow | 25 | 3.54 | 4.1 | 0.14 | 17.6 |
| pools | 0.01 | hamt | 25 | 0.15 | 0.3 | 0.51 | 29.6 |
| pools | 0.1 | dict_copy | 2160 | 303.95 | 486.2 | 20.13 | 17.3 |
| pools | 0.1 | dict_cow | 196 | 27.6 | 58.5 | 1.54 | 16.0 |
| pools | 0.1 | hamt | 196 | 0.28 | 0.5 | 0.89 | 29.4 |
| pools | 1.0 | dict_copy | 2160 | 303.95 | 388.6 | 22.1 | 16.7 |
| pools | 1.0 | dict_cow | 2160 | 303.95 | 398.6 | 21.16 | 15.9 |
| pools | 1.0 | hamt | 2160 | 1.77 | 2.6 | 4.45 | 31.1 |
| pparams | 5e-05 | dict_copy | 2160 | 1.74 | 2.0 | 0.88 | 12.4 |
| pparams | 5e-05 | dict_cow | 1 | 0.02 | 0.0 | 0.02 | 11.0 |
| pparams | 5e-05 | hamt | 1 | 0.02 | 0.1 | 0.03 | 15.3 |
| pparams | 1.0 | dict_copy | 2160 | 1.74 | 2.1 | 0.91 | 15.0 |
| pparams | 1.0 | dict_cow | 2160 | 1.74 | 2.0 | 1.11 | 13.2 |
| pparams | 1.0 | hamt | 2160 | 0.99 | 1.4 | 3.12 | 18.5 |

At the measured churn (about 0.001 pool certificates per block on preview; protocol
parameters change at most once per epoch) copy-on-write dicts cost well under 4 MB
for all 2160 states, and lookups are about 40 % faster than the HAMT's. The HAMT only
pays off if a small map changes in a large fraction of blocks (27.6 MB against 0.3 MB
at 0.1 updates per block; 304 MB against 1.8 MB at one per block). Copying the whole
map per block (`dict_copy`) is never acceptable (304 MB for the pools).

**That holds for the pool parameters, not for the delegator sets.** With
`spsDelegators` inside each pool value, one version alone costs 54-66 MB of set
tables (the 29-byte credentials themselves come on top, unless they are shared with
the account map), and a copy-on-write dict must copy the two changed sets on every
delegation: 13 MB more for k states at preview's 0.002 delegations per block, 61 MB
at 0.02 and 595 MB at 0.2. A HAMT for the pool map and for each set stays at
0.05-1.3 MB. Preview's 0.002 per block is far below mainnet's rate, so the sets must
not be held as copied Python sets across the k states. Two ways out were measured:

* read them from the A3 store (`sqlite_idx` in section 3: no delegator set in RAM at
  all; 70 MB more on disk and slower account writes), keeping the pool map to its
  parameters, where a copy-on-write dict is enough; or
* keep them in RAM as `immutables.Map` (54 MB for one version, about 1 MB more for
  the k states; a new C dependency).

**Elder chose the first (2026-12-22):** the delegator sets live in the sqlite store
with the accounts; `immutables` is not used anywhere. `drepDelegs` goes the same way
for DReps. Whether the sets are read through partial indexes on the account rows or
kept as their own table is the trade-off in section 3, left to M7.4.4b to measure. The
NES keeps its Haskell shape and CBOR bytes either way: the sets are streamed into
`spsDelegators` / `drepDelegs` in key order when a snapshot is encoded.

## 5. Per-component memory attribution (VNODE-15)

`vibe.tools.memprof.ComponentProfiler` attributes a process's memory to components
three independent ways: the deep size of each component's root objects (shared
objects charged once), the RSS step while each component is built, and tracemalloc's
allocation sites grouped by source file. Native buffers tracemalloc cannot see are
reported as their own rows (the pyarrow memory pool).

`component_baseline.py` is the first baseline: it builds the components the
pre-rework node keeps in RAM from the same preview database (the legacy ImmutableDB
hash index, a VolatileDB of the newest 2160 blocks, the legacy Arrow-plus-dict
LedgerDB loaded with the whole UTxO, and the legacy `DelegationState`), once untraced
and once traced.

| component | entries | owned, Python (MB) | owned, Arrow pool (MB) | B / entry | RSS step (MB) | owned / RSS step | traced during step (MB) |
|---|---|---|---|---|---|---|---|
| ImmutableDB index | 3,558,963 | 910.1 |  | 268 | 939.6 | 0.97 | 950.2 |
| VolatileDB | 2,160 | 5.1 |  | 2476 | 7.3 | 0.7 | 5.1 |
| LedgerDB (UTxO tables) | 2,811,789 | 414.7 | 490.0 | 337 | 1642.7 | 0.55 | 425.5 |
| Ledger state (accounts, pools, DReps) | 33,954 | 5.0 |  | 154 | -162.8 | n/a | 31.8 |

Whole process: RSS grew 1524 MB; owned + native 1825 MB (ratio 1.198).

The ImmutableDB row is the legacy store, deleted in M7.2.7. The script now opens the
Haskell-format ImmutableDB in place instead (`run._open_immutable_db`, over symlinked
chunk files and copied index files, so the source database is untouched); it keeps the
current chunk's and a bounded cache of past chunks' indexes in RAM rather than one entry
per block. Its row on the preview database is to be rerun (M7.2.7 PR, pending).

The script measures the pre-rework node: the legacy LedgerDB (`storage.ledger`) and
the run shell's `_open_immutable_db` were deleted at the M7.6.9d ChainDB cutover, so it
runs only at a commit before that cutover, and `run_all.py` no longer runs it. The
ported LedgerDB's memory is measured on the soak, not here.

**Accuracy.** The owner attribution agrees with tracemalloc's live-heap growth during
each step to within 5 % for the ImmutableDB index (910 MB against 950 MB), the
LedgerDB (415 MB against 426 MB) and the VolatileDB; on the small ledger-state step
the traced run kept 27 MB that no component owns (decoder leftovers). Against RSS the
picture is noisier: 0.97 of the ImmutableDB step, but 0.55 of the LedgerDB step, whose
build leaves about 700 MB of freed temporary objects in the allocator; and the shared
machine was swapping during the run, which lowers RSS unpredictably (the
whole-process ratio swung from 0.73 to 1.2 between runs). VNODE-15's "within 10 % of
RSS" therefore has to be checked on a dedicated host: the preview soak. Allocation-site
grouping is meant for a running node, where node code does the allocating; in this
script the builder code allocates, so the table shows the per-step traced bytes.

The baseline backs decisions A1 and A4 with numbers: the legacy ImmutableDB index
costs 268 B per block, and the legacy LedgerDB 337 B per UTxO entry (Python dict index
plus Arrow columns) while storing only coin, address and datum hash.
**The comparison with the Haskell node's RSS on the same sync run is for the preview
soak** (m7.0.13's external sampler measures the process RSS; this harness gives the
breakdown inside it); this local run has no Haskell process beside it.

## Recommendations

```mermaid
flowchart LR
  subgraph disk["On disk, read through a bounded cache"]
    UTXO["UTxO tables (A1, decided)<br/>sqlite3, the one ledger store<br/>key = tx id + index big-endian, value = MemPack TxOut"]
    ACC["Accounts, instant stake, delegations, DReps,<br/>pools' delegator sets (A3, decided)<br/>sqlite3 rows keyed by packed Credential"]
    IDX["ImmutableDB index (A4)<br/>Haskell index files, 56-byte entries"]
  end
  subgraph ram["In RAM, shared across the k = 2160 states"]
    DIFF["Last k blocks' diffs<br/>dicts of plain bytes"]
    SMALL["Pool parameters: copy-on-write dict<br/>PParams: one frozen record"]
    DIST["Stake distribution<br/>computed at the epoch boundary"]
  end
  BLK["Block being validated<br/>structured views, transient"] --> DIFF
  DIFF -- "flushed once past k" --> UTXO
  DIFF -- "flushed once past k" --> ACC
  ACC -- "one scan per epoch" --> DIST
```

The benchmark machine was shared (see Caveats): memory columns are exact, timings
rank candidates but vary by up to 2x between runs.

| value / map | recommendation | numbers behind it | status |
|---|---|---|---|
| `TxIn` (store keys, diff keys) | **plain 34-byte `bytes`**, fields read by functions; a Haskell-named class only as a thin view where code needs one (the B3 type audit decides the class) | 80 B vs 96 B (`bytes` subclass), 128 B (slots dataclass), 144 B (tuple), 256 B (pycardano); not GC-tracked; dict lookup 35 ns vs 150 ns (dataclass) | no new dependency; ordered stores key it as tx id + index **big-endian** (`Ord TxIn`), not the MemPack bytes |
| `TxOut` (store values, k-state diffs) | **plain MemPack `bytes`**, unpacked on demand; a structured view only on the validation path | 192 B vs 208 B (subclass), 291-323 B structured, 1,258 B pycardano; full `gc.collect()` over 1M: 17 ms vs 61-74 ms; reading `coin` costs about 290 ns vs 22 ns | no new dependency |
| `Credential` (account key) | **plain 29-byte `bytes`** (tag + hash) | 64 B vs 80-128 B; pycardano's `StakeCredential` hash costs about 75 µs | no new dependency |
| account entry (`ConwayAccountState`) | lives in the sqlite store; in RAM only while a block or the epoch boundary uses it, as a **frozen slots dataclass** | structured candidates 125-173 B (slots dataclass 141 B); plain bytes 112 B | decided (Elder, 2026-12-22: msgspec rejected) |
| header / per-block index entry | **no per-block Python objects** (A4: Haskell's index files, mmap'd); any cache holds the **56-byte entry as plain bytes** | 96 B vs 272-320 B as objects; the legacy index costs 268 B per block | no new dependency |
| structured hot records in general | **frozen slots dataclass** | msgspec measured 3-6x faster to build and 16 B smaller with `gc=False` | decided (Elder, 2026-12-22): msgspec rejected |
| large account maps and the pools' delegator sets (accounts, instant stake, delegations, DReps, `spsDelegators`, `drepDelegs`) | **stdlib `sqlite3`** (WAL, `WITHOUT ROWID`, blob keys, bounded page cache) behind a `Mapping`; the last k blocks' changes as in-memory diffs, flushed in batches | RSS 29-33 MB at 1.3M-5.2M accounts vs 345 MB of dicts at 1.3M; stake distribution 0.5-2.6 s (< 5 s); see [UTxO Store Benchmarks](utxo-store.md#account-map-scaling-vnode-18-sqlite-against-arrow) for the scaling | decided (Elder, 2026-12-22); index vs separate table for the delegator sets: M7.4.4b measures |
| UTxO tables (A1) | **sqlite3 for the UTxO too** | committed memory is a wash: sparse-index Arrow 7-9 MB, sqlite 13 MB at 2.8M-11.2M entries; a mapped Arrow file refills RSS to the whole 2 GB file between flushes at 20x preview's rates, sqlite stays at its cache; sqlite needs no LSM/recovery layer of our own but costs slower lookups and full-copy snapshots; details on [UTxO Store Benchmarks](utxo-store.md) | decided (Elder, 2026-12-22): sqlite; built by modules 6.3 and 6.4, Arrow storage code deleted by 6.9 |
| stake pools (~3k), parameters only | **dict, copy-on-write** across the k states | 0.44 MB for 2160 states at preview's churn, 3.5 MB at 10x it; lookups 16 ns vs 30 ns for the HAMT | decided: no `immutables` anywhere |
| protocol parameters | **one shared frozen record**, replaced at the epoch boundary | 0.02 MB for all 2160 states | no new dependency |
| pycardano types | at the edges only (building and signing transactions), not as resident or keyed state | 2-5x the memory; `TransactionInput` hashes a string, `StakeCredential` CBOR-encodes on every hash | fix the hashes in the fork (B3) |

## Caveats

* **Loaded machine.** The benchmark machine was under heavy, variable load during the
  runs (load averages of 10-80, with swapping). Each result row records
  the load average. tracemalloc sizes and object counts are exact and unaffected;
  timings are best-of-five and good for ranking candidates, not as absolute numbers;
  RSS figures can read low when the system compresses or swaps pages.
* **Preview shapes.** Account shapes (29 % pool-delegated, 70 % zero reward balance)
  come from preview; mainnet has more delegated accounts and non-zero balances.
  Pool and protocol-parameter churn rates are preview's.
* **Ordering.** Packed `TxIn` bytes store the index little-endian (MemPack), so their
  byte order is not Haskell's `Ord TxIn` (tx id, then numeric `TxIx`; derived at
  TxIn.hs:71) for indices of 256 and above. Anything ordered by `TxIn` (input sets,
  a sorted UTxO file) must sort by `(tx_id, index)`, not by the raw bytes. The A1
  benchmark keys its stores by tx id + index big-endian, whose byte order is
  `Ord TxIn`; Haskell's own LSM backend keys by the MemPack bytes and lets its storage
  order differ (LedgerSeq.hs:116-120).
* **Block path.** The per-block counts are representation-independent counts from
  real blocks, not a profile of today's code: the node's block path is being rebuilt.
  VNODE-96 (decode-validate-store of 1000 blocks with each candidate) needs the m7.4
  rules and is left for when they land.
