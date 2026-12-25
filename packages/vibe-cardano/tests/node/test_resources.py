"""The resource tracer reports what cardano-node 11.2.4's ``Resources`` tracer reports (m7.2.11a).

Every expectation comes from the Haskell sources, cited per test:

* ``Resources.hs`` = ``cardano-node/src/Cardano/Node/Tracing/Tracers/Resources.hs``
  at the cardano-node pin ``20629111`` (``startResourceTracer``, lines 19-37);
* ``API.hs`` = ``cardano-node/src/Cardano/Node/Tracing/API.hs`` at the pin
  (``fromMaybe 1000 (tcResourceFrequency trConfig)``, lines 107-109);
* ``Linux.hs``, ``Types.hs``, ``Resources/Resources.hs`` and the package's own
  test = trace-resources 0.2.4 at cardano-node commit ``ca412103`` (the source
  the 11.2.4 release notes link; trace-resources is not in the pin's tree):
  ``src/Cardano/Logging/Resources/Linux.hs`` (``readResourceStatsInternal``
  105-135, ``readProcList`` 137-147, ``readMaybeText`` 149-153),
  ``src/Cardano/Logging/Resources/Types.hs`` (``asMetrics``, ``Mem.resident``,
  line 130) and ``test/trace-resources-test.hs`` (``traceIt`` 40-48).

Read them with ``git -C <cardano-node repo> show <commit>:<path>``.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from vibe.cardano.node import metrics, resources
from vibe.cardano.node.metrics import MEMORY_RSS, MetricsServer
from vibe.cardano.node.resources import (
    DEFAULT_RESOURCE_FREQUENCY_MS,
    RESOURCE_TRACER_LABEL,
    ResourceStats,
    metrics_tracer,
    read_resource_stats,
    start_resource_tracer,
)
from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

IS_LINUX = sys.platform.startswith("linux")

# A /proc/<pid>/stat line in the kernel's layout (proc(5)): 52 fields, field 2
# the parenthesised command, field 3 the state letter, field 24 (index 23) rss
# in pages. The values are made up; only the layout matters.
_FIELDS = [str(100 + i) for i in range(52)]
_FIELDS[1] = "(python3)"
_FIELDS[2] = "S"
_FIELDS[23] = "12345"


def _stat_file(tmp_path: Path, fields: list[str], mode: int = 0o444) -> Path:
    path = tmp_path / "stat"
    if path.exists():
        path.chmod(0o644)
    path.write_text(" ".join(fields) + "\n", encoding="utf-8")
    path.chmod(mode)
    return path


# ---------------------------------------------------------------------------
# readResourceStatsInternal (Linux.hs:105-153)
# ---------------------------------------------------------------------------


def test_rss_is_stat_field_24_times_4096(tmp_path: Path) -> None:
    """Linux.hs:116-130: ``rss`` is the 24th word (index 23); ``rRSS = rss * 4096``."""
    stats = resources._read_linux(_stat_file(tmp_path, _FIELDS))
    assert stats == ResourceStats(rss=12345 * 4096)


def test_fewer_than_42_words_is_nothing(tmp_path: Path) -> None:
    """Linux.hs:116-120,133: the pattern needs words 0..41 (``rCentiBlkIO`` is 41); else Nothing."""
    assert resources._read_linux(_stat_file(tmp_path, _FIELDS[:41])) is None
    assert resources._read_linux(_stat_file(tmp_path, _FIELDS[:42])) == ResourceStats(
        rss=12345 * 4096
    )


def test_words_that_are_not_decimals_read_as_zero(tmp_path: Path) -> None:
    """Linux.hs:143,149-153: ``fromMaybe 0 . readMaybeText`` on every word.

    ``T.decimal`` reads a leading run of ASCII digits and fails on anything
    else (a sign included), so ``"(python3)"`` and ``"S"`` count as 0 and
    ``"77kB"`` as 77.
    """
    path = _stat_file(tmp_path, _FIELDS)
    assert resources._read_proc_list(path)[:3] == [100, 0, 0]
    for word, value in (("77kB", 77), ("-5", 0), ("+5", 0), ("x1", 0)):
        fields = list(_FIELDS)
        fields[23] = word
        assert resources._read_linux(_stat_file(tmp_path, fields)) == ResourceStats(
            rss=value * 4096
        ), word


def test_a_command_with_a_space_shifts_the_words(tmp_path: Path) -> None:
    """Linux.hs:143: the line is split with ``T.words``, the command included.

    A command name with a space in it is two words, so the field read as
    ``rss`` is the one before it: Haskell's behaviour, copied.
    """
    fields = list(_FIELDS)
    fields[1] = "(a b)"
    fields[22] = "999"
    assert resources._read_linux(_stat_file(tmp_path, fields)) == ResourceStats(rss=999 * 4096)


def test_rss_wraps_as_word64(tmp_path: Path) -> None:
    """Linux.hs:110,130: words are ``fromIntegral``-ed to ``Word64``; ``rss * 4096`` wraps."""
    fields = list(_FIELDS)
    fields[23] = str(2**64 + 3)  # Integer -> Word64 keeps the low 64 bits: 3
    assert resources._read_linux(_stat_file(tmp_path, fields)) == ResourceStats(rss=3 * 4096)
    fields[23] = str(2**52)  # 2^52 * 2^12 = 2^64 wraps to 0
    assert resources._read_linux(_stat_file(tmp_path, fields)) == ResourceStats(rss=0)


def test_a_file_the_owner_cannot_read_gives_no_words(tmp_path: Path) -> None:
    """Linux.hs:137-147: no owner-read bit in the file mode -> ``[]`` -> Nothing."""
    path = _stat_file(tmp_path, _FIELDS, mode=0o244)
    try:
        assert resources._read_proc_list(path) == []
        assert resources._read_linux(path) is None
    finally:
        path.chmod(0o644)


def test_a_missing_stat_file_raises(tmp_path: Path) -> None:
    """Linux.hs:139: ``getFileStatus`` throws on a missing file; nothing catches it."""
    with pytest.raises(FileNotFoundError):
        resources._read_linux(tmp_path / "absent")


@pytest.mark.skipif(not IS_LINUX, reason="readResourceStats reads /proc/self/stat on Linux")
def test_resources_available_on_linux() -> None:
    """trace-resources-test.hs:40-48: ``readResourceStats`` is Just, ten times in a row."""
    for _ in range(10):
        stats = read_resource_stats()
        assert stats is not None and stats.rss > 0


@pytest.mark.skipif(IS_LINUX, reason="the unsupported-platform branch")
def test_no_stats_off_linux() -> None:
    """vibe-only: off Linux there is no reader, so Nothing (gap entry, Observability)."""
    assert read_resource_stats() is None


@pytest.mark.skipif(not IS_LINUX, reason="compares with /proc/self/status")
def test_rss_equals_vmrss_within_a_page() -> None:
    """Linux.hs:110,130: field 24 × 4096 within a page, and VmRSS within the kernel's per-CPU error.

    400 samples (linux_rss_check.py, which explains the two bounds).
    """
    script = Path(__file__).with_name("linux_rss_check.py")
    result = subprocess.run(
        [sys.executable, str(script)], capture_output=True, text=True, timeout=120
    )
    if "page size is not 4096" in result.stderr:
        pytest.skip("page size is not 4096")
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# startResourceTracer (Resources.hs:19-37)
# ---------------------------------------------------------------------------


def _tracer_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == RESOURCE_TRACER_LABEL]


def test_default_frequency_is_1000_ms() -> None:
    """API.hs:107-109: ``fromMaybe 1000 (tcResourceFrequency trConfig)``."""
    assert DEFAULT_RESOURCE_FREQUENCY_MS == 1000


def test_delay_zero_starts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resources.hs:23: ``startResourceTracer _ 0 = pure ()``: no thread, no read."""
    reads: list[int] = []
    monkeypatch.setattr(resources, "read_resource_stats", lambda: reads.append(1))
    traced: list[ResourceStats] = []
    with with_registry() as registry:
        assert start_resource_tracer(registry, traced.append, 0) is None
        time.sleep(0.1)
        assert _tracer_threads() == []
    assert reads == [] and traced == []


def test_tracer_thread_traces_every_read_and_dies_with_its_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resources.hs:24-37: a labelled thread that reads, traces, then delays, forever.

    ``forM_ maybeStats`` (line 36) skips the trace when the read is Nothing and
    the loop goes on. The thread is linked (line 26); in vibe it is forked on
    the registry, so it is cancelled when the registry closes.
    """
    results = iter([ResourceStats(rss=4096), None, ResourceStats(rss=8192)])
    reads: list[float] = []

    def fake_read() -> ResourceStats | None:
        reads.append(time.monotonic())
        return next(results, None)

    monkeypatch.setattr(resources, "read_resource_stats", fake_read)
    traced: list[ResourceStats] = []
    with with_registry() as registry:
        assert start_resource_tracer(registry, traced.append, 20) is None
        deadline = time.monotonic() + 5.0
        while len(reads) < 5 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert [t.name for t in _tracer_threads()] == [RESOURCE_TRACER_LABEL]
    assert traced[:2] == [ResourceStats(rss=4096), ResourceStats(rss=8192)]
    assert len(traced) == 2, "a Nothing read traces nothing"
    # threadDelay (delayMilliseconds * 1000) microseconds between reads.
    gaps = [b - a for a, b in zip(reads, reads[1:])]
    assert min(gaps) >= 0.02 - 0.002
    deadline = time.monotonic() + 2.0
    while _tracer_threads() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert _tracer_threads() == []


def test_a_failing_read_is_raised_in_the_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resources.hs:25-26: ``async`` + ``link``: the thread's exception reaches its parent."""

    def boom() -> ResourceStats | None:
        raise OSError("no /proc")

    monkeypatch.setattr(resources, "read_resource_stats", boom)
    with pytest.raises(ExceptionInLinkedThread) as info:
        with with_registry() as registry:
            start_resource_tracer(registry, lambda _s: None, 1000)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                time.sleep(0.01)
    assert RESOURCE_TRACER_LABEL in str(info.value)
    assert "no /proc" in str(info.value)


def test_a_cancel_ends_a_long_delay_promptly(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resources.hs:37: ``threadDelay`` is interruptible; closing the registry ends the delay."""
    monkeypatch.setattr(resources, "read_resource_stats", lambda: None)
    with with_registry() as registry:
        start_resource_tracer(registry, lambda _s: None, 60_000)
        time.sleep(0.05)
        closing = time.monotonic()
    elapsed = time.monotonic() - closing
    assert elapsed < 0.5, elapsed
    assert _tracer_threads() == []


# ---------------------------------------------------------------------------
# The metric (Types.hs:121-130) and the endpoint
# ---------------------------------------------------------------------------


def test_metrics_tracer_sets_mem_resident() -> None:
    """Types.hs:130: ``IntM "Mem.resident" (fromIntegral $ rRSS rs)``."""
    metrics_tracer(ResourceStats(rss=123 * 4096))
    assert MEMORY_RSS.value == 123 * 4096
    assert MEMORY_RSS.help == "Kernel-reported RSS (resident set size)"  # Types.hs:155


@pytest.mark.asyncio
async def test_scrape_serves_the_traced_rss_and_reads_no_peak() -> None:
    """The endpoint shows the last traced value, as an EKG gauge does; it reads nothing itself.

    The old endpoint overwrote the gauge with ``ru_maxrss``, the peak.
    """
    MEMORY_RSS.set(4096 * 7)
    async with MetricsServer(host="127.0.0.1", port=0) as srv:
        assert srv._server is not None
        port = srv._server.sockets[0].getsockname()[1]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(b"GET /metrics HTTP/1.0\r\n\r\n")
        await writer.drain()
        body = (await reader.read()).decode()
        writer.close()
    (line,) = [ln for ln in body.splitlines() if ln.startswith(MEMORY_RSS.name + " ")]
    assert float(line.split()[1]) == 4096 * 7
    assert not hasattr(metrics, "_try_read_rss")


def test_memory_tracker_is_gone() -> None:
    """The peak-RSS ring buffer and gc.get_objects() profiler have no Haskell counterpart."""
    assert not Path(resources.__file__).with_name("memory_tracker.py").exists()
