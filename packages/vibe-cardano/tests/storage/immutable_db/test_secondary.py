"""Secondary index against Haskell-written files and Haskell's golden blocks.

Verification (module M7.2.1):

* every ``.secondary`` fixture decodes and re-encodes byte for byte, also
  when written through :func:`write_all_entries` and :func:`append_entry`;
* every entry's CRC is ``zlib.crc32`` of its block's bytes;
* every entry's header hash is Blake2b-256 of the header slice
  ``chunk[block_offset + header_offset :][:header_size]``, and the slice is
  the header Haskell hashed: its slot is the entry's slot and its prev-hash is
  the previous entry's hash, across consecutive chunk files too;
* Haskell's golden disk blocks put the header at offset 3 in every era
  (2-byte ``[tag,`` envelope + the block's list head), and Byron hashes
  ``[tag, header]``.
* in preprod chunk ``00000`` the genesis EBB's entry decodes as an
  ``EpochNo`` and maps to relative slot 0 (STOR-IV-16).
"""

from __future__ import annotations

import dataclasses
import hashlib
import mmap
import zlib

import pytest

from vibe.cardano.storage.fs.api import FsError, FsErrorType, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import primary, secondary
from vibe.cardano.storage.immutable_db.api import InvalidFileError
from vibe.cardano.storage.immutable_db.chunks import (
    cardano_chunk_info,
    chunk_index_of_slot,
    chunk_slot_for_block_or_ebb,
    chunk_slot_for_boundary_block,
    chunk_slot_for_regular_block,
    relative_slot_is_ebb,
    simple_chunk_info,
)
from vibe.cardano.storage.immutable_db.secondary import ENTRY_SIZE, Entry, LastEntry
from vibe.cardano.storage.immutable_db.types import EBB, Block

from .haskell_db import (
    CHUNKS,
    CONSECUTIVE_RUNS,
    FIXTURE_DIR,
    GOLDEN_DISK,
    PREVIEW_CHUNK_INFO,
    cbor_head,
    cbor_skip,
    copy_fixtures,
    entries_of,
    fixture_bytes,
    fixture_path,
    shelley_header_fields,
)

pytestmark = pytest.mark.golden

NEVER = lambda _e: False  # noqa: E731


def _all_entries(chunk: int) -> list[secondary.WithBlockSize[Entry]]:
    buf = fixture_bytes(chunk, "secondary")
    size = len(fixture_bytes(chunk, "chunk"))
    return secondary.read_all_entries_in(buf, 0, chunk, NEVER, size, False)


# ---------------------------------------------------------------------------
# Byte-identical codec
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chunk", CHUNKS)
def test_secondary_decode_encode_byte_identical(chunk: int) -> None:
    raw = fixture_bytes(chunk, "secondary")
    entries = [w.without_block_size for w in _all_entries(chunk)]
    assert len(entries) * ENTRY_SIZE == len(raw)
    assert entries == entries_of(chunk)  # field by field, independent decoder
    assert b"".join(secondary.put_entry(e) for e in entries) == raw


@pytest.mark.parametrize("size", [0, 31, 33, 64])
def test_put_entry_rejects_a_hash_of_the_wrong_size(size: int) -> None:
    """``struct``'s ``32s`` would pad or cut the hash; Haskell's ``HeaderHash``
    has a fixed size (``hashSize``, Block/Abstract.hs:294-295).
    """
    entry = entries_of(0)[0]
    with pytest.raises(ValueError, match="header hash"):
        secondary.put_entry(dataclasses.replace(entry, header_hash=bytes(size)))
    assert len(secondary.put_entry(entry)) == ENTRY_SIZE


@pytest.mark.parametrize("chunk", CHUNKS)
def test_write_all_entries_and_append_entry_write_haskell_bytes(chunk: int, tmp_path) -> None:
    fs = io_has_fs(MountPoint(str(tmp_path)))
    entries = entries_of(chunk)
    secondary.write_all_entries(fs, chunk, entries)
    out = tmp_path / f"{chunk:05d}.secondary"
    assert out.read_bytes() == fixture_bytes(chunk, "secondary")

    # writeAllEntries truncates first: a longer stale file is replaced.
    out.write_bytes(b"\xff" * (len(entries) + 3) * ENTRY_SIZE)
    secondary.write_all_entries(fs, chunk, entries)
    assert out.read_bytes() == fixture_bytes(chunk, "secondary")


# ---------------------------------------------------------------------------
# CRC and header hash against the chunk bytes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chunk", CHUNKS)
def test_every_entry_crc_is_zlib_crc32_of_the_block(chunk: int) -> None:
    blocks = fixture_bytes(chunk, "chunk")
    entries = _all_entries(chunk)
    assert entries, "fixture chunk is empty"
    for w in entries:
        e = w.without_block_size
        block = blocks[e.block_offset : e.block_offset + w.block_size]
        assert zlib.crc32(block) == e.checksum
    # Block sizes tile the chunk file exactly.
    assert entries[0].without_block_size.block_offset == 0
    assert sum(w.block_size for w in entries) == len(blocks)


@pytest.mark.parametrize("chunk", CHUNKS)
def test_every_header_hash_is_blake2b_of_the_header_slice(chunk: int) -> None:
    blocks = fixture_bytes(chunk, "chunk")
    for w in _all_entries(chunk):
        e = w.without_block_size
        start = e.block_offset + e.header_offset
        header = blocks[start : start + e.header_size]
        assert hashlib.blake2b(header, digest_size=32).digest() == e.header_hash
        # The slice is exactly one CBOR item, right after the 3-byte prefix
        # "[tag, [" of a Shelley-era disk block.
        assert e.header_offset == 3
        assert blocks[e.block_offset] == 0x82
        assert cbor_skip(blocks, start) == start + e.header_size
        # ... and the block is one CBOR item of exactly the block size.
        assert cbor_skip(blocks, e.block_offset) == e.block_offset + w.block_size


@pytest.mark.parametrize("run", CONSECUTIVE_RUNS)
def test_header_slices_chain_slots_and_prev_hashes(run: tuple[int, ...]) -> None:
    prev_hash: bytes | None = None
    prev_block_no: int | None = None
    for chunk in run:
        blocks = fixture_bytes(chunk, "chunk")
        for w in _all_entries(chunk):
            e = w.without_block_size
            start = e.block_offset + e.header_offset
            fields = shelley_header_fields(blocks[start : start + e.header_size])
            assert isinstance(e.block_or_ebb, Block)
            assert fields.slot == e.block_or_ebb.slot
            assert chunk_index_of_slot(PREVIEW_CHUNK_INFO, fields.slot) == chunk
            if prev_hash is not None:
                assert fields.prev_hash == prev_hash
                assert fields.block_no == prev_block_no + 1
            prev_hash, prev_block_no = e.header_hash, fields.block_no


def test_fixture_entry_and_chunk_counts() -> None:
    """The numbers the verification above covered (pinned for the report)."""
    counts = {chunk: len(_all_entries(chunk)) for chunk in CHUNKS}
    assert counts == {0: 216, 1: 216, 30380: 140, 30381: 155, 30382: 165}
    assert sum(counts.values()) == 892


# ---------------------------------------------------------------------------
# Haskell golden disk blocks: the header slicing convention
# ---------------------------------------------------------------------------

SHELLEY_ERAS = {"Shelley": 2, "Allegra": 3, "Mary": 4, "Alonzo": 5, "Babbage": 6, "Conway": 7}


@pytest.mark.parametrize(("era", "tag"), SHELLEY_ERAS.items())
def test_golden_shelley_era_block_header_starts_at_offset_3(era: str, tag: int) -> None:
    """``getHfcBinaryBlockInfo`` = ``shiftHeaderOffset 2`` of the era's
    ``shelleyBinaryBlockInfo`` (offset 1): the header is the block's first
    item, after ``[tag,`` and the block's own list head.
    """
    block = (GOLDEN_DISK / f"Block_{era}").read_bytes()
    assert block[:2] == bytes((0x82, tag))
    major, _, header_start = cbor_head(block, 2)
    assert major == 4 and header_start == 3
    header_end = cbor_skip(block, header_start)
    assert cbor_head(block, header_start)[:2] == (4, 2)  # [header_body, signature]
    assert cbor_skip(block, 0) == len(block)
    assert 0 < header_end - header_start < 1 << 16  # fits HeaderSize (Word16)


def test_golden_byron_header_hash_covers_the_tag_envelope() -> None:
    """``byronBinaryBlockInfo`` slices the header *annotation* at offset 3; the
    Byron header hash is over ``[tag, header]`` (``abobHdrHash``), so the
    2-byte envelope must be put back before hashing.
    """
    regular = (GOLDEN_DISK / "Block_Byron_regular").read_bytes()
    ebb = (GOLDEN_DISK / "Block_Byron_EBB").read_bytes()
    golden_hash = (GOLDEN_DISK / "HeaderHash_Byron").read_bytes()
    assert golden_hash[:2] == b"\x58\x20"  # CBOR bytes(32)

    def header(block: bytes) -> bytes:
        assert cbor_head(block, 2)[0] == 4
        return block[3 : cbor_skip(block, 3)]

    def byron_hash(block: bytes) -> bytes:
        return hashlib.blake2b(block[:2] + header(block), digest_size=32).digest()

    assert regular[:2] == b"\x82\x01" and ebb[:2] == b"\x82\x00"
    assert byron_hash(regular) == golden_hash[2:]
    # The plain slice is not what Byron hashes.
    assert hashlib.blake2b(header(regular), digest_size=32).digest() != golden_hash[2:]
    # The regular block's prev hash (header field 1, after protocol magic) is
    # the EBB's hash, computed the same way.
    hdr = header(regular)
    _, _, i = cbor_head(hdr, 0)  # header list
    i = cbor_skip(hdr, i)  # protocol magic
    major, n, j = cbor_head(hdr, i)
    assert (major, n) == (2, 32)
    assert hdr[j : j + 32] == byron_hash(ebb)


# ---------------------------------------------------------------------------
# EBB entries (synthetic ones over Haskell's geometry, then preprod's genesis EBB)
# ---------------------------------------------------------------------------


def test_ebb_entry_round_trips_as_epoch_and_maps_to_relative_slot_0() -> None:
    ci = simple_chunk_info(21600)
    ebb = Entry(0, 3, 80, 0xDEADBEEF, b"\x11" * 32, EBB(7))
    regular = Entry(87, 3, 600, 0x01020304, b"\x22" * 32, Block(7 * 21600))
    raw = secondary.put_entry(ebb) + secondary.put_entry(regular)
    assert raw[48:56] == (7).to_bytes(8, "big")  # the epoch, not a slot

    got = secondary.read_all_entries_in(raw, 0, 7, NEVER, 1000, True)
    assert [w.without_block_size for w in got] == [ebb, regular]
    assert [w.block_size for w in got] == [87, 1000 - 87]
    # Read as a non-EBB, the same bytes are a slot.
    assert secondary.get_entry(raw, 0, False).block_or_ebb == Block(7)

    ebb_slot = chunk_slot_for_block_or_ebb(ci, EBB(7))
    reg_slot = chunk_slot_for_block_or_ebb(ci, Block(7 * 21600))
    assert ebb_slot.chunk_index == reg_slot.chunk_index == 7
    assert ebb_slot.chunk_relative.index == 0 and relative_slot_is_ebb(ebb_slot.chunk_relative)
    assert reg_slot.chunk_relative.index == 1
    assert ebb_slot < reg_slot
    assert chunk_slot_for_regular_block(ci, 7 * 21600) == reg_slot


def test_preprod_chunk_0_ebb_entry_is_an_epoch_at_relative_slot_0() -> None:
    """Preprod chunk ``00000`` as cardano-node 11.2.4 wrote it starts with the
    genesis EBB: read as Validation.hs:395 reads it (``readAllEntries ... IsEBB``),
    its entry's ``blockOrEBB`` is ``EBB (EpochNo 0)`` and every later entry is
    a slot; ``chunkSlotForBoundaryBlock`` (Layout.hs:206-214) maps it to
    relative slot 0 of chunk 0, which Haskell's primary index fills with that
    entry (offsets 0 and 56).
    """
    imm = FIXTURE_DIR.parents[1] / "preprod/immutable"
    raw = (imm / "00000.secondary").read_bytes()
    size = len((imm / "00000.chunk").read_bytes())
    got = [
        w.without_block_size for w in secondary.read_all_entries_in(raw, 0, 0, NEVER, size, True)
    ]
    assert got[0].block_or_ebb == EBB(0)
    assert got[1:] and all(isinstance(e.block_or_ebb, Block) for e in got[1:])
    assert b"".join(secondary.put_entry(e) for e in got) == raw

    ci = cardano_chunk_info(2160)  # preprod's Byron k
    cs = chunk_slot_for_boundary_block(ci, 0)
    assert chunk_slot_for_block_or_ebb(ci, got[0].block_or_ebb) == cs
    assert cs.chunk_index == 0 and cs.chunk_relative.index == 0
    assert relative_slot_is_ebb(cs.chunk_relative)
    index = primary.decode(0, (imm / "00000.primary").read_bytes())
    assert primary.offset_of_slot(index, cs.chunk_relative) == 0
    assert primary.size_of_slot(index, cs.chunk_relative) == ENTRY_SIZE


# ---------------------------------------------------------------------------
# readEntries / readAllEntries semantics
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("chunk", CHUNKS)
def test_read_entries_file_buffer_and_mmap_agree(chunk: int) -> None:
    fs = io_has_fs(MountPoint(str(FIXTURE_DIR)))
    entries = entries_of(chunk)
    to_read = [(False, i * ENTRY_SIZE) for i in range(len(entries))]
    from_file = secondary.read_entries(fs, chunk, to_read)
    raw = fixture_bytes(chunk, "secondary")
    assert secondary.read_entries_in(raw, chunk, to_read) == from_file
    with (
        open(fixture_path(chunk, "secondary"), "rb") as f,
        mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm,
    ):
        assert secondary.read_entries_in(mm, chunk, to_read) == from_file

    assert [e for e, _ in from_file] == entries
    sizes = [size for _, size in from_file]
    assert sizes[-1] is LastEntry.LAST_ENTRY
    assert sizes[:-1] == [b.block_offset - a.block_offset for a, b in zip(entries, entries[1:])]
    assert secondary.read_entry(fs, chunk, False, 0) == from_file[0]


def test_read_entries_past_the_end_raises_eof() -> None:
    fs = io_has_fs(MountPoint(str(FIXTURE_DIR)))
    size = len(fixture_bytes(0, "secondary"))
    with pytest.raises(FsError) as err:
        secondary.read_entries(fs, 0, [(False, size)])
    assert err.value.fs_error_type is FsErrorType.FS_REACHED_EOF
    with pytest.raises(FsError) as err:
        secondary.read_entries_in(fixture_bytes(0, "secondary"), 0, [(False, size)])
    assert err.value.fs_error_type is FsErrorType.FS_REACHED_EOF


def _in_mmap(path, read) -> None:
    """Run ``read`` on an ``mmap`` of ``path`` inside ``with``, so a view left
    exported by an error would turn the error into ``BufferError`` on exit.
    """
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
        read(mm)


def test_buffer_readers_release_an_mmap_on_errors(tmp_path) -> None:
    """The ``*_in`` readers raise Haskell's error, not ``BufferError``, when
    the buffer is an ``mmap`` that is closed while the error propagates.
    """
    path = fixture_path(0, "secondary")
    size = len(fixture_bytes(0, "secondary"))
    with pytest.raises(FsError) as err:
        _in_mmap(path, lambda mm: secondary.read_entries_in(mm, 0, [(False, size)]))
    assert err.value.fs_error_type is FsErrorType.FS_REACHED_EOF
    truncated = tmp_path / "00000.secondary"
    truncated.write_bytes(fixture_bytes(0, "secondary")[: ENTRY_SIZE + 4])
    with pytest.raises(InvalidFileError, match="not enough bytes"):
        _in_mmap(
            truncated,
            lambda mm: secondary.read_all_entries_in(mm, 0, 0, NEVER, 10**6, False),
        )
    with pytest.raises(InvalidFileError, match="not enough bytes"):
        _in_mmap(
            truncated,
            lambda mm: secondary.read_all_entries_in(mm, 0, 0, lambda _e: True, 10**6, False),
        )


@pytest.mark.parametrize("chunk", CHUNKS)
def test_read_all_entries_stop_condition_and_start_offset(chunk: int) -> None:
    fs = io_has_fs(MountPoint(str(FIXTURE_DIR)))
    entries = entries_of(chunk)
    chunk_size = len(fixture_bytes(chunk, "chunk"))
    full = secondary.read_all_entries(fs, 0, chunk, NEVER, chunk_size, False)
    assert full == _all_entries(chunk)

    mid = len(entries) // 2
    target = entries[mid].header_hash
    stopped = secondary.read_all_entries(
        fs, 0, chunk, lambda e: e.header_hash == target, chunk_size, False
    )
    assert stopped == full[: mid + 1]  # the stop entry's size comes from the next offset

    last = secondary.read_all_entries(
        fs, 0, chunk, lambda e: e.header_hash == entries[-1].header_hash, chunk_size, False
    )
    assert last == full

    tail = secondary.read_all_entries(fs, mid * ENTRY_SIZE, chunk, NEVER, chunk_size, False)
    assert tail == full[mid:]
    assert (
        secondary.read_all_entries(fs, len(entries) * ENTRY_SIZE, chunk, NEVER, chunk_size, False)
        == []
    )


def test_read_all_entries_truncated_entry_is_invalid_file() -> None:
    from vibe.cardano.storage.immutable_db.api import InvalidFileError

    raw = fixture_bytes(0, "secondary")
    with pytest.raises(InvalidFileError):
        secondary.read_all_entries_in(raw[:-1], 0, 0, NEVER, 10**6, False)
    # Stopping on an entry followed by fewer than 8 bytes cannot size it.
    with pytest.raises(InvalidFileError):
        secondary.read_all_entries_in(raw[: ENTRY_SIZE + 4], 0, 0, lambda e: True, 10**6, False)


def test_truncate_to_entry(tmp_path) -> None:
    copy_fixtures(tmp_path, (30381,))
    fs = io_has_fs(MountPoint(str(tmp_path)))
    raw = fixture_bytes(30381, "secondary")
    secondary.truncate_to_entry(fs, 30381, 10 * ENTRY_SIZE)
    assert (tmp_path / "30381.secondary").read_bytes() == raw[: 11 * ENTRY_SIZE]
