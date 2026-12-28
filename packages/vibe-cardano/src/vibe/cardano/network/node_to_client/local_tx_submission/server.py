"""The LocalTxSubmission server: its record and the peer that runs it over a channel.

Haskell (ouroboros-network f4bf3dd0, cardano-node 11.2.4):

* ``Ouroboros.Network.Protocol.LocalTxSubmission.Server``
  (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/
  Protocol/LocalTxSubmission/Server.hs): the ``LocalTxSubmissionServer``
  record (:36-50) and ``localTxSubmissionServerPeer`` (:56-70);
* ``Ouroboros.Network.Driver.Simple.runPeer``
  (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
  Driver/Simple.hs), which the node runs every N2C server with
  (ouroboros-consensus-diffusion Ouroboros/Consensus/Network/NodeToClient.hs:455-465):
  no byte or time limits, a ``DecoderFailure`` thrown on a decode failure
  (:158-170).

The peer is a free monad in Haskell, interpreted by ``runPeer``; here
:func:`local_tx_submission_server_peer` is both, as one coroutine:

.. code-block:: text

    StIdle  --MsgSubmitTx tx-->  recvMsgSubmitTx tx  --SubmitSuccess-->  MsgAcceptTx    --> StIdle
                                                     --SubmitFail r -->  MsgRejectTx r  --> StIdle
    StIdle  --MsgDone-->         return recvMsgDone                                         StDone

Receiving is the driver's ``recvMessage``: one CBOR item framed from the
trailing bytes and the channel (:class:`vibe.core.protocols.runner.ChannelReader`
with no limits, as ``runPeer``), with the codec's ``prefix_check`` run on every
head as it arrives, so a wrong key or length fails at once as the incremental
``cborg`` decoder does (``runDecoderWithChannel``, Simple.hs:322-336), then the
codec's decoder for the state on the complete item. Any
codec failure, including a payload (``GenTx``) decoder's, is a
:class:`~vibe.core.protocols.limits.DecoderFailure`: it leaves the run, the
mux ends the connection, and no ``MsgRejectTx`` is sent. An exception that is
not a codec failure (a contract stub's ``NotImplementedError``) propagates as
itself. ``runPeer``'s ``TraceSendRecv`` tracer is not ported, as for
LocalTxMonitor (``docs/specs/gaps/miniprotocols_n2c.md``).

The running node serves N2C mini-protocol 6 with this peer (m7.8.10b):
:func:`vibe.cardano.node.inbound_server.run_local_tx_submission_server` is
``aTxSubmissionServer`` (NodeToClient.hs:455-465).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from vibe.cardano.network.node_to_client.local_tx_submission.codec import (
    LocalTxSubmissionCodec,
)
from vibe.cardano.network.node_to_client.local_tx_submission.type import (
    MsgAcceptTx,
    MsgDone,
    MsgRejectTx,
    MsgSubmitTx,
    StIdle,
    SubmitFail,
    SubmitResult,
    SubmitSuccess,
)
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader

# Haskell: Ouroboros.Network.Protocol.LocalTxSubmission.Server

__all__ = [
    "LOCAL_TX_SUBMISSION_ID",
    "Channel",
    "LocalTxSubmissionServer",
    "local_tx_submission_server_peer",
]

#: ``localTxSubmissionMiniProtocolNum = MiniProtocolNum 6``
#: (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:127).
LOCAL_TX_SUBMISSION_ID = 6


class Channel(Protocol):
    """A mux channel: ``send`` one message's bytes, ``recv`` a chunk (``None`` at end of input).

    Haskell: ``Ouroboros.Network.Channel.Channel m bytes``.
    """

    async def send(self, data: bytes) -> None: ...
    async def recv(self) -> bytes | None: ...


@dataclass(frozen=True, slots=True)
class LocalTxSubmissionServer[Tx, Reject, A]:
    """``LocalTxSubmissionServer tx reject m a`` (Server.hs:36-50).

    Attributes:
        recv_msg_submit_tx: The client submitted one transaction; the server
            answers with a :data:`~vibe.cardano.network.node_to_client.local_tx_submission.type.SubmitResult`
            and the server for the next state (``recvMsgSubmitTx``).
        recv_msg_done: The run's result when the client terminates
            (``recvMsgDone``).
    """

    recv_msg_submit_tx: Callable[
        [Tx], Awaitable[tuple[SubmitResult, LocalTxSubmissionServer[Tx, Reject, A]]]
    ]
    recv_msg_done: A


async def local_tx_submission_server_peer[Tx, Reject, A](
    codec: LocalTxSubmissionCodec[Tx, Reject],
    channel: Channel,
    server: Awaitable[LocalTxSubmissionServer[Tx, Reject, A]],
) -> tuple[A, bytes | None]:
    """``runPeer codec channel (localTxSubmissionServerPeer server)``: the run's result and the trailing bytes.

    Haskell: ``localTxSubmissionServerPeer`` (Server.hs:56-70) under
    ``Driver.Simple.runPeer``. ``server`` is the peer's ``m
    (LocalTxSubmissionServer tx reject m a)`` (``Effect $ go <$> server``).
    The second component is the driver's ``Maybe bytes``: the input received
    after ``MsgDone``, or ``None``.

    Raises:
        DecoderFailure: the client's bytes are not a message of ``StIdle``
            (``throwIO (DecoderFailure tok failure)``, Simple.hs:158-170),
            including a transaction its decoder rejects and end of input; a
            wrong head fails as soon as it arrives.
    """
    reader = ChannelReader(channel, prefix_check=codec.prefix_check)
    srv = await server
    while True:
        data = await reader.read(StIdle)
        try:
            msg, _rest = codec.decode(StIdle, data)
        except CodecError as exc:
            raise DecoderFailure(StIdle, exc) from exc
        match msg:
            case MsgSubmitTx(tx=tx):
                result, srv = await srv.recv_msg_submit_tx(tx)
                match result:
                    case SubmitSuccess():
                        reply: MsgAcceptTx | MsgRejectTx = MsgAcceptTx()
                    case SubmitFail(reason=reason):
                        reply = MsgRejectTx(reason)
                    case _:
                        raise TypeError(f"not a SubmitResult: {result!r}")
                await channel.send(codec.encode(reply))
            case MsgDone():
                trailing = reader.trailing
                return srv.recv_msg_done, (trailing or None)
            case _:  # the codec decodes only these two in StIdle (Codec.hs:148-169)
                raise TypeError(f"not a StIdle message: {msg!r}")
