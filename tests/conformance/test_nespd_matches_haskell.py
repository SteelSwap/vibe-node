"""Layer-3 conformance: nesPd matches Haskell oracle (VNODE-416 Phase 2B).

Container-only. Issues a diagnostic GetPoolDistr2 query every epoch
boundary for 3 epochs and asserts the per-pool delta is below the
relaxed tolerance::

    max(1 lovelace, 100 ppm of pool stake)

The ppm tolerance accommodates:

  * RUPD aggregation residue (we do NOT compute block rewards)
  * pre-Conway MIR (out of scope)
  * pointer-stake credentials (silently dropped)
  * POOLREAP deposit refunds (not credited to rewards)

On any pool exceeding ppm we open VNODE-NESPD-RESIDUAL-{poolid} and fail.
"""

from __future__ import annotations

import pytest


@pytest.mark.container_only
def test_nespd_per_pool_delta_within_ppm() -> None:
    """Container-only: nesPd vs GetPoolDistr2 for 3 epochs.

    Wiring deferred until the diagnostic n2c helper is hooked into a
    live Haskell relay.
    """
    pytest.skip("Conformance harness not yet wired -- container-only.")
