"""Peer-Sharing mini-protocol (N2N mini-protocol 10): type, codec and limits.

One module for what Haskell splits over ``Type.hs``, ``Codec.hs`` and the
address codec; the client and server runners are in
:mod:`vibe.cardano.network.peersharing_protocol`.

Haskell counterparts (ouroboros-network at the pin, ``vendor/ouroboros-network``):

* ``Ouroboros.Network.Protocol.PeerSharing.Type``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Type.hs):
  ``PeerSharingAmount`` (a ``Word8``, :29-31), the states
  ``StIdle``/``StBusy``/``StDone`` and the messages.
* ``Ouroboros.Network.Protocol.PeerSharing.Codec``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs):
  ``codecPeerSharing`` (:32-93) with ``encodeListWith``/``decodeListWith``
  (:79-93), ``byteLimitsPeerSharing`` (:123-142) and ``timeLimitsPeerSharing``
  (:145-164).
* ``Ouroboros.Network.PeerSelection.PeerSharing.Codec``
  (ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/PeerSharing/Codec.hs:15-65):
  ``encodeRemoteAddress``/``decodeRemoteAddress``, the codec the node plugs in
  (cardano-diffusion's ``peerSharingCodec``).

Wire format (``peer-sharing-v14.cddl``, cardano-diffusion/protocols/cddl/specs)::

    MsgShareRequest  [0, word8]
    MsgSharePeers    [1, peerAddresses]      ; indefinite list unless empty
    MsgDone          [2]
    peerAddress      [0, word32, word16]                         ; IPv4
                   / [1, word32, word32, word32, word32, word16] ; IPv6

The IPv4 ``word32`` is the ``HostAddress`` as the ``network`` package holds
it: the address bytes in network order read as a host-order ``Word32``. The
Haskell node runs on little-endian hosts, so 127.0.0.1 goes on the wire as
``0x0100007f``; vibe writes and reads that byte order on any host (see the
peer-sharing gap entry in docs/specs/gaps/networking.md). The IPv6 words are
the ``HostAddress6`` tuple: each group of four address bytes big-endian.
"""

from __future__ import annotations

import enum
import ipaddress
from collections.abc import Generator, Iterable
from dataclasses import dataclass
from typing import Protocol as TypingProtocol
from typing import Union

from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.network.mux.api import LONG_WAIT, WAIT_FOREVER
from vibe.core.protocols.agency import Agency, Message, Protocol, ProtocolError
from vibe.core.protocols.cbor_framing import CborHead
from vibe.core.protocols.cbor_prefix import (
    decode_list_len,
    decode_list_len_or_indef,
    decode_sequence_len_indef,
    decode_sequence_len_n,
    decode_word,
    decode_word8,
    decode_word16,
    decode_word32,
    fail,
)
from vibe.core.protocols.codec import CodecError

__all__ = [
    "AMOUNT_MAX",
    "AMOUNT_MIN",
    "PEER_SHARING_BYTE_LIMITS",
    "PEER_SHARING_PROTOCOL_ID",
    "PEER_SHARING_TIME_LIMITS",
    "ClientMessage",
    "MsgDone",
    "MsgSharePeers",
    "MsgShareRequest",
    "PeerAddress",
    "PeerSharingByteLimits",
    "PeerSharingCodec",
    "PeerSharingMessage",
    "PeerSharingProtocol",
    "PeerSharingState",
    "PeerSharingTimeLimits",
    "PsMsgDone",
    "PsMsgSharePeers",
    "PsMsgShareRequest",
    "ServerMessage",
    "decode_client_message",
    "decode_message",
    "decode_peer_address",
    "decode_server_message",
    "encode_done",
    "encode_message",
    "encode_peer_address",
    "encode_share_peers",
    "encode_share_request",
    "is_ip_literal",
    "peer_sharing_prefix_check",
]

PEER_SHARING_PROTOCOL_ID: int = 10
"""Peer sharing is mini-protocol 10 on the N2N mux."""

_MSG_SHARE_REQUEST: int = 0
_MSG_SHARE_PEERS: int = 1
_MSG_DONE: int = 2

#: ``PeerSharingAmount`` wraps a ``Word8`` (Type.hs:29-31).
AMOUNT_MIN: int = 0
AMOUNT_MAX: int = 0xFF

_ADDR_IPV4: int = 0
_ADDR_IPV6: int = 1

#: The network codecs are unversioned; the ledger-binary ``Encoder`` wants a
#: version, which plain tokens never read.
_PLAIN = Version(0)


# ---------------------------------------------------------------------------
# Addresses (PeerSelection/PeerSharing/Codec.hs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class PeerAddress:
    """A peer's socket address: Haskell's ``SockAddrInet``/``SockAddrInet6``.

    ``ip`` is an IP literal. ``is_ipv6`` mirrors the constructor; the encoder
    takes the family from the literal itself, as a ``SockAddr`` carries it.
    The IPv6 flow info and scope id are not on the wire (the decoder sets them
    to 0, ``decodeRemoteAddress``, ouroboros-network/api/lib/Ouroboros/Network/
    PeerSelection/PeerSharing/Codec.hs:49-62), so they are not kept.

    It is also the address the node's known-peer set is keyed by (``ntnAddr``
    is ``SockAddr``), so it is hashable and ordered; build one from a socket
    address with :meth:`from_socket`, which spells the IP one way.
    """

    ip: str
    port: int
    is_ipv6: bool = False

    @classmethod
    def from_socket(cls, ip: str, port: int) -> PeerAddress:
        """The address of ``(ip, port)``, the IP in its canonical spelling.

        Raises ``ValueError`` when ``ip`` is not an IP literal.
        """
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
        return cls(str(addr), int(port), addr.version == 6)


class _Addressable(TypingProtocol):
    ip: str
    port: int


def is_ip_literal(ip: str) -> bool:
    """Whether ``ip`` is an IPv4 or IPv6 literal (something a ``SockAddr`` can hold)."""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return False
    return True


def _write_peer_address(e: Encoder, addr: _Addressable) -> None:
    """``encodeRemoteAddress`` (Codec.hs:29-42).

    Raises ``ValueError`` for anything that is not a ``SockAddrInet``/``SockAddrInet6``:
    a hostname or shorthand form (``127.1``), or a port outside ``Word16``.
    """
    ip = ipaddress.ip_address(addr.ip)  # strict literal; raises ValueError
    port = addr.port
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 0xFFFF:
        raise ValueError(f"port must be a word16 (PortNumber), got {port!r}")
    if isinstance(ip, ipaddress.IPv4Address):
        # SockAddrInet pn w: encodeWord32 w, with w the HostAddress (host order).
        e.encode_list_len(3)
        e.encode_word(_ADDR_IPV4)
        e.encode_word32(int.from_bytes(ip.packed, "little"))
        e.encode_word16(port)
    else:
        # SockAddrInet6 pn _ (w1, w2, w3, w4) _: the four HostAddress6 words.
        packed = ip.packed
        e.encode_list_len(6)
        e.encode_word(_ADDR_IPV6)
        for i in range(0, 16, 4):
            e.encode_word32(int.from_bytes(packed[i : i + 4], "big"))
        e.encode_word16(port)


def _read_peer_address(d: CborReader) -> PeerAddress:
    """``decodeRemoteAddress`` (Codec.hs:49-65): the list length read is ignored."""
    d.decode_list_len()
    tok = d.decode_word()
    if tok == _ADDR_IPV4:
        w = d.decode_word32()
        port = d.decode_word16()
        return PeerAddress(str(ipaddress.IPv4Address(w.to_bytes(4, "little"))), port)
    if tok == _ADDR_IPV6:
        words = [d.decode_word32() for _ in range(4)]
        port = d.decode_word16()
        packed = b"".join(w.to_bytes(4, "big") for w in words)
        return PeerAddress(str(ipaddress.IPv6Address(packed)), port, is_ipv6=True)
    d.fail(f"Serialise.decode.SockAddr unexpected tok {tok}")


def encode_peer_address(addr: _Addressable) -> bytes:
    """The bytes of one ``peerAddress`` (``encodeRemoteAddress``)."""
    e = Encoder(_PLAIN)
    _write_peer_address(e, addr)
    return e.result()


def decode_peer_address(data: bytes) -> PeerAddress:
    """Decode exactly one ``peerAddress`` (``decodeRemoteAddress``).

    Raises:
        ValueError: on a decoder failure or leftover input.
    """
    d = CborReader(data)
    try:
        addr = _read_peer_address(d)
    except DecoderError as exc:
        raise ValueError(f"peer address: {exc}") from exc
    if not d.at_end():
        raise ValueError(f"peer address: {d.peek_available()} bytes left over")
    return addr


# ---------------------------------------------------------------------------
# Type.hs
# ---------------------------------------------------------------------------


class PeerSharingState(enum.Enum):
    """``data PeerSharing peerAddress where StIdle | StBusy | StDone`` (Type.hs)."""

    StIdle = "idle"
    """The client has agency: it sends ``MsgShareRequest`` or ``MsgDone``."""

    StBusy = "busy"
    """The server has agency: it answers ``MsgSharePeers``."""

    StDone = "done"
    """Terminal state; nobody has agency."""


def _check_amount(amount: int) -> int:
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ValueError(f"amount must be a word8, got {amount!r}")
    if not AMOUNT_MIN <= amount <= AMOUNT_MAX:
        raise ValueError(f"amount must be a word8 (0..255), got {amount}")
    return amount


class MsgShareRequest(Message[PeerSharingState]):
    """``MsgShareRequest :: PeerSharingAmount -> Message (PeerSharing peerAddress) StIdle StBusy``."""

    __slots__ = ("amount",)
    msg_id = _MSG_SHARE_REQUEST

    def __init__(self, amount: int) -> None:
        super().__init__(PeerSharingState.StIdle, PeerSharingState.StBusy)
        self.amount = _check_amount(amount)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and other.amount == self.amount  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((self.msg_id, self.amount))

    def __repr__(self) -> str:
        return f"MsgShareRequest(amount={self.amount})"


class MsgSharePeers(Message[PeerSharingState]):
    """``MsgSharePeers :: [peerAddress] -> Message (PeerSharing peerAddress) StBusy StIdle``."""

    __slots__ = ("peers",)
    msg_id = _MSG_SHARE_PEERS

    def __init__(self, peers: Iterable[PeerAddress]) -> None:
        super().__init__(PeerSharingState.StBusy, PeerSharingState.StIdle)
        self.peers: tuple[PeerAddress, ...] = tuple(peers)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and other.peers == self.peers  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((self.msg_id, self.peers))

    def __repr__(self) -> str:
        return f"MsgSharePeers(peers={self.peers!r})"


class MsgDone(Message[PeerSharingState]):
    """``MsgDone :: Message (PeerSharing peerAddress) StIdle StDone``."""

    __slots__ = ()
    msg_id = _MSG_DONE

    def __init__(self) -> None:
        super().__init__(PeerSharingState.StIdle, PeerSharingState.StDone)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self)

    def __hash__(self) -> int:
        return hash(self.msg_id)

    def __repr__(self) -> str:
        return "MsgDone()"


# The typed-message names the runners and older tests use; the same classes.
PsMsgShareRequest = MsgShareRequest
PsMsgSharePeers = MsgSharePeers
PsMsgDone = MsgDone

#: Messages the client sends.
ClientMessage = Union[MsgShareRequest, MsgDone]
#: Messages the server sends.
ServerMessage = MsgSharePeers
#: All peer-sharing messages.
PeerSharingMessage = Union[MsgShareRequest, MsgSharePeers, MsgDone]


class PeerSharingProtocol(Protocol[PeerSharingState]):
    """``instance Protocol (PeerSharing peerAddress)`` (Type.hs): the agency of each state."""

    _AGENCY = {
        PeerSharingState.StIdle: Agency.Client,
        PeerSharingState.StBusy: Agency.Server,
        PeerSharingState.StDone: Agency.Nobody,
    }
    _VALID: dict[PeerSharingState, frozenset[type[Message[PeerSharingState]]]] = {
        PeerSharingState.StIdle: frozenset({MsgShareRequest, MsgDone}),
        PeerSharingState.StBusy: frozenset({MsgSharePeers}),
        PeerSharingState.StDone: frozenset(),
    }

    def initial_state(self) -> PeerSharingState:
        return PeerSharingState.StIdle

    def agency(self, state: PeerSharingState) -> Agency:
        try:
            return self._AGENCY[state]
        except KeyError:
            raise ProtocolError(f"Unknown peer-sharing state: {state!r}") from None

    def valid_messages(
        self, state: PeerSharingState
    ) -> frozenset[type[Message[PeerSharingState]]]:
        try:
            return self._VALID[state]
        except KeyError:
            raise ProtocolError(f"Unknown peer-sharing state: {state!r}") from None


# ---------------------------------------------------------------------------
# Codec.hs: codecPeerSharing (encodeRemoteAddress, decodeRemoteAddress)
# ---------------------------------------------------------------------------


def encode_message(msg: PeerSharingMessage) -> bytes:
    """``encodeMsg`` of ``codecPeerSharing`` (Codec.hs:44-56, 81-84).

    Raises ``ValueError`` when an address is not an IP literal with a word16 port.
    """
    e = Encoder(_PLAIN)
    if isinstance(msg, MsgShareRequest):
        e.encode_list_len(2)
        e.encode_word(_MSG_SHARE_REQUEST)
        e.encode_word8(msg.amount)  # CBOR.encode on Word8 is encodeWord8
    elif isinstance(msg, MsgSharePeers):
        e.encode_list_len(2)
        e.encode_word(_MSG_SHARE_PEERS)
        # encodeListWith: [] is encodeListLen 0; otherwise indefinite, then a break.
        if not msg.peers:
            e.encode_list_len(0)
        else:
            e.encode_list_len_indef()
            for p in msg.peers:
                _write_peer_address(e, p)
            e.encode_break()
    elif isinstance(msg, MsgDone):
        e.encode_list_len(1)
        e.encode_word(_MSG_DONE)
    else:
        raise ValueError(f"not a peer-sharing message: {msg!r}")
    return e.result()


def encode_share_request(amount: int) -> bytes:
    """``[0, amount]`` (Codec.hs:46-49). Raises ``ValueError`` outside word8."""
    return encode_message(MsgShareRequest(amount))


def encode_share_peers(peers: Iterable[_Addressable]) -> bytes:
    """``[1, peerAddresses]`` (Codec.hs:50-53), framed by ``encodeListWith``."""
    return encode_message(MsgSharePeers(peers))  # type: ignore[arg-type]


def encode_done() -> bytes:
    """``[2]`` (Codec.hs:54-56)."""
    return encode_message(MsgDone())


def _read_peer_list(d: CborReader) -> tuple[PeerAddress, ...]:
    """``decodeListWith decodeRemoteAddress`` (Codec.hs:88-93)."""
    n = d.decode_list_len_or_indef()
    if n is None:  # decodeSequenceLenIndef: elements until a break
        out = []
        while not d.decode_break_or():
            out.append(_read_peer_address(d))
        return tuple(out)
    return tuple(_read_peer_address(d) for _ in range(n))  # decodeSequenceLenN


#: The state of the agent that sends each key, for a decode given no state.
_SENDER_STATE = {
    _MSG_SHARE_REQUEST: PeerSharingState.StIdle,
    _MSG_SHARE_PEERS: PeerSharingState.StBusy,
    _MSG_DONE: PeerSharingState.StIdle,
}


def _decode_msg(d: CborReader, state: PeerSharingState | None) -> PeerSharingMessage:
    """``decodeMsg stok`` of ``codecPeerSharing`` (Codec.hs:58-77), every case."""
    d.decode_list_len()  # _ <- CBOR.decodeListLen: the length is not checked
    key = d.decode_word()
    st = _SENDER_STATE.get(key, PeerSharingState.StIdle) if state is None else state
    if st is PeerSharingState.StDone:
        d.fail("codecPeerSharing: StDone is not an active state")  # notActiveState
    if (st, key) == (PeerSharingState.StIdle, _MSG_SHARE_REQUEST):
        return MsgShareRequest(d.decode_word8())
    if (st, key) == (PeerSharingState.StBusy, _MSG_SHARE_PEERS):
        return MsgSharePeers(_read_peer_list(d))
    if (st, key) == (PeerSharingState.StIdle, _MSG_DONE):
        return MsgDone()
    d.fail(f"codecPeerSharing.{st.name}: unexpected key: {key}")


def decode_message(cbor_bytes: bytes, state: PeerSharingState | None = None) -> PeerSharingMessage:
    """Decode one peer-sharing message, as ``codecPeerSharing`` does.

    ``state`` is the state the message is received in (Haskell's ``stok``);
    ``None`` reads it in the state of the agent that sends its key. The
    declared list lengths are ignored, as in Haskell. The input must be
    exactly one message: leftover bytes raise. On the wire the driver frames
    peer sharing by decoder (:attr:`PeerSharingCodec.frames_by_decoder`), so
    it hands this function exactly the bytes Haskell's decoder reads, and
    keeps the rest as the start of the next message.

    Raises:
        ValueError: on every failure Haskell's decoder reports, and on leftover input.
    """
    d = CborReader(cbor_bytes)
    try:
        msg = _decode_msg(d, state)
    except DecoderError as exc:
        raise ValueError(f"peer-sharing: {exc}") from exc
    if not d.at_end():
        raise ValueError(f"peer-sharing: {d.peek_available()} bytes left after the message")
    return msg


def decode_server_message(cbor_bytes: bytes) -> ServerMessage:
    """Decode a message received in ``StBusy`` (``MsgSharePeers``)."""
    return decode_message(cbor_bytes, PeerSharingState.StBusy)  # type: ignore[return-value]


def decode_client_message(cbor_bytes: bytes) -> ClientMessage:
    """Decode a message received in ``StIdle`` (``MsgShareRequest`` or ``MsgDone``)."""
    return decode_message(cbor_bytes, PeerSharingState.StIdle)  # type: ignore[return-value]


#: ``maxBound :: Int`` on the 64-bit hosts the Haskell node runs on.
_MAX_INT: int = (1 << 63) - 1


def _list_len(head: CborHead) -> int:
    """``decodeListLen`` with cborg's ``Int`` bound: a length above 2^63-1 fails.

    cborg reads a list length into an ``Int``, so ``9b`` heads above
    ``maxBound :: Int`` are a ``DeserialiseFailure "expected list len"`` at
    the head (cborg-0.2.10.0 ``Codec.CBOR.Read``, ``tryConsumeListLen``; the
    11.2.4 oracle row ``list-len-too-big`` in
    packages/vibe-cardano/tests/binary/golden/primitive_decoders.oracle.jsonl,
    and ``CborReader.decode_list_len``). ``cbor_prefix.decode_list_len`` takes
    any ``Word64``; the full decode refuses the message anyway, but peer
    sharing is framed by this check, so without the bound a ``9b 80..`` head
    would wait for the rest of a message Haskell has already refused.
    """
    n = decode_list_len(head)
    if n > _MAX_INT:
        fail(f"expected list len, got length {n}")
    return n


def _list_len_or_indef(head: CborHead) -> int | None:
    """``decodeListLenOrIndef`` with the same ``Int`` bound as :func:`_list_len`.

    cborg-0.2.10.0 ``tryConsumeListLenOrIndef``; ``CborReader.decode_list_len_or_indef``.
    """
    n = decode_list_len_or_indef(head)
    if n is not None and n > _MAX_INT:
        fail(f"expected list len or indef, got length {n}")
    return n


def _address_decode(head: CborHead) -> Generator[None, CborHead]:
    """``decodeRemoteAddress`` (PeerSelection/PeerSharing/Codec.hs:49-65) head by head.

    ``_ <- decodeListLen`` (the length is not checked, but cborg's ``Int``
    bound is, :func:`_list_len`), ``tok <- decodeWord``;
    0: ``decodeWord32`` and the port (``decodePortNumber = decodeWord16``,
    :18-19); 1: four ``decodeWord32`` and the port; else ``fail``.
    """
    _list_len(head)
    tok = decode_word((yield))
    if tok == _ADDR_IPV4:
        decode_word32((yield))
        decode_word16((yield))
        return
    if tok == _ADDR_IPV6:
        for _ in range(4):
            decode_word32((yield))
        decode_word16((yield))
        return
    fail(f"Serialise.decode.SockAddr unexpected tok {tok}")


def _peer_sharing_decode(state: PeerSharingState) -> Generator[None, CborHead]:
    """``decodeMsg stok`` of ``codecPeerSharing`` as a prefix check.

    Haskell: ouroboros-network f4bf3dd0,
    ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/PeerSharing/Codec.hs:58-93``:
    ``_ <- decodeListLen``, ``key <- decodeWord``, then ``case (stok, key)``:
    ``(SingIdle, 0)`` reads the amount with ``CBOR.decode`` at ``Word8``
    (``decodeWord8``; ``PeerSharingAmount`` derives ``Serialise`` via ``Word8``,
    Type.hs:29-31); ``(SingBusy, 1)`` reads ``decodeListWith decodeAddress``
    (``decodeListLenOrIndef``, then ``decodeSequenceLenIndef`` or
    ``decodeSequenceLenN``, :88-93); ``(SingIdle, 2)`` is ``MsgDone``; any
    other key ``fail``s.

    No declared length is checked, so this check, not the CBOR item, decides
    where the message ends: it returns exactly where Haskell's decoder returns.
    Every list length is held to cborg's ``Int`` bound (:func:`_list_len`), so
    a length above 2^63-1 fails at its head, as in Haskell (M7.7.5d, NET-16).
    """
    _list_len((yield))
    key = decode_word((yield))
    if state is PeerSharingState.StIdle and key == _MSG_SHARE_REQUEST:
        decode_word8((yield))
        return
    if state is PeerSharingState.StBusy and key == _MSG_SHARE_PEERS:
        n = _list_len_or_indef((yield))
        if n is None:
            yield from decode_sequence_len_indef((yield), _address_decode)
        else:
            yield from decode_sequence_len_n(n, _address_decode)
        return
    if state is PeerSharingState.StIdle and key == _MSG_DONE:
        return
    fail(f"codecPeerSharing.{state.name}: unexpected key: {key}")


def peer_sharing_prefix_check(token: object) -> Generator[None, CborHead] | None:
    """The prefix check for a peer-sharing message awaited in ``token`` (the state).

    ``None`` for ``StDone``, which is never awaited (``notActiveState``,
    Codec.hs:77), and for anything that is not a peer-sharing state.
    """
    if not isinstance(token, PeerSharingState) or token is PeerSharingState.StDone:
        return None
    return _peer_sharing_decode(token)


class PeerSharingCodec:
    """``codecPeerSharing encodeRemoteAddress decodeRemoteAddress`` for ``ProtocolRunner``.

    The runner's ``decode`` is given no state, so this decodes in the
    sender's state and the runner checks the agency.

    ``frames_by_decoder``: the decoder ignores the declared lengths, so the
    driver ends each message where :meth:`prefix_check` ends, as Haskell's
    driver ends it where ``decodeMsg`` returns (``mkCodecCborLazyBS`` with
    ``runDecoderWithLimit``, ouroboros-network
    ``framework/lib/Ouroboros/Network/Driver/Limits.hs:325-328``), and the
    bytes after it start the next message.
    """

    frames_by_decoder = True

    @staticmethod
    def prefix_check(token: object) -> Generator[None, CborHead] | None:
        """:func:`peer_sharing_prefix_check`."""
        return peer_sharing_prefix_check(token)

    def encode(self, message: Message[PeerSharingState]) -> bytes:
        try:
            return encode_message(message)  # type: ignore[arg-type]
        except ValueError as exc:
            raise CodecError(str(exc)) from exc

    def decode(self, data: bytes) -> Message[PeerSharingState]:
        try:
            return decode_message(data)
        except ValueError as exc:
            raise CodecError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Codec.hs: byteLimitsPeerSharing, timeLimitsPeerSharing
# ---------------------------------------------------------------------------

#: ``maxTransmissionUnit = 4 * 1440 - 8`` (Codec.hs:129-130): one request and
#: its reply fit a TCP initial window with the 8-byte mux header.
MAX_TRANSMISSION_UNIT: int = 4 * 1440 - 8


def _require_active(state: PeerSharingState) -> None:
    """``notActiveState``: no limit is asked for in ``StDone``."""
    if state is PeerSharingState.StDone:
        raise ProtocolError("peer-sharing: StDone is not an active state")


class PeerSharingByteLimits:
    """``byteLimitsPeerSharing`` (Codec.hs:132-142): 5752 bytes in both active states.

    Satisfies ``vibe.cardano.network.mux.api.ProtocolSizeLimits``; the
    runners pass it to the driver, which enforces it.
    """

    def size_limit_for_state(self, state: PeerSharingState) -> int:
        _require_active(state)
        return MAX_TRANSMISSION_UNIT

    def data_size(self, data: bytes) -> int:
        return len(data)


class PeerSharingTimeLimits:
    """``timeLimitsPeerSharing`` (Codec.hs:145-164): StIdle ``waitForever``, StBusy ``longWait``."""

    def time_limit_for_state(self, state: PeerSharingState) -> float | None:
        _require_active(state)
        return WAIT_FOREVER if state is PeerSharingState.StIdle else LONG_WAIT


PEER_SHARING_BYTE_LIMITS = PeerSharingByteLimits()
PEER_SHARING_TIME_LIMITS = PeerSharingTimeLimits()
