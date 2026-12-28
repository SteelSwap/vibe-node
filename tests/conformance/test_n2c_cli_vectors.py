"""cardano-cli 11.7.0.0 against a live cardano-node 11.2.4, replayed through vibe (m7.8.17a, N2C-16).

``tests/conformance/vectors/network/n2c_cli.jsonl`` is the oracle:
``infra/ledger-oracle/scripts/n2c_cli_capture.py`` (through
``n2c_cli_capture_devnet.sh``) ran every command of the Haskell node's own
``hprop_cli_queries`` test (cardano-node
cardano-testnet/test/cardano-testnet-test/Cardano/Testnet/Test/Cli/Query.hs:80-541),
``cardano-cli ping`` in version-query mode and three ``transaction submit``
cases against a peerless 11.2.4 node on a freshly forged Conway chain, with a
recording proxy between cardano-cli and the node's Unix socket. Every N2C
byte both sides wrote is in the transcript, connection by connection. The
expected bytes here are that capture: Haskell's output. None are written from
vibe's encoders.

What is checked:

1. the proxy forwards verbatim and records the SDUs exactly (``encodeSDU``/
   ``decodeSDUHeader``, network-mux/src/Network/Mux/Codec.hs:39-90);
2. the differential compares the way the C3 gate needs (exit code, stdout,
   stderr, N2C bytes; ``syncProgress`` bracketed by two Haskell runs);
3. the capture is the 11.2.4 node and cardano-cli 11.7.0.0, from the pinned
   toolbox image, and holds every command once;
4. ``query tip``'s stdout has the key set of Haskell's golden
   (cardano-testnet/test/cardano-testnet-test/files/golden/queries/tipOut.json)
   and the capture chain's tip;
5. vibe's handshake server writes Haskell's exact reply to cardano-cli's
   proposals;
6. so does vibe's running listener, and after a version query it ends the
   connection at once, as the 11.2.4 node did in the capture;
7. every client message decodes in its protocol state with vibe's codecs and
   payload codecs and re-encodes to the same bytes;
8. so does every server reply;
9. each LocalStateQuery connection replayed into vibe's m7.8.12b server over
   the capture's own ledger snapshot gives Haskell's replies, byte for byte,
   and so does the same connection sent to the running listener's socket
   with the node's ``TopLevelConfig`` and a ChainDB over that snapshot
   (the wiring of m7.8.12c);
10. the submit rows: accepted, a ledger rejection, and cardano-cli's
    client-side refusal of a 63-byte signature.

Connections with byte-identical exchanges (cardano-cli opens the same
era-probing LocalStateQuery connection before every query) are tested once,
under the first command that made them. A case vibe cannot pass yet is a
strict xfail in ``tests/conformance/divergences/n2c.toml`` with its owner.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import struct
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoding import MIN_VERSION, Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
    CARDANO_NODE_TO_CLIENT_VERSION_19,
)
from vibe.cardano.consensus.ledger import query as q
from vibe.cardano.consensus.miniprotocol.local_state_query.codec import (
    default_codec_local_state_query,
)
from vibe.cardano.network.block import encode_point, read_point
from vibe.cardano.network.handshake import api as hs_api
from vibe.cardano.network.handshake.codec import (
    decode_handshake_message,
    encode_handshake_message,
)
from vibe.cardano.network.handshake.server import run_n2c_handshake_server
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
from vibe.cardano.network.node_to_client.version import (
    NodeToClientVersion,
    node_to_client_version_codec,
)
from vibe.cardano.network.node_to_client.versions import local_responder_versions
from vibe.tools.oracle import n2c_cli
from vibe.tools.oracle.toolbox import PINNED_IMAGES as TOOLBOX_PINS
from vibe.tools.oracle.toolbox import parse_query_tip

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[2]
TRANSCRIPT = n2c_cli.TRANSCRIPT
META_PATH = n2c_cli.META
FIXTURE = n2c_cli.FIXTURE
TIP_GOLDEN = (
    REPO / "vendor/cardano-node/cardano-testnet/test/cardano-testnet-test"
    "/files/golden/queries/tipOut.json"
)
V19 = CARDANO_NODE_TO_CLIENT_VERSION_19
QV3 = q.QueryVersion.QueryVersion3
N2C_V23 = NodeToClientVersion.NodeToClientV_23
CONWAY_INDEX = 6

_CAPTURED = TRANSCRIPT.is_file()
ROWS: list[n2c_cli.CliRow] = n2c_cli.load_transcript() if _CAPTURED else []
BY_ID = {r.id: r for r in ROWS}
META: dict[str, Any] = json.loads(META_PATH.read_text()) if META_PATH.is_file() else {}


def _need_capture() -> None:
    if not _CAPTURED:
        pytest.skip(
            "n2c_cli.jsonl not captured yet: run infra/ledger-oracle/scripts/n2c_cli_capture_devnet.sh "
            "and copy n2c_cli.jsonl, n2c_cli.meta.json and n2c-cli/ to tests/conformance/vectors/network/"
        )


def _distinct_connections() -> list[tuple[str, dict]]:
    """``(id, connection)`` of every connection whose N2C bytes no earlier one had, in run order."""
    seen: set[str] = set()
    out: list[tuple[str, dict]] = []
    for row in ROWS:
        for i, conn in enumerate(row.connections):
            key = json.dumps(
                {
                    f"{p}/{d}": [m.hex() for m in ms]
                    for (p, d), ms in n2c_cli.messages(conn).items()
                },
                sort_keys=True,
            )
            if key not in seen:
                seen.add(key)
                out.append((f"{row.id}/{i}", conn))
    return out


CONNECTIONS = _distinct_connections()
CONN_IDS = [c for c, _ in CONNECTIONS]
BY_CONN = dict(CONNECTIONS)
LSQ_CONNS = [c for c, conn in CONNECTIONS if n2c_cli.exchanges(conn, n2c_cli.LOCAL_STATE_QUERY)]
FIRST_CONN = [r.id for r in ROWS if r.connections]


# ---------------------------------------------------------------------------
# 1. the recording proxy (Codec.hs:39-90)
# ---------------------------------------------------------------------------


def _sdu(mode: int, proto: int, payload: bytes, ts: int = 0) -> bytes:
    """``encodeSDU``: u32 timestamp, mode bit 15 | u15 protocol, u16 length (Codec.hs:39-53)."""
    return struct.pack(">IHH", ts, (0x8000 if mode else 0) | proto, len(payload)) + payload


@contextlib.contextmanager
def _sockets() -> Iterator[tuple[str, str]]:
    d = tempfile.mkdtemp(prefix="vn-px-")
    try:
        yield os.path.join(d, "up.sock"), os.path.join(d, "px.sock")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _recv_all(s: socket.socket) -> bytes:
    data = b""
    while chunk := s.recv(65536):
        data += chunk
    return data


@pytest.mark.parametrize("closer", ["client", "server"])
def test_proxy_forwards_verbatim(closer: str) -> None:
    """Bytes go through unchanged both ways, SDUs are recorded as sent, and a close propagates."""
    # 12,288 bytes, the socket bearer's SDU size (Bearer.hs:79-87): one CBOR byte string.
    big = b"\x59\x2f\xfd" + bytes(range(256)) * 47 + bytes(253)
    c2s = [_sdu(0, 0, b"\x82\x00\xa0", ts=1), _sdu(0, 7, b"\x81\x08", ts=2), _sdu(0, 7, big, ts=3)]
    s2c = [
        _sdu(1, 0, b"\x83\x01\x19\x80\x17\x82\x18\x2a\xf4", ts=9),
        _sdu(1, 7, b"\x81\x01", ts=10),
    ]
    with _sockets() as (up_path, px_path):
        up = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        up.bind(up_path)
        up.listen(1)
        got_server: list[bytes] = []

        def server() -> None:
            conn, _ = up.accept()
            if closer == "client":
                # Read to the client's close, then answer and close.
                got_server.append(_recv_all(conn))
            # Several SDUs in one write, then the close.
            conn.sendall(b"".join(s2c))
            conn.close()

        t = threading.Thread(target=server)
        t.start()
        proxy = n2c_cli.RecordingProxy(px_path, up_path)
        proxy.session = "s"
        try:
            cl = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            cl.connect(px_path)
            wire = b"".join(c2s)
            if closer == "client":
                # Split across sends, mid-header and mid-payload.
                for a, b in ((0, 5), (5, 17), (17, len(wire))):
                    cl.sendall(wire[a:b])
                    time.sleep(0.02)
                cl.shutdown(socket.SHUT_WR)
            back = _recv_all(cl)
            cl.close()
            t.join(5)
            conns = proxy.take("s", timeout=5)
        finally:
            proxy.close()
            up.close()
    assert back == b"".join(s2c)
    assert len(conns) == 1
    conn = conns[0]
    if closer == "client":
        assert got_server == [b"".join(c2s)]
    assert conn["closed_by"] == closer
    assert sorted(conn["close_order"]) == ["client", "server"]
    recorded = [
        _sdu(s["mode"], s["proto"], bytes.fromhex(s["payload_hex"]), s["ts"])
        for s in conn["sdus"]
        if s["dir"] == "s2c"
    ]
    assert recorded == s2c
    if closer == "client":
        sent = [
            _sdu(s["mode"], s["proto"], bytes.fromhex(s["payload_hex"]), s["ts"])
            for s in conn["sdus"]
            if s["dir"] == "c2s"
        ]
        assert sent == c2s
    msgs = n2c_cli.messages(conn)
    assert msgs[(7, "s2c")] == [b"\x81\x01"]


def test_proxy_keeps_a_partial_sdu_as_raw_bytes() -> None:
    """A stream that ends inside an SDU is recorded as ``raw_hex``; forwarding is unchanged."""
    items: list[dict] = []
    p = n2c_cli.capture_module().SduParser("c2s", items.append)
    wire = _sdu(0, 7, b"\x81\x08") + _sdu(0, 7, b"\x81\x05")[:6]
    p.feed(wire[:3])
    p.feed(wire[3:])
    p.finish()
    assert items == [
        {"dir": "c2s", "ts": 0, "mode": 0, "proto": 7, "payload_hex": "8108"},
        {"dir": "c2s", "raw_hex": wire[10:].hex()},
    ]


def test_messages_split_on_term_boundaries_not_sdus() -> None:
    """Payloads of one protocol and direction are one byte stream (``Network.Mux.Ingress``)."""
    query = bytes.fromhex("8203820082028101")
    conn = {
        "sdus": [
            {"dir": "c2s", "proto": 7, "payload_hex": "8108" + query[:3].hex()},
            {"dir": "c2s", "proto": 0, "payload_hex": "8200a0"},
            {"dir": "c2s", "proto": 7, "payload_hex": query[3:].hex() + "8105"},
        ]
    }
    msgs = n2c_cli.messages(conn)
    assert msgs[(7, "c2s")] == [b"\x81\x08", query, b"\x81\x05"]
    assert msgs[(0, "c2s")] == [b"\x82\x00\xa0"]


# ---------------------------------------------------------------------------
# 2. the differential
# ---------------------------------------------------------------------------


def _row(cid: str, stdout: str = "{}", rc: int = 0, stderr: str = "", lsq: str = "820406") -> Any:
    conn = {
        "sdus": [
            {
                "dir": "c2s",
                "proto": 7,
                "payload_hex": "8108" + "8203820082028101" + "8105" + "8107",
            },
            {"dir": "s2c", "proto": 7, "payload_hex": "8101" + lsq},
        ]
    }
    return n2c_cli.CliRow(cid, ("cardano-cli",), rc, stdout, None, None, stderr, (conn,))


def _tip(progress: str) -> str:
    return json.dumps({"block": 1, "era": "Conway", "slot": 2, "syncProgress": progress})


def _fake_runner(script: dict[str, list[Any]]) -> Callable[[str, Any], Any]:
    """Each call takes the next row scripted for its side."""

    def run(side: str, spec: Any) -> Any:
        return script[f"{spec.id}:{side}"].pop(0)

    return run


_SPECS = (
    n2c_cli.CommandSpec("query-tip", ("cardano-cli",)),
    n2c_cli.CommandSpec("query-era-history", ("cardano-cli",)),
    n2c_cli.CommandSpec("submit-valid", ("cardano-cli",), stateful=True),
)


def _script(**vibe: Any) -> dict[str, list[Any]]:
    tip_h = [_row("query-tip", _tip("99.99")), _row("query-tip", _tip("100.00"))]
    return {
        "query-tip:haskell": tip_h,
        "query-tip:vibe": [vibe.get("tip", _row("query-tip", _tip("100.00")))],
        "query-era-history:haskell": [_row("query-era-history")] * 2,
        "query-era-history:vibe": [vibe.get("era", _row("query-era-history"))],
        "submit-valid:haskell": [_row("submit-valid")],
        "submit-valid:vibe": [vibe.get("submit", _row("submit-valid"))],
    }


@pytest.mark.parametrize(
    ("label", "vibe", "field"),
    [
        ("one LSQ result byte", {"era": _row("query-era-history", lsq="820405")}, "s2c"),
        ("exit code", {"submit": _row("submit-valid", rc=1)}, "exit_code"),
        ("stderr", {"era": _row("query-era-history", stderr="Error")}, "stderr"),
        ("syncProgress outside", {"tip": _row("query-tip", _tip("99.98"))}, "stdout.syncProgress"),
    ],
)
def test_differential_compares_like_haskell(label: str, vibe: dict, field: str) -> None:
    """One change on vibe's side is exactly one difference; equal runs are none."""
    same = n2c_cli.run_differential(
        None, None, 42, runner=_fake_runner(_script()), commands=_SPECS
    )
    assert same.ok and same.differences == []
    # vibe's syncProgress may equal either bracketing Haskell run.
    lower = n2c_cli.run_differential(
        None,
        None,
        42,
        runner=_fake_runner(_script(tip=_row("query-tip", _tip("99.99")))),
        commands=_SPECS,
    )
    assert lower.ok
    report = n2c_cli.run_differential(
        None, None, 42, runner=_fake_runner(_script(**vibe)), commands=_SPECS
    )
    assert len(report.differences) == 1, (label, report.differences)
    assert field in report.differences[0].field, report.differences
    assert not report.ok
    json.dumps(report.to_json())


def test_differential_runs_haskell_vibe_haskell() -> None:
    """Queries run Haskell, vibe, Haskell; stateful commands once per side, Haskell first."""
    calls: list[str] = []

    def run(side: str, spec: Any) -> Any:
        calls.append(f"{spec.id}:{side}")
        return _row(spec.id, _tip("100.00") if spec.id == "query-tip" else "{}")

    skipped = n2c_cli.CommandSpec("query-x", ("cardano-cli",), skip="not run")
    report = n2c_cli.run_differential(None, None, 42, runner=run, commands=(*_SPECS, skipped))
    assert report.ok
    assert calls == [
        "query-tip:haskell",
        "query-tip:vibe",
        "query-tip:haskell",
        "query-era-history:haskell",
        "query-era-history:vibe",
        "query-era-history:haskell",
        "submit-valid:haskell",
        "submit-valid:vibe",
    ]
    assert report.runs["query-x"] == {"skipped": "not run"}


def test_differential_flags_an_unstable_haskell_run() -> None:
    """Two Haskell runs that differ outside ``syncProgress`` mean the setup is wrong."""
    script = _script()
    script["query-era-history:haskell"] = [
        _row("query-era-history"),
        _row("query-era-history", lsq="820405"),
    ]
    report = n2c_cli.run_differential(None, None, 42, runner=_fake_runner(script), commands=_SPECS)
    assert report.differences == []
    assert len(report.haskell_unstable) == 1
    assert not report.ok


def test_diff_refuses_on_macos(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """``--diff`` reports that Unix sockets do not cross the Docker Desktop VM."""
    monkeypatch.setattr(n2c_cli.sys, "platform", "darwin")
    rc = n2c_cli.main(["--diff", "--haskell-socket", "a", "--vibe-socket", "b", "--magic", "42"])
    assert rc == 2
    assert "Docker Desktop VM" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 3-4. the capture and query tip
# ---------------------------------------------------------------------------


def test_capture_is_the_11_2_4_node() -> None:
    _need_capture()
    assert META["node_version"].startswith("cardano-node 11.2.4 ")
    assert "git rev 206291115de9cc2c6661827e60748468062f421b" in META["node_version"]
    assert META["cli_version"].startswith("cardano-cli 11.7.0.0 ")
    assert META["built_from_base"] is True
    pins = {d for p in TOOLBOX_PINS for d in (p.manifest_digest, p.config_digest)}
    assert META["base_image_id"] in pins
    assert META["network_magic"] == 42
    assert [r.id for r in ROWS] == [c.id for c in n2c_cli.COMMANDS]
    assert n2c_cli.check_transcript(ROWS) == []
    assert n2c_cli.main(["--check"]) == 0


def test_query_tip_stdout() -> None:
    """``query tip`` prints Haskell's golden key set and the capture chain's tip."""
    _need_capture()
    row = BY_ID["query-tip"]
    assert row.exit_code == 0 and row.stderr == ""
    out = json.loads(row.stdout or "")
    if TIP_GOLDEN.is_file():
        assert set(out) == set(json.loads(TIP_GOLDEN.read_text()))
    assert set(out) == {
        "block",
        "epoch",
        "era",
        "hash",
        "slot",
        "slotInEpoch",
        "slotsToEpochEnd",
        "syncProgress",
    }
    tip = parse_query_tip(row.stdout or "")
    chain = json.loads((FIXTURE / "chain.json").read_text())
    assert (tip.slot, bytes(tip.hash).hex()) == (chain["tip_slot"], chain["tip_hash"])
    assert out["block"] == META["tip"]["block"]
    # The golden's "Dijkstra" is cardano-testnet's testEra; this chain is Conway
    # (GetCurrentEra answers 6 in the same session).
    assert out["era"] == "Conway"
    eras = [
        e.replies[0]
        for c in row.connections
        for e in n2c_cli.exchanges(c, n2c_cli.LOCAL_STATE_QUERY)
        if e.sent == bytes.fromhex("8203820082028101")
    ]
    assert eras and all(r == b"\x82\x04\x06" for r in eras)


# ---------------------------------------------------------------------------
# 5-6. the handshake
# ---------------------------------------------------------------------------


def _first_handshake(cmd: str) -> tuple[bytes, bytes]:
    _need_capture()
    conn = BY_ID[cmd].connections[0]
    (ex,) = n2c_cli.exchanges(conn, n2c_cli.HANDSHAKE)
    (reply,) = ex.replies
    return ex.sent, reply


@pytest.mark.parametrize("cmd", FIRST_CONN or ["not-captured"])
def test_cli_proposal_gets_haskells_reply(cmd: str) -> None:
    """The vibe handshake server answers cardano-cli's real proposal with Haskell's bytes."""
    proposal, reply = _first_handshake(cmd)
    run = run_n2c_handshake_server(
        proposal, local_responder_versions(META["network_magic"], lambda v, b, d: None)
    )
    assert run.reply == reply


async def _listener(
    magic: int, chain_db: Any = None, top_level_config: Any = None
) -> tuple[str, asyncio.Event, asyncio.Task, str]:
    from vibe.cardano.node.inbound_server import run_n2c_server

    tmp = tempfile.mkdtemp(prefix="vn-cli-")
    path = os.path.join(tmp, "node.socket")
    shutdown = asyncio.Event()
    task = asyncio.create_task(
        run_n2c_server(path, magic, chain_db, None, shutdown, top_level_config=top_level_config)
    )
    for _ in range(500):
        if os.path.exists(path):
            break
        await asyncio.sleep(0.01)
    return path, shutdown, task, tmp


async def _read_sdu(reader: asyncio.StreamReader, timeout: float) -> tuple[int, bytes] | None:
    """The next SDU, or ``None`` at the end of the connection or after ``timeout``."""
    try:
        header = await asyncio.wait_for(reader.readexactly(8), timeout)
        _ts, mode_proto, length = struct.unpack(">IHH", header)
        return mode_proto, await asyncio.wait_for(reader.readexactly(length), timeout)
    except asyncio.IncompleteReadError, ConnectionError, TimeoutError:
        return None


async def _handshake_on_listener(proposal: bytes, reply: bytes) -> tuple[Any, Any, Any]:
    path, shutdown, task, tmp = await _listener(META["network_magic"])
    reader, writer = await asyncio.open_unix_connection(path)
    writer.write(_sdu(0, 0, proposal))
    await writer.drain()
    got = b""
    while len(got) < len(reply):
        sdu = await _read_sdu(reader, 2.0)
        assert sdu is not None, "the listener closed before replying"
        assert sdu[0] == 0x8000
        got += sdu[1]
    assert got == reply

    async def stop() -> None:
        writer.close()
        shutdown.set()
        await asyncio.wait_for(task, 10)
        shutil.rmtree(tmp, ignore_errors=True)

    return reader, writer, stop


@pytest.mark.parametrize("cmd", FIRST_CONN or ["not-captured"])
async def test_running_listener_handshake(cmd: str) -> None:
    """``run_n2c_server`` gets the proposal and writes the same bytes as the 11.2.4 node."""
    proposal, reply = _first_handshake(cmd)
    _reader, _writer, stop = await _handshake_on_listener(proposal, reply)
    await stop()


async def test_version_query_connection_closes_like_haskell() -> None:
    """After ``MsgQueryReply`` the 11.2.4 node ends the connection at once.

    ``ConnectionHandler`` writes ``HandshakeConnectionQuery`` to its promise
    and then ``threadDelay handshake_QUERY_SHUTDOWN_DELAY`` (20 s,
    ConnectionHandler.hs:475-479); the connection manager reads the promise and
    ``terminateInboundWithErrorOrQuery`` removes the connection
    (ConnectionManager/Core.hs:903-905, 997-1075) and returns ``Disconnected``,
    on which the server closes the socket (Server.hs:241-248), so the socket
    closes before the delay is over. The capture measured it: the node's end of
    the ``ping-query`` connection closed within a few milliseconds of the reply,
    before cardano-cli closed its own. vibe's listener closes it too (M7.8.1d).
    """
    proposal, reply = _first_handshake("ping-query")
    assert reply.startswith(b"\x82\x03")  # MsgQueryReply
    conn = BY_ID["ping-query"].connections[0]
    reply_at = max(s["at_ms"] for s in conn["sdus"] if s["dir"] == "s2c")
    assert conn["closed_by"] == "server"
    assert conn["close_ms"]["server"] - reply_at < 1000
    reader, _writer, stop = await _handshake_on_listener(proposal, reply)
    try:
        assert await asyncio.wait_for(reader.read(1), 2.0) == b"", "data after MsgQueryReply"
    except TimeoutError:
        pytest.fail("the listener held the version-query connection open (Haskell closes it)")
    finally:
        await stop()


# ---------------------------------------------------------------------------
# 7-8. every message through vibe's codecs
# ---------------------------------------------------------------------------


def _raw(b: bytes) -> bytes:
    return b


def _read_raw(d: Decoder) -> bytes:
    return d.with_slice(lambda d: d.skip_term())[1]  # type: ignore[attr-defined]


def _word64(n: int) -> bytes:
    e = Encoder(MIN_VERSION)
    e.encode_word64(n)
    return e.result()


def _lsq(results: bool) -> Any:
    """The node's LocalStateQuery codec at NodeToClientV_23 (NodeToClient.hs:215-223).

    With ``results`` it is the node's own, ``default_codec_local_state_query``;
    without, the same codec with the result payloads kept as raw bytes, so a
    client message is checked even where no result codec exists yet.
    """
    if results:
        return default_codec_local_state_query(V19, N2C_V23)
    return lsq_codec.cardano_codec_local_state_query(
        N2C_V23,
        encode_point,
        lambda d: read_point(d, hash_size=None),
        lambda query: q.query_encode_node_to_client(query, QV3, V19),
        lambda d: q.query_decode_node_to_client(d, QV3, V19),
        lambda _q, r: r,
        lambda _q, d: _read_raw(d),
    )


def _ltm() -> Any:
    """The node's LocalTxMonitor codec: GenTxId, GenTx and ``Serialise SlotNo`` (``encodeWord64``)."""
    from vibe.cardano.serialization import gentx

    return ltm_codec.cardano_codec_local_tx_monitor(
        N2C_V23,
        gentx.encode_gentxid,
        gentx.decode_gentxid,
        gentx.encode_gentx,
        gentx.decode_gentx,
        _word64,
        lambda d: d.decode_word64(),
    )


def _lts() -> Any:
    """The node's LocalTxSubmission codec (``cTxSubmissionCodec``, NodeToClient.hs:209-213)."""
    from vibe.cardano.consensus.miniprotocol.local_tx_submission.codec import (
        default_codec_local_tx_submission,
    )

    return default_codec_local_tx_submission(V19)


def _check_lsq(conn: dict, side: str) -> int:
    """Walk the LocalStateQuery state machine (Type.hs) over the connection's exchanges."""
    codec = _lsq(results=side == "s2c")
    state: tuple[Any, Any] = (lsq.StIdle, lsq.STATE_IDLE)
    n = 0
    for ex in n2c_cli.exchanges(conn, n2c_cli.LOCAL_STATE_QUERY):
        msg, rest = codec.decode(*state, ex.sent)
        assert rest == b""
        if side == "c2s":
            assert codec.encode(state[1], msg) == ex.sent
            n += 1
        match msg:
            case lsq.MsgAcquire() | lsq.MsgReAcquire():
                state = (lsq.StAcquiring, lsq.STATE_ACQUIRING)
            case lsq.MsgQuery(query=query):
                state = (lsq.StQuerying, lsq.StateQuerying(query))
            case lsq.MsgRelease():
                state = (lsq.StIdle, lsq.STATE_IDLE)
                continue
            case lsq.MsgDone():
                return n
        (reply,) = ex.replies
        got, rest = codec.decode(*state, reply)
        assert rest == b""
        if side == "s2c":
            assert codec.encode(state[1], got) == reply
            n += 1
        state = (
            (lsq.StIdle, lsq.STATE_IDLE)
            if isinstance(got, lsq.MsgFailure)
            else (lsq.StAcquired, lsq.STATE_ACQUIRED)
        )
    return n


_LTM_BUSY = {5: ltm.StBusyKind.NextTx, 7: ltm.StBusyKind.HasTx, 9: ltm.StBusyKind.GetSizes}


def _check_ltm(conn: dict, side: str) -> int:
    codec = _ltm()
    state: Any = ltm.StIdle
    n = 0
    for ex in n2c_cli.exchanges(conn, n2c_cli.LOCAL_TX_MONITOR):
        if side == "c2s":
            msg, rest = codec.decode(state, ex.sent)
            assert rest == b""
            assert codec.encode(msg) == ex.sent
            n += 1
        # The next state depends on the message's key only (LocalTxMonitor/Type.hs).
        key = n2c_cli.message_key(ex.sent)
        if key == 0:
            return n
        if key == 3:
            state = ltm.StIdle
            continue
        reply_state = (
            ltm.StAcquiring
            if key == 1
            else ltm.StBusy(_LTM_BUSY.get(key, ltm.StBusyKind.GetMeasures))
        )
        (reply,) = ex.replies
        if side == "s2c":
            got, rest = codec.decode(reply_state, reply)
            assert rest == b""
            assert codec.encode(got) == reply
            n += 1
        state = ltm.StAcquired
    return n


def _check_lts(conn: dict, side: str) -> int:
    codec = _lts()
    n = 0
    for ex in n2c_cli.exchanges(conn, n2c_cli.LOCAL_TX_SUBMISSION):
        if side == "c2s":
            msg, rest = codec.decode(lts.StIdle, ex.sent)
            assert rest == b""
            assert codec.encode(msg) == ex.sent
            n += 1
        if not ex.replies:
            continue
        (reply,) = ex.replies
        if side == "s2c":
            got, rest = codec.decode(lts.StBusy, reply)
            assert rest == b""
            assert codec.encode(got) == reply
            n += 1
    return n


def _check_chain_sync(conn: dict, side: str) -> int:
    """Local chain-sync with the N2C arguments (NodeToClient.hs:201-208)."""
    from vibe.cardano.network.chainsync_codec import codec_chain_sync
    from vibe.cardano.network.chainsync_protocol import ChainSyncStateToken as T
    from vibe.cardano.network.node_to_client.local_chain_sync.server import (
        N2C_CHAIN_SYNC_CODEC_ARGS as A,
    )
    from vibe.core.protocols.agency import PeerRole

    codec = codec_chain_sync(
        A.encode_header,
        A.decode_header,
        A.encode_point,
        A.decode_point,
        A.encode_tip,
        A.decode_tip,
        role=PeerRole.Responder,
    )
    n = 0
    for ex in n2c_cli.exchanges(conn, n2c_cli.LOCAL_CHAIN_SYNC):
        if side == "c2s":
            assert codec.encode(codec.decode_in(T.StIdle, ex.sent)) == ex.sent
            n += 1
        key = n2c_cli.message_key(ex.sent)
        tokens = [T.StIntersect] if key == 4 else [T.StNextCanAwait, T.StNextMustReply]
        for token, reply in zip(tokens, ex.replies, strict=False):
            if side == "s2c":
                assert codec.encode(codec.decode_in(token, reply)) == reply
                n += 1
    return n


def _check_handshake(conn: dict, side: str) -> int:
    """``codecHandshake nodeToClientVersionCodec`` (Handshake/Codec.hs:108-192)."""
    n = 0
    for ex in n2c_cli.exchanges(conn, n2c_cli.HANDSHAKE):
        msgs = [(hs_api.HandshakeState.StPropose, ex.sent)] if side == "c2s" else []
        if side == "s2c":
            msgs = [(hs_api.HandshakeState.StConfirm, r) for r in ex.replies]
        for state, wire in msgs:
            msg, used = decode_handshake_message(node_to_client_version_codec, state, wire)
            assert used == len(wire)
            assert encode_handshake_message(node_to_client_version_codec, msg) == wire
            n += 1
    return n


_CHECKS = {
    n2c_cli.HANDSHAKE: _check_handshake,
    n2c_cli.LOCAL_CHAIN_SYNC: _check_chain_sync,
    n2c_cli.LOCAL_TX_SUBMISSION: _check_lts,
    n2c_cli.LOCAL_STATE_QUERY: _check_lsq,
    n2c_cli.LOCAL_TX_MONITOR: _check_ltm,
}


def _round_trip(conn_id: str, side: str) -> None:
    _need_capture()
    conn = BY_CONN[conn_id]
    total = sum(len(ms) for (_p, d), ms in n2c_cli.messages(conn).items() if d == side)
    checked = sum(
        check(conn, side)
        for proto, check in _CHECKS.items()
        if (proto, side) in n2c_cli.messages(conn)
    )
    assert checked == total, f"{checked} of {total} {side} messages checked"


@pytest.mark.parametrize("conn_id", CONN_IDS or ["not-captured"])
def test_client_messages_round_trip(conn_id: str) -> None:
    """Every message cardano-cli sent decodes in its state and re-encodes to the same bytes."""
    _round_trip(conn_id, "c2s")


@pytest.mark.parametrize("conn_id", CONN_IDS or ["not-captured"])
def test_server_replies_round_trip(conn_id: str) -> None:
    """Every message the 11.2.4 node sent decodes (by the query it answers) and re-encodes exactly."""
    _round_trip(conn_id, "s2c")


def _get_cbor_replies() -> list[tuple[str, Any, bytes]]:
    """Each ``QueryIfCurrent (GetCBOR q)`` the node answered: (connection, ``q``, raw result)."""
    from vibe.cardano.consensus.shelley import query as sq

    out: list[tuple[str, Any, bytes]] = []
    for conn_id, conn in CONNECTIONS:
        codec = _lsq(results=False)
        state: tuple[Any, Any] = (lsq.StIdle, lsq.STATE_IDLE)
        for ex in n2c_cli.exchanges(conn, n2c_cli.LOCAL_STATE_QUERY):
            msg, _ = codec.decode(*state, ex.sent)
            match msg:
                case lsq.MsgAcquire() | lsq.MsgReAcquire():
                    state = (lsq.StAcquiring, lsq.STATE_ACQUIRING)
                case lsq.MsgQuery(query=query):
                    state = (lsq.StQuerying, lsq.StateQuerying(query))
                case lsq.MsgRelease():
                    state = (lsq.StIdle, lsq.STATE_IDLE)
                    continue
                case _:
                    break
            got, _ = codec.decode(*state, ex.replies[0])
            if isinstance(msg, lsq.MsgQuery) and isinstance(msg.query, q.BlockQuery):
                block_query = msg.query.query
                if isinstance(block_query, q.QueryIfCurrent) and isinstance(
                    block_query.query, sq.GetCBOR
                ):
                    out.append((conn_id, block_query.query, got.result))
            state = (
                (lsq.StIdle, lsq.STATE_IDLE)
                if isinstance(got, lsq.MsgFailure)
                else (lsq.StAcquired, lsq.STATE_ACQUIRED)
            )
    return out


GET_CBOR_REPLIES = _get_cbor_replies() if _CAPTURED else []


@pytest.mark.parametrize(
    "conn_id, query, raw",
    GET_CBOR_REPLIES or [pytest.param("not-captured", None, b"", id="not-captured")],
    ids=[f"{c}:{type(g.query).__name__}" for c, g, _ in GET_CBOR_REPLIES] or None,
)
def test_get_cbor_inner_results_round_trip(conn_id: str, query: Any, raw: bytes) -> None:
    """The node's ``GetCBOR`` replies, opened: the wrapped Conway result re-encodes exactly (m7.8.13b).

    The s2c round trip keeps a ``GetCBOR`` result as the ``Serialised`` bytes
    (``encodeShelleyResult``'s ``GetCBOR`` case, S:906, :952), so it never
    parses them. Here ``decodeEitherMismatch``'s ``[result]`` is unwrapped
    (Serialisation/Common.hs:73-95), ``tag 24`` opened by vibe's ``GetCBOR``
    decoder, and the bytes inside decoded and re-encoded by the wrapped query's
    own Conway codec: ``DebugNewEpochState`` (``query ledger-state``),
    ``DebugChainDepState`` (``query protocol-state``, ``kes-period-info``,
    ``leadership-schedule``), ``GetPoolState``, ``GetStakeSnapshots`` and
    ``GetPoolDistr2`` as cardano-cli asked the 11.2.4 node for them.
    """
    _need_capture()
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.shelley import query_result as sqr
    from vibe.cardano.consensus.shelley.network_protocol_version import (
        ShelleyNodeToClientVersion,
    )

    v15 = ShelleyNodeToClientVersion.ShelleyNodeToClientVersion15
    assert raw[:1] == b"\x81"  # Right: [result]

    def shelley(query: Any, data: bytes) -> Any:
        return decode_full(
            MIN_VERSION,
            "Result",
            lambda d: sqr.decode_shelley_result(d, v15, CardanoEra.CONWAY, query),
            data,
        )

    inner = shelley(query, raw[1:])
    assert sqr.encode_shelley_result(v15, CardanoEra.CONWAY, query, inner) == raw[1:]
    value = shelley(query.query, inner)
    assert sqr.encode_shelley_result(v15, CardanoEra.CONWAY, query.query, value) == inner


# ---------------------------------------------------------------------------
# 9. LocalStateQuery sessions through vibe's server and the running listener
# ---------------------------------------------------------------------------


class _Pipe:
    def __init__(self) -> None:
        self.q: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def send(self, data: bytes) -> None:
        await self.q.put(data)

    async def recv(self) -> bytes | None:
        return await self.q.get()


class _End:
    """A channel end (``createConnectedChannels``)."""

    def __init__(self, out: _Pipe, inp: _Pipe) -> None:
        self.out, self.inp = out, inp

    async def send(self, data: bytes) -> None:
        await self.out.send(data)

    async def recv(self) -> bytes | None:
        return await self.inp.recv()


def _snapshot_ledger() -> tuple[Any, Any]:
    """The capture's own ledger snapshot as a LedgerDB tip, and the node's ``ExtLedgerCfg``.

    The configuration is the capture's ``configuration.yaml``
    (``build_node_configuration``, ``cardano_ledger_config``) with the
    block configs ``GetSystemStart`` reads (the first era's ``SystemStart``,
    ``getSameConfigValue``, Node.hs:43-56). The LedgerDB's UTxO table is the
    snapshot's ``tables`` file (``valuesMKDecoder``, m7.4.19), which the
    traversing queries read through the forker (m7.8.13c), in chunks of two
    entries so that every range read after the first continues from
    ``PreviousQueryWasUpTo``.
    """
    from datetime import UTC, datetime

    from vibe.cardano.consensus.blockchain_time import SystemStart
    from vibe.cardano.consensus.config.supports_node import ByronBlockConfig, ShelleyBlockConfig
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.consensus.ledger import snapshot as S
    from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg, TopLevelConfig
    from vibe.cardano.consensus.ledger.tables import iter_tables
    from vibe.cardano.consensus.shelley.snapshot_codec import decode_snapshot_tables
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.cardano.storage.ledger_db.ext_ledger import ExtLedgerApplyBlock
    from vibe.cardano.testing.ledger_db_v2 import open_ledger_db

    env = FIXTURE / "env"
    npc = build_node_configuration(
        ["run", "--config", str(env / "configuration.yaml")]
    ).protocol_config
    lcfg = cardano_ledger_config(read_cardano_protocol_params(npc))
    sg = json.loads((env / "shelley-genesis.json").read_text())
    start = SystemStart(
        datetime.strptime(sg["systemStart"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    )
    magic = META["network_magic"]
    block_cfgs = (
        ByronBlockConfig(start, magic),
        *(ShelleyBlockConfig(None, start, magic) for _ in range(6)),
    )
    cfg = ExtLedgerCfg(TopLevelConfig(None, lcfg, block_cfgs, None, None, {}))
    snap = FIXTURE / "snapshot" / json.loads((FIXTURE / "chain.json").read_text())["snapshot"]
    ext = S.decode_ext_ledger_state((snap / "state").read_bytes())
    values = dict(
        iter_tables(decode_snapshot_tables(ext.ledger_state, (snap / "tables").read_bytes()))
    )
    db = open_ledger_db(
        int(sg["securityParam"]),
        ops=ExtLedgerApplyBlock(cfg),
        genesis_fn=lambda: (ext, values),
        query_batch_size=2,
    )
    return cfg, db


async def _replay_lsq(conn: dict) -> None:
    from vibe.cardano.consensus.miniprotocol.local_state_query import server as cs
    from vibe.cardano.network.node_to_client.local_state_query import server as ns
    from vibe.cardano.testing.fakes.chain_db import FakeChainDB
    from vibe.core.resource_registry import with_registry

    cfg, db = _snapshot_ledger()
    cdb = FakeChainDB([], codec=None, ledger_db=db.ldb)
    before = db.handle_balance()
    a, b = _Pipe(), _Pipe()
    client, server_end = _End(a, b), _End(b, a)
    with with_registry() as rr:
        server = cs.local_state_query_server(cfg, cs.chain_db_get_view(cdb, rr), rr)
        task = asyncio.create_task(
            ns.run_local_state_query_server_peer(server, _lsq(results=True), server_end)
        )
        try:
            for i, ex in enumerate(n2c_cli.exchanges(conn, n2c_cli.LOCAL_STATE_QUERY)):
                await client.send(ex.sent)
                for want in ex.replies:
                    recv = asyncio.ensure_future(client.recv())
                    done, _ = await asyncio.wait(
                        {recv, task}, timeout=10, return_when=asyncio.FIRST_COMPLETED
                    )
                    assert recv in done, (
                        f"exchange {i}: no reply to {ex.sent.hex()}; "
                        f"server ended: {task.exception() if task.done() else 'timeout'!r}"
                    )
                    got = recv.result()
                    assert got is not None and got.hex() == want.hex(), f"exchange {i}"
            assert await asyncio.wait_for(task, 5) == (None, b"")
        finally:
            if not task.done():
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
    assert db.handle_balance() == before
    await _replay_lsq_on_listener(conn, cfg, db, cdb)


async def _replay_lsq_on_listener(conn: dict, cfg: Any, db: Any, cdb: Any) -> None:
    """The same connection sent to ``run_n2c_server`` over its Unix socket.

    The listener has the node's ``TopLevelConfig`` and a ChainDB over the
    capture's snapshot, as ``mkHandlers NodeKernelArgs{cfg} NodeKernel{getChainDB}``
    gives ``aStateQueryServer`` (NodeToClient.hs:132-148, 467-479). The recorded
    handshake SDU goes on protocol 0, then each LocalStateQuery exchange as an
    initiator SDU on protocol 7; the responder's protocol-7 bytes for each must
    be that exchange's recorded replies.
    """
    before = db.handle_balance()
    path, shutdown, task, tmp = await _listener(META["network_magic"], cdb, cfg.top_level_config)
    try:
        reader, writer = await asyncio.open_unix_connection(path)
        (hs,) = n2c_cli.exchanges(conn, n2c_cli.HANDSHAKE)
        writer.write(_sdu(0, 0, hs.sent))
        await writer.drain()
        got = b""
        while len(got) < len(hs.replies[0]):
            sdu = await _read_sdu(reader, 5.0)
            assert sdu is not None, "listener: closed before the handshake reply"
            assert sdu[0] == 0x8000, f"listener: SDU {sdu[0]:#06x} before the handshake reply"
            got += sdu[1]
        assert got == hs.replies[0], "listener: handshake reply"
        for i, ex in enumerate(n2c_cli.exchanges(conn, n2c_cli.LOCAL_STATE_QUERY)):
            for at in range(0, len(ex.sent), 12288):
                writer.write(_sdu(0, n2c_cli.LOCAL_STATE_QUERY, ex.sent[at : at + 12288]))
            await writer.drain()
            want = b"".join(ex.replies)
            got = b""
            while len(got) < len(want):
                sdu = await _read_sdu(reader, 10.0)
                assert sdu is not None, (
                    f"listener: exchange {i}: closed with {got.hex()} of {want.hex()}"
                )
                assert sdu[0] == 0x8000 | n2c_cli.LOCAL_STATE_QUERY, (
                    f"listener: exchange {i}: SDU on {sdu[0]:#06x}"
                )
                got += sdu[1]
            assert got.hex() == want.hex(), f"listener: exchange {i}"
        writer.close()
    finally:
        shutdown.set()
        await asyncio.wait_for(task, 10)
        shutil.rmtree(tmp, ignore_errors=True)
    assert db.handle_balance() == before, "listener: a forker was left open"


@pytest.mark.parametrize("conn_id", LSQ_CONNS or ["not-captured"])
def test_lsq_session_through_vibe_server(conn_id: str) -> None:
    """Each LocalStateQuery connection gets Haskell's replies in order, into the server and over the listener."""
    _need_capture()
    asyncio.run(_replay_lsq(BY_CONN[conn_id]))


# ---------------------------------------------------------------------------
# 10. transaction submit
# ---------------------------------------------------------------------------


def _lts_exchanges(cmd: str) -> list[Any]:
    row = BY_ID[cmd]
    return [e for c in row.connections for e in n2c_cli.exchanges(c, n2c_cli.LOCAL_TX_SUBMISSION)]


def test_submit_rows() -> None:
    """Accepted, a ledger rejection, and the 63-byte signature cardano-cli never sends.

    * ``submit-valid``: one ``MsgSubmitTx``, ``MsgAcceptTx [1]``
      (LocalTxSubmission/Codec.hs:118-119), then ``MsgDone [3]``;
    * ``submit-double-spend``: ``MsgRejectTx [2, reason]`` whose reason is
      ``encodeEitherMismatch``'s ``Right``, ``[ns]`` with the Conway ``NS``
      ``[6, payload]`` (``dispatchEncoderErr``, SerialiseNodeToClient.hs:304-306,
      387; Serialisation/Common.hs:540-550); the payload is the Conway
      ``ApplyTxError``, one ``ConwayMempoolFailure`` (tag 7) whose text is the
      one cardano-cli prints;
    * ``submit-short-signature``: cardano-cli decodes the file itself and
      refuses the 63-byte ``SignedDSIGN``, so no connection is made; the node
      sees these bytes only over a raw client (``n2c_submit.jsonl``).
    """
    _need_capture()
    valid = _lts_exchanges("submit-valid")
    assert [n2c_cli.message_key(e.sent) for e in valid] == [0, 3]
    assert valid[0].replies == (b"\x81\x01",)
    assert BY_ID["submit-valid"].exit_code == 0
    assert "Transaction successfully submitted" in (BY_ID["submit-valid"].stdout or "") + (
        BY_ID["submit-valid"].stderr
    )

    double = _lts_exchanges("submit-double-spend")
    assert n2c_cli.message_key(double[0].sent) == 0
    (reject,) = double[0].replies
    assert reject[:2] == b"\x82\x02"
    assert reject[2:5] == b"\x81\x82\x06"
    text = "All inputs are spent. Transaction has probably already been included"
    assert reject[5:] == b"\x81\x82\x07\x78" + bytes([len(text)]) + text.encode()
    assert BY_ID["submit-double-spend"].exit_code == 1
    assert "ConwayMempoolFailure" in BY_ID["submit-double-spend"].stderr

    short = BY_ID["submit-short-signature"]
    assert short.connections == ()
    assert short.exit_code == 1
    assert "PinnedSizedBytes 64: wrong length, expected 64 bytes but got 63" in short.stderr
