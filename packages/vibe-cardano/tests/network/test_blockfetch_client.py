"""The block-fetch client (m7.7.9b): Haskell's ``blockFetchClient`` and ``ClientState``, transcribed.

Every test cites the Haskell it checks. ``C`` is ouroboros-network f4bf3dd0
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs``, ``CS`` is
``.../BlockFetch/ClientState.hs``, ``BC`` is
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs``.
The same behaviour is replayed against Haskell's own run in
``tests/conformance/network/test_blockfetch_client_vectors.py``.

* the codec: ``MsgRequestRange`` and ``MsgClientDone`` bytes, the server
  messages, ``MsgBlock`` through the Cardano block codec;
* the sender: one range per fragment, ``AF.last`` to ``AF.head``, pipelined;
  ``Terminate`` drains, then ``MsgClientDone``; an empty fragment;
* the receiver: every branch of ``receiverBusy`` and ``receiverStreaming``,
  in Haskell's order;
* ``ClientState``: the ``FetchRequest`` semigroup, ``addHeadersInFlight``
  under merging, the watermark transitions, ``completeFetchBatch``;
* the consensus half: the HFC ``blockMatchesHeader`` on the vendored
  ``CardanoNodeToNodeVersion2`` goldens (own pair True, cross-era False,
  another golden's body False), ``estimateBlockSize``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.consensus.hardfork.cardano.eras import (
    CardanoEra,
    block_tag_of_era,
)
from vibe.cardano.consensus.hardfork.combinator.block import block_matches_header
from vibe.cardano.consensus.miniprotocol.blockfetch import client_interface as ci
from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import (
    NO_MAX_SLOT_NO,
    ORIGIN,
    ChainRange,
    HeaderFields,
    Point,
    block_point,
)
from vibe.cardano.network.blockfetch_client import (
    BlockFetchClientCodec,
    BlockFetchProtocolFailureInvalidBody,
    BlockFetchProtocolFailureTooFewBlocks,
    BlockFetchProtocolFailureTooManyBlocks,
    BlockFetchProtocolFailureWrongBlock,
    block_fetch_client,
    read_cardano_block,
)
from vibe.cardano.network.blockfetch_client_state import (
    INITIAL_PEER_FETCH_IN_FLIGHT,
    PEER_FETCH_STATUS_BUSY,
    AcknowledgedFetchRequest,
    ClientTerminating,
    CompletedBlockFetch,
    FetchClientContext,
    FetchClientPolicy,
    FetchRequest,
    IsIdle,
    PeerFetchInFlight,
    PeerFetchInFlightLimits,
    PeerFetchStatusReady,
    RejectedFetchBatch,
    StartedFetchBatch,
    add_headers_in_flight,
    add_new_fetch_request,
    busy_if_over_high_watermark,
    new_fetch_client_state_vars,
    read_fetch_client_state,
    ready_if_under_low_watermark,
)
from vibe.cardano.network.blockfetch_protocol import (
    BfMsgBatchDone,
    BfMsgBlock,
    BfMsgClientDone,
    BfMsgNoBlocks,
    BfMsgRequestRange,
    BfMsgStartBatch,
    BlockFetchState,
)
from vibe.cardano.network.chainsync_client import ControlMessage, read_cardano_header
from vibe.cardano.network.peer_gsv import GSV, PeerGSV
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.stm import atomically

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)
SHELLEY_BASED = ("Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway")

# ---------------------------------------------------------------------------
# Toy headers and blocks (as the exporter's H and B)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class H:
    """A header: point, block number, size (``blockFetchSize``) and the body it names."""

    n: int
    size: int = 100
    body: int | None = None

    @property
    def hash(self) -> bytes:
        return self.n.to_bytes(32, "big")

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=10 * self.n, block_no=self.n, hash=self.hash)


@dataclass(frozen=True, slots=True)
class B:
    """A block: the header it carries, and its body."""

    header: H
    body: int

    def get_header_fields(self) -> HeaderFields:
        return self.header.get_header_fields()


def body_of(h: H) -> int:
    return h.n if h.body is None else h.body


CHAIN = [H(i) for i in range(1, 7)]
BY_N = {h.n: h for h in CHAIN}


def frag(lo: int, hi: int, chain: list[H] = CHAIN) -> AnchoredFragment[H]:
    """Headers ``lo..hi`` (1-based, inclusive), anchored at ``lo - 1``."""
    anchor = (
        AnchorGenesis()
        if lo == 1
        else Anchor(slot=10 * (lo - 1), hash=chain[lo - 2].hash, block_no=lo - 1)
    )
    return AnchoredFragment.from_oldest_first(anchor, chain[lo - 1 : hi])


#: 10 ms each way, 2 us per byte: the 192 KiB / 384 KiB floor watermarks.
GSV_FLOOR = PeerGSV(0, GSV(10**10, 2 * 10**6, 0), GSV(10**10, 2 * 10**6, 0))
LIMITS = PeerFetchInFlightLimits(
    in_flight_bytes_high_watermark=393216, in_flight_bytes_low_watermark=196608
)

# ---------------------------------------------------------------------------
# A scripted server over the client's codec bytes
# ---------------------------------------------------------------------------


class Channel:
    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: asyncio.Queue[bytes] = asyncio.Queue()
        self.log: list[bytes] = []

    async def send(self, payload: bytes) -> None:
        self.log.append(payload)
        await self.sent.put(payload)

    async def recv(self) -> bytes:
        return await self.inbox.get()


def _uint(n: int) -> bytes:
    return bytes([n]) if n < 24 else bytes([24, n])


def enc_block(b: B) -> bytes:
    """``MsgBlock`` ``[4, [header n, body]]`` (bodies below 256)."""
    return b"\x82\x04\x82" + _uint(b.header.n) + _uint(b.body)


def read_block(d: Any) -> B:
    assert d.decode_list_len() == 2
    return B(BY_N[d.decode_word()], d.decode_word())


START, NO_BLOCKS, DONE = b"\x81\x02", b"\x81\x03", b"\x81\x05"


class Run:
    """One client run: state vars, a recording tracer and policy, and the control message."""

    def __init__(self, *, terminate_on_ack: bool = True) -> None:
        self.vars = new_fetch_client_state_vars()
        self.ctrl = ControlMessage.CONTINUE
        self.events: list[Any] = []
        self.stored: list[tuple[Point, Any, PeerFetchInFlight]] = []
        self.terminate_on_ack = terminate_on_ack
        self.ch = Channel()

        async def add(p: Point, b: Any) -> None:
            inflight = atomically(lambda tx: tx.read(self.vars.in_flight_var))
            self.stored.append((p, b, inflight))

        self.policy = FetchClientPolicy(
            block_fetch_size=lambda h: h.size,
            block_matches_header=lambda h, b: b if body_of(h) == b.body else None,
            add_fetched_block=add,
            header_forge_utc_time=lambda _h: datetime(2026, 1, 1, tzinfo=UTC),
        )

    def tracer(self, e: Any) -> None:
        self.events.append(e)
        if self.terminate_on_ack and isinstance(e, AcknowledgedFetchRequest):
            self.ctrl = ControlMessage.TERMINATE

    def post(self, *fragments: AnchoredFragment[H]) -> None:
        add_new_fetch_request(
            self.tracer,
            self.policy.block_fetch_size,
            FetchRequest(fragments),
            GSV_FLOOR,
            self.vars,
        )

    def client(self) -> Any:
        ctx = FetchClientContext(policy=self.policy, state_vars=self.vars, tracer=self.tracer)
        return block_fetch_client(
            ctx, self.ch, control_message=lambda: self.ctrl, read_block=read_block
        )

    async def serve(self, *replies: list[bytes] | None) -> None:
        """Answer each MsgRequestRange with the next reply (``None``: MsgNoBlocks)."""
        for r in replies:
            msg = await self.ch.sent.get()
            assert msg[:2] == b"\x83\x00", msg.hex()
            if r is None:
                await self.ch.inbox.put(NO_BLOCKS)
                continue
            for m in (START, *r, DONE):
                await self.ch.inbox.put(m)

    async def go(self, *replies: list[bytes] | None) -> None:
        server = asyncio.ensure_future(self.serve(*replies))
        try:
            await asyncio.wait_for(self.client(), 10)
        finally:
            server.cancel()

    def state(self) -> tuple[Any, PeerFetchInFlight]:
        status, inflight, _ = atomically(lambda tx: read_fetch_client_state(tx, self.vars))
        return status, inflight


def honest(lo: int, hi: int) -> list[bytes]:
    return [enc_block(B(BY_N[i], i)) for i in range(lo, hi + 1)]


def pt(n: int) -> Point:
    return block_point(BY_N[n])


# ---------------------------------------------------------------------------
# Codec (BC:78-137)
# ---------------------------------------------------------------------------


def test_request_range_bytes() -> None:
    """``encodeListLen 3 <> encodeWord 0 <> encodePoint from <> encodePoint to`` (BC:89-93),
    ``encodePoint`` = ``[slot, hash]`` / ``[]`` for genesis (ouroboros-network
    ``api/lib/Ouroboros/Network/Block.hs``, ``encodePoint``).
    """
    codec = BlockFetchClientCodec(read_block)
    a = Point(slot=1, hash=b"\xaa" * 32)
    b = Point(slot=300, hash=b"\xbb" * 32)
    want = (
        b"\x83\x00"
        + b"\x82\x01\x58\x20"
        + b"\xaa" * 32
        + b"\x82\x19\x01\x2c\x58\x20"
        + b"\xbb" * 32
    )
    assert codec.encode(BfMsgRequestRange(a, b)) == want
    assert codec.encode(BfMsgRequestRange(ORIGIN, b))[:3] == b"\x83\x00\x80"
    assert codec.encode(BfMsgClientDone()) == b"\x81\x01"  # BC:94-95


def test_server_messages_decode() -> None:
    """``[2]`` StartBatch, ``[3]`` NoBlocks, ``[4, block]`` Block, ``[5]`` BatchDone (BC:113-127)."""
    codec = BlockFetchClientCodec(read_block)
    assert isinstance(codec.decode(START), BfMsgStartBatch)
    assert isinstance(codec.decode(NO_BLOCKS), BfMsgNoBlocks)
    assert isinstance(codec.decode(DONE), BfMsgBatchDone)
    msg = codec.decode(enc_block(B(CHAIN[0], 7)))
    assert isinstance(msg, BfMsgBlock)
    assert msg.block_cbor == B(CHAIN[0], 7)
    for bad in (b"\x82\x02\x00", b"\x81\x04", b"\x81\x00", b"\x81\x06"):
        with pytest.raises(CodecError):
            codec.decode(bad)


def test_encode_refuses_server_messages() -> None:
    with pytest.raises(CodecError):
        BlockFetchClientCodec(read_block).encode(BfMsgStartBatch())


# ---------------------------------------------------------------------------
# The sender (C:94-194)
# ---------------------------------------------------------------------------


async def test_one_range_per_fragment_last_to_head() -> None:
    """``senderActive``: ``ChainRange (blockPoint (AF.last f)) (blockPoint (AF.head f))``
    (C:159-166), one ``MsgRequestRange`` per fragment, all pipelined before any reply.
    """
    r = Run()
    r.post(frag(1, 3), frag(5, 6))
    client = asyncio.ensure_future(r.client())
    first = await asyncio.wait_for(r.ch.sent.get(), 5)
    second = await asyncio.wait_for(r.ch.sent.get(), 5)
    codec = BlockFetchClientCodec(read_block)
    assert first == codec.encode(BfMsgRequestRange(pt(1), pt(3)))
    assert second == codec.encode(BfMsgRequestRange(pt(5), pt(6)))
    for m in (START, *honest(1, 3), DONE, START, *honest(5, 6), DONE):
        await r.ch.inbox.put(m)
    await asyncio.wait_for(client, 5)
    assert [p for p, _, _ in r.stored] == [pt(i) for i in (1, 2, 3, 5, 6)]
    assert r.ch.log[-1] == b"\x81\x01"


async def test_terminate_drains_then_client_done() -> None:
    """``senderTerminate (Succ n) = Collect Nothing (\\_ -> senderTerminate n)``, then
    ``Yield MsgClientDone`` (C:186-194): ``MsgClientDone`` goes out only once every
    outstanding reply is in; ``ClientTerminating`` carries the count (C:126-128).
    """
    r = Run()
    r.post(frag(1, 2), frag(4, 4))
    client = asyncio.ensure_future(r.client())
    await asyncio.wait_for(r.ch.sent.get(), 5)
    await asyncio.wait_for(r.ch.sent.get(), 5)
    for _ in range(50):
        if any(isinstance(e, ClientTerminating) for e in r.events):
            break
        await asyncio.sleep(0.01)
    assert ClientTerminating(2) in r.events
    assert r.ch.sent.empty()  # no MsgClientDone while replies are outstanding
    for m in (START, *honest(1, 2), DONE):
        await r.ch.inbox.put(m)
    await asyncio.sleep(0.05)
    assert r.ch.sent.empty()
    await r.ch.inbox.put(NO_BLOCKS)
    await asyncio.wait_for(client, 5)
    assert r.ch.log[-1] == b"\x81\x01"
    status, inflight = r.state()
    assert inflight.reqs_in_flight == 0
    assert status == PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)


async def test_terminate_wins_over_a_waiting_request() -> None:
    """``timeoutWithControlMessage`` reads the control message first: ``Terminate``
    gives ``Nothing`` even with a request in the var (ControlMessage.hs:43-55).
    """
    r = Run()
    r.post(frag(1, 1))
    r.ctrl = ControlMessage.TERMINATE
    await asyncio.wait_for(r.client(), 5)
    assert r.ch.log == [b"\x81\x01"]
    assert r.events[-1] == ClientTerminating(0)
    assert not any(isinstance(e, AcknowledgedFetchRequest) for e in r.events)


async def test_empty_fragment_fails_the_irrefutable_pattern() -> None:
    """``Right lower = AF.last fragment`` under a compiled-out ``assert`` (C:159-166):
    an empty fragment is a pattern failure when the strict ``ChainRange`` is built.
    """
    r = Run()
    r.post(AnchoredFragment.from_oldest_first(AnchorGenesis(), []))
    with pytest.raises(ValueError, match="irrefutable pattern"):
        await asyncio.wait_for(r.client(), 5)


# ---------------------------------------------------------------------------
# The receiver (C:197-290)
# ---------------------------------------------------------------------------


async def test_no_blocks_rejects_the_batch() -> None:
    """``MsgNoBlocks``: ``rejectedFetchBatch`` (C:206-213): the range leaves the
    in-flight state, one request fewer, ready under the low watermark (CS:658-694).
    """
    r = Run()
    r.post(frag(1, 3))
    await r.go(None)
    [rej] = [e for e in r.events if isinstance(e, RejectedFetchBatch)]
    assert rej.range == ChainRange(pt(1), pt(3))
    assert rej.inflight.reqs_in_flight == 0
    assert rej.inflight.bytes_in_flight == 0
    assert rej.inflight.blocks_in_flight == frozenset()
    assert rej.status == PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)
    assert r.stored == []


async def test_start_batch_traces_and_blocks_complete_in_order() -> None:
    """``MsgStartBatch``: ``startedFetchBatch`` (C:215-222); each block is added
    (``addFetchedBlock``) while still in flight, then ``completeBlockDownload``
    (C:278-282: the block is never in neither set); ``MsgBatchDone`` with no
    header left is ``completeFetchBatch`` (C:240-246).
    """
    r = Run()
    r.post(frag(1, 3))
    await r.go(honest(1, 3))
    kinds = [type(e).__name__ for e in r.events if not isinstance(e, ClientTerminating)]
    assert kinds == [
        "AddedFetchRequest",
        "AcknowledgedFetchRequest",
        "SendFetchRequest",
        "StartedFetchBatch",
        "CompletedBlockFetch",
        "CompletedBlockFetch",
        "CompletedBlockFetch",
        "CompletedFetchBatch",
    ]
    # The sender may reach senderTerminate while the reply streams (it takes the
    # next request at once); it waits for the reply either way.
    assert ClientTerminating(1) in r.events or ClientTerminating(0) in r.events
    for i, (p, b, inflight) in enumerate(r.stored, start=1):
        assert p == pt(i)
        assert b == B(BY_N[i], i)
        assert p in inflight.blocks_in_flight  # added before it leaves the in-flight set
    sizes = [e.inflight.bytes_in_flight for e in r.events if isinstance(e, CompletedBlockFetch)]
    assert sizes == [200, 100, 0]


@pytest.mark.parametrize(
    ("reply", "failure", "stored"),
    [
        # (BatchDone, _:_): TooFewBlocks (C:286-287)
        (honest(1, 2), BlockFetchProtocolFailureTooFewBlocks, 2),
        ([], BlockFetchProtocolFailureTooFewBlocks, 0),
        # (Block, []): TooManyBlocks (C:289-290)
        (honest(1, 4), BlockFetchProtocolFailureTooManyBlocks, 3),
        # point mismatch: WrongBlock (C:256-257), checked before the body
        ([enc_block(B(BY_N[2], 2))], BlockFetchProtocolFailureWrongBlock, 0),
        ([*honest(1, 1), enc_block(B(BY_N[3], 3))], BlockFetchProtocolFailureWrongBlock, 1),
        # blockMatchesHeader Nothing: InvalidBody (C:262-264)
        ([*honest(1, 1), enc_block(B(BY_N[2], 3))], BlockFetchProtocolFailureInvalidBody, 1),
    ],
)
async def test_streaming_failures(reply: list[bytes], failure: type, stored: int) -> None:
    """``receiverStreaming``'s failure branches: raised out of the client
    (``throwIO``), nothing stored past the failing block, no ``MsgClientDone``.
    """
    r = Run()
    r.post(frag(1, 3))
    with pytest.raises(failure):
        await r.go(reply)
    assert len(r.stored) == stored
    assert b"\x81\x01" not in r.ch.log


async def test_wrong_point_wins_over_wrong_body() -> None:
    """The point is compared before ``blockMatchesHeader`` (C:255-264): a block of
    another header with a body that would not match is WrongBlock, not InvalidBody.
    """
    r = Run()
    r.post(frag(1, 2))
    with pytest.raises(BlockFetchProtocolFailureWrongBlock):
        await r.go([enc_block(B(BY_N[2], 99))])


async def test_swapped_body_is_invalid_and_not_stored() -> None:
    """A block with the right point and another block's body: ``InvalidBody``
    before ``addFetchedBlock`` (C:258-282); the blocks before it are stored.
    """
    r = Run()
    r.post(frag(1, 3))
    with pytest.raises(BlockFetchProtocolFailureInvalidBody):
        await r.go([*honest(1, 1), enc_block(B(BY_N[2], 3)), *honest(3, 3)])
    assert [p for p, _, _ in r.stored] == [pt(1)]
    _, inflight = r.state()
    assert inflight.blocks_in_flight == frozenset({pt(2), pt(3)})


async def test_undecodable_block_is_a_decoder_failure() -> None:
    """A ``MsgBlock`` whose block does not decode fails the driver's decode
    (``DecoderFailure``) in BFStreaming.
    """
    r = Run()
    r.post(frag(1, 1))
    with pytest.raises(DecoderFailure) as info:
        await r.go([b"\x82\x04\x82\x01\x1c"])  # 0x1c: a reserved head
    assert info.value.state is BlockFetchState.BFStreaming


# ---------------------------------------------------------------------------
# ClientState (CS)
# ---------------------------------------------------------------------------


def test_fetch_request_semigroup() -> None:
    """``FetchRequest afs <> FetchRequest bfs``: ``AF.join (last afs) (head bfs)``
    when they touch, else ``afs ++ bfs`` (CS:348-354).
    """
    touching = FetchRequest((frag(1, 2),)) + FetchRequest((frag(3, 4), frag(6, 6)))
    assert [list(f.to_oldest_first()) for f in touching.fragments] == [CHAIN[0:4], CHAIN[5:6]]
    apart = FetchRequest((frag(1, 2),)) + FetchRequest((frag(4, 4),))
    assert [list(f.to_oldest_first()) for f in apart.fragments] == [CHAIN[0:2], CHAIN[3:4]]
    empty = FetchRequest(()) + FetchRequest((frag(1, 1),))
    assert [list(f.to_oldest_first()) for f in empty.fragments] == [CHAIN[0:1]]


def test_add_headers_in_flight_counts_the_merged_requests() -> None:
    """``peerFetchReqsInFlight + numFetchReqs merged - maybe 0 numFetchReqs old``;
    bytes and blocks from the *added* request only (CS:252-292).
    """
    size = lambda h: h.size  # noqa: E731
    empty = INITIAL_PEER_FETCH_IN_FLIGHT
    old = FetchRequest((frag(1, 2),))
    i1 = add_headers_in_flight(size, None, old, old, empty)
    assert (i1.reqs_in_flight, i1.bytes_in_flight) == (1, 200)
    added = FetchRequest((frag(3, 3),))
    i2 = add_headers_in_flight(size, old, added, old + added, i1)
    assert i2.reqs_in_flight == 1  # merged into one range: still one request
    assert i2.bytes_in_flight == 300
    assert i2.blocks_in_flight == frozenset({pt(1), pt(2), pt(3)})
    assert i2.max_slot_no.slot == 30  # type: ignore[union-attr]


def _inflight(nbytes: int, reqs: int) -> PeerFetchInFlight:
    return PeerFetchInFlight(reqs, nbytes, frozenset({pt(1)}), NO_MAX_SLOT_NO)


@pytest.mark.parametrize(
    ("nbytes", "reqs", "want"),
    [
        (393215, 1, PeerFetchStatusReady(frozenset(), IsIdle.IS_NOT_IDLE)),
        (393216, 1, PEER_FETCH_STATUS_BUSY),  # >= high: busy (CS:723-726)
        (0, 0, PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)),
    ],
)
def test_busy_if_over_high_watermark(nbytes: int, reqs: int, want: Any) -> None:
    got = busy_if_over_high_watermark(LIMITS, _inflight(nbytes, reqs))
    if isinstance(want, PeerFetchStatusReady):
        want = PeerFetchStatusReady(frozenset({pt(1)}), want.is_idle)
    assert got == want


@pytest.mark.parametrize(
    ("nbytes", "reqs", "busy"),
    [(196608, 1, False), (196609, 1, True), (0, 0, False)],  # <= low: ready (CS:735-743)
)
def test_ready_if_under_low_watermark(nbytes: int, reqs: int, busy: bool) -> None:
    got = ready_if_under_low_watermark(LIMITS, _inflight(nbytes, reqs))
    if busy:
        assert got == PEER_FETCH_STATUS_BUSY
    else:
        idle = IsIdle.IS_IDLE if reqs == 0 else IsIdle.IS_NOT_IDLE
        assert got == PeerFetchStatusReady(frozenset({pt(1)}), idle)


async def test_watermark_hysteresis_through_a_run() -> None:
    """Busy once the added bytes reach the high mark (``addNewFetchRequest``,
    ``busyIfOverHighWatermark``); busy while above the low mark as blocks arrive
    (``completeBlockDownload``, ``readyIfUnderLowWatermark``); ready, then idle
    after ``MsgBatchDone`` (``completeFetchBatch``, CS:619-655).
    """
    chain = [H(i, size=150_000) for i in range(1, 4)]
    r = Run()
    BY_N.update({h.n: h for h in chain})
    try:
        r.post(AnchoredFragment.from_oldest_first(AnchorGenesis(), chain))
        status, inflight = r.state()
        assert status == PEER_FETCH_STATUS_BUSY and inflight.bytes_in_flight == 450_000
        await r.go([enc_block(B(h, h.n)) for h in chain])
    finally:
        BY_N.update({h.n: h for h in CHAIN})
    statuses = [
        (type(e).__name__, e.inflight.bytes_in_flight, e.status)
        for e in r.events
        if isinstance(e, (StartedFetchBatch, CompletedBlockFetch))
        or type(e).__name__ == "CompletedFetchBatch"
    ]
    assert statuses[0] == ("StartedFetchBatch", 450_000, PEER_FETCH_STATUS_BUSY)
    assert statuses[1] == ("CompletedBlockFetch", 300_000, PEER_FETCH_STATUS_BUSY)
    assert statuses[2][2] == PeerFetchStatusReady(
        frozenset({block_point(chain[2])}), IsIdle.IS_NOT_IDLE
    )
    assert statuses[-1][2] == PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)


# ---------------------------------------------------------------------------
# The consensus half: blockMatchesHeader and estimateBlockSize on the goldens
# ---------------------------------------------------------------------------


@pytest.fixture
def cardano_decoders(monkeypatch: pytest.MonkeyPatch) -> None:
    """The strict header and block decoders of the Shelley-based eras, in a private
    registry (the node's registration is m7.1.12 / m7.3.9's); transaction parts raw.
    """
    from vibe.cardano.ledger.eras.block import decode_block
    from vibe.cardano.ledger.eras.shelley.block_body import RAW_TX_PARTS
    from vibe.cardano.protocol.praos.header import decode_header
    from vibe.cardano.protocol.tpraos.header import decode_bheader
    from vibe.cardano.serialization import cardano_block as cb

    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))
    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    for era in ("SHELLEY", "ALLEGRA", "MARY", "ALONZO"):
        cb.register_header_decoder(CardanoEra[era], lambda d, _c: decode_bheader(d))
    for era in ("BABBAGE", "CONWAY"):
        cb.register_header_decoder(CardanoEra[era], lambda d, _c: decode_header(d))
    for era in SHELLEY_BASED:
        cb.register_block_decoder(
            block_tag_of_era(CardanoEra[era.upper()]),
            lambda d, _e=era: decode_block(d, _e, RAW_TX_PARTS),
        )


def _golden(kind: str, era: str) -> Any:
    data = (GOLDEN / f"{kind}_{era}").read_bytes()
    reader = read_cardano_header if kind == "Header" else read_cardano_block
    return decode_full(0, kind, reader, data)


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_golden_pair_matches(era: str, cardano_decoders: None) -> None:
    """``Header_<Era>`` / ``Block_<Era>`` (the same example block): True through the
    HFC ``blockMatchesHeader`` (HardFork/Combinator/Block.hs:62-71) and the
    Shelley body-hash check (Shelley/Ledger/Block.hs:218-223); the points agree.
    """
    hdr, blk = _golden("Header", era), _golden("Block", era)
    assert block_point(hdr) == block_point(blk)
    assert block_matches_header(hdr, blk) is True


@pytest.mark.parametrize("a", SHELLEY_BASED)
def test_cross_era_pairs_do_not_match(a: str, cardano_decoders: None) -> None:
    """``Match.matchNS`` of two eras is ``Left``: ``False`` (Block.hs:66-71)."""
    hdr = _golden("Header", a)
    for b in SHELLEY_BASED:
        if b != a:
            assert block_matches_header(hdr, _golden("Block", b)) is False


def test_header_with_another_body_does_not_match(cardano_decoders: None) -> None:
    """Conway's header over a body of another hash (Babbage's golden, same body
    layout): the body hash differs, so ``False``; only the hash is compared.
    """
    from dataclasses import replace

    hdr, conway = _golden("Header", "Conway"), _golden("Block", "Conway")
    babbage = _golden("Block", "Babbage")
    raw = replace(
        conway.block.shelley_block_raw,
        block_body=babbage.block.shelley_block_raw.block_body,
    )
    swapped = ci.HardForkBlock(conway.era_index, replace(conway.block, shelley_block_raw=raw))
    assert block_matches_header(hdr, swapped) is False
    assert ci.block_matches_header(_hwt(hdr), swapped) is None
    assert ci.block_matches_header(_hwt(hdr), conway) is conway


def _hwt(hdr: Any) -> Any:
    @dataclass
    class HWT:
        hwt_header: Any

    return HWT(hdr)


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_estimate_block_size(era: str, cardano_decoders: None) -> None:
    """``estimateBlockSizeShelley = 7 + 1 + pHeaderSize + pHeaderBlockSize``
    (Shelley/Node/Serialisation.hs:129-145), plus 2 for the HFC wrapper
    (Serialisation/Common.hs:313-319). The Haskell values of every golden and
    fixture pair are in the conformance vectors.
    """
    hdr = _golden("Header", era)
    raw = hdr.header.shelley_header_raw
    want = 7 + 1 + raw.memo.original_bytes_size() + raw.body.body_size + 2
    assert ci.estimate_block_size(hdr) == want
    assert ci.block_fetch_size(_hwt(hdr)) == want


#: The Byron goldens' block and header bytes come from ``exampleBlock`` and
#: ``exampleEBB`` (ouroboros-consensus-cardano
#: ``src/unstable-byron-testlib/Test/Consensus/Byron/Examples.hs:154-183``),
#: forged for ``kEpochSlots dummyK`` = 100 slots per epoch.
BYRON_GOLDEN_EPOCH_SLOTS = 100
BYRON_VECTORS = ROOT / "tests/conformance/vectors/network/blockfetch-client/golden.jsonl"


@pytest.fixture
def byron_decoders(cardano_decoders: None) -> None:
    """:func:`cardano_decoders` plus Byron's (``register_byron_codecs``, m7.2.13a)."""
    from vibe.cardano.consensus.byron import serialisation as bs

    bs.register_byron_codecs(bs.ByronCodecConfig(BYRON_GOLDEN_EPOCH_SLOTS))


def _haskell_byron(name: str) -> dict[str, Any]:
    import json

    for line in BYRON_VECTORS.read_text().splitlines():
        v = json.loads(line)
        if v["case"]["name"] == f"golden/Byron_{name}":
            return v["haskell"]  # type: ignore[no-any-return]
    raise AssertionError(name)


@pytest.mark.parametrize("kind", ["regular", "EBB"])
def test_byron_golden_pair(kind: str, byron_decoders: None) -> None:
    """The receive path takes a Byron block (M7.7.9c): ``read_cardano_block``
    builds ``HardForkBlock`` over the ``ByronBlock``, whose point is the
    header's and Haskell's (the blockfetch-client-traces exporter's
    ``blockPoint``); Byron's ``blockMatchesHeader`` holds; ``estimateBlockSize``
    is the header's ``byronHeaderBlockSizeHint`` with no wrapper bytes
    (Cardano/Node.hs:250-251), Haskell's 869 and 94, which is also the hint of
    ``getHeader`` of the block (``exampleHeader = getHeader exampleBlock``,
    Examples.hs:185-189: the block's length plus 7 + 2).
    """
    from vibe.cardano.consensus.byron import serialisation as bs

    hdr, blk = _golden("Header", f"Byron_{kind}"), _golden("Block", f"Byron_{kind}")
    want = _haskell_byron(kind)
    assert (hdr.era_index, blk.era_index) == (0, 0)
    assert isinstance(blk, ci.HardForkBlock) and isinstance(blk.block, bs.ByronBlock)
    assert blk.block.is_ebb == (kind == "EBB")
    assert [block_point(hdr).slot, block_point(hdr).hash.hex()] == want["header_point"]["value"]
    assert block_point(blk) == block_point(hdr)
    assert block_matches_header(hdr, blk) is True
    assert ci.block_matches_header(_hwt(hdr), blk) is blk
    size = want["size"]["value"]
    assert ci.estimate_block_size(hdr) == size
    assert ci.block_fetch_size(_hwt(hdr)) == size
    assert ci.estimate_block_size(blk.get_header()) == size
    assert size == len(blk.block.annotation) + 7 + 2


def test_byron_header_fields_are_haskells_examples(byron_decoders: None) -> None:
    """``exampleBlock`` is forged at ``SlotNo 1``, ``BlockNo 1`` on top of
    ``exampleEBB``; ``exampleEBB`` at ``SlotNo 0``, ``BlockNo 0`` on
    ``GenesisHash`` (Examples.hs:154-177, 227-234). The regular block's hash
    is the ``HeaderHash_Byron`` golden (``exampleHeaderHash = blockHash
    exampleBlock``, Examples.hs:259-260). ``headerIsEBB`` is the EBB's epoch 0.
    """
    from vibe.cardano.network.block import GENESIS_HASH, BlockHash

    disk = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
    regular, ebb = _golden("Block", "Byron_regular"), _golden("Block", "Byron_EBB")
    golden_hash = (disk / "HeaderHash_Byron").read_bytes()
    assert golden_hash[:2] == b"\x58\x20"  # a 32-byte CBOR byte string
    r, e = regular.get_header_fields(), ebb.get_header_fields()
    assert (r.slot, r.block_no, r.hash) == (1, 1, golden_hash[2:])
    assert (e.slot, e.block_no) == (0, 0)
    assert regular.get_header().header_prev_hash() == BlockHash(e.hash)
    assert ebb.get_header().header_prev_hash() == GENESIS_HASH
    assert ebb.get_header().header_is_ebb() == 0
    assert regular.get_header().header_is_ebb() is None


def test_byron_cross_pairs_and_block_shapes(byron_decoders: None) -> None:
    """An EBB header over the regular block (and the reverse) does not match
    (``abobMatchesBody`` of a mixed pair is ``False``); a Byron header over a
    Shelley block is ``False`` by the era mismatch first (``matchNS``).
    ``hard_fork_block`` wraps only a ``ByronBlock`` for era 0.
    """
    regular, ebb = _golden("Block", "Byron_regular"), _golden("Block", "Byron_EBB")
    assert block_matches_header(_golden("Header", "Byron_EBB"), regular) is False
    assert block_matches_header(_golden("Header", "Byron_regular"), ebb) is False
    assert (
        block_matches_header(_golden("Header", "Byron_regular"), _golden("Block", "Shelley"))
        is False
    )
    assert block_matches_header(_golden("Header", "Shelley"), regular) is False
    assert ci.hard_fork_block(0, regular.block, regular.envelope) == regular
    with pytest.raises(TypeError, match="ByronBlock"):
        ci.hard_fork_block(0, object())
