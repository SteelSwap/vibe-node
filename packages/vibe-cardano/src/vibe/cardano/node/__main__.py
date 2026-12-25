"""``python -m vibe.cardano.node run [flags]``: the node's one entry point.

The command line is ``cardano-node run``'s, flag for flag
(:mod:`vibe.cardano.node.parsers`); ``--config`` names a ``config.json`` in
either dialect cardano-node 11.2.4 reads, ``--topology`` a ``topology.json``.
Startup follows ``Cardano.Node.Run.runNode``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Run.hs): resolve the
configuration (``buildNodeConfiguration``), then instantiate the protocol from
the genesis files, the leader credentials and the checkpoints file
(``mkSomeConsensusProtocolCardano``, Protocol/Cardano.hs:63-153). Any error
there stops the node, with exit status 1, before it opens a socket.

A setting vibe-node cannot honour yet is refused here, loudly, rather than
silently ignored (:func:`check_supported`). Configuration is not read from
environment variables; the few variables still read belong to other modules
and are listed in docs/reference/cli-reference.md.
"""

from __future__ import annotations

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
)

__all__ = [
    "UnsupportedConfiguration",
    "VRFPrivateKeyFilePermissionError",
    "check_supported",
    "check_vrf_file_permissions",
    "initial_pool_stakes",
    "main",
    "runtime_config",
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


def initial_pool_stakes(sg: dict[str, Any]) -> dict[bytes, int]:
    """The initial stake per pool from a Shelley genesis's ``staking`` section.

    Sums ``initialFunds`` through the ``staking.stake`` delegations (a base
    address carries its staking credential in its last 28 bytes) and falls
    back to the pools' pledges when no funds are delegated. Haskell builds the
    distribution from ``sgStaking`` when it registers the genesis staking
    (cardano-ledger ``Cardano.Ledger.Shelley.Transition``).
    """
    staking = sg.get("staking") or {}
    pools_data = staking.get("pools") or {}
    stake_delegations = staking.get("stake") or {}
    initial_funds = sg.get("initialFunds") or {}

    pool_stakes: dict[bytes, int] = {}
    if initial_funds and stake_delegations:
        staker_to_pool = {
            staker_hex.lower(): bytes.fromhex(pool_hex)
            for staker_hex, pool_hex in stake_delegations.items()
        }
        for addr_hex, lovelace in initial_funds.items():
            if len(addr_hex) >= 114:
                pool_id = staker_to_pool.get(addr_hex[-56:].lower())
                if pool_id is not None:
                    pool_stakes[pool_id] = pool_stakes.get(pool_id, 0) + lovelace
    if not pool_stakes and pools_data:
        for pool_hex, pool_info in pools_data.items():
            pool_stakes[bytes.fromhex(pool_hex)] = pool_info.get("pledge", 0)
    return pool_stakes


def _peers_from_env() -> list[PeerAddress]:
    """``VIBE_PEERS`` (``host:port,...``): the outbound peers until the
    topology module (M7.2.10) reads ``--topology``.
    """
    peers: list[PeerAddress] = []
    for p in os.environ.get("VIBE_PEERS", "").split(","):
        p = p.strip()
        if not p:
            continue
        if ":" in p:
            h, pt = p.rsplit(":", 1)
            peers.append(PeerAddress(host=h, port=int(pt)))
        else:
            peers.append(PeerAddress(host=p, port=3001))
    return peers


def runtime_config(nc: NodeConfiguration, files: Any, params: Any = None) -> NodeConfig:
    """Build the runtime :class:`NodeConfig` from the resolved configuration, the
    checked protocol files (a ``CardanoGenesisFiles``) and the
    ``CardanoProtocolParams`` built from them.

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
    slot_length = float(sg.sg_slot_length.seconds)
    epoch_length = sg.sg_epoch_length
    security_param = sg.sg_security_param
    active_slot_coeff = float(sg.sg_active_slots_coeff.unbound_rational())
    slots_per_kes_period = sg.sg_slots_per_kes_period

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
    mithril = os.environ.get("VIBE_MITHRIL_SNAPSHOT_PATH")
    # initTraceDispatcher reads the tracing settings after the protocol is
    # instantiated (Run.hs:234-257); a refusal there ends start-up.
    from vibe.cardano.node.trace_config import read_trace_config

    trace_config = read_trace_config(nc.config_file)
    return NodeConfig(
        network_magic=network_magic,
        slot_length=slot_length,
        epoch_length=epoch_length,
        security_param=security_param,
        active_slot_coeff=active_slot_coeff,
        system_start=system_start,
        host=sock.node_ipv4_addr or sock.node_ipv6_addr or "0.0.0.0",
        port=sock.node_port_number or 0,
        socket_path=sock.socket_path,
        pool_keys=pool_keys,
        peers=_peers_from_env(),
        db_path=Path(nc.database_file.path),
        shelley_genesis_hash=files.shelley_hash,
        protocol_params=files.shelley_json.get("protocolParams"),
        slots_per_kes_period=slots_per_kes_period,
        initial_pool_stakes=initial_pool_stakes(files.shelley_json),
        cardano_protocol_params=params,
        mithril_snapshot_path=Path(mithril) if mithril else None,
        peer_sharing=nc.peer_sharing,
        trace_config=trace_config,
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
        config = runtime_config(nc, files, params)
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
