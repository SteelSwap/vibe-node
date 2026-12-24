# UTxO Store Benchmarks (A1)

**Decision:** sqlite chosen by Elder Millenial on 2026-12-22. The UTxO tables move to
stdlib `sqlite3`, in the same sqlite store as the account maps (VNODE-18), and the
mark/set/go stake snapshots and the DRep pulser's delegator sets join the account store; see A1 and A3 in the
[rework plan](../rework-plan.md#technology-decisions-2026-12-22) and
[Data Architecture](../data-architecture.md). This page is the benchmark record behind
that decision.

Decision **A1** as first taken kept the UTxO in a memory-mapped Arrow file sorted by
`TxIn`, with the full MemPack `TxOut` bytes, a compact numpy index and the last k
states' changes as small in-memory diffs. Before module 6.3 built it, Elder asked
(2026-12-22) for the mechanism to be checked against the alternatives at the preview
UTxO's real size and at 2x and 4x, with the memory split that decides it measured on
Linux, plus the scaling of the account maps that VNODE-18 puts in sqlite. A1 was to stay
Arrow unless these numbers said otherwise, in which case the choice went back to Elder.
Plane: VNODE-95.

!!! question "Put to Elder: sqlite for the UTxO too, because of RSS at mainnet-like rates and the code we would not write"
    **Committed memory does not separate the candidates.** An Arrow file with a
    sparse index (the first key of each 65,536-row batch, 172 keys at 4x) holds
    **7-9 MB of anonymous memory at 1x, 2x and 4x**, sqlite **13 MB** (its
    16 MiB page cache). The 86 MB "index" of the first run was a design choice, not a
    cost of Arrow, and the 2 GB of mapped pages are clean file pages the kernel takes
    back under pressure (measured: 2,006 MB down to 92-134 MB at a 2 GB limit).

    **What separates them is how the pages are charged, and who writes the storage
    engine.** A memory-mapped store counts every page it touches in the process's RSS
    until it calls `madvise`; at 20x preview's block rates (54 UTxO deletes per block,
    a mainnet-like order of magnitude) the mapping refills to the whole 2 GB file
    between two 100-block flushes, `madvise` or not. sqlite reads through the page
    cache, so its RSS stays at its own cache size, and it gives in-place updates and a
    crash-safe WAL without a run/compaction layer of our own. It costs slower lookups
    (5-8 µs warm, 150 µs cold at 4x, against 2-3 µs), a full copy per
    ledger snapshot (3-6 s and 2.45 GB at 4x, which is also what Haskell's
    default backend writes per snapshot) and 17 % more disk.

    **Recommendation: put the UTxO tables in sqlite** (as the first run recommended,
    for corrected reasons below). Elder accepted it on 2026-12-22; the conditions
    under [Recommendation](#recommendation-for-a1) for keeping Arrow no longer apply.

## Adversarial review (2026-12-22)

A second agent tried to break the first run's conclusions, re-ran the matrix with the
fixes below, and added the rows marked *new*. Every number on this page is from the
re-run.

| check | finding | what changed |
|---|---|---|
| RSS from Linux, not macOS | Yes: every figure is `/proc/self/status` and cgroup v2 `memory.stat` inside the container. | Nothing. |
| 6 GB limit applied | Yes, but the results file dropped `memory.max` as a constant, so it did not show. | `memory.max` is now kept in every sample. |
| warm vs cold page cache | Yes: 0 MB of the store in the page cache after the cold copy, the whole file after the warm read. | Nothing; "cold" is cold for the container's page cache only, and the host file cache was not dropped (see caveats). |
| eviction under pressure | **Not exercised for a full mapping.** The pressure phase ran after the compaction had re-opened the file, so the mapping held about 200 MB, not 2 GB; "falls from 2 GB to 15 MB" was wrong. | The store is scanned again (no advice) before the limit drops: 2,006 MB mapped, then evicted. |
| pressure process | Its stopping rule re-read the lazily flushed `memory.stat` and could overshoot the limit; in a re-run with the old rule it was OOM-killed in 10 of 12 runs of the two smallest-memory Arrow candidates at 4x, so their "under pressure" lookups ran without pressure. | The target is fixed once from the idle store, with 192 MB left free; a `pressure held` column flags any run where the hog did not stay resident. |
| `madvise` took effect | Yes: `RssFile` 2,004 MB to 2 MB after `MADV_DONTNEED`; `MADV_PAGEOUT` also empties the page cache (2,002 MB to 0). | Nothing. |
| mmap residency after eviction chance | Without pressure the kernel evicts nothing (6 GB limit); residency is "pages touched". | The pressure phase above is the eviction measurement. |
| read-in-pieces cache bound | The LRU holds 32.0 MB and pyarrow's pool 32-33 MB, so the bound holds for the data; the process holds about 20 MB more (allocator), and a full scan through `read()` leaves about 140 MB more in pyarrow's allocator at 4x. | Recorded (`lru_mb`, `arrow_pool_mb`). |
| sqlite page cache vs OS cache | Separated: sqlite's own cache is in `RssAnon`; the kernel's page cache of the file is the cgroup `file` and the `mincore` count. sqlite's cold-lookup cost was mostly its 16 MiB cache. | *New* `sqlite_cache64` (64 MiB page cache). |
| the 86 MB Arrow index | A dense uint64 per entry is one design; a B-tree or an LSM keeps one fence key per page or batch. | *New* `arrow_mmap_sparse`. |
| per-block rates from real blocks | Yes: the newest 50,000 preview blocks' inputs and outputs (collateral for phase-2-invalid transactions). Preview carries 2.7 deletes per block, too few to load any store. | *New* stress rows at 20x those counts, the only way to see RSS between flushes. |
| Arrow flush a node could use | Not as measured: run files were not fsynced, no manifest tied files to a slot, and the directory was not fsynced after a rename. | Crash safety stated below; *new* durable-flush and snapshot measurements. |
| 2x/4x synthesis | Keeps outputs per transaction, index values and every `TxOut` byte; the same digest of 1,000 lookups across candidates at each scale. sqlite's B-tree is built from sorted keys (fully packed), its best case on disk. | Caveat added. |
| account-map scaling | Arrow's "RSS grows 130 B per account" is mapped file pages; anonymous memory after the distribution is flat for both stores. Arrow's real cost is the peak while it computes the distribution (94 to 339 MB, linear). | Scaling table re-cut into anonymous and file memory. |
| privacy | No hardware fields in any results file or doc; `machine()` records the interpreter only. | Nothing. |

## How to run

One command, on any machine with Docker; read-only on the Haskell database:

```bash
uv run --group benchmark python benchmarks/value_types/linux/run_linux.py \
    --db <haskell cardano-node db dir> [--out <scratch dir>]
# the stress rows: real per-block counts times 20, at 4x
uv run --group benchmark python benchmarks/value_types/linux/run_linux.py \
    --db <haskell cardano-node db dir> --out <same scratch dir> --skip-build \
    --only utxo --scales 4 --rate-mult 20 \
    --candidates arrow_mmap_dontneed,arrow_mmap_sparse,arrow_pieces_lru,sqlite,sqlite_cache64
python benchmarks/value_types/report.py   # the tables below, from results/*.json
```

It reads the per-block UTxO changes from the ImmutableDB and the account shapes from
the ledger snapshot on the host, builds a small Linux image
(`benchmarks/value_types/linux/Dockerfile`: `python:3.14-slim` pinned by digest, numpy
and pyarrow as in `uv.lock`), builds the stores for each scale into a Docker volume,
and then runs every (run, scale, candidate, case) in a fresh container. The aggregated
results (median and min-max over three runs) are
`benchmarks/value_types/results/utxo_store.json` and `account_scaling.json`; the raw
per-container files stay in the scratch directory. `--aggregate-only --out <dir>`
rewrites the results from a scratch directory.

## What was measured

### Data

The UTxO is the preview snapshot's `tables/tvar` (slot 89,766,608): **2,811,789
entries**, read entry by entry, never copied into the repository. The 2x and 4x sets
add copies of every real entry under transaction id `blake2b(tx id || copy number)`,
so the number of outputs per transaction, the index values and every `TxOut` byte keep
the real distribution (size, multi-asset, datum and script shares below). 4x
(11.2M entries) is about the size of mainnet's UTxO set.

Per-block apply uses the real counts of the newest 50,000 preview blocks: a valid
transaction spends its inputs and creates its outputs, a phase-2-invalid one spends its
collateral and creates its collateral return.

### Candidates

| candidate | file and index | how the process reads it |
|---|---|---|
| `arrow_mmap` | Arrow IPC file, 65,536-row record batches sorted by `TxIn`; key = tx id + index **big-endian** (byte order = Haskell `Ord TxIn`, derived on `(TxId, TxIx)`, vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs:70-71); value = the MemPack `TxOut` bytes; a uint64 array of the first 8 key bytes in RAM (8 B per entry) | `pyarrow.memory_map`, zero-copy views |
| `arrow_mmap_dontneed` | the same | Python `mmap`, plus `madvise(MADV_DONTNEED)` on the whole mapping after a scan, after every flush and after a compaction |
| `arrow_mmap_pageout` | the same | the same with `MADV_PAGEOUT` (Linux 5.4+; CPython has no constant for it, so the benchmark passes Linux's value 21) |
| `arrow_mmap_sparse` (*new*) | the same file; **no dense index**: the first key of each batch (172 keys at 4x) picks the batch, a binary search over the batch's mapped key column finds the row | as `arrow_mmap_dontneed` |
| `arrow_pieces_lru` | the same data in 256-row batches | `pyarrow.OSFile` (`read()` calls, no mmap); a 32 MiB LRU of decoded batches; the dense uint64 index |
| `sqlite` | stdlib `sqlite3`, `WITHOUT ROWID` table `(k BLOB PRIMARY KEY, v BLOB)` with the same 34-byte key, so the B-tree is in `Ord TxIn` order | WAL, `synchronous=NORMAL`, 16 MiB page cache, no mmap |
| `sqlite_cache64` (*new*) | the same | the same with a 64 MiB page cache |

On Linux, `MADV_DONTNEED` on a shared file mapping unmaps the pages from the process
(`RssFile` drops) and leaves them in the page cache; `MADV_PAGEOUT` also drops them
from the page cache when no other process maps them. On macOS `MADV_DONTNEED` is a hint
the kernel may defer, and there is no `MADV_PAGEOUT`, which is why these numbers come
from Linux.

### The k window, the flush and crash safety

```mermaid
flowchart LR
  B["block applied"] --> W["diff of this block<br/>(in RAM, one per block)"]
  W -->|"older than k = 2160"| P["pending batch"]
  P -->|"every 100 blocks"| F{"flush"}
  F -->|sqlite| T["one transaction:<br/>DELETE + INSERT OR REPLACE"]
  F -->|Arrow| R["new sorted run file<br/>(tombstone = empty value)"]
  R -->|"after 10 runs"| C["compaction: merge base + runs<br/>into a new base file, batch by batch"]
```

Lookups check the in-RAM diffs first, then (Arrow) the runs newest first, then the
store. An Arrow file cannot change in place, so the Arrow candidates need the run and
compaction layer above, which is the shape of Haskell's on-disk V2 backend: an LSM tree
over MemPack `TxIn`/`TxOut` bytes
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus-lsm/Ouroboros/Consensus/Storage/LedgerDB/V2/LSM.hs:139-176).
The run and compaction policy here is ours.

**Crash safety, as measured.** The timed flushes are not durable for either store.
sqlite under `synchronous=NORMAL` fsyncs its WAL only at checkpoints: a power loss can
drop the last commits but does not corrupt the database. An Arrow run file is written
without fsync, so a power loss can leave a torn file, and the Arrow layer as
benchmarked has no manifest saying which base and runs make up the tables at which
slot, nor does it fsync the directory after the compaction's rename. A node needs, per
flush: the run fsynced, the directory fsynced, and a manifest (slot, file list)
replaced atomically; on start it opens only the files the manifest lists and replays
the ImmutableDB from that slot. sqlite needs the slot written in the same transaction
as the flush. The *durability* phase times both made durable (500 rows per flush;
sqlite `synchronous=FULL`, Arrow fsync of the run and its directory): medians of 3-12 ms for every candidate,
so durability does not separate them. What separates them is that sqlite's recovery
exists and the Arrow one would be ours.

**Snapshots.** Haskell writes a ledger snapshot (state plus tables) every 40 × k slots
by default
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:645-648).
Its default in-memory backend writes the whole UTxO table into each snapshot
(V2/InMemory.hs:161-167); its LSM backend saves an lsm-tree snapshot that shares the
immutable runs (V2/LSM.hs:381-390). The same split holds here: the Arrow store
snapshots by hard-linking its immutable files (no time, no new bytes); sqlite copies
the database with its online backup API (3-6 s and the whole file at 4x).

### Phases and metrics

Each container copies the store files to a fresh path and drops them from the page
cache (`posix_fadvise(POSIX_FADV_DONTNEED)`, unprivileged) so no cached page is shared
with an earlier container. **Cold** opens that copy; **warm** reads it once first, in
the same container. Then: open; 100,000 random point lookups of existing keys; a full
ordered scan that hands every entry to Python (checking the order); 3,160 blocks at
the real rates (10 flushes of 100 blocks after the k window fills); a compaction
(sqlite: a WAL checkpoint); a check that every candidate returns the same values for
the same 1,000 keys; **durability**: 10 durable flushes of 500 rows and a snapshot of
the tables; and **memory pressure**: the store is scanned once more with no advice
(so a mapped store is fully mapped again), the host lowers the container's limit to
2 GB (`docker update`), and a second process in the container allocates anonymous
memory up to 192 MB below it (a target fixed before it starts) while 10,000 more
lookups run. A row whose pressure process did not stay resident is flagged.

After every phase the benchmark records, for its own process, `RssAnon`, `RssFile`
and `VmSwap` from `/proc/self/status` (the fields `vibe.tools.oracle.memsampler` reads
for the soak); for the container, the cgroup v2 `memory.current`, `memory.max` and the
`anon`, `file`, `active_file` and `inactive_file` of `memory.stat`; how much of the
store file is in the page cache (`mincore`); the load average; and the kernel-wide swap
counters. The stress rows also record `RssFile` just before each flush, which is the
most a mapped store holds between two `madvise` calls.

The runs used **a 6 GB cgroup limit with no swap** (`--memory=6g --memory-swap=6g`);
the pressure phase lowers it to 2 GB so that reclaim happens inside the benchmark's
cgroup only. Timings come from a machine that was shared with other work: they rank
the candidates and are not absolute numbers.

### Which memory figure

The node's memory will be compared with the Haskell node's. When these runs were made
the comparison could have used any of three figures, and they charge these stores
differently (below). **Decided 2026-12-22:** criterion 6's measure is the node
container's total cgroup v2 `memory.current`, page cache included, with `VmRSS` and
`anon`/`file` as breakdowns ([Memory Measurement](../preview-sync-benchmark.md)). Under
that measure the page cache of the store file counts for every candidate, mapped or
read, until the kernel reclaims it, so sqlite's page cache, any `mmap_size` and the
cache of the store and snapshot files are all part of the number module 6.3 must
size and measure.

| figure | what it counts | mapped Arrow file | sqlite or `read()` |
|---|---|---|---|
| process RSS (`VmRSS` = `RssAnon` + `RssFile`) | anonymous memory plus file pages mapped into the process | every page touched since the last `madvise` | its own page cache only (anonymous) |
| `docker stats` (cgroup `memory.current - inactive_file`) | anonymous memory plus the container's *active* page cache | touched pages, which the kernel promotes to active more readily | page cache read more than once (active), e.g. the B-tree's upper levels |
| committed (`RssAnon`, cgroup `anon`) | what cannot be dropped without swap | index, caches, allocator | page cache size setting, allocator |

File pages, mapped or not, are clean and reclaimable: the pressure phase shows the
kernel taking them back without an OOM kill. They still count in the first two
figures until it does.

### Haskell's baseline

The node the evaluator runs defaults to the `V2InMemory` LedgerDB backend
(vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/CardanoConfigAdapter.hs:217;
POM.hs:514), which keeps the whole UTxO in the GHC heap
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs).
Every candidate here keeps the UTxO out of anonymous memory; the question is how much
of it each one lets into the figures above.

## Results

<!-- utxo-store tables: python benchmarks/value_types/report.py -->

#### Scaling at a glance (MB unless stated; median of 3 runs; 1x / 2x / 4x)

| candidate | anon, steady state (1x / 2x / 4x) | anon after a compaction | RssFile after 100k cold lookups | RssFile after 3160 blocks (cold) | docker stats, store fully read (cold) | on disk (MB) | lookup p50 warm (µs) | lookup p50 cold (µs) |
|---|---|---|---|---|---|---|---|---|
| arrow_mmap | 27 / 53 / 90 | 110 / 77 / 148 | 495 / 975 / 1,868 | 504 / 1,004 / 2,005 | 638 / 1,039 / 2,010 | 522 / 1,044 / 2,088 | 2.5 / 2.7 / 3.2 | 2.6 / 2.9 / 6.1 |
| arrow_mmap_dontneed | 28 / 52 / 89 | 111 / 76 / 147 | 495 / 974 / 1,866 | 4 / 3 / 3 | 694 / 1,147 / 2,224 | 522 / 1,044 / 2,088 | 2.4 / 2.8 / 3.6 | 2.6 / 2.9 / 4.7 |
| arrow_mmap_pageout | 27 / 53 / 90 | 110 / 77 / 148 | 495 / 975 / 1,866 | 4 / 4 / 3 | 693 / 1,144 / 2,225 | 522 / 1,044 / 2,088 | 2.4 / 2.8 / 3.1 | 2.6 / 3.0 / 4.2 |
| arrow_mmap_sparse | 7 / 9 / 7 | 45 / 33 / 62 | 495 / 975 / 1,870 | 3 / 3 / 3 | 629 / 1,106 / 2,145 | 522 / 1,044 / 2,088 | 1.8 / 1.9 / 2.4 | 1.9 / 2.1 / 2.9 |
| arrow_pieces_lru | 73 / 93 / 136 | 112 / 94 / 184 | 2 / 2 / 2 | 3 / 3 / 3 | 229 / 203 / 293 | 525 / 1,050 / 2,099 | 16.2 / 16.8 / 19.9 | 16.4 / 17.6 / 18.1 |
| sqlite | 13 / 13 / 13 | 13 / 13 / 13 | 0 / 0 / 0 | 0 / 0 / 0 | 95 / 115 / 227 | 613 / 1,226 / 2,452 | 5.0 / 5.7 / 7.7 | 12.5 / 31.6 / 150.3 |
| sqlite_cache64 | 63 / 63 / 63 | 63 / 63 / 63 | 0 / 0 / 0 | 0 / 0 / 0 | 145 / 165 / 277 | 613 / 1,226 / 2,452 | 5.0 / 5.9 / 6.2 | 14.2 / 25.3 / 53.8 |

Per-block rates from the newest 50,000 preview blocks: 2.67 UTxO deletes and 2.9 inserts per block (max 224 and 652).

#### Data and on-disk size

| scale | entries | TxOut bytes mean / p50 / p99 | multi-asset / datum / script share | Arrow file (MB) | Arrow, 256-row batches (MB) | sqlite (MB) | uint64 index in RAM (MB) |
|---|---|---|---|---|---|---|---|
| 1x | 2,811,789 | 148.7 / 66 / 969 | 0.268 / 0.149 / 0.01 | 522 | 525 | 613 | 21.5 |
| 2x | 5,623,578 | 148.7 / 66 / 969 | 0.265 / 0.149 / 0.01 | 1,044 | 1,050 | 1,226 | 42.9 |
| 4x | 11,247,156 | 148.7 / 66 / 969 | 0.266 / 0.149 / 0.01 | 2,088 | 2,099 | 2,452 | 85.8 |

#### 1x: memory (MB; process RssAnon / RssFile growth over the pre-open baseline; median (min-max) of 3 runs)

| candidate (case) | idle after open | after 100k lookups | after full scan | after scan + madvise | after 3160 blocks (10 flushes) | after compaction | store file in page cache after scan | ... after madvise | docker stats after scan (container) | RssFile re-scanned, before pressure | RssFile under pressure | store file in page cache before pressure | ... under pressure | cgroup limit hits (memory.events max) | OOM kills | pressure held (1 = hog resident throughout) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 23 / 8 | 27 (26-27) / 495 | 28 (28-29) / 503 |  | 30 (30-31) / 504 | 113 (113-114) / 9 | 500 |  | 546 (536-548) | 505 | 171 (169-172) | 501 | 174 (173-176) | 7,662 (7,541-7,672) | 0 | 1 |
| arrow_mmap (warm) | 20 / 10 | 24 / 503 | 25 (25-26) / 503 |  | 27 (27-28) / 504 | 110 (110-111) / 9 | 500 |  | 98 (90-100) | 505 | 171 (165-174) | 501 | 172 (170-179) | 7,671 (7,435-7,802) | 0 | 1 |
| arrow_mmap_dontneed (cold) | 23 (23-24) / 10 | 27 (26-27) / 495 | 28 / 503 | 28 / 2 | 30 / 4 | 113 / 4 | 500 | 500 | 599 (591-599) | 505 | 170 (165-171) | 501 | 172 (169-175) | 7,701 (7,670-7,890) | 0 | 1 |
| arrow_mmap_dontneed (warm) | 20 / 10 | 24 / 503 | 26 (25-26) / 503 | 26 (25-26) / 2 | 28 (27-28) / 4 | 111 (110-111) / 4 | 500 | 500 | 98 (91-100) | 505 | 172 (169-174) | 501 | 173 (172-178) | 7,672 (7,514-7,768) | 0 | 1 |
| arrow_mmap_pageout (cold) | 23 / 10 | 27 / 495 | 28 / 503 | 28 / 2 | 30 / 4 (3-4) | 113 / 4 | 500 | 0 | 597 (590-598) | 505 | 169 (160-170) | 501 | 170 (164-175) | 7,757 (7,585-8,001) | 0 | 1 |
| arrow_mmap_pageout (warm) | 20 / 10 | 24 / 503 | 25 / 503 | 25 / 2 | 27 / 4 | 110 (110-111) / 4 | 500 | 0 | 97 (91-100) | 505 | 169 (162-173) | 501 | 171 (166-177) | 7,703 (7,495-7,943) | 0 | 1 |
| arrow_mmap_sparse (cold) | 2 / 10 | 6 / 495 | 6 / 503 | 6 / 2 | 8 / 3 (3-4) | 49 (49-50) / 4 | 500 | 500 | 577 (569-577) | 505 | 166 (164-170) | 501 | 168 (168-175) | 8,496 (8,218-8,510) | 0 | 1 |
| arrow_mmap_sparse (warm) | 2 / 10 | 4 / 503 | 5 / 503 | 5 / 2 | 7 / 3 (3-4) | 45 (45-46) / 4 | 500 | 500 | 78 (70-80) | 505 | 170 (166-170) | 501 | 171 (171-175) | 8,313 (8,191-8,337) | 0 | 1 |
| arrow_pieces_lru (cold) | 23 (23-24) / 1 | 78 (77-80) / 2 | 77 (71-79) / 2 |  | 78 (75-79) / 3 | 113 (113-115) / 4 | 503 |  | 148 (143-155) | 4 | 4 | 503 | 191 (188-200) | 4,605 (4,472-4,640) | 0 | 1 |
| arrow_pieces_lru (warm) | 20 / 1 | 76 (73-76) / 2 | 69 (69-73) / 2 |  | 73 / 4 (3-4) | 112 (110-112) / 4 | 503 |  | 142 (138-143) | 4 | 4 | 503 | 202 (197-206) | 4,476 (4,407-4,525) | 0 | 1 |
| sqlite (cold) | 0 (-0-0) / 0 | 16 (15-16) / 0 | 16 (15-16) / 0 |  | 16 (15-16) / 0 | 16 (15-16) / 0 | 613 |  | 76 (75-77) | 0 | 0 | 614 | 170 | 4,197 (4,193-4,198) | 0 | 1 |
| sqlite (warm) | 0 / 0 | 13 / 0 | 13 / 0 |  | 13 / 0 | 13 / 0 | 613 |  | 77 (76-77) | 0 | 0 | 614 | 236 (235-236) | 4,249 (4,249-4,250) | 0 | 1 |
| sqlite_cache64 (cold) | 0 (-0-0) / 0 (0-1) | 66 (65-66) / 0 (0-1) | 66 (65-66) / 0 (0-1) |  | 66 (65-66) / 0 (0-1) | 66 (65-66) / 0 (0-1) | 613 |  | 127 (126-127) | 0 (0-1) | 0 (0-1) | 614 | 149 | 4,393 (4,350-4,394) | 0 | 1 |
| sqlite_cache64 (warm) | 0 / 0 | 63 / 0 | 63 / 0 |  | 63 / 0 | 63 / 0 | 613 |  | 127 (126-127) | 0 | 0 | 614 | 185 (185-186) | 4,466 (4,464-4,470) | 0 | 1 |

#### 1x: timings (rankings, not absolute numbers)

| candidate (case) | open (s) | lookup p50 (µs) | lookup p99 (µs) | full scan (s) | apply p50 (µs / block) | flush p50 (ms / 100 blocks) | compaction (s) | compaction peak RssAnon (MB) | on disk after (MB) | durable flush p50 (ms / 500 rows) | tables snapshot (s) | snapshot: new bytes on disk (MB) | lookup p50 under pressure (µs) | lookup p99 under pressure (µs) | load (1 min) | VM swap-out pages |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 0.03 (0.02-0.04) | 2.6 (2.5-2.9) | 48 (47-58) | 0.6 (0.6-0.7) | 4.4 (3.9-4.6) | 0.3 (0.2-0.3) | 1.2 (0.6-1.6) | 209 (209-210) | 522 | 6.8 (1.2-8.5) | 0.0 | 0 | 81.0 (78.9-82.5) | 223 (222-229) | 2 (1-3) | 0 |
| arrow_mmap (warm) | 0.01 (0.01-0.03) | 2.5 (2.5-2.8) | 7 (6-10) | 0.7 (0.6-0.7) | 3.8 (3.7-4.2) | 0.2 | 0.5 (0.5-1.2) | 202 (163-207) | 522 | 1.5 (0.7-5.9) | 0.0 | 0 | 78.3 (78.2-85.8) | 219 (219-246) | 2 (2-3) | 0 |
| arrow_mmap_dontneed (cold) | 0.01 | 2.6 (2.5-2.6) | 56 (49-59) | 0.6 | 5.0 (4.9-5.2) | 0.6 | 0.9 (0.6-1.1) | 209 (166-210) | 522 | 7.0 (1.1-10.2) | 0.0 | 0 | 81.6 (79.5-99.5) | 231 (220-276) | 2 (2-3) | 0 |
| arrow_mmap_dontneed (warm) | 0.01 | 2.4 (2.4-2.5) | 6 | 0.6 | 4.9 (4.8-5.0) | 0.6 (0.5-0.6) | 0.5 (0.5-1.1) | 207 (163-207) | 522 | 0.9 (0.9-5.0) | 0.0 | 0 | 81.6 (80.5-82.8) | 226 (220-232) | 2 (2-3) | 0 |
| arrow_mmap_pageout (cold) | 0.01 | 2.6 (2.5-2.6) | 55 (55-63) | 0.6 | 58.1 (44.2-59.9) | 1.1 (1.0-1.1) | 2.9 (2.9-3.6) | 174 (168-174) | 522 | 1.3 (0.8-4.7) | 0.0 | 0 | 82.8 (77.8-98.2) | 223 (219-393) | 2 (2-3) | 0 |
| arrow_mmap_pageout (warm) | 0.01 (0.00-0.01) | 2.4 (2.4-2.5) | 7 (6-7) | 0.6 (0.6-0.7) | 60.3 (52.9-60.6) | 1.0 (0.9-1.6) | 3.1 (3.1-3.5) | 146 (146-158) | 522 | 5.8 (0.9-9.7) | 0.0 | 0 | 81.7 (76.5-107.5) | 220 (218-508) | 2 (1-3) | 0 |
| arrow_mmap_sparse (cold) | 0.01 | 1.9 (1.9-2.2) | 58 (48-88) | 0.7 (0.6-0.7) | 4.4 (4.0-4.6) | 0.9 (0.7-0.9) | 1.1 (0.8-1.2) | 153 (147-188) | 522 | 4.7 (1.6-8.1) | 0.0 | 0 | 109.8 (85.8-110.1) | 360 (293-449) | 2 (2-3) | 0 |
| arrow_mmap_sparse (warm) | 0.00 | 1.8 (1.8-2.2) | 5 (5-12) | 0.6 (0.6-0.8) | 4.2 (4.2-5.5) | 0.9 (0.7-1.8) | 0.8 (0.5-1.1) | 164 (141-184) | 522 | 1.9 (1.2-5.4) | 0.0 | 0 | 89.4 (85.6-110.4) | 309 (292-368) | 2 (2-3) | 0 |
| arrow_pieces_lru (cold) | 0.01 | 16.4 (15.8-18.3) | 89 (76-95) | 0.7 (0.7-0.8) | 17.2 (16.6-19.2) | 0.3 (0.2-0.3) | 1.2 (0.9-2.0) | 144 (142-154) | 525 | 5.0 (2.0-7.4) | 0.0 | 0 | 87.8 (74.3-94.2) | 279 (151-330) | 2 | 0 |
| arrow_pieces_lru (warm) | 0.00 (0.00-0.01) | 16.2 (16.2-17.7) | 32 (31-34) | 0.8 (0.7-0.8) | 18.2 (17.2-18.3) | 0.3 (0.2-0.3) | 1.0 (0.7-1.5) | 112 (110-138) | 525 | 1.8 (1.6-7.7) | 0.0 | 0 | 82.5 (71.5-84.7) | 170 (149-172) | 2 | 0 |
| sqlite (cold) | 0.00 | 12.5 (12.3-19.8) | 101 (86-246) | 1.3 (1.0-1.4) | 7.0 (6.2-7.5) | 3.2 (2.6-3.8) | 0.0 | 16 (15-16) | 614 | 3.2 (2.9-10.0) | 1.1 (0.6-1.6) | 614 | 24.9 (22.8-27.5) | 89 (74-221) | 2 (1-2) | 0 |
| sqlite (warm) | 0.00 | 5.0 (5.0-5.4) | 10 (10-16) | 0.9 (0.9-1.1) | 6.1 (6.0-6.8) | 3.0 (2.6-3.1) | 0.0 | 13 | 614 | 3.1 (2.7-8.9) | 0.8 (0.5-1.9) | 614 | 26.8 (21.2-27.6) | 126 (103-194) | 2 (1-3) | 0 |
| sqlite_cache64 (cold) | 0.00 | 14.2 (12.8-19.6) | 100 (83-151) | 1.1 (1.0-1.1) | 6.2 (6.2-6.4) | 2.9 (2.6-3.5) | 0.0 | 66 (65-66) | 614 | 3.0 (2.8-11.1) | 0.6 (0.5-1.4) | 614 | 31.8 (23.8-33.6) | 89 (82-114) | 1 (1-2) | 0 |
| sqlite_cache64 (warm) | 0.00 | 5.0 (4.8-5.0) | 11 (11-14) | 1.0 | 6.3 (6.0-6.4) | 2.8 (2.5-3.1) | 0.0 | 63 | 614 | 3.0 (2.7-10.1) | 0.5 (0.4-1.7) | 614 | 30.1 (29.7-32.9) | 136 (130-154) | 2 (1-2) | 0 |

#### 2x: memory (MB; process RssAnon / RssFile growth over the pre-open baseline; median (min-max) of 3 runs)

| candidate (case) | idle after open | after 100k lookups | after full scan | after scan + madvise | after 3160 blocks (10 flushes) | after compaction | store file in page cache after scan | ... after madvise | docker stats after scan (container) | RssFile re-scanned, before pressure | RssFile under pressure | store file in page cache before pressure | ... under pressure | cgroup limit hits (memory.events max) | OOM kills | pressure held (1 = hog resident throughout) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 45 / 13 | 48 / 975 | 48 (48-50) / 1,003 |  | 52 (52-54) / 1,004 | 73 (73-74) / 14 | 1,001 |  | 1,006 (1,005-1,006) | 1,005 | 188 (180-190) | 1,001 | 189 (182-192) | 12,662 (12,613-12,872) | 0 | 1 |
| arrow_mmap (warm) | 45 / 18 (18-19) | 47 / 1,002 | 49 (48-49) / 1,004 (1,003-1,004) |  | 53 (52-53) / 1,004 | 77 (76-77) / 14 (14-15) | 1,001 |  | 115 (115-117) | 1,005 | 184 (180-186) | 1,001 | 185 (181-188) | 12,744 (12,669-12,902) | 0 | 1 |
| arrow_mmap_dontneed (cold) | 45 / 18 | 48 / 974 (974-975) | 50 (49-50) / 1,003 | 50 (49-50) / 2 | 54 (53-54) / 3 | 74 (73-74) / 4 | 1,001 | 1,001 | 1,114 (1,113-1,114) | 1,005 | 186 (186-191) | 1,001 | 188 (187-192) | 12,880 (12,787-12,891) | 0 | 1 |
| arrow_mmap_dontneed (warm) | 45 / 18 (18-19) | 47 / 1,002 | 49 (48-49) / 1,003 (1,003-1,004) | 49 (48-49) / 2 | 52 (49-53) / 4 | 76 (76-77) / 4 | 1,001 | 1,001 | 116 | 1,005 | 185 (180-188) | 1,001 | 186 (181-189) | 12,969 (12,864-13,184) | 0 | 1 |
| arrow_mmap_pageout (cold) | 45 / 18 | 48 (48-49) / 975 (974-975) | 50 (49-50) / 1,003 | 50 (49-50) / 2 | 54 (53-54) / 4 (3-4) | 74 (73-74) / 4 | 1,001 | 0 | 1,113 (1,113-1,114) | 1,005 | 190 (184-190) | 1,001 | 191 (186-192) | 12,767 (12,758-12,930) | 0 | 1 |
| arrow_mmap_pageout (warm) | 45 / 18 | 47 / 1,002 | 49 / 1,003 | 49 / 2 | 53 / 3 | 77 / 4 | 1,001 | 0 | 116 | 1,005 | 184 (182-186) | 1,001 | 186 (183-187) | 12,962 (12,877-13,051) | 0 | 1 |
| arrow_mmap_sparse (cold) | 2 / 18 | 5 / 975 | 7 (6-8) / 1,003 | 7 (6-8) / 2 | 11 (10-12) / 3 | 31 (30-32) / 4 | 1,001 | 1,001 | 1,071 (1,070-1,072) | 1,005 | 165 (158-165) | 1,001 | 166 (159-166) | 16,469 (16,414-16,962) | 0 | 1 |
| arrow_mmap_sparse (warm) | 2 / 18 | 4 / 1,002 | 6 (5-6) / 1,003 | 6 (5-6) / 2 | 9 (9-10) / 3 (3-4) | 33 (33-34) / 4 | 1,001 | 1,001 | 73 (72-73) | 1,005 | 159 (158-160) | 1,001 | 160 (159-161) | 16,883 (16,794-17,043) | 0 | 1 |
| arrow_pieces_lru (cold) | 45 / 1 | 95 (94-98) / 2 | 90 (90-98) / 2 |  | 95 (94-98) / 3 | 97 (97-100) / 4 | 1,007 |  | 161 (155-170) | 4 | 4 | 1,007 | 196 (195-199) | 7,386 (7,364-7,390) | 0 | 1 |
| arrow_pieces_lru (warm) | 45 / 1 | 93 (93-94) / 2 | 93 (88-93) / 2 |  | 93 (93-94) / 3 | 94 (91-94) / 4 | 1,007 |  | 161 (156-163) | 4 | 4 | 1,007 | 136 (135-138) | 7,902 (7,882-7,917) | 0 | 1 |
| sqlite (cold) | 0 (-0-0) / 0 (0-1) | 16 / 0 (0-1) | 16 / 0 (0-1) |  | 16 / 0 (0-1) | 16 / 0 (0-1) | 1,226 |  | 78 | 0 (0-1) | 0 (0-1) | 1,227 | 170 | 4,732 (4,728-4,735) | 0 | 1 |
| sqlite (warm) | 0 (-2-0) / 0 | 13 (11-13) / 0 | 13 (11-13) / 0 |  | 13 (11-13) / 0 | 13 (11-13) / 0 | 1,226 |  | 78 (75-78) | 0 | 0 | 1,227 | 233 (233-235) | 5,154 (5,149-5,156) | 0 | 1 |
| sqlite_cache64 (cold) | 0 / 0 | 66 / 0 | 66 / 0 |  | 66 / 0 | 66 / 0 | 1,226 |  | 128 (128-129) | 0 | 0 | 1,227 | 156 | 4,899 (4,898-4,900) | 0 | 1 |
| sqlite_cache64 (warm) | 0 (-2-0) / 0 (0-1) | 63 (61-63) / 0 (0-1) | 63 (61-63) / 0 (0-1) |  | 63 (61-63) / 0 (0-1) | 63 (61-63) / 0 (0-1) | 1,226 |  | 128 (127-128) | 0 (0-1) | 0 (0-1) | 1,227 | 183 (183-185) | 5,378 (5,367-5,381) | 0 | 1 |

#### 2x: timings (rankings, not absolute numbers)

| candidate (case) | open (s) | lookup p50 (µs) | lookup p99 (µs) | full scan (s) | apply p50 (µs / block) | flush p50 (ms / 100 blocks) | compaction (s) | compaction peak RssAnon (MB) | on disk after (MB) | durable flush p50 (ms / 500 rows) | tables snapshot (s) | snapshot: new bytes on disk (MB) | lookup p50 under pressure (µs) | lookup p99 under pressure (µs) | load (1 min) | VM swap-out pages |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 0.04 (0.03-0.06) | 2.9 (2.9-3.0) | 77 (57-83) | 1.3 | 4.1 (3.8-4.1) | 0.2 | 1.7 (1.6-1.8) | 218 (217-253) | 1,044 | 2.5 (1.4-4.7) | 0.0 | 0 | 118.0 (114.5-131.2) | 254 (241-285) | 2 | 0 |
| arrow_mmap (warm) | 0.01 (0.01-0.02) | 2.7 (2.6-2.8) | 7 (7-9) | 1.3 | 4.0 (3.8-4.1) | 0.2 | 1.2 (1.2-1.4) | 264 (236-281) | 1,044 | 2.3 (1.6-6.5) | 0.0 | 0 | 115.7 (112.5-134.9) | 255 (244-300) | 3 (2-3) | 0 |
| arrow_mmap_dontneed (cold) | 0.03 (0.02-0.03) | 2.9 (2.9-3.2) | 87 (76-95) | 1.3 (1.2-1.4) | 5.7 (5.7-6.7) | 0.7 (0.7-1.1) | 1.2 | 280 (247-282) | 1,044 | 2.5 (1.3-2.8) | 0.0 | 0 | 114.8 (112.0-131.7) | 250 (234-294) | 2 (2-3) | 0 |
| arrow_mmap_dontneed (warm) | 0.01 | 2.8 (2.7-2.8) | 8 | 1.3 (1.2-1.7) | 6.1 (5.9-6.7) | 0.9 (0.7-1.1) | 1.2 (1.1-1.4) | 245 (214-272) | 1,044 | 4.1 (3.1-5.1) | 0.0 | 0 | 120.6 (114.0-135.5) | 299 (239-415) | 2 | 0 |
| arrow_mmap_pageout (cold) | 0.02 | 3.0 (2.9-3.0) | 76 (76-84) | 1.2 (1.2-1.3) | 59.5 (58.5-63.0) | 1.2 (1.2-1.3) | 6.7 (6.5-7.0) | 251 (247-285) | 1,044 | 1.1 (0.8-2.8) | 0.0 | 0 | 119.3 (113.2-122.5) | 281 (238-387) | 2 | 0 |
| arrow_mmap_pageout (warm) | 0.01 | 2.8 | 8 (7-11) | 1.3 (1.3-1.6) | 62.1 (61.5-73.0) | 1.2 (1.1-1.8) | 7.0 (6.7-8.7) | 272 (215-272) | 1,044 | 1.3 (1.0-1.7) | 0.0 | 0 | 128.4 (110.8-131.9) | 295 (237-4,196) | 2 | 0 |
| arrow_mmap_sparse (cold) | 0.01 | 2.1 (2.0-2.1) | 71 (69-75) | 1.3 | 4.6 (4.5-5.6) | 1.1 (1.0-1.2) | 1.4 (1.2-1.7) | 176 (174-217) | 1,044 | 2.2 (2.1-4.7) | 0.0 | 0 | 163.8 (152.0-175.5) | 445 (400-446) | 2 | 0 |
| arrow_mmap_sparse (warm) | 0.00 | 1.9 (1.9-2.0) | 7 (6-8) | 1.3 (1.2-1.3) | 4.4 (4.3-4.5) | 1.0 (0.9-1.1) | 1.3 (1.1-1.4) | 201 (171-222) | 1,044 | 3.8 (2.4-4.5) | 0.0 | 0 | 158.1 (151.9-180.1) | 548 (417-581) | 2 | 0 |
| arrow_pieces_lru (cold) | 0.01 | 17.6 (17.4-18.7) | 116 (103-117) | 1.5 (1.4-1.7) | 18.5 (18.0-20.3) | 0.3 (0.2-0.3) | 1.9 (1.6-3.1) | 191 (190-193) | 1,050 | 4.0 (2.5-6.6) | 0.0 | 0 | 93.2 (82.4-95.8) | 193 (174-213) | 2 | 0 |
| arrow_pieces_lru (warm) | 0.01 | 16.8 (16.4-18.0) | 34 (31-44) | 1.5 (1.4-1.6) | 18.0 (17.8-18.9) | 0.2 (0.2-0.3) | 2.3 (1.6-2.7) | 222 (212-224) | 1,050 | 1.8 (1.4-10.6) | 0.0 | 0 | 94.1 (82.2-95.2) | 173 (158-175) | 2 | 0 |
| sqlite (cold) | 0.00 | 31.6 (23.8-34.1) | 215 (120-1,692) | 2.3 (2.3-3.5) | 7.1 (6.6-7.4) | 3.0 (2.9-5.8) | 0.0 | 16 | 1,227 | 3.2 (2.9-6.2) | 1.8 (1.4-3.3) | 1,227 | 27.2 (25.5-66.0) | 204 (203-1,740) | 2 | 0 |
| sqlite (warm) | 0.00 | 5.7 (5.3-5.8) | 16 (10-19) | 1.9 (1.8-2.0) | 6.8 (6.4-6.8) | 2.9 (2.9-7.9) | 0.0 | 13 (11-13) | 1,227 | 3.0 (3.0-9.8) | 1.2 (0.9-3.0) | 1,227 | 38.0 (29.6-39.8) | 157 (126-176) | 2 (1-2) | 0 |
| sqlite_cache64 (cold) | 0.00 | 25.3 (25.3-31.4) | 125 (118-1,525) | 3.5 (3.1-3.9) | 8.8 (7.5-13.0) | 5.0 (2.8-6.1) | 0.0 | 66 | 1,227 | 8.7 (6.7-9.6) | 3.4 (1.6-3.6) | 1,227 | 34.0 (26.5-34.3) | 1,678 (245-1,705) | 2 | 0 |
| sqlite_cache64 (warm) | 0.00 | 5.9 (5.3-6.1) | 19 (13-21) | 2.1 (1.9-2.2) | 6.9 (6.5-13.5) | 3.1 (3.0-7.0) | 0.0 | 63 (61-63) | 1,227 | 8.3 (3.0-11.1) | 2.1 (1.1-2.8) | 1,227 | 37.3 (37.1-38.9) | 152 (144-156) | 2 (1-2) | 0 |

#### 4x: memory (MB; process RssAnon / RssFile growth over the pre-open baseline; median (min-max) of 3 runs)

| candidate (case) | idle after open | after 100k lookups | after full scan | after scan + madvise | after 3160 blocks (10 flushes) | after compaction | store file in page cache after scan | ... after madvise | docker stats after scan (container) | RssFile re-scanned, before pressure | RssFile under pressure | store file in page cache before pressure | ... under pressure | cgroup limit hits (memory.events max) | OOM kills | pressure held (1 = hog resident throughout) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 88 (84-88) / 24 | 92 (88-92) / 1,868 | 92 (90-92) / 2,004 |  | 94 (90-94) / 2,005 | 151 (150-151) / 26 (25-26) | 2,002 |  | 1,946 (1,944-1,947) | 2,006 | 134 (133-136) | 2,002 | 136 (135-137) | 18,287 (17,038-18,631) | 0 | 1 |
| arrow_mmap (warm) | 86 (84-86) / 35 | 88 (86-88) / 1,952 | 90 (88-90) / 2,004 |  | 90 (88-90) / 2,005 | 148 (146-148) / 26 | 2,002 |  | 161 (160-162) | 2,006 | 133 (133-135) | 2,002 | 135 (135-136) | 18,260 (18,198-18,670) | 0 | 1 |
| arrow_mmap_dontneed (cold) | 87 (86-88) / 34 | 90 (90-92) / 1,866 | 92 / 2,004 | 92 / 2 (2-3) | 92 / 3 (3-4) | 152 (151-152) / 4 | 2,002 | 2,002 | 2,161 (2,160-2,162) | 2,006 | 134 | 2,002 | 135 (134-135) | 17,183 (17,033-17,313) | 0 | 1 |
| arrow_mmap_dontneed (warm) | 86 / 35 | 88 / 1,952 | 89 (89-90) / 2,004 | 89 (89-90) / 2 | 89 (89-90) / 3 | 147 (147-148) / 4 | 2,002 | 2,002 | 160 (160-161) | 2,006 | 134 (133-135) | 2,002 | 135 (135-136) | 17,267 (17,215-17,276) | 0 | 1 |
| arrow_mmap_pageout (cold) | 87 (87-88) / 34 | 90 (90-92) / 1,866 | 92 (92-93) / 2,004 | 92 (91-93) / 2 | 94 (91-95) / 3 | 152 (151-152) / 4 | 2,002 | 0 | 2,162 (2,161-2,163) | 2,006 | 133 (133-134) | 2,002 | 135 | 17,708 (17,661-17,789) | 0 | 1 |
| arrow_mmap_pageout (warm) | 86 (84-86) / 35 | 88 (86-88) / 1,952 | 90 (87-90) / 2,004 | 90 (87-90) / 2 | 90 (87-90) / 3 | 148 (145-148) / 4 | 2,002 | 0 | 161 (158-161) | 2,006 | 133 (133-135) | 2,002 | 135 (135-137) | 17,626 (16,331-17,673) | 0 | 1 |
| arrow_mmap_sparse (cold) | 3 / 34 | 5 (5-6) / 1,870 | 7 (6-8) / 2,004 | 7 (6-8) / 2 | 9 (8-10) / 3 | 65 (65-66) / 4 | 2,002 | 2,002 | 2,076 (2,076-2,077) | 2,006 | 92 (92-94) | 2,002 | 92 (92-93) | 30,562 (26,187-30,651) | 0 | 1 |
| arrow_mmap_sparse (warm) | 2 (-1-2) / 34 (34-35) | 4 (1-4) / 1,952 | 5 (1-6) / 2,004 | 5 (1-6) / 2 | 7 (3-8) / 3 (3-4) | 62 (60-63) / 4 | 2,002 | 2,002 | 76 (71-77) | 2,006 | 93 (93-94) | 2,002 | 92 (92-94) | 25,171 (24,880-26,422) | 0 | 1 |
| arrow_pieces_lru (cold) | 88 (87-88) / 1 | 144 (143-147) / 2 | 144 (143-147) / 2 |  | 144 (143-147) / 3 | 187 (187-188) / 4 | 2,013 |  | 210 (210-214) | 4 | 4 | 2,013 | 128 (126-130) | 9,270 (8,944-9,284) | 0 | 1 |
| arrow_pieces_lru (warm) | 88 (87-88) / 1 | 137 (137-140) / 2 | 134 (134-135) / 2 |  | 136 (136-138) / 3 | 184 (183-185) / 4 (3-4) | 2,013 |  | 202 (201-202) | 4 | 4 | 2,013 | 128 (126-129) | 9,272 (9,233-9,276) | 0 | 1 |
| sqlite (cold) | 1 / 0 | 16 (15-16) / 0 | 16 (15-16) / 0 |  | 16 (15-16) / 0 | 16 (15-16) / 0 | 2,452 |  | 80 (79-80) | 0 | 0 | 2,453 | 227 (227-229) | 5,040 (4,956-5,040) | 0 | 1 |
| sqlite (warm) | 0 (-0-0) / 0 (0-1) | 13 (12-13) / 0 (0-1) | 13 (12-13) / 0 (0-1) |  | 13 / 0 (0-1) | 13 / 0 (0-1) | 2,452 |  | 81 | 0 (0-1) | 0 (0-1) | 2,453 | 227 (226-227) | 3,835 (3,771-3,980) | 0 | 1 |
| sqlite_cache64 (cold) | 1 / 0 | 66 / 0 | 66 / 0 |  | 66 / 0 | 66 / 0 | 2,452 |  | 137 (136-138) | 0 | 0 | 2,453 | 170 (170-171) | 5,201 (2,983-5,297) | 0 | 1 |
| sqlite_cache64 (warm) | 0 (-2-0) / 0 (0-1) | 63 (61-63) / 0 (0-1) | 63 (61-63) / 0 (0-1) |  | 63 (61-63) / 0 (0-1) | 63 (61-63) / 0 (0-1) | 2,452 |  | 131 (128-131) | 0 (0-1) | 0 (0-1) | 2,453 | 177 (172-178) | 3,807 (3,763-3,930) | 0 | 1 |

#### 4x: timings (rankings, not absolute numbers)

| candidate (case) | open (s) | lookup p50 (µs) | lookup p99 (µs) | full scan (s) | apply p50 (µs / block) | flush p50 (ms / 100 blocks) | compaction (s) | compaction peak RssAnon (MB) | on disk after (MB) | durable flush p50 (ms / 500 rows) | tables snapshot (s) | snapshot: new bytes on disk (MB) | lookup p50 under pressure (µs) | lookup p99 under pressure (µs) | load (1 min) | VM swap-out pages |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 0.18 (0.17-0.22) | 6.1 (5.6-6.8) | 384 (374-1,112) | 2.9 (2.8-3.1) | 5.2 (5.1-5.9) | 0.3 (0.3-0.4) | 4.4 (3.2-4.8) | 428 (396-433) | 2,088 | 3.8 (3.7-13.3) | 0.0 | 0 | 146.7 (144.8-147.0) | 694 (466-1,916) | 2 (1-2) | 0 |
| arrow_mmap (warm) | 0.08 (0.06-0.13) | 3.2 (3.2-3.5) | 12 (11-13) | 2.7 (2.6-2.7) | 4.5 (4.3-5.6) | 0.3 (0.2-0.3) | 3.2 (2.9-4.2) | 391 (379-414) | 2,088 | 6.5 (3.3-15.3) | 0.0 | 0 | 141.0 (134.7-151.5) | 400 (258-1,583) | 2 | 0 |
| arrow_mmap_dontneed (cold) | 0.09 (0.04-0.10) | 4.7 (3.5-7.3) | 449 (152-598) | 3.0 (2.6-3.5) | 6.8 (6.3-8.4) | 1.2 (1.1-1.4) | 4.3 (3.2-5.7) | 394 (367-435) | 2,088 | 6.6 (6.4-30.0) | 0.0 | 0 | 158.6 (136.8-161.6) | 2,174 (243-2,244) | 2 | 0 |
| arrow_mmap_dontneed (warm) | 0.03 (0.02-0.09) | 3.6 (2.8-4.0) | 15 (9-16) | 2.7 (2.5-2.8) | 6.0 (5.9-7.1) | 1.0 (1.0-1.3) | 3.5 (2.7-4.7) | 410 (386-411) | 2,088 | 6.1 (5.3-17.3) | 0.0 | 0 | 141.4 (139.4-157.0) | 276 (258-1,751) | 2 | 0 |
| arrow_mmap_pageout (cold) | 0.10 (0.04-0.10) | 4.2 (3.5-6.0) | 555 (83-1,321) | 2.9 (2.6-3.0) | 68.9 (64.3-71.0) | 1.7 (1.4-1.8) | 15.1 (14.5-16.6) | 453 (451-456) | 2,088 | 5.5 (5.2-16.5) | 0.0 | 0 | 156.6 (140.2-171.5) | 575 (248-2,100) | 2 | 0 |
| arrow_mmap_pageout (warm) | 0.02 (0.02-0.04) | 3.1 (3.0-3.2) | 9 | 2.6 (2.6-2.8) | 58.0 (57.6-81.7) | 2.0 (1.7-2.1) | 15.3 (14.6-15.9) | 432 (389-434) | 2,088 | 12.1 (4.6-12.6) | 0.0 | 0 | 140.5 (137.6-158.2) | 300 (253-614) | 2 (1-2) | 0 |
| arrow_mmap_sparse (cold) | 0.05 (0.03-0.07) | 2.9 (2.5-4.4) | 276 (105-294) | 2.8 (2.6-2.9) | 5.1 (4.7-5.7) | 1.4 (1.3-1.7) | 3.3 (2.1-4.0) | 346 (264-347) | 2,088 | 3.3 (2.2-14.9) | 0.0 | 0 | 298.7 (246.9-349.0) | 1,488 (470-1,662) | 2 (1-2) | 0 |
| arrow_mmap_sparse (warm) | 0.00 (0.00-0.01) | 2.4 (2.3-2.7) | 12 (10-18) | 2.7 (2.6-3.0) | 5.2 (5.0-6.1) | 1.4 (1.4-2.1) | 2.9 (2.9-3.1) | 262 (258-278) | 2,088 | 6.1 (4.7-8.6) | 0.0 | 0 | 245.6 (231.7-339.2) | 619 (539-926) | 2 (1-2) | 0 |
| arrow_pieces_lru (cold) | 0.03 (0.02-0.06) | 18.1 (18.0-24.6) | 545 (533-621) | 3.0 (3.0-3.3) | 18.5 (18.4-18.7) | 0.4 (0.3-0.4) | 4.6 (3.6-6.2) | 394 (382-403) | 2,099 | 5.1 (2.9-13.0) | 0.0 | 0 | 95.5 (94.0-97.8) | 290 (170-2,366) | 2 | 0 |
| arrow_pieces_lru (warm) | 0.04 (0.01-0.14) | 19.9 (16.1-21.1) | 68 (33-72) | 3.1 (3.0-5.7) | 17.7 (17.2-34.8) | 0.3 (0.3-0.5) | 6.5 (4.8-7.3) | 397 (365-404) | 2,099 | 4.7 (1.5-20.4) | 0.0 | 0 | 88.8 (84.5-90.3) | 374 (162-550) | 2 | 0 |
| sqlite (cold) | 0.00 | 150.3 (149.7-164.0) | 756 (640-1,852) | 6.5 (5.9-7.5) | 9.3 (8.5-15.2) | 4.0 (3.6-5.4) | 0.0 | 16 (15-16) | 2,453 | 5.4 (3.2-5.5) | 5.7 (5.0-10.0) | 2,453 | 56.1 (48.8-146.7) | 1,383 (250-1,553) | 2 (2-3) | 619 (133-11,962) |
| sqlite (warm) | 0.00 | 7.7 (7.2-7.9) | 22 (20-29) | 4.3 (4.2-4.8) | 8.5 (7.8-14.0) | 4.5 (3.4-6.8) | 0.0 | 13 | 2,453 | 7.5 (3.1-8.0) | 5.8 (3.0-6.8) | 2,453 | 64.8 (48.5-87.3) | 356 (199-422) | 2 | 259 (0-7,037) |
| sqlite_cache64 (cold) | 0.00 | 53.8 (36.2-65.1) | 573 (132-615) | 5.5 (4.5-7.0) | 8.2 (7.9-10.7) | 3.5 (3.4-4.9) | 0.0 | 66 | 2,453 | 3.2 (3.0-4.4) | 3.4 (2.6-4.7) | 2,453 | 62.2 (61.8-63.5) | 245 (212-345) | 2 | 0 (0-54) |
| sqlite_cache64 (warm) | 0.00 | 6.2 (6.1-6.6) | 15 (13-17) | 4.0 (3.8-4.5) | 7.3 (7.3-12.6) | 3.2 (3.1-4.9) | 0.0 | 63 (61-63) | 2,453 | 3.1 (3.0-5.3) | 3.2 (3.0-7.8) | 2,453 | 46.8 (46.7-55.2) | 180 (176-198) | 2 (2-3) | 0 (0-163) |

#### Stress: 20x preview's per-block UTxO changes, 4x UTxO (synthetic)

| candidate (case) | scale, rates | deletes per block | k-window entries | k window, RssAnon (MB) | RssFile before a flush, max (MB) | after 3160 blocks: anon / file (MB) | apply p50 (µs / block) | rows per flush | flush p50 (ms) |
|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap_dontneed (cold) | 4x, rates x20 | 54.2 | 254,020 | 12 | 1,979 (1,978-1,979) | 124 (124-125) / 2 | 95 (89-95) | 9,984 | 7.9 (7.3-8.6) |
| arrow_mmap_dontneed (warm) | 4x, rates x20 | 54.2 | 254,020 | 12 | 1,979 | 124 (122-124) / 2 | 88 (84-114) | 9,984 | 8.4 (7.5-8.8) |
| arrow_mmap_sparse (cold) | 4x, rates x20 | 54.2 | 254,020 | 12 | 1,979 | 41 (39-41) / 2 | 70 (65-95) | 9,984 | 8.6 (8.2-10.1) |
| arrow_mmap_sparse (warm) | 4x, rates x20 | 54.2 | 254,020 | 12 | 1,979 | 42 (37-42) / 2 | 65 (61-73) | 9,984 | 9.1 (7.8-9.5) |
| arrow_pieces_lru (cold) | 4x, rates x20 | 54.2 | 254,020 | 13 | 2 | 178 (175-179) / 2 | 359 (342-391) | 9,984 | 2.5 (2.2-2.5) |
| arrow_pieces_lru (warm) | 4x, rates x20 | 54.2 | 254,020 | 13 (13-16) | 2 | 170 (169-172) / 2 | 371 (351-383) | 9,984 | 2.5 (2.3-2.5) |
| sqlite (cold) | 4x, rates x20 | 54.2 | 254,020 | 20 | 0 (0-1) | 45 (45-46) / 0 (0-1) | 184 (184-192) | 9,984 | 313.6 (276.2-390.1) |
| sqlite (warm) | 4x, rates x20 | 54.2 | 254,020 | 21 | 0 (0-1) | 46 / 0 (0-1) | 181 (161-200) | 9,984 | 230.6 (222.6-240.9) |
| sqlite_cache64 (cold) | 4x, rates x20 | 54.2 | 254,020 | 21 (20-21) | 0 (0-1) | 96 (95-96) / 0 (0-1) | 176 (176-184) | 9,984 | 265.6 (261.4-399.9) |
| sqlite_cache64 (warm) | 4x, rates x20 | 54.2 | 254,020 | 21 (20-21) | 0 (0-1) | 96 (94-96) / 0 (0-1) | 170 (170-185) | 9,984 | 225.8 (205.3-226.6) |

### What the numbers say

* **Committed memory is small and flat for the sparse Arrow store and for sqlite.**
  At 1x, 2x and 4x the sparse Arrow store holds 7-9 MB of anonymous memory and sqlite
  13 MB (64 MB with a 64 MiB cache). The dense uint64 index costs 8 B per entry
  (22 / 43 / 86 MB) and buys nothing: the sparse store's lookups are the fastest here
  (2.4 µs warm, 2.9 µs cold at 4x). The read-in-pieces store holds 136 MB at 4x
  (index, 32 MiB LRU, allocator). A compaction run inside the process leaves 55-60 MB
  more with the allocators.
* **A mapped file is in RSS until something unmaps it.** 100,000 random lookups map
  1.87 GB of the 2.09 GB file at 4x, and a scan maps all of it; `MADV_DONTNEED`
  brings `RssFile` back to 2-4 MB in 16-20 ms at 4x. At preview's rates nothing much is
  touched between two flushes, so the advised stores sit at 3 MB after the apply
  phase. **At 20x those rates (the stress table) the mapping is back to 1,979 MB
  before every flush**, for the dense and the sparse store alike: `madvise` at flush
  points does not bound RSS once blocks carry mainnet-like numbers of inputs.
* **The kernel takes mapped pages back.** Re-scanned to 2,006 MB and put under a 2 GB
  limit with a second process holding all but 192 MB of it, every mapped store fell
  to 92-134 MB of `RssFile`, with no OOM kill and the pressure held in every run.
  Lookups under that pressure: 141-159 µs for the dense mapped stores, 246-299 µs for
  the sparse one (its binary search touches about 16 key pages per lookup), 89-96 µs
  for pieces and 47-65 µs for sqlite.
* **`MADV_PAGEOUT` buys nothing over `DONTNEED`** for RSS and drops the pages from the
  page cache too: apply costs 58-69 µs per block (10x) and a compaction about 15 s
  instead of 3-4 s.
* **sqlite's page cache is charged to the container, not the process.** After a scan
  the whole 2.45 GB file is in the cgroup's page cache; `docker stats` counts the part
  on the active list (80-277 MB here; sqlite's re-read pages become active as mapped
  pages do). Under the 2 GB limit it keeps 170-227 MB of the file cached.
* **Lookups and writes.** sqlite: 5-8 µs warm; cold at 4x 150 µs with a 16 MiB cache
  and 54 µs with 64 MiB (the B-tree's interior pages, an estimated 25 MB at 4x, fit the
  larger cache). At 20x the preview rates sqlite applies a block in 170-184 µs and
  flushes 10,000 rows in 226-314 ms; the mapped stores take 65-95 µs and 8-9 ms, the
  pieces store 359-371 µs and 2.5 ms.
* **Durability and snapshots.** Durable flushes of 500 rows cost 3-12 ms (medians)
  for every candidate. A tables snapshot is free for Arrow (hard links of immutable
  files) and a 3-6 s full copy for sqlite at 4x (2,453 MB of new bytes).
* **Disk.** Arrow 522 / 1,044 / 2,088 MB (about 195 B per entry), sqlite 613 / 1,226 /
  2,452 MB (about 229 B per entry, +17 %, packed). MB here and in every table is
  2^20 bytes.

## Account-map scaling (VNODE-18: sqlite against Arrow)

`disk_maps.py` from the [A8 page](value-types.md#3-disk-backed-maps-for-the-account-state-vnode-18-a3),
in the same Linux container, at 1.3M (about mainnet's account count), 2.6M and 5.2M
accounts shaped from the real preview accounts (29 % pool-delegated, 20 %
DRep-delegated) and the real per-credential stake: 100,000 point reads, 20,000 account
writes, 100,000 instant-stake writes committed per block and per 100 blocks, the
epoch-boundary stake distribution and a compaction. Memory is the process's
`RssAnon` / `RssFile` growth over the store's pre-open baseline (MB); median
(min-max) of three runs. Both stores give the same distribution at every size. These
runs open the store right after building it, so its file is in the page cache (warm),
and this Arrow store maps its files with no `madvise`. They are the first run's
numbers; the review re-cut them but did not need to re-run them.

| accounts | store | idle: anon / file (MB) | after 100k reads | after writes | after stake distribution | peak anon in distribution (MB) | cgroup page cache (MB) | point read (µs) | stake write, commit per block (µs / row) | stake write, commit per 100 blocks (µs / row) | account write (µs) | stake distribution (s) | compaction (s) | bulk build (s) | on disk (MB) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1,300,000 | arrow | 0 / 2 | 0 / 129 | 11 / 129 | 31 / 166 (166-167) | 94 | 464 (456-484) | 2.8 (2.1-3.0) | 0.3 (0.2-0.4) | 0.2 | 2.7 (2.3-3.7) | 0.56 (0.48-0.65) | 0.62 (0.48-1.04) | 0.7 (0.5-0.9) | 163 |
| 1,300,000 | sqlite | 0 (-0-0) / 0 | 16 / 0 | 16 / 0 | 29 (28-30) / 0 | 41 (40-42) | 319 (315-322) | 2.8 (2.6-2.8) | 23.2 (21.3-31.3) | 8.5 (8.4-10.1) | 27.8 (27.6-29.1) | 0.54 (0.51-0.59) | 0.00 | 2.5 | 241 |
| 2,600,000 | arrow | 0 (-2-0) / 2 | 0 (-2-0) / 255 | 11 (9-11) / 255 | 51 (49-51) / 329 (329-330) | 181 (179-181) | 896 | 2.9 (2.2-4.0) | 0.2 | 0.2 (0.2-0.3) | 3.0 (2.3-3.7) | 0.92 (0.69-1.08) | 1.24 (1.02-2.13) | 0.9 (0.7-6.8) | 326 |
| 2,600,000 | sqlite | 0 / 0 | 16 / 0 | 16 / 0 | 33 (32-34) / 0 | 33 (32-34) | 604 | 3.6 (2.8-7.5) | 28.1 (24.3-60.9) | 13.2 (11.7-17.4) | 32.6 (30.2-44.9) | 1.24 (0.94-2.49) | 0.00 (0.00-0.03) | 5.2 (5.2-6.4) | 482 |
| 5,200,000 | arrow | 0 / 2 | 0 / 502 (497-502) | 6 / 504 (499-504) | 19 / 656 | 339 (337-341) | 1,763 (1,679-1,774) | 6.0 (5.7-9.7) | 0.1 (0.1-0.2) | 0.2 (0.1-0.2) | 3.3 (3.0-5.6) | 1.62 (1.35-2.84) | 2.12 (1.82-9.13) | 2.0 (1.7-2.6) | 653 |
| 5,200,000 | sqlite | 0 (-0-1) / 0 | 16 (16-17) / 0 | 16 (16-17) / 0 | 33 / 0 | 33 | 1,172 (1,038-1,172) | 3.8 (3.6-16.0) | 29.9 (27.3-47.9) | 19.1 (18.4-23.6) | 34.8 (32.5-82.0) | 2.58 (1.94-2.91) | 0.00 | 12.6 (10.7-15.6) | 964 |

The answer, split the way the UTxO tables are:

| | 1.3M accounts | 2.6M | 5.2M | how it grows |
|---|---|---|---|---|
| sqlite: anonymous memory after the stake distribution | 29 MB | 33 MB | 33 MB | flat (its 16 MiB page cache) |
| Arrow: anonymous memory after the stake distribution | 31 MB | 51 MB | 19 MB | flat (allocator noise) |
| sqlite: peak anonymous memory during the distribution | 41 MB | 33 MB | 33 MB | flat |
| Arrow: peak anonymous memory during the distribution | 94 MB | 181 MB | 339 MB | linear, about 65 B per account (vectorised temporaries) |
| Arrow: mapped file pages after the distribution (`RssFile`) | 166 MB | 329 MB | 656 MB | the whole file; reclaimable |
| sqlite: page cache after the distribution (cgroup `file`, not in RSS) | 319 MB | 604 MB | 1,172 MB | the whole file; reclaimable |
| sqlite: on disk | 241 MB | 482 MB | 964 MB | about 195 B per account |
| Arrow: on disk | 163 MB | 326 MB | 653 MB | about 130 B per account |
| sqlite: stake distribution | 0.54 s | 1.24 s | 2.58 s | linear, inside VNODE-18's 5 s |
| Arrow: stake distribution | 0.56 s | 0.92 s | 1.62 s | linear |
| sqlite: stake write, committed per 100 blocks | 8.5 µs / row | 13.2 µs | 19.1 µs | grows with B-tree depth and cache misses |

**Committed memory at rest is flat for both stores.** At the epoch boundary sqlite's
peak stays flat while Arrow's vectorised distribution needs about 65 B per account
for its temporaries (339 MB at 5.2M). Both stores leave their whole file in the page
cache after the distribution; Arrow's shows in process RSS because it is mapped.
**Arrow is smaller on disk** (about two thirds of sqlite) **and faster** at the
distribution. Arrow's writes look free only because they go to an in-RAM delta that
grows until the next compaction, which the table does not charge to it.

## Recommendation for A1

**Use sqlite for the UTxO tables as well.** This reversed A1's mechanism, so it was
Elder's call; he chose sqlite on 2026-12-22. The reasons, from the tables above:

1. **Committed memory is not the reason.** A sparse-index Arrow store holds
   7-9 MB of anonymous memory and sqlite 13 MB, both flat from 2.8M to
   11.2M entries, and both a small fraction of the GHC heap Haskell's default backend
   spends on the same UTxO.
2. **RSS at mainnet-like rates is.** At 20x preview's per-block counts a mapped store
   touches its whole 2 GB file between two 100-block flushes (the stress table:
   1,979 MB of `RssFile` before a flush, with `madvise` after every flush). If
   the comparison uses process RSS, a mapped UTxO reports the file; sqlite reports its
   cache. Reading Arrow with `read()` instead (`arrow_pieces_lru`) avoids that, but
   carries 170-178 MB of anonymous memory and is the slowest candidate on the
   block path at 20x (359-371 µs per block).
3. **The store must take writes and survive a power loss.** Arrow needs a run,
   compaction and manifest layer with its own recovery (an LSM tree of our own);
   sqlite updates in place and its WAL recovery exists. "Prefer existing tools over
   writing our own."
4. **One storage engine for A1 and A3**: the same flush, recovery, tuning and memory
   story as VNODE-18.
5. **What sqlite costs:** lookups 5-8 µs warm against 2-3 µs for the sparse
   Arrow store, and 150 µs cold at 4x (the page cache decides: 64 MiB gives
   54 µs for about 50 MB more anonymous memory); 170-184 µs per block
   at 20x preview's rate against 65-70 µs for the mapped sparse store; a
   full copy per ledger snapshot (3-6 s and 2.45 GB at 4x, every 40 × k slots, as
   Haskell's default backend writes its whole table); 17 % more disk, more once
   updates fragment the B-tree. Module 6.3 should size the page cache (16-64 MiB) from
   its own sync measurements.

Had A1 stayed Arrow, these numbers would have set the conditions: use the **sparse** batch index,
not 8 B per entry; either read with `read()` and a bounded cache, or map it and accept
that RSS includes the touched file between `madvise` calls (call `MADV_DONTNEED`, not
`MADV_PAGEOUT`, after every flush, scan and compaction); run the compaction in a
short-lived child process (260-450 MB of anonymous memory at its peak at 4x, and
55-60 MB left with the allocators afterwards); and add the manifest, fsyncs and
recovery described under [crash safety](#the-k-window-the-flush-and-crash-safety).

## Caveats

* **Shared machine.** The containers ran on a development machine under other load:
  timings are rankings (the min-max columns show their spread), memory figures are
  exact. The kernel-wide swap counters moved in a few runs; the benchmark's own cgroup
  has no swap, and its `VmSwap` stayed 0.
* **Rates.** The main tables use preview's 2.7 deletes and 2.9 inserts per block. The
  stress rows multiply every block's counts by 20 (54 deletes per block), a synthetic
  load of the order of mainnet's, not mainnet's distribution.
* **Synthetic 2x and 4x.** The copies keep every distribution of the real entries but
  not the real access locality: lookups and spends are uniform over the keys, which is
  the worst case for every cache here. sqlite's B-tree is built from sorted keys and
  so fully packed; after long random inserts and deletes B-tree pages typically fill
  to about 70 %, so its file grows, while Arrow's compaction re-packs.
* **Cold means "not in the Linux page cache"**, not "after a reboot": the files were
  dropped with `posix_fadvise` inside the container; the host file cache was not
  dropped and may still hold them. Cold latencies are a lower bound.
