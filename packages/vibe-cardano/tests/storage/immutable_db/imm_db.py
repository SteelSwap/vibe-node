"""Building an ImmutableDB for the append, lookup and stream tests, and
reading the blocks of the Haskell-written fixture chunks.

Opening an existing DB (validation) is M7.2.2's ``open_db``; until it lands,
these tests build the open state the way Haskell's ``validateAndReopen`` does
once validation is done (Impl/Validation.hs:94-123): a cached index at the
chunk to write, then ``mkOpenState`` with ``MustBeNew`` for an empty DB or
``AllowExisting`` at the tip's chunk (:func:`open_db_at`). No validation
runs. :func:`open_dir` opens a Haskell-written directory in place that way,
finding the tip from the last secondary entry; it is a stand-in for
``open_db`` and goes when M7.2.2 provides it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.network.block import ORIGIN, HeaderFields, Origin
from vibe.cardano.storage.fs.api import AllowExisting, HasFS, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import secondary
from vibe.cardano.storage.immutable_db.api import BinaryBlockInfo, Tip
from vibe.cardano.storage.immutable_db.cache import CacheConfig, CacheEnv
from vibe.cardano.storage.immutable_db.cardano_codec import (
    CardanoDiskBlock,
    CardanoImmutableCodec,
    decode_cardano_disk_block,
)
from vibe.cardano.storage.immutable_db.chunks import ChunkInfo
from vibe.cardano.storage.immutable_db.impl import DEFAULT_CACHE_CONFIG, ImmutableDBImpl
from vibe.cardano.storage.immutable_db.index import Index, cached_index, file_backed_index
from vibe.cardano.storage.immutable_db.state import DbOpen, ImmutableDBEnv, mk_open_state
from vibe.cardano.storage.immutable_db.types import Block

from .haskell_db import (
    PREVIEW_CHUNK_INFO,
    copy_fixtures,
    fixture_bytes,
    fixture_path,
    shelley_header_fields,
)


def open_db_at(
    db_dir: Path | None,
    *,
    has_fs: HasFS[Any] | None = None,
    chunk_info: ChunkInfo = PREVIEW_CHUNK_INFO,
    codec: Any = None,
    chunk: int = 0,
    tip: Tip | Origin = ORIGIN,
    existing: AllowExisting = AllowExisting.MUST_BE_NEW,
    cache_config: CacheConfig = DEFAULT_CACHE_CONFIG,
    check_integrity: Callable[[Any], bool] = lambda _b: True,
    clock: Callable[[], float] = time.monotonic,
    tracer: Callable[[object], None] | None = None,
    make_index: Callable[[HasFS[Any], ChunkInfo, int], Index[Any]] | None = None,
) -> ImmutableDBImpl[Any, Any]:
    """An open DB writing ``chunk``, with ``tip``: ``validateAndReopen``'s
    last step (Impl/Validation.hs:96-123) without the validation. The files
    are in ``db_dir``, or in ``has_fs`` (an in-memory file system) if given.
    The index is the cached index Haskell opens (``cachedIndex``), unless
    ``make_index`` builds another (e.g. :func:`file_backed_index_at`).
    """
    if has_fs is None:
        assert db_dir is not None
        db_dir.mkdir(parents=True, exist_ok=True)
        fs: HasFS[Any] = io_has_fs(MountPoint(str(db_dir)))
    else:
        fs = has_fs
    if make_index is None:
        index: Index[Any] = cached_index(fs, tracer, cache_config, chunk_info, chunk, clock=clock)
    else:
        index = make_index(fs, chunk_info, chunk)
    ost = mk_open_state(fs, index, chunk, tip, existing)
    env = ImmutableDBEnv(
        has_fs=fs,
        internal_state=DbOpen(ost),
        check_integrity=check_integrity,
        chunk_info=chunk_info,
        tracer=tracer,
        cache_config=cache_config,
        codec_config=codec if codec is not None else CardanoImmutableCodec(),
    )
    return ImmutableDBImpl(env)


def file_backed_index_at(fs: HasFS[Any], chunk_info: ChunkInfo, _chunk: int) -> Index[Any]:
    """A ``make_index`` for :func:`open_db_at`: the uncached index that reads
    the index files on every call (``fileBackedIndex``, Index.hs:151-175).
    """
    return file_backed_index(fs, chunk_info)


def dir_tip(chunk_dir: Path) -> tuple[int, Tip]:
    """The current chunk and tip of a Haskell-written ImmutableDB directory
    (Shelley-based blocks only): the tip is the last entry of the last
    non-empty secondary index, with the block number read from that block's
    header by the independent CBOR reader of :mod:`.haskell_db`, and the
    current chunk is the tip's chunk, as ``validateMostRecentChunk`` returns
    (Impl/Validation.hs:285-305). Unlike it, this removes no files of later
    (empty) chunks, so the directory is only read; ``openDB``'s validation
    (M7.2.2) finds these itself.
    """
    numbers = sorted(int(p.stem) for p in chunk_dir.glob("*.chunk") if p.stem.isdigit())
    assert numbers, f"no chunk files in {chunk_dir}"
    for chunk in reversed(numbers):
        raw = (chunk_dir / f"{chunk:05d}.secondary").read_bytes()
        if raw:
            break
    else:
        raise AssertionError("an empty DB has no tip")
    last = secondary.get_entry(raw, len(raw) - secondary.ENTRY_SIZE, False)
    with (chunk_dir / f"{chunk:05d}.chunk").open("rb") as f:
        f.seek(last.block_offset + last.header_offset)
        hdr = f.read(last.header_size)
    assert isinstance(last.block_or_ebb, Block)
    tip = Tip(last.block_or_ebb.slot, False, shelley_header_fields(hdr).block_no, last.header_hash)
    return chunk, tip


def open_dir(
    chunk_dir: Path, chunk_info: ChunkInfo = PREVIEW_CHUNK_INFO, **kw: Any
) -> ImmutableDBImpl[Any, Any]:
    """Open a Haskell-written ImmutableDB directory in place, at the tip's
    chunk with ``AllowExisting`` (what validation of an intact DB leaves;
    nothing is written until a block is appended). A stand-in for
    ``open_db`` until M7.2.2.
    """
    current, tip = dir_tip(chunk_dir)
    return open_db_at(
        chunk_dir,
        chunk_info=chunk_info,
        chunk=current,
        tip=tip,
        existing=AllowExisting.ALLOW_EXISTING,
        **kw,
    )


def open_fixture_db(dest: Path, chunks: tuple[int, ...], **kw: Any) -> ImmutableDBImpl[Any, Any]:
    """Copy fixture ``chunks`` into ``dest`` and open them in place, the last
    one as the current chunk.
    """
    copy_fixtures(dest, chunks)
    return open_dir(dest, **kw)


def index_of(db: ImmutableDBImpl[Any, Any]) -> CacheEnv[Any]:
    st = db.env.internal_state
    assert isinstance(st, DbOpen)
    index = st.open_state.current_index
    assert isinstance(index, CacheEnv)
    return index


# ---------------------------------------------------------------------------
# The fixture's blocks, read with the M7.2.1 readers
# ---------------------------------------------------------------------------


def fixture_entries(chunk: int) -> list[secondary.Entry]:
    """The secondary entries of a fixture chunk with their block sizes, read
    with :func:`secondary.read_all_entries_in`.
    """
    return [
        e.without_block_size
        for e in secondary.read_all_entries_in(
            fixture_bytes(chunk, "secondary"),
            0,
            chunk,
            lambda _e: False,
            fixture_path(chunk, "chunk").stat().st_size,
            False,
        )
    ]


def fixture_blocks(chunk: int) -> Iterator[tuple[secondary.Entry, bytes]]:
    """Every block of a fixture chunk in order, with its secondary entry."""
    data = fixture_bytes(chunk, "chunk")
    for e in secondary.read_all_entries_in(
        fixture_bytes(chunk, "secondary"), 0, chunk, lambda _e: False, len(data), False
    ):
        entry = e.without_block_size
        yield entry, data[entry.block_offset : entry.block_offset + e.block_size]


def decoded_fixture_blocks(chunk: int) -> Iterator[CardanoDiskBlock]:
    for _entry, raw in fixture_blocks(chunk):
        yield decode_cardano_disk_block(raw)


# ---------------------------------------------------------------------------
# A stub block to step into the next chunk
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StubHeader:
    slot: int
    block_no: int
    hash: bytes

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(self.slot, self.block_no, self.hash)

    def header_is_ebb(self) -> int | None:
        return None


@dataclass(frozen=True)
class StubBlock:
    """A block that is only appended, never read back: its bytes are
    ``raw`` and its header the first byte. Used to make the DB finalise the
    last fixture chunk by starting the next one.
    """

    header: StubHeader
    raw: bytes = b"\x80"

    def get_header(self) -> StubHeader:
        return self.header


class StubAwareCodec(CardanoImmutableCodec):
    """The Cardano codec, plus :class:`StubBlock` on the append side."""

    def encode_disk(self, blk: Any) -> bytes:
        return blk.raw

    def get_binary_block_info(self, blk: Any) -> BinaryBlockInfo:
        if isinstance(blk, StubBlock):
            return BinaryBlockInfo(0, 1)
        return super().get_binary_block_info(blk)
