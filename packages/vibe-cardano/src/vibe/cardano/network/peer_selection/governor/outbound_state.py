"""The trusted-state rule: ``outboundConnectionsState`` and ``readAssociationMode`` (M7.7.17a).

This is the signal the Genesis State Machine reads as "Honest Availability
Assumption satisfied" (consensus ``NodeKernel.hs:324-330``, ``isHaaSatisfied``):
the GSM leaves PreSyncing only while it is ``TrustedStateWithExternalPeers``.
Haskell computes it in the Cardano peer-selection governor on every iteration
and writes it to the node kernel's ``varOutboundConnectionsState`` when it
changes. This module is the pure rule and the write; since M7.7.17b the
governor stand-in runs them after every decision, in its ``updateWithState``
hook (``vibe.cardano.node.run.mk_update_outbound_connections_state``), over the
sets the static connector's events keep (design page
``docs/development/genesis-mode.md`` §2.2).

Haskell, ouroboros-network f4bf3dd0 and ouroboros-consensus 88ae3dbc (the
11.2.4 pins):

* ``CGT`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/
  PeerSelection/Governor/Types.hs
* ``GT`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/
  PeerSelection/Governor/Types.hs
* ``LRP`` = vendor/ouroboros-network/cardano-diffusion/api/lib/Cardano/Network/
  PeerSelection/LocalRootPeers.hs
* ``CLRP`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/
  PeerSelection/State/LocalRootPeers.hs
* ``XRP`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/
  PeerSelection/ExtraRootPeers.hs
* ``NODE`` = vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
  ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs

=====================================  ==========================================
Haskell                                vibe
=====================================  ==========================================
``OutboundConnectionsState``           :class:`OutboundConnectionsState` (LRP:8-20)
``AssociationMode``                    :class:`.types.AssociationMode` (GT:725-744)
``readAssociationMode``                :func:`read_association_mode` (CGT:179-203)
``outboundConnectionsState``           :func:`outbound_connections_state` (CGT:59-118)
``trustableKeysSet``                   :func:`trustable_keys_set` (CLRP:56-64)
the sets it reads from                 :class:`OutboundStateView`, :func:`outbound_state_view`
``PeerSelectionSetsWithSizes``         (GT:1300-1320, XRP:83-104)
``updateOutboundConnectionsState``     :func:`update_outbound_connections_state`
(the node's instance)                  (NODE:621-625)
=====================================  ==========================================

The rows of the rule, every mode (CGT:84-116):

==================  ====================  ===========  ================================
Association mode    Bootstrap flag        Mode         Trusted iff
==================  ====================  ===========  ================================
``LocalRootsOnly``  any                   any          established ⊆ trustable local roots
``Unrestricted``    ``UseBootstrapPeers`` any          established ⊆ established bootstrap ∪
                                                       trustable local roots, and an
                                                       active bootstrap peer exists
``Unrestricted``    none                  Praos        never
``Unrestricted``    none                  Genesis      active big ledger peers >= the minimum
==================  ====================  ===========  ================================

"Established" here is ``viewEstablishedPeers``: the established peers **minus
the established big ledger peers** (GT:1315, :1319). An established big ledger
peer therefore never breaks the first two rows.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterparts named above.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.peer_selection.governor.types import AssociationMode
from vibe.cardano.node.configuration import ConsensusMode
from vibe.cardano.node.topology import (
    DontUseBootstrapPeers,
    DontUseLedgerPeers,
    LocalRootConfig,
    PeerTrustable,
    UseBootstrapPeers,
    UseLedgerPeers,
)
from vibe.core.stm import Transaction, TVar

__all__ = [
    "OutboundConnectionsState",
    "OutboundStateView",
    "outbound_connections_state",
    "outbound_state_view",
    "read_association_mode",
    "trustable_keys_set",
    "update_outbound_connections_state",
]


class OutboundConnectionsState(enum.Enum):
    """``OutboundConnectionsState`` (LRP:8-20), the HAA signal the GSM reads.

    ``TRUSTED_STATE_WITH_EXTERNAL_PEERS``: in Praos mode, connected only to
    trusted local roots and at least one bootstrap peer; in Genesis mode,
    meeting the target of active big ledger peers; or ``LocalRootsOnly`` and
    connected only to trustable local roots. ``UNTRUSTED_STATE`` otherwise.
    The node kernel's variable starts ``UNTRUSTED_STATE`` (consensus
    ``NodeKernel.hs:275``).
    """

    TRUSTED_STATE_WITH_EXTERNAL_PEERS = "TrustedStateWithExternalPeers"
    UNTRUSTED_STATE = "UntrustedState"


def trustable_keys_set[P](local_root_peers: Mapping[P, LocalRootConfig]) -> frozenset[P]:
    """The local roots configured ``trustable``.

    ``local_root_peers`` is ``toMap`` of the governor's ``LocalRootPeers``:
    every local root address with its ``LocalRootConfig``.

    Haskell: ``trustableKeysSet`` (CLRP:56-64): the keys whose
    ``extraLocalRootFlags`` is ``IsTrustable``.
    """
    return frozenset(
        peer
        for peer, config in local_root_peers.items()
        if config.extra_local_root_flags is PeerTrustable.IS_TRUSTABLE
    )


def read_association_mode(
    tx: Transaction,
    read_use_ledger_peers: Callable[[Transaction], DontUseLedgerPeers | UseLedgerPeers],
    peer_sharing: PeerSharing,
    use_bootstrap_peers: DontUseBootstrapPeers | UseBootstrapPeers,
) -> AssociationMode:
    """Classify the node: ``LocalRootsOnly`` or ``Unrestricted``.

    ``read_use_ledger_peers`` is the STM action reading the topology's current
    ``useLedgerPeers`` (it changes on a topology reload); it runs in ``tx``.
    ``peer_sharing`` is the node's configured ``PeerSharing``;
    ``use_bootstrap_peers`` the governor's current bootstrap flag.

    Haskell: ``readAssociationMode`` (CGT:179-203): ``LocalRootsOnly`` only for
    ``(DontUseLedgerPeers, PeerSharingDisabled, DontUseBootstrapPeers)`` or for
    ``(DontUseLedgerPeers, PeerSharingDisabled, UseBootstrapPeers config)`` with
    ``null config``. Any ``UseLedgerPeers``, whatever its slot, is
    ``Unrestricted``. (GT:731-737 also mentions a synced node with bootstrap
    peers; the code reads only the list, and so does this.)
    """
    use_ledger_peers = read_use_ledger_peers(tx)
    if isinstance(use_ledger_peers, DontUseLedgerPeers) and peer_sharing is PeerSharing.DISABLED:
        if isinstance(use_bootstrap_peers, DontUseBootstrapPeers):
            return AssociationMode.LOCAL_ROOTS_ONLY
        if not use_bootstrap_peers.peers:
            return AssociationMode.LOCAL_ROOTS_ONLY
    return AssociationMode.UNRESTRICTED


@dataclass(frozen=True, slots=True)
class OutboundStateView[P]:
    """The fields of ``PeerSelectionSetsWithSizes`` that ``outboundConnectionsState`` reads.

    Attributes:
        established_peers: ``viewEstablishedPeers``'s set: established peers
            that are not big ledger peers (GT:1315).
        active_big_ledger_peers: ``viewActiveBigLedgerPeers``'s size: active
            big ledger peers (GT:1320).
        established_bootstrap_peers: ``viewEstablishedBootstrapPeers``'s set
            (XRP:103).
        active_bootstrap_peers: ``viewActiveBootstrapPeers``'s set (XRP:104).
    """

    established_peers: frozenset[P]
    active_big_ledger_peers: int
    established_bootstrap_peers: frozenset[P]
    active_bootstrap_peers: frozenset[P]


def outbound_state_view[P](
    established: AbstractSet[P],
    active: AbstractSet[P],
    big_ledger_peers: AbstractSet[P],
    bootstrap_peers: AbstractSet[P],
) -> OutboundStateView[P]:
    """The view's sets from the governor's raw sets.

    Haskell: ``peerSelectionStateToView`` (GT:1300-1320) and the Cardano
    ``mkViewExtraPeers`` (XRP:83-104), restricted to what
    ``outboundConnectionsState`` reads:

    * ``establishedBigLedgerPeersSet = establishedSet ∩ bigLedgerSet``;
    * ``activeBigLedgerPeersSet = establishedBigLedgerPeersSet ∩ activePeers``;
    * ``establishedPeersSet = establishedSet \\ establishedBigLedgerPeersSet``;
    * ``activePeersSet = activePeers \\ activeBigLedgerPeersSet``;
    * the established and active bootstrap peers are those sets ∩ the bootstrap set.

    Args:
        established: ``EstablishedPeers.toSet establishedPeers``, warm and hot.
        active: ``activePeers``, the hot peers (a subset of ``established``).
        big_ledger_peers: ``getBigLedgerPeers publicRootPeers``.
        bootstrap_peers: ``bootstrapPeers`` of the public roots' ``ExtraPeers``.
    """
    established_big_ledger = frozenset(established) & frozenset(big_ledger_peers)
    active_big_ledger = established_big_ledger & frozenset(active)
    established_non_big = frozenset(established) - established_big_ledger
    active_non_big = frozenset(active) - active_big_ledger
    bootstrap = frozenset(bootstrap_peers)
    return OutboundStateView(
        established_peers=established_non_big,
        active_big_ledger_peers=len(active_big_ledger),
        established_bootstrap_peers=established_non_big & bootstrap,
        active_bootstrap_peers=active_non_big & bootstrap,
    )


def outbound_connections_state[P](
    association_mode: AssociationMode,
    view: OutboundStateView[P],
    local_root_peers: Mapping[P, LocalRootConfig],
    consensus_mode: ConsensusMode,
    bootstrap_peers_flag: DontUseBootstrapPeers | UseBootstrapPeers,
    min_number_of_big_ledger_peers: int,
) -> OutboundConnectionsState:
    """Whether the node is in a trusted state (the HAA signal).

    Args:
        association_mode: from :func:`read_association_mode`.
        view: the governor's current sets (:func:`outbound_state_view`).
        local_root_peers: ``localRootPeers`` of the governor's state, as a map.
        consensus_mode: ``consensusMode`` of the Cardano ``ExtraState``.
        bootstrap_peers_flag: ``bootstrapPeersFlag`` of the ``ExtraState``.
        min_number_of_big_ledger_peers: ``minNumberOfBigLedgerPeers``,
            ``MinBigLedgerPeersForTrustedState`` (default 5).

    Haskell: ``outboundConnectionsState`` (CGT:59-118), case for case:

    * ``(LocalRootsOnly, _, _)``: trusted iff ``viewEstablishedPeers ⊆
      trustableLocalRootSet`` (CGT:85-92); the empty set is trusted.
    * ``(Unrestricted, UseBootstrapPeers {}, _)``: trusted iff the established
      peers are established bootstrap peers or trustable local roots **and** an
      active bootstrap peer exists (CGT:95-104). An empty bootstrap list still
      matches this row here, as ``UseBootstrapPeers {}`` matches any list.
    * ``(Unrestricted, DontUseBootstrapPeers, PraosMode)``: never (CGT:107-108).
    * ``(Unrestricted, DontUseBootstrapPeers, GenesisMode)``: trusted iff
      ``activeNumBigLedgerPeers >= minNumberOfBigLedgerPeers`` (CGT:111-116).
    """
    trusted = OutboundConnectionsState.TRUSTED_STATE_WITH_EXTERNAL_PEERS
    untrusted = OutboundConnectionsState.UNTRUSTED_STATE
    trustable_local_root_set = trustable_keys_set(local_root_peers)
    if association_mode is AssociationMode.LOCAL_ROOTS_ONLY:
        return trusted if view.established_peers <= trustable_local_root_set else untrusted
    if isinstance(bootstrap_peers_flag, UseBootstrapPeers):
        if (
            view.established_peers <= (view.established_bootstrap_peers | trustable_local_root_set)
            and view.active_bootstrap_peers
        ):
            return trusted
        return untrusted
    if consensus_mode is ConsensusMode.PRAOS_MODE:
        return untrusted
    if view.active_big_ledger_peers >= min_number_of_big_ledger_peers:
        return trusted
    return untrusted


def update_outbound_connections_state(
    tx: Transaction, var: TVar, new: OutboundConnectionsState
) -> None:
    """Write ``new`` to the kernel's variable only when it differs.

    Haskell: the node's ``updateOutboundConnectionsState`` (NODE:621-625),
    called from the governor's ``updateWithState`` (CGT:150-159) in the same
    transaction that computes the state. Writing only on change keeps the
    GSM's ``isHaaSatisfied`` waiters from waking for nothing.
    """
    if tx.read(var) != new:
        tx.write(var, new)
