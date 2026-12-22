"""The cache's memory is bounded by ``past_chunks_to_cache``, not by the
number of chunks read (technology decision A4).

A DB of 1,000 chunks (10 blocks each, chunks of 100 slots) is read with the
default cache (16 past chunks): first one block per chunk in order (every
read a miss and an eviction), then 5,000 seeded random lookups that mix hits
on a few hot chunks with misses anywhere. The Python heap the reads leave
behind (``tracemalloc``) must not grow with the number of chunks read:
reading all 1,000 must cost about what reading the first 50 does. The mapped
index pages are outside the heap; they are bounded by the 16 mappings the
cache holds, which is checked too, as is the absence of open file descriptors
for them.
"""

from __future__ import annotations

import gc
import os
import random
import tracemalloc
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import DEFAULT_CACHE_CONFIG, ImmutableDBImpl
from vibe.cardano.storage.immutable_db.types import (
    TracePastChunkEvict,
    TracePastChunkHit,
    TracePastChunkMiss,
)

from .imm_db import index_of, open_db_at
from .synthetic_block import SynBlock, SynCodec, mk_block

N_CHUNKS = 1_000
SLOTS = 100
BLOCKS_PER_CHUNK = 10
CHUNK_INFO = simple_chunk_info(SLOTS)


@pytest.fixture(scope="module")
def big_db(tmp_path_factory: pytest.TempPathFactory) -> Any:
    path: Path = tmp_path_factory.mktemp("bound")
    db = open_db_at(path, chunk_info=CHUNK_INFO, codec=SynCodec())
    firsts: list[SynBlock] = []
    n = 0
    for c in range(N_CHUNKS):
        for k in range(BLOCKS_PER_CHUNK):
            blk = mk_block(c * SLOTS + 1 + k * 9, n, body=b"\xab" * 64)
            db.append_block(blk)
            if k == 3:
                firsts.append(blk)
            n += 1
    yield db, firsts
    db.close_db()


def read_chunks(db: ImmutableDBImpl[Any, Any], blocks: list[SynBlock]) -> None:
    for blk in blocks:
        pt = RealPoint(blk.header.slot, blk.header.hash)
        assert db.get_block_component(BlockComponent.GET_HASH, pt) == blk.header.hash


def retained_and_peak(db: ImmutableDBImpl[Any, Any], blocks: list[SynBlock]) -> tuple[int, int]:
    gc.collect()
    tracemalloc.start()
    try:
        base, _ = tracemalloc.get_traced_memory()
        read_chunks(db, blocks)
        gc.collect()
        current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return current - base, peak - base


def test_cache_memory_is_bounded(big_db: Any) -> None:
    db, firsts = big_db
    index = index_of(db)
    assert DEFAULT_CACHE_CONFIG.past_chunks_to_cache == 16
    fds_before = len(os.listdir("/dev/fd"))

    # Warm the cache to its bound, then measure: 50 chunks, then all 1,000.
    read_chunks(db, firsts[:20])
    retained_50, peak_50 = retained_and_peak(db, firsts[20:70])
    retained_all, peak_all = retained_and_peak(db, firsts)

    current, past = index.cached_chunks()
    assert current == N_CHUNKS - 1
    assert len(past) == 16
    assert past == tuple(range(N_CHUNKS - 17, N_CHUNKS - 1))
    assert index.check_invariants() is None
    assert len(os.listdir("/dev/fd")) == fds_before

    # Reading 20x more chunks leaves no more heap behind: the evicted
    # chunks' entries are released. (Measured: about 6 KB retained either
    # way; peaks of 0.2-0.3 MB are the transient lookups' garbage.)
    assert retained_all <= retained_50 + 16 * 1024, (retained_50, retained_all)
    assert retained_all < 64 * 1024, retained_all
    assert peak_all < 1024 * 1024, (peak_50, peak_all)


def test_cache_memory_is_bounded_under_random_lookups(big_db: Any) -> None:
    db, firsts = big_db
    index = index_of(db)
    rng = random.Random(0x5EED)
    hot = firsts[500:508]
    lookups = [rng.choice(hot) if rng.random() < 0.5 else rng.choice(firsts) for _ in range(5_000)]
    fds_before = len(os.listdir("/dev/fd"))
    counts = {TracePastChunkHit: 0, TracePastChunkMiss: 0, TracePastChunkEvict: 0}

    def count(event: object) -> None:
        if type(event) in counts:
            counts[type(event)] += 1

    read_chunks(db, firsts[:20])  # warm the cache to its bound
    index.tracer = count
    try:
        retained, peak = retained_and_peak(db, lookups)
    finally:
        index.tracer = None

    # Both paths ran many times: hits on the hot chunks, misses evicting.
    assert counts[TracePastChunkHit] > 2_000, counts
    assert counts[TracePastChunkMiss] > 1_000, counts
    assert counts[TracePastChunkEvict] == counts[TracePastChunkMiss], counts
    current, past = index.cached_chunks()
    assert current == N_CHUNKS - 1
    assert len(past) <= 16
    assert index.check_invariants() is None
    assert len(os.listdir("/dev/fd")) == fds_before
    assert retained < 64 * 1024, retained
    assert peak < 1024 * 1024, peak
