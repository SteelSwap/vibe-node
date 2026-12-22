"""The primary index: one ``.primary`` file per chunk, mapping relative slots
to offsets in the chunk's secondary index.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Primary``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Index/Primary.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Primary.hs``).

File format (Primary.hs:100-130): one version byte (``1``), then one
big-endian ``Word32`` secondary offset per relative slot, plus one. Offset
``i`` is where slot ``i``'s secondary entry starts and offset ``i + 1`` is
where it ends, so a slot is filled when the two differ::

    slot:          0   1   2   3   4
                 +---+---+---+---+---+---+
    offset:      | 0 | x | y | y | y | z |    slots 0, 1 and 4 filled
                 +---+---+---+---+---+---+

A finalised chunk of ``n`` relative slots has ``n + 1`` offsets.

Two kinds of functions, as in Haskell:

* pure functions over the in-memory :class:`PrimaryIndex`;
* file functions taking a :class:`~vibe.cardano.storage.fs.api.HasFS`. The
  read-only ones also come in a ``*_in`` form over any bytes-like buffer
  (``bytes``, ``memoryview``, ``mmap.mmap``) holding the whole file, so the
  index cache can read memory-mapped index files without copying them.

The ``Proxy blk`` arguments of the Haskell functions only pick the error's
block type and are dropped. Parse failures raise
:class:`~vibe.cardano.storage.immutable_db.api.InvalidFileError`, as
``runGet`` does (Util.hs:135-154); short reads raise the file system's
``FsReachedEOF`` :class:`~vibe.cardano.storage.fs.api.FsError`.
"""

from __future__ import annotations

import array
import struct
import sys
from collections.abc import Buffer, Iterable, Sequence
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsPath,
    Handle,
    HasFS,
    ReadMode,
    SeekMode,
    h_get_all,
    h_get_exactly_at,
    h_put_all,
    with_file,
)
from vibe.cardano.storage.immutable_db.api import InvalidFileError, SecondaryOffset
from vibe.cardano.storage.immutable_db.chunks import (
    ChunkInfo,
    ChunkNo,
    NextRelativeSlot,
    NoMoreRelativeSlots,
    RelativeSlot,
    assert_relative_slot_in_chunk,
    compare_relative_slot,
    first_block_or_ebb,
    max_relative_slot,
    next_relative_slot,
    nth_block_or_ebb,
)
from vibe.cardano.storage.immutable_db.util import byte_view, fs_path_primary_index_file

__all__ = [
    "CURRENT_VERSION_NUMBER",
    "SECONDARY_OFFSET_SIZE",
    "PrimaryIndex",
    "append_offsets",
    "backfill",
    "backfill_chunk",
    "check_in",
    "contains_slot",
    "decode",
    "encode",
    "filled_slots",
    "first_filled_slot",
    "first_filled_slot_in",
    "get_last_slot",
    "is_filled_slot",
    "last_filled_slot",
    "last_offset",
    "load",
    "mk",
    "next_filled_slot",
    "offset_of_slot",
    "open",
    "read_first_filled_slot",
    "read_first_filled_slot_in",
    "read_offset",
    "read_offsets",
    "read_offsets_in",
    "size_of_slot",
    "slots",
    "to_secondary_offsets",
    "truncate_to_slot",
    "truncate_to_slot_fs",
    "unfinalise",
    "write",
]

CURRENT_VERSION_NUMBER = 1
"""The version byte that starts every primary index file.

Haskell: ``currentVersionNumber :: Word8; currentVersionNumber = 1`` (Primary.hs:154-156).
"""

_VERSION_SIZE = 1
"""``sizeOf currentVersionNumber`` (a ``Word8``)."""

SECONDARY_OFFSET_SIZE = 4
"""Bytes per offset in the file, a big-endian ``Word32``.

Haskell: ``secondaryOffsetSize`` (Primary.hs:90-94); ``getSecondaryOffset =
getWord32be`` (Primary.hs:84-88).
"""

_OFFSET = struct.Struct(">I")
_OFFSET_PAIR = struct.Struct(">II")
_NEEDS_BYTESWAP = sys.byteorder == "little"
assert array.array("I").itemsize == SECONDARY_OFFSET_SIZE


@dataclass(frozen=True, slots=True)
class PrimaryIndex:
    """A primary index file in memory: the chunk and its offsets.

    ``offsets`` is an ``array('I')`` (4 bytes per slot, as Haskell's unboxed
    ``Vector Word32``); treat it as immutable.

    Haskell: ``PrimaryIndex = MkPrimaryIndex{primaryIndexChunkNo,
    primaryIndexOffsets}`` (Primary.hs:100-137).
    """

    chunk_no: ChunkNo
    offsets: array.array[int]

    def __hash__(self) -> int:
        return hash((self.chunk_no, self.offsets.tobytes()))


def mk(chunk: ChunkNo, offsets: Iterable[SecondaryOffset]) -> PrimaryIndex | None:
    """Build an index if the offsets start with 0 and never decrease.

    Haskell: ``mk`` (Primary.hs:142-148).
    """
    arr = array.array("I", offsets)
    if not arr or arr[0] != 0:
        return None
    if any(a > b for a, b in zip(arr, arr[1:], strict=False)):
        return None
    return PrimaryIndex(chunk, arr)


def to_secondary_offsets(index: PrimaryIndex) -> list[SecondaryOffset]:
    """Haskell: ``toSecondaryOffsets`` (Primary.hs:150-152)."""
    return index.offsets.tolist()


def slots(index: PrimaryIndex) -> int:
    """Number of slots, filled or not: one less than the number of offsets.

    Haskell: ``slots`` (Primary.hs:158-160).
    """
    return len(index.offsets) - 1


# ---------------------------------------------------------------------------
# Codec (the Get of ``load`` and the Put of ``write``)
# ---------------------------------------------------------------------------


def decode(chunk: ChunkNo, buf: Buffer) -> PrimaryIndex:
    """Parse a whole primary index file.

    Raises :class:`InvalidFileError` for an empty file, an unknown version
    byte or trailing bytes that do not form a whole offset.

    Haskell: the ``get`` of ``load`` (Primary.hs:311-323) run by ``runGet``
    (Util.hs:135-154).
    """
    offsets = array.array("I")
    with byte_view(buf) as view:
        _check_file(chunk, view)
        with view[_VERSION_SIZE:] as body:
            offsets.frombytes(body)
    if _NEEDS_BYTESWAP:
        offsets.byteswap()
    return PrimaryIndex(chunk, offsets)


def _check_file(chunk: ChunkNo, view: memoryview) -> None:
    """The failures of ``load``'s parser on a whole file: no version byte, an
    unknown version, or a partial offset at the end (Primary.hs:311-323).
    """
    path = fs_path_primary_index_file(chunk)
    if len(view) < _VERSION_SIZE:
        raise InvalidFileError(path, "not enough bytes")
    version = view[0]
    if version != CURRENT_VERSION_NUMBER:
        raise InvalidFileError(path, f"unknown version number: {version}")
    if (len(view) - _VERSION_SIZE) % SECONDARY_OFFSET_SIZE:
        raise InvalidFileError(path, "not enough bytes")


def check_in(buf: Buffer, chunk: ChunkNo) -> None:
    """Raise the :class:`InvalidFileError` that :func:`decode` would raise on
    ``buf``, without building the index: for an index read in place (an
    ``mmap`` in the index cache).

    Haskell: the checks of ``load``'s parser (Primary.hs:311-323).
    """
    with byte_view(buf) as view:
        _check_file(chunk, view)


def first_filled_slot_in(
    buf: Buffer, chunk_info: ChunkInfo, chunk: ChunkNo
) -> RelativeSlot | None:
    """:func:`first_filled_slot` over a buffer holding a whole (valid) primary
    index file: the first non-zero offset after offset 0. Unlike
    :func:`read_first_filled_slot_in` it never fails, as the pure function.

    Haskell: ``firstFilledSlot`` (Primary.hs:539-563) on the loaded index.
    """
    found: int | None = None
    with byte_view(buf) as view:
        nb_offsets = (len(view) - _VERSION_SIZE) // SECONDARY_OFFSET_SIZE
        for i in range(1, nb_offsets):
            if _OFFSET.unpack_from(view, _VERSION_SIZE + i * SECONDARY_OFFSET_SIZE)[0] != 0:
                found = i
                break
    return None if found is None else nth_block_or_ebb(chunk_info, chunk, found - 1)


def encode(index: PrimaryIndex) -> bytes:
    """The bytes of a primary index file: version byte, then the offsets.

    Haskell: the ``Put`` of ``write`` (Primary.hs:346-353).
    """
    offsets = array.array("I", index.offsets)
    if _NEEDS_BYTESWAP:
        offsets.byteswap()
    return bytes((CURRENT_VERSION_NUMBER,)) + offsets.tobytes()


def _encode_offsets(offsets: Iterable[SecondaryOffset]) -> bytes:
    """``foldMap putSecondaryOffset`` (Primary.hs:353, 454)."""
    arr = array.array("I", offsets)
    if _NEEDS_BYTESWAP:
        arr.byteswap()
    return arr.tobytes()


# ---------------------------------------------------------------------------
# Reading from files
# ---------------------------------------------------------------------------


def read_offsets_in(
    buf: Buffer, chunk: ChunkNo, rel_slots: Iterable[RelativeSlot]
) -> list[SecondaryOffset | None]:
    """:func:`read_offsets` over a buffer holding the whole primary index file.

    Haskell: ``readOffsets`` (Primary.hs:176-221), reading from memory.
    """
    result: list[SecondaryOffset | None] = []
    with byte_view(buf) as view:
        size = len(view)
        for rel_slot in rel_slots:
            slot = assert_relative_slot_in_chunk(chunk, rel_slot)
            offset = _VERSION_SIZE + slot * SECONDARY_OFFSET_SIZE
            if offset + 2 * SECONDARY_OFFSET_SIZE > size:
                result.append(None)
                continue
            this, after = _OFFSET_PAIR.unpack_from(view, offset)
            # Word32 ``after - this > 0``: the slot is filled iff they differ.
            result.append(this if after != this else None)
    return result


def read_offsets[H](
    has_fs: HasFS[H], chunk: ChunkNo, rel_slots: Sequence[RelativeSlot]
) -> list[SecondaryOffset | None]:
    """The secondary offset of each slot, or ``None`` for an empty slot or a
    slot past the end of the file. One ``pread`` per slot: use :func:`load`
    for the whole index.

    Haskell: ``readOffsets`` (Primary.hs:176-221); ``readOffset``
    (Primary.hs:162-174) is the one-slot case.
    """
    path = fs_path_primary_index_file(chunk)
    with with_file(has_fs, path, ReadMode()) as p_hnd:
        size = has_fs.h_get_size(p_hnd)
        result: list[SecondaryOffset | None] = []
        for rel_slot in rel_slots:
            slot = assert_relative_slot_in_chunk(chunk, rel_slot)
            offset = _VERSION_SIZE + slot * SECONDARY_OFFSET_SIZE
            nb_bytes = 2 * SECONDARY_OFFSET_SIZE
            if offset + nb_bytes > size:
                result.append(None)
                continue
            this, after = _OFFSET_PAIR.unpack(h_get_exactly_at(has_fs, p_hnd, nb_bytes, offset))
            result.append(this if after != this else None)
        return result


def read_offset[H](
    has_fs: HasFS[H], chunk: ChunkNo, rel_slot: RelativeSlot
) -> SecondaryOffset | None:
    """Haskell: ``readOffset`` (Primary.hs:162-174)."""
    return read_offsets(has_fs, chunk, [rel_slot])[0]


def _first_filled_from(
    chunk_info: ChunkInfo, chunk: ChunkNo, path: FsPath, offsets_after: Iterable[int]
) -> RelativeSlot | None:
    """The scan of ``readFirstFilledSlot``'s ``go`` (Primary.hs:255-272):
    ``offsets_after`` yields offset 1, 2, ... (the end of slot 0, 1, ...).
    """
    next_rel: NextRelativeSlot = first_block_or_ebb(chunk_info, chunk)
    for offset in offsets_after:
        if isinstance(next_rel, NoMoreRelativeSlots):
            raise InvalidFileError(path, "Index file too large")
        if offset != 0:
            return next_rel
        next_rel = next_relative_slot(next_rel)
    return None


def read_first_filled_slot_in(
    buf: Buffer, chunk_info: ChunkInfo, chunk: ChunkNo
) -> RelativeSlot | None:
    """:func:`read_first_filled_slot` over a buffer holding the whole file.

    Haskell: ``readFirstFilledSlot`` (Primary.hs:230-295), reading from memory.
    """
    skip = _VERSION_SIZE + SECONDARY_OFFSET_SIZE
    with byte_view(buf) as view:
        whole = (len(view) - skip) // SECONDARY_OFFSET_SIZE if len(view) > skip else 0
        offsets = (
            _OFFSET.unpack_from(view, skip + i * SECONDARY_OFFSET_SIZE)[0] for i in range(whole)
        )
        return _first_filled_from(chunk_info, chunk, fs_path_primary_index_file(chunk), offsets)


def read_first_filled_slot[H](
    has_fs: HasFS[H], chunk_info: ChunkInfo, chunk: ChunkNo
) -> RelativeSlot | None:
    """The first filled slot, reading offset by offset; ``None`` if every slot
    in the file is empty. Raises :class:`InvalidFileError` "Index file too
    large" if the file has non-zero offsets past the chunk's last slot.

    PRECONDITION: the file exists and holds at least the version and offset 0.

    Haskell: ``readFirstFilledSlot`` (Primary.hs:223-295).
    """
    path = fs_path_primary_index_file(chunk)
    with with_file(has_fs, path, ReadMode()) as p_hnd:
        # Skip the version number and offset 0 (Primary.hs:241, 245-248).
        has_fs.h_seek(p_hnd, SeekMode.ABSOLUTE_SEEK, _VERSION_SIZE + SECONDARY_OFFSET_SIZE)

        def offsets() -> Iterable[int]:
            while True:
                # getNextOffset (Primary.hs:280-295): sequential hGetSome
                # reads; a 0-byte read (EOF, also after a partial last
                # offset) ends the scan.
                bs = has_fs.h_get_some(p_hnd, SECONDARY_OFFSET_SIZE)
                if not bs:
                    return
                while len(bs) < SECONDARY_OFFSET_SIZE:
                    more = has_fs.h_get_some(p_hnd, SECONDARY_OFFSET_SIZE - len(bs))
                    if not more:
                        return
                    bs += more
                yield _OFFSET.unpack(bs)[0]

        return _first_filled_from(chunk_info, chunk, path, offsets())


def load[H](has_fs: HasFS[H], chunk: ChunkNo) -> PrimaryIndex:
    """Read a whole primary index file into memory.

    Haskell: ``load`` (Primary.hs:297-323).
    """
    with with_file(has_fs, fs_path_primary_index_file(chunk), ReadMode()) as p_hnd:
        return decode(chunk, h_get_all(has_fs, p_hnd))


# ---------------------------------------------------------------------------
# Writing files
# ---------------------------------------------------------------------------


def write[H](has_fs: HasFS[H], chunk: ChunkNo, index: PrimaryIndex) -> None:
    """Replace the primary index file of ``chunk`` with ``index``: open in
    append mode, truncate to 0, write.

    Haskell: ``write`` (Primary.hs:325-355).
    """
    with with_file(
        has_fs, fs_path_primary_index_file(chunk), AppendMode(AllowExisting.ALLOW_EXISTING)
    ) as p_hnd:
        has_fs.h_truncate(p_hnd, 0)
        h_put_all(has_fs, p_hnd, encode(index))


def truncate_to_slot(
    chunk_info: ChunkInfo, rel_slot: RelativeSlot, index: PrimaryIndex
) -> PrimaryIndex:
    """Make ``rel_slot`` the last slot (filled or not), unless the index
    already ends at or before it.

    Haskell: ``truncateToSlot`` (Primary.hs:357-369).
    """
    last = get_last_slot(chunk_info, index)
    if last is not None and compare_relative_slot(last, rel_slot) > 0:
        # ``slot`` is a lazy ``where`` binding in Haskell, forced (and its
        # assertion checked) only in this branch.
        slot = assert_relative_slot_in_chunk(index.chunk_no, rel_slot)
        return PrimaryIndex(index.chunk_no, index.offsets[: slot + 2])
    return index


def truncate_to_slot_fs[H](has_fs: HasFS[H], chunk: ChunkNo, rel_slot: RelativeSlot) -> None:
    """:func:`truncate_to_slot` on the file, without reading it.

    Haskell: ``truncateToSlotFS`` (Primary.hs:371-388).
    """
    slot = assert_relative_slot_in_chunk(chunk, rel_slot)
    offset = _VERSION_SIZE + (slot + 2) * SECONDARY_OFFSET_SIZE
    with with_file(
        has_fs, fs_path_primary_index_file(chunk), AppendMode(AllowExisting.ALLOW_EXISTING)
    ) as p_hnd:
        if offset < has_fs.h_get_size(p_hnd):
            has_fs.h_truncate(p_hnd, offset)


def unfinalise[H](has_fs: HasFS[H], chunk_info: ChunkInfo, chunk: ChunkNo) -> None:
    """Drop the trailing empty slots added by finalisation or backfilling, so
    the file ends with its last filled slot (or is left alone if empty).

    Haskell: ``unfinalise`` (Primary.hs:390-407).
    """
    last = last_filled_slot(chunk_info, load(has_fs, chunk))
    if last is not None:
        truncate_to_slot_fs(has_fs, chunk, last)


def open[H](has_fs: HasFS[H], chunk: ChunkNo, allow_existing: AllowExisting) -> Handle[H]:
    """Open the primary index of ``chunk`` in append mode. Unless
    ``allow_existing`` is ``ALLOW_EXISTING``, the version byte and offset 0
    are written first (Haskell does this for ``MustExist`` too).

    Haskell: ``open`` (Primary.hs:409-443).
    """
    p_hnd = has_fs.h_open(fs_path_primary_index_file(chunk), AppendMode(allow_existing))
    try:
        if allow_existing is not AllowExisting.ALLOW_EXISTING:
            h_put_all(has_fs, p_hnd, bytes((CURRENT_VERSION_NUMBER,)) + _OFFSET.pack(0))
    except BaseException:
        has_fs.h_close(p_hnd)
        raise
    return p_hnd


def append_offsets[H](
    has_fs: HasFS[H], p_hnd: Handle[H], offsets: Iterable[SecondaryOffset]
) -> None:
    """Append ``offsets`` to the open primary index file.

    Haskell: ``appendOffsets`` (Primary.hs:445-454).
    """
    data = _encode_offsets(offsets)
    if data:
        h_put_all(has_fs, p_hnd, data)


# ---------------------------------------------------------------------------
# Queries on the in-memory index
# ---------------------------------------------------------------------------


def last_offset(index: PrimaryIndex) -> SecondaryOffset:
    """The last offset, 0 for an index with none. Haskell: ``lastOffset`` (Primary.hs:456-460)."""
    return index.offsets[-1] if index.offsets else 0


def get_last_slot(chunk_info: ChunkInfo, index: PrimaryIndex) -> RelativeSlot | None:
    """The last slot, filled or not; ``None`` with fewer than two offsets.

    Haskell: ``getLastSlot`` (Primary.hs:462-468).
    """
    if len(index.offsets) < 2:
        return None
    return nth_block_or_ebb(chunk_info, index.chunk_no, len(index.offsets) - 2)


def contains_slot(index: PrimaryIndex, rel_slot: RelativeSlot) -> bool:
    """Haskell: ``containsSlot`` (Primary.hs:470-475)."""
    slot = assert_relative_slot_in_chunk(index.chunk_no, rel_slot)
    return slot < len(index.offsets) - 1


def offset_of_slot(index: PrimaryIndex, rel_slot: RelativeSlot) -> SecondaryOffset:
    """PRECONDITION: :func:`contains_slot`. Haskell: ``offsetOfSlot`` (Primary.hs:477-485)."""
    return index.offsets[assert_relative_slot_in_chunk(index.chunk_no, rel_slot)]


def size_of_slot(index: PrimaryIndex, rel_slot: RelativeSlot) -> int:
    """The slot's secondary entry size (0 if empty).

    PRECONDITION: :func:`contains_slot`. Haskell: ``sizeOfSlot`` (Primary.hs:487-498).
    """
    i = assert_relative_slot_in_chunk(index.chunk_no, rel_slot)
    return index.offsets[i + 1] - index.offsets[i]


def is_filled_slot(index: PrimaryIndex, rel_slot: RelativeSlot) -> bool:
    """PRECONDITION: :func:`contains_slot`. Haskell: ``isFilledSlot`` (Primary.hs:500-505)."""
    return size_of_slot(index, rel_slot) != 0


def next_filled_slot(
    chunk_info: ChunkInfo, index: PrimaryIndex, rel_slot: RelativeSlot
) -> RelativeSlot | None:
    """The first filled slot after ``rel_slot``, or ``None``.

    PRECONDITION: :func:`contains_slot`. Haskell: ``nextFilledSlot`` (Primary.hs:507-537).
    """
    offsets = index.offsets
    i = assert_relative_slot_in_chunk(index.chunk_no, rel_slot) + 1
    length = len(offsets)
    while i + 1 < length:
        if offsets[i] != offsets[i + 1]:
            return nth_block_or_ebb(chunk_info, index.chunk_no, i)
        i += 1
    return None


def first_filled_slot(chunk_info: ChunkInfo, index: PrimaryIndex) -> RelativeSlot | None:
    """The first filled slot, or ``None``: the first non-zero offset after offset 0.

    Haskell: ``firstFilledSlot`` (Primary.hs:539-563).
    """
    offsets = index.offsets
    for i in range(1, len(offsets)):
        if offsets[i] != 0:
            return nth_block_or_ebb(chunk_info, index.chunk_no, i - 1)
    return None


def filled_slots(chunk_info: ChunkInfo, index: PrimaryIndex) -> list[RelativeSlot]:
    """Every filled slot, in order. Haskell: ``filledSlots`` (Primary.hs:565-571)."""
    result: list[RelativeSlot] = []
    slot = first_filled_slot(chunk_info, index)
    while slot is not None:
        result.append(slot)
        slot = next_filled_slot(chunk_info, index, slot)
    return result


def last_filled_slot(chunk_info: ChunkInfo, index: PrimaryIndex) -> RelativeSlot | None:
    """The last filled slot, or ``None``. Haskell: ``lastFilledSlot`` (Primary.hs:573-585)."""
    offsets = index.offsets
    for i in range(len(offsets) - 1, 0, -1):
        if offsets[i] != offsets[i - 1]:
            return nth_block_or_ebb(chunk_info, index.chunk_no, i - 1)
    return None


def backfill(
    slot: RelativeSlot, next_expected: RelativeSlot, offset: SecondaryOffset
) -> list[SecondaryOffset]:
    """The offsets marking the skipped slots ``next_expected .. slot - 1`` empty:
    ``offset`` (the last one written), repeated once per skipped slot.

    Haskell: ``backfill`` (Primary.hs:587-638).
    """
    return [offset] * (slot.index - next_expected.index)


def backfill_chunk(
    chunk_info: ChunkInfo, chunk: ChunkNo, next_expected: NextRelativeSlot, offset: SecondaryOffset
) -> list[SecondaryOffset]:
    """The offsets padding the index to the end of the chunk (the last slot
    included); none if there are no more slots.

    Haskell: ``backfillChunk`` (Primary.hs:640-659).
    """
    if isinstance(next_expected, NoMoreRelativeSlots):
        return []
    final_slot = max_relative_slot(chunk_info, chunk)
    return [offset] * (final_slot.index - next_expected.index + 1)
