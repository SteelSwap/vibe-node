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
* the reward pulser's ``fvAddrsRew`` (M7.4.15b): a version's account keys over a flushed
  anchor with a diff, kept while the accounts move on, and referenced by its holder.
"""

from __future__ import annotations

import contextlib
import dataclasses
import gc
import hashlib
import json
import os
import random
import subprocess
import sys
import textwrap
from collections.abc import Callable, Iterator
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder, decode_vmap, decode_vmap_into
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import Encoder, encode_map
from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import (
    cred_ord,
    key_hash_obj,
)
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
    DRepPulserAccount,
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

# An exception raised while Python runs a GC callback is printed and dropped ("Exception
# ignored while calling GC callback"), and pytest only reports it as a
# ``PytestUnraisableExceptionWarning``. Hypothesis installs a GC callback
# (``junkdrawer.gc_callback``), so pytest-timeout's ``Failed`` from a SIGALRM that lands
# during a collection ended as a warning and a PASSED test (on CI: the rotation test's seed
# 12 and both pool-churn cases of seed 42). As an error, such a test fails instead
# (``test_an_exception_in_a_gc_callback_fails_the_test``).
_UNRAISABLE_IS_AN_ERROR = "error::pytest.PytestUnraisableExceptionWarning"
pytestmark = pytest.mark.filterwarnings(_UNRAISABLE_IS_AN_ERROR)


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

    e = Encoder(Version(9))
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
        owners = frozenset(o for o in sps.sps_owners if key_hash_obj(o) in delegs)
        stake = stake_of(delegs)
        pools[pid] = StakePoolSnapShot(
            CompactCoin(stake),
            Fraction(stake, nz.un_non_zero.un_coin),
            owners,
            Coin(stake_of(key_hash_obj(o) for o in owners)),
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
    es, er = Encoder(Version(9)), Encoder(Version(9))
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


@contextlib.contextmanager
def _without_the_cyclic_gc() -> Iterator[None]:
    """Run the body with the cyclic GC off, and fail if any collection ran in it.

    A frozen group is retired by the first flush after its last handle is dropped
    (``StateStore._collect_groups``: ``frozen_groups`` minus the anchor's groups minus the
    live ``FrozenGroup`` handles). No handle is in a reference cycle, so dropping the
    versions that hold one frees it at once, and the flush retires the group without a
    collection. The flush loops below check exactly that by running with the cyclic GC off.
    They used to call ``gc.collect()`` after every flush instead: a full collection costs
    as much as the whole heap, and an xdist worker's heap holds everything it ran before
    (about 1.4 s a collection on CI's smaller runners, 62 collections in seed 12, the 60 s
    timeout). A collection run here anyway (an explicit ``gc.collect()``) fails the test, so
    the loops' cost never depends on the worker's heap again.
    """
    runs: list[int] = []

    def seen(phase: str, info: dict[str, int]) -> None:
        if phase == "start":
            runs.append(info["generation"])

    was = gc.isenabled()
    gc.disable()
    gc.callbacks.append(seen)
    try:
        yield
    finally:
        gc.callbacks.remove(seen)
        if was:
            gc.enable()
    assert not runs, f"{len(runs)} garbage collections ran inside the flush loop: {runs}"


_GC_CALLBACK_CHILD = textwrap.dedent(
    """
    import gc
    import pytest

    pytestmark = pytest.mark.filterwarnings(FILTER)


    def test_a_timeout_lands_in_a_gc_callback():
        def callback(phase, info):
            if phase == "start":
                gc.callbacks.remove(callback)
                pytest.fail("Timeout (>60.0s) from pytest-timeout.")  # the handler's raise

        gc.callbacks.append(callback)
        gc.collect()
    """
)


def test_an_exception_in_a_gc_callback_fails_the_test(tmp_path: Path) -> None:
    """The swallowed timeout (``pytestmark``, above) ends as a failure, not a warning.

    A child pytest runs one test whose GC callback raises pytest-timeout's ``Failed``,
    under this module's filter; without the filter the same test passes with a warning.
    """
    assert pytestmark.args == (_UNRAISABLE_IS_AN_ERROR,)
    results = {}
    for name, flt in (("with", repr(_UNRAISABLE_IS_AN_ERROR)), ("without", repr("default"))):
        (tmp_path / name).mkdir()
        f = tmp_path / name / "test_child.py"
        f.write_text(_GC_CALLBACK_CHILD.replace("FILTER", flt))
        cmd = [sys.executable, "-m", "pytest", "-q", "-c", os.devnull, "--rootdir", str(f.parent)]
        cmd += ["-p", "no:cacheprovider", str(f)]
        env = {**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}  # pytest's own plugins only
        results[name] = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
    out = results["with"].stdout
    assert results["with"].returncode == 1 and "1 failed" in out, out
    assert "PytestUnraisableExceptionWarning" in out, out
    out = results["without"].stdout
    assert results["without"].returncode == 0 and "1 passed" in out, out


@_needs_devnet
@pytest.mark.parametrize("seed", [11, 12, 13])
def test_rotation_matches_the_in_memory_reference(tmp_path: Path, seed: int) -> None:
    """Blocks, epoch boundaries, rollbacks across them, flushes that collect groups.

    The model's pool delegator sets drift from the accounts' pool delegations on
    purpose (``_block`` changes them independently) and balances reach 2^64: the per-pool
    stake must follow ``spsDelegators`` (``mkStakePoolSnapShot``), and Word64 sums wrap.
    The flushes retire every group no live version refers to with the cyclic GC off
    (``_without_the_cyclic_gc``): reference counting alone frees a dropped version's handles.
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
        with _without_the_cyclic_gc():
            for step in range(90):
                r = rng.random()
                if r < 0.12 and len(w.sys) > 1:
                    n = rng.randrange(1, min(K, len(w.sys) - 1) + 1)
                    tips = w.sys[-n:]
                    if any(
                        t.nes_es.es_snapshots is not w.sys[-n - 1].nes_es.es_snapshots
                        for t in tips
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
                    # one more flush-time collection now that the dropped versions are gone
                    # (freed by their last reference, no collection: _without_the_cyclic_gc)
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
        assert dict(frozen.dp_accounts) == _pulser_view(want[0])
        assert dict(frozen.dp_instant_stake) == want[1]
        assert _dreps_bytes(frozen.dp_drep_state) == want[2]
        assert [k for k, _v in frozen.dp_accounts.ordered_items()] == sorted(want[0], key=cred_ord)
        assert frozen.group.gid in store.group_ids()  # alive: a live handle holds it
    finally:
        store.close()


def _dreps_bytes(m: Any) -> bytes:
    e = Encoder(Version(9))
    encode_map(e, enc_credential, enc_drep_state, m, key=cred_ord)
    return e.result()


def _pulser_view(accounts: Any) -> dict[Any, DRepPulserAccount]:
    """What the DRep pulser reads of each account (``computeDRepDistr``, DRepPulser.hs:200-242)."""
    return {
        c: DRepPulserAccount(s.balance, s.stake_pool_delegation, s.drep_delegation)
        for c, s in accounts.items()
    }


# -- pool ids and the narrow pulser copy (follow-up 2, decided 2026-12-22) ----------------


def _pool_types(store: StateStore, table: str) -> dict[str, int]:
    q = f"SELECT typeof(pool), count(*) FROM {table} GROUP BY 1"
    return {t: int(n) for t, n in store._db.execute(q)}


@_needs_devnet
def test_snapshot_tables_store_registered_pools_as_small_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``active`` stake table holds a pool id; the pulser's ``accounts`` keeps the hash.

    Registered pools (and the pools the version's diffs name) get an id in the store-wide
    ``pool_ids`` dictionary; an anchor row naming a pool the dictionary lacks keeps the
    hash (here: delegations to unregistered pools flushed before the boundary). The
    snapshot's CBOR and ``PoolDistr`` stay the in-memory reference's.

    Elder's decision of 2026-12-23 (questions 21/25): ids only in ``active``. The DRep
    pulser's accounts copy stores the 28-byte pool key hash (the fastest copy measured,
    no ``pool_ids`` join), assigns no ids and never reads the dictionary back.
    """
    rng = random.Random(21)
    raw = _devnet_state()
    store = StateStore.open(tmp_path)
    w = _World(
        store,
        [nes_codec.decode_new_epoch_state(raw, CONWAY, store)],
        [nes_codec.decode_new_epoch_state(raw, CONWAY)],
    )
    unregistered = [rng.randbytes(28) for _ in range(40)]
    try:
        for step in range(40):  # unregistered pools reach the anchor through flushes
            _block(w, rng, unregistered)
            if len(w.sys) > K + 1:
                j = len(w.sys) - 1 - K
                flush_ledger_state(store, w.sys[j], f"s{step}".encode())
                del w.sys[:j], w.ref[:j]
        _boundary(w, 101)
        _check_snapshots(w, len(w.sys) - 1)
        mark = w.sys[-1].nes_es.es_snapshots.ss_stake_mark.ms_snap_shot
        active = mark.ss_active_stake.un_active_stake.group.tables["active"]
        types = _pool_types(store, active)
        assert types.get("integer", 0) > 0 and types.get("blob", 0) > 0, types
        registered = {bytes(p) for p in _parts(w.ref[-1])[2].ps_stake_pools}
        named = dict(store._db.execute("SELECT id, pool FROM pool_ids"))
        assert registered <= set(named.values())
        # every hash left in a row is a pool the dictionary does not hold
        blobs = {
            p
            for (p,) in store._db.execute(f"SELECT pool FROM {active} WHERE typeof(pool) = 'blob'")
        }
        assert not blobs & set(named.values())
        assert all(len(p) == 28 for p in blobs)
        acc, ist, _ps, vs = _parts(w.sys[-1])
        assert acc.ca_states.node.lineage.cumulative(acc.ca_states.node)  # a diff to copy
        calls: list[list[bytes]] = []
        real_assign = StateStore.assign_pool_ids

        def counted(self: StateStore, pools: Any) -> None:
            calls.append(list(pools))
            real_assign(self, calls[-1])

        monkeypatch.setattr(StateStore, "assign_pool_ids", counted)
        pulser = freeze_drep_pulser_inputs(
            store, acc.ca_states, ist.cis_credential_stake, vs.vs_dreps
        )
        assert calls == []  # the pulser copy assigns no pool ids
        table = pulser.group.tables["accounts"]
        ptypes = _pool_types(store, table)
        assert "integer" not in ptypes and ptypes.get("blob", 0) > 0, ptypes
        lens = {n for (n,) in store._db.execute(f"SELECT DISTINCT length(pool) FROM {table}")}
        assert lens <= {28, None}, lens
        # the hashes include pools the dictionary holds (registered) and lacks (unregistered)
        held = {p for (p,) in store._db.execute(f"SELECT pool FROM {table}")} - {None}
        assert held & set(named.values()) and held - set(named.values())

        def no_ids(*_a: Any, **_k: Any) -> Any:
            raise AssertionError("the pulser copy read the pool-id dictionary")

        monkeypatch.setattr(StateStore, "pool_name", no_ids)
        assert dict(pulser.dp_accounts) == _pulser_view(_parts(w.ref[-1])[0].ca_states)
    finally:
        store.close()


@_needs_devnet
def test_drep_pulser_accounts_copy_only_what_the_pulser_reads(tmp_path: Path) -> None:
    """``dpAccounts`` keeps balance, pool and DRep delegation; the deposit is never read.

    ``computeDRepDistr`` reads ``balanceAccountStateL``, ``stakePoolDelegationAccountStateL``
    and ``dRepDelegationAccountStateL`` (DRepPulser.hs:200-242), ``defaultStakePoolVote``
    the DRep delegation (Governance.hs:564-581), ``done``/``pulseM`` the size and key order
    (DRepPulser.hs:293-300); a pulser is never encoded (``DRPulsing`` encodes as
    ``DRComplete`` of ``finishDRepPulser``, DRepPulser.hs:468-472).
    """
    raw = _devnet_state()
    with StateStore.open(tmp_path) as store:
        nes = nes_codec.decode_new_epoch_state(raw, CONWAY, store)
        ref = nes_codec.decode_new_epoch_state(raw, CONWAY)
        acc, ist, _ps, vs = _parts(nes)
        pulser = freeze_drep_pulser_inputs(
            store, acc.ca_states, ist.cis_credential_stake, vs.vs_dreps
        )
        cols = [
            r[1]
            for r in store._db.execute(f"PRAGMA table_info({pulser.group.tables['accounts']})")
        ]
        assert cols == ["key", "balance", "pool", "drep"]
        racc, rist, _rps, rvs = _parts(ref)
        assert dict(pulser.dp_accounts) == _pulser_view(racc.ca_states)
        assert dict(pulser.dp_instant_stake) == dict(rist.cis_credential_stake)
        assert _dreps_bytes(pulser.dp_drep_state) == _dreps_bytes(rvs.vs_dreps)
        assert len(pulser.dp_accounts) == len(racc.ca_states)


def _delegate(w: _World, pool: bytes) -> None:
    """A new version on both chains: one new account, 5 ADA, delegated to ``pool``."""
    from vibe.cardano.ledger.eras.conway.state.account import ConwayAccountState

    from .test_state_store import _with_parts

    cred = key_hash_obj(hashlib.sha256(pool).digest()[:28])
    st_ = ConwayAccountState(CompactCoin(5_000_000), CompactCoin(2_000_000), pool, None)
    for chain in (w.sys, w.ref):
        acc, ist, ps, vs = _parts(chain[-1])
        chain.append(_with_parts(chain[-1], acc.with_delta({cred: st_}), ist, ps, vs))


def test_a_schema_3_store_is_refused_not_reinterpreted(tmp_path: Path) -> None:
    """Follow-up 6 review: a schema-3 file's pulser ``accounts`` pool column holds ids.

    Schema 4 reads that column as the 28-byte key hash, so an id would become a 1- or
    2-byte "pool". Opening a schema-3 file must fail instead of reading it.
    """
    import sqlite3

    from vibe.cardano.ledger.state_store.store import FILE_NAME, SCHEMA_VERSION

    assert SCHEMA_VERSION == 4
    StateStore.open(tmp_path).close()
    db = sqlite3.connect(tmp_path / FILE_NAME)
    db.execute("UPDATE meta SET value = 3 WHERE key = 'schema'")
    db.commit()
    db.close()
    with pytest.raises(RuntimeError, match="schema 3, expected 4"):
        StateStore.open(tmp_path)


@_needs_devnet
def test_pool_ids_survive_a_rolled_back_build_and_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An id assigned in a build that rolls back is never read back as that pool.

    The failed build gives pool ``x`` an id; the rollback discards it, the version is
    rolled back, and the next build gives the same id to pool ``y``. The snapshot built
    then decodes ``y``; after a restart the anchor's snapshots decode as before.
    """
    from vibe.cardano.ledger.state_store import snapshots as sn

    raw = _devnet_state()
    store = StateStore.open(tmp_path)
    w = _World(
        store,
        [nes_codec.decode_new_epoch_state(raw, CONWAY, store)],
        [nes_codec.decode_new_epoch_state(raw, CONWAY)],
    )
    x, y = b"\x11" * 28, b"\x22" * 28
    try:
        _delegate(w, x)
        real = sn._total_active_stake

        def boom(*_a: Any, **_k: Any) -> Any:
            raise RuntimeError("injected")

        monkeypatch.setattr(sn, "_total_active_stake", boom)
        s = w.sys[-1]
        with pytest.raises(RuntimeError, match="injected"):
            rotate_snapshots(store, s.nes_es.es_snapshots, s.nes_es.es_l_state, 101)
        monkeypatch.setattr(sn, "_total_active_stake", real)
        del w.sys[-1], w.ref[-1], s  # the version naming x is rolled back
        assert x not in {p for (p,) in store._db.execute("SELECT pool FROM pool_ids")}
        _delegate(w, y)
        _boundary(w, 101)
        _check_snapshots(w, len(w.sys) - 1)
        mark = w.sys[-1].nes_es.es_snapshots.ss_stake_mark.ms_snap_shot
        ys = [
            v
            for v in mark.ss_active_stake.un_active_stake.values()
            if bytes(v.swd_delegation) == y
        ]
        assert len(ys) == 1
        flush_ledger_state(store, w.sys[-1], b"v1")
        want = [_enc_snap(v) for v in _three(w.sys[-1].nes_es.es_snapshots)]
        gids = ledger_state_groups(w.sys[-1])[:3]
    finally:
        store.close()
    del w
    gc.collect()
    with StateStore.open(tmp_path) as store:
        assert [_enc_snap(stored_snap_shot(store.open_group(g))) for g in gids] == want


def _devnet_raw(which: str) -> bytes:
    """One of the two real 11.2.4 devnet states (the V2 snapshot, or apply_tx's start)."""
    if which == "snapshot":
        return _devnet_state()
    meta = json.loads((DEVNET / "apply_tx.meta.json").read_text())
    return bytes.fromhex(meta["mempool_start"]["nes_cbor"])


def _set_pool(w: _World, pool: KeyHash, *, register: bool) -> None:
    """A new version on both chains: ``pool`` retired (removed) or registered afresh."""
    from vibe.cardano.ledger.state_store.rows import POOL_DELEGATORS

    from .test_state_store import _with_parts

    template = _parts(w.ref[0])[2].ps_stake_pools[pool]
    for chain, store in ((w.sys, w.store), (w.ref, None)):
        acc, ist, ps, vs = _parts(chain[-1])
        sp = dict(ps.ps_stake_pools)
        if register:
            empty: Any = frozenset() if store is None else store.empty_set(POOL_DELEGATORS, pool)
            sp[pool] = dataclasses.replace(template, sps_delegators=empty)
        else:
            sp.pop(pool)
        ps = dataclasses.replace(ps, ps_stake_pools=sp)
        chain.append(_with_parts(chain[-1], acc, ist, ps, vs))


@_needs_devnet
def test_a_retired_pools_delegators_keep_its_id_in_active_and_its_hash_in_the_pulser(
    tmp_path: Path,
) -> None:
    """Follow-up 6 review: a pool with an id retires, accounts stay delegated, it re-registers.

    The dictionary keeps the retired pool's id, so the next mark's ``active`` stores the id
    for its (now unregistered) delegators while the pulser copy stores the hash; both read
    back as the same pool. Re-registering the same hash reuses the id. Every version's
    ``NewEpochState`` CBOR equals the in-memory reference's, and the anchor's snapshots
    decode the same after a restart.
    """
    raw = _devnet_state()
    store = StateStore.open(tmp_path)
    w = _World(
        store,
        [nes_codec.decode_new_epoch_state(raw, CONWAY, store)],
        [nes_codec.decode_new_epoch_state(raw, CONWAY)],
    )
    try:
        _boundary(w, 300)
        victim = sorted(_parts(w.ref[-1])[2].ps_stake_pools, key=bytes)[0]
        vb = bytes(victim)
        (vid,) = store._db.execute("SELECT id FROM pool_ids WHERE pool = ?", (vb,)).fetchone()
        _delegate(w, vb)
        _set_pool(w, victim, register=False)
        flush_ledger_state(store, w.sys[-1], b"retired")
        anchor = len(w.sys) - 1
        _boundary(w, 301)
        _check_snapshots(w, len(w.sys) - 1)
        acc, ist, _ps, vs = _parts(w.sys[-1])
        pulser = freeze_drep_pulser_inputs(
            store, acc.ca_states, ist.cis_credential_stake, vs.vs_dreps
        )
        assert dict(pulser.dp_accounts) == _pulser_view(_parts(w.ref[-1])[0].ca_states)
        ptable = pulser.group.tables["accounts"]
        n_hash = store._db.execute(f"SELECT count(*) FROM {ptable} WHERE pool = ?", (vb,))
        assert n_hash.fetchone()[0] > 0
        mark = w.sys[-1].nes_es.es_snapshots.ss_stake_mark.ms_snap_shot
        mtable = mark.ss_active_stake.un_active_stake.group.tables["active"]
        n_id = store._db.execute(f"SELECT count(*) FROM {mtable} WHERE pool = ?", (vid,))
        assert n_id.fetchone()[0] > 0
        assert victim not in mark.ss_stake_pools_snap_shot
        _set_pool(w, victim, register=True)
        _boundary(w, 302)
        _check_snapshots(w, len(w.sys) - 1)
        again = store._db.execute("SELECT id FROM pool_ids WHERE pool = ?", (vb,)).fetchone()
        assert again == (vid,)
        for i in range(anchor, len(w.sys)):
            assert nes_codec.encode_new_epoch_state(w.sys[i], CONWAY) == (
                nes_codec.encode_new_epoch_state(w.ref[i], CONWAY)
            )
        flush_ledger_state(store, w.sys[-1], b"end")
        want = [_enc_snap(v) for v in _three(w.ref[-1].nes_es.es_snapshots)]
        gids = ledger_state_groups(w.sys[-1])[:3]
        del pulser, mark
    finally:
        store.close()
    del w
    gc.collect()
    with StateStore.open(tmp_path) as store:
        assert [_enc_snap(stored_snap_shot(store.open_group(g))) for g in gids] == want


@_needs_devnet
@pytest.mark.parametrize("which", ["snapshot", "mempool_start"])
@pytest.mark.parametrize("seed", [41, 42])
def test_pool_ids_and_pulser_follow_the_reference_through_pool_churn(
    tmp_path: Path, seed: int, which: str
) -> None:
    """Pools registered and retired between boundaries, rollbacks across boundaries, a restart.

    Adversarial review of follow-up 2: ``_block`` registers and retires pools and points
    accounts at unregistered ones; boundaries run SNAP and the DRep pulser copy on both
    chains. Every version's snapshots must encode as the reference's (pool-keyed maps
    included) and every pulser copy must be the reference's ``dpAccounts`` projection,
    ``dpInstantStake`` and ``dpDRepState`` (Governance.hs:500-507), in key order. The
    dictionary is append-only and one id per pool; after a restart the anchor's snapshots
    decode the same. Follow-up 6 (Elder, 2026-12-23): ids in ``active`` only, so every
    pulser copy holds pool key hashes and every mark's ``active`` holds ids.
    """
    rng = random.Random(seed)
    raw = _devnet_raw(which)
    store = StateStore.open(tmp_path)
    w = _World(
        store,
        [nes_codec.decode_new_epoch_state(raw, CONWAY, store)],
        [nes_codec.decode_new_epoch_state(raw, CONWAY)],
    )
    pool_ids = [rng.randbytes(28) for _ in range(30)] + [
        bytes(p) for p in _parts(w.ref[0])[2].ps_stake_pools
    ]
    epoch, boundaries, crossed, pulsers = 200, 0, 0, 0
    seen: dict[int, bytes] = {}
    try:
        with _without_the_cyclic_gc():
            for step in range(80):
                r = rng.random()
                if r < 0.12 and len(w.sys) > 1:
                    n = rng.randrange(1, min(K, len(w.sys) - 1) + 1)
                    tips = w.sys[-n:]
                    if any(
                        t.nes_es.es_snapshots is not w.sys[-n - 1].nes_es.es_snapshots
                        for t in tips
                    ):
                        crossed += 1
                    del w.sys[-n:], w.ref[-n:], tips
                elif r < 0.3:
                    epoch += 1
                    boundaries += 1
                    _boundary(w, epoch)
                    acc, ist, _ps, vs = _parts(w.sys[-1])
                    racc, rist, _rps, rvs = _parts(w.ref[-1])
                    pulser = freeze_drep_pulser_inputs(
                        store, acc.ca_states, ist.cis_credential_stake, vs.vs_dreps
                    )
                    assert dict(pulser.dp_accounts) == _pulser_view(racc.ca_states)
                    assert [k for k, _v in pulser.dp_accounts.ordered_items()] == sorted(
                        racc.ca_states, key=cred_ord
                    )
                    assert dict(pulser.dp_instant_stake) == dict(rist.cis_credential_stake)
                    assert [k for k, _v in pulser.dp_instant_stake.ordered_items()] == sorted(
                        rist.cis_credential_stake, key=cred_ord
                    )
                    assert _dreps_bytes(pulser.dp_drep_state) == _dreps_bytes(rvs.vs_dreps)
                    assert "integer" not in _pool_types(store, pulser.group.tables["accounts"])
                    mark = w.sys[-1].nes_es.es_snapshots.ss_stake_mark.ms_snap_shot
                    mtable = mark.ss_active_stake.un_active_stake.group.tables["active"]
                    assert _pool_types(store, mtable).get("integer", 0) > 0
                    pulsers += 1
                    del pulser, mark
                else:
                    _block(w, rng, pool_ids)
                if len(w.sys) > K + 1:
                    j = len(w.sys) - 1 - K
                    flush_ledger_state(store, w.sys[j], f"slot-{step}".encode())
                    del w.sys[:j], w.ref[:j]
                for i in {len(w.sys) - 1, rng.randrange(len(w.sys))}:
                    _check_snapshots(w, i)
                ids = dict(store._db.execute("SELECT id, pool FROM pool_ids"))
                assert all(ids[i] == p for i, p in seen.items())  # never renumbered
                assert len(set(ids.values())) == len(ids)
                seen = ids
        assert boundaries >= 5 and crossed > 0 and pulsers >= 5
        flush_ledger_state(store, w.sys[-1], b"end")
        want = [_enc_snap(v) for v in _three(w.ref[-1].nes_es.es_snapshots)]
        gids = ledger_state_groups(w.sys[-1])[:3]
    finally:
        store.close()
    del w
    gc.collect()
    with StateStore.open(tmp_path) as store:
        assert [_enc_snap(stored_snap_shot(store.open_group(g))) for g in gids] == want


# -- crash safety --------------------------------------------------------------------------

_CRASH_CHILD = textwrap.dedent(
    """
    import gc, hashlib, os, signal, sys
    sys.path.insert(0, sys.argv[3])
    from ledger.test_state_store import _devnet_state
    from vibe.cardano.binary.encoder import Encoder, encode_map
    from vibe.cardano.binary.decoding import Version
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
            e = Encoder(Version(9))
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

        def builds(ss):
            for epoch in (7, 8, 9):  # the decoded mark, set and go leave the snapshots
                ss = rotate_snapshots(store, ss, ls, epoch)
            return ss

        ss = store.bulk_section(lambda: builds(ss))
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
        unsafe_non_zero(CompactCoin(rng.randrange(1, _U64))), rng.randbytes(28)
    )


@settings(max_examples=40, deadline=None)
@given(
    hashes=_creds, flags=st.lists(st.booleans(), min_size=60, max_size=60), cut=st.integers(0, 70)
)
def test_frozen_active_stake_is_in_haskell_ord(
    tmp_path_factory: pytest.TempPathFactory, hashes: list[bytes], flags: list[bool], cut: int
) -> None:
    from vibe.cardano.ledger.core.credential import (
        script_hash_obj,
    )
    from vibe.cardano.ledger.state_store.snapshots import _materialize_snap_shot

    rng = random.Random(len(hashes))
    creds = [
        script_hash_obj(h) if f else key_hash_obj(h) for h, f in zip(hashes, flags, strict=False)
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
        e1, e2 = Encoder(Version(9)), Encoder(Version(9))
        encode_map(e1, enc_credential, enc_stake_with_delegation, m, key=cred_ord)
        encode_map(e2, enc_credential, enc_stake_with_delegation, active, key=cred_ord)
        assert e1.result() == e2.result()


@pytest.mark.parametrize("version", [1, 2, 9])
@pytest.mark.parametrize("dup", [False, True])
@pytest.mark.parametrize("indef", [False, True])
def test_streamed_decode_vmap_keeps_the_verdicts(version: int, dup: bool, indef: bool) -> None:
    rng = random.Random(version * 7 + dup + 2 * indef)
    creds = [_cred(rng) for _ in range(30)]
    if dup:
        creds.append(creds[3])
    e = Encoder(version)
    if indef:
        e.encode_map_len_indef()
    else:
        e.encode_map_len(len(creds))
    for c in creds:
        enc_credential(e, c)
        enc_stake_with_delegation(e, _swd(rng))
    if indef:
        e.encode_break()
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


# -- the reward pulser's fvAddrsRew (M7.4.15b) ----------------------------------------------

_RUPD_VECTORS = Path(__file__).resolve().parents[4] / "tests/conformance/vectors/ledger/rupd"


@_needs_devnet
@pytest.mark.skipif(not _RUPD_VECTORS.is_dir(), reason="reward pulser vectors not recorded")
def test_rupd_fv_addrs_rew_is_the_versions_account_keys_and_stays_referenced(
    tmp_path: Path,
) -> None:
    """``fvAddrsRew = Map.keysSet (accounts ^. accountsMapL)`` (PulsingReward.hs:201) of
    the version ``startStep`` reads: the flushed anchor's keys less the ones the version's
    diff deregistered, plus the ones it registered (``freeze_account_keys``). The frozen
    set keeps those keys while the live accounts move on, and a version whose ``nesRu``
    holds it refers to its group (``ledger_state_groups``), so flushing that version
    records the group as the anchor's and the state still encodes as the in-memory one.
    """
    from vibe.cardano.ledger.eras.shelley.reward_update import Pulsing, RewardPulser
    from vibe.cardano.ledger.state_store.snapshots import FrozenSet, freeze_account_keys

    rng = random.Random(21)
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

    def run(n: int, tag: str) -> None:
        for step in range(n):
            _block(w, rng, pool_ids)
            if len(w.sys) > K + 1:
                j = len(w.sys) - 1 - K
                flush_ledger_state(store, w.sys[j], f"{tag}{step}".encode())
                del w.sys[:j], w.ref[:j]

    try:
        run(3 * K, "a")  # a flushed (not fresh) anchor with a diff on top
        anchor = set(_parts(w.ref[0])[0].ca_states)
        want = set(_parts(w.ref[-1])[0].ca_states)
        assert anchor - want and want - anchor  # the diff deregisters and registers
        frozen = freeze_account_keys(_parts(w.sys[-1])[0].ca_states)
        assert isinstance(frozen, FrozenSet)
        assert set(frozen) == want and len(frozen) == len(want)
        assert list(frozen) == sorted(want, key=cred_ord)
        assert freeze_account_keys(_parts(w.ref[-1])[0].ca_states) is None  # in memory
        # a Pulsing nesRu (Haskell's, at 1417) whose fvAddrsRew is this version's
        ru = nes_codec.decode_new_epoch_state(
            (_RUPD_VECTORS / "block-1417.nes.cbor").read_bytes(), CONWAY
        ).nes_ru
        assert isinstance(ru, Pulsing)

        def holding(nes: Any, addrs: Any) -> Any:
            p = ru.pulser
            free = dataclasses.replace(p.free_vars, fv_addrs_rew=addrs)
            pulser = RewardPulser(p.pulse_size, free, p.balance, p.ans)
            return dataclasses.replace(nes, nes_ru=Pulsing(ru.snapshot, pulser))

        w.sys[-1] = holding(w.sys[-1], frozen)
        w.ref[-1] = holding(w.ref[-1], frozenset(want))
        assert frozen.group.gid in ledger_state_groups(w.sys[-1])
        held, held_ref = w.sys[-1], w.ref[-1]
        flush_ledger_state(store, held, b"held")
        assert frozen.group.gid in store.anchor_groups()
        assert nes_codec.encode_new_epoch_state(held, CONWAY) == nes_codec.encode_new_epoch_state(
            held_ref, CONWAY
        )
        del w.sys[:-1], w.ref[:-1]
        run(3 * K, "b")  # the accounts move on, the holder is flushed past
        gc.collect()
        assert set(frozen) == want
        assert set(_parts(w.ref[-1])[0].ca_states) != want
    finally:
        store.close()
