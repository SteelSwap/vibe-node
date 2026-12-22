"""The ImmutableDB implementation: opening the DB and its operations.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Impl.hs``), and the
lookup half of ``Impl.Iterator`` (``Impl/Iterator.hs``: ``getSlotInfo``,
``extractBlockComponent``, ``getBlockAtOrAfterPointImpl``), which
:meth:`ImmutableDBImpl.get_block_component` needs before the iterators
(M7.2.4) arrive.

On disk the DB is a directory of chunk triples (Impl.hs:56-85)::

    00000.chunk  00000.primary  00000.secondary
    00001.chunk  00001.primary  00001.secondary
    ...

Appending, the point lookups and the tip are implemented here (M7.2.3, plus
``getTipImpl``/``closeDBImpl``, which need nothing but the state); opening
and validation are M7.2.2 and streaming is M7.2.4, as each
``NotImplementedError`` says. Every operation is synchronous, blocking and
thread-safe (see :mod:`.state` for the locking).

Blocks are looked up by ``RealPoint`` (slot and hash) only: there is no
global hash index and no hash-only lookup, as in Haskell, where the ChainDB
resolves hashes through the VolatileDB and points.
"""

from __future__ import annotations

import zlib
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from vibe.cardano.binary.decoding import DecoderError, DecoderErrorLeftover
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import Origin
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    Handle,
    HasFS,
    ReadMode,
    h_get_exactly_at,
    h_put_all,
    with_file,
)
from vibe.cardano.storage.immutable_db import primary
from vibe.cardano.storage.immutable_db.api import (
    AppendBlockNotNewerThanTipError,
    BinaryBlockInfo,
    BlockComponent,
    BlockComponentSpec,
    CompareTip,
    CorruptBlockError,
    EmptySlot,
    GetApply,
    GetPure,
    ImmutableDB,
    Iterator,
    MissingBlock,
    NewerThanTip,
    ParseError,
    SecondaryOffset,
    SeekBlockError,
    StreamFrom,
    StreamTo,
    Tip,
    TrailingDataError,
    WrongHash,
    block_to_tip,
    tip_to_point,
    tip_to_real_point,
)
from vibe.cardano.storage.immutable_db.cache import CacheConfig
from vibe.cardano.storage.immutable_db.chunks import (
    FIRST_CHUNK_NO,
    ChunkInfo,
    ChunkNo,
    ChunkSlot,
    NextRelativeSlot,
    RelativeSlot,
    chunk_slot_for_block_or_ebb,
    chunk_slot_for_tip,
    chunk_slot_for_unknown_block,
    count_chunks,
    first_block_or_ebb,
    next_chunk_no,
    next_relative_slot,
    slot_no_of_block_or_ebb,
    unsafe_next_relative_slot,
)
from vibe.cardano.storage.immutable_db.index import Index
from vibe.cardano.storage.immutable_db.secondary import BlockSize, Entry, LastEntry
from vibe.cardano.storage.immutable_db.state import (
    DB_CLOSED,
    DbClosed,
    ImmutableDBEnv,
    ModifyOpenState,
    OpenState,
    clean_up,
    close_open_handles,
    get_open_state,
    mk_open_state,
    modify_open_state,
    with_open_state,
)
from vibe.cardano.storage.immutable_db.types import (
    EBB,
    Block,
    ValidationPolicy,
    WithBlockSize,
    is_block_or_ebb,
)
from vibe.cardano.storage.immutable_db.util import check_checksum, fs_path_chunk_file

__all__ = [
    "DEFAULT_CACHE_CONFIG",
    "ImmutableDBImpl",
    "ImmutableDbArgs",
    "ImmutableDbCodec",
    "extract_block_component",
    "get_slot_info",
    "h_put_all_crc",
    "open_db",
    "seek_block_forwards",
    "start_new_chunk",
]

DEFAULT_CACHE_CONFIG = CacheConfig(past_chunks_to_cache=16, expire_unused_after=5 * 60)
"""16 past chunks, expired after 5 minutes unused.

Haskell caches 250 past chunks (``defaultArgs``, Impl.hs:168-193), "roughly
250 MB of RAM", because it decodes each past chunk's indices and a miss
re-parses a whole chunk. Here a cached past chunk is two ``mmap``\\ s (see
:mod:`.cache`), so a miss costs two ``open``/``mmap`` calls and no parsing,
and the cache only has to cover the chunks read at the same time: the
current chunk's neighbour for peers in sync, plus one chunk per peer
streaming old blocks from us. 16 covers that with room to spare, and bounds
the mapped index pages to 16 chunks' files (about 2.3 MB for Shelley-era
mainnet chunks, at most about 21 MB for full Byron ones). The 5-minute
expiry is Haskell's. Recorded as a deviation in ``docs/specs/gaps/storage.md``
(technology decision A4).
"""


class ImmutableDbCodec[Blk, Hdr](Protocol):
    """The block serialisation the ImmutableDB needs, passed as a value
    (Haskell passes it as class instances selected by ``CodecConfig blk``).

    Blocks must also satisfy :class:`~.api.GetHeader` with a
    :class:`~.api.HeaderWithEBB` header (``HasHeader``/``GetHeader``), which
    :func:`~.api.block_to_tip` reads.

    Haskell: ``ImmutableDbSerialiseConstraints`` (Impl.hs:196-202):
    ``EncodeDisk blk blk``, ``DecodeDisk blk``, ``DecodeDiskDep (NestedCtxt
    Header) blk``, ``ReconstructNestedCtxt Header blk`` and
    ``HasBinaryBlockInfo blk`` (Ouroboros/Consensus/Storage/Serialisation.hs).
    """

    def encode_disk(self, blk: Blk) -> bytes:
        """The block's bytes in the chunk file (``encodeDisk``)."""
        ...

    def get_binary_block_info(self, blk: Blk) -> BinaryBlockInfo:
        """Where the header is in those bytes (``getBinaryBlockInfo``)."""
        ...

    def decode_disk(self, raw: bytes) -> Blk:
        """Decode a whole block (``decodeDisk``). Raises a
        :class:`~vibe.cardano.binary.decoding.DecoderError`;
        ``DecoderErrorLeftover`` for trailing bytes.
        """
        ...

    def reconstruct_prefix_len(self) -> int:
        """How many leading block bytes :meth:`reconstruct_nested_ctxt` needs
        (``reconstructPrefixLen``).
        """
        ...

    def reconstruct_nested_ctxt(self, prefix: bytes, block_size: int) -> object:
        """What the header decoder needs to know from the block, given its
        first bytes and its size (``reconstructNestedCtxt``).
        """
        ...

    def decode_disk_dep(self, ctxt: object, raw_header: bytes) -> Hdr:
        """Decode a header sliced out of a block (``decodeDiskDep``), with the
        same errors as :meth:`decode_disk`.
        """
        ...


@dataclass(frozen=True, slots=True)
class ImmutableDbArgs[H, Blk]:
    """Everything :func:`open_db` needs.

    The fields Haskell's ``defaultArgs`` leaves as ``noDefault`` come first and
    are required; the rest carry Haskell's defaults, except the cache size
    (:data:`DEFAULT_CACHE_CONFIG`). ``immRegistry`` has no Python counterpart
    (iterators are closed by their caller).

    Haskell: ``ImmutableDbArgs`` (Impl.hs:145-162) and ``defaultArgs``
    (Impl.hs:168-193).

    Attributes:
        has_fs: The file system rooted at the ImmutableDB directory
            (``immHasFS``).
        chunk_info: The chunk geometry (``immChunkInfo``);
            :func:`~.chunks.cardano_chunk_info` for Cardano.
        check_integrity: The integrity check of ``GET_VERIFIED_BLOCK`` and of
            validation (``immCheckIntegrity``).
        codec_config: The block codec, an :class:`ImmutableDbCodec`
            (``immCodecConfig``).
        cache_config: The index cache (``immCacheConfig``).
        tracer: Receives the DB's trace events (``immTracer``,
            ``nullTracer`` by default).
        validation_policy: Which chunks to validate on open
            (``immValidationPolicy``).
    """

    has_fs: HasFS[H]
    chunk_info: ChunkInfo
    check_integrity: Callable[[Blk], bool]
    codec_config: Any
    cache_config: CacheConfig = DEFAULT_CACHE_CONFIG
    tracer: Callable[[object], None] | None = None
    validation_policy: ValidationPolicy = field(
        default=ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
    )


# ---------------------------------------------------------------------------
# Appending (Impl.hs:498-672)
# ---------------------------------------------------------------------------


def h_put_all_crc[H](has_fs: HasFS[H], h: Handle[H], data: bytes) -> tuple[int, int]:
    """Write all of ``data``; return the bytes written and their CRC-32.

    Haskell: ``hPutAllCRC`` (fs-api 0.4.0.0 ``System.FS.CRC``, not vendored):
    ``hPutAll`` plus ``computeCRC``, which is ``zlib.crc32``.
    """
    return h_put_all(has_fs, h, data), zlib.crc32(data)


def start_new_chunk[H](
    has_fs: HasFS[H],
    index: Index[H],
    chunk_info: ChunkInfo,
    tip_chunk: ChunkNo,
    st: ModifyOpenState[H],
) -> None:
    """Finalise the current chunk (backfill its primary index to the end),
    close its handles and open the next chunk's files (``MustBeNew``).

    ``tip_chunk`` is the chunk of the tip when the append started: after the
    first of several new chunks in a row, the tip is in a past chunk and the
    padding starts at relative slot 0.

    Haskell: ``startNewChunk`` (Impl.hs:625-672).
    """
    ost = st.get()
    tip = ost.current_tip
    next_free: NextRelativeSlot
    if isinstance(tip, Origin):
        next_free = first_block_or_ebb(chunk_info, FIRST_CHUNK_NO)
    elif tip_chunk == ost.current_chunk:
        next_free = next_relative_slot(chunk_slot_for_tip(chunk_info, tip).chunk_relative)
    else:
        next_free = first_block_or_ebb(chunk_info, ost.current_chunk)
    backfill_offsets = primary.backfill_chunk(
        chunk_info, ost.current_chunk, next_free, ost.current_secondary_offset
    )
    try:
        index.append_offsets(ost.current_primary_handle, backfill_offsets)
    finally:
        close_open_handles(has_fs, ost)
    st.put(
        mk_open_state(
            has_fs,
            index,
            next_chunk_no(ost.current_chunk),
            ost.current_tip,
            AllowExisting.MUST_BE_NEW,
        )
    )


# ---------------------------------------------------------------------------
# Reading (Impl/Iterator.hs:281-352, 605-818)
# ---------------------------------------------------------------------------


type SlotInfo = tuple[ChunkSlot, tuple[Entry, BlockSize], SecondaryOffset]
"""What :func:`get_slot_info` finds: the block's chunk slot, its secondary
entry with the block size, and the entry's offset."""


def get_slot_info[H](
    chunk_info: ChunkInfo, index: Index[H], current_tip: Tip | Origin, point: RealPoint
) -> SlotInfo | MissingBlock:
    """Find the block at ``point`` through the index: the primary index says
    whether the slot (as an EBB, a regular block, or both) is filled, the
    secondary index gives the entries, whose hash must be ``point``'s.

    Haskell: ``getSlotInfo`` (Impl/Iterator.hs:281-352).
    """
    slot = point.slot
    chunk, if_boundary, if_regular = chunk_slot_for_unknown_block(chunk_info, slot)
    if isinstance(current_tip, Origin) or slot > current_tip.slot_no:
        return NewerThanTip(point, tip_to_point(current_tip))

    to_read: list[tuple[bool, SecondaryOffset]]
    if if_boundary is not None:
        relb, relr = if_boundary.chunk_relative, if_regular.chunk_relative
        (ebb_offset, blk_offset), s = index.read_offsets(chunk, [relb, relr])
        if ebb_offset is None and blk_offset is None:
            return EmptySlot(point, chunk, (relb.index, relr.index), s)
        to_read = []
        if ebb_offset is not None:
            to_read.append((True, ebb_offset))
        if blk_offset is not None:
            to_read.append((False, blk_offset))
    else:
        relr = if_regular.chunk_relative
        (blk_offset,), s = index.read_offsets(chunk, [relr])
        if blk_offset is None:
            return EmptySlot(point, chunk, (relr.index,), s)
        to_read = [(False, blk_offset)]

    entries = index.read_entries(chunk, to_read)
    for (_is_ebb, secondary_offset), (entry, block_size) in zip(to_read, entries, strict=True):
        if entry.header_hash == point.hash:
            chunk_slot = (
                if_boundary
                if if_boundary is not None and isinstance(entry.block_or_ebb, EBB)
                else if_regular
            )
            return chunk_slot, (entry, block_size), secondary_offset
    return WrongHash(point, tuple(entry.header_hash for entry, _ in entries))


def extract_block_component[H, Blk, Hdr](
    has_fs: HasFS[H],
    chunk_info: ChunkInfo,
    chunk: ChunkNo,
    codec: ImmutableDbCodec[Blk, Hdr],
    check_integrity: Callable[[Blk], bool],
    e_hnd: Handle[H],
    entry_with_size: WithBlockSize[Entry],
    component: BlockComponentSpec,
) -> Any:
    """Read ``component`` of the block that ``entry_with_size`` describes from
    the open chunk file ``e_hnd``. Every read is a ``pread`` at an offset.
    Reading the whole block checks its CRC; decoding failures raise
    :class:`~.api.ParseError` or :class:`~.api.TrailingDataError`, and a
    ``GET_VERIFIED_BLOCK`` that fails ``check_integrity``
    :class:`~.api.CorruptBlockError`.

    Haskell: ``extractBlockComponent`` (Impl/Iterator.hs:605-757).
    """
    block_size = entry_with_size.block_size
    entry = entry_with_size.without_block_size
    slot_no = slot_no_of_block_or_ebb(chunk_info, entry.block_or_ebb)
    pt = RealPoint(slot_no, entry.header_hash)
    chunk_file = fs_path_chunk_file(chunk)

    def read_block() -> bytes:
        data = h_get_exactly_at(has_fs, e_hnd, block_size, entry.block_offset)
        check_checksum(chunk_file, pt, entry.checksum, zlib.crc32(data))
        return data

    def read_header() -> bytes:
        # No CRC check: only part of the block is read.
        return h_get_exactly_at(
            has_fs, e_hnd, entry.header_size, entry.block_offset + entry.header_offset
        )

    def read_nested_ctxt() -> object:
        prefix = h_get_exactly_at(
            has_fs, e_hnd, codec.reconstruct_prefix_len(), entry.block_offset
        )
        return codec.reconstruct_nested_ctxt(prefix, block_size)

    def parse[A](raw: bytes, decode: Callable[[bytes], A]) -> A:
        # throwParseErrors (Impl/Iterator.hs:736-757).
        try:
            return decode(raw)
        except DecoderErrorLeftover as e:
            raise TrailingDataError(chunk_file, pt, e.leftover) from e
        except DecoderError as e:
            raise ParseError(chunk_file, pt, e) from e

    def go(c: BlockComponentSpec) -> Any:
        match c:
            case GetPure(value=value):
                return value
            case GetApply(fn=fn, arg=arg):
                f = go(fn)
                return f(go(arg))
            case BlockComponent.GET_HASH:
                return entry.header_hash
            case BlockComponent.GET_SLOT:
                return slot_no
            case BlockComponent.GET_IS_EBB:
                return is_block_or_ebb(entry.block_or_ebb)
            case BlockComponent.GET_BLOCK_SIZE:
                return block_size
            case BlockComponent.GET_HEADER_SIZE:
                return entry.header_size
            case BlockComponent.GET_RAW_BLOCK:
                return read_block()
            case BlockComponent.GET_RAW_HEADER:
                return read_header()
            case BlockComponent.GET_NESTED_CTXT:
                return read_nested_ctxt()
            case BlockComponent.GET_BLOCK:
                return parse(read_block(), codec.decode_disk)
            case BlockComponent.GET_HEADER:
                raw_header = read_header()
                ctxt = read_nested_ctxt()
                return parse(raw_header, lambda raw: codec.decode_disk_dep(ctxt, raw))
            case BlockComponent.GET_VERIFIED_BLOCK:
                blk = go(BlockComponent.GET_BLOCK)
                if not check_integrity(blk):
                    raise CorruptBlockError(pt)
                return blk
        raise TypeError(f"not a block component: {c!r}")

    return go(component)


def seek_block_forwards[H](
    chunk_info: ChunkInfo, ost: OpenState[H], immutable_tip: Tip, target: RealPoint
) -> RealPoint | SeekBlockError:
    """The block at ``target``'s slot, else the first block of a later slot
    (an EBB if the slot holds one). An occupied slot with other hashes yields
    its first block, even if that is the EBB.

    Haskell: ``seekBlockForwards`` (Impl/Iterator.hs:764-799), a slot-by-slot
    loop here instead of recursion.
    """
    slot, hash_ = target.slot, target.hash
    tip_slot = tip_to_real_point(immutable_tip).slot
    while True:
        point = RealPoint(slot, hash_)
        found = get_slot_info(chunk_info, ost.current_index, immutable_tip, point)
        match found:
            case NewerThanTip():
                return SeekBlockError.TARGET_NEWER_THAN_TIP
            case EmptySlot():
                if slot < tip_slot:
                    slot += 1
                    continue
                return tip_to_real_point(immutable_tip)
            case WrongHash(hashes=hashes):
                return RealPoint(slot, hashes[0])
            case _:
                return point


# ---------------------------------------------------------------------------
# The DB
# ---------------------------------------------------------------------------


class ImmutableDBImpl[H, Blk]:
    """The :class:`~.api.ImmutableDB` over an :class:`~.state.ImmutableDBEnv`.

    Haskell: the ``ImmutableDB`` record built by ``openDBInternal``
    (Impl.hs:253-302) from ``closeDBImpl``, ``getTipImpl``,
    ``getBlockComponentImpl``, ``appendBlockImpl``, ``streamImpl`` and
    ``getBlockAtOrAfterPointImpl``.
    """

    def __init__(self, env: ImmutableDBEnv[H, Blk]) -> None:
        self.env = env

    def close_db(self) -> None:
        """Close the DB (its write handles and the index). Idempotent.

        Haskell: ``closeDBImpl`` (Impl.hs:305-322); the ``DBClosed`` and
        ``DBAlreadyClosed`` trace events arrive with ``TraceEvent`` (M7.2.2).
        """
        env = self.env
        with env.lock:
            st = env.internal_state
            if isinstance(st, DbClosed):
                return
            # Mark closed before the file-system calls, so a failure in them
            # cannot leave the DB open.
            env.internal_state = DB_CLOSED
            clean_up(env.has_fs, st.open_state)

    def get_tip(self) -> Tip | Origin:
        """The tip of the last state put. Raises :class:`~.api.ClosedDBError`.

        Haskell: ``getTipImpl`` (Impl.hs:438-445).
        """
        return get_open_state(self.env)[1].current_tip

    def get_block_component(
        self, component: BlockComponentSpec, point: RealPoint
    ) -> Any | MissingBlock:
        """Read ``component`` of the block at ``point``, or say why there is
        none. The chunk file is opened for every lookup, as in Haskell.

        Haskell: ``getBlockComponentImpl`` (Impl.hs:447-496).
        """
        env = self.env

        def action(has_fs: HasFS[H], ost: OpenState[H]) -> Any | MissingBlock:
            found = get_slot_info(env.chunk_info, ost.current_index, ost.current_tip, point)
            if isinstance(found, EmptySlot | WrongHash | NewerThanTip):
                return found
            chunk_slot, (entry, block_size), _secondary_offset = found
            chunk = chunk_slot.chunk_index
            with with_file(has_fs, fs_path_chunk_file(chunk), ReadMode()) as e_hnd:
                if isinstance(block_size, LastEntry):
                    # Only the file-backed index returns LastEntry.
                    if chunk == ost.current_chunk:
                        actual = ost.current_chunk_offset - entry.block_offset
                    else:
                        actual = has_fs.h_get_size(e_hnd) - entry.block_offset
                else:
                    actual = block_size
                return extract_block_component(
                    has_fs,
                    env.chunk_info,
                    chunk,
                    env.codec_config,
                    env.check_integrity,
                    e_hnd,
                    WithBlockSize(actual, entry),
                    component,
                )

        return with_open_state(env, action)

    def append_block(self, block: Blk) -> None:
        """Append ``block``, which must be newer than the tip (an EBB before
        the regular block of its slot): starts new chunks when its slot is
        past the current one, backfills the primary index for skipped slots,
        writes the block, its secondary entry (with CRC, header offset/size
        and hash) and its primary offsets through the index cache, and moves
        the tip. The write handles stay open in the state; nothing is re-read.

        Raises :class:`~.api.AppendBlockNotNewerThanTipError` (the DB stays
        open) or :class:`~.api.ClosedDBError`; any other failure closes the DB.

        Haskell: ``appendBlockImpl`` (Impl.hs:498-623).
        """
        env = self.env
        chunk_info = env.chunk_info
        codec: ImmutableDbCodec[Blk, Any] = env.codec_config
        block_tip = block_to_tip(block)  # type: ignore[arg-type]
        epoch = block.get_header().header_is_ebb()  # type: ignore[attr-defined]
        block_or_ebb = EBB(epoch) if epoch is not None else Block(block_tip.slot_no)
        chunk_slot = chunk_slot_for_block_or_ebb(chunk_info, block_or_ebb)
        chunk, rel_slot = chunk_slot.chunk_index, chunk_slot.chunk_relative
        binfo = codec.get_binary_block_info(block)

        def action(has_fs: HasFS[H], st: ModifyOpenState[H]) -> None:
            initial = st.get()
            initial_tip = initial.current_tip
            index = initial.current_index
            initial_chunk = initial.current_chunk
            if not (
                isinstance(initial_tip, Origin) or CompareTip(block_tip) > CompareTip(initial_tip)
            ):
                raise AppendBlockNotNewerThanTipError(
                    RealPoint(block_tip.slot_no, block_tip.hash), tip_to_point(initial_tip)
                )

            if chunk > initial_chunk:
                for _ in range(count_chunks(chunk, initial_chunk)):
                    start_new_chunk(has_fs, index, chunk_info, initial_chunk, st)

            ost = st.get()
            next_free_rel_slot: RelativeSlot
            if chunk > initial_chunk:
                next_free_rel_slot = first_block_or_ebb(chunk_info, chunk)
            elif isinstance(ost.current_tip, Origin):
                next_free_rel_slot = first_block_or_ebb(chunk_info, FIRST_CHUNK_NO)
            else:
                # Invariant: the open chunk is never full.
                next_free_rel_slot = unsafe_next_relative_slot(
                    chunk_slot_for_tip(chunk_info, ost.current_tip).chunk_relative
                )

            data = codec.encode_disk(block)
            block_size, crc = h_put_all_crc(has_fs, ost.current_chunk_handle, data)
            entry = Entry(
                block_offset=ost.current_chunk_offset,
                header_offset=binfo.header_offset,
                header_size=binfo.header_size,
                checksum=crc,
                header_hash=block_tip.hash,
                block_or_ebb=block_or_ebb,
            )
            entry_size = index.append_entry(
                chunk, ost.current_secondary_handle, WithBlockSize(block_size, entry)
            )
            offsets = primary.backfill(rel_slot, next_free_rel_slot, ost.current_secondary_offset)
            offsets.append(ost.current_secondary_offset + entry_size)
            index.append_offsets(ost.current_primary_handle, offsets)

            st.put(
                replace(
                    ost,
                    current_chunk_offset=ost.current_chunk_offset + block_size,
                    current_secondary_offset=ost.current_secondary_offset + entry_size,
                    current_tip=block_tip,
                )
            )

        modify_open_state(env, action)

    def stream(
        self, component: BlockComponentSpec, start: StreamFrom, end: StreamTo
    ) -> Iterator[Any] | MissingBlock:
        """``iterator.stream_impl`` over the DB's environment.

        Haskell: ``streamImpl`` (Impl/Iterator.hs:119-267).
        """
        raise NotImplementedError(
            "M7.2.4 provides iterator.stream_impl (streamImpl); it is wired here "
            "with the DB environment that open_db (M7.2.2) builds"
        )

    def get_block_at_or_after_point(self, point: RealPoint) -> RealPoint | SeekBlockError:
        """The block at ``point``'s slot, or the first one after it.

        Haskell: ``getBlockAtOrAfterPointImpl`` (Impl/Iterator.hs:805-818).
        """
        env = self.env

        def action(_has_fs: HasFS[H], ost: OpenState[H]) -> RealPoint | SeekBlockError:
            tip = ost.current_tip
            if isinstance(tip, Origin):
                return SeekBlockError.TIP_IS_ORIGIN
            return seek_block_forwards(env.chunk_info, ost, tip, point)

        return with_open_state(env, action)


def open_db[H, Blk](args: ImmutableDbArgs[H, Blk]) -> ImmutableDB[Blk]:
    """Open (creating if missing) and validate the ImmutableDB.

    Haskell: ``openDB`` (Impl.hs:239-251) via ``openDBInternal``
    (Impl.hs:253-302).
    """
    raise NotImplementedError("M7.2.2 implements open_db (openDB)")
