"""The node-to-client versions the node offers, and the block version each one runs.

Haskell builds the local responder's version table in two steps:

1. ``supportedNodeToClientVersions`` maps each ``NodeToClientVersion`` to the
   ``BlockNodeToClientVersion`` of the block type. For ``CardanoBlock`` at the
   11.2.4 pins that is one row, ``NodeToClientV_23 ->
   CardanoNodeToClientVersion19``
   (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:327-349),
   cut to ``latestReleasedNodeVersion`` unless in-development versions are
   enabled (``limitToLatestReleasedVersion``,
   vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:1134-1137,1188-1199).
2. ``daLocalResponderApplication = combineVersions [simpleSingletonVersions
   version llrnVersionDataNTC app | (version, blockVersion) <- Map.toList
   llrnNodeToClientVersions]`` with ``llrnVersionDataNTC = stdVersionDataNTC
   networkMagic``, i.e. ``query = False`` (Node.hs:795-802, 1060-1065).
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping

from vibe.cardano.network.handshake.api import (
    Versions,
    combine_versions,
    simple_singleton_versions,
)
from vibe.cardano.network.node_to_client.version import (
    NodeToClientVersion,
    NodeToClientVersionData,
)

__all__ = [
    "CARDANO_NODE_TO_CLIENT_VERSION_19_ERAS",
    "LATEST_RELEASED_NODE_TO_CLIENT_VERSION",
    "CardanoNodeToClientVersion",
    "limit_to_latest_released_version",
    "local_responder_versions",
    "std_version_data_ntc",
    "supported_node_to_client_versions",
]


class CardanoNodeToClientVersion(enum.IntEnum):
    """The ``BlockNodeToClientVersion (CardanoBlock c)`` patterns 11.2.4 still uses.

    Haskell: ``pattern CardanoNodeToClientVersion19``
    (.../Ouroboros/Consensus/Cardano/Node.hs:303-316), which is
    ``HardForkNodeToClientEnabled HardForkSpecificNodeToClientVersion3`` with
    the per-era versions in :data:`CARDANO_NODE_TO_CLIENT_VERSION_19_ERAS`.
    """

    CardanoNodeToClientVersion19 = 19


CARDANO_NODE_TO_CLIENT_VERSION_19_ERAS: tuple[tuple[str, str], ...] = (
    ("Byron", "ByronNodeToClientVersion1"),
    ("Shelley", "ShelleyNodeToClientVersion15"),
    ("Allegra", "ShelleyNodeToClientVersion15"),
    ("Mary", "ShelleyNodeToClientVersion15"),
    ("Alonzo", "ShelleyNodeToClientVersion15"),
    ("Babbage", "ShelleyNodeToClientVersion15"),
    ("Conway", "ShelleyNodeToClientVersion15"),
    ("Dijkstra", "ShelleyNodeToClientVersion15"),
)
"""``EraNodeToClientEnabled`` per era of ``CardanoNodeToClientVersion19``,
with ``HardForkSpecificNodeToClientVersion3`` (Node.hs:303-316)."""

LATEST_RELEASED_NODE_TO_CLIENT_VERSION: NodeToClientVersion = NodeToClientVersion.NodeToClientV_23
"""``snd (latestReleasedNodeVersion _prx) = Just NodeToClientV_23`` (Cardano/Node.hs:349)."""


def supported_node_to_client_versions() -> Mapping[
    NodeToClientVersion, CardanoNodeToClientVersion
]:
    """Haskell: ``supportedNodeToClientVersions`` for ``CardanoBlock``
    (.../Ouroboros/Consensus/Cardano/Node.hs:344-347).
    """
    return {
        NodeToClientVersion.NodeToClientV_23: CardanoNodeToClientVersion.CardanoNodeToClientVersion19
    }


def limit_to_latest_released_version[V](
    table: Mapping[NodeToClientVersion, V], *, enable_in_development_versions: bool = False
) -> dict[NodeToClientVersion, V]:
    """Drop versions above the latest released one unless in-development versions are on.

    Haskell: ``limitToLatestReleasedVersion snd``, ``Map.takeWhileAntitone (<= version)``
    (.../Ouroboros/Consensus/Node.hs:1188-1199).
    """
    if enable_in_development_versions:
        return dict(sorted(table.items()))
    return {v: b for v, b in sorted(table.items()) if v <= LATEST_RELEASED_NODE_TO_CLIENT_VERSION}


def std_version_data_ntc(network_magic: int) -> NodeToClientVersionData:
    """The node's own N2C version data: the network magic and ``query = False``.

    Haskell: ``stdVersionDataNTC`` (.../Ouroboros/Consensus/Node.hs:1060-1065).
    """
    return NodeToClientVersionData(network_magic=network_magic, query=False)


def local_responder_versions[R](
    network_magic: int,
    application: Callable[
        [NodeToClientVersion, CardanoNodeToClientVersion, NodeToClientVersionData], R
    ],
    *,
    enable_in_development_versions: bool = False,
) -> Versions[NodeToClientVersion, NodeToClientVersionData, R]:
    """The local (N2C) responder's version table.

    ``application(version, block_version, agreed_data)`` builds what runs once
    a version is agreed (``NTC.responder version versionData $ ntcApps
    blockVersion version``).

    Haskell: ``daLocalResponderApplication`` (.../Ouroboros/Consensus/Node.hs:795-802).
    """
    data = std_version_data_ntc(network_magic)
    table = limit_to_latest_released_version(
        supported_node_to_client_versions(),
        enable_in_development_versions=enable_in_development_versions,
    )
    return combine_versions(
        [
            simple_singleton_versions(
                version, data, lambda agreed, v=version, b=block: application(v, b, agreed)
            )
            for version, block in table.items()
        ]
    )
