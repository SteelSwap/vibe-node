"""M7.4.4c follow-up 3 (VNODE-596, PR #208 question 17): the tip flush after a partial release.

Benchmark only (not in CI). A scan open across the boundary's builds makes the boundary's
WAL checkpoint partial. Before follow-up 3 the next tip flush checkpointed the whole
backlog (3.9-5.7 s at 5.2 M accounts, ``commit_gate_review.py retry``); after it, the tip
flush leaves it and ``StateStore.maintain`` checkpoints it off the tip path. Per
repetition, on a store made by ``commit_gate.py gen``:

1. a scan (``ordered_items`` of the anchor's instant stake) holds its read transaction;
2. the boundary's DRep pulser copies (``freeze_drep_pulser_inputs``, the build whose WAL
   the review measured at 929 MiB at 5.2 M) and the boundary's flush;
3. the scan ends; one measured one-block tip flush (the ``mainnet`` profile of
   ``commit_gate_review.py``, with its UTxO overlay in the same transaction);
4. after the fix: ``maintain()`` timed, with a 5 ms sampler of cgroup v2
   ``memory.current`` / ``memory.stat`` and ``/proc/self/status``; then a second measured
   tip flush (before the fix: the second tip flush only);
5. one more repetition (after the fix only) runs ``maintain()`` on another thread while
   tip flushes go on every 0.1 s: their latencies while the step copies;
6. with ``--large`` (review of follow-up 3), one more: a large flush (every sampled
   account's instant stake changed, a stand-in for the boundary's reward flush) lands
   at the end of the step's first PASSIVE copy, then tip flushes every 20 ms: the step's
   ``TRUNCATE`` times (it holds the writer lock while it copies what the PASSIVE passes
   did not reach) and the tip flushes' latencies.

Follow-up 4 (PR #208 questions 31 and 28):

* a tree with ``_attach_maintenance_driver`` gets a driver attached first, as S6's linked
  ``run_maintenance`` thread will be (with none, the first tip flush folds the backlog);
* ``--window N``: N measured tip flushes between the partial release and the step (each
  one's seconds, WAL size and ``memory.current``), plus a reading right after the release;
  the concurrent repetition also samples the WAL's peak growth while a working step runs
  (the figures ``MAINTENANCE_WAL_GROWTH`` is chosen from);
* ``--wal-drop`` (question 28, a measurement only): the store's page drop
  (``store._drop_cached``) also drops the WAL file's clean pages, so the partial release's
  once-per-boundary drop evicts the backlog's cached WAL pages. The plan tag ``waldrop``
  runs this tree with it, ``after`` without.

Review of follow-up 4:

* ``--pin N``: instead of the repetitions above, each repetition keeps the scan open after
  the boundary through a reward-sized flush (every sampled account's instant stake) and N
  tip flushes 0.1 s apart, with ``run_maintenance`` on its own thread (S6's linked loop,
  the default 1 s poll), then ends the scan and flushes at once. Measured: the WAL's growth
  per flush while pinned, whether the bound tripped (``_maint_overflow``), and the first
  tip flush after the scan ends (the whole backlog's copy if the tip path folds it). By
  default that flush follows the scan's end at once; ``--pin-gc`` puts a ``gc.collect()``
  between them, which gives the loop's step a head start on the checkpoint lock.

Each row records the one-minute load average inside the container at its start and end;
the driver records the host's. Results: interpreter and SQLite versions only.

One command (Docker required; ``--components``: ``s<N>/components.cbor`` written by
``tests/benchmark/test_bench_stake_snapshots.py --one gen``, outside the limit)::

    python benchmarks/state_store/linux/maintenance_probe.py run --out SCRATCH \\
        --components DIR --before TREE [--accounts 2600000,5200000]

``--before``: a ``git archive`` of the commit before the fix. Each tree runs in its own
fresh container (6 GB cgroup, no swap) on a fresh copy of the store, cold (pages dropped)
and warm (account tables read through first). The probe itself always comes from this
tree; only the node's packages come from the tree measured. Containers, the volume and the
image are removed at the end.
"""

from __future__ import annotations

import argparse
import dataclasses
import gc
import json
import os
import random
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import boundary_probe as bp  # noqa: E402

LIMIT = "6g"
MIB = 1 << 20
RESULTS = HERE.parent / "results"


# -- the probe (inside the container) ---------------------------------------------------------


def _probe(
    store_dir: Path,
    case: str,
    reps: int,
    large: bool = False,
    window: int = 1,
    wal_drop: bool = False,
    pin: int = 0,
    pin_gc: bool = False,
) -> dict[str, Any]:
    import commit_gate as cg
    import commit_gate_review as rv

    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.state_store import FILE_NAME
    from vibe.cardano.ledger.state_store.rows import (
        ACCOUNTS,
        DREPS,
        INSTANT_STAKE,
        POOL_DELEGATORS,
        key_cred,
    )
    from vibe.cardano.ledger.state_store.snapshots import freeze_drep_pulser_inputs

    meta = json.loads((store_dir / "gate-meta.json").read_text())
    rows = int(meta["utxo_rows"])
    keys = [key_cred(bytes.fromhex(x)) for x in meta["keys"]]
    db_path, wal = store_dir / FILE_NAME, store_dir / f"{FILE_NAME}-wal"
    rng = random.Random(4242)
    spent: set[int] = set()
    prof = rv.PROF["mainnet"]
    zero = CompactCoin(0)
    for f in (db_path, wal):
        bp._drop(f)
    out: dict[str, Any] = {"case": case, "accounts": meta["accounts"], "utxo_rows": rows}
    out["baseline"] = bp.snap(wal)
    if wal_drop:  # question 28: the page drop also drops the WAL's clean pages
        from vibe.cardano.ledger.state_store import store as st

        real_drop = st._drop_cached

        def drop_with_wal(path: Path) -> None:
            real_drop(path)
            w = Path(f"{path}-wal")
            if w.exists():
                real_drop(w)

        st._drop_cached = drop_with_wal
    out["wal_drop"] = wal_drop
    store = rv.RvStore.open(store_dir)
    fixed = hasattr(store, "maintain")
    out["tree"] = "after" if fixed else "before"
    if hasattr(store, "_attach_maintenance_driver"):  # follow-up 4: as S6's linked loop
        store._attach_maintenance_driver()
        out["driver_attached"] = True
    if case == "warm":
        for t in (ACCOUNTS.name, INSTANT_STAKE.name, POOL_DELEGATORS.name):
            store._db.execute(f"SELECT count(*) FROM {t}").fetchone()
    out["after_warm"] = bp.snap(wal)
    acc, ist = store.anchor_map(ACCOUNTS), store.anchor_map(INSTANT_STAKE)

    def tip(label: bytes) -> float:
        """One mainnet-like block, flushed with its UTxO overlay: the flush's seconds."""
        nonlocal acc, ist
        ad = {}
        for c in (rng.choice(keys) for _ in range(int(prof["withdrawals"]))):
            st = acc.get(c)
            if st is not None:
                ad[c] = dataclasses.replace(st, balance=zero)
        acc = acc.copy()
        acc.apply_delta(ad)
        ist = ist.copy()
        ist.apply_delta(
            {
                rng.choice(keys): CompactCoin(rng.randrange(1, 10**12))
                for _ in range(int(prof["instant"]))
            }
        )
        dels, ins = [], []
        for _ in range(int(2 * prof["txs"])):
            i = rng.randrange(rows)
            while i in spent:
                i = rng.randrange(rows)
            spent.add(i)
            dels.append((cg.ukey(i, rows),))
            ins.append((rng.randbytes(32) + rng.randrange(4).to_bytes(2, "big"), cg.uvalue(rng)))
        store.overlay = (sorted(dels), sorted(ins))
        assert store._db.execute("PRAGMA synchronous").fetchone()[0] == 2
        t = time.monotonic_ns()
        store.flush([acc, ist], label=label)
        return (time.monotonic_ns() - t) / 1e9

    def pending() -> bool:
        return bool(store.maintenance_pending if fixed else store._release_retry)

    def boundary() -> dict[str, Any]:
        reader = iter(store.anchor_map(INSTANT_STAKE).ordered_items())
        next(reader)  # a scan's read transaction pins the WAL
        t = time.monotonic()
        g = freeze_drep_pulser_inputs(store, acc, ist, store.anchor_map(DREPS))
        del g
        gc.collect()
        store.skip_reap = True
        try:
            store.flush([], label=b"boundary")
        finally:
            store.skip_reap = False
        r = {
            "build_and_flush_s": round(time.monotonic() - t, 2),
            "pending": pending(),
            "wal_mib": bp.snap(wal).get("wal", 0.0),
            "db_mib": round(db_path.stat().st_size / MIB, 1),
        }
        del reader  # the scan ends
        gc.collect()
        r["after_release"] = {
            k: v for k, v in bp.snap(wal).items() if k in ("memory.current", "anon", "file", "wal")
        }
        return r

    def drain() -> None:
        while store.dead_tables():
            store.flush([], label=b"drain")
        if fixed:
            while not store.maintain():
                time.sleep(0.05)

    def large_write() -> dict[str, Any]:
        """A large flush lands at the end of the step's first PASSIVE copy; tip flushes follow.

        Deterministic: the flush is committed from the step's thread right after its first
        PASSIVE returns (as in ``test_the_step_s_truncate_never_copies_a_large_write_under_
        the_writer_lock``), so a step that goes straight to ``TRUNCATE`` copies it while
        holding the writer lock; the tip flushes start at once and wait for that.
        """
        nonlocal ist
        from vibe.cardano.ledger.state_store import store as st

        real, landed = st._wal_checkpoint, threading.Event()
        calls: list[tuple[str, float]] = []
        large_s: list[float] = []

        def hooked(conn: Any, mode: str) -> Any:
            if conn is not store._maint_db:
                return real(conn, mode)
            t = time.monotonic()
            try:
                return real(conn, mode)
            finally:
                calls.append((mode, round(time.monotonic() - t, 4)))
                if mode == "PASSIVE" and not landed.is_set():
                    nonlocal ist
                    ist = ist.copy()
                    ist.apply_delta({k: CompactCoin(rng.randrange(1, 10**12)) for k in keys})
                    t = time.monotonic()
                    store.flush([ist], label=b"large")
                    large_s.append(time.monotonic() - t)
                    landed.set()

        st._wal_checkpoint = hooked
        errs: list[BaseException] = []

        def body() -> None:
            try:
                while not store.maintain():
                    time.sleep(0.01)
            except BaseException as e:
                errs.append(e)

        try:
            t0 = time.monotonic()
            th = threading.Thread(target=body)
            th.start()
            landed.wait(60)
            ts = []
            while th.is_alive() or not ts:
                ts.append(tip(f"large-{len(ts)}".encode()))
                time.sleep(0.02)
            th.join()
            wall = time.monotonic() - t0
        finally:
            st._wal_checkpoint = real
        return {
            "large_flush_s": round(large_s[0], 3) if large_s else None,
            "large_flush_entries": len(keys),
            "maintain_wall_s": round(wall, 3),
            "passive_s": [d for m, d in calls if m == "PASSIVE"],
            "truncate_s": [d for m, d in calls if m == "TRUNCATE"],
            "tip_flushes": len(ts),
            "first_tip_s": round(ts[0], 3),
            "tip_max_s": round(max(ts), 3),
            "errors": [repr(e) for e in errs],
            "after": bp.snap(wal),
        }

    def pinned(n_tips: int) -> dict[str, Any]:
        """The scan stays open past the bound's worth of flushes; the loop runs meanwhile."""
        nonlocal ist
        reader = iter(store.anchor_map(INSTANT_STAKE).ordered_items())
        next(reader)  # a scan's read transaction pins the WAL
        g = freeze_drep_pulser_inputs(store, acc, ist, store.anchor_map(DREPS))
        del g
        gc.collect()
        store.skip_reap = True
        try:
            store.flush([], label=b"boundary")
        finally:
            store.skip_reap = False
        r: dict[str, Any] = {"pending": pending(), "wal_mib": bp.snap(wal).get("wal", 0.0)}
        w0 = r["wal_mib"]
        ist = ist.copy()
        ist.apply_delta({k: CompactCoin(rng.randrange(1, 10**12)) for k in keys})
        t = time.monotonic()
        store.flush([ist], label=b"rewards")
        r["reward_flush"] = {
            "entries": len(keys),
            "seconds": round(time.monotonic() - t, 3),
            "wal_growth_mib": round(bp.snap(wal).get("wal", 0.0) - w0, 1),
        }
        stop, errs = threading.Event(), []

        def body() -> None:
            try:
                store.run_maintenance(stop)
            except BaseException as e:
                errs.append(e)

        th = threading.Thread(target=body)
        th.start()
        ts, ws = [], []
        for j in range(n_tips):
            time.sleep(0.1)
            w1 = bp.snap(wal).get("wal", 0.0)
            ts.append(round(tip(f"pinned-{j}".encode()), 3))
            ws.append(round(bp.snap(wal).get("wal", 0.0) - w1, 1))
        r["pinned_tips"] = {"seconds": ts, "wal_growth_mib": ws}
        r["wal_growth_since_handover_mib"] = round(bp.snap(wal).get("wal", 0.0) - w0, 1)
        r["overflow_before_release"] = bool(getattr(store, "_maint_overflow", False))
        with store._lock:
            r["autocheckpoint_before_release"] = store._db.execute(
                "PRAGMA wal_autocheckpoint"
            ).fetchone()[0]
        db0 = db_path.stat().st_size
        del reader  # the scan ends (its generator closes: the lease's release wakes the loop)
        if pin_gc:  # a gap before the tip flush: the loop usually wins the checkpoint lock
            gc.collect()
        s1 = tip(b"after-release")
        r["first_tip_after_release"] = {
            "seconds": round(s1, 3),
            "db_grew_mib": round((db_path.stat().st_size - db0) / MIB, 1),
            "pending_after": pending(),
        }
        t = time.monotonic()
        while pending() and time.monotonic() - t < 60:
            time.sleep(0.01)
        r["folded_within_s"] = round(time.monotonic() - t, 3)
        r["tip_after_fold_s"] = round(tip(b"after-fold"), 3)
        stop.set()
        store._maint_wake.set()
        th.join(30)
        r["loop_errors"] = [repr(e) for e in errs]
        r["after"] = bp.snap(wal)
        return r

    res = []
    if pin:
        for rep in range(reps):
            row = {"rep": rep, "loadavg_1m_start": round(os.getloadavg()[0], 2)}
            row["pinned"] = pinned(pin)
            row["loadavg_1m_end"] = round(os.getloadavg()[0], 2)
            res.append(row)
            print(json.dumps(row), file=sys.stderr, flush=True)
            drain()
        out["reps"] = res
        out["end"] = bp.snap(wal)
        store.close()
        return out
    for rep in range(reps + (1 if fixed else 0) + (1 if fixed and large else 0)):
        row: dict[str, Any] = {"rep": rep, "loadavg_1m_start": round(os.getloadavg()[0], 2)}
        row["boundary"] = boundary()
        db0 = db_path.stat().st_size
        if rep < reps:
            s1 = tip(b"tip-1")
            row["tip_flush_1"] = {
                "seconds": round(s1, 3),
                "db_grew_mib": round((db_path.stat().st_size - db0) / MIB, 1),
                "pending_after": pending(),
                **{k: v for k, v in bp.snap(wal).items() if k in ("memory.current", "wal")},
            }
            win = []
            for j in range(window - 1):  # more tip flushes inside the window
                sj = tip(f"window-{j}".encode())
                win.append(
                    {
                        "seconds": round(sj, 3),
                        **{
                            k: v for k, v in bp.snap(wal).items() if k in ("memory.current", "wal")
                        },
                    }
                )
            if win:
                row["window"] = win
            if fixed:
                with bp.Sampler(wal) as smp:
                    t = time.monotonic()
                    done = store.maintain()
                    dt = time.monotonic() - t
                row["maintain"] = {
                    "seconds": round(dt, 3),
                    "complete": done,
                    "db_grew_mib": round((db_path.stat().st_size - db0) / MIB, 1),
                    "peak": {
                        k: v
                        for k, v in smp.peak.items()
                        if k in ("memory.current", "anon", "file_dirty", "RssAnon", "wal")
                    },
                    "after": bp.snap(wal),
                }
            s2 = tip(b"tip-2")
            row["tip_flush_2"] = {"seconds": round(s2, 3), "after": bp.snap(wal)}
        elif rep > reps:  # ``--large``: a large flush during the step's copy
            row["large"] = large_write()
        else:  # the step on another thread while tip flushes go on
            errs: list[BaseException] = []

            def body() -> None:
                try:
                    while not store.maintain():
                        time.sleep(0.01)
                except BaseException as e:
                    errs.append(e)

            wal0 = bp.snap(wal).get("wal", 0.0)
            with bp.Sampler(wal) as smp:
                t0 = time.monotonic()
                th = threading.Thread(target=body)
                th.start()
                ts = []
                while th.is_alive():
                    ts.append(tip(f"during-{len(ts)}".encode()))
                    time.sleep(0.1)
                th.join()
                wall = time.monotonic() - t0
            row["concurrent"] = {
                "maintain_wall_s": round(wall, 3),
                "tip_flushes": len(ts),
                "tip_p50_s": round(statistics.median(ts), 3) if ts else None,
                "tip_max_s": round(max(ts), 3) if ts else None,
                "wal_at_start_mib": wal0,
                "wal_peak_growth_mib": round(smp.peak.get("wal", 0.0) - wal0, 1),
                "peak_memory_current_mib": smp.peak.get("memory.current"),
                "errors": [repr(e) for e in errs],
                "after": bp.snap(wal),
            }
        row["loadavg_1m_end"] = round(os.getloadavg()[0], 2)
        res.append(row)
        print(json.dumps(row), file=sys.stderr, flush=True)
        drain()
    out["reps"] = res
    out["end"] = bp.snap(wal)
    store.close()
    return out


# -- the driver (on the machine running Docker) -------------------------------------------------


def main_run(a: argparse.Namespace) -> int:
    image, volume = f"vibe-maint-linux:{a.tag}", f"vibe-maint-{a.tag}"
    out = Path(a.out).resolve()
    ctx = out / "context"  # an empty build context: nothing from the repository is baked in
    ctx.mkdir(parents=True, exist_ok=True)
    comps = Path(a.components).resolve()
    after = HERE.parents[2]
    before = Path(a.before).resolve() if a.before else after
    if a.plan:
        plan = a.plan.split(",")
    else:
        plan = ["before", "after", "before"][: 3 if a.aba else 2]
    if "before" in plan and not a.before:
        raise SystemExit("--before is required for a plan with 'before'")
    log = open(out / "maintenance.log", "a")  # noqa: SIM115
    bp._sh("docker", "build", "-q", "-t", image, "-f", str(HERE / "Dockerfile"), str(ctx))
    bp._sh("docker", "volume", "create", volume)
    base = ["docker", "run", "--rm", "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache"]
    limited = [f"--memory={LIMIT}", f"--memory-swap={LIMIT}"]
    probe = "/probe/benchmarks/state_store/linux"

    def mounts(tree: Path) -> list[str]:
        return ["-v", f"{volume}:/data", "-v", f"{tree}:/repo:ro", "-v", f"{after}:/probe:ro"]

    def one(name: str, tree: Path, script: str, *args: str) -> dict[str, Any]:
        cmd = [*base, "--name", name, *limited, *mounts(tree), image, "python", script, *args]
        t0, host0 = time.time(), os.getloadavg()[0]
        p = subprocess.run(cmd, capture_output=True, text=True)
        log.write(f"== {name} exit {p.returncode} {time.time() - t0:.0f}s\n{p.stderr[-8000:]}\n")
        log.flush()
        print(f"== {name}: exit {p.returncode}, {time.time() - t0:.0f} s", flush=True)
        if p.returncode != 0:
            return {"phase": name, "error": f"exit {p.returncode}", "oom": p.returncode == 137}
        r = json.loads(p.stdout.strip().splitlines()[-1])
        r["host_loadavg_1m"] = [round(host0, 2), round(os.getloadavg()[0], 2)]
        return r  # type: ignore[no-any-return]

    env = json.loads(
        bp._sh(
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
    try:
        for n in (int(x) for x in a.accounts.split(",")):
            w = f"/data/s{n}"
            bp._sh(
                *base,
                *mounts(after),
                "-v",
                f"{comps / f's{n}'}:/src:ro",
                image,
                "sh",
                "-c",
                f"mkdir -p {w} && cp /src/components.cbor {w}/",
            )
            g = one(f"vibe-maint-{n}-gen", after, f"{probe}/commit_gate.py", "gen", w, str(a.utxo))
            rows.append({"accounts_requested": n, **g})
            if "error" in g:
                continue
            bp._sh(*base, "-v", f"{volume}:/data", image, "rm", "-f", f"{w}/components.cbor")
            for case in a.cases.split(","):
                for tag in plan:
                    tree = before if tag == "before" else after
                    run_dir = f"{w}/run"
                    bp._sh(
                        *base,
                        *mounts(after),
                        image,
                        "python",
                        f"{probe}/boundary_probe.py",
                        "copy",
                        f"{w}/master",
                        run_dir,
                        "1",
                    )
                    r = one(
                        f"vibe-maint-{n}-{case}-{tag}",
                        tree,
                        f"{probe}/maintenance_probe.py",
                        "probe",
                        run_dir,
                        case,
                        str(a.reps),
                        *(["--large"] if a.large else []),
                        "--window",
                        str(a.window),
                        *(["--wal-drop"] if tag == "waldrop" else []),
                        *(["--pin", str(a.pin)] if a.pin else []),
                        *(["--pin-gc"] if a.pin_gc else []),
                    )
                    rows.append({"accounts_requested": n, "tree_tag": tag, **r})
                    bp._sh(*base, "-v", f"{volume}:/data", image, "rm", "-rf", run_dir)
                    (out / "maintenance_rows.json").write_text(json.dumps(rows, indent=1))
            bp._sh(*base, "-v", f"{volume}:/data", image, "rm", "-rf", w, check=False)
        RESULTS.mkdir(parents=True, exist_ok=True)
        (RESULTS / f"{a.name}.json").write_text(
            json.dumps(
                {
                    "benchmark": "M7.4.4c follow-ups 3-4: the tip flush after a partial boundary"
                    " release, before and after the maintenance step"
                    " (benchmarks/state_store/linux/maintenance_probe.py)",
                    "plan": plan,
                    "window": a.window,
                    "machine": env,
                    "measured_in": f"Linux container, {LIMIT[:-1]} GB cgroup limit (no swap),"
                    " Docker volume",
                    "code": a.code,
                    "units": "seconds; MiB (absolute readings)",
                    "utxo_rows": a.utxo,
                    "rows": rows,
                },
                indent=1,
            )
            + "\n"
        )
    finally:
        bp._sh("docker", "volume", "rm", "-f", volume, check=False)
        bp._sh("docker", "rmi", image, check=False)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--out", required=True)
    r.add_argument("--components", required=True)
    r.add_argument("--before", default="", help="source tree of the commit before the fix")
    r.add_argument(
        "--plan", default="", help="comma list of before/after/waldrop runs per case (in order)"
    )
    r.add_argument("--window", type=int, default=1, help="tip flushes between release and step")
    r.add_argument("--accounts", default="2600000,5200000")
    r.add_argument("--utxo", type=int, default=1_000_000, help="UTxO rows in the store")
    r.add_argument("--cases", default="cold,warm")
    r.add_argument("--reps", type=int, default=3)
    r.add_argument("--aba", action="store_true", help="before, after, before per case")
    r.add_argument("--large", action="store_true", help="add the large-write repetition")
    r.add_argument("--pin", type=int, default=0, help="tip flushes with the scan kept open")
    r.add_argument("--pin-gc", action="store_true", help="gc.collect() before the tip flush")
    r.add_argument("--tag", default="vnode596maint")
    r.add_argument("--code", default="", help="the commits measured (recorded in the results)")
    r.add_argument("--name", default="linux_maintenance_probe", help="results file name")
    p = sub.add_parser("probe")
    p.add_argument("store")
    p.add_argument("case", choices=("cold", "warm"))
    p.add_argument("reps", type=int)
    p.add_argument("--large", action="store_true")
    p.add_argument("--window", type=int, default=1)
    p.add_argument("--wal-drop", action="store_true")
    p.add_argument("--pin", type=int, default=0)
    p.add_argument("--pin-gc", action="store_true")
    a = ap.parse_args()
    if a.cmd == "run":
        return main_run(a)
    row = _probe(Path(a.store), a.case, a.reps, a.large, a.window, a.wal_drop, a.pin, a.pin_gc)
    for f in ("memory.max", "memory.swap.max"):
        try:
            row[f"cgroup.{f}"] = (bp.CG / f).read_text().strip()
        except OSError:
            pass
    print(json.dumps(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
