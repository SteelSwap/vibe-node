"""The frozen chain-selection outcomes against the live ledger oracle (m7.0.11 part b).

Needs Docker and a pinned ledger-oracle image with the ChainDB session ops
(first in e6), so ``oracle``: never in CI. Without Docker, or with an image
that does not list the ops, the test skips.

It replays every scenario of ``tests/conformance/vectors/chaindb/scenarios.jsonl``
on fresh ChainDB sessions (``vibe.tools.oracle.chaindb_vectors.compute``) and
requires the outcomes and the Haskell-vs-Haskell controls to equal the frozen
files.

``test_frozen_loe_outcomes_match_the_oracle`` does the same for the LoE
scenarios (``loe-scenarios.jsonl``, M7.0.16c) with
``vibe.tools.oracle.chaindb_loe_vectors.compute``. Their ops
(``chaindb_set_loe``, ``chaindb_trigger_reprocess``, ``chaindb_restart``) are
first in e8, which is pinned for amd64 only: on an arm64 machine, whose pinned
image lacks them, it skips and says so; on amd64 an image without them fails
the test (a stale tag must not hide the comparison), unless no image is built.
"""

from __future__ import annotations

import json

import pytest

from vibe.tools.conformance.chainsel_diff import Codec, load_fixture, render_outcomes
from vibe.tools.oracle import chaindb_loe_vectors, chaindb_vectors, ledger

pytestmark = pytest.mark.oracle

PENDING_LOE_VECTORS = pytest.mark.pending_evidence(
    path="tests/conformance/vectors/chaindb/loe-scenarios.jsonl",
    reason=(
        "VNODE-807 (M7.0.16c T3): frozen from the e8 image (amd64 only) by "
        "python -m vibe.tools.oracle.chaindb_loe_vectors --freeze"
    ),
)

OPS = ("chaindb_open", "chaindb_add_block", "chaindb_tip", "chaindb_reopen", "chaindb_close")


def test_frozen_outcomes_match_the_oracle() -> None:
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        with ledger.SubprocessLedgerOracle() as o:
            ops = o.version().get("ops", [])
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    if not all(op in ops for op in OPS):  # type: ignore[operator]
        pytest.skip(f"{ledger.DEFAULT_IMAGE} has no ChainDB session ops (needs e6 or later)")
    outcomes, extra, iid = chaindb_vectors.compute()
    assert ledger.is_pinned(iid)
    blocks, _ = load_fixture(chaindb_vectors.FORKS)
    text = render_outcomes(outcomes, Codec(list(blocks), blocks))
    assert text == chaindb_vectors.SCENARIOS.read_text()
    meta = json.loads(chaindb_vectors.META.read_text())
    assert extra["control"] == meta["control"]


def test_frozen_live_capture_outcomes_match_the_oracle() -> None:
    """The same for M7.0.11c's forks of two live nodes, with their live controls."""
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        with ledger.SubprocessLedgerOracle() as o:
            ops = o.version().get("ops", [])
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    if not all(op in ops for op in OPS):  # type: ignore[operator]
        pytest.skip(f"{ledger.DEFAULT_IMAGE} has no ChainDB session ops (needs e6 or later)")
    fx = chaindb_vectors.FIXTURES["devnet-live-forks"]
    outcomes, extra, iid = chaindb_vectors.compute(fx.dir, fx.body_swaps)
    extra["control"]["live"] = chaindb_vectors.live_control(outcomes, fx.dir)
    assert ledger.is_pinned(iid)
    blocks, _ = load_fixture(fx.dir)
    assert render_outcomes(outcomes, Codec(list(blocks), blocks)) == fx.scenarios.read_text()
    assert extra["control"] == json.loads(fx.meta.read_text())["control"]


@PENDING_LOE_VECTORS
def test_frozen_loe_outcomes_match_the_oracle() -> None:
    """The LoE scenarios (M7.0.16c) and their controls, again from the oracle image."""
    if not ledger.image_available(ledger.DEFAULT_IMAGE):
        pytest.skip(f"{ledger.DEFAULT_IMAGE} is not built (infra/ledger-oracle/README.md)")
    try:
        with ledger.SubprocessLedgerOracle() as o:
            ops = o.version().get("ops", [])
    except ledger.LedgerOracleError as e:
        pytest.skip(str(e))
    if not chaindb_loe_vectors.has_loe_ops({"ops": ops}):
        if ledger.host_arch() not in ledger.LOE_SESSION_PIN_ARCHES:
            pytest.skip(f"{ledger.DEFAULT_IMAGE}: {chaindb_loe_vectors.NO_LOE_OPS}")
        pytest.fail(
            f"{ledger.DEFAULT_IMAGE} lacks the LoE session ops on {ledger.host_arch()}, "
            "which has an e8 pin: set VIBE_LEDGER_ORACLE_IMAGE to the pinned e8 image"
        )
    run = chaindb_loe_vectors.compute()
    assert not run.crashes, run.crashes
    assert ledger.is_pinned(run.image_id)
    assert (
        chaindb_loe_vectors.render(run.outcomes) == chaindb_loe_vectors.LOE_SCENARIOS.read_text()
    )
    assert run.k is not None
    ctl = chaindb_loe_vectors.control(run.outcomes, chaindb_loe_vectors.base_outcomes(), run.k)
    assert ctl == json.loads(chaindb_loe_vectors.LOE_META.read_text())["control"]
