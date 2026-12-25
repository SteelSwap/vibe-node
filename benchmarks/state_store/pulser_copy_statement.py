"""M7.4.4c follow-up 6 review (VNODE-596): the DRep pulser's accounts copy, hash vs pool id.

Benchmark only (not in CI). Times the one statement follow-up 6 changed, alone: the
``INSERT ... SELECT`` that copies the Conway account table into a ``drep_pulser`` group's
narrow ``accounts`` table, once as follow-up 6 builds it (the 28-byte pool key hash,
``t.balance, t.pool, t.drep``) and once as follow-up 5 did (``coalesce(p.id, t.pool)``
through ``LEFT JOIN pool_ids``). Both run on one warm store opened by ``StateStore`` (its
connection and page cache) with the file mapped as ``_mapped_reads`` maps it, interleaved
in shuffled order, each followed by its commit; the WAL size is read before the
checkpoint and the table's pages after it. The store is synthetic: ``N`` accounts, 3,000
pools, 80% delegated to a pool, half with a DRep delegation.

Usage (results record the interpreter and SQLite versions only, and the 1-minute load
average per row)::

    python benchmarks/state_store/pulser_copy_statement.py N REPS RESULTS.json STORE_DIR
"""

from __future__ import annotations

import json
import os
import platform
import random
import sqlite3
import sys
import time
from pathlib import Path

from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store import snapshots as sn
from vibe.cardano.ledger.state_store.rows import ACCOUNTS

POOLS = 3000
VARIANTS = {
    "hash": (
        "key BLOB PRIMARY KEY, balance INTEGER NOT NULL, pool BLOB, drep BLOB",
        f"SELECT t.key, t.balance, t.pool, t.drep FROM {ACCOUNTS.name} t",
    ),
    "id": (
        "key BLOB PRIMARY KEY, balance INTEGER NOT NULL, pool, drep BLOB",
        f"SELECT t.key, t.balance, coalesce(p.id, t.pool), t.drep FROM {ACCOUNTS.name} t"
        " LEFT JOIN pool_ids p ON p.pool = t.pool",
    ),
}


def _live_pages(db: sqlite3.Connection) -> int:
    return int(db.execute("PRAGMA page_count").fetchone()[0]) - int(
        db.execute("PRAGMA freelist_count").fetchone()[0]
    )


def main() -> None:
    n, reps, out, d = int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4])
    rng = random.Random(7)
    pools = sorted(rng.randbytes(28) for _ in range(POOLS))
    store = StateStore.open(d)
    db = store._db
    ins = f"INSERT OR IGNORE INTO {ACCOUNTS.name} VALUES (?, ?, ?, ?, ?)"
    t0 = time.perf_counter()
    db.execute("BEGIN")
    rows: list[tuple[object, ...]] = []
    for _ in range(n):
        pool = rng.choice(pools) if rng.random() < 0.8 else None
        drep = None if rng.random() < 0.5 else b"\x00" + rng.randbytes(28)
        rows.append((b"\x01" + rng.randbytes(28), rng.randrange(10**12), 2_000_000, pool, drep))
        if len(rows) == 100_000:
            db.executemany(ins, rows)
            rows = []
    db.executemany(ins, rows)
    store.assign_pool_ids(pools)
    db.execute("COMMIT")
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    load_s = time.perf_counter() - t0
    db.execute(f"SELECT count(*), sum(length(pool)) FROM {ACCOUNTS.name}").fetchone()  # warm
    page = int(db.execute("PRAGMA page_size").fetchone()[0])
    order = [v for _ in range(reps) for v in VARIANTS]
    rng.shuffle(order)
    res = []
    for v in order:
        ddl, sel = VARIANTS[v]
        db.execute(f"PRAGMA mmap_size={sn._MMAP_BYTES}")
        db.execute(f"CREATE TABLE copy_target ({ddl})")
        p0 = _live_pages(db)
        load = os.getloadavg()[0]
        c0, w0 = time.process_time(), time.perf_counter()
        db.execute("BEGIN")
        db.execute(f"INSERT INTO copy_target {sel}")
        db.execute("COMMIT")
        wall, cpu = time.perf_counter() - w0, time.process_time() - c0
        wal = os.path.getsize(f"{store.path}-wal") / 2**20
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        table = (_live_pages(db) - p0) * page / 2**20
        db.execute("PRAGMA mmap_size=0")
        db.execute("DROP TABLE copy_target")
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        res.append(
            {
                "variant": v,
                "wall_s": round(wall, 3),
                "cpu_s": round(cpu, 3),
                "wal_mib": round(wal, 1),
                "table_mib": round(table, 1),
                "loadavg_1m": round(load, 1),
            }
        )
        print(res[-1], flush=True)
    store.close()
    doc = {
        "machine": {
            "python": platform.python_version(),
            "implementation": platform.python_implementation(),
            "sqlite": sqlite3.sqlite_version,
        },
        "accounts": n,
        "pools": POOLS,
        "load_s": round(load_s, 1),
        "rows": res,
    }
    out.write_text(json.dumps(doc, indent=1) + "\n")


if __name__ == "__main__":
    main()
