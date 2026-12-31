"""Node configuration: the resolved ``cardano-node run`` configuration.

Mirrors ``Cardano.Node.Configuration.POM`` (the ``NodeConfiguration`` record)
and the records it holds from ``Cardano.Node.Types``,
``Cardano.Node.Configuration.Socket``, ``Cardano.Node.Handlers.Shutdown``,
``Cardano.Node.Configuration.LedgerDB`` and
``Ouroboros.Consensus.Node.NodeDatabasePaths``. Paths below are relative to
vendor/cardano-node/cardano-node/src/Cardano/Node/ unless stated.

M7.2.9 implements :func:`make_node_configuration` (CLI flags as in
``Cardano.Node.Parsers``, ``config.json`` as in ``parseNodeConfigurationFP``
or, for the envelope format, as in ``CardanoConfigResolve``, defaults as in
``defaultPartialNodeConfiguration``, resolution as in
``makeNodeConfiguration``) in :mod:`vibe.cardano.node.parsers`,
:mod:`vibe.cardano.node.pom` and :mod:`vibe.cardano.node.cardano_config`.
There is no environment-variable configuration.

Genesis files appear here only as paths and expected hashes, as in Haskell:
reading them, checking their hashes and building the protocol parameters is
``Cardano.Node.Protocol.*`` (M7.3.7 and :mod:`vibe.cardano.node.protocol.shelley`).

Field names drop the Haskell record prefix (``ncSocketConfig`` ->
``socket_config``, ``npcByronGenesisFile`` -> ``genesis_file``). Durations are
seconds as ``float`` (``DiffTime``). Fields for capabilities the node does not
have (trace forwarding, Genesis mode, gRPC) keep the parsed ``config.json``
value uninterpreted.
"""

from __future__ import annotations

import enum
from collections.abc import Sequence
from dataclasses import dataclass

__haskell_api__ = "Cardano.Node.Configuration.POM"

__all__ = [
    "ABlock",
    "ASlot",
    "AcceptedConnectionsLimit",
    "ConsensusMode",
    "DiffusionMode",
    "KESAgentSocketPath",
    "KESKeyFilePath",
    "LedgerDbConfiguration",
    "MEMPOOL_TIMEOUTS_DEFAULT",
    "MultipleDbPaths",
    "NoShutdown",
    "NodeAlonzoProtocolConfiguration",
    "NodeByronProtocolConfiguration",
    "NodeCheckpointsConfiguration",
    "NodeConfiguration",
    "NodeConwayProtocolConfiguration",
    "NodeDijkstraProtocolConfiguration",
    "NodeHardForkProtocolConfiguration",
    "NodeProtocolConfigurationCardano",
    "NodeShelleyProtocolConfiguration",
    "OnePathForAllDbs",
    "ProtocolFilepaths",
    "RequiresNetworkMagic",
    "ResponderCoreAffinityPolicy",
    "ShutdownConfig",
    "SocketConfig",
    "V2InMemory",
    "V2LSM",
    "has_protocol_file",
    "immutable_db_path",
    "make_node_configuration",
    "non_immutable_db_path",
]

# Owned by the LedgerDB contract (m7.6.1, Ouroboros.Consensus.Storage.LedgerDB
# .Snapshots / .Args); opaque here until it merges. Until then the resolved
# values are a dict {interval, offset, rate_limit, delay_range,
# num_of_disk_snapshots} (interval "DefaultSnapshotInterval" or a slot count)
# and "DefaultQueryBatchSize" or a requested batch size.
type SnapshotPolicyArgs = object
type QueryBatchSize = object

MEMPOOL_TIMEOUTS_DEFAULT: tuple[float, float, float] = (1.0, 1.5, 5.0)
"""(soft, hard, capacity) in seconds when all three ``MempoolTimeout*`` keys
are unset. A partial set is a configuration error.

Haskell: ``makeNodeConfiguration`` (Configuration/POM.hs:939-947).
"""


# ---------------------------------------------------------------------------
# Small enumerations
# ---------------------------------------------------------------------------


class DiffusionMode(enum.Enum):
    """Haskell: ``Ouroboros.Network.DiffusionMode.DiffusionMode``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/
    DiffusionMode.hs:24-27); parsed as ``NodeDiffusionMode`` (Types.hs:148-166).
    """

    INITIATOR_ONLY_DIFFUSION_MODE = "InitiatorOnlyDiffusionMode"
    INITIATOR_AND_RESPONDER_DIFFUSION_MODE = "InitiatorAndResponderDiffusionMode"


class ConsensusMode(enum.Enum):
    """Haskell: ``Cardano.Network.ConsensusMode.ConsensusMode``
    (vendor/ouroboros-network/cardano-diffusion/api/lib/Cardano/Network/
    ConsensusMode.hs:15). The node refuses ``GENESIS_MODE`` at start-up until
    Genesis mode lands (M7.3.19, docs/development/genesis-mode.md); its
    configuration is parsed already (M7.3.19a).
    """

    GENESIS_MODE = "GenesisMode"
    PRAOS_MODE = "PraosMode"


class ResponderCoreAffinityPolicy(enum.Enum):
    """Haskell: ``ResponderCoreAffinityPolicy`` (Configuration/POM.hs:218)."""

    NO_RESPONDER_CORE_AFFINITY = "NoResponderCoreAffinity"
    RESPONDER_CORE_AFFINITY = "ResponderCoreAffinity"


class RequiresNetworkMagic(enum.Enum):
    """Haskell: ``Cardano.Crypto.ProtocolMagic.RequiresNetworkMagic``
    (cardano-ledger, byron/crypto).
    """

    REQUIRES_NO_MAGIC = "RequiresNoMagic"
    REQUIRES_MAGIC = "RequiresMagic"


# ---------------------------------------------------------------------------
# Sockets, files, database paths, shutdown
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SocketConfig:
    """Listening addresses and the local socket; ``None`` is an unset ``Last``.

    Haskell: ``SocketConfig`` (Configuration/Socket.hs:109-116).
    """

    node_ipv4_addr: str | None
    node_ipv6_addr: str | None
    node_port_number: int | None
    socket_path: str | None


@dataclass(frozen=True, slots=True)
class KESKeyFilePath:
    """KES signing key from a file (``--shelley-kes-key``). Types.hs:172-175."""

    path: str


@dataclass(frozen=True, slots=True)
class KESAgentSocketPath:
    """KES key from a KES agent socket. Types.hs:172-175."""

    path: str


type KESSource = KESKeyFilePath | KESAgentSocketPath
"""Haskell: ``KESSource`` (Types.hs:172-175)."""


@dataclass(frozen=True, slots=True)
class ProtocolFilepaths:
    """Block-producer credential files from the CLI.

    Haskell: ``ProtocolFilepaths`` (Types.hs:177-185). The Shelley fields map
    to ``--shelley-kes-key``, ``--shelley-vrf-key``,
    ``--shelley-operational-certificate`` and ``--bulk-credentials-file``.
    """

    byron_cert_file: str | None
    byron_key_file: str | None
    shelley_kes_source: KESSource | None
    shelley_vrf_file: str | None
    shelley_cert_file: str | None
    shelley_bulk_creds_file: str | None


def has_protocol_file(files: ProtocolFilepaths) -> bool:
    """Whether any credential file is given (a block producer).

    Haskell: ``hasProtocolFile`` (Types.hs:190-204).
    """
    return any(
        f is not None
        for f in (
            files.byron_cert_file,
            files.byron_key_file,
            files.shelley_kes_source,
            files.shelley_vrf_file,
            files.shelley_cert_file,
            files.shelley_bulk_creds_file,
        )
    )


@dataclass(frozen=True, slots=True)
class OnePathForAllDbs:
    """``--database-path``: every DB under one directory.

    Haskell: ``Ouroboros.Consensus.Node.NodeDatabasePaths``
    (vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
    ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:341-355).
    """

    path: str


@dataclass(frozen=True, slots=True)
class MultipleDbPaths:
    """Immutable and non-immutable DBs on separate volumes (parsed; NEW to act on).

    Haskell: ``NodeDatabasePaths.MultipleDbPaths`` (Node.hs:346-355).
    """

    immutable: str
    non_immutable: str


type NodeDatabasePaths = OnePathForAllDbs | MultipleDbPaths


def immutable_db_path(paths: NodeDatabasePaths) -> str:
    """Haskell: ``immutableDbPath`` (Node.hs:357-359)."""
    raise NotImplementedError("M7.2.8 implements immutable_db_path")


def non_immutable_db_path(paths: NodeDatabasePaths) -> str:
    """Haskell: ``nonImmutableDbPath`` (Node.hs:361-363)."""
    raise NotImplementedError("M7.2.8 implements non_immutable_db_path")


@dataclass(frozen=True, slots=True)
class ASlot:
    """Shut down once synced to this slot. Haskell: ``ShutdownOn`` (Handlers/Shutdown.hs:59-63)."""

    slot_no: int


@dataclass(frozen=True, slots=True)
class ABlock:
    """Shut down once synced to this block. Haskell: ``ShutdownOn`` (Handlers/Shutdown.hs:59-63)."""

    block_no: int


@dataclass(frozen=True, slots=True)
class NoShutdown:
    """Haskell: ``ShutdownOn.NoShutdown`` (Handlers/Shutdown.hs:62)."""


type ShutdownOn = ASlot | ABlock | NoShutdown


@dataclass(frozen=True, slots=True)
class ShutdownConfig:
    """Haskell: ``ShutdownConfig`` (Handlers/Shutdown.hs:116-121): the
    ``--shutdown-ipc`` file descriptor and the sync limit.
    """

    ipc: int | None
    on_sync_limit: ShutdownOn | None


# ---------------------------------------------------------------------------
# LedgerDB configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class V2InMemory:
    """Haskell: ``LedgerDbSelectorFlag.V2InMemory`` (Configuration/LedgerDB.hs:39-50)."""


@dataclass(frozen=True, slots=True)
class V2LSM:
    """The LSM backend (parsed; NEW to act on). Configuration/LedgerDB.hs:41-48."""

    database_path: str | None
    standalone_snapshot_path: str | None


type LedgerDbSelectorFlag = V2InMemory | V2LSM


@dataclass(frozen=True, slots=True)
class LedgerDbConfiguration:
    """Haskell: ``LedgerDbConfiguration`` (Configuration/LedgerDB.hs:61-67),
    whose four fields are positional.
    """

    snapshot_policy_args: SnapshotPolicyArgs
    query_batch_size: QueryBatchSize
    selector_flag: LedgerDbSelectorFlag
    deprecated_options: tuple[str, ...]


# ---------------------------------------------------------------------------
# Protocol configuration (genesis files and hard-fork settings)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodeByronProtocolConfiguration:
    """Haskell: ``NodeByronProtocolConfiguration`` (Types.hs:254-272)."""

    genesis_file: str
    genesis_file_hash: bytes | None
    req_network_magic: RequiresNetworkMagic
    pbft_signature_thresh: float | None
    supported_protocol_version_major: int
    supported_protocol_version_minor: int
    supported_protocol_version_alt: int


@dataclass(frozen=True, slots=True)
class NodeShelleyProtocolConfiguration:
    """Haskell: ``NodeShelleyProtocolConfiguration`` (Types.hs:223-228)."""

    genesis_file: str
    genesis_file_hash: bytes | None


@dataclass(frozen=True, slots=True)
class NodeAlonzoProtocolConfiguration:
    """Haskell: ``NodeAlonzoProtocolConfiguration`` (Types.hs:230-235)."""

    genesis_file: str
    genesis_file_hash: bytes | None


@dataclass(frozen=True, slots=True)
class NodeConwayProtocolConfiguration:
    """Haskell: ``NodeConwayProtocolConfiguration`` (Types.hs:237-245)."""

    genesis_file: str
    genesis_file_hash: bytes | None


@dataclass(frozen=True, slots=True)
class NodeDijkstraProtocolConfiguration:
    """Haskell: ``NodeDijkstraProtocolConfiguration`` (Types.hs:247-252)."""

    genesis_file: str
    genesis_file_hash: bytes | None


@dataclass(frozen=True, slots=True)
class NodeHardForkProtocolConfiguration:
    """Hard-fork settings: ``ExperimentalHardForksEnabled`` and the
    ``Test<Era>HardForkAt{Epoch,Version}`` overrides.

    Haskell: ``NodeHardForkProtocolConfiguration`` (Types.hs:276-380).
    """

    experimental_hard_forks_enabled: bool
    test_shelley_hard_fork_at_epoch: int | None
    test_shelley_hard_fork_at_version: int | None
    test_allegra_hard_fork_at_epoch: int | None
    test_allegra_hard_fork_at_version: int | None
    test_mary_hard_fork_at_epoch: int | None
    test_mary_hard_fork_at_version: int | None
    test_alonzo_hard_fork_at_epoch: int | None
    test_alonzo_hard_fork_at_version: int | None
    test_babbage_hard_fork_at_epoch: int | None
    test_babbage_hard_fork_at_version: int | None
    test_conway_hard_fork_at_epoch: int | None
    test_conway_hard_fork_at_version: int | None
    test_dijkstra_hard_fork_at_epoch: int | None
    test_dijkstra_hard_fork_at_version: int | None


@dataclass(frozen=True, slots=True)
class NodeCheckpointsConfiguration:
    """Haskell: ``NodeCheckpointsConfiguration`` (Types.hs:383-388)."""

    checkpoints_file: str | None
    checkpoints_file_hash: bytes | None


@dataclass(frozen=True, slots=True)
class NodeProtocolConfigurationCardano:
    """The Cardano protocol configuration, one entry per era plus hard-fork and
    checkpoint settings. Dijkstra is ``None`` unless configured.

    Haskell: ``NodeProtocolConfiguration.NodeProtocolConfigurationCardano``
    (Types.hs:212-221), whose fields are positional.
    """

    byron: NodeByronProtocolConfiguration
    shelley: NodeShelleyProtocolConfiguration
    alonzo: NodeAlonzoProtocolConfiguration
    conway: NodeConwayProtocolConfiguration
    dijkstra: NodeDijkstraProtocolConfiguration | None
    hard_fork: NodeHardForkProtocolConfiguration
    checkpoints: NodeCheckpointsConfiguration


# ---------------------------------------------------------------------------
# NodeConfiguration
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AcceptedConnectionsLimit:
    """Haskell: ``Ouroboros.Network.Server.RateLimiting.AcceptedConnectionsLimit``
    (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/
    Network/Server/RateLimiting.hs:26-42).
    """

    hard_limit: int
    soft_limit: int
    delay: float


@dataclass(frozen=True, slots=True)
class NodeConfiguration:
    """The resolved node configuration, one field per Haskell field, in order.

    Haskell: ``NodeConfiguration`` (Configuration/POM.hs:87-210).

    ``chain_sync_idle_timeout`` is ``TimeoutOverride`` (``None`` =
    ``NoTimeoutOverride``); ``maybe_mempool_capacity_override`` is the byte
    override or ``None``; ``peer_sharing`` is ``PeerSharingEnabled``;
    ``tx_submission_logic_version`` is the constructor name;
    ``tx_submission_init_delay`` is seconds or ``None``
    (``NoTxSubmissionInitDelay``). The three mempool timeouts are always set:
    :data:`MEMPOOL_TIMEOUTS_DEFAULT` when ``config.json`` sets none of them.
    ``genesis_config`` is ``ncGenesisConfig``, a
    ``vibe.cardano.node.genesis_config.GenesisConfig``: ``mkGenesisConfig`` of the
    ``LowLevelGenesisOptions`` flags in Genesis mode, of ``Nothing`` (every
    component off) in Praos mode (POM.hs:957-963). It is typed ``object`` because
    this contract module imports no implementation module.
    """

    socket_config: SocketConfig
    config_file: str
    topology_file: str
    database_file: NodeDatabasePaths
    protocol_files: ProtocolFilepaths
    validate_db: bool
    shutdown_config: ShutdownConfig
    start_as_non_producing_node: bool
    protocol_config: NodeProtocolConfigurationCardano
    diffusion_mode: DiffusionMode
    experimental_protocols_enabled: bool
    max_concurrency_bulk_sync: int | None
    max_concurrency_deadline: int | None
    trace_forward_socket: object | None
    maybe_mempool_capacity_override: int | None
    ledger_db_config: LedgerDbConfiguration
    protocol_idle_timeout: float
    time_wait_timeout: float
    egress_poll_interval: float
    chain_sync_idle_timeout: float | None
    mempool_timeout_soft: float
    mempool_timeout_hard: float
    mempool_timeout_capacity: float
    accepted_connections_limit: AcceptedConnectionsLimit
    deadline_target_of_root_peers: int
    deadline_target_of_known_peers: int
    deadline_target_of_established_peers: int
    deadline_target_of_active_peers: int
    deadline_target_of_known_big_ledger_peers: int
    deadline_target_of_established_big_ledger_peers: int
    deadline_target_of_active_big_ledger_peers: int
    sync_target_of_root_peers: int
    sync_target_of_known_peers: int
    sync_target_of_established_peers: int
    sync_target_of_active_peers: int
    sync_target_of_known_big_ledger_peers: int
    sync_target_of_established_big_ledger_peers: int
    sync_target_of_active_big_ledger_peers: int
    consensus_mode: ConsensusMode
    min_big_ledger_peers_for_trusted_state: int
    peer_sharing: bool
    genesis_config: object
    responder_core_affinity_policy: ResponderCoreAffinityPolicy
    rpc_config: object
    tx_submission_logic_version: str
    tx_submission_init_delay: float | None


def make_node_configuration(cli_args: Sequence[str]) -> NodeConfiguration:
    """Resolve the configuration exactly as ``cardano-node run`` does.

    Parse ``cli_args`` with the ``run`` flags (``Cardano.Node.Parsers``), read
    ``--config`` (``parseNodeConfigurationFP``, POM.hs:1064-1069, paths made
    relative to the config file), layer CLI over file over
    ``defaultPartialNodeConfiguration`` (POM.hs:764-846) and resolve with
    ``makeNodeConfiguration`` (POM.hs:854-1049). Raises ``ValueError`` with
    Haskell's message where ``makeNodeConfiguration`` returns ``Left``.

    ``cli_args`` is the command line after the program name (``run`` first; it
    may be left out). A ``config.json`` in the cardano-config envelope format
    (a top-level ``Configuration`` key, as the official 11.2.x files are) is
    resolved the way ``buildFromCardanoConfig`` does it
    (Configuration/CardanoConfigResolve.hs:113-222), which reads the genesis
    files and checks their hashes while parsing; a mismatch raises the
    genesis reader's ``GenesisHashMismatch``. Implementation:
    :func:`vibe.cardano.node.cardano_config.build_node_configuration`.
    """
    from vibe.cardano.node.cardano_config import build_node_configuration

    return build_node_configuration(cli_args)
