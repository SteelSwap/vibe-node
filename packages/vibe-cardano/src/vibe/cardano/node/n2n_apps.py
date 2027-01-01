"""The N2N initiator apps: the client half of consensus ``mkApps``, one OS thread each.

Haskell: ``Ouroboros.Consensus.Network.NodeToNode.mkApps`` (ouroboros-consensus
88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs``,
NTN below):

* ``aChainSyncClient`` (NTN:799-856): :meth:`N2NInitiatorApps.a_chain_sync_client`;
* ``aBlockFetchClient`` (NTN:885-918): :meth:`N2NInitiatorApps.a_block_fetch_client`;
* ``aKeepAliveClient`` (NTN:1081-1112): :meth:`N2NInitiatorApps.a_keep_alive_client`;
* ``aTxSubmission2Client`` (NTN:935-956) over ``hTxSubmissionClient``
  (NTN:336-347): :meth:`N2NInitiatorApps.a_tx_submission_client`, with the
  reader of :func:`node_tx_submission_reader`;
* ``mkApps`` (NTN:759-797): :func:`mk_initiator_apps`;
* ``ExpandedInitiatorContext`` (ouroboros-network ``Context.hs:22-28``):
  :class:`ExpandedInitiatorContext`;
* the codecs of ``mkCodecs version`` (``defaultCodecs``, NTN:434-544) the
  clients take: :class:`N2NCodecs`;
* the chain-sync client's ``ChainDbView`` over the node's ChainDB:
  ``defaultChainDbView`` (C:235-243), whose chain and header-state history
  ``findIntersection`` reads together (the ChainDB's
  ``get_current_chain_and_header_state_history``).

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
connection) runs them on every connection it dials. M7.7.11b added the
tx-submission client, the fourth app thread of a connection (Elder,
2026-12-29). Nothing here runs a responder or peer sharing: the responders
are :mod:`vibe.cardano.node.miniprotocol_bundle`'s.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import asyncio
import functools
import random
from collections.abc import Callable, Hashable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.blockfetch_client import block_fetch_client
from vibe.cardano.network.blockfetch_client_registry import (
    bracket_fetch_client,
    bracket_sync_with_fetch_client,
)
from vibe.cardano.network.chainsync_client import (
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
from vibe.cardano.network.node_to_node import DEFAULT_MINI_PROTOCOL_PARAMETERS
from vibe.cardano.network.txsubmission import simple_mempool
from vibe.cardano.network.txsubmission.codec import TxSubmissionCodec
from vibe.cardano.network.txsubmission.mempool import (
    TxSubmissionMempoolReaderSTM,
    map_tx_submission_mempool_reader,
)
from vibe.cardano.network.txsubmission.outbound import (
    run_tx_submission_outbound,
    tx_submission_outbound,
)
from vibe.cardano.node.kernel_fetch import BlockFetchKernel
from vibe.core.protocols.limits import ProtocolTimeLimitsWithRnd
from vibe.core.resource_registry import (
    MaskedLock,
    ResourceRegistry,
    asyncio_run,
    with_registry,
)
from vibe.core.stm import TVar

__all__ = [
    "ExpandedInitiatorContext",
    "N2NCodecs",
    "N2NInitiatorApps",
    "mk_initiator_apps",
    "node_tx_submission_reader",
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
    """What the client codecs take from ``mkCodecs version``.

    Haskell: ``cChainSyncCodec``, ``cBlockFetchCodec`` and
    ``cTxSubmission2Codec`` of ``Codecs`` (``defaultCodecs``, NTN:434-544):
    ``decodeNodeToNode`` of the header and of the block, and the
    ``GenTxId``/``GenTx`` codec of TxSubmission2. ``None`` is the Cardano
    default (:func:`~vibe.cardano.network.chainsync_client.read_cardano_header`,
    :func:`~vibe.cardano.network.blockfetch_client.read_cardano_block`,
    :func:`~vibe.cardano.network.txsubmission.cardano_codec.cardano_codec_tx_submission2`).

    Attributes:
        read_header: reads one header from a ``Decoder``.
        read_block: reads one block from a ``Decoder``.
        tx_submission: the TxSubmission2 codec.
    """

    read_header: Callable[[Any], Any] | None = None
    read_block: Callable[[Any], Any] | None = None
    tx_submission: TxSubmissionCodec[Any, Any] | None = None


#: Serialises the codecs' decoder registration: each connection's chain-sync and
#: block-fetch apps build their codecs on threads of their own, and
#: ``register_block_decoders`` checks then registers with no lock of its own (a
#: second registration of a tag is a ``ValueError``). A :class:`MaskedLock`
#: held masked (M7.7.12f row 3): a bare lock taken at an app's start, before
#: its bracket, was left held by a cancel that landed right after the acquire
#: (150 of 200 trials), and no later app on any connection got past here.
_CODEC_REGISTRATION_LOCK = MaskedLock()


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

    Once everything is registered (the node registers at start) this takes
    no lock: Haskell's codecs are pure values, so an app's start can block on
    nothing there. Otherwise the registration runs under
    :data:`_CODEC_REGISTRATION_LOCK`, masked (``withMVarMasked``), so a
    throw is delivered only once the lock is released (M7.7.12f row 3).
    """
    from vibe.cardano.ledger.eras.block import (
        decoders_registered,
        register_block_decoders,
        register_header_decoders,
    )

    if not decoders_registered():
        with _CODEC_REGISTRATION_LOCK.masked():
            register_header_decoders()
            register_block_decoders()
    return N2NCodecs()


#: A connection's TxSubmission mempool reader, built in the registry the
#: client's thread opens (the reader's waiting snapshot reads run there).
TxSubmissionReaderFactory = Callable[
    [ResourceRegistry], TxSubmissionMempoolReaderSTM[Any, Any, Any]
]


def node_tx_submission_reader(mempool: Any, inst: Any) -> TxSubmissionReaderFactory:
    """``mapTxSubmissionMempoolReader txForgetValidated $ getMempoolReader getMempool`` (NTN:345).

    The reader ``hTxSubmissionClient`` gives ``txSubmissionOutbound``
    (NTN:336-347) over the node's mempool: ``getMempoolReader``
    (NodeKernel.hs:576-609, :func:`~vibe.cardano.node.kernel_api.get_mempool_reader`)
    with the block's ``txForgetValidated``, so the client announces and sends
    the submitted ``GenTx``. ``inst`` is the block's instances, those the
    node opens its mempool with (``CARDANO_MEMPOOL_INSTANCES``).
    """
    from vibe.cardano.node.kernel_api import get_mempool_reader

    def build(registry: ResourceRegistry) -> TxSubmissionMempoolReaderSTM[Any, Any, Any]:
        return map_tx_submission_mempool_reader(  # type: ignore[no-any-return]
            inst.tx_forget_validated, get_mempool_reader(mempool, inst, registry)
        )

    return build


def _empty_tx_submission_reader(_registry: ResourceRegistry) -> Any:
    """A mempool with no transactions (``Mempool.Simple``'s ``empty``): the apps' default for tests."""
    return simple_mempool.get_reader(lambda tx: tx, lambda _tx: 0, simple_mempool.empty())


# ---------------------------------------------------------------------------
# The chain-sync client's ChainDbView (C:175-185) over the node's ChainDB
# ---------------------------------------------------------------------------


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
    tx_submission_reader: TxSubmissionReaderFactory
    tx_outbound_tracer: Callable[[object], None]
    max_unacknowledged_tx_ids: int

    def a_chain_sync_client(
        self, version: object, ctx: ExpandedInitiatorContext, channel: object
    ) -> ChainSyncClientResult:
        """Run the chain-sync client, its handle registered, inside the handshake with the fetch client.

        ``bracketSyncWithFetchClient`` is outside ``bracketChainSyncClient``,
        so that every candidate chain has a fetch client to fetch it with
        (NTN:813-818); ``bracketChainSyncClient`` gets the client's tracer,
        ``defaultChainDbView``, the kernel's ``getGsmState`` (NTN:827), the version and
        ``getDiffusionPipeliningSupport`` for its ``rejectInvalidBlocks``
        watcher (NTN:821-831), and the client the kernel's header checks
        (``chainSyncFutureCheck`` and ``cfg``, M7.7.13). The client runs under ``byteLimitsChainSync`` and
        ``chainSyncTimeouts peerTrustable``, the apps' limits for the peer's
        ``PeerTrustable`` (NTN:840), and ``chainSyncRng``: every peer's client
        starts from the same generator, split once from the apps' (the
        ``StMustReply`` draws, NTN:796, :837). Its ``ChainDbView`` is
        ``defaultChainDbView`` of the kernel's ChainDB.

        Haskell: ``aChainSyncClient`` (NTN:799-856).
        """
        kernel = self.kernel
        them = ctx.eic_connection_id
        codecs = self.mk_codecs(version)
        rnd = random.Random(self.chain_sync_seed)
        tracer, metrics = self.chain_sync_tracer, self.header_metrics_tracer

        def cs_tracer(ev: object) -> None:
            tracer((them, ev))

        async def run() -> ChainSyncClientResult:
            chain_db_view = default_chain_db_view(kernel.get_chain_db)
            async with bracket_chain_sync_client(
                kernel.get_chain_sync_handles,
                them,
                tracer=cs_tracer,
                chain_db_view=chain_db_view,
                get_gsm_state=kernel.get_gsm_state,
                version=version,
                pipelining=kernel.get_diffusion_pipelining_support,
            ) as cs_state:
                cfg = ConfigEnv(
                    security_param=kernel.security_param,
                    chain_db_view=chain_db_view,
                    header_checks=kernel.header_checks,
                    read_header=codecs.read_header,
                    tracer=cs_tracer,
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

    def a_tx_submission_client(
        self, version: object, ctx: ExpandedInitiatorContext, channel: object
    ) -> None:
        """Run ``txSubmissionOutbound`` over the node's mempool, until ``Terminate`` or an error.

        ``hTxSubmissionClient version controlMessageSTM them``
        (NTN:336-347): ``txSubmissionOutbound`` with ``NumTxIdsToAck
        maxUnacknowledgedTxIds`` (10, ``defaultTxDecisionPolicy``) over the
        reader, run as ``txSubmissionClientPeer`` under the TxSubmission2
        codec and its byte and time limits. It returns once it has answered
        a blocking ``MsgRequestTxIds`` with ``MsgDone`` after reading
        ``Terminate`` (Haskell's ``NoInitiatorResult``); a
        ``TxSubmissionProtocolError`` leaves the thread and so ends the
        connection. The reader's waits run in a registry of the thread's
        own, closed when the client ends, and the blocking request waits in
        this thread (``registry=None``, module docstring of
        :mod:`vibe.cardano.network.txsubmission.outbound`).

        Haskell: ``aTxSubmission2Client`` (NTN:935-956).
        """
        them = ctx.eic_connection_id
        codec = self.mk_codecs(version).tx_submission
        tracer = self.tx_outbound_tracer

        with with_registry() as registry:
            client = tx_submission_outbound(
                lambda ev: tracer((them, ev)),
                self.max_unacknowledged_tx_ids,
                self.tx_submission_reader(registry),
                version,
                ctx.eic_control_message,
                registry=None,
            )
            asyncio_run(run_tx_submission_outbound(channel, client, codec=codec))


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
    tx_submission_reader: TxSubmissionReaderFactory | None = None,
    tx_outbound_tracer: Callable[[object], None] = _no_trace,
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
    ``reportHeader`` and ``reportFetch`` of ``ReportPeerMetrics``, and
    ``txOutboundTracer`` (labelled with the peer). ``tx_submission_reader``
    is the mempool reader ``hTxSubmissionClient`` runs over: the node passes
    :func:`node_tx_submission_reader` of its mempool; ``None`` is a mempool
    with no transactions (tests).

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
        tx_submission_reader=(
            tx_submission_reader
            if tx_submission_reader is not None
            else _empty_tx_submission_reader
        ),
        tx_outbound_tracer=tx_outbound_tracer,
        max_unacknowledged_tx_ids=DEFAULT_MINI_PROTOCOL_PARAMETERS.max_unacknowledged_tx_ids,
    )
