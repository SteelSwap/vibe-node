"""Full-DB replay vs Haskell oracle (NOT a merge gate)."""

from __future__ import annotations

from pathlib import Path

import pytest

# Container-only: this test replays the full 1.3M-block immutable DB
# and cross-references against a Haskell GetPoolDistr2 diagnostic
# query. Skipped unless chunk-000000.dat is present.
_PREVIEW_CHUNK = Path("/var/lib/vibe-node/immutable/chunk-000000.dat")


@pytest.mark.container_only
@pytest.mark.skipif(
    not _PREVIEW_CHUNK.exists(),
    reason="Full immutable DB not present on this host",
)
def test_full_db_replay_matches_pool_distr_within_ppm() -> None:
    """Full-DB replay must agree with GetPoolDistr2 within ppm tolerance.

    Tolerance: max(1 lovelace, 100 ppm of pool stake) per pool.

    Implementation is deferred until the diagnostic n2c GetPoolDistr2
    helper at ``tests/diagnostics/test_pool_distr_xref.py`` is wired
    against a live Haskell relay.
    """
    pytest.skip("Full-DB replay harness not yet wired -- container-only.")
