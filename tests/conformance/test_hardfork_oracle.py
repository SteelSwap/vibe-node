"""The hard-fork epoch-boundary vectors, recomputed by the ledger oracle (m7.4.23b).

``python -m vibe.tools.oracle.hardfork_vectors --check`` edits ``chain-e1``'s
pre-boundary snapshot again, ticks every case through the oracle and compares the bytes
with tests/conformance/vectors/ledger/epoch-boundary-hardfork/. Needs the oracle image,
so ``oracle``: never in CI, skipped without a pinned image.
"""

from __future__ import annotations

import pytest

from vibe.tools.oracle import hardfork_vectors
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_available, image_id, is_pinned

pytestmark = pytest.mark.oracle


def test_oracle_reproduces_the_hard_fork_vectors() -> None:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    assert hardfork_vectors.main(["--check"]) == 0
