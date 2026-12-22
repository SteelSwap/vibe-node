"""Streaming memory stays bounded by one chunk, however many chunks are streamed.

An iterator holds one chunk file handle, the secondary entries of that one
chunk (``itsChunkEntries``, Iterator.hs:90-109) and the block being read, so
the ``tracemalloc`` peak while streaming many chunks stays below the size of
one chunk file (the brief asks for at most about two), while the data
streamed is many times larger. The bound is one chunk, not two, so that an
iterator that read whole chunk files instead of one block at a time fails:
its peak would be at least a chunk file plus the entries.
"""

from __future__ import annotations

import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    Iterator,
    IteratorExhausted,
    StreamFromInclusive,
    StreamToInclusive,
    Tip,
    has_block,
    stream_all,
    tuple_component,
)
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.types import Block

from .haskell_db import entries_of
from .imm_db import open_db_at, open_fixture_db
from .synthetic_block import SynCodec, mk_block

C = BlockComponent
RAW = tuple_component(C.GET_HASH, C.GET_SLOT, C.GET_RAW_BLOCK)

EPOCH_SIZE = 100
CHUNKS = 60
BLOCKS_PER_CHUNK = 40
BODY = 6_000


def stream_peak(open_iterator: Callable[[], Iterator[Any]]) -> tuple[int, int, int]:
    """Open an iterator and stream every raw block; returns (blocks, bytes
    streamed, tracemalloc peak above the starting point).
    """
    tracemalloc.start()
    try:
        tracemalloc.reset_peak()
        base, _ = tracemalloc.get_traced_memory()
        it = open_iterator()
        n = total = 0
        while not isinstance(step := it.next(), IteratorExhausted):
            n += 1
            total += len(step.value[2])
            del step
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return n, total, peak - base


def test_synthetic_chunks_stream_in_bounded_memory(tmp_path: Path) -> None:
    ci = simple_chunk_info(EPOCH_SIZE)
    db = open_db_at(tmp_path, chunk_info=ci, codec=SynCodec())
    n_blocks = 0
    for chunk in range(CHUNKS):
        for i in range(BLOCKS_PER_CHUNK):
            slot = chunk * EPOCH_SIZE + 2 * i + 1
            db.append_block(mk_block(slot, n_blocks, body=bytes([i]) * BODY))
            n_blocks += 1
    chunk_size = max((tmp_path / f"{c:05d}.chunk").stat().st_size for c in range(CHUNKS))
    n, total, peak = stream_peak(lambda: stream_all(db, RAW))
    db.close_db()
    assert n == CHUNKS * BLOCKS_PER_CHUNK
    assert total >= 50 * chunk_size  # many chunks streamed
    print(f"synthetic: {n} blocks, {total} bytes, chunk {chunk_size}, peak {peak}")
    assert peak < chunk_size, (peak, chunk_size)


@pytest.mark.parametrize("chunks", [(0, 1), (30380, 30381, 30382)])
def test_haskell_chunks_stream_in_bounded_memory(tmp_path: Path, chunks: tuple[int, ...]) -> None:
    db = open_fixture_db(tmp_path, chunks)
    sizes = [(tmp_path / f"{c:05d}.chunk").stat().st_size for c in chunks]
    # From the first fixture block (chunks 2..30379 are absent, so the
    # Conway run cannot be streamed from genesis) to the tip.
    first = entries_of(chunks[0])[0]
    assert isinstance(first.block_or_ebb, Block)
    start = RealPoint(first.block_or_ebb.slot, first.header_hash)
    tip = db.get_tip()
    assert isinstance(tip, Tip)
    end = RealPoint(tip.slot_no, tip.hash)
    # A lookup in the current chunk builds the index cache's tuple of that
    # chunk's offsets once (``CurrentChunkInfo.offsets_tuple``, Haskell's
    # ``currentChunkOffsets``): memory of the open DB, not of a stream, so it
    # is built before measuring.
    assert has_block(db, end)
    n, total, peak = stream_peak(
        lambda: db.stream(RAW, StreamFromInclusive(start), StreamToInclusive(end))  # type: ignore[return-value]
    )
    db.close_db()
    assert n == sum(len(entries_of(c)) for c in chunks)
    assert total == sum(sizes)
    print(f"{chunks}: {n} blocks, {total} bytes, chunk {max(sizes)}, peak {peak}")
    # Chunks 0-1 hold 216 small blocks each, so the decoded entries of a
    # chunk (two while the next one loads) dominate the peak there.
    assert peak < max(sizes), (peak, max(sizes))
