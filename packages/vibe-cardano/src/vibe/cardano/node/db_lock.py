"""Database lock: one process per database directory.

Mirrors ``Ouroboros.Consensus.Node.DbLock``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/DbLock.hs, cited as
``DbLock.hs``) and ``Ouroboros.Consensus.Util.FileLock.ioFileLock``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Util/FileLock.hs:27-32, cited as ``FileLock.hs``).

**Which lock.** ``ioFileLock`` is ``System.FileLock.lockFile fp Exclusive``
from the ``filelock`` package (0.1.1.9 is the newest release under
cardano-node 11.2.4's Hackage index-state of 2026-09-29; the package is not
vendored, so citations are paths inside its source tarball). On every
non-Windows system its cabal file sets ``-DUSE_FLOCK`` (``filelock.cabal``,
``if os(windows) ... else cpp-options: -DUSE_FLOCK``), and
``System/FileLock/Internal/Flock.hsc:31-96`` opens the file write-only with
``O_CREAT`` (mode ``stdFileMode``) and ``FD_CLOEXEC``, then calls BSD
``flock(fd, LOCK_EX)``, blocking; unlocking closes the descriptor. So the
Haskell lock is ``flock``-style, not ``fcntl``/POSIX record locking, and
:func:`_io_lock_file` makes the same calls (``os.open`` + ``fcntl.flock``):
the two nodes exclude each other on one directory. ``flock`` and ``fcntl``
locks are independent on Linux, which is why ``fcntl.lockf`` would not do.
"""

from __future__ import annotations

import fcntl
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import FsPath, MountPoint, fs_to_file_path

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


def _io_lock_file(path: str) -> Callable[[], None]:
    """``ioFileLock``'s ``lockFile``: block until ``flock(LOCK_EX)`` succeeds.

    Returns the unlock action, which closes the descriptor. Python retries
    ``flock`` on ``EINTR`` itself (PEP 475), as ``Flock.hsc:78-83`` does.

    Haskell: ``ioFileLock`` (FileLock.hs:27-32) over filelock's ``lock``
    (``Flock.hsc:31-36, 50-66``).
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_CLOEXEC, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except BaseException:
        os.close(fd)
        raise
    return lambda: os.close(fd)


@contextmanager
def with_lock_db(mount_point: MountPoint) -> Iterator[None]:
    """Hold ``<db>/lock`` for the body; raise :class:`DbLocked` after
    :data:`DB_LOCK_TIMEOUT`.

    Haskell: ``withLockDB`` (DbLock.hs:28-34).
    """
    with with_lock_db_(mount_point, DB_LOCK_FS_PATH, DB_LOCK_TIMEOUT):
        yield


@contextmanager
def with_lock_db_(mount_point: MountPoint, lock_fs_path: FsPath, timeout: float) -> Iterator[None]:
    """:func:`with_lock_db` with an explicit lock file and timeout.

    The blocking ``flock`` runs on its own thread, labelled ``ChainDB lock``,
    and the caller waits at most ``timeout`` seconds for it. On a timeout
    that thread is left running, as Haskell leaves its ``async``: it will
    take the lock if the other process lets go, but this process is about to
    exit on the :class:`DbLocked` it raised.

    Haskell: ``withLockDB_`` (DbLock.hs:51-91).
    """
    lock_file_path = fs_to_file_path(mount_point, lock_fs_path)
    outcome: list[Callable[[], None] | BaseException] = []
    taken = threading.Event()

    def take_lock() -> None:
        try:
            outcome.append(_io_lock_file(lock_file_path))
        except BaseException as e:  # re-raised in the waiting thread
            outcome.append(e)
        finally:
            taken.set()

    threading.Thread(target=take_lock, name="ChainDB lock", daemon=True).start()
    if not taken.wait(timeout):
        raise DbLocked(lock_file_path)
    result = outcome[0]
    if isinstance(result, BaseException):
        raise result
    try:
        yield
    finally:
        result()
