"""The frozen re-signed header verdicts and scenarios against the live ledger oracle (M7.0.11c).

Needs Docker and a pinned ledger-oracle image with the ChainDB session ops
(e6 or later; ``apply_block`` is e5's), so ``oracle``: never in CI. Without
Docker, or with an image that does not list the ops, the test skips.

It re-signs every mutation again (``vibe.tools.oracle.resign_vectors``),
recomputes Haskell's ``apply_block`` verdict of each and the outcome of every
chain-selection scenario, and requires both to equal the frozen files.
"""

from __future__ import annotations

import json

import pytest

from vibe.tools.conformance.chainsel_diff import render_outcomes
from vibe.tools.conformance.resign import ResignChain
from vibe.tools.oracle import ledger, resign_vectors
from vibe.tools.oracle.block_vectors import render

pytestmark = pytest.mark.oracle

OPS = ("apply_block", "chaindb_add_block")


def test_frozen_resign_vectors_match_the_oracle() -> None:
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        with ledger.SubprocessLedgerOracle() as o:
            ops = o.version().get("ops", [])
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    missing = [op for op in OPS if op not in ops]  # type: ignore[operator]
    if missing:
        pytest.skip(f"{ledger.DEFAULT_IMAGE} has no {missing} op (needs e6 or later)")
    cases, extra, iid = resign_vectors.compute_blocks()
    assert ledger.is_pinned(iid)
    assert render(cases) == resign_vectors.VERDICTS.read_text()
    assert extra["control"] == json.loads(resign_vectors.META.read_text())["control"]
    outcomes, extra, iid = resign_vectors.compute_scenarios()
    assert ledger.is_pinned(iid)
    codec = resign_vectors.scenario_codec(ResignChain(resign_vectors.CHAIN))
    assert render_outcomes(outcomes, codec) == resign_vectors.SCENARIOS.read_text()
