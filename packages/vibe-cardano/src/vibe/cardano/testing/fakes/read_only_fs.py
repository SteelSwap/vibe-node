"""A read-only, filtered view of a ``HasFS``: open a frozen database in place without changing it.

A test aid, never on the node's path. The ChainDB tests open the frozen
Haskell devnet database (``tests/conformance/vectors/block/devnet-conway-chain``)
where it is checked in, as a node opens its ``db/`` in place
(``stdMkChainDbHasFS``, Ouroboros/Consensus/Node.hs:1035-1040), instead of
copying it. This view guarantees the open writes nothing:

* reads pass through;
* an existing file opened for writing (``AppendMode``, ``ReadWriteMode``, or
  ``WriteMode`` allowing an existing file: the ImmutableDB opens its current
  chunk for appending) is opened for reading underneath, and any write or
  truncation through that handle raises;
* creating, removing or renaming files and directories raises
  ``FsInsufficientPermissions``, except ``createDirectoryIfMissing`` of a
  directory that exists (a no-op in fs-api too);
* ``hidden`` names a set of top-level entries the view leaves out: they are
  not listed and do not exist (the LedgerDB then sees only the snapshots a
  test keeps, as a node directory holding just those would).

Haskell: the ``HasFS`` record (fs-api ``System/FS/API.hs:56-208``); a
wrapper of it, as fs-sim's error-injecting ``HasFS`` is.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    FsErrorType,
    FsPath,
    Handle,
    OpenMode,
    ReadMode,
    ReadWriteMode,
    SeekMode,
    WriteMode,
)

__all__ = ["ReadOnlyHasFS"]


class ReadOnlyHasFS:
    """A ``HasFS`` over ``inner`` that refuses every change and hides ``hidden`` top-level names.

    Attributes:
        write_opens: The paths an open asked to write (opened read-only); for tests.
    """

    def __init__(self, inner: Any, hidden: Collection[str] = ()) -> None:
        self._inner = inner
        self._hidden = frozenset(hidden)
        self._write_intent: set[Any] = set()
        self.write_opens: list[FsPath] = []

    # -- helpers ------------------------------------------------------------

    def _is_hidden(self, path: FsPath) -> bool:
        names = path.fs_path_to_list
        return bool(names) and names[0] in self._hidden

    def _refuse(self, path: FsPath, what: str) -> FsError:
        return FsError(
            FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
            self._inner.mk_fs_error_path(path),
            f"read-only view: {what}",
            None,
            False,
        )

    def _missing(self, path: FsPath) -> FsError:
        return FsError(
            FsErrorType.FS_RESOURCE_DOES_NOT_EXIST,
            self._inner.mk_fs_error_path(path),
            "hidden by the read-only view",
            None,
            False,
        )

    def _check_writable(self, h: Handle[Any], what: str) -> FsError:
        return self._refuse(h.handle_path, what)

    # -- the record -----------------------------------------------------------

    def dump_state(self) -> str:
        return f"read-only view of {self._inner.dump_state()}"

    def h_open(self, path: FsPath, mode: OpenMode) -> Handle[Any]:
        if self._is_hidden(path):
            raise self._missing(path)
        if isinstance(mode, ReadMode):
            return self._inner.h_open(path, mode)  # type: ignore[no-any-return]
        assert isinstance(mode, WriteMode | AppendMode | ReadWriteMode)
        if mode.allow_existing == AllowExisting.MUST_BE_NEW or not self._inner.does_file_exist(
            path
        ):
            raise self._refuse(path, "create a file")
        h = self._inner.h_open(path, ReadMode())
        self._write_intent.add(id(h))
        self.write_opens.append(path)
        return h  # type: ignore[no-any-return]

    def h_close(self, h: Handle[Any]) -> None:
        self._write_intent.discard(id(h))
        self._inner.h_close(h)

    def h_is_open(self, h: Handle[Any]) -> bool:
        return self._inner.h_is_open(h)  # type: ignore[no-any-return]

    def h_seek(self, h: Handle[Any], mode: SeekMode, offset: int) -> None:
        self._inner.h_seek(h, mode, offset)

    def h_get_some(self, h: Handle[Any], n: int) -> bytes:
        return self._inner.h_get_some(h, n)  # type: ignore[no-any-return]

    def h_get_some_at(self, h: Handle[Any], n: int, offset: int) -> bytes:
        return self._inner.h_get_some_at(h, n, offset)  # type: ignore[no-any-return]

    def h_put_some(self, h: Handle[Any], data: bytes) -> int:
        raise self._check_writable(h, "write")

    def h_truncate(self, h: Handle[Any], size: int) -> None:
        if self._inner.h_get_size(h) == size:
            return
        raise self._check_writable(h, "truncate")

    def h_get_size(self, h: Handle[Any]) -> int:
        return self._inner.h_get_size(h)  # type: ignore[no-any-return]

    def create_directory(self, path: FsPath) -> None:
        raise self._refuse(path, "create a directory")

    def create_directory_if_missing(self, create_parents: bool, path: FsPath) -> None:
        if not self._is_hidden(path) and self._inner.does_directory_exist(path):
            return
        raise self._refuse(path, "create a directory")

    def list_directory(self, path: FsPath) -> frozenset[str]:
        if self._is_hidden(path):
            raise self._missing(path)
        names = self._inner.list_directory(path)
        if path.fs_path_to_list:
            return names  # type: ignore[no-any-return]
        return frozenset(n for n in names if n not in self._hidden)

    def does_directory_exist(self, path: FsPath) -> bool:
        return not self._is_hidden(path) and self._inner.does_directory_exist(path)

    def does_file_exist(self, path: FsPath) -> bool:
        return not self._is_hidden(path) and self._inner.does_file_exist(path)

    def remove_directory_recursive(self, path: FsPath) -> None:
        raise self._refuse(path, "remove a directory")

    def remove_file(self, path: FsPath) -> None:
        raise self._refuse(path, "remove a file")

    def rename_file(self, source: FsPath, target: FsPath) -> None:
        raise self._refuse(source, "rename a file")

    def mk_fs_error_path(self, path: FsPath) -> Any:
        return self._inner.mk_fs_error_path(path)

    def unsafe_to_file_path(self, path: FsPath) -> str:
        return self._inner.unsafe_to_file_path(path)  # type: ignore[no-any-return]

    def h_get_buf_some(
        self, h: Handle[Any], buf: bytearray | memoryview, buf_offset: int, count: int
    ) -> int:
        return self._inner.h_get_buf_some(h, buf, buf_offset, count)  # type: ignore[no-any-return]

    def h_get_buf_some_at(
        self,
        h: Handle[Any],
        buf: bytearray | memoryview,
        buf_offset: int,
        count: int,
        offset: int,
    ) -> int:
        return self._inner.h_get_buf_some_at(h, buf, buf_offset, count, offset)  # type: ignore[no-any-return]

    def h_put_buf_some(
        self, h: Handle[Any], buf: bytes | bytearray | memoryview, buf_offset: int, count: int
    ) -> int:
        raise self._check_writable(h, "write")

    def h_put_buf_some_at(
        self,
        h: Handle[Any],
        buf: bytes | bytearray | memoryview,
        buf_offset: int,
        count: int,
        offset: int,
    ) -> int:
        raise self._check_writable(h, "write")
