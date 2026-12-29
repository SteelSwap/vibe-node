"""Peer connection management with automatic reconnect.

Manages outbound N2N peer connections: TCP connect, multiplexer setup,
handshake, miniprotocol launch, and reconnect with exponential backoff.

Haskell references:
    - Ouroboros.Network.Diffusion.P2P -- P2P governor for outbound connections
    - Ouroboros.Network.PeerSelection.Governor.ActivePeers -- backoff logic
"""

from __future__ import annotations

import asyncio
import dataclasses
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
from vibe.cardano.network.peer_selection.governor.types import REPROMOTE_ERROR_DELAY
from vibe.cardano.network.peersharing import PeerAddress as SockAddr
from vibe.cardano.network.txsubmission.codec import TX_SUBMISSION_N2N_ID
from vibe.core.multiplexer import (
    Bearer,
    BearerClosedError,
    Multiplexer,
    MuxClosedError,
)

from .config import NodeConfig, PeerAddress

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
    # The address the node's known peers know this peer by (``SockAddr``):
    # the configured IP, or the address a domain resolved to at the last
    # connect. None until known.
    share_addr: SockAddr | None = None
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


@dataclass(frozen=True)
class _RootFlags:
    """A configured peer's root kinds, as the governor's root sets hold them."""

    local: Any = None  # the local root's PeerAdvertise, or None
    public: Any = None  # the public root's PeerAdvertise, or None
    bootstrap: bool = False


def _topology_root_flags(topology: Any) -> dict[str, _RootFlags]:
    """Each dialled peer (``host:port`` as :func:`vibe.cardano.node.__main__.topology_peers`
    spells it) with its root kinds and advertise flags.

    The local roots carry their group's ``advertise`` (``LocalRootConfig``'s
    ``peerAdvertise``), the public roots theirs, and bootstrap peers none
    (``toAdvertisePeersMap`` gives them ``DoNotAdvertisePeer``). Haskell
    inserts these into the known peers from the governor's local-roots
    monitor and public-roots job; ``producer_addresses`` is
    ``producerAddresses`` (cardano-node Topology.hs:94-125).

    The local roots are the groups as ``LocalRootPeers.fromGroups`` keeps
    them (vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/LocalRootPeers.hs:159-180):
    walking the groups in order, a peer an earlier group lists is dropped
    from a later one (the first group's flag wins), and a group whose warm
    valency ``min w (size g')`` or hot valency ``min h w'`` comes out 0 is
    dropped whole, its peers still counting as seen. A dropped peer is no
    local root. Haskell runs this on the resolved addresses; this runs it on
    the configured ``host:port`` spellings, so two spellings that resolve to
    one address are not merged.
    """
    if topology is None:
        return {}
    from vibe.cardano.node.topology import (
        RelayAccessAddress,
        RelayAccessDomain,
        UseBootstrapPeers,
        producer_addresses,
        show_ip,
    )

    def key(ap: Any) -> str | None:
        if isinstance(ap, RelayAccessDomain):
            return f"{ap.domain.removesuffix('.')}:{ap.port}"
        if isinstance(ap, RelayAccessAddress):
            return f"{show_ip(ap.ip)}:{ap.port}"
        return None  # an SRV domain is not dialled

    out: dict[str, _RootFlags] = {}
    local, public = producer_addresses(topology)
    seen: set[str] = set()
    for hot, warm, group in local:
        keyed = [(k, cfg) for ap, cfg in group.items() if (k := key(ap)) is not None]
        kept = {k: cfg for k, cfg in keyed if k not in seen}
        seen.update(k for k, _cfg in keyed)
        warm_valency = min(warm, len(kept))
        if warm_valency <= 0 or min(hot, warm_valency) <= 0:
            continue
        for k, cfg in kept.items():
            out[k] = dataclasses.replace(out.get(k, _RootFlags()), local=cfg.peer_advertise)
    for ap, adv in public.items():
        if (k := key(ap)) is not None:
            out[k] = dataclasses.replace(out.get(k, _RootFlags()), public=adv)
    if isinstance(topology.extra_config, UseBootstrapPeers):
        for ap in topology.extra_config.peers:
            if (k := key(ap)) is not None:
                out[k] = dataclasses.replace(out.get(k, _RootFlags()), bootstrap=True)
    return out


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


def decode_fetched_block(block_cbor: bytes) -> Any:
    """Decode one fetched block into the :class:`HardForkBlock` ChainSel takes.

    ``block_cbor`` is the ``MsgBlock``'s block item as it came off the wire,
    ``tag24(bytes)``, which is what ``run_block_fetch_pipelined`` hands its
    block queue. The tag-24 wrapper is read, and the whole of its bytes is the
    disk envelope with the era block's own decoder
    (``decode_n2n_block_strict``); leftover bytes inside fail with ``trailing
    bytes in CBOR-in-CBOR``, as ``fromSerialised`` fails them, and anything
    after the item fails ``decode_full``.

    Haskell: ``decodeNodeToNode ccfg _ = unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)``
    (ouroboros-consensus ``.../HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:118-123``),
    as :func:`vibe.cardano.network.blockfetch_client.read_cardano_block` decodes
    it for the ported block-fetch client. (M7.8.9's live check found that the
    previous version read the queue's bytes as the bytes *inside* tag 24, so
    every block from a Haskell peer failed with ``expected list len`` at
    offset 0 and vibe never synced on the devnet.)

    Raises:
        ByronBlockNotSupported: a Byron block before ``register_byron_codecs``
            ran (the node registers them at start, ``run.py``).
        UnsupportedEra: a Dijkstra block (no consensus block yet).
        Exception: anything else that fails to decode.
    """
    from vibe.cardano.binary.decoder import decode_full
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import hard_fork_block
    from vibe.cardano.serialization.cardano_block import MIN_VERSION, decode_n2n_block_strict

    envelope, value = decode_full(MIN_VERSION, "CardanoBlock", decode_n2n_block_strict, block_cbor)
    return hard_fork_block(envelope.era_index, value, envelope)


@dataclass(frozen=True, slots=True)
class _FetchedBlock:
    """A block decoded on the connection that fetched it, with that connection's
    ``addFetchedBlock`` (``None`` without a ChainDB).

    ``block`` is the :class:`HardForkBlock`; ``add`` is the function
    ``mkAddFetchedBlock`` allocated for the connection
    (:meth:`PeerManager._mk_add_fetched_block`).
    """

    block: Any
    add: Any = None

    def point(self) -> Any:
        from vibe.cardano.network.block import Point

        fields = self.block.get_header_fields()
        return Point(slot=fields.slot, hash=fields.hash)


class _CloseConnectionPunishment:
    """Interim (vibe-only) ``disconnect`` of one fetched block: close the sending connection.

    Haskell's ``disconnect`` is ``mkPunishThisThread``
    (``Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:48-53``), taken in
    the peer's own fetch-client thread: ChainSel throws
    ``PeerSentAnInvalidBlockException`` to it and the peer's connection ends.
    The legacy ``PeerManager`` runs every peer's block fetch on one event
    loop, so a throw to that thread would end every peer and the receive
    thread. This punishment sets the connection's ``failed`` event instead,
    on the connection's own loop (``call_soon_threadsafe``: ChainSel enacts
    it on its own thread), which closes only that connection, as the
    exception does; ``_peer_loop`` then reconnects. A loop that has closed
    has no connection left to close, as a throw to a finished thread does
    nothing. Storage gap entry "the legacy ``PeerManager`` punishes an
    invalid block by closing the peer's connection"; M7.7.12c swaps in
    ``mkPunishThisThread`` on the per-peer threads.
    """

    __slots__ = ("_blk", "_failed", "_loop", "_peer")

    def __init__(
        self, peer: str, failed: asyncio.Event, loop: asyncio.AbstractEventLoop, blk: Any
    ) -> None:
        self._peer = peer
        self._failed = failed
        self._loop = loop
        self._blk = blk

    async def enact(self, invalidity: Any) -> None:
        fields = self._blk.get_header_fields()
        logger.warning(
            "Peer %s sent an invalid block (%s) at slot %d, hash %s: closing its connection",
            self._peer,
            getattr(invalidity, "value", invalidity),
            fields.slot,
            fields.hash.hex(),
            extra={
                "event": "blockfetch.peer_sent_invalid_block",
                "peer": self._peer,
                "invalidity": getattr(invalidity, "value", str(invalidity)),
                "slot": fields.slot,
                "hash": fields.hash.hex(),
            },
        )
        try:
            self._loop.call_soon_threadsafe(self._failed.set)
        except RuntimeError:
            pass  # the connection's loop is closed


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

    A Dijkstra block, or a Byron block before the Byron codecs are
    registered, is not a decode failure: vibe has no decoder for it
    (:class:`~vibe.cardano.consensus.hardfork.cardano.eras.UnsupportedEra`,
    :class:`~vibe.cardano.consensus.hardfork.cardano.eras.ByronBlockNotSupported`),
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


def _block_fetch_interface(config: NodeConfig, chain_db: Any) -> Any:
    """The block-fetch interface whose ``mkAddFetchedBlock`` the connections use.

    ``mkBlockFetchConsensusInterface`` over ``defaultChainDbView chainDB``
    with the node's ``DiffusionPipeliningOn`` (``Consensus/Config.hs:81``;
    ``runWith`` passes it, ``Consensus/Node.hs:481``, at ``:601``) and
    ``mkForDiffusionPipelining`` for the Cardano block. The legacy
    ``PeerManager`` runs no fetch decision (the shared range queue stands in
    until M7.7.12c), so the decision's inputs are stand-ins that refuse to
    be read; only ``mkAddFetchedBlock`` is used.

    Haskell: ``initInternalState``'s ``blockFetchInterface`` (ouroboros-consensus
    ``.../Ouroboros/Consensus/NodeKernel.hs:463-532``).
    """
    from vibe.cardano.consensus.blockchain_time import SystemStart
    from vibe.cardano.consensus.hardfork.cardano.chain_sel import CARDANO_DIFFUSION_PIPELINING
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
        DiffusionPipeliningSupport,
        default_chain_db_view,
        estimate_block_size,
        mk_block_fetch_consensus_interface,
    )
    from vibe.cardano.network.chainsync_client_state import (
        new_chain_sync_client_handle_collection,
    )
    from vibe.cardano.storage.chain_db.invalid_block_punishment import (
        mk_for_diffusion_pipelining,
    )

    def no_fetch_decision(*_args: Any) -> Any:
        raise NotImplementedError("the legacy PeerManager runs no fetch decision (M7.7.12c)")

    pinfo = config.protocol_info
    bcfg = None if pinfo is None else pinfo.pinfo_config.block
    return mk_block_fetch_consensus_interface(
        bcfg,
        default_chain_db_view(chain_db),
        new_chain_sync_client_handle_collection(),
        estimate_block_size,
        no_fetch_decision,
        DiffusionPipeliningSupport.DIFFUSION_PIPELINING_ON,
        mk_pipelining_punishment=lambda _tx: mk_for_diffusion_pipelining(
            CARDANO_DIFFUSION_PIPELINING
        ),
        chain_comparison=no_fetch_decision,  # type: ignore[arg-type]
        system_start=SystemStart(config.system_start),
    )


def _log_fetched(fetched: _FetchedBlock, n: int, path: str) -> None:
    """The legacy block-fetch progress lines, for log correlation."""
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra

    fields = fetched.block.get_header_fields()
    level = logging.INFO if n % 1000 == 0 else logging.DEBUG
    logger.log(
        level,
        "BlockFetch.Client.CompletedBlockFetch: hash=%s slot=%d peer=%s",
        fields.hash.hex()[:16],
        fields.slot,
        path,
    )
    if n % 1000 == 0:
        logger.info(
            "Block-fetch: %d blocks handed to the ChainDB (block #%d at slot %d, %s)",
            n,
            fields.block_no,
            fields.slot,
            CardanoEra(fetched.block.era_index).name,
        )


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

    Fetched blocks go to the ported ChainDB through the block-fetch
    interface's ``mkAddFetchedBlock`` (``addBlockAsync`` with the
    diffusion-pipelining punishment, ``_fetch_interface``), one allocation
    per connection, as ``bracketFetchClient`` allocates the policy per peer
    (ouroboros-network ``BlockFetch/ClientRegistry.hs:75``, lines 116-117).

    Args:
        config: Node configuration (for network_magic and peer list).
        chain_db: the ported ChainDB the fetched blocks are added to.
        known_points: what chain-sync offers in ``MsgFindIntersect``,
            evaluated at each connect (``findIntersectionTop`` reads the
            current chain each time a client starts). Without it,
            :attr:`known_points`.
    """

    __slots__ = (
        "_config",
        "_chain_db",
        "_fetch_interface",
        "_peers",
        "_stopped",
        "_tasks",
        "_known_points",
        "_known_points_provider",
        "_block_received_event",
        "_shared_range_queue",
        "_shared_block_queue",
        "_processor_task",
        "_processors",
        "_nonce_worker_task",
        "_range_tracker",
        "_chain_sync_peer",
        "_block_notify",
        "peer_tip_block_no_tvar",
        "_governor",
        "_peer_sharing_api",
        "_root_flags",
        "_resolved",
        "_fork_linked_task",
    )

    def __init__(
        self,
        config: NodeConfig,
        chain_db: Any = None,
        block_received_event: Any = None,
        fork_linked_task: ForkLinkedTask | None = None,
        known_points: Callable[[], list[Any]] | None = None,
        governor: Any = None,
        peer_sharing_api: Any = None,
    ) -> None:
        self._config = config
        # The node-wide peer-selection governor (its known peers decide what
        # every peer-sharing server shares) and the PeerSharingAPI the
        # outbound connections' servers answer with. The node owns both and
        # gives the same ones to the inbound server. None (tools, unit
        # tests): no known-peer events, and the servers share nothing.
        self._governor = governor
        self._peer_sharing_api = peer_sharing_api
        # Each configured peer's root kinds and advertise flags, from the
        # topology; and the address each configured peer resolved to.
        self._root_flags = _topology_root_flags(config.topology)
        self._resolved: dict[str, SockAddr] = {}
        # The node passes NodeThreads.fork_linked_task (bound to the receive
        # loop), so a block processor that dies ends the node; without it
        # (tools, unit tests) a processor is a plain task whose exception
        # stays on the task.
        self._fork_linked_task = fork_linked_task
        self._chain_db = chain_db
        # The strict Shelley-based block decoders the fetched blocks are read
        # with (idempotent; the ChainDB's codec registers them too). Byron's
        # are registered by the node's start (run.py, register_byron_codecs).
        from vibe.cardano.ledger.eras.block import register_block_decoders

        register_block_decoders()
        self._fetch_interface = (
            None if chain_db is None else _block_fetch_interface(config, chain_db)
        )
        self._peers: dict[str, _PeerConnection] = {}
        self._stopped = False
        self._tasks: list[asyncio.Task[None]] = []
        self._known_points: list[Any] = []
        self._known_points_provider = known_points
        # threading.Event — set when a new block is processed,
        # wakes the forge thread to check leadership immediately.
        self._block_received_event = block_received_event
        # Multi-peer shared state
        self._shared_range_queue: asyncio.Queue | None = None
        self._shared_block_queue: asyncio.Queue | None = None
        self._processor_task: asyncio.Task | None = None
        # Every shared processor started, until it ends: a chain-sync peer's
        # disconnect clears ``_processor_task`` (the next peer starts a new
        # one) while the old one may still be draining; ``stop`` cancels and
        # awaits them all, so none is left pending when the loop closes.
        self._processors: set[asyncio.Task[None]] = set()
        self._nonce_worker_task: asyncio.Task | None = None
        self._range_tracker: _RangeTracker | None = None
        self._chain_sync_peer: str | None = None
        self._block_notify = asyncio.Event()
        # Best known peer tip block number — updated by chain-sync client
        # when it receives headers. Read by forge loop to avoid forging
        # on a chain that's behind the peer tip (would be orphaned).
        from vibe.core.stm import TVar

        self.peer_tip_block_no_tvar: TVar = TVar(0)

    @property
    def known_points(self) -> list[Any]:
        """The points chain-sync offers now: the provider's, else the ones set."""
        if self._known_points_provider is not None:
            return self._known_points_provider()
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
        """Report the roots to the governor, then start connection tasks for all registered peers."""
        self._report_initial_roots()
        for peer_id, peer in self._peers.items():
            task = asyncio.create_task(self._peer_loop(peer), name=f"peer-{peer_id}")
            self._tasks.append(task)
            peer.task = task

    async def stop(self) -> None:
        """Disconnect all peers, cancel the reconnect loops and the shared block processors.

        Every task the manager started is cancelled and awaited here, so
        none is left pending when the receive thread's loop closes (Haskell's
        ``ResourceRegistry`` closes the threads it forked before
        ``withRegistry`` returns). A processor's exception was already linked
        to the node's registry when it ended (``fork_linked_task``).
        """
        self._stopped = True
        for peer in self._peers.values():
            await self._disconnect_peer(peer)
            if peer.task is not None and not peer.task.done():
                peer.task.cancel()
                try:
                    await peer.task
                except asyncio.CancelledError, Exception:
                    pass
        processors = list(self._processors)
        for t in processors:
            t.cancel()
        if processors:
            await asyncio.gather(*processors, return_exceptions=True)
        self._processor_task = None

    # -- the governor's known peers (M7.7.5f) --------------------------------

    def _report_initial_roots(self) -> None:
        """Give the governor the roots configured by IP address.

        A peer configured by IP address is known from the start; one
        configured by domain becomes known at its first connect, keyed by the
        address it resolved to (gap entry "local roots given by domain are
        known peers only after their first connect").
        """
        for peer in self._peers.values():
            try:
                peer.share_addr = SockAddr.from_socket(peer.address.host, peer.address.port)
            except ValueError:
                continue  # a domain: resolved at connect
            self._resolved[str(peer.address)] = peer.share_addr
        self._report_roots()

    def _report_roots(self) -> None:
        """Give the governor the roots whose addresses are known.

        The public config roots and bootstrap peers first (``jobReqPublicRootPeers``),
        then the local roots (Cardano's ``localRoots`` monitor). An address
        that is both is given to both; the governor keeps the local and
        public sets apart as Haskell does (each completion drops the local
        roots from the extra peers), so it keeps its local root's advertise
        flag on every later report too.
        """
        if self._governor is None:
            return
        local: dict[SockAddr, Any] = {}
        public: dict[SockAddr, Any] = {}
        bootstrap: set[SockAddr] = set()
        for host_port, addr in self._resolved.items():
            flags = self._root_flags.get(host_port)
            if flags is None:
                continue
            if flags.local is not None:
                local[addr] = flags.local
            if flags.public is not None:
                public[addr] = flags.public
            if flags.bootstrap:
                bootstrap.add(addr)
        self._governor.public_roots(public, bootstrap)
        self._governor.local_roots(local)

    def _report_connection_success(
        self, peer: _PeerConnection, writer: Any, peer_sharing: Any
    ) -> None:
        """The handshake of an outbound connection succeeded.

        The governor's cold-to-warm completion (``jobPromoteColdPeer``) and,
        because vibe starts the hot protocols at once, its warm-to-hot one
        (``jobPromoteWarmPeer``: the fail count clears after 120 s of this
        connection). A peer configured by domain is keyed by the address it
        resolved to (the socket's peer name).
        """
        if self._governor is None:
            return
        try:
            addr = SockAddr.from_socket(peer.address.host, peer.address.port)
        except ValueError:
            # A domain: key it by this connection's peer address.
            peername = writer.get_extra_info("peername")
            try:
                addr = SockAddr.from_socket(peername[0], peer.address.port)
            except TypeError, IndexError, ValueError:
                return
        if self._resolved.get(str(peer.address)) != addr:
            self._resolved[str(peer.address)] = addr
            self._report_roots()
        peer.share_addr = addr
        self._governor.promote_cold_done(peer.share_addr, peer_sharing)
        self._governor.promote_warm_done(peer.share_addr)

    def _report_connection_failure(self, peer: _PeerConnection, was_connected: bool) -> None:
        """A connection ended that the node did not end.

        Before the handshake completed it is the cold-to-warm failure
        (``jobPromoteColdPeer``'s handler); after, the asynchronous demotion to
        cold (``Monitor.connections``), with the error re-promote delay.
        Either way the peer's fail count goes up, so it is not shared until
        it has been connected for 120 s again.
        """
        if self._governor is None or peer.share_addr is None:
            return
        if was_connected:
            self._governor.demoted_to_cold(peer.share_addr, REPROMOTE_ERROR_DELAY)
        else:
            self._governor.promote_cold_failed(peer.share_addr)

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
            cancelled = False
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
                cancelled = True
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
                was_connected = peer.connected
                peer.connected = False
                await self._disconnect_peer(peer)
                # Every end of a connection the node did not ask for is a
                # failure to the governor; shutdown is not.
                if not cancelled and not self._stopped:
                    self._report_connection_failure(peer, was_connected)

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
            self._report_connection_success(peer, writer, agreed.peer_sharing)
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
        peer_addr = str(peer.address)
        add_fetched_block = self._mk_add_fetched_block(peer_addr, failed)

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
                            known_points=self.known_points,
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
                    peer_sharing_api=self._peer_sharing_api,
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
        def _decode(b: bytes) -> _FetchedBlock:
            return _FetchedBlock(decode_fetched_block(b), add_fetched_block)

        if is_producer:
            # Producer mode: this connection's own inline processor hands its
            # blocks to the ChainDB, in order.
            inline_queue: asyncio.Queue[_FetchedBlock] = asyncio.Queue(maxsize=500)
            block_sink = _DecodingBlockSink(_decode, inline_queue)
            self._start_inline_block_processor(peer, inline_queue, stop_event)
        else:
            # Non-producer: the shared processor hands on blocks from all peers.
            block_sink = _DecodingBlockSink(_decode, shared_block_queue)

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
                peer_sharing_api=self._peer_sharing_api,
                peer_sharing=ps_enabled,
                failed=failed,
            )
            for t in resp_tasks:
                peer.protocol_tasks.append(t)

        # Store the mux task -- peer_loop will await it instead of mux.run().
        peer.mux_task = mux_task

    def _mk_add_fetched_block(self, peer_addr: str, failed: asyncio.Event) -> Any:
        """This connection's ``addFetchedBlock``; ``None`` without a ChainDB.

        ``mkAddFetchedBlock`` runs once per connection, so each peer has its
        own pipelining punishment state (``bracketFetchClient`` allocates the
        policy per peer, ``BlockFetch/ClientRegistry.hs:75``, lines 116-117). Its
        ``disconnect`` is the interim :class:`_CloseConnectionPunishment` of
        this connection, bound to the running loop.

        Haskell: ``mkAddFetchedBlock`` (ouroboros-consensus
        ``.../MiniProtocol/BlockFetch/ClientInterface.hs:176-180``).
        """
        if self._fetch_interface is None:
            return None
        from vibe.core.stm import atomically

        loop = asyncio.get_running_loop()
        iface = dataclasses.replace(
            self._fetch_interface,
            mk_disconnect=lambda blk: _CloseConnectionPunishment(peer_addr, failed, loop, blk),
        )
        return atomically(iface.mk_add_fetched_block)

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
        self._processors.add(task)
        task.add_done_callback(self._processors.discard)
        return task

    def _start_inline_block_processor(
        self,
        peer: _PeerConnection,
        queue: asyncio.Queue[_FetchedBlock],
        stop_event: asyncio.Event,
    ) -> asyncio.Task[None]:
        """Fork a producer connection's inline processor; disconnecting cancels it."""
        task = self._fork_block_processor(
            f"{ADD_BLOCK_RUNNER}.inline-{peer.address}",
            self._inline_block_processor(queue, stop_event),
        )
        peer.protocol_tasks.append(task)
        return task

    async def _inline_block_processor(
        self, queue: asyncio.Queue[_FetchedBlock], stop_event: asyncio.Event
    ) -> None:
        """Hand one producer connection's fetched blocks to the ChainDB in order.

        On stop, or when the connection's tasks are cancelled, the blocks
        already fetched are still handed on.
        """
        blocks_stored = [0]

        async def _drain() -> None:
            while not queue.empty():
                await self._process_block_inline(queue.get_nowait(), blocks_stored)

        try:
            while not stop_event.is_set():
                try:
                    fetched = await asyncio.wait_for(queue.get(), timeout=0.5)
                except TimeoutError:
                    continue
                await self._process_block_inline(fetched, blocks_stored)
        except asyncio.CancelledError:
            await _drain()
            raise
        await _drain()

    async def _add_fetched(self, fetched: _FetchedBlock) -> None:
        """``addFetchedBlock (blockPoint blk) blk``: queue the block for ChainSel.

        Returns once ``addBlockAsync`` has queued it; ChainSel validates and
        selects on its own thread and enacts the punishment there. Nothing
        else runs here: the ledger state, the stake and the nonces are
        ChainSel's. An exception (a storage failure among them) is not
        caught: the processor is a linked task, so it ends the node, as an
        exception out of Haskell's ChainDB runners does (``launchBgTasks`` forks
        them linked, ``Background.hs:107-114``, ``:142-143``).
        ``block_received_event`` only wakes the forge loop early.

        Haskell: the fetch client's ``addFetchedBlock`` call (ouroboros-network
        ``.../Network/BlockFetch/Client.hs``), ``mkAddFetchedBlock_`` (CI:184-230).
        """
        if fetched.add is None:
            return
        await fetched.add(fetched.point(), fetched.block)
        if self._block_received_event is not None:
            self._block_received_event.set()

    async def _process_block_inline(
        self, fetched: _FetchedBlock, blocks_stored: list[int]
    ) -> None:
        """Hand one block of a producer connection to the ChainDB (:meth:`_add_fetched`)."""
        await self._add_fetched(fetched)
        blocks_stored[0] += 1
        _log_fetched(fetched, blocks_stored[0], "inline")

    async def _shared_block_processor(self, stop_event: asyncio.Event) -> None:
        """Pull blocks from shared_block_queue and hand them to the ChainDB.

        Single processor for all peers: blocks arrive in any order, and
        ChainSel handles out-of-order chain selection. Each block was decoded
        on the connection that fetched it (:class:`_DecodingBlockSink`), so a
        block that does not decode never gets here: it fails its peer. Each
        carries its connection's ``addFetchedBlock``, so an invalid block
        punishes the peer that sent it.
        """
        block_queue = self._shared_block_queue
        blocks_stored = 0

        while not stop_event.is_set():
            try:
                fetched: _FetchedBlock = await asyncio.wait_for(block_queue.get(), timeout=0.5)
            except TimeoutError:
                continue
            await self._add_fetched(fetched)
            blocks_stored += 1
            _log_fetched(fetched, blocks_stored, "shared")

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
