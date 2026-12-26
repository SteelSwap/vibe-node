"""The deleg-pool vectors, recomputed by the ledger oracle (m7.4.10).

``python -m vibe.tools.oracle.deleg_pool_vectors --check`` rebuilds both set-up
snapshots, applies every case's transaction through the oracle again and compares the
bytes with tests/conformance/vectors/ledger/deleg-pool/. Needs the oracle image, so
``oracle``: never in CI, skipped without a pinned image.
"""

from __future__ import annotations

import pytest

from vibe.tools.oracle import deleg_pool_vectors
from vibe.tools.oracle.ledger import DEFAULT_IMAGE, image_available, image_id, is_pinned

pytestmark = pytest.mark.oracle


def test_oracle_reproduces_the_deleg_pool_vectors() -> None:
    if not image_available(DEFAULT_IMAGE):
        pytest.skip(f"ledger oracle image {DEFAULT_IMAGE} is not built")
    if not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"{DEFAULT_IMAGE} is not a pinned build")
    assert deleg_pool_vectors.main(["--check"]) == 0
