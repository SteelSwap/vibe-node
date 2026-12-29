"""Whether the PeerSharing mini-protocol runs on a node-to-node connection.

All that is left of the pre-M7 node-to-node handshake module. The handshake
itself is the port in :mod:`vibe.cardano.network.handshake`
(:mod:`~vibe.cardano.network.handshake.node_to_node_version`,
:func:`~vibe.cardano.network.handshake.server.run_n2n_handshake_server`,
:func:`~vibe.cardano.network.handshake.client.run_n2n_handshake_client_on_bearer`),
run on the bearer before the mux exists (m7.7.4b). The M7.7.12c cutover
deleted this module's channel runners, its ``negotiate_version`` and its
typed-protocol wrappers, which only test peers still used (VNODE-460).
:func:`peer_sharing_enabled` stays: the node's listener and outbound connector
ask it which protocols to register once a version is agreed. It works on
either version-data type (the codec's and the port's).
"""

from __future__ import annotations

from .handshake.codec import NodeToNodeVersionData, PeerSharing

__all__ = ["peer_sharing_enabled"]


def peer_sharing_enabled(version_data: NodeToNodeVersionData) -> bool:
    """Whether the PeerSharing mini-protocol runs on this connection.

    Haskell builds the PeerSharing initiator and responder only when the
    agreed ``peerSharing`` is ``PeerSharingEnabled``
    (Ouroboros/Consensus/Network/NodeToNode.hs ``mkApps`` and
    cardano-diffusion ``nodeToNodeProtocols``,
    vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:250-333).
    Sending on protocol 10 when it was not agreed makes the remote mux fail
    with ``UnknownMiniProtocol 10`` and tear the connection down.
    """
    return version_data.peer_sharing == PeerSharing.ENABLED
