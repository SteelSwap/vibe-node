"""Resolving the node configuration as ``cardano-node run`` 11.2.4 does.

Legacy dialect: ``Cardano.Node.Configuration.POM`` (parseJSON, defaults,
``makeNodeConfiguration``). Envelope dialect: ``CardanoConfigResolve`` +
cardano-config + ``CardanoConfigAdapter``. The fixture pair
``vendor/cardano-node/cardano-node/test/cardano-config-compare/config/`` is the
one the Haskell suite ``cardano-config-compare`` uses: the same configuration
in the two dialects.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from vibe.cardano.node import pom
from vibe.cardano.node.__main__ import UnsupportedConfiguration, check_supported
from vibe.cardano.node.cardano_config import (
    NodeConfigurationError,
    classify_configuration_file,
    load_configuration_file,
)
from vibe.cardano.node.configuration import (
    MEMPOOL_TIMEOUTS_DEFAULT,
    V2LSM,
    AcceptedConnectionsLimit,
    ConsensusMode,
    DiffusionMode,
    MultipleDbPaths,
    NoShutdown,
    OnePathForAllDbs,
    RequiresNetworkMagic,
    ResponderCoreAffinityPolicy,
    V2InMemory,
    make_node_configuration,
)

ROOT = Path(__file__).resolve().parents[4]
COMPARE = ROOT / "vendor/cardano-node/cardano-node/test/cardano-config-compare/config"
DEVNET_ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"

needs_vendor = pytest.mark.skipif(
    not (COMPARE / "config.json").exists(),
    reason="vendor/cardano-node submodule not checked out",
)


@pytest.fixture
def legacy_dir(tmp_path: Path) -> Path:
    """A copy of the Haskell compare fixture, to edit."""
    if not (COMPARE / "config.json").exists():
        pytest.skip("vendor/cardano-node submodule not checked out")
    for f in COMPARE.iterdir():
        shutil.copy(f, tmp_path / f.name)
    return tmp_path


def _write_legacy(d: Path, **changes: object) -> str:
    cfg = json.loads((d / "config.json").read_text())
    for k, v in changes.items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    path = d / "edited.json"
    path.write_text(json.dumps(cfg))
    return str(path)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------


@needs_vendor
def test_classification_of_the_fixture_pair() -> None:
    """``classifyConfigurationFile`` (CardanoConfigResolve.hs:143-147)."""
    assert (
        classify_configuration_file(load_configuration_file(str(COMPARE / "config.json")))
        == "legacy"
    )
    envelope = load_configuration_file(str(COMPARE / "config-envelope.json"))
    assert classify_configuration_file(envelope) == "envelope"


@needs_vendor
def test_envelope_defeats_pom() -> None:
    """Haskell's ``testEnvelopeDefeatsPom``: POM cannot resolve an envelope."""
    value = load_configuration_file(str(COMPARE / "config-envelope.json"))
    with pytest.raises(ValueError):
        partial = pom.parse_partial(value, str(COMPARE / "config-envelope.json"))
        pom.make_node_configuration({**pom.DEFAULT_PARTIAL, **partial})


@needs_vendor
def test_envelope_resolves_to_the_legacy_configuration() -> None:
    """The two dialects of the fixture resolve alike, except for the documented
    residuals of Haskell's ``cardano-config-compare`` suite: the LedgerDB
    configuration (cardano-config states the 86400-slot interval and a
    QueryBatchSize explicitly) and the Byron supported-version trio, which the
    adapter fixes at 1/0/0 (``adapterGaps``).
    """
    legacy = make_node_configuration(["run", "--config", str(COMPARE / "config.json")])
    envelope = make_node_configuration(["run", "--config", str(COMPARE / "config-envelope.json")])
    differing = {
        f.name
        for f in dataclasses.fields(legacy)
        if getattr(legacy, f.name) != getattr(envelope, f.name)
    }
    assert differing <= {"config_file", "ledger_db_config", "protocol_config"}
    byron_l, byron_e = legacy.protocol_config.byron, envelope.protocol_config.byron
    neutral = {
        "supported_protocol_version_major": 0,
        "supported_protocol_version_minor": 0,
        "supported_protocol_version_alt": 0,
    }
    assert dataclasses.replace(byron_l, **neutral) == dataclasses.replace(byron_e, **neutral)
    assert dataclasses.replace(legacy.protocol_config, byron=byron_e) == envelope.protocol_config
    # The parts of the snapshot policy both state agree.
    pl, pe = (
        legacy.ledger_db_config.snapshot_policy_args,
        envelope.ledger_db_config.snapshot_policy_args,
    )
    assert {k: v for k, v in pl.items() if k != "interval"} == {
        k: v for k, v in pe.items() if k != "interval"
    }
    assert pl["interval"] == "DefaultSnapshotInterval"
    assert pe["interval"] == 86400


@needs_vendor
def test_flagless_port_is_zero_in_both_dialects() -> None:
    """Haskell's ``testFlaglessPortAgrees``: an absent ``--port`` is 0 (ephemeral)."""
    for name in ("config.json", "config-envelope.json"):
        nc = make_node_configuration(["run", "--config", str(COMPARE / name)])
        assert nc.socket_config.node_port_number == 0


# ---------------------------------------------------------------------------
# Legacy dialect (POM)
# ---------------------------------------------------------------------------


def test_legacy_defaults(legacy_dir: Path) -> None:
    """``defaultPartialNodeConfiguration`` (POM.hs:764-846) for a relay."""
    path = _write_legacy(
        legacy_dir,
        TargetNumberOfActivePeers=None,
        TargetNumberOfEstablishedPeers=None,
        TargetNumberOfKnownPeers=None,
        TargetNumberOfRootPeers=None,
    )
    nc = make_node_configuration(["run", "--config", path])
    assert nc.database_file == OnePathForAllDbs("mainnet/db/")
    assert nc.topology_file == "configuration/cardano/mainnet-topology.json"
    assert nc.diffusion_mode is DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE
    assert nc.max_concurrency_bulk_sync == 1
    assert nc.max_concurrency_deadline == 1
    assert (nc.protocol_idle_timeout, nc.time_wait_timeout, nc.egress_poll_interval) == (5, 60, 0)
    assert nc.accepted_connections_limit == AcceptedConnectionsLimit(512, 384, 5.0)
    assert nc.chain_sync_idle_timeout == 3373
    assert (
        nc.mempool_timeout_soft,
        nc.mempool_timeout_hard,
        nc.mempool_timeout_capacity,
    ) == MEMPOOL_TIMEOUTS_DEFAULT
    # Relay deadline targets (defaultDeadlineTargets Relay) and the sync targets.
    assert (
        nc.deadline_target_of_root_peers,
        nc.deadline_target_of_known_peers,
        nc.deadline_target_of_established_peers,
        nc.deadline_target_of_active_peers,
        nc.deadline_target_of_known_big_ledger_peers,
        nc.deadline_target_of_established_big_ledger_peers,
        nc.deadline_target_of_active_big_ledger_peers,
    ) == (60, 150, 30, 20, 15, 10, 5)
    assert (
        nc.sync_target_of_root_peers,
        nc.sync_target_of_known_peers,
        nc.sync_target_of_established_peers,
        nc.sync_target_of_active_peers,
        nc.sync_target_of_known_big_ledger_peers,
        nc.sync_target_of_established_big_ledger_peers,
        nc.sync_target_of_active_big_ledger_peers,
    ) == (0, 150, 10, 5, 100, 40, 30)
    assert nc.min_big_ledger_peers_for_trusted_state == 5
    assert nc.peer_sharing is True  # no credentials
    assert (
        nc.responder_core_affinity_policy is ResponderCoreAffinityPolicy.NO_RESPONDER_CORE_AFFINITY
    )
    assert nc.tx_submission_logic_version == "TxSubmissionLogicV1"
    assert nc.tx_submission_init_delay == 60
    assert nc.shutdown_config.on_sync_limit == NoShutdown()
    assert nc.ledger_db_config.selector_flag == V2InMemory()
    assert nc.ledger_db_config.query_batch_size == "DefaultQueryBatchSize"


def test_legacy_block_producer_defaults(legacy_dir: Path, tmp_path: Path) -> None:
    """With a credential flag: block-producer deadline targets, PeerSharing off."""
    path = _write_legacy(
        legacy_dir,
        TargetNumberOfActivePeers=None,
        TargetNumberOfEstablishedPeers=None,
        TargetNumberOfKnownPeers=None,
        TargetNumberOfRootPeers=None,
    )
    nc = make_node_configuration(["run", "--config", path, "--shelley-vrf-key", "vrf.skey"])
    assert (nc.deadline_target_of_root_peers, nc.deadline_target_of_known_peers) == (100, 100)
    assert nc.peer_sharing is False


def test_legacy_paths_relative_to_config(legacy_dir: Path) -> None:
    """``adjustFilePaths``: genesis paths follow the config file; DatabasePath does not."""
    path = _write_legacy(legacy_dir, DatabasePath="db-here", SocketPath="node.sock")
    nc = make_node_configuration(["run", "--config", path])
    assert nc.protocol_config.shelley.genesis_file == str(legacy_dir / "shelley-genesis.json")
    assert nc.database_file == OnePathForAllDbs("db-here")


def test_legacy_socket_config_is_replaced_by_the_cli_record(legacy_dir: Path) -> None:
    """``pncSocketConfig`` is one ``Last``: the command line's record (always present)
    replaces the file's, so a file ``SocketPath`` is lost without ``--socket-path``.
    """
    path = _write_legacy(legacy_dir, SocketPath="from-file.sock")
    assert make_node_configuration(["run", "--config", path]).socket_config.socket_path is None
    nc = make_node_configuration(["run", "--config", path, "--socket-path", "cli.sock"])
    assert nc.socket_config.socket_path == "cli.sock"


def test_cli_overrides_file(legacy_dir: Path) -> None:
    path = _write_legacy(legacy_dir, DatabasePath="file-db", StartAsNonProducingNode=False)
    nc = make_node_configuration(
        ["run", "--config", path, "--database-path", "cli-db", "--start-as-non-producing-node"]
    )
    assert nc.database_file == OnePathForAllDbs("cli-db")
    assert nc.start_as_non_producing_node is True


@pytest.mark.parametrize(
    "timeouts",
    [
        {"MempoolTimeoutSoft": 2},
        {"MempoolTimeoutHard": 2},
        {"MempoolTimeoutCapacity": 2},
        {"MempoolTimeoutSoft": 2, "MempoolTimeoutHard": 3},
        {"MempoolTimeoutHard": 3, "MempoolTimeoutCapacity": 4},
    ],
)
def test_mempool_timeouts_partial_set_is_an_error(legacy_dir: Path, timeouts: dict) -> None:
    """POM.hs:939-947: a partial set is ``Left``."""
    path = _write_legacy(legacy_dir, **timeouts)
    with pytest.raises(ValueError, match="Mempool timeouts must be either all set or all unset"):
        make_node_configuration(["run", "--config", path])


def test_mempool_timeouts_all_set(legacy_dir: Path) -> None:
    path = _write_legacy(
        legacy_dir, MempoolTimeoutSoft=2, MempoolTimeoutHard=3.5, MempoolTimeoutCapacity=7
    )
    nc = make_node_configuration(["run", "--config", path])
    assert (nc.mempool_timeout_soft, nc.mempool_timeout_hard, nc.mempool_timeout_capacity) == (
        2.0,
        3.5,
        7.0,
    )


def test_mempool_capacity_override(legacy_dir: Path) -> None:
    path = _write_legacy(legacy_dir, MempoolCapacityBytesOverride=4096)
    assert (
        make_node_configuration(["run", "--config", path]).maybe_mempool_capacity_override == 4096
    )
    path = _write_legacy(legacy_dir, MempoolCapacityBytesOverride="NoOverride")
    assert (
        make_node_configuration(["run", "--config", path]).maybe_mempool_capacity_override is None
    )
    path = _write_legacy(legacy_dir, MempoolCapacityBytesOverride="lots")
    with pytest.raises(ValueError, match="Expecting byte count or NoOverride"):
        make_node_configuration(["run", "--config", path])


def test_insane_peer_targets_are_an_error(legacy_dir: Path) -> None:
    """``sanePeerSelectionTargets`` (Governor/Types.hs:265-284) on both groups."""
    path = _write_legacy(
        legacy_dir, TargetNumberOfActivePeers=60, TargetNumberOfEstablishedPeers=50
    )
    with pytest.raises(ValueError, match="Invalid peer selection targets"):
        make_node_configuration(["run", "--config", path])
    path = _write_legacy(legacy_dir, SyncTargetNumberOfActivePeers=101)
    with pytest.raises(ValueError, match="Invalid peer selection targets"):
        make_node_configuration(["run", "--config", path])


def test_requires_network_magic_and_test_hard_forks(legacy_dir: Path) -> None:
    path = _write_legacy(
        legacy_dir,
        RequiresNetworkMagic="RequiresMagic",
        TestShelleyHardForkAtEpoch=0,
        TestConwayHardForkAtEpoch=3,
        TestBabbageHardForkAtVersion=7,
    )
    hf = make_node_configuration(["run", "--config", path]).protocol_config
    assert hf.byron.req_network_magic is RequiresNetworkMagic.REQUIRES_MAGIC
    assert hf.hard_fork.test_shelley_hard_fork_at_epoch == 0
    assert hf.hard_fork.test_conway_hard_fork_at_epoch == 3
    assert hf.hard_fork.test_babbage_hard_fork_at_version == 7


def test_experimental_hard_forks_gate_dijkstra(legacy_dir: Path) -> None:
    """``DijkstraGenesisFile`` and the Dijkstra test keys are read only when
    ``ExperimentalHardForksEnabled`` (POM.hs:361, 657-666).
    """
    path = _write_legacy(
        legacy_dir, ExperimentalHardForksEnabled=False, TestDijkstraHardForkAtEpoch=4
    )
    npc = make_node_configuration(["run", "--config", path]).protocol_config
    assert npc.dijkstra is None
    assert npc.hard_fork.test_dijkstra_hard_fork_at_epoch is None
    path = _write_legacy(legacy_dir, ExperimentalHardForksEnabled=True, DijkstraGenesisFile=None)
    with pytest.raises(ValueError, match="DijkstraGenesisFile"):
        make_node_configuration(["run", "--config", path])


def test_renamed_flags_must_agree(legacy_dir: Path) -> None:
    path = _write_legacy(
        legacy_dir, ExperimentalProtocolsEnabled=None, TestEnableDevelopmentNetworkProtocols=True
    )
    with pytest.raises(ValueError, match="renamed to ExperimentalProtocolsEnabled"):
        make_node_configuration(["run", "--config", path])


def test_genesis_file_choice(legacy_dir: Path) -> None:
    path = _write_legacy(legacy_dir, ByronGenesisFile=None, GenesisFile=None)
    with pytest.raises(ValueError, match="either ByronGenesisFile or GenesisFile"):
        make_node_configuration(["run", "--config", path])


def test_ledger_db_section(legacy_dir: Path) -> None:
    path = _write_legacy(
        legacy_dir,
        LedgerDB={"Snapshots": "Mithril", "QueryBatchSize": 5, "Backend": "V2LSM"},
    )
    ldb = make_node_configuration(["run", "--config", path]).ledger_db_config
    assert ldb.query_batch_size == 5
    assert ldb.selector_flag == V2LSM(None, None)
    path = _write_legacy(legacy_dir, LedgerDB={"Snapshots": "Mithril", "SnapshotInterval": 9})
    with pytest.raises(ValueError, match="are set directly under `LedgerDB`"):
        make_node_configuration(["run", "--config", path])
    path = _write_legacy(legacy_dir, SnapshotInterval=10, NumOfDiskSnapshots=3)
    ldb = make_node_configuration(["run", "--config", path]).ledger_db_config
    assert ldb.deprecated_options == ("SnapshotInterval", "NumOfDiskSnapshots")
    assert ldb.snapshot_policy_args["interval"] == 10
    assert ldb.snapshot_policy_args["num_of_disk_snapshots"] == 3


def test_split_database_paths_in_file(legacy_dir: Path) -> None:
    path = _write_legacy(legacy_dir, DatabasePath={"ImmutableDbPath": "i", "VolatileDbPath": "v"})
    assert make_node_configuration(["run", "--config", path]).database_file == MultipleDbPaths(
        "i", "v"
    )


# ---------------------------------------------------------------------------
# Envelope dialect (cardano-config)
# ---------------------------------------------------------------------------


def _envelope(d: Path, edit) -> str:  # noqa: ANN001
    cfg = json.loads((d / "config-envelope.json").read_text())
    edit(cfg["Configuration"])
    path = d / "edited-envelope.json"
    path.write_text(json.dumps(cfg))
    return str(path)


def test_envelope_mempool_timeouts(legacy_dir: Path) -> None:
    def partial(c: dict) -> None:
        c.setdefault("Mempool", {})["MempoolTimeoutSoft"] = 3

    with pytest.raises(ValueError, match="must be all set or all unset"):
        make_node_configuration(["run", "--config", _envelope(legacy_dir, partial)])


def test_envelope_rejects_node_only_flags(legacy_dir: Path) -> None:
    """cardano-config's CLI parser does not know Parsers.hs's deprecated flags."""
    path = str(legacy_dir / "config-envelope.json")
    with pytest.raises(NodeConfigurationError, match="no longer supported"):
        make_node_configuration(["run", "--config", path, "--mempool-capacity-override", "10"])
    with pytest.raises(NodeConfigurationError, match="--byron-signing-key"):
        make_node_configuration(["run", "--config", path, "--signing-key", "k"])


def test_envelope_cli_socket_path_wins(legacy_dir: Path) -> None:
    def sock(c: dict) -> None:
        c.setdefault("LocalConnections", {})["SocketPath"] = "file.sock"

    path = _envelope(legacy_dir, sock)
    assert (
        make_node_configuration(["run", "--config", path]).socket_config.socket_path == "file.sock"
    )
    nc = make_node_configuration(["run", "--config", path, "--socket-path", "cli.sock"])
    assert nc.socket_config.socket_path == "cli.sock"


def test_envelope_role_defaults(legacy_dir: Path) -> None:
    """``roleFromCredentials``: any credential flag picks the block-producer defaults."""

    def strip(c: dict) -> None:
        for k in list(c.get("Network", {})):
            if k.startswith("Deadline") or k == "PeerSharing":
                del c["Network"][k]

    path = _envelope(legacy_dir, strip)
    relay = make_node_configuration(["run", "--config", path])
    assert (relay.deadline_target_of_root_peers, relay.peer_sharing) == (60, True)
    producer = make_node_configuration(["run", "--config", path, "--shelley-bls-key", "x"])
    assert (producer.deadline_target_of_root_peers, producer.peer_sharing) == (100, False)


def test_envelope_genesis_hash_required(legacy_dir: Path) -> None:
    def drop(c: dict) -> None:
        del c["Protocol"]["ShelleyGenesisHash"]

    with pytest.raises(NodeConfigurationError, match="ShelleyGenesisHash"):
        make_node_configuration(["run", "--config", _envelope(legacy_dir, drop)])


def test_envelope_version_bounds(legacy_dir: Path) -> None:
    cfg = json.loads((legacy_dir / "config-envelope.json").read_text())
    cfg["Version"] = 3
    path = legacy_dir / "v3.json"
    path.write_text(json.dumps(cfg))
    with pytest.raises(NodeConfigurationError, match="unsupported configuration version: 3"):
        make_node_configuration(["run", "--config", str(path)])


def test_envelope_accepted_connections_check(legacy_dir: Path) -> None:
    def bad(c: dict) -> None:
        c.setdefault("Network", {})["AcceptedConnectionsLimit"] = {"SoftLimit": 600}

    with pytest.raises(NodeConfigurationError, match="SoftLimit must be no greater"):
        make_node_configuration(["run", "--config", _envelope(legacy_dir, bad)])


def test_devnet_envelope_configuration() -> None:
    """The cardano-testnet devnet configuration (envelope, RequiresMagic, Test*AtEpoch 0)."""
    cfg = DEVNET_ENV / "configuration.yaml"
    if not cfg.exists():
        pytest.skip("devnet vectors not present")
    nc = make_node_configuration(["run", "--config", str(cfg)])
    assert nc.consensus_mode is ConsensusMode.PRAOS_MODE
    assert nc.protocol_config.byron.req_network_magic is RequiresNetworkMagic.REQUIRES_MAGIC
    assert nc.protocol_config.hard_fork.test_conway_hard_fork_at_epoch == 0
    check_supported(nc)


# ---------------------------------------------------------------------------
# GenesisMode and other refusals (vibe-node only)
# ---------------------------------------------------------------------------


@needs_vendor
def test_genesis_mode_is_parsed_then_refused() -> None:
    """The official mainnet configuration is GenesisMode: Haskell runs it; vibe-node
    parses it the same way and then refuses to start, saying what to change.
    """
    cfg = ROOT / "vendor/cardano-node/configuration/cardano/mainnet-config.json"
    nc = make_node_configuration(["run", "--config", str(cfg)])
    assert nc.consensus_mode is ConsensusMode.GENESIS_MODE
    with pytest.raises(UnsupportedConfiguration, match='Set "ConsensusMode": "PraosMode"'):
        check_supported(nc)


def test_unsupported_settings_are_refused(legacy_dir: Path) -> None:
    path = _write_legacy(legacy_dir, ExperimentalHardForksEnabled=False)
    for extra, needle in [
        (["--validate-db"], "--validate-db"),
        (["--shutdown-ipc", "3"], "--shutdown-ipc"),
        (["--shutdown-on-slot-synced", "9"], "--shutdown-on"),
        (["--tracer-socket-path-connect", "t.sock"], "trace forwarding"),
        (["--grpc-enable", "--socket-path", "s"], "gRPC"),
        (
            ["--immutable-database-path", "i", "--volatile-database-path", "v"],
            "separate immutable",
        ),
    ]:
        nc = make_node_configuration(["run", "--config", path, *extra])
        with pytest.raises(UnsupportedConfiguration, match=needle):
            check_supported(nc)
    check_supported(make_node_configuration(["run", "--config", path]))
