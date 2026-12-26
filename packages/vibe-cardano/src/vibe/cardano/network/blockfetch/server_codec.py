"""The node-to-node block-fetch codec: Haskell's ``codecBlockFetch``, decoded by state.

Haskell: ``Ouroboros.Network.Protocol.BlockFetch.Codec.codecBlockFetch``
(ouroboros-network f4bf3dd0,
``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:74-143``,
cited as ``Codec.hs``), instantiated by consensus as
``cBlockFetchCodecSerialised`` (ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs:482-487``):
the block is ``Serialised blk`` (``tag24(raw block)``, the bytes as stored),
the points are the block's ``encodeNodeToNode``/``decodeNodeToNode`` of
``Point blk``.

Wire format (``block-fetch.cddl``)::

    MsgRequestRange [0, point, point]
    MsgClientDone   [1]
    MsgStartBatch   [2]
    MsgNoBlocks     [3]
    MsgBlock        [4, tag24(block)]
    MsgBatchDone    [5]

Encoding writes cborg tokens on :class:`~vibe.cardano.binary.encoder.Encoder`
and splices the points and the block as their encoders return them. Decoding
is ``decode stok`` (Codec.hs:111-138): ``decodeListLen`` (definite only),
``decodeWord``, then ``case (stok, key, len)``; every other combination fails
with Haskell's ``fmterr`` text. Points are read with
:func:`~vibe.cardano.network.block.read_point` (``decodeRawHash``: 32 bytes).

The driver runs the same decoder head by head first (the M7.7.3 prefix check,
:func:`~vibe.cardano.network.blockfetch_protocol.block_fetch_prefix_check`)
and then calls ``decode(bytes)`` without the state. A responder awaits only
in ``BFIdle``; an initiator awaits in ``BFBusy`` (keys 2 and 3) or
``BFStreaming`` (keys 4 and 5), so ``decode`` takes the state from the key,
and the prefix check has already refused a key the runner's state does not
allow.

The message classes, the states and the limits are those of
:mod:`vibe.cardano.network.blockfetch_protocol` (the typed-protocols
``BlockFetch`` type, Type.hs). ``BfMsgBlock.block_cbor`` is the raw block,
the bytes inside ``tag24``.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import MIN_VERSION, Decoder, DecoderError
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.network.block import PointOrOrigin, encode_point, read_point
from vibe.cardano.network.blockfetch_protocol import (
    BfMsgBatchDone,
    BfMsgBlock,
    BfMsgClientDone,
    BfMsgNoBlocks,
    BfMsgRequestRange,
    BfMsgStartBatch,
    BlockFetchState,
    block_fetch_prefix_check,
)
from vibe.cardano.serialization.cardano_block import decode_serialised, encode_serialised
from vibe.core.protocols.agency import Message, PeerRole, ProtocolError
from vibe.core.protocols.codec import CodecError

__all__ = [
    "BlockFetchServerCodec",
    "codec_block_fetch",
    "codec_block_fetch_serialised",
]

S = BlockFetchState

#: ``show`` of each state token and its ``ActiveAgency`` (Type.hs, Codec.hs:126-145).
_SING = {
    S.BFIdle: ("ClientHasAgency", "SingBFIdle"),
    S.BFBusy: ("ServerHasAgency", "SingBFBusy"),
    S.BFStreaming: ("ServerHasAgency", "SingBFStreaming"),
}


class BlockFetchServerCodec:
    """``codecBlockFetch encodeBlock decodeBlock encodePoint decodePoint``.

    ``encode_block`` returns the CBOR of one block payload; ``read_block``
    reads one from an open decoder. ``role`` is the side that uses the codec
    (module docstring).

    Haskell: ``codecBlockFetch`` (Codec.hs:74-143).
    """

    def __init__(
        self,
        encode_block: Callable[[Any], bytes],
        read_block: Callable[[Decoder], Any],
        encode_point: Callable[[PointOrOrigin], bytes] = encode_point,
        read_point: Callable[[Decoder], PointOrOrigin] = read_point,
        *,
        role: PeerRole,
    ) -> None:
        self._encode_block = encode_block
        self._read_block = read_block
        self._encode_point = encode_point
        self._read_point = read_point
        self._role = role

    @staticmethod
    def prefix_check(state: object) -> Any:
        """The head-by-head form of ``decode stok`` (M7.7.3)."""
        return block_fetch_prefix_check(state)

    def encode(self, message: Message[BlockFetchState]) -> bytes:
        """Haskell: ``encode`` (Codec.hs:93-105)."""
        e = Encoder(MIN_VERSION)
        if isinstance(message, BfMsgRequestRange):
            e.encode_list_len(3)
            e.encode_word(0)
            e.encode_pre_encoded(self._encode_point(message.point_from))
            e.encode_pre_encoded(self._encode_point(message.point_to))
        elif isinstance(message, BfMsgClientDone):
            e.encode_list_len(1)
            e.encode_word(1)
        elif isinstance(message, BfMsgStartBatch):
            e.encode_list_len(1)
            e.encode_word(2)
        elif isinstance(message, BfMsgNoBlocks):
            e.encode_list_len(1)
            e.encode_word(3)
        elif isinstance(message, BfMsgBlock):
            e.encode_list_len(2)
            e.encode_word(4)
            e.encode_pre_encoded(self._encode_block(message.block_cbor))
        elif isinstance(message, BfMsgBatchDone):
            e.encode_list_len(1)
            e.encode_word(5)
        else:
            raise CodecError(f"not a block-fetch message: {type(message).__name__}")
        return e.result()

    def read(self, state: BlockFetchState, d: Decoder) -> Message[BlockFetchState]:
        """Read one message awaited in ``state``.

        Haskell: ``decode stok`` (Codec.hs:111-138).

        Raises:
            ProtocolError: ``state`` is ``BFDone`` (``notActiveState``).
            DecoderError: the bytes are not a message of ``state``.
        """
        if state not in _SING:
            raise ProtocolError(f"codecBlockFetch: {state!r} is not an active state")
        n = d.decode_list_len()
        key = d.decode_word()
        if state is S.BFIdle and (key, n) == (0, 3):
            lo = self._read_point(d)
            return BfMsgRequestRange(lo, self._read_point(d))
        if state is S.BFIdle and (key, n) == (1, 1):
            return BfMsgClientDone()
        if state is S.BFBusy and (key, n) == (2, 1):
            return BfMsgStartBatch()
        if state is S.BFBusy and (key, n) == (3, 1):
            return BfMsgNoBlocks()
        if state is S.BFStreaming and (key, n) == (4, 2):
            return BfMsgBlock(self._read_block(d))
        if state is S.BFStreaming and (key, n) == (5, 1):
            return BfMsgBatchDone()
        agency, sing = _SING[state]
        # fmterr (Codec.hs:139-145).
        d.fail(f"codecBlockFetch ({agency}, {sing}) unexpected key ({key}, {n})")
        raise AssertionError("unreachable")  # pragma: no cover

    def decode_in(self, state: BlockFetchState, data: bytes) -> Message[BlockFetchState]:
        """Decode all of ``data`` as one message awaited in ``state``."""
        d = VersionedDecoder(data, MIN_VERSION)
        try:
            msg = self.read(state, d)
        except DecoderError as exc:
            raise CodecError(f"codecBlockFetch: {exc}") from exc
        if not d.at_end():
            raise CodecError("codecBlockFetch: bytes after the message")
        return msg

    def decode(self, data: bytes) -> Message[BlockFetchState]:
        """``decode_in`` the state the runner awaits in (module docstring)."""
        if self._role is PeerRole.Responder:
            return self.decode_in(S.BFIdle, data)
        d = VersionedDecoder(data, MIN_VERSION)
        try:
            d.decode_list_len()
            key = d.decode_word()
        except DecoderError as exc:
            raise CodecError(f"codecBlockFetch: {exc}") from exc
        return self.decode_in(S.BFStreaming if key in (4, 5) else S.BFBusy, data)


def codec_block_fetch(
    encode_block: Callable[[Any], bytes],
    read_block: Callable[[Decoder], Any],
    encode_point: Callable[[PointOrOrigin], bytes] = encode_point,
    read_point: Callable[[Decoder], PointOrOrigin] = read_point,
    *,
    role: PeerRole,
) -> BlockFetchServerCodec:
    """Haskell: ``codecBlockFetch`` (Codec.hs:74-90)."""
    return BlockFetchServerCodec(encode_block, read_block, encode_point, read_point, role=role)


def codec_block_fetch_serialised(role: PeerRole) -> BlockFetchServerCodec:
    """``cBlockFetchCodecSerialised`` for Cardano blocks: ``MsgBlock`` carries ``tag24(raw)``.

    ``encodeNodeToNode`` of ``Serialised (CardanoBlock c)`` is
    :func:`~vibe.cardano.serialization.cardano_block.encode_serialised`; the
    decoder keeps the raw block bytes
    (:func:`~vibe.cardano.serialization.cardano_block.decode_serialised`).

    Haskell: ``cBlockFetchCodecSerialised`` (NodeToNode.hs:482-487).
    """
    return BlockFetchServerCodec(encode_serialised, decode_serialised, role=role)
