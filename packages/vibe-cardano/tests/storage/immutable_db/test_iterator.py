"""Streaming Haskell-written chunks: ``streamImpl`` and the API stream helpers.

The fixture chunks were written by the Haskell node, so the byte-level
oracle is the files themselves: every streamed block must be exactly the
chunk-file slice its secondary entry points at, with that entry's hash and
slot, a matching CRC, and a header whose block number and slot chain up.
Bounds, missing blocks, ``iteratorHasNext`` and closing follow
Impl/Iterator.hs (streamImpl, getSlotInfo, stepIterator, iteratorNextImpl,
iteratorHasNextImpl, iteratorCloseImpl, Iterator.hs:119-515). Every test
streams a real ``ImmutableDBImpl`` (``ImmutableDBImpl.stream``) opened in
place on a copy of the files; blocks and headers decode through the DB's
codec (``CardanoImmutableCodec``), as ``extractBlockComponent`` does through
its ``CodecConfig``.
"""

from __future__ import annotations

import gc
import hashlib
import threading
from pathlib import Path

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint, real_point_to_point
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.fs.api import ReadMode
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    ChecksumMismatchError,
    ClosedDBError,
    CorruptBlockError,
    EmptySlot,
    FileSystemError,
    InvalidIteratorRangeError,
    IteratorExhausted,
    IteratorResult,
    MissingBlockError,
    NewerThanTip,
    ParseError,
    StreamFromExclusive,
    StreamFromInclusive,
    StreamToInclusive,
    TrailingDataError,
    WrongHash,
    iterator_to_list,
    stream_after_known_point,
    stream_after_point,
    stream_all,
    traverse_iterator,
    tuple_component,
    valid_bounds,
)
from vibe.cardano.storage.immutable_db.cardano_codec import (
    CardanoDiskBlock,
    CardanoDiskHeader,
    CardanoNestedCtxt,
)
from vibe.cardano.storage.immutable_db.chunks import (
    chunk_slot_for_regular_block,
    simple_chunk_info,
)
from vibe.cardano.storage.immutable_db.impl import ImmutableDBImpl
from vibe.cardano.storage.immutable_db.iterator import ImmutableDBIterator
from vibe.cardano.storage.immutable_db.types import Block
from vibe.cardano.testing.fakes.fs import SimHasFS

from .haskell_db import (
    CONSECUTIVE_RUNS,
    PREVIEW_CHUNK_INFO,
    copy_fixtures,
    entries_of,
    fixture_bytes,
    shelley_header_fields,
)
from .imm_db import file_backed_index_at, open_db_at, open_dir, open_fixture_db
from .synthetic_block import SynCodec, mk_block

pytestmark = pytest.mark.golden

C = BlockComponent
ALL = tuple_component(
    C.GET_HASH,
    C.GET_SLOT,
    C.GET_IS_EBB,
    C.GET_BLOCK_SIZE,
    C.GET_HEADER_SIZE,
    C.GET_RAW_BLOCK,
    C.GET_RAW_HEADER,
    C.GET_NESTED_CTXT,
    C.GET_HEADER,
)
POINT = tuple_component(C.GET_SLOT, C.GET_HASH)

# Haskell's DB always uses the cached index (``cachedIndex``,
# Impl/Validation.hs:97-104), but streaming must not depend on the index:
# the file-backed one computes the last entry's block size from the chunk
# file size it is passed, the cache from its own entries.
INDEX_KINDS = pytest.mark.parametrize(
    "make_index", [None, file_backed_index_at], ids=["cached", "file_backed"]
)


def expected_rows(chunks: tuple[int, ...]) -> list[dict[str, object]]:
    """Every block of ``chunks``, read straight from the files: the secondary
    entry, the chunk-file slice it points at and its header slice.
    """
    rows = []
    for chunk in chunks:
        data = fixture_bytes(chunk, "chunk")
        entries = entries_of(chunk)
        ends = [e.block_offset for e in entries[1:]] + [len(data)]
        for e, end in zip(entries, ends, strict=True):
            raw = data[e.block_offset : end]
            hdr = raw[e.header_offset : e.header_offset + e.header_size]
            assert isinstance(e.block_or_ebb, Block)
            rows.append(
                {
                    "hash": e.header_hash,
                    "slot": e.block_or_ebb.slot,
                    "raw": raw,
                    "header": hdr,
                    "fields": shelley_header_fields(hdr),
                }
            )
    return rows


def points(chunks: tuple[int, ...]) -> list[RealPoint]:
    return [RealPoint(r["slot"], r["hash"]) for r in expected_rows(chunks)]  # type: ignore[arg-type]


@pytest.fixture
def db01(tmp_path: Path) -> ImmutableDBImpl:
    return open_fixture_db(tmp_path, (0, 1))


@pytest.fixture
def db3(tmp_path: Path) -> ImmutableDBImpl:
    return open_fixture_db(tmp_path, (30380, 30381, 30382))


def check_rows(got: list[tuple], rows: list[dict[str, object]]) -> None:
    assert len(got) == len(rows)
    prev_block_no = None
    for (h, slot, is_ebb, bsize, hsize, raw, raw_hdr, ctxt, header), row in zip(
        got, rows, strict=True
    ):
        assert h == row["hash"]
        assert slot == row["slot"]
        assert is_ebb is False
        assert raw == row["raw"]
        assert bsize == len(raw)
        assert raw_hdr == row["header"]
        assert hsize == len(raw_hdr)
        assert hashlib.blake2b(raw_hdr, digest_size=32).digest() == h
        assert ctxt == CardanoNestedCtxt(raw[1], len(raw))
        assert isinstance(header, CardanoDiskHeader)
        assert header.raw == raw_hdr
        hf = header.get_header_fields()
        fields = row["fields"]
        assert hf.block_no == fields.block_no  # type: ignore[attr-defined]
        assert hf.slot == slot == fields.slot  # type: ignore[attr-defined]
        assert hf.hash == h
        if prev_block_no is not None:
            assert hf.block_no == prev_block_no + 1
        prev_block_no = hf.block_no


# ---------------------------------------------------------------------------
# (1) Every block, in order, exactly as Haskell wrote it
# ---------------------------------------------------------------------------


@INDEX_KINDS
def test_stream_all_yields_every_fixture_block_from_genesis(
    tmp_path: Path, make_index: object
) -> None:
    db = open_fixture_db(tmp_path, (0, 1), make_index=make_index)
    rows = expected_rows((0, 1))
    got = iterator_to_list(stream_all(db, ALL))
    assert len(got) == 432
    check_rows(got, rows)


@INDEX_KINDS
def test_current_chunk_last_block_size_comes_from_the_state(
    tmp_path: Path, make_index: object
) -> None:
    """The last block of the current chunk is sized by the state's
    ``currentChunkOffset``, not the chunk file's size, which may already
    include a block appended after the state was read (Iterator.hs:548-573).
    Bytes past the offset, as an append in flight leaves them, are not
    streamed.
    """
    db = open_fixture_db(tmp_path, (0, 1), make_index=make_index)
    with (tmp_path / "00001.chunk").open("ab") as f:
        f.write(b"\x82\x06\x80")
    check_rows(iterator_to_list(stream_all(db, ALL)), expected_rows((0, 1)))
    # The point lookup sizes it the same way (getBlockComponentImpl,
    # Impl.hs:471-484).
    last_raw = fixture_bytes(1, "chunk")[entries_of(1)[-1].block_offset :]
    last = db.get_block_component(
        tuple_component(C.GET_BLOCK_SIZE, C.GET_RAW_BLOCK), points((0, 1))[-1]
    )
    assert last == (len(last_raw), last_raw)


def test_stream_over_three_conway_chunks(db3: ImmutableDBImpl) -> None:
    rows = expected_rows((30380, 30381, 30382))
    first = RealPoint(rows[0]["slot"], rows[0]["hash"])  # type: ignore[arg-type]
    tip = db3.get_tip()
    it = db3.stream(
        ALL, StreamFromInclusive(first), StreamToInclusive(RealPoint(tip.slot_no, tip.hash))
    )  # type: ignore[union-attr]
    got = iterator_to_list(it)  # type: ignore[arg-type]
    assert len(got) == 140 + 155 + 165
    check_rows(got, rows)
    # stream_after_point from the first block: everything after it.
    after = iterator_to_list(stream_after_point(db3, POINT, real_point_to_point(first)))  # type: ignore[arg-type]
    assert after == [(p.slot, p.hash) for p in points((30380, 30381, 30382))[1:]]


@pytest.mark.parametrize("run", CONSECUTIVE_RUNS)
def test_streamed_blocks_are_the_secondary_entries_in_order(tmp_path: Path, run: tuple) -> None:
    db = open_fixture_db(tmp_path, run)
    pts = points(run)
    it = db.stream(POINT, StreamFromInclusive(pts[0]), StreamToInclusive(pts[-1]))
    assert iterator_to_list(it) == [(p.slot, p.hash) for p in pts]  # type: ignore[arg-type]


def test_get_block_and_verified_block_decode_through_the_codec(db01: ImmutableDBImpl) -> None:
    rows = expected_rows((0, 1))
    it = stream_all(db01, tuple_component(C.GET_BLOCK, C.GET_VERIFIED_BLOCK))
    seen = 0
    while not isinstance(step := it.next(), IteratorExhausted):
        blk, vblk = step.value
        row = rows[seen]
        assert isinstance(blk, CardanoDiskBlock)
        assert blk == vblk
        assert blk.raw == row["raw"]
        assert blk.header.disk_tag == 5  # Alonzo
        assert blk.header.raw == row["header"]
        assert blk.header.get_header_fields().hash == row["hash"]
        seen += 1
    assert seen == len(rows)


# ---------------------------------------------------------------------------
# (2) Bounds, missing blocks, has_next, closing
# ---------------------------------------------------------------------------


def test_inclusive_and_exclusive_bounds_across_chunks(db3: ImmutableDBImpl) -> None:
    pts = points((30380, 30381, 30382))
    n80 = len(entries_of(30380))
    last80, first81 = pts[n80 - 1], pts[n80]
    end = pts[n80 + 10]

    def run(start: object, stop: RealPoint) -> list[RealPoint]:
        it = db3.stream(POINT, start, StreamToInclusive(stop))  # type: ignore[arg-type]
        return [RealPoint(s, h) for s, h in iterator_to_list(it)]  # type: ignore[arg-type]

    assert run(StreamFromInclusive(last80), end) == pts[n80 - 1 : n80 + 11]
    assert run(StreamFromExclusive(real_point_to_point(last80)), end) == pts[n80 : n80 + 11]
    assert run(StreamFromInclusive(first81), first81) == [first81]
    assert run(StreamFromExclusive(real_point_to_point(last80)), first81) == [first81]
    # An end bound in the last chunk, from the first chunk.
    assert run(StreamFromInclusive(pts[0]), pts[-1]) == pts


def test_missing_end_bound_is_checked_first(db3: ImmutableDBImpl) -> None:
    pts = points((30380, 30381, 30382))
    tip = db3.get_tip()
    tip_point = real_point_to_point(RealPoint(tip.slot_no, tip.hash))  # type: ignore[union-attr]
    newer = RealPoint(pts[-1].slot + 1, pts[-1].hash)
    wrong = RealPoint(pts[5].slot, b"\x00" * 32)
    # An empty slot strictly inside the chunk (not a chunk's first slot).
    empty_slot = next(
        p.slot + 1 for p, q in zip(pts, pts[1:], strict=False) if q.slot > p.slot + 2
    )
    empty = RealPoint(empty_slot, pts[0].hash)
    cs = chunk_slot_for_regular_block(PREVIEW_CHUNK_INFO, empty_slot)
    start = StreamFromInclusive(pts[0])

    assert db3.stream(POINT, start, StreamToInclusive(newer)) == NewerThanTip(newer, tip_point)
    assert db3.stream(POINT, start, StreamToInclusive(wrong)) == WrongHash(wrong, (pts[5].hash,))
    assert db3.stream(POINT, start, StreamToInclusive(empty)) == EmptySlot(
        empty, cs.chunk_index, (cs.chunk_relative.index,), None
    )
    # The first slot of a chunk might hold an EBB: both relative slots are read.
    first_of_chunk = RealPoint(30381 * 4320, pts[0].hash)
    if first_of_chunk not in pts:
        assert db3.stream(POINT, start, StreamToInclusive(first_of_chunk)) == EmptySlot(
            first_of_chunk, 30381, (0, 1), None
        )
    # A missing start bound, with a valid end bound.
    end = StreamToInclusive(pts[-1])
    assert db3.stream(POINT, StreamFromInclusive(wrong), end) == WrongHash(wrong, (pts[5].hash,))
    assert db3.stream(POINT, StreamFromExclusive(real_point_to_point(empty)), end) == EmptySlot(
        empty, cs.chunk_index, (cs.chunk_relative.index,), None
    )
    # Both bounds missing: the end bound's error.
    assert db3.stream(POINT, StreamFromInclusive(wrong), StreamToInclusive(newer)) == NewerThanTip(
        newer, tip_point
    )
    # A missing block is an answer, not a failure: the DB stays open.
    assert db3.get_tip() == tip


def test_invalid_ranges_raise_and_keep_the_db_open(db3: ImmutableDBImpl) -> None:
    pts = points((30380, 30381, 30382))
    a, b = pts[10], pts[20]
    with pytest.raises(InvalidIteratorRangeError):
        db3.stream(POINT, StreamFromInclusive(b), StreamToInclusive(a))
    with pytest.raises(InvalidIteratorRangeError):
        db3.stream(POINT, StreamFromExclusive(real_point_to_point(a)), StreamToInclusive(a))
    with pytest.raises(InvalidIteratorRangeError):
        # Invalid bounds are refused before the bounds are looked up.
        db3.stream(
            POINT,
            StreamFromInclusive(RealPoint(10**9, b"\x01" * 32)),
            StreamToInclusive(RealPoint(10**9 - 1, b"\x02" * 32)),
        )
    assert db3.get_tip() is not ORIGIN


def test_valid_bounds_matches_common_hs() -> None:
    a, b = RealPoint(5, b"a" * 32), RealPoint(5, b"b" * 32)
    to_a = StreamToInclusive(a)
    assert valid_bounds(StreamFromExclusive(ORIGIN), to_a)
    assert not valid_bounds(StreamFromExclusive(real_point_to_point(a)), to_a)
    # EBB then regular block in one slot: exclusive from one to the other.
    assert valid_bounds(StreamFromExclusive(real_point_to_point(b)), to_a)
    assert valid_bounds(StreamFromInclusive(a), to_a)
    assert valid_bounds(StreamFromInclusive(b), to_a)
    assert not valid_bounds(StreamFromInclusive(RealPoint(6, b"a" * 32)), to_a)
    assert not valid_bounds(
        StreamFromExclusive(real_point_to_point(RealPoint(6, b"c" * 32))), to_a
    )


def test_has_next_next_and_close(db3: ImmutableDBImpl) -> None:
    pts = points((30380, 30381, 30382))
    n80 = len(entries_of(30380))
    window = pts[n80 - 2 : n80 + 2]  # two blocks either side of a chunk boundary
    it = db3.stream(POINT, StreamFromInclusive(window[0]), StreamToInclusive(window[-1]))
    assert isinstance(it, ImmutableDBIterator)
    for p in window:
        assert it.has_next() == p
        assert it.has_next() == p  # idempotent
        assert it.next() == IteratorResult((p.slot, p.hash))
    assert it.has_next() is None
    assert it.next() is IteratorExhausted.ITERATOR_EXHAUSTED
    assert it.next() is IteratorExhausted.ITERATOR_EXHAUSTED
    it.close()
    it.close()

    it2 = db3.stream(POINT, StreamFromInclusive(window[0]), StreamToInclusive(window[-1]))
    handle = it2._state.chunk_handle  # type: ignore[union-attr]
    assert db3.env.has_fs.h_is_open(handle)
    it2.close()
    assert not db3.env.has_fs.h_is_open(handle)
    assert it2.has_next() is None
    assert it2.next() is IteratorExhausted.ITERATOR_EXHAUSTED


def test_exhaustion_releases_the_last_chunk_handle(db3: ImmutableDBImpl) -> None:
    pts = points((30380, 30381, 30382))
    it = db3.stream(POINT, StreamFromInclusive(pts[-3]), StreamToInclusive(pts[-1]))
    handle = it._state.chunk_handle  # type: ignore[union-attr]
    assert len(iterator_to_list(it)) == 3  # type: ignore[arg-type]
    assert not db3.env.has_fs.h_is_open(handle)


def test_next_on_a_closed_db_raises(db3: ImmutableDBImpl) -> None:
    pts = points((30380, 30381, 30382))
    it = db3.stream(POINT, StreamFromInclusive(pts[0]), StreamToInclusive(pts[3]))
    db3.close_db()
    with pytest.raises(ClosedDBError):
        it.next()
    with pytest.raises(ClosedDBError):
        db3.stream(POINT, StreamFromInclusive(pts[0]), StreamToInclusive(pts[3]))
    assert it.has_next() == pts[0]
    it.close()


def test_stream_after_point_and_known_point(db3: ImmutableDBImpl) -> None:
    pts = points((30380, 30381, 30382))
    tip_rp = pts[-1]
    # From the tip: nothing to stream.
    it = stream_after_point(db3, POINT, real_point_to_point(tip_rp))
    assert iterator_to_list(it) == []  # type: ignore[arg-type]
    # After the tip: NewerThanTip, raised as MissingBlockError by the known variant.
    newer = RealPoint(tip_rp.slot + 5, tip_rp.hash)
    missing = NewerThanTip(newer, real_point_to_point(tip_rp))
    assert stream_after_point(db3, POINT, real_point_to_point(newer)) == missing
    with pytest.raises(MissingBlockError) as exc:
        stream_after_known_point(db3, POINT, real_point_to_point(newer))
    assert exc.value.missing == missing
    # traverse_iterator applies its function on next.
    it2 = traverse_iterator(
        lambda sh: sh[0], stream_after_point(db3, POINT, real_point_to_point(pts[-4]))
    )  # type: ignore[arg-type]
    assert it2.has_next() == pts[-3]
    assert iterator_to_list(it2) == [p.slot for p in pts[-3:]]


def test_corrupt_block_bytes_fail_the_crc_and_close_the_db(tmp_path: Path) -> None:
    db = open_fixture_db(tmp_path, (0, 1))
    victim = entries_of(1)[3]
    path = tmp_path / "00001.chunk"
    data = bytearray(path.read_bytes())
    data[victim.block_offset + 40] ^= 0xFF
    path.write_bytes(bytes(data))
    pts = points((0, 1))
    n0 = len(entries_of(0))
    target = pts[n0 + 3]
    # Index-only components never read the block.
    it = db.stream(POINT, StreamFromInclusive(target), StreamToInclusive(target))
    assert iterator_to_list(it) == [(target.slot, target.hash)]  # type: ignore[arg-type]
    it = db.stream(C.GET_RAW_BLOCK, StreamFromInclusive(target), StreamToInclusive(target))
    with pytest.raises(ChecksumMismatchError) as exc:
        it.next()
    assert exc.value.point == target
    assert exc.value.expected == victim.checksum
    # An UnexpectedFailure closes the DB (withOpenState).
    with pytest.raises(ClosedDBError):
        db.get_tip()
    it.close()


def _stream_one(db: ImmutableDBImpl, component: BlockComponent, n: int) -> object:
    """An iterator over the ``n``-th block of fixture chunks 0-1."""
    target = points((0, 1))[n]
    return db.stream(component, StreamFromInclusive(target), StreamToInclusive(target))


def test_malformed_header_is_a_parse_error_and_closes_the_db(tmp_path: Path) -> None:
    """Any decode failure is ``ParseError`` (``throwParseErrors``,
    Iterator.hs:736-757), here a header array claiming 3 items whose third is
    missing (an end-of-input failure).
    """
    db = open_fixture_db(tmp_path, (0, 1))
    victim = entries_of(1)[3]
    path = tmp_path / "00001.chunk"
    data = bytearray(path.read_bytes())
    at = victim.block_offset + victim.header_offset
    assert data[at] == 0x82
    data[at] = 0x83
    path.write_bytes(bytes(data))
    it = _stream_one(db, C.GET_HEADER, len(entries_of(0)) + 3)
    with pytest.raises(ParseError) as exc:
        it.next()  # type: ignore[attr-defined]
    assert exc.value.point == points((0, 1))[len(entries_of(0)) + 3]
    with pytest.raises(ClosedDBError):
        db.get_tip()
    it.close()  # type: ignore[attr-defined]


def test_bytes_after_the_header_are_trailing_data(tmp_path: Path) -> None:
    """A header slice one byte longer than the header (the secondary entry's
    header size bumped by one) is ``TrailingDataError`` with that byte.
    """
    copy_fixtures(tmp_path, (0, 1))
    n = 3
    victim = entries_of(1)[n]
    sec = tmp_path / "00001.secondary"
    data = bytearray(sec.read_bytes())
    size_at = n * 56 + 8 + 2  # blockOffset (8), headerOffset (2), headerSize (2)
    assert int.from_bytes(data[size_at : size_at + 2]) == victim.header_size
    data[size_at : size_at + 2] = (victim.header_size + 1).to_bytes(2)
    sec.write_bytes(bytes(data))
    # Opened after the change: the current chunk's entries are cached on open.
    db = open_dir(tmp_path)
    chunk = fixture_bytes(1, "chunk")
    extra = chunk[victim.block_offset + victim.header_offset + victim.header_size]
    it = _stream_one(db, C.GET_HEADER, len(entries_of(0)) + n)
    with pytest.raises(TrailingDataError) as exc:
        it.next()  # type: ignore[attr-defined]
    assert exc.value.trailing == bytes([extra])
    with pytest.raises(ClosedDBError):
        db.get_tip()
    it.close()  # type: ignore[attr-defined]


@INDEX_KINDS
def test_truncated_chunk_file_is_a_file_system_error_and_closes_the_db(
    tmp_path: Path, make_index: object
) -> None:
    """An ``FsError`` while reading is wrapped as ``FileSystemError`` and
    closes the DB (``withOpenState`` runs under ``tryImmutableDB``,
    State.hs:240-243, Util.hs:111-133).
    """
    db = open_fixture_db(tmp_path, (0, 1), make_index=make_index)
    path = tmp_path / "00001.chunk"
    path.write_bytes(path.read_bytes()[:-10])
    it = _stream_one(db, C.GET_RAW_BLOCK, len(points((0, 1))) - 1)
    with pytest.raises(FileSystemError):
        it.next()  # type: ignore[attr-defined]
    with pytest.raises(ClosedDBError):
        db.get_tip()
    it.close()  # type: ignore[attr-defined]


def test_iterator_is_a_context_manager_and_releases_its_handle_when_dropped() -> None:
    fs = SimHasFS()
    db = open_db_at(None, has_fs=fs, chunk_info=simple_chunk_info(3), codec=SynCodec())
    for s in range(1, 8):
        db.append_block(mk_block(s, s - 1))

    def open_handles() -> int:
        return sum(1 for f in fs._handles.values() if f.is_open and isinstance(f.mode, ReadMode))

    with stream_all(db, C.GET_SLOT) as it:  # type: ignore[attr-defined]
        assert it.next() == IteratorResult(1)
        assert open_handles() == 1
    assert open_handles() == 0
    assert it.has_next() is None
    # Dropped without close: the handle goes with the iterator, as Haskell's
    # ResourceRegistry releases it (Iterator.hs:540-546).
    it = stream_all(db, C.GET_SLOT)
    for _ in range(4):  # into the second chunk
        it.next()
    assert open_handles() == 1
    del it
    gc.collect()
    assert open_handles() == 0


def test_failed_integrity_check_is_corrupt_block_error(tmp_path: Path) -> None:
    db = open_fixture_db(tmp_path, (0, 1), check_integrity=lambda _b: False)
    pts = points((0, 1))
    it = db.stream(C.GET_VERIFIED_BLOCK, StreamFromInclusive(pts[0]), StreamToInclusive(pts[1]))
    with pytest.raises(CorruptBlockError) as exc:
        it.next()
    assert exc.value.point == pts[0]
    it.close()


def test_concurrent_next_calls_stream_each_block_once(db01: ImmutableDBImpl) -> None:
    pts = points((0, 1))
    it = stream_all(db01, POINT)
    seen: list[tuple[int, bytes]] = []
    lock = threading.Lock()

    def worker() -> None:
        while not isinstance(step := it.next(), IteratorExhausted):
            with lock:
                seen.append(step.value)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(seen) == sorted((p.slot, p.hash) for p in pts)
    assert len(seen) == len(pts)
