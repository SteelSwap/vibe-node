"""File naming and small helpers of the ImmutableDB implementation.

Mirrors ``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Util``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Storage/ImmutableDB/Impl/Util.hs, pin
``release-ouroboros-consensus-5.5.0.0``, cited as ``Util.hs``).

Every chunk ``n`` has three files in the ImmutableDB directory, named with
the chunk number left-padded with zeros to at least five digits:
``00042.chunk`` (the blocks), ``00042.primary`` and ``00042.secondary``.

``runGet``/``runGetWithUnconsumed`` (Util.hs:135-170) are the binary
decoders' error wrappers; the codecs in :mod:`.primary` and
:mod:`.secondary` raise :class:`~.api.InvalidFileError` themselves.
``tryImmutableDB`` (Util.hs:120-133) is the ``try`` around
:func:`wrap_fs_error` in the state accessors of :mod:`.state`. ``Two``
(Util.hs:51-54) is a Haskell ``Traversable`` helper with no use in Python.
"""

from __future__ import annotations

from collections.abc import Buffer, Iterator
from contextlib import contextmanager

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.fs.api import FsError, FsPath, HasFS, fs_path_from_list, mk_fs_path
from vibe.cardano.storage.immutable_db.api import ChecksumMismatchError, FileSystemError
from vibe.cardano.storage.immutable_db.chunks import ChunkNo

__all__ = [
    "byte_view",
    "check_checksum",
    "db_files_on_disk",
    "fs_path_chunk_file",
    "fs_path_primary_index_file",
    "fs_path_secondary_index_file",
    "parse_db_file",
    "remove_files_starting_from",
    "render_file",
    "wrap_fs_error",
]


def render_file(file_type: str, chunk: ChunkNo) -> FsPath:
    """``NNNNN.<file_type>``: the chunk number padded to five digits.

    Haskell: ``renderFile`` (Util.hs:65-69).
    """
    return fs_path_from_list([f"{chunk:05d}.{file_type}"])


def fs_path_chunk_file(chunk: ChunkNo) -> FsPath:
    """Haskell: ``fsPathChunkFile = renderFile "chunk"`` (Util.hs:56-57)."""
    return render_file("chunk", chunk)


def fs_path_primary_index_file(chunk: ChunkNo) -> FsPath:
    """Haskell: ``fsPathPrimaryIndexFile = renderFile "primary"`` (Util.hs:59-60)."""
    return render_file("primary", chunk)


def fs_path_secondary_index_file(chunk: ChunkNo) -> FsPath:
    """Haskell: ``fsPathSecondaryIndexFile = renderFile "secondary"`` (Util.hs:62-63)."""
    return render_file("secondary", chunk)


def parse_db_file(name: str) -> tuple[str, ChunkNo] | None:
    """``"00012.primary"`` -> ``("primary", 12)``; ``None`` unless the name is
    exactly ``<number>.<ext>``.

    Haskell: ``parseDBFile`` (Util.hs:71-81): split on ``.`` into exactly two
    parts and ``readMaybe`` the first as a ``Word64`` (which wraps modulo
    2^64). Only decimal digits are accepted here; GHC's ``Read`` would also
    take surrounding spaces, a sign and ``0x``/``0o`` literals, names no
    ImmutableDB ever writes.
    """
    parts = name.split(".")
    if len(parts) != 2:
        return None
    number, ext = parts
    if not number.isascii() or not number.isdigit():
        return None
    return ext, int(number) % (1 << 64)


def db_files_on_disk(
    files: frozenset[str] | set[str],
) -> tuple[frozenset[ChunkNo], frozenset[ChunkNo], frozenset[ChunkNo]]:
    """The chunk numbers that have a chunk, a primary and a secondary file;
    other names are ignored.

    Haskell: ``dbFilesOnDisk`` (Util.hs:83-93).
    """
    found: dict[str, set[ChunkNo]] = {"chunk": set(), "primary": set(), "secondary": set()}
    for name in files:
        parsed = parse_db_file(name)
        if parsed is not None and parsed[0] in found:
            found[parsed[0]].add(parsed[1])
    return (
        frozenset(found["chunk"]),
        frozenset(found["primary"]),
        frozenset(found["secondary"]),
    )


def remove_files_starting_from[H](has_fs: HasFS[H], chunk: ChunkNo) -> None:
    """Remove every chunk, primary and secondary file of ``chunk`` and later,
    newest first, chunk files before primary before secondary.

    Haskell: ``removeFilesStartingFrom`` (Util.hs:95-109).
    """
    chunk_files, primary_files, secondary_files = db_files_on_disk(
        has_fs.list_directory(mk_fs_path([]))
    )
    for file_set, path_of in (
        (chunk_files, fs_path_chunk_file),
        (primary_files, fs_path_primary_index_file),
        (secondary_files, fs_path_secondary_index_file),
    ):
        for n in sorted((n for n in file_set if n >= chunk), reverse=True):
            has_fs.remove_file(path_of(n))


@contextmanager
def wrap_fs_error() -> Iterator[None]:
    """Re-raise an :class:`~vibe.cardano.storage.fs.api.FsError` from the
    block as :class:`~.api.FileSystemError`, an
    :class:`~.api.UnexpectedFailure` (the original is the ``__cause__``).

    Haskell: ``wrapFsError`` (Util.hs:111-118).
    """
    try:
        yield
    except FsError as e:
        raise FileSystemError(e) from e


@contextmanager
def byte_view(buf: Buffer) -> Iterator[memoryview]:
    """A byte-format view of ``buf`` for the ``*_in`` index readers of
    :mod:`.primary` and :mod:`.secondary`, released (with the view it is cast
    from) when the block exits, also on an exception. Release any slice of it
    inside the block too.

    A view kept alive by an exception's traceback keeps the buffer exported,
    so ``mmap.close`` fails with ``BufferError`` and hides the real error,
    such as the ``InvalidFileError`` that ``Primary.load``'s caller catches to
    rebuild the index (``Impl/Validation.hs:465-480``, ``tryJust
    isInvalidFileError``). No Haskell counterpart: Haskell decodes index
    bytes read through ``HasFS`` handles with ``runGet`` (Util.hs:135-154).
    """
    with memoryview(buf) as raw, raw.cast("B") as view:
        yield view


def check_checksum(chunk_file: FsPath, point: RealPoint, expected: int, actual: int) -> None:
    """Raise :class:`~.api.ChecksumMismatchError` unless the CRCs match.

    Haskell: ``checkChecksum`` (Util.hs:172-188).
    """
    if expected != actual:
        raise ChecksumMismatchError(point, expected, actual, chunk_file)
