"""Host side of the M7.2.6 kill-cycle harness (``infra/devnet/scripts/killcycle.sh``).

Invariant under test (process kill): **every adopted block survives a process
kill**. The ChainDB writes a block to the VolatileDB before chain selection
can adopt it (ChainSel.hs:450-457), so once vibe-node has traced a block as
adopted, its bytes are in the page cache, and a SIGKILL of the process cannot
take them away. This is *not* the power-loss invariant: nothing here checks
what reached the disk platter (that is ``--mode power-loss``, m7.0.14).

This module is standard library only and runs on the devnet host's own
python3 (3.10 or later), outside the containers, with
``PYTHONPATH=packages/vibe-tools/src`` (as ``memsoak.sh`` runs the memory
sampler). It provides:

* the seeded kill schedule (:func:`kill_schedule`): the same seed gives the
  same sleeps;
* the parser of vibe-node's adoption trace (:func:`parse_event`), the lines
  the ChainDB logs with ``VIBE_TRACE_ADD_BLOCK=1``
  (``vibe.cardano.node.chain_db_trace.render_add_block_event``, Haskell's
  ``TraceAddBlockEvent`` ``AddedToCurrentChain`` / ``SwitchedToAFork``), and
  the replay of those events into the adopted blocks, the selected chain and
  the blocks known to have left it (:func:`replay`), which the checker
  (:mod:`vibe.tools.devnet.killcheck`) shares;
* the resync bar and the exit-code rule for a kill;
* the resync and convergence decisions over the tips of the three nodes
  (``infra/devnet/scripts/probe_tip.py`` output);
* one ``cycles.jsonl`` line per cycle, and ``report.json``.

Nothing written here names the host: no host name, path, user or hardware;
the load averages are the only host figures.

Usage (the script calls these; see ``--help`` of each)::

    python3 -m vibe.tools.devnet.killcycle schedule --seed 7 --cycles 100 --min 10 --max 60
    python3 -m vibe.tools.devnet.killcycle new-seed
    python3 -m vibe.tools.devnet.killcycle signum --signal KILL
    python3 -m vibe.tools.devnet.killcycle log-tip --events adoptions.log
    python3 -m vibe.tools.devnet.killcycle resync-bar --before TIP --check check.json
    python3 -m vibe.tools.devnet.killcycle resynced --before BAR --probe tips.json --events new.log
    python3 -m vibe.tools.devnet.killcycle converged --probe tips.json --events adoptions.log --running 1
    python3 -m vibe.tools.devnet.killcycle haskell-ready --probe tips.json --min-block 20
    python3 -m vibe.tools.devnet.killcycle cycle --cycle 1 ... >> cycles.jsonl
    python3 -m vibe.tools.devnet.killcycle report --cycles cycles.jsonl --final final.json ...
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import secrets
import signal
import statistics
import sys
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "INVARIANT",
    "AddBlockEvent",
    "Adoptions",
    "Point",
    "decide_converged",
    "decide_resynced",
    "expected_exit_codes",
    "kill_schedule",
    "main",
    "parse_event",
    "read_events",
    "replay",
    "resync_bar",
    "resync_reason",
    "signal_number",
]

INVARIANT = (
    "every adopted block survives a process kill: data written before chain "
    "selection stays in the page cache (this is NOT the power-loss invariant)"
)

#: ``TraceAddBlockEvent.<kind> <json>`` (the node's ChainDB tracer,
#: ``vibe.cardano.node.chain_db_trace.render_add_block_event``).
_EVENT_RE = re.compile(r"TraceAddBlockEvent\.(AddedToCurrentChain|SwitchedToAFork) (\{.*\})\s*$")

#: The predecessor the ChainDB records for the first block of a chain.
GENESIS_PREV = "00" * 32


@dataclass(frozen=True)
class Point:
    """A block: slot, header hash (hex) and block number."""

    slot: int
    hash: str
    block_no: int

    @classmethod
    def from_list(cls, v: Sequence[Any]) -> Point:
        return cls(int(v[0]), str(v[1]), int(v[2]))

    @classmethod
    def from_json(cls, v: dict | None) -> Point | None:
        if not v:
            return None
        return cls(int(v["slot"]), str(v["hash"]), int(v["block_no"]))

    def to_json(self) -> dict:
        return {"slot": self.slot, "hash": self.hash, "block_no": self.block_no}


@dataclass(frozen=True)
class AddBlockEvent:
    """One adoption trace event (``AddedToCurrentChain`` or ``SwitchedToAFork``)."""

    kind: str
    new_tip: Point
    headers: tuple
    prev: str
    rollback: int
    intersection: Point | None


def parse_event(line: str) -> AddBlockEvent | None:
    """The adoption event on one log line, or ``None``.

    Accepts the node's text log format (``... INFO TraceAddBlockEvent.<kind>
    {json}``) and its JSON format (``VIBE_LOG_FORMAT=json``: the event is the
    ``message`` field).
    """
    text = line.strip()
    if text.startswith("{"):
        try:
            text = str(json.loads(text).get("message", ""))
        except ValueError:
            pass
    m = _EVENT_RE.search(text)
    if m is None:
        return None
    try:
        body = json.loads(m.group(2))
        inter = body.get("intersection")
        return AddBlockEvent(
            kind=m.group(1),
            new_tip=Point.from_list(body["newtip"]),
            headers=tuple(Point.from_list(h) for h in body.get("headers", [])),
            prev=str(body.get("prev", "")),
            rollback=int(body.get("rollback", 0)),
            intersection=Point.from_list(inter) if inter else None,
        )
    except (KeyError, ValueError, TypeError, IndexError):
        return None


def read_events(path: Path) -> list:
    """Every adoption event in a log file, in order (other lines skipped)."""
    out = []
    if not path.exists():
        return out
    with path.open(errors="replace") as fh:
        for line in fh:
            ev = parse_event(line)
            if ev is not None:
                out.append(ev)
    return out


@dataclass
class Adoptions:
    """What the adoption trace says vibe-node adopted.

    ``adopted``: every block ever traced as added to the selected chain
    (hash -> point). ``selected``: the selected chain as the events rebuild
    it, oldest first, at the last event; ``tip`` is its last block.
    ``dropped``: the hashes of adopted blocks known to have *left* the
    selected chain (cut off by a later event that follows an older block) and
    not adopted again since: the only adopted blocks the VolatileDB may have
    garbage-collected.

    ``resets`` counts events whose predecessor was not on the rebuilt chain
    (after a restart the first event follows the restored tip, which can be a
    block the killed run stored but did not trace). The replay then walks back
    from that predecessor through the parent links (the trace's, and
    ``parent_of``'s) to the rebuilt chain and cuts it there, as a fork switch.
    When the walk cannot reach the rebuilt chain (``unlinked``), nothing is
    known about how the old chain relates to the new one: its blocks are NOT
    marked dropped, so they stay required.
    """

    adopted: dict = field(default_factory=dict)
    selected: list = field(default_factory=list)
    dropped: set = field(default_factory=set)
    events: int = 0
    fork_switches: int = 0
    resets: int = 0
    unlinked: int = 0

    @property
    def tip(self) -> Point | None:
        return self.selected[-1] if self.selected else None

    def selected_hashes(self) -> set:
        return {p.hash for p in self.selected}


#: ``parent_of(hash hex)``: ``(predecessor hash hex, point)`` of a block the
#: trace does not carry (the checker reads it from the VolatileDB), or ``None``.
ParentOf = Callable[[str], "tuple[str, Point] | None"]


def replay(events: Iterable, parent_of: ParentOf | None = None) -> Adoptions:
    """Rebuild the adopted blocks, the selected chain and the dropped blocks.

    Each event's headers follow ``prev`` (``headers[0]`` follows ``prev``,
    each later header the one before it). When ``prev`` is on the rebuilt
    chain, the chain is cut after ``prev`` and the headers appended: an
    extension cuts nothing; a fork switch cuts the rolled-back blocks, which
    become ``dropped``. When ``prev`` is not on it (``resets``), the replay
    walks back from ``prev`` through the parent links until it meets the
    rebuilt chain, cuts the chain there (the blocks after the meeting point
    are dropped) and appends the walked blocks and the headers. If the walk
    ends at an unknown block (``unlinked``), the rebuilt chain starts again
    from the walked blocks and the headers and the old chain's blocks are
    left required (not dropped); if it ends at genesis without meeting the
    rebuilt chain, every block of the rebuilt chain left it (dropped).
    """
    a = Adoptions()
    index: dict = {}  # hash -> position in a.selected
    parent: dict = {}  # hash -> predecessor hash, from the trace

    def cut(at: int) -> None:
        for p in a.selected[at:]:
            index.pop(p.hash, None)
            a.dropped.add(p.hash)
        del a.selected[at:]

    def append(p: Point) -> None:
        a.dropped.discard(p.hash)
        index[p.hash] = len(a.selected)
        a.selected.append(p)

    for ev in events:
        a.events += 1
        if ev.kind == "SwitchedToAFork":
            a.fork_switches += 1
        prev = ev.prev
        for p in ev.headers:
            a.adopted[p.hash] = p
            parent.setdefault(p.hash, prev)
            prev = p.hash
        if ev.prev in index:
            cut(index[ev.prev] + 1)
            path: list = []
        else:
            if a.selected:
                a.resets += 1
            path, meet = _walk_back(ev.prev, index, parent, a.adopted, parent_of)
            if meet in index:
                cut(index[meet] + 1)
            elif meet == GENESIS_PREV:
                cut(0)
            else:
                if a.selected:
                    a.unlinked += 1
                a.selected = []
                index.clear()
        for p in path:
            append(p)
        for p in ev.headers:
            append(p)
    return a


def _walk_back(
    h: str, index: dict, parent: dict, adopted: dict, parent_of: ParentOf | None
) -> tuple:
    """``(blocks walked, oldest first, where the walk stopped)``: from ``h``
    back through the parent links until a block of the rebuilt chain
    (``index``), genesis, or a block whose parent is unknown (``None``).
    """
    path: list = []
    seen: set = set()
    while h not in index and h != GENESIS_PREV:
        if h in seen:  # a malformed trace: a parent loop
            return [], None
        seen.add(h)
        if h in parent and h in adopted:
            point, nxt = adopted[h], parent[h]
        else:
            got = parent_of(h) if parent_of is not None else None
            if got is None:
                path.reverse()
                return path, None
            nxt, point = got
        path.append(point)
        h = nxt
    path.reverse()
    return path, h


def kill_schedule(seed: int, cycles: int, min_s: float, max_s: float) -> list:
    """The sync time before each kill: uniform in ``[min_s, max_s]``, rounded
    to 0.1 s, from ``random.Random(seed)``. The same arguments always give
    the same list (Python's Mersenne Twister and ``uniform`` are stable
    across versions).
    """
    if cycles < 0 or min_s < 0 or max_s < min_s:
        raise ValueError(f"bad schedule: cycles={cycles} min={min_s} max={max_s}")
    rng = random.Random(seed)
    return [round(rng.uniform(min_s, max_s), 1) for _ in range(cycles)]


# ---- tips -----------------------------------------------------------------


def _probe_tips(path: Path | None) -> dict:
    """``{node: Point | None}`` from a ``probe_tip.py`` output file.

    ``None`` for a node that did not answer and for an empty chain: Origin
    (``{"origin": true}``), or the all-zero hash at slot 0 that vibe-node's
    chain-sync server sends for an empty chain instead of Haskell's
    ``TipGenesis`` (seen on a local start of the ``vibe-relay`` argv).
    """
    if path is None or not path.exists():
        return {}
    try:
        data = json.loads(path.read_text() or "{}")
    except ValueError:
        return {}
    out = {}
    for name, v in (data.get("tips") or {}).items():
        tip = Point.from_json(v) if isinstance(v, dict) and "hash" in v else None
        out[name] = None if tip is not None and tip.hash == GENESIS_PREV else tip
    return out


def resync_reason(before: Point | None, vibe_tip: Point | None, haskell: list) -> str | None:
    """Why vibe counts as resynced, or ``None``: ``"first"`` (no pre-kill tip,
    and vibe has one), ``"past"`` (a higher block number than ``before``), or
    ``"haskell-tip"`` (the same block as a Haskell node's tip).
    """
    if vibe_tip is None:
        return None
    if before is None:
        return "first"
    if vibe_tip.block_no > before.block_no:
        return "past"
    if any(h is not None and h.hash == vibe_tip.hash for h in haskell):
        return "haskell-tip"
    return None


def decide_resynced(before: Point | None, vibe_tip: Point | None, haskell: list) -> bool:
    """Resynced: vibe's tip is past its pre-kill tip (a higher block number),
    or equal to a Haskell node's tip. With no pre-kill tip, any tip counts.
    """
    return resync_reason(before, vibe_tip, haskell) is not None


def resync_bar(trace_tip: Point | None, restored_tip: Point | None) -> Point | None:
    """The tip a restart must pass: the higher of the trace's tip before the
    kill and the tip the checker restored from the stopped database. A kill
    after a block's ``put_block`` and before its trace line restores one block
    past the trace; without this bar, that block alone would count as synced.
    """
    if trace_tip is None or (
        restored_tip is not None and restored_tip.block_no > trace_tip.block_no
    ):
        return restored_tip
    return trace_tip


def signal_number(name: str) -> int:
    """``KILL``, ``SIGKILL`` or ``9`` -> 9 (Linux numbering for the common
    signals; the devnet host is Linux).
    """
    s = name.strip().upper()
    if s.isdigit():
        return int(s)
    return int(signal.Signals[s if s.startswith("SIG") else "SIG" + s])


def expected_exit_codes(sig: str, forced: bool) -> list:
    """The container exit codes a kill by ``sig`` can give: 128 + the signal
    number (137 for KILL; also after the forced SIGKILL), or 0 for a
    non-KILL signal the node handles by shutting down. Anything else, or a
    container that was not running at the kill, means vibe died on its own.
    """
    n = signal_number(sig)
    if forced or n == signal.SIGKILL:
        return [128 + int(signal.SIGKILL)]
    return [128 + n, 0]


def decide_converged(vibe_tip: Point | None, haskell: list) -> bool:
    """Converged: both Haskell nodes report a tip and vibe's tip is the same block."""
    return (
        vibe_tip is not None
        and len(haskell) >= 2
        and all(h is not None and h.hash == vibe_tip.hash for h in haskell)
    )


def _tips(probe: Path | None, events: Path | None, vibe: str) -> tuple:
    """(vibe tip, how it was read, Haskell tips by node): vibe's tip from the
    probe when it answered, else from its adoption trace.
    """
    tips = _probe_tips(probe)
    haskell = {k: v for k, v in tips.items() if k != vibe}
    vibe_tip, via = tips.get(vibe), "probe"
    if vibe_tip is None and events is not None:
        vibe_tip, via = replay(read_events(events)).tip, "trace"
    if vibe_tip is None:
        via = None
    return vibe_tip, via, haskell


def _tip_json(p: Point | None) -> dict | None:
    return p.to_json() if p is not None else None


def _loadavg() -> list | None:
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return None


# ---- report ---------------------------------------------------------------


def _stats(xs: list) -> dict | None:
    if not xs:
        return None
    s = sorted(xs)

    def pct(q: float) -> float:
        return s[min(len(s) - 1, max(0, round(q * (len(s) - 1))))]

    return {
        "n": len(s),
        "min": s[0],
        "p50": pct(0.5),
        "mean": round(statistics.fmean(s), 2),
        "p95": pct(0.95),
        "max": s[-1],
    }


def build_report(cycles: list, final: dict, params: dict) -> dict:
    """``report.json``: counts, failures, the seed and parameters, the final
    tip comparison, and the restart-to-resync statistics.
    """
    failures = []
    passed = check_failed = check_errors = resync_timeouts = 0
    died_on_its_own = untraced_runs = run_events = 0
    resync = []
    for c in cycles:
        # vibe must still be running when the signal is sent, and exit by it:
        # a node that died on its own and was restarted by the harness is an
        # intervention the acceptance rules out.
        if c.get("running_at_kill") is not True or c.get("exit_ok") is not True:
            died_on_its_own += 1
            failures.append(
                {
                    "cycle": c["cycle"],
                    "reason": "vibe was not running at the kill, or did not exit by the signal",
                    "details": {
                        "running_at_kill": c.get("running_at_kill"),
                        "exit_code": c.get("exit_code"),
                        "expected_exit_codes": c.get("expected_exit_codes"),
                    },
                }
            )
        # A run that synced (its restart passed the bar, by the probe) must
        # have traced it: otherwise the trace, and so the check, is blind.
        events = c.get("run_events")
        run_events += events or 0
        if events == 0 and c.get("run_resync_reason") in ("first", "past"):
            untraced_runs += 1
            failures.append(
                {
                    "cycle": c["cycle"],
                    "reason": "the run synced blocks but traced no adoption",
                    "details": {"run_resync_reason": c.get("run_resync_reason")},
                }
            )
        verdict = (c.get("check") or {}).get("verdict")
        if verdict == "pass":
            passed += 1
        elif verdict == "fail":
            check_failed += 1
            failures.append(
                {
                    "cycle": c["cycle"],
                    "reason": "check failed",
                    "details": c["check"].get("details"),
                }
            )
        else:
            check_errors += 1
            failures.append(
                {"cycle": c["cycle"], "reason": "checker error", "details": c.get("check")}
            )
        if c.get("restart_to_resync_s") is None:
            resync_timeouts += 1
            failures.append(
                {
                    "cycle": c["cycle"],
                    "reason": "no resync within RESTART_TIMEOUT_S",
                    "details": {"tip_before_kill": c.get("tip_before_kill")},
                }
            )
        else:
            resync.append(c["restart_to_resync_s"])
    converged = bool(final.get("converged"))
    expected = int(params.get("cycles", len(cycles)))
    if run_events == 0:
        failures.append({"cycle": None, "reason": "no adoption was traced in any run"})
    if final.get("running_at_end") is not True:
        failures.append({"cycle": None, "reason": "vibe was not running at the final comparison"})
    if "aborted_exit" in params:
        reason = f"the harness aborted (exit {params['aborted_exit']})"
        if params.get("abort_reason"):
            reason += f": {params['abort_reason']}"
        failures.append({"cycle": None, "reason": reason})
    ok = (
        len(cycles) == expected
        and check_failed == 0
        and check_errors == 0
        and resync_timeouts == 0
        and died_on_its_own == 0
        and untraced_runs == 0
        and run_events > 0
        and final.get("running_at_end") is True
        and "aborted_exit" not in params
        and converged
    )
    return {
        "invariant": INVARIANT,
        "mode": params.get("mode", "process-kill"),
        "ok": ok,
        "seed": params.get("seed"),
        "parameters": params,
        "counts": {
            "cycles_planned": expected,
            "cycles_run": len(cycles),
            "check_passed": passed,
            "check_failed": check_failed,
            "check_errors": check_errors,
            "resync_timeouts": resync_timeouts,
            "died_on_its_own": died_on_its_own,
            "untraced_runs": untraced_runs,
            "traced_events": run_events,
        },
        "failures": failures,
        "restart_to_resync_s": _stats(resync),
        "final_tips": final,
        "loadavg_at_report": _loadavg(),
    }


# ---- CLI ------------------------------------------------------------------


def _read_json(path: str | None) -> Any:
    if not path:
        return None
    p = Path(path)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text() or "null")
    except ValueError:
        return {"unparsed": p.read_text()[-2000:]}


def _parse_tip_arg(s: str | None) -> Point | None:
    if not s or s == "null":
        return None
    return Point.from_json(json.loads(s))


def _cmd_schedule(a: argparse.Namespace) -> int:
    for s in kill_schedule(a.seed, a.cycles, a.min, a.max):
        print(s)
    return 0


def _cmd_new_seed(_a: argparse.Namespace) -> int:
    print(secrets.randbelow(2**31))
    return 0


def _cmd_log_tip(a: argparse.Namespace) -> int:
    print(json.dumps(_tip_json(replay(read_events(Path(a.events))).tip)))
    return 0


def _cmd_signum(a: argparse.Namespace) -> int:
    try:
        print(signal_number(a.signal))
    except (KeyError, ValueError):
        print(f"killcycle: unknown signal {a.signal!r}", file=sys.stderr)
        return 2
    return 0


def _cmd_resync_bar(a: argparse.Namespace) -> int:
    check = _read_json(a.check)
    restored = check.get("restored_tip") if isinstance(check, dict) else None
    restored_tip = Point.from_json(restored) if isinstance(restored, dict) else None
    print(json.dumps(_tip_json(resync_bar(_parse_tip_arg(a.before), restored_tip))))
    return 0


def _cmd_resynced(a: argparse.Namespace) -> int:
    before = _parse_tip_arg(a.before)
    vibe_tip, via, haskell = _tips(Path(a.probe), Path(a.events) if a.events else None, a.vibe)
    reason = resync_reason(before, vibe_tip, list(haskell.values()))
    print(
        json.dumps(
            {
                "resynced": reason is not None,
                "reason": reason,
                "bar": _tip_json(before),
                "vibe_tip": _tip_json(vibe_tip),
                "via": via,
            }
        )
    )
    return 0 if reason is not None else 1


def _cmd_converged(a: argparse.Namespace) -> int:
    vibe_tip, via, haskell = _tips(Path(a.probe), Path(a.events) if a.events else None, a.vibe)
    ok = decide_converged(vibe_tip, list(haskell.values()))
    print(
        json.dumps(
            {
                "converged": ok,
                "running_at_end": None if a.running is None else bool(a.running),
                "vibe": {"node": a.vibe, "tip": _tip_json(vibe_tip), "via": via},
                "haskell": {k: _tip_json(v) for k, v in sorted(haskell.items())},
            }
        )
    )
    return 0 if ok else 1


def _cmd_haskell_ready(a: argparse.Namespace) -> int:
    _vibe, _via, haskell = _tips(Path(a.probe), None, a.vibe)
    ok = len(haskell) >= 2 and all(
        h is not None and h.block_no >= a.min_block for h in haskell.values()
    )
    print(json.dumps({"ready": ok, "haskell": {k: _tip_json(v) for k, v in haskell.items()}}))
    return 0 if ok else 1


def _cmd_cycle(a: argparse.Namespace) -> int:
    check = _read_json(a.check)
    if not isinstance(check, dict) or "verdict" not in check:
        check = {"verdict": "error", "rc": a.check_rc, "output": check}
    resync = _read_json(a.resync) or {}
    run_start = _read_json(a.run_start) or {}
    expected = expected_exit_codes(a.signal, bool(a.forced_kill))
    line = {
        "cycle": a.cycle,
        "sleep_s": a.sleep,
        "signal": a.signal,
        "kill_at": a.kill_at,
        "exit_code": a.exit_code,
        "expected_exit_codes": expected,
        "exit_ok": a.exit_code in expected,
        "running_at_kill": None if a.running_at_kill is None else bool(a.running_at_kill),
        "forced_kill_after_stop_timeout": bool(a.forced_kill),
        # The run the kill ended: how its start was judged resynced, and how
        # many adoption events it traced.
        "run_resync_reason": run_start.get("reason"),
        "run_events": len(read_events(Path(a.run_log))) if a.run_log else None,
        "tip_before_kill": _tip_json(_parse_tip_arg(a.tip_before)),
        "resync_bar": _tip_json(_parse_tip_arg(a.resync_bar)),
        "check": {
            "verdict": check.get("verdict"),
            "rc": a.check_rc,
            "details": {k: v for k, v in check.items() if k != "verdict"},
        },
        "restart_to_resync_s": a.resync_s if a.resync_s is not None and a.resync_s >= 0 else None,
        "tip_after_resync": resync.get("vibe_tip"),
        "tip_after_resync_via": resync.get("via"),
        "loadavg": _loadavg(),
    }
    print(json.dumps(line, sort_keys=True))
    return 0


def _cmd_report(a: argparse.Namespace) -> int:
    cycles = []
    p = Path(a.cycles)
    if p.exists():
        for raw in p.read_text().splitlines():
            if raw.strip():
                cycles.append(json.loads(raw))
    final = _read_json(a.final) or {"converged": False, "reason": "no final comparison"}
    params: dict = {}
    for kv in a.param or []:
        k, _, v = kv.partition("=")
        params[k] = int(v) if v.lstrip("-").isdigit() else v
    report = build_report(cycles, final, params)
    text = json.dumps(report, indent=2, sort_keys=True)
    Path(a.out).write_text(text + "\n")
    print(text)
    return 0 if report["ok"] else 1


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="killcycle", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("schedule", help="print the seeded sleep before each kill, one per line")
    s.add_argument("--seed", type=int, required=True)
    s.add_argument("--cycles", type=int, required=True)
    s.add_argument("--min", type=float, required=True)
    s.add_argument("--max", type=float, required=True)
    s.set_defaults(fn=_cmd_schedule)

    s = sub.add_parser("new-seed", help="print a fresh random seed")
    s.set_defaults(fn=_cmd_new_seed)

    s = sub.add_parser("signum", help="print a signal's number; exit 2 if unknown")
    s.add_argument("--signal", required=True)
    s.set_defaults(fn=_cmd_signum)

    s = sub.add_parser("resync-bar", help="the higher of --before and the check's restored tip")
    s.add_argument("--before", help="vibe's trace tip before the kill (JSON or null)")
    s.add_argument("--check", help="the checker's JSON output (its restored_tip)")
    s.set_defaults(fn=_cmd_resync_bar)

    s = sub.add_parser("log-tip", help="print the tip the adoption trace ends on (JSON or null)")
    s.add_argument("--events", required=True)
    s.set_defaults(fn=_cmd_log_tip)

    for name, fn in (("resynced", _cmd_resynced), ("converged", _cmd_converged)):
        s = sub.add_parser(name)
        s.add_argument("--probe", required=True, help="probe_tip.py output")
        s.add_argument("--events", help="adoption trace, the fallback for vibe's tip")
        s.add_argument("--vibe", default="vibe-relay", help="vibe's node name in the probe")
        if name == "resynced":
            s.add_argument("--before", help="the tip to pass (resync-bar; JSON or null)")
        else:
            s.add_argument("--running", type=int, help="1: vibe's container is running")
        s.set_defaults(fn=fn)

    s = sub.add_parser("haskell-ready", help="exit 0 once both Haskell tips reach --min-block")
    s.add_argument("--probe", required=True)
    s.add_argument("--vibe", default="vibe-relay")
    s.add_argument("--min-block", type=int, required=True)
    s.set_defaults(fn=_cmd_haskell_ready)

    s = sub.add_parser("cycle", help="print one cycles.jsonl line")
    s.add_argument("--cycle", type=int, required=True)
    s.add_argument("--sleep", type=float, required=True)
    s.add_argument("--signal", required=True)
    s.add_argument("--kill-at", required=True)
    s.add_argument("--exit-code", type=int, default=None, help="the container's exit code")
    s.add_argument("--forced-kill", type=int, default=0, help="1: SIGKILL after STOP_TIMEOUT_S")
    s.add_argument("--running-at-kill", type=int, help="1: the container ran when signalled")
    s.add_argument("--run-log", help="the adoption lines of the run the kill ended")
    s.add_argument("--run-start", help="the resynced output that started that run (JSON)")
    s.add_argument("--tip-before")
    s.add_argument("--resync-bar", help="the tip the restart had to pass (JSON or null)")
    s.add_argument("--check", help="the checker's JSON output file")
    s.add_argument("--check-rc", type=int, default=None)
    s.add_argument("--resync-s", type=float, default=None, help="negative: timed out")
    s.add_argument("--resync", help="the last resynced output (JSON file)")
    s.set_defaults(fn=_cmd_cycle)

    s = sub.add_parser("report", help="write report.json; exit 1 unless the run passed")
    s.add_argument("--cycles", required=True)
    s.add_argument("--final", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--param", action="append", help="KEY=VALUE, recorded in the report")
    s.set_defaults(fn=_cmd_report)

    a = ap.parse_args(argv)
    return int(a.fn(a))


if __name__ == "__main__":
    sys.exit(main())
