"""M7.4.4c memory/crash review (VNODE-596): the store's snapshots under threads, kills and drops.

* a flush on another thread cannot land inside SNAP: the per-pool sums and the corrections
  from the delegator sets' diffs must be taken against one anchor (``mkStakePoolSnapShot``
  over ``spsDelegators``, SnapShots.hs:217-258);
* reattaching the anchor's snapshots after a restart reads no row of their ``active``
  tables (criterion 6: a full scan per snapshot leaves the table's pages in the page
  cache, which cgroup ``memory.current`` counts), and keeps ``ssTotalActiveStake``
  (``sumAllActiveStake``, an ``Integer``, Stake.hs:157-160) and the size exact;
* a SIGKILL at every phase of a rotation, of the DRep pulser's copies, of a reap and of a
  snapshot load leaves the old or the new anchor with exactly its groups (criterion 8);
* a scan that has started keeps its rows while the group is retired and its tables are
  dropped under it; any surviving reference to a group (a delegator set, the rest of a
  ``split_at``, a running ``ordered_items``) keeps it registered; a group whose build
  failed, or whose version was discarded, is retired by the next flush (no leak).
"""

from __future__ import annotations

import gc
import hashlib
import random
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.state_codec import enc_snap_shot
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store import snapshots as sn
from vibe.cardano.ledger.state_store import store as store_mod
from vibe.cardano.ledger.state_store.ledger import flush_ledger_state
from vibe.cardano.ledger.state_store.snapshots import (
    FrozenMap,
    freeze_drep_pulser_inputs,
    ledger_state_groups,
    rotate_snapshots,
    stored_snap_shot,
)

from .test_stake_snapshot_tables import _ref_rotate, _set_snapshots, _three
from .test_state_store import _block, _devnet_state, _needs_devnet, _parts, _World

CONWAY = nes_codec.CONWAY


def _enc(snap: Any) -> bytes:
    e = Enc(9)
    enc_snap_shot(e, snap)
    return e.result()


def _world(tmp_path: Path, seed: int, blocks: int) -> tuple[_World, list[bytes]]:
    rng = random.Random(seed)
    raw = _devnet_state()
    store = StateStore.open(tmp_path)
    w = _World(
        store,
        [nes_codec.decode_new_epoch_state(raw, CONWAY, store)],
        [nes_codec.decode_new_epoch_state(raw, CONWAY)],
    )
    pool_ids = [rng.randbytes(28) for _ in range(10)] + [
        bytes(p) for p in _parts(w.ref[0])[2].ps_stake_pools
    ]
    for _ in range(blocks):
        _block(w, rng, pool_ids)
    return w, pool_ids


def _group_tables(store: StateStore) -> set[str]:
    rows = store._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {t for (t,) in rows if t.startswith("g") and t[1:2].isdigit()}


def _reap_all(store: StateStore, label: bytes) -> None:
    for _ in range(1000):
        if not store.dead_tables():
            return
        store.flush([], label=label)
    raise AssertionError("dead tables never reaped")


# -- a flush on another thread during SNAP -------------------------------------------------


@_needs_devnet
def test_a_flush_on_another_thread_cannot_land_inside_snap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The anchor must not move between the per-pool SQL sums and their diff corrections.

    The sums are read from the anchor's ``pool_delegators`` rows; the corrections are the
    delegator sets' diffs over the anchor. A flush (the LedgerDB's, on the ChainSel
    thread) that moved the anchor in between would apply the diffs over the new anchor
    to sums of the old one: wrong ``spssStake`` / ``spssNumDelegators`` in the mark, so a
    wrong ``PoolDistr`` two epochs later.
    """
    w, _ = _world(tmp_path, 21, 8)
    store = w.store
    try:
        mid = w.sys[4]
        # the flushed version changes some pool's delegators since the anchor (else the
        # race has nothing to break)
        anchor_ps, mid_ps = _parts(w.ref[0])[2], _parts(w.ref[4])[2]
        assert any(
            set(anchor_ps.ps_stake_pools[p].sps_delegators) != set(v.sps_delegators)
            for p, v in mid_ps.ps_stake_pools.items()
            if p in anchor_ps.ps_stake_pools
        )
        orig = sn._pool_sums
        threads: list[threading.Thread] = []

        def racing(store_: StateStore, g: Any) -> Any:
            out = orig(store_, g)
            t = threading.Thread(target=flush_ledger_state, args=(store, mid, b"mid"))
            t.start()
            t.join(1.0)  # a flush that waits for SNAP is the fix; one that lands is the bug
            threads.append(t)
            return out

        monkeypatch.setattr(sn, "_pool_sums", racing)
        s, r = w.sys[-1], w.ref[-1]
        got = rotate_snapshots(store, s.nes_es.es_snapshots, s.nes_es.es_l_state, 101)
        monkeypatch.setattr(sn, "_pool_sums", orig)
        for t in threads:
            t.join()
        assert store.label == b"mid"
        want = _ref_rotate(r.nes_es.es_snapshots, r.nes_es.es_l_state, 101)
        gm, wm = got.ss_stake_mark.ms_snap_shot, want.ss_stake_mark.ms_snap_shot
        assert gm.ss_stake_pools_snap_shot == wm.ss_stake_pools_snap_shot
        assert _enc(gm) == _enc(wm)
        assert got.ss_stake_mark_pool_distr == want.ss_stake_mark_pool_distr
    finally:
        store.close()


# -- reattach after a restart --------------------------------------------------------------


@_needs_devnet
def test_reattaching_snapshots_reads_none_of_their_rows(tmp_path: Path) -> None:
    """``stored_snap_shot`` takes total and size from the registry, not from a table scan.

    A rotated mark with balances up to 2^64 (an ``Integer`` total above int64) is flushed;
    after a restart its total, size and bytes are the reference's, and no statement
    touches a ``g<gid>_active`` table until a consumer reads the rows.
    """
    w, _ = _world(tmp_path, 22, 6)
    store = w.store
    s, r = w.sys[-1], w.ref[-1]
    ss = rotate_snapshots(store, s.nes_es.es_snapshots, s.nes_es.es_l_state, 101)
    w.sys.append(_set_snapshots(s, ss))
    w.ref.append(_set_snapshots(r, _ref_rotate(r.nes_es.es_snapshots, r.nes_es.es_l_state, 101)))
    flush_ledger_state(store, w.sys[-1], b"v1")
    want = [
        (_enc(x), x.ss_total_active_stake, len(x.ss_active_stake.un_active_stake))
        for x in _three(w.ref[-1].nes_es.es_snapshots)
    ]
    assert want[0][1].un_non_zero.un_coin >= 1 << 63  # the Integer sum is above int64
    gids = ledger_state_groups(w.sys[-1])[:3]
    store.close()
    del w, s, r, ss
    gc.collect()
    with StateStore.open(tmp_path) as store:
        seen: list[str] = []
        store._db.set_trace_callback(seen.append)
        snaps = [stored_snap_shot(store.open_group(g)) for g in gids]
        sizes = [len(x.ss_active_stake.un_active_stake) for x in snaps]
        store._db.set_trace_callback(None)
        touched = [q for q in seen if "_active" in q]
        assert not touched, touched
        got = [(_enc(x), x.ss_total_active_stake, n) for x, n in zip(snaps, sizes, strict=True)]
        assert got == want


# -- SIGKILL at every phase ------------------------------------------------------------------

_CHILD = textwrap.dedent(
    """
    import dataclasses as dc, gc, hashlib, os, signal, sys
    sys.path.insert(0, sys.argv[3])
    from ledger.test_state_store import _devnet_state
    from vibe.cardano.ledger.core._encoder import Enc
    from vibe.cardano.ledger.core.state_codec import enc_snap_shot
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as c
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store import snapshots as sn
    from vibe.cardano.ledger.state_store import store as st
    from vibe.cardano.ledger.state_store.ledger import flush_ledger_state

    path, mode = sys.argv[1], sys.argv[2]
    kill = lambda *a, **k: os.kill(os.getpid(), signal.SIGKILL)

    def after(owner, name, nth=1, before=False):
        # SIGKILL at the nth call of owner.name (before it runs, or once it returned)
        orig = getattr(owner, name)
        calls = [0]

        def f(*a, **k):
            calls[0] += 1
            if calls[0] == nth and before:
                kill()
            out = orig(*a, **k)
            if calls[0] == nth:
                kill()
            return out

        setattr(owner, name, f)

    def digest(n):
        out = []
        ss = n.nes_es.es_snapshots
        for snap in (ss.ss_stake_mark.ms_snap_shot, ss.ss_stake_set.ss_snap_shot,
                     ss.ss_stake_go.gs_snap_shot):
            e = Enc(9)
            enc_snap_shot(e, snap)
            out.append(hashlib.sha256(e.result()).hexdigest()[:16])
        return ",".join(out)

    def say(tag, n):
        print(tag, digest(n), " ".join(map(str, sn.ledger_state_groups(n)[:3])), flush=True)

    raw = _devnet_state()
    store = StateStore.open(path)
    nes = c.decode_new_epoch_state(raw, c.CONWAY, store)
    flush_ledger_state(store, nes, b"v0")
    say("v0", nes)
    if mode == "load-snap":  # a second fresh load, killed while its mark streams in
        after(sn, "dec_snap_shot_into_store", 1)
    elif mode == "load-gov":  # ... while its psDRepState streams in
        after(sn, "_dec_drep_state_into_group", 1)
    elif mode == "load-pool-ids":  # ... once its mark's first batch has pool ids, no rows
        after(st.StateStore, "assign_pool_ids", 1)
    if mode.startswith("load"):
        c.decode_new_epoch_state(raw, c.CONWAY, store)
        raise SystemExit("not killed")
    if mode == "sums":  # the mark's active table committed, its pools table empty
        after(sn, "_pool_sums", 1)
    elif mode == "pools":  # inside the transaction that writes the pools table
        after(sn, "_write_pools", 1)
    elif mode == "pulser":  # inside the pulser copy's transaction, two tables copied
        after(sn, "_copy_map", 2)
    elif mode == "pulser-accounts":  # the narrow, hash-keyed accounts copy done, nothing committed
        after(sn, "_copy_map", 1)
    elif mode == "pool-ids":  # the mark's pool ids assigned, its active rows not yet
        after(st.StateStore, "assign_pool_ids", 1)
    elif mode == "release":  # between the WAL checkpoint and the page-cache drop
        after(st, "_drop_cached", 1, before=True)
    ls = nes.nes_es.es_l_state
    acc, ist = ls.ls_cert_state.dstate.ds_accounts, ls.ls_utxo_state.utxos_instant_stake
    vs = ls.ls_cert_state.vstate
    ss = nes.nes_es.es_snapshots
    def builds(ss):
        for epoch in (7, 8, 9):  # every decoded group leaves mark, set and go
            ss = sn.rotate_snapshots(store, ss, ls, epoch)
        sn.freeze_drep_pulser_inputs(store, acc.ca_states, ist.cis_credential_stake, vs.vs_dreps)
        return ss

    ss = store.bulk_section(lambda: builds(ss))
    nes1 = dc.replace(nes, nes_es=dc.replace(nes.nes_es, es_snapshots=ss))
    say("v1", nes1)
    del nes, ls
    gc.collect()
    if mode in ("reap", "reap-later"):
        st.REAP_ROWS = 3
    if mode == "reap":  # the flush that retires the old groups, mid-reap
        after(st.StateStore, "_reap", 1)
    flush_ledger_state(store, nes1, b"v1")
    if mode == "reap-later":  # a later flush, with retired tables half reaped
        store.flush([], label=b"v1")
        after(st.StateStore, "_reap", 1)
        store.flush([], label=b"v2")
    kill()
    """
)

_MODES = {  # mode -> the anchor that must survive
    "load-snap": "v0",
    "load-gov": "v0",
    "load-pool-ids": "v0",
    "sums": "v0",
    "pools": "v0",
    "pulser": "v0",
    "pulser-accounts": "v0",
    "pool-ids": "v0",
    "release": "v0",
    "reap": "v0",
    "reap-later": "v1",
    "after": "v1",
}


@_needs_devnet
@pytest.mark.parametrize("mode", sorted(_MODES))
def test_sigkill_at_every_phase_leaves_one_anchor_and_its_groups(
    tmp_path: Path, mode: str
) -> None:
    d = tmp_path / "db"
    tests_dir = str(Path(__file__).resolve().parents[1])
    p = subprocess.run(
        [sys.executable, "-c", _CHILD, str(d), mode, tests_dir],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert p.returncode == -9, p.stdout[-2000:] + p.stderr[-2000:]
    lines = {ln.split()[0]: ln.split()[1:] for ln in p.stdout.splitlines()}
    want = _MODES[mode]
    digest, *gids = lines[want]
    with StateStore.open(d) as store:
        assert store.label == want.encode()
        anchor = sorted(store.anchor_groups())
        assert sorted(store.group_ids()) == anchor  # orphans retired on open
        assert set(map(int, gids)) <= set(anchor)
        snaps = [stored_snap_shot(store.open_group(int(g))) for g in gids]
        got = ",".join(hashlib.sha256(_enc(x)).hexdigest()[:16] for x in snaps)
        assert got == digest

        # the next build gets fresh table names, and every retired table is reaped
        def fill(g):
            assert not set(g.tables.values()) & set(store.dead_tables())

        store.building("stake", sn.STAKE_DDL, fill)  # the handle is dropped with it
        gc.collect()
        _reap_all(store, want.encode())
        live = {t for gid in store.group_ids() for t in _registry_tables(store, gid)}
        assert _group_tables(store) == live
    assert not Path(f"{d / store_mod.FILE_NAME}{store_mod.STAGING_SUFFIX}").exists()


def _registry_tables(store: StateStore, gid: int) -> list[str]:
    r = store._db.execute("SELECT tables FROM frozen_groups WHERE gid = ?", (gid,)).fetchone()
    return str(r[0]).split()


# -- scans, references and drops --------------------------------------------------------------


@_needs_devnet
def test_a_started_scan_keeps_its_rows_while_its_group_is_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A reader that holds only the row iterator: the group goes, the scan does not change.

    The scan's read transaction is its snapshot (WAL): the retire, the row deletes and the
    ``DROP TABLE`` commit on the writer while the scan steps on a reader connection, and
    the WAL checkpoint cannot overwrite the pages the scan still reads.
    """
    monkeypatch.setattr(sn, "_FETCH", 1)
    w, _ = _world(tmp_path, 23, 4)
    store = w.store
    try:
        nes = w.sys[-1]
        go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot.ss_active_stake.un_active_stake
        assert isinstance(go, FrozenMap)
        gid = go.group.gid
        want = list(go.ordered_rows())
        assert len(want) >= 3
        rows = go.ordered_rows()
        head = [next(rows)]
        ls = nes.nes_es.es_l_state
        ss = nes.nes_es.es_snapshots
        for epoch in (7, 8, 9):
            ss = rotate_snapshots(store, ss, ls, epoch)
        nes1 = _set_snapshots(nes, ss)
        del w.sys[:], go, nes, ls
        gc.collect()
        flush_ledger_state(store, nes1, b"v1")
        assert gid not in store.group_ids()
        _reap_all(store, b"v1")
        assert not any(t.startswith(f"g{gid}_") for t in _group_tables(store))
        assert head + list(rows) == want
        store.checkpoint()
    finally:
        store.close()


@_needs_devnet
def test_any_surviving_reference_keeps_a_group_and_nothing_else_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Try to drop a group early (a held delegator set, ``split_at`` rest, running scan) or
    to leak one (a discarded rotation, a build that failed half-way).
    """
    w, _ = _world(tmp_path, 24, 4)
    store = w.store
    try:
        nes = w.sys[-1]
        acc, ist, _ps, vs = _parts(nes)
        pulser = freeze_drep_pulser_inputs(
            store, acc.ca_states, ist.cis_credential_stake, vs.vs_dreps
        )
        drep, st = next(iter(pulser.dp_drep_state.ordered_items()))
        delegs_want = list(st.drep_delegs)
        head, rest = pulser.dp_accounts.split_at(2)
        rest_want = list(rest.ordered_rows())
        items = pulser.dp_instant_stake.ordered_items()
        first = next(items)
        mark = nes.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot
        pgid = pulser.group.gid
        # a rotation whose version is discarded (a mempool's tick, a lost fork)
        rotate_snapshots(store, nes.nes_es.es_snapshots, nes.nes_es.es_l_state, 7)
        # a build that fails after its active table committed
        monkeypatch.setattr(sn, "_reset_stake_pools_snap_shot", _boom)
        with pytest.raises(RuntimeError, match="boom"):
            rotate_snapshots(store, nes.nes_es.es_snapshots, nes.nes_es.es_l_state, 7)
        monkeypatch.undo()
        del pulser, head, drep, mark
        gc.collect()
        flush_ledger_state(store, nes, b"v1")
        # held: the set (its group), the rest view, the running scan
        assert pgid in store.group_ids()
        _reap_all(store, b"v1")
        assert list(st.drep_delegs) == delegs_want
        assert list(rest.ordered_rows()) == rest_want
        assert first[0] is not None and sum(1 for _ in items) >= 0
        anchor = set(store.anchor_groups())
        assert set(store.group_ids()) == anchor | {pgid}  # the two failed/discarded ones went
        del st, rest, items, first
        gc.collect()
        store.flush([], label=b"v1")
        assert set(store.group_ids()) == anchor
        _reap_all(store, b"v1")
        live = {t for gid in store.group_ids() for t in _registry_tables(store, gid)}
        assert _group_tables(store) == live
    finally:
        store.close()


def _boom(*_a: Any, **_k: Any) -> Any:
    raise RuntimeError("boom")


# -- the WAL after a boundary that a reader overlapped ----------------------------------------


def test_a_reader_across_a_bulk_build_does_not_leave_the_wal_at_the_builds_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scan open during the boundary makes its TRUNCATE checkpoint partial.

    The WAL then holds the whole build (about 0.9 GB for the DRep pulser's copies at 5.2 M
    accounts); without a size limit SQLite reuses the file from its start but never
    shrinks it, so it stays that large on disk, with its pages charged to the page cache,
    until the next boundary. The maintenance step (``StateStore.maintain``, follow-up 3)
    folds and truncates it once the reader ends; ``journal_size_limit`` bounds what any
    later reset leaves.
    """
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import KeyHashObj
    from vibe.cardano.ledger.core.keys import KeyHash
    from vibe.cardano.ledger.core.state.stake import StakeWithDelegation
    from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot

    limit = 256 * 1024
    monkeypatch.setattr(store_mod, "JOURNAL_SIZE_LIMIT", limit)
    rng = random.Random(7)

    def active(n: int) -> dict[Any, StakeWithDelegation]:
        return {
            KeyHashObj(KeyHash(rng.randbytes(28))): StakeWithDelegation(
                unsafe_non_zero(CompactCoin(rng.randrange(1, 1 << 40))), KeyHash(rng.randbytes(28))
            )
            for _ in range(n)
        }

    with StateStore.open(tmp_path) as store:
        store._attach_maintenance_driver()  # as S6's linked loop will (follow-up 4)
        wal = Path(f"{store.path}-wal")
        small = _materialize_snap_shot(store, active(50), {})
        rows = small.ss_active_stake.un_active_stake.ordered_rows()
        first = next(rows)  # a reader's read transaction pins the WAL

        def builds():
            big = _materialize_snap_shot(store, active(80_000), {})
            return big

        big = store.bulk_section(builds)
        assert wal.stat().st_size > 4 * limit  # the checkpoint could not truncate
        assert [first, *rows][-1] is not None  # the reader ends
        store.flush([], label=b"tip")  # a tip flush leaves the backlog to maintenance
        assert store.maintain() is True
        for i in range(3):
            store.flush([], label=f"after-{i}".encode())
        assert wal.stat().st_size <= limit
        assert len(big.ss_active_stake.un_active_stake) == 80_000


def test_a_reader_across_the_release_neither_blocks_it_nor_keeps_its_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The boundary's release with a scan open: it must not wait, and it must be redone.

    The ``TRUNCATE`` checkpoint waits for readers through the connection's busy handler
    (5 s by default) while the store's lock is held; it then checkpoints only part of the
    WAL, so the page drop that follows misses the pages the later checkpoint writes into
    the file (1.3 GB at 5.2 M accounts, measured with ``boundary_probe.py walpin``). The
    rest of the release is the maintenance step's (follow-up 3): a tip flush leaves it,
    and ``maintain`` completes it once the reader has gone.
    """
    import time

    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import KeyHashObj
    from vibe.cardano.ledger.core.keys import KeyHash
    from vibe.cardano.ledger.core.state.stake import StakeWithDelegation
    from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot

    rng = random.Random(8)

    def active(n: int) -> dict[Any, StakeWithDelegation]:
        return {
            KeyHashObj(KeyHash(rng.randbytes(28))): StakeWithDelegation(
                unsafe_non_zero(CompactCoin(rng.randrange(1, 1 << 40))), KeyHash(rng.randbytes(28))
            )
            for _ in range(n)
        }

    with StateStore.open(tmp_path) as store:
        store._attach_maintenance_driver()  # as S6's linked loop will (follow-up 4)
        wal = Path(f"{store.path}-wal")
        small = _materialize_snap_shot(store, active(50), {})
        rows = small.ss_active_stake.un_active_stake.ordered_rows()
        first = next(rows)  # a reader's read transaction pins the WAL
        drops: list[Path] = []
        monkeypatch.setattr(store_mod, "_drop_cached", drops.append)
        big_rows = active(20_000)

        def builds():
            _materialize_snap_shot(store, big_rows, {})
            t0 = time.perf_counter()
            return t0

        t0 = store.bulk_section(builds)
        released = time.perf_counter() - t0
        assert released < 1.0, released  # the release did not wait for the reader
        assert wal.stat().st_size > 0  # the checkpoint was partial
        n_drops = len(drops)
        assert [first, *rows][-1] is not None  # the reader ends
        store.flush([], label=b"after")
        assert len(drops) == n_drops  # not on the tip path
        assert store.maintain() is True
        assert wal.stat().st_size == 0  # the step truncated the WAL
        assert len(drops) > n_drops  # and dropped the pages the late checkpoint wrote
        store.flush([], label=b"again")
        assert store.maintain() is True
        assert len(drops) == n_drops + 1  # once


# -- the boundary's page drop is a store-internal switch (follow-up 2) -----------------------


@pytest.mark.parametrize("release", [True, False])
def test_the_bulk_page_drop_is_a_constructor_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, release: bool
) -> None:
    """``release_bulk_pages`` (default on): a bulk build drops the file's cached pages once.

    Off, the build's WAL is still checkpointed into the file and truncated; only the page
    drop is skipped. The two are measured against each other in
    ``benchmarks/state_store/linux/boundary_probe.py``.
    """
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import KeyHashObj
    from vibe.cardano.ledger.core.keys import KeyHash
    from vibe.cardano.ledger.core.state.stake import StakeWithDelegation
    from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot

    rng = random.Random(9)
    active = {
        KeyHashObj(KeyHash(rng.randbytes(28))): StakeWithDelegation(
            unsafe_non_zero(CompactCoin(rng.randrange(1, 1 << 40))), KeyHash(rng.randbytes(28))
        )
        for _ in range(5_000)
    }
    drops: list[Path] = []
    monkeypatch.setattr(store_mod, "_drop_cached", drops.append)
    kw = {} if release else {"release_bulk_pages": False}
    with StateStore.open(tmp_path, **kw) as store:
        wal = Path(f"{store.path}-wal")

        def builds():
            _materialize_snap_shot(store, active, {})
            _materialize_snap_shot(store, active, {})

        store.bulk_section(builds)
        assert wal.stat().st_size == 0  # checkpointed and truncated either way
        assert drops == ([store.path] if release else [])
        store.flush([], label=b"after")
        assert drops == ([store.path] if release else [])


# -- pool ids under a fresh load and a rollback (follow-up 2 adversarial review) -------------


def _pooled_active(pools: list[bytes], n: int, seed: int) -> dict[Any, Any]:
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import CompactCoin
    from vibe.cardano.ledger.core.credential import KeyHashObj
    from vibe.cardano.ledger.core.keys import KeyHash
    from vibe.cardano.ledger.core.state.stake import StakeWithDelegation

    rng = random.Random(seed)
    return {
        KeyHashObj(KeyHash(rng.randbytes(28))): StakeWithDelegation(
            unsafe_non_zero(CompactCoin(rng.randrange(1, 1 << 40))), KeyHash(pools[i % len(pools)])
        )
        for i in range(n)
    }


def test_a_stream_across_a_fresh_load_never_reads_its_pool_ids_in_the_new_file(
    tmp_path: Path,
) -> None:
    """A group's pool ids mean its own file's ``pool_ids``; a fresh load starts a new one.

    A stream fetched its batch from the old file; the fresh load swaps in a file whose
    dictionary numbers the pools differently. The rest of the batch must not be decoded
    through the new dictionary (here pool id 1 is ``a`` in the old file and ``c`` in the
    new one): the stream yields the old file's pools or fails (``StaleVersionError``,
    as a group of a replaced file does), never another pool.
    """
    from vibe.cardano.ledger.state_store import StaleVersionError
    from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot

    a, b, c = b"\x0a" * 28, b"\x0b" * 28, b"\x0c" * 28
    active = _pooled_active([a, b, c], 300, 31)
    want = {bytes(k.key_hash): bytes(v.swd_delegation) for k, v in active.items()}
    with StateStore.open(tmp_path) as store:
        snap = _materialize_snap_shot(store, active, {})
        store.flush([], label=b"v0")
        assert dict(store._db.execute("SELECT pool, id FROM pool_ids")) == {a: 1, b: 2, c: 3}
        items = snap.ss_active_stake.un_active_stake.ordered_items()
        got = [next(items)]
        store.loading(
            lambda: _materialize_snap_shot(store, _pooled_active([c], 5, 32), {}), fresh=True
        )
        assert dict(store._db.execute("SELECT pool, id FROM pool_ids")) == {c: 1}
        try:
            got.extend(items)
        except StaleVersionError:
            pass
        for k, v in got:
            assert bytes(v.swd_delegation) == want[bytes(k.key_hash)]


def test_a_rollback_never_empties_the_pool_names_a_reader_is_using(tmp_path: Path) -> None:
    """``pool_name`` on another thread while a failed build rolls back: no ``KeyError``.

    The cache hit path takes no lock; a rollback that emptied the shared dictionary in
    place between the hit test and the lookup made a reader of a committed group raise
    ``KeyError`` for a pool id that is in the file. The rollback must replace the cache
    instead (the reader's dictionary stays whole and right for committed ids).
    """
    from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot

    a, b = b"\x0a" * 28, b"\x0b" * 28
    with StateStore.open(tmp_path) as store:
        snap = _materialize_snap_shot(store, _pooled_active([a, b], 10, 33), {})
        store.flush([], label=b"v0")
        assert bytes(store.pool_name(1)) == a
        names = store._pool_names[1]
        x, y = b"\x0d" * 28, b"\x0e" * 28
        with pytest.raises(RuntimeError, match="boom"):

            def fill(g):
                store.assign_pool_ids([x])
                raise RuntimeError("boom")

            store.building("stake", sn.STAKE_DDL, fill)
        assert set(names) == {1, 2}  # the reader's dictionary is untouched by the rollback
        assert bytes(names[1]) == a and bytes(names[2]) == b
        # an id read back inside a build that rolls back is forgotten with it
        with pytest.raises(RuntimeError, match="boom"):

            def fill(g):
                store.assign_pool_ids([x])
                assert bytes(store.pool_name(3)) == x
                raise RuntimeError("boom")

            store.building("stake", sn.STAKE_DDL, fill)
        store.building("stake", sn.STAKE_DDL, lambda g: store.assign_pool_ids([y]))
        assert bytes(store.pool_name(3)) == y
        assert [bytes(v.swd_delegation) for v in snap.ss_active_stake.un_active_stake.values()]
