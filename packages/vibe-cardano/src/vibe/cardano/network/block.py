"""Abstract view over blocks: points, tips, chain hashes and chain updates.

Contract module (M7 rework plan §2.2, owner m7.7.0). This is the **only**
definition of ``Point``, ``Tip``, ``ChainHash``, ``ChainUpdate`` and
``MaxSlotNo`` in vibe-node; every other module imports them from here.

Haskell: ``Ouroboros.Network.Block``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs)
and ``Ouroboros.Network.Point``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Point.hs).

Python representation of the Haskell sum types:

==============================  ============================================
Haskell                         Python
==============================  ============================================
``WithOrigin a``                ``Origin | a`` (:data:`ORIGIN` is ``Origin``)
``Point block``                 :data:`PointOrOrigin` = ``Point | Origin``
``GenesisPoint``                :data:`ORIGIN` (also :data:`GENESIS_POINT`)
``BlockPoint slot hash``        ``Point(slot, hash)``
``ChainHash b``                 :data:`ChainHash` = ``BlockHash | GenesisHash``
``Tip b``                       ``Tip(point, block_number)`` (see :class:`Tip`)
``ChainUpdate block a``         :data:`ChainUpdate` = ``AddBlock | RollBack``
``MaxSlotNo``                   ``MaxSlotNo(slot | None)``
==============================  ============================================

Pure accessors over these value types (the Haskell pattern matches) are
implemented here. The CBOR codecs are stubs that m7.7.1 fills in, verified
against the Haskell CDDL and goldens.
"""

from __future__ import annotations

import dataclasses
from typing import Generic, Protocol, TypeVar, runtime_checkable

__haskell_api__ = "Ouroboros.Network.Block"

__all__ = [
    "AddBlock",
    "BlockHash",
    "BlockNo",
    "ChainHash",
    "ChainUpdate",
    "GENESIS_HASH",
    "GENESIS_POINT",
    "GenesisHash",
    "HasHeader",
    "HeaderFields",
    "HeaderHash",
    "MaxSlotNo",
    "NO_MAX_SLOT_NO",
    "ORIGIN",
    "Origin",
    "Point",
    "PointOrOrigin",
    "RollBack",
    "SlotNo",
    "TIP_GENESIS",
    "Tip",
    "WithOrigin",
    "block_hash",
    "block_no",
    "block_point",
    "block_slot",
    "decode_chain_hash",
    "decode_point",
    "decode_tip",
    "encode_chain_hash",
    "encode_point",
    "encode_tip",
    "get_tip_block_no",
    "get_tip_point",
    "get_tip_slot_no",
    "max_slot_no_from_maybe",
    "max_slot_no_from_with_origin",
    "max_slot_no_to_maybe",
    "point_hash",
    "point_slot",
    "tip_from_header",
]

#: ``Cardano.Slotting.Slot.SlotNo`` (a ``Word64`` newtype).
type SlotNo = int
#: ``Cardano.Slotting.Block.BlockNo`` (a ``Word64`` newtype).
type BlockNo = int
#: ``HeaderHash blk``. For every Cardano era this is a 32-byte Blake2b-256 hash
#: (Byron's is wrapped the same way by the HFC); the network layer treats it
#: as opaque bytes.
type HeaderHash = bytes

A = TypeVar("A")


# ---------------------------------------------------------------------------
# WithOrigin / Point
# ---------------------------------------------------------------------------


class Origin:
    """The ``Origin`` constructor of ``WithOrigin``; as a point, ``GenesisPoint``.

    A singleton: ``Origin() is ORIGIN``. Ordered below every :class:`Point`,
    as the derived ``Ord (WithOrigin a)`` puts ``Origin`` before ``At _``.

    Haskell: ``Cardano.Slotting.Slot.WithOrigin`` (re-exported by
    ``Ouroboros.Network.Point``) and ``pattern GenesisPoint``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs:229-230).
    """

    _instance: Origin | None = None

    def __new__(cls) -> Origin:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "Origin"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, Origin)

    def __hash__(self) -> int:
        return hash("Origin")

    def __lt__(self, other: object) -> bool:
        if isinstance(other, Point):
            return True
        if isinstance(other, Origin):
            return False
        return NotImplemented

    def __le__(self, other: object) -> bool:
        if isinstance(other, (Point, Origin)):
            return True
        return NotImplemented

    def __gt__(self, other: object) -> bool:
        if isinstance(other, (Point, Origin)):
            return False
        return NotImplemented

    def __ge__(self, other: object) -> bool:
        if isinstance(other, Origin):
            return True
        if isinstance(other, Point):
            return False
        return NotImplemented


#: The ``Origin`` singleton.
ORIGIN = Origin()
#: Haskell ``genesisPoint`` (Block.hs:101-102).
GENESIS_POINT = ORIGIN

#: ``WithOrigin a``: either :data:`ORIGIN` or a value of ``a``.
type WithOrigin[T] = Origin | T


@dataclasses.dataclass(frozen=True, slots=True, order=True)
class Point:
    """A point on the chain that is not genesis: ``BlockPoint slot hash``.

    ``Point block`` is a newtype over ``WithOrigin (Block SlotNo (HeaderHash
    block))``; this class is the ``At (Block slot hash)`` case and
    :data:`ORIGIN` is the ``Origin`` case. Their union is :data:`PointOrOrigin`.
    Ordering is the derived one: by ``slot``, then by ``hash`` (the field
    order of ``Ouroboros.Network.Point.Block``), with :data:`ORIGIN` first.

    Haskell: ``Ouroboros.Network.Block.Point`` and ``pattern BlockPoint
    {atSlot, withHash}`` (Block.hs:212-235); ``Ouroboros.Network.Point.Block
    {blockPointSlot, blockPointHash}`` (Point.hs:23-27).

    Attributes:
        slot: ``atSlot`` / ``blockPointSlot``.
        hash: ``withHash`` / ``blockPointHash``, the header hash.
    """

    slot: SlotNo
    hash: HeaderHash

    def __repr__(self) -> str:
        return f"Point(slot={self.slot}, hash={self.hash.hex()[:16]}...)"


#: Haskell ``Point block``: a :class:`Point` or :data:`ORIGIN`.
type PointOrOrigin = Point | Origin


def point_slot(point: PointOrOrigin) -> WithOrigin[SlotNo]:
    """The slot of a point, or :data:`ORIGIN`.

    Haskell: ``Ouroboros.Network.Block.pointSlot`` (Block.hs:237-238).
    """
    return ORIGIN if isinstance(point, Origin) else point.slot


def point_hash(point: PointOrOrigin) -> ChainHash:
    """The hash of a point, or :data:`GENESIS_HASH` for genesis.

    Haskell: ``Ouroboros.Network.Block.pointHash`` (Block.hs:240-243).
    """
    return GENESIS_HASH if isinstance(point, Origin) else BlockHash(point.hash)


# ---------------------------------------------------------------------------
# ChainHash
# ---------------------------------------------------------------------------


class GenesisHash:
    """``GenesisHash``: the previous hash of the first block. A singleton.

    Ordered below every :class:`BlockHash` (derived ``Ord``).

    Haskell: ``Ouroboros.Network.Block.ChainHash`` (Block.hs:185-191).
    """

    __slots__ = ()
    _instance: GenesisHash | None = None

    def __new__(cls) -> GenesisHash:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "GenesisHash"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, GenesisHash)

    def __hash__(self) -> int:
        return hash("GenesisHash")

    def __lt__(self, other: object) -> bool:
        if isinstance(other, BlockHash):
            return True
        if isinstance(other, GenesisHash):
            return False
        return NotImplemented

    def __le__(self, other: object) -> bool:
        if isinstance(other, (BlockHash, GenesisHash)):
            return True
        return NotImplemented

    def __gt__(self, other: object) -> bool:
        if isinstance(other, (BlockHash, GenesisHash)):
            return False
        return NotImplemented

    def __ge__(self, other: object) -> bool:
        if isinstance(other, GenesisHash):
            return True
        if isinstance(other, BlockHash):
            return False
        return NotImplemented


#: The ``GenesisHash`` singleton.
GENESIS_HASH = GenesisHash()


@dataclasses.dataclass(frozen=True, slots=True, order=True)
class BlockHash:
    """``BlockHash !(HeaderHash b)``.

    Haskell: ``Ouroboros.Network.Block.ChainHash`` (Block.hs:185-191).
    """

    hash: HeaderHash

    def __repr__(self) -> str:
        return f"BlockHash({self.hash.hex()[:16]}...)"


#: Haskell ``ChainHash b = GenesisHash | BlockHash !(HeaderHash b)``.
type ChainHash = GenesisHash | BlockHash


# ---------------------------------------------------------------------------
# Header fields / HasHeader
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True, order=True)
class HeaderFields:
    """The header fields the network layer needs from a block or header.

    Field order is Haskell's, so the derived ordering compares slot, then
    block number, then hash.

    Haskell: ``Ouroboros.Network.Block.HeaderFields`` (Block.hs:107-123).

    Attributes:
        slot: ``headerFieldSlot``.
        block_no: ``headerFieldBlockNo``.
        hash: ``headerFieldHash``.
    """

    slot: SlotNo
    block_no: BlockNo
    hash: HeaderHash


@runtime_checkable
class HasHeader(Protocol):
    """Anything with header fields: blocks, headers, ``HeaderWithTime``.

    Haskell: class ``Ouroboros.Network.Block.HasHeader`` (Block.hs:136-141).
    """

    def get_header_fields(self) -> HeaderFields:
        """``getHeaderFields``."""
        ...


def block_hash(b: HasHeader) -> HeaderHash:
    """Haskell: ``Ouroboros.Network.Block.blockHash`` (Block.hs:143-144)."""
    return b.get_header_fields().hash


def block_slot(b: HasHeader) -> SlotNo:
    """Haskell: ``Ouroboros.Network.Block.blockSlot`` (Block.hs:146-147)."""
    return b.get_header_fields().slot


def block_no(b: HasHeader) -> BlockNo:
    """Haskell: ``Ouroboros.Network.Block.blockNo`` (Block.hs:149-150)."""
    return b.get_header_fields().block_no


def block_point(b: HasHeader) -> Point:
    """The point of a block (never genesis).

    Haskell: ``Ouroboros.Network.Block.blockPoint`` (Block.hs:249-252).
    """
    f = b.get_header_fields()
    return Point(slot=f.slot, hash=f.hash)


# ---------------------------------------------------------------------------
# Tip
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class Tip:
    """The tip of a chain, as advertised in chain-sync.

    Haskell has ``data Tip b = TipGenesis | Tip !SlotNo !(HeaderHash b)
    !BlockNo`` (Block.hs:260-271). This class stores exactly what
    ``encodeTip`` puts on the wire (Block.hs:302-314): the tip's point and its
    block number, where ``TipGenesis`` is ``Tip(ORIGIN, 0)``
    (:data:`TIP_GENESIS`), because ``encodeTip`` writes
    ``fromWithOrigin (BlockNo 0)`` for genesis. ``Tip(Point(s, h), b)`` is
    Haskell's ``Tip s h b``. ``decodeTip`` ignores the block number of a
    genesis tip, so a ``Tip(ORIGIN, n)`` with ``n != 0`` has no Haskell
    counterpart; m7.7.1's decoder normalises it to :data:`TIP_GENESIS`.
    Use :func:`get_tip_point`, :func:`get_tip_block_no` and
    :func:`get_tip_slot_no` for Haskell's accessors.

    Attributes:
        point: ``getTipPoint`` of the tip.
        block_number: the block number (``0`` for ``TipGenesis``).
    """

    point: PointOrOrigin
    block_number: BlockNo


#: Haskell ``TipGenesis``.
TIP_GENESIS = Tip(point=ORIGIN, block_number=0)


def get_tip_point(tip: Tip) -> PointOrOrigin:
    """Haskell: ``Ouroboros.Network.Block.getTipPoint`` (Block.hs:280-282)."""
    return tip.point


def get_tip_block_no(tip: Tip) -> WithOrigin[BlockNo]:
    """:data:`ORIGIN` for ``TipGenesis``, else the block number.

    Haskell: ``Ouroboros.Network.Block.getTipBlockNo`` (Block.hs:284-286).
    """
    return ORIGIN if isinstance(tip.point, Origin) else tip.block_number


def get_tip_slot_no(tip: Tip) -> WithOrigin[SlotNo]:
    """Haskell: ``Ouroboros.Network.Block.getTipSlotNo`` (Block.hs:288-290)."""
    return point_slot(tip.point)


def tip_from_header(h: HasHeader) -> Tip:
    """Haskell: ``Ouroboros.Network.Block.tipFromHeader`` (Block.hs:292-298)."""
    f = h.get_header_fields()
    return Tip(point=Point(slot=f.slot, hash=f.hash), block_number=f.block_no)


# ---------------------------------------------------------------------------
# ChainUpdate
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class AddBlock(Generic[A]):
    """``AddBlock a``: extend the chain.

    Haskell: ``Ouroboros.Network.Block.ChainUpdate`` (Block.hs:337-339).
    """

    block: A


@dataclasses.dataclass(frozen=True, slots=True)
class RollBack:
    """``RollBack (Point block)``: roll the chain back to a point.

    Haskell: ``Ouroboros.Network.Block.ChainUpdate`` (Block.hs:337-339).
    """

    point: PointOrOrigin


#: Haskell ``ChainUpdate block a = AddBlock a | RollBack (Point block)``.
type ChainUpdate[T] = AddBlock[T] | RollBack


# ---------------------------------------------------------------------------
# MaxSlotNo
# ---------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True, slots=True)
class MaxSlotNo:
    """The highest slot number seen: ``MaxSlotNo s``, or ``NoMaxSlotNo``.

    ``MaxSlotNo(None)`` is ``NoMaxSlotNo`` (:data:`NO_MAX_SLOT_NO`). Ordering
    follows Haskell's explicit ``Ord`` instance: ``NoMaxSlotNo`` is below every
    ``MaxSlotNo s``; two ``MaxSlotNo`` compare by slot. The ``Semigroup`` is
    ``max``.

    Haskell: ``Ouroboros.Network.Block.MaxSlotNo`` (Block.hs:346-377).
    """

    slot: SlotNo | None

    def _key(self) -> tuple[int, int]:
        return (0, 0) if self.slot is None else (1, self.slot)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, MaxSlotNo):
            return NotImplemented
        return self._key() < other._key()

    def __le__(self, other: object) -> bool:
        if not isinstance(other, MaxSlotNo):
            return NotImplemented
        return self._key() <= other._key()

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, MaxSlotNo):
            return NotImplemented
        return self._key() > other._key()

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, MaxSlotNo):
            return NotImplemented
        return self._key() >= other._key()


#: Haskell ``NoMaxSlotNo`` (also ``mempty``).
NO_MAX_SLOT_NO = MaxSlotNo(slot=None)


def max_slot_no_from_maybe(slot: SlotNo | None) -> MaxSlotNo:
    """Haskell: ``maxSlotNoFromMaybe`` (Block.hs:362-363)."""
    return MaxSlotNo(slot=slot)


def max_slot_no_to_maybe(m: MaxSlotNo) -> SlotNo | None:
    """Haskell: ``maxSlotNoToMaybe`` (Block.hs:365-367)."""
    return m.slot


def max_slot_no_from_with_origin(slot: WithOrigin[SlotNo]) -> MaxSlotNo:
    """Haskell: ``maxSlotNoFromWithOrigin`` (Block.hs:369-370)."""
    return NO_MAX_SLOT_NO if isinstance(slot, Origin) else MaxSlotNo(slot=slot)


# ---------------------------------------------------------------------------
# Serialisation (stubs; m7.7.1 implements them against the CDDL and goldens)
# ---------------------------------------------------------------------------


def encode_chain_hash(chain_hash: ChainHash) -> bytes:
    """CBOR: ``GenesisHash`` is ``[]``, ``BlockHash h`` is ``[h]``.

    Haskell: ``Ouroboros.Network.Block.encodeChainHash`` (Block.hs:392-397).
    """
    raise NotImplementedError("m7.7.1 implements encode_chain_hash")


def decode_chain_hash(data: bytes) -> ChainHash:
    """Inverse of :func:`encode_chain_hash`; any other list length fails.

    Haskell: ``Ouroboros.Network.Block.decodeChainHash`` (Block.hs:399-406).
    """
    raise NotImplementedError("m7.7.1 implements decode_chain_hash")


def encode_point(point: PointOrOrigin) -> bytes:
    """CBOR: genesis is ``[]``, ``BlockPoint s h`` is ``[s, h]``.

    Haskell: ``Ouroboros.Network.Block.encodePoint`` (Block.hs:408-415).
    """
    raise NotImplementedError("m7.7.1 implements encode_point")


def decode_point(data: bytes) -> PointOrOrigin:
    """Inverse of :func:`encode_point`; any other list length fails.

    Haskell: ``Ouroboros.Network.Block.decodePoint`` (Block.hs:417-427).
    """
    raise NotImplementedError("m7.7.1 implements decode_point")


def encode_tip(tip: Tip) -> bytes:
    """CBOR: ``[point, blockNo]``, block number ``0`` for ``TipGenesis``.

    Haskell: ``Ouroboros.Network.Block.encodeTip`` (Block.hs:302-314).
    """
    raise NotImplementedError("m7.7.1 implements encode_tip")


def decode_tip(data: bytes) -> Tip:
    """Inverse of :func:`encode_tip`; a genesis point gives :data:`TIP_GENESIS`.

    Haskell: ``Ouroboros.Network.Block.decodeTip`` (Block.hs:316-325).
    """
    raise NotImplementedError("m7.7.1 implements decode_tip")
