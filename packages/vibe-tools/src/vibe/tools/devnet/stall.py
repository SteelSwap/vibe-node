"""Haskell-only devnet stall and halt measurement (M7.0.6d, VNODE-809).

The devnet's two Haskell block producers stop forging for good when no block
is forged for ``L = ceiling(3k/f)`` slots after the shared tip ``t``. This module
measures how often that happens, and the statistics that predict it, from the
producers' own traces. It runs on the devnet host's python3 (3.10 or later,
standard library only), under ``infra/devnet/scripts/stall_soak.sh``.

The mechanism, at the 11.2.4 pins
---------------------------------

* Forecast range. The Praos ``ledgerViewForecastAt`` (ouroboros-consensus
  ``Shelley/Ledger/SupportsProtocol.hs:100-127``) forecasts the ledger view up
  to the exclusive bound ``maxFor = t + 1 + L`` with ``L`` the ledger's
  stability window (``SL.stabilityWindow``, ``computeStabilityWindow =
  ceiling(3k/f)``, cardano-ledger ``StabilityWindow.hs:14-21``, from the
  Shelley ``sgSecurityParam`` through ``mkShelleyGlobals``). So a node can
  forge in slots ``t+1 .. t+L`` only.
* ``TraceNoLedgerView``. From slot ``t+L+1`` on, ``getLedgerView`` traces
  ``Forge.Loop.NoLedgerView`` (Error) and exits before the leadership check
  (``NodeKernel/Forge.hs:327-356``). ``Forge.Loop.StartLeadershipCheck`` is
  traced first for every slot the loop runs (Forge.hs:79).
* Horizon. The HFC knows slots only up to ``B``, the first epoch boundary at
  or after ``t+L+1`` (``History/Summary.hs:164-171, 425-455``, safe zone
  ``L``). After ``B`` the time thread traces ``BlockchainTime.CurrentSlotUnknown``
  (Warning) and backs off 60 s (``WallClock/HardFork.hs:160-176``), and
  ``knownSlotWatcher`` never runs the forge loop on an unknown slot
  (``BlockchainTime/API.hs:57-75``). So each producer logs at most
  ``B - (t+L+1)`` NoLedgerView lines (fewer when slots are skipped), then
  CurrentSlotUnknown.
* Halt. With every producer at the same tip ``t`` and no block adopted after
  ``t+L``, nobody can ever forge again: a **halt**. A stall that ends with an
  adoption (a node cut off from the others adopts their longer chain) is a
  **recovered stall**. They are told apart by the producers' tips, not by
  CurrentSlotUnknown, which a partition side that outlasts ``B`` also logs.

Model
-----

Per slot a producer with relative stake ``s`` leads with ``phi(s) = 1 -
(1-f)^s`` (Praos ``checkLeaderNatValue``); the slot has a leader on some
online producer with ``p = 1 - (1-f)^S`` for the online stake ``S``, and
``q = 1 - p``. A halt follows a block with probability ``q^L``, so the halt
rate is ``p q^L`` per slot. The leader-gap tail ``P(gap >= g) = q^g`` is the
measurable stand-in for ``q^L``: halts are too rare to count directly.

Commands
--------

``soak``     run devnets (one compose sub-project ``<project>-s<n>`` each)
             for a set time, record every producer trace, restart after a
             halt, and write ``segments.jsonl``, ``events-s<n>.jsonl.gz``,
             ``samples.jsonl`` and ``summary.json``. ``--pause D,...`` runs
             the deterministic check instead: in each segment both producers
             are ``docker pause``d right after a shared block at ``t`` and
             unpaused at slot ``t+D``.
``analyze``  the same analysis over compose logs (``svc-1 | ts {json}``),
             ``docker logs -t`` output or compact ``events-*.jsonl.gz`` files.
"""

from __future__ import annotations

import argparse
import gzip
import json
import math
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

PRODUCERS = ("haskell-node-1", "haskell-node-2")

#: Trace namespaces read (cardano-node 11.2.4 machine format), with their code.
NS_CODES = {
    "Forge.Loop.StartLeadershipCheck": "check",
    "Forge.Loop.NodeNotLeader": "notleader",
    "Forge.Loop.NodeIsLeader": "leader",
    "Forge.Loop.NoLedgerView": "noview",
    "Forge.Loop.ForgedBlock": "forged",
    "Forge.Loop.AdoptedBlock": "adopted",
    "Forge.Loop.DidntAdoptBlock": "didnt_adopt",
    "Forge.Loop.ForgedInvalidBlock": "forged_invalid",
    "Forge.Loop.NodeCannotForge": "cannot_forge",
    "Forge.Loop.SlotIsImmutable": "slot_immutable",
    "Forge.Loop.BlockFromFuture": "block_from_future",
    "Forge.Loop.NoLedgerState": "no_ledger_state",
    "Forge.Loop.ForgeStateUpdateError": "forge_state_error",
    "Forge.Loop.AdoptionThreadDied": "adoption_died",
    "ChainDB.AddBlockEvent.AddedToCurrentChain": "chain",
    "ChainDB.AddBlockEvent.SwitchedToAFork": "fork",
    "BlockchainTime.CurrentSlotUnknown": "csu",
    "BlockchainTime.SystemClockMovedBack": "clock_back",
}
#: Codes after which the node evaluated leadership (so it had a ledger view).
EVALUATED = ("notleader", "leader")
#: Leader-gap and chain-gap thresholds reported (slots).
GAP_THRESHOLDS = (50, 100, 150, 200, 250, 300)
#: Unchecked-run histogram bins (slots checked by no producer).
RUN_BINS = (1, 2, 10, 50, 100, 300)
#: A halt is called only once the wall clock is this many slots past t+L+1,
#: so a block forged at t+L and still in flight is not missed.
HALT_GUARD_SLOTS = 100

_COMPOSE_NAME = re.compile(r"^(?P<svc>.+)-\d+$")


# ---------------------------------------------------------------- parsing ----


def epoch_seconds(ts: str) -> float:
    """``2026-12-30T06:00:00.005460175Z`` (or a space and `` UTC``) as Unix seconds."""
    ts = ts.strip().replace(" UTC", "Z").replace(" ", "T")
    if ts.endswith("Z"):
        ts = ts[:-1]
    frac = 0.0
    if "." in ts:
        ts, digits = ts.split(".", 1)
        frac = float("0." + digits) if digits else 0.0
    base = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    return base.timestamp() + frac


def _service(prefix: str) -> str | None:
    if "|" not in prefix:
        return None
    name = prefix.split("|", 1)[0].strip()
    m = _COMPOSE_NAME.match(name)
    return m.group("svc") if m else name


def parse_line(line: str) -> tuple[str | None, dict] | None:
    """One log line as ``(service or None, event)``; None if it is not a read trace.

    Accepts the compose form (``haskell-node-1-1  | <ts> {json}``), the
    ``docker logs -t`` form (``<ts> {json}``) and bare JSON.
    """
    i = line.find("{")
    if i < 0:
        return None
    try:
        obj = json.loads(line[i:])
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    code = NS_CODES.get(obj.get("ns", ""))
    if code is None:
        return None
    data = obj.get("data") or {}
    try:
        ev: dict = {"t": round(epoch_seconds(obj["at"]), 6), "k": code}
    except (KeyError, ValueError):
        return None
    if "slot" in data:
        ev["s"] = int(data["slot"])
    if code == "forged":
        ev["h"] = data.get("block")
        ev["b"] = data.get("blockNo")
        ev["p"] = data.get("blockPrev")
    elif code == "adopted":
        ev["h"] = data.get("blockHash")
    elif code in ("chain", "fork"):
        tip = str(data.get("newtip", ""))
        if "@" in tip:
            h, s = tip.rsplit("@", 1)
            ev["h"] = h
            ev["s"] = int(s)
        view = data.get("newSuffixSelectView") or {}
        if "blockNo" in view:
            ev["b"] = view["blockNo"]
    return _service(line[:i]), ev


def read_events(path: Path, default_node: str | None = None) -> Iterator[tuple[str, dict]]:
    """``(node, event)`` from a log or a compact ``.jsonl.gz`` file, in file order."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", errors="replace") as fh:
        for line in fh:
            if path.suffix == ".gz":
                ev = json.loads(line)
                yield ev.pop("n"), ev
                continue
            parsed = parse_line(line)
            if parsed is None:
                continue
            svc, ev = parsed
            node = svc or default_node
            if node is not None:
                yield node, ev


# ------------------------------------------------------------------ model ----


@dataclass(frozen=True)
class Params:
    """The profile: genesis values and the online producers' relative stake."""

    slot_length: float
    f: float
    k: int
    epoch_length: int
    stakes: tuple[float, ...] = (1 / 3, 1 / 3)

    @property
    def window(self) -> int:
        """L = ceiling(3k/f), the stability window (StabilityWindow.hs:14-21)."""
        return math.ceil(Fraction(3 * self.k) / Fraction(str(self.f)))

    def phi(self, stake: float) -> float:
        return 1.0 - (1.0 - self.f) ** stake

    @property
    def p(self) -> float:
        return 1.0 - (1.0 - self.f) ** sum(self.stakes)

    @property
    def slots_per_hour(self) -> float:
        return 3600.0 / self.slot_length

    def horizon(self, tip_slot: int) -> int:
        """B: the first epoch boundary at or after t+L+1 (Summary.hs:164-171)."""
        e = self.epoch_length
        return e * -(-(tip_slot + self.window + 1) // e)

    def halt_rate(self, p: float | None = None) -> float:
        """Halts per hour, p q^L per slot."""
        p = self.p if p is None else p
        return self.slots_per_hour * p * (1.0 - p) ** self.window

    def gaps_per_hour(self, g: int, p: float | None = None) -> float:
        """Leader gaps of at least g slots per hour, p q^g per slot."""
        p = self.p if p is None else p
        return self.slots_per_hour * p * (1.0 - p) ** g

    def to_json(self) -> dict:
        return {
            "slot_length": self.slot_length,
            "f": self.f,
            "k": self.k,
            "epoch_length": self.epoch_length,
            "stakes": list(self.stakes),
            "L": self.window,
        }

    @classmethod
    def from_meta(cls, meta: dict, stakes: tuple[float, ...] = (1 / 3, 1 / 3)) -> Params:
        """From init_env's devnet.json."""
        return cls(
            slot_length=float(meta["slot_length"]),
            f=float(meta["active_slots_coeff"]),
            k=int(meta["security_param"]),
            epoch_length=int(meta["epoch_length"]),
            stakes=stakes,
        )


def prediction(params: Params) -> dict:
    """The model's numbers for a profile (per hour unless named otherwise)."""
    p = params.p
    return {
        "p": p,
        "phi": [params.phi(s) for s in params.stakes],
        "q_pow_L": (1.0 - p) ** params.window,
        "leader_slots_per_hour": params.slots_per_hour * p,
        "halts_per_hour": params.halt_rate(),
        "mean_hours_to_halt": 1.0 / params.halt_rate() if params.halt_rate() > 0 else None,
        "leader_gaps_per_hour": {str(g): params.gaps_per_hour(g) for g in GAP_THRESHOLDS},
        "single_side_stalls_per_hour": [
            params.slots_per_hour * params.phi(s) * (1 - params.phi(s)) ** params.window
            for s in params.stakes
        ],
    }


# ------------------------------------------------------------- statistics ----


def _poisson_cdf(n: int, lam: float) -> float:
    if lam <= 0:
        return 1.0
    term = math.exp(-lam)
    total = term
    for i in range(1, n + 1):
        term *= lam / i
        total += term
    return min(total, 1.0)


def poisson_ci(n: int, alpha: float = 0.05) -> tuple[float, float]:
    """Exact (Garwood) two-sided interval for a Poisson count n."""
    if n > 500:
        z = 1.959963984540054
        return max(0.0, n - z * math.sqrt(n)), n + z * math.sqrt(n)

    def solve(pred, lo: float, hi: float) -> float:
        for _ in range(200):
            mid = (lo + hi) / 2
            if pred(mid):
                hi = mid
            else:
                lo = mid
        return (lo + hi) / 2

    upper_bound = n + 20 * math.sqrt(n + 1) + 20
    lower = 0.0 if n == 0 else solve(lambda x: 1 - _poisson_cdf(n - 1, x) >= alpha / 2, 0.0, n)
    upper = solve(lambda x: _poisson_cdf(n, x) <= alpha / 2, n, upper_bound)
    return lower, upper


def wilson_ci(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Wilson interval for a binomial proportion k/n."""
    if n == 0:
        return 0.0, 1.0
    ph = k / n
    den = 1 + z * z / n
    mid = (ph + z * z / (2 * n)) / den
    half = z * math.sqrt(ph * (1 - ph) / n + z * z / (4 * n * n)) / den
    return max(0.0, mid - half), min(1.0, mid + half)


def rate_with_ci(n: int, hours: float) -> dict:
    lo, hi = poisson_ci(n)
    if hours <= 0:
        return {"count": n, "hours": hours, "per_hour": None, "ci95": None}
    return {"count": n, "hours": hours, "per_hour": n / hours, "ci95": [lo / hours, hi / hours]}


# --------------------------------------------------------------- analysis ----


@dataclass
class NodeLog:
    """One producer's traces, accumulated in log order."""

    checks: set[int] = field(default_factory=set)
    evaluated: set[int] = field(default_factory=set)
    leaders: set[int] = field(default_factory=set)
    forged: list[dict] = field(default_factory=list)
    adopted: list[dict] = field(default_factory=list)
    chain: list[dict] = field(default_factory=list)
    csu: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=dict)
    bursts: list[dict] = field(default_factory=list)
    first_t: float | None = None
    last_t: float | None = None
    check_s0: int | None = None
    check_t0: float = 0.0
    _burst: dict | None = None

    def ingest(self, ev: dict) -> None:
        k, t, s = ev["k"], ev["t"], ev.get("s")
        self.first_t = t if self.first_t is None else min(self.first_t, t)
        self.last_t = t if self.last_t is None else max(self.last_t, t)
        if k == "check":
            if s not in self.checks and (self.check_s0 is None or s < self.check_s0):
                self.check_s0, self.check_t0 = s, t
            self.checks.add(s)
        elif k in EVALUATED:
            self.evaluated.add(s)
            if k == "leader":
                self.leaders.add(s)
            self._end_burst("leadership", t, s)
        elif k == "noview":
            if self._burst is None:
                tip = self.chain[-1] if self.chain else None
                self._burst = {
                    "first_slot": s,
                    "first_t": t,
                    "count": 0,
                    "tip_slot": tip["s"] if tip else None,
                    "tip_hash": tip["h"] if tip else None,
                    "csu": 0,
                }
            self._burst["last_slot"] = s
            self._burst["last_t"] = t
            self._burst["count"] += 1
        elif k in ("chain", "fork"):
            self.chain.append(ev)
            self._end_burst(k, t, s)
        elif k == "csu":
            self.csu.append(t)
            if self._burst is not None:
                self._burst["csu"] += 1
        elif k == "forged":
            self.forged.append(ev)
        elif k == "adopted":
            self.adopted.append(ev)
        else:
            self.errors[k] = self.errors.get(k, 0) + 1

    def _end_burst(self, how: str, t: float, s: int | None) -> None:
        if self._burst is not None:
            self._burst["ended_by"] = how
            self._burst["end_t"] = t
            self._burst["end_slot"] = s
            self.bursts.append(self._burst)
            self._burst = None

    def finish(self) -> None:
        if self._burst is not None:
            self._burst["ended_by"] = "end_of_log"
            self.bursts.append(self._burst)
            self._burst = None

    @property
    def tip(self) -> dict | None:
        return self.chain[-1] if self.chain else None


def _runs(slots: Iterable[int]) -> list[tuple[int, int]]:
    """Maximal runs of consecutive slots as (first, last)."""
    out: list[tuple[int, int]] = []
    for s in sorted(slots):
        if out and s == out[-1][1] + 1:
            out[-1] = (out[-1][0], s)
        else:
            out.append((s, s))
    return out


def _bin_runs(lengths: Iterable[int]) -> dict[str, int]:
    hist = {f">={b}": 0 for b in RUN_BINS}
    for n in lengths:
        for b in RUN_BINS:
            if n >= b:
                hist[f">={b}"] += 1
    return hist


def _gap_counts(gaps: list[int]) -> dict[str, int]:
    return {str(g): sum(1 for x in gaps if x >= g) for g in GAP_THRESHOLDS}


def analyze_segment(
    events: Iterable[tuple[str, dict]],
    params: Params,
    *,
    producers: tuple[str, ...] = PRODUCERS,
    system_start: float | None = None,
    end_time: float | None = None,
) -> dict:
    """The record of one devnet (one genesis): coverage, leaders, gaps, stalls, halt."""
    logs = {n: NodeLog() for n in producers}
    for node, ev in events:
        if node in logs:
            logs[node].ingest(ev)
    for log in logs.values():
        log.finish()
    live = {n: log for n, log in logs.items() if log.checks}
    if not live:
        return {"error": "no StartLeadershipCheck from any producer", "producers": list(producers)}

    # The system start: given, or the earliest (t - slot * slot_length) of a check.
    inferred = system_start is None
    if system_start is None:
        system_start = min(
            log.check_t0 - log.check_s0 * params.slot_length for log in live.values()
        )
    if end_time is None:
        end_time = max(log.last_t or 0.0 for log in logs.values())
    L = params.window

    s_lo = min(min(log.checks) for log in live.values())
    s_hi = max(max(log.checks) for log in live.values())
    union_checks = set().union(*(log.checks for log in live.values()))
    union_leaders = sorted(set().union(*(log.leaders for log in live.values())))
    both_eval = set.intersection(*(log.evaluated for log in live.values()))
    wall_slots = s_hi - s_lo + 1

    unchecked = [b - a + 1 for a, b in _runs(set(range(s_lo, s_hi + 1)) - union_checks)]
    per_node = {}
    for n, log in logs.items():
        if not log.checks:
            per_node[n] = {"checks": 0}
            continue
        lo, hi = min(log.checks), max(log.checks)
        missing = [b - a + 1 for a, b in _runs(set(range(lo, hi + 1)) - log.checks)]
        per_node[n] = {
            "first_check_slot": lo,
            "last_check_slot": hi,
            "checks": len(log.checks),
            "coverage": len(log.checks) / (hi - lo + 1),
            "skipped_runs": _bin_runs(missing),
            "longest_skip": max(missing, default=0),
            "evaluated": len(log.evaluated),
            "leader_slots": len(log.leaders),
            "phi_hat": len(log.leaders) / len(log.evaluated) if log.evaluated else None,
            "phi_ci95": list(wilson_ci(len(log.leaders), len(log.evaluated))),
            "forged": len(log.forged),
            "adopted": len(log.adopted),
            "fork_switches": sum(1 for e in log.chain if e["k"] == "fork"),
            "noview": sum(b["count"] for b in log.bursts),
            "csu": len(log.csu),
            "errors": log.errors,
            "tip": _tip_json(log.tip),
        }

    both_leader = sum(1 for s in both_eval if any(s in log.leaders for log in live.values()))
    leader_gaps = [b - a for a, b in zip(union_leaders, union_leaders[1:], strict=False)]

    # Block tree from every ForgedBlock (every block on this devnet is forged
    # by a producer), the selected chain walked back from the best final tip.
    blocks: dict[str, dict] = {}
    for n, log in live.items():
        for ev in log.forged:
            blocks[ev["h"]] = {"s": ev.get("s"), "b": ev.get("b"), "p": ev.get("p"), "node": n}
    tips = {n: log.tip for n, log in live.items() if log.tip}
    best = max(tips.values(), key=lambda e: (e.get("b", -1), e["s"]), default=None)
    chain_slots: list[int] = []
    on_chain: set[str] = set()
    unknown_parent = None
    h = best["h"] if best else None
    while h and h != "GenesisHash":
        blk = blocks.get(h)
        if blk is None:
            unknown_parent = h
            break
        on_chain.add(h)
        chain_slots.append(blk["s"])
        h = blk["p"]
    chain_slots.reverse()
    chain_gaps = [b - a for a, b in zip(chain_slots, chain_slots[1:], strict=False)]
    tip_slot = best["s"] if best else None
    orphans = [
        {"slot": b["s"], "block_no": b["b"], "node": b["node"]}
        for hh, b in blocks.items()
        if hh not in on_chain and (tip_slot is None or b["s"] <= tip_slot)
    ]

    # Halt: the wall clock is past t+L+1 (plus a guard) for the best final tip t.
    wall_end = (end_time - system_start) / params.slot_length
    halt = None
    if best is not None and wall_end >= best["s"] + L + 1 + HALT_GUARD_SLOTS:
        t = best["s"]
        horizon = params.horizon(t)
        window = range(t + 1, t + L + 1)
        halt = {
            "tip_slot": t,
            "tip_block_no": best.get("b"),
            "tip_hash": best["h"],
            "epoch": t // params.epoch_length,
            "slot_in_epoch": t % params.epoch_length,
            "age_s": t * params.slot_length,
            "halt_time": system_start + (t + L + 1) * params.slot_length,
            "producer_tips_equal": len({e["h"] for e in tips.values()}) == 1
            and len(tips) == len(live),
            "horizon_B": horizon,
            "predicted_noview_max": horizon - (t + L + 1),
            "leaders_in_window": sorted(s for s in union_leaders if t < s <= t + L),
            "per_node": {},
        }
        for n, log in live.items():
            final = [b for b in log.bursts if b["ended_by"] == "end_of_log"]
            halt["per_node"][n] = {
                "checks_in_window": sum(1 for s in window if s in log.checks),
                "noview": (
                    {k: final[-1].get(k) for k in ("first_slot", "last_slot", "count", "csu")}
                    if final
                    else None
                ),
                "csu_after_tip": sum(1 for x in log.csu if log.tip is None or x >= log.tip["t"]),
            }
        halt["union_checks_in_window"] = sum(1 for s in window if s in union_checks)
    exposure_end = halt["halt_time"] if halt else end_time
    stalls = [
        {"node": n, **{k: v for k, v in b.items() if k not in ("tip_hash",)}}
        for n, log in live.items()
        for b in log.bursts
        if b["ended_by"] != "end_of_log"
    ]
    return {
        "params": params.to_json(),
        "system_start": system_start,
        "system_start_inferred": inferred,
        "end_time": end_time,
        "exposure_s": max(0.0, exposure_end - system_start),
        "slots": {"first_checked": s_lo, "last_checked": s_hi, "wall": wall_slots},
        "per_node": per_node,
        "union": {
            "checked_by_none": sum(unchecked),
            "checked_by_none_fraction": sum(unchecked) / wall_slots,
            "unchecked_runs": _bin_runs(unchecked),
            "longest_unchecked_run": max(unchecked, default=0),
            "both_evaluated": len(both_eval),
            "both_evaluated_leader": both_leader,
            "p_hat_both": both_leader / len(both_eval) if both_eval else None,
            "p_ci95_both": list(wilson_ci(both_leader, len(both_eval))),
            "leader_slots": len(union_leaders),
            "p_eff": len(union_leaders) / wall_slots,
            "leader_gaps": _gap_counts(leader_gaps),
            "max_leader_gap": max(leader_gaps, default=0),
        },
        "chain": {
            "blocks": len(chain_slots),
            "tip_slot": tip_slot,
            "tip_block_no": best.get("b") if best else None,
            "density": len(chain_slots) / wall_slots,
            "gaps": _gap_counts(chain_gaps),
            "max_gap": max(chain_gaps, default=0),
            "gap_list_ge_100": [g for g in chain_gaps if g >= 100],
            "orphans": len(orphans),
            "orphan_list": orphans[:200],
            "unknown_parent": unknown_parent is not None,
            "forged_total": len(blocks),
        },
        "stalls": stalls,
        "halt": halt,
    }


def _tip_json(ev: dict | None) -> dict | None:
    if not ev:
        return None
    return {"slot": ev.get("s"), "block_no": ev.get("b"), "hash": ev.get("h"), "t": ev["t"]}


def combine(segments: list[dict], params: Params) -> dict:
    """Totals and rates with 95 % intervals over the segments of one profile."""
    segs = [s for s in segments if "error" not in s]
    hours = sum(s["exposure_s"] for s in segs) / 3600
    halts = sum(1 for s in segs if s["halt"])
    wall = sum(s["slots"]["wall"] for s in segs)
    both_eval = sum(s["union"]["both_evaluated"] for s in segs)
    both_leader = sum(s["union"]["both_evaluated_leader"] for s in segs)
    leader_slots = sum(s["union"]["leader_slots"] for s in segs)
    p_hat = both_leader / both_eval if both_eval else None
    p_ci = wilson_ci(both_leader, both_eval)
    wall_hours = wall * params.slot_length / 3600
    gaps = {}
    for g in GAP_THRESHOLDS:
        n = sum(s["union"]["leader_gaps"][str(g)] for s in segs)
        lo, hi = poisson_ci(n)
        gaps[str(g)] = {
            "observed": n,
            "ci95": [lo, hi],
            "predicted_nominal": params.gaps_per_hour(g) * wall_hours,
            "predicted_fitted": params.gaps_per_hour(g, p_hat) * wall_hours if p_hat else None,
        }
    chain_gaps = {str(g): sum(s["chain"]["gaps"][str(g)] for s in segs) for g in GAP_THRESHOLDS}
    checked_none = sum(s["union"]["checked_by_none"] for s in segs)
    per_node_cov = {}
    for n in PRODUCERS:
        rows = [s["per_node"].get(n, {}) for s in segs]
        checks = sum(r.get("checks", 0) for r in rows)
        span = sum(
            r["last_check_slot"] - r["first_check_slot"] + 1 for r in rows if r.get("checks")
        )
        ev = sum(r.get("evaluated", 0) for r in rows)
        lead = sum(r.get("leader_slots", 0) for r in rows)
        per_node_cov[n] = {
            "coverage": checks / span if span else None,
            "phi_hat": lead / ev if ev else None,
            "phi_ci95": list(wilson_ci(lead, ev)),
        }
    # The fitted halt rate: lambda(p) is decreasing in p above 1/(L+1), so the
    # interval's ends swap.
    fitted = None
    if p_hat:
        lam = [params.halt_rate(x) for x in (p_hat, *p_ci)]
        fitted = {"per_hour": lam[0], "ci95": sorted(lam[1:])}
    p_eff = leader_slots / wall if wall else None
    return {
        "params": params.to_json(),
        "prediction": prediction(params),
        "segments": len(segs),
        "exposure_hours": hours,
        "wall_slot_hours": wall_hours,
        "halts": rate_with_ci(halts, hours),
        "halt_list": [s["halt"] for s in segs if s["halt"]],
        "recovered_stalls": sum(len(s["stalls"]) for s in segs),
        "blocks": sum(s["chain"]["blocks"] for s in segs),
        "orphans": sum(s["chain"]["orphans"] for s in segs),
        "density": sum(s["chain"]["blocks"] for s in segs) / wall if wall else None,
        "per_node": per_node_cov,
        "checked_by_none_fraction": checked_none / wall if wall else None,
        "longest_unchecked_run": max(
            (s["union"]["longest_unchecked_run"] for s in segs), default=0
        ),
        "p_hat_both": p_hat,
        "p_ci95_both": list(p_ci),
        "p_eff": p_eff,
        "halt_rate_fitted": fitted,
        "halt_rate_fitted_p_eff": params.halt_rate(p_eff) if p_eff else None,
        "leader_gaps": gaps,
        "chain_gaps": chain_gaps,
    }


# ------------------------------------------------------------------ soak -----


class Follower:
    """``docker logs -f -t`` of one container into a file, read incrementally."""

    def __init__(self, cid: str, raw: Path) -> None:
        self.raw = raw
        self._fh = open(raw, "wb")  # noqa: SIM115  (kept open for the follower)
        self.proc = subprocess.Popen(
            ["docker", "logs", "-f", "-t", cid], stdout=self._fh, stderr=subprocess.STDOUT
        )
        self._rd = open(raw, "rb")  # noqa: SIM115
        self._buf = b""

    def new_events(self) -> list[dict]:
        data = self._rd.read()
        if not data:
            return []
        lines = (self._buf + data).split(b"\n")
        self._buf = lines.pop()
        out = []
        for ln in lines:
            parsed = parse_line(ln.decode("utf-8", "replace"))
            if parsed:
                out.append(parsed[1])
        return out

    def close(self, wait: float = 30.0) -> None:
        try:
            self.proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            self.proc.wait(timeout=10)
        self._fh.close()
        self._rd.close()


def _run(cmd: list[str], env: dict | None = None, check: bool = True) -> str:
    res = subprocess.run(cmd, env=env, check=check, capture_output=True, text=True)
    return res.stdout


def _cpu_times() -> tuple[int, int] | None:
    try:
        with open("/proc/stat") as fh:
            parts = [int(x) for x in fh.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
    return sum(parts), idle


def _loadavg() -> float | None:
    try:
        with open("/proc/loadavg") as fh:
            return float(fh.read().split()[0])
    except (OSError, ValueError):
        return None


@dataclass
class LiveState:
    """What the soak loop needs from each producer while it runs."""

    tip: dict | None = None
    csu_since_tip: int = 0
    last_check: int | None = None

    def update(self, ev: dict) -> None:
        if ev["k"] in ("chain", "fork"):
            self.tip = ev
            self.csu_since_tip = 0
        elif ev["k"] == "csu":
            self.csu_since_tip += 1
        elif ev["k"] == "check":
            self.last_check = ev.get("s")


def run_segment(
    args: argparse.Namespace, n: int, deadline: float, pause_delay: int | None
) -> dict:
    """One devnet from genesis until a halt (soak), the trial's end (pause) or the deadline."""
    out = Path(args.out)
    sub = f"{args.project}-s{n}"
    env = dict(os.environ, PROFILE=args.profile, DEVNET_INIT_ARGS=args.init_args)
    c = ["docker", "compose", "-f", args.compose_file, "-p", sub]
    init_out = _run([*c, "run", "--rm", "-T", "devnet-init"], env=env)
    meta = None
    for line in reversed(init_out.splitlines()):
        line = line.strip()
        if line.startswith("{") and "system_start" in line:
            meta = json.loads(line)
            break
    if meta is None:
        raise SystemExit(f"stall: devnet-init printed no devnet.json for segment {n}")
    params = Params.from_meta(meta)
    system_start = epoch_seconds(meta["system_start"])
    _run([*c, "up", "-d", "--no-deps", *PRODUCERS], env=env)
    cids = {p: _run([*c, "ps", "-q", p], env=env).strip() for p in PRODUCERS}
    followers = {p: Follower(cid, out / f"raw-s{n}-{p}.log") for p, cid in cids.items()}
    states = {p: LiveState() for p in PRODUCERS}
    seg: dict = {
        "segment": n,
        "meta": meta,
        "start_t": time.time(),
        "system_start": system_start,
        "outcome": None,
    }
    L = params.window
    cpu_prev = _cpu_times()
    next_sample = 0.0
    trial: dict | None = None
    if pause_delay is not None:
        trial = {"delay": pause_delay, "phase": "wait", "wait_until": time.time() + 900}
        seg["trial"] = trial
    samples = open(out / "samples.jsonl", "a")  # noqa: SIM115
    try:
        while True:
            now = time.time()
            for p, fol in followers.items():
                for ev in fol.new_events():
                    states[p].update(ev)
            wall_slot = (now - system_start) / params.slot_length
            if now >= next_sample:
                cpu = _cpu_times()
                busy = None
                if cpu and cpu_prev and cpu[0] > cpu_prev[0]:
                    busy = 1 - (cpu[1] - cpu_prev[1]) / (cpu[0] - cpu_prev[0])
                cpu_prev = cpu
                samples.write(
                    json.dumps(
                        {
                            "segment": n,
                            "t": round(now, 3),
                            "wall_slot": int(wall_slot),
                            "host_cpu_busy": busy,
                            "load1": _loadavg(),
                            "nodes": {
                                p: {
                                    "tip": _tip_json(st.tip),
                                    "last_check": st.last_check,
                                    "csu_since_tip": st.csu_since_tip,
                                }
                                for p, st in states.items()
                            },
                        }
                    )
                    + "\n"
                )
                samples.flush()
                next_sample = now + args.sample_interval
            tips = [st.tip for st in states.values()]
            t_max = max((x["s"] for x in tips if x), default=None)
            exited = [p for p, fol in followers.items() if fol.proc.poll() is not None]
            if exited and trial is None:
                seg["outcome"] = "producer_exited"
                seg["exited"] = exited
                break
            if trial is not None:
                done = _pause_step(trial, states, cids, params, now, wall_slot, system_start)
                if done:
                    seg["outcome"] = trial["result"]
                    break
            elif (
                t_max is not None
                and wall_slot >= t_max + L + 1 + HALT_GUARD_SLOTS
                and all(st.csu_since_tip > 0 for st in states.values())
            ):
                seg["outcome"] = "halt"
                seg["halt_detected_t"] = now
                break
            if now >= deadline:
                seg["outcome"] = "deadline"
                break
            time.sleep(args.poll if trial is None else 0.1)
    finally:
        samples.close()
        if trial is not None and trial.get("phase") == "paused":
            subprocess.run(["docker", "unpause", *cids.values()], check=False)
        seg["end_t"] = time.time()
        subprocess.run([*c, "stop", "-t", "10", *PRODUCERS], env=env, check=False)
        for fol in followers.values():
            fol.close()
    compact = out / f"events-s{n}.jsonl.gz"
    with gzip.open(compact, "wt") as gz:
        for p, fol in followers.items():
            for _node, ev in read_events(fol.raw, default_node=p):
                gz.write(json.dumps({"n": p, **ev}, separators=(",", ":")) + "\n")
            if not args.keep_raw:
                fol.raw.unlink()
    seg["analysis"] = analyze_segment(
        read_events(compact), params, system_start=system_start, end_time=seg["end_t"]
    )
    return seg


def _pause_step(
    trial: dict,
    states: dict[str, LiveState],
    cids: dict[str, str],
    params: Params,
    now: float,
    wall_slot: float,
    system_start: float,
) -> bool:
    """The deterministic check: pause both producers after a shared block, unpause at t+D."""
    L = params.window
    if trial["phase"] == "wait":
        tips = [st.tip for st in states.values()]
        if now > trial["wait_until"]:
            trial["result"] = "no_trigger"
            return True
        if not all(tips) or len({x["h"] for x in tips}) != 1:
            return False
        t = tips[0]["s"]
        fresh = now - max(x["t"] for x in tips) < 1.0 and wall_slot - t < 15
        if not fresh or (tips[0].get("b") or 0) < trial.get("min_block", 5):
            return False
        if t + trial["delay"] + 10 >= params.horizon(t) and trial["delay"] > L:
            return False  # the unpause would land at or past B: no NoLedgerView run to see
        subprocess.run(["docker", "pause", *cids.values()], check=True)
        trial.update(
            phase="paused",
            tip_slot=t,
            tip_hash=tips[0]["h"],
            tip_block_no=tips[0].get("b"),
            pause_t=time.time(),
            pause_wall_slot=(time.time() - system_start) / params.slot_length,
            unpause_slot=t + trial["delay"],
            horizon_B=params.horizon(t),
        )
        return False
    if trial["phase"] == "paused":
        if wall_slot >= trial["unpause_slot"]:
            subprocess.run(["docker", "unpause", *cids.values()], check=True)
            trial.update(
                phase="observe",
                unpause_t=now,
                unpause_wall_slot=wall_slot,
                expect="halt" if trial["unpause_slot"] > trial["tip_slot"] + L else "recover",
            )
        return False
    # observe
    t = trial["tip_slot"]
    moved = [st.tip for st in states.values() if st.tip and st.tip["s"] > t]
    if moved and "recovered_t" not in trial:
        trial["recovered_t"] = now
        trial["recovered_slot"] = min(x["s"] for x in moved)
    if "recovered_t" in trial and now - trial["recovered_t"] > 20:
        trial["result"] = "recovered"
        return True
    if wall_slot >= trial["horizon_B"] + 650 and all(
        st.csu_since_tip > 0 for st in states.values()
    ):
        trial["result"] = "halt"
        return True
    if now - trial["unpause_t"] > 600:
        trial["result"] = "undecided"
        return True
    return False


def soak(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    deadline = time.time() + args.duration
    delays = [int(x) for x in args.pause.split(",")] if args.pause else []
    segments = []
    n = 0
    while True:
        n += 1
        delay = delays[n - 1] if delays else None
        seg = run_segment(args, n, deadline, delay)
        segments.append(seg)
        with open(out / "segments.jsonl", "a") as fh:
            fh.write(json.dumps(seg) + "\n")
        a = seg["analysis"]
        print(
            f"stall: segment {n}: {seg['outcome']}, "
            f"{(seg['end_t'] - seg['start_t']) / 60:.1f} min, "
            f"{a.get('chain', {}).get('blocks')} blocks"
            + (f", halt at slot {a['halt']['tip_slot']}" if a.get("halt") else ""),
            flush=True,
        )
        if delays and n >= len(delays):
            break
        if not delays and (
            seg["outcome"] == "deadline" or time.time() > deadline - args.min_segment
        ):
            break
        if time.time() > deadline - args.min_segment:
            break
    params = Params.from_meta(segments[0]["meta"])
    summary = combine([s["analysis"] for s in segments], params)
    summary["outcomes"] = [s["outcome"] for s in segments]
    if delays:
        summary["trials"] = [s.get("trial") for s in segments]
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps({k: summary[k] for k in ("exposure_hours", "halts", "blocks", "orphans")}))
    return 0


#: ``analyze``'s parameters without ``--devnet-json``: the conway profile's.
ANALYZE_DEFAULTS = {"slot_length": 0.1, "f": 0.05, "k": 5, "epoch_length": 500}


def analyze(args: argparse.Namespace) -> int:
    given = {n: getattr(args, n) for n in ANALYZE_DEFAULTS if getattr(args, n) is not None}
    if args.devnet_json:
        if given:
            raise SystemExit(
                f"stall analyze: --devnet-json with {', '.join(given)}: give one or the other"
            )
        # The run's own values (init_env's devnet.json), so a conway-k10 log is
        # never analysed with the conway defaults.
        params = Params.from_meta(json.loads(Path(args.devnet_json).read_text()))
    else:
        params = Params(**{**ANALYZE_DEFAULTS, **given})
    segs = []
    for path in args.logs:
        segs.append(
            analyze_segment(
                read_events(Path(path)),
                params,
                producers=tuple(args.producers.split(",")),
            )
        )
    out = {"segments": segs, "combined": combine(segs, params)}
    text = json.dumps(out, indent=1) + "\n"
    if args.out:
        Path(args.out).write_text(text)
    else:
        sys.stdout.write(text)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("soak", help="run Haskell-only devnets and record stalls")
    s.add_argument("--compose-file", required=True)
    s.add_argument("--project", required=True)
    s.add_argument("--profile", default="conway")
    s.add_argument("--init-args", default="")
    s.add_argument("--out", required=True)
    s.add_argument("--duration", type=float, required=True, help="seconds")
    s.add_argument("--poll", type=float, default=5.0)
    s.add_argument("--sample-interval", type=float, default=30.0)
    s.add_argument("--min-segment", type=float, default=600.0)
    s.add_argument("--pause", default="", help="comma-separated unpause delays D (slots)")
    s.add_argument("--keep-raw", action="store_true")
    s.set_defaults(func=soak)
    a = sub.add_parser("analyze", help="analyze logs or compact event files")
    a.add_argument("logs", nargs="+")
    a.add_argument(
        "--devnet-json",
        help="take slot length, f, k and epoch length from the run's devnet.json "
        "(instead of the four options below, whose defaults are the conway profile's)",
    )
    a.add_argument("--slot-length", type=float)
    a.add_argument("--f", type=float)
    a.add_argument("--k", type=int)
    a.add_argument("--epoch-length", type=int)
    a.add_argument("--producers", default=",".join(PRODUCERS))
    a.add_argument("--out")
    a.set_defaults(func=analyze)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
