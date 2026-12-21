"""Node topology: ``topology.json`` parsed into Haskell's ``NetworkTopology``.

Mirrors ``Cardano.Node.Configuration.TopologyP2P``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/TopologyP2P.hs)
and the records it parses into, from ouroboros-network:
``Ouroboros.Network.Diffusion.Topology`` (cited as ``Topology.hs``,
vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/Diffusion/
Topology.hs) specialised to Cardano as ``CardanoNetworkTopology =
NetworkTopology UseBootstrapPeers PeerTrustable``
(vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion/
Topology.hs:14-15).

M7.2.10 implements :func:`read_topology_file`. Local and public roots feed the
node's static outbound peers; ledger peers, bootstrap peers, valencies and the
peer-selection governor are parsed and stored but not acted on (NEW).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass

from vibe.cardano.node.configuration import DiffusionMode, NodeConfiguration

__haskell_api__ = "Cardano.Node.Configuration.TopologyP2P"

__all__ = [
    "After",
    "Always",
    "DontUseBootstrapPeers",
    "DontUseLedgerPeers",
    "LocalRootConfig",
    "LocalRootPeersGroup",
    "LocalRootPeersGroups",
    "LocalRoots",
    "NetworkTopology",
    "PeerAdvertise",
    "PeerTrustable",
    "Provenance",
    "PublicRootPeers",
    "RelayAccessAddress",
    "RelayAccessDomain",
    "RelayAccessSRVDomain",
    "RootConfig",
    "UseBootstrapPeers",
    "UseLedgerPeers",
    "is_valid_trusted_peer_configuration",
    "producer_addresses",
    "read_topology_file",
]

# ---------------------------------------------------------------------------
# Access points and flags
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class RelayAccessDomain:
    """A DNS name and port (A/AAAA lookup).

    Haskell: ``RelayAccessPoint`` (ouroboros-network api/lib/Ouroboros/Network/
    PeerSelection/RelayAccessPoint.hs:40-44).
    """

    domain: str
    port: int


@dataclass(frozen=True, slots=True, order=True)
class RelayAccessSRVDomain:
    """An SRV name (CIP-155). RelayAccessPoint.hs:41-42."""

    domain: str


@dataclass(frozen=True, slots=True, order=True)
class RelayAccessAddress:
    """An IP address and port. RelayAccessPoint.hs:43."""

    ip: str
    port: int


type RelayAccessPoint = RelayAccessDomain | RelayAccessSRVDomain | RelayAccessAddress


class PeerAdvertise(enum.Enum):
    """Whether a root may be shared through peer sharing (JSON ``advertise``).

    Haskell: ``PeerAdvertise`` (api/lib/Ouroboros/Network/PeerSelection/
    PeerAdvertise.hs:13-15).
    """

    DO_NOT_ADVERTISE_PEER = "DoNotAdvertisePeer"
    DO_ADVERTISE_PEER = "DoAdvertisePeer"


class PeerTrustable(enum.Enum):
    """JSON ``trustable``. Haskell: ``PeerTrustable`` (cardano-diffusion/api/lib/
    Cardano/Network/PeerSelection/PeerTrustable.hs:13-15).
    """

    IS_TRUSTABLE = "IsTrustable"
    IS_NOT_TRUSTABLE = "IsNotTrustable"


class Provenance(enum.Enum):
    """Haskell: ``Ouroboros.Network.ConnectionManager.Types.Provenance``
    (framework/lib/Ouroboros/Network/ConnectionManager/Types.hs:201-209).
    """

    INBOUND = "Inbound"
    OUTBOUND = "Outbound"


@dataclass(frozen=True, slots=True)
class Always:
    """Use ledger peers from the start. Haskell: ``AfterSlot.Always``
    (api/lib/Ouroboros/Network/PeerSelection/LedgerPeers/Type.hs:391-393).
    """


@dataclass(frozen=True, slots=True)
class After:
    """Use ledger peers after ``slot_no`` (JSON ``useLedgerAfterSlot``). Type.hs:391-393."""

    slot_no: int


type AfterSlot = Always | After


@dataclass(frozen=True, slots=True)
class DontUseLedgerPeers:
    """Haskell: ``UseLedgerPeers.DontUseLedgerPeers`` (LedgerPeers/Type.hs:385-387)."""


@dataclass(frozen=True, slots=True)
class UseLedgerPeers:
    """Haskell: ``UseLedgerPeers.UseLedgerPeers AfterSlot`` (LedgerPeers/Type.hs:385-387)."""

    after_slot: AfterSlot


@dataclass(frozen=True, slots=True)
class DontUseBootstrapPeers:
    """JSON ``bootstrapPeers: null``. Haskell: ``UseBootstrapPeers``
    (cardano-diffusion/api/lib/Cardano/Network/PeerSelection/Bootstrap.hs:20-22).
    """


@dataclass(frozen=True, slots=True)
class UseBootstrapPeers:
    """JSON ``bootstrapPeers: [...]``. Bootstrap.hs:20-22."""

    peers: tuple[RelayAccessPoint, ...]


# ---------------------------------------------------------------------------
# Roots and the topology
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RootConfig:
    """Access points sharing one ``advertise`` flag. Topology.hs:68-75."""

    root_access_points: tuple[RelayAccessPoint, ...]
    root_advertise: PeerAdvertise


@dataclass(frozen=True, slots=True)
class LocalRoots:
    """Haskell: ``LocalRoots`` (Topology.hs:60-63)."""

    root_config: RootConfig
    provenance: Provenance


@dataclass(frozen=True, slots=True)
class LocalRootPeersGroup:
    """One ``localRoots`` group. ``extra_flags`` is the Cardano ``PeerTrustable``.

    Haskell: ``LocalRootPeersGroup`` (Topology.hs:47-54); ``HotValency`` and
    ``WarmValency`` are ``Int`` newtypes.
    """

    local_roots: LocalRoots
    hot_valency: int
    warm_valency: int
    root_diffusion_mode: DiffusionMode
    extra_flags: PeerTrustable


@dataclass(frozen=True, slots=True)
class LocalRootPeersGroups:
    """Haskell: ``LocalRootPeersGroups`` (Topology.hs:37-39)."""

    groups: tuple[LocalRootPeersGroup, ...]


@dataclass(frozen=True, slots=True)
class PublicRootPeers:
    """Haskell: ``PublicRootPeers`` (Topology.hs:56-58)."""

    public_roots: RootConfig


@dataclass(frozen=True, slots=True)
class NetworkTopology:
    """The Cardano topology. ``extra_config`` is ``UseBootstrapPeers``.

    Haskell: ``NetworkTopology`` (Topology.hs:27-35), at the Cardano
    instance ``CardanoNetworkTopology``.
    """

    local_root_peers_groups: LocalRootPeersGroups
    public_root_peers: tuple[PublicRootPeers, ...]
    use_ledger_peers: DontUseLedgerPeers | UseLedgerPeers
    peer_snapshot_path: str | None
    extra_config: DontUseBootstrapPeers | UseBootstrapPeers


@dataclass(frozen=True, slots=True)
class LocalRootConfig:
    """How the governor treats one local root access point; ``producer_addresses``
    builds one per access point. ``extra_local_root_flags`` is the Cardano
    ``PeerTrustable``.

    Haskell: ``Ouroboros.Network.PeerSelection.State.LocalRootPeers.LocalRootConfig``
    (vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/
    PeerSelection/State/LocalRootPeers.hs:47-53).
    """

    peer_advertise: PeerAdvertise
    diffusion_mode: DiffusionMode
    local_provenance: Provenance
    extra_local_root_flags: PeerTrustable


def read_topology_file(nc: NodeConfiguration) -> NetworkTopology | str:
    """Read ``nc.topology_file``; return the topology or Haskell's error text.

    Rejects a topology with bootstrap peers configured as an empty list and no
    trustable local root (``isValidTrustedPeerConfiguration``), makes
    ``peerSnapshotFile`` relative to the topology file, and drops bootstrap
    peers in Genesis mode, as Haskell does.

    Haskell: ``readTopologyFile`` (TopologyP2P.hs:52-143).
    """
    raise NotImplementedError("M7.2.10 implements read_topology_file")


def is_valid_trusted_peer_configuration(topology: NetworkTopology) -> bool:
    """Haskell: ``isValidTrustedPeerConfiguration`` (cardano-diffusion/lib/
    Cardano/Network/Diffusion/Topology.hs:19-40).
    """
    raise NotImplementedError("M7.2.10 implements is_valid_trusted_peer_configuration")


def producer_addresses(
    topology: NetworkTopology,
) -> tuple[
    list[tuple[int, int, dict[RelayAccessPoint, LocalRootConfig]]],
    dict[RelayAccessPoint, PeerAdvertise],
]:
    """Local root groups (hot valency, warm valency, a :class:`LocalRootConfig`
    per access point) and public roots.

    Haskell: ``producerAddresses`` (Topology.hs:94-125).
    """
    raise NotImplementedError("M7.2.10 implements producer_addresses")
