"""The node's resource statistics and their tracer (``Cardano.Node.Tracing.Tracers.Resources``).

cardano-node 11.2.4 reads its own resource statistics every second and traces
them: as the ``Resources`` trace message and as metrics, ``Mem.resident``
among them, the kernel-reported **current** resident set size. This module
ports the part vibe-node can report, the RSS, for acceptance criterion 6
(average memory against the Haskell node).

Haskell sources (read with ``git -C <cardano-node repo> show <commit>:<path>``):

* ``Resources.hs`` = ``cardano-node/src/Cardano/Node/Tracing/Tracers/Resources.hs``
  at the cardano-node pin ``20629111``: ``startResourceTracer`` (lines 19-37).
* ``API.hs`` = ``cardano-node/src/Cardano/Node/Tracing/API.hs`` at the pin:
  the call ``startResourceTracer (resourcesTracer tracers) (fromMaybe 1000
  (tcResourceFrequency trConfig))`` (lines 107-109).
* trace-resources 0.2.4, the version 11.2.4 builds with, at cardano-node
  commit ``ca412103`` (the package is no longer in the pin's tree):
  ``src/Cardano/Logging/Resources.hs`` (``readResourceStats``, the per-OS
  dispatch, lines 11-23), ``src/Cardano/Logging/Resources/Linux.hs``
  (``readResourceStatsInternal`` 105-135, ``readProcList`` 137-147,
  ``readMaybeText`` 149-153) and ``src/Cardano/Logging/Resources/Types.hs``
  (``Resources``, ``asMetrics`` with ``IntM "Mem.resident" (rRSS rs)`` at
  line 130, its help text at line 155).

What is ported and what is not (gap entry "Observability — the Resources
tracer reports RSS only, and nothing off Linux", ``docs/specs/gap-analysis.md``):

* **Linux**: exactly Haskell's reader. ``/proc/self/stat`` is split into words,
  each word read as a leading decimal (0 if it has none), and ``rRSS`` is word
  23 (field 24, ``rss`` in pages) times a fixed 4096, the multiplier the
  Haskell source marks ``TODO: this is really PAGE_SIZE``. On a 4 KiB-page
  host that is the kernel's ``VmRSS`` up to the per-CPU counter error
  ``/proc/self/stat`` carries and ``/proc/self/status`` does not (newer kernels
  sum the per-CPU parts for ``VmRSS`` only; ``tests/node/linux_rss_check.py``).
* **Other platforms**: no reader; :func:`read_resource_stats` returns ``None``
  (Haskell's ``Nothing``), so the tracer traces nothing. Haskell reads the RSS
  on macOS through ``task_info`` and on Windows through the process memory
  counters; vibe-node has no binding for either (psutil is not a dependency),
  and the node is evaluated on Linux.
* Only ``rRSS`` is carried, as the ``Mem.resident`` metric. The other fourteen ``Resources`` fields are GHC
  runtime figures or kernel CPU, I/O and thread counters that no consumer of
  vibe-node reads yet.

Standard library only and Python 3.11 compatible at import time (the registry
is imported for typing only), so ``tests/node/linux_rss_check.py`` can run it
in any Linux container.
"""

from __future__ import annotations

import os
import re
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.core.resource_registry import ResourceRegistry

__all__ = [
    "DEFAULT_RESOURCE_FREQUENCY_MS",
    "RESOURCE_TRACER_LABEL",
    "ResourceStats",
    "metrics_tracer",
    "read_resource_stats",
    "start_resource_tracer",
]

DEFAULT_RESOURCE_FREQUENCY_MS = 1000
"""``fromMaybe 1000 (tcResourceFrequency trConfig)`` (API.hs:107-109): the delay, in ms."""

RESOURCE_TRACER_LABEL = "Resource Stats Tracer"
"""The tracer thread's label, ``labelThread "Resource Stats Tracer"`` (Resources.hs:32)."""

_PROC_SELF_STAT = "/proc/self/stat"
_WORD64 = (1 << 64) - 1
_PAGE = 4096  # Linux.hs:130, "rss * 4096 -- TODO:  this is really PAGE_SIZE."
_STAT_RSS = 23  # Linux.hs:118, the fourth word of 20-29
_STAT_MIN_WORDS = 42  # Linux.hs:116-120, words 0..41 must exist (rCentiBlkIO is 41)
_DECIMAL = re.compile(r"[0-9]+")  # Data.Text.Read.decimal: one or more ASCII digits
_CANCEL_SLICE_S = 0.05


@dataclass(frozen=True, slots=True)
class ResourceStats:
    """``ResourceStats = Resources Word64`` (Types.hs:21-43), the RSS field only.

    ``rss`` is ``rRSS``, in bytes, reported as the ``Mem.resident`` metric
    (Types.hs:130) and as ``"RSS"`` in the ``Resources`` trace (Types.hs:112).
    """

    rss: int


def _read_maybe_text(word: str) -> int | None:
    """``readMaybeText`` (Linux.hs:149-153): ``T.decimal``'s leading digits, or Nothing."""
    m = _DECIMAL.match(word)
    return int(m.group()) if m is not None else None


def _read_proc_list(fp: str | os.PathLike[str]) -> list[int]:
    """``readProcList`` (Linux.hs:137-147): the file's words as numbers, 0 where not a number.

    ``getFileStatus`` (a ``stat`` that follows links) raises if the file is
    missing; a file whose owner-read bit is clear gives ``[]`` without being
    read. ``T.words`` splits on white space.
    """
    if os.stat(fp).st_mode & stat.S_IRUSR != stat.S_IRUSR:
        return []
    with open(fp, encoding="utf-8") as f:
        text = f.read()
    return [0 if (v := _read_maybe_text(w)) is None else v for w in text.split()]


def _read_linux(fp: str | os.PathLike[str] = _PROC_SELF_STAT) -> ResourceStats | None:
    """``readResourceStatsInternal`` on Linux (Linux.hs:105-135), RSS only.

    Each word is ``fromIntegral``-ed to ``Word64`` (low 64 bits, line 110), and
    ``rRSS = rss * 4096`` in ``Word64`` (line 130). Fewer than 42 words do not
    match ``mkProcStats``'s pattern: Nothing (line 133). Errors reading the
    file propagate, as in Haskell (a linked tracer thread then ends the node).
    """
    words = _read_proc_list(fp)
    if len(words) < _STAT_MIN_WORDS:
        return None
    rss = words[_STAT_RSS] & _WORD64
    return ResourceStats(rss=(rss * _PAGE) & _WORD64)


def _read_unsupported() -> ResourceStats | None:
    """vibe-only: no reader off Linux (Haskell: Darwin.hsc, Windows.hsc); module docstring."""
    return None


# trace-resources Resources.hs:11-19 picks the reader at compile time by OS.
_PLATFORM_READER: Callable[[], ResourceStats | None] = (
    _read_linux if sys.platform.startswith("linux") else _read_unsupported
)


def read_resource_stats() -> ResourceStats | None:
    """``readResourceStats :: IO (Maybe ResourceStats)`` (trace-resources Resources.hs:22-23)."""
    return _PLATFORM_READER()


def _thread_delay(seconds: float) -> None:
    """``threadDelay``: sleep, in slices so that a cancel lands within one slice.

    A CPython thread cannot be interrupted inside a C ``sleep``, while
    ``threadDelay`` is interruptible; sleeping in short slices gives the
    registry's cancel (``AsyncCancelled``) a bytecode to land on. A delay of
    zero or less returns at once, as ``threadDelay`` does.
    """
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(left, _CANCEL_SLICE_S))


def start_resource_tracer(
    registry: ResourceRegistry,
    tracer: Callable[[ResourceStats], None],
    delay_milliseconds: int,
) -> None:
    """``startResourceTracer tracer delayMilliseconds`` (Resources.hs:19-37).

    A delay of 0 starts nothing (line 23). Otherwise a thread labelled
    :data:`RESOURCE_TRACER_LABEL` runs ``forever $ do { maybeStats <-
    readResourceStats; forM_ maybeStats (traceWith tracer); threadDelay
    (delayMilliseconds * 1000) }`` (lines 30-37): the stats are traced only
    when the read gives some, and the delay follows every read.

    Haskell starts it with ``async`` and ``link``s it to the calling thread
    (lines 25-26), so an exception in it is re-raised in the node's main
    thread. vibe forks it with ``registry.fork_linked_thread``: the same link to
    the registry's owner, and the thread is cancelled when the registry closes
    (in Haskell it runs until the process ends). Callers pass
    :data:`DEFAULT_RESOURCE_FREQUENCY_MS` when the configuration names no
    ``TraceOptionResourceFrequency`` (API.hs:107-109).
    """
    if delay_milliseconds == 0:
        return
    delay_s = delay_milliseconds / 1000

    def resource_thread() -> None:
        while True:
            maybe_stats = read_resource_stats()
            if maybe_stats is not None:
                tracer(maybe_stats)
            _thread_delay(delay_s)

    registry.fork_linked_thread(RESOURCE_TRACER_LABEL, resource_thread)


def metrics_tracer(stats: ResourceStats) -> None:
    """The metrics half of ``resourcesTracer``: ``asMetrics`` (Types.hs:121-130).

    Sets the ``Mem.resident`` metric (:data:`vibe.cardano.node.metrics.MEM_RESIDENT`)
    to ``rRSS``; the endpoint serves the last value set, as the Haskell
    node's metrics store does. The ``Resources`` trace message itself is not
    logged: the official configurations silence it (``Resources: severity
    Silence``, cardano-node configuration/cardano/mainnet-config.json) and
    vibe-node does not port trace severities (gap entry "Observability").
    """
    from vibe.cardano.node.metrics import MEM_RESIDENT

    MEM_RESIDENT.set(stats.rss)
