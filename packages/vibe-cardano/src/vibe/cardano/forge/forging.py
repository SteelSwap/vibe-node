"""``checkShouldForge``: update the forge state, check leadership, check we can forge.

Implementation module (M7.8.15a) behind the contract stub
:func:`vibe.cardano.forge.api.check_should_forge`.

Haskell module: ``Ouroboros.Consensus.Block.Forging`` (ouroboros-consensus
5.5.0.0, ``Forging.hs`` = vendor/ouroboros-consensus/ouroboros-consensus/src/
ouroboros-consensus/Ouroboros/Consensus/Block/Forging.hs at 88ae3dbc).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.forge.api import (
    BlockForging,
    CannotForge,
    ForgeStateUpdated,
    ForgeStateUpdateError,
    ForgeStateUpdateFailed,
    ForgeStateUpdateSuppressed,
    NotLeader,
    ShouldForge,
    ShouldForgeOutcome,
)

__all__ = ["check_should_forge"]


def check_should_forge(
    block_forging: BlockForging,
    forge_state_info_tracer: Callable[[Any], None],
    cfg: Any,
    slot: int,
    ticked_chain_dep_state: Any,
    *,
    protocol: Any,
) -> ShouldForgeOutcome:
    """Decide whether to forge in ``slot``.

    1. ``updateForgeState cfg slot tickedChainDepState`` (Forging.hs:181).
    2. ``ForgeStateUpdated info``: trace ``info`` once, then the protocol's
       ``checkIsLeader (configConsensus cfg) canBeLeader slot
       tickedChainDepState``: ``Nothing`` is ``NotLeader``; ``Just isLeader``
       runs ``checkCanForge cfg slot tickedChainDepState isLeader info``,
       ``Left`` is ``CannotForge``, ``Right ()`` (``None``) is ``ShouldForge``
       (Forging.hs:200-209).
    3. ``ForgeStateUpdateFailed err`` is ``ForgeStateUpdateError err``
       (Forging.hs:184). Haskell's ``mbIsLeader`` is a lazy ``where`` binding,
       so here the leader check is not run, and nothing is traced.
    4. ``ForgeStateUpdateSuppressed`` is ``NotLeader`` (Forging.hs:185), with
       no leader check and no trace.

    ``protocol`` is the ``ConsensusProtocol`` instance as an object (Python
    has no type-class dispatch); its ``check_is_leader`` is called, never a
    field of ``block_forging`` (the warning at Forging.hs:189-194).
    ``cfg.protocol`` is ``configConsensus cfg`` (``TopLevelConfig``).

    Haskell: ``checkShouldForge`` (Forging.hs:163-209).
    """
    update_info = block_forging.update_forge_state(cfg, slot, ticked_chain_dep_state)
    if isinstance(update_info, ForgeStateUpdated):
        info = update_info.info
        forge_state_info_tracer(info)
        is_leader = protocol.check_is_leader(
            cfg.protocol, block_forging.can_be_leader, slot, ticked_chain_dep_state
        )
        if is_leader is None:
            return NotLeader()
        reason = block_forging.check_can_forge(cfg, slot, ticked_chain_dep_state, is_leader, info)
        if reason is not None:
            return CannotForge(reason)
        return ShouldForge(is_leader)
    if isinstance(update_info, ForgeStateUpdateFailed):
        return ForgeStateUpdateError(update_info.error)
    if isinstance(update_info, ForgeStateUpdateSuppressed):
        return NotLeader()
    raise TypeError(f"updateForgeState returned {update_info!r}, not a ForgeStateUpdateInfo")
