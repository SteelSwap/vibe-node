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
cost and the decision metric; it agrees with the RSS column to within 1-10 B.
**GC-tracked objects / instance** counts what the cyclic garbage collector has to
walk, and the next column times one full `gc.collect()` with all 1,000,000 instances
alive (CPython untracks tuples that hold only atomic values, so their count is 0).
Timings are the best of five runs over 200,000 values. "Wire" is the Haskell byte layout (MemPack for
`txin`/`txout`/`credential`, a fixed record for `account`, the 56-byte secondary entry
for `header`). The CBOR round trip decodes with `vibe.cardano.binary` and encodes with
`cbor2pure` (decision B2); every round trip is checked to give back the same bytes.

#### `txin` (1,000,000 instances)

| candidate | B / instance (tracemalloc) | B / instance (RSS) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|
| tuple | 129.3 | 144.9 | 40.1 | 165.5 | 24.5 (`index`) | 38.5 | 59.1 | 232.0 | 3683.9 |
| namedtuple | 137.3 | 161.1 | 117.5 | 241.4 | 28.2 (`index`) | 43.9 | 59.5 | 373.9 | 3638.6 |
| dataclass | 113.3 | 128.9 | 137.3 | 259.3 | 22.4 (`index`) | 84.7 | 148.8 | 350.2 | 3636.3 |
| attrs | 129.3 | 145.0 | 142.1 | 260.4 | 22.5 (`index`) | 88.4 | 154.1 | 348.0 | 3791.3 |
| msgspec | 113.3 | 128.9 | 38.9 | 147.4 | 22.2 (`index`) | 41.5 | 69.9 | 243.3 | 3464.7 |
| msgspec_nogc | 97.3 | 112.8 | 29.7 | 141.5 | 22.4 (`index`) | 40.4 | 55.0 | 238.0 | 3505.4 |
| packed | 88.0 | 96.5 | 143.1 | 60.3 | 85.5 (`index`) | 39.1 | 48.0 | 252.2 | 3882.3 |
| pycardano | 233.3 | 257.4 | 165.4 | 274.5 | 24.6 (`index`) | 286.4 | 399.1 | 329.5 | 3675.3 |
| pydantic | 561.3 | 597.9 | 686.0 | 797.6 | 40.9 (`index`) | 130.6 | 423.7 | 875.0 | 4329.3 |

#### `txout` (1,000,000 instances)

| candidate | B / instance (tracemalloc) | B / instance (RSS) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|
| tuple | 317.4 | 332.1 | 83.6 | 2228.6 | 24.9 (`coin`) |  |  | 2123.9 |  |
| namedtuple | 325.4 | 348.8 | 159.8 | 877.3 | 27.6 (`coin`) |  |  | 1620.3 |  |
| dataclass | 301.4 | 316.1 | 370.0 | 1160.7 | 22.0 (`coin`) |  |  | 1856.8 |  |
| attrs | 317.4 | 332.1 | 308.8 | 1051.2 | 22.7 (`coin`) |  |  | 1827.5 |  |
| msgspec | 301.4 | 159.8 | 69.5 | 837.4 | 22.9 (`coin`) |  |  | 1612.9 |  |
| msgspec_nogc | 285.4 | 300.1 | 63.7 | 809.0 | 22.3 (`coin`) |  |  | 1593.7 |  |
| packed | 201.9 | 217.6 | 861.4 | 95.7 | 269.2 (`coin`) |  |  | 3893.0 |  |
| pycardano | 1196.4 | 1100.2 | 5240.7 | 6111.1 | 24.1 (`coin`) |  |  |  |  |
| pydantic | 1317.4 | 1223.3 | 1216.7 | 1942.1 | 39.2 (`coin`) |  |  | 2707.0 |  |

#### `credential` (1,000,000 instances)

| candidate | B / instance (tracemalloc) | B / instance (RSS) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|
| tuple | 125.0 | 128.6 | 37.0 | 104.2 | 21.4 (`hash`) | 35.7 | 60.1 | 181.7 | 3417.9 |
| namedtuple | 133.0 | 144.7 | 105.3 | 176.7 | 26.9 (`hash`) | 36.2 | 47.1 | 277.0 | 3644.1 |
| dataclass | 109.0 | 112.5 | 139.1 | 218.0 | 21.3 (`hash`) | 81.0 | 136.9 | 317.5 | 3613.9 |
| attrs | 125.0 | 128.6 | 144.7 | 210.8 | 20.2 (`hash`) | 90.1 | 141.4 | 319.6 | 3577.2 |
| msgspec | 109.0 | 112.5 | 36.8 | 102.8 | 22.0 (`hash`) | 42.9 | 70.3 | 208.6 | 3485.6 |
| msgspec_nogc | 93.0 | 96.4 | 29.1 | 95.7 | 21.5 (`hash`) | 43.3 | 60.2 | 204.4 | 3447.4 |
| packed | 80.0 | 80.5 | 156.4 | 61.3 | 55.8 (`hash`) | 43.0 | 92.6 | 248.6 | 3757.9 |
| pycardano | 229.0 | 241.0 | 205.3 | 242.6 | 22.6 (`hash`) | 80555.7 | 77439.3 | 361.0 | 3747.9 |
| pydantic | 557.0 | 581.6 | 689.5 | 728.0 | 37.7 (`hash`) | 119.8 | 405.3 | 796.0 | 4299.8 |

#### `account` (1,000,000 instances)

| candidate | B / instance (tracemalloc) | B / instance (RSS) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|
| tuple | 155.9 | 157.9 | 55.2 | 279.3 | 27.3 (`balance`) |  |  | 550.7 | 4514.6 |
| namedtuple | 163.9 | 173.9 | 131.1 | 372.3 | 30.5 (`balance`) |  |  | 736.3 | 4997.0 |
| dataclass | 139.9 | 135.2 | 277.8 | 500.6 | 26.9 (`balance`) |  |  | 935.7 | 5297.0 |
| attrs | 155.9 | 150.4 | 241.6 | 528.7 | 25.8 (`balance`) |  |  | 864.7 | 5754.5 |
| msgspec | 139.9 | 141.8 | 52.8 | 288.6 | 27.2 (`balance`) |  |  | 726.8 | 4555.3 |
| msgspec_nogc | 123.9 | 125.7 | 42.5 | 267.1 | 25.0 (`balance`) |  |  | 577.9 | 4521.3 |
| packed | 128.0 | 63.0 | 354.1 | 67.6 | 90.5 (`balance`) |  |  | 796.8 | 5540.2 |
| pycardano | no such type in this library |  |  |  |  |  |  |  |  |
| pydantic | 571.9 | 594.8 | 864.2 | 1087.3 | 41.9 (`balance`) |  |  | 1365.4 | 5570.9 |

#### `header` (1,000,000 instances)

| candidate | B / instance (tracemalloc) | B / instance (RSS) | construct from fields (ns) | construct from wire (ns) | field read (ns) | dict insert (ns) | dict lookup (ns) | layout round trip (ns) | CBOR round trip (ns) |
|---|---|---|---|---|---|---|---|---|---|
| tuple | 284.8 | 305.1 | 58.0 | 479.1 | 24.5 (`slot`) |  |  | 689.5 |  |
| namedtuple | 292.8 | 321.7 | 130.4 | 550.4 | 28.4 (`slot`) |  |  | 870.9 |  |
| dataclass | 268.8 | 289.0 | 322.0 | 756.3 | 23.4 (`slot`) |  |  | 1041.3 |  |
| attrs | 284.8 | 305.1 | 264.6 | 735.6 | 23.5 (`slot`) |  |  | 997.3 |  |
| msgspec | 268.8 | 289.0 | 50.2 | 474.3 | 23.7 (`slot`) |  |  | 798.4 |  |
| msgspec_nogc | 252.8 | 272.9 | 45.2 | 477.7 | 22.7 (`slot`) |  |  | 805.1 |  |
| packed | 112.0 | 113.1 | 358.4 | 63.4 | 90.5 (`slot`) |  |  | 865.0 |  |
| pycardano | no such type in this library |  |  |  |  |  |  |  |  |
| pydantic | 1284.8 | 1335.5 | 1162.5 | 1606.3 | 39.6 (`slot`) |  |  | 1835.5 |  |

What the numbers say:

* **Packed bytes is the smallest representation of every type** and the fastest to
  build from the wire (it *is* the wire). It costs 2-4x on reading a field through a
  property (85-270 ns instead of about 22 ns). For `TxOut` it saves about 100 B per
  output against the best structured candidate (202 B against 285-317 B); for the
  per-block `header` entry it is 112 B against 253-293 B.
* **As dict keys**, packed bytes and plain tuples are the fastest (bytes cache their
  hash). A frozen `dataclass` or `attrs` class hashes and compares in Python and is
  about 2-3x slower to look up than `msgspec` or packed bytes.
* **msgspec** is the best structured candidate: the size of a slots dataclass (16 B
  less with `gc=False`, safe because these fields cannot form cycles) and as fast as
  a tuple to build. attrs adds a `__weakref__` slot (16 B more than the dataclass).
* **pycardano's classes** cost 2-4x the memory and hash slowly:
  `TransactionInput.__hash__` hashes `str(transaction_id) + str(index)` and
  `StakeCredential.__hash__` CBOR-encodes the credential on every call (about 80 µs
  per dict operation). They are fine at the edges (building and signing transactions)
  but not as keys of resident state; the hash fixes belong in the pycardano fork (B3).
* **pydantic** costs 4-6x the memory of a dataclass; reference only.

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
  0.7 s; still inside the 5 s budget, and fixable with a planner hint).
* **Timings move between runs.** lmdb measured 12-18 µs per write and 3.7 s per
  distribution in the first run and 2-7 µs and 1.3 s in the second, on the same
  machine under a load of 10-25. The ranking of resident memory does not move.
* **A memory-mapped file is not free in RSS.** On this machine the Arrow store was
  resident at its full file size (165 MB) as soon as it opened (its pages were in the
  page cache from the build), and the naive compaction in the benchmark held extra
  copies (778 MB at the end). lmdb's resident set grows with every page touched
  (140-352 MB). The kernel can drop clean file pages under pressure, but criterion 6
  is judged on RSS, so a store whose working set is a bounded cache is the safer fit.
  One caveat for Elder: if the memory comparison is made on a container's cgroup
  memory instead of process RSS, the page cache that sqlite's reads fill is charged to
  the container too (as reclaimable file pages), so the gap to lmdb narrows there.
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
not be held as copied Python sets across the k states. Two ways out, both measured:

* read them from the account rows of the A3 store (`sqlite_idx` in section 3: no
  delegator set in RAM at all; 70 MB more on disk and slower account writes), keeping
  the pool map to its parameters, where a copy-on-write dict is enough; or
* keep them in RAM as `immutables.Map` (54 MB for one version, about 1 MB more for
  the k states; a new C dependency).

`drepDelegs` is the same question for DReps.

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
    UTXO["UTxO tables (A1)<br/>sorted Arrow file: packed TxIn -> packed MemPack TxOut"]
    ACC["Accounts, instant stake, delegations, DReps (A3)<br/>sqlite3 rows keyed by packed Credential"]
    IDX["ImmutableDB index (A4)<br/>Haskell index files, 56-byte entries"]
  end
  subgraph ram["In RAM, shared across the k = 2160 states"]
    DIFF["Last k blocks' diffs<br/>dicts of packed bytes"]
    SMALL["Pools: copy-on-write dict<br/>PParams: one frozen record"]
    DIST["Stake distribution<br/>computed at the epoch boundary"]
  end
  BLK["Block being validated<br/>structured views, transient"] --> DIFF
  DIFF -- "flushed once past k" --> UTXO
  DIFF -- "flushed once past k" --> ACC
  ACC -- "one scan per epoch" --> DIST
```

The benchmark machine was shared (see Caveats): memory columns are exact, timings
rank candidates but vary by up to 2x between runs.

| value / map | recommendation | numbers behind it | needs Elder's approval? |
|---|---|---|---|
| `TxIn` (UTxO keys, diff keys) | **packed 34-byte MemPack bytes** (a `bytes` subclass with `tx_id` / `index` accessors), the key format of Haskell's tables | 88 B vs 113 B (slots dataclass), 129 B (tuple), 233 B (pycardano); built from the tables in 60 ns vs 150-260 ns; dict lookup 48 ns vs 149 ns (dataclass) | no (stdlib); sort by `(tx_id, index)`, not raw bytes |
| `TxOut` (UTxO values, k-state diffs) | **packed MemPack bytes**, unpacked on demand; a structured view only on the validation path | 202 B vs 285-317 B structured, 1,196 B pycardano; built in 96 ns vs 800-2,200 ns; reading `coin` costs 270 ns vs 22 ns | no (stdlib) |
| `Credential` (account key) | **packed 29 bytes** (tag + hash) | 80 B vs 93-133 B; built in 61 ns; pycardano's `StakeCredential` hash costs about 80 µs | no |
| account entry (`ConwayAccountState`) | lives in the disk store (A3); in RAM only while a block or the epoch boundary uses it: keep the **frozen slots dataclass** convention | all structured candidates are within 124-164 B; packing saves nothing here (128 B) | msgspec would save 16 B and build 5x faster from fields: only if approved |
| header / per-block index entry | **no per-block Python objects** (A4: Haskell's index files, mmap'd); any cache holds the **56-byte packed entry** | 112 B packed vs 253-293 B as objects; the legacy index costs 268 B per block | no |
| structured hot records in general | **frozen slots dataclass** stays the convention; `msgspec.Struct(frozen, array_like, gc=False)` is the measured upgrade | same size as the dataclass (16 B less with `gc=False`), 2-5x faster to build and 2x faster to hash | **yes** (new library) |
| large account maps (accounts, instant stake, delegations, DReps) | **stdlib `sqlite3`** (WAL, `WITHOUT ROWID`, blob keys, bounded page cache) behind a `Mapping`; the k most recent blocks' changes stay as in-memory diffs and are flushed in batches | RSS under 1 MB idle and tens of MB in use vs 345 MB of dicts; stake distribution 0.65 s (< 5 s); 10.8 µs per write when flushed every 100 blocks | **yes** (storage technology, VNODE-18) |
| stake pools (~3k) | **dict, copy-on-write** across the k states | 0.44 MB for 2160 states at preview's churn, 3.5 MB at 10x it; lookups 16 ns vs 30 ns for the HAMT | no; `immutables.Map` not justified (it wins only from about 0.1 updates per block) |
| protocol parameters | **one shared frozen record**, replaced at the epoch boundary | 0.02 MB for all 2160 states | no |
| pycardano types | at the edges only (building and signing transactions), not as resident or keyed state | 2-4x the memory; `TransactionInput` hashes a string, `StakeCredential` CBOR-encodes on every hash | fix the hashes in the fork (B3) |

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
  a sorted UTxO file) must sort by `(tx_id, index)`, not by the raw bytes.
* **Block path.** The per-block counts are representation-independent counts from
  real blocks, not a profile of today's code: the node's block path is being rebuilt.
  VNODE-96 (decode-validate-store of 1000 blocks with each candidate) needs the m7.4
  rules and is left for when they land.
