"""Chain-Sync miniprotocol — typed protocol FSM, limits and codec.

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
StNext(MustReply). We model this with a single StNext enum value; the
driver keys the per-state limits by :class:`ChainSyncStateToken`, which
keeps the two apart (``ChainSyncProtocol.state_token``).

The peers are elsewhere: the client is consensus's ``chainSyncClient``
(:mod:`vibe.cardano.network.chainsync_client`) and the node-to-node server
``chainSyncServerForFollower`` (:mod:`vibe.cardano.network.chainsync_server`).
The M7.7.12c cutover deleted this module's legacy client, sync loop and
server.

Haskell reference:
    Ouroboros/Network/Protocol/ChainSync/Type.hs (ChainSync protocol type)
    Ouroboros/Network/Protocol/ChainSync/Codec.hs  (codecChainSync)

Spec reference:
    Ouroboros network spec, Section 3.2 "Chain Sync Mini-Protocol"
"""

from __future__ import annotations

import enum
import logging
import random
from collections.abc import Callable, Generator
from typing import Any

from vibe.cardano.network.block_prefix import decode_point, decode_tip
from vibe.cardano.network.chainsync import (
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
    The TokCanAwait/TokMustReply distinction is the
    :class:`ChainSyncStateToken` the driver holds: it only affects which
    server responses are valid and the time limit, not the agency.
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
    self-transition; the state token becomes ``StNextMustReply``.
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
