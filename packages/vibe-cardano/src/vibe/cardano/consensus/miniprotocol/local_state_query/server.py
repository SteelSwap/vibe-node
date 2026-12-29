"""The node's LocalStateQuery server: acquire through a read-only forker, answer with ``answerQuery``.

Haskell, at the cardano-node 11.2.4 pins (ouroboros-consensus 88ae3dbc):

* ``Ouroboros.Consensus.MiniProtocol.LocalStateQuery.Server.localStateQueryServer``
  (``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/LocalStateQuery/Server.hs:25-81``;
  ``Server.hs`` below);
* its ``getView``: ``ChainDB.allocInRegistryReadOnlyForkerAtPoint getChainDB
  target reg`` (``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs:142-144``),
  with the registry of the connection's mini-protocol thread
  (``withRegistry $ \\rr -> Stateful.runPeer ... (hStateQueryServer rr)``,
  ``NodeToClient.hs:471-481``): :func:`chain_db_get_view`.

The server holds at most one forker. ``MsgAcquire`` opens one with
``getView``; ``PointTooOld`` answers ``MsgFailure AcquireFailurePointTooOld``
(``[2, 0]``) and ``PointNotOnChain`` ``MsgFailure
AcquireFailurePointNotOnChain`` (``[2, 1]``), and the server is idle again.
``MsgReAcquire`` and ``MsgRelease`` release the forker's registry key first
(``close = void $ release rk``), so the forker is closed. Each ``MsgQuery`` is
``answerQuery cfg forker query``
(:func:`vibe.cardano.consensus.ledger.query.answer_query`); an exception there,
:class:`~vibe.cardano.consensus.ledger.query.UnsupportedQuery` included, ends
the server and so the connection. A forker still open when the connection
ends is closed by the registry.

Every handler runs on the thread that runs the server, the registry's owner:
``getView`` allocates in that registry, which the ChainDB contract requires
(``alloc_in_registry_read_only_forker_at_point``: a read lock and an O(1)
duplicate, never I/O).

**The traversing queries run on a worker thread (vibe-only, m7.8.13c).** In
Haskell ``handleQuery`` runs ``answerQuery`` in the connection's own
mini-protocol thread. Here that thread is the N2C listener's event loop, which
every connection shares, and a ``QFTraverseTables`` query (``GetUTxOWhole``,
``GetUTxOByAddress``, ``GetCBOR`` of either) reads the whole UTxO table in
``QueryBatchSize`` chunks. So a query whose footprint is ``QFTraverseTables``
is answered in a thread of ``registry``, the run's own registry, labelled
:data:`QUERY_THREAD_LABEL`, through
:func:`vibe.cardano.mempool.tx_submission.call_in_registry_thread`; the
coroutine awaits it without stopping the loop. The thread is not linked to
the registry: its exception is re-raised in the awaiting server, so it ends
this run and its connection only. That is Haskell's scope: ``answerQuery``
runs in the connection's local-state-query thread (``handleQuery``,
ouroboros-consensus ``MiniProtocol/LocalStateQuery/Server.hs:74-80``), and
the connection's mux monitor turns a mini-protocol thread's exception into
that one connection's end (``EventJobResult (MiniProtocolException ..)``,
network-mux ``Network/Mux.hs:614-621``); a registry link would throw it into
the loop's thread and end every connection on it. When the connection goes
down while the thread runs, the server's cancellation cancels the thread and
waits for it, up to the registry's cancel grace (``THREAD_CANCEL_GRACE_S``),
before it propagates, and the registry then closes the forker; a read still
running past that grace is the case the N2C gap entry records. The ``MsgResult`` of such a query, the whole UTxO or a
traversal's share of it, is O(UTxO) to encode too, so the server's ``SendMsgResult`` carries
``encode_in``: the peer runs its codec's ``encode f (MsgResult result)`` in
another thread of the registry, labelled :data:`ENCODE_THREAD_LABEL`, and
sends the bytes from the loop, the same bytes the loop would have written. A
connection that goes down meanwhile cancels that thread the same way. Every
other query (``QFNoTables``, ``QFLookupTables`` and the four top-level ones) is O(1) or O(keys) and stays on the loop. Gap entry
"LocalStateQuery answers the traversing queries on a worker thread".

Implementation module (plan module 8.12, parts b and c). The N2C listener
runs it as the responder of mini-protocol 7 (``aStateQueryServer``, in
:func:`vibe.cardano.node.inbound_server._n2c_responders`) when it has the
node's ``TopLevelConfig`` and an M7 ChainDB; the node passes both since the
ChainDB cutover (M7.6.9d, ``node/run.py`` ``_run_serve_thread``).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.consensus.ledger.query import BlockQuery, QueryFootprint, answer_query
from vibe.cardano.mempool.tx_submission import call_in_registry_thread
from vibe.cardano.network.node_to_client.local_state_query.server import (
    LocalStateQueryServer,
    SendMsgAcquired,
    SendMsgFailure,
    SendMsgResult,
    ServerStAcquired,
    ServerStAcquiring,
    ServerStIdle,
)
from vibe.cardano.network.node_to_client.local_state_query.type import (
    AcquireFailure,
    ImmutableTip,
    SpecificPoint,
    Target,
    VolatileTip,
)
from vibe.cardano.storage.ledger_db import api as ldb

__all__ = [
    "ENCODE_THREAD_LABEL",
    "QUERY_THREAD_LABEL",
    "GetView",
    "chain_db_get_view",
    "ledger_db_target",
    "local_state_query_server",
    "traverses_tables",
]

type GetView = Callable[[Target], ldb.GetForkerError | tuple[Any, ldb.ReadOnlyForker[Any]]]
"""``Target (Point blk) -> m (Either GetForkerError (ResourceKey m, ReadOnlyForker' m blk))``."""

#: The label of the thread a traversing query's ``answerQuery`` runs in; Haskell
#: labels the server's thread ``LocalStateQueryServer`` (NodeToClient.hs:471-472).
QUERY_THREAD_LABEL = "LocalStateQueryServer.answerQuery"

#: The label of the thread a traversing query's ``MsgResult`` is encoded in
#: (``SendMsgResult.encode_in``); vibe-only, as :data:`QUERY_THREAD_LABEL`.
ENCODE_THREAD_LABEL = "LocalStateQueryServer.encodeResult"


def traverses_tables(query: Any) -> bool:
    """Whether ``query`` is a ``BlockQuery`` whose footprint is ``QFTraverseTables``.

    vibe-only: picks the queries answered on the worker thread (module docstring).
    """
    return isinstance(query, BlockQuery) and query.footprint is QueryFootprint.QFTraverseTables


def ledger_db_target(target: Target) -> ldb.Target:
    """The LedgerDB's ``Target`` for a LocalStateQuery one.

    Haskell has one type, ``Ouroboros.Network.Protocol.LocalStateQuery.Type.Target``
    (``LocalStateQuery/Type.hs:114-131``); vibe's protocol type and the
    LedgerDB contract each define it, so this maps one onto the other.
    """
    match target:
        case VolatileTip():
            return ldb.VolatileTip()
        case ImmutableTip():
            return ldb.ImmutableTip()
        case SpecificPoint(point=pt):
            return ldb.SpecificPoint(pt)
    raise TypeError(f"not a Target: {target!r}")


def chain_db_get_view(chain_db: Any, registry: Any) -> GetView:
    """``\\target -> ChainDB.allocInRegistryReadOnlyForkerAtPoint getChainDB target reg``.

    Haskell: ``hStateQueryServer`` of ``mkHandlers`` (NodeToClient.hs:142-144).
    """

    def get_view(target: Target) -> ldb.GetForkerError | tuple[Any, ldb.ReadOnlyForker[Any]]:
        return chain_db.alloc_in_registry_read_only_forker_at_point(  # type: ignore[no-any-return]
            ledger_db_target(target), registry
        )

    return get_view


def _acquire_failure(err: ldb.GetForkerError) -> AcquireFailure:
    """``PointTooOld{}`` → ``AcquireFailurePointTooOld``; ``PointNotOnChain`` → ``...PointNotOnChain``
    (Server.hs:56-59).
    """
    match err:
        case ldb.PointTooOld():
            return AcquireFailure.AcquireFailurePointTooOld
        case ldb.PointNotOnChain():
            return AcquireFailure.AcquireFailurePointNotOnChain
    raise TypeError(f"not a GetForkerError: {err!r}")


def local_state_query_server(
    cfg: Any, get_view: GetView, registry: Any
) -> LocalStateQueryServer[None]:
    """``localStateQueryServer cfg getView``: the server record over ``getView``.

    ``cfg`` is the ``ExtLedgerCfg``. ``registry`` is the one ``getView``
    allocates in: ``release rk`` on ``MsgReAcquire`` and ``MsgRelease``
    (Haskell's ``release`` needs no registry; vibe's keys are released through it).
    Run it with
    :func:`vibe.cardano.network.node_to_client.local_state_query.server.run_local_state_query_server_peer`.

    Haskell: ``localStateQueryServer`` (Server.hs:25-81).
    """

    async def done() -> None:
        return None

    async def encode_result_in_worker(encode: Callable[[], bytes]) -> bytes:
        # vibe-only: the peer's ``encode f (MsgResult result)`` of a traversing
        # query, O(UTxO), in a thread of the run's registry (module docstring).
        return await call_in_registry_thread(registry, ENCODE_THREAD_LABEL, encode)

    async def handle_acquire(target: Target) -> ServerStAcquiring[None]:
        e_forker = get_view(target)
        if isinstance(e_forker, (ldb.PointTooOld, ldb.PointNotOnChain)):
            return SendMsgFailure(_acquire_failure(e_forker), idle)
        rk, forker = e_forker
        return SendMsgAcquired(acquired(rk, forker))

    def acquired(rk: Any, forker: Any) -> ServerStAcquired[None]:
        def close() -> None:
            registry.release(rk)  # close = void $ release rk

        async def handle_query(query: Any) -> SendMsgResult[None]:
            if traverses_tables(query):
                result = await call_in_registry_thread(
                    registry, QUERY_THREAD_LABEL, lambda: answer_query(cfg, forker, query)
                )
                return SendMsgResult(result, acquired(rk, forker), encode_result_in_worker)
            return SendMsgResult(answer_query(cfg, forker, query), acquired(rk, forker))

        async def re_acquire(target: Target) -> ServerStAcquiring[None]:
            close()
            return await handle_acquire(target)

        async def release() -> ServerStIdle[None]:
            close()
            return idle

        return ServerStAcquired(handle_query, re_acquire, release)

    idle: ServerStIdle[None] = ServerStIdle(handle_acquire, done)

    async def run() -> ServerStIdle[None]:
        return idle

    return LocalStateQueryServer(run)
