"""LocalTxSubmission glue (``Ouroboros.Consensus.MiniProtocol.LocalTxSubmission``).

``server``: consensus's ``localTxSubmissionServer`` over the mempool.
``codec``: the codec the node runs it with (``cTxSubmissionCodec`` of
``Ouroboros.Consensus.Network.NodeToClient.defaultCodecs``). The node runs
them on N2C mini-protocol 6 (m7.8.10b,
``vibe.cardano.node.inbound_server.run_local_tx_submission_server``).
"""
