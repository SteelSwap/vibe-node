"""The resource tracer and the metrics endpoint report what cardano-node 11.2.4 reports (m7.2.11).

Every expectation comes from the Haskell sources or from the 11.2.4 binary, cited per test:

* ``Resources.hs`` = ``cardano-node/src/Cardano/Node/Tracing/Tracers/Resources.hs``
  at the cardano-node pin ``20629111`` (``startResourceTracer``, lines 19-37);
* ``API.hs`` = ``cardano-node/src/Cardano/Node/Tracing/API.hs`` at the pin
  (``fromMaybe 1000 (tcResourceFrequency trConfig)``, lines 107-109;
  ``kickoffPrometheusSimple`` and the root-namespace backend, 174-198);
  ``Run.hs`` = ``cardano-node/src/Cardano/Node/Run.hs`` (``initTraceDispatcher``
  before ``handleSimpleNode``, 248-269);
* ``Linux.hs``, ``Types.hs``, ``Resources/Resources.hs`` and the package's own
  test = trace-resources 0.2.4 at cardano-node commit ``ca412103`` (the source
  the 11.2.4 release notes link; trace-resources is not in the pin's tree):
  ``src/Cardano/Logging/Resources/Linux.hs`` (``readResourceStatsInternal``
  105-135, ``readProcList`` 137-147, ``readMaybeText`` 149-153),
  ``src/Cardano/Logging/Resources/Types.hs`` (``asMetrics``, ``Mem.resident``,
  line 130) and ``test/trace-resources-test.hs`` (``traceIt`` 40-48);
* ``TD/<path>`` = trace-dispatcher 2.11.1, the last copy in the cardano-node
  tree (commit ``9d33717d``; 11.2.4 builds 2.13.4 from CHaP, not vendored):
  ``src/Cardano/Logging/Types.hs`` (``parsePrometheusString``, 405-423),
  ``src/Cardano/Logging/Prometheus/Exposition.hs`` (names, 41-98),
  ``src/Cardano/Logging/Tracer/EKG.hs`` (store names, 60-78);
* ``GOLDEN`` = ``tests/conformance/vectors/node/resources/prometheus_simple.json``,
  what the 11.2.4 binary served (``vibe.tools.oracle.metrics_exposition_oracle``).

Read the sources with ``git -C <cardano-node repo> show <commit>:<path>``.
"""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.node import metrics, resources
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.metrics import (
    MEM_RESIDENT,
    PROMETHEUS_SIMPLE_LABEL,
    MetricsServer,
    exposition_name,
)
from vibe.cardano.node.resources import (
    DEFAULT_RESOURCE_FREQUENCY_MS,
    RESOURCE_TRACER_LABEL,
    ResourceStats,
    metrics_tracer,
    read_resource_stats,
    start_resource_tracer,
)
from vibe.cardano.node.trace_config import (
    DEFAULT_METRICS_PREFIX,
    PrometheusSimple,
    TraceConfig,
    TraceConfigError,
    parse_prometheus_string,
    read_trace_config,
    trace_config_from_value,
)
from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

IS_LINUX = sys.platform.startswith("linux")
REPO = Path(__file__).resolve().parents[4]
GOLDEN = REPO / "tests/conformance/vectors/node/resources/prometheus_simple.json"
OFFICIAL = REPO / "vendor/cardano-node/configuration/cardano"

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
# The metric (Types.hs:121-130) and its exposed name (TD Exposition.hs, EKG.hs)
# ---------------------------------------------------------------------------


@pytest.fixture
def fresh_mem_resident(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Mem.resident`` as before the first trace (TD EKG.hs:85-91 creates the gauge then)."""
    monkeypatch.setattr(MEM_RESIDENT, "_value", None)


def test_metrics_tracer_sets_mem_resident(fresh_mem_resident: None) -> None:
    """Types.hs:130: ``IntM "Mem.resident" (fromIntegral $ rRSS rs)``."""
    assert MEM_RESIDENT.name == "Mem.resident"
    metrics_tracer(ResourceStats(rss=123 * 4096))
    assert MEM_RESIDENT.value == 123 * 4096


def test_an_untraced_metric_is_not_exposed(fresh_mem_resident: None) -> None:
    """TD EKG.hs:85-91: the store has no gauge until the first ``IntM``; GOLDEN
    ``envelope-frequency-0``: no ``Mem_resident`` line.
    """
    assert MEM_RESIDENT.exposition("cardano.node.metrics.", False) == ""


@pytest.mark.parametrize(
    ("prefix", "suffix", "no_suffix", "expected"),
    [
        # TD EKG.hs:62 then Exposition.hs:48-53: '.' -> '_'.
        ("cardano.node.metrics.", "_int", False, "cardano_node_metrics_Mem_resident_int"),
        # Exposition.hs:43-46: nosuffix strips _int, _counter or _real.
        ("cardano.node.metrics.", "_int", True, "cardano_node_metrics_Mem_resident"),
        ("p.", "_counter", True, "p_Mem_resident"),
        ("p.", "_real", True, "p_Mem_resident"),
        ("p.", "", True, "p_Mem_resident"),
        # Exposition.hs:50-53: '-' and ' ' -> '_', anything not [A-Za-z0-9_] dropped.
        ("vibe.test-prefix x+.", "_int", False, "vibe_test_prefix_x_Mem_resident_int"),
        ("é9:", "_int", False, "9Mem_resident_int"),
        # EKG.hs:37: no prefix is the empty prefix.
        ("", "_int", False, "Mem_resident_int"),
    ],
)
def test_exposition_name(prefix: str, suffix: str, no_suffix: bool, expected: str) -> None:
    assert exposition_name(prefix, "Mem.resident", suffix, no_suffix) == expected


async def _scrape(port: int, path: str = "/metrics") -> tuple[str, dict[str, str], str]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
    await writer.drain()
    raw = await reader.read()
    writer.close()
    head, _, body = raw.decode().partition("\r\n\r\n")
    lines = head.split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    return lines[0], headers, body


@pytest.mark.asyncio
async def test_scrape_serves_the_traced_rss_and_reads_no_peak(fresh_mem_resident: None) -> None:
    """The endpoint shows the last traced value, as an EKG gauge does; it reads nothing itself.

    The old endpoint overwrote the gauge with ``ru_maxrss``, the peak.
    """
    MEM_RESIDENT.set(4096 * 7)
    async with MetricsServer(
        host="127.0.0.1", port=0, metrics_prefix="cardano.node.metrics."
    ) as srv:
        assert srv._server is not None
        port = srv._server.sockets[0].getsockname()[1]
        _, _, body = await _scrape(port)
    assert "cardano_node_metrics_Mem_resident_int 28672\n" in body
    assert not hasattr(metrics, "_try_read_rss")
    assert not hasattr(metrics, "MEMORY_RSS")


# ---------------------------------------------------------------------------
# The tracing settings (TD Types.hs, ConfigurationParser.hs; API.hs:174-198)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # TD Types.hs:407-408: two words, port only.
        ("PrometheusSimple 12798", PrometheusSimple(False, None, 12798)),
        # :409-410: three words, a modifier ...
        ("PrometheusSimple suffix 1", PrometheusSimple(False, None, 1)),
        ("PrometheusSimple nosuffix 65535", PrometheusSimple(True, None, 65535)),
        # ... or else a host.
        ("PrometheusSimple 127.0.0.1 12798", PrometheusSimple(False, "127.0.0.1", 12798)),
        # :411-412: four words.
        ("PrometheusSimple suffix 127.0.0.1 12798", PrometheusSimple(False, "127.0.0.1", 12798)),
        ("PrometheusSimple  nosuffix\t::1 7", PrometheusSimple(True, "::1", 7)),
        # :419-421: T.decimal at Word wraps modulo 2^64 before the range check.
        (f"PrometheusSimple {2**64 + 5}", PrometheusSimple(False, None, 5)),
    ],
)
def test_parse_prometheus_string(text: str, expected: PrometheusSimple) -> None:
    assert parse_prometheus_string(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "PrometheusSimple",  # :414-415 unknown backend
        "PrometheusSimple a b c d",
        "PrometheusSimple loud 127.0.0.1 1",  # :413 invalid modifier
        "PrometheusSimple 0",  # :419-423 port 0 < p < 65536
        "PrometheusSimple 65536",
        "PrometheusSimple 12a",  # rest not null
        "PrometheusSimple -1",
        "PrometheusSimple suffix 127.0.0.1 x",
    ],
)
def test_parse_prometheus_string_refusals(text: str) -> None:
    with pytest.raises(TraceConfigError):
        parse_prometheus_string(text)


_OFFICIAL_TRACE = TraceConfig(
    prometheus_simple=PrometheusSimple(False, "127.0.0.1", 12798),
    metrics_prefix="cardano.node.metrics.",
    resource_frequency=1000,
)


@pytest.mark.parametrize("name", ["mainnet-config.json", "mainnet-config.yaml"])
def test_the_official_configurations(name: str) -> None:
    """mainnet-config.json:12-20 (and the YAML): ``PrometheusSimple suffix 127.0.0.1 12798``,
    the ``cardano.node.metrics.`` prefix and ``TraceOptionResourceFrequency`` 1000.
    """
    assert read_trace_config(OFFICIAL / name) == _OFFICIAL_TRACE


def test_the_preview_configuration() -> None:
    preview = REPO / "infra/preview-deploy/haskell-preview/config/config.json"
    assert read_trace_config(preview) == _OFFICIAL_TRACE


def test_no_frequency_is_none_and_run_node_uses_1000() -> None:
    """ConfigurationParser.hs:37,49 (``.:?``) and API.hs:107-109 (``fromMaybe 1000``)."""
    value = json.loads((OFFICIAL / "mainnet-config.json").read_text())
    del value["Configuration"]["HermodTracing"]["TraceOptionResourceFrequency"]
    assert trace_config_from_value(value).resource_frequency is None
    assert DEFAULT_RESOURCE_FREQUENCY_MS == 1000


def test_legacy_defaults() -> None:
    """ConfigurationParser.hs:104-120 with DefaultTraceConfig.hs:12-22: an empty
    ``TraceOptions`` takes the default options (no PrometheusSimple), and a
    missing prefix the default ``cardano.node.metrics.``.
    """
    legacy = {"TraceOptions": {}, "TraceOptionResourceFrequency": 5}
    assert trace_config_from_value(legacy) == TraceConfig(None, DEFAULT_METRICS_PREFIX, 5)


def test_frequency_and_prefix_decoding() -> None:
    """ConfigurationParser.hs:47-49 (``.:?``): null is Nothing; an integral number is an Int."""
    legacy = {
        "TraceOptions": {"": {"backends": None}},
        "TraceOptionResourceFrequency": 1000.0,
        "TraceOptionMetricsPrefix": None,
    }
    assert trace_config_from_value(legacy) == TraceConfig(None, DEFAULT_METRICS_PREFIX, 1000)


def test_the_first_root_prometheus_backend_wins() -> None:
    """API.hs:189-195: ``listToMaybe`` over the root's backends; other namespaces are not looked at."""
    legacy = {
        "TraceOptions": {
            "ChainDB": {"backends": ["PrometheusSimple 7"]},
            "": {"backends": ["EKGBackend", "PrometheusSimple 1", "PrometheusSimple nosuffix 2"]},
        }
    }
    tc = trace_config_from_value(legacy)
    assert tc.prometheus_simple == PrometheusSimple(False, None, 1)


@pytest.mark.parametrize("tracing", [None, "absent"])
def test_an_envelope_without_tracing_settings(tracing: Any) -> None:
    """GOLDEN ``envelope-no-tracing``: 11.2.4 runs, with no endpoint and no prefix."""
    body: dict[str, Any] = {"Protocol": {}}
    if tracing is None:
        body["HermodTracing"] = None
    assert trace_config_from_value({"Configuration": body}) == TraceConfig()


def test_an_envelope_tracing_file_path_is_refused() -> None:
    """vibe-only: ``HermodTracing`` as a file path (cardano-testnet Start/Cardano.hs:625-638
    mentions one) is not supported; refused loudly rather than ignored.
    """
    with pytest.raises(TraceConfigError):
        trace_config_from_value({"Configuration": {"HermodTracing": "tracing.json"}})


@pytest.mark.parametrize(
    "value",
    [
        {"TraceOptions": {"": {"backends": "EKGBackend"}}},  # backends not a list
        {"TraceOptions": {"": {"backends": [1]}}},  # a backend not a string
        {"TraceOptions": {"": 5}},  # ConfigOptionRep not an object (parseJSON _ = mempty)
        {"TraceOptions": None},
        {"TraceOptions": {}, "TraceOptionResourceFrequency": 1.5},
        {"TraceOptions": {}, "TraceOptionResourceFrequency": True},
        {"TraceOptions": {}, "TraceOptionResourceFrequency": 2**63},
        {"TraceOptions": {}, "TraceOptionMetricsPrefix": 1},
        [],
    ],
)
def test_aeson_refusals(value: Any) -> None:
    """ConfigurationParser.hs:42-51,76-83 and Types.hs:395-403: what does not decode."""
    with pytest.raises(TraceConfigError):
        trace_config_from_value(value)


def test_the_newer_keys_are_read_only_when_the_legacy_keys_fail() -> None:
    """GOLDEN ``legacy-options``, ``*-options-legacy-*``, ``legacy-both-*``: trace-dispatcher
    2.13.4 reads ``Options``/``MetricsPrefix`` (cardano-testnet Testnet/Defaults.hs:368-377)
    only when the legacy-key parse fails, and never mixes the two key sets.
    """
    opts = {"": {"backends": ["EKGBackend", "PrometheusSimple 5"]}}
    ps = PrometheusSimple(False, None, 5)
    newer = {
        "Options": opts,
        "MetricsPrefix": "new.",
        "TraceOptionMetricsPrefix": "old.",
        "TraceOptionResourceFrequency": 0,
    }
    assert trace_config_from_value(newer) == TraceConfig(ps, "new.", None)
    del newer["MetricsPrefix"]
    assert trace_config_from_value(newer) == TraceConfig(ps, DEFAULT_METRICS_PREFIX, None)
    envelope = {"Configuration": {"HermodTracing": {"Options": opts, "MetricsPrefix": "new."}}}
    assert trace_config_from_value(envelope) == TraceConfig(ps, "new.", None)
    # TraceOptions parses: Options is not looked at, even when it is not an object.
    both = {"TraceOptions": {"": {"backends": []}}, "Options": opts, "MetricsPrefix": 5}
    assert trace_config_from_value(both).prometheus_simple is None
    # A legacy key that does not parse falls back to the newer keys.
    for bad in (
        {"TraceOptionNodeName": 5},
        {"TraceOptionLedgerMetricsFrequency": "x"},
        {"TraceOptionForwarder": "x"},
        {"TracePrometheusSimpleRun": "x"},
        {"TraceOptionResourceFrequency": "1000"},
        {"TraceOptions": 5},
    ):
        value = {"TraceOptions": {"": {"backends": []}}, "Options": opts} | bad
        assert trace_config_from_value(value).prometheus_simple == ps, bad


@pytest.mark.parametrize(
    "value",
    [
        {"Options": 5},
        {"Options": {}, "MetricsPrefix": 5},
        {"Options": {}, "Forwarder": "x"},
        {"Options": {}, "PrometheusSimpleRun": True},
        {"Options": {"": {"backends": ["PrometheusSimple 0"]}}},
        {"TraceOptions": {}, "TraceOptionNodeName": 5},
    ],
)
def test_newer_key_refusals_report_the_newer_parse(value: Any) -> None:
    """GOLDEN ``legacy-options-*`` refusals: 11.2.4 reports the newer parse's error."""
    with pytest.raises(TraceConfigError, match="Options|MetricsPrefix|Forwarder|PrometheusSimple"):
        trace_config_from_value(value)


oracle = pytest.importorskip("vibe.tools.oracle.metrics_exposition_oracle")


def _golden() -> dict[str, Any]:
    if not GOLDEN.exists():
        pytest.skip(f"{GOLDEN.name} not recorded")
    return json.loads(GOLDEN.read_text())["cases"]


VIBE_ACCEPTS = {"envelope-unknown-backend"}
"""Cases 11.2.4 refuses and vibe runs: trace-dispatcher 2.13.4's backend list is
not vendored, so vibe refuses no backend string it does not know (trace_config
module docstring; gap entry "Observability — tracing")."""


def test_every_case_was_recorded() -> None:
    assert sorted(_golden()) == sorted(oracle.CASES)


def _case_port(name: str) -> int:
    case = oracle.CASES[name]
    return case.scrape_port or oracle.PORT_BASE + list(oracle.CASES).index(name)


@pytest.mark.parametrize("name", sorted(oracle.CASES))
def test_the_backend_matches_haskell(name: str) -> None:
    """GOLDEN: the node refuses the configuration, or serves at the case's port, or not at all."""
    golden = _golden()[name]
    case = oracle.CASES[name]
    value = oracle.case_config(case, oracle.PORT_BASE + list(oracle.CASES).index(name))
    if golden["node"] != "running" and name not in VIBE_ACCEPTS:
        with pytest.raises(TraceConfigError):
            trace_config_from_value(value)
        return
    tc = trace_config_from_value(value)
    if name in VIBE_ACCEPTS:
        assert golden["node"] == 1 and tc.prometheus_simple is not None
        return
    if not golden["listening"]:
        assert tc.prometheus_simple is None
        return
    assert tc.prometheus_simple is not None
    assert tc.prometheus_simple.port == _case_port(name)
    assert tc.prometheus_simple.host in (None, "127.0.0.1")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_LISTENING = (
    sorted(n for n, c in json.loads(GOLDEN.read_text())["cases"].items() if c["listening"])
    if GOLDEN.exists()
    else []
)


@pytest.mark.parametrize("name", _LISTENING)
def test_the_exposition_matches_haskell(
    name: str, monkeypatch: pytest.MonkeyPatch, fresh_mem_resident: None
) -> None:
    """GOLDEN: the resident-memory lines, the content type and the ``# EOF`` end, value aside.

    The case's configuration goes through vibe's own path: the tracing
    settings, the resource tracer at their frequency (the read stubbed, so it
    runs off Linux too) and the endpoint, started as ``run_node`` starts them.
    """
    golden = _golden()[name]
    tc = trace_config_from_value(oracle.case_config(oracle.CASES[name], _case_port(name)))
    assert tc.prometheus_simple is not None
    backend = PrometheusSimple(tc.prometheus_simple.no_suffix, "127.0.0.1", _free_port())
    monkeypatch.setattr(resources, "read_resource_stats", lambda: ResourceStats(rss=4096 * 9))
    freq = (
        DEFAULT_RESOURCE_FREQUENCY_MS if tc.resource_frequency is None else tc.resource_frequency
    )
    with with_registry() as registry:
        metrics.start_prometheus_simple(registry, backend, tc.metrics_prefix or "")
        start_resource_tracer(registry, metrics_tracer, freq)
        raw = _http_get_retrying(backend.port, "/metrics")
    status, headers, body = _split(raw)
    assert status == "HTTP/1.0 200 OK" and golden["metrics"]["status"] == "HTTP/1.1 200 OK"
    assert headers["content-type"] == golden["metrics"]["content_type"]
    assert oracle._resident_lines(body) == golden["resident"]
    assert body.endswith("# EOF\n") is golden["eof"]


def _http_get_retrying(port: int, path: str, timeout_s: float = 5.0) -> bytes:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0) as s:
                s.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
                chunks = []
                while chunk := s.recv(65536):
                    chunks.append(chunk)
                raw = b"".join(chunks)
            # Wait for the tracer's first read, which the endpoint then serves.
            if b"Mem_resident" in raw or time.monotonic() > deadline - 4.0:
                return raw
        except OSError:
            if time.monotonic() > deadline:
                raise
        time.sleep(0.02)


def _split(raw: bytes) -> tuple[str, dict[str, str], str]:
    head, _, body = raw.decode().partition("\r\n\r\n")
    lines = head.split("\r\n")
    headers = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
    return lines[0], headers, body


# ---------------------------------------------------------------------------
# The devnet scrape (vibe.tools.oracle.metrics_devnet_scrape; pending)
# ---------------------------------------------------------------------------

DEVNET_SCRAPE = REPO / "tests/conformance/vectors/node/resources/devnet_scrape.json"


def test_the_devnet_scrape_parser() -> None:
    """The per-CPU bound of linux_rss_check.py: < ``max(32, 2 × CPUs)`` pages per CPU per counter."""
    scrape = pytest.importorskip("vibe.tools.oracle.metrics_devnet_scrape")
    text = (
        "before 1000\nnproc 4\nline # TYPE cardano_node_metrics_Mem_resident_int gauge\n"
        "line cardano_node_metrics_Mem_resident_int 1024000\r\nafter 1004\n"
    )
    assert scrape.parse_output(text) == {
        "before": 1000,
        "nproc": 4,
        "after": 1004,
        "lines": [
            "# TYPE cardano_node_metrics_Mem_resident_int gauge",
            "cardano_node_metrics_Mem_resident_int 1024000",
        ],
    }
    rec = scrape.parse_output(text)
    assert scrape.within_per_cpu_error(rec)  # 1024000 B = 1000 KiB, the first read
    rec["lines"][-1] = f"x {1004 * 1024 + 3 * 4 * 32 * 4096}"
    assert scrape.within_per_cpu_error(rec)
    rec["lines"][-1] = f"x {1004 * 1024 + 3 * 4 * 32 * 4096 + 1}"
    assert not scrape.within_per_cpu_error(rec)


def test_the_devnet_scrape_agrees() -> None:
    """Devnet: vibe's metric has the 11.2.4 node's name and type line, and its value
    (bytes, a multiple of 4096) is the python process's ``VmRSS`` within the per-CPU
    error, as judged on the host by the scrape script.
    """
    if not DEVNET_SCRAPE.exists():
        pytest.skip(f"{DEVNET_SCRAPE.name} not recorded (devnet item, pending)")
    samples = json.loads(DEVNET_SCRAPE.read_text())["samples"]
    assert samples["vibe"] and samples["haskell"]

    def shape(lines: list[str]) -> list[str]:
        return [ln if ln.startswith("#") else ln.rpartition(" ")[0] for ln in lines]

    for v, h in zip(samples["vibe"], samples["haskell"], strict=True):
        assert shape(v["lines"]) == shape(h["lines"]) != []
        assert int(v["lines"][-1].rpartition(" ")[2]) % 4096 == 0
        assert v["within_per_cpu_error"], v


# ---------------------------------------------------------------------------
# run_node starts both (Run.hs:248-269, API.hs:105-109)
# ---------------------------------------------------------------------------


def _run_node(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, tc: TraceConfig | None, shell):
    from vibe.cardano.node import run

    monkeypatch.setattr(run, "run_shell", shell)
    previous = threading.stack_size()
    try:
        run.run_node(NodeConfig(network_magic=2, db_path=tmp_path / "db", trace_config=tc))
    finally:
        threading.stack_size(previous)


def _labels() -> set[str]:
    return {t.name for t in threading.enumerate()}


def test_run_node_starts_the_tracer_and_the_endpoint_before_the_shell(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fresh_mem_resident: None
) -> None:
    """Run.hs:248-269: ``initTraceDispatcher`` (endpoint, then tracer) before
    ``handleSimpleNode``; both run while the node does, and stop with it.
    """
    port = _free_port()
    tc = TraceConfig(PrometheusSimple(False, "127.0.0.1", port), "cardano.node.metrics.", 20)
    monkeypatch.setattr(resources, "read_resource_stats", lambda: ResourceStats(rss=4096 * 3))
    seen: dict[str, Any] = {}

    def shell(*_args: object) -> None:
        seen["labels"] = _labels()
        seen["raw"] = _http_get_retrying(port, "/metrics")
        raise SystemExit(0)

    with pytest.raises(SystemExit):
        _run_node(monkeypatch, tmp_path, tc, shell)
    assert {RESOURCE_TRACER_LABEL, PROMETHEUS_SIMPLE_LABEL} <= seen["labels"]
    assert b"cardano_node_metrics_Mem_resident_int 12288\n" in seen["raw"]
    deadline = time.monotonic() + 2.0
    while _labels() & {RESOURCE_TRACER_LABEL, PROMETHEUS_SIMPLE_LABEL}:
        assert time.monotonic() < deadline, _outlived_report()
        time.sleep(0.01)


def _outlived_report() -> str:
    """The surviving threads' stacks, and whether they end within 10 s more."""
    import traceback

    labels = {RESOURCE_TRACER_LABEL, PROMETHEUS_SIMPLE_LABEL}
    frames = sys._current_frames()
    stacks = [
        f"{t.name}:\n" + "".join(traceback.format_stack(frames[t.ident]))
        for t in threading.enumerate()
        if t.name in labels and t.ident in frames
    ]
    import gc
    import io

    loops = []
    for o in gc.get_objects():
        try:
            if isinstance(o, asyncio.AbstractEventLoop) and not o.is_closed():
                loops.append(o)
        except Exception:  # noqa: BLE001 - diagnostics only
            pass
    tasks = []
    for lp in loops:
        try:
            for task in asyncio.all_tasks(lp):
                buf = io.StringIO()
                task.print_stack(file=buf)
                tasks.append(f"task {task!r}:\n{buf.getvalue()}")
        except Exception as exc:  # noqa: BLE001 - diagnostics only
            tasks.append(f"loop {lp!r}: {exc!r}")
    servers = []
    for o in gc.get_objects():
        try:
            if isinstance(o, asyncio.base_events.Server):
                servers.append(
                    f"server clients={o._clients!r} waiters={o._waiters!r} "
                    f"serving={o.is_serving()}"
                )
        except Exception:  # noqa: BLE001 - diagnostics only
            pass
    start = time.monotonic()
    while _labels() & labels and time.monotonic() - start < 10.0:
        time.sleep(0.01)
    left = sorted(_labels() & labels)
    return (
        f"the threads outlived the node; after {time.monotonic() - start:.2f} s more: {left}\n"
        + "\n".join(stacks + tasks + servers)
    )


def test_run_node_without_a_backend_starts_no_endpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """API.hs:174-175: no root ``PrometheusSimple`` backend, no endpoint; the
    tracer runs at the default 1000 ms (API.hs:107-109).
    """
    monkeypatch.setattr(resources, "read_resource_stats", lambda: None)
    seen: dict[str, set[str]] = {}

    def shell(*_args: object) -> None:
        seen["labels"] = _labels()
        raise SystemExit(0)

    with pytest.raises(SystemExit):
        _run_node(monkeypatch, tmp_path, None, shell)
    assert RESOURCE_TRACER_LABEL in seen["labels"]
    assert PROMETHEUS_SIMPLE_LABEL not in seen["labels"]


def test_a_tracer_failure_during_the_shell_ends_the_node(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Resources.hs:25-26: the tracer is linked to the main thread, so its
    exception ends the node while the shell runs (here, while it opens the DB).
    """

    def boom() -> ResourceStats | None:
        raise OSError("no /proc")

    monkeypatch.setattr(resources, "read_resource_stats", boom)

    def shell(*_args: object) -> None:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            time.sleep(0.01)
        raise AssertionError("the tracer's failure did not reach the main thread")

    with pytest.raises(ExceptionInLinkedThread) as info:
        _run_node(monkeypatch, tmp_path, TraceConfig(resource_frequency=1000), shell)
    assert RESOURCE_TRACER_LABEL in str(info.value)


def test_a_busy_port_does_not_stop_the_node(
    monkeypatch: pytest.MonkeyPatch, fresh_mem_resident: None, caplog: pytest.LogCaptureFixture
) -> None:
    """TD Prometheus/TCPServer.hs:68-78 and Utils.hs:23-51: ``runInLoop`` retries a
    failed start, so the endpoint comes up once the port is free.
    """
    monkeypatch.setattr(metrics, "_RETRY_INITIAL_S", 0.05)
    blocker = socket.socket()
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    port = blocker.getsockname()[1]
    with with_registry() as registry:
        metrics.start_prometheus_simple(registry, PrometheusSimple(False, None, port), "")
        time.sleep(0.2)
        assert PROMETHEUS_SIMPLE_LABEL in _labels()
        blocker.close()
        status, _, body = _split(_http_get_retrying(port, "/metrics"))
    assert status == "HTTP/1.0 200 OK" and body.endswith("# EOF\n")
    assert any("PrometheusSimple backend stop" in r.getMessage() for r in caplog.records)


_CANCEL_INSIDE_THE_LOOP_PROGRAM = """
    import asyncio, socket, sys, threading, time
    from vibe.cardano.node import metrics
    from vibe.cardano.node.metrics import PROMETHEUS_SIMPLE_LABEL
    from vibe.cardano.node.trace_config import PrometheusSimple
    from vibe.core import resource_registry as rr
    from vibe.core.resource_registry import with_registry

    CALL_SOON = asyncio.BaseEventLoop.call_soon.__code__
    # A future's set_result scheduling the wake-up of the task waiting on it:
    # the sleep timer (asyncio.sleep) and a stream read (StreamReader.feed_data).
    WAKERS = {"_set_result_unless_cancelled", "_wakeup_waiter"}
    armed, arrived = threading.Event(), threading.Event()
    endpoint = []

    def tracer(frame, event, arg):
        # Hold the endpoint's loop at the start of that call_soon until the
        # registry's cancel has been thrown, so that it lands right there.
        if (
            event == "call"
            and frame.f_code is CALL_SOON
            and frame.f_back.f_code.co_name in WAKERS
            and armed.is_set()
            and not arrived.is_set()
        ):
            me = threading.get_ident()
            arrived.set()
            end = time.monotonic() + 5
            while me not in rr._in_flight and me not in rr._deferred and time.monotonic() < end:
                time.sleep(0.001)
        return None

    def get(port, timeout=2.0):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout) as s:
                s.sendall(b"GET /metrics HTTP/1.1\\r\\nHost: 127.0.0.1\\r\\n\\r\\n")
                while s.recv(65536):
                    pass
            return True
        except OSError:
            return False

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with with_registry() as registry:
        threading.settrace(tracer)
        metrics.start_prometheus_simple(registry, PrometheusSimple(False, "127.0.0.1", port), "")
        threading.settrace(None)
        endpoint += [t for t in threading.enumerate() if t.name == PROMETHEUS_SIMPLE_LABEL]
        end = time.monotonic() + 5
        while not get(port, 0.5) and time.monotonic() < end:
            time.sleep(0.02)
        armed.set()
        threading.Thread(target=get, args=(port,), daemon=True).start()  # work for the loop
        if not arrived.wait(5):
            print("NO-TRIGGER", flush=True)
            sys.exit(0)
    end = time.monotonic() + 3
    while endpoint[0].is_alive() and time.monotonic() < end:
        time.sleep(0.01)
    print("WEDGED" if endpoint[0].is_alive() else "ENDED", flush=True)
"""


def test_a_cancel_landing_inside_the_event_loop_still_ends_the_endpoint() -> None:
    """Closing the registry ends the endpoint's thread, as ``cancelThread`` ends a thread (RR:1278-1279).

    CPython raises the registry's cancel at the thread's next bytecode, which
    can be inside asyncio itself. Landing in ``call_soon`` while a future
    schedules its task's wake-up left the future done and the task never
    woken; ``asyncio.run``'s clean-up then waited for that task forever, in a
    ``select`` without a timeout, and the thread outlived its registry (the CI
    flake of ``test_run_node_starts_the_tracer_and_the_endpoint_before_the_shell``).
    The endpoint's loop runs under ``resource_registry.asyncio_run``: masked,
    so the cancel cannot land inside asyncio, and interruptible at the loop,
    which cancels the server's task instead.
    """
    result = subprocess.run(
        [sys.executable, "-c", textwrap.dedent(_CANCEL_INSIDE_THE_LOOP_PROGRAM)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.stdout.strip() == "ENDED", (result.stdout, result.stderr)


def test_memory_tracker_is_gone() -> None:
    """The peak-RSS ring buffer and gc.get_objects() profiler have no Haskell counterpart."""
    assert not Path(resources.__file__).with_name("memory_tracker.py").exists()
