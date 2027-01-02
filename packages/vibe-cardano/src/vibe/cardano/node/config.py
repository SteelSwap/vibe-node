"""Node configuration -- network identity, key material, and peer topology.

Captures everything needed to bootstrap a full Cardano node: which network
to connect to, where to listen, what keys to sign with, and who to talk to.

Haskell references:
    - Ouroboros.Consensus.Node (NodeArgs)
    - Ouroboros.Consensus.Config (TopLevelConfig)
    - Cardano.Node.Configuration.TopologyP2P (readTopologyFileOrError's
      NetworkTopology, kept as ``NodeConfig.topology``)

Spec references:
    - Ouroboros network spec, Chapter 2 -- "Connection Manager"
    - Shelley formal spec, Section 3 -- protocol parameters
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from vibe.cardano.node.configuration import ConsensusMode

if TYPE_CHECKING:
    from vibe.cardano.crypto.kes import KesSecretKey
    from vibe.cardano.node.protocol.shelley import ShelleyLeaderCredentials
    from vibe.cardano.node.topology import NetworkTopology
    from vibe.cardano.protocol.praos.header import OCert


@dataclass(frozen=True, slots=True)
class PoolKeys:
    """The decoded block-producing credentials the forge loop signs with.

    Built from one :class:`~vibe.cardano.node.protocol.shelley.ShelleyLeaderCredentials`
    (read from ``--shelley-kes-key``, ``--shelley-vrf-key`` and
    ``--shelley-operational-certificate`` by ``read_leader_credentials``) with
    :meth:`from_leader_credentials`. There is no cold signing key: as in
    Haskell, the node only holds the cold *verification* key carried by the
    operational certificate, and never signs a certificate itself.

    Haskell ref: ``PraosCanBeLeader`` (vendor/ouroboros-consensus/
    ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/
    Consensus/Protocol/Praos/Common.hs) with ``PraosCredentialsUnsound``.

    Attributes:
        cold_vk: The pool's cold verification key (32 bytes).
        kes_sk: The KES signing key at the opcert's start period.
        ocert: The operational certificate.
        vrf_sk: The VRF signing key (64 bytes: seed then verification key).
        vrf_vk: The VRF verification key (32 bytes).
    """

    cold_vk: bytes
    kes_sk: KesSecretKey
    ocert: OCert
    vrf_sk: bytes
    vrf_vk: bytes

    @classmethod
    def from_leader_credentials(cls, credentials: ShelleyLeaderCredentials) -> PoolKeys:
        """Unpack a ``ShelleyLeaderCredentials`` whose source is ``PraosCredentialsUnsound``."""
        can_be_leader = credentials.can_be_leader
        source = can_be_leader.praos_can_be_leader_credentials_source
        vrf_sk = can_be_leader.praos_can_be_leader_sign_key_vrf
        return cls(
            cold_vk=bytes(can_be_leader.praos_can_be_leader_cold_ver_key),
            kes_sk=source.sign_key,
            ocert=source.ocert,
            vrf_sk=vrf_sk,
            vrf_vk=vrf_sk[32:],
        )


@dataclass(frozen=True, slots=True)
class PeerAddress:
    """Address of a peer node for outbound connections.

    Haskell ref: ``Ouroboros.Network.NodeToNode.Types.NodeToNodeAddress``
    """

    host: str
    port: int

    def __str__(self) -> str:
        return f"{self.host}:{self.port}"


@dataclass(frozen=True, slots=True)
class NodeConfig:
    """Full node configuration.

    Captures the network identity (magic), listening addresses, pool key
    material (if block-producing), genesis parameters, and initial peer
    topology.

    Haskell ref:
        ``Ouroboros.Consensus.Node.NodeArgs`` -- the top-level config
        passed to ``Ouroboros.Consensus.Node.run``.

    Attributes:
        network_magic: Network discriminator (764824073 for mainnet,
            1 for preprod, 2 for preview).
        security_param: The k parameter -- number of blocks for
            finality (2160 on mainnet).
        active_slot_coeff: The f parameter (0.05 on mainnet).
        system_start: UTC datetime of slot 0 (genesis).
        host: Bind address for the N2N TCP listener.
        port: Bind port for the N2N TCP listener.
        socket_path: Unix socket path for N2C clients (e.g. cardano-cli).
            None means no N2C listener.
        pool_keys: Pool operator keys. None means relay-only mode.
        peers: The outbound peers: the topology's local and public roots and
            bootstrap peers (``vibe.cardano.node.__main__.topology_peers``).
        db_path: The database directory (``--database-path``), laid out as a
            Haskell node's: ``immutable/``, ``volatile/``, ``ledger/``. A
            ``mithril-client cardano-db download`` directory is used in place.
        shelley_genesis_hash: blake2b-256 of the Shelley genesis file bytes,
            checked against ``ShelleyGenesisHash``; the initial Praos nonce
            (``genesisHashToPraosNonce``, Protocol/Shelley.hs:99-100).
        cardano_protocol_params: the ``CardanoProtocolParams`` the node was
            started with (``vibe.cardano.consensus.hardfork.cardano
            .protocol_params``); ``None`` only in tests that build a config by hand.
        protocol_info: the ``ProtocolInfo`` built from them at start-up
            (``protocolInfoCardano``, ``vibe.cardano.consensus.hardfork.cardano.node``):
            its ``pinfo_init_ledger`` is the genesis ``ExtLedgerState`` an
            empty database starts from. ``None`` in hand-built test configs.
        peer_sharing: the ``PeerSharing`` setting offered in every N2N
            handshake (``ncPeerSharing``; when config.json sets none it is
            enabled unless block-producer keys are configured, POM.hs).
        topology: the ``NetworkTopology`` ``readTopologyFileOrError`` returned
            (Run.hs:366-370), with the valencies, trustable flags, ledger-peer
            setting and snapshot path the peer-selection and diffusion
            modules read; ``None`` only in tests that build a config by hand.
        slots_per_kes_period: the Shelley genesis ``slotsPerKESPeriod``
            (``praosSlotsPerKESPeriod``).
        max_kes_evolutions: the Shelley genesis ``maxKESEvolutions``
            (``praosMaxKESEvo = SL.sgMaxKESEvolutions genesisShelley``,
            ouroboros-consensus-cardano Cardano/Node.hs:633): the HotKey's
            ``kesEndPeriod`` is the opcert's start period plus this.
        trace_config: the tracing settings the metrics use
            (:class:`vibe.cardano.node.trace_config.TraceConfig`); ``None``
            means none (no metrics endpoint).
        snapshot_policy_args: the LedgerDB's ``SnapshotPolicyArgs`` from the
            configuration file's ``LedgerDB`` section (``srnSnapshotPolicyArgs``
            of ``ncLedgerDbConfig``, Consensus/Node.hs:390); ``None`` keeps the
            LedgerDB's default (``defaultSnapshotPolicyArgs``).
        query_batch_size: the LedgerDB's ``QueryBatchSize`` from the same
            section (``srnQueryBatchSize``, Consensus/Node.hs:391, which
            cardano-node's ``handleSimpleNode`` sets from ``ncLedgerDbConfig``,
            Cardano/Node/Run.hs:322-596, at line 528; ``updateChainDbDefaults``,
            Consensus/Node.hs:1154-1164, applies it with ``updateQueryBatchSize``);
            ``None`` keeps the default (``DefaultQueryBatchSize``).
        ledger_db_backend: vibe-only, the LedgerDB V2 table backend:
            ``"in-memory"`` (the default; Haskell's ``V2InMemory``,
            ``selectorToArgs``, cardano-node Configuration/LedgerDB.hs:80-81)
            or ``"sqlite"`` (the sqlite ledger store under ``<db>/ledger/``,
            :class:`vibe.cardano.storage.ledger_db.v2.sqlite_handle.SqliteArgs`,
            vibe's stand-in for ``V2LSM``). No configuration file key sets it
            yet (``Backend: V2LSM`` is refused at start-up).
        target_number_of_known_peers: the peer-selection governor's
            ``targetNumberOfKnownPeers``: the configuration's
            ``DeadlineTargetNumberOfKnownPeers`` (150 for a relay, 100 for a
            block producer by default), the target Praos mode uses
            (``getPeerSelectionTargets``, cardano-diffusion
            Cardano/Network/PeerSelection/Churn.hs:104-107). The governor
            inserts inbound peers into its known peers only below it.
        mempool_capacity_override: ``srnMaybeMempoolCapacityOverride``
            (ouroboros-consensus-diffusion Consensus/Node.hs:385), the
            configuration file's ``MempoolCapacityBytesOverride``
            (``ncMaybeMempoolCapacityOverride``, cardano-node
            Configuration/POM.hs:128), which ``handleSimpleNode`` passes on:
            ``None`` keeps ``NoMempoolCapacityBytesOverride`` (two blocks'
            capacity), else a ``MempoolCapacityBytesOverride``
            (``modifyMempoolCapacityOverride``, Consensus/Node.hs:1182-1185).
        mempool_timeout_config: ``rnMempoolTimeoutConfig``, the configuration
            file's ``MempoolTimeoutSoft``/``Hard``/``Capacity`` (Run.hs:411-414,
            always ``Just``); ``None`` means POM's defaults (1, 1.5 and 5 s,
            ``MEMPOOL_TIMEOUT_DEFAULTS``).
        consensus_mode: ``ncConsensusMode``, which cardano-node gives the
            Cardano peer-selection governor (``Cardano.Diffusion.consensusMode``,
            cardano-node Run.hs:466) and which its trusted-state rule reads
            (M7.7.17b). The node refuses ``GenesisMode`` at start-up for now.
        min_big_ledger_peers_for_trusted_state: ``ncMinBigLedgerPeersForTrustedState``
            (Run.hs:477), the Genesis row's minimum of active big ledger
            peers; POM's default is ``defaultNumberOfBigLedgerPeers`` = 5
            (POM.hs:833; cardano-diffusion
            Cardano/Network/Diffusion/Configuration.hs:77-78).
    """

    network_magic: int
    security_param: int = 2160
    active_slot_coeff: float = 0.05
    system_start: datetime = datetime(2017, 9, 23, 21, 44, 51, tzinfo=UTC)
    host: str = "0.0.0.0"
    port: int = 3001
    socket_path: str | None = None
    pool_keys: PoolKeys | None = None
    peers: list[PeerAddress] = field(default_factory=list)
    db_path: Path = field(default_factory=lambda: Path("./db"))
    shelley_genesis_hash: bytes = b""
    protocol_params: dict[str, Any] | None = None
    slots_per_kes_period: int = 129600
    max_kes_evolutions: int = 62
    cardano_protocol_params: Any = None
    protocol_info: Any = None
    peer_sharing: bool = True
    topology: NetworkTopology | None = None
    trace_config: Any = None
    snapshot_policy_args: Any = None
    query_batch_size: Any = None
    ledger_db_backend: str = "in-memory"
    target_number_of_known_peers: int = 150
    mempool_capacity_override: Any = None
    mempool_timeout_config: Any = None
    consensus_mode: ConsensusMode = ConsensusMode.PRAOS_MODE
    min_big_ledger_peers_for_trusted_state: int = 5

    @property
    def is_block_producer(self) -> bool:
        """True if this node has pool keys and can forge blocks."""
        return self.pool_keys is not None
