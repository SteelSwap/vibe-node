"""The sqlite UTxO backend (M7.6.3a) at mainnet block sizes: commit latency, reads, memory.

Reported, not gated (the commit-latency gate at mainnet rates is VNODE-597's, after
VNODE-597 adds the account maps' pre-images to the same commit). Every phase
runs in a fresh interpreter on a copy of one store built once:

* ``build``: a store of ``N`` UTxO entries (34-byte TxIn keys, 40-120-byte
  values, mean 80, as MemPack TxOuts are) written by
  ``create_and_populate_from_genesis`` in one transaction;
* ``commit``: 200 commits, each a mainnet-sized block's overlay (300 inputs
  spent, 600 outputs created), on the store's ``synchronous=FULL`` WAL, the
  compactor's way (pin the base, then commit); ``preimage`` is the backend
  as built (the old rows ``SELECT``-ed and captured on every commit),
  ``nopreimage`` the same commit with the ``SELECT`` and the capture removed
  (spent keys deleted, created keys inserted, as a writer that keeps no
  pre-images would); per-commit p50/p99/mean and the fsync floor;
* ``reads``: ``get_many`` of a block's 300 inputs and of one key, and a
  ``range_after`` of 1,000 rows, warm, unpinned and through a pin holding
  one commit's pre-images;
* ``memory``: the process footprint (macOS ``phys_footprint``, Linux
  ``VmRSS``, ``RssAnon``/``RssFile`` and the cgroup's ``memory.current``
  where present) and ``tracemalloc``'s live Python bytes, for ``store`` (the
  backend open on the ``N``-entry store, its caches warmed by reads),
  ``overlays`` (the same plus k = 432 block overlays of 900 entries held as
  diff dicts, the LedgerSeq's states above the anchor), ``pins`` (the store
  after 432 commits whose bases all stay pinned, so the registry holds 432
  commits' pre-images: an LSQ client that never releases) and ``dict`` (the
  in-memory backend's shape for comparison: one base dict of ``N`` entries
  plus the 432 diffs).

Run directly for the numbers in docs/development/data-architecture.md::

    .venv/bin/python tests/benchmark/test_bench_sqlite_utxo_backend.py [N]

The pytest entry point runs a reduced size.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import gc
import json
import os
import random
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any

from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
from vibe.cardano.storage.ledger_db.api import StateRef
from vibe.cardano.storage.ledger_db.v2.backend import GenLabel
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import SqliteTableBackend

K = 432
SPEND, CREATE = 300, 600
COMMITS = 200


def footprint() -> int:
    """Process footprint in bytes: macOS ``phys_footprint``, Linux ``VmRSS``."""
    if sys.platform == "darwin":
        libc = ctypes.CDLL(ctypes.util.find_library("c"))
        buf = ctypes.create_string_buffer(512)
        if libc.proc_pid_rusage(os.getpid(), 2, buf) != 0:
            raise OSError("proc_pid_rusage failed")
        return struct.unpack_from("<8Q", buf.raw, 16)[7]
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    raise OSError("no VmRSS")


def linux_split() -> dict[str, float]:
    """``RssAnon``/``RssFile`` and the cgroup's ``memory.current`` in MiB (Linux only)."""
    out: dict[str, float] = {}
    if not sys.platform.startswith("linux"):
        return out
    with open("/proc/self/status") as f:
        for line in f:
            k, _, rest = line.partition(":")
            if k in ("RssAnon", "RssFile"):
                out[k] = round(int(rest.split()[0]) / 1024, 1)
    try:
        out["cgroup.current"] = round(
            int(Path("/sys/fs/cgroup/memory.current").read_text()) / 2**20, 1
        )
    except OSError:
        pass
    return out


def _mib(b: float) -> float:
    return round(b / 2**20, 1)


def _txin(i: int) -> bytes:
    return i.to_bytes(32, "big") + (i % 3).to_bytes(2, "big")


def _value(rng: random.Random) -> bytes:
    return rng.randbytes(rng.randrange(40, 121))


def _pct(xs: list[float], p: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(p * len(s)))]


def _ms(xs: list[float]) -> dict[str, float]:
    return {
        "p50_ms": round(_pct(xs, 0.50) * 1e3, 2),
        "p99_ms": round(_pct(xs, 0.99) * 1e3, 2),
        "mean_ms": round(statistics.fmean(xs) * 1e3, 2),
    }


def _open(d: Path, **kw: Any) -> tuple[StateStore, SqliteTableBackend]:
    store = StateStore.open(d)
    return store, SqliteTableBackend(store, **kw)


def _copy(work: Path, name: str) -> Path:
    d = work / name
    if d.exists():
        shutil.rmtree(d)
    d.mkdir()
    shutil.copyfile(work / "built" / FILE_NAME, d / FILE_NAME)
    return d


class _NoPreImageBackend(SqliteTableBackend):
    """The commit without the old-row ``SELECT`` and the capture: spent keys deleted, new keys inserted."""

    def _write_table(self, db, table, changes, rows, capture_gen):  # type: ignore[no-untyped-def]
        spec = self._spec(table)
        dels = [(k,) for k, v in changes.items() if v is None]
        ins = [(k, v) for k, v in changes.items() if v is not None]
        db.executemany(f"DELETE FROM {spec.sql} WHERE {spec.key} = ?", dels)
        db.executemany(f"INSERT INTO {spec.sql} VALUES (?, ?)", ins)
        rows[table] += len(ins) - len(dels)


def phase_build(work: Path, n: int) -> dict[str, object]:
    rng = random.Random(1)
    d = work / "built"
    d.mkdir(parents=True, exist_ok=True)
    store, be = _open(d)
    entries = (("utxo", _txin(i), _value(rng)) for i in range(n))
    t0 = time.perf_counter()
    be.create_and_populate_from_genesis(None, entries, GenLabel(0, b"\x00" * 32, 0))
    took = time.perf_counter() - t0
    store.checkpoint()
    be.close()
    store.close()
    return {
        "phase": "build",
        "entries": n,
        "s": round(took, 1),
        "disk_mib": _mib((d / FILE_NAME).stat().st_size),
    }


def phase_commit(work: Path, n: int, variant: str) -> dict[str, object]:
    d = _copy(work, f"commit-{variant}")
    cls = SqliteTableBackend if variant == "preimage" else _NoPreImageBackend
    store = StateStore.open(d)
    be = cls(store)
    base = be.committed()
    assert base is not None
    rng = random.Random(7)
    live = list(range(n))
    nxt = n
    times: list[float] = []
    for g in range(1, COMMITS + 1):
        ch: dict[bytes, bytes | None] = {}
        for _ in range(SPEND):
            j = rng.randrange(len(live))
            ch[_txin(live[j])] = None
            live[j] = live[-1]
            live.pop()
        for _ in range(CREATE):
            ch[_txin(nxt)] = _value(rng)
            live.append(nxt)
            nxt += 1
        overlay = [("utxo", k, v) for k, v in sorted(ch.items())]
        label = GenLabel(g, g.to_bytes(32, "big"), g)
        t0 = time.perf_counter()
        pin = be.pin(base)  # the compactor pins the base it folds onto (§3.5)
        base = be.commit(base, StateRef(None, None), overlay, label)
        pin.close()
        times.append(time.perf_counter() - t0)
    assert base.rows["utxo"] == n + COMMITS * (CREATE - SPEND)
    # the fsync floor: an empty commit (BEGIN IMMEDIATE, the label, COMMIT)
    empty: list[float] = []
    for g in range(COMMITS + 1, COMMITS + 51):
        t0 = time.perf_counter()
        base = be.commit(base, StateRef(None, None), [], GenLabel(g, b"", g))
        empty.append(time.perf_counter() - t0)
    be.close()
    store.close()
    return {
        "phase": f"commit_{variant}",
        "commits": COMMITS,
        "rows_per_commit": SPEND + CREATE,
        **_ms(times),
        "empty_commit": _ms(empty),
        "wal_mib": _mib((d / f"{FILE_NAME}-wal").stat().st_size)
        if (d / f"{FILE_NAME}-wal").exists()
        else 0.0,
    }


def _timed(fn: Any, reps: int) -> list[float]:
    out = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        out.append(time.perf_counter() - t0)
    return out


def phase_reads(work: Path, n: int) -> dict[str, object]:
    d = _copy(work, "reads")
    store, be = _open(d)
    base = be.committed()
    assert base is not None
    rng = random.Random(3)
    blocks = [[_txin(rng.randrange(n)) for _ in range(SPEND)] for _ in range(200)]
    ones = [[_txin(rng.randrange(n))] for _ in range(2000)]
    starts = [_txin(rng.randrange(n)) for _ in range(100)]
    for ks in blocks:  # warm the pages these reads touch
        base.get_many("utxo", ks)
    it = iter(blocks)
    get300 = _timed(lambda: base.get_many("utxo", next(it)), len(blocks))
    it1 = iter(ones)
    get1 = _timed(lambda: base.get_many("utxo", next(it1)), len(ones))
    its = iter(starts)
    rng1k = _timed(lambda: base.range_after("utxo", next(its), 1000), len(starts))
    # a pinned base after one more commit: reads apply that commit's pre-images
    pin = be.pin(base)
    overlay = sorted(
        {("utxo", k, None) for k in blocks[0]}
        | {("utxo", _txin(n + i), b"new") for i in range(CREATE)}
    )
    be.commit(base, StateRef(None, None), overlay, GenLabel(1, b"", 1))
    it = iter(blocks)
    pinned300 = _timed(lambda: pin.get_many("utxo", next(it)), len(blocks))
    its = iter(starts)
    pinned1k = _timed(lambda: pin.range_after("utxo", next(its), 1000), len(starts))
    pin.close()
    be.close()
    store.close()
    per_key = sorted(t / SPEND for t in get300)
    return {
        "phase": "reads",
        "get_many_300": _ms(get300),
        "get_many_300_per_key_us": round(statistics.median(per_key) * 1e6, 2),
        "get_many_1_us": {
            "p50": round(_pct(get1, 0.50) * 1e6, 1),
            "p99": round(_pct(get1, 0.99) * 1e6, 1),
            "mean": round(statistics.fmean(get1) * 1e6, 1),
        },
        "range_after_1000": _ms(rng1k),
        "pinned_get_many_300": _ms(pinned300),
        "pinned_range_after_1000": _ms(pinned1k),
    }


def _overlays(rng: random.Random, n: int) -> list[dict[bytes, bytes | None]]:
    out = []
    nxt = n
    for _ in range(K):
        d: dict[bytes, bytes | None] = {_txin(rng.randrange(n)): None for _ in range(SPEND)}
        for _ in range(CREATE):
            d[_txin(nxt)] = _value(rng)
            nxt += 1
        out.append(d)
    return out


def phase_memory(work: Path, n: int, mode: str) -> dict[str, object]:
    gc.collect()
    f0 = footprint()
    tracemalloc.start()
    held: list[Any] = []
    rng = random.Random(5)
    if mode == "dict":
        r2 = random.Random(1)
        held.append({_txin(i): _value(r2) for i in range(n)})
        held.append(_overlays(rng, n))
    else:
        d = _copy(work, f"memory-{mode}")
        store, be = _open(d)
        base = be.committed()
        assert base is not None
        held += [store, be]
        for _ in range(200):  # warm the caches with a block's worth of reads each
            base.get_many("utxo", [_txin(rng.randrange(n)) for _ in range(SPEND)])
        if mode == "overlays":
            held.append(_overlays(rng, n))
        elif mode == "pins":
            nxt = n
            for g in range(1, K + 1):
                pin = be.pin(base)
                ch: dict[bytes, bytes | None] = {
                    _txin(rng.randrange(n)): None for _ in range(SPEND)
                }
                for _ in range(CREATE):
                    ch[_txin(nxt)] = _value(rng)
                    nxt += 1
                base = be.commit(
                    base,
                    StateRef(None, None),
                    sorted(("utxo", k, v) for k, v in ch.items()),
                    GenLabel(g, b"", g),
                )
                held.append(pin)  # never released: every superseded base stays pinned
            held.append(("retained", be.retained_preimages))
    gc.collect()
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    row: dict[str, object] = {
        "phase": f"memory_{mode}",
        "footprint_growth_mib": _mib(footprint() - f0),
        "tracemalloc_live_mib": _mib(cur),
        "tracemalloc_peak_mib": _mib(peak),
        **linux_split(),
    }
    if mode == "pins":
        row["preimage_rows"] = held[-1][1]
    return row


def _child(*args: str) -> dict[str, object]:
    res = subprocess.run(
        [sys.executable, __file__, "--one", *args], check=True, capture_output=True, text=True
    )
    return json.loads(res.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def run(n: int, work: Path) -> list[dict[str, object]]:
    rows = [_child("build", str(work), str(n))]
    for variant in ("preimage", "nopreimage"):
        rows.append(_child("commit", str(work), str(n), variant))
    rows.append(_child("reads", str(work), str(n)))
    for mode in ("store", "overlays", "pins", "dict"):
        rows.append(_child("memory", str(work), str(n), mode))
    return rows


def test_sqlite_utxo_backend_bench_small(tmp_path: Path) -> None:
    rows = {r["phase"]: r for r in run(20_000, tmp_path)}
    assert rows["commit_preimage"]["commits"] == COMMITS
    assert rows["memory_pins"]["preimage_rows"] > 0


def _main(argv: list[str]) -> None:
    phase, work, n = argv[0], Path(argv[1]), int(argv[2])
    if phase == "build":
        row = phase_build(work, n)
    elif phase == "commit":
        row = phase_commit(work, n, argv[3])
    elif phase == "reads":
        row = phase_reads(work, n)
    elif phase == "memory":
        row = phase_memory(work, n, argv[3])
    else:
        raise SystemExit(f"unknown phase {phase}")
    print(json.dumps(row))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--one":
        _main(sys.argv[2:])
    else:
        size = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000
        with tempfile.TemporaryDirectory() as td:
            for r in run(size, Path(td)):
                print(json.dumps(r))
