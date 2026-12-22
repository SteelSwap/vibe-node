"""M7.4.4c (VNODE-596): the mark/set/go stake snapshots and the DRep pulser state in the store.

* goldens and real 11.2.4 states round-trip byte for byte with their snapshots and the
  completed pulser's ``psDRepState`` held as frozen table groups;
* ``rotate_snapshots`` (``snapTransition``) over the store equals an in-memory
  transcription of Haskell's ``snapShotFromInstantStake`` / ``mkStakePoolSnapShot`` /
  ``calculatePoolDistr`` across epochs, with rollbacks across epoch boundaries and
  flushes that drop the groups no version refers to any more;
* the DRep pulser's boundary copies keep the boundary's values while the live tables move;
* a SIGKILL while a snapshot is built, before its flush, or inside the flush that drops
  groups, leaves the previous anchor with exactly its groups;
* key order: a frozen table iterates in Haskell ``Ord``; ``split_at`` is ``VMap.splitAt``;
  the streaming ``decodeVMap`` keeps its verdicts.
"""

from __future__ import annotations

import dataclasses
import gc
import hashlib
import json
import random
import subprocess
import sys
import textwrap
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder, decode_vmap, decode_vmap_into
from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import KeyHashObj
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.state.leios_committee import EMPTY_LEIOS_COMMITTEE
from vibe.cardano.ledger.core.state.snapshots import (
    GoSnapShot,
    MarkSnapShot,
    SetSnapShot,
    SnapShot,
    SnapShots,
    StakePoolSnapShot,
)
from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
from vibe.cardano.ledger.core.state_codec import (
    calculate_pool_distr,
    cred_ord,
    dec_credential,
    dec_credential_key,
    dec_stake_with_delegation,
    enc_credential,
    enc_snap_shots,
    enc_stake_with_delegation,
)
from vibe.cardano.ledger.eras.conway.state.vstate import enc_drep_state
from vibe.cardano.ledger.eras.shelley import ledger_state_codec as nes_codec
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.ledger.state_store.ledger import flush_ledger_state
from vibe.cardano.ledger.state_store.rows import cred_key
from vibe.cardano.ledger.state_store.snapshots import (
    FrozenMap,
    StoredPulserGovState,
    active_stake_split_at,
    freeze_drep_pulser_inputs,
    ledger_state_groups,
    rotate_snapshots,
    stored_snap_shot,
)

from .test_ledger_state_golden import CONSENSUS, DEVNET, DISK
from .test_state_store import (
    _block,
    _cred,
    _devnet_state,
    _needs_devnet,
    _parts,
    _World,
)

CONWAY = nes_codec.CONWAY
K = 6  # the model's rollback window (mainnet: 2160)
_U64 = 1 << 64


# -- goldens and real states ---------------------------------------------------------------


@pytest.mark.parametrize(("name", "era", "locate"), DISK, ids=[d[0] for d in DISK])
def test_golden_snapshots_are_store_tables(
    tmp_path: Path, name: str, era: nes_codec.EraCodec, locate: Callable[[bytes], tuple[int, int]]
) -> None:
    """Every consensus golden: mark/set/go are frozen groups; the bytes are unchanged."""
    data = (CONSENSUS / name).read_bytes()
    s, e = locate(data)
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(data[s:e], era, store)
        ss = nes.nes_es.es_snapshots
        for snap in _three(ss):
            assert isinstance(snap.ss_active_stake.un_active_stake, FrozenMap)
        assert set(store.anchor_groups()) == set(ledger_state_groups(nes))
        assert nes_codec.encode_new_epoch_state(nes, era) == data[s:e]
        ref = nes_codec.decode_new_epoch_state(data[s:e], era)
        assert nes == ref
        assert ss.ss_stake_mark_pool_distr == ref.nes_es.es_snapshots.ss_stake_mark_pool_distr


def _three(ss: SnapShots) -> tuple[SnapShot, SnapShot, SnapShot]:
    return ss.ss_stake_mark.ms_snap_shot, ss.ss_stake_set.ss_snap_shot, ss.ss_stake_go.gs_snap_shot


@_needs_devnet
def test_devnet_states_keep_snapshots_and_pulser_in_the_store(tmp_path: Path) -> None:
    """Real 11.2.4 states: three snapshot groups and the completed pulser's ``psDRepState``."""
    meta = json.loads((DEVNET / "apply_tx.meta.json").read_text())
    for raw in (_devnet_state(), bytes.fromhex(meta["mempool_start"]["nes_cbor"])):
        with StateStore.open(tmp_path) as store:
            nes = nes_codec.decode_new_epoch_state(raw, CONWAY, store)
            gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
            assert isinstance(gov, StoredPulserGovState)
            assert len(gov.ps_drep_state) > 0
            assert len(ledger_state_groups(nes)) == 4
            assert nes_codec.encode_new_epoch_state(nes, CONWAY) == raw
            ref = nes_codec.decode_new_epoch_state(raw, CONWAY)
            assert nes == ref
            assert gov == ref.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
            # the in-RAM part equals the reference: PoolDistr and per-pool aggregates
            for a, b in zip(_three(nes.nes_es.es_snapshots), _three(ref.nes_es.es_snapshots)):
                assert a.ss_stake_pools_snap_shot == b.ss_stake_pools_snap_shot
                assert a.ss_total_active_stake == b.ss_total_active_stake
                assert calculate_pool_distr(a) == calculate_pool_distr(b)


@_needs_devnet
def test_reattach_the_anchor_snapshots_after_a_restart(tmp_path: Path) -> None:
    raw = _devnet_state()
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(raw, CONWAY, store)
        flush_ledger_state(store, nes, b"v0")
        want = [_enc_snap(s) for s in _three(nes.nes_es.es_snapshots)]
        gids = ledger_state_groups(nes)[:3]
    del nes
    gc.collect()
    with StateStore.open(tmp_path) as store:
        assert store.label == b"v0"
        assert sorted(store.group_ids()) == sorted(store.anchor_groups())
        got = [_enc_snap(stored_snap_shot(store.open_group(g))) for g in gids]
    assert got == want


def _enc_snap(s: SnapShot) -> bytes:
    from vibe.cardano.ledger.core.state_codec import enc_snap_shot

    e = Enc(9)
    enc_snap_shot(e, s)
    return e.result()


# -- the in-memory reference (a transcription of the Haskell functions) ---------------------


def _ref_snap_shot(ist: Any, dstate: Any, pstate: Any) -> SnapShot:
    """``snapShotFromInstantStake`` in memory (SnapShots.hs:217-258, 589-631)."""
    active = dict(ist.resolve_instant_stake(dstate.ds_accounts).un_active_stake)
    total = sum(v.swd_stake.un_non_zero.un_compact_coin for v in active.values())
    nz = unsafe_non_zero(Coin(total if total else 1))

    def stake_of(creds: Any) -> int:
        out = 0
        for c in creds:
            v = active.get(c)
            if v is not None:
                out = (out + v.swd_stake.un_non_zero.un_compact_coin) % _U64
        return out

    pools = {}
    for pid, sps in pstate.ps_stake_pools.items():
        delegs = set(sps.sps_delegators)
        owners = frozenset(o for o in sps.sps_owners if KeyHashObj(o) in delegs)
        stake = stake_of(delegs)
        pools[pid] = StakePoolSnapShot(
            CompactCoin(stake),
            Fraction(stake, nz.un_non_zero.un_coin),
            owners,
            Coin(stake_of(KeyHashObj(o) for o in owners)),
            sps.sps_vrf,
            sps.sps_bls_key,
            sps.sps_pledge,
            sps.sps_cost,
            sps.sps_margin,
            len(delegs),
            sps.sps_account_id,
        )
    return SnapShot(ActiveStake(active), nz, pools)


def _ref_rotate(ss: SnapShots, ls: Any, epoch: int) -> SnapShots:
    """``snapTransition`` in memory (Snap.hs:94-104)."""
    cs = ls.ls_cert_state
    mark = _ref_snap_shot(ls.ls_utxo_state.utxos_instant_stake, cs.dstate, cs.pstate)
    old = ss.ss_stake_mark.ms_snap_shot
    return SnapShots(
        MarkSnapShot(mark, epoch, 0),
        calculate_pool_distr(mark),
        SetSnapShot(old, calculate_pool_distr(old), EMPTY_LEIOS_COMMITTEE),
        GoSnapShot(ss.ss_stake_set.ss_snap_shot),
        ls.ls_utxo_state.utxos_fees,
    )


def _set_snapshots(nes: Any, ss: SnapShots) -> Any:
    return dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, es_snapshots=ss))


def _boundary(w: _World, epoch: int) -> None:
    """An epoch boundary on both chains: SNAP over the store and in memory."""
    s, r = w.sys[-1], w.ref[-1]
    w.sys.append(
        _set_snapshots(
            s, rotate_snapshots(w.store, s.nes_es.es_snapshots, s.nes_es.es_l_state, epoch)
        )
    )
    w.ref.append(_set_snapshots(r, _ref_rotate(r.nes_es.es_snapshots, r.nes_es.es_l_state, epoch)))


def _check_snapshots(w: _World, i: int) -> None:
    s, r = w.sys[i].nes_es.es_snapshots, w.ref[i].nes_es.es_snapshots
    es, er = Enc(9), Enc(9)
    enc_snap_shots(es, s)
    enc_snap_shots(er, r)
    assert es.result() == er.result()
    assert s.ss_stake_mark_pool_distr == r.ss_stake_mark_pool_distr
    assert s.ss_stake_set.ss_pool_distr == r.ss_stake_set.ss_pool_distr
    for a, b in zip(_three(s), _three(r)):
        assert a.ss_total_active_stake == b.ss_total_active_stake
        assert a.ss_stake_pools_snap_shot == b.ss_stake_pools_snap_shot
        assert len(a.ss_active_stake.un_active_stake) == len(b.ss_active_stake.un_active_stake)


def _referenced(w: _World) -> set[int]:
    return {g for nes in w.sys for g in ledger_state_groups(nes)}


@_needs_devnet
@pytest.mark.parametrize("seed", [11, 12, 13])
def test_rotation_matches_the_in_memory_reference(tmp_path: Path, seed: int) -> None:
    """Blocks, epoch boundaries, rollbacks across them, flushes that collect groups.

    The model's pool delegator sets drift from the accounts' pool delegations on
    purpose (``_block`` changes them independently) and balances reach 2^64: the per-pool
    stake must follow ``spsDelegators`` (``mkStakePoolSnapShot``), and Word64 sums wrap.
    """
    rng = random.Random(seed)
    raw = _devnet_state()
    store = StateStore.open(tmp_path)
    w = _World(
        store,
        [nes_codec.decode_new_epoch_state(raw, CONWAY, store)],
        [nes_codec.decode_new_epoch_state(raw, CONWAY)],
    )
    pool_ids = [rng.randbytes(28) for _ in range(40)] + [
        bytes(p) for p in _parts(w.ref[0])[2].ps_stake_pools
    ]
    epoch, boundaries, crossed, flushes = 100, 0, 0, 0
    try:
        for step in range(90):
            r = rng.random()
            if r < 0.12 and len(w.sys) > 1:
                n = rng.randrange(1, min(K, len(w.sys) - 1) + 1)
                tips = w.sys[-n:]
                if any(
                    t.nes_es.es_snapshots is not w.sys[-n - 1].nes_es.es_snapshots for t in tips
                ):
                    crossed += 1  # this rollback undoes an epoch boundary
                del w.sys[-n:], w.ref[-n:], tips  # (a held version keeps its groups alive)
            elif r < 0.27:
                epoch += 1
                boundaries += 1
                _boundary(w, epoch)
            else:
                _block(w, rng, pool_ids)
            if len(w.sys) > K + 1:
                j = len(w.sys) - 1 - K
                flush_ledger_state(store, w.sys[j], f"slot-{step}".encode())
                del w.sys[:j], w.ref[:j]
                flushes += 1
                gc.collect()
                # one more flush-time collection now that dropped versions are gone
                store.flush([], label=f"slot-{step}".encode())
                live = _referenced(w)
                assert set(store.anchor_groups()) <= live
                assert set(store.group_ids()) == live
            for i in {len(w.sys) - 1, rng.randrange(len(w.sys))}:
                _check_snapshots(w, i)
        assert boundaries >= 5 and flushes > 0 and crossed > 0
        for i in range(len(w.sys)):
            _check_snapshots(w, i)
            assert nes_codec.encode_new_epoch_state(
                w.sys[i], CONWAY
            ) == nes_codec.encode_new_epoch_state(w.ref[i], CONWAY)
    finally:
        store.close()


@_needs_devnet
def test_drep_pulser_copies_keep_the_boundary_values(tmp_path: Path) -> None:
    """``dpAccounts``/``dpInstantStake``/``dpDRepState`` are the boundary's, all epoch."""
    rng = random.Random(5)
    raw = _devnet_state()
    store = StateStore.open(tmp_path)
    w = _World(
        store,
        [nes_codec.decode_new_epoch_state(raw, CONWAY, store)],
        [nes_codec.decode_new_epoch_state(raw, CONWAY)],
    )
    pool_ids = [rng.randbytes(28) for _ in range(40)] + [
        bytes(p) for p in _parts(w.ref[0])[2].ps_stake_pools
    ]
    try:
        for _ in range(8):
            _block(w, rng, pool_ids)
        acc, ist, _ps, vs = _parts(w.sys[-1])
        racc, rist, _rps, rvs = _parts(w.ref[-1])
        frozen = freeze_drep_pulser_inputs(
            store, acc.ca_states, ist.cis_credential_stake, vs.vs_dreps
        )
        want = (dict(racc.ca_states), dict(rist.cis_credential_stake), _dreps_bytes(rvs.vs_dreps))
        for step in range(30):  # the live maps move on and are flushed past the boundary
            _block(w, rng, pool_ids)
            if len(w.sys) > K + 1:
                j = len(w.sys) - 1 - K
                flush_ledger_state(store, w.sys[j], f"s{step}".encode())
                del w.sys[:j], w.ref[:j]
        assert dict(frozen.dp_accounts) == want[0]
        assert dict(frozen.dp_instant_stake) == want[1]
        assert _dreps_bytes(frozen.dp_drep_state) == want[2]
        assert [k for k, _v in frozen.dp_accounts.ordered_items()] == sorted(want[0], key=cred_ord)
        assert frozen.group.gid in store.group_ids()  # alive: a live handle holds it
    finally:
        store.close()


def _dreps_bytes(m: Any) -> bytes:
    e = Enc(9)
    e.map_(m, enc_credential, enc_drep_state, key=cred_ord)
    return e.result()


# -- crash safety --------------------------------------------------------------------------

_CRASH_CHILD = textwrap.dedent(
    """
    import gc, hashlib, os, signal, sys
    sys.path.insert(0, sys.argv[3])
    from ledger.test_state_store import _devnet_state
    from vibe.cardano.ledger.core._encoder import Enc
    from vibe.cardano.ledger.core.state_codec import enc_snap_shot
    from vibe.cardano.ledger.eras.shelley import ledger_state_codec as c
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store import snapshots as sn
    from vibe.cardano.ledger.state_store.ledger import flush_ledger_state

    path, mode = sys.argv[1], sys.argv[2]
    store = StateStore.open(path)
    nes = c.decode_new_epoch_state(_devnet_state(), c.CONWAY, store)
    flush_ledger_state(store, nes, b"v0")

    def digest(n):
        out = []
        ss = n.nes_es.es_snapshots
        for snap in (ss.ss_stake_mark.ms_snap_shot, ss.ss_stake_set.ss_snap_shot,
                     ss.ss_stake_go.gs_snap_shot):
            e = Enc(9)
            enc_snap_shot(e, snap)
            out.append(hashlib.sha256(e.result()).hexdigest()[:16])
        return ",".join(out)

    print("v0", digest(nes), " ".join(map(str, sn.ledger_state_groups(nes))), flush=True)
    kill = lambda *a, **k: os.kill(os.getpid(), signal.SIGKILL)
    if mode == "build":  # inside the transaction, after the INSERT ... SELECT
        sn._total_active_stake = kill
    ss = nes.nes_es.es_snapshots
    for epoch in (7, 8):
        ss = sn.rotate_snapshots(store, ss, nes.nes_es.es_l_state, epoch)
    import dataclasses as dc
    nes1 = dc.replace(nes, nes_es=dc.replace(nes.nes_es, es_snapshots=ss))
    print("v1", digest(nes1), " ".join(map(str, sn.ledger_state_groups(nes1))), flush=True)
    if mode == "built":  # built, never flushed
        kill()
    del nes
    gc.collect()
    if mode == "drop":  # the flush has dropped the old groups, not yet committed
        orig = StateStore._collect_groups

        def boom(self, keep):
            dropped = orig(self, keep)
            if dropped:
                kill()
            return dropped

        StateStore._collect_groups = boom
    flush_ledger_state(store, nes1, b"v1")
    kill()
    """
)


@_needs_devnet
@pytest.mark.parametrize("mode", ["build", "built", "drop", "after"])
def test_sigkill_around_a_rotation_leaves_the_old_or_the_new_anchor(
    tmp_path: Path, mode: str
) -> None:
    d = tmp_path / "db"
    tests_dir = str(Path(__file__).resolve().parents[1])
    p = subprocess.run(
        [sys.executable, "-c", _CRASH_CHILD, str(d), mode, tests_dir],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert p.returncode == -9, p.stderr[-2000:]
    lines = {ln.split()[0]: ln.split()[1:] for ln in p.stdout.splitlines()}
    want = "v1" if mode == "after" else "v0"
    digest, *gids = lines[want]
    with StateStore.open(d) as store:
        assert store.label == want.encode()
        assert sorted(store.anchor_groups()) == sorted(map(int, gids))
        assert sorted(store.group_ids()) == sorted(map(int, gids))  # orphans retired on open
        # mark, set and go of the surviving anchor, reattached from their groups
        snaps = [stored_snap_shot(store.open_group(int(g))) for g in gids[:3]]
        got = ",".join(hashlib.sha256(_enc_snap(x)).hexdigest()[:16] for x in snaps)
        assert got == digest
        live = {
            f"g{g}_{s}"
            for g in store.group_ids()
            for s in ("active", "pools", "dreps", "drep_delegators", "accounts", "instant_stake")
        }
        for g in store.group_ids():
            assert {f"g{g}_active", f"g{g}_dreps"} & _group_tables(store)
        assert _group_tables(store) - live <= set(store.dead_tables())
        for _ in range(100):  # flushes reap the retired tables, then none is left
            if not store.dead_tables():
                break
            store.flush([], label=want.encode())
        assert not store.dead_tables()
        assert _group_tables(store) <= live


def _group_tables(store: StateStore) -> set[str]:
    rows = store._db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {t for (t,) in rows if t.startswith("g") and t[1:2].isdigit()}


@_needs_devnet
def test_retired_groups_are_reaped_a_bounded_number_of_rows_per_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retired group's tables lose at most ``REAP_ROWS`` rows per flush, then go."""
    from vibe.cardano.ledger.state_store import store as store_mod

    monkeypatch.setattr(store_mod, "REAP_ROWS", 2)
    raw = _devnet_state()
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(raw, CONWAY, store)
        flush_ledger_state(store, nes, b"v0")
        gids = ledger_state_groups(nes)
        ls = nes.nes_es.es_l_state
        ss = nes.nes_es.es_snapshots
        with store.bulk_section():
            for epoch in (7, 8, 9):  # the decoded mark, set and go leave the snapshots
                ss = rotate_snapshots(store, ss, ls, epoch)
        nes1 = dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, es_snapshots=ss))
        del nes
        gc.collect()
        flush_ledger_state(store, nes1, b"v1")
        retired = set(gids[:3]) - set(store.group_ids())
        assert retired == set(gids[:3])
        dead = set(store.dead_tables())
        assert dead == {f"g{g}_{t}" for g in retired for t in ("active", "pools")}
        total = sum(_rows(store, t) for t in dead)
        flushes = 0
        while store.dead_tables():
            left = sum(_rows(store, t) for t in store.dead_tables() if t in _group_tables(store))
            store.flush([], label=b"v1")
            flushes += 1
            now = sum(_rows(store, t) for t in store.dead_tables() if t in _group_tables(store))
            assert left - now <= 2
        assert flushes >= total // 2
        assert not (_group_tables(store) & dead)
        for g in ledger_state_groups(nes1)[:3]:
            assert stored_snap_shot(store.open_group(g)).ss_stake_pools_snap_shot


def _rows(store: StateStore, t: str) -> int:
    return int(store._db.execute(f"SELECT count(*) FROM {t}").fetchone()[0])


# -- key order, split_at, streaming decodeVMap ---------------------------------------------

_creds = st.lists(st.binary(min_size=28, max_size=28), min_size=0, max_size=60, unique=True)


def _swd(rng: random.Random) -> StakeWithDelegation:
    return StakeWithDelegation(
        unsafe_non_zero(CompactCoin(rng.randrange(1, _U64))), KeyHash(rng.randbytes(28))
    )


@settings(max_examples=40, deadline=None)
@given(
    hashes=_creds, flags=st.lists(st.booleans(), min_size=60, max_size=60), cut=st.integers(0, 70)
)
def test_frozen_active_stake_is_in_haskell_ord(
    tmp_path_factory: pytest.TempPathFactory, hashes: list[bytes], flags: list[bool], cut: int
) -> None:
    from vibe.cardano.ledger.core.credential import ScriptHashObj
    from vibe.cardano.ledger.core.keys import ScriptHash
    from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot

    rng = random.Random(len(hashes))
    creds = [
        ScriptHashObj(ScriptHash(h)) if f else KeyHashObj(KeyHash(h))
        for h, f in zip(hashes, flags, strict=False)
    ]
    active = {c: _swd(rng) for c in creds}
    with StateStore.open(tmp_path_factory.mktemp("s")) as store:
        snap = _materialize_snap_shot(store, active, {})
        m = snap.ss_active_stake.un_active_stake
        assert isinstance(m, FrozenMap)
        assert list(m) == sorted(creds, key=cred_ord)
        assert dict(m.items()) == active
        head, rest = active_stake_split_at(snap.ss_active_stake, cut)
        order = sorted(creds, key=cred_ord)
        assert [k for k, _v in head] == order[:cut]
        assert list(rest.un_active_stake) == order[cut:]
        assert len(rest.un_active_stake) == len(order[cut:])
        for c in order[:cut]:
            assert c not in rest.un_active_stake
        e1, e2 = Enc(9), Enc(9)
        e1.map_(m, enc_credential, enc_stake_with_delegation, key=cred_ord)
        e2.map_(active, enc_credential, enc_stake_with_delegation, key=cred_ord)
        assert e1.result() == e2.result()


@pytest.mark.parametrize("version", [1, 2, 9])
@pytest.mark.parametrize("dup", [False, True])
@pytest.mark.parametrize("indef", [False, True])
def test_streamed_decode_vmap_keeps_the_verdicts(version: int, dup: bool, indef: bool) -> None:
    rng = random.Random(version * 7 + dup + 2 * indef)
    creds = [_cred(rng) for _ in range(30)]
    if dup:
        creds.append(creds[3])
    e = Enc(version)
    if indef:
        e.buf.append(0xBF)
    else:
        e.map_len(len(creds))
    for c in creds:
        enc_credential(e, c)
        enc_stake_with_delegation(e, _swd(rng))
    if indef:
        e.buf.append(0xFF)
    data = e.result()

    def mem() -> Any:
        d = VersionedDecoder(data, version)
        return decode_vmap(d, dec_credential, dec_stake_with_delegation, key=cred_ord)

    def streamed() -> Any:
        d = VersionedDecoder(data, version)
        seen: dict[bytes, Any] = {}

        def sink(it: Any) -> int:
            for k, v in it:
                seen[k] = v
            return len(seen)

        decode_vmap_into(d, dec_credential_key, lambda d, _k: dec_stake_with_delegation(d), sink)
        return {k: seen[k] for k in sorted(seen)}

    try:
        want: Any = mem()
    except DecoderError as err:
        with pytest.raises(type(err), match=str(err)[:40].replace("(", r"\(").replace(")", r"\)")):
            streamed()
        return
    got = streamed()
    assert list(got) == [cred_key(c) for c in want]
    assert list(got.values()) == list(want.values())
