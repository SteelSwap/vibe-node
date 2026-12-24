"""Shared miniprotocol bundle launchers for N2N connections.

Extracts the common pattern of launching responder-side and initiator-side
miniprotocol tasks into reusable functions.  Both inbound_server.py (Task 3)
and peer_manager.py (Task 4) call these instead of duplicating the setup.

Haskell reference:
    Ouroboros.Network.NodeToNode -- miniprotocol bundle definition
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

__all__ = [
    "launch_responder_bundle",
    "launch_initiator_bundle",
]

logger = logging.getLogger(__name__)


async def launch_responder_bundle(
    channels: dict[int, Any],
    chain_db: Any,
    mempool: Any,
    stop_event: asyncio.Event,
    peer_info: str = "",
    peer_registry: Any = None,
    *,
    peer_sharing: bool = False,
) -> list[asyncio.Task[None]]:
    """Start responder-side miniprotocol tasks for an N2N connection.

    Launches keep-alive server, chain-sync server, block-fetch server,
    and tx-submission server on the appropriate channels, and the
    peer-sharing server when the handshake agreed ``PeerSharingEnabled``.
    Each is wrapped in ``_safe()`` so that peer disconnects don't produce
    noisy tracebacks, and in ``_restarting()``: a responder that ends
    cleanly (the peer sent ``MsgDone``) is run again on the same channel,
    as Haskell's inbound governor does on ``MiniProtocolTerminated`` with
    ``Right ()`` (ouroboros-network f4bf3dd0,
    ``framework/lib/Ouroboros/Network/InboundGovernor.hs:433-475``,
    ``TrResponderRestarted``). An error or a closed channel ends it.

    Args:
        channels: ``dict[int, MiniProtocolChannel]`` mapping protocol_id to channel.
        chain_db: ChainDB instance (or None to skip chain-sync / block-fetch).
        mempool: Mempool instance (or None to skip tx-submission).
        stop_event: Signalled on connection teardown.
        peer_info: Human-readable peer identifier for log messages.
        peer_registry: Source of the peers the server shares; ``None``
            shares none.
        peer_sharing: Whether the handshake agreed ``PeerSharingEnabled``
            (:func:`vibe.cardano.network.handshake_protocol.peer_sharing_enabled`).
            Haskell runs the PeerSharing responder only then (``mkApps``).

    Returns:
        List of created ``asyncio.Task`` objects.
    """
    # Lazy imports to avoid circular dependencies.
    from vibe.cardano.network.blockfetch.codec import BLOCK_FETCH_N2N_ID
    from vibe.cardano.network.blockfetch_protocol import run_block_fetch_server
    from vibe.cardano.network.chainsync import CHAIN_SYNC_N2N_ID
    from vibe.cardano.network.chainsync_protocol import run_chain_sync_server
    from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
    from vibe.cardano.network.keepalive_protocol import run_keep_alive_server
    from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
    from vibe.cardano.network.txsubmission_protocol import run_tx_submission_server
    from vibe.core.multiplexer import BearerClosedError, MuxClosedError

    async def _safe(coro: Any, name: str) -> None:
        """Run *coro*, silencing expected disconnect errors."""
        try:
            await coro
        except MuxClosedError, BearerClosedError:
            logger.debug("Responder %s: %s channel closed", peer_info, name)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Responder %s: %s error: %s", peer_info, name, exc)

    async def _restarting(run_once: Any, name: str) -> None:
        """Run ``run_once()`` again each time it returns cleanly.

        An exception (a closed channel, a protocol error) propagates to
        ``_safe`` and ends the responder: Haskell's ``Left e`` case, where
        the mux stops instead.
        """
        while not stop_event.is_set():
            await run_once()
            if stop_event.is_set():
                return
            logger.debug("Responder %s: %s terminated cleanly, restarting", peer_info, name)
            # Every real run first waits on its channel; yield anyway so a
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
                    ),
                    "keep-alive",
                ),
                "keep-alive",
            ),
            name=f"ka-server-{peer_info}",
        )
    )

    # Chain-sync server (serve our headers to the peer).
    # Each run gets its own follower (Haskell's chain-sync server opens a
    # new follower per run), closed when the run ends, so followers don't
    # accumulate: each fork switch notifies ALL followers.
    if chain_db is not None:

        async def _chain_sync_with_cleanup() -> None:
            follower = chain_db.new_follower()
            try:
                await run_chain_sync_server(
                    channels[CHAIN_SYNC_N2N_ID],
                    follower=follower,
                    stop_event=stop_event,
                )
            finally:
                chain_db.close_follower(follower.id)
                logger.debug("Closed follower %d for %s", follower.id, peer_info)

        tasks.append(
            asyncio.create_task(
                _safe(_restarting(_chain_sync_with_cleanup, "chain-sync"), "chain-sync"),
                name=f"cs-server-{peer_info}",
            )
        )

    # Block-fetch server (serve full blocks to the peer).
    if chain_db is not None:
        tasks.append(
            asyncio.create_task(
                _safe(
                    _restarting(
                        lambda: run_block_fetch_server(
                            channels[BLOCK_FETCH_N2N_ID],
                            block_provider=chain_db,
                            stop_event=stop_event,
                        ),
                        "block-fetch",
                    ),
                    "block-fetch",
                ),
                name=f"bf-server-{peer_info}",
            )
        )

    # Tx-submission server (pull txs from peer into mempool).
    if mempool is not None:

        async def _on_tx_ids(txids: list[tuple[bytes, int]]) -> None:
            logger.debug("Responder %s: received %d tx IDs", peer_info, len(txids))

        async def _on_txs(txs: list[bytes]) -> None:
            for tx_cbor in txs:
                try:
                    await mempool.add_tx(tx_cbor)
                    logger.debug(
                        "Responder %s: added tx to mempool (%d bytes)",
                        peer_info,
                        len(tx_cbor),
                    )
                except Exception as exc:
                    logger.debug("Responder %s: tx rejected: %s", peer_info, exc)

        tasks.append(
            asyncio.create_task(
                _safe(
                    _restarting(
                        lambda: run_tx_submission_server(
                            channels[TX_SUBMISSION_N2N_ID],
                            on_tx_ids_received=_on_tx_ids,
                            on_txs_received=_on_txs,
                            stop_event=stop_event,
                        ),
                        "tx-submission",
                    ),
                    "tx-submission",
                ),
                name=f"txsub-server-{peer_info}",
            )
        )

    # Peer-sharing server (share our known peers when asked), only when the
    # handshake agreed PeerSharingEnabled.
    from vibe.cardano.network.peersharing import PEER_SHARING_PROTOCOL_ID

    if peer_sharing and PEER_SHARING_PROTOCOL_ID in channels:
        from vibe.cardano.network.peersharing_protocol import run_peer_sharing_server

        async def _peer_provider(amount: int) -> list:
            if peer_registry is None:
                return []
            return peer_registry.get_peers(amount)

        tasks.append(
            asyncio.create_task(
                _safe(
                    _restarting(
                        lambda: run_peer_sharing_server(
                            channels[PEER_SHARING_PROTOCOL_ID],
                            peer_provider=_peer_provider,
                            stop_event=stop_event,
                        ),
                        "peer-sharing",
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
) -> list[asyncio.Task[None]]:
    """Start initiator-side miniprotocol tasks for an N2N connection.

    Launches keep-alive client and tx-submission client.  Chain-sync client
    and block-fetch client are NOT started here -- those are managed by
    ``peer_manager`` with specific fetch queues.  No peer-sharing client is
    started (see the note at the end).

    Args:
        channels: ``dict[int, MiniProtocolChannel]`` mapping protocol_id to channel.
        stop_event: Signalled on connection teardown.
        peer_info: Human-readable peer identifier for log messages.

    Returns:
        List of created ``asyncio.Task`` objects.
    """
    # Lazy imports to avoid circular dependencies.
    from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
    from vibe.cardano.network.keepalive_protocol import run_keep_alive_client
    from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
    from vibe.cardano.network.txsubmission_protocol import run_tx_submission_client
    from vibe.core.multiplexer import BearerClosedError, MuxClosedError

    async def _safe(coro: Any, name: str) -> None:
        """Run *coro*, silencing expected disconnect errors."""
        try:
            await coro
        except MuxClosedError, BearerClosedError:
            logger.debug("Initiator %s: %s channel closed", peer_info, name)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning("Initiator %s: %s error: %s", peer_info, name, exc)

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
