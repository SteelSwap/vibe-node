"""Database marker: refuse to open a directory that belongs to another network.

Mirrors ``Ouroboros.Consensus.Node.DbMarker``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/DbMarker.hs, cited as
``DbMarker.hs``). The marker is the file ``protocolMagicId`` in the database
root holding the network magic in decimal ASCII, with no newline: ``2`` for
preview, ``764824073`` for mainnet. A Haskell node and vibe-node write the same
bytes, so either can open a directory the other created.

Two deliberate differences, both for power-loss recovery (M7.2.8c,
VNODE-808); no peer can see the marker:

* vibe fsyncs a marker it creates, then the database root, before it returns.
  Haskell never does, so a power cut in the seconds after a node's first
  start can leave an empty ``protocolMagicId``, which both nodes then refuse
  on every restart (``CorruptDbMarker``).
* A marker that is the root's only entry and holds a proper prefix of the
  expected contents (the empty file included) is what a cut inside that
  creation leaves, so vibe removes it and creates it again; Haskell returns
  ``CorruptDbMarker`` (or ``NetworkMagicMismatch`` for a prefix that parses).

Every other case is Haskell's ``checkDbMarker``. ``docs/specs/gaps/storage.md``,
"the DB marker is fsynced when it is created".
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import (
    AllowExisting,
    AppendMode,
    FsError,
    FsPath,
    Handle,
    HasBlockIO,
    HasFS,
    MountPoint,
    ReadMode,
    fs_path_from_list,
    fs_to_file_path,
    mk_fs_path,
)

__all__ = [
    "DB_MARKER_FILE",
    "CorruptDbMarker",
    "DbMarkerError",
    "NetworkMagicMismatch",
    "NoDbMarkerAndNotEmpty",
    "check_db_marker",
    "db_marker_contents",
    "db_marker_parse",
]

logger = logging.getLogger(__name__)

DB_MARKER_FILE = "protocolMagicId"
"""The marker file name. Haskell: ``dbMarkerFile`` (DbMarker.hs:159-162)."""


class DbMarkerError(Exception):
    """Haskell: ``DbMarkerError`` (DbMarker.hs:116-153)."""


@dataclass(eq=False)
class NetworkMagicMismatch(DbMarkerError):
    """The marker holds another network's magic (DbMarker.hs:120-126).

    The message is Haskell's ``displayException`` (DbMarker.hs:143-149), where
    ``show`` of a ``NetworkMagic`` is ``NetworkMagic 2`` (``Show`` via
    ``Quiet``, vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/
    Network/Magic.hs:16-18).
    """

    path: str
    actual: int
    expected: int

    def __post_init__(self) -> None:
        DbMarkerError.__init__(
            self,
            f'Wrong NetworkMagic in "{self.path}": NetworkMagic {self.actual}, '
            f"but expected: NetworkMagic {self.expected}",
        )


@dataclass(eq=False)
class NoDbMarkerAndNotEmpty(DbMarkerError):
    """No marker, but the directory is not empty (DbMarker.hs:131-133)."""

    path: str

    def __post_init__(self) -> None:
        DbMarkerError.__init__(self, f'Missing "{self.path}" but the folder was not empty')


@dataclass(eq=False)
class CorruptDbMarker(DbMarkerError):
    """The marker could not be read or parsed (DbMarker.hs:136-138)."""

    path: str

    def __post_init__(self) -> None:
        DbMarkerError.__init__(self, f'Corrupt or unreadable "{self.path}"')


def check_db_marker[H](
    has_fs: HasFS[H],
    mount_point: MountPoint,
    network_magic: int,
    has_block_io: HasBlockIO[H],
) -> DbMarkerError | None:
    """Check (or create, in an empty directory) the marker; ``None`` if it is fine.

    * marker present: its magic must equal ``network_magic``, else
      :class:`NetworkMagicMismatch`; unreadable or unparsable contents give
      :class:`CorruptDbMarker`;
    * no marker: the root is created if missing (not its parents); if it is
      then empty the marker is written (``AppendMode MustBeNew``), otherwise
      :class:`NoDbMarkerAndNotEmpty`.

    ``has_block_io`` makes a new marker durable: its handle is synchronised
    before it is closed, then the root directory, so that once this returns a
    power cut leaves the marker with its contents. Haskell has no such step
    and no such argument.

    A cut during the creation itself (from the open until the file's
    synchronisation returns) can leave the marker with fewer bytes than
    ``dbMarkerContents``, empty included, where the file system keeps the new
    entry. Nothing else is in the root then: the marker is the first entry a
    start creates (``lock`` and the ChainDB come after this returns). So a
    marker that is the root's only entry and holds a proper prefix of the
    expected contents is treated as absent: it is removed, the root is
    synchronised, and the marker is created again as above. Haskell returns
    ``CorruptDbMarker`` there (``NetworkMagicMismatch`` for a non-empty
    prefix, which parses). A marker with any other entry beside it, or with
    any other contents, gets Haskell's answer.

    File-system errors propagate as ``FsError``, as in Haskell.

    Haskell: ``checkDbMarker`` (DbMarker.hs:65-110), which returns ``Either``.
    """
    root = mk_fs_path([])
    p_file = fs_path_from_list([DB_MARKER_FILE])
    full_path = fs_to_file_path(mount_point, p_file)
    expected = db_marker_contents(network_magic)
    if has_fs.does_file_exist(p_file):
        contents = _read_network_magic_file(has_fs, p_file)
        if not _is_cut_creation(has_fs, root, contents, expected):
            actual = db_marker_parse(full_path, contents)
            if isinstance(actual, DbMarkerError):
                return actual
            if actual != network_magic:
                return NetworkMagicMismatch(full_path, actual, network_magic)
            return None
        # vibe-only (VNODE-808): the remains of a creation a power cut
        # interrupted. Its removal is made durable before the new creation,
        # so a cut from here on leaves either this marker, an empty root, or
        # the new marker's own creation window again.
        logger.warning(
            "%s holds %r, a proper prefix of %r, and is the only entry of the database "
            "root: a creation cut short by a power loss; writing it again",
            full_path,
            contents,
            expected,
        )
        has_fs.remove_file(p_file)
        has_block_io.synchronise_directory(root)
    has_fs.create_directory_if_missing(False, root)
    if has_fs.list_directory(root):
        return NoDbMarkerAndNotEmpty(full_path)
    # createNetworkMagicFile (DbMarker.hs:104-110)
    h = has_fs.h_open(p_file, AppendMode(AllowExisting.MUST_BE_NEW))
    try:
        _put_all(has_fs, h, expected)
        # vibe-only (VNODE-808): the contents reach the device before the
        # file's directory entry is made durable, so no cut can leave the
        # entry with fewer bytes than ``dbMarkerContents``.
        has_block_io.h_synchronise(h)
    finally:
        has_fs.h_close(h)
    has_block_io.synchronise_directory(root)
    return None


def _read_network_magic_file[H](has_fs: HasFS[H], p_file: FsPath) -> bytes:
    """``readNetworkMagicFile`` (DbMarker.hs:98-102): ``withFile`` + ``hGetAll``.

    Returns the bytes; the caller parses them (``dbMarkerParse``), after the
    vibe-only check for a cut creation.
    """
    h = has_fs.h_open(p_file, ReadMode())
    try:
        parts: list[bytes] = []
        while chunk := has_fs.h_get_some(h, 64 * 1024):  # hGetAll's bufferSize
            parts.append(chunk)
    finally:
        has_fs.h_close(h)
    return b"".join(parts)


def _is_cut_creation[H](has_fs: HasFS[H], root: FsPath, contents: bytes, expected: bytes) -> bool:
    """Is the marker what a power cut inside its own creation leaves? (vibe-only)

    True when ``contents`` is a proper prefix of ``expected`` (the empty file
    included) and the marker is the only entry of the root. No Haskell
    counterpart: ``checkDbMarker`` parses whatever it reads. See
    ``docs/specs/gaps/storage.md``, "the DB marker is fsynced when it is
    created".

    A root that cannot be listed is not shown to be lone, so the answer is
    ``False`` and the caller gives Haskell's answer, which never lists the
    root when a marker exists: the listing must not turn Haskell's
    ``DbMarkerError`` into an ``FsError``.
    """
    if len(contents) >= len(expected) or not expected.startswith(contents):
        return False
    try:
        entries = has_fs.list_directory(root)
    except FsError:
        return False
    return entries == frozenset({DB_MARKER_FILE})


def _put_all[H](has_fs: HasFS[H], h: Handle[H], data: bytes) -> None:
    """``hPutAll``: loop over ``hPutSome`` until every byte is written."""
    view = memoryview(data)
    while view:
        view = view[has_fs.h_put_some(h, bytes(view)) :]


def db_marker_contents(network_magic: int) -> bytes:
    """The magic as decimal ASCII, no newline (``BS.Char8.pack (show nm)``).

    The magic is a ``Word32``; anything outside ``0 .. 2**32-1`` is refused
    here rather than written.

    Haskell: ``dbMarkerContents`` (DbMarker.hs:171-173).
    """
    if not 0 <= network_magic < 2**32:
        raise ValueError(f"network magic {network_magic} is not a Word32")
    return str(network_magic).encode("ascii")


# Haskell ``isSpace`` on the Latin-1 characters ``BS.Char8.unpack`` yields:
# ' ', '\t' .. '\r' and '\xa0' (GHC.Unicode.isSpace).
_HS_SPACE = " \t\n\r\f\v\xa0"
_HS_INTEGER = re.compile(r"0[xX][0-9a-fA-F]+|0[oO][0-7]+|[0-9]+")


def db_marker_parse(path: str, contents: bytes) -> int | DbMarkerError:
    """Inverse of :func:`db_marker_contents`, accepting what Haskell's parser accepts.

    Haskell parses with ``readMaybe (BS.Char8.unpack bs) :: Maybe Word32``
    (DbMarker.hs:178-186). Ported from GHC's ``Read`` for ``Word32`` (via
    ``Int``, ``GHC.Read.readNumber`` and ``Text.Read.Lex``): surrounding
    white space and parentheses are allowed, as is a ``-`` sign; the number
    is decimal, ``0x`` hex or ``0o`` octal with no fraction or exponent; the
    value wraps modulo ``2**32``. Everything else, including an empty file,
    is :class:`CorruptDbMarker`.
    """
    text = contents.decode("latin-1").strip(_HS_SPACE)
    depth = 0
    while text.startswith("("):
        text = text[1:].lstrip(_HS_SPACE)
        depth += 1
    for _ in range(depth):
        if not text.endswith(")"):
            return CorruptDbMarker(path)
        text = text[:-1].rstrip(_HS_SPACE)
    negative = text.startswith("-")
    if negative:
        text = text[1:].lstrip(_HS_SPACE)
    if not _HS_INTEGER.fullmatch(text):
        return CorruptDbMarker(path)
    value = int(text, 0) if text[1:2] in ("x", "X", "o", "O") else int(text)
    return (-value if negative else value) % 2**32
