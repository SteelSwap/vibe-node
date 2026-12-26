"""Peer connection management with automatic reconnect.

Manages outbound N2N peer connections: TCP connect, multiplexer setup,
handshake, miniprotocol launch, and reconnect with exponential backoff.

Haskell references:
    - Ouroboros.Network.Diffusion.P2P -- P2P governor for outbound connections
    - Ouroboros.Network.PeerSelection.Governor.ActivePeers -- backoff logic
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.blockfetch.codec import BLOCK_FETCH_N2N_ID
from vibe.cardano.network.chainsync import CHAIN_SYNC_N2N_ID
from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
from vibe.cardano.network.node_to_node import (
    DEFAULT_MINI_PROTOCOL_PARAMETERS,
    node_to_node_protocols,
    register_node_to_node_protocols,
)
from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
from vibe.core.multiplexer import (
    Bearer,
    BearerClosedError,
    Multiplexer,
    MuxClosedError,
)

from .config import NodeConfig, PeerAddress
from .exit import is_storage_failure

__all__ = ["PeerManager", "_RangeTracker"]

logger = logging.getLogger(__name__)

#: Forks a linked task on the receive thread's loop:
#: ``NodeThreads.fork_linked_task`` bound to that loop (``forkLinkedThread``).
ForkLinkedTask = Callable[[str, Coroutine[Any, Any, None]], "asyncio.Task[None]"]

#: The label of Haskell's block-adding runner (Storage/ChainDB/Impl/
#: Background.hs:108-110), which the block processors stand in for.
ADD_BLOCK_RUNNER = "ChainDB.addBlockRunner"


@dataclass
class _PeerConnection:
    """Internal tracking for a single peer connection."""

    address: PeerAddress
    bearer: Bearer | None = None
    mux: Multiplexer | None = None
    mux_task: asyncio.Task[None] | None = None
    task: asyncio.Task[None] | None = None
    stop_event: asyncio.Event | None = None
    # Set by run_miniprotocol when a mini-protocol of the connection fails;
    # _peer_loop then tears the connection down and reconnects.
    failed: asyncio.Event | None = None
    reconnect_delay: float = 1.0
    reconnect_attempt: int = 0
    connected: bool = False
    protocol_tasks: list = None  # type: ignore[assignment]  # asyncio.Task refs

    def __post_init__(self) -> None:
        if self.protocol_tasks is None:
            self.protocol_tasks = []


@dataclass(frozen=True)
class _RolledBack:
    """A chain-sync MsgRollBackward, queued between the headers it separates.

    ``point`` is the peer's new candidate tip (a Point, or Origin). Headers
    queued before the marker with a later slot were rolled back: they are no
    longer on the peer's candidate fragment.
    """

    point: Any


def _fetch_ranges(items: list[Any]) -> list[tuple[Any, Any]]:
    """Split one peer's queued chain-sync events into block-fetch ranges.

    Haskell requests blocks only along the peer's candidate fragment: each
    MsgRequestRange is ``ChainRange (blockPoint lower) (blockPoint upper)``
    of one ``AnchoredFragment`` of the FetchRequest (ouroboros-network
    f4bf3dd0, BlockFetch/Client.hs:163-168, ClientState.hs:326). So both
    ends of a range are on one chain. Without the rollback markers a batch
    could start on the old fork and end on the new one, and Haskell answers
    such a range with InvalidIteratorRange (two blocks of slot 70, devnet
    run 2026-12-24).

    Headers before a rollback marker that are after its point are dropped:
    they left the candidate. The headers kept end at or before the rollback
    point and the ones after the marker start at its child, so together they
    are still one run of the new candidate and stay in one range (Haskell
    also merges adjacent fragments into one request, ClientState.hs:330-335).
    """
    ranges: list[tuple[Any, Any]] = []
    batch: list[Any] = []
    for item in items:
        if isinstance(item, _RolledBack):
            keep_to = getattr(item.point, "slot", None)
            batch = [] if keep_to is None else [p for p in batch if p.slot <= keep_to]
        else:
            batch.append(item)
    if batch:
        ranges.append((batch[0], batch[-1]))
    return ranges


async def _run_range_builder(
    fetch_queue: asyncio.Queue[Any],
    range_queue: asyncio.Queue[Any],
    stop_event: asyncio.Event,
) -> None:
    """Drain one peer's chain-sync events into block-fetch ranges.

    One range per run of headers on the peer's candidate fragment; see
    _fetch_ranges.
    """
    while not stop_event.is_set():
        try:
            item = await asyncio.wait_for(fetch_queue.get(), timeout=0.5)
        except TimeoutError:
            continue
        items: list[Any] = [item]
        # Drain any additional events already queued
        while len(items) < 500:
            try:
                items.append(fetch_queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        for fetch_range in _fetch_ranges(items):
            await range_queue.put(fetch_range)


async def _wait_mux_or_failure(mux_task: asyncio.Task[None], failed: asyncio.Event | None) -> bool:
    """Wait for the connection's mux to end (True) or a mini-protocol to fail (False).

    A mux that ends with an exception re-raises it, as ``await mux_task`` did.
    """
    if failed is None:
        await mux_task
        return True
    waiter = asyncio.create_task(failed.wait(), name="conn-failed-wait")
    try:
        await asyncio.wait([mux_task, waiter], return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiter.cancel()
    if mux_task.done():
        mux_task.result()
        return True
    return False


async def _close_connection(
    bearer: Bearer, mux: Multiplexer | None, mux_task: asyncio.Task[None] | None
) -> None:
    """Close a connection whose setup failed: its mux (if the handshake got that far) and bearer."""
    if mux is not None:
        await mux.close()
    if mux_task is not None:
        try:
            await mux_task
        except Exception:
            pass
    await bearer.close()


class _RangeTracker:
    """Track in-flight ranges per peer for re-enqueue on disconnect.

    Interim stand-in for the fetch client's in-flight state
    (``PeerFetchInFlight``) and the fetch decision that re-plans what is not
    in flight (ouroboros-network f4bf3dd0, ``BlockFetch/ClientState.hs``,
    ``BlockFetch/Decision.hs``); the decision itself is M7.7.10. A range that
    leaves a peer's in-flight set without its blocks goes back on the shared
    range queue, where any peer may take it.
    """

    def __init__(self, range_queue: asyncio.Queue) -> None:
        self._range_queue = range_queue
        self._in_flight: dict[str, list[tuple]] = {}

    def on_range_sent(self, peer_addr: str, range_tuple: tuple) -> None:
        self._in_flight.setdefault(peer_addr, []).append(range_tuple)

    def on_range_complete(self, peer_addr: str, range_tuple: tuple) -> None:
        if peer_addr in self._in_flight:
            try:
                self._in_flight[peer_addr].remove(range_tuple)
            except ValueError:
                pass

    def on_peer_disconnect(self, peer_addr: str) -> None:
        ranges = self._in_flight.pop(peer_addr, [])
        for r in ranges:
            self._range_queue.put_nowait(r)

    def on_no_blocks(self, peer_addr: str, range_tuple: tuple) -> None:
        """The peer answered a range with ``MsgNoBlocks`` (LIVE-1).

        Haskell's ``rejectedFetchBatch`` (``BlockFetch/ClientState.hs:658-694``,
        called at ``BlockFetch/Client.hs:210-215``) takes the range's headers
        out of the peer's in-flight set, so the fetch decision may ask for
        them again, from this or another peer. Here the range leaves the
        peer's in-flight list and goes back on the shared queue. It used to
        stay in flight with no request on the wire until the peer
        disconnected, and the tip froze.
        """
        self.on_range_complete(peer_addr, range_tuple)
        self._range_queue.put_nowait(range_tuple)


@dataclass(frozen=True, slots=True)
class _FetchedBlock:
    """A block decoded on the connection that fetched it.

    ``raw_block`` is the block's bytes inside the tag-24 wrapper, as stored;
    ``block_body`` is the decoded ``[header, tx_bodies, witnesses, aux]``
    array; ``body`` the decoded transactions, when the path decodes them.
    """

    raw_block: bytes
    era: Any
    block_body: Any
    hdr: Any
    body: Any = None


class _DecodingBlockSink:
    """The block queue of one connection's block-fetch client.

    ``run_block_fetch_pipelined`` puts each ``MsgBlock``'s bytes here. They
    are decoded at once, on the connection, as Haskell's block-fetch codec
    decodes ``MsgBlock`` in ``BFStreaming`` with the block decoder
    (``codecBlockFetch``, ouroboros-network f4bf3dd0,
    ``protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:122-123``).
    A block that does not decode is a ``DecoderFailure`` of this peer
    (``Driver/Limits.hs:139``): it ends the block-fetch client and so the
    connection (``run_miniprotocol``), and the peer's in-flight ranges go
    back on the shared queue (``_RangeTracker.on_peer_disconnect``), as
    Haskell drops a dead fetch client's in-flight state
    (``bracketFetchClient``, ``BlockFetch/ClientRegistry.hs:155-201``). It
    used to be logged and dropped by the shared processor (LIVE-10).

    A Byron or Dijkstra block is not a decode failure: vibe has no decoder
    for it yet (:class:`~vibe.cardano.consensus.hardfork.cardano.eras.ByronBlockNotSupported`,
    :class:`~vibe.cardano.consensus.hardfork.cardano.eras.UnsupportedEra`),
    while Haskell decodes it. It is logged and dropped, as before.
    """

    __slots__ = ("_decode", "_target")

    def __init__(self, decode: Any, target: asyncio.Queue) -> None:
        self._decode = decode
        self._target = target

    async def put(self, block_cbor: bytes) -> None:
        from vibe.cardano.consensus.hardfork.cardano.eras import (
            ByronBlockNotSupported,
            UnsupportedEra,
        )
        from vibe.cardano.network.blockfetch_protocol import BlockFetchState
        from vibe.core.protocols.limits import DecoderFailure

        try:
            fetched = self._decode(block_cbor)
        except (ByronBlockNotSupported, UnsupportedEra) as exc:
            logger.error("Block process error: %s", exc)
            return
        except Exception as exc:
            raise DecoderFailure(BlockFetchState.BFStreaming, f"MsgBlock: {exc}") from exc
        await self._target.put(fetched)


async def _run_peer_block_fetch(
    channel: Any,
    *,
    peer_addr: str,
    range_queue: asyncio.Queue,
    tracker: _RangeTracker | None,
    block_sink: Any,
    stop_event: asyncio.Event,
    max_in_flight: int = 20,
) -> None:
    """One connection's block-fetch client over the shared range queue.

    Every range sent is tracked as in flight for this peer until its
    ``MsgBatchDone``. A ``MsgNoBlocks`` releases it for another fetch
    (:meth:`_RangeTracker.on_no_blocks`, LIVE-1), and when the client ends,
    cleanly or not, whatever is still in flight goes back on the queue.
    """
    from vibe.cardano.network.blockfetch_protocol import run_block_fetch_pipelined

    def _on_range_sent(r: tuple) -> None:
        if tracker is not None:
            tracker.on_range_sent(peer_addr, r)

    def _on_range_complete(r: tuple) -> None:
        if tracker is not None:
            tracker.on_range_complete(peer_addr, r)

    async def _on_no_blocks(point_from: Any, point_to: Any) -> None:
        if tracker is not None:
            tracker.on_no_blocks(peer_addr, (point_from, point_to))

    try:
        await run_block_fetch_pipelined(
            channel,
            range_queue=range_queue,
            on_block_received=None,
            on_no_blocks=_on_no_blocks,
            stop_event=stop_event,
            max_in_flight=max_in_flight,
            block_queue=block_sink,
            on_range_sent=_on_range_sent,
            on_range_complete=_on_range_complete,
        )
    finally:
        if tracker is not None:
            tracker.on_peer_disconnect(peer_addr)


class PeerManager:
    """Manages outbound N2N peer connections with automatic reconnect.

    For each configured peer, the PeerManager:
    1. Opens a TCP connection
    2. Wraps it in a Bearer + Multiplexer
    3. Registers the N2N miniprotocol bundle
    4. Runs the multiplexer
    5. On disconnect, waits with exponential backoff and reconnects

    Haskell ref:
        ``Ouroboros.Network.Diffusion.P2P`` -- the P2P governor manages
        outbound connections with warm/hot/cold state transitions and
        backoff on failure.  Our implementation is simpler: connect,
        run mux, reconnect on failure.

    Args:
        config: Node configuration (for network_magic and peer list).
        chain_db: ChainDB instance for storing received blocks.
    """

    __slots__ = (
        "_config",
        "_chain_db",
        "_node_kernel",
        "_peers",
        "_stopped",
        "_tasks",
        "_known_points",
        "_block_received_event",
        "_shared_range_queue",
        "_shared_block_queue",
        "_processor_task",
        "_nonce_worker_task",
        "_range_tracker",
        "_chain_sync_peer",
        "_block_notify",
        "peer_tip_block_no_tvar",
        "_last_inline_epoch",
        "_last_sync_epoch",
        "_peer_registry",
        "_inline_epoch_cursor",
        "_shared_epoch_cursor",
        "_fork_linked_task",
    )

    def __init__(
        self,
        config: NodeConfig,
        chain_db: Any = None,
        node_kernel: Any = None,
        block_received_event: Any = None,
        fork_linked_task: ForkLinkedTask | None = None,
    ) -> None:
        self._config = config
        # The node passes NodeThreads.fork_linked_task (bound to the receive
        # loop), so a block processor that dies ends the node; without it
        # (tools, unit tests) a processor is a plain task whose exception
        # stays on the task.
        self._fork_linked_task = fork_linked_task
        self._chain_db = chain_db
        self._node_kernel = node_kernel
        self._peers: dict[str, _PeerConnection] = {}
        self._stopped = False
        self._tasks: list[asyncio.Task[None]] = []
        self._known_points: list[Any] = []
        # threading.Event — set when a new block is processed,
        # wakes the forge thread to check leadership immediately.
        self._block_received_event = block_received_event
        # Peer registry for peer sharing protocol
        from vibe.cardano.node.peer_registry import PeerRegistry

        self._peer_registry = PeerRegistry()
        # Multi-peer shared state
        self._shared_range_queue: asyncio.Queue | None = None
        self._shared_block_queue: asyncio.Queue | None = None
        self._processor_task: asyncio.Task | None = None
        self._nonce_worker_task: asyncio.Task | None = None
        self._range_tracker: _RangeTracker | None = None
        self._chain_sync_peer: str | None = None
        self._block_notify = asyncio.Event()
        # Best known peer tip block number — updated by chain-sync client
        # when it receives headers. Read by forge loop to avoid forging
        # on a chain that's behind the peer tip (would be orphaned).
        from vibe.core.stm import TVar

        self.peer_tip_block_no_tvar: TVar = TVar(0)
        self._last_inline_epoch: int | None = None
        self._last_sync_epoch: int | None = None
        # VNODE-416 Phase 2B: per-path epoch cursors for apply_adopted_block.
        # The two cursors are typed distinctly (InlineEpochCursor /
        # SharedEpochCursor) so a future refactor cannot accidentally
        # collapse them into one.
        from .ledger_updater import InlineEpochCursor, SharedEpochCursor

        self._inline_epoch_cursor = InlineEpochCursor()
        self._shared_epoch_cursor = SharedEpochCursor()

    @property
    def known_points(self) -> list[Any]:
        """Known chain points for chain-sync intersection (from snapshot or chain tip)."""
        return self._known_points

    def set_known_points(self, points: list[Any]) -> None:
        """Set known points for chain-sync to start from (instead of Origin)."""
        self._known_points = points

    def _ensure_shared_queues(self) -> tuple[asyncio.Queue, asyncio.Queue]:
        """Lazily create shared range_queue and block_queue for multi-peer fetch."""
        if self._shared_range_queue is None:
            self._shared_range_queue = asyncio.Queue()
            self._shared_block_queue = asyncio.Queue(maxsize=500)
            self._range_tracker = _RangeTracker(self._shared_range_queue)
        return self._shared_range_queue, self._shared_block_queue

    @property
    def connected_count(self) -> int:
        """Number of currently connected peers."""
        return sum(1 for p in self._peers.values() if p.connected)

    @property
    def peer_ids(self) -> list[str]:
        """List of all tracked peer IDs (host:port strings)."""
        return list(self._peers.keys())

    def add_peer(self, address: PeerAddress) -> None:
        """Register a peer for connection management.

        Args:
            address: The peer's network address.
        """
        peer_id = str(address)
        if peer_id not in self._peers:
            self._peers[peer_id] = _PeerConnection(address=address)

    async def start(self) -> None:
        """Start connection tasks for all registered peers."""
        for peer_id, peer in self._peers.items():
            task = asyncio.create_task(self._peer_loop(peer), name=f"peer-{peer_id}")
            self._tasks.append(task)
            peer.task = task

    async def stop(self) -> None:
        """Disconnect all peers and cancel reconnect loops."""
        self._stopped = True
        for peer in self._peers.values():
            await self._disconnect_peer(peer)
            if peer.task is not None and not peer.task.done():
                peer.task.cancel()
                try:
                    await peer.task
                except asyncio.CancelledError, Exception:
                    pass

    async def _peer_loop(self, peer: _PeerConnection) -> None:
        """Connection loop for a single peer -- connect, run, reconnect.

        Implements exponential backoff on connection failures:
        1s -> 2s -> 4s -> ... -> 60s (capped).

        On successful reconnection the backoff delay and attempt counter
        reset to their initial values so transient errors don't
        permanently degrade reconnect speed.

        Haskell ref:
            Ouroboros.Network.PeerSelection.Governor.ActivePeers -- the
            governor uses exponential backoff with a cap for peer
            reconnection delays after connection failures.
        """
        while not self._stopped:
            try:
                logger.info("DEBUG Peer %s: _peer_loop entering _connect_peer", peer.address)
                await self._connect_peer(peer)
                # Reset backoff on successful connection.
                peer.reconnect_delay = 1.0
                peer.reconnect_attempt = 0
                logger.info(
                    "DEBUG Peer %s: _connect_peer returned, mux_task=%s",
                    peer.address,
                    peer.mux_task,
                )

                # Mux is already running (started in _connect_peer after
                # handshake). Await the mux task until disconnect, or until a
                # mini-protocol fails: Haskell's mux then stops and the
                # connection closes (network-mux Network/Mux.hs:614-621).
                if peer.mux_task is not None:
                    if await _wait_mux_or_failure(peer.mux_task, peer.failed):
                        logger.info("DEBUG Peer %s: mux_task completed", peer.address)
                    else:
                        logger.info(
                            "Peer %s: a mini-protocol failed, closing the connection",
                            peer.address,
                        )

            except (MuxClosedError, BearerClosedError) as exc:
                # Multiplexer or bearer closed -- normal disconnect path.
                logger.info(
                    "Peer %s: connection closed: %s",
                    peer.address,
                    exc,
                )
            except (ConnectionError, OSError) as exc:
                logger.warning(
                    "Peer %s: connection failed: %s",
                    peer.address,
                    exc,
                )
            except asyncio.CancelledError:
                logger.info("DEBUG Peer %s: _peer_loop cancelled", peer.address)
                return
            except Exception as exc:
                logger.error(
                    "Peer %s: unexpected error: %s",
                    peer.address,
                    exc,
                    exc_info=True,
                )
            finally:
                logger.info(
                    "DEBUG Peer %s: _peer_loop finally block, stopped=%s",
                    peer.address,
                    self._stopped,
                )
                peer.connected = False
                await self._disconnect_peer(peer)

            if self._stopped:
                return

            # Backoff before reconnect.
            peer.reconnect_attempt += 1
            logger.info(
                "Reconnecting to peer %s in %.1fs (attempt %d)",
                peer.address,
                peer.reconnect_delay,
                peer.reconnect_attempt,
            )
            await asyncio.sleep(peer.reconnect_delay)
            peer.reconnect_delay = min(peer.reconnect_delay * 2, 60.0)

    async def _connect_peer(self, peer: _PeerConnection) -> None:
        """Open a TCP connection, run the N2N handshake on it, then start the mux.

        Haskell: ``outboundConnectionHandler`` (ouroboros-network f4bf3dd0,
        ``framework/lib/Ouroboros/Network/ConnectionHandler.hs:339-394``): the
        handshake runs first, on the bearer, before any mux exists
        (``runHandshakeClient`` with the node-to-node arguments,
        :func:`~vibe.cardano.network.handshake.client.run_n2n_handshake_client_on_bearer`,
        over the node's V14/V15 table); on an agreed version the mux is built
        from the negotiated protocol set only (``mkMiniProtocolInfos
        Outbound``, :380-385), so mini-protocol 0 is not in it. Any other
        outcome (a refusal, ``NotRecognisedVersion``,
        ``InvalidServerSelection``, a query reply, a limit) ends the
        connection.
        """
        from vibe.cardano.network.handshake import api as hs_api
        from vibe.cardano.network.handshake.client import run_n2n_handshake_client_on_bearer
        from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
        from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions
        from vibe.cardano.network.handshake_protocol import peer_sharing_enabled

        logger.info(
            "Peer %s connecting",
            peer.address,
            extra={"event": "peer.connect", "peer": str(peer.address)},
        )
        reader, writer = await asyncio.open_connection(peer.address.host, peer.address.port)
        # Disable Nagle's algorithm for low-latency segment delivery.
        # Haskell uses Socket.sendAll per segment; without NODELAY our
        # small chain-sync headers get buffered for up to 200ms.
        sock = writer.transport.get_extra_info("socket")
        if sock is not None:
            import socket

            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        bearer = Bearer(reader, writer)
        peer.bearer = bearer

        # The node's table with InitiatorAndResponderDiffusionMode (the
        # connection manager's updateVersionData for a duplex outbound
        # connection, ConnectionManager/Core.hs:1533) and the node's
        # PeerSharing setting.
        versions = node_to_node_versions(
            self._config.network_magic,
            lambda _v, agreed: agreed,
            peer_sharing=(
                PeerSharing.ENABLED if self._config.peer_sharing else PeerSharing.DISABLED
            ),
        )

        mux: Multiplexer | None = None
        mux_task: asyncio.Task[None] | None = None
        try:
            run = await run_n2n_handshake_client_on_bearer(bearer, versions)
            result = run.outcome
            if not isinstance(result, hs_api.HandshakeNegotiationResult):
                raise ConnectionError(f"handshake outcome {result}")
            agreed = result.version_data
            # The mux exists only now, with the negotiated protocol set
            # (ConnectionHandler.hs:380-385), registered before it reads its
            # first SDU: peer sharing only when both sides enabled it, and an
            # initiator-only connection registers only the initiator
            # directions (Unidirectional).
            mux = Multiplexer(bearer, is_initiator=True)
            peer.mux = mux
            ps_enabled = peer_sharing_enabled(agreed)
            duplex = not agreed.initiator_only_diffusion_mode
            channels, resp_channels = register_node_to_node_protocols(
                mux,
                node_to_node_protocols(DEFAULT_MINI_PROTOCOL_PARAMETERS, peer_sharing=ps_enabled),
                outbound=True,
                duplex=duplex,
            )
            logger.info("DEBUG Peer %s: starting mux", peer.address)
            mux_task = asyncio.create_task(mux.run(), name=f"mux-{peer.address}")
            # Deviation (gap entry "the block-fetch client runs without
            # Haskell's initiator budget"): Haskell's fetch decision keeps the
            # bytes in flight under a watermark of a few hundred KiB
            # (calculatePeerFetchInFlightLimits, BlockFetch/DeltaQ.hs:82-138),
            # so its 23 MB block-fetch initiator budget is never reached.
            # vibe's interim client keeps up to 20 ranges of up to 500 blocks
            # in flight; when the block processor falls behind, they pile up
            # in this queue, and the budget would tear down our own
            # connection. Unlimited until the fetch decision (M7.7.10).
            channels[BLOCK_FETCH_N2N_ID].max_ingress_size = 0
            logger.info(
                "DEBUG Peer %s: handshake complete (v%d)",
                peer.address,
                int(result.version_number),
            )
            peer.connected = True
            # Register peer for peer sharing
            from vibe.cardano.node.peer_registry import PeerAddress as _PSAddr

            self._peer_registry.add_peer(_PSAddr(ip=peer.address.host, port=peer.address.port))
            logger.info(
                "DEBUG Peer %s: registered in peer_registry, about to log connected", peer.address
            )
            logger.info(
                "Peer %s connected (v%d, magic %d)",
                peer.address,
                int(result.version_number),
                agreed.network_magic,
                extra={
                    "event": "peer.connected",
                    "peer": str(peer.address),
                    "version": int(result.version_number),
                    "magic": agreed.network_magic,
                },
            )
        except asyncio.CancelledError:
            logger.info("DEBUG Peer %s: CANCELLED during handshake/setup phase", peer.address)
            await _close_connection(bearer, mux, mux_task)
            raise
        except Exception as exc:
            # Handshake failed — close the connection and propagate.
            logger.info(
                "DEBUG Peer %s: handshake/setup error: %s (%s)",
                peer.address,
                exc,
                type(exc).__name__,
            )
            await _close_connection(bearer, mux, mux_task)
            raise ConnectionError(f"Handshake with {peer.address} failed: {exc}") from exc

        # --- Launch miniprotocol runners on their channels ---
        # Each runs as a background task for the lifetime of the connection.
        # The mux routes bytes between the bearer and these channel tasks.

        from vibe.cardano.network.chainsync_protocol import run_chain_sync
        from vibe.cardano.network.keepalive_protocol import run_keep_alive_client
        from vibe.cardano.network.txsubmission_protocol import run_tx_submission_client

        stop_event = asyncio.Event()
        peer.stop_event = stop_event
        failed = asyncio.Event()
        peer.failed = failed
        peer.protocol_tasks = []  # clear from previous connection

        from vibe.cardano.node.miniprotocol_bundle import run_miniprotocol

        async def _safe_run(coro, name: str, *, miniprotocol: bool = True) -> None:
            """Run a task of this connection (:func:`run_miniprotocol`).

            A mini-protocol that fails fails the connection, as Haskell's mux
            does. The range builder (``miniprotocol=False``) is not a
            mini-protocol and only logs. The block processors do not run
            here: they are linked tasks (:meth:`_fork_block_processor`).
            """
            await run_miniprotocol(
                coro,
                name,
                str(peer.address),
                role="Initiator",
                failed=failed if miniprotocol else None,
            )

        # --- Multi-peer sync pipeline ---
        # Chain-sync runs on the FIRST connected peer only.
        # ALL peers run block-fetch, sharing range_queue and block_queue.
        # A single processor task stores blocks from the shared block_queue.

        from vibe.cardano.network.chainsync import Point
        from vibe.cardano.serialization import legacy_cbor

        shared_range_queue, shared_block_queue = self._ensure_shared_queues()
        chain_db = self._chain_db
        node_kernel = self._node_kernel
        peer_addr = str(peer.address)

        # --- Chain-sync (first peer only) ---
        if self._chain_sync_peer is None:
            self._chain_sync_peer = peer_addr

        if peer_addr == self._chain_sync_peer:
            fetch_queue: asyncio.Queue[Point | _RolledBack] = asyncio.Queue(maxsize=1000)
            _headers_received = 0

            async def _on_roll_forward(header: object, tip: object) -> None:
                nonlocal _headers_received
                _headers_received += 1

                from vibe.cardano.consensus.hardfork.cardano.eras import (
                    UnsupportedEra,
                    era_of_index,
                )
                from vibe.cardano.serialization.block import (
                    block_hash as compute_block_hash,
                )
                from vibe.cardano.serialization.block import decode_block_header_raw

                try:
                    if isinstance(header, (list, tuple)) and len(header) >= 2:
                        # N2N header: an NS [era_index, ...] (CardanoEras
                        # index, not a disk block tag; HFC SerialiseNodeToNode).
                        era_index = header[0]
                        wrapped = header[1]
                        header_bytes = wrapped.value if hasattr(wrapped, "value") else wrapped

                        hdr_block_number = 0
                        try:
                            era = era_of_index(era_index)
                            hdr = decode_block_header_raw(header_bytes, era)
                            slot = hdr.slot
                            blk_hash = hdr.hash
                            hdr_block_number = getattr(hdr, "block_number", 0) or 0
                        except ValueError, UnsupportedEra:
                            # Dijkstra headers (no decoder yet) take the
                            # structural path, as before m7.3.2. A Byron
                            # header raises ByronBlockNotSupported to the
                            # handler below and is dropped, as before (its
                            # payload is [[0|1, size], tag24 header], which
                            # the structural path never could read).
                            inner = legacy_cbor.loads(header_bytes)
                            hdr_body = inner[0]
                            slot = hdr_body[1] if isinstance(hdr_body, list) else 0
                            blk_hash = compute_block_hash(header_bytes)
                            # Extract block_number from header_body[0]
                            if isinstance(hdr_body, list) and len(hdr_body) > 0:
                                hdr_block_number = (
                                    hdr_body[0] if isinstance(hdr_body[0], int) else 0
                                )

                        point = Point(slot=slot, hash=blk_hash)
                        await fetch_queue.put(point)

                        # Haskell-matching chain-sync header event for log correlation
                        if _headers_received % 1000 == 0:
                            logger.info(
                                "ChainSync.Client.DownloadedHeader: slot=%d hash=%s peer=%s",
                                slot,
                                blk_hash.hex()[:16],
                                str(peer.address),
                            )
                        else:
                            logger.debug(
                                "ChainSync.Client.DownloadedHeader: slot=%d hash=%s peer=%s",
                                slot,
                                blk_hash.hex()[:16],
                                str(peer.address),
                            )

                        # Track best known peer tip for forge loop
                        tip_block_no = getattr(tip, "block_number", 0) or 0
                        if tip_block_no > self.peer_tip_block_no_tvar.value:
                            self.peer_tip_block_no_tvar._write(tip_block_no)

                        if _headers_received % 1000 == 1 or _headers_received <= 5:
                            tip_block = tip_block_no
                            # Use the header's block_number (not session count)
                            # for accurate sync percentage when resuming
                            current_block = hdr_block_number
                            sync_pct = min(
                                (current_block / tip_block * 100) if tip_block > 0 else 0.0,
                                100.0,
                            )
                            if _headers_received % 10000 == 1:
                                logger.info(
                                    "Chain-sync: %d headers (block #%d, %.1f%% synced) from %s",
                                    _headers_received,
                                    current_block,
                                    sync_pct,
                                    peer.address,
                                )
                            else:
                                logger.debug(
                                    "Chain-sync header #%d at slot %d block #%d (%.2f%% synced) from %s",
                                    _headers_received,
                                    slot,
                                    current_block,
                                    sync_pct,
                                    peer.address,
                                    extra={
                                        "event": "chainsync.header",
                                        "peer": str(peer.address),
                                        "header_num": _headers_received,
                                        "slot": slot,
                                        "block_number": current_block,
                                        "hash": blk_hash.hex()[:16],
                                        "sync_pct": round(sync_pct, 2),
                                        "tip_block": tip_block,
                                    },
                                )
                    else:
                        if _headers_received % 100 == 1:
                            logger.debug(
                                "Peer %s: header #%d (unparsed, tip=%s)",
                                peer.address,
                                _headers_received,
                                tip,
                            )
                except Exception as exc:
                    logger.warning("Peer %s: header parse error: %s", peer.address, exc)

            async def _on_roll_backward(point: object, tip: object) -> None:
                # Mark the rollback for the range builder, so no fetch range
                # spans the old and the new fork (see _fetch_ranges).
                await fetch_queue.put(_RolledBack(point))
                logger.info(
                    "Chain rollback to %s (tip=%s) from %s",
                    point,
                    tip,
                    peer.address,
                    extra={
                        "event": "chainsync.rollback",
                        "peer": str(peer.address),
                        "point": str(point),
                        "tip": str(tip),
                    },
                )

            # At most chainSyncPipeliningHighMark requests in flight, the
            # depth the chain-sync initiator budget is sized for
            # (chainSyncProtocolLimits, NodeToNode.hs:366-374); deeper
            # pipelining could overrun our own ingress queue.
            pipeline_depth = DEFAULT_MINI_PROTOCOL_PARAMETERS.chain_sync_pipelining_high_mark

            peer.protocol_tasks.append(
                asyncio.create_task(
                    _safe_run(
                        run_chain_sync(
                            channels[CHAIN_SYNC_N2N_ID],
                            known_points=self._known_points,
                            on_roll_forward=_on_roll_forward,
                            on_roll_backward=_on_roll_backward,
                            stop_event=stop_event,
                            pipeline_depth=pipeline_depth,
                        ),
                        "chain-sync",
                    ),
                    name=f"chainsync-{peer.address}",
                )
            )

            # The chain-sync, block-fetch and peer-sharing servers for this
            # connection are started once, by launch_responder_bundle at the end
            # of _connect_peer (NET-1: they used to be started here too, so two
            # servers read the same responder channel).

            async def _range_builder() -> None:
                await _run_range_builder(fetch_queue, shared_range_queue, stop_event)

            peer.protocol_tasks.append(
                asyncio.create_task(
                    _safe_run(_range_builder(), "range-builder", miniprotocol=False),
                    name=f"range-builder-{peer.address}",
                )
            )

            # Start shared processor task (non-producer only).
            # Producers use inline _on_block for synchronous nonce updates.
            is_producer = self._config.pool_keys is not None
            if self._processor_task is None and not is_producer:
                self._start_shared_block_processor(stop_event)

            # Nonce worker disabled -- on_block_adopted is called directly
            # in the shared block processor for immediate forge loop update.
            # The nonce worker pattern will be needed when blocks truly arrive
            # out-of-order from multiple peers and need sequential reordering.

        # --- Block-fetch ---
        # When producing blocks, use inline _on_block callback (old pattern)
        # so nonce updates happen synchronously in the block-fetch task.
        # This matches the 79fb652 architecture that achieved 35% forge rate.
        # Non-producing nodes use the shared queue for parallel multi-peer.
        is_producer = self._config.pool_keys is not None
        if is_producer and peer_addr != self._chain_sync_peer:
            # Non-chain-sync peers on a producer skip block-fetch but
            # MUST run keep-alive to prevent Haskell's inbound governor
            # from demoting the idle connection to Cold.
            from vibe.cardano.network.keepalive_protocol import run_keep_alive_client

            # Keep-alive client on initiator channel.
            peer.protocol_tasks.append(
                asyncio.create_task(
                    _safe_run(
                        run_keep_alive_client(
                            channels[KEEP_ALIVE_PROTOCOL_ID],
                            stop_event=stop_event,
                            interval=10.0,
                            peer_info=peer_addr,
                        ),
                        "keep-alive",
                    ),
                    name=f"keepalive-{peer.address}",
                )
            )

            # Responder bundle on resp_channels (bidirectional support).
            from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle

            if duplex:
                resp_tasks = await launch_responder_bundle(
                    resp_channels,
                    chain_db,
                    None,
                    stop_event,
                    peer_info=peer_addr,
                    peer_registry=self._peer_registry,
                    peer_sharing=ps_enabled,
                    failed=failed,
                )
                for t in resp_tasks:
                    peer.protocol_tasks.append(t)

            peer.mux_task = mux_task
            return

        # Each block is decoded on this connection as it arrives, as Haskell's
        # block-fetch codec does, so an undecodable block fails this
        # connection and its ranges go back for another fetch (LIVE-10).
        if is_producer:
            # Producer mode: blocks are stored by this connection's own inline
            # processor, for synchronous nonce updates (the 79fb652 pattern).
            inline_queue: asyncio.Queue[_FetchedBlock] = asyncio.Queue(maxsize=500)
            block_sink = _DecodingBlockSink(
                lambda b: self._decode_fetched_block(b, decode_body=False), inline_queue
            )
            self._start_inline_block_processor(peer, inline_queue, stop_event, chain_db)
        else:
            # Non-producer: the shared processor stores blocks from all peers.
            block_sink = _DecodingBlockSink(
                lambda b: self._decode_fetched_block(b, decode_body=True), shared_block_queue
            )

        async def _peer_block_fetch() -> None:
            await _run_peer_block_fetch(
                channels[BLOCK_FETCH_N2N_ID],
                peer_addr=peer_addr,
                range_queue=shared_range_queue,
                tracker=self._range_tracker,
                block_sink=block_sink,
                stop_event=stop_event,
            )

        peer.protocol_tasks.append(
            asyncio.create_task(
                _safe_run(_peer_block_fetch(), "block-fetch"),
                name=f"blockfetch-{peer.address}",
            )
        )

        # Keep-Alive (protocol 8): periodic pings to keep connection alive.
        # Reduced interval from 90s to 10s because we don't yet run the
        # responder side of keep-alive -- the Haskell node pings us but
        # we can't respond. Frequent client pings keep the connection
        # alive from our side despite the missing responder.
        peer.protocol_tasks.append(
            asyncio.create_task(
                _safe_run(
                    run_keep_alive_client(
                        channels[KEEP_ALIVE_PROTOCOL_ID],
                        stop_event=stop_event,
                        interval=10.0,
                        peer_info=peer_addr,
                    ),
                    "keep-alive",
                ),
                name=f"keepalive-{peer.address}",
            )
        )

        # Tx-Submission (protocol 4): respond to server's tx requests.
        # Server drives this protocol (pull-based). We provide empty
        # responses until the mempool is wired in.
        async def _on_request_tx_ids(
            blocking: bool, ack_count: int, req_count: int
        ) -> list[tuple[bytes, int]] | None:
            if blocking:
                # Block until we have txs -- for now, wait for stop.
                await stop_event.wait()
                return None
            return []

        async def _on_request_txs(
            txids: list[bytes],
        ) -> list[bytes]:
            return []

        peer.protocol_tasks.append(
            asyncio.create_task(
                _safe_run(
                    run_tx_submission_client(
                        channels[TX_SUBMISSION_N2N_ID],
                        on_request_tx_ids=_on_request_tx_ids,
                        on_request_txs=_on_request_txs,
                        stop_event=stop_event,
                    ),
                    "tx-submission",
                ),
                name=f"txsub-{peer.address}",
            )
        )

        # Launch responder bundle on resp_channels (bidirectional support).
        # This lets the peer pull headers, blocks, and txs from us, and
        # responds to keep-alive pings — preventing Haskell's inbound
        # governor from demoting us to Cold.
        from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle

        if duplex:
            resp_tasks = await launch_responder_bundle(
                resp_channels,
                chain_db,
                None,
                stop_event,
                peer_info=peer_addr,
                peer_registry=self._peer_registry,
                peer_sharing=ps_enabled,
                failed=failed,
            )
            for t in resp_tasks:
                peer.protocol_tasks.append(t)

        # Store the mux task -- peer_loop will await it instead of mux.run().
        peer.mux_task = mux_task

    def _decode_fetched_block(self, block_cbor: bytes, *, decode_body: bool) -> _FetchedBlock:
        """Decode one fetched block: the wire wrapper, the era and the header,
        and with ``decode_body`` the transactions.

        Runs on the connection that fetched the block (:class:`_DecodingBlockSink`),
        so any exception is that peer's decode failure. Block-fetch wraps the
        block in CBOR tag 24 ("encoded CBOR"); inside is ``[era_int,
        block_body]`` or a self-tagged ``CBORTag(era, block_body)``.

        Raises:
            ByronBlockNotSupported, UnsupportedEra: a block vibe cannot decode
                yet (not the peer's fault).
            Exception: anything else that fails to decode.
        """
        from vibe.cardano.consensus.hardfork.cardano.eras import era_of_block_tag
        from vibe.cardano.serialization import legacy_cbor
        from vibe.cardano.serialization.block import decode_block_header_from_array

        raw_wire = block_cbor
        decoded = legacy_cbor.loads(block_cbor)
        if hasattr(decoded, "tag") and decoded.tag == 24:
            inner = decoded.value
            if isinstance(inner, bytes):
                raw_wire = inner
                decoded = legacy_cbor.loads(inner)
            else:
                decoded = inner
        if isinstance(decoded, list) and len(decoded) >= 2 and isinstance(decoded[0], int):
            era_tag = decoded[0]
            block_body = decoded[1]
        elif hasattr(decoded, "tag"):
            era_tag = decoded.tag
            block_body = decoded.value
        else:
            raise ValueError(f"Unexpected block format: {type(decoded)}")
        era, _is_ebb = era_of_block_tag(era_tag)
        # A Byron block raises ByronBlockNotSupported here; Byron decoding
        # is m7.2.13.
        hdr = decode_block_header_from_array(block_body, era)
        body = None
        if decode_body:
            from vibe.cardano.serialization.transaction import decode_block_body_from_array

            # Decode the body only if the block has transactions. During bulk
            # sync (far from tip), skip pycardano parsing for speed.
            tx_bodies_raw = block_body[1] if len(block_body) > 1 else []
            if hasattr(tx_bodies_raw, "__len__") and len(tx_bodies_raw) > 0:
                peer_tip = self.peer_tip_block_no_tvar.value
                near_tip = peer_tip > 0 and hdr.block_number >= peer_tip - 1000
                body = decode_block_body_from_array(block_body, era, skip_pycardano=not near_tip)
        return _FetchedBlock(
            raw_block=raw_wire, era=era, block_body=block_body, hdr=hdr, body=body
        )

    def _fork_block_processor(
        self, label: str, coro: Coroutine[Any, Any, None]
    ) -> asyncio.Task[None]:
        """Start a block processor as a linked task: its failure ends the node.

        Haskell forks ``addBlockRunner`` with ``forkLinkedThread`` on the
        ChainDB's registry (Storage/ChainDB/Impl/Background.hs:107-110,
        ``launch`` :141-143), so an exception it lets out is re-raised in the
        node's main thread. Without a registry (``fork_linked_task`` is
        ``None``) it is a plain task, and its exception stays on the task.
        """
        if self._fork_linked_task is None:
            return asyncio.create_task(coro, name=label)
        return self._fork_linked_task(label, coro)

    def _start_shared_block_processor(self, stop_event: asyncio.Event) -> asyncio.Task[None]:
        """Fork the shared processor (non-producers), the node's ``addBlockRunner`` stand-in."""
        task = self._fork_block_processor(
            ADD_BLOCK_RUNNER, self._shared_block_processor(stop_event)
        )
        self._processor_task = task
        return task

    def _start_inline_block_processor(
        self,
        peer: _PeerConnection,
        queue: asyncio.Queue[_FetchedBlock],
        stop_event: asyncio.Event,
        chain_db: Any,
    ) -> asyncio.Task[None]:
        """Fork a producer connection's inline processor; disconnecting cancels it."""
        task = self._fork_block_processor(
            f"{ADD_BLOCK_RUNNER}.inline-{peer.address}",
            self._inline_block_processor(queue, stop_event, chain_db),
        )
        peer.protocol_tasks.append(task)
        return task

    async def _inline_block_processor(
        self, queue: asyncio.Queue[_FetchedBlock], stop_event: asyncio.Event, chain_db: Any
    ) -> None:
        """Store one producer connection's fetched blocks in order.

        On stop, or when the connection's tasks are cancelled, the blocks
        already fetched are still stored, as the block-fetch client's own
        processor did before.
        """
        blocks_stored = [0]

        async def _drain() -> None:
            while not queue.empty():
                await self._process_block_inline(queue.get_nowait(), chain_db, blocks_stored)

        try:
            while not stop_event.is_set():
                try:
                    fetched = await asyncio.wait_for(queue.get(), timeout=0.5)
                except TimeoutError:
                    continue
                await self._process_block_inline(fetched, chain_db, blocks_stored)
        except asyncio.CancelledError:
            await _drain()
            raise
        await _drain()

    async def _process_block_inline(
        self,
        fetched: _FetchedBlock,
        chain_db: Any,
        blocks_stored: list[int],
    ) -> None:
        """Process a single block inline (producer mode).

        The block was decoded (header only) on its connection
        (:meth:`_decode_fetched_block`). Full body decode is deferred to the
        shared processor path which handles validation and ledger state
        updates.

        Delegation cert tracking uses the lightweight ``apply_certs_from_block_body``
        which scans raw tx body maps for key 4 — only blocks with certs pay the
        decode cost. Cert tracking is skipped during bulk sync (>1000 blocks behind
        tip) since we can't forge until synced anyway.
        """
        from vibe.cardano.serialization import legacy_cbor

        try:
            era = fetched.era
            raw_block = fetched.raw_block
            hdr = fetched.hdr
            slot = hdr.slot
            block_number = hdr.block_number
            prev_hash = hdr.prev_hash or b"\x00" * 32
            block_hash = hdr.hash
            hdr_cbor = hdr.header_cbor

            if chain_db is not None:
                header_cbor_wrapped = [int(era), legacy_cbor.CBORTag(24, hdr_cbor)]
                hdr_vrf_out = getattr(hdr, "vrf_output", None)
                result = await chain_db.add_block_async(
                    slot=slot,
                    block_hash=block_hash,
                    predecessor_hash=prev_hash,
                    block_number=block_number,
                    cbor_bytes=raw_block,
                    header_cbor=header_cbor_wrapped,
                    vrf_output=hdr_vrf_out,
                )

                if result.adopted and self._block_received_event is not None:
                    self._block_received_event.set()

            # Delegation cert tracking — only near tip (within 1000 blocks).
            # During bulk sync, certs are tracked by the shared processor path.
            # VNODE-416 Phase 2B: route through ``apply_adopted_block`` so
            # opcert_counters, journal append, and the SnapShots rotation
            # all fire from the same single-writer entry point.
            peer_tip_bn = self.peer_tip_block_no_tvar.value
            near_tip = peer_tip_bn == 0 or block_number >= peer_tip_bn - 1000
            if self._node_kernel is not None:
                # ``apply_adopted_block`` accepts ``block_body`` as the raw
                # CBOR array (scanned for key-4 certs) and uses ``hdr`` via
                # ``block_body[0]`` for opcert extraction. It was decoded with
                # the header on the fetching connection.
                inline_body_arr = fetched.block_body

                from .ledger_updater import apply_adopted_block

                try:
                    await apply_adopted_block(
                        node_kernel=self._node_kernel,
                        ledger_db=(self._chain_db.ledger_db if self._chain_db else None),
                        block_body=inline_body_arr,
                        slot=slot,
                        epoch_cursor=self._inline_epoch_cursor,
                        epoch_length=self._config.epoch_length,
                        body=None,  # producer path does not full-decode txs
                        track_certs=near_tip,
                        near_tip=near_tip,
                        rollback_depth=(result.rollback_depth if chain_db is not None else 0),
                        path_label="inline",
                    )
                except Exception:
                    # Single-writer assert / unwind errors must surface --
                    # use exc_info so we don't lose the stack.
                    logger.error(
                        "apply_adopted_block (inline) failed at slot %d",
                        slot,
                        exc_info=True,
                    )
                    raise

            # Detect epoch boundary. The stake distribution from nesPd
            # is authoritative and doesn't need recomputation — it already
            # includes the correct per-pool totals with UTxO + rewards.
            # Live delegation tracking will update it incrementally as
            # new certs arrive in blocks.
            epoch = slot // self._config.epoch_length
            if self._last_inline_epoch is None:
                self._last_inline_epoch = epoch
            if epoch > self._last_inline_epoch:
                self._last_inline_epoch = epoch

            blocks_stored[0] += 1
            # Haskell-matching block-fetch event for log correlation
            if blocks_stored[0] % 1000 == 0:
                logger.info(
                    "BlockFetch.Client.CompletedBlockFetch: hash=%s slot=%d peer=inline",
                    block_hash.hex()[:16],
                    slot,
                )
                logger.info(
                    "Block-fetch: %d blocks stored (block #%d at slot %d, %s)",
                    blocks_stored[0],
                    block_number,
                    slot,
                    era.name,
                )
            else:
                logger.debug(
                    "BlockFetch.Client.CompletedBlockFetch: hash=%s slot=%d peer=inline",
                    block_hash.hex()[:16],
                    slot,
                )
        except Exception as exc:
            # addBlockRunner catches nothing (Background.hs:684-719): a
            # storage failure ends the node. Other errors are still dropped
            # until M7.6.9 deletes this catch-all (gap entry "Storage — the
            # legacy block processor catches every non-storage exception").
            if is_storage_failure(exc):
                raise
            logger.error("Block process error: %s", exc, exc_info=True)

    async def _shared_block_processor(self, stop_event: asyncio.Event) -> None:
        """Pull blocks from shared_block_queue, validate, and store.

        Single processor for all peers — blocks arrive in any order,
        ChainDB handles out-of-order chain selection. Each block was decoded
        on the connection that fetched it (:class:`_DecodingBlockSink`), so a
        block that does not decode never gets here: it fails its peer.
        """
        from vibe.cardano.serialization import legacy_cbor

        chain_db = self._chain_db
        block_queue = self._shared_block_queue
        _blocks_stored = 0

        while not stop_event.is_set():
            try:
                fetched: _FetchedBlock = await asyncio.wait_for(block_queue.get(), timeout=0.5)
            except TimeoutError:
                continue

            try:
                raw_block = fetched.raw_block
                era = fetched.era
                block_body = fetched.block_body
                hdr = fetched.hdr
                body = fetched.body
                slot = hdr.slot
                block_number = hdr.block_number
                prev_hash = hdr.prev_hash or b"\x00" * 32
                block_hash = hdr.hash
                hdr_cbor = hdr.header_cbor
                peer_tip = self.peer_tip_block_no_tvar.value
                near_tip = peer_tip > 0 and block_number >= peer_tip - 1000
                # No ledger validation runs here until the validation cutover
                # (rework plan §4.4, m7.6.9): Haskell applies the ledger rules
                # inside ChainSel, not in the fetch loop.

                # Store in ChainDB FIRST so apply_adopted_block sees
                # rollback_depth from the chain selection result (VNODE-416
                # Phase 2A Delta-D ordering).
                result = None
                if chain_db is not None:
                    header_cbor_wrapped = [int(era), legacy_cbor.CBORTag(24, hdr_cbor)]
                    hdr_vrf_out = getattr(hdr, "vrf_output", None)
                    result = await chain_db.add_block_async(
                        slot=slot,
                        block_hash=block_hash,
                        predecessor_hash=prev_hash,
                        block_number=block_number,
                        cbor_bytes=raw_block,
                        header_cbor=header_cbor_wrapped,
                        vrf_output=hdr_vrf_out,
                    )

                    if result.adopted and self._block_received_event is not None:
                        self._block_received_event.set()

                # VNODE-416 Phase 2B: route UTxO / cert / opcert / snapshot
                # bookkeeping through the unified apply path.  This replaces
                # the previously-silent manual ``apply_block`` +
                # ``apply_certs_from_block_body`` + epoch-boundary recompute
                # block.  Exceptions surface (loud) so any single-writer or
                # journal error is observable.
                if self._node_kernel is not None:
                    from .ledger_updater import apply_adopted_block

                    try:
                        await apply_adopted_block(
                            node_kernel=self._node_kernel,
                            ledger_db=(chain_db.ledger_db if chain_db is not None else None),
                            block_body=block_body,
                            slot=slot,
                            epoch_cursor=self._shared_epoch_cursor,
                            epoch_length=self._config.epoch_length,
                            body=body,
                            track_certs=True,
                            near_tip=near_tip,
                            rollback_depth=(result.rollback_depth if result is not None else 0),
                            path_label="shared",
                        )
                    except Exception:
                        logger.error(
                            "apply_adopted_block (shared) failed at slot %d",
                            slot,
                            exc_info=True,
                        )
                        raise

                _blocks_stored += 1
                tx_count = (
                    len(block_body[1])
                    if len(block_body) > 1 and isinstance(block_body[1], list)
                    else 0
                )
                # Haskell-matching block-fetch event for log correlation
                if _blocks_stored % 1000 == 0:
                    logger.info(
                        "BlockFetch.Client.CompletedBlockFetch: hash=%s slot=%d peer=shared",
                        block_hash.hex()[:16],
                        slot,
                    )
                else:
                    logger.debug(
                        "BlockFetch.Client.CompletedBlockFetch: hash=%s slot=%d peer=shared",
                        block_hash.hex()[:16],
                        slot,
                    )
                if _blocks_stored % 1000 == 0:
                    logger.info(
                        "Block-fetch: %d blocks stored (block #%d at slot %d, %s)",
                        _blocks_stored,
                        block_number,
                        slot,
                        era.name,
                    )
                elif _blocks_stored % 100 == 1 or _blocks_stored <= 5:
                    logger.debug(
                        "Block #%d stored at slot %d (%s, %d txs, %d bytes) [%d total]",
                        block_number,
                        slot,
                        era.name,
                        tx_count,
                        len(raw_block),
                        _blocks_stored,
                        extra={
                            "event": "block.stored",
                            "block_number": block_number,
                            "slot": slot,
                            "era": era.name,
                            "tx_count": tx_count,
                            "size_bytes": len(raw_block),
                            "hash": block_hash.hex()[:16],
                            "total_stored": _blocks_stored,
                        },
                    )
            except Exception as exc:
                # As in _process_block_inline: a storage failure ends the node
                # (addBlockRunner, Background.hs:684-719); the rest is the
                # legacy catch-all M7.6.9 deletes.
                if is_storage_failure(exc):
                    raise
                logger.error(
                    "Block process error: %s",
                    exc,
                    exc_info=True,
                )
                import os

                if os.environ.get("VIBE_STRICT_SYNC", "").lower() in (
                    "1",
                    "true",
                    "yes",
                ):
                    raise

    async def _nonce_worker(self, stop_event: asyncio.Event) -> None:
        """No-op stub — nonce is now tracked atomically inside ChainDB.add_block().

        Retained to avoid attribute errors from existing task references.
        """
        return

    async def _disconnect_peer(self, peer: _PeerConnection) -> None:
        """Tear down a peer's multiplexer and bearer."""
        logger.info(
            "Peer %s disconnected",
            peer.address,
            extra={"event": "peer.disconnect", "peer": str(peer.address)},
        )
        # Unregister peer from peer sharing registry
        from vibe.cardano.node.peer_registry import PeerAddress as _PSAddr

        try:
            self._peer_registry.remove_peer(_PSAddr(ip=peer.address.host, port=peer.address.port))
        except Exception:
            pass  # best-effort cleanup
        # If this was the chain-sync peer, clear so next connecting peer takes over
        if self._chain_sync_peer == str(peer.address):
            logger.info(
                "Chain-sync peer %s disconnected — next peer will take over",
                peer.address,
            )
            self._chain_sync_peer = None
            # Reset processor/nonce tasks so they restart with the new chain-sync peer
            self._processor_task = None
            self._nonce_worker_task = None
        # Signal miniprotocol runners to stop.
        if peer.stop_event is not None:
            peer.stop_event.set()
            peer.stop_event = None
        # Cancel all tracked protocol tasks to prevent orphaned coroutines
        for t in peer.protocol_tasks:
            if not t.done():
                t.cancel()
        for t in peer.protocol_tasks:
            try:
                await t
            except asyncio.CancelledError, Exception:
                pass
        peer.protocol_tasks = []
        if peer.mux is not None:
            try:
                await peer.mux.close()
            except Exception:
                pass
            peer.mux = None
        if peer.mux_task is not None and not peer.mux_task.done():
            peer.mux_task.cancel()
            try:
                await peer.mux_task
            except asyncio.CancelledError, Exception:
                pass
            peer.mux_task = None
        if peer.bearer is not None:
            try:
                await peer.bearer.close()
            except Exception:
                pass
            peer.bearer = None
        peer.connected = False
