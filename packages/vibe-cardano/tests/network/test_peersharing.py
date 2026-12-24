"""Peer sharing (N2N mini-protocol 10): address codec, framing, limits, runners.

Expectations come from the Haskell node at the pins (ouroboros-network
f4bf3dd0, ``vendor/ouroboros-network``):

* ``encodeRemoteAddress``/``decodeRemoteAddress``
  (ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:29-65):
  an IPv4 ``SockAddrInet`` writes its ``HostAddress`` word as held (host byte
  order, so 127.0.0.1 is 0x0100007f on the little-endian hosts the node runs
  on); IPv6 writes the four ``HostAddress6`` words; the decoder ignores the
  list length it reads.
* ``codecPeerSharing``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:42-93):
  ``MsgSharePeers`` frames a non-empty list as indefinite-length and the empty
  list as ``80`` (``encodeListWith``, :81-84); ``decodeMsg`` ignores the outer
  list length too (:62-63).
* ``byteLimitsPeerSharing``/``timeLimitsPeerSharing`` (Codec.hs:123-164).
* ``peerSharingClient`` (ouroboros-network/lib/Ouroboros/Network/PeerSharing.hs:126-130):
  more peers than requested is ``PeerSharingProtocolViolation``.

``HASKELL_VECTORS`` are the bytes the CDDL sidecar's Haskell program writes
with the unmodified ``encodeRemoteAddress`` (infra/cddl/haskell/app/Main.hs,
``cases``), served at ``/vectors/peer-sharing`` and transcribed here; the live
check against the sidecar is tests/conformance/cddl/test_peer_sharing.py.
"""

from __future__ import annotations

import asyncio
import ipaddress
from dataclasses import dataclass, field

import pytest

from vibe.cardano.network import peersharing_protocol
from vibe.cardano.network.mux.api import ExceededTimeLimit
from vibe.cardano.network.peersharing import (
    PEER_SHARING_BYTE_LIMITS,
    PEER_SHARING_PROTOCOL_ID,
    PEER_SHARING_TIME_LIMITS,
    MsgDone,
    MsgSharePeers,
    MsgShareRequest,
    PeerAddress,
    PeerSharingCodec,
    PeerSharingProtocol,
    PeerSharingState,
    decode_client_message,
    decode_message,
    decode_server_message,
    encode_done,
    encode_message,
    encode_peer_address,
    encode_share_peers,
    encode_share_request,
)
from vibe.cardano.network.peersharing_protocol import (
    PeerSharingProtocolViolation,
    run_peer_sharing_client,
    run_peer_sharing_server,
)
from vibe.core.protocols import Agency, ProtocolError

V4 = PeerAddress
V6 = lambda ip, port: PeerAddress(ip, port, is_ipv6=True)  # noqa: E731

#: name -> (addresses, Haskell bytes) from infra/cddl/haskell/app/Main.hs.
HASKELL_VECTORS = {
    "ipv4-loopback": ([V4("127.0.0.1", 3001)], "82019f83001a0100007f190bb9ff"),
    "ipv4-test-net": (
        [V4("192.0.2.1", 3001), V4("203.0.113.77", 6000)],
        "82019f83001a010200c0190bb983001a4d7100cb191770ff",
    ),
    "ipv6-documentation": ([V6("2001:db8::1", 3001)], "82019f86011a20010db8000001190bb9ff"),
    "mixed": (
        [V4("192.0.2.200", 3001), V6("2001:db8:85a3::8a2e:370:7334", 3002)],
        "82019f83001ac80200c0190bb986011a20010db81a85a30000198a2e1a03707334190bbaff",
    ),
    "empty": ([], "820180"),
}


def _norm(peers) -> list:
    return [(ipaddress.ip_address(p.ip), p.port, p.is_ipv6) for p in peers]


@pytest.mark.parametrize("name", HASKELL_VECTORS)
def test_encode_share_peers_is_haskells_bytes(name: str) -> None:
    addrs, hex_ = HASKELL_VECTORS[name]
    assert encode_share_peers(addrs).hex() == hex_


@pytest.mark.parametrize("name", HASKELL_VECTORS)
def test_decode_haskells_bytes(name: str) -> None:
    addrs, hex_ = HASKELL_VECTORS[name]
    msg = decode_message(bytes.fromhex(hex_))
    assert isinstance(msg, MsgSharePeers)
    assert _norm(msg.peers) == _norm(addrs)


def test_ipv4_word_is_host_order() -> None:
    """encodeWord32 of HostAddress: 192.0.2.1 is 0x010200c0, not 0xc0000201."""
    assert encode_peer_address(V4("192.0.2.1", 3001)).hex() == "83001a010200c0190bb9"
    # The zero and all-ones addresses read the same either way; one byte set shows the order.
    assert encode_peer_address(V4("0.0.0.0", 0)).hex() == "83000000"
    assert encode_peer_address(V4("1.0.0.0", 1)).hex() == "83000101"
    assert encode_peer_address(V4("0.0.0.1", 1)).hex() == "83001a0100000001"


# ---------------------------------------------------------------------------
# Message framing: encodeMsg (Codec.hs:44-56)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("msg", "hex_"),
    [
        (MsgShareRequest(0), "820000"),
        (MsgShareRequest(10), "82000a"),
        (MsgShareRequest(24), "82001818"),
        (MsgShareRequest(255), "820018ff"),
        (MsgDone(), "8102"),
        (MsgSharePeers(()), "820180"),
    ],
)
def test_encode_msg(msg, hex_: str) -> None:
    assert encode_message(msg).hex() == hex_


def test_encode_helpers() -> None:
    assert encode_share_request(10).hex() == "82000a"
    assert encode_done().hex() == "8102"


@pytest.mark.parametrize("amount", [-1, 256, True])
def test_amount_is_a_word8(amount: int) -> None:
    """PeerSharingAmount wraps a Word8 (Type.hs:29-31)."""
    with pytest.raises(ValueError):
        encode_share_request(amount)


@pytest.mark.parametrize(
    "addr",
    [
        V4("127.1", 3001),  # inet_aton shorthand: not an address a SockAddr holds
        V4("0x7f.0.0.1", 3001),
        V4("relay.example", 3001),  # a hostname, never a SockAddr
        V4("192.0.2.1", 65536),  # PortNumber is a Word16
        V4("192.0.2.1", -1),
    ],
)
def test_encoder_takes_ip_literals_and_word16_ports(addr: PeerAddress) -> None:
    with pytest.raises(ValueError):
        encode_peer_address(addr)


def test_address_family_comes_from_the_literal() -> None:
    """The SockAddr constructor is the literal's family, whatever ``is_ipv6`` says."""
    assert encode_peer_address(PeerAddress("2001:db8::1", 3001)).hex() == (
        "86011a20010db8000001190bb9"
    )


# ---------------------------------------------------------------------------
# decodeMsg (Codec.hs:62-77) and decodeRemoteAddress (PeerSharing/Codec.hs:49-65)
# ---------------------------------------------------------------------------


def test_decode_cases_in_state() -> None:
    st = PeerSharingState
    assert decode_message(bytes.fromhex("82000a"), st.StIdle) == MsgShareRequest(10)
    assert decode_message(bytes.fromhex("820180"), st.StBusy) == MsgSharePeers(())
    assert decode_message(bytes.fromhex("8102"), st.StIdle) == MsgDone()
    assert decode_client_message(bytes.fromhex("82000a")) == MsgShareRequest(10)
    assert decode_client_message(bytes.fromhex("8102")) == MsgDone()
    assert decode_server_message(bytes.fromhex("820180")) == MsgSharePeers(())


@pytest.mark.parametrize(
    ("state", "hex_"),
    [
        (PeerSharingState.StIdle, "820180"),  # (SingIdle, _) -> fail
        (PeerSharingState.StBusy, "82000a"),  # (SingBusy, _) -> fail
        (PeerSharingState.StBusy, "8102"),
        (PeerSharingState.StIdle, "8103"),
        (PeerSharingState.StDone, "8102"),  # notActiveState
    ],
)
def test_decode_wrong_state_fails(state: PeerSharingState, hex_: str) -> None:
    with pytest.raises(ValueError):
        decode_message(bytes.fromhex(hex_), state)


def test_definite_peer_list_decodes() -> None:
    """The decodeListWith reads a definite list too (decodeSequenceLenN, Codec.hs:88-93)."""
    msg = decode_message(bytes.fromhex("82018183001a0100007f190bb9"))
    assert _norm(msg.peers) == _norm([V4("127.0.0.1", 3001)])


def test_declared_lengths_are_ignored() -> None:
    """``_ <- decodeListLen`` in both decoders: the length read is not checked."""
    # MsgShareRequest written as a 1-element list followed by its amount.
    assert decode_message(bytes.fromhex("810005")) == MsgShareRequest(5)
    # An address list of length 2 whose port follows it, inside an indefinite list.
    msg = decode_message(bytes.fromhex("82019f82001a0100007f190bb9ff"))
    assert _norm(msg.peers) == _norm([V4("127.0.0.1", 3001)])


@pytest.mark.parametrize(
    "hex_",
    [
        "9f000aff",  # indefinite outer list: decodeListLen fails
        "82001901 00",  # amount 256: decodeWord8 fails
        "8200c2410a",  # amount as a bignum
        "820020",  # negative amount
        "8201a0",  # peers not a list
        "82019f9f001a0100007f190bb9ffff",  # indefinite address: decodeListLen fails
        "82019f83021a0100007f190bb9ff",  # address tag 2
        "82019f83001b0000000100000000190bb9ff",  # word32 out of range
        "82019f83001a0100007f1a00010000ff",  # port 65536: decodeWord16 fails
        "82019f83001a0100007f",  # truncated
        "820200",  # MsgDone with leftover bytes (see the gap entry)
        "8204",  # unknown key
        "",
    ],
)
def test_decode_rejects(hex_: str) -> None:
    with pytest.raises(ValueError):
        decode_message(bytes.fromhex(hex_.replace(" ", "")))


def test_codec_wraps_failures() -> None:
    from vibe.core.protocols.codec import CodecError

    codec = PeerSharingCodec()
    assert codec.decode(codec.encode(MsgShareRequest(3))) == MsgShareRequest(3)
    with pytest.raises(CodecError):
        codec.decode(bytes.fromhex("9f000aff"))
    with pytest.raises(CodecError):
        codec.encode(MsgSharePeers((V4("relay.example", 1),)))


# ---------------------------------------------------------------------------
# Type, limits
# ---------------------------------------------------------------------------


def test_agency_and_transitions() -> None:
    p = PeerSharingProtocol()
    st = PeerSharingState
    assert p.initial_state() is st.StIdle
    assert [p.agency(s) for s in st] == [Agency.Client, Agency.Server, Agency.Nobody]
    assert p.valid_messages(st.StIdle) == {MsgShareRequest, MsgDone}
    assert p.valid_messages(st.StBusy) == {MsgSharePeers}
    assert (MsgShareRequest(1).from_state, MsgShareRequest(1).to_state) == (st.StIdle, st.StBusy)
    assert (MsgSharePeers(()).from_state, MsgSharePeers(()).to_state) == (st.StBusy, st.StIdle)
    assert (MsgDone().from_state, MsgDone().to_state) == (st.StIdle, st.StDone)
    assert PEER_SHARING_PROTOCOL_ID == 10


def test_byte_limits() -> None:
    """The maxTransmissionUnit, 4 * 1440 - 8 = 5752, in StIdle and StBusy."""
    for s in (PeerSharingState.StIdle, PeerSharingState.StBusy):
        assert PEER_SHARING_BYTE_LIMITS.size_limit_for_state(s) == 5752
    with pytest.raises(ProtocolError):
        PEER_SHARING_BYTE_LIMITS.size_limit_for_state(PeerSharingState.StDone)


def test_time_limits() -> None:
    """StIdle waitForever, StBusy longWait (60 s)."""
    assert PEER_SHARING_TIME_LIMITS.time_limit_for_state(PeerSharingState.StIdle) is None
    assert PEER_SHARING_TIME_LIMITS.time_limit_for_state(PeerSharingState.StBusy) == 60.0
    with pytest.raises(ProtocolError):
        PEER_SHARING_TIME_LIMITS.time_limit_for_state(PeerSharingState.StDone)


# ---------------------------------------------------------------------------
# Runners
# ---------------------------------------------------------------------------


@dataclass
class _End:
    send_q: asyncio.Queue[bytes]
    recv_q: asyncio.Queue[bytes]
    sent: list[bytes] = field(default_factory=list)

    async def send(self, payload: bytes) -> None:
        self.sent.append(payload)
        await self.send_q.put(payload)

    async def recv(self) -> bytes:
        return await self.recv_q.get()


def _pair() -> tuple[_End, _End]:
    a: asyncio.Queue[bytes] = asyncio.Queue()
    b: asyncio.Queue[bytes] = asyncio.Queue()
    return _End(a, b), _End(b, a)


class _Limits:
    def __init__(self, busy: float | None) -> None:
        self.busy = busy

    def time_limit_for_state(self, state: PeerSharingState) -> float | None:
        return None if state is PeerSharingState.StIdle else self.busy


async def test_client_rejects_more_peers_than_requested() -> None:
    """PeerSharing.hs:128-130: PeerSharingProtocolViolation, not a silent truncation."""
    client_end, server_end = _pair()

    async def on_peers(_peers: list[PeerAddress]) -> None:
        raise AssertionError("a violating reply must not be delivered")

    client = asyncio.create_task(
        run_peer_sharing_client(
            client_end, on_peers_received=on_peers, request_interval=0, max_peers_per_request=1
        )
    )
    assert decode_message(await server_end.recv()) == MsgShareRequest(1)
    await server_end.send(encode_share_peers([V4("192.0.2.1", 1), V4("192.0.2.2", 2)]))
    with pytest.raises(PeerSharingProtocolViolation) as info:
        await asyncio.wait_for(client, 1)
    assert (info.value.amount, info.value.received) == (1, 2)


async def test_client_times_out_in_st_busy() -> None:
    client_end, _server_end = _pair()

    async def on_peers(_peers: list[PeerAddress]) -> None:
        return None

    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(
            run_peer_sharing_client(
                client_end,
                on_peers_received=on_peers,
                request_interval=0,
                time_limits=_Limits(0.05),
            ),
            1,
        )
    assert info.value.state is PeerSharingState.StBusy


async def test_client_server_exchange_and_done() -> None:
    client_end, server_end = _pair()
    stop = asyncio.Event()
    got: list[list[PeerAddress]] = []

    async def on_peers(peers: list[PeerAddress]) -> None:
        got.append(peers)
        stop.set()

    async def provider(amount: int) -> list[PeerAddress]:
        return [V4("192.0.2.1", 3001), V6("2001:db8::1", 3002)][:amount]

    await asyncio.wait_for(
        asyncio.gather(
            run_peer_sharing_client(
                client_end, on_peers_received=on_peers, request_interval=0, stop_event=stop
            ),
            run_peer_sharing_server(server_end, peer_provider=provider),
        ),
        2,
    )
    assert _norm(got[0]) == _norm([V4("192.0.2.1", 3001), V6("2001:db8::1", 3002)])
    assert server_end.sent[0].hex() == ("82019f83001a010200c0190bb986011a20010db8000001190bbaff")
    assert client_end.sent[-1] == bytes.fromhex("8102")


async def test_server_truncates_and_skips_hostnames() -> None:
    """The server shares SockAddrs only: a hostname entry is skipped, not a crash (NET-16)."""
    client_end, server_end = _pair()

    async def provider(amount: int) -> list[PeerAddress]:
        return [V4("relay.example", 3001), V4("192.0.2.1", 3001), V4("192.0.2.2", 3001)]

    server = asyncio.create_task(run_peer_sharing_server(server_end, peer_provider=provider))
    await client_end.send(encode_share_request(1))
    reply = decode_message(await client_end.recv())
    assert _norm(reply.peers) == _norm([V4("192.0.2.1", 3001)])
    await client_end.send(encode_done())
    await asyncio.wait_for(server, 1)


def test_protocol_module_reexports_the_type_names() -> None:
    for name in (
        "PeerSharingState",
        "PeerSharingProtocol",
        "PeerSharingCodec",
        "PsMsgShareRequest",
        "PsMsgSharePeers",
        "PsMsgDone",
    ):
        assert hasattr(peersharing_protocol, name), name
    assert peersharing_protocol.PsMsgShareRequest is MsgShareRequest
