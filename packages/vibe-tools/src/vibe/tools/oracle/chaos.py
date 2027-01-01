"""Host side of the power-loss chaos lane (m7.0.14, Plane VNODE-482).

``infra/devnet/scripts/killcycle.sh MODE=power-loss`` cuts the power to a
keyless relay (``vibe-relay``, or the Haskell control ``haskell-relay``) whose
database sits on LazyFS (``infra/devnet/chaos/``), and checks that the node
recovers on its own. A cut is a LazyFS crash (LazyFS drops every un-fsynced
page and kills itself, so nothing written after the cut can land) or, for a
``timed`` cut, ``docker kill -s KILL`` of the container (which ends LazyFS with
the node: its un-fsynced pages go the same way); then the container is
started again on what the backing volume holds.

Invariant under test (power loss): **the node opens its database after a
power cut at any moment and re-converges on the Haskell nodes' tip with no
intervention.** Blocks may be lost: neither Haskell nor vibe-node fsyncs block
or snapshot data (``Ouroboros.Consensus.Storage.LedgerDB.Snapshots``,
Snapshots.hs:548, "we don't fsync"; the ImmutableDB and VolatileDB append
with ``hPutAll``), so a cut may take the last blocks, and recovery truncates
or re-validates instead. Haskell's counterpart is the clean-shutdown marker
(``Ouroboros.Consensus.Node.Recovery``, Recovery.hs:28-113): the marker is
removed once the ChainDB is open and written back only on a clean shutdown,
so a cut leaves it missing and the next start traces
``TraceLastShutdownUnclean`` (Recovery.hs:82) and validates the whole
database (``ValidateAllChunks`` for the ImmutableDB, ImmutableDB/Impl.hs and
Impl/Validation.hs; ``ValidateAll`` for the VolatileDB, which truncates a torn
block file, VolatileDB/Impl/Parser.hs). The system-level analogue of the
storage state machine's crash model
(``Test.Ouroboros.Storage.ChainDB.StateMachine``, StateMachine.hs:246-267).

The Haskell control (cardano-node 11.2.4 under the same LazyFS mount and the
same seeded schedule) must recover in every cycle before a vibe result
counts: that is the evidence the harness cuts the power fairly.

Standard library only, Python 3.10 or later, like
:mod:`vibe.tools.devnet.killcycle` (whose tip and resync helpers it reuses):
it runs on the devnet host's python3, and :func:`census` also runs inside the
``vibe-devnet-init`` image (Debian's python3) over a stopped node's volume.
It provides:

* the file classes a cut aims at (:data:`FILE_CLASSES`): ImmutableDB chunk
  appends, VolatileDB block-file writes and ledger snapshot writes, by path
  pattern for both nodes' layouts, plus ``timed`` (no target);
* the seeded schedule (:func:`power_loss_schedule`): per cycle, the sync time
  and the file class, drawn by weight from ``random.Random(seed)``;
* the reader of LazyFS's own log lines (:func:`lazyfs_summary`): was the
  fault armed, did it fire, how many un-fsynced bytes it dropped and in which
  files;
* the census of a database directory (:func:`census`): files and bytes per
  class, empty files, the clean-shutdown marker;
* one ``cycles.jsonl`` line per cycle and ``report.json``.

Nothing written here names the host: no host name, path, user or hardware;
the load averages are the only host figures, and LazyFS's file paths are
reduced to the part under the database directory.

Usage (the script calls these; see ``--help`` of each)::

    python3 -m vibe.tools.oracle.chaos schedule --seed 7 --cycles 50 --min 10 --max 60
    python3 -m vibe.tools.oracle.chaos fault --class volatile-block
    python3 -m vibe.tools.oracle.chaos node-tip --probe tips.json --node haskell-relay
    python3 -m vibe.tools.oracle.chaos census --db /vol/db
    python3 -m vibe.tools.oracle.chaos cycle --cycle 1 ... >> cycles.jsonl
    python3 -m vibe.tools.oracle.chaos report --cycles cycles.jsonl --final final.json ...
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import statistics
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "CUT_KINDS",
    "DEFAULT_WEIGHTS",
    "FILE_CLASSES",
    "INVARIANT",
    "FileClass",
    "build_report",
    "census",
    "classify",
    "lazyfs_summary",
    "main",
    "parse_weights",
    "power_loss_schedule",
]

INVARIANT = (
    "after a power cut at any moment (LazyFS drops every un-fsynced write) the "
    "node opens its database and re-converges on the Haskell tip with no "
    "intervention; blocks may be lost (nothing is fsynced, as in Haskell)"
)


@dataclass(frozen=True)
class FileClass:
    """Where a cut aims: the LazyFS operation and the path pattern it fires on.

    ``pattern`` is an ECMAScript regex LazyFS wraps in ``.*...*`` and matches
    against the backing path (``/data/db/...`` in the chaos images), so it
    must not contain ``::`` (LazyFS's command separator).
    """

    name: str
    op: str
    pattern: str
    haskell: str
    vibe: str


#: The cut targets. Each pattern matches both nodes' layouts, so one schedule
#: drives the Haskell control and vibe alike.
FILE_CLASSES: dict = {
    c.name: c
    for c in (
        FileClass(
            "immutable-chunk",
            "write",
            "/db/immutable/([0-9]+[.]chunk|chunks/)",
            "ImmutableDB appendBlock: NNNNN.chunk (ImmutableDB/Impl.hs appendBlockImpl, "
            "hPutAll to the chunk, then the primary and secondary index)",
            "immutable/chunks/ (the legacy layout until m7.2.7)",
        ),
        FileClass(
            "volatile-block",
            "write",
            "/db/volatile/blocks-[0-9]+[.]dat",
            "VolatileDB putBlock: blocks-N.dat (VolatileDB/Impl.hs putBlockImpl, hPutAll)",
            "volatile/blocks-N.dat (the Haskell-format VolatileDB)",
        ),
        FileClass(
            "ledger-snapshot",
            "write",
            "/db/ledger",
            "LedgerDB snapshot: ledger/<slot>/ (LedgerDB/Snapshots.hs, V2 writeSnapshot)",
            "ledger/<slot>/ (the same LedgerDB snapshots since the M7.6.9d cutover)",
        ),
        FileClass("timed", "", "", "no target: cut at the scheduled time", "the same"),
    )
}

DEFAULT_WEIGHTS = {"immutable-chunk": 3, "volatile-block": 3, "ledger-snapshot": 2, "timed": 2}

#: How a cut was made: the armed LazyFS fault fired (``fault``); a timed cut
#: (``timed``); a targeted cut whose write did not come within the arm window,
#: so the harness cut by the clock (``timed-fallback``); or the node was no
#: longer running when the cut was due, or died during the arm window before
#: the fault fired (``died``: a failure, the harness never restarts a node
#: that stopped on its own).
CUT_KINDS = ("fault", "timed", "timed-fallback", "died")


def parse_weights(text: str | None) -> dict:
    """``"immutable-chunk=3,timed=1"`` -> ``{name: weight}``; classes not named
    get weight 0. An empty text gives :data:`DEFAULT_WEIGHTS`.
    """
    if not text:
        return dict(DEFAULT_WEIGHTS)
    out = {name: 0 for name in FILE_CLASSES}
    for part in text.split(","):
        name, sep, w = part.strip().partition("=")
        if not sep or name not in FILE_CLASSES:
            raise ValueError(
                f"bad weight {part!r}: NAME=WEIGHT, NAME one of {sorted(FILE_CLASSES)}"
            )
        weight = int(w)
        if weight < 0:
            raise ValueError(f"negative weight {part!r}")
        out[name] = weight
    if not any(out.values()):
        raise ValueError("every weight is 0")
    return out


def power_loss_schedule(
    seed: int, cycles: int, min_s: float, max_s: float, weights: dict | None = None
) -> list:
    """Per cycle ``(sleep_s, file class)``: the sync time uniform in
    ``[min_s, max_s]`` rounded to 0.1 s, then the class drawn by weight, both
    from one ``random.Random(seed)``. The draw walks the classes in
    :data:`FILE_CLASSES` order over ``random()``, so the same arguments give
    the same list on every Python version.
    """
    if cycles < 0 or min_s < 0 or max_s < min_s:
        raise ValueError(f"bad schedule: cycles={cycles} min={min_s} max={max_s}")
    w = dict(DEFAULT_WEIGHTS) if weights is None else weights
    names = [n for n in FILE_CLASSES if w.get(n, 0) > 0]
    total = sum(w[n] for n in names)
    if total <= 0:
        raise ValueError("every weight is 0")
    rng = random.Random(seed)
    out = []
    for _ in range(cycles):
        sleep_s = round(rng.uniform(min_s, max_s), 1)
        r = rng.random() * total
        pick = names[-1]
        for n in names:
            r -= w[n]
            if r < 0:
                pick = n
                break
        out.append((sleep_s, pick))
    return out


# ---- database census --------------------------------------------------------

#: (class, regex over the path relative to the database directory). First
#: match wins. Haskell's layout (11.2.4) and vibe-node's, side by side.
_CENSUS = [
    ("clean-marker", re.compile(r"^clean$")),
    ("lock", re.compile(r"^lock$")),
    ("db-marker", re.compile(r"^protocolMagicId$")),
    ("immutable-chunk", re.compile(r"^immutable/(\d+\.chunk|chunks/.*)$")),
    ("immutable-primary", re.compile(r"^immutable/(\d+\.primary|primary/.*)$")),
    ("immutable-secondary", re.compile(r"^immutable/(\d+\.secondary|secondary/.*)$")),
    ("volatile-block", re.compile(r"^volatile/blocks-\d+\.dat$")),
    ("ledger-snapshot", re.compile(r"^ledger/")),
]


def classify(rel: str) -> str:
    """The census class of a path relative to the database directory."""
    for name, rx in _CENSUS:
        if rx.search(rel):
            return name
    return "other"


def census(db: Path) -> dict:
    """What a database directory holds after a cut: per class, the number of
    files, their bytes and how many are empty (a file created but whose data
    never reached the disk); whether the clean-shutdown marker is there.

    Verdict: ``fail`` if there is no database directory, or if the
    clean-shutdown marker survived the cut (Recovery.hs: the marker is removed
    once the ChainDB is open, so a running node has none; one left after a cut
    would let the next start skip full validation). Everything else is
    reported, not judged: the restart judges it.
    """
    out: dict = {"mode": "power-loss", "kind": "census"}
    problems = []
    classes: dict = {}
    if not db.is_dir():
        problems.append("no database directory")
    else:
        for p in sorted(db.rglob("*")):
            if p.is_dir() or p.is_symlink():
                continue
            rel = p.relative_to(db).as_posix()
            c = classes.setdefault(classify(rel), {"files": 0, "bytes": 0, "empty": 0})
            size = p.stat().st_size
            c["files"] += 1
            c["bytes"] += size
            c["empty"] += size == 0
    out["classes"] = classes
    out["clean_marker"] = "clean-marker" in classes
    if out["clean_marker"]:
        problems.append("the clean-shutdown marker survived the cut")
    out["problems"] = problems
    out["verdict"] = "fail" if problems else "pass"
    return out


# ---- LazyFS's log -----------------------------------------------------------

_LAZYFS_ARMED = "received: VALID crash fault"
_LAZYFS_INVALID = "received: INVALID crash fault"
_LAZYFS_FIRED = re.compile(r"Triggered fault condition \(op=(\w+),timing=(\w+)\)")
_LAZYFS_KILLED = "Killing LazyFS pid"
_LAZYFS_UNSYNCED = re.compile(r"total number of bytes un-fsynced: (\d+) bytes")
_LAZYFS_ALL_SYNCED = "report: all data blocks are synced"
_LAZYFS_FILE = re.compile(r"=> file: '([^']*)'")
_LAZYFS_CHECKPOINT = "checkpoint is done"
_LAZYFS_MOUNTED = re.compile(r"lazyfs-run: LazyFS on \S+ over \S+ .*writeback (\d+)s")


def _db_relative(path: str) -> str:
    """A LazyFS backing path reduced to the part under the database
    directory (``/data/db/volatile/blocks-3.dat`` -> ``volatile/blocks-3.dat``).
    """
    i = path.find("/db/")
    return path[i + 4 :] if i >= 0 else path.rsplit("/", 1)[-1]


def lazyfs_summary(lines: Iterable[str]) -> dict:
    """What LazyFS logged during one run of the node (its lines in the
    container's log, ``logfile=""`` in lazyfs.toml): faults armed and refused,
    the fault that fired, the last un-fsynced data report (bytes, and the
    files by census class), writeback checkpoints.

    LazyFS writes the report just before it kills itself on a fault
    (``trigger_crash_fault``, lazyfs.cpp), and the harness asks for one before
    a timed cut, so the last report is what the cut dropped (a timed cut can
    drop a few writes more, made between the report and the kill).
    """
    out: dict = {
        "mounted": False,
        "writeback_s": None,
        "armed": 0,
        "invalid": 0,
        "fired": None,
        "killed": False,
        "unsynced_bytes": None,
        "unsynced_files": {},
        "checkpoints": 0,
    }
    files: dict = {}
    for line in lines:
        m = _LAZYFS_MOUNTED.search(line)
        if m:
            out["mounted"] = True
            out["writeback_s"] = int(m.group(1))
        if _LAZYFS_ARMED in line:
            out["armed"] += 1
        if _LAZYFS_INVALID in line:
            out["invalid"] += 1
        m = _LAZYFS_FIRED.search(line)
        if m:
            out["fired"] = {"op": m.group(1), "timing": m.group(2)}
        if _LAZYFS_KILLED in line:
            out["killed"] = True
        if _LAZYFS_CHECKPOINT in line:
            out["checkpoints"] += 1
        m = _LAZYFS_FILE.search(line)
        if m:
            rel = _db_relative(m.group(1))
            files.setdefault(classify(rel), set()).add(rel)
        m = _LAZYFS_UNSYNCED.search(line)
        if m:
            out["unsynced_bytes"] = int(m.group(1))
            out["unsynced_files"] = {k: sorted(v) for k, v in sorted(files.items())}
            files = {}
        elif _LAZYFS_ALL_SYNCED in line:
            out["unsynced_bytes"] = 0
            out["unsynced_files"] = {}
            files = {}
    return out


# ---- cycles and report -------------------------------------------------------


def _loadavg() -> list | None:
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return None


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


#: Haskell's ChainDB trace lines (cardano-node 11.2.4's JSON, ``"ns"``) the
#: power-loss lane keeps for the Haskell control: its adoptions, which carry
#: each new tip as ``hash@slot`` and its block number
#: (``newSuffixSelectView.blockNo``), and ``OpenedDB``, traced once
#: ``initialChainSelection`` has chosen the chain the node reopened with
#: (ChainDB/Impl.hs:192, 311).
HASKELL_TIP_NS = (
    "ChainDB.AddBlockEvent.AddedToCurrentChain",
    "ChainDB.AddBlockEvent.SwitchedToAFork",
)
HASKELL_OPENED_NS = "ChainDB.OpenEvent.OpenedDB"


def _haskell_lines(lines: Iterable[str], names: tuple[str, ...]) -> Iterable[dict]:
    for raw in lines:
        i = raw.find("{")
        if i < 0:
            continue
        try:
            d = json.loads(raw[i:])
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("ns") in names and isinstance(d.get("data"), dict):
            yield d["data"]


def haskell_block_numbers(lines: Iterable[str]) -> dict:
    """``{hash: block number}`` of every tip the Haskell node's adoption lines
    name (``newtip`` ``hash@slot``, ``newSuffixSelectView.blockNo``).
    """
    out: dict = {}
    for d in _haskell_lines(lines, HASKELL_TIP_NS):
        tip, view = d.get("newtip"), d.get("newSuffixSelectView") or {}
        if isinstance(tip, str) and "@" in tip and isinstance(view.get("blockNo"), int):
            out[tip.split("@", 1)[0]] = view["blockNo"]
    return out


def haskell_log_tip(lines: Iterable[str]) -> dict | None:
    """The tip a Haskell node's adoption lines end on: the last line's
    ``newtip`` and ``newSuffixSelectView.blockNo`` (each line names the whole
    new tip, so no replay is needed). ``None`` without such a line.
    """
    tip = None
    for d in _haskell_lines(lines, HASKELL_TIP_NS):
        t, view = d.get("newtip"), d.get("newSuffixSelectView") or {}
        if isinstance(t, str) and "@" in t and isinstance(view.get("blockNo"), int):
            h, slot = t.split("@", 1)
            tip = {"slot": int(slot) if slot.isdigit() else None, "hash": h,
                   "block_no": view["blockNo"]}  # fmt: skip
    return tip


def haskell_reopened_tip(
    opened: Iterable[str], adoptions: Iterable[str], chain: Iterable[str] = ()
) -> dict | None:
    """The tip a Haskell node reopened with after a cut: the first
    ``OpenedDB``'s ``tip`` (slot and hash), its block number looked up in the
    node's own adoption lines, then in ``chain`` (the other Haskell nodes'
    adoption lines: a node catching up adds blocks in batches and names only
    each batch's last block as ``newtip``, while a producer in step adds them
    one at a time). ``None`` when no line names that block, or without an
    ``OpenedDB`` line; a genesis tip is block number -1.
    """
    for d in _haskell_lines(opened, (HASKELL_OPENED_NS,)):
        tip = d.get("tip") or {}
        if tip.get("kind") != "BlockPoint":
            return {"slot": None, "hash": None, "block_no": -1}
        h = tip.get("headerHash")
        no = haskell_block_numbers(adoptions).get(h)
        if no is None:
            no = haskell_block_numbers(chain).get(h)
        return {"slot": tip.get("slot"), "hash": h, "block_no": no}
    return None


def build_report(cycles: list, final: dict, params: dict) -> dict:
    """``report.json`` for a power-loss run. ``ok`` needs, in every cycle: the
    node running when its cut was due and not dying before the cut (``died``),
    the census (and, for vibe, the node-code open) passing, the restart
    tracing ``LastShutdownUnclean`` (the missing marker seen, full validation
    chosen), and a resync within the bound; and at the end, the node running
    and on the same tip as both Haskell nodes. Lost blocks are counted, not
    failed.

    Two loss measures (VNODE-806). ``restored_behind_cut_blocks`` is
    comparable across nodes: per cycle, how many blocks the chain the node
    reopened with is behind its tip at the cut (``restored_behind_cut_by``;
    vibe's reopened tip from the killcheck's open of the cut volume,
    Haskell's from its own ``OpenedDB`` trace). The tip at the cut is the one
    the node's adoption trace ends on when it is killed (``tip_at_kill``), so
    blocks adopted while an armed fault waits to fire count; the probe taken
    before arming (``tip_before_cut``) stands in only when the ended run traced
    no adoption (``behind_from`` says which). ``lost_adopted_blocks`` is
    vibe's only (the killcheck looks every traced adoption up in the cut
    volume; ``None`` for a node it does not open), summed per cycle, so a
    block lost once and never fetched again counts again in every later
    cycle; ``lost_adopted_unique`` counts each lost hash once.
    """
    failures = []
    counts = {
        "cycles_planned": int(params.get("cycles", len(cycles))),
        "cycles_run": len(cycles),
        "check_passed": 0,
        "check_failed": 0,
        "check_errors": 0,
        "resync_timeouts": 0,
        "died_on_its_own": 0,
        "unclean_not_traced": 0,
        "cuts_dropping_data": 0,
        "lost_adopted_blocks": 0,
        "restored_behind_cut_blocks": 0,
        "restored_behind_cut_unknown": 0,
    }
    lost_measured = False
    lost_hashes: set = set()
    behind: list = []
    by_kind = {k: 0 for k in CUT_KINDS}
    by_class: dict = {}
    resync, dropped = [], []
    for c in cycles:
        kind = c.get("cut")
        by_kind[kind] = by_kind.get(kind, 0) + 1
        cls = by_class.setdefault(c.get("cut_class"), {k: 0 for k in CUT_KINDS})
        cls[kind] = cls.get(kind, 0) + 1
        if kind == "died" or c.get("running_at_cut") is not True:
            counts["died_on_its_own"] += 1
            failures.append(
                {
                    "cycle": c["cycle"],
                    "reason": "the node was not running when its cut was due, or died before the cut",
                    "details": {"cut": kind, "exit_code": c.get("exit_code")},
                }
            )
        verdict = (c.get("check") or {}).get("verdict")
        if verdict == "pass":
            counts["check_passed"] += 1
        elif verdict == "fail":
            counts["check_failed"] += 1
            failures.append(
                {
                    "cycle": c["cycle"],
                    "reason": "check failed",
                    "details": c["check"].get("details"),
                }
            )
        else:
            counts["check_errors"] += 1
            failures.append(
                {"cycle": c["cycle"], "reason": "checker error", "details": c.get("check")}
            )
        if c.get("unclean_traced") is not True:
            counts["unclean_not_traced"] += 1
            failures.append(
                {
                    "cycle": c["cycle"],
                    "reason": "the restart did not trace LastShutdownUnclean",
                    "details": None,
                }
            )
        if c.get("restart_to_resync_s") is None:
            counts["resync_timeouts"] += 1
            failures.append(
                {
                    "cycle": c["cycle"],
                    "reason": "no resync within RESTART_TIMEOUT_S",
                    "details": {"tip_before_cut": c.get("tip_before_cut")},
                }
            )
        else:
            resync.append(c["restart_to_resync_s"])
        n = (c.get("lazyfs") or {}).get("unsynced_bytes")
        if isinstance(n, int):
            dropped.append(n)
            counts["cuts_dropping_data"] += n > 0
        details = (c.get("check") or {}).get("details") or {}
        lost = details.get("lost_adopted")
        if isinstance(lost, int):
            lost_measured = True
            counts["lost_adopted_blocks"] += lost
            lost_hashes.update(details.get("lost_hashes") or ())
        b = c.get("restored_behind_cut_by")
        if isinstance(b, int):
            behind.append(b)
            counts["restored_behind_cut_blocks"] += b
        else:
            counts["restored_behind_cut_unknown"] += 1
    if not lost_measured:
        counts["lost_adopted_blocks"] = None
    counts["lost_adopted_unique"] = len(lost_hashes) if lost_measured else None
    if final.get("running_at_end") is not True:
        failures.append(
            {"cycle": None, "reason": "the node was not running at the final comparison"}
        )
    if not final.get("converged"):
        failures.append({"cycle": None, "reason": "the node did not converge on the Haskell tip"})
    if "aborted_exit" in params:
        reason = f"the harness aborted (exit {params['aborted_exit']})"
        if params.get("abort_reason"):
            reason += f": {params['abort_reason']}"
        failures.append({"cycle": None, "reason": reason})
    ok = (
        len(cycles) == counts["cycles_planned"]
        and counts["check_failed"] == 0
        and counts["check_errors"] == 0
        and counts["resync_timeouts"] == 0
        and counts["died_on_its_own"] == 0
        and counts["unclean_not_traced"] == 0
        and final.get("running_at_end") is True
        and bool(final.get("converged"))
        and "aborted_exit" not in params
    )
    return {
        "invariant": INVARIANT,
        "mode": "power-loss",
        "ok": ok,
        "seed": params.get("seed"),
        "parameters": params,
        "counts": counts,
        "cuts": {"by_kind": by_kind, "by_class": by_class},
        "failures": failures,
        "restart_to_resync_s": _stats(resync),
        "restored_behind_cut_by": _stats(behind),
        "unsynced_bytes_dropped": _stats(dropped),
        "final_tips": final,
        "loadavg_at_report": _loadavg(),
    }


# ---- CLI ----------------------------------------------------------------------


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


def _read_lines(path: str | None) -> list:
    if not path:
        return []
    p = Path(path)
    return p.read_text(errors="replace").splitlines() if p.exists() else []


def _cmd_schedule(a: argparse.Namespace) -> int:
    for sleep_s, cls in power_loss_schedule(
        a.seed, a.cycles, a.min, a.max, parse_weights(a.weights)
    ):
        print(f"{sleep_s} {cls}")
    return 0


def _cmd_fault(a: argparse.Namespace) -> int:
    c = FILE_CLASSES.get(a.cls)
    if c is None or not c.op:
        print(f"chaos: no fault for class {a.cls!r}", file=sys.stderr)
        return 2
    print(f"{c.op} {c.pattern}")
    return 0


def _cmd_haskell_log_tip(a: argparse.Namespace) -> int:
    print(json.dumps(haskell_log_tip(_read_lines(a.lines))))
    return 0


def _cmd_node_tip(a: argparse.Namespace) -> int:
    from vibe.tools.devnet.killcycle import _probe_tips

    tip = _probe_tips(Path(a.probe)).get(a.node)
    print(json.dumps(tip.to_json() if tip is not None else None))
    return 0


def _cmd_census(a: argparse.Namespace) -> int:
    result = census(Path(a.db))
    print(json.dumps(result, sort_keys=True))
    return 0 if result["verdict"] == "pass" else 1


def _cmd_cycle(a: argparse.Namespace) -> int:
    check = _read_json(a.check)
    if not isinstance(check, dict) or "verdict" not in check:
        check = {"verdict": "error", "rc": a.check_rc, "output": check}
    resync = _read_json(a.resync) or {}
    tip_before = json.loads(a.tip_before) if a.tip_before else None
    tip_at_kill = json.loads(a.tip_at_kill) if a.tip_at_kill else None
    details = {k: v for k, v in check.items() if k != "verdict"}
    # The chain the node reopened with: vibe's from the killcheck's open of
    # the cut volume, Haskell's from its own OpenedDB trace (VNODE-806).
    reopened = haskell_reopened_tip(
        _read_lines(a.opened), _read_lines(a.adoptions), _read_lines(a.chain_lines)
    )
    restored = reopened if reopened is not None else details.get("restored_tip")
    at_kill = isinstance(tip_at_kill, dict) and isinstance(tip_at_kill.get("block_no"), int)
    before = tip_at_kill if at_kill else tip_before
    before_no = (before or {}).get("block_no") if isinstance(before, dict) else None
    after_no = (restored or {}).get("block_no") if isinstance(restored, dict) else None
    line = {
        "cycle": a.cycle,
        "sleep_s": a.sleep,
        "cut_class": a.cut_class,
        "cut": a.cut,
        "kill_at": a.kill_at,
        "exit_code": a.exit_code,
        "running_at_cut": None if a.running_at_cut is None else bool(a.running_at_cut),
        "tip_before_cut": tip_before,
        "tip_at_kill": tip_at_kill,
        "behind_from": "kill" if at_kill else "probe",
        "resync_bar": json.loads(a.resync_bar) if a.resync_bar else None,
        "lazyfs": lazyfs_summary(_read_lines(a.lazyfs_log)),
        "check": {
            "verdict": check.get("verdict"),
            "rc": a.check_rc,
            "details": details,
        },
        "reopened_tip": reopened,
        "restored_behind_cut_by": before_no - after_no
        if isinstance(before_no, int) and isinstance(after_no, int)
        else None,
        "unclean_traced": bool(a.unclean_traced),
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
    ap = argparse.ArgumentParser(prog="chaos", description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("schedule", help="print 'SLEEP CLASS' per cycle, seeded")
    s.add_argument("--seed", type=int, required=True)
    s.add_argument("--cycles", type=int, required=True)
    s.add_argument("--min", type=float, required=True)
    s.add_argument("--max", type=float, required=True)
    s.add_argument(
        "--weights",
        help="NAME=WEIGHT,... (default: "
        + ",".join(f"{k}={v}" for k, v in DEFAULT_WEIGHTS.items())
        + ")",
    )
    s.set_defaults(fn=_cmd_schedule)

    s = sub.add_parser("fault", help="print 'OP REGEX' of a class's LazyFS crash fault")
    s.add_argument("--class", dest="cls", required=True)
    s.set_defaults(fn=_cmd_fault)

    s = sub.add_parser(
        "haskell-log-tip",
        help="print the tip a Haskell node's adoption lines end on (JSON or null)",
    )
    s.add_argument("--lines", required=True)
    s.set_defaults(fn=_cmd_haskell_log_tip)
    s = sub.add_parser("node-tip", help="print one node's tip from probe_tip.py output")
    s.add_argument("--probe", required=True)
    s.add_argument("--node", required=True)
    s.set_defaults(fn=_cmd_node_tip)

    s = sub.add_parser("census", help="the database census (JSON); exit 1 on fail")
    s.add_argument("--db", required=True)
    s.set_defaults(fn=_cmd_census)

    s = sub.add_parser("cycle", help="print one cycles.jsonl line")
    s.add_argument("--cycle", type=int, required=True)
    s.add_argument("--sleep", type=float, required=True)
    s.add_argument("--cut-class", required=True)
    s.add_argument("--cut", choices=CUT_KINDS, required=True)
    s.add_argument("--kill-at", required=True)
    s.add_argument("--exit-code", type=int, default=None)
    s.add_argument("--running-at-cut", type=int)
    s.add_argument("--tip-before", help="the node's tip before the cut (JSON or null)")
    s.add_argument("--resync-bar", help="the tip the restart had to pass (JSON or null)")
    s.add_argument("--lazyfs-log", help="LazyFS's lines from the run the cut ended")
    s.add_argument("--check", help="the checker's JSON output file")
    s.add_argument("--check-rc", type=int, default=None)
    s.add_argument("--unclean-traced", type=int, default=0)
    s.add_argument("--resync-s", type=float, default=None, help="negative: timed out")
    s.add_argument("--resync", help="the last resynced output (JSON file)")
    s.add_argument(
        "--opened", help="a Haskell node's first OpenedDB line after the restart (file)"
    )
    s.add_argument("--adoptions", help="the node's adoption lines so far (file)")
    s.add_argument(
        "--tip-at-kill",
        help="the tip the node's adoption trace ended on at the kill (JSON or null)",
    )
    s.add_argument(
        "--chain-lines", help="the other Haskell nodes' adoption lines, to number a reopened tip"
    )
    s.set_defaults(fn=_cmd_cycle)

    s = sub.add_parser("report", help="write report.json; exit 1 unless the run passed")
    s.add_argument("--cycles", required=True)
    s.add_argument("--final", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--param", action="append", help="KEY=VALUE, recorded in the report")
    s.set_defaults(fn=_cmd_report)

    a = ap.parse_args(argv)
    try:
        return int(a.fn(a))
    except ValueError as exc:
        print(f"chaos: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
