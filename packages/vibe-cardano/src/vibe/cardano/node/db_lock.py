"""Database lock: one process per database directory.

Mirrors ``Ouroboros.Consensus.Node.DbLock``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/DbLock.hs, cited as
``DbLock.hs``). Signatures from the M7.2.0 contract; M7.2.8 implements them
and checks that the lock excludes a Haskell node on the same directory.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import FsPath, MountPoint

__all__ = ["DB_LOCK_FS_PATH", "DB_LOCK_TIMEOUT", "DbLocked", "with_lock_db", "with_lock_db_"]

DB_LOCK_FS_PATH = FsPath(("lock",))
"""The lock file, ``<db>/lock``. Haskell: ``dbLockFsPath`` (DbLock.hs:36-38)."""

DB_LOCK_TIMEOUT: float = 2.0
"""Seconds to wait for the lock. Haskell: ``dbLockTimeout`` (DbLock.hs:40-42)."""


@dataclass(eq=False)
class DbLocked(Exception):
    """Another process holds the lock on ``path``.

    Haskell: ``DbLocked`` (DbLock.hs:93-98).
    """

    path: str

    def __post_init__(self) -> None:
        Exception.__init__(
            self, f'The db is used by another process. File "{self.path}" is locked'
        )


@contextmanager
def with_lock_db(mount_point: MountPoint) -> Iterator[None]:
    """Hold ``<db>/lock`` for the body; raise :class:`DbLocked` after
    :data:`DB_LOCK_TIMEOUT`.

    Haskell: ``withLockDB`` (DbLock.hs:28-34).
    """
    raise NotImplementedError("M7.2.8 implements with_lock_db")
    yield  # pragma: no cover


@contextmanager
def with_lock_db_(mount_point: MountPoint, lock_fs_path: FsPath, timeout: float) -> Iterator[None]:
    """:func:`with_lock_db` with an explicit lock file and timeout.

    Haskell: ``withLockDB_`` (DbLock.hs:51-91).
    """
    raise NotImplementedError("M7.2.8 implements with_lock_db_")
    yield  # pragma: no cover
