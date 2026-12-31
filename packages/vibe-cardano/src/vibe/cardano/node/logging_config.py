"""Logging configuration for vibe-node.

Supports two formats:
- text (default): human-readable ``%(asctime)s %(name)s %(levelname)s %(message)s``
- json: structured JSON, one object per line, for log aggregation pipelines

Set via ``VIBE_LOG_FORMAT=json`` environment variable.

The handlers' I/O locks are masked against ``throwTo`` (M7.7.12f survey row 5,
decision D4 (a)): see :class:`MaskedHandlerLock`.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from typing import Any

from vibe.core.resource_registry import MaskedLock, masked


class JsonFormatter(logging.Formatter):
    """Format log records as single-line JSON objects.

    Output fields: timestamp, level, logger, message, plus any ``extra``
    fields passed via the record's ``__dict__``.
    """

    # Fields that are part of the standard LogRecord — not user extras
    _BUILTIN_ATTRS = frozenset(
        {
            "args",
            "created",
            "exc_info",
            "exc_text",
            "filename",
            "funcName",
            "levelname",
            "levelno",
            "lineno",
            "message",
            "module",
            "msecs",
            "msg",
            "name",
            "pathname",
            "process",
            "processName",
            "relativeCreated",
            "stack_info",
            "thread",
            "threadName",
            "taskName",
        }
    )

    def format(self, record: logging.LogRecord) -> str:
        record.message = record.getMessage()

        obj: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.message,
        }

        # Merge extra fields
        for key, value in record.__dict__.items():
            if key not in self._BUILTIN_ATTRS and not key.startswith("_"):
                obj[key] = value

        if record.exc_info and record.exc_info[1] is not None:
            obj["exception"] = self.formatException(record.exc_info)

        return json.dumps(obj, default=str)


class MaskedHandlerLock(MaskedLock):
    """A logging handler's I/O lock whose acquire and release are masked: ``withMVar`` for logging.

    ``logging.Handler`` serialises its output with a bare ``threading.RLock``
    (``Handler.handle``'s ``with self.lock``, ``flush``, ``close``,
    ``setStream``'s ``acquire``). An asynchronous exception from
    ``vibe.core.resource_registry`` (a cancel, a linked failure, the relayed
    ``SIGTERM``) that is pending while a thread blocks in that acquire lands
    right after it returns, before the ``with`` body, so the lock stays owned
    by a thread that then ends: every later log line through the handler
    blocks, main's ``ClosedDB`` trace and ``logging.shutdown()`` included, and
    the process hangs at exit (M7.7.12f survey row 5: ``addBlockRunner`` logs
    ``AddedToCurrentChain`` and is cancelled at every shutdown; the handler's
    lock was left owned by a dead thread at trial 49).

    This is :class:`~vibe.core.resource_registry.MaskedLock` (re-entrant,
    since ``setStream`` and ``close`` call ``flush`` with the lock held) with
    the two methods ``logging`` calls beyond the ``with`` statement,
    :meth:`acquire` and ``release`` (one C call), plus ``_at_fork_reinit`` for
    ``logging`` 's fork handler (D4 (a), Elder 2026-12-30). The acquire runs
    masked and its wait is not interruptible (vibe-only, unlike
    ``MaskedLock`` 's ``with`` entry): a throw that arrives while it waits is
    raised once the lock is taken, and the lock is released first. So a log
    line inside a masked section (a ``general_bracket`` release, the
    registry's close) never raises a deferred throw and cuts that section
    short; a thread waiting for the lock is no harder to cancel than with the
    bare ``RLock``, whose C wait a throw cannot interrupt either, and the
    holder holds it only for one ``emit``. ``emit`` runs in the caller's
    masking state, so a cancel still interrupts a write to a stalled pipe.
    Third-party handlers and ``logging`` 's module lock stay bare
    (module-level, taken mostly at import time).

    Haskell: trace output is written through GHC ``Handle`` operations,
    whose ``withHandle_`` takes and puts the handle's ``MVar`` under
    ``mask`` (GHC base ``GHC.IO.Handle.Internals``, not vendored).
    """

    __slots__ = ()

    def __init__(self) -> None:
        super().__init__(reentrant=True)

    def __enter__(self) -> MaskedHandlerLock:
        """Take the lock masked, waiting uninterruptibly; raise a throw that came meanwhile, released."""
        taken = False
        try:
            with masked():
                taken = self._lock.acquire()
        except BaseException:
            # The throw that arrived during the wait, raised as the mask ends: no
            # eval-breaker point before the release (one C call).
            if taken:
                self._lock.release()
            raise
        return self

    def acquire(self) -> bool:
        """``logging.Handler.acquire``: as the ``with`` entry (masked, a throw raised released)."""
        self.__enter__()
        return True

    def _at_fork_reinit(self) -> None:
        """``logging`` 's fork handler: a fresh lock in the child (``Handler._at_fork_reinit``)."""
        self._lock._at_fork_reinit()  # type: ignore[union-attr]


class _MaskedLockHandler(logging.Handler):
    """Mix-in: the handler's I/O lock is a :class:`MaskedHandlerLock`."""

    def createLock(self) -> None:  # noqa: N802 - logging's name
        super().createLock()  # registers the handler for logging's fork re-init
        self.lock = MaskedHandlerLock()  # type: ignore[assignment]


class MaskedStreamHandler(_MaskedLockHandler, logging.StreamHandler):  # type: ignore[type-arg]
    """``logging.StreamHandler`` with a :class:`MaskedHandlerLock`."""


class MaskedFileHandler(_MaskedLockHandler, logging.FileHandler):
    """``logging.FileHandler`` with a :class:`MaskedHandlerLock`."""


def configure_logging(
    *,
    level: int = logging.INFO,
    fmt: str | None = None,
    error_log_path: str | None = None,
) -> None:
    """Configure the root logger for vibe-node.

    Parameters
    ----------
    level:
        Logging level (default ``INFO``).
    fmt:
        Override format. If ``None``, reads ``VIBE_LOG_FORMAT`` env var.
        ``"json"`` → :class:`JsonFormatter`, anything else → text format.
    error_log_path:
        If set, write ERROR+ messages to this file. If ``None``, reads
        ``VIBE_ERROR_LOG`` env var. Enables post-run debugging without
        wading through INFO noise.
    """
    log_format = fmt or os.environ.get("VIBE_LOG_FORMAT", "text")

    handler = MaskedStreamHandler()

    if log_format == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))

    root = logging.getLogger()
    root.setLevel(level)
    # Remove existing handlers to avoid duplicates
    root.handlers.clear()
    root.addHandler(handler)

    # Optional error-only file handler for debugging
    error_path = error_log_path or os.environ.get("VIBE_ERROR_LOG")
    if error_path:
        error_handler = MaskedFileHandler(error_path, mode="a")
        error_handler.setLevel(logging.ERROR)
        error_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(name)s %(levelname)s %(message)s\n  %(pathname)s:%(lineno)d\n"
            )
        )
        root.addHandler(error_handler)
