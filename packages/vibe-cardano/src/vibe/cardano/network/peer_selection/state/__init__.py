"""Peer-selection state, Haskell's PeerSelection/State/ modules (M7.7.5f: ``KnownPeers``).

Haskell, ouroboros-network f4bf3dd0,
vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/.
Only ``KnownPeers`` (:mod:`.known_peers`) is ported: the known-peer set the
governor keeps, whose share-eligible subset the peer-sharing server answers
from. ``EstablishedPeers`` and ``LocalRootPeers`` are not.
"""
