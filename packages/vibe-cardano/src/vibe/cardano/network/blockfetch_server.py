"""The block-fetch server over ChainDB iterators: consensus's ``blockFetchServer'``.

Haskell: ``Ouroboros.Consensus.MiniProtocol.BlockFetch.Server`` (ouroboros-consensus
88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/Server.hs``,
cited as ``Server.hs``), interpreted on the wire as ouroboros-network's
``blockFetchServerPeer`` (ouroboros-network f4bf3dd0,
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Server.hs:52-89``,
cited as ``NServer.hs``), and run by consensus's ``aBlockFetchServer``
(``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs:918-933``):

=================================  ==============================================
Haskell                            here
=================================  ==============================================
``blockFetchServer'``              :func:`block_fetch_server` (Server.hs:87-146)
``blockFetchServer``               :func:`block_fetch_server_for_chain_db` (Server.hs:72-85)
``blockFetchServerPeer``           the ``ProtocolRunner`` steps inside it (NServer.hs:52-89)
``aBlockFetchServer``              :func:`run_block_fetch_server` (NodeToNode.hs:918-933)
``BlockFetchServerException``      :class:`BlockGCed`, :class:`NoGenesisBlock` (Server.hs:42-67)
``TraceBlockFetchServerEvent``     :class:`TraceBlockFetchServerSendBlock` (Server.hs:153-157)
``getSerialisedBlockWithPoint``    :func:`serialised_block_with_point` (ChainDB/API.hs:768-771)
=================================  ==============================================

``MsgRequestRange start end`` with both ends real points opens
``stream (StreamFromInclusive start) (StreamToInclusive end)``. An unknown
range (``MissingBlock``, ``ForkTooOld``) is ``MsgNoBlocks``. An iterator is
``MsgStartBatch``, one ``MsgBlock`` per result, and on exhaustion
``iteratorClose`` and ``MsgBatchDone``. A block garbage-collected while the
batch streams closes the iterator and throws ``BlockGCed``. A bound at
genesis throws ``NoGenesisBlock``. Bounds the ChainDB rejects
(``InvalidIteratorRange``, start after end) propagate. Every exception ends
the mini-protocol and so the connection. ``MsgClientDone`` ends the server.

The node runs :func:`run_block_fetch_server` as the block-fetch responder
of every node-to-node connection, inbound and outbound duplex
(``launch_responder_bundle``, :mod:`vibe.cardano.node.miniprotocol_bundle`,
since M7.6.9d). The legacy ``blockfetch_protocol`` server it replaced was
deleted at the M7.7.12c cutover.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import Point, PointOrOrigin
from vibe.cardano.network.blockfetch.server_codec import codec_block_fetch_serialised
from vibe.cardano.network.blockfetch_protocol import (
    BfMsgBatchDone,
    BfMsgBlock,
    BfMsgClientDone,
    BfMsgNoBlocks,
    BfMsgRequestRange,
    BfMsgStartBatch,
    BlockFetchProtocol,
    BlockFetchState,
    byte_limits_block_fetch,
    time_limits_block_fetch,
)
from vibe.cardano.storage.chain_db.api import ChainDB, WithPoint
from vibe.cardano.storage.chain_db.iterator import (
    ForkTooOld,
    Iterator,
    IteratorBlockGCed,
    IteratorExhausted,
    IteratorResult,
    MissingBlock,
    UnknownRange,
)
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    BlockComponentSpec,
    GetApply,
    GetPure,
    StreamFrom,
    StreamFromInclusive,
    StreamTo,
    StreamToInclusive,
)
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.runner import ProtocolRunner

__all__ = [
    "BlockFetchServerException",
    "BlockGCed",
    "NoGenesisBlock",
    "TraceBlockFetchServerSendBlock",
    "block_fetch_server",
    "block_fetch_server_for_chain_db",
    "run_block_fetch_server",
    "serialised_block_with_point",
]

#: ``ChainDB.stream registry blockComponent`` with the registry and component applied.
type Stream = Callable[[StreamFrom, StreamTo], Awaitable[UnknownRange | Iterator[WithPoint[Any]]]]


class BlockFetchServerException(Exception):
    """Haskell: ``BlockFetchServerException`` (Server.hs:42-67)."""


class BlockGCed(BlockFetchServerException):
    """A block of the batch was garbage-collected while the batch streamed.

    Haskell: ``BlockGCed (RealPoint blk)`` (Server.hs:43-57).
    """

    def __init__(self, point: RealPoint) -> None:
        self.point = point
        super().__init__(f"BlockGCed {point!r}")


class NoGenesisBlock(BlockFetchServerException):
    """A range bound is the genesis point, which names no block.

    Haskell: ``NoGenesisBlock`` (Server.hs:58-63).
    """

    def __init__(self) -> None:
        super().__init__("NoGenesisBlock")


@dataclass(frozen=True, slots=True)
class TraceBlockFetchServerSendBlock:
    """The server is about to send the block at ``point`` (the start of the send).

    Haskell: ``TraceBlockFetchServerSendBlock !(Point blk)`` (Server.hs:153-157).
    """

    point: Point


def _no_trace(_ev: TraceBlockFetchServerSendBlock) -> None:
    return None


# ---------------------------------------------------------------------------
# The block component (ChainDB/API.hs:762-771)
# ---------------------------------------------------------------------------


def _point(slot: int) -> Callable[[bytes], Point]:
    return lambda h: Point(slot=slot, hash=h)


def _with_point(raw: bytes) -> Callable[[Point], WithPoint[bytes]]:
    return lambda p: WithPoint(without_point=bytes(raw), point=p)


def serialised_block_with_point() -> BlockComponentSpec:
    """``WithPoint <$> (Serialised <$> GetRawBlock) <*> getPoint``: the raw block and its point.

    The ``Serialised`` wrapper is the codec's ``tag24``
    (:func:`~vibe.cardano.network.blockfetch.server_codec.codec_block_fetch_serialised`),
    so the component is the raw block bytes. Composed here from the M7.2
    block components, which the ChainDB contract's
    ``get_serialised_block_with_point`` stub does not compose yet.

    Haskell: ``getSerialisedBlockWithPoint`` (ChainDB/API.hs:768-771).
    """
    get_point = GetApply(
        GetApply(GetPure(_point), BlockComponent.GET_SLOT), BlockComponent.GET_HASH
    )
    return GetApply(GetApply(GetPure(_with_point), BlockComponent.GET_RAW_BLOCK), get_point)


# ---------------------------------------------------------------------------
# blockFetchServer' (Server.hs:87-146) under blockFetchServerPeer
# ---------------------------------------------------------------------------


def _real(p: PointOrOrigin) -> RealPoint | None:
    if isinstance(p, Point):
        return RealPoint(slot=p.slot, hash=p.hash)
    return None


async def block_fetch_server(
    runner: ProtocolRunner[BlockFetchState],
    stream: Stream,
    tracer: Callable[[TraceBlockFetchServerSendBlock], None] = _no_trace,
) -> None:
    """Serve block-fetch on ``runner`` (a responder) from ``stream`` until ``MsgClientDone``.

    Haskell: ``blockFetchServer'`` (Server.hs:87-146) run by
    ``blockFetchServerPeer`` (NServer.hs:52-89).

    Raises:
        NoGenesisBlock: a range bound is genesis (``receiveReq'``, Server.hs:104-112).
        BlockGCed: a block of the batch is gone (Server.hs:144-146).
        InvalidIteratorRange: from ``stream``, for bounds no chain satisfies.
        ProtocolError: ``runner`` is not a responder.
    """
    if runner.role is not PeerRole.Responder:
        raise ProtocolError("the block-fetch server runs as the responder")
    while True:
        # BFIdle: Await (NServer.hs:57-60).
        msg = await runner.recv_message()
        if isinstance(msg, BfMsgClientDone):
            return
        if not isinstance(msg, BfMsgRequestRange):  # pragma: no cover - the protocol admits none
            raise ProtocolError(f"block-fetch server: unexpected {msg!r}")
        # receiveReq' (Server.hs:104-112).
        start, end = _real(msg.point_from), _real(msg.point_to)
        if start is None or end is None:
            raise NoGenesisBlock()
        # receiveReq (Server.hs:114-130).
        it = await stream(StreamFromInclusive(start), StreamToInclusive(end))
        if isinstance(it, (MissingBlock, ForkTooOld)):
            # The range is not in the ChainDB, or forks off more than k back.
            await runner.send_message(BfMsgNoBlocks())
            continue
        try:
            await runner.send_message(BfMsgStartBatch())
            await _send_blocks(runner, it, tracer)
        finally:
            # withRegistry's release (NodeToNode.hs:927): iteratorClose is
            # idempotent, so the paths that already closed it are unchanged.
            await it.iterator_close()


async def _send_blocks(
    runner: ProtocolRunner[BlockFetchState],
    it: Iterator[WithPoint[Any]],
    tracer: Callable[[TraceBlockFetchServerSendBlock], None],
) -> None:
    """``sendBlocks`` (Server.hs:132-146)."""
    while True:
        nxt = await it.iterator_next()
        if isinstance(nxt, IteratorResult):
            blk = nxt.value
            tracer(TraceBlockFetchServerSendBlock(blk.point))
            await runner.send_message(BfMsgBlock(blk.without_point))
        elif isinstance(nxt, IteratorExhausted):
            await it.iterator_close()
            await runner.send_message(BfMsgBatchDone())
            return
        elif isinstance(nxt, IteratorBlockGCed):
            await it.iterator_close()
            raise BlockGCed(nxt.point)
        else:  # pragma: no cover - an IteratorResult is one of the three
            raise TypeError(f"not an iterator result: {nxt!r}")


# ---------------------------------------------------------------------------
# The ChainDB wiring (Server.hs:77-89, NodeToNode.hs:918-933)
# ---------------------------------------------------------------------------


async def block_fetch_server_for_chain_db(
    runner: ProtocolRunner[BlockFetchState],
    chain_db: ChainDB[Any, Any],
    registry: Any = None,
    tracer: Callable[[TraceBlockFetchServerSendBlock], None] = _no_trace,
) -> None:
    """``blockFetchServer' tracer (ChainDB.stream chainDB registry getSerialisedBlockWithPoint)``.

    Haskell: ``blockFetchServer`` (Server.hs:72-85).
    """
    component = serialised_block_with_point()

    async def stream(lo: StreamFrom, hi: StreamTo) -> Any:
        return await chain_db.stream(registry, component, lo, hi)

    await block_fetch_server(runner, stream, tracer)


async def run_block_fetch_server(
    chain_db: ChainDB[Any, Any],
    channel: object,
    *,
    registry: Any = None,
    tracer: Callable[[TraceBlockFetchServerSendBlock], None] = _no_trace,
) -> bytes | None:
    """The node-to-node block-fetch responder on ``channel``.

    ``cBlockFetchCodecSerialised`` under ``byteLimitsBlockFetch`` and
    ``timeLimitsBlockFetch``. ``registry`` is ``withRegistry``'s: the ChainDB
    iterators hold no registry resource (iterator_impl.py), so ``None`` is
    the private registry here, and each iterator is closed on exhaustion or
    by the server's error path.

    Haskell: ``aBlockFetchServer`` (NodeToNode.hs:918-933), ``runPeerWithLimits``.

    Returns the driver's trailing bytes (``runPeerWithLimits``'s ``Maybe bytes``,
    :attr:`~vibe.core.protocols.runner.ProtocolRunner.trailing`), which the
    mux pushes back to the channel's ingress queue when the run ends.
    """
    runner: ProtocolRunner[BlockFetchState] = ProtocolRunner(
        role=PeerRole.Responder,
        protocol=BlockFetchProtocol(),
        codec=codec_block_fetch_serialised(PeerRole.Responder),
        channel=channel,
        size_limits=byte_limits_block_fetch(),
        time_limits=time_limits_block_fetch(),
    )
    await block_fetch_server_for_chain_db(runner, chain_db, registry, tracer)
    return runner.trailing
