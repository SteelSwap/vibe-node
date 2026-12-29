"""The N2N initiator apps: the client half of consensus ``mkApps``, one OS thread each.

Haskell: ``Ouroboros.Consensus.Network.NodeToNode.mkApps`` (ouroboros-consensus
88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs``,
NTN below):

* ``aChainSyncClient`` (NTN:799-856): :meth:`N2NInitiatorApps.a_chain_sync_client`;
* ``aBlockFetchClient`` (NTN:885-918): :meth:`N2NInitiatorApps.a_block_fetch_client`;
* ``aKeepAliveClient`` (NTN:1081-1112): :meth:`N2NInitiatorApps.a_keep_alive_client`;
* ``mkApps`` (NTN:759-797): :func:`mk_initiator_apps`;
* ``ExpandedInitiatorContext`` (ouroboros-network ``Context.hs:22-28``):
  :class:`ExpandedInitiatorContext`;
* the decoders of ``mkCodecs version`` (``defaultCodecs``, NTN:434-544): :class:`N2NCodecs`;
* the chain-sync client's ``ChainDbView`` over the node's ChainDB
  (``defaultChainDbView``, read in one transaction by ``findIntersection``):
  :func:`consistent_chain_db_view`.

Each app is a blocking function: the mux's connection layer runs each one in
an OS thread of its own (Haskell forks one thread per mini-protocol), passes
it a :class:`~vibe.core.multiplexer.thread_channel.LoopChannel` onto the
connection's mux, and the app runs its protocol on an event loop of its own
under :func:`~vibe.core.resource_registry.asyncio_run`, so a ``throwTo``
(``mkPunishThisThread``, the keep-alive registry's ``AsyncCancelled``)
reaches it. The registries' brackets (``bracketSyncWithFetchClient``,
``bracketFetchClient``, ``bracketKeepAliveClient``) are around the loop, in
the thread, as in Haskell.

m7.7.12b built them as a library, tested end to end over the real ChainSel.
Since the m7.7.12c cutover the node's connection layer
(:mod:`vibe.cardano.node.n2n_connection`, one runner per outbound
connection) runs them on every connection it dials. Nothing here runs a
responder or peer sharing: the responders are
:mod:`vibe.cardano.node.miniprotocol_bundle`'s. The tx-submission client
(``aTxSubmission2Client``) is M7.7.11b's.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import asyncio
import functools
import random
import threading
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.blockfetch_client import block_fetch_client
from vibe.cardano.network.blockfetch_client_registry import (
    bracket_fetch_client,
    bracket_sync_with_fetch_client,
)
from vibe.cardano.network.chainsync_client import (
    ChainDbView,
    ChainSyncClientException,
    ChainSyncClientResult,
    ConfigEnv,
    ControlMessage,
    DynamicEnv,
    bracket_chain_sync_client,
    chain_sync_client,
    default_chain_db_view,
)
from vibe.cardano.network.chainsync_protocol import (
    DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT,
    time_limits_chain_sync,
)
from vibe.cardano.network.control_message import ControlMessageVar
from vibe.cardano.network.keepalive_protocol import KEEP_ALIVE_INTERVAL, run_keep_alive_client
from vibe.cardano.network.keepalive_registry import bracket_keep_alive_client
from vibe.cardano.node.kernel_fetch import BlockFetchKernel
from vibe.core.protocols.limits import ProtocolTimeLimitsWithRnd
from vibe.core.resource_registry import asyncio_run
from vibe.core.stm import TVar

__all__ = [
    "ExpandedInitiatorContext",
    "InconsistentChainDbReads",
    "N2NCodecs",
    "N2NInitiatorApps",
    "consistent_chain_db_view",
    "mk_initiator_apps",
]


def _no_trace(*_args: object) -> None:
    pass


@dataclass(frozen=True, slots=True)
class ExpandedInitiatorContext:
    """What the connection layer hands each initiator app of one connection.

    Haskell: ``ExpandedInitiatorContext`` (ouroboros-network
    ``ouroboros-network/framework/lib/Ouroboros/Network/Context.hs:22-28``):
    ``eicConnectionId``, ``eicControlMessage``, ``eicIsBigLedgerPeer`` and
    ``eicExtraFlags``, the last ``PeerTrustable`` for Cardano.

    Attributes:
        eic_connection_id: the peer (``them``), the key of every registry:
            a :class:`~vibe.cardano.network.connection_id.ConnectionId` on
            the node (an ``int`` in tests).
        eic_control_message: the connection's ``ControlMessageSTM``: the
            :class:`~vibe.cardano.network.control_message.ControlMessageVar`
            of the protocol's temperature, which the peer state actions
            write (``mkInitiatorContext``, ``PeerStateActions.hs:452-470``).
        eic_is_big_ledger_peer: ``IsBigLedgerPeer`` (``False``: not one).
        eic_extra_flags: ``PeerTrustable`` (``True``: ``IsTrustable``).
    """

    eic_connection_id: Hashable
    eic_control_message: ControlMessageVar
    eic_is_big_ledger_peer: bool = False
    eic_extra_flags: bool = False

    def control_message(self) -> ControlMessage:
        """``atomically controlMessageSTM``: the current control message."""
        return self.eic_control_message()


@dataclass(frozen=True, slots=True)
class N2NCodecs:
    """The decoders the client codecs take from ``mkCodecs version``.

    Haskell: ``cChainSyncCodec`` and ``cBlockFetchCodec`` of ``Codecs``
    (``defaultCodecs``, NTN:434-544): ``decodeNodeToNode`` of the header and
    of the block. ``None`` is the Cardano default
    (:func:`~vibe.cardano.network.chainsync_client.read_cardano_header`,
    :func:`~vibe.cardano.network.blockfetch_client.read_cardano_block`).

    Attributes:
        read_header: reads one header from a ``Decoder``.
        read_block: reads one block from a ``Decoder``.
    """

    read_header: Callable[[Any], Any] | None = None
    read_block: Callable[[Any], Any] | None = None


#: Serialises the codecs' decoder registration: each connection's chain-sync and
#: block-fetch apps build their codecs on threads of their own, and
#: ``register_block_decoders`` checks then registers with no lock of its own (a
#: second registration of a tag is a ``ValueError``).
_CODEC_REGISTRATION_LOCK = threading.Lock()


def _cardano_codecs(_version: object) -> N2NCodecs:
    """The clients' default Cardano decoders, with the strict Shelley-era header
    and block decoders registered (idempotent; the node also registers them at
    start, beside Byron's): ``decodeNodeToNode`` of ``Header (CardanoBlock c)``
    and of ``CardanoBlock c`` (``defaultCodecs``, NTN:434-544). The header's
    is ``unwrapCBORinCBOR decodeShelleyHeader``
    (``Shelley/Ledger/Block.hs:347-357``), the block's ``unwrapCBORinCBOR
    decodeDiskHfcBlock`` over ``decodeShelleyBlock``
    (``Shelley/Ledger/Block.hs:320-327``), with the eras' strict transaction
    decoders. Without the block decoders, the first block fetched over a
    fresh database would be read by the placeholder decoders.
    """
    from vibe.cardano.ledger.eras.block import register_block_decoders, register_header_decoders

    with _CODEC_REGISTRATION_LOCK:
        register_header_decoders()
        register_block_decoders()
    return N2NCodecs()


# ---------------------------------------------------------------------------
# The chain-sync client's ChainDbView (C:175-185) over the node's ChainDB
# ---------------------------------------------------------------------------


class InconsistentChainDbReads(ChainSyncClientException):
    """Our fragment and header-state history were read from different selections.

    Raised by :func:`consistent_chain_db_view`'s ``get_header_state_history``
    when the history it read does not hold the fragment's blocks, before
    ``MsgFindIntersect`` is sent. Like every :class:`ChainSyncClientException`
    it ends the connection (``ShutdownPeer``); the connector redials. Haskell
    has no counterpart: its ``findIntersection`` reads the two in one
    transaction, so they always agree. vibe-only (gap entry "the chain-sync
    client's chain and header-state reads are not one transaction",
    ``docs/specs/gaps/networking.md``).
    """

    def __init__(self, fragment_head: Any, history_tip: Any) -> None:
        super().__init__(fragment_head, history_tip)
        self.fragment_head, self.history_tip = fragment_head, history_tip


def _history_matching(frag: Any, history: Any) -> Any | None:
    """``history`` cut to the states of ``frag``'s blocks, or ``None`` if it does not hold them.

    The states are those of the same blocks, so a history read after our
    selection grew past ``frag`` gives, rolled back to ``frag``'s head and
    trimmed to its length, the history that a read together with ``frag``
    would have given (each state's slot time does not depend on the tip it
    was read at). It does not hold them once its anchor has passed
    ``frag``'s, or when ``frag``'s head is no longer on our chain.
    """
    from vibe.cardano.consensus.header_validation import header_state_point

    head = frag.head_point()
    n = frag.length()
    if header_state_point(history.current().hswt_header_state) == head and (
        len(history.states) == n
    ):
        return history
    rolled = history.rewind(head)
    if rolled is None or len(rolled[0].states) < n:
        return None
    trimmed = rolled[0].trim(n)
    if header_state_point(trimmed.anchor.hswt_header_state) != frag.anchor_point():
        return None
    return trimmed


class _ConsistentChainDbReads:
    """The two ChainDB reads of ``findIntersection``, made to agree (see :func:`consistent_chain_db_view`).

    ``base`` is ``defaultChainDbView chainDB``; the other two reads are its own.
    """

    __slots__ = ("_base", "_last")

    def __init__(self, base: ChainDbView) -> None:
        self._base = base
        self._last = threading.local()

    def get_current_chain(self) -> Any:
        frag = self._base.get_current_chain()
        self._last.frag = frag
        return frag

    def get_header_state_history(self) -> Any:
        frag = getattr(self._last, "frag", None)
        if frag is None:
            frag = self.get_current_chain()
        history = self._base.get_header_state_history()
        matching = _history_matching(frag, history)
        if matching is None:
            from vibe.cardano.consensus.header_validation import header_state_point

            raise InconsistentChainDbReads(
                frag.head_point(), header_state_point(history.current().hswt_header_state)
            )
        return matching

    def get_past_ledger(self, point: Any) -> Any:
        assert self._base.get_past_ledger is not None
        return self._base.get_past_ledger(point)

    def get_is_invalid_block(self) -> Any:
        assert self._base.get_is_invalid_block is not None
        return self._base.get_is_invalid_block()


def consistent_chain_db_view(chain_db: Any) -> ChainDbView:
    """``defaultChainDbView chainDB``, with ``getHeaderStateHistory`` made to agree with ``getCurrentChain``.

    Haskell's ``findIntersection`` reads ``getCurrentChain`` and
    ``getHeaderStateHistory`` in one ``atomically``, so the fragment and the
    header states are of the same selection. The node's ChainDB reads the
    two separately (``cdbChain``, then the LedgerDB, which commits a new
    selection just before ``cdbChain`` is written), so a selection between
    the client's two calls would give a history that does not match the
    fragment, and ``attemptRollback`` would then pair headers with the wrong
    slot times or fail with ``InvalidIntersection``.

    Here ``get_current_chain`` reads the fragment, as ``defaultChainDbView``
    does (it is also the per-header read of ``intersectsWithCurrentChain``,
    so it stays one plain read), and remembers it for the calling thread.
    ``get_header_state_history`` then reads the history once and returns the
    part of it that holds the fragment's blocks: the history itself when its
    tip is the fragment's head and its length the fragment's, else the
    history rolled back to that head and trimmed to that length. That covers
    a selection that extended the chain between the two reads while the
    chain is shorter than ``k``.

    The history does not hold them when its anchor has passed the
    fragment's (any extension once the chain is ``k`` long, since both
    keep only the newest ``k``) or when the fragment's head is no longer on
    our chain (a fork switch). A later read cannot help: the LedgerDB
    commits a selection before ``cdbChain`` is written, so the history is
    never older than the fragment read before it, and the fragment is
    already the client's. The view then raises
    :class:`InconsistentChainDbReads`, which ends the connection
    (``ShutdownPeer``) before ``MsgFindIntersect`` is sent. Handing the
    history over as it is would not fail: ``withTime`` (no length assertion
    unless :data:`~vibe.cardano.network.chainsync_client.ASSERTIONS`) would
    pair each header with a later block's slot time, and ``attemptRollback``
    would keep a history shorter than the candidate. A ChainDB read of both
    under one lock would close the race (S6's, not here). vibe-only (gap
    entry "the chain-sync client's chain and header-state reads are not one
    transaction", ``docs/specs/gaps/networking.md``).

    Haskell: ``defaultChainDbView`` (ouroboros-consensus
    ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client.hs:235-243``);
    the one transaction is ``findIntersection``'s
    (``MiniProtocol/ChainSync/Client.hs:1050-1056``).
    """
    reads = _ConsistentChainDbReads(default_chain_db_view(chain_db))
    return ChainDbView(
        get_current_chain=reads.get_current_chain,
        get_header_state_history=reads.get_header_state_history,
        get_past_ledger=reads.get_past_ledger,
        get_is_invalid_block=reads.get_is_invalid_block,
    )


@dataclass(frozen=True, slots=True)
class N2NInitiatorApps:
    """The client apps of ``mkApps`` over one kernel.

    Build it with :func:`mk_initiator_apps`. Each method is one app, called
    in its own thread with the negotiated version, the connection's
    :class:`ExpandedInitiatorContext` and the mini-protocol's channel; it
    returns when the protocol ends and raises what ends it otherwise.

    Haskell: the ``Apps`` record's client fields (NTN:793-1112).
    """

    kernel: BlockFetchKernel
    mk_codecs: Callable[[object], N2NCodecs]
    chain_sync_tracer: Callable[[object], None]
    header_metrics_tracer: Callable[[Any, int, float], None]
    fetch_metrics_tracer: Callable[[Any, int, int, float], None]
    chain_sync_timeouts: Callable[[bool], ProtocolTimeLimitsWithRnd]
    keep_alive_interval: float
    chain_sync_seed: int

    def a_chain_sync_client(
        self, version: object, ctx: ExpandedInitiatorContext, channel: object
    ) -> ChainSyncClientResult:
        """Run the chain-sync client, its handle registered, inside the handshake with the fetch client.

        ``bracketSyncWithFetchClient`` is outside ``bracketChainSyncClient``,
        so that every candidate chain has a fetch client to fetch it with
        (NTN:813-818). The client runs under ``byteLimitsChainSync`` and
        ``chainSyncTimeouts peerTrustable``, the apps' limits for the peer's
        ``PeerTrustable`` (NTN:840), and ``chainSyncRng``: every peer's client
        starts from the same generator, split once from the apps' (the
        ``StMustReply`` draws, NTN:796, :837). Its ``ChainDbView`` is
        :func:`consistent_chain_db_view` of the kernel's ChainDB.

        Haskell: ``aChainSyncClient`` (NTN:799-856).
        """
        kernel = self.kernel
        them = ctx.eic_connection_id
        codecs = self.mk_codecs(version)
        rnd = random.Random(self.chain_sync_seed)
        tracer, metrics = self.chain_sync_tracer, self.header_metrics_tracer

        async def run() -> ChainSyncClientResult:
            async with bracket_chain_sync_client(kernel.get_chain_sync_handles, them) as cs_state:
                cfg = ConfigEnv(
                    security_param=kernel.security_param,
                    chain_db_view=consistent_chain_db_view(kernel.get_chain_db),
                    header_checks=kernel.header_checks,
                    read_header=codecs.read_header,
                    tracer=lambda ev: tracer((them, ev)),
                )
                dyn = DynamicEnv.from_state_view(
                    cs_state,
                    version=version,
                    control_message=ctx.control_message,
                    header_metrics_tracer=lambda slot, t: metrics(them, slot, t),
                )
                return await chain_sync_client(
                    cfg,
                    dyn,
                    channel,
                    time_limits=self.chain_sync_timeouts(ctx.eic_extra_flags),
                    rnd=rnd,
                )

        return bracket_sync_with_fetch_client(
            kernel.get_fetch_client_registry, them, lambda: asyncio_run(run())
        )

    def a_block_fetch_client(
        self, version: object, ctx: ExpandedInitiatorContext, channel: object
    ) -> None:
        """Run the block-fetch client inside ``bracketFetchClient``.

        The bracket waits for the decision loop's context and the peer's
        keep-alive client, registers the client, then starts the peer's
        chain-sync client (N ``BlockFetch/ClientRegistry.hs:95-127``). The
        client runs under ``byteLimitsBlockFetch`` and ``timeLimitsBlockFetch``.

        Haskell: ``aBlockFetchClient`` (NTN:885-918).
        """
        kernel = self.kernel
        them = ctx.eic_connection_id
        codecs = self.mk_codecs(version)
        report = self.fetch_metrics_tracer

        def run(client_ctx: Any) -> None:
            asyncio_run(
                block_fetch_client(
                    client_ctx,
                    channel,
                    control_message=ctx.eic_control_message,
                    report_fetched=lambda size, slot, t: report(them, size, slot, t),
                    read_block=codecs.read_block,
                    version=version,
                )
            )

        bracket_fetch_client(
            kernel.get_fetch_client_registry, kernel.get_keep_alive_registry, version, them, run
        )

    def a_keep_alive_client(
        self, version: object, ctx: ExpandedInitiatorContext, channel: object
    ) -> None:
        """Run the keep-alive client inside ``bracketKeepAliveClient``, every ``KeepAliveInterval 10``.

        Each round trip updates the peer's ``PeerGSV`` in the registry's
        ``dqCtx``. ``Terminate`` is read after each pong (``keepAliveClient``,
        ouroboros-network ``.../Protocol/KeepAlive/Client.hs``): here a task
        waiting on the control-message variable sets the client's stop event
        once it reads ``Terminate`` (no polling, m7.7.12d).

        Haskell: ``aKeepAliveClient`` (NTN:1081-1112).
        """
        del version
        them = ctx.eic_connection_id
        interval = self.keep_alive_interval

        async def run(dq_ctx: TVar) -> None:
            stop = asyncio.Event()

            async def bridge() -> None:
                await ctx.eic_control_message.wait_for(ControlMessage.TERMINATE)
                stop.set()

            watcher = asyncio.ensure_future(bridge())
            try:
                await run_keep_alive_client(
                    channel,
                    interval=interval,
                    stop_event=stop,
                    peer_info=str(them),
                    dq_registry=dq_ctx,
                    gsv_peer=them,
                )
            finally:
                watcher.cancel()

        bracket_keep_alive_client(
            self.kernel.get_keep_alive_registry, them, lambda dq: asyncio_run(run(dq))
        )


def mk_initiator_apps(
    kernel: BlockFetchKernel,
    rng: random.Random | None = None,
    *,
    mk_codecs: Callable[[object], N2NCodecs] = _cardano_codecs,
    chain_sync_tracer: Callable[[object], None] = _no_trace,
    header_metrics_tracer: Callable[[Any, int, float], None] = _no_trace,
    fetch_metrics_tracer: Callable[[Any, int, int, float], None] = _no_trace,
    chain_sync_timeouts: Callable[[bool], ProtocolTimeLimitsWithRnd] | None = None,
    keep_alive_interval: float = KEEP_ALIVE_INTERVAL,
) -> N2NInitiatorApps:
    """``mkApps kernel rng tracers mkCodecs byteLimits chainSyncTimeouts ...``, the client half.

    ``chain_sync_timeouts`` is ``chainSyncTimeouts`` (NTN:785-787): the
    chain-sync time limits for a ``PeerTrustable`` (``True``: ``IsTrustable``).
    The node passes ``timeLimitsChainSync llrnChainSyncIdleTimeout``
    (ouroboros-consensus ``.../Ouroboros/Consensus/Node.hs:700``):
    ``functools.partial(time_limits_chain_sync, idle)`` with the node's
    ``ChainSyncIdleTimeout``; ``None`` is that with the default 3373 s
    (``Diffusion/Configuration.hs:80-81``). Tests pass their own, as
    Haskell's ThreadNet passes ``waitForever`` limits
    (``Test/ThreadNet/Network.hs:1118-1119``). ``keep_alive_interval``
    is ``KeepAliveInterval 10`` (NTN:1107), a parameter for tests only. The
    tracers are ``chainSyncClientTracer`` (labelled with the peer),
    ``reportHeader`` and ``reportFetch`` of ``ReportPeerMetrics``.

    Haskell: ``mkApps`` (NTN:793-797); ``(chainSyncRng, chainSyncRng') =
    splitGen rng`` once (NTN:796): ``chain_sync_seed`` is ``chainSyncRng``,
    the generator every peer's chain-sync client starts from (the responder's
    ``chainSyncRng'`` belongs to the server half).
    """
    gen = rng if rng is not None else random.Random()
    return N2NInitiatorApps(
        kernel=kernel,
        mk_codecs=mk_codecs,
        chain_sync_tracer=chain_sync_tracer,
        header_metrics_tracer=header_metrics_tracer,
        fetch_metrics_tracer=fetch_metrics_tracer,
        chain_sync_timeouts=(
            chain_sync_timeouts
            if chain_sync_timeouts is not None
            else functools.partial(time_limits_chain_sync, DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT)
        ),
        keep_alive_interval=keep_alive_interval,
        chain_sync_seed=gen.getrandbits(64),
    )
