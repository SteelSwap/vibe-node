"""M7.4.4c follow-up (VNODE-596): the durable-commit latency gate for the one sqlite store.

Benchmark only (not in CI). Decision 1 puts the UTxO in the ledger store's file as
``utxo (k BLOB PRIMARY KEY, v BLOB) WITHOUT ROWID`` (34-byte ``TxIn`` keys, MemPack
``TxOut`` values), committed inside ``StateStore.flush``'s one ``BEGIN IMMEDIATE`` with
the account maps, the label and the 4.4c group retirement and reaping. The UTxO backend
(S6, behind #209's seam) is not built; this probe asks whether that one durable commit
(WAL, ``synchronous=FULL``) is fast enough, before it is built.

What one measured flush writes, for a fold every ``N`` blocks (``N`` = 1, 10, 100):

* the account-map churn of ``N`` blocks through the real code path (store-backed
  ``StateMap`` versions of ``conway_accounts`` and ``instant_stake``, and the changed
  pools' ``pool_delegators`` sets, flushed by ``StateStore.flush``);
* the matching UTxO overlay: per block ``2 x txs`` existing ``TxIn``s deleted and
  ``2 x txs`` new ones inserted (random 34-byte keys, values of 60-200 random bytes),
  written by a ``StateStore`` subclass inside the flush's transaction, just before its
  reap (``_reap``), i.e. in the same ``BEGIN IMMEDIATE ... COMMIT``. The overlay is
  written in key order (a backend folding a dict would sort it first).

Per-block churn (``PROFILES``; the numbers and their sources are in the results file):
``mainnet`` is 30 transactions per block, the densest mainnet epoch's average (epoch
525: 624,145 transactions in about 21,000 blocks; the 100-epoch average is about 9.6,
cardano.org/insights/transactions), with the stake-snapshot benchmark's account churn
(100 instant-stake changes, 10 withdrawals, a delegation in one block in ten: more than
30 transactions usually touch). ``full`` is a block at mainnet's 90,112-byte body limit
filled with about 300 small transactions: 600 + 600 UTxO changes, 600 instant-stake
changes, 40 withdrawals, one delegation per block.

Cases (each its own container, a fresh copy of the generated store):

* ``cold``: the copy's pages dropped; before each ``N`` the store is closed, its WAL
  folded back and the file's pages dropped again, so every ``N`` starts cold;
* ``warm``: the account tables read through and 100,000 evenly spaced point reads into
  ``utxo`` (its interior b-tree pages), then a few unmeasured flushes per ``N``;
* ``reap``: as ``cold``/``warm``, with a 4.4c reap pending in every measured flush: a
  real DRep pulser group (``freeze_drep_pulser_inputs``) built and retired by an
  unmeasured flush whenever the dead tables run out, so each measured flush also deletes
  ``REAP_ROWS`` retired rows. In ``reap-cold`` the build's release drops the file's
  pages as the node's boundary does; ``reap-warm`` keeps them (only the checkpoint).

Alternate measured flushes run under ``synchronous=FULL`` (the gate's numbers) and
under ``synchronous=OFF`` followed by an explicit ``fdatasync`` of the WAL and the
database, timed apart: the share of that ``fdatasync`` is the fsync share. A sampler
reads cgroup v2 ``memory.current``/``memory.stat`` and ``/proc/self/status`` every 5 ms
while a measured flush runs (not during refills or block generation).

One command (Docker required)::

    python benchmarks/state_store/linux/commit_gate.py run --out SCRATCH --components DIR

``--components``: ``s<N>/components.cbor`` written by
``tests/benchmark/test_bench_stake_snapshots.py --one gen`` (the generator holds the whole
synthetic state in RAM, so it runs outside the limit; it is a test harness). Results:
``benchmarks/state_store/results/linux_commit_gate.json`` (interpreter and SQLite
versions only; no hardware). Containers, the volume and the image are removed.
"""

from __future__ import annotations

import argparse
import dataclasses
import gc
import hashlib
import json
import os
import random
import shutil
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
RESULTS = HERE.parent / "results"
LIMIT = "6g"
MIB = 1 << 20

sys.path.insert(0, str(HERE))
import boundary_probe as bp  # noqa: E402

PROFILES: dict[str, dict[str, float]] = {
    "mainnet": {"txs": 30, "instant": 100, "withdrawals": 10, "delegations": 0.1},
    "full": {"txs": 300, "instant": 600, "withdrawals": 40, "delegations": 1.0},
}
SOURCES = {
    "mainnet": "30 tx/block: the densest mainnet epoch's average (epoch 525, 624,145"
    " transactions, about 21,000 blocks per epoch; the epochs 523-622 average is 201,719"
    " transactions per epoch, about 9.6 per block): cardano.org/insights/transactions."
    " 2 TxIns deleted and 2 TxOuts inserted per transaction (the task's figure). Account"
    " churn: the stake-snapshot benchmark's blocks (100 instant-stake changes, 10"
    " withdrawals, one delegation in ten blocks), above what 30 transactions touch.",
    "full": "a block at mainnet's maxBlockBodySize (90,112 bytes) of about 300 small"
    " transactions (about 300 bytes each): 600 + 600 UTxO changes, 600 instant-stake"
    " changes, 40 withdrawals, one delegation per block.",
}
UTXO_RATIO = 11_000_000 / 1_300_000  # UTxO rows per account (11 M at 1.3 M accounts)
_KEY = b"vibe-commit-gate"


# -- the synthetic UTxO ------------------------------------------------------------------


def ukey(i: int, rows: int) -> bytes:
    """The ``i``-th generated ``TxIn`` key: increasing in ``i``, uniform over the key space.

    ``TxId`` (32 bytes) then ``TxIx`` (2 bytes, big-endian), as MemPack lays out a ``TxIn``.
    """
    step = (1 << 256) // rows
    h = hashlib.blake2b(i.to_bytes(8, "big"), digest_size=32, key=_KEY).digest()
    tx_id = (i * step + int.from_bytes(h) % step).to_bytes(32, "big")
    return tx_id + (h[0] & 3).to_bytes(2, "big")


def uvalue(rng: random.Random) -> bytes:
    return rng.randbytes(rng.randrange(60, 201))


def phase_gen(work: Path, rows: int) -> dict[str, Any]:
    """Load the components into a store, add ``rows`` UTxO rows, save the churn keys."""
    sys.path.insert(0, str(REPO / "tests/benchmark"))
    import test_bench_stake_snapshots as b  # type: ignore[import-not-found]

    from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
    from vibe.cardano.ledger.state_store.load import mapped, release_behind
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS

    d = work / "master"
    shutil.rmtree(d, ignore_errors=True)
    t0 = time.perf_counter()
    store = StateStore.open(d)
    src = work / "components.cbor"
    with mapped(src) as raw, release_behind(src, raw) as rel:
        with store.loading(fresh=True, consumed=rel.advance):
            b._decode(raw, store)
        store.flush([], label=b"loaded")
    t_load = time.perf_counter() - t0
    db = store._db
    n_acc = store.count_rows(ACCOUNTS, b"")
    stride = max(1, n_acc // b.SAMPLE_KEYS)
    keys = [
        bytes(r[0]).hex()
        for i, r in enumerate(db.execute(f"SELECT key FROM {ACCOUNTS.name}"))
        if i % stride == 0
    ]
    pools = [bytes(r[0]).hex() for r in db.execute("SELECT DISTINCT owner FROM pool_delegators")]
    store.close()
    # the UTxO: a raw connection, no fsync while generating (a benchmark fixture)
    t0 = time.perf_counter()
    u = sqlite3.connect(d / FILE_NAME, isolation_level=None)
    u.execute("PRAGMA synchronous=OFF")
    u.execute("PRAGMA cache_size=-65536")
    u.execute("CREATE TABLE utxo (k BLOB PRIMARY KEY, v BLOB NOT NULL) WITHOUT ROWID")
    rng = random.Random(11)
    chunk = 250_000
    for lo in range(0, rows, chunk):
        u.execute("BEGIN")
        u.executemany(
            "INSERT INTO utxo VALUES (?, ?)",
            ((ukey(i, rows), uvalue(rng)) for i in range(lo, min(rows, lo + chunk))),
        )
        u.execute("COMMIT")
        bp._drop(d / FILE_NAME)
    u.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    try:
        utxo_pages = u.execute("SELECT count(*) FROM dbstat WHERE name = 'utxo'").fetchone()
    except sqlite3.OperationalError:  # SQLite built without the dbstat table
        utxo_pages = None
    u.close()
    t_utxo = time.perf_counter() - t0
    meta = {"accounts": n_acc, "utxo_rows": rows, "keys": keys, "pools": pools}
    (d / "gate-meta.json").write_text(json.dumps(meta))
    for f in d.iterdir():
        bp._drop(f)
    return {
        "phase": "gen",
        "accounts": n_acc,
        "utxo_rows": rows,
        "load_seconds": round(t_load, 1),
        "utxo_seconds": round(t_utxo, 1),
        "utxo_pages": None if utxo_pages is None else utxo_pages[0],
        "db_file_mib": round((d / FILE_NAME).stat().st_size / MIB, 1),
    }


# -- the measurement (inside the container) ------------------------------------------------


class GatedSampler:
    """Every 5 ms while ``on``: the peak and the mean of each reading."""

    def __init__(self, wal: Path) -> None:
        self.wal = wal
        self.on = False
        self.peak: dict[str, float] = {}
        self.sum: dict[str, float] = {}
        self.n = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self) -> None:
        while not self._stop.wait(0.005):
            if self.on:
                self.take()

    def take(self) -> None:
        for k, v in bp.snap(self.wal).items():
            if v > self.peak.get(k, -1.0):
                self.peak[k] = v
            self.sum[k] = self.sum.get(k, 0.0) + v
        self.n += 1

    def result(self) -> dict[str, Any]:
        mean = {k: round(v / self.n, 1) for k, v in self.sum.items()} if self.n else {}
        return {"samples": self.n, "peak": dict(self.peak), "mean": mean}

    def stop(self) -> None:
        self._stop.set()
        self._t.join()


def _q(xs: list[float], p: float) -> float:
    s = sorted(xs)
    if not s:
        return float("nan")
    i = min(len(s) - 1, max(0, round(p * (len(s) - 1))))
    return s[i]


def _stats(xs: list[float]) -> dict[str, Any]:
    return {
        "n": len(xs),
        "p50": round(_q(xs, 0.50), 4),
        "p95": round(_q(xs, 0.95), 4),
        "p99": round(_q(xs, 0.99), 4),
        "max": round(max(xs), 4) if xs else None,
        "mean": round(statistics.fmean(xs), 4) if xs else None,
    }


def _fdatasync(path: Path) -> None:
    if path.exists():
        fd = os.open(path, os.O_RDWR)
        try:
            os.fdatasync(fd)
        finally:
            os.close(fd)


def phase_gate(
    store_dir: Path, case: str, profile: str, ns: list[int], reps: list[int]
) -> dict[str, Any]:
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
    from vibe.cardano.ledger.state_store import store as store_mod
    from vibe.cardano.ledger.state_store.rows import (
        ACCOUNTS,
        DREPS,
        INSTANT_STAKE,
        POOL_DELEGATORS,
        key_cred,
    )
    from vibe.cardano.ledger.state_store.snapshots import freeze_drep_pulser_inputs

    class GateStore(StateStore):
        """The store, with the UTxO overlay written inside the flush's transaction."""

        overlay: tuple[list[tuple[bytes]], list[tuple[bytes, bytes]]] | None = None

        skip_reap = False  # a refill's retiring flush leaves every retired row pending

        def _reap(self, budget: int) -> int:
            if self.skip_reap:
                return 0
            ov, self.overlay = self.overlay, None
            if ov is not None:
                cur = self._db.cursor()
                cur.executemany("DELETE FROM utxo WHERE k = ?", ov[0])
                cur.executemany("INSERT INTO utxo VALUES (?, ?)", ov[1])
            return super()._reap(budget)

    reap = case.startswith("reap")
    warm = case.endswith("warm")
    prof = PROFILES[profile]
    meta = json.loads((store_dir / "gate-meta.json").read_text())
    rows_total = int(meta["utxo_rows"])
    keys = [key_cred(bytes.fromhex(x)) for x in meta["keys"]]
    pools = [bytes.fromhex(x) for x in meta["pools"]]
    db_path, wal = store_dir / FILE_NAME, store_dir / f"{FILE_NAME}-wal"
    if reap and warm:  # the refill's release checkpoints but keeps the pages
        store_mod._drop_cached = lambda _p: None
    rng = random.Random(7)
    spent: set[int] = set()
    zero = CompactCoin(0)
    store: Any = None
    acc: Any = None
    ist: Any = None
    psets: dict[bytes, Any] = {}

    def open_store() -> None:
        nonlocal store, acc, ist
        store = GateStore.open(store_dir)
        acc = store.anchor_map(ACCOUNTS)
        ist = store.anchor_map(INSTANT_STAKE)
        psets.clear()

    def make_cold() -> None:
        nonlocal store, acc, ist
        if store is not None:
            store.checkpoint()
            store.close()
            store = acc = ist = None
            gc.collect()
        for f in (db_path, wal):
            bp._drop(f)
        open_store()

    def warm_up() -> dict[str, Any]:
        t0 = time.perf_counter()
        db = store._db
        for t in (ACCOUNTS.name, INSTANT_STAKE.name, POOL_DELEGATORS.name):
            db.execute(f"SELECT count(*) FROM {t}").fetchone()
        probes = 100_000
        for j in range(probes):
            db.execute(
                "SELECT 1 FROM utxo WHERE k >= ? LIMIT 1",
                (ukey(j * rows_total // probes, rows_total),),
            ).fetchone()
        return {"warm_up_seconds": round(time.perf_counter() - t0, 1), **bp.snap(wal)}

    def blocks(n: int) -> tuple[Any, Any, dict[bytes, Any], Any]:
        """``n`` blocks of account churn applied to the tip, and their UTxO overlay."""
        nonlocal acc, ist
        dels: list[tuple[bytes]] = []
        ins: list[tuple[bytes, bytes]] = []
        changed: dict[bytes, Any] = {}
        n_utxo = int(2 * prof["txs"])
        for _ in range(n):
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
            k = prof["delegations"]
            n_deleg = int(k) + (1 if rng.random() < k - int(k) else 0)
            for _ in range(n_deleg):
                p = rng.choice(pools)
                s = psets.get(p) or store.anchor_set(POOL_DELEGATORS, p)
                psets[p] = changed[p] = s.with_delta({rng.choice(keys): True})
            for _ in range(n_utxo):
                if 2 * len(spent) > rows_total:
                    raise RuntimeError("more than half the generated UTxO spent: add rows")
                i = rng.randrange(rows_total)
                while i in spent:
                    i = rng.randrange(rows_total)
                spent.add(i)
                dels.append((ukey(i, rows_total),))
                ins.append((rng.randbytes(32) + rng.randrange(4).to_bytes(2, "big"), uvalue(rng)))
        dels.sort()
        ins.sort()
        return acc, ist, changed, (dels, ins)

    refills: list[float] = []

    def refill() -> None:
        """A boundary's pulser copies, built and retired (unmeasured): rows to reap."""
        t0 = time.perf_counter()
        g = freeze_drep_pulser_inputs(store, acc, ist, store.anchor_map(DREPS))
        del g  # no version refers to the copies: the next flush retires them
        gc.collect()
        store.skip_reap = True
        try:
            store.flush([], label=b"boundary")
        finally:
            store.skip_reap = False
        refills.append(time.perf_counter() - t0)

    if warm:
        open_store()
    else:
        make_cold()
    warm_info = warm_up() if warm else None
    if reap and not store.dead_tables():
        refill()
    smp = GatedSampler(wal)
    out_rows: list[dict[str, Any]] = []
    try:
        for n, r in zip(ns, reps, strict=True):
            if not warm:
                make_cold()
                if reap and not store.dead_tables():
                    refill()
            else:
                for _ in range(max(2, 20 // n)):  # unmeasured warm-up flushes
                    a, s, ch, ov = blocks(n)
                    store.overlay = ov
                    store.flush([a, s], {POOL_DELEGATORS: ch}, label=b"warm", complete_sets=False)
            smp.peak.clear()
            smp.sum.clear()
            smp.n = 0
            full: list[float] = []
            off: list[float] = []
            sync: list[float] = []
            share: list[float] = []
            wal_after: list[float] = []
            cur_after: list[float] = []
            raw: list[list[Any]] = []  # per flush: mode, seconds, fdatasync, WAL MiB, refills
            reaping = 0
            load0 = os.getloadavg()[0]
            t_run = time.perf_counter()
            for j in range(r):
                if reap and not store.dead_tables():
                    refill()
                mode = "FULL" if j % 2 == 0 else "OFF"
                a, s, ch, ov = blocks(n)
                store.overlay = ov
                store._db.execute(f"PRAGMA synchronous={mode}")
                reaping += bool(store.dead_tables())
                gc.collect()
                gc.disable()
                smp.on = True
                t0 = time.perf_counter()
                store.flush([a, s], {POOL_DELEGATORS: ch}, label=b"tip", complete_sets=False)
                t1 = time.perf_counter()
                if mode == "OFF":
                    _fdatasync(wal)
                    _fdatasync(db_path)
                t2 = time.perf_counter()
                smp.on = False
                gc.enable()
                smp.take()
                if mode == "FULL":
                    full.append(t1 - t0)
                else:
                    off.append(t1 - t0)
                    sync.append(t2 - t1)
                    share.append((t2 - t1) / (t2 - t0))
                w = bp.snap(wal)
                wal_after.append(w.get("wal", 0.0))
                raw.append(
                    [mode, round(t1 - t0, 4), round(t2 - t1, 4), w.get("wal", 0.0), len(refills)]
                )
                cur_after.append(w.get("memory.current", 0.0))
            store._db.execute("PRAGMA synchronous=FULL")
            per_block_utxo = int(2 * prof["txs"])
            out_rows.append(
                {
                    "n_blocks": n,
                    "flushes": r,
                    "utxo_deleted": per_block_utxo * n,
                    "utxo_inserted": per_block_utxo * n,
                    "instant_stake_changes": int(prof["instant"]) * n,
                    "withdrawals": int(prof["withdrawals"]) * n,
                    "flushes_with_reap_pending": reaping,
                    "full_seconds": _stats(full),
                    "off_seconds": _stats(off),
                    "off_fdatasync_seconds": _stats(sync),
                    "fsync_share": _stats(share),
                    "wal_mib_after": _stats(wal_after),
                    "memory_current_mib_after": _stats(cur_after),
                    "during_flushes": smp.result(),
                    "per_flush": raw,
                    "run_seconds": round(time.perf_counter() - t_run, 1),
                    "loadavg_1m_start": round(load0, 2),
                    "loadavg_1m_end": round(os.getloadavg()[0], 2),
                }
            )
            print(json.dumps(out_rows[-1]), file=sys.stderr, flush=True)
    finally:
        smp.stop()
    res = {
        "phase": "gate",
        "case": case,
        "profile": profile,
        "per_block": prof,
        "accounts": meta["accounts"],
        "utxo_rows": rows_total,
        "db_file_mib": round(db_path.stat().st_size / MIB, 1),
        "warm_up": warm_info,
        "refills": len(refills),
        "refill_seconds": _stats(refills) if refills else None,
        "rows": out_rows,
    }
    store.close()
    return res


# -- the driver (on the machine running Docker) -------------------------------------------------


def main_run(a: argparse.Namespace) -> int:
    image, volume = f"vibe-gate-linux:{a.tag}", f"vibe-gate-{a.tag}"
    out = Path(a.out).resolve()
    ctx = out / "context"
    ctx.mkdir(parents=True, exist_ok=True)
    comps = Path(a.components).resolve()
    repo = Path(a.repo).resolve()
    log = open(out / "gate.log", "a")  # noqa: SIM115
    bp._sh("docker", "build", "-q", "-t", image, "-f", str(HERE / "Dockerfile"), str(ctx))
    bp._sh("docker", "volume", "create", volume)
    base = ["docker", "run", "--rm", "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache"]
    mounts = ["-v", f"{volume}:/data", "-v", f"{repo}:/repo:ro"]
    limited = [f"--memory={LIMIT}", f"--memory-swap={LIMIT}"]
    me = "/repo/benchmarks/state_store/linux/commit_gate.py"
    probe = "/repo/benchmarks/state_store/linux/boundary_probe.py"

    def one(name: str, *args: str) -> dict[str, Any]:
        cmd = [*base, "--name", name, *limited, *mounts, image, "python", me, *args]
        t0 = time.time()
        p = subprocess.run(cmd, capture_output=True, text=True)
        log.write(f"== {name} exit {p.returncode} {time.time() - t0:.0f}s\n{p.stderr[-8000:]}\n")
        log.flush()
        print(f"== {name}: exit {p.returncode}, {time.time() - t0:.0f} s", flush=True)
        if p.returncode != 0:
            return {"phase": name, "error": f"exit {p.returncode}", "oom": p.returncode == 137}
        return json.loads(p.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]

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
    ns = [int(x) for x in a.n.split(",")]
    try:
        for n in (int(x) for x in a.accounts.split(",")):
            w = f"/data/s{n}"
            utxo = int(round(n * UTXO_RATIO, -5)) if a.utxo is None else a.utxo
            bp._sh(
                *base,
                *mounts,
                "-v",
                f"{comps / f's{n}'}:/src:ro",
                image,
                "sh",
                "-c",
                f"mkdir -p {w} && cp /src/components.cbor {w}/",
            )
            g = one(f"vibe-gate-{n}-gen", "gen", w, str(utxo))
            rows.append({"accounts_requested": n, **g})
            if "error" in g:
                continue
            bp._sh(*base, "-v", f"{volume}:/data", image, "rm", "-f", f"{w}/components.cbor")
            for profile in a.profiles.split(","):
                if profile == "full" and n not in {int(x) for x in a.full_at.split(",")}:
                    continue
                reps = a.reps if profile == "mainnet" else a.full_reps
                for case in a.cases.split(","):
                    run_dir = f"{w}/run"
                    bp._sh(
                        *base, *mounts, image, "python", probe, "copy", f"{w}/master", run_dir, "1"
                    )
                    r = one(
                        f"vibe-gate-{n}-{profile}-{case}",
                        "gate",
                        run_dir,
                        case,
                        profile,
                        a.n,
                        reps,
                    )
                    rows.append({"accounts_requested": n, "n_list": ns, **r})
                    bp._sh(*base, "-v", f"{volume}:/data", image, "rm", "-rf", run_dir)
                    (out / "gate_rows.json").write_text(json.dumps(rows, indent=1))
            bp._sh(*base, "-v", f"{volume}:/data", image, "rm", "-rf", w, check=False)
        RESULTS.mkdir(parents=True, exist_ok=True)
        (RESULTS / f"{a.name}.json").write_text(
            json.dumps(
                {
                    "benchmark": "M7.4.4c follow-up: durable-commit latency gate"
                    " (benchmarks/state_store/linux/commit_gate.py)",
                    "machine": env,
                    "measured_in": f"Linux container, {LIMIT[:-1]} GB cgroup limit (no swap),"
                    " Docker volume",
                    "code": a.code,
                    "units": "seconds; MiB (absolute readings)",
                    "profiles": PROFILES,
                    "profile_sources": SOURCES,
                    "utxo_rows_per_account": round(UTXO_RATIO, 3),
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
    r.add_argument("--accounts", default="1300000,2600000,5200000")
    r.add_argument("--utxo", type=int, default=None, help="UTxO rows (default: 11 M per 1.3 M)")
    r.add_argument("--n", default="1,10,100", help="blocks per fold (flush)")
    r.add_argument("--reps", default="400,200,100", help="measured flushes per N (mainnet)")
    r.add_argument("--full-reps", default="200,60,16", help="measured flushes per N (full)")
    r.add_argument("--profiles", default="mainnet,full")
    r.add_argument("--full-at", default="5200000", help="account counts for the full profile")
    r.add_argument("--cases", default="cold,warm,reap-cold,reap-warm")
    r.add_argument("--tag", default="vnode596gate")
    r.add_argument("--repo", default=str(REPO), help="source tree to mount (default: this)")
    r.add_argument("--code", default="", help="the commit measured (recorded in the results)")
    r.add_argument("--name", default="linux_commit_gate", help="results file name")
    gen = sub.add_parser("gen")
    gen.add_argument("work")
    gen.add_argument("rows", type=int)
    gate = sub.add_parser("gate")
    gate.add_argument("store")
    gate.add_argument("case", choices=("cold", "warm", "reap-cold", "reap-warm"))
    gate.add_argument("profile", choices=tuple(PROFILES))
    gate.add_argument("n")
    gate.add_argument("reps")
    a = ap.parse_args()
    if a.cmd == "run":
        return main_run(a)
    if a.cmd == "gen":
        row = phase_gen(Path(a.work), a.rows)
    else:
        row = phase_gate(
            Path(a.store),
            a.case,
            a.profile,
            [int(x) for x in a.n.split(",")],
            [int(x) for x in a.reps.split(",")],
        )
    for f in ("memory.max", "memory.swap.max"):
        try:
            row[f"cgroup.{f}"] = (bp.CG / f).read_text().strip()
        except OSError:
            pass
    print(json.dumps(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
