"""Keep-alive (N2N mini-protocol 8): codec, limits and runners against Haskell.

Every expectation is transcribed from the Haskell node at the pins
(ouroboros-network f4bf3dd0, ``vendor/ouroboros-network``):

* ``codecKeepAlive_v2``:
  ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Codec.hs:37-84.
  The byte vectors below are what its ``encodeMsg`` writes (cborg: shortest
  heads, ``encodeWord16`` for the cookie). The CDDL lane checks the same
  messages against keep-alive.cddl (tests/conformance/cddl/test_encode_network.py).
* ``byteLimitsKeepAlive`` / ``timeLimitsKeepAlive``: Codec.hs:87-116; the
  ``prop_byteLimits`` property:
  ouroboros-network/protocols/tests-lib/Ouroboros/Network/Protocol/KeepAlive/Test.hs:164-171.
* the client: ``keepAliveClientPeer``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Client.hs:33-53)
  and ``keepAliveClient`` (ouroboros-network/lib/Ouroboros/Network/KeepAlive.hs:42-103).
* the keep-alive interval the node uses: ``KeepAliveInterval 10``
  (ouroboros-consensus ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
  Ouroboros/Consensus/Network/NodeToNode.hs:1107).
"""

from __future__ import annotations

import asyncio
import inspect
from dataclasses import dataclass, field

import pytest
from hypothesis import given, settings
from hypothesis import strategies as hst

from vibe.cardano.network import keepalive_protocol
from vibe.cardano.network.keepalive import (
    KEEP_ALIVE_BYTE_LIMITS,
    KEEP_ALIVE_PROTOCOL_ID,
    KEEP_ALIVE_TIME_LIMITS,
    KeepAliveCodec,
    KeepAliveCookieMismatch,
    KeepAliveProtocol,
    KeepAliveState,
    MsgDone,
    MsgKeepAlive,
    MsgKeepAliveResponse,
    decode_client_message,
    decode_message,
    decode_server_message,
    encode_done,
    encode_keep_alive,
    encode_keep_alive_response,
    encode_message,
)
from vibe.cardano.network.keepalive_protocol import (
    run_keep_alive_client,
    run_keep_alive_server,
)
from vibe.cardano.network.keepalive_registry import (
    bracket_keep_alive_client,
    new_keep_alive_registry,
)
from vibe.cardano.network.mux.api import ExceededTimeLimit
from vibe.cardano.network.peer_gsv import PICO
from vibe.core.protocols import Agency, ProtocolError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.stm import TVar, atomically

# ---------------------------------------------------------------------------
# Codec: encodeMsg (Codec.hs:43-56)
# ---------------------------------------------------------------------------

#: (message, bytes) as ``codecKeepAlive_v2.encodeMsg`` writes them. The cookie
#: is ``encodeWord16``: cborg's shortest head, so 23 is one byte, 24 two.
ENCODINGS = [
    (MsgKeepAlive(0), "820000"),
    (MsgKeepAlive(23), "820017"),
    (MsgKeepAlive(24), "82001818"),
    (MsgKeepAlive(4321), "82001910e1"),
    (MsgKeepAlive(0xFFFF), "820019ffff"),
    (MsgKeepAliveResponse(0), "820100"),
    (MsgKeepAliveResponse(4321), "82011910e1"),
    (MsgKeepAliveResponse(0xFFFF), "820119ffff"),
    (MsgDone(), "8102"),
]


@pytest.mark.parametrize(("msg", "hex_"), ENCODINGS, ids=[h for _, h in ENCODINGS])
def test_encode_matches_haskell_encode_msg(msg, hex_: str) -> None:
    assert encode_message(msg).hex() == hex_


def test_encode_helpers() -> None:
    assert encode_keep_alive(4321).hex() == "82001910e1"
    assert encode_keep_alive_response(4321).hex() == "82011910e1"
    assert encode_done().hex() == "8102"


@pytest.mark.parametrize("cookie", [-1, 0x10000, True])
def test_cookie_is_a_word16(cookie: int) -> None:
    """``Cookie`` wraps a ``Word16`` (Type.hs:39): nothing else can be encoded."""
    with pytest.raises(ValueError):
        encode_keep_alive(cookie)


@pytest.mark.parametrize(("msg", "hex_"), ENCODINGS, ids=[h for _, h in ENCODINGS])
def test_decode_haskell_bytes(msg, hex_: str) -> None:
    """``prop_codec_v2`` (Test.hs:148-150): Haskell's bytes decode to the message."""
    assert decode_message(bytes.fromhex(hex_)) == msg


# ---------------------------------------------------------------------------
# Codec: decodeMsg (Codec.hs:58-77), every case
# ---------------------------------------------------------------------------


def test_decode_in_state_accepts_the_three_cases() -> None:
    """(SingClient, 2, 0), (SingServer, 2, 1), (SingClient, 1, 2)."""
    st = KeepAliveState
    assert decode_message(bytes.fromhex("820005"), st.StClient) == MsgKeepAlive(5)
    assert decode_message(bytes.fromhex("820105"), st.StServer) == MsgKeepAliveResponse(5)
    assert decode_message(bytes.fromhex("8102"), st.StClient) == MsgDone()
    assert decode_client_message(bytes.fromhex("820005")) == MsgKeepAlive(5)
    assert decode_client_message(bytes.fromhex("8102")) == MsgDone()
    assert decode_server_message(bytes.fromhex("820105")) == MsgKeepAliveResponse(5)


@pytest.mark.parametrize(
    ("state", "hex_"),
    [
        # (_, _, _) -> fail: a key valid only in the other state.
        (KeepAliveState.StServer, "820005"),
        (KeepAliveState.StServer, "8102"),
        (KeepAliveState.StClient, "820105"),
        # (SingDone, _, _) -> notActiveState.
        (KeepAliveState.StDone, "8102"),
    ],
)
def test_decode_wrong_state_fails(state: KeepAliveState, hex_: str) -> None:
    with pytest.raises(ValueError):
        decode_message(bytes.fromhex(hex_), state)


@pytest.mark.parametrize(
    "hex_",
    [
        "83000505",  # MsgKeepAlive with length 3: (SingClient, 3, 0) is not a case
        "8100",  # MsgKeepAlive with length 1
        "820200",  # MsgDone with length 2
        "8103",  # unknown key
        "820305",  # unknown key, length 2
        "82001a00010000",  # cookie 65536: decodeWord16 fails
        "8200c24105",  # cookie as a bignum: decodeWord16 takes major type 0 only
        "820020",  # negative cookie
        "8200f93c00",  # float cookie
        "9f0005ff",  # indefinite outer list: decodeListLen takes definite lists only
        "a10005",  # not a list
        "8220",  # negative key: decodeWord fails
        "8200",  # truncated
        "",  # empty
        "810200",  # trailing bytes after one message
    ],
)
def test_decode_rejects_what_haskell_rejects(hex_: str) -> None:
    with pytest.raises(ValueError):
        decode_message(bytes.fromhex(hex_))


def test_decode_accepts_non_canonical_word() -> None:
    """The cborg ``decodeWord``/``decodeWord16`` take any width, canonical or not."""
    assert decode_message(bytes.fromhex("82180119000a")) == MsgKeepAliveResponse(10)
    assert decode_message(bytes.fromhex("8200190005")) == MsgKeepAlive(5)


def test_codec_wraps_failures_as_codec_errors() -> None:
    from vibe.core.protocols.codec import CodecError

    codec = KeepAliveCodec()
    assert codec.decode(codec.encode(MsgKeepAlive(7))) == MsgKeepAlive(7)
    with pytest.raises(CodecError):
        codec.decode(bytes.fromhex("8200c24105"))


# ---------------------------------------------------------------------------
# Protocol type (Type.hs)
# ---------------------------------------------------------------------------


def test_agency_and_transitions() -> None:
    p = KeepAliveProtocol()
    assert p.initial_state() is KeepAliveState.StClient
    assert p.agency(KeepAliveState.StClient) is Agency.Client
    assert p.agency(KeepAliveState.StServer) is Agency.Server
    assert p.agency(KeepAliveState.StDone) is Agency.Nobody
    assert p.valid_messages(KeepAliveState.StClient) == {MsgKeepAlive, MsgDone}
    assert p.valid_messages(KeepAliveState.StServer) == {MsgKeepAliveResponse}
    assert p.valid_messages(KeepAliveState.StDone) == frozenset()
    m = MsgKeepAlive(1)
    assert (m.from_state, m.to_state) == (KeepAliveState.StClient, KeepAliveState.StServer)
    r = MsgKeepAliveResponse(1)
    assert (r.from_state, r.to_state) == (KeepAliveState.StServer, KeepAliveState.StClient)
    d = MsgDone()
    assert (d.from_state, d.to_state) == (KeepAliveState.StClient, KeepAliveState.StDone)
    assert KEEP_ALIVE_PROTOCOL_ID == 8


# ---------------------------------------------------------------------------
# Limits (Codec.hs:87-116, Test.hs:164-171)
# ---------------------------------------------------------------------------


def test_time_limits_match_haskell() -> None:
    """``timeLimitsKeepAlive``: StClient ``Just 97``, StServer ``Just 60``."""
    assert KEEP_ALIVE_TIME_LIMITS.time_limit_for_state(KeepAliveState.StClient) == 97.0
    assert KEEP_ALIVE_TIME_LIMITS.time_limit_for_state(KeepAliveState.StServer) == 60.0
    with pytest.raises(ProtocolError):
        KEEP_ALIVE_TIME_LIMITS.time_limit_for_state(KeepAliveState.StDone)


def test_byte_limits_match_haskell() -> None:
    """``byteLimitsKeepAlive``: ``smallByteLimit`` (0xffff) in both active states."""
    for st in (KeepAliveState.StClient, KeepAliveState.StServer):
        assert KEEP_ALIVE_BYTE_LIMITS.size_limit_for_state(st) == 0xFFFF
    with pytest.raises(ProtocolError):
        KEEP_ALIVE_BYTE_LIMITS.size_limit_for_state(KeepAliveState.StDone)
    assert KEEP_ALIVE_BYTE_LIMITS.data_size(b"abc") == 3


@pytest.mark.parametrize(("msg", "hex_"), ENCODINGS, ids=[h for _, h in ENCODINGS])
def test_prop_byte_limits(msg, hex_: str) -> None:
    """``prop_byteLimits``: each encoding fits the limit of the state it is sent in."""
    size = KEEP_ALIVE_BYTE_LIMITS.data_size(encode_message(msg))
    assert size <= KEEP_ALIVE_BYTE_LIMITS.size_limit_for_state(msg.from_state)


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
    def __init__(self, client: float | None, server: float | None) -> None:
        self._t = {KeepAliveState.StClient: client, KeepAliveState.StServer: server}

    def time_limit_for_state(self, state: KeepAliveState) -> float | None:
        return self._t[state]


def test_client_defaults_follow_haskell() -> None:
    """Interval 10 s (NodeToNode.hs:1107); the pong wait is StServer's 60 s."""
    params = inspect.signature(run_keep_alive_client).parameters
    assert params["interval"].default == 10.0
    assert params["timeout"].default == 60.0


async def test_client_pings_at_once_and_done_on_stop() -> None:
    """KeepAlive.hs:55-59: the first ping goes out at once; Terminate sends MsgDone (:103)."""
    client_end, server_end = _pair()
    stop = asyncio.Event()
    server = asyncio.create_task(run_keep_alive_server(server_end))
    client = asyncio.create_task(run_keep_alive_client(client_end, interval=3600, stop_event=stop))
    for _ in range(50):
        if len(server_end.sent) == 1:
            break
        await asyncio.sleep(0.01)
    assert len(client_end.sent) == 1
    assert decode_message(client_end.sent[0]).msg_id == 0
    assert decode_message(server_end.sent[0]) == MsgKeepAliveResponse(
        decode_message(client_end.sent[0]).cookie
    )
    stop.set()
    await asyncio.wait_for(client, 1)
    await asyncio.wait_for(server, 1)
    assert client_end.sent[-1] == bytes.fromhex("8102")


async def test_client_pings_once_even_when_stopped_before_start() -> None:
    """A stop set before start still sends the first ping.

    ``keepAliveClient`` opens with ``SendMsgKeepAlive`` unconditionally
    (KeepAlive.hs:55-59); ``Terminate`` is read only after a pong (:94-103).
    """
    client_end, server_end = _pair()
    stop = asyncio.Event()
    stop.set()
    server = asyncio.create_task(run_keep_alive_server(server_end))
    await asyncio.wait_for(run_keep_alive_client(client_end, interval=3600, stop_event=stop), 1)
    await asyncio.wait_for(server, 1)
    assert [decode_message(m).msg_id for m in client_end.sent] == [0, 2]
    assert len(server_end.sent) == 1


async def test_client_cookie_mismatch_is_a_protocol_failure() -> None:
    """Client.hs:51-53: a different echoed cookie throws KeepAliveCookieMissmatch."""
    client_end, server_end = _pair()
    client = asyncio.create_task(run_keep_alive_client(client_end, interval=3600))
    ping = decode_message(await server_end.recv())
    await server_end.send(encode_keep_alive_response((ping.cookie + 1) % 0x10000))
    with pytest.raises(KeepAliveCookieMismatch):
        await asyncio.wait_for(client, 1)


async def test_client_times_out_in_st_server() -> None:
    """Under runPeerWithLimits with timeLimitsKeepAlive, a missing pong is ExceededTimeLimit StServer."""
    client_end, _server_end = _pair()
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(
            run_keep_alive_client(client_end, interval=3600, timeout=0.05),
            1,
        )
    assert info.value.state is KeepAliveState.StServer


async def test_server_times_out_in_st_client() -> None:
    """Once started, the server waits at most StClient's limit for the next ping.

    ``timeLimitsKeepAlive`` StClient ``Just 97`` (KeepAlive/Codec.hs:108-116),
    applied by ``runPeerWithLimits`` inside the running responder.
    """
    client_end, server_end = _pair()
    server = asyncio.create_task(
        run_keep_alive_server(server_end, time_limits=_Limits(0.05, 60.0))
    )
    await client_end.send(encode_keep_alive(7))
    assert decode_message(await asyncio.wait_for(client_end.recv(), 1)) == MsgKeepAliveResponse(7)
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(server, 1)
    assert info.value.state is KeepAliveState.StClient


@pytest.mark.parametrize("earlier_runs", [0, 1])
async def test_server_limits_the_first_wait_of_a_run(earlier_runs: int) -> None:
    """The StClient limit applies from the first wait of a run, before any ping.

    ``aKeepAliveServer`` runs ``keepAliveServer`` under ``runPeerWithLimits
    ... timeLimitsKeepAlive`` from the start of the responder thread
    (ouroboros-consensus 88ae3dbc,
    Ouroboros/Consensus/Network/NodeToNode.hs:1113-1127; StClient ``Just 97``,
    KeepAlive/Codec.hs:108-116). The thread itself starts on demand
    (``StartOnDemandAny``, cardano-diffusion Cardano/Network/NodeToNode.hs:318-321),
    which is the mux's job (network-mux Network/Mux.hs:747-770) and is
    tested in ``tests/node/test_responder_on_demand.py``. A run restarted
    after ``MsgDone`` is a new ``runPeerWithLimits``, limited the same way.
    """
    client_end, server_end = _pair()
    limits = _Limits(0.05, 60.0)
    for _ in range(earlier_runs):
        run = asyncio.create_task(run_keep_alive_server(server_end, time_limits=limits))
        await client_end.send(encode_keep_alive(1))
        assert decode_message(
            await asyncio.wait_for(client_end.recv(), 1)
        ) == MsgKeepAliveResponse(1)
        await client_end.send(encode_done())
        await asyncio.wait_for(run, 1)
    server = asyncio.create_task(run_keep_alive_server(server_end, time_limits=limits))
    with pytest.raises(ExceededTimeLimit) as info:
        await asyncio.wait_for(server, 1)
    assert info.value.state is KeepAliveState.StClient


async def test_server_echoes_until_done() -> None:
    """The keepAliveServer (KeepAlive.hs:106-116): echo every ping, stop on MsgDone."""
    client_end, server_end = _pair()
    server = asyncio.create_task(run_keep_alive_server(server_end))
    for cookie in (0, 1, 0xFFFF):
        await client_end.send(encode_keep_alive(cookie))
        assert decode_message(await client_end.recv()) == MsgKeepAliveResponse(cookie)
    await client_end.send(encode_done())
    await asyncio.wait_for(server, 1)


def test_client_feeds_the_gsv_registry() -> None:
    """KeepAlive.hs:79-92: each pong's sample updates the peer's PeerGSV in ``dqCtx``.

    The client runs inside ``bracketKeepAliveClient`` (KeepAlive/Registry.hs:43-50),
    which hands it ``dqRegistry``.
    """

    def read(dq: TVar) -> dict:
        return atomically(lambda tx: tx.read(dq))

    async def body(dq: TVar) -> None:
        client_end, server_end = _pair()
        stop = asyncio.Event()
        assert read(dq)["peer"].sample_time == 0
        server = asyncio.create_task(run_keep_alive_server(server_end))
        client = asyncio.create_task(
            run_keep_alive_client(
                client_end,
                interval=3600,
                stop_event=stop,
                dq_registry=dq,
                gsv_peer="peer",
            )
        )
        for _ in range(100):
            if read(dq)["peer"].sample_time != 0:
                break
            await asyncio.sleep(0.01)
        gsv = read(dq)["peer"]
        # fromSample: G is half the round trip, S 2e-6 s per byte, V 0.
        assert gsv.sample_time > 0
        assert 0 <= gsv.outbound.g < PICO
        assert gsv.outbound == gsv.inbound
        assert gsv.outbound.s == 2 * 10**6
        stop.set()
        await asyncio.wait_for(client, 1)
        await asyncio.wait_for(server, 1)

    registry = new_keep_alive_registry()
    bracket_keep_alive_client(registry, "peer", lambda dq: asyncio.run(body(dq)))
    assert read(registry.dq_registry) == {}


# ---------------------------------------------------------------------------
# On the driver (m7.7.5b): token-level failure and the byte limits.
#
# ``aKeepAliveClient``/``aKeepAliveServer`` run ``runPeerWithLimits
# codecKeepAlive_v2 byteLimitsKeepAlive timeLimitsKeepAlive`` (ouroboros-consensus
# 88ae3dbc, ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
# Ouroboros/Consensus/Network/NodeToNode.hs:1086-1127, ``blKeepAlive`` at :749).
# ``decodeMsg`` (Codec.hs:62-77) reads ``decodeListLen``, ``decodeWord``, then
# ``case (stok, len, key)``: the second token already decides, so a wrong key
# fails as soon as it arrives, not at the 97 s StClient limit.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hex_",
    [
        "8205",  # (SingClient, 2, 5): unexpected key; the item is incomplete
        "8100",  # (SingClient, 1, 0)
        "8300",  # (SingClient, 3, 0)
        "8202",  # (SingClient, 2, 2)
        "8201",  # MsgKeepAliveResponse in StClient
        "820059ffff",  # a bytes head where decodeWord16 reads: fails before the payload
        "82001a00010000",  # decodeWord16 of 65536
        "9f",  # decodeListLen on an indefinite list
        "a1",  # not a list
        "8220",  # decodeWord on a negative integer
    ],
)
async def test_server_fails_a_wrong_token_at_once(hex_: str) -> None:
    """FAILS on the old runner for the incomplete items: it waited for the item end."""
    client_end, server_end = _pair()
    server = asyncio.create_task(
        run_keep_alive_server(server_end, time_limits=_Limits(60.0, 60.0))
    )
    await client_end.send(bytes.fromhex(hex_))
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(server, 1)
    assert info.value.state is KeepAliveState.StClient
    assert server_end.sent == []


@pytest.mark.parametrize("hex_", ["8200", "8102", "820005"])
async def test_client_fails_a_wrong_token_at_once(hex_: str) -> None:
    """StServer accepts only (SingServer, 2, 1): ``82 00`` fails at its key."""
    client_end, server_end = _pair()
    client = asyncio.create_task(run_keep_alive_client(client_end, interval=3600))
    await asyncio.wait_for(server_end.recv(), 1)
    await server_end.send(bytes.fromhex(hex_))
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(client, 1)
    assert info.value.state is KeepAliveState.StServer


async def test_server_reads_messages_split_and_joined() -> None:
    """``prop_codec_v2_splits2``/``splits3`` (Test.hs:152-158) on the runner: a ping
    split over three chunks, then a ping and MsgDone in one chunk.
    """
    client_end, server_end = _pair()
    server = asyncio.create_task(run_keep_alive_server(server_end))
    for piece in (b"\x82", b"\x00\x19", b"\x10\xe1"):
        await client_end.send(piece)
    assert decode_message(await asyncio.wait_for(client_end.recv(), 1)) == MsgKeepAliveResponse(
        4321
    )
    await client_end.send(encode_keep_alive(9) + encode_done())
    assert decode_message(await asyncio.wait_for(client_end.recv(), 1)) == MsgKeepAliveResponse(9)
    await asyncio.wait_for(server, 1)


def test_codec_checks_tokens_and_frames_by_item() -> None:
    """``codecKeepAlive_v2`` checks the length, so it ends where its item ends."""
    assert not getattr(KeepAliveCodec, "frames_by_decoder", False)
    assert KeepAliveCodec.prefix_check(KeepAliveState.StDone) is None
    assert KeepAliveCodec.prefix_check(KeepAliveState.StClient) is not None


@settings(derandomize=True, max_examples=200, deadline=None)
@given(hst.integers(0, 0xFFFF), hst.sampled_from(["ping", "pong", "done"]))
def test_prop_byte_limits_any_cookie(cookie: int, kind: str) -> None:
    """``prop_byteLimits`` (Test.hs:164-171) over every cookie: each message fits
    ``smallByteLimit`` in the state it is sent in.
    """
    msg = {"ping": MsgKeepAlive, "pong": MsgKeepAliveResponse}.get(kind, lambda _c: MsgDone())(
        cookie
    )
    size = KEEP_ALIVE_BYTE_LIMITS.data_size(encode_message(msg))
    assert size <= KEEP_ALIVE_BYTE_LIMITS.size_limit_for_state(msg.from_state)


def test_protocol_module_reexports_the_type_names() -> None:
    """The runners' module keeps the import path the node and tests use."""
    for name in (
        "KeepAliveState",
        "KeepAliveProtocol",
        "KeepAliveCodec",
        "KaMsgKeepAlive",
        "KaMsgKeepAliveResponse",
        "KaMsgDone",
        "KeepAliveClient",
    ):
        assert hasattr(keepalive_protocol, name), name
    assert keepalive_protocol.KaMsgKeepAlive is MsgKeepAlive
