"""The RSS-per-upstream-peer battery step (M7.7.12c): ``battery_steps/rss_per_peer.sh``.

No devnet and no Docker: the judge, the settle rule and the topology edit run
on synthetic samples; the reader runs on a recorded-style ``/proc`` tree
(threads and ``net/tcp``/``tcp6``); the driver runs with a fake ``docker`` and a
fake reader under the real sampler, to check the phase order (two, one, two,
one, then the restore), ``marks.json`` and that every exit path leaves
vibe-relay on its original topology.
"""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[4]
HELPER = REPO / "infra/devnet/scripts/rss_per_peer.py"
DRIVER = REPO / "infra/devnet/scripts/battery_steps/rss_per_peer.sh"
OVERRIDE = REPO / "infra/devnet/scripts/battery_steps/rss_per_peer.compose.yml"

_spec = importlib.util.spec_from_file_location("rss_per_peer", HELPER)
assert _spec is not None and _spec.loader is not None
R = importlib.util.module_from_spec(_spec)
sys.modules["rss_per_peer"] = R
_spec.loader.exec_module(R)

TOPOLOGY = {
    "localRoots": [
        {
            "accessPoints": [
                {"address": "haskell-node-1", "port": 3001},
                {"address": "haskell-node-2", "port": 3001},
            ],
            "advertise": False,
            "trustable": True,
            "hotValency": 2,
            "warmValency": 2,
        }
    ],
    "publicRoots": [],
    "useLedgerAfterSlot": -1,
}


# RFC 5737 addresses standing in for the Haskell containers'.
ADDRS = {"haskell-node-1": ["192.0.2.11"], "haskell-node-2": ["192.0.2.12"]}

# ---------------------------------------------------------------------------
# synthetic samples
# ---------------------------------------------------------------------------


def _named(peers: int, *, apps: int = 1, readable: bool = True) -> dict[str, int]:
    if not readable:
        return {}
    return {
        "receive": 1,
        "connection": peers,
        "chain_sync": peers * apps,
        "block_fetch": peers,
        "keep_alive": peers,
        "tx_submission": peers,
    }


def _phase(
    name: str,
    peers: int,
    rss: list[int],
    *,
    threads: int | None = None,
    status: str = "measured",
    named: dict[str, int] | None = None,
    tcp: dict[str, int] | None | str = "topology",
    absent: list[str] | None = None,
    peer_addrs: dict[str, list[str]] | None = None,
) -> list[dict[str, Any]]:
    th = threads if threads is not None else 20 + 5 * peers
    absent = (["haskell-node-2"] if peers == 1 else []) if absent is None else absent
    addrs = ADDRS if peer_addrs is None else peer_addrs
    if tcp == "topology":  # one established connection to each peer it reaches
        tcp = {a[0]: 1 for p, a in addrs.items() if p not in absent}
    rows: list[dict[str, Any]] = [
        {
            "type": "sample",
            "phase": name,
            "peers": peers,
            "measure": True,
            "ts": 1000.0 + i,
            "pid": 7,
            "vmrss_kb": v,
            "threads": th,
            "named": _named(peers) if named is None else named,
            "tcp": tcp,
        }
        for i, v in enumerate(rss)
    ]
    reason = f"phase {name}" if status == "measured" else f"phase {name} did not settle"
    rows.append(
        {
            "type": "phase",
            "phase": name,
            "peers": peers,
            "status": status,
            "reason": reason,
            "peer_addrs": addrs,
            "absent": absent,
        }
    )
    return rows


def _rss(base: int, jitter: int = 50) -> list[int]:
    return [base + (jitter if i % 2 else -jitter) for i in range(12)]


def _abab(two: int, one: int, two_b: int, one_b: int, *, jitter: int = 50) -> list[dict[str, Any]]:
    """The driver's order: two, one, two-b, one-b."""
    return (
        _phase("two", 2, _rss(two, jitter))
        + _phase("one", 1, _rss(one, jitter))
        + _phase("two-b", 2, _rss(two_b, jitter))
        + _phase("one-b", 1, _rss(one_b, jitter))
    )


# ---------------------------------------------------------------------------
# the judge
# ---------------------------------------------------------------------------


def test_limit_is_harness_plus_watermark_plus_arena():
    from vibe.cardano.network.blockfetch_decision import MIN_LOW_WATER_MARK

    assert R.MIN_HIGH_WATERMARK_KIB * 1024 == 2 * MIN_LOW_WATER_MARK
    assert R.RSS_LIMIT_KIB == 544 + 384 + 1024


def test_harness_numbers_pass():
    d = R.judge(_abab(400_300, 400_000, 400_400, 400_000))
    assert d["verdict"] == "pass", d["reason"]
    assert d["rss"]["delta_kib_per_peer"] == pytest.approx(350)
    assert d["rss"]["repeated"] is True
    assert d["rss"]["drift_kib"] == 100
    assert d["rss"]["noise_kib"] == 100
    assert d["threads"]["delta_per_peer"] == [5, 5, 5, 5]
    assert d["threads"]["names_readable"] is True
    assert [p["app_threads"] for p in d["phases"]] == [8, 4, 8, 4]
    one = d["phases"][1]
    assert one["absent"] == ["haskell-node-2"]
    assert one["tcp_to_peer"]["haskell-node-2"] == {"min": 0, "max": 0}
    assert one["tcp_to_peer"]["haskell-node-1"] == {"min": 1, "max": 1}


def test_rss_far_over_the_limit_fails():
    d = R.judge(_abab(405_000, 400_000, 405_200, 400_100))
    assert d["verdict"] == "fail"
    assert "over the limit" in d["reason"]


def test_rss_straddling_the_limit_is_inconclusive():
    # delta 1650 KiB, noise 400 KiB (the two-peer phases' drift): 1250..2050
    d = R.judge(_abab(401_450, 400_000, 401_850, 400_000))
    assert d["verdict"] == "void"
    assert d["reason"].startswith("inconclusive")


def test_one_peer_restart_noise_counts():
    # The one-peer restarts differ by 1000 KiB: that is the noise, so a
    # 1500 KiB delta can no longer pass (1500 + 1000 > 1952).
    d = R.judge(_abab(401_500, 400_000, 401_500, 400_000))
    assert d["verdict"] == "pass", d["reason"]
    d = R.judge(_abab(402_000, 400_000, 402_000, 401_000))
    assert d["rss"]["drift_kib"] == 1000
    assert d["rss"]["delta_kib_per_peer"] == 1500
    assert d["verdict"] == "void"
    assert d["reason"].startswith("inconclusive")


def test_one_phase_per_peer_count_is_void():
    # The old order (two, one, two again): the one-peer restart noise is
    # unmeasured, so even a delta far under the limit is no pass.
    recs = (
        _phase("two", 2, _rss(400_300))
        + _phase("one", 1, _rss(400_000))
        + _phase("two-again", 2, _rss(400_300))
    )
    d = R.judge(recs)
    assert d["verdict"] == "void"
    assert "needs two phases" in d["reason"] and "(2 at 2 peers, 1 at 1)" in d["reason"]
    assert d["rss"]["repeated"] is False and d["rss"]["drift_kib"] is None
    # ... and a delta far over the limit is no fail without it either
    recs = _phase("two", 2, _rss(410_000)) + _phase("one", 1, _rss(400_000))
    assert R.judge(recs)["verdict"] == "void"


def test_delta_below_minus_noise_is_void():
    # one peer reads 600 KiB above two, with 100 KiB of noise: not consistent
    d = R.judge(_abab(400_000, 400_600, 400_100, 400_600))
    assert d["rss"]["upper_kib"] < 0
    assert d["verdict"] == "void"
    assert d["reason"].startswith("inconsistent")
    # a small negative delta inside the noise still passes
    d = R.judge(_abab(400_000, 400_080, 400_100, 400_080))
    assert d["verdict"] == "pass", d["reason"]


def test_noisy_phase_spread_counts_as_noise():
    d = R.judge(_abab(400_300, 400_000, 400_300, 400_000, jitter=900))
    assert d["rss"]["spread_kib"] == 900
    assert d["verdict"] == "pass"  # 300 + 900 <= 1952
    d = R.judge(_abab(400_300, 400_000, 400_300, 400_000, jitter=1800))
    assert d["rss"]["noise_kib"] == 1800
    assert d["verdict"] == "void"  # 300 + 1800 > 1952 >= 300 - 1800


def test_missing_app_thread_fails():
    recs = _abab(400_300, 400_000, 400_300, 400_000)
    for r in recs:
        if r.get("type") == "sample" and r["peers"] == 2:
            r["named"] = _named(2) | {"block_fetch": 1}
    d = R.judge(recs)
    assert d["verdict"] == "fail"
    assert "7 app threads" in d["reason"]


def test_thread_delta_out_of_tolerance_fails():
    recs = _phase("two", 2, [400_300] * 12, threads=35) + _phase(
        "one", 1, [400_000] * 12, threads=25
    )
    d = R.judge(recs)
    assert d["verdict"] == "fail"
    assert "10 threads per upstream peer" in d["reason"]


def test_one_extra_worker_thread_is_tolerated():
    recs = (
        _phase("two", 2, [400_300] * 12, threads=31)
        + _phase("one", 1, [400_000] * 12, threads=25)
        + _phase("two-b", 2, [400_300] * 12, threads=31)
        + _phase("one-b", 1, [400_000] * 12, threads=25)
    )
    assert R.judge(recs)["verdict"] == "pass"


def test_unreadable_names_are_judged_on_totals():
    recs = (
        _phase("two", 2, [400_300] * 12, named={})
        + _phase("one", 1, [400_000] * 12, named={})
        + _phase("two-b", 2, [400_300] * 12, named={})
        + _phase("one-b", 1, [400_000] * 12, named={})
    )
    d = R.judge(recs)
    assert d["verdict"] == "pass", d["reason"]
    assert "judged on totals" in d["reason"]
    assert d["rss"]["drift_kib"] == 0


# ---------------------------------------------------------------------------
# the judge: the topology a phase reached, from its TCP connections
# ---------------------------------------------------------------------------


def _with_one(**kw: Any) -> list[dict[str, Any]]:
    """_abab with phase one-b built from ``kw``."""
    return (
        _phase("two", 2, _rss(400_300))
        + _phase("one", 1, _rss(400_000))
        + _phase("two-b", 2, _rss(400_300))
        + _phase("one-b", 1, _rss(400_000), **kw)
    )


def test_one_peer_phase_with_a_connection_to_haskell_node_2_is_void():
    # haskell-node-2 dialled vibe-relay (the relay-alias override): the phase
    # had two peers' connections, so its RSS is no one-peer number
    d = R.judge(_with_one(tcp={"192.0.2.11": 1, "192.0.2.12": 1}))
    assert d["verdict"] == "void"
    assert d["reason"] == (
        "phase one-b: 1 established TCP connection(s) to haskell-node-2"
        " ['192.0.2.12'], which this phase must not reach"
    )
    assert d["phases"][3]["tcp_to_peer"]["haskell-node-2"] == {"min": 1, "max": 1}


def test_a_connection_in_one_sample_is_enough_to_void():
    recs = _with_one()
    samples = [r for r in recs if r.get("phase") == "one-b" and r["type"] == "sample"]
    samples[5]["tcp"] = {"192.0.2.11": 1, "192.0.2.12": 2}
    d = R.judge(recs)
    assert (
        d["verdict"] == "void"
        and "2 established TCP connection(s) to haskell-node-2" in d["reason"]
    )


def test_unreadable_tcp_is_void():
    recs = _with_one(tcp=None)
    d = R.judge(recs)
    assert d["verdict"] == "void"
    assert d["reason"].startswith("phase one-b: TCP connections unreadable")


def test_no_connection_to_a_peer_it_must_reach_is_void():
    d = R.judge(_with_one(tcp={}))
    assert d["verdict"] == "void"
    assert (
        d["reason"] == "phase one-b: a sample with no established TCP connection to haskell-node-1"
    )


def test_no_peer_addresses_is_void():
    d = R.judge(_with_one(peer_addrs={}, absent=[], tcp={}))
    assert d["verdict"] == "void"
    assert "no upstream peer addresses" in d["reason"]


def test_one_peer_phase_without_an_absent_peer_is_void():
    # both peers named, none absent: the phase claims 1 peer but must reach 2
    d = R.judge(_with_one(absent=[]))
    assert d["verdict"] == "void"
    assert "2 peers to reach" in d["reason"]


def test_unsettled_phase_is_void_and_stopped_is_fail():
    recs = _phase("two", 2, [400_300] * 12) + _phase("one", 1, [], status="never_settled")
    assert R.judge(recs)["verdict"] == "void"
    recs = _phase("two", 2, [400_300] * 12) + _phase("one", 1, [], status="stopped")
    assert R.judge(recs)["verdict"] == "fail"


def test_one_peer_count_only_is_void():
    recs = _phase("two", 2, [400_300] * 12) + _phase("two-again", 2, [400_300] * 12)
    assert R.judge(recs)["verdict"] == "void"


def test_judge_cli_writes_detail_and_exit_code(tmp_path):
    samples = tmp_path / "samples.jsonl"
    recs = _abab(400_300, 400_000, 400_400, 400_000)
    samples.write_text("".join(json.dumps(r) + "\n" for r in recs))
    out = tmp_path / "rss_per_peer.json"
    p = subprocess.run(
        [sys.executable, str(HELPER), "judge", "--samples", str(samples), "--out", str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 0
    assert p.stdout.startswith("pass\t")
    assert json.loads(out.read_text())["verdict"] == "pass"
    samples.write_text("")
    p = subprocess.run(
        [sys.executable, str(HELPER), "judge", "--samples", str(samples), "--out", str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 2


# ---------------------------------------------------------------------------
# the settle rule and one phase
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.t += s


def _reader(clock: _Clock, script: Any) -> Any:
    """``script(t)`` gives the row at fake time ``t`` (or raises)."""

    def read() -> dict[str, Any]:
        return script(clock.t)

    return read


def _run(script: Any, peers: int = 2, **kw: Any) -> tuple[str, str, list[dict[str, Any]]]:
    clock = _Clock()
    rows: list[dict[str, Any]] = []
    opts = dict(
        interval=10, settle_min_s=60, settle_max_s=300, window=4, settle_rss_kib=1024, samples=5
    )
    opts.update(kw)
    status, reason = R.run_phase(
        _reader(clock, script),
        rows.append,
        phase="p",
        peers=peers,
        clock=clock,
        sleep=clock.sleep,
        **opts,
    )
    return status, reason, rows


def _row(t: float, *, pid: int = 7, rss: int = 400_000, threads: int = 28, peers: int = 2) -> dict:
    return {"ts": t, "pid": pid, "vmrss_kb": rss, "threads": threads, "named": _named(peers)}


def test_phase_settles_then_measures():
    status, reason, rows = _run(lambda t: _row(t, rss=300_000 + int(min(t, 50) * 1000)))
    assert status == "measured", reason
    measured = [r for r in rows if r.get("measure")]
    assert len(measured) == 5
    assert all(r["ts"] > 80 for r in measured)
    assert rows[-1]["type"] == "phase" and rows[-1]["status"] == "measured"
    # VmRSS stops growing at t = 50: the 4-sample window is steady at t = 80
    assert rows[-1]["settle_s"] == 80


def test_creeping_rss_never_settles():
    status, reason, _rows = _run(lambda t: _row(t, rss=300_000 + int(t * 500)))
    assert status == "never_settled"
    assert "VmRSS range" in reason


def test_missing_connection_never_settles():
    status, reason, _rows = _run(lambda t: _row(t, peers=1), peers=2)
    assert status == "never_settled"
    assert "1 Connection threads, 2 upstream peers expected" in reason


def test_errors_before_the_process_appears_are_waited_out():
    def script(t: float) -> dict:
        if t < 30:
            raise RuntimeError("container x is not running")
        return _row(t)

    status, reason, _rows = _run(script)
    assert status == "measured", reason


def test_replaced_process_is_stopped():
    status, reason, _rows = _run(lambda t: _row(t, pid=7 if t < 40 else 8))
    assert status == "stopped"
    assert "restarted" in reason


def test_vanished_process_is_stopped_after_three_errors():
    def script(t: float) -> dict:
        if t >= 70:
            raise RuntimeError("no vibe node process under pid 7")
        return _row(t)

    status, reason, rows = _run(script)
    assert status == "stopped"
    assert "went away" in reason
    assert sum(1 for r in rows if r.get("error")) == 3


# ---------------------------------------------------------------------------
# topology, args and amend
# ---------------------------------------------------------------------------


def test_one_peer_topology_keeps_haskell_node_1():
    out = R.one_peer_topology(TOPOLOGY, "haskell-node-1", "haskell-node-2")
    (root,) = out["localRoots"]
    assert root["accessPoints"] == [{"address": "haskell-node-1", "port": 3001}]
    assert (root["hotValency"], root["warmValency"]) == (1, 1)
    assert root["trustable"] is True and out["useLedgerAfterSlot"] == -1
    assert TOPOLOGY["localRoots"][0]["hotValency"] == 2  # the input is untouched


def test_one_peer_topology_refuses_other_peers():
    topo = json.loads(json.dumps(TOPOLOGY))
    topo["localRoots"][0]["accessPoints"].append({"address": "192.0.2.9", "port": 3001})
    with pytest.raises(ValueError, match="expected haskell-node-1 and haskell-node-2"):
        R.one_peer_topology(topo, "haskell-node-1", "haskell-node-2")


def test_check_args():
    args = [
        "run",
        "--config",
        "/env/configuration.yaml",
        "--topology",
        "/env/node-data/node3/topology.json",
    ]
    assert R.check_args(args, "/env/node-data/node3/topology.json") is None
    assert "not '/rss/topology.json'" in R.check_args(args, "/rss/topology.json")
    assert "no --topology" in R.check_args(["run"], "/x")


def test_parse_peer():
    assert R.parse_peer("haskell-node-2=192.0.2.12  fd00::0003,") == (
        "haskell-node-2",
        ["192.0.2.12", "fd00::3"],
    )
    for bad in ("haskell-node-2", "haskell-node-2=", "=192.0.2.12", "h=not-an-ip"):
        with pytest.raises(ValueError):
            R.parse_peer(bad)


def test_parse_peer_skips_dockers_unset_address():
    # Docker 29 prints a network's unset GlobalIPv6Address as "invalid IP"
    # (Docker 28 printed ""); the step's docker inspect template passes it on.
    assert R.parse_peer("haskell-node-1=192.0.2.2 invalid IP") == (
        "haskell-node-1",
        ["192.0.2.2"],
    )
    assert R.parse_peer("haskell-node-1=192.0.2.2 invalid IP 192.0.2.3 invalid IP") == (
        "haskell-node-1",
        ["192.0.2.2", "192.0.2.3"],
    )
    for bad in ("haskell-node-1=invalid IP", "haskell-node-1=192.0.2.2 invalid"):
        with pytest.raises(ValueError):
            R.parse_peer(bad)


def test_mark_cli_keeps_earlier_marks(tmp_path):
    marks = tmp_path / "marks.json"
    assert R.main(["mark", "--marks", str(marks), "--key", "RECREATE_TWO_START"]) == 0
    assert R.main(["mark", "--marks", str(marks), "--key", "RECREATE_TWO_END"]) == 0
    doc = json.loads(marks.read_text())
    assert sorted(doc) == ["RECREATE_TWO_END", "RECREATE_TWO_START"]
    for v in doc.values():  # the runner's STEP_START format
        assert v.endswith("Z") and len(v) == len("2026-12-29T19:41:34.123Z")
    assert doc["RECREATE_TWO_START"] <= doc["RECREATE_TWO_END"]


def test_amend():
    passed = {"verdict": "pass", "reason": "ok"}
    doc = R.amend(passed, "vibe-relay could not be restored", if_empty=False)
    assert doc["verdict"] == "void" and "measurement passed: ok" in doc["reason"]
    doc = R.amend({"verdict": "fail", "reason": "bad"}, "not restored", if_empty=False)
    assert doc == {"verdict": "fail", "reason": "bad; not restored"}
    assert R.amend(passed, "stopped", if_empty=True) is None
    assert R.amend(None, "driver stopped (exit 1)", if_empty=True)["verdict"] == "void"


def test_override_changes_only_the_topology():
    yaml = pytest.importorskip("yaml")
    base = yaml.safe_load((REPO / "infra/devnet/docker-compose.yml").read_text())["services"][
        "vibe-relay"
    ]
    over = yaml.safe_load(OVERRIDE.read_text())["services"]["vibe-relay"]
    b, o = list(base["command"]), list(over["command"])
    i = b.index("--topology")
    assert b[i + 1] == "/env/node-data/node3/topology.json"
    assert o[i + 1] == "/rss/topology.json"
    assert b[: i + 1] + b[i + 2 :] == o[: i + 1] + o[i + 2 :]
    assert over["volumes"] == ["${RSS_TOPO_DIR:?set by rss_per_peer.sh}:/rss:ro"]
    assert set(over) == {"volumes", "command"}


# ---------------------------------------------------------------------------
# the reader, on a /proc tree
# ---------------------------------------------------------------------------


TCP_HEADER = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt"
    "   uid  timeout inode\n"
)


def _tcp_line(i: int, local: str, remote: str, st: str) -> str:
    return f"  {i}: {local} {remote} {st} 00000000:00000000 00:00000000 00000000 0 0 {i} 1\n"


def _proc_tree(root: Path, pid: int, comms: list[str]) -> tuple[Path, Path]:
    proc, cg = root / "proc", root / "cgroup"
    d = proc / str(pid)
    d.mkdir(parents=True)
    rest = ["S", "1"] + ["0"] * 19 + ["2500"] + ["0"] * 10
    (d / "stat").write_text(f"{pid} (python) " + " ".join(rest) + "\n")
    (d / "cmdline").write_text("/app/.venv/bin/python\0-m\0vibe.cardano.node\0run\0")
    (d / "status").write_text(
        f"Name:\tpython\nPid:\t{pid}\nVmHWM:\t  410000 kB\nVmRSS:\t  400123 kB\nThreads:\t{len(comms)}\n"
    )
    (d / "cgroup").write_text("0::/system.slice/docker-abc.scope\n")
    # Little-endian /proc/net/tcp: each 32-bit word of the address is printed
    # in host order, so 192.0.2.11 reads 0B0200C0 and port 3001 0BB9.
    (d / "net").mkdir()
    (d / "net/tcp").write_text(
        TCP_HEADER
        + _tcp_line(0, "00000000:0BB9", "00000000:0000", "0A")  # listening
        + _tcp_line(1, "0300A8C0:D431", "0B0200C0:0BB9", "01")  # to haskell-node-1
        + _tcp_line(2, "0300A8C0:0BB9", "0C0200C0:E1F2", "01")  # from haskell-node-2
        + _tcp_line(3, "0300A8C0:D432", "0C0200C0:0BB9", "06")  # TIME_WAIT: not counted
    )
    (d / "net/tcp6").write_text(
        TCP_HEADER
        # ::ffff:192.0.2.12, an IPv4-mapped peer on a dual-stack socket
        + _tcp_line(0, "0" * 32 + ":0BB9", "0000000000000000FFFF00000C0200C0:E1F3", "01")
        # fd00::3
        + _tcp_line(1, "0" * 32 + ":0BB9", "000000FD000000000000000003000000:E1F4", "01")
    )
    for i, comm in enumerate(comms):
        t = d / "task" / str(pid + i)
        t.mkdir(parents=True)
        (t / "comm").write_text(comm + "\n")
    c = cg / "system.slice/docker-abc.scope"
    c.mkdir(parents=True)
    (c / "memory.current").write_text("500000000\n")
    (c / "memory.stat").write_text("anon 400000000\nfile 90000000\ninactive_file 1000\n")
    return proc, cg


def test_reader_counts_threads_by_name(tmp_path):
    comms = ["python", "vibe-receive", "vibe-serve", "vibe-forge"]
    for n in (1, 2):
        comms += [
            f"Connection {n}",
            "ChainSyncClient",
            "BlockFetchClien",
            "KeepAliveClient",
            "TxSubmissionCli",
        ]
    proc, cg = _proc_tree(tmp_path, 4242, comms)
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\necho 4242\n")
    docker.chmod(0o755)
    row = R.make_reader("cid", proc, cg, str(docker))()
    assert row["pid"] == 4242
    assert row["vmrss_kb"] == 400123
    assert row["threads"] == len(comms)
    assert row["named"] == {
        "block_fetch": 2,
        "chain_sync": 2,
        "connection": 2,
        "keep_alive": 2,
        "receive": 1,
        "tx_submission": 2,
    }
    if sys.byteorder == "little":
        assert row["tcp"] == {"192.0.2.11": 1, "192.0.2.12": 2, "fd00::3": 1}


@pytest.mark.skipif(sys.byteorder != "little", reason="the fixture is little-endian /proc")
def test_read_tcp_needs_one_of_tcp_and_tcp6(tmp_path):
    proc, _cg = _proc_tree(tmp_path, 4242, ["python"])
    (proc / "4242/net/tcp6").unlink()  # a host without IPv6
    assert R.read_tcp(proc, 4242) == {"192.0.2.11": 1, "192.0.2.12": 1}
    (proc / "4242/net/tcp").unlink()
    with pytest.raises(OSError):
        R.read_tcp(proc, 4242)


def test_proc_net_addr_round_trips_any_host_order():
    for ip in ("192.0.2.12", "fd00::3", "2001:db8::1"):
        packed = ipaddress.ip_address(ip).packed
        words = [packed[i : i + 4] for i in range(0, len(packed), 4)]
        host = b"".join(w[::-1] if sys.byteorder == "little" else w for w in words)
        assert R._proc_net_addr(host.hex().upper() + ":0BB9") == ip


def test_reader_without_net_tcp_marks_tcp_unreadable(tmp_path):
    proc, cg = _proc_tree(tmp_path, 4242, ["python", "vibe-receive"])
    for name in ("tcp", "tcp6"):
        (proc / "4242/net" / name).unlink()
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\necho 4242\n")
    docker.chmod(0o755)
    row = R.make_reader("cid", proc, cg, str(docker))()
    assert row["tcp"] is None and "net/tcp" in row["tcp_error"]


# ---------------------------------------------------------------------------
# the driver, with a fake docker: vibe-relay is restored on every exit path
# ---------------------------------------------------------------------------

FAKE_DOCKER = r"""#!/usr/bin/env bash
# The calls rss_per_peer.sh makes, logged as COMPOSE_FILE|args.
echo "${COMPOSE_FILE}|$*" >>"$FAKE_LOG"
state="$(cat "$FAKE_STATE" 2>/dev/null || echo base)"
case "$*" in
    "compose ps -q --status running vibe-relay")
        [ -n "${FAKE_NOT_RUNNING:-}" ] || echo cid1 ;;
    "compose ps -q vibe-relay") echo cid1 ;;
    "compose ps -q haskell-node-1") echo hcid1 ;;
    "compose ps -q haskell-node-2") echo hcid2 ;;
    inspect*Networks*hcid1) echo "${FAKE_IP1-192.0.2.11} " ;;
    inspect*Networks*hcid2) echo "192.0.2.12  " ;;
    inspect*)
        if [ "$state" = one ]; then t=/rss/topology.json; else t=/env/node-data/node3/topology.json; fi
        printf '["run","--config","/env/configuration.yaml","--topology","%s"]\n' "$t" ;;
    "compose run"*) cat "$FAKE_TOPOLOGY" ;;
    "compose up"*)
        n=$(( $(cat "$FAKE_UPS" 2>/dev/null || echo 0) + 1 )); echo "$n" >"$FAKE_UPS"
        if [ -n "${FAKE_UP_FAIL_FROM:-}" ] && [ "$n" -ge "$FAKE_UP_FAIL_FROM" ]; then exit 1; fi
        case "$COMPOSE_FILE" in *rss_per_peer.compose.yml) echo one ;; *) echo base ;; esac >"$FAKE_STATE" ;;
    *) echo "fake docker: unexpected $*" >&2; exit 3 ;;
esac
"""

FAKE_HELPER = r"""
# The real helper with a fake node reader: the real sample command (its
# arguments, settle rule and phase record) runs on what the reader makes up.
import importlib.util, os, sys, time
spec = importlib.util.spec_from_file_location("rss_per_peer", os.environ["REAL_HELPER"])
R = importlib.util.module_from_spec(spec)
sys.modules["rss_per_peer"] = R
spec.loader.exec_module(R)
argv = sys.argv[1:]

def opts(flag):
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == flag]

def fake_make_reader(*_args):
    phase, peers = opts("--phase")[0], int(opts("--peers")[0])
    mode = os.environ.get("FAKE_" + phase.upper().replace("-", "_"), "ok")
    addrs = dict(R.parse_peer(x) for x in opts("--peer"))
    absent = opts("--absent")
    n = [0]

    def read():
        n[0] += 1
        if mode == "hang":
            open(os.environ["FAKE_MARK"], "w").close()
            time.sleep(60)
        if mode == "unsettled":
            raise RuntimeError("container cid1 is not running")
        reach = [p for p in addrs if p not in absent or mode == "leak"]
        return {"ts": time.time(), "pid": 8 if mode == "stopped" and n[0] > 2 else 7,
                "vmrss_kb": 400000 + 300 * peers, "threads": 20 + 5 * peers,
                "named": {"receive": 1, "connection": peers, "chain_sync": peers,
                          "block_fetch": peers, "keep_alive": peers,
                          "tx_submission": peers},
                "tcp": {addrs[p][0]: 1 for p in reach}}

    return read

R.make_reader = fake_make_reader
sys.exit(R.main(argv))
"""

BASE_FILES = "infra/devnet/docker-compose.yml:infra/devnet/docker-compose.relay-alias.yml"


def _driver_env(tmp: Path, **fake: str) -> dict[str, str]:
    bin_ = tmp / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text(FAKE_DOCKER)
    (bin_ / "docker").chmod(0o755)
    (bin_ / "python3").symlink_to(sys.executable)
    (tmp / "helper.py").write_text(FAKE_HELPER)
    (tmp / "topology.json").write_text(json.dumps(TOPOLOGY))
    log_dir = tmp / "step"
    log_dir.mkdir()
    env = {
        **os.environ,
        "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}",
        "DEVNET_LOG_DIR": str(log_dir),
        "COMPOSE_FILE": BASE_FILES,
        "COMPOSE_PROJECT_NAME": "devnet-test",
        "RSS_PER_PEER_HELPER": str(tmp / "helper.py"),
        "REAL_HELPER": str(HELPER),
        "FAKE_LOG": str(tmp / "docker.log"),
        "FAKE_STATE": str(tmp / "state"),
        "FAKE_UPS": str(tmp / "ups"),
        "FAKE_TOPOLOGY": str(tmp / "topology.json"),
        "FAKE_MARK": str(tmp / "mark"),
        # a fast sampler: settled at the first read, 3 samples
        "INTERVAL": "0.01",
        "SETTLE_MIN_S": "0",
        "SETTLE_MAX_S": "0.3",
        "WINDOW": "1",
        "SAMPLES": "3",
        **fake,
    }
    env.pop("VIRTUAL_ENV", None)
    return env


def _ups(tmp: Path) -> list[tuple[str, str]]:
    log = (tmp / "docker.log").read_text().splitlines() if (tmp / "docker.log").exists() else []
    return [tuple(line.split("|", 1)) for line in log if "|compose up" in line]  # type: ignore[misc]


def _summary(tmp: Path) -> dict[str, Any]:
    return json.loads((tmp / "step" / "summary.json").read_text())


def _drive(tmp: Path, **fake: str) -> int:
    p = subprocess.run(
        ["bash", str(DRIVER)],
        cwd=REPO,
        env=_driver_env(tmp, **fake),
        capture_output=True,
        text=True,
        timeout=60,
    )
    return p.returncode


# The measured phases' files: BASE_FILES less the relay-alias file, so no
# Haskell node dials vibe-relay as vibe-node while it is measured.
MEAS_FILES = "infra/devnet/docker-compose.yml"
ONE_FILES = f"{MEAS_FILES}:infra/devnet/scripts/battery_steps/rss_per_peer.compose.yml"


def _marks(tmp: Path) -> dict[str, str]:
    return json.loads((tmp / "step" / "marks.json").read_text())


def test_driver_pass_measures_two_one_two_one_and_restores(tmp_path):
    code = _drive(tmp_path)
    s = _summary(tmp_path)
    assert (code, s["verdict"]) == (0, "pass"), s
    ups = _ups(tmp_path)
    assert [f for f, _a in ups] == [MEAS_FILES, ONE_FILES, MEAS_FILES, ONE_FILES, BASE_FILES]
    assert [p["phase"] for p in s["detail"]["phases"]] == ["two", "one", "two-b", "one-b"]
    assert s["detail"]["rss"]["delta_kib_per_peer"] == 300
    assert s["detail"]["rss"]["repeated"] is True
    for p in s["detail"]["phases"]:
        assert p["absent"] == (["haskell-node-2"] if p["peers"] == 1 else [])
        assert p["tcp_to_peer"]["haskell-node-2"]["max"] == (0 if p["peers"] == 1 else 1)
    one = json.loads((tmp_path / "step/one-peer/topology.json").read_text())
    assert [ap["address"] for ap in one["localRoots"][0]["accessPoints"]] == ["haskell-node-1"]
    assert (tmp_path / "state").read_text().strip() == "base"


def test_driver_writes_the_recreate_marks_in_order(tmp_path):
    assert _drive(tmp_path) == 0
    marks = _marks(tmp_path)
    order = [
        f"{label}_{edge}"
        for label in (
            "RECREATE_TWO",
            "RECREATE_ONE",
            "RECREATE_TWO_B",
            "RECREATE_ONE_B",
            "RESTORE",
        )
        for edge in ("START", "END")
    ]
    assert sorted(marks) == sorted(order)
    times = [marks[k] for k in order]
    assert times == sorted(times)
    assert max(times) == marks["RESTORE_END"]


def test_driver_failed_recreate_leaves_a_start_without_an_end(tmp_path):
    # the third up (phase two-b's) fails; the exit trap's restore succeeds
    rc = _drive(tmp_path, FAKE_UP_FAIL_FROM="3")
    s = _summary(tmp_path)
    assert (rc, s["verdict"]) == (2, "void"), s
    assert "recreate failed (phase two-b)" in s["reason"]
    marks = _marks(tmp_path)
    assert "RECREATE_TWO_B_START" in marks and "RECREATE_TWO_B_END" not in marks
    assert "RESTORE_END" not in marks  # the restore failed too (FAIL_FROM)


def test_driver_one_peer_phase_with_haskell_node_2_connected_is_void(tmp_path):
    rc = _drive(tmp_path, FAKE_ONE_B="leak")
    s = _summary(tmp_path)
    assert (rc, s["verdict"]) == (2, "void"), s
    assert s["reason"].startswith(
        "phase one-b: 1 established TCP connection(s) to haskell-node-2 ['192.0.2.12']"
    )
    assert _ups(tmp_path)[-1][0] == BASE_FILES


def test_driver_without_a_haskell_address_is_void(tmp_path):
    rc = _drive(tmp_path, FAKE_IP1="")
    s = _summary(tmp_path)
    assert (rc, s["verdict"]) == (2, "void"), s
    assert s["reason"] == "haskell-node-1 has no network address"
    assert _ups(tmp_path) == []


@pytest.mark.parametrize(
    ("fake", "code", "verdict", "needle"),
    [
        ({"FAKE_ONE": "unsettled"}, 2, "void", "phase one (1 upstream peers) never settled"),
        ({"FAKE_ONE": "stopped"}, 1, "fail", "restarted in phase one"),
        ({"FAKE_TWO_B": "unsettled"}, 2, "void", "phase two-b (2 upstream peers) never settled"),
        ({"FAKE_ONE_B": "unsettled"}, 2, "void", "phase one-b (1 upstream peers) never settled"),
    ],
)
def test_driver_restores_after_a_bad_phase(tmp_path, fake, code, verdict, needle):
    rc = _drive(tmp_path, **fake)
    s = _summary(tmp_path)
    assert (rc, s["verdict"]) == (code, verdict), s
    assert needle in s["reason"]
    assert _ups(tmp_path)[-1][0] == BASE_FILES
    assert (tmp_path / "state").read_text().strip() == "base"


def test_driver_failed_restore_is_named(tmp_path):
    rc = _drive(tmp_path, FAKE_UP_FAIL_FROM="5")
    s = _summary(tmp_path)
    assert (rc, s["verdict"]) == (2, "void"), s
    assert "could not be restored" in s["reason"]
    # the normal path tried once, the exit trap once more
    assert [f for f, _a in _ups(tmp_path)][4:] == [BASE_FILES, BASE_FILES]
    assert "RESTORE_START" in _marks(tmp_path) and "RESTORE_END" not in _marks(tmp_path)


def test_driver_needs_a_running_vibe_relay(tmp_path):
    rc = _drive(tmp_path, FAKE_NOT_RUNNING="1")
    s = _summary(tmp_path)
    assert (rc, s["verdict"]) == (2, "void")
    assert s["reason"] == "vibe-relay is not running"
    assert _ups(tmp_path) == []


def test_driver_term_restores_within_the_kill_grace(tmp_path):
    env = _driver_env(tmp_path, FAKE_ONE="hang")
    p = subprocess.Popen(
        ["bash", str(DRIVER)],
        cwd=REPO,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    deadline = time.monotonic() + 30
    while not (tmp_path / "mark").exists():
        assert p.poll() is None and time.monotonic() < deadline
        time.sleep(0.05)
    os.killpg(p.pid, signal.SIGTERM)
    assert p.wait(timeout=30) == 2
    s = _summary(tmp_path)
    assert s["verdict"] == "void"
    assert s["reason"] == "battery stopped: signal TERM"
    files, args = _ups(tmp_path)[-1]
    assert files == BASE_FILES
    assert "--timeout 5" in args
    assert (tmp_path / "state").read_text().strip() == "base"


def test_driver_addresses_vibe_relay_through_relay_compose_file(tmp_path):
    # the battery's COMPOSE_FILE replaces vibe-relay (a chaos override); the
    # driver uses RELAY_COMPOSE_FILE for every call, the restore included
    chaos = "infra/devnet/docker-compose.yml:infra/devnet/docker-compose.chaos.yml"
    code = _drive(tmp_path, COMPOSE_FILE=chaos, RELAY_COMPOSE_FILE=BASE_FILES)
    s = _summary(tmp_path)
    assert (code, s["verdict"]) == (0, "pass"), s
    used = {line.split("|", 1)[0] for line in (tmp_path / "docker.log").read_text().splitlines()}
    assert "docker-compose.chaos.yml" not in " ".join(used)
    assert [f for f, _a in _ups(tmp_path)] == [
        MEAS_FILES,
        ONE_FILES,
        MEAS_FILES,
        ONE_FILES,
        BASE_FILES,
    ]


def test_driver_without_the_alias_measures_from_the_files_unchanged(tmp_path):
    base = "infra/devnet/docker-compose.yml"
    code = _drive(tmp_path, COMPOSE_FILE=base)
    s = _summary(tmp_path)
    assert (code, s["verdict"]) == (0, "pass"), s
    assert [f for f, _a in _ups(tmp_path)] == [base, ONE_FILES, base, ONE_FILES, base]
