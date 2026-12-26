"""Keep-Alive mini-protocol (N2N mini-protocol 8): type, codec and limits.

One module for what Haskell splits over ``Type.hs`` and ``Codec.hs``; the
client and server runners are in :mod:`vibe.cardano.network.keepalive_protocol`.

Haskell counterparts (ouroboros-network at the pin, ``vendor/ouroboros-network``):

* ``Ouroboros.Network.Protocol.KeepAlive.Type``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Type.hs):
  the states ``StClient``/``StServer``/``StDone``, the messages, ``Cookie``
  (a ``Word16``, :39) and ``KeepAliveCookieMissmatch`` (:42-45).
* ``Ouroboros.Network.Protocol.KeepAlive.Codec``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Codec.hs):
  ``codecKeepAlive_v2`` (:37-84), ``byteLimitsKeepAlive`` (:87-95) and
  ``timeLimitsKeepAlive`` (:108-116).

Wire format (``keep-alive.cddl``, cardano-diffusion/protocols/cddl/specs)::

    MsgKeepAlive          [0, word16]
    MsgKeepAliveResponse  [1, word16]
    MsgDone               [2]

Tokens are written and read with cborg's semantics (``vibe.cardano.binary``'s
``Encoder`` and ``CborReader``): shortest heads on encode; on decode a definite
outer list whose length is part of the match, a ``decodeWord`` key and a
``decodeWord16`` cookie, so a bignum or an out-of-range cookie fails as it does
in Haskell.
"""

from __future__ import annotations

import enum
from collections.abc import Generator
from typing import Union

from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.network.mux.api import LONG_WAIT, SMALL_BYTE_LIMIT
from vibe.core.protocols.agency import Agency, Message, Protocol, ProtocolError
from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import decode_list_len, decode_word, decode_word16, fail
from vibe.core.protocols.codec import CodecError

__all__ = [
    "COOKIE_MAX",
    "COOKIE_MIN",
    "KEEP_ALIVE_BYTE_LIMITS",
    "KEEP_ALIVE_PROTOCOL_ID",
    "KEEP_ALIVE_TIME_LIMITS",
    "ClientMessage",
    "KaMsgDone",
    "KaMsgKeepAlive",
    "KaMsgKeepAliveResponse",
    "KeepAliveByteLimits",
    "KeepAliveCodec",
    "KeepAliveCookieMismatch",
    "KeepAliveMessage",
    "KeepAliveProtocol",
    "KeepAliveState",
    "KeepAliveTimeLimits",
    "MsgDone",
    "MsgKeepAlive",
    "MsgKeepAliveResponse",
    "ServerMessage",
    "decode_client_message",
    "decode_message",
    "decode_server_message",
    "encode_done",
    "encode_keep_alive",
    "encode_keep_alive_response",
    "encode_message",
    "keep_alive_prefix_check",
]

KEEP_ALIVE_PROTOCOL_ID: int = 8
"""Keep-alive is mini-protocol 8 on the N2N mux."""

_MSG_KEEP_ALIVE: int = 0
_MSG_KEEP_ALIVE_RESPONSE: int = 1
_MSG_DONE: int = 2

#: ``newtype Cookie = Cookie { unCookie :: Word16 }`` (Type.hs:39).
COOKIE_MIN: int = 0
COOKIE_MAX: int = 0xFFFF

#: The network codecs are unversioned; the ledger-binary ``Encoder`` wants a
#: version, which plain tokens never read.
_PLAIN = Version(0)


# ---------------------------------------------------------------------------
# Type.hs
# ---------------------------------------------------------------------------


class KeepAliveState(enum.Enum):
    """``data KeepAlive where StClient | StServer | StDone`` (Type.hs:50-62)."""

    StClient = "client"
    """The client has agency: it sends ``MsgKeepAlive`` or ``MsgDone``."""

    StServer = "server"
    """The server has agency: it answers ``MsgKeepAliveResponse``."""

    StDone = "done"
    """Terminal state; nobody has agency."""


class KeepAliveCookieMismatch(ProtocolError):
    """``KeepAliveCookieMissmatch Cookie Cookie`` (Type.hs:42-45): the echo differs.

    Thrown by ``keepAliveClientPeer`` (Client.hs:49-53).
    """

    def __init__(self, sent: int, received: int) -> None:
        super().__init__(f"keep-alive cookie mismatch: sent {sent}, got {received}")
        self.sent = sent
        self.received = received


def _check_cookie(cookie: int) -> int:
    if isinstance(cookie, bool) or not isinstance(cookie, int):
        raise ValueError(f"cookie must be a word16, got {cookie!r}")
    if not COOKIE_MIN <= cookie <= COOKIE_MAX:
        raise ValueError(f"cookie must be a word16 (0..65535), got {cookie}")
    return cookie


class MsgKeepAlive(Message[KeepAliveState]):
    """``MsgKeepAlive :: Cookie -> Message KeepAlive StClient StServer``."""

    __slots__ = ("cookie",)
    msg_id = _MSG_KEEP_ALIVE

    def __init__(self, cookie: int) -> None:
        super().__init__(KeepAliveState.StClient, KeepAliveState.StServer)
        self.cookie = _check_cookie(cookie)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and other.cookie == self.cookie  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((self.msg_id, self.cookie))

    def __repr__(self) -> str:
        return f"MsgKeepAlive(cookie={self.cookie})"


class MsgKeepAliveResponse(Message[KeepAliveState]):
    """``MsgKeepAliveResponse :: Cookie -> Message KeepAlive StServer StClient``."""

    __slots__ = ("cookie",)
    msg_id = _MSG_KEEP_ALIVE_RESPONSE

    def __init__(self, cookie: int) -> None:
        super().__init__(KeepAliveState.StServer, KeepAliveState.StClient)
        self.cookie = _check_cookie(cookie)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and other.cookie == self.cookie  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((self.msg_id, self.cookie))

    def __repr__(self) -> str:
        return f"MsgKeepAliveResponse(cookie={self.cookie})"


class MsgDone(Message[KeepAliveState]):
    """``MsgDone :: Message KeepAlive StClient StDone``."""

    __slots__ = ()
    msg_id = _MSG_DONE

    def __init__(self) -> None:
        super().__init__(KeepAliveState.StClient, KeepAliveState.StDone)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self)

    def __hash__(self) -> int:
        return hash(self.msg_id)

    def __repr__(self) -> str:
        return "MsgDone()"


# The typed-message names the runners, the node and older tests use. There is
# one set of message classes; these are the same objects.
KaMsgKeepAlive = MsgKeepAlive
KaMsgKeepAliveResponse = MsgKeepAliveResponse
KaMsgDone = MsgDone

#: Messages the client sends.
ClientMessage = Union[MsgKeepAlive, MsgDone]
#: Messages the server sends.
ServerMessage = MsgKeepAliveResponse
#: All keep-alive messages.
KeepAliveMessage = Union[MsgKeepAlive, MsgKeepAliveResponse, MsgDone]


class KeepAliveProtocol(Protocol[KeepAliveState]):
    """``instance Protocol KeepAlive`` (Type.hs:80-108): messages and the agency of each state."""

    _AGENCY = {
        KeepAliveState.StClient: Agency.Client,
        KeepAliveState.StServer: Agency.Server,
        KeepAliveState.StDone: Agency.Nobody,
    }
    _VALID: dict[KeepAliveState, frozenset[type[Message[KeepAliveState]]]] = {
        KeepAliveState.StClient: frozenset({MsgKeepAlive, MsgDone}),
        KeepAliveState.StServer: frozenset({MsgKeepAliveResponse}),
        KeepAliveState.StDone: frozenset(),
    }

    def initial_state(self) -> KeepAliveState:
        return KeepAliveState.StClient

    def agency(self, state: KeepAliveState) -> Agency:
        try:
            return self._AGENCY[state]
        except KeyError:
            raise ProtocolError(f"Unknown keep-alive state: {state!r}") from None

    def valid_messages(self, state: KeepAliveState) -> frozenset[type[Message[KeepAliveState]]]:
        try:
            return self._VALID[state]
        except KeyError:
            raise ProtocolError(f"Unknown keep-alive state: {state!r}") from None


# ---------------------------------------------------------------------------
# Codec.hs: codecKeepAlive_v2
# ---------------------------------------------------------------------------


def encode_message(msg: KeepAliveMessage) -> bytes:
    """``encodeMsg`` of ``codecKeepAlive_v2`` (Codec.hs:43-56)."""
    e = Encoder(_PLAIN)
    if isinstance(msg, MsgKeepAlive):
        e.encode_list_len(2)
        e.encode_word(_MSG_KEEP_ALIVE)
        e.encode_word16(msg.cookie)
    elif isinstance(msg, MsgKeepAliveResponse):
        e.encode_list_len(2)
        e.encode_word(_MSG_KEEP_ALIVE_RESPONSE)
        e.encode_word16(msg.cookie)
    elif isinstance(msg, MsgDone):
        e.encode_list_len(1)
        e.encode_word(_MSG_DONE)
    else:
        raise ValueError(f"not a keep-alive message: {msg!r}")
    return e.result()


def encode_keep_alive(cookie: int) -> bytes:
    """``[0, cookie]`` (Codec.hs:46-49). Raises ``ValueError`` outside word16."""
    return encode_message(MsgKeepAlive(cookie))


def encode_keep_alive_response(cookie: int) -> bytes:
    """``[1, cookie]`` (Codec.hs:50-53). Raises ``ValueError`` outside word16."""
    return encode_message(MsgKeepAliveResponse(cookie))


def encode_done() -> bytes:
    """``[2]`` (Codec.hs:54-56)."""
    return encode_message(MsgDone())


#: The state of the agent that sends each key, for a decode given no state.
_SENDER_STATE = {
    _MSG_KEEP_ALIVE: KeepAliveState.StClient,
    _MSG_KEEP_ALIVE_RESPONSE: KeepAliveState.StServer,
    _MSG_DONE: KeepAliveState.StClient,
}


def _decode_msg(d: CborReader, state: KeepAliveState | None) -> KeepAliveMessage:
    """``decodeMsg stok`` of ``codecKeepAlive_v2`` (Codec.hs:58-77), every case."""
    length = d.decode_list_len()
    key = d.decode_word()
    st = _SENDER_STATE.get(key, KeepAliveState.StClient) if state is None else state
    if st is KeepAliveState.StDone:
        # (SingDone, _, _) -> notActiveState stok
        d.fail("codecKeepAlive: StDone is not an active state")
    if (st, length, key) == (KeepAliveState.StClient, 2, _MSG_KEEP_ALIVE):
        return MsgKeepAlive(d.decode_word16())
    if (st, length, key) == (KeepAliveState.StServer, 2, _MSG_KEEP_ALIVE_RESPONSE):
        return MsgKeepAliveResponse(d.decode_word16())
    if (st, length, key) == (KeepAliveState.StClient, 1, _MSG_DONE):
        return MsgDone()
    # (_, _, _) -> fail (formatToString fmterr (activeAgency) stok key len)
    d.fail(f"codecKeepAlive ({st.name}) unexpected key ({key}, {length})")


def decode_message(cbor_bytes: bytes, state: KeepAliveState | None = None) -> KeepAliveMessage:
    """Decode one keep-alive message, as ``codecKeepAlive_v2`` does.

    ``state`` is the state the message is received in (Haskell's ``stok``);
    ``None`` reads it in the state of the agent that sends its key, so any
    message valid in some state decodes. The input must be exactly one
    message: leftover bytes raise. The driver hands the codec one CBOR item
    at a time, which for keep-alive is exactly what Haskell's decoder reads,
    since it checks the declared length.

    Raises:
        ValueError: on every failure Haskell's decoder reports, and on leftover input.
    """
    d = CborReader(cbor_bytes)
    try:
        msg = _decode_msg(d, state)
    except DecoderError as exc:
        raise ValueError(f"keep-alive: {exc}") from exc
    if not d.at_end():
        raise ValueError(f"keep-alive: {d.peek_available()} bytes left after the message")
    return msg


def decode_server_message(cbor_bytes: bytes) -> ServerMessage:
    """Decode a message received in ``StServer`` (``MsgKeepAliveResponse``)."""
    return decode_message(cbor_bytes, KeepAliveState.StServer)  # type: ignore[return-value]


def decode_client_message(cbor_bytes: bytes) -> ClientMessage:
    """Decode a message received in ``StClient`` (``MsgKeepAlive`` or ``MsgDone``)."""
    return decode_message(cbor_bytes, KeepAliveState.StClient)  # type: ignore[return-value]


def _keep_alive_decode(state: KeepAliveState) -> Generator[None, CborHead]:
    """``decodeMsg stok`` of ``codecKeepAlive_v2`` as a prefix check.

    Haskell: ouroboros-network f4bf3dd0,
    ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Codec.hs:58-77``:
    ``len <- decodeListLen``, ``key <- decodeWord``, then ``case (stok, len,
    key)``. ``(SingClient, 2, 0)`` and ``(SingServer, 2, 1)`` read the cookie
    with ``decodeWord16``; ``(SingClient, 1, 2)`` is ``MsgDone``; every other
    combination ``fail``s. Since the length is part of the match, the decoder
    always ends where its item ends, so keep-alive is framed by item.
    """
    length = decode_list_len((yield))
    key = decode_word((yield))
    if (state, length, key) == (KeepAliveState.StClient, 2, _MSG_KEEP_ALIVE):
        decode_word16((yield))
        return
    if (state, length, key) == (KeepAliveState.StServer, 2, _MSG_KEEP_ALIVE_RESPONSE):
        decode_word16((yield))
        return
    if (state, length, key) == (KeepAliveState.StClient, 1, _MSG_DONE):
        return
    fail(f"codecKeepAlive ({state.name}) unexpected key ({key}, {length})")


def keep_alive_prefix_check(token: object) -> Generator[None, CborHead] | None:
    """The prefix check for a keep-alive message awaited in ``token`` (the state).

    ``None`` for ``StDone``, which is never awaited (``notActiveState``,
    Codec.hs:74), and for anything that is not a keep-alive state.
    """
    if not isinstance(token, KeepAliveState) or token is KeepAliveState.StDone:
        return None
    return _keep_alive_decode(token)


class KeepAliveCodec:
    """``codecKeepAlive_v2`` for :class:`vibe.core.protocols.runner.ProtocolRunner`.

    The runner's ``decode`` is given no state, so this decodes in the
    sender's state and the runner checks the agency (``valid_messages``): a
    message in the wrong state fails either way, as in Haskell.
    :meth:`prefix_check` is the state's ``decodeMsg`` head by head, so the
    driver fails a wrong token as soon as it arrives.
    """

    @staticmethod
    def prefix_check(token: object) -> Generator[None, CborHead] | None:
        """:func:`keep_alive_prefix_check`."""
        return keep_alive_prefix_check(token)

    def encode(self, message: Message[KeepAliveState]) -> bytes:
        try:
            return encode_message(message)  # type: ignore[arg-type]
        except ValueError as exc:
            raise CodecError(str(exc)) from exc

    def decode(self, data: bytes) -> Message[KeepAliveState]:
        try:
            return decode_message(data)
        except ValueError as exc:
            raise CodecError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Codec.hs: byteLimitsKeepAlive, timeLimitsKeepAlive
# ---------------------------------------------------------------------------


def _require_active(state: KeepAliveState) -> None:
    """``notActiveState``: no limit is asked for in ``StDone``."""
    if state is KeepAliveState.StDone:
        raise ProtocolError("keep-alive: StDone is not an active state")


class KeepAliveByteLimits:
    """``byteLimitsKeepAlive`` (Codec.hs:87-95): ``smallByteLimit`` in both active states.

    Satisfies ``vibe.cardano.network.mux.api.ProtocolSizeLimits``; the
    runners pass it to the driver, which enforces it.
    """

    def size_limit_for_state(self, state: KeepAliveState) -> int:
        _require_active(state)
        return SMALL_BYTE_LIMIT

    def data_size(self, data: bytes) -> int:
        return len(data)


class KeepAliveTimeLimits:
    """``timeLimitsKeepAlive`` (Codec.hs:98-116), in seconds.

    ``StClient``: ``Just 97`` (the server waits this long for the next ping).
    ``StServer``: ``Just 60`` (the client waits this long for the pong;
    Haskell's comment says it should become 10 s, issue #2505). Satisfies
    ``vibe.cardano.network.mux.api.ProtocolTimeLimits``.
    """

    CLIENT: float = 97.0
    SERVER: float = 60.0

    def time_limit_for_state(self, state: KeepAliveState) -> float | None:
        _require_active(state)
        return self.CLIENT if state is KeepAliveState.StClient else self.SERVER


assert KeepAliveTimeLimits.SERVER == LONG_WAIT

KEEP_ALIVE_BYTE_LIMITS = KeepAliveByteLimits()
KEEP_ALIVE_TIME_LIMITS = KeepAliveTimeLimits()
