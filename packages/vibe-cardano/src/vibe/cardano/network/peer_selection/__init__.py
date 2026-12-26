"""Peer selection types: ``Ouroboros.Network.PeerSelection`` (m7.8.13a: the ledger peer codecs only).

Haskell: ouroboros-network f4bf3dd0,
vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/.
Only the CBOR of ``LedgerRelayAccessPoint`` (:mod:`.relay_access_point`) and
of ``LedgerPeerSnapshot`` (:mod:`.ledger_peers.type`) is ported here, for the
``GetLedgerPeerSnapshot`` LocalStateQuery result; ledger peer selection itself
is not.
"""
