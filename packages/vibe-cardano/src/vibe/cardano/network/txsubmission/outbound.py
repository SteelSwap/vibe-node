"""The tx-submission outbound side: the client that offers our mempool's transactions to a peer.

Haskell (ouroboros-network f4bf3dd0 = 2.1.1.0, which cardano-node 11.2.4
requires):

* ``Ouroboros.Network.TxSubmission.Outbound.txSubmissionOutbound``
  (``ouroboros-network/lib/Ouroboros/Network/TxSubmission/Outbound.hs:85-255``;
  ``Outbound.hs`` below), with ``TraceTxSubmissionOutbound`` (36-44) and
  ``TxSubmissionProtocolError`` (46-82);
* ``Ouroboros.Network.Protocol.TxSubmission2.Client.txSubmissionClientPeer``
  (``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/
  Client.hs:41-109``; ``Client.hs`` below), the driver;
* ``Ouroboros.Network.ControlMessage.timeoutWithControlMessage``
  (``ouroboros-network/api/lib/Ouroboros/Network/ControlMessage.hs:43-55``),
  the blocking wait.

Consensus runs it as ``hTxSubmissionClient = txSubmissionOutbound tracer
(NumTxIdsToAck maxUnacknowledgedTxIds) (mapTxSubmissionMempoolReader
txForgetValidated $ getMempoolReader getMempool) version controlMessageSTM``
(ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/
Consensus/Network/NodeToNode.hs:336-347``) under ``runPeerWithLimits``
(NodeToNode.hs:935-956). m7.7.11a ports the library; since M7.7.11b the
node runs it on every outbound connection
(``vibe.cardano.node.n2n_apps.N2NInitiatorApps.a_tx_submission_client``),
and the stub loop it replaced is deleted.

**State.** The client keeps ``(requestedIdxs, unackedSeq, lastIdx)``
(Outbound.hs:97-105): the FIFO window of ``(txid, idx)`` entries the peer
has not acknowledged yet (a txid can have two entries if its tx left the
mempool and came back under a new index), the indices of the window's
entries the peer already requested, and the last mempool index announced.
Haskell builds a new closure per message; here one object is updated, and
only after every check of the message passed (an exception ends the
protocol, so Haskell never builds the next closure).

**The rules a peer must keep** (each a ``TxSubmissionProtocolError`` that
takes the connection down, in this order):

* ``MsgRequestTxIds blocking ack req``: ``ack`` at most the window
  (``ProtocolErrorAckedTooManyTxids``), the window after the request at most
  ``maxUnacked`` (``ProtocolErrorRequestedTooManyTxids``); blocking needs
  ``req > 0`` (``ProtocolErrorRequestedNothing``) and an empty window after
  the ack (``ProtocolErrorRequestBlocking``); non-blocking needs ``req > 0``
  or ``ack > 0`` (``ProtocolErrorRequestedNothing``) and a non-empty window
  after the ack (``ProtocolErrorRequestNonBlocking``).
* ``MsgRequestTxs txids``: checked right to left (``foldr``), each txid once
  per request (``ProtocolErrorDuplicateTxIds``), served from its oldest
  window entry not yet requested; a txid whose entries were all requested is
  ``ProtocolErrorDuplicateTxIds``, one not in the window
  ``ProtocolErrorRequestedUnavailableTx``. A requested tx that has left the
  mempool is left out of the reply (``mapMaybe mempoolLookupTx``); its index
  still counts as requested.

**The blocking wait** is one STM transaction, as
``timeoutWithControlMessage``: ``Terminate`` gives ``MsgDone``, otherwise it
waits until the mempool has a tx after ``lastIdx``. Given a registry, it
runs through ``vibe.cardano.mempool.tx_submission.atomically_off_loop``: one
try on the event loop, then, if it must wait, a waiting ``atomically`` in a
thread of that ``ResourceRegistry`` (label :data:`OUTBOUND_THREAD_LABEL`),
so the event loop keeps running and a cancel ends the thread. The node's
client has an OS thread and an event loop of its own (M7.7.11b's
``aTxSubmission2Client``, the fourth initiator thread of a connection) and
passes no registry: the waiting ``atomically`` runs in that thread, as
Haskell's runs in the mini-protocol's, and the connection's teardown ends it
with ``AsyncCancelled`` (``cancel_thread`` wakes a ``retry``). A
:class:`~vibe.cardano.network.control_message.ControlMessageVar` is read in
the transaction (``readTVar``), so a ``Terminate`` written while it waits
wakes it at once; a plain callable (the library's tests) is read when the
transaction runs, so its ``Terminate`` is seen at the next re-run.

The ``assert`` of Outbound.hs:135 and the ``error`` of :179 are not ported:
ouroboros-network is built ``-asserts`` (``infra/ledger-oracle/
cabal.project.freeze:478``), and :179 is unreachable (the wait returns a
non-empty ``take reqNo`` with ``reqNo > 0``).
"""

# Haskell module: Ouroboros.Network.TxSubmission.Outbound

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from vibe.cardano.mempool.tx_submission import atomically_off_loop
from vibe.cardano.network.chainsync_client import ControlMessage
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
from vibe.cardano.network.txsubmission.mempool import TxSubmissionMempoolReaderSTM
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.runner import ProtocolRunner
from vibe.core.resource_registry import ResourceRegistry
from vibe.core.stm import BLOCKING, atomically, check

__all__ = [
    "OUTBOUND_THREAD_LABEL",
    "ProtocolErrorAckedTooManyTxids",
    "ProtocolErrorDuplicateTxIds",
    "ProtocolErrorRequestBlocking",
    "ProtocolErrorRequestNonBlocking",
    "ProtocolErrorRequestedNothing",
    "ProtocolErrorRequestedTooManyTxids",
    "ProtocolErrorRequestedUnavailableTx",
    "TraceControlMessage",
    "TraceTxSubmissionOutbound",
    "TraceTxSubmissionOutboundRecvMsgRequestTxs",
    "TraceTxSubmissionOutboundSendMsgReplyTxs",
    "TxSubmissionClient",
    "TxSubmissionOutbound",
    "TxSubmissionProtocolError",
    "run_tx_submission_outbound",
    "tx_submission_outbound",
]

#: The label of the registry thread a blocking ``MsgRequestTxIds`` waits in.
OUTBOUND_THREAD_LABEL = "TxSubmission.outboundWait"


# ---------------------------------------------------------------------------
# Traces (Outbound.hs:36-44)
# ---------------------------------------------------------------------------


class TraceTxSubmissionOutbound:
    """``TraceTxSubmissionOutbound txid tx`` (Outbound.hs:36-44)."""

    __slots__ = ()


@dataclass(frozen=True, slots=True)
class TraceTxSubmissionOutboundRecvMsgRequestTxs(TraceTxSubmissionOutbound):
    """The ids of the transactions requested (Outbound.hs:37-39)."""

    txids: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class TraceTxSubmissionOutboundSendMsgReplyTxs(TraceTxSubmissionOutbound):
    """The transactions sent in the reply (Outbound.hs:40-42)."""

    txs: tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class TraceControlMessage(TraceTxSubmissionOutbound):
    """``TraceControlMessage ControlMessage`` (Outbound.hs:43); the outbound never emits it."""

    control_message: ControlMessage


# ---------------------------------------------------------------------------
# TxSubmissionProtocolError (Outbound.hs:46-82)
# ---------------------------------------------------------------------------


def _show_txid(txid: Any) -> str:
    """``show txid`` for the error text: Haskell's ``show`` of an ``Int`` is its decimal."""
    return str(txid) if isinstance(txid, int) else repr(txid)


class TxSubmissionProtocolError(ProtocolError):
    """``TxSubmissionProtocolError`` of the outbound side (Outbound.hs:46-55).

    ``str()`` is the constructor's ``displayException`` (Outbound.hs:57-82).
    The inbound side has its own type of the same Haskell name
    (``vibe.cardano.network.txsubmission.inbound_v1.TxSubmissionProtocolError``,
    ``Inbound/V2/Types.hs``), as in Haskell.
    """


class ProtocolErrorAckedTooManyTxids(TxSubmissionProtocolError):
    """The peer acknowledged more txids than the window holds (Outbound.hs:47, 58-59)."""

    def __init__(self) -> None:
        super().__init__("The peer tried to acknowledged more txids than are available to do so.")


class ProtocolErrorRequestedNothing(TxSubmissionProtocolError):
    """The peer requested zero txids (Outbound.hs:48, 66-67)."""

    def __init__(self) -> None:
        super().__init__("The peer requested zero txids.")


class ProtocolErrorRequestedTooManyTxids(TxSubmissionProtocolError):
    """``ProtocolErrorRequestedTooManyTxids NumTxIdsToReq Int NumTxIdsToAck`` (Outbound.hs:49, 61-64).

    ``show`` of the two newtypes is ``Quiet``'s (Type.hs:145, 152):
    ``NumTxIdsToReq 10``.
    """

    def __init__(self, req_no: int, unacked_no: int, max_unacked: int) -> None:
        self.req_no = req_no
        self.unacked_no = unacked_no
        self.max_unacked = max_unacked
        super().__init__(
            f"The peer requested NumTxIdsToReq {req_no} txids which would put the "
            f"total in flight over the limit of NumTxIdsToAck {max_unacked}."
            f" Number of unacked txids {unacked_no}"
        )


class ProtocolErrorRequestBlocking(TxSubmissionProtocolError):
    """A blocking request while the window is not empty (Outbound.hs:50, 69-71)."""

    def __init__(self) -> None:
        super().__init__(
            "The peer made a blocking request for more txids when there are still "
            "unacknowledged txids. It should have used a non-blocking request."
        )


class ProtocolErrorRequestNonBlocking(TxSubmissionProtocolError):
    """A non-blocking request while the window is empty (Outbound.hs:51, 73-75)."""

    def __init__(self) -> None:
        super().__init__(
            "The peer made a non-blocking request for more txids when there are "
            "no unacknowledged txids. It should have used a blocking request."
        )


class ProtocolErrorRequestedUnavailableTx(TxSubmissionProtocolError):
    """A requested txid is not in the window (Outbound.hs:52, 77-79)."""

    def __init__(self) -> None:
        super().__init__(
            "The peer requested a transaction which is not available, either "
            "because it was never available or because it was previously requested."
        )


class ProtocolErrorDuplicateTxIds(TxSubmissionProtocolError):
    """``ProtocolErrorDuplicateTxIds txid`` (Outbound.hs:53, 81-82).

    A txid twice in one request, or one whose window entries were all
    requested already.
    """

    def __init__(self, txid: Any) -> None:
        self.txid = txid
        super().__init__("The peer requested duplicate txIds: " + _show_txid(txid))


# ---------------------------------------------------------------------------
# ClientStIdle (Client.hs:54-64) and txSubmissionOutbound (Outbound.hs:85-255)
# ---------------------------------------------------------------------------


class TxSubmissionClient(Protocol):
    """``ClientStIdle txid tx m ()`` (Client.hs:54-64): what the driver calls.

    ``recv_msg_request_tx_ids`` returns the ``(txid, size)`` pairs of
    ``SendMsgReplyTxIds``, or ``None`` for ``SendMsgDone ()`` (a blocking
    request only, Client.hs:71-74). The continuation is the object itself.
    """

    async def recv_msg_request_tx_ids(
        self, blocking: bool, ack_no: int, req_no: int
    ) -> list[tuple[Any, int]] | None: ...

    async def recv_msg_request_txs(self, txids: Sequence[Any]) -> list[Any]: ...


class TxSubmissionOutbound:
    """``client requestedIdxs unackedSeq lastIdx`` of ``txSubmissionOutbound`` (Outbound.hs:97-255).

    Read-only views of the state: :attr:`requested_idxs`, :attr:`unacked`
    (oldest first) and :attr:`last_idx`.
    """

    __slots__ = (
        "_control_message",
        "_last_idx",
        "_max_unacked",
        "_reader",
        "_registry",
        "_requested",
        "_tracer",
        "_unacked",
    )

    def __init__(
        self,
        tracer: Callable[[TraceTxSubmissionOutbound], None],
        max_unacked: int,
        reader: TxSubmissionMempoolReaderSTM[Any, Any, Any],
        control_message: Callable[[], ControlMessage],
        registry: ResourceRegistry | None,
    ) -> None:
        self._tracer = tracer
        self._max_unacked = max_unacked
        self._reader = reader
        self._control_message = control_message
        self._registry = registry
        # client Set.empty Seq.empty mempoolZeroIdx (Outbound.hs:95)
        self._requested: set[Any] = set()
        self._unacked: deque[tuple[Any, Any]] = deque()
        self._last_idx: Any = reader.mempool_zero_idx

    @property
    def requested_idxs(self) -> frozenset[Any]:
        """``requestedIdxs``: indices of the window's entries already requested."""
        return frozenset(self._requested)

    @property
    def unacked(self) -> tuple[tuple[Any, Any], ...]:
        """``unackedSeq``: the unacknowledged ``(txid, idx)`` entries, oldest first."""
        return tuple(self._unacked)

    @property
    def last_idx(self) -> Any:
        """``lastIdx``: the mempool index of the last tx announced."""
        return self._last_idx

    async def recv_msg_request_tx_ids(
        self, blocking: bool, ack_no: int, req_no: int
    ) -> list[tuple[Any, int]] | None:
        """``recvMsgRequestTxIds blocking ackNo reqNo`` (Outbound.hs:107-194).

        Returns the announced ``(txid, size)`` pairs, or ``None`` for
        ``SendMsgDone ()`` (blocking, after ``Terminate``).
        """
        unacked_no = len(self._unacked)
        if ack_no > unacked_no:  # Outbound.hs:113-114
            raise ProtocolErrorAckedTooManyTxids()
        if unacked_no - ack_no + req_no > self._max_unacked:  # Outbound.hs:116-122
            raise ProtocolErrorRequestedTooManyTxids(req_no, unacked_no, self._max_unacked)
        # Seq.splitAt ackNo unackedSeq (Outbound.hs:128); applied in _update
        rest_empty = unacked_no - ack_no == 0
        last_idx = self._last_idx
        if blocking:
            if req_no == 0:  # Outbound.hs:159-160
                raise ProtocolErrorRequestedNothing()
            if not rest_empty:  # Outbound.hs:161-162
                raise ProtocolErrorRequestBlocking()
            reader = self._reader
            control_message = self._control_message
            read_control = getattr(control_message, "read", None)

            def stm(tx: Any) -> list[tuple[Any, Any, int]] | None:
                # timeoutWithControlMessage (ControlMessage.hs:47-55): the
                # control message first; Continue/Quiesce retry, orElse the mempool.
                # A ControlMessageVar is read in the transaction (readTVar), so a
                # Terminate written while it waits wakes it.
                msg = control_message() if read_control is None else read_control(tx)
                if msg is ControlMessage.TERMINATE:
                    return None
                txs = reader.mempool_get_snapshot_stm(tx).mempool_tx_ids_after(last_idx)
                check(bool(txs))  # Outbound.hs:166-169
                return txs[:req_no]

            if self._registry is None:
                # the app's own thread waits (M7.7.11b): its loop runs nothing else
                txs = atomically(stm, max_retries=BLOCKING)
            else:
                txs = await atomically_off_loop(self._registry, OUTBOUND_THREAD_LABEL, stm)
            if txs is None:  # Outbound.hs:172
                return None
        else:
            if req_no == 0 and ack_no == 0:  # Outbound.hs:183-184
                raise ProtocolErrorRequestedNothing()
            if rest_empty:  # Outbound.hs:185-186
                raise ProtocolErrorRequestNonBlocking()
            snap = await self._reader.mempool_get_snapshot()  # Outbound.hs:188-191
            txs = snap.mempool_tx_ids_after(last_idx)[:req_no]
        return self._update(ack_no, txs)

    def _update(self, ack_no: int, txs: list[tuple[Any, Any, int]]) -> list[tuple[Any, int]]:
        """Drop the acknowledged entries, then ``update txs`` (Outbound.hs:128-153)."""
        unacked = self._unacked
        requested = self._requested
        for _ in range(ack_no):
            _txid, idx = unacked.popleft()
            requested.discard(idx)
        for txid, idx, _size in txs:
            unacked.append((txid, idx))
        if txs:
            self._last_idx = txs[-1][1]
        return [(txid, size) for txid, _idx, size in txs]

    async def recv_msg_request_txs(self, txids: Sequence[Any]) -> list[Any]:
        """``recvMsgRequestTxs txids`` (Outbound.hs:196-255)."""
        self._tracer(TraceTxSubmissionOutboundRecvMsgRequestTxs(tuple(txids)))  # :200
        snap = await self._reader.mempool_get_snapshot()  # :202
        unacked = self._unacked
        requested = self._requested
        # foldr lookupTxIds (Right ([], Set.empty)) txids (Outbound.hs:214-241):
        # the last txid is checked first, the first error met wins.
        idxs: list[Any] = []
        seen: set[Any] = set()
        for txid in reversed(txids):
            if txid in seen:  # :219-220
                raise ProtocolErrorDuplicateTxIds(txid)
            # the first (oldest) entry of txid not yet requested (:233-235)
            found = next((i for t, i in unacked if t == txid and i not in requested), _NOTHING)
            if found is not _NOTHING:  # :222-223
                idxs.append(found)
                seen.add(txid)
            elif any(t == txid for t, _ in unacked):  # :225-227
                raise ProtocolErrorDuplicateTxIds(txid)
            else:  # :229-230
                raise ProtocolErrorRequestedUnavailableTx()
        idxs.reverse()  # idx : idxs: the request's order
        requested.update(idxs)  # :243-244
        # mapMaybe mempoolLookupTx txidxs (:246-249)
        txs = [tx for tx in map(snap.mempool_lookup_tx, idxs) if tx is not None]
        self._tracer(TraceTxSubmissionOutboundSendMsgReplyTxs(tuple(txs)))  # :253
        return txs


_NOTHING = object()


def tx_submission_outbound(
    tracer: Callable[[TraceTxSubmissionOutbound], None],
    max_unacked: int,
    reader: TxSubmissionMempoolReaderSTM[Any, Any, Any],
    version: Any,
    control_message: Callable[[], ControlMessage],
    *,
    registry: ResourceRegistry | None,
) -> TxSubmissionOutbound:
    """``txSubmissionOutbound tracer maxUnacked reader version controlMessageSTM`` (Outbound.hs:85-95).

    ``max_unacked`` is the ``NumTxIdsToAck`` window (the node passes
    ``maxUnacknowledgedTxIds = 10``, NodeToNode.hs:336-347). ``version`` is
    unused, as in Haskell. ``control_message`` is the connection's
    ``ControlMessageSTM``: a callable, read inside the blocking wait's
    transaction when it is a
    :class:`~vibe.cardano.network.control_message.ControlMessageVar`.
    ``registry`` (vibe-only) is where a blocking request waits (module
    docstring); ``None`` waits in the calling thread, for a client that has
    a thread of its own (the node's ``aTxSubmission2Client``, M7.7.11b). The
    client starts with an empty window and ``lastIdx = mempoolZeroIdx``.
    """
    del version
    return TxSubmissionOutbound(tracer, max_unacked, reader, control_message, registry)


# ---------------------------------------------------------------------------
# txSubmissionClientPeer (Client.hs:85-109)
# ---------------------------------------------------------------------------


async def run_tx_submission_outbound(
    channel: object,
    client: TxSubmissionClient,
    *,
    codec: TxSubmissionCodec[Any, Any] | None = None,
) -> None:
    """``runPeerWithLimits ... (txSubmissionClientPeer client)`` on ``channel``.

    ``Yield MsgInit``, then for each request the client's answer: a
    ``MsgRequestTxIds`` gets ``MsgReplyTxIds``, or ``MsgDone`` and the
    protocol ends; a ``MsgRequestTxs`` gets ``MsgReplyTxs`` (Client.hs:88-109).
    The limits are ``byteLimitsTxSubmission2``/``timeLimitsTxSubmission2``
    (NodeToNode.hs:935-956). A ``TxSubmissionProtocolError`` leaves this
    coroutine, as ``runPeerWithLimits`` rethrows it, and the mux takes the
    connection down. There is no stop event: the client ends on the control
    message's ``Terminate``.

    Args:
        channel: The initiator channel of mini-protocol 4.
        client: The ``ClientStIdle`` (:func:`tx_submission_outbound`).
        codec: The TxSubmission2 codec; the node's hard-fork codec
            (``cardano_codec_tx_submission2``) by default.
    """
    if codec is None:
        from vibe.cardano.network.txsubmission.cardano_codec import (
            cardano_codec_tx_submission2,
        )

        codec = cardano_codec_tx_submission2()
    runner: ProtocolRunner[Any] = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=TxSubmissionProtocol(),
        codec=codec,
        channel=channel,
        size_limits=byte_limits_tx_submission2(),
        time_limits=time_limits_tx_submission2(),
    )
    await runner.send_message(MsgInit())
    while True:
        msg = await runner.recv_message()
        if isinstance(msg, MsgRequestTxIds):
            reply = await client.recv_msg_request_tx_ids(msg.blocking, msg.ack, msg.req)
            if reply is None:
                if not msg.blocking:
                    raise TypeError("SendMsgDone answers a blocking MsgRequestTxIds only")
                await runner.send_message(MsgDone())
                return
            await runner.send_message(MsgReplyTxIds(tuple(reply)))
        elif isinstance(msg, MsgRequestTxs):
            txs = await client.recv_msg_request_txs(list(msg.txids))
            await runner.send_message(MsgReplyTxs(tuple(txs)))
        else:  # pragma: no cover - the runner admits only these two in StIdle
            raise TypeError(f"unexpected tx-submission message {msg!r}")
