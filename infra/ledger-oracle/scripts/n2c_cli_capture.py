#!/usr/bin/env python3
"""Record the N2C traffic of cardano-cli 11.7.0.0 against a live cardano-node 11.2.4.

The evaluator drives a node with ``cardano-cli``, so the N2C bytes
cardano-cli sends, and the bytes the 11.2.4 node answers, are frozen here as
Haskell oracle data. One run records what two modules need:

* m7.8.17a (finding N2C-16): every command of :data:`COMMANDS`.
  ``tests/conformance/test_n2c_cli_vectors.py`` replays them offline through
  vibe's codecs and library servers; ``vibe.tools.oracle.n2c_cli --diff`` runs
  the same commands against vibe and a Haskell node side by side.
* m7.8.1c (EVID-1): the eight handshake cases of :data:`CASES`, the Haskell
  half of the cardano-cli handshake differential. The vibe half,
  ``tests/conformance/network_oracle/capture_n2c_cli.py``, runs the same cases
  with the same binary against vibe's N2C listener;
  ``tests/conformance/test_n2c_cli_handshake_vectors.py`` compares the two.
  Both halves take the case list and the connection row format
  (:func:`handshake_connection`) from here, so they cannot drift apart.

Runs inside the devnet-init image (the pinned 11.2.4 release binaries plus
Debian's python3 3.13; standard library only, no 3.14-only syntax), through
``n2c_cli_capture_devnet.sh``: one network-less container. It reuses the
m7.0.10b pieces next to it: ``apply_tx_corpus.chain`` (a fresh ``conway``
environment, a forged chain, ``db-analyser --store-ledger`` at the ImmutableDB
tip ``S``), ``apply_tx_corpus.Builder``/``mutate_signature`` (signed
transactions, one with a 63-byte signature) and ``apply_tx_corpus.observer``
(a peerless, non-forging node whose tip stays at ``S``).

Every command runs as ``cardano-cli ... --socket-path <proxy>``: a
:class:`RecordingProxy` sits between cardano-cli and the node's socket. It
forwards bytes verbatim in both directions and parses the mux SDU headers off
each byte stream as a side channel (vendor/ouroboros-network
network-mux/src/Network/Mux/Codec.hs:39-90, ``encodeSDU``/``decodeSDUHeader``:
a u32 timestamp, the mode bit 15 with a u15 mini-protocol number, a u16
length, big endian). The N2C mini-protocol numbers are handshake 0, local
chain-sync 5, LocalTxSubmission 6, LocalStateQuery 7 and LocalTxMonitor 9
(cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:123-133).

The command list (:data:`COMMANDS`) is ``hprop_cli_queries`` of the Haskell
node's own test, one entry per ``QueryCmds`` constructor
(cardano-node cardano-testnet/test/cardano-testnet-test/Cardano/Testnet/Test/Cli/Query.hs:80-541,
cardano-testnet/src/Testnet/TestQueryCmds.hs), with the argv Haskell uses, plus
``ping`` in version-query mode and three ``transaction submit`` cases. The
flags were checked against ``cardano-cli <cmd> --help`` in the image.

The handshake cases run after the commands, on the same node, through a
second :class:`RecordingProxy` listening on :data:`SOCKET` (``/ipc/node.socket``,
the path the vibe half gives cardano-cli too, so ``WithHost``'s ``show host``
is the same text, Ping.hs:1420-1432). What cardano-cli does there
(vendor/ouroboros-network at the 11.2.4 pin,
cardano-diffusion/ping/Cardano/Network/Ping.hs): an ``AF_UNIX`` address is
``NodeToClient`` (:1158-1162); it proposes ``foldMapVersions`` over every
``NodeToClientVersion`` (``[minBound .. maxBound]`` = ``[NodeToClientV_23]``)
with ``NodeToClientVersionData {networkMagic = -m, query = mode == query}``
(:1258-1270); a refusal is ``HandshakeException`` (:1276-1281); a
``MsgQueryReply`` prints one ``LogNodeToClientVersionData`` per version
(:1285-1298); after an accept N2C ``ping`` mode does nothing more
(:1389-1392). ``query tip`` and ``transaction submit`` connect through
cardano-api with the same handshake client.

Output, in ``--out``:

* ``n2c_cli.jsonl``: one row per command: ``id``, ``argv`` (paths replaced by
  ``<socket>``, ``<env>/...``, ``<work>/...``), ``exit_code``, ``stdout``
  (or ``stdout_sha256``/``stdout_len`` past 1 MiB), ``stderr`` and
  ``connections``; or ``skipped`` with the reason;
* ``n2c_cli.meta.json``: versions, the image IDs (from the wrapper), the
  network magic, the tip, ``chain.json`` and the handshake proposals seen;
* ``n2c-cli/``: ``chain.json``, ``env/`` (genesis files and configuration, no
  keys) and ``snapshot/<S>_db-analyser``;
* ``n2c_cli_haskell.json``: the handshake cases, one row per case: ``label``,
  ``args``, ``exit_code``, ``timed_out``, ``stdout``, ``stderr``,
  ``connections`` (:func:`handshake_connection`) and ``server_running``.

Copy all four to ``tests/conformance/vectors/network/``.
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import hashlib
import json
import os
import platform
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

# ``apply_tx_corpus`` is imported where it is used: run as a script, this
# directory is ``sys.path[0]``; ``vibe.tools.oracle.n2c_cli`` loads this file
# for :class:`RecordingProxy` and :data:`COMMANDS` only.

#: Mini-protocol numbers (NodeToClient.hs:123-133).
HANDSHAKE = 0
LOCAL_CHAIN_SYNC = 5
LOCAL_TX_SUBMISSION = 6
LOCAL_STATE_QUERY = 7
LOCAL_TX_MONITOR = 9
#: ``decodeSDUHeader``: bit 15 of the second word is the mode (Codec.hs:72-90).
MODE_BIT = 0x8000
SDU_HEADER = struct.Struct(">IHH")
#: Stdout past this size is kept as its sha256 and length.
STDOUT_LIMIT = 1 << 20
COMMAND_TIMEOUT = 180.0
#: How long the proxy waits for both directions of a connection to end once
#: cardano-cli has exited. The 11.2.4 node closes a version-query connection at
#: once (measured in ``n2c_cli.jsonl``, ``ping-query``; the gap entry in
#: docs/specs/gaps/miniprotocols_n2c.md); the bound is for a server that holds
#: it, as vibe's listener did before M7.8.1d (``handshake_QUERY_SHUTDOWN_DELAY``, 20 s,
#: ouroboros-network framework/lib/Ouroboros/Network/Protocol/Handshake.hs:279-283).
DRAIN_TIMEOUT = 30.0

#: The network magic of the capture chain (``apply_tx_corpus.MAGIC``) and of
#: the vibe half's listener.
MAGIC = 42
#: The socket path cardano-cli is given in the handshake cases, on both halves.
SOCKET = "/ipc/node.socket"
#: The transaction file ``submit-wrong-magic`` reads, on both halves.
TX_FILE = "/tx/tx.json"
#: Where the vibe half mounts ``unix_tcp_relay.py`` in its container.
RELAY = "/relay/unix_tcp_relay.py"
#: The image both halves run cardano-cli from.
IMAGE = "vibe-devnet-init:11.2.4"
#: Seconds a handshake case's cardano-cli may run (coreutils ``timeout``, exit
#: code 124). Only ``query-tip`` against a vibe listener with no ledger can hit
#: it: the handshake is all that case compares.
CLI_TIMEOUT_S = 20

#: The handshake cases (m7.8.1c): label -> cardano-cli arguments. Magic 42 is
#: the server's; 2 and 43 are not.
CASES: dict[str, list[str]] = {
    "ping-query": ["ping", "--mode", "query", "-m", str(MAGIC), "-j", "-q", SOCKET],
    "ping-query-text": ["ping", "--mode", "query", "-m", str(MAGIC), "-q", SOCKET],
    "ping-query-wrong-magic": ["ping", "--mode", "query", "-m", "2", "-j", SOCKET],
    "ping-handshake": ["ping", "--mode", "ping", "-m", str(MAGIC), "-j", SOCKET],
    "ping-handshake-wrong-magic": ["ping", "--mode", "ping", "-m", "2", "-j", SOCKET],
    "query-tip-wrong-magic": ["query", "tip", "--socket-path", SOCKET, "--testnet-magic", "43"],
    "submit-wrong-magic": [
        "conway",
        "transaction",
        "submit",
        "--socket-path",
        SOCKET,
        "--testnet-magic",
        "43",
        "--tx-file",
        TX_FILE,
    ],
    "query-tip": ["query", "tip", "--socket-path", SOCKET, "--testnet-magic", str(MAGIC)],
}


# ---------------------------------------------------------------------------
# the recording proxy
# ---------------------------------------------------------------------------


class SduParser:
    """Incremental ``decodeSDUHeader`` over one direction's byte stream (Codec.hs:72-90).

    Parsing is a side channel only: :meth:`feed` never changes the bytes.
    """

    def __init__(self, direction: str, sink) -> None:
        self.direction = direction
        self.sink = sink
        self.buf = b""

    def feed(self, data: bytes) -> None:
        self.buf += data
        while len(self.buf) >= SDU_HEADER.size:
            ts, mode_proto, length = SDU_HEADER.unpack_from(self.buf)
            end = SDU_HEADER.size + length
            if len(self.buf) < end:
                return
            self.sink(
                {
                    "dir": self.direction,
                    "ts": ts,
                    "mode": 1 if mode_proto & MODE_BIT else 0,
                    "proto": mode_proto & ~MODE_BIT & 0xFFFF,
                    "payload_hex": self.buf[SDU_HEADER.size : end].hex(),
                }
            )
            self.buf = self.buf[end:]

    def finish(self) -> None:
        """A partial SDU left at the end of the stream is kept as raw bytes."""
        if self.buf:
            self.sink({"dir": self.direction, "raw_hex": self.buf.hex()})
            self.buf = b""


class Connection:
    """One client connection through the proxy: its SDUs in arrival order and how it ended."""

    def __init__(self, session: object) -> None:
        self.session = session
        self.lock = threading.Lock()
        self.t0 = time.monotonic()
        self.sdus: list[dict] = []
        self.close_order: list[str] = []
        self.close_ms: dict[str, int] = {}
        self.done = threading.Event()

    def _ms(self) -> int:
        return round((time.monotonic() - self.t0) * 1000)

    def record(self, item: dict) -> None:
        """Keep one SDU, with ``at_ms``: when it was complete, in ms since the accept."""
        with self.lock:
            self.sdus.append(item | {"at_ms": self._ms()})

    def closed(self, side: str) -> None:
        with self.lock:
            if side not in self.close_order:
                self.close_order.append(side)
                self.close_ms[side] = self._ms()
            if len(self.close_order) == 2:
                self.done.set()

    def to_json(self) -> dict:
        with self.lock:
            return {
                "sdus": list(self.sdus),
                "closed_by": self.close_order[0] if self.close_order else None,
                "close_order": list(self.close_order),
                "close_ms": dict(self.close_ms),
            }


class RecordingProxy:
    """Accept on ``listen_path``; one upstream connection to ``upstream_path`` per client.

    Bytes are forwarded verbatim, one ``recv`` at a time, in both directions
    (``c2s`` client to server, ``s2c`` server to client). The end of one
    direction (EOF or a reset) is passed on as a half close of the other
    socket's write side, so a close propagates either way and the order of the
    two ends is recorded (``closed_by`` is the side that ended first).
    """

    def __init__(self, listen_path: str, upstream_path: str) -> None:
        self.listen_path = listen_path
        self.upstream_path = upstream_path
        self.session: object = None
        self.connections: list[Connection] = []
        self._lock = threading.Lock()
        self._stop = threading.Event()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(listen_path)
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(listen_path)
        self._server.listen(16)
        self._server.settimeout(0.2)
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            client.settimeout(None)
            conn = Connection(self.session)
            with self._lock:
                self.connections.append(conn)
            try:
                upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                upstream.connect(self.upstream_path)
            except OSError:
                conn.closed("server")
                client.close()
                conn.closed("client")
                continue
            ends = {"n": 2}
            lock = threading.Lock()

            def release(ends=ends, lock=lock, client=client, upstream=upstream) -> None:
                with lock:
                    ends["n"] -= 1
                    last = ends["n"] == 0
                if last:
                    client.close()
                    upstream.close()

            for src, dst, direction, side in (
                (client, upstream, "c2s", "client"),
                (upstream, client, "s2c", "server"),
            ):
                threading.Thread(
                    target=self._pump,
                    args=(src, dst, SduParser(direction, conn.record), conn, side, release),
                    daemon=True,
                ).start()

    @staticmethod
    def _pump(src, dst, parser: SduParser, conn: Connection, side: str, release) -> None:
        try:
            while True:
                try:
                    data = src.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    break
                parser.feed(data)
                try:
                    dst.sendall(data)
                except OSError:
                    break
        finally:
            parser.finish()
            conn.closed(side)
            with contextlib.suppress(OSError):
                dst.shutdown(socket.SHUT_WR)
            release()

    def take(self, session: object, timeout: float = DRAIN_TIMEOUT) -> list[dict]:
        """The connections of ``session``, once each has ended (or ``timeout`` passed)."""
        deadline = time.monotonic() + timeout
        with self._lock:
            conns = [c for c in self.connections if c.session == session]
        for c in conns:
            c.done.wait(max(0.0, deadline - time.monotonic()))
        return [c.to_json() for c in conns]

    def close(self) -> None:
        self._stop.set()
        self._server.close()
        self._thread.join(5)
        with contextlib.suppress(FileNotFoundError):
            os.unlink(self.listen_path)


def relay_connection(rec: dict) -> dict:
    """A ``unix_tcp_relay.py`` record (both byte streams whole) as a :class:`Connection` record.

    The vibe half records through that relay, since a host Unix socket does
    not cross into a container on every Docker host; its streams are split
    with the same :class:`SduParser`.
    """
    sdus: list[dict] = []
    for direction, key in (("c2s", "up_hex"), ("s2c", "down_hex")):
        parser = SduParser(direction, sdus.append)
        parser.feed(bytes.fromhex(rec[key]))
        parser.finish()
    return {"sdus": sdus, "closed_by": rec["closed_by"], "error": rec["error"]}


def handshake_connection(conn: dict) -> dict:
    """A connection as a row of the handshake vectors (``n2c_cli_vibe.json``, ``n2c_cli_haskell.json``).

    ``closed_by`` (the side whose stream ended first), ``error``, and the SDUs,
    the client's then the server's, each with ``from`` (``"cli"`` or
    ``"server"``), the mini-protocol ``num``, ``initiator_dir`` (mode bit 15
    clear, Codec.hs:72-90) and ``payload_hex``; a cut-off tail is
    ``partial_hex``. ``close_order`` and ``close_ms`` are kept where the
    recorder has them.
    """
    sdus: list[dict] = []
    for direction, who in (("c2s", "cli"), ("s2c", "server")):
        for s in conn["sdus"]:
            if s["dir"] != direction:
                continue
            if "raw_hex" in s:
                sdus.append({"from": who, "partial_hex": s["raw_hex"]})
            else:
                sdus.append(
                    {
                        "from": who,
                        "num": s["proto"],
                        "initiator_dir": not s["mode"],
                        "payload_hex": s["payload_hex"],
                    }
                )
    row = {"closed_by": conn["closed_by"], "error": conn.get("error"), "sdus": sdus}
    for key in ("close_order", "close_ms"):
        if key in conn:
            row[key] = conn[key]
    return row


def tx_envelope(tx_cbor: bytes) -> str:
    """cardano-api's text envelope of a Conway tx, as ``vibe.tools.oracle.toolbox.text_envelope_tx``."""
    return json.dumps({"type": "Tx ConwayEra", "description": "", "cborHex": tx_cbor.hex()})


# ---------------------------------------------------------------------------
# the commands
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CommandSpec:
    """One cardano-cli invocation of the oracle.

    ``argv`` is a template: ``{socket}``, ``{magic}``, ``{env}`` and
    ``{work}`` are the socket, network magic, environment directory and
    scratch directory; the other fields (``{pool_id}``, ``{utxo_addr}``,
    ``{utxo_txin}``, ``{stake_addr}``, ``{slot_time}``, ``{tx_valid}``,
    ``{tx_double}``, ``{tx_short}``, ``{txid_valid}``) come from the
    environment's context (:func:`context`). ``stateful`` commands change or
    read the mempool, so the differential runs them once per side.
    ``skip`` holds the reason a command is listed but not run.
    """

    id: str
    argv: tuple[str, ...]
    stateful: bool = False
    skip: str | None = None


def _q(*args: str) -> tuple[str, ...]:
    """``cardano-cli conway query ARGS`` with the connection options after the command name."""
    return (
        "cardano-cli",
        "conway",
        "query",
        args[0],
        "--testnet-magic",
        "{magic}",
        "--socket-path",
        "{socket}",
        *args[1:],
    )


def _mempool(*args: str) -> tuple[str, ...]:
    """``query tx-mempool``: the options come before the subcommand (``--help`` in the image)."""
    return (
        "cardano-cli",
        "conway",
        "query",
        "tx-mempool",
        "--testnet-magic",
        "{magic}",
        "--socket-path",
        "{socket}",
        *args,
    )


def _submit(tx: str) -> tuple[str, ...]:
    return (
        "cardano-cli",
        "conway",
        "transaction",
        "submit",
        "--tx-file",
        tx,
        "--testnet-magic",
        "{magic}",
        "--socket-path",
        "{socket}",
    )


#: The run order, with the ``hprop_cli_queries`` case each command comes from
#: (Query.hs line numbers at cardano-node 20629111). Cases Haskell's own test
#: leaves out (``pure ()``: stake-address-info and drep-state as unstable,
#: slot-number as tested elsewhere) are still captured: the node's answer is
#: the oracle, and the evaluator may run them.
COMMANDS: tuple[CommandSpec, ...] = (
    # ping in version-query mode on the Unix socket (``cardano-cli ping --help``).
    CommandSpec(
        "ping-query",
        (
            "cardano-cli",
            "ping",
            "--mode",
            "query",
            "--network-magic",
            "{magic}",
            "--json",
            "--quiet",
            "{socket}",
        ),
    ),
    CommandSpec("query-tip", _q("tip")),  # Query.hs:158-178
    CommandSpec("query-era-history", _q("era-history")),  # Query.hs:449-451
    CommandSpec("query-protocol-parameters", _q("protocol-parameters")),  # Query.hs:142-156
    CommandSpec("query-utxo-whole", _q("utxo", "--whole-utxo")),  # Query.hs:290-292
    CommandSpec("query-utxo-address", _q("utxo", "--address", "{utxo_addr}")),
    CommandSpec("query-utxo-txin", _q("utxo", "--tx-in", "{utxo_txin}")),
    CommandSpec("query-stake-pools", _q("stake-pools")),  # Query.hs:180-195
    CommandSpec("query-pool-state", _q("pool-state", "--stake-pool-id", "{pool_id}")),
    CommandSpec("query-stake-distribution", _q("stake-distribution")),  # Query.hs:201-218
    CommandSpec("query-spo-stake-distribution-all", _q("spo-stake-distribution", "--all-spos")),
    CommandSpec("query-stake-address-info", _q("stake-address-info", "--address", "{stake_addr}")),
    CommandSpec("query-ledger-state", _q("ledger-state")),  # Query.hs:294-296
    CommandSpec("query-protocol-state", _q("protocol-state")),  # Query.hs:298-300
    CommandSpec(
        "query-stake-snapshot-all", _q("stake-snapshot", "--all-stake-pools")
    ),  # Query.hs:302-304
    CommandSpec("query-gov-state", _q("gov-state")),  # Query.hs:364-376
    CommandSpec("query-constitution", _q("constitution")),  # Query.hs:358-362
    CommandSpec(
        "query-drep-state-all", _q("drep-state", "--all-dreps", "--include-stake")
    ),  # Query.hs:381-398
    CommandSpec(
        "query-drep-stake-distribution-all", _q("drep-stake-distribution", "--all-dreps")
    ),  # Query.hs:406-409
    CommandSpec("query-committee-state", _q("committee-state")),  # Query.hs:424-426
    CommandSpec("query-treasury", _q("treasury")),  # Query.hs:428-430
    CommandSpec("query-proposals-all", _q("proposals", "--all-proposals")),  # Query.hs:432-435
    CommandSpec("query-ratify-state", _q("ratify-state")),  # Query.hs:441-443
    CommandSpec("query-future-pparams", _q("future-pparams")),  # Query.hs:445-447
    CommandSpec("query-ledger-peer-snapshot", _q("ledger-peer-snapshot")),  # Query.hs:437-439
    CommandSpec("query-slot-number", _q("slot-number", "{slot_time}")),  # Query.hs:326-330
    CommandSpec(  # Query.hs:130-140 (pool 1 by id here, by bech32 key there)
        "query-leadership-schedule-current",
        _q(
            "leadership-schedule",
            "--genesis",
            "{env}/shelley-genesis.json",
            "--stake-pool-id",
            "{pool_id}",
            "--vrf-signing-key-file",
            "{env}/pools-keys/pool1/vrf.skey",
            "--current",
        ),
    ),
    CommandSpec(
        "query-kes-period-info",
        _q("kes-period-info", "--op-cert-file", "{env}/pools-keys/pool1/opcert.cert"),
    ),  # Query.hs:307-310
    CommandSpec("query-tx-mempool-info-empty", _mempool("info"), stateful=True),
    CommandSpec("query-tx-mempool-next-tx-empty", _mempool("next-tx"), stateful=True),
    CommandSpec("submit-valid", _submit("{tx_valid}"), stateful=True),
    CommandSpec("query-tx-mempool-info-one", _mempool("info"), stateful=True),
    CommandSpec("query-tx-mempool-next-tx-one", _mempool("next-tx"), stateful=True),
    CommandSpec(
        "query-tx-mempool-tx-exists",
        _mempool("tx-exists", "{txid_valid}"),
        stateful=True,
    ),  # Query.hs:312-324
    CommandSpec("submit-double-spend", _submit("{tx_double}"), stateful=True),
    CommandSpec("submit-short-signature", _submit("{tx_short}"), stateful=True),
    CommandSpec(
        "query-ref-script-size",
        _q("ref-script-size", "--tx-in", "{utxo_txin}"),
        skip="the capture chain holds no reference-script output (Query.hs:332-350 builds one first)",
    ),
    CommandSpec(
        "query-stake-pool-default-vote",
        _q("stake-pool-default-vote", "--spo-key-hash", "{pool_id}"),
        skip="Haskell's own test does not run it (TestQueryStakePoolDefaultVoteCmd -> pure (), Query.hs:306)",
    ),
)


def render(spec: CommandSpec, ctx: dict) -> list[str]:
    """The argv of ``spec`` with every placeholder filled from ``ctx``."""
    return [a.format(**ctx) for a in spec.argv]


def redact(text: str, ctx: dict) -> str:
    """Replace the run's paths with ``<socket>``, ``<env>``, ``<work>`` (longest first)."""
    for key in ("socket", "env", "work"):
        if ctx.get(key):
            text = text.replace(str(ctx[key]), f"<{key}>")
    return text


# ---------------------------------------------------------------------------
# the capture
# ---------------------------------------------------------------------------


def context(out: Path, work: Path) -> dict:
    """Addresses, ids and signed transactions for the commands, built offline."""
    import apply_tx_corpus as corpus

    env = out / "env"
    b = corpus.Builder(out)

    def cli(*argv: str) -> str:
        return corpus.run("cardano-cli", "conway", *argv).stdout.strip()

    def txin_of(i: int) -> str:
        vk = env / "utxo-keys" / f"utxo{i}" / "utxo.vkey"
        return cli(
            "genesis", "initial-txin", "--verification-key-file", str(vk),
            "--testnet-magic", str(corpus.MAGIC),
        )  # fmt: skip

    utxo = [env / "utxo-keys" / f"utxo{i}" for i in (1, 2, 3)]
    addrs = [b.addr(u / "utxo.vkey") for u in utxo]
    sg = json.loads((env / "shelley-genesis.json").read_text())
    funds = (sg.get("extraConfig") or {}).get("initialFunds", {}).get("data") or sg["initialFunds"]

    def lovelace(address: str) -> int:
        info = json.loads(cli("address", "info", "--address", address))
        return int(funds[info["base16"]])

    fee = 200_000
    txins = [txin_of(1), txin_of(2)]
    valid = b.sign(
        b.build([txins[0]], [(addrs[1], lovelace(addrs[0]) - fee)], fee), utxo[0] / "utxo.skey"
    )
    double = b.sign(
        b.build([txins[0]], [(addrs[2], lovelace(addrs[0]) - fee)], fee), utxo[0] / "utxo.skey"
    )
    short = dict(
        b.sign(
            b.build([txins[1]], [(addrs[2], lovelace(addrs[1]) - fee)], fee),
            utxo[1] / "utxo.skey",
        )
    )
    short["cborHex"] = corpus.mutate_signature(
        short["cborHex"], corpus.vkey_hex(utxo[1] / "utxo.vkey"), "short"
    )
    files = {}
    for name, envelope in (("valid", valid), ("double", double), ("short", short)):
        path = work / f"tx-{name}.json"
        path.write_text(json.dumps(envelope))
        files[f"tx_{name}"] = str(path)
    pool_id = cli(
        "stake-pool", "id", "--cold-verification-key-file",
        str(env / "pools-keys" / "pool1" / "cold.vkey"),
    )  # fmt: skip
    stake_addr = cli(
        "stake-address", "build", "--stake-verification-key-file",
        str(env / "stake-delegators" / "delegator1" / "staking.vkey"),
        "--testnet-magic", str(corpus.MAGIC),
    )  # fmt: skip
    start = calendar.timegm(time.strptime(sg["systemStart"], "%Y-%m-%dT%H:%M:%SZ"))
    # A fixed time inside the chain: the system start plus 50 s (slot 500 at 0.1 s).
    slot_time = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start + 50))
    txid_valid = b.txid(valid)
    shutil.rmtree(b.tmp, ignore_errors=True)
    return {
        "magic": str(corpus.MAGIC),
        "env": str(env),
        "work": str(work),
        "utxo_addr": addrs[0],
        "utxo_txin": txins[0],
        "pool_id": pool_id,
        "stake_addr": stake_addr,
        "slot_time": slot_time,
        "txid_valid": txid_valid,
        **files,
    }


def run_command(spec: CommandSpec, ctx: dict, proxy: RecordingProxy) -> dict:
    """Run one command through ``proxy`` and record what it did on the wire."""
    row: dict = {"id": spec.id, "argv": [redact(a, ctx) for a in render(spec, ctx)]}
    if spec.skip:
        row["skipped"] = spec.skip
        return row
    proxy.session = spec.id
    try:
        r = subprocess.run(
            render(spec, ctx), capture_output=True, text=True, timeout=COMMAND_TIMEOUT, check=False
        )
        rc, stdout, stderr = r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired as e:
        rc, stdout, stderr = None, e.stdout or "", e.stderr or ""
        if isinstance(stdout, bytes):
            stdout = stdout.decode(errors="replace")
        if isinstance(stderr, bytes):
            stderr = stderr.decode(errors="replace")
    proxy.session = None
    row["exit_code"] = rc
    stdout = redact(stdout, ctx)
    if len(stdout.encode()) > STDOUT_LIMIT:
        row["stdout_sha256"] = hashlib.sha256(stdout.encode()).hexdigest()
        row["stdout_len"] = len(stdout.encode())
    else:
        row["stdout"] = stdout
    row["stderr"] = redact(stderr, ctx)
    row["connections"] = proxy.take(spec.id)
    return row


def proposals(rows: list[dict]) -> list[str]:
    """Every distinct handshake proposal cardano-cli sent (mini-protocol 0, ``c2s``)."""
    seen: list[str] = []
    for row in rows:
        for conn in row.get("connections", []):
            data = "".join(
                s["payload_hex"]
                for s in conn["sdus"]
                if s.get("dir") == "c2s" and s.get("proto") == HANDSHAKE
            )
            if data and data not in seen:
                seen.append(data)
    return seen


def _version(*argv: str) -> str:
    return subprocess.run(argv, capture_output=True, text=True, check=False).stdout.strip()


def fixture(out: Path, dest: Path) -> None:
    """``n2c-cli/``: chain.json, the environment without keys, and the snapshot."""
    shutil.rmtree(dest, ignore_errors=True)
    (dest / "env").mkdir(parents=True)
    shutil.copy(out / "chain.json", dest / "chain.json")
    for name in (
        "alonzo-genesis.json",
        "byron-genesis.json",
        "configuration.yaml",
        "conway-genesis.json",
        "shelley-genesis.json",
    ):
        shutil.copy(out / "env" / name, dest / "env" / name)
    shutil.copytree(out / "snapshot", dest / "snapshot")


def run_case(label: str, args: list[str], proxy: RecordingProxy, node) -> dict:
    """Run one handshake case (m7.8.1c) through ``proxy`` on :data:`SOCKET`."""
    proxy.session = label
    r = subprocess.run(
        ["timeout", str(CLI_TIMEOUT_S), "cardano-cli", *args],
        capture_output=True,
        text=True,
        timeout=CLI_TIMEOUT_S + 30,
        check=False,
    )
    proxy.session = None
    return {
        "label": label,
        "args": args,
        "exit_code": r.returncode,
        "timed_out": r.returncode == 124,
        "stdout": r.stdout,
        "stderr": r.stderr,
        "connections": [handshake_connection(c) for c in proxy.take(label)],
        "server_running": node.poll() is None,
    }


def capture(out: Path, tx_cbor: Path) -> None:
    import apply_tx_corpus as corpus

    assert corpus.MAGIC == MAGIC, (corpus.MAGIC, MAGIC)
    work = out / "cli-work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    ctx = context(out, work)
    Path(TX_FILE).write_text(tx_envelope(tx_cbor.read_bytes()))
    rows: list[dict] = []
    cases: list[dict] = []
    with corpus.observer(out) as (node, _cli_env, tip, _log):
        upstream = _cli_env[-1]
        listen = str(work / "proxy.socket")
        ctx["socket"] = listen
        proxy = RecordingProxy(listen, upstream)
        try:
            time.sleep(2)
            for spec in COMMANDS:
                row = run_command(spec, ctx, proxy)
                rows.append(row)
                print(
                    json.dumps(
                        {k: row.get(k) for k in ("id", "exit_code", "skipped")}
                        | {"connections": len(row.get("connections", []))}
                    ),
                    flush=True,
                )
                if node.poll() is not None:
                    raise RuntimeError(f"the node exited during {spec.id}")
        finally:
            proxy.close()
        # The handshake cases, after the commands: none of them changes the
        # node's state (the submit is refused at the handshake).
        proxy = RecordingProxy(SOCKET, upstream)
        try:
            for label, args in CASES.items():
                cases.append(run_case(label, args, proxy, node))
                print(json.dumps({k: cases[-1][k] for k in ("label", "exit_code")}), flush=True)
        finally:
            proxy.close()
    (out / "n2c_cli.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    images = {}
    with contextlib.suppress(FileNotFoundError):
        images = json.loads((out / "images.json").read_text())
    haskell = {
        "captured_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "half": "haskell",
        "server": "cardano-node",
        "node_version": _version("cardano-node", "--version"),
        "cardano_cli_version": _version("cardano-cli", "--version"),
        "image": images.get("image", IMAGE),
        "image_id": images.get("image_id", ""),
        "network_magic": MAGIC,
        "script": "infra/ledger-oracle/scripts/n2c_cli_capture.py",
        "cases": cases,
    }
    (out / "n2c_cli_haskell.json").write_text(json.dumps(haskell, indent=2) + "\n")
    meta = {
        "target": "cardano-node 11.2.4",
        "node_version": _version("cardano-node", "--version"),
        "cli_version": _version("cardano-cli", "--version"),
        "arch": platform.machine(),
        **images,
        "network_magic": corpus.MAGIC,
        "tip": tip,
        "chain": json.loads((out / "chain.json").read_text()),
        "handshake_proposals": proposals(rows),
        "context": {
            k: redact(v, ctx) for k, v in ctx.items() if k not in ("socket", "env", "work")
        },
        "script": "infra/ledger-oracle/scripts/n2c_cli_capture.py",
    }
    (out / "n2c_cli.meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    fixture(out, out / "n2c-cli")


def main() -> int:
    import apply_tx_corpus as corpus

    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--out", type=Path, required=True)
    p.add_argument(
        "--tx-cbor",
        type=Path,
        required=True,
        help="cardano-ledger's Conway golden tx.cbor, the tx submit-wrong-magic reads",
    )
    args = p.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    corpus.chain(args.out)
    capture(args.out, args.tx_cbor)
    os.system(f"chmod -R a+rX {args.out}")  # noqa: S605 - readable for the copy back
    return 0


if __name__ == "__main__":
    sys.exit(main())
