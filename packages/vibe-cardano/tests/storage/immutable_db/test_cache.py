"""The index cache (``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Cache``):
LRU eviction, expiry, ``restart``, the invariants, the ``mmap``-backed past
chunks, and concurrent readers while appending.

Haskell's own cache tests are the state-machine test with a small
``CacheConfig``; :mod:`.test_model` runs that. These pin the cache's own
behaviour, which the model cannot see: which chunks are cached, the trace
events, and that evicted mappings are closed.
"""

from __future__ import annotations

import mmap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.fs.api import AllowExisting
from vibe.cardano.storage.immutable_db import cache as cache_mod
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    ClosedDBError,
    CorruptBlockError,
    InvalidFileError,
)
from vibe.cardano.storage.immutable_db.cache import (
    CacheConfig,
    PastChunkInfo,
    check_invariants,
    empty_cached,
    empty_current_chunk_info,
    open_chunk,
)
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDBImpl
from vibe.cardano.storage.immutable_db.index import cached_index
from vibe.cardano.storage.immutable_db.secondary import Entry
from vibe.cardano.storage.immutable_db.state import DbOpen, ImmutableDBEnv, mk_open_state
from vibe.cardano.storage.immutable_db.types import (
    Block,
    TraceCurrentChunkHit,
    TracePastChunkEvict,
    TracePastChunkHit,
    TracePastChunkMiss,
    TracePastChunksExpired,
    WithBlockSize,
)
from vibe.cardano.testing.fakes.fs import SimHasFS

from .imm_db import index_of, open_db_at
from .synthetic_block import SynBlock, SynCodec, SynHeader, is_valid, mk_block

EPOCH = 5
CHUNK_INFO = simple_chunk_info(EPOCH)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def build(
    tmp_path: Path, n_chunks: int, cache: CacheConfig, **kwargs: Any
) -> tuple[ImmutableDBImpl[Any, Any], list[SynBlock], list[object], Clock]:
    """A DB with two blocks in each of ``n_chunks`` chunks."""
    clock = Clock()
    events: list[object] = []
    db = open_db_at(
        tmp_path,
        chunk_info=CHUNK_INFO,
        codec=SynCodec(),
        cache_config=cache,
        check_integrity=is_valid,
        clock=clock,
        tracer=events.append,
        **kwargs,
    )
    blocks = []
    for c in range(n_chunks):
        for s in (1, 3):
            blk = mk_block(c * EPOCH + s, len(blocks), body=bytes([c]) * 7)
            clock.now += 1
            db.append_block(blk)
            blocks.append(blk)
    return db, blocks, events, clock


def point(blk: SynBlock) -> RealPoint:
    return RealPoint(blk.header.slot, blk.header.hash)


def read_chunk(db: ImmutableDBImpl[Any, Any], blocks: list[SynBlock], chunk: int) -> None:
    blk = next(b for b in blocks if b.header.slot // EPOCH == chunk)
    assert db.get_block_component(BlockComponent.GET_BLOCK, point(blk)) == blk


def test_lru_eviction_and_trace(tmp_path: Path) -> None:
    db, blocks, events, clock = build(tmp_path, 6, CacheConfig(2, 300))
    index = index_of(db)
    # Moving on to a chunk caches the previous one as the most recent past
    # chunk (openChunk), evicting the least recently used.
    assert index.cached_chunks() == (5, (3, 4))
    evicts = [e for e in events if isinstance(e, TracePastChunkEvict)]
    assert [e.chunk for e in evicts] == [0, 1, 2]
    events.clear()

    clock.now += 1
    read_chunk(db, blocks, 5)
    clock.now += 1
    read_chunk(db, blocks, 4)  # hit, now the most recent
    clock.now += 1
    read_chunk(db, blocks, 0)  # miss: loads 0, evicts 3 (least recent)
    assert index.cached_chunks() == (5, (0, 4))
    # A lookup reads the primary index, then the secondary (getSlotInfo):
    # two trips through the cache, traced each time as in Haskell.
    assert events == [
        TraceCurrentChunkHit(5, 2),
        TraceCurrentChunkHit(5, 2),
        TracePastChunkHit(4, 2),
        TracePastChunkHit(4, 2),
        TracePastChunkMiss(0, 2),
        TracePastChunkEvict(3, 2),
        TracePastChunkHit(0, 2),
    ]
    assert index.check_invariants() is None
    db.close_db()


def test_evicted_and_closed_chunks_are_unmapped(tmp_path: Path) -> None:
    db, blocks, _events, clock = build(tmp_path, 4, CacheConfig(1, 300))
    index = index_of(db)
    held: PastChunkInfo = index._cached.past_chunks_info[2][1]
    assert isinstance(held.primary, mmap.mmap) and isinstance(held.secondary, mmap.mmap)
    assert not held.primary.closed
    clock.now += 1
    read_chunk(db, blocks, 0)  # evicts chunk 2
    assert held.primary.closed and held.secondary.closed
    now_held: PastChunkInfo = index._cached.past_chunks_info[0][1]
    db.close_db()
    assert now_held.primary.closed and now_held.secondary.closed
    assert index.cached_chunks() == (3, ())


def test_garbage_collect_expires_unused_past_chunks(tmp_path: Path) -> None:
    db, blocks, events, clock = build(tmp_path, 4, CacheConfig(3, 10))
    index = index_of(db)
    assert index.cached_chunks() == (3, (0, 1, 2))
    clock.now += 5
    read_chunk(db, blocks, 1)  # chunk 1 used at now
    # Chunks 0 and 2 were last used at least 10 s before; 1 was not.
    used_2 = index._cached.past_chunks_info[2][0]
    event = index.garbage_collect(used_2 + 10)
    assert event == TracePastChunksExpired((0, 2), 1)
    assert index.cached_chunks() == (3, (1,))
    assert index.garbage_collect(used_2 + 10) is None
    assert index.check_invariants() is None
    # Expired chunks load again on demand.
    read_chunk(db, blocks, 0)
    assert index.cached_chunks() == (3, (0, 1))
    del events
    db.close_db()


def test_expire_unused_chunks_thread(tmp_path: Path) -> None:
    """``expireUnusedChunks`` as a background thread, stopped by ``close``."""
    threads: list[threading.Thread] = []

    def spawn(loop: Any) -> None:
        t = threading.Thread(target=loop, daemon=True)
        threads.append(t)
        t.start()

    events: list[object] = []
    fs_dir = tmp_path
    db = open_db_at(
        fs_dir, chunk_info=CHUNK_INFO, codec=SynCodec(), cache_config=CacheConfig(4, 0.05)
    )
    for c in range(3):
        db.append_block(mk_block(c * EPOCH + 1, c))
    db.close_db()
    from vibe.cardano.storage.fs.api import MountPoint
    from vibe.cardano.storage.fs.io import io_has_fs

    fs = io_has_fs(MountPoint(str(fs_dir)))
    index = cached_index(fs, events.append, CacheConfig(4, 0.05), CHUNK_INFO, 2, spawn=spawn)
    assert len(threads) == 1 and threads[0].is_alive()
    index.read_offsets(0, [])
    assert index.cached_chunks() == (2, (0,))
    deadline = time.monotonic() + 5
    while index.cached_chunks()[1] and time.monotonic() < deadline:
        time.sleep(0.01)
    assert index.cached_chunks() == (2, ())
    assert TracePastChunksExpired((0,), 0) in events
    with pytest.raises(RuntimeError, match="background thread still running"):
        index.restart(2)
    index.close()
    threads[0].join(timeout=5)
    assert not threads[0].is_alive()
    index.restart(2)  # Cache.hs:687-710: allowed once closed; respawns.
    assert len(threads) == 2 and threads[1].is_alive()
    index.close()
    threads[1].join(timeout=5)


def test_restart_reloads_the_current_chunk(tmp_path: Path) -> None:
    db, blocks, _events, _clock = build(tmp_path, 3, CacheConfig(2, 300))
    index = index_of(db)
    index.close()
    index.restart(2)
    assert index.cached_chunks() == (2, ())
    current = index._cached.current_chunk_info
    assert current.nb_entries == 2
    assert [current.entry(i)[0].header_hash for i in range(2)] == [
        b.header.hash for b in blocks[4:6]
    ]


def test_miss_while_closed_reads_bytes_and_caches_nothing(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """Between ``close`` and ``restart`` (where ``deleteAfter`` truncates), a
    miss must not map the files: it reads them into bytes and caches nothing.
    """
    db, _blocks, _events, _clock = build(tmp_path, 4, CacheConfig(1, 300))
    index = index_of(db)
    expected = index.read_first_filled_slot(0)
    loaded: list[PastChunkInfo] = []
    real_load = cache_mod.load_past_chunk_info

    def spy(*args: Any, **kwargs: Any) -> PastChunkInfo:
        info = real_load(*args, **kwargs)
        loaded.append(info)
        return info

    monkeypatch.setattr(cache_mod, "load_past_chunk_info", spy)
    index.close()
    assert index.read_first_filled_slot(0) == expected
    assert len(loaded) == 1
    assert isinstance(loaded[0].primary, bytes) and isinstance(loaded[0].secondary, bytes)
    assert index.cached_chunks() == (3, ())
    index.restart(3)
    assert index.read_first_filled_slot(0) == expected
    assert isinstance(loaded[1].primary, mmap.mmap)
    assert index.cached_chunks() == (3, (0,))
    index.close()


def test_close_waits_for_an_in_flight_load_and_drops_its_mapping(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """A reader that mapped a chunk before ``close`` must not keep the mapping
    after it: ``close`` waits for the load, the reader drops the mapping and
    retries with bytes. Otherwise a truncation right after ``close`` could
    ``SIGBUS`` the reader.
    """
    db, _blocks, _events, _clock = build(tmp_path, 4, CacheConfig(1, 300))
    index = index_of(db)
    expected = index.read_first_filled_slot(0)
    index.read_first_filled_slot(1)  # evicts chunk 0 again
    real_load = cache_mod.load_past_chunk_info
    mapped = threading.Event()
    release = threading.Event()
    loaded: list[PastChunkInfo] = []

    def slow_load(*args: Any, **kwargs: Any) -> PastChunkInfo:
        info = real_load(*args, **kwargs)
        loaded.append(info)
        if len(loaded) == 1:
            mapped.set()
            assert release.wait(5)
        return info

    monkeypatch.setattr(cache_mod, "load_past_chunk_info", slow_load)
    results: list[object] = []
    reader = threading.Thread(target=lambda: results.append(index.read_first_filled_slot(0)))
    reader.start()
    assert mapped.wait(5)
    closer = threading.Thread(target=index.close)
    closer.start()
    closer.join(timeout=0.2)
    assert closer.is_alive()  # waiting for the in-flight load
    release.set()
    closer.join(timeout=5)
    reader.join(timeout=5)
    assert not closer.is_alive() and not reader.is_alive()
    assert results == [expected]
    first, retry = loaded
    assert isinstance(first.primary, mmap.mmap) and first.primary.closed
    assert first.secondary.closed  # type: ignore[union-attr]
    assert isinstance(retry.primary, bytes)
    assert index.cached_chunks() == (3, ())


def test_cache_config_must_cache_something(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="pastChunksToCache"):
        open_db_at(tmp_path, cache_config=CacheConfig(0, 300))


def test_check_invariants_messages() -> None:
    info = empty_current_chunk_info(3)
    cached = empty_cached(3, info)
    assert check_invariants(1, cached) is None
    past = PastChunkInfo(1, b"", b"", 0, False)
    cached.past_chunks_info[1] = (0.0, past)
    assert check_invariants(1, cached) == "nbPastChunks (0) /= PSQ.size pastChunksInfo (1)"
    cached.nb_past_chunks = 1
    assert check_invariants(1, cached) is None
    cached.past_chunks_info[4] = (0.0, past)
    cached.nb_past_chunks = 2
    assert check_invariants(5, cached) == "past chunk (4) >= current chunk (3)"
    del cached.past_chunks_info[4]
    cached.past_chunks_info[0] = (0.0, past)
    assert check_invariants(1, cached) == "PSQ.size pastChunksInfo (2) > pastChunksToCache (1)"


def test_open_chunk_only_moves_to_the_next_chunk() -> None:
    cached = empty_cached(3, empty_current_chunk_info(3))
    with pytest.raises(RuntimeError, match="Going from chunk 3 to 5"):
        open_chunk(5, 0.0, empty_current_chunk_info(5), lambda: pytest.fail(), cached)
    replacement = empty_current_chunk_info(3)
    assert open_chunk(3, 0.0, replacement, lambda: pytest.fail(), cached) is None
    assert cached.current_chunk_info is replacement and cached.nb_past_chunks == 0


def test_append_entry_to_a_past_chunk_is_a_bug(tmp_path: Path) -> None:
    db, _blocks, _events, _clock = build(tmp_path, 2, CacheConfig(2, 300))
    st = db.env.internal_state
    assert isinstance(st, DbOpen)
    entry = Entry(0, 0, 0, 0, b"\x00" * 32, Block(0))
    with pytest.raises(RuntimeError, match="Appending to chunk 0"):
        index_of(db).append_entry(
            0, st.open_state.current_secondary_handle, WithBlockSize(1, entry)
        )
    db.close_db()


def test_missing_secondary_entry_is_an_invalid_file(tmp_path: Path) -> None:
    db, _blocks, _events, _clock = build(tmp_path, 2, CacheConfig(2, 300))
    with pytest.raises(InvalidFileError, match="no entry missing for 560"):
        index_of(db).read_entries(0, [(False, 560)])
    db.close_db()


def test_partial_secondary_entry_on_load(tmp_path: Path) -> None:
    db, blocks, _events, _clock = build(tmp_path, 3, CacheConfig(1, 300))
    with (tmp_path / "00000.secondary").open("ab") as f:
        f.write(b"\x00" * 3)
    with pytest.raises(InvalidFileError, match="not enough bytes"):
        read_chunk(db, blocks, 0)
    # An unexpected failure closes the DB (modifyOpenState/withOpenState).
    with pytest.raises(ClosedDBError):
        db.get_tip()


def test_integrity_failure_on_synthetic_block(tmp_path: Path) -> None:
    db = open_db_at(tmp_path, chunk_info=CHUNK_INFO, codec=SynCodec(), check_integrity=is_valid)
    bad = SynBlock(SynHeader(2, 0, b"\x42" * 32, None, valid=False), b"x")
    db.append_block(bad)
    assert db.get_block_component(BlockComponent.GET_BLOCK, point(bad)) == bad
    with pytest.raises(CorruptBlockError):
        db.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, point(bad))


def test_in_memory_file_system(tmp_path: Path) -> None:
    """Off the real file system the past chunks are plain bytes, not maps."""
    fs = SimHasFS()
    config = CacheConfig(2, 300)
    index = cached_index(fs, None, config, CHUNK_INFO, 0)
    ost = mk_open_state(fs, index, 0, ORIGIN, AllowExisting.MUST_BE_NEW)
    db = ImmutableDBImpl(
        ImmutableDBEnv(fs, DbOpen(ost), is_valid, CHUNK_INFO, None, config, SynCodec())
    )
    blocks = [mk_block(s, i) for i, s in enumerate(range(0, 40, 3))]
    for b in blocks:
        db.append_block(b)
    for b in blocks:
        assert db.get_block_component(BlockComponent.GET_BLOCK, point(b)) == b
    _current, past = index.cached_chunks()
    assert past
    for c in past:
        assert isinstance(index._cached.past_chunks_info[c][1].primary, bytes)
    db.close_db()


def test_concurrent_readers_while_appending(tmp_path: Path) -> None:
    """Readers never wait for the appender (``withOpenState`` reads the last
    state put) and always see a consistent DB: every block appended before a
    read started is found, whole and checksummed.
    """
    db = open_db_at(
        tmp_path, chunk_info=CHUNK_INFO, codec=SynCodec(), cache_config=CacheConfig(2, 300)
    )
    blocks = [mk_block(s, i, body=bytes([i % 256]) * 50) for i, s in enumerate(range(1, 400, 2))]
    appended: list[SynBlock] = []
    errors: list[BaseException] = []
    done = threading.Event()

    def reader(seed: int) -> None:
        i = seed
        try:
            while not done.is_set() or i % 50:
                snapshot = list(appended)
                if snapshot:
                    b = snapshot[(i * 7919) % len(snapshot)]
                    assert db.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, point(b)) == b
                i += 1
        except BaseException as e:  # pragma: no cover - reported below
            errors.append(e)

    readers = [threading.Thread(target=reader, args=(k,)) for k in range(4)]
    for t in readers:
        t.start()
    for b in blocks:
        db.append_block(b)
        appended.append(b)
    done.set()
    for t in readers:
        t.join(timeout=30)
    assert not errors, errors[0]
    assert index_of(db).check_invariants() is None
    db.close_db()


def test_map_file_holds_no_descriptor(tmp_path: Path) -> None:
    """``trackfd=False``: a cached past chunk keeps no file descriptor open."""
    import os

    def open_fds() -> int:
        return len(os.listdir("/dev/fd"))

    db, blocks, _events, clock = build(tmp_path, 12, CacheConfig(8, 300))
    before = open_fds()
    for c in range(8):
        clock.now += 1
        read_chunk(db, blocks, c)
    assert len(index_of(db).cached_chunks()[1]) == 8
    assert open_fds() == before
    db.close_db()
    assert cache_mod.ENTRY_SIZE == 56
