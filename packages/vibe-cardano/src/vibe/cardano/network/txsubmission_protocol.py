"""The tx-submission client (outbound side) loop the connection managers start.

The protocol's states, messages, limits and codec are
:mod:`vibe.cardano.network.txsubmission.codec`; the inbound side (the server
that pulls transactions) is
:mod:`vibe.cardano.network.txsubmission.inbound_v1`. What is left here is the
client the peer manager and the initiator bundle still run on
mini-protocol 4. It answers the peer's requests through two callbacks, and
the node's callbacks announce no transactions. It is not a port of Haskell's
``txSubmissionOutbound``
(``ouroboros-network/lib/Ouroboros/Network/TxSubmission/Outbound.hs``). That
port now exists, with the ``txSubmissionClientPeer`` driver, in
:mod:`vibe.cardano.network.txsubmission.outbound` (m7.7.11a); m7.7.11b swaps
it in for this loop and deletes this module.

Haskell's client peer is ``txSubmissionClientPeer``
(``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/
Client.hs:85-109``): it yields ``MsgInit``, then awaits each request and
yields the reply, run under ``runPeerWithLimits`` with the
``byteLimitsTxSubmission2``/``timeLimitsTxSubmission2`` limits (ouroboros-
consensus 88ae3dbc, ``Ouroboros/Consensus/Network/NodeToNode.hs:935-957``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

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
from vibe.core.protocols.agency import PeerRole
from vibe.core.protocols.runner import ProtocolRunner

__all__ = ["OnRequestTxIds", "OnRequestTxs", "run_tx_submission_client"]

logger = logging.getLogger(__name__)

#: Called with ``(blocking, ack, req)``; returns the ``(txid, size)`` pairs to
#: announce, or ``None`` to end the protocol (``MsgDone``, after a blocking
#: request only; after a non-blocking one ``None`` announces nothing).
OnRequestTxIds = Callable[[bool, int, int], Awaitable[list[tuple[Any, int]] | None]]

#: Called with the requested txids; returns the transactions to send.
OnRequestTxs = Callable[[list[Any]], Awaitable[list[Any]]]


async def run_tx_submission_client(
    channel: object,
    on_request_tx_ids: OnRequestTxIds,
    on_request_txs: OnRequestTxs,
    *,
    stop_event: asyncio.Event | None = None,
    codec: TxSubmissionCodec[Any, Any] | None = None,
) -> None:
    """Run the tx-submission client on ``channel`` until it sends ``MsgDone``.

    Sends ``MsgInit``, then answers each ``MsgRequestTxIds`` with
    ``MsgReplyTxIds`` (or ``MsgDone``) and each ``MsgRequestTxs`` with
    ``MsgReplyTxs``.

    Args:
        channel: The initiator channel of mini-protocol 4.
        on_request_tx_ids: See :data:`OnRequestTxIds`.
        on_request_txs: See :data:`OnRequestTxs`.
        stop_event: Stops the loop before the next request when set.
        codec: The TxSubmission2 codec; the node's hard-fork codec
            (:func:`~vibe.cardano.network.txsubmission.cardano_codec.cardano_codec_tx_submission2`)
            by default.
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
    while not runner.is_done:
        if stop_event is not None and stop_event.is_set():
            # MsgDone is only allowed after a blocking request; let the
            # connection close instead.
            logger.debug("tx-submission client: stop requested")
            return
        request = await runner.recv_message()
        if isinstance(request, MsgRequestTxIds):
            result = await on_request_tx_ids(request.blocking, request.ack, request.req)
            if result is None and request.blocking:
                await runner.send_message(MsgDone())
                return
            await runner.send_message(MsgReplyTxIds(tuple(result or ())))
        elif isinstance(request, MsgRequestTxs):
            txs = await on_request_txs(list(request.txids))
            await runner.send_message(MsgReplyTxs(tuple(txs)))
