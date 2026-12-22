"""ImmutableDB iterators: stream blocks one chunk at a time.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Iterator``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Iterator.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Iterator.hs``).

An iterator holds one open chunk file and the secondary index entries of that
chunk that are still to be streamed, never more: the entries of the next
chunk are read when the current one runs out, and each block is read with one
``pread`` (``hGetExactlyAt``) when :meth:`ImmutableDBIterator.next` asks for
it. Memory is bounded by one chunk's index entries plus the block being read,
however long the stream.

``getBlockAtOrAfterPointImpl``/``seekBlockForwards`` (Iterator.hs:759-818)
also live in Iterator.hs; they belong to the point lookups of M7.2.3.

Python shape (recorded in ``docs/specs/gaps/storage.md``, "API shape"):

* The iterator is a plain object owned by its caller; there is no
  ``ResourceRegistry``. :meth:`ImmutableDBIterator.close` (or leaving a
  ``with`` block) releases the chunk handle and so does exhaustion; a handle
  opened while setting up a stream is closed again if the setup fails. An
  iterator dropped without being closed releases its handle when it is
  garbage-collected (``weakref.finalize``), the job Haskell's registry does
  when it closes (``iteratorStateForChunk`` allocates the handle in it,
  Iterator.hs:540-546).
* Haskell keeps the iterator state in a ``StrictTVar``. Here the state is an
  immutable :class:`IteratorState` swapped as a whole, so
  :meth:`ImmutableDBIterator.has_next` reads a consistent snapshot without a
  lock (as Haskell reads the ``TVar`` in ``STM``), while ``next`` and
  ``close`` take the iterator's lock so two threads never step or close the
  same iterator at once.
"""

from __future__ import annotations

import threading
import weakref
import zlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from types import TracebackType
from typing import Any, Protocol, Self

from vibe.cardano.binary.decoder import decode_full, enforce_size
from vibe.cardano.binary.decoding import (
    MIN_VERSION,
    Decoder,
    DecoderErrorLeftover,
    DecoderErrorUnknownTag,
)
from vibe.cardano.binary.term import decode_term
from vibe.cardano.consensus.block.real_point import (
    RealPoint,
    point_to_with_origin_real_point,
    real_point_to_point,
)
from vibe.cardano.network.block import ORIGIN, Origin, PointOrOrigin
from vibe.cardano.serialization.cardano_block import (
    DISK_TAG_BYRON_EBB,
    DISK_TAG_CONWAY,
    DISK_TAG_DIJKSTRA,
    DISK_TAG_SHELLEY,
    RECONSTRUCT_PREFIX_LEN,
    CardanoBlock,
)
from vibe.cardano.storage.fs.api import FsPath, Handle, HasFS, ReadMode, h_get_exactly_at
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    BlockComponentSpec,
    CorruptBlockError,
    EmptySlot,
    GetApply,
    GetPure,
    InvalidIteratorRangeError,
    IteratorExhausted,
    IteratorResult,
    MissingBlock,
    NewerThanTip,
    ParseError,
    SecondaryOffset,
    StreamFrom,
    StreamFromExclusive,
    StreamFromInclusive,
    StreamTo,
    Tip,
    TrailingDataError,
    WrongHash,
    valid_bounds,
)
from vibe.cardano.storage.immutable_db.chunks import (
    ChunkInfo,
    ChunkNo,
    ChunkSlot,
    chunk_slot_for_relative_slot,
    chunk_slot_for_unknown_block,
    next_chunk_no,
    relative_slot_is_ebb,
    slot_no_of_block_or_ebb,
)
from vibe.cardano.storage.immutable_db.index import Index, read_offset
from vibe.cardano.storage.immutable_db.secondary import BlockSize, Entry
from vibe.cardano.storage.immutable_db.state import OpenState
from vibe.cardano.storage.immutable_db.types import EBB, WithBlockSize, is_block_or_ebb
from vibe.cardano.storage.immutable_db.util import check_checksum, fs_path_chunk_file

__all__ = [
    "CurrentChunkInfo",
    "DiskNestedCtxt",
    "ImmutableDBIterator",
    "IteratorEnv",
    "IteratorState",
    "SlotInfo",
    "extract_block_component",
    "get_slot_info",
    "stream_impl",
]


@dataclass(frozen=True, slots=True)
class CurrentChunkInfo:
    """The chunk being written and its size (``currentChunk`` and
    ``currentChunkOffset`` of one :class:`~.state.OpenState` snapshot).

    The last entry of the current chunk takes its block size from this offset,
    not from the file, so an append racing with the iterator cannot change it.

    Haskell: ``data CurrentChunkInfo = CurrentChunkInfo !ChunkNo
    !BlockOffset`` (Iterator.hs:113-117).
    """

    chunk: ChunkNo
    chunk_offset: int


class IteratorEnv[H, Blk](Protocol):
    """What the iterator needs from the DB environment.

    Haskell: the ``hasFS``, ``checkIntegrity``, ``chunkInfo`` and
    ``codecConfig`` fields of ``ImmutableDBEnv`` (Impl/State.hs:54-62) and
    ``withOpenState`` (Impl/State.hs:228-280). The environment itself arrives
    with ``open_db`` (M7.2.2); any object with these members works, which is
    how the tests stream over Haskell-written files before then.
    """

    @property
    def has_fs(self) -> HasFS[H]:
        """``hasFS``."""
        ...

    @property
    def chunk_info(self) -> ChunkInfo:
        """``chunkInfo``."""
        ...

    @property
    def codec_config(self) -> object:
        """``codecConfig``."""
        ...

    @property
    def check_integrity(self) -> Callable[[Blk], bool]:
        """``checkIntegrity``."""
        ...

    def with_open_state[R](self, action: Callable[[HasFS[H], OpenState[H]], R]) -> R:
        """Run ``action`` on a snapshot of the open state under the DB's read
        lock. Raises :class:`~.api.ClosedDBError` if the DB is closed. An
        :class:`~vibe.cardano.storage.fs.api.FsError` raised by ``action`` is
        wrapped as :class:`~.api.FileSystemError`; that and any other
        :class:`~.api.UnexpectedFailure` close the DB and propagate. The
        iterator relies on this: it lets the ``FsError`` of a truncated or
        unreadable chunk file propagate, and this wrapper turns it into a
        ``FileSystemError`` that closes the DB.

        Haskell: ``withOpenState`` (Impl/State.hs:228-280), which runs the
        action under ``tryImmutableDB = try . wrapFsError``
        (Impl/Util.hs:111-133).
        """
        ...


# ---------------------------------------------------------------------------
# Looking up a point (getSlotInfo)
# ---------------------------------------------------------------------------

type SlotInfo = tuple[ChunkSlot, tuple[Entry, BlockSize], SecondaryOffset]
"""Where a block is: its chunk slot, its secondary entry and block size, and
the entry's offset in the secondary index (the ``Right`` of ``getSlotInfo``,
Iterator.hs:289-295)."""


def _tip_to_point(tip: Tip | Origin) -> PointOrOrigin:
    """``tipToPoint`` (API.hs:292-295).

    Private here until M7.2.3 fills :func:`~.api.tip_to_point`.
    """
    if isinstance(tip, Origin):
        return ORIGIN
    return real_point_to_point(RealPoint(tip.slot_no, tip.hash))


def get_slot_info[H](
    chunk_info: ChunkInfo, index: Index[H], current_tip: Tip | Origin, pt: RealPoint
) -> SlotInfo | MissingBlock:
    """Find the block or EBB at ``pt``, or say why it is not there.

    A slot newer than the tip is :class:`~.api.NewerThanTip`. Otherwise the
    primary index says which of the slot's candidates are filled: the EBB and
    the regular block when the slot is the first of an EBB-capable chunk,
    only the regular block otherwise. None filled is
    :class:`~.api.EmptySlot` (with the relative slot indices looked at and the
    offsets of a cached current chunk); filled but with other hashes is
    :class:`~.api.WrongHash`, EBB's hash first.

    Haskell: ``getSlotInfo`` (Iterator.hs:269-352).
    """
    slot, hash_ = pt.slot, pt.hash
    chunk, if_boundary, if_regular = chunk_slot_for_unknown_block(chunk_info, slot)

    if isinstance(current_tip, Origin) or slot > current_tip.slot_no:
        return NewerThanTip(pt, _tip_to_point(current_tip))

    to_read: list[tuple[bool, SecondaryOffset]]
    if if_boundary is not None:
        relb, relr = if_boundary.chunk_relative, if_regular.chunk_relative
        offsets, cached = index.read_offsets(chunk, [relb, relr])
        ebb_offset, blk_offset = offsets
        if ebb_offset is None and blk_offset is None:
            return EmptySlot(pt, chunk, (relb.index, relr.index), cached)
        to_read = []
        if ebb_offset is not None:
            to_read.append((True, ebb_offset))
        if blk_offset is not None:
            to_read.append((False, blk_offset))
    else:
        relr = if_regular.chunk_relative
        offset, cached = read_offset(index, chunk, relr)
        if offset is None:
            return EmptySlot(pt, chunk, (relr.index,), cached)
        to_read = [(False, offset)]

    entries = index.read_entries(chunk, to_read)
    for (_is_ebb, secondary_offset), (entry, block_size) in zip(to_read, entries, strict=True):
        if entry.header_hash == hash_:
            chunk_slot = (
                if_boundary
                if if_boundary is not None and isinstance(entry.block_or_ebb, EBB)
                else if_regular
            )
            return chunk_slot, (entry, block_size), secondary_offset
    return WrongHash(pt, tuple(entry.header_hash for entry, _ in entries))


# ---------------------------------------------------------------------------
# Reading block components (extractBlockComponent)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DiskNestedCtxt:
    """A block's nested header context as read from disk: the first
    ``RECONSTRUCT_PREFIX_LEN`` (2) bytes of the block and the block's size.

    These are the arguments of ``reconstructNestedCtxt``; for a Cardano block
    the second prefix byte is the era tag (``reconstructHfcNestedCtxt``,
    vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/
    ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:209-222).
    Serialization module 1.7 turns this into the decoded context; until then
    :data:`~.api.BlockComponent.GET_NESTED_CTXT` returns this record.

    Haskell: ``readNestedCtxt`` in ``extractBlockComponent``
    (Iterator.hs:706-717), before ``reconstructNestedCtxt`` is applied.
    """

    prefix: bytes
    block_size: int

    @property
    def disk_tag(self) -> int:
        """The era tag of the disk encoding ``[tag, block]`` (byte 1)."""
        return self.prefix[1]


def _decode_disk_envelope(d: Decoder) -> CardanoBlock:
    enforce_size(d, "CardanoBlock", 2)
    tag = d.decode_word()
    if tag > DISK_TAG_DIJKSTRA:
        raise DecoderErrorUnknownTag("CardanoBlock", tag)
    _, era_block = d.with_slice(lambda d: decode_term(d, build=False))
    era_index = 0 if tag <= 1 else tag - 1
    return CardanoBlock(era_index, era_block, is_ebb=tag == DISK_TAG_BYRON_EBB)


def _decode_disk_adapter(
    codec_config: object, raw: bytes, header_ctxt: DiskNestedCtxt | None
) -> Any:
    """TEMPORARY ADAPTER, replaced when serialization module 1.7
    (m7.1.7-cardano-envelope-codecs) fills ``decode_disk_block`` and the
    header codec: the one place the iterator decodes bytes.

    * ``header_ctxt is None``: ``raw`` is a whole disk block. Checks the
      ``[tag, block]`` envelope as ``decodeDiskHfcBlock`` does (two elements,
      a known tag, no trailing bytes) and that the era block is one
      well-formed CBOR item, and returns a
      :class:`~vibe.cardano.serialization.cardano_block.CardanoBlock` whose
      ``block`` is the era block's bytes (that field is a placeholder until
      the era block types land).
    * Otherwise ``raw`` is the header slice of a block with that nested
      context: its first CBOR item is decoded with the legacy
      :func:`vibe.cardano.serialization.block.decode_block_header_raw`
      (Shelley to Conway), then bytes after that item are
      :class:`~vibe.cardano.binary.decoding.DecoderErrorLeftover`, as
      ``deserialiseFromBytes`` returns them as trailing (Iterator.hs:736-757).
      Byron and Dijkstra headers raise ``NotImplementedError``.

    ``codec_config`` is unused (Byron's epoch size is the only part of
    ``CardanoCodecConfig`` a decoder reads).

    Haskell: ``decodeDisk ccfg`` (``decodeDiskHfcBlock``, Cardano/Node.hs:181-207)
    and ``decodeDiskDep ccfg ctxt`` as used by ``parseBlock``/``parseHeader``
    (Iterator.hs:719-735).
    """
    del codec_config
    if header_ctxt is None:
        return decode_full(MIN_VERSION, "CardanoBlock", _decode_disk_envelope, raw)
    tag = header_ctxt.disk_tag
    if not DISK_TAG_SHELLEY <= tag <= DISK_TAG_CONWAY:
        raise NotImplementedError(f"header decoding of disk tag {tag} waits for m7.1.7")
    from vibe.cardano.serialization.block import Era, decode_block_header_raw

    era = Era(tag)

    def decode_header(d: Decoder) -> Any:
        _, header_bytes = d.with_slice(lambda d: decode_term(d, build=False))
        return decode_block_header_raw(header_bytes, era)

    return decode_full(MIN_VERSION, "Header", decode_header, raw)


def _h_get_exactly_at_crc[H](
    has_fs: HasFS[H], h: Handle[H], n: int, offset: int
) -> tuple[bytes, int]:
    """Read exactly ``n`` bytes at ``offset`` and their CRC-32.

    Haskell: ``System.FS.CRC.hGetExactlyAtCRC`` (fs-api 0.4.0.0, not
    vendored): ``hGetExactlyAt`` plus ``computeCRC``, which is ``zlib.crc32``
    (see :mod:`.secondary`).
    """
    data = h_get_exactly_at(has_fs, h, n, offset)
    return data, zlib.crc32(data)


def extract_block_component[H, Blk](
    has_fs: HasFS[H],
    chunk_info: ChunkInfo,
    chunk: ChunkNo,
    codec_config: object,
    check_integrity: Callable[[Blk], bool],
    e_hnd: Handle[H],
    entry_with_size: WithBlockSize[Entry],
    component: BlockComponentSpec,
) -> Any:
    """Read ``component`` of the block that ``entry_with_size`` describes from
    the open chunk file ``e_hnd``.

    Index-only components (hash, slot, EBB flag, block and header sizes) do no
    I/O. Byte components are ``pread`` at the entry's offsets, never through
    the handle's position: the raw block is checked against the entry's
    CRC-32 (:class:`~.api.ChecksumMismatchError`); the raw header is not (it
    is only part of the block). ``GET_BLOCK``/``GET_HEADER`` decode those bytes
    (:class:`~.api.ParseError`, :class:`~.api.TrailingDataError`);
    ``GET_VERIFIED_BLOCK`` also runs ``check_integrity``
    (:class:`~.api.CorruptBlockError`). ``GetApply`` evaluates its function
    before its argument.

    Haskell: ``extractBlockComponent`` (Iterator.hs:605-757).
    """
    return _BlockReader(
        has_fs, chunk_info, chunk, codec_config, check_integrity, e_hnd, entry_with_size
    ).go(component)


class _BlockReader[H, Blk]:
    """The ``where`` clause of ``extractBlockComponent`` (Iterator.hs:629-757)
    as an object, so reading a block creates no reference cycle (a recursive
    closure would leave garbage for the cycle collector on every block).
    """

    __slots__ = (
        "block_size",
        "check_integrity",
        "chunk_file",
        "codec_config",
        "e_hnd",
        "entry",
        "has_fs",
        "pt",
        "slot_no",
    )

    def __init__(
        self,
        has_fs: HasFS[H],
        chunk_info: ChunkInfo,
        chunk: ChunkNo,
        codec_config: object,
        check_integrity: Callable[[Blk], bool],
        e_hnd: Handle[H],
        entry_with_size: WithBlockSize[Entry],
    ) -> None:
        self.has_fs = has_fs
        self.codec_config = codec_config
        self.check_integrity = check_integrity
        self.e_hnd = e_hnd
        self.block_size = entry_with_size.block_size
        self.entry = entry = entry_with_size.without_block_size
        self.slot_no = slot_no_of_block_or_ebb(chunk_info, entry.block_or_ebb)
        self.pt = RealPoint(self.slot_no, entry.header_hash)
        self.chunk_file: FsPath = fs_path_chunk_file(chunk)

    def read_block(self) -> bytes:
        """``readBlock`` (Iterator.hs:682-690): ``pread`` plus the CRC check."""
        entry = self.entry
        data, crc = _h_get_exactly_at_crc(
            self.has_fs, self.e_hnd, self.block_size, entry.block_offset
        )
        check_checksum(self.chunk_file, self.pt, entry.checksum, crc)
        return data

    def read_header(self) -> bytes:
        """``readHeader`` (Iterator.hs:692-704): no CRC, only part of the block."""
        entry = self.entry
        return h_get_exactly_at(
            self.has_fs, self.e_hnd, entry.header_size, entry.block_offset + entry.header_offset
        )

    def read_nested_ctxt(self) -> DiskNestedCtxt:
        """``readNestedCtxt`` (Iterator.hs:706-717)."""
        prefix = h_get_exactly_at(
            self.has_fs, self.e_hnd, RECONSTRUCT_PREFIX_LEN, self.entry.block_offset
        )
        return DiskNestedCtxt(prefix, self.block_size)

    def parse(self, raw: bytes, header_ctxt: DiskNestedCtxt | None) -> Any:
        """``parseBlock``/``parseHeader`` and ``throwParseErrors`` (Iterator.hs:719-757):
        bytes after the decoded item are :class:`~.api.TrailingDataError`, any
        other decode failure is :class:`~.api.ParseError`. Both are
        ``UnexpectedFailure``, so ``with_open_state`` closes the DB.

        Every exception of the decoder except ``NotImplementedError`` counts as
        a decode failure: the legacy header decoder behind the adapter raises
        cbor2 errors (an ``EOFError`` among them), ``ValueError``,
        ``TypeError`` and others, where a Haskell decoder can only return
        ``Left``.
        """
        try:
            return _decode_disk_adapter(self.codec_config, raw, header_ctxt)
        except DecoderErrorLeftover as e:
            raise TrailingDataError(self.chunk_file, self.pt, e.leftover) from e
        except NotImplementedError:
            raise
        except Exception as e:
            raise ParseError(self.chunk_file, self.pt, e) from e

    def go(self, c: BlockComponentSpec) -> Any:
        """``go`` (Iterator.hs:631-655)."""
        if isinstance(c, GetPure):
            return c.value
        if isinstance(c, GetApply):
            f = self.go(c.fn)
            return f(self.go(c.arg))
        match c:
            case BlockComponent.GET_HASH:
                return self.entry.header_hash
            case BlockComponent.GET_SLOT:
                return self.slot_no
            case BlockComponent.GET_IS_EBB:
                return is_block_or_ebb(self.entry.block_or_ebb)
            case BlockComponent.GET_BLOCK_SIZE:
                return self.block_size
            case BlockComponent.GET_HEADER_SIZE:
                return self.entry.header_size
            case BlockComponent.GET_RAW_BLOCK:
                return self.read_block()
            case BlockComponent.GET_RAW_HEADER:
                return self.read_header()
            case BlockComponent.GET_NESTED_CTXT:
                return self.read_nested_ctxt()
            case BlockComponent.GET_BLOCK:
                return self.parse(self.read_block(), None)
            case BlockComponent.GET_HEADER:
                raw_hdr = self.read_header()
                return self.parse(raw_hdr, self.read_nested_ctxt())
            case BlockComponent.GET_VERIFIED_BLOCK:
                blk = self.go(BlockComponent.GET_BLOCK)
                if not self.check_integrity(blk):
                    raise CorruptBlockError(self.pt)
                return blk
        raise TypeError(f"not a block component: {c!r}")


# ---------------------------------------------------------------------------
# The iterator
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IteratorState[H]:
    """The chunk being streamed: its open chunk file and the entries of that
    chunk still to stream, ``entries[pos]`` next.

    Invariant: ``pos < len(entries)`` and every entry from ``pos`` on is in
    the stream (entries after the end bound are never loaded).

    Haskell: ``IteratorState{itsChunk, itsChunkHandle, itsChunkKey,
    itsChunkEntries}`` (Iterator.hs:90-109); the ``NonEmpty`` list is
    ``entries[pos:]`` and there is no ``ResourceKey``.
    """

    chunk: ChunkNo
    chunk_handle: Handle[H]
    entries: tuple[WithBlockSize[Entry], ...]
    pos: int = 0


def _iterator_state_for_chunk[H](
    has_fs: HasFS[H],
    index: Index[H],
    current: CurrentChunkInfo,
    end_hash: bytes,
    chunk: ChunkNo,
    secondary_offset: SecondaryOffset,
    first_is_ebb: bool,
) -> IteratorState[H]:
    """Open ``chunk``'s file and load its entries from ``secondary_offset`` up
    to the end bound's hash (or the end of the file). The current chunk's
    last block size comes from ``current.chunk_offset``, not the file size.

    Haskell: ``iteratorStateForChunk`` (Iterator.hs:517-603).
    """
    e_hnd = has_fs.h_open(fs_path_chunk_file(chunk), ReadMode())
    try:
        chunk_file_size = (
            current.chunk_offset if chunk == current.chunk else has_fs.h_get_size(e_hnd)
        )
        entries = index.read_all_entries(
            secondary_offset,
            chunk,
            lambda e: e.header_hash == end_hash,
            chunk_file_size,
            first_is_ebb,
        )
        if not entries:
            raise AssertionError(
                "impossible: there must be entries according to the primary index"
            )
    except BaseException:
        has_fs.h_close(e_hnd)
        raise
    return IteratorState(chunk, e_hnd, tuple(entries))


class _HandleCell[H]:
    """The chunk handle an iterator holds, shared with its finalizer (which
    must not reference the iterator itself).
    """

    __slots__ = ("handle",)

    def __init__(self, handle: Handle[H] | None) -> None:
        self.handle = handle


def _release_dropped[H](has_fs: HasFS[H], cell: _HandleCell[H]) -> None:
    """Close the handle of an iterator that was garbage-collected open.

    Haskell: the ``ResourceRegistry`` releasing the handle allocated by
    ``iteratorStateForChunk`` (Iterator.hs:540-546) when it closes.
    """
    handle, cell.handle = cell.handle, None
    if handle is not None:
        has_fs.h_close(handle)


class ImmutableDBIterator[H, Blk]:
    """An :class:`~.api.Iterator` over the ImmutableDB's files; also a
    context manager that closes it on exit.

    Haskell: ``IteratorHandle{ithHasFS, ithIndex, ithVarState, ithEndChunk,
    ithEndHash}`` (Iterator.hs:68-83) with ``iteratorNextImpl``,
    ``iteratorHasNextImpl`` and ``iteratorCloseImpl`` (Iterator.hs:430-515)
    as its methods.
    """

    def __init__(
        self,
        env: IteratorEnv[H, Blk],
        index: Index[H],
        state: IteratorState[H],
        end_chunk: ChunkNo,
        end_hash: bytes,
        component: BlockComponentSpec,
    ) -> None:
        self._env = env
        self._has_fs = env.has_fs
        self._index = index
        self._state: IteratorState[H] | None = state
        self._end_chunk = end_chunk
        self._end_hash = end_hash
        self._component = component
        self._lock = threading.Lock()
        self._cell: _HandleCell[H] = _HandleCell(state.chunk_handle)
        weakref.finalize(self, _release_dropped, self._has_fs, self._cell)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def next(self) -> IteratorResult[Any] | IteratorExhausted:
        """Read the next block's component, then advance; exhausted (and
        closed) after the end bound. Raises :class:`~.api.ClosedDBError` if the
        DB is closed.

        Haskell: ``iteratorNextImpl`` (Iterator.hs:430-471).
        """
        with self._lock:
            state = self._state
            if state is None:
                return IteratorExhausted.ITERATOR_EXHAUSTED
            env = self._env

            def action(_has_fs: HasFS[H], ost: OpenState[H]) -> IteratorResult[Any]:
                current = CurrentChunkInfo(ost.current_chunk, ost.current_chunk_offset)
                b = extract_block_component(
                    self._has_fs,
                    env.chunk_info,
                    state.chunk,
                    env.codec_config,
                    env.check_integrity,
                    state.chunk_handle,
                    state.entries[state.pos],
                    self._component,
                )
                self._step(current)
                return IteratorResult(b)

            return env.with_open_state(action)

    def has_next(self) -> RealPoint | None:
        """The point of the next block, or ``None`` once exhausted or closed.

        Haskell: ``iteratorHasNextImpl`` (Iterator.hs:473-487).
        """
        state = self._state
        if state is None:
            return None
        entry = state.entries[state.pos].without_block_size
        slot = slot_no_of_block_or_ebb(self._env.chunk_info, entry.block_or_ebb)
        return RealPoint(slot, entry.header_hash)

    def close(self) -> None:
        """Close the chunk handle and mark the iterator exhausted. Idempotent.

        Haskell: ``iteratorCloseImpl`` (Iterator.hs:489-515).
        """
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        state = self._state
        if state is None:
            return
        # Mark it closed first, as Haskell does, so a failing close never
        # leaves an open iterator holding a closed handle.
        self._state = None
        self._cell.handle = None
        self._has_fs.h_close(state.chunk_handle)

    def _step(self, current: CurrentChunkInfo) -> None:
        """Advance past the block just read: the next entry of this chunk, else
        the first entry of the next non-empty chunk, else close.

        PRECONDITION: the lock is held and the iterator is not exhausted.

        Haskell: ``stepIterator`` (Iterator.hs:354-428).
        """
        state = self._state
        assert state is not None, "precondition violated: iterator must not be exhausted"
        if state.pos + 1 < len(state.entries):
            self._state = replace(state, pos=state.pos + 1)
            return
        # Release the chunk handle, then close or open the next chunk.
        self._cell.handle = None
        self._has_fs.h_close(state.chunk_handle)
        if state.chunk >= self._end_chunk:
            self._close_locked()
            return
        chunk = next_chunk_no(state.chunk)
        while True:
            rel_slot = self._index.read_first_filled_slot(chunk)
            if rel_slot is not None:
                break
            # An empty chunk: the end bound is in a later non-empty one.
            chunk = next_chunk_no(chunk)
        self._state = new_state = _iterator_state_for_chunk(
            self._has_fs,
            self._index,
            current,
            self._end_hash,
            chunk,
            0,
            relative_slot_is_ebb(rel_slot),
        )
        self._cell.handle = new_state.chunk_handle


# ---------------------------------------------------------------------------
# Opening a stream (streamImpl)
# ---------------------------------------------------------------------------


def _find_first_block[H](
    chunk_info: ChunkInfo, index: Index[H]
) -> tuple[SecondaryOffset, ChunkSlot]:
    """The first block of the DB: the first filled slot of the first non-empty
    chunk. PRECONDITION: the DB is not empty.

    Haskell: ``findFirstBlock`` in ``streamImpl`` (Iterator.hs:253-267).
    """
    chunk: ChunkNo = 0
    while True:
        rel_slot = index.read_first_filled_slot(chunk)
        if rel_slot is not None:
            return 0, chunk_slot_for_relative_slot(chunk, rel_slot)
        chunk = next_chunk_no(chunk)


def stream_impl[H, Blk](
    env: IteratorEnv[H, Blk],
    component: BlockComponentSpec,
    start: StreamFrom,
    end: StreamTo,
) -> ImmutableDBIterator[H, Blk] | MissingBlock:
    """Open an iterator over ``[start, end]`` reading ``component`` of each
    block, or return the bound that is missing (the end bound is checked
    first).

    Raises :class:`~.api.InvalidIteratorRangeError` when the bounds fail
    :func:`~.api.valid_bounds` or when the start comes after the end in the
    DB (the regular block of a slot to its EBB), and
    :class:`~.api.ClosedDBError` when the DB is closed. With an exclusive
    start the iterator is opened at the start block and stepped past it.

    Haskell: ``streamImpl`` (Iterator.hs:119-267).
    """
    chunk_info = env.chunk_info

    def action(has_fs: HasFS[H], ost: OpenState[H]) -> ImmutableDBIterator[H, Blk] | MissingBlock:
        if not valid_bounds(start, end):
            raise InvalidIteratorRangeError(start, end)
        index = ost.current_index
        tip = ost.current_tip

        # checkUpperBound (Iterator.hs:201-214)
        end_info = get_slot_info(chunk_info, index, tip, end.point)
        if not isinstance(end_info, tuple):
            return end_info
        end_chunk_slot = end_info[0]

        # checkLowerBound (Iterator.hs:216-243)
        match start:
            case StreamFromInclusive(point=start_pt):
                start_info = get_slot_info(chunk_info, index, tip, start_pt)
                if not isinstance(start_info, tuple):
                    return start_info
                secondary_offset, start_chunk_slot = start_info[2], start_info[0]
            case StreamFromExclusive(point=start_point):
                start_rp = point_to_with_origin_real_point(start_point)
                if isinstance(start_rp, Origin):
                    secondary_offset, start_chunk_slot = _find_first_block(chunk_info, index)
                else:
                    start_info = get_slot_info(chunk_info, index, tip, start_rp)
                    if not isinstance(start_info, tuple):
                        return start_info
                    secondary_offset, start_chunk_slot = start_info[2], start_info[0]

        # validBounds cannot tell an EBB from the regular block of its slot.
        if start_chunk_slot > end_chunk_slot:
            raise InvalidIteratorRangeError(start, end)

        current = CurrentChunkInfo(ost.current_chunk, ost.current_chunk_offset)
        end_hash = end.point.hash
        state = _iterator_state_for_chunk(
            has_fs,
            index,
            current,
            end_hash,
            start_chunk_slot.chunk_index,
            secondary_offset,
            relative_slot_is_ebb(start_chunk_slot.chunk_relative),
        )
        it: ImmutableDBIterator[H, Blk] = ImmutableDBIterator(
            env, index, state, end_chunk_slot.chunk_index, end_hash, component
        )
        if isinstance(start, StreamFromExclusive) and not isinstance(start.point, Origin):
            # Opened at the exclusive bound itself: skip it.
            try:
                with it._lock:
                    it._step(current)
            except BaseException:
                it.close()
                raise
        return it

    return env.with_open_state(action)
