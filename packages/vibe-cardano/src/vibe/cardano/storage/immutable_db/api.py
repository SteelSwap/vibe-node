"""ImmutableDB API: the append-only store of blocks older than ``k``.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.API``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/API.hs, cited below as ``API.hs``),
plus the parts of ``Ouroboros.Consensus.Storage.Common`` (``Common.hs``, same
directory one level up) that the API exposes: ``BlockComponent``,
``StreamFrom`` and ``StreamTo``. The implementation (chunk files, primary and
secondary indices, validation, iterators) fills in M7.2.1-M7.2.4 under
``vibe.cardano.storage.immutable_db``.

Python shape (recorded in ``docs/specs/gaps/storage.md``):

* The ``m``/``STM m`` actions are synchronous, thread-safe methods. A Haskell
  ``STM`` getter (``getTip_``) is a method that returns a consistent snapshot.
* ``Either e a`` results return ``e | a`` (``MissingBlock``, ``SeekBlockError``);
  thrown errors are the exceptions below.
* ``WithOrigin a`` is ``Origin | a`` with :data:`~vibe.cardano.network.block.ORIGIN`,
  as in the network contract.
* ``stream`` takes no ``ResourceRegistry``: the caller owns the iterator and
  must call :meth:`Iterator.close` (iterators also close when exhausted).
* ``PrettyCallStack`` fields are dropped; Python tracebacks replace them.

Points and anchors come from the network contract (plan §2.3 #6):
Haskell ``Point blk`` is :data:`~vibe.cardano.network.block.PointOrOrigin` and
``AnchoredFragment.Anchor blk`` is
:data:`~vibe.cardano.network.anchored_fragment.AnchorOrGenesis`. Haskell
``RealPoint blk`` (a slot and a hash, never genesis) is
:class:`~vibe.cardano.consensus.block.real_point.RealPoint`, a type of its own;
``realPointToPoint`` and ``pointToWithOriginRealPoint`` convert between the two.
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from collections.abc import Iterator as PyIterator
from contextlib import contextmanager
from dataclasses import dataclass, fields
from typing import Any, Protocol, runtime_checkable

from vibe.cardano.consensus.block.real_point import (
    RealPoint,
    point_to_with_origin_real_point,
    real_point_to_point,
)
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor, AnchorOrGenesis
from vibe.cardano.network.block import ORIGIN, HasHeader, Origin, Point, PointOrOrigin, SlotNo

__haskell_api__ = "Ouroboros.Consensus.Storage.ImmutableDB.API"

__all__ = [
    "AppendBlockNotNewerThanTipError",
    "ApiMisuse",
    "BinaryBlockInfo",
    "BlockComponent",
    "BlockComponentSpec",
    "ChecksumMismatchError",
    "ClosedDBError",
    "CompareTip",
    "CorruptBlockError",
    "EmptySlot",
    "FileSystemError",
    "GetApply",
    "GetHeader",
    "GetPure",
    "HeaderWithEBB",
    "ImmutableDB",
    "ImmutableDBError",
    "InvalidFileError",
    "InvalidIteratorRangeError",
    "Iterator",
    "IteratorExhausted",
    "IteratorResult",
    "MissingBlock",
    "MissingBlockError",
    "MissingFileError",
    "NewerThanTip",
    "OpenDBError",
    "ParseError",
    "SecondaryOffset",
    "SeekBlockError",
    "StreamFrom",
    "StreamFromExclusive",
    "StreamFromInclusive",
    "StreamTo",
    "StreamToInclusive",
    "Tip",
    "TrailingDataError",
    "UnexpectedFailure",
    "WrongHash",
    "block_to_tip",
    "get_known_block_component",
    "get_tip_anchor",
    "get_tip_point",
    "get_tip_slot",
    "has_block",
    "header_to_tip",
    "iterator_to_list",
    "missing_block_point",
    "stream_after_known_point",
    "stream_after_point",
    "stream_all",
    "tip_to_anchor",
    "tip_to_point",
    "tip_to_real_point",
    "traverse_iterator",
    "tuple_component",
    "valid_bounds",
    "with_db",
]

type SecondaryOffset = int
"""An offset in a secondary index file, a ``Word32``.

Haskell: ``SecondaryOffset`` (API.hs:88-92).
"""


# ---------------------------------------------------------------------------
# Block components and stream bounds (Ouroboros.Consensus.Storage.Common)
# ---------------------------------------------------------------------------


class BlockComponent(enum.Enum):
    """Which part of a block to read: the leaf constructors of the GADT.

    ``GetPure`` and ``GetApply`` (the ``Applicative`` constructors) are the
    classes :class:`GetPure` and :class:`GetApply`.

    Haskell: ``Ouroboros.Consensus.Storage.Common.BlockComponent``
    (Common.hs:147-168).
    """

    GET_VERIFIED_BLOCK = "GetVerifiedBlock"
    GET_BLOCK = "GetBlock"
    GET_RAW_BLOCK = "GetRawBlock"
    GET_HEADER = "GetHeader"
    GET_RAW_HEADER = "GetRawHeader"
    GET_HASH = "GetHash"
    GET_SLOT = "GetSlot"
    GET_IS_EBB = "GetIsEBB"
    GET_BLOCK_SIZE = "GetBlockSize"
    GET_HEADER_SIZE = "GetHeaderSize"
    GET_NESTED_CTXT = "GetNestedCtxt"


@dataclass(frozen=True, slots=True)
class GetPure:
    """A constant component: ``pure a`` (Common.hs:162-164)."""

    value: Any


@dataclass(frozen=True, slots=True)
class GetApply:
    """``f <*> a`` over components: apply the result of ``fn`` to that of ``arg``
    (Common.hs:165-168).
    """

    fn: BlockComponentSpec
    arg: BlockComponentSpec


type BlockComponentSpec = BlockComponent | GetPure | GetApply


def tuple_component(*components: BlockComponentSpec) -> BlockComponentSpec:
    """Several components read in one lookup, returned as a tuple in order:
    Haskell's applicative composition ``(,,) <$> a <*> b <*> c``, that is
    ``GetApply`` over ``GetPure`` of a curried tuple constructor.
    """

    def curried(n: int, acc: tuple[Any, ...]) -> Any:
        if n == 0:
            return acc
        return lambda x: curried(n - 1, (*acc, x))

    spec: BlockComponentSpec = GetPure(curried(len(components), ()))
    for c in components:
        spec = GetApply(spec, c)
    return spec


@dataclass(frozen=True, slots=True)
class BinaryBlockInfo:
    """Where the header sits in a block's disk encoding: the bytes
    ``[header_offset, header_offset + header_size)`` are the header. Both are
    ``Word16``.

    Haskell: ``Ouroboros.Consensus.Storage.Common.BinaryBlockInfo``
    (Common.hs:76-90).
    """

    header_offset: int
    header_size: int


@runtime_checkable
class HeaderWithEBB(HasHeader, Protocol):
    """A header :func:`header_to_tip` can read: its header fields, and the
    epoch if it is an epoch boundary block.

    Haskell: ``HasHeader (Header blk)`` and the ``headerIsEBB`` method of
    ``GetHeader blk`` (vendor/ouroboros-consensus/ouroboros-consensus/src/
    ouroboros-consensus/Ouroboros/Consensus/Block/Abstract.hs:162-176).
    """

    def header_is_ebb(self) -> int | None:
        """The EBB's epoch, or ``None`` for a regular block (``headerIsEBB``)."""
        ...


@runtime_checkable
class GetHeader[Hdr](Protocol):
    """A block with a header: the ``getHeader`` method of ``GetHeader blk``
    (Block/Abstract.hs:162-163).
    """

    def get_header(self) -> Hdr:
        """``getHeader``."""
        ...


@dataclass(frozen=True, slots=True)
class StreamFromInclusive:
    """Lower bound including ``point`` (Common.hs:106-110)."""

    point: RealPoint


@dataclass(frozen=True, slots=True)
class StreamFromExclusive:
    """Lower bound excluding ``point``; use ``ORIGIN`` (the genesis point) to
    stream from the start (Common.hs:106-110).
    """

    point: PointOrOrigin


type StreamFrom = StreamFromInclusive | StreamFromExclusive
"""Haskell: ``Ouroboros.Consensus.Storage.Common.StreamFrom`` (Common.hs:106-110)."""


@dataclass(frozen=True, slots=True)
class StreamToInclusive:
    """Upper bound including ``point``.

    Haskell: ``Ouroboros.Consensus.Storage.Common.StreamTo`` (Common.hs:112-115).
    """

    point: RealPoint


type StreamTo = StreamToInclusive


def valid_bounds(start: StreamFrom, end: StreamTo) -> bool:
    """Whether the bounds make sense, without looking at the DB.

    The start must not be after the end by slot. An exclusive start may share
    its slot with the end (an EBB and the regular block after it share a
    slot) but must not be the end block itself; streaming exclusively from
    genesis is always valid. Telling the EBB of a slot from its regular block
    takes the DB, so :func:`~.iterator.stream_impl` checks that case.

    Haskell: ``Ouroboros.Consensus.Storage.Common.validBounds`` (Common.hs:126-137).
    """
    sto, hto = end.point.slot, end.point.hash
    match start:
        case StreamFromExclusive(point=Origin()):
            return True
        case StreamFromExclusive(point=Point(slot=sfrom, hash=hfrom)):
            return hfrom != hto and sfrom <= sto
        case StreamFromInclusive(point=RealPoint(slot=sfrom)):
            return sfrom <= sto
    raise TypeError(f"not a StreamFrom: {start!r}")


# ---------------------------------------------------------------------------
# Tip
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Tip:
    """The tip of the ImmutableDB: always a filled slot or a present EBB.

    Haskell: ``Tip`` (API.hs:276-281): ``tipSlotNo``, ``tipIsEBB``,
    ``tipBlockNo``, ``tipHash``. ``IsEBB`` is a ``bool``.
    """

    slot_no: int
    is_ebb: bool
    block_no: int
    hash: bytes


@dataclass(frozen=True, slots=True)
class CompareTip:
    """Orders tips by slot, then EBB before the regular block in that slot;
    the other fields are ignored.

    Haskell: ``newtype CompareTip`` and its ``Ord`` instance (API.hs:316-334).
    """

    get_compare_tip: Tip

    def _key(self) -> tuple[int, int]:
        return (self.get_compare_tip.slot_no, 0 if self.get_compare_tip.is_ebb else 1)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, CompareTip):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __lt__(self, other: CompareTip) -> bool:
        return self._key() < other._key()

    def __le__(self, other: CompareTip) -> bool:
        return self._key() <= other._key()

    def __gt__(self, other: CompareTip) -> bool:
        return self._key() > other._key()

    def __ge__(self, other: CompareTip) -> bool:
        return self._key() >= other._key()


def tip_to_real_point(tip: Tip) -> RealPoint:
    """Haskell: ``tipToRealPoint`` (API.hs:289-290)."""
    return RealPoint(tip.slot_no, tip.hash)


def tip_to_point(tip: Tip | Origin) -> PointOrOrigin:
    """``ORIGIN`` maps to the genesis point. Haskell: ``tipToPoint`` (API.hs:292-295)."""
    if isinstance(tip, Origin):
        return ORIGIN
    return real_point_to_point(tip_to_real_point(tip))


def tip_to_anchor(tip: Tip | Origin) -> AnchorOrGenesis:
    """``ORIGIN`` maps to ``AnchorGenesis``. Haskell: ``tipToAnchor`` (API.hs:297-302)."""
    if isinstance(tip, Origin):
        return ANCHOR_GENESIS
    return Anchor(slot=tip.slot_no, hash=tip.hash, block_no=tip.block_no)


def header_to_tip(header: HeaderWithEBB) -> Tip:
    """Haskell: ``headerToTip`` (API.hs:304-311), ``headerToIsEBB``
    (Block/Abstract.hs:175-176).
    """
    f = header.get_header_fields()
    return Tip(
        slot_no=f.slot,
        is_ebb=header.header_is_ebb() is not None,
        block_no=f.block_no,
        hash=f.hash,
    )


def block_to_tip(block: GetHeader[HeaderWithEBB]) -> Tip:
    """``headerToTip . getHeader``. Haskell: ``blockToTip`` (API.hs:313-314)."""
    return header_to_tip(block.get_header())


class SeekBlockError(enum.Enum):
    """Why :meth:`ImmutableDB.get_block_at_or_after_point` found nothing.

    Haskell: ``SeekBlockError`` (API.hs:337-342).
    """

    TARGET_NEWER_THAN_TIP = "TargetNewerThanTip"
    TIP_IS_ORIGIN = "TipIsOrigin"


# ---------------------------------------------------------------------------
# Missing blocks (returned, not thrown)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EmptySlot:
    """No block in the point's slot. Haskell: ``MissingBlock.EmptySlot`` (API.hs:437-445).

    ``offsets`` is ``Maybe (StrictSeq SecondaryOffset)``: the offsets known for
    the current (cached) chunk.
    """

    point: RealPoint
    chunk_no: int
    relative_slots: tuple[int, ...]
    offsets: tuple[SecondaryOffset, ...] | None


@dataclass(frozen=True, slots=True)
class WrongHash:
    """The slot holds blocks with other hashes (non-empty).

    Haskell: ``MissingBlock.WrongHash`` (API.hs:446-449).
    """

    point: RealPoint
    hashes: tuple[bytes, ...]


@dataclass(frozen=True, slots=True)
class NewerThanTip:
    """The point's slot is after the tip. Haskell: ``MissingBlock.NewerThanTip`` (API.hs:450-452)."""

    point: RealPoint
    tip: PointOrOrigin


type MissingBlock = EmptySlot | WrongHash | NewerThanTip
"""Haskell: ``MissingBlock`` (API.hs:435-453)."""


def missing_block_point(missing: MissingBlock) -> RealPoint:
    """The point that was looked up. Haskell: ``missingBlockPoint`` (API.hs:455-459)."""
    return missing.point


# ---------------------------------------------------------------------------
# Errors (thrown)
# ---------------------------------------------------------------------------


class ImmutableDBError(Exception):
    """Haskell: ``ImmutableDBError`` (API.hs:349-368)."""

    def __post_init__(self) -> None:
        Exception.__init__(self, *(getattr(self, f.name) for f in fields(self)))  # type: ignore[arg-type]


class ApiMisuse(ImmutableDBError):
    """Incorrect use of the DB, a bug in the caller. Haskell: ``ApiMisuse`` (API.hs:370-385)."""


@dataclass(eq=False)
class AppendBlockNotNewerThanTipError(ApiMisuse):
    """The appended block's slot is not newer than the tip (API.hs:376)."""

    new_block: RealPoint
    tip: PointOrOrigin


@dataclass(eq=False)
class InvalidIteratorRangeError(ApiMisuse):
    """``start`` comes after ``end`` (API.hs:379)."""

    start: StreamFrom
    end: StreamTo


class ClosedDBError(ApiMisuse):
    """Operation on a closed DB (API.hs:382)."""


class OpenDBError(ApiMisuse):
    """Operation that needs a closed DB on an open one (API.hs:385)."""


class UnexpectedFailure(ImmutableDBError):
    """Something went wrong below the API; the DB closes and the next start
    runs full validation. Haskell: ``UnexpectedFailure`` (API.hs:394-424).
    """


@dataclass(eq=False)
class FileSystemError(UnexpectedFailure):
    """An ``FsError`` from the file system (API.hs:396)."""

    fs_error: Exception


@dataclass(eq=False)
class InvalidFileError(UnexpectedFailure):
    """A chunk or index file failed validation (API.hs:399)."""

    path: object
    reason: str


@dataclass(eq=False)
class MissingFileError(UnexpectedFailure):
    """A chunk or index file is missing (API.hs:401)."""

    path: object


@dataclass(eq=False)
class ChecksumMismatchError(UnexpectedFailure):
    """CRC32 mismatch reading a block: expected, then actual (API.hs:405)."""

    point: RealPoint
    expected: int
    actual: int
    path: object


@dataclass(eq=False)
class ParseError(UnexpectedFailure):
    """A block failed to decode (API.hs:407)."""

    path: object
    point: RealPoint
    error: Exception


@dataclass(eq=False)
class TrailingDataError(UnexpectedFailure):
    """Bytes left over after decoding a block (API.hs:409)."""

    path: object
    point: RealPoint
    trailing: bytes


@dataclass(eq=False)
class MissingBlockError(UnexpectedFailure):
    """A block known to be in the DB was not found (API.hs:414)."""

    missing: MissingBlock


@dataclass(eq=False)
class CorruptBlockError(UnexpectedFailure):
    """A block failed the integrity check for ``GET_VERIFIED_BLOCK`` (API.hs:424)."""

    point: RealPoint


# ---------------------------------------------------------------------------
# Iterator
# ---------------------------------------------------------------------------


class IteratorExhausted(enum.Enum):
    """The ``IteratorExhausted`` constructor of ``IteratorResult`` (API.hs:243-246)."""

    ITERATOR_EXHAUSTED = "IteratorExhausted"


@dataclass(frozen=True, slots=True)
class IteratorResult[B]:
    """The ``IteratorResult b`` constructor of ``IteratorResult`` (API.hs:243-246)."""

    value: B


class Iterator[B](Protocol):
    """A handle streaming block components in order.

    Haskell: ``Iterator`` record (API.hs:203-224): ``iteratorNext``,
    ``iteratorHasNext``, ``iteratorClose``.
    """

    def next(self) -> IteratorResult[B] | IteratorExhausted:
        """Return the next component and advance; closes itself when exhausted.

        Raises :class:`ClosedDBError` if the DB is closed.
        """
        ...

    def has_next(self) -> RealPoint | None:
        """The point of the next block, or ``None``. Idempotent."""
        ...

    def close(self) -> None:
        """Release the iterator's handles. Idempotent."""
        ...


def iterator_to_list[B](it: Iterator[B]) -> list[B]:
    """Step until exhausted and return every result in order (the iterator
    closes itself when exhausted).

    Haskell: ``iteratorToList`` (API.hs:251-260).
    """
    out: list[B] = []
    while True:
        step = it.next()
        if isinstance(step, IteratorExhausted):
            return out
        out.append(step.value)


class _TraversedIterator[B, C]:
    """``it`` with ``f`` applied to each result when :meth:`next` runs.

    Haskell: the record built by ``traverseIterator`` (API.hs:230-240).
    """

    __slots__ = ("_f", "_it")

    def __init__(self, f: Callable[[B], C], it: Iterator[B]) -> None:
        self._f = f
        self._it = it

    def next(self) -> IteratorResult[C] | IteratorExhausted:
        step = self._it.next()
        if isinstance(step, IteratorExhausted):
            return step
        return IteratorResult(self._f(step.value))

    def has_next(self) -> RealPoint | None:
        return self._it.has_next()

    def close(self) -> None:
        self._it.close()


def traverse_iterator[B, C](f: Callable[[B], C], it: Iterator[B]) -> Iterator[C]:
    """``it`` with ``f`` run on each result inside ``next``; ``has_next`` and
    ``close`` are ``it``'s.

    Haskell: ``traverseIterator`` (API.hs:230-240).
    """
    return _TraversedIterator(f, it)


class _EmptyIterator:
    """An iterator that is exhausted from the start.

    Haskell: ``emptyIterator`` (API.hs:262-269), not exported.
    """

    __slots__ = ()

    def next(self) -> IteratorExhausted:
        return IteratorExhausted.ITERATOR_EXHAUSTED

    def has_next(self) -> None:
        return None

    def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


class ImmutableDB[Blk](Protocol):
    """The ImmutableDB record.

    Blocks are stored by slot; lookups use a ``RealPoint`` so an EBB and the
    regular block sharing its slot can be told apart. Append-only: a block
    must be in a later slot than the tip (or be the regular block after an EBB
    in the same slot).

    Haskell: ``ImmutableDB`` record (API.hs:117-194): ``closeDB_``,
    ``getTip_``, ``getBlockComponent_``, ``appendBlock_``, ``stream_``,
    ``getBlockAtOrAfterPoint_``. The wrappers at API.hs:467-509 are these
    methods.
    """

    def close_db(self) -> None:
        """Close the DB. Idempotent."""
        ...

    def get_tip(self) -> Tip | Origin:
        """The tip, or ``ORIGIN`` for an empty DB. Raises :class:`ClosedDBError`."""
        ...

    def get_block_component(
        self, component: BlockComponentSpec, point: RealPoint
    ) -> Any | MissingBlock:
        """Read ``component`` of the block at ``point`` or say why it is missing.

        Raises :class:`ClosedDBError`.
        """
        ...

    def append_block(self, block: Blk) -> None:
        """Append ``block``. Raises :class:`AppendBlockNotNewerThanTipError`
        or :class:`ClosedDBError`.
        """
        ...

    def stream(
        self, component: BlockComponentSpec, start: StreamFrom, end: StreamTo
    ) -> Iterator[Any] | MissingBlock:
        """Iterator over ``[start, end]``, or the missing bound.

        Raises :class:`InvalidIteratorRangeError` if ``start`` is after ``end``,
        and :class:`ClosedDBError`.
        """
        ...

    def get_block_at_or_after_point(self, point: RealPoint) -> RealPoint | SeekBlockError:
        """The block at ``point``'s slot, else the next filled slot (the EBB
        first if both share a slot).
        """
        ...


# ---------------------------------------------------------------------------
# Derived functionality (API.hs:511-620)
# ---------------------------------------------------------------------------


@contextmanager
def with_db[Blk](open_db: Callable[[], ImmutableDB[Blk]]) -> PyIterator[ImmutableDB[Blk]]:
    """Open with ``open_db``, yield the DB, close it on exit (also on error).

    Haskell: ``withDB`` (API.hs:518-525), a ``bracket``.
    """
    db = open_db()
    try:
        yield db
    finally:
        db.close_db()


def get_known_block_component[Blk](
    db: ImmutableDB[Blk], component: BlockComponentSpec, point: RealPoint
) -> Any:
    """Like ``get_block_component`` but raises :class:`MissingBlockError`.

    Haskell: ``getKnownBlockComponent`` (API.hs:527-536).
    """
    result = db.get_block_component(component, point)
    if isinstance(result, EmptySlot | WrongHash | NewerThanTip):
        raise MissingBlockError(result)
    return result


def stream_after_point[Blk](
    db: ImmutableDB[Blk], component: BlockComponentSpec, start: PointOrOrigin
) -> Iterator[Any] | MissingBlock:
    """Stream from ``start`` (exclusive) to the current tip.

    The tip is read first, then the iterator is opened, as in Haskell (two
    steps, not one atomic read). Nothing to stream (an empty DB streamed from
    genesis, or ``start`` is the tip) gives an exhausted iterator; a start
    after the tip, or any start other than genesis on an empty DB, is
    :class:`NewerThanTip`; otherwise :meth:`ImmutableDB.stream` from
    ``StreamFromExclusive(start)`` to ``StreamToInclusive(tip)`` decides.

    Haskell: ``streamAfterPoint`` (API.hs:538-576).
    """
    tip = db.get_tip()
    from_rp = point_to_with_origin_real_point(start)
    if isinstance(tip, Origin):
        if isinstance(from_rp, Origin):
            return _EmptyIterator()
        return NewerThanTip(from_rp, ORIGIN)
    tip_rp = RealPoint(tip.slot_no, tip.hash)
    if not isinstance(from_rp, Origin):
        if from_rp.slot > tip_rp.slot:
            return NewerThanTip(from_rp, real_point_to_point(tip_rp))
        if from_rp == tip_rp:
            return _EmptyIterator()
    return db.stream(component, StreamFromExclusive(start), StreamToInclusive(tip_rp))


def stream_after_known_point[Blk](
    db: ImmutableDB[Blk], component: BlockComponentSpec, start: PointOrOrigin
) -> Iterator[Any]:
    """Like :func:`stream_after_point` but raises :class:`MissingBlockError`.

    Haskell: ``streamAfterKnownPoint`` (API.hs:578-589).
    """
    result = stream_after_point(db, component, start)
    if isinstance(result, EmptySlot | WrongHash | NewerThanTip):
        raise MissingBlockError(result)
    return result


def stream_all[Blk](db: ImmutableDB[Blk], component: BlockComponentSpec) -> Iterator[Any]:
    """Stream the whole DB, from genesis to the current tip.

    Haskell: ``streamAll`` (API.hs:591-598).
    """
    return stream_after_known_point(db, component, ORIGIN)


def has_block[Blk](db: ImmutableDB[Blk], point: RealPoint) -> bool:
    """Whether the block at ``point`` is in the DB: a lookup of ``pure ()``
    that does not open the chunk file's contents.

    Haskell: ``hasBlock`` (API.hs:600-605).
    """
    result = db.get_block_component(GetPure(None), point)
    return not isinstance(result, EmptySlot | WrongHash | NewerThanTip)


def get_tip_point[Blk](db: ImmutableDB[Blk]) -> PointOrOrigin:
    """Haskell: ``getTipPoint`` (API.hs:607-610)."""
    return tip_to_point(db.get_tip())


def get_tip_anchor[Blk](db: ImmutableDB[Blk]) -> AnchorOrGenesis:
    """The tip as an ``AnchoredFragment`` anchor, with its real block number.

    Haskell: ``getTipAnchor`` (API.hs:612-615).
    """
    return tip_to_anchor(db.get_tip())


def get_tip_slot[Blk](db: ImmutableDB[Blk]) -> SlotNo | Origin:
    """The tip's slot, or ``ORIGIN``. Haskell: ``getTipSlot`` (API.hs:617-620)."""
    tip = db.get_tip()
    return tip if isinstance(tip, Origin) else tip.slot_no
