"""The legacy (flat) ``config.json`` dialect and ``makeNodeConfiguration``.

Haskell: ``Cardano.Node.Configuration.POM``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Configuration/POM.hs, cited
as ``POM.hs``). A ``PartialNodeConfiguration`` is a record of ``Last`` fields;
here it is a ``dict`` holding only the fields that are set (``Last (Just x)``),
so ``a <> b`` is ``{**a, **b}``. The RPC record's fields are ``Last`` one by
one, so they are kept as two separate keys.

* :func:`parse_partial` is ``instance FromJSON PartialNodeConfiguration``
  (POM.hs:324-762) followed by ``adjustFilePaths`` (POM.hs:315-319,
  Types.hs:446-510): genesis, checkpoints and socket paths become relative to
  the configuration file's directory; ``DatabasePath`` does not.
* :data:`DEFAULT_PARTIAL` is ``defaultPartialNodeConfiguration`` (POM.hs:764-846).
* :func:`cli_partial` is ``nodeRunParser``'s record (Parsers.hs:91-167).
* :func:`make_node_configuration` is ``makeNodeConfiguration`` (POM.hs:854-1049).
* :func:`genesis_config_flags` is ``instance FromJSON GenesisConfigFlags``
  (cardano-node ``Cardano/Node/Orphans.hs:49-59``), the ``LowLevelGenesisOptions``
  object (M7.3.19a).
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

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
    ProtocolFilepaths,
    RequiresNetworkMagic,
    ResponderCoreAffinityPolicy,
    ShutdownConfig,
    SocketConfig,
    V2InMemory,
    has_protocol_file,
)
from vibe.cardano.node.genesis_config import (
    DEFAULT_GENESIS_CONFIG_FLAGS,
    GenesisConfigFlags,
    mk_genesis_config,
)
from vibe.cardano.node.parsers import RunArgs

__all__ = [
    "DEFAULT_PARTIAL",
    "DEFAULT_SNAPSHOT_POLICY",
    "ConfigParseError",
    "cli_partial",
    "deadline_targets",
    "genesis_config_flags",
    "make_node_configuration",
    "parse_partial",
    "sane_peer_selection_targets",
]

type Partial = dict[str, Any]


class ConfigParseError(ValueError):
    """``config.json`` does not parse (aeson ``fail``/type mismatch)."""


# ---------------------------------------------------------------------------
# Defaults (POM.hs:764-846 and the ouroboros-network values they name)
# ---------------------------------------------------------------------------

DEFAULT_SNAPSHOT_POLICY: dict[str, Any] = {
    "interval": "DefaultSnapshotInterval",
    "offset": 0,
    "rate_limit": 600.0,
    "delay_range": (300.0, 21600.0),
    "num_of_disk_snapshots": 2,
}
"""``defaultSnapshotPolicyArgs = mithrilSnapshotPolicyArgs``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:658-692). ``SnapshotPolicyArgs``
is opaque in the contract until the LedgerDB contract lands; it is this dict.
``interval`` is ``"DefaultSnapshotInterval"`` or a requested slot count.
"""

_DEFAULT_SYNC_TARGETS = (0, 150, 10, 5, 100, 40, 30)
"""``Cardano.defaultSyncTargets`` (vendor/ouroboros-network/cardano-diffusion/lib/
Cardano/Network/Diffusion/Configuration.hs:55-64): root, known, established,
active, known big-ledger, established big-ledger, active big-ledger.
"""

_TARGET_KEYS = (
    "RootPeers",
    "KnownPeers",
    "EstablishedPeers",
    "ActivePeers",
    "KnownBigLedgerPeers",
    "EstablishedBigLedgerPeers",
    "ActiveBigLedgerPeers",
)
_TARGET_FIELDS = (
    "root_peers",
    "known_peers",
    "established_peers",
    "active_peers",
    "known_big_ledger_peers",
    "established_big_ledger_peers",
    "active_big_ledger_peers",
)


def deadline_targets(block_producer: bool) -> tuple[int, ...]:
    """``Ouroboros.defaultDeadlineTargets`` (vendor/ouroboros-network/
    ouroboros-network/lib/Ouroboros/Network/Diffusion/Configuration.hs:64-77).
    """
    return (100 if block_producer else 60, 100 if block_producer else 150, 30, 20, 15, 10, 5)


DEFAULT_PARTIAL: Partial = {
    "config_file": "configuration/cardano/mainnet-config.json",
    "database_file": OnePathForAllDbs("mainnet/db/"),
    "socket_config": SocketConfig(None, None, None, None),
    "diffusion_mode": DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE,
    "experimental_protocols_enabled": False,
    "topology_file": "configuration/cardano/mainnet-topology.json",
    "protocol_files": ProtocolFilepaths(None, None, None, None, None, None),
    "validate_db": False,
    "shutdown_config": ShutdownConfig(None, None),
    "start_as_non_producing_node": False,
    "max_concurrency_bulk_sync": 1,
    "max_concurrency_deadline": 1,
    "ledger_db_config": LedgerDbConfiguration(
        dict(DEFAULT_SNAPSHOT_POLICY), "DefaultQueryBatchSize", V2InMemory(), ()
    ),
    "protocol_idle_timeout": 5.0,  # ConnectionManager/Core.hs:279-280
    "time_wait_timeout": 60.0,  # ConnectionManager/Core.hs:273-274
    "egress_poll_interval": 0.0,  # Diffusion/Configuration.hs:115-116
    "accepted_connections_limit": AcceptedConnectionsLimit(512, 384, 5.0),
    "chain_sync_idle_timeout": 3373.0,  # cardano-diffusion Configuration.hs:80-81
    **{
        f"sync_target_of_{f}": v
        for f, v in zip(_TARGET_FIELDS, _DEFAULT_SYNC_TARGETS, strict=True)
    },
    "min_big_ledger_peers_for_trusted_state": 5,
    "consensus_mode": ConsensusMode.PRAOS_MODE,
    "genesis_config_flags": DEFAULT_GENESIS_CONFIG_FLAGS,
    "responder_core_affinity_policy": ResponderCoreAffinityPolicy.NO_RESPONDER_CORE_AFFINITY,
    "tx_submission_logic_version": "TxSubmissionLogicV1",
    "tx_submission_init_delay": 60.0,  # TxSubmission/Inbound/V2/Types.hs:856-857
}
"""``defaultPartialNodeConfiguration`` (POM.hs:764-846)."""


# ---------------------------------------------------------------------------
# JSON value readers (aeson's instances, loosely: type errors are fatal)
# ---------------------------------------------------------------------------


def _bool(key: str, v: Any) -> bool:
    if not isinstance(v, bool):
        raise ConfigParseError(f"{key}: expected Bool, but encountered {type(v).__name__}")
    return v


def _int(key: str, v: Any, lo: int = 0, hi: int | None = None) -> int:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int):
        raise ConfigParseError(f"{key}: expected an integer, but encountered {v!r}")
    if v < lo or (hi is not None and v > hi):
        raise ConfigParseError(f"{key}: {v} is out of range")
    return v


def _seconds(key: str, v: Any) -> float:
    """``DiffTime``'s ``FromJSON``: any JSON number, in seconds."""
    if isinstance(v, bool) or not isinstance(v, int | float):
        raise ConfigParseError(f"{key}: expected a number of seconds, but encountered {v!r}")
    return float(v)


def _str(key: str, v: Any) -> str:
    if not isinstance(v, str):
        raise ConfigParseError(f"{key}: expected String, but encountered {v!r}")
    return v


def _hash(key: str, v: Any) -> bytes:
    """``GenesisHash``/``CheckpointsHash`` ``FromJSON``: a 32-byte hex string."""
    text = _str(key, v)
    try:
        raw = bytes.fromhex(text)
    except ValueError:
        raise ConfigParseError(f"{key}: not a hex-encoded hash: {text!r}") from None
    if len(raw) != 32:
        raise ConfigParseError(f"{key}: expected a 32-byte hash, got {len(raw)} bytes")
    return raw


def _enum[E](key: str, v: Any, enum_type: type[E]) -> E:
    text = _str(key, v)
    for member in enum_type:  # type: ignore[attr-defined]
        if member.value == text:
            return member
    raise ConfigParseError(f"{key}: unknown value {text!r}")


def _opt(o: Mapping[str, Any], key: str) -> Any:
    """Aeson ``.:?``: a missing key and ``null`` are both ``Nothing``."""
    return o.get(key)


def _diffusion_mode(v: Any) -> DiffusionMode:
    """``FromJSON NodeDiffusionMode`` (Types.hs:158-166)."""
    match v:
        case "InitiatorOnly":
            return DiffusionMode.INITIATOR_ONLY_DIFFUSION_MODE
        case "InitiatorAndResponder":
            return DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE
    raise ConfigParseError(
        "Parsing NodeDiffusionMode failed: can be either 'InitiatorOnly' or 'InitiatorAndResponder'"
    )


def _tx_submission_logic_version(_key: str, v: Any) -> str:
    """``FromJSON TxSubmissionLogicVersion`` (vendor/ouroboros-network/ouroboros-network/
    orphan-instances/Ouroboros/Network/OrphanInstances.hs:107-111).
    """
    if v not in ("TxSubmissionLogicV1", "TxSubmissionLogicV2"):
        raise ConfigParseError("Invalid JSON for TxSubmissionLogicVersion")
    return v


def _integer(key: str, v: Any) -> int:
    """The ``FromJSON Integer`` of aeson: any integral JSON number, negative ones included."""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if isinstance(v, bool) or not isinstance(v, int):
        raise ConfigParseError(f"{key}: expected an integer, but encountered {v!r}")
    return v


def _diff_time(key: str, v: Any) -> int:
    """The ``FromJSON DiffTime`` of aeson: a JSON number of seconds, as picoseconds.

    ``realToFrac`` into ``DiffTime``'s ``Pico`` floors to whole picoseconds. A
    JSON fraction reaches Python as a ``float``; its shortest ``repr`` is the
    decimal written in the file (for up to 15 significant digits), and that
    decimal is converted exactly. ``Infinity`` and ``NaN`` (which Python's
    ``json`` and YAML's ``.inf``/``.nan`` produce) are no ``Scientific``, so
    they fail the parse as any other non-number does.
    """
    if (
        isinstance(v, bool)
        or not isinstance(v, int | float)
        or (isinstance(v, float) and not math.isfinite(v))
    ):
        raise ConfigParseError(f"{key}: expected a number of seconds, but encountered {v!r}")
    seconds = Fraction(v) if isinstance(v, int) else Fraction(repr(v))
    return (seconds * 10**12).__floor__()


def genesis_config_flags(key: str, v: Any) -> GenesisConfigFlags:
    """The ``LowLevelGenesisOptions`` object, every key optional.

    Haskell: ``instance FromJSON GenesisConfigFlags`` (cardano-node
    ``cardano-node/src/Cardano/Node/Orphans.hs:49-59``): ``EnableCSJ``,
    ``EnableLoEAndGDD`` and ``EnableLoP`` are ``.:? ... .!= True`` (a missing key
    and ``null`` are ``True``); ``BlockFetchGracePeriod`` and ``GDDRateLimit``
    are ``DiffTime`` seconds, ``BucketCapacity`` and ``BucketRate`` are
    ``Integer``, ``CSJJumpSize`` is ``SlotNo`` (a ``Word64``). Unknown keys are
    ignored, as aeson's ``withObject`` does.

    The envelope dialect reaches the same type through cardano-config's own
    decoder and ``fromCfgGenesisFlags`` (``CardanoConfigAdapter.hs:282-295``).
    cardano-config is not vendored, so :mod:`vibe.cardano.node.cardano_config`
    applies this parser there too: open question Q7 on the Genesis design page
    (``docs/development/genesis-mode.md``) measures the 11.2.4 binary to confirm it.
    """
    if not isinstance(v, dict):
        raise ConfigParseError(
            f"{key}: parsing GenesisConfigFlags failed, expected Object, but encountered "
            f"{type(v).__name__}"
        )

    def flag(name: str) -> bool:
        x = _opt(v, name)
        return True if x is None else _bool(f"{key}.{name}", x)

    def opt[T](name: str, reader: Any) -> T | None:
        x = _opt(v, name)
        return None if x is None else reader(f"{key}.{name}", x)

    return GenesisConfigFlags(
        enable_csj=flag("EnableCSJ"),
        enable_loe_and_gdd=flag("EnableLoEAndGDD"),
        enable_lop=flag("EnableLoP"),
        block_fetch_grace_period=opt("BlockFetchGracePeriod", _diff_time),
        bucket_capacity=opt("BucketCapacity", _integer),
        bucket_rate=opt("BucketRate", _integer),
        csj_jump_size=opt("CSJJumpSize", lambda k, x: _int(k, x, 0, 2**64 - 1)),
        gdd_rate_limit=opt("GDDRateLimit", _diff_time),
    )


def _renamed_flag(o: Mapping[str, Any], key: str, old: str) -> bool | None:
    """A boolean key with a deprecated name; the old name must agree (POM.hs:334-344)."""
    value = _opt(o, key)
    old_value = _opt(o, old)
    if old_value is not None and old_value != value:
        raise ConfigParseError(f"{old} has been renamed to {key} in the configuration file")
    return None if value is None else _bool(key, value)


# ---------------------------------------------------------------------------
# parseJSON PartialNodeConfiguration
# ---------------------------------------------------------------------------


def _genesis_file(o: Mapping[str, Any], primary: str) -> str:
    """``parseByronProtocol``/``parseShelleyProtocol`` file choice (POM.hs:583-593, 613-623)."""
    p, s = _opt(o, primary), _opt(o, "GenesisFile")
    if p is not None and s is None:
        return _str(primary, p)
    if p is None and s is not None:
        return _str("GenesisFile", s)
    if p is None:
        raise ConfigParseError(f"Missing required field, either {primary} or GenesisFile")
    # Haskell's message has no space between the two halves.
    raise ConfigParseError(f"Specify either {primary}or GenesisFile, but not both")


def _required(o: Mapping[str, Any], key: str) -> Any:
    if key not in o:
        raise ConfigParseError(f'key "{key}" not found')
    return o[key]


def _opt_hash(o: Mapping[str, Any], key: str) -> bytes | None:
    v = _opt(o, key)
    return None if v is None else _hash(key, v)


def _hard_fork(o: Mapping[str, Any]) -> NodeHardForkProtocolConfiguration:
    """``parseHardForkProtocol`` (POM.hs:655-713)."""
    experimental = bool(
        _renamed_flag(o, "ExperimentalHardForksEnabled", "TestEnableDevelopmentHardForkEras")
    )

    def at(era: str, kind: str) -> int | None:
        key = f"Test{era}HardForkAt{kind}"
        v = _opt(o, key)
        return None if v is None else _int(key, v)

    dijkstra = (
        (at("Dijkstra", "Epoch"), at("Dijkstra", "Version")) if experimental else (None, None)
    )
    return NodeHardForkProtocolConfiguration(
        experimental_hard_forks_enabled=experimental,
        test_shelley_hard_fork_at_epoch=at("Shelley", "Epoch"),
        test_shelley_hard_fork_at_version=at("Shelley", "Version"),
        test_allegra_hard_fork_at_epoch=at("Allegra", "Epoch"),
        test_allegra_hard_fork_at_version=at("Allegra", "Version"),
        test_mary_hard_fork_at_epoch=at("Mary", "Epoch"),
        test_mary_hard_fork_at_version=at("Mary", "Version"),
        test_alonzo_hard_fork_at_epoch=at("Alonzo", "Epoch"),
        test_alonzo_hard_fork_at_version=at("Alonzo", "Version"),
        test_babbage_hard_fork_at_epoch=at("Babbage", "Epoch"),
        test_babbage_hard_fork_at_version=at("Babbage", "Version"),
        test_conway_hard_fork_at_epoch=at("Conway", "Epoch"),
        test_conway_hard_fork_at_version=at("Conway", "Version"),
        test_dijkstra_hard_fork_at_epoch=dijkstra[0],
        test_dijkstra_hard_fork_at_version=dijkstra[1],
    )


def _protocol_config(o: Mapping[str, Any]) -> NodeProtocolConfigurationCardano:
    """The ``CardanoProtocol`` branch of ``parseJSON`` (POM.hs:349-363)."""
    protocol = _opt(o, "Protocol")
    if protocol is not None and protocol != "Cardano":
        # FromJSON Protocol (Protocol/Types.hs:38-42)
        raise ConfigParseError(f'Parsing of Protocol failed. "{protocol}" is not a valid protocol')
    hfp = _hard_fork(o)
    rnm = _opt(o, "RequiresNetworkMagic")
    byron = NodeByronProtocolConfiguration(
        genesis_file=_genesis_file(o, "ByronGenesisFile"),
        genesis_file_hash=_opt_hash(o, "ByronGenesisHash"),
        req_network_magic=RequiresNetworkMagic.REQUIRES_NO_MAGIC
        if rnm is None
        else _enum("RequiresNetworkMagic", rnm, RequiresNetworkMagic),
        pbft_signature_thresh=None
        if _opt(o, "PBftSignatureThreshold") is None
        else _seconds("PBftSignatureThreshold", o["PBftSignatureThreshold"]),
        supported_protocol_version_major=_int(
            "LastKnownBlockVersion-Major", _required(o, "LastKnownBlockVersion-Major")
        ),
        supported_protocol_version_minor=_int(
            "LastKnownBlockVersion-Minor", _required(o, "LastKnownBlockVersion-Minor")
        ),
        # ``v .: "LastKnownBlockVersion-Alt" .!= 0``: the key is required, ``null`` is 0.
        supported_protocol_version_alt=_int(
            "LastKnownBlockVersion-Alt", _required(o, "LastKnownBlockVersion-Alt") or 0
        ),
    )
    shelley = NodeShelleyProtocolConfiguration(
        _genesis_file(o, "ShelleyGenesisFile"), _opt_hash(o, "ShelleyGenesisHash")
    )
    alonzo = NodeAlonzoProtocolConfiguration(
        _str("AlonzoGenesisFile", _required(o, "AlonzoGenesisFile")),
        _opt_hash(o, "AlonzoGenesisHash"),
    )
    conway = NodeConwayProtocolConfiguration(
        _str("ConwayGenesisFile", _required(o, "ConwayGenesisFile")),
        _opt_hash(o, "ConwayGenesisHash"),
    )
    dijkstra = None
    if hfp.experimental_hard_forks_enabled:
        dijkstra = NodeDijkstraProtocolConfiguration(
            _str("DijkstraGenesisFile", _required(o, "DijkstraGenesisFile")),
            _opt_hash(o, "DijkstraGenesisHash"),
        )
    cp_file = _opt(o, "CheckpointsFile")
    checkpoints = NodeCheckpointsConfiguration(
        None if cp_file is None else _str("CheckpointsFile", cp_file),
        _opt_hash(o, "CheckpointsFileHash"),
    )
    return NodeProtocolConfigurationCardano(
        byron, shelley, alonzo, conway, dijkstra, hfp, checkpoints
    )


def _snapshot_interval(o: Mapping[str, Any]) -> int | None:
    v = _opt(o, "SnapshotInterval")
    if v is None:
        return None
    if isinstance(v, int | float) and not isinstance(v, bool) and v <= 0:
        raise ConfigParseError(f"Non-positive SnapshotInterval: Just {v}")
    return _int("SnapshotInterval", v, lo=1)


def _ledger_db(o: Mapping[str, Any]) -> LedgerDbConfiguration:
    """``parseLedgerDbConfig`` (POM.hs:491-581)."""
    top_interval = _snapshot_interval(o)
    top_num = _opt(o, "NumOfDiskSnapshots")
    top_num = None if top_num is None else _int("NumOfDiskSnapshots", top_num)
    deprecated = tuple(
        name
        for value, name in ((top_interval, "SnapshotInterval"), (top_num, "NumOfDiskSnapshots"))
        if value is not None
    )
    ledger_db = _opt(o, "LedgerDB")
    if ledger_db is None:
        policy = dict(DEFAULT_SNAPSHOT_POLICY)
        if top_interval is not None:
            policy["interval"] = top_interval
        if top_num is not None:
            policy["num_of_disk_snapshots"] = top_num
        return LedgerDbConfiguration(policy, "DefaultQueryBatchSize", V2InMemory(), deprecated)
    if not isinstance(ledger_db, dict):
        raise ConfigParseError("LedgerDB: expected Object")

    def snapshot_opts(s: Mapping[str, Any]) -> dict[str, Any]:
        interval = _snapshot_interval(s)
        num = _opt(s, "NumOfDiskSnapshots")
        policy = dict(DEFAULT_SNAPSHOT_POLICY)
        policy["interval"] = (
            interval if interval is not None else top_interval or policy["interval"]
        )
        num = _int("NumOfDiskSnapshots", num) if num is not None else top_num
        if num is not None:
            policy["num_of_disk_snapshots"] = num
        if _opt(s, "SlotOffset") is not None:
            policy["offset"] = _int("SlotOffset", s["SlotOffset"])
        if _opt(s, "RateLimit") is not None:
            policy["rate_limit"] = float(_int("RateLimit", s["RateLimit"]))
        lo, hi = _opt(s, "MinDelay"), _opt(s, "MaxDelay")
        if lo is not None and hi is not None:
            lo, hi = _int("MinDelay", lo), _int("MaxDelay", hi)
            if lo > hi:
                raise ConfigParseError(
                    f"Invalid ledger snapshot delay range, MinDelay > MaxDelay: {lo} > {hi}"
                )
            policy["delay_range"] = (float(lo), float(hi))
        return policy

    qsize = _opt(ledger_db, "QueryBatchSize")
    query_batch_size: Any = (
        "DefaultQueryBatchSize" if qsize is None else _int("QueryBatchSize", qsize)
    )
    backend = _opt(ledger_db, "Backend") or "V2InMemory"
    selector: V2InMemory | V2LSM
    if backend == "V2InMemory":
        selector = V2InMemory()
    elif backend == "V2LSM":
        lsm_path, lsm_export = _opt(ledger_db, "LSMDatabasePath"), _opt(ledger_db, "LSMExportPath")
        selector = V2LSM(
            None if lsm_path is None else _str("LSMDatabasePath", lsm_path),
            None if lsm_export is None else _str("LSMExportPath", lsm_export),
        )
    else:
        raise ConfigParseError(f"Malformed LedgerDB Backend: {backend}")

    snapshots = _opt(ledger_db, "Snapshots")
    if snapshots is None:
        policy = snapshot_opts(ledger_db)
    else:
        shadowed = [
            k
            for k in (
                "SnapshotInterval",
                "NumOfDiskSnapshots",
                "SlotOffset",
                "RateLimit",
                "MinDelay",
                "MaxDelay",
            )
            if _opt(ledger_db, k) is not None
        ]
        if shadowed:
            raise ConfigParseError(
                f"Snapshot options {shadowed!r} are set directly under `LedgerDB`, but a "
                "`LedgerDB.Snapshots` block is also present. Only the latter is read. Move "
                "them into `LedgerDB.Snapshots`."
            )
        if isinstance(snapshots, str):
            if snapshots != "Mithril":
                raise ConfigParseError(
                    f"Unknown named ledger snapshot policy: {snapshots}. Expected "
                    '"Mithril" or an object with snapshot options.'
                )
            policy = dict(DEFAULT_SNAPSHOT_POLICY)
        elif isinstance(snapshots, dict):
            policy = snapshot_opts(snapshots)
        else:
            raise ConfigParseError("Snapshots: expected Object")
    return LedgerDbConfiguration(policy, query_batch_size, selector, deprecated)


def _database_paths(v: Any) -> OnePathForAllDbs | MultipleDbPaths:
    """``FromJSON NodeDatabasePaths`` (Orphans.hs:36-44)."""
    if isinstance(v, str):
        return OnePathForAllDbs(v)
    if isinstance(v, dict):
        return MultipleDbPaths(
            _str("ImmutableDbPath", _required(v, "ImmutableDbPath")),
            _str("VolatileDbPath", _required(v, "VolatileDbPath")),
        )
    raise ConfigParseError("NodeDatabasePaths must be an object or a string")


def _accepted_connections_limit(v: Any) -> AcceptedConnectionsLimit:
    """``FromJSON AcceptedConnectionsLimit`` (vendor/ouroboros-network/
    ouroboros-network/orphan-instances/Ouroboros/Network/OrphanInstances.hs).
    """
    if not isinstance(v, dict):
        raise ConfigParseError("AcceptedConnectionsLimit: expected Object")
    return AcceptedConnectionsLimit(
        _int("hardLimit", _required(v, "hardLimit"), hi=2**32 - 1),
        _int("softLimit", _required(v, "softLimit"), hi=2**32 - 1),
        _seconds("delay", _required(v, "delay")),
    )


def _mempool_capacity_override(v: Any) -> int | None:
    """``parseMempoolCapacityBytesOverride`` (POM.hs:473-485); ``"NoOverride"`` is
    ``NoMempoolCapacityBytesOverride``, kept as the string.
    """
    if v == "NoOverride":
        return "NoOverride"  # type: ignore[return-value]
    if isinstance(v, str):
        raise ConfigParseError(
            "Invalid value for 'MempoolCapacityBytesOverride'.  Expecting byte count or "
            f'NoOverride.  Value was: "{v}"'
        )
    return _int("MempoolCapacityBytesOverride", v, hi=2**32 - 1)


def _rpc(o: Mapping[str, Any]) -> tuple[bool | None, Any]:
    """``parsePartialRpcConfig`` (POM.hs:723-743): the enable flag and the endpoint."""
    enable = _opt(o, "EnableRpc")
    socket, address, port = (
        _opt(o, "RpcSocketPath"),
        _opt(o, "RpcListenAddress"),
        _opt(o, "RpcListenPort"),
    )
    cert, key = _opt(o, "RpcTlsCertificateFile"), _opt(o, "RpcTlsPrivateKeyFile")
    chain = _opt(o, "RpcTlsChainCertificateFiles")
    tls = None
    if cert is not None and key is not None:
        tls = {"certificate": cert, "private_key": key, "chain": chain or []}
    elif cert is None and key is None:
        if chain is not None:
            raise ConfigParseError(
                "RpcTlsChainCertificateFiles requires RpcTlsCertificateFile and "
                "RpcTlsPrivateKeyFile to be set"
            )
    else:
        raise ConfigParseError(
            "RpcTlsCertificateFile and RpcTlsPrivateKeyFile must be set together"
        )
    endpoint: Any = None
    if socket is not None:
        if address is not None:
            raise ConfigParseError("RpcSocketPath and RpcListenAddress are mutually exclusive")
        if port is not None:
            raise ConfigParseError("RpcSocketPath and RpcListenPort are mutually exclusive")
        if tls is not None:
            raise ConfigParseError("RpcSocketPath and TLS configuration are mutually exclusive")
        endpoint = {"unix_socket": socket}
    elif port is None:
        if address is not None:
            raise ConfigParseError("RpcListenAddress requires RpcListenPort to be set")
        if tls is not None:
            raise ConfigParseError("TLS configuration requires RpcListenPort to be set")
    else:
        endpoint = {"address": address, "port": _int("RpcListenPort", port, hi=65535), "tls": tls}
    return (None if enable is None else _bool("EnableRpc", enable)), endpoint


def parse_partial(o: Any, config_file: str) -> Partial:
    """``parseNodeConfigurationFP`` (POM.hs:1064-1069): decode, then make the file
    paths relative to the configuration file's directory.
    """
    if not isinstance(o, dict):
        raise ConfigParseError("PartialNodeConfiguration: expected Object")
    p: Partial = {}

    def put(field: str, key: str, reader: Any) -> None:
        v = _opt(o, key)
        if v is not None:
            p[field] = reader(key, v) if reader is not None else v

    put("start_as_non_producing_node", "StartAsNonProducingNode", _bool)
    socket_path = _opt(o, "SocketPath")
    if socket_path is not None:
        _str("SocketPath", socket_path)
    put("database_file", "DatabasePath", lambda _k, v: _database_paths(v))
    put("diffusion_mode", "DiffusionMode", lambda _k, v: _diffusion_mode(v))
    epe = _renamed_flag(o, "ExperimentalProtocolsEnabled", "TestEnableDevelopmentNetworkProtocols")
    if epe is not None:
        p["experimental_protocols_enabled"] = epe
    put("max_concurrency_bulk_sync", "MaxConcurrencyBulkSync", _int)
    put("max_concurrency_deadline", "MaxConcurrencyDeadline", _int)
    protocol = _protocol_config(o)
    mco = _opt(o, "MempoolCapacityBytesOverride")
    if mco is not None:
        p["maybe_mempool_capacity_override"] = _mempool_capacity_override(mco)
    p["ledger_db_config"] = _ledger_db(o)
    put("protocol_idle_timeout", "ProtocolIdleTimeout", _seconds)
    put("time_wait_timeout", "TimeWaitTimeout", _seconds)
    put("egress_poll_interval", "EgressPollInterval", _seconds)
    put(
        "accepted_connections_limit",
        "AcceptedConnectionsLimit",
        lambda _k, v: _accepted_connections_limit(v),
    )
    for key, field in zip(_TARGET_KEYS, _TARGET_FIELDS, strict=True):
        put(f"deadline_target_of_{field}", f"TargetNumberOf{key}", _int)
        put(f"sync_target_of_{field}", f"SyncTargetNumberOf{key}", _int)
    put("min_big_ledger_peers_for_trusted_state", "MinBigLedgerPeersForTrustedState", _int)
    put("consensus_mode", "ConsensusMode", lambda k, v: _enum(k, v, ConsensusMode))
    put("chain_sync_idle_timeout", "ChainSyncIdleTimeout", _seconds)
    put("mempool_timeout_soft", "MempoolTimeoutSoft", _seconds)
    put("mempool_timeout_hard", "MempoolTimeoutHard", _seconds)
    put("mempool_timeout_capacity", "MempoolTimeoutCapacity", _seconds)
    put("peer_sharing", "PeerSharing", _bool)
    # Parsed (and so checked) in every mode, as POM.hs:409-410 is; only
    # makeNodeConfiguration drops it in PraosMode.
    put("genesis_config_flags", "LowLevelGenesisOptions", genesis_config_flags)
    # ``Last a <> Last b``: the deprecated ForkPolicy wins when both are set.
    put(
        "responder_core_affinity_policy",
        "ResponderCoreAffinityPolicy",
        lambda k, v: _enum(k, v, ResponderCoreAffinityPolicy),
    )
    put(
        "responder_core_affinity_policy",
        "ForkPolicy",
        lambda k, v: _enum(k, v, ResponderCoreAffinityPolicy),
    )
    rpc_enabled, rpc_endpoint = _rpc(o)
    if rpc_enabled is not None:
        p["rpc_enabled"] = rpc_enabled
    if rpc_endpoint is not None:
        p["rpc_endpoint"] = rpc_endpoint
    put("tx_submission_logic_version", "TxSubmissionLogicVersion", _tx_submission_logic_version)
    put("tx_submission_init_delay", "TxSubmissionInitDelay", _seconds)

    # adjustFilePaths (takeDirectory fp </>) (POM.hs:315-319, Types.hs:446-510)
    base = os.path.dirname(config_file)

    def rel(path: str) -> str:
        return os.path.join(base, path)

    p["protocol_config"] = _adjust_protocol(protocol, rel)
    p["socket_config"] = SocketConfig(
        None, None, None, None if socket_path is None else rel(socket_path)
    )
    return p


def _adjust_protocol(
    npc: NodeProtocolConfigurationCardano, rel: Any
) -> NodeProtocolConfigurationCardano:
    from dataclasses import replace

    return replace(
        npc,
        byron=replace(npc.byron, genesis_file=rel(npc.byron.genesis_file)),
        shelley=replace(npc.shelley, genesis_file=rel(npc.shelley.genesis_file)),
        alonzo=replace(npc.alonzo, genesis_file=rel(npc.alonzo.genesis_file)),
        conway=replace(npc.conway, genesis_file=rel(npc.conway.genesis_file)),
        dijkstra=None
        if npc.dijkstra is None
        else replace(npc.dijkstra, genesis_file=rel(npc.dijkstra.genesis_file)),
        checkpoints=replace(
            npc.checkpoints,
            checkpoints_file=None
            if npc.checkpoints.checkpoints_file is None
            else rel(npc.checkpoints.checkpoints_file),
        ),
    )


# ---------------------------------------------------------------------------
# nodeRunParser's PartialNodeConfiguration (Parsers.hs:91-167)
# ---------------------------------------------------------------------------


def protocol_filepaths(args: RunArgs) -> ProtocolFilepaths:
    """``credentialsToProtocolFilepaths`` (CardanoConfigAdapter.hs:342-355) with
    ``withDeprecatedByronCredentials`` (Parsers.hs:169-176). ``--shelley-bls-key``
    has no slot in ``ProtocolFilepaths``, so it is dropped, as in Haskell.
    """
    return ProtocolFilepaths(
        byron_cert_file=args.byron_delegation_certificate
        or args.deprecated_byron_delegation_certificate,
        byron_key_file=args.byron_signing_key or args.deprecated_byron_signing_key,
        shelley_kes_source=args.shelley_kes,
        shelley_vrf_file=args.shelley_vrf_key,
        shelley_cert_file=args.shelley_operational_certificate,
        shelley_bulk_creds_file=args.bulk_credentials_file,
    )


def cli_partial(args: RunArgs) -> Partial:
    """The partial configuration ``nodeRunParser`` builds from the flags."""
    p: Partial = {
        "socket_config": SocketConfig(
            args.host_addr, args.host_ipv6_addr, args.port, args.socket_path
        ),
        "config_file": args.config_file,
        "topology_file": args.topology_file,
        "protocol_files": protocol_filepaths(args),
        "validate_db": args.validate_db,
        "shutdown_config": ShutdownConfig(
            args.shutdown_ipc, args.shutdown_on if args.shutdown_on is not None else NoShutdown()
        ),
    }
    if args.database_paths is not None:
        p["database_file"] = args.database_paths
    # Last depr <> Last new (Parsers.hs:76-78)
    snpn = args.start_as_non_producing_node or args.deprecated_non_producing_node
    if snpn is not None:
        p["start_as_non_producing_node"] = snpn
    if args.tracer_socket is not None:
        p["trace_forward_socket"] = args.tracer_socket
    if args.mempool_capacity_override is not None:
        p["maybe_mempool_capacity_override"] = args.mempool_capacity_override
    elif args.no_mempool_capacity_override:
        p["maybe_mempool_capacity_override"] = "NoOverride"
    if args.grpc_enable is not None:
        p["rpc_enabled"] = args.grpc_enable
    if args.grpc_flags:
        p["rpc_endpoint"] = {"cli_flags": args.grpc_flags}
    return p


# ---------------------------------------------------------------------------
# makeNodeConfiguration (POM.hs:854-1049)
# ---------------------------------------------------------------------------


def sane_peer_selection_targets(t: tuple[int, ...]) -> bool:
    """``sanePeerSelectionTargets`` (vendor/ouroboros-network/ouroboros-network/lib/
    Ouroboros/Network/PeerSelection/Governor/Types.hs:265-284), on the tuple
    (root, known, established, active, known BLP, established BLP, active BLP).
    """
    root, known, est, act, kblp, eblp, ablp = t
    return (
        0 <= act <= est <= known
        and 0 <= root <= known
        and 0 <= ablp <= eblp <= kblp
        and act <= 100
        and est <= 1000
        and known <= 10000
        and ablp <= 100
        and eblp <= 1000
        and kblp <= 10000
    )


def make_node_configuration(pnc: Partial) -> NodeConfiguration:
    """Resolve a combined partial configuration; ``ValueError`` is Haskell's ``Left``."""

    def need(field: str, message: str) -> Any:
        if field not in pnc:
            raise ValueError(message)
        return pnc[field]

    config_file = need("config_file", "Missing YAML config file")
    topology_file = need("topology_file", "Missing TopologyFile")
    database_file = need("database_file", "Missing DatabaseFile")
    validate_db = need("validate_db", "Missing ValidateDB")
    start_as_non_producing = need("start_as_non_producing_node", "Missing StartAsNonProducingNode")
    protocol_config = need("protocol_config", "Missing ProtocolConfig")
    protocol_files = need("protocol_files", "Missing ProtocolFiles")
    diffusion_mode = need("diffusion_mode", "Missing DiffusionMode")
    shutdown_config = need("shutdown_config", "Missing ShutdownConfig")
    socket_config = need("socket_config", "Missing SocketConfig")

    producer = has_protocol_file(protocol_files)
    deadline_defaults = deadline_targets(producer)
    deadline = tuple(
        pnc.get(f"deadline_target_of_{f}", d)
        for f, d in zip(_TARGET_FIELDS, deadline_defaults, strict=True)
    )
    sync = tuple(
        need(f"sync_target_of_{f}", f"Missing SyncTargetNumberOf{k}")
        for f, k in zip(_TARGET_FIELDS, _TARGET_KEYS, strict=True)
    )
    min_blp = need(
        "min_big_ledger_peers_for_trusted_state", "Missing MinBigLedgerPeersForTrustedState"
    )
    consensus_mode = need("consensus_mode", "Missing ConsensusMode")
    ledger_db_config = need("ledger_db_config", "Missing LedgerDb config")
    protocol_idle_timeout = need("protocol_idle_timeout", "Missing ProtocolIdleTimeout")
    time_wait_timeout = need("time_wait_timeout", "Missing TimeWaitTimeout")
    egress_poll_interval = need("egress_poll_interval", "Missing EgressPollInterval")
    accepted = need("accepted_connections_limit", "Missing AcceptedConnectionsLimit")
    chain_sync_idle_timeout = pnc.get("chain_sync_idle_timeout")

    timeouts = (
        pnc.get("mempool_timeout_soft"),
        pnc.get("mempool_timeout_hard"),
        pnc.get("mempool_timeout_capacity"),
    )
    if all(t is not None for t in timeouts):
        soft, hard, capacity = timeouts
    elif all(t is None for t in timeouts):
        soft, hard, capacity = 1.0, 1.5, 5.0
    else:
        raise ValueError("Mempool timeouts must be either all set or all unset")

    peer_sharing = pnc.get("peer_sharing")
    if peer_sharing is None:
        peer_sharing = not producer

    # POM.hs:957-963: the flags count only in GenesisMode.
    m_genesis_config_flags: GenesisConfigFlags | None = None
    if consensus_mode is ConsensusMode.GENESIS_MODE:
        m_genesis_config_flags = need("genesis_config_flags", "Missing GenesisConfigFlags")
    genesis_config = mk_genesis_config(m_genesis_config_flags)

    affinity = need("responder_core_affinity_policy", "Missing ResponderCoreAffinityPolicy")
    tx_logic = need("tx_submission_logic_version", "Missing TxSubmissionLogicVersion")
    tx_init_delay = need("tx_submission_init_delay", "Missing TxSubmissionInitDelay")

    if not (sane_peer_selection_targets(deadline) and sane_peer_selection_targets(sync)):
        raise ValueError(
            "Invalid peer selection targets. Ensure that targets satisfy the inequalities of "
            "known >= established >= active >= 0for both deadline and sync target groups. The "
            "deadline group target names start with TargetNumber... while the sync group starts "
            "with SyncTarget... "
        )
    experimental = need("experimental_protocols_enabled", "Missing ExperimentalProtocolsEnabled")

    mco = pnc.get("maybe_mempool_capacity_override")
    return NodeConfiguration(
        socket_config=socket_config,
        config_file=config_file,
        topology_file=topology_file,
        database_file=database_file,
        protocol_files=protocol_files,
        validate_db=validate_db,
        shutdown_config=shutdown_config,
        start_as_non_producing_node=start_as_non_producing,
        protocol_config=protocol_config,
        diffusion_mode=diffusion_mode,
        experimental_protocols_enabled=experimental,
        max_concurrency_bulk_sync=pnc.get("max_concurrency_bulk_sync"),
        max_concurrency_deadline=pnc.get("max_concurrency_deadline"),
        trace_forward_socket=pnc.get("trace_forward_socket"),
        maybe_mempool_capacity_override=None if mco == "NoOverride" else mco,
        ledger_db_config=ledger_db_config,
        protocol_idle_timeout=protocol_idle_timeout,
        time_wait_timeout=time_wait_timeout,
        egress_poll_interval=egress_poll_interval,
        chain_sync_idle_timeout=chain_sync_idle_timeout,
        mempool_timeout_soft=soft,
        mempool_timeout_hard=hard,
        mempool_timeout_capacity=capacity,
        accepted_connections_limit=accepted,
        **{f"deadline_target_of_{f}": v for f, v in zip(_TARGET_FIELDS, deadline, strict=True)},
        **{f"sync_target_of_{f}": v for f, v in zip(_TARGET_FIELDS, sync, strict=True)},
        consensus_mode=consensus_mode,
        min_big_ledger_peers_for_trusted_state=min_blp,
        peer_sharing=peer_sharing,
        genesis_config=genesis_config,
        responder_core_affinity_policy=affinity,
        rpc_config={
            "enabled": pnc.get("rpc_enabled", False),
            "endpoint": pnc.get("rpc_endpoint"),
            "node_socket_path": socket_config.socket_path,
        },
        tx_submission_logic_version=tx_logic,
        tx_submission_init_delay=tx_init_delay,
    )
