"""Anchored chain fragments: the K-suffix type shared by ChainSync, BlockFetch and ChainDB.

Contract module (M7 rework plan §2.2, owner m7.7.0). This is the **only**
definition of ``AnchoredFragment`` and ``Anchor`` in vibe-node (plan §2.3
row 6): ChainDB's current chain, chain-sync candidates and the block-fetch
decision all use it.

Haskell: ``Ouroboros.Network.AnchoredFragment``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredFragment.hs)
over ``Ouroboros.Network.AnchoredSeq``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/AnchoredSeq.hs).

The anchor value types, their pure accessors and the fragment operations
(m7.7.1) are implemented here. The fragment is immutable and sits on a
persistent, O(log n)-indexed tree that keeps the measures of the
``StrictFingerTree`` behind ``AnchoredSeq`` (see "The sequence under the
fragment" below). Haskell's free functions become methods (``AF.rollback p
af`` is ``af.rollback(p)``); ``HasHeader block`` becomes the
:class:`~vibe.cardano.network.block.HasHeader` protocol, and the fragment is
generic over the block or header type.
"""

from __future__ import annotations

import dataclasses
from array import array
from collections.abc import Callable, Iterable, Sequence
from typing import Generic, TypeVar

from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    TIP_GENESIS,
    AddBlock,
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
# The sequence under the fragment: a persistent AVL rope with chunked leaves
# ---------------------------------------------------------------------------
#
# Haskell keeps the blocks in a ``StrictFingerTree (Measure v)``, where the
# measure of a block is its ``WithOrigin SlotNo`` and a subtree is measured by
# ``Measure {measureMin, measureMax, measureSize}`` (AnchoredSeq.hs:120-160).
# Every AnchoredSeq operation is a finger-tree ``split``/``search`` driven by a
# predicate on those measures that is monotone along the sequence, so the
# split point is unique and does not depend on the tree's shape. This module
# keeps the same measures on a different persistent tree:
#
# * leaves hold up to ``_CHUNK`` blocks in a tuple, with their slots in an
#   unboxed ``array('Q')`` (8 bytes a block, no int objects kept alive);
# * inner nodes are AVL-balanced concatenations (``_Node``) caching the
#   subtree's size, minimum and maximum slot, and height;
# * ``_join`` concatenates two trees in O(|h1 - h2|) and every split is a
#   join-based O(log n) descent; nothing is ever mutated, so fragments share
#   all untouched subtrees.
#
# Measures are ints: ``Origin`` (``minBound``) is ``-1`` and ``At s`` is
# ``s``; ``maxBound`` is ``2^64 - 1``. ``mempty = Measure maxBound minBound 0``
# (AnchoredSeq.hs:158-160) is ``(_M_TOP, _M_ORIGIN, 0)``.

_CHUNK = 64
"""Leaf capacity. Tests lower it to exercise the inner nodes."""

_M_ORIGIN = -1
_M_TOP = (1 << 64) - 1
_EMPTY_MEASURE = (_M_TOP, _M_ORIGIN, 0)

_SLOTS = "Q"
"""``array`` type code of the slot column (unsigned 64-bit, ``SlotNo``)."""


class _Leaf:
    """Up to ``_CHUNK`` consecutive blocks (oldest first) and their slots."""

    __slots__ = ("hi", "items", "lo", "size", "slots")
    height = 0

    def __init__(self, items: tuple[object, ...], slots: array) -> None:
        self.items = items
        self.slots = slots
        self.size = len(items)
        self.lo = min(slots)
        self.hi = max(slots)


class _Node:
    """The concatenation ``left >< right`` with its cached measure and height."""

    __slots__ = ("height", "hi", "left", "lo", "right", "size")

    def __init__(self, left: _Tree, right: _Tree) -> None:
        self.left = left
        self.right = right
        self.size = left.size + right.size
        self.lo = left.lo if left.lo < right.lo else right.lo
        self.hi = left.hi if left.hi > right.hi else right.hi
        hl, hr = left.height, right.height
        self.height = (hl if hl > hr else hr) + 1


type _Tree = _Leaf | _Node


def _slot_array(slots: Iterable[int]) -> array:
    return array(_SLOTS, slots)


def _build(items: tuple[object, ...], slots: array) -> _Tree | None:
    """A balanced tree over ``items`` (oldest first), split into full leaves."""
    n = len(items)
    if n == 0:
        return None
    c = _CHUNK
    leaves = [_Leaf(items[i : i + c], slots[i : i + c]) for i in range(0, n, c)]
    return _build_leaves(leaves, 0, len(leaves))


def _build_leaves(leaves: list[_Leaf], lo: int, hi: int) -> _Tree:
    # Halving keeps the two sides within one leaf of each other, so their
    # heights differ by at most one: an AVL tree.
    if hi - lo == 1:
        return leaves[lo]
    mid = (lo + hi) // 2
    return _Node(_build_leaves(leaves, lo, mid), _build_leaves(leaves, mid, hi))


def _balanced(a: _Tree, b: _Tree) -> _Tree:
    """``a >< b`` for two AVL trees whose heights differ by at most two."""
    ha, hb = a.height, b.height
    if ha > hb + 1:
        al, ar = a.left, a.right  # type: ignore[union-attr]
        if al.height >= ar.height:
            return _Node(al, _Node(ar, b))
        return _Node(_Node(al, ar.left), _Node(ar.right, b))  # type: ignore[union-attr]
    if hb > ha + 1:
        bl, br = b.left, b.right  # type: ignore[union-attr]
        if br.height >= bl.height:
            return _Node(_Node(a, bl), br)
        return _Node(_Node(a, bl.left), _Node(bl.right, br))  # type: ignore[union-attr]
    return _Node(a, b)


def _join(left: _Tree | None, right: _Tree | None) -> _Tree | None:
    """Concatenate two trees (``FT.><``); adjacent small leaves are merged."""
    if left is None:
        return right
    if right is None:
        return left
    hl, hr = left.height, right.height
    # A lone leaf is carried down to the other tree's adjacent leaf, so the
    # two can merge: fork switches join short suffixes onto the chain, and
    # stopping one level up would leave a trail of part-filled leaves.
    if hl > hr + 1 or (hr == 0 < hl):
        return _balanced(left.left, _join(left.right, right))  # type: ignore[union-attr, arg-type]
    if hr > hl + 1 or (hl == 0 < hr):
        return _balanced(_join(left, right.left), right.right)  # type: ignore[union-attr, arg-type]
    if hl == 0 and hr == 0 and left.size + right.size <= _CHUNK:
        return _Leaf(left.items + right.items, left.slots + right.slots)  # type: ignore[union-attr]
    return _Node(left, right)


def _append(t: _Tree | None, item: object, slot: int) -> _Tree:
    """``t |> item`` (``FT.|>``)."""
    if t is None:
        return _Leaf((item,), _slot_array((slot,)))
    if t.height == 0:
        if t.size < _CHUNK:
            # Concatenation allocates exactly; copy-then-append over-allocates.
            slots = t.slots + _slot_array((slot,))  # type: ignore[union-attr]
            return _Leaf(t.items + (item,), slots)  # type: ignore[union-attr]
        return _Node(t, _Leaf((item,), _slot_array((slot,))))
    return _balanced(t.left, _append(t.right, item, slot))  # type: ignore[union-attr]


def _take(t: _Tree | None, i: int) -> _Tree | None:
    """The ``i`` oldest elements."""
    if t is None or i <= 0:
        return None
    if i >= t.size:
        return t
    if t.height == 0:
        return _Leaf(t.items[:i], t.slots[:i])  # type: ignore[union-attr]
    ls = t.left.size  # type: ignore[union-attr]
    if i <= ls:
        return _take(t.left, i)  # type: ignore[union-attr]
    return _join(t.left, _take(t.right, i - ls))  # type: ignore[union-attr]


def _drop(t: _Tree | None, i: int) -> _Tree | None:
    """Everything but the ``i`` oldest elements."""
    if t is None or i >= t.size:
        return None
    if i <= 0:
        return t
    if t.height == 0:
        return _Leaf(t.items[i:], t.slots[i:])  # type: ignore[union-attr]
    ls = t.left.size  # type: ignore[union-attr]
    if i >= ls:
        return _drop(t.right, i - ls)  # type: ignore[union-attr]
    return _join(_drop(t.left, i), t.right)  # type: ignore[union-attr]


def _at(t: _Tree, i: int) -> tuple[object, int]:
    """The element at index ``i`` (0 = oldest) and its slot."""
    while t.height:
        left = t.left  # type: ignore[union-attr]
        if i < left.size:
            t = left
        else:
            i -= left.size
            t = t.right  # type: ignore[union-attr]
    return t.items[i], t.slots[i]  # type: ignore[union-attr]


def _iter_oldest_first(t: _Tree | None) -> Iterable[object]:
    stack = [t] if t is not None else []
    while stack:
        node = stack.pop()
        if node.height == 0:
            yield from node.items  # type: ignore[union-attr]
        else:
            stack.append(node.right)  # type: ignore[union-attr]
            stack.append(node.left)  # type: ignore[union-attr]


def _iter_newest_first(t: _Tree | None) -> Iterable[object]:
    stack = [t] if t is not None else []
    while stack:
        node = stack.pop()
        if node.height == 0:
            yield from reversed(node.items)  # type: ignore[union-attr]
        else:
            stack.append(node.left)  # type: ignore[union-attr]
            stack.append(node.right)  # type: ignore[union-attr]


def _find_split(t: _Tree | None, pred: Callable[[int, int, int], bool]) -> int:
    """The index ``FT.split pred`` splits at (the length of its left part).

    ``FT.split p xs`` (Data.FingerTree, used throughout AnchoredSeq.hs) returns
    ``(xs, empty)`` when ``p (measure xs)`` is false; otherwise the left part
    ends just before the first element ``x`` for which ``p`` holds on the
    measure of the prefix up to and including ``x``. ``pred`` receives that
    measure as ``(measureMin, measureMax, measureSize)``.
    """
    if t is None:
        return 0
    if not pred(t.lo, t.hi, t.size):
        return t.size
    lo, hi, n = _EMPTY_MEASURE
    while t.height:
        left = t.left  # type: ignore[union-attr]
        llo = lo if lo < left.lo else left.lo
        lhi = hi if hi > left.hi else left.hi
        ln = n + left.size
        if pred(llo, lhi, ln):
            t = left
        else:
            lo, hi, n = llo, lhi, ln
            t = t.right  # type: ignore[union-attr]
    for s in t.slots:  # type: ignore[union-attr]
        if s < lo:
            lo = s
        if s > hi:
            hi = s
        n += 1
        if pred(lo, hi, n):
            return n - 1
    raise AssertionError("FT.split: predicate is not monotone")


def _search(
    t: _Tree | None,
    pred: Callable[[tuple[int, int, int], tuple[int, int, int]], bool],
) -> int | None:
    """The index of ``FT.search pred``'s ``Position``, or ``None``.

    ``FT.search p t`` gives ``Position l x r`` with ``p (measure l) (measure x
    <> measure r)`` false and ``p (measure l <> measure x) (measure r)`` true
    when ``p mempty (measure t)`` is false and ``p (measure t) mempty`` is true;
    otherwise it gives ``OnLeft``, ``OnRight`` or ``Nowhere`` (``None`` here).
    """
    total = _EMPTY_MEASURE if t is None else (t.lo, t.hi, t.size)
    if pred(_EMPTY_MEASURE, total) or not pred(total, _EMPTY_MEASURE):
        return None
    acc_l = _EMPTY_MEASURE
    acc_r = _EMPTY_MEASURE
    assert t is not None
    while t.height:
        left, right = t.left, t.right  # type: ignore[union-attr]
        ml = (min(acc_l[0], left.lo), max(acc_l[1], left.hi), acc_l[2] + left.size)
        mr = (min(right.lo, acc_r[0]), max(right.hi, acc_r[1]), right.size + acc_r[2])
        if pred(ml, mr):
            acc_r = mr
            t = left
        else:
            acc_l = ml
            t = right
    slots = t.slots  # type: ignore[union-attr]
    n = len(slots)
    suffix = [acc_r] * n
    lo, hi, size = acc_r
    for j in range(n - 1, 0, -1):
        s = slots[j]
        lo = s if s < lo else lo
        hi = s if s > hi else hi
        size += 1
        suffix[j - 1] = (lo, hi, size)
    lo, hi, size = acc_l
    for j in range(n):
        s = slots[j]
        lo = s if s < lo else lo
        hi = s if s > hi else hi
        size += 1
        if pred((lo, hi, size), suffix[j]):
            return size - 1
    raise AssertionError("FT.search: predicate is not monotone")


def _anchor_measure(a: AnchorOrGenesis) -> int:
    """``getAnchorMeasure = anchorToSlotNo`` (AnchoredFragment.hs:232-235)."""
    return _M_ORIGIN if isinstance(a, AnchorGenesis) else a.slot


def _point_measure(p: PointOrOrigin) -> int:
    """``pointSlot`` as a measure (Block.hs:237-238)."""
    return _M_ORIGIN if isinstance(p, Origin) else p.slot


def _block_point(b: HasHeader) -> Point:
    f = b.get_header_fields()
    return Point(slot=f.slot, hash=f.hash)


def _wrap_int64(n: int) -> int:
    """GHC ``Int`` (64-bit two's complement) arithmetic."""
    return (n + (1 << 63)) % (1 << 64) - (1 << 63)


# ---------------------------------------------------------------------------
# AnchoredFragment
# ---------------------------------------------------------------------------


class AnchoredFragment(Generic[B]):
    """An immutable fragment of a chain, anchored just before its oldest block.

    ``a ] b1 >: b2 >: b3`` is anchored at ``a`` and has head ``b3``. The anchor
    is not part of the fragment. Every operation returns a new fragment; old
    and new share every subtree the operation did not touch.

    Cost model: ``length``/``null``/``anchor`` are O(1); ``head``/``last``, the
    splits, ``rollback``, ``add_block``, ``drop_newest``/``take_oldest``,
    ``anchor_newest``, ``join``, ``point_on_fragment``,
    ``within_fragment_bounds`` and ``successor_block`` are O(log n) (Haskell's
    head and last are O(1)); ``select_points`` is O(o log n), ``intersect``
    O(log² n); conversions, ``is_prefix_of``, mapping and filtering are O(n).
    Per block the fragment stores a tuple slot and an unboxed slot number (16
    bytes) plus about 5.5 bytes of amortised leaf and node overhead: 21.4 to
    21.5 bytes a block for k = 2160, whether the fragment is built at once,
    grown by ``add_block``, trimmed by ``anchor_newest`` or rebuilt by a
    ``join`` on every block (a ``sys.getsizeof`` walk of the tree in
    ``packages/vibe-cardano/tests/network/test_anchored_fragment.py``).

    Haskell: ``type AnchoredFragment block = AnchoredSeq (WithOrigin SlotNo)
    (Anchor block) block`` (AnchoredFragment.hs:206-235), with the data type
    ``AnchoredSeq {anchor, unanchorSeq}`` at AnchoredSeq.hs:78-97.
    """

    __slots__ = ("_anchor", "_root")

    _anchor: AnchorOrGenesis
    _root: _Tree | None

    def __init__(self, anchor: AnchorOrGenesis, blocks: Iterable[B] = ()) -> None:
        """Same as :meth:`from_oldest_first`."""
        items = tuple(blocks)
        root = _build(items, _slot_array(b.get_header_fields().slot for b in items))
        object.__setattr__(self, "_anchor", anchor)
        object.__setattr__(self, "_root", root)

    @classmethod
    def _new(cls, anchor: AnchorOrGenesis, root: _Tree | None) -> AnchoredFragment[B]:
        af = object.__new__(cls)
        object.__setattr__(af, "_anchor", anchor)
        object.__setattr__(af, "_root", root)
        return af

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("AnchoredFragment is immutable")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("AnchoredFragment is immutable")

    def __repr__(self) -> str:
        return (
            f"AnchoredFragment(anchor={self._anchor!r}, length={self.length()}, "
            f"head={self.head_point()!r})"
        )

    # -- construction (AnchoredSeq.hs) -------------------------------------

    @classmethod
    def empty(cls, anchor: AnchorOrGenesis) -> AnchoredFragment[B]:
        """The empty fragment with the given anchor.

        Haskell: pattern ``Empty`` (AnchoredSeq.hs:166-171).
        """
        return cls._new(anchor, None)

    @classmethod
    def from_oldest_first(
        cls, anchor: AnchorOrGenesis, blocks: Iterable[B]
    ) -> AnchoredFragment[B]:
        """Haskell: ``fromOldestFirst`` (AnchoredSeq.hs:277-278)."""
        return cls(anchor, blocks)

    @classmethod
    def from_newest_first(
        cls, anchor: AnchorOrGenesis, blocks: Iterable[B]
    ) -> AnchoredFragment[B]:
        """Haskell: ``fromNewestFirst`` (AnchoredSeq.hs:271-272)."""
        items = list(blocks)
        items.reverse()
        return cls(anchor, items)

    # -- internals ------------------------------------------------------------

    def _with(self, anchor: AnchorOrGenesis, root: _Tree | None) -> AnchoredFragment[B]:
        return AnchoredFragment._new(anchor, root)

    def _block_at(self, i: int) -> B:
        return _at(self._root, i)[0]  # type: ignore[arg-type, return-value]

    def _prefix_head_point(self, n: int) -> PointOrOrigin:
        """``headPoint`` of the prefix holding the ``n`` oldest blocks."""
        if n == 0:
            return anchor_to_point(self._anchor)
        return _block_point(self._block_at(n - 1))

    def _prefix_head_anchor(self, n: int) -> AnchorOrGenesis:
        """``headAnchor`` of the prefix holding the ``n`` oldest blocks."""
        if n == 0:
            return self._anchor
        return anchor_from_block(self._block_at(n - 1))

    def _split_index(self, n: int) -> tuple[AnchoredFragment[B], AnchoredFragment[B]]:
        """``splitAt n`` for ``0 <= n <= length`` (AnchoredSeq.hs:289-297)."""
        root = self._root
        before = self._with(self._anchor, _take(root, n))
        after = self._with(self._prefix_head_anchor(n), _drop(root, n))
        return before, after

    def _split_after_measure(
        self,
        k: int,
        p_anchor: Callable[[AnchorOrGenesis], bool],
        p_block: Callable[[B], bool],
    ) -> int | None:
        """The length of ``before`` in ``splitAfterMeasure k p``, or ``None``.

        Haskell: ``splitAfterMeasure`` (AnchoredSeq.hs:581-603): the anchor
        first, then ``FT.split ((> k) . measureMax)`` and a walk back over the
        elements whose measure is ``k``.
        """
        a = self._anchor
        if _anchor_measure(a) == k and p_anchor(a):
            return 0
        root = self._root
        i = _find_split(root, lambda lo, hi, n: hi > k) - 1
        while i >= 0:
            b, s = _at(root, i)  # type: ignore[arg-type]
            if s != k:
                return None
            if p_block(b):  # type: ignore[arg-type]
                return i + 1
            i -= 1
        return None

    def _split_before_measure(self, k: int, p_block: Callable[[B], bool]) -> int | None:
        """The length of ``before`` in ``splitBeforeMeasure k p``, or ``None``.

        Haskell: ``splitBeforeMeasure`` (AnchoredSeq.hs:621-641):
        ``FT.split ((>= k) . measureMax)`` and a walk forward over the elements
        whose measure is ``k``.
        """
        root = self._root
        i = _find_split(root, lambda lo, hi, n: hi >= k)
        n = self.length()
        while i < n:
            b, s = _at(root, i)  # type: ignore[arg-type]
            if s != k:
                return None
            if p_block(b):  # type: ignore[arg-type]
                return i
            i += 1
        return None

    def _lookup_by_measure(self, k: int) -> list[B]:
        """All blocks whose measure is ``k``, oldest first; the anchor is ignored.

        Haskell: ``lookupByMeasure`` (AnchoredSeq.hs:408-430) over
        ``lookupByMeasureFT`` (AnchoredSeq.hs:396-402).
        """
        root = self._root
        i = _search(root, lambda ml, mr: ml[1] >= k and mr[0] > k)
        if i is None:
            return []
        b, s = _at(root, i)  # type: ignore[arg-type]
        if s != k:
            return []
        found = [b]
        i -= 1
        while i >= 0:
            b, s = _at(root, i)  # type: ignore[arg-type]
            if s != k:
                break
            found.append(b)
            i -= 1
        found.reverse()
        return found  # type: ignore[return-value]

    def _contains(self, k: int, p_block: Callable[[B], bool]) -> bool:
        """Haskell: ``contains`` (AnchoredSeq.hs:434-435)."""
        return any(p_block(b) for b in self._lookup_by_measure(k))

    def _within_bounds(
        self,
        k: int,
        p_anchor: Callable[[AnchorOrGenesis], bool],
        p_block: Callable[[B], bool],
    ) -> bool:
        """Haskell: ``withinBounds`` (AnchoredSeq.hs:440-448)."""
        a = self._anchor
        return (k == _anchor_measure(a) and p_anchor(a)) or self._contains(k, p_block)

    def _check_invariants(self) -> None:
        """Assert the tree's AVL, measure and leaf invariants (tests only)."""

        def go(t: _Tree) -> None:
            if t.height == 0:
                assert 0 < t.size == len(t.items) == len(t.slots)  # type: ignore[union-attr]
                assert t.lo == min(t.slots) and t.hi == max(t.slots)  # type: ignore[union-attr]
                return
            left, right = t.left, t.right  # type: ignore[union-attr]
            go(left)
            go(right)
            assert abs(left.height - right.height) <= 1
            assert t.height == max(left.height, right.height) + 1
            assert t.size == left.size + right.size
            assert t.lo == min(left.lo, right.lo) and t.hi == max(left.hi, right.hi)

        if self._root is not None:
            go(self._root)
            assert [s for s in self._slots()] == [
                b.get_header_fields().slot for b in self.to_oldest_first()
            ]

    def _slots(self) -> list[int]:
        out: list[int] = []
        stack = [self._root] if self._root is not None else []
        while stack:
            node = stack.pop()
            if node.height == 0:
                out.extend(node.slots)  # type: ignore[union-attr]
            else:
                stack.append(node.right)  # type: ignore[union-attr]
                stack.append(node.left)  # type: ignore[union-attr]
        return out

    # -- anchor and head ----------------------------------------------------

    @property
    def anchor(self) -> AnchorOrGenesis:
        """Haskell: record field ``anchor`` (AnchoredSeq.hs:93-97)."""
        return self._anchor

    def anchor_point(self) -> PointOrOrigin:
        """Haskell: ``anchorPoint`` (AnchoredFragment.hs:238-239)."""
        return anchor_to_point(self._anchor)

    def anchor_block_no(self) -> WithOrigin[BlockNo]:
        """Haskell: ``anchorBlockNo`` (AnchoredFragment.hs:242-243)."""
        return anchor_to_block_no(self._anchor)

    def head(self) -> AnchorOrGenesis | B:
        """The newest block, or the anchor when empty (Haskell's ``Either a b``).

        Haskell: ``head`` (AnchoredSeq.hs:242-244).
        """
        root = self._root
        if root is None:
            return self._anchor
        return _at(root, root.size - 1)[0]  # type: ignore[return-value]

    def head_anchor(self) -> AnchorOrGenesis:
        """The anchor a fragment starting after the head would have.

        Haskell: ``headAnchor`` (AnchoredSeq.hs:249-250).
        """
        return self._prefix_head_anchor(self.length())

    def head_point(self) -> PointOrOrigin:
        """The head's point; the anchor point when empty.

        Haskell: ``headPoint`` (AnchoredFragment.hs:327-328).
        """
        return self._prefix_head_point(self.length())

    def head_slot(self) -> WithOrigin[SlotNo]:
        """Haskell: ``headSlot`` (AnchoredFragment.hs:332-333)."""
        root = self._root
        if root is None:
            return anchor_to_slot_no(self._anchor)
        return _at(root, root.size - 1)[1]

    def head_hash(self) -> ChainHash:
        """Haskell: ``headHash`` (AnchoredFragment.hs:337-338)."""
        h = self.head()
        if isinstance(h, (Anchor, AnchorGenesis)):
            return anchor_to_hash(h)
        return BlockHash(h.get_header_fields().hash)

    def head_block_no(self) -> WithOrigin[BlockNo]:
        """Haskell: ``headBlockNo`` (AnchoredFragment.hs:342-343)."""
        h = self.head()
        if isinstance(h, (Anchor, AnchorGenesis)):
            return anchor_to_block_no(h)
        return h.get_header_fields().block_no

    def last(self) -> AnchorOrGenesis | B:
        """The oldest block, or the anchor when empty.

        Haskell: ``last`` (AnchoredSeq.hs:254-256).
        """
        root = self._root
        if root is None:
            return self._anchor
        return _at(root, 0)[0]  # type: ignore[return-value]

    def last_point(self) -> PointOrOrigin:
        """Haskell: ``lastPoint`` (AnchoredFragment.hs:346-347)."""
        root = self._root
        if root is None:
            return anchor_to_point(self._anchor)
        return _block_point(self._block_at(0))

    def last_slot(self) -> WithOrigin[SlotNo]:
        """Haskell: ``lastSlot`` (AnchoredFragment.hs:351-352)."""
        root = self._root
        if root is None:
            return anchor_to_slot_no(self._anchor)
        return _at(root, 0)[1]

    # -- basic operations (AnchoredSeq.hs) -----------------------------------

    def to_newest_first(self) -> list[B]:
        """Haskell: ``toNewestFirst`` (AnchoredSeq.hs:260-261)."""
        return list(_iter_newest_first(self._root))  # type: ignore[arg-type]

    def to_oldest_first(self) -> list[B]:
        """Haskell: ``toOldestFirst`` (AnchoredSeq.hs:265-266)."""
        return list(_iter_oldest_first(self._root))  # type: ignore[arg-type]

    def split_at(self, n: int) -> tuple[AnchoredFragment[B], AnchoredFragment[B]]:
        """Split after the ``n`` oldest blocks.

        ``n`` is clamped to ``[0, length]``, as ``FT.split ((> n) .
        measureSize)`` does.

        Haskell: ``splitAt`` (AnchoredSeq.hs:289-297).
        """
        return self._split_index(min(max(n, 0), self.length()))

    def drop_newest(self, n: int) -> AnchoredFragment[B]:
        """Haskell: ``dropNewest`` (AnchoredSeq.hs:323-330)."""
        if n == 0:
            return self
        keep = min(max(self.length() - n, 0), self.length())
        return self._with(self._anchor, _take(self._root, keep))

    def take_oldest(self, n: int) -> AnchoredFragment[B]:
        """Haskell: ``takeOldest`` (AnchoredSeq.hs:334-339)."""
        length = self.length()
        if n == length:
            return self
        return self._with(self._anchor, _take(self._root, min(max(n, 0), length)))

    def drop_while_newest(self, pred: Callable[[B], bool]) -> AnchoredFragment[B]:
        """Haskell: ``dropWhileNewest`` (AnchoredSeq.hs:343-351)."""
        dropped = 0
        for b in _iter_newest_first(self._root):
            if not pred(b):  # type: ignore[arg-type]
                break
            dropped += 1
        return self.drop_newest(dropped)

    def take_while_oldest(self, pred: Callable[[B], bool]) -> AnchoredFragment[B]:
        """Haskell: ``takeWhileOldest`` (AnchoredSeq.hs:355-369)."""
        taken = 0
        for b in _iter_oldest_first(self._root):
            if not pred(b):  # type: ignore[arg-type]
                break
            taken += 1
        return self._with(self._anchor, _take(self._root, taken))

    def length(self) -> int:
        """Number of blocks (the anchor is not counted).

        Haskell: ``length`` (AnchoredSeq.hs:372-373).
        """
        root = self._root
        return 0 if root is None else root.size

    def null(self) -> bool:
        """Haskell: ``null`` (AnchoredSeq.hs:376-377)."""
        return self._root is None

    def __len__(self) -> int:
        return self.length()

    def __eq__(self, other: object) -> bool:
        """Same anchor and the same blocks in the same order.

        Haskell: the derived ``Eq`` of ``AnchoredSeq`` (AnchoredSeq.hs:93-97).
        There is no ``Ord`` and no hash, so fragments are unhashable.
        """
        if not isinstance(other, AnchoredFragment):
            return NotImplemented
        if self._anchor != other._anchor or self.length() != other.length():
            return False
        if self._root is other._root:
            return True
        return all(
            x == y
            for x, y in zip(
                _iter_oldest_first(self._root), _iter_oldest_first(other._root), strict=True
            )
        )

    __hash__ = None  # type: ignore[assignment]

    # -- updates ------------------------------------------------------------

    def add_block(self, b: B) -> AnchoredFragment[B]:
        """Append ``b`` as the new head (``:>``).

        Haskell: ``addBlock`` (AnchoredFragment.hs:357-359).
        """
        return self._with(self._anchor, _append(self._root, b, b.get_header_fields().slot))

    def rollback(self, p: PointOrOrigin) -> AnchoredFragment[B] | None:
        """Drop blocks until ``p`` is the head; ``None`` if ``p`` is out of bounds.

        Rolling back to the anchor point gives the empty fragment.

        Haskell: ``rollback`` (AnchoredFragment.hs:369-372), via
        ``AnchoredSeq.rollback`` (AnchoredSeq.hs:382-392).
        """
        k = _point_measure(p)
        a = self._anchor
        if _anchor_measure(a) == k and anchor_to_point(a) == p:
            return self._with(a, None)
        n = self._split_after_measure(
            k, lambda x: anchor_to_point(x) == p, lambda b: _block_point(b) == p
        )
        if n is None:
            return None
        return self._with(a, _take(self._root, n))

    def apply_chain_update(self, update: ChainUpdate[B]) -> AnchoredFragment[B] | None:
        """Haskell: ``applyChainUpdate`` (AnchoredFragment.hs:468-473)."""
        if isinstance(update, AddBlock):
            return self.add_block(update.block)
        return self.rollback(update.point)

    def apply_chain_updates(self, updates: Iterable[ChainUpdate[B]]) -> AnchoredFragment[B] | None:
        """Haskell: ``applyChainUpdates`` (AnchoredFragment.hs:475-480)."""
        c: AnchoredFragment[B] | None = self
        for u in updates:
            c = c.apply_chain_update(u)  # type: ignore[union-attr]
            if c is None:
                return None
        return c

    # -- point queries --------------------------------------------------------

    def point_on_fragment(self, p: PointOrOrigin) -> bool:
        """Is ``p`` the point of a block on the fragment? The anchor is ignored.

        Haskell: ``pointOnFragment`` (AnchoredFragment.hs:430-432).
        """
        return self._contains(_point_measure(p), lambda b: _block_point(b) == p)

    def within_fragment_bounds(self, p: PointOrOrigin) -> bool:
        """Is ``p`` the anchor point or the point of a block on the fragment?

        Haskell: ``withinFragmentBounds`` (AnchoredFragment.hs:452-457).
        """
        return self._within_bounds(
            _point_measure(p),
            lambda a: anchor_to_point(a) == p,
            lambda b: _block_point(b) == p,
        )

    def find_first_point(self, points: Iterable[PointOrOrigin]) -> PointOrOrigin | None:
        """The first of ``points`` within the fragment bounds.

        Haskell: ``findFirstPoint`` (AnchoredFragment.hs:461-466).
        """
        for p in points:
            if self.within_fragment_bounds(p):
                return p
        return None

    def successor_block(self, p: PointOrOrigin) -> B | None:
        """The block after ``p`` (the oldest block if ``p`` is the anchor point).

        Haskell: ``successorBlock`` (AnchoredFragment.hs:418-426).
        """
        if p == self.anchor_point():
            return None if self._root is None else self._block_at(0)
        split = self.split_after_point(p)
        if split is None or split[1].null():
            return None
        return split[1]._block_at(0)

    def select_points(self, offsets: Sequence[int]) -> list[PointOrOrigin]:
        """Points at increasing ``offsets`` from the head (offset ``length`` = anchor).

        Used to build chain-sync ``MsgFindIntersect``. The first offset beyond
        the anchor ends the list (``selectOffsets`` stops at the first
        ``length - offset < 0``). The offsets are applied as differences, as
        in Haskell, so a list that is not monotone gives what ``selectOffsets``
        gives (a decrease repeats the previous point), not ``selectPointsSpec``.

        Haskell: ``selectPoints`` (AnchoredFragment.hs:392-398), via
        ``AnchoredSeq.selectOffsets`` (AnchoredSeq.hs:670-688).
        """
        points: list[PointOrOrigin] = []
        remaining = self.length()  # length of the fragment ``go`` recurses on
        previous = 0
        for off in offsets:
            relative = off - previous  # zipWith (-) offsets (0:offsets)
            previous = off
            i = remaining - relative
            if i < 0:
                break
            remaining = min(i, remaining)  # splitAt clamps i to the length
            points.append(self._prefix_head_point(remaining))
        return points

    def is_prefix_of(self, other: AnchoredFragment[B]) -> bool:
        """Same anchor, and every block of ``self`` starts ``other``.

        Haskell: ``isPrefixOf`` (AnchoredSeq.hs:532-542).
        """
        if self._anchor != other._anchor:
            return False
        if self.length() > other.length():
            return False
        return all(
            x == y for x, y in zip(_iter_oldest_first(self._root), _iter_oldest_first(other._root))
        )

    # -- splitting and joining ------------------------------------------------

    def split_after_point(
        self, p: PointOrOrigin
    ) -> tuple[AnchoredFragment[B], AnchoredFragment[B]] | None:
        """Split after ``p``; ``None`` unless ``p`` is within the fragment bounds.

        Haskell: ``splitAfterPoint`` (AnchoredFragment.hs:498-508), via
        ``splitAfterMeasure`` (AnchoredSeq.hs:581-603).
        """
        n = self._split_after_measure(
            _point_measure(p),
            lambda a: anchor_to_point(a) == p,
            lambda b: _block_point(b) == p,
        )
        if n is None:
            return None
        if n == 0:
            # ``Just (Empty a, s)``: the fragment itself is the suffix.
            return self._with(self._anchor, None), self
        return self._split_index(n)

    def split_before_point(
        self, p: PointOrOrigin
    ) -> tuple[AnchoredFragment[B], AnchoredFragment[B]] | None:
        """Split before the block at ``p``; ``None`` unless ``p`` is on the fragment.

        Haskell: ``splitBeforePoint`` (AnchoredFragment.hs:522-532), via
        ``splitBeforeMeasure`` (AnchoredSeq.hs:621-641).
        """
        n = self._split_before_measure(_point_measure(p), lambda b: _block_point(b) == p)
        if n is None:
            return None
        return self._split_index(n)

    def split_at_slot(self, slot: SlotNo) -> tuple[AnchoredFragment[B], AnchoredFragment[B]]:
        """Blocks with slot ``< slot``, then blocks with slot ``>= slot``.

        Haskell: ``splitAtSlot`` (AnchoredFragment.hs:545-550), via
        ``splitAtMeasure`` (AnchoredSeq.hs:311-319).
        """
        return self._split_index(_find_split(self._root, lambda lo, hi, n: slot <= hi))

    def slice_range(self, start: PointOrOrigin, end: PointOrOrigin) -> AnchoredFragment[B] | None:
        """The blocks from ``start`` to ``end`` inclusive, both on the fragment.

        Haskell: ``sliceRange`` (AnchoredFragment.hs:556-567).
        """
        before = self.split_before_point(start)
        if before is None:
            return None
        after = before[1].split_after_point(end)
        if after is None:
            return None
        return after[0]

    def join(self, other: AnchoredFragment[B]) -> AnchoredFragment[B] | None:
        """Append ``other`` if its anchor point is this fragment's head point.

        Haskell: ``join`` (AnchoredFragment.hs:576-581), via
        ``AnchoredSeq.join`` (AnchoredSeq.hs:649-659).
        """
        if self.head_point() != anchor_to_point(other._anchor):
            return None
        return self._with(self._anchor, _join(self._root, other._root))

    def intersect(
        self, other: AnchoredFragment[B2]
    ) -> (
        tuple[AnchoredFragment[B], AnchoredFragment[B2], AnchoredFragment[B], AnchoredFragment[B2]]
        | None
    ):
        """The most recent intersection: ``(p1, p2, s1, s2)`` prefixes and suffixes.

        Haskell: ``intersect`` (AnchoredFragment.hs:656-717).
        """
        split = self.split_after_point(other.anchor_point())
        if split is not None:
            return _intersect_work(split, self, other)
        split2 = other.split_after_point(self.anchor_point())
        if split2 is not None:
            a2, a1, b2, b1 = _intersect_work(split2, other, self)
            return a1, a2, b1, b2  # type: ignore[return-value]
        return None

    def intersection_point(self, other: AnchoredFragment[B2]) -> PointOrOrigin | None:
        """Haskell: ``intersectionPoint`` (AnchoredFragment.hs:726-733)."""
        result = self.intersect(other)
        if result is None:
            return None
        return result[2].anchor_point()

    def anchor_newest(self, n: int) -> AnchoredFragment[B]:
        """Keep the ``n`` newest blocks, re-anchoring on the block before them.

        ``n`` is a ``Word64`` converted to ``Int`` with ``fromIntegral`` and
        ``len - n`` is ``Int`` arithmetic, so values of ``2^63`` and up wrap as
        in GHC (``2^64 - 1`` keeps nothing).

        Haskell: ``anchorNewest`` (AnchoredSeq.hs:502-525).
        """
        if not 0 <= n <= _M_TOP:
            raise ValueError(f"anchorNewest: {n} is not a Word64")
        to_drop = _wrap_int64(self.length() - _wrap_int64(n))
        if to_drop <= 0:
            return self
        # ``linearDrop`` (to_drop < 5) and ``snd . splitAt`` give the same value.
        n_drop = min(to_drop, self.length())
        return self._with(self._prefix_head_anchor(n_drop), _drop(self._root, n_drop))

    # -- mapping and filtering ------------------------------------------------

    def map_anchored_fragment(self, f: Callable[[B], B2]) -> AnchoredFragment[B2]:
        """Map over the blocks; ``f`` must preserve every block's point.

        Haskell: ``mapAnchoredFragment`` (AnchoredFragment.hs:739-744), which is
        ``bimap castAnchor`` and so rebuilds through ``fromOldestFirst``
        (AnchoredSeq.hs:459-470).
        """
        return AnchoredFragment(self._anchor, [f(b) for b in _iter_oldest_first(self._root)])  # type: ignore[arg-type]

    def filter(self, pred: Callable[[B], bool]) -> list[AnchoredFragment[B]]:
        """The maximal runs of consecutive blocks satisfying ``pred``.

        Haskell: ``filter`` (AnchoredSeq.hs:691-696).
        """
        return self.filter_with_stop(pred, lambda _b: False)

    def filter_with_stop(
        self, pred: Callable[[B], bool], stop: Callable[[B], bool]
    ) -> list[AnchoredFragment[B]]:
        """Like :meth:`filter`, but every block from the first ``stop`` block on is kept.

        ``stop`` is tested before ``pred`` on each block, as in Haskell.

        Haskell: ``filterWithStop`` (AnchoredSeq.hs:719-759) and
        ``applyFilterRange`` (AnchoredSeq.hs:781-789).
        """
        last = self.length() - 1
        ranges: list[tuple[int, int]] = []
        start = end = -1
        open_range = False
        stopped = False
        for i, b in enumerate(_iter_oldest_first(self._root)):
            if stop(b):  # type: ignore[arg-type]
                ranges.append((start if open_range else i, last))
                stopped = True
                break
            if pred(b):  # type: ignore[arg-type]
                if not open_range:
                    start = i
                    open_range = True
                end = i
            elif open_range:
                ranges.append((start, end))
                open_range = False
        if open_range and not stopped:
            ranges.append((start, end))
        return [self._apply_filter_range(lo, hi) for lo, hi in ranges]

    def _apply_filter_range(self, lo: int, hi: int) -> AnchoredFragment[B]:
        """Haskell: ``applyFilterRange`` (AnchoredSeq.hs:781-789)."""
        root = self._root
        return self._with(self._prefix_head_anchor(lo), _take(_drop(root, lo), hi - lo + 1))


def _intersect_work(
    split: tuple[AnchoredFragment[B], AnchoredFragment[B]],
    f1: AnchoredFragment[B],
    f2: AnchoredFragment[B2],
) -> tuple[AnchoredFragment[B], AnchoredFragment[B2], AnchoredFragment[B], AnchoredFragment[B2]]:
    """``work`` in ``intersect`` (AnchoredFragment.hs:685-717).

    ``split`` is ``(fp1, fs1)`` with ``join fp1 fs1 == Just f1`` and ``anchor
    fs1 == anchor f2``. The binary search compares the head points of the
    prefixes ``splitAt (lenFp1 + i) f1`` and ``splitAt i f2``; the prefixes
    themselves are only built for the answer.
    """
    fp1, fs1 = split
    len_fp1 = fp1.length()
    ub_max = min(f1.length() - len_fp1, f2.length())
    if f1._prefix_head_point(len_fp1 + ub_max) == f2._prefix_head_point(ub_max):
        p1, s1 = f1._split_index(len_fp1 + ub_max)
        p2, s2 = f2._split_index(ub_max)
        return p1, p2, s1, s2
    lb, ub = 0, ub_max
    # ``go lb res ub``: ``lb`` is the newest index known to match, ``ub`` the
    # oldest known to differ. (Haskell loops on ``lb + 1 == ub``; ``ub_max > 0``
    # here, because index 0 always matches: both prefixes end at f2's anchor.)
    while lb + 1 < ub:
        mid = (lb + ub) // 2
        if f1._prefix_head_point(len_fp1 + mid) == f2._prefix_head_point(mid):
            lb = mid
        else:
            ub = mid
    if lb == 0:
        # The initial ``res``: ``(fp1, Empty (anchor f2), fs1, f2)``.
        return fp1, f2._with(f2._anchor, None), fs1, f2
    p1, s1 = f1._split_index(len_fp1 + lb)
    p2, s2 = f2._split_index(lb)
    return p1, p2, s1, s2
