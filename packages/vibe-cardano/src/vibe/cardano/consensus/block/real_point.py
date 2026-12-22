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
    Decoder,
    DecoderErrorSizeMismatch,
    TokenType,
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

# CBOR major types (RFC 8949 §3.1), for the encoder.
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


def _encode_hash_bytes(h: HeaderHash) -> bytes:
    """The Cardano block's hash encoder: the hash as a CBOR byte string.

    The Cardano block's ``HeaderHash`` is ``OneEraHash``, whose ``Serialise``
    instance is ``ShortByteString``'s (``encodeBytes``)
    (Ouroboros/Consensus/HardFork/Combinator/AcrossEras.hs:436-437).
    """
    return _encode_head(_MAJOR_BYTES, len(h)) + bytes(h)


def _decode_hash_bytes(d: Decoder) -> HeaderHash:
    """The Cardano block's hash decoder: a definite-length CBOR byte string.

    Inverse of :func:`_encode_hash_bytes`. ``OneEraHash``'s ``decode`` is
    ``ShortByteString``'s, cborg ``decodeByteArray``: definite length only at
    every protocol version, and no length check (the hash is as long as the
    byte string). The shared :class:`~vibe.cardano.binary.decoding.Decoder`'s
    ``decode_bytes`` is the ledger's version-gated one (indefinite strings from
    version 12), so an indefinite string is refused here first.
    """
    if d.peek_token_type() is TokenType.BYTES_INDEF:
        d.fail("expected bytes")
    return d.decode_bytes()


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
    d: Decoder,
    decode_hash: Callable[[Decoder], HeaderHash] = _decode_hash_bytes,
) -> RealPoint:
    """Decode one ``RealPoint`` from ``d``: ``[slot, hash]``.

    ``enforceSize "RealPoint" 2`` (``decodeListLen`` then ``matchSize``), then
    the slot (``decode @SlotNo``, i.e. ``decodeWord64``), then ``decodeHash``.
    Like the Haskell ``Decoder``, it reads exactly one value from the shared
    token reader and leaves the rest of the input to the caller; a whole-input
    decode is ``decode_full_decoder(version, "RealPoint", decode_real_point,
    data)`` (the version does not matter: none of these primitives is
    version-gated).

    A RealPoint is never genesis: genesis is the empty list (``encodePoint
    GenesisPoint = encodeListLen 0``), which fails ``enforceSize`` here. Code
    that may see genesis decodes a network ``Point`` and converts it with
    :func:`point_to_with_origin_real_point`.

    ``decode_hash`` is Haskell's ``decodeHash`` argument; the default is the
    Cardano block's (a definite CBOR byte string).

    Haskell: ``decodeRealPoint`` (RealPoint.hs:88-93) and ``enforceSize``
    (vendor/cardano-base/cardano-binary/src/Cardano/Binary/FromCBOR.hs:191-202).

    Raises:
        DecoderErrorSizeMismatch: a definite-length list whose length is not 2.
        DecoderErrorDeserialiseFailure: not a definite-length list, a slot that
            is not an unsigned 64-bit integer, a hash that ``decode_hash``
            rejects, or input that ends early.
    """
    actual = d.decode_list_len()
    if actual != 2:
        raise DecoderErrorSizeMismatch("RealPoint", 2, actual)
    slot = d.decode_word64()
    return RealPoint(slot=slot, hash=decode_hash(d))
