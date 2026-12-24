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
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.network.blockfetch.codec import BLOCK_FETCH_N2N_ID
from vibe.cardano.network.chainsync import CHAIN_SYNC_N2C_ID, CHAIN_SYNC_N2N_ID
from vibe.cardano.network.handshake.codec import HANDSHAKE_PROTOCOL_ID
from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
from vibe.cardano.network.local_statequery import LOCAL_STATE_QUERY_PROTOCOL_ID
from vibe.cardano.network.local_txmonitor import LOCAL_TX_MONITOR_ID
from vibe.cardano.network.local_txsubmission import LOCAL_TX_SUBMISSION_ID
from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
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
    "N2N_PROTOCOL_IDS",
    "N2C_PROTOCOL_IDS",
    "setup_n2n_mux",
    "setup_n2c_mux",
    "run_n2n_server",
    "run_n2c_server",
]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Miniprotocol ID constants -- collected here for the bundle builders
# ---------------------------------------------------------------------------

# N2N miniprotocol IDs (from the individual codec modules):
#   0 = Handshake
#   2 = Chain-Sync (N2N)
#   3 = Block-Fetch
#   4 = Tx-Submission (N2N)
#   8 = Keep-Alive
N2N_PROTOCOL_IDS: list[int] = [
    HANDSHAKE_PROTOCOL_ID,  # 0
    CHAIN_SYNC_N2N_ID,  # 2
    BLOCK_FETCH_N2N_ID,  # 3
    TX_SUBMISSION_N2N_ID,  # 4
    KEEP_ALIVE_PROTOCOL_ID,  # 8
]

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
    LOCAL_STATE_QUERY_PROTOCOL_ID,  # 7
    LOCAL_TX_MONITOR_ID,  # 9
]


def setup_n2n_mux(bearer: Bearer, is_initiator: bool) -> Multiplexer:
    """Create a Multiplexer with the N2N miniprotocol bundle registered.

    Args:
        bearer: The TCP bearer for this connection.
        is_initiator: True if we initiated the connection.

    Returns:
        A configured Multiplexer ready to run().
    """
    mux = Multiplexer(bearer, is_initiator=is_initiator)
    for proto_id in N2N_PROTOCOL_IDS:
        mux.add_protocol(proto_id)
    return mux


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
) -> None:
    """Run the TCP listener for inbound N2N peer connections.

    For each incoming connection:
    1. Wrap in a Bearer + Multiplexer
    2. Run handshake responder on channel 0
    3. Launch chain-sync server, keep-alive server, block-fetch server
    4. Run until disconnect or shutdown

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
    """
    from vibe.cardano.network.handshake.codec import PeerSharing
    from vibe.cardano.network.handshake_protocol import (
        HandshakeError,
        peer_sharing_enabled,
        run_handshake_server,
    )

    offered = PeerSharing.ENABLED if peer_sharing else PeerSharing.DISABLED

    conn_tasks: list[asyncio.Task[None]] = []

    async def handle_connection(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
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
        mux = Multiplexer(bearer, is_initiator=False)

        # Register dual channels for bidirectional miniprotocol support.
        # Handshake only needs the responder direction (we respond to the
        # connecting peer).  All other protocols get both initiator and
        # responder channels so Haskell's inbound governor sees
        # initiator-direction traffic (keep-alive pings, tx-sub responses)
        # and keeps the connection warm instead of demoting to Cold.
        init_channels: dict[int, MiniProtocolChannel] = {}
        resp_channels: dict[int, MiniProtocolChannel] = {}

        # Handshake -- single direction (responder only).
        resp_channels[HANDSHAKE_PROTOCOL_ID] = mux.add_protocol(HANDSHAKE_PROTOCOL_ID)

        # All other N2N protocols -- dual channels.
        from vibe.cardano.network.peersharing import PEER_SHARING_PROTOCOL_ID

        for proto_id in [
            CHAIN_SYNC_N2N_ID,
            BLOCK_FETCH_N2N_ID,
            TX_SUBMISSION_N2N_ID,
            KEEP_ALIVE_PROTOCOL_ID,
            PEER_SHARING_PROTOCOL_ID,
        ]:
            init_ch, resp_ch = mux.add_protocol_pair(proto_id)
            init_channels[proto_id] = init_ch
            resp_channels[proto_id] = resp_ch

        # Start the mux in background.
        mux_task = asyncio.create_task(mux.run(), name=f"mux-inbound-{peer_info}")
        stop = asyncio.Event()
        # Set when a mini-protocol fails; the connection is then torn down.
        failed = asyncio.Event()

        try:
            # Run handshake responder on channel 0.
            hs_channel = resp_channels[HANDSHAKE_PROTOCOL_ID]
            result = await run_handshake_server(hs_channel, network_magic, peer_sharing=offered)
            logger.info(
                "Peer %s handshake accepted (inbound, v%d)",
                peer_info,
                result.version_number,
                extra={
                    "event": "peer.handshake",
                    "peer": str(peer_info),
                    "direction": "inbound",
                    "version": result.version_number,
                },
            )

            # Launch responder bundle (chain-sync server, block-fetch server,
            # keep-alive server, tx-submission server, and the peer-sharing
            # server only when the handshake agreed PeerSharingEnabled).
            await launch_responder_bundle(
                resp_channels,
                chain_db,
                mempool,
                stop,
                peer_info=str(peer_info),
                peer_sharing=peer_sharing_enabled(result.version_data),
                failed=failed,
            )

            # Launch initiator bundle (keep-alive client, tx-submission client).
            # Provides initiator-direction traffic so Haskell's inbound governor
            # keeps the connection warm instead of demoting to Cold after 5s.
            # An initiator-only remote runs no responders, so on an agreed
            # InitiatorOnlyDiffusionMode connection we start no initiators
            # (Haskell: min diffusionMode, NodeToNode/Version.hs:136).
            if not result.version_data.initiator_only_diffusion_mode:
                await launch_initiator_bundle(
                    init_channels, stop, peer_info=str(peer_info), failed=failed
                )

            # Wait for mux to end (peer disconnect), a mini-protocol to
            # fail, or shutdown.
            await _wait_mux_or_shutdown(mux_task, shutdown_event, failed)

        except (HandshakeError, ConnectionError, MuxClosedError) as exc:
            logger.info("N2N inbound %s: %s (%s)", peer_info, exc, type(exc).__name__)
        except Exception as exc:
            logger.debug("N2N inbound %s ended: %s", peer_info, exc)
        finally:
            stop.set()
            await mux.close()
            if not mux_task.done():
                mux_task.cancel()
                try:
                    await mux_task
                except asyncio.CancelledError, Exception:
                    pass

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
            await server.wait_closed()
        for task in conn_tasks:
            if not task.done():
                task.cancel()


async def _n2c_responder(run_once: Any, name: str) -> None:
    """Run one N2C responder, again each time it returns; a throw fails the connection.

    Haskell: the mux monitor (network-mux/src/Network/Mux.hs:607-621) and the
    local inbound governor (ouroboros-network lib/Ouroboros/Network/Diffusion.hs:403-420).
    A mini-protocol that returns is a clean exit (``TraceCleanExit``): the
    connection carries on and the inbound governor restarts the responder
    (``MiniProtocolTerminated`` with ``Right ()``,
    framework/lib/Ouroboros/Network/InboundGovernor.hs:458-470), so a client
    may run the protocol again after its ``MsgDone``. One that throws
    (``MiniProtocolException``) sets the mux ``Failed`` and rethrows, so the
    mux, the socket and every other mini-protocol of the connection end. Here
    the exception leaves the connection's :class:`asyncio.TaskGroup`, which
    cancels the rest; the handler then closes the bearer.

    A closed channel or bearer means the mux has already ended (the client
    closed, or the mux failed and is reported by its own task), so it is not
    a second failure.
    """
    while True:
        try:
            await run_once()
        except MuxClosedError, BearerClosedError:
            return
        logger.debug("N2C %s terminated cleanly, restarting", name)
        # Every run first waits on its channel; yield anyway so a run that
        # returns at once cannot starve the event loop.
        await asyncio.sleep(0)


def _n2c_responders(
    channels: dict[int, MiniProtocolChannel],
    chain_db: Any,
    ledger_db: Any,
    mempool: Any,
) -> list[tuple[str, Any]]:
    """The N2C responders of one connection, as ``(name, run_once)``.

    ``run_once()`` makes a fresh run of the responder (a coroutine); it is
    called again each time a run returns (:func:`_n2c_responder`).

    The four node-to-client mini-protocols (``nodeToClientProtocols``,
    cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:147-189). The
    server bodies are the pre-M7 ones; their ports are m7.8.10 to m7.8.14.
    """
    from vibe.cardano.network.local_chainsync_protocol import create_local_chainsync_server
    from vibe.cardano.network.local_statequery_protocol import run_local_state_query_server
    from vibe.cardano.network.local_txmonitor_protocol import run_local_tx_monitor_server
    from vibe.cardano.network.local_txsubmission_protocol import run_local_tx_submission_server

    responders: list[tuple[str, Any]] = []

    # Local chain-sync server (protocol 5).
    if chain_db is not None:
        responders.append(
            (
                "n2c-local-chainsync",
                lambda: create_local_chainsync_server(channels[CHAIN_SYNC_N2C_ID], chain_db).run(),
            )
        )
    else:
        logger.warning("N2C local chain-sync: skipped (no ChainDB available)")

    # Local tx-submission server (protocol 6).
    async def _validate_and_add_tx(era_id: int, tx_bytes: bytes) -> bytes | None:
        if mempool is not None:
            try:
                await mempool.add_tx(tx_bytes)
                return None  # None = accepted
            except Exception as exc:
                return str(exc).encode()  # Error bytes = rejected
        return b"mempool not available"

    responders.append(
        (
            "n2c-local-txsubmission",
            lambda: run_local_tx_submission_server(
                channels[LOCAL_TX_SUBMISSION_ID], validate_tx=_validate_and_add_tx
            ),
        )
    )

    # Local state-query server (protocol 7).
    if ledger_db is not None:
        responders.append(
            (
                "n2c-local-statequery",
                lambda: run_local_state_query_server(
                    channels[LOCAL_STATE_QUERY_PROTOCOL_ID], ledgerdb=ledger_db
                ),
            )
        )
    else:
        logger.warning("N2C local state-query: skipped (no LedgerDB available)")

    # Local tx-monitor server (protocol 9).
    _monitor_snapshot = None
    _monitor_idx = 0

    async def _acquire_snapshot() -> int:
        nonlocal _monitor_snapshot, _monitor_idx
        if mempool is not None:
            _monitor_snapshot = await mempool.get_snapshot()
            _monitor_idx = 0
            return _monitor_snapshot.slot if _monitor_snapshot else 0
        return 0

    async def _get_next_tx() -> tuple[int, bytes] | None:
        nonlocal _monitor_idx
        if _monitor_snapshot and _monitor_idx < len(_monitor_snapshot.tickets):
            ticket = _monitor_snapshot.tickets[_monitor_idx]
            _monitor_idx += 1
            # (era index, tx): the mempool holds Conway txs only.
            return (int(CardanoEra.CONWAY), ticket.validated_tx.tx_cbor)
        return None

    async def _has_tx(tx_id: bytes) -> bool:
        if mempool is not None:
            return await mempool.has_tx(tx_id)
        return False

    async def _mempool_sizes() -> tuple[int, int, int]:
        if mempool is not None:
            return (mempool.size, mempool.total_size_bytes, mempool.capacity_bytes)
        return (0, 0, 0)

    responders.append(
        (
            "n2c-local-txmonitor",
            lambda: run_local_tx_monitor_server(
                channels[LOCAL_TX_MONITOR_ID],
                acquire_snapshot=_acquire_snapshot,
                get_next_tx=_get_next_tx,
                has_tx_in_snapshot=_has_tx,
                get_mempool_sizes=_mempool_sizes,
            ),
        )
    )
    return responders


async def _run_n2c_mux(bearer: Bearer, chain_db: Any, ledger_db: Any, mempool: Any) -> None:
    """Run the mux of an agreed N2C connection until it ends or fails.

    Haskell: ``Mx.run mux bearer`` (ConnectionHandler.hs:470-474) with the
    mini-protocol jobs under the mux monitor (network-mux/src/Network/Mux.hs:607-660).
    The mux and the responders run in one :class:`asyncio.TaskGroup`: the
    client closing ends the mux, and the responders are then stopped; a mux
    error or a responder that throws fails the group, which cancels the
    rest. Either way the mux is closed here and the bearer with it.
    A responder that returns is run again (:func:`_n2c_responder`).
    """
    mux, channels = setup_n2c_mux(bearer)
    try:
        async with asyncio.TaskGroup() as tg:
            mux_task = tg.create_task(mux.run(), name="n2c-mux")
            protocols = [
                tg.create_task(_n2c_responder(run_once, name), name=name)
                for name, run_once in _n2c_responders(channels, chain_db, ledger_db, mempool)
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
    ledger_db: Any,
    mempool: Any,
    shutdown_event: asyncio.Event,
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
       * a version query: ``MsgQueryReply`` is written, the handler waits
         ``handshake_QUERY_SHUTDOWN_DELAY`` (20 s) and the socket closes;
       * an agreed version: the mux runs the four N2C mini-protocols until
         the client closes or the mux fails; a mini-protocol that throws
         fails the mux and closes the socket (network-mux Mux.hs:614-621),
         and one that returns is restarted (InboundGovernor.hs:458-470).

    Every connection is one task tracked here; on shutdown the listener
    stops accepting and cancels them.

    Args:
        socket_path: Path to the Unix domain socket.
        network_magic: Network magic for handshake negotiation.
        chain_db: The ChainDB instance (for local chain-sync).
        ledger_db: The LedgerDB instance (for local state-query).
        mempool: The mempool (for local tx-submission and tx-monitor).
        shutdown_event: Set when the node is shutting down.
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

    def block_version_name(_version: Any, block: Any, _data: Any) -> str:
        # The application of an agreed version, here only its block version
        # for the log (``ntcApps blockVersion``, Ouroboros/Consensus/Node.hs:795-802).
        if block == CARDANO_NODE_TO_CLIENT_VERSION_19:
            return "CardanoNodeToClientVersion19"
        return repr(block)

    versions = local_responder_versions(network_magic, block_version_name)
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
                logger.info(
                    "N2C handshake accepted (%s, v%d, %s, query=%s)",
                    outcome.version_number.name,
                    int(outcome.version_number),
                    outcome.application,
                    outcome.version_data.query,
                    extra={
                        "event": "n2c.handshake",
                        "version": int(outcome.version_number),
                        "query": outcome.version_data.query,
                    },
                )
                await _run_n2c_mux(bearer, chain_db, ledger_db, mempool)
            elif isinstance(outcome, HandshakeQueryResult):
                logger.info(
                    "N2C handshake version query answered",
                    extra={"event": "n2c.handshake.query"},
                )
                # Wait for the client to read the reply and close (ConnectionHandler.hs:478-479).
                await asyncio.sleep(hs_server.HANDSHAKE_QUERY_SHUTDOWN_DELAY_S)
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
