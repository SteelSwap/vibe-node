# UTxO Store Benchmarks (A1)

Decision **A1** keeps the UTxO in a memory-mapped Arrow file sorted by `TxIn`, with
the full MemPack `TxOut` bytes, a compact numpy index and the last k states' changes as
small in-memory diffs. Before module 6.3 builds it, Elder asked (2026-12-22) for the
mechanism to be checked against the alternatives at the preview UTxO's real size and at
2x and 4x, with the memory split that decides it measured on Linux, plus the scaling of
the account maps that VNODE-18 puts in sqlite. A1 stays Arrow unless these numbers say
otherwise; if they do, the choice goes back to Elder. Plane: VNODE-95.

!!! question "For Elder: the numbers argue for sqlite, not Arrow, for the UTxO"
    On process memory, stdlib `sqlite3` holds the UTxO in **13-17 MB of RSS at every
    scale** (2.8M, 5.6M and 11.2M entries), with nothing file-backed in the process.
    The best Arrow variant (memory-mapped, `MADV_DONTNEED` after every flush and scan)
    holds **86 MB at 4x for its index alone and about 150 MB after a compaction**, and
    plain memory-mapped Arrow (A1 as written) grows to the size of the file: **1.9 GB
    of RSS after 100,000 random lookups at 4x**. Arrow is faster (point lookups
    2-39x, flushes 2-25x) and 15 % smaller on disk, but it needs a run/compaction layer
    we would write ourselves; sqlite gives in-place updates and a crash-safe WAL, and
    is already the VNODE-18 store. **Recommendation: put the UTxO tables in sqlite
    too.** No node code changes until Elder decides; if A1 stays Arrow, the conditions
    under [Recommendation](#recommendation-for-a1) apply.

## How to run

One command, on any machine with Docker; read-only on the Haskell database:

```bash
uv run --group benchmark python benchmarks/value_types/linux/run_linux.py \
    --db <haskell cardano-node db dir> [--out <scratch dir>]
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
the real distribution (size, multi-asset, datum and script shares below).

Per-block apply uses the real counts of the newest 50,000 preview blocks: a valid
transaction spends its inputs and creates its outputs, a phase-2-invalid one spends its
collateral and creates its collateral return.

### Candidates

| candidate | file and index | how the process reads it |
|---|---|---|
| `arrow_mmap` | Arrow IPC file, 65,536-row record batches sorted by `TxIn`; key = tx id + index **big-endian** (byte order = Haskell `Ord TxIn`, derived on `(TxId, TxIx)`, vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/TxIn.hs:70-71); value = the MemPack `TxOut` bytes; a uint64 array of the first 8 key bytes in RAM (8 B per entry) | `pyarrow.memory_map`, zero-copy views |
| `arrow_mmap_dontneed` | the same | Python `mmap`, plus `madvise(MADV_DONTNEED)` on the whole mapping after a scan, after every flush and after a compaction |
| `arrow_mmap_pageout` | the same | the same with `MADV_PAGEOUT` (Linux 5.4+; CPython has no constant for it, so the benchmark passes Linux's value 21) |
| `arrow_pieces_lru` | the same data in 256-row batches | `pyarrow.OSFile` (`read()` calls, no mmap); a 32 MiB LRU of decoded batches |
| `sqlite` | stdlib `sqlite3`, `WITHOUT ROWID` table `(k BLOB PRIMARY KEY, v BLOB)` with the same 34-byte key, so the B-tree is in `Ord TxIn` order | WAL, `synchronous=NORMAL`, 16 MiB page cache, no mmap |

On Linux, `MADV_DONTNEED` on a shared file mapping unmaps the pages from the process
(`RssFile` drops) and leaves them in the page cache; `MADV_PAGEOUT` also drops them
from the page cache when no other process maps them. On macOS `MADV_DONTNEED` is a hint
the kernel may defer, and there is no `MADV_PAGEOUT`, which is why these numbers come
from Linux.

### The k window and the flush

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
The run and compaction policy here is ours. Neither store fsyncs a flush (like a WAL
commit under `synchronous=NORMAL`); the compaction and the sqlite checkpoint are
fsynced.

### Phases and metrics

Each container copies the store files to a fresh path and drops them from the page
cache (`posix_fadvise(POSIX_FADV_DONTNEED)`, unprivileged) so no cached page is shared
with an earlier container. **Cold** opens that copy; **warm** reads it once first, in
the same container. Then: open; 100,000 random point lookups of existing keys; a full
ordered scan that hands every entry to Python (checking the order); 3,160 blocks at
the real rates (10 flushes of 100 blocks after the k window fills); a compaction (sqlite:
a WAL checkpoint); and memory pressure: the host lowers the container's limit to 2 GB
(`docker update`) and a second process in the container allocates anonymous memory up
to 64 MB below it while 10,000 more lookups run.

After every phase the benchmark records, for its own process, `RssAnon`, `RssFile`
and `VmSwap` from `/proc/self/status` (the fields `vibe.tools.oracle.memsampler` reads
for the soak); for the container, the cgroup v2 `memory.current` and the `anon`,
`file`, `active_file` and `inactive_file` of `memory.stat`; how much of the store file
is in the page cache (`mincore`); the load average; and the VM-wide swap counters.
Every candidate gives the same values for the same 1,000 keys after compaction
(digest per scale in the results).

The runs used **a 6 GB cgroup limit with no swap** (`--memory=6g --memory-swap=6g`);
the pressure phase lowers it to 2 GB so that reclaim happens inside the benchmark's
cgroup only. Timings come from a machine that was shared with other work: they rank
the candidates and are not absolute numbers.

### Haskell's baseline

The node the evaluator runs defaults to the `V2InMemory` LedgerDB backend
(vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/CardanoConfigAdapter.hs:217;
POM.hs:514), which keeps the whole UTxO in the GHC heap
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/InMemory.hs).
Every candidate here keeps the UTxO out of anonymous memory; the question is how much
of it each one lets into the process's RSS.

## Results

<!-- utxo-store tables: python benchmarks/value_types/report.py -->

Per-block rates from the newest 50,000 preview blocks: 2.67 UTxO deletes and 2.9 inserts per block (max 224 and 652).

#### Data and on-disk size

| scale | entries | TxOut bytes mean / p50 / p99 | multi-asset / datum / script share | Arrow file (MB) | Arrow, 256-row batches (MB) | sqlite (MB) | uint64 index in RAM (MB) |
|---|---|---|---|---|---|---|---|
| 1x | 2,811,789 | 148.7 / 66 / 969 | 0.268 / 0.149 / 0.01 | 522 | 525 | 613 | 21.5 |
| 2x | 5,623,578 | 148.7 / 66 / 969 | 0.265 / 0.149 / 0.01 | 1,044 | 1,050 | 1,226 | 42.9 |
| 4x | 11,247,156 | 148.7 / 66 / 969 | 0.266 / 0.149 / 0.01 | 2,088 | 2,099 | 2,452 | 85.8 |

#### 1x: memory (MB; process RssAnon / RssFile growth over the pre-open baseline; median (min-max) of 3 runs)

| candidate (case) | idle after open | after 100k lookups | after full scan | after scan + madvise | after 3160 blocks (10 flushes) | after compaction | store file in page cache after scan | ... after madvise | docker stats after scan (container) | RssFile under pressure | store file in page cache under pressure | OOM kills |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 23 (22-23) / 8 | 27 (24-27) / 495 | 28 (27-29) / 503 |  | 30 (28-31) / 504 | 114 (114-115) / 9 (9-10) | 500 |  | 538 (536-541) | 55 (39-57) | 51 (40-53) | 0 |
| arrow_mmap (warm) | 20 (16-20) / 10 | 24 (20-24) / 503 | 24 (21-25) / 503 |  | 26 (21-27) / 504 | 110 (108-110) / 9 | 500 |  | 90 (85-93) | 54 (43-60) | 51 (42-56) | 0 |
| arrow_mmap_dontneed (cold) | 23 (22-23) / 10 | 27 (25-27) / 495 | 28 (26-29) / 503 | 28 (26-29) / 2 | 30 (26-31) / 4 | 114 (113-114) / 4 | 500 | 500 | 591 (587-594) | 54 (42-58) | 51 (41-54) | 0 |
| arrow_mmap_dontneed (warm) | 20 (16-20) / 10 | 24 (20-24) / 503 | 25 (20-26) / 503 | 25 (20-26) / 2 | 25 (20-28) / 4 | 110 (107-111) / 4 | 500 | 500 | 90 (85-95) | 55 (43-61) | 52 (42-57) | 0 |
| arrow_mmap_pageout (cold) | 24 (20-24) / 10 | 26 (24-27) / 495 | 28 (24-28) / 503 | 28 (24-28) / 3 (2-3) | 30 (25-30) / 4 | 113 (111-115) / 4 | 500 | 0 | 590 (586-595) | 56 (36-59) | 52 (35-55) | 0 |
| arrow_mmap_pageout (warm) | 20 (16-20) / 10 | 24 (20-24) / 503 | 25 (21-25) / 503 | 25 (21-25) / 2 (2-3) | 27 (21-27) / 4 | 110 (108-110) / 4 | 500 | 0 | 90 (86-94) | 56 (44-60) | 52 (43-56) | 0 |
| arrow_pieces_lru (cold) | 24 (20-24) / 1 | 77 (74-77) / 2 | 76 (73-76) / 2 |  | 76 (73-77) / 4 (3-4) | 115 (111-115) / 4 | 503 |  | 138 (133-149) | 4 | 78 (62-84) | 0 |
| arrow_pieces_lru (warm) | 20 (16-20) / 1 | 76 (71-76) / 2 | 75 (71-76) / 2 |  | 75 (71-76) / 4 (3-4) | 112 (107-112) / 4 | 503 |  | 142 (135-146) | 4 | 78 (68-84) | 0 |
| sqlite (cold) | 0 (-0-0) / 0 (0-1) | 16 / 0 (0-1) | 16 / 1 (0-1) |  | 16 / 1 (0-1) | 16 / 1 (0-1) | 613 |  | 75 (75-76) | 1 (0-1) | 110 (109-110) | 0 |
| sqlite (warm) | 0 (-2-0) / 0 (0-1) | 13 (11-13) / 0 (0-1) | 13 (11-13) / 0 (0-1) |  | 13 (11-13) / 0 (0-1) | 13 (11-13) / 0 (0-1) | 613 |  | 75 (75-77) | 0 (0-1) | 98 (97-99) | 0 |

#### 1x: timings (rankings, not absolute numbers)

| candidate (case) | open (s) | lookup p50 (µs) | lookup p99 (µs) | full scan (s) | apply p50 (µs / block) | flush p50 (ms / 100 blocks) | compaction (s) | compaction peak RssAnon (MB) | on disk after (MB) | lookup p50 under pressure (µs) | lookup p99 under pressure (µs) | load (1 min) | VM swap-out pages |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 0.03 (0.03-0.12) | 3.2 (2.9-10.9) | 86 (52-499) | 0.7 (0.6-2.8) | 4.5 (4.4-12.4) | 0.4 (0.4-1.0) | 0.8 (0.6-3.5) | 176 (165-210) | 522 | 149.5 (138.9-433.5) | 803 (748-29,286) | 2 (2-3) | 0 |
| arrow_mmap (warm) | 0.01 (0.01-0.07) | 2.6 (2.6-2.9) | 7 (6-11) | 0.7 (0.6-0.7) | 4.1 (4.0-5.2) | 0.3 | 0.9 (0.5-1.1) | 206 (159-207) | 522 | 155.0 (133.2-167.1) | 568 (453-674) | 2 (2-3) | 0 |
| arrow_mmap_dontneed (cold) | 0.02 (0.01-0.02) | 3.0 (2.8-3.3) | 82 (70-88) | 0.7 (0.7-0.8) | 5.6 (5.5-5.7) | 0.9 (0.8-1.0) | 0.9 (0.6-1.0) | 191 (168-210) | 522 | 153.0 (152.5-164.2) | 791 (779-1,075) | 2 | 0 |
| arrow_mmap_dontneed (warm) | 0.01 | 2.8 (2.7-2.8) | 8 (7-8) | 0.7 | 5.6 (5.4-5.7) | 0.9 | 0.8 (0.7-0.8) | 202 (201-208) | 522 | 147.8 (137.0-328.9) | 686 (633-2,387) | 2 | 0 |
| arrow_mmap_pageout (cold) | 0.02 (0.01-0.06) | 2.9 (2.8-3.1) | 80 (59-126) | 0.7 (0.7-0.8) | 49.7 (43.8-60.5) | 1.3 (1.3-1.4) | 3.0 (2.9-3.3) | 173 (169-176) | 522 | 158.4 (142.5-190.2) | 800 (740-1,897) | 2 | 0 |
| arrow_mmap_pageout (warm) | 0.01 | 2.8 (2.7-3.1) | 9 (7-32) | 0.7 | 50.4 (44.7-59.8) | 1.7 (1.2-1.8) | 3.1 (3.1-13.9) | 166 (148-205) | 522 | 151.8 (142.8-167.7) | 762 (549-1,445) | 2 | 0 |
| arrow_pieces_lru (cold) | 0.01 | 18.4 (18.4-19.2) | 104 (98-117) | 0.8 | 19.0 (18.9-19.6) | 0.4 (0.4-0.5) | 1.0 (0.9-1.1) | 142 (128-147) | 525 | 104.8 (95.8-144.4) | 714 (213-1,136) | 2 | 0 |
| arrow_pieces_lru (warm) | 0.01 (0.01-0.02) | 19.2 (18.3-19.7) | 46 (38-78) | 0.8 (0.8-1.0) | 19.8 (18.2-21.8) | 0.5 (0.4-0.5) | 1.1 (1.0-1.5) | 136 (112-148) | 525 | 111.1 (89.9-147.7) | 442 (182-1,256) | 2 | 0 |
| sqlite (cold) | 0.00 | 20.1 (17.7-32.1) | 545 (223-814) | 1.5 (1.2-1.8) | 7.5 (7.2-8.6) | 3.4 (3.1-3.7) | 0.0 | 16 | 614 | 35.6 (34.5-55.4) | 106 (100-582) | 2 | 0 |
| sqlite (warm) | 0.00 | 6.1 (5.6-6.1) | 20 (14-21) | 1.1 (1.1-1.2) | 7.2 (7.0-7.7) | 3.6 (2.8-11.7) | 0.0 | 13 (11-13) | 614 | 59.0 (24.8-88.7) | 515 (93-1,137) | 2 | 0 |

#### 2x: memory (MB; process RssAnon / RssFile growth over the pre-open baseline; median (min-max) of 3 runs)

| candidate (case) | idle after open | after 100k lookups | after full scan | after scan + madvise | after 3160 blocks (10 flushes) | after compaction | store file in page cache after scan | ... after madvise | docker stats after scan (container) | RssFile under pressure | store file in page cache under pressure | OOM kills |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 43 (43-45) / 13 | 46 (46-49) / 975 | 49 (49-50) / 1,003 |  | 49 (49-54) / 1,004 | 74 / 15 (14-15) | 1,001 |  | 1,005 (1,004-1,005) | 74 (60-74) | 70 (56-70) | 0 |
| arrow_mmap (warm) | 43 (41-45) / 18 (18-19) | 45 (43-47) / 1,002 | 46 (44-48) / 1,003 |  | 47 (45-52) / 1,004 | 75 (73-76) / 15 (14-15) | 1,001 |  | 114 (110-115) | 70 (58-72) | 66 (54-68) | 0 |
| arrow_mmap_dontneed (cold) | 43 (43-45) / 18 | 47 (46-48) / 975 | 49 (48-50) / 1,003 | 49 (48-50) / 2 | 49 (48-54) / 4 | 74 (73-74) / 4 | 1,001 | 1,001 | 1,112 (1,112-1,114) | 75 (60-119) | 71 (56-115) | 0 |
| arrow_mmap_dontneed (warm) | 43 (43-47) / 19 (18-19) | 45 (45-49) / 1,002 | 47 (47-51) / 1,004 (1,003-1,004) | 47 (47-51) / 2 | 48 (47-55) / 4 (3-4) | 76 (76-79) / 4 | 1,001 | 1,001 | 112 (110-115) | 71 (63-115) | 67 (59-111) | 0 |
| arrow_mmap_pageout (cold) | 43 (41-45) / 18 | 47 (44-48) / 974 (974-975) | 48 (46-50) / 1,003 | 48 (46-50) / 2 | 48 (46-54) / 3 (3-4) | 73 (71-74) / 4 | 1,001 | 0 | 1,111 (1,109-1,114) | 75 (63-77) | 71 (59-73) | 0 |
| arrow_mmap_pageout (warm) | 43 (41-45) / 19 (18-19) | 45 (43-47) / 1,002 | 47 (45-49) / 1,003 (1,003-1,004) | 47 (45-49) / 2 (2-3) | 47 (45-53) / 4 | 76 (74-77) / 4 | 1,001 | 0 | 113 (110-116) | 69 (65-71) | 65 (61-67) | 0 |
| arrow_pieces_lru (cold) | 44 (42-45) / 1 | 96 (94-100) / 2 | 96 (90-100) / 2 |  | 96 (94-100) / 4 (3-4) | 96 (94-96) / 4 | 1,007 |  | 156 (149-170) | 4 | 72 (15-115) | 0 |
| arrow_pieces_lru (warm) | 44 (42-45) / 1 | 92 (90-93) / 2 | 90 (88-93) / 2 |  | 92 (91-93) / 4 (3-4) | 91 (89-92) / 4 | 1,007 |  | 153 (151-157) | 4 | 16 (12-77) | 0 |
| sqlite (cold) | 0 (-2-0) / 0 | 17 (15-17) / 0 | 17 (15-17) / 0 |  | 17 (15-17) / 0 | 17 (15-17) / 0 | 1,226 |  | 77 (75-78) | 0 | 108 (81-111) | 0 |
| sqlite (warm) | 0 (-2-0) / 0 (0-1) | 13 (11-13) / 0 (0-1) | 13 (11-13) / 0 (0-1) |  | 13 (11-13) / 0 (0-1) | 13 (11-13) / 0 (0-1) | 1,226 |  | 78 (75-80) | 0 (0-1) | 97 (94-99) | 0 |

#### 2x: timings (rankings, not absolute numbers)

| candidate (case) | open (s) | lookup p50 (µs) | lookup p99 (µs) | full scan (s) | apply p50 (µs / block) | flush p50 (ms / 100 blocks) | compaction (s) | compaction peak RssAnon (MB) | on disk after (MB) | lookup p50 under pressure (µs) | lookup p99 under pressure (µs) | load (1 min) | VM swap-out pages |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 0.06 (0.06-0.23) | 7.0 (3.8-8.5) | 297 (111-708) | 1.9 (1.3-2.1) | 5.9 (4.3-6.6) | 0.6 (0.3-0.8) | 2.6 (2.0-3.5) | 254 (254-258) | 1,044 | 171.9 (167.8-412.7) | 1,203 (1,109-1,972) | 2 | 0 |
| arrow_mmap (warm) | 0.03 (0.02-0.10) | 2.9 (2.8-3.3) | 11 (7-18) | 1.4 (1.4-1.5) | 4.2 (4.2-6.5) | 0.3 | 1.7 (1.5-1.9) | 220 (204-243) | 1,044 | 180.7 (161.8-236.1) | 930 (804-1,947) | 2 | 0 |
| arrow_mmap_dontneed (cold) | 0.04 (0.03-0.05) | 3.8 (3.4-5.4) | 134 (93-142) | 1.6 (1.3-2.1) | 6.6 (6.4-10.0) | 1.3 (1.3-2.8) | 1.4 (1.2-3.3) | 254 (226-260) | 1,044 | 165.6 (159.2-500.1) | 1,228 (946-11,338) | 2 | 0 |
| arrow_mmap_dontneed (warm) | 0.02 (0.01-0.03) | 3.0 (2.9-3.0) | 10 (10-12) | 1.4 | 6.5 (6.4-6.8) | 1.2 (1.1-1.3) | 1.5 (1.2-1.9) | 242 (222-252) | 1,044 | 152.3 (151.8-179.8) | 694 (482-1,464) | 2 | 0 |
| arrow_mmap_pageout (cold) | 0.05 (0.02-0.07) | 3.1 (3.0-3.4) | 82 (80-108) | 1.2 (1.2-1.5) | 62.9 (46.4-69.8) | 1.4 (1.3-1.7) | 9.6 (5.8-12.5) | 251 (237-285) | 1,044 | 225.5 (158.9-379.2) | 1,377 (1,273-1,626) | 2 | 0 |
| arrow_mmap_pageout (warm) | 0.01 (0.01-0.17) | 3.0 (2.8-3.4) | 9 (8-19) | 1.4 (1.3-1.5) | 65.8 (51.6-73.1) | 1.5 (1.4-1.6) | 9.1 (7.8-9.4) | 240 (222-274) | 1,044 | 298.8 (182.6-326.0) | 1,212 (999-1,299) | 2 (2-3) | 0 |
| arrow_pieces_lru (cold) | 0.02 | 22.9 (18.8-35.5) | 228 (131-633) | 1.8 (1.7-3.3) | 20.8 (20.2-35.0) | 0.5 (0.4-0.6) | 2.8 (2.1-6.2) | 222 (209-231) | 1,050 | 187.6 (116.7-372.9) | 1,256 (245-1,525) | 2 (2-3) | 0 |
| arrow_pieces_lru (warm) | 0.06 (0.03-0.13) | 22.8 (19.6-31.7) | 195 (74-335) | 3.0 (1.8-3.5) | 27.2 (21.1-29.3) | 0.6 (0.4-0.6) | 3.4 (1.9-5.7) | 209 (206-220) | 1,050 | 382.6 (112.8-461.2) | 1,846 (213-2,230) | 2 (2-3) | 0 |
| sqlite (cold) | 0.00 (0.00-0.01) | 49.5 (32.7-79.1) | 571 (392-797) | 3.0 (2.8-3.1) | 8.4 (7.8-9.4) | 3.2 (3.2-4.0) | 0.0 | 17 (15-17) | 1,227 | 37.2 (31.2-45.7) | 302 (238-338) | 2 (1-3) | 0 |
| sqlite (warm) | 0.00 | 6.5 (6.0-7.0) | 25 (15-28) | 2.2 (2.1-2.4) | 8.0 (7.5-8.7) | 4.1 (3.4-4.3) | 0.0 | 13 (11-13) | 1,227 | 38.2 (32.3-41.6) | 138 (135-196) | 2 (2-3) | 0 |

#### 4x: memory (MB; process RssAnon / RssFile growth over the pre-open baseline; median (min-max) of 3 runs)

| candidate (case) | idle after open | after 100k lookups | after full scan | after scan + madvise | after 3160 blocks (10 flushes) | after compaction | store file in page cache after scan | ... after madvise | docker stats after scan (container) | RssFile under pressure | store file in page cache under pressure | OOM kills |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 86 / 24 | 90 / 1,868 | 91 (91-92) / 2,004 |  | 91 (91-92) / 2,005 | 151 (151-152) / 25 (25-26) | 2,002 |  | 1,945 (1,944-1,945) | 15 (14-15) | 12 (11-12) | 0 |
| arrow_mmap (warm) | 86 / 35 (34-35) | 88 (88-89) / 1,952 | 90 (89-90) / 2,004 (2,004-2,005) |  | 90 / 2,005 (2,005-2,006) | 148 / 25 | 2,002 |  | 158 (157-166) | 17 (16-17) | 13 | 0 |
| arrow_mmap_dontneed (cold) | 86 (86-87) / 34 | 90 / 1,866 | 91 (91-92) / 2,004 | 91 (90-92) / 2 | 91 (90-91) / 3 (3-4) | 151 (150-151) / 4 | 2,002 | 2,002 | 2,160 (2,158-2,168) | 15 (15-16) | 11 (11-13) | 0 |
| arrow_mmap_dontneed (warm) | 86 (86-88) / 35 (34-35) | 88 (88-90) / 1,952 | 90 (88-91) / 2,004 | 90 (88-91) / 2 | 89 (88-91) / 3 | 148 (146-150) / 4 | 2,002 | 2,002 | 160 (156-167) | 17 (15-18) | 13 (11-15) | 0 |
| arrow_mmap_pageout (cold) | 87 (86-87) / 34 (33-34) | 90 / 1,866 (1,865-1,866) | 91 (91-92) / 2,004 | 91 (91-92) / 2 (2-3) | 92 (91-92) / 4 (3-4) | 152 (151-152) / 4 (3-4) | 2,002 | 0 | 2,161 (2,160-2,168) | 14 (14-15) | 11 (10-12) | 0 |
| arrow_mmap_pageout (warm) | 86 (84-86) / 35 (34-35) | 88 (87-89) / 1,952 | 90 (87-90) / 2,004 | 89 (87-90) / 2 | 90 (89-91) / 4 (3-4) | 148 (146-149) / 4 (3-4) | 2,002 | 0 | 160 (158-168) | 15 (14-17) | 12 (11-13) | 0 |
| arrow_pieces_lru (cold) | 87 (85-88) / 1 | 144 (144-147) / 2 | 144 (144-147) / 2 |  | 145 (144-148) / 3 (3-4) | 186 / 4 | 2,013 |  | 211 (207-215) | 4 | 6 (0-7) | 0 |
| arrow_pieces_lru (warm) | 87 (87-89) / 1 | 139 (138-139) / 2 | 139 (136-139) / 2 |  | 138 (138-139) / 4 (3-4) | 184 (184-186) / 4 | 2,013 |  | 204 (200-211) | 4 | 0 | 0 |
| sqlite (cold) | 1 / 0 (0-1) | 16 / 0 (0-1) | 16 / 0 (0-1) |  | 16 / 0 (0-1) | 16 (16-17) / 0 (0-1) | 2,452 |  | 80 (79-89) | 0 (0-1) | 106 (97-107) | 0 |
| sqlite (warm) | 0 (0-2) / 0 (0-1) | 13 (13-15) / 0 (0-1) | 13 (13-15) / 0 (0-1) |  | 13 (13-15) / 0 (0-1) | 13 (13-15) / 0 (0-1) | 2,452 |  | 78 (78-81) | 0 (0-1) | 106 (106-108) | 0 |

#### 4x: timings (rankings, not absolute numbers)

| candidate (case) | open (s) | lookup p50 (µs) | lookup p99 (µs) | full scan (s) | apply p50 (µs / block) | flush p50 (ms / 100 blocks) | compaction (s) | compaction peak RssAnon (MB) | on disk after (MB) | lookup p50 under pressure (µs) | lookup p99 under pressure (µs) | load (1 min) | VM swap-out pages |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| arrow_mmap (cold) | 0.26 (0.10-0.28) | 6.9 (6.0-8.1) | 375 (288-461) | 3.2 (3.2-3.3) | 5.4 (5.2-6.3) | 0.4 | 5.2 (5.0-5.4) | 401 (370-414) | 2,088 | 473.5 (327.0-509.6) | 4,361 (2,606-5,358) | 2 (2-3) | 7,720 (0-43,729) |
| arrow_mmap (warm) | 0.18 (0.07-0.20) | 4.5 (4.2-5.0) | 29 (17-56) | 4.4 (2.7-4.6) | 7.5 (4.1-17.5) | 0.5 (0.2-0.8) | 3.8 (3.2-7.4) | 421 (414-427) | 2,088 | 258.5 (254.0-510.7) | 1,798 (1,336-3,500) | 2 (2-3) | 0 (0-89) |
| arrow_mmap_dontneed (cold) | 0.14 (0.12-0.34) | 4.8 (4.7-13.2) | 282 (105-787) | 3.0 (3.0-8.8) | 10.5 (7.8-33.0) | 1.7 (1.4-3.2) | 3.2 (2.8-7.4) | 428 (349-449) | 2,088 | 227.9 (183.0-579.4) | 2,640 (1,691-4,405) | 2 | 0 |
| arrow_mmap_dontneed (warm) | 0.07 (0.04-0.08) | 3.4 (3.3-3.6) | 12 (12-18) | 3.3 (2.7-4.1) | 14.6 (6.5-21.7) | 1.8 (1.1-2.3) | 3.7 (2.9-4.4) | 392 (356-395) | 2,088 | 201.0 (154.8-357.5) | 2,122 (1,350-2,242) | 2 | 0 |
| arrow_mmap_pageout (cold) | 0.14 (0.13-0.74) | 4.6 (4.3-16.5) | 454 (108-893) | 3.0 (2.9-5.3) | 82.6 (60.0-150.0) | 2.2 (2.0-2.5) | 20.8 (16.4-34.5) | 420 (409-449) | 2,088 | 433.4 (322.2-442.8) | 3,233 (2,443-3,830) | 2 | 0 (0-2,972) |
| arrow_mmap_pageout (warm) | 0.06 (0.05-0.08) | 3.5 (3.2-4.4) | 15 (8-25) | 3.0 (2.7-3.2) | 87.0 (72.9-112.7) | 2.4 (2.0-2.5) | 18.1 (17.0-34.6) | 435 (364-460) | 2,088 | 451.0 (386.0-501.0) | 2,550 (2,499-2,628) | 2 (2-3) | 0 (0-19,658) |
| arrow_pieces_lru (cold) | 0.23 (0.22-0.26) | 30.5 (20.9-41.1) | 648 (632-888) | 4.0 (3.2-4.5) | 24.6 (18.7-26.9) | 0.5 (0.4-0.5) | 5.9 (5.0-8.9) | 407 (405-411) | 2,099 | 420.1 (173.8-481.0) | 4,352 (2,690-15,743) | 2 (2-3) | 0 (0-894) |
| arrow_pieces_lru (warm) | 0.09 (0.06-0.12) | 19.8 (18.2-20.8) | 66 (53-79) | 3.4 (3.2-3.5) | 20.1 (18.2-21.8) | 0.4 (0.4-0.5) | 4.3 (3.9-4.3) | 395 (380-408) | 2,099 | 103.0 (88.0-113.1) | 641 (487-673) | 2 | 0 |
| sqlite (cold) | 0.00 | 178.8 (152.5-188.0) | 802 (609-891) | 8.7 (6.2-14.5) | 17.4 (10.4-21.5) | 10.3 (4.6-13.1) | 0.0 | 16 (16-17) | 2,453 | 148.8 (67.4-206.8) | 527 (518-788) | 2 | 0 |
| sqlite (warm) | 0.00 | 8.4 (8.3-15.0) | 29 (25-210) | 5.0 (4.4-5.0) | 8.9 (8.8-9.6) | 3.9 (3.7-4.9) | 0.0 | 13 (13-15) | 2,453 | 41.3 (41.0-50.6) | 202 (179-202) | 2 | 0 |

### What the numbers say

* **Plain memory-mapped Arrow becomes the file in RSS.** 100,000 random lookups map
  1.9 GB of the 2.1 GB file at 4x (and 495 of 522 MB at 1x): every page the kernel
  reads in around a lookup stays mapped in the process until something unmaps it.
  After a full scan `RssFile` is the whole file. On process RSS this is the whole
  UTxO resident, only as file pages instead of heap.
* **`MADV_DONTNEED` fixes that at known points and is cheap.** One call over the whole
  mapping takes 5-9 ms at 1x and 17-52 ms over the 2.1 GB file at 4x; after it `RssFile` is 2-4 MB and stays there across
  the apply phase (one call per flush). The pages stay in the page cache, so the next
  lookups are minor faults: per-block apply rises from about 5 to 6-15 µs. What stays
  resident is anonymous: the uint64 index (22 / 43 / 86 MB at 1x / 2x / 4x) and, after
  a compaction, 25-85 MB more that the allocators keep (151 MB in all at 4x). Between two
  calls `RssFile` grows with the pages touched since the last one.
* **`MADV_PAGEOUT` buys nothing over `DONTNEED` for RSS** and drops the pages from the
  page cache too, so every lookup after a flush reads from disk: apply costs 50-87 µs
  per block (10x) and a compaction 3-21 s instead of 1-5 s.
* **Reading Arrow in pieces** (`arrow_pieces_lru`) keeps `RssFile` at 2-4 MB without
  any advice, but its anonymous memory is the index plus the batch cache and
  pyarrow's pool (138-145 MB at 4x), and a lookup that misses the cache decodes a whole
  256-row batch: 18-31 µs per lookup against 3-7 µs for the mapping.
* **sqlite is flat.** 13-17 MB of anonymous memory (its 16 MiB page cache) and nothing
  file-backed, at 1x, 2x and 4x alike, through lookups, scans, flushes and pressure. Its
  reads go through the kernel's page cache, which is charged to the container
  (`memory.stat` `file`: the whole 2.45 GB file after a scan at 4x) but not to the
  process. It is slower: warm lookups 6-8 µs against 3-5 µs; cold lookups at 4x
  179 µs against 5-7 µs, because the B-tree's inner pages do not fit the 16 MiB cache
  and come from disk, while the Arrow candidates keep their index in RAM; flushes
  3-10 ms per 100 blocks against under 2 ms. It needs no compaction.
* **Disk.** Arrow 522 / 1,044 / 2,088 MB (about 195 B per entry), sqlite 613 / 1,226 /
  2,452 MB (about 229 B per entry, +17 %). MB here and in every table is 2^20 bytes.
* **Under pressure nothing is killed.** With the limit at 2 GB and the second process
  filling it, every candidate's file pages are reclaimed (the mapped ones included:
  `RssFile` falls from 2 GB to 15 MB at 4x) and lookups slow to 0.04-0.5 ms (p50); no
  OOM kill in 90 runs. Anonymous memory has nowhere to go (no swap), so only the
  anonymous part of each candidate is truly committed.
* **`docker stats` is not a stable measure of a mapped file.** It subtracts the
  container's `inactive_file`; after the same scan it showed 1.9-2.2 GB for a cold
  `arrow_mmap` run and 158 MB for a warm one, depending only on which LRU list the
  pages sat on. Process `RssFile` (what the soak's sampler records) does not move with
  that.
* **The block path is not the bottleneck at preview rates.** Per-block apply with the
  k window in RAM is 4-27 µs for every candidate except `MADV_PAGEOUT`; the window
  itself (12,701 entries at preview's 2.7 deletes and 2.9 inserts per block) is too
  small to see in RSS. At mainnet rates the window grows with the rate (section 3 of
  [Value-Type Benchmarks](value-types.md#3-disk-backed-maps-for-the-account-state-vnode-18-a3):
  about 160 B per entry).

## Account-map scaling (VNODE-18: sqlite against Arrow)

`disk_maps.py` from the [A8 page](value-types.md#3-disk-backed-maps-for-the-account-state-vnode-18-a3),
in the same Linux container, at 1.3M, 2.6M and 5.2M accounts shaped from the real
preview accounts (29 % pool-delegated, 20 % DRep-delegated) and the real per-credential
stake: 100,000 point reads, 20,000 account writes, 100,000 instant-stake writes
committed per block and per 100 blocks, the epoch-boundary stake distribution and a
compaction. Memory is the process's `RssAnon` / `RssFile` growth over the store's
pre-open baseline (MB); median (min-max) of three runs. Both stores give the same
distribution at every size.

| accounts | store | idle: anon / file (MB) | after 100k reads | after writes | after stake distribution | peak anon in distribution (MB) | cgroup page cache (MB) | point read (µs) | stake write, commit per block (µs / row) | stake write, commit per 100 blocks (µs / row) | account write (µs) | stake distribution (s) | compaction (s) | bulk build (s) | on disk (MB) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1,300,000 | arrow | 0 / 2 | 0 / 129 | 11 / 129 | 31 / 166 (166-167) | 94 | 464 (456-484) | 2.8 (2.1-3.0) | 0.3 (0.2-0.4) | 0.2 | 2.7 (2.3-3.7) | 0.56 (0.48-0.65) | 0.62 (0.48-1.04) | 0.7 (0.5-0.9) | 163 |
| 1,300,000 | sqlite | 0 (-0-0) / 0 | 16 / 0 | 16 / 0 | 29 (28-30) / 0 | 41 (40-42) | 319 (315-322) | 2.8 (2.6-2.8) | 23.2 (21.3-31.3) | 8.5 (8.4-10.1) | 27.8 (27.6-29.1) | 0.54 (0.51-0.59) | 0.00 | 2.5 | 241 |
| 2,600,000 | arrow | 0 (-2-0) / 2 | 0 (-2-0) / 255 | 11 (9-11) / 255 | 51 (49-51) / 329 (329-330) | 181 (179-181) | 896 | 2.9 (2.2-4.0) | 0.2 | 0.2 (0.2-0.3) | 3.0 (2.3-3.7) | 0.92 (0.69-1.08) | 1.24 (1.02-2.13) | 0.9 (0.7-6.8) | 326 |
| 2,600,000 | sqlite | 0 / 0 | 16 / 0 | 16 / 0 | 33 (32-34) / 0 | 33 (32-34) | 604 | 3.6 (2.8-7.5) | 28.1 (24.3-60.9) | 13.2 (11.7-17.4) | 32.6 (30.2-44.9) | 1.24 (0.94-2.49) | 0.00 (0.00-0.03) | 5.2 (5.2-6.4) | 482 |
| 5,200,000 | arrow | 0 / 2 | 0 / 502 (497-502) | 6 / 504 (499-504) | 19 / 656 | 339 (337-341) | 1,763 (1,679-1,774) | 6.0 (5.7-9.7) | 0.1 (0.1-0.2) | 0.2 (0.1-0.2) | 3.3 (3.0-5.6) | 1.62 (1.35-2.84) | 2.12 (1.82-9.13) | 2.0 (1.7-2.6) | 653 |
| 5,200,000 | sqlite | 0 (-0-1) / 0 | 16 (16-17) / 0 | 16 (16-17) / 0 | 33 / 0 | 33 | 1,172 (1,038-1,172) | 3.8 (3.6-16.0) | 29.9 (27.3-47.9) | 19.1 (18.4-23.6) | 34.8 (32.5-82.0) | 2.58 (1.94-2.91) | 0.00 | 12.6 (10.7-15.6) | 964 |

The answer, at mainnet-like account counts:

| | 1.3M accounts | 2.6M | 5.2M | how it grows |
|---|---|---|---|---|
| sqlite: process RSS after the stake distribution (anon + file) | 29 MB | 33 MB | 33 MB | flat (its page cache) |
| Arrow (mmap): process RSS after the stake distribution | 197 MB | 380 MB | 675 MB | linear, about 130 B per account |
| sqlite: on disk | 241 MB | 482 MB | 964 MB | linear, about 195 B per account |
| Arrow: on disk | 163 MB | 326 MB | 653 MB | linear, about 130 B per account |
| sqlite: stake distribution | 0.54 s | 1.24 s | 2.58 s | linear, inside VNODE-18's 5 s |
| Arrow: stake distribution | 0.56 s | 0.92 s | 1.62 s | linear |
| sqlite: stake write, commit per 100 blocks | 8.5 µs / row | 13.2 µs | 19.1 µs | grows with B-tree depth and cache misses |

**sqlite scales better in memory** (its RSS does not grow with the number of
accounts), **Arrow scales better on disk** (about two thirds of sqlite's size) **and in
time** (its distribution is vectorised; sqlite's is one SQL query). Arrow's writes look
free only because they go to an in-RAM delta that grows until the next compaction,
which is memory the table above does not charge to it at the epoch boundary.

## Recommendation for A1

**Use sqlite for the UTxO tables as well, and keep Arrow out of the UTxO path.** This
reverses A1's mechanism, so it is Elder's call; nothing in the node changes until he
decides. The reasons, from the tables above:

1. Memory is the requirement, and sqlite is the only candidate whose process RSS does
   not depend on the UTxO's size or on what was read last: 13-17 MB at 2.8M, 5.6M and
   11.2M entries. The best Arrow variant holds 86-150 MB at 4x (index plus allocator
   leftovers) and needs `madvise` discipline to stay there; plain A1 holds the file.
2. The store must take writes. Arrow needs a run/compaction layer (an LSM tree of our
   own) with its own crash recovery; sqlite updates in place and its WAL is crash-safe.
   "Prefer existing tools over writing our own."
3. One storage engine for A1 and A3: the same flush, the same recovery, the same
   tuning, and the same answer to "what does the node keep in RSS".
4. What sqlite costs: about 2.3x slower warm lookups, 26-39x slower cold lookups at 4x (inner
   B-tree pages from disk; raising the page cache trades RSS for that), 17 % more disk,
   3-10 ms per 100-block flush. None of these is near the per-block budget at the
   measured rates; sync throughput after a cold start is the place to watch.

If A1 stays Arrow, these numbers set the conditions: map it with Python's `mmap` and
call `madvise(MADV_DONTNEED)` after every flush, scan and compaction (not
`MADV_PAGEOUT`); budget 8 B per entry of anonymous memory for the index; run the
compaction in a short-lived child process (its peak is 400 MB of anonymous memory at 4x,
three copies of the index while it is rebuilt, and 25-85 MB stays with the allocators
afterwards); and measure the RSS between flushes at mainnet rates, where more pages are
touched per flush interval.

## Caveats

* **Shared machine.** The containers ran on a development machine under other load:
  timings are rankings (the min-max columns show their spread), memory figures are
  exact. In 6 of 90 UTxO runs, all at 4x, the VM-wide swap-out counter moved (up to
  44k pages);
  the benchmark's own cgroup has no swap, and its `VmSwap` stayed 0.
* **Preview's block rates.** 2.7 deletes and 2.9 inserts per block keep the k window
  and the flushes small; mainnet blocks carry far more, which raises every candidate's
  flush cost and, for the mapped Arrow file, the pages touched between two
  `madvise` calls.
* **Synthetic 2x and 4x.** The copies keep every distribution of the real entries but
  not the real access locality: lookups and spends are uniform over the keys, which is
  the worst case for every cache here.
* **Cold means "not in the page cache"**, not "after a reboot": the files were dropped
  from the cache with `posix_fadvise`, the device's own cache was not.
