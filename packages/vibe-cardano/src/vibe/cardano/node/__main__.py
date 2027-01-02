"""``python -m vibe.cardano.node run [flags]``: the node's one entry point.

The command line is ``cardano-node run``'s, flag for flag
(:mod:`vibe.cardano.node.parsers`); ``--config`` names a ``config.json`` in
either dialect cardano-node 11.2.4 reads, ``--topology`` a ``topology.json``.
Startup follows ``Cardano.Node.Run.runNode``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Run.hs): resolve the
configuration (``buildNodeConfiguration``), then instantiate the protocol from
the genesis files, the leader credentials and the checkpoints file
(``mkSomeConsensusProtocolCardano``, Protocol/Cardano.hs:63-153), then read
the topology (``readTopologyFileOrError``, Run.hs:366-370) and trace it
(:371-382). Any error there stops the node, with exit status 1, before it
opens the database or a socket. The outbound peers are the topology's roots
and bootstrap peers (:func:`topology_peers`).

A setting vibe-node cannot honour yet is refused here, loudly, rather than
silently ignored (:func:`check_supported`). Configuration is not read from
environment variables; the few variables still read belong to other modules
and are listed in docs/reference/cli-reference.md.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import stat
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from vibe.cardano.node.config import NodeConfig, PeerAddress, PoolKeys
from vibe.cardano.node.configuration import (
    V2LSM,
    ConsensusMode,
    DiffusionMode,
    MultipleDbPaths,
    NodeConfiguration,
    NoShutdown,
    has_protocol_file,
)
from vibe.cardano.node.topology import (
    Always,
    DontUseLedgerPeers,
    LocalRootConfig,
    NetworkConfigUpdateInfo,
    NetworkConfigUpdateWarning,
    NetworkTopology,
    PeerAdvertise,
    PeerTrustable,
    Provenance,
    RelayAccessAddress,
    RelayAccessDomain,
    RelayAccessSRVDomain,
    UseBootstrapPeers,
    UseLedgerPeers,
    producer_addresses,
    read_topology_file_or_error,
    show_ip,
)

__all__ = [
    "UnsupportedConfiguration",
    "VRFPrivateKeyFilePermissionError",
    "check_supported",
    "check_vrf_file_permissions",
    "main",
    "network_config_for_machine",
    "read_network_topology",
    "runtime_config",
    "topology_peers",
]

logger = logging.getLogger("vibe.cardano.node")


class UnsupportedConfiguration(Exception):  # noqa: N818 - a refusal, not a fault
    """A valid ``cardano-node`` setting that vibe-node cannot honour (yet)."""


def check_supported(nc: NodeConfiguration) -> None:
    """Refuse the settings vibe-node has no implementation for.

    Each is valid for cardano-node 11.2.4. Running as though it were absent
    would make the node behave differently from what the operator asked for,
    so the node stops instead. Gap entry: "Node configuration: Haskell settings
    vibe-node refuses at startup" (docs/specs/gap-analysis.md), which also lists
    the settings that are parsed but not yet acted on.
    """
    refusals: list[str] = []
    if nc.consensus_mode is ConsensusMode.GENESIS_MODE:
        refusals.append(
            "ConsensusMode is GenesisMode, which vibe-node does not implement (no Genesis "
            'State Machine, LoE, GDD or LoP). Set "ConsensusMode": "PraosMode" in the '
            "configuration file (in the envelope format: under Configuration.Consensus)."
        )
    if nc.protocol_config.hard_fork.experimental_hard_forks_enabled:
        refusals.append(
            "ExperimentalHardForksEnabled is true, but vibe-node has no Dijkstra era; "
            "set it to false."
        )
    if isinstance(nc.database_file, MultipleDbPaths):
        refusals.append(
            "separate immutable and volatile database paths are not supported; give one "
            "--database-path."
        )
    if isinstance(nc.ledger_db_config.selector_flag, V2LSM):
        refusals.append("the V2LSM LedgerDB backend is not supported; use V2InMemory.")
    if nc.validate_db:
        refusals.append("--validate-db is not supported.")
    if nc.diffusion_mode is DiffusionMode.INITIATOR_ONLY_DIFFUSION_MODE:
        refusals.append("DiffusionMode InitiatorOnly is not supported; use InitiatorAndResponder.")
    if nc.shutdown_config.ipc is not None:
        refusals.append("--shutdown-ipc is not supported.")
    if not isinstance(nc.shutdown_config.on_sync_limit, NoShutdown | None):
        refusals.append(
            "--shutdown-on-slot-synced / --shutdown-on-block-synced are not supported."
        )
    if nc.trace_forward_socket is not None:
        refusals.append("trace forwarding (--tracer-socket-*) is not supported.")
    rpc = nc.rpc_config if isinstance(nc.rpc_config, dict) else {}
    if rpc.get("enabled"):
        refusals.append("the gRPC server (--grpc-enable, EnableRpc, EnableGrpc) is not supported.")
    if refusals:
        raise UnsupportedConfiguration(
            "vibe-node cannot run this configuration:\n" + "\n".join(f"  - {r}" for r in refusals)
        )


class VRFPrivateKeyFilePermissionError(Exception):
    """Haskell: ``OtherPermissionsExist`` (Types.hs:544-567): the VRF signing
    key file is accessible to "other" users.
    """

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path

    def __str__(self) -> str:
        return (
            f'VRF private key file at: {self.path} has "other" file permissions. '
            'Please remove all "other" file permissions.'
        )


def check_vrf_file_permissions(path: str) -> None:
    """``checkVRFFilePermissions`` (Run.hs:880-901, the UNIX branch).

    Any "other" permission bit on the ``--shelley-vrf-key`` file refuses the
    start (:class:`VRFPrivateKeyFilePermissionError`); a "group" bit only
    prints a warning, on stdout as ``runNode``'s ``earlyTracer`` does
    (Run.hs:192). A missing file is the ``getFileStatus`` I/O error.
    """
    mode = os.stat(path).st_mode
    if mode & stat.S_IRWXO:
        raise VRFPrivateKeyFilePermissionError(path)
    if mode & stat.S_IRWXG:
        print(
            f'WARNING: VRF private key file at: {path} has "group" file permissions. '
            'Please remove all "group" file permissions.',
            flush=True,
        )


def _protocol_info(nc: NodeConfiguration, params: Any) -> Any:
    """``protocolInfoCardano shelleyGenesisFS params`` (Protocol/Cardano.hs:156; Run.hs:234)."""
    from vibe.cardano.consensus.hardfork.cardano.node import protocol_info_cardano
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs

    # ``MountPoint (takeDirectory genesisFile)``.
    genesis_dir = os.path.dirname(nc.protocol_config.shelley.genesis_file) or "."
    return protocol_info_cardano(io_has_fs(MountPoint(genesis_dir)), params)


# ---------------------------------------------------------------------------
# The topology: read, traced and turned into the peers vibe dials
# ---------------------------------------------------------------------------


def _rap_for_machine(rap: RelayAccessDomain | RelayAccessSRVDomain | RelayAccessAddress) -> Any:
    """``ToJSON RelayAccessPoint`` (ouroboros-network api/lib/Ouroboros/Network/
    PeerSelection/RelayAccessPoint.hs:108-122): ``show ip`` for an address.
    """
    if isinstance(rap, RelayAccessDomain):
        return {"address": rap.domain, "port": rap.port}
    if isinstance(rap, RelayAccessSRVDomain):
        return {"address": rap.domain}
    return {"address": show_ip(rap.ip), "port": rap.port}


def _local_root_config_for_machine(c: LocalRootConfig) -> dict[str, Any]:
    """``ToJSON (LocalRootConfig extraFlags)`` (ouroboros-network orphan-instances/
    Ouroboros/Network/OrphanInstances.hs:470-485) with the Cardano
    ``peerTrustable`` field (cardano-diffusion orphan-instances/Cardano/Network/
    OrphanInstances.hs:56-61); ``diffusionMode`` is ``show``.
    """
    return {
        "behindFirewall": c.local_provenance is Provenance.INBOUND,
        "diffusionMode": c.diffusion_mode.value,
        "peerAdvertise": c.peer_advertise is PeerAdvertise.DO_ADVERTISE_PEER,
        "peerTrustable": c.extra_local_root_flags is PeerTrustable.IS_TRUSTABLE,
    }


def network_config_for_machine(nt: NetworkTopology) -> dict[str, Any]:
    """The ``NetworkConfig`` startup trace runNode emits after reading the
    topology (Run.hs:371-376), as ``forMachine`` renders it
    (cardano-node/src/Cardano/Node/Tracing/Tracers/Startup.hs:233-242).

    A ``Map`` with a non-text key is a list of ``[key, value]`` pairs in key
    order (``ToJSONKey RelayAccessPoint`` is the default, OrphanInstances.hs:540);
    ``useLedgerAfter`` is ``ToJSON UseLedgerPeers`` (OrphanInstances.hs:259-263:
    -1, 0 for ``Always``, else the slot).
    """
    local, public = producer_addresses(nt)
    ulp = nt.use_ledger_peers
    if isinstance(ulp, DontUseLedgerPeers):
        use_ledger_after = -1
    else:
        assert isinstance(ulp, UseLedgerPeers)
        use_ledger_after = 0 if isinstance(ulp.after_slot, Always) else ulp.after_slot.slot_no
    return {
        "kind": "NetworkConfig",
        "localRoots": [
            [
                hot,
                warm,
                [[_rap_for_machine(k), _local_root_config_for_machine(v)] for k, v in m.items()],
            ]
            for hot, warm, m in local
        ],
        "peerSnapshotFile": nt.peer_snapshot_path,
        "publicRoots": [
            [_rap_for_machine(k), v is PeerAdvertise.DO_ADVERTISE_PEER] for k, v in public.items()
        ],
        "useLedgerAfter": use_ledger_after,
    }


def _startup_trace(level: int, trace: dict[str, Any], text: str) -> None:
    """Emit one ``Startup`` trace: ``text`` is its ``forHuman`` (here the message
    itself, ``ppStartupInfoTrace``, Tracers/Startup.hs:619-624) and ``trace`` its
    ``forMachine`` value, kept on the record as ``startup_trace``.
    """
    logger.log(level, text, extra={"event": f"startup.{trace['kind']}", "startup_trace": trace})


def _trace_topology_update(tr: NetworkConfigUpdateWarning | NetworkConfigUpdateInfo) -> None:
    """``readTopologyFile``'s traces at their severities (Tracers/Startup.hs:397-398:
    ``NetworkConfigUpdateInfo`` Info, ``NetworkConfigUpdateWarning`` Warning) and
    ``forMachine`` (:227-232).
    """
    kind = type(tr).__name__
    level = logging.WARNING if isinstance(tr, NetworkConfigUpdateWarning) else logging.INFO
    _startup_trace(level, {"kind": kind, "message": tr.message}, tr.message)


_PEER_SHARING_BP_WARNING = (
    "Mainnet block producers may not meet the Praos performance guarantees "
    "and host IP address will be leaked since peer sharing is enabled."
)
"""Run.hs:377-382."""


def read_network_topology(nc: NodeConfiguration) -> NetworkTopology:
    """Read and trace the topology as runNode does (Run.hs:366-382).

    ``readTopologyFileOrError`` (raises
    :class:`~vibe.cardano.node.topology.TopologyFileError`, which ``main``
    prints as ``vibe-node: <message>`` with exit status 1), with its
    ``NetworkConfigUpdateWarning``/``Info`` traces; then the ``NetworkConfig``
    trace of ``producerAddresses`` (Info, the default severity); then, on a
    block producer (``hasProtocolFile``) with ``PeerSharingEnabled``, the
    peer-sharing warning.

    Not ported (gap "no peer-selection governor ... static peers only"): the
    root-peer TVars (Run.hs:384-388), the start-up peer-snapshot read with its
    fatal refusals (``updateLedgerPeerSnapshot``, :388-395 and :742-790) and
    the ``SIGHUP`` re-read (``updateTopologyConfiguration``, :436-444 and
    :710-738).
    """
    nt = read_topology_file_or_error(nc, _trace_topology_update)
    trace = network_config_for_machine(nt)
    _startup_trace(logging.INFO, trace, f"NetworkConfig: {json.dumps(trace)}")
    if nc.peer_sharing and has_protocol_file(nc.protocol_files):
        _trace_topology_update(NetworkConfigUpdateWarning(_PEER_SHARING_BP_WARNING))
    return nt


def topology_peers(nt: NetworkTopology) -> list[PeerAddress]:
    """The peers vibe dials: every local-root group's access points, in group
    order and within a group in ``Map`` order, then the public roots, from
    ``producerAddresses`` (Topology.hs:94-125); then, with ``UseBootstrapPeers``,
    the bootstrap peers in file order (``isBootstrapPeersEnabled``,
    cardano-diffusion api/lib/Cardano/Network/PeerSelection/Bootstrap.hs:31-33).
    A peer is dialled once: Haskell's ``Eq RelayAccessPoint``, under which an
    IPv4 address equals its IPv4-mapped form, and the first occurrence wins.

    Haskell has no such list: its peer-selection governor takes the roots as
    targets with valencies and uses bootstrap peers only while the ledger is
    ``TooOld`` (``requiresBootstrapPeers``, Bootstrap.hs:44-46). vibe dials them
    all for the whole run, the kept static-peers divergence (gap "no
    peer-selection governor ... static peers only", NET-15). The same gap
    covers local roots with ``behindFirewall`` (``Provenance`` ``Inbound``):
    vibe dials them, where Haskell's connection manager opens no outbound
    connection for them and only reuses the peer's inbound one
    (``InboundConnectionNotFound``, ouroboros-network framework/lib/Ouroboros/
    Network/ConnectionManager/Core.hs:1390-1397), because vibe has no
    duplex-connection reuse.

    An address is dialled as ``show ip``; a domain without aeson's trailing
    ``.`` (``fullyQualified``, RelayAccessPoint.hs:85-87): the OS resolver
    does not find ``/etc/hosts`` names (Docker ``extra_hosts``) spelled with
    it (measured, glibc 2.36). An SRV access point (CIP-155) cannot be dialled,
    as there is no SRV lookup: it is skipped with a warning, never refused.
    """
    local, public = producer_addresses(nt)
    aps = [ap for _, _, m in local for ap in m]
    aps += list(public)
    if isinstance(nt.extra_config, UseBootstrapPeers):
        aps += nt.extra_config.peers
    peers: list[PeerAddress] = []
    seen: set[RelayAccessDomain | RelayAccessSRVDomain | RelayAccessAddress] = set()
    for ap in aps:
        if ap in seen:
            continue
        seen.add(ap)
        if isinstance(ap, RelayAccessSRVDomain):
            logger.warning(
                "Topology access point %s has no port (an SRV domain); vibe-node has no "
                "SRV lookup and does not dial it",
                ap.domain,
                extra={"event": "startup.topology.srv_skipped", "domain": ap.domain},
            )
        elif isinstance(ap, RelayAccessDomain):
            peers.append(PeerAddress(host=ap.domain.removesuffix("."), port=ap.port))
        else:
            peers.append(PeerAddress(host=show_ip(ap.ip), port=ap.port))
    return peers


def runtime_config(
    nc: NodeConfiguration,
    files: Any,
    params: Any = None,
    topology: NetworkTopology | None = None,
) -> NodeConfig:
    """Build the runtime :class:`NodeConfig` from the resolved configuration, the
    checked protocol files (a ``CardanoGenesisFiles``), the
    ``CardanoProtocolParams`` built from them and the topology
    (:func:`read_network_topology`), whose peers become ``peers``
    (:func:`topology_peers`); with no topology there are none.

    The network magic and the system start are the Byron genesis's, as the
    hard-fork combinator's ``getNetworkMagic``/``getSystemStart`` give them
    (:func:`vibe.cardano.node.protocol.byron.network_magic_and_system_start`);
    the Praos parameters are the typed Shelley genesis's
    (``vibe.cardano.ledger.eras.shelley.genesis.ShelleyGenesis``).
    """
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        protocol_params_from_files,
    )

    if params is None:
        params = protocol_params_from_files(nc.protocol_config, files)
    # ``Api.protocolInfo runP`` (cardano-node Run.hs:234), before the database is
    # opened: ``protocolInfoCardano`` with the Shelley genesis directory as its
    # ``SomeHasFS`` (``shelleyGenesisFS``, Protocol/Cardano.hs:156). Building the
    # genesis ExtLedgerState here is where a bad genesis staking or funds entry
    # stops the node, as in 11.2.4 (``injectIntoTestState``, M7.3.16).
    pinfo = _protocol_info(nc, params)
    network_magic, system_start = files.byron.protocol_magic, files.byron.system_start
    sg = files.shelley
    # Era parameters Haskell divides by lazily: cardano-node 11.2.4 opens its
    # database and then dies with GHC's ArithException text when the
    # hard-fork combinator's time and slot arithmetic first forces them
    # (measured, errors.json cases ``byron_slot_duration_zero``,
    # ``shelley_slot_len_ns``, ``shelley_epoch_length_zero``; gap "Genesis
    # files: zero era parameters are refused at start-up, not lazily",
    # docs/specs/gap-analysis.md). When several are zero, 11.2.4 dies on the
    # epoch length first (measured: ``zero_byron_sd_and_epoch_len`` and
    # ``zero_epoch_len_and_slot_ns`` print ``divide by zero``), so that check
    # comes first; the two slot lengths give the same text in either order.
    if sg.sg_epoch_length == 0:
        # Shelley ``epochLength`` 0: ``Word64`` division (``DivideByZero``).
        raise ZeroDivisionError("divide by zero")
    if files.byron.slot_duration_ms == 0:
        # Byron ``ppSlotDuration`` 0 ms: a zero slot length (``Ratio``).
        raise ZeroDivisionError("Ratio has zero denominator")
    if sg.sg_slot_length.micro == 0:
        # A slotLength below a microsecond floors to 0 (``Micro``).
        raise ZeroDivisionError("Ratio has zero denominator")
    security_param = sg.sg_security_param
    active_slot_coeff = float(sg.sg_active_slots_coeff.unbound_rational())
    slots_per_kes_period = sg.sg_slots_per_kes_period
    # praosMaxKESEvo = SL.sgMaxKESEvolutions genesisShelley (Cardano/Node.hs:633).
    max_kes_evolutions = sg.sg_max_kes_evolutions

    pool_keys: PoolKeys | None = None
    credentials = files.shelley_leader_credentials
    if len(credentials) > 1:
        raise UnsupportedConfiguration(
            f"{len(credentials)} sets of leader credentials were given; vibe-node forges "
            "with at most one."
        )
    if credentials and not nc.start_as_non_producing_node:
        pool_keys = PoolKeys.from_leader_credentials(credentials[0])
    elif credentials:
        # Run.hs:247: StartAsNonProducingNode keeps the credentials, disables forging.
        logger.info("StartAsNonProducingNode: leader credentials read, forging disabled")
    if files.byron_credentials is not None:
        logger.warning(
            "Byron delegation certificate and signing key read but unused: vibe-node "
            "does not forge Byron blocks"
        )
    if nc.protocol_config.checkpoints.checkpoints_file is not None:
        logger.info(
            "Checkpoints file read and hash-checked (%d checkpoints); vibe-node does not "
            "enforce checkpoints",
            len(files.checkpoints),
        )

    sock = nc.socket_config
    # initTraceDispatcher reads the tracing settings after the protocol is
    # instantiated (Run.hs:234-257); a refusal there ends start-up.
    from vibe.cardano.node.trace_config import read_trace_config
    from vibe.cardano.storage.ledger_db.args import query_batch_size_from_config
    from vibe.cardano.storage.ledger_db.snapshot_policy import snapshot_policy_args_from_config

    trace_config = read_trace_config(nc.config_file)
    # The mempool's settings, as handleSimpleNode passes them on: the capacity
    # override (srnMaybeMempoolCapacityOverride = ncMaybeMempoolCapacityOverride,
    # Run.hs:525) and the timeouts (rnMempoolTimeoutConfig = Just
    # MempoolTimeoutConfig{..}, Run.hs:411-414).
    from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32
    from vibe.cardano.mempool.api import MempoolCapacityBytesOverride, MempoolTimeoutConfig

    mempool_capacity_override = (
        None
        if nc.maybe_mempool_capacity_override is None
        else MempoolCapacityBytesOverride(ByteSize32(nc.maybe_mempool_capacity_override))
    )
    mempool_timeout_config = MempoolTimeoutConfig(
        mempool_timeout_soft=nc.mempool_timeout_soft,
        mempool_timeout_hard=nc.mempool_timeout_hard,
        mempool_timeout_capacity=nc.mempool_timeout_capacity,
    )
    return NodeConfig(
        network_magic=network_magic,
        security_param=security_param,
        active_slot_coeff=active_slot_coeff,
        system_start=system_start,
        host=sock.node_ipv4_addr or sock.node_ipv6_addr or "0.0.0.0",
        port=sock.node_port_number or 0,
        socket_path=sock.socket_path,
        pool_keys=pool_keys,
        peers=topology_peers(topology) if topology is not None else [],
        db_path=Path(nc.database_file.path),
        shelley_genesis_hash=files.shelley_hash,
        protocol_params=files.shelley_json.get("protocolParams"),
        slots_per_kes_period=slots_per_kes_period,
        max_kes_evolutions=max_kes_evolutions,
        protocol_info=pinfo,
        cardano_protocol_params=params,
        peer_sharing=nc.peer_sharing,
        target_number_of_known_peers=nc.deadline_target_of_known_peers,
        topology=topology,
        trace_config=trace_config,
        snapshot_policy_args=snapshot_policy_args_from_config(
            nc.ledger_db_config.snapshot_policy_args
        ),
        query_batch_size=query_batch_size_from_config(nc.ledger_db_config.query_batch_size),
        mempool_capacity_override=mempool_capacity_override,
        mempool_timeout_config=mempool_timeout_config,
        consensus_mode=nc.consensus_mode,
        min_big_ledger_peers_for_trusted_state=nc.min_big_ledger_peers_for_trusted_state,
    )


def version_text() -> str:
    """``runVersionCommand`` (cardano-node app/cardano-node.hs:111-120), first
    line: name, version, ``os-arch``, ``compiler-version``. The ``git rev``
    line is left out: an installed package does not know its commit.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        ver = version("vibe-cardano")
    except PackageNotFoundError:
        ver = "unknown"
    impl = sys.implementation.name
    py = ".".join(str(p) for p in sys.version_info[:3])
    return f"vibe-node {ver} - {sys.platform}-{platform.machine()} - {impl}-{py}"


def _describe(exc: BaseException) -> str:
    """The startup failure as cardano-node 11.2.4 prints it.

    A ``CardanoProtocolInstantiationError`` is two lines, its ``Show`` and then
    ``prettyError`` after the program name (``<prog>: ``, GHC's top-level
    handler; vibe's program name is ``vibe-node``); anything else is its
    message after the program name.
    """
    show = getattr(exc, "haskell_show", None)
    if show is not None:
        return f"{show()}\nvibe-node: {exc}"
    return f"vibe-node: {exc}"


def main(argv: Sequence[str] | None = None) -> int:
    """Parse ``run [flags]``, resolve and check everything, then run the node.

    Returns the exit status: 0 for ``--help`` and for ``version`` /
    ``--version`` (cardano-node.hs ``parseVersionCmd``, :91-109), 1 for a
    command-line, configuration, genesis or credential error
    (optparse-applicative and ``runNode`` both exit 1).
    """
    # SIGTERM ends the node with status 0 from here on, configuration reading
    # included: cardano-node's runNode installs its handler first (Run.hs:188).
    from vibe.cardano.node.run import install_sig_term_handler

    install_sig_term_handler()

    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        protocol_params_from_files,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.node.logging_config import configure_logging
    from vibe.cardano.node.parsers import (
        USAGE,
        CliHelpRequested,
        CliParseError,
        parse_run_command,
    )
    from vibe.cardano.node.protocol.cardano import read_genesis_files

    configure_logging(level=logging.INFO)
    args = list(sys.argv[1:] if argv is None else argv)
    if args in (["version"], ["--version"]):
        print(version_text())
        return 0
    try:
        run_args = parse_run_command(args)  # ``run`` is required, as in Haskell
        if run_args.mempool_capacity_override is not None or (
            run_args.no_mempool_capacity_override
        ):  # cardano-node.hs:54, 63-71 (warnIfSet), before runNode
            print(
                "WARNING: Option --mempool-capacity-override was set via CLI flags. This CLI "
                "flag will be removed in upcoming node releases. Please, set this "
                "configuration option in the configuration file instead with key "
                "MempoolCapacityBytesOverride.",
                file=sys.stderr,
            )
        nc = build_node_configuration(args)
        # runNode (Run.hs:208-209): the VRF key's permissions, before anything is read.
        if nc.protocol_files.shelley_vrf_file is not None:
            check_vrf_file_permissions(nc.protocol_files.shelley_vrf_file)
        check_supported(nc)
        files = read_genesis_files(nc.protocol_config, nc.protocol_files)
        params = protocol_params_from_files(nc.protocol_config, files)
        # Run.hs:366-382: the topology, after the protocol (:208-214) and before
        # Node.run opens the database (:496). The lazily forced zero era
        # parameters runtime_config refuses come later in Haskell too.
        topology = read_network_topology(nc)
        config = runtime_config(nc, files, params, topology)
    except CliHelpRequested:
        print(USAGE)
        return 0
    except CliParseError as exc:
        print(f"{exc}\n\n{USAGE}", file=sys.stderr)
        return 1
    except Exception as exc:  # every startup failure is fatal, as in runNode
        print(_describe(exc), file=sys.stderr)
        return 1

    logger.info(
        "vibe-node starting (magic=%d, %s:%d, %d peers, producer=%s)",
        config.network_magic,
        config.host,
        config.port,
        len(config.peers),
        config.is_block_producer,
        extra={
            "event": "node.init",
            "network_magic": config.network_magic,
            "host": config.host,
            "port": config.port,
            "peer_count": len(config.peers),
            "block_producer": config.is_block_producer,
        },
    )

    from vibe.cardano.node.run import run_node

    run_node(config)  # Sync — handles its own asyncio for init, then threads
    return 0


if __name__ == "__main__":
    sys.exit(main())
