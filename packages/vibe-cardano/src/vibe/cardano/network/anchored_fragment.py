"""Anchored chain fragments: the K-suffix type shared by ChainSync, BlockFetch and ChainDB.

Contract module (M7 rework plan §2.2, owner m7.7.0). This is the **only**
definition of ``AnchoredFragment`` and ``Anchor`` in vibe-node (plan §2.3
row 6): ChainDB's current chain, chain-sync candidates and the block-fetch
decision all use it.

Haskell: ``Ouroboros.Network.AnchoredFragment``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredFragment.hs)
over ``Ouroboros.Network.AnchoredSeq``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs).

The anchor value types and their pure accessors are implemented here. The
fragment operations are stubs: m7.7.1 fills them in place with an immutable,
O(log n)-indexed port of the ``StrictFingerTree`` behind ``AnchoredSeq``.
Haskell's free functions become methods (``AF.rollback p af`` is
``af.rollback(p)``); ``HasHeader block`` becomes the
:class:`~vibe.cardano.network.block.HasHeader` protocol.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterable, Sequence
from typing import Generic, TypeVar

from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    TIP_GENESIS,
    BlockHash,
    BlockNo,
    ChainHash,
    ChainUpdate,
    HasHeader,
    HeaderFields,
    HeaderHash,
    Origin,
    Point,
    PointOrOrigin,
    SlotNo,
    Tip,
    WithOrigin,
)

__haskell_api__ = "Ouroboros.Network.AnchoredFragment"

__all__ = [
    "ANCHOR_GENESIS",
    "Anchor",
    "AnchorGenesis",
    "AnchorOrGenesis",
    "AnchoredFragment",
    "anchor_from_block",
    "anchor_from_point",
    "anchor_is_genesis",
    "anchor_to_block_no",
    "anchor_to_hash",
    "anchor_to_header_fields",
    "anchor_to_point",
    "anchor_to_slot_no",
    "anchor_to_tip",
]

B = TypeVar("B", bound=HasHeader)
B2 = TypeVar("B2", bound=HasHeader)

_STUB = "m7.7.1 implements AnchoredFragment"


# ---------------------------------------------------------------------------
# Anchor
# ---------------------------------------------------------------------------


class AnchorGenesis:
    """``AnchorGenesis``: the fragment is anchored at genesis. A singleton.

    Haskell: ``Ouroboros.Network.AnchoredFragment.Anchor``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredFragment.hs:109-130).
    """

    __slots__ = ()
    _instance: AnchorGenesis | None = None

    def __new__(cls) -> AnchorGenesis:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "AnchorGenesis"

    def __eq__(self, other: object) -> bool:
        return isinstance(other, AnchorGenesis)

    def __hash__(self) -> int:
        return hash("AnchorGenesis")


#: The ``AnchorGenesis`` singleton.
ANCHOR_GENESIS = AnchorGenesis()


@dataclasses.dataclass(frozen=True, slots=True)
class Anchor:
    """``Anchor !SlotNo !(HeaderHash block) !BlockNo``: anchored after genesis.

    The anchor is the block immediately *before* the fragment's oldest block
    (an exclusive bound). It carries a block number if and only if it is not
    genesis, which is why it is not a ``Point``. Like Haskell's, it has
    equality but no ordering.

    Haskell: ``Ouroboros.Network.AnchoredFragment.Anchor`` (AnchoredFragment.hs:109-130).

    Attributes:
        slot: the anchor block's slot.
        hash: the anchor block's header hash.
        block_no: the anchor block's block number.
    """

    slot: SlotNo
    hash: HeaderHash
    block_no: BlockNo


#: Haskell ``Anchor block = AnchorGenesis | Anchor SlotNo (HeaderHash block) BlockNo``.
type AnchorOrGenesis = AnchorGenesis | Anchor


def anchor_is_genesis(a: AnchorOrGenesis) -> bool:
    """Haskell: ``anchorIsGenesis`` (AnchoredFragment.hs:138-140)."""
    return isinstance(a, AnchorGenesis)


def anchor_from_block(b: HasHeader) -> Anchor:
    """The anchor that sits just before the blocks after ``b``.

    Haskell: ``anchorFromBlock`` (AnchoredFragment.hs:146-153).
    """
    f = b.get_header_fields()
    return Anchor(slot=f.slot, hash=f.hash, block_no=f.block_no)


def anchor_to_point(a: AnchorOrGenesis) -> PointOrOrigin:
    """Haskell: ``anchorToPoint`` (AnchoredFragment.hs:156-158)."""
    if isinstance(a, AnchorGenesis):
        return ORIGIN
    return Point(slot=a.slot, hash=a.hash)


def anchor_from_point(p: PointOrOrigin, block_no: BlockNo) -> Anchor:
    """Build an anchor from a non-genesis point and its block number.

    Haskell: ``anchorFromPoint`` (AnchoredFragment.hs:164-166), which calls
    ``error`` on the genesis point; this raises :class:`ValueError`.
    """
    if isinstance(p, Origin):
        raise ValueError("anchorFromPoint: genesis point")
    return Anchor(slot=p.slot, hash=p.hash, block_no=block_no)


def anchor_to_block_no(a: AnchorOrGenesis) -> WithOrigin[BlockNo]:
    """:data:`ORIGIN` for ``AnchorGenesis`` (not block number 0).

    Haskell: ``anchorToBlockNo`` (AnchoredFragment.hs:174-176).
    """
    return ORIGIN if isinstance(a, AnchorGenesis) else a.block_no


def anchor_to_slot_no(a: AnchorOrGenesis) -> WithOrigin[SlotNo]:
    """Haskell: ``anchorToSlotNo`` (AnchoredFragment.hs:179-181)."""
    return ORIGIN if isinstance(a, AnchorGenesis) else a.slot


def anchor_to_hash(a: AnchorOrGenesis) -> ChainHash:
    """Haskell: ``anchorToHash`` (AnchoredFragment.hs:186-188)."""
    return GENESIS_HASH if isinstance(a, AnchorGenesis) else BlockHash(a.hash)


def anchor_to_header_fields(a: AnchorOrGenesis) -> WithOrigin[HeaderFields]:
    """Haskell: ``anchorToHeaderFields`` (AnchoredFragment.hs:190-192)."""
    if isinstance(a, AnchorGenesis):
        return ORIGIN
    return HeaderFields(slot=a.slot, block_no=a.block_no, hash=a.hash)


def anchor_to_tip(a: AnchorOrGenesis) -> Tip:
    """Haskell: ``anchorToTip`` (AnchoredFragment.hs:198-200)."""
    if isinstance(a, AnchorGenesis):
        return TIP_GENESIS
    return Tip(point=Point(slot=a.slot, hash=a.hash), block_number=a.block_no)


# ---------------------------------------------------------------------------
# AnchoredFragment
# ---------------------------------------------------------------------------


class AnchoredFragment(Generic[B]):
    """An immutable fragment of a chain, anchored just before its oldest block.

    ``a ] b1 >: b2 >: b3`` is anchored at ``a`` and has head ``b3``. The anchor
    is not part of the fragment. Every operation returns a new fragment.

    Haskell: ``type AnchoredFragment block = AnchoredSeq (WithOrigin SlotNo)
    (Anchor block) block`` (AnchoredFragment.hs:206-235), with the data type
    ``AnchoredSeq {anchor, unanchorSeq}`` at AnchoredSeq.hs:78-97.
    """

    # -- construction (AnchoredSeq.hs) -------------------------------------

    @classmethod
    def empty(cls, anchor: AnchorOrGenesis) -> AnchoredFragment[B]:
        """The empty fragment with the given anchor.

        Haskell: pattern ``Empty`` (AnchoredSeq.hs:166-171).
        """
        raise NotImplementedError(_STUB)

    @classmethod
    def from_oldest_first(
        cls, anchor: AnchorOrGenesis, blocks: Iterable[B]
    ) -> AnchoredFragment[B]:
        """Haskell: ``fromOldestFirst`` (AnchoredSeq.hs:277-278)."""
        raise NotImplementedError(_STUB)

    @classmethod
    def from_newest_first(
        cls, anchor: AnchorOrGenesis, blocks: Iterable[B]
    ) -> AnchoredFragment[B]:
        """Haskell: ``fromNewestFirst`` (AnchoredSeq.hs:271-272)."""
        raise NotImplementedError(_STUB)

    # -- anchor and head ----------------------------------------------------

    @property
    def anchor(self) -> AnchorOrGenesis:
        """Haskell: record field ``anchor`` (AnchoredSeq.hs:93-97)."""
        raise NotImplementedError(_STUB)

    def anchor_point(self) -> PointOrOrigin:
        """Haskell: ``anchorPoint`` (AnchoredFragment.hs:238-239)."""
        raise NotImplementedError(_STUB)

    def anchor_block_no(self) -> WithOrigin[BlockNo]:
        """Haskell: ``anchorBlockNo`` (AnchoredFragment.hs:242-243)."""
        raise NotImplementedError(_STUB)

    def head(self) -> AnchorOrGenesis | B:
        """The newest block, or the anchor when empty (Haskell's ``Either a b``).

        Haskell: ``head`` (AnchoredSeq.hs:242-244).
        """
        raise NotImplementedError(_STUB)

    def head_anchor(self) -> AnchorOrGenesis:
        """The anchor a fragment starting after the head would have.

        Haskell: ``headAnchor`` (AnchoredSeq.hs:249-250).
        """
        raise NotImplementedError(_STUB)

    def head_point(self) -> PointOrOrigin:
        """The head's point; the anchor point when empty.

        Haskell: ``headPoint`` (AnchoredFragment.hs:327-328).
        """
        raise NotImplementedError(_STUB)

    def head_slot(self) -> WithOrigin[SlotNo]:
        """Haskell: ``headSlot`` (AnchoredFragment.hs:332-333)."""
        raise NotImplementedError(_STUB)

    def head_hash(self) -> ChainHash:
        """Haskell: ``headHash`` (AnchoredFragment.hs:337-338)."""
        raise NotImplementedError(_STUB)

    def head_block_no(self) -> WithOrigin[BlockNo]:
        """Haskell: ``headBlockNo`` (AnchoredFragment.hs:342-343)."""
        raise NotImplementedError(_STUB)

    def last(self) -> AnchorOrGenesis | B:
        """The oldest block, or the anchor when empty.

        Haskell: ``last`` (AnchoredSeq.hs:254-256).
        """
        raise NotImplementedError(_STUB)

    def last_point(self) -> PointOrOrigin:
        """Haskell: ``lastPoint`` (AnchoredFragment.hs:346-347)."""
        raise NotImplementedError(_STUB)

    def last_slot(self) -> WithOrigin[SlotNo]:
        """Haskell: ``lastSlot`` (AnchoredFragment.hs:351-352)."""
        raise NotImplementedError(_STUB)

    # -- basic operations (AnchoredSeq.hs) -----------------------------------

    def to_newest_first(self) -> list[B]:
        """Haskell: ``toNewestFirst`` (AnchoredSeq.hs:260-261)."""
        raise NotImplementedError(_STUB)

    def to_oldest_first(self) -> list[B]:
        """Haskell: ``toOldestFirst`` (AnchoredSeq.hs:265-266)."""
        raise NotImplementedError(_STUB)

    def split_at(self, n: int) -> tuple[AnchoredFragment[B], AnchoredFragment[B]]:
        """Split after the ``n`` oldest blocks.

        Haskell: ``splitAt`` (AnchoredSeq.hs:289-297).
        """
        raise NotImplementedError(_STUB)

    def drop_newest(self, n: int) -> AnchoredFragment[B]:
        """Haskell: ``dropNewest`` (AnchoredSeq.hs:323-330)."""
        raise NotImplementedError(_STUB)

    def take_oldest(self, n: int) -> AnchoredFragment[B]:
        """Haskell: ``takeOldest`` (AnchoredSeq.hs:334-339)."""
        raise NotImplementedError(_STUB)

    def drop_while_newest(self, pred: Callable[[B], bool]) -> AnchoredFragment[B]:
        """Haskell: ``dropWhileNewest`` (AnchoredSeq.hs:343-351)."""
        raise NotImplementedError(_STUB)

    def take_while_oldest(self, pred: Callable[[B], bool]) -> AnchoredFragment[B]:
        """Haskell: ``takeWhileOldest`` (AnchoredSeq.hs:355-369)."""
        raise NotImplementedError(_STUB)

    def length(self) -> int:
        """Number of blocks (the anchor is not counted).

        Haskell: ``length`` (AnchoredSeq.hs:372-373).
        """
        raise NotImplementedError(_STUB)

    def null(self) -> bool:
        """Haskell: ``null`` (AnchoredSeq.hs:376-377)."""
        raise NotImplementedError(_STUB)

    def __len__(self) -> int:
        return self.length()

    def __eq__(self, other: object) -> bool:
        """Same anchor and the same blocks in the same order.

        Haskell: the derived ``Eq`` of ``AnchoredSeq`` (AnchoredSeq.hs:93-97).
        There is no ``Ord`` and no hash, so fragments are unhashable.
        """
        raise NotImplementedError(_STUB)

    __hash__ = None  # type: ignore[assignment]

    # -- updates ------------------------------------------------------------

    def add_block(self, b: B) -> AnchoredFragment[B]:
        """Append ``b`` as the new head (``:>``).

        Haskell: ``addBlock`` (AnchoredFragment.hs:357-359).
        """
        raise NotImplementedError(_STUB)

    def rollback(self, p: PointOrOrigin) -> AnchoredFragment[B] | None:
        """Drop blocks until ``p`` is the head; ``None`` if ``p`` is out of bounds.

        Rolling back to the anchor point gives the empty fragment.

        Haskell: ``rollback`` (AnchoredFragment.hs:369-372), via
        ``AnchoredSeq.rollback`` (AnchoredSeq.hs:382-392).
        """
        raise NotImplementedError(_STUB)

    def apply_chain_update(self, update: ChainUpdate[B]) -> AnchoredFragment[B] | None:
        """Haskell: ``applyChainUpdate`` (AnchoredFragment.hs:468-473)."""
        raise NotImplementedError(_STUB)

    def apply_chain_updates(self, updates: Iterable[ChainUpdate[B]]) -> AnchoredFragment[B] | None:
        """Haskell: ``applyChainUpdates`` (AnchoredFragment.hs:475-480)."""
        raise NotImplementedError(_STUB)

    # -- point queries --------------------------------------------------------

    def point_on_fragment(self, p: PointOrOrigin) -> bool:
        """Is ``p`` the point of a block on the fragment? The anchor is ignored.

        Haskell: ``pointOnFragment`` (AnchoredFragment.hs:430-432).
        """
        raise NotImplementedError(_STUB)

    def within_fragment_bounds(self, p: PointOrOrigin) -> bool:
        """Is ``p`` the anchor point or the point of a block on the fragment?

        Haskell: ``withinFragmentBounds`` (AnchoredFragment.hs:452-457).
        """
        raise NotImplementedError(_STUB)

    def find_first_point(self, points: Iterable[PointOrOrigin]) -> PointOrOrigin | None:
        """The first of ``points`` within the fragment bounds.

        Haskell: ``findFirstPoint`` (AnchoredFragment.hs:461-466).
        """
        raise NotImplementedError(_STUB)

    def successor_block(self, p: PointOrOrigin) -> B | None:
        """The block after ``p`` (the oldest block if ``p`` is the anchor point).

        Haskell: ``successorBlock`` (AnchoredFragment.hs:418-426).
        """
        raise NotImplementedError(_STUB)

    def select_points(self, offsets: Sequence[int]) -> list[PointOrOrigin]:
        """Points at increasing ``offsets`` from the head (offset ``length`` = anchor).

        Used to build chain-sync ``MsgFindIntersect``. Offsets out of bounds
        are skipped.

        Haskell: ``selectPoints`` (AnchoredFragment.hs:392-398), via
        ``AnchoredSeq.selectOffsets`` (AnchoredSeq.hs:670-688).
        """
        raise NotImplementedError(_STUB)

    def is_prefix_of(self, other: AnchoredFragment[B]) -> bool:
        """Same anchor, and every block of ``self`` starts ``other``.

        Haskell: ``isPrefixOf`` (AnchoredSeq.hs:532-542).
        """
        raise NotImplementedError(_STUB)

    # -- splitting and joining ------------------------------------------------

    def split_after_point(
        self, p: PointOrOrigin
    ) -> tuple[AnchoredFragment[B], AnchoredFragment[B]] | None:
        """Split after ``p``; ``None`` unless ``p`` is within the fragment bounds.

        Haskell: ``splitAfterPoint`` (AnchoredFragment.hs:498-508), via
        ``splitAfterMeasure`` (AnchoredSeq.hs:581-603).
        """
        raise NotImplementedError(_STUB)

    def split_before_point(
        self, p: PointOrOrigin
    ) -> tuple[AnchoredFragment[B], AnchoredFragment[B]] | None:
        """Split before the block at ``p``; ``None`` unless ``p`` is on the fragment.

        Haskell: ``splitBeforePoint`` (AnchoredFragment.hs:522-532), via
        ``splitBeforeMeasure`` (AnchoredSeq.hs:621-641).
        """
        raise NotImplementedError(_STUB)

    def split_at_slot(self, slot: SlotNo) -> tuple[AnchoredFragment[B], AnchoredFragment[B]]:
        """Blocks with slot ``< slot``, then blocks with slot ``>= slot``.

        Haskell: ``splitAtSlot`` (AnchoredFragment.hs:545-550), via
        ``splitAtMeasure`` (AnchoredSeq.hs:311-319).
        """
        raise NotImplementedError(_STUB)

    def slice_range(self, start: PointOrOrigin, end: PointOrOrigin) -> AnchoredFragment[B] | None:
        """The blocks from ``start`` to ``end`` inclusive, both on the fragment.

        Haskell: ``sliceRange`` (AnchoredFragment.hs:556-567).
        """
        raise NotImplementedError(_STUB)

    def join(self, other: AnchoredFragment[B]) -> AnchoredFragment[B] | None:
        """Append ``other`` if its anchor point is this fragment's head point.

        Haskell: ``join`` (AnchoredFragment.hs:576-581), via
        ``AnchoredSeq.join`` (AnchoredSeq.hs:649-659).
        """
        raise NotImplementedError(_STUB)

    def intersect(
        self, other: AnchoredFragment[B2]
    ) -> (
        tuple[AnchoredFragment[B], AnchoredFragment[B2], AnchoredFragment[B], AnchoredFragment[B2]]
        | None
    ):
        """The most recent intersection: ``(p1, p2, s1, s2)`` prefixes and suffixes.

        Haskell: ``intersect`` (AnchoredFragment.hs:656-717).
        """
        raise NotImplementedError(_STUB)

    def intersection_point(self, other: AnchoredFragment[B2]) -> PointOrOrigin | None:
        """Haskell: ``intersectionPoint`` (AnchoredFragment.hs:726-733)."""
        raise NotImplementedError(_STUB)

    def anchor_newest(self, n: int) -> AnchoredFragment[B]:
        """Keep the ``n`` newest blocks, re-anchoring on the block before them.

        Haskell: ``anchorNewest`` (AnchoredSeq.hs:502-525).
        """
        raise NotImplementedError(_STUB)

    # -- mapping and filtering ------------------------------------------------

    def map_anchored_fragment(self, f: Callable[[B], B2]) -> AnchoredFragment[B2]:
        """Map over the blocks; ``f`` must preserve every block's point.

        Haskell: ``mapAnchoredFragment`` (AnchoredFragment.hs:739-744).
        """
        raise NotImplementedError(_STUB)

    def filter(self, pred: Callable[[B], bool]) -> list[AnchoredFragment[B]]:
        """The maximal runs of consecutive blocks satisfying ``pred``.

        Haskell: ``filter`` (AnchoredSeq.hs:691-696).
        """
        raise NotImplementedError(_STUB)

    def filter_with_stop(
        self, pred: Callable[[B], bool], stop: Callable[[B], bool]
    ) -> list[AnchoredFragment[B]]:
        """Like :meth:`filter`, but every block from the first ``stop`` block on is kept.

        Haskell: ``filterWithStop`` (AnchoredSeq.hs:719-759).
        """
        raise NotImplementedError(_STUB)
