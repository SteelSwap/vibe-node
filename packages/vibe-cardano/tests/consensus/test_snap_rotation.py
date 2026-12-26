"""Unit tests for SNAP rotation (VNODE-416 Phase 2B)."""

from __future__ import annotations

from fractions import Fraction

import pytest

from vibe.cardano.consensus.epoch_boundary import StakeSnapshot
from vibe.cardano.consensus.snap import (
    SnapShots,
    mark_pool_distr,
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


def test_mark_pool_distr_is_exact_with_vrf_hashes() -> None:
    """calculatePoolDistr: exact ratios over the total active stake, the VRF key hash."""
    pid_a, pid_b = b"\x01" * 28, b"\x02" * 28
    cred_a, cred_b, cred_c = b"\xaa" * 28, b"\xbb" * 28, b"\xcc" * 28
    state = _mk_state(
        delegations={cred_a: pid_a, cred_b: pid_a, cred_c: pid_b},
        pools={
            pid_a: _FakePoolParams(pid_a, b"\x99" * 32),
            pid_b: _FakePoolParams(pid_b, b"\x88" * 32),
        },
    )
    pd = mark_pool_distr({cred_a: 1, cred_b: 1, cred_c: 1}, state)
    assert pd.pd_total_active_stake.un_non_zero.un_coin == 3
    a, b = pd.un_pool_distr[pid_a], pd.un_pool_distr[pid_b]
    assert (a.individual_pool_stake, b.individual_pool_stake) == (Fraction(2, 3), Fraction(1, 3))
    assert isinstance(a.individual_pool_stake, Fraction)
    assert a.individual_total_pool_stake.un_compact_coin == 2
    assert (a.individual_pool_stake_vrf, b.individual_pool_stake_vrf) == (
        b"\x99" * 32,
        b"\x88" * 32,
    )


def test_mark_pool_distr_total_is_active_stake_only() -> None:
    """sumAllActiveStake: a registered credential delegating nowhere is not in the total.

    Mutation check: the legacy ring's total (every registered credential) would
    give the pool 1/2, not 1.
    """
    pid = b"\x01" * 28
    cred_a, cred_idle = b"\xaa" * 28, b"\xbb" * 28
    state = _mk_state(delegations={cred_a: pid}, pools={pid: _FakePoolParams(pid, b"\x99" * 32)})
    state.rewards[cred_idle] = 0  # registered, delegates nowhere
    stakes = {cred_a: 100, cred_idle: 100}
    assert take_mark_snapshot(stakes, state).total_stake == 200
    assert mark_pool_distr(stakes, state).un_pool_distr[pid].individual_pool_stake == 1


def test_mark_pool_distr_keeps_pools_with_a_delegator_only() -> None:
    """Pools with a delegator stay, even with zero stake; no active stake totals 1.

    ``calculatePoolDistr`` keeps ``spssNumDelegators > 0``; ``sumAllActiveStake``
    is 1 when nothing is active.
    """
    pid_a, pid_b = b"\x01" * 28, b"\x02" * 28
    cred = b"\xaa" * 28
    state = _mk_state(
        delegations={cred: pid_a},
        pools={
            pid_a: _FakePoolParams(pid_a, b"\x99" * 32),
            pid_b: _FakePoolParams(pid_b, b"\x88" * 32),
        },
    )
    pd = mark_pool_distr({}, state)
    assert set(pd.un_pool_distr) == {pid_a}
    assert pd.un_pool_distr[pid_a].individual_pool_stake == 0
    assert pd.pd_total_active_stake.un_non_zero.un_coin == 1


def test_mark_pool_distr_skips_unregistered_creds_and_pools() -> None:
    pid, pid_missing = b"\x01" * 28, b"\x02" * 28
    cred_a, cred_unreg, cred_lost = b"\xaa" * 28, b"\xbb" * 28, b"\xcc" * 28
    state = _mk_state(
        delegations={cred_a: pid, cred_unreg: pid, cred_lost: pid_missing},
        pools={pid: _FakePoolParams(pid, b"\x99" * 32)},
        rewards={cred_a: 0, cred_lost: 0},
    )
    pd = mark_pool_distr({cred_a: 10, cred_unreg: 90, cred_lost: 50}, state)
    assert set(pd.un_pool_distr) == {pid}
    assert pd.un_pool_distr[pid].individual_pool_stake == 1
    assert pd.pd_total_active_stake.un_non_zero.un_coin == 10


@pytest.mark.asyncio
async def test_rotation_records_the_next_epochs_exact_pool_distr() -> None:
    """The mark taken at the boundary into epoch E is the nesPd of E + 1.

    ``ssStakeMarkPoolDistr``, Conway NewEpoch.hs:178; no float is published.
    """
    from vibe.cardano.node.kernel import NodeKernel

    kernel = NodeKernel(chain_db=None)
    pid = b"\x01" * 28
    cred = b"\xaa" * 28
    kernel._delegation_state.pools[pid] = _FakePoolParams(pid, b"\x99" * 32)  # type: ignore[assignment]
    kernel._delegation_state.delegations[cred] = pid
    kernel._delegation_state.rewards[cred] = 0
    kernel._cred_stakes[cred] = 1_000_000

    await kernel.rotate_snapshots(1)
    assert set(kernel._pool_distrs) == {2}
    assert kernel._pool_distrs[2].un_pool_distr[pid].individual_pool_stake == 1
    kernel._cred_stakes[b"\xbb" * 28] = 3_000_000
    kernel._delegation_state.delegations[b"\xbb" * 28] = pid
    kernel._delegation_state.rewards[b"\xbb" * 28] = 0
    await kernel.rotate_snapshots(2)
    # Epoch 1's entry is dropped, epoch 2's kept, epoch 3's added.
    assert set(kernel._pool_distrs) == {2, 3}
    assert kernel._pool_distrs[3].pd_total_active_stake.un_non_zero.un_coin == 4_000_000
    assert kernel._snapshots_rotated_since_bootstrap == 2


@pytest.mark.asyncio
async def test_rotation_keeps_an_epoch_already_held() -> None:
    """The epoch after the held NewEpochState is exact from it; the hook does not replace it."""
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.node.kernel import NodeKernel

    kernel = NodeKernel(chain_db=None)
    held = PoolDistr({}, unsafe_non_zero(Coin(7)))
    kernel._pool_distrs = {2: held}
    await kernel.rotate_snapshots(1)
    assert kernel._pool_distrs[2] is held
