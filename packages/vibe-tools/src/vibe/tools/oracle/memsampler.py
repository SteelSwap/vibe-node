"""External memory sampler for the devnet and the preview soak (m7.0.13, VNODE-473).

Implements :class:`vibe.tools.oracle.types.MemSampler`. It runs on the Docker
host, outside the nodes, and every ``interval`` seconds (default 10) it reads,
for each node:

* ``vmrss_kb``: the **current** ``VmRSS`` from ``/proc/<pid>/status`` of the
  node's real process. Never the peak (``VmHWM`` is recorded, but only for
  information): acceptance criterion 6 compares average memory.
* ``stat_rss_bytes``: field 24 (``rss``, in pages) of ``/proc/<pid>/stat``
  times the page size. This is how the Haskell node computes the RSS it
  reports about itself: ``readResourceStatsInternal`` reads ``/proc/self/stat``
  and sets ``rRSS = rss * 4096`` (a fixed 4096, marked ``TODO: this is really
  PAGE_SIZE`` in the source, so the two agree only on a 4 KiB-page host; the
  ``page_size`` column records which) (trace-resources 0.2.4,
  ``Cardano.Logging.Resources.Linux``, ``trace-resources/src/Cardano/Logging/
  Resources/Linux.hs:105-130`` at cardano-node commit ``ca412103``, the source
  the 11.2.4 release notes link for trace-resources 0.2.4). cardano-node 11.2.4
  traces it every second under the ``Resources`` namespace and as the
  ``Mem.resident`` metric (``startResourceTracer``,
  ``cardano-node/src/Cardano/Node/Tracing/Tracers/Resources.hs:19-38``, started
  with ``fromMaybe 1000 (tcResourceFrequency trConfig)`` at
  ``cardano-node/src/Cardano/Node/Tracing/API.hs:107-109``).
* the container's cgroup: v2 ``memory.current`` plus ``anon``, ``file`` and
  ``inactive_file`` from ``memory.stat``; v1 ``memory.usage_in_bytes`` plus
  ``total_rss``, ``total_cache`` and ``total_inactive_file``.
* ``docker_mem_bytes``: what ``docker stats`` shows as memory usage, computed
  from the same cgroup files the way the Docker CLI does it (usage minus
  ``inactive_file`` on v2, minus ``total_inactive_file`` on v1). With
  ``--docker-stats`` the ``docker stats`` output itself is recorded next to it.

Pi may measure RSS, the cgroup or ``docker stats`` (rework plan, conformance
brief risk 7), so all three are recorded and summarised.

Which process is the node (LIVE-7)
----------------------------------

The old metrics sidecar picked the ``uv run`` wrapper, because the wrapper's
command line also contains ``vibe.cardano.node``. Here a node is a container;
the candidates are the container's main process and all its descendants, and:

* a Haskell node is the process whose executable name is ``cardano-node`` and
  whose first argument is ``run``;
* a vibe node is a **Python interpreter** (``python``, ``python3``,
  ``python3.14``, ...) running ``-m vibe.cardano.node`` or the ``vibe-node``
  console script. A ``uv``, ``sh`` or any other wrapper is never selected,
  whatever its command line says.

The executable is read from ``/proc/<pid>/exe`` when the sampler may read it,
and otherwise from ``argv[0]`` and the ``Name:`` line of ``status``. If more
than one process matches, the topmost one (the one whose parent does not
match) is the node; two unrelated matches are an error, never a guess.

The output is one JSON object per node per sample (JSONL), and
:func:`summarize` gives mean, p50, p95 and max per node and per metric over any
window. ``python -m vibe.tools.oracle.memsampler --help`` lists the commands.

This module needs only the Python standard library (3.10 or later), so it runs
with the Docker host's own ``python3`` and ``PYTHONPATH`` pointing at
``packages/vibe-tools/src``.
"""

from __future__ import annotations

import argparse
import bisect
import calendar
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

from vibe.tools.oracle.types import MemReport, MemSample, MemStats, NodeHandle

__all__ = [
    "SUMMARY_METRICS",
    "CgroupMemory",
    "CgroupRef",
    "ContainerNode",
    "MemRow",
    "MemSamplerError",
    "ProcInfo",
    "ProcMemSampler",
    "ResourcesTrace",
    "Stats",
    "compare_with_resources",
    "descendants",
    "docker_stats_usage_bytes",
    "find_node_pid",
    "is_node_process",
    "main",
    "parse_cgroup",
    "parse_memory_stat",
    "parse_resources_trace",
    "parse_stat",
    "parse_status",
    "percentile",
    "read_cgroup_memory",
    "read_rows",
    "scan_processes",
    "summarize",
]

NodeKind = Literal["haskell", "vibe"]

#: Metrics summarised per node (field names of :class:`MemRow`).
SUMMARY_METRICS: tuple[str, ...] = (
    "vmrss_kb",
    "cgroup_current_bytes",
    "cgroup_anon_bytes",
    "docker_mem_bytes",
)

#: The only ``status`` lines kept when a snapshot is recorded: identity and
#: memory. The rest (CPU and memory-node masks, CPU vulnerability and feature
#: flags, signal-queue limits) describes the host, not the process.
_RECORDED_STATUS_KEYS = frozenset(
    "Name State Tgid Pid PPid Uid Gid NStgid NSpid VmPeak VmSize VmHWM VmRSS RssAnon RssFile "
    "RssShmem VmData VmStk VmExe VmLib VmSwap Threads".split()
)

#: ``stat`` field 39 (``processor``, the CPU the task last ran on) is zeroed
#: in a recorded snapshot for the same reason.
_STAT_PROCESSOR_FIELD = 39

_PYTHON_NAME = re.compile(r"^python(\d+(\.\d+)*)?$")


class MemSamplerError(RuntimeError):
    """The node process or its memory could not be read."""


# ---------------------------------------------------------------------------
# /proc parsing
# ---------------------------------------------------------------------------


def parse_status(text: str) -> dict[str, str]:
    """``/proc/<pid>/status`` as a ``key -> value`` map (values stripped)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            out[key] = value.strip()
    return out


def _kb(value: str | None) -> int | None:
    """``"123456 kB"`` -> ``123456``."""
    if not value:
        return None
    number, _, unit = value.partition(" ")
    if unit.strip() not in ("kB", ""):
        raise MemSamplerError(f"unexpected unit in {value!r}")
    return int(number)


@dataclass(frozen=True, slots=True)
class StatFields:
    """The fields of ``/proc/<pid>/stat`` the sampler uses."""

    pid: int
    comm: str
    ppid: int
    rss_pages: int


def parse_stat(text: str) -> StatFields:
    """Parse ``/proc/<pid>/stat``.

    ``comm`` is in parentheses and may itself contain spaces or parentheses, so
    the fields after it are split from the **last** ``)`` (proc(5)). ``rss`` is
    field 24, the same field Haskell's ``readResourceStatsInternal`` takes as
    index 23 of the whitespace-split line (``Linux.hs:116-130``).
    """
    lpar, rpar = text.index("("), text.rindex(")")
    pid = int(text[:lpar])
    comm = text[lpar + 1 : rpar]
    rest = text[rpar + 1 :].split()
    # rest[0] is field 3 (state); field n is rest[n - 3].
    return StatFields(pid=pid, comm=comm, ppid=int(rest[1]), rss_pages=int(rest[21]))


@dataclass(frozen=True, slots=True)
class ProcInfo:
    """One process, as seen in ``/proc``."""

    pid: int
    ppid: int
    name: str  # ``Name:`` in status (the kernel's comm, at most 15 bytes)
    argv: tuple[str, ...]
    exe: str | None  # ``readlink /proc/<pid>/exe``; None when not readable


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace")
    except (FileNotFoundError, ProcessLookupError, PermissionError, NotADirectoryError):
        return None


def _read_proc(proc_root: Path, pid: int) -> ProcInfo | None:
    base = proc_root / str(pid)
    stat = _read_text(base / "stat")
    if stat is None:
        return None
    try:
        fields = parse_stat(stat)
    except (ValueError, IndexError):
        return None
    raw = _read_text(base / "cmdline")
    argv = tuple(a for a in (raw or "").split("\0") if a) if raw is not None else ()
    status = parse_status(_read_text(base / "status") or "")
    try:
        exe: str | None = os.readlink(base / "exe")
    except OSError:
        exe = None
    return ProcInfo(
        pid=pid, ppid=fields.ppid, name=status.get("Name", fields.comm), argv=argv, exe=exe
    )


def scan_processes(proc_root: Path = Path("/proc")) -> dict[int, ProcInfo]:
    """Every process visible under ``proc_root`` (processes that exit meanwhile are skipped)."""
    out: dict[int, ProcInfo] = {}
    for entry in proc_root.iterdir():
        if entry.name.isdigit():
            info = _read_proc(proc_root, int(entry.name))
            if info is not None:
                out[info.pid] = info
    return out


def descendants(procs: Mapping[int, ProcInfo], root: int) -> list[int]:
    """``root`` and all its descendants, breadth first."""
    children: dict[int, list[int]] = {}
    for p in procs.values():
        children.setdefault(p.ppid, []).append(p.pid)
    out, queue = [], [root]
    while queue:
        pid = queue.pop(0)
        if pid in procs:
            out.append(pid)
            queue.extend(sorted(children.get(pid, ())))
    return out


def _basename(path: str | None) -> str:
    return path.rsplit("/", 1)[-1] if path else ""


def _executable_name(p: ProcInfo) -> str:
    """The executable's file name: ``exe`` if readable, else ``argv[0]``, else ``Name``."""
    if p.exe:
        return _basename(p.exe.removesuffix(" (deleted)"))
    if p.argv:
        return _basename(p.argv[0])
    return p.name


def is_node_process(p: ProcInfo, kind: NodeKind) -> bool:
    """Whether ``p`` is the node process itself (not a wrapper) of the given kind."""
    exe = _executable_name(p)
    if kind == "haskell":
        # Nix-built images may run the binary as ``.cardano-node-wrapped``.
        names = {exe, _basename(p.argv[0]) if p.argv else ""}
        is_node = bool(names & {"cardano-node", ".cardano-node-wrapped"})
        return is_node and len(p.argv) > 1 and p.argv[1] == "run"
    if not _PYTHON_NAME.match(exe):
        return False
    args = p.argv[1:]
    if any(a == "-m" and b == "vibe.cardano.node" for a, b in zip(args, args[1:], strict=False)):
        return True
    # The console script: the kernel runs ``python /path/bin/vibe-node ...``.
    return bool(args) and _basename(args[0]) == "vibe-node"


def find_node_pid(procs: Mapping[int, ProcInfo], root: int, kind: NodeKind) -> int:
    """The node process among ``root`` and its descendants (LIVE-7).

    Raises :class:`MemSamplerError` when none matches, or when two matches are
    not ancestor and descendant of each other.
    """
    tree = descendants(procs, root)
    matches = [pid for pid in tree if is_node_process(procs[pid], kind)]
    if not matches:
        shown = "; ".join(f"{pid}: {' '.join(procs[pid].argv) or procs[pid].name}" for pid in tree)
        raise MemSamplerError(f"no {kind} node process under pid {root} ({shown})")
    match_set = set(matches)
    top = [pid for pid in matches if procs[pid].ppid not in match_set]
    if len(top) != 1:
        raise MemSamplerError(f"ambiguous {kind} node processes under pid {root}: {top}")
    return top[0]


# ---------------------------------------------------------------------------
# cgroup parsing
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CgroupRef:
    """Where a process's memory cgroup is: version and path below the mount."""

    version: Literal[1, 2]
    path: str


def parse_cgroup(text: str) -> CgroupRef:
    """Parse ``/proc/<pid>/cgroup`` (cgroups(7)).

    A v1 hierarchy with the ``memory`` controller wins (hybrid hosts keep memory
    on v1); otherwise the unified ``0::<path>`` line is used.
    """
    unified: str | None = None
    for line in text.splitlines():
        parts = line.split(":", 2)
        if len(parts) != 3:
            continue
        hid, controllers, path = parts
        if "memory" in controllers.split(","):
            return CgroupRef(version=1, path=path)
        if hid == "0" and controllers == "":
            unified = path
    if unified is None:
        raise MemSamplerError("no memory cgroup in /proc/<pid>/cgroup")
    return CgroupRef(version=2, path=unified)


def parse_memory_stat(text: str) -> dict[str, int]:
    """``memory.stat`` (v1 or v2): ``key value`` lines."""
    out: dict[str, int] = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        if value.strip().lstrip("-").isdigit():
            out[key] = int(value)
    return out


@dataclass(frozen=True, slots=True)
class CgroupMemory:
    """A cgroup's memory, normalised over v1 and v2."""

    version: Literal[1, 2]
    path: str
    current_bytes: int  # v2 memory.current; v1 memory.usage_in_bytes
    anon_bytes: int | None  # v2 anon; v1 total_rss
    file_bytes: int | None  # v2 file; v1 total_cache
    inactive_file_bytes: int | None  # v2 inactive_file; v1 total_inactive_file


def _cgroup_dir(cgroup_root: Path, ref: CgroupRef) -> Path:
    rel = ref.path.lstrip("/")
    return cgroup_root / "memory" / rel if ref.version == 1 else cgroup_root / rel


def read_cgroup_memory(cgroup_root: Path, ref: CgroupRef) -> CgroupMemory:
    """Read the memory files of the cgroup ``ref`` below ``cgroup_root``."""
    d = _cgroup_dir(cgroup_root, ref)
    try:
        if ref.version == 2:
            current = int((d / "memory.current").read_text())
            stat = parse_memory_stat((d / "memory.stat").read_text())
            keys = ("anon", "file", "inactive_file")
        else:
            current = int((d / "memory.usage_in_bytes").read_text())
            stat = parse_memory_stat((d / "memory.stat").read_text())
            keys = ("total_rss", "total_cache", "total_inactive_file")
    except OSError as exc:
        raise MemSamplerError(f"cannot read cgroup {d}: {exc}") from exc
    anon, file_, inactive = (stat.get(k) for k in keys)
    return CgroupMemory(ref.version, ref.path, current, anon, file_, inactive)


def docker_stats_usage_bytes(mem: CgroupMemory) -> int:
    """The memory usage ``docker stats`` shows for this cgroup.

    The Docker CLI subtracts the inactive page cache from the cgroup usage:
    ``inactive_file`` on v2 and ``total_inactive_file`` on v1, when present
    and smaller than the usage (docker/cli ``calculateMemUsageUnixNoCache``).
    """
    inactive = mem.inactive_file_bytes
    if inactive is not None and inactive < mem.current_bytes:
        return mem.current_bytes - inactive
    return mem.current_bytes


# ---------------------------------------------------------------------------
# Samples
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MemRow:
    """One sample of one node: a JSONL line of the sampler's output."""

    ts: float
    node: str
    kind: str
    pid: int | None
    vmrss_kb: int | None = None
    vmhwm_kb: int | None = None
    stat_rss_bytes: int | None = None
    page_size: int | None = None
    cgroup_version: int | None = None
    cgroup_path: str | None = None
    cgroup_current_bytes: int | None = None
    cgroup_anon_bytes: int | None = None
    cgroup_file_bytes: int | None = None
    cgroup_inactive_file_bytes: int | None = None
    docker_mem_bytes: int | None = None
    docker_stats_mem: str | None = None  # the ``docker stats`` MemUsage text, without the limit
    error: str | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)

    @classmethod
    def from_dict(cls, d: Mapping[str, object]) -> MemRow:
        names = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in names})  # type: ignore[arg-type]

    def as_sample(self) -> MemSample:
        if self.vmrss_kb is None:
            raise MemSamplerError(f"{self.node}: {self.error or 'no sample'}")
        return MemSample(
            node=self.node,
            ts=self.ts,
            vmrss_kb=self.vmrss_kb,
            cgroup_anon_bytes=self.cgroup_anon_bytes,
        )


def read_rows(lines: Iterable[str]) -> list[MemRow]:
    """Parse the sampler's JSONL output (blank lines skipped)."""
    return [MemRow.from_dict(json.loads(line)) for line in lines if line.strip()]


class ContainerNode:
    """A node running in a Docker container, as a :class:`~vibe.tools.oracle.types.NodeHandle`.

    :meth:`pid` is the real node process (never a wrapper): the container's
    main process from ``docker inspect`` and :func:`find_node_pid` over its
    descendants. The devnet harness's own handles can replace this class; the
    sampler only calls ``name``, ``kind`` and ``pid()``.
    """

    def __init__(
        self,
        name: str,
        kind: NodeKind,
        container: str,
        *,
        proc_root: Path = Path("/proc"),
        docker: str = "docker",
        socket_path: str = "",
        n2n_addr: tuple[str, int] = ("", 0),
    ) -> None:
        self.name, self.kind, self.container = name, kind, container
        self.proc_root, self.docker = proc_root, docker
        self.socket_path, self.n2n_addr = socket_path, n2n_addr

    def _docker(self, *args: str) -> str:
        res = subprocess.run(
            [self.docker, *args], capture_output=True, text=True, timeout=60, check=False
        )
        if res.returncode != 0:
            raise MemSamplerError(f"docker {' '.join(args)}: {res.stderr.strip()}")
        return res.stdout.strip()

    def root_pid(self) -> int:
        """The container's main process, in the host's PID namespace."""
        pid = int(self._docker("inspect", "-f", "{{.State.Pid}}", self.container) or 0)
        if pid <= 0:
            raise MemSamplerError(f"container {self.container} is not running")
        return pid

    def pid(self) -> int:
        return find_node_pid(scan_processes(self.proc_root), self.root_pid(), self.kind)

    def kill(self, signal: str = "KILL") -> None:
        """Signal the container's main process (``docker kill``)."""
        self._docker("kill", "--signal", signal, self.container)

    def restart(self) -> None:
        self._docker("restart", self.container)


class ProcMemSampler:
    """:class:`~vibe.tools.oracle.types.MemSampler` over ``/proc`` and the cgroup filesystem."""

    def __init__(
        self,
        proc_root: Path = Path("/proc"),
        cgroup_root: Path = Path("/sys/fs/cgroup"),
        *,
        clock: Callable[[], float] = time.time,
        page_size: int | None = None,
    ) -> None:
        self.proc_root, self.cgroup_root, self.clock = proc_root, cgroup_root, clock
        self.page_size = page_size or os.sysconf("SC_PAGE_SIZE")
        self.rows: list[MemRow] = []

    def read(self, node: str, kind: str, pid: int) -> MemRow:
        """Read one sample of process ``pid`` (raises if the process is gone)."""
        ts = self.clock()
        base = self.proc_root / str(pid)
        status_text, stat_text = _read_text(base / "status"), _read_text(base / "stat")
        cgroup_text = _read_text(base / "cgroup")
        if status_text is None or stat_text is None or cgroup_text is None:
            raise MemSamplerError(f"process {pid} is gone or unreadable")
        status = parse_status(status_text)
        mem = read_cgroup_memory(self.cgroup_root, parse_cgroup(cgroup_text))
        return MemRow(
            ts=ts,
            node=node,
            kind=kind,
            pid=pid,
            vmrss_kb=_kb(status.get("VmRSS")),
            vmhwm_kb=_kb(status.get("VmHWM")),
            stat_rss_bytes=parse_stat(stat_text).rss_pages * self.page_size,
            page_size=self.page_size,
            cgroup_version=mem.version,
            cgroup_path=mem.path,
            cgroup_current_bytes=mem.current_bytes,
            cgroup_anon_bytes=mem.anon_bytes,
            cgroup_file_bytes=mem.file_bytes,
            cgroup_inactive_file_bytes=mem.inactive_file_bytes,
            docker_mem_bytes=docker_stats_usage_bytes(mem),
        )

    def sample_row(self, node: NodeHandle) -> MemRow:
        """One row for a node handle; failures become a row with ``error`` set."""
        name, kind = node.name, node.kind
        try:
            row = self.read(name, kind, node.pid())
        except (MemSamplerError, OSError, ValueError, subprocess.SubprocessError) as exc:
            row = MemRow(ts=self.clock(), node=name, kind=kind, pid=None, error=str(exc))
        self.rows.append(row)
        return row

    def sample(self, node: NodeHandle) -> MemSample:
        """``MemSampler.sample``: the node's current VmRSS and cgroup anonymous memory."""
        return self.sample_row(node).as_sample()

    def report(self, since: float, until: float) -> MemReport:
        """``MemSampler.report``: mean, p95 and max VmRSS per node in ``[since, until]``."""
        per_node: dict[str, MemStats] = {}
        for node, metrics in summarize(self.rows, since, until).items():
            s = metrics.get("vmrss_kb")
            if s is not None:
                per_node[node] = MemStats(
                    samples=s.samples, mean_kb=s.mean, p95_kb=s.p95, max_kb=int(s.max)
                )
        return MemReport(since=since, until=until, per_node=per_node)


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------


def percentile(sorted_values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile of already sorted values (``p`` in ``(0, 100]``)."""
    if not sorted_values:
        raise ValueError("no values")
    rank = max(1, math.ceil(p / 100 * len(sorted_values)))
    return sorted_values[rank - 1]


@dataclass(frozen=True, slots=True)
class Stats:
    """Summary of one metric of one node over a window."""

    samples: int
    mean: float
    p50: float
    p95: float
    max: float


def _stats(values: Sequence[float]) -> Stats:
    s = sorted(values)
    return Stats(len(s), sum(s) / len(s), percentile(s, 50), percentile(s, 95), s[-1])


def summarize(
    rows: Iterable[MemRow], since: float | None = None, until: float | None = None
) -> dict[str, dict[str, Stats]]:
    """Mean, p50, p95 and max of each :data:`SUMMARY_METRICS` per node in ``[since, until]``.

    Rows with an error, and metrics a row does not have, are left out.
    """
    values: dict[str, dict[str, list[float]]] = {}
    for r in rows:
        if r.error or (since is not None and r.ts < since) or (until is not None and r.ts > until):
            continue
        per = values.setdefault(r.node, {})
        for m in SUMMARY_METRICS:
            v = getattr(r, m)
            if v is not None:
                per.setdefault(m, []).append(float(v))
    return {node: {m: _stats(v) for m, v in per.items()} for node, per in values.items()}


# ---------------------------------------------------------------------------
# The Haskell node's own RSS (the control)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ResourcesTrace:
    """One ``Resources`` trace of cardano-node: its own RSS at time ``ts``."""

    ts: float
    rss_bytes: int


def _parse_at(at: str) -> float:
    """trace-dispatcher's ``at`` (RFC 3339 UTC, up to nanoseconds) -> epoch seconds."""
    m = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?Z$", at)
    if not m:
        raise ValueError(f"bad timestamp {at!r}")
    base = calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%S"))
    frac = float("0." + m.group(2)) if m.group(2) else 0.0
    return base + frac


def parse_resources_trace(lines: Iterable[str]) -> list[ResourcesTrace]:
    """The ``Resources`` traces in cardano-node's machine-format stdout.

    The message is ``ResourceStats``'s ``forMachine`` (``kind`` =
    ``ResourceStats``, ``RSS`` in bytes; trace-resources 0.2.4
    ``Cardano.Logging.Resources.Types``, ``Types.hs:102-118``) in namespace
    ``Resources``. Lines that are not JSON traces are skipped.
    """
    out: list[ResourcesTrace] = []
    for line in lines:
        start = line.find("{")
        if start < 0:
            continue
        try:
            msg = json.loads(line[start:])
        except ValueError:
            continue
        data = msg.get("data") if isinstance(msg, dict) else None
        if not isinstance(data, dict) or data.get("kind") != "ResourceStats" or "RSS" not in data:
            continue
        out.append(ResourcesTrace(ts=_parse_at(msg["at"]), rss_bytes=int(data["RSS"])))
    return out


def compare_with_resources(
    rows: Iterable[MemRow], traces: Sequence[ResourcesTrace], max_skew: float = 0.5
) -> list[dict[str, float]]:
    """Pair each sample with the node's nearest ``Resources`` trace.

    Returns, for every sample with a trace at most ``max_skew`` seconds away,
    the sampler's VmRSS in bytes, the node's own RSS and their relative
    difference (``|sampler - node| / node``).
    """
    ordered = sorted(traces, key=lambda t: t.ts)
    stamps = [t.ts for t in ordered]
    out: list[dict[str, float]] = []
    for r in rows:
        if r.vmrss_kb is None or not ordered:
            continue
        i = bisect.bisect_left(stamps, r.ts)
        near = min(
            (ordered[j] for j in (i - 1, i) if 0 <= j < len(ordered)),
            key=lambda t: abs(t.ts - r.ts),
        )
        if abs(near.ts - r.ts) > max_skew:
            continue
        mine = r.vmrss_kb * 1024
        out.append(
            {
                "ts": r.ts,
                "skew_s": near.ts - r.ts,
                "sampler_bytes": mine,
                "haskell_bytes": near.rss_bytes,
                "rel_diff": abs(mine - near.rss_bytes) / near.rss_bytes,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Snapshots: recorded /proc and cgroup files (test fixtures) plus ps
# ---------------------------------------------------------------------------


def _ps_rss_kb(pid: int) -> int | None:
    if shutil.which("ps") is None:
        return None
    res = subprocess.run(
        ["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True, check=False
    )
    return int(res.stdout.strip()) if res.returncode == 0 and res.stdout.strip() else None


def _copy(src: Path, dst: Path, transform: Callable[[str], str] | None = None) -> None:
    text = _read_text(src)
    if text is None:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(transform(text) if transform else text)


def _recorded_status(status: str) -> str:
    keep = [
        line for line in status.splitlines() if line.partition(":")[0] in _RECORDED_STATUS_KEYS
    ]
    return "\n".join(keep) + "\n"


def _recorded_stat(stat: str) -> str:
    rpar = stat.rindex(")")
    rest = stat[rpar + 1 :].split()
    rest[_STAT_PROCESSOR_FIELD - 3] = "0"
    return stat[: rpar + 1] + " " + " ".join(rest) + "\n"


def snapshot(
    nodes: Sequence[ContainerNode], sampler: ProcMemSampler, out: Path
) -> dict[str, object]:
    """Record each node's process tree and memory files under ``out`` and check them with ``ps``.

    ``out/proc`` and ``out/cgroup`` mirror ``/proc`` and ``/sys/fs/cgroup`` for
    just these processes (``status`` reduced to identity and memory lines and
    ``stat`` with its ``processor`` field zeroed: nothing about the host),
    so a test can point :class:`ProcMemSampler` and :func:`find_node_pid` at
    them. ``out/snapshot.json`` records, per node, the processes, the selected
    pid, ``ps -o rss=`` read just before and just after the sampler's own read,
    and the sampler's row.
    """
    procs = scan_processes(sampler.proc_root)
    result: dict[str, object] = {"page_size": sampler.page_size, "nodes": {}}
    for node in nodes:
        entry: dict[str, object] = {"kind": node.kind}
        try:
            root = node.root_pid()
            tree = descendants(procs, root)
            entry["root_pid"] = root
            entry["processes"] = [
                {
                    "pid": p,
                    "ppid": procs[p].ppid,
                    "name": procs[p].name,
                    "argv": list(procs[p].argv),
                }
                for p in tree
            ]
            pid = find_node_pid(procs, root, node.kind)
            entry["node_pid"] = pid
            for p in tree:
                src, dst = sampler.proc_root / str(p), out / "proc" / str(p)
                _copy(src / "status", dst / "status", _recorded_status)
                _copy(src / "stat", dst / "stat", _recorded_stat)
                for name in ("cmdline", "cgroup"):
                    _copy(src / name, dst / name)
            before = _ps_rss_kb(pid)
            row = sampler.read(node.name, node.kind, pid)
            after = _ps_rss_kb(pid)
            entry["ps_rss_kb_before"], entry["ps_rss_kb_after"] = before, after
            entry["row"] = asdict(row)
            ref = parse_cgroup((sampler.proc_root / str(pid) / "cgroup").read_text())
            src_dir = _cgroup_dir(sampler.cgroup_root, ref)
            dst_dir = _cgroup_dir(out / "cgroup", ref)
            for name in ("memory.current", "memory.stat", "memory.usage_in_bytes"):
                _copy(src_dir / name, dst_dir / name)
        except (MemSamplerError, OSError, ValueError) as exc:
            entry["error"] = str(exc)
        result["nodes"][node.name] = entry  # type: ignore[index]
    out.mkdir(parents=True, exist_ok=True)
    (out / "snapshot.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    return result


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _parse_node(spec: str, proc_root: Path, docker: str) -> ContainerNode:
    """``NAME=KIND:CONTAINER`` -> a :class:`ContainerNode`."""
    name, sep, rest = spec.partition("=")
    kind, sep2, container = rest.partition(":")
    if not (sep and sep2 and name and container) or kind not in ("haskell", "vibe"):
        raise argparse.ArgumentTypeError(f"--node wants NAME=haskell|vibe:CONTAINER, got {spec!r}")
    return ContainerNode(name, kind, container, proc_root=proc_root, docker=docker)  # type: ignore[arg-type]


def _docker_stats(docker: str, nodes: Sequence[ContainerNode]) -> dict[str, str]:
    """``docker stats --no-stream`` memory usage per container, without the limit."""
    res = subprocess.run(
        [
            docker,
            "stats",
            "--no-stream",
            "--format",
            "{{.ID}}\t{{.Name}}\t{{.MemUsage}}",
            *(n.container for n in nodes),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    usage: dict[str, str] = {}
    for line in res.stdout.splitlines():
        cid, name, mem = (line.split("\t") + ["", "", ""])[:3]
        if not cid:
            continue  # an empty ID would prefix-match every container
        for n in nodes:
            if (
                n.container in (cid, name)
                or cid.startswith(n.container)
                or n.container.startswith(cid)
            ):
                usage[n.name] = mem.split(" / ")[0].strip()
    return usage


def _cmd_sample(args: argparse.Namespace) -> int:
    nodes = [_parse_node(s, args.proc_root, args.docker) for s in args.node]
    sampler = ProcMemSampler(args.proc_root, args.cgroup_root)
    deadline = None if args.duration is None else time.monotonic() + args.duration
    args.out.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with args.out.open("a") as fh:
        while True:
            tick = time.monotonic()
            stats = _docker_stats(args.docker, nodes) if args.docker_stats else {}
            for node in nodes:
                row = sampler.sample_row(node)
                if node.name in stats:
                    row = MemRow.from_dict({**asdict(row), "docker_stats_mem": stats[node.name]})
                fh.write(row.to_json() + "\n")
            fh.flush()
            sampler.rows.clear()  # the file is the record; keep memory flat over long soaks
            n += 1
            if (args.count is not None and n >= args.count) or (
                deadline is not None and time.monotonic() >= deadline
            ):
                return 0
            time.sleep(max(0.0, args.interval - (time.monotonic() - tick)))


def _cmd_snapshot(args: argparse.Namespace) -> int:
    nodes = [_parse_node(s, args.proc_root, args.docker) for s in args.node]
    result = snapshot(nodes, ProcMemSampler(args.proc_root, args.cgroup_root), args.out)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if all("error" not in e for e in result["nodes"].values()) else 1  # type: ignore[union-attr]


def _resources_check(
    rows: list[MemRow], spec: str, tolerance: float
) -> tuple[str, dict[str, object]]:
    name, _, path = spec.partition("=")
    traces = parse_resources_trace(Path(path).read_text(errors="replace").splitlines())
    pairs = compare_with_resources([r for r in rows if r.node == name], traces)
    diffs = sorted(p["rel_diff"] for p in pairs)
    within = sum(1 for d in diffs if d <= tolerance)
    return name, {
        "resources_traces": len(traces),
        "pairs": len(pairs),
        "within_tolerance": within,
        "tolerance": tolerance,
        "rel_diff_p50": percentile(diffs, 50) if diffs else None,
        "rel_diff_p95": percentile(diffs, 95) if diffs else None,
        "rel_diff_max": diffs[-1] if diffs else None,
        "ok": bool(pairs) and within == len(pairs),
    }


def _ps_check(snapshot_dir: Path) -> dict[str, object]:
    snap = json.loads((snapshot_dir / "snapshot.json").read_text())
    out: dict[str, object] = {}
    for name, e in snap["nodes"].items():
        if "row" not in e:
            out[name] = {"ok": False, "error": e.get("error")}
            continue
        ps = [v for v in (e["ps_rss_kb_before"], e["ps_rss_kb_after"]) if v is not None]
        rss = e["row"]["vmrss_kb"]
        root = next(p for p in e["processes"] if p["pid"] == e["root_pid"])
        out[name] = {
            "root_pid": e["root_pid"],
            "root_argv0": (root["argv"] or [root["name"]])[0],
            "node_pid": e["node_pid"],
            "node_argv": e["processes"][[p["pid"] for p in e["processes"]].index(e["node_pid"])][
                "argv"
            ],
            "vmrss_kb": rss,
            "ps_rss_kb": [e["ps_rss_kb_before"], e["ps_rss_kb_after"]],
            # ps reads the same counter; the sampler's read lies between the two ps reads.
            "ok": bool(ps) and min(ps) <= rss <= max(ps),
        }
    return out


def _tip_agreement(path: Path) -> dict[str, object]:
    """The criterion-7 part of an m7.0.7 tip-monitor ``summary.json`` (vibe.tools.oracle.tipmon)."""
    s = json.loads(path.read_text())
    keys = (
        "verdict",
        "verdict_rule",
        "verdicts",
        "classes",
        "failures_by_kind",
        "windows",
        "started",
        "ended",
        "interrupted",
    )
    out: dict[str, object] = {k: s.get(k) for k in keys}
    # The window judgement's counts (summary format 3); None for older or sampled runs.
    window = s.get("window") or {}
    out["window_classes"] = window.get("classes")
    out["watchdog_trips"] = s.get("watchdog", {}).get("trip_count")
    out["source"] = path.name
    return out


def _cmd_report(args: argparse.Namespace) -> int:
    rows = read_rows(args.samples.read_text().splitlines())
    summary = summarize(rows, args.since, args.until)
    good = [r.ts for r in rows if not r.error]
    report: dict[str, object] = {
        "since": args.since if args.since is not None else (min(good) if good else None),
        "until": args.until if args.until is not None else (max(good) if good else None),
        "rows": len(rows),
        "error_rows": sum(1 for r in rows if r.error),
        "summary": {n: {m: asdict(s) for m, s in per.items()} for n, per in summary.items()},
        "haskell_resources_check": dict(
            _resources_check(rows, s, args.tolerance) for s in args.resources
        ),
        "ps_check": {d.name: _ps_check(d) for d in args.snapshot},
        "tip_agreement": _tip_agreement(args.tip_summary) if args.tip_summary else None,
    }
    text = json.dumps(report, indent=2, sort_keys=True)
    if args.out:
        args.out.write_text(text + "\n")
    print(text)
    checks = [c["ok"] for c in report["haskell_resources_check"].values()]  # type: ignore[union-attr]
    checks += [c["ok"] for d in report["ps_check"].values() for c in d.values()]  # type: ignore[union-attr]
    return 0 if all(checks) else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m vibe.tools.oracle.memsampler", description=__doc__.split("\n")[0]
    )
    parser.add_argument("--proc-root", type=Path, default=Path("/proc"))
    parser.add_argument("--cgroup-root", type=Path, default=Path("/sys/fs/cgroup"))
    parser.add_argument("--docker", default="docker", help="docker CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    node_help = "NAME=haskell|vibe:CONTAINER (repeatable)"
    p = sub.add_parser("sample", help="sample every --interval seconds into a JSONL file")
    p.add_argument("--node", action="append", required=True, help=node_help)
    p.add_argument("--interval", type=float, default=10.0)
    p.add_argument("--duration", type=float, help="seconds (default: until killed)")
    p.add_argument("--count", type=int, help="stop after this many rounds")
    p.add_argument(
        "--docker-stats", action="store_true", help="also record `docker stats` memory usage"
    )
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=_cmd_sample)

    p = sub.add_parser(
        "snapshot", help="record /proc and cgroup files of each node and check VmRSS with ps"
    )
    p.add_argument("--node", action="append", required=True, help=node_help)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=_cmd_snapshot)

    p = sub.add_parser(
        "report", help="summarise samples; check against Resources traces and ps snapshots"
    )
    p.add_argument("--samples", type=Path, required=True)
    p.add_argument("--since", type=float)
    p.add_argument("--until", type=float)
    p.add_argument(
        "--resources",
        action="append",
        default=[],
        help="NAME=cardano-node stdout log (repeatable)",
    )
    p.add_argument(
        "--snapshot",
        action="append",
        default=[],
        type=Path,
        help="snapshot directory (repeatable)",
    )
    p.add_argument(
        "--tolerance", type=float, default=0.01, help="Resources check tolerance (default 1%%)"
    )
    p.add_argument(
        "--tip-summary",
        type=Path,
        help="summary.json of the tip monitor (vibe.tools.oracle.tipmon), for tip_agreement",
    )
    p.add_argument("--out", type=Path)
    p.set_defaults(func=_cmd_report)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
