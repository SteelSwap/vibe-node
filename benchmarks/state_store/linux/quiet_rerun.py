"""M7.4.4c decisive quiet re-run (VNODE-596, PR #208 questions 20, 29, 30 and 34-36).

Benchmark only (not in CI). Every figure comes from a fresh Linux container (6 GB cgroup
limit, no swap: ``--memory=6g --memory-swap=6g``) on a fresh copy of a store with 44 M
UTxO rows, made by ``commit_gate.py gen`` from the stake-snapshot benchmark's
components. The probes are this tree's; the node's packages come from the tree measured
(a ``git archive`` per commit, mounted at ``/repo``).

Series (``run --series``):

* ``gate``: the durable-commit gate at N = 1 and N = 10 blocks per flush,
  ``commit_gate_review.py`` with ``driver``: ``StateStore.run_maintenance`` runs in a
  linked thread of a ``ResourceRegistry`` (``fork_linked_thread``), as S6's LedgerDB
  (M7.6.3) will run it.
* ``boundary``: the epoch boundary as EPOCH does it with the store (``rotate_snapshots``
  then ``freeze_drep_pulser_inputs`` in one ``bulk_section``), after an epoch of
  ``BLOCKS`` blocks (the tip carries k = 2,160 versions of diffs), then the boundary's
  flush and tip flushes; then, after 100 more blocks, the same boundary with a scan open
  across it (the release made partial), and tip flushes from the moment the scan ends
  until the backlog is folded. Variants: ``old`` (a tree before follow-ups 3 and 4: the
  tip flush redoes the release), ``driver`` (head, ``run_maintenance`` in a linked
  thread) and ``nodriver`` (head, no loop: the tip path folds, question 34).
* ``maint``: ``maintenance_probe.py probe --window 5`` on the 44 M store (the WAL per
  tip flush while a backlog is pending, ``maintain()``, and a step on another thread
  with tip flushes every 0.1 s: its WAL growth and the overlapping flushes).
* ``reward``: a full-size reward flush. Every delegated account's balance changes in
  one flush, as ``applyRUpd`` adds each registered credential's reward to its account
  (``addToBalanceAccounts``, ``Shelley/LedgerState/IncrementalStake.hs:85-127``). Measured:
  the WAL it appends on its own, and with a backlog pending and a driver attached. Does
  it pass ``MAINTENANCE_WAL_GROWTH`` and fold the backlog on the tip path (question 36)?
* ``probe-io FILE READS`` (run directly in the image): random 4 KiB reads of a dropped
  store file and 4 KiB ``fdatasync``s, the storage under the other series.

Before every run the driver waits for a quiet machine: no ``pytest -n`` process and a
one-minute load average of at most 4 (``--max-load``), up to ``--max-pause`` seconds in
all, and records every wait. Each row records the host's load average around the run
and the container's inside it. Results: interpreter and SQLite versions only (no
hardware). ``run`` keeps the generated stores in the volume when ``--keep`` is given;
``clean`` removes the volume and the image::

    python benchmarks/state_store/linux/quiet_rerun.py gen --out SCRATCH --accounts 2600000,5200000
    python benchmarks/state_store/linux/quiet_rerun.py run --out SCRATCH --series boundary \\
        --tree old:TREE_01de61ec --tree head:TREE_HEAD
    python benchmarks/state_store/linux/quiet_rerun.py clean
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import gc
import json
import os
import random
import subprocess
import sys
import threading
import time
from functools import partial
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import boundary_probe as bp  # noqa: E402

LIMIT = "6g"
MIB = 1 << 20
RESULTS = HERE.parent / "results"
IMAGE = "vibe-quiet-linux:vnode596"
VOLUME = "vibe-quiet-vnode596"
UTXO_ROWS = 44_000_000
LABEL = "/dev/shm/review-label"  # boundary_review.py's sampler reads the phase from here


# -- the probes (inside the container) --------------------------------------------------------


def phase_gen(work: Path, rows: int) -> dict[str, Any]:
    """``commit_gate.py gen``, then the pool state without its delegator sets.

    The store holds the accounts, instant stake, DReps and ``pool_delegators``; the pools'
    parameters are not in it, so ``pstate.cbor`` keeps the ``PState`` (its ``EncCBOR``)
    with each pool's delegators emptied (the probes put the store's ``anchor_set`` back).
    """
    import commit_gate as cg

    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.binary.decoding import Version
    from vibe.cardano.binary.encoder import Encoder
    from vibe.cardano.ledger.core.state_codec import Interns, dec_pstate, enc_pstate

    row = cg.phase_gen(work, rows)
    raw = (work / "components.cbor").read_bytes()
    d = VersionedDecoder(raw, 9)
    assert d.decode_list_len() == 4
    for _ in range(3):  # accounts, instant stake, VState
        d.skip_term()
    ps = dec_pstate(d, Interns(None))
    pools = {
        k: dataclasses.replace(v, sps_delegators=frozenset()) for k, v in ps.ps_stake_pools.items()
    }
    e = Encoder(Version(9))
    enc_pstate(e, dataclasses.replace(ps, ps_stake_pools=pools))
    del raw, d, ps
    (work / "master" / "pstate.cbor").write_bytes(e.result())
    row["pools"] = len(pools)
    return row


def _parts(store: Any, store_dir: Path) -> tuple[Any, Any, Any, Any]:
    """The tip's accounts, instant stake, DReps and pool state, all over the store."""
    from vibe.cardano.binary.decoder import VersionedDecoder
    from vibe.cardano.ledger.core.state_codec import Interns, dec_pstate
    from vibe.cardano.ledger.eras.conway.state import ConwayInstantStake
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts
    from vibe.cardano.ledger.state_store.rows import (
        ACCOUNTS,
        DREPS,
        INSTANT_STAKE,
        POOL_DELEGATORS,
    )

    ps = dec_pstate(VersionedDecoder((store_dir / "pstate.cbor").read_bytes(), 9), Interns(None))
    pools = {
        k: dataclasses.replace(v, sps_delegators=store.anchor_set(POOL_DELEGATORS, bytes(k)))
        for k, v in ps.ps_stake_pools.items()
    }
    ps = dataclasses.replace(ps, ps_stake_pools=pools)
    acc = ConwayAccounts(store.anchor_map(ACCOUNTS))
    ist = ConwayInstantStake(store.anchor_map(INSTANT_STAKE))
    return acc, ist, store.anchor_map(DREPS), ps


def _warm(store: Any) -> float:
    """Read the account-sized tables through (the UTxO is larger than the limit)."""
    from vibe.cardano.ledger.state_store.rows import (
        ACCOUNTS,
        DREPS,
        INSTANT_STAKE,
        POOL_DELEGATORS,
    )

    t = time.perf_counter()
    for tb in (ACCOUNTS.name, INSTANT_STAKE.name, POOL_DELEGATORS.name, DREPS.name):
        store._db.execute(f"SELECT count(*) FROM {tb}").fetchone()
    return round(time.perf_counter() - t, 1)


@contextlib.contextmanager
def _maintenance_driver(store: Any, on: bool) -> Any:
    """``run_maintenance`` in a linked thread of a registry, as S6's LedgerDB runs it."""
    if not on:
        yield None
        return
    from vibe.core.resource_registry import with_registry

    stop = threading.Event()
    with with_registry() as reg:
        th = reg.fork_linked_thread("ledgerdb-maintenance", lambda: store.run_maintenance(stop))
        try:
            yield th
        finally:
            stop.set()
            store._maint_wake.set()
            th.wait_thread()


def _sampler(wal: Path) -> subprocess.Popen[bytes]:
    """``boundary_review.py sample``: a separate process, peaks per phase label, every 2 ms."""
    _label("")
    p = subprocess.Popen(
        [sys.executable, str(HERE / "boundary_review.py"), "sample", str(os.getpid()), str(wal), LABEL,
         "/dev/shm/s.json"]
    )  # fmt: skip
    time.sleep(0.5)
    return p


def _label(s: str) -> None:
    with open(LABEL + ".t", "w") as f:
        f.write(s)
    os.replace(LABEL + ".t", LABEL)


def _peaks(p: subprocess.Popen[bytes]) -> dict[str, Any]:
    _label("")
    p.terminate()
    p.wait()
    return json.loads(Path("/dev/shm/s.json").read_text())  # type: ignore[no-any-return]


def _now(wal: Path) -> dict[str, float]:
    keys = ("memory.current", "anon", "file", "active_file", "inactive_file", "RssAnon", "RssFile",
            "VmSwap", "wal")  # fmt: skip
    return {k: v for k, v in bp.snap(wal).items() if k in keys}


def phase_boundary(store_dir: Path, case: str, variant: str, n_blocks: int) -> dict[str, Any]:
    sys.path.insert(0, str(HERE.parents[2] / "tests/benchmark"))
    import commit_gate as cg
    import test_bench_stake_snapshots as b  # type: ignore[import-not-found]
    from commit_gate_review import RvStore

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
    from vibe.cardano.ledger.state_store import FILE_NAME
    from vibe.cardano.ledger.state_store.rows import INSTANT_STAKE, key_cred
    from vibe.cardano.ledger.state_store.snapshots import (
        freeze_drep_pulser_inputs,
        rotate_snapshots,
    )

    meta = json.loads((store_dir / "gate-meta.json").read_text())
    utxo_rows = int(meta["utxo_rows"])
    keys = [key_cred(bytes.fromhex(x)) for x in meta["keys"]]
    db, wal = store_dir / FILE_NAME, store_dir / f"{FILE_NAME}-wal"
    for f in (db, wal):
        bp._drop(f)
    smp = _sampler(wal)
    out: dict[str, Any] = {"case": case, "variant": variant, "accounts": meta["accounts"],
                           "utxo_rows": utxo_rows, "baseline": _now(wal)}  # fmt: skip
    store = RvStore.open(store_dir)
    head = hasattr(store, "maintain")
    out["tree"] = "head" if head else "old"
    if variant != "old" and not head:
        raise SystemExit(f"variant {variant} needs a tree with the maintenance step")
    rng, urng = random.Random(4), random.Random(5)
    spent: set[int] = set()
    acc, ist, dreps, ps = _parts(store, store_dir)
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
    groups: list[int] = []

    def pending() -> bool:
        return bool(store.maintenance_pending if head else store._release_retry)

    def overlay() -> tuple[list[tuple[bytes]], list[tuple[bytes, bytes]]]:
        """One mainnet-like block's UTxO changes (30 transactions: 60 spent, 60 new)."""
        dels, ins = [], []
        for _ in range(60):
            i = urng.randrange(utxo_rows)
            while i in spent:
                i = urng.randrange(utxo_rows)
            spent.add(i)
            dels.append((cg.ukey(i, utxo_rows),))
            ins.append(
                (urng.randbytes(32) + urng.randrange(4).to_bytes(2, "big"), cg.uvalue(urng))
            )
        return sorted(dels), sorted(ins)

    def tip(label: str) -> dict[str, Any]:
        """One mainnet-like block on the tip, flushed as the anchor with its UTxO overlay."""
        nonlocal chain
        a, s, p, sn = chain[-1]
        chain = [(*b._block(rng, keys, pools, (a, s, p)), sn)]
        a, s, p, _ = chain[-1]
        store.overlay = overlay()
        assert store._db.execute("PRAGMA synchronous").fetchone()[0] == 2
        db0, w0 = db.stat().st_size, bp.snap(wal).get("wal", 0.0)
        _label(label)
        t = time.monotonic_ns()
        store.flush([a.ca_states, s.cis_credential_stake], b._pool_sets(p), label=label.encode(),
                    groups=groups)  # fmt: skip
        dt = (time.monotonic_ns() - t) / 1e9
        r = _now(wal)
        return {"s": round(dt, 4), "db_grew_mib": round((db.stat().st_size - db0) / MIB, 1),
                "wal_before": w0, "wal": r.get("wal", 0.0), "memory.current": r["memory.current"],
                "pending": pending()}  # fmt: skip

    def blocks(n: int, epoch: int, flush: bool) -> None:
        nonlocal chain
        for i in range(n):
            a, s, p, sn = chain[-1]
            chain.append((*b._block(rng, keys, pools, (a, s, p)), sn))
            if flush and len(chain) > b.K + b.FLUSH_EVERY:
                j = len(chain) - 1 - b.K
                fa, fs, fp, _fsn = chain[j]
                store.flush([fa.ca_states, fs.cis_credential_stake], b._pool_sets(fp),
                            label=f"e{epoch}b{i}".encode(), groups=groups)  # fmt: skip
                del chain[:j], fa, fs, fp, _fsn

    def prepare() -> dict[str, Any]:
        if case == "cold":
            store.checkpoint()
            for f in (db, wal):
                bp._drop(f)
            w = 0.0
        else:
            w = _warm(store)
        gc.collect()
        time.sleep(0.3)
        return {"warm_s": w, **_now(wal)}

    def boundary(epoch: int, pin: bool) -> dict[str, Any]:
        nonlocal chain, groups
        tag = f"e{epoch}"
        r: dict[str, Any] = {"epoch": epoch, "pinned": pin, "before": prepare()}
        reader = None
        if pin:  # a scan's read transaction pins the WAL across the builds and the release
            reader = iter(store.anchor_map(INSTANT_STAKE).ordered_items())
            next(reader)
        a, s, p, sn = chain[-1]
        pk0, load0 = bp._peak(), os.getloadavg()[0]
        t0, c0 = time.perf_counter(), time.process_time()
        _label(f"{tag}:snap")

        def builds(sn):
            new = rotate_snapshots(store, sn, b._ledger_state(a, s, p), epoch)
            t1, c1 = time.perf_counter(), time.process_time()
            _label(f"{tag}:pulser")
            pulser = freeze_drep_pulser_inputs(store, a.ca_states, s.cis_credential_stake, dreps)
            t2 = time.perf_counter()
            _label(f"{tag}:release")
            return c1, new, pulser, t1, t2

        c1, new, pulser, t1, t2 = store.bulk_section(partial(builds, sn))
        t3, c3 = time.perf_counter(), time.process_time()
        _label(f"{tag}:after")
        r.update(
            boundary_s=round(t3 - t0, 2), snap_s=round(t1 - t0, 2), pulser_s=round(t2 - t1, 2),
            release_s=round(t3 - t2, 2), cpu_boundary_s=round(c3 - c0, 2),
            cpu_snap_s=round(c1 - c0, 2), after_boundary=_now(wal),
            memory_peak_before=pk0, memory_peak_after=bp._peak(),
            loadavg_1m_start=round(load0, 2), pending_after_release=pending(),
        )  # fmt: skip
        chain[-1] = (a, s, p, new)
        del sn
        groups = b._groups(new) + [pulser.group.gid]
        _label(f"{tag}:flush")
        t = time.perf_counter()
        store.flush([a.ca_states, s.cis_credential_stake], b._pool_sets(p),
                    label=f"bd{epoch}".encode(), groups=groups)  # fmt: skip
        chain = [chain[-1]]
        gc.collect()
        r["flush_s"] = round(time.perf_counter() - t, 2)
        r["after_flush"] = _now(wal)
        r["db_mib"] = round(db.stat().st_size / MIB, 1)
        if reader is not None:
            r["overflow_before_scan_end"] = bool(getattr(store, "_maint_overflow", False))
            r["pending_at_scan_end"] = pending()
            del reader  # the scan ends; the next tip flush follows at once
        tips, t_end, folded = [], time.monotonic(), []

        def watch() -> None:  # when the backlog is folded, from the scan's end (5 ms)
            while pending() and time.monotonic() - t_end < 120:
                time.sleep(0.005)
            folded.append(round(time.monotonic() - t_end, 3))

        w = threading.Thread(target=watch, daemon=True)
        w.start()
        while len(tips) < 5 or (pending() and time.monotonic() - t_end < 60):
            tips.append(tip(f"{tag}:tip{len(tips)}"))
            tips[-1]["dead_tables"] = len(store.dead_tables())
            time.sleep(0.1)
        w.join(130)
        r["tips"] = tips
        r["folded_within_s"] = folded[0] if folded else None
        _label(f"{tag}:settle")
        time.sleep(1.0)
        r["settled"] = _now(wal)
        r["loadavg_1m_end"] = round(os.getloadavg()[0], 2)
        return r

    rows: list[dict[str, Any]] = []
    with _maintenance_driver(store, variant == "driver"):
        out["after_open"] = _now(wal)
        if case == "warm":
            out["warm_s"] = _warm(store)
        t = time.perf_counter()
        blocks(n_blocks, 1, flush=True)
        out["epoch_blocks_s"] = round(time.perf_counter() - t, 1)
        rows.append(boundary(1, pin=False))
        print(json.dumps(rows[-1]), file=sys.stderr, flush=True)
        blocks(100, 2, flush=False)
        rows.append(boundary(2, pin=True))
        print(json.dumps(rows[-1]), file=sys.stderr, flush=True)
        t = time.monotonic()
        while pending() and time.monotonic() - t < 60:
            time.sleep(0.05)
    smp_out = _peaks(smp)
    for r in rows:
        tag = f"e{r['epoch']}:"
        r["sampled_peaks"] = {
            k[len(tag) :]: v for k, v in smp_out["peaks"].items() if k.startswith(tag)
        }
    out["boundaries"] = rows
    out["end"] = _now(wal)
    store.close()
    return out


def phase_reward(store_dir: Path, case: str) -> dict[str, Any]:
    """A full-size reward flush: every delegated account's balance changes in one flush.

    1. Alone: the WAL checkpointed to 0 bytes first, so the WAL after it is what it appends.
    2. With a backlog pending and a driver attached (no step run): a DRep-pulser build with
       a scan open across it (as ``maintenance_probe.py``), the scan ended, then the same
       reward flush. Does it pass ``MAINTENANCE_WAL_GROWTH`` on its own, and does that flush
       then fold the backlog on the tip path (question 36)?
    """
    import dataclasses as dc

    from commit_gate_review import RvStore

    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.state_store import FILE_NAME
    from vibe.cardano.ledger.state_store import store as st
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, DREPS, INSTANT_STAKE
    from vibe.cardano.ledger.state_store.snapshots import freeze_drep_pulser_inputs

    meta = json.loads((store_dir / "gate-meta.json").read_text())
    db, wal = store_dir / FILE_NAME, store_dir / f"{FILE_NAME}-wal"
    for f in (db, wal):
        bp._drop(f)
    out: dict[str, Any] = {"case": case, "accounts": meta["accounts"], "utxo_rows": meta["utxo_rows"],
                           "bound_mib": st.MAINTENANCE_WAL_GROWTH / MIB, "baseline": _now(wal)}  # fmt: skip
    store = RvStore.open(store_dir)
    if case == "warm":
        out["warm_s"] = _warm(store)
    rng = random.Random(9)
    acc = store.anchor_map(ACCOUNTS)

    def reward_delta() -> tuple[dict[Any, Any], float]:
        t = time.perf_counter()
        d = {
            k: dc.replace(
                v, balance=CompactCoin(v.balance.un_compact_coin + rng.randrange(1, 10**9))
            )
            for k, v in acc.ordered_items()
            if v.stake_pool_delegation is not None
        }
        return d, round(time.perf_counter() - t, 1)

    def reward_flush(label: bytes) -> dict[str, Any]:
        nonlocal acc
        delta, build_s = reward_delta()
        nxt = acc.copy()
        nxt.apply_delta(delta)
        n = len(delta)
        del delta
        gc.collect()
        db0, w0 = db.stat().st_size, bp.snap(wal).get("wal", 0.0)
        dead = len(store.dead_tables())
        store.skip_reap = True  # the reward's own WAL: a pending reap would add its deletes
        try:
            with bp.Sampler(wal) as smp:
                t = time.monotonic_ns()
                store.flush([nxt], label=label)
                dt = (time.monotonic_ns() - t) / 1e9
        finally:
            store.skip_reap = False
        acc = nxt
        r = _now(wal)
        return {"dead_tables_before": dead, "entries": n, "delta_build_s": build_s, "seconds": round(dt, 3), "wal_before": w0,
                "wal_after": r.get("wal", 0.0), "wal_growth_mib": round(r.get("wal", 0.0) - w0, 1),
                "db_grew_mib": round((db.stat().st_size - db0) / MIB, 1),
                "peak": {k: v for k, v in smp.peak.items() if k in ("memory.current", "anon", "RssAnon", "wal")},
                "after": r, "loadavg_1m": round(os.getloadavg()[0], 2)}  # fmt: skip

    # 1. alone
    store.checkpoint()
    out["alone_wal_start"] = bp.snap(wal).get("wal", 0.0)
    out["alone"] = reward_flush(b"rewards-alone")
    print(json.dumps(out["alone"]), file=sys.stderr, flush=True)
    # 2. with a backlog pending and a driver attached
    if hasattr(store, "_attach_maintenance_driver"):
        store._attach_maintenance_driver()
        reader = iter(store.anchor_map(INSTANT_STAKE).ordered_items())
        next(reader)
        t = time.monotonic()
        g = freeze_drep_pulser_inputs(
            store, acc, store.anchor_map(INSTANT_STAKE), store.anchor_map(DREPS)
        )
        del g
        gc.collect()
        store.skip_reap = True
        try:
            store.flush([], label=b"boundary")
        finally:
            store.skip_reap = False
        hand = {"build_and_flush_s": round(time.monotonic() - t, 2), "pending": store.maintenance_pending,
                "wal_mib": bp.snap(wal).get("wal", 0.0), "base_mib": round(store._maint_wal_base / MIB, 1)}  # fmt: skip
        del reader
        gc.collect()
        r = reward_flush(b"rewards-pending")
        r["overflow_after"] = bool(store._maint_overflow)
        r["pending_after"] = store.maintenance_pending
        r["growth_since_handover_mib"] = round(r["wal_after"] - hand["wal_mib"], 1)
        out["handover"] = hand
        out["pending"] = r
        print(json.dumps(r), file=sys.stderr, flush=True)
        t = time.monotonic()
        while store.maintenance_pending and time.monotonic() - t < 120:
            if store.maintain():
                break
            time.sleep(0.05)
        store._detach_maintenance_driver()
    out["end"] = _now(wal)
    store.close()
    return out


def phase_io(path: Path, reads: int) -> dict[str, Any]:
    """The storage the runs measured: random 4 KiB reads of the dropped store file, and the
    ``fdatasync`` of a 4 KiB write (``synchronous=FULL`` pays one per commit at least).

    The container's page-cache drop does not reach every cache below the container, so a
    "cold" read may be served from a cache rather than the device: this records how fast
    the cold path actually was on the storage the runs used.
    """
    import statistics

    def st(xs: list[float]) -> dict[str, float]:
        s = sorted(xs)
        return {"n": len(s), "p50": round(statistics.median(s), 1),
                "p99": round(s[int(0.99 * (len(s) - 1))], 1), "max": round(s[-1], 1)}  # fmt: skip

    bp._drop(path)
    fd = os.open(path, os.O_RDONLY)
    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)
    pages = os.fstat(fd).st_size // 4096
    rng, ts = random.Random(3), []
    for _ in range(reads):
        off = rng.randrange(pages) * 4096
        t = time.perf_counter_ns()
        os.pread(fd, 4096, off)
        ts.append((time.perf_counter_ns() - t) / 1e3)
    os.close(fd)
    tmp = path.parent / "io-probe.tmp"
    fd = os.open(tmp, os.O_RDWR | os.O_CREAT, 0o644)
    fs = []
    for i in range(300):
        os.pwrite(fd, rng.randbytes(4096), (i % 16) * 4096)
        t = time.perf_counter_ns()
        os.fdatasync(fd)
        fs.append((time.perf_counter_ns() - t) / 1e6)
    os.close(fd)
    tmp.unlink()
    return {"phase": "io", "file_mib": round(pages * 4096 / MIB), "random_4k_read_us": st(ts),
            "fdatasync_4k_ms": st(fs)}  # fmt: skip


# -- the driver (on the machine running Docker) -------------------------------------------------


class Quiet:
    """Wait for a quiet machine before each run; every wait is recorded."""

    def __init__(self, max_load: float, max_pause: float) -> None:
        self.max_load, self.budget = max_load, max_pause
        self.waits: list[dict[str, Any]] = []

    @staticmethod
    def suites() -> list[str]:
        p = subprocess.run(["pgrep", "-fl", "pytest.*-n"], capture_output=True, text=True)
        return [x for x in p.stdout.splitlines() if x.strip()]

    def wait(self, before: str) -> None:
        t0, reasons = time.time(), set()
        while True:
            s, load = self.suites(), os.getloadavg()[0]
            if not s and load <= self.max_load:
                break
            reasons.add("pytest -n running" if s else f"load {load:.1f} > {self.max_load}")
            if time.time() - t0 > self.budget:
                reasons.add("budget exhausted: ran anyway")
                break
            time.sleep(15)
        waited = time.time() - t0
        if waited > 1:
            self.budget -= waited
            self.waits.append({"before": before, "seconds": round(waited), "reasons": sorted(reasons),
                               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})  # fmt: skip
            print(f"   waited {waited:.0f} s before {before}: {sorted(reasons)}", flush=True)


def _sh(*cmd: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def _env() -> dict[str, str]:
    return json.loads(  # type: ignore[no-any-return]
        _sh("docker", "run", "--rm", IMAGE, "python", "-c",
            "import platform, sqlite3, json; print(json.dumps({'python': platform.python_version(),"
            " 'implementation': platform.python_implementation(), 'sqlite': sqlite3.sqlite_version}))").stdout
    )  # fmt: skip


def _build(out: Path) -> None:
    ctx = out / "context"  # an empty build context: nothing from the repository is baked in
    ctx.mkdir(parents=True, exist_ok=True)
    _sh("docker", "build", "-q", "-t", IMAGE, "-f", str(HERE / "Dockerfile"), str(ctx))
    _sh("docker", "volume", "create", VOLUME)


def main_gen(a: argparse.Namespace) -> int:
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    _build(out)
    probe = HERE.parents[2]
    log = open(out / "gen.log", "a")  # noqa: SIM115
    rows = []
    for n in (int(x) for x in a.accounts.split(",")):
        w = f"/data/s{n}"
        base = ["docker", "run", "--rm", "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache", "-v", f"{VOLUME}:/data",
                "-v", f"{probe}:/repo:ro", "-v", f"{probe}:/probe:ro", IMAGE]  # fmt: skip
        # the generators hold the synthetic state in RAM: a test fixture, outside the limit
        t0 = time.time()
        p = subprocess.run([*base, "python", "/repo/tests/benchmark/test_bench_stake_snapshots.py", "--one",
                            "gen", w, str(n)], capture_output=True, text=True)  # fmt: skip
        log.write(
            f"== components {n} exit {p.returncode} {time.time() - t0:.0f}s\n{p.stderr[-4000:]}\n"
        )
        c = json.loads(p.stdout.strip().splitlines()[-1])
        t0 = time.time()
        p = subprocess.run([*base, "python", "/probe/benchmarks/state_store/linux/quiet_rerun.py", "probe-gen",
                            w, str(a.utxo)], capture_output=True, text=True)  # fmt: skip
        log.write(
            f"== store {n} exit {p.returncode} {time.time() - t0:.0f}s\n{p.stderr[-4000:]}\n"
        )
        log.flush()
        g = json.loads(p.stdout.strip().splitlines()[-1])
        _sh(*base, "rm", "-f", f"{w}/components.cbor")
        rows.append({"accounts_requested": n, "components": c, "store": g,
                     "wall_s": round(time.time() - t0)})  # fmt: skip
        print(f"== gen {n}: {json.dumps(g)}", flush=True)
    (out / "gen.json").write_text(json.dumps(rows, indent=1))
    return 0


def main_run(a: argparse.Namespace) -> int:
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    _build(out)
    probe_tree = HERE.parents[2]
    trees = dict(t.split(":", 1) for t in a.tree)
    quiet = Quiet(a.max_load, a.max_pause)
    log = open(out / f"{a.name or a.series}.log", "a")  # noqa: SIM115
    script = "/probe/benchmarks/state_store/linux"
    rows: list[dict[str, Any]] = []

    def one(name: str, tree: str, args: list[str]) -> dict[str, Any]:
        quiet.wait(name)
        host0 = [round(x, 2) for x in os.getloadavg()]
        cmd = ["docker", "run", "--rm", "--name", name, f"--memory={LIMIT}", f"--memory-swap={LIMIT}",
               "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache", "-v", f"{VOLUME}:/data",
               "-v", f"{Path(trees[tree]).resolve()}:/repo:ro", "-v", f"{probe_tree}:/probe:ro",
               IMAGE, "python", *args]  # fmt: skip
        t0 = time.time()
        p = subprocess.run(cmd, capture_output=True, text=True)
        host1 = [round(x, 2) for x in os.getloadavg()]
        log.write(f"== {name} exit {p.returncode} {time.time() - t0:.0f}s\n{p.stderr[-12000:]}\n")
        log.flush()
        print(f"== {name}: exit {p.returncode}, {time.time() - t0:.0f} s, host load {host0[0]} -> {host1[0]}",
              flush=True)  # fmt: skip
        row: dict[str, Any] = {"run": name, "tree": tree, "host_loadavg_start": host0, "host_loadavg_end": host1,
                               "wall_s": round(time.time() - t0)}  # fmt: skip
        if p.returncode != 0:
            row.update(
                error=f"exit {p.returncode}", oom=p.returncode == 137, stderr=p.stderr[-3000:]
            )
        else:
            row.update(json.loads(p.stdout.strip().splitlines()[-1]))
        return row

    def fresh_copy(n: int) -> str:
        run_dir = f"/data/s{n}/run"
        _sh("docker", "run", "--rm", "-e", "PYTHONPYCACHEPREFIX=/tmp/pycache", "-v", f"{VOLUME}:/data",
            "-v", f"{probe_tree}:/probe:ro", "-v", f"{probe_tree}:/repo:ro", IMAGE, "python",
            f"{script}/boundary_probe.py", "copy", f"/data/s{n}/master", run_dir, "1")  # fmt: skip
        return run_dir

    def clear(n: int) -> None:
        _sh(
            "docker", "run", "--rm", "-v", f"{VOLUME}:/data", IMAGE, "rm", "-rf", f"/data/s{n}/run"
        )

    plan = []
    for n in (int(x) for x in a.accounts.split(",")):
        for rep in range(a.reps):
            for case in a.cases.split(","):
                variants = a.variants.split(",")
                k = rep % len(variants)  # rotate the order per repetition
                for v in variants[k:] + variants[:k]:
                    plan.append((n, rep, case, v))
    print(f"{len(plan)} runs", flush=True)
    for n, rep, case, v in plan:
        run_dir = fresh_copy(n)
        name = f"vibe-quiet-{a.series}-{n}-{case}-{v}-r{rep}"
        if a.series == "gate":
            args = [f"{script}/commit_gate_review.py", run_dir, case, "mainnet", a.plan, "driver"]
            tree = "head"
        elif a.series == "boundary":
            args = [f"{script}/quiet_rerun.py", "probe-boundary", run_dir, case, v, str(a.blocks)]
            tree = "old" if v == "old" else "head"
        elif a.series == "maint":
            args = [f"{script}/maintenance_probe.py", "probe", run_dir, case, str(a.maint_reps), "--window",
                    str(a.window)]  # fmt: skip
            tree = "head"
        else:
            args = [f"{script}/quiet_rerun.py", "probe-reward", run_dir, case]
            tree = "head"
        r = one(name, tree, args)
        rows.append(
            {"accounts_requested": n, "rep": rep, "case_requested": case, "variant": v, **r}
        )
        clear(n)
        (out / f"{a.name or a.series}_rows.json").write_text(json.dumps(rows, indent=1))
    RESULTS.mkdir(parents=True, exist_ok=True)
    (RESULTS / f"linux_quiet_rerun_{a.name or a.series}.json").write_text(
        json.dumps(
            {
                "benchmark": f"M7.4.4c decisive quiet re-run, series {a.series}"
                " (benchmarks/state_store/linux/quiet_rerun.py)",
                "machine": _env(),
                "measured_in": f"Linux container, {LIMIT[:-1]} GB cgroup limit (no swap), Docker volume;"
                " a fresh container and a fresh store copy per run",
                "code": a.code,
                "trees": sorted(trees),
                "store": f"commit_gate.py gen: the stake-snapshot benchmark's components plus"
                f" {UTXO_ROWS:,} synthetic UTxO rows (quiet_rerun.py gen)",
                "quiet_rule": f"before each run: no 'pytest -n' process and a 1-minute host load average"
                f" <= {a.max_load} (waits recorded in 'waits')",
                "waits": quiet.waits,
                "units": "seconds; MiB (absolute readings); load averages: host = the machine running"
                " Docker, loadavg_1m* inside the container = the container's",
                "rows": rows,
            },
            indent=1,
        )
        + "\n"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("gen")
    g.add_argument("--out", required=True)
    g.add_argument("--accounts", default="2600000,5200000")
    g.add_argument("--utxo", type=int, default=UTXO_ROWS)
    r = sub.add_parser("run")
    r.add_argument("--out", required=True)
    r.add_argument("--series", required=True, choices=("gate", "boundary", "maint", "reward"))
    r.add_argument("--tree", action="append", required=True, help="NAME:PATH (old, head)")
    r.add_argument("--accounts", default="2600000,5200000")
    r.add_argument("--cases", default="cold,warm")
    r.add_argument("--variants", default="x", help="boundary: old,driver,nodriver")
    r.add_argument("--reps", type=int, default=3)
    r.add_argument("--plan", default="1x300,10x30", help="gate: NxFLUSHES per N")
    r.add_argument("--blocks", type=int, default=2660, help="boundary: blocks in the epoch")
    r.add_argument("--window", type=int, default=5)
    r.add_argument("--maint-reps", type=int, default=1)
    r.add_argument("--max-load", type=float, default=4.0)
    r.add_argument("--max-pause", type=float, default=7200.0)
    r.add_argument("--code", default="")
    r.add_argument("--name", default="", help="results suffix (default: the series)")
    sub.add_parser("clean")
    pg = sub.add_parser("probe-gen")
    pg.add_argument("work")
    pg.add_argument("rows", type=int)
    pb = sub.add_parser("probe-boundary")
    pb.add_argument("store")
    pb.add_argument("case", choices=("cold", "warm"))
    pb.add_argument("variant", choices=("old", "driver", "nodriver"))
    pb.add_argument("blocks", type=int)
    pi = sub.add_parser("probe-io")
    pi.add_argument("file")
    pi.add_argument("reads", type=int)
    pr = sub.add_parser("probe-reward")
    pr.add_argument("store")
    pr.add_argument("case", choices=("cold", "warm"))
    a = ap.parse_args()
    if a.cmd == "gen":
        return main_gen(a)
    if a.cmd == "run":
        return main_run(a)
    if a.cmd == "clean":
        _sh("docker", "volume", "rm", "-f", VOLUME, check=False)
        _sh("docker", "rmi", IMAGE, check=False)
        return 0
    if a.cmd == "probe-gen":
        row = phase_gen(Path(a.work), a.rows)
    elif a.cmd == "probe-io":
        row = phase_io(Path(a.file), a.reads)
    elif a.cmd == "probe-boundary":
        row = phase_boundary(Path(a.store), a.case, a.variant, a.blocks)
    else:
        row = phase_reward(Path(a.store), a.case)
    for f in ("memory.max", "memory.swap.max"):
        try:
            row[f"cgroup.{f}"] = (bp.CG / f).read_text().strip()
        except OSError:
            pass
    row["loadavg_1m_end"] = round(os.getloadavg()[0], 2)
    print(json.dumps(row))
    return 0


if __name__ == "__main__":
    sys.exit(main())
