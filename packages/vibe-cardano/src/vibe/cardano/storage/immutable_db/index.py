"""The index abstraction: every primary/secondary index operation that touches
the files, bundled so a caching layer can sit in between.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Index.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Index.hs``).

:func:`file_backed_index` goes straight to the files; :func:`cached_index`
keeps the current chunk's indices and a small LRU of past chunks (memory-mapped
index files) in front of them, see :mod:`.cache`. :class:`CacheConfig` is
defined in :mod:`.cache` and re-exported here, as Index.hs:17 re-exports it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Protocol

from vibe.cardano.storage.fs.api import AllowExisting, Handle, HasFS
from vibe.cardano.storage.immutable_db import primary, secondary
from vibe.cardano.storage.immutable_db.api import SecondaryOffset
from vibe.cardano.storage.immutable_db.cache import CacheConfig, CacheEnv, new_env
from vibe.cardano.storage.immutable_db.chunks import ChunkInfo, ChunkNo, RelativeSlot
from vibe.cardano.storage.immutable_db.secondary import BlockSize, Entry
from vibe.cardano.storage.immutable_db.types import TraceCacheEvent, WithBlockSize

__all__ = [
    "CacheConfig",
    "CacheEnv",
    "FileBackedIndex",
    "Index",
    "cached_index",
    "file_backed_index",
    "read_entry",
    "read_offset",
]


class Index[H](Protocol):
    """The index operations the ImmutableDB uses, one method per field.

    Haskell: ``data Index m blk h = Index{...}`` (Index.hs:52-122). The
    ``Traversable t`` arguments are sequences here and results come back as
    lists in the same order.
    """

    def read_offsets(
        self, chunk: ChunkNo, rel_slots: Sequence[RelativeSlot]
    ) -> tuple[list[SecondaryOffset | None], tuple[SecondaryOffset, ...] | None]:
        """The offset of each slot (``None`` if empty), plus all the offsets of
        the chunk when it is the cached current chunk. See :func:`.primary.read_offsets`.

        Haskell: field ``readOffsets`` (Index.hs:59-65).
        """
        ...

    def read_first_filled_slot(self, chunk: ChunkNo) -> RelativeSlot | None:
        """See :func:`.primary.read_first_filled_slot`.

        Haskell: field ``readFirstFilledSlot`` (Index.hs:66-70).
        """
        ...

    def open_primary_index(self, chunk: ChunkNo, allow_existing: AllowExisting) -> Handle[H]:
        """See :func:`.primary.open`. Haskell: field ``openPrimaryIndex`` (Index.hs:71-76)."""
        ...

    def append_offsets(self, p_hnd: Handle[H], offsets: Sequence[SecondaryOffset]) -> None:
        """See :func:`.primary.append_offsets`.

        Haskell: field ``appendOffsets`` (Index.hs:77-83).
        """
        ...

    def read_entries(
        self, chunk: ChunkNo, to_read: Sequence[tuple[bool, SecondaryOffset]]
    ) -> list[tuple[Entry, BlockSize]]:
        """See :func:`.secondary.read_entries`. Haskell: field ``readEntries`` (Index.hs:84-90)."""
        ...

    def read_all_entries(
        self,
        secondary_offset: SecondaryOffset,
        chunk: ChunkNo,
        stop_after: Callable[[Entry], bool],
        chunk_file_size: int,
        is_ebb: bool,
    ) -> list[WithBlockSize[Entry]]:
        """See :func:`.secondary.read_all_entries`.

        Haskell: field ``readAllEntries`` (Index.hs:91-99).
        """
        ...

    def append_entry(self, chunk: ChunkNo, s_hnd: Handle[H], entry: WithBlockSize[Entry]) -> int:
        """See :func:`.secondary.append_entry`. Haskell: field ``appendEntry`` (Index.hs:100-106)."""
        ...

    def close(self) -> None:
        """Close the index and stop its background work, if any.

        Haskell: field ``close`` (Index.hs:107-112).
        """
        ...

    def restart(self, new_current_chunk: ChunkNo) -> None:
        """Restart a closed index at ``new_current_chunk``, dropping cached data.

        Haskell: field ``restart`` (Index.hs:113-121).
        """
        ...


def read_offset[H](
    index: Index[H], chunk: ChunkNo, rel_slot: RelativeSlot
) -> tuple[SecondaryOffset | None, tuple[SecondaryOffset, ...] | None]:
    """Haskell: ``readOffset`` (Index.hs:124-133)."""
    offsets, current = index.read_offsets(chunk, [rel_slot])
    return offsets[0], current


def read_entry[H](
    index: Index[H], chunk: ChunkNo, is_ebb: bool, slot_offset: SecondaryOffset
) -> tuple[Entry, BlockSize]:
    """Haskell: ``readEntry`` (Index.hs:135-145)."""
    return index.read_entries(chunk, [(is_ebb, slot_offset)])[0]


class FileBackedIndex[H]:
    """:class:`Index` reading and writing the index files directly, no cache.

    Haskell: ``fileBackedIndex`` (Index.hs:151-175).
    """

    def __init__(self, has_fs: HasFS[H], chunk_info: ChunkInfo) -> None:
        self.has_fs = has_fs
        self.chunk_info = chunk_info

    def read_offsets(
        self, chunk: ChunkNo, rel_slots: Sequence[RelativeSlot]
    ) -> tuple[list[SecondaryOffset | None], tuple[SecondaryOffset, ...] | None]:
        """``(,Nothing) <$> Primary.readOffsets`` (Index.hs:159-161)."""
        return primary.read_offsets(self.has_fs, chunk, rel_slots), None

    def read_first_filled_slot(self, chunk: ChunkNo) -> RelativeSlot | None:
        """``Primary.readFirstFilledSlot`` (Index.hs:162)."""
        return primary.read_first_filled_slot(self.has_fs, self.chunk_info, chunk)

    def open_primary_index(self, chunk: ChunkNo, allow_existing: AllowExisting) -> Handle[H]:
        """``Primary.open`` (Index.hs:163)."""
        return primary.open(self.has_fs, chunk, allow_existing)

    def append_offsets(self, p_hnd: Handle[H], offsets: Sequence[SecondaryOffset]) -> None:
        """``Primary.appendOffsets`` (Index.hs:164)."""
        primary.append_offsets(self.has_fs, p_hnd, offsets)

    def read_entries(
        self, chunk: ChunkNo, to_read: Sequence[tuple[bool, SecondaryOffset]]
    ) -> list[tuple[Entry, BlockSize]]:
        """``Secondary.readEntries`` (Index.hs:165)."""
        return secondary.read_entries(self.has_fs, chunk, to_read)

    def read_all_entries(
        self,
        secondary_offset: SecondaryOffset,
        chunk: ChunkNo,
        stop_after: Callable[[Entry], bool],
        chunk_file_size: int,
        is_ebb: bool,
    ) -> list[WithBlockSize[Entry]]:
        """``Secondary.readAllEntries`` (Index.hs:166)."""
        return secondary.read_all_entries(
            self.has_fs, secondary_offset, chunk, stop_after, chunk_file_size, is_ebb
        )

    def append_entry(self, chunk: ChunkNo, s_hnd: Handle[H], entry: WithBlockSize[Entry]) -> int:
        """``Secondary.appendEntry`` without the block size (Index.hs:167-168)."""
        return secondary.append_entry(self.has_fs, s_hnd, entry.without_block_size)

    def close(self) -> None:
        """Nothing to do (Index.hs:169-170)."""

    def restart(self, new_current_chunk: ChunkNo) -> None:
        """Nothing to do (Index.hs:171)."""


def file_backed_index[H](has_fs: HasFS[H], chunk_info: ChunkInfo) -> FileBackedIndex[H]:
    """Haskell: ``fileBackedIndex`` (Index.hs:151-175)."""
    return FileBackedIndex(has_fs, chunk_info)


def cached_index[H](
    has_fs: HasFS[H],
    tracer: Callable[[TraceCacheEvent], None] | None,
    cache_config: CacheConfig,
    chunk_info: ChunkInfo,
    chunk: ChunkNo,
    *,
    spawn: Callable[[Callable[[], None]], object] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> CacheEnv[H]:
    """The :class:`Index` that caches the current chunk ``chunk`` and up to
    ``cache_config.past_chunks_to_cache`` past chunks.

    Haskell forks the expiry thread in its ``ResourceRegistry``; here
    ``spawn`` is called with :meth:`~.cache.CacheEnv.expire_unused_chunks`
    (now and after each restart). Without ``spawn`` the caller runs that loop
    itself, or nothing expires (the LRU bound still holds).

    Haskell: ``cachedIndex`` (Index.hs:181-217) over ``Cache.newEnv``.
    """
    return new_env(has_fs, tracer, cache_config, chunk_info, chunk, spawn=spawn, clock=clock)
