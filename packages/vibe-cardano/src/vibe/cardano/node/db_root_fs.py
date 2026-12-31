"""The real-disk ``HasFS`` operations the run shell needs on the database root.

``stdWithCheckedDB`` builds ``ioHasFS (MountPoint databasePath)`` and uses it
only for the marker files in the database root: ``protocolMagicId``
(``checkDbMarker``) and ``clean`` (``runWithCheckedDB``)
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node.hs:825-848).

This module implements just those operations of fs-api 0.4.0.0's
``System.FS.IO.ioHasFS`` (``fs-api/src/System/FS/IO.hs``, POSIX backend
``fs-api/src-unix/System/FS/IO/Unix.hs``; not vendored): open, close, read,
write, ``doesFileExist``, ``createDirectoryIfMissing``, ``listDirectory`` and
``removeFile``, each raising :class:`~vibe.cardano.storage.fs.api.FsError`
as ``ioHasFS`` does. Like Haskell, there is no user-space buffering.

It is also the :class:`~vibe.cardano.storage.fs.api.HasBlockIO` the DB marker
is made durable with (``h_synchronise``, ``synchronise_directory``; blockio
0.2.1.0's ``ioHasBlockIO``, ``System/FS/BlockIO/Internal.hs``). Haskell's
``checkDbMarker`` never fsyncs; vibe does, so that a power cut just after a
first start cannot leave an empty marker (``docs/specs/gaps/storage.md``, "the
DB marker is fsynced when it is created").

It is interim: M7.2.1 adds the full ``vibe.cardano.storage.fs.io.io_has_fs``,
and the run shell switches to it then and this module is deleted. The errno
mapping below is the subset of fs-api's ``ioToFsErrorType`` that these
operations can hit; anything else is ``FsOther``.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Iterator
from contextlib import contextmanager

from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    FsErrorPath,
    FsErrorType,
    FsPath,
    Handle,
    MountPoint,
    OpenMode,
    ReadMode,
    ReadWriteMode,
    WriteMode,
    fs_to_file_path,
)

__all__ = ["DbRootFS"]

# fs-api ioToFsErrorType (fs-api/src/System/FS/IO.hs), the cases these
# operations reach.
_ERRNO_TO_FS_ERROR_TYPE: dict[int, FsErrorType] = {
    errno.EACCES: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.EPERM: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.EROFS: FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
    errno.ENOSPC: FsErrorType.FS_DEVICE_FULL,
    errno.EMFILE: FsErrorType.FS_TOO_MANY_OPEN_FILES,
    errno.ENFILE: FsErrorType.FS_TOO_MANY_OPEN_FILES,
    errno.ENOENT: FsErrorType.FS_RESOURCE_DOES_NOT_EXIST,
    errno.EEXIST: FsErrorType.FS_RESOURCE_ALREADY_EXIST,
    errno.EISDIR: FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE,
    errno.ENOTDIR: FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE,
    errno.EBUSY: FsErrorType.FS_RESOURCE_ALREADY_IN_USE,
    errno.EINVAL: FsErrorType.FS_INVALID_ARGUMENT,
}


class DbRootFS:
    """The ``HasFS[int]`` subset and ``HasBlockIO[int]`` on a real directory.

    Handles are file descriptors.
    """

    def __init__(self, mount_point: MountPoint) -> None:
        self.mount_point = mount_point

    def _path(self, path: FsPath) -> str:
        return fs_to_file_path(self.mount_point, path)

    @contextmanager
    def _rethrow(self, path: FsPath) -> Iterator[None]:
        """``rethrowFsError``: turn an ``OSError`` into an ``FsError``."""
        try:
            yield
        except OSError as e:
            kind = _ERRNO_TO_FS_ERROR_TYPE.get(e.errno or -1, FsErrorType.FS_OTHER)
            raise FsError(
                kind, self.mk_fs_error_path(path), e.strerror or str(e), e.errno, False
            ) from e

    def mk_fs_error_path(self, path: FsPath) -> FsErrorPath:
        return FsErrorPath(self.mount_point, path)

    def unsafe_to_file_path(self, path: FsPath) -> str:
        return self._path(path)

    def h_open(self, path: FsPath, mode: OpenMode) -> Handle[int]:
        """``hOpen`` with ``Unix.open``'s flags: no ``O_TRUNC``; ``MustBeNew``
        adds ``O_EXCL``; creating modes use ``0o666`` (before the umask).
        """
        match mode:
            case ReadMode():
                flags, allow = os.O_RDONLY, None
            case AppendMode(allow_existing=allow):
                flags = os.O_WRONLY | os.O_APPEND
            case WriteMode(allow_existing=allow) | ReadWriteMode(allow_existing=allow):
                flags = os.O_RDWR
        if allow is AllowExisting.MUST_BE_NEW:
            flags |= os.O_CREAT | os.O_EXCL
        elif allow is AllowExisting.ALLOW_EXISTING:
            flags |= os.O_CREAT
        with self._rethrow(path):
            fd = os.open(self._path(path), flags | os.O_CLOEXEC, 0o666)
        return Handle(fd, path)

    def h_close(self, h: Handle[int]) -> None:
        with self._rethrow(h.handle_path):
            os.close(h.handle_raw)

    def h_get_some(self, h: Handle[int], n: int) -> bytes:
        with self._rethrow(h.handle_path):
            return os.read(h.handle_raw, n)

    def h_put_some(self, h: Handle[int], data: bytes) -> int:
        with self._rethrow(h.handle_path):
            return os.write(h.handle_raw, data)

    def does_file_exist(self, path: FsPath) -> bool:
        return os.path.isfile(self._path(path))

    def create_directory_if_missing(self, create_parents: bool, path: FsPath) -> None:
        target = self._path(path)
        with self._rethrow(path):
            if create_parents:
                os.makedirs(target, exist_ok=True)
            elif not os.path.isdir(target):
                os.mkdir(target)

    def list_directory(self, path: FsPath) -> frozenset[str]:
        with self._rethrow(path):
            return frozenset(os.listdir(self._path(path)))

    def remove_file(self, path: FsPath) -> None:
        with self._rethrow(path):
            os.remove(self._path(path))

    def h_synchronise(self, h: Handle[int]) -> None:
        """``hSynchronise``: ``fsync`` the descriptor (``Unix.fileSynchronise``)."""
        with self._rethrow(h.handle_path):
            os.fsync(h.handle_raw)

    def synchronise_directory(self, path: FsPath) -> None:
        """``synchroniseDirectory``: open the directory read-only and ``fsync`` it.

        blockio's IO instance is ``withFile hfs path ReadMode hSynchronise``.
        """
        with self._rethrow(path):
            fd = os.open(self._path(path), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
