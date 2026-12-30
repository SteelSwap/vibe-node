"""The chain-sync server over a ChainDB follower: consensus's ``chainSyncServerForFollower``.

Haskell: ``Ouroboros.Consensus.MiniProtocol.ChainSync.Server`` (ouroboros-consensus
88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs``,
cited as ``Server.hs``), interpreted on the wire as ouroboros-network's
``chainSyncServerPeer`` (ouroboros-network f4bf3dd0,
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Server.hs:97-147``,
cited as ``NServer.hs``), and run by consensus's ``aChainSyncServer``
(``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs:858-883``):

=================================  ==============================================
Haskell                            here
=================================  ==============================================
``chainSyncHeaderServerFollower``  :func:`chain_sync_header_server_follower` (Server.hs:46-52)
``chainSyncHeadersServer``         :func:`chain_sync_headers_server` (Server.hs:65-75)
``chainSyncServerForFollower``     :func:`chain_sync_server_for_follower` (Server.hs:99-166)
``chainSyncServerPeer``            the ``ProtocolRunner`` steps inside it (NServer.hs:97-147)
``aChainSyncServer``               :func:`run_chain_sync_headers_server` (NodeToNode.hs:858-883)
``TraceChainSyncServerEvent``      :class:`TraceChainSyncServerUpdate` (Server.hs:172-188)
``getSerialisedHeaderWithPoint``   :func:`serialised_header_with_point` (ChainDB/API.hs:773-782)
=================================  ==============================================

All the work is the follower's (:mod:`vibe.cardano.storage.chain_db.follower_impl`,
``ChainDB.Impl.Follower``): the server only maps its instructions to
messages. ``MsgRequestNext`` asks ``followerInstruction``; an update is sent
at once (``MsgRollForward`` with the component without its point, or
``MsgRollBackward``) with the tip read when it is sent. ``None`` (the
follower is at the head) sends ``MsgAwaitReply`` and then exactly one
update, from ``followerInstructionBlocking``. ``MsgFindIntersect`` is
``followerForward``: ``MsgIntersectFound`` with the first offered point on
the chain, or ``MsgIntersectNotFound``. ``MsgDone`` ends the server.

The server is generic in the component ``b`` (the payload of
``MsgRollForward``): node-to-node serves ``SerialisedHeader``s with
:func:`~vibe.cardano.network.chainsync_codec.codec_chain_sync_serialised`;
the node-to-client server (M7.8.14) runs the same function over a follower
of serialised blocks with its own codec.

The node runs :func:`run_chain_sync_headers_server` as the chain-sync
responder of every node-to-node connection, inbound and outbound duplex
(``launch_responder_bundle``, :mod:`vibe.cardano.node.miniprotocol_bundle`,
since M7.6.9d). The legacy server it replaced was deleted at the M7.7.12c
cutover.
"""

from __future__ import annotations

import enum
import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.block import (
    AddBlock,
    ChainUpdate,
    Point,
    PointOrOrigin,
    RollBack,
    Tip,
)
from vibe.cardano.network.chainsync_codec import codec_chain_sync_serialised
from vibe.cardano.network.chainsync_protocol import (
    DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT,
    ChainSyncProtocol,
    ChainSyncState,
    CsMsgAwaitReply,
    CsMsgDone,
    CsMsgFindIntersect,
    CsMsgIntersectFound,
    CsMsgIntersectNotFound,
    CsMsgRequestNext,
    CsMsgRollBackward,
    CsMsgRollForward,
    byte_limits_chain_sync,
    time_limits_chain_sync,
)
from vibe.cardano.serialization.cardano_block import (
    ByronHeaderCtxt,
    NestedCtxt,
    SerialisedHeader,
)
from vibe.cardano.serialization.ns import NS_ERA_COUNT
from vibe.cardano.storage.chain_db.api import ChainDB, WithPoint, get_current_tip
from vibe.cardano.storage.chain_db.follower import ChainType, Follower
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    BlockComponentSpec,
    GetApply,
    GetPure,
)
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.runner import ProtocolRunner

__all__ = [
    "BlockingType",
    "Enclosing",
    "TraceChainSyncServerUpdate",
    "chain_sync_header_server_follower",
    "chain_sync_headers_server",
    "chain_sync_server_for_follower",
    "run_chain_sync_headers_server",
    "serialised_header_from_pair",
    "serialised_header_with_point",
]


# ---------------------------------------------------------------------------
# Trace events (Server.hs:172-188)
# ---------------------------------------------------------------------------


class BlockingType(enum.Enum):
    """Whether reading the update blocked (Server.hs:185-188)."""

    Blocking = "Blocking"
    NonBlocking = "NonBlocking"


class Enclosing(enum.Enum):
    """``Enclosing``: before (``RisingEdge``) and after (``FallingEdge``) the send.

    Haskell: ``Ouroboros.Consensus.Util.Enclose`` (``Enclosing' ()``).
    """

    RisingEdge = "RisingEdge"
    FallingEdge = "FallingEdge"


@dataclass(frozen=True, slots=True)
class TraceChainSyncServerUpdate:
    """An update sent: the tip, the update with its component replaced by its point.

    Haskell: ``TraceChainSyncServerUpdate`` (Server.hs:173-183).
    """

    tip: Tip
    update: ChainUpdate[PointOrOrigin]
    blocking: BlockingType
    enclosing: Enclosing


def _no_trace(_ev: TraceChainSyncServerUpdate) -> None:
    return None


# ---------------------------------------------------------------------------
# The block component (ChainDB/API.hs:762-782)
# ---------------------------------------------------------------------------


def serialised_header_from_pair(ctxt: Any, raw: bytes) -> SerialisedHeader:
    """``serialisedHeaderFromPair`` for Cardano blocks: the nested context and the raw header.

    ``ctxt`` is the storage layer's ``CardanoNestedCtxt`` (the disk tag and
    the block size, ``reconstructHfcNestedCtxt`` from the block's first
    bytes): disk tags 0 and 1 are Byron's boundary and regular blocks, whose
    context carries the block size; tag ``n >= 2`` is the era at ``NS``
    index ``n - 1``, whose context is trivial. A :class:`NestedCtxt` is
    taken as it is.

    Haskell: ``serialisedHeaderFromPair`` (Storage/Serialisation.hs:245-250) over the
    HFC's ``NestedCtxt`` (``reconstructHfcNestedCtxt``,
    ouroboros-consensus-cardano ``Cardano/Node.hs:211-222``, which fails on
    any other tag).
    """
    if isinstance(ctxt, NestedCtxt):
        return SerialisedHeader(ctxt, bytes(raw))
    tag = ctxt.disk_tag
    if not 0 <= tag <= NS_ERA_COUNT:
        raise ValueError(f"CardanoBlock: invalid prefix tag {tag}")
    if tag in (0, 1):
        return SerialisedHeader(
            NestedCtxt(0, ByronHeaderCtxt(is_ebb=tag == 0, block_size=ctxt.block_size)),
            bytes(raw),
        )
    return SerialisedHeader(NestedCtxt(tag - 1), bytes(raw))


def _point(slot: int) -> Callable[[bytes], Point]:
    return lambda h: Point(slot=slot, hash=h)


def _with_point(b: Any) -> Callable[[Point], WithPoint[Any]]:
    return lambda p: WithPoint(without_point=b, point=p)


def _pair(ctxt: Any) -> Callable[[bytes], SerialisedHeader]:
    return lambda raw: serialised_header_from_pair(ctxt, raw)


_GET_POINT: BlockComponentSpec = GetApply(
    GetApply(GetPure(_point), BlockComponent.GET_SLOT), BlockComponent.GET_HASH
)
"""``getPoint = BlockPoint <$> GetSlot <*> GetHash`` (ChainDB/API.hs:765-766)."""

_GET_SERIALISED_HEADER: BlockComponentSpec = GetApply(
    GetApply(GetPure(_pair), BlockComponent.GET_NESTED_CTXT), BlockComponent.GET_RAW_HEADER
)
"""``getSerialisedHeader = curry serialisedHeaderFromPair <$> GetNestedCtxt <*> GetRawHeader``
(ChainDB/API.hs:773-777)."""


def serialised_header_with_point() -> BlockComponentSpec:
    """``getSerialisedHeaderWithPoint = WithPoint <$> getSerialisedHeader <*> getPoint``.

    Composed here from the M7.2 block components, which the ChainDB
    contract's ``get_serialised_header_with_point`` stub does not compose yet.

    Haskell: ``getSerialisedHeaderWithPoint`` (ChainDB/API.hs:779-782).
    """
    return GetApply(GetApply(GetPure(_with_point), _GET_SERIALISED_HEADER), _GET_POINT)


# ---------------------------------------------------------------------------
# chainSyncServerForFollower (Server.hs:99-166) under chainSyncServerPeer
# ---------------------------------------------------------------------------


def _update_point(update: ChainUpdate[Any]) -> ChainUpdate[PointOrOrigin]:
    """``point <$> update``: the ``WithPoint``'s point in place of the component."""
    if isinstance(update, AddBlock):
        return AddBlock(update.block.point)
    return update


async def chain_sync_server_for_follower(
    runner: ProtocolRunner[ChainSyncState],
    get_current_tip: Callable[[], Tip],
    flr: Follower[WithPoint[Any]],
    tracer: Callable[[TraceChainSyncServerUpdate], None] = _no_trace,
) -> None:
    """Serve chain-sync from ``flr`` on ``runner`` (a responder) until ``MsgDone``.

    ``get_current_tip`` is the ``STM m (Tip blk)`` read (a consistent
    snapshot, never blocking); it is read after the follower answers, as
    Haskell does, so the tip is never older than the update.

    Haskell: ``chainSyncServerForFollower`` (Server.hs:99-166) run by
    ``chainSyncServerPeer`` (NServer.hs:97-147).

    Raises:
        ProtocolError: ``runner`` is not a responder.
        Whatever the runner or the follower raises (a ``DecoderFailure`` or
        a limit failure ends the mini-protocol, and so the connection).
    """
    if runner.role is not PeerRole.Responder:
        raise ProtocolError("the chain-sync server runs as the responder")
    while True:
        # ServerStIdle: Await (NServer.hs:103-118).
        msg = await runner.recv_message()
        if isinstance(msg, CsMsgRequestNext):
            await _handle_request_next(runner, get_current_tip, flr, tracer)
        elif isinstance(msg, CsMsgFindIntersect):
            # handleFindIntersect (Server.hs:157-166).
            changed = await flr.follower_forward(msg.points)
            tip = get_current_tip()
            if changed is not None:
                await runner.send_message(CsMsgIntersectFound(point=changed, tip=tip))
            else:
                await runner.send_message(CsMsgIntersectNotFound(tip=tip))
        elif isinstance(msg, CsMsgDone):
            # recvMsgDoneClient = pure () (Server.hs:114).
            return
        else:  # pragma: no cover - the protocol admits no other message in StIdle
            raise ProtocolError(f"chain-sync server: unexpected {msg!r}")


async def _handle_request_next(
    runner: ProtocolRunner[ChainSyncState],
    get_current_tip: Callable[[], Tip],
    flr: Follower[WithPoint[Any]],
    tracer: Callable[[TraceChainSyncServerUpdate], None],
) -> None:
    """``handleRequestNext`` (Server.hs:120-142) and the ``Left``/``Right`` arms of NServer.hs:106-111."""
    update = await flr.follower_instruction()
    if update is not None:
        tip = get_current_tip()
        blocking = BlockingType.NonBlocking
    else:
        # The follower is at the head: AwaitReply, then block for the change.
        await runner.send_message(CsMsgAwaitReply())
        update = await flr.follower_instruction_blocking()
        tip = get_current_tip()
        blocking = BlockingType.Blocking
    pts = _update_point(update)
    tracer(TraceChainSyncServerUpdate(tip, pts, blocking, Enclosing.RisingEdge))
    # sendNext (Server.hs:144-155).
    if isinstance(update, AddBlock):
        await runner.send_message(CsMsgRollForward(header=update.block.without_point, tip=tip))
    elif isinstance(update, RollBack):
        await runner.send_message(CsMsgRollBackward(point=update.point, tip=tip))
    else:  # pragma: no cover - a ChainUpdate is one of the two
        raise TypeError(f"not a ChainUpdate: {update!r}")
    # traceThenIdle (Server.hs:153-155).
    tracer(TraceChainSyncServerUpdate(tip, pts, blocking, Enclosing.FallingEdge))


# ---------------------------------------------------------------------------
# The ChainDB wiring (Server.hs:46-75, NodeToNode.hs:858-883)
# ---------------------------------------------------------------------------


async def chain_sync_header_server_follower(
    chain_db: ChainDB[Any, Any], chain_type: ChainType, registry: Any
) -> Follower[WithPoint[SerialisedHeader]]:
    """A follower of ``chain_type`` yielding ``WithPoint SerialisedHeader``.

    Haskell: ``chainSyncHeaderServerFollower`` (Server.hs:46-52):
    ``ChainDB.newFollower chainDB registry chainType getSerialisedHeaderWithPoint``.
    """
    return await chain_db.new_follower(registry, chain_type, serialised_header_with_point())


async def chain_sync_headers_server(
    runner: ProtocolRunner[ChainSyncState],
    chain_db: ChainDB[Any, Any],
    flr: Follower[WithPoint[SerialisedHeader]],
    tracer: Callable[[TraceChainSyncServerUpdate], None] = _no_trace,
) -> None:
    """``chainSyncServerForFollower tracer (getCurrentTip chainDB) flr`` (Server.hs:65-75)."""
    await chain_sync_server_for_follower(runner, lambda: get_current_tip(chain_db), flr, tracer)


async def run_chain_sync_headers_server(
    chain_db: ChainDB[Any, Any],
    channel: object,
    chain_type: ChainType = ChainType.SelectedChain,
    *,
    registry: Any = None,
    idle_timeout: float | None = DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT,
    rnd: random.Random | None = None,
    tracer: Callable[[TraceChainSyncServerUpdate], None] = _no_trace,
) -> bytes | None:
    """The node-to-node chain-sync responder on ``channel``.

    Opens a header follower of ``chain_type``, serves it under
    ``byteLimitsChainSync`` and ``timeLimitsChainSync idleTimeout
    IsNotTrustable`` with ``cChainSyncCodecSerialised``, and closes the
    follower however the server ends (``bracket ... followerClose``).

    ``chain_type``: Haskell 11.2.4 runs with diffusion pipelining on, so
    ``TentativeChain`` (NodeToNode.hs:866-871); vibe has no tentative header
    yet (block diffusion pipelining is NEW), so the default is
    ``SelectedChain``, which serves the same chain while no tentative header
    is set. ``registry``: ``bracketWithPrivateRegistry``'s registry; the
    follower ignores it (its ImmutableDB iterator holds no registry
    resource, follower_impl.py), so ``None`` is the private registry here.

    Haskell: ``aChainSyncServer`` (NodeToNode.hs:858-883), ``runPeerWithLimitsRnd``.

    Returns the driver's trailing bytes (``runPeerWithLimits``'s ``Maybe bytes``,
    :attr:`~vibe.core.protocols.runner.ProtocolRunner.trailing`), which the
    mux pushes back to the channel's ingress queue when the run ends.
    """
    flr = await chain_sync_header_server_follower(chain_db, chain_type, registry)
    try:
        runner: ProtocolRunner[ChainSyncState] = ProtocolRunner(
            role=PeerRole.Responder,
            protocol=ChainSyncProtocol(),
            codec=codec_chain_sync_serialised(PeerRole.Responder),
            channel=channel,
            size_limits=byte_limits_chain_sync(),
            time_limits=time_limits_chain_sync(idle_timeout, False),
            rnd=rnd,
        )
        await chain_sync_headers_server(runner, chain_db, flr, tracer)
        return runner.trailing
    finally:
        await flr.follower_close()
