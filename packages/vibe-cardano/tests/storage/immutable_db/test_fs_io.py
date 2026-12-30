"""The real-file-system ``HasFS`` (``System.FS.IO.ioHasFS``) and the fs-api
derived helpers the index codecs use.

The method set is checked against the ``HasFS`` contract (itself checked
against the frozen fs-api 0.4.0.0 record in
tests/conformance/storage/test_storage_runtime_contracts.py); behaviour is
checked against what fs-api's POSIX backend does.
"""

from __future__ import annotations

import errno
import inspect
import os

import pytest

from vibe.cardano.storage.fs import api as fs_api
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    FsErrorPath,
    FsErrorType,
    MountPoint,
    ReadMode,
    ReadWriteMode,
    SeekMode,
    WriteMode,
    fs_path_from_list,
    fs_to_file_path,
    h_get_all,
    h_get_all_at,
    h_get_exactly,
    h_get_exactly_at,
    h_put_all,
    mk_fs_path,
    with_file,
)
from vibe.cardano.storage.fs.io import (
    IoHasBlockIO,
    IoHasFS,
    io_has_block_io,
    io_has_fs,
    io_to_fs_error_type,
)
from vibe.cardano.testing.fakes.fs import SimHasFS

P = mk_fs_path(["f"])


def _methods(cls: type) -> list[str]:
    return sorted(n for n, v in vars(cls).items() if not n.startswith("_") and callable(v))


def test_io_has_fs_implements_exactly_the_record() -> None:
    record = sorted(
        n for n, v in vars(fs_api.HasFS).items() if not n.startswith("_") and inspect.isfunction(v)
    )
    assert _methods(IoHasFS) == record
    assert len(record) == 24


def test_io_has_block_io_implements_the_synchronisation_fields() -> None:
    fields = sorted(
        n
        for n, v in vars(fs_api.HasBlockIO).items()
        if not n.startswith("_") and inspect.isfunction(v)
    )
    assert fields == ["h_synchronise", "synchronise_directory"]
    assert _methods(IoHasBlockIO) == fields


def test_io_has_block_io_fsyncs_the_file_and_the_directory(tmp_path, monkeypatch) -> None:
    """``hSynchronise`` fsyncs the handle's file; ``synchroniseDirectory`` the directory."""
    fs = io_has_fs(MountPoint(str(tmp_path)))
    bio = io_has_block_io(fs)
    (tmp_path / "d").mkdir()
    synced: list[tuple[int, int]] = []
    real = os.fsync

    def fsync(fd: int) -> None:
        st = os.fstat(fd)
        synced.append((st.st_dev, st.st_ino))
        real(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    with with_file(fs, P, AppendMode(AllowExisting.MUST_BE_NEW)) as h:
        h_put_all(fs, h, b"x")
        bio.h_synchronise(h)
    bio.synchronise_directory(mk_fs_path(["d"]))
    bio.synchronise_directory(mk_fs_path([]))

    def ino(p) -> tuple[int, int]:
        return (p.stat().st_dev, p.stat().st_ino)

    assert synced == [ino(tmp_path / "f"), ino(tmp_path / "d"), ino(tmp_path)]
    with pytest.raises(FsError) as err:
        bio.synchronise_directory(mk_fs_path(["missing"]))
    assert err.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST
    closed = fs.h_open(P, ReadMode())
    fs.h_close(closed)
    with pytest.raises(FsError) as err:
        bio.h_synchronise(closed)
    assert err.value.fs_error_type is FsErrorType.FS_ILLEGAL_OPERATION


def test_paths() -> None:
    assert mk_fs_path(["a", "b"]) == fs_path_from_list(("a", "b"))
    assert fs_to_file_path(MountPoint("/m"), mk_fs_path(["a", "b"])) == "/m/a/b"
    assert fs_to_file_path(MountPoint("/m"), mk_fs_path([])) == "/m"


@pytest.fixture(params=["io", "sim"])
def fs(request, tmp_path):
    return io_has_fs(MountPoint(str(tmp_path))) if request.param == "io" else SimHasFS()


def test_open_modes_and_errors(fs) -> None:
    with pytest.raises(FsError) as err:
        fs.h_open(P, ReadMode())
    assert err.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST
    with pytest.raises(FsError) as err:
        fs.h_open(P, AppendMode(AllowExisting.MUST_EXIST))
    assert err.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST
    with with_file(fs, P, AppendMode(AllowExisting.MUST_BE_NEW)) as h:
        assert h_put_all(fs, h, b"hello") == 5
    with pytest.raises(FsError) as err:
        fs.h_open(P, AppendMode(AllowExisting.MUST_BE_NEW))
    assert err.value.fs_error_type is FsErrorType.FS_RESOURCE_ALREADY_EXIST
    assert err.value.fs_error_path == FsErrorPath(None, P)
    assert fs.does_file_exist(P) and not fs.does_directory_exist(P)


def test_append_mode_always_writes_at_the_end(fs) -> None:
    with with_file(fs, P, AppendMode(AllowExisting.ALLOW_EXISTING)) as h:
        fs.h_put_some(h, b"abc")
        fs.h_seek(h, SeekMode.ABSOLUTE_SEEK, 0)
        fs.h_put_some(h, b"de")
        assert fs.h_get_size(h) == 5
        fs.h_truncate(h, 2)
        fs.h_put_some(h, b"Z")
    with with_file(fs, P, ReadMode()) as h:
        assert h_get_all(fs, h) == b"abZ"
        assert h_get_all_at(fs, h, 1) == b"bZ"
        assert h_get_exactly_at(fs, h, 2, 1) == b"bZ"
        assert h_get_exactly(fs, h, 0) == b""
        with pytest.raises(FsError) as err:
            h_get_exactly_at(fs, h, 3, 1)
        assert err.value.fs_error_type is FsErrorType.FS_REACHED_EOF
        fs.h_seek(h, SeekMode.ABSOLUTE_SEEK, 0)  # h_get_all read to EOF
        assert h_get_exactly(fs, h, 2) == b"ab"
        with pytest.raises(FsError) as err:
            h_get_exactly(fs, h, 2)
        assert err.value.fs_error_type is FsErrorType.FS_REACHED_EOF


def test_closed_handle_is_illegal_and_close_is_idempotent(fs) -> None:
    h = fs.h_open(P, AppendMode(AllowExisting.ALLOW_EXISTING))
    assert fs.h_is_open(h)
    fs.h_close(h)
    fs.h_close(h)
    assert not fs.h_is_open(h)
    with pytest.raises(FsError) as err:
        fs.h_put_some(h, b"x")
    assert err.value.fs_error_type is FsErrorType.FS_ILLEGAL_OPERATION


def test_io_specific_operations(tmp_path) -> None:
    fs = io_has_fs(MountPoint(str(tmp_path)))
    d = mk_fs_path(["d"])
    fs.create_directory_if_missing(False, d)
    fs.create_directory_if_missing(False, d)
    fs.create_directory_if_missing(True, mk_fs_path(["x", "y"]))
    with pytest.raises(FsError) as err:
        fs.create_directory(d)
    assert err.value.fs_error_type is FsErrorType.FS_RESOURCE_ALREADY_EXIST
    assert fs.does_directory_exist(d) and not fs.does_file_exist(d)
    a, b = mk_fs_path(["d", "a"]), mk_fs_path(["d", "b"])
    with with_file(fs, a, WriteMode(AllowExisting.MUST_BE_NEW)) as h:
        buf = bytearray(b"..0123..")
        assert fs.h_put_buf_some(h, buf, 2, 4) == 4
        assert fs.h_put_buf_some_at(h, b"zz", 0, 1, 0) == 1
    with with_file(fs, a, ReadWriteMode(AllowExisting.MUST_EXIST)) as h:
        out = bytearray(6)
        assert fs.h_get_buf_some(h, out, 1, 4) == 4
        assert bytes(out) == b"\x00z123\x00"
        assert fs.h_get_buf_some_at(h, out, 0, 2, 2) == 2
        assert bytes(out[:2]) == b"23"
        assert fs.h_get_some_at(h, 10, 1) == b"123"
    assert fs.list_directory(d) == frozenset({"a"})
    fs.rename_file(a, b)
    assert fs.list_directory(d) == frozenset({"b"})
    assert fs.unsafe_to_file_path(b) == str(tmp_path / "d" / "b")
    assert fs.mk_fs_error_path(b) == FsErrorPath(None, b)
    assert fs.dump_state() == "<dumpState@IO>"
    fs.remove_file(b)
    with pytest.raises(FsError) as err:
        fs.remove_file(b)
    assert err.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST
    fs.remove_directory_recursive(mk_fs_path(["x"]))
    assert not fs.does_directory_exist(mk_fs_path(["x"]))


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        # ioToFsErrorType's own errno guards (fs-api Types.hs:421-438).
        (errno.EACCES, FsErrorType.FS_INSUFFICIENT_PERMISSIONS),
        (errno.ENOSPC, FsErrorType.FS_DEVICE_FULL),
        (errno.EMFILE, FsErrorType.FS_TOO_MANY_OPEN_FILES),
        (errno.ENXIO, FsErrorType.FS_RESOURCE_DOES_NOT_EXIST),
        # GHC's errnoToIOError type, then ioToFsErrorType's IOErrorType guards
        # (base Foreign/C/Error.hs:467-577, Types.hs:440-459).
        (errno.EDEADLK, FsErrorType.FS_RESOURCE_ALREADY_IN_USE),
        (errno.EADDRINUSE, FsErrorType.FS_RESOURCE_ALREADY_IN_USE),
        (errno.EINPROGRESS, FsErrorType.FS_RESOURCE_ALREADY_EXIST),
        (errno.EALREADY, FsErrorType.FS_RESOURCE_ALREADY_EXIST),
        (errno.ENOTTY, FsErrorType.FS_ILLEGAL_OPERATION),
        (errno.ESHUTDOWN, FsErrorType.FS_ILLEGAL_OPERATION),
        (errno.EBADMSG, FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE),
        (errno.ENAMETOOLONG, FsErrorType.FS_INVALID_ARGUMENT),
        (errno.ELOOP, FsErrorType.FS_INVALID_ARGUMENT),
        (errno.ENOEXEC, FsErrorType.FS_INVALID_ARGUMENT),
        (errno.EAGAIN, FsErrorType.FS_OTHER),  # ResourceExhausted
        (errno.EIO, FsErrorType.FS_OTHER),  # HardwareFault
        (errno.ENOTEMPTY, FsErrorType.FS_OTHER),  # UnsatisfiedConstraints
        (0, FsErrorType.FS_OTHER),  # eOK
        (99999, FsErrorType.FS_OTHER),
    ],
)
def test_errno_classification_follows_ghc_and_fs_api(code: int, expected: FsErrorType) -> None:
    assert io_to_fs_error_type(OSError(code, "x")) is expected


def test_name_too_long_is_an_invalid_argument(tmp_path) -> None:
    fs = io_has_fs(MountPoint(str(tmp_path)))
    with pytest.raises(FsError) as err:
        fs.h_open(mk_fs_path(["x" * 1000]), ReadMode())
    assert err.value.fs_error_type is FsErrorType.FS_INVALID_ARGUMENT
