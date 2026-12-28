"""Why the node stopped: the exit reason the clean-shutdown marker depends on.

Mirrors ``Ouroboros.Consensus.Node.Exit``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Exit.hs, cited as
``Exit.hs``). Only ``toExitReason`` is ported: its sole consumer is
``exceptionRequiresRecovery`` (Recovery.hs:66-74). cardano-node takes its exit
status from its top-level handler, not from ``exitReasontoExitFailure``.

Python exception classes stand in for the Haskell ones:

* ``AsyncException`` ``UserInterrupt`` is :class:`KeyboardInterrupt`;
  ``ThreadKilled`` has no counterpart (vibe cancels threads with
  ``AsyncCancelled``, which Haskell also classifies as ``Other``);
* ``ExceptionInLinkedThread`` is
  :class:`vibe.core.resource_registry.ExceptionInLinkedThread`;
* ``ChainDbFailure``, ``VolatileDBError``, ``ImmutableDBError`` and
  ``FsError`` are the storage contract classes.

A plain ``OSError`` is not an ``FsError``: in Haskell every file-system
``IOException`` reaches here wrapped by ``ioHasFS``, and storage code that
goes through ``HasFS`` raises ``FsError`` too.
"""

from __future__ import annotations

import enum

from vibe.cardano.storage.chain_db.api import ChainDbFailure, LgrDbFailure
from vibe.cardano.storage.fs.api import FsError, FsErrorType
from vibe.cardano.storage.immutable_db import api as immutable_db
from vibe.cardano.storage.volatile_db import api as volatile_db
from vibe.core.resource_registry import ExceptionInLinkedThread

from .db_marker import DbMarkerError

__all__ = ["ExitReason", "is_storage_failure", "to_exit_reason"]


class ExitReason(enum.Enum):
    """Haskell: ``ExitReason`` (Exit.hs:65-92)."""

    KILLED = "Killed"
    CONFIGURATION_ERROR = "ConfigurationError"
    WRONG_DATABASE = "WrongDatabase"
    DISK_FULL = "DiskFull"
    INSUFFICIENT_PERMISSIONS = "InsufficientPermissions"
    NO_NETWORK = "NoNetwork"
    DATABASE_CORRUPTION = "DatabaseCorruption"
    OTHER = "Other"


def _fs_error(error: BaseException) -> ExitReason:
    """``fsError`` (Exit.hs:140-144)."""
    match getattr(error, "fs_error_type", None):
        case FsErrorType.FS_DEVICE_FULL:
            return ExitReason.DISK_FULL
        case FsErrorType.FS_INSUFFICIENT_PERMISSIONS:
            return ExitReason.INSUFFICIENT_PERMISSIONS
        case _:
            return ExitReason.DATABASE_CORRUPTION


def to_exit_reason(error: BaseException) -> ExitReason:
    """The :class:`ExitReason` for ``error``; ``Other`` by default.

    Haskell: ``toExitReason`` (Exit.hs:96-139).
    """
    if isinstance(error, KeyboardInterrupt):
        return ExitReason.KILLED
    if isinstance(error, ExceptionInLinkedThread):
        return to_exit_reason(error.exception)
    if isinstance(error, DbMarkerError):
        return ExitReason.WRONG_DATABASE
    if isinstance(error, ChainDbFailure):
        if isinstance(error, LgrDbFailure):
            return _fs_error(error.fs_error)
        return ExitReason.DATABASE_CORRUPTION
    if isinstance(error, volatile_db.VolatileDBError):
        if isinstance(error, volatile_db.FileSystemError):
            return _fs_error(error.fs_error)
        if isinstance(error, volatile_db.UnexpectedFailure):
            return ExitReason.DATABASE_CORRUPTION
        return ExitReason.OTHER
    if isinstance(error, immutable_db.ImmutableDBError):
        if isinstance(error, immutable_db.FileSystemError):
            return _fs_error(error.fs_error)
        if isinstance(error, immutable_db.UnexpectedFailure):
            return ExitReason.DATABASE_CORRUPTION
        return ExitReason.OTHER
    if isinstance(error, FsError):
        return _fs_error(error)
    return ExitReason.OTHER


_STORAGE_EXIT_REASONS = frozenset(
    {
        ExitReason.DATABASE_CORRUPTION,
        ExitReason.DISK_FULL,
        ExitReason.INSUFFICIENT_PERMISSIONS,
    }
)


def is_storage_failure(error: BaseException) -> bool:
    """Whether ``error`` is a storage failure: one the legacy catch-alls must let out.

    No Haskell counterpart: Haskell's ChainDB runners (``addBlockRunner``,
    ``copyToImmutableDB``, ``snapshotRunner``, Storage/ChainDB/Impl/
    Background.hs:161-210, 365-394, 670-719) catch nothing, so every failure
    ends the node. The legacy stand-ins for those runners still catch
    everything else (gap entry "Storage — the legacy block processor catches
    every non-storage exception"); this predicate narrows them, and goes
    with them in M7.6.9.

    True for an error ``toExitReason`` classifies as ``DatabaseCorruption``,
    ``DiskFull`` or ``InsufficientPermissions`` (the storage contract
    classes, also inside ``ExceptionInLinkedThread``), and for a plain
    ``OSError``: the ImmutableDB and VolatileDB ports go through ``HasFS``
    and raise ``FsError`` (M7.2.7, M7.2.6), but legacy code next to them
    still does raw file I/O (the Praos nonce cache,
    ``PraosState.save``), and in Haskell
    every such ``IOException`` reaches here as an ``FsError`` (``ioHasFS``),
    which ends the node. Such an ``OSError`` is still ``Other`` to
    :func:`to_exit_reason` (gap entry "``ExitReason`` classifies only the
    contract storage errors").
    """
    return isinstance(error, OSError) or to_exit_reason(error) in _STORAGE_EXIT_REASONS
