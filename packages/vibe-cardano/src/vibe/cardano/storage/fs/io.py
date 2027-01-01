"""The real-file-system :class:`~vibe.cardano.storage.fs.api.HasFS`.

Mirrors ``System.FS.IO.ioHasFS`` and its POSIX backend ``System.FS.IO.Unix``
from fs-api 0.4.0.0 (commit ``700fc500`` of input-output-hk/fs-sim, the
version cardano-node 11.2.4 builds against; not vendored, so the citations
give paths inside that repository: ``IO.hs`` = ``fs-api/src/System/FS/IO.hs``,
``Unix.hs`` = ``fs-api/src-unix/System/FS/IO/Unix.hs``, ``Handle.hs`` =
``fs-api/src/System/FS/IO/Handle.hs``, ``Types.hs`` =
``fs-api/src/System/FS/API/Types.hs``).

Every operation is a raw POSIX call on a file descriptor (``os.open``,
``os.read``, ``os.pread``, ``os.write``, ``os.ftruncate``, ``os.fstat``):
there is no user-space buffering and no ``fsync``, exactly as in Haskell, so a
write is in the kernel's page cache when the call returns and a power loss can
drop it, as it can for the Haskell node.

:func:`io_has_block_io` is the ``fsync`` half of blockio 0.2.1.0's
``ioHasBlockIO`` (``System/FS/BlockIO/Internal.hs``) over an :class:`IoHasFS`,
for the few writes vibe makes durable (``HasBlockIO``,
``vibe.cardano.storage.fs.api``).
"""

from __future__ import annotations

import errno
import os
import shutil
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
    SeekMode,
    WriteMode,
    fs_to_file_path,
)
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "HandleOS",
    "IoHasBlockIO",
    "IoHasFS",
    "io_has_block_io",
    "io_has_fs",
    "io_to_fs_error_type",
]


class HandleOS:
    """An open file descriptor, closed at most once; equality is identity.

    Haskell: ``System.FS.IO.Handle.HandleOS`` (Handle.hs:24-30): the file
    path (for error messages) and an ``MVar (Maybe Fd)``, ``Nothing`` once
    closed. The ``MVar`` is a :class:`~vibe.core.resource_registry.MaskedLock`
    here (``withMVar``: taken and put back masked, so a ``throwTo`` never
    leaves it taken, M7.7.12f row 12); ``Eq`` compares the ``MVar``, that is
    object identity.

    An operation on the descriptor holds :attr:`lock` in a ``with``
    statement and reads the descriptor with :meth:`open_fd` inside it
    (``withOpenHandle``). It is not a ``@contextmanager``: a throw that
    landed in contextlib's frames left the generator suspended with the lock
    taken.
    """

    __slots__ = ("_fd", "_lock", "file_path")

    def __init__(self, file_path: str, fd: int) -> None:
        self.file_path = file_path
        self._fd: int | None = fd
        self._lock = MaskedLock()

    def __repr__(self) -> str:
        return f"<Handle {self.file_path}>"

    def is_open(self) -> bool:
        """Haskell: ``isOpenHandleOS`` (Handle.hs:35-36)."""
        with self._lock:
            return self._fd is not None

    def close(self) -> None:
        """Close the descriptor; a no-op when already closed.

        Haskell: ``closeHandleOS`` (Handle.hs:38-43) with ``Posix.closeFd``
        (Unix.hs:165-169).
        """
        with self._lock:
            if self._fd is not None:
                fd, self._fd = self._fd, None
                os.close(fd)

    @property
    def lock(self) -> MaskedLock:
        """The ``MVar``: hold it (``with``) around :meth:`open_fd` and the operation."""
        return self._lock

    def open_fd(self, label: str) -> int:
        """The open descriptor, or fail as Haskell does on a closed handle (an
        ``IllegalOperation`` ``userError``). Call with :attr:`lock` held.

        Haskell: ``withOpenHandle`` and ``handleClosedException``
        (Handle.hs:52-62).
        """
        fd = self._fd
        if fd is None:
            raise _ClosedHandleError(f"{label}: FHandle closed")
        return fd


class _ClosedHandleError(Exception):
    """``handleClosedException`` (Handle.hs:58-62); mapped to ``FsIllegalOperation``."""


_FS_ERRNO_GUARDS: tuple[tuple[str, FsErrorType], ...] = (
    ("EACCES", FsErrorType.FS_INSUFFICIENT_PERMISSIONS),
    ("EROFS", FsErrorType.FS_INSUFFICIENT_PERMISSIONS),
    ("EPERM", FsErrorType.FS_INSUFFICIENT_PERMISSIONS),
    ("ENOSPC", FsErrorType.FS_DEVICE_FULL),
    ("EMFILE", FsErrorType.FS_TOO_MANY_OPEN_FILES),
    ("ENFILE", FsErrorType.FS_TOO_MANY_OPEN_FILES),
    ("ENOENT", FsErrorType.FS_RESOURCE_DOES_NOT_EXIST),
    ("ENXIO", FsErrorType.FS_RESOURCE_DOES_NOT_EXIST),
)
"""The errno guards ``ioToFsErrorType`` checks first (Types.hs:421-438)."""

_GHC_ERRNO_TO_IO_ERROR_TYPE: tuple[tuple[str, str], ...] = (
    ("E2BIG", "ResourceExhausted"),
    ("EACCES", "PermissionDenied"),
    ("EADDRINUSE", "ResourceBusy"),
    ("EADDRNOTAVAIL", "UnsupportedOperation"),
    ("EADV", "OtherError"),
    ("EAFNOSUPPORT", "UnsupportedOperation"),
    ("EAGAIN", "ResourceExhausted"),
    ("EALREADY", "AlreadyExists"),
    ("EBADF", "InvalidArgument"),
    ("EBADMSG", "InappropriateType"),
    ("EBADRPC", "OtherError"),
    ("EBUSY", "ResourceBusy"),
    ("ECHILD", "NoSuchThing"),
    ("ECOMM", "ResourceVanished"),
    ("ECONNABORTED", "OtherError"),
    ("ECONNREFUSED", "NoSuchThing"),
    ("ECONNRESET", "ResourceVanished"),
    ("EDEADLK", "ResourceBusy"),
    ("EDESTADDRREQ", "InvalidArgument"),
    ("EDIRTY", "UnsatisfiedConstraints"),
    ("EDOM", "InvalidArgument"),
    ("EDQUOT", "PermissionDenied"),
    ("EEXIST", "AlreadyExists"),
    ("EFAULT", "OtherError"),
    ("EFBIG", "PermissionDenied"),
    ("EFTYPE", "InappropriateType"),
    ("EHOSTDOWN", "NoSuchThing"),
    ("EHOSTUNREACH", "NoSuchThing"),
    ("EIDRM", "ResourceVanished"),
    ("EILSEQ", "InvalidArgument"),
    ("EINPROGRESS", "AlreadyExists"),
    ("EINTR", "Interrupted"),
    ("EINVAL", "InvalidArgument"),
    ("EIO", "HardwareFault"),
    ("EISCONN", "AlreadyExists"),
    ("EISDIR", "InappropriateType"),
    ("ELOOP", "InvalidArgument"),
    ("EMFILE", "ResourceExhausted"),
    ("EMLINK", "ResourceExhausted"),
    ("EMSGSIZE", "ResourceExhausted"),
    ("EMULTIHOP", "UnsupportedOperation"),
    ("ENAMETOOLONG", "InvalidArgument"),
    ("ENETDOWN", "ResourceVanished"),
    ("ENETRESET", "ResourceVanished"),
    ("ENETUNREACH", "NoSuchThing"),
    ("ENFILE", "ResourceExhausted"),
    ("ENOBUFS", "ResourceExhausted"),
    ("ENODATA", "NoSuchThing"),
    ("ENODEV", "UnsupportedOperation"),
    ("ENOENT", "NoSuchThing"),
    ("ENOEXEC", "InvalidArgument"),
    ("ENOLCK", "ResourceExhausted"),
    ("ENOLINK", "ResourceVanished"),
    ("ENOMEM", "ResourceExhausted"),
    ("ENOMSG", "NoSuchThing"),
    ("ENONET", "NoSuchThing"),
    ("ENOPROTOOPT", "UnsupportedOperation"),
    ("ENOSPC", "ResourceExhausted"),
    ("ENOSR", "ResourceExhausted"),
    ("ENOSTR", "InvalidArgument"),
    ("ENOSYS", "UnsupportedOperation"),
    ("ENOTBLK", "InvalidArgument"),
    ("ENOTCONN", "InvalidArgument"),
    ("ENOTDIR", "InappropriateType"),
    ("ENOTEMPTY", "UnsatisfiedConstraints"),
    ("ENOTSOCK", "InvalidArgument"),
    ("ENOTTY", "IllegalOperation"),
    ("ENXIO", "NoSuchThing"),
    ("EOPNOTSUPP", "UnsupportedOperation"),
    ("EPERM", "PermissionDenied"),
    ("EPFNOSUPPORT", "UnsupportedOperation"),
    ("EPIPE", "ResourceVanished"),
    ("EPROCLIM", "PermissionDenied"),
    ("EPROCUNAVAIL", "UnsupportedOperation"),
    ("EPROGMISMATCH", "ProtocolError"),
    ("EPROGUNAVAIL", "UnsupportedOperation"),
    ("EPROTO", "ProtocolError"),
    ("EPROTONOSUPPORT", "ProtocolError"),
    ("EPROTOTYPE", "ProtocolError"),
    ("ERANGE", "UnsupportedOperation"),
    ("EREMCHG", "ResourceVanished"),
    ("EREMOTE", "IllegalOperation"),
    ("EROFS", "PermissionDenied"),
    ("ERPCMISMATCH", "ProtocolError"),
    ("ERREMOTE", "IllegalOperation"),
    ("ESHUTDOWN", "IllegalOperation"),
    ("ESOCKTNOSUPPORT", "UnsupportedOperation"),
    ("ESPIPE", "UnsupportedOperation"),
    ("ESRCH", "NoSuchThing"),
    ("ESRMNT", "UnsatisfiedConstraints"),
    ("ESTALE", "ResourceVanished"),
    ("ETIME", "TimeExpired"),
    ("ETIMEDOUT", "TimeExpired"),
    ("ETOOMANYREFS", "ResourceExhausted"),
    ("ETXTBSY", "ResourceBusy"),
    ("EUSERS", "ResourceExhausted"),
    ("EWOULDBLOCK", "OtherError"),
    ("EXDEV", "UnsupportedOperation"),
)
"""GHC's errno to ``IOErrorType`` table, in its guard order: the ``errType``
guards of ``Foreign.C.Error.errnoToIOError`` (base-4.18, the GHC 9.6 base,
``libraries/base/Foreign/C/Error.hs:467-577``; unchanged in GHC 9.12's
``ghc-internal``). ``eOK`` (errno 0) and any errno not listed are
``OtherError``; names the platform does not define are skipped, as GHC
defines them as ``-1``.
"""

_IO_ERROR_TYPE_TO_FS_ERROR_TYPE: dict[str, FsErrorType] = {
    "ResourceBusy": FsErrorType.FS_RESOURCE_ALREADY_IN_USE,
    "AlreadyExists": FsErrorType.FS_RESOURCE_ALREADY_EXIST,
    "EOF": FsErrorType.FS_REACHED_EOF,
    "IllegalOperation": FsErrorType.FS_ILLEGAL_OPERATION,
    "InappropriateType": FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE,
    "InvalidArgument": FsErrorType.FS_INVALID_ARGUMENT,
}
"""The ``IOErrorType`` guards of ``ioToFsErrorType`` (Types.hs:440-459); every
other ``IOErrorType`` is ``FsOther``."""


def _build_errno_table() -> dict[int, FsErrorType]:
    """Compose the two tables per errno value. The first guard naming a value
    wins, as in both Haskell guard chains (aliases such as ``EAGAIN`` and
    ``EWOULDBLOCK`` share a value).
    """
    table: dict[int, FsErrorType] = {}
    for name, fs_type in _FS_ERRNO_GUARDS:
        code = getattr(errno, name, None)
        if code is not None:
            table.setdefault(code, fs_type)
    ghc: dict[int, str] = {}
    for name, io_type in _GHC_ERRNO_TO_IO_ERROR_TYPE:
        code = getattr(errno, name, None)
        if code is not None:
            ghc.setdefault(code, io_type)
    for code, io_type in ghc.items():
        table.setdefault(code, _IO_ERROR_TYPE_TO_FS_ERROR_TYPE.get(io_type, FsErrorType.FS_OTHER))
    return table


_ERRNO_TO_FS_ERROR_TYPE: dict[int, FsErrorType] = _build_errno_table()
"""``ioToFsErrorType`` composed with ``errnoToIOError``, per errno value."""


def io_to_fs_error_type(err: OSError) -> FsErrorType:
    """Classify an ``OSError`` by its ``errno``.

    Haskell: ``System.FS.API.Types.ioToFsErrorType`` (Types.hs:421-463): its
    errno guards first, then its guards on the ``IOErrorType`` that GHC's
    ``errnoToIOError`` gives the errno (see :data:`_GHC_ERRNO_TO_IO_ERROR_TYPE`).
    Anything else is ``FsOther``.
    """
    if err.errno is None:
        return FsErrorType.FS_OTHER
    return _ERRNO_TO_FS_ERROR_TYPE.get(err.errno, FsErrorType.FS_OTHER)


class IoHasFS:
    """``HasFS`` over the real file system below ``mount``; handles wrap file
    descriptors (:class:`HandleOS`).

    Haskell: ``System.FS.IO.ioHasFS`` (IO.hs:43-116). ``open`` flags follow
    ``System.FS.IO.Unix.open`` (Unix.hs:64-114): ``ReadMode`` is read-only;
    ``AppendMode`` is write-only with ``O_APPEND``; ``WriteMode`` and
    ``ReadWriteMode`` are read-write (no ``O_TRUNC``); ``MustBeNew`` adds
    ``O_EXCL``; ``AllowExisting`` and ``MustBeNew`` add ``O_CREAT`` with mode
    0666 (``stdFileMode``), ``MustExist`` does not.
    """

    def __init__(self, mount: MountPoint) -> None:
        self.mount = mount

    # -- helpers ------------------------------------------------------------

    def _root(self, fp: FsPath) -> str:
        """Haskell: ``root = fsToFilePath mount`` (IO.hs:102-103)."""
        return fs_to_file_path(self.mount, fp)

    @contextmanager
    def _rethrow(self, fp: FsPath) -> Iterator[None]:
        """Turn ``OSError`` into :class:`FsError` for ``fp``.

        Haskell: ``rethrowFsError`` (IO.hs:105-116) with ``ioToFsError``
        (Types.hs:395-408).
        """
        try:
            yield
        except _ClosedHandleError as e:
            raise FsError(
                FsErrorType.FS_ILLEGAL_OPERATION, self.mk_fs_error_path(fp), str(e), None, False
            ) from e
        except OSError as e:
            raise FsError(
                io_to_fs_error_type(e),
                self.mk_fs_error_path(fp),
                e.strerror or str(e),
                e.errno,
                False,
            ) from e

    # -- the record, in HasFS field order -----------------------------------

    def dump_state(self) -> str:
        """Haskell: ``dumpState = return "<dumpState@IO>"`` (IO.hs:47)."""
        return "<dumpState@IO>"

    def h_open(self, path: FsPath, mode: OpenMode) -> Handle[HandleOS]:
        """Haskell: ``hOpen`` (IO.hs:48-53); flags from ``open`` (Unix.hs:64-114)."""
        file_path = self._root(path)
        ex: AllowExisting | None
        match mode:
            case ReadMode():
                flags, ex = os.O_RDONLY, None
            case AppendMode(allow_existing=ex):
                flags = os.O_WRONLY | os.O_APPEND
            case ReadWriteMode(allow_existing=ex) | WriteMode(allow_existing=ex):
                flags = os.O_RDWR
        if ex is AllowExisting.MUST_BE_NEW:
            flags |= os.O_CREAT | os.O_EXCL
        elif ex is AllowExisting.ALLOW_EXISTING:
            flags |= os.O_CREAT
        with self._rethrow(path):
            fd = os.open(file_path, flags, 0o666)
        return Handle(HandleOS(file_path, fd), path)

    def h_close(self, h: Handle[HandleOS]) -> None:
        """Haskell: ``hClose`` (IO.hs:54-55); idempotent (Unix.hs:165-169)."""
        with self._rethrow(h.handle_path):
            h.handle_raw.close()

    def h_is_open(self, h: Handle[HandleOS]) -> bool:
        """Haskell: ``hIsOpen`` (IO.hs:56)."""
        return h.handle_raw.is_open()

    def h_seek(self, h: Handle[HandleOS], mode: SeekMode, offset: int) -> None:
        """Haskell: ``hSeek`` (IO.hs:57-58), ``seek`` (Unix.hs:121-129)."""
        whence = {
            SeekMode.ABSOLUTE_SEEK: os.SEEK_SET,
            SeekMode.RELATIVE_SEEK: os.SEEK_CUR,
            SeekMode.SEEK_FROM_END: os.SEEK_END,
        }[mode]
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("seek")
            os.lseek(fd, offset, whence)

    def h_get_some(self, h: Handle[HandleOS], n: int) -> bytes:
        """Haskell: ``hGetSome`` (IO.hs:59-60), ``read`` (Unix.hs:131-135)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("read")
            return os.read(fd, n)

    def h_get_some_at(self, h: Handle[HandleOS], n: int, offset: int) -> bytes:
        """Haskell: ``hGetSomeAt`` (IO.hs:61-62), ``pread`` (Unix.hs:143-146)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("pread")
            return os.pread(fd, n, offset)

    def h_put_some(self, h: Handle[HandleOS], data: bytes) -> int:
        """Haskell: ``hPutSome`` (IO.hs:67-69), ``write`` (Unix.hs:116-119)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("write")
            return os.write(fd, data)

    def h_truncate(self, h: Handle[HandleOS], size: int) -> None:
        """Haskell: ``hTruncate`` (IO.hs:63-64), ``truncate`` (Unix.hs:160-163)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("truncate")
            os.ftruncate(fd, size)

    def h_get_size(self, h: Handle[HandleOS]) -> int:
        """Haskell: ``hGetSize`` (IO.hs:65-66), ``getSize`` (Unix.hs:171-177)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("getSize")
            return os.fstat(fd).st_size

    def create_directory(self, path: FsPath) -> None:
        """Haskell: ``createDirectory`` (IO.hs:70-71)."""
        with self._rethrow(path):
            os.mkdir(self._root(path))

    def create_directory_if_missing(self, create_parents: bool, path: FsPath) -> None:
        """Haskell: ``createDirectoryIfMissing`` (IO.hs:78-79)."""
        target = self._root(path)
        with self._rethrow(path):
            if create_parents:
                os.makedirs(target, exist_ok=True)
            elif not os.path.isdir(target):
                os.mkdir(target)

    def list_directory(self, path: FsPath) -> frozenset[str]:
        """Haskell: ``listDirectory`` (IO.hs:72-73)."""
        with self._rethrow(path):
            return frozenset(os.listdir(self._root(path)))

    def does_directory_exist(self, path: FsPath) -> bool:
        """Haskell: ``doesDirectoryExist`` (IO.hs:74-75)."""
        return os.path.isdir(self._root(path))

    def does_file_exist(self, path: FsPath) -> bool:
        """``True`` only for an existing non-directory. Haskell: ``doesFileExist`` (IO.hs:76-77)."""
        target = self._root(path)
        return os.path.exists(target) and not os.path.isdir(target)

    def remove_directory_recursive(self, path: FsPath) -> None:
        """Haskell: ``removeDirectoryRecursive`` (IO.hs:80-81)."""
        with self._rethrow(path):
            shutil.rmtree(self._root(path))

    def remove_file(self, path: FsPath) -> None:
        """Haskell: ``removeFile`` (IO.hs:82-83)."""
        with self._rethrow(path):
            os.remove(self._root(path))

    def rename_file(self, source: FsPath, target: FsPath) -> None:
        """Replace ``target``. Haskell: ``renameFile`` (IO.hs:84-85)."""
        with self._rethrow(source):
            os.replace(self._root(source), self._root(target))

    def mk_fs_error_path(self, path: FsPath) -> FsErrorPath:
        """Haskell: ``mkFsErrorPath = fsToFsErrorPath mount`` (IO.hs:86; Types.hs:230-231)."""
        return FsErrorPath(self.mount, path)

    def unsafe_to_file_path(self, path: FsPath) -> str:
        """Haskell: ``unsafeToFilePath = pure . root`` (IO.hs:87)."""
        return self._root(path)

    def h_get_buf_some(
        self, h: Handle[HandleOS], buf: bytearray | memoryview, buf_offset: int, count: int
    ) -> int:
        """Haskell: ``hGetBufSome`` (IO.hs:88-90), ``readBuf`` (Unix.hs:137-138)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("readBuf")
            return os.readv(fd, [memoryview(buf)[buf_offset : buf_offset + count]])

    def h_get_buf_some_at(
        self,
        h: Handle[HandleOS],
        buf: bytearray | memoryview,
        buf_offset: int,
        count: int,
        offset: int,
    ) -> int:
        """Haskell: ``hGetBufSomeAt`` (IO.hs:91-93), ``preadBuf`` (Unix.hs:148-152)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("preadBuf")
            return os.preadv(fd, [memoryview(buf)[buf_offset : buf_offset + count]], offset)

    def h_put_buf_some(
        self, h: Handle[HandleOS], buf: bytes | bytearray | memoryview, buf_offset: int, count: int
    ) -> int:
        """Haskell: ``hPutBufSome`` (IO.hs:94-96), ``writeBuf`` (Unix.hs:140-141)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("writeBuf")
            return os.write(fd, memoryview(buf)[buf_offset : buf_offset + count])

    def h_put_buf_some_at(
        self,
        h: Handle[HandleOS],
        buf: bytes | bytearray | memoryview,
        buf_offset: int,
        count: int,
        offset: int,
    ) -> int:
        """Haskell: ``hPutBufSomeAt`` (IO.hs:97-99), ``pwriteBuf`` (Unix.hs:154-158)."""
        raw = h.handle_raw
        with self._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("pwriteBuf")
            return os.pwrite(fd, memoryview(buf)[buf_offset : buf_offset + count], offset)


def io_has_fs(mount: MountPoint) -> IoHasFS:
    """The real file system below ``mount``.

    Haskell: ``System.FS.IO.ioHasFS`` (IO.hs:43-100).
    """
    return IoHasFS(mount)


class IoHasBlockIO:
    """``HasBlockIO[HandleOS]``'s synchronisation fields over an :class:`IoHasFS`.

    Haskell: blockio 0.2.1.0 ``System.FS.BlockIO.Internal.ioHasBlockIO``'s
    ``hSynchronise`` (``fsync`` on the handle's descriptor through
    ``withOpenHandle``, ``Unix.fileSynchronise``) and ``synchroniseDirectory hfs``
    (``withFile hfs path ReadMode hSynchronise``).
    """

    def __init__(self, has_fs: IoHasFS) -> None:
        self.has_fs = has_fs

    def h_synchronise(self, h: Handle[HandleOS]) -> None:
        raw = h.handle_raw
        with self.has_fs._rethrow(h.handle_path), raw.lock:
            fd = raw.open_fd("hSynchronise")
            os.fsync(fd)

    def synchronise_directory(self, path: FsPath) -> None:
        h = self.has_fs.h_open(path, ReadMode())
        try:
            self.h_synchronise(h)
        finally:
            self.has_fs.h_close(h)


def io_has_block_io(has_fs: IoHasFS) -> IoHasBlockIO:
    """The synchronisation fields of ``ioHasBlockIO hfs`` (blockio 0.2.1.0)."""
    return IoHasBlockIO(has_fs)
