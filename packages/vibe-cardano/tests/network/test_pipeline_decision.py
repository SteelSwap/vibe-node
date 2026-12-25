"""``Ouroboros.Network.Protocol.ChainSync.PipelineDecision`` against its Haskell source.

Every expectation is transcribed from ouroboros-network f4bf3dd0,
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/PipelineDecision.hs``
(PD below), with the line of the guard it exercises:

* ``pipelineDecisionMax`` (PD:103-136), including the sequence its Haddock
  gives for ``omax = 3`` (PD:86-101);
* ``pipelineDecisionMin`` (PD:142-168);
* ``pipelineDecisionLowHighMark`` (PD:171-227): ``goZero``, ``goLow`` and
  ``goHigh`` guard by guard, and the hysteresis its Haddock promises (PD:171-173);
* ``bnoPlus`` (PD:229-231), whose ``Origin`` case is ``At (1 + y)``.

The 200/300 marks the node runs with are read from the vendored
``defaultMiniProtocolParameters`` (cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:218-221),
which ``Ouroboros.Consensus.Node`` passes unchanged (ouroboros-consensus 88ae3dbc,
ouroboros-consensus-diffusion/.../Ouroboros/Consensus/Node.hs:980) to
``pipelineDecisionLowHighMark`` (.../Ouroboros/Consensus/Network/NodeToNode.hs:316-319).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vibe.cardano.network.block import ORIGIN
from vibe.cardano.network.pipeline_decision import (
    CHAIN_SYNC_PIPELINING_HIGH_MARK,
    CHAIN_SYNC_PIPELINING_LOW_MARK,
    PipelineDecision,
    bno_plus,
    constant_pipeline_decision,
    pipeline_decision_low_high_mark,
    pipeline_decision_max,
    pipeline_decision_min,
    run_pipeline_decision,
)

REQ = PipelineDecision.REQUEST
PIPE = PipelineDecision.PIPELINE
COP = PipelineDecision.COLLECT_OR_PIPELINE
COL = PipelineDecision.COLLECT

REPO = Path(__file__).resolve().parents[4]
NODE_TO_NODE_HS = (
    REPO / "vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/NodeToNode.hs"
)


# ---------------------------------------------------------------------------
# bnoPlus (PD:229-231)
# ---------------------------------------------------------------------------


def test_bno_plus_at_adds() -> None:
    assert bno_plus(10, 3) == 13  # bnoPlus (At x) y = At (x + y)


def test_bno_plus_origin_is_one_plus() -> None:
    assert bno_plus(ORIGIN, 0) == 1  # bnoPlus Origin y = At (1 + y)
    assert bno_plus(ORIGIN, 5) == 6


# ---------------------------------------------------------------------------
# pipelineDecisionMax (PD:103-136), pipelineDecisionMin (PD:142-168)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "cli", "srv", "want"),
    [
        (0, 5, 5, REQ),  # Zero, cli == srv (PD:110-111)
        (0, ORIGIN, ORIGIN, REQ),
        (0, 5, 6, PIPE),  # Zero, otherwise (PD:113-114)
        (0, 6, 5, PIPE),  # ahead of the producer: equality only (PD:107-109)
        (0, ORIGIN, 0, PIPE),
        (2, 5, 7, COL),  # Succ, cli + n >= srv (PD:126-127)
        (3, 0, 100, COL),  # Succ, n >= omax (omax = 3)
        (2, 0, 100, PIPE),  # Succ, otherwise (PD:129-130)
    ],
)
def test_pipeline_decision_max_guards(n: int, cli: object, srv: object, want: object) -> None:
    assert pipeline_decision_max(3, n, cli, srv) is want


@pytest.mark.parametrize(
    ("n", "cli", "srv", "want"),
    [
        (0, 5, 5, REQ),
        (0, 5, 6, PIPE),
        (2, 5, 7, COL),  # cli + n >= srv
        (3, 0, 100, COL),  # n >= omax
        (2, 0, 100, COP),  # otherwise CollectOrPipeline (PD:161-162)
    ],
)
def test_pipeline_decision_min_guards(n: int, cli: object, srv: object, want: object) -> None:
    assert pipeline_decision_min(3, n, cli, srv) is want


def _simulate(mk, srv_tip: int, steps: int, *, ready: bool) -> list[tuple[PipelineDecision, int]]:
    """Drive a decision as ``ExamplesPipelined.chainSyncClientPipelined`` does.

    ouroboros-network protocols/tests-lib/Ouroboros/Network/Protocol/ChainSync/ExamplesPipelined.hs:62-140:
    ``Pipeline`` raises the outstanding count, a collected roll forward lowers
    it and moves the client tip to the header's block number. ``CollectOrPipeline``
    collects when a reply is ``ready`` and pipelines otherwise (typed-protocols
    ``Collect (Just k)`` over ``tryReadTQueue``, Driver.hs:315-322). ``Request``
    only comes when the client is at the server's tip, which ends the run.
    """
    out: list[tuple[PipelineDecision, int]] = []
    n, cli = 0, ORIGIN
    for _ in range(steps):
        d, mk = run_pipeline_decision(mk, n, cli, srv_tip)
        out.append((d, n))
        if d is REQ:
            break
        if d is PIPE or (d is COP and not ready):
            n += 1
        else:
            n -= 1
            cli = 0 if cli is ORIGIN else cli + 1
    return out


def test_pipeline_decision_max_haddock_sequence() -> None:
    """``omax = 3``: Pipeline x3, then Collect/Pipeline pairs, then Collect x3 (PD:86-101)."""
    mk = constant_pipeline_decision(lambda n, c, s: pipeline_decision_max(3, n, c, s))
    seq = [d for d, _ in _simulate(mk, 20, 200, ready=True)]
    assert seq[:7] == [PIPE, PIPE, PIPE, COL, PIPE, COL, PIPE]
    # the end: the last pipelined request, then the three outstanding are
    # collected, and the client, now at the server's tip, sends a plain request
    assert seq[-5:] == [PIPE, COL, COL, COL, REQ]


def test_constant_pipeline_decision_returns_itself() -> None:
    mk = constant_pipeline_decision(lambda n, c, s: pipeline_decision_max(3, n, c, s))
    _, mk2 = run_pipeline_decision(mk, 0, 1, 1)
    assert mk2 is mk


# ---------------------------------------------------------------------------
# pipelineDecisionLowHighMark (PD:171-227)
# ---------------------------------------------------------------------------


def _states(low: int, high: int):
    """``(goLow, goHigh)``: goLow is the start; goHigh is what goLow returns at the mark."""
    go_low = pipeline_decision_low_high_mark(low, high)
    d, go_high = run_pipeline_decision(go_low, high, 0, 10_000)
    assert d is COL
    return go_low, go_high


def test_low_high_go_zero_request_when_equal() -> None:
    go_low, go_high = _states(200, 300)
    for st in (go_low, go_high):  # both delegate Zero to goZero (PD:196, 213)
        d, nxt = run_pipeline_decision(st, 0, 7, 7)
        assert d is REQ
        assert nxt is go_low  # goZero returns goLow (PD:179-187)


def test_low_high_go_zero_pipeline_otherwise() -> None:
    go_low, go_high = _states(200, 300)
    for st in (go_low, go_high):
        d, nxt = run_pipeline_decision(st, 0, ORIGIN, 3)
        assert d is PIPE
        assert nxt is go_low


def test_low_high_go_low_collect_when_caught_up() -> None:
    go_low, _ = _states(200, 300)
    d, nxt = run_pipeline_decision(go_low, 2, 10, 12)  # cli + n >= srv (PD:198-199)
    assert (d, nxt) == (COL, go_low)


def test_low_high_go_low_origin_client_uses_one_plus() -> None:
    go_low, _ = _states(200, 300)
    # bnoPlus Origin 1 = At 2 >= At 2: Collect; against At 3: CollectOrPipeline.
    assert run_pipeline_decision(go_low, 1, ORIGIN, 2)[0] is COL
    assert run_pipeline_decision(go_low, 1, ORIGIN, 3)[0] is COP


def test_low_high_go_low_switches_to_high_at_mark() -> None:
    go_low, go_high = _states(200, 300)
    d, nxt = run_pipeline_decision(go_low, 300, 0, 10_000)  # n >= highMark (PD:201-202)
    assert d is COL
    assert nxt is go_high
    assert nxt is not go_low


def test_low_high_go_low_collect_or_pipeline_below_mark() -> None:
    go_low, _ = _states(200, 300)
    d, nxt = run_pipeline_decision(go_low, 299, 0, 10_000)  # otherwise (PD:204-205)
    assert (d, nxt) == (COP, go_low)


def test_low_high_go_high_collects_down_to_low_mark() -> None:
    go_low, go_high = _states(200, 300)
    for n in (299, 250, 201):  # n > lowMark: Collect, goHigh (PD:216-218)
        d, nxt = run_pipeline_decision(go_high, n, 0, 10_000)
        assert (d, nxt) == (COL, go_high)
    d, nxt = run_pipeline_decision(go_high, 200, 0, 10_000)  # else CollectOrPipeline, goLow
    assert (d, nxt) == (COP, go_low)
    # goHigh ignores the tips: caught up, it still collects above the low mark
    assert run_pipeline_decision(go_high, 250, 9_999, 10_000)[0] is COL


def test_low_high_hysteresis_bounds_outstanding() -> None:
    """At most ``highMark`` in flight; past it, collect to ``lowMark`` first (PD:171-173)."""
    trace = _simulate(pipeline_decision_low_high_mark(200, 300), 2_000, 5_000, ready=False)
    peak = max(n for _, n in trace)
    assert peak == 300
    # After reaching 300 the next pipelined request comes only at <= 200 outstanding.
    i = next(i for i, (_, n) in enumerate(trace) if n == 300)
    j = next(j for j in range(i, len(trace)) if trace[j][0] in (PIPE, COP))
    assert trace[j][1] == 200
    assert all(d is COL for d, _ in trace[i:j])


def test_low_mark_above_high_mark_is_an_assertion() -> None:
    with pytest.raises(AssertionError):
        pipeline_decision_low_high_mark(301, 300)  # assert (lowMark <= highMark) (PD:177)


def test_default_marks_are_the_haskell_defaults() -> None:
    src = NODE_TO_NODE_HS.read_text()
    low = re.search(r"chainSyncPipeliningLowMark\s*=\s*(\d+)", src)
    high = re.search(r"chainSyncPipeliningHighMark\s*=\s*(\d+)", src)
    assert low and high, "defaultMiniProtocolParameters not found in the vendored NodeToNode.hs"
    assert CHAIN_SYNC_PIPELINING_LOW_MARK == int(low.group(1)) == 200
    assert CHAIN_SYNC_PIPELINING_HIGH_MARK == int(high.group(1)) == 300
