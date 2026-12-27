"""LocalTxMonitor glue (``Ouroboros.Consensus.MiniProtocol.LocalTxMonitor``).

``server``: consensus's ``localTxMonitorServer`` over the mempool.
``codec``: the codec the node runs it with (``cTxMonitorCodec`` of
``Ouroboros.Consensus.Network.NodeToClient.defaultCodecs``). The node's N2C
responder runs both as mini-protocol 9 (m7.8.11a,
``vibe.cardano.node.inbound_server``).
"""
