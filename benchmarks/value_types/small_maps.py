"""Decision A3 (small maps): dict vs immutables.Map for the k = 2160 ledger states.

LedgerDB keeps the last k ledger states. Haskell shares the unchanged parts of each
state because its ``Map``s are persistent (``Data.Map.Strict``). The small maps that
stay in RAM under A3 are the stake pools (``psStakePools``, ~3k entries on mainnet) and
the protocol parameters (one record, ~31 fields, changed only at an epoch boundary).

Approaches, each keeping the last 2160 versions while blocks apply updates:

* ``dict_copy``: copy the dict for every block (no sharing; the naive k-state copy).
* ``dict_cow``: consecutive states share one dict; a block that changes the map copies
  it once (copy-on-write).
* ``hamt``: ``immutables.Map`` (benchmark group only; adopting it in node code needs
  Elder's approval).

Churn: updates per block. The measured preview rate (``hot_types.py``) is about 0.001
pool certificates per block; higher rates bound the worst case.

``pool_delegators``: the pool map as the pinned ledger keeps it. ``StakePoolState``
carries ``spsDelegators :: Set (Credential Staking)``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:162-183;
since cardano-ledger-core 1.19, and in the NES CBOR at :221-234), and every delegation
change edits two of those sets (``unDelegReDelegStakePool``,
libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:290-306). ``DRepState``
has the same ``drepDelegs`` set (libs/cardano-ledger-core/src/Cardano/Ledger/DRep.hs:166-170).
The preview snapshot used here predates the field, so the scenario rebuilds it: 3,000
pools holding 1.3M delegators, the per-pool sizes resampled from preview's real
delegator counts (heavily skewed) and scaled; churn is delegation changes per block,
each moving a delegator (picked in proportion to pool size) to another pool.
``dict_cow`` copies the pool dict and the two changed ``frozenset``s; ``hamt`` uses an
``immutables.Map`` for the pool map and for every delegator set.

Run::

    uv run --group benchmark python benchmarks/value_types/small_maps.py --db <haskell db dir>
"""

from __future__ import annotations

import argparse
import gc
import random
import sys
import tempfile
import time
import tracemalloc
from collections import deque
from pathlib import Path
from typing import Any

from _common import emit, rss_bytes, run_child, write_results

K = 2160
BLOCKS = 6000  # > k, so the window is full and old versions are dropped
SEED = 20261222


def real_pool_values(db_arg: str | None) -> list[tuple]:
    """Pool parameter records from a real ledger snapshot, as plain tuples."""
    from _preview_db import db_path, latest_snapshot

    from vibe.cardano.serialization import legacy_cbor

    state = legacy_cbor.loads((latest_snapshot(db_path(db_arg)) / "state").read_bytes())
    pstate = state[1][0][-1][1][1][1][3][1][0][1]
    out = []
    for v in pstate[0].values():
        relays = tuple(tuple(r) for r in v[7])
        meta = tuple(v[8]) if v[8] else None
        out.append(
            (
                v[0],
                v[1],
                v[2],
                v[3],
                (v[4].numerator, v[4].denominator),
                v[5],
                frozenset(v[6]),
                relays,
                meta,
            )
        )
    return out


def workload(kind: str, n_entries: int, churn: float, samples: list[tuple]):
    rng = random.Random(SEED)
    if kind == "pools":
        keys = [rng.randbytes(28) for _ in range(n_entries)]
        base = {k: rng.choice(samples) for k in keys}
    else:  # pparams: one record of ~31 fields as a name -> value map
        keys = [f"p{i}" for i in range(n_entries)]
        base = {k: rng.randrange(1, 10**9) for k in keys}
    # per block: list of (key, new value) updates
    updates = []
    for _ in range(BLOCKS):
        n = int(churn) + (rng.random() < churn - int(churn))
        updates.append(
            [
                (
                    rng.choice(keys),
                    rng.choice(samples) if kind == "pools" else rng.randrange(10**9),
                )
                for _ in range(n)
            ]
        )
    return base, updates, keys


N_DELEGATORS = 1_300_000


def preview_delegator_counts(db_arg: str | None) -> list[int]:
    """Delegators per pool in the real snapshot (``ConwayAccountState`` pool field)."""
    import collections

    import cbor2
    from _preview_db import db_path, latest_snapshot

    state = cbor2.loads((latest_snapshot(db_path(db_arg)) / "state").read_bytes())
    accounts = state[1][0][-1][1][1][1][3][1][0][2][0][0]
    c: collections.Counter = collections.Counter()
    for v in accounts.values():
        if v[2]:
            c[bytes(v[2][0])] += 1
    return sorted(c.values())


def delegator_workload(n_pools: int, churn: float, counts: list[int]):
    """Pools -> delegator lists (sizes resampled from ``counts``), plus the moves."""
    import bisect
    import itertools

    rng = random.Random(SEED)
    raw = [rng.choice(counts) for _ in range(n_pools)]
    scale = N_DELEGATORS / sum(raw)
    sizes = [max(1, round(r * scale)) for r in raw]
    pools = [rng.randbytes(28) for _ in range(n_pools)]
    members = {
        p: [bytes([0]) + rng.randbytes(28) for _ in range(n)]
        for p, n in zip(pools, sizes, strict=True)
    }
    cum = list(itertools.accumulate(sizes))

    def pick_pool() -> bytes:
        return pools[min(bisect.bisect(cum, rng.random() * cum[-1]), n_pools - 1)]

    sim = {p: list(m) for p, m in members.items()}
    moves = []
    for _ in range(BLOCKS):
        n = int(churn) + (rng.random() < churn - int(churn))
        blk = []
        for _ in range(n):
            src = pick_pool()
            if not sim[src]:
                continue
            dst = pick_pool()
            while dst == src:
                dst = pick_pool()
            lst = sim[src]
            i = rng.randrange(len(lst))
            cred = lst[i]
            lst[i] = lst[-1]
            lst.pop()
            sim[dst].append(cred)
            blk.append((cred, src, dst))
        moves.append(blk)
    weighted = sum(x * x for x in sizes) / sum(sizes)
    return members, moves, {"max_pool": max(sizes), "size_weighted_mean": round(weighted)}


def child_delegators(approach: str, n_pools: int, churn: float, counts_path: Path) -> dict:
    import pickle

    members, moves, info = delegator_workload(
        n_pools, churn, pickle.loads(counts_path.read_bytes())
    )
    params = ("pool params",)  # shared: only the delegator sets differ between versions
    gc.collect()
    tracemalloc.start()
    if approach == "dict_cow":
        cur: Any = {p: (params, frozenset(m)) for p, m in members.items()}
    else:
        import immutables

        cur = immutables.Map(
            {p: (params, immutables.Map(dict.fromkeys(m))) for p, m in members.items()}
        )
    del members
    gc.collect()
    base = tracemalloc.get_traced_memory()[0]
    states: deque = deque(maxlen=K)
    t0 = time.perf_counter_ns()
    for blk in moves:
        if blk:
            if approach == "dict_cow":
                cur = dict(cur)
                for cred, src, dst in blk:
                    cur[src] = (params, cur[src][1] - {cred})
                    cur[dst] = (params, cur[dst][1] | {cred})
            else:
                with cur.mutate() as m:
                    for cred, src, dst in blk:
                        m[src] = (params, m[src][1].delete(cred))
                        m[dst] = (params, m[dst][1].set(cred, None))
                    cur = m.finish()
        states.append(cur)
    dt = time.perf_counter_ns() - t0
    gc.collect()
    total = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    return {
        "map": "pool_delegators",
        "approach": approach,
        "entries": n_pools,
        "delegators": N_DELEGATORS,
        "churn_per_block": churn,
        **info,
        "versions_kept": len(states),
        "distinct_objects": len({id(s) for s in states}),
        "traced_mb_one_version": round(base / 2**20, 1),
        "traced_mb_for_k_states": round((total - base) / 2**20, 2),
        "apply_us_per_block_tracemalloc_on": round(dt / BLOCKS / 1000, 2),
    }


def child(kind: str, approach: str, n_entries: int, churn: float, samples_path: Path) -> dict:
    import pickle

    if kind == "pool_delegators":
        return child_delegators(approach, n_entries, churn, samples_path)
    samples = pickle.loads(samples_path.read_bytes())
    base, updates, keys = workload(kind, n_entries, churn, samples)
    if approach == "hamt":
        import immutables

        mk = immutables.Map
    gc.collect()
    r0 = rss_bytes()
    tracemalloc.start()
    t_start = tracemalloc.get_traced_memory()[0]
    states: deque = deque(maxlen=K)
    t0 = time.perf_counter_ns()
    if approach == "dict_copy":
        cur: Any = dict(base)
        for ups in updates:
            cur = dict(cur)
            for k, v in ups:
                cur[k] = v
            states.append(cur)
    elif approach == "dict_cow":
        cur = dict(base)
        for ups in updates:
            if ups:
                cur = dict(cur)
                for k, v in ups:
                    cur[k] = v
            states.append(cur)
    elif approach == "hamt":
        cur = mk(base)
        for ups in updates:
            if ups:
                with cur.mutate() as m:
                    for k, v in ups:
                        m[k] = v
                    cur = m.finish()
            states.append(cur)
    else:
        raise ValueError(approach)
    dt = time.perf_counter_ns() - t0
    traced = tracemalloc.get_traced_memory()[0] - t_start
    tracemalloc.stop()
    gc.collect()
    r1 = rss_bytes()
    rng = random.Random(1)
    probe = [rng.choice(keys) for _ in range(200_000)]
    latest = states[-1]
    t0 = time.perf_counter_ns()
    for k in probe:
        latest[k]
    lookup = (time.perf_counter_ns() - t0) / len(probe)
    old = states[0]
    t0 = time.perf_counter_ns()
    for k in probe[:50_000]:
        old[k]
    lookup_old = (time.perf_counter_ns() - t0) / 50_000
    distinct = len({id(s) for s in states})
    return {
        "map": kind,
        "approach": approach,
        "entries": n_entries,
        "churn_per_block": churn,
        "versions_kept": len(states),
        "distinct_objects": distinct,
        "traced_mb_for_k_states": round(traced / 2**20, 2),
        "rss_delta_mb": round((r1 - r0) / 2**20, 1),
        "apply_us_per_block_tracemalloc_on": round(dt / BLOCKS / 1000, 2),
        "lookup_latest_ns": round(lookup, 1),
        "lookup_oldest_ns": round(lookup_old, 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db")
    ap.add_argument("--child", nargs=5, metavar=("MAP", "APPROACH", "ENTRIES", "CHURN", "SAMPLES"))
    a = ap.parse_args()
    if a.child:
        m, ap_, n, churn, sp = a.child
        try:
            emit(child(m, ap_, int(n), float(churn), Path(sp)))
        except ImportError as e:
            emit({"map": m, "approach": ap_, "skipped": str(e)})
        return
    import pickle

    tmp = tempfile.TemporaryDirectory(prefix="vibe-smallmaps-")
    sp = Path(tmp.name) / "samples.pickle"
    samples = real_pool_values(a.db)
    sp.write_bytes(pickle.dumps(samples))
    rows = []
    # pparams change at most once per epoch (21,600 blocks on mainnet): 0.00005 per block
    plan = (("pools", 3000, (0.001, 0.01, 0.1, 1.0)), ("pparams", 31, (0.00005, 1.0)))
    for kind, n, churns in plan:
        for churn in churns:
            for approach in ("dict_copy", "dict_cow", "hamt"):
                r = run_child(Path(__file__), [kind, approach, str(n), str(churn), str(sp)])
                rows.append(r)
                print(r, flush=True)
    cp = Path(tmp.name) / "counts.pickle"
    cp.write_bytes(pickle.dumps(preview_delegator_counts(a.db)))
    # preview: ~0.002 stake delegations per block; the higher rates bound mainnet
    for churn in (0.002, 0.02, 0.2):
        for approach in ("dict_cow", "hamt"):
            r = run_child(
                Path(__file__), ["pool_delegators", approach, "3000", str(churn), str(cp)]
            )
            rows.append(r)
            print(r, flush=True)
    path = write_results(
        "small_maps", {"k": K, "blocks": BLOCKS, "pool_value_samples": len(samples), "rows": rows}
    )
    print(path)


if __name__ == "__main__":
    sys.exit(main())
