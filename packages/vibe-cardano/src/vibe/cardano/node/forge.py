"""The forge's leadership step: ``getIsLeaderProof``, and its interim leader inputs.

Implementation module (M7.8.15a). Haskell module:
``Ouroboros.Consensus.NodeKernel.Forge`` (ouroboros-consensus-diffusion 5.5.0.0,
``Forge.hs`` = vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel/Forge.hs at
88ae3dbc): ``getIsLeaderProof`` (Forge.hs:377-413). The rest of ``forge``
(Forge.hs:72-149) still lives in :mod:`vibe.cardano.node.forge_loop`.

Interim until M7.8.15 (a real ``TickedPraosState`` at ``bcPrevPoint``):
:class:`InterimTickedLeaderView` and :data:`INTERIM_PRAOS_LEADER_PROTOCOL` stand
in for ``Ticked (ChainDepState (Praos c))`` and Praos's ``checkIsLeader`` on it.
The ledger view in it is the real one, ``NodeKernel.ledger_view`` (M7.3.11b),
and the leader check reads sigma from that view only; the epoch nonce is the
interim part (gap entry "Forging — the forge loop's leader check reads sigma and
f from interim sources", docs/specs/gaps/block_production.md).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.protocol.leader import meets_leader_threshold, mk_input_vrf
from vibe.cardano.consensus.protocol.praos import PraosConfig, PraosIsLeader, PraosLedgerView
from vibe.cardano.consensus.protocol.praos_common import PraosCanBeLeader
from vibe.cardano.crypto.vrf import CertifiedVRF, vrf_proof_to_hash, vrf_prove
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
from vibe.cardano.ledger.core.keys import hash_key

__all__ = [
    "FAIL_CLOSED_LEADER_PROTOCOL",
    "INTERIM_PRAOS_LEADER_PROTOCOL",
    "InterimPraosLeaderProtocol",
    "InterimTickedLeaderView",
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
# Interim until M7.8.15: the ticked chain-dependent state and checkIsLeader
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InterimTickedLeaderView:
    """What Praos's ``checkIsLeader`` reads from ``Ticked (ChainDepState (Praos c))``.

    Interim until M7.8.15. ``epoch_nonce`` stands for
    ``praosStateEpochNonce (tickedPraosStateChainDepState t)``; ``ledger_view``
    is ``tickedPraosStateLedgerView t``, the slot's ``PraosLedgerView`` from
    ``NodeKernel.ledger_view`` (M7.3.11b), as ``tickChainDepState`` stores it
    (Praos.hs:408-450).
    """

    epoch_nonce: Nonce
    ledger_view: PraosLedgerView


class InterimPraosLeaderProtocol:
    """Praos's ``checkIsLeader`` on an :class:`InterimTickedLeaderView`. Interim until M7.8.15.

    ``rho = evalCertified () (mkInputVRF slot eta0) praosCanBeLeaderSignKeyVRF``;
    leader iff ``meetsLeaderThreshold cfg lv (hashKey praosCanBeLeaderColdVerKey)
    rho``, which reads sigma as ``maybe 0 individualPoolStake`` of the view's
    ``plvPoolDistr``, giving ``PraosIsLeader rho``. The same steps as
    :func:`vibe.cardano.consensus.protocol.leader.check_is_leader`, with the epoch
    nonce given instead of read from a ticked ``PraosState``.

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
        # vkhCold = hashKey praosCanBeLeaderColdVerKey (Praos.hs:427).
        vkh_cold = hash_key(can_be_leader.praos_can_be_leader_cold_ver_key)
        if meets_leader_threshold(cfg, ticked.ledger_view, vkh_cold, rho):
            return PraosIsLeader(praos_is_leader_vrf_res=rho)
        return None


#: The single :class:`InterimPraosLeaderProtocol`. Interim until M7.8.15.
INTERIM_PRAOS_LEADER_PROTOCOL = InterimPraosLeaderProtocol()


class FailClosedLeaderProtocol:
    """``checkIsLeader`` that is always ``Nothing``: the forge's fail-closed slots (M7.3.16c).

    NOT in Haskell (a deliberate, liveness-only divergence until C2). The forge
    loop passes it instead of :data:`INTERIM_PRAOS_LEADER_PROTOCOL` for a slot
    whose leader-check stake is not provably the ledger's ``nesPd``
    (``NodeKernel.leader_stake_unproven``). ``checkShouldForge`` still runs
    ``updateForgeState`` first, so the KES key evolves and its errors are traced
    as in every other slot; the slot then ends as ``NotLeader``
    (``TraceNodeNotLeader``). Deleted at C2 with the genesis seed.
    """

    def check_is_leader(
        self, _cfg: Any, _can_be_leader: Any, _slot: int, _ticked: Any
    ) -> PraosIsLeader | None:
        return None


#: The single :class:`FailClosedLeaderProtocol` (M7.3.16c, until C2).
FAIL_CLOSED_LEADER_PROTOCOL = FailClosedLeaderProtocol()
