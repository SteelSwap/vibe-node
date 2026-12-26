"""The node-to-node chain-sync codec: Haskell's ``codecChainSync``, decoded by state.

Haskell: ``Ouroboros.Network.Protocol.ChainSync.Codec.codecChainSync``
(ouroboros-network f4bf3dd0,
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs:79-214``,
cited as ``Codec.hs``), instantiated by consensus as
``cChainSyncCodecSerialised`` (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs:468-475``):
``codecChainSync enc dec enc dec enc dec`` with the block's
``encodeNodeToNode``/``decodeNodeToNode`` of ``SerialisedHeader blk``,
``Point blk`` and ``Tip blk``.

Wire format (``chain-sync.cddl``)::

    MsgRequestNext       [0]
    MsgAwaitReply        [1]
    MsgRollForward       [2, header, tip]
    MsgRollBackward      [3, point, tip]
    MsgFindIntersect     [4, points]      points: encodeList (definite [] or indefinite)
    MsgIntersectFound    [5, point, tip]
    MsgIntersectNotFound [6, tip]
    MsgDone              [7]

Encoding writes cborg tokens on :class:`~vibe.cardano.binary.encoder.Encoder`
(shortest heads, definite lists); the header, the points and the tips are
spliced as the bytes their own encoders return (``encodePreEncoded``), so a
``SerialisedHeader`` goes out exactly as it is stored, never through a
generic CBOR value. Decoding is Haskell's ``decode stok``: ``decodeListLen``
(definite lists only), ``decodeWord`` (any width of head, as cborg accepts),
then the ``(key, len, stok)`` case of Codec.hs:148-194; every other
combination fails, as ``fmterr`` does. Points and tips are read with
:func:`~vibe.cardano.network.block.read_point` and
:func:`~vibe.cardano.network.block.read_tip` (``decodePoint``/``decodeTip``
with ``decodeRawHash``, so a hash of the wrong size fails).

The driver (:class:`~vibe.core.protocols.runner.ProtocolRunner`) frames one
CBOR item per message and first runs the same decoder head by head
(:func:`~vibe.cardano.network.chainsync_protocol.chain_sync_prefix_check`,
the M7.7.3 prefix check), so a message the state does not allow fails as its
first wrong token arrives. The runner then calls ``decode(bytes)`` without
the token. A responder only ever awaits in ``StIdle``, so its ``decode`` is
``decode_in(StIdle)``. An initiator awaits in ``StNext StCanAwait``,
``StNext StMustReply`` or ``StIntersect``; each ``(key, len)`` the codec
accepts belongs to one of these, and the two ``StNext`` tokens decode the
same messages except ``MsgAwaitReply``, which the prefix check has already
refused in ``StMustReply``. So ``decode`` picks the token from the key and
accepts exactly what ``decode_in`` accepts in the token the runner holds.

The message classes, the protocol's states, tokens and limits stay in
:mod:`vibe.cardano.network.chainsync_protocol` (the typed-protocols
``ChainSync`` type, Type.hs), which the legacy live server also uses.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from vibe.cardano.binary.decoding import MIN_VERSION, Decoder, DecoderError
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.network.block import (
    PointOrOrigin,
    Tip,
    encode_point,
    encode_tip,
    read_point,
    read_tip,
)
from vibe.cardano.network.chainsync_protocol import (
    ChainSyncState,
    ChainSyncStateToken,
    CsMsgAwaitReply,
    CsMsgDone,
    CsMsgFindIntersect,
    CsMsgIntersectFound,
    CsMsgIntersectNotFound,
    CsMsgRequestNext,
    CsMsgRollBackward,
    CsMsgRollForward,
    chain_sync_prefix_check,
)
from vibe.cardano.serialization.cardano_block import (
    SerialisedHeader,
    decode_serialised_header,
    encode_serialised_header,
)
from vibe.core.protocols.agency import Message, PeerRole, ProtocolError
from vibe.core.protocols.codec import CodecError

__all__ = [
    "ChainSyncCodec",
    "codec_chain_sync",
    "codec_chain_sync_serialised",
    "decode_points",
    "encode_points",
]

T = ChainSyncStateToken

_NEXT = (T.StNextCanAwait, T.StNextMustReply)

#: The ``ActiveAgency`` ``fmterr`` shows for each token (Codec.hs:184-193).
_AGENCY = {
    T.StIdle: "ClientHasAgency",
    T.StNextCanAwait: "ServerHasAgency",
    T.StNextMustReply: "ServerHasAgency",
    T.StIntersect: "ServerHasAgency",
}


def _raw(payload: Any) -> bytes:
    """The default header encoder: the payload is already the CBOR of one header."""
    return bytes(payload)


def _no_header(d: Decoder) -> Any:
    d.fail("codecChainSync: this codec decodes no headers")


def encode_points(
    e: Encoder,
    points: Sequence[PointOrOrigin],
    enc: Callable[[PointOrOrigin], bytes] = encode_point,
) -> None:
    """``encodeList encodePoint``: ``[]`` as the definite ``0x80``, otherwise indefinite.

    Haskell: ``encodeList`` (Codec.hs:204-207).
    """
    if not points:
        e.encode_list_len(0)
        return
    e.encode_list_len_indef()
    for p in points:
        e.encode_pre_encoded(enc(p))
    e.encode_break()


def decode_points(
    d: Decoder, read: Callable[[Decoder], PointOrOrigin] = read_point
) -> list[PointOrOrigin]:
    """``decodeList decodePoint``: a definite or an indefinite list of points.

    Haskell: ``decodeList`` (Codec.hs:209-214): ``decodeListLenOrIndef``, then
    ``decodeSequenceLenIndef`` or ``decodeSequenceLenN``.
    """
    n = d.decode_list_len_or_indef()
    if n is None:
        out: list[PointOrOrigin] = []
        while not d.decode_break_or():
            out.append(read(d))
        return out
    return [read(d) for _ in range(n)]


class ChainSyncCodec:
    """``codecChainSync encodeHeader decodeHeader encodePoint decodePoint encodeTip decodeTip``.

    Encoders return the CBOR bytes of one value; decoders read one value from
    an open :class:`~vibe.cardano.binary.decoding.Decoder` (Haskell's
    ``a -> Encoding`` and ``forall s. Decoder s a``). ``role`` is the side
    that *uses* the codec: it fixes which messages ``decode`` reads (see the
    module docstring). The class-level defaults are the network ``Point`` and
    ``Tip`` codecs and an opaque header, so a subclass that sets only its own
    header decoder (the consensus client, ``chainsync_client.py``) encodes as
    Haskell does.

    Haskell: ``codecChainSync`` (Codec.hs:79-201).
    """

    _encode_header: Callable[[Any], bytes] = staticmethod(_raw)
    _read_header: Callable[[Decoder], Any] = staticmethod(_no_header)
    _encode_point: Callable[[PointOrOrigin], bytes] = staticmethod(encode_point)
    _read_point: Callable[[Decoder], PointOrOrigin] = staticmethod(read_point)
    _encode_tip: Callable[[Tip], bytes] = staticmethod(encode_tip)
    _read_tip: Callable[[Decoder], Tip] = staticmethod(read_tip)
    _role: PeerRole = PeerRole.Initiator

    def __init__(
        self,
        encode_header: Callable[[Any], bytes] = _raw,
        read_header: Callable[[Decoder], Any] = _no_header,
        encode_point: Callable[[PointOrOrigin], bytes] = encode_point,
        read_point: Callable[[Decoder], PointOrOrigin] = read_point,
        encode_tip: Callable[[Tip], bytes] = encode_tip,
        read_tip: Callable[[Decoder], Tip] = read_tip,
        *,
        role: PeerRole = PeerRole.Initiator,
    ) -> None:
        self._encode_header = encode_header
        self._read_header = read_header
        self._encode_point = encode_point
        self._read_point = read_point
        self._encode_tip = encode_tip
        self._read_tip = read_tip
        self._role = role

    @staticmethod
    def prefix_check(token: object) -> Any:
        """The M7.7.3 head-by-head form of ``decode stok``
        (:func:`~vibe.cardano.network.chainsync_protocol.chain_sync_prefix_check`).
        """
        return chain_sync_prefix_check(token)

    # -- encode (Codec.hs:101-139) --------------------------------------------

    def encode(self, message: Message[ChainSyncState]) -> bytes:
        """The bytes of ``message``.

        Haskell: ``encode`` (Codec.hs:101-139).
        """
        e = Encoder(MIN_VERSION)
        if isinstance(message, CsMsgRequestNext):
            e.encode_list_len(1)
            e.encode_word(0)
        elif isinstance(message, CsMsgAwaitReply):
            e.encode_list_len(1)
            e.encode_word(1)
        elif isinstance(message, CsMsgRollForward):
            e.encode_list_len(3)
            e.encode_word(2)
            e.encode_pre_encoded(self._encode_header(message.header))
            e.encode_pre_encoded(self._encode_tip(message.tip))
        elif isinstance(message, CsMsgRollBackward):
            e.encode_list_len(3)
            e.encode_word(3)
            e.encode_pre_encoded(self._encode_point(message.point))
            e.encode_pre_encoded(self._encode_tip(message.tip))
        elif isinstance(message, CsMsgFindIntersect):
            e.encode_list_len(2)
            e.encode_word(4)
            encode_points(e, message.points, self._encode_point)
        elif isinstance(message, CsMsgIntersectFound):
            e.encode_list_len(3)
            e.encode_word(5)
            e.encode_pre_encoded(self._encode_point(message.point))
            e.encode_pre_encoded(self._encode_tip(message.tip))
        elif isinstance(message, CsMsgIntersectNotFound):
            e.encode_list_len(2)
            e.encode_word(6)
            e.encode_pre_encoded(self._encode_tip(message.tip))
        elif isinstance(message, CsMsgDone):
            e.encode_list_len(1)
            e.encode_word(7)
        else:
            raise CodecError(f"not a chain-sync message: {type(message).__name__}")
        return e.result()

    # -- decode (Codec.hs:141-201) --------------------------------------------

    def read(self, token: ChainSyncStateToken, d: Decoder) -> Message[ChainSyncState]:
        """Read one message awaited in ``token`` from ``d``.

        Haskell: ``decode stok`` (Codec.hs:141-194).

        Raises:
            ProtocolError: ``token`` is ``StDone`` (``notActiveState``, Codec.hs:194).
            DecoderError: the bytes are not a message of ``token``.
        """
        if token is T.StDone or token not in _AGENCY:
            raise ProtocolError(f"codecChainSync: {token!r} is not an active state")
        n = d.decode_list_len()
        key = d.decode_word()
        if (key, n) == (0, 1) and token is T.StIdle:
            return CsMsgRequestNext()
        if (key, n) == (1, 1) and token is T.StNextCanAwait:
            return CsMsgAwaitReply()
        if (key, n) == (2, 3) and token in _NEXT:
            header = self._read_header(d)
            return CsMsgRollForward(header=header, tip=self._read_tip(d))
        if (key, n) == (3, 3) and token in _NEXT:
            point = self._read_point(d)
            return CsMsgRollBackward(point=point, tip=self._read_tip(d))
        if (key, n) == (4, 2) and token is T.StIdle:
            return CsMsgFindIntersect(points=decode_points(d, self._read_point))
        if (key, n) == (5, 3) and token is T.StIntersect:
            point = self._read_point(d)
            return CsMsgIntersectFound(point=point, tip=self._read_tip(d))
        if (key, n) == (6, 2) and token is T.StIntersect:
            return CsMsgIntersectNotFound(tip=self._read_tip(d))
        if (key, n) == (7, 1) and token is T.StIdle:
            return CsMsgDone()
        # fmterr (Codec.hs:196-201).
        d.fail(f"codecChainSync ({_AGENCY[token]}, {token.value}) unexpected key ({key}, {n})")
        raise AssertionError("unreachable")  # pragma: no cover

    def decode_in(self, token: ChainSyncStateToken, data: bytes) -> Message[ChainSyncState]:
        """Decode all of ``data`` as one message awaited in ``token``.

        A cborg failure (or bytes after the message) is a ``CodecError``
        (Haskell's ``DeserialiseFailure``).
        """
        from vibe.cardano.binary.decoder import VersionedDecoder

        d = VersionedDecoder(data, MIN_VERSION)
        try:
            msg = self.read(token, d)
        except DecoderError as exc:
            raise CodecError(f"codecChainSync: {exc}") from exc
        if not d.at_end():
            raise CodecError("codecChainSync: bytes after the message")
        return msg

    def decode(self, data: bytes) -> Message[ChainSyncState]:
        """``decode_in`` the token the runner awaits in (module docstring).

        A responder awaits only in ``StIdle``. For an initiator the token is
        the one the message's key belongs to; the runner's prefix check has
        already run ``decode stok`` in the token it holds.
        """
        if self._role is PeerRole.Responder:
            return self.decode_in(T.StIdle, data)
        return self.decode_in(_initiator_token(data), data)


def _initiator_token(data: bytes) -> ChainSyncStateToken:
    """The token a server message's key belongs to; unknown keys fail in ``StNext``."""
    from vibe.cardano.binary.decoder import VersionedDecoder

    d = VersionedDecoder(data, MIN_VERSION)
    try:
        d.decode_list_len()
        key = d.decode_word()
    except DecoderError as exc:
        raise CodecError(f"codecChainSync: {exc}") from exc
    if key in (5, 6):
        return T.StIntersect
    return T.StNextCanAwait


def codec_chain_sync(
    encode_header: Callable[[Any], bytes],
    read_header: Callable[[Decoder], Any],
    encode_point: Callable[[PointOrOrigin], bytes] = encode_point,
    read_point: Callable[[Decoder], PointOrOrigin] = read_point,
    encode_tip: Callable[[Tip], bytes] = encode_tip,
    read_tip: Callable[[Decoder], Tip] = read_tip,
    *,
    role: PeerRole,
) -> ChainSyncCodec:
    """Haskell: ``codecChainSync`` (Codec.hs:79-99)."""
    return ChainSyncCodec(
        encode_header, read_header, encode_point, read_point, encode_tip, read_tip, role=role
    )


def codec_chain_sync_serialised(role: PeerRole) -> ChainSyncCodec:
    """``cChainSyncCodecSerialised`` for Cardano blocks: headers as ``SerialisedHeader``.

    The header is ``encodeNodeToNode`` of ``SerialisedHeader (CardanoBlock c)``
    (:func:`~vibe.cardano.serialization.cardano_block.encode_serialised_header`:
    ``[era, tag24(raw)]``, Byron with its context), written from the stored
    bytes; ``Point`` and ``Tip`` are the network codecs with the 32-byte
    ``decodeRawHash``.

    Haskell: ``cChainSyncCodecSerialised`` (NodeToNode.hs:468-475).
    """
    return ChainSyncCodec(
        _encode_serialised_header,
        decode_serialised_header,
        role=role,
    )


def _encode_serialised_header(hdr: SerialisedHeader) -> bytes:
    return encode_serialised_header(hdr)
