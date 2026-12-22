"""Clean-shutdown marker: an unclean stop makes the next start validate everything.

Mirrors ``Ouroboros.Consensus.Node.Recovery``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Recovery.hs, cited as
``Recovery.hs``). Signatures from the M7.2.0 contract; M7.2.8 implements them
in the run shell.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import FsPath, HasFS

__all__ = [
    "CLEAN_SHUTDOWN_MARKER_FILE",
    "LastShutDownWasClean",
    "create_clean_shutdown_marker",
    "exception_requires_recovery",
    "has_clean_shutdown_marker",
    "remove_clean_shutdown_marker",
    "run_with_checked_db",
]

CLEAN_SHUTDOWN_MARKER_FILE = FsPath(("clean",))
"""``<db>/clean``. Haskell: ``cleanShutdownMarkerFile`` (Recovery.hs:27-29)."""


@dataclass(frozen=True, slots=True)
class LastShutDownWasClean:
    """Whether the marker was present at start-up. Recovery.hs:31-33."""

    value: bool


def has_clean_shutdown_marker[H](has_fs: HasFS[H]) -> bool:
    """Haskell: ``hasCleanShutdownMarker`` (Recovery.hs:35-40)."""
    raise NotImplementedError("M7.2.8 implements has_clean_shutdown_marker")


def create_clean_shutdown_marker[H](has_fs: HasFS[H]) -> None:
    """Idempotent. Haskell: ``createCleanShutdownMarker`` (Recovery.hs:42-53)."""
    raise NotImplementedError("M7.2.8 implements create_clean_shutdown_marker")


def remove_clean_shutdown_marker[H](has_fs: HasFS[H]) -> None:
    """Raises ``FsResourceDoesNotExist`` if absent. Haskell:
    ``removeCleanShutdownMarker`` (Recovery.hs:55-62).
    """
    raise NotImplementedError("M7.2.8 implements remove_clean_shutdown_marker")


def exception_requires_recovery(error: BaseException) -> bool:
    """Whether ``error`` means database corruption (``ExitReason``
    ``DatabaseCorruption``), so no clean marker may be written.

    Haskell: ``exceptionRequiresRecovery`` (Recovery.hs:64-74).
    """
    raise NotImplementedError("M7.2.8 implements exception_requires_recovery")


def run_with_checked_db[H, DB, A](
    has_fs: HasFS[H],
    body: Callable[[LastShutDownWasClean, Callable[[DB, Callable[[], A]], A]], A],
) -> A:
    """Run ``body`` with the marker managed as Haskell does.

    ``body`` receives whether the last shutdown was clean and a wrapper to
    call once the ChainDB is initialised: the wrapper removes the marker (so
    a SIGKILL is unclean) and writes it again when the node stops with an
    exception that does not require recovery.

    Haskell: ``runWithCheckedDB`` (Recovery.hs:93-143).
    """
    raise NotImplementedError("M7.2.8 implements run_with_checked_db")
