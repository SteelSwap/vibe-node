"""``python -m vibe.cardano.node run``: startup refuses bad input and builds the runtime config."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from vibe.cardano.node import __main__ as entry
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.storage.ledger_db.args import RequestedQueryBatchSize

ROOT = Path(__file__).resolve().parents[4]
DEVNET_ENV = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env"
MAINNET = ROOT / "vendor/cardano-node/configuration/cardano/mainnet-config.json"


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[NodeConfig]:
    """Capture the NodeConfig run_node would receive instead of starting the node."""
    calls: list[NodeConfig] = []
    import vibe.cardano.node.run as run_module

    monkeypatch.setattr(run_module, "run_node", calls.append)
    return calls


@pytest.fixture
def topology(tmp_path: Path) -> str:
    """The devnet's pool-3 topology as ``infra/devnet/scripts/init_env.py``
    writes it (its two local roots are the Haskell nodes): runNode reads
    ``--topology`` before it starts (Run.hs:366-370), so every run needs one.
    """
    path = tmp_path / "topology.json"
    path.write_text(
        json.dumps(
            {
                "bootstrapPeers": None,
                "localRoots": [
                    {
                        "accessPoints": [
                            {"address": "haskell-node-1", "port": 3001},
                            {"address": "haskell-node-2", "port": 3001},
                        ],
                        "advertise": False,
                        "behindFirewall": False,
                        "diffusionMode": "InitiatorAndResponder",
                        "hotValency": 2,
                        "trustable": True,
                        "warmValency": 2,
                    }
                ],
                "publicRoots": [{"accessPoints": [], "advertise": False}],
                "useLedgerAfterSlot": -1,
            }
        )
    )
    return str(path)


def test_devnet_relay_starts(
    started: list[NodeConfig], tmp_path: Path, topology: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The peers come from --topology only; the old VIBE_PEERS variable is ignored.
    monkeypatch.setenv("VIBE_PEERS", "elsewhere.example.org:1")
    status = entry.main(
        [
            "run",
            "--config",
            str(DEVNET_ENV / "configuration.yaml"),
            "--topology",
            topology,
            "--database-path",
            str(tmp_path / "db"),
            "--socket-path",
            str(tmp_path / "node.socket"),
            "--host-addr",
            "127.0.0.1",
            "--port",
            "3001",
        ]
    )
    assert status == 0
    (config,) = started
    assert [str(p) for p in config.peers] == ["haskell-node-1:3001", "haskell-node-2:3001"]
    assert config.topology is not None
    sg = json.loads((DEVNET_ENV / "shelley-genesis.json").read_text())
    assert config.network_magic == sg["networkMagic"]
    # The epoch length reaches the node only through the genesis it was
    # started with (the hard fork summary's era params, M7.3.17b).
    assert config.cardano_protocol_params is not None
    shelley = config.cardano_protocol_params.cardano_ledger_transition_config.shelley_genesis
    assert shelley.sg_epoch_length == sg["epochLength"]
    assert (config.host, config.port) == ("127.0.0.1", 3001)
    assert config.socket_path == str(tmp_path / "node.socket")
    assert config.db_path == tmp_path / "db"
    assert config.pool_keys is None
    # The envelope's role defaults set ``QueryBatchSize: 100000``, which the
    # adapter makes a ``RequestedQueryBatchSize`` (CardanoConfigAdapter.hs:215):
    # the same size as ``DefaultQueryBatchSize``.
    assert config.query_batch_size == RequestedQueryBatchSize(100_000)
    import hashlib

    assert (
        config.shelley_genesis_hash
        == hashlib.blake2b(
            (DEVNET_ENV / "shelley-genesis.json").read_bytes(), digest_size=32
        ).digest()
    )


def test_the_configured_query_batch_size_reaches_the_node_config(
    started: list[NodeConfig], tmp_path: Path, topology: str
) -> None:
    """``srnQueryBatchSize`` is the configuration's ``LedgerDB.QueryBatchSize``
    (cardano-node ``handleSimpleNode``, Cardano/Node/Run.hs:322-596, at line 528;
    ``parseLedgerDbConfig``, POM.hs:491-542).
    """
    env = tmp_path / "env"
    shutil.copytree(DEVNET_ENV, env)
    cfg = json.loads((env / "configuration.yaml").read_text())
    cfg["Configuration"].setdefault("Storage", {})["LedgerDB"] = {"QueryBatchSize": 7}
    (env / "configuration.yaml").write_text(json.dumps(cfg))
    status = entry.main(
        [
            "run",
            "--config",
            str(env / "configuration.yaml"),
            "--topology",
            topology,
            "--database-path",
            str(tmp_path / "db"),
        ]
    )
    assert status == 0
    (config,) = started
    assert config.query_batch_size == RequestedQueryBatchSize(7)


def test_the_configured_mempool_settings_reach_the_node_mempool(
    started: list[NodeConfig],
    tmp_path: Path,
    topology: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The configured mempool capacity override and timeouts reach ``open_node_mempool`` (M7.8.9).

    cardano-node's ``handleSimpleNode`` passes ``srnMaybeMempoolCapacityOverride =
    ncMaybeMempoolCapacityOverride`` (Cardano/Node/Run.hs:525) and
    ``rnMempoolTimeoutConfig = Just MempoolTimeoutConfig {..}`` (Run.hs:411-414); the
    consensus ``initNodeKernel`` opens the mempool with them and
    ``chainDBLedgerInterface chainDB`` (NodeKernel.hs:499-506). Then the node's
    ``_start_node_threads`` gives them, the ChainDB's ledger interface and the HFC
    ``LedgerConfig`` to ``open_node_mempool``.
    """
    import threading
    from types import SimpleNamespace

    import vibe.cardano.mempool.node_ledger as nl
    import vibe.cardano.node.run as run_module
    from vibe.cardano.consensus.ledger.supports_mempool import ByteSize32
    from vibe.cardano.mempool.api import MempoolCapacityBytesOverride, MempoolTimeoutConfig
    from vibe.cardano.mempool.internal_state import LedgerInterface
    from vibe.core.resource_registry import with_registry

    env = tmp_path / "env"
    shutil.copytree(DEVNET_ENV, env)
    cfg = json.loads((env / "configuration.yaml").read_text())
    cfg["Configuration"]["Mempool"] = {  # cardano-config's Mempool section
        "CapacityBytesOverride": 123456,
        "MempoolTimeoutSoft": 2,
        "MempoolTimeoutHard": 3.5,
        "MempoolTimeoutCapacity": 7,
    }
    (env / "configuration.yaml").write_text(json.dumps(cfg))
    args = ["run", "--config", str(env / "configuration.yaml"), "--topology", topology]
    assert entry.main([*args, "--database-path", str(tmp_path / "db")]) == 0
    (config,) = started
    want_override = MempoolCapacityBytesOverride(ByteSize32(123456))
    want_timeouts = MempoolTimeoutConfig(2.0, 3.5, 7.0)
    assert config.mempool_capacity_override == want_override
    assert config.mempool_timeout_config == want_timeouts

    seen: dict[str, object] = {}

    def fake_open(registry: object, ledger: object, lcfg: object, **kw: object) -> object:
        seen.update(registry=registry, ledger=ledger, cfg=lcfg, **kw)
        return SimpleNamespace()

    monkeypatch.setattr(nl, "open_node_mempool", fake_open)
    # The node's BlockchainTime (M7.3.17b) runs in a linked thread this fake
    # registry never starts: stand it in with a clock whose slot is known.
    monkeypatch.setattr(
        run_module,
        "_start_blockchain_time",
        lambda _config, _chain_db, _threads: SimpleNamespace(get_current_slot=lambda *_: 0),
    )
    # M7.7.12c's block-fetch kernel and initiator apps read the ChainDB, which
    # this test does not open: stand them in too, recording the kernel's
    # arguments.
    import vibe.cardano.node.kernel_fetch as kf
    import vibe.cardano.node.n2n_apps as apps_module

    kernel_kw: dict[str, object] = {}

    def fake_kernel(*_args: object, **kw: object) -> object:
        from vibe.cardano.network.peer_selection.governor.outbound_state import (
            OutboundConnectionsState,
        )
        from vibe.core.stm import TVar

        kernel_kw.update(kw)
        # Peer selection takes the kernel's outbound-connections state (M7.3.19c, M7.7.17b).
        return SimpleNamespace(
            get_outbound_connections_state=TVar(OutboundConnectionsState.UNTRUSTED_STATE)
        )

    monkeypatch.setattr(kf, "init_cardano_block_fetch_kernel", fake_kernel)
    # The GSM's arguments read the ChainDB's current ledger (Node.hs:565-574, M7.3.19c).
    gsm_args = SimpleNamespace()
    monkeypatch.setattr(run_module, "_node_gsm_kernel_args", lambda *_a, **_kw: gsm_args)
    import vibe.cardano.node.kernel_gsm as kernel_gsm

    gsm_started: list[object] = []
    monkeypatch.setattr(
        kernel_gsm, "start_cardano_gsm", lambda _reg, _k, args, _bcfg: gsm_started.append(args)
    )
    monkeypatch.setattr(kf, "start_block_fetch_logic", lambda *_a, **_kw: None)
    monkeypatch.setattr(apps_module, "mk_initiator_apps", lambda *_a, **_kw: None)
    forked: list[str] = []
    with with_registry() as reg:
        threads = SimpleNamespace(
            registry=reg,
            shutdown=threading.Event(),
            fork_linked_thread=lambda label, _body: forked.append(label),
            fork_linked_task=None,
        )
        run_module._start_node_threads(config, object(), threads)  # type: ignore[arg-type]
    assert seen["registry"] is reg
    assert isinstance(seen["ledger"], LedgerInterface)
    assert seen["cfg"] is config.protocol_info.pinfo_config.ledger
    assert seen["capacity_override"] == want_override
    assert seen["timeout_config"] == want_timeouts
    assert "vibe-serve" in forked and "vibe-receive" in forked
    # The kernel reads the node's BlockchainTime (getCurrentSlot btime, the
    # stand-in's slot 0) and the system start that clock reads.
    get_current_slot = kernel_kw["get_current_slot"]
    assert callable(get_current_slot) and get_current_slot(None) == 0
    assert kernel_kw["system_start"] == run_module._system_start(
        config, config.protocol_info.pinfo_config
    )
    assert kernel_kw["gsm_args"] is gsm_args
    assert gsm_started == [gsm_args]  # forkLinkedThread "NodeKernel.GSM" (NodeKernel.hs:331-334)


def test_the_kernel_reads_current_slot_unknown_as_none() -> None:
    """The block-fetch kernel's ``getCurrentSlot btime``: ``CurrentSlotUnknown`` is ``None``.

    ``readFetchModeDefault`` reads ``CurrentSlotUnknown`` as bulk sync
    (ClientInterface.hs:86-130); the kernel's ``get_current_slot`` says it with
    ``None`` (``_current_slot_or_none``), and a known slot passes as it is.
    """
    from vibe.cardano.consensus.blockchain_time import CURRENT_SLOT_UNKNOWN
    from vibe.cardano.node.run import _current_slot_or_none

    assert _current_slot_or_none(CURRENT_SLOT_UNKNOWN) is None
    assert _current_slot_or_none(42) == 42


def test_genesis_mode_exits_1(started: list[NodeConfig], capsys: pytest.CaptureFixture) -> None:
    assert entry.main(["run", "--config", str(MAINNET)]) == 1
    assert "GenesisMode" in capsys.readouterr().err
    assert started == []


def test_tampered_genesis_exits_1(
    started: list[NodeConfig], tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    for f in DEVNET_ENV.iterdir():
        shutil.copy(f, tmp_path / f.name)
    sg = tmp_path / "shelley-genesis.json"
    sg.write_bytes(sg.read_bytes() + b" ")
    assert entry.main(["run", "--config", str(tmp_path / "configuration.yaml")]) == 1
    # The devnet configuration is a cardano-config envelope: the mismatch is
    # cardano-config's (golden: tests/conformance/vectors/node/genesis/errors.json).
    err = capsys.readouterr().err
    assert "Error in $.ShelleyGenesisFile: GenesisHashMismatch" in err
    assert "Mismatch (RelEQ) {supplied: " in err
    assert started == []


def test_bad_command_lines(started: list[NodeConfig], capsys: pytest.CaptureFixture) -> None:
    assert entry.main([]) == 1
    assert entry.main(["--port", "1"]) == 1
    assert entry.main(["run", "--port", "x"]) == 1
    assert "PORT must be a decimal number" in capsys.readouterr().err
    assert entry.main(["run", "--help"]) == 0
    assert started == []


def test_partial_credentials_exit_1(
    started: list[NodeConfig], tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    vrf = tmp_path / "vrf.skey"
    vrf.write_text("{}")
    vrf.chmod(0o600)
    status = entry.main(
        ["run", "--config", str(DEVNET_ENV / "configuration.yaml"), "--shelley-vrf-key", str(vrf)]
    )
    assert status == 1
    assert "--shelley-operational-certificate must also be specified" in capsys.readouterr().err
    assert started == []


# --- checkVRFFilePermissions (Run.hs:880-901) ---------------------------------


@pytest.mark.parametrize(
    ("mode", "refused", "warned"),
    [(0o644, True, False), (0o604, True, False), (0o640, False, True), (0o600, False, False)],
)
def test_vrf_file_permissions(
    tmp_path: Path, capsys: pytest.CaptureFixture, mode: int, refused: bool, warned: bool
) -> None:
    vrf = tmp_path / "vrf.skey"
    vrf.write_text("{}")
    vrf.chmod(mode)
    if refused:
        with pytest.raises(entry.VRFPrivateKeyFilePermissionError) as exc:
            entry.check_vrf_file_permissions(str(vrf))
        assert str(exc.value) == (
            f'VRF private key file at: {vrf} has "other" file permissions. '
            'Please remove all "other" file permissions.'
        )
    else:
        entry.check_vrf_file_permissions(str(vrf))
    out = capsys.readouterr().out
    assert (out.startswith(f'WARNING: VRF private key file at: {vrf} has "group"')) is warned
    assert bool(out) is warned


def test_world_readable_vrf_key_exits_1_before_anything_is_read(
    started: list[NodeConfig], tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """RunNode checks the VRF key right after resolving the configuration, before
    the genesis files and the other credentials (Run.hs:200-215).
    """
    vrf = tmp_path / "vrf.skey"
    vrf.write_text("not even an envelope")
    vrf.chmod(0o644)
    argv = ["run", "--config", str(DEVNET_ENV / "configuration.yaml"), "--shelley-vrf-key"]
    assert entry.main([*argv, str(vrf)]) == 1
    assert 'has "other" file permissions' in capsys.readouterr().err
    # A missing key file is the getFileStatus I/O error, also before the credentials.
    assert entry.main([*argv, str(tmp_path / "missing.skey")]) == 1
    assert "missing.skey" in capsys.readouterr().err
    assert started == []


def test_network_magic_and_system_start_come_from_byron(
    started: list[NodeConfig], tmp_path: Path, topology: str
) -> None:
    """The HFC takes both from its first era (getSameConfigValue; the cross-era
    equality assertion is compiled out of release builds).
    """
    for f in DEVNET_ENV.iterdir():
        shutil.copy(f, tmp_path / f.name)
    sg_path = tmp_path / "shelley-genesis.json"
    sg = json.loads(sg_path.read_text())
    sg["networkMagic"] += 1
    sg["systemStart"] = "2000-01-01T00:00:00Z"
    import hashlib

    old_hash = hashlib.blake2b(sg_path.read_bytes(), digest_size=32).hexdigest()
    sg_path.write_text(json.dumps(sg))
    new_hash = hashlib.blake2b(sg_path.read_bytes(), digest_size=32).hexdigest()
    cfg_path = tmp_path / "configuration.yaml"
    cfg_path.write_text(cfg_path.read_text().replace(old_hash, new_hash))
    assert entry.main(["run", "--config", str(cfg_path), "--topology", topology]) == 0
    (config,) = started
    bg = json.loads((tmp_path / "byron-genesis.json").read_text())
    from datetime import UTC, datetime

    assert config.network_magic == bg["protocolConsts"]["protocolMagic"] != sg["networkMagic"]
    assert config.system_start == datetime.fromtimestamp(bg["startTime"], tz=UTC)


def test_version(capsys: pytest.CaptureFixture) -> None:
    """``version`` and ``--version`` (cardano-node.hs:91-120) exit 0."""
    for argv in (["version"], ["--version"]):
        assert entry.main(argv) == 0
        assert capsys.readouterr().out.startswith("vibe-node ")
    assert entry.main(["version", "extra"]) == 1


def test_mempool_override_flag_warns(
    started: list[NodeConfig], tmp_path: Path, capsys: pytest.CaptureFixture, topology: str
) -> None:
    """cardano-node.hs:54 (warnIfSet) warns on stderr before runNode; the
    envelope resolution then refuses the node-only flag (Resolve.hs:333-346).
    """
    argv = ["run", "--config", str(DEVNET_ENV / "configuration.yaml")]
    argv += ["--database-path", str(tmp_path / "db"), "--topology", topology]
    assert entry.main([*argv, "--no-mempool-capacity-override"]) == 1
    err = capsys.readouterr().err
    warning = err.index("WARNING: Option --mempool-capacity-override was set via CLI flags")
    assert warning < err.index("Invalid option `--no-mempool-capacity-override'")
    assert entry.main(argv) == 0
    assert "WARNING" not in capsys.readouterr().err


def test_vibe_node_run_alias_passes_help_and_flags_through() -> None:
    """``vibe-node run`` (src/vibe_node/cli.py) hands every argument, ``--help``
    included, to this entry point rather than to Typer.
    """
    cli = pytest.importorskip("vibe_node.cli")
    from typer.testing import CliRunner

    result = CliRunner().invoke(cli.app, ["run", "--help"])
    assert result.exit_code == 0
    assert result.output.startswith("Usage: python -m vibe.cardano.node run")
    result = CliRunner().invoke(cli.app, ["run", "--port", "x"])
    assert result.exit_code == 1
    assert "PORT must be a decimal number, but was: x" in result.output


def test_topology_is_read_after_the_genesis_files(
    started: list[NodeConfig], tmp_path: Path, capsys: pytest.CaptureFixture
) -> None:
    """The protocol comes first: runNode builds it (genesis files, credentials,
    mkConsensusProtocol, Run.hs:208-214) before it reads the topology
    (:366-370): with a tampered genesis and a missing topology the genesis
    error is the one printed.
    """
    for f in DEVNET_ENV.iterdir():
        shutil.copy(f, tmp_path / f.name)
    sg = tmp_path / "shelley-genesis.json"
    sg.write_bytes(sg.read_bytes() + b" ")
    argv = ["run", "--config", str(tmp_path / "configuration.yaml")]
    assert entry.main([*argv, "--topology", str(tmp_path / "missing.json")]) == 1
    err = capsys.readouterr().err
    assert "GenesisHashMismatch" in err and "readTopologyFile" not in err
    assert started == []


def test_missing_default_topology_exits_1(
    started: list[NodeConfig], tmp_path: Path, capsys: pytest.CaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """With no ``--topology`` the file is the parser's default,
    ``configuration/cardano/mainnet-topology.json`` (nodeRunParser), relative to
    the working directory; when it is absent readTopologyFileOrError stops the
    node before the database is opened (Run.hs:370 comes before :496).
    """
    monkeypatch.chdir(tmp_path)
    argv = ["run", "--config", str(DEVNET_ENV / "configuration.yaml")]
    assert entry.main([*argv, "--database-path", str(tmp_path / "db")]) == 1
    assert capsys.readouterr().err.splitlines()[0] == (
        "vibe-node: Cardano.Node.Configuration.TopologyP2P.readTopologyFile: "
        "Cardano.Node.Configuration.Topology.readTopologyFile: "
        "configuration/cardano/mainnet-topology.json: withBinaryFile: does not exist "
        "(No such file or directory)"
    )
    assert started == [] and not (tmp_path / "db").exists()
