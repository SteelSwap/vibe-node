"""M7.4.4c follow-up review (VNODE-596): an independent re-run of the durable-commit gate.

Benchmark only (not in CI). ``commit_gate.py`` measures one ``synchronous=FULL``
``StateStore.flush`` that also writes the UTxO overlay; this probe re-measures it with
its own choices, so a shared mistake would show as a disagreement:

* its own timer (``time.monotonic_ns`` around ``flush``); every measured flush runs
  under ``synchronous=FULL`` (asserted before each), none under ``OFF``;
* the overlay is written from ``_collect_groups`` (the same transaction, before the reap)
  instead of ``_reap``;
* ``pre``: the ``TxIn``s to delete and the instant-stake entries to change are read before
  the flush (outside the timer), as block validation reads them;
* modes: ``cold``, ``warm``, ``reap`` (warm, and a real DRep-pulser group built and
  retired whenever the dead tables run out, so every measured flush reaps), ``long``
  (1,500 consecutive flushes: the WAL and memory over many commits) and ``retry`` (a
  boundary build whose release a scan made partial, then one measured flush, which
  carries the redone checkpoint and page drop).

In the image of ``Dockerfile`` here (6 GB cgroup, no swap), on a store made by
``commit_gate.py gen`` and copied with ``boundary_probe.py copy SRC DST 1``::

    python benchmarks/state_store/linux/commit_gate_review.py STORE MODE PROFILE NxREPS,... [pre] [driver]

for example ``/data/s5200000/run warm mainnet 1x100,10x30,100x8 pre``. ``driver`` (the
quiet re-run, ``quiet_rerun.py``) runs ``StateStore.run_maintenance`` in a linked thread of a
``ResourceRegistry`` for the whole run, as S6's LedgerDB will. The last stdout
line is the run's JSON; ``benchmarks/state_store/results/linux_commit_gate_review.json``
collects the review's runs (interpreter and SQLite versions only; no hardware).
"""

from __future__ import annotations

import contextlib
import dataclasses
import gc
import json
import os
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import boundary_probe as bp  # noqa: E402
import commit_gate as cg  # noqa: E402  (ukey/uvalue: data generation only)

from vibe.cardano.ledger.core.coin import CompactCoin  # noqa: E402
from vibe.cardano.ledger.state_store import FILE_NAME, StateStore  # noqa: E402
from vibe.cardano.ledger.state_store.rows import (  # noqa: E402
    ACCOUNTS,
    DREPS,
    INSTANT_STAKE,
    POOL_DELEGATORS,
    key_cred,
)
from vibe.cardano.ledger.state_store.snapshots import freeze_drep_pulser_inputs  # noqa: E402

PROF = {
    "mainnet": dict(txs=30, instant=100, withdrawals=10, delegations=0.1),
    "full": dict(txs=300, instant=600, withdrawals=40, delegations=1.0),
}


def q(xs, p):
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, round(p * (len(s) - 1))))] if s else None


def stats(xs):
    return {
        "n": len(xs),
        "p50": round(q(xs, 0.5), 4),
        "p95": round(q(xs, 0.95), 4),
        "p99": round(q(xs, 0.99), 4),
        "max": round(max(xs), 4),
    }


class RvStore(StateStore):
    overlay = None
    skip_reap = False

    def _collect_groups(self, keep):
        ov, self.overlay = self.overlay, None
        if ov is not None:
            cur = self._db.cursor()
            cur.executemany("DELETE FROM utxo WHERE k = ?", ov[0])
            cur.executemany("INSERT INTO utxo VALUES (?, ?)", ov[1])
        return super()._collect_groups(keep)

    def _reap(self, budget):
        return 0 if self.skip_reap else super()._reap(budget)


def main():
    store_dir, mode, profile = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    plan = [tuple(map(int, x.split("x"))) for x in sys.argv[4].split(",")]  # N x reps
    preread = "pre" in sys.argv[5:]
    # quiet re-run: StateStore.run_maintenance in a linked registry thread, as S6 wires it
    driver = "driver" in sys.argv[5:]
    prof = PROF[profile]
    meta = json.loads((store_dir / "gate-meta.json").read_text())
    rows = int(meta["utxo_rows"])
    keys = [key_cred(bytes.fromhex(x)) for x in meta["keys"]]
    pools = [bytes.fromhex(x) for x in meta["pools"]]
    db_path, wal = store_dir / FILE_NAME, store_dir / f"{FILE_NAME}-wal"
    rng = random.Random(1234)
    spent = set()
    zero = CompactCoin(0)
    for f in (db_path, wal):
        bp._drop(f)
    base = bp.snap(wal)
    store = RvStore.open(store_dir)
    drv = contextlib.ExitStack()
    if driver:
        from quiet_rerun import _maintenance_driver

        drv.enter_context(_maintenance_driver(store, True))
    acc = store.anchor_map(ACCOUNTS)
    ist = store.anchor_map(INSTANT_STAKE)
    psets = {}
    t0 = time.monotonic()
    if mode in ("warm", "reap", "long", "retry"):
        db = store._db
        for t in (ACCOUNTS.name, INSTANT_STAKE.name, POOL_DELEGATORS.name):
            db.execute(f"SELECT count(*) FROM {t}").fetchone()
        for j in range(100_000):
            db.execute(
                "SELECT 1 FROM utxo WHERE k >= ? LIMIT 1", (cg.ukey(j * rows // 100_000, rows),)
            ).fetchone()
    warm_s = time.monotonic() - t0
    after_warm = bp.snap(wal)

    def blocks(n):
        nonlocal acc, ist
        dels, ins, changed = [], [], {}
        for _ in range(n):
            ad = {}
            for c in (rng.choice(keys) for _ in range(int(prof["withdrawals"]))):
                st = acc.get(c)  # a point read (validation reads the account)
                if st is not None:
                    ad[c] = dataclasses.replace(st, balance=zero)
            acc = acc.copy()
            acc.apply_delta(ad)
            ist = ist.copy()
            ch = {
                rng.choice(keys): CompactCoin(rng.randrange(1, 10**12))
                for _ in range(int(prof["instant"]))
            }
            if preread:
                for c in ch:
                    ist.get(c)
            ist.apply_delta(ch)
            k = prof["delegations"]
            for _ in range(int(k) + (1 if rng.random() < k - int(k) else 0)):
                p = rng.choice(pools)
                s = psets.get(p) or store.anchor_set(POOL_DELEGATORS, p)
                psets[p] = changed[p] = s.with_delta({rng.choice(keys): True})
            for _ in range(int(2 * prof["txs"])):
                i = rng.randrange(rows)
                while i in spent:
                    i = rng.randrange(rows)
                spent.add(i)
                kb = cg.ukey(i, rows)
                if preread:
                    store._db.execute("SELECT v FROM utxo WHERE k = ?", (kb,)).fetchone()
                dels.append((kb,))
                ins.append(
                    (rng.randbytes(32) + rng.randrange(4).to_bytes(2, "big"), cg.uvalue(rng))
                )
        dels.sort()
        ins.sort()
        return acc, ist, changed, (dels, ins)

    refills = []

    def refill(reader=False):
        t = time.monotonic()
        rd = None
        if reader:  # a scan pinning the WAL across the boundary's release
            rd = iter(store.anchor_map(INSTANT_STAKE).ordered_items())
            next(rd)
        g = freeze_drep_pulser_inputs(store, acc, ist, store.anchor_map(DREPS))
        del g
        gc.collect()
        store.skip_reap = True
        try:
            store.flush([], label=b"boundary")
        finally:
            store.skip_reap = False
        refills.append(time.monotonic() - t)
        return rd

    out = {
        "mode": mode,
        "profile": profile,
        "preread": preread,
        "driver": driver,
        "accounts": meta["accounts"],
        "utxo_rows": rows,
        "warm_seconds": round(warm_s, 1),
        "baseline": base,
        "after_warm": after_warm,
        "rows": [],
    }
    if mode == "retry":
        # boundary release made partial by a reader; then a measured tip flush
        res = []
        for _ in range(plan[0][1]):
            rd = refill(reader=True)
            # before follow-up 3: the flag the next flush acted on; after: the step pending
            rel_retry = getattr(store, "maintenance_pending", None)
            if rel_retry is None:
                rel_retry = store._release_retry
            wal_before = bp.snap(wal).get("wal", 0)
            del rd
            gc.collect()
            a, s, ch, ov = blocks(plan[0][0])
            store.overlay = ov
            assert store._db.execute("PRAGMA synchronous").fetchone()[0] == 2
            t = time.monotonic_ns()
            store.flush([a, s], {POOL_DELEGATORS: ch}, label=b"tip", complete_sets=False)
            dt = (time.monotonic_ns() - t) / 1e9
            res.append(
                {
                    "release_retry": rel_retry,
                    "wal_before_mib": wal_before,
                    "seconds": round(dt, 3),
                    "wal_after_mib": bp.snap(wal).get("wal", 0),
                    "dead": len(store.dead_tables()),
                }
            )
            # drain the reap so the next refill builds a fresh group
            while store.dead_tables():
                store.flush([], label=b"drain")
        out["retry"] = res
        out["refill_seconds"] = [round(x, 2) for x in refills]
        drv.close()
        store.close()
        print(json.dumps(out))
        return
    for n, reps in plan:
        if mode != "cold":
            for _ in range(max(2, 10 // n)):
                a, s, ch, ov = blocks(n)
                store.overlay = ov
                store.flush([a, s], {POOL_DELEGATORS: ch}, label=b"w", complete_sets=False)
        ts, wals, curs, anons, reaping = [], [], [], [], 0
        load0 = os.getloadavg()[0]
        for j in range(reps):
            if mode == "reap" and not store.dead_tables():
                refill()
            a, s, ch, ov = blocks(n)
            store.overlay = ov
            assert store._db.execute("PRAGMA synchronous").fetchone()[0] == 2
            reaping += bool(store.dead_tables())
            gc.collect()
            gc.disable()
            t = time.monotonic_ns()
            store.flush([a, s], {POOL_DELEGATORS: ch}, label=b"tip", complete_sets=False)
            ts.append((time.monotonic_ns() - t) / 1e9)
            gc.enable()
            sn = bp.snap(wal)
            wals.append(sn.get("wal", 0.0))
            curs.append(sn.get("memory.current", 0.0))
            anons.append(sn.get("anon", 0.0))
        out["rows"].append(
            {
                "n": n,
                "seconds": stats(ts),
                "reap_pending": reaping,
                "wal_mib": stats(wals),
                "wal_last": wals[-1],
                "memory_current_mib": stats(curs),
                "anon_mib": stats(anons),
                "load_start": round(load0, 2),
                "load_end": round(os.getloadavg()[0], 2),
                "per_block_ms_p50": round(1000 * q(ts, 0.5) / n, 1),
            }
        )
        print(json.dumps(out["rows"][-1]), file=sys.stderr, flush=True)
    out["end"] = bp.snap(wal)
    drv.close()
    store.close()
    for f in (db_path, wal):
        bp._drop(f)
    out["after_close_and_drop"] = bp.snap(wal)
    out["refills"] = len(refills)
    print(json.dumps(out))


if __name__ == "__main__":
    main()
