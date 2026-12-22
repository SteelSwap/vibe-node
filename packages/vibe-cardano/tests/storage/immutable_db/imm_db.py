"""Building an ImmutableDB for the append and lookup tests, and streaming the
blocks of the Haskell-written fixture chunks.

Opening an existing DB (validation) is M7.2.2's ``open_db``; these tests build
the open state the way Haskell's ``validateAndReopen`` does once validation is
done (Impl/Validation.hs:94-123): a cached index at the chunk to write, then
``mkOpenState`` with ``MustBeNew`` for an empty DB or ``AllowExisting`` at the
tip's chunk. No validation runs.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.network.block import ORIGIN, HeaderFields, Origin
from vibe.cardano.storage.fs.api import AllowExisting, MountPoint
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
from vibe.cardano.storage.immutable_db.index import cached_index
from vibe.cardano.storage.immutable_db.state import DbOpen, ImmutableDBEnv, mk_open_state

from .haskell_db import PREVIEW_CHUNK_INFO, fixture_bytes, fixture_path


def open_db_at(
    db_dir: Path,
    *,
    chunk_info: ChunkInfo = PREVIEW_CHUNK_INFO,
    codec: Any = None,
    chunk: int = 0,
    tip: Tip | Origin = ORIGIN,
    existing: AllowExisting = AllowExisting.MUST_BE_NEW,
    cache_config: CacheConfig = DEFAULT_CACHE_CONFIG,
    check_integrity: Callable[[Any], bool] = lambda _b: True,
    clock: Callable[[], float] = time.monotonic,
    tracer: Callable[[object], None] | None = None,
) -> ImmutableDBImpl[Any, Any]:
    """An open DB writing ``chunk``, with ``tip``: ``validateAndReopen``'s
    last step (Impl/Validation.hs:96-123) without the validation.
    """
    db_dir.mkdir(parents=True, exist_ok=True)
    fs = io_has_fs(MountPoint(str(db_dir)))
    index = cached_index(fs, tracer, cache_config, chunk_info, chunk, clock=clock)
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
