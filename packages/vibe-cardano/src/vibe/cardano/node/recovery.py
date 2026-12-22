"""Clean-shutdown marker: an unclean stop makes the next start validate everything.

Mirrors ``Ouroboros.Consensus.Node.Recovery``
(vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/
ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/Recovery.hs, cited as
``Recovery.hs``). The marker is the empty file ``clean`` in the database
root:

* at start-up, its presence means the last shutdown was clean; if it is
  absent the ChainDB is opened with every chunk and block validated
  (``ensureValidateAll``) and ``TraceLastShutdownUnclean`` is traced;
* once the ChainDB is open it is removed, so a ``kill -9`` or power loss
  leaves no marker;
* it is written again when the node stops with any exception that does not
  mean database corruption (``exceptionRequiresRecovery``): ``SIGTERM``,
  ``SIGINT`` and an ordinary crash in a linked thread all leave it, a
  ``ChainDbFailure`` or a corrupt-file error does not.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from vibe.cardano.storage.fs.api import AllowExisting, FsPath, HasFS, WriteMode

from .exit import ExitReason, to_exit_reason

__all__ = [
    "CLEAN_SHUTDOWN_MARKER_FILE",
    "LastShutDownWasClean",
    "create_clean_shutdown_marker",
    "exception_requires_recovery",
    "has_clean_shutdown_marker",
    "remove_clean_shutdown_marker",
    "run_with_checked_db",
]

logger = logging.getLogger(__name__)

CLEAN_SHUTDOWN_MARKER_FILE = FsPath(("clean",))
"""``<db>/clean``. Haskell: ``cleanShutdownMarkerFile`` (Recovery.hs:27-29)."""


@dataclass(frozen=True, slots=True)
class LastShutDownWasClean:
    """Whether the marker was present at start-up. Recovery.hs:31-33."""

    value: bool


def has_clean_shutdown_marker[H](has_fs: HasFS[H]) -> bool:
    """Haskell: ``hasCleanShutdownMarker`` (Recovery.hs:35-40)."""
    return has_fs.does_file_exist(CLEAN_SHUTDOWN_MARKER_FILE)


def create_clean_shutdown_marker[H](has_fs: HasFS[H]) -> None:
    """Idempotent. Haskell: ``createCleanShutdownMarker`` (Recovery.hs:42-53)."""
    if not has_clean_shutdown_marker(has_fs):
        h = has_fs.h_open(CLEAN_SHUTDOWN_MARKER_FILE, WriteMode(AllowExisting.MUST_BE_NEW))
        has_fs.h_close(h)


def remove_clean_shutdown_marker[H](has_fs: HasFS[H]) -> None:
    """Raises ``FsResourceDoesNotExist`` if absent. Haskell:
    ``removeCleanShutdownMarker`` (Recovery.hs:55-62).
    """
    has_fs.remove_file(CLEAN_SHUTDOWN_MARKER_FILE)


def exception_requires_recovery(error: BaseException) -> bool:
    """Whether ``error`` means database corruption (``ExitReason``
    ``DatabaseCorruption``), so no clean marker may be written.

    Haskell: ``exceptionRequiresRecovery`` (Recovery.hs:64-74).
    """
    return to_exit_reason(error) is ExitReason.DATABASE_CORRUPTION


def _trace_last_shutdown_unclean() -> None:
    logger.warning("TraceLastShutdownUnclean: the ChainDB will be fully validated")


def run_with_checked_db[H, DB, A](
    has_fs: HasFS[H],
    body: Callable[[LastShutDownWasClean, Callable[[DB, Callable[[], A]], A]], A],
    *,
    trace_last_shutdown_unclean: Callable[[], None] = _trace_last_shutdown_unclean,
) -> A:
    """Run ``body`` with the marker managed as Haskell does.

    ``body`` receives whether the last shutdown was clean and a wrapper to
    call once the ChainDB is initialised: the wrapper removes the marker (so
    a SIGKILL is unclean) and writes it again when the node stops with an
    exception that does not require recovery. Like Haskell, the wrapper
    writes nothing when its action returns normally: the node is assumed to
    end only by an exception (Recovery.hs:138-139).

    ``trace_last_shutdown_unclean`` is the ``TraceLastShutdownUnclean``
    event of the ChainDB tracer (logged by default).

    Haskell: ``runWithCheckedDB`` (Recovery.hs:93-143).
    """
    was_clean = has_clean_shutdown_marker(has_fs)
    if not was_clean:
        trace_last_shutdown_unclean()

    def continue_with_clean_chain_db(
        _cdb: DB, run_with_initialized_chain_db: Callable[[], A]
    ) -> A:
        # createMarkerOnCleanShutdown (Recovery.hs:140-143)
        try:
            # The ChainDB is initialised: remove the marker so that a
            # SIGKILL causes an unclean shutdown (Recovery.hs:113-118).
            if was_clean:
                remove_clean_shutdown_marker(has_fs)
            return run_with_initialized_chain_db()
        except BaseException as e:
            if not exception_requires_recovery(e):
                create_clean_shutdown_marker(has_fs)
            raise

    if not was_clean:
        return body(LastShutDownWasClean(False), continue_with_clean_chain_db)
    # removeMarkerOnUncleanShutdown (Recovery.hs:127-133). After a corruption
    # once the ChainDB is open the marker is already gone, so this removal
    # raises FsResourceDoesNotExist in place of the corruption, as in Haskell.
    try:
        return body(LastShutDownWasClean(True), continue_with_clean_chain_db)
    except BaseException as e:
        if exception_requires_recovery(e):
            remove_clean_shutdown_marker(has_fs)
        raise
