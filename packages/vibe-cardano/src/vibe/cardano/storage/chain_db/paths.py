"""Paths through the VolatileDB: candidates, iterator paths and reachability.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:8-26).

Chain selection uses this module to turn a newly added block into
:class:`~vibe.cardano.storage.chain_db.chain_diff.ChainDiff` candidates:

* :func:`is_reachable` walks the block's predecessors back through the
  VolatileDB until it meets the current chain, giving the diff from the
  **true** (most recent) intersection, however deep the fork;
* :func:`extend_with_successors` then extends that diff with every maximal
  chain of successors already in the VolatileDB (:func:`maximal_candidates`),
  so blocks that arrived before their predecessor are part of the
  candidate when the predecessor arrives, at any depth. This closes review
  finding CDB-08 (B2 and B3 arrive before B1: the candidate is B1, B2, B3).

ChainDB iterators use :func:`compute_path` (via :func:`compute_reverse_path`)
to find the VolatileDB part of a stream range.

Every function is generic over the two VolatileDB lookups Haskell passes in,
as plain callables taken from a consistent snapshot of the VolatileDB:

* ``succs_of`` is ``VolatileDB.filterByPredecessor``: a predecessor
  :data:`~vibe.cardano.network.block.ChainHash` to the set of hashes of its
  successors (``Callable[[ChainHash], frozenset[bytes]]``);
* ``lookup_block_info`` is ``VolatileDB.getBlockInfo``
  (:data:`LookupBlockInfo`): a hash to its
  :class:`~vibe.cardano.storage.volatile_db.api.BlockInfo`, or ``None``.

``HeaderHash`` is ``bytes``. Haskell's ``Set.toList`` returns successors in
ascending ``Ord`` order; for Cardano the hash is ``OneEraHash``, a newtype
over ``ShortByteString`` whose ``Ord`` is lexicographic on the bytes (as
``bytes`` compares), so the successors are visited in ``sorted`` order and the
candidates come out in Haskell's order. That order matters: chain selection
sorts the candidates stably.

Haskell's ``error`` on a broken invariant raises :class:`RuntimeError` with the
same message. Haskell's recursion becomes loops, so a k = 2160 path needs no
Python recursion.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
    anchor_is_genesis,
    anchor_to_block_no,
    anchor_to_hash,
    anchor_to_header_fields,
)
from vibe.cardano.network.block import (
    BlockHash,
    BlockNo,
    ChainHash,
    GenesisHash,
    HasHeader,
    HeaderFields,
    HeaderHash,
    Origin,
    PointOrOrigin,
    point_hash,
)
from vibe.cardano.storage.chain_db.chain_diff import ChainDiff, get_tip
from vibe.cardano.storage.chain_db.chain_diff import append as diff_append
from vibe.cardano.storage.immutable_db.api import (
    StreamFrom,
    StreamFromExclusive,
    StreamTo,
)
from vibe.cardano.storage.volatile_db.api import BlockInfo

__all__ = [
    "CompletelyInVolatileDB",
    "LookupBlockInfo",
    "NotInVolatileDB",
    "PartiallyInVolatileDB",
    "Path",
    "ReversePath",
    "ReversePathSnoc",
    "StoppedAt",
    "StoppedAtGenesis",
    "SuccsOf",
    "compute_path",
    "compute_reverse_path",
    "extend_with_successors",
    "header_fields_from_block_info",
    "is_reachable",
    "maximal_candidates",
]


# ---------------------------------------------------------------------------
# LookupBlockInfo
# ---------------------------------------------------------------------------

type LookupBlockInfo = Callable[[HeaderHash], BlockInfo | None]
"""The block info for a hash, ``None`` when the block is not in the VolatileDB.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.LookupBlockInfo`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:51-53).
"""

type SuccsOf = Callable[[ChainHash], Iterable[HeaderHash]]
"""``filterByPredecessor``: the hashes of the blocks whose predecessor is the argument.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.maximalCandidates`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:73-84),
first argument ``ChainHash blk -> Set (HeaderHash blk)``.
"""


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


def maximal_candidates(
    succs_of: SuccsOf, size_limit: int | None, b: PointOrOrigin
) -> list[tuple[HeaderHash, ...]]:
    """The maximal chains of successors after ``b``, as hash lists, oldest first.

    No candidate is a prefix of another: a chain stops only at a block with
    no successor. The first hash of each list is the block *after* ``b``, so
    a fragment built from it is anchored at ``b``. The lists come in
    depth-first order with the successors of each block in ascending hash
    order (``Set.toList``). ``size_limit`` (initial chain selection with the
    LoE enabled) keeps only the first ``size_limit`` hashes of each list and
    drops the lists that become empty; two candidates can then be equal, as
    in Haskell. No successor at all gives ``[]``: the chain ending at ``b``
    is then the only candidate, which the caller adds.

    PRECONDITION: ``b`` is in the VolatileDB (or is genesis).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.maximalCandidates`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:73-98).
    """
    out: list[tuple[HeaderHash, ...]] = []
    path: list[HeaderHash] = []
    # ``go`` as an explicit depth-first walk: one iterator of successors per
    # block on ``path`` (plus the root's), consumed in ascending hash order.
    stack = [iter(sorted(succs_of(point_hash(b))))]
    while stack:
        nxt = next(stack[-1], None)
        if nxt is None:
            stack.pop()
            if stack:
                path.pop()
            continue
        path.append(nxt)
        succs = sorted(succs_of(BlockHash(nxt)))
        if succs:
            stack.append(iter(succs))
        else:
            # ``[] -> [[]]``: a leaf ends one maximal candidate.
            out.append(tuple(path))
            path.pop()
    if size_limit is None:
        return out
    if not 0 <= size_limit < 1 << 64:
        raise ValueError(f"maximalCandidates: size limit {size_limit} is not a Word64")
    # ``mapMaybe (NE.nonEmpty . take (fromIntegral limit))``: ``fromIntegral``
    # wraps a Word64 of 2^63 or more to a negative Int, and ``take`` of a
    # non-positive count is empty.
    n = size_limit - (1 << 64) if size_limit >= 1 << 63 else size_limit
    return [c[:n] for c in out] if n > 0 else []


def extend_with_successors(
    succs_of: SuccsOf,
    lookup_block_info: LookupBlockInfo,
    diff: ChainDiff[HeaderFields],
) -> list[ChainDiff[HeaderFields]]:
    """Extend ``diff`` with every maximal chain of successors of its tip.

    No successors gives ``[diff]``. Otherwise only the extensions are
    returned (the original diff is not one of them), and only the longest
    ones, no intermediate prefixes. The result is never empty (Haskell's
    ``NonEmpty``).

    Raises :class:`RuntimeError` if a successor has no block info: the
    successor map is built from the VolatileDB, so that is a broken
    invariant (Haskell ``error``).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.extendWithSuccessors`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:110-134).
    """

    def lookup_header_fields(h: HeaderHash) -> HeaderFields:
        info = lookup_block_info(h)
        if info is None:
            raise RuntimeError("successor must in the VolatileDB")
        return header_fields_from_block_info(info)

    extensions = []
    for cand_hashes in maximal_candidates(succs_of, None, get_tip(diff)):
        extended = diff
        for h in cand_hashes:  # ``Foldable.foldl' Diff.append diff``
            extended = diff_append(extended, lookup_header_fields(h))
        extensions.append(extended)
    return extensions or [diff]


# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NotInVolatileDB:
    """The end point (``StreamToInclusive end``) is not in the VolatileDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.NotInVolatileDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:225-228),
    a constructor of ``Path``.
    """

    point: RealPoint


@dataclass(frozen=True, slots=True)
class CompletelyInVolatileDB:
    """The whole range is in the VolatileDB; ``points`` run oldest to newest.

    With ``StreamFromInclusive pt`` the first point is ``pt``; with
    ``StreamFromExclusive pt`` it is the block after ``pt``. The last point
    is the ``StreamToInclusive`` end.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.CompletelyInVolatileDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:229-239),
    a constructor of ``Path``.
    """

    points: tuple[RealPoint, ...]


@dataclass(frozen=True, slots=True)
class PartiallyInVolatileDB:
    """Only the newer part of the range is in the VolatileDB.

    ``predecessor`` is the hash of the predecessor of the first point, which
    is not in the VolatileDB (it may be in the ImmutableDB); ``points`` run
    oldest to newest and end at the ``StreamToInclusive`` end.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.PartiallyInVolatileDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:240-255),
    a constructor of ``Path``.
    """

    predecessor: HeaderHash
    points: tuple[RealPoint, ...]


type Path = NotInVolatileDB | CompletelyInVolatileDB | PartiallyInVolatileDB
"""A path through the VolatileDB from a ``StreamFrom`` to a ``StreamTo``.

The blocks of the points, oldest first, fit onto each other.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.Path`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:220-258).
"""


def _fields_to_real_point(flds: HeaderFields) -> RealPoint:
    """``fieldsToRealPoint`` in ``computePath`` (Paths.hs:164-166)."""
    return RealPoint(slot=flds.slot, hash=flds.hash)


def compute_path(
    lookup_block_info: LookupBlockInfo, from_: StreamFrom, to: StreamTo
) -> Path | None:
    """Walk back through the VolatileDB from ``to`` to ``from_``.

    ``None`` when the range is invalid: the walk reached genesis although
    ``from_`` is not ``StreamFromExclusive`` genesis.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.computePath`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:148-218).
    """
    end_pt = to.point
    vol_path = compute_reverse_path(lookup_block_info, end_pt.hash)
    if vol_path is None:
        return NotInVolatileDB(end_pt)

    from_genesis = isinstance(from_, StreamFromExclusive) and isinstance(from_.point, Origin)
    # The accumulator is built newest first and reversed on return (Haskell
    # prepends while walking backwards, so its list is oldest first).
    acc: list[RealPoint] = []

    def done(points: list[RealPoint]) -> tuple[RealPoint, ...]:
        return tuple(reversed(points))

    while True:
        if isinstance(vol_path, StoppedAtGenesis):
            if from_genesis:
                return CompletelyInVolatileDB(done(acc))
            # Not streaming from genesis, so the range must be invalid.
            return None
        if isinstance(vol_path, StoppedAt):
            h = vol_path.hash
            if from_genesis:
                return PartiallyInVolatileDB(h, done(acc))
            if isinstance(from_, StreamFromExclusive):
                if h == from_.point.hash:  # type: ignore[union-attr]
                    return CompletelyInVolatileDB(done(acc))
                return PartiallyInVolatileDB(h, done(acc))
            return PartiallyInVolatileDB(h, done(acc))  # StreamFromInclusive
        # ``volPath' ::> (flds, _isEBB)``
        flds = vol_path.fields
        if from_genesis:
            acc.append(_fields_to_real_point(flds))
        elif isinstance(from_, StreamFromExclusive):
            if flds.hash == from_.point.hash:  # type: ignore[union-attr]
                return CompletelyInVolatileDB(done(acc))
            acc.append(_fields_to_real_point(flds))
        else:  # StreamFromInclusive
            pt = _fields_to_real_point(flds)
            acc.append(pt)
            if pt == from_.point:
                return CompletelyInVolatileDB(done(acc))
        vol_path = vol_path.prefix


# ---------------------------------------------------------------------------
# Reverse path
# ---------------------------------------------------------------------------


def header_fields_from_block_info(info: BlockInfo) -> HeaderFields:
    """The header fields recorded in a VolatileDB ``BlockInfo``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.headerFieldsFromBlockInfo`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:264-270).
    """
    return HeaderFields(slot=info.slot_no, block_no=info.block_no, hash=info.hash)


class StoppedAtGenesis:
    """The reverse path reached genesis. A singleton.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.StoppedAtGenesis`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:274-276),
    a constructor of ``ReversePath``.
    """

    __slots__ = ()
    _instance: StoppedAtGenesis | None = None

    def __new__(cls) -> StoppedAtGenesis:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "StoppedAtGenesis"


@dataclass(frozen=True, slots=True)
class StoppedAt:
    """The reverse path left the VolatileDB: ``hash`` is the missing predecessor.

    The predecessor of the oldest block on the path is not in the VolatileDB
    (missing, or old and garbage-collected). ``block_no`` is its predicted
    block number: the oldest block's minus one, or the same number when the
    oldest block is an EBB (an EBB shares its predecessor's number).

    The field is lazy, as in Haskell (``StoppedAt (HeaderHash blk) BlockNo``
    has no bang and the package does not enable ``StrictData``): the
    instance keeps the oldest block's number and ``IsEBB``, and
    ``block_no`` applies ``prevBlockNo`` when it is read. Reading it for a
    non-EBB with block number 0 raises ``prevBlockNo``'s
    ``"precondition violated"``; a caller that never reads it (``computePath``,
    which binds it as ``_bno``) never raises.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.StoppedAt`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:277-300),
    a constructor of ``ReversePath``.
    """

    hash: HeaderHash
    last_block_no: BlockNo
    """Block number of the oldest block on the path (the successor of ``hash``)."""
    last_is_ebb: bool
    """Whether the oldest block on the path is an EBB."""

    @property
    def block_no(self) -> BlockNo:
        """The predicted block number of ``hash``: ``prevBlockNo lastBlockNo lastIsEBB``."""
        return _prev_block_no(self.last_block_no, self.last_is_ebb)


class ReversePathSnoc:
    """``prefix ::> (fields, is_ebb)``: the block ``fields`` is in the VolatileDB.

    ``fields`` is the newest block of this path and ``prefix`` the path of its
    predecessors. As in Haskell the spine is lazy: ``prefix`` is looked up in
    the VolatileDB the first time it is read, and then kept, so a walk forces
    only as many lookups as it needs.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.ReversePath`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:274-307),
    the constructor ``::>`` (lines 301-307).
    """

    __slots__ = ("_prefix", "_rest", "fields", "is_ebb")

    fields: HeaderFields
    is_ebb: bool

    def __init__(
        self, rest: Callable[[], ReversePath], fields: HeaderFields, is_ebb: bool
    ) -> None:
        """``rest`` computes the prefix; it is called at most once."""
        self.fields = fields
        self.is_ebb = is_ebb
        self._rest: Callable[[], ReversePath] | None = rest
        self._prefix: ReversePath | None = None

    @property
    def prefix(self) -> ReversePath:
        """The path of the predecessors (forced on first access)."""
        if self._rest is not None:
            self._prefix = self._rest()
            self._rest = None
        return self._prefix  # type: ignore[return-value]

    def __repr__(self) -> str:
        return f"ReversePathSnoc(fields={self.fields!r}, is_ebb={self.is_ebb})"


type ReversePath = StoppedAtGenesis | StoppedAt | ReversePathSnoc
"""A path backwards from a VolatileDB block to genesis or out of the VolatileDB.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.ReversePath`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:272-307).
"""


def _prev_block_no(bno: BlockNo, is_ebb: bool) -> BlockNo:
    """``prevBlockNo`` in ``computeReversePath`` (Paths.hs:358-362)."""
    if is_ebb:
        return bno
    if bno == 0:
        raise RuntimeError("precondition violated")
    return bno - 1


def compute_reverse_path(
    lookup_block_info: LookupBlockInfo, end_hash: HeaderHash
) -> ReversePath | None:
    """The lazy reverse path that ends with ``end_hash``; ``None`` if it is not in the VolatileDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.computeReversePath`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:311-362).
    """

    def snoc(info: BlockInfo) -> ReversePathSnoc:
        return ReversePathSnoc(
            lambda: go(info.prev_hash, info.block_no, info.is_ebb),
            header_fields_from_block_info(info),
            info.is_ebb,
        )

    def go(predecessor: ChainHash, last_block_no: BlockNo, last_is_ebb: bool) -> ReversePath:
        if isinstance(predecessor, GenesisHash):
            return StoppedAtGenesis()
        info = lookup_block_info(predecessor.hash)
        if info is None:
            return StoppedAt(predecessor.hash, last_block_no, last_is_ebb)
        return snoc(info)

    info = lookup_block_info(end_hash)
    if info is None:
        return None
    return snoc(info)


# ---------------------------------------------------------------------------
# Reachability
# ---------------------------------------------------------------------------


def _ebb_aware_compare(
    hdr_block_no: BlockNo, hdr_is_ebb: bool, pt_block_no: BlockNo, pt_is_ebb: bool
) -> int:
    """``ebbAwareCompare`` (Paths.hs:475-482): block number, then an EBB after a regular block."""
    if hdr_block_no != pt_block_no:
        return -1 if hdr_block_no < pt_block_no else 1
    if hdr_is_ebb and not pt_is_ebb:
        return 1
    if pt_is_ebb and not hdr_is_ebb:
        return -1
    return 0


def is_reachable[H: HasHeader](
    lookup_block_info: LookupBlockInfo,
    chain: AnchoredFragment[H],
    b: RealPoint,
    *,
    header_to_is_ebb: Callable[[H], bool],
) -> ChainDiff[HeaderFields] | None:
    """Connect ``b`` to ``chain`` by chasing predecessors through the VolatileDB.

    On success the result is a :class:`ChainDiff`: the number of blocks to
    roll ``chain`` back to the most recent intersection, and a fragment
    anchored there with the header fields of the blocks that lead to ``b``
    (``b`` is the last one when the suffix is not empty). The rollback is at
    most ``chain``'s length; the suffix may be shorter than the rollback (a
    fork shorter than ``chain``). A rollback of 0 with an empty suffix means
    ``b`` is ``chain``'s tip. ``None`` when ``b`` is not in the VolatileDB or
    does not connect to ``chain``.

    ``header_to_is_ebb`` is ``headerToIsEBB`` (Haskell's ``GetHeader blk``
    constraint): EBBs share their predecessor's block number, so the walk
    orders an EBB after a regular block of the same number.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Paths.isReachable`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Paths.hs:393-482).
    """
    path = compute_reverse_path(lookup_block_info, b.hash)
    if path is None:
        # Block not in the VolatileDB, so it's unreachable.
        return None

    rollback = 0
    # The suffix accumulator, newest first (Haskell prepends to an
    # oldest-first list while walking backwards).
    acc: list[HeaderFields] = []

    def found(anchor: Any) -> ChainDiff[HeaderFields]:
        return ChainDiff(rollback, AnchoredFragment.from_newest_first(anchor, acc))

    # ``go chain path rollback acc``: ``chain`` shrinks from the newest end
    # (the ``chain' AF.:> hdr`` pattern is ``head`` and ``drop_newest(1)``).
    while True:
        if chain.null():
            anchor = chain.anchor
            if isinstance(path, StoppedAt):
                # ``AF.anchorToBlockNo anchor == NotOrigin bno``: a genesis
                # anchor is ``Origin``, which differs from ``NotOrigin bno``
                # without forcing the lazy ``bno``.
                anchor_bno = anchor_to_block_no(anchor)
                if (
                    not isinstance(anchor_bno, Origin)
                    and anchor_bno == path.block_no
                    and anchor_to_hash(anchor) == BlockHash(path.hash)
                ):
                    return found(anchor)
                return None
            if isinstance(path, ReversePathSnoc):
                flds = path.fields
                if anchor_to_header_fields(anchor) == flds:
                    return found(anchor)
                bno = anchor_to_block_no(anchor)
                if not isinstance(bno, Origin) and bno > flds.block_no:
                    return None
                acc.append(flds)
                path = path.prefix
                continue
            # ``(_, StoppedAtGenesis)`` with an empty chain.
            if anchor_is_genesis(anchor):
                return found(ANCHOR_GENESIS)
            return None

        hdr: H = chain.head()  # type: ignore[assignment]
        hdr_fields = hdr.get_header_fields()
        if isinstance(path, StoppedAt):
            if hdr_fields.block_no == path.block_no and hdr_fields.hash == path.hash:
                return found(anchor_from_block(hdr))
            if hdr_fields.block_no < path.block_no:
                return None
            chain = chain.drop_newest(1)
            rollback += 1
            continue
        if isinstance(path, StoppedAtGenesis):
            if anchor_is_genesis(chain.anchor):
                rollback += chain.length()
                return found(ANCHOR_GENESIS)
            return None
        flds = path.fields
        order = _ebb_aware_compare(
            hdr_fields.block_no, header_to_is_ebb(hdr), flds.block_no, path.is_ebb
        )
        if order < 0:
            # Drop from the path.
            acc.append(flds)
            path = path.prefix
        elif order > 0:
            # Drop from the current chain fragment.
            chain = chain.drop_newest(1)
            rollback += 1
        elif hdr_fields.hash == flds.hash:
            # Found a match.
            return found(anchor_from_block(hdr))
        else:
            # Different hashes, drop both.
            acc.append(flds)
            chain = chain.drop_newest(1)
            path = path.prefix
            rollback += 1
