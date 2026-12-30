"""The LocalTxMonitor server: its records and the peer that runs them over a channel.

Haskell (ouroboros-network f4bf3dd0, cardano-node 11.2.4):

* ``Ouroboros.Network.Protocol.LocalTxMonitor.Server``
  (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
  Protocol/LocalTxMonitor/Server.hs): the ``LocalTxMonitorServer`` newtype
  (:37-39), the records ``ServerStIdle`` (:47-50), ``ServerStAcquiring``
  (:55-59), ``ServerStAcquired`` (:69-76) and ``ServerStBusy`` (:84-103), and
  ``localTxMonitorServerPeer`` (:108-191);
* ``Ouroboros.Network.Driver.Simple.runPeer``
  (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
  Driver/Simple.hs), which the node runs every N2C server with
  (``aTxMonitorServer``, ouroboros-consensus-diffusion
  Ouroboros/Consensus/Network/NodeToClient.hs:481-491): no byte or time
  limits, a ``DecoderFailure`` thrown on a decode failure (:158-170);
* the mini-protocol number, ``localTxMonitorMiniProtocolNum = 9``
  (vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:133).

The peer is a free monad in Haskell, interpreted by ``runPeer``; here
:func:`local_tx_monitor_server_peer` is both, as one loop over the server's
current record:

.. code-block:: text

    ServerStIdle      --MsgAcquire-->       recvMsgAcquire       -> SendMsgAcquired
                      --MsgDone-->          recvMsgDone          -> the run's result
    SendMsgAcquired slot next               write MsgAcquired slot -> next (ServerStAcquired)
    ServerStAcquired  --MsgNextTx-->        recvMsgNextTx        -> SendMsgReplyNextTx
                      --MsgHasTx txid-->    recvMsgHasTx txid    -> SendMsgReplyHasTx
                      --MsgGetSizes-->      recvMsgGetSizes      -> SendMsgReplyGetSizes
                      --MsgGetMeasures-->   recvMsgGetMeasures   -> SendMsgReplyGetMeasures
                      --MsgAwaitAcquire-->  recvMsgAwaitAcquire  -> SendMsgAcquired
                      --MsgRelease-->       recvMsgRelease       -> ServerStIdle
    SendMsgReply* x next                    write the reply      -> next (ServerStAcquired)

Receiving is the driver's ``recvMessage``: one CBOR item framed from the
trailing bytes and the channel (:class:`vibe.core.protocols.runner.ChannelReader`
with no limits, as ``runPeer``), then the codec's decoder for the current
state. The codec decodes only the client's messages of that state
(``[1]`` is ``MsgAcquire`` in ``StIdle`` and ``MsgAwaitAcquire`` in
``StAcquired``); anything else, a payload (``GenTxId``) decoder's failure and
end of input are a :class:`~vibe.core.protocols.limits.DecoderFailure`: it
leaves the run, the mux ends the connection, and nothing is written. An
exception that is not a codec failure propagates as itself. ``runPeer``'s
``TraceSendRecv`` tracer is not ported; the N2C wiring decides it with the
other N2C servers.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from vibe.cardano.network.node_to_client.local_tx_monitor.codec import LocalTxMonitorCodec
from vibe.cardano.network.node_to_client.local_tx_monitor.type import (
    MempoolMeasures,
    MempoolSizeAndCapacity,
    MsgAcquire,
    MsgAcquired,
    MsgAwaitAcquire,
    MsgDone,
    MsgGetMeasures,
    MsgGetSizes,
    MsgHasTx,
    MsgNextTx,
    MsgRelease,
    MsgReplyGetMeasures,
    MsgReplyGetSizes,
    MsgReplyHasTx,
    MsgReplyNextTx,
    StAcquired,
    State,
    StIdle,
)
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader

# Haskell: Ouroboros.Network.Protocol.LocalTxMonitor.Server

__all__ = [
    "LOCAL_TX_MONITOR_ID",
    "Channel",
    "SendMsgAcquired",
    "SendMsgReplyGetMeasures",
    "SendMsgReplyGetSizes",
    "SendMsgReplyHasTx",
    "SendMsgReplyNextTx",
    "ServerStAcquired",
    "ServerStBusy",
    "ServerStIdle",
    "local_tx_monitor_server_peer",
]

#: ``localTxMonitorMiniProtocolNum = MiniProtocolNum 9``
#: (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:133).
LOCAL_TX_MONITOR_ID = 9


class Channel(Protocol):
    """A mux channel: ``send`` one message's bytes, ``recv`` a chunk (``None`` at end of input).

    Haskell: ``Ouroboros.Network.Channel.Channel m bytes``.
    """

    async def send(self, data: bytes) -> None: ...
    async def recv(self) -> bytes | None: ...


@dataclass(frozen=True, slots=True)
class ServerStIdle[TxId, Tx, Slot, A]:
    """``ServerStIdle txid tx slot m a`` (Server.hs:47-50): the client has agency.

    Attributes:
        recv_msg_acquire: ``recvMsgAcquire :: m (ServerStAcquiring ...)``.
        recv_msg_done: ``recvMsgDone :: m a``: the run's result.
    """

    recv_msg_acquire: Callable[[], Awaitable[SendMsgAcquired[TxId, Tx, Slot, A]]]
    recv_msg_done: Callable[[], Awaitable[A]]


@dataclass(frozen=True, slots=True)
class SendMsgAcquired[TxId, Tx, Slot, A]:
    """``SendMsgAcquired slot next`` (Server.hs:55-59), the one ``ServerStAcquiring``."""

    slot: Slot
    next: ServerStAcquired[TxId, Tx, Slot, A]


@dataclass(frozen=True, slots=True)
class ServerStAcquired[TxId, Tx, Slot, A]:
    """``ServerStAcquired txid tx slot m a`` (Server.hs:69-76): the client has agency."""

    recv_msg_next_tx: Callable[[], Awaitable[SendMsgReplyNextTx[TxId, Tx, Slot, A]]]
    recv_msg_has_tx: Callable[[TxId], Awaitable[SendMsgReplyHasTx[TxId, Tx, Slot, A]]]
    recv_msg_get_sizes: Callable[[], Awaitable[SendMsgReplyGetSizes[TxId, Tx, Slot, A]]]
    recv_msg_get_measures: Callable[[], Awaitable[SendMsgReplyGetMeasures[TxId, Tx, Slot, A]]]
    recv_msg_await_acquire: Callable[[], Awaitable[SendMsgAcquired[TxId, Tx, Slot, A]]]
    recv_msg_release: Callable[[], Awaitable[ServerStIdle[TxId, Tx, Slot, A]]]


@dataclass(frozen=True, slots=True)
class SendMsgReplyNextTx[TxId, Tx, Slot, A]:
    """``SendMsgReplyNextTx (Maybe tx) next`` (Server.hs:85-88); ``None`` is ``Nothing``."""

    tx: Tx | None
    next: ServerStAcquired[TxId, Tx, Slot, A]


@dataclass(frozen=True, slots=True)
class SendMsgReplyHasTx[TxId, Tx, Slot, A]:
    """``SendMsgReplyHasTx Bool next`` (Server.hs:90-93)."""

    has: bool
    next: ServerStAcquired[TxId, Tx, Slot, A]


@dataclass(frozen=True, slots=True)
class SendMsgReplyGetSizes[TxId, Tx, Slot, A]:
    """``SendMsgReplyGetSizes MempoolSizeAndCapacity next`` (Server.hs:95-98)."""

    sizes: MempoolSizeAndCapacity
    next: ServerStAcquired[TxId, Tx, Slot, A]


@dataclass(frozen=True, slots=True)
class SendMsgReplyGetMeasures[TxId, Tx, Slot, A]:
    """``SendMsgReplyGetMeasures MempoolMeasures next`` (Server.hs:100-103)."""

    measures: MempoolMeasures
    next: ServerStAcquired[TxId, Tx, Slot, A]


#: ``data ServerStBusy kind txid tx slot m a`` (Server.hs:84-103).
type ServerStBusy = (
    SendMsgReplyNextTx[Any, Any, Any, Any]
    | SendMsgReplyHasTx[Any, Any, Any, Any]
    | SendMsgReplyGetSizes[Any, Any, Any, Any]
    | SendMsgReplyGetMeasures[Any, Any, Any, Any]
)


async def _recv(
    reader: ChannelReader, codec: LocalTxMonitorCodec[Any, Any, Any], st: State
) -> Any:
    """``recvMessage`` of ``runPeer`` in state ``st`` (Simple.hs:158-170)."""
    data = await reader.read(st)
    try:
        msg, _rest = codec.decode(st, data)
    except CodecError as exc:
        raise DecoderFailure(st, exc) from exc
    return msg


async def local_tx_monitor_server_peer[TxId, Tx, Slot, A](
    codec: LocalTxMonitorCodec[TxId, Tx, Slot],
    channel: Channel,
    server: Awaitable[ServerStIdle[TxId, Tx, Slot, A]],
) -> tuple[A, bytes | None]:
    """``runPeer codec channel (localTxMonitorServerPeer server)``: the run's result and the trailing bytes.

    Haskell: ``localTxMonitorServerPeer`` (Server.hs:108-191) under
    ``Driver.Simple.runPeer``. ``server`` is the ``LocalTxMonitorServer``'s
    ``m (ServerStIdle ...)`` (``Effect $ handleStIdle <$> mServer``,
    Server.hs:114-115). The second component is the driver's ``Maybe
    bytes``: the input received after ``MsgDone``, or ``None``.

    Raises:
        DecoderFailure: the client's bytes are not a message of the current
            state (``throwIO (DecoderFailure tok failure)``, Simple.hs:158-170),
            including a txid its decoder rejects and end of input.
    """
    # The codec's decoder, head by head (``runDecoderWithChannel``, Simple.hs:322-336):
    # a wrong token fails at once, and a decode that reads past an item (``80``,
    # then ``decodeWord``) waits, as the 11.2.4 node does (M7.8.11c).
    reader = ChannelReader(channel, prefix_check=codec.prefix_check)
    current: Any = await server
    while True:
        match current:
            case ServerStIdle():
                # handleStIdle (Server.hs:117-126).
                msg = await _recv(reader, codec, StIdle)
                if isinstance(msg, MsgAcquire):
                    current = await current.recv_msg_acquire()
                elif isinstance(msg, MsgDone):
                    result = await current.recv_msg_done()
                    trailing = reader.trailing
                    return result, (trailing or None)
                else:  # the codec decodes only these two in StIdle (Codec.hs:120-174)
                    raise TypeError(f"not a StIdle message: {msg!r}")
            case SendMsgAcquired(slot=slot, next=nxt):
                # handleStAcquiring (Server.hs:128-134).
                await channel.send(codec.encode(MsgAcquired(slot)))
                current = nxt
            case ServerStAcquired():
                # handleStAcquired (Server.hs:136-159).
                msg = await _recv(reader, codec, StAcquired)
                if isinstance(msg, MsgNextTx):
                    current = await current.recv_msg_next_tx()
                elif isinstance(msg, MsgHasTx):
                    current = await current.recv_msg_has_tx(msg.txid)
                elif isinstance(msg, MsgGetSizes):
                    current = await current.recv_msg_get_sizes()
                elif isinstance(msg, MsgGetMeasures):
                    current = await current.recv_msg_get_measures()
                elif isinstance(msg, MsgAwaitAcquire):
                    current = await current.recv_msg_await_acquire()
                elif isinstance(msg, MsgRelease):
                    current = await current.recv_msg_release()
                else:  # the codec decodes only these six in StAcquired
                    raise TypeError(f"not a StAcquired message: {msg!r}")
            # handleNextTx, handleHasTx, handleGetSizes, handleGetMeasures (Server.hs:161-191).
            case SendMsgReplyNextTx(tx=tx, next=nxt):
                await channel.send(codec.encode(MsgReplyNextTx(tx)))
                current = nxt
            case SendMsgReplyHasTx(has=has, next=nxt):
                await channel.send(codec.encode(MsgReplyHasTx(has)))
                current = nxt
            case SendMsgReplyGetSizes(sizes=sizes, next=nxt):
                await channel.send(codec.encode(MsgReplyGetSizes(sizes)))
                current = nxt
            case SendMsgReplyGetMeasures(measures=measures, next=nxt):
                await channel.send(codec.encode(MsgReplyGetMeasures(measures)))
                current = nxt
            case _:
                raise TypeError(f"not a LocalTxMonitor server state: {current!r}")
