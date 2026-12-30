"""``Ouroboros.Network.PeerSelection.Governor.Types``: the public state, the policy constants.

Haskell, ouroboros-network f4bf3dd0 (the 11.2.4 pin):

* ``GT`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/Types.hs
* ``POL`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/Diffusion/Policies.hs
* ``GEP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/EstablishedPeers.hs
* ``XRP`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/ExtraRootPeers.hs

``PublicPeerSelectionState`` (GT:833-837) is what the governor publishes for
the peer-sharing server: the set of addresses it may share. The governor
writes it at the top of each loop iteration with ``toPublicState`` (GT:856-862),
and cardano-node creates the variable empty (``makePublicPeerSelectionStateVar``,
GT:846-849), so a request before the governor's first iteration gets ``[]``.

``AssociationMode`` (GT:725-744) is the classification the Cardano governor's
trusted-state rule reads (M7.7.17a, :mod:`.outbound_state`).

The policy values are ``simplePeerSelectionPolicy``'s (POL:146-172), which
cardano-node uses unchanged for everything here; they are compile-time
constants, with no configuration key.
"""

from __future__ import annotations

import enum
from collections.abc import Mapping, Set
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.peer_selection.state import known_peers as kp
from vibe.cardano.node.topology import PeerAdvertise
from vibe.core.stm import TVar

__all__ = [
    "BASE_COLD_PEER_RETRY_DIFF_TIME",
    "INBOUND_PEERS_RETRY_DELAY",
    "MAX_COLD_PEER_RETRY_BACKOFF",
    "MAX_INBOUND_PEERS",
    "POLICY_CLEAR_FAIL_COUNT_DELAY",
    "POLICY_MAX_CONNECTION_RETRIES",
    "REPROMOTE_ERROR_DELAY",
    "AssociationMode",
    "PublicPeerSelectionState",
    "empty_public_peer_selection_state",
    "make_public_peer_selection_state_var",
    "to_advertise_peers_map",
    "to_public_state",
]

POLICY_MAX_CONNECTION_RETRIES: int = 5
"""``policyMaxConnectionRetries`` of ``simplePeerSelectionPolicy`` (POL:146-172)."""

POLICY_CLEAR_FAIL_COUNT_DELAY: float = 120.0
"""``policyClearFailCountDelay`` of ``simplePeerSelectionPolicy`` (POL:146-172), seconds:
how long a peer must have been hot before its fail count is cleared.
"""

INBOUND_PEERS_RETRY_DELAY: float = 60.0
"""``inboundPeersRetryDelay`` (POL:69-70), seconds between two inbound-peer inserts."""

MAX_INBOUND_PEERS: int = 10
"""``maxInboundPeers`` (POL:75-76), the most inbound peers one insert takes."""

REPROMOTE_ERROR_DELAY: float = 10.0
"""``repromoteErrorDelay`` (POL:82-83), seconds; the re-promote delay of a failed connection."""

BASE_COLD_PEER_RETRY_DIFF_TIME: int = 5
"""``baseColdPeerRetryDiffTime`` (GEP:463-464), seconds."""

MAX_COLD_PEER_RETRY_BACKOFF: int = 5
"""``maxColdPeerRetryBackoff`` (GEP:466-467): the backoff doubles at most five times."""


@dataclass(frozen=True, slots=True)
class PublicPeerSelectionState:
    """``PublicPeerSelectionState`` (GT:833-837): ``availableToShare`` only."""

    available_to_share: frozenset[Any] = frozenset()


def empty_public_peer_selection_state() -> PublicPeerSelectionState:
    """``emptyPublicPeerSelectionState`` (GT:839-844)."""
    return PublicPeerSelectionState()


def make_public_peer_selection_state_var() -> TVar:
    """``makePublicPeerSelectionStateVar`` (GT:846-849): a ``TVar`` holding the empty state."""
    return TVar(empty_public_peer_selection_state())


def to_public_state(known_peers: kp.KnownPeers) -> PublicPeerSelectionState:
    """``toPublicState`` (GT:856-862): ``getPeerSharingResponsePeers`` of the known peers.

    Haskell takes the whole ``PeerSelectionState`` and reads only its
    ``knownPeers``; this takes that field.
    """
    return PublicPeerSelectionState(kp.get_peer_sharing_response_peers(known_peers))


def to_advertise_peers_map(
    public_config_peers: Mapping[Any, PeerAdvertise], bootstrap_peers: Set[Any]
) -> dict[Any, PeerAdvertise]:
    """``toAdvertisePeersMap`` (XRP:184-188) of the ``ExtraPeers`` the two make.

    The public config roots with their configured flag, and every bootstrap
    peer with ``DoNotAdvertisePeer``. ``ExtraPeers`` keeps its map and set
    disjoint (``invariant``, XRP:133-134), with the bootstrap peers taking
    priority: ``fromMapAndSet`` (XRP:136-142) drops the bootstrap peers from
    the map, and so does ``ExtraPeers``' ``Semigroup`` instance (XRP:107-113).
    So an address that is both a public root and a bootstrap peer is only a
    bootstrap peer, with ``DoNotAdvertisePeer``, whatever its public flag
    (``toAdvertisePeersMap``'s left-biased ``<>`` never sees it in the map).
    """
    out: dict[Any, PeerAdvertise] = {
        p: a for p, a in public_config_peers.items() if p not in bootstrap_peers
    }
    out.update(dict.fromkeys(bootstrap_peers, PeerAdvertise.DO_NOT_ADVERTISE_PEER))
    return out


class AssociationMode(enum.Enum):
    """``AssociationMode`` (GT:725-744): can this node only ever reach its local roots?

    ``LOCAL_ROOTS_ONLY`` for a hidden relay or a block producer: no ledger peers,
    no peer sharing, and no (or an empty list of) bootstrap peers;
    ``UNRESTRICTED`` otherwise. Computed by ``readAssociationMode``
    (:func:`.outbound_state.read_association_mode`).
    """

    LOCAL_ROOTS_ONLY = "LocalRootsOnly"
    UNRESTRICTED = "Unrestricted"
