"""The node-to-node versions the node offers, as the consensus layer builds them.

Haskell builds the table in three steps (ouroboros-consensus 88ae3dbc, paths
under ``vendor/ouroboros-consensus/``):

1. ``supportedNodeToNodeVersions`` for ``CardanoBlock`` maps
   ``NodeToNodeV_14``, ``_15`` and ``_16`` to ``CardanoNodeToNodeVersion2``
   (``ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:322-327``).
   Every version runs the same block codec, so vibe keeps only the version
   numbers.
2. ``limitToLatestReleasedVersion fst`` cuts the table to
   ``latestReleasedNodeVersion = NodeToNodeV_15`` (Cardano/Node.hs:349)
   unless ``srnEnableInDevelopmentVersions`` is set
   (``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:1130-1133, 1189-1199``).
   So an 11.2.4 node offers V14 and V15.
3. ``daApplicationInitiatorMode`` and ``daApplicationInitiatorResponderMode``
   are ``combineVersions [simpleSingletonVersions version (llrnVersionDataNTN
   version) app | ...]`` (Consensus/Node.hs:770-795), with ``llrnVersionDataNTN
   version = stdVersionDataNTN networkMagic dcMode rnPeerSharing
   (getLocalPerasSupport rnFeatureFlags version)`` (:1124-1129, 1045-1058):
   ``query = False`` always.

The connection manager then sets the diffusion mode of an outbound
connection with ``updateVersionData`` (``daUpdateVersionData = \\versionData
diffusionMode -> versionData { diffusionMode }``,
vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion.hs:120;
``ConnectionManager/Core.hs:1533``); the inbound side runs the table as it
is (``forkConnectionHandler id``, Core.hs:871).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from vibe.cardano.network.handshake.api import (
    Versions,
    combine_versions,
    simple_singleton_versions,
)
from vibe.cardano.network.handshake.node_to_node_version import (
    DiffusionMode,
    NodeToNodeVersion,
    NodeToNodeVersionData,
    PeerSharing,
    PerasSupport,
    get_local_peras_support,
)

__all__ = [
    "LATEST_RELEASED_NODE_TO_NODE_VERSION",
    "SUPPORTED_NODE_TO_NODE_VERSIONS",
    "limit_to_latest_released_version",
    "node_to_node_versions",
    "std_version_data_ntn",
]


SUPPORTED_NODE_TO_NODE_VERSIONS: tuple[NodeToNodeVersion, ...] = (
    NodeToNodeVersion.NodeToNodeV_14,
    NodeToNodeVersion.NodeToNodeV_15,
    NodeToNodeVersion.NodeToNodeV_16,
)
"""The keys of ``supportedNodeToNodeVersions`` for ``CardanoBlock`` (Cardano/Node.hs:322-327)."""

LATEST_RELEASED_NODE_TO_NODE_VERSION: NodeToNodeVersion = NodeToNodeVersion.NodeToNodeV_15
"""``fst (latestReleasedNodeVersion _prx) = Just NodeToNodeV_15`` (Cardano/Node.hs:349)."""


def limit_to_latest_released_version(
    versions: Iterable[NodeToNodeVersion], *, enable_in_development_versions: bool = False
) -> tuple[NodeToNodeVersion, ...]:
    """Drop versions above the latest released one unless in-development versions are on.

    Haskell: ``limitToLatestReleasedVersion fst``, ``Map.takeWhileAntitone (<= version)``
    (Consensus/Node.hs:1189-1199).
    """
    ordered = tuple(sorted(versions))
    if enable_in_development_versions:
        return ordered
    return tuple(v for v in ordered if v <= LATEST_RELEASED_NODE_TO_NODE_VERSION)


def std_version_data_ntn(
    network_magic: int,
    diffusion_mode: DiffusionMode,
    peer_sharing: PeerSharing,
    peras_support: PerasSupport,
) -> NodeToNodeVersionData:
    """The node's own N2N version data, with ``query = False``.

    Haskell: ``stdVersionDataNTN`` (Consensus/Node.hs:1045-1058).
    """
    return NodeToNodeVersionData(
        network_magic=network_magic,
        diffusion_mode=diffusion_mode,
        peer_sharing=peer_sharing,
        query=False,
        peras_support=peras_support,
    )


def node_to_node_versions[R](
    network_magic: int,
    application: Callable[[NodeToNodeVersion, NodeToNodeVersionData], R],
    *,
    diffusion_mode: DiffusionMode = DiffusionMode.InitiatorAndResponderDiffusionMode,
    peer_sharing: PeerSharing = PeerSharing.ENABLED,
    peras_flag: bool = False,
    enable_in_development_versions: bool = False,
) -> Versions[NodeToNodeVersion, NodeToNodeVersionData, R]:
    """The node's N2N version table.

    ``application(version, agreed_data)`` is what runs once a version is
    agreed (``NTN.initiatorAndResponder ... version versionData``).
    ``diffusion_mode`` is ``dcMode`` for the inbound table, or the
    connection's mode set by ``updateVersionData`` for an outbound one;
    ``peer_sharing`` is ``rnPeerSharing`` (the node's ``PeerSharing``
    setting); ``peras_flag`` is ``PerasFlag`` in ``rnFeatureFlags``.

    Haskell: ``daApplicationInitiatorResponderMode`` (Consensus/Node.hs:785-795)
    over ``llrnNodeToNodeVersions`` and ``llrnVersionDataNTN`` (:1124-1133).
    """
    versions = limit_to_latest_released_version(
        SUPPORTED_NODE_TO_NODE_VERSIONS,
        enable_in_development_versions=enable_in_development_versions,
    )
    return combine_versions(
        [
            simple_singleton_versions(
                version,
                std_version_data_ntn(
                    network_magic,
                    diffusion_mode,
                    peer_sharing,
                    get_local_peras_support(peras_flag, version),
                ),
                lambda agreed, v=version: application(v, agreed),
            )
            for version in versions
        ]
    )
