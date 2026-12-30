"""The N2N handshake runs on the bearer, before the mux, at both N2N entry points.

Haskell's connection handler (ouroboros-network f4bf3dd0,
``ouroboros-network/framework/lib/Ouroboros/Network/ConnectionHandler.hs``)
runs ``runHandshakeClient`` (outbound, :339-394) or ``runHandshakeServer``
(inbound, :427-479) straight on the socket bearer. Only on
``HandshakeNegotiationResult`` does it build the mux, from
``mkMiniProtocolInfos`` of the negotiated bundle (:380-385, :455-458), which
has no handshake protocol: after the handshake an SDU on mini-protocol 0 is
``UnknownMiniProtocol`` (network-mux ``Ingress.hs:130``) and the connection
is torn down. A version query (``HandshakeQueryResult``) builds no mux; the
inbound handler waits ``handshake_QUERY_SHUTDOWN_DELAY`` (20 s,
``Protocol/Handshake.hs:279-283``) and closes. A refusal ends the handler.
The N2N arguments carry ``timeLimitsHandshake`` (``shortWait`` = 10 s in both
states, ``Handshake/Codec.hs:80-88``;
``cardano-diffusion/lib/Cardano/Network/Diffusion.hs:82-91``).

The node under test is vibe's own listener (``run_n2n_server``) and the
static-peer connector's dial (``StaticPeerConnector._connect``); the peer is
a raw socket that speaks SDUs.
Expected bytes are written by hand from the Haskell encoders
(``nodeToNodeCodecCBORTerm``, Version.hs:173-189; ``codecHandshake``,
Handshake/Codec.hs:119-150).
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import struct
from collections.abc import AsyncIterator

import pytest

from vibe.cardano.network.handshake import api as hs_api
from vibe.cardano.node.config import PeerAddress
from vibe.cardano.node.inbound_server import run_n2n_server
from vibe.cardano.node.static_peers import StaticPeerConnector

pytestmark = pytest.mark.conformance

MAGIC = 42
RESP = 0x8000
KEEP_ALIVE = 8

# Hand-written CBOR (Version.hs:177-189, Codec.hs:119-150).
F, T = b"\xf4", b"\xf5"


def _vd(magic: int, io: bool, ps: int, query: bool) -> bytes:
    assert magic < 24 or magic < 256
    m = bytes([magic]) if magic < 24 else b"\x18" + bytes([magic])
    return b"\x84" + m + (T if io else F) + bytes([ps]) + (T if query else F)


def _ping_proposal(magic: int, query: bool) -> bytes:
    """``cardano-cli ping``'s table: V14, V15 and a 5-field V16 (Ping.hs:1240-1257)."""
    m = bytes([magic]) if magic < 24 else b"\x18" + bytes([magic])
    q = T if query else F
    return (
        b"\x82\x00\xa3"
        + b"\x0e"
        + _vd(magic, True, 0, query)
        + b"\x0f"
        + _vd(magic, True, 0, query)
        + b"\x10\x85"
        + m
        + T
        + b"\x00"
        + q
        + T
    )


def _sdu(num: int, payload: bytes, *, initiator: bool = True) -> bytes:
    return struct.pack(">IHH", 0, num | (0 if initiator else RESP), len(payload)) + payload


class Raw:
    """A raw N2N peer connection: SDUs in and out."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.reader = reader
        self.writer = writer

    async def send(self, num: int, payload: bytes, *, initiator: bool = True) -> None:
        self.writer.write(_sdu(num, payload, initiator=initiator))
        await self.writer.drain()

    async def read_sdu(self, timeout: float = 2.0) -> tuple[int, bool, bytes]:
        head = await asyncio.wait_for(self.reader.readexactly(8), timeout)
        _ts, word, n = struct.unpack(">IHH", head)
        payload = await asyncio.wait_for(self.reader.readexactly(n), timeout)
        return word & 0x7FFF, not word & RESP, payload

    async def closes_within(self, seconds: float) -> bool:
        try:
            data = await asyncio.wait_for(self.reader.read(65536), seconds)
        except TimeoutError:
            return False
        except ConnectionResetError, BrokenPipeError:
            return True
        return data == b""

    def close(self) -> None:
        self.writer.close()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def listener() -> AsyncIterator[int]:
    """Vibe's N2N listener at MAGIC, peer sharing on (the node's default)."""
    port = _free_port()
    shutdown = asyncio.Event()
    task = asyncio.create_task(
        run_n2n_server("127.0.0.1", port, MAGIC, None, None, shutdown, None, peer_sharing=True)
    )
    for _ in range(200):
        try:
            _, w = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.01)
            continue
        w.close()
        break
    try:
        yield port
    finally:
        shutdown.set()
        try:
            await asyncio.wait_for(task, 5)
        except TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _connect(port: int) -> Raw:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    return Raw(r, w)


#: MsgQueryReply of the node's table at MAGIC: {14: [42, False, 1, False], 15: same}.
QUERY_REPLY = (
    b"\x82\x03\xa2\x0e" + _vd(MAGIC, False, 1, False) + b"\x0f" + _vd(MAGIC, False, 1, False)
)
#: MsgAcceptVersion 15 for ping's data: min mode InitiatorOnly, Enabled <> Disabled.
ACCEPT_15 = b"\x83\x01\x0f" + _vd(MAGIC, True, 0, False)


# ---------------------------------------------------------------------------
# Inbound (runHandshakeServer, ConnectionHandler.hs:427-479)
# ---------------------------------------------------------------------------


async def test_inbound_accept_then_protocol_0_is_unknown(listener: int) -> None:
    """After the accept the mux has no protocol 0: an SDU on it tears the connection down."""
    conn = await _connect(listener)
    try:
        await conn.send(0, _ping_proposal(MAGIC, False))
        assert await conn.read_sdu() == (0, False, ACCEPT_15)
        assert not await conn.closes_within(0.3)
        await conn.send(0, _ping_proposal(MAGIC, False))
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_inbound_keep_alive_runs_after_the_handshake(listener: int) -> None:
    """Control: the negotiated protocols do run (MsgKeepAlive -> MsgKeepAliveResponse)."""
    conn = await _connect(listener)
    try:
        await conn.send(0, _ping_proposal(MAGIC, False))
        assert (await conn.read_sdu())[2] == ACCEPT_15
        await conn.send(KEEP_ALIVE, b"\x82\x00\x07")
        assert await conn.read_sdu() == (KEEP_ALIVE, False, b"\x82\x01\x07")
    finally:
        conn.close()


async def test_inbound_version_query(listener: int) -> None:
    """``query`` agreed: ``MsgQueryReply`` with the local table, then no mux, socket held open."""
    conn = await _connect(listener)
    try:
        await conn.send(0, _ping_proposal(MAGIC, True))
        assert await conn.read_sdu() == (0, False, QUERY_REPLY)
        # No mux: a keep-alive gets no answer, and the handler sleeps 20 s
        # before it closes (handshake_QUERY_SHUTDOWN_DELAY).
        await conn.send(KEEP_ALIVE, b"\x82\x00\x07")
        assert not await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_inbound_wrong_magic_is_refused(listener: int) -> None:
    """``Refused 15 "version data mismatch: ..."`` (Version.hs:145-148), then the socket closes."""
    conn = await _connect(listener)
    try:
        await conn.send(0, _ping_proposal(2, True))
        num, from_init, reply = await conn.read_sdu()
        text = (
            b"version data mismatch: NodeToNodeVersionData {networkMagic = NetworkMagic 42, "
            b"diffusionMode = InitiatorAndResponderDiffusionMode, peerSharing = PeerSharingEnabled, "
            b"query = False, perasSupport = PerasUnsupported} /= NodeToNodeVersionData "
            b"{networkMagic = NetworkMagic 2, diffusionMode = InitiatorOnlyDiffusionMode, "
            b"peerSharing = PeerSharingDisabled, query = True, perasSupport = PerasUnsupported}"
        )
        assert (num, from_init) == (0, False)
        assert reply == b"\x82\x02\x83\x02\x0f\x79" + struct.pack(">H", len(text)) + text
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


async def test_inbound_proposal_in_two_sdus(listener: int) -> None:
    """``bearerAsChannel`` feeds SDU payloads to the decoder until the message is whole."""
    conn = await _connect(listener)
    try:
        p = _ping_proposal(MAGIC, True)
        await conn.send(0, p[:5])
        await asyncio.sleep(0.05)
        await conn.send(0, p[5:])
        assert (await conn.read_sdu())[2] == QUERY_REPLY
    finally:
        conn.close()


async def test_inbound_time_limit(listener: int, monkeypatch: pytest.MonkeyPatch) -> None:
    """No proposal within ``shortWait``: the handshake fails and the socket closes, no reply."""
    monkeypatch.setattr(hs_api, "SHORT_WAIT_S", 0.3)
    conn = await _connect(listener)
    try:
        assert await conn.closes_within(1.5)
    finally:
        conn.close()


async def test_inbound_decoder_failure_closes_with_no_reply(listener: int) -> None:
    conn = await _connect(listener)
    try:
        await conn.send(0, b"\xff\xff")
        assert await conn.closes_within(1.0)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Outbound (runHandshakeClient, ConnectionHandler.hs:339-394)
# ---------------------------------------------------------------------------


class _Server:
    """A raw remote: reads the proposal, answers ``reply``, then sends ``after``."""

    def __init__(self, reply: bytes, after: bytes | None = None) -> None:
        self.reply = reply
        self.after = after
        self.proposal: bytes | None = None
        self.closed = asyncio.Event()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        conn = Raw(reader, writer)
        try:
            num, from_init, self.proposal = await conn.read_sdu()
            assert (num, from_init) == (0, True)
            await conn.send(0, self.reply, initiator=False)
            if self.after is not None:
                await asyncio.sleep(0.1)
                writer.write(self.after)
                await writer.drain()
            await reader.read()
        except Exception:
            pass
        finally:
            self.closed.set()
            writer.close()


@contextlib.asynccontextmanager
async def _outbound(remote: _Server, *, peer_sharing: bool = False):
    server = await asyncio.start_server(remote.handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    connector = StaticPeerConnector([], network_magic=MAGIC, peer_sharing=peer_sharing)
    opened: list = []
    try:
        yield connector, PeerAddress(host="127.0.0.1", port=port), opened
    finally:
        for conn in opened:
            await connector._close_connection(conn)
        server.close()
        await server.wait_closed()


#: The node's table, peer sharing off: [0, {14: [42, False, 0, False], 15: same}].
PROPOSAL_OFF = (
    b"\x82\x00\xa2\x0e" + _vd(MAGIC, False, 0, False) + b"\x0f" + _vd(MAGIC, False, 0, False)
)


async def test_outbound_proposal_and_no_handshake_channel_after() -> None:
    """The proposal is the node's V14/V15 table; afterwards an SDU on 0 kills the mux."""
    remote = _Server(
        b"\x83\x01\x0f" + _vd(MAGIC, False, 0, False),
        after=_sdu(0, b"\x82\x00\xa0", initiator=False),
    )
    async with _outbound(remote) as (connector, address, opened):
        conn = await connector._connect(address)
        opened.append(conn)
        assert remote.proposal == PROPOSAL_OFF
        assert conn.mux_task is not None
        # UnknownMiniProtocol 0 (Ingress.hs:130): the mux ends.
        await asyncio.wait_for(asyncio.shield(asyncio.wait([conn.mux_task])), 2.0)
        assert conn.mux_task.done()


@pytest.mark.parametrize(
    ("label", "reply"),
    [
        # MsgRefuse (VersionMismatch [16] []): HandshakeError
        ("refuse", b"\x82\x02\x82\x00\x81\x10"),
        # MsgAcceptVersion 16, which was not proposed: NotRecognisedVersion 16
        ("not-recognised", b"\x83\x01\x10\x85\x18\x2a\xf4\x00\xf4\xf4"),
        # MsgAcceptVersion 15 with another magic: InvalidServerSelection
        ("invalid-selection", b"\x83\x01\x0f" + _vd(7, False, 0, False)),
        # MsgQueryReply: HandshakeQueryResult, which builds no mux
        ("query-reply", b"\x82\x03\xa1\x0e" + _vd(MAGIC, False, 0, False)),
        # undecodable reply: the decoder fails
        ("garbage", b"\xff"),
    ],
    ids=lambda v: v if isinstance(v, str) else "",
)
async def test_outbound_failures_end_the_connection(label: str, reply: bytes) -> None:
    remote = _Server(reply)
    async with _outbound(remote) as (connector, address, _opened):
        with pytest.raises(ConnectionError, match=f"Handshake with {address} failed"):
            await connector._connect(address)
        # the connection is closed, no mux left running
        await asyncio.wait_for(remote.closed.wait(), 2.0)
