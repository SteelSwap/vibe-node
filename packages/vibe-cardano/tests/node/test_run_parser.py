"""The ``run`` command line, parsed as ``cardano-node run`` parses it.

Haskell: ``Cardano.Node.Parsers.nodeRunParser`` (vendor/cardano-node/cardano-node/
src/Cardano/Node/Parsers.hs:62-170) over cardano-config's option parsers.
"""

from __future__ import annotations

import shlex

import pytest

from vibe.cardano.node.configuration import (
    ABlock,
    ASlot,
    KESAgentSocketPath,
    KESKeyFilePath,
    MultipleDbPaths,
    OnePathForAllDbs,
)
from vibe.cardano.node.parsers import (
    DEFAULT_CONFIG_FILE,
    DEFAULT_TOPOLOGY_FILE,
    CliHelpRequested,
    CliParseError,
    parse_run_command,
)
from vibe.cardano.node.pom import protocol_filepaths

# The command line cardano-testnet gives each node (Testnet/Start/Cardano.hs:408-460,
# Testnet/Runtime.hs:160-162), as infra/devnet/docker-compose.yml runs the two
# Haskell pools, with POOL=3.
DEVNET_HASKELL_COMMAND = """
run
--config /env/configuration.yaml
--topology /env/node-data/node3/topology.json
--database-path /data/db
--socket-path /data/node.socket
--host-addr 0.0.0.0 --port 3001
--shelley-kes-key /env/pools-keys/pool3/kes.skey
--shelley-vrf-key /env/pools-keys/pool3/vrf.skey
--shelley-operational-certificate /env/pools-keys/pool3/opcert.cert
--byron-delegation-certificate /env/pools-keys/pool3/byron-delegation.cert
--byron-signing-key /env/pools-keys/pool3/byron-delegate.key
"""


def test_devnet_cardano_testnet_command_line() -> None:
    """The exact devnet/cardano-testnet node command line parses, every flag in place."""
    args = parse_run_command(shlex.split(DEVNET_HASKELL_COMMAND))
    assert args.config_file == "/env/configuration.yaml"
    assert args.topology_file == "/env/node-data/node3/topology.json"
    assert args.database_paths == OnePathForAllDbs("/data/db")
    assert args.socket_path == "/data/node.socket"
    assert args.host_addr == "0.0.0.0"
    assert args.port == 3001
    assert args.shelley_kes == KESKeyFilePath("/env/pools-keys/pool3/kes.skey")
    assert args.shelley_vrf_key == "/env/pools-keys/pool3/vrf.skey"
    assert args.shelley_operational_certificate == "/env/pools-keys/pool3/opcert.cert"
    assert args.byron_delegation_certificate == "/env/pools-keys/pool3/byron-delegation.cert"
    assert args.byron_signing_key == "/env/pools-keys/pool3/byron-delegate.key"
    assert args.has_credentials
    assert args.node_only_flags == ()
    files = protocol_filepaths(args)
    assert files.byron_cert_file == "/env/pools-keys/pool3/byron-delegation.cert"
    assert files.shelley_cert_file == "/env/pools-keys/pool3/opcert.cert"


def test_defaults_without_flags() -> None:
    """``--config``/``--topology`` default to the mainnet files, ``--port`` to 0."""
    args = parse_run_command(["run"])
    assert args.config_file == DEFAULT_CONFIG_FILE == "configuration/cardano/mainnet-config.json"
    assert args.topology_file == DEFAULT_TOPOLOGY_FILE
    assert args.topology_file == "configuration/cardano/mainnet-topology.json"
    assert args.port == 0
    assert args.database_paths is None
    assert args.socket_path is None
    assert not args.has_credentials
    assert args.start_as_non_producing_node is None


def test_equals_form_and_any_order() -> None:
    args = parse_run_command(["run", "--port=7", "--config=c.json", "--database-path", "db"])
    assert (args.port, args.config_file, args.database_paths) == (
        7,
        "c.json",
        OnePathForAllDbs("db"),
    )


def test_split_database_paths() -> None:
    args = parse_run_command(
        ["run", "--immutable-database-path", "imm", "--volatile-database-path", "vol"]
    )
    assert args.database_paths == MultipleDbPaths("imm", "vol")
    with pytest.raises(CliParseError, match="volatile-database-path"):
        parse_run_command(["run", "--immutable-database-path", "imm"])
    with pytest.raises(CliParseError):
        parse_run_command(["run", "--database-path", "a", "--immutable-database-path", "b"])


def test_kes_agent_socket_alternative() -> None:
    args = parse_run_command(["run", "--shelley-kes-agent-socket", "/run/kes.sock"])
    assert args.shelley_kes == KESAgentSocketPath("/run/kes.sock")
    with pytest.raises(CliParseError):
        parse_run_command(["run", "--shelley-kes-key", "k", "--shelley-kes-agent-socket", "s"])


def test_shutdown_flags() -> None:
    assert parse_run_command(["run", "--shutdown-on-slot-synced", "10"]).shutdown_on == ASlot(10)
    assert parse_run_command(["run", "--shutdown-on-block-synced", "3"]).shutdown_on == ABlock(3)
    assert parse_run_command(["run", "--shutdown-ipc", "4"]).shutdown_ipc == 4
    with pytest.raises(CliParseError):
        parse_run_command(
            ["run", "--shutdown-on-slot-synced", "1", "--shutdown-on-block-synced", "1"]
        )


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("x", "PORT must be a decimal number, but was: x"),
        ("0x10", "PORT must be a decimal number"),
        ("65536", "PORT must not be greater than 65535"),
        ("-1", "PORT must not be less than 0"),
    ],
)
def test_port_is_a_bounded_decimal(value: str, message: str) -> None:
    """cardano-config ``bounded``: decimal only, range-checked."""
    with pytest.raises(CliParseError, match=message):
        parse_run_command(["run", "--port", value])


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("5", 5),
        ("0x10", 16),
        ("0O17", 15),
        (" (7)", 7),
        ("((- 1))", 2**32 - 1),  # Read Int, then fromIntegral to Word32 wraps
        ("4294967296", 0),
    ],
)
def test_mempool_capacity_override_reads_like_auto(value: str, expected: int) -> None:
    """``auto @Word32`` (Parsers.hs:201-211): Haskell ``Read``, not ``bounded``."""
    args = parse_run_command(["run", "--mempool-capacity-override", value])
    assert args.mempool_capacity_override == expected


@pytest.mark.parametrize("value", ["", "5 ", "1e3", "1.0", "--5", "-(5)", "0x", "five"])
def test_auto_rejects_what_read_rejects(value: str) -> None:
    with pytest.raises(CliParseError, match="cannot parse value"):
        parse_run_command(["run", "--mempool-capacity-override", value])


def test_shutdown_ipc_reads_a_cint() -> None:
    """``Fd <$> auto`` (cardano-config ``parseShutdownIPC``): a wrapping CInt."""
    assert parse_run_command(["run", "--shutdown-ipc", "0x7"]).shutdown_ipc == 7
    assert parse_run_command(["run", "--shutdown-ipc", "4294967295"]).shutdown_ipc == -1


def test_empty_paths_are_paths() -> None:
    """``strOption`` takes an empty argument as the path, not the default."""
    args = parse_run_command(["run", "--config", "", "--topology="])
    assert (args.config_file, args.topology_file) == ("", "")


def test_host_addresses() -> None:
    args = parse_run_command(["run", "--host-addr", "127.0.0.1", "--host-ipv6-addr", "::1"])
    assert (args.host_addr, args.host_ipv6_addr) == ("127.0.0.1", "::1")
    with pytest.raises(CliParseError, match="use --host-ipv6-addr"):
        parse_run_command(["run", "--host-addr", "::1"])
    with pytest.raises(CliParseError, match="use --host-addr"):
        parse_run_command(["run", "--host-ipv6-addr", "192.0.2.1"])


def test_deprecated_aliases_are_node_only() -> None:
    """Parsers.hs's deprecated aliases parse, and are flagged as unknown to cardano-config."""
    args = parse_run_command(
        [
            "run",
            "--delegation-certificate",
            "c",
            "--signing-key",
            "k",
            "--non-producing-node",
            "--mempool-capacity-override",
            "1000",
        ]
    )
    assert args.deprecated_byron_delegation_certificate == "c"
    assert args.deprecated_byron_signing_key == "k"
    assert args.deprecated_non_producing_node is True
    assert args.mempool_capacity_override == 1000
    assert args.node_only_flags == (
        "--delegation-certificate",
        "--signing-key",
        "--non-producing-node",
        "--mempool-capacity-override",
    )
    files = protocol_filepaths(args)
    assert (files.byron_cert_file, files.byron_key_file) == ("c", "k")


def test_bls_key_counts_as_credential_but_is_dropped() -> None:
    """``--shelley-bls-key`` makes a block producer for the envelope defaults, but
    ``credentialsToProtocolFilepaths`` has no slot for it.
    """
    args = parse_run_command(["run", "--shelley-bls-key", "bls.skey"])
    assert args.has_credentials
    assert protocol_filepaths(args) == protocol_filepaths(parse_run_command(["run"]))


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["serve"],
        ["run", "positional"],
        ["run", "--unknown-flag"],
        ["run", "--port", "1", "--port", "2"],
        ["run", "--config"],
        ["run", "--validate-db=yes"],
        ["run", "--mempool-capacity-override", "1", "--no-mempool-capacity-override"],
    ],
)
def test_rejected_command_lines(argv: list[str]) -> None:
    with pytest.raises(CliParseError):
        parse_run_command(argv)


def test_help() -> None:
    with pytest.raises(CliHelpRequested):
        parse_run_command(["run", "--help"])


def test_no_environment_variables_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """The removed VIBE_* variables no longer configure anything."""
    for name, value in {
        "VIBE_HOST": "192.0.2.9",
        "VIBE_NODE_PORT": "4444",
        "VIBE_NETWORK_MAGIC": "1",
        "VIBE_DATA_DIR": "/elsewhere",
        "VIBE_SOCKET_PATH": "/elsewhere.sock",
        "VIBE_KES_KEY": "k",
        "VIBE_VRF_KEY": "v",
        "VIBE_OPCERT": "o",
        "VIBE_COLD_SKEY": "c",
        "VIBE_COLD_VKEY": "c",
    }.items():
        monkeypatch.setenv(name, value)
    assert parse_run_command(["run"]) == parse_run_command(["run"])
    args = parse_run_command(["run"])
    assert (args.host_addr, args.port, args.socket_path, args.database_paths) == (
        None,
        0,
        None,
        None,
    )
    assert not args.has_credentials


def _devnet_compose() -> dict:
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[4]
    return yaml.safe_load((root / "infra/devnet/docker-compose.yml").read_text())


def test_devnet_compose_haskell_command_parses() -> None:
    """The Haskell pools' command in infra/devnet parses to the same arguments."""
    script = _devnet_compose()["services"]["haskell-node-1"]["command"][2]
    argv = shlex.split(script.replace("$${POOL}", "3"))
    assert argv[:2] == ["exec", "cardano-node"]
    assert parse_run_command(argv[2:]) == parse_run_command(shlex.split(DEVNET_HASKELL_COMMAND))


def test_devnet_compose_vibe_command_parses() -> None:
    """The vibe-node pool's command in infra/devnet is the Haskell one minus the Byron keys."""
    argv = _devnet_compose()["services"]["vibe-node"]["command"]
    args = parse_run_command(argv)
    haskell = parse_run_command(shlex.split(DEVNET_HASKELL_COMMAND))
    assert (
        protocol_filepaths(args).shelley_cert_file == protocol_filepaths(haskell).shelley_cert_file
    )
    assert args.byron_signing_key is None
    assert (args.config_file, args.port, args.database_paths) == (
        haskell.config_file,
        haskell.port,
        haskell.database_paths,
    )
