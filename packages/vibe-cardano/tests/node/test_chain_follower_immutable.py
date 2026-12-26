"""M7.7.7e: the live (legacy) chain-sync follower streams the ImmutableDB (VNODE-735).

The live node serves chain-sync from ``chainsync_protocol.run_chain_sync_server``
over the legacy ``storage/chain_follower.ChainFollower`` until M7.7.12. Its
fragment holds the last k blocks only; older blocks are in the ImmutableDB.
These tests pin Haskell's follower on that path (ouroboros-consensus 88ae3dbc,
``Storage/ChainDB/Impl/Follower.hs``, cited as ``Follower.hs``):

* a new follower is ``FollowerInit`` (:108), whose first instruction is
  ``RollBack GenesisPoint`` (:245-246, :286-289);
* after ``followerForward`` finds ``pt`` the follower is ``RollBackTo pt``
  (:471, :489-504, :521), so the next instruction is ``RollBack pt``;
* a follower whose point is not on the in-memory chain streams the
  ImmutableDB from the point's successor (``FollowerInImmutableDB``,
  :260-289, :358-367), reopens the iterator when the ImmutableDB has grown
  (:406-415) and switches to the in-memory chain at the ImmutableDB tip
  (:385-396);
* ``switchFork`` leaves ``FollowerInImmutableDB`` and ``FollowerInit`` alone
  (:550-560): the ImmutableDB never rolls back.

The block-fetch side: ``ChainDB.get_blocks`` serves a range that lies partly
or wholly in the ImmutableDB, as ``ChainDB.stream`` does
(``Storage/ChainDB/Impl/Iterator.hs:254-450``).

The client is the Haskell client model of ``test_chain_follower_net_m1``: a
roll-forward whose header does not extend the client's head is
``UnexpectedPrevHash``/``UnexpectedBlockNo`` (``HeaderValidation.hs:368-390``)
and a rollback to a point the client does not have is
``RolledBackPastIntersection`` (``MiniProtocol/ChainSync/Client.hs:1549-1582``).
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network import blockfetch_protocol as bfp
from vibe.cardano.network.anchored_fragment import AnchoredFragment, anchor_from_point
from vibe.cardano.network.block import ORIGIN, Origin, Point
from vibe.cardano.network.chainsync_protocol import (
    CsMsgAwaitReply,
    CsMsgFindIntersect,
    CsMsgIntersectFound,
    CsMsgIntersectNotFound,
    CsMsgRollBackward,
    CsMsgRollForward,
)
from vibe.cardano.storage.chain_follower import ChainFollower
from vibe.cardano.storage.chaindb import ChainDB, RangeBlockGone

from .test_chain_follower_net_m1 import Chain, Peer, T, _add, _forward_raw, _new_db

#: The devnet's security parameter.
K = 5


@pytest.fixture
def chain(tmp_path: Path):
    db = _new_db(tmp_path, k=K)
    yield Chain(db)
    db.stop_chain_sel_runner()


class ImmPeer(Peer):
    """A :class:`Peer` that can also send ``MsgFindIntersect``."""

    async def find_intersect(self, points: list[Any], timeout: float = 2.0) -> Any:
        self.feed.queue.put_nowait(self.codec.encode(CsMsgFindIntersect(points=points)))
        msg = await self._next(T.StIntersect, timeout)
        assert isinstance(msg, (CsMsgIntersectFound, CsMsgIntersectNotFound)), msg
        return msg

    def anchor_at(self, chain: Chain, name: str) -> None:
        """The client's candidate now starts at block ``name``, as after
        ``MsgIntersectFound`` at it (ChainSync/Client.hs ``intersectFound``).
        """
        b = chain.blocks[name]
        self.model.frag = AnchoredFragment(anchor_from_point(chain.point(name), b.block_no))


async def _linear(chain: Chain, first: int, last: int) -> None:
    for i in range(first, last + 1):
        await _add(chain, str(i), str(i - 1) if i > 1 else None)


def _imm_tip_name(chain: Chain) -> str | None:
    tip = chain.db.immutable_db.get_tip()
    return None if isinstance(tip, Origin) else chain.names[tip.hash]


def _fragment_names(chain: Chain) -> list[str]:
    fragment, _ = chain.db.fragment_tvar.value
    return [chain.names[e.block_hash] for e in fragment]


async def _drain(peer: Peer) -> list[Any]:
    """Request until ``MsgAwaitReply``; the replies before it."""
    out: list[Any] = []
    while True:
        msg = await peer.request_next()
        if isinstance(msg, CsMsgAwaitReply):
            return out
        out.append(msg)


def _forward_names(chain: Chain, replies: list[Any]) -> list[str]:
    names = []
    for r in replies:
        assert isinstance(r, CsMsgRollForward), r
        names.append(chain.names[hashlib.blake2b(_forward_raw(r), digest_size=32).digest()])
    return names


# ---------------------------------------------------------------------------
# 1, 3: a fresh follower, and FindIntersect at Origin
# ---------------------------------------------------------------------------


async def test_a_fresh_follower_streams_the_whole_chain_from_genesis(chain: Chain) -> None:
    """``FollowerInit`` (Follower.hs:108, :245-246): the first instruction is
    ``RollBack GenesisPoint``; the iterator then streams the ImmutableDB after
    genesis (:279-289, :358-367) and, at its tip, the in-memory chain
    (:385-396). The client sees every block from 1 to the tip, in order, each
    header on the previous one, no gap and no duplicate.
    """
    await _linear(chain, 1, 12)
    assert _imm_tip_name(chain) == "7" and _fragment_names(chain) == ["8", "9", "10", "11", "12"]
    peer = ImmPeer(chain.db.new_follower())
    try:
        first = await peer.request_next()
        assert isinstance(first, CsMsgRollBackward) and first.point == ORIGIN
        rest = await _drain(peer)
        assert _forward_names(chain, rest) == [str(i) for i in range(1, 13)]
        assert peer.model.frag.head_point() == chain.point("12")
    finally:
        await peer.close()


async def test_find_intersect_at_origin_streams_from_genesis(chain: Chain) -> None:
    """``followerForward [GenesisPoint]`` (Follower.hs:505-509): Genesis is
    always "in" the ImmutableDB, so the follower is ``FollowerInit`` again:
    ``MsgIntersectFound Origin``, ``RollBack Origin``, then blocks 1 to 12. The
    follower had first been moved to block 10, in the fragment.
    """
    await _linear(chain, 1, 12)
    peer = ImmPeer(chain.db.new_follower())
    try:
        found = await peer.find_intersect([chain.point("10")])
        assert isinstance(found, CsMsgIntersectFound) and found.point == chain.point("10")
        found = await peer.find_intersect([ORIGIN])
        assert isinstance(found, CsMsgIntersectFound) and found.point == ORIGIN
        assert found.tip.point == chain.point("12")
        first = await peer.request_next()
        assert isinstance(first, CsMsgRollBackward) and first.point == ORIGIN
        assert _forward_names(chain, await _drain(peer)) == [str(i) for i in range(1, 13)]
    finally:
        await peer.close()


# ---------------------------------------------------------------------------
# 2: FindIntersect at a point only in the ImmutableDB
# ---------------------------------------------------------------------------


async def test_find_intersect_at_a_point_only_in_the_immutable_db(chain: Chain) -> None:
    """``checkIfPointOnChain`` (Follower.hs:460-525): a point not on the
    in-memory chain is looked up in the ImmutableDB (``streamAfterPoint``) and
    the follower becomes ``FollowerInImmutableDB (RollBackTo pt)``:
    ``MsgIntersectFound 3``, ``RollBack 3``, then 4 to 12.
    """
    await _linear(chain, 1, 12)
    assert "3" not in _fragment_names(chain)
    peer = ImmPeer(chain.db.new_follower())
    try:
        found = await peer.find_intersect([Point(slot=99, hash=b"\x63" * 32), chain.point("3")])
        assert isinstance(found, CsMsgIntersectFound) and found.point == chain.point("3")
        peer.anchor_at(chain, "3")
        first = await peer.request_next()
        assert isinstance(first, CsMsgRollBackward) and first.point == chain.point("3")
        assert _forward_names(chain, await _drain(peer)) == [str(i) for i in range(4, 13)]
    finally:
        await peer.close()


async def test_find_intersect_in_the_fragment_rolls_back_first(chain: Chain) -> None:
    """Follower.hs:468-472: a point within the fragment's bounds is
    ``FollowerInMem (RollBackTo pt)``: ``RollBack 10``, then 11, 12.
    """
    await _linear(chain, 1, 12)
    peer = ImmPeer(chain.db.new_follower())
    try:
        found = await peer.find_intersect([chain.point("10")])
        assert isinstance(found, CsMsgIntersectFound) and found.point == chain.point("10")
        peer.anchor_at(chain, "10")
        first = await peer.request_next()
        assert isinstance(first, CsMsgRollBackward) and first.point == chain.point("10")
        assert _forward_names(chain, await _drain(peer)) == ["11", "12"]
    finally:
        await peer.close()


async def test_a_wrong_slot_or_unknown_immutable_point_is_not_found(chain: Chain) -> None:
    """``streamAfterPoint`` returns ``Left`` for a point the ImmutableDB does
    not have (Follower.hs:523-525, ImmutableDB/API.hs:549-576): a known hash at
    another slot, and an unknown hash, are not on our chain.
    """
    await _linear(chain, 1, 12)
    peer = ImmPeer(chain.db.new_follower())
    try:
        b3 = chain.blocks["3"]
        found = await peer.find_intersect([Point(slot=b3.slot + 100, hash=b3.hash)])
        assert isinstance(found, CsMsgIntersectNotFound)
        found = await peer.find_intersect([Point(slot=2, hash=b"\x07" * 32)])
        assert isinstance(found, CsMsgIntersectNotFound)
    finally:
        await peer.close()


# ---------------------------------------------------------------------------
# 4: the ImmutableDB grows while the follower streams it
# ---------------------------------------------------------------------------


async def test_the_immutable_db_grows_while_the_follower_streams(chain: Chain) -> None:
    """Follower.hs:368-415: an exhausted iterator whose last point is below the
    ImmutableDB's new tip is reopened after that point
    (``FollowerNewImmIterator``); the follower sees every block exactly once.
    """
    await _linear(chain, 1, 12)
    peer = ImmPeer(chain.db.new_follower())
    try:
        replies = [await peer.request_next() for _ in range(4)]  # RollBack Origin, 1, 2, 3
        await _linear(chain, 13, 22)
        assert _imm_tip_name(chain) == "17"
        replies += await _drain(peer)
        assert isinstance(replies[0], CsMsgRollBackward) and replies[0].point == ORIGIN
        assert _forward_names(chain, replies[1:]) == [str(i) for i in range(1, 23)]
    finally:
        await peer.close()


# ---------------------------------------------------------------------------
# 5: a fork switch while the follower is in the ImmutableDB
# ---------------------------------------------------------------------------


async def test_a_fork_switch_leaves_a_follower_in_the_immutable_db_alone(chain: Chain) -> None:
    """``switchFork`` (Follower.hs:550-560): ``FollowerInImmutableDB`` is not
    touched. The follower has served up to 3 (in the ImmutableDB); the switch
    from ...-10-11-12 to ...-10-11'-12'-13' orphans {11, 12}. The follower
    streams 4..7 from the ImmutableDB, then 8, 9, 10, 11', 12', 13' from the
    fragment, with no rollback.
    """
    await _linear(chain, 1, 12)
    peer = ImmPeer(chain.db.new_follower())
    try:
        for _ in range(4):
            await peer.request_next()
        chain.make("11'", "10")
        chain.make("12'", "11'")
        await _add(chain, "13'", "12'")
        await _add(chain, "12'", "11'")
        await _add(chain, "11'", "10")
        assert chain.tip_name() == "13'"
        rest = await _drain(peer)
        assert not any(isinstance(r, CsMsgRollBackward) for r in rest)
        assert _forward_names(chain, rest) == [
            "4",
            "5",
            "6",
            "7",
            "8",
            "9",
            "10",
            "11'",
            "12'",
            "13'",
        ]
    finally:
        await peer.close()


@pytest.mark.parametrize("state", ["init", "immutable"])
def test_switch_fork_leaves_init_and_immutable_db_followers_alone(state: str) -> None:
    """``switchFork`` (Follower.hs:550-560): only ``FollowerInMem`` moves;
    ``followerState -> followerState`` for the others, whatever their point.
    """
    point = Point(slot=3, hash=b"\x03" * 32)
    f = ChainFollower(0, object())  # type: ignore[arg-type]
    f._state = state
    f.client_point = point
    f.notify_fork_switch({point.hash}, Point(slot=1, hash=b"\x01" * 32))
    assert (f._state, f.client_point, f._pending_rollback) == (state, point, None)


# ---------------------------------------------------------------------------
# 6: a follower in memory whose point falls off the fragment
# ---------------------------------------------------------------------------


async def test_a_point_that_leaves_the_fragment_continues_from_the_immutable_db(
    chain: Chain,
) -> None:
    """Follower.hs:249-265, :277-285: ``FollowerInMem`` whose point is no
    longer on the fragment switches to the ImmutableDB at that point
    (``FollowerNoLongerInMem``) and continues: the follower at 3 is sent 4 to
    12, no rollback. (Before M7.7.7e it was rolled back to the fragment's first
    block, a point its client did not have.)
    """
    await _linear(chain, 1, 6)
    peer = ImmPeer(chain.db.new_follower())
    try:
        replies = [await peer.request_next() for _ in range(4)]  # RollBack Origin, 1, 2, 3
        assert _forward_names(chain, replies[1:]) == ["1", "2", "3"]
        await _linear(chain, 7, 12)
        assert "3" not in _fragment_names(chain) and _imm_tip_name(chain) == "7"
        rest = await _drain(peer)
        assert _forward_names(chain, rest) == [str(i) for i in range(4, 13)]
    finally:
        await peer.close()


async def test_a_point_below_the_fragment_not_yet_copied_continues(
    chain: Chain, monkeypatch
) -> None:
    """``cdbChain`` keeps a block until it is copied to the ImmutableDB
    (Background.hs:171-205; Follower.hs:462-465 reads ``cdbChain``, not the
    last k), so a point the legacy k-block fragment has dropped before the copy
    is still on the in-memory chain: the follower continues from it.
    """
    await _linear(chain, 1, 6)
    peer = ImmPeer(chain.db.new_follower())
    try:
        for _ in range(4):  # RollBack Origin, 1, 2, 3
            await peer.request_next()
        with monkeypatch.context() as m:

            async def _no_copy(self: ChainDB) -> None:
                return None

            m.setattr(ChainDB, "_maybe_advance_immutable", _no_copy)
            await _linear(chain, 7, 10)
            assert _imm_tip_name(chain) == "1"
            assert "3" not in _fragment_names(chain)
            rest = await _drain(peer)
        assert _forward_names(chain, rest) == [str(i) for i in range(4, 11)]
    finally:
        await peer.close()


async def test_a_follower_at_the_head_waits_then_follows(chain: Chain) -> None:
    """At the head the follower blocks (``blockUntilJust``, Follower.hs:157,
    :433) and the next block is its one reply in ``StMustReply``.
    """
    await _linear(chain, 1, 12)
    peer = ImmPeer(chain.db.new_follower())
    try:
        await peer.request_next()
        await _drain(peer)
        await _add(chain, "13", "12")
        r = await peer.await_reply()
        assert _forward_names(chain, [r]) == ["13"]
    finally:
        await peer.close()


# ---------------------------------------------------------------------------
# 7: block-fetch of a range below the fragment
# ---------------------------------------------------------------------------


def _raws(chain: Chain, names: list[str]) -> list[bytes]:
    return [chain.blocks[n].raw for n in names]


async def test_block_fetch_serves_ranges_in_the_immutable_db(chain: Chain) -> None:
    """``ChainDB.stream`` (Iterator.hs:254-450) serves a range whose start is
    in the ImmutableDB and whose end is in the VolatileDB (``streamFromBoth``)
    or the ImmutableDB (``streamFromImmutableDB``), with every block.
    """
    await _linear(chain, 1, 12)
    db = chain.db
    assert await db.get_blocks(chain.point("2"), chain.point("10")) == _raws(
        chain, [str(i) for i in range(2, 11)]
    )
    assert await db.get_blocks(chain.point("2"), chain.point("5")) == _raws(
        chain, ["2", "3", "4", "5"]
    )
    assert await db.get_blocks(chain.point("7"), chain.point("7")) == _raws(chain, ["7"])
    assert await db.get_blocks(chain.point("1"), chain.point("12")) == _raws(
        chain, [str(i) for i in range(1, 13)]
    )
    assert await db.get_blocks(chain.point("9"), chain.point("11")) == _raws(
        chain, ["9", "10", "11"]
    )


async def test_block_fetch_unknown_ranges_are_no_blocks(chain: Chain) -> None:
    """``UnknownRange`` (``MissingBlock``, ``ForkTooOld``) is ``MsgNoBlocks``
    (BlockFetch/Server.hs): a start the ImmutableDB does not have, a start not
    on the path to the end, and an end at a wrong slot.
    """
    await _linear(chain, 1, 12)
    db = chain.db
    b3 = chain.blocks["3"]
    ghost = Point(slot=b3.slot, hash=b"\x05" * 32)
    assert await db.get_blocks(ghost, chain.point("5")) is None
    assert await db.get_blocks(ghost, chain.point("10")) is None
    assert await db.get_blocks(chain.point("3"), Point(slot=b3.slot + 50, hash=b3.hash)) is None
    chain.make("11'", "10")
    await _add(chain, "11'", "10")
    assert await db.get_blocks(chain.point("11'"), chain.point("12")) is None


async def test_block_fetch_reads_the_immutable_db_one_block_at_a_time(chain: Chain) -> None:
    """``ChainDB.stream`` checks the range, then reads one block per
    ``iteratorNext`` (Storage/ChainDB/Impl/Iterator.hs:357-377, 518-600): a
    request for the whole ImmutableDB never holds it in memory.
    """
    await _linear(chain, 1, 12)
    db = chain.db
    imm = db.immutable_db
    reads: list[Any] = []
    imm_stream = imm.stream

    class _Counting:
        """The ImmutableDB iterator, counting its ``iteratorNext`` calls."""

        def __init__(self, it: Any) -> None:
            self._it = it

        def next(self) -> Any:
            step = self._it.next()
            reads.append(step)
            return step

        def has_next(self) -> Any:
            return self._it.has_next()

        def close(self) -> None:
            self._it.close()

    def counting(component: Any, start: Any, end: Any) -> Any:
        return _Counting(imm_stream(component, start, end))

    imm.stream = counting  # type: ignore[method-assign]
    stream = await db.stream_blocks(chain.point("1"), chain.point(_imm_tip_name(chain)))
    assert stream is not None
    assert reads == []  # the range was checked, no block read yet
    first = await stream.__anext__()
    assert first == chain.blocks["1"].raw
    assert len(reads) == 1
    rest = [b async for b in stream]
    assert [first, *rest] == _raws(
        chain, [str(i) for i in range(1, int(_imm_tip_name(chain)) + 1)]
    )


async def test_block_fetch_unknown_range_is_found_before_any_read(chain: Chain) -> None:
    """``Left UnknownRange`` comes before ``MsgStartBatch``
    (MiniProtocol/BlockFetch/Server.hs:120-131).
    """
    await _linear(chain, 1, 12)
    b3 = chain.blocks["3"]
    ghost = Point(slot=b3.slot, hash=b"\x05" * 32)
    assert await chain.db.stream_blocks(ghost, chain.point("10")) is None
    assert await chain.db.stream_blocks(ghost, chain.point("4")) is None


class _Feed:
    def __init__(self, *chunks: bytes) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: list[bytes] = []
        for c in chunks:
            self.queue.put_nowait(c)

    async def send(self, data: bytes) -> None:
        self.sent.append(data)

    async def recv(self) -> bytes:
        return await self.queue.get()


class _StreamingProvider(bfp.BlockProvider):
    """Records how many messages the server had sent when each block was asked for."""

    def __init__(self, feed: _Feed, blocks: list[bytes], gone_after: int | None = None) -> None:
        self.feed = feed
        self.blocks = blocks
        self.gone_after = gone_after
        self.sent_when_asked: list[int] = []

    async def get_blocks(self, a, b):  # pragma: no cover - the server streams
        raise AssertionError("the server must stream")

    async def stream_blocks(self, a, b):
        async def gen():
            for i, blk in enumerate(self.blocks):
                self.sent_when_asked.append(len(self.feed.sent))
                if self.gone_after is not None and i == self.gone_after:
                    raise RangeBlockGone(b"\x00" * 32)
                yield blk

        return gen()


def _request(chain: Chain, a: str, b: str) -> bytes:
    codec = bfp.BlockFetchCodec()
    return codec.encode(bfp.BfMsgRequestRange(point_from=chain.point(a), point_to=chain.point(b)))


async def test_block_fetch_server_sends_each_block_before_reading_the_next(chain: Chain) -> None:
    """``sendBlocks`` sends ``MsgBlock`` for each ``iteratorNext`` before the
    next one (MiniProtocol/BlockFetch/Server.hs:133-146).
    """
    await _linear(chain, 1, 4)
    codec = bfp.BlockFetchCodec()
    feed = _Feed(_request(chain, "1", "3"), codec.encode(bfp.BfMsgClientDone()))
    raws = _raws(chain, ["1", "2", "3"])
    provider = _StreamingProvider(feed, raws)
    await asyncio.wait_for(bfp.run_block_fetch_server(feed, provider), 5)
    # StartBatch went out before block 1 was read, block 1 before block 2 ...
    assert provider.sent_when_asked == [1, 2, 3]
    assert len(feed.sent) == 1 + 3 + 1  # StartBatch, 3 x Block, BatchDone


async def test_block_fetch_server_ends_the_connection_on_a_block_gone_mid_batch(
    chain: Chain,
) -> None:
    """``IteratorBlockGCed`` after ``MsgStartBatch``: Haskell's server throws
    ``BlockGCed`` (MiniProtocol/BlockFetch/Server.hs:144-146); no
    ``MsgBatchDone`` and no ``MsgNoBlocks`` follow.
    """
    await _linear(chain, 1, 4)
    feed = _Feed(_request(chain, "1", "3"))
    provider = _StreamingProvider(feed, _raws(chain, ["1", "2", "3"]), gone_after=1)
    with pytest.raises(RangeBlockGone):
        await asyncio.wait_for(bfp.run_block_fetch_server(feed, provider), 5)
    assert len(feed.sent) == 2  # StartBatch, Block 1
