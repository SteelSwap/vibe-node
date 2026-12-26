"""Local chain-sync (N2C mini-protocol 5): the node-to-client instance of the chain-sync server.

Haskell: the N2C parts of ``Ouroboros.Consensus.MiniProtocol.ChainSync.Server``
(``chainSyncBlockServerFollower``) and ``Ouroboros.Consensus.Network.NodeToClient``
(``cChainSyncCodec`` of ``defaultCodecs``, ``aChainSyncServer`` of ``mkApps``).
The protocol type, the generic server over a follower and the state-directed
codec are the node-to-node ones (m7.7.7); N2C reuses them with full blocks as
the payload. The whole N2C responder (``aChainSyncServer``) is
``server.run_local_chain_sync_server`` (m7.8.14b). This ``__init__``
re-exports nothing.
"""
