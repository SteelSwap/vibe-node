"""Database marker: refuse to open a directory that belongs to another network.

Mirrors ``Ouroboros.Consensus.Node.DbMarker``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/DbMarker.hs, cited as
``DbMarker.hs``). Signatures from the M7.2.0 contract; M7.2.8 implements them
and checks the marker bytes against a file written by the Haskell node.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.storage.fs.api import HasFS, MountPoint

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

DB_MARKER_FILE = "protocolMagicId"
"""The marker file name. Haskell: ``dbMarkerFile`` (DbMarker.hs:159-162)."""


class DbMarkerError(Exception):
    """Haskell: ``DbMarkerError`` (DbMarker.hs:116-153)."""


@dataclass(eq=False)
class NetworkMagicMismatch(DbMarkerError):
    """The marker holds another network's magic (DbMarker.hs:120-126)."""

    path: str
    actual: int
    expected: int

    def __post_init__(self) -> None:
        DbMarkerError.__init__(
            self,
            f'Wrong NetworkMagic in "{self.path}": {self.actual}, but expected: {self.expected}',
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
    has_fs: HasFS[H], mount_point: MountPoint, network_magic: int
) -> DbMarkerError | None:
    """Check (or create, in an empty directory) the marker; ``None`` if it is fine.

    Haskell: ``checkDbMarker`` (DbMarker.hs:65-110), which returns ``Either``.
    """
    raise NotImplementedError("M7.2.8 implements check_db_marker")


def db_marker_contents(network_magic: int) -> bytes:
    """The magic as decimal ASCII. Haskell: ``dbMarkerContents`` (DbMarker.hs:171-173)."""
    raise NotImplementedError("M7.2.8 implements db_marker_contents")


def db_marker_parse(path: str, contents: bytes) -> int | DbMarkerError:
    """Inverse of :func:`db_marker_contents`. Haskell: ``dbMarkerParse`` (DbMarker.hs:178-186)."""
    raise NotImplementedError("M7.2.8 implements db_marker_parse")
