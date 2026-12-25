"""LocalTxSubmission glue (``Ouroboros.Consensus.MiniProtocol.LocalTxSubmission``).

``server``: consensus's ``localTxSubmissionServer`` over the mempool.
``codec``: the codec the node runs it with (``cTxSubmissionCodec`` of
``Ouroboros.Consensus.Network.NodeToClient.defaultCodecs``). Library only
until m7.8.10b wires it into the N2C responder.
"""
