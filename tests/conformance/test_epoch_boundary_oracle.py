"""The epoch-boundary vectors, recomputed by the ledger oracle (m7.4.13).

``python -m vibe.tools.oracle.epoch_boundary_vectors --check`` ticks every frozen
pre-boundary snapshot through the oracle again and compares the bytes with
tests/conformance/vectors/ledger/epoch-boundary/. Needs the oracle image, so
``oracle``: never in CI, skipped without a pinned image.
"""

from __future__ import annotations

import pytest

from vibe.tools.oracle import epoch_boundary_vectors
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_available, image_id, is_pinned

pytestmark = pytest.mark.oracle


def test_oracle_reproduces_the_epoch_boundary_vectors() -> None:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    assert epoch_boundary_vectors.main(["--check"]) == 0
