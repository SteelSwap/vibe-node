"""Chunk geometry: how slots map to chunk files and to relative slots in them.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Chunks`` and its two
modules ``Chunks.Internal`` and ``Chunks.Layout``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Chunks/{Internal,Layout}.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Internal.hs`` and
``Layout.hs``).

A chunk of size ``n`` that can contain an EBB has ``n + 1`` relative slots:
relative slot 0 is reserved for the EBB, and the regular block of absolute
slot ``s`` sits at relative slot ``s mod n + 1`` of chunk ``s div n``. An EBB
of epoch ``e`` sits at relative slot 0 of chunk ``e`` and shares its absolute
slot with the first regular slot of that chunk::

    chunk:          <------- 0 -------> <------- 1 ------->
    relative slot:   0   1   2   3   4   0   1   2   3   4
    absolute slot:  EBB  0   1   2   3  EBB  4   5   6   7

Cardano uses one uniform chunk size for the whole chain, 10·k slots, with EBB
support (see :func:`cardano_chunk_info`).

Python shape: ``ChunkNo`` is an ``int`` (Haskell's ``Word64`` newtype);
``IsEBB`` is a ``bool``. The assertions Haskell compiles only with
``ENABLE_ASSERTIONS`` (Internal.hs:254-291) run only when
:data:`ENABLE_ASSERTIONS` is set, and then raise
:class:`ChunkAssertionFailure`. Like Haskell's ``asserts`` flag, it is off by
default, so an out-of-range relative slot read from an oversized index file is
returned, not raised; the tests turn it on.
``chunkNoToInt``/``chunkNoFromInt`` (Internal.hs:118-128) are identities on
``int`` and are not ported.
"""

from __future__ import annotations

import enum
import functools
from dataclasses import dataclass

from vibe.cardano.storage.immutable_db.api import Tip
from vibe.cardano.storage.immutable_db.types import EBB, Block, BlockOrEBB, EpochNo

__all__ = [
    "ENABLE_ASSERTIONS",
    "FIRST_CHUNK_NO",
    "ChunkAssertionFailure",
    "ChunkCannotContainEBBs",
    "ChunkInfo",
    "ChunkNo",
    "ChunkSize",
    "ChunkSlot",
    "NextRelativeSlot",
    "NoMoreRelativeSlots",
    "NotSameChunk",
    "NotWithinBounds",
    "RelativeSlot",
    "UniformChunkSize",
    "assert_chunk_can_contain_ebb",
    "assert_relative_slot_in_chunk",
    "assert_same_chunk",
    "assert_within_bounds",
    "cardano_chunk_info",
    "chunk_index_of_slot",
    "chunk_info_supports_ebbs",
    "chunk_slot_for_block_or_ebb",
    "chunk_slot_for_boundary_block",
    "chunk_slot_for_regular_block",
    "chunk_slot_for_relative_slot",
    "chunk_slot_for_tip",
    "chunk_slot_for_unknown_block",
    "chunk_slot_to_block_or_ebb",
    "chunk_slot_to_slot",
    "chunks_between",
    "compare_relative_slot",
    "count_chunks",
    "first_block_or_ebb",
    "get_chunk_size",
    "max_relative_index",
    "max_relative_slot",
    "mk_relative_slot",
    "next_chunk_no",
    "next_relative_slot",
    "nth_block_or_ebb",
    "prev_chunk_no",
    "relative_slot_is_ebb",
    "simple_chunk_info",
    "single_chunk_info",
    "slot_might_be_ebb",
    "slot_no_of_block_or_ebb",
    "slot_no_of_ebb",
    "unsafe_chunk_no_to_epoch_no",
    "unsafe_epoch_no_to_chunk_no",
    "unsafe_next_relative_slot",
]

# ---------------------------------------------------------------------------
# Chunk info and chunk size (Chunks/Internal.hs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChunkSize:
    """Size of a chunk: ``num_regular_blocks`` slots, plus one for an EBB if
    ``chunk_can_contain_ebb``.

    Haskell: ``ChunkSize{chunkCanContainEBB, numRegularBlocks}``
    (Internal.hs:96-107).
    """

    chunk_can_contain_ebb: bool
    num_regular_blocks: int


@dataclass(frozen=True, slots=True)
class UniformChunkSize:
    """A single chunk size for every chunk.

    If EBBs are present the chunk size must equal the epoch size.

    Haskell: ``ChunkInfo`` constructor ``UniformChunkSize !ChunkSize``
    (Internal.hs:54-68).
    """

    chunk_size: ChunkSize


type ChunkInfo = UniformChunkSize
"""Haskell: ``data ChunkInfo = UniformChunkSize !ChunkSize`` (Internal.hs:60-68)."""


def simple_chunk_info(epoch_size: int) -> ChunkInfo:
    """Chunks of ``epoch_size`` regular slots that can also hold an EBB.

    Haskell: ``simpleChunkInfo (EpochSize sz) = UniformChunkSize (ChunkSize
    True sz)`` (Internal.hs:70-76).
    """
    return UniformChunkSize(ChunkSize(True, epoch_size))


def single_chunk_info(chunk_size: ChunkSize) -> ChunkInfo:
    """Haskell: ``singleChunkInfo = UniformChunkSize`` (Internal.hs:78-82)."""
    return UniformChunkSize(chunk_size)


def chunk_info_supports_ebbs(chunk_info: ChunkInfo) -> bool:
    """Haskell: ``chunkInfoSupportsEBBs`` (Internal.hs:84-90)."""
    return chunk_info.chunk_size.chunk_can_contain_ebb


def get_chunk_size(chunk_info: ChunkInfo, chunk: ChunkNo) -> ChunkSize:
    """Haskell: ``getChunkSize`` (Internal.hs:167-170)."""
    return chunk_info.chunk_size


def cardano_chunk_info(security_param_k: int) -> ChunkInfo:
    """The ImmutableDB chunk info of a Cardano (Byron-to-Dijkstra) node:
    10·k slots per chunk, with room for an EBB.

    The hard-fork combinator takes the chunk info of the *first* era
    (``nodeImmutableDbChunkInfo cfg = nodeImmutableDbChunkInfo (hd cfgs)``,
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
    Ouroboros/Consensus/HardFork/Combinator/Node/InitStorage.hs:21-29). For
    Cardano that is Byron: ``simpleChunkInfo . kEpochSlots . gdK``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/
    Ouroboros/Consensus/Byron/Node.hs:311-319), with ``kEpochSlots = EpochSlots
    . (*) 10 . unBlockCount``
    (vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/ProtocolConstants.hs:44-45).
    Shelley fixes the same ``simpleChunkInfo . EpochSize . (* 10) . maxRollbacks``
    so a Shelley-only net has the same geometry
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/
    Ouroboros/Consensus/Shelley/Node/Common.hs:101-111).

    ``security_param_k`` is the Byron genesis ``k`` (``protocolConsts.k``),
    which equals the Shelley ``securityParam`` on every Cardano network.
    """
    return simple_chunk_info(10 * security_param_k)


# ---------------------------------------------------------------------------
# Chunk numbers (Chunks/Internal.hs)
# ---------------------------------------------------------------------------

type ChunkNo = int
"""Haskell: ``newtype ChunkNo = ChunkNo {unChunkNo :: Word64}`` (Internal.hs:109-112)."""

FIRST_CHUNK_NO: ChunkNo = 0
"""Haskell: ``firstChunkNo = ChunkNo 0`` (Internal.hs:114-116)."""


def next_chunk_no(chunk: ChunkNo) -> ChunkNo:
    """Haskell: ``nextChunkNo`` (Internal.hs:130-131)."""
    return chunk + 1


def prev_chunk_no(chunk: ChunkNo) -> ChunkNo | None:
    """``None`` for the first chunk. Haskell: ``prevChunkNo`` (Internal.hs:133-134)."""
    return chunk - 1 if chunk > 0 else None


def count_chunks(a: ChunkNo, b: ChunkNo) -> int:
    """``|a - b|``. Haskell: ``countChunks`` (Internal.hs:136-141)."""
    return a - b if a >= b else b - a


def chunks_between(a: ChunkNo, b: ChunkNo) -> list[ChunkNo]:
    """Every chunk from the smaller bound to the larger, both included.

    Haskell: ``chunksBetween`` (Internal.hs:143-150).
    """
    return list(range(b, a + 1)) if a >= b else list(range(a, b + 1))


def unsafe_epoch_no_to_chunk_no(epoch: EpochNo) -> ChunkNo:
    """Only for the epoch of an EBB (chunk size = epoch size there).

    Haskell: ``unsafeEpochNoToChunkNo`` (Internal.hs:152-158).
    """
    return epoch


def unsafe_chunk_no_to_epoch_no(chunk: ChunkNo) -> EpochNo:
    """Only for chunks that contain EBBs. Haskell: ``unsafeChunkNoToEpochNo`` (Internal.hs:160-165)."""
    return chunk


# ---------------------------------------------------------------------------
# Assertions (Chunks/Internal.hs)
# ---------------------------------------------------------------------------


ENABLE_ASSERTIONS = False
"""Whether the chunk assertions below are checked.

Haskell: the ``ENABLE_ASSERTIONS`` CPP flag of Internal.hs:254-291, set only
by the ``asserts`` cabal flag (ouroboros-consensus.cabal:34-37, 63-65,
``default: False``). The ouroboros-consensus test builds turn it on
(``cabal/asserts.cabal``); cardano-node release builds leave it off. Set it to
``True`` in tests.
"""


class ChunkAssertionFailure(Exception):
    """A chunk-geometry precondition was broken by the caller.

    Haskell: ``ChunkAssertionFailure`` (Internal.hs:246-252).
    """


@dataclass(eq=False)
class NotSameChunk(ChunkAssertionFailure):
    """Haskell: ``NotSameChunk ChunkNo ChunkNo`` (Internal.hs:247)."""

    a: ChunkNo
    b: ChunkNo

    def __post_init__(self) -> None:
        ChunkAssertionFailure.__init__(self, self.a, self.b)


@dataclass(eq=False)
class NotWithinBounds(ChunkAssertionFailure):
    """Haskell: ``NotWithinBounds Word64 ChunkSize`` (Internal.hs:248)."""

    index: int
    size: ChunkSize

    def __post_init__(self) -> None:
        ChunkAssertionFailure.__init__(self, self.index, self.size)


@dataclass(eq=False)
class ChunkCannotContainEBBs(ChunkAssertionFailure):
    """Haskell: ``ChunkCannotContainEBBs ChunkNo`` (Internal.hs:249)."""

    chunk: ChunkNo

    def __post_init__(self) -> None:
        ChunkAssertionFailure.__init__(self, self.chunk)


def assert_same_chunk(a: ChunkNo, b: ChunkNo) -> None:
    """Haskell: ``assertSameChunk`` (Internal.hs:255-265)."""
    if ENABLE_ASSERTIONS and a != b:
        raise NotSameChunk(a, b)


def assert_within_bounds(index: int, size: ChunkSize) -> None:
    """Haskell: ``assertWithinBounds`` (Internal.hs:268-278)."""
    if ENABLE_ASSERTIONS and not 0 <= index <= max_relative_index(size):
        raise NotWithinBounds(index, size)


def assert_chunk_can_contain_ebb(chunk: ChunkNo, size: ChunkSize) -> None:
    """Haskell: ``assertChunkCanContainEBB`` (Internal.hs:281-291)."""
    if ENABLE_ASSERTIONS and not size.chunk_can_contain_ebb:
        raise ChunkCannotContainEBBs(chunk)


# ---------------------------------------------------------------------------
# Relative slots (Chunks/Internal.hs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class RelativeSlot:
    """A slot within one chunk: index 0 .. :func:`max_relative_index`.

    Equal when in the same chunk with the same index; slots of different
    chunks are never equal. There is no total order: compare two slots of one
    chunk with :func:`compare_relative_slot`.

    Haskell: ``RelativeSlot{relativeSlotChunkNo, relativeSlotChunkSize,
    relativeSlotIndex}`` (Internal.hs:181-196) and its ``Eq`` instance
    (Internal.hs:216-222).
    """

    chunk_no: ChunkNo
    chunk_size: ChunkSize
    index: int

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, RelativeSlot):
            return NotImplemented
        return self.chunk_no == other.chunk_no and self.index == other.index

    def __hash__(self) -> int:
        return hash((self.chunk_no, self.index))


def max_relative_index(size: ChunkSize) -> int:
    """``num_regular_blocks`` with EBB support, ``num_regular_blocks - 1`` without.

    Haskell: ``maxRelativeIndex`` (Internal.hs:198-202).
    """
    return size.num_regular_blocks if size.chunk_can_contain_ebb else size.num_regular_blocks - 1


def mk_relative_slot(chunk_info: ChunkInfo, chunk: ChunkNo, index: int) -> RelativeSlot:
    """Smart constructor; with :data:`ENABLE_ASSERTIONS`, raises
    :class:`NotWithinBounds` past the chunk.

    Haskell: ``mkRelativeSlot`` (Internal.hs:204-214).
    """
    size = get_chunk_size(chunk_info, chunk)
    assert_within_bounds(index, size)
    return RelativeSlot(chunk, size, index)


def compare_relative_slot(a: RelativeSlot, b: RelativeSlot) -> int:
    """-1, 0 or 1 by index; with :data:`ENABLE_ASSERTIONS`, raises
    :class:`NotSameChunk` across chunks.

    Haskell: ``compareRelativeSlot`` (Internal.hs:224-231).
    """
    assert_same_chunk(a.chunk_no, b.chunk_no)
    return (a.index > b.index) - (a.index < b.index)


def assert_relative_slot_in_chunk(chunk: ChunkNo, rel_slot: RelativeSlot) -> int:
    """The index of ``rel_slot``, checking it belongs to ``chunk``.

    Haskell: ``assertRelativeSlotInChunk`` (Internal.hs:233-236).
    """
    assert_same_chunk(rel_slot.chunk_no, chunk)
    return rel_slot.index


# ---------------------------------------------------------------------------
# Relative slots (Chunks/Layout.hs)
# ---------------------------------------------------------------------------


def max_relative_slot(chunk_info: ChunkInfo, chunk: ChunkNo) -> RelativeSlot:
    """The last relative slot of ``chunk``. Haskell: ``maxRelativeSlot`` (Layout.hs:66-71)."""
    return mk_relative_slot(
        chunk_info, chunk, max_relative_index(get_chunk_size(chunk_info, chunk))
    )


def relative_slot_is_ebb(rel_slot: RelativeSlot) -> bool:
    """Whether the slot is reserved for an EBB (index 0 of an EBB-capable chunk).

    Haskell: ``relativeSlotIsEBB`` (Layout.hs:73-80).
    """
    return rel_slot.index == 0 and rel_slot.chunk_size.chunk_can_contain_ebb


def nth_block_or_ebb(chunk_info: ChunkInfo, chunk: ChunkNo, n: int) -> RelativeSlot:
    """The ``n``-th relative slot (0 is the EBB slot if the chunk has one).

    Haskell: ``nthBlockOrEBB`` (Layout.hs:82-88).
    """
    return mk_relative_slot(chunk_info, chunk, n)


def first_block_or_ebb(chunk_info: ChunkInfo, chunk: ChunkNo) -> RelativeSlot:
    """Relative slot 0. Haskell: ``firstBlockOrEBB`` (Layout.hs:90-94)."""
    return mk_relative_slot(chunk_info, chunk, 0)


class NoMoreRelativeSlots(enum.Enum):
    """The end of the chunk was reached.

    Haskell: ``NextRelativeSlot`` constructor ``NoMoreRelativeSlots`` (Layout.hs:96-101).
    """

    NO_MORE_RELATIVE_SLOTS = "NoMoreRelativeSlots"


type NextRelativeSlot = RelativeSlot | NoMoreRelativeSlots
"""Haskell: ``data NextRelativeSlot = NextRelativeSlot RelativeSlot |
NoMoreRelativeSlots`` (Layout.hs:96-101); a :class:`RelativeSlot` is the
``NextRelativeSlot`` case.
"""


def next_relative_slot(rel_slot: RelativeSlot) -> NextRelativeSlot:
    """The following slot, or ``NO_MORE_RELATIVE_SLOTS`` after the last one.

    Haskell: ``nextRelativeSlot`` (Layout.hs:103-110).
    """
    assert_within_bounds(rel_slot.index, rel_slot.chunk_size)
    if rel_slot.index == max_relative_index(rel_slot.chunk_size):
        return NoMoreRelativeSlots.NO_MORE_RELATIVE_SLOTS
    return RelativeSlot(rel_slot.chunk_no, rel_slot.chunk_size, rel_slot.index + 1)


def unsafe_next_relative_slot(rel_slot: RelativeSlot) -> RelativeSlot:
    """The following slot, which the caller knows exists.

    Haskell: ``unsafeNextRelativeSlot`` (Layout.hs:112-120).
    """
    assert_within_bounds(rel_slot.index + 1, rel_slot.chunk_size)
    return RelativeSlot(rel_slot.chunk_no, rel_slot.chunk_size, rel_slot.index + 1)


# ---------------------------------------------------------------------------
# Chunks and chunk slots (Chunks/Layout.hs)
# ---------------------------------------------------------------------------


def chunk_index_of_slot(chunk_info: ChunkInfo, slot: int) -> ChunkNo:
    """``slot div num_regular_blocks``. Haskell: ``chunkIndexOfSlot`` (Layout.hs:126-129)."""
    return slot // chunk_info.chunk_size.num_regular_blocks


@functools.total_ordering
@dataclass(frozen=True, slots=True)
class ChunkSlot:
    """A block's position in the ImmutableDB: its chunk and relative slot.

    Ordered by chunk, then relative slot.

    Haskell: ``data ChunkSlot = UnsafeChunkSlot{chunkIndex, chunkRelative}``
    (Layout.hs:135-143) with its ``Ord`` instance (Layout.hs:145-153).
    """

    chunk_index: ChunkNo
    chunk_relative: RelativeSlot

    def __lt__(self, other: ChunkSlot) -> bool:
        if self.chunk_index != other.chunk_index:
            return self.chunk_index < other.chunk_index
        return compare_relative_slot(self.chunk_relative, other.chunk_relative) < 0


def chunk_slot_for_unknown_block(
    chunk_info: ChunkInfo, slot: int
) -> tuple[ChunkNo, ChunkSlot | None, ChunkSlot]:
    """The chunk, the slot if the block is an EBB (when it could be), and the
    slot if it is a regular block.

    Haskell: ``chunkSlotForUnknownBlock`` (Layout.hs:166-190).
    """
    if_regular = chunk_slot_for_regular_block(chunk_info, slot)
    epoch = slot_might_be_ebb(chunk_info, slot)
    if_boundary = None if epoch is None else chunk_slot_for_boundary_block(chunk_info, epoch)
    if if_boundary is not None:
        assert_same_chunk(if_boundary.chunk_index, if_regular.chunk_index)
    return if_regular.chunk_index, if_boundary, if_regular


def chunk_slot_for_regular_block(chunk_info: ChunkInfo, slot: int) -> ChunkSlot:
    """Chunk ``slot div n``, relative slot ``slot mod n`` (+1 with EBB support).

    Haskell: ``chunkSlotForRegularBlock`` (Layout.hs:192-204).
    """
    size = chunk_info.chunk_size
    chunk, within = divmod(slot, size.num_regular_blocks)
    index = within + 1 if size.chunk_can_contain_ebb else within
    return ChunkSlot(chunk, RelativeSlot(chunk, size, index))


def chunk_slot_for_boundary_block(chunk_info: ChunkInfo, epoch: EpochNo) -> ChunkSlot:
    """Relative slot 0 of chunk ``epoch``; with :data:`ENABLE_ASSERTIONS`,
    raises :class:`ChunkCannotContainEBBs` if the chunk has no EBB slot.

    Haskell: ``chunkSlotForBoundaryBlock`` (Layout.hs:206-214).
    """
    chunk = unsafe_epoch_no_to_chunk_no(epoch)
    assert_chunk_can_contain_ebb(chunk, get_chunk_size(chunk_info, chunk))
    return ChunkSlot(chunk, first_block_or_ebb(chunk_info, chunk))


def chunk_slot_for_block_or_ebb(chunk_info: ChunkInfo, block_or_ebb: BlockOrEBB) -> ChunkSlot:
    """Haskell: ``chunkSlotForBlockOrEBB`` (Layout.hs:216-220)."""
    match block_or_ebb:
        case Block(slot=slot):
            return chunk_slot_for_regular_block(chunk_info, slot)
        case EBB(epoch=epoch):
            return chunk_slot_for_boundary_block(chunk_info, epoch)


def chunk_slot_for_tip(chunk_info: ChunkInfo, tip: Tip) -> ChunkSlot:
    """The chunk slot of the tip; an EBB tip is relative slot 0 of the chunk
    its slot falls in.

    Haskell: ``chunkSlotForTip`` (Layout.hs:222-232).
    """
    regular = chunk_slot_for_regular_block(chunk_info, tip.slot_no)
    if not tip.is_ebb:
        return regular
    chunk = regular.chunk_index
    assert_chunk_can_contain_ebb(chunk, regular.chunk_relative.chunk_size)
    return ChunkSlot(chunk, first_block_or_ebb(chunk_info, chunk))


def chunk_slot_for_relative_slot(chunk: ChunkNo, rel_slot: RelativeSlot) -> ChunkSlot:
    """Haskell: ``chunkSlotForRelativeSlot`` (Layout.hs:234-237)."""
    assert_same_chunk(rel_slot.chunk_no, chunk)
    return ChunkSlot(chunk, rel_slot)


def chunk_slot_to_slot(chunk_info: ChunkInfo, chunk_slot: ChunkSlot) -> int:
    """The absolute slot; an EBB has the slot of the first regular slot of its chunk.

    Haskell: ``chunkSlotToSlot`` (Layout.hs:248-262).
    """
    size = chunk_info.chunk_size
    index = chunk_slot.chunk_relative.index
    if index == 0:
        within = 0
    elif size.chunk_can_contain_ebb:
        within = index - 1
    else:
        within = index
    return chunk_slot.chunk_index * size.num_regular_blocks + within


def chunk_slot_to_block_or_ebb(chunk_info: ChunkInfo, chunk_slot: ChunkSlot) -> BlockOrEBB:
    """Haskell: ``chunkSlotToBlockOrEBB`` (Layout.hs:264-268)."""
    if relative_slot_is_ebb(chunk_slot.chunk_relative):
        return EBB(unsafe_chunk_no_to_epoch_no(chunk_slot.chunk_index))
    return Block(chunk_slot_to_slot(chunk_info, chunk_slot))


# ---------------------------------------------------------------------------
# Support for EBBs (Chunks/Layout.hs)
# ---------------------------------------------------------------------------


def slot_no_of_ebb(chunk_info: ChunkInfo, epoch: EpochNo) -> int:
    """The absolute slot an EBB of ``epoch`` shares with its successor.

    Haskell: ``slotNoOfEBB`` (Layout.hs:274-275).
    """
    return chunk_slot_to_slot(chunk_info, chunk_slot_for_boundary_block(chunk_info, epoch))


def slot_might_be_ebb(chunk_info: ChunkInfo, slot: int) -> EpochNo | None:
    """The epoch whose EBB would share ``slot``: ``slot`` is the first regular
    slot of an EBB-capable chunk. ``None`` otherwise.

    Haskell: ``slotMightBeEBB`` (Layout.hs:277-283).
    """
    regular = chunk_slot_for_regular_block(chunk_info, slot)
    rel = regular.chunk_relative
    if rel.chunk_size.chunk_can_contain_ebb and rel.index == 1:
        return unsafe_chunk_no_to_epoch_no(regular.chunk_index)
    return None


def slot_no_of_block_or_ebb(chunk_info: ChunkInfo, block_or_ebb: BlockOrEBB) -> int:
    """Haskell: ``slotNoOfBlockOrEBB`` (Layout.hs:285-287)."""
    match block_or_ebb:
        case Block(slot=slot):
            return slot
        case EBB(epoch=epoch):
            return slot_no_of_ebb(chunk_info, epoch)
