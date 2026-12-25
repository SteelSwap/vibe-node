"""M7.4.4c memory/crash review (VNODE-596): an independent probe of the epoch boundary.

Benchmark only (not in CI). It re-measures what ``tests/benchmark/test_bench_stake_snapshots.py``
reports, with its own clock and its own memory probe, in a Linux container with a 6 GB
cgroup limit and no swap:

* a sampler thread reads cgroup v2 ``memory.current`` and ``memory.stat`` (``anon``,
  ``file``, ``file_dirty``, ``file_writeback``, ``active_file``, ``inactive_file``),
  ``/proc/self/status`` (``RssAnon``, ``RssFile``, ``VmSwap``) and the WAL's size every
  5 ms; ``memory.peak`` (the container's lifetime peak; the 6.10 kernel cannot reset it)
  is read before and after each boundary, so a boundary that sets a new peak shows it;
* the epoch boundary is what EPOCH does with the store (``rotate_snapshots`` +
  ``calculatePoolDistr`` + ``freeze_drep_pulser_inputs`` inside one ``bulk_section``),
  then the flush that records the new groups and retires the old ones;
* ``idle`` reopens the warm run's store in a fresh container from a fresh copy of the
  database file (``cold``: the copy's pages dropped by the container that made it;
  ``warm``: left cached, charged to that container) and reattaches the anchor's
  snapshots, and reports ``memory.current`` with nothing dropped by the probe;
* after each boundary and its flush, the next 100 blocks (the start of the next epoch;
  no flush falls in them) are timed and sampled: ``memory.current`` and the store
  file's resident pages after every 10 blocks, the store's point reads counted, and
  the bytes the process read from storage (``/proc/self/io`` ``read_bytes``: page-cache
  misses, read-ahead included);
* the sizes of the last boundary's tables (``dbstat``: rows and bytes of the mark's
  ``active`` and of each DRep pulser table) and of the store file.

``--variant NAME:TREE:RELEASE[:IDLE]`` (repeatable) runs several source trees (for
example a ``git archive`` of the commit before a change, with this probe copied in)
and the store's ``release_bulk_pages`` switch side by side, interleaved per account
count and case, so that a busy machine slows every variant alike.

The workload (the synthetic accounts, instant stake, 3,000 pools and 1,000 DReps, and the
blocks between boundaries) is the stake-snapshot benchmark's. The generator holds the
whole synthetic state in RAM (6 GB at 5.2 M accounts), so it runs outside the limit
(``--components``: a directory of ``s<N>/components.cbor`` written by
``test_bench_stake_snapshots.py --one gen``); it is a test harness, not the node.

One command (Docker required)::

    python benchmarks/state_store/linux/boundary_probe.py run --out SCRATCH --components DIR

Results: ``benchmarks/state_store/results/linux_boundary_probe.json`` (interpreter and
SQLite versions only; no hardware). Containers, the volume and the image are removed.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import shutil
import statistics
import subprocess
import sys
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
RESULTS = HERE.parent / "results"
LIMIT = "6g"
CG = Path("/sys/fs/cgroup")
STAT_KEYS = ("anon", "file", "file_dirty", "file_writeback", "active_file", "inactive_file")
PROC_KEYS = ("RssAnon", "RssFile", "VmSwap")
MIB = 1 << 20


# -- the probe (inside the container) ---------------------------------------------------------


def _cg_int(name: str) -> int | None:
    try:
        return int((CG / name).read_text())
    except OSError, ValueError:
        return None


def snap(wal: Path | None = None) -> dict[str, float]:
    """One reading, MiB."""
    out: dict[str, float] = {}
    cur = _cg_int("memory.current")
    if cur is not None:
        out["memory.current"] = round(cur / MIB, 1)
    try:
        with open(CG / "memory.stat") as f:
            for line in f:
                k, _, v = line.partition(" ")
                if k in STAT_KEYS:
                    out[k] = round(int(v) / MIB, 1)
    except OSError:
        pass
    with open("/proc/self/status") as f:
        for line in f:
            k, _, v = line.partition(":")
            if k in PROC_KEYS:
                out[k] = round(int(v.split()[0]) / 1024, 1)
    if wal is not None:
        try:
            out["wal"] = round(wal.stat().st_size / MIB, 1)
        except OSError:
            out["wal"] = 0.0
    return out


class Sampler:
    """The highest value of every reading while the block runs, every 5 ms."""

    def __init__(self, wal: Path) -> None:
        self.wal = wal
        self.peak: dict[str, float] = {}
        self.n = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _take(self) -> None:
        for k, v in snap(self.wal).items():
            if v > self.peak.get(k, -1.0):
                self.peak[k] = v
        self.n += 1

    def _run(self) -> None:
        while not self._stop.wait(0.005):
            self._take()

    def __enter__(self) -> Sampler:
        self._take()
        self._t.start()
        return self

    def __exit__(self, *_a: object) -> None:
        self._stop.set()
        self._t.join()
        self._take()


def _peak() -> float | None:
    v = _cg_int("memory.peak")
    return None if v is None else round(v / MIB, 1)


def _resident_mib(path: Path) -> float | None:
    sys.path.insert(0, str(REPO / "tests/benchmark"))
    from test_bench_state_store import page_cache_mib  # type: ignore[import-not-found]

    return page_cache_mib(path)


def _drop(path: Path) -> None:
    if not path.exists():
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


POST_BLOCKS = 100  # blocks measured after each boundary


def _read_bytes() -> int:
    with open("/proc/self/io") as f:
        for line in f:
            k, _, v = line.partition(":")
            if k == "read_bytes":
                return int(v)
    return 0


def _count_point_reads() -> dict[str, int]:
    """Count the store's point reads (the anchor lookups a block's rules make)."""
    from vibe.cardano.ledger.state_store import store as st

    n = {"reads": 0}
    for name in ("read_value", "has_key", "has_member", "existing_keys", "existing_members"):
        f = getattr(st.StateStore, name)

        def counted(self: Any, *a: Any, _f: Any = f, **k: Any) -> Any:
            n["reads"] += 1
            return _f(self, *a, **k)

        setattr(st.StateStore, name, counted)
    return n


def _table_sizes(store: Any, tables: dict[str, str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for label, t in tables.items():
        try:
            pages = store._db.execute(
                "SELECT sum(pgsize), count(*) FROM dbstat WHERE name = ?", (t,)
            ).fetchone()
            rows = store._db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
        except Exception as e:  # noqa: BLE001 - a missing dbstat is reported, not fatal
            out[label] = {"error": str(e)}
            continue
        b = int(pages[0] or 0)
        out[label] = {
            "rows": int(rows),
            "mib": round(b / MIB, 1),
            "bytes_per_row": round(b / rows, 1) if rows else None,
        }
    return out


def phase_boundary(
    work: Path, case: str, n_blocks: int, epochs: int, release: bool = True
) -> dict[str, Any]:
    sys.path.insert(0, str(REPO / "tests/benchmark"))
    import random

    import test_bench_stake_snapshots as b  # type: ignore[import-not-found]

    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.leios_committee import EMPTY_LEIOS_COMMITTEE
    from vibe.cardano.ledger.core.state.snapshots import (
        GoSnapShot,
        MarkSnapShot,
        SetSnapShot,
        SnapShot,
        SnapShots,
    )
    from vibe.cardano.ledger.core.state.stake import ActiveStake
    from vibe.cardano.ledger.core.state_codec import calculate_pool_distr
    from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
    from vibe.cardano.ledger.state_store.load import mapped, release_behind
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, key_cred
    from vibe.cardano.ledger.state_store.snapshots import (
        freeze_drep_pulser_inputs,
        rotate_snapshots,
    )

    d = work / f"probe-{case}"
    shutil.rmtree(d, ignore_errors=True)
    reads = _count_point_reads()
    t0 = time.perf_counter()
    # the switch only when it is off: a tree from before it existed runs the default
    store = StateStore.open(d) if release else StateStore.open(d, release_bulk_pages=False)
    src = work / "components.cbor"
    with mapped(src) as raw, release_behind(src, raw) as rel:

        def load():
            acc, ist, vs, ps = b._decode(raw, store)
            return acc, ist, ps, vs

        acc, ist, ps, vs = store.loading(load, fresh=True, consumed=rel.advance)
        store.flush([], label=b"loaded")
    t_load = time.perf_counter() - t0
    peak_after_load = _peak()
    db, wal = d / FILE_NAME, d / f"{FILE_NAME}-wal"
    rng = random.Random(4)
    n_acc = store.count_rows(ACCOUNTS, b"")
    stride = max(1, n_acc // b.SAMPLE_KEYS)
    keys = [
        key_cred(r[0])
        for i, r in enumerate(store._db.execute(f"SELECT key FROM {ACCOUNTS.name}"))
        if i % stride == 0
    ]
    pools = list(ps.ps_stake_pools)
    empty = SnapShot(ActiveStake({}), unsafe_non_zero(Coin(1)), {})
    ss = SnapShots(
        MarkSnapShot(empty, 0, 0),
        calculate_pool_distr(empty),
        SetSnapShot(empty, calculate_pool_distr(empty), EMPTY_LEIOS_COMMITTEE),
        GoSnapShot(empty),
        Coin(0),
    )
    chain: list[tuple[Any, Any, Any, Any]] = [(acc, ist, ps, ss)]
    del acc, ist, ps, ss
    pulser = None
    rows: list[dict[str, Any]] = []
    done_after = 0  # blocks of this epoch already run right after the last boundary
    for epoch in range(1, epochs + 1):
        flush_ms: list[float] = []
        for i in range(done_after, n_blocks):
            a, s, p, sn = chain[-1]
            chain.append((*b._block(rng, keys, pools, (a, s, p)), sn))
            if len(chain) > b.K + b.FLUSH_EVERY:
                j = len(chain) - 1 - b.K
                fa, fs, fp, fsn = chain[j]
                tf = time.perf_counter()
                store.flush(
                    [fa.ca_states, fs.cis_credential_stake],
                    b._pool_sets(fp),
                    label=f"e{epoch}b{i}".encode(),
                    groups=b._groups(fsn) + ([pulser.group.gid] if pulser else []),
                )
                flush_ms.append((time.perf_counter() - tf) * 1e3)
                del chain[:j], fa, fs, fp, fsn
        dead_before = len(store.dead_tables())
        a, s, p, sn = chain[-1]
        # the epoch's blocks, flushes and reaps since the last boundary, nothing dropped
        end_of_epoch = snap(wal)
        end_of_epoch["db_resident"] = _resident_mib(db) or 0.0
        if case == "cold":
            store.checkpoint()
            for f in (db, wal):
                _drop(f)
        else:
            with open(db, "rb", buffering=0) as f:
                while f.read(16 * MIB):
                    pass
        gc.collect()
        time.sleep(0.2)
        before = snap(wal)
        before["db_resident"] = _resident_mib(db) or 0.0
        peak0 = _peak()
        load0 = os.getloadavg()[0]
        with Sampler(wal) as smp:
            t0 = time.perf_counter()

            def builds(a, s, p):
                new = rotate_snapshots(store, sn, b._ledger_state(a, s, p), epoch)
                t_rot = time.perf_counter() - t0
                pulser = freeze_drep_pulser_inputs(
                    store, a.ca_states, s.cis_credential_stake, vs.vs_dreps
                )
                t_pul = time.perf_counter() - t0 - t_rot
                t_rel0 = time.perf_counter()
                return new, pulser, t_pul, t_rel0, t_rot

            new, pulser, t_pul, t_rel0, t_rot = store.bulk_section(partial(builds, a, s, p))
            t_rel = time.perf_counter() - t_rel0
            t_boundary = time.perf_counter() - t0
        peak1 = _peak()
        after = snap(wal)
        t0 = time.perf_counter()
        pd = calculate_pool_distr(new.ss_stake_mark.ms_snap_shot)
        t_pd = time.perf_counter() - t0
        chain[-1] = (a, s, p, new)
        sn = None
        with Sampler(wal) as fsmp:
            t0 = time.perf_counter()
            store.flush(
                [a.ca_states, s.cis_credential_stake],
                b._pool_sets(p),
                label=f"boundary-{epoch}".encode(),
                groups=b._groups(new) + [pulser.group.gid],
            )
            chain = [chain[-1]]
            gc.collect()
            store.flush([], label=f"boundary-{epoch}".encode())
            t_flush = time.perf_counter() - t0
        time.sleep(1.0)
        settled = snap(wal)
        settled["db_resident"] = _resident_mib(db) or 0.0
        # the next blocks: what the dropped (or kept) page cache costs them
        trail = []
        r0, n0, tb = _read_bytes(), reads["reads"], time.perf_counter()
        for i in range(POST_BLOCKS):
            a, s, p, sn = chain[-1]
            chain.append((*b._block(rng, keys, pools, (a, s, p)), sn))
            if (i + 1) % 10 == 0:
                trail.append(
                    {
                        "blocks": i + 1,
                        "seconds": round(time.perf_counter() - tb, 3),
                        "memory.current": snap().get("memory.current"),
                        "anon": snap().get("anon"),
                        "db_resident": _resident_mib(db) or 0.0,
                        "storage_read_mib": round((_read_bytes() - r0) / MIB, 2),
                        "point_reads": reads["reads"] - n0,
                    }
                )
        done_after = POST_BLOCKS
        sizes = _table_sizes(
            store,
            {
                "mark_active": new.ss_stake_mark.ms_snap_shot.ss_active_stake.un_active_stake.group.tables[
                    "active"
                ],
                **{f"pulser_{k}": v for k, v in pulser.group.tables.items()},
            },
        )
        rows.append(
            {
                "epoch": epoch,
                "case": case,
                "boundary_seconds": round(t_boundary, 2),
                "rotate_seconds": round(t_rot, 2),
                "pulser_seconds": round(t_pul, 2),
                "release_seconds": round(t_rel, 2),
                "pool_distr_seconds": round(t_pd, 4),
                "boundary_flush_seconds": round(t_flush, 2),
                "block_flush_ms_median": round(statistics.median(flush_ms), 1)
                if flush_ms
                else None,
                "block_flush_ms_max": round(max(flush_ms), 1) if flush_ms else None,
                "dead_tables_before_boundary": dead_before,
                "dead_tables_after_flush": len(store.dead_tables()),
                "pool_distr_pools": len(pd.un_pool_distr),
                "end_of_epoch_nothing_dropped": end_of_epoch,
                "before": before,
                "boundary_peak": smp.peak,
                "boundary_samples": smp.n,
                "memory.peak_before": peak0,
                "memory.peak_after": peak1,
                "after_release": after,
                "flush_peak": fsmp.peak,
                "settled_1s_after_flush": settled,
                "anon_growth_mib": round(smp.peak.get("RssAnon", 0) - before.get("RssAnon", 0), 1),
                "next_blocks": trail,
                "table_sizes": sizes,
                "db_file_mib_after_flush": round(db.stat().st_size / MIB, 1),
                "loadavg_1m_start": round(load0, 2),
                "loadavg_1m_end": round(os.getloadavg()[0], 2),
            }
        )
        print(json.dumps(rows[-1]), file=sys.stderr, flush=True)
    del chain, a, s, p, new, pd
    gc.collect()
    time.sleep(1.0)
    end = snap(wal)
    (work / f"probe-{case}-groups.json").write_text(json.dumps(store.anchor_groups()))
    out = {
        "phase": "boundary",
        "case": case,
        "release_bulk_pages": release,
        "accounts": n_acc,
        "blocks_per_epoch": n_blocks,
        "load_seconds": round(t_load, 1),
        "memory.peak_after_load": peak_after_load,
        "epochs": rows,
        "end_idle_nothing_dropped": end,
        "db_file_mib": round(db.stat().st_size / MIB, 1),
    }
    store.close()
    if case == "cold":
        shutil.rmtree(d, ignore_errors=True)
    return out


def phase_walpin(work: Path, limit: int) -> dict[str, Any]:
    """A scan open across the boundary (a reader on another connection): the WAL afterwards.

    ``limit``: ``journal_size_limit`` in bytes, ``-1`` for SQLite's default (no limit).
    The boundary's TRUNCATE checkpoint is partial while the scan holds its snapshot; the
    scan then ends and three ordinary flushes follow.
    """
    sys.path.insert(0, str(REPO / "tests/benchmark"))
    import test_bench_stake_snapshots as b  # type: ignore[import-not-found]

    from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
    from vibe.cardano.ledger.state_store import store as store_mod
    from vibe.cardano.ledger.state_store.load import mapped, release_behind
    from vibe.cardano.ledger.state_store.snapshots import (
        freeze_drep_pulser_inputs,
        rotate_snapshots,
    )

    store_mod.JOURNAL_SIZE_LIMIT = limit
    d = work / f"walpin{limit}"
    shutil.rmtree(d, ignore_errors=True)
    store = StateStore.open(d)
    src = work / "components.cbor"
    with mapped(src) as raw, release_behind(src, raw) as rel:

        def load():
            acc, ist, vs, ps = b._decode(raw, store)
            return acc, ist, ps, vs

        acc, ist, ps, vs = store.loading(load, fresh=True, consumed=rel.advance)
        store.flush([], label=b"loaded")
    db, wal = d / FILE_NAME, d / f"{FILE_NAME}-wal"
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.leios_committee import EMPTY_LEIOS_COMMITTEE
    from vibe.cardano.ledger.core.state.snapshots import (
        GoSnapShot,
        MarkSnapShot,
        SetSnapShot,
        SnapShot,
        SnapShots,
    )
    from vibe.cardano.ledger.core.state.stake import ActiveStake
    from vibe.cardano.ledger.core.state_codec import calculate_pool_distr

    empty = SnapShot(ActiveStake({}), unsafe_non_zero(Coin(1)), {})
    ss = SnapShots(
        MarkSnapShot(empty, 0, 0),
        calculate_pool_distr(empty),
        SetSnapShot(empty, calculate_pool_distr(empty), EMPTY_LEIOS_COMMITTEE),
        GoSnapShot(empty),
        Coin(0),
    )
    rows = iter(acc.ca_states.ordered_items())
    next(rows)  # a reader's snapshot, held across the boundary
    store.checkpoint()
    for f in (db, wal):
        _drop(f)
    gc.collect()
    samples = [{"at": "before the boundary, a scan open", **snap(wal)}]

    def builds():
        new = rotate_snapshots(store, ss, b._ledger_state(acc, ist, ps), 1)
        pulser = freeze_drep_pulser_inputs(
            store, acc.ca_states, ist.cis_credential_stake, vs.vs_dreps
        )
        return new, pulser

    new, pulser = store.bulk_section(builds)
    samples.append({"at": "after the release, the scan still open", **snap(wal)})
    n = 1 + sum(1 for _ in rows)
    samples.append({"at": "the scan finished", **snap(wal)})
    for i in range(3):
        store.flush([], label=f"after-{i}".encode())
    time.sleep(1.0)
    samples.append({"at": "three flushes later", **snap(wal)})
    out = {
        "phase": "walpin",
        "journal_size_limit": limit,
        "scan_rows": n,
        "groups": len(store.group_ids()),
        "samples": samples,
    }
    del new, pulser
    store.close()
    shutil.rmtree(d, ignore_errors=True)
    return out


def phase_idle(store_dir: Path, gids_file: Path, case: str) -> dict[str, Any]:
    """A fresh container, a fresh copy of the store file: reattach, sample, stream once."""
    from vibe.cardano.ledger.core.state_codec import calculate_pool_distr
    from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
    from vibe.cardano.ledger.state_store.snapshots import stored_snap_shot

    gids = json.loads(gids_file.read_text())
    db = store_dir / FILE_NAME
    samples = [{"at": "start", **snap(), "db_resident": _resident_mib(db)}]
    t0 = time.perf_counter()
    store = StateStore.open(store_dir)
    handles = [store.open_group(g) for g in gids]
    stake = [stored_snap_shot(h) for h in handles if h.kind == "stake"]
    distr = [calculate_pool_distr(x) for x in stake]
    t_attach = time.perf_counter() - t0
    gc.collect()
    time.sleep(1.0)
    samples.append(
        {
            "at": "reattached, PoolDistr in RAM (nothing dropped)",
            **snap(),
            "db_resident": _resident_mib(db),
        }
    )
    t0 = time.perf_counter()
    n = sum(1 for _ in stake[-1].ss_active_stake.un_active_stake.ordered_rows())
    t_scan = time.perf_counter() - t0
    time.sleep(1.0)
    samples.append(
        {"at": "after one streaming pass over go", **snap(), "db_resident": _resident_mib(db)}
    )
    store.close()
    return {
        "phase": "idle",
        "case": case,
        "snapshots": len(stake),
        "pool_distr_pools": [len(x.un_pool_distr) for x in distr],
        "reattach_seconds": round(t_attach, 3),
        "stream_rows": n,
        "stream_seconds": round(t_scan, 2),
        "memory.peak": _peak(),
        "samples": samples,
        "loadavg_1m_end": round(os.getloadavg()[0], 2),
    }


def copy_store(src: Path, dst: Path, drop: bool) -> None:
    """A fresh copy of the store directory; ``drop``: its pages leave the page cache."""
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst)
    if drop:
        for f in dst.iterdir():
            _drop(f)


# -- the driver (on the machine running Docker) -------------------------------------------------


def _sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def _variants(a: argparse.Namespace) -> list[tuple[str, Path, bool, bool]]:
    """``NAME:TREE:RELEASE[:IDLE]`` -> (name, tree, release_bulk_pages, run the idle phases)."""
    if not a.variant:
        return [("tree", Path(a.repo).resolve(), True, True)]
    out = []
    for v in a.variant:
        name, tree, release, *idle = v.split(":")
        out.append((name, Path(tree).resolve(), release == "1", (idle or ["1"])[0] == "1"))
    return out


def main_run(a: argparse.Namespace) -> int:
    image, volume = f"vibe-probe-linux:{a.tag}", f"vibe-probe-{a.tag}"
    out = Path(a.out).resolve()
    ctx = out / "context"
    ctx.mkdir(parents=True, exist_ok=True)
    comps = Path(a.components).resolve()
    variants = _variants(a)
    log = open(out / "probe.log", "a")  # noqa: SIM115
    _sh("docker", "build", "-q", "-t", image, "-f", str(HERE / "Dockerfile"), str(ctx))
    _sh("docker", "volume", "create", volume)
    base = ["docker", "run", "--rm", "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache"]
    limited = [f"--memory={LIMIT}", f"--memory-swap={LIMIT}"]
    me = "/repo/benchmarks/state_store/linux/boundary_probe.py"

    def mounts(tree: Path) -> list[str]:
        return ["-v", f"{volume}:/data", "-v", f"{tree}:/repo:ro"]

    def one(name: str, tree: Path, *args: str) -> dict[str, Any] | None:
        cmd = [*base, "--name", name, *limited, *mounts(tree), image, "python", me, *args]
        t0 = time.time()
        p = subprocess.run(cmd, capture_output=True, text=True)
        log.write(f"== {name} exit {p.returncode} {time.time() - t0:.0f}s\n{p.stderr[-6000:]}\n")
        log.flush()
        print(f"== {name}: exit {p.returncode}, {time.time() - t0:.0f} s", flush=True)
        if p.returncode != 0:
            return {
                "phase": name,
                "error": f"exit {p.returncode}",
                "oom_killed": p.returncode == 137,
            }
        return json.loads(p.stdout.strip().splitlines()[-1])

    env = json.loads(
        _sh(
            "docker",
            "run",
            "--rm",
            image,
            "python",
            "-c",
            "import platform, sqlite3, json; print(json.dumps({'python': platform.python_version(),"
            " 'implementation': platform.python_implementation(), 'sqlite': sqlite3.sqlite_version}))",
        ).stdout
    )
    rows: list[dict[str, Any]] = []
    tree0 = variants[0][1]
    try:
        for n in (int(x) for x in a.accounts.split(",")):
            w = f"/data/s{n}"
            _sh(
                *base,
                *mounts(tree0),
                "-v",
                f"{comps / f's{n}'}:/src:ro",
                image,
                "sh",
                "-c",
                f"mkdir -p {w} && cp /src/components.cbor {w}/",
            )
            phases = set(a.phases.split(","))
            if "walpin" in phases:  # SQLite's default (no limit) vs the store's limit
                for limit in ("-1", str(64 << 20)):
                    r = one(f"vibe-probe-{n}-walpin{limit}", tree0, "walpin", w, limit)
                    if r is not None:
                        rows.append({"accounts_requested": n, **r})
            if "boundary" not in phases:
                _sh(*base, "-v", f"{volume}:/data", image, "rm", "-rf", w, check=False)
                continue
            for case in ("cold", "warm"):  # interleaved: every variant at this load
                for name, tree, release, idle_v in variants:
                    vw = f"{w}/{name}"
                    _sh(
                        *base,
                        *mounts(tree),
                        image,
                        "sh",
                        "-c",
                        f"mkdir -p {vw} && ln -sf {w}/components.cbor {vw}/components.cbor",
                    )
                    r = one(
                        f"vibe-probe-{n}-{name}-{case}",
                        tree,
                        "boundary",
                        vw,
                        case,
                        str(a.blocks),
                        str(a.epochs),
                        "1" if release else "0",
                    )
                    if r is not None:
                        rows.append({"accounts_requested": n, "variant": name, **r})
                    if case == "warm" and not idle_v:  # only the idle phases read it
                        _sh(*base, *mounts(tree), image, "rm", "-rf", f"{vw}/probe-warm")
            for name, tree, _release, idle in variants:
                if not idle:
                    continue
                vw = f"{w}/{name}"
                for case in ("cold", "warm"):  # a fresh copy, made (and cached or not) elsewhere
                    _sh(
                        *base,
                        *mounts(tree),
                        image,
                        "python",
                        me,
                        "copy",
                        f"{vw}/probe-warm",
                        f"{vw}/idle-{case}",
                        "1" if case == "cold" else "0",
                    )
                    r = one(
                        f"vibe-probe-{n}-{name}-idle-{case}",
                        tree,
                        "idle",
                        f"{vw}/idle-{case}",
                        f"{vw}/probe-warm-groups.json",
                        case,
                    )
                    if r is not None:
                        rows.append({"accounts_requested": n, "variant": name, **r})
                    _sh(
                        *base,
                        "-v",
                        f"{volume}:/data",
                        image,
                        "rm",
                        "-rf",
                        f"{vw}/idle-{case}",
                        check=False,
                    )
                _sh(*base, *mounts(tree), image, "rm", "-rf", f"{vw}/probe-warm")
            _sh(*base, "-v", f"{volume}:/data", image, "rm", "-rf", w, check=False)
            (out / "probe_rows.json").write_text(json.dumps(rows, indent=1))
        RESULTS.mkdir(parents=True, exist_ok=True)
        (RESULTS / f"{a.name}.json").write_text(
            json.dumps(
                {
                    "benchmark": "M7.4.4c review: epoch boundary probe (benchmarks/state_store/linux/boundary_probe.py)",
                    "machine": env,
                    "measured_in": f"Linux container, {LIMIT[:-1]} GB cgroup limit (no swap), Docker volume",
                    "units": "seconds; MiB (absolute readings)",
                    "variants": [
                        {"name": v[0], "release_bulk_pages": v[2], "idle_phases": v[3]}
                        for v in variants
                    ],
                    "rows": rows,
                },
                indent=1,
            )
            + "\n"
        )
    finally:
        _sh("docker", "volume", "rm", "-f", volume, check=False)
        _sh("docker", "rmi", image, check=False)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--out", required=True)
    r.add_argument("--components", required=True)
    r.add_argument("--accounts", default="1300000,2600000,5200000")
    r.add_argument("--blocks", type=int, default=2660)
    r.add_argument("--epochs", type=int, default=4)
    r.add_argument("--tag", default="vnode596")
    r.add_argument("--repo", default=str(REPO), help="source tree to mount (default: this)")
    r.add_argument("--phases", default="boundary", help="boundary, walpin (comma-separated)")
    r.add_argument("--name", default="linux_boundary_probe", help="results file name")
    r.add_argument(
        "--variant",
        action="append",
        help="NAME:TREE:RELEASE[:IDLE] (repeatable); default: --repo, release on, idle on",
    )
    bnd = sub.add_parser("boundary")
    bnd.add_argument("work")
    bnd.add_argument("case", choices=("cold", "warm"))
    bnd.add_argument("blocks", type=int)
    bnd.add_argument("epochs", type=int)
    bnd.add_argument("release", nargs="?", default="1", help="release_bulk_pages: 1 or 0")
    idle = sub.add_parser("idle")
    idle.add_argument("store")
    idle.add_argument("groups")
    idle.add_argument("case")
    wp = sub.add_parser("walpin")
    wp.add_argument("work")
    wp.add_argument("limit", type=int)
    cp = sub.add_parser("copy")
    cp.add_argument("src")
    cp.add_argument("dst")
    cp.add_argument("drop")
    a = ap.parse_args()
    if a.cmd == "run":
        return main_run(a)
    if a.cmd == "boundary":
        row = phase_boundary(Path(a.work), a.case, a.blocks, a.epochs, a.release == "1")
    elif a.cmd == "idle":
        row = phase_idle(Path(a.store), Path(a.groups), a.case)
    elif a.cmd == "walpin":
        row = phase_walpin(Path(a.work), a.limit)
    else:
        copy_store(Path(a.src), Path(a.dst), a.drop == "1")
        return 0
    for f in ("memory.max", "memory.swap.max"):
        try:
            row[f"cgroup.{f}"] = (CG / f).read_text().strip()
        except OSError:
            pass
    print(json.dumps(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
