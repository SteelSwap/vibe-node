"""Metrics endpoint for the vibe Cardano node: Haskell's ``PrometheusSimple`` backend.

cardano-node 11.2.4 serves its metrics over HTTP when the root namespace of its
``TraceOptions`` names a ``PrometheusSimple [suffix|nosuffix] [host] port``
backend (``127.0.0.1:12798`` in the official configurations), and starts no
endpoint otherwise (cardano-node ``cardano-node/src/Cardano/Node/Tracing/
API.hs:174-198``, ``kickoffPrometheusSimple``). :func:`start_prometheus_simple`
is that kick-off; :mod:`vibe.cardano.node.trace_config` reads the backend.

The node's own metric is ``Mem.resident`` (:data:`MEM_RESIDENT`), the current
RSS the resource tracer sets (:mod:`vibe.cardano.node.resources`). It is
exposed as trace-dispatcher names it: the EKG backend stores an ``IntM name``
as ``prefix <> name <> "_int"`` (``Tracer/EKG.hs:61-64``) and the exposition
drops that suffix under ``nosuffix`` and turns ``.``, ``-`` and space into
``_``, keeping only ASCII letters, digits and ``_``
(``Prometheus/Exposition.hs:41-53``), so ``cardano_node_metrics_Mem_resident_int``
with the official prefix. A sample is ``# TYPE <name> gauge`` then
``<name> <decimal>``, with no ``# HELP`` line, and the body ends with
``# EOF`` (Exposition.hs:60-98). trace-dispatcher is 2.13.4 in 11.2.4 and not
vendored; those citations are 2.11.1, the last copy in the cardano-node tree
(``git show 9d33717d:trace-dispatcher/src/Cardano/Logging/<path>``), and the
lines and headers are checked against what the 11.2.4 binary served
(``tests/conformance/vectors/node/resources/prometheus_simple.json``).

The other ``vibe_node_*`` metrics and the ``/health`` route are vibe-only and
have no 11.2.4 counterpart under these names (gap entry "Observability —
tracing", docs/specs/gap-analysis.md). Zero external dependencies: built on
:mod:`asyncio` and the stdlib only.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from vibe.cardano.node.trace_config import PrometheusSimple
    from vibe.core.resource_registry import ResourceRegistry

__all__ = [
    "Counter",
    "Gauge",
    "Histogram",
    "IntMetric",
    "MetricsServer",
    "BLOCKS_FORGED",
    "BLOCKS_SYNCED",
    "BLOCK_VALIDATION_DURATION",
    "FORGE_DURATION",
    "MEM_RESIDENT",
    "PEERS_CONNECTED",
    "PROMETHEUS_SIMPLE_LABEL",
    "TIP_SLOT",
    "exposition_name",
    "start_prometheus_simple",
]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Metric primitives
# ---------------------------------------------------------------------------

NODE_VERSION = "0.5.0"


@dataclass
class Counter:
    """A monotonically-increasing counter (Prometheus COUNTER)."""

    name: str
    help: str
    _value: float = 0.0

    def inc(self, amount: float = 1.0) -> None:
        if amount < 0:
            raise ValueError("Counter increment must be non-negative")
        self._value += amount

    @property
    def value(self) -> float:
        return self._value

    def exposition(self) -> str:
        return (
            f"# HELP {self.name} {self.help}\n"
            f"# TYPE {self.name} counter\n"
            f"{self.name} {self._value}\n"
        )


@dataclass
class Gauge:
    """A value that can go up and down (Prometheus GAUGE)."""

    name: str
    help: str
    _value: float = 0.0

    def set(self, value: float) -> None:
        self._value = value

    def inc(self, amount: float = 1.0) -> None:
        self._value += amount

    def dec(self, amount: float = 1.0) -> None:
        self._value -= amount

    @property
    def value(self) -> float:
        return self._value

    def exposition(self) -> str:
        return (
            f"# HELP {self.name} {self.help}\n"
            f"# TYPE {self.name} gauge\n"
            f"{self.name} {self._value}\n"
        )


def exposition_name(prefix: str, name: str, suffix: str, no_suffix: bool) -> str:
    """A metric's exposed name, from the name the EKG backend stores.

    The store name is ``metricsPrefix <> name <> suffix`` (``setIt``,
    Tracer/EKG.hs:60-78; the suffix is ``_int`` for an ``IntM``). With
    ``nosuffix`` the first of ``_int``, ``_counter``, ``_real`` that ends it is
    dropped (``stripSuffix``, Exposition.hs:43-46). ``prepareName``
    (Exposition.hs:48-53) then replaces ``.``, ``-`` and space with ``_`` and
    keeps only ASCII letters, ASCII digits and ``_``.
    """
    full = prefix + name + suffix
    if no_suffix:
        for s in ("_int", "_counter", "_real"):
            if full.endswith(s):
                full = full[: -len(s)]
                break
    full = full.replace(".", "_").replace("-", "_").replace(" ", "_")
    return "".join(c for c in full if c == "_" or (c.isascii() and c.isalnum()))


@dataclass
class IntMetric:
    """An ``IntM`` metric in the node's metric store (trace-dispatcher Tracer/EKG.hs:61-64).

    The EKG gauge is created when the metric is first traced, so until
    :meth:`set` is called the metric is not exposed at all (as with a
    resource frequency of 0, or no reader on this platform).
    """

    name: str
    _value: int | None = None

    def set(self, value: int) -> None:
        self._value = int(value)

    @property
    def value(self) -> int | None:
        return self._value

    def exposition(self, prefix: str, no_suffix: bool) -> str:
        """``buildMetric`` for a ``Gauge`` (Exposition.hs:60-90): TYPE line, then the sample."""
        if self._value is None:
            return ""
        name = exposition_name(prefix, self.name, "_int", no_suffix)
        return f"# TYPE {name} gauge\n{name} {self._value}\n"


# Default histogram buckets mirroring Prometheus client_golang defaults
_DEFAULT_BUCKETS = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    2.5,
    5.0,
    10.0,
    float("inf"),
)


@dataclass
class Histogram:
    """A distribution of observed values (Prometheus HISTOGRAM).

    Uses cumulative bucket counters, a running sum, and a count --
    identical semantics to Prometheus histograms.
    """

    name: str
    help: str
    buckets: tuple[float, ...] = _DEFAULT_BUCKETS
    _bucket_counts: list[int] = field(default_factory=list, init=False)
    _sum: float = field(default=0.0, init=False)
    _count: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        # Ensure +Inf is the last bucket
        bs = list(self.buckets)
        if not bs or bs[-1] != float("inf"):
            bs.append(float("inf"))
        self.buckets = tuple(bs)
        self._bucket_counts = [0] * len(self.buckets)

    def observe(self, value: float) -> None:
        self._sum += value
        self._count += 1
        for i, bound in enumerate(self.buckets):
            if value <= bound:
                self._bucket_counts[i] += 1
                break

    @property
    def count(self) -> int:
        return self._count

    @property
    def sum(self) -> float:
        return self._sum

    def exposition(self) -> str:
        lines = [
            f"# HELP {self.name} {self.help}",
            f"# TYPE {self.name} histogram",
        ]
        cumulative = 0
        for bound, count in zip(self.buckets, self._bucket_counts):
            cumulative += count
            le = "+Inf" if math.isinf(bound) else str(bound)
            lines.append(f'{self.name}_bucket{{le="{le}"}} {cumulative}')
        lines.append(f"{self.name}_sum {self._sum}")
        lines.append(f"{self.name}_count {self._count}")
        return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Singleton metrics -- importable from anywhere in the node
# ---------------------------------------------------------------------------

TIP_SLOT = Gauge("vibe_node_tip_slot", "Current chain tip slot number")
BLOCKS_SYNCED = Counter("vibe_node_blocks_synced_total", "Total blocks synced from peers")
BLOCKS_FORGED = Counter("vibe_node_blocks_forged_total", "Total blocks forged by this node")
PEERS_CONNECTED = Gauge("vibe_node_peers_connected", "Number of currently connected peers")
# Haskell's Mem.resident: the current kernel RSS, set by the resource tracer
# (vibe.cardano.node.resources, startResourceTracer) and only by it:
# ``IntM "Mem.resident" (fromIntegral $ rRSS rs)`` (trace-resources 0.2.4
# src/Cardano/Logging/Resources/Types.hs:130).
MEM_RESIDENT = IntMetric("Mem.resident")
FORGE_DURATION = Histogram(
    "vibe_node_forge_duration_seconds",
    "Time spent forging a block",
)
BLOCK_VALIDATION_DURATION = Histogram(
    "vibe_node_block_validation_duration_seconds",
    "Time spent validating a received block",
)

_ALL_METRICS: list[Counter | Gauge | Histogram] = [
    TIP_SLOT,
    BLOCKS_SYNCED,
    BLOCKS_FORGED,
    PEERS_CONNECTED,
    FORGE_DURATION,
    BLOCK_VALIDATION_DURATION,
]


def _render_metrics(metrics_prefix: str = "", no_suffix: bool = False) -> str:
    """Render every metric in Prometheus text exposition format, ending ``# EOF``.

    ``Mem.resident`` is rendered as trace-dispatcher renders it
    (:meth:`IntMetric.exposition`); the body ends with ``# EOF``
    (``buildEOF``, Exposition.hs:33,96).
    """
    vibe_only = "\n".join(m.exposition() for m in _ALL_METRICS)
    return MEM_RESIDENT.exposition(metrics_prefix, no_suffix) + vibe_only + "# EOF\n"


# ---------------------------------------------------------------------------
# Asyncio HTTP server
# ---------------------------------------------------------------------------


class MetricsServer:
    """Lightweight asyncio HTTP server for ``/metrics`` and ``/health``.

    Parameters:
        host: Bind address; ``127.0.0.1`` when the backend names no host
            (``mkTCPServerRunner``, Prometheus/NetworkRun.hs:73).
        port: Listen port, the backend's (0 picks a free one, for tests).
        metrics_prefix: ``TraceOptionMetricsPrefix`` (Tracer/EKG.hs:37: none
            is the empty prefix).
        no_suffix: the backend's ``nosuffix`` modifier.
        syncing_slot_threshold: If the tip slot is more than this many
            slots behind wall-clock time, ``/health`` reports
            ``"syncing": true``.  Defaults to 600 (10 minutes).
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        *,
        metrics_prefix: str = "",
        no_suffix: bool = False,
        syncing_slot_threshold: int = 600,
    ) -> None:
        self.host = host
        self.port = port
        self.metrics_prefix = metrics_prefix
        self.no_suffix = no_suffix
        self.syncing_slot_threshold = syncing_slot_threshold
        self._server: asyncio.Server | None = None

    # -- HTTP handling (minimal, no framework) --------------------------------

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Handle a single HTTP/1.0 request."""
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=5.0)
            if not request_line:
                return

            parts = request_line.decode("utf-8", errors="replace").strip().split()
            method = parts[0] if parts else ""
            path = parts[1] if len(parts) > 1 else "/"

            # Consume remaining headers (we don't need them)
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=5.0)
                if line in (b"\r\n", b"\n", b""):
                    break

            if method != "GET":
                self._send_response(
                    writer, HTTPStatus.METHOD_NOT_ALLOWED, "text/plain", "Method Not Allowed\n"
                )
            elif path == "/metrics":
                self._handle_metrics(writer)
            elif path == "/health":
                self._handle_health(writer)
            else:
                self._send_response(writer, HTTPStatus.NOT_FOUND, "text/plain", "Not Found\n")

            await writer.drain()
        except Exception:
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _send_response(
        self,
        writer: asyncio.StreamWriter,
        status: HTTPStatus,
        content_type: str,
        body: str,
    ) -> None:
        encoded = body.encode("utf-8")
        header = (
            f"HTTP/1.0 {status.value} {status.phrase}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(encoded)}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        )
        writer.write(header.encode("utf-8"))
        writer.write(encoded)

    def _handle_metrics(self, writer: asyncio.StreamWriter) -> None:
        # Serve the stored values. MEM_RESIDENT is set by the resource tracer
        # (vibe.cardano.node.resources.metrics_tracer), never read here. The
        # content type is hdrContentTypePrometheus (Prometheus/TCPServer.hs:139).
        body = _render_metrics(self.metrics_prefix, self.no_suffix)
        self._send_response(
            writer,
            HTTPStatus.OK,
            "text/plain;version=0.0.4;charset=utf-8",
            body,
        )

    def _handle_health(self, writer: asyncio.StreamWriter) -> None:
        tip = int(TIP_SLOT.value)
        peers = int(PEERS_CONNECTED.value)
        syncing = tip < self.syncing_slot_threshold  # simple heuristic
        payload = {
            "status": "ok",
            "tip_slot": tip,
            "peers": peers,
            "syncing": syncing,
            "version": NODE_VERSION,
        }
        self._send_response(
            writer,
            HTTPStatus.OK,
            "application/json",
            json.dumps(payload),
        )

    # -- Lifecycle ------------------------------------------------------------

    async def start(self) -> None:
        """Start the metrics server (non-blocking)."""
        self._server = await asyncio.start_server(
            self._handle_client,
            self.host,
            self.port,
        )

    async def stop(self) -> None:
        """Stop the metrics server: close the listening socket, then wait a bounded time for the clients.

        ``Server.wait_closed`` waits until every client transport has detached
        from the server. The run shell cancels the endpoint's thread with an
        asynchronous exception, which can land inside the event loop between a
        client transport's socket close and its detach
        (``_SelectorTransport._call_connection_lost``); that transport never
        detaches, and an unbounded wait kept the thread alive after the node
        had stopped. The listening socket is closed at once either way.
        """
        if self._server is not None:
            server, self._server = self._server, None
            server.close()
            try:
                async with asyncio.timeout(_STOP_WAIT_S):
                    await server.wait_closed()
            except TimeoutError:
                logger.debug("metrics server stopped with a client still attached")

    @property
    def is_running(self) -> bool:
        return self._server is not None and self._server.is_serving()

    async def __aenter__(self) -> MetricsServer:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.stop()


# ---------------------------------------------------------------------------
# kickoffPrometheusSimple: the endpoint as a linked thread of the run shell
# ---------------------------------------------------------------------------

PROMETHEUS_SIMPLE_LABEL = "PrometheusSimple server"
"""The server thread's label (``runServerName ++ " server"``, Prometheus/NetworkRun.hs:77)."""

_STOP_WAIT_S = 0.5  # MetricsServer.stop: the longest wait for the clients to detach
_RETRY_INITIAL_S = 1  # runPrometheusSimple: runInLoop ... 1 60 (Prometheus/TCPServer.hs:70)
_RETRY_MAX_S = 60
_WAKE_S = 0.05


def _sleep(seconds: float) -> None:
    """A sleep a registry cancel lands in within one slice (as ``threadDelay`` is interruptible)."""
    deadline = time.monotonic() + seconds
    while (left := deadline - time.monotonic()) > 0:
        time.sleep(min(left, _WAKE_S))


async def _serve(server: MetricsServer) -> None:
    await server.start()
    try:
        while True:
            # Wake the loop often so that a registry cancel (an exception set
            # on this thread) is raised promptly.
            await asyncio.sleep(_WAKE_S)
    finally:
        await server.stop()


def start_prometheus_simple(
    registry: ResourceRegistry, backend: PrometheusSimple, metrics_prefix: str
) -> None:
    """``kickoffPrometheusSimple`` (API.hs:174-182): serve the metrics at the backend's address.

    Haskell runs ``runPrometheusSimple`` (Prometheus/TCPServer.hs:68-78) as a
    linked ``async``: ``runInLoop`` restarts the server after any failure,
    binding included, waiting 1 s and doubling up to 60 s, the wait reset once
    a run lasts 60 s (Utils.hs:23-51), so a busy port does not stop the node.
    The thread is linked to the registry's owner and cancelled when the
    registry closes.
    """
    server = MetricsServer(
        host=backend.host or "127.0.0.1",
        port=backend.port,
        metrics_prefix=metrics_prefix,
        no_suffix=backend.no_suffix,
    )

    def run_in_loop() -> None:
        delay: float = _RETRY_INITIAL_S
        while True:
            started = time.monotonic()
            try:
                asyncio.run(_serve(server))
            except Exception as exc:  # noqa: BLE001 - runInLoop retries every synchronous failure
                if time.monotonic() - started >= _RETRY_MAX_S:
                    delay = _RETRY_INITIAL_S
                logger.warning(
                    "PrometheusSimple backend stop: %s", exc, extra={"event": "prometheus.stop"}
                )
                _sleep(delay)
                delay = min(delay * 2, _RETRY_MAX_S)

    logger.info(
        "PrometheusSimple backend starting on port %d",
        backend.port,
        extra={"event": "prometheus.start", "port": backend.port},
    )
    registry.fork_linked_thread(PROMETHEUS_SIMPLE_LABEL, run_in_loop)
