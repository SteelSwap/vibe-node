"""ProtocolRunner under per-state size and time limits, and pipelined send/collect.

Each test cites the Haskell it is transcribed from (ouroboros-network pin
f4bf3dd0):

* ``Ouroboros.Network.Driver.Limits`` (``L`` below):
  vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs
  ``mkDriverWithLimits`` (L:101-141), ``mkDriverWithLimitsRnd`` (L:215-255),
  ``runDecoderWithLimit`` (L:281-331).
* The driver's tests (``T`` below):
  vendor/ouroboros-network/ouroboros-network/framework/io-tests/Test/Ouroboros/Network/Driver.hs
  ``prop_channel_reqresp`` (T:373-441) and ``prop_channel_ping_pong_with_limits``
  (T:477-546), ported to a CBOR ReqResp protocol. Their failure models
  (``shouldFail``, T:427-440, and ``expectExceedTimeLimit``, T:328-330) are kept.
* The timeout function: ``System.Timeout.timeout`` semantics, used by
  ``withTimeoutSerialNative`` on Unix (network-mux ``Network/Mux/Timeout.hs:63``),
  and the alternative ``timeout`` (Timeout.hs:230-231): a negative limit never
  times out and a zero limit times out at once.
"""

from __future__ import annotations

import asyncio
import enum
import random

import cbor2
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from vibe.core.protocols import (
    Agency,
    Message,
    PeerRole,
    Protocol,
    ProtocolError,
)
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import (
    LARGE_BYTE_LIMIT,
    DecoderFailure,
    ExceededSizeLimit,
    ExceededTimeLimit,
    ProtocolSizeLimits,
    ProtocolTimeLimits,
    ProtocolTimeLimitsWithRnd,
)
from vibe.core.protocols.runner import ProtocolRunner

# ---------------------------------------------------------------------------
# ReqResp, as typed-protocols' Network.TypedProtocol.ReqResp, plus MsgAwait
# (StBusy -> StBusy) so one reply can take two messages, as chain-sync's
# MsgAwaitReply does. The token after MsgAwait is "BusyMustReply".
# ---------------------------------------------------------------------------


class St(enum.Enum):
    StIdle = "idle"
    StBusy = "busy"
    StDone = "done"


class MsgReq(Message[St]):
    def __init__(self, payload: bytes = b"") -> None:
        super().__init__(St.StIdle, St.StBusy)
        self.payload = payload


class MsgResp(Message[St]):
    def __init__(self, payload: bytes = b"") -> None:
        super().__init__(St.StBusy, St.StIdle)
        self.payload = payload


class MsgAwait(Message[St]):
    def __init__(self) -> None:
        super().__init__(St.StBusy, St.StBusy)


class MsgDone(Message[St]):
    def __init__(self) -> None:
        super().__init__(St.StIdle, St.StDone)


BUSY_MUST_REPLY = "BusyMustReply"


class ReqResp(Protocol[St]):
    def initial_state(self) -> St:
        return St.StIdle

    def agency(self, state: St) -> Agency:
        return {St.StIdle: Agency.Client, St.StBusy: Agency.Server, St.StDone: Agency.Nobody}[
            state
        ]

    def valid_messages(self, state: St) -> frozenset[type[Message[St]]]:
        return {
            St.StIdle: frozenset({MsgReq, MsgDone}),
            St.StBusy: frozenset({MsgResp, MsgAwait}),
            St.StDone: frozenset(),
        }[state]

    def state_token(self, state: St, message: Message[St] | None) -> object:
        if isinstance(message, MsgAwait):
            return BUSY_MUST_REPLY
        return state


class Codec:
    def encode(self, m: Message) -> bytes:
        if isinstance(m, MsgReq):
            return cbor2.dumps([0, m.payload])
        if isinstance(m, MsgResp):
            return cbor2.dumps([1, m.payload])
        if isinstance(m, MsgAwait):
            return cbor2.dumps([2])
        if isinstance(m, MsgDone):
            return cbor2.dumps([3])
        raise CodecError(type(m).__name__)

    def decode(self, data: bytes) -> Message:
        term = cbor2.loads(data)
        if not isinstance(term, list) or not term:
            raise CodecError(f"not a message: {term!r}")
        tag = term[0]
        if tag == 0 and len(term) == 2:
            return MsgReq(term[1])
        if tag == 1 and len(term) == 2:
            return MsgResp(term[1])
        if tag == 2 and len(term) == 1:
            return MsgAwait()
        if tag == 3 and len(term) == 1:
            return MsgDone()
        raise CodecError(f"unknown message {term!r}")


CODEC = Codec()


class Pipe:
    """One direction of a byte channel: optional delay and SDU-sized chunking.

    ``delay`` is network-mux's ``delayChannel`` (Network/Mux/Channel.hs:120-129):
    the receiver waits ``delay`` after every ``recv``, inside its own time limit.
    """

    def __init__(self, delay: float = 0.0, chunk: int | None = None) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.delay = delay
        self.chunk = chunk

    async def put(self, data: bytes) -> None:
        if self.chunk is None:
            self.queue.put_nowait(data)
        else:
            for i in range(0, len(data), self.chunk):
                self.queue.put_nowait(data[i : i + self.chunk])

    async def get(self) -> bytes | None:
        data = await self.queue.get()
        if self.delay:
            await asyncio.sleep(self.delay)
        return data


class End:
    """A channel end: sends into ``out``, receives from ``inp``."""

    def __init__(self, out: Pipe, inp: Pipe) -> None:
        self.out = out
        self.inp = inp

    async def send(self, data: bytes) -> None:
        await self.out.put(data)

    async def recv(self) -> bytes | None:
        return await self.inp.get()


def connected(
    *, delay_c2s: float = 0.0, delay_s2c: float = 0.0, chunk: int | None = None
) -> tuple[End, End]:
    c2s = Pipe(delay_c2s, chunk)
    s2c = Pipe(delay_s2c, chunk)
    return End(c2s, s2c), End(s2c, c2s)


def size_limits(limit: int) -> ProtocolSizeLimits:
    return ProtocolSizeLimits(size_limit_for_state=lambda _tok: limit)


def time_limits(limit: float | None) -> ProtocolTimeLimits:
    return ProtocolTimeLimits(time_limit_for_state=lambda _tok: limit)


def client(channel: End, **kw) -> ProtocolRunner:
    return ProtocolRunner(PeerRole.Initiator, ReqResp(), CODEC, channel, **kw)


def server(channel: End, **kw) -> ProtocolRunner:
    return ProtocolRunner(PeerRole.Responder, ReqResp(), CODEC, channel, **kw)


class Feed:
    """A receive-only channel fed by the test, counting recv calls."""

    def __init__(self, *chunks: bytes | None) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.recvs = 0
        for c in chunks:
            self.queue.put_nowait(c)

    def push(self, chunk: bytes | None) -> None:
        self.queue.put_nowait(chunk)

    async def send(self, data: bytes) -> None:  # pragma: no cover - not used
        pass

    async def recv(self) -> bytes | None:
        self.recvs += 1
        return await self.queue.get()


def awaiting_client(feed: Feed, **kw) -> ProtocolRunner:
    """A client runner over ``feed``; :func:`to_busy` moves it to StBusy."""
    return ProtocolRunner(PeerRole.Initiator, ReqResp(), CODEC, feed, **kw)


async def to_busy(r: ProtocolRunner) -> None:
    await r.send_message(MsgReq(b""))


RESP = CODEC.encode(MsgResp(b"x" * 100))  # 103 bytes


# ---------------------------------------------------------------------------
# prop_channel_reqresp (T:373-441): the size half, as a Hypothesis property.
# The server reads under a byte limit; the client sends one MsgReq then MsgDone.
# Expected: ExceededSizeLimit iff an encoded message is longer than the limit.
# ---------------------------------------------------------------------------


def should_fail_size(payload: bytes, limit: int) -> bool:
    # shouldFail (T:427-440), without the delay branch.
    if len(CODEC.encode(MsgReq(payload))) > limit:
        return True
    return len(CODEC.encode(MsgDone())) > limit


async def _reqresp(payload: bytes, limit: int, chunk: int | None) -> Exception | None:
    c_end, s_end = connected(chunk=chunk)
    srv = server(s_end, size_limits=size_limits(limit))
    cli = client(c_end)

    async def run_server() -> None:
        while True:
            msg = await srv.recv_message()
            if isinstance(msg, MsgDone):
                return
            await srv.send_message(MsgResp(b""))

    async def run_client() -> None:
        await cli.send_message(MsgReq(payload))
        await cli.recv_message()
        await cli.send_message(MsgDone())

    s_task = asyncio.create_task(run_server())
    c_task = asyncio.create_task(run_client())
    try:
        await asyncio.wait_for(s_task, 5)
        await c_task
        return None
    except ExceededSizeLimit as exc:
        return exc
    finally:
        c_task.cancel()


@st.composite
def payload_and_limit(draw: st.DrawFn) -> tuple[bytes, int]:
    # ReqRespPayloadWithLimit (T:274-297): limit = 7 + small positive;
    # payload length close to, below, above or at the limit.
    limit = 7 + draw(st.integers(min_value=1, max_value=100))
    n = draw(
        st.one_of(
            st.integers(max(0, limit - 5), limit + 5),
            st.integers(0, limit),
            st.integers(limit, 10 * limit),
            st.just(limit),
        )
    )
    return draw(st.binary(min_size=n, max_size=n)), limit


@given(pl=payload_and_limit(), chunk=st.one_of(st.none(), st.integers(1, 64)))
@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.too_slow])
def test_prop_channel_reqresp_size(pl: tuple[bytes, int], chunk: int | None) -> None:
    payload, limit = pl
    result = asyncio.run(_reqresp(payload, limit, chunk))
    if should_fail_size(payload, limit):
        assert isinstance(result, ExceededSizeLimit)
        assert result.state is St.StIdle
    else:
        assert result is None


# ---------------------------------------------------------------------------
# prop_channel_reqresp (T:373-441): the time half. The client waits for the
# reply under serverTimeout = 0.2 s (T:112-124); the server delays its reply
# by 0, 0.1 or 0.3 s (T:289-296). ExceededTimeLimit iff delay >= serverTimeout.
# ---------------------------------------------------------------------------

SERVER_TIMEOUT = 0.2


@pytest.mark.parametrize("delay", [0.0, 0.1, 0.3])
async def test_prop_channel_reqresp_time(delay: float) -> None:
    c_end, s_end = connected()
    srv = server(s_end)
    cli = client(c_end, time_limits=time_limits(SERVER_TIMEOUT))

    async def run_server() -> None:
        await srv.recv_message()
        await asyncio.sleep(delay)
        await srv.send_message(MsgResp(b""))

    s_task = asyncio.create_task(run_server())
    await cli.send_message(MsgReq(b"hi"))
    if delay >= SERVER_TIMEOUT:
        with pytest.raises(ExceededTimeLimit) as info:
            await cli.recv_message()
        assert info.value.state is St.StBusy
    else:
        assert isinstance(await cli.recv_message(), MsgResp)
    s_task.cancel()


# ---------------------------------------------------------------------------
# runDecoderWithLimit (L:281-331), branch by branch.
# ---------------------------------------------------------------------------


async def test_partial_over_limit_fails_without_another_recv() -> None:
    """``go sz _ (DecodePartial k) | sz > limit = Left Nothing`` (L:316-317).

    An incomplete message whose buffered bytes pass the limit fails at once;
    the driver does not wait for the rest.
    """
    limit = 50
    big = CODEC.encode(MsgResp(b"y" * 200))
    feed = Feed(big[: limit + 1])
    r = awaiting_client(feed, size_limits=size_limits(limit))
    await to_busy(r)
    with pytest.raises(ExceededSizeLimit) as info:
        await asyncio.wait_for(r.recv_message(), 1)
    assert info.value.state is St.StBusy
    assert feed.recvs == 1


async def test_partial_at_limit_reads_more() -> None:
    """``sz > limit`` is strict (L:317): at exactly the limit, the driver reads on."""
    limit = 50
    msg = CODEC.encode(MsgResp(b"y" * 46))  # 50 bytes: 0x82 0x01 0x58 0x2e + 46
    assert len(msg) == limit
    feed = Feed(msg[: limit - 1], msg[limit - 1 :])
    r = awaiting_client(feed, size_limits=size_limits(limit))
    await to_busy(r)
    assert isinstance(await r.recv_message(), MsgResp)


async def test_partial_at_limit_then_over_on_done() -> None:
    """Partial at exactly the limit reads on (L:317-321); the finished message
    is then longer than the limit, so ``DecodeDone`` fails it (L:325-327).
    """
    limit = 50
    msg = CODEC.encode(MsgResp(b"y" * 60))
    feed = Feed(msg[:limit], msg[limit:])
    r = awaiting_client(feed, size_limits=size_limits(limit))
    await to_busy(r)
    with pytest.raises(ExceededSizeLimit):
        await r.recv_message()
    assert feed.recvs == 2


async def test_last_chunk_may_overshoot_when_message_fits() -> None:
    """The last chunk may pass the limit if the message itself fits:
    ``sz' = sz - size trailing`` (L:307-309, :325-328). The rest is trailing.
    """
    limit = len(RESP)
    nxt = CODEC.encode(MsgResp(b"z"))
    feed = Feed(RESP + nxt)
    r = awaiting_client(feed, size_limits=size_limits(limit))
    await to_busy(r)
    first = await r.recv_message()
    assert isinstance(first, MsgResp) and first.payload == b"x" * 100
    await to_busy(r)
    second = await r.recv_message()
    assert second.payload == b"z"
    assert feed.recvs == 1  # the second message came from the trailing bytes


async def test_single_chunk_message_over_limit_fails_on_done() -> None:
    """A complete message one byte over the limit fails at ``DecodeDone`` (L:325-327)."""
    feed = Feed(RESP)
    r = awaiting_client(feed, size_limits=size_limits(len(RESP) - 1))
    await to_busy(r)
    with pytest.raises(ExceededSizeLimit):
        await r.recv_message()


async def test_trailing_bytes_count_towards_the_next_message() -> None:
    """Trailing input is fed first and counted (L:322-323)."""
    limit = 60
    first = CODEC.encode(MsgResp(b""))
    second = CODEC.encode(MsgResp(b"q" * 100))
    # The second message's first 61 bytes arrive as trailing data of the first.
    feed = Feed(first + second[: limit + 1])
    r = awaiting_client(feed, size_limits=size_limits(limit))
    await to_busy(r)
    await r.recv_message()
    await to_busy(r)
    with pytest.raises(ExceededSizeLimit):
        await asyncio.wait_for(r.recv_message(), 1)
    assert feed.recvs == 1


async def test_data_size_is_the_limit_unit() -> None:
    """``dataSize`` measures each chunk (L:320, :322, :326). With ``const 0``,
    as in consensus' ``noByteLimits`` (NodeToNode.hs:728-737), nothing is limited.
    """
    big = CODEC.encode(MsgResp(b"y" * 5000))
    feed = Feed(*[big[i : i + 100] for i in range(0, len(big), 100)])
    limits = ProtocolSizeLimits(size_limit_for_state=lambda _t: 0, data_size=lambda _b: 0)
    r = awaiting_client(feed, size_limits=limits)
    await to_busy(r)
    assert isinstance(await r.recv_message(), MsgResp)


async def test_malformed_cbor_is_decoder_failure() -> None:
    """``DecodeFail`` -> ``Left (Just failure)`` (L:330-331) -> ``DecoderFailure tok``
    (L:139). Reserved additional information 28 is not well-formed CBOR.
    """
    feed = Feed(b"\x1c")
    r = awaiting_client(feed, size_limits=size_limits(1000))
    await to_busy(r)
    with pytest.raises(DecoderFailure) as info:
        await asyncio.wait_for(r.recv_message(), 1)
    assert info.value.state is St.StBusy


async def test_codec_failure_is_decoder_failure() -> None:
    feed = Feed(cbor2.dumps([9]))
    r = awaiting_client(feed)
    await to_busy(r)
    with pytest.raises(DecoderFailure) as info:
        await r.recv_message()
    assert isinstance(info.value, CodecError)  # callers catching CodecError still do
    assert info.value.state is St.StBusy


async def test_end_of_input_mid_message_is_decoder_failure() -> None:
    """``recv`` returning ``Nothing`` feeds the decoder end of input
    (L:319-321), which fails: a DecoderFailure.
    """
    feed = Feed(RESP[:10], None)
    r = awaiting_client(feed)
    await to_busy(r)
    with pytest.raises(DecoderFailure):
        await r.recv_message()


async def test_empty_chunks_are_skipped() -> None:
    """``splits2`` produces empty pieces (Test/Ouroboros/Network/Protocol/Utils.hs:21-22)."""
    feed = Feed(b"", RESP[:3], b"", RESP[3:])
    r = awaiting_client(feed)
    await to_busy(r)
    assert isinstance(await r.recv_message(), MsgResp)


async def test_large_message_across_sdus_within_large_byte_limit() -> None:
    """A message at largeByteLimit (Limits.hs:105-106), in 12,288-byte SDUs,
    is received whole. The old runner gave up after 50 SDUs (about 600 KB).
    """
    head = len(CODEC.encode(MsgResp(b"y" * 100_000))) - 100_000
    msg = CODEC.encode(MsgResp(b"y" * (LARGE_BYTE_LIMIT - head)))
    assert len(msg) == LARGE_BYTE_LIMIT
    feed = Feed(*[msg[i : i + 12288] for i in range(0, len(msg), 12288)])
    r = awaiting_client(feed, size_limits=size_limits(LARGE_BYTE_LIMIT))
    await to_busy(r)
    got = await asyncio.wait_for(r.recv_message(), 30)
    assert len(got.payload) == LARGE_BYTE_LIMIT - head


async def test_large_message_one_byte_over_large_byte_limit() -> None:
    head = len(CODEC.encode(MsgResp(b"y" * 100_000))) - 100_000
    msg = CODEC.encode(MsgResp(b"y" * (LARGE_BYTE_LIMIT - head + 1)))
    feed = Feed(*[msg[i : i + 12288] for i in range(0, len(msg), 12288)])
    r = awaiting_client(feed, size_limits=size_limits(LARGE_BYTE_LIMIT))
    await to_busy(r)
    with pytest.raises(ExceededSizeLimit):
        await asyncio.wait_for(r.recv_message(), 30)


async def test_no_limits_receives_any_size() -> None:
    """Without limits (N2C runs ``runPeer``, ouroboros-consensus
    Network/NodeToClient.hs:448-487) a 3 MB message is received.
    """
    msg = CODEC.encode(MsgResp(b"y" * 3_000_000))
    feed = Feed(*[msg[i : i + 12288] for i in range(0, len(msg), 12288)])
    r = awaiting_client(feed)
    await to_busy(r)
    got = await asyncio.wait_for(r.recv_message(), 30)
    assert len(got.payload) == 3_000_000


# ---------------------------------------------------------------------------
# Time limits: recvMessage wraps the whole runDecodeStep in timeoutFn (L:129-141).
# ---------------------------------------------------------------------------


async def test_wait_forever_never_times_out() -> None:
    """``waitForever = Nothing`` (Limits.hs:117-118); ``fromMaybe (-1)`` (L:130)."""
    feed = Feed()
    r = awaiting_client(feed, time_limits=time_limits(None))
    await to_busy(r)
    task = asyncio.create_task(r.recv_message())
    await asyncio.sleep(0.3)
    assert not task.done()
    feed.push(RESP)
    assert isinstance(await task, MsgResp)


async def test_negative_limit_never_times_out() -> None:
    feed = Feed()
    r = awaiting_client(feed, time_limits=time_limits(-1.0))
    await to_busy(r)
    task = asyncio.create_task(r.recv_message())
    await asyncio.sleep(0.1)
    feed.push(RESP)
    assert isinstance(await task, MsgResp)


async def test_zero_limit_times_out_at_once() -> None:
    """``timeout 0`` returns ``Nothing`` without running the action (Timeout.hs:231)."""
    feed = Feed(RESP)
    r = awaiting_client(feed, time_limits=time_limits(0.0))
    await to_busy(r)
    with pytest.raises(ExceededTimeLimit):
        await r.recv_message()


async def test_time_limit_covers_the_whole_message() -> None:
    """The timeout wraps the decode of all chunks (L:131-133), not each chunk."""
    feed = Feed()
    r = awaiting_client(feed, time_limits=time_limits(0.2))
    await to_busy(r)

    async def trickle() -> None:
        for i in range(len(RESP)):
            feed.push(RESP[i : i + 1])
            await asyncio.sleep(0.01)

    t = asyncio.create_task(trickle())
    with pytest.raises(ExceededTimeLimit):
        await r.recv_message()
    t.cancel()


async def test_time_limit_uses_the_state_token() -> None:
    """Limits take the ``StateToken`` (Limits.hs:32-35): after MsgAwait the token
    is BusyMustReply, whose limit here is forever, while StBusy's is 0.1 s.
    """
    feed = Feed(CODEC.encode(MsgAwait()))
    limits = ProtocolTimeLimits(
        time_limit_for_state=lambda tok: None if tok == BUSY_MUST_REPLY else 0.1
    )
    r = awaiting_client(feed, time_limits=limits)
    await to_busy(r)
    assert r.token is St.StBusy
    assert isinstance(await r.recv_message(), MsgAwait)
    assert r.token == BUSY_MUST_REPLY
    task = asyncio.create_task(r.recv_message())
    await asyncio.sleep(0.3)
    feed.push(RESP)
    assert isinstance(await task, MsgResp)


async def test_time_limits_with_rnd_thread_the_generator() -> None:
    """``mkDriverWithLimitsRnd`` draws the limit with the generator and keeps
    the returned one for the next message (L:239-252).
    """
    seen: list[random.Random] = []

    def draw(tok: object, rnd: random.Random) -> tuple[float | None, random.Random]:
        seen.append(rnd)
        nxt = random.Random(rnd.random())
        return 5.0, nxt

    rnd0 = random.Random(1)
    feed = Feed(RESP, RESP)
    r = awaiting_client(feed, time_limits=ProtocolTimeLimitsWithRnd(draw), rnd=rnd0)
    await to_busy(r)
    await r.recv_message()
    await to_busy(r)
    await r.recv_message()
    assert seen[0] is rnd0
    assert seen[1] is not rnd0


# ---------------------------------------------------------------------------
# Pipelining: send_pipelined / collect (typed-protocols YieldPipelined /
# Collect, run by runPipelinedPeerWithLimits, L:497-522).
# ---------------------------------------------------------------------------


async def _echo_server(srv: ProtocolRunner, n: int, *, await_first: bool = False) -> None:
    for i in range(n):
        req = await srv.recv_message()
        if await_first:
            await srv.send_message(MsgAwait())
        await srv.send_message(MsgResp(req.payload))
    await srv.recv_message()  # MsgDone


async def test_pipelined_replies_are_collected_in_fifo_order() -> None:
    c_end, s_end = connected(chunk=5)
    cli = client(c_end)
    srv = server(s_end)
    s_task = asyncio.create_task(_echo_server(srv, 5))
    for i in range(5):
        await cli.send_pipelined(MsgReq(bytes([i])))
        assert cli.state is St.StIdle
    assert cli.outstanding == 5
    got = []
    for i in range(5):
        msg = await cli.collect()
        got.append(msg.payload)
        assert cli.outstanding == 4 - i
    assert got == [bytes([i]) for i in range(5)]
    await cli.send_message(MsgDone())
    await s_task
    await cli.aclose()


async def test_pipelined_reply_of_two_messages() -> None:
    """A receiver may await several messages (MsgAwait then MsgResp) before the
    state returns to one where we have agency; only then is the send collected.
    """
    c_end, s_end = connected()
    cli = client(c_end)
    srv = server(s_end)
    s_task = asyncio.create_task(_echo_server(srv, 2, await_first=True))
    await cli.send_pipelined(MsgReq(b"a"))
    await cli.send_pipelined(MsgReq(b"b"))
    kinds = []
    while cli.outstanding:
        kinds.append(type(await cli.collect()).__name__)
    assert kinds == ["MsgAwait", "MsgResp", "MsgAwait", "MsgResp"]
    await cli.send_message(MsgDone())
    await s_task
    await cli.aclose()


async def test_non_pipelined_transitions_need_no_outstanding() -> None:
    """Yield, Await and Done need ``Outstanding pl ~ Z`` (typed-protocols Peer)."""
    feed = Feed()
    r = awaiting_client(feed)
    await r.send_pipelined(MsgReq(b""))
    with pytest.raises(ProtocolError, match="outstanding"):
        await r.send_message(MsgReq(b""))
    with pytest.raises(ProtocolError, match="outstanding"):
        await r.recv_message()
    await r.aclose()


async def test_collect_needs_an_outstanding_send() -> None:
    r = awaiting_client(Feed())
    with pytest.raises(ProtocolError, match="nothing outstanding"):
        await r.collect()


async def test_try_collect_is_collect_just() -> None:
    """``Collect (Just k') k`` polls with ``tryReadTQueue``: ``None`` while the
    reply has not arrived, the message once it has (typed-protocols
    Driver.hs:315-322); a reply of two messages completes on the second.
    """
    feed = Feed()
    r = awaiting_client(feed)
    with pytest.raises(ProtocolError, match="nothing outstanding"):
        r.try_collect()
    await r.send_pipelined(MsgReq(b""))
    assert r.try_collect() is None
    assert r.outstanding == 1
    feed.push(CODEC.encode(MsgAwait()))
    await asyncio.sleep(0.05)
    assert isinstance(r.try_collect(), MsgAwait)
    assert r.outstanding == 1
    assert r.try_collect() is None
    feed.push(RESP)
    await asyncio.sleep(0.05)
    assert isinstance(r.try_collect(), MsgResp)
    assert r.outstanding == 0
    await r.aclose()


async def test_try_collect_raises_a_receiver_failure() -> None:
    feed = Feed(b"\x1c")
    r = awaiting_client(feed)
    await r.send_pipelined(MsgReq(b""))
    await asyncio.sleep(0.05)
    with pytest.raises(DecoderFailure):
        r.try_collect()
    await r.aclose()


async def test_send_pipelined_checks_agency() -> None:
    r = ProtocolRunner(PeerRole.Responder, ReqResp(), CODEC, Feed())
    with pytest.raises(ProtocolError, match="does not have agency"):
        await r.send_pipelined(MsgReq(b""))


async def test_pipelined_receive_times_out_without_collect() -> None:
    """The receiver runs as soon as the request is out (runPipelinedPeerWithDriver
    reads replies on its own thread), so its time limit runs whether or not
    the caller is collecting.
    """
    feed = Feed()
    r = awaiting_client(feed, time_limits=time_limits(0.2))
    await r.send_pipelined(MsgReq(b""))
    await asyncio.sleep(0.3)
    feed.push(RESP)  # too late: the limit ran out at 0.2 s
    with pytest.raises(ExceededTimeLimit):
        await asyncio.wait_for(r.collect(), 0.05)
    await r.aclose()


async def test_pipelined_reply_in_time_collected_late() -> None:
    feed = Feed()
    r = awaiting_client(feed, time_limits=time_limits(0.2))
    await r.send_pipelined(MsgReq(b""))
    await asyncio.sleep(0.05)
    feed.push(RESP)
    await asyncio.sleep(0.3)  # collect long after the limit; the reply was in time
    assert isinstance(await r.collect(), MsgResp)
    await r.aclose()


async def test_receiver_failure_surfaces_on_the_next_send() -> None:
    feed = Feed(b"\x1c")
    r = awaiting_client(feed)
    await r.send_pipelined(MsgReq(b""))
    await asyncio.sleep(0.05)
    with pytest.raises(DecoderFailure):
        await r.send_pipelined(MsgReq(b""))
    await r.aclose()


@pytest.mark.parametrize(
    ("delay", "limit"),
    [(0.0, 0.2), (0.02, 0.3), (0.05, 0.3), (0.05, 0.1), (0.1, 0.1)],
)
async def test_prop_channel_ping_pong_with_limits(delay: float, limit: float) -> None:
    """prop_channel_ping_pong_with_limits (T:477-546): a pipelined client and a
    counting server over channels delayed by ``delay`` each way, the client
    under the time limit. ExceededTimeLimit iff ``timelimit <= rtt`` (T:328-330),
    where the first reply's wait is one delay at each end.
    """
    c_end, s_end = connected(delay_c2s=delay, delay_s2c=delay)
    cli = client(c_end, time_limits=time_limits(limit))
    srv = server(s_end, time_limits=time_limits(limit + 1.0))
    n = 3
    s_task = asyncio.create_task(_echo_server(srv, n))
    expect_timeout = limit <= 2 * delay
    try:
        for i in range(n):
            await cli.send_pipelined(MsgReq(bytes([i])))
        if expect_timeout:
            with pytest.raises(ExceededTimeLimit):
                for _ in range(n):
                    await cli.collect()
        else:
            for _ in range(n):
                await cli.collect()
            await cli.send_message(MsgDone())
            await s_task
    finally:
        s_task.cancel()
        await cli.aclose()


# ---------------------------------------------------------------------------
# Decoder framing (m7.7.5b): the message ends where the decoder stops.
#
# ``runDecoderWithLimit`` (L:281-331) runs the codec's decoder; ``DecodeDone x
# trailing`` hands the unread bytes on as the next message's start (L:325-328).
# A codec whose decoder ignores declared lengths (peer sharing,
# ouroboros-network protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:62-70)
# needs that framing; ``ChannelReader(decoder_framing=True)`` gives it. The
# check below is that ``decodeMsg SingIdle`` in head-by-head form.
# ---------------------------------------------------------------------------


def _idle_decoder(_token: object):
    from vibe.core.protocols.cbor_prefix import decode_list_len, decode_word, decode_word8, fail

    def check():
        decode_list_len((yield))
        key = decode_word((yield))
        if key == 0:
            decode_word8((yield))
        elif key != 2:
            fail(f"unexpected key {key}")

    return check()


def _indef_words(_token: object):
    from vibe.core.protocols.cbor_prefix import (
        decode_list_len_indef,
        decode_sequence_len_indef,
        decode_word,
    )

    def word(head):
        decode_word(head)
        return
        yield  # pragma: no cover

    def check():
        decode_list_len_indef((yield))
        yield from decode_sequence_len_indef((yield), word)

    return check()


def _decoding_reader(feed: Feed, check=_idle_decoder, **kw):
    from vibe.core.protocols.runner import ChannelReader

    return ChannelReader(feed, prefix_check=check, decoder_framing=True, **kw)


async def test_decoder_framing_ends_where_the_decoder_stops() -> None:
    """``81 00 05`` is three tokens; ``83 00 05 81 02`` leaves ``81 02`` trailing."""
    r = _decoding_reader(Feed(bytes.fromhex("810005"), bytes.fromhex("8300058102")))
    assert await r.read(St.StIdle) == bytes.fromhex("810005")
    assert await r.read(St.StIdle) == bytes.fromhex("830005")
    assert r.trailing == bytes.fromhex("8102")
    assert await r.read(St.StIdle) == bytes.fromhex("8102")


async def test_decoder_framing_done_at_the_limit_with_trailing_passes() -> None:
    """``DecodeDone``: ``sz - size trailing`` = 3 is not over a limit of 3 (L:325-328)."""
    feed = Feed(bytes.fromhex("8100058102"))
    r = _decoding_reader(feed, size_limits=size_limits(3))
    assert await r.read(St.StIdle) == bytes.fromhex("810005")
    assert r.trailing == bytes.fromhex("8102")


async def test_decoder_framing_done_one_byte_over_fails() -> None:
    feed = Feed(bytes.fromhex("8100058102"))
    r = _decoding_reader(feed, size_limits=size_limits(2))
    with pytest.raises(ExceededSizeLimit) as info:
        await r.read(St.StIdle)
    assert info.value.state is St.StIdle


async def test_decoder_framing_partial_over_the_limit_fails_without_another_recv() -> None:
    """``DecodePartial`` with ``sz > limit`` is ``Left Nothing`` (L:316-317)."""
    feed = Feed(bytes.fromhex("9f") + bytes(10))  # 11 bytes, no break yet
    r = _decoding_reader(feed, check=_indef_words, size_limits=size_limits(10))
    with pytest.raises(ExceededSizeLimit):
        await asyncio.wait_for(r.read(St.StBusy), 1)
    assert feed.recvs == 1


async def test_decoder_framing_partial_at_the_limit_reads_on() -> None:
    """``sz > limit`` is strict (L:317): partial at exactly the limit reads on;
    the finished message is then one byte over, which ``DecodeDone`` fails
    (L:325-327). One byte shorter, the same split fits.
    """
    feed = Feed(bytes.fromhex("9f") + bytes(9), bytes.fromhex("ff"))
    r = _decoding_reader(feed, check=_indef_words, size_limits=size_limits(10))
    with pytest.raises(ExceededSizeLimit):
        await r.read(St.StBusy)
    assert feed.recvs == 2
    feed = Feed(bytes.fromhex("9f") + bytes(8), bytes.fromhex("ff"))
    r = _decoding_reader(feed, check=_indef_words, size_limits=size_limits(10))
    assert await r.read(St.StBusy) == bytes.fromhex("9f") + bytes(8) + b"\xff"


async def test_decoder_framing_rejected_head_beats_the_size_test() -> None:
    """``DecodeFail`` is returned before ``go`` looks at ``sz`` again (L:330-331)."""
    feed = Feed(bytes.fromhex("8204") + bytes(100))
    r = _decoding_reader(feed, size_limits=size_limits(5))
    with pytest.raises(DecoderFailure) as info:
        await r.read(St.StIdle)
    assert info.value.state is St.StIdle


async def test_decoder_framing_end_of_input_mid_message_is_decoder_failure() -> None:
    """``recv`` returning ``Nothing`` mid-message (L:319-321)."""
    r = _decoding_reader(Feed(bytes.fromhex("8100"), None))
    with pytest.raises(DecoderFailure):
        await r.read(St.StIdle)


async def test_decoder_framing_reserved_head_is_decoder_failure() -> None:
    r = _decoding_reader(Feed(bytes.fromhex("1c")))
    with pytest.raises(DecoderFailure):
        await r.read(St.StIdle)


def test_decoder_framing_needs_a_prefix_check() -> None:
    from vibe.core.protocols.runner import ChannelReader

    with pytest.raises(TypeError):
        ChannelReader(Feed(), decoder_framing=True)


class _DecoderFramedCodec(Codec):
    """``Codec`` plus ``frames_by_decoder``: the runner frames it by decoder."""

    frames_by_decoder = True

    @staticmethod
    def prefix_check(token: object):
        def check():
            from vibe.core.protocols.cbor_prefix import decode_list_len, decode_word, skip

            decode_list_len((yield))
            key = decode_word((yield))
            if key in (0, 1):
                yield from skip((yield))

        return check()

    def decode(self, data: bytes) -> Message:
        # The decoder reads the key's fields whatever length was declared.
        key, *rest = cbor2.loads(b"\x9f" + data[1:] + b"\xff")
        return {0: MsgReq, 1: MsgResp}[key](*rest) if key in (0, 1) else MsgDone()


async def test_runner_frames_by_decoder_when_the_codec_asks() -> None:
    """``frames_by_decoder``: ``81 01 40`` is MsgResp b"" with a declared length of 1."""
    feed = Feed(bytes.fromhex("810140") + bytes.fromhex("8203"))
    r = ProtocolRunner(PeerRole.Initiator, ReqResp(), _DecoderFramedCodec(), feed)
    await to_busy(r)
    msg = await r.recv_message()
    assert isinstance(msg, MsgResp) and msg.payload == b""
    assert r._reader.trailing == bytes.fromhex("8203")


def test_runner_without_frames_by_decoder_keeps_item_framing() -> None:
    r = ProtocolRunner(PeerRole.Initiator, ReqResp(), CODEC, Feed())
    assert r._reader._decoder_framing is False


def test_runner_frames_by_decoder_needs_a_prefix_check() -> None:
    class NoCheck(Codec):
        frames_by_decoder = True

    with pytest.raises(TypeError):
        ProtocolRunner(PeerRole.Initiator, ReqResp(), NoCheck(), Feed())
