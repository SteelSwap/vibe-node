"""Point lookups (``getBlockComponentImpl``, Impl.hs:447-496;
``getBlockAtOrAfterPointImpl``, Impl/Iterator.hs:801-818) on Haskell's
files and on the files our appends wrote.

The expected values come from the fixture bytes through the independent
readers of ``haskell_db`` (``int.from_bytes`` entries, a minimal CBOR reader
for header fields), not from the code under test.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor
from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.storage.fs.api import AllowExisting
from vibe.cardano.storage.immutable_db import api
from vibe.cardano.storage.immutable_db.api import (
    AppendBlockNotNewerThanTipError,
    BlockComponent,
    ChecksumMismatchError,
    ClosedDBError,
    CorruptBlockError,
    EmptySlot,
    MissingBlockError,
    NewerThanTip,
    SeekBlockError,
    Tip,
    WrongHash,
)
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoNestedCtxt
from vibe.cardano.storage.immutable_db.impl import ImmutableDBImpl

from .haskell_db import CHUNKS, copy_fixtures, entries_of, fixture_bytes, shelley_header_fields
from .imm_db import decoded_fixture_blocks, open_db_at
from .test_append_golden import append_run, open_for_run

pytestmark = pytest.mark.golden

ALL = api.tuple_component(
    BlockComponent.GET_HASH,
    BlockComponent.GET_SLOT,
    BlockComponent.GET_IS_EBB,
    BlockComponent.GET_BLOCK_SIZE,
    BlockComponent.GET_HEADER_SIZE,
    BlockComponent.GET_RAW_BLOCK,
    BlockComponent.GET_RAW_HEADER,
    BlockComponent.GET_NESTED_CTXT,
)


def expected_blocks(chunk: int) -> list[dict[str, Any]]:
    """Every block of a fixture chunk, from the raw files."""
    data = fixture_bytes(chunk, "chunk")
    entries = entries_of(chunk)
    out = []
    for i, e in enumerate(entries):
        end = entries[i + 1].block_offset if i + 1 < len(entries) else len(data)
        raw = data[e.block_offset : end]
        header = raw[e.header_offset : e.header_offset + e.header_size]
        fields = shelley_header_fields(header)
        out.append(
            {
                "point": RealPoint(e.block_or_ebb.slot, e.header_hash),  # type: ignore[union-attr]
                "raw": raw,
                "header": header,
                "block_no": fields.block_no,
                "tag": raw[1],
            }
        )
    return out


def last_tip(chunk: int) -> Tip:
    b = expected_blocks(chunk)[-1]
    return Tip(b["point"].slot, False, b["block_no"], b["point"].hash)


def haskell_db(tmp_path: Path, **kwargs: Any) -> ImmutableDBImpl[Any, Any]:
    """A copy of Haskell's files, open at its last chunk (as validation would
    leave it), read through our cached index.
    """
    copy_fixtures(tmp_path)
    return open_db_at(
        tmp_path,
        chunk=CHUNKS[-1],
        tip=last_tip(CHUNKS[-1]),
        existing=AllowExisting.ALLOW_EXISTING,
        **kwargs,
    )


@pytest.fixture(params=["haskell-files", "appended"])
def db(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    if request.param == "haskell-files":
        d = haskell_db(tmp_path)
        yield d, CHUNKS
    else:
        d = open_for_run(tmp_path, (30380, 30381, 30382), None)
        append_run(d, (30380, 30381, 30382))
        yield d, (30380, 30381, 30382)
    d.close_db()


def test_every_block_by_point(db: Any) -> None:
    d, chunks = db
    n = 0
    for chunk in chunks:
        for b in expected_blocks(chunk):
            pt = b["point"]
            h, slot, is_ebb, size, hsize, raw, raw_hdr, ctxt = d.get_block_component(ALL, pt)
            assert (h, slot, is_ebb) == (pt.hash, pt.slot, False)
            assert (size, hsize) == (len(b["raw"]), len(b["header"]))
            assert raw == b["raw"] and raw_hdr == b["header"]
            assert ctxt == CardanoNestedCtxt(b["tag"], len(b["raw"]))
            hdr = d.get_block_component(BlockComponent.GET_HEADER, pt)
            assert hdr.raw == b["header"]
            assert hdr.get_header_fields() == (
                hdr.get_header_fields().__class__(pt.slot, b["block_no"], pt.hash)
            )
            blk = d.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, pt)
            assert blk.raw == b["raw"] and blk.header == hdr
            assert api.has_block(d, pt)
            n += 1
    assert n == sum(len(entries_of(c)) for c in chunks)


def test_missing_blocks(db: Any) -> None:
    d, chunks = db
    tip = d.get_tip()
    blocks = expected_blocks(chunks[-1])
    # An empty slot right after a block (preview has gaps between blocks).
    empty = next(
        RealPoint(a["point"].slot + 1, a["point"].hash)
        for a, b in zip(blocks, blocks[1:], strict=False)
        if b["point"].slot > a["point"].slot + 1
    )
    missing = d.get_block_component(BlockComponent.GET_HASH, empty)
    assert isinstance(missing, EmptySlot) and missing.point == empty
    assert missing.chunk_no == chunks[-1]
    assert missing.offsets is not None  # the current chunk's cached offsets
    past_blocks = expected_blocks(chunks[0])
    past_empty = RealPoint(past_blocks[0]["point"].slot + 1, b"\x00" * 32)
    if past_empty.slot != past_blocks[1]["point"].slot:
        missing = d.get_block_component(BlockComponent.GET_HASH, past_empty)
        assert isinstance(missing, EmptySlot) and missing.offsets is None
    # A filled slot asked with another hash.
    real = blocks[3]["point"]
    wrong = RealPoint(real.slot, b"\xee" * 32)
    assert d.get_block_component(BlockComponent.GET_RAW_BLOCK, wrong) == WrongHash(
        wrong, (real.hash,)
    )
    # After the tip.
    after = RealPoint(tip.slot_no + 1, b"\x00" * 32)
    assert d.get_block_component(BlockComponent.GET_HASH, after) == NewerThanTip(
        after, Point(tip.slot_no, tip.hash)
    )
    for m in (empty, wrong, after):
        assert not api.has_block(d, m)
        with pytest.raises(MissingBlockError):
            api.get_known_block_component(d, BlockComponent.GET_HASH, m)
    assert api.get_known_block_component(d, BlockComponent.GET_HASH, real) == real.hash
    # The DB is still open: missing blocks are results, not failures.
    assert d.get_tip() == tip


def test_block_at_or_after_point(db: Any) -> None:
    d, chunks = db
    blocks = [b for c in chunks for b in expected_blocks(c)]
    tip = d.get_tip()
    for a, b in zip(blocks[:40], blocks[1:41], strict=True):
        pa, pb = a["point"], b["point"]
        assert d.get_block_at_or_after_point(pa) == pa
        assert d.get_block_at_or_after_point(RealPoint(pa.slot, b"\x01" * 32)) == pa
        if pb.slot > pa.slot + 1:
            assert d.get_block_at_or_after_point(RealPoint(pa.slot + 1, pa.hash)) == pb
    assert (
        d.get_block_at_or_after_point(RealPoint(tip.slot_no + 1, tip.hash))
        is SeekBlockError.TARGET_NEWER_THAN_TIP
    )


def test_tip_helpers(db: Any) -> None:
    d, chunks = db
    tip = d.get_tip()
    expect = last_tip(chunks[-1])
    assert tip == expect
    assert api.tip_to_real_point(tip) == RealPoint(tip.slot_no, tip.hash)
    assert api.get_tip_point(d) == Point(tip.slot_no, tip.hash)
    assert api.get_tip_anchor(d) == Anchor(tip.slot_no, tip.hash, tip.block_no)
    assert api.get_tip_slot(d) == tip.slot_no
    block = list(decoded_fixture_blocks(chunks[-1]))[-1]
    assert api.block_to_tip(block) == tip
    assert api.header_to_tip(block.get_header()) == tip
    assert api.tip_to_point(ORIGIN) == ORIGIN
    assert api.tip_to_anchor(ORIGIN) == ANCHOR_GENESIS


def test_empty_db(tmp_path: Path) -> None:
    with api.with_db(lambda: open_db_at(tmp_path)) as d:
        assert d.get_tip() == ORIGIN
        assert api.get_tip_point(d) == ORIGIN
        assert api.get_tip_anchor(d) == ANCHOR_GENESIS
        assert api.get_tip_slot(d) == ORIGIN
        pt = RealPoint(5, b"\x00" * 32)
        assert d.get_block_component(BlockComponent.GET_HASH, pt) == NewerThanTip(pt, ORIGIN)
        assert d.get_block_at_or_after_point(pt) is SeekBlockError.TIP_IS_ORIGIN
    with pytest.raises(ClosedDBError):
        d.get_tip()
    with pytest.raises(ClosedDBError):
        d.get_block_component(BlockComponent.GET_HASH, pt)
    d.close_db()  # idempotent
    # The empty DB's files are what mkOpenState MustBeNew writes.
    assert (tmp_path / "00000.primary").read_bytes() == b"\x01\x00\x00\x00\x00"
    assert (tmp_path / "00000.chunk").read_bytes() == b""
    assert (tmp_path / "00000.secondary").read_bytes() == b""


def test_append_not_newer_than_tip_keeps_the_db_open(tmp_path: Path) -> None:
    d = open_for_run(tmp_path, (0, 1), None)
    blocks = list(decoded_fixture_blocks(0))
    for b in blocks[:5]:
        d.append_block(b)
    tip = d.get_tip()
    for stale in (blocks[4], blocks[2]):
        with pytest.raises(AppendBlockNotNewerThanTipError) as info:
            d.append_block(stale)
        assert info.value.new_block == RealPoint(stale.header.slot, stale.header.hash)
        assert info.value.tip == Point(tip.slot_no, tip.hash)
    assert d.get_tip() == tip
    d.append_block(blocks[5])
    assert d.get_tip().hash == blocks[5].header.hash
    d.close_db()
    with pytest.raises(ClosedDBError):
        d.append_block(blocks[6])


def test_checksum_mismatch_closes_the_db(tmp_path: Path) -> None:
    d = haskell_db(tmp_path)
    b = expected_blocks(30381)[7]
    entry = entries_of(30381)[7]
    chunk_file = tmp_path / "30381.chunk"
    data = bytearray(chunk_file.read_bytes())
    data[entry.block_offset + len(b["raw"]) - 1] ^= 0xFF  # inside the body
    chunk_file.write_bytes(bytes(data))
    # Header reads are not checksummed.
    assert d.get_block_component(BlockComponent.GET_RAW_HEADER, b["point"]) == b["header"]
    with pytest.raises(ChecksumMismatchError) as info:
        d.get_block_component(BlockComponent.GET_RAW_BLOCK, b["point"])
    assert info.value.expected == entry.checksum
    with pytest.raises(ClosedDBError):
        d.get_tip()


def test_integrity_failure_is_corrupt_block(tmp_path: Path) -> None:
    d = haskell_db(tmp_path, check_integrity=lambda _blk: False)
    pt = expected_blocks(1)[0]["point"]
    assert d.get_block_component(BlockComponent.GET_BLOCK, pt).header.hash == pt.hash
    with pytest.raises(CorruptBlockError):
        d.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, pt)
    with pytest.raises(ClosedDBError):
        d.get_tip()


def test_reopened_db_reads_and_appends(tmp_path: Path) -> None:
    """Close after part of a run and reopen at the tip's chunk with
    ``AllowExisting`` (validation's outcome): the current chunk's indices load
    from the files, and the appends that follow still give Haskell's bytes.
    """
    blocks = [b for c in (0, 1) for b in decoded_fixture_blocks(c)]
    d = open_for_run(tmp_path, (0, 1), None)
    for b in blocks[:250]:  # into chunk 1
        d.append_block(b)
    tip = d.get_tip()
    d.close_db()
    d = open_db_at(
        tmp_path,
        chunk=1,
        tip=tip,
        existing=AllowExisting.ALLOW_EXISTING,
    )
    for b in blocks[:250:17]:
        assert (
            d.get_block_component(
                BlockComponent.GET_RAW_BLOCK, RealPoint(b.header.slot, b.header.hash)
            )
            == b.raw
        )
    for b in blocks[250:]:
        d.append_block(b)
    d.close_db()
    for chunk in (0,):
        for ext in ("chunk", "primary", "secondary"):
            assert (tmp_path / f"{chunk:05d}.{ext}").read_bytes() == fixture_bytes(chunk, ext)
    assert (tmp_path / "00001.chunk").read_bytes() == fixture_bytes(1, "chunk")
    assert (tmp_path / "00001.secondary").read_bytes() == fixture_bytes(1, "secondary")


def test_fixture_copy_untouched_by_reads(tmp_path: Path) -> None:
    d = haskell_db(tmp_path)
    for chunk in CHUNKS:
        for b in expected_blocks(chunk)[::25]:
            d.get_block_component(BlockComponent.GET_RAW_BLOCK, b["point"])
    d.close_db()
    for chunk in CHUNKS:
        for ext in ("chunk", "primary", "secondary"):
            assert (tmp_path / f"{chunk:05d}.{ext}").read_bytes() == fixture_bytes(chunk, ext)
    shutil.rmtree(tmp_path)
