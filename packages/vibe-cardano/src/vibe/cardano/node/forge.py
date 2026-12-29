"""The forge's leadership step: ``getIsLeaderProof``, and the forge loop's leader check.

Implementation module (M7.8.15a). Haskell module:
``Ouroboros.Consensus.NodeKernel.Forge`` (ouroboros-consensus-diffusion 5.5.0.0,
``Forge.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs at
88ae3dbc): ``getIsLeaderProof`` (Forge.hs:377-413). The rest of ``forge``
(Forge.hs:72-149) still lives in :mod:`vibe.cardano.node.forge_loop`.

Interim until M7.8.15 (the hard fork forging record): :class:`HardForkLeaderCheck`
runs the hard fork ``checkIsLeader`` on the hard fork ticked chain-dependent
state of the ledger state at ``bcPrevPoint`` (M7.6.9d), for the era record the
forge loop still drives.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.consensus.protocol.praos import PraosIsLeader
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader
from vibe.cardano.forge.api import (
    BlockForging,
    CannotForge,
    ForgeStateUpdateError,
    NotLeader,
    ShouldForge,
)
from vibe.cardano.forge.forging import check_should_forge
from vibe.cardano.forge.trace import (
    TraceForgeStateUpdateError,
    TraceNodeCannotForge,
    TraceNodeIsLeader,
    TraceNodeNotLeader,
)

__all__ = [
    "HardForkLeaderCheck",
    "get_is_leader_proof",
]


def get_is_leader_proof(
    trace: Callable[[Any], None],
    forge_state_info_tracer: Callable[[Any], None],
    block_forging: BlockForging,
    cfg: Any,
    slot: int,
    ticked_chain_dep_state: Any,
    *,
    protocol: Any,
) -> Any | None:
    """The leadership proof for ``slot``, or ``None`` (``exitEarly``) after tracing why not.

    ``checkShouldForge``, then: ``ForgeStateUpdateError err`` traces
    ``TraceForgeStateUpdateError``, ``CannotForge c`` traces
    ``TraceNodeCannotForge``, ``NotLeader`` traces ``TraceNodeNotLeader``, and
    each exits early; ``ShouldForge p`` traces ``TraceNodeIsLeader`` and gives
    ``p``. ``forge_state_info_tracer`` is ``contramap (TraceLabelCreds
    (forgeLabel blockForging)) forgeStateInfoTracer``: the caller labels it.

    Haskell: ``getIsLeaderProof`` (Forge.hs:377-413).
    """
    should_forge = check_should_forge(
        block_forging,
        forge_state_info_tracer,
        cfg,
        slot,
        ticked_chain_dep_state,
        protocol=protocol,
    )
    match should_forge:
        case ForgeStateUpdateError(err):
            trace(TraceForgeStateUpdateError(slot, err))
            return None
        case CannotForge(reason):
            trace(TraceNodeCannotForge(slot, reason))
            return None
        case NotLeader():
            trace(TraceNodeNotLeader(slot))
            return None
        case ShouldForge(proof):
            trace(TraceNodeIsLeader(slot))
            return proof
    raise TypeError(f"checkShouldForge returned {should_forge!r}")


# ---------------------------------------------------------------------------
# Interim until M7.8.15: the leader check of the era record
# ---------------------------------------------------------------------------


class HardForkLeaderCheck:
    """``checkIsLeader`` of the hard fork protocol, for the forge loop's era record.

    ``checkShouldForge`` calls ``checkIsLeader (configConsensus cfg)``. The
    forge loop's ``cfg`` is still the era's Praos one (the era record of
    ``praos_block_forging``, whose ``praosCheckCanForge`` reads it) until
    M7.8.15 drives the hard fork record; so this check carries the hard fork
    consensus config of ``pInfoConfig`` itself and ignores the ``cfg`` it is
    given. It is the hard fork ``check``
    (:func:`vibe.cardano.consensus.hardfork.combinator.protocol.check`,
    Protocol.hs:258-306) on the hard fork ticked state: the current era's
    Praos ``checkIsLeader`` (Praos.hs:408-430) with its config completed by
    the ticked state's ``EpochInfo``. The epoch nonce and the pool
    distribution are the ticked state's, that is the ledger state's at
    ``bcPrevPoint``.
    """

    __slots__ = ("_cfg",)

    def __init__(self, hard_fork_consensus_config: Any) -> None:
        self._cfg = hard_fork_consensus_config

    def check_is_leader(
        self, _cfg: Any, can_be_leader: PraosCanBeLeader, slot: int, ticked: Any
    ) -> PraosIsLeader | None:
        from vibe.cardano.consensus.hardfork.combinator.protocol import check

        return check(self._cfg, can_be_leader, slot, ticked)  # type: ignore[no-any-return]
