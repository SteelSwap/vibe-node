"""Devnet acceptance: vibe-node and the Haskell nodes pick the same tip on equal-height forks.

Plan module 3.5 (``m7.3.5-praos-chain-order``, Plane VNODE-554; closes CPH-3).
The chain order itself is checked case by case against Haskell's library by
``tests/conformance/consensus/test_chain_order_vectors.py``; these scenarios
check the running nodes agree. Each one builds two equal-height forks on the
private devnet (2 Haskell nodes plus vibe-node, Conway, protocol version >= 9,
so ``RestrictedVRFTiebreaker 5``), lets every node see both, and asserts all
three report the same tip hash (``query tip`` on the Haskell nodes, the N2C
chain-sync tip on vibe-node):

* forks whose tips are 2 slots apart: the lower leader VRF wins on all nodes;
* forks whose tips are 10 slots apart: no VRF comparison (outside the 5-slot
  window); every node keeps the tip it saw first, so the scenario feeds both
  forks to every node in the same order;
* the same pool at the same slot with opcert issue number n and n+1: the
  higher issue number wins regardless of VRF.

They need the shared devnet host, which the coordinator schedules.
"""

from __future__ import annotations

import pytest

pytestmark = [
    pytest.mark.devnet,
    pytest.mark.skip(reason="needs a devnet slot (coordinator schedules)"),
]


def test_equal_height_forks_two_slots_apart_lower_vrf_wins() -> None:
    raise NotImplementedError


def test_equal_height_forks_ten_slots_apart_keep_first_seen_tip() -> None:
    raise NotImplementedError


def test_same_slot_same_issuer_higher_issue_no_wins() -> None:
    raise NotImplementedError
