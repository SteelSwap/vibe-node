"""Inbound connection handlers for N2N and N2C servers.

Handles incoming TCP (N2N) and Unix socket (N2C) connections:
- Multiplexer setup with appropriate miniprotocol bundles
- Handshake responder
- Miniprotocol server launch (chain-sync, block-fetch, keep-alive, etc.)

Haskell references:
    - Ouroboros.Network.Server2.run -- inbound connection manager
    - Ouroboros.Network.Snocket.localSnocket -- Unix socket connections
    - Ouroboros.Network.ConnectionHandler.makeConnectionHandler -- the
      per-connection handshake, then the mux (N2C: :func:`run_n2c_server`)
    - Ouroboros.Consensus.Network.NodeToClient.{mkHandlers,defaultCodecs,mkApps,responder}
      -- the node-to-client application of an agreed version (:func:`_n2c_responders`)
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from vibe.cardano.network.chainsync import CHAIN_SYNC_N2C_ID
from vibe.cardano.network.node_to_client.local_state_query.server import LOCAL_STATE_QUERY_ID
from vibe.cardano.network.node_to_client.local_tx_monitor.server import LOCAL_TX_MONITOR_ID
from vibe.cardano.network.node_to_client.local_tx_submission.server import LOCAL_TX_SUBMISSION_ID
from vibe.cardano.network.node_to_node import (
    DEFAULT_MINI_PROTOCOL_PARAMETERS,
    node_to_node_protocols,
    register_node_to_node_protocols,
)
from vibe.cardano.network.peersharing import PeerAddress
from vibe.cardano.node.miniprotocol_bundle import launch_initiator_bundle, launch_responder_bundle
from vibe.core.multiplexer import (
    Bearer,
    BearerClosedError,
    MiniProtocolChannel,
    Multiplexer,
    MuxClosedError,
    MuxError,
)

__all__ = [
    "N2C_PROTOCOL_IDS",
    "run_local_tx_submission_server",
    "setup_n2c_mux",
    "run_n2n_server",
    "run_n2c_server",
]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Miniprotocol ID constants -- collected here for the bundle builders
# ---------------------------------------------------------------------------

# N2C mux mini-protocols, ``nodeToClientProtocols`` (ouroboros-network
# f4bf3dd0, cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:121-189):
#   5 = Local Chain-Sync (N2C)
#   6 = Local Tx-Submission
#   7 = Local State-Query
#   9 = Local Tx-Monitor
# The handshake (0) is not one of them: it runs on the bearer before the mux
# exists (ConnectionHandler.hs:429-474), so after it an SDU on 0 is
# ``UnknownMiniProtocol`` (network-mux Ingress.hs:130).
N2C_PROTOCOL_IDS: list[int] = [
    CHAIN_SYNC_N2C_ID,  # 5
    LOCAL_TX_SUBMISSION_ID,  # 6
    LOCAL_STATE_QUERY_ID,  # 7
    LOCAL_TX_MONITOR_ID,  # 9
]


def setup_n2c_mux(bearer: Bearer) -> tuple[Multiplexer, dict[int, MiniProtocolChannel]]:
    """Create the N2C mux of an agreed connection and its responder channels.

    The node is always the responder of a local connection. The mux runs
    the four node-to-client mini-protocols, each ``StartOnDemand`` with
    ``maximumIngressQueue = 0xffffffff`` (no limit here, ``0``)
    (``nodeToClientProtocols`` and ``maximumMiniProtocolLimits``,
    cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-200); the
    handshake has already run on the bearer.

    Haskell: ``newMux`` with ``mkMiniProtocolInfos`` of the agreed application
    (ouroboros-network framework/lib/Ouroboros/Network/ConnectionHandler.hs:455-474).

    Args:
        bearer: The Unix socket bearer for this connection.

    Returns:
        The mux, ready to ``run()``, and its channels by mini-protocol number.
    """
    mux = Multiplexer(bearer, is_initiator=False)
    channels = {proto_id: mux.add_protocol(proto_id) for proto_id in N2C_PROTOCOL_IDS}
    return mux, channels


def _sock_addr(peername: Any) -> PeerAddress | None:
    """The connection's remote address (``remoteAddress connId``), or ``None``."""
    try:
        return PeerAddress.from_socket(peername[0], peername[1])
    except TypeError, IndexError, ValueError:
        return None


async def _wait_mux_or_shutdown(
    mux_task: asyncio.Task[None],
    shutdown_event: asyncio.Event,
    failed: asyncio.Event | None = None,
) -> None:
    """Wait until the connection's mux ends, a mini-protocol fails, or the node shuts down.

    ``failed`` is set by ``run_miniprotocol`` when a mini-protocol of the
    connection throws; Haskell's mux then stops and the connection closes
    (network-mux ``Network/Mux.hs:614-621``).

    The waiters on the node-long ``shutdown_event`` and on ``failed`` are
    cancelled on the way out. Left pending, one waiter per connection piled
    up for the life of the node: a relay that reconnected after every
    rejected intersection leaked one task per retry (LIVE-6).
    """
    waiters = [asyncio.create_task(shutdown_event.wait(), name="conn-shutdown-wait")]
    if failed is not None:
        waiters.append(asyncio.create_task(failed.wait(), name="conn-failed-wait"))
    try:
        await asyncio.wait([mux_task, *waiters], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for w in waiters:
            w.cancel()


async def run_n2n_server(
    host: str,
    port: int,
    network_magic: int,
    node_kernel: Any,
    mempool: Any,
    shutdown_event: asyncio.Event,
    chain_db: Any = None,
    *,
    peer_sharing: bool = True,
    peer_sharing_api: Any = None,
    inbound_peers: Any = None,
) -> None:
    """Run the TCP listener for inbound N2N peer connections.

    For each incoming connection (Haskell: ``inboundConnectionHandler``,
    ouroboros-network f4bf3dd0,
    ``framework/lib/Ouroboros/Network/ConnectionHandler.hs:427-479``):

    1. the handshake runs on the bearer, before any mux exists
       (``runHandshakeServer`` with the node-to-node arguments:
       ``nodeToNodeHandshakeCodec``, ``acceptableVersion``, ``queryVersion``
       and ``timeLimitsHandshake``, 10 s in ``StPropose``;
       :func:`~vibe.cardano.network.handshake.server.run_n2n_handshake_server`
       over the node's V14/V15 table,
       :func:`~vibe.cardano.network.handshake.node_to_node_versions.node_to_node_versions`);
    2. on an agreed version the mux is built from the negotiated protocol set
       only (``mkMiniProtocolInfos Inbound``, ConnectionHandler.hs:455-458;
       :func:`~vibe.cardano.network.node_to_node.node_to_node_protocols`), so
       mini-protocol 0 is not in it and an SDU on 0 is
       ``UnknownMiniProtocol``; then the responders (and, on a duplex
       connection, the initiators) run until disconnect or shutdown;
    3. a version query (the agreed data have ``query`` set) is answered with
       ``MsgQueryReply``; the handler then waits
       ``handshake_QUERY_SHUTDOWN_DELAY`` (20 s) and the socket closes
       (ConnectionHandler.hs:475-479);
    4. a refusal, a decoder failure, the size limit or the time limit ends
       the handler and the socket closes.

    Haskell ref:
        ``Ouroboros.Network.Server2.run`` -- the server side of the
        connection manager that accepts inbound connections.

    Args:
        host: Bind address.
        port: Bind port.
        network_magic: Network magic for handshake negotiation.
        shutdown_event: Set when the node is shutting down.
        peer_sharing: The node's ``PeerSharing`` setting, offered in the
            handshake. The PeerSharing responder runs on a connection only
            when the agreed value is ``PeerSharingEnabled``.
        peer_sharing_api: The node's ``PeerSharingAPI``, the same one the
            outbound connections' servers answer with: Haskell's
            ``PeerSharingAPI`` is the node kernel's, not a connection's.
            ``None`` answers from an empty public state.
        inbound_peers: The node's
            :class:`~vibe.cardano.network.inbound_governor_state.InboundDuplexPeersVar`:
            each duplex connection's remote address and agreed
            ``PeerSharing`` are registered there after the handshake and
            removed on close, as the inbound governor registers and
            unregisters the connection; the peer-selection governor reads the
            mature ones. ``None`` registers nothing.
    """
    from vibe.cardano.network.handshake import api as hs_api
    from vibe.cardano.network.handshake import server as hs_server
    from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
    from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions
    from vibe.cardano.network.handshake_protocol import peer_sharing_enabled

    offered = PeerSharing.ENABLED if peer_sharing else PeerSharing.DISABLED
    # daApplicationInitiatorResponderMode: the inbound side runs the table as
    # it is (forkConnectionHandler id, ConnectionManager/Core.hs:871).
    versions = node_to_node_versions(
        network_magic, lambda _v, agreed: agreed, peer_sharing=offered
    )

    def answer(data: bytes) -> hs_server.HandshakeServerRun:
        return hs_server.run_n2n_handshake_server(data, versions)

    # The connection handlers, cancelled and awaited when the listener stops.
    conn_tasks: set[asyncio.Task[Any]] = set()

    async def handle_connection(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            conn_tasks.add(task)
        peer_info = writer.get_extra_info("peername")
        logger.info(
            "Peer %s connected (inbound)",
            peer_info,
            extra={"event": "peer.inbound", "peer": str(peer_info)},
        )

        # Disable Nagle for low-latency segment delivery
        sock = writer.transport.get_extra_info("socket")
        if sock is not None:
            import socket

            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        bearer = Bearer(reader, writer)
        mux: Multiplexer | None = None
        mux_task: asyncio.Task[None] | None = None
        stop = asyncio.Event()
        # Set when a mini-protocol fails; the connection is then torn down.
        failed = asyncio.Event()
        # The remote address registered with the inbound duplex peers.
        registered = None
        # The connection's mini-protocol tasks, awaited when it closes (the
        # mux's threads end with the mux, network-mux Mux.hs:607-660).
        protocol_tasks: list[asyncio.Task[None]] = []

        try:
            run = await hs_server.run_handshake_server_on_bearer(
                bearer, answer, time_limit=hs_api.SHORT_WAIT_S
            )
            outcome = run.outcome
            if isinstance(outcome, hs_api.HandshakeQueryResult):
                logger.info(
                    "Peer %s: N2N handshake version query answered",
                    peer_info,
                    extra={"event": "peer.handshake.query", "peer": str(peer_info)},
                )
                # Wait 20 s for the client to read the reply and close
                # (handshake_QUERY_SHUTDOWN_DELAY, Protocol/Handshake.hs:279-283);
                # a node shutdown kills the handler sooner.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        shutdown_event.wait(), hs_server.HANDSHAKE_QUERY_SHUTDOWN_DELAY_S
                    )
                return
            if not isinstance(outcome, hs_api.HandshakeNegotiationResult):
                logger.info(
                    "N2N inbound %s: handshake failed: %s",
                    peer_info,
                    outcome,
                    extra={"event": "peer.handshake.failed", "peer": str(peer_info)},
                )
                return
            agreed = outcome.version_data
            # The mux exists only now, with the negotiated protocol set
            # (ConnectionHandler.hs:455-458): every protocol and direction with
            # Haskell's ingress budget, no handshake channel. Peer sharing only
            # when the agreed value is PeerSharingEnabled, so an SDU on
            # protocol 10 otherwise is UnknownMiniProtocol; on an
            # initiator-only connection only the responder directions
            # (Unidirectional). Registered before the mux reads its first SDU.
            mux = Multiplexer(bearer, is_initiator=False)
            ps_enabled = peer_sharing_enabled(agreed)
            duplex = not agreed.initiator_only_diffusion_mode
            init_channels, resp_channels = register_node_to_node_protocols(
                mux,
                node_to_node_protocols(DEFAULT_MINI_PROTOCOL_PARAMETERS, peer_sharing=ps_enabled),
                outbound=False,
                duplex=duplex,
            )
            mux_task = asyncio.create_task(mux.run(), name=f"mux-inbound-{peer_info}")
            # The inbound governor's registration of a Duplex connection:
            # its remote address joins freshDuplexPeers.
            if duplex and inbound_peers is not None:
                registered = _sock_addr(peer_info)
                if registered is not None:
                    inbound_peers.register_duplex(
                        registered, agreed.peer_sharing, time.monotonic()
                    )
            logger.info(
                "Peer %s handshake accepted (inbound, v%d)",
                peer_info,
                outcome.version_number,
                extra={
                    "event": "peer.handshake",
                    "peer": str(peer_info),
                    "direction": "inbound",
                    "version": int(outcome.version_number),
                },
            )

            # Launch responder bundle (chain-sync server, block-fetch server,
            # keep-alive server, tx-submission server, and the peer-sharing
            # server only when the handshake agreed PeerSharingEnabled).
            protocol_tasks += await launch_responder_bundle(
                resp_channels,
                chain_db,
                mempool,
                stop,
                peer_info=str(peer_info),
                peer_sharing_api=peer_sharing_api,
                peer_sharing=ps_enabled,
                failed=failed,
            )

            # Launch initiator bundle (the keep-alive client; tx-submission
            # runs on the connections vibe dials, M7.7.11b).
            # Provides initiator-direction traffic so Haskell's inbound governor
            # keeps the connection warm instead of demoting to Cold after 5s.
            # An initiator-only remote runs no responders, so on an agreed
            # InitiatorOnlyDiffusionMode connection we start no initiators
            # (Haskell: min diffusionMode, NodeToNode/Version.hs:136).
            if duplex:
                protocol_tasks += await launch_initiator_bundle(
                    init_channels, stop, peer_info=str(peer_info), failed=failed
                )

            # Wait for mux to end (peer disconnect), a mini-protocol to
            # fail, or shutdown.
            await _wait_mux_or_shutdown(mux_task, shutdown_event, failed)

        except (
            ConnectionError,
            asyncio.IncompleteReadError,
            BearerClosedError,
            MuxClosedError,
        ) as exc:
            logger.info("N2N inbound %s: %s (%s)", peer_info, exc, type(exc).__name__)
        except Exception as exc:
            logger.debug("N2N inbound %s ended: %s", peer_info, exc)
        finally:
            if registered is not None:
                inbound_peers.unregister_connection(registered)
            stop.set()
            for t in protocol_tasks:
                t.cancel()
            if protocol_tasks:
                await asyncio.gather(*protocol_tasks, return_exceptions=True)
            if mux is not None:
                await mux.close()
            if mux_task is not None and not mux_task.done():
                mux_task.cancel()
                try:
                    await mux_task
                except asyncio.CancelledError, Exception:
                    pass
            elif mux_task is not None and not mux_task.cancelled():
                # The mux failed (a mux error, or a responder run that threw:
                # MiniProtocolException, network-mux Mux.hs:614-621).
                exc = mux_task.exception()
                if exc is not None:
                    logger.info(
                        "N2N inbound %s: mux failed: %s (%s)", peer_info, exc, type(exc).__name__
                    )
            await bearer.close()
            if task is not None:
                conn_tasks.discard(task)

    try:
        server = await asyncio.start_server(handle_connection, host, port)
        addrs = [s.getsockname() for s in server.sockets]
        logger.info(
            "N2N server listening on %s",
            addrs,
            extra={"event": "server.n2n.listening", "addresses": str(addrs)},
        )

        await shutdown_event.wait()
    except asyncio.CancelledError:
        pass
    finally:
        if "server" in locals():
            server.close()
        # Every connection handler is cancelled and awaited before the listener
        # returns, so none is left pending when the serve thread's loop closes.
        pending = list(conn_tasks)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if "server" in locals():
            await server.wait_closed()


async def _n2c_responder(channel: MiniProtocolChannel, run_once: Any, name: str) -> None:
    """Run one N2C responder, again each time it returns; a throw fails the connection.

    Haskell: the local inbound governor (ouroboros-network
    lib/Ouroboros/Network/Diffusion.hs:403-420) runs each responder with
    ``runResponder`` (framework/lib/Ouroboros/Network/InboundGovernor.hs:793-827),
    ``runMiniProtocol`` on the mux, whose job runs in the mux's job pool
    (network-mux/src/Network/Mux.hs:280-290, 321-396):
    :meth:`~vibe.core.multiplexer.MiniProtocolChannel.run_mini_protocol`.
    ``run_once()`` returns the run's result and the bytes its driver read
    past ``MsgDone`` (``runPeer``'s ``Maybe bytes``). A run that returns is a
    clean exit (``TraceCleanExit``): its job pushes those bytes back to the
    channel's ingress queue (``pushBackIngressQueue``, Mux.hs:390-393), the
    connection carries on, and the inbound governor restarts the responder
    (``MiniProtocolTerminated`` with ``Right ()``, InboundGovernor.hs:458-470),
    so the next run starts on the pushed-back bytes at once: ``81 03 ff ff``
    on local tx-submission is ``MsgDone`` and then a run that fails on
    ``ff``. A run that throws (``MiniProtocolException``) fails the mux, so
    the mux, the socket and every other mini-protocol of the connection end;
    the exception also comes back through the completion and leaves the
    connection's :class:`asyncio.TaskGroup`.

    A closed channel or bearer, or a run the mux shut down, means the mux has
    already ended (the client closed, or the mux failed and is reported by
    its own task), so it is not a second failure.
    """

    async def action(_channel: MiniProtocolChannel) -> tuple[Any, bytes | None]:
        return await run_once()

    while True:
        try:
            await channel.run_mini_protocol(action).wait()
        except MuxClosedError, BearerClosedError:
            return
        logger.debug("N2C %s terminated cleanly, restarting", name)
        # A restart on pushed-back bytes starts at once; yield anyway so a run
        # that returns at once cannot starve the event loop.
        await asyncio.sleep(0)


def _trace_local_tx_submission(ev: Any) -> None:
    """The node's ``localTxSubmissionServerTracer`` (``TraceLocalTxSubmissionServerEvent``), at debug level."""
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug("LocalTxSubmissionServer %r", ev)


async def _ready(value: Any) -> Any:
    """``pure value``: the peer's ``m (LocalTxSubmissionServer ...)``."""
    return value


async def run_local_tx_submission_server(
    channel: Any,
    mempool: Any,
    *,
    codec: Any = None,
    tracer: Any = _trace_local_tx_submission,
) -> tuple[Any, bytes | None]:
    """``aTxSubmissionServer`` over the node's mempool: one run of N2C mini-protocol 6.

    Haskell (ouroboros-consensus 88ae3dbc,
    ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToClient.hs):
    ``aTxSubmissionServer`` (:455-465), ``runPeer tracer cTxSubmissionCodec
    channel (localTxSubmissionServerPeer (pure hTxSubmissionServer))``, with
    ``hTxSubmissionServer = localTxSubmissionServer tracer getMempool``
    (``mkHandlers``, :132-141), registered as ``localTxSubmissionProtocol``
    of the ``responder`` (:499-520).

    ``codec`` defaults to the node's ``cTxSubmissionCodec`` at
    ``CardanoNodeToClientVersion19``,
    :func:`vibe.cardano.mempool.node_ledger.node_codec_local_tx_submission`
    (the production ``GenTx`` decoder; ``MsgRejectTx`` carries Haskell's
    ``ApplyTxErr`` bytes, and only a tx the ledger cannot judge yet gets no
    reply). The node passes the codec of the agreed version
    (:func:`_n2c_responders`); tests inject another. Each run has its own registry for
    the thread a blocking ``addLocalTxs`` runs in (``vibe.cardano.consensus.
    miniprotocol.local_tx_submission.server``); it closes when the run ends.
    ``runPeer``'s ``TraceSendRecv`` is not ported, as for local tx-monitor.

    Returns:
        ``runPeer``'s result: the server's ``MsgDone`` result and the bytes
        received after ``MsgDone`` (``Maybe bytes``), which the mux pushes
        back for the next run (:func:`_n2c_responder`).

    Raises:
        DecoderFailure: the client's bytes are not a message of ``StIdle``
            (a wrong head at once; a ``GenTx`` that does not decode).
        MempoolFailClosedNoReply: the mempool refused a tx the ledger cannot
            judge yet (``MempoolFailClosed``).
    """
    from vibe.cardano.consensus.miniprotocol.local_tx_submission.server import (
        local_tx_submission_server,
    )
    from vibe.cardano.mempool.node_ledger import node_codec_local_tx_submission
    from vibe.cardano.network.node_to_client.local_tx_submission import server as lts_server
    from vibe.core.resource_registry import with_registry

    if codec is None:
        codec = node_codec_local_tx_submission()
    with with_registry() as registry:
        return await lts_server.local_tx_submission_server_peer(
            codec,
            channel,
            _ready(local_tx_submission_server(tracer, mempool, registry)),
        )


def _n2c_responders(
    channels: dict[int, MiniProtocolChannel],
    chain_db: Any,
    mempool: Any,
    top_level_config: Any = None,
    version: Any = None,
    block_version: Any = None,
) -> list[tuple[str, MiniProtocolChannel, Any]]:
    """The N2C responders of one connection, as ``(name, channel, run_once)``.

    ``run_once()`` makes a fresh run of the responder (a coroutine) that
    returns the run's result and its trailing bytes; it is called again each
    time a run returns (:func:`_n2c_responder`).

    The four node-to-client mini-protocols (``nodeToClientProtocols``,
    cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-189), as
    ``responder version versionData Apps{..}`` registers them
    (ouroboros-consensus-diffusion Ouroboros/Consensus/Network/NodeToClient.hs:499-520).
    ``version`` and ``block_version`` are the agreed ``NodeToClientVersion``
    and its ``BlockNodeToClientVersion`` (Node.hs:795-802); they pick the codecs.
    All four are the M7 ports: local chain-sync (m7.8.14b, registered since
    M7.6.9d), local tx-submission (m7.8.10b), local state-query (m7.8.12c,
    over the ported ChainDB since M7.6.9d) and local tx-monitor (m7.8.11a).
    The node always passes the ChainDB, its ``TopLevelConfig`` and the
    mempool (``run._run_serve_thread``); a listener test that leaves one out
    runs without the responders that need it.
    """
    from vibe.cardano.network.node_to_client.local_chain_sync.server import (
        run_local_chain_sync_server,
    )
    from vibe.cardano.network.node_to_client.local_tx_monitor import server as ltm_server
    from vibe.core.resource_registry import with_registry

    responders: list[tuple[str, MiniProtocolChannel, Any]] = []

    # Local chain-sync server (protocol 5): aChainSyncServer over the ChainDB
    # (NodeToClient.hs:438-453), a SelectedChain follower of serialised
    # blocks per run, closed however the run ends.
    if chain_db is not None:

        async def _local_chain_sync() -> tuple[None, bytes | None]:
            return None, await run_local_chain_sync_server(chain_db, channels[CHAIN_SYNC_N2C_ID])

        responders.append(("n2c-local-chainsync", channels[CHAIN_SYNC_N2C_ID], _local_chain_sync))
    else:
        logger.warning("N2C local chain-sync: skipped (no ChainDB available)")

    # Local tx-submission server (protocol 6): aTxSubmissionServer over the
    # node's mempool (NodeToClient.hs:455-465), with cTxSubmissionCodec at the
    # agreed block version (``encodeNodeToClient ccfg version``,
    # NodeToClient.hs:209-213, 242): MsgRejectTx carries the ApplyTxErr encoded
    # at it. In production the node always passes a mempool (run.py); without
    # one (tests of the listener alone) the responder is skipped, as local
    # tx-monitor is.
    if mempool is not None:
        from vibe.cardano.mempool.node_ledger import node_codec_local_tx_submission

        lts_codec = node_codec_local_tx_submission(block_version)
        responders.append(
            (
                "n2c-local-txsubmission",
                channels[LOCAL_TX_SUBMISSION_ID],
                lambda: run_local_tx_submission_server(
                    channels[LOCAL_TX_SUBMISSION_ID], mempool, codec=lts_codec
                ),
            )
        )
    else:
        logger.warning("N2C local tx-submission: skipped (no mempool available)")

    # Local state-query server (protocol 7): aStateQueryServer, ``withRegistry
    # $ \rr -> Stateful.runPeer cStateQueryCodec channel StateIdle
    # (localStateQueryServerPeer (hStateQueryServer rr))`` with
    # ``hStateQueryServer rr = localStateQueryServer (ExtLedgerCfg cfg) $
    # \target -> ChainDB.allocInRegistryReadOnlyForkerAtPoint getChainDB target rr``
    # (NodeToClient.hs:142-144, 215-223, 467-479). Each run (the responder is
    # restarted after MsgDone) has its own registry, which closes a forker still
    # acquired when the run ends. The node always passes its TopLevelConfig and
    # the ChainDB (Node.hs:713-717); a listener test without them runs no
    # responder on protocol 7, as one without a mempool runs none on 6 and 9.
    lsq_channel = channels[LOCAL_STATE_QUERY_ID]
    if top_level_config is not None and chain_db is not None:
        from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg
        from vibe.cardano.consensus.miniprotocol.local_state_query.codec import (
            default_codec_local_state_query,
        )
        from vibe.cardano.consensus.miniprotocol.local_state_query.server import (
            chain_db_get_view,
            local_state_query_server,
        )
        from vibe.cardano.network.node_to_client.local_state_query.server import (
            run_local_state_query_server_peer,
        )

        lsq_codec = default_codec_local_state_query(block_version, version)
        ext_cfg = ExtLedgerCfg(top_level_config)

        async def _local_state_query() -> tuple[Any, bytes | None]:
            with with_registry() as rr:
                server = local_state_query_server(ext_cfg, chain_db_get_view(chain_db, rr), rr)
                return await run_local_state_query_server_peer(server, lsq_codec, lsq_channel)

        responders.append(("n2c-local-statequery", lsq_channel, _local_state_query))

    # Local tx-monitor server (protocol 9): aTxMonitorServer, ``runPeer
    # cTxMonitorCodec channel (localTxMonitorServerPeer (localTxMonitorServer
    # getMempool))`` (ouroboros-consensus-diffusion
    # Ouroboros/Consensus/Network/NodeToClient.hs:145-147, 224-233, 481-491).
    # Each run has its own registry for the threads a waiting acquire runs
    # in; it closes when the run ends. In production the node always passes a
    # mempool (run.py); without one (tests of the listener alone) the
    # responder is skipped, as local tx-submission is (and chain-sync without
    # its ChainDB).
    if mempool is not None:
        from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
            CARDANO_NODE_TO_CLIENT_VERSION_19,
        )
        from vibe.cardano.consensus.miniprotocol.local_tx_monitor.codec import (
            default_codec_local_tx_monitor,
        )
        from vibe.cardano.consensus.miniprotocol.local_tx_monitor.server import (
            local_tx_monitor_server,
        )

        async def _local_tx_monitor() -> tuple[Any, bytes | None]:
            with with_registry() as registry:
                return await ltm_server.local_tx_monitor_server_peer(
                    default_codec_local_tx_monitor(CARDANO_NODE_TO_CLIENT_VERSION_19),
                    channels[LOCAL_TX_MONITOR_ID],
                    # The dictionary the mempool was opened with: txForgetValidated
                    # and Measure.zero of the block's TxMeasure.
                    local_tx_monitor_server(mempool, registry, mempool.mp_env.mp_env_instances),
                )

        responders.append(
            ("n2c-local-txmonitor", channels[LOCAL_TX_MONITOR_ID], _local_tx_monitor)
        )
    else:
        logger.warning("N2C local tx-monitor: skipped (no mempool available)")
    return responders


async def _run_n2c_mux(
    bearer: Bearer,
    chain_db: Any,
    mempool: Any,
    top_level_config: Any = None,
    version: Any = None,
    block_version: Any = None,
) -> None:
    """Run the mux of an agreed N2C connection until it ends or fails.

    Haskell: ``Mx.run mux bearer`` (ConnectionHandler.hs:470-474) with the
    mini-protocol jobs under the mux monitor (network-mux/src/Network/Mux.hs:607-660).
    Each responder run is a job of the mux's pool (``withJobPool``,
    Mux.hs:280-290); the restart loops (:func:`_n2c_responder`) and the mux
    run in one :class:`asyncio.TaskGroup`. The client closing ends the mux,
    which cancels the runs, and the loops are then stopped; a mux error or a
    run that throws fails the mux, so the group, which cancels the rest.
    Either way the mux is closed here and the bearer with it.
    """
    mux, channels = setup_n2c_mux(bearer)
    try:
        async with asyncio.TaskGroup() as tg:
            mux_task = tg.create_task(mux.run(), name="n2c-mux")
            protocols = [
                tg.create_task(_n2c_responder(channel, run_once, name), name=name)
                for name, channel, run_once in _n2c_responders(
                    channels, chain_db, mempool, top_level_config, version, block_version
                )
            ]
            await asyncio.wait([mux_task])
            # The client closed the connection: nothing is left to serve.
            for task in protocols:
                task.cancel()
    finally:
        await mux.close()


async def run_n2c_server(
    socket_path: str,
    network_magic: int,
    chain_db: Any,
    mempool: Any,
    shutdown_event: asyncio.Event,
    *,
    top_level_config: Any = None,
) -> None:
    """Run the Unix socket listener for N2C local client connections.

    Each connection is handled as the Haskell connection handler handles an
    inbound one (``makeConnectionHandler``, ouroboros-network f4bf3dd0,
    framework/lib/Ouroboros/Network/ConnectionHandler.hs:415-479):

    1. the handshake runs on the bearer, before any mux exists
       (``runHandshakeServer`` with the node-to-client arguments: the bit-15
       codec, ``acceptableVersion``, ``queryVersion`` and no time limits,
       cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100), against the
       node's table ``local_responder_versions`` (``NodeToClientV_23`` with
       ``CardanoNodeToClientVersion19``, ouroboros-consensus 88ae3dbc
       ``Ouroboros/Consensus/Node.hs:795-802``);
    2. by its outcome (ConnectionHandler.hs:443-479):

       * a refusal, a proposal that does not decode, or one past the byte
         limit: the handler returns and the socket closes (with the
         ``MsgRefuse`` written first, for a refusal);
       * a version query: ``MsgQueryReply`` is written and the socket closes
         at once: the connection manager ends a query connection
         (``HandshakeConnectionQuery``, ConnectionManager/Core.hs:903-905) and
         the server closes the socket of a ``Disconnected`` one
         (``Server.hs:241-248``) while the handler thread still sleeps
         ``handshake_QUERY_SHUTDOWN_DELAY`` (ConnectionHandler.hs:475-479);
       * an agreed version: the mux runs the four N2C mini-protocols until
         the client closes or the mux fails; a mini-protocol that throws
         fails the mux and closes the socket (network-mux Mux.hs:614-621),
         and one that returns is restarted (InboundGovernor.hs:458-470).

    The agreed ``NodeToClientVersion`` and its block version are the
    handshake's application (``NTC.responder version versionData $ ntcApps
    blockVersion version``, Node.hs:795-802): they pick each mini-protocol's
    codec (``NTC.defaultCodecs codecConfig blockVersion networkVersion``,
    Node.hs:713-717).

    Every connection is one task tracked here; on shutdown the listener
    stops accepting and cancels them.

    Args:
        socket_path: Path to the Unix domain socket.
        network_magic: Network magic for handshake negotiation.
        chain_db: The ChainDB (``getChainDB``): local chain-sync, and the
            read-only forkers local state-query acquires.
        mempool: The mempool (for local tx-submission and tx-monitor).
        shutdown_event: Set when the node is shutting down.
        top_level_config: The node's ``TopLevelConfig`` (``pInfoConfig``,
            ``NodeKernelArgs{cfg}``, NodeToClient.hs:132-148), which local
            state-query answers with. The node passes it with the ChainDB
            (``mkNodeToClientApps nodeKernelArgs nodeKernel``, Node.hs:712-717);
            without either (a listener test) no state-query responder runs.
    """
    from vibe.cardano.network.handshake import server as hs_server
    from vibe.cardano.network.handshake.api import (
        HandshakeError,
        HandshakeNegotiationResult,
        HandshakeQueryResult,
    )
    from vibe.cardano.network.node_to_client.versions import (
        CARDANO_NODE_TO_CLIENT_VERSION_19,
        local_responder_versions,
    )

    def agreed_application(version: Any, block: Any, _data: Any) -> tuple[Any, Any]:
        # The application of an agreed version: the network version and its
        # block version (``ntcApps blockVersion version``, Node.hs:795-802).
        return version, block

    def block_version_name(block: Any) -> str:
        if block == CARDANO_NODE_TO_CLIENT_VERSION_19:
            return "CardanoNodeToClientVersion19"
        return repr(block)

    versions = local_responder_versions(network_magic, agreed_application)
    connections: set[asyncio.Task[Any]] = set()

    def answer(data: bytes) -> hs_server.HandshakeServerRun:
        return hs_server.run_n2c_handshake_server(data, versions)

    async def handle_connection(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            connections.add(task)
        logger.info(
            "N2C client connected via %s",
            socket_path,
            extra={"event": "n2c.connected", "socket": socket_path},
        )
        bearer = Bearer(reader, writer)
        try:
            run = await hs_server.run_handshake_server_on_bearer(bearer, answer)
            outcome = run.outcome
            if isinstance(outcome, HandshakeNegotiationResult):
                version, block_version = outcome.application
                logger.info(
                    "N2C handshake accepted (%s, v%d, %s, query=%s)",
                    outcome.version_number.name,
                    int(outcome.version_number),
                    block_version_name(block_version),
                    outcome.version_data.query,
                    extra={
                        "event": "n2c.handshake",
                        "version": int(outcome.version_number),
                        "query": outcome.version_data.query,
                    },
                )
                await _run_n2c_mux(
                    bearer, chain_db, mempool, top_level_config, version, block_version
                )
            elif isinstance(outcome, HandshakeQueryResult):
                logger.info(
                    "N2C handshake version query answered",
                    extra={"event": "n2c.handshake.query"},
                )
                # The socket closes now, right after MsgQueryReply (the
                # ``finally`` below). Haskell's handler writes
                # HandshakeConnectionQuery to its promise and then sleeps
                # handshake_QUERY_SHUTDOWN_DELAY (ConnectionHandler.hs:475-479),
                # but the connection manager reads the promise first and
                # returns Disconnected (terminateInboundWithErrorOrQuery,
                # ConnectionManager/Core.hs:903-905), and the server closes the
                # socket on Disconnected (Server.hs:241-248). Only the sleeping
                # thread outlives the reply, and nothing observes it.
            elif isinstance(outcome, HandshakeError):
                logger.info("N2C handshake refused: %s", outcome.reason)
            else:
                logger.info("N2C handshake failed: %s", outcome)
        except* (ConnectionError, asyncio.IncompleteReadError, BearerClosedError) as eg:
            logger.debug("N2C connection ended: %s", eg.exceptions[0])
        except* MuxError as eg:
            logger.info("N2C mux failed: %r", eg.exceptions[0])
        except* Exception as eg:
            logger.warning(
                "N2C mini-protocol failed, closing the connection: %r", eg.exceptions[0]
            )
        finally:
            await bearer.close()
            if task is not None:
                connections.discard(task)

    try:
        server = await asyncio.start_unix_server(handle_connection, socket_path)
        logger.info(
            "N2C server listening on %s",
            socket_path,
            extra={"event": "server.n2c.listening", "socket": socket_path},
        )

        await shutdown_event.wait()
    except asyncio.CancelledError:
        pass
    finally:
        if "server" in locals():
            server.close()
            for task in list(connections):
                task.cancel()
            if connections:
                await asyncio.gather(*connections, return_exceptions=True)
            await server.wait_closed()
