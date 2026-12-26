"""vibe.cardano.network.handshake — the Handshake mini-protocol (protocol number 0).

Mirrors ``Ouroboros.Network.Protocol.Handshake`` (ouroboros-network
``framework/lib/Ouroboros/Network/Protocol/Handshake/``):

* :mod:`.api` — the contract: ``Versions``, ``RefuseReason``, the messages,
  ``Accept``/``Acceptable``/``Queryable`` and ``acceptOrRefuse``
  (``Handshake.{Type,Version,Client}``, ``Ouroboros.Network.CodecCBORTerm``).
* :mod:`.codec` — the current CBOR encoders/decoders (``Handshake.Codec``).
* :mod:`.server` and :mod:`.client` — ``handshakeServerPeer`` /
  ``handshakeClientPeer`` and ``runHandshakeServer`` / ``runHandshakeClient``
  on a bearer, before the mux (``Handshake.{Server,Client}``, ``Handshake``).
* :mod:`.node_to_node_version` and :mod:`.node_to_node_versions` — the N2N
  version codec and the node's V14/V15 table
  (``Cardano.Network.NodeToNode.Version``; ``supportedNodeToNodeVersions``).

This ``__init__`` re-exports nothing, so importing the contract never pulls in
an implementation (contract layering, plan §2.2). Import from the submodules.
"""
