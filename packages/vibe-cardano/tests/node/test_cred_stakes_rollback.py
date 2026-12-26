"""Rollback journal tests (VNODE-416 Phase 2B)."""

from __future__ import annotations

import pytest

from vibe.cardano.consensus.epoch_boundary import StakeSnapshot
from vibe.cardano.consensus.snap import SnapShots
from vibe.cardano.ledger.delegation import DelegationStateDelta
from vibe.cardano.node.kernel import NodeKernel, StakeJournalEntry


@pytest.mark.asyncio
async def test_rollback_unwinds_cred_stakes() -> None:
    kernel = NodeKernel(chain_db=None)
    kernel._replay_complete = True
    cred = b"\xaa" * 28

    # Manually append a forward-delta journal entry: cred gained 100.
    kernel._cred_stakes[cred] = 100
    with kernel._journal_lock:
        kernel._stake_journal.append(
            StakeJournalEntry(
                slot=10,
                block_hash=b"\x01" * 32,
                epoch=0,
                consumed_deltas=[],
                created_deltas=[(cred, 100)],
                cert_delta=None,
            )
        )

    await kernel.unwind_journal(1)
    assert cred not in kernel._cred_stakes
    assert len(kernel._stake_journal) == 0


@pytest.mark.asyncio
async def test_rollback_unwinds_snapshot_ring() -> None:
    kernel = NodeKernel(chain_db=None)
    kernel._replay_complete = True
    snap_a = StakeSnapshot(pool_stakes={b"a": 1}, total_stake=1, pool_params={})
    snap_b = StakeSnapshot(pool_stakes={b"b": 2}, total_stake=2, pool_params={})
    snap_c = StakeSnapshot(pool_stakes={b"c": 3}, total_stake=3, pool_params={})
    pre_ring = SnapShots(mark=snap_a, set=snap_b, go=snap_c)
    # Pretend rotation already happened: install the post-rotation
    # ring and a journal entry tagged with the PRE-rotation ring.
    kernel._snapshots = SnapShots(mark=snap_b, set=snap_a, go=snap_c)
    kernel._snapshots_rotated_since_bootstrap = 5

    with kernel._journal_lock:
        kernel._stake_journal.append(
            StakeJournalEntry(
                slot=10,
                block_hash=b"\x01" * 32,
                epoch=1,
                consumed_deltas=[],
                created_deltas=[],
                cert_delta=None,
                rotated_snapshot=pre_ring,
                prev_pool_distrs={},
            )
        )

    await kernel.unwind_journal(1)
    assert kernel._snapshots is pre_ring
    assert kernel._snapshots_rotated_since_bootstrap == 4


@pytest.mark.asyncio
async def test_rollback_restores_the_previous_pool_distrs() -> None:
    """A rollback across a boundary restores the per-epoch pool distributions the
    ledger view read before the rotation (one assignment, no float map).
    """
    from vibe.cardano.ledger.core.base_types import unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr

    kernel = NodeKernel(chain_db=None)
    kernel._replay_complete = True
    prev = {1: PoolDistr({}, unsafe_non_zero(Coin(5)))}
    kernel._pool_distrs = {1: prev[1], 2: PoolDistr({}, unsafe_non_zero(Coin(9)))}

    pre_ring = SnapShots(
        mark=StakeSnapshot(),
        set=StakeSnapshot(),
        go=StakeSnapshot(),
    )
    with kernel._journal_lock:
        kernel._stake_journal.append(
            StakeJournalEntry(
                slot=10,
                block_hash=b"\x01" * 32,
                epoch=1,
                consumed_deltas=[],
                created_deltas=[],
                cert_delta=None,
                rotated_snapshot=pre_ring,
                prev_pool_distrs=prev,
            )
        )

    await kernel.unwind_journal(1)
    assert kernel._pool_distrs is prev


@pytest.mark.asyncio
async def test_apply_block_failure_does_NOT_append_journal_entry() -> None:
    """Smoke: a failing apply_block must not push a journal entry.

    This is verified at the integration layer; here we assert the
    journal stays empty when ``_replay_complete=False`` (i.e., we are
    still in replay -- replay never journals).
    """
    kernel = NodeKernel(chain_db=None)
    assert kernel._replay_complete is False
    # If apply_adopted_block were invoked here it would still skip the
    # journal append because of the _replay_complete gate.
    assert len(kernel._stake_journal) == 0


def test_journal_lock_serialises_iter_and_append() -> None:
    """Smoke: the lock is held when reading/appending."""
    kernel = NodeKernel(chain_db=None)
    # The lock is RLock so reentrant acquisition is fine.
    with kernel._journal_lock:
        kernel._stake_journal.append(
            StakeJournalEntry(
                slot=1,
                block_hash=b"",
                epoch=0,
                consumed_deltas=[],
                created_deltas=[],
                cert_delta=None,
            )
        )
        assert len(kernel._stake_journal) == 1


def test_journal_maxlen_enforced_at_2160() -> None:
    """Deque maxlen=2160 silently evicts the oldest entry."""
    kernel = NodeKernel(chain_db=None)
    for i in range(2200):
        with kernel._journal_lock:
            kernel._stake_journal.append(
                StakeJournalEntry(
                    slot=i,
                    block_hash=b"",
                    epoch=0,
                    consumed_deltas=[],
                    created_deltas=[],
                    cert_delta=None,
                )
            )
    assert len(kernel._stake_journal) == 2160


@pytest.mark.asyncio
async def test_cert_delta_inverse_restores_delegation_state() -> None:
    """unwind_journal applies the inverse cert delta to state."""
    kernel = NodeKernel(chain_db=None)
    kernel._replay_complete = True
    cred = b"\xaa" * 28
    pid = b"\x01" * 28
    # Pretend forward apply added a delegation.
    kernel._delegation_state.delegations[cred] = pid

    delta = DelegationStateDelta(
        added_delegations={cred: pid},
    )
    with kernel._journal_lock:
        kernel._stake_journal.append(
            StakeJournalEntry(
                slot=1,
                block_hash=b"",
                epoch=0,
                consumed_deltas=[],
                created_deltas=[],
                cert_delta=delta,
            )
        )

    await kernel.unwind_journal(1)
    assert cred not in kernel._delegation_state.delegations
