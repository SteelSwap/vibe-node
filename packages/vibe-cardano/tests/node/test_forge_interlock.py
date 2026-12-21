"""Forge interlock tests (VNODE-416 Phase 2B).

Verifies that NodeKernel.is_forge_ready returns False until BOTH:

  * _replay_complete is True
  * _snapshots_rotated_since_bootstrap >= 2

On a fresh Mithril bootstrap this gates the producer off for ~2 epochs.
"""

from __future__ import annotations

from vibe.cardano.node.kernel import NodeKernel


def test_forge_blocked_until_replay_complete() -> None:
    k = NodeKernel(chain_db=None)
    assert k.is_forge_ready is False
    # Mock 2+ rotations but replay still incomplete -- still blocked.
    k._snapshots_rotated_since_bootstrap = 5
    assert k._replay_complete is False
    assert k.is_forge_ready is False


def test_forge_blocked_until_two_rotations_since_bootstrap() -> None:
    k = NodeKernel(chain_db=None)
    k._replay_complete = True
    assert k._snapshots_rotated_since_bootstrap == 0
    assert k.is_forge_ready is False
    k._snapshots_rotated_since_bootstrap = 1
    assert k.is_forge_ready is False


def test_forge_unblocks_after_both_conditions_met() -> None:
    k = NodeKernel(chain_db=None)
    k._replay_complete = True
    k._snapshots_rotated_since_bootstrap = 2
    assert k.is_forge_ready is True
    k._snapshots_rotated_since_bootstrap = 100
    assert k.is_forge_ready is True
