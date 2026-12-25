"""M7.4.4c (VNODE-596): the epoch boundary with the stake snapshots in the state store.

Benchmark only (not in CI's default run). The generator and the memory probes are the
VNODE-18 state-store benchmark's (``test_bench_state_store.py``): the same synthetic
accounts, instant stake, 3000 pools and 1000 DReps.

Phases (each in a fresh interpreter, ``--one PHASE WORK ...``):

``epoch WORK CASE BLOCKS``
    Loads the components into a store (a fresh load; not timed), then runs four epochs.
    Each epoch applies ``BLOCKS`` blocks (100 instant-stake changes, 10 withdrawals and
    5 pool-delegator changes each; the version ``k = 2160`` back is flushed every 100
    blocks, so the tip carries k versions of diffs, as at a real boundary), then times
    ``rotate_snapshots`` on the tip (``snapTransition``: the mark's ``INSERT ... SELECT``
    aggregation over the anchor plus the diffs, the per-pool sums, the in-RAM
    ``PoolDistr``), the flush that records the new groups and drops the one no version
    refers to (the fourth epoch drops the first mark), and the DRep pulser's boundary
    copies (``freeze_drep_pulser_inputs``). ``CASE``: ``cold`` drops the store file
    from the page cache before each boundary, ``warm`` reads it through.
    At the end: idle memory with mark, set and go in the store.

``memory WORK``
    The baseline: the components decoded in RAM and three ``ActiveStake`` maps held
    (what ``SnapShots`` holds as ``VMap``s), plus one in-RAM ``resolveInstantStake``
    timed.

``benchmarks/state_store/linux/run_linux.py --only snapshots`` runs both in a Linux
container with a 6 GB cgroup limit and no swap.
"""

from __future__ import annotations

import dataclasses
import gc
import json
import os
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_bench_state_store import (  # type: ignore[import-not-found]  # noqa: E402
    _LINUX,
    Peak,
    _decode,
    _mib,
    cgroup_limits,
    drop_page_cache,
    footprint,
    generate,
    sample,
)

K = 2160
FLUSH_EVERY = 100
EPOCHS = 4
SAMPLE_KEYS = 300_000


def _ledger_state(acc: Any, ist: Any, ps: Any) -> Any:
    """The fields ``snapTransition`` reads (Snap.hs:94-104)."""
    from vibe.cardano.ledger.core.coin import Coin

    return SimpleNamespace(
        ls_utxo_state=SimpleNamespace(utxos_instant_stake=ist, utxos_fees=Coin(0)),
        ls_cert_state=SimpleNamespace(dstate=SimpleNamespace(ds_accounts=acc), pstate=ps),
    )


def _groups(ss: Any) -> list[int]:
    from vibe.cardano.ledger.state_store.snapshots import FrozenMap

    out = []
    for s in (
        ss.ss_stake_mark.ms_snap_shot,
        ss.ss_stake_set.ss_snap_shot,
        ss.ss_stake_go.gs_snap_shot,
    ):
        m = s.ss_active_stake.un_active_stake
        if isinstance(m, FrozenMap):
            out.append(m.group.gid)
    return out


def _load(work: Path) -> tuple[Any, Path, tuple[Any, ...]]:
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.load import mapped, release_behind

    d = work / "epoch-store"
    shutil.rmtree(d, ignore_errors=True)
    store = StateStore.open(d)
    src = work / "components.cbor"
    with mapped(src) as raw, release_behind(src, raw) as rel:

        def load():
            parts = _decode(raw, store)
            return parts

        parts = store.loading(load, fresh=True, consumed=rel.advance)
        store.flush([], label=b"loaded")
    return store, d, parts


def _block(rng: random.Random, keys: list[Any], pools: list[Any], tip: Any) -> Any:
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.state.state_map import set_with_delta
    from vibe.cardano.ledger.eras.conway.state import ConwayInstantStake

    a, s, ps = tip
    zero = CompactCoin(0)
    ad = {}
    for c in (rng.choice(keys) for _ in range(10)):  # withdrawals
        st = a.ca_states.get(c)
        if st is not None:
            ad[c] = dataclasses.replace(st, balance=zero)
    a = a.with_delta(ad)
    m = s.cis_credential_stake.copy()
    m.apply_delta({rng.choice(keys): CompactCoin(rng.randrange(1, 10**12)) for _ in range(100)})
    if rng.random() >= 0.1:
        return a, ConwayInstantStake(m), ps
    # one block in ten (re)delegates: a pool's delegator set changes. (A pool map copy
    # per block would hold k copies of a 3,000-entry dict: the benchmark's artefact,
    # not the store's, so delegation changes are about as rare as on mainnet.)
    sp = dict(ps.ps_stake_pools)
    p = rng.choice(pools)
    sp[p] = dataclasses.replace(
        sp[p], sps_delegators=set_with_delta(sp[p].sps_delegators, {rng.choice(keys): True})
    )
    return a, ConwayInstantStake(m), dataclasses.replace(ps, ps_stake_pools=sp)


_STEPS = (
    "_fill_active_stake",
    "_read_parallel",
    "_dirty_table",
    "_total_active_stake",
    "_pool_sums",
    "_reset_stake_pools_snap_shot",
    "_write_pools",
    "_copy_map",
)


def _instrument() -> dict[str, float]:
    """Seconds per internal step of ``snapshots`` (and the store's bulk-page release)."""
    from vibe.cardano.ledger.state_store import snapshots as sn
    from vibe.cardano.ledger.state_store import store as st

    acc: dict[str, float] = {}

    def wrap(owner: Any, name: str) -> None:
        f = getattr(owner, name)

        def timed(*a: Any, **k: Any) -> Any:
            t0 = time.perf_counter()
            try:
                return f(*a, **k)
            finally:
                acc[name] = acc.get(name, 0.0) + time.perf_counter() - t0

        setattr(owner, name, timed)

    for name in _STEPS:
        wrap(sn, name)
    wrap(st.StateStore, "_release_bulk_pages")
    wrap(st.StateStore, "_collect_groups")
    return acc


def phase_epoch(work: Path, case: str, n_blocks: int) -> dict[str, object]:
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
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS, key_cred
    from vibe.cardano.ledger.state_store.snapshots import (
        freeze_drep_pulser_inputs,
        rotate_snapshots,
    )

    steps = _instrument()
    store, d, (acc, ist, vs, ps) = _load(work)
    db = d / FILE_NAME
    rng = random.Random(4)
    n_accounts = store.count_rows(ACCOUNTS, b"")
    step = max(1, n_accounts // SAMPLE_KEYS)  # the blocks draw from a sample of the accounts
    keys = [
        key_cred(r[0])
        for i, r in enumerate(store._db.execute(f"SELECT key FROM {ACCOUNTS.name}"))
        if i % step == 0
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
    gc.collect()
    base = footprint()
    samples = [sample("loaded, before the first epoch", base, d)]
    chain: list[tuple[Any, Any, Any, Any]] = [(acc, ist, ps, ss)]
    del acc, ist, ps
    epochs: list[dict[str, object]] = []
    pulser = None
    for epoch in range(1, EPOCHS + 1):
        t_blocks = time.perf_counter()
        flush_ms: list[float] = []
        for _b in range(n_blocks):
            a, s, p, sn = chain[-1]
            chain.append((*_block(rng, keys, pools, (a, s, p)), sn))
            if len(chain) > K + FLUSH_EVERY:
                j = len(chain) - 1 - K
                fa, fs, fp, fsn = chain[j]
                tf = time.perf_counter()
                store.flush(
                    [fa.ca_states, fs.cis_credential_stake],
                    _pool_sets(fp),
                    label=f"e{epoch}b{_b}".encode(),
                    groups=_groups(fsn) + ([pulser.group.gid] if pulser else []),
                )
                flush_ms.append((time.perf_counter() - tf) * 1e3)
                del chain[:j], fa, fs, fp, fsn
        t_blocks = time.perf_counter() - t_blocks
        a, s, p, sn = chain[-1]
        if case == "cold":
            drop_page_cache(d)
        else:
            with open(db, "rb", buffering=0) as f:
                while f.read(16 * 2**20):
                    pass
        gc.collect()
        before = sample(f"epoch {epoch}: before the boundary", base, d)
        dirty = _dirty(a, s)
        wal = Path(f"{db}-wal")
        steps.clear()

        def boundary(sn: Any, a: Any, s: Any, p: Any) -> tuple[Any, ...]:  # EPOCH: one release
            t0 = time.perf_counter()
            with Peak({"wal_file_mib": wal}) as pk:
                new = rotate_snapshots(store, sn, _ledger_state(a, s, p), epoch)
            t_rot = time.perf_counter() - t0
            rot_steps = {k: round(v, 3) for k, v in steps.items()}
            steps.clear()
            t0 = time.perf_counter()
            pd = calculate_pool_distr(new.ss_stake_mark.ms_snap_shot)
            t_pd = time.perf_counter() - t0
            t0 = time.perf_counter()
            with Peak({"wal_file_mib": wal}) as pk2:
                pulser = freeze_drep_pulser_inputs(
                    store, a.ca_states, s.cis_credential_stake, vs.vs_dreps
                )
            t_pulser = time.perf_counter() - t0
            pulser_steps = {k: round(v, 3) for k, v in steps.items()}
            steps.clear()
            built = (new, pk, t_rot, rot_steps, pd, t_pd, pk2, pulser, t_pulser, pulser_steps)
            return (*built, time.perf_counter())

        (new, pk, t_rot, rot_steps, pd, t_pd, pk2, pulser, t_pulser, pulser_steps, t0) = (
            store.bulk_section(partial(boundary, sn, a, s, p))
        )
        t_release = time.perf_counter() - t0  # the section's end: the one page release
        after = sample(f"epoch {epoch}: after the boundary's builds", base, d)
        chain[-1] = (a, s, p, new)
        sn = ss = None  # the previous SnapShots: its go is no version's any more
        # the boundary's flush: this version's groups become the anchor's, the old
        # ones no version refers to are dropped (timed; the tip is flushed here so the
        # drop happens now, not k blocks later)
        t0 = time.perf_counter()
        with Peak({"wal_file_mib": wal}) as pk3:
            store.flush(
                [a.ca_states, s.cis_credential_stake],
                _pool_sets(p),
                label=f"boundary-{epoch}".encode(),
                groups=_groups(new) + [pulser.group.gid],
            )
            chain = [chain[-1]]
            gc.collect()
            store.flush([], label=f"boundary-{epoch}".encode())  # collect what is now free
        t_flush = time.perf_counter() - t0
        flush_steps = {k: round(v, 3) for k, v in steps.items()}
        mark = new.ss_stake_mark.ms_snap_shot
        epochs.append(
            {
                "epoch": epoch,
                "blocks_seconds": round(t_blocks, 1),
                "dirty_keys": dirty,
                "rotate_seconds": round(t_rot, 2),
                "pool_distr_seconds": round(t_pd, 3),
                "boundary_flush_seconds": round(t_flush, 2),
                "release_seconds": round(t_release, 2),
                "boundary_seconds": round(t_rot + t_pulser + t_release, 2),
                "block_flush_ms_median": round(statistics.median(flush_ms), 1)
                if flush_ms
                else None,
                "block_flush_ms_max": round(max(flush_ms), 1) if flush_ms else None,
                "block_flushes": len(flush_ms),
                "dead_tables_after_boundary_flush": store.dead_tables(),
                "after_builds": after,
                "pulser_copy_seconds": round(t_pulser, 2),
                "active": len(mark.ss_active_stake.un_active_stake),
                "pools": len(mark.ss_stake_pools_snap_shot),
                "pool_distr": len(pd.un_pool_distr),
                "groups": sorted(store.group_ids()),
                "before": before,
                "rotate_steps": rot_steps,
                "pulser_steps": pulser_steps,
                "flush_steps": flush_steps,
                "rotate_peak": pk.row(base),
                "pulser_peak": pk2.row(base),
                "flush_peak": pk3.row(base),
            }
        )
        ss = new
    del chain, a, s, p, sn, ss, new, mark, pd
    gc.collect()
    samples.append(sample("end: mark, set, go and the pulser copies in the store", base, d))
    drop_page_cache(d)
    gc.collect()
    samples.append(sample("end, store file dropped from the page cache", base, d))
    out: dict[str, object] = {
        "phase": "epoch",
        "case": case,
        "blocks_per_epoch": n_blocks,
        "k": K,
        "accounts": n_accounts,
        "rotate_seconds_median": round(statistics.median(e["rotate_seconds"] for e in epochs), 2),  # type: ignore[misc]
        "boundary_seconds_max": max(e["boundary_seconds"] for e in epochs),  # type: ignore[type-var]
        "epochs": epochs,
        "disk_mib": _mib(store.disk_bytes()),
        "samples": samples,
    }
    (work / "epoch-groups.json").write_text(json.dumps(store.anchor_groups()))
    store.close()
    if case != "warm":  # the warm run's store is what ``idle`` reopens
        shutil.rmtree(d, ignore_errors=True)
    return out


def phase_idle(work: Path) -> dict[str, object]:
    """The epoch run's store reopened in a fresh process: mark, set and go reattached.

    What a node restarted after a boundary holds: the snapshot records with their
    per-pool aggregates and ``PoolDistr`` in RAM, the active stake in the store.
    """
    from vibe.cardano.ledger.core.state_codec import calculate_pool_distr
    from vibe.cardano.ledger.state_store import FILE_NAME, StateStore
    from vibe.cardano.ledger.state_store.snapshots import stored_snap_shot

    d = work / "epoch-store"
    gids = json.loads((work / "epoch-groups.json").read_text())
    drop_page_cache(d)
    gc.collect()
    base = footprint()
    samples = [sample("before open", base, d)]
    store = StateStore.open(d)
    handles = [store.open_group(g) for g in gids]
    stake = [stored_snap_shot(h) for h in handles if h.kind == "stake"]
    distr = [calculate_pool_distr(x) for x in stake]
    gc.collect()
    samples.append(sample("mark, set, go reattached, PoolDistr computed", base, d))
    drop_page_cache(d)
    samples.append(sample("idle, store file dropped from the page cache", base, d))
    t0 = time.perf_counter()
    n = sum(1 for _ in stake[0].ss_active_stake.un_active_stake.ordered_rows())
    t_scan = time.perf_counter() - t0
    samples.append(sample("after one streaming pass over a snapshot", base, d))
    out: dict[str, object] = {
        "phase": "idle",
        "groups": gids,
        "snapshots": len(stake),
        "pool_distr_pools": [len(x.un_pool_distr) for x in distr],
        "stream_rows": n,
        "stream_seconds": round(t_scan, 2),
        "idle_footprint_mib": samples[2]["footprint_mib"],
        "disk_mib": _mib(store.disk_bytes()),
        "db_file_mib": _mib((d / FILE_NAME).stat().st_size),
        "samples": samples,
    }
    store.close()
    shutil.rmtree(d, ignore_errors=True)
    return out


def _pool_sets(ps: Any) -> Any:
    from vibe.cardano.ledger.state_store.rows import POOL_DELEGATORS

    return {POOL_DELEGATORS: {bytes(k): v.sps_delegators for k, v in ps.ps_stake_pools.items()}}


def _dirty(a: Any, s: Any) -> int:
    am, sm = a.ca_states, s.cis_credential_stake
    return len(set(am.node.lineage.cumulative(am.node)) | set(sm.node.lineage.cumulative(sm.node)))


def phase_memory(work: Path) -> dict[str, object]:
    """Three in-RAM ``ActiveStake`` maps (mark, set, go as ``VMap``s): the baseline."""
    raw = (work / "components.cbor").read_bytes()
    acc, ist, _v, _p = _decode(raw, None)
    del raw, _v, _p
    gc.collect()
    base = footprint()
    samples = [sample("components in RAM", base)]
    t0 = time.perf_counter()
    held = [ist.resolve_instant_stake(acc)]
    t_one = time.perf_counter() - t0
    gc.collect()
    samples.append(sample("one ActiveStake held", base))
    held += [ist.resolve_instant_stake(acc) for _ in range(2)]
    gc.collect()
    samples.append(sample("three ActiveStake held (mark, set, go)", base))
    n = len(held[0].un_active_stake)
    return {
        "phase": "memory",
        "accounts": len(acc.ca_states),
        "active": n,
        "resolve_seconds": round(t_one, 2),
        "three_snapshots_mib": samples[-1]["footprint_mib"],
        "samples": samples,
    }


def _child(*args: str) -> dict[str, object]:
    res = subprocess.run(
        [sys.executable, __file__, "--one", *args], check=True, capture_output=True, text=True
    )
    return json.loads(res.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def test_stake_snapshots_bench_small(tmp_path: Path) -> None:
    gen = _child("gen", str(tmp_path), "20000")
    assert gen["accounts"] == 20000
    row = _child("epoch", str(tmp_path), "warm", "300")
    assert len(row["epochs"]) == EPOCHS  # type: ignore[arg-type]
    last = row["epochs"][-1]  # type: ignore[index]
    assert len(last["groups"]) == 4  # mark, set, go and the pulser copies: nothing leaks
    idle = _child("idle", str(tmp_path))
    assert idle["snapshots"] == 3
    mem = _child("memory", str(tmp_path))
    assert mem["active"] == last["active"] or mem["active"] > 0


def _main(argv: list[str]) -> None:
    phase, work, rest = argv[0], Path(argv[1]), argv[2:]
    if phase == "gen":
        work.mkdir(parents=True, exist_ok=True)
        row: dict[str, object] = generate(work / "components.cbor", int(rest[0]))
    elif phase == "epoch":
        row = phase_epoch(work, rest[0], int(rest[1]))
    elif phase == "idle":
        row = phase_idle(work)
    elif phase == "memory":
        row = phase_memory(work)
    else:
        raise SystemExit(f"unknown phase {phase}")
    row.update(cgroup_limits())
    if _LINUX:
        row["loadavg_1m_end"] = round(os.getloadavg()[0], 2)
    print(json.dumps(row))


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--one":
        _main(sys.argv[2:])
    else:
        n = int(sys.argv[1]) if len(sys.argv) > 1 else 1_300_000
        with tempfile.TemporaryDirectory() as td:
            print(json.dumps(_child("gen", td, str(n))))
            for c in ("cold", "warm"):
                print(json.dumps(_child("epoch", td, c, str(K + 500))))
            print(json.dumps(_child("memory", td)))
