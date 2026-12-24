"""M7.4.14: the frozen reward-info vectors are what the 11.2.4 ledger oracle still says.

``vibe.tools.oracle.reward_info_vectors --check`` reloads the committed devnet
snapshots, ticks them past the randomness stabilisation window and compares the
ticked ``NewEpochState`` (with Haskell's ``PoolRewardInfo`` and likelihoods in
``nesRu``) with the frozen bytes the package test
``packages/vibe-cardano/tests/ledger/eras/shelley/test_reward_info_devnet.py`` reads.
Needs the pinned oracle image, so ``oracle``: never in CI.
"""

from __future__ import annotations

import pytest

from vibe.tools.oracle import reward_info_vectors
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_available, image_id, is_pinned

pytestmark = pytest.mark.oracle


def test_reward_info_vectors_reproduce() -> None:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    assert reward_info_vectors.main(["--check"]) == 0
