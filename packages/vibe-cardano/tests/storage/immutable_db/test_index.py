"""The file-backed index over Haskell's files, and the fixture integrity check.

``fileBackedIndex`` (Index.hs:151-175) must give the same answers as the
primary and secondary functions it wraps, and writing a whole chunk's indices
through it (the append path M7.2.3 builds on) must reproduce Haskell's bytes.
"""

from __future__ import annotations

import pytest

from vibe.cardano.storage.fs.api import AllowExisting, AppendMode, MountPoint, h_put_all
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import index as index_mod
from vibe.cardano.storage.immutable_db import primary, secondary
from vibe.cardano.storage.immutable_db.chunks import (
    chunk_slot_for_block_or_ebb,
    first_block_or_ebb,
    mk_relative_slot,
    next_relative_slot,
)
from vibe.cardano.storage.immutable_db.secondary import ENTRY_SIZE
from vibe.cardano.storage.immutable_db.types import WithBlockSize
from vibe.cardano.storage.immutable_db.util import fs_path_secondary_index_file

from .haskell_db import (
    CHUNKS,
    FIXTURE_DIR,
    PREVIEW_CHUNK_INFO,
    entries_of,
    fixture_bytes,
    readme_sha256,
    sha256,
)

pytestmark = pytest.mark.golden
CI = PREVIEW_CHUNK_INFO


def test_fixture_files_match_the_readme_hashes() -> None:
    listed = readme_sha256()
    on_disk = {p.name for p in FIXTURE_DIR.iterdir() if p.suffix != ".md"}
    assert set(listed) == on_disk
    assert len(on_disk) == 3 * len(CHUNKS)
    for name, digest in listed.items():
        assert sha256(FIXTURE_DIR / name) == digest, name


@pytest.mark.parametrize("chunk", CHUNKS)
def test_file_backed_index_reads_haskell_files(chunk: int) -> None:
    fs = io_has_fs(MountPoint(str(FIXTURE_DIR)))
    idx = index_mod.file_backed_index(fs, CI)
    loaded = primary.load(fs, chunk)
    filled = primary.filled_slots(CI, loaded)
    probes = [filled[0], filled[-1], mk_relative_slot(CI, chunk, 0)]
    offsets, current = idx.read_offsets(chunk, probes)
    assert current is None  # no cache
    assert offsets == [0, (len(filled) - 1) * ENTRY_SIZE, None]
    assert index_mod.read_offset(idx, chunk, filled[1]) == (ENTRY_SIZE, None)
    assert idx.read_first_filled_slot(chunk) == filled[0]

    entries = entries_of(chunk)
    got = idx.read_entries(chunk, [(False, 0), (False, ENTRY_SIZE)])
    assert [e for e, _ in got] == entries[:2]
    assert index_mod.read_entry(idx, chunk, False, 0) == got[0]
    chunk_size = len(fixture_bytes(chunk, "chunk"))
    every = idx.read_all_entries(0, chunk, lambda _e: False, chunk_size, False)
    assert [w.without_block_size for w in every] == entries
    idx.close()
    idx.restart(chunk + 1)


@pytest.mark.parametrize("chunk", CHUNKS)
def test_indices_written_through_the_index_are_haskell_bytes(chunk: int, tmp_path) -> None:
    fs = io_has_fs(MountPoint(str(tmp_path)))
    idx = index_mod.file_backed_index(fs, CI)
    p_hnd = idx.open_primary_index(chunk, AllowExisting.MUST_BE_NEW)
    s_hnd = fs.h_open(fs_path_secondary_index_file(chunk), AppendMode(AllowExisting.MUST_BE_NEW))
    try:
        next_expected = first_block_or_ebb(CI, chunk)
        offset = 0
        for entry in entries_of(chunk):
            rel = chunk_slot_for_block_or_ebb(CI, entry.block_or_ebb).chunk_relative
            idx.append_offsets(p_hnd, primary.backfill(rel, next_expected, offset))
            offset += idx.append_entry(chunk, s_hnd, WithBlockSize(0, entry))
            idx.append_offsets(p_hnd, [offset])
            next_expected = next_relative_slot(rel)
        idx.append_offsets(p_hnd, primary.backfill_chunk(CI, chunk, next_expected, offset))
    finally:
        fs.h_close(p_hnd)
        fs.h_close(s_hnd)
    assert (tmp_path / f"{chunk:05d}.primary").read_bytes() == fixture_bytes(chunk, "primary")
    assert (tmp_path / f"{chunk:05d}.secondary").read_bytes() == fixture_bytes(chunk, "secondary")


def test_append_entry_returns_bytes_written(tmp_path) -> None:
    fs = io_has_fs(MountPoint(str(tmp_path)))
    entry = entries_of(0)[0]
    h = fs.h_open(fs_path_secondary_index_file(0), AppendMode(AllowExisting.MUST_BE_NEW))
    try:
        assert secondary.append_entry(fs, h, entry) == ENTRY_SIZE
        assert h_put_all(fs, h, b"") == 0
    finally:
        fs.h_close(h)
