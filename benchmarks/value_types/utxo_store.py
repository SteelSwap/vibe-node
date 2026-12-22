"""A1: which mechanism holds the UTxO tables (Elder's request, 2026-12-22).

Decision A1 keeps the UTxO in a memory-mapped Arrow file sorted by ``TxIn`` with the
full MemPack ``TxOut`` bytes and a compact numpy index, with the last k states' changes
as small in-memory diffs. This benchmark checks that choice against the alternatives
at the preview UTxO's real size (2,811,789 entries) and at 2x and 4x, with the memory
split that decides it (anonymous vs file-backed pages) measured on Linux.

Candidates (one ``Store`` class each, same lookups, scans and block diffs):

* ``arrow_mmap``: the A1 design as is. An Arrow IPC file of 65,536-row record
  batches, sorted by ``TxIn`` in Haskell ``Ord`` order, key = transaction id then the
  index big-endian (so byte order is ``Ord TxIn``: TxIn.hs:71 derives ``Ord`` on
  ``(TxId, TxIx)``, and ``TxIx`` is a ``Word16``), value = the MemPack ``TxOut`` bytes
  as Haskell's tables hold them. ``pyarrow.memory_map``; a uint64 array of the first
  8 key bytes in RAM is the index (8 B per entry).
* ``arrow_mmap_dontneed`` / ``arrow_mmap_pageout``: the same file mapped with Python's
  ``mmap`` (so the mapping can be advised), plus ``madvise(MADV_DONTNEED)`` or
  ``madvise(MADV_PAGEOUT)`` on the whole mapping after a scan, after each flush and
  after a compaction. On Linux, ``MADV_DONTNEED`` on a shared file mapping unmaps the
  pages from this process (RssFile drops) but leaves them in the page cache, still
  charged to the cgroup as file pages; ``MADV_PAGEOUT`` (Linux 5.4+) also reclaims
  them from the page cache if no one else maps them. On macOS ``MADV_DONTNEED`` is a
  hint the kernel may defer and there is no ``MADV_PAGEOUT``.
* ``arrow_mmap_sparse``: ``arrow_mmap_dontneed`` without the dense index: a "fence"
  list of the first key of every 65,536-row batch (172 keys at 4x) picks the batch,
  and a binary search over that batch's mapped key column finds the row (zero-copy
  numpy view). This is how sqlite's B-tree and an LSM's fence pointers find a key, and
  it checks whether the 8 B per entry of anonymous index is needed at all.
* ``arrow_pieces_lru``: the same sorted data in 256-row record batches, read with a
  ``pyarrow.OSFile`` (``read()`` calls, no mmap) and kept in a bounded LRU of batches
  (32 MiB); the same uint64 index in RAM.
* ``sqlite``: stdlib ``sqlite3``, ``WITHOUT ROWID`` table ``(k BLOB PRIMARY KEY, v
  BLOB)``, the same 34-byte key (so the B-tree order is ``Ord TxIn``), WAL,
  ``synchronous=NORMAL``, a 16 MiB page cache, no mmap.
* ``sqlite_cache64``: the same with a 64 MiB page cache, enough for every interior
  B-tree page at 4x, to check how much of sqlite's cold-lookup cost is the cache size.

Rollback and flushing, as the LedgerDB does it: the last k = 2160 blocks' changes stay
in RAM as one diff per block (and one overlay map for lookups); once a block is older
than k its changes go to a pending batch, flushed every 100 blocks. sqlite applies a
flush in one transaction. The Arrow stores cannot change their file in place, so a
flush writes a small sorted Arrow "run" (tombstone = empty value) that lookups check
newest first, and a compaction merges base and runs into a new base file in one
streaming pass, batch by batch. This is the shape of Haskell's on-disk V2 backend
(ouroboros-consensus-lsm, Storage/LedgerDB/V2/LSM.hs: an LSM tree over MemPack
``TxIn``/``TxOut`` bytes, :139-176), with our own run/compaction policy.

Phases, each followed by a memory sample (``_linuxmem.sample``): open; 100,000 random
point lookups of existing keys; a full ordered scan that hands every entry to Python;
applying 3,160 blocks at the real per-block input/output counts of the newest preview
blocks (10 flushes); a compaction; durability (10 flushes of the same size made
durable: sqlite ``synchronous=FULL``, Arrow fsync of the run file and its directory;
then a snapshot of the tables as a Haskell-style ledger snapshot needs one: sqlite's
online backup API into a new file, Arrow hard links of base and runs); then memory
pressure: the store is scanned again without any ``madvise`` (so a mapped store is
fully mapped again), the host lowers the container's limit and a second process
allocates anonymous memory toward it while 10,000 more lookups run.

Subcommands: ``rates`` (host, reads the ImmutableDB: per-block UTxO deletes and
inserts), ``build`` (container: the stores for one scale from the snapshot tables),
``measure`` (container: one candidate, one scale, one case). ``linux/run_linux.py``
runs the whole matrix in Docker.
"""

from __future__ import annotations

import argparse
import array
import bisect
import collections
import hashlib
import json
import mmap
import os
import random
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from _common import machine  # noqa: E402
from _linuxmem import (  # noqa: E402
    PeakProc,
    cgroup_memory,
    cold_copy,
    drop_cache,
    memory_events,
    proc_status,
    read_through,
    sample,
    swap_activity,
)

CANDIDATES = (
    "arrow_mmap",
    "arrow_mmap_dontneed",
    "arrow_mmap_pageout",
    "arrow_mmap_sparse",
    "arrow_pieces_lru",
    "sqlite",
    "sqlite_cache64",
)
BIG_BATCH = 65_536
SMALL_BATCH = 256
LRU_MB = 32
SQLITE_CACHE_KIB = 16_384
K = 2160
FLUSH_EVERY = 100
APPLY_BLOCKS = K + 10 * FLUSH_EVERY
N_LOOKUPS = 100_000
N_PRESSURE_LOOKUPS = 10_000
N_DURABLE_FLUSHES = 10
PRESSURE_MARGIN_MB = 192
SEED = 20261222
KEY_LEN = 34

# -- rates (host) --------------------------------------------------------------------


def block_rates(db_arg: str | None, n_blocks: int) -> list[tuple[int, int]]:
    """Per block (UTxO deletes, UTxO inserts), oldest first, of the newest ``n_blocks``.

    A valid transaction spends its inputs and creates its outputs; a phase-2-invalid
    one (listed in the block's ``invalid_transactions``) spends its collateral and
    creates its collateral return (conway.cddl ``block``; the UTXOS rule).
    """
    import cbor2pure
    from _preview_db import chunk_numbers, db_path, iter_chunk_blocks

    def items(x):
        if isinstance(x, cbor2pure.CBORTag):
            x = x.value
        return list(x) if x is not None else []

    db = db_path(db_arg)
    out: list[tuple[int, int]] = []
    for chunk in reversed(chunk_numbers(db)):
        rows = []
        for raw in iter_chunk_blocks(db, chunk):
            era, blk = cbor2pure.loads(raw)
            if era < 2:
                rows.append((0, 0))
                continue
            invalid = set(items(blk[4])) if len(blk) > 4 else set()
            d = i = 0
            for n, body in enumerate(blk[1]):
                if n in invalid:
                    d += len(items(body.get(13)))
                    i += 1 if 16 in body else 0
                else:
                    d += len(items(body.get(0)))
                    i += len(list(body.get(1, [])))
            rows.append((d, i))
        out[:0] = rows
        if len(out) >= n_blocks:
            break
    return out[-n_blocks:]


# -- build (container) ---------------------------------------------------------------


def _head(buf, i: int) -> tuple[int, int, int]:
    ib = buf[i]
    major, ai = ib >> 5, ib & 0x1F
    i += 1
    if ai < 24:
        return major, ai, i
    if ai == 31:
        return major, -1, i
    n = 1 << (ai - 24)
    return major, int.from_bytes(buf[i : i + n], "big"), i + n


def parse_tvar(path: Path, limit: int = 0):
    """(mmap, sort keys (N, 34) uint8, value offsets, value lengths) of a tables file."""
    import numpy as np

    f = open(path, "rb")  # noqa: SIM115 - the mapping outlives this function
    mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    major, n, i = _head(mm, 0)
    assert major == 4 and n == 1, "tvar: expected a one-element list"
    major, count, i = _head(mm, i)
    assert major == 5, "tvar: expected a map"  # Haskell writes it indefinite-length
    keys = bytearray()
    vstart = array.array("q")
    vlen = array.array("i")
    seen = 0
    while (count < 0 or seen < count) and not (limit and seen >= limit):
        if count < 0 and mm[i] == 0xFF:
            break
        _, kn, i = _head(mm, i)
        assert kn == 34
        k = mm[i : i + 34]
        # MemPack TxIn: TxId then TxIx little-endian; the sort key stores TxIx big-endian
        keys += k[:32]
        keys.append(k[33])
        keys.append(k[32])
        i += 34
        _, vn, i = _head(mm, i)
        vstart.append(i)
        vlen.append(vn)
        i += vn
        seen += 1
    vstart = np.frombuffer(vstart, dtype=np.int64)
    vlen = np.frombuffer(vlen, dtype=np.int32)
    count = seen
    return mm, np.frombuffer(bytes(keys), dtype=np.uint8).reshape(count, KEY_LEN), vstart, vlen


def lexsort_keys(keys):
    """Row order of ``keys`` (N, 34) in ``Ord TxIn`` order (byte order of the sort key)."""
    import numpy as np

    cols = [keys[:, a : a + 8].copy().view(">u8").ravel() for a in (0, 8, 16, 24)]
    idx = keys[:, 32:34].copy().view(">u2").ravel()
    return np.lexsort((idx, cols[3], cols[2], cols[1], cols[0]))


def _sync(path: Path, drop: bool) -> None:
    """Fsync ``path`` (fsync is per file, any descriptor will do); optionally drop its
    now-clean pages from the page cache.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
        if drop and hasattr(os, "posix_fadvise"):
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def _sync_dir(d: Path) -> None:
    fd = os.open(d, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class RechunkWriter:
    """An Arrow IPC file writer that emits record batches of exactly ``rows`` rows."""

    def __init__(self, path: Path, schema, rows: int, drop_behind: bool = False):
        import pyarrow as pa

        self.pa, self.rows, self.drop_behind = pa, rows, drop_behind
        self.written = 0
        self.path = path
        self.sink = pa.OSFile(str(path), "wb")
        self.w = pa.ipc.new_file(self.sink, schema)
        self.pending: list = []
        self.n = 0
        self.prefixes: list = []

    def write(self, table) -> None:
        if table.num_rows == 0:
            return
        self.pending.append(table)
        self.n += table.num_rows
        if self.n >= self.rows:
            t = self.pa.concat_tables(self.pending).combine_chunks()
            full = (t.num_rows // self.rows) * self.rows
            self._emit(t.slice(0, full))
            rest = t.slice(full)
            self.pending = [rest] if rest.num_rows else []
            self.n = rest.num_rows

    def _emit(self, t) -> None:
        import numpy as np

        for b in t.to_batches(max_chunksize=self.rows):
            self.w.write_batch(b)
            kc = b.column(0)
            kb = np.frombuffer(kc.buffers()[1], dtype=np.uint8)
            kb = kb[kc.offset * KEY_LEN : (kc.offset + b.num_rows) * KEY_LEN]
            self.prefixes.append(kb.reshape(-1, KEY_LEN)[:, :8].copy().view(">u8").ravel())
            self.written += b.nbytes
            if self.drop_behind and self.written >= 256 * 2**20:
                # a compaction should not fill the page cache with the file it writes
                self.sink.flush()
                _sync(self.path, drop=True)
                self.written = 0

    def close(self):
        import numpy as np

        if self.pending:
            self._emit(self.pa.concat_tables(self.pending).combine_chunks())
        self.w.close()
        self.sink.close()
        _sync(self.path, drop=self.drop_behind)
        if not self.prefixes:
            return np.empty(0, dtype=np.uint64)
        return np.concatenate(self.prefixes).astype(np.uint64)


def schema():
    import pyarrow as pa

    return pa.schema([("k", pa.binary(KEY_LEN)), ("v", pa.binary())])


def build(tables: Path, scale: int, out: Path, limit: int = 0) -> dict:
    """The stores for one scale, plus the shared op inputs; returns the shape summary."""
    import sqlite3

    import numpy as np
    import pyarrow as pa
    from _mempack import read_tx_out

    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    t0 = time.perf_counter()
    mm, keys, vstart, vlen = parse_tvar(tables / "tvar", limit)
    n0 = len(keys)
    res: dict[str, Any] = {"scale": scale, "real_entries": n0, "parse_s": 0.0}
    res["parse_s"] = round(time.perf_counter() - t0, 1)
    # synthetic copies: every real entry again under tx id blake2b(tx id || copy no.),
    # so outputs per transaction, index values and every value byte keep the real shape
    parts = [keys]
    for c in range(1, scale):
        kc = bytearray(keys.tobytes())
        for j in range(n0):
            o = j * KEY_LEN
            kc[o : o + 32] = hashlib.blake2b(
                bytes(kc[o : o + 32]) + bytes([c]), digest_size=32
            ).digest()
        parts.append(np.frombuffer(bytes(kc), dtype=np.uint8).reshape(n0, KEY_LEN))
    allk = np.concatenate(parts) if scale > 1 else keys
    del parts
    n = len(allk)
    t1 = time.perf_counter()
    order = lexsort_keys(allk)
    for a in range(0, n - 1, 1 << 20):
        sk = allk[order[a : a + (1 << 20) + 1]]
        assert not np.all(sk[1:] == sk[:-1], axis=1).any(), "duplicate keys"
    del sk
    res["sort_s"] = round(time.perf_counter() - t1, 1)
    src = (order % n0).astype(np.int64)

    sch = schema()
    t2 = time.perf_counter()
    big = RechunkWriter(out / "base.arrow", sch, BIG_BATCH)
    small = RechunkWriter(out / "pieces.arrow", sch, SMALL_BATCH)
    db = sqlite3.connect(out / "utxo.sqlite", isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=OFF")
    db.execute("CREATE TABLE utxo (k BLOB PRIMARY KEY, v BLOB NOT NULL) WITHOUT ROWID")
    db.execute("BEGIN")
    for a in range(0, n, BIG_BATCH):
        rows = order[a : a + BIG_BATCH]
        kb = allk[rows].tobytes()
        vals = [mm[vstart[s] : vstart[s] + vlen[s]] for s in src[a : a + BIG_BATCH]]
        karr = pa.FixedSizeBinaryArray.from_buffers(
            pa.binary(KEY_LEN), len(rows), [None, pa.py_buffer(kb)]
        )
        t = pa.Table.from_arrays([karr, pa.array(vals, type=pa.binary())], schema=sch)
        big.write(t)
        small.write(t)
        db.executemany(
            "INSERT INTO utxo VALUES (?, ?)",
            ((kb[i * KEY_LEN : (i + 1) * KEY_LEN], v) for i, v in enumerate(vals)),
        )
    db.execute("COMMIT")
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    np.save(out / "base.prefix.npy", big.close())
    np.save(out / "pieces.prefix.npy", small.close())
    res["write_s"] = round(time.perf_counter() - t2, 1)

    rng = random.Random(SEED + scale)
    look = [rng.randrange(n) for _ in range(N_LOOKUPS + N_PRESSURE_LOOKUPS)]
    (out / "lookup_keys.bin").write_bytes(b"".join(allk[r].tobytes() for r in look))
    spend = rng.sample(range(n), min(60_000, n // 2))
    (out / "spend_keys.bin").write_bytes(b"".join(allk[r].tobytes() for r in spend))
    vs = rng.sample(range(n0), min(20_000, n0))
    (out / "values.bin").write_bytes(
        b"".join(
            int(vlen[s]).to_bytes(4, "little") + mm[vstart[s] : vstart[s] + vlen[s]] for s in vs
        )
    )
    # shape of what was stored (the copies repeat it exactly)
    tags: collections.Counter = collections.Counter()
    ma = datum = script = 0
    n_shape = min(200_000, n0)
    for s in rng.sample(range(n0), n_shape):
        f = read_tx_out(mm[vstart[s] : vstart[s] + vlen[s]])
        tags[f.tag] += 1
        ma += f.multi_asset is not None
        datum += f.datum is not None
        script += f.script is not None
    res.update(
        {
            "entries": n,
            "value_bytes_mean": round(float(vlen.mean()), 1),
            "value_bytes_p50": int(np.percentile(vlen, 50)),
            "value_bytes_p99": int(np.percentile(vlen, 99)),
            "value_bytes_max": int(vlen.max()),
            "multi_asset_share": round(ma / n_shape, 3),
            "datum_share": round(datum / n_shape, 3),
            "script_share": round(script / n_shape, 3),
            "txout_tag_share": {str(k): round(v / n_shape, 3) for k, v in sorted(tags.items())},
            "disk_mb": {
                "arrow_mmap": _mb(out / "base.arrow", out / "base.prefix.npy"),
                "arrow_pieces_lru": _mb(out / "pieces.arrow", out / "pieces.prefix.npy"),
                "sqlite": _mb(out / "utxo.sqlite"),
                "prefix_index_ram": _mb(out / "base.prefix.npy"),
            },
            "build_s": round(time.perf_counter() - t0, 1),
        }
    )
    return res


def _mb(*paths: Path) -> float:
    return round(sum(p.stat().st_size for p in paths if p.exists()) / 2**20, 1)


# -- stores --------------------------------------------------------------------------


class _Runs:
    """Flushed changes not yet compacted: small sorted Arrow files, newest first."""

    def __init__(self, d: Path):
        self.dir = d
        d.mkdir(exist_ok=True)
        self.runs: list = []  # (np S34 keys, offsets memoryview, data memoryview, mapping)
        self.n = 0

    def write(self, pending: dict[bytes, bytes | None], durable: bool = False) -> None:
        import numpy as np
        import pyarrow as pa

        ks = sorted(pending)
        kb = b"".join(ks)
        karr = pa.FixedSizeBinaryArray.from_buffers(
            pa.binary(KEY_LEN), len(ks), [None, pa.py_buffer(kb)]
        )
        varr = pa.array([pending[k] or b"" for k in ks], type=pa.binary())
        path = self.dir / f"run-{self.n:05d}.arrow"
        self.n += 1
        t = pa.Table.from_arrays([karr, varr], schema=schema())
        # not fsynced, like a sqlite WAL commit under synchronous=NORMAL; a compaction
        # fsyncs the new base (like a WAL checkpoint)
        with pa.OSFile(str(path), "wb") as s, pa.ipc.new_file(s, t.schema) as w:
            w.write_table(t, max_chunksize=len(ks) or 1)
        if durable:  # the run and its directory entry survive a power loss
            _sync(path, drop=False)
            _sync_dir(self.dir)
        src = pa.memory_map(str(path), "r")
        rb = pa.ipc.open_file(src).get_batch(0)
        v = rb.column(1)
        self.runs.insert(
            0,
            (
                np.frombuffer(kb, dtype=f"S{KEY_LEN}"),
                memoryview(v.buffers()[1]).cast("i"),
                memoryview(v.buffers()[2]) if v.buffers()[2] is not None else memoryview(b""),
                src,
                path,
            ),
        )

    def get(self, k: bytes):
        """``(found, value)``; a found empty value is a tombstone (``None``)."""
        ks = k.rstrip(b"\0")
        for keys, offs, data, _src, _p in self.runs:
            i = int(keys.searchsorted(k))
            if i < len(keys) and keys[i] == ks:
                v = data[offs[i] : offs[i + 1]].tobytes()
                return True, (v or None)
        return False, None

    def merged(self) -> dict[bytes, bytes | None]:
        out: dict[bytes, bytes | None] = {}
        for keys, offs, data, _src, _p in reversed(self.runs):  # oldest first
            for i in range(len(keys)):
                k = bytes(keys[i]).ljust(KEY_LEN, b"\0")
                v = data[offs[i] : offs[i + 1]].tobytes()
                out[k] = v or None
        return out

    def clear(self) -> None:
        for _k, _o, _d, src, path in self.runs:
            src.close()
            path.unlink()
        self.runs = []


class ArrowStore:
    """Sorted Arrow base file + runs. ``mode``: mmap (pyarrow), pymmap (+advice), pieces."""

    def __init__(self, d: Path, mode: str, advice: int | None = None, sparse: bool = False):
        import numpy as np
        import pyarrow as pa

        self.np, self.pa, self.dir, self.mode, self.advice = np, pa, d, mode, advice
        self.sparse = sparse
        self.name = "pieces" if mode == "pieces" else "base"
        self.batch = SMALL_BATCH if mode == "pieces" else BIG_BATCH
        self.runs = _Runs(d / "runs")
        self._open()

    def files(self) -> list[Path]:
        return [self.dir / f"{self.name}.arrow"]

    def _open(self) -> None:
        np, pa = self.np, self.pa
        path = self.dir / f"{self.name}.arrow"
        self.prefix = None if self.sparse else np.load(self.dir / f"{self.name}.prefix.npy")
        self.pymm = None
        if self.mode == "pieces":
            self.src = pa.OSFile(str(path), "rb")
            self.reader = pa.ipc.open_file(self.src)
            self.cache: collections.OrderedDict = collections.OrderedDict()
            self.cache_bytes = 0
            self.misses = 0
        else:
            if self.mode == "pymmap":
                self._fh = open(path, "rb")  # noqa: SIM115
                self.pymm = mmap.mmap(self._fh.fileno(), 0, access=mmap.ACCESS_READ)
                self.src = pa.BufferReader(pa.py_buffer(self.pymm))
            else:
                self.src = pa.memory_map(str(path), "r")
            self.reader = pa.ipc.open_file(self.src)
            self.batches = [self._views(self.reader.get_batch(i)) for i in range(self.nb)]
            if self.sparse:
                # zero-copy S34 views of each batch's mapped key column, and the first
                # key of every batch as the only index held in RAM
                self.kcols = [
                    np.frombuffer(kmv, dtype=f"S{KEY_LEN}") for kmv, _o, _d, _n in self.batches
                ]
                self.fences = [kmv[:KEY_LEN].tobytes() for kmv, _o, _d, _n in self.batches]

    @property
    def nb(self) -> int:
        return self.reader.num_record_batches

    @staticmethod
    def _views(rb) -> tuple:
        k, v = rb.column(0), rb.column(1)
        assert k.offset == 0 and v.offset == 0
        return (
            memoryview(k.buffers()[1]),
            memoryview(v.buffers()[1]).cast("i"),
            memoryview(v.buffers()[2]),
            rb.nbytes,
        )

    def _batch(self, b: int) -> tuple:
        if self.mode != "pieces":
            return self.batches[b]
        c = self.cache
        hit = c.get(b)
        if hit is not None:
            c.move_to_end(b)
            return hit
        self.misses += 1
        views = self._views(self.reader.get_batch(b))
        c[b] = views
        self.cache_bytes += views[3]
        while self.cache_bytes > LRU_MB * 2**20:
            _, old = c.popitem(last=False)
            self.cache_bytes -= old[3]
        return views

    def _key(self, row: int) -> bytes:
        kmv = self._batch(row // self.batch)[0]
        o = (row % self.batch) * KEY_LEN
        return kmv[o : o + KEY_LEN].tobytes()

    def _value(self, row: int) -> bytes:
        _k, offs, data, _n = self._batch(row // self.batch)
        r = row % self.batch
        return data[offs[r] : offs[r + 1]].tobytes()

    def _base_row(self, k: bytes) -> int | None:
        if self.sparse:
            b = bisect.bisect_right(self.fences, k) - 1
            if b < 0:
                return None
            col = self.kcols[b]
            i = int(col.searchsorted(k))
            # numpy strips trailing NULs from an S element: compare on the stripped key
            if i < len(col) and col[i] == k.rstrip(b"\0"):
                return b * self.batch + i
            return None
        # a numpy uint64 needle: a Python int would make numpy compare in float64
        p = self.np.uint64(int.from_bytes(k[:8], "big"))
        lo = int(self.prefix.searchsorted(p, "left"))
        hi = int(self.prefix.searchsorted(p, "right"))
        while lo < hi:  # rows sharing the 8-byte prefix: binary search on the full key
            mid = (lo + hi) // 2
            km = self._key(mid)
            if km == k:
                return mid
            if km < k:
                lo = mid + 1
            else:
                hi = mid
        return None

    def get(self, k: bytes) -> bytes | None:
        found, v = self.runs.get(k)
        if found:
            return v
        r = self._base_row(k)
        return None if r is None else self._value(r)

    def scan(self) -> tuple[int, int]:
        rows = total = 0
        prev = b""
        for b in range(self.nb):
            if self.mode == "pieces":
                kmv, offs, data, _ = self._views(self.reader.get_batch(b))  # bypasses the LRU
            else:
                kmv, offs, data, _ = self.batches[b]
            ol = offs.tolist()
            for r in range(len(ol) - 1):
                key = kmv[r * KEY_LEN : (r + 1) * KEY_LEN].tobytes()
                v = data[ol[r] : ol[r + 1]].tobytes()
                if key <= prev:
                    raise AssertionError("base file out of TxIn order")
                prev = key
                total += len(v) + len(key)
                rows += 1
        return rows, total

    def advise(self) -> None:
        if self.pymm is not None and self.advice is not None:
            self.pymm.madvise(self.advice)

    def flush(self, pending: dict[bytes, bytes | None], durable: bool = False) -> None:
        self.runs.write(pending, durable)

    def snapshot(self, dst: Path) -> None:
        """Hard-link base and runs (immutable files) into ``dst``; fsync the directory."""
        dst.mkdir(parents=True)
        for p in [self.dir / f"{self.name}.arrow", *(r[4] for r in self.runs.runs)]:
            os.link(p, dst / p.name)
        _sync_dir(dst)

    def compact(self) -> None:
        """Merge base and runs into a new base file in one pass, batch by batch."""
        np, pa = self.np, self.pa
        ch = self.runs.merged()
        ck = sorted(ch)
        tmp = self.dir / f"{self.name}.arrow.tmp"
        w = RechunkWriter(tmp, schema(), self.batch, drop_behind=True)
        firsts = [self._key(b * self.batch) for b in range(self.nb)]
        ci = 0
        for b in range(self.nb):
            hi_key = firsts[b + 1] if b + 1 < self.nb else None
            cj = len(ck) if hi_key is None else bisect.bisect_left(ck, hi_key, lo=ci)
            rb = self.reader.get_batch(b)
            if cj == ci:
                w.write(pa.Table.from_batches([rb]))
                continue
            keys = np.frombuffer(rb.column(0).buffers()[1], dtype=f"S{KEY_LEN}", count=rb.num_rows)
            mask = np.ones(rb.num_rows, dtype=bool)
            ins_k, ins_v = [], []
            for k in ck[ci:cj]:
                i = int(keys.searchsorted(k))
                if i < len(keys) and keys[i] == k.rstrip(b"\0"):
                    mask[i] = False  # replaced or deleted
                v = ch[k]
                if v is not None:
                    ins_k.append(k)
                    ins_v.append(v)
            t = pa.Table.from_batches([rb]).filter(pa.array(mask))
            if ins_k:
                karr = pa.FixedSizeBinaryArray.from_buffers(
                    pa.binary(KEY_LEN), len(ins_k), [None, pa.py_buffer(b"".join(ins_k))]
                )
                add = pa.Table.from_arrays(
                    [karr, pa.array(ins_v, type=pa.binary())], schema=schema()
                )
                t = pa.concat_tables([t, add])
                t = t.take(pa.compute.sort_indices(t, sort_keys=[("k", "ascending")]))
            w.write(t)
            ci = cj
        prefix = w.close()
        np.save(self.dir / f"{self.name}.prefix.npy", prefix)
        self.close()
        os.replace(tmp, self.dir / f"{self.name}.arrow")
        self.runs.clear()
        self._open()
        pa.default_memory_pool().release_unused()  # hand the merge's buffers back to the OS

    def close(self) -> None:
        import gc

        self.batches = []
        self.kcols = []
        self.reader = None
        if self.mode == "pieces":
            self.cache.clear()
        self.src.close()
        self.src = None
        gc.collect()
        if self.pymm is not None:
            try:
                self.pymm.close()
            except BufferError:
                pass  # still exported to pyarrow; unmapped when the last view goes
            self._fh.close()


class SqliteStore:
    def __init__(self, d: Path, cache_kib: int = SQLITE_CACHE_KIB):
        import sqlite3

        self.sqlite3 = sqlite3
        self.path = d / "utxo.sqlite"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute(f"PRAGMA cache_size=-{cache_kib}")
        self.db.execute("PRAGMA mmap_size=0")
        self.q = "SELECT v FROM utxo WHERE k=?"

    def files(self) -> list[Path]:
        return [self.path, Path(str(self.path) + "-wal")]

    def get(self, k: bytes) -> bytes | None:
        r = self.db.execute(self.q, (k,)).fetchone()
        return None if r is None else r[0]

    def scan(self) -> tuple[int, int]:
        rows = total = 0
        prev = b""
        for k, v in self.db.execute("SELECT k, v FROM utxo ORDER BY k"):
            if k <= prev:
                raise AssertionError("table out of TxIn order")
            prev = k
            total += len(v) + len(k)
            rows += 1
        return rows, total

    def advise(self) -> None:
        pass

    def flush(self, pending: dict[bytes, bytes | None], durable: bool = False) -> None:
        db = self.db
        # FULL: the WAL is fsynced at every commit (NORMAL: only at checkpoints)
        db.execute(f"PRAGMA synchronous={'FULL' if durable else 'NORMAL'}")
        db.execute("BEGIN")
        db.executemany(
            "DELETE FROM utxo WHERE k=?", ((k,) for k, v in pending.items() if v is None)
        )
        db.executemany(
            "INSERT OR REPLACE INTO utxo VALUES (?, ?)",
            ((k, v) for k, v in pending.items() if v is not None),
        )
        db.execute("COMMIT")

    def snapshot(self, dst: Path) -> None:
        """Online backup API into ``dst/utxo.sqlite`` (a full copy), fsynced."""
        dst.mkdir(parents=True)
        out = self.sqlite3.connect(dst / "utxo.sqlite")
        self.db.backup(out)  # one step, no sleeps between pages
        out.close()
        _sync(dst / "utxo.sqlite", drop=False)
        _sync_dir(dst)

    def compact(self) -> None:
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def close(self) -> None:
        self.db.close()


def open_store(candidate: str, d: Path):
    if candidate == "sqlite":
        return SqliteStore(d)
    if candidate == "sqlite_cache64":
        return SqliteStore(d, 65_536)
    if candidate == "arrow_mmap":
        return ArrowStore(d, "mmap")
    if candidate == "arrow_pieces_lru":
        return ArrowStore(d, "pieces")
    advice = {
        "arrow_mmap_dontneed": "MADV_DONTNEED",
        "arrow_mmap_sparse": "MADV_DONTNEED",
        "arrow_mmap_pageout": "MADV_PAGEOUT",
    }[candidate]
    # CPython's mmap module has no MADV_PAGEOUT constant; Linux's value is 21
    # (include/uapi/asm-generic/mman-common.h, since 5.4); madvise() passes any int through
    value = getattr(
        mmap, advice, 21 if advice == "MADV_PAGEOUT" and sys.platform == "linux" else None
    )
    if value is None:
        raise SystemExit(f"{advice} not available here")
    return ArrowStore(d, "pymmap", value, sparse=candidate == "arrow_mmap_sparse")


def store_files(candidate: str) -> list[str]:
    if candidate.startswith("sqlite"):
        return ["utxo.sqlite"]
    if candidate == "arrow_pieces_lru":
        return ["pieces.arrow", "pieces.prefix.npy"]
    return ["base.arrow", "base.prefix.npy"]


# -- measurement (container) ---------------------------------------------------------


def _pct(xs: list[int], p: float) -> float:
    return round(xs[min(len(xs) - 1, int(len(xs) * p))] / 1000, 2)


def _more_spend_keys(data: Path, n: int, have: set[bytes]) -> list[bytes]:
    """More distinct existing keys to spend (rate-multiplied runs), read from the base
    file in the data directory (not the store's working copy), then dropped from the
    page cache so the store under test starts as cold as before.
    """
    import numpy as np
    import pyarrow as pa

    path = data / "base.arrow"
    total = len(np.load(data / "base.prefix.npy", mmap_mode="r"))
    rng = random.Random(SEED + 13)
    out: list[bytes] = []
    with pa.memory_map(str(path), "r") as src:
        rd = pa.ipc.open_file(src)
        cols: dict[int, memoryview] = {}
        for row in rng.sample(range(total), min(total, n + len(have) + 1000)):
            b, r = divmod(row, BIG_BATCH)
            if b not in cols:
                cols[b] = memoryview(rd.get_batch(b).column(0).buffers()[1])
            k = cols[b][r * KEY_LEN : (r + 1) * KEY_LEN].tobytes()
            if k not in have:
                out.append(k)
                if len(out) == n:
                    break
        cols.clear()
    drop_cache(path)
    return out


def lookups(store, keys: list[bytes]) -> dict:
    ts = []
    found = 0
    pc = time.perf_counter_ns
    for k in keys:
        t0 = pc()
        v = store.get(k)
        ts.append(pc() - t0)
        found += v is not None
    ts.sort()
    return {
        "n": len(keys),
        "found": found,
        "p50_us": _pct(ts, 0.5),
        "p99_us": _pct(ts, 0.99),
        "mean_us": round(sum(ts) / len(ts) / 1000, 2),
    }


def apply_blocks(store, rates, spend: list[bytes], values: list[bytes]) -> dict:
    """Apply ``APPLY_BLOCKS`` blocks with the last k diffs in RAM and batched flushes."""
    rng = random.Random(SEED + 7)
    window: collections.deque = collections.deque()
    overlay: dict[bytes, bytes | None] = {}
    pending: dict[bytes, bytes | None] = {}
    pending_blocks = 0
    f_ins: list[bytes] = []
    f_dels: list[bytes] = []
    sp = iter(spend)
    per_block, flush_ms, flush_rows = [], [], []
    pre_flush_file: list[float] = []  # RssFile just before each flush (and its advice)
    missing = 0
    pc = time.perf_counter_ns
    rss0 = proc_status().get("RssAnon", 0.0)
    rss_window = None
    for b in range(APPLY_BLOCKS):
        n_in, n_out = rates[b % len(rates)]
        t0 = pc()
        ins: dict[bytes, bytes] = {}
        dels: list[bytes] = []
        for _ in range(n_in):
            k = next(sp)
            v = overlay[k] if k in overlay else store.get(k)
            missing += v is None
            dels.append(k)
            overlay[k] = None
        txid = rng.randbytes(32)
        for j in range(n_out):
            k = txid + j.to_bytes(2, "big")
            v = values[rng.randrange(len(values))]
            ins[k] = v
            overlay[k] = v
        window.append((ins, dels))
        if len(window) > K:  # older than k: can no longer roll back
            oins, odels = window.popleft()
            for k, v in oins.items():
                pending[k] = v
            for k in odels:
                if pending.get(k, 0) is not None and k in pending:
                    del pending[k]  # created and spent within the batch: never stored
                else:
                    pending[k] = None
            f_ins.extend(oins)
            f_dels.extend(odels)
            pending_blocks += 1
        per_block.append(pc() - t0)
        if b + 1 == K:
            rss_window = proc_status().get("RssAnon", 0.0)
        if pending_blocks == FLUSH_EVERY:
            pre_flush_file.append(proc_status().get("RssFile", 0.0))
            t0 = pc()
            store.flush(pending)
            store.advise()
            flush_ms.append((pc() - t0) / 1e6)
            flush_rows.append(len(pending))
            # now in the store: drop from the overlay, except a stored output that a block
            # still inside the k window has spent (its tombstone must stay)
            for k in f_ins:
                if overlay.get(k) is not None or k not in pending:
                    overlay.pop(k, None)
            for k in f_dels:
                overlay.pop(k, None)
            pending = {}
            pending_blocks = 0
            f_ins, f_dels = [], []
    per_block.sort()
    return {
        "blocks": APPLY_BLOCKS,
        "deletes_per_block_mean": round(statistics.fmean(r[0] for r in rates[:APPLY_BLOCKS]), 2),
        "inserts_per_block_mean": round(statistics.fmean(r[1] for r in rates[:APPLY_BLOCKS]), 2),
        "spent_keys_not_found": missing,
        "spent_keys": sum(r[0] for r in rates[:APPLY_BLOCKS]),
        "spent_keys_flushed": sum(r[0] for r in rates[: APPLY_BLOCKS - K]),
        "apply_us_per_block_p50": _pct(per_block, 0.5),
        "apply_us_per_block_p99": _pct(per_block, 0.99),
        "apply_us_per_block_mean": round(sum(per_block) / len(per_block) / 1000, 2),
        "flushes": len(flush_ms),
        "flush_rows_mean": round(statistics.fmean(flush_rows), 1) if flush_rows else 0,
        "flush_ms_p50": round(statistics.median(flush_ms), 2) if flush_ms else 0,
        "flush_ms_max": round(max(flush_ms), 2) if flush_ms else 0,
        "k_window_entries": sum(len(i) + len(d) for i, d in window),
        "rss_file_before_flush_max_mb": max(pre_flush_file) if pre_flush_file else None,
        "k_window_rss_anon_mb": round((rss_window or rss0) - rss0, 1),
    }


def durability(store, spend: list[bytes], values: list[bytes], snap: Path) -> dict:
    """Durable flushes of the measured mean size, then a snapshot of the tables."""
    rng = random.Random(SEED + 11)
    sp = iter(spend)
    ms = []
    for _ in range(N_DURABLE_FLUSHES):
        pending: dict[bytes, bytes | None] = {next(sp): None for _ in range(250)}
        txid = rng.randbytes(32)
        for j in range(250):
            pending[txid + j.to_bytes(2, "big")] = values[rng.randrange(len(values))]
        t0 = time.perf_counter_ns()
        store.flush(pending, durable=True)
        store.advise()
        ms.append((time.perf_counter_ns() - t0) / 1e6)
    out: dict[str, Any] = {
        "durable_flush_rows": 500,
        "durable_flush_ms_p50": round(statistics.median(ms), 2),
        "durable_flush_ms_max": round(max(ms), 2),
    }
    with PeakProc() as pk:
        t0 = time.perf_counter()
        store.snapshot(snap)
        out["snapshot_s"] = round(time.perf_counter() - t0, 2)
    out["snapshot_peak"] = pk.peak
    out["snapshot_new_disk_mb"] = round(
        sum(p.stat().st_size for p in snap.rglob("*") if p.is_file() and p.stat().st_nlink == 1)
        / 2**20,
        1,
    )
    store.advise()
    return out


HOG = r"""
import sys, time
CG = '/sys/fs/cgroup/'
mx = int(open(CG + 'memory.max').read())
margin = int(sys.argv[1]) << 20
def anon():
    for line in open(CG + 'memory.stat'):
        k, v = line.split()
        if k == 'anon':
            return int(v)
# the target is fixed once, from the idle store's anonymous memory: memory.stat is
# flushed lazily, so re-reading it while allocating overshoots and gets this process
# OOM-killed (which would silently end the pressure)
step = 64 << 20
n = max(0, (mx - margin - anon()) // step)
chunks = []
for _ in range(n):
    b = bytearray(step)
    for i in range(0, step, 4096):
        b[i] = 1
    chunks.append(b)
print('ready', n * 64, flush=True)
time.sleep(3600)
"""


def pressure(store, keys: list[bytes], files: list[Path], hs: Path | None) -> dict:
    """Ask the host to lower the cgroup limit, then fill it with anonymous memory."""
    out: dict[str, Any] = {}
    # map (or read) the whole store again, with no advice afterwards: the pressure test
    # is about pages the kernel has to take back, so they must be there first
    store.scan()
    out["rescanned"] = sample("pressure: store re-scanned, no advice", files)
    if hs is not None:
        (hs.with_suffix(".ready")).write_text("1")
        go = hs.with_suffix(".go")
        t0 = time.time()
        while not go.exists():
            if time.time() - t0 > 600:
                out["error"] = "host never lowered the limit"
                return out
            time.sleep(0.2)
    out["limit_mb"] = cgroup_memory().get("max")
    ev0 = memory_events()
    out["before"] = sample("pressure: limit lowered", files)
    # 192 MB stay free of the hog: kernel memory, the interpreter's own mapped libraries
    # and the store's file pages; a 2 GB store must fit its working set in what is left
    hog = subprocess.Popen(
        [sys.executable, "-c", HOG, str(PRESSURE_MARGIN_MB)], stdout=subprocess.PIPE, text=True
    )
    line = hog.stdout.readline().split()
    out["hog_mb"] = int(line[1]) if len(line) == 2 else None
    out["under"] = sample("pressure: hog resident", files)
    out["lookups"] = lookups(store, keys)
    out["after_lookups"] = sample("pressure: after lookups", files)
    hog.kill()
    hog.wait()
    out["hog_exit"] = hog.returncode
    ev1 = memory_events()
    out["events"] = {k: ev1.get(k, 0) - ev0.get(k, 0) for k in ev1}
    # the phase only counts if the hog stayed resident for the lookups
    out["valid"] = int(out["hog_mb"] is not None and out["events"].get("oom_kill", 0) == 0)
    return out


def measure(a) -> dict:
    data = Path(a.data)
    work = Path(a.work)
    work.mkdir(parents=True, exist_ok=True)
    res: dict[str, Any] = {
        "candidate": a.candidate,
        "scale": a.scale,
        "case": a.case,
        "run": a.run,
        "machine": machine(),  # interpreter only, no hardware
    }
    sw0 = swap_activity()
    samples = [sample("container start")]
    files = []
    for f in store_files(a.candidate):
        cold_copy(data / f, work / f)
        drop_cache(data / f)
        files.append(work / f)
    store_paths = [p for p in files if p.suffix != ".npy"]
    samples.append(sample("fresh copy, page cache dropped", store_paths))
    if a.case == "warm":
        for p in store_paths:
            read_through(p)
        samples.append(sample("file read once (warm)", store_paths))
    raw = (data / "lookup_keys.bin").read_bytes()
    keys = [raw[i : i + KEY_LEN] for i in range(0, len(raw), KEY_LEN)]
    raw = (data / "spend_keys.bin").read_bytes()
    spend = [raw[i : i + KEY_LEN] for i in range(0, len(raw), KEY_LEN)]
    raw = (data / "values.bin").read_bytes()
    values, i = [], 0
    while i < len(raw):
        n = int.from_bytes(raw[i : i + 4], "little")
        values.append(raw[i + 4 : i + 4 + n])
        i += 4 + n
    del raw
    rates = [
        (r[0] * a.rate_mult, r[1] * a.rate_mult)
        for r in json.loads(Path(a.rates).read_text())["rates"][-APPLY_BLOCKS:]
    ]
    res["rate_mult"] = a.rate_mult
    need = sum(r[0] for r in rates) + N_DURABLE_FLUSHES * 250
    if len(spend) < need:
        spend += _more_spend_keys(data, need - len(spend), set(spend))
    # every candidate loads the same libraries first (the node imports them anyway), so
    # the deltas from this sample on are the store's own
    import sqlite3  # noqa: F401

    import numpy  # noqa: F401
    import pyarrow  # noqa: F401
    import pyarrow.compute  # noqa: F401
    import pyarrow.ipc  # noqa: F401

    samples.append(sample("op inputs loaded", store_paths))

    t0 = time.perf_counter()
    store = open_store(a.candidate, work)
    res["open_s"] = round(time.perf_counter() - t0, 3)
    samples.append(sample("idle after open", store_paths))

    res["lookups"] = lookups(store, keys[:N_LOOKUPS])
    if a.candidate == "arrow_pieces_lru":
        import pyarrow as pa

        res["lookups"]["lru_misses"] = store.misses
        # what the LRU holds vs what pyarrow's pool has allocated (the bound is the former)
        res["lookups"]["lru_mb"] = round(store.cache_bytes / 2**20, 1)
        res["lookups"]["arrow_pool_mb"] = round(pa.total_allocated_bytes() / 2**20, 1)
    samples.append(sample("after 100k lookups", store_paths))

    with PeakProc() as pk:
        t0 = time.perf_counter()
        rows, total = store.scan()
        res["scan_s"] = round(time.perf_counter() - t0, 2)
    res["scan_rows"] = rows
    res["scan_peak"] = pk.peak
    samples.append(sample("after full scan", store_paths))
    if a.candidate in ("arrow_mmap_dontneed", "arrow_mmap_pageout", "arrow_mmap_sparse"):
        t0 = time.perf_counter()
        store.advise()
        res["madvise_ms"] = round((time.perf_counter() - t0) * 1000, 2)
        samples.append(sample("after scan + madvise", store_paths))

    res["apply"] = apply_blocks(store, rates, spend, values)
    samples.append(sample("after 3160 blocks (10 flushes)", store_paths))
    with PeakProc() as pk:
        t0 = time.perf_counter()
        store.compact()
        res["compact_s"] = round(time.perf_counter() - t0, 2)
    res["compact_peak"] = pk.peak
    store.advise()
    samples.append(sample("after compaction", store_paths + [work / "utxo.sqlite-wal"]))
    res["disk_mb_after"] = round(
        sum(p.stat().st_size for p in work.rglob("*") if p.is_file()) / 2**20, 1
    )
    spent = set(spend[: res["apply"]["spent_keys_flushed"]])  # the rest is in the k window
    h = hashlib.sha256()
    for k in keys[:1000]:
        h.update(store.get(k) or b"-")
    res["check_lookups"] = {
        "found": lookups(store, keys[:1000])["found"],
        "expected": sum(k not in spent for k in keys[:1000]),
        "values_digest": h.hexdigest()[:16],  # equal across candidates of one scale
    }
    # the last spend keys: the apply phase takes its spends from the front
    durable_spend = spend[-N_DURABLE_FLUSHES * 250 :]
    res["durability"] = durability(store, durable_spend, values, work / "snapshot")
    samples.append(sample("after durable flushes + snapshot", store_paths))
    if not a.no_pressure:
        hs = Path(a.handshake) if a.handshake else None
        res["pressure"] = pressure(store, keys[N_LOOKUPS:], store_paths, hs)
    store.close()
    shutil.rmtree(work, ignore_errors=True)
    sw1 = swap_activity()
    res["swap_pages_delta"] = {k: sw1.get(k, 0) - sw0.get(k, 0) for k in sw1}
    res["samples"] = samples
    res["events"] = memory_events()
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("rates")
    r.add_argument("--db")
    r.add_argument("--blocks", type=int, default=50_000)
    r.add_argument("--out", required=True)
    b = sub.add_parser("build")
    b.add_argument("--tables", required=True)
    b.add_argument("--scale", type=int, required=True)
    b.add_argument("--data", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--limit", type=int, default=0, help="first N entries only (smoke test)")
    m = sub.add_parser("measure")
    m.add_argument("--candidate", choices=CANDIDATES, required=True)
    m.add_argument("--scale", type=int, required=True)
    m.add_argument("--case", choices=("warm", "cold"), required=True)
    m.add_argument("--run", type=int, default=1)
    m.add_argument("--data", required=True)
    m.add_argument("--work", required=True)
    m.add_argument("--rates", required=True)
    m.add_argument("--out", required=True)
    m.add_argument("--handshake")
    m.add_argument("--no-pressure", action="store_true")
    m.add_argument(
        "--rate-mult",
        type=int,
        default=1,
        help="multiply every block's deletes and inserts (synthetic stress; default: real)",
    )
    a = ap.parse_args()
    if a.cmd == "rates":
        rates = block_rates(a.db, a.blocks)
        d = [x[0] for x in rates]
        i = [x[1] for x in rates]
        summary = {
            "blocks": len(rates),
            "deletes_mean": round(statistics.fmean(d), 2),
            "inserts_mean": round(statistics.fmean(i), 2),
            "deletes_max": max(d),
            "inserts_max": max(i),
        }
        Path(a.out).write_text(json.dumps({"summary": summary, "rates": rates}))
        print(summary)
    elif a.cmd == "build":
        res = build(Path(a.tables), a.scale, Path(a.data), a.limit)
        Path(a.out).write_text(json.dumps(res))
        print(json.dumps(res))
    else:
        res = measure(a)
        Path(a.out).write_text(json.dumps(res))
        print(json.dumps({k: v for k, v in res.items() if k != "samples"}))


if __name__ == "__main__":
    main()
