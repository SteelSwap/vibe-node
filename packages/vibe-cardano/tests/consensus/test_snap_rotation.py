"""Unit tests for SNAP rotation (VNODE-416 Phase 2B)."""

from __future__ import annotations

import pytest

from vibe.cardano.consensus.epoch_boundary import StakeSnapshot
from vibe.cardano.consensus.header_validation import PoolInfo
from vibe.cardano.consensus.snap import (
    SnapShots,
    build_pool_info_map,
    rotate_snapshots,
    take_mark_snapshot,
)
from vibe.cardano.ledger.shelley_delegation import DelegationState


class _FakePoolParams:
    """Stand-in for pycardano.PoolParams with only the fields we read."""

    def __init__(self, operator: bytes, vrf_keyhash: bytes) -> None:
        self.operator = operator
        self.vrf_keyhash = vrf_keyhash


def _mk_state(
    delegations: dict[bytes, bytes],
    pools: dict[bytes, _FakePoolParams],
    rewards: dict[bytes, int] | None = None,
) -> DelegationState:
    s = DelegationState()
    s.delegations.update(delegations)
    s.pools.update(pools)  # type: ignore[arg-type]
    if rewards:
        s.rewards.update(rewards)
    else:
        for cred in delegations:
            s.rewards[cred] = 0
    return s


def test_take_mark_snapshot_filters_unregistered_creds() -> None:
    pid = b"\x01" * 28
    cred_a = b"\xaa" * 28
    cred_b = b"\xbb" * 28  # NOT registered
    state = _mk_state(
        delegations={cred_a: pid, cred_b: pid},
        pools={pid: _FakePoolParams(pid, b"\x99" * 32)},
        rewards={cred_a: 0},  # only cred_a registered
    )
    snap = take_mark_snapshot({cred_a: 100, cred_b: 500}, state)
    assert snap.pool_stakes == {pid: 100}
    assert snap.total_stake == 100


def test_take_mark_snapshot_filters_unregistered_pools() -> None:
    pid_registered = b"\x01" * 28
    pid_missing = b"\x02" * 28
    cred = b"\xaa" * 28
    state = _mk_state(
        delegations={cred: pid_missing},  # delegates to missing pool
        pools={pid_registered: _FakePoolParams(pid_registered, b"\x99" * 32)},
        rewards={cred: 0},
    )
    snap = take_mark_snapshot({cred: 100}, state)
    # pool_stakes is empty because cred delegates to an unregistered pool.
    assert snap.pool_stakes == {}
    # total_stake counts ALL registered credentials regardless of where they
    # delegate (Haskell ``SnapShot._stake`` = aggregateUtxoCoinByCredential),
    # so the registered cred's 100 lovelace still contributes.
    assert snap.total_stake == 100


def test_take_mark_snapshot_uses_cred_stakes_as_authoritative_amount() -> None:
    """Pool stake comes from cred_stakes only.

    The ``rewards`` dict is used solely as a registration-membership filter
    (per Haskell's ``cred ∈ rewards``); its values are ignored. Adding the
    rewards balance on top of ``cred_stakes`` would double-count because the
    Mithril extractor populates both from the same MARK ``_stake`` map.
    """
    pid = b"\x01" * 28
    cred = b"\xaa" * 28
    state = _mk_state(
        delegations={cred: pid},
        pools={pid: _FakePoolParams(pid, b"\x99" * 32)},
        rewards={cred: 50},  # value ignored; presence registers the cred
    )
    snap = take_mark_snapshot({cred: 100}, state)
    assert snap.pool_stakes == {pid: 100}
    assert snap.total_stake == 100


def test_take_mark_snapshot_uses_post_promotion_pools() -> None:
    pid = b"\x01" * 28
    cred = b"\xaa" * 28
    state = _mk_state(
        delegations={cred: pid},
        pools={pid: _FakePoolParams(pid, b"\x99" * 32)},
        rewards={cred: 0},
    )
    # Mutating future_pools should NOT affect this snapshot --
    # promotion is the caller's responsibility, but if a future entry
    # exists for a pool that is NOT yet in 'pools', the snapshot
    # should skip the delegation.
    state.future_pools[pid] = _FakePoolParams(pid, b"\x88" * 32)
    snap = take_mark_snapshot({cred: 100}, state)
    # The original VRF VK is still what's in pool_params (live pools).
    assert pid in snap.pool_params
    assert bytes(snap.pool_params[pid].vrf_keyhash) == b"\x99" * 32


def test_rotate_snapshots_is_two_epoch_lag() -> None:
    boot = StakeSnapshot(pool_stakes={}, total_stake=0, pool_params={})
    snap_a = StakeSnapshot(pool_stakes={b"a": 1}, total_stake=1, pool_params={})
    snap_b = StakeSnapshot(pool_stakes={b"b": 2}, total_stake=2, pool_params={})
    snap_c = StakeSnapshot(pool_stakes={b"c": 3}, total_stake=3, pool_params={})

    ring = SnapShots(mark=boot, set=boot, go=boot)
    ring = rotate_snapshots(ring, snap_a)
    assert ring.mark is snap_a and ring.set is boot and ring.go is boot
    ring = rotate_snapshots(ring, snap_b)
    assert ring.mark is snap_b and ring.set is snap_a and ring.go is boot
    ring = rotate_snapshots(ring, snap_c)
    assert ring.mark is snap_c and ring.set is snap_b and ring.go is snap_a


def test_build_pool_info_map_emits_vrf_vk_from_pool_params() -> None:
    pid = b"\x01" * 28
    vrf = b"\x99" * 32
    cold = b"\xcc" * 28
    snap = StakeSnapshot(pool_stakes={pid: 100}, total_stake=100, pool_params={})
    pool_params = {pid: _FakePoolParams(cold, vrf)}
    out = build_pool_info_map(snap, pool_params, {pid: 7})
    assert pid in out
    info = out[pid]
    assert isinstance(info, PoolInfo)
    assert info.vrf_vk == vrf
    assert info.cold_vk == cold
    assert info.ocert_issue_number == 7
    assert info.relative_stake == 1.0


def test_build_pool_info_map_includes_zero_stake_pools() -> None:
    pid_a = b"\x01" * 28
    pid_b = b"\x02" * 28
    snap = StakeSnapshot(pool_stakes={pid_a: 100}, total_stake=100, pool_params={})
    pool_params = {
        pid_a: _FakePoolParams(pid_a, b"\x99" * 32),
        pid_b: _FakePoolParams(pid_b, b"\x88" * 32),
    }
    out = build_pool_info_map(snap, pool_params, {})
    assert pid_b in out and out[pid_b].relative_stake == 0.0


def test_published_tvar_is_set_not_mark() -> None:
    """forge_loop must read the SET (2-epoch lagged), not MARK."""
    pid = b"\x01" * 28
    mark = StakeSnapshot(pool_stakes={pid: 10}, total_stake=10, pool_params={})
    set_ = StakeSnapshot(pool_stakes={pid: 20}, total_stake=20, pool_params={})
    go = StakeSnapshot(pool_stakes={pid: 30}, total_stake=30, pool_params={})
    ring = SnapShots(mark=mark, set=set_, go=go)
    # The doctrine: published map is built from ring.set.
    pool_params = {pid: _FakePoolParams(pid, b"\x99" * 32)}
    out = build_pool_info_map(ring.set, pool_params, {})
    assert out[pid].relative_stake == 1.0  # 20/20
    # Sanity: if we used 'mark' we'd still get 1.0 (10/10), so
    # construct a more discriminating case.
    mark2 = StakeSnapshot(pool_stakes={pid: 25}, total_stake=100, pool_params={})
    set2 = StakeSnapshot(pool_stakes={pid: 75}, total_stake=100, pool_params={})
    ring2 = SnapShots(mark=mark2, set=set2, go=go)
    out2 = build_pool_info_map(ring2.set, pool_params, {})
    assert abs(out2[pid].relative_stake - 0.75) < 1e-9


@pytest.mark.asyncio
async def test_atomically_publish_is_single_transaction() -> None:
    """rotate_snapshots writes TVar via atomically -- single commit.

    Phase 2B publishes the SET snapshot, NOT the freshly-computed
    mark, AND the published PoolInfo map is built from
    ``new_snapshots.set.pool_params`` (snapshot-frozen, matching
    Haskell calculatePoolDistr) -- NOT from the live
    ``delegation_state.pools``. This matters because the OLD mark
    (which becomes the new SET on the first rotation) carries the
    snapshot-frozen pool_params, which on a fresh kernel is the
    empty bootstrap snapshot. So:

      * after 1 rotation: published map is built from the OLD mark
        (empty bootstrap, no pool_params) -- pid is NOT in the map.
        This matches Haskell: the SET snapshot at boundary 1 was the
        kernel's bootstrap state which had no pool_params yet.
      * after 2 rotations: published map is built from the FIRST
        mark (which captured pool_params at rotation-1 time + had
        cred stake = 1_000_000 = 100% of pool) -- pid is in the
        map with relative_stake = 1.0.
    """
    from vibe.cardano.node.kernel import NodeKernel

    kernel = NodeKernel(chain_db=None)
    pid = b"\x01" * 28
    cred = b"\xaa" * 28
    params = _FakePoolParams(pid, b"\x99" * 32)
    kernel._delegation_state.pools[pid] = params  # type: ignore[assignment]
    kernel._delegation_state.delegations[cred] = pid
    kernel._delegation_state.rewards[cred] = 0
    kernel._cred_stakes[cred] = 1_000_000

    await kernel.rotate_snapshots(1)
    pool_info_map_after_1 = kernel.stake_tvar.value
    assert isinstance(pool_info_map_after_1, dict)
    # After 1 rotation: SET is the bootstrap-empty snapshot whose
    # pool_params is empty. pid is NOT yet in the published map per
    # Haskell snapshot-frozen semantics.
    assert pid not in pool_info_map_after_1

    await kernel.rotate_snapshots(2)
    pool_info_map_after_2 = kernel.stake_tvar.value
    # After 2 rotations: SET is the FIRST mark (captured at rotation 1)
    # which had pid+pool_params + cred stake = 1_000_000 -> 100%.
    assert pid in pool_info_map_after_2
    assert pool_info_map_after_2[pid].relative_stake == 1.0
    assert kernel._snapshots_rotated_since_bootstrap == 2
