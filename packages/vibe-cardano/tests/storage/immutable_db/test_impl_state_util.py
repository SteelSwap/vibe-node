"""File naming, the open-state record and the parts of the implementation
still to come.

``mk_open_state`` is checked on a copy of Haskell's files (the write offsets
are the file sizes, as ``mkOpenState`` takes them); the operations other
modules implement must say which.
"""

from __future__ import annotations

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.storage.fs.api import AllowExisting, FsError, FsErrorType, MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db import impl, state, util
from vibe.cardano.storage.immutable_db.api import ChecksumMismatchError, Tip
from vibe.cardano.storage.immutable_db.index import CacheConfig, file_backed_index
from vibe.cardano.storage.immutable_db.types import (
    EBB,
    Block,
    ValidationPolicy,
    WithBlockSize,
    is_block_or_ebb,
)
from vibe.cardano.testing.fakes.fs import SimHasFS

from .haskell_db import FIXTURE_DIR, PREVIEW_CHUNK_INFO, copy_fixtures, fixture_bytes


def test_file_names_match_haskell() -> None:
    assert util.fs_path_chunk_file(0) == mk_fs_path(["00000.chunk"])
    assert util.fs_path_primary_index_file(30382) == mk_fs_path(["30382.primary"])
    assert util.fs_path_secondary_index_file(123456) == mk_fs_path(["123456.secondary"])
    assert util.parse_db_file("00001.chunk") == ("chunk", 1)
    assert util.parse_db_file("00012.primary") == ("primary", 12)
    for bad in ("lock", "a.chunk", "1.2.chunk", "x"):
        assert util.parse_db_file(bad) is None
    names = {p.name for p in FIXTURE_DIR.iterdir()} | {"README", "clean"}
    chunks, primaries, secondaries = util.db_files_on_disk(names)
    assert chunks == primaries == secondaries == {0, 1, 30380, 30381, 30382}


def test_remove_files_starting_from() -> None:
    fs = SimHasFS()
    for n in (0, 1, 2):
        for path in (
            util.fs_path_chunk_file(n),
            util.fs_path_primary_index_file(n),
            util.fs_path_secondary_index_file(n),
        ):
            fs.files[path.fs_path_to_list] = bytearray()
    fs.files[("lock",)] = bytearray()
    util.remove_files_starting_from(fs, 1)
    assert fs.list_directory(mk_fs_path([])) == frozenset(
        {"00000.chunk", "00000.primary", "00000.secondary", "lock"}
    )


def test_check_checksum() -> None:
    pt = RealPoint(1, b"\x00" * 32)
    util.check_checksum(util.fs_path_chunk_file(0), pt, 5, 5)
    with pytest.raises(ChecksumMismatchError):
        util.check_checksum(util.fs_path_chunk_file(0), pt, 5, 6)


def test_types() -> None:
    assert is_block_or_ebb(EBB(3)) and not is_block_or_ebb(Block(3))
    assert WithBlockSize(10, "x").without_block_size == "x"
    assert ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK.value == "ValidateMostRecentChunk"


def test_mk_open_state_on_haskell_files(tmp_path) -> None:
    copy_fixtures(tmp_path, (30382,))
    fs = io_has_fs(MountPoint(str(tmp_path)))
    idx = file_backed_index(fs, PREVIEW_CHUNK_INFO)
    tip = Tip(slot_no=131254565, is_ebb=False, block_no=1, hash=b"\x00" * 32)
    ost = state.mk_open_state(fs, idx, 30382, tip, AllowExisting.ALLOW_EXISTING)
    try:
        assert ost.current_chunk == 30382
        assert ost.current_chunk_offset == len(fixture_bytes(30382, "chunk"))
        assert ost.current_secondary_offset == len(fixture_bytes(30382, "secondary"))
        assert ost.current_tip == tip and ost.current_index is idx
        for h in (
            ost.current_chunk_handle,
            ost.current_primary_handle,
            ost.current_secondary_handle,
        ):
            assert fs.h_is_open(h)
    finally:
        state.clean_up(fs, ost)
    for h in (ost.current_chunk_handle, ost.current_primary_handle, ost.current_secondary_handle):
        assert not fs.h_is_open(h)
    # Opening with AllowExisting writes nothing.
    assert (tmp_path / "30382.primary").read_bytes() == fixture_bytes(30382, "primary")


def test_mk_open_state_closes_handles_on_failure() -> None:
    def fail_secondary(op: str, path) -> FsErrorType | None:
        if op == "h_open" and path.fs_path_to_list[-1].endswith(".secondary"):
            return FsErrorType.FS_DEVICE_FULL
        return None

    fs = SimHasFS(errors=fail_secondary)
    idx = file_backed_index(fs, PREVIEW_CHUNK_INFO)
    with pytest.raises(FsError):
        state.mk_open_state(fs, idx, 0, ORIGIN, AllowExisting.MUST_BE_NEW)
    assert not any(f.is_open for f in fs._handles.values())
    assert bytes(fs.files[("00000.primary",)]) == b"\x01" + bytes(4)


def test_unimplemented_operations_name_their_module(tmp_path) -> None:
    fs = io_has_fs(MountPoint(str(tmp_path)))
    idx = file_backed_index(fs, PREVIEW_CHUNK_INFO)
    ost = state.mk_open_state(fs, idx, 0, ORIGIN, AllowExisting.MUST_BE_NEW)
    env = state.ImmutableDBEnv(
        has_fs=fs,
        internal_state=state.DbOpen(ost),
        check_integrity=lambda _b: True,
        chunk_info=PREVIEW_CHUNK_INFO,
        tracer=None,
        cache_config=impl.DEFAULT_CACHE_CONFIG,
        codec_config=None,
    )
    db = impl.ImmutableDBImpl(env)
    with pytest.raises(NotImplementedError, match="M7.2.4"):
        db.stream(None, None, None)  # type: ignore[arg-type]
    db.close_db()
    args = impl.ImmutableDbArgs(
        has_fs=SimHasFS(),
        chunk_info=PREVIEW_CHUNK_INFO,
        check_integrity=lambda _b: False,
        codec_config=None,
    )
    assert args.cache_config == CacheConfig(16, 300)
    assert args.validation_policy is ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
    assert args.tracer is None
    with pytest.raises(NotImplementedError, match="M7.2.2"):
        impl.open_db(args)
