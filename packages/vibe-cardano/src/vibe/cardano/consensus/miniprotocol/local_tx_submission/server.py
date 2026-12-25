"""Consensus's LocalTxSubmission server: add each submitted transaction to the mempool.

Haskell: ``Ouroboros.Consensus.MiniProtocol.LocalTxSubmission.Server``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/MiniProtocol/LocalTxSubmission/Server.hs, ouroboros-consensus
88ae3dbc, cardano-node 11.2.4): ``localTxSubmissionServer`` (:21-38) and
``TraceLocalTxSubmissionServerEvent`` (:44-54). The node builds it in
``mkHandlers`` (ouroboros-consensus-diffusion Ouroboros/Consensus/Network/
NodeToClient.hs:131-141) and runs it with
:func:`vibe.cardano.network.node_to_client.local_tx_submission.server.local_tx_submission_server_peer`.

For each ``MsgSubmitTx tx``: trace ``TraceReceivedTx tx``, then ``addLocalTxs
mempool (MkSolo tx)`` (Mempool/API.hs:362-375: ``addTx`` on behalf of a local
client). ``MempoolTxAdded`` answers ``SubmitSuccess`` (``MsgAcceptTx``),
``MempoolTxRejected _ err`` answers ``SubmitFail err`` (``MsgRejectTx err``,
the ``ApplyTxErr`` itself, never a text). ``addTx`` blocks while the mempool
is full (Mempool/Update.hs:81-110), so the reply waits until there is room.

**The thread bridge (vibe-only).** In Haskell the server's own thread runs
``addTx``. Here the server is a coroutine and ``addTx`` blocks its thread, so
the add runs in a thread of ``registry`` through m7.8.7b's
:func:`vibe.cardano.mempool.tx_submission.call_in_registry_thread`, which
waits without stopping the event loop; cancelling the server (the
connection going down) cancels the add and frees the mempool's FIFOs, and an
exception from the add (``ExnMempoolTimeout``) ends this one connection.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.mempool.api import Mempool, MempoolTxAdded, MempoolTxRejected, add_local_txs
from vibe.cardano.mempool.tx_submission import call_in_registry_thread
from vibe.cardano.network.node_to_client.local_tx_submission.server import (
    LocalTxSubmissionServer,
)
from vibe.cardano.network.node_to_client.local_tx_submission.type import (
    SubmitFail,
    SubmitResult,
    SubmitSuccess,
)
from vibe.core.resource_registry import ResourceRegistry

# Haskell: Ouroboros.Consensus.MiniProtocol.LocalTxSubmission.Server

__all__ = [
    "ADD_THREAD_LABEL",
    "TraceLocalTxSubmissionServerEvent",
    "TraceReceivedTx",
    "local_tx_submission_server",
]

#: The label of the thread each submission's ``addLocalTxs`` runs in; Haskell
#: labels the server's thread ``LocalTxSubmissionServer`` (NodeToClient.hs:462).
ADD_THREAD_LABEL = "LocalTxSubmissionServer.addLocalTxs"


@dataclass(frozen=True, slots=True)
class TraceReceivedTx[GenTx]:
    """A transaction was received. Haskell: ``TraceReceivedTx (GenTx blk)`` (Server.hs:44-47)."""

    tx: GenTx


#: ``data TraceLocalTxSubmissionServerEvent blk`` (Server.hs:44-47).
type TraceLocalTxSubmissionServerEvent = TraceReceivedTx[Any]


def local_tx_submission_server[GenTx, ApplyTxErr](
    tracer: Callable[[TraceLocalTxSubmissionServerEvent], None],
    mempool: Mempool,
    registry: ResourceRegistry,
) -> LocalTxSubmissionServer[GenTx, ApplyTxErr, None]:
    """``localTxSubmissionServer tracer mempool`` (Server.hs:21-38).

    ``registry`` is vibe-only: where each add's thread is forked (module
    docstring). It must be a registry the event loop's thread may fork in.
    """

    async def recv_msg_submit_tx(
        tx: GenTx,
    ) -> tuple[SubmitResult, LocalTxSubmissionServer[GenTx, ApplyTxErr, None]]:
        tracer(TraceReceivedTx(tx))
        (add_tx_res,) = await call_in_registry_thread(
            registry, ADD_THREAD_LABEL, lambda: add_local_txs(mempool, [tx])
        )
        match add_tx_res:
            case MempoolTxAdded():
                return SubmitSuccess(), server
            case MempoolTxRejected(err=add_tx_err):
                return SubmitFail(add_tx_err), server
        raise TypeError(f"not a MempoolAddTxResult: {add_tx_res!r}")

    server: LocalTxSubmissionServer[GenTx, ApplyTxErr, None] = LocalTxSubmissionServer(
        recv_msg_submit_tx=recv_msg_submit_tx, recv_msg_done=None
    )
    return server
