"""Chain-sync pipelining decisions: when to pipeline a ``MsgRequestNext`` and when to collect.

Haskell: ``Ouroboros.Network.Protocol.ChainSync.PipelineDecision``, ouroboros-network
f4bf3dd0, ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/PipelineDecision.hs``
(PD below). The consensus ChainSync client (:mod:`vibe.cardano.network.chainsync_client`)
runs ``pipelineDecisionLowHighMark`` with the node's
``chainSyncPipeliningLowMark``/``chainSyncPipeliningHighMark`` (200/300):
ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs:316-319``,
with ``miniProtocolParameters = defaultMiniProtocolParameters``
(``.../Ouroboros/Consensus/Node.hs:980``; ouroboros-network
``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:218-221``).

Haskell indexes a decision by the type-level count of outstanding requests
(``PipelineDecision n``: ``Request`` only at ``Z``, ``Collect`` and
``CollectOrPipeline`` only at ``S n``); here the count is the ``n`` argument
and the decisions are a plain enum. ``WithOrigin BlockNo`` is
:data:`~vibe.cardano.network.block.ORIGIN` or an ``int``, ordered with
``Origin`` below every block number (the derived ``Ord (WithOrigin a)``).
"""

from __future__ import annotations

import enum
from collections.abc import Callable

from vibe.cardano.network.block import BlockNo, Origin, WithOrigin

__all__ = [
    "CHAIN_SYNC_PIPELINING_HIGH_MARK",
    "CHAIN_SYNC_PIPELINING_LOW_MARK",
    "MkPipelineDecision",
    "PipelineDecision",
    "bno_plus",
    "constant_pipeline_decision",
    "pipeline_decision_low_high_mark",
    "pipeline_decision_max",
    "pipeline_decision_min",
    "run_pipeline_decision",
]

#: ``chainSyncPipeliningLowMark`` of ``defaultMiniProtocolParameters``
#: (ouroboros-network ``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:220``).
CHAIN_SYNC_PIPELINING_LOW_MARK = 200
#: ``chainSyncPipeliningHighMark`` of ``defaultMiniProtocolParameters``
#: (ouroboros-network ``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:221``).
CHAIN_SYNC_PIPELINING_HIGH_MARK = 300


class PipelineDecision(enum.Enum):
    """What the client does next.

    Haskell: ``data PipelineDecision n`` (PD:34-38): ``Request`` (a plain,
    non-pipelined request; only with nothing outstanding), ``Pipeline`` (send
    one more pipelined request), ``CollectOrPipeline`` (collect a reply if
    one is ready, otherwise pipeline; only with requests outstanding) and
    ``Collect`` (wait for and collect a reply; only with requests outstanding).
    """

    REQUEST = "Request"
    PIPELINE = "Pipeline"
    COLLECT_OR_PIPELINE = "CollectOrPipeline"
    COLLECT = "Collect"


DecisionFn = Callable[[int, WithOrigin[BlockNo], WithOrigin[BlockNo]], PipelineDecision]


class MkPipelineDecision:
    """A pipelining strategy: decide, and return the strategy for the next step.

    Haskell: ``data MkPipelineDecision`` (PD:60-65), a wrapper around
    ``forall n. Nat n -> WithOrigin BlockNo -> WithOrigin BlockNo ->
    (PipelineDecision n, MkPipelineDecision)``. The arguments are the number
    of requests not yet collected, the block number of the client's tip (the
    candidate's head) and that of the server's tip.
    """

    __slots__ = ("_f",)

    def __init__(
        self,
        f: Callable[
            [int, WithOrigin[BlockNo], WithOrigin[BlockNo]],
            tuple[PipelineDecision, MkPipelineDecision],
        ],
    ) -> None:
        self._f = f

    def __call__(
        self,
        n: int,
        client_tip_block_no: WithOrigin[BlockNo],
        server_tip_block_no: WithOrigin[BlockNo],
    ) -> tuple[PipelineDecision, MkPipelineDecision]:
        return self._f(n, client_tip_block_no, server_tip_block_no)


def run_pipeline_decision(
    mk: MkPipelineDecision,
    n: int,
    client_tip_block_no: WithOrigin[BlockNo],
    server_tip_block_no: WithOrigin[BlockNo],
) -> tuple[PipelineDecision, MkPipelineDecision]:
    """Haskell: ``runPipelineDecision`` (PD:68-73)."""
    if n < 0:
        raise ValueError(f"negative outstanding count {n}")
    return mk(n, client_tip_block_no, server_tip_block_no)


def constant_pipeline_decision(f: DecisionFn) -> MkPipelineDecision:
    """A strategy without state: ``f`` decides every step.

    Haskell: ``constantPipelineDecision`` (PD:76-81).
    """

    def go(
        n: int, c: WithOrigin[BlockNo], s: WithOrigin[BlockNo]
    ) -> tuple[PipelineDecision, MkPipelineDecision]:
        return f(n, c, s), mk

    mk = MkPipelineDecision(go)
    return mk


# ---------------------------------------------------------------------------
# WithOrigin BlockNo arithmetic
# ---------------------------------------------------------------------------


def _key(b: WithOrigin[BlockNo]) -> int:
    """``Origin`` sorts below ``At 0`` (the derived ``Ord (WithOrigin a)``)."""
    return -1 if isinstance(b, Origin) else b


def _eq(a: WithOrigin[BlockNo], b: WithOrigin[BlockNo]) -> bool:
    return _key(a) == _key(b)


def _ge(a: WithOrigin[BlockNo], b: WithOrigin[BlockNo]) -> bool:
    return _key(a) >= _key(b)


def bno_plus(b: WithOrigin[BlockNo], y: BlockNo) -> BlockNo:
    """``bnoPlus (At x) y = At (x + y)``; ``bnoPlus Origin y = At (1 + y)``.

    The ``Origin`` case is Haskell's as written (not ``At (y - 1)``).

    Haskell: ``bnoPlus`` (PD:229-231).
    """
    if isinstance(b, Origin):
        return 1 + y
    return b + y


# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------


def pipeline_decision_max(
    omax: int, n: int, cli_tip_block_no: WithOrigin[BlockNo], srv_tip_block_no: WithOrigin[BlockNo]
) -> PipelineDecision:
    """Pipeline up to ``omax`` requests; collect when caught up or at ``omax``.

    Haskell: ``pipelineDecisionMax`` (PD:103-136).
    """
    if n == 0:
        # Equality, so being ahead of the producer still pipelines (PD:107-114).
        if _eq(cli_tip_block_no, srv_tip_block_no):
            return PipelineDecision.REQUEST
        return PipelineDecision.PIPELINE
    if _ge(bno_plus(cli_tip_block_no, n), srv_tip_block_no) or n >= omax:
        return PipelineDecision.COLLECT
    return PipelineDecision.PIPELINE


def pipeline_decision_min(
    omax: int, n: int, cli_tip_block_no: WithOrigin[BlockNo], srv_tip_block_no: WithOrigin[BlockNo]
) -> PipelineDecision:
    """At most ``omax`` requests, collecting eagerly.

    Haskell: ``pipelineDecisionMin`` (PD:142-168).
    """
    if n == 0:
        if _eq(cli_tip_block_no, srv_tip_block_no):
            return PipelineDecision.REQUEST
        return PipelineDecision.PIPELINE
    if _ge(bno_plus(cli_tip_block_no, n), srv_tip_block_no) or n >= omax:
        return PipelineDecision.COLLECT
    return PipelineDecision.COLLECT_OR_PIPELINE


def pipeline_decision_low_high_mark(low_mark: int, high_mark: int) -> MkPipelineDecision:
    """Pipeline up to ``high_mark`` requests; past it, collect down to ``low_mark``.

    Two mutually recursive strategies: ``goLow`` (the start) pipelines while
    under the high mark and switches to ``goHigh`` when it reaches it;
    ``goHigh`` collects while more than ``low_mark`` are outstanding, then
    returns to ``goLow``. With nothing outstanding both use ``goZero``, which
    returns ``goLow``.

    Haskell: ``pipelineDecisionLowHighMark`` (PD:171-227); its
    ``assert (lowMark <= highMark)`` (PD:177) is a Python ``assert``.
    """
    assert low_mark <= high_mark

    def go_zero(
        c: WithOrigin[BlockNo], s: WithOrigin[BlockNo]
    ) -> tuple[PipelineDecision, MkPipelineDecision]:
        # PD:179-187
        if _eq(c, s):
            return PipelineDecision.REQUEST, go_low
        return PipelineDecision.PIPELINE, go_low

    def low(
        n: int, c: WithOrigin[BlockNo], s: WithOrigin[BlockNo]
    ) -> tuple[PipelineDecision, MkPipelineDecision]:
        # PD:193-208
        if n == 0:
            return go_zero(c, s)
        if _ge(bno_plus(c, n), s):
            return PipelineDecision.COLLECT, go_low
        if n >= high_mark:
            return PipelineDecision.COLLECT, go_high
        return PipelineDecision.COLLECT_OR_PIPELINE, go_low

    def high(
        n: int, c: WithOrigin[BlockNo], s: WithOrigin[BlockNo]
    ) -> tuple[PipelineDecision, MkPipelineDecision]:
        # PD:210-221
        if n == 0:
            return go_zero(c, s)
        if n > low_mark:
            return PipelineDecision.COLLECT, go_high
        return PipelineDecision.COLLECT_OR_PIPELINE, go_low

    go_low = MkPipelineDecision(low)
    go_high = MkPipelineDecision(high)
    return go_low
