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

The JSON instances are the aeson ``FromJSON`` instances 11.2.4 uses, cited as
``OrphanInstances.hs`` (ouroboros-network/orphan-instances/Ouroboros/Network/
OrphanInstances.hs) and ``CardanoOrphanInstances.hs`` (cardano-diffusion/
orphan-instances/Cardano/Network/OrphanInstances.hs), plus ``FromJSON
RelayAccessPoint`` (ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/
RelayAccessPoint.hs:66-87) and ``FromJSON PeerAdvertise`` (PeerAdvertise.hs:17-19).
The aeson behaviour they rely on (error paths and messages, ``.:?`` treating
``null`` as absent, ``<|>`` reporting its second parser's failure, a repeated
key keeping its first value) is :mod:`vibe.cardano.ledger.core._aeson`; the
``Read IP`` an address string goes through is
:mod:`vibe.cardano.ledger.core._iproute`. The decoders live in
:mod:`vibe.cardano.node.topology_json`, which this contract module imports
lazily.

Everything is checked against the 11.2.4 binary: its ``NetworkConfig`` startup
trace (``producerAddresses`` of what ``readTopologyFile`` returned) and its
refusal texts, for 89 topologies
(tests/conformance/vectors/node/topology/network_config.json,
``vibe.tools.oracle.topology_oracle``).

M7.2.10a implements :func:`read_topology_file`, :func:`producer_addresses` and
:func:`is_valid_trusted_peer_configuration`; M7.2.10b adds
:func:`read_topology_file_or_error`, which the node's entry point
(:mod:`vibe.cardano.node.__main__`) calls where ``runNode`` does and whose roots
and bootstrap peers it dials. Ledger peers, valencies and the snapshot path
are parsed and kept for the peer-selection governor, which vibe does not have
(gap "no peer-selection governor ... static peers only",
docs/specs/gaps/networking.md).
"""

from __future__ import annotations

import enum
import errno
import ipaddress
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from vibe.cardano.node.configuration import (
    ConsensusMode,
    DiffusionMode,
    NodeConfiguration,
    has_protocol_file,
)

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
    "NetworkConfigUpdateInfo",
    "NetworkConfigUpdateWarning",
    "NetworkTopology",
    "PeerAdvertise",
    "PeerTrustable",
    "Provenance",
    "PublicRootPeers",
    "RelayAccessAddress",
    "RelayAccessDomain",
    "RelayAccessSRVDomain",
    "RootConfig",
    "TopologyFileError",
    "UseBootstrapPeers",
    "UseLedgerPeers",
    "is_valid_trusted_peer_configuration",
    "producer_addresses",
    "read_topology_file",
    "read_topology_file_or_error",
    "relative_to_topology",
    "show_ip",
]

V = TypeVar("V")

# ---------------------------------------------------------------------------
# Access points and flags
# ---------------------------------------------------------------------------

type IP = ipaddress.IPv4Address | ipaddress.IPv6Address
"""iproute's ``Data.IP.IP`` (``IPv4 | IPv6``)."""


def _ip_order(ip: IP) -> int:
    """Iproute's ``Eq``/``Ord IP``: an ``IPv4`` is compared with an ``IPv6`` as its
    IPv4-mapped form (``ipv4ToIPv6``, ``::ffff:a.b.c.d``), so ``192.0.2.1`` equals
    ``::ffff:192.0.2.1``. Measured on 11.2.4 (the ``rich`` and ``equal-keys``
    goldens: one map entry for both, ordered between ``::192.0.2.9`` and
    ``2001:db8::1``).
    """
    if isinstance(ip, ipaddress.IPv4Address):
        return (0xFFFF << 32) | int(ip)
    return int(ip)


class _AccessPoint:
    """Haskell's derived ``Eq``/``Ord RelayAccessPoint`` (RelayAccessPoint.hs:40-44):
    constructors in declaration order (``RelayAccessDomain`` <
    ``RelayAccessSRVDomain`` < ``RelayAccessAddress``), then the fields; a domain
    is a ``ByteString`` (its UTF-8 bytes) and a ``PortNumber`` a ``Word16``.
    ``producer_addresses``' maps key on this order, as ``Data.Map`` does.
    """

    __slots__ = ()

    def _key(self) -> tuple[Any, ...]:
        raise NotImplementedError

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, _AccessPoint):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __lt__(self, other: _AccessPoint) -> bool:
        return self._key() < other._key()

    def __le__(self, other: _AccessPoint) -> bool:
        return self._key() <= other._key()

    def __gt__(self, other: _AccessPoint) -> bool:
        return self._key() > other._key()

    def __ge__(self, other: _AccessPoint) -> bool:
        return self._key() >= other._key()


@dataclass(frozen=True, slots=True, eq=False)
class RelayAccessDomain(_AccessPoint):
    """A DNS name and port (A/AAAA lookup). ``domain`` is fully qualified (ends in ``.``).

    Haskell: ``RelayAccessPoint`` (ouroboros-network api/lib/Ouroboros/Network/
    PeerSelection/RelayAccessPoint.hs:40-44).
    """

    domain: str
    port: int

    def _key(self) -> tuple[Any, ...]:
        return (0, self.domain.encode(), self.port)


@dataclass(frozen=True, slots=True, eq=False)
class RelayAccessSRVDomain(_AccessPoint):
    """An SRV name (CIP-155), fully qualified. RelayAccessPoint.hs:41-42."""

    domain: str

    def _key(self) -> tuple[Any, ...]:
        return (1, self.domain.encode())


@dataclass(frozen=True, slots=True, eq=False)
class RelayAccessAddress(_AccessPoint):
    """An IP address and port. RelayAccessPoint.hs:43."""

    ip: IP
    port: int

    def _key(self) -> tuple[Any, ...]:
        return (2, _ip_order(self.ip), self.port)


type RelayAccessPoint = RelayAccessDomain | RelayAccessSRVDomain | RelayAccessAddress


def show_ip(ip: IP) -> str:
    """Iproute's ``show :: IP``: ``showIPv4``, or ``showIPv6`` (RFC 5952, as glibc's
    ``inet_ntop``): ``::ffff:`` plus dotted quad for an IPv4-mapped address,
    ``::`` plus dotted quad for an IPv4-compatible one outside ``::/112``,
    otherwise lowercase hex groups with the first longest run of two or more
    zero groups as ``::``. ``ToJSON RelayAccessPoint`` (RelayAccessPoint.hs:118-122)
    and the invalid-address message use it.
    """
    if isinstance(ip, ipaddress.IPv4Address):
        return str(ip)
    n = int(ip)
    hi96, low32 = n >> 32, n & 0xFFFFFFFF
    if hi96 == 0xFFFF:
        return "::ffff:" + str(ipaddress.IPv4Address(low32))
    if hi96 == 0 and low32 >= 0x10000:
        return "::" + str(ipaddress.IPv4Address(low32))
    fields = [(n >> (16 * (7 - i))) & 0xFFFF for i in range(8)]
    best_start, best_len, i = 0, 0, 0
    while i < 8:
        if fields[i] == 0:
            j = i
            while j < 8 and fields[j] == 0:
                j += 1
            if j - i > best_len:
                best_start, best_len = i, j - i
            i = j
        else:
            i += 1

    def hexes(xs: list[int]) -> str:
        return ":".join(f"{x:x}" for x in xs)

    if best_len > 1:
        return hexes(fields[:best_start]) + "::" + hexes(fields[best_start + best_len :])
    return hexes(fields)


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


def _is_ledger_peers_enabled(u: DontUseLedgerPeers | UseLedgerPeers) -> bool:
    """Haskell: ``isLedgerPeersEnabled`` (LedgerPeers/Type.hs:396-398)."""
    return isinstance(u, UseLedgerPeers)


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


# ---------------------------------------------------------------------------
# readTopologyFile's traces
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NetworkConfigUpdateWarning:
    """Haskell: ``StartupTrace.NetworkConfigUpdateWarning Text``
    (cardano-node/src/Cardano/Node/Startup.hs:111); ``forMachine`` kind
    ``NetworkConfigUpdateWarning`` (Tracing/Tracers/Startup.hs:227-229).
    """

    message: str


@dataclass(frozen=True, slots=True)
class NetworkConfigUpdateInfo:
    """Haskell: ``StartupTrace.NetworkConfigUpdateInfo Text`` (Startup.hs:115);
    ``forMachine`` kind ``NetworkConfigUpdateInfo`` (Tracers/Startup.hs:230-232).
    """

    message: str


type TopologyTrace = NetworkConfigUpdateWarning | NetworkConfigUpdateInfo

# ---------------------------------------------------------------------------
# readTopologyFile
# ---------------------------------------------------------------------------


def _create_msg(msg: str) -> str:
    """``createMsg`` (TopologyP2P.hs:110-111)."""
    return "Cardano.Node.Configuration.Topology.readTopologyFile: " + msg


_HANDLER_JSON = (
    "Is your topology file formatted correctly? "
    "Expecting P2P Topology file format. "
    "The port and valency fields should be numerical. "
    "If you specified the correct topology file "
    "make sure that you correctly setup EnableP2P "
    "configuration flag. "
)
"""``handlerJSON``'s fixed text (TopologyP2P.hs:114-123); aeson's error follows."""

_HANDLER_BOOTSTRAP = (
    "You seem to have not configured any trustable peers. "
    "This is important in order for the node to make progress "
    "in bootstrap mode. Make sure you provide at least one bootstrap peer "
    "source. "
)
"""``handlerBootstrap`` (TopologyP2P.hs:132-138)."""

_GENESIS_INCOMPATIBLE = _create_msg(
    "Bootstrap peers (field 'bootstrapPeers') are not compatible "
    "with Genesis syncing mode, reverting to 'DontUseBootstrapPeers'. "
    "Big ledger peers will be leveraged for decentralized syncing - it "
    "is recommended to provide an up-to-date big ledger peer snapshot file "
    "(field 'peerSnapshotFile' in topology configuration) to facilitate "
    "this process."
)
"""``genesisIncompatible`` (TopologyP2P.hs:124-131)."""

# GHC's ``errnoToIOError`` (Foreign.C.Error) for the errors opening a file can
# give, as ``show IOErrorType`` prints them (GHC.IO.Exception).
_IO_ERROR_TYPE = {
    errno.ENOENT: "does not exist",
    errno.ENXIO: "does not exist",
    errno.EACCES: "permission denied",
    errno.EPERM: "permission denied",
    errno.EROFS: "permission denied",
    errno.ENOTDIR: "inappropriate type",
    errno.EISDIR: "inappropriate type",
    errno.ELOOP: "invalid argument",
    errno.ENAMETOOLONG: "invalid argument",
    errno.EMFILE: "resource exhausted",
    errno.ENFILE: "resource exhausted",
    errno.ENOMEM: "resource exhausted",
    errno.EBUSY: "resource busy",
    errno.EIO: "hardware fault",
}


def _show_io_exception(path: str, exc: OSError) -> str:
    """``displayException`` of the ``IOException`` ``BS.readFile`` throws:
    ``<path>: withBinaryFile: <IOErrorType> (<description>)``.

    The description is ``strerror``, except that GHC opens a directory and
    then refuses it itself with ``InappropriateType "is a directory"``
    (measured: ``inappropriate type (is a directory)``; ``does not exist (No such
    file or directory)`` for a missing file).
    """
    if isinstance(exc, IsADirectoryError):
        return f"{path}: withBinaryFile: inappropriate type (is a directory)"
    kind = _IO_ERROR_TYPE.get(exc.errno or 0, "failed")
    return f"{path}: withBinaryFile: {kind} ({exc.strerror})"


def _take_directory(p: str) -> str:
    """Filepath's POSIX ``takeDirectory = dropTrailingPathSeparator . dropFileName``:
    ``.`` for a bare file name, ``/`` for a file in the root.
    """
    i = p.rfind("/")
    d = p[: i + 1] if i >= 0 else "./"
    if d.endswith("/") and d.strip("/"):  # a trailing separator, not only the drive
        d = d.rstrip("/")
    return d


def _combine(x: str, y: str) -> str:
    """Filepath's POSIX ``</>``: ``y`` if absolute, else joined with one ``/``."""
    if y.startswith("/"):
        return y
    if not x:
        return y
    if not y:
        return x
    return x + y if x.endswith("/") else x + "/" + y


def relative_to_topology(topology_file: str, path: str) -> str:
    """``takeDirectory topologyFilePath </> path``: how ``readTopologyFile`` resolves
    ``peerSnapshotFile`` (``adjustFilePaths``, TopologyP2P.hs:47-49, :102-103).

    Measured: ``peer-snapshot.json`` beside ``topology.json`` given as a bare
    name is ``./peer-snapshot.json``; an absolute path is kept.
    """
    return _combine(_take_directory(topology_file), path)


def read_topology_file(
    nc: NodeConfiguration, tracer: Callable[[TopologyTrace], None] | None = None
) -> NetworkTopology | str:
    """Read ``nc.topology_file``; return the topology or Haskell's error text.

    In order, as Haskell does: read the file (an ``IOException`` is the
    ``createMsg`` of its text); decode it (``handlerJSON`` plus aeson's error);
    refuse a topology with ``bootstrapPeers: []`` and no trustable local root
    with an access point (``handlerBootstrap``); trace the block-producer and
    Genesis-mode advice; make ``peerSnapshotFile`` relative to the topology
    file; in Genesis mode, replace any bootstrap peers by
    ``DontUseBootstrapPeers`` with a warning. ``tracer`` gets the
    ``NetworkConfigUpdateWarning``/``Info`` traces.

    The returned text is the ``Left``; ``readTopologyFileOrError`` (TopologyP2P.hs:
    145-151) prefixes it with ``Cardano.Node.Configuration.TopologyP2P.readTopologyFile: ``.

    Haskell: ``readTopologyFile`` (TopologyP2P.hs:52-143).
    """
    # The decoders are an implementation module: a contract imports only contracts
    # at import time (tests/contracts/test_api_layering.py).
    from vibe.cardano.node.topology_json import either_decode

    path = nc.topology_file
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        return _create_msg(_show_io_exception(path, exc))
    topology = either_decode(data)
    if isinstance(topology, str):
        return topology
    if not is_valid_trusted_peer_configuration(topology):
        return _HANDLER_BOOTSTRAP

    def trace(t: TopologyTrace) -> None:
        if tracer is not None:
            tracer(t)

    ledger = _is_ledger_peers_enabled(topology.use_ledger_peers)
    snapshot = topology.peer_snapshot_path is not None
    producer = has_protocol_file(nc.protocol_files)
    praos = nc.consensus_mode is ConsensusMode.PRAOS_MODE
    genesis = nc.consensus_mode is ConsensusMode.GENESIS_MODE
    if producer and ledger:  # :66-69
        trace(NetworkConfigUpdateWarning(
            _create_msg("Use of ledger peers is not recommended for BP operation")
        ))  # fmt: skip
    if snapshot and not ledger and producer:  # :71-74
        trace(NetworkConfigUpdateInfo(_create_msg(
            "Ledger peers and peer snapshot, although specified in the topology file, "
            "are disabled in line with recommended BP operation"
        )))  # fmt: skip
    if praos and snapshot and not ledger:  # :76-87
        advice = (
            "remove peerSnapshotFile from the topology file."
            if producer
            else "enable the use of ledger peers or remove peerSnapshotFile from the topology file."
        )
        trace(NetworkConfigUpdateWarning(_create_msg(
            "Peer snapshot file specified but topology disables ledger peers - ignoring file. "
            "To turn off this message " + advice
        )))  # fmt: skip
    if genesis and not ledger and not producer:  # :90-93
        trace(NetworkConfigUpdateWarning(_create_msg(
            "It is recommended to use ledger peers and peer snapshot file for relay "
            "operations in Genesis mode"
        )))  # fmt: skip
    if genesis and not snapshot and ledger and not producer:  # :95-100
        trace(NetworkConfigUpdateWarning(_create_msg(
            "It is recommended to specify an up-to-date ledger peer snapshot file for relay "
            "operations in Genesis mode when the use of ledger peers is enabled."
        )))  # fmt: skip
    extra = topology.extra_config
    if genesis and isinstance(extra, UseBootstrapPeers):  # isGenesisCompatible, :104-108, :139-140
        trace(NetworkConfigUpdateWarning(_GENESIS_INCOMPATIBLE))
        extra = DontUseBootstrapPeers()
    snap = topology.peer_snapshot_path
    return NetworkTopology(
        local_root_peers_groups=topology.local_root_peers_groups,
        public_root_peers=topology.public_root_peers,
        use_ledger_peers=topology.use_ledger_peers,
        peer_snapshot_path=None if snap is None else relative_to_topology(path, snap),
        extra_config=extra,
    )


class TopologyFileError(Exception):
    """The ``ErrorCall`` that ``readTopologyFileOrError`` raises with Haskell's
    ``error`` (TopologyP2P.hs:145-150). GHC's top-level handler prints it after
    the program name and exits 1; vibe's entry point does the same
    (``vibe-node: <message>``). GHC's ``CallStack`` lines are not reproduced.
    """


_OR_ERROR_PREFIX = "Cardano.Node.Configuration.TopologyP2P.readTopologyFile: "
"""The prefix ``readTopologyFileOrError`` puts before the ``Left`` text (TopologyP2P.hs:148)."""


def read_topology_file_or_error(
    nc: NodeConfiguration, tracer: Callable[[TopologyTrace], None] | None = None
) -> NetworkTopology:
    """:func:`read_topology_file`, raising :class:`TopologyFileError` on a ``Left``.

    The message is ``Cardano.Node.Configuration.TopologyP2P.readTopologyFile: ``
    followed by the ``Left`` text, which itself starts with ``createMsg``'s
    ``...Topology.readTopologyFile: `` for an I/O error (measured: the
    ``file-missing`` golden has both prefixes).

    Haskell: ``readTopologyFileOrError`` (TopologyP2P.hs:145-150).
    """
    result = read_topology_file(nc, tracer)
    if isinstance(result, str):
        raise TopologyFileError(_OR_ERROR_PREFIX + result)
    return result


def is_valid_trusted_peer_configuration(topology: NetworkTopology) -> bool:
    """``False`` only for ``bootstrapPeers: []`` with no trustable local-root group
    that has an access point.

    Haskell: ``isValidTrustedPeerConfiguration`` (cardano-diffusion/lib/
    Cardano/Network/Diffusion/Topology.hs:19-40).
    """
    ubp = topology.extra_config
    if isinstance(ubp, DontUseBootstrapPeers) or ubp.peers:
        return True
    return any(
        g.extra_flags is PeerTrustable.IS_TRUSTABLE
        and bool(g.local_roots.root_config.root_access_points)
        for g in topology.local_root_peers_groups.groups
    )


def _map_from_list(
    pairs: Iterable[tuple[RelayAccessPoint, V]],
) -> dict[tuple[Any, ...], tuple[RelayAccessPoint, V]]:
    """``Map.fromList``: a later equal key replaces both the key and the value
    (``insert``; measured, the ``equal-keys`` golden).
    """
    out: dict[tuple[Any, ...], tuple[RelayAccessPoint, V]] = {}
    for k, v in pairs:
        out[k._key()] = (k, v)
    return out


def _ordered(m: dict[tuple[Any, ...], tuple[RelayAccessPoint, V]]) -> dict[RelayAccessPoint, V]:
    """The map in ``Data.Map`` (key) order."""
    return dict(m[k] for k in sorted(m))


def producer_addresses(
    topology: NetworkTopology,
) -> tuple[
    list[tuple[int, int, dict[RelayAccessPoint, LocalRootConfig]]],
    dict[RelayAccessPoint, PeerAdvertise],
]:
    """Local root groups (hot valency, warm valency, a :class:`LocalRootConfig`
    per access point) and public roots, each map in ``RelayAccessPoint`` order.

    A group's map is ``Map.fromList`` of its access points (an access point
    listed twice keeps its last spelling). The public roots are the
    ``foldMap`` of one ``Map.fromList`` per root: ``Map``'s ``Semigroup`` is the
    left-biased union, so an access point in two roots keeps its first root's
    key and ``advertise`` (measured, the ``rich`` and ``equal-keys`` goldens).

    Haskell: ``producerAddresses`` (Topology.hs:94-125).
    """
    local = []
    for g in topology.local_root_peers_groups.groups:
        rc = g.local_roots.root_config
        cfg = LocalRootConfig(
            peer_advertise=rc.root_advertise,
            diffusion_mode=g.root_diffusion_mode,
            local_provenance=g.local_roots.provenance,
            extra_local_root_flags=g.extra_flags,
        )
        m = _map_from_list((ap, cfg) for ap in rc.root_access_points)
        local.append((g.hot_valency, g.warm_valency, _ordered(m)))
    public: dict[tuple[Any, ...], tuple[RelayAccessPoint, PeerAdvertise]] = {}
    for prp in topology.public_root_peers:
        rc = prp.public_roots
        for k, kv in _map_from_list(
            (ap, rc.root_advertise) for ap in rc.root_access_points
        ).items():
            public.setdefault(k, kv)
    return local, _ordered(public)
