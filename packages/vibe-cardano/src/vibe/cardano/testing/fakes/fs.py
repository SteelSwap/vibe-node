"""``SimHasFS``: an in-memory :class:`~vibe.cardano.storage.fs.api.HasFS`.

A port in spirit of fs-sim's ``simHasFS``/``simErrorHasFS`` (fs-sim 0.5.0.1,
the version cardano-node 11.2.4 builds with fs-api 0.4.0.0,
``infra/ledger-oracle/cabal.project.freeze``): files and directories live in
memory, every operation raises :class:`~vibe.cardano.storage.fs.api.FsError`
the way the mock file system does, and an optional ``errors`` hook injects a
failure before any operation, for crash and corruption tests of the storage
layer.

The hook is called as ``errors(operation, path)`` with the ``HasFS`` field
name in snake case (``"h_put_some"``, ``"h_open"``, ...) and returns an
:class:`~vibe.cardano.storage.fs.api.FsErrorType` to raise, or ``None``.
fs-sim's richer stream-of-errors model (partial writes, corrupted reads) is
not ported; tests that need it can corrupt :attr:`SimHasFS.files` directly.

:class:`SimBlockIO` adds blockio's two synchronisation fields
(:class:`~vibe.cardano.storage.fs.api.HasBlockIO`) over a :class:`SimHasFS`
and a power-cut model, in the spirit of LazyFS (the devnet's crash file
system): :meth:`SimBlockIO.power_cut` puts the file system back to what was
made durable. A file's bytes are durable once its handle is synchronised; a
directory entry (a file's or a subdirectory's, its creation, removal or
rename) once its directory is synchronised. With ``keep_entries=True`` every
entry survives the cut and only unsynchronised bytes are lost, as with LazyFS,
which keeps metadata and drops un-fsynced data pages; with
``keep_entries=False`` unsynchronised entries are lost too. Real file systems
may do either, or a mix; tests should check both. There is no fs-sim
counterpart (fs-sim 0.5.0.1 models no crash).

A test that uses this fake never counts as verified against Haskell.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    FsErrorPath,
    FsErrorType,
    FsPath,
    Handle,
    OpenMode,
    ReadMode,
    ReadWriteMode,
    SeekMode,
)

__all__ = ["SimBlockIO", "SimHasFS"]

type _P = tuple[str, ...]


@dataclass
class _OpenFile:
    path: _P
    mode: OpenMode
    offset: int = 0
    is_open: bool = True


class SimHasFS:
    """In-memory file system implementing ``HasFS[int]`` (handles are ints)."""

    def __init__(self, errors: Callable[[str, FsPath], FsErrorType | None] | None = None) -> None:
        self.files: dict[_P, bytearray] = {}
        self.dirs: set[_P] = {()}
        self._handles: dict[int, _OpenFile] = {}
        self._next_handle = 0
        self._errors = errors

    # -- helpers ------------------------------------------------------------

    def _fail(self, kind: FsErrorType, path: FsPath | _P, msg: str) -> FsError:
        p = path if isinstance(path, FsPath) else FsPath(path)
        return FsError(kind, FsErrorPath(None, p), msg, None, False)

    def _inject(self, op: str, path: FsPath) -> None:
        if self._errors is not None and (kind := self._errors(op, path)) is not None:
            raise self._fail(kind, path, f"injected error in {op}")

    def _file(self, h: Handle[int], op: str) -> _OpenFile:
        f = self._handles.get(h.handle_raw)
        if f is None or not f.is_open:
            raise self._fail(FsErrorType.FS_ILLEGAL_OPERATION, h.handle_path, "handle closed")
        self._inject(op, h.handle_path)
        return f

    def _readable(self, f: _OpenFile, path: FsPath) -> None:
        if not isinstance(f.mode, (ReadMode, ReadWriteMode)):
            raise self._fail(FsErrorType.FS_INVALID_ARGUMENT, path, "handle not readable")

    def _writable(self, f: _OpenFile, path: FsPath) -> None:
        if isinstance(f.mode, ReadMode):
            raise self._fail(FsErrorType.FS_INVALID_ARGUMENT, path, "handle not writable")

    # -- HasFS --------------------------------------------------------------

    def dump_state(self) -> str:
        return "\n".join(
            [f"{'/'.join(d)}/" for d in sorted(self.dirs)]
            + [f"{'/'.join(p)} ({len(b)} bytes)" for p, b in sorted(self.files.items())]
        )

    def h_open(self, path: FsPath, mode: OpenMode) -> Handle[int]:
        self._inject("h_open", path)
        p = path.fs_path_to_list
        if p[:-1] not in self.dirs:
            raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no parent directory")
        if p in self.dirs:
            raise self._fail(FsErrorType.FS_RESOURCE_INAPPROPRIATE_TYPE, path, "is a directory")
        exists = p in self.files
        if isinstance(mode, ReadMode):
            if not exists:
                raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no such file")
        else:
            allow = mode.allow_existing
            if allow is AllowExisting.MUST_BE_NEW and exists:
                raise self._fail(FsErrorType.FS_RESOURCE_ALREADY_EXIST, path, "file exists")
            if allow is AllowExisting.MUST_EXIST and not exists:
                raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no such file")
            if any(
                f.is_open and f.path == p and not isinstance(f.mode, ReadMode)
                for f in self._handles.values()
            ):
                raise self._fail(FsErrorType.FS_RESOURCE_ALREADY_IN_USE, path, "one writer only")
            self.files.setdefault(p, bytearray())
        raw = self._next_handle
        self._next_handle += 1
        offset = len(self.files[p]) if isinstance(mode, AppendMode) else 0
        self._handles[raw] = _OpenFile(p, mode, offset)
        return Handle(raw, path)

    def h_close(self, h: Handle[int]) -> None:
        f = self._handles.get(h.handle_raw)
        if f is not None:
            f.is_open = False

    def h_is_open(self, h: Handle[int]) -> bool:
        f = self._handles.get(h.handle_raw)
        return f is not None and f.is_open

    def h_seek(self, h: Handle[int], mode: SeekMode, offset: int) -> None:
        f = self._file(h, "h_seek")
        base = {
            SeekMode.ABSOLUTE_SEEK: 0,
            SeekMode.RELATIVE_SEEK: f.offset,
            SeekMode.SEEK_FROM_END: len(self.files[f.path]),
        }[mode]
        if base + offset < 0:
            raise self._fail(FsErrorType.FS_INVALID_ARGUMENT, h.handle_path, "negative offset")
        f.offset = base + offset

    def h_get_some(self, h: Handle[int], n: int) -> bytes:
        f = self._file(h, "h_get_some")
        self._readable(f, h.handle_path)
        data = bytes(self.files[f.path][f.offset : f.offset + n])
        f.offset += len(data)
        return data

    def h_get_some_at(self, h: Handle[int], n: int, offset: int) -> bytes:
        f = self._file(h, "h_get_some_at")
        self._readable(f, h.handle_path)
        return bytes(self.files[f.path][offset : offset + n])

    def h_put_some(self, h: Handle[int], data: bytes) -> int:
        f = self._file(h, "h_put_some")
        self._writable(f, h.handle_path)
        buf = self.files[f.path]
        if isinstance(f.mode, AppendMode):
            f.offset = len(buf)
        if f.offset > len(buf):
            buf.extend(b"\x00" * (f.offset - len(buf)))
        buf[f.offset : f.offset + len(data)] = data
        f.offset += len(data)
        return len(data)

    def h_truncate(self, h: Handle[int], size: int) -> None:
        f = self._file(h, "h_truncate")
        if not isinstance(f.mode, AppendMode):
            raise self._fail(FsErrorType.FS_INVALID_ARGUMENT, h.handle_path, "append mode only")
        del self.files[f.path][size:]
        f.offset = min(f.offset, size)

    def h_get_size(self, h: Handle[int]) -> int:
        f = self._file(h, "h_get_size")
        return len(self.files[f.path])

    def create_directory(self, path: FsPath) -> None:
        self._inject("create_directory", path)
        p = path.fs_path_to_list
        if p[:-1] not in self.dirs:
            raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no parent directory")
        if p in self.dirs or p in self.files:
            raise self._fail(FsErrorType.FS_RESOURCE_ALREADY_EXIST, path, "exists")
        self.dirs.add(p)

    def create_directory_if_missing(self, create_parents: bool, path: FsPath) -> None:
        self._inject("create_directory_if_missing", path)
        p = path.fs_path_to_list
        if p in self.files:
            raise self._fail(FsErrorType.FS_RESOURCE_ALREADY_EXIST, path, "is a file")
        if p[:-1] not in self.dirs and not create_parents:
            raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no parent directory")
        for i in range(len(p) + 1):
            self.dirs.add(p[:i])

    def list_directory(self, path: FsPath) -> frozenset[str]:
        self._inject("list_directory", path)
        p = path.fs_path_to_list
        if p not in self.dirs:
            raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no such directory")
        children = {
            q[len(p)] for q in self.dirs | set(self.files) if len(q) > len(p) and q[: len(p)] == p
        }
        return frozenset(children)

    def does_directory_exist(self, path: FsPath) -> bool:
        self._inject("does_directory_exist", path)
        return path.fs_path_to_list in self.dirs

    def does_file_exist(self, path: FsPath) -> bool:
        self._inject("does_file_exist", path)
        return path.fs_path_to_list in self.files

    def remove_directory_recursive(self, path: FsPath) -> None:
        self._inject("remove_directory_recursive", path)
        p = path.fs_path_to_list
        if p not in self.dirs or p == ():
            raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no such directory")
        self.dirs = {d for d in self.dirs if d[: len(p)] != p}
        self.files = {f: b for f, b in self.files.items() if f[: len(p)] != p}

    def remove_file(self, path: FsPath) -> None:
        self._inject("remove_file", path)
        p = path.fs_path_to_list
        if p not in self.files:
            raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no such file")
        del self.files[p]

    def rename_file(self, source: FsPath, target: FsPath) -> None:
        self._inject("rename_file", source)
        s, t = source.fs_path_to_list, target.fs_path_to_list
        if s[:-1] != t[:-1]:
            raise self._fail(FsErrorType.FS_ILLEGAL_OPERATION, source, "rename across folders")
        if s not in self.files:
            raise self._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, source, "no such file")
        self.files[t] = self.files.pop(s)

    def mk_fs_error_path(self, path: FsPath) -> FsErrorPath:
        return FsErrorPath(None, path)

    def unsafe_to_file_path(self, path: FsPath) -> str:
        raise self._fail(FsErrorType.FS_ILLEGAL_OPERATION, path, "no real path in SimHasFS")

    def h_get_buf_some(
        self, h: Handle[int], buf: bytearray | memoryview, buf_offset: int, count: int
    ) -> int:
        data = self.h_get_some(h, count)
        buf[buf_offset : buf_offset + len(data)] = data
        return len(data)

    def h_get_buf_some_at(
        self, h: Handle[int], buf: bytearray | memoryview, buf_offset: int, count: int, offset: int
    ) -> int:
        data = self.h_get_some_at(h, count, offset)
        buf[buf_offset : buf_offset + len(data)] = data
        return len(data)

    def h_put_buf_some(
        self, h: Handle[int], buf: bytes | bytearray | memoryview, buf_offset: int, count: int
    ) -> int:
        return self.h_put_some(h, bytes(buf[buf_offset : buf_offset + count]))

    def h_put_buf_some_at(
        self,
        h: Handle[int],
        buf: bytes | bytearray | memoryview,
        buf_offset: int,
        count: int,
        offset: int,
    ) -> int:
        f = self._file(h, "h_put_buf_some_at")
        saved = f.offset
        f.offset = offset
        try:
            return self.h_put_some(h, bytes(buf[buf_offset : buf_offset + count]))
        finally:
            f.offset = saved


class SimBlockIO:
    """``HasBlockIO[int]`` (``h_synchronise``, ``synchronise_directory``) over a :class:`SimHasFS`.

    It records what is durable and can cut the power (:meth:`power_cut`).
    Everything in ``fs`` when it is built counts as durable. File contents
    are tracked per file object (an inode), so a renamed file keeps the bytes
    synchronised under its old name. The ``SimHasFS`` ``errors`` hook is
    consulted with ``"h_synchronise"`` and ``"synchronise_directory"``.
    """

    def __init__(self, fs: SimHasFS) -> None:
        self.fs = fs
        self.syncs: list[tuple[str, _P]] = []  # every synchronisation, in order
        self._all_durable()

    def _all_durable(self) -> None:
        """Make the file system's present state the durable one."""
        # inode (the file's bytearray, by id) -> its durable bytes; the
        # bytearray is kept alive by ``_inodes`` so that its id is never reused
        self._inodes: dict[int, bytearray] = {}
        self._data: dict[int, bytes] = {}
        # the durable directory tree: directories, and file name -> inode
        self._dirs: set[_P] = set(self.fs.dirs)
        self._entries: dict[_P, int] = {}
        for p, b in self.fs.files.items():
            self._entries[p] = self._remember(b)
            self._data[id(b)] = bytes(b)

    def _remember(self, b: bytearray) -> int:
        self._inodes[id(b)] = b
        return id(b)

    def h_synchronise(self, h: Handle[int]) -> None:
        f = self.fs._file(h, "h_synchronise")
        b = self.fs.files[f.path]
        self._data[self._remember(b)] = bytes(b)
        self.syncs.append(("h_synchronise", f.path))

    def synchronise_directory(self, path: FsPath) -> None:
        self.fs._inject("synchronise_directory", path)
        p = path.fs_path_to_list
        if p not in self.fs.dirs:
            raise self.fs._fail(FsErrorType.FS_RESOURCE_DOES_NOT_EXIST, path, "no such directory")

        def child(q: _P) -> bool:
            return len(q) == len(p) + 1 and q[: len(p)] == p

        self._dirs = {d for d in self._dirs if not child(d)} | {
            d for d in self.fs.dirs if child(d)
        }
        self._entries = {q: i for q, i in self._entries.items() if not child(q)}
        for q, b in self.fs.files.items():
            if child(q):
                self._entries[q] = self._remember(b)
        self.syncs.append(("synchronise_directory", p))

    def power_cut(self, *, keep_entries: bool) -> None:
        """Lose everything not synchronised; every handle is gone.

        ``keep_entries``: every current entry survives with its durable bytes
        (empty if never synchronised), LazyFS-style; otherwise only the
        synchronised entries survive (a directory whose parent did not
        survive is lost with everything under it).
        """
        fs = self.fs
        if keep_entries:
            files = {p: bytearray(self._data.get(id(b), b"")) for p, b in fs.files.items()}
            dirs = set(fs.dirs)
        else:
            dirs = {()}
            for d in sorted(self._dirs, key=len):
                if d and d[:-1] in dirs:
                    dirs.add(d)
            files = {
                p: bytearray(self._data.get(i, b""))
                for p, i in self._entries.items()
                if p[:-1] in dirs
            }
        fs.files, fs.dirs = files, dirs
        fs._handles.clear()
        self._all_durable()  # what survived is, by definition, durable
