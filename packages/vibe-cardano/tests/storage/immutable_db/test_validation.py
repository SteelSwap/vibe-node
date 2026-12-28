"""ImmutableDB opening and validation: the pieces of ``Impl/Validation.hs``
and ``Impl/Parser.hs`` one at a time, the trace events, and how ``open_db``
uses its arguments. The crash-cut corpus is in ``test_validation_corpus``;
the ``Reopen`` and ``Corruption`` commands of the state machine in
``test_model``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import DecoderError
from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import GENESIS_HASH, ORIGIN, BlockHash, Point
from vibe.cardano.storage.chain_db.args import default_args, ensure_validate_all
from vibe.cardano.storage.fs.api import AllowExisting, AppendMode, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import primary
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    ClosedDBError,
    CorruptBlockError,
)
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec, cbor_item_end
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import (
    ImmutableDbArgs,
    ImmutableDBImpl,
    integrity_unavailable,
    open_db,
    spawn_daemon_thread,
)
from vibe.cardano.storage.immutable_db.parser import parse_chunk_file
from vibe.cardano.storage.immutable_db.secondary import Entry
from vibe.cardano.storage.immutable_db.types import (
    EBB,
    Block,
    ChunkErrCorrupt,
    ChunkErrHashMismatch,
    ChunkErrRead,
    ChunkFileDoesntFit,
    ChunkValidationEvent,
    DBAlreadyClosed,
    DBClosed,
    InvalidChunkFile,
    InvalidPrimaryIndex,
    InvalidSecondaryIndex,
    Migrating,
    MissingChunkFile,
    MissingPrimaryIndex,
    MissingSecondaryIndex,
    NoValidLastLocation,
    RewritePrimaryIndex,
    RewriteSecondaryIndex,
    StartedValidatingChunk,
    ValidatedChunk,
    ValidatedLastLocation,
    ValidationPolicy,
    WithCacheEvent,
)
from vibe.cardano.storage.immutable_db.util import fs_path_chunk_file
from vibe.cardano.storage.immutable_db.validation import (
    ShouldBeFinalised,
    _fixup_ebb,
    reconstruct_primary_index,
)
from vibe.cardano.testing.fakes.fs import SimHasFS

from .haskell_db import PREVIEW_CHUNK_INFO, copy_fixtures, entries_of, fixture_bytes
from .synthetic_block import SynCodec, mk_block
from .validation_corpus import fixture_chunk, oracle_integrity, primary_bytes

ALL = ValidationPolicy.VALIDATE_ALL_CHUNKS
MOST_RECENT = ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK


def open_dir(
    d: Path,
    policy: ValidationPolicy = MOST_RECENT,
    *,
    tracer: Callable[[object], None] | None = None,
    check_integrity: Callable[[Any], bool] = oracle_integrity,
    spawn: Any = None,
) -> ImmutableDBImpl[Any, Any]:
    return open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(d))),
            chunk_info=PREVIEW_CHUNK_INFO,
            codec_config=CardanoImmutableCodec(),
            check_integrity=check_integrity,
            tracer=tracer,
            validation_policy=policy,
            spawn=spawn,
        )
    )


def validation_events(events: list[object]) -> list[object]:
    return [e.event if isinstance(e, ChunkValidationEvent) else e for e in events]


# ---------------------------------------------------------------------------
# Framing the blocks of a chunk file
# ---------------------------------------------------------------------------


def test_cbor_item_end_frames_every_fixture_block() -> None:
    for chunk in (0, 1, 30380, 30381, 30382):
        fc = fixture_chunk(chunk)
        for start, end in zip(fc.starts, fc.ends, strict=True):
            assert cbor_item_end(fc.files["chunk"], start) == end


@pytest.mark.parametrize(
    ("data", "end"),
    [
        (b"\x00", 1),
        (b"\x18\x20", 2),
        (b"\x1b" + bytes(8), 9),
        (b"\x43abc", 4),
        (b"\x82\x01\x02", 3),
        (b"\x9f\x01\x82\x02\x03\xff", 6),
        (b"\xa1\x01\x02", 3),
        (b"\xbf\x01\x02\xff", 4),
        (b"\x5f\x41a\x42bc\xff", 7),
        (b"\xd8\x18\x41a", 4),
        (b"\x80\x00", 1),  # only the first item
        (b"\xf9\x00\x00", 3),
        (b"\xf8\x20", 2),
    ],
)
def test_cbor_item_end_well_formed(data: bytes, end: int) -> None:
    assert cbor_item_end(data, 0) == end


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x82\x01",  # cut short
        b"\x43ab",
        b"\x1b\x00",
        b"\x1c",  # reserved additional information
        b"\xff",  # break outside an indefinite-length item
        b"\x82\x01\xff",
        b"\x1f",  # indefinite unsigned integer
        b"\xdf",  # indefinite tag
        b"\x5f\x61a\xff",  # text chunk in a byte string
        b"\x5f\x5f\xff\xff",  # nested indefinite chunk
        b"\x9f\xc1\xff",  # break after a tag
        b"\xf8\x10",  # one-byte simple value below 32
        b"\x9f\x01",  # no break
    ],
)
def test_cbor_item_end_ill_formed_or_cut(data: bytes) -> None:
    with pytest.raises(DecoderError):
        cbor_item_end(data, 0)


@settings(max_examples=200, deadline=None)
@given(st.binary(max_size=64), st.integers(0, 64))
def test_cbor_item_end_never_crashes(data: bytes, offset: int) -> None:
    """Any bytes either frame within the buffer or raise ``DecoderError``."""
    offset = min(offset, len(data))
    try:
        end = cbor_item_end(data, offset)
    except DecoderError:
        return
    assert offset < end <= len(data)


# ---------------------------------------------------------------------------
# The parser (Parser.hs)
# ---------------------------------------------------------------------------


def _parse(d: Path, chunk: int, expected: list[int], integrity: Callable[[Any], bool]) -> Any:
    fs = io_has_fs(MountPoint(str(d)))
    return parse_chunk_file(
        CardanoImmutableCodec(), fs, integrity, fs_path_chunk_file(chunk), expected
    )


def test_parser_entries_are_haskells(tmp_path: Path) -> None:
    """With Haskell's CRCs, the parsed entries are Haskell's secondary
    entries, and the previous hashes chain.
    """
    copy_fixtures(tmp_path, (30381,))
    fc = fixture_chunk(30381)
    entries = entries_of(30381)
    parsed, err = _parse(tmp_path, 30381, [e.checksum for e in entries], integrity_unavailable)
    assert err is None
    assert [s.entry for s, _ in parsed] == entries
    assert [(s.slot_no, s.block_no) for s, _ in parsed] == [
        (t.slot_no, t.block_no) for t in fc.tips
    ]
    for (_, prev), tip in zip(parsed[1:], fc.tips, strict=False):
        assert prev == BlockHash(tip.hash)


def test_parser_checks_crc_then_integrity(tmp_path: Path) -> None:
    """A CRC mismatch, or no CRC, falls back on the integrity check; the
    next block is compared with the next CRC either way (Parser.hs:145-157).
    """
    copy_fixtures(tmp_path, (30380,))
    crcs = [e.checksum for e in entries_of(30380)]
    asked: list[int] = []

    def integrity(blk: Any) -> bool:
        asked.append(blk.header.slot)
        return True

    wrong = list(crcs)
    wrong[3] ^= 1
    parsed, err = _parse(tmp_path, 30380, wrong[:10], integrity)
    assert err is None and len(parsed) == len(crcs)
    tips = fixture_chunk(30380).tips
    assert asked == [tips[3].slot_no] + [t.slot_no for t in tips[10:]]

    parsed, err = _parse(tmp_path, 30380, wrong, integrity_unavailable)
    assert len(parsed) == 3
    assert err == (
        ChunkErrCorrupt(Point(tips[3].slot_no, tips[3].hash)),
        fixture_chunk(30380).starts[3],
    )


def test_parser_hash_mismatch(tmp_path: Path) -> None:
    """A genuine block in the wrong place (it passes its integrity check)
    does not point back to the block before it: ``ChunkErrHashMismatch`` at
    its offset (Parser.hs:197-210).
    """
    fc = fixture_chunk(30380)
    data = fc.files["chunk"]
    other = fixture_chunk(30381)
    stranger = other.files["chunk"][other.starts[0] : other.ends[0]]
    (tmp_path / "30380.chunk").write_bytes(data[: fc.ends[4]] + stranger)
    parsed, err = _parse(tmp_path, 30380, [], oracle_integrity)
    assert len(parsed) == 5
    assert err == (
        ChunkErrHashMismatch(fc.tips[4].hash, BlockHash(fc.tips[-1].hash)),
        fc.ends[4],
    )


def test_parser_read_error_at_block_start(tmp_path: Path) -> None:
    fc = fixture_chunk(30382)
    (tmp_path / "30382.chunk").write_bytes(fc.files["chunk"][: fc.starts[7] + 5])
    parsed, err = _parse(tmp_path, 30382, [], oracle_integrity)
    assert len(parsed) == 7
    assert isinstance(err[0], ChunkErrRead) and err[1] == fc.starts[7]
    (tmp_path / "30382.chunk").write_bytes(b"")
    assert _parse(tmp_path, 30382, [], oracle_integrity) == ([], None)


def test_parser_on_a_simulated_file_system() -> None:
    """Off the real file system the chunk file is read into bytes."""
    fs = SimHasFS()
    codec = SynCodec()
    blocks = [mk_block(1, 0)]
    blocks.append(mk_block(3, 1, prev_hash=BlockHash(blocks[0].header.hash)))
    h = fs.h_open(fs_path_chunk_file(0), AppendMode(AllowExisting.MUST_BE_NEW))
    for b in blocks:
        fs.h_put_some(h, codec.encode_disk(b))
    fs.h_close(h)
    parsed, err = parse_chunk_file(codec, fs, lambda _b: True, fs_path_chunk_file(0), [])
    assert err is None
    assert [s.entry.header_hash for s, _ in parsed] == [b.header.hash for b in blocks]
    assert parsed[0][1] is GENESIS_HASH
    assert parsed[1][1] == BlockHash(blocks[0].header.hash)


# ---------------------------------------------------------------------------
# reconstructPrimaryIndex and fixupEBB
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chunk", [0, 1, 30380, 30381, 30382])
def test_reconstruct_primary_index_is_haskells(chunk: int) -> None:
    """From the blocks alone: Haskell's (finalised) primary index file, and
    its prefix up to the last block when not finalised.
    """
    fc = fixture_chunk(chunk)
    blocks = [Block(t.slot_no) for t in fc.tips]
    finalised = reconstruct_primary_index(
        PREVIEW_CHUNK_INFO, ShouldBeFinalised.SHOULD_BE_FINALISED, chunk, blocks
    )
    assert primary.encode(finalised) == fixture_bytes(chunk, "primary")
    unfinalised = reconstruct_primary_index(
        PREVIEW_CHUNK_INFO, ShouldBeFinalised.SHOULD_NOT_BE_FINALISED, chunk, blocks
    )
    assert primary.encode(unfinalised) == primary_bytes(chunk, fc.n, finalised=False)
    empty = reconstruct_primary_index(
        PREVIEW_CHUNK_INFO, ShouldBeFinalised.SHOULD_NOT_BE_FINALISED, chunk, []
    )
    assert primary.encode(empty) == b"\x01" + bytes(4)


def test_reconstruct_primary_index_with_an_ebb() -> None:
    """Relative slot 0 holds the EBB; the regular block of the EBB's slot is
    relative slot 1 (``chunkSlotForBlockOrEBB``).
    """
    info = simple_chunk_info(5)
    idx = reconstruct_primary_index(
        info, ShouldBeFinalised.SHOULD_BE_FINALISED, 2, [EBB(2), Block(10), Block(13)]
    )
    assert primary.to_secondary_offsets(idx) == [0, 56, 112, 112, 112, 168, 168]
    with pytest.raises(RuntimeError, match="non-increasing"):
        reconstruct_primary_index(
            info, ShouldBeFinalised.SHOULD_NOT_BE_FINALISED, 2, [Block(12), Block(11)]
        )


def test_fixup_ebb() -> None:
    """The first entry read as an EBB stays one only if its epoch is the
    chunk (Validation.hs:547-553).
    """

    def entry(boe: Block | EBB) -> Entry:
        return Entry(0, 0, 0, 0, bytes(32), boe)

    assert _fixup_ebb(3, [entry(EBB(3))]) == [entry(EBB(3))]
    assert _fixup_ebb(3, [entry(EBB(21600)), entry(Block(9))]) == [
        entry(Block(21600)),
        entry(Block(9)),
    ]
    assert _fixup_ebb(3, []) == []


# ---------------------------------------------------------------------------
# Opening: traces, migration, arguments
# ---------------------------------------------------------------------------


def test_open_creates_an_empty_db(tmp_path: Path) -> None:
    d = tmp_path / "new" / "immutable"
    events: list[object] = []
    db = open_dir(d, tracer=events.append)
    assert db.get_tip() is ORIGIN
    assert events == [NoValidLastLocation()]
    db.close_db()
    db.close_db()
    assert events[-2:] == [DBClosed(), DBAlreadyClosed()]
    assert sorted(p.name for p in d.iterdir()) == [
        "00000.chunk",
        "00000.primary",
        "00000.secondary",
    ]
    with pytest.raises(ClosedDBError):
        db.get_tip()


def test_left_over_index_files_without_chunks_are_removed(tmp_path: Path) -> None:
    (tmp_path / "00000.primary").write_bytes(b"\x01" + bytes(8))
    (tmp_path / "00007.secondary").write_bytes(b"junk")
    (tmp_path / "clean").write_bytes(b"")
    db = open_dir(tmp_path, ALL)
    assert db.get_tip() is ORIGIN
    db.close_db()
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "00000.chunk",
        "00000.primary",
        "00000.secondary",
        "clean",
    ]


def test_trace_of_a_clean_open(tmp_path: Path) -> None:
    copy_fixtures(tmp_path, (0, 1))
    events: list[object] = []
    db = open_dir(tmp_path, ALL, tracer=events.append)
    tip = db.get_tip()
    db.close_db()
    assert validation_events(events) == [
        StartedValidatingChunk(0, 1),
        # fixupEBB guesses chunk 0's first entry (slot 0) is an EBB of epoch 0,
        # so the entries differ and Haskell rewrites the same bytes.
        RewriteSecondaryIndex(0),
        ValidatedChunk(0, 1),
        StartedValidatingChunk(1, 1),
        RewritePrimaryIndex(1),  # unfinalised: the most recent chunk
        ValidatedLastLocation(1, tip),
        DBClosed(),
    ]
    assert (tmp_path / "00000.secondary").read_bytes() == fixture_bytes(0, "secondary")


def test_trace_of_repairs(tmp_path: Path) -> None:
    """Cut chunk 0 inside block 9, drop chunk 1's primary, cut its secondary
    mid-entry: chunk 0 is truncated, chunk 1 no longer fits and goes.
    """
    copy_fixtures(tmp_path, (0, 1))
    fc = fixture_chunk(0)
    (tmp_path / "00000.chunk").write_bytes(fc.files["chunk"][: fc.starts[9] + 30])
    (tmp_path / "00001.primary").unlink()
    events: list[object] = []
    db = open_dir(tmp_path, ALL, tracer=events.append)
    assert db.get_tip() == fc.tips[8]
    db.close_db()
    ev = validation_events(events)
    assert isinstance(ev[1], InvalidChunkFile) and isinstance(ev[1].error, ChunkErrRead)
    assert ev == [
        StartedValidatingChunk(0, 1),
        InvalidChunkFile(0, ev[1].error),
        RewriteSecondaryIndex(0),
        RewritePrimaryIndex(0),
        ValidatedChunk(0, 1),
        StartedValidatingChunk(1, 1),
        # Stops before chunk 1's index files are looked at.
        ChunkFileDoesntFit(BlockHash(fc.tips[8].hash), BlockHash(fc.tips[-1].hash)),
        ValidatedLastLocation(0, fc.tips[8]),
        DBClosed(),
    ]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "00000.chunk",
        "00000.primary",
        "00000.secondary",
    ]
    assert (tmp_path / "00000.primary").read_bytes() == primary_bytes(0, 9, finalised=False)


def test_trace_of_index_problems(tmp_path: Path) -> None:
    copy_fixtures(tmp_path, (30382,))
    (tmp_path / "30382.primary").write_bytes(b"\x02")
    (tmp_path / "30382.secondary").write_bytes(fixture_bytes(30382, "secondary")[:-1])
    events: list[object] = []
    db = open_dir(tmp_path, tracer=events.append)
    db.close_db()
    assert validation_events(events)[:5] == [
        StartedValidatingChunk(30382, 30382),
        InvalidSecondaryIndex(30382),
        RewriteSecondaryIndex(30382),
        InvalidPrimaryIndex(30382),
        RewritePrimaryIndex(30382),
    ]
    (tmp_path / "30382.secondary").unlink()
    (tmp_path / "30382.primary").unlink()
    events.clear()
    open_dir(tmp_path, tracer=events.append).close_db()
    assert validation_events(events)[:5] == [
        StartedValidatingChunk(30382, 30382),
        MissingSecondaryIndex(30382),
        RewriteSecondaryIndex(30382),
        MissingPrimaryIndex(30382),
        RewritePrimaryIndex(30382),
    ]


def test_most_recent_walks_back_over_missing_chunks(tmp_path: Path) -> None:
    copy_fixtures(tmp_path, (30380,))
    (tmp_path / "30383.chunk").write_bytes(b"")
    events: list[object] = []
    db = open_dir(tmp_path, tracer=events.append)
    assert db.get_tip() == fixture_chunk(30380).tips[-1]
    db.close_db()
    ev = validation_events(events)
    assert ev[:6] == [
        StartedValidatingChunk(30383, 30383),
        MissingSecondaryIndex(30383),
        RewriteSecondaryIndex(30383),
        MissingPrimaryIndex(30383),
        RewritePrimaryIndex(30383),
        StartedValidatingChunk(30382, 30383),
    ]
    assert MissingChunkFile(30381) in ev
    assert ValidatedChunk(30383, 30383) in ev
    assert not (tmp_path / "30383.chunk").exists()


def test_migrate_renames_epoch_files(tmp_path: Path) -> None:
    copy_fixtures(tmp_path, (30382,))
    (tmp_path / "30382.chunk").rename(tmp_path / "30382.epoch")
    events: list[object] = []
    db = open_dir(tmp_path, tracer=events.append)
    assert db.get_tip() == fixture_chunk(30382).tips[-1]
    db.close_db()
    assert events[0] == Migrating(".epoch files to .chunk files")
    assert (tmp_path / "30382.chunk").read_bytes() == fixture_bytes(30382, "chunk")
    assert not (tmp_path / "30382.epoch").exists()


def test_cache_events_are_wrapped(tmp_path: Path) -> None:
    copy_fixtures(tmp_path, (30381, 30382))
    events: list[object] = []
    db = open_dir(tmp_path, tracer=events.append)
    pt = fixture_chunk(30381).tips[0]
    db.get_block_component(BlockComponent.GET_HASH, RealPoint(pt.slot_no, pt.hash))
    db.close_db()
    assert any(isinstance(e, WithCacheEvent) for e in events)


def test_ensure_validate_all_reaches_the_immutable_db(tmp_path: Path) -> None:
    """After an unclean shutdown the node opens with ``ensure_validate_all``
    of the ChainDB arguments (Args.hs:162-175): a broken earlier chunk, which
    the default ``VALIDATE_MOST_RECENT_CHUNK`` does not read, is then found.
    """
    copy_fixtures(tmp_path, (0, 1))
    fc = fixture_chunk(0)
    (tmp_path / "00000.chunk").write_bytes(fc.files["chunk"][: fc.starts[100]])
    assert "validation_policy" not in default_args().imm_overrides
    db = open_dir(tmp_path, ImmutableDbArgs.__dataclass_fields__["validation_policy"].default)
    assert db.get_tip() == fixture_chunk(1).tips[-1]
    db.close_db()
    db = open_dir(tmp_path, ensure_validate_all(default_args()).imm_overrides["validation_policy"])
    assert db.get_tip() == fc.tips[99]
    db.close_db()
    assert not (tmp_path / "00001.chunk").exists()


def test_fail_closed_default(tmp_path: Path) -> None:
    """The default integrity check rejects every block: blocks without a
    matching CRC are dropped, and ``GET_VERIFIED_BLOCK`` raises.
    """
    copy_fixtures(tmp_path, (30382,))
    (tmp_path / "30382.secondary").unlink()
    db = open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(tmp_path))),
            chunk_info=PREVIEW_CHUNK_INFO,
            codec_config=CardanoImmutableCodec(),
            spawn=None,
        )
    )
    assert db.get_tip() is ORIGIN
    db.close_db()
    copy_fixtures(tmp_path, (30382,))
    db = open_db(
        ImmutableDbArgs(
            has_fs=io_has_fs(MountPoint(str(tmp_path))),
            chunk_info=PREVIEW_CHUNK_INFO,
            codec_config=CardanoImmutableCodec(),
            spawn=None,
        )
    )
    tip = fixture_chunk(30382).tips[-1]
    assert db.get_tip() == tip
    with pytest.raises(CorruptBlockError):
        db.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, RealPoint(tip.slot_no, tip.hash))


def test_spawn_starts_the_expiry_loop_and_close_stops_it(tmp_path: Path) -> None:
    started: list[Callable[[], None]] = []
    db = open_dir(tmp_path, spawn=started.append)
    assert len(started) == 1
    db.close_db()
    started[0]()  # returns at once: the index is closed

    before = {t.ident for t in threading.enumerate()}
    db = open_dir(tmp_path, spawn=spawn_daemon_thread)
    expiry = [
        t
        for t in threading.enumerate()
        if t.name == "immutable-db-cache-expiry" and t.ident not in before
    ]
    assert len(expiry) == 1 and expiry[0].daemon
    db.close_db()
    expiry[0].join(timeout=5)
    assert not expiry[0].is_alive()


def test_byron_blocks_stop_the_open_without_touching_them(tmp_path: Path) -> None:
    """The adapter cannot decode Byron (M7.1.7), so validation raises
    instead of truncating a chunk it cannot read. A Byron block, boundary or
    regular, is a 3-item list (``enforceSize "BoundaryBlock" 3`` and
    ``enforceSize "Block" 3``, cardano-ledger
    eras/byron/ledger/impl/src/Cardano/Chain/Block/Block.hs:483-486 and
    326-329), so these may be real Byron blocks.
    """
    chunk = b"\x82\x00\x83\x80\x80\x80" + b"\x82\x01\x83\x80\x80\x80"
    (tmp_path / "00000.chunk").write_bytes(chunk)
    with pytest.raises(NotImplementedError, match="Byron"):
        open_dir(tmp_path, ALL)
    assert (tmp_path / "00000.chunk").read_bytes() == chunk


def test_a_byron_tag_on_a_non_byron_shape_truncates(tmp_path: Path) -> None:
    """Behind a Byron disk tag, anything but a 3-item list fails the Byron
    decoder's first check (``enforceSize``, as above) with a decoder error,
    so validation treats it as a parse error and truncates there, as
    Haskell's ``decodeDiskHfcBlock`` (Cardano/Node.hs:194-196) does: no
    ``NotImplementedError``.
    """
    (tmp_path / "00000.chunk").write_bytes(b"\x82\x00\x80" + b"\x82\x01\x80")
    open_dir(tmp_path, ALL).close_db()
    assert (tmp_path / "00000.chunk").read_bytes() == b""
