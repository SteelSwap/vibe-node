"""What the VolatileDB keeps in memory about each ``blocks-N.dat`` file.

Mirrors ``Ouroboros.Consensus.Storage.VolatileDB.Impl.FileInfo``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/VolatileDB/Impl/FileInfo.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``FileInfo.hs``).

Haskell's ``FileInfo`` is immutable; :func:`add_block` here adds the hash to
the file's set in place and returns the same object, to avoid copying a set
of up to 1000 hashes per block. Only the DB's appender and writer touch a
``FileInfo`` (under the append or write access of the lock), never a reader,
so the difference is not observable.
"""

from __future__ import annotations

from collections.abc import Iterable

from vibe.cardano.network.block import NO_MAX_SLOT_NO, MaxSlotNo
from vibe.cardano.storage.volatile_db.types import BlocksPerFile

__all__ = [
    "FileInfo",
    "add_block",
    "can_gc",
    "empty",
    "from_parsed_block_infos",
    "is_full",
    "max_slot_no_in_files",
]


class FileInfo:
    """The highest slot in a file and the hashes of its blocks.

    Haskell: ``data FileInfo blk = FileInfo { maxSlotNo :: !MaxSlotNo,
    hashes :: !(Set (HeaderHash blk)) }`` (FileInfo.hs:41-46).
    """

    __slots__ = ("hashes", "max_slot_no")

    def __init__(self, max_slot_no: MaxSlotNo, hashes: set[bytes]) -> None:
        self.max_slot_no = max_slot_no
        self.hashes = hashes

    def __repr__(self) -> str:
        return f"FileInfo(max_slot_no={self.max_slot_no!r}, blocks={len(self.hashes)})"


def empty() -> FileInfo:
    """Haskell: ``empty`` (FileInfo.hs:55-60)."""
    return FileInfo(NO_MAX_SLOT_NO, set())


def add_block(slot_no: int, hash: bytes, file_info: FileInfo) -> FileInfo:
    """Record a block of ``slot_no`` with ``hash`` (in place, see the module
    docstring).

    Haskell: ``addBlock`` (FileInfo.hs:62-68).
    """
    new = MaxSlotNo(slot_no)
    if file_info.max_slot_no < new:
        file_info.max_slot_no = new
    file_info.hashes.add(hash)
    return file_info


def from_parsed_block_infos(slots_and_hashes: Iterable[tuple[int, bytes]]) -> FileInfo:
    """The ``FileInfo`` of the blocks the parser accepted, given as
    ``(slot, hash)`` pairs.

    Haskell: ``fromParsedBlockInfos`` (FileInfo.hs:70-82).
    """
    info = empty()
    for slot, h in slots_and_hashes:
        add_block(slot, h, info)
    return info


def can_gc(file_info: FileInfo, slot: int) -> bool:
    """Whether every block of the file has a slot **less than** ``slot``. An
    empty file can always be collected.

    Haskell: ``canGC`` (FileInfo.hs:88-97).
    """
    latest = file_info.max_slot_no.slot
    return latest is None or latest < slot


def is_full(max_blocks_per_file: BlocksPerFile, file_info: FileInfo) -> bool:
    """Whether the file holds ``max_blocks_per_file`` blocks (distinct hashes).

    Haskell: ``isFull`` (FileInfo.hs:99-102).
    """
    return len(file_info.hashes) >= max_blocks_per_file.un_blocks_per_file


def max_slot_no_in_files(file_infos: Iterable[FileInfo]) -> MaxSlotNo:
    """The highest slot over the files (``foldMap maxSlotNo``, a ``max``).

    Haskell: ``maxSlotNoInFiles`` (FileInfo.hs:104-105).
    """
    best = NO_MAX_SLOT_NO
    for fi in file_infos:
        if best < fi.max_slot_no:
            best = fi.max_slot_no
    return best
