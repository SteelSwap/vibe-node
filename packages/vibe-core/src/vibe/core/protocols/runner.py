"""ProtocolRunner: drives a typed protocol state machine over a mux channel.

The runner is the Python counterpart of a typed-protocols ``Driver`` built by
``Ouroboros.Network.Driver.Limits.driverWithLimits`` (or
``driverWithLimitsRnd``) and run by ``runPeerWithLimits`` /
``runPipelinedPeerWithLimits``
(vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs).
Haskell interprets a ``Peer`` (a free monad of Yield/Await/Collect steps); our
callers call the steps directly:

====================  ===================================================
Haskell step          ProtocolRunner
====================  ===================================================
``Yield``             :meth:`ProtocolRunner.send_message`
``Await``             :meth:`ProtocolRunner.recv_message`
``YieldPipelined``    :meth:`ProtocolRunner.send_pipelined`
``Collect Nothing``   :meth:`ProtocolRunner.collect`
``Collect (Just k)``  :meth:`ProtocolRunner.try_collect`
====================  ===================================================

Each step checks agency and message validity (the GADT indices in Haskell),
encodes or decodes through the protocol's :class:`~vibe.core.protocols.codec.Codec`,
and advances the state.

Receiving follows ``mkDriverWithLimits.recvMessage`` (Limits.hs:120-141) and
``runDecoderWithLimit`` (Limits.hs:281-331): one message is one CBOR item,
framed by :class:`~vibe.core.protocols.cbor_framing.CborItemScanner` over the
trailing bytes of the previous message plus as many channel chunks as it
takes; the state's byte limit is enforced on the buffered bytes, and the
state's time limit covers the whole receive. Failures are thrown as
``ExceededSizeLimit``, ``ExceededTimeLimit`` and ``DecoderFailure``
(:mod:`vibe.core.protocols.limits`). A codec with a ``prefix_check(token)``
method (see :mod:`vibe.core.protocols.cbor_prefix`) has each head of the item
checked as it arrives, so a wrong token fails the receive at once, as the
Haskell codec's incremental decoder does, not when the item ends.

Haskell frames every protocol by its decoder: a message ends where the codec's
decoder returns, and the bytes after it are the trailing input
(``DecodeDone x trailing``, Limits.hs:325-328). Item framing plus a prefix
check is the same thing for every codec whose decoder checks its declared
lengths, since such a decoder ends exactly where its item ends. Peer sharing's
decoder does not check them (``codecPeerSharing``, ouroboros-network
``protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:62-70``), so a
codec that sets ``frames_by_decoder = True`` is framed by
:class:`~vibe.core.protocols.cbor_framing.CborHeadStream` instead: the message
ends at the prefix check's last head, whatever the item structure.

Limits are optional: without them nothing is limited, as with
``Ouroboros.Network.Driver.Simple.runPeer``, which the Haskell node uses for
the node-to-client protocols (ouroboros-consensus
``Network/NodeToClient.hs:448-487``).

Spec reference:
    Ouroboros network spec, chapter "Mini Protocols": per-state size limits
    and timeouts; "If a space limit is violated, the connection SHOULD be
    torn down" (vendor/ouroboros-network/docs/network-spec/miniprotocols.tex).
"""

from __future__ import annotations

import asyncio
import collections
import logging
import random
from collections.abc import Callable
from typing import Generic

from vibe.core.protocols.agency import (
    Agency,
    Message,
    PeerRole,
    Protocol,
    ProtocolError,
    St,
)
from vibe.core.protocols.cbor_framing import (
    CborFramingError,
    CborHeadStream,
    CborItemScanner,
    PrefixCheck,
)
from vibe.core.protocols.codec import Codec, CodecError
from vibe.core.protocols.limits import (
    DecoderFailure,
    ExceededSizeLimit,
    ExceededTimeLimit,
    ProtocolSizeLimits,
    ProtocolTimeLimits,
    ProtocolTimeLimitsWithRnd,
)

__all__ = ["ChannelReader", "ProtocolRunner"]

logger = logging.getLogger(__name__)

# Compact the receive buffer once this many consumed bytes sit in front of it.
_COMPACT_AT = 1 << 16


class ProtocolRunner(Generic[St]):
    """Drives a typed protocol state machine over a multiplexer channel.

    Args:
        role: Whether this side is the Initiator (client) or Responder (server).
        protocol: The protocol definition (states, agency map, valid
            messages, state tokens).
        codec: Encodes/decodes messages for this mini-protocol.
        channel: The mux channel: ``send(bytes)`` and ``recv() -> bytes``
            (``None`` at end of input).
        size_limits: Per-state byte limits on incoming messages, or ``None``
            for no limit.
        time_limits: Per-state time limits on waiting for an incoming
            message, as :class:`ProtocolTimeLimits` or
            :class:`ProtocolTimeLimitsWithRnd`, or ``None`` for no limit.
        rnd: The generator for :class:`ProtocolTimeLimitsWithRnd` (Haskell's
            ``StdGen`` argument of ``runPeerWithLimitsRnd``,
            Limits.hs:460-487). Defaults to a fresh, OS-seeded generator.

    If ``codec`` has a ``prefix_check(token)`` method, received items are
    checked head by head with it (:class:`ChannelReader`'s ``prefix_check``).
    If it also sets ``frames_by_decoder = True``, a message ends where that
    check ends (:class:`ChannelReader`'s ``decoder_framing``).

    Haskell reference:
        ``driverWithLimits``/``driverWithLimitsRnd`` (Limits.hs:144-160,
        :261-278) with ``mkDriverWithLimits``/``mkDriverWithLimitsRnd``
        (Limits.hs:72-141, :183-255), as run by ``runPeerWithLimits`` and
        ``runPipelinedPeerWithLimits`` (Limits.hs:400-425, :497-522). The
        driver state ``Maybe bytes`` (trailing input) is the receive buffer.
    """

    __slots__ = (
        "_role",
        "_protocol",
        "_codec",
        "_channel",
        "_state",
        "_token",
        "_reader",
        "_unread",
        "_outstanding",
        "_results",
        "_recv_task",
        "_waiter",
        "_failure",
    )

    def __init__(
        self,
        role: PeerRole,
        protocol: Protocol[St],
        codec: Codec,
        channel: object,
        *,
        size_limits: ProtocolSizeLimits | None = None,
        time_limits: ProtocolTimeLimits | ProtocolTimeLimitsWithRnd | None = None,
        rnd: random.Random | None = None,
    ) -> None:
        self._role = role
        self._protocol = protocol
        self._codec = codec
        self._channel = channel
        self._state: St = protocol.initial_state()
        self._token: object = protocol.state_token(self._state, None)
        self._reader = ChannelReader(
            channel,
            size_limits=size_limits,
            time_limits=time_limits,
            rnd=rnd,
            prefix_check=getattr(codec, "prefix_check", None),
            decoder_framing=bool(getattr(codec, "frames_by_decoder", False)),
        )
        # Pipelining. ``_unread``: for each pipelined send whose reply the
        # background task has not finished reading, the [state, token] it is
        # awaited in, oldest first. ``_outstanding``: sends whose reply the
        # caller has not finished collecting. ``_results``: messages read but
        # not collected.
        self._unread: collections.deque[list[object]] = collections.deque()
        self._outstanding = 0
        self._results: collections.deque[Message[St]] = collections.deque()
        self._recv_task: asyncio.Task[None] | None = None
        self._waiter: asyncio.Future[None] | None = None
        self._failure: BaseException | None = None

    @property
    def state(self) -> St:
        """The current protocol state.

        With pipelined sends outstanding this is the sender's state: the
        state once every outstanding reply is collected (the index of the
        ``Peer`` continuation after ``YieldPipelined``).
        """
        return self._state

    @property
    def token(self) -> object:
        """The Haskell ``StateToken`` of :attr:`state` (``Protocol.state_token``)."""
        return self._token

    @property
    def role(self) -> PeerRole:
        """This runner's peer role."""
        return self._role

    @property
    def is_done(self) -> bool:
        """True if the protocol has reached a terminal state (Nobody has agency)."""
        return self._protocol.agency(self._state) is Agency.Nobody

    @property
    def trailing(self) -> bytes | None:
        """The bytes received after the last message: the driver's final state.

        Haskell: the ``Maybe bytes`` that ``runPeerWithLimits`` returns with
        the peer's result (Limits.hs:400-425; ``runPeerWithDriver``), which
        the mux pushes back to the ingress queue when the run ends
        (``pushBackIngressQueue``, network-mux Mux.hs:390-393; see
        :meth:`vibe.core.multiplexer.mux.MiniProtocolChannel.run_mini_protocol`).
        ``None`` when nothing is left.
        """
        return self._reader.trailing or None

    @property
    def outstanding(self) -> int:
        """Number of pipelined sends whose replies are not yet all collected."""
        return self._outstanding

    # ------------------------------------------------------------------
    # Agency and validity
    # ------------------------------------------------------------------

    def _we_have_agency(self, state: St) -> bool:
        ag = self._protocol.agency(state)
        if ag is Agency.Client:
            return self._role is PeerRole.Initiator
        if ag is Agency.Server:
            return self._role is PeerRole.Responder
        return False

    def _has_agency(self) -> bool:
        """Return True if this peer currently has agency."""
        return self._we_have_agency(self._state)

    def _reply_complete(self, state: St) -> bool:
        """A pipelined reply ends where we have agency again, or at the end.

        The end of a typed-protocols ``Receiver ps pr st' st''`` (``ReceiverDone``).
        """
        return self._we_have_agency(state) or self._protocol.agency(state) is Agency.Nobody

    def _check_send(self, message: Message[St]) -> None:
        ag = self._protocol.agency(self._state)
        if ag is Agency.Nobody:
            raise ProtocolError(f"Cannot send in terminal state {self._state!r}")
        if not self._has_agency():
            raise ProtocolError(
                f"Peer {self._role.value} does not have agency at "
                f"state {self._state!r} (agency is {ag.value})"
            )
        if message.from_state != self._state:
            raise ProtocolError(
                f"Message {message!r} expects from_state "
                f"{message.from_state!r} but current state is "
                f"{self._state!r}"
            )
        valid = self._protocol.valid_messages(self._state)
        if type(message) not in valid:
            raise ProtocolError(
                f"Message type {type(message).__name__} is not valid "
                f"at state {self._state!r}; valid types: "
                f"{[m.__name__ for m in valid]}"
            )

    def _encode(self, message: Message[St]) -> bytes:
        try:
            return self._codec.encode(message)
        except CodecError:
            raise
        except Exception as exc:
            raise CodecError(f"Failed to encode {type(message).__name__}: {exc}") from exc

    def _raise_failure(self) -> None:
        if self._failure is not None:
            raise self._failure

    def _check_not_pipelining(self, what: str) -> None:
        # typed-protocols' Yield, Await and Done require ``Outstanding pl ~ Z``
        # (vendor/typed-protocols/typed-protocols/src/Network/TypedProtocol/
        # Peer.hs:116-122, 149-154, 173-178): a peer leaves pipelined mode only
        # with every reply collected.
        if self._outstanding:
            raise ProtocolError(
                f"Cannot {what} with {self._outstanding} pipelined replies outstanding"
            )

    # ------------------------------------------------------------------
    # Yield / Await
    # ------------------------------------------------------------------

    async def send_message(self, message: Message[St]) -> None:
        """Send a protocol message (typed-protocols ``Yield``).

        Validates agency and message validity, encodes the message, sends
        it, and advances the state.

        Haskell: ``mkDriverWithLimits.sendMessage`` (Limits.hs:109-117).

        Raises:
            ProtocolError: No agency, wrong from_state, a message type not
                valid in the state, or pipelined replies outstanding.
            CodecError: Encoding failed.
            MuxClosedError: The mux channel is closed.
        """
        self._raise_failure()
        self._check_not_pipelining("send a non-pipelined message")
        self._check_send(message)
        data = self._encode(message)
        logger.debug(
            "send %s (%d bytes) [%s -> %s]",
            type(message).__name__,
            len(data),
            message.from_state,
            message.to_state,
        )
        await self._channel.send(data)
        # Advance state only after successful send.
        self._state = message.to_state
        self._token = self._protocol.state_token(self._state, message)

    async def recv_message(self) -> Message[St]:
        """Receive one protocol message (typed-protocols ``Await``).

        Frames one CBOR item from the trailing bytes and the channel under
        the current state's size and time limits, decodes it, validates it
        against the state, and advances the state.

        Haskell: ``mkDriverWithLimits.recvMessage`` (Limits.hs:120-141).

        Raises:
            ProtocolError: We have agency, the state is terminal, pipelined
                replies are outstanding, or the decoded message is not valid
                in the state.
            ExceededSizeLimit: The message is larger than the state's limit.
            ExceededTimeLimit: It did not arrive within the state's limit.
            DecoderFailure: The bytes are not a message (a ``CodecError``).
            MuxClosedError: The mux channel is closed.
        """
        self._raise_failure()
        self._check_not_pipelining("receive a non-pipelined message")
        ag = self._protocol.agency(self._state)
        if ag is Agency.Nobody:
            raise ProtocolError(f"Cannot receive in terminal state {self._state!r}")
        if self._has_agency():
            raise ProtocolError(
                f"Peer {self._role.value} has agency at state "
                f"{self._state!r} — should send, not receive"
            )
        message = await self._recv_in(self._state, self._token)
        self._state = message.to_state
        self._token = self._protocol.state_token(self._state, message)
        return message

    # ------------------------------------------------------------------
    # YieldPipelined / Collect
    # ------------------------------------------------------------------

    async def send_pipelined(
        self, message: Message[St], *, return_state: St | None = None
    ) -> None:
        """Send without waiting for the reply (typed-protocols ``YieldPipelined``).

        The reply is read in the background, in send order and under the
        limits of each state it passes through, starting as soon as the
        previous reply is complete; :meth:`collect` hands its messages over.
        ``runPipelinedPeerWithLimits`` (Limits.hs:497-522) also reads replies
        on a thread of their own, so a time limit runs whether or not the
        caller is collecting.

        Args:
            message: A message we have agency for in :attr:`state`.
            return_state: The state once the reply is complete, the ``st''``
                of ``YieldPipelined``'s ``Receiver ps pr st' st''``; it becomes
                :attr:`state` for the next send. The default,
                ``message.from_state``, is right for every Ouroboros
                request/reply pair (chain-sync ``MsgRequestNext``, block-fetch
                ``MsgRequestRange``, tx-submission ``MsgRequestTxIds`` and
                ``MsgRequestTxs``).

        Raises:
            ProtocolError: As :meth:`send_message` (but replies may be
                outstanding).
            ProtocolLimitFailure, DecoderFailure: An earlier pipelined
                receive failed.
        """
        self._raise_failure()
        self._check_send(message)
        data = self._encode(message)
        logger.debug(
            "send pipelined %s (%d bytes, %d outstanding)",
            type(message).__name__,
            len(data),
            self._outstanding,
        )
        await self._channel.send(data)
        self._unread.append(
            [message.to_state, self._protocol.state_token(message.to_state, message)]
        )
        self._outstanding += 1
        self._state = message.from_state if return_state is None else return_state
        self._token = self._protocol.state_token(self._state, None)
        if self._recv_task is None or self._recv_task.done():
            self._recv_task = asyncio.get_running_loop().create_task(
                self._run_receivers(), name="protocol-runner-receiver"
            )

    async def collect(self) -> Message[St]:
        """Return the next message of the oldest outstanding reply (``Collect``).

        A reply may take several messages (chain-sync's ``MsgAwaitReply`` then
        ``MsgRollForward``; block-fetch's ``MsgStartBatch``, the blocks and
        ``MsgBatchDone``); each call returns one. :attr:`outstanding` drops by
        one when the returned message completes its reply, that is, when it
        leads to a state where we have agency again.

        Raises:
            ProtocolError: Nothing is outstanding, or the reply was not valid.
            ProtocolLimitFailure, DecoderFailure: The background receive failed.
        """
        if not self._outstanding:
            raise ProtocolError("Cannot collect: nothing outstanding")
        while not self._results:
            self._raise_failure()
            task = self._recv_task
            if task is None or task.done():  # pragma: no cover - defensive
                raise ProtocolError("Cannot collect: the pipelined receiver has stopped")
            # Wake when the receiver queues a message, or ends (it failed).
            waiter: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._waiter = waiter
            try:
                await asyncio.wait({waiter, task}, return_when=asyncio.FIRST_COMPLETED)
            finally:
                self._waiter = None
                if not waiter.done():
                    waiter.cancel()
        message = self._results.popleft()
        if self._reply_complete(message.to_state):
            self._outstanding -= 1
        return message

    def try_collect(self) -> Message[St] | None:
        """The next message of the oldest outstanding reply if it has arrived, else ``None``.

        typed-protocols' ``Collect (Just k') k``: ``tryReadTQueue`` on the
        collect queue, ``k'`` (here ``None``) when nothing is there yet
        (vendor/typed-protocols/typed-protocols/src/Network/TypedProtocol/
        Driver.hs:315-323). A receive that has failed is raised.

        Raises:
            ProtocolError: Nothing is outstanding.
            ProtocolLimitFailure, DecoderFailure: The background receive failed.
        """
        if not self._outstanding:
            raise ProtocolError("Cannot collect: nothing outstanding")
        self._raise_failure()
        if not self._results:
            return None
        message = self._results.popleft()
        if self._reply_complete(message.to_state):
            self._outstanding -= 1
        return message

    async def aclose(self) -> None:
        """Stop the background receiver, if any.

        Haskell scopes the receiver thread to ``runPipelinedPeerWithDriver``;
        a caller that stops pipelining early calls this.
        """
        task = self._recv_task
        self._recv_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run_receivers(self) -> None:
        """Read the replies of outstanding pipelined sends, oldest first.

        A receiver awaits in the state its request led to and follows the
        reply's transitions until we have agency again (typed-protocols'
        ``Receiver``). Messages are queued for :meth:`collect` in order.

        Haskell: ``runPipelinedPeerReceiverQueue`` and
        ``runPipelinedPeerReceiver`` (vendor/typed-protocols/typed-protocols/
        src/Network/TypedProtocol/Driver.hs:325-372). One receiver thread runs
        the receivers oldest first and calls the driver's own ``recvMessage``
        for each message, so each reply gets the per-state limits of a plain
        ``Await``, its timer starting when the receiver begins to wait for it;
        the thread goes on to the next receiver without waiting for
        ``Collect``. Here the receiver task does the same through
        :meth:`_recv_in`.
        """
        try:
            while self._unread:
                receiver = self._unread[0]
                message = await self._recv_in(receiver[0], receiver[1])  # type: ignore[arg-type]
                self._results.append(message)
                nxt = message.to_state
                if self._reply_complete(nxt):
                    self._unread.popleft()
                else:
                    receiver[0] = nxt
                    receiver[1] = self._protocol.state_token(nxt, message)
                self._wake()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._failure = exc
            self._wake()

    def _wake(self) -> None:
        waiter = self._waiter
        if waiter is not None and not waiter.done():
            waiter.set_result(None)

    # ------------------------------------------------------------------
    # Receiving one message under limits
    # ------------------------------------------------------------------

    async def _recv_in(self, state: St, token: object) -> Message[St]:
        """Receive one message awaited in ``state`` (state token ``token``).

        Haskell: ``mkDriverWithLimits.recvMessage`` (Limits.hs:126-141) and
        ``mkDriverWithLimitsRnd.recvMessage`` (Limits.hs:239-255): frame
        under the limits, then decode (``DecoderFailure`` on failure).
        """
        data = await self._reader.read(token)
        try:
            message = self._codec.decode(data)
        except Exception as exc:
            raise DecoderFailure(token, exc) from exc

        if message.from_state != state:
            raise ProtocolError(f"Decoded {message!r} but current state is {state!r}")
        valid = self._protocol.valid_messages(state)
        if type(message) not in valid:
            raise ProtocolError(
                f"Decoded invalid message type {type(message).__name__} at state {state!r}"
            )
        logger.debug(
            "recv %s (%d bytes) [%s -> %s]",
            type(message).__name__,
            len(data),
            message.from_state,
            message.to_state,
        )
        return message


class ChannelReader:
    """The receive half of a driver with limits: frames one message per call.

    Holds the trailing input between messages and applies the size and time
    limits of the state token each message is awaited in. :class:`ProtocolRunner`
    receives through one; a client loop that frames messages itself (the
    pipelined block-fetch receiver) can use one directly.

    Haskell: the receive path of ``mkDriverWithLimits``/``mkDriverWithLimitsRnd``
    (Limits.hs:126-141, :239-255) with ``runDecoderWithLimit``
    (Limits.hs:281-331), up to but not including the codec's decode.

    Args:
        channel: ``recv() -> bytes`` (``None`` at end of input).
        size_limits: Per-state byte limits, or ``None`` for none.
        time_limits: Per-state time limits (plain or with a generator), or
            ``None`` for none.
        rnd: The generator threaded through :class:`ProtocolTimeLimitsWithRnd`.
        prefix_check: ``token -> PrefixCheck | None``: the codec's decoder
            for a message awaited in ``token``, as a head-by-head check
            (:mod:`vibe.core.protocols.cbor_prefix`). The first head it
            rejects is a ``DecoderFailure`` at once, as the Haskell codec's
            incremental decoder fails on its first wrong token
            (``DecodeFail``, Limits.hs:330-331), even while the item is
            incomplete. ``None`` checks only that the bytes are well-formed
            CBOR.
        decoder_framing: End each message where ``prefix_check`` ends, with
            :class:`~vibe.core.protocols.cbor_framing.CborHeadStream`, not
            where the CBOR item ends. Haskell's driver always ends a message
            where the decoder returns (``DecodeDone x trailing``,
            Limits.hs:325-328); this matters for a decoder that ignores
            declared lengths (peer sharing). Requires ``prefix_check``.

    Raises:
        TypeError: ``decoder_framing`` without a ``prefix_check``.
    """

    __slots__ = (
        "_channel",
        "_size_limits",
        "_time_limits",
        "_rnd",
        "_prefix_check",
        "_decoder_framing",
        "_buf",
        "_off",
    )

    def __init__(
        self,
        channel: object,
        *,
        size_limits: ProtocolSizeLimits | None = None,
        time_limits: ProtocolTimeLimits | ProtocolTimeLimitsWithRnd | None = None,
        rnd: random.Random | None = None,
        prefix_check: Callable[[object], PrefixCheck | None] | None = None,
        decoder_framing: bool = False,
    ) -> None:
        if decoder_framing and prefix_check is None:
            raise TypeError("decoder framing needs a prefix_check: the decoder ends the message")
        self._channel = channel
        self._prefix_check = prefix_check
        self._decoder_framing = decoder_framing
        self._size_limits = size_limits
        self._time_limits = time_limits
        self._rnd = rnd if rnd is not None else random.Random()
        # Received bytes not yet framed into a message (the driver state
        # ``Maybe bytes``, the trailing input), held as a buffer and the
        # offset of its first unconsumed byte.
        self._buf = bytearray()
        self._off = 0

    @property
    def trailing(self) -> bytes:
        """Bytes received after the last framed message."""
        return bytes(self._buf[self._off :])

    async def read(self, token: object) -> bytes:
        """Return the bytes of the next message, awaited in state token ``token``.

        Raises:
            ExceededSizeLimit: The message is longer than the token's limit.
            ExceededTimeLimit: It did not arrive within the token's limit.
            DecoderFailure: The bytes are not well-formed CBOR, the prefix
                check rejected a head, or the channel ended mid-message.
        """
        if self._size_limits is None:
            size_limit: int | None = None
            data_size: Callable[[bytes], int] = len
        else:
            size_limit = self._size_limits.size_limit_for_state(token)
            data_size = self._size_limits.data_size
        tl = self._time_limits
        if tl is None:
            time_limit: float | None = None
        elif isinstance(tl, ProtocolTimeLimitsWithRnd):
            time_limit, self._rnd = tl.time_limit_for_state_with_rnd(token, self._rnd)
        else:
            time_limit = tl.time_limit_for_state(token)

        # ``timeoutFn (fromMaybe (-1) limit)`` (Limits.hs:130-131): a negative
        # limit never times out and zero times out at once
        # (System.Timeout.timeout; network-mux Network/Mux/Timeout.hs:230-231).
        read = self._read_decoded if self._decoder_framing else self._read_item
        if time_limit is None or time_limit < 0:
            return await read(token, size_limit, data_size)
        if time_limit == 0:
            raise ExceededTimeLimit(token)
        try:
            async with asyncio.timeout(time_limit):
                return await read(token, size_limit, data_size)
        except TimeoutError:
            raise ExceededTimeLimit(token) from None

    def _compact(self) -> int:
        """Drop consumed bytes from the front of the buffer; return the start offset."""
        buf = self._buf
        if self._off and (self._off >= _COMPACT_AT or self._off == len(buf)):
            del buf[: self._off]
            self._off = 0
        return self._off

    async def _read_decoded(
        self, token: object, size_limit: int | None, data_size: Callable[[bytes], int]
    ) -> bytes:
        """Frame one message where the decoder (the prefix check) stops.

        Haskell: ``runDecoderWithLimit`` (Limits.hs:281-331) over a
        ``mkCodecCborLazyBS`` decoder. The accounting is :meth:`_read_item`'s:
        ``sz`` counts the input fed, trailing bytes first (Limits.hs:322-323);
        while the decoder is partial, ``sz > limit`` fails (Limits.hs:316-317);
        when it is done, ``sz`` less the bytes it left unread must fit
        (Limits.hs:325-328), and those bytes stay buffered as the start of the
        next message. A rejected head fails in the chunk it arrives in, before
        the size test (Limits.hs:330-331). End of input mid-message is a
        ``DecoderFailure`` (Limits.hs:319-321).
        """
        buf = self._buf
        start = self._compact()
        assert self._prefix_check is not None
        check = self._prefix_check(token)
        if check is None:
            # ``notActiveState``: no decoder exists for a state nobody sends in.
            raise DecoderFailure(token, "no decoder for this state")
        stream = CborHeadStream(start, check)
        sz = data_size(bytes(buf[start:])) if start < len(buf) else 0
        while True:
            try:
                end = stream.scan(buf)
            except CborFramingError as exc:
                raise DecoderFailure(token, exc) from exc
            if end is not None:
                consumed = sz - (data_size(bytes(buf[end:])) if end < len(buf) else 0)
                if size_limit is not None and consumed > size_limit:
                    raise ExceededSizeLimit(token)
                self._off = end
                return bytes(buf[start:end])
            if size_limit is not None and sz > size_limit:
                raise ExceededSizeLimit(token)
            chunk = await self._channel.recv()
            if chunk is None:
                raise DecoderFailure(token, "end of input")
            if chunk:
                buf += chunk
                sz += data_size(chunk)

    async def _read_item(
        self, token: object, size_limit: int | None, data_size: Callable[[bytes], int]
    ) -> bytes:
        """Frame one CBOR item from the trailing bytes and the channel.

        Haskell: ``runDecoderWithLimit`` (Limits.hs:281-331). ``sz`` counts the
        input fed to the decoder, trailing bytes first (Limits.hs:322-323).
        While the item is incomplete and ``sz > limit`` the message has
        exceeded its limit (Limits.hs:316-317), so a last chunk may pass the
        limit only if the item ends inside it, and then the item itself, ``sz``
        less the new trailing bytes, must fit (Limits.hs:325-328). A head the
        prefix check rejects fails the decode in the chunk it arrives in,
        before the size test, as ``DecodeFail`` is returned before ``go``
        looks at ``sz`` again (Limits.hs:330-331).
        """
        buf = self._buf
        start = self._compact()
        check = None if self._prefix_check is None else self._prefix_check(token)
        scanner = CborItemScanner(start, check)
        sz = data_size(bytes(buf[start:])) if start < len(buf) else 0
        while True:
            if start < len(buf):
                try:
                    end = scanner.scan(buf)
                except CborFramingError as exc:
                    raise DecoderFailure(token, exc) from exc
                if end is not None:
                    if scanner.check is not None:
                        await self._read_past_item(
                            token, scanner.check, end, size_limit, data_size, sz
                        )
                    consumed = sz - (data_size(bytes(buf[end:])) if end < len(buf) else 0)
                    if size_limit is not None and consumed > size_limit:
                        raise ExceededSizeLimit(token)
                    self._off = end
                    return bytes(buf[start:end])
            if size_limit is not None and sz > size_limit:
                raise ExceededSizeLimit(token)
            chunk = await self._channel.recv()
            if chunk is None:
                # ``recv`` returned Nothing: the decoder is fed end of input
                # and fails (Limits.hs:319-321).
                raise DecoderFailure(token, "end of input")
            if chunk:
                buf += chunk
                sz += data_size(chunk)

    async def _read_past_item(
        self,
        token: object,
        check: PrefixCheck,
        pos: int,
        size_limit: int | None,
        data_size: Callable[[bytes], int],
        sz: int,
    ) -> None:
        """Feed ``check`` the heads after the item, as the decoder reads on; always raises.

        A ``cborg`` decoder does not stop at an array's declared end: after
        ``decodeListLen`` returns 0, ``decodeWord`` reads the next token,
        whatever item it belongs to. For a codec that checks its declared
        lengths no message has length 0, so such a decoder fails, but only once
        that token has arrived; until then it is ``DecodePartial`` under the
        same size and time limits (Limits.hs:314-321). Item framing assumes
        that a check never ends past or before its item, which holds for every
        codec that checks its lengths; a check that ends without failing here
        is a ``DecoderFailure``. Peer sharing does not check them (``80 02`` is
        its ``MsgDone``), which is why it is framed by decoder
        (:meth:`_read_decoded`) and never reaches this method.
        """
        buf = self._buf
        scanner = CborItemScanner(pos, check, primed=True)
        while True:
            if pos < len(buf):
                try:
                    end = scanner.scan(buf)
                except CborFramingError as exc:
                    raise DecoderFailure(token, exc) from exc
                if scanner.check is None:
                    raise DecoderFailure(token, "the decoder read past the end of the item")
                if end is not None:
                    pos = end
                    scanner = CborItemScanner(pos, check, primed=True)
                    continue
            if size_limit is not None and sz > size_limit:
                raise ExceededSizeLimit(token)
            chunk = await self._channel.recv()
            if chunk is None:
                raise DecoderFailure(token, "end of input")
            if chunk:
                buf += chunk
                sz += data_size(chunk)
