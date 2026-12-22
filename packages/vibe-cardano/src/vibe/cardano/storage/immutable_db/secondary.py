"""The secondary index: one ``.secondary`` file per chunk with a fixed-size
entry per block.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Secondary``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Index/Secondary.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Secondary.hs``).

Entry layout (``getEntry``/``putEntry``, Secondary.hs:111-136), all
big-endian, 56 bytes for Cardano's 32-byte header hashes::

    offset  size  field
         0     8  block_offset    where the block starts in the chunk file
         8     2  header_offset   where its header starts, inside the block
        10     2  header_size     the header's length in bytes
        12     4  checksum        CRC-32 of the block's bytes
        16    32  header_hash     the block's header hash
        48     8  block_or_ebb    the slot (regular block) or epoch (EBB)

A block's size is not stored: it is the next entry's ``block_offset`` minus
this one's, or the chunk file's size minus it for the last entry.

The CRC is the CRC-32 (ISO-HDLC / zlib) that fs-api's ``computeCRC`` takes
from the ``digest`` package (``System.FS.CRC``, fs-api 0.4.0.0); Python's
``zlib.crc32`` is the same function, checked against every block of the
Haskell-written fixtures.

As in :mod:`.primary`, the read-only file functions also come in a ``*_in``
form over a bytes-like buffer holding the whole file (``mmap``-friendly).
"""

from __future__ import annotations

import enum
import struct
from collections.abc import Buffer, Callable, Iterable, Sequence
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    FsErrorPath,
    FsErrorType,
    FsPath,
    Handle,
    HasFS,
    ReadMode,
    h_get_all_at,
    h_get_exactly_at,
    h_put_all,
    with_file,
)
from vibe.cardano.storage.immutable_db.api import InvalidFileError, SecondaryOffset
from vibe.cardano.storage.immutable_db.chunks import ChunkNo
from vibe.cardano.storage.immutable_db.types import EBB, Block, BlockOrEBB, WithBlockSize
from vibe.cardano.storage.immutable_db.util import byte_view, fs_path_secondary_index_file

__all__ = [
    "BLOCK_OFFSET_SIZE",
    "ENTRY_SIZE",
    "HASH_SIZE",
    "BlockSize",
    "Entry",
    "LastEntry",
    "append_entry",
    "get_entry",
    "put_entry",
    "read_all_entries",
    "read_all_entries_in",
    "read_entries",
    "read_entries_in",
    "read_entry",
    "truncate_to_entry",
    "write_all_entries",
]

HASH_SIZE = 32
"""Bytes in a Cardano header hash, the ``hashSize`` that ``getEntry`` reads
and ``putEntry`` writes (Secondary.hs:111-136).

Haskell: ``hashSize`` of ``ConvertRawHash`` (Block/Abstract.hs:294-295) for
``CardanoBlock``, whose ``HashSize`` is the first era's
(``ConvertRawHash (HardForkBlock xs)``, HardFork/Combinator/Block.hs:174-180):
``type HashSize ByronBlock = 32`` (ouroboros-consensus-cardano Byron/Ledger/
Block.hs:84), and every Shelley-based era's ``Crypto.HashSize HASH``
(Blake2b-256, Shelley/Ledger/Block.hs:147) is 32 too."""

_ENTRY = struct.Struct(f">QHHI{HASH_SIZE}sQ")
_BLOCK_OFFSET = struct.Struct(">Q")

ENTRY_SIZE = _ENTRY.size
"""Bytes per entry: 8 + 2 + 2 + 4 + 32 + 8 = 56.

Haskell: ``entrySize`` (Secondary.hs:138-150) for a 32-byte hash.
"""

BLOCK_OFFSET_SIZE = _BLOCK_OFFSET.size
"""``sizeOf (blockOffset ...)``, a ``Word64`` (Secondary.hs:229)."""

assert ENTRY_SIZE == 56


@dataclass(frozen=True, slots=True)
class Entry:
    """One block's secondary index entry.

    ``BlockOffset`` (``Word64``), ``HeaderOffset`` and ``HeaderSize``
    (``Word16``) and ``CRC`` (``Word32``) are ``int``; ``header_hash`` is the
    raw hash.

    Haskell: ``Entry{blockOffset, headerOffset, headerSize, checksum,
    headerHash, blockOrEBB}`` (Secondary.hs:60-104).
    """

    block_offset: int
    header_offset: int
    header_size: int
    checksum: int
    header_hash: bytes
    block_or_ebb: BlockOrEBB


class LastEntry(enum.Enum):
    """The entry is the file's last, so its block size is not known from the
    index alone.

    Haskell: ``BlockSize`` constructor ``LastEntry`` (Secondary.hs:152-157).
    """

    LAST_ENTRY = "LastEntry"


type BlockSize = int | LastEntry
"""Haskell: ``data BlockSize = BlockSize Word32 | LastEntry`` (Secondary.hs:152-157);
an ``int`` is the ``BlockSize`` case."""


def get_entry(buf: Buffer, offset: int, is_ebb: bool) -> Entry:
    """Decode the entry at ``offset`` of ``buf``; the last field is an epoch if
    ``is_ebb``, else a slot. Raises ``struct.error`` if fewer than
    :data:`ENTRY_SIZE` bytes remain.

    Haskell: ``getEntry`` (Secondary.hs:111-122), ``getBlockOrEBB``
    (Secondary.hs:84-86).
    """
    block_offset, header_offset, header_size, checksum, header_hash, number = _ENTRY.unpack_from(
        buf, offset
    )
    return Entry(
        block_offset,
        header_offset,
        header_size,
        checksum,
        header_hash,
        EBB(number) if is_ebb else Block(number),
    )


def put_entry(entry: Entry) -> bytes:
    """Encode an entry. Raises ``ValueError`` unless ``header_hash`` is
    :data:`HASH_SIZE` bytes long: ``struct`` would silently pad or cut it,
    while Haskell's ``HeaderHash blk`` has its size fixed by the type.

    Haskell: ``putEntry`` (Secondary.hs:124-136), ``putBlockOrEBB``
    (Secondary.hs:88-91).
    """
    if len(entry.header_hash) != HASH_SIZE:
        raise ValueError(f"header hash is {len(entry.header_hash)} bytes, expected {HASH_SIZE}")
    match entry.block_or_ebb:
        case Block(slot=number) | EBB(epoch=number):
            pass
    return _ENTRY.pack(
        entry.block_offset,
        entry.header_offset,
        entry.header_size,
        entry.checksum,
        entry.header_hash,
        number,
    )


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _read_one(view: memoryview, offset: int, is_ebb: bool) -> tuple[Entry, BlockSize]:
    entry = get_entry(view, offset, is_ebb)
    if len(view) >= offset + ENTRY_SIZE + BLOCK_OFFSET_SIZE:
        (next_block_offset,) = _BLOCK_OFFSET.unpack_from(view, offset + ENTRY_SIZE)
        # Word32 of a Word64 difference (fromIntegral), as in Haskell.
        return entry, (next_block_offset - entry.block_offset) & 0xFFFFFFFF
    return entry, LastEntry.LAST_ENTRY


def read_entries_in(
    buf: Buffer, chunk: ChunkNo, to_read: Iterable[tuple[bool, SecondaryOffset]]
) -> list[tuple[Entry, BlockSize]]:
    """:func:`read_entries` over a buffer holding the whole secondary index file.

    Haskell: ``readEntries`` (Secondary.hs:178-230), reading from memory.
    """
    path = fs_path_secondary_index_file(chunk)
    result: list[tuple[Entry, BlockSize]] = []
    with byte_view(buf) as view:
        for is_ebb, slot_offset in to_read:
            if slot_offset + ENTRY_SIZE > len(view):
                # What hGetExactlyAt raises on the file (fs-api API/Lazy.hs:69-77).
                raise FsError(
                    FsErrorType.FS_REACHED_EOF,
                    FsErrorPath(None, path),
                    f"hGetExactlyAt found eof before reading {ENTRY_SIZE} bytes",
                    None,
                    False,
                )
            result.append(_read_one(view, slot_offset, is_ebb))
    return result


def read_entries[H](
    has_fs: HasFS[H], chunk: ChunkNo, to_read: Sequence[tuple[bool, SecondaryOffset]]
) -> list[tuple[Entry, BlockSize]]:
    """Read the entry at each ``(is_ebb, secondary_offset)``, with its block
    size from the next entry's offset, or :data:`LastEntry.LAST_ENTRY` for the
    file's last entry. One ``pread`` per entry: use :func:`read_all_entries`
    for many. A short file raises the file system's ``FsReachedEOF``.

    Haskell: ``readEntries`` (Secondary.hs:178-230); ``readEntry``
    (Secondary.hs:159-176) is the one-entry case.
    """
    path = fs_path_secondary_index_file(chunk)
    with with_file(has_fs, path, ReadMode()) as s_hnd:
        size = has_fs.h_get_size(s_hnd)
        result: list[tuple[Entry, BlockSize]] = []
        for is_ebb, slot_offset in to_read:
            another_entry_after = size >= slot_offset + ENTRY_SIZE + BLOCK_OFFSET_SIZE
            nb_bytes = ENTRY_SIZE + (BLOCK_OFFSET_SIZE if another_entry_after else 0)
            data = memoryview(h_get_exactly_at(has_fs, s_hnd, nb_bytes, slot_offset))
            result.append(_read_one(data, 0, is_ebb))
        return result


def read_entry[H](
    has_fs: HasFS[H], chunk: ChunkNo, is_ebb: bool, slot_offset: SecondaryOffset
) -> tuple[Entry, BlockSize]:
    """Haskell: ``readEntry`` (Secondary.hs:159-176)."""
    return read_entries(has_fs, chunk, [(is_ebb, slot_offset)])[0]


def _read_all(
    view: memoryview,
    path: FsPath,
    stop_after: Callable[[Entry], bool],
    chunk_file_size: int,
    is_ebb: bool,
) -> list[WithBlockSize[Entry]]:
    """The ``go`` loop of ``readAllEntries`` (Secondary.hs:263-315) over the
    bytes from the start offset to the end of the file.
    """
    result: list[WithBlockSize[Entry]] = []
    prev: Entry | None = None
    pos = 0
    end = len(view)
    while pos < end:
        if pos + ENTRY_SIZE > end:
            raise InvalidFileError(path, "not enough bytes")
        entry = get_entry(view, pos, is_ebb)
        pos += ENTRY_SIZE
        if prev is not None:
            result.append(
                WithBlockSize((entry.block_offset - prev.block_offset) & 0xFFFFFFFF, prev)
            )
        if stop_after(entry):
            if pos == end:
                after = chunk_file_size
            elif pos + BLOCK_OFFSET_SIZE > end:
                raise InvalidFileError(path, "not enough bytes")
            else:
                (after,) = _BLOCK_OFFSET.unpack_from(view, pos)
            result.append(WithBlockSize((after - entry.block_offset) & 0xFFFFFFFF, entry))
            return result
        # Only the first entry of a file can be an EBB.
        is_ebb = False
        prev = entry
    if prev is not None:
        result.append(WithBlockSize((chunk_file_size - prev.block_offset) & 0xFFFFFFFF, prev))
    return result


def read_all_entries_in(
    buf: Buffer,
    secondary_offset: SecondaryOffset,
    chunk: ChunkNo,
    stop_after: Callable[[Entry], bool],
    chunk_file_size: int,
    is_ebb: bool,
) -> list[WithBlockSize[Entry]]:
    """:func:`read_all_entries` over a buffer holding the whole secondary index file.

    Haskell: ``readAllEntries`` (Secondary.hs:232-315), reading from memory.
    """
    path = fs_path_secondary_index_file(chunk)
    with byte_view(buf) as whole, whole[secondary_offset:] as view:
        return _read_all(view, path, stop_after, chunk_file_size, is_ebb)


def read_all_entries[H](
    has_fs: HasFS[H],
    secondary_offset: SecondaryOffset,
    chunk: ChunkNo,
    stop_after: Callable[[Entry], bool],
    chunk_file_size: int,
    is_ebb: bool,
) -> list[WithBlockSize[Entry]]:
    """Every entry from ``secondary_offset`` until ``stop_after`` holds (that
    entry included) or the file ends, each with its block size; the last
    block's size comes from the next entry, or from ``chunk_file_size`` at the
    end of the file. ``is_ebb`` says whether the first entry read is an EBB
    (only a file's first entry can be). Raises :class:`InvalidFileError` on a
    truncated entry.

    Haskell: ``readAllEntries`` (Secondary.hs:232-315).
    """
    path = fs_path_secondary_index_file(chunk)
    with with_file(has_fs, path, ReadMode()) as s_hnd:
        data = h_get_all_at(has_fs, s_hnd, secondary_offset)
    return _read_all(memoryview(data), path, stop_after, chunk_file_size, is_ebb)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def append_entry[H](has_fs: HasFS[H], s_hnd: Handle[H], entry: Entry) -> int:
    """Append ``entry`` to the open secondary index; returns the bytes written
    (:data:`ENTRY_SIZE`).

    Haskell: ``appendEntry`` (Secondary.hs:317-328).
    """
    return h_put_all(has_fs, s_hnd, put_entry(entry))


def truncate_to_entry[H](
    has_fs: HasFS[H], chunk: ChunkNo, secondary_offset: SecondaryOffset
) -> None:
    """Drop every entry after the one at ``secondary_offset``.

    Haskell: ``truncateToEntry`` (Secondary.hs:330-346).
    """
    with with_file(
        has_fs, fs_path_secondary_index_file(chunk), AppendMode(AllowExisting.ALLOW_EXISTING)
    ) as s_hnd:
        has_fs.h_truncate(s_hnd, secondary_offset + ENTRY_SIZE)


def write_all_entries[H](has_fs: HasFS[H], chunk: ChunkNo, entries: Iterable[Entry]) -> None:
    """Replace the secondary index of ``chunk`` with ``entries``: open in
    append mode, truncate to 0, append each entry.

    Haskell: ``writeAllEntries`` (Secondary.hs:348-363).
    """
    with with_file(
        has_fs, fs_path_secondary_index_file(chunk), AppendMode(AllowExisting.ALLOW_EXISTING)
    ) as s_hnd:
        has_fs.h_truncate(s_hnd, 0)
        for entry in entries:
            append_entry(has_fs, s_hnd, entry)
