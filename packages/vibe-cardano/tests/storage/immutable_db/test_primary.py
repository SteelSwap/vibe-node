"""Primary index against Haskell-written files, plus the Haskell properties.

Verification (module M7.2.1), on the preview fixtures:

* every ``.primary`` file decodes and re-encodes byte for byte, and
  :func:`write` writes the same bytes;
* rebuilding each file the way ``appendBlockImpl``/``startNewChunk`` do
  (``open MustBeNew``, ``backfill`` + ``appendOffsets`` per block, then
  ``backfillChunk``) from the chunk's secondary entries gives Haskell's bytes;
* ``filledSlots`` are exactly the relative slots of the secondary entries'
  slots, and ``nextFilledSlot``, ``firstFilledSlot``, ``lastFilledSlot``,
  ``readFirstFilledSlot`` and ``readOffsets`` agree with them;
* ``truncateToSlotFS`` on the file equals ``truncateToSlot`` in memory, and
  ``unfinalise`` cuts the finalisation padding back to the last filled slot.

Then the QuickCheck properties of
vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ImmutableDB/Primary.hs
as derandomized Hypothesis tests (extra evidence only; the fixture tests are
the verification). ``prop_reconstructPrimaryIndex`` (Primary.hs:159-195)
tests ``reconstructPrimaryIndex`` from ``Impl/Validation.hs`` and is ported
with it in M7.2.2.
"""

from __future__ import annotations

import mmap
from dataclasses import dataclass

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.storage.fs.api import AllowExisting, MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import chunks, primary
from vibe.cardano.storage.immutable_db.api import InvalidFileError
from vibe.cardano.storage.immutable_db.chunks import (
    ChunkInfo,
    ChunkSize,
    NoMoreRelativeSlots,
    NotSameChunk,
    NotWithinBounds,
    RelativeSlot,
    chunk_slot_for_block_or_ebb,
    first_block_or_ebb,
    max_relative_index,
    mk_relative_slot,
    next_relative_slot,
    single_chunk_info,
)
from vibe.cardano.storage.immutable_db.primary import PrimaryIndex
from vibe.cardano.storage.immutable_db.secondary import ENTRY_SIZE
from vibe.cardano.testing.fakes.fs import SimHasFS

from .haskell_db import (
    CHUNKS,
    FIXTURE_DIR,
    PREVIEW_CHUNK_INFO,
    copy_fixtures,
    entries_of,
    fixture_bytes,
    fixture_path,
)

CI = PREVIEW_CHUNK_INFO


def _load(chunk: int) -> PrimaryIndex:
    return primary.decode(chunk, fixture_bytes(chunk, "primary"))


def _entry_slots(chunk: int) -> list[RelativeSlot]:
    return [
        chunk_slot_for_block_or_ebb(CI, e.block_or_ebb).chunk_relative for e in entries_of(chunk)
    ]


# ---------------------------------------------------------------------------
# Byte-identical codec on Haskell's files
# ---------------------------------------------------------------------------


@pytest.mark.golden
@pytest.mark.parametrize("chunk", CHUNKS)
def test_primary_decode_encode_byte_identical(chunk: int) -> None:
    raw = fixture_bytes(chunk, "primary")
    idx = primary.decode(chunk, raw)
    assert primary.encode(idx) == raw
    # Finalised: 1 version byte + (4320 regular + 1 EBB slot + 1) offsets.
    assert len(raw) == 1 + 4 * (max_relative_index(CI.chunk_size) + 2) == 17289
    assert primary.slots(idx) == 4321
    assert primary.load(io_has_fs(MountPoint(str(FIXTURE_DIR))), chunk) == idx


@pytest.mark.golden
@pytest.mark.parametrize("chunk", CHUNKS)
def test_write_writes_haskell_bytes(chunk: int, tmp_path) -> None:
    fs = io_has_fs(MountPoint(str(tmp_path)))
    (tmp_path / f"{chunk:05d}.primary").write_bytes(b"\xff" * 20000)  # stale, longer
    primary.write(fs, chunk, _load(chunk))
    assert (tmp_path / f"{chunk:05d}.primary").read_bytes() == fixture_bytes(chunk, "primary")


@pytest.mark.golden
@pytest.mark.parametrize("chunk", CHUNKS)
def test_appending_offsets_like_append_block_rebuilds_haskell_file(chunk: int, tmp_path) -> None:
    """``appendBlockImpl`` (Impl.hs:498-623) backfills skipped slots with the
    last offset, appends the new entry's end offset, and ``startNewChunk``
    (Impl.hs:625-672) pads the rest of the chunk with ``backfillChunk``.
    """
    fs = io_has_fs(MountPoint(str(tmp_path)))
    p_hnd = primary.open(fs, chunk, AllowExisting.MUST_BE_NEW)
    try:
        next_expected = first_block_or_ebb(CI, chunk)
        offset = 0
        for rel in _entry_slots(chunk):
            primary.append_offsets(fs, p_hnd, primary.backfill(rel, next_expected, offset))
            offset += ENTRY_SIZE
            primary.append_offsets(fs, p_hnd, [offset])
            next_expected = next_relative_slot(rel)
        primary.append_offsets(fs, p_hnd, primary.backfill_chunk(CI, chunk, next_expected, offset))
    finally:
        fs.h_close(p_hnd)
    assert (tmp_path / f"{chunk:05d}.primary").read_bytes() == fixture_bytes(chunk, "primary")


# ---------------------------------------------------------------------------
# Index semantics on Haskell's files
# ---------------------------------------------------------------------------


@pytest.mark.golden
@pytest.mark.parametrize("chunk", CHUNKS)
def test_filled_slots_are_the_secondary_entries(chunk: int) -> None:
    idx = _load(chunk)
    expected = _entry_slots(chunk)
    filled = primary.filled_slots(CI, idx)
    assert filled == expected
    assert [primary.offset_of_slot(idx, s) for s in filled] == [
        i * ENTRY_SIZE for i in range(len(filled))
    ]
    assert primary.first_filled_slot(CI, idx) == filled[0]
    assert primary.last_filled_slot(CI, idx) == filled[-1]
    assert primary.last_offset(idx) == len(fixture_bytes(chunk, "secondary"))
    # nextFilledSlot from every slot (filled or not) is the next entry's slot.
    filled_set = {s.index for s in filled}
    following = None
    for i in range(primary.slots(idx) - 1, -1, -1):
        rel = mk_relative_slot(CI, chunk, i)
        assert primary.next_filled_slot(CI, idx, rel) == following
        assert primary.is_filled_slot(idx, rel) == (i in filled_set)
        assert primary.contains_slot(idx, rel)
        if i in filled_set:
            following = rel
    # No EBBs on preview: relative slot 0 is empty.
    assert not primary.is_filled_slot(idx, first_block_or_ebb(CI, chunk))


@pytest.mark.golden
@pytest.mark.parametrize("chunk", CHUNKS)
def test_read_offsets_and_first_filled_slot_from_file_buffer_and_mmap(chunk: int) -> None:
    fs = io_has_fs(MountPoint(str(FIXTURE_DIR)))
    idx = _load(chunk)
    all_slots = [mk_relative_slot(CI, chunk, i) for i in range(primary.slots(idx))]
    expected = [
        primary.offset_of_slot(idx, s) if primary.is_filled_slot(idx, s) else None
        for s in all_slots
    ]
    assert primary.read_offsets(fs, chunk, all_slots) == expected
    raw = fixture_bytes(chunk, "primary")
    assert primary.read_offsets_in(raw, chunk, all_slots) == expected
    assert primary.read_offset(fs, chunk, all_slots[-1]) is None
    first = primary.first_filled_slot(CI, idx)
    assert primary.read_first_filled_slot(fs, CI, chunk) == first
    with (
        open(fixture_path(chunk, "primary"), "rb") as f,
        mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm,
    ):
        assert primary.read_offsets_in(mm, chunk, all_slots) == expected
        assert primary.read_first_filled_slot_in(mm, CI, chunk) == first
        assert primary.decode(chunk, mm) == idx


@pytest.mark.golden
@pytest.mark.parametrize("chunk", CHUNKS)
def test_truncate_to_slot_fs_matches_truncate_to_slot(chunk: int, tmp_path) -> None:
    idx = _load(chunk)
    filled = [s.index for s in primary.filled_slots(CI, idx)]
    picks = sorted({0, 1, 2, 4319, 4320, *filled[:3], *filled[-3:], *range(0, 4321, 433)})
    for i in picks:
        work = copy_fixtures(tmp_path / str(i), (chunk,))
        fs = io_has_fs(MountPoint(str(work)))
        rel = mk_relative_slot(CI, chunk, i)
        primary.truncate_to_slot_fs(fs, chunk, rel)
        assert primary.load(fs, chunk) == primary.truncate_to_slot(CI, rel, idx)


@pytest.mark.golden
@pytest.mark.parametrize("chunk", CHUNKS)
def test_unfinalise_drops_the_padding(chunk: int, tmp_path) -> None:
    copy_fixtures(tmp_path, (chunk,))
    fs = io_has_fs(MountPoint(str(tmp_path)))
    idx = _load(chunk)
    last = primary.last_filled_slot(CI, idx)
    assert last is not None
    primary.unfinalise(fs, CI, chunk)
    out = (tmp_path / f"{chunk:05d}.primary").read_bytes()
    assert out == fixture_bytes(chunk, "primary")[: 1 + 4 * (last.index + 2)]
    unfinalised = primary.load(fs, chunk)
    assert primary.get_last_slot(CI, unfinalised) == last
    assert primary.is_filled_slot(unfinalised, last)


def test_decode_rejects_what_haskell_rejects() -> None:
    raw = fixture_bytes(0, "primary")
    for bad in (b"", b"\x02" + raw[1:], raw[:-1], raw[:-3]):
        with pytest.raises(InvalidFileError):
            primary.decode(0, bad)
    assert primary.to_secondary_offsets(primary.decode(0, b"\x01")) == []


def test_read_first_filled_slot_index_file_too_large() -> None:
    ci = single_chunk_info(ChunkSize(False, 2))  # slots 0 and 1
    fs = SimHasFS()
    fs.files[("00000.primary",)] = bytearray(b"\x01" + bytes(4) * 3 + (56).to_bytes(4, "big"))
    with pytest.raises(InvalidFileError, match="Index file too large"):
        primary.read_first_filled_slot(fs, ci, 0)
    fs.files[("00000.primary",)] = bytearray(b"\x01" + bytes(4) * 3)
    assert primary.read_first_filled_slot(fs, ci, 0) is None
    # A partial trailing offset is EOF, not an error.
    fs.files[("00000.primary",)] = bytearray(b"\x01" + bytes(4) + b"\x00\x00")
    assert primary.read_first_filled_slot(fs, ci, 0) is None


class _OneByteReadsFS(SimHasFS):
    """Records the read calls; ``hGetSome`` returns at most one byte (a
    partial read every time) and ``hGetSomeAt`` is not allowed.
    """

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    def h_seek(self, h, mode, offset):
        self.calls.append(f"h_seek {mode.value} {offset}")
        return super().h_seek(h, mode, offset)

    def h_get_some(self, h, n):
        self.calls.append("h_get_some")
        return super().h_get_some(h, min(n, 1))

    def h_get_some_at(self, h, n, offset):
        raise AssertionError("readFirstFilledSlot reads with hSeek and hGetSome")


def test_read_first_filled_slot_seeks_then_reads_sequentially() -> None:
    """Primary.hs:241-242, 280-295: ``hSeek pHnd AbsoluteSeek 5``, then
    ``hGetSome`` per offset, retrying partial reads.
    """
    ci = single_chunk_info(ChunkSize(False, 4))
    fs = _OneByteReadsFS()
    fs.files[("00000.primary",)] = bytearray(
        b"\x01" + b"".join(o.to_bytes(4, "big") for o in (0, 0, 56, 56, 56))
    )
    assert primary.read_first_filled_slot(fs, ci, 0) == mk_relative_slot(ci, 0, 1)
    assert fs.calls == ["h_seek AbsoluteSeek 5"] + ["h_get_some"] * 8
    # A partial trailing offset followed by EOF ends the scan.
    fs.files[("00000.primary",)] = bytearray(b"\x01" + bytes(4) + b"\x00\x00")
    assert primary.read_first_filled_slot(fs, ci, 0) is None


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
    bad_version = tmp_path / "bad.primary"
    bad_version.write_bytes(b"\x02" + bytes(4))
    with pytest.raises(InvalidFileError, match="unknown version number"):
        _in_mmap(bad_version, lambda mm: primary.decode(0, mm))
    trailing = tmp_path / "trailing.primary"
    trailing.write_bytes(b"\x01" + bytes(4) + b"\x00")
    with pytest.raises(InvalidFileError, match="not enough bytes"):
        _in_mmap(trailing, lambda mm: primary.decode(0, mm))
    other_chunk = mk_relative_slot(CI, 1, 1)
    with pytest.raises(NotSameChunk):
        _in_mmap(
            fixture_path(0, "primary"), lambda mm: primary.read_offsets_in(mm, 0, [other_chunk])
        )
    too_large = tmp_path / "too_large.primary"
    too_large.write_bytes(b"\x01" + bytes(4) * (max_relative_index(CI.chunk_size) + 3))
    with pytest.raises(InvalidFileError, match="Index file too large"):
        _in_mmap(too_large, lambda mm: primary.read_first_filled_slot_in(mm, CI, 0))


def test_chunk_assertions_are_off_by_default_like_haskell_release_builds(monkeypatch) -> None:
    """Haskell's ``asserts`` flag defaults to off (ouroboros-consensus.cabal:34-37,
    63-65), so on an oversized index (``load`` accepts any number of offsets)
    the queries return a relative slot past the chunk instead of raising.
    """
    idx = _load(0)
    big = PrimaryIndex(0, idx.offsets + type(idx.offsets)("I", [idx.offsets[-1] + ENTRY_SIZE]))
    past_end = max_relative_index(CI.chunk_size) + 1
    with pytest.raises(NotWithinBounds):
        primary.last_filled_slot(CI, big)
    monkeypatch.setattr(chunks, "ENABLE_ASSERTIONS", False)
    assert primary.last_filled_slot(CI, big).index == past_end
    assert primary.get_last_slot(CI, big).index == past_end
    assert primary.filled_slots(CI, big)[-1].index == past_end
    # truncateToSlot forces its ``slot`` binding only when it truncates
    # (Primary.hs:360-369), so a lone offset never checks the chunk.
    monkeypatch.setattr(chunks, "ENABLE_ASSERTIONS", True)
    lone = PrimaryIndex(0, type(idx.offsets)("I", [0]))
    assert primary.truncate_to_slot(CI, mk_relative_slot(CI, 1, 3), lone) is lone


def test_open_writes_header_unless_allow_existing() -> None:
    fs = SimHasFS()
    for mode in (
        AllowExisting.MUST_BE_NEW,
        AllowExisting.ALLOW_EXISTING,
        AllowExisting.MUST_EXIST,
    ):
        h = primary.open(fs, 3, mode)
        fs.h_close(h)
    # MustBeNew wrote "1, 0"; AllowExisting wrote nothing; MustExist wrote it again
    # (Primary.hs:426-440).
    assert bytes(fs.files[("00003.primary",)]) == (b"\x01" + bytes(4)) * 2
    assert fs.list_directory(mk_fs_path([])) == frozenset({"00003.primary"})


def test_backfill_examples_from_the_haskell_docs() -> None:
    """Primary.hs:596-621: slots 0, 1 written (offsets 0, x, y); writing slot 4
    backfills ``[y, y]``; ``backfillChunk`` pads through the final slot.
    """
    ci = single_chunk_info(ChunkSize(False, 10))
    x, y = 56, 112
    assert primary.backfill(mk_relative_slot(ci, 0, 4), mk_relative_slot(ci, 0, 2), y) == [y, y]
    assert primary.backfill_chunk(ci, 0, mk_relative_slot(ci, 0, 7), x) == [x, x, x]
    assert primary.backfill_chunk(ci, 0, NoMoreRelativeSlots.NO_MORE_RELATIVE_SLOTS, x) == []
    assert primary.mk(0, [0, x, y, y, y]) is not None
    assert primary.mk(0, [1, x]) is None
    assert primary.mk(0, [0, y, x]) is None
    assert primary.mk(0, []) is None


# ---------------------------------------------------------------------------
# Ported QuickCheck properties (Test/Ouroboros/Storage/ImmutableDB/Primary.hs)
# ---------------------------------------------------------------------------

PROPERTY = settings(max_examples=300, deadline=None, derandomize=True, database=None)


@dataclass(frozen=True)
class PrimaryIndexCase:
    """Haskell: ``TestPrimaryIndex`` (Primary.hs:211-222)."""

    chunk_info: ChunkInfo
    chunk: int
    index: PrimaryIndex
    slot: RelativeSlot


@st.composite
def primary_index_cases(draw: st.DrawFn) -> PrimaryIndexCase:
    """Haskell: ``instance Arbitrary TestPrimaryIndex`` (Primary.hs:224-257):
    a ``ChunkSize`` (EBBs or not, 1-100 regular slots; Arbitrary.hs:171-174),
    a chunk 0-10000, 1..maxRelativeIndex offsets after the leading 0, each
    either repeating the previous offset or adding one entry size, and a
    random slot within the chunk's bounds.
    """
    size = ChunkSize(draw(st.booleans()), draw(st.integers(1, 100)))
    ci = single_chunk_info(size)
    chunk = draw(st.integers(0, 10_000))
    lo, hi = sorted((1, max_relative_index(size)))  # QuickCheck's choose swaps bounds
    nb_offsets = draw(st.integers(lo, hi))
    offsets = [0]
    for _ in range(nb_offsets):
        offsets.append(offsets[-1] + (0 if draw(st.booleans()) else ENTRY_SIZE))
    index = primary.mk(chunk, offsets)
    assert index is not None
    slot = mk_relative_slot(ci, chunk, draw(st.integers(0, max_relative_index(size))))
    return PrimaryIndexCase(ci, chunk, index, slot)


@pytest.mark.property
@PROPERTY
@given(primary_index_cases())
def test_prop_filled_slots_is_filled_slot(t: PrimaryIndexCase) -> None:
    """Haskell: ``prop_filledSlots_isFilledSlot`` (Primary.hs:86-98)."""
    filled = primary.filled_slots(t.chunk_info, t.index)
    for i in range(primary.slots(t.index)):
        slot = mk_relative_slot(t.chunk_info, t.chunk, i)
        assert primary.is_filled_slot(t.index, slot) == (slot in filled)


@pytest.mark.property
@PROPERTY
@given(primary_index_cases())
def test_prop_write_load(t: PrimaryIndexCase) -> None:
    """Haskell: ``prop_write_load`` (Primary.hs:100-108)."""
    fs = SimHasFS()
    primary.write(fs, t.chunk, t.index)
    assert primary.load(fs, t.chunk) == t.index


@pytest.mark.property
@PROPERTY
@given(primary_index_cases())
def test_prop_open_append_offsets_load(t: PrimaryIndexCase) -> None:
    """Haskell: ``prop_open_appendOffsets_load`` (Primary.hs:110-121)."""
    fs = SimHasFS()
    p_hnd = primary.open(fs, t.chunk, AllowExisting.MUST_BE_NEW)
    primary.append_offsets(fs, p_hnd, primary.to_secondary_offsets(t.index)[1:])
    fs.h_close(p_hnd)
    assert primary.load(fs, t.chunk) == t.index


@pytest.mark.property
@PROPERTY
@given(primary_index_cases())
def test_prop_truncate_to_slot_fs_truncate_to_slot(t: PrimaryIndexCase) -> None:
    """Haskell: ``prop_truncateToSlotFS_truncateToSlot`` (Primary.hs:123-132)."""
    fs = SimHasFS()
    primary.write(fs, t.chunk, t.index)
    primary.truncate_to_slot_fs(fs, t.chunk, t.slot)
    assert primary.load(fs, t.chunk) == primary.truncate_to_slot(t.chunk_info, t.slot, t.index)


@pytest.mark.property
@PROPERTY
@given(primary_index_cases())
def test_prop_read_first_filled_slot_load_first_filled_slot(t: PrimaryIndexCase) -> None:
    """Haskell: ``prop_readFirstFilledSlot_load_firstFilledSlot`` (Primary.hs:134-143)."""
    fs = SimHasFS()
    primary.write(fs, t.chunk, t.index)
    expected = primary.first_filled_slot(t.chunk_info, t.index)
    assert primary.read_first_filled_slot(fs, t.chunk_info, t.chunk) == expected
    assert primary.read_first_filled_slot_in(primary.encode(t.index), t.chunk_info, t.chunk) == (
        expected
    )


@pytest.mark.property
@PROPERTY
@given(primary_index_cases())
def test_prop_queries_agree_with_a_list_model(t: PrimaryIndexCase) -> None:
    """Extra: ``nextFilledSlot``/``lastFilledSlot``/``readOffsets``/``unfinalise``
    against a plain-list model of Primary.hs:100-130's definition.
    """
    offs = primary.to_secondary_offsets(t.index)
    filled = [i for i in range(len(offs) - 1) if offs[i + 1] != offs[i]]
    assert [s.index for s in primary.filled_slots(t.chunk_info, t.index)] == filled
    last = primary.last_filled_slot(t.chunk_info, t.index)
    assert (last.index if last else None) == (filled[-1] if filled else None)
    if primary.contains_slot(t.index, t.slot):
        after = [i for i in filled if i > t.slot.index]
        nxt = primary.next_filled_slot(t.chunk_info, t.index, t.slot)
        assert (nxt.index if nxt else None) == (after[0] if after else None)
    in_bounds = [mk_relative_slot(t.chunk_info, t.chunk, i) for i in range(primary.slots(t.index))]
    expected = [offs[s.index] if s.index in filled else None for s in in_bounds]
    assert primary.read_offsets_in(primary.encode(t.index), t.chunk, in_bounds) == expected
    fs = SimHasFS()
    primary.write(fs, t.chunk, t.index)
    assert primary.read_offsets(fs, t.chunk, in_bounds) == expected
    primary.unfinalise(fs, t.chunk_info, t.chunk)
    unfinalised = primary.load(fs, t.chunk)
    if last is None:
        assert unfinalised == t.index
    else:
        assert unfinalised == primary.truncate_to_slot(t.chunk_info, last, t.index)
        assert primary.get_last_slot(t.chunk_info, unfinalised) == last
