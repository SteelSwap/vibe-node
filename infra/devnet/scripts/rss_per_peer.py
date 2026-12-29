#!/usr/bin/env python3
"""RSS and threads per upstream peer of vibe-relay (M7.7.12c, VNODE-567).

The helper of ``battery_steps/rss_per_peer.sh``. Since the M7.7.12c cutover
each upstream peer costs vibe-relay a ``Connection <id>`` thread plus one OS
thread and event loop per initiator app (chain-sync, block-fetch and
keep-alive, ``node/n2n_connection.py`` ``INITIATOR_PROTOCOLS``). The end-to-end
harness measured that model at 3 app threads and about 290 KiB of RSS per
added peer (``packages/vibe-cardano/tests/node/test_n2n_apps.py``,
``test_measure_threads_and_rss_per_peer``); this measures the live node on the
devnet against those numbers.

Like ``memsoak.sh`` it runs on the devnet host with the host's ``python3``
(3.10 or later) and ``PYTHONPATH=packages/vibe-tools/src``, outside the
containers, and reads the node through ``vibe.tools.oracle.memsampler``: the
container's main process from ``docker inspect``, the real node process among
its descendants (``find_node_pid``, never a wrapper), and ``VmRSS`` from
``/proc/<pid>/status`` (``ProcMemSampler.read``, the metric the memory gate
averages). It adds the thread count, the entries of ``/proc/<pid>/task``, and
the thread names from ``/proc/<pid>/task/<tid>/comm``: CPython 3.14 gives each
``threading.Thread`` its name as the OS thread name, cut to 15 bytes, so the
app threads read ``ChainSyncClient``, ``BlockFetchClien`` and
``KeepAliveClient``, the connection threads ``Connection ...`` and the
outbound connector ``vibe-receive``.

Commands (each exits 0 ok or pass, 1 fail, 2 void or bad input):

* ``one-peer``: the vibe-relay topology with only ``--keep`` (node3's
  topology must list exactly ``--keep`` and ``--drop``).
* ``check-args``: the container's ``docker inspect .Args`` run the given
  topology.
* ``sample``: one phase. Polls every ``--interval`` seconds until the phase
  settles, then takes ``--samples`` measurement samples; appends every row
  to ``--out`` (JSONL). Prints the reason; exit 0 measured, 1 the node
  process went away (fail), 2 the phase never settled (void).
* ``judge``: the verdict over every phase of ``--samples``; writes
  ``--out`` (the step's detail) and prints ``verdict<TAB>reason``.
* ``amend``: rewrites the step's ``summary.json`` when the driver could not
  restore vibe-relay or stopped before its verdict.

Settled: at least ``--settle-min`` seconds since the phase began, and the last
``--window`` samples all read, one pid, one thread count, a VmRSS range of at
most ``--settle-rss-kib``, and (when the thread names are readable) as many
``Connection`` threads as the phase has upstream peers.

The verdict (:func:`judge`):

* void: a phase did not settle, or the RSS delta and its noise straddle the
  limit (inconclusive).
* fail: a phase with readable names runs other than 3 app threads and one
  ``Connection`` thread per upstream peer; the per-peer thread delta is
  outside 4 +- 1; or the per-peer RSS delta minus its noise is above the
  limit.
* pass: the threads agree and the RSS delta plus its noise is at most the
  limit.

The per-peer thread delta is 4, not the harness's 5: the harness's two extra
threads per peer (its connection thread and per-peer supervisor) are, in the
node, the one ``Connection`` thread; the mux runs on the receive loop. The
tolerance of one is for a lazily started worker thread (the default
executor's).

The RSS limit is :data:`RSS_LIMIT_KIB`, 1698 KiB: the harness's 290 KiB, plus
the bytes a live peer may hold in flight that the harness's three-block
chains never do, at most the minimum high watermark 2 * 3 * 64 KiB = 384 KiB
(``calculatePeerFetchInFlightLimits``, ``BlockFetch/DeltaQ.hs:82-138``;
``blockfetch_decision.py`` ``MIN_LOW_WATER_MARK``), plus one pymalloc arena,
1 MiB, the step by which a CPython process's heap grows (3 arenas *
1048576 bytes/arena in ``sys._debugmallocstats()`` on CPython 3.14, our
measurement). The noise is the larger of the two-peer phases' difference
(the restart-to-restart repeatability of the same topology, measured by
bracketing the one-peer phase) and the largest half-range of a phase's
samples.
"""

from __future__ import annotations

import argparse
import copy
import json
import statistics
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

#: 3 app threads per upstream peer (test_measure_threads_and_rss_per_peer).
EXPECTED_APP_THREADS_PER_PEER = 3
#: The app threads plus the ``Connection <id>`` thread (static_peers.py).
EXPECTED_THREADS_PER_PEER = 4
#: A lazily started worker thread (the default executor's) may differ.
THREAD_TOLERANCE = 1
#: The end-to-end harness's RSS per added peer (KiB), 1 to 10 peers.
HARNESS_RSS_KIB_PER_PEER = 290
#: The minimum in-flight high watermark, 2 * 3 * 64 KiB, of
#: ``calculatePeerFetchInFlightLimits`` (``DeltaQ.hs:82-138``).
MIN_HIGH_WATERMARK_KIB = 2 * 3 * 64
#: One pymalloc arena (1 MiB on 64-bit CPython 3.14, ``sys._debugmallocstats()``).
PYMALLOC_ARENA_KIB = 1024
#: The per-peer RSS limit (KiB): harness + in flight + one arena.
RSS_LIMIT_KIB = HARNESS_RSS_KIB_PER_PEER + MIN_HIGH_WATERMARK_KIB + PYMALLOC_ARENA_KIB

#: OS thread-name prefixes (15-byte ``comm``) and what they count.
THREAD_KINDS: tuple[tuple[str, str], ...] = (
    ("chain_sync", "ChainSyncClient"),
    ("block_fetch", "BlockFetchClien"),
    ("keep_alive", "KeepAliveClient"),
    ("connection", "Connection "),
    ("receive", "vibe-receive"),
)
APP_KINDS = ("chain_sync", "block_fetch", "keep_alive")

#: Consecutive read errors after the first good read that mean the process is gone.
STOPPED_AFTER_ERRORS = 3

EXIT = {"pass": 0, "fail": 1, "void": 2}


# ---------------------------------------------------------------------------
# Topology
# ---------------------------------------------------------------------------


def _addresses(topo: Mapping[str, Any]) -> list[str]:
    out = []
    for key in ("localRoots", "publicRoots"):
        for group in topo.get(key) or []:
            out += [str(ap.get("address")) for ap in group.get("accessPoints") or []]
    return out


def one_peer_topology(topo: Mapping[str, Any], keep: str, drop: str) -> dict[str, Any]:
    """``topo`` with ``drop`` removed from every root group (valencies capped).

    Raises ``ValueError`` unless the topology's peers are exactly ``keep`` and
    ``drop``: the step judges a two-peer node against a one-peer node.
    """
    seen = _addresses(topo)
    if sorted(set(seen)) != sorted({keep, drop}) or keep == drop:
        raise ValueError(f"the topology lists {sorted(set(seen))}, expected {keep} and {drop}")
    out = copy.deepcopy(dict(topo))
    for key in ("localRoots", "publicRoots"):
        groups = []
        for group in out.get(key) or []:
            aps = [ap for ap in group.get("accessPoints") or [] if ap.get("address") != drop]
            if not aps:
                continue
            group["accessPoints"] = aps
            for v in ("hotValency", "warmValency", "valency"):
                if isinstance(group.get(v), int):
                    group[v] = min(group[v], len(aps))
            groups.append(group)
        if key in out:
            out[key] = groups
    return out


def check_args(args: Sequence[str], topology: str) -> str | None:
    """Why ``args`` (the container's ``.Args``) do not run ``topology``; ``None`` if they do."""
    args = list(args)
    if "--topology" not in args:
        return f"no --topology in vibe-relay's arguments {args}"
    i = args.index("--topology")
    got = args[i + 1] if i + 1 < len(args) else ""
    return None if got == topology else f"vibe-relay runs --topology {got!r}, not {topology!r}"


# ---------------------------------------------------------------------------
# Reading the node
# ---------------------------------------------------------------------------


def classify(comm: str) -> str | None:
    """The kind of a thread from its OS name, or ``None``."""
    for kind, prefix in THREAD_KINDS:
        if comm.startswith(prefix):
            return kind
    return None


def read_threads(proc_root: Path, pid: int) -> tuple[int, dict[str, int]]:
    """The thread count of ``pid`` and the count of each named kind."""
    task = proc_root / str(pid) / "task"
    tids = [e.name for e in task.iterdir() if e.name.isdigit()]
    kinds: Counter[str] = Counter()
    for tid in tids:
        try:
            comm = (task / tid / "comm").read_text(errors="replace").strip()
        except OSError:  # the thread ended meanwhile
            continue
        kind = classify(comm)
        if kind is not None:
            kinds[kind] += 1
    return len(tids), dict(sorted(kinds.items()))


def make_reader(
    container: str, proc_root: Path, cgroup_root: Path, docker: str
) -> Callable[[], dict[str, Any]]:
    """One sample of vibe-relay's node process: ts, pid, VmRSS, threads and names."""
    from vibe.tools.oracle.memsampler import ContainerNode, ProcMemSampler

    node = ContainerNode("vibe-relay", "vibe", container, proc_root=proc_root, docker=docker)
    sampler = ProcMemSampler(proc_root, cgroup_root)

    def read() -> dict[str, Any]:
        pid = node.pid()
        row = sampler.read("vibe-relay", "vibe", pid)
        threads, named = read_threads(proc_root, pid)
        return {
            "ts": row.ts,
            "pid": pid,
            "vmrss_kb": row.vmrss_kb,
            "stat_rss_bytes": row.stat_rss_bytes,
            "cgroup_anon_bytes": row.cgroup_anon_bytes,
            "threads": threads,
            "named": named,
        }

    return read


# ---------------------------------------------------------------------------
# One phase
# ---------------------------------------------------------------------------


def settle_check(
    rows: Sequence[Mapping[str, Any]],
    *,
    peers: int,
    start: float,
    now: float,
    window: int,
    settle_min_s: float,
    settle_rss_kib: int,
) -> str | None:
    """Why the phase has not settled yet, or ``None`` when it has."""
    if now - start < settle_min_s:
        return f"{now - start:.0f} s of the {settle_min_s:.0f} s minimum"
    last = list(rows[-window:])
    if len(last) < window:
        return f"{len(last)} of {window} samples"
    bad = [r["error"] for r in last if r.get("error")]
    if bad:
        return f"read errors in the window: {bad[-1]}"
    if len({r["pid"] for r in last}) != 1:
        return "the node process changed in the window"
    threads = sorted({r["threads"] for r in last})
    if len(threads) != 1:
        return f"thread count not steady: {threads}"
    rss = [r["vmrss_kb"] for r in last]
    if max(rss) - min(rss) > settle_rss_kib:
        return f"VmRSS range {max(rss) - min(rss)} KiB over {settle_rss_kib} KiB"
    named = last[-1].get("named") or {}
    if named.get("receive") and named.get("connection", 0) != peers:
        return f"{named.get('connection', 0)} Connection threads, {peers} upstream peers expected"
    return None


def run_phase(
    read: Callable[[], dict[str, Any]],
    emit: Callable[[dict[str, Any]], None],
    *,
    phase: str,
    peers: int,
    interval: float,
    settle_min_s: float,
    settle_max_s: float,
    window: int,
    settle_rss_kib: int,
    samples: int,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[str, str]:
    """Settle, then measure, one phase; ``(status, reason)``.

    ``status`` is ``measured``, ``stopped`` (the node process went away or was
    replaced after the first good read: a fail) or ``never_settled`` (void).
    Every row and the phase's end record go to ``emit``.
    """
    from_errors = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)
    start = clock()
    rows: list[dict[str, Any]] = []
    first_pid: int | None = None
    errors, settled_at, measured = 0, None, 0
    status, reason = "never_settled", ""

    while True:
        try:
            row = dict(read())
        except from_errors as exc:  # MemSamplerError is a RuntimeError
            row = {"ts": clock(), "error": str(exc)}
        now = clock()
        row.update(type="sample", phase=phase, peers=peers, measure=False)
        if row.get("error"):
            if first_pid is not None:
                errors += 1
                if errors >= STOPPED_AFTER_ERRORS:
                    status = "stopped"
                    reason = f"vibe-relay's node process (pid {first_pid}) went away in phase {phase}: {row['error']}"
        else:
            errors = 0
            if first_pid is None:
                first_pid = row["pid"]
            elif row["pid"] != first_pid:
                status = "stopped"
                reason = f"vibe-relay's node process restarted in phase {phase} (pid {first_pid} -> {row['pid']})"
        if status != "stopped":
            if settled_at is None:
                rows.append(row)
                why = settle_check(
                    rows,
                    peers=peers,
                    start=start,
                    now=now,
                    window=window,
                    settle_min_s=settle_min_s,
                    settle_rss_kib=settle_rss_kib,
                )
                if why is None:
                    settled_at = now
                elif now - start >= settle_max_s:
                    reason = f"phase {phase} ({peers} upstream peers) never settled in {settle_max_s:.0f} s: {why}"
            elif not row.get("error"):
                row["measure"] = True
                measured += 1
        emit(row)
        if status == "stopped" or reason:
            break
        if measured >= samples:
            status = "measured"
            reason = f"phase {phase}: {measured} samples, settled after {settled_at - start:.0f} s"
            break
        sleep(interval)

    emit(
        {
            "type": "phase",
            "phase": phase,
            "peers": peers,
            "status": status,
            "reason": reason,
            "settle_s": None if settled_at is None else round(settled_at - start, 1),
        }
    )
    return status, reason


# ---------------------------------------------------------------------------
# The verdict
# ---------------------------------------------------------------------------


def _mode(values: Iterable[int]) -> int:
    return Counter(values).most_common(1)[0][0]


def summarize_phase(phase: Mapping[str, Any], rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """One phase's numbers from its measurement rows."""
    m = [r for r in rows if r.get("measure")]
    out: dict[str, Any] = {
        "phase": phase["phase"],
        "peers": phase["peers"],
        "status": phase["status"],
        "reason": phase.get("reason", ""),
        "settle_s": phase.get("settle_s"),
        "samples": len(m),
    }
    if not m:
        return out
    rss = [r["vmrss_kb"] for r in m]
    named = [r.get("named") or {} for r in m]
    out.update(
        pid=m[-1]["pid"],
        vmrss_kib={"mean": round(statistics.fmean(rss), 1), "min": min(rss), "max": max(rss)},
        threads=_mode(r["threads"] for r in m),
        names_readable=all(n.get("receive", 0) > 0 for n in named),
        named={k: _mode(n.get(k, 0) for n in named) for k, _p in THREAD_KINDS},
    )
    out["app_threads"] = sum(out["named"][k] for k in APP_KINDS)
    return out


def judge(
    records: Sequence[Mapping[str, Any]], *, rss_limit_kib: float = RSS_LIMIT_KIB
) -> dict[str, Any]:
    """The step's verdict and detail from the rows ``run_phase`` emitted."""
    phases = [r for r in records if r.get("type") == "phase"]
    summaries = [
        summarize_phase(
            p, [r for r in records if r.get("type") == "sample" and r.get("phase") == p["phase"]]
        )
        for p in phases
    ]
    detail: dict[str, Any] = {
        "expected": {
            "app_threads_per_peer": EXPECTED_APP_THREADS_PER_PEER,
            "threads_per_peer": EXPECTED_THREADS_PER_PEER,
            "thread_tolerance": THREAD_TOLERANCE,
            "harness_rss_kib_per_peer": HARNESS_RSS_KIB_PER_PEER,
            "min_high_watermark_kib": MIN_HIGH_WATERMARK_KIB,
            "pymalloc_arena_kib": PYMALLOC_ARENA_KIB,
            "rss_limit_kib": rss_limit_kib,
        },
        "phases": summaries,
    }

    def done(verdict: str, reason: str) -> dict[str, Any]:
        detail.update(verdict=verdict, reason=reason)
        return detail

    for s in summaries:
        if s["status"] != "measured" or not s["samples"]:
            return done(
                "fail" if s["status"] == "stopped" else "void",
                s["reason"] or f"phase {s['phase']} has no samples",
            )
    counts = sorted({s["peers"] for s in summaries})
    if len(counts) != 2:
        return done("void", f"need phases at two peer counts, have {counts}")
    lo_n, hi_n = counts
    lo = [s for s in summaries if s["peers"] == lo_n]
    hi = [s for s in summaries if s["peers"] == hi_n]

    # threads
    failures = []
    readable = all(s["names_readable"] for s in summaries)
    for s in summaries if readable else ():
        want_apps = EXPECTED_APP_THREADS_PER_PEER * s["peers"]
        if s["app_threads"] != want_apps or s["named"]["connection"] != s["peers"]:
            failures.append(
                f"phase {s['phase']}: {s['app_threads']} app threads and {s['named']['connection']}"
                f" Connection threads for {s['peers']} upstream peers (want {want_apps} and {s['peers']})"
            )
    thread_deltas = [(h["threads"] - lo_s["threads"]) / (hi_n - lo_n) for h in hi for lo_s in lo]
    for d in thread_deltas:
        if abs(d - EXPECTED_THREADS_PER_PEER) > THREAD_TOLERANCE:
            failures.append(
                f"{d:g} threads per upstream peer, want {EXPECTED_THREADS_PER_PEER} +- {THREAD_TOLERANCE}"
            )
    detail["threads"] = {
        "names_readable": readable,
        "delta_per_peer": thread_deltas,
        "app_threads": {s["phase"]: s["app_threads"] for s in summaries},
    }

    # RSS
    def mean(group: list[dict[str, Any]]) -> float:
        return statistics.fmean(s["vmrss_kib"]["mean"] for s in group)

    delta = (mean(hi) - mean(lo)) / (hi_n - lo_n)
    drift = max(
        (
            abs(a["vmrss_kib"]["mean"] - b["vmrss_kib"]["mean"])
            for g in (hi, lo)
            for a in g
            for b in g
        ),
        default=0.0,
    )
    spread = max((s["vmrss_kib"]["max"] - s["vmrss_kib"]["min"]) / 2 for s in summaries)
    bracketed = len(hi) > 1 or len(lo) > 1
    noise = max(drift, spread)
    lower, upper = delta - noise, delta + noise
    detail["rss"] = {
        f"{hi_n}_peer_kib": round(mean(hi), 1),
        f"{lo_n}_peer_kib": round(mean(lo), 1),
        "delta_kib_per_peer": round(delta, 1),
        "ratio_to_harness": round(delta / HARNESS_RSS_KIB_PER_PEER, 2),
        "drift_kib": round(drift, 1) if bracketed else None,
        "spread_kib": round(spread, 1),
        "noise_kib": round(noise, 1),
        "lower_kib": round(lower, 1),
        "upper_kib": round(upper, 1),
    }
    rss_text = (
        f"{delta:.0f} +- {noise:.0f} KiB per upstream peer (limit {rss_limit_kib:.0f} KiB,"
        f" harness {HARNESS_RSS_KIB_PER_PEER} KiB)"
    )
    if lower > rss_limit_kib:
        failures.append(f"RSS {rss_text} is over the limit")
    if failures:
        return done("fail", "; ".join(failures))
    if upper > rss_limit_kib:
        return done("void", f"inconclusive: RSS {rss_text} straddles the limit")
    names = "" if readable else " (thread names unreadable: judged on totals)"
    deltas = ", ".join(f"{d:g}" for d in thread_deltas)
    return done("pass", f"RSS {rss_text}; threads per upstream peer {deltas}{names}")


def amend(
    summary: Mapping[str, Any] | None, reason: str, *, if_empty: bool
) -> dict[str, Any] | None:
    """The driver's last word on ``summary.json``; ``None`` keeps the file.

    ``if_empty``: write a void only if the driver wrote no summary. Otherwise
    ``reason`` (vibe-relay could not be restored) turns a pass into a void and
    is appended to a fail or void.
    """
    if summary and if_empty:
        return None
    doc = dict(summary or {})
    if doc.get("verdict") in ("fail", "void"):
        doc["reason"] = f"{doc.get('reason', '')}; {reason}"
    else:
        if doc.get("verdict") == "pass":
            reason = f"{reason} (the measurement passed: {doc.get('reason', '')})"
        doc.update(verdict="void", reason=reason)
    return doc


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("one-peer")
    o.add_argument("--topology", type=Path, required=True)
    o.add_argument("--keep", required=True)
    o.add_argument("--drop", required=True)
    o.add_argument("--out", type=Path, required=True)
    c = sub.add_parser("check-args")
    c.add_argument("--args", type=Path, required=True)
    c.add_argument("--topology", required=True)
    s = sub.add_parser("sample")
    s.add_argument("--container", required=True)
    s.add_argument("--phase", required=True)
    s.add_argument("--peers", type=int, required=True)
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--interval", type=float, default=10.0)
    s.add_argument("--settle-min", type=float, default=180.0)
    s.add_argument("--settle-max", type=float, default=900.0)
    s.add_argument("--window", type=int, default=6)
    s.add_argument("--settle-rss-kib", type=int, default=PYMALLOC_ARENA_KIB)
    s.add_argument("--samples", type=int, default=12)
    s.add_argument("--proc-root", type=Path, default=Path("/proc"))
    s.add_argument("--cgroup-root", type=Path, default=Path("/sys/fs/cgroup"))
    s.add_argument("--docker", default="docker")
    j = sub.add_parser("judge")
    j.add_argument("--samples", type=Path, required=True)
    j.add_argument("--out", type=Path, required=True)
    j.add_argument("--rss-limit-kib", type=float, default=RSS_LIMIT_KIB)
    a = sub.add_parser("amend")
    a.add_argument("--summary", type=Path, required=True)
    a.add_argument("--reason", required=True)
    a.add_argument("--if-empty", action="store_true")
    args = p.parse_args(argv)

    if args.cmd == "one-peer":
        topo = _load_json(args.topology)
        if not isinstance(topo, dict):
            print(f"cannot read the topology {args.topology}")
            return 2
        try:
            out = one_peer_topology(topo, args.keep, args.drop)
        except ValueError as exc:
            print(exc)
            return 2
        args.out.write_text(json.dumps(out, indent=4) + "\n")
        print(f"one-peer topology: {_addresses(out)}")
        return 0
    if args.cmd == "check-args":
        got = _load_json(args.args)
        why = (
            check_args(got, args.topology) if isinstance(got, list) else f"cannot read {args.args}"
        )
        if why:
            print(why)
            return 2
        return 0
    if args.cmd == "sample":
        read = make_reader(args.container, args.proc_root, args.cgroup_root, args.docker)
        with args.out.open("a") as fh:

            def emit(row: dict[str, Any]) -> None:
                fh.write(json.dumps(row, sort_keys=True) + "\n")
                fh.flush()

            status, reason = run_phase(
                read,
                emit,
                phase=args.phase,
                peers=args.peers,
                interval=args.interval,
                settle_min_s=args.settle_min,
                settle_max_s=args.settle_max,
                window=args.window,
                settle_rss_kib=args.settle_rss_kib,
                samples=args.samples,
            )
        print(reason)
        return {"measured": 0, "stopped": 1}.get(status, 2)
    if args.cmd == "judge":
        try:
            lines = args.samples.read_text().splitlines()
            records = [json.loads(line) for line in lines if line.strip()]
        except (OSError, ValueError) as exc:
            records, err = [], str(exc)
        else:
            err = ""
        detail = (
            judge(records, rss_limit_kib=args.rss_limit_kib)
            if records
            else {"verdict": "void", "reason": f"no samples ({err or 'empty file'})"}
        )
        args.out.write_text(json.dumps(detail, indent=2, sort_keys=True) + "\n")
        print(f"{detail['verdict']}\t{detail['reason']}")
        return EXIT[detail["verdict"]]
    # amend
    current = _load_json(args.summary)
    doc = amend(
        current if isinstance(current, dict) else None, args.reason, if_empty=args.if_empty
    )
    if doc is not None:
        args.summary.write_text(json.dumps(doc, sort_keys=True) + "\n")
    else:
        doc = current
    return EXIT.get(doc.get("verdict", "void"), 2)


if __name__ == "__main__":
    sys.exit(main())
