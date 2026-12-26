"""The tick vectors, recomputed by the ledger oracle (m7.4.24).

``python -m vibe.tools.oracle.tick_vectors --check`` edits the chosen snapshots again,
ticks every case to its slot through the oracle and compares the bytes with
tests/conformance/vectors/ledger/tick/. Needs the oracle image, so ``oracle``: never
in CI, skipped without a pinned image.
"""

from __future__ import annotations

import pytest

from vibe.tools.oracle import tick_vectors
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_available, image_id, is_pinned

pytestmark = pytest.mark.oracle


def test_oracle_reproduces_the_tick_vectors() -> None:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    assert tick_vectors.main(["--check"]) == 0
