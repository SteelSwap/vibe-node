"""``RealPoint``: the point of an actual block, never genesis.

Contract module (M7 rework plan §2.2, module m7.3.0a). This is the **only**
definition of ``RealPoint`` in vibe-node; every other module imports it from
here.

Haskell: ``Ouroboros.Consensus.Block.RealPoint``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/RealPoint.hs,
pin ``release-ouroboros-consensus-5.5.0.0``). Line numbers below refer to that
file.

``RealPoint`` is its own type, not an alias of the network
:class:`~vibe.cardano.network.block.Point`. Haskell keeps them apart because
``Point blk`` includes ``GenesisPoint`` and ``RealPoint blk`` cannot: code that
holds a ``RealPoint`` (ImmutableDB and VolatileDB lookups, ChainDB iterators,
LedgerDB snapshots, invalid-block maps) never has to handle genesis. The
conversions between them are :func:`real_point_to_point`,
:func:`point_to_with_origin_real_point` and
:func:`with_origin_real_point_to_point`.

Haskell exports that are not ported, with the reason:

* ``castRealPoint`` (lines 133-138) coerces the phantom block type of the
  hash. ``HeaderHash`` is ``bytes`` for every block type here, so it would be
  the identity.
* ``Bytes32RealPoint`` and its six functions (lines 140-194) are used only by
  Peras (``Ouroboros.Consensus.Peras.Types``), which the 11.2.4 node does not
  run.
* The ``NoThunks`` and ``Condense`` instances (lines 69-76) are GHC-specific
  (thunk checking, debug printing).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable

from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorSizeMismatch,
)
from vibe.cardano.network.block import (
    ORIGIN,
    HasHeader,
    HeaderHash,
    Origin,
    Point,
    PointOrOrigin,
    SlotNo,
    WithOrigin,
)

__haskell_api__ = "Ouroboros.Consensus.Block.RealPoint"

__all__ = [
    "RealPoint",
    "block_real_point",
    "decode_real_point",
    "encode_real_point",
    "header_real_point",
    "point_to_with_origin_real_point",
    "real_point_hash",
    "real_point_slot",
    "real_point_to_point",
    "with_origin_real_point_to_point",
]

_WORD64_MAX = 2**64 - 1
_INT_MAX = 2**63 - 1  # GHC ``Int`` on 64-bit platforms

# CBOR major types (RFC 8949 §3.1).
_MAJOR_UINT = 0
_MAJOR_BYTES = 2
_MAJOR_ARRAY = 4


@dataclasses.dataclass(frozen=True, slots=True, order=True)
class RealPoint:
    """The point of an actual block (never genesis): ``RealPoint !SlotNo !(HeaderHash blk)``.

    Ordering is the derived ``Ord``: by ``slot``, then by ``hash``, the field
    order of the Haskell constructor. Hashes compare as byte strings, which is
    how ``OneEraHash``'s ``ShortByteString`` ``Ord`` compares them.

    Haskell: ``data RealPoint blk`` and its derived ``Eq``/``Ord``/``Show``
    instances (RealPoint.hs:59-67).

    Attributes:
        slot: the block's slot (``realPointSlot``).
        hash: the block's header hash (``realPointHash``).
    """

    slot: SlotNo
    hash: HeaderHash

    def __repr__(self) -> str:
        return f"RealPoint(slot={self.slot}, hash={self.hash.hex()[:16]}...)"


def real_point_slot(point: RealPoint) -> SlotNo:
    """Haskell: ``realPointSlot`` (RealPoint.hs:99-100)."""
    return point.slot


def real_point_hash(point: RealPoint) -> HeaderHash:
    """Haskell: ``realPointHash`` (RealPoint.hs:102-103)."""
    return point.hash


def block_real_point(blk: HasHeader) -> RealPoint:
    """The real point of a block, from its header fields.

    Haskell: ``blockRealPoint`` (RealPoint.hs:105-108).
    """
    f = blk.get_header_fields()
    return RealPoint(slot=f.slot, hash=f.hash)


def header_real_point(hdr: HasHeader) -> RealPoint:
    """The real point of a header's block, from the header's fields.

    Same body as :func:`block_real_point`; Haskell types it against
    ``Header blk`` instead of ``blk``, which the
    :class:`~vibe.cardano.network.block.HasHeader` protocol does not
    distinguish.

    Haskell: ``headerRealPoint`` (RealPoint.hs:110-120).
    """
    f = hdr.get_header_fields()
    return RealPoint(slot=f.slot, hash=f.hash)


def real_point_to_point(point: RealPoint) -> Point:
    """``BlockPoint s h`` for ``RealPoint s h``.

    Haskell: ``realPointToPoint`` (RealPoint.hs:122-123).
    """
    return Point(slot=point.slot, hash=point.hash)


def with_origin_real_point_to_point(point: WithOrigin[RealPoint]) -> PointOrOrigin:
    """``Origin`` becomes ``GenesisPoint``; ``NotOrigin p`` becomes ``realPointToPoint p``.

    Haskell: ``withOriginRealPointToPoint`` (RealPoint.hs:125-127).
    """
    if isinstance(point, Origin):
        return ORIGIN
    return real_point_to_point(point)


def point_to_with_origin_real_point(point: PointOrOrigin) -> WithOrigin[RealPoint]:
    """``GenesisPoint`` becomes ``Origin``; ``BlockPoint s h`` becomes ``RealPoint s h``.

    Haskell: ``pointToWithOriginRealPoint`` (RealPoint.hs:129-131).
    """
    if isinstance(point, Origin):
        return ORIGIN
    return RealPoint(slot=point.slot, hash=point.hash)


# ---------------------------------------------------------------------------
# CBOR
# ---------------------------------------------------------------------------


def _encode_head(major: int, value: int) -> bytes:
    """A CBOR initial byte and argument, in the shortest form, as cborg writes it."""
    if value < 24:
        return bytes([major << 5 | value])
    if value <= 0xFF:
        return bytes([major << 5 | 24]) + value.to_bytes(1, "big")
    if value <= 0xFFFF:
        return bytes([major << 5 | 25]) + value.to_bytes(2, "big")
    if value <= 0xFFFF_FFFF:
        return bytes([major << 5 | 26]) + value.to_bytes(4, "big")
    return bytes([major << 5 | 27]) + value.to_bytes(8, "big")


def _decode_head(data: bytes, offset: int, major: int, expected: str) -> tuple[int, int]:
    """Read a definite-length CBOR head of ``major`` type at ``offset``.

    Any argument width is accepted (cborg's non-canonical ``decodeListLen``,
    ``decodeWord64`` and ``decodeBytes`` accept non-shortest heads); an
    indefinite-length head (additional info 31), a reserved one (28-30) or
    another major type fails with cborg's message ``expected``.
    """
    if offset >= len(data):
        raise DecoderErrorDeserialiseFailure("RealPoint", offset, "end of input")
    initial = data[offset]
    info = initial & 0x1F
    if initial >> 5 != major or info > 27:
        raise DecoderErrorDeserialiseFailure("RealPoint", offset, expected)
    if info < 24:
        return info, offset + 1
    width = 1 << (info - 24)
    end = offset + 1 + width
    if end > len(data):
        raise DecoderErrorDeserialiseFailure("RealPoint", offset, "end of input")
    return int.from_bytes(data[offset + 1 : end], "big"), end


def _encode_hash_bytes(h: HeaderHash) -> bytes:
    """The Cardano block's hash encoder: the hash as a CBOR byte string.

    The Cardano block's ``HeaderHash`` is ``OneEraHash``, whose ``Serialise``
    instance is ``ShortByteString``'s (``encodeBytes``)
    (Ouroboros/Consensus/HardFork/Combinator/AcrossEras.hs:436-437).
    """
    return _encode_head(_MAJOR_BYTES, len(h)) + bytes(h)


def _decode_hash_bytes(data: bytes, offset: int) -> tuple[HeaderHash, int]:
    """The Cardano block's hash decoder: a definite-length CBOR byte string.

    Inverse of :func:`_encode_hash_bytes` (cborg ``decodeBytes``; no length
    check, the hash is as long as the byte string).
    """
    length, start = _decode_head(data, offset, _MAJOR_BYTES, "expected bytes")
    end = start + length
    if end > len(data):
        raise DecoderErrorDeserialiseFailure("RealPoint", offset, "end of input")
    return bytes(data[start:end]), end


def encode_real_point(
    point: RealPoint,
    encode_hash: Callable[[HeaderHash], bytes] = _encode_hash_bytes,
) -> bytes:
    """CBOR ``[slot, hash]``: ``encodeListLen 2``, ``encode s``, ``encodeHash h``.

    The slot is a ``Word64`` (``Serialise SlotNo`` is ``Word64``'s), written
    in the shortest form. ``encode_hash`` is Haskell's ``encodeHash``
    argument; the default is the Cardano block's (a CBOR byte string).

    Haskell: ``encodeRealPoint`` (RealPoint.hs:78-86).

    Raises:
        ValueError: ``point.slot`` does not fit in a ``Word64``.
    """
    if not 0 <= point.slot <= _WORD64_MAX:
        raise ValueError(f"RealPoint slot {point.slot} is not a Word64")
    return (
        _encode_head(_MAJOR_ARRAY, 2)
        + _encode_head(_MAJOR_UINT, point.slot)
        + encode_hash(point.hash)
    )


def decode_real_point(
    data: bytes,
    offset: int = 0,
    decode_hash: Callable[[bytes, int], tuple[HeaderHash, int]] = _decode_hash_bytes,
) -> tuple[RealPoint, int]:
    """Decode one ``RealPoint`` at ``offset``; return it and the offset after it.

    ``enforceSize "RealPoint" 2``, then the slot (``decode @SlotNo``, i.e.
    ``decodeWord64``), then ``decodeHash``. Like Haskell's ``Decoder``, it
    reads exactly one value and leaves any bytes after it to the caller; a
    whole-input decode checks the returned offset equals ``len(data)``
    (``decodeFullDecoder``'s leftover check).

    ``decode_hash`` is Haskell's ``decodeHash`` argument, taking ``(data,
    offset)`` and returning ``(hash, next offset)``; the default is the Cardano
    block's (a CBOR byte string).

    Haskell: ``decodeRealPoint`` (RealPoint.hs:88-93) and ``enforceSize``
    (vendor/cardano-base/cardano-binary/src/Cardano/Binary/FromCBOR.hs:191-202).

    Raises:
        DecoderErrorSizeMismatch: a definite-length list whose length is not 2.
        DecoderErrorDeserialiseFailure: not a definite-length list, a slot that
            is not an unsigned integer, or input that ends early.
    """
    length, offset_after_len = _decode_head(data, offset, _MAJOR_ARRAY, "expected list len")
    if length > _INT_MAX:
        # cborg's decodeListLen fails on a length that does not fit an Int.
        raise DecoderErrorDeserialiseFailure("RealPoint", offset, "expected list len")
    if length != 2:
        raise DecoderErrorSizeMismatch("RealPoint", 2, length)
    slot, offset = _decode_head(data, offset_after_len, _MAJOR_UINT, "expected word64")
    h, offset = decode_hash(data, offset)
    return RealPoint(slot=slot, hash=h), offset
