"""M7.4.4c follow-up 2 adversarial review (VNODE-596): the epoch boundary, re-measured.

Benchmark only (not in CI). Independent of ``boundary_probe.py`` on purpose: its own clock
(wall ``perf_counter`` and process CPU time per phase) and its own sampler, a *separate
process* (``sample``) that reads cgroup v2 ``memory.current`` and ``memory.stat``,
``/proc/<pid>/status`` of the probe and the WAL's size every 2 ms and keeps the peak per
phase label (the probe names the phase in a file under ``/dev/shm``). Linux container,
6 GB cgroup limit, no swap (``--memory=6g --memory-swap=6g``).

Per run (``probe``): a fresh container loads the stake-snapshot benchmark's components
(3,000 pools, 1,000 DReps) into a fresh store, then per epoch runs ``BLOCKS`` blocks with
the benchmark's flushes, puts the store cold (WAL checkpointed, file pages dropped) or
warm (file read through), and times the boundary exactly as EPOCH does it with the store
(``rotate_snapshots`` then ``freeze_drep_pulser_inputs`` in one ``bulk_section``), the
boundary's flush, and the next 100 blocks (time, bytes read from storage, point reads).
Readings right after the boundary, 1 s after its flush and after the 100 blocks include
the store file's, the WAL's and the input's page-cache residency (``mincore``), the WAL
size, mappings of the store file left in ``/proc/self/maps`` (mmap must be off again) and
the pooled reader connections. The input file is copied by another container and its
pages dropped after the load, so the cgroup's file pages are the store's.

``run`` (on the machine running Docker) builds the image of ``Dockerfile`` here from an
empty context, runs the series interleaved over ``--tree NAME:PATH[:RELEASE]`` source
trees (e.g. a ``git archive`` of the commit before a change; ``RELEASE`` 0 runs the
store's ``release_bulk_pages=False``), and writes the rows (interpreter version and
implementation only, no hardware) to ``--results``. Containers, the volume and the image
are removed afterwards::

    python benchmarks/state_store/linux/boundary_review.py run --out SCRATCH \\
        --components DIR --tree before:TREE0 --tree after:TREE1 --tree after-nodrop:TREE1:0

``statements WORK REPS`` (inside the same image and limit, after the same input copy)
times the mark's and the pulser accounts copy's ``INSERT ... SELECT`` alone, with hashes
and with pool ids, interleaved in shuffled order on one warm, mapped store; ``run
--statements REPS`` runs it after the series (in the last ``--tree``) per
``--statements-accounts`` and adds it to the results.
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CG = Path("/sys/fs/cgroup")
LABEL = "/dev/shm/review-label"
MIB = 1 << 20
LIMIT = "6g"

# -- the sampler (a separate process inside the container) ----------------------------------


def main_sample(pid: int, wal: str, label_file: str, out: str) -> int:
    keys = ("anon", "file", "file_dirty", "file_writeback", "active_file", "inactive_file")
    peaks: dict[str, dict[str, float]] = {}
    counts: dict[str, int] = {}
    stop = []
    signal.signal(signal.SIGTERM, lambda *_a: stop.append(1))
    mc = open(CG / "memory.current", "rb", buffering=0)  # noqa: SIM115
    ms = open(CG / "memory.stat", "rb", buffering=0)  # noqa: SIM115
    ps = open(f"/proc/{pid}/status", "rb", buffering=0)  # noqa: SIM115
    while not stop:
        try:
            with open(label_file) as f:
                label = f.read().strip()
        except OSError:
            label = ""
        if label:
            r: dict[str, float] = {}
            mc.seek(0)
            r["memory.current"] = int(mc.read()) / MIB
            ms.seek(0)
            for line in ms.read().decode().splitlines():
                k, _, v = line.partition(" ")
                if k in keys:
                    r[k] = int(v) / MIB
            ps.seek(0)
            for line in ps.read().decode().splitlines():
                k, _, v = line.partition(":")
                if k in ("RssAnon", "RssFile", "VmSwap"):
                    r[k] = int(v.split()[0]) / 1024
            try:
                r["wal"] = os.stat(wal).st_size / MIB
            except OSError:
                r["wal"] = 0.0
            p = peaks.setdefault(label, {})
            for k, v in r.items():
                if v > p.get(k, -1.0):
                    p[k] = v
            counts[label] = counts.get(label, 0) + 1
        time.sleep(0.002)
    with open(out, "w") as f:
        json.dump(
            {
                "peaks": {k: {a: round(b, 1) for a, b in v.items()} for k, v in peaks.items()},
                "samples": counts,
            },
            f,
        )
    return 0


# -- the probe (inside the container) --------------------------------------------------------


def _label(s: str) -> None:
    with open(LABEL + ".t", "w") as f:
        f.write(s)
    os.replace(LABEL + ".t", LABEL)


def _now() -> dict[str, float]:
    r = {"memory.current": int((CG / "memory.current").read_text()) / MIB}
    for line in (CG / "memory.stat").read_text().splitlines():
        k, _, v = line.partition(" ")
        if k in ("anon", "file", "file_dirty", "active_file", "inactive_file"):
            r[k] = int(v) / MIB
    for line in Path("/proc/self/status").read_text().splitlines():
        k, _, v = line.partition(":")
        if k in ("RssAnon", "RssFile", "VmSwap"):
            r[k] = int(v.split()[0]) / 1024
    return {k: round(v, 1) for k, v in r.items()}


def _peak() -> float:
    return round(int((CG / "memory.peak").read_text()) / MIB, 1)


def _read_bytes() -> int:
    for line in Path("/proc/self/io").read_text().splitlines():
        if line.startswith("read_bytes:"):
            return int(line.split()[1])
    return 0


def _drop(p: Path) -> None:
    if p.exists():
        fd = os.open(p, os.O_RDONLY)
        try:
            os.fsync(fd)
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        finally:
            os.close(fd)


def _resident(p: Path) -> float:
    from test_bench_state_store import page_cache_mib  # type: ignore[import-not-found]

    v = page_cache_mib(p) if p.exists() else None
    return round(v or 0.0, 1)


def _maps_of(p: Path) -> int:
    lines = Path("/proc/self/maps").read_text().splitlines()
    return sum(1 for line in lines if line.split()[-1:] == [str(p)])


def main_probe(work: Path, case: str, n_blocks: int, epochs: int, release: bool) -> int:
    tree = Path("/repo")
    sys.path.insert(0, str(tree / "tests/benchmark"))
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
    from vibe.cardano.ledger.state_store import store as st
    from vibe.cardano.ledger.state_store.load import mapped, release_behind
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, key_cred
    from vibe.cardano.ledger.state_store.snapshots import (
        freeze_drep_pulser_inputs,
        rotate_snapshots,
    )

    reads = {"n": 0}
    for name in ("read_value", "has_key", "has_member", "existing_keys", "existing_members"):
        f0 = getattr(st.StateStore, name)

        def counted(self: Any, *a: Any, _f: Any = f0, **k: Any) -> Any:
            reads["n"] += 1
            return _f(self, *a, **k)

        setattr(st.StateStore, name, counted)

    d = work / f"rv-{case}-{int(release)}"
    shutil.rmtree(d, ignore_errors=True)
    db, wal, src = d / FILE_NAME, d / f"{FILE_NAME}-wal", work / "components.cbor"

    def res(r: dict[str, Any]) -> dict[str, Any]:
        r["db_res"], r["wal_res"], r["src_res"] = _resident(db), _resident(wal), _resident(src)
        return r

    _label("")
    sampler = subprocess.Popen(
        [sys.executable, __file__, "sample", str(os.getpid()), str(wal), LABEL, "/dev/shm/s.json"]
    )
    time.sleep(0.5)
    t0 = time.perf_counter()
    # the switch only when it is off: a tree from before it existed runs the default
    store = StateStore.open(d) if release else StateStore.open(d, release_bulk_pages=False)
    with mapped(src) as raw, release_behind(src, raw) as rel:

        def load():
            acc, ist, vs, ps = b._decode(raw, store)
            return acc, ist, ps, vs

        acc, ist, ps, vs = store.loading(load, fresh=True, consumed=rel.advance)
        store.flush([], label=b"loaded")
    t_load = time.perf_counter() - t0
    _drop(src)  # the generator's input is not the node's memory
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
    chain: list[Any] = [(acc, ist, ps, ss)]
    del acc, ist, ps, ss
    pulser = None
    rows: list[dict[str, Any]] = []
    done_after = 0
    for epoch in range(1, epochs + 1):
        for i in range(done_after, n_blocks):
            a, s, p, sn = chain[-1]
            chain.append((*b._block(rng, keys, pools, (a, s, p)), sn))
            if len(chain) > b.K + b.FLUSH_EVERY:
                j = len(chain) - 1 - b.K
                fa, fs, fp, fsn = chain[j]
                store.flush(
                    [fa.ca_states, fs.cis_credential_stake],
                    b._pool_sets(fp),
                    label=f"e{epoch}b{i}".encode(),
                    groups=b._groups(fsn) + ([pulser.group.gid] if pulser else []),
                )
                del chain[:j], fa, fs, fp, fsn
        a, s, p, sn = chain[-1]
        if case == "cold":
            store.checkpoint()
            for f in (db, wal):
                _drop(f)
        else:
            with open(db, "rb", buffering=0) as f:
                while f.read(16 * MIB):
                    pass
        gc.collect()
        time.sleep(0.3)
        before = res(_now())
        pk0, load0 = _peak(), os.getloadavg()[0]
        tb0, c0 = time.perf_counter(), time.process_time()
        _label(f"e{epoch}:snap")

        def builds():
            new = rotate_snapshots(store, sn, b._ledger_state(a, s, p), epoch)
            tb1, c1 = time.perf_counter(), time.process_time()
            _label(f"e{epoch}:pulser")
            pulser = freeze_drep_pulser_inputs(
                store, a.ca_states, s.cis_credential_stake, vs.vs_dreps
            )
            tb2, c2 = time.perf_counter(), time.process_time()
            _label(f"e{epoch}:release")
            return c1, c2, new, pulser, tb1, tb2

        c1, c2, new, pulser, tb1, tb2 = store.bulk_section(builds)
        tb3, c3 = time.perf_counter(), time.process_time()
        _label(f"e{epoch}:after")
        after = res(_now())
        after["wal"] = round(wal.stat().st_size / MIB, 1) if wal.exists() else 0.0
        after["db_maps"] = _maps_of(db)
        after["open_readers"] = len(store._open_readers)
        pk1 = _peak()
        chain[-1] = (a, s, p, new)
        sn = None
        _label(f"e{epoch}:flush")
        tf0 = time.perf_counter()
        store.flush(
            [a.ca_states, s.cis_credential_stake],
            b._pool_sets(p),
            label=f"bd{epoch}".encode(),
            groups=b._groups(new) + [pulser.group.gid],
        )
        chain = [chain[-1]]
        gc.collect()
        store.flush([], label=f"bd{epoch}".encode())
        tf1 = time.perf_counter()
        _label(f"e{epoch}:settle")
        time.sleep(1.0)
        settled = res(_now())
        settled["wal"] = round(wal.stat().st_size / MIB, 1) if wal.exists() else 0.0
        _label(f"e{epoch}:next100")
        r0, n0, tn0 = _read_bytes(), reads["n"], time.perf_counter()
        for _ in range(100):
            a, s, p, sn = chain[-1]
            chain.append((*b._block(rng, keys, pools, (a, s, p)), sn))
        tn1 = time.perf_counter()
        nxt = res(_now())
        _label(f"e{epoch}:idle")
        done_after = 100
        rows.append(
            {
                "epoch": epoch,
                "case": case,
                "release_bulk_pages": release,
                "boundary_s": round(tb3 - tb0, 2),
                "snap_s": round(tb1 - tb0, 2),
                "pulser_s": round(tb2 - tb1, 2),
                "release_s": round(tb3 - tb2, 2),
                "cpu_boundary_s": round(c3 - c0, 2),
                "cpu_snap_s": round(c1 - c0, 2),
                "cpu_pulser_s": round(c2 - c1, 2),
                "flush_s": round(tf1 - tf0, 2),
                "next100_s": round(tn1 - tn0, 3),
                "next100_read_mib": round((_read_bytes() - r0) / MIB, 2),
                "next100_point_reads": reads["n"] - n0,
                "before": before,
                "after_boundary": after,
                "settled": settled,
                "after_next100": nxt,
                "memory.peak_before": pk0,
                "memory.peak_after": pk1,
                "db_mib": round(db.stat().st_size / MIB, 1),
                "loadavg_start": round(load0, 1),
                "loadavg_end": round(os.getloadavg()[0], 1),
            }
        )
        print(json.dumps(rows[-1]), file=sys.stderr, flush=True)
    _label("")
    sampler.terminate()
    sampler.wait()
    smp = json.loads(Path("/dev/shm/s.json").read_text())
    for r in rows:
        e = r["epoch"]
        r["sampled_peaks"] = {
            k.split(":")[1]: v for k, v in smp["peaks"].items() if k.startswith(f"e{e}:")
        }
        r["samples"] = {
            k.split(":")[1]: v for k, v in smp["samples"].items() if k.startswith(f"e{e}:")
        }
    out = {
        "accounts": n_acc,
        "case": case,
        "release_bulk_pages": release,
        "load_s": round(t_load, 1),
        "epochs": rows,
    }
    store.close()
    shutil.rmtree(d, ignore_errors=True)
    print(json.dumps(out))  # the driver reads stdout (bind-mount writes are not relied on)
    return 0


# -- the statements alone (inside the container) --------------------------------------------

_MARK = (
    "INSERT INTO {t} SELECT a.key,"
    " CASE WHEN s.coin IS NULL THEN a.balance ELSE s.coin + a.balance END, {pool}"
    " FROM conway_accounts a LEFT JOIN instant_stake s ON s.key = a.key{join}"
    " WHERE a.pool IS NOT NULL AND (s.coin IS NOT NULL OR a.balance != 0)"
)
_JOIN = " LEFT JOIN pool_ids p ON p.pool = a.pool"
_STATEMENTS = {  # name -> (columns, INSERT ... SELECT)
    "mark_hash": ("stake INTEGER NOT NULL, pool BLOB NOT NULL", _MARK.format(t="{t}", pool="a.pool", join="")),
    "mark_id": ("stake INTEGER NOT NULL, pool NOT NULL", _MARK.format(t="{t}", pool="coalesce(p.id, a.pool)", join=_JOIN)),
    "pulser_accounts_full": (
        "balance INTEGER NOT NULL, deposit INTEGER NOT NULL, pool BLOB, drep BLOB",
        "INSERT INTO {t} SELECT key, balance, deposit, pool, drep FROM conway_accounts",
    ),
    "pulser_accounts_narrow_hash": (
        "balance INTEGER NOT NULL, pool, drep BLOB",
        "INSERT INTO {t} SELECT key, balance, pool, drep FROM conway_accounts",
    ),
    "pulser_accounts_narrow_id": (
        "balance INTEGER NOT NULL, pool, drep BLOB",
        "INSERT INTO {t} SELECT a.key, a.balance, coalesce(p.id, a.pool), a.drep"
        " FROM conway_accounts a" + _JOIN,
    ),
}  # fmt: skip


def main_statements(work: Path, reps: int) -> int:
    """The mark's and the pulser accounts copy's ``INSERT ... SELECT`` with hashes and with
    pool ids, interleaved in shuffled order on one warm store, mapped as the code maps it.
    """
    tree = Path("/repo")
    sys.path.insert(0, str(tree / "tests/benchmark"))
    import test_bench_stake_snapshots as b  # type: ignore[import-not-found]

    from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
    from vibe.cardano.ledger.state_store.load import mapped, release_behind

    d = work / "rv-statements"
    shutil.rmtree(d, ignore_errors=True)
    src = work / "components.cbor"
    store = StateStore.open(d)
    with mapped(src) as raw, release_behind(src, raw) as rel:

        def load():
            _acc, _ist, _vs, ps = b._decode(raw, store)
            return ps

        ps = store.loading(load, fresh=True, consumed=rel.advance)
        store.flush([], label=b"loaded")
    _drop(src)
    db = store._db
    db.execute("BEGIN IMMEDIATE")
    store.assign_pool_ids(sorted(bytes(p) for p in ps.ps_stake_pools))
    db.execute("COMMIT")
    db.execute("PRAGMA mmap_size=1099511627776")
    rng = random.Random(7)
    out: dict[str, list[dict[str, float]]] = {k: [] for k in _STATEMENTS}
    for _ in range(reps):
        names = list(_STATEMENTS)
        rng.shuffle(names)
        for name in names:
            cols, sql = _STATEMENTS[name]
            with open(d / FILE_NAME, "rb", buffering=0) as f:  # warm
                while f.read(16 * MIB):
                    pass
            db.execute(f"CREATE TABLE rv_t (key BLOB PRIMARY KEY, {cols}) WITHOUT ROWID")
            t0, c0 = time.perf_counter(), time.process_time()
            db.execute("BEGIN IMMEDIATE")
            n = db.execute(sql.format(t="rv_t")).rowcount
            db.execute("COMMIT")
            t1, c1 = time.perf_counter(), time.process_time()
            size = db.execute("SELECT sum(pgsize) FROM dbstat WHERE name = 'rv_t'").fetchone()[0]
            out[name].append(
                {
                    "seconds": round(t1 - t0, 3),
                    "cpu_seconds": round(c1 - c0, 3),
                    "rows": n,
                    "mib": round(size / MIB, 1),
                    "loadavg": round(os.getloadavg()[0], 1),
                }
            )
            db.execute("DROP TABLE rv_t")
            db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.execute("PRAGMA mmap_size=0")
    store.close()
    shutil.rmtree(d, ignore_errors=True)
    print(json.dumps({"phase": "statements", "reps": reps, "statements": out}))
    return 0


# -- the driver (on the machine running Docker) ----------------------------------------------


def _sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def main_run(a: argparse.Namespace) -> int:
    image, volume = f"vibe-review-linux:{a.tag}", f"vibe-review-{a.tag}"
    out = Path(a.out).resolve()
    (out / "context").mkdir(parents=True, exist_ok=True)
    comps = Path(a.components).resolve()
    trees = []
    for t in a.tree:
        name, path, *rel = t.split(":")
        trees.append((name, Path(path).resolve(), (rel or ["1"])[0] == "1"))
    _sh("docker", "build", "-q", "-t", image, "-f", str(HERE / "Dockerfile"), str(out / "context"))
    _sh("docker", "volume", "create", volume)
    env = json.loads(
        _sh(
            "docker",
            "run",
            "--rm",
            image,
            "python",
            "-c",
            "import platform, sqlite3, json; print(json.dumps({'python':"
            " platform.python_version(), 'implementation': platform.python_implementation(),"
            " 'sqlite': sqlite3.sqlite_version}))",
        ).stdout
    )
    rows: list[dict[str, Any]] = []
    try:
        for n in (int(x) for x in a.accounts.split(",")):
            for case in a.cases.split(","):
                for name, tree, release in trees:
                    tag = f"{n}-{name}-{case}"
                    w = f"/data/w{tag}"
                    _sh(
                        "docker", "run", "--rm", "-v", f"{volume}:/data", "-v",
                        f"{comps / f's{n}'}:/src:ro", image, "sh", "-c",
                        f"mkdir -p {w} && cp /src/components.cbor {w}/ && sync",
                    )  # fmt: skip
                    cmd = [
                        "docker", "run", "--rm", "--name", f"vibe-review-{tag}",
                        f"--memory={LIMIT}", f"--memory-swap={LIMIT}",
                        "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache",
                        "-v", f"{volume}:/data", "-v", f"{tree}:/repo:ro", "-v", f"{HERE}:/probe:ro",
                        image, "python", "/probe/boundary_review.py", "probe", w, case,
                        str(a.blocks), str(a.epochs), "1" if release else "0",
                    ]  # fmt: skip
                    t0, h0 = time.time(), os.getloadavg()
                    p = subprocess.run(cmd, capture_output=True, text=True)
                    h1 = os.getloadavg()
                    (out / f"{tag}.stderr").write_text(p.stderr)
                    print(f"== {tag}: exit {p.returncode}, {time.time() - t0:.0f} s", flush=True)
                    row: dict[str, Any] = {
                        "accounts_requested": n,
                        "tree": name,
                        # the Docker host's 1/5/15-minute load averages around the run
                        "host_loadavg_start": [round(x, 1) for x in h0],
                        "host_loadavg_end": [round(x, 1) for x in h1],
                    }
                    if p.returncode == 0:
                        row.update(json.loads(p.stdout.strip().splitlines()[-1]))
                    else:
                        row.update(error=f"exit {p.returncode}", oom_killed=p.returncode == 137)
                    rows.append(row)
                    _sh("docker", "run", "--rm", "-v", f"{volume}:/data", image, "rm", "-rf", w)
                    (out / "rows.json").write_text(json.dumps(rows, indent=1))
        statements: list[dict[str, Any]] = []
        for n in (int(x) for x in a.statements_accounts.split(",")) if a.statements else ():
            name, tree, _release = trees[-1]  # the statements are the code's own SQL texts
            w = f"/data/wst{n}"
            _sh(
                "docker", "run", "--rm", "-v", f"{volume}:/data", "-v",
                f"{comps / f's{n}'}:/src:ro", image, "sh", "-c",
                f"mkdir -p {w} && cp /src/components.cbor {w}/ && sync",
            )  # fmt: skip
            p = subprocess.run(
                [
                    "docker", "run", "--rm", "--name", f"vibe-review-st{n}",
                    f"--memory={LIMIT}", f"--memory-swap={LIMIT}",
                    "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache",
                    "-v", f"{volume}:/data", "-v", f"{tree}:/repo:ro", "-v", f"{HERE}:/probe:ro",
                    image, "python", "/probe/boundary_review.py", "statements", w,
                    str(a.statements),
                ],
                capture_output=True,
                text=True,
            )  # fmt: skip
            print(f"== statements {n}: exit {p.returncode}", flush=True)
            st_row: dict[str, Any] = {
                "accounts_requested": n,
                "tree": name,
                "host_loadavg_end": [round(x, 1) for x in os.getloadavg()],
            }
            if p.returncode == 0:
                st_row.update(json.loads(p.stdout.strip().splitlines()[-1]))
            else:
                st_row.update(error=f"exit {p.returncode}", stderr=p.stderr[-2000:])
            statements.append(st_row)
            _sh("docker", "run", "--rm", "-v", f"{volume}:/data", image, "rm", "-rf", w)
        Path(a.results).write_text(
            json.dumps(
                {
                    "benchmark": "M7.4.4c follow-up 2 review: epoch boundary"
                    " (benchmarks/state_store/linux/boundary_review.py)",
                    "machine": env,
                    "measured_in": f"Linux container, {LIMIT[:-1]} GB cgroup limit (no swap)",
                    "units": "seconds; MiB (absolute readings)",
                    "trees": [{"name": t[0], "release_bulk_pages": t[2]} for t in trees],
                    "rows": rows,
                    "statements": statements,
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
    r.add_argument("--components", required=True, help="DIR of s<N>/components.cbor")
    r.add_argument("--tree", action="append", required=True, help="NAME:PATH[:RELEASE]")
    r.add_argument("--accounts", default="2600000,5200000")
    r.add_argument("--cases", default="cold,warm")
    r.add_argument("--blocks", type=int, default=2660)
    r.add_argument("--epochs", type=int, default=2)
    r.add_argument("--tag", default="vnode596")
    r.add_argument("--statements", type=int, default=0, help="REPS of the statement A/B")
    r.add_argument("--statements-accounts", default="2600000,5200000")
    r.add_argument("--results", default=str(HERE.parent / "results/linux_boundary_review.json"))
    p = sub.add_parser("probe")
    p.add_argument("work")
    p.add_argument("case", choices=("cold", "warm"))
    p.add_argument("blocks", type=int)
    p.add_argument("epochs", type=int)
    p.add_argument("release", nargs="?", default="1")
    q = sub.add_parser("statements")
    q.add_argument("work")
    q.add_argument("reps", type=int)
    s = sub.add_parser("sample")
    s.add_argument("pid", type=int)
    s.add_argument("wal")
    s.add_argument("label")
    s.add_argument("out")
    a = ap.parse_args()
    if a.cmd == "run":
        return main_run(a)
    if a.cmd == "probe":
        return main_probe(Path(a.work), a.case, a.blocks, a.epochs, a.release == "1")
    if a.cmd == "statements":
        return main_statements(Path(a.work), a.reps)
    return main_sample(a.pid, a.wal, a.label, a.out)


if __name__ == "__main__":
    sys.exit(main())
