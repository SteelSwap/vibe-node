"""The VolatileDB's file index: file id to :class:`~.file_info.FileInfo`.

Mirrors ``Ouroboros.Consensus.Storage.VolatileDB.Impl.Index``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/VolatileDB/Impl/Index.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Index.hs``).

Haskell's ``Index`` is a persistent ``IntMap``; this one is an immutable
wrapper over a ``dict`` whose :func:`insert` and :func:`delete` copy it. A
VolatileDB has a handful of files (about ``k / 1000 + 2``), so the copies
are tiny, and a reader holding an older ``Index`` never sees it change.
"""

from __future__ import annotations

from collections.abc import Mapping

from vibe.cardano.storage.volatile_db.file_info import FileInfo
from vibe.cardano.storage.volatile_db.types import FileId

__all__ = [
    "Index",
    "delete",
    "elems",
    "empty",
    "insert",
    "last_file",
    "lookup",
    "to_asc_list",
]


class Index:
    """Haskell: ``newtype Index blk = Index {unIndex :: IntMap (FileInfo blk)}``
    (Index.hs:29-31).
    """

    __slots__ = ("_files",)

    def __init__(self, files: Mapping[FileId, FileInfo]) -> None:
        # Owned: every function below builds a fresh dict before wrapping it.
        self._files: Mapping[FileId, FileInfo] = files

    def __repr__(self) -> str:
        return f"Index({self._files!r})"


def empty() -> Index:
    """Haskell: ``empty`` (Index.hs:39-40)."""
    return Index({})


def lookup(file_id: FileId, index: Index) -> FileInfo | None:
    """Haskell: ``lookup`` (Index.hs:42-43)."""
    return index._files.get(file_id)


def insert(file_id: FileId, file_info: FileInfo, index: Index) -> Index:
    """Haskell: ``insert`` (Index.hs:45-46)."""
    files = dict(index._files)
    files[file_id] = file_info
    return Index(files)


def delete(file_id: FileId, index: Index) -> Index:
    """Haskell: ``delete`` (Index.hs:48-49)."""
    files = dict(index._files)
    files.pop(file_id, None)
    return Index(files)


def to_asc_list(index: Index) -> list[tuple[FileId, FileInfo]]:
    """Haskell: ``toAscList`` (Index.hs:51-52)."""
    return sorted(index._files.items(), key=lambda kv: kv[0])


def elems(index: Index) -> list[FileInfo]:
    """In ascending file-id order. Haskell: ``elems`` (Index.hs:54-55)."""
    return [fi for _, fi in to_asc_list(index)]


def last_file(index: Index) -> tuple[FileId, FileInfo] | None:
    """The highest file id and its ``FileInfo``; ``None`` when empty.

    Haskell: ``lastFile`` (Index.hs:57-60).
    """
    if not index._files:
        return None
    fid = max(index._files)
    return fid, index._files[fid]
