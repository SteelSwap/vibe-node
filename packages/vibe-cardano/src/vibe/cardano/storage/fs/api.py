"""File-system abstraction used by the ImmutableDB, VolatileDB and node checks.

Mirrors ``System.FS.API`` and ``System.FS.API.Types`` from the ``fs-api``
package that cardano-node 11.2.4 builds against (fs-api 0.4.0.0, commit
``700fc500`` of input-output-hk/fs-sim). The package is not vendored, so the
citations below give paths inside that repository; the ``HasFS`` record is
also frozen as a golden in
``tests/conformance/storage/golden/fs-api-0.4.0.0-System-FS-API.hs``.

Every storage component takes a :class:`HasFS` instead of touching ``os``
directly, exactly as the Haskell DBs do. That lets the same code run on the
real file system (:func:`vibe.cardano.storage.fs.io.io_has_fs`) or on
:class:`vibe.cardano.testing.fakes.fs.SimHasFS`, which injects faults.

Python deviations, recorded in ``docs/specs/gaps/storage.md``: the record's
``m`` monad is plain blocking calls; ``HasCallStack``/``PrettyCallStack`` are
dropped in favour of Python tracebacks; ``MutableByteArray`` buffers are
``bytearray``/``memoryview`` objects.
"""

from __future__ import annotations

import enum
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Protocol

__haskell_api__ = "System.FS.API"

__all__ = [
    "AllowExisting",
    "AppendMode",
    "FsError",
    "FsErrorPath",
    "FsErrorType",
    "FsPath",
    "Handle",
    "HasBlockIO",
    "HasFS",
    "MountPoint",
    "OpenMode",
    "ReadMode",
    "ReadWriteMode",
    "SeekMode",
    "WriteMode",
    "fs_path_from_list",
    "fs_to_file_path",
    "h_get_all",
    "h_get_all_at",
    "h_get_exactly",
    "h_get_exactly_at",
    "h_put_all",
    "mk_fs_path",
    "with_file",
]

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class FsPath:
    """A path relative to a :class:`MountPoint`, as a list of names.

    Haskell: ``System.FS.API.Types.FsPath``, ``newtype FsPath = UnsafeFsPath
    { fsPathToList :: [Text] }`` (fs-api/src/System/FS/API/Types.hs:137-139).
    """

    fs_path_to_list: tuple[str, ...]


def fs_path_from_list(names: list[str] | tuple[str, ...]) -> FsPath:
    """Build an :class:`FsPath` from its names (no validation, as in Haskell).

    Haskell: ``System.FS.API.Types.fsPathFromList`` (Types.hs:143-144).
    """
    return FsPath(tuple(names))


def mk_fs_path(names: list[str] | tuple[str, ...]) -> FsPath:
    """Build an :class:`FsPath` from strings.

    Haskell: ``System.FS.API.Types.mkFsPath`` (Types.hs:153-154).
    """
    return fs_path_from_list(names)


@dataclass(frozen=True, slots=True)
class MountPoint:
    """The directory an :class:`FsPath` is relative to.

    Haskell: ``System.FS.API.Types.MountPoint`` (Types.hs:215).
    """

    path: str


def fs_to_file_path(mount_point: MountPoint, path: FsPath) -> str:
    """Absolute file path of ``path`` under ``mount_point``.

    Haskell: ``System.FS.API.Types.fsToFilePath`` (Types.hs:217-219).
    """
    return os.path.join(mount_point.path, *path.fs_path_to_list)


@dataclass(frozen=True, slots=True)
class FsErrorPath:
    """A path for error messages; equality ignores the mount point.

    Haskell: ``System.FS.API.Types.FsErrorPath`` (Types.hs:228, ``Eq`` at :245-246).
    """

    mount_point: MountPoint | None
    fs_path: FsPath

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, FsErrorPath):
            return NotImplemented
        return self.fs_path == other.fs_path

    def __hash__(self) -> int:
        return hash(self.fs_path)


# ---------------------------------------------------------------------------
# Open modes and handles
# ---------------------------------------------------------------------------


class AllowExisting(enum.Enum):
    """What to do when the file being opened already exists (or not).

    Haskell: ``System.FS.API.Types.AllowExisting`` (Types.hs:90-103).
    """

    ALLOW_EXISTING = "AllowExisting"
    MUST_BE_NEW = "MustBeNew"
    MUST_EXIST = "MustExist"


@dataclass(frozen=True, slots=True)
class ReadMode:
    """Haskell: ``OpenMode`` constructor ``ReadMode`` (Types.hs:82-87)."""


@dataclass(frozen=True, slots=True)
class WriteMode:
    """Haskell: ``OpenMode`` constructor ``WriteMode AllowExisting`` (Types.hs:84)."""

    allow_existing: AllowExisting


@dataclass(frozen=True, slots=True)
class AppendMode:
    """Haskell: ``OpenMode`` constructor ``AppendMode AllowExisting`` (Types.hs:85)."""

    allow_existing: AllowExisting


@dataclass(frozen=True, slots=True)
class ReadWriteMode:
    """Haskell: ``OpenMode`` constructor ``ReadWriteMode AllowExisting`` (Types.hs:86)."""

    allow_existing: AllowExisting


type OpenMode = ReadMode | WriteMode | AppendMode | ReadWriteMode
"""Haskell: ``System.FS.API.Types.OpenMode`` (Types.hs:82-87)."""


class SeekMode(enum.Enum):
    """Haskell: ``System.IO.SeekMode`` (base), used by ``hSeek`` (API.hs:79)."""

    ABSOLUTE_SEEK = "AbsoluteSeek"
    RELATIVE_SEEK = "RelativeSeek"
    SEEK_FROM_END = "SeekFromEnd"


@dataclass(frozen=True, slots=True)
class Handle[H]:
    """An open file: the implementation's raw handle plus its path.

    Equality compares only ``handle_raw``, as Haskell's ``Eq`` instance does.

    Haskell: ``System.FS.API.Types.Handle`` (Types.hs:253-268).
    """

    handle_raw: H
    handle_path: FsPath

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Handle):
            return NotImplemented
        return self.handle_raw == other.handle_raw

    def __hash__(self) -> int:
        return hash(self.handle_raw)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class FsErrorType(enum.Enum):
    """Haskell: ``System.FS.API.Types.FsErrorType`` (Types.hs:343-357)."""

    FS_ILLEGAL_OPERATION = "FsIllegalOperation"
    FS_RESOURCE_INAPPROPRIATE_TYPE = "FsResourceInappropriateType"
    FS_RESOURCE_ALREADY_IN_USE = "FsResourceAlreadyInUse"
    FS_RESOURCE_DOES_NOT_EXIST = "FsResourceDoesNotExist"
    FS_RESOURCE_ALREADY_EXIST = "FsResourceAlreadyExist"
    FS_REACHED_EOF = "FsReachedEOF"
    FS_DEVICE_FULL = "FsDeviceFull"
    FS_TOO_MANY_OPEN_FILES = "FsTooManyOpenFiles"
    FS_INSUFFICIENT_PERMISSIONS = "FsInsufficientPermissions"
    FS_INVALID_ARGUMENT = "FsInvalidArgument"
    FS_OTHER = "FsOther"


@dataclass(eq=False)
class FsError(Exception):
    """A file-system error, raised by every :class:`HasFS` operation.

    ``fs_error_stack`` (``PrettyCallStack``) is dropped: the Python traceback
    carries the same information.

    Haskell: ``System.FS.API.Types.FsError`` (Types.hs:285-308).
    """

    fs_error_type: FsErrorType
    fs_error_path: FsErrorPath
    fs_error_string: str
    fs_error_no: int | None
    fs_limitation: bool

    def __post_init__(self) -> None:
        Exception.__init__(self, self.fs_error_type, self.fs_error_path, self.fs_error_string)


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


class HasFS[H](Protocol):
    """The file-system record every storage component is parameterised by.

    One method per field of the Haskell record, in record order. ``H`` is the
    implementation's raw handle type. All methods raise :class:`FsError`.

    Haskell: ``System.FS.API.HasFS`` (fs-api/src/System/FS/API.hs:56-208).
    """

    def dump_state(self) -> str:
        """Human-readable description of the file-system state (``dumpState``)."""
        ...

    def h_open(self, path: FsPath, mode: OpenMode) -> Handle[H]:
        """Open a file (``hOpen``, API.hs:63)."""
        ...

    def h_close(self, h: Handle[H]) -> None:
        """Close a file (``hClose``, API.hs:66)."""
        ...

    def h_is_open(self, h: Handle[H]) -> bool:
        """Whether the handle is open (``hIsOpen``, API.hs:69)."""
        ...

    def h_seek(self, h: Handle[H], mode: SeekMode, offset: int) -> None:
        """Seek; ``offset`` is an ``Int64`` and may be negative (``hSeek``, API.hs:79)."""
        ...

    def h_get_some(self, h: Handle[H], n: int) -> bytes:
        """Read at most ``n`` bytes; ``b""`` only at EOF (``hGetSome``, API.hs:92)."""
        ...

    def h_get_some_at(self, h: Handle[H], n: int, offset: int) -> bytes:
        """Like :meth:`h_get_some` at an absolute offset, without moving the
        file offset (``hGetSomeAt``, API.hs:99-103).
        """
        ...

    def h_put_some(self, h: Handle[H], data: bytes) -> int:
        """Write a prefix of ``data``; return the bytes written (``hPutSome``, API.hs:115)."""
        ...

    def h_truncate(self, h: Handle[H], size: int) -> None:
        """Truncate to ``size`` bytes; append mode only (``hTruncate``, API.hs:120)."""
        ...

    def h_get_size(self, h: Handle[H]) -> int:
        """Current file size (``hGetSize``, API.hs:126)."""
        ...

    def create_directory(self, path: FsPath) -> None:
        """``createDirectory`` (API.hs:131)."""
        ...

    def create_directory_if_missing(self, create_parents: bool, path: FsPath) -> None:
        """``createDirectoryIfMissing`` (API.hs:136)."""
        ...

    def list_directory(self, path: FsPath) -> frozenset[str]:
        """``listDirectory`` (API.hs:139)."""
        ...

    def does_directory_exist(self, path: FsPath) -> bool:
        """``doesDirectoryExist`` (API.hs:142)."""
        ...

    def does_file_exist(self, path: FsPath) -> bool:
        """``doesFileExist`` (API.hs:145)."""
        ...

    def remove_directory_recursive(self, path: FsPath) -> None:
        """``removeDirectoryRecursive`` (API.hs:148)."""
        ...

    def remove_file(self, path: FsPath) -> None:
        """``removeFile`` (API.hs:151)."""
        ...

    def rename_file(self, source: FsPath, target: FsPath) -> None:
        """Rename within one directory, replacing ``target`` (``renameFile``, API.hs:158)."""
        ...

    def mk_fs_error_path(self, path: FsPath) -> FsErrorPath:
        """``mkFsErrorPath`` (API.hs:161)."""
        ...

    def unsafe_to_file_path(self, path: FsPath) -> str:
        """Absolute path; only real file systems support it (``unsafeToFilePath``, API.hs:169)."""
        ...

    def h_get_buf_some(
        self, h: Handle[H], buf: bytearray | memoryview, buf_offset: int, count: int
    ) -> int:
        """Read into a caller buffer (``hGetBufSome``, API.hs:175-180)."""
        ...

    def h_get_buf_some_at(
        self,
        h: Handle[H],
        buf: bytearray | memoryview,
        buf_offset: int,
        count: int,
        offset: int,
    ) -> int:
        """Read into a caller buffer at a file offset (``hGetBufSomeAt``, API.hs:183-189)."""
        ...

    def h_put_buf_some(
        self, h: Handle[H], buf: bytes | bytearray | memoryview, buf_offset: int, count: int
    ) -> int:
        """Write from a caller buffer (``hPutBufSome``, API.hs:192-197)."""
        ...

    def h_put_buf_some_at(
        self,
        h: Handle[H],
        buf: bytes | bytearray | memoryview,
        buf_offset: int,
        count: int,
        offset: int,
    ) -> int:
        """Write from a caller buffer at a file offset (``hPutBufSomeAt``, API.hs:201-207)."""
        ...


# ---------------------------------------------------------------------------
# Durability: the two synchronisation fields of blockio's HasBlockIO
# ---------------------------------------------------------------------------


class HasBlockIO[H](Protocol):
    """The ``fsync`` half of blockio's ``HasBlockIO`` record (vibe-only use).

    fs-api 0.4.0.0's ``HasFS`` has no way to make a write durable: fs-api
    leaves that to blockio (``System.FS.BlockIO.API``, blockio 0.2.1.0, the
    version cardano-node 11.2.4 builds against through ouroboros-consensus's
    LSM backend; ``infra/ledger-oracle/cabal.project.freeze``). This protocol
    carries only the two ``HasBlockIO`` fields vibe needs, with blockio's
    names; the record's other fields (``submitIO``, ``hAdvise``, file locks,
    hard links, ...) are not ported. Like ``HasFS`` it is passed next to the
    ``HasFS`` whose handles and paths it takes, as blockio's
    ``synchroniseFile :: HasFS m h -> HasBlockIO m h -> FsPath -> m ()`` does.

    Haskell uses it for LSM snapshots only; vibe also uses it where a power
    cut could otherwise stop the node from restarting (the DB marker,
    ``vibe.cardano.node.db_marker``; ``docs/specs/gaps/storage.md``, "the DB
    marker is fsynced when it is created").
    """

    def h_synchronise(self, h: Handle[H]) -> None:
        """Flush the file's contents and metadata to the device (``hSynchronise``).

        The IO instance is ``fsync`` on the handle's descriptor
        (``System.FS.BlockIO.Internal.hSynchronise``, ``Unix.fileSynchronise``).
        """
        ...

    def synchronise_directory(self, path: FsPath) -> None:
        """Flush a directory's entries to the device (``synchroniseDirectory``).

        The IO instance opens the directory ``ReadMode`` and ``fsync`` s it
        (``System.FS.BlockIO.Internal.synchroniseDirectory``).
        """
        ...


# ---------------------------------------------------------------------------
# Derived operations (System.FS.API, System.FS.API.Lazy)
# ---------------------------------------------------------------------------


@contextmanager
def with_file[H](has_fs: HasFS[H], path: FsPath, mode: OpenMode) -> Iterator[Handle[H]]:
    """Open ``path``, yield the handle, close it on exit.

    Haskell: ``System.FS.API.withFile`` (API.hs:214-216), a ``bracket`` over
    ``hOpen`` and ``hClose``.
    """
    h = has_fs.h_open(path, mode)
    try:
        yield h
    finally:
        has_fs.h_close(h)


def _reached_eof[H](has_fs: HasFS[H], h: Handle[H], message: str) -> FsError:
    return FsError(
        FsErrorType.FS_REACHED_EOF, has_fs.mk_fs_error_path(h.handle_path), message, None, False
    )


def h_get_exactly[H](has_fs: HasFS[H], h: Handle[H], n: int) -> bytes:
    """Read exactly ``n`` bytes or raise ``FsReachedEOF``.

    Haskell: ``System.FS.API.Lazy.hGetExactly`` (API/Lazy.hs:29-51).
    """
    parts: list[bytes] = []
    remaining = n
    while remaining > 0:
        bs = has_fs.h_get_some(h, remaining)
        if not bs:
            raise _reached_eof(has_fs, h, f"hGetExactly found eof before reading {n} bytes")
        parts.append(bs)
        remaining -= len(bs)
    return b"".join(parts)


def h_get_exactly_at[H](has_fs: HasFS[H], h: Handle[H], n: int, offset: int) -> bytes:
    """Read exactly ``n`` bytes at ``offset`` or raise ``FsReachedEOF``.

    Haskell: ``System.FS.API.Lazy.hGetExactlyAt`` (API/Lazy.hs:55-81).
    """
    parts: list[bytes] = []
    remaining = n
    while remaining > 0:
        bs = has_fs.h_get_some_at(h, remaining, offset)
        if not bs:
            raise _reached_eof(has_fs, h, f"hGetExactlyAt found eof before reading {n} bytes")
        parts.append(bs)
        remaining -= len(bs)
        offset += len(bs)
    return b"".join(parts)


_GET_ALL_BUFFER_SIZE = 64 * 1024
"""``bufferSize = 64 * 1024`` in ``hGetAll``/``hGetAllAt`` (API/Lazy.hs:89, 106)."""


def h_get_all[H](has_fs: HasFS[H], h: Handle[H]) -> bytes:
    """Read to EOF from the current offset, 64 KiB at a time.

    Haskell: ``System.FS.API.Lazy.hGetAll`` (API/Lazy.hs:86-95).
    """
    parts: list[bytes] = []
    while chunk := has_fs.h_get_some(h, _GET_ALL_BUFFER_SIZE):
        parts.append(chunk)
    return b"".join(parts)


def h_get_all_at[H](has_fs: HasFS[H], h: Handle[H], offset: int) -> bytes:
    """Read to EOF from ``offset`` without moving the file offset.

    Haskell: ``System.FS.API.Lazy.hGetAllAt`` (API/Lazy.hs:99-112).
    """
    parts: list[bytes] = []
    while chunk := has_fs.h_get_some_at(h, _GET_ALL_BUFFER_SIZE, offset):
        parts.append(chunk)
        offset += len(chunk)
    return b"".join(parts)


def h_put_all[H](has_fs: HasFS[H], h: Handle[H], data: bytes) -> int:
    """Write all of ``data`` (looping over :meth:`HasFS.h_put_some`); no fsync.

    Returns the number of bytes written (``len(data)``).

    Haskell: ``System.FS.API.Lazy.hPutAll`` (API/Lazy.hs:115-126) over
    ``System.FS.API.Strict.hPutAllStrict`` (API/Strict.hs:17-32).
    """
    total = len(data)
    written = 0
    while written < total:
        written += has_fs.h_put_some(h, data if written == 0 else data[written:])
    return written
