"""File naming, error wrapping and map-of-set helpers of the VolatileDB.

Mirrors ``Ouroboros.Consensus.Storage.VolatileDB.Impl.Util``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/VolatileDB/Impl/Util.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Util.hs``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, MutableMapping
from contextlib import contextmanager

from vibe.cardano.storage.fs.api import FsError, FsPath, mk_fs_path
from vibe.cardano.storage.volatile_db.api import FileSystemError
from vibe.cardano.storage.volatile_db.types import FileId

__all__ = [
    "delete_map_set",
    "file_path",
    "find_last_fd",
    "insert_map_set",
    "parse_all_fds",
    "parse_fd",
    "read_maybe_int",
    "wrap_fs_error",
]

# ---------------------------------------------------------------------------
# FileId utilities (Util.hs:41-74)
# ---------------------------------------------------------------------------

_INT_LITERAL = re.compile(r"0[xX][0-9a-fA-F]+|0[oO][0-7]+|[0-9]+")


def read_maybe_int(text: str) -> int | None:
    """``readMaybe :: String -> Maybe Int`` for the strings :func:`parse_fd`
    can pass it (no ``-`` can occur there).

    GHC's ``Read Int`` (``Text.Read.Lex``, base) skips surrounding white
    space and any number of balanced parentheses, and reads a decimal,
    ``0x``/``0X`` hexadecimal or ``0o``/``0O`` octal literal; an exponent, a
    fraction, a sign other than ``-`` or digit separators fail. The
    ``Integer`` it reads is narrowed to a 64-bit ``Int`` with ``fromInteger``,
    which wraps around.
    """
    t = text.strip()
    while len(t) >= 2 and t[0] == "(" and t[-1] == ")":
        t = t[1:-1].strip()
    if not _INT_LITERAL.fullmatch(t):
        return None
    if t[:2] in ("0x", "0X"):
        v = int(t[2:], 16)
    elif t[:2] in ("0o", "0O"):
        v = int(t[2:], 8)
    else:
        v = int(t, 10)
    return ((v + (1 << 63)) % (1 << 64)) - (1 << 63)


def parse_fd(file: FsPath) -> FileId | None:
    """The file id in the last name of ``file``: the text before its first
    ``.``, after the last ``-`` of that, read as an ``Int``. So
    ``blocks-42.dat`` is 42, and so are ``x-42.dat`` and ``42.dat``.

    Haskell: ``parseFd`` (Util.hs:45-56).
    """
    names = file.fs_path_to_list
    if not names:
        return None
    stem = names[-1].split(".", 1)[0]
    return read_maybe_int(stem.rsplit("-", 1)[-1])


def parse_all_fds(paths: Iterable[FsPath]) -> tuple[list[tuple[FileId, FsPath]], list[FsPath]]:
    """The paths with a file id, sorted on it (stable: paths with the same id
    stay in input order), and the paths without one, in input order.

    Haskell: ``parseAllFds`` (Util.hs:58-67).
    """
    parsed: list[tuple[FileId, FsPath]] = []
    not_parsed: list[FsPath] = []
    for p in paths:
        fid = parse_fd(p)
        if fid is None:
            not_parsed.append(p)
        else:
            parsed.append((fid, p))
    parsed.sort(key=lambda fp: fp[0])
    return parsed, not_parsed


def find_last_fd(paths: Iterable[FsPath]) -> tuple[FileId | None, list[FsPath]]:
    """The highest file id, and the paths without one.

    Haskell: ``findLastFd`` (Util.hs:69-71).
    """
    parsed, not_parsed = parse_all_fds(paths)
    return (parsed[-1][0] if parsed else None), not_parsed


def file_path(fd: FileId) -> FsPath:
    """``blocks-<fd>.dat``. Haskell: ``filePath`` (Util.hs:73-74)."""
    return mk_fs_path([f"blocks-{fd}.dat"])


# ---------------------------------------------------------------------------
# Exception handling (Util.hs:76-101)
# ---------------------------------------------------------------------------


@contextmanager
def wrap_fs_error() -> Iterator[None]:
    """Re-raise an :class:`~vibe.cardano.storage.fs.api.FsError` as
    :class:`~vibe.cardano.storage.volatile_db.api.FileSystemError`.

    Haskell: ``wrapFsError`` (Util.hs:80-86); ``tryVolatileDB``
    (Util.hs:88-101) is this plus ``try``, written as ``except
    VolatileDBError`` at the call site.
    """
    try:
        yield
    except FsError as e:
        raise FileSystemError(e) from e


# ---------------------------------------------------------------------------
# Map of Set utilities (Util.hs:103-137)
# ---------------------------------------------------------------------------


def insert_map_set[K, V](k: K, v: V, m: MutableMapping[K, frozenset[V]]) -> None:
    """Add ``v`` to the set at ``k`` (in place on ``m``; the sets are
    immutable, so a reader holding the old set never sees it change).

    Haskell: ``insertMapSet`` (Util.hs:107-119).
    """
    old = m.get(k)
    m[k] = frozenset((v,)) if old is None else old | {v}


def delete_map_set[K, V](k: K, v: V, m: MutableMapping[K, frozenset[V]]) -> None:
    """Remove ``v`` from the set at ``k``, dropping ``k`` when the set becomes
    empty (in place on ``m``).

    Haskell: ``deleteMapSet`` (Util.hs:121-137).
    """
    old = m.get(k)
    if old is None:
        return
    new = old - {v}
    if new:
        m[k] = new
    else:
        del m[k]
