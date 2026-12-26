"""The forge's leadership step: ``getIsLeaderProof``, and its interim leader inputs.

Implementation module (M7.8.15a). Haskell module:
``Ouroboros.Consensus.NodeKernel.Forge`` (ouroboros-consensus-diffusion 5.5.0.0,
``Forge.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs at
88ae3dbc): ``getIsLeaderProof`` (Forge.hs:377-413). The rest of ``forge``
(Forge.hs:72-149) still lives in :mod:`vibe.cardano.node.forge_loop`.

Interim until M7.3.11 (the forecast ``PraosLedgerView`` and a real
``TickedPraosState`` at ``bcPrevPoint``): :class:`InterimTickedLeaderView`,
:data:`INTERIM_PRAOS_LEADER_PROTOCOL` and :func:`interim_pool_sigma` stand in
for ``Ticked (ChainDepState (Praos c))`` and Praos's ``checkIsLeader`` on it
(gap entry "Forging — the forge loop's leader check reads sigma and f from
interim sources", docs/specs/gaps/block_production.md).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from vibe.cardano.consensus.protocol.leader import check_leader_value, mk_input_vrf
from vibe.cardano.consensus.protocol.praos import PraosConfig, PraosIsLeader
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader
from vibe.cardano.crypto.vrf import CertifiedVRF, vrf_leader_value, vrf_proof_to_hash, vrf_prove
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
from vibe.cardano.ledger.core.base_types import Nonce

__all__ = [
    "INTERIM_PRAOS_LEADER_PROTOCOL",
    "InterimPraosLeaderProtocol",
    "InterimTickedLeaderView",
    "get_is_leader_proof",
    "interim_pool_sigma",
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
# Interim until M7.3.11: the ticked chain-dependent state and checkIsLeader
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InterimTickedLeaderView:
    """What Praos's ``checkIsLeader`` reads from ``Ticked (ChainDepState (Praos c))``.

    Interim until M7.3.11. ``epoch_nonce`` stands for
    ``praosStateEpochNonce (tickedPraosStateChainDepState t)``; ``pool_sigma``
    for ``individualPoolStake`` of our pool in the ticked ledger view's
    ``PoolDistr``, ``0`` when the pool is absent (Praos.hs:408-430, 541-561).
    """

    epoch_nonce: Nonce
    pool_sigma: Fraction


class InterimPraosLeaderProtocol:
    """Praos's ``checkIsLeader`` on an :class:`InterimTickedLeaderView`. Interim until M7.3.11.

    ``rho = evalCertified () (mkInputVRF slot eta0) praosCanBeLeaderSignKeyVRF``;
    leader iff ``checkLeaderNatValue (vrfLeaderValue rho) sigma praosLeaderF``,
    giving ``PraosIsLeader rho``. The same steps as
    :func:`vibe.cardano.consensus.protocol.leader.check_is_leader`, with sigma
    given instead of looked up in a ``PoolDistr``.

    Haskell: ``checkIsLeader`` and ``meetsLeaderThreshold`` (Praos.hs:408-430, 541-561).
    """

    __slots__ = ()

    def check_is_leader(
        self,
        cfg: PraosConfig,
        can_be_leader: PraosCanBeLeader,
        slot: int,
        ticked: InterimTickedLeaderView,
    ) -> PraosIsLeader | None:
        # evalCertified () (mkInputVRF slot eta0) vrfSK: the proof and its output.
        proof = vrf_prove(
            can_be_leader.praos_can_be_leader_sign_key_vrf,
            mk_input_vrf(slot, ticked.epoch_nonce),
        )
        rho = CertifiedVRF(output=vrf_proof_to_hash(proof), proof=proof)
        # vrfLeaderValue's 32-byte hash read with checkLeaderValue's 2^(8 * 32)
        # bound is vrfLeaderValue's BoundedNatural (cardano-protocol VRF.hs:111-118).
        if check_leader_value(
            vrf_leader_value(rho.output), ticked.pool_sigma, cfg.praos_params.praos_leader_f
        ):
            return PraosIsLeader(praos_is_leader_vrf_res=rho)
        return None


#: The single :class:`InterimPraosLeaderProtocol`. Interim until M7.3.11.
INTERIM_PRAOS_LEADER_PROTOCOL = InterimPraosLeaderProtocol()


def interim_pool_sigma(node_kernel: Any, pool_id: bytes) -> Fraction:
    """Our pool's relative stake, read now, with nothing carried between slots.

    Interim until M7.3.11 (EPOCH-M4 fixed here: no stale sigma). The sources and
    their precision are CPH-7's, EPOCH-12's and EPOCH-16's:

    1. ``stake_tvar`` is non-empty: an absent pool is ``0``; a ``PoolInfo`` gives
       its ``relative_stake``; a legacy ``int`` gives ``entry / sum`` of the
       integer values (``0`` if that is ``0``).
    2. Otherwise ``stake_distribution``: an absent pool is ``0``, else
       ``pool / total`` (``0`` if the total is ``0``).
    3. Otherwise ``0``.

    Haskell: ``r = maybe 0 individualPoolStake (Map.lookup keyHash poolDistr)``
    (``meetsLeaderThreshold``, Praos.hs:551-554), on the ledger view of the slot.
    """
    snap = node_kernel.stake_tvar.value
    if snap:
        entry = snap.get(pool_id)
        if entry is None:
            return Fraction(0)
        if hasattr(entry, "relative_stake"):
            return Fraction(entry.relative_stake)
        total = sum(v for v in snap.values() if isinstance(v, int | float))
        return Fraction(entry) / Fraction(total) if total > 0 else Fraction(0)
    dist = getattr(node_kernel, "stake_distribution", None)
    if dist:
        stake = dist.get(pool_id)
        if stake is None:
            return Fraction(0)
        total = sum(dist.values())
        return Fraction(stake, total) if total > 0 else Fraction(0)
    return Fraction(0)
