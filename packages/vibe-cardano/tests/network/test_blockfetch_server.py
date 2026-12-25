"""The block-fetch server's mapping of ChainDB iterators to messages (m7.7.7c, NET-10).

Every expectation is consensus's ``blockFetchServer'`` (ouroboros-consensus
88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/Server.hs:87-146``,
cited as ``Server.hs``) under network's ``blockFetchServerPeer``
(ouroboros-network f4bf3dd0,
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Server.hs:52-89``):

* ``receiveReq'`` (Server.hs:104-112): both bounds real points, else
  ``throwIO NoGenesisBlock``;
* ``receiveReq`` (Server.hs:114-130): ``stream (StreamFromInclusive start)
  (StreamToInclusive end)``; ``Left`` is ``MsgNoBlocks`` and back to idle,
  ``Right`` is ``MsgStartBatch`` and the blocks;
* ``sendBlocks`` (Server.hs:132-146): ``TraceBlockFetchServerSendBlock`` and
  ``MsgBlock (withoutPoint b)`` per result; on exhaustion ``iteratorClose``
  and ``MsgBatchDone``; ``IteratorBlockGCed`` closes and throws ``BlockGCed``;
* ``MsgClientDone`` ends the server (NServer.hs:57-60); an
  ``InvalidIteratorRange`` from ``stream`` propagates.

The replay of Haskell's own server bytes is
tests/conformance/network/test_blockfetch_server_vectors.py.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ORIGIN, Point, encode_point
from vibe.cardano.network.blockfetch.server_codec import codec_block_fetch_serialised
from vibe.cardano.network.blockfetch_protocol import (
    BlockFetchProtocol,
    BlockFetchState,
    byte_limits_block_fetch,
    time_limits_block_fetch,
)
from vibe.cardano.network.blockfetch_server import (
    BlockGCed,
    NoGenesisBlock,
    TraceBlockFetchServerSendBlock,
    block_fetch_server,
    block_fetch_server_for_chain_db,
    run_block_fetch_server,
    serialised_block_with_point,
)
from vibe.cardano.storage.chain_db.api import InvalidIteratorRange, WithPoint
from vibe.cardano.storage.chain_db.iterator import (
    ForkTooOld,
    IteratorBlockGCed,
    IteratorExhausted,
    IteratorResult,
    MissingBlock,
)
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    GetApply,
    GetPure,
    StreamFromInclusive,
    StreamToInclusive,
)
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.limits import ExceededSizeLimit
from vibe.core.protocols.runner import ProtocolRunner

P1 = Point(slot=10, hash=bytes([1]) * 32)
P2 = Point(slot=20, hash=bytes([2]) * 32)
B1 = b"\x82\x07\x81\x01"
B2 = b"\x82\x07\x81\x02"


def _rr(a: Any, b: Any) -> bytes:
    return b"\x83\x00" + encode_point(a) + encode_point(b)


def _blk(raw: bytes) -> bytes:
    return b"\x82\x04\xd8\x18" + bytes([0x40 + len(raw)]) + raw


DONE = b"\x81\x01"
START, NO_BLOCKS, BATCH_DONE = b"\x81\x02", b"\x81\x03", b"\x81\x05"


class FakeIterator:
    def __init__(self, results: Sequence[Any]) -> None:
        self.results = list(results)
        self.closed = 0

    async def iterator_next(self) -> Any:
        return self.results.pop(0)

    async def iterator_close(self) -> None:
        self.closed += 1


class FakeStream:
    """``stream`` answering each request in turn; records the bounds."""

    def __init__(self, answers: Sequence[Any]) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[Any, Any]] = []

    async def __call__(self, lo: Any, hi: Any) -> Any:
        self.calls.append((lo, hi))
        a = self.answers.pop(0)
        if isinstance(a, BaseException):
            raise a
        return a


class Channel:
    def __init__(self, inbound: Sequence[bytes]) -> None:
        self.inbound = list(inbound)
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    async def recv(self) -> bytes | None:
        if not self.inbound:
            await asyncio.Event().wait()
        return self.inbound.pop(0)


def _runner(ch: Channel) -> ProtocolRunner[Any]:
    return ProtocolRunner(
        role=PeerRole.Responder,
        protocol=BlockFetchProtocol(),
        codec=codec_block_fetch_serialised(PeerRole.Responder),
        channel=ch,
    )


async def _serve(stream: FakeStream, inbound: Sequence[bytes]) -> tuple[Channel, list[Any]]:
    ch = Channel(inbound)
    traces: list[Any] = []
    await asyncio.wait_for(block_fetch_server(_runner(ch), stream, traces.append), 5)
    return ch, traces


def _wp(raw: bytes, p: Point) -> IteratorResult[WithPoint[bytes]]:
    return IteratorResult(WithPoint(without_point=raw, point=p))


async def test_a_range_streams_its_blocks() -> None:
    it = FakeIterator([_wp(B1, P1), _wp(B2, P2), IteratorExhausted()])
    stream = FakeStream([it])
    ch, traces = await _serve(stream, [_rr(P1, P2), DONE])
    assert ch.sent == [START, _blk(B1), _blk(B2), BATCH_DONE]
    assert traces == [TraceBlockFetchServerSendBlock(P1), TraceBlockFetchServerSendBlock(P2)]
    assert stream.calls == [
        (
            StreamFromInclusive(RealPoint(slot=10, hash=P1.hash)),
            StreamToInclusive(RealPoint(slot=20, hash=P2.hash)),
        )
    ]
    assert it.closed >= 1


@pytest.mark.parametrize(
    "unknown",
    [
        MissingBlock(RealPoint(slot=10, hash=P1.hash)),
        ForkTooOld(StreamFromInclusive(RealPoint(slot=10, hash=P1.hash))),
    ],
    ids=["missing-block", "fork-too-old"],
)
async def test_an_unknown_range_is_no_blocks_and_the_server_goes_on(unknown: Any) -> None:
    it = FakeIterator([_wp(B1, P1), IteratorExhausted()])
    ch, _ = await _serve(FakeStream([unknown, it]), [_rr(P1, P1), _rr(P1, P1), DONE])
    assert ch.sent == [NO_BLOCKS, START, _blk(B1), BATCH_DONE]


@pytest.mark.parametrize(("lo", "hi"), [(ORIGIN, P1), (P1, ORIGIN), (ORIGIN, ORIGIN)])
async def test_a_genesis_bound_throws_no_genesis_block(lo: Any, hi: Any) -> None:
    stream = FakeStream([])
    ch = Channel([_rr(lo, hi)])
    with pytest.raises(NoGenesisBlock):
        await asyncio.wait_for(block_fetch_server(_runner(ch), stream), 5)
    assert ch.sent == [] and stream.calls == []


async def test_a_collected_block_closes_the_iterator_and_throws() -> None:
    gone = RealPoint(slot=20, hash=P2.hash)
    it = FakeIterator([_wp(B1, P1), IteratorBlockGCed(gone)])
    ch = Channel([_rr(P1, P2)])
    with pytest.raises(BlockGCed) as ei:
        await asyncio.wait_for(block_fetch_server(_runner(ch), FakeStream([it])), 5)
    assert ei.value.point == gone
    assert ch.sent == [START, _blk(B1)]
    assert it.closed >= 1


async def test_invalid_iterator_range_propagates() -> None:
    lo = StreamFromInclusive(RealPoint(slot=20, hash=P2.hash))
    hi = StreamToInclusive(RealPoint(slot=10, hash=P1.hash))
    ch = Channel([_rr(P2, P1)])
    with pytest.raises(InvalidIteratorRange):
        await asyncio.wait_for(
            block_fetch_server(_runner(ch), FakeStream([InvalidIteratorRange(lo, hi)])), 5
        )
    assert ch.sent == []


async def test_client_done_returns_without_sending() -> None:
    ch, traces = await _serve(FakeStream([]), [DONE])
    assert ch.sent == [] and traces == []


async def test_the_iterator_is_closed_when_a_send_fails() -> None:
    """``withRegistry`` releases the iterator however the server ends (NodeToNode.hs:927)."""

    class Broken(Channel):
        async def send(self, data: bytes) -> None:
            if data != START:
                raise ConnectionResetError
            await super().send(data)

    it = FakeIterator([_wp(B1, P1), IteratorExhausted()])
    ch = Broken([_rr(P1, P1)])
    with pytest.raises(ConnectionResetError):
        await asyncio.wait_for(block_fetch_server(_runner(ch), FakeStream([it])), 5)
    assert it.closed == 1


async def test_server_needs_the_responder_role() -> None:
    runner: ProtocolRunner[Any] = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=BlockFetchProtocol(),
        codec=codec_block_fetch_serialised(PeerRole.Initiator),
        channel=Channel([]),
    )
    with pytest.raises(ProtocolError):
        await block_fetch_server(runner, FakeStream([]))


class FakeChainDb:
    def __init__(self, answers: Sequence[Any]) -> None:
        self.answers = list(answers)
        self.calls: list[Any] = []

    async def stream(self, registry: Any, component: Any, lo: Any, hi: Any) -> Any:
        self.calls.append((registry, component, lo, hi))
        return self.answers.pop(0)


async def test_chain_db_server_streams_serialised_blocks_with_points() -> None:
    db = FakeChainDb([MissingBlock(RealPoint(slot=10, hash=P1.hash))])
    ch = Channel([_rr(P1, P1), DONE])
    reg = object()
    await asyncio.wait_for(block_fetch_server_for_chain_db(_runner(ch), db, reg), 5)  # type: ignore[arg-type]
    ((registry, component, _lo, _hi),) = db.calls
    assert registry is reg
    assert isinstance(component, GetApply)
    assert ch.sent == [NO_BLOCKS]


async def test_run_block_fetch_server_applies_the_byte_limit() -> None:
    """``byteLimitsBlockFetch``: 65535 bytes in ``BFIdle`` (Codec.hs:34-45)."""
    assert byte_limits_block_fetch().size_limit_for_state(BlockFetchState.BFIdle) == 65535
    assert time_limits_block_fetch().time_limit_for_state(BlockFetchState.BFIdle) is None
    # [0, [1, <70000-byte hash>], ...]: every head is valid, the item too large.
    big = b"\x83\x00\x82\x01\x5a" + (70000).to_bytes(4, "big") + bytes(70000)
    ch = Channel([big[i : i + 8192] for i in range(0, len(big), 8192)])
    with pytest.raises(ExceededSizeLimit):
        await asyncio.wait_for(run_block_fetch_server(FakeChainDb([]), ch), 5)  # type: ignore[arg-type]


def test_serialised_block_with_point_is_a_composed_component() -> None:
    """``WithPoint <$> (Serialised <$> GetRawBlock) <*> getPoint`` (ChainDB/API.hs:768-771)."""
    leaves: list[Any] = []

    def walk(c: Any) -> None:
        if isinstance(c, GetApply):
            walk(c.fn)
            walk(c.arg)
        elif isinstance(c, BlockComponent):
            leaves.append(c)
        else:
            assert isinstance(c, GetPure)

    walk(serialised_block_with_point())
    assert leaves == [
        BlockComponent.GET_RAW_BLOCK,
        BlockComponent.GET_SLOT,
        BlockComponent.GET_HASH,
    ]
