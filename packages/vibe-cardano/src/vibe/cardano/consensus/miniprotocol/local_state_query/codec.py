"""The node's LocalStateQuery codec for the Cardano block: points, queries and results.

Haskell: the ``cStateQueryCodec`` field of
``Ouroboros.Consensus.Network.NodeToClient.defaultCodecs``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
Ouroboros/Consensus/Network/NodeToClient.hs:186-245, the field at :215-223)::

    cStateQueryCodec =
      codecLocalStateQuery
        networkVersion
        (encodePoint (encodeRawHash p))
        (decodePoint (decodeRawHash p))
        (queryEncodeNodeToClient ccfg queryVersion version . SomeSecond)
        ((\\(SomeSecond q) -> Some q) <$> queryDecodeNodeToClient ccfg queryVersion version)
        (encodeResult ccfg version)
        (decodeResult ccfg version)
    where queryVersion = nodeToClientVersionToQueryVersion networkVersion   -- :236

``version`` is the block's node-to-client version
(``CardanoNodeToClientVersion19`` for ``NodeToClientV_23``, the only version
11.2.4 offers, ouroboros-consensus-cardano Ouroboros/Consensus/Cardano/Node.hs:303-317, 346)
and ``networkVersion`` the negotiated one; the node builds both from the
handshake (``NTC.defaultCodecs codecConfig blockVersion networkVersion``,
Ouroboros/Consensus/Node.hs:713-717, 795-802).

The pieces, each ported elsewhere and only composed here:

* ``codecLocalStateQuery`` is ``Cardano.Network.Protocol.LocalStateQuery.Codec``'s,
  which ignores the network version and always uses ``LocalStateQuery_V2``
  (ouroboros-network cardano-diffusion/protocols/lib/Cardano/Network/Protocol/LocalStateQuery/Codec.hs:28-43;
  :func:`~vibe.cardano.network.node_to_client.local_state_query.codec.cardano_codec_local_state_query`);
* the points: Cardano's ``encodeRawHash``/``decodeRawHash`` of ``OneEraHash`` read a
  byte string of any length, so the point codec is
  :func:`~vibe.cardano.network.block.encode_point` and
  :func:`~vibe.cardano.network.block.read_point` with ``hash_size=None``;
* the queries: ``queryEncodeNodeToClient``/``queryDecodeNodeToClient``
  (Ledger/Query.hs:316-351, 408-499;
  :func:`~vibe.cardano.consensus.ledger.query.query_encode_node_to_client`,
  :func:`~vibe.cardano.consensus.ledger.query.query_decode_node_to_client`) at
  ``nodeToClientVersionToQueryVersion networkVersion`` (Ledger/Query/Version.hs:18-20);
* the results: ``encodeResult``/``decodeResult`` (Ledger/Query.hs;
  :func:`~vibe.cardano.consensus.ledger.query_result.encode_result`,
  :func:`~vibe.cardano.consensus.ledger.query_result.decode_result`).

The ``CodecConfig`` argument is not taken: the ported query and result codecs
above take none (as :mod:`vibe.cardano.consensus.miniprotocol.local_tx_monitor.codec`).
"""

from __future__ import annotations

from typing import Any

from vibe.cardano.consensus.hardfork.combinator.network_version import (
    HardForkNodeToClientVersion,
)
from vibe.cardano.consensus.ledger.query import (
    node_to_client_version_to_query_version,
    query_decode_node_to_client,
    query_encode_node_to_client,
)
from vibe.cardano.consensus.ledger.query_result import decode_result, encode_result
from vibe.cardano.network.block import encode_point, read_point
from vibe.cardano.network.node_to_client.local_state_query.codec import (
    LocalStateQueryCodec,
    cardano_codec_local_state_query,
)
from vibe.cardano.network.node_to_client.version import NodeToClientVersion

# Haskell: Ouroboros.Consensus.Network.NodeToClient (defaultCodecs)

__all__ = ["default_codec_local_state_query"]


def default_codec_local_state_query(
    version: HardForkNodeToClientVersion,
    network_version: NodeToClientVersion = NodeToClientVersion.NodeToClientV_23,
) -> LocalStateQueryCodec[Any, Any, Any]:
    """``cStateQueryCodec`` of ``defaultCodecs ccfg version networkVersion`` (NodeToClient.hs:215-223).

    ``version`` is the block's node-to-client version
    (:data:`~vibe.cardano.consensus.hardfork.cardano.node_to_client_versions.CARDANO_NODE_TO_CLIENT_VERSION_19`),
    ``network_version`` the negotiated one: it picks the query version
    (``queryVersion``, NodeToClient.hs:236) and is otherwise ignored by the
    Cardano wrapper.
    """
    qv = node_to_client_version_to_query_version(network_version)
    return cardano_codec_local_state_query(
        network_version,
        encode_point,
        lambda d: read_point(d, hash_size=None),
        lambda query: query_encode_node_to_client(query, qv, version),
        lambda d: query_decode_node_to_client(d, qv, version),
        lambda query, result: encode_result(query, result, version),
        lambda query, d: decode_result(d, query, version),
    )
