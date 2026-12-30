"""The peer-selection governor, Haskell's PeerSelection/Governor modules (M7.7.5f, part).

Haskell, ouroboros-network f4bf3dd0,
vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/.
:mod:`.types` holds ``PublicPeerSelectionState`` and the policy constants;
:mod:`.governor` the loop, reduced to the known-peer set the peer-sharing
server answers from; :mod:`.outbound_state` the Cardano governor's
trusted-state rule (``outboundConnectionsState``, M7.7.17a). Peer selection
itself (targets, churn, promotions and demotions) is not ported: the interim
peer manager dials the topology peers.
"""
