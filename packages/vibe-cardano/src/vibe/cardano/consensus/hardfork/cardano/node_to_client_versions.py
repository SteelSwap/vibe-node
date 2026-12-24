"""The Cardano block's node-to-client version table.

Haskell: ``CardanoNodeToClientVersion19`` and ``supportedNodeToClientVersions``
of ``SupportedNetworkProtocolVersion (CardanoBlock c)``
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:303-349).
11.2.4 offers one node-to-client version, ``NodeToClientV_23``, mapped to
``CardanoNodeToClientVersion19``: the hard fork combinator enabled at
``HardForkSpecificNodeToClientVersion3`` with every era enabled, Byron at
``ByronNodeToClientVersion1`` and Shelley through Dijkstra at
``ShelleyNodeToClientVersion15``.

Dijkstra (position 7) is enabled in Haskell's table; vibe's era codecs stop
on it with ``UnsupportedEra`` (upgrade track), the version table itself is
Haskell's.
"""

from __future__ import annotations

from vibe.cardano.consensus.byron.network_protocol_version import ByronNodeToClientVersion
from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX
from vibe.cardano.consensus.hardfork.combinator.network_version import (
    EraNodeToClientEnabled,
    HardForkNodeToClientEnabled,
    HardForkSpecificNodeToClientVersion,
)
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion
from vibe.cardano.network.node_to_client.version import NodeToClientVersion

__all__ = ["CARDANO_NODE_TO_CLIENT_VERSION_19", "supported_node_to_client_versions"]

CARDANO_NODE_TO_CLIENT_VERSION_19 = HardForkNodeToClientEnabled(
    HardForkSpecificNodeToClientVersion.HardForkSpecificNodeToClientVersion3,
    (
        EraNodeToClientEnabled(ByronNodeToClientVersion.ByronNodeToClientVersion1),
        *(
            EraNodeToClientEnabled(ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15)
            for _ in range(DIJKSTRA_ERA_INDEX)
        ),
    ),
)
"""Haskell: ``pattern CardanoNodeToClientVersion19`` (Cardano/Node.hs:303-316)."""


def supported_node_to_client_versions() -> dict[NodeToClientVersion, HardForkNodeToClientEnabled]:
    """Haskell: ``supportedNodeToClientVersions`` of ``CardanoBlock`` (Cardano/Node.hs:344-347):
    ``NodeToClientV_23`` to ``CardanoNodeToClientVersion19``.
    """
    return {NodeToClientVersion.NodeToClientV_23: CARDANO_NODE_TO_CLIENT_VERSION_19}
