"""The block-fetch client: fetches the ranges the fetch decision hands it, and checks them.

Haskell: ``Ouroboros.Network.BlockFetch.Client``, ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/Client.hs`` (C below). The
pieces keep Haskell's names:

=======================  ===============================================
Haskell                  here
=======================  ===============================================
``blockFetchClient``     :func:`block_fetch_client` (C:72-296)
``senderAwait``          ``_Client._sender`` taking a request (C:107-133)
``senderActive``         ``_Client._sender`` sending its ranges (C:135-182)
``senderIdle``           ``_Client._sender`` between requests (C:94-105)
``senderTerminate``      ``_Client._terminate`` (C:186-194)
``receiverBusy``         ``_Client._receiver_busy`` (C:197-229)
``receiverStreaming``    ``_Client._receiver_streaming`` (C:231-290)
=======================  ===============================================

The sender takes a :class:`~vibe.cardano.network.blockfetch_client_state.FetchRequest`
from the decision (``acknowledgeFetchRequest``) and sends one pipelined
``MsgRequestRange`` per fragment, from the fragment's oldest block
(``AF.last``) to its newest (``AF.head``). Replies are read by a receiver
that runs on its own, as typed-protocols' receiver thread does
(``runPipelinedPeerReceiverQueue``, vendor/typed-protocols
``typed-protocols/src/Network/TypedProtocol/Driver.hs:332-353``), so a
reply's state updates never wait for the sender. For each reply:

* ``MsgNoBlocks``: the range leaves the in-flight state (``rejectedFetchBatch``).
* ``MsgStartBatch``, then one ``MsgBlock`` per header of the fragment, oldest
  first, then ``MsgBatchDone``. Each block must have the header's point
  (else :class:`BlockFetchProtocolFailureWrongBlock`) and match the header
  (``blockMatchesHeader``, else :class:`BlockFetchProtocolFailureInvalidBody`);
  it is handed to the ChainDB (``addFetchedBlock``) *before* it leaves the
  in-flight state (``completeBlockDownload``), so the decision never sees it
  in neither. ``MsgBatchDone`` with headers left is
  :class:`BlockFetchProtocolFailureTooFewBlocks`; a ``MsgBlock`` after the
  last header is :class:`BlockFetchProtocolFailureTooManyBlocks`.

A failure is raised out of the client, which tears the connection down, as
``throwIO`` does. When the control message says ``Terminate`` the sender
waits for every outstanding reply, then sends ``MsgClientDone``.

``MsgBlock`` is decoded by the block's codec inside the protocol codec
(:class:`BlockFetchClientCodec`), as Haskell's ``codecBlockFetch`` runs
``decodeNodeToNode``: for Cardano :func:`read_cardano_block`, the strict
``decode_n2n_block_strict``. A block that does not decode fails the receive
(``DecoderFailure``).

Not here: the fetch logic that runs the decision and registers the clients
(``blockFetchLogic``, ``FetchClientRegistry``: :mod:`vibe.cardano.network.blockfetch_logic`
and :mod:`vibe.cardano.network.blockfetch_client_registry`) is m7.7.12a; the
node's wiring is the m7.7.12 cutover. This module is the library they use.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import asyncio
import collections
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import ChainRange, Point, block_point, block_slot, encode_point
from vibe.cardano.network.blockfetch_client_state import (
    ClientTerminating,
    FetchClientContext,
    PeerFetchInFlightLimits,
    SendFetchRequest,
    acknowledge_fetch_request,
    complete_block_download,
    complete_fetch_batch,
    rejected_fetch_batch,
    started_fetch_batch,
)
from vibe.cardano.network.blockfetch_protocol import (
    BfMsgBatchDone,
    BfMsgBlock,
    BfMsgClientDone,
    BfMsgNoBlocks,
    BfMsgRequestRange,
    BfMsgStartBatch,
    BlockFetchProtocol,
    BlockFetchState,
    block_fetch_prefix_check,
    byte_limits_block_fetch,
    time_limits_block_fetch,
)
from vibe.cardano.network.chainsync_client import ControlMessage
from vibe.core.protocols.agency import Message, PeerRole
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.runner import ProtocolRunner

__all__ = [
    "BlockFetchClientCodec",
    "BlockFetchProtocolFailure",
    "BlockFetchProtocolFailureInvalidBody",
    "BlockFetchProtocolFailureTooFewBlocks",
    "BlockFetchProtocolFailureTooManyBlocks",
    "BlockFetchProtocolFailureWrongBlock",
    "block_fetch_client",
    "read_cardano_block",
    "run_block_fetch_client",
]


# ---------------------------------------------------------------------------
# BlockFetchProtocolFailure
# ---------------------------------------------------------------------------


class BlockFetchProtocolFailure(Exception):
    """The peer broke the block-fetch contract; the exception ends the connection.

    Haskell: ``data BlockFetchProtocolFailure`` (C:52-58), an ``Exception``;
    one subclass per constructor. Two failures are equal when they are the
    same constructor (``deriving Eq``).
    """

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self)

    def __hash__(self) -> int:
        return hash(type(self).__name__)


class BlockFetchProtocolFailureTooFewBlocks(BlockFetchProtocolFailure):
    """``MsgBatchDone`` before every requested block arrived (C:286-287)."""


class BlockFetchProtocolFailureTooManyBlocks(BlockFetchProtocolFailure):
    """A ``MsgBlock`` after the last requested block (C:289-290)."""


class BlockFetchProtocolFailureWrongBlock(BlockFetchProtocolFailure):
    """A block whose point is not the next requested header's (C:256-257)."""


class BlockFetchProtocolFailureInvalidBody(BlockFetchProtocolFailure):
    """A block with the right point whose body does not match the header (C:262-264)."""


# ---------------------------------------------------------------------------
# Codec: the server's messages, blocks decoded by the block's codec
# ---------------------------------------------------------------------------


def read_cardano_block(d: Any) -> Any:
    """Read one Cardano block-fetch block: ``tag24(bytes)``, then the HFC disk codec.

    ``decode_n2n_block_strict`` reads the CBOR-in-CBOR wrapper and decodes
    the whole of its contents with the era's block decoder. The result is a
    :class:`~vibe.cardano.consensus.miniprotocol.blockfetch.client_interface.HardForkBlock`
    built at once (``hard_fork_block``; a Byron block or EBB is the
    ``ByronBlock`` of Byron's registered decoders, M7.7.9c). An Alonzo-family
    body whose IsValid indices are not strictly ascending fails the decode,
    as its decode is bottom in Haskell; Dijkstra raises ``UnsupportedEra``.

    Haskell: ``decodeNodeToNode ccfg _ = unwrapCBORinCBOR (decodeDiskHfcBlock ccfg)``
    (ouroboros-consensus ``.../HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:118-123``).
    """
    from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import hard_fork_block
    from vibe.cardano.serialization.cardano_block import decode_n2n_block_strict

    envelope, value = decode_n2n_block_strict(d)
    return hard_fork_block(envelope.era_index, value, envelope)


class BlockFetchClientCodec:
    """``codecBlockFetch`` for the client: requests encoded, server messages read strictly.

    ``MsgRequestRange`` is ``[0, from, to]`` with ``encodePoint`` (the strict
    point codec of :mod:`vibe.cardano.network.block`), ``MsgClientDone`` is
    ``[1]``. Server messages are read with ``decodeListLen`` and
    ``decodeWord``; a ``MsgBlock`` (``[4, block]``) carries the value of
    ``read_block`` (by default :func:`read_cardano_block`) in the
    message's payload. The prefix check rejects a message the state does not
    allow as soon as its first bytes arrive.

    Haskell: ``codecBlockFetch`` (ouroboros-network
    ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:78-137``).
    """

    def __init__(self, read_block: Callable[[Any], Any] | None = None) -> None:
        self._read_block = read_block if read_block is not None else read_cardano_block

    @staticmethod
    def prefix_check(state: object) -> Any:
        """:func:`~vibe.cardano.network.blockfetch_protocol.block_fetch_prefix_check`."""
        return block_fetch_prefix_check(state)

    def encode(self, message: Message[BlockFetchState]) -> bytes:
        if isinstance(message, BfMsgRequestRange):
            # encodeListLen 3 <> encodeWord 0 <> encodePoint from <> encodePoint to
            return b"\x83\x00" + encode_point(message.point_from) + encode_point(message.point_to)
        if isinstance(message, BfMsgClientDone):
            return b"\x81\x01"
        raise CodecError(f"block-fetch client cannot send {type(message).__name__}")

    def decode(self, data: bytes) -> Message[BlockFetchState]:
        try:
            return decode_full(0, "BlockFetch", self._read_server_message, data)  # type: ignore[arg-type]
        except CodecError:
            raise
        except Exception as exc:
            raise CodecError(f"block-fetch: {exc}") from exc

    def _read_server_message(self, d: Any) -> Message[BlockFetchState]:
        n = d.decode_list_len()
        key = d.decode_word()
        if (key, n) == (2, 1):
            return BfMsgStartBatch()
        if (key, n) == (3, 1):
            return BfMsgNoBlocks()
        if (key, n) == (4, 2):
            return BfMsgBlock(self._read_block(d))
        if (key, n) == (5, 1):
            return BfMsgBatchDone()
        d.fail(f"codecBlockFetch unexpected key ({key}, {n})")
        raise AssertionError("unreachable")  # pragma: no cover


# ---------------------------------------------------------------------------
# The client
# ---------------------------------------------------------------------------


def _no_report(_size: int, _slot: int, _mono: float) -> None:
    return None


@dataclass(slots=True)
class _ReceiveHandler:
    """A queued ``receiverBusy range fragment inflightlimits`` (C:197-229)."""

    range: ChainRange[Point]
    fragment: AnchoredFragment[Any]
    limits: PeerFetchInFlightLimits


class _Client:
    """One run of ``blockFetchClient`` over a :class:`ProtocolRunner`."""

    def __init__(
        self,
        control_message: Callable[[], ControlMessage],
        report_fetched: Callable[[int, int, float], None],
        ctx: FetchClientContext[Any, Any, Any],
        runner: ProtocolRunner[BlockFetchState],
    ) -> None:
        self.control_message = control_message
        self.report_fetched = report_fetched
        self.ctx = ctx
        self.runner = runner
        # typed-protocols' receiveQueue: one handler per pipelined request.
        self.handlers: collections.deque[_ReceiveHandler] = collections.deque()
        self.handler_added = asyncio.Event()
        # Replies sent and replies the receiver has finished (``Collect``).
        self.sent = 0
        self.completed = 0
        self.reply_done = asyncio.Event()

    async def run(self) -> None:
        sender = asyncio.ensure_future(self._sender())
        receiver = asyncio.ensure_future(self._receiver())
        try:
            done, _ = await asyncio.wait({sender, receiver}, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                receiver.result()  # a protocol failure or a driver error
                raise AssertionError("block-fetch receiver ended")  # pragma: no cover
            sender.result()
        finally:
            for task in (sender, receiver):
                if not task.done():
                    task.cancel()
            for task in (sender, receiver):
                try:
                    await task
                except BaseException:  # already raised above, or cancelled
                    pass

    # --- the sender -------------------------------------------------------

    async def _sender(self) -> None:
        tracer = self.ctx.tracer
        while True:
            # senderIdle (C:94-105): collect what has arrived, then senderAwait.
            outstanding = self.sent - self.completed
            result = await acknowledge_fetch_request(
                tracer, self.control_message, self.ctx.state_vars
            )
            if result is None:
                tracer(ClientTerminating(outstanding))
                await self._terminate()
                return
            request, gsvs, limits = result
            # senderActive (C:135-182): one pipelined MsgRequestRange per fragment.
            for fragment in request.fragments:
                rng = _fragment_range(fragment)
                tracer(SendFetchRequest(fragment, gsvs))
                self.sent += 1
                await self.runner.send_pipelined(BfMsgRequestRange(rng.lower, rng.upper))
                # The receiver collects only once the runner counts the request.
                self.handlers.append(_ReceiveHandler(rng, fragment, limits))
                self.handler_added.set()

    async def _terminate(self) -> None:
        """``senderTerminate`` (C:186-194): collect every outstanding reply, then ``MsgClientDone``."""
        while self.completed < self.sent:
            self.reply_done.clear()
            await self.reply_done.wait()
        await self.runner.send_message(BfMsgClientDone())

    # --- the receiver -----------------------------------------------------

    async def _receiver(self) -> None:
        while True:
            while not self.handlers:
                self.handler_added.clear()
                await self.handler_added.wait()
            handler = self.handlers.popleft()
            await self._receiver_busy(handler)
            self.completed += 1
            self.reply_done.set()

    async def _receiver_busy(self, h: _ReceiveHandler) -> None:
        """``receiverBusy`` (C:197-229)."""
        policy = self.ctx.policy
        msg = await self.runner.collect()
        headers = h.fragment.to_oldest_first()
        if isinstance(msg, BfMsgNoBlocks):
            # The peer's chain may have forked since it announced the range;
            # no further checks (the FIXME at C:209-211).
            rejected_fetch_batch(
                self.ctx.tracer,
                policy.block_fetch_size,
                h.limits,
                h.range,
                headers,
                self.ctx.state_vars,
            )
            return
        if not isinstance(msg, BfMsgStartBatch):  # pragma: no cover - the runner checks
            raise AssertionError(f"block-fetch: {type(msg).__name__} in BFBusy")
        started_fetch_batch(self.ctx.tracer, h.limits, h.range, self.ctx.state_vars)
        await self._receiver_streaming(h, headers)

    async def _receiver_streaming(self, h: _ReceiveHandler, headers: list[Any]) -> None:
        """``receiverStreaming`` (C:231-290), its four cases in order."""
        policy = self.ctx.policy
        tracer = self.ctx.tracer
        i = 0
        while True:
            msg = await self.runner.collect()
            if isinstance(msg, BfMsgBatchDone):
                if i == len(headers):
                    complete_fetch_batch(tracer, h.limits, h.range, self.ctx.state_vars)
                    return
                raise BlockFetchProtocolFailureTooFewBlocks()
            if not isinstance(msg, BfMsgBlock):  # pragma: no cover - the runner checks
                raise AssertionError(f"block-fetch: {type(msg).__name__} in BFStreaming")
            if i == len(headers):
                raise BlockFetchProtocolFailureTooManyBlocks()
            header = headers[i]
            i += 1
            block = msg.block_cbor  # the decoded block (BlockFetchClientCodec)
            now = datetime.now(UTC)
            now_mono = time.monotonic()
            if block_point(header) != block_point(block):
                raise BlockFetchProtocolFailureWrongBlock()
            matched = policy.block_matches_header(header, block)
            if matched is None:
                raise BlockFetchProtocolFailureInvalidBody()
            # Added to the ChainDB before the in-flight update (C:278-282).
            await policy.add_fetched_block(block_point(header), matched)
            block_delay = (now - policy.header_forge_utc_time(header)).total_seconds()
            self.report_fetched(policy.block_fetch_size(header), block_slot(header), now_mono)
            complete_block_download(
                tracer,
                policy.block_fetch_size,
                h.limits,
                header,
                block_delay,
                self.ctx.state_vars,
            )


def _fragment_range(fragment: AnchoredFragment[Any]) -> ChainRange[Point]:
    """``ChainRange (blockPoint lower) (blockPoint upper)`` from ``AF.last`` / ``AF.head``.

    Haskell binds ``Right lower = AF.last fragment`` and ``Right upper =
    AF.head fragment`` lazily under a compiled-out ``assert (not (AF.null
    fragment))``; the strict ``ChainRange`` fields force them, so an empty
    fragment fails the irrefutable pattern (C:159-166). The decision never
    builds one.
    """
    if fragment.null():
        raise ValueError(
            "blockFetchClient: irrefutable pattern failed (Right lower = AF.last fragment)"
        )
    return ChainRange(block_point(fragment.last()), block_point(fragment.head()))


async def run_block_fetch_client(
    control_message: Callable[[], ControlMessage],
    report_fetched: Callable[[int, int, float], None],
    ctx: FetchClientContext[Any, Any, Any],
    runner: ProtocolRunner[BlockFetchState],
) -> None:
    """Run ``blockFetchClient`` on a runner the caller owns (tests, harnesses).

    Haskell: ``blockFetchClient _version controlMessageSTM reportFetched ctx``
    (C:72-92), run by ``runPipelinedPeer``.
    """
    await _Client(control_message, report_fetched, ctx, runner).run()


async def block_fetch_client(
    ctx: FetchClientContext[Any, Any, Any],
    channel: object,
    *,
    control_message: Callable[[], ControlMessage],
    report_fetched: Callable[[int, int, float], None] = _no_report,
    read_block: Callable[[Any], Any] | None = None,
    version: object = None,
) -> None:
    """Run the block-fetch client on a mux channel until it terminates or fails.

    Returns after ``MsgClientDone`` (the control message said
    ``Terminate``); raises a :class:`BlockFetchProtocolFailure`, the
    driver's ``ExceededSizeLimit``/``ExceededTimeLimit``/``DecoderFailure``,
    or whatever ``addFetchedBlock`` or the block raises, otherwise. The
    driver enforces ``byteLimitsBlockFetch`` and ``timeLimitsBlockFetch``, as
    consensus runs block fetch with ``runPipelinedPeerWithLimits``
    (ouroboros-consensus ``.../Ouroboros/Consensus/Network/NodeToNode.hs:905-931``).
    ``report_fetched`` is the ``FetchedMetricsTracer``: ``(blockFetchSize
    header, slot, monotonic time)`` per stored block. ``version`` is the
    negotiated version, unused as in Haskell.

    Haskell: ``blockFetchClient`` (C:72-92).
    """
    del version
    runner: ProtocolRunner[BlockFetchState] = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=BlockFetchProtocol(),
        codec=BlockFetchClientCodec(read_block),
        channel=channel,
        size_limits=byte_limits_block_fetch(),
        time_limits=time_limits_block_fetch(),
    )
    try:
        await run_block_fetch_client(control_message, report_fetched, ctx, runner)
    finally:
        await runner.aclose()
