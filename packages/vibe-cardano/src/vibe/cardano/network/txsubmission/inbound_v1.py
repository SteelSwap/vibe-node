"""The tx-submission inbound side, version 1: the server that pulls transactions from a peer.

Haskell: ``Ouroboros.Network.TxSubmission.Inbound.V1.txSubmissionInbound``
(ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/TxSubmission/Inbound/V1.hs``;
``V1.hs`` below), run as ``txSubmissionServerPeerPipelined``
(``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/
Server.hs:96-139``; ``Server.hs`` below) under ``runPipelinedPeerWithLimits``.
V1 is the 11.2.4 default: ``TxSubmissionLogicVersion`` defaults to
``TxSubmissionLogicV1`` (cardano-node 20629111,
``cardano-node/src/Cardano/Node/Configuration/POM.hs:844``; ouroboros-network
``cardano-diffusion/lib/Cardano/Network/Diffusion/Configuration.hs:103-104``),
and consensus passes the server the node's ``txSubmissionInitDelay`` and the
policy's ``maxUnacknowledgedTxIds`` (ouroboros-consensus 88ae3dbc,
``Ouroboros/Consensus/Network/NodeToNode.hs:362-375``).

The server keeps a FIFO window of the txids the peer announced and it has
not yet acknowledged. It asks for txids with a *blocking* request only when
nothing is outstanding and nothing can be requested, and with a pipelined
*non-blocking* request otherwise; every request carries the number of txids
it acknowledges, and never asks for more than the window has room for. That
is exactly what the peer's outbound side checks
(``ProtocolErrorAckedTooManyTxids``, ``ProtocolErrorRequestedTooManyTxids``,
``ProtocolErrorRequestBlocking``, ``ProtocolErrorRequestNonBlocking``;
``TxSubmission/Outbound.hs:112-194``); a server that breaks it gets the whole
connection torn down.

The Haskell server is a continuation-passing ``ServerStIdle n``; here it is
one loop over the same states, with ``n`` the number of pipelined replies
outstanding. ``CollectPipelined (Just k) c`` is :meth:`ProtocolRunner.try_collect`
(collect a reply if one has arrived, else run ``k``), ``CollectPipelined
Nothing c`` is :meth:`ProtocolRunner.collect`.

The ``assert`` of V1.hs:178-181 and ``checkInvariant`` are not ported:
ouroboros-network builds without ``-fno-ignore-asserts`` by default
(``flag asserts``, ``default: False``, ``ouroboros-network.cabal:18-21, :63-64``),
so the node never checks them.
"""

from __future__ import annotations

import asyncio
import collections
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Generic, TypeVar

from vibe.cardano.network.txsubmission.codec import (
    MsgDone,
    MsgInit,
    MsgReplyTxIds,
    MsgReplyTxs,
    MsgRequestTxIds,
    MsgRequestTxs,
    TxSubmissionCodec,
    TxSubmissionProtocol,
    byte_limits_tx_submission2,
    time_limits_tx_submission2,
)
from vibe.cardano.network.txsubmission.mempool import (
    MempoolSnapshot,
    TxSubmissionMempoolReader,
    TxSubmissionMempoolWriter,
)
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.runner import ProtocolRunner

__all__ = [
    "DEFAULT_TX_SUBMISSION_INIT_DELAY",
    "MAX_TX_IDS_TO_REQUEST",
    "MAX_TX_TO_REQUEST",
    "MAX_UNACKNOWLEDGED_TX_IDS",
    "ProcessedTxCount",
    "ProtocolErrorTxIdsNotRequested",
    "ProtocolErrorTxNotRequested",
    "ServerState",
    "TraceTxInboundAddedToMempool",
    "TraceTxInboundCanRequestMoreTxs",
    "TraceTxInboundCannotRequestMoreTxs",
    "TraceTxInboundRejectedFromMempool",
    "TraceTxInboundTerminated",
    "TraceTxSubmissionCollected",
    "TraceTxSubmissionProcessed",
    "TxSubmissionProtocolError",
    "run_tx_submission_inbound",
]

logger = logging.getLogger(__name__)

TxId = TypeVar("TxId")
Tx = TypeVar("Tx")

#: ``defaultTxSubmissionInitDelay = TxSubmissionInitDelay 60`` seconds
#: (``TxSubmission/Inbound/V2/Types.hs:856-857``), the node's default
#: (``POM.hs:845``). ``None`` is ``NoTxSubmissionInitDelay``.
DEFAULT_TX_SUBMISSION_INIT_DELAY: float | None = 60.0

#: ``maxUnacknowledgedTxIds`` of ``defaultTxDecisionPolicy``
#: (``TxSubmission/Inbound/V2/Policy.hs:94``), which consensus passes V1 as
#: its ``NumTxIdsToAck`` (``NodeToNode.hs:367-371``).
MAX_UNACKNOWLEDGED_TX_IDS = 10

#: ``maxTxIdsToRequest = 3`` (V1.hs:149).
MAX_TX_IDS_TO_REQUEST = 3

#: ``maxTxToRequest = 2`` (V1.hs:150).
MAX_TX_TO_REQUEST = 2

_WORD16 = 0xFFFF


# ---------------------------------------------------------------------------
# Protocol errors and traces (TxSubmission/Inbound/V2/Types.hs:798-849)
# ---------------------------------------------------------------------------


class TxSubmissionProtocolError(ProtocolError):
    """``TxSubmissionProtocolError`` of the inbound side (Types.hs:819-849)."""


class ProtocolErrorTxNotRequested(TxSubmissionProtocolError):
    """The peer replied with a transaction we did not ask for (Types.hs:843-844)."""

    def __init__(self) -> None:
        super().__init__("The peer replied with a transaction we did not ask for.")


class ProtocolErrorTxIdsNotRequested(TxSubmissionProtocolError):
    """The peer replied with more txids than we asked for (Types.hs:845-846)."""

    def __init__(self) -> None:
        super().__init__("The peer replied with more txids than we asked for.")


@dataclass(frozen=True, slots=True)
class ProcessedTxCount:
    """``ProcessedTxCount`` (Types.hs:763-770); V1 reports a score of 0 (V1.hs:328)."""

    ptxc_accepted: int
    ptxc_rejected: int
    ptxc_score: float = 0.0


@dataclass(frozen=True, slots=True)
class TraceTxSubmissionCollected(Generic[TxId]):
    """Haskell: ``TraceTxSubmissionCollected [txid]`` (Types.hs:798-800)."""

    txids: tuple[TxId, ...]


@dataclass(frozen=True, slots=True)
class TraceTxSubmissionProcessed:
    """Haskell: ``TraceTxSubmissionProcessed ProcessedTxCount`` (Types.hs:801-802)."""

    count: ProcessedTxCount


@dataclass(frozen=True, slots=True)
class TraceTxInboundCanRequestMoreTxs:
    """Haskell: ``TraceTxInboundCanRequestMoreTxs Int`` (Types.hs:803)."""

    outstanding: int


@dataclass(frozen=True, slots=True)
class TraceTxInboundCannotRequestMoreTxs:
    """Haskell: ``TraceTxInboundCannotRequestMoreTxs Int`` (Types.hs:804)."""

    outstanding: int


@dataclass(frozen=True, slots=True)
class TraceTxInboundAddedToMempool(Generic[TxId]):
    """Haskell: ``TraceTxInboundAddedToMempool [txid] DiffTime`` (Types.hs:805)."""

    txids: tuple[TxId, ...]
    duration: float


@dataclass(frozen=True, slots=True)
class TraceTxInboundRejectedFromMempool(Generic[TxId]):
    """Haskell: ``TraceTxInboundRejectedFromMempool [txid] DiffTime`` (Types.hs:806)."""

    txids: tuple[TxId, ...]
    duration: float


@dataclass(frozen=True, slots=True)
class TraceTxInboundTerminated:
    """Haskell: ``TraceTxInboundTerminated``: the peer sent ``MsgDone`` (Types.hs:816)."""


def _log_trace(ev: object) -> None:
    logger.debug("tx-submission inbound: %s", ev)


# ---------------------------------------------------------------------------
# Server state (V1.hs:52-120)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class ServerState(Generic[TxId, Tx]):
    """``ServerState txid tx`` (V1.hs:55-112); ``initialServerState`` is the default (V1.hs:119-120).

    Haskell's ``Map``s are ordered by key; the dicts here are ordered when
    order matters (``Map.splitAt`` in :func:`_server_req_txs`). The two counts
    are ``Word16``.

    Attributes:
        requested_tx_ids_in_flight: txids requested but not yet replied to.
        unacknowledged_tx_ids: announced, not yet acknowledged, in order.
        available_txids: announced and not yet requested, with their sizes.
        buffered_txs: downloaded (or not needed: ``None``) but not yet
            acknowledged.
        num_txs_to_acknowledge: acknowledged on the next txid request; already
            removed from ``unacknowledged_tx_ids``.
    """

    requested_tx_ids_in_flight: int = 0
    unacknowledged_tx_ids: list[TxId] = field(default_factory=list)
    available_txids: dict[TxId, int] = field(default_factory=dict)
    buffered_txs: dict[TxId, Tx | None] = field(default_factory=dict)
    num_txs_to_acknowledge: int = 0


def _union(left: dict[Any, Any], right: dict[Any, Any]) -> dict[Any, Any]:
    """``left <> right`` on ``Map``: the union, ``left``'s value on a common key."""
    out = dict(left)
    for k, v in right.items():
        out.setdefault(k, v)
    return out


def _spanl(pred: Callable[[Any], bool], xs: list[Any]) -> tuple[list[Any], list[Any]]:
    """``Seq.spanl``: the longest prefix satisfying ``pred``, and the rest."""
    i = 0
    while i < len(xs) and pred(xs[i]):
        i += 1
    return xs[:i], xs[i:]


def acknowledge_tx_ids(
    st: ServerState[TxId, Tx],
    txids_seq: list[TxId],
    txids_map: dict[TxId, int],
    snapshot: MempoolSnapshot[TxId, Tx, Any],
) -> ServerState[TxId, Tx]:
    """Take in newly announced txids; pre-acknowledge those already in the mempool.

    Haskell: ``acknowledgeTxIds`` (V1.hs:345-402).
    """
    if not txids_seq:
        return st
    ignored = {t: s for t, s in txids_map.items() if snapshot.mempool_has_tx(t)}
    available_mp = {t: s for t, s in txids_map.items() if t not in ignored}
    old_unacked = st.unacknowledged_tx_ids
    available_u = {t: s for t, s in txids_map.items() if t not in old_unacked}
    available = _union(
        st.available_txids, {t: s for t, s in available_mp.items() if t in available_u}
    )
    buffered = _union(st.buffered_txs, dict.fromkeys(ignored))
    unacked = old_unacked + txids_seq
    acked, unacked2 = _spanl(lambda t: t in buffered, unacked)
    buffered2 = dict(buffered)
    for t in acked:
        if t not in unacked2:
            buffered2.pop(t, None)
    return ServerState(
        requested_tx_ids_in_flight=st.requested_tx_ids_in_flight,
        unacknowledged_tx_ids=unacked2,
        available_txids=available,
        buffered_txs=buffered2,
        num_txs_to_acknowledge=(st.num_txs_to_acknowledge + len(acked)) & _WORD16,
    )


def _num_tx_ids_to_request_non_blocking(st: ServerState[Any, Any], max_unacked: int) -> int:
    """``numTxIdsToRequest`` of ``serverReqTxIds`` (V1.hs:433-437), in ``Word16``."""
    room = (max_unacked - len(st.unacknowledged_tx_ids) - st.requested_tx_ids_in_flight) & _WORD16
    return min(room, MAX_TX_IDS_TO_REQUEST)


# ---------------------------------------------------------------------------
# The server
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _CollectTxIds:
    """``CollectTxIds NumTxIdsToReq``: what a pipelined txid request asked for (Server.hs:50)."""

    req: int


@dataclass(frozen=True, slots=True)
class _CollectTxs(Generic[TxId]):
    """``CollectTxs (Map txid SizeInBytes)``: the txids a request asked for (Server.hs:56)."""

    requested: dict[TxId, int]


class _Inbound(Generic[TxId, Tx]):
    """One run of ``txSubmissionInbound``: its environment and its pipelining queue."""

    def __init__(
        self,
        runner: ProtocolRunner[Any],
        max_unacked: int,
        reader: TxSubmissionMempoolReader[TxId, Tx, Any],
        writer: TxSubmissionMempoolWriter[TxId, Tx, Any],
        tracer: Callable[[object], None],
    ) -> None:
        self.runner = runner
        self.max_unacked = max_unacked
        self.reader = reader
        self.writer = writer
        self.trace = tracer
        # What each outstanding pipelined request will be collected as, oldest first.
        self.pending: collections.deque[_CollectTxIds | _CollectTxs[TxId]] = collections.deque()

    async def server_idle(self, st: ServerState[TxId, Tx]) -> ServerState[TxId, Tx] | None:
        """One step of ``serverIdle n`` (V1.hs:159-224); ``None`` once the peer sent ``MsgDone``."""
        n = len(self.pending)
        can_request_more = bool(st.available_txids)  # canRequestMoreTxs (V1.hs:222-224)
        if n == 0:
            if can_request_more:
                self.trace(TraceTxInboundCanRequestMoreTxs(n))
                return await self.server_req_txs(st)
            self.trace(TraceTxInboundCannotRequestMoreTxs(n))
            # Nothing in flight and nothing to ask for: block for more txids.
            num = min(MAX_TX_IDS_TO_REQUEST, self.max_unacked)
            await self.runner.send_message(MsgRequestTxIds(True, st.num_txs_to_acknowledge, num))
            reply = await self.runner.recv_message()
            if isinstance(reply, MsgDone):
                self.trace(TraceTxInboundTerminated())
                return None
            assert isinstance(reply, MsgReplyTxIds)
            st.num_txs_to_acknowledge = 0
            st.requested_tx_ids_in_flight = num
            return await self.handle_reply(st, _CollectTxIds(num), reply)
        if can_request_more:
            # Collect a reply if one is there, else ask for more txs (and txids).
            self.trace(TraceTxInboundCanRequestMoreTxs(n))
            reply = self.runner.try_collect()
            if reply is None:
                return await self.server_req_txs(st)
        else:
            # Nothing else to do: wait for a reply.
            self.trace(TraceTxInboundCannotRequestMoreTxs(n))
            reply = await self.runner.collect()
        return await self.handle_reply(st, self.pending.popleft(), reply)

    async def handle_reply(
        self,
        st: ServerState[TxId, Tx],
        collect: _CollectTxIds | _CollectTxs[TxId],
        reply: Any,
    ) -> ServerState[TxId, Tx]:
        """``handleReply`` (V1.hs:226-336)."""
        if isinstance(collect, _CollectTxIds):
            if not isinstance(reply, MsgReplyTxIds):  # pragma: no cover - the runner checks
                raise ProtocolError(f"expected MsgReplyTxIds, got {reply!r}")
            txids = list(reply.txids)
            if len(txids) > collect.req:
                raise ProtocolErrorTxIdsNotRequested()
            txids_seq = [t for t, _ in txids]
            txids_map = dict(txids)
            st.requested_tx_ids_in_flight = (st.requested_tx_ids_in_flight - collect.req) & _WORD16
            snapshot = await self.reader.mempool_get_snapshot()
            return acknowledge_tx_ids(st, txids_seq, txids_map, snapshot)

        if not isinstance(reply, MsgReplyTxs):  # pragma: no cover - the runner checks
            raise ProtocolError(f"expected MsgReplyTxs, got {reply!r}")
        txs = list(reply.txs)
        tx_id = self.writer.tx_id
        txs_map = {tx_id(tx): tx for tx in txs}
        if not all(t in collect.requested for t in txs_map):
            raise ProtocolErrorTxNotRequested()
        received = _union(txs_map, dict.fromkeys(collect.requested))
        buffered1 = _union(st.buffered_txs, received)
        acked, unacked = _spanl(lambda t: t in buffered1, st.unacknowledged_tx_ids)
        txs_ready = [buffered1[t] for t in acked if buffered1[t] is not None]
        buffered2 = dict(buffered1)
        for t in acked:
            buffered2.pop(t, None)
        live = [t for t in acked if t in unacked]
        buffered3 = _union(buffered2, dict.fromkeys(live))

        self.trace(TraceTxSubmissionCollected(tuple(tx_id(tx) for tx in txs)))
        start = time.monotonic()
        accepted, rejected = await self.writer.mempool_add_txs(txs_ready)
        duration = time.monotonic() - start
        if accepted:
            self.trace(TraceTxInboundAddedToMempool(tuple(accepted), duration))
        if rejected:
            self.trace(TraceTxInboundRejectedFromMempool(tuple(t for t, _ in rejected), duration))
        self.trace(
            TraceTxSubmissionProcessed(ProcessedTxCount(len(accepted), len(txs) - len(accepted)))
        )
        st.buffered_txs = buffered3
        st.unacknowledged_tx_ids = unacked
        st.num_txs_to_acknowledge = (st.num_txs_to_acknowledge + len(acked)) & _WORD16
        return st

    async def server_req_txs(self, st: ServerState[TxId, Tx]) -> ServerState[TxId, Tx]:
        """``serverReqTxs`` then ``serverReqTxIds`` (V1.hs:404-448).

        Requests the first ``maxTxToRequest`` available txids in key order
        (``Map.splitAt``; ``MsgRequestTxs`` carries ``Map.keys``,
        Server.hs:130-135), then pipelines a non-blocking txid request if the
        window has room.
        """
        keys = sorted(st.available_txids)
        chosen, rest = keys[:MAX_TX_TO_REQUEST], keys[MAX_TX_TO_REQUEST:]
        requested = {t: st.available_txids[t] for t in chosen}
        await self.runner.send_pipelined(MsgRequestTxs(tuple(chosen)))
        self.pending.append(_CollectTxs(requested))
        st.available_txids = {t: st.available_txids[t] for t in rest}

        num = _num_tx_ids_to_request_non_blocking(st, self.max_unacked)
        if num > 0:
            await self.runner.send_pipelined(
                MsgRequestTxIds(False, st.num_txs_to_acknowledge, num)
            )
            self.pending.append(_CollectTxIds(num))
            st.requested_tx_ids_in_flight = (st.requested_tx_ids_in_flight + num) & _WORD16
            st.num_txs_to_acknowledge = 0
        return st


async def run_tx_submission_inbound(
    channel: object,
    codec: TxSubmissionCodec[TxId, Tx],
    mempool_reader: TxSubmissionMempoolReader[TxId, Tx, Any],
    mempool_writer: TxSubmissionMempoolWriter[TxId, Tx, Any],
    *,
    init_delay: float | None = DEFAULT_TX_SUBMISSION_INIT_DELAY,
    max_unacked: int = MAX_UNACKNOWLEDGED_TX_IDS,
    tracer: Callable[[object], None] | None = None,
) -> bytes | None:
    """Run the tx-submission server on ``channel`` until the peer sends ``MsgDone``.

    Awaits ``MsgInit``, waits ``init_delay`` seconds, then runs the server
    from ``initialServerState`` with the per-state limits of
    ``byteLimitsTxSubmission2``/``timeLimitsTxSubmission2``. A protocol error
    (:class:`TxSubmissionProtocolError`, or the runner's limit and decoder
    failures) propagates, so the connection is torn down as Haskell's mux does.

    Haskell: ``txSubmissionServerPeerPipelined (txSubmissionInbound tracer
    initDelay (NumTxIdsToAck maxUnacked) mpReader mpWriter version)``
    (Server.hs:96-106; V1.hs:123-144), run by ``aTxSubmission2Server``
    (``NodeToNode.hs:958-977``).

    Args:
        channel: The responder channel of mini-protocol 4.
        codec: The TxSubmission2 codec
            (:func:`~vibe.cardano.network.txsubmission.cardano_codec.cardano_codec_tx_submission2`).
        mempool_reader: ``mempoolGetSnapshot``; its ``mempool_has_tx`` lets
            already-known txs go unrequested.
        mempool_writer: ``txId`` and ``mempoolAddTxs``.
        init_delay: ``TxSubmissionInitDelay`` in seconds after ``MsgInit``;
            ``None`` is ``NoTxSubmissionInitDelay``.
        max_unacked: ``NumTxIdsToAck``, the window of unacknowledged txids.
        tracer: Receives the ``TraceTxSubmissionInbound`` events; ``None`` logs them.

    Returns:
        The driver's trailing bytes after ``MsgDone`` (``runPipelinedPeerWithLimits``'s
        ``Maybe bytes``), which the mux pushes back to the channel's ingress
        queue when the run ends.
    """
    runner: ProtocolRunner[Any] = ProtocolRunner(
        role=PeerRole.Responder,
        protocol=TxSubmissionProtocol(),
        codec=codec,
        channel=channel,
        size_limits=byte_limits_tx_submission2(),
        time_limits=time_limits_tx_submission2(),
    )
    try:
        init = await runner.recv_message()
        assert isinstance(init, MsgInit)
        if init_delay is not None:
            await asyncio.sleep(init_delay)  # threadDelay (V1.hs:141-143)
        server: _Inbound[TxId, Tx] = _Inbound(
            runner, max_unacked, mempool_reader, mempool_writer, tracer or _log_trace
        )
        st: ServerState[TxId, Tx] | None = ServerState()
        while st is not None:
            st = await server.server_idle(st)
    finally:
        await runner.aclose()
    return runner.trailing
