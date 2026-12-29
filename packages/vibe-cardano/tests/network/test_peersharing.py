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
import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as hst

from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.network import peersharing_protocol
from vibe.cardano.network.mux.api import ExceededTimeLimit
from vibe.cardano.network.peer_selection.governor.types import (
    PublicPeerSelectionState,
    make_public_peer_selection_state_var,
)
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
    peer_sharing_prefix_check,
)
from vibe.cardano.network.peersharing_protocol import (
    PeerSharingAPI,
    PeerSharingProtocolViolation,
    new_peer_sharing_api,
    run_peer_sharing_client,
    run_peer_sharing_server,
)
from vibe.core.protocols import Agency, ProtocolError
from vibe.core.protocols.cbor_prefix import PrefixDecodeFailure
from vibe.core.protocols.limits import DecoderFailure, ExceededSizeLimit
from vibe.core.protocols.runner import ChannelReader
from vibe.core.stm import atomically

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


def _api(peers: list[PeerAddress]) -> PeerSharingAPI:
    """A ``PeerSharingAPI`` whose public state shares ``peers``."""
    var = make_public_peer_selection_state_var()
    public = PublicPeerSelectionState(frozenset(peers))
    atomically(lambda tx: tx.write(var, public))
    return new_peer_sharing_api(var, 1)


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
    """``_ <- decodeListLen`` in both decoders: the length read is not checked.

    On a whole buffer. The driver frames peer sharing by decoder, so it hands
    the codec exactly these bytes too (see the runner tests below).
    """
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
        # Leftover bytes after MsgDone. On a whole buffer this is rejected; the
        # driver reads ``82 02`` as MsgDone and leaves ``00`` trailing.
        "820200",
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

    peers = [V4("192.0.2.1", 3001), V6("2001:db8::1", 3002)]
    await asyncio.wait_for(
        asyncio.gather(
            run_peer_sharing_client(
                client_end, on_peers_received=on_peers, request_interval=0, stop_event=stop
            ),
            run_peer_sharing_server(server_end, _api(peers)),
        ),
        2,
    )
    assert sorted(map(str, _norm(got[0]))) == sorted(map(str, _norm(peers)))
    # Either order, the Haskell bytes of each address (the "mixed" vectors).
    assert server_end.sent[0] == encode_share_peers(got[0])
    assert server_end.sent[0].hex() in (
        "82019f83001a010200c0190bb986011a20010db8000001190bbaff",
        "82019f86011a20010db8000001190bba83001a010200c0190bb9ff",
    )
    assert client_end.sent[-1] == bytes.fromhex("8102")


async def test_server_answers_at_most_the_requested_amount() -> None:
    """``computePeerSharingPeers`` caps the reply at ``min 10 amount``, so the
    client never sees a ``PeerSharingProtocolViolation`` from vibe.
    """
    client_end, server_end = _pair()
    server = asyncio.create_task(
        run_peer_sharing_server(server_end, _api([V4("192.0.2.1", 3001), V4("192.0.2.2", 3001)]))
    )
    await client_end.send(encode_share_request(1))
    reply = decode_message(await client_end.recv())
    assert len(reply.peers) == 1
    assert _norm(reply.peers)[0] in _norm([V4("192.0.2.1", 3001), V4("192.0.2.2", 3001)])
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


# ---------------------------------------------------------------------------
# On the driver (m7.7.5b): decoder framing, token-level failure, byte limits.
#
# ``aPeerSharingClient``/``aPeerSharingServer`` run ``runPeerWithLimits
# codecPeerSharing byteLimitsPeerSharing timeLimitsPeerSharing`` (ouroboros-consensus
# 88ae3dbc, ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
# Ouroboros/Consensus/Network/NodeToNode.hs:1146-1169, ``blPeerSharing`` at :749-750).
# The driver ends a message where ``decodeMsg`` returns and keeps the rest as
# trailing input (ouroboros-network framework/lib/Ouroboros/Network/Driver/Limits.hs:325-328).
# ``decodeMsg`` (Codec.hs:62-70) reads ``_ <- decodeListLen``, ``decodeWord`` and
# the key's fields, so every expectation below is that token sequence:
#
# * ``81 00 05``: decodeListLen 1, decodeWord 0, decodeWord8 5 = MsgShareRequest 5;
# * ``80 02``: decodeListLen 0, decodeWord 2 = MsgDone;
# * ``83 00 05 81 02``: MsgShareRequest 5, then MsgDone from the trailing bytes.
# ---------------------------------------------------------------------------


#: Ten shareable peers: a reply of ``n`` of them shows the request asked for ``n``.
_TEN = [V4(f"192.0.2.{i}", 3001) for i in range(1, 11)]


def _server(server_end: _End) -> asyncio.Task:
    return asyncio.create_task(run_peer_sharing_server(server_end, _api(_TEN)))


async def test_server_reads_a_request_of_declared_length_one() -> None:
    """``81 00 05`` is MsgShareRequest 5 (FAILS on item framing: ``81 00`` alone)."""
    client_end, server_end = _pair()
    server = _server(server_end)
    await client_end.send(bytes.fromhex("810005"))
    reply = decode_message(await asyncio.wait_for(client_end.recv(), 1))
    assert len(reply.peers) == 5 and set(reply.peers) <= set(_TEN)
    await client_end.send(encode_done())
    await asyncio.wait_for(server, 1)


async def test_server_reads_done_of_declared_length_zero() -> None:
    """``80 02`` is MsgDone: the server returns cleanly."""
    client_end, server_end = _pair()
    server = _server(server_end)
    await client_end.send(bytes.fromhex("8002"))
    await asyncio.wait_for(server, 1)
    assert server_end.sent == []


async def test_server_reads_request_then_done_from_one_chunk() -> None:
    """``83 00 05 81 02`` in one chunk: reply to MsgShareRequest 5, then MsgDone."""
    client_end, server_end = _pair()
    server = _server(server_end)
    await client_end.send(bytes.fromhex("8300058102"))
    await asyncio.wait_for(server, 1)
    assert len(server_end.sent) == 1
    reply = decode_message(server_end.sent[0])
    assert isinstance(reply, MsgSharePeers) and len(reply.peers) == 5


async def _client_receives(reply: bytes, amount: int = 10) -> list[PeerAddress]:
    """Run the client for one request; the server side answers with ``reply``."""
    client_end, server_end = _pair()
    stop = asyncio.Event()
    got: list[list[PeerAddress]] = []

    async def on_peers(peers: list[PeerAddress]) -> None:
        got.append(peers)
        stop.set()

    client = asyncio.create_task(
        run_peer_sharing_client(
            client_end,
            on_peers_received=on_peers,
            request_interval=0,
            max_peers_per_request=amount,
            stop_event=stop,
        )
    )
    assert decode_message(await asyncio.wait_for(server_end.recv(), 1)) == MsgShareRequest(amount)
    await server_end.send(reply)
    await asyncio.wait_for(client, 1)
    assert await asyncio.wait_for(server_end.recv(), 1) == encode_done()
    return got[0]


async def test_client_reads_an_address_of_declared_length_two() -> None:
    """``decodeRemoteAddress`` ignores its ``decodeListLen`` (PeerSelection/PeerSharing/Codec.hs:51):
    an address declared ``82`` with three fields, in a definite peer list, is
    127.0.0.1:3001 (FAILS on item framing: the item ends before the port).
    """
    peers = await _client_receives(bytes.fromhex("8201818200" + "1a0100007f" + "190bb9"))
    assert _norm(peers) == _norm([V4("127.0.0.1", 3001)])


@pytest.mark.parametrize(
    "hex_",
    [
        "9f000aff",  # decodeListLen on an indefinite list fails
        "820400",  # (SingIdle, 4): unexpected key
        "8200190100",  # decodeWord8 of 256
        "8204",  # an incomplete item: the key alone fails it
        "8201",  # MsgSharePeers in StIdle
    ],
)
async def test_server_rejects_at_once(hex_: str) -> None:
    """A wrong token is a DecoderFailure as soon as it arrives, in StIdle's
    ``waitForever`` (FAILS without the prefix check: ``82 04`` waits forever).
    """
    client_end, server_end = _pair()
    server = _server(server_end)
    await client_end.send(bytes.fromhex(hex_))
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(server, 1)
    assert info.value.state is PeerSharingState.StIdle


# ---------------------------------------------------------------------------
# cborg's Int bound on list lengths (M7.7.5d, NET-16): cborg reads a list
# length into an ``Int``, so a ``9b`` head above 2^63-1 fails at the head
# (``DeserialiseFailure 0 "expected list len"``). The 11.2.4 oracle froze that
# verdict for ``decodeListLen`` on ``9b8000000000000000`` (row
# ``list-len-too-big``). Peer sharing is framed by its decoder, so before the
# bound these heads waited for the rest of a message Haskell has refused.
# ---------------------------------------------------------------------------

_ORACLE = Path(__file__).resolve().parents[1] / "binary/golden/primitive_decoders.oracle.jsonl"
_TOO_BIG = "9b8000000000000000"  # 2^63
_INT_MAX = "9b7fffffffffffffff"  # 2^63 - 1


def _oracle_rows(case_id: str) -> list[dict]:
    with _ORACLE.open() as f:
        rows = [json.loads(line) for line in f]
    return [r for r in rows if r["id"] == case_id]


def _heads(hex_: str) -> list[tuple[int, int, int]]:
    """The item heads of ``hex_`` as ``(major, ai, argument)``, as the scanner sends them."""
    data = bytes.fromhex(hex_)
    out, i = [], 0
    while i < len(data):
        ib = data[i]
        major, ai = ib >> 5, ib & 0x1F
        width = {24: 1, 25: 2, 26: 4, 27: 8}.get(ai, 0)
        arg = int.from_bytes(data[i + 1 : i + 1 + width], "big") if width else ai
        out.append((major, ai, -1 if ai == 31 else arg))
        i += 1 + width
    return out


def _check_fails_at(state: PeerSharingState, hex_: str) -> int | None:
    """Feed ``hex_``'s heads to the prefix check; the index of the head it fails on."""
    check = peer_sharing_prefix_check(state)
    assert check is not None
    next(check)
    for i, head in enumerate(_heads(hex_)):
        try:
            check.send(head)
        except PrefixDecodeFailure:
            return i
        except StopIteration:
            return None
    return None


def test_oracle_refuses_a_list_len_above_int_max() -> None:
    """The frozen Haskell verdict: cborg's ``decodeListLen`` fails on 2^63 at offset 0."""
    rows = _oracle_rows("list-len-too-big")
    assert rows and all(r["cbor"] == _TOO_BIG and r["decoder"] == "list_len" for r in rows)
    assert all(r["verdict"]["ok"] is False for r in rows)
    assert {r["verdict"]["error"]["text"] for r in rows} == {
        'DeserialiseFailure 0 "expected list len"'
    }
    # Our full decoder agrees, for both list-length primitives the codec uses.
    with pytest.raises(DecoderError):
        CborReader(bytes.fromhex(_TOO_BIG)).decode_list_len()
    with pytest.raises(DecoderError):
        CborReader(bytes.fromhex(_TOO_BIG)).decode_list_len_or_indef()
    assert CborReader(bytes.fromhex(_INT_MAX)).decode_list_len() == (1 << 63) - 1
    assert CborReader(bytes.fromhex(_INT_MAX)).decode_list_len_or_indef() == (1 << 63) - 1


@pytest.mark.parametrize(
    ("state", "prefix", "at"),
    [
        # The message's own ``_ <- decodeListLen`` (Codec.hs:62).
        (PeerSharingState.StIdle, "", 0),
        (PeerSharingState.StBusy, "", 0),
        # ``decodeListWith``'s ``decodeListLenOrIndef`` (Codec.hs:88-93).
        (PeerSharingState.StBusy, "8201", 2),
        # ``decodeRemoteAddress``'s ``_ <- decodeListLen`` (PeerSharing/Codec.hs:51),
        # in an indefinite and in a definite peer list.
        (PeerSharingState.StBusy, "82019f", 3),
        (PeerSharingState.StBusy, "820181", 3),
    ],
)
def test_prefix_check_fails_a_list_len_above_int_max(
    state: PeerSharingState, prefix: str, at: int
) -> None:
    """2^63 fails at its head; 2^63-1 passes the head, as cborg takes it
    (FAILS without the bound: every 2^63 head is taken and the check waits).
    """
    assert _check_fails_at(state, prefix + _TOO_BIG) == at
    assert _check_fails_at(state, prefix + _INT_MAX) is None
    with pytest.raises(ValueError):
        decode_message(bytes.fromhex(prefix + _TOO_BIG), state)


async def test_server_rejects_a_list_len_above_int_max_at_once() -> None:
    """A bare ``9b 80..`` in StIdle's ``waitForever`` is a DecoderFailure at once
    (FAILS without the bound: the server waits forever for the key).
    """
    client_end, server_end = _pair()
    server = _server(server_end)
    await client_end.send(bytes.fromhex(_TOO_BIG))
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(server, 1)
    assert info.value.state is PeerSharingState.StIdle


@pytest.mark.parametrize("reply", ["8201" + _TOO_BIG, "82019f" + _TOO_BIG])
async def test_client_rejects_a_list_len_above_int_max_at_once(reply: str) -> None:
    """A peer list or address of length 2^63 in StBusy fails at its head,
    not at ``longWait`` (FAILS without the bound: the client times out here).
    """
    client_end, server_end = _pair()

    async def on_peers(_peers: list[PeerAddress]) -> None:
        raise AssertionError("a refused reply must not be delivered")

    client = asyncio.create_task(
        run_peer_sharing_client(
            client_end, on_peers_received=on_peers, request_interval=0, max_peers_per_request=10
        )
    )
    await asyncio.wait_for(server_end.recv(), 1)
    await server_end.send(bytes.fromhex(reply))
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(client, 1)
    assert info.value.state is PeerSharingState.StBusy


def _padded_ipv4(size: int) -> bytes:
    """127.0.0.1:3001 as a ``peerAddress`` of exactly ``size`` bytes.

    The padding is non-canonical heads, which ``decodeListLen``, ``decodeWord``,
    ``decodeWord32`` and ``decodeWord16`` accept (cborg reads any argument width
    and checks only that the value fits).
    """
    lens = ["83", "9803", "990003", "9a00000003", "9b0000000000000003"]
    keys = ["00", "1800", "190000", "1a00000000", "1b0000000000000000"]
    words = ["1a0100007f", "1b000000000100007f"]
    ports = ["190bb9", "1a00000bb9", "1b0000000000000bb9"]
    for a in lens:
        for b in keys:
            for c in words:
                for d in ports:
                    if len(a + b + c + d) == 2 * size:
                        return bytes.fromhex(a + b + c + d)
    raise ValueError(size)


def _share_peers_of(size: int) -> tuple[bytes, int]:
    """A valid MsgSharePeers of exactly ``size`` bytes with at most 255 addresses."""
    v6 = encode_peer_address(V6("2001:db8:1:2:3:4:5:6", 3001))
    assert len(v6) == 25
    count = (size - 4 - 10) // 25
    data = (
        bytes.fromhex("82019f")
        + v6 * count
        + _padded_ipv4(size - 4 - 25 * count)
        + bytes.fromhex("ff")
    )
    assert len(data) == size
    assert count + 1 <= 255
    return data, count + 1


async def test_client_accepts_a_reply_of_exactly_the_byte_limit() -> None:
    """``byteLimitsPeerSharing`` StBusy: ``maxTransmissionUnit`` = 5752 (Codec.hs:129-142)."""
    reply, n = _share_peers_of(5752)
    peers = await _client_receives(reply, amount=255)
    assert len(peers) == n
    assert _norm(peers[-1:]) == _norm([V4("127.0.0.1", 3001)])


async def test_client_rejects_a_reply_one_byte_over_the_byte_limit() -> None:
    """5753 bytes is ``ExceededSizeLimit`` StBusy (``DecodeDone`` with ``sz' > limit``,
    Limits.hs:325-328). FAILS on the old runners, which had no byte limit.
    """
    reply, _n = _share_peers_of(5753)
    client_end, server_end = _pair()

    async def on_peers(_peers: list[PeerAddress]) -> None:
        raise AssertionError("an oversized reply must not be delivered")

    client = asyncio.create_task(
        run_peer_sharing_client(
            client_end, on_peers_received=on_peers, request_interval=0, max_peers_per_request=255
        )
    )
    await asyncio.wait_for(server_end.recv(), 1)
    await server_end.send(reply)
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(client, 1)
    assert info.value.state is PeerSharingState.StBusy


def test_codec_frames_by_decoder() -> None:
    assert PeerSharingCodec.frames_by_decoder is True
    assert PeerSharingCodec.prefix_check(PeerSharingState.StDone) is None


_ADDRESSES = hst.one_of(
    hst.builds(lambda ip, port: V4(str(ip), port), hst.ip_addresses(v=4), hst.integers(0, 0xFFFF)),
    hst.builds(lambda ip, port: V6(str(ip), port), hst.ip_addresses(v=6), hst.integers(0, 0xFFFF)),
)

#: ``ps_POLICY_PEER_SHARE_MAX_PEERS = 10`` (ouroboros-network
#: lib/Ouroboros/Network/PeerSharing.hs:174): the most a Haskell server shares.
_MESSAGES = hst.one_of(
    hst.builds(MsgShareRequest, hst.integers(0, 255)),
    hst.builds(MsgSharePeers, hst.lists(_ADDRESSES, max_size=10)),
    hst.just(MsgDone()),
)


@settings(derandomize=True, max_examples=300, deadline=None)
@given(_MESSAGES)
def test_prop_byte_limits(msg) -> None:
    """``prop_byteLimits`` (protocols/tests-lib/.../PeerSharing/Test.hs:187-195):
    every message fits its state's limit. Haskell's property draws ``Int``
    addresses; with ``SockAddr`` addresses it holds up to the 10 peers a
    Haskell server ever shares.
    """
    size = PEER_SHARING_BYTE_LIMITS.data_size(encode_message(msg))
    assert size <= PEER_SHARING_BYTE_LIMITS.size_limit_for_state(msg.from_state)


class _Chunks:
    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = list(chunks)

    async def recv(self) -> bytes | None:
        return self.chunks.pop(0) if self.chunks else None


@settings(derandomize=True, max_examples=200, deadline=None)
@given(_MESSAGES, hst.data())
def test_prop_codec_splits(msg, data) -> None:
    """``prop_codec_splits2``/``splits3`` (PeerSharing/Test.hs:177-185): framed by
    decoder over any 2 or 3 chunks, with MsgDone after it in the stream, the
    message is its encoding and decodes to itself; MsgDone is the trailing input.
    """
    wire = encode_message(msg) + encode_done()
    n = len(wire)
    cuts = sorted(data.draw(hst.lists(hst.integers(0, n), min_size=1, max_size=2)))
    pieces = [wire[a:b] for a, b in zip([0, *cuts], [*cuts, n], strict=True)]
    codec = PeerSharingCodec()

    async def body() -> None:
        reader = ChannelReader(
            _Chunks(pieces),
            size_limits=PEER_SHARING_BYTE_LIMITS,
            prefix_check=codec.prefix_check,
            decoder_framing=True,
        )
        first = await reader.read(msg.from_state)
        assert first == encode_message(msg)
        assert codec.decode(first) == msg
        assert await reader.read(PeerSharingState.StIdle) == encode_done()

    asyncio.run(body())
