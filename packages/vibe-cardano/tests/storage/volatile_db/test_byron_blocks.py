"""Byron blocks through the VolatileDB parser (m7.2.13b), against Haskell.

The VolatileDB stores a block as ``encodeDisk ccfg blk``, which for Byron
re-emits the block's own bytes (``encodeDiskHfcBlock``,
Cardano/Node.hs:159-180), the same bytes the ImmutableDB stores. So a
``blocks-0.dat`` made of the Haskell-written preprod Byron chunks
(:mod:`..immutable_db.byron_corpus`) is a file Haskell's ``putBlock`` would
write. Its expected values are Haskell's:

* each block's hash, header offset and header size: Haskell's secondary
  index entry; block number and slot: db-analyser's ``--show-slot-block-no``
  rows (11.2.4);
* the nested context: ``unnest (getHeader blk)``, a Byron header's
  ``byronHeaderBlockSizeHint`` (the block annotation's length plus 9,
  Byron/Ledger/Block.hs:154-174), not the block's stored size;
* where parsing stops: ``parseBlockFile`` (VolatileDB/Impl/Parser.hs:52-107)
  and the ImmutableDB's ``parseChunkFile`` (ImmutableDB/Impl/Parser.hs:95-175)
  run the same ``decodeDisk ccfg`` over the same
  ``withStreamIncrementalOffsets``, so a block db-analyser 11.2.4 reports as
  ``ChunkErrRead`` on a corrupted chunk is the block the VolatileDB truncates
  a file of the same bytes at, and a block it decoded (no read error) is
  kept.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import pytest

from vibe.cardano.network.block import GENESIS_HASH, BlockHash
from vibe.cardano.storage.cardano_disk import CardanoNestedCtxt
from vibe.cardano.storage.fs.api import FsPath, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db
from vibe.cardano.storage.volatile_db.parser import parse_block_file
from vibe.cardano.storage.volatile_db.types import (
    BlockReadErr,
    BlockValidationPolicy,
    ReadFailed,
)

from ..immutable_db.byron_corpus import (
    CHUNKS,
    EPOCH_SLOTS,
    ROWS,
    VECTORS,
    entries,
    fixture_files,
    mutations,
    name,
    spans,
)
from ..immutable_db.db_analyser import parse_show_slot_block_no

pytestmark = pytest.mark.conformance

CODEC = CardanoVolatileCodec(EPOCH_SLOTS)
FILE = "blocks-0.dat"


def _chunk(chunk: int) -> bytes:
    return fixture_files()[name(chunk, "chunk")]


def _parse(d: Path, data: bytes) -> tuple[list, tuple | None]:
    (d / FILE).write_bytes(data)
    return parse_block_file(
        CODEC,
        io_has_fs(MountPoint(str(d))),
        lambda _b: True,
        BlockValidationPolicy.NO_VALIDATION,
        FsPath((FILE,)),
    )


def test_every_byron_block_parses_to_haskells_fields(tmp_path: Path) -> None:
    """All 46 Byron blocks in one file: each block's extent, hash, slot,
    block number, previous hash, EBB flag, header offset and size, and
    nested context are Haskell's.
    """
    data = b"".join(_chunk(c) for c in CHUNKS)
    parsed, err = _parse(tmp_path, data)
    assert err is None
    rows = parse_show_slot_block_no(ROWS.read_text())
    want = [
        (base + s, e - s, entry)
        for base, c in zip(
            [sum(len(_chunk(x)) for x in CHUNKS[:i]) for i in range(len(CHUNKS))],
            CHUNKS,
            strict=True,
        )
        for (s, e), entry in zip(spans(c), entries(c), strict=True)
    ]
    assert len(parsed) == len(want) == len(rows) == 46
    prev = GENESIS_HASH
    for i, (p, (offset, size, entry), (block_no, slot, h)) in enumerate(
        zip(parsed, want, rows, strict=True)
    ):
        bi = p.block_info
        assert (p.block_offset, p.block_size) == (offset, size), i
        assert bi.hash == entry.header_hash == bytes.fromhex(h), i
        assert (bi.slot_no, bi.block_no) == (slot, block_no), i
        assert (bi.header_offset, bi.header_size) == (entry.header_offset, entry.header_size), i
        assert bi.prev_hash == prev, i
        assert bi.is_ebb == (i == 0), i
        disk_tag = data[offset + 1]
        assert disk_tag == (0 if i == 0 else 1)
        # byronHeaderBlockSizeHint: annotation (the block without the
        # 2-byte HFC envelope) plus 7 + 2 (Byron/Ledger/Block.hs:160-174).
        assert p.nested_ctxt == CardanoNestedCtxt(disk_tag, size - 2 + 9), i
        prev = BlockHash(bi.hash)


def test_open_reads_byron_headers_and_blocks(tmp_path: Path) -> None:
    """``open_db`` indexes the Byron file; ``GET_HEADER`` decodes the sliced
    header with the stored context and ``GET_BLOCK`` the whole block, both
    to Haskell's hash and slot.
    """
    data = b"".join(_chunk(c) for c in CHUNKS)
    (tmp_path / FILE).write_bytes(data)
    db = open_db(
        VolatileDbArgs(
            check_integrity=lambda _b: True,
            codec=CODEC,
            has_fs=io_has_fs(MountPoint(str(tmp_path))),
        )
    )
    try:
        for block_no, slot, h in parse_show_slot_block_no(ROWS.read_text()):
            key = bytes.fromhex(h)
            hdr = db.get_block_component(BlockComponent.GET_HEADER, key)
            blk = db.get_block_component(BlockComponent.GET_BLOCK, key)
            for x in (hdr.get_header_fields(), blk.get_header_fields()):
                assert (x.block_no, x.slot, x.hash) == (block_no, slot, key)
            assert db.get_block_component(
                BlockComponent.GET_NESTED_CTXT, key
            ) == CardanoNestedCtxt(blk.header.disk_tag, blk.byron_size_hint)
    finally:
        db.close_db()


def _haskell_read_error_block(case: dict, chunk: int, data: bytes) -> int | None:
    """The offset of the block db-analyser reported as ``ChunkErrRead`` in
    ``chunk`` (found from the digest of the truncated chunk file it left),
    ``None`` if it reported no read error.
    """
    invalid = [e for e in case["events"] if "(InvalidChunkFile " in e]
    if not invalid or "ChunkErrRead" not in invalid[0]:
        return None
    assert f"(InvalidChunkFile {chunk} " in invalid[0]
    if name(chunk, "chunk") in case["removed"]:
        # Truncated to nothing, so no block of the chunk is valid and the
        # tip is in an earlier chunk: validation removed the chunk.
        return 0
    left = case["changed"][name(chunk, "chunk")]
    hits = [s for s, _ in spans(chunk) if hashlib.sha256(data[:s]).hexdigest() == left]
    assert len(hits) == 1
    return hits[0]


def test_corrupted_files_truncate_where_haskell_fails_to_decode(tmp_path: Path) -> None:
    """For every mutation of the corpus, a file holding the mutated chunk's
    bytes stops at the block db-analyser could not decode, and keeps every
    block when db-analyser decoded them all.
    """
    with gzip.open(VECTORS, "rt") as f:
        vectors = {r["case"]: r for r in map(json.loads, f)}
    base = fixture_files()
    stopped = kept = 0
    for m in mutations():
        data = m.apply(base)[name(m.chunk, "chunk")]
        expected = _haskell_read_error_block(vectors[m.id], m.chunk, data)
        d = tmp_path / m.id
        d.mkdir()
        parsed, err = _parse(d, data)
        if expected is None:
            assert err is None, m.id
            assert [p.block_offset for p in parsed] == [s for s, _ in spans(m.chunk)], m.id
            kept += 1
        else:
            assert err is not None, m.id
            assert isinstance(err[0], BlockReadErr) and isinstance(err[0].error, ReadFailed), m.id
            assert err[1] == expected, m.id
            assert [p.block_offset for p in parsed] == [
                s for s, _ in spans(m.chunk) if s < expected
            ], m.id
            stopped += 1
    # 701 read errors (bumps and cuts), the rest decoded (CRC or hash
    # failures only, which the VolatileDB does not check without ValidateAll).
    assert (stopped, kept) == (701, 2897)
