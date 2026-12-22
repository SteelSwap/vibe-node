"""The external memory sampler (m7.0.13): recorded devnet files, checked against oracles.

Everything under ``recorded/`` comes from one devnet run on the devnet host
(two cardano-node 11.2.4 block producers plus ``vibe-uv-standin``, vibe-node
started as ``uv run python -m vibe.cardano.node``; cgroup v2) through
``infra/devnet/scripts/memsoak.sh``:

* ``snapshot/``: ``memsampler snapshot`` at the end of the run. ``proc/`` and
  ``cgroup/`` mirror ``/proc`` and ``/sys/fs/cgroup`` for every process of
  every node (``status`` without the host CPU/memory-node lines), and
  ``snapshot.json`` holds ``ps -o rss=`` of the selected process, read just
  before and just after the sampler's own read.
* ``samples.jsonl``: the first rounds of the run's 10-second samples.
* ``haskell-node-1.resources.log``: haskell-node-1's own ``Resources`` traces
  (``RSS`` = ``/proc/self/stat`` rss x 4096; trace-resources 0.2.4,
  ``Cardano.Logging.Resources.Linux.readResourceStatsInternal``) over the
  same minutes, from the node's stdout.

The oracles are ``ps`` (vibe-node) and the Haskell node's own ``Resources``
trace (cardano-node). No test compares the sampler with itself.
"""

from __future__ import annotations

import ast
import json
import statistics
from dataclasses import replace
from pathlib import Path

import pytest

from vibe.tools.oracle import memsampler
from vibe.tools.oracle.memsampler import (
    ContainerNode,
    MemSamplerError,
    ProcMemSampler,
    compare_with_resources,
    find_node_pid,
    parse_cgroup,
    parse_resources_trace,
    parse_stat,
    percentile,
    read_rows,
    scan_processes,
    summarize,
)
from vibe.tools.oracle.types import MemSampler, NodeHandle

RECORDED = Path(__file__).parent / "recorded"
SNAP = RECORDED / "snapshot"


def _snapshot() -> dict:
    return json.loads((SNAP / "snapshot.json").read_text())


def _sampler() -> ProcMemSampler:
    return ProcMemSampler(SNAP / "proc", SNAP / "cgroup", page_size=_snapshot()["page_size"])


def test_runs_on_host_python_310():
    """The sampler runs on the Docker host's own python3 (3.10 or later), with the contract."""
    oracle = Path(memsampler.__file__).parent
    for name in ("memsampler.py", "types.py"):
        ast.parse((oracle / name).read_text(), feature_version=(3, 10))


def test_contracts():
    assert isinstance(ProcMemSampler(), MemSampler)
    assert isinstance(ContainerNode("n", "vibe", "c"), NodeHandle)


@pytest.mark.golden
def test_selects_python_child_not_uv_wrapper():
    """LIVE-7: the container's main process is ``uv run``; the node is its python child."""
    e = _snapshot()["nodes"]["vibe-uv-standin"]
    procs = scan_processes(SNAP / "proc")
    root = procs[e["root_pid"]]
    assert root.argv[0] == "uv" and "vibe.cardano.node" in root.argv
    pid = find_node_pid(procs, e["root_pid"], "vibe")
    assert pid == e["node_pid"] != e["root_pid"]
    assert procs[pid].ppid == e["root_pid"]
    assert procs[pid].argv[1:] == ("-m", "vibe.cardano.node")
    with pytest.raises(MemSamplerError):
        find_node_pid(procs, e["root_pid"], "haskell")


def _fake_proc(root: Path, procs: dict[int, tuple[int, str, list[str]]]) -> Path:
    """A minimal ``/proc``: ``stat``, ``status`` and ``cmdline`` per process."""
    for pid, (ppid, name, argv) in procs.items():
        d = root / str(pid)
        d.mkdir(parents=True)
        rest = " ".join(["0"] * 49)
        (d / "stat").write_text(f"{pid} ({name}) S {ppid} {rest}\n")
        (d / "status").write_text(f"Name:\t{name}\nPPid:\t{ppid}\n")
        (d / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in argv))
    return root


RUN_ARGS = [
    "run",
    "--config",
    "/env/configuration.yaml",
    "--topology",
    "/env/node-data/node3/topology.json",
    "--database-path",
    "/data/db",
]


def test_selects_the_run_command_line_of_the_devnet_services(tmp_path):
    """The devnet start-up since m7.2.9 (infra/devnet/docker-compose.yml).

    ``vibe-uv-standin``: the ``uv run`` wrapper's python child, now with the
    ``run`` flags. ``vibe-node``: the venv's python as the container's main
    process, with the flags and pool keys of the Haskell nodes.
    """
    proc = _fake_proc(
        tmp_path / "proc",
        {
            10: (
                0,
                "uv",
                [
                    "uv",
                    "run",
                    "--frozen",
                    "--no-sync",
                    "python",
                    "-m",
                    "vibe.cardano.node",
                    *RUN_ARGS,
                ],
            ),
            11: (10, "python", ["/app/.venv/bin/python", "-m", "vibe.cardano.node", *RUN_ARGS]),
            20: (
                0,
                "python",
                [
                    "/app/.venv/bin/python",
                    "-m",
                    "vibe.cardano.node",
                    *RUN_ARGS,
                    "--shelley-vrf-key",
                    "/env/pools-keys/pool3/vrf.skey",
                ],
            ),
        },
    )
    procs = scan_processes(proc)
    assert procs[11].argv[3] == "run"
    assert find_node_pid(procs, 10, "vibe") == 11
    assert find_node_pid(procs, 20, "vibe") == 20
    with pytest.raises(MemSamplerError):
        find_node_pid(procs, 10, "haskell")


@pytest.mark.golden
@pytest.mark.parametrize("node", ["haskell-node-1", "haskell-node-2"])
def test_selects_cardano_node(node):
    e = _snapshot()["nodes"][node]
    procs = scan_processes(SNAP / "proc")
    pid = find_node_pid(procs, e["root_pid"], "haskell")
    assert pid == e["node_pid"]
    assert procs[pid].argv[1] == "run"


@pytest.mark.golden
def test_haskell_node_is_the_run_command():
    """Only ``cardano-node run`` is the node; ``version`` and the other commands are not.

    cardano-node's top-level parser (``cardano-node/app/cardano-node.hs:73-78``)
    offers ``run`` (``nodeCLIParser``, ``Cardano/Node/Parsers.hs:53-60``),
    ``trace-documentation``, ``version`` (``cardano-node.hs:91-109``) and the
    config commands. Under a wrapper that first runs ``cardano-node version``
    and then the recorded node, the node must still be selected.
    """
    e = _snapshot()["nodes"]["haskell-node-1"]
    procs = scan_processes(SNAP / "proc")
    node = procs[e["node_pid"]]
    wrapper = memsampler.ProcInfo(pid=1, ppid=0, name="sh", argv=("/bin/sh", "-c", "x"), exe=None)
    version = memsampler.ProcInfo(
        pid=2, ppid=1, name="cardano-node", argv=("cardano-node", "version"), exe=None
    )
    tree = {1: wrapper, 2: version, node.pid: replace(node, ppid=1)}
    assert find_node_pid(tree, 1, "haskell") == node.pid


@pytest.mark.golden
@pytest.mark.parametrize("node", ["vibe-uv-standin", "haskell-node-1", "haskell-node-2"])
def test_vmrss_equals_ps(node):
    """Acceptance: the sampler's VmRSS equals ``ps -o rss -p <pid>`` of the node process.

    In haskell-node-1's recording the peak (``VmHWM`` 131,996 kB) differs from
    the current RSS (130,276 kB = ``ps``), so sampling the peak instead of the
    current value (EVID-9) fails here.
    """
    e = _snapshot()["nodes"][node]
    row = _sampler().read(node, e["kind"], e["node_pid"])
    ps = [e["ps_rss_kb_before"], e["ps_rss_kb_after"]]
    assert min(ps) <= row.vmrss_kb <= max(ps)
    # ps and VmRSS read the same counter as Haskell's rss field: pages x page size.
    assert row.stat_rss_bytes == row.vmrss_kb * 1024


@pytest.mark.golden
@pytest.mark.parametrize("node", ["haskell-node-1", "haskell-node-2", "vibe-uv-standin"])
def test_cgroup_v2_recorded(node):
    e = _snapshot()["nodes"][node]
    ref = parse_cgroup((SNAP / "proc" / str(e["node_pid"]) / "cgroup").read_text())
    assert ref.version == 2 and ref.path.startswith("/") and ref.path.endswith(".scope")
    row = _sampler().read(node, e["kind"], e["node_pid"])
    stat_lines = dict(
        line.split(" ", 1)
        for line in (SNAP / "cgroup" / ref.path.lstrip("/") / "memory.stat")
        .read_text()
        .splitlines()
    )
    current = int((SNAP / "cgroup" / ref.path.lstrip("/") / "memory.current").read_text())
    assert row.cgroup_current_bytes == current
    assert row.cgroup_anon_bytes == int(stat_lines["anon"])
    # docker stats: usage minus inactive_file (docker/cli calculateMemUsageUnixNoCache).
    assert row.docker_mem_bytes == current - int(stat_lines["inactive_file"])


def test_cgroup_v1_lines():
    """On cgroup v1 and hybrid hosts the memory controller's hierarchy wins over ``0::``.

    The devnet host is cgroup v2 only, so no v1 file could be recorded; the
    lines follow cgroups(7) (``hierarchy-ID:controller-list:cgroup-path``).
    """
    hybrid = (
        "12:memory:/docker/abc\n4:cpu,cpuacct:/docker/abc\n0::/system.slice/docker-abc.scope\n"
    )
    ref = parse_cgroup(hybrid)
    assert (ref.version, ref.path) == (1, "/docker/abc")


@pytest.mark.golden
def test_haskell_rss_matches_resources_trace():
    """cardano-node acceptance: the sampler's VmRSS equals the node's own Resources RSS within 1%."""
    rows = [
        r
        for r in read_rows((RECORDED / "samples.jsonl").read_text().splitlines())
        if r.node == "haskell-node-1"
    ]
    traces = parse_resources_trace(
        (RECORDED / "haskell-node-1.resources.log").read_text().splitlines()
    )
    pairs = compare_with_resources(rows, traces)
    assert len(pairs) >= len(rows) - 1 > 10
    assert max(p["rel_diff"] for p in pairs) <= 0.01


def test_stat_rss_field_as_haskell_reads_it():
    """``rss`` is index 23 of the whitespace-split ``/proc/self/stat`` (``Linux.hs:116-130``)."""
    e = _snapshot()["nodes"]["haskell-node-1"]
    text = (SNAP / "proc" / str(e["node_pid"]) / "stat").read_text()
    assert parse_stat(text).rss_pages == int(text.split()[23])


@pytest.mark.golden
def test_summary_on_recorded_samples():
    rows = read_rows((RECORDED / "samples.jsonl").read_text().splitlines())
    summary = summarize(rows)
    for node in ("haskell-node-1", "haskell-node-2", "vibe-uv-standin"):
        vm = [r.vmrss_kb for r in rows if r.node == node and r.vmrss_kb is not None]
        s = summary[node]["vmrss_kb"]
        assert s.samples == len(vm)
        assert s.mean == pytest.approx(statistics.fmean(vm))
        assert s.max == max(vm)
        assert s.p50 == sorted(vm)[(len(vm) + 1) // 2 - 1]
    window = summarize(rows, since=rows[15].ts, until=rows[29].ts)
    assert sum(s["vmrss_kb"].samples for s in window.values()) == 15
    assert percentile([1.0, 2.0, 3.0, 4.0], 95) == 4.0
