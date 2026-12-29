"""Delegator sets in the VNODE-18 store: separate tables (as #200) or partial indexes.

Haskell keeps each pool's delegators (``spsDelegators``, StakePool.hs:182) and each
DRep's (``drepDelegs``, DRep.hs:166-172) as sets inside the pool and DRep records, next
to the account's own pool and DRep delegation (Account.hs:92-172). The store of PR #200
writes both: the account row's ``pool``/``drep`` columns, and the
``pool_delegators``/``drep_delegators`` tables of ``(owner, member)`` rows
(``WITHOUT ROWID``, primary key ``(owner, member)``). This benchmark compares that
with deriving the sets from the account rows through partial indexes:

* ``tables`` (#200's schema, from ``vibe.cardano.ledger.state_store.rows``);
* ``index``: the same account table, no set tables, plus
  ``CREATE INDEX ... (pool) WHERE pool IS NOT NULL`` and
  ``CREATE INDEX ... (drep) WHERE drep < x'02'`` (DRep credentials only: abstain and
  no-confidence have no delegator set). ``WITHOUT ROWID`` index entries carry the
  primary key, so an index range is a pool's (or DRep's) delegators in key order;
* ``index_late``: the same indexes created after the rows are inserted (as a snapshot
  load could), so their pages are laid out in order (``index`` grows them row by row).

Measured on both, at 1.3 M accounts with skewed per-pool and per-DRep sizes (the
preview ledger's real distribution, quantile-mapped to 3,000 pools and 1,000 DReps;
``preview_delegation_skew.json``, written by ``--dump-skew``):

* build time and disk size (``dbstat`` per table and index);
* per-block write cost, flushed as #200 flushes (100 blocks per transaction, WAL,
  ``synchronous=FULL``): delegation changes (account row and both sets) and
  balance-only writes, each with ``INSERT OR REPLACE`` of whole rows (what #200's
  flush does: SQLite deletes and reinserts the row, so every index entry of it is
  rewritten) and with an ``UPDATE`` of the changed columns only (an index whose column
  did not change is not touched); plus the epoch-boundary reward write (every
  delegating account's balance, one transaction);
* one pool's and one DRep's set read (all of them, the largest, the count);
* the full ordered read the ``NewEpochState`` encoder needs: every pool's and DRep's
  set in Haskell ``Ord``, encoded with the node's credential encoder; the bytes are
  compared with ``encode_set`` over the same sets held in memory (for the indexes the
  DRep sets three ways: one query per DRep, one index scan, which is not in ``Ord``, and
  two range scans, script DReps then key-hash DReps, which are);
* the epoch stake-distribution query of ``state_store/ledger.py`` with
  ``EXPLAIN QUERY PLAN`` and its time, cold and warm; for ``index`` also with the
  partial index ruled out (``+a.pool IS NOT NULL``; ``NOT INDEXED``).

Usage (the numbers in docs/development/subsystems/ledger.md come from the Linux
container, ``linux/run_linux.py``)::

    python benchmarks/state_store/delegator_sets.py --accounts 1300000 --work DIR --out FILE
    python benchmarks/state_store/delegator_sets.py --dump-skew HASKELL_DB_DIR  # host only

Nothing about the machine is recorded: interpreter and SQLite versions only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import random
import sqlite3
import statistics
import sys
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKEW_FILE = HERE / "preview_delegation_skew.json"
N_POOLS, N_DREPS = 3000, 1000
BLOCKS_PER_FLUSH = 100
DELEG_PER_BLOCK = 10
BALANCE_PER_BLOCK = 10
FLUSHES = 15

ACC, IST, DREPS = "conway_accounts", "instant_stake", "dreps"
POOL_SET, DREP_SET = "pool_delegators", "drep_delegators"
IDX_POOL, IDX_DREP = "conway_accounts_pool", "conway_accounts_drep"
DREP_CRED = "drep < x'02'"  # the partial index's WHERE: a DRep credential, not abstain/NC


# -- the preview ledger's per-pool and per-DRep delegator counts ----------------------


def dump_skew(db: Path) -> None:
    """Per-pool and per-DRep delegator counts of the newest preview ledger snapshot.

    Reads ``ledger/<slot>/state`` of a Haskell node database (read only) with cbor2 and
    writes only the sorted counts and the snapshot's slot to ``SKEW_FILE``.
    """
    import cbor2

    snaps = sorted(
        (p for p in (db / "ledger").iterdir() if p.name.isdigit()), key=lambda p: int(p.name)
    )
    snap = snaps[-1]
    state = cbor2.loads((snap / "state").read_bytes())
    # ExtLedgerState -> ... -> DState accounts (layout as benchmarks/value_types/disk_maps.py)
    accounts = state[1][0][-1][1][1][1][3][1][0][2][0][0]
    pools: dict[bytes, int] = {}
    dreps: dict[bytes, int] = {}
    special = 0
    for v in accounts.values():
        if v[2]:
            p = bytes(v[2][0] if isinstance(v[2], list) else v[2])
            pools[p] = pools.get(p, 0) + 1
        if v[3]:
            d = v[3][0]
            if d[0] in (0, 1):  # DRepKeyHash / DRepScriptHash
                k = bytes([d[0]]) + bytes(d[1])
                dreps[k] = dreps.get(k, 0) + 1
            else:
                special += 1
    SKEW_FILE.write_text(
        json.dumps(
            {
                "source": "Haskell node preview ledger snapshot (state file), slot " + snap.name,
                "accounts": len(accounts),
                "pool_delegators_per_pool": sorted(pools.values(), reverse=True),
                "drep_delegators_per_drep": sorted(dreps.values(), reverse=True),
                "abstain_or_no_confidence": special,
            },
            indent=1,
        )
        + "\n"
    )
    print(f"wrote {SKEW_FILE.name}: {len(pools)} pools, {len(dreps)} DReps")


def skew_sizes(counts: list[int], n_owners: int, total: int) -> list[int]:
    """``n_owners`` sizes summing to ``total`` with the shape of ``counts``.

    Quantile mapping: owner ``i`` of ``n_owners`` takes the count at the same rank in
    ``counts`` (sorted, descending; linear interpolation), then all are scaled to
    ``total`` (largest remainders get the rounding), at least 1 each.
    """
    c = sorted(counts, reverse=True)
    m = len(c)
    raw = []
    for i in range(n_owners):
        x = i * (m - 1) / max(n_owners - 1, 1)
        lo = int(x)
        hi = min(lo + 1, m - 1)
        raw.append(c[lo] + (c[hi] - c[lo]) * (x - lo))
    s = sum(raw)
    scaled = [max(1.0, r * total / s) for r in raw]
    sizes = [int(x) for x in scaled]
    rest = total - sum(sizes)
    order = sorted(range(n_owners), key=lambda i: scaled[i] - sizes[i], reverse=True)
    for i in order[: max(rest, 0)]:
        sizes[i] += 1
    return sizes


# -- dataset ---------------------------------------------------------------------------


class Data:
    """The synthetic state: accounts (sorted by key), pools, DReps, instant stake."""

    def __init__(self, n_accounts: int, skew: dict) -> None:
        rng = random.Random(1300)
        keys = sorted(
            (b"\x00" if i % 10 == 0 else b"\x01") + rng.randbytes(28) for i in range(n_accounts)
        )
        self.pools = sorted(rng.randbytes(28) for _ in range(N_POOLS))
        # DRep credentials (dreps table key, cred_key form) and their delegation blob
        # (rows._drep_blob: 0 = key hash, 1 = script hash): one in ten a script DRep
        self.dreps = sorted(
            (b"\x00" if i % 10 == 0 else b"\x01") + rng.randbytes(28) for i in range(N_DREPS)
        )
        order = list(range(n_accounts))
        rng.shuffle(order)
        delegating = [i for i in order if i % 20]  # 95 % delegate to a pool (as #200)
        pool_of: list[bytes | None] = [None] * n_accounts
        sizes = skew_sizes(skew["pool_delegators_per_pool"], N_POOLS, len(delegating))
        rng.shuffle(sizes)  # which pool id gets which size
        at = 0
        for p, n in zip(self.pools, sizes, strict=True):
            for i in delegating[at : at + n]:
                pool_of[i] = p
            at += n
        rng.shuffle(order)
        voting = [i for i in order if i % 5 < 3]  # 60 % delegate to a DRep (as #200)
        drep_of: list[bytes | None] = [None] * n_accounts
        to_cred = []
        for i in voting:
            if i % 50 == 0:  # 2 % of those: always abstain
                drep_of[i] = b"\x02"
            else:
                to_cred.append(i)
        dsizes = skew_sizes(skew["drep_delegators_per_drep"], N_DREPS, len(to_cred))
        rng.shuffle(dsizes)
        at = 0
        for d, n in zip(self.dreps, dsizes, strict=True):
            blob = drep_blob(d)
            for i in to_cred[at : at + n]:
                drep_of[i] = blob
            at += n
        self.accounts = [
            (k, rng.randrange(10**9), 2_000_000, pool_of[i], drep_of[i])
            for i, k in enumerate(keys)
        ]
        self.stake = [(k, rng.randrange(1, 10**12)) for i, k in enumerate(keys) if i % 13]
        self.pool_sizes = sorted(sizes, reverse=True)
        self.drep_sizes = sorted(dsizes, reverse=True)

    def pool_sets(self) -> dict[bytes, list[bytes]]:
        out: dict[bytes, list[bytes]] = {p: [] for p in self.pools}
        for k, _b, _d, p, _r in self.accounts:  # accounts are in key order
            if p is not None:
                out[p].append(k)
        return out

    def drep_sets(self) -> dict[bytes, list[bytes]]:
        by_blob: dict[bytes, list[bytes]] = {drep_blob(d): [] for d in self.dreps}
        for k, _b, _d, _p, r in self.accounts:
            if r is not None and r[0] < 2:
                by_blob[r].append(k)
        return {d: by_blob[drep_blob(d)] for d in self.dreps}


def drep_blob(cred_key: bytes) -> bytes:
    """A DRep credential's delegation blob (``rows._drep_blob``) from its ``cred_key``."""
    return (b"\x01" if cred_key[0] == 0 else b"\x00") + cred_key[1:]


# -- schemas ---------------------------------------------------------------------------


def connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, isolation_level=None)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA cache_size=-16384")  # the store's writer cache
    return db


def create(db: sqlite3.Connection, scheme: str) -> None:
    from vibe.cardano.ledger.state_store.rows import (
        ACCOUNTS,
        DREP_DELEGATORS,
        INSTANT_STAKE,
        POOL_DELEGATORS,
    )
    from vibe.cardano.ledger.state_store.rows import (
        DREPS as DREPS_T,
    )

    for t in (ACCOUNTS, INSTANT_STAKE, DREPS_T):
        db.execute(t.ddl())
    if scheme == "tables":
        db.execute(POOL_DELEGATORS.ddl())
        db.execute(DREP_DELEGATORS.ddl())
    elif scheme == "index":
        create_indexes(db)


def create_indexes(db: sqlite3.Connection) -> None:
    db.execute(f"CREATE INDEX {IDX_POOL} ON {ACC}(pool) WHERE pool IS NOT NULL")
    db.execute(f"CREATE INDEX {IDX_DREP} ON {ACC}(drep) WHERE {DREP_CRED}")


def to_i64(x: int) -> int:
    return x - (1 << 64) if x >= 1 << 63 else x


def build(path: Path, scheme: str, data: Data) -> dict[str, object]:
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    db = connect(path)
    create(db, scheme)
    t0 = time.perf_counter()
    db.execute("BEGIN IMMEDIATE")
    db.executemany(
        f"INSERT INTO {ACC} VALUES (?, ?, ?, ?, ?)",
        ((k, to_i64(b), to_i64(d), p, r) for k, b, d, p, r in data.accounts),
    )
    db.executemany(f"INSERT INTO {IST} VALUES (?, ?)", ((k, to_i64(c)) for k, c in data.stake))
    db.executemany(
        f"INSERT INTO {DREPS} VALUES (?, 500, NULL, NULL, 500000000)", ((d,) for d in data.dreps)
    )
    if scheme == "tables":  # as the decoder streams them: owner by owner, members in order
        for p, ms in data.pool_sets().items():
            db.executemany(f"INSERT INTO {POOL_SET} VALUES (?, ?)", ((p, m) for m in ms))
        for d, ms in data.drep_sets().items():
            db.executemany(f"INSERT INTO {DREP_SET} VALUES (?, ?)", ((d, m) for m in ms))
    if scheme == "index_late":  # the indexes built after the rows: their pages in order
        create_indexes(db)
    db.execute("COMMIT")
    build_s = time.perf_counter() - t0
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    sizes = {}
    try:
        for name, b in db.execute("SELECT name, sum(pgsize) FROM dbstat GROUP BY name"):
            sizes[name] = round(b / 2**20, 1)
    except sqlite3.OperationalError:
        pass
    db.close()
    return {
        "build_s": round(build_s, 2),
        "disk_mib": round(os.path.getsize(path) / 2**20, 1),
        "objects_mib": dict(sorted(sizes.items(), key=lambda kv: -kv[1])),
    }


# -- writes ----------------------------------------------------------------------------


def _flush(
    db: sqlite3.Connection, scheme: str, rows: list[tuple], sets: dict, how: str, deleg: bool
) -> float:
    """One flush transaction; seconds.

    ``replace``: what #200's ``StateStore.flush`` issues (``INSERT OR REPLACE`` of whole
    rows: SQLite deletes and reinserts the row, so every index entry of it is rewritten).
    ``update``: an ``UPDATE`` of the changed columns only (``deleg``: all four; else
    balance and deposit), so an index whose column did not change is not touched. The
    store would have to know which columns changed (the anchor's value, or the
    changelog's previous write).
    """
    t0 = time.perf_counter()
    db.execute("BEGIN IMMEDIATE")
    if how == "replace":
        db.executemany(f"INSERT OR REPLACE INTO {ACC} VALUES (?, ?, ?, ?, ?)", rows)
    elif deleg:
        db.executemany(
            f"UPDATE {ACC} SET balance = ?, deposit = ?, pool = ?, drep = ? WHERE key = ?",
            ((b, d, p, r, k) for k, b, d, p, r in rows),
        )
    else:
        db.executemany(
            f"UPDATE {ACC} SET balance = ?, deposit = ? WHERE key = ?",
            ((b, d, k) for k, b, d, _p, _r in rows),
        )
    if scheme == "tables":
        for table, (dels, ins) in sets.items():
            db.executemany(f"DELETE FROM {table} WHERE owner = ? AND member = ?", dels)
            db.executemany(f"INSERT OR IGNORE INTO {table} VALUES (?, ?)", ins)
    db.execute("COMMIT")
    return time.perf_counter() - t0


def bench_writes(path: Path, scheme: str, data: Data, how: str) -> dict[str, object]:
    """Delegation changes and balance-only writes, ``FLUSHES`` flushes of 100 blocks each."""
    rng = random.Random(77)
    db = connect(path)
    cur = {k: (b, d, p, r) for k, b, d, p, r in data.accounts}
    keys = [k for k, *_ in data.accounts]
    deleg_ms, bal_ms = [], []
    for _ in range(FLUSHES):
        rows, sets = [], {POOL_SET: ([], []), DREP_SET: ([], [])}
        for k in rng.sample(keys, BLOCKS_PER_FLUSH * DELEG_PER_BLOCK):
            b, d, p, r = cur[k]
            np_ = rng.choice(data.pools)
            nd = drep_blob(rng.choice(data.dreps))
            if p is not None:
                sets[POOL_SET][0].append((p, k))
            sets[POOL_SET][1].append((np_, k))
            if r is not None and r[0] < 2:
                # drep_blob swaps the tag back: a delegation blob -> the DRep's cred_key (owner)
                sets[DREP_SET][0].append((drep_blob(r), k))
            sets[DREP_SET][1].append((drep_blob(nd), k))
            cur[k] = (b, d, np_, nd)
            rows.append((k, to_i64(b), to_i64(d), np_, nd))
        deleg_ms.append(_flush(db, scheme, rows, sets, how, True) * 1e3)
        rows = []
        for k in rng.sample(keys, BLOCKS_PER_FLUSH * BALANCE_PER_BLOCK):
            b, d, p, r = cur[k]
            cur[k] = (0, d, p, r)  # a reward withdrawal
            rows.append((k, 0, to_i64(d), p, r))
        bal_ms.append(_flush(db, scheme, rows, {}, how, False) * 1e3)
    # the epoch boundary: every delegating account's reward balance, one transaction
    rows = [
        (k, to_i64(b + 1_000), to_i64(d), p, r) for k, (b, d, p, r) in cur.items() if p is not None
    ]
    reward_s = _flush(db, scheme, rows, {}, how, False)
    for k, (b, d, p, r) in list(cur.items()):
        if p is not None:
            cur[k] = (b + 1_000, d, p, r)
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    n_d = BLOCKS_PER_FLUSH * DELEG_PER_BLOCK
    n_b = BLOCKS_PER_FLUSH * BALANCE_PER_BLOCK
    return {
        "delegation_changes_per_flush": n_d,
        "ms_per_flush_delegations_median": round(statistics.median(deleg_ms), 1),
        "us_per_delegation_change": round(statistics.median(deleg_ms) / n_d * 1e3, 1),
        "balance_writes_per_flush": n_b,
        "ms_per_flush_balances_median": round(statistics.median(bal_ms), 1),
        "us_per_balance_write": round(statistics.median(bal_ms) / n_b * 1e3, 1),
        "epoch_reward_write": {"accounts": len(rows), "seconds": round(reward_s, 2)},
    }


# -- reads -----------------------------------------------------------------------------


def plan(db: sqlite3.Connection, sql: str, args: tuple = ()) -> list[str]:
    return [r[3] for r in db.execute(f"EXPLAIN QUERY PLAN {sql}", args)]


def set_queries(scheme: str) -> dict[str, str]:
    if scheme == "tables":
        return {
            "pool": f"SELECT member FROM {POOL_SET} WHERE owner = ? ORDER BY member",
            "pool_count": f"SELECT count(*) FROM {POOL_SET} WHERE owner = ?",
            "drep": f"SELECT member FROM {DREP_SET} WHERE owner = ? ORDER BY member",
            "drep_count": f"SELECT count(*) FROM {DREP_SET} WHERE owner = ?",
        }
    return {
        "pool": f"SELECT key FROM {ACC} WHERE pool = ? ORDER BY key",
        "pool_count": f"SELECT count(*) FROM {ACC} WHERE pool = ?",
        "drep": f"SELECT key FROM {ACC} WHERE drep = ? AND {DREP_CRED} ORDER BY key",
        "drep_count": f"SELECT count(*) FROM {ACC} WHERE drep = ? AND {DREP_CRED}",
    }


def bench_set_reads(path: Path, scheme: str, data: Data) -> dict[str, object]:
    db = connect(path)
    q = set_queries(scheme)
    owner = (lambda d: d) if scheme == "tables" else drep_blob
    out: dict[str, object] = {"plans": {n: plan(db, s, (b"x",)) for n, s in q.items()}}
    pool_sets, drep_sets = data.pool_sets(), data.drep_sets()
    for what, owners, expect, key in (
        ("pool", data.pools, pool_sets, lambda p: p),
        ("drep", data.dreps, drep_sets, owner),
    ):
        times = []
        for o in owners:
            t0 = time.perf_counter()
            got = [r[0] for r in db.execute(q[what], (key(o),))]
            times.append(time.perf_counter() - t0)
            if got != expect[o]:
                raise AssertionError(f"{scheme}: {what} set differs")
        big = max(owners, key=lambda o: len(expect[o]))
        t0 = time.perf_counter()
        for _ in range(5):
            [r[0] for r in db.execute(q[what], (key(big),))]
        t_big = (time.perf_counter() - t0) / 5
        t0 = time.perf_counter()
        for o in owners:
            db.execute(q[f"{what}_count"], (key(o),)).fetchone()
        t_count = time.perf_counter() - t0
        members = sum(len(expect[o]) for o in owners)
        out[what] = {
            "sets": len(owners),
            "members": members,
            "largest": len(expect[big]),
            "us_per_set_mean": round(statistics.mean(times) * 1e6, 1),
            "us_per_set_median": round(statistics.median(times) * 1e6, 1),
            "ms_largest_set": round(t_big * 1e3, 2),
            "ns_per_member": round(sum(times) / max(members, 1) * 1e9, 1),
            "us_per_count_mean": round(t_count / len(owners) * 1e6, 1),
        }
    db.close()
    return out


def _grouped(rows: Iterable[tuple[bytes, bytes]]) -> Iterator[tuple[bytes, list[bytes]]]:
    owner, members = None, []
    for o, m in rows:
        if o != owner:
            if owner is not None:
                yield owner, members
            owner, members = o, []
        members.append(m)
    if owner is not None:
        yield owner, members


def _encode_sets(
    owners: list[bytes], groups: Iterator[tuple[bytes, list[bytes]]], to_owner
) -> tuple[bytes, int]:
    """Every owner's set, in ``owners`` order, as ``encodeSet`` of credentials."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder, variable_list_len_encoding
    from vibe.cardano.ledger.core.state_codec import enc_credential
    from vibe.cardano.ledger.state_store.rows import key_cred

    h = hashlib.sha256()
    nxt = next(groups, None)
    n = 0
    for o in owners:
        members: list[bytes] = []
        if nxt is not None and nxt[0] == to_owner(o):
            members = nxt[1]
            nxt = next(groups, None)
        e = Encoder(Version(9))
        e.encode_tag(258)

        def body(e: Encoder, ms: list[bytes] = members) -> None:
            for m in ms:  # streamed in the order the rows came
                enc_credential(e, key_cred(m))

        variable_list_len_encoding(e, len(members), body)
        n += len(members)
        h.update(e.result())  # one owner's set at a time: the digest of the concatenation
    if nxt is not None:
        raise AssertionError("rows of an owner not in the owner list")
    return h.digest(), n


def reference_encoding(owners: list[bytes], sets: dict[bytes, list[bytes]]) -> bytes:
    """The node's own ``encode_set`` over in-memory sets (sorted by ``cred_ord`` there)."""
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder, encode_set
    from vibe.cardano.ledger.core.credential import cred_ord
    from vibe.cardano.ledger.core.state_codec import enc_credential
    from vibe.cardano.ledger.state_store.rows import key_cred

    h = hashlib.sha256()
    for o in owners:
        e = Encoder(Version(9))
        encode_set(e, enc_credential, frozenset(key_cred(m) for m in sets[o]), key=cred_ord)
        h.update(e.result())
    return h.digest()


def ordered_queries(scheme: str) -> dict[str, str]:
    if scheme == "tables":
        return {
            "pools": f"SELECT owner, member FROM {POOL_SET} ORDER BY owner, member",
            "dreps": f"SELECT owner, member FROM {DREP_SET} ORDER BY owner, member",
        }
    return {
        "pools": f"SELECT pool, key FROM {ACC} WHERE pool IS NOT NULL ORDER BY pool, key",
        # one index scan: groups in delegation-blob order, NOT the DRep credential Ord
        "dreps_one_scan": f"SELECT drep, key FROM {ACC} WHERE {DREP_CRED} ORDER BY drep, key",
        "drep_one": f"SELECT key FROM {ACC} WHERE drep = ? AND {DREP_CRED} ORDER BY key",
        # two index range scans, script DReps (blob tag 1) first, then key-hash DReps
        # (tag 0): Credential Ord. The literal DREP_CRED term lets the partial index serve.
        "dreps_scripts": f"SELECT drep, key FROM {ACC} WHERE drep >= x'01' AND {DREP_CRED}"
        " ORDER BY drep, key",
        "dreps_keys": f"SELECT drep, key FROM {ACC} WHERE drep < x'01' AND {DREP_CRED}"
        " ORDER BY drep, key",
    }


def drop_cache(path: Path) -> None:
    for suffix in ("", "-wal"):
        p = Path(f"{path}{suffix}")
        if p.exists() and hasattr(os, "posix_fadvise"):
            fd = os.open(p, os.O_RDONLY)
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)


def bench_ordered(path: Path, scheme: str, data: Data, ref: dict[str, bytes]) -> dict[str, object]:
    q = ordered_queries(scheme)
    out: dict[str, object] = {}
    for case in ("cold", "warm"):
        if case == "cold":
            drop_cache(path)
        db = connect(path)
        row: dict[str, object] = {}
        # pools: one scan either way
        t0 = time.perf_counter()
        n = sum(1 for _ in db.execute(q["pools"]))
        row["pools_read_s"] = round(time.perf_counter() - t0, 3)
        t0 = time.perf_counter()
        dig, n2 = _encode_sets(data.pools, _grouped(db.execute(q["pools"])), lambda p: p)
        row["pools_read_encode_s"] = round(time.perf_counter() - t0, 3)
        row["pools_rows"] = n
        row["pools_bytes_match"] = dig == ref["pools"] and n == n2
        # DReps in credential Ord
        if scheme == "tables":
            t0 = time.perf_counter()
            n = sum(1 for _ in db.execute(q["dreps"]))
            row["dreps_read_s"] = round(time.perf_counter() - t0, 3)
            t0 = time.perf_counter()
            dig, _ = _encode_sets(data.dreps, _grouped(db.execute(q["dreps"])), lambda d: d)
        else:

            def per_drep() -> Iterator[tuple[bytes, list[bytes]]]:
                for d in data.dreps:  # the dreps table's key order = Haskell Ord
                    yield d, [r[0] for r in db.execute(q["drep_one"], (drep_blob(d),))]

            t0 = time.perf_counter()
            n = sum(len(ms) for _d, ms in per_drep())
            row["dreps_read_s"] = round(time.perf_counter() - t0, 3)
            t0 = time.perf_counter()
            dig, _ = _encode_sets(data.dreps, per_drep(), lambda d: d)
            row["dreps_read_encode_s"] = round(time.perf_counter() - t0, 3)
            one = _grouped((drep_blob(b), k) for b, k in db.execute(q["dreps_one_scan"]))
            try:
                dig1, _ = _encode_sets(data.dreps, one, lambda d: d)
                row["dreps_one_index_scan_bytes_match"] = dig1 == ref["dreps"]
            except AssertionError:
                row["dreps_one_index_scan_bytes_match"] = False

            def two_scans() -> Iterator[tuple[bytes, bytes]]:
                for name in ("dreps_scripts", "dreps_keys"):
                    for b, k in db.execute(q[name]):
                        yield drep_blob(b), k

            if case == "cold":
                drop_cache(path)
            t0 = time.perf_counter()
            n2 = sum(1 for _ in two_scans())
            row["dreps_two_scans_read_s"] = round(time.perf_counter() - t0, 3)
            t0 = time.perf_counter()
            dig2, _ = _encode_sets(data.dreps, _grouped(two_scans()), lambda d: d)
            row["dreps_two_scans_read_encode_s"] = round(time.perf_counter() - t0, 3)
            row["dreps_two_scans_bytes_match"] = dig2 == ref["dreps"] and n2 == n
        if scheme == "tables":
            row["dreps_read_encode_s"] = round(time.perf_counter() - t0, 3)
        row["dreps_rows"] = n
        row["dreps_bytes_match"] = dig == ref["dreps"]
        if case == "cold":
            row["plans"] = {k: plan(db, s, (b"x",) if "?" in s else ()) for k, s in q.items()}
        db.close()
        out[case] = row
    return out


STAKE_SQL = (
    "SELECT a.key, a.balance, s.coin, a.pool FROM " + ACC + " a{hint}"
    f" LEFT JOIN {IST} s ON s.key = a.key"
    " WHERE {cond} ORDER BY a.key"
)


def stake_variants(scheme: str) -> dict[str, str]:
    """``state_store/ledger.py``'s active-stake query, and forms that rule the index out."""
    v = {"as_in_ledger_py": STAKE_SQL.format(hint="", cond="a.pool IS NOT NULL")}
    if scheme != "tables":
        v["unary_plus"] = STAKE_SQL.format(hint="", cond="+a.pool IS NOT NULL")
        v["not_indexed"] = STAKE_SQL.format(hint=" NOT INDEXED", cond="a.pool IS NOT NULL")
    return v


def bench_stake(path: Path, scheme: str) -> dict[str, object]:
    out: dict[str, object] = {}
    for name, sql in stake_variants(scheme).items():
        row: dict[str, object] = {}
        for case in ("cold", "warm"):
            if case == "cold":
                drop_cache(path)
            db = connect(path)
            if case == "cold":
                row["plan"] = plan(db, sql)
            t0 = time.perf_counter()
            cur = db.execute(sql)
            n = tot = 0
            prev = b""
            ordered = True
            while batch := cur.fetchmany(4096):
                for kb, bal, coin, _pool in batch:
                    ordered &= kb > prev
                    prev = kb
                    n += 1
                    tot += bal + (coin or 0)
            row[f"{case}_s"] = round(time.perf_counter() - t0, 3)
            db.close()
        row["rows"] = n
        row["checksum"] = hashlib.sha256(str(tot).encode()).hexdigest()[:16]
        row["key_ordered"] = ordered
        out[name] = row
    if scheme != "tables":  # what the planner would do with statistics (the store runs no ANALYZE)
        db = connect(path)
        db.execute("ANALYZE")
        out["plan_after_analyze"] = {n: plan(db, s) for n, s in stake_variants(scheme).items()}
        db.execute("DROP TABLE IF EXISTS sqlite_stat1")
        db.execute("DROP TABLE IF EXISTS sqlite_stat4")
        db.close()
    return out


def mem() -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        with open("/proc/self/status") as f:
            for line in f:
                k, _, rest = line.partition(":")
                if k in ("RssAnon", "RssFile", "VmHWM"):
                    out[k] = round(int(rest.split()[0]) / 1024, 1)
    except OSError:
        pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dump-skew", metavar="HASKELL_DB_DIR")
    ap.add_argument("--accounts", type=int, default=1_300_000)
    ap.add_argument("--work", default=None)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    if a.dump_skew:
        dump_skew(Path(a.dump_skew).expanduser())
        return 0
    import tempfile

    skew = json.loads(SKEW_FILE.read_text())
    work = Path(a.work or tempfile.mkdtemp(prefix="deleg-"))
    work.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    data = Data(a.accounts, skew)
    gen_s = time.perf_counter() - t0
    ref = {
        "pools": reference_encoding(data.pools, data.pool_sets()),
        "dreps": reference_encoding(data.dreps, data.drep_sets()),
    }
    result: dict[str, object] = {
        "benchmark": "delegator_sets",
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "sqlite": sqlite3.sqlite_version,
        "dataset": {
            "accounts": len(data.accounts),
            "instant_stake": len(data.stake),
            "pools": N_POOLS,
            "pool_delegators": sum(data.pool_sizes),
            "pool_sizes_top5": data.pool_sizes[:5],
            "pool_size_median": statistics.median(data.pool_sizes),
            "dreps": N_DREPS,
            "drep_delegators": sum(data.drep_sizes),
            "drep_sizes_top5": data.drep_sizes[:5],
            "drep_size_median": statistics.median(data.drep_sizes),
            "skew_source": skew["source"],
            "generate_s": round(gen_s, 1),
        },
        "schemes": {},
    }
    for scheme in ("tables", "index", "index_late"):
        path = work / f"{scheme}.sqlite"
        r: dict[str, object] = {"build": build(path, scheme, data)}
        r["set_reads"] = bench_set_reads(path, scheme, data)
        r["ordered_read"] = bench_ordered(path, scheme, data, ref)
        r["stake_distribution"] = bench_stake(path, scheme)
        r["writes"] = {}
        for how in ("replace", "update"):
            p2 = work / f"{scheme}-w.sqlite"
            build(p2, scheme, data)
            r["writes"][how] = bench_writes(p2, scheme, data, how)
            for suffix in ("", "-wal", "-shm"):
                Path(f"{p2}{suffix}").unlink(missing_ok=True)
        r["process_after"] = mem()
        result["schemes"][scheme] = r
        for suffix in ("", "-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        print(f"{scheme}: done", file=sys.stderr, flush=True)
    text = json.dumps(result, indent=1)
    if a.out:
        Path(a.out).write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
