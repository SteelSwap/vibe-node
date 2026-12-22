"""The ``run`` command line, flag for flag as ``cardano-node run`` parses it.

Haskell: ``Cardano.Node.Parsers.nodeRunParser``
(vendor/cardano-node/cardano-node/src/Cardano/Node/Parsers.hs:62-170, cited as
``Parsers.hs``). Its option parsers come from cardano-config 2.2.3.0
(``Cardano.Configuration.CliArgs`` and ``.Common``; the package is not
vendored: IntersectMBO/cardano-config @6ab54503, the version the 11.2.4
release notes pin, cited as ``CliArgs.hs``/``Common.hs``). Flag names,
metavariables and defaults are theirs:

* ``--config`` defaults to ``configuration/cardano/mainnet-config.json`` and
  ``--topology`` to ``configuration/cardano/mainnet-topology.json``
  (CliArgs.hs:222-239, 375-385);
* ``--port`` defaults to 0, an ephemeral port (CliArgs.hs:434-443);
* ``--database-path`` or the pair ``--immutable-database-path`` /
  ``--volatile-database-path`` (Common.hs:79-116);
* the credentials ``--byron-delegation-certificate``, ``--byron-signing-key``,
  ``--shelley-kes-key`` | ``--shelley-kes-agent-socket``, ``--shelley-vrf-key``,
  ``--shelley-operational-certificate``, ``--shelley-bls-key`` and
  ``--bulk-credentials-file`` (CliArgs.hs:445-532);
* the node-only extras of Parsers.hs: the deprecated aliases
  ``--delegation-certificate``, ``--signing-key``, ``--non-producing-node``
  and the deprecated ``--mempool-capacity-override`` /
  ``--no-mempool-capacity-override`` (Parsers.hs:184-238).

optparse-applicative semantics that matter for agreement: options come in any
order, as ``--flag VALUE`` or ``--flag=VALUE``; an option given twice, or two
alternatives of one choice, is an error; anything that is not an option is an
error. Most numbers are plain decimal and range-checked (``bounded``,
CliArgs.hs:644-670); ``--shutdown-ipc`` and ``--mempool-capacity-override``
use optparse's ``auto``, Haskell's ``Read``, which also takes hexadecimal,
octal, parentheses and wraps out-of-range values (:func:`_read_auto`).

Whether vibe-node can *act* on a parsed flag is decided by the entry point
(:mod:`vibe.cardano.node.__main__`), not here.
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field

from vibe.cardano.node.configuration import (
    ABlock,
    ASlot,
    KESAgentSocketPath,
    KESKeyFilePath,
    MultipleDbPaths,
    OnePathForAllDbs,
)

__all__ = [
    "DEFAULT_CONFIG_FILE",
    "DEFAULT_TOPOLOGY_FILE",
    "CliHelpRequested",
    "CliParseError",
    "RunArgs",
    "TracerSocket",
    "USAGE",
    "parse_run_command",
]

DEFAULT_CONFIG_FILE = "configuration/cardano/mainnet-config.json"
"""``parseConfigFile`` default (CliArgs.hs:375-385)."""

DEFAULT_TOPOLOGY_FILE = "configuration/cardano/mainnet-topology.json"
"""``defaultTopologyFile`` (CliArgs.hs:222-227)."""

_WORD16_MAX = 2**16 - 1
_WORD64_MAX = 2**64 - 1


class CliParseError(ValueError):
    """The command line does not parse (optparse-applicative's ``Failure``)."""


class CliHelpRequested(Exception):  # noqa: N818 - mirrors optparse's help request
    """``-h``/``--help``: print :data:`USAGE` and exit 0."""


@dataclass(frozen=True, slots=True)
class TracerSocket:
    """``--tracer-socket-{network,path}-{accept,connect}`` (CliArgs.hs:569-611)."""

    mode: str  # "Accept" | "Connect"
    path: str | None
    host: str | None
    port: int | None


@dataclass(frozen=True, slots=True)
class RunArgs:
    """Everything the ``run`` flags can set; ``None`` is an absent flag.

    The union of cardano-config's ``CliArgs`` (CliArgs.hs:142-160) and the
    node-only flags of ``nodeRunParser``. ``node_only_flags`` lists the flags
    cardano-config's own parser does not know, which an envelope
    configuration's resolution rejects (CardanoConfigResolve.hs:333-346).
    """

    config_file: str = DEFAULT_CONFIG_FILE
    topology_file: str = DEFAULT_TOPOLOGY_FILE
    database_paths: OnePathForAllDbs | MultipleDbPaths | None = None
    validate_db: bool = False
    socket_path: str | None = None
    tracer_socket: TracerSocket | None = None
    byron_delegation_certificate: str | None = None
    byron_signing_key: str | None = None
    shelley_kes: KESKeyFilePath | KESAgentSocketPath | None = None
    shelley_vrf_key: str | None = None
    shelley_operational_certificate: str | None = None
    shelley_bls_key: str | None = None
    bulk_credentials_file: str | None = None
    deprecated_byron_delegation_certificate: str | None = None
    deprecated_byron_signing_key: str | None = None
    start_as_non_producing_node: bool | None = None
    deprecated_non_producing_node: bool | None = None
    host_addr: str | None = None
    host_ipv6_addr: str | None = None
    port: int = 0
    shutdown_ipc: int | None = None
    shutdown_on: ASlot | ABlock | None = None
    mempool_capacity_override: int | None = None
    no_mempool_capacity_override: bool = False
    grpc_enable: bool | None = None
    grpc_flags: tuple[str, ...] = ()
    node_only_flags: tuple[str, ...] = field(default=())

    @property
    def has_credentials(self) -> bool:
        """cardano-config ``roleFromCredentials`` (Configuration.hs:566-588):
        any credential flag, the BLS key included, makes the node a block
        producer for the envelope defaults.
        """
        return any(
            x is not None
            for x in (
                self.byron_delegation_certificate,
                self.byron_signing_key,
                self.shelley_kes,
                self.shelley_vrf_key,
                self.shelley_operational_certificate,
                self.shelley_bls_key,
                self.bulk_credentials_file,
            )
        )


# name -> (takes an argument, metavar, alternative group or None)
_OPTIONS: dict[str, tuple[bool, str, str | None]] = {
    "config": (True, "FILEPATH", None),
    "topology": (True, "FILEPATH", None),
    "database-path": (True, "FILEPATH", "db"),
    "immutable-database-path": (True, "FILEPATH", "db-split"),
    "volatile-database-path": (True, "FILEPATH", "db-split"),
    "validate-db": (False, "", None),
    "socket-path": (True, "FILEPATH", None),
    "tracer-socket-network-accept": (True, "HOST:PORT", "tracer"),
    "tracer-socket-network-connect": (True, "HOST:PORT", "tracer"),
    "tracer-socket-path-accept": (True, "FILEPATH", "tracer"),
    "tracer-socket-path-connect": (True, "FILEPATH", "tracer"),
    "byron-delegation-certificate": (True, "FILEPATH", None),
    "byron-signing-key": (True, "FILEPATH", None),
    "shelley-kes-key": (True, "FILEPATH", "kes"),
    "shelley-kes-agent-socket": (True, "SOCKET_FILEPATH", "kes"),
    "shelley-vrf-key": (True, "FILEPATH", None),
    "shelley-operational-certificate": (True, "FILEPATH", None),
    "shelley-bls-key": (True, "FILEPATH", None),
    "bulk-credentials-file": (True, "FILEPATH", None),
    "delegation-certificate": (True, "FILEPATH", None),
    "signing-key": (True, "FILEPATH", None),
    "start-as-non-producing-node": (False, "", None),
    "non-producing-node": (False, "", None),
    "host-addr": (True, "IPV4", None),
    "host-ipv6-addr": (True, "IPV6", None),
    "port": (True, "PORT", None),
    "shutdown-ipc": (True, "FD", None),
    "shutdown-on-slot-synced": (True, "SLOT", "shutdown-on"),
    "shutdown-on-block-synced": (True, "BLOCK", "shutdown-on"),
    "mempool-capacity-override": (True, "BYTES", "mempool"),
    "no-mempool-capacity-override": (False, "", "mempool"),
    "grpc-enable": (False, "", None),
    "grpc-socket-path": (True, "FILEPATH", "grpc-unix"),
    "grpc-listen-port": (True, "PORT", "grpc-http"),
    "grpc-listen-address": (True, "IP-ADDRESS", "grpc-http"),
    "grpc-tls-certificate": (True, "FILEPATH", "grpc-http"),
    "grpc-tls-private-key": (True, "FILEPATH", "grpc-http"),
    "grpc-tls-chain-certificate": (True, "FILEPATH", "grpc-http"),
}

# Groups whose members exclude each other (optparse ``<|>``/``asum``).
_EXCLUSIVE = {("db", "db-split"), ("grpc-unix", "grpc-http")}
_REPEATABLE = {"grpc-tls-chain-certificate"}  # ``many`` (CliArgs.hs:331-373)

# Flags cardano-config's ``parseCliArgs`` does not have (Parsers.hs:12-19).
_NODE_ONLY = (
    "delegation-certificate",
    "signing-key",
    "non-producing-node",
    "mempool-capacity-override",
    "no-mempool-capacity-override",
)

USAGE = """Usage: python -m vibe.cardano.node run
  [--topology FILEPATH]
  [--database-path FILEPATH |
    --immutable-database-path FILEPATH --volatile-database-path FILEPATH]
  [--validate-db] [--socket-path FILEPATH]
  [--tracer-socket-network-accept HOST:PORT | --tracer-socket-network-connect HOST:PORT |
    --tracer-socket-path-accept FILEPATH | --tracer-socket-path-connect FILEPATH]
  [--config FILEPATH]
  [--byron-delegation-certificate FILEPATH] [--byron-signing-key FILEPATH]
  [--shelley-kes-key FILEPATH | --shelley-kes-agent-socket SOCKET_FILEPATH]
  [--shelley-vrf-key FILEPATH] [--shelley-operational-certificate FILEPATH]
  [--shelley-bls-key FILEPATH] [--bulk-credentials-file FILEPATH]
  [--start-as-non-producing-node]
  [--host-addr IPV4] [--host-ipv6-addr IPV6] [--port PORT]
  [--mempool-capacity-override BYTES | --no-mempool-capacity-override]
  [--grpc-enable] [--grpc-socket-path FILEPATH |
    [--grpc-listen-address IP-ADDRESS] --grpc-listen-port PORT [TLS options]]

Run the node. Flags, defaults and meanings are those of `cardano-node run`
(cardano-node 11.2.4); see docs/reference/cli-reference.md.
"""


def _bounded(name: str, text: str, lo: int, hi: int) -> int:
    """cardano-config ``bounded`` (CliArgs.hs:644-670): plain decimal, range-checked."""
    digits = text[1:] if text.startswith("-") else text
    if not digits or not digits.isascii() or not digits.isdigit():
        raise CliParseError(f"{name} must be a decimal number, but was: {text}")
    value = int(text)
    if value < lo:
        raise CliParseError(f"{name} must not be less than {lo}")
    if value > hi:
        raise CliParseError(f"{name} must not be greater than {hi}")
    return value


_SYMBOL_CHARS = frozenset("!@#$%&*+./<=>?\\^|:-~")


def _ghc_read_integer(text: str) -> int | None:
    """``reads @Int`` that consumes all of ``text`` (GHC ``GHC.Read.readNumber``
    over ``Text.Read.Lex``): optional parentheses, a ``-`` symbol token, then a
    decimal, ``0x``/``0X`` hexadecimal or ``0o``/``0O`` octal literal; spaces
    may precede any token but nothing may follow the last one. A fraction or
    exponent is not an integer and fails. ``None`` when it does not parse.
    """
    i, n = 0, len(text)

    def ws() -> None:
        nonlocal i
        while i < n and text[i].isspace():
            i += 1

    def literal() -> int | None:
        nonlocal i
        ws()
        if i >= n or not text[i].isascii() or not text[i].isdigit():
            return None
        if text[i] == "0" and i + 2 <= n and text[i + 1] in "xXoO":
            base = 16 if text[i + 1] in "xX" else 8
            digits = "0123456789abcdefABCDEF" if base == 16 else "01234567"
            j = i + 2
            while j < n and text[j] in digits:
                j += 1
            if j > i + 2:
                value, i = int(text[i + 2 : j], base), j
                return value
        j = i
        while j < n and text[j].isascii() and text[j].isdigit():
            j += 1
        if j < n and text[j] in ".eE" and j + 1 < n and text[j + 1].isdigit():
            return None  # a fractional number: not an Int
        value, i = int(text[i:j]), j
        return value

    def number() -> int | None:
        nonlocal i
        ws()
        if i < n and text[i] == "(":
            i += 1
            value = number()
            ws()
            if value is None or i >= n or text[i] != ")":
                return None
            i += 1
            return value
        if i < n and text[i] == "-":
            if i + 1 < n and text[i + 1] in _SYMBOL_CHARS:
                return None  # lexes as a longer operator symbol
            i += 1
            value = literal()
            return None if value is None else -value
        return literal()

    value = number()
    return value if value is not None and i == n else None


def _read_auto(flag: str, text: str, bits: int, signed: bool) -> int:
    """optparse-applicative ``auto`` at a fixed-width integral type: ``reads``
    must consume the whole argument, and the ``Int`` it reads is narrowed with
    ``fromIntegral``, which wraps (``Read Word32``/``Read Int32`` in GHC.Read).
    """
    value = _ghc_read_integer(text)
    if value is None:
        raise CliParseError(f"option --{flag}: cannot parse value `{text}'")
    value %= 2**bits
    if signed and value >= 2 ** (bits - 1):
        value -= 2**bits
    return value


def _ipv4(text: str) -> str:
    """``parseNodeHostIPv4Address`` (CliArgs.hs:413-422)."""
    try:
        return str(ipaddress.IPv4Address(text))
    except ValueError:
        raise CliParseError(
            f"Failed to parse IPv4 address: {text}. If you want to specify an IPv6 "
            "address, use --host-ipv6-addr option."
        ) from None


def _ipv6(text: str) -> str:
    """``parseNodeHostIPv6Address`` (CliArgs.hs:424-433)."""
    try:
        return str(ipaddress.IPv6Address(text))
    except ValueError:
        raise CliParseError(
            f"Failed to parse IPv6 address: {text}. If you want to specify an IPv4 "
            "address, use --host-addr option."
        ) from None


def _host_port(text: str) -> tuple[str, int]:
    """``parseHostPort`` (CliArgs.hs:534-567): ``HOST:PORT``, IPv6 bracketed."""
    if text.startswith("["):
        host, sep, rest = text[1:].partition("]")
        if not sep or not rest.startswith(":"):
            raise CliParseError(f"parseHostPort: could not parse HOST:PORT from {text!r}")
        port_text = rest[1:]
    else:
        host, sep, port_text = text.rpartition(":")
        if not sep:
            raise CliParseError("parseHostPort: missing port.")
    if not host:
        raise CliParseError("parseHostPort: empty host.")
    if not port_text.isascii() or not port_text.isdigit():
        raise CliParseError(f"parseHostPort: non-numeric port {port_text!r}")
    port = int(port_text)
    if port > _WORD16_MAX:
        raise CliParseError(f"parseHostPort: port {port} out of range: 0 - 65535.")
    return host, port


def _scan(tokens: list[str]) -> dict[str, list[str | None]]:
    """Tokenise the flags after ``run`` the way optparse-applicative does."""
    given: dict[str, list[str | None]] = {}
    groups: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if tok in ("-h", "--help"):
            raise CliHelpRequested(USAGE)
        if not tok.startswith("--") or tok == "--":
            raise CliParseError(f"Invalid argument `{tok}'")
        name, eq, inline = tok[2:].partition("=")
        spec = _OPTIONS.get(name)
        if spec is None:
            raise CliParseError(f"Invalid option `--{name}'")
        takes_arg, metavar, group = spec
        value: str | None = None
        if takes_arg:
            if eq:
                value = inline
            elif i < len(tokens):
                value = tokens[i]
                i += 1
            else:
                raise CliParseError(f"The option `--{name}` expects an argument.")
        elif eq:
            raise CliParseError(f"Invalid option `{tok}'")
        if name in given and name not in _REPEATABLE:
            raise CliParseError(f"Invalid option `--{name}'")
        if group is not None:
            for other_group, first in list(groups.items()):
                clash = (group, other_group) in _EXCLUSIVE or (other_group, group) in _EXCLUSIVE
                same_choice = other_group == group and group in {
                    "db",
                    "kes",
                    "tracer",
                    "shutdown-on",
                    "mempool",
                    "grpc-unix",
                }
                if clash or (same_choice and first != name):
                    raise CliParseError(f"Invalid option `--{name}'")
            groups.setdefault(group, name)
        given.setdefault(name, []).append(value)
    return given


def parse_run_command(argv: list[str] | tuple[str, ...]) -> RunArgs:
    """Parse ``run [flags]`` exactly as ``cardano-node`` does.

    Haskell: ``nodeCLIParser`` (Parsers.hs:52-60), a ``run`` subcommand around
    ``nodeRunParser`` (:62-170).
    """
    args = list(argv)
    if not args:
        raise CliParseError("Missing: COMMAND")
    if args[0] in ("-h", "--help"):
        raise CliHelpRequested(USAGE)
    if args[0] != "run":
        raise CliParseError(f"Invalid argument `{args[0]}'")
    given = _scan(args[1:])

    def one(name: str) -> str | None:
        values = given.get(name)
        return values[0] if values else None

    def has(name: str) -> bool:
        return name in given

    db: OnePathForAllDbs | MultipleDbPaths | None = None
    if has("database-path"):
        db = OnePathForAllDbs(one("database-path") or "")
    elif has("immutable-database-path") or has("volatile-database-path"):
        imm, vol = one("immutable-database-path"), one("volatile-database-path")
        if imm is None:
            raise CliParseError("Missing: --immutable-database-path FILEPATH")
        if vol is None:
            raise CliParseError("Missing: --volatile-database-path FILEPATH")
        db = MultipleDbPaths(imm, vol)

    tracer: TracerSocket | None = None
    for name, mode in (
        ("tracer-socket-network-accept", "Accept"),
        ("tracer-socket-network-connect", "Connect"),
    ):
        if has(name):
            host, port = _host_port(one(name) or "")
            tracer = TracerSocket(mode, None, host, port)
    for name, mode in (
        ("tracer-socket-path-accept", "Accept"),
        ("tracer-socket-path-connect", "Connect"),
    ):
        if has(name):
            tracer = TracerSocket(mode, one(name), None, None)

    kes: KESKeyFilePath | KESAgentSocketPath | None = None
    if has("shelley-kes-key"):
        kes = KESKeyFilePath(one("shelley-kes-key") or "")
    elif has("shelley-kes-agent-socket"):
        kes = KESAgentSocketPath(one("shelley-kes-agent-socket") or "")

    shutdown_on: ASlot | ABlock | None = None
    if has("shutdown-on-slot-synced"):
        shutdown_on = ASlot(_bounded("SLOT", one("shutdown-on-slot-synced") or "", 0, _WORD64_MAX))
    elif has("shutdown-on-block-synced"):
        shutdown_on = ABlock(
            _bounded("BLOCK", one("shutdown-on-block-synced") or "", 0, _WORD64_MAX)
        )

    shutdown_ipc = None
    if has("shutdown-ipc"):  # Fd <$> auto (CliArgs.hs parseShutdownIPC): a CInt
        shutdown_ipc = _read_auto("shutdown-ipc", one("shutdown-ipc") or "", 32, signed=True)

    mempool_override = None
    if has("mempool-capacity-override"):  # auto @Word32 (Parsers.hs:201-211)
        mempool_override = _read_auto(
            "mempool-capacity-override", one("mempool-capacity-override") or "", 32, signed=False
        )

    if has("grpc-listen-port"):
        _bounded("PORT", one("grpc-listen-port") or "", 0, _WORD16_MAX)
    elif any(has(n) for n in ("grpc-listen-address", "grpc-tls-certificate")):
        raise CliParseError("Missing: --grpc-listen-port PORT")
    if has("grpc-tls-certificate") != has("grpc-tls-private-key"):
        missing = (
            "--grpc-tls-private-key" if has("grpc-tls-certificate") else "--grpc-tls-certificate"
        )
        raise CliParseError(f"Missing: {missing} FILEPATH")
    if has("grpc-listen-address"):
        try:
            ipaddress.ip_address(one("grpc-listen-address") or "")
        except ValueError:
            raise CliParseError(
                f"Failed to parse IP address: {one('grpc-listen-address')}"
            ) from None

    return RunArgs(
        # strOption: an empty path is a path, not the default.
        config_file=(one("config") or "") if has("config") else DEFAULT_CONFIG_FILE,
        topology_file=(one("topology") or "") if has("topology") else DEFAULT_TOPOLOGY_FILE,
        database_paths=db,
        validate_db=has("validate-db"),
        socket_path=one("socket-path"),
        tracer_socket=tracer,
        byron_delegation_certificate=one("byron-delegation-certificate"),
        byron_signing_key=one("byron-signing-key"),
        shelley_kes=kes,
        shelley_vrf_key=one("shelley-vrf-key"),
        shelley_operational_certificate=one("shelley-operational-certificate"),
        shelley_bls_key=one("shelley-bls-key"),
        bulk_credentials_file=one("bulk-credentials-file"),
        deprecated_byron_delegation_certificate=one("delegation-certificate"),
        deprecated_byron_signing_key=one("signing-key"),
        start_as_non_producing_node=True if has("start-as-non-producing-node") else None,
        deprecated_non_producing_node=True if has("non-producing-node") else None,
        host_addr=_ipv4(one("host-addr") or "") if has("host-addr") else None,
        host_ipv6_addr=_ipv6(one("host-ipv6-addr") or "") if has("host-ipv6-addr") else None,
        port=_bounded("PORT", one("port") or "", 0, _WORD16_MAX) if has("port") else 0,
        shutdown_ipc=shutdown_ipc,
        shutdown_on=shutdown_on,
        mempool_capacity_override=mempool_override,
        no_mempool_capacity_override=has("no-mempool-capacity-override"),
        grpc_enable=True if has("grpc-enable") else None,
        grpc_flags=tuple(n for n in given if n.startswith("grpc-") and n != "grpc-enable"),
        node_only_flags=tuple(f"--{n}" for n in _NODE_ONLY if has(n)),
    )
