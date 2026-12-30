"""Resolving the node configuration: the two ``config.json`` dialects.

Haskell: ``Cardano.Node.Configuration.CardanoConfigResolve``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/
CardanoConfigResolve.hs, cited as ``Resolve.hs``) and
``Cardano.Node.Configuration.CardanoConfigAdapter`` (``Adapter.hs``, same
directory). cardano-node 11.2.4 reads two dialects:

* a file whose top-level object has a ``Configuration`` key is the
  cardano-config *envelope* (``{$schema, Version, MinNodeVersion,
  Configuration}``, the format of the official 11.2.x configuration files). It
  is resolved by the cardano-config library and mapped onto
  ``NodeConfiguration`` by ``cardanoConfigToNodeConfiguration``;
* anything else is the *legacy* flat dialect, resolved by POM
  (:mod:`vibe.cardano.node.pom`).

cardano-config 2.2.3.0 is not vendored. The envelope resolution here ports the
parts of it the node's configuration depends on (IntersectMBO/cardano-config
@6ab54503: ``Cardano.Configuration.resolveConfigurationWith``,
``.File.parseConfigurationFiles``, ``.File.Merge``, the section codecs under
``.File.*`` and ``defaults/config.{relay,blockproducer}.json``), cited as
``cardano-config <module>``. Not ported: the ``HermodTracing`` section, the
lint warnings, the v1 -> v2 key migration (``.File.Migrate``) and the genesis
injection check; see the gap entry "Node configuration: the envelope format is
resolved by a port of the cardano-config subset the node uses" in
docs/specs/gap-analysis.md.
"""

from __future__ import annotations

import copy
import json
import os
from collections.abc import Mapping, Sequence
from typing import Any

from vibe.cardano.ledger.core._aeson import show_text
from vibe.cardano.node import pom
from vibe.cardano.node.configuration import (
    V2LSM,
    AcceptedConnectionsLimit,
    ConsensusMode,
    DiffusionMode,
    LedgerDbConfiguration,
    MultipleDbPaths,
    NodeAlonzoProtocolConfiguration,
    NodeByronProtocolConfiguration,
    NodeCheckpointsConfiguration,
    NodeConfiguration,
    NodeConwayProtocolConfiguration,
    NodeDijkstraProtocolConfiguration,
    NodeHardForkProtocolConfiguration,
    NodeProtocolConfigurationCardano,
    NodeShelleyProtocolConfiguration,
    NoShutdown,
    OnePathForAllDbs,
    RequiresNetworkMagic,
    ResponderCoreAffinityPolicy,
    ShutdownConfig,
    SocketConfig,
    V2InMemory,
)
from vibe.cardano.node.parsers import RunArgs, parse_run_command

__all__ = [
    "CURRENT_FORMAT_VERSION",
    "ConfigurationParseError",
    "NodeConfigurationError",
    "ROLE_DEFAULTS",
    "build_node_configuration",
    "classify_configuration_file",
    "load_configuration_file",
]

CURRENT_FORMAT_VERSION = 2
"""cardano-config ``Cardano.Configuration.Schema.currentFormatVersion``."""


class NodeConfigurationError(ValueError):
    """``Resolve.hs`` ``NodeConfigurationError``; shown with Haskell's prefix."""

    def __str__(self) -> str:
        return f"Error in creating the NodeConfiguration: {self.args[0]}"


class ConfigurationParseError(NodeConfigurationError):
    """cardano-config's ``parseConfigurationFiles`` failure for one section.

    ``where`` is the file the error is in (a genesis file's path, or ``the main
    configuration file``), ``json_path`` aeson's path of the offending key and
    ``detail`` the ``Show`` of cardano-config's error. Rendered as cardano-node
    11.2.4 prints it (goldens in tests/conformance/vectors/node/genesis/).
    """

    def __init__(self, section: str, where: str, json_path: str, detail: str) -> None:
        super().__init__(detail)
        self.section, self.where, self.json_path, self.detail = section, where, json_path, detail

    def __str__(self) -> str:
        return (
            f"Error parsing the cardano-node configuration (section {self.section!s}) in "
            f"{self.where}:\n  Error in {self.json_path}: {self.detail}"
        )


def _role_defaults(block_producer: bool) -> dict[str, Any]:
    """cardano-config ``defaults/config.relay.json`` / ``config.blockproducer.json``
    without ``HermodTracing``. The two differ only in the three keys switched here.
    """
    return {
        "Consensus": {"ConsensusMode": "PraosMode"},
        "LocalConnections": {"EnableGrpc": False},
        "Mempool": {},
        "Network": {
            "AcceptedConnectionsLimit": {"HardLimit": 512, "SoftLimit": 384, "Delay": 5},
            "ChainSyncIdleTimeout": 3373,
            "DeadlineTargetNumberOfActiveBigLedgerPeers": 5,
            "DeadlineTargetNumberOfActivePeers": 20,
            "DeadlineTargetNumberOfEstablishedBigLedgerPeers": 10,
            "DeadlineTargetNumberOfEstablishedPeers": 30,
            "DeadlineTargetNumberOfKnownBigLedgerPeers": 15,
            "DeadlineTargetNumberOfKnownPeers": 100 if block_producer else 150,
            "DeadlineTargetNumberOfRootPeers": 100 if block_producer else 60,
            "DiffusionMode": "InitiatorAndResponder",
            "EgressPollInterval": 0,
            "ExperimentalProtocolsEnabled": False,
            "MaxConcurrencyBulkSync": 1,
            "MaxConcurrencyDeadline": 1,
            "MinBigLedgerPeersForTrustedState": 5,
            "PeerSharing": not block_producer,
            "ProtocolIdleTimeout": 5,
            "ResponderCoreAffinityPolicy": "NoResponderCoreAffinity",
            "SyncTargetNumberOfActiveBigLedgerPeers": 30,
            "SyncTargetNumberOfActivePeers": 5,
            "SyncTargetNumberOfEstablishedBigLedgerPeers": 40,
            "SyncTargetNumberOfEstablishedPeers": 10,
            "SyncTargetNumberOfKnownBigLedgerPeers": 100,
            "SyncTargetNumberOfKnownPeers": 150,
            "SyncTargetNumberOfRootPeers": 0,
            "TimeWaitTimeout": 60,
            "TxSubmissionInitDelay": 60,
            "TxSubmissionLogicVersion": "TxSubmissionLogicV1",
        },
        "Protocol": {"RequiresNetworkMagic": "RequiresNoMagic", "StartAsNonProducingNode": False},
        "Storage": {
            "DatabasePath": "mainnet/db/",
            "LedgerDB": {
                "Backend": "V2InMemory",
                "Snapshots": {
                    "Interval": 86400,
                    "Offset": 0,
                    "RateLimit": 600,
                    "MinDelay": 300,
                    "MaxDelay": 21600,
                    "NumOfDiskSnapshots": 2,
                },
                "QueryBatchSize": 100000,
            },
        },
        "Testing": {"ExperimentalHardForksEnabled": False},
    }


ROLE_DEFAULTS = {"relay": _role_defaults(False), "block-producer": _role_defaults(True)}

_MITHRIL_SNAPSHOT_OPTIONS = {
    "Interval": 86400,
    "Offset": 0,
    "RateLimit": 600,
    "MinDelay": 300,
    "MaxDelay": 21600,
    "NumOfDiskSnapshots": 2,
}
"""cardano-config ``File.Storage.mithrilSnapshotOptions``."""


# ---------------------------------------------------------------------------
# Reading and classifying the file
# ---------------------------------------------------------------------------


def load_configuration_file(path: str) -> Any:
    """``Yaml.decodeFileEither``: JSON is read as JSON, anything else as YAML."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        raise NodeConfigurationError(f"Yaml file not found: {path} ({exc})") from exc
    try:
        return json.loads(data)
    except ValueError:
        pass
    import yaml

    try:
        return yaml.safe_load(data)
    except yaml.YAMLError as exc:
        raise NodeConfigurationError(f"{path}: {exc}") from exc


def classify_configuration_file(value: Any) -> str:
    """``classifyConfigurationFile`` (Resolve.hs:143-147): ``"envelope"`` when the
    top-level object has a ``Configuration`` key, else ``"legacy"``.
    """
    if isinstance(value, dict) and "Configuration" in value:
        return "envelope"
    return "legacy"


def build_node_configuration(cli_args: Sequence[str]) -> NodeConfiguration:
    """``buildNodeConfiguration`` (Resolve.hs:113-133) after the ``run`` parse.

    ``cli_args`` is the command line after the program name; a leading ``run``
    may be omitted.
    """
    argv = list(cli_args)
    if not argv or argv[0] != "run":
        argv = ["run", *argv]
    args = parse_run_command(argv)
    value = load_configuration_file(args.config_file)
    if classify_configuration_file(value) == "envelope":
        return _build_from_envelope(args, value)
    return _build_from_legacy(args, value)


def _build_from_legacy(args: RunArgs, value: Any) -> NodeConfiguration:
    """``buildFromLegacy`` (Resolve.hs:167-185) without the cross-check report."""
    try:
        file_partial = pom.parse_partial(value, args.config_file)
    except pom.ConfigParseError as exc:
        raise NodeConfigurationError(f"{args.config_file}: {exc}") from exc
    combined = {**pom.DEFAULT_PARTIAL, **file_partial, **pom.cli_partial(args)}
    try:
        return pom.make_node_configuration(combined)
    except ValueError as exc:
        raise NodeConfigurationError(str(exc)) from exc


# ---------------------------------------------------------------------------
# The envelope (cardano-config)
# ---------------------------------------------------------------------------


def _merge(earlier: Any, later: Any) -> Any:
    """cardano-config ``File.Merge.mergeValues``: objects merge key by key, the
    later value wins everywhere else.
    """
    if isinstance(earlier, dict) and isinstance(later, dict):
        out = dict(earlier)
        for k, v in later.items():
            out[k] = _merge(earlier[k], v) if k in earlier else v
        return out
    return later


def _split_envelope(value: dict[str, Any]) -> dict[str, Any]:
    """``declaredFormatVersion`` and ``splitEnvelope`` (cardano-config File.Merge:215-260)
    with the version bound of ``migrateConfiguration`` (cardano-config File:244-269).
    """
    version = value.get("Version", 1)
    if isinstance(version, bool) or not isinstance(version, int | float):
        raise NodeConfigurationError("invalid Version: expected an integer")
    if isinstance(version, float):
        if not version.is_integer():
            raise NodeConfigurationError(f"invalid Version: expected an integer, got {version}")
        version = int(version)
    if version < 1:
        raise NodeConfigurationError(
            f"invalid Version: expected a positive integer, got {version}"
        )
    if version > CURRENT_FORMAT_VERSION:
        raise NodeConfigurationError(
            f"unsupported configuration version: {version}. This cardano-config writes version "
            f"{CURRENT_FORMAT_VERSION}, so upgrade cardano-config to read it."
        )
    mnv = value.get("MinNodeVersion")
    if mnv is not None and not isinstance(mnv, str):
        raise NodeConfigurationError("invalid MinNodeVersion: expected a string")
    body = value["Configuration"]
    if not isinstance(body, dict):
        raise NodeConfigurationError("Configuration: expected an object")
    return body


def _section(cfg: Mapping[str, Any], name: str) -> dict[str, Any]:
    s = cfg.get(name, {})
    if s is None:
        return {}
    if not isinstance(s, dict):
        raise NodeConfigurationError(f"{name}: expected an object")
    return s


def _get(section: Mapping[str, Any], name: str, key: str, reader: Any, *a: Any) -> Any:
    v = section.get(key)
    if v is None:
        return None
    try:
        return reader(key, v, *a)
    except pom.ConfigParseError as exc:
        raise NodeConfigurationError(f"{name}: {exc}") from exc


def _require(section: Mapping[str, Any], name: str, key: str, reader: Any, *a: Any) -> Any:
    v = _get(section, name, key, reader, *a)
    if v is None:
        raise NodeConfigurationError(f"{key} has no value and no base default")
    return v


def _hashed(
    protocol: Mapping[str, Any], file_key: str, hash_key: str, *, required: bool
) -> tuple[str, bytes] | None:
    """cardano-config ``hashedGenesisObjectCodec`` / ``optionalHashedGenesisObjectCodec``
    (File.Protocol): a genesis file always comes with its hash.
    """
    f, h = protocol.get(file_key), protocol.get(hash_key)
    if f is None and h is None:
        if required:
            raise _main_file_error(f"key {show_text(file_key)} not found")
        return None
    if f is None:
        raise NodeConfigurationError(f"{hash_key} was given without {file_key}")
    if h is None:
        if required:
            raise _main_file_error(f"key {show_text(hash_key)} not found")
        raise NodeConfigurationError(f"{hash_key} is required when {file_key} is provided")
    try:
        return pom._str(file_key, f), pom._hash(hash_key, h)
    except pom.ConfigParseError as exc:
        raise NodeConfigurationError(f"Protocol: {exc}") from exc


def _main_file_error(message: str) -> ConfigurationParseError:
    """An error in the ``Protocol`` section of ``config.json`` itself (aeson path ``$``)."""
    return ConfigurationParseError('"Protocol"', "the main configuration file", "$", message)


def _diffusion_mode(key: str, v: Any) -> DiffusionMode:
    """cardano-config ``File.Network`` diffusion-mode codec (Network.hs:54-62)."""
    match v:
        case "InitiatorOnly":
            return DiffusionMode.INITIATOR_ONLY_DIFFUSION_MODE
        case "InitiatorAndResponder":
            return DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE
    raise pom.ConfigParseError(f'{key}: expected "InitiatorOnly" or "InitiatorAndResponder"')


def _database_paths(key: str, v: Any) -> OnePathForAllDbs | MultipleDbPaths:
    """cardano-config ``Common`` ``NodeDatabasePaths`` codec (Common.hs:60-73)."""
    if isinstance(v, str):
        return OnePathForAllDbs(v)
    if isinstance(v, dict) and "ImmutablePath" in v and "VolatilePath" in v:
        return MultipleDbPaths(
            pom._str("ImmutablePath", v["ImmutablePath"]),
            pom._str("VolatilePath", v["VolatilePath"]),
        )
    raise pom.ConfigParseError(
        f"{key}: expected a path or an object with ImmutablePath and VolatilePath"
    )


def _snapshot_policy(name: str, ledger_db: Mapping[str, Any]) -> dict[str, Any]:
    """cardano-config ``SnapshotPolicy`` codec and ``resolveSnapshotPolicy``
    (File.Storage), then ``fromCfgSnapshotPolicy`` (Adapter.hs:244-267).
    """
    s = ledger_db.get("Snapshots")
    if s is None:
        return dict(pom.DEFAULT_SNAPSHOT_POLICY)
    if s == "Mithril":
        opts = dict(_MITHRIL_SNAPSHOT_OPTIONS)
    elif isinstance(s, dict):
        opts = {}
        for k in _MITHRIL_SNAPSHOT_OPTIONS:
            if s.get(k) is not None:
                opts[k] = _get(s, name, k, pom._int)
        if opts.get("Interval") == 0:
            raise NodeConfigurationError(f"{name}: Non-positive Interval: 0")
        lo, hi = opts.get("MinDelay"), opts.get("MaxDelay")
        if lo is not None and hi is not None and lo > hi:
            raise NodeConfigurationError(
                f"{name}: Invalid snapshot delay range, MinDelay > MaxDelay: {lo} > {hi}"
            )
        opts = {**_MITHRIL_SNAPSHOT_OPTIONS, **opts}
    else:
        raise NodeConfigurationError(f'{name}: Snapshots must be "Mithril" or an object')
    return {
        "interval": opts["Interval"],
        "offset": opts["Offset"],
        "rate_limit": float(opts["RateLimit"]),
        "delay_range": (float(opts["MinDelay"]), float(opts["MaxDelay"])),
        "num_of_disk_snapshots": opts["NumOfDiskSnapshots"],
    }


def _backend(name: str, ledger_db: Mapping[str, Any]) -> V2InMemory | V2LSM:
    """cardano-config ``LedgerDbBackendSelector`` codec, with ``adjustDbPath``'s
    ``"lsm"`` default for the LSM database path (File.Storage).
    """
    b = ledger_db.get("Backend")
    if b is None or b == "V2InMemory":
        return V2InMemory()
    if isinstance(b, dict) and isinstance(b.get("LSM"), dict):
        lsm = b["LSM"]
        db = lsm.get("DatabasePath")
        export = lsm.get("ExportPath")
        return V2LSM(
            "lsm" if db is None else pom._str("DatabasePath", db),
            None if export is None else pom._str("ExportPath", export),
        )
    raise NodeConfigurationError(
        f'{name}: Backend must be "V2InMemory" or an object with an LSM key'
    )


def _read_genesis_files(
    root: str,
    byron: tuple[str, bytes],
    rnm: RequiresNetworkMagic,
    eras: list[tuple[str, str, bytes]],
) -> None:
    """``parseConfigurationBody`` reads every genesis file, checks its hash and decodes
    it while parsing the configuration (cardano-config File:303-340), Byron first.

    The errors are cardano-config's (``GenesisFileReadError``,
    ``GenesisHashMismatch`` with a ``Mismatch``, ``GenesisDecodeError``;
    Byron's ``ConfigurationGenesisDataError`` and ``GenesisHashMismatch``),
    raised as :class:`ConfigurationParseError` with cardano-node 11.2.4's text.
    cardano-config reads the file directly (``withBinaryFile``), with no
    ``getFileSize`` first. The hash is checked before the decode, as
    ``readGenesisAny`` does (assumed for cardano-config: its sources are not
    vendored).
    """
    del rnm  # Byron's RequiresNetworkMagic only shapes the decoded config.
    import hashlib

    from vibe.cardano.node.protocol import byron as byron_protocol
    from vibe.cardano.node.protocol import cardano as cardano_protocol
    from vibe.cardano.node.protocol.shelley import show_io_error

    def fail(path: str, key: str, detail: str) -> ConfigurationParseError:
        return ConfigurationParseError('"Protocol"', path, f"$.{key}", detail)

    path = os.path.join(root, byron[0])
    try:
        byron_protocol.read_genesis(path, byron[1])
    except byron_protocol.GenesisReadError as exc:
        raise fail(path, "ByronGenesisFile", f"ConfigurationGenesisDataError ({exc.error.show()})")
    except byron_protocol.GenesisHashMismatch as exc:
        detail = (
            f"GenesisHashMismatch (GenesisHash {{unGenesisHash = {exc.actual.hex()}}}) "
            f"{exc.expected.hex()}"
        )
        raise fail(path, "ByronGenesisFile", detail) from None
    decoders = {
        "ShelleyGenesisFile": cardano_protocol.decode_shelley_genesis,
        "AlonzoGenesisFile": cardano_protocol.decode_alonzo_genesis,
        "ConwayGenesisFile": cardano_protocol.decode_conway_genesis,
        "DijkstraGenesisFile": cardano_protocol.decode_dijkstra_genesis,
    }
    for key, rel, expected in eras:
        path = os.path.join(root, rel)
        shown = show_text(path)
        try:
            with open(path, "rb") as f:
                content = f.read()
        except OSError as exc:
            detail = f"GenesisFileReadError {shown} {show_io_error(path, 'withBinaryFile', exc)}"
            raise fail(path, key, detail) from None
        actual = hashlib.blake2b(content, digest_size=32).digest()
        if actual != expected:
            detail = (
                f'GenesisHashMismatch {shown} Mismatch (RelEQ) {{supplied: "{actual.hex()}", '
                f'expected: "{expected.hex()}"}}'
            )
            raise fail(path, key, detail)
        try:
            decoders[key](content)
        except ValueError as exc:
            raise fail(path, key, f"GenesisDecodeError {shown} {show_text(str(exc))}") from None


def _build_from_envelope(args: RunArgs, value: dict[str, Any]) -> NodeConfiguration:
    """``buildFromCardanoConfig`` (Resolve.hs:187-222): cardano-config's
    ``parseConfigurationFiles`` + ``resolveConfiguration``, then
    ``cardanoConfigToNodeConfiguration`` (Adapter.hs:93-95).
    """
    if args.node_only_flags:
        # cardanoConfigCliLayer (Resolve.hs:333-346): cardano-config's own CLI
        # parser does not know these flags, so the envelope cannot be resolved.
        warnings = []
        for flag in args.node_only_flags:
            new = {
                "--delegation-certificate": "--byron-delegation-certificate",
                "--signing-key": "--byron-signing-key",
                "--non-producing-node": "--start-as-non-producing-node",
            }.get(flag)
            if new is not None:
                warnings.append(
                    f"warning: deprecated CLI flag '{flag}'; use '{new}' (required for "
                    "cardano-config parsing / the upcoming config parser)"
                )
            else:
                warnings.append(
                    f"warning: '{flag}' is deprecated and no longer supported; remove it and set "
                    "'MempoolCapacityBytesOverride' in the configuration file instead"
                )
        raise NodeConfigurationError(
            "\n".join([*warnings, f"Invalid option `{args.node_only_flags[0]}'"])
        )

    root = os.path.dirname(args.config_file)
    user = _split_envelope(value)

    # Genesis files are read and hash-checked from the user's own Protocol and
    # Testing sections while the file is parsed (before any defaults apply).
    user_protocol = _section(user, "Protocol")
    user_testing = _section(user, "Testing")
    byron = _hashed(user_protocol, "ByronGenesisFile", "ByronGenesisHash", required=True)
    shelley_g = _hashed(user_protocol, "ShelleyGenesisFile", "ShelleyGenesisHash", required=True)
    alonzo_g = _hashed(user_protocol, "AlonzoGenesisFile", "AlonzoGenesisHash", required=True)
    conway_g = _hashed(user_protocol, "ConwayGenesisFile", "ConwayGenesisHash", required=True)
    dijkstra_g = _hashed(
        user_testing, "DijkstraGenesisFile", "DijkstraGenesisHash", required=False
    )
    assert byron and shelley_g and alonzo_g and conway_g
    rnm_v = user_protocol.get("RequiresNetworkMagic")
    rnm = (
        RequiresNetworkMagic.REQUIRES_NO_MAGIC
        if rnm_v is None
        else _require(
            user_protocol, "Protocol", "RequiresNetworkMagic", pom._enum, RequiresNetworkMagic
        )
    )
    experimental_user = user_testing.get("ExperimentalHardForksEnabled")
    eras = [
        ("ShelleyGenesisFile", *shelley_g),
        ("AlonzoGenesisFile", *alonzo_g),
        ("ConwayGenesisFile", *conway_g),
    ]
    if experimental_user is True and dijkstra_g is not None:
        eras.append(("DijkstraGenesisFile", *dijkstra_g))
    _read_genesis_files(root, byron, rnm, eras)

    # resolveConfigurationWith (cardano-config Configuration.hs:443-520)
    defaults = ROLE_DEFAULTS["block-producer" if args.has_credentials else "relay"]
    merged = _merge(copy.deepcopy(defaults), user)

    net = _section(merged, "Network")
    testing = _section(merged, "Testing")
    mempool = _section(merged, "Mempool")
    lcc = _section(merged, "LocalConnections")
    storage = _section(merged, "Storage")
    protocol = _section(merged, "Protocol")
    consensus = _section(merged, "Consensus")

    def n(key: str, reader: Any = pom._int, *a: Any) -> Any:
        return _require(net, "Network", key, reader, *a)

    # Testing (finalizeTesting, cardano-config File.Testing:112-125)
    experimental = _require(testing, "Testing", "ExperimentalHardForksEnabled", pom._bool)
    if experimental and dijkstra_g is None:
        raise NodeConfigurationError(
            "ExperimentalHardForksEnabled is true, so Testing must also give a "
            "DijkstraGenesisFile (with its DijkstraGenesisHash); add them, or set "
            "ExperimentalHardForksEnabled to false"
        )

    # Mempool (finalizeMempool, cardano-config File.Mempool)
    timeouts = tuple(
        _get(mempool, "Mempool", k, pom._seconds)
        for k in ("MempoolTimeoutSoft", "MempoolTimeoutHard", "MempoolTimeoutCapacity")
    )
    if all(t is not None for t in timeouts):
        soft, hard, capacity = timeouts
    elif all(t is None for t in timeouts):
        soft, hard, capacity = 1.0, 1.5, 5.0
    else:
        raise NodeConfigurationError(
            "mempool timeouts (Soft, Hard, Capacity) must be all set or all unset"
        )
    capacity_override = _get(mempool, "Mempool", "CapacityBytesOverride", pom._int, 0, 2**64 - 1)

    # LocalConnections: the command line's socket path and gRPC switch win.
    socket_path = args.socket_path or _get(lcc, "LocalConnections", "SocketPath", pom._str)
    enable_grpc = (
        args.grpc_enable
        if args.grpc_enable is not None
        else _require(lcc, "LocalConnections", "EnableGrpc", pom._bool)
    )

    # Storage, Consensus, Protocol
    db_path = args.database_paths or _require(storage, "Storage", "DatabasePath", _database_paths)
    ledger_db_v = storage.get("LedgerDB") or {}
    if not isinstance(ledger_db_v, dict):
        raise NodeConfigurationError("Storage: LedgerDB: expected an object")
    consensus_mode = _require(consensus, "Consensus", "ConsensusMode", pom._enum, ConsensusMode)
    if (
        consensus.get("LowLevelGenesisOptions") is not None
        and consensus_mode is not ConsensusMode.GENESIS_MODE
    ):
        raise NodeConfigurationError(
            "Consensus: LowLevelGenesisOptions is only valid when ConsensusMode is GenesisMode"
        )
    start_non_producing = (
        args.start_as_non_producing_node
        if args.start_as_non_producing_node is not None
        else _require(protocol, "Protocol", "StartAsNonProducingNode", pom._bool)
    )

    accepted_v = n("AcceptedConnectionsLimit", lambda k, v: v)
    if not isinstance(accepted_v, dict):
        raise NodeConfigurationError("Network: AcceptedConnectionsLimit: expected an object")
    accepted = AcceptedConnectionsLimit(
        _require(accepted_v, "AcceptedConnectionsLimit", "HardLimit", pom._int, 0, 2**32 - 1),
        _require(accepted_v, "AcceptedConnectionsLimit", "SoftLimit", pom._int, 0, 2**32 - 1),
        _require(accepted_v, "AcceptedConnectionsLimit", "Delay", pom._seconds),
    )
    deadline = tuple(
        _get(net, "Network", f"DeadlineTargetNumberOf{k}", pom._int) for k in pom._TARGET_KEYS
    )
    sync = tuple(n(f"SyncTargetNumberOf{k}") for k in pom._TARGET_KEYS)

    # defaultConfigChecks (cardano-config Configuration.hs:256-330)
    violations = []
    if enable_grpc and socket_path is None:
        violations.append(
            "Enabling the gRPC endpoint requires a node socket path: the gRPC server serves "
            "every request over the node-to-client socket, so it needs one whichever endpoint "
            "it listens on"
        )
    if accepted.soft_limit > accepted.hard_limit:
        violations.append(
            "AcceptedConnectionsLimit's SoftLimit must be no greater than its HardLimit: the "
            "node starts delaying new connections at the soft limit and refuses them at the hard one"
        )
    for group, targets in (("Deadline", deadline), ("Sync", sync)):
        if all(t is not None for t in targets) and not pom.sane_peer_selection_targets(targets):
            violations.append(
                f"the {group} peer targets must be ones ouroboros-network accepts (known >= "
                "established >= active >= 0, root <= known, the same among the big ledger "
                "peers, and active, established, known no greater than 100, 1000, 10000)"
            )
    if violations:
        raise NodeConfigurationError(
            "\n".join(["The configuration is inconsistent:", *(f"  - {v}" for v in violations)])
        )

    # cardanoConfigToPartialNodeConfiguration (Adapter.hs:105-296)
    def era_cfg(cls: Any, g: tuple[str, bytes]) -> Any:
        return cls(os.path.join(root, g[0]), g[1])

    def epoch(era: str) -> int | None:
        return _get(testing, "Testing", f"Test{era}HardForkAtEpoch", pom._int)

    def version(era: str) -> int | None:
        return _get(testing, "Testing", f"Test{era}HardForkAtVersion", pom._int)

    checkpoints_file = _get(protocol, "Protocol", "CheckpointsFile", pom._str)
    checkpoints_hash = _get(protocol, "Protocol", "CheckpointsFileHash", pom._hash)
    if checkpoints_file is None and checkpoints_hash is not None:
        checkpoints_hash = None  # optionalHashedFileObjectCodec drops a lone hash
    npc = NodeProtocolConfigurationCardano(
        byron=NodeByronProtocolConfiguration(
            genesis_file=os.path.join(root, byron[0]),
            genesis_file_hash=byron[1],
            req_network_magic=_require(
                protocol, "Protocol", "RequiresNetworkMagic", pom._enum, RequiresNetworkMagic
            ),
            pbft_signature_thresh=None,
            supported_protocol_version_major=1,
            supported_protocol_version_minor=0,
            supported_protocol_version_alt=0,
        ),
        shelley=era_cfg(NodeShelleyProtocolConfiguration, shelley_g),
        alonzo=era_cfg(NodeAlonzoProtocolConfiguration, alonzo_g),
        conway=era_cfg(NodeConwayProtocolConfiguration, conway_g),
        dijkstra=None
        if dijkstra_g is None
        else era_cfg(NodeDijkstraProtocolConfiguration, dijkstra_g),
        hard_fork=NodeHardForkProtocolConfiguration(
            experimental_hard_forks_enabled=experimental,
            test_shelley_hard_fork_at_epoch=epoch("Shelley"),
            test_shelley_hard_fork_at_version=version("Shelley"),
            test_allegra_hard_fork_at_epoch=epoch("Allegra"),
            test_allegra_hard_fork_at_version=version("Allegra"),
            test_mary_hard_fork_at_epoch=epoch("Mary"),
            test_mary_hard_fork_at_version=version("Mary"),
            test_alonzo_hard_fork_at_epoch=epoch("Alonzo"),
            test_alonzo_hard_fork_at_version=version("Alonzo"),
            test_babbage_hard_fork_at_epoch=epoch("Babbage"),
            test_babbage_hard_fork_at_version=version("Babbage"),
            test_conway_hard_fork_at_epoch=epoch("Conway"),
            test_conway_hard_fork_at_version=version("Conway"),
            test_dijkstra_hard_fork_at_epoch=epoch("Dijkstra"),
            test_dijkstra_hard_fork_at_version=version("Dijkstra"),
        ),
        checkpoints=NodeCheckpointsConfiguration(
            None if checkpoints_file is None else os.path.join(root, checkpoints_file),
            checkpoints_hash,
        ),
    )

    qbs = _get(ledger_db_v, "LedgerDB", "QueryBatchSize", pom._int)
    partial: dict[str, Any] = {
        **pom.DEFAULT_PARTIAL,
        "config_file": args.config_file,
        "topology_file": args.topology_file,
        "validate_db": args.validate_db,
        "start_as_non_producing_node": start_non_producing,
        "protocol_config": npc,
        "protocol_files": pom.protocol_filepaths(args),
        "experimental_protocols_enabled": n("ExperimentalProtocolsEnabled", pom._bool),
        "mempool_timeout_soft": soft,
        "mempool_timeout_hard": hard,
        "mempool_timeout_capacity": capacity,
        "min_big_ledger_peers_for_trusted_state": n("MinBigLedgerPeersForTrustedState"),
        **{f"sync_target_of_{f}": v for f, v in zip(pom._TARGET_FIELDS, sync, strict=True)},
        "database_file": db_path,
        "diffusion_mode": n("DiffusionMode", _diffusion_mode),
        "max_concurrency_bulk_sync": n("MaxConcurrencyBulkSync"),
        "max_concurrency_deadline": n("MaxConcurrencyDeadline"),
        "protocol_idle_timeout": n("ProtocolIdleTimeout", pom._seconds),
        "time_wait_timeout": n("TimeWaitTimeout", pom._seconds),
        "egress_poll_interval": n("EgressPollInterval", pom._seconds),
        "chain_sync_idle_timeout": n("ChainSyncIdleTimeout", pom._seconds),
        "tx_submission_init_delay": n("TxSubmissionInitDelay", pom._seconds),
        "accepted_connections_limit": accepted,
        "consensus_mode": consensus_mode,
        "shutdown_config": ShutdownConfig(
            args.shutdown_ipc, args.shutdown_on if args.shutdown_on is not None else NoShutdown()
        ),
        "responder_core_affinity_policy": n(
            "ResponderCoreAffinityPolicy", pom._enum, ResponderCoreAffinityPolicy
        ),
        "tx_submission_logic_version": n(
            "TxSubmissionLogicVersion", pom._tx_submission_logic_version
        ),
        # CardanoConfigAdapter.hs:183-186: GenesisMode's flags, else the defaults
        # (which makeNodeConfiguration then ignores). cardano-config's decoder of
        # the object is assumed to be Orphans.hs:49-59's (Q7, genesis-mode page).
        "genesis_config_flags": _get(
            consensus, "Consensus", "LowLevelGenesisOptions", pom.genesis_config_flags
        )
        or pom.DEFAULT_PARTIAL["genesis_config_flags"],
        "socket_config": SocketConfig(args.host_addr, args.host_ipv6_addr, args.port, socket_path),
        "rpc_enabled": enable_grpc,
        "ledger_db_config": LedgerDbConfiguration(
            _snapshot_policy("LedgerDB", ledger_db_v),
            "DefaultQueryBatchSize" if qbs is None else qbs,
            _backend("LedgerDB", ledger_db_v),
            (),
        ),
    }
    for f, v in zip(pom._TARGET_FIELDS, deadline, strict=True):
        if v is not None:
            partial[f"deadline_target_of_{f}"] = v
    peer_sharing = _get(net, "Network", "PeerSharing", pom._bool)
    if peer_sharing is not None:
        partial["peer_sharing"] = peer_sharing
    if capacity_override is not None:
        # ``ByteSize32 . fromIntegral``: a Word64 narrowed to Word32.
        partial["maybe_mempool_capacity_override"] = capacity_override % 2**32
    if args.tracer_socket is not None:
        partial["trace_forward_socket"] = args.tracer_socket
    if args.grpc_flags:
        partial["rpc_endpoint"] = {"cli_flags": args.grpc_flags}
    try:
        return pom.make_node_configuration(partial)
    except ValueError as exc:
        raise NodeConfigurationError(str(exc)) from exc
