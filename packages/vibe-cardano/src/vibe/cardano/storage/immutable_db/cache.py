"""The index cache: the current chunk's indices in memory, plus a small LRU
of past chunks whose index files are memory-mapped.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Cache``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Index/Cache.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Cache.hs``).

The structure, the LRU and the expiry are Haskell's: the current chunk is
always cached and every append goes through the cache, so it is never stale;
up to ``past_chunks_to_cache`` past chunks are kept, the least recently used
one is evicted when a miss overflows the cache, and a background function
drops past chunks unused for ``expire_unused_after`` seconds.

**Deviation (technology decision A4, recorded in ``docs/specs/gaps/storage.md``).**
Haskell decodes a past chunk's two index files into a ``PrimaryIndex`` and a
``Vector`` of entries (roughly 1 MB per chunk, so its default of 250 past
chunks costs about 250 MB). Here a :class:`PastChunkInfo` is an ``mmap`` of
the ``.primary`` and ``.secondary`` files, read in place by the ``*_in``
readers of :mod:`.primary` and :mod:`.secondary`: a cached past chunk costs a
few hundred bytes of Python heap plus the file pages a lookup touches, which
the kernel can drop at any time. The current chunk keeps its offsets and its
secondary index bytes in memory (``array`` and ``bytearray``), as Haskell
keeps two ``StrictSeq``\\ s. :data:`~.impl.DEFAULT_CACHE_CONFIG` caches 16
past chunks instead of 250, for the reason given there.

Every read of cached data happens under the cache lock (Haskell's
``cacheVar`` ``MVar``), so an evicted or expired ``mmap`` is never read after
it is closed. Loading a missed chunk happens outside the lock, as in Haskell.
Because touching a mapped page past the end of a truncated file raises
``SIGBUS`` (Haskell's decoded copies can at worst be stale), :meth:`CacheEnv.close`
also waits for in-flight loads and drops what they mapped, and a miss while
the cache is closed reads the files into bytes instead of mapping them: once
``close`` returns, no mapping of an index file exists until :meth:`CacheEnv.restart`.
"""

from __future__ import annotations

import array
import mmap
import struct
import threading
import time
from collections.abc import Buffer, Callable, Sequence
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import (
    AllowExisting,
    FsPath,
    Handle,
    HasFS,
    ReadMode,
    h_get_all,
    with_file,
)
from vibe.cardano.storage.fs.io import HandleOS
from vibe.cardano.storage.immutable_db import primary, secondary
from vibe.cardano.storage.immutable_db.api import InvalidFileError, SecondaryOffset
from vibe.cardano.storage.immutable_db.chunks import (
    ChunkInfo,
    ChunkNo,
    RelativeSlot,
    assert_relative_slot_in_chunk,
    first_block_or_ebb,
    mk_relative_slot,
    next_chunk_no,
    relative_slot_is_ebb,
)
from vibe.cardano.storage.immutable_db.secondary import (
    BLOCK_OFFSET_SIZE,
    ENTRY_SIZE,
    BlockSize,
    Entry,
    get_entry,
    put_entry,
)
from vibe.cardano.storage.immutable_db.types import (
    EBB,
    TraceCacheEvent,
    TraceCurrentChunkHit,
    TracePastChunkEvict,
    TracePastChunkHit,
    TracePastChunkMiss,
    TracePastChunksExpired,
    WithBlockSize,
)
from vibe.cardano.storage.immutable_db.util import (
    byte_view,
    fs_path_chunk_file,
    fs_path_primary_index_file,
    fs_path_secondary_index_file,
)
from vibe.core import stm
from vibe.core.resource_registry import MaskedLock, general_bracket

__all__ = [
    "CacheConfig",
    "CacheEnv",
    "Cached",
    "CurrentChunkInfo",
    "PastChunkInfo",
    "add_past_chunk_info",
    "check_invariants",
    "empty_cached",
    "empty_current_chunk_info",
    "evict_if_necessary",
    "load_current_chunk_info",
    "load_past_chunk_info",
    "lookup_past_chunk_info",
    "new_env",
    "open_chunk",
]

_BLOCK_OFFSET = struct.Struct(">Q")
"""A secondary entry's leading ``blockOffset`` (Secondary.hs:111-122)."""


@dataclass(frozen=True, slots=True)
class CacheConfig:
    """How many past chunks' indices the cached index keeps, and for how long.

    ``past_chunks_to_cache`` excludes the current chunk and must be > 0.
    ``expire_unused_after`` is in seconds (Haskell ``DiffTime``). The node's
    default is :data:`~.impl.DEFAULT_CACHE_CONFIG`.

    Haskell: ``CacheConfig{pastChunksToCache, expireUnusedAfter}``
    (Cache.hs:104-113), re-exported by Index.hs:17.
    """

    past_chunks_to_cache: int
    expire_unused_after: float


# ---------------------------------------------------------------------------
# Chunk infos
# ---------------------------------------------------------------------------


@dataclass(slots=True, eq=False)
class CurrentChunkInfo:
    """The indices of the chunk being appended to, in memory.

    Haskell keeps ``StrictSeq``\\ s of offsets and of decoded
    ``WithBlockSize Entry`` values. Here the offsets are an ``array('I')``,
    the entries are the secondary index file's bytes (``ENTRY_SIZE`` per
    entry, decoded on read) and the block sizes an ``array('I')``. Mutated in
    place by the appends, under the cache lock.

    Haskell: ``CurrentChunkInfo{currentChunkNo, currentChunkOffsets,
    currentChunkEntries}`` (Cache.hs:118-127).

    Attributes:
        chunk_no: The chunk.
        offsets: The primary index offsets, starting with 0.
        entries: The secondary index entries, back to back.
        block_sizes: The block size of each entry.
        first_is_ebb: Whether the first entry is an EBB (only the first can be).
    """

    chunk_no: ChunkNo
    offsets: array.array[int]
    entries: bytearray
    block_sizes: array.array[int]
    first_is_ebb: bool
    _offsets_tuple: tuple[SecondaryOffset, ...] | None = None

    def offsets_tuple(self) -> tuple[SecondaryOffset, ...]:
        """The offsets as an immutable tuple (``Just currentChunkOffsets`` of
        ``readOffsets``), rebuilt only after an append.
        """
        if self._offsets_tuple is None:
            self._offsets_tuple = tuple(self.offsets)
        return self._offsets_tuple

    @property
    def nb_entries(self) -> int:
        return len(self.block_sizes)

    def entry(self, i: int) -> tuple[Entry, int]:
        """Entry ``i`` and its block size."""
        return get_entry(self.entries, i * ENTRY_SIZE, i == 0 and self.first_is_ebb), (
            self.block_sizes[i]
        )


def empty_current_chunk_info(chunk: ChunkNo) -> CurrentChunkInfo:
    """Offsets ``[0]``, no entries. Haskell: ``emptyCurrentChunkInfo`` (Cache.hs:129-135)."""
    return CurrentChunkInfo(chunk, array.array("I", [0]), bytearray(), array.array("I"), False)


class PastChunkInfo:
    """The indices of a past chunk: its whole ``.primary`` and ``.secondary``
    files, memory-mapped read-only (bytes when the file system is not the real
    one, or the file is empty), plus what the entries need to know their block
    sizes.

    Haskell: ``PastChunkInfo{pastChunkOffsets :: PrimaryIndex,
    pastChunkEntries :: Vector (WithBlockSize Entry)}`` (Cache.hs:153-161),
    decoded in memory there.
    """

    __slots__ = (
        "chunk_file_size",
        "chunk_no",
        "first_is_ebb",
        "nb_entries",
        "primary",
        "secondary",
    )

    def __init__(
        self,
        chunk_no: ChunkNo,
        primary_buf: Buffer,
        secondary_buf: Buffer,
        chunk_file_size: int,
        first_is_ebb: bool,
    ) -> None:
        self.chunk_no = chunk_no
        self.primary = primary_buf
        self.secondary = secondary_buf
        self.chunk_file_size = chunk_file_size
        self.first_is_ebb = first_is_ebb
        with byte_view(secondary_buf) as view:
            self.nb_entries = len(view) // ENTRY_SIZE

    def entry(self, i: int) -> tuple[Entry, int]:
        """Entry ``i`` and its block size: the next entry's offset minus its
        own, or the chunk file size minus it for the last entry (``Word32``
        arithmetic, as ``readAllEntries`` computes them when Haskell loads the
        chunk, Secondary.hs:263-315).
        """
        with byte_view(self.secondary) as view:
            entry = get_entry(view, i * ENTRY_SIZE, i == 0 and self.first_is_ebb)
            nxt = (i + 1) * ENTRY_SIZE
            if nxt + BLOCK_OFFSET_SIZE <= len(view):
                (after,) = _BLOCK_OFFSET.unpack_from(view, nxt)
            else:
                after = self.chunk_file_size
        return entry, (after - entry.block_offset) & 0xFFFFFFFF

    def close(self) -> None:
        """Unmap the files. Idempotent."""
        for buf in (self.primary, self.secondary):
            if isinstance(buf, mmap.mmap):
                buf.close()


def _map_file[H](has_fs: HasFS[H], path: FsPath, use_mmap: bool = True) -> Buffer:
    """The whole file at ``path``: a read-only ``mmap`` on the real file system
    (``trackfd=False``: the mapping holds no descriptor), else (or if not
    ``use_mmap``) its bytes.
    """
    with with_file(has_fs, path, ReadMode()) as h:
        size = has_fs.h_get_size(h)
        raw = h.handle_raw
        if use_mmap and isinstance(raw, HandleOS) and size > 0:
            with raw.lock:
                return mmap.mmap(raw.open_fd("mmap"), size, access=mmap.ACCESS_READ, trackfd=False)
        return h_get_all(has_fs, h)


def _first_is_ebb(chunk_info: ChunkInfo, chunk: ChunkNo, primary_buf: Buffer) -> bool:
    """Whether the chunk starts with an EBB: relative slot 0 is in the index,
    filled, and an EBB slot.

    Haskell: ``firstIsEBB`` of ``readPrimaryIndex`` (Cache.hs:511-531).
    """
    first = first_block_or_ebb(chunk_info, chunk)
    filled = primary.read_offsets_in(primary_buf, chunk, [first])[0] is not None
    return filled and relative_slot_is_ebb(first)


def _first_is_ebb_loaded(chunk_info: ChunkInfo, index: primary.PrimaryIndex) -> bool:
    """:func:`_first_is_ebb` on a loaded index (Cache.hs:519-531)."""
    first = first_block_or_ebb(chunk_info, index.chunk_no)
    return (
        primary.contains_slot(index, first)
        and primary.is_filled_slot(index, first)
        and relative_slot_is_ebb(first)
    )


def _chunk_file_size[H](has_fs: HasFS[H], chunk: ChunkNo) -> int:
    """``withFile hasFS chunkFile ReadMode hGetSize`` (Cache.hs:543-544)."""
    with with_file(has_fs, fs_path_chunk_file(chunk), ReadMode()) as e_hnd:
        return has_fs.h_get_size(e_hnd)


def load_current_chunk_info[H](
    has_fs: HasFS[H], chunk_info: ChunkInfo, chunk: ChunkNo
) -> CurrentChunkInfo:
    """The current chunk's indices from its files, or empty ones if its
    primary index does not exist yet.

    Haskell: ``loadCurrentChunkInfo`` (Cache.hs:559-591), via
    ``readPrimaryIndex`` and ``readSecondaryIndex`` (Cache.hs:511-557).
    """
    if not has_fs.does_file_exist(fs_path_primary_index_file(chunk)):
        return empty_current_chunk_info(chunk)
    index = primary.load(has_fs, chunk)
    first_is_ebb = _first_is_ebb_loaded(chunk_info, index)
    chunk_file_size = _chunk_file_size(has_fs, chunk)
    with with_file(has_fs, fs_path_secondary_index_file(chunk), ReadMode()) as s_hnd:
        data = h_get_all(has_fs, s_hnd)
    entries = secondary.read_all_entries_in(
        data, 0, chunk, lambda _e: False, chunk_file_size, first_is_ebb
    )
    return CurrentChunkInfo(
        chunk,
        index.offsets,
        bytearray(data[: len(entries) * ENTRY_SIZE]),
        array.array("I", (e.block_size for e in entries)),
        first_is_ebb,
    )


def load_past_chunk_info[H](
    has_fs: HasFS[H], chunk_info: ChunkInfo, chunk: ChunkNo, *, use_mmap: bool = True
) -> PastChunkInfo:
    """Map a past chunk's index files (read them into bytes if not
    ``use_mmap``) and check them as Haskell's loader does: a bad primary index
    raises its ``InvalidFileError``, and so does a secondary index ending in a
    partial entry.

    Haskell: ``loadPastChunkInfo`` (Cache.hs:593-612).
    """
    primary_buf = _map_file(has_fs, fs_path_primary_index_file(chunk), use_mmap)
    secondary_buf: Buffer = b""
    try:
        primary.check_in(primary_buf, chunk)
        first_is_ebb = _first_is_ebb(chunk_info, chunk, primary_buf)
        chunk_file_size = _chunk_file_size(has_fs, chunk)
        secondary_buf = _map_file(has_fs, fs_path_secondary_index_file(chunk), use_mmap)
        with byte_view(secondary_buf) as view:
            partial = len(view) % ENTRY_SIZE
        if partial:
            # readAllEntries' "not enough bytes" (Secondary.hs:263-315).
            raise InvalidFileError(fs_path_secondary_index_file(chunk), "not enough bytes")
    except BaseException:
        PastChunkInfo(chunk, primary_buf, secondary_buf, 0, False).close()
        raise
    return PastChunkInfo(chunk, primary_buf, secondary_buf, chunk_file_size, first_is_ebb)


def _to_past_chunk_info[H](has_fs: HasFS[H], current: CurrentChunkInfo) -> PastChunkInfo:
    """The chunk that stops being current, as a past chunk: its (now
    finalised) files are mapped. The chunk file size is the end of its last
    block, from the cached block sizes.

    Haskell: ``toPastChunkInfo`` (Cache.hs:137-151), which converts the
    in-memory sequences instead.
    """
    chunk = current.chunk_no
    n = current.nb_entries
    size = 0
    if n:
        last, block_size = current.entry(n - 1)
        size = last.block_offset + block_size
    primary_buf = _map_file(has_fs, fs_path_primary_index_file(chunk))
    try:
        secondary_buf = _map_file(has_fs, fs_path_secondary_index_file(chunk))
    except BaseException:
        PastChunkInfo(chunk, primary_buf, b"", 0, False).close()
        raise
    return PastChunkInfo(chunk, primary_buf, secondary_buf, size, current.first_is_ebb)


# ---------------------------------------------------------------------------
# The cached data (Cache.hs:163-387)
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class Cached:
    """What the cache holds. Mutated in place under the cache lock.

    ``past_chunks_info`` maps a chunk to ``(last_used, info)``; ``last_used``
    is a ``time.monotonic`` reading (Haskell ``LastUsed Time``) and the LRU
    priority, as the ``IntPSQ`` priority in Haskell.

    Haskell: ``Cached{currentChunk, currentChunkInfo, pastChunksInfo,
    nbPastChunks}`` (Cache.hs:170-211).
    """

    current_chunk: ChunkNo
    current_chunk_info: CurrentChunkInfo
    past_chunks_info: dict[ChunkNo, tuple[float, PastChunkInfo]]
    nb_past_chunks: int


def empty_cached(current_chunk: ChunkNo, current_chunk_info: CurrentChunkInfo) -> Cached:
    """Haskell: ``emptyCached`` (Cache.hs:376-387)."""
    return Cached(current_chunk, current_chunk_info, {}, 0)


def check_invariants(past_chunks_to_cache: int, cached: Cached) -> str | None:
    """The first broken invariant, or ``None``: every past chunk is before the
    current one, at most ``past_chunks_to_cache`` are cached, and
    ``nb_past_chunks`` counts them.

    Haskell: ``checkInvariants`` (Cache.hs:213-242).
    """
    for past in cached.past_chunks_info:
        if not past < cached.current_chunk:
            return f"past chunk ({past}) >= current chunk ({cached.current_chunk})"
    size = len(cached.past_chunks_info)
    if size > past_chunks_to_cache:
        return f"PSQ.size pastChunksInfo ({size}) > pastChunksToCache ({past_chunks_to_cache})"
    if cached.nb_past_chunks != size:
        return f"nbPastChunks ({cached.nb_past_chunks}) /= PSQ.size pastChunksInfo ({size})"
    return None


def add_past_chunk_info(
    chunk: ChunkNo, last_used: float, info: PastChunkInfo, cached: Cached
) -> PastChunkInfo | None:
    """Store ``info`` for ``chunk`` with priority ``last_used``, without
    trimming. Returns the info it replaced (two concurrent misses of the same
    chunk both add it), which the caller closes.

    PRECONDITION: ``chunk < cached.current_chunk``.

    Haskell: ``addPastChunkInfo`` (Cache.hs:244-279).
    """
    previous = cached.past_chunks_info.get(chunk)
    cached.past_chunks_info[chunk] = (last_used, info)
    if previous is None:
        cached.nb_past_chunks += 1
        return None
    return previous[1]


def evict_if_necessary(
    max_nb_past_chunks: int, cached: Cached
) -> tuple[ChunkNo, PastChunkInfo] | None:
    """Evict the least recently used past chunk if there is one too many;
    return it so the caller can trace and close it. Equal priorities evict
    the lower chunk first.

    PRECONDITION: at most one chunk too many.

    Haskell: ``evictIfNecessary`` (Cache.hs:281-316), ``PSQ.minView``.
    """
    if cached.nb_past_chunks <= max_nb_past_chunks:
        return None
    chunk = min(cached.past_chunks_info, key=lambda c: (cached.past_chunks_info[c][0], c))
    _, info = cached.past_chunks_info.pop(chunk)
    cached.nb_past_chunks = max_nb_past_chunks
    return chunk, info


def lookup_past_chunk_info(
    chunk: ChunkNo, last_used: float, cached: Cached
) -> PastChunkInfo | None:
    """The cached past chunk, its priority bumped to ``last_used``.

    Haskell: ``lookupPastChunkInfo`` (Cache.hs:318-335).
    """
    found = cached.past_chunks_info.get(chunk)
    if found is None:
        return None
    cached.past_chunks_info[chunk] = (last_used, found[1])
    return found[1]


def open_chunk(
    chunk: ChunkNo,
    last_used: float,
    new_current_chunk_info: CurrentChunkInfo,
    previous_as_past: Callable[[], PastChunkInfo],
    cached: Cached,
) -> PastChunkInfo | None:
    """Make ``chunk`` the current chunk: reload it if it already is, or move
    to the next chunk, caching the previous one as the most recently used
    past chunk (clients in sync with us still read it). Returns a past chunk
    info it replaced, if any, for the caller to close.

    ``previous_as_past`` builds the previous chunk's :class:`PastChunkInfo`
    (``toPastChunkInfo``); it is only called when moving on.

    Raises ``RuntimeError`` for any other chunk (Haskell's ``error``).

    Haskell: ``openChunk`` (Cache.hs:337-374).
    """
    if cached.current_chunk == chunk:
        cached.current_chunk_info = new_current_chunk_info
        return None
    if next_chunk_no(cached.current_chunk) == chunk:
        previous = cached.current_chunk
        replaced = cached.past_chunks_info.get(previous)
        cached.past_chunks_info[previous] = (last_used, previous_as_past())
        cached.current_chunk = chunk
        cached.current_chunk_info = new_current_chunk_info
        cached.nb_past_chunks += 1
        return None if replaced is None else replaced[1]
    raise RuntimeError(f"Going from chunk {cached.current_chunk} to {chunk}")


def _close_dropped(
    replaced: PastChunkInfo | None, evicted: tuple[ChunkNo, PastChunkInfo] | None
) -> None:
    """Unmap the infos a cache update dropped. Called under the cache lock, so
    that no mapping outlives :meth:`CacheEnv.close` (ours, see there).
    """
    if replaced is not None:
        replaced.close()
    if evicted is not None:
        evicted[1].close()


# ---------------------------------------------------------------------------
# The environment and its operations
# ---------------------------------------------------------------------------


class CacheEnv[H]:
    """The cached index: an :class:`~.index.Index` whose methods read and
    update the cache.

    Synchronous and thread-safe: ``_lock`` is Haskell's ``cacheVar`` ``MVar``.
    The expiry loop is :meth:`expire_unused_chunks`, which the caller runs in a
    background thread (``spawn``, if given, is called with it here and on
    :meth:`restart`, as Haskell forks it with ``forkLinkedThread``).

    Ours, for the mappings (no Haskell counterpart): ``_generation`` changes on
    every :meth:`close` and :meth:`restart`, ``_loading`` counts the misses
    mapping files outside the lock, and ``_closed`` is set from :meth:`close`
    to :meth:`restart`. See :meth:`_with_chunk_info`.

    Haskell: ``CacheEnv{hasFS, registry, tracer, cacheVar, cacheConfig,
    bgThreadVar, chunkInfo}`` (Cache.hs:389-399) and the operations of
    Cache.hs:677-957.
    """

    def __init__(
        self,
        has_fs: HasFS[H],
        tracer: Callable[[TraceCacheEvent], None] | None,
        cache_config: CacheConfig,
        chunk_info: ChunkInfo,
        chunk: ChunkNo,
        *,
        spawn: Callable[[Callable[[], None]], object] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if cache_config.past_chunks_to_cache <= 0:
            raise ValueError("pastChunksToCache must be > 0")
        self.has_fs = has_fs
        self.tracer = tracer
        self.cache_config = cache_config
        self.chunk_info = chunk_info
        self.clock = clock
        self._spawn = spawn
        self._lock = MaskedLock()
        self._generation = 0
        # The misses mapping files outside the lock: a ``TVar`` that
        # :meth:`close` waits on with an STM ``retry`` (M7.7.12f row 11).
        self._loading = stm.TVar(0)
        self._closed = False
        self._cached = empty_cached(chunk, load_current_chunk_info(has_fs, chunk_info, chunk))
        self._stop = threading.Event()
        if spawn is not None:
            spawn(self.expire_unused_chunks)

    # -- helpers -------------------------------------------------------------

    def _trace(self, event: TraceCacheEvent) -> None:
        if self.tracer is not None:
            self.tracer(event)

    def check_invariants(self) -> str | None:
        """:func:`check_invariants` on the current contents."""
        with self._lock:
            return check_invariants(self.cache_config.past_chunks_to_cache, self._cached)

    def cached_chunks(self) -> tuple[ChunkNo, tuple[ChunkNo, ...]]:
        """The current chunk and the cached past chunks (for tests and metrics)."""
        with self._lock:
            return self._cached.current_chunk, tuple(sorted(self._cached.past_chunks_info))

    def _with_chunk_info[R](
        self, chunk: ChunkNo, f: Callable[[CurrentChunkInfo | PastChunkInfo], R]
    ) -> R:
        """Run ``f`` on the chunk's cached info under the lock, loading the
        chunk's files first on a miss.

        Haskell: ``getChunkInfo`` (Cache.hs:614-672); ``f`` is what Haskell's
        callers do with the returned info.

        Ours (the mappings): a miss maps the files outside the lock, counted
        in ``_loading`` so that :meth:`close` waits for it. If the cache was
        closed or restarted meanwhile (``_generation`` changed), the mapping
        is dropped and the lookup starts again, so no mapping made before a
        ``close`` survives it. While the cache is closed, a miss reads the
        files into bytes and does not cache them: the files may be being
        truncated, which bytes survive and a mapping does not. Haskell would
        cache the decoded chunk; only the trace differs (no eviction events in
        that window).
        """
        while True:
            last_used = self.clock()
            with self._lock:
                cached = self._cached
                if chunk == cached.current_chunk:
                    event: TraceCacheEvent = TraceCurrentChunkHit(chunk, cached.nb_past_chunks)
                    result = f(cached.current_chunk_info)
                    hit = True
                elif (info := lookup_past_chunk_info(chunk, last_used, cached)) is not None:
                    event = TracePastChunkHit(chunk, cached.nb_past_chunks)
                    result = f(info)
                    hit = True
                else:
                    event = TracePastChunkMiss(chunk, cached.nb_past_chunks)
                    hit = False
                    generation = self._generation
                    closed = self._closed
            self._trace(event)
            if hit:
                return result
            if closed:
                info = load_past_chunk_info(self.has_fs, self.chunk_info, chunk, use_mmap=False)
                return f(info)
            # Miss: load the whole indices without holding the lock, counted
            # in ``_loading`` from a masked acquire to a masked release, so
            # no throw can leave the count behind for :meth:`close` to wait
            # on (M7.7.12f row 11: the trace that ran between the count and
            # its ``try`` let one do that).
            (done, result), _ = general_bracket(
                lambda: self._count_load(generation),
                self._uncount_load,
                lambda counted: (
                    self._load_and_add(chunk, generation, f) if counted else (False, None)
                ),
            )
            if done:
                return result

    def _count_load(self, generation: int) -> bool:
        """Count a miss about to map its files; ``False`` if the cache closed or restarted since."""
        with self._lock:
            if self._closed or generation != self._generation:
                return False
            loading = self._loading
            stm.atomically(lambda tx: tx.write(loading, tx.read(loading) + 1))
            return True

    def _uncount_load(self, counted: bool, _exit_case: object) -> None:
        """Uncount a miss's load (masked; one ``atomically`` without a ``retry``, never interrupted)."""
        if counted:
            loading = self._loading
            stm.atomically(lambda tx: tx.write(loading, tx.read(loading) - 1))

    def _load_and_add[R](
        self,
        chunk: ChunkNo,
        generation: int,
        f: Callable[[CurrentChunkInfo | PastChunkInfo], R],
    ) -> tuple[bool, R | None]:
        """Map the chunk's indices and cache them; ``(False, None)`` if the cache closed meanwhile."""
        info = load_past_chunk_info(self.has_fs, self.chunk_info, chunk)
        last_used = self.clock()
        max_past = self.cache_config.past_chunks_to_cache
        with self._lock:
            current = generation == self._generation
            if current:
                replaced = add_past_chunk_info(chunk, last_used, info, self._cached)
                evicted = evict_if_necessary(max_past, self._cached)
                try:
                    result = f(info)
                finally:
                    _close_dropped(replaced, evicted)
            else:
                info.close()
        if not current:
            return False, None
        if evicted is not None:
            self._trace(TracePastChunkEvict(evicted[0], max_past))
        return True, result

    # -- background expiry (Cache.hs:442-506) ----------------------------------

    def garbage_collect(self, now: float) -> TracePastChunksExpired | None:
        """One expiry pass: drop every past chunk last used at or before
        ``now - expire_unused_after``.

        Haskell: ``garbageCollect`` of ``expireUnusedChunks``
        (Cache.hs:462-505), ``PSQ.atMostView``.
        """
        limit = now - self.cache_config.expire_unused_after
        with self._lock:
            cached = self._cached
            expired = sorted(
                c for c, (used, _) in cached.past_chunks_info.items() if used <= limit
            )
            for c in expired:
                cached.past_chunks_info.pop(c)[1].close()
            cached.nb_past_chunks -= len(expired)
            nb = cached.nb_past_chunks
        return TracePastChunksExpired(tuple(expired), nb) if expired else None

    def expire_unused_chunks(self) -> None:
        """Expire unused past chunks every ``expire_unused_after`` seconds
        until :meth:`close`. Blocking: run it in a background thread.

        Haskell: ``expireUnusedChunks`` (Cache.hs:446-461), a ``forever`` loop
        cancelled by ``close``.
        """
        stop = self._stop
        while True:
            event = self.garbage_collect(self.clock())
            if event is not None:
                self._trace(event)
            if stop.wait(self.cache_config.expire_unused_after):
                return

    # -- the Index record (Index.hs:197-217) -------------------------------

    def close(self) -> None:
        """Stop the expiry loop and unmap the past chunks. Idempotent.

        Haskell: ``close`` (Cache.hs:678-685) cancels the thread. The rest is
        ours: a mapping must not outlive a truncation of its file, which
        ``deleteAfter`` and validation do after closing the index, and readers
        do not take the DB lock (``withOpenState``). So this also waits for
        the misses mapping files outside the lock, which then drop their
        mappings, and until :meth:`restart` misses read bytes instead.
        """
        self._stop.set()
        with self._lock:
            self._closed = True
            self._generation += 1
        # No miss is counted from here on; wait for the counted ones (an STM
        # ``retry``, interruptible: a second ``close`` finishes the job).
        loading = self._loading
        stm.atomically(lambda tx: stm.check(tx.read(loading) == 0), max_retries=stm.BLOCKING)
        with self._lock:
            cached = self._cached
            for _, info in cached.past_chunks_info.values():
                info.close()
            cached.past_chunks_info.clear()
            cached.nb_past_chunks = 0

    def restart(self, new_current_chunk: ChunkNo) -> None:
        """Drop everything cached, load ``new_current_chunk`` and start the
        expiry loop again (through ``spawn``, or by the caller).

        PRECONDITION: :meth:`close` was called. Raises ``RuntimeError``
        otherwise, as Haskell's ``userError "background thread still
        running"``.

        Haskell: ``restart`` (Cache.hs:687-710).
        """
        current = load_current_chunk_info(self.has_fs, self.chunk_info, new_current_chunk)
        with self._lock:
            old = self._cached
            if not self._stop.is_set():
                raise RuntimeError("background thread still running")
            self._cached = empty_cached(new_current_chunk, current)
            for _, info in old.past_chunks_info.values():
                info.close()
            self._stop = threading.Event()
            self._generation += 1
            self._closed = False
        if self._spawn is not None:
            self._spawn(self.expire_unused_chunks)

    def read_offsets(
        self, chunk: ChunkNo, rel_slots: Sequence[RelativeSlot]
    ) -> tuple[list[SecondaryOffset | None], tuple[SecondaryOffset, ...] | None]:
        """Haskell: ``readOffsets`` (Cache.hs:716-758)."""

        def go(
            info: CurrentChunkInfo | PastChunkInfo,
        ) -> tuple[list[SecondaryOffset | None], tuple[SecondaryOffset, ...] | None]:
            if isinstance(info, PastChunkInfo):
                return primary.read_offsets_in(info.primary, chunk, rel_slots), None
            offsets = info.offsets
            out: list[SecondaryOffset | None] = []
            for rel_slot in rel_slots:
                s = assert_relative_slot_in_chunk(chunk, rel_slot)
                if s + 1 < len(offsets) and offsets[s] != offsets[s + 1]:
                    out.append(offsets[s])
                else:
                    out.append(None)
            return out, info.offsets_tuple()

        return self._with_chunk_info(chunk, go)

    def read_first_filled_slot(self, chunk: ChunkNo) -> RelativeSlot | None:
        """Haskell: ``readFirstFilledSlot`` (Cache.hs:760-783)."""

        def go(info: CurrentChunkInfo | PastChunkInfo) -> RelativeSlot | None:
            if isinstance(info, PastChunkInfo):
                return primary.first_filled_slot_in(info.primary, self.chunk_info, chunk)
            for i, offset in enumerate(info.offsets):
                if offset != 0:
                    return mk_relative_slot(self.chunk_info, chunk, i - 1)
            return None

        return self._with_chunk_info(chunk, go)

    def open_primary_index(self, chunk: ChunkNo, allow_existing: AllowExisting) -> Handle[H]:
        """Open the primary index of the chunk that becomes current, and make
        it current in the cache.

        Haskell: ``openPrimaryIndex`` (Cache.hs:785-819).
        """
        last_used = self.clock()
        p_hnd = primary.open(self.has_fs, chunk, allow_existing)
        try:
            if allow_existing is AllowExisting.MUST_BE_NEW:
                new_current = empty_current_chunk_info(chunk)
            else:
                new_current = load_current_chunk_info(self.has_fs, self.chunk_info, chunk)
            # The appender is the only caller, so the current chunk cannot
            # change under us; the previous chunk's files are mapped here.
            previous = self._cached.current_chunk_info
            past: list[PastChunkInfo] = []
            if next_chunk_no(previous.chunk_no) == chunk:
                past.append(_to_past_chunk_info(self.has_fs, previous))
            max_past = self.cache_config.past_chunks_to_cache
            try:
                with self._lock:
                    replaced = open_chunk(
                        chunk, last_used, new_current, lambda: past.pop(), self._cached
                    )
                    evicted = evict_if_necessary(max_past, self._cached)
                    _close_dropped(replaced, evicted)
            finally:
                for unused in past:
                    unused.close()
            if evicted is not None:
                self._trace(TracePastChunkEvict(evicted[0], max_past))
        except BaseException:
            self.has_fs.h_close(p_hnd)
            raise
        return p_hnd

    def append_offsets(self, p_hnd: Handle[H], offsets: Sequence[SecondaryOffset]) -> None:
        """Haskell: ``appendOffsets`` (Cache.hs:821-841)."""
        primary.append_offsets(self.has_fs, p_hnd, offsets)
        with self._lock:
            info = self._cached.current_chunk_info
            info.offsets.extend(offsets)
            info._offsets_tuple = None

    def read_entries(
        self, chunk: ChunkNo, to_read: Sequence[tuple[bool, SecondaryOffset]]
    ) -> list[tuple[Entry, BlockSize]]:
        """The entry at each offset with its block size (never ``LastEntry``:
        the cache knows every block size). The ``is_ebb`` flags are ignored;
        only a chunk's first entry can be an EBB and the cache knows whether
        it is. A missing entry raises :class:`~.api.InvalidFileError`.

        Haskell: ``readEntries`` (Cache.hs:847-889).
        """

        def go(info: CurrentChunkInfo | PastChunkInfo) -> list[tuple[Entry, BlockSize]]:
            out: list[tuple[Entry, BlockSize]] = []
            n = info.nb_entries
            for _is_ebb, offset in to_read:
                i = offset // ENTRY_SIZE
                if i >= n:
                    raise InvalidFileError(
                        fs_path_secondary_index_file(chunk), f"no entry missing for {offset}"
                    )
                out.append(info.entry(i))
            return out

        return self._with_chunk_info(chunk, go)

    def read_all_entries(
        self,
        secondary_offset: SecondaryOffset,
        chunk: ChunkNo,
        stop_after: Callable[[Entry], bool],
        chunk_file_size: int,
        is_ebb: bool,
    ) -> list[WithBlockSize[Entry]]:
        """The entries from ``secondary_offset`` up to and including the first
        one ``stop_after`` accepts. ``chunk_file_size`` and ``is_ebb`` are
        ignored: the cache knows both.

        Haskell: ``readAllEntries`` (Cache.hs:891-926), ``takeUntil``.
        """

        def go(info: CurrentChunkInfo | PastChunkInfo) -> list[WithBlockSize[Entry]]:
            out: list[WithBlockSize[Entry]] = []
            for i in range(secondary_offset // ENTRY_SIZE, info.nb_entries):
                entry, size = info.entry(i)
                out.append(WithBlockSize(size, entry))
                if stop_after(entry):
                    break
            return out

        return self._with_chunk_info(chunk, go)

    def append_entry(self, chunk: ChunkNo, s_hnd: Handle[H], entry: WithBlockSize[Entry]) -> int:
        """Append to the secondary index file and to the current chunk's
        cached entries; returns the bytes written. Raises ``RuntimeError`` if
        ``chunk`` is not the current chunk (Haskell's ``error``).

        Haskell: ``appendEntry`` (Cache.hs:928-957).
        """
        nb_bytes = secondary.append_entry(self.has_fs, s_hnd, entry.without_block_size)
        with self._lock:
            cached = self._cached
            if cached.current_chunk != chunk:
                raise RuntimeError(
                    f"Appending to chunk {chunk} while the index is still in "
                    f"{cached.current_chunk}"
                )
            info = cached.current_chunk_info
            if info.nb_entries == 0:
                info.first_is_ebb = isinstance(entry.without_block_size.block_or_ebb, EBB)
            info.entries += put_entry(entry.without_block_size)
            info.block_sizes.append(entry.block_size)
        return nb_bytes


def new_env[H](
    has_fs: HasFS[H],
    tracer: Callable[[TraceCacheEvent], None] | None,
    cache_config: CacheConfig,
    chunk_info: ChunkInfo,
    chunk: ChunkNo,
    *,
    spawn: Callable[[Callable[[], None]], object] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> CacheEnv[H]:
    """A cache whose current chunk is ``chunk`` (loaded from its files if they
    exist). Raises ``ValueError`` unless ``past_chunks_to_cache > 0``.

    Haskell: ``newEnv`` (Cache.hs:401-440).
    """
    return CacheEnv(has_fs, tracer, cache_config, chunk_info, chunk, spawn=spawn, clock=clock)
