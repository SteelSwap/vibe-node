"""VNODE-18 / decision A3: disk-backed Mapping candidates for the large account maps.

Workload at mainnet scale, synthesised from the shapes of a real preview ledger state
(balances, deposits, pool and DRep delegation mix) and the real per-credential stake
held in its UTxO: about 1.3M accounts, 3k pools, 1.5k DReps, and an instant-stake map
(``InstantStake``: credential -> coin held in the UTxO).

Stores (all keyed by the 29-byte packed ``Credential``):

* ``dict``: today's in-RAM baseline (Python dicts of tuples), for comparison.
* ``sqlite``: stdlib sqlite3, WAL, ``synchronous=NORMAL`` (a commit is not fsynced;
  the WAL is fsynced at each checkpoint, so a power loss can drop the latest commits
  but never corrupts the file), ``WITHOUT ROWID`` tables, blob keys, 16 MiB page
  cache; stake distribution as one SQL ``GROUP BY``.
* ``sqlite_full``: the same with ``synchronous=FULL`` and ``fullfsync=ON`` (every commit
  durable on disk, macOS ``F_FULLFSYNC``; ``fullfsync`` is a no-op on Linux): the
  upper bound of a durable flush.
* ``sqlite_idx``: ``sqlite`` plus indexes on the delegation columns, so the pinned
  ledger's per-pool and per-DRep delegator sets (``spsDelegators``, ``drepDelegs``) can
  be read from the account rows instead of being held in RAM; adds the cost of
  reading one pool's delegators and of all delegator sets in key order (what writing
  the NES snapshot needs).
* ``arrow``: a sorted Arrow IPC file per map, memory-mapped (zero-copy numpy views),
  plus a small delta dict for writes since the last compaction; stake distribution
  vectorised in numpy; compaction (merge the delta into a new file) at the epoch
  boundary.
* ``lmdb``: reference only, run from a scratch interpreter (``--lmdb-python``); not a
  project dependency. Opened with ``sync=False, metasync=False`` (no fsync per commit).

Caches: each store is built by one process and measured by a fresh one, so the
database file is in the OS page cache (warm) for the reads. A cold read after a
reboot pays a disk read per page miss on top of the figures here.

Per store, in fresh interpreters: bulk build; then open, idle RSS, random point reads,
cert-like account writes and per-block instant-stake writes, the epoch-boundary stake
distribution (pool and DRep), and compaction. Every store must produce the same
distribution as the dict baseline (checked by digest).

Haskell: the stake distribution is ``stakeDistr`` / ``snapShot``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/Types.hs and
libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs: ``snapShotFromInstantStake``),
active stake = instant stake + reward balance, grouped by the account's pool.

Run::

    uv run --group benchmark python benchmarks/value_types/disk_maps.py --db <haskell db dir> [--lmdb-python <python with lmdb>]
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import os
import random
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from _common import PeakRss, emit, machine, rss_bytes, run_child, write_results

N_ACCOUNTS = 1_300_000
N_POOLS = 3_000
N_DREPS = 1_500
N_READS = int(os.environ.get("VIBE_BENCH_READS", 100_000))
N_ACCOUNT_WRITES = 20_000  # registrations, delegations, withdrawals, deregistrations
N_STAKE_WRITES = 100_000  # instant-stake changes (~1000 mainnet-sized blocks)
WRITES_PER_COMMIT = 100  # about one block's worth
# Changes older than k blocks can no longer roll back, so a disk store behind the
# LedgerDB's in-memory diffs can take them in large batches instead of once per block.
WRITES_PER_FLUSH = 10_000
SEED = 20261222

ACC_LEN = 29 + 8 + 8 + 28 + 1 + 28  # cred, balance, deposit, pool(0s = none), drep kind, drep
STK_LEN = 29 + 8


# -- dataset -------------------------------------------------------------------------


def load_shapes(db_arg: str | None) -> tuple[list[tuple], list[int]]:
    """Real account shapes (balance, deposit, pool-delegated, DRep kind) and real
    per-credential instant stake, from the snapshot's state and UTxO tables.
    """
    from _mempack import read_tx_out
    from _preview_db import db_path, iter_tables, latest_snapshot

    from vibe.cardano.serialization import legacy_cbor

    db = db_path(db_arg)
    snap = latest_snapshot(db)
    state = legacy_cbor.loads((snap / "state").read_bytes())
    dstate = state[1][0][-1][1][1][1][3][1][0][2]
    shapes = []
    for _cred, v in dstate[0][0].items():
        bal, dep = v[0][0] if v[0] else (0, 0)
        shapes.append((bal, dep, bool(v[2]), v[3][0][0] if v[3] else None))
    # real instant stake per staking credential, from the UTxO tables
    stake: dict[bytes, int] = defaultdict(int)
    for _k, v in iter_tables(snap):
        f = read_tx_out(v)
        if f.tag in (2, 3):
            stake[f.address[:29]] += f.coin
        elif len(f.address) == 57 and f.address[0] >> 4 in (0, 1, 2, 3):
            stake[bytes([1 if f.address[0] & 0x20 else 0]) + f.address[29:57]] += f.coin
    return shapes, [c for c in stake.values() if c > 0]


def synthesise(
    db_arg: str | None, path: Path, n_accounts: int, shapes_file: str | None = None
) -> dict:
    """Write the sorted account and instant-stake records; return the shape summary."""
    if shapes_file:  # shapes dumped on the host (the Linux container has no CBOR decoder)
        d = json.loads(Path(shapes_file).read_text())
        shapes, stakes = [tuple(x) for x in d["shapes"]], d["stakes"]
    else:
        shapes, stakes = load_shapes(db_arg)
    rng = random.Random(SEED)
    pools = sorted(rng.randbytes(28) for _ in range(N_POOLS))
    dreps = sorted(rng.randbytes(28) for _ in range(N_DREPS))
    creds = sorted({bytes([rng.random() < 0.155]) + rng.randbytes(28) for _ in range(n_accounts)})
    acc = bytearray()
    stk = bytearray()
    for c in creds:
        bal, dep, has_pool, drep = rng.choice(shapes)
        pool = rng.choice(pools) if has_pool else bytes(28)
        kind = 0xFF if drep is None else drep
        dh = rng.choice(dreps) if kind in (0, 1) else bytes(28)
        acc += (
            c + bal.to_bytes(8, "little") + dep.to_bytes(8, "little") + pool + bytes([kind]) + dh
        )
        if rng.random() < 0.8:  # most accounts also hold stake in the UTxO
            stk += c + rng.choice(stakes).to_bytes(8, "little")
    path.write_bytes(len(acc).to_bytes(8, "little") + bytes(acc) + bytes(stk))
    return {
        "accounts": len(creds),
        "instant_stake_entries": len(stk) // STK_LEN,
        "pools": N_POOLS,
        "dreps": N_DREPS,
        "shape_source_accounts": len(shapes),
        "shape_source_stake_credentials": len(stakes),
        "pool_delegated_fraction": round(sum(s[2] for s in shapes) / len(shapes), 3),
        "drep_delegated_fraction": round(sum(s[3] is not None for s in shapes) / len(shapes), 3),
    }


def load_records(path: Path) -> tuple[list[bytes], list[bytes]]:
    data = path.read_bytes()
    n = int.from_bytes(data[:8], "little")
    acc = [data[8 + i : 8 + i + ACC_LEN] for i in range(0, n, ACC_LEN)]
    stk = [data[8 + n + i : 8 + n + i + STK_LEN] for i in range(0, len(data) - 8 - n, STK_LEN)]
    del data
    return acc, stk


def split_acc(r: bytes) -> tuple:
    pool = r[45:73]
    kind = r[73]
    return (
        int.from_bytes(r[29:37], "little"),
        int.from_bytes(r[37:45], "little"),
        None if pool == bytes(28) else pool,
        None if kind == 0xFF else (kind, r[74:102] if kind in (0, 1) else None),
    )


def ops(acc_keys: list[bytes], stk_keys: list[bytes]) -> dict[str, list]:
    """The same deterministic reads and writes for every store."""
    rng = random.Random(SEED + 1)
    reads = [
        rng.choice(acc_keys) if rng.random() < 0.9 else bytes([0]) + rng.randbytes(28)
        for _ in range(N_READS)
    ]
    acc_w = []
    for _ in range(N_ACCOUNT_WRITES):
        r = rng.random()
        if r < 0.1:  # registration of a new credential
            k = bytes([0]) + rng.randbytes(28)
            acc_w.append(("put", k, (0, 2_000_000, None, None)))
        elif r < 0.15:  # deregistration
            acc_w.append(("del", rng.choice(acc_keys), None))
        else:  # delegation change or withdrawal: rewrite an existing account
            acc_w.append(("upd", rng.choice(acc_keys), rng.random()))
    stk_w = [(rng.choice(stk_keys), rng.randrange(1, 10**12)) for _ in range(N_STAKE_WRITES)]
    return {"reads": reads, "acc_writes": acc_w, "stk_writes": stk_w}


def apply_upd(cur: tuple, x: float, pools: list[bytes]) -> tuple:
    bal, dep, pool, drep = cur
    if x < 0.5:  # withdrawal: balance to zero
        return (0, dep, pool, drep)
    return (bal, dep, pools[int(x * 1e6) % len(pools)], drep)  # re-delegation


def digest(pool_d: dict, drep_d: dict) -> str:
    h = hashlib.sha256()
    for k in sorted(pool_d):
        h.update(k + pool_d[k].to_bytes(16, "little"))
    for k in sorted(drep_d, key=repr):
        h.update(repr(k).encode() + drep_d[k].to_bytes(16, "little"))
    return h.hexdigest()[:16]


def pool_ids() -> list[bytes]:
    rng = random.Random(SEED)
    return sorted(rng.randbytes(28) for _ in range(N_POOLS))


# -- stores --------------------------------------------------------------------------


class DictStore:
    """Baseline: everything in RAM as Python objects."""

    def __init__(self, acc: list[bytes], stk: list[bytes]):
        self.acc = {r[:29]: split_acc(r) for r in acc}
        self.stk = {r[:29]: int.from_bytes(r[29:37], "little") for r in stk}

    def get(self, k):
        return self.acc.get(k)

    def put(self, k, v):
        self.acc[k] = v

    def delete(self, k):
        self.acc.pop(k, None)

    def set_stake(self, k, c):
        self.stk[k] = c

    def commit(self):
        pass

    def distribution(self):
        pd: dict = defaultdict(int)
        dd: dict = defaultdict(int)
        stk = self.stk
        for k, (bal, _dep, pool, drep) in self.acc.items():
            s = bal + stk.get(k, 0)
            if pool is not None:
                pd[pool] += s
            if drep is not None:
                dd[drep] += s
        return dict(pd), dict(dd)

    def compact(self):
        pass


class SqliteStore:
    def __init__(self, path: Path, build: tuple | None = None, mode: str = "normal"):
        import sqlite3

        self.mode = mode
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        if mode == "full":
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA fullfsync=ON")
        else:
            self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.execute("PRAGMA cache_size=-16384")  # 16 MiB page cache
        if build is not None:
            acc, stk = build
            self.db.execute(
                "CREATE TABLE acc (cred BLOB PRIMARY KEY, balance INTEGER, deposit INTEGER,"
                " pool BLOB, drep_kind INTEGER, drep BLOB) WITHOUT ROWID"
            )
            self.db.execute("CREATE TABLE stk (cred BLOB PRIMARY KEY, coin INTEGER) WITHOUT ROWID")
            self.db.execute("BEGIN")
            self.db.executemany(
                "INSERT INTO acc VALUES (?,?,?,?,?,?)",
                ((r[:29], *self._row(split_acc(r))) for r in acc),
            )
            self.db.executemany(
                "INSERT INTO stk VALUES (?,?)",
                ((r[:29], int.from_bytes(r[29:37], "little")) for r in stk),
            )
            if mode == "idx":
                self.db.execute("CREATE INDEX acc_pool ON acc(pool) WHERE pool IS NOT NULL")
                self.db.execute(
                    "CREATE INDEX acc_drep ON acc(drep_kind, drep) WHERE drep_kind IS NOT NULL"
                )
            self.db.execute("COMMIT")
        self.db.execute("BEGIN")

    @staticmethod
    def _row(v):
        bal, dep, pool, drep = v
        return (
            bal,
            dep,
            pool,
            None if drep is None else drep[0],
            None if drep is None else drep[1],
        )

    def get(self, k):
        r = self.db.execute(
            "SELECT balance, deposit, pool, drep_kind, drep FROM acc WHERE cred=?", (k,)
        ).fetchone()
        if r is None:
            return None
        return (r[0], r[1], r[2], None if r[3] is None else (r[3], r[4]))

    def put(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO acc VALUES (?,?,?,?,?,?)", (k, *self._row(v)))

    def delete(self, k):
        self.db.execute("DELETE FROM acc WHERE cred=?", (k,))

    def set_stake(self, k, c):
        self.db.execute("INSERT OR REPLACE INTO stk VALUES (?,?)", (k, c))

    def set_stakes(self, batch):
        self.db.executemany("INSERT OR REPLACE INTO stk VALUES (?,?)", batch)

    def commit(self):
        self.db.execute("COMMIT")
        self.db.execute("BEGIN")

    def distribution(self):
        join = "FROM acc a LEFT JOIN stk s ON s.cred = a.cred"
        total = "SUM(a.balance + COALESCE(s.coin, 0))"
        pd = dict(
            self.db.execute(
                f"SELECT a.pool, {total} {join} WHERE a.pool IS NOT NULL GROUP BY a.pool"
            )
        )
        dd = {
            (k, h): v
            for k, h, v in self.db.execute(
                f"SELECT a.drep_kind, a.drep, {total} {join}"
                " WHERE a.drep_kind IS NOT NULL GROUP BY a.drep_kind, a.drep"
            )
        }
        return pd, dd

    def compact(self):
        self.commit()
        self.db.execute("COMMIT")
        self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.db.execute("BEGIN")

    def delegators(self, pool: bytes) -> list[bytes]:
        """``spsDelegators`` of one pool, from the account rows (``sqlite_idx``)."""
        return [r[0] for r in self.db.execute("SELECT cred FROM acc WHERE pool=?", (pool,))]

    def all_delegator_sets(self) -> int:
        """Every pool's delegator set in key order (NES snapshot write); returns the rows."""
        n = 0
        for _ in self.db.execute(
            "SELECT pool, cred FROM acc WHERE pool IS NOT NULL ORDER BY pool, cred"
        ):
            n += 1
        return n


class ArrowStore:
    """Sorted, memory-mapped Arrow IPC files plus a delta dict per map."""

    def __init__(self, path: Path, build: tuple | None = None):
        import numpy as np
        import pyarrow as pa

        self.np, self.pa, self.dir = np, pa, path
        path.mkdir(exist_ok=True)
        if build is not None:
            acc, stk = build
            self._write("acc", self._acc_columns(acc))
            self._write("stk", self._stk_columns(stk))
        self._open()
        self.acc_delta: dict[bytes, tuple | None] = {}
        self.stk_delta: dict[bytes, int] = {}

    def _acc_columns(self, recs: list[bytes]) -> dict:
        np = self.np
        buf = np.frombuffer(b"".join(recs), dtype=np.uint8).reshape(-1, ACC_LEN)
        return {
            "cred": buf[:, 0:29].copy().view("S29").ravel(),
            "balance": buf[:, 29:37].copy().view("<u8").ravel(),
            "deposit": buf[:, 37:45].copy().view("<u8").ravel(),
            "pool": buf[:, 45:73].copy().view("S28").ravel(),
            "drep_kind": buf[:, 73].copy(),
            "drep": buf[:, 74:102].copy().view("S28").ravel(),
        }

    def _stk_columns(self, recs: list[bytes]) -> dict:
        np = self.np
        buf = np.frombuffer(b"".join(recs), dtype=np.uint8).reshape(-1, STK_LEN)
        return {
            "cred": buf[:, 0:29].copy().view("S29").ravel(),
            "coin": buf[:, 29:37].copy().view("<u8").ravel(),
        }

    def _write(self, name: str, cols: dict) -> None:
        pa = self.pa
        arrays, fields = [], []
        for k, v in cols.items():
            if v.dtype.kind == "S":
                w = v.dtype.itemsize
                arr = pa.FixedSizeBinaryArray.from_buffers(
                    pa.binary(w), len(v), [None, pa.py_buffer(v.tobytes())]
                )
            else:
                arr = pa.array(v)
            arrays.append(arr)
            fields.append(k)
        table = pa.Table.from_arrays(arrays, names=fields)
        tmp = self.dir / f"{name}.arrow.tmp"
        with pa.OSFile(str(tmp), "wb") as sink, pa.ipc.new_file(sink, table.schema) as w:
            w.write_table(table, max_chunksize=len(table) or 1)
        os.replace(tmp, self.dir / f"{name}.arrow")

    def _cols(self, name: str) -> dict:
        np, pa = self.np, self.pa
        src = pa.memory_map(str(self.dir / f"{name}.arrow"), "r")
        t = pa.ipc.open_file(src).read_all()
        out = {}
        for f in t.schema:
            chunk = t.column(f.name).chunk(0)
            if pa.types.is_fixed_size_binary(f.type):
                w = f.type.byte_width
                out[f.name] = np.frombuffer(chunk.buffers()[1], dtype=f"S{w}", count=len(chunk))
            else:
                out[f.name] = chunk.to_numpy(zero_copy_only=True)
        return out

    def _open(self) -> None:
        self.acc = self._cols("acc")
        self.stk = self._cols("stk")

    def _base_get(self, k: bytes):
        c = self.acc["cred"]
        i = int(self.np.searchsorted(c, k))
        # numpy strips trailing NULs from an S element: compare on the stripped key
        if i < len(c) and c[i] == k.rstrip(b"\0"):
            return i
        return None

    def get(self, k):
        if k in self.acc_delta:
            return self.acc_delta[k]
        i = self._base_get(k)
        if i is None:
            return None
        a = self.acc
        pool = a["pool"][i]
        kind = int(a["drep_kind"][i])
        return (
            int(a["balance"][i]),
            int(a["deposit"][i]),
            None if pool == b"" else bytes(pool).ljust(28, b"\0"),
            None
            if kind == 0xFF
            else (kind, bytes(a["drep"][i]).ljust(28, b"\0") if kind in (0, 1) else None),
        )

    def put(self, k, v):
        self.acc_delta[k] = v

    def delete(self, k):
        self.acc_delta[k] = None

    def set_stake(self, k, c):
        self.stk_delta[k] = c

    def commit(self):
        pass  # deltas are the k-state diffs; durability comes from the LedgerDB snapshot

    def distribution(self):
        np = self.np
        a, s = self.acc, self.stk
        # instant stake per account: base column, joined by sorted credential
        pos = np.searchsorted(s["cred"], a["cred"])
        pos_c = np.minimum(pos, len(s["cred"]) - 1)
        hit = s["cred"][pos_c] == a["cred"]
        stake = a["balance"].astype(np.uint64) + np.where(hit, s["coin"][pos_c], 0).astype(
            np.uint64
        )
        if self.stk_delta:
            dk = np.array(list(self.stk_delta), dtype="S29")
            dv = np.array(list(self.stk_delta.values()), dtype=np.uint64)
            ai = np.searchsorted(a["cred"], dk)
            ai_c = np.minimum(ai, len(a["cred"]) - 1)
            ok = a["cred"][ai_c] == dk
            old = np.where(hit, s["coin"][pos_c], 0).astype(np.uint64)
            stake[ai_c[ok]] += dv[ok] - old[ai_c[ok]]
        live = np.ones(len(stake), dtype=bool)
        if self.acc_delta:
            dk = np.array(list(self.acc_delta), dtype="S29")
            ai = np.searchsorted(a["cred"], dk)
            ai_c = np.minimum(ai, len(a["cred"]) - 1)
            live[ai_c[a["cred"][ai_c] == dk]] = False  # overridden rows come from the delta
        pd = self._group(a["pool"], stake, live & (a["pool"] != b""))
        dk_ = a["drep_kind"]
        dd_keys = np.where(np.isin(dk_, (0, 1)), a["drep"], b"")
        dd = {}
        for kind in (0, 1, 2, 3):
            sel = live & (dk_ == kind)
            if kind in (0, 1):
                for h, v in self._group(dd_keys, stake, sel).items():
                    dd[(kind, h)] = v
            elif sel.any():
                dd[(kind, None)] = int(stake[sel].sum())
        pd = defaultdict(int, pd)
        dd = defaultdict(int, dd)
        for k, v in self.acc_delta.items():
            if v is None:
                continue
            bal, _dep, pool, drep = v
            sv = bal + self.stk_delta.get(k, self._base_stake(k))
            if pool is not None:
                pd[pool] += sv
            if drep is not None:
                dd[drep] += sv
        return {k: v for k, v in pd.items() if v or k}, dict(dd)

    def _base_stake(self, k):
        c = self.stk["cred"]
        i = int(self.np.searchsorted(c, k))
        return int(self.stk["coin"][i]) if i < len(c) and c[i] == k.rstrip(b"\0") else 0

    def _group(self, keys, values, mask) -> dict:
        np = self.np
        k = keys[mask]
        v = values[mask]
        if not len(k):
            return {}
        order = np.argsort(k, kind="stable")
        k, v = k[order], v[order]
        starts = np.flatnonzero(np.r_[True, k[1:] != k[:-1]])
        sums = np.add.reduceat(v, starts)
        return {bytes(k[i]).ljust(28, b"\0"): int(s) for i, s in zip(starts, sums, strict=True)}

    def compact(self):
        """Merge the deltas into new sorted files (the epoch-boundary rewrite)."""
        np = self.np
        a = {k: np.array(v) for k, v in self.acc.items()}
        keep = np.ones(len(a["cred"]), dtype=bool)
        new = []
        for k, v in self.acc_delta.items():
            i = self._base_get(k)
            if i is not None:
                keep[i] = False
            if v is not None:
                bal, dep, pool, drep = v
                kind = 0xFF if drep is None else drep[0]
                new.append(
                    k
                    + bal.to_bytes(8, "little")
                    + dep.to_bytes(8, "little")
                    + (pool or bytes(28))
                    + bytes([kind])
                    + (drep[1] if drep and drep[1] else bytes(28))
                )
        cols = {k: v[keep] for k, v in a.items()}
        if new:
            add = self._acc_columns(new)
            cols = {k: np.concatenate([cols[k], add[k]]) for k in cols}
        order = np.argsort(cols["cred"], kind="stable")
        self._write("acc", {k: v[order] for k, v in cols.items()})
        s = {k: np.array(v) for k, v in self.stk.items()}
        if self.stk_delta:
            dk = np.array(list(self.stk_delta), dtype="S29")
            dv = np.array(list(self.stk_delta.values()), dtype=np.uint64)
            pos = np.searchsorted(s["cred"], dk)
            pc = np.minimum(pos, len(s["cred"]) - 1)
            hit = s["cred"][pc] == dk
            s["coin"][pc[hit]] = dv[hit]
            if (~hit).any():
                s = {
                    "cred": np.concatenate([s["cred"], dk[~hit]]),
                    "coin": np.concatenate([s["coin"], dv[~hit]]),
                }
                o = np.argsort(s["cred"], kind="stable")
                s = {k: v[o] for k, v in s.items()}
        self._write("stk", s)
        del a, s, cols
        self.acc_delta, self.stk_delta = {}, {}
        self._open()


class LmdbStore:
    def __init__(self, path: Path, build: tuple | None = None):
        import lmdb

        self.env = lmdb.open(str(path), map_size=8 << 30, max_dbs=2, sync=False, metasync=False)
        self.acc = self.env.open_db(b"acc")
        self.stk = self.env.open_db(b"stk")
        if build is not None:
            acc, stk = build
            with self.env.begin(write=True) as t:
                for r in acc:
                    t.put(r[:29], r[29:], db=self.acc, append=True)
                for r in stk:
                    t.put(r[:29], r[29:], db=self.stk, append=True)
        self.txn = self.env.begin(write=True)

    def get(self, k):
        v = self.txn.get(k, db=self.acc)
        return None if v is None else split_acc(k + v)

    def put(self, k, v):
        bal, dep, pool, drep = v
        kind = 0xFF if drep is None else drep[0]
        self.txn.put(
            k,
            bal.to_bytes(8, "little")
            + dep.to_bytes(8, "little")
            + (pool or bytes(28))
            + bytes([kind])
            + (drep[1] if drep and drep[1] else bytes(28)),
            db=self.acc,
        )

    def delete(self, k):
        self.txn.delete(k, db=self.acc)

    def set_stake(self, k, c):
        self.txn.put(k, c.to_bytes(8, "little"), db=self.stk)

    def set_stakes(self, batch):
        self.txn.cursor(db=self.stk).putmulti([(k, c.to_bytes(8, "little")) for k, c in batch])

    def commit(self):
        self.txn.commit()
        self.txn = self.env.begin(write=True)

    def distribution(self):
        pd: dict = defaultdict(int)
        dd: dict = defaultdict(int)
        sget = self.txn.get
        for k, v in self.txn.cursor(db=self.acc):
            bal, _dep, pool, drep = split_acc(k + v)
            sv = sget(k, db=self.stk)
            s = bal + (int.from_bytes(sv, "little") if sv else 0)
            if pool is not None:
                pd[pool] += s
            if drep is not None:
                dd[drep] += s
        return dict(pd), dict(dd)

    def compact(self):
        self.commit()
        self.env.sync(True)


def _preimport(store: str) -> None:
    if store.startswith("sqlite"):
        import sqlite3  # noqa: F401
    elif store == "arrow":
        import numpy  # noqa: F401
        import pyarrow  # noqa: F401
        import pyarrow.ipc  # noqa: F401
    elif store == "lmdb":
        import lmdb  # noqa: F401


def _make(store: str, path: Path, build=None):
    if store.startswith("sqlite"):
        mode = {"sqlite": "normal", "sqlite_full": "full", "sqlite_idx": "idx"}[store]
        return SqliteStore(path / "acc.sqlite", build, mode)
    if store == "arrow":
        return ArrowStore(path / "arrow", build)
    if store == "lmdb":
        return LmdbStore(path / "lmdb", build)
    raise ValueError(store)


K = 2160


def diff_layer(writes_per_block: int) -> dict:
    """RAM held by the last k blocks' instant-stake diffs in front of a disk store:
    one dict per block of fresh packed-credential keys to coin, as the LedgerDB keeps
    them until they are older than k and can be flushed.
    """
    import tracemalloc
    from collections import deque

    rng = random.Random(SEED + 2)
    gc.collect()
    tracemalloc.start()
    blocks: deque = deque(maxlen=K)
    for _ in range(K):
        blocks.append(
            {
                bytes([0]) + rng.randbytes(28): rng.randrange(10**6, 10**13)
                for _ in range(writes_per_block)
            }
        )
    snap = tracemalloc.take_snapshot()
    tracemalloc.stop()
    fp = sum((t.size + 15) & ~15 for t in snap.traces)
    n = K * writes_per_block
    return {
        "writes_per_block": writes_per_block,
        "entries": n,
        "footprint_mb": round(fp / 2**20, 1),
        "bytes_per_entry": round(fp / n, 1),
    }


def _split(res: dict, label: str) -> None:
    """On Linux, this process's RssAnon/RssFile and the cgroup's anon/file split (MB)."""
    if sys.platform != "linux":
        return
    from _linuxmem import cgroup_memory, proc_status

    res.setdefault("linux_mem", {})[label] = {**proc_status(), "cgroup": cgroup_memory()}


def child(store: str, phase: str, data: Path, work: Path) -> dict:
    if store == "difflayer":
        return {"store": store, "rows": [diff_layer(int(w)) for w in phase.split(",")]}
    res: dict[str, Any] = {"store": store, "phase": phase}
    if phase == "build":
        acc, stk = load_records(data)
        t0 = time.perf_counter()
        s = _make(store, work, (acc, stk))
        if hasattr(s, "commit"):
            s.commit()
        res["build_s"] = round(time.perf_counter() - t0, 2)
        size = sum(f.stat().st_size for f in work.rglob("*") if f.is_file())
        res["disk_mb"] = round(size / 2**20, 1)
        return res
    gc.collect()
    r_imp = rss_bytes()
    _preimport(store)  # the node loads these anyway (A1 uses Arrow); not the store's cost
    res["library_import_mb"] = round((rss_bytes() - r_imp) / 2**20, 1)
    res["rss_start_mb"] = round(rss_bytes() / 2**20, 1)
    acc, stk = load_records(data)  # the same keys and ops for every store
    o = ops([r[:29] for r in acc], [r[:29] for r in stk])
    if store == "dict":
        gc.collect()
        r_base = rss_bytes()
        t0 = time.perf_counter()
        s: Any = DictStore(acc, stk)
        res["open_s"] = round(time.perf_counter() - t0, 2)
        gc.collect()
        res["rss_idle_mb"] = round((rss_bytes() - r_base) / 2**20, 1)
        del acc, stk
        gc.collect()
        r_base = rss_bytes() - int(res["rss_idle_mb"] * 2**20)
    else:
        del acc, stk
        gc.collect()
        r_base = rss_bytes()
        _split(res, "baseline")
        t0 = time.perf_counter()
        s = _make(store, work)
        res["open_s"] = round(time.perf_counter() - t0, 2)
        gc.collect()
        res["rss_idle_mb"] = round((rss_bytes() - r_base) / 2**20, 1)
        _split(res, "idle")
    r_ops = r_base
    pools = pool_ids()

    t0 = time.perf_counter_ns()
    for k in o["reads"]:
        s.get(k)
    res["point_read_us"] = round((time.perf_counter_ns() - t0) / len(o["reads"]) / 1000, 2)
    res["rss_after_reads_mb"] = round((rss_bytes() - r_ops) / 2**20, 1)
    _split(res, "after_reads")

    t0 = time.perf_counter_ns()
    n = 0
    for op, k, x in o["acc_writes"]:
        if op == "put":
            s.put(k, x)
        elif op == "del":
            s.delete(k)
        else:
            cur = s.get(k)
            if cur is not None:
                s.put(k, apply_upd(cur, x, pools))
        n += 1
        if n % WRITES_PER_COMMIT == 0:
            s.commit()
    s.commit()
    res["account_write_us"] = round((time.perf_counter_ns() - t0) / len(o["acc_writes"]) / 1000, 2)
    t0 = time.perf_counter_ns()
    for i, (k, c) in enumerate(o["stk_writes"]):
        s.set_stake(k, c)
        if i % WRITES_PER_COMMIT == 0:
            s.commit()
    s.commit()
    res["stake_write_us"] = round((time.perf_counter_ns() - t0) / len(o["stk_writes"]) / 1000, 2)
    # the same writes again, one batch per block (what a block's apply would hand over)
    sw = o["stk_writes"]
    for label, per_commit in (("batched", WRITES_PER_COMMIT), ("flushed", WRITES_PER_FLUSH)):
        t0 = time.perf_counter_ns()
        for i in range(0, len(sw), WRITES_PER_COMMIT):
            batch = sw[i : i + WRITES_PER_COMMIT]
            if hasattr(s, "set_stakes"):
                s.set_stakes(batch)
            else:
                for k, c in batch:
                    s.set_stake(k, c)
            if (i + WRITES_PER_COMMIT) % per_commit == 0:
                s.commit()
        s.commit()
        res[f"stake_write_{label}_us"] = round((time.perf_counter_ns() - t0) / len(sw) / 1000, 2)
    gc.collect()  # the op lists stay alive: every RSS figure is over the same baseline
    res["rss_after_writes_mb"] = round((rss_bytes() - r_ops) / 2**20, 1)
    _split(res, "after_writes")
    peak_split = None
    if sys.platform == "linux":
        from _linuxmem import PeakProc

        peak_split = PeakProc().__enter__()
    with PeakRss() as pk:
        t0 = time.perf_counter()
        pd, dd = s.distribution()
        res["stake_distribution_s"] = round(time.perf_counter() - t0, 2)
    res["peak_rss_during_scan_mb"] = round((pk.peak - r_ops) / 2**20, 1)
    if peak_split is not None:
        peak_split.__exit__(None, None, None)
        res.setdefault("linux_mem", {})["peak_during_distribution"] = peak_split.peak
    _split(res, "after_distribution")
    res["pools_with_stake"] = len(pd)
    res["drep_entries"] = len(dd)
    res["digest"] = digest(pd, dd)
    if getattr(s, "mode", None) == "idx":
        top = sorted(pd, key=pd.get, reverse=True)[:10]
        t0 = time.perf_counter()
        sizes = [len(s.delegators(p)) for p in top]
        res["delegators_of_largest_pool_ms"] = round((time.perf_counter() - t0) / 10 * 1000, 1)
        res["largest_pool_delegators_mean"] = round(sum(sizes) / 10)
        t0 = time.perf_counter()
        res["all_delegator_rows"] = s.all_delegator_sets()
        res["all_delegator_sets_s"] = round(time.perf_counter() - t0, 2)
    del pd, dd
    gc.collect()
    t0 = time.perf_counter()
    s.compact()
    res["compaction_s"] = round(time.perf_counter() - t0, 2)
    t0 = time.perf_counter()
    pd, dd = s.distribution()
    res["stake_distribution_after_compaction_s"] = round(time.perf_counter() - t0, 2)
    res["digest_after_compaction"] = digest(pd, dd)
    del pd, dd
    gc.collect()
    res["rss_end_mb"] = round((rss_bytes() - r_ops) / 2**20, 1)
    _split(res, "end")
    res["note"] = "RSS figures (MB) are deltas over the process holding only the op lists"
    return res


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db")
    ap.add_argument("--accounts", type=int, default=N_ACCOUNTS)
    ap.add_argument("--stores", default="dict,sqlite,sqlite_full,sqlite_idx,arrow,lmdb")
    ap.add_argument("--lmdb-python", help="interpreter with lmdb installed (reference row)")
    ap.add_argument("--child", nargs=4, metavar=("STORE", "PHASE", "DATA", "WORKDIR"))
    ap.add_argument("--dump-shapes", help="write the real shapes to this file and exit (host)")
    ap.add_argument("--shapes", help="synthesise from a --dump-shapes file (no --db needed)")
    ap.add_argument("--results-path", help="write the results here, not results/disk_maps.json")
    ap.add_argument("--no-difflayer", action="store_true")
    a = ap.parse_args()
    if a.child:
        store, phase, data, work = a.child
        emit(child(store, phase, Path(data), Path(work)))
        return
    if a.dump_shapes:
        shapes, stakes = load_shapes(a.db)
        Path(a.dump_shapes).write_text(json.dumps({"shapes": shapes, "stakes": stakes}))
        return
    tmp = tempfile.TemporaryDirectory(prefix="vibe-diskmap-")
    data = Path(tmp.name) / "records.bin"
    shape = synthesise(a.db, data, a.accounts, a.shapes)
    print("dataset:", shape, flush=True)
    rows = []
    for store in a.stores.split(","):
        py = a.lmdb_python if store == "lmdb" else None
        if store == "lmdb" and not py:
            try:
                import lmdb  # noqa: F401
            except ImportError:
                rows.append({"store": "lmdb", "skipped": "lmdb not installed; pass --lmdb-python"})
                continue
        work = Path(tmp.name) / store
        work.mkdir()
        row: dict[str, Any] = {"store": store}
        if store != "dict":
            row.update(
                run_child(Path(__file__), [store, "build", str(data), str(work)], python=py)
            )
        row.update(run_child(Path(__file__), [store, "run", str(data), str(work)], python=py))
        row.pop("phase", None)
        rows.append(row)
        print(row, flush=True)
    dl: dict = {}
    if not a.no_difflayer:
        # preview's measured ~6 instant-stake changes per block, and a mainnet-sized 100
        dl = run_child(Path(__file__), ["difflayer", "6,100", str(data), str(tmp.name)])
        print("diff layer:", dl, flush=True)
    base = next((r.get("digest") for r in rows if r["store"] == "dict"), None)
    if base is None:  # no dict row: compare the stores with each other
        base = next((r.get("digest") for r in rows if "digest" in r), None)
    for r in rows:
        if "digest" in r:
            r["matches_dict_baseline"] = (
                r["digest"] == base and r["digest_after_compaction"] == base
            )
    payload = {"dataset": shape, "rows": rows, "diff_layer": dl.get("rows", dl)}
    if a.results_path:
        Path(a.results_path).write_text(
            json.dumps({"benchmark": "disk_maps", "machine": machine(), **payload}) + "\n"
        )
        print(a.results_path)
        return
    path = write_results("disk_maps", payload)
    print(path)


if __name__ == "__main__":
    sys.exit(main())
