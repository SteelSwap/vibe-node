"""Chain-Sync miniprotocol — typed protocol FSM, codec, and client.

Implements the chain-sync miniprotocol as a typed state machine following
the Ouroboros typed-protocols pattern. The protocol has four states:

    StIdle      — Client has agency (can RequestNext, FindIntersect, or Done)
    StNext      — Server has agency (will RollForward, RollBackward, or AwaitReply)
    StIntersect — Server has agency (will IntersectFound or IntersectNotFound)
    StDone      — Nobody has agency (terminal)

The Haskell spec distinguishes two sub-states within StNext:
    TokCanAwait  — server may respond with AwaitReply, RollForward, or RollBackward
    TokMustReply — server must respond with RollForward or RollBackward (no AwaitReply)

After MsgAwaitReply, the protocol transitions from StNext(CanAwait) to
StNext(MustReply). We model this with a single StNext enum value and
track the can_await / must_reply distinction at the client level, since
the wire protocol uses the same state for both and the distinction only
affects which server responses are valid.

Haskell reference:
    Ouroboros/Network/Protocol/ChainSync/Type.hs (ChainSync protocol type)
    Ouroboros/Network/Protocol/ChainSync/Client.hs (ChainSyncClient)
    Ouroboros/Network/Protocol/ChainSync/Codec.hs  (codecChainSync)

Spec reference:
    Ouroboros network spec, Section 3.2 "Chain Sync Mini-Protocol"
"""

from __future__ import annotations

import asyncio
import enum
import logging
import random
import time
from collections.abc import Awaitable, Callable, Generator
from typing import Any

from vibe.cardano.network.block_prefix import decode_point, decode_tip
from vibe.cardano.network.chainsync import (
    ORIGIN,
    MsgAwaitReply,
    MsgDone,
    MsgFindIntersect,
    MsgIntersectFound,
    MsgIntersectNotFound,
    MsgRequestNext,
    MsgRollBackward,
    MsgRollForward,
    PointOrOrigin,
    Tip,
    decode_client_message,
    decode_server_message,
    encode_await_reply,
    encode_done,
    encode_find_intersect,
    encode_intersect_found,
    encode_intersect_not_found,
    encode_request_next,
    encode_roll_backward,
    encode_roll_forward,
)
from vibe.core.protocols.agency import (
    Agency,
    Message,
    PeerRole,
    Protocol,
    ProtocolError,
)
from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import (
    decode_list_len,
    decode_list_len_or_indef,
    decode_sequence_len_indef,
    decode_sequence_len_n,
    decode_word,
    fail,
    skip,
)
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import (
    SHORT_WAIT,
    SMALL_BYTE_LIMIT,
    ProtocolSizeLimits,
    ProtocolTimeLimitsWithRnd,
)
from vibe.core.protocols.runner import ProtocolRunner

__all__ = [
    "DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT",
    "MAX_CHAIN_SYNC_TIMEOUT",
    "MIN_CHAIN_SYNC_TIMEOUT",
    "ChainSyncState",
    "ChainSyncStateToken",
    "byte_limits_chain_sync",
    "chain_sync_prefix_check",
    "time_limits_chain_sync",
    "ChainSyncProtocol",
    "ChainSyncCodec",
    "ChainSyncClient",
    "ChainProvider",
    "run_chain_sync",
    "run_chain_sync_server",
    # Re-export message wrappers for convenience
    "CsMsgRequestNext",
    "CsMsgAwaitReply",
    "CsMsgRollForward",
    "CsMsgRollBackward",
    "CsMsgFindIntersect",
    "CsMsgIntersectFound",
    "CsMsgIntersectNotFound",
    "CsMsgDone",
]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Protocol states
# ---------------------------------------------------------------------------


class ChainSyncState(enum.Enum):
    """States of the chain-sync miniprotocol state machine.

    Haskell reference: ChainSync type, with constructors
        StIdle, StNext (StCanAwait | StMustReply), StIntersect, StDone.

    We collapse StNext's two sub-states into a single value here.
    The TokCanAwait/TokMustReply distinction is tracked at the client
    level since it only affects which server responses are valid, not
    the fundamental agency assignment.
    """

    StIdle = "st_idle"
    StNext = "st_next"
    StIntersect = "st_intersect"
    StDone = "st_done"


class ChainSyncStateToken(enum.Enum):
    """Haskell's ``SingChainSync`` state tokens.

    Haskell: ``SingIdle``, ``SingNext SingCanAwait``, ``SingNext SingMustReply``,
    ``SingIntersect``, ``SingDone``
    (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Type.hs:65-69, :91-92).
    ``ChainSyncState.StNext`` has two tokens: ``MsgRequestNext`` leads to
    ``StNext StCanAwait`` and ``MsgAwaitReply`` to ``StNext StMustReply``
    (Type.hs:112-120). The per-state limits are keyed by token.
    """

    StIdle = "SingIdle"
    StNextCanAwait = "SingNext SingCanAwait"
    StNextMustReply = "SingNext SingMustReply"
    StIntersect = "SingIntersect"
    StDone = "SingDone"


# ---------------------------------------------------------------------------
# Size and time limits (Haskell, not the spec: see docs/specs/gaps/miniprotocols_n2n.md)
# ---------------------------------------------------------------------------

#: ``minChainSyncTimeout = 601`` seconds
#: (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs:56-57).
MIN_CHAIN_SYNC_TIMEOUT: float = 601.0
#: ``maxChainSyncTimeout = 911`` seconds (ChainSync/Codec.hs:62-63).
MAX_CHAIN_SYNC_TIMEOUT: float = 911.0
#: ``defaultChainSyncIdleTimeout = ChainSyncIdleTimeout 3373`` seconds
#: (vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion/Configuration.hs:80-81),
#: the value cardano-node uses unless ``ChainSyncIdleTimeout`` is configured
#: (cardano-node ``Cardano/Node/Run.hs:538-542``; 0 there means no timeout).
DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT: float = 3373.0

_CHAIN_SYNC_SIZE_LIMITS: dict[ChainSyncStateToken, int] = {
    ChainSyncStateToken.StIdle: SMALL_BYTE_LIMIT,
    ChainSyncStateToken.StNextCanAwait: SMALL_BYTE_LIMIT,
    ChainSyncStateToken.StNextMustReply: SMALL_BYTE_LIMIT,
    ChainSyncStateToken.StIntersect: SMALL_BYTE_LIMIT,
}


def _not_active_state(token: object) -> Any:
    # Haskell's ``notActiveState``: limits are never asked for StDone.
    raise ProtocolError(f"chain-sync: no limit in the inactive state {token!r}")


def byte_limits_chain_sync(data_size: Callable[[bytes], int] = len) -> ProtocolSizeLimits:
    """``byteLimitsChainSync``: ``smallByteLimit`` in every active state.

    Haskell: ``Ouroboros.Network.Protocol.ChainSync.Codec.byteLimitsChainSync``
    (ChainSync/Codec.hs:39-51), applied by consensus as
    ``byteLimitsChainSync size`` with ``size = BSL.length``
    (ouroboros-consensus ``Network/NodeToNode.hs:740-756``).
    """

    def state_to_limit(token: object) -> int:
        try:
            return _CHAIN_SYNC_SIZE_LIMITS[token]  # type: ignore[index]
        except KeyError:
            return _not_active_state(token)

    return ProtocolSizeLimits(size_limit_for_state=state_to_limit, data_size=data_size)


def time_limits_chain_sync(
    idle_timeout: float | None, peer_trustable: bool
) -> ProtocolTimeLimitsWithRnd:
    """``timeLimitsChainSync idleTimeout peerTrustable``.

    ========================  ===========================================
    state token               timeout (s)
    ========================  ===========================================
    ``StIdle``                ``idle_timeout`` (``None``: no timeout)
    ``StNext StCanAwait``     ``shortWait`` (10)
    ``StNext StMustReply``    untrusted: uniform in [601, 911]; trusted: none
    ``StIntersect``           ``shortWait`` (10)
    ========================  ===========================================

    Haskell:
    ``Cardano.Network.Protocol.ChainSync.Codec.TimeLimits.timeLimitsChainSync``
    (vendor/ouroboros-network/cardano-diffusion/protocols/lib/Cardano/Network/Protocol/ChainSync/Codec/TimeLimits.hs:43-87).
    The MustReply draw is ``randomR (minChainSyncTimeout, maxChainSyncTimeout)``
    over ``Double`` (TimeLimits.hs:80-86); the comment above it still says
    135-269 s but the bounds are 601 and 911. Only outbound peers the
    topology marks trustable are ``IsTrustable``; inbound peers never are
    (TimeLimits.hs:47-52), and consensus runs the chain-sync server with
    ``IsNotTrustable`` (``Network/NodeToNode.hs:875-880``).

    Args:
        idle_timeout: ``ChainSyncIdleTimeout t`` as ``t`` seconds, or ``None``
            for ``ChainSyncNoIdleTimeout``.
        peer_trustable: ``IsTrustable`` (``True``) or ``IsNotTrustable``.
    """

    def state_to_limit(token: object, rnd: random.Random) -> tuple[float | None, random.Random]:
        if token is ChainSyncStateToken.StIdle:
            return idle_timeout, rnd
        if token is ChainSyncStateToken.StIntersect:
            return SHORT_WAIT, rnd
        if token is ChainSyncStateToken.StNextCanAwait:
            return SHORT_WAIT, rnd
        if token is ChainSyncStateToken.StNextMustReply:
            if peer_trustable:
                return None, rnd
            return rnd.uniform(MIN_CHAIN_SYNC_TIMEOUT, MAX_CHAIN_SYNC_TIMEOUT), rnd
        return _not_active_state(token), rnd

    return ProtocolTimeLimitsWithRnd(time_limit_for_state_with_rnd=state_to_limit)


# ---------------------------------------------------------------------------
# Typed messages (Message wrappers with state transitions)
# ---------------------------------------------------------------------------
# These wrap the plain dataclass messages from chainsync.py, adding
# from_state/to_state as required by the typed-protocols framework.
# The naming convention uses "Cs" prefix to avoid colliding with the
# underlying message dataclasses.


class CsMsgRequestNext(Message[ChainSyncState]):
    """Client -> Server: request next chain update.

    Transition: StIdle -> StNext
    """

    __slots__ = ("inner",)

    def __init__(self) -> None:
        super().__init__(
            from_state=ChainSyncState.StIdle,
            to_state=ChainSyncState.StNext,
        )
        self.inner = MsgRequestNext()


class CsMsgAwaitReply(Message[ChainSyncState]):
    """Server -> Client: consumer is caught up, wait for new data.

    Transition: StNext -> StNext

    In the Haskell spec this transitions from StNext(TokCanAwait) to
    StNext(TokMustReply). Since we model both as StNext, this is a
    self-transition. The client tracks must_reply state internally.
    """

    __slots__ = ("inner",)

    def __init__(self) -> None:
        super().__init__(
            from_state=ChainSyncState.StNext,
            to_state=ChainSyncState.StNext,
        )
        self.inner = MsgAwaitReply()


class CsMsgRollForward(Message[ChainSyncState]):
    """Server -> Client: extend chain with this header.

    Transition: StNext -> StIdle
    """

    __slots__ = ("inner",)

    def __init__(self, header: bytes, tip: Tip) -> None:
        super().__init__(
            from_state=ChainSyncState.StNext,
            to_state=ChainSyncState.StIdle,
        )
        self.inner = MsgRollForward(header=header, tip=tip)

    @property
    def header(self) -> bytes:
        return self.inner.header

    @property
    def tip(self) -> Tip:
        return self.inner.tip


class CsMsgRollBackward(Message[ChainSyncState]):
    """Server -> Client: roll back to this point.

    Transition: StNext -> StIdle
    """

    __slots__ = ("inner",)

    def __init__(self, point: PointOrOrigin, tip: Tip) -> None:
        super().__init__(
            from_state=ChainSyncState.StNext,
            to_state=ChainSyncState.StIdle,
        )
        self.inner = MsgRollBackward(point=point, tip=tip)

    @property
    def point(self) -> PointOrOrigin:
        return self.inner.point

    @property
    def tip(self) -> Tip:
        return self.inner.tip


class CsMsgFindIntersect(Message[ChainSyncState]):
    """Client -> Server: find intersection from candidate points.

    Transition: StIdle -> StIntersect
    """

    __slots__ = ("inner",)

    def __init__(self, points: list[PointOrOrigin]) -> None:
        super().__init__(
            from_state=ChainSyncState.StIdle,
            to_state=ChainSyncState.StIntersect,
        )
        self.inner = MsgFindIntersect(points=points)

    @property
    def points(self) -> list[PointOrOrigin]:
        return self.inner.points


class CsMsgIntersectFound(Message[ChainSyncState]):
    """Server -> Client: intersection found at this point.

    Transition: StIntersect -> StIdle
    """

    __slots__ = ("inner",)

    def __init__(self, point: PointOrOrigin, tip: Tip) -> None:
        super().__init__(
            from_state=ChainSyncState.StIntersect,
            to_state=ChainSyncState.StIdle,
        )
        self.inner = MsgIntersectFound(point=point, tip=tip)

    @property
    def point(self) -> PointOrOrigin:
        return self.inner.point

    @property
    def tip(self) -> Tip:
        return self.inner.tip


class CsMsgIntersectNotFound(Message[ChainSyncState]):
    """Server -> Client: no intersection found.

    Transition: StIntersect -> StIdle
    """

    __slots__ = ("inner",)

    def __init__(self, tip: Tip) -> None:
        super().__init__(
            from_state=ChainSyncState.StIntersect,
            to_state=ChainSyncState.StIdle,
        )
        self.inner = MsgIntersectNotFound(tip=tip)

    @property
    def tip(self) -> Tip:
        return self.inner.tip


class CsMsgDone(Message[ChainSyncState]):
    """Client -> Server: terminate the protocol.

    Transition: StIdle -> StDone
    """

    __slots__ = ("inner",)

    def __init__(self) -> None:
        super().__init__(
            from_state=ChainSyncState.StIdle,
            to_state=ChainSyncState.StDone,
        )
        self.inner = MsgDone()


# ---------------------------------------------------------------------------
# Protocol definition
# ---------------------------------------------------------------------------

# Pre-computed frozen sets for valid_messages — avoids allocating every call.
_IDLE_MESSAGES: frozenset[type[Message[ChainSyncState]]] = frozenset(
    {CsMsgRequestNext, CsMsgFindIntersect, CsMsgDone}
)
_NEXT_MESSAGES: frozenset[type[Message[ChainSyncState]]] = frozenset(
    {CsMsgAwaitReply, CsMsgRollForward, CsMsgRollBackward}
)
_INTERSECT_MESSAGES: frozenset[type[Message[ChainSyncState]]] = frozenset(
    {CsMsgIntersectFound, CsMsgIntersectNotFound}
)
_DONE_MESSAGES: frozenset[type[Message[ChainSyncState]]] = frozenset()


class ChainSyncProtocol(Protocol[ChainSyncState]):
    """Chain-sync miniprotocol state machine definition.

    Agency map:
        StIdle      -> Client (Initiator sends)
        StNext      -> Server (Responder sends)
        StIntersect -> Server (Responder sends)
        StDone      -> Nobody (terminal)

    Haskell reference:
        instance Protocol (ChainSync header point tip) where
            type ClientHasAgency st = st ~ 'StIdle
            type ServerHasAgency st = ...  (StNext or StIntersect)
            type NobodyHasAgency st = st ~ 'StDone
    """

    _AGENCY_MAP = {
        ChainSyncState.StIdle: Agency.Client,
        ChainSyncState.StNext: Agency.Server,
        ChainSyncState.StIntersect: Agency.Server,
        ChainSyncState.StDone: Agency.Nobody,
    }

    _VALID_MESSAGES = {
        ChainSyncState.StIdle: _IDLE_MESSAGES,
        ChainSyncState.StNext: _NEXT_MESSAGES,
        ChainSyncState.StIntersect: _INTERSECT_MESSAGES,
        ChainSyncState.StDone: _DONE_MESSAGES,
    }

    def initial_state(self) -> ChainSyncState:
        return ChainSyncState.StIdle

    def agency(self, state: ChainSyncState) -> Agency:
        try:
            return self._AGENCY_MAP[state]
        except KeyError:
            raise ProtocolError(f"Unknown chain-sync state: {state!r}")

    def valid_messages(self, state: ChainSyncState) -> frozenset[type[Message[ChainSyncState]]]:
        try:
            return self._VALID_MESSAGES[state]
        except KeyError:
            raise ProtocolError(f"Unknown chain-sync state: {state!r}")

    _TOKENS = {
        ChainSyncState.StIdle: ChainSyncStateToken.StIdle,
        ChainSyncState.StIntersect: ChainSyncStateToken.StIntersect,
        ChainSyncState.StDone: ChainSyncStateToken.StDone,
    }

    def state_token(
        self, state: ChainSyncState, message: Message[ChainSyncState] | None
    ) -> ChainSyncStateToken:
        """The ``SingChainSync`` token: ``StNext`` is ``StMustReply`` after
        ``MsgAwaitReply`` and ``StCanAwait`` after ``MsgRequestNext``
        (ChainSync/Type.hs:112-120).
        """
        if state is ChainSyncState.StNext:
            if isinstance(message, CsMsgAwaitReply):
                return ChainSyncStateToken.StNextMustReply
            return ChainSyncStateToken.StNextCanAwait
        return self._TOKENS[state]


# ---------------------------------------------------------------------------
# Codec
# ---------------------------------------------------------------------------

_NEXT = (ChainSyncStateToken.StNextCanAwait, ChainSyncStateToken.StNextMustReply)


def _decode_points(head: CborHead) -> Generator[None, CborHead]:
    """``decodeList decodePoint`` (ChainSync/Codec.hs:209-214): definite or indefinite."""
    n = decode_list_len_or_indef(head)
    if n is None:
        yield from decode_sequence_len_indef((yield), decode_point)
    else:
        yield from decode_sequence_len_n(n, decode_point)


def _chain_sync_decode(token: ChainSyncStateToken) -> Generator[None, CborHead]:
    """``codecChainSync``'s ``decode stok`` as a prefix check.

    Haskell: ouroboros-network f4bf3dd0,
    ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs:141-193``:
    ``decodeListLen``, ``decodeWord``, then ``case (key, len, stok)``; every
    other combination ``fail``s ("unexpected key"). The header decoder is the
    consensus ``decodeNodeToNode`` and is passed over.
    """
    n = decode_list_len((yield))
    key = decode_word((yield))
    T = ChainSyncStateToken
    if (key, n) == (0, 1) and token is T.StIdle:
        return  # MsgRequestNext
    if (key, n) == (1, 1) and token is T.StNextCanAwait:
        return  # MsgAwaitReply
    if (key, n) == (2, 3) and token in _NEXT:  # MsgRollForward
        yield from skip((yield))
        yield from decode_tip((yield))
        return
    if (key, n) == (3, 3) and token in _NEXT:  # MsgRollBackward
        yield from decode_point((yield))
        yield from decode_tip((yield))
        return
    if (key, n) == (4, 2) and token is T.StIdle:  # MsgFindIntersect
        yield from _decode_points((yield))
        return
    if (key, n) == (5, 3) and token is T.StIntersect:  # MsgIntersectFound
        yield from decode_point((yield))
        yield from decode_tip((yield))
        return
    if (key, n) == (6, 2) and token is T.StIntersect:  # MsgIntersectNotFound
        yield from decode_tip((yield))
        return
    if (key, n) == (7, 1) and token is T.StIdle:
        return  # MsgDone
    fail(f"codecChainSync ({token.value}) unexpected key ({key}, {n})")


def chain_sync_prefix_check(token: object) -> Generator[None, CborHead] | None:
    """The prefix check for a chain-sync message awaited in ``token``.

    ``None`` for ``StDone`` (never awaited: ``notActiveState``).
    """
    if not isinstance(token, ChainSyncStateToken) or token is ChainSyncStateToken.StDone:
        return None
    return _chain_sync_decode(token)


class ChainSyncCodec:
    """CBOR codec for chain-sync miniprotocol messages.

    Wraps the encode/decode functions from chainsync.py, translating
    between typed Message wrappers (CsMsg*) and raw CBOR bytes.

    Implements the Codec protocol (structural typing), and
    :meth:`prefix_check`, so the runner fails a wrong token as soon as it
    arrives (Haskell's incremental ``codecChainSync`` decoder).
    """

    @staticmethod
    def prefix_check(token: object) -> Generator[None, CborHead] | None:
        """:func:`chain_sync_prefix_check`."""
        return chain_sync_prefix_check(token)

    def encode(self, message: Message[ChainSyncState]) -> bytes:
        """Encode a typed chain-sync message to CBOR bytes.

        Dispatches to the appropriate encode_* function based on
        the message type.
        """
        if isinstance(message, CsMsgRequestNext):
            return encode_request_next()
        elif isinstance(message, CsMsgFindIntersect):
            return encode_find_intersect(message.points)
        elif isinstance(message, CsMsgDone):
            return encode_done()
        elif isinstance(message, CsMsgAwaitReply):
            return encode_await_reply()
        elif isinstance(message, CsMsgRollForward):
            return encode_roll_forward(message.header, message.tip)
        elif isinstance(message, CsMsgRollBackward):
            return encode_roll_backward(message.point, message.tip)
        elif isinstance(message, CsMsgIntersectFound):
            return encode_intersect_found(message.point, message.tip)
        elif isinstance(message, CsMsgIntersectNotFound):
            return encode_intersect_not_found(message.tip)
        else:
            raise CodecError(f"Unknown chain-sync message type: {type(message).__name__}")

    def decode(self, data: bytes) -> Message[ChainSyncState]:
        """Decode CBOR bytes into a typed chain-sync message.

        Tries server-side decode first, then client-side. This allows
        the codec to work for both client and server roles.
        """
        try:
            return self._decode_server(data)
        except ValueError:
            pass
        try:
            return self._decode_client(data)
        except ValueError:
            pass
        raise CodecError(f"Failed to decode chain-sync message ({len(data)} bytes)")

    def _decode_server(self, data: bytes) -> Message[ChainSyncState]:
        """Decode a server-to-client message."""
        msg = decode_server_message(data)

        if isinstance(msg, MsgAwaitReply):
            return CsMsgAwaitReply()
        elif isinstance(msg, MsgRollForward):
            return CsMsgRollForward(header=msg.header, tip=msg.tip)
        elif isinstance(msg, MsgRollBackward):
            return CsMsgRollBackward(point=msg.point, tip=msg.tip)
        elif isinstance(msg, MsgIntersectFound):
            return CsMsgIntersectFound(point=msg.point, tip=msg.tip)
        elif isinstance(msg, MsgIntersectNotFound):
            return CsMsgIntersectNotFound(tip=msg.tip)
        else:
            raise ValueError(f"Unexpected server message: {type(msg).__name__}")

    def _decode_client(self, data: bytes) -> Message[ChainSyncState]:
        """Decode a client-to-server message."""
        msg = decode_client_message(data)

        if isinstance(msg, MsgRequestNext):
            return CsMsgRequestNext()
        elif isinstance(msg, MsgFindIntersect):
            return CsMsgFindIntersect(points=msg.points)
        elif isinstance(msg, MsgDone):
            return CsMsgDone()
        else:
            raise ValueError(f"Unexpected client message: {type(msg).__name__}")


# ---------------------------------------------------------------------------
# High-level client
# ---------------------------------------------------------------------------


class ChainSyncClient:
    """High-level chain-sync client that uses ProtocolRunner.

    Legacy: the driver of :func:`run_chain_sync` and of the server tests. The
    consensus client (``chainSyncClient``) is
    :mod:`vibe.cardano.network.chainsync_client`; m7.7.12 moves the node onto
    it and removes this class with :func:`run_chain_sync`.

    Provides ergonomic async methods for the three client-side actions:
    find_intersection, request_next, and done. Handles the AwaitReply
    sub-state internally, blocking until the server provides a real
    response (RollForward or RollBackward).

    Parameters
    ----------
    runner : ProtocolRunner[ChainSyncState]
        A protocol runner already set up with ChainSyncProtocol, codec,
        and a connected mux channel.
    """

    __slots__ = ("_runner",)

    def __init__(self, runner: ProtocolRunner[ChainSyncState]) -> None:
        self._runner = runner

    @property
    def state(self) -> ChainSyncState:
        """Current protocol state."""
        return self._runner.state

    @property
    def is_done(self) -> bool:
        """Whether the protocol has terminated."""
        return self._runner.is_done

    async def find_intersection(
        self, points: list[PointOrOrigin]
    ) -> tuple[PointOrOrigin | None, Tip]:
        """Send FindIntersect and return the result.

        Parameters
        ----------
        points : list[PointOrOrigin]
            Candidate intersection points, highest slot first.

        Returns:
        -------
        tuple[PointOrOrigin | None, Tip]
            The intersection point (or None if not found) and the
            server's current tip.

        Raises:
        ------
        ProtocolError
            If not in StIdle state.
        """
        await self._runner.send_message(CsMsgFindIntersect(points))
        response = await self._runner.recv_message()

        if isinstance(response, CsMsgIntersectFound):
            return (response.point, response.tip)
        elif isinstance(response, CsMsgIntersectNotFound):
            return (None, response.tip)
        else:
            raise ProtocolError(f"Unexpected response to FindIntersect: {type(response).__name__}")

    async def request_next(
        self,
    ) -> CsMsgRollForward | CsMsgRollBackward | CsMsgAwaitReply:
        """Send RequestNext and return the server's response.

        If the server responds with AwaitReply, this returns immediately
        with the AwaitReply message. The caller can then wait and call
        recv_after_await() to get the actual roll forward/backward.

        Returns:
        -------
        CsMsgRollForward | CsMsgRollBackward | CsMsgAwaitReply
            The server's response.
        """
        await self._runner.send_message(CsMsgRequestNext())
        response = await self._runner.recv_message()

        if isinstance(response, (CsMsgRollForward, CsMsgRollBackward, CsMsgAwaitReply)):
            return response
        else:
            raise ProtocolError(f"Unexpected response to RequestNext: {type(response).__name__}")

    async def recv_after_await(self) -> CsMsgRollForward | CsMsgRollBackward:
        """Receive the server's response after an AwaitReply.

        After AwaitReply, the protocol is in StNext(MustReply) — the
        server MUST send RollForward or RollBackward. No further
        AwaitReply is permitted.

        Returns:
        -------
        CsMsgRollForward | CsMsgRollBackward
            The server's response with chain data.

        Raises:
        ------
        ProtocolError
            If the server sends an unexpected message (including another
            AwaitReply, which violates the MustReply invariant).
        """
        response = await self._runner.recv_message()

        if isinstance(response, (CsMsgRollForward, CsMsgRollBackward)):
            return response
        elif isinstance(response, CsMsgAwaitReply):
            raise ProtocolError(
                "Server sent AwaitReply after AwaitReply — violates "
                "TokMustReply invariant. After AwaitReply, the server "
                "must respond with RollForward or RollBackward."
            )
        else:
            raise ProtocolError(f"Unexpected message after AwaitReply: {type(response).__name__}")

    async def done(self) -> None:
        """Send Done to terminate the protocol.

        After calling this, no further messages can be sent or received.
        """
        await self._runner.send_message(CsMsgDone())


# ---------------------------------------------------------------------------
# High-level sync loop
# ---------------------------------------------------------------------------

#: Type alias for roll-forward callback.
OnRollForward = Callable[[bytes, Tip], Awaitable[None]]

#: Type alias for roll-backward callback.
OnRollBackward = Callable[[PointOrOrigin, Tip], Awaitable[None]]


async def run_chain_sync(
    channel: object,
    known_points: list[PointOrOrigin],
    on_roll_forward: OnRollForward,
    on_roll_backward: OnRollBackward,
    *,
    stop_event: asyncio.Event | None = None,
    pipeline_depth: int = 200,
    peer_trustable: bool = False,
    idle_timeout: float | None = DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT,
    rnd: random.Random | None = None,
) -> None:
    """Run the chain-sync protocol loop.

    Legacy, for m7.7.12 to replace: the peer manager's chain-sync path
    (``node/peer_manager.py``) still runs this loop, with points computed
    once at startup and a fixed ``250 * peers`` pipeline depth. The Haskell
    client, :func:`vibe.cardano.network.chainsync_client.chain_sync_client`,
    takes the points from the current chain at every connect, keeps a
    candidate fragment and pipelines with the 200/300 low/high marks.

    This is the main entry point for syncing the chain. It:
    1. Creates a ProtocolRunner with ChainSyncProtocol and codec.
    2. Finds the intersection from known_points.
    3. Loops: request_next, dispatch to callbacks.
    4. Handles AwaitReply (waits for server to produce new block).
    5. Stops when stop_event is set or the channel closes.

    Parameters
    ----------
    channel : MiniProtocolChannel
        The mux channel for chain-sync.
    known_points : list[PointOrOrigin]
        Points to find intersection from (highest slot first).
        If empty, Origin will be used.
    on_roll_forward : OnRollForward
        Async callback invoked on each roll-forward with (header, tip).
    on_roll_backward : OnRollBackward
        Async callback invoked on each roll-backward with (point, tip).
    stop_event : asyncio.Event | None
        If provided, the loop exits when this event is set.
    peer_trustable : bool
        ``IsTrustable`` for a peer the topology marks trustable: no
        ``StNext StMustReply`` timeout (``timeLimitsChainSync``).
    idle_timeout : float | None
        ``ChainSyncIdleTimeout`` in seconds (``None``: no idle timeout).
    rnd : random.Random | None
        Generator for the ``StMustReply`` timeout draw (Haskell's
        ``chainSyncRng``).

    The runner enforces Haskell's per-state limits: ``byteLimitsChainSync``
    and ``timeLimitsChainSync idleTimeout peerTrustable``, as consensus runs
    the client with ``runPipelinedPeerWithLimitsRnd`` (ouroboros-consensus
    ``Network/NodeToNode.hs:835-841``). A broken limit raises
    ``ExceededSizeLimit`` or ``ExceededTimeLimit``, which tears the
    connection down.

    Raises:
    ------
    ProtocolError
        If intersection is not found (no common point with the server).
    """
    protocol = ChainSyncProtocol()
    codec = ChainSyncCodec()
    runner = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=protocol,
        codec=codec,
        channel=channel,
        size_limits=byte_limits_chain_sync(),
        time_limits=time_limits_chain_sync(idle_timeout, peer_trustable),
        rnd=rnd,
    )
    client = ChainSyncClient(runner)

    # Step 1: Find intersection
    if not known_points:
        known_points = [ORIGIN]

    intersection, tip = await client.find_intersection(known_points)
    if intersection is None:
        raise ProtocolError(
            "No intersection found with the server. The consumer's "
            "known points do not overlap with the producer's chain."
        )

    logger.info(
        "Chain-sync intersection at %s (server tip: block #%d)",
        intersection,
        tip.block_number,
        extra={
            "event": "chainsync.intersect",
            "point": str(intersection),
            "tip_block": tip.block_number,
        },
    )
    # Haskell-matching intersection event for log correlation
    logger.info(
        "ChainSync.Client.FoundIntersection: point=%s tip_block=%d",
        intersection,
        tip.block_number,
    )

    # Step 2: Pipelined sync loop.
    # A sender keeps up to ``pipeline_depth`` MsgRequestNext in flight with
    # ``send_pipelined``; the receiver collects the replies in order. The
    # runner reads each reply under its state's limits (StNext StCanAwait,
    # then StNext StMustReply after MsgAwaitReply), as Haskell's pipelined
    # driver does.
    #
    # Haskell ref: chainSyncClient pipelines MsgRequestNext
    # (SendMsgRequestNextPipelined / CollectResponse). Its pipelining
    # decision (low/high marks) is in chainsync_client.py (m7.7.8); this
    # legacy loop keeps a fixed depth until m7.7.12 retires it.
    pipeline_space = asyncio.Event()
    pipeline_space.set()
    sent = asyncio.Event()

    async def _pipeline_sender() -> None:
        """Send MsgRequestNext up to the pipeline depth."""
        try:
            while True:
                if stop_event is not None and stop_event.is_set():
                    return
                if runner.outstanding < pipeline_depth:
                    await runner.send_pipelined(CsMsgRequestNext())
                    sent.set()
                else:
                    pipeline_space.clear()
                    await pipeline_space.wait()  # Wake when the receiver collects
        finally:
            sent.set()  # let an idle receiver see the stop

    async def _pipeline_receiver() -> None:
        """Collect and dispatch replies."""
        while True:
            if stop_event is not None and stop_event.is_set():
                return
            while not runner.outstanding:
                if sender_task.done():
                    return
                sent.clear()
                await sent.wait()
            response = await runner.collect()
            if isinstance(response, CsMsgAwaitReply):
                # The server is at its tip. MsgAwaitReply does not complete the
                # request: its MsgRollForward/MsgRollBackward follows.
                continue
            pipeline_space.set()
            if isinstance(response, CsMsgRollForward):
                await on_roll_forward(response.header, response.tip)
            elif isinstance(response, CsMsgRollBackward):
                await on_roll_backward(response.point, response.tip)

    sender_task = asyncio.create_task(_pipeline_sender())
    try:
        await _pipeline_receiver()
    finally:
        sender_task.cancel()
        try:
            await sender_task
        except asyncio.CancelledError:
            pass
        await runner.aclose()


# ---------------------------------------------------------------------------
# Chain provider interface (for the server)
# ---------------------------------------------------------------------------


class ChainProvider:
    """Interface for providing chain data to the chain-sync server.

    The server calls these methods to answer client requests. Implementations
    can wrap ChainDB, an in-memory chain, or any other block source.

    Haskell reference:
        Ouroboros.Consensus.MiniProtocol.ChainSync.Server (chainSyncServerForFollower)
        The Haskell server uses a "follower" that tracks each client's read pointer.
    """

    async def get_tip(self) -> Tip:
        """Return the current chain tip."""
        raise NotImplementedError

    async def find_intersect(
        self, points: list[PointOrOrigin]
    ) -> tuple[PointOrOrigin | None, Tip]:
        """Find the best intersection point from the client's known points.

        Returns (intersection_point, tip) where intersection_point is None
        if no common point exists.
        """
        raise NotImplementedError

    async def next_block(
        self, client_point: PointOrOrigin
    ) -> tuple[str, bytes | None, PointOrOrigin | None, Tip]:
        """Get the next update after the client's current position.

        Returns a tuple of (action, header, point, tip) where action is:
        - "roll_forward": header and tip are set, point is the new position
        - "roll_backward": point and tip are set (rollback target)
        - "await": client is at tip, no new data

        The server should block when "await" would be returned, until a
        new block arrives or stop is requested.
        """
        raise NotImplementedError


# ---------------------------------------------------------------------------
# N2N chain-sync server
# ---------------------------------------------------------------------------


async def _send_update(
    runner: ProtocolRunner,
    action: str,
    header: Any,
    point: PointOrOrigin | None,
    tip: Tip,
) -> None:
    """Send one update in ``StNext``: Haskell's ``sendNext``, total over
    ``AddBlock``/``RollBack`` (ouroboros-consensus 88ae3dbc,
    ``Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:144-155``).

    Anything else, a roll-forward without a header included, is a
    ``ProtocolError``: the server never skips a reply (NET-M1).
    """
    if action == "roll_forward" and header:
        t_send_start = time.monotonic()
        await runner.send_message(CsMsgRollForward(header=header, tip=tip))
        send_ms = (time.monotonic() - t_send_start) * 1000
        if send_ms > 1.0:
            logger.info("ChainSync.Server.Timing: send_header=%.1fms", send_ms)
    elif action == "roll_backward" and point is not None:
        logger.info("ChainSync.Server.RollBack: to_slot=%s", getattr(point, "slot", "?"))
        await runner.send_message(CsMsgRollBackward(point=point, tip=tip))
    else:
        raise ProtocolError(
            f"chain-sync server: no update to send in StNext ({action!r}, "
            f"header={'present' if header else 'missing'}, point={point!r})"
        )


async def run_chain_sync_server(
    channel: object,
    follower: Any = None,
    chain_provider: Any = None,
    *,
    stop_event: asyncio.Event | None = None,
    idle_timeout: float | None = DEFAULT_CHAIN_SYNC_IDLE_TIMEOUT,
    rnd: random.Random | None = None,
) -> bytes | None:
    """Run the server side of the N2N chain-sync protocol.

    Responds to client MsgFindIntersect and MsgRequestNext messages by
    querying either a ChainFollower (preferred) or a ChainProvider (legacy).

    Haskell reference:
        Ouroboros/Network/Protocol/ChainSync/Server.hs (chainSyncServerPeer);
        ``chainSyncServerForFollower`` (ouroboros-consensus 88ae3dbc,
        Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:99-166).

    M7.7.7d interim (NET-M1); deleted at M7.7.12, when the live node moves
    to ``run_chain_sync_headers_server``. Every ``MsgRequestNext`` gets
    exactly one ``MsgRollForward`` or ``MsgRollBackward``, at once or after
    exactly one ``MsgAwaitReply``, and a roll-forward carries the stored
    header (the follower reads it from the databases when its fragment entry
    has none). Exceptions, cancellation included, propagate: the mux then
    ends the connection, as when a Haskell server thread dies, instead of
    the bundle restarting the server in ``StIdle`` while the client waits in
    ``StMustReply``.

    Parameters
    ----------
    channel : MiniProtocolChannel
        The mux channel for chain-sync (responder direction).
    follower : ChainFollower | None
        Per-connection chain follower (new path). Takes precedence over
        chain_provider when provided.
    chain_provider : ChainProvider | None
        Legacy source of chain data. Used when follower is None.
    stop_event : asyncio.Event | None
        If provided, the server exits when this event is set.
    idle_timeout : float | None
        ``ChainSyncIdleTimeout`` in seconds (``None``: none): how long the
        server waits in ``StIdle`` for the client's next message.
    rnd : random.Random | None
        Generator for ``timeLimitsChainSync`` (Haskell's ``chainSyncRng'``).

    The runner enforces ``byteLimitsChainSync`` and
    ``timeLimitsChainSync idleTimeout IsNotTrustable``, as consensus runs the
    server with ``runPeerWithLimitsRnd`` (ouroboros-consensus
    ``Network/NodeToNode.hs:875-880``).

    Returns the driver's trailing bytes (``runPeerWithLimits``'s ``Maybe bytes``,
    :attr:`~vibe.core.protocols.runner.ProtocolRunner.trailing`), which the
    mux pushes back to the channel's ingress queue when the run ends.
    """
    protocol = ChainSyncProtocol()
    codec = ChainSyncCodec()
    runner = ProtocolRunner(
        role=PeerRole.Responder,
        protocol=protocol,
        codec=codec,
        channel=channel,
        size_limits=byte_limits_chain_sync(),
        time_limits=time_limits_chain_sync(idle_timeout, peer_trustable=False),
        rnd=rnd,
    )

    client_point: PointOrOrigin = ORIGIN

    logger.debug("Chain-sync server started (follower=%s)", follower.id if follower else "none")

    while True:
        if stop_event is not None and stop_event.is_set():
            return runner.trailing

        # In StIdle, the client has agency — wait for their message.
        msg = await runner.recv_message()

        if isinstance(msg, CsMsgFindIntersect):
            # Client wants to find intersection.
            if follower is not None:
                intersect, tip = await follower.find_intersect(msg.points)
            else:
                intersect, tip = await chain_provider.find_intersect(msg.points)
            if intersect is not None:
                client_point = intersect
                await runner.send_message(CsMsgIntersectFound(point=intersect, tip=tip))
            else:
                await runner.send_message(CsMsgIntersectNotFound(tip=tip))

        elif isinstance(msg, CsMsgRequestNext):
            # handleRequestNext (Server.hs:126-155): an update now, or
            # MsgAwaitReply and then exactly one update.
            if follower is not None:
                action, header, point, tip = await follower.instruction()
            else:
                action, header, point, tip = await chain_provider.next_block(client_point)

            if action == "await":
                # At tip — send MsgAwaitReply IMMEDIATELY to transition
                # Haskell's client from StCanAwait (10s timeout) to
                # StMustReply (601-911s timeout for non-trustable,
                # infinite for trustable peers).
                #
                # Haskell ref: chainSyncServerPeer in Server.hs
                #   Right waiting -> Yield MsgAwaitReply $ Effect (waiting >>= ...)
                await runner.send_message(CsMsgAwaitReply())

                # Now in StMustReply — block until data arrives
                # (followerInstructionBlocking, Server.hs:134-142).
                if follower is not None:
                    action, header, point, tip = await follower.instruction_blocking()
                else:
                    # Legacy path: poll chain_provider
                    while True:
                        if stop_event is not None and stop_event.is_set():
                            return runner.trailing
                        action, header, point, tip = await chain_provider.next_block(client_point)
                        if action != "await":
                            break
                        await asyncio.sleep(0.001)

            if follower is None:
                client_point = point  # type: ignore[assignment]
            await _send_update(runner, action, header, point, tip)

        elif isinstance(msg, CsMsgDone):
            logger.debug("Chain-sync server: client sent Done")
            return runner.trailing

        else:
            logger.warning(
                "Chain-sync server: unexpected message %s",
                type(msg).__name__,
            )
