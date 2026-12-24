"""vibe's running N2C listener against a live cardano-node 11.2.4, byte for byte.

``run_n2c_server`` is started on a Unix socket and driven the way
``infra/ledger-oracle/scripts/n2c_handshake_capture.py`` drove a peerless
11.2.4 node (module m7.8.1a): one fresh connection per proposal, the proposal
sent as handshake SDUs (mini-protocol 0, initiator direction, at most 12,288
bytes each). The answers are the committed capture,
``tests/conformance/vectors/network/n2c_handshake.jsonl``:

* ``reply``: the node wrote these bytes; vibe must write the same ones;
* ``closed``: the node closed the connection with no reply (a decoder failure
  or the 5,760-byte limit, ``runHandshakeServer`` throws); vibe must too;
* ``no_reply``: the proposal was cut short and the node waited, with no reply
  and no close (``noTimeLimitsHandshake``,
  vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100).

What happens after the reply is read off the Haskell connection handler
(vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
ConnectionHandler.hs:443-479): a refusal (``Left err``) ends the handler, so
the socket closes; an agreed version starts the mux on the socket; a version
query waits ``handshake_QUERY_SHUTDOWN_DELAY`` (20 s, Protocol/Handshake.hs:279-283)
and then closes.

After the handshake the mux runs the four node-to-client mini-protocols
(5, 6, 7 and 9, ``nodeToClientProtocols``,
vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-189),
and a mini-protocol that throws fails the whole mux
(``MiniProtocolException``, vendor/ouroboros-network/network-mux/src/Network/Mux.hs:614-621),
which closes the socket.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import struct
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from vibe.cardano.node.inbound_server import run_n2c_server

pytestmark = [pytest.mark.conformance, pytest.mark.golden]

_ROOT = Path(__file__).resolve().parents[5]
_VECTORS = _ROOT / "tests" / "conformance" / "vectors" / "network"
ROWS = [
    json.loads(x) for x in (_VECTORS / "n2c_handshake.jsonl").read_text().splitlines() if x.strip()
]
META = json.loads((_VECTORS / "n2c_handshake.meta.json").read_text())
MAGIC = META["network_magic"]
_BY_LABEL = {r["label"]: r for r in ROWS}

#: The capture script's SDU size (n2c_handshake_capture.py ``SDU_MAX``).
SDU_MAX = 12288
_RESPONDER = 0x8000


def _sdus(protocol: int, data: bytes) -> bytes:
    """``data`` as initiator-direction SDUs (network-mux Codec.hs:39-53)."""
    out = b""
    for at in range(0, len(data), SDU_MAX):
        chunk = data[at : at + SDU_MAX]
        out += struct.pack(">IHH", 0, protocol, len(chunk)) + chunk
    return out


class Conn:
    """A raw client connection to the N2C socket."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer
        self.eof = False

    async def send(self, protocol: int, data: bytes) -> None:
        self.writer.write(_sdus(protocol, data))
        await self.writer.drain()

    async def read_sdu(self, timeout: float) -> tuple[int, bytes] | None:
        """The next SDU (``(mode|protocol, payload)``), ``None`` at EOF; raises on timeout."""
        try:
            header = await asyncio.wait_for(self.reader.readexactly(8), timeout)
            _ts, mode_proto, length = struct.unpack(">IHH", header)
            payload = await asyncio.wait_for(self.reader.readexactly(length), timeout)
        except asyncio.IncompleteReadError, ConnectionError:
            self.eof = True
            return None
        return mode_proto, payload

    async def read_handshake(self, want: int, timeout: float = 2.0) -> bytes:
        """Handshake bytes until ``want`` arrived or the connection ended."""
        buf = b""
        while len(buf) < want:
            sdu = await self.read_sdu(timeout)
            if sdu is None:
                break
            mode_proto, payload = sdu
            assert mode_proto == _RESPONDER | 0, f"unexpected SDU header {mode_proto:#06x}"
            buf += payload
        return buf

    async def closes_within(self, timeout: float) -> bool:
        """True if the server closes the connection within ``timeout`` (nothing else is sent)."""
        try:
            sdu = await self.read_sdu(timeout)
        except TimeoutError:
            return False
        assert sdu is None, f"unexpected SDU {sdu!r}"
        return True

    def close(self) -> None:
        self.writer.close()


@pytest.fixture
async def n2c_socket() -> AsyncIterator[str]:
    """``run_n2c_server`` on a fresh Unix socket, with no ChainDB, LedgerDB or mempool."""
    tmp = tempfile.mkdtemp(prefix="vn-n2c-")
    path = os.path.join(tmp, "node.socket")
    shutdown = asyncio.Event()
    task = asyncio.create_task(run_n2c_server(path, MAGIC, None, None, None, shutdown))
    for _ in range(500):
        if os.path.exists(path):
            break
        await asyncio.sleep(0.01)
    try:
        yield path
    finally:
        shutdown.set()
        await asyncio.wait_for(task, 10)
        shutil.rmtree(tmp, ignore_errors=True)


async def _connect(path: str) -> Conn:
    reader, writer = await asyncio.open_unix_connection(path)
    return Conn(reader, writer)


async def _handshake_v23(path: str) -> Conn:
    """A connection on which ``NodeToClientV_23`` was agreed (the ``v23`` row)."""
    row = _BY_LABEL["v23"]
    conn = await _connect(path)
    await conn.send(0, bytes.fromhex(row["proposal_hex"]))
    assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
    return conn


def test_capture_covers_every_outcome() -> None:
    """The capture is the 11.2.4 node's (38 proposals, all three outcomes)."""
    assert "11.2.4" in META["node_version"]
    assert len(ROWS) == 38
    assert {r["outcome"] for r in ROWS} == {"reply", "closed", "no_reply"}


@pytest.mark.parametrize("label", [r["label"] for r in ROWS])
async def test_listener_answers_like_haskell(n2c_socket: str, label: str) -> None:
    """Same proposal on a fresh connection, same answer as the 11.2.4 node."""
    row = _BY_LABEL[label]
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(row["proposal_hex"]))
        if row["outcome"] == "reply":
            got = await conn.read_handshake(len(row["reply_hex"]) // 2)
            assert got.hex() == row["reply_hex"]
        elif row["outcome"] == "closed":
            # No reply, and the connection ends (EOF).
            assert await conn.closes_within(1.0), "the server kept the connection open"
        else:
            # No reply and no close: the server keeps waiting for the rest.
            assert not await conn.closes_within(0.5), "the server answered or closed"
    finally:
        conn.close()


def _reply_tag(row: dict) -> int:
    """The message key of a reply, ``[key, ...]`` (one-byte list head, small key)."""
    return bytes.fromhex(row["reply_hex"])[1]


_REFUSED = [r["label"] for r in ROWS if r["outcome"] == "reply" and _reply_tag(r) == 2]
_ACCEPTED = [r["label"] for r in ROWS if r["outcome"] == "reply" and _reply_tag(r) == 1]


@pytest.mark.parametrize("label", _REFUSED)
async def test_refusal_closes_the_connection(n2c_socket: str, label: str) -> None:
    """``MsgRefuse`` ends the connection handler (``Left !err``, ConnectionHandler.hs:443-446)."""
    row = _BY_LABEL[label]
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(row["proposal_hex"]))
        assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


@pytest.mark.parametrize("label", _ACCEPTED)
async def test_agreed_version_keeps_the_connection(n2c_socket: str, label: str) -> None:
    """``MsgAcceptVersion`` starts the mux on the socket (ConnectionHandler.hs:447-474)."""
    row = _BY_LABEL[label]
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(row["proposal_hex"]))
        assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
        assert not await conn.closes_within(0.3)
    finally:
        conn.close()


async def test_query_holds_the_connection_then_closes(
    n2c_socket: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After ``MsgQueryReply`` the node waits ``handshake_QUERY_SHUTDOWN_DELAY``, then closes.

    ConnectionHandler.hs:475-479 and Protocol/Handshake.hs:279-283 (20 s). The
    delay is shortened here; :func:`test_query_shutdown_delay_is_haskells`
    checks its value.
    """
    from vibe.cardano.network.handshake import server as srv

    monkeypatch.setattr(srv, "HANDSHAKE_QUERY_SHUTDOWN_DELAY_S", 0.6)
    row = _BY_LABEL["query"]
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(row["proposal_hex"]))
        assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
        assert not await conn.closes_within(0.2)
        assert await conn.closes_within(2.0)
    finally:
        conn.close()


def test_query_shutdown_delay_is_haskells() -> None:
    """``handshake_QUERY_SHUTDOWN_DELAY = 20`` (Protocol/Handshake.hs:282-283)."""
    from vibe.cardano.network.handshake import server as srv

    assert srv.HANDSHAKE_QUERY_SHUTDOWN_DELAY_S == 20.0


async def test_proposal_in_two_sdus_is_answered(n2c_socket: str) -> None:
    """The driver keeps reading until the proposal is complete (``runDecoderWithLimit``,
    Driver/Limits.hs:281-330, over ``bearerAsChannel``, network-mux Types.hs:507-518).
    """
    row = _BY_LABEL["v23"]
    proposal = bytes.fromhex(row["proposal_hex"])
    conn = await _connect(n2c_socket)
    try:
        await conn.send(0, proposal[:4])
        assert not await conn.closes_within(0.2)
        await conn.send(0, proposal[4:])
        assert (await conn.read_handshake(len(row["reply_hex"]) // 2)).hex() == row["reply_hex"]
    finally:
        conn.close()


async def test_handshake_protocol_is_not_in_the_mux(n2c_socket: str) -> None:
    """After the handshake the mux runs 5, 6, 7 and 9 only (NodeToClient.hs:147-189).

    An SDU for mini-protocol 0 is then ``UnknownMiniProtocol`` (network-mux
    Ingress.hs:130), which fails the mux and closes the socket.
    """
    conn = await _handshake_v23(n2c_socket)
    try:
        await conn.send(0, bytes.fromhex(_BY_LABEL["v23"]["proposal_hex"]))
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_decoder_failure_in_one_protocol_closes_the_connection(n2c_socket: str) -> None:
    """Bytes local tx-submission cannot decode fail its driver, so the whole mux.

    ``DecoderFailure`` (Driver/Limits.hs:139-141) is a ``MiniProtocolException``
    that sets the mux ``Failed`` and rethrows (network-mux Mux.hs:614-621);
    the client sees EOF.
    """
    conn = await _handshake_v23(n2c_socket)
    try:
        assert not await conn.closes_within(0.2)
        await conn.send(6, b"\xff\xff")
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_exception_in_one_protocol_closes_the_connection(
    n2c_socket: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any exception of one mini-protocol tears the connection down (Mux.hs:614-621)."""
    from vibe.cardano.network import local_txmonitor_protocol

    started = asyncio.Event()

    async def failing_monitor(channel: object, **_kw: object) -> None:
        started.set()
        await asyncio.sleep(0.2)
        raise RuntimeError("injected fault in local tx-monitor")

    monkeypatch.setattr(local_txmonitor_protocol, "run_local_tx_monitor_server", failing_monitor)
    conn = await _handshake_v23(n2c_socket)
    try:
        await asyncio.wait_for(started.wait(), 1.0)
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_client_close_ends_the_connection_handler(n2c_socket: str) -> None:
    """A client that closes after the handshake leaves no connection behind."""
    conn = await _handshake_v23(n2c_socket)
    conn.close()
    await asyncio.sleep(0.2)
    # A new connection is still served.
    conn2 = await _handshake_v23(n2c_socket)
    conn2.close()


async def test_responder_that_returns_is_restarted(n2c_socket: str) -> None:
    """A clean exit keeps the connection, and the responder runs again.

    ``MsgDone`` of local tx-submission (``[3]``, LocalTxSubmission/Codec.hs:150-175)
    ends the run cleanly (``TraceCleanExit``, network-mux Mux.hs:607-612); the
    local inbound governor restarts the responder (InboundGovernor.hs:458-470,
    the local server's governor, Diffusion.hs:403-420). The restarted run reads
    the next bytes, so undecodable ones then fail it and close the connection.
    """
    conn = await _handshake_v23(n2c_socket)
    try:
        await conn.send(6, b"\x81\x03")
        assert not await conn.closes_within(0.3)
        await conn.send(6, b"\xff\xff")
        assert await conn.closes_within(1.0)
    finally:
        conn.close()
