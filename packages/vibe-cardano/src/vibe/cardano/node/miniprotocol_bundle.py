"""Shared miniprotocol bundle launchers for N2N connections.

Extracts the common pattern of launching responder-side and initiator-side
miniprotocol tasks into reusable functions. ``inbound_server.py`` runs both
on an inbound connection; ``static_peers.py`` runs the responder bundle on an
outbound duplex connection (its initiator apps are
``n2n_connection.InitiatorConnection``'s).

Haskell reference (ouroboros-network f4bf3dd0):
    Ouroboros.Network.InboundGovernor -- the start and restart of a
        connection's responders (``runResponder``, InboundGovernor.hs:338-370,
        433-475, 793-827), on demand through the mux
        (``runMiniProtocolSTM``, network-mux Network/Mux.hs:930-990)
    Cardano.Network.NodeToNode -- the miniprotocol bundle
        (``nodeToNodeProtocols``, NodeToNode.hs:250-335)
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from vibe.cardano.network.chainsync_protocol import DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT
from vibe.cardano.network.keepalive import KEEP_ALIVE_TIME_LIMITS
from vibe.cardano.network.txsubmission.inbound_v1 import DEFAULT_TX_SUBMISSION_INIT_DELAY

__all__ = [
    "launch_responder_bundle",
    "launch_initiator_bundle",
    "run_miniprotocol",
]

logger = logging.getLogger(__name__)


async def run_miniprotocol(
    coro: Any, name: str, peer_info: str, *, role: str, failed: asyncio.Event | None = None
) -> None:
    """Run one mini-protocol of a connection; if it fails, end the connection.

    Haskell: the mux's monitor (ouroboros-network f4bf3dd0,
    ``network-mux/src/Network/Mux.hs:607-621``). A mini-protocol that returns
    is a clean exit (``TraceCleanExit``) and the connection carries on. One
    that throws (``MiniProtocolException``) sets the mux ``Failed`` and
    rethrows, which stops the mux and so the whole connection, bearer and
    every other mini-protocol with it, whatever the exception: the driver's
    ``DecoderFailure``, ``ExceededSizeLimit`` and ``ExceededTimeLimit``
    (``Driver/Limits.hs:139-141``), a protocol error, or any other. The
    responders and the clients run directly under ``runPeerWithLimits*``
    (ouroboros-consensus 88ae3dbc,
    ``Ouroboros/Consensus/Network/NodeToNode.hs:835-971``), so their
    exceptions reach the mux; the inbound governor restarts only a responder
    that returned (``InboundGovernor.hs:433-475``). The peer governor then
    reconnects or not, as for any closed connection.

    Here a failure sets ``failed``, the connection's failure event. The
    owner of the connection (``inbound_server``, ``static_peers``) waits on
    it together with the mux and tears the whole connection down when it is
    set, as for a closed bearer; the static-peer connector then redials
    after its delay. A closed channel or bearer means the connection is already
    ending, and cancellation means its owner is tearing it down; neither
    sets ``failed``.

    Args:
        coro: The mini-protocol run.
        name: The mini-protocol, for log messages.
        peer_info: The peer, for log messages.
        role: ``"Responder"`` or ``"Initiator"``, for log messages.
        failed: The connection's failure event, or ``None`` to only log.
    """
    from vibe.core.multiplexer import BearerClosedError, MuxClosedError

    try:
        await coro
    except MuxClosedError, BearerClosedError:
        logger.debug("%s %s: %s channel closed", role, peer_info, name)
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        logger.warning(
            "%s %s: %s error, closing the connection: %s: %s",
            role,
            peer_info,
            name,
            type(exc).__name__,
            exc,
        )
        if failed is not None:
            failed.set()


async def launch_responder_bundle(
    channels: dict[int, Any],
    chain_db: Any,
    mempool: Any,
    stop_event: asyncio.Event,
    peer_info: str = "",
    *,
    peer_sharing_api: Any = None,
    peer_sharing: bool = False,
    failed: asyncio.Event | None = None,
    tx_submission_init_delay: float | None = DEFAULT_TX_SUBMISSION_INIT_DELAY,
    chain_sync_idle_timeout: float | None = DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT,
    keep_alive_time_limits: Any = KEEP_ALIVE_TIME_LIMITS,
) -> list[asyncio.Task[None]]:
    """Run the responders of an N2N connection, each started on demand.

    Haskell: the inbound governor's start of a connection's responders
    (ouroboros-network f4bf3dd0,
    ``framework/lib/Ouroboros/Network/InboundGovernor.hs:338-370``) and its
    restart of one that returned (:433-475), both through ``runResponder``
    (:793-827), which is ``runMiniProtocolSTM`` on the responder direction
    (network-mux ``Network/Mux.hs:930-990``). Each responder starts by its
    ``miniProtocolStart`` (framework ``Ouroboros/Network/Mux.hs:314-317``):
    chain-sync, block-fetch, tx-submission and peer sharing
    ``StartOnDemand``, keep-alive ``StartOnDemandAny`` (cardano-diffusion
    ``Cardano/Network/NodeToNode.hs:262-330``). Here every responder task
    loops over
    :meth:`~vibe.core.multiplexer.MiniProtocolChannel.run_mini_protocol`,
    each run a job of the connection's mux (``miniProtocolJob`` in the mux's
    ``withJobPool``, network-mux ``Network/Mux.hs:280-290, 321-396``), so
    the mux owns the runs and cancels them when it stops or fails:

    * the run, and so its ``runPeerWithLimits`` time limits, begins only
      once the peer's first SDU for that protocol is queued (the mux
      monitor's ``EventStartOnDemand``, Mux.hs:747-765); keep-alive also
      when any ``StartOnDemand`` responder of the connection starts
      (:757-763, ``EventStartOnDemandAny`` :767-770). An idle responder runs
      no timer: a duplex connection whose remote runs no chain-sync client
      is not closed by chain-sync's 3373 s ``StIdle`` limit;
    * chain-sync opens its follower inside the run, as ``aChainSyncServer``
      does inside the responder thread (ouroboros-consensus 88ae3dbc,
      ``Ouroboros/Consensus/Network/NodeToNode.hs:858-880``,
      ``bracketWithPrivateRegistry``), so an idle connection holds none;
    * a run that returns cleanly (the peer sent ``MsgDone``) has the bytes
      its driver read past ``MsgDone`` pushed back to the channel's ingress
      queue (``pushBackIngressQueue``, Mux.hs:390-393) and is started on
      demand again on the same channel (``Right ()``,
      ``TrResponderRestarted``), so those bytes start the next run at once.
      An exception fails the mux, which ends the connection, and reaches
      :func:`run_miniprotocol` through the run's completion, which sets
      ``failed`` too, as Haskell's mux does on ``Left e``.

    The channels must come from the connection's
    :class:`~vibe.core.multiplexer.Multiplexer`
    (:func:`~vibe.cardano.network.node_to_node.register_node_to_node_protocols`),
    which gives them its shared on-demand state and job pool; a channel
    built on its own starts only on its own data, and its runs fail only
    their own completion.

    Args:
        channels: ``dict[int, MiniProtocolChannel]`` mapping protocol_id to channel.
        chain_db: The node's ported ChainDB (``vibe.cardano.storage.chain_db``),
            or None to skip chain-sync and block-fetch.
        mempool: The node's mempool (``vibe.cardano.mempool.init.MempoolImpl``),
            or None to skip tx-submission. Building the server's reader and
            writer does not touch it.
        stop_event: Signalled on connection teardown.
        peer_info: Human-readable peer identifier for log messages.
        peer_sharing_api: The node's
            :class:`~vibe.cardano.network.peersharing_protocol.PeerSharingAPI`,
            one for every connection, inbound and outbound (``mkHandlers``
            sets ``hPeerSharingServer`` to ``peerSharingServer
            getPeerSharingAPI`` for every version and peer,
            ouroboros-consensus Network/NodeToNode.hs:272-411). ``None`` answers
            from an empty public state, as a node whose governor has not
            published yet does.
        peer_sharing: Whether the handshake agreed ``PeerSharingEnabled``
            (:func:`vibe.cardano.network.handshake_protocol.peer_sharing_enabled`).
            Haskell runs the PeerSharing responder only then (``mkApps``).
        failed: The connection's failure event, set when a responder fails
            (:func:`run_miniprotocol`); ``None`` only logs the failure.
        tx_submission_init_delay: ``TxSubmissionInitDelay`` in seconds, the
            tx-submission server's wait after ``MsgInit``; ``None`` is
            ``NoTxSubmissionInitDelay``. The default is the node's
            (``defaultTxSubmissionInitDelay``, 60 s).
        chain_sync_idle_timeout: ``ChainSyncIdleTimeout`` in seconds for the
            chain-sync server's ``StIdle`` limit; ``None`` is none. The
            default is the node's, 3373 s (``defaultChainSyncIdleTimeout``,
            cardano-diffusion Cardano/Network/Diffusion/Configuration.hs:80-81).
        keep_alive_time_limits: the keep-alive server's
            ``timeLimitsKeepAlive`` (StClient 97 s).

    Returns:
        The connection's responder tasks. The owner of the connection cancels
        and awaits them when it tears the connection down
        (``inbound_server.run_n2n_server``,
        ``StaticPeerConnector._run_connection``),
        as Haskell's mux waits for its mini-protocol threads.
    """
    # Lazy imports to avoid circular dependencies.
    from vibe.cardano.mempool.node_ledger import CARDANO_MEMPOOL_INSTANCES
    from vibe.cardano.network.blockfetch.codec import BLOCK_FETCH_N2N_ID
    from vibe.cardano.network.blockfetch_server import run_block_fetch_server
    from vibe.cardano.network.chainsync import CHAIN_SYNC_N2N_ID
    from vibe.cardano.network.chainsync_server import run_chain_sync_headers_server
    from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
    from vibe.cardano.network.keepalive_protocol import run_keep_alive_server
    from vibe.cardano.network.txsubmission.cardano_codec import cardano_codec_tx_submission2
    from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
    from vibe.cardano.network.txsubmission.inbound_v1 import run_tx_submission_inbound
    from vibe.cardano.network.txsubmission.mempool import map_tx_submission_mempool_reader
    from vibe.cardano.node.kernel_api import get_mempool_reader, get_mempool_writer
    from vibe.core.resource_registry import with_registry

    async def _safe(coro: Any, name: str) -> None:
        """:func:`run_miniprotocol` for this connection's responders."""
        await run_miniprotocol(coro, name, peer_info, role="Responder", failed=failed)

    async def _restarting(run_once: Any, name: str, num: int) -> None:
        """``runResponder`` and the restart loop of the inbound governor.

        Each iteration is one ``runResponder`` (InboundGovernor.hs:793-827):
        ``runMiniProtocol`` on the responder direction of mini-protocol
        ``num`` (:meth:`~vibe.core.multiplexer.MiniProtocolChannel.run_mini_protocol`),
        whose job, in the mux's job pool, waits for the on-demand start,
        runs ``run_once()`` and, on a clean return, marks the channel idle
        and pushes the run's trailing bytes back to its ingress queue
        (network-mux Mux.hs:366-393). ``run_once()`` returns those bytes,
        ``runPeerWithLimits``'s ``Maybe bytes``. On ``Right ()`` the
        responder is run again (InboundGovernor.hs:466-470), so bytes the
        peer sent after ``MsgDone`` start the next run at once. An
        exception (a closed channel, a protocol error) fails the mux and
        reaches ``_safe`` through the completion: Haskell's ``Left e`` case,
        so ``_safe`` fails the connection too.
        """
        channel = channels[num]

        async def action(_channel: Any) -> tuple[None, bytes | None]:
            return None, await run_once()

        while not stop_event.is_set():
            await channel.run_mini_protocol(action).wait()
            if stop_event.is_set():
                return
            logger.debug("Responder %s: %s terminated cleanly, restarting", peer_info, name)
            # A restart with leftover bytes starts at once; yield anyway so a
            # run that returns at once cannot starve the event loop.
            await asyncio.sleep(0)

    tasks: list[asyncio.Task[None]] = []

    # Keep-alive server (echo pings back).
    tasks.append(
        asyncio.create_task(
            _safe(
                _restarting(
                    lambda: run_keep_alive_server(
                        channels[KEEP_ALIVE_PROTOCOL_ID],
                        stop_event=stop_event,
                        time_limits=keep_alive_time_limits,
                    ),
                    "keep-alive",
                    KEEP_ALIVE_PROTOCOL_ID,
                ),
                "keep-alive",
            ),
            name=f"ka-server-{peer_info}",
        )
    )

    # Chain-sync server (serve our headers to the peer): ``aChainSyncServer``
    # (ouroboros-consensus 88ae3dbc, Ouroboros/Consensus/Network/NodeToNode.hs:858-883)
    # over the ported ChainDB. Each run opens its own header follower inside
    # the run (bracketWithPrivateRegistry, inside the responder thread) and
    # closes it however the run ends, so an idle connection holds none.
    if chain_db is not None:
        tasks.append(
            asyncio.create_task(
                _safe(
                    _restarting(
                        lambda: run_chain_sync_headers_server(
                            chain_db,
                            channels[CHAIN_SYNC_N2N_ID],
                            idle_timeout=chain_sync_idle_timeout,
                        ),
                        "chain-sync",
                        CHAIN_SYNC_N2N_ID,
                    ),
                    "chain-sync",
                ),
                name=f"cs-server-{peer_info}",
            )
        )

    # Block-fetch server (serve full blocks to the peer): ``aBlockFetchServer``
    # (NodeToNode.hs:918-933), ``blockFetchServer`` over ``ChainDB.stream``.
    if chain_db is not None:
        tasks.append(
            asyncio.create_task(
                _safe(
                    _restarting(
                        lambda: run_block_fetch_server(chain_db, channels[BLOCK_FETCH_N2N_ID]),
                        "block-fetch",
                        BLOCK_FETCH_N2N_ID,
                    ),
                    "block-fetch",
                ),
                name=f"bf-server-{peer_info}",
            )
        )

    # Tx-submission server: the Inbound V1 port pulls txs from the peer into
    # the node's mempool, through consensus's reader and writer
    # (ouroboros-consensus-diffusion Network/NodeToNode.hs:345, 373-374:
    # mapTxSubmissionMempoolReader txForgetValidated $ getMempoolReader
    # getMempool, and getMempoolWriter getMempool). Their txForgetValidated and
    # txId are the block's, those run.py opens the mempool with
    # (CARDANO_MEMPOOL_INSTANCES, since M7.8.9): the snapshot holds validated
    # txs. The reader and writer wait
    # and add in threads of a registry of this connection's own, closed when the
    # server ends (the connection's threads end with it, as Haskell's do).
    if mempool is not None:

        async def _tx_submission() -> None:
            inst = CARDANO_MEMPOOL_INSTANCES
            with with_registry() as registry:
                reader = map_tx_submission_mempool_reader(
                    inst.tx_forget_validated, get_mempool_reader(mempool, inst, registry)
                )
                writer = get_mempool_writer(mempool, inst, registry)
                await _restarting(
                    lambda: run_tx_submission_inbound(
                        channels[TX_SUBMISSION_N2N_ID],
                        cardano_codec_tx_submission2(),
                        reader,
                        writer,
                        init_delay=tx_submission_init_delay,
                    ),
                    "tx-submission",
                    TX_SUBMISSION_N2N_ID,
                )

        tasks.append(
            asyncio.create_task(
                _safe(_tx_submission(), "tx-submission"),
                name=f"txsub-server-{peer_info}",
            )
        )

    # Peer-sharing server, only when the handshake agreed PeerSharingEnabled:
    # it shares the node-wide known peers the governor may share
    # (computePeerSharingPeers over the public peer-selection state).
    from vibe.cardano.network.peersharing import PEER_SHARING_PROTOCOL_ID

    if peer_sharing and PEER_SHARING_PROTOCOL_ID in channels:
        from vibe.cardano.network.peer_selection.governor.types import (
            make_public_peer_selection_state_var,
        )
        from vibe.cardano.network.peersharing_protocol import (
            new_peer_sharing_api,
            run_peer_sharing_server,
        )

        api = (
            peer_sharing_api
            if peer_sharing_api is not None
            else new_peer_sharing_api(make_public_peer_selection_state_var())
        )
        tasks.append(
            asyncio.create_task(
                _safe(
                    _restarting(
                        lambda: run_peer_sharing_server(
                            channels[PEER_SHARING_PROTOCOL_ID],
                            api,
                            stop_event=stop_event,
                        ),
                        "peer-sharing",
                        PEER_SHARING_PROTOCOL_ID,
                    ),
                    "peer-sharing",
                ),
                name=f"ps-server-{peer_info}",
            )
        )

    return tasks


async def launch_initiator_bundle(
    channels: dict[int, Any],
    stop_event: asyncio.Event,
    peer_info: str = "",
    *,
    failed: asyncio.Event | None = None,
) -> list[asyncio.Task[None]]:
    """Start initiator-side miniprotocol tasks for an N2N connection.

    Launches keep-alive client and tx-submission client, on an inbound
    duplex connection only. Chain-sync and block-fetch clients are NOT
    started here: an outbound connection's initiator apps run on
    ``n2n_connection.InitiatorConnection``'s threads. No peer-sharing client
    is started (see the note at the end).

    Args:
        channels: ``dict[int, MiniProtocolChannel]`` mapping protocol_id to channel.
        stop_event: Signalled on connection teardown.
        peer_info: Human-readable peer identifier for log messages.
        failed: The connection's failure event, set when an initiator fails
            (:func:`run_miniprotocol`); ``None`` only logs the failure.

    Returns:
        List of created ``asyncio.Task`` objects.
    """
    # Lazy imports to avoid circular dependencies.
    from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
    from vibe.cardano.network.keepalive_protocol import run_keep_alive_client
    from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
    from vibe.cardano.network.txsubmission_protocol import run_tx_submission_client

    async def _safe(coro: Any, name: str) -> None:
        """:func:`run_miniprotocol` for this connection's initiators."""
        await run_miniprotocol(coro, name, peer_info, role="Initiator", failed=failed)

    tasks: list[asyncio.Task[None]] = []

    # Keep-alive client (send periodic pings).
    tasks.append(
        asyncio.create_task(
            _safe(
                run_keep_alive_client(
                    channels[KEEP_ALIVE_PROTOCOL_ID],
                    stop_event=stop_event,
                    interval=10.0,
                    peer_info=peer_info,
                ),
                "keep-alive",
            ),
            name=f"ka-client-{peer_info}",
        )
    )

    # Tx-submission client (respond to server's pull requests).
    # Stub callbacks that return empty lists until mempool forwarding is wired.
    async def _on_request_tx_ids(
        blocking: bool, ack_count: int, req_count: int
    ) -> list[tuple[bytes, int]] | None:
        if blocking:
            # Block until stop -- we have nothing to offer yet.
            await stop_event.wait()
            return None
        return []

    async def _on_request_txs(txids: list[bytes]) -> list[bytes]:
        return []

    tasks.append(
        asyncio.create_task(
            _safe(
                run_tx_submission_client(
                    channels[TX_SUBMISSION_N2N_ID],
                    on_request_tx_ids=_on_request_tx_ids,
                    on_request_txs=_on_request_txs,
                    stop_event=stop_event,
                ),
                "tx-submission",
            ),
            name=f"txsub-client-{peer_info}",
        )
    )

    # No peer-sharing client: Haskell's PeerSharing initiator sends a request
    # only when the peer-selection governor asks for peers
    # (``peerSharingClient``, ouroboros-network lib/Ouroboros/Network/PeerSharing.hs:112-133
    # at f4bf3dd0), and vibe-node has
    # no governor yet. The old client polled every peer and only logged the
    # answers; on a connection that agreed PeerSharingDisabled its requests
    # made the remote fail with ``UnknownMiniProtocol 10``.

    return tasks
