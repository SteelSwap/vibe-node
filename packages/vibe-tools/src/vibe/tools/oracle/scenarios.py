"""Devnet scenarios (m7.0.12, Plane VNODE-468): named, seeded, reproducible.

A scenario is a timeline of disruptions on the private devnet (two Haskell
cardano-node 11.2.4 block producers plus the node under test), drawn from a
seed, run once with a Haskell node in the place of the node under test (the
**control**) and once with vibe-node. Judges that share no code with vibe
decide each run's verdict, and a vibe result counts only when the control run
of the same scenario and seed passed: that is the evidence that the scenario
is fair, as in the power-loss lane (:mod:`vibe.tools.oracle.chaos`).

The Haskell counterpart is ouroboros-consensus's ThreadNet harness, which
runs several nodes over a simulated network under a plan and judges the
outcome (``ouroboros-consensus-diffusion/src/unstable-diffusion-testlib/
Test/ThreadNet/``):

* late joins are its ``NodeJoinPlan`` (``Util/NodeJoinPlan.hs:35``: the slot
  each node joins), restarts its ``NodeRestarts`` (``Util/NodeRestarts.hs:
  20-34``: which node restarts in which slot), and partitions its
  ``Partition`` (``ouroboros-consensus-cardano/src/unstable-cardano-testlib/
  Test/ThreadNet/Infra/TwoEras.hs:83-90``: a start and a duration, the nodes
  split in two classes), realised as message delays (``mkMessageDelay``,
  ``TwoEras.hs:465-477``);
* the partition length is bounded so that at least one side forges strictly
  fewer than ``k`` blocks, or the sides cannot reconcile (``genPartition``,
  ``TwoEras.hs:160-215``); here each partition records the Poisson chance
  that both sides forge more than ``k`` (``partition_risk``);
* its verdict is ``prop_general`` (``Test/ThreadNet/General.hs:426-520``):
  no block rejections, no invalid blocks, common prefix between every pair
  of final chains (``prop_all_common_prefix``, ``Test/ThreadNet/Util.hs:
  64-90``) and chain growth.

On the devnet the same three judgements come from outside the nodes:

* **tip selection** (criterion 7): the tip monitor (:mod:`vibe.tools.oracle.
  tipmon`, the window rule: two heads agree while both are within 2160 slots
  of their common ancestor) over the judged windows of the run, which are the
  run minus the outages the plan causes on purpose (the node under test
  stopped, or not yet started) and the time it then takes every node to meet
  again (``settle``);
* **settle**: after each disruption every followed node must reach the same
  head within ``settle_bound_s``; at the end an independent N2N probe
  (``infra/devnet/scripts/probe_tip.py``) must see one tip on all three nodes
  (``converged``), the system form of ThreadNet's final-chains check;
* **no rejections**: the Haskell nodes' own traces (JSON lines on stdout, the
  ``Stdout MachineFormat`` backend of the default trace configuration,
  ``cardano-node/src/Cardano/Node/Tracing/DefaultTraceConfig.hs:15-70``)
  contain no ``ChainSync.Client.Exception`` (a ``ChainSyncClientException``
  of the peer: ``HeaderError``, ``InvalidIntersection``, ``InvalidBlock`` ...,
  ouroboros-consensus ``MiniProtocol/ChainSync/Client.hs:906-909``,
  ``:2158-2163``, ``:2274``; root namespace ``cardano-node/src/Cardano/Node/
  Tracing/Tracers.hs:215``, severity Warning, ``Tracing/Consensus.hs:409-
  416``) and no ``ChainDB.AddBlockEvent.AddBlockValidation.InvalidBlock``
  (``Tracing/ChainDB.hs:891``, ``:1536``, severity Error ``:1541``). Every
  other trace of severity Warning or above is counted and reported, so the
  control and vibe runs compare line by line;
* **bridge**: while the producers' direct link is cut, the node under test is
  their only path, so their two chains must not stay apart for longer than a
  slot battle (``max_fork_s``, the m7.0.7b short-fork bar).

The network (``infra/devnet/scenarios/docker-compose.scenarios.yml``) gives
every link its own Docker network, so each cut is of one named link:
``h1-h2`` (the producers' direct link, the ``default`` network),
``h1-subject`` (``side-1``) and ``h2-subject`` (``side-2``). The tip
monitor and the probe reach every node over networks no scenario cuts.

The scenarios (:data:`SCENARIOS`; ``python3 -m vibe.tools.oracle.scenarios
list``):

=====================  ======================================================
``relay-steady``       the node under test relays for ``--duration`` (300 s;
                       the C1 battery runs it for 6 h)
``relay-late-join``    it starts 60-180 s after the producers' chain did
``relay-restart``      three restarts, each SIGTERM or SIGKILL, 2-15 s down
``relay-isolate``      both its links cut for 20-40 s, then healed
``relay-bridge``       the producers' direct link cut for 120-180 s: every
                       block between them crosses the node under test
``producer-partition`` haskell-node-2 cut off from everyone until each side
                       has forged a block of its own (5 s at the earliest,
                       15-25 s at the latest): one fork wins and every node
                       must end on it
=====================  ======================================================

Standard library only (Python 3.10 or later): it runs on the devnet host's
python3 with ``PYTHONPATH=packages/vibe-tools/src``, beside the tip monitor
it imports. Run it through ``infra/devnet/scripts/scenario.sh`` inside
``infra/devnet/devnet-run`` (the devnet lock); ``plan``, ``list`` and
``run --dry-run`` need no docker. Nothing it writes names the host: no host
name, address, path, user or hardware.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from typing import Any

from vibe.tools.oracle import tipmon
from vibe.tools.oracle.toolbox import PINNED_IMAGES
from vibe.tools.oracle.types import ScenarioReport

__all__ = [
    "HARD_NAMESPACES",
    "LINKS",
    "SCENARIOS",
    "Action",
    "Plan",
    "judge_logs",
    "judge_run",
    "judged_windows",
    "make_plan",
    "partition_risk",
    "settle_time",
]

#: Report format of ``report.json``.
REPORT_FORMAT = 1
#: The base devnet and this module's override (paths from the repository root).
BASE_COMPOSE = "infra/devnet/docker-compose.yml"
SCENARIO_COMPOSE = "infra/devnet/scenarios/docker-compose.scenarios.yml"
PRODUCERS = ("haskell-node-1", "haskell-node-2")
#: The node under test, per run kind: the compose service (and its profile).
SUBJECTS = {"haskell": "haskell-subject", "vibe": "vibe-relay"}
#: Each link and how a cut is made: (the endpoint that leaves, the network).
#: The producers' topologies name pool 3 ``vibe-node``; the subject answers
#: to that alias on both side networks.
LINKS: dict[str, tuple[str, str]] = {
    "h1-h2": ("haskell-node-2", "default"),
    "h1-subject": ("subject", "side-1"),
    "h2-subject": ("subject", "side-2"),
}
#: The tip monitor's address of each node (its own networks, never cut).
TIPMON_TARGETS = {
    "haskell-node-1": "tipmon-haskell-node-1:3001",
    "haskell-node-2": "tipmon-haskell-node-2:3001",
    "subject": "tipmon-subject:3001",
}
#: Haskell trace namespaces that are a failure wherever they appear (module docstring).
HARD_NAMESPACES = (
    "ChainSync.Client.Exception",
    "ChainDB.AddBlockEvent.AddBlockValidation.InvalidBlock",
)
#: Severities counted in the trace report (trace-dispatcher's ``SeverityS``).
REPORTED_SEVERITIES = ("Warning", "Error", "Critical", "Alert", "Emergency")
#: Ops whose event time is the call (the disruption begins), the rest: completion.
_BEGIN_OPS = ("stop", "cut")
_OPS = ("start", "stop", "restart", "cut", "heal")
_SIGNALS = ("TERM", "KILL")
#: Conditions an early action may wait for (:class:`Action`).
CONDITIONS = ("producers-forked",)
#: Defaults.
SETTLE_BOUND_S = 120.0
MAX_FORK_S = 30.0
WARMUP_BLOCKS = 10
FINAL_TIMEOUT_S = 120.0
STOP_TIMEOUT_S = 30
MIN_WINDOW_S = 2.0
#: A judged window ends this long before a planned outage begins (half a round).
OUTAGE_MARGIN_S = 0.5


# ---------------------------------------------------------------------------
# Plans
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Action:
    """One step of a scenario's timeline, ``at`` seconds after the timeline begins.

    An action with ``when`` may come early: from ``earliest`` on, the runner
    takes it as soon as the condition holds on the tip monitor's rounds, and
    at ``at`` at the latest. The one condition, ``producers-forked``, ends a
    partition once each side has forged a block of its own (so the scenario
    always has a fork to resolve, and each side's fork stays short).
    """

    at: float
    op: str
    label: str
    links: tuple[str, ...] = ()
    signal: str | None = None
    earliest: float | None = None
    when: str | None = None

    def __post_init__(self) -> None:
        if (self.when is None) != (self.earliest is None):
            raise ValueError(f"{self.label}: when and earliest go together")
        if self.when is not None and (self.when not in CONDITIONS or self.earliest > self.at):  # type: ignore[operator]
            raise ValueError(f"{self.label}: when must be one of {CONDITIONS} with earliest <= at")
        if self.op not in _OPS:
            raise ValueError(f"{self.label}: unknown op {self.op!r}")
        if self.op in ("cut", "heal") and (not self.links or set(self.links) - set(LINKS)):
            raise ValueError(f"{self.label}: {self.op} needs links from {sorted(LINKS)}")
        if self.op == "stop" and self.signal not in _SIGNALS:
            raise ValueError(f"{self.label}: stop needs a signal in {_SIGNALS}")

    def to_dict(self) -> dict[str, object]:
        d: dict[str, object] = {"at": self.at, "op": self.op, "label": self.label}
        if self.links:
            d["links"] = list(self.links)
        if self.signal:
            d["signal"] = self.signal
        if self.when:
            d["when"] = self.when
            d["earliest"] = self.earliest
        return d


@dataclass(frozen=True, slots=True)
class Plan:
    """A scenario's timeline for one seed.

    ``outages`` are ``(from, to)`` event labels between which the node under
    test is down by design (``begin`` is the timeline's start); the tip
    judgement resumes when every node has met again after ``to``.
    ``settles`` are the labels after which every node must meet within
    ``settle_bound_s``. ``bridges`` are ``(from, to)`` labels between which
    the node under test is the producers' only path.
    """

    scenario: str
    seed: int
    duration_s: float
    actions: tuple[Action, ...]
    outages: tuple[tuple[str, str], ...] = ()
    settles: tuple[str, ...] = ()
    bridges: tuple[tuple[str, str], ...] = ()
    partitions: tuple[tuple[str, str], ...] = ()
    isolations: tuple[tuple[str, str], ...] = ()
    settle_bound_s: float = SETTLE_BOUND_S
    max_fork_s: float = MAX_FORK_S
    params: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        labels = {"begin"} | {a.label for a in self.actions}
        if len(labels) != len(self.actions) + 1:
            raise ValueError(f"{self.scenario}: duplicate action labels")
        ats = [a.at for a in self.actions]
        if ats != sorted(ats) or any(t < 0 or t > self.duration_s for t in ats):
            raise ValueError(f"{self.scenario}: actions out of order or past the end")
        for a, b in (*self.outages, *self.bridges, *self.partitions, *self.isolations):
            if a not in labels or b not in labels:
                raise ValueError(f"{self.scenario}: unknown label in ({a}, {b})")
        for _a, b in self.outages:
            if b not in self.settles:
                raise ValueError(f"{self.scenario}: outage end {b} has no settle")
        starts = [a for a in self.actions if a.op == "start"]
        if len(starts) != 1:
            raise ValueError(f"{self.scenario}: exactly one start of the node under test")

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> Plan:
        """The plan :meth:`to_dict` wrote (a recorded run's plan, for :func:`judge_run`)."""
        return cls(
            str(d["scenario"]),
            int(d["seed"]),
            float(d["duration_s"]),
            tuple(
                Action(
                    float(x["at"]),
                    str(x["op"]),
                    str(x["label"]),
                    tuple(x.get("links") or ()),
                    x.get("signal"),
                    None if x.get("earliest") is None else float(x["earliest"]),
                    x.get("when"),
                )
                for x in d["actions"]
            ),
            outages=tuple((str(x), str(y)) for x, y in d.get("outages") or ()),
            settles=tuple(str(x) for x in d.get("settles") or ()),
            bridges=tuple((str(x), str(y)) for x, y in d.get("bridges") or ()),
            partitions=tuple((str(x), str(y)) for x, y in d.get("partitions") or ()),
            isolations=tuple((str(x), str(y)) for x, y in d.get("isolations") or ()),
            settle_bound_s=float(d.get("settle_bound_s", SETTLE_BOUND_S)),
            max_fork_s=float(d.get("max_fork_s", MAX_FORK_S)),
            params=dict(d.get("params") or {}),
        )

    def at(self, label: str) -> float:
        return 0.0 if label == "begin" else next(a.at for a in self.actions if a.label == label)

    def to_dict(self) -> dict[str, object]:
        return {
            "scenario": self.scenario,
            "seed": self.seed,
            "duration_s": self.duration_s,
            "actions": [a.to_dict() for a in self.actions],
            "outages": [list(o) for o in self.outages],
            "settles": list(self.settles),
            "bridges": [list(b) for b in self.bridges],
            "partitions": [list(p) for p in self.partitions],
            "isolations": [list(p) for p in self.isolations],
            "settle_bound_s": self.settle_bound_s,
            "max_fork_s": self.max_fork_s,
            "params": dict(self.params),
        }


def _rng(name: str, seed: int) -> random.Random:
    """The scenario's generator: a ``str`` seed is hashed with SHA-512 (stable across runs)."""
    return random.Random(f"m7.0.12:{name}:{seed}")


def _u(rng: random.Random, lo: float, hi: float) -> float:
    return round(rng.uniform(lo, hi), 1)


def _start() -> Action:
    return Action(0.0, "start", "start")


def _steady(rng: random.Random, seed: int, duration: float | None) -> Plan:
    d = float(duration) if duration is not None else 300.0
    return Plan(
        "relay-steady",
        seed,
        d,
        (_start(),),
        outages=(("begin", "start"),),
        settles=("start",),
        params={"duration_s": d},
    )


def _late_join(rng: random.Random, seed: int, duration: float | None) -> Plan:
    late = _u(rng, 60, 180)
    tail = float(duration) if duration is not None else 240.0
    return Plan(
        "relay-late-join",
        seed,
        late + tail,
        (Action(late, "start", "start"),),
        outages=(("begin", "start"),),
        settles=("start",),
        params={"late_s": late, "after_s": tail},
    )


def _restart(rng: random.Random, seed: int, duration: float | None) -> Plan:
    actions = [_start()]
    outages: list[tuple[str, str]] = [("begin", "start")]
    settles = ["start"]
    restarts = []
    t = _u(rng, 60, 90)
    for i in (1, 2, 3):
        sig = rng.choice(_SIGNALS)
        down = _u(rng, 2, 15)
        actions.append(Action(t, "stop", f"stop-{i}", signal=sig))
        actions.append(Action(round(t + down, 1), "restart", f"restart-{i}"))
        outages.append((f"stop-{i}", f"restart-{i}"))
        settles.append(f"restart-{i}")
        restarts.append({"at": t, "signal": sig, "down_s": down})
        t = round(t + down + _u(rng, 60, 90), 1)
    return Plan(
        "relay-restart",
        seed,
        t,
        tuple(actions),
        outages=tuple(outages),
        settles=tuple(settles),
        params={"restarts": restarts},
    )


def _isolate(rng: random.Random, seed: int, duration: float | None) -> Plan:
    at = _u(rng, 60, 90)
    # At most 40 s: an isolated node sees no new block, and the stall watchdog
    # (ChainWatchdog.hs:75-76, max 60 (2 x horizon) s, 60 s on this devnet)
    # must not trip on the time since its last block plus the cut.
    cut = _u(rng, 20, 40)
    both = ("h1-subject", "h2-subject")
    return Plan(
        "relay-isolate",
        seed,
        round(at + cut + 120, 1),
        (
            _start(),
            Action(at, "cut", "isolate", links=both),
            Action(round(at + cut, 1), "heal", "rejoin", links=both),
        ),
        outages=(("begin", "start"),),
        settles=("start", "rejoin"),
        isolations=(("isolate", "rejoin"),),
        params={"at_s": at, "cut_s": cut},
    )


def _bridge(rng: random.Random, seed: int, duration: float | None) -> Plan:
    at = _u(rng, 60, 90)
    span = _u(rng, 120, 180)
    return Plan(
        "relay-bridge",
        seed,
        round(at + span + 90, 1),
        (
            _start(),
            Action(at, "cut", "bridge-on", links=("h1-h2",)),
            Action(round(at + span, 1), "heal", "bridge-off", links=("h1-h2",)),
        ),
        outages=(("begin", "start"),),
        settles=("start", "bridge-off"),
        bridges=(("bridge-on", "bridge-off"),),
        params={"at_s": at, "bridge_s": span},
    )


def _producer_partition(rng: random.Random, seed: int, duration: float | None) -> Plan:
    at = _u(rng, 60, 90)
    # The heal comes once each side has forged a block of its own (from 5 s
    # on), and after max_s at the latest: the sides' forks stay short, as
    # genPartition keeps ThreadNet's (TwoEras.hs:160-215).
    cut = _u(rng, 15, 25)
    links = ("h1-h2", "h2-subject")
    return Plan(
        "producer-partition",
        seed,
        round(at + cut + 120, 1),
        (
            _start(),
            Action(at, "cut", "partition", links=links),
            Action(
                round(at + cut, 1),
                "heal",
                "heal",
                links=links,
                earliest=round(at + 5, 1),
                when="producers-forked",
            ),
        ),
        outages=(("begin", "start"),),
        settles=("start", "heal"),
        partitions=(("partition", "heal"),),
        params={"at_s": at, "max_s": cut, "min_s": 5.0},
    )


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    summary: str
    build: Callable[[random.Random, int, float | None], Plan]


SCENARIOS: dict[str, Scenario] = {
    s.name: s
    for s in (
        Scenario(
            "relay-steady",
            "the node under test relays for --duration seconds (default 300)",
            _steady,
        ),
        Scenario(
            "relay-late-join",
            "the node under test starts 60-180 s after the timeline (NodeJoinPlan)",
            _late_join,
        ),
        Scenario(
            "relay-restart",
            "three restarts of the node under test, SIGTERM or SIGKILL, 2-15 s down (NodeRestarts)",
            _restart,
        ),
        Scenario(
            "relay-isolate",
            "both links of the node under test cut for 20-40 s, then healed",
            _isolate,
        ),
        Scenario(
            "relay-bridge",
            "the producers' direct link cut for 120-180 s: the node under test is their only path",
            _bridge,
        ),
        Scenario(
            "producer-partition",
            "haskell-node-2 cut off until each side forged a block (5 s, at most 15-25 s): one fork wins (Partition)",
            _producer_partition,
        ),
    )
}


def make_plan(name: str, seed: int, duration: float | None = None) -> Plan:
    """The plan of scenario ``name`` for ``seed``: the same seed gives the same plan."""
    try:
        sc = SCENARIOS[name]
    except KeyError:
        raise ValueError(f"unknown scenario {name!r}; one of {sorted(SCENARIOS)}") from None
    return sc.build(_rng(name, seed), seed, duration)


def partition_risk(
    partition_s: float, k: int, f: Fraction, slot_length_s: Fraction, side_stake: Fraction
) -> dict[str, float]:
    """The chance that both sides of a partition forge more than ``k`` blocks.

    Each side's blocks over ``partition_s`` are Poisson with mean
    ``slots * phi`` where ``phi = 1 - (1 - f) ** side_stake`` is Praos's
    leader probability per slot for that stake. A fork whose shorter side has
    more than ``k`` blocks cannot be reconciled (``genPartition``,
    TwoEras.hs:160-215, bounds ThreadNet's partitions for the same reason).
    """
    slots = partition_s / float(slot_length_s)
    phi = 1.0 - (1.0 - float(f)) ** float(side_stake)
    lam = slots * phi
    p_le_k = sum(math.exp(-lam) * lam**i / math.factorial(i) for i in range(k + 1))
    p_side = 1.0 - p_le_k
    return {
        "mean_blocks_per_side": round(lam, 3),
        "p_side_over_k": p_side,
        "p_both_over_k": p_side**2,
    }


# ---------------------------------------------------------------------------
# Judges (pure: recorded rounds, events and traces in, verdicts out)
# ---------------------------------------------------------------------------


def event_time(events: Mapping[str, Mapping[str, float]], label: str, op: str | None) -> float:
    """When the event ``label`` took effect: the call for a stop or a cut, else completion."""
    e = events[label]
    return e["call"] if op in _BEGIN_OPS else e["done"]


def settle_time(
    rounds: Sequence[tipmon.Round], t: float, names: Sequence[str], bound_s: float
) -> float | None:
    """Seconds from ``t`` to the first round in which every node in ``names`` has one head.

    One head: every node reports a tip past genesis and they are the same
    block. ``None`` when no such round comes within ``bound_s``.
    """
    for r in rounds:
        if r.ts < t:
            continue
        if r.ts - t > bound_s:
            return None
        tips = [r.samples.get(n, tipmon.MISSING).tip for n in names]
        if all(x is not None and not x.origin for x in tips) and len({x.hash for x in tips}) == 1:  # type: ignore[union-attr]
            return round(r.ts - t, 3)
    return None


def _header_map(rounds: Iterable[tipmon.Round]) -> dict[str, tuple[int, int, str | None]]:
    """Every header the followers delivered: hash -> (slot, block, prev hash)."""
    out: dict[str, tuple[int, int, str | None]] = {}
    for r in rounds:
        for h, slot, block, prev in r.headers:
            out.setdefault(h, (slot, block, prev))
    return out


def fork_state(
    rounds: Sequence[tipmon.Round], a: str, b: str, until: float | None = None
) -> dict[str, object]:
    """Are ``a``'s and ``b``'s heads (last round at or before ``until``) on two forks?

    ``forked`` when neither head is the other's ancestor; ``depth`` is each
    head's height above their common ancestor. ``known: False`` when a head
    is missing or the walk meets a header no follower delivered.
    """
    sel = [r for r in rounds if until is None or r.ts <= until]
    if not sel:
        return {"known": False}
    last = sel[-1]
    ta = last.samples.get(a, tipmon.MISSING).tip
    tb = last.samples.get(b, tipmon.MISSING).tip
    if ta is None or tb is None or ta.origin or tb.origin:
        return {"known": False}
    hmap = _header_map(sel)
    seen: dict[str, int] = {}
    cur: str | None = ta.hash
    while cur is not None and cur in hmap and cur not in seen:
        seen[cur] = hmap[cur][1]
        cur = hmap[cur][2]
    cur = tb.hash
    while cur is not None and cur not in seen:
        e = hmap.get(cur)
        if e is None:
            return {"known": False}
        cur = e[2]
    if cur is None:
        return {"known": False}
    common = seen[cur]
    return {
        "known": True,
        "forked": cur not in (ta.hash, tb.hash),
        "depth": {a: ta.block - common, b: tb.block - common},
        "blocks": {a: ta.block, b: tb.block},
    }


def producers_forked(rounds: Sequence[tipmon.Round]) -> bool:
    """The ``producers-forked`` condition: each producer has a block the other lacks."""
    return fork_state(rounds, PRODUCERS[0], PRODUCERS[1]).get("forked") is True


def _heads_in(rounds: Sequence[tipmon.Round], lo: float, hi: float, name: str) -> list[int]:
    return [
        t.block
        for r in rounds
        if lo <= r.ts <= hi
        for t in [r.samples.get(name, tipmon.MISSING).tip]
        if t is not None
    ]


def effects(
    plan: Plan,
    kind: str,
    rounds: Sequence[tipmon.Round],
    events: Mapping[str, Mapping[str, float]],
) -> list[dict[str, object]]:
    """Did each planned disruption do what it is for? (evidence, not a judge).

    A partition must leave the producers on two forks when it heals; an
    isolation must leave the node under test behind; a bridge must carry
    blocks (the producers' chain grows by at least two while it lasts).
    """
    ops = {x.label: x.op for x in plan.actions}
    subject = SUBJECTS[kind]
    out: list[dict[str, object]] = []

    def span(a: str, b: str) -> tuple[float, float] | None:
        if a not in events or b not in events:
            return None
        return event_time(events, a, ops.get(a)), events[b]["call"]

    for a, b in plan.partitions:
        sp = span(a, b)
        st = fork_state(rounds, *PRODUCERS, until=sp[1]) if sp else {"known": False}
        out.append(
            {"kind": "partition", "span": [a, b], "exercised": st.get("forked") is True, **st}
        )
    for a, b in plan.isolations:
        sp = span(a, b)
        lag = 0
        if sp:
            subj = _heads_in(rounds, *sp, subject)
            prod = [_heads_in(rounds, *sp, p) for p in PRODUCERS]
            if subj and all(prod):
                lag = max(max(h) for h in prod) - subj[-1]
        out.append(
            {"kind": "isolation", "span": [a, b], "exercised": lag >= 1, "subject_lag_blocks": lag}
        )
    for a, b in plan.bridges:
        sp = span(a, b)
        grew = 0
        if sp:
            hs = [_heads_in(rounds, *sp, p) for p in PRODUCERS]
            if all(hs):
                grew = min(h[-1] for h in hs) - max(h[0] for h in hs)
        out.append(
            {"kind": "bridge", "span": [a, b], "exercised": grew >= 2, "blocks_across": grew}
        )
    return out


def judged_windows(
    plan: Plan,
    events: Mapping[str, Mapping[str, float]],
    settles: Mapping[str, float | None],
    end_ts: float,
) -> list[tuple[float, float]]:
    """The run minus each outage: from its start to the moment every node met again after it."""
    ops = {a.label: a.op for a in plan.actions}
    begin = events["begin"]["done"]
    excluded = []
    for a, b in plan.outages:
        ta = begin if a == "begin" else event_time(events, a, ops[a])
        tb = event_time(events, b, ops[b])
        s = settles.get(b)
        excluded.append((ta, tb + (plan.settle_bound_s if s is None else s)))
    excluded.sort()
    windows: list[tuple[float, float]] = []
    cur = begin
    for lo, hi in excluded:
        if lo > cur:
            # A round at the outage's own moment may already see it: end just before.
            windows.append((cur, min(lo - OUTAGE_MARGIN_S, end_ts)))
        cur = max(cur, hi)
    if cur < end_ts:
        windows.append((cur, end_ts))
    return [(lo, hi) for lo, hi in windows if hi > lo]


def _node_specs(kind: str) -> list[tipmon.NodeSpec]:
    subject = SUBJECTS[kind]
    return [
        tipmon.NodeSpec("haskell-node-1", "haskell", "n2n", TIPMON_TARGETS["haskell-node-1"]),
        tipmon.NodeSpec("haskell-node-2", "haskell", "n2n", TIPMON_TARGETS["haskell-node-2"]),
        tipmon.NodeSpec(subject, kind, "n2n", TIPMON_TARGETS["subject"]),  # type: ignore[arg-type]
    ]


def tipmon_nodes_env(kind: str) -> str:
    """``TIPMON_NODES`` for a run whose node under test is ``kind``."""
    return ",".join(f"{n.name}={n.kind}:n2n:{n.target}" for n in _node_specs(kind))


def _window_digest(summary: Mapping[str, Any]) -> dict[str, object]:
    w = summary.get("window") or {}
    classes = {
        c: {
            k: t[k] for k in ("rounds", "agreed", "failures", "max_depth", "unconfirmed") if k in t
        }
        for c, t in (w.get("classes") or {}).items()
    }
    return {
        "verdict": summary["verdict"],
        "window_classes": classes,
        "strict_classes": {
            c: {k: t[k] for k in ("rounds", "agreed", "failures") if k in t}
            for c, t in summary["classes"].items()
        },
        "unconfirmed_episodes": w.get("unconfirmed_episodes"),
        "forks": (summary.get("forks") or {}).get("count"),
        "watchdog_trips": summary["watchdog"]["trip_count"],
    }


def split_watchdog(
    windows: Sequence[tuple[float, float]], quiet: Sequence[tuple[float, float]]
) -> list[tuple[float, float, bool]]:
    """Split judged windows where the stall watchdog is off: ``(since, until, watchdog)``.

    An isolated node sees no new block by design, so the watchdog
    (``chainStallWatchdog``, ChainWatchdog.hs:93-169) would trip on it; the
    window rule still judges those rounds, only without the watchdog, from
    the cut until every node met again.
    """
    out: list[tuple[float, float, bool]] = []
    for lo, hi in windows:
        cur = lo
        for a, b in sorted((max(lo, a), min(hi, b)) for a, b in quiet if a < hi and b > lo):
            if a > cur:
                out.append((cur, a, True))
            if b > max(a, cur):
                out.append((max(a, cur), b, False))
            cur = max(cur, b)
        if cur < hi:
            out.append((cur, hi, True))
    return out


def judge_tips(
    rounds: Sequence[tipmon.Round],
    kind: str,
    windows: Sequence[tuple[float, float, bool]],
    horizon: tipmon.Horizon | None,
    t0: float = 0.0,
) -> dict[str, object]:
    """The tip monitor's window rule over each judged window (all must be ok).

    ``t0`` (the timeline's begin) only labels the windows in the reasons.
    """
    nodes = _node_specs(kind)
    out = []
    ok = bool(windows)
    reasons = [] if windows else ["no judged window"]
    for since, until, watchdog in windows:
        tag = f"window +{since - t0:.1f}..+{until - t0:.1f} s"
        if until - since < MIN_WINDOW_S:
            out.append(
                {"since": since, "until": until, "skipped": f"shorter than {MIN_WINDOW_S:g} s"}
            )
            continue
        try:
            s = tipmon.replay(
                rounds,
                nodes,
                horizon=horizon if watchdog else None,
                since=since,
                until=until,
                haskell_control=kind == "haskell",
                verdict_rule=tipmon.RULE_WINDOW,
                startup_timeout_s=1e12,
            )
        except ValueError as exc:
            ok = False
            reasons.append(f"{tag}: {exc}")
            out.append({"since": since, "until": until, "error": str(exc)})
            continue
        d = _window_digest(s)
        out.append(
            {"since": since, "until": until, "watchdog": watchdog and horizon is not None, **d}
        )
        v = s["verdict"]
        if not v["ok"]:  # type: ignore[index]
            ok = False
            reasons.extend(f"{tag}: {r}" for r in v["reasons"])  # type: ignore[index]
    if windows and all("skipped" in w for w in out):
        # Every window too short to judge: no round was judged, which is never agreement.
        ok = False
        reasons.append(f"no judged window of {MIN_WINDOW_S:g} s or longer")
    return {"ok": ok, "reasons": reasons, "windows": out}


def judge_bridge(
    rounds: Sequence[tipmon.Round], since: float, until: float, max_fork_s: float
) -> dict[str, object]:
    """While the node under test bridges them, the producers' chains stay together.

    The two producers alone, judged by the strict ancestry rule: the longest
    run of rounds in which neither head is on the other's chain must not
    exceed ``max_fork_s`` (a slot battle settles within it; a broken bridge
    keeps the producers on two forks for the whole bridge).
    """
    names = set(PRODUCERS)
    sub = [replace(r, samples={n: s for n, s in r.samples.items() if n in names}) for r in rounds]
    nodes = [n for n in _node_specs("haskell") if n.name in names]
    try:
        s = tipmon.replay(
            sub,
            nodes,
            since=since,
            until=until,
            haskell_control=True,
            verdict_rule=tipmon.RULE_STRICT,
        )
    except ValueError as exc:
        return {"ok": False, "reasons": [str(exc)]}
    spans = s["spans"].get("control", [])  # type: ignore[union-attr]
    longest = max((sp["duration_s"] for sp in spans), default=0.0)
    ctl = s["classes"].get("control", {})  # type: ignore[union-attr]
    failures = {k: n for k, n in ctl.get("failures", {}).items() if k != "diverged"}
    ok = longest <= max_fork_s and ctl.get("rounds", 0) > 0 and not failures
    reasons = []
    if longest > max_fork_s:
        reasons.append(f"bridge: producers apart for {longest:.1f} s (bar {max_fork_s:g} s)")
    if failures:
        reasons.append(f"bridge: producer failures {failures}")
    if ctl.get("rounds", 0) == 0:
        reasons.append("bridge: no round judged")
    return {
        "ok": ok,
        "reasons": reasons,
        "since": since,
        "until": until,
        "longest_apart_s": longest,
        "rounds": ctl.get("rounds", 0),
        "agreed": ctl.get("agreed", 0),
        "forks": (s.get("forks") or {}).get("count"),  # type: ignore[union-attr]
    }


def judge_logs(lines_by_node: Mapping[str, Iterable[str]]) -> dict[str, object]:
    """Count the Haskell traces of severity Warning and above, by namespace; any hard one fails."""
    nodes: dict[str, dict[str, object]] = {}
    hard_total = 0
    for node, lines in lines_by_node.items():
        counts: dict[str, int] = {}
        hard: dict[str, int] = {}
        records = 0
        unparsed = 0
        for line in lines:
            line = line.strip()
            if not line.startswith("{"):
                if line:
                    unparsed += 1
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                unparsed += 1
                continue
            if not isinstance(rec, dict):
                unparsed += 1
                continue
            records += 1
            ns = str(rec.get("ns", ""))
            if any(ns == h or ns.startswith(h + ".") for h in HARD_NAMESPACES):
                hard[ns] = hard.get(ns, 0) + 1
            if rec.get("sev") in REPORTED_SEVERITIES:
                key = f"{rec.get('sev')} {ns}"
                counts[key] = counts.get(key, 0) + 1
        hard_total += sum(hard.values())
        nodes[node] = {
            "records": records,
            "unparsed_lines": unparsed,
            "hard": dict(sorted(hard.items())),
            "warning_or_above": dict(sorted(counts.items())),
        }
    no_records = [n for n, d in nodes.items() if d["records"] == 0]
    reasons = [
        f"logs: {n} has {sum(d['hard'].values())} hard trace(s) {d['hard']}"
        for n, d in nodes.items()
        if d["hard"]
    ]  # type: ignore[union-attr, arg-type]
    reasons += [f"logs: no trace records from {n}" for n in no_records]
    return {"ok": hard_total == 0 and not no_records, "reasons": reasons, "nodes": nodes}


def judge_vibe_log(lines: Iterable[str]) -> dict[str, object]:
    """Reported only: what vibe's own log says (keyless start line, tracebacks)."""
    text = list(lines)
    return {
        "keyless_start": any(
            "Node started: receive, serve and chainsel threads" in x for x in text
        ),
        "forge_start": any("forge and chainsel threads" in x for x in text),
        "tracebacks": sum("Traceback (most recent call last)" in x for x in text),
        "lines": len(text),
    }


def judge_converged(final: Mapping[str, Any] | None) -> dict[str, object]:
    """The final N2N probe saw one tip on every node."""
    if not final or not final.get("converged"):
        return {
            "ok": False,
            "reasons": ["converged: the nodes reported different tips at the end"],
            **(final or {}),
        }
    return {"ok": True, "reasons": [], **final}


def _subject_facts(rounds: Sequence[tipmon.Round], kind: str) -> dict[str, object]:
    """Reported: the node under test's head moves (forward, multi-block, fork switches)."""
    try:
        s = tipmon.replay(rounds, _node_specs(kind), haskell_control=kind == "haskell")
    except ValueError:
        return {}
    return {
        n: {"head_moves": d.get("head_moves"), "last_tip": d.get("last_tip")}
        for n, d in s["nodes"].items()  # type: ignore[union-attr]
    } | {"forks": (s.get("forks") or {}).get("count")}  # type: ignore[union-attr]


def judge_run(
    plan: Plan,
    kind: str,
    rounds: Sequence[tipmon.Round],
    events: Mapping[str, Mapping[str, float]],
    *,
    horizon: tipmon.Horizon | None = None,
    haskell_logs: Mapping[str, Iterable[str]] | None = None,
    subject_log: Iterable[str] | None = None,
    final: Mapping[str, Any] | None = None,
    subject_running: bool | None = None,
) -> dict[str, object]:
    """Every judge of one run, and the run's verdict (``ok`` only when every judge is)."""
    rounds = sorted(rounds, key=lambda r: r.ts)
    if not rounds:
        return {"ok": False, "reasons": ["no tip monitor rounds"], "judges": {}}
    ops = {a.label: a.op for a in plan.actions}
    names = [n.name for n in _node_specs(kind)]
    settles: dict[str, float | None] = {}
    settle_rows = []
    reasons: list[str] = []
    for label in plan.settles:
        if label not in events:
            settles[label] = None
            reasons.append(f"settle: event {label} never happened")
            continue
        t = event_time(events, label, ops.get(label))
        s = settle_time(rounds, t, names, plan.settle_bound_s)
        settles[label] = s
        settle_rows.append({"after": label, "settle_s": s, "bound_s": plan.settle_bound_s})
        if s is None:
            reasons.append(
                f"settle: no common head within {plan.settle_bound_s:g} s after {label}"
            )
    end_ts = min(events["end"]["done"], rounds[-1].ts) if "end" in events else rounds[-1].ts
    missing = [b for _a, b in plan.outages if b not in events]
    windows = [] if missing else judged_windows(plan, events, settles, end_ts)
    quiet = []
    for a, b in plan.isolations:
        if a in events and b in events:
            sb = settles.get(b)
            quiet.append(
                (
                    event_time(events, a, ops.get(a)),
                    event_time(events, b, ops.get(b))
                    + (plan.settle_bound_s if sb is None else sb),
                )
            )
    begin = events["begin"]["done"] if "begin" in events else rounds[0].ts
    tips = judge_tips(rounds, kind, split_watchdog(windows, quiet), horizon, begin)
    reasons.extend(tips["reasons"])  # type: ignore[arg-type]
    judges: dict[str, object] = {
        "tips": tips,
        "settle": {
            "ok": all(r["settle_s"] is not None for r in settle_rows)
            and len(settle_rows) == len(plan.settles),
            "rows": settle_rows,
        },
    }
    bridges = []
    for a, b in plan.bridges:
        if a in events and b in events:
            bridges.append(
                judge_bridge(
                    rounds,
                    event_time(events, a, ops[a]),
                    event_time(events, b, ops[b]),
                    plan.max_fork_s,
                )
            )
        else:
            bridges.append({"ok": False, "reasons": [f"bridge: {a} or {b} never happened"]})
    if bridges:
        judges["bridge"] = {"ok": all(b["ok"] for b in bridges), "rows": bridges}
        for b in bridges:
            reasons.extend(b["reasons"])  # type: ignore[arg-type]
    if haskell_logs is not None:
        logs = judge_logs(haskell_logs)
        judges["logs"] = logs
        reasons.extend(logs["reasons"])  # type: ignore[arg-type]
    if final is not None or "end" in events:
        conv = judge_converged(final)
        judges["converged"] = conv
        reasons.extend(conv["reasons"])  # type: ignore[arg-type]
    if subject_running is not None:
        judges["subject_running"] = {"ok": subject_running}
        if not subject_running:
            reasons.append("subject: the node under test was not running at the end")
    eff = effects(plan, kind, rounds, events)
    reported: dict[str, object] = {"subject": _subject_facts(rounds, kind)}
    if subject_log is not None and kind == "vibe":
        reported["vibe_log"] = judge_vibe_log(subject_log)
    ok = not reasons and all(
        bool(j.get("ok"))
        for j in judges.values()
        if isinstance(j, dict)  # type: ignore[union-attr]
    )
    # ``exercised``: every planned disruption had its effect. A run that is ok
    # but not exercised (a partition in which one side forged nothing) proves
    # less than it says, and is recorded as such.
    return {
        "ok": ok,
        "exercised": all(bool(e["exercised"]) for e in eff),
        "effects": eff,
        "reasons": reasons,
        "judges": judges,
        "reported": reported,
    }


# ---------------------------------------------------------------------------
# The runner (docker compose on the devnet host)
# ---------------------------------------------------------------------------


class Devnet:
    """One compose project of the scenario devnet; ``dry_run`` prints the commands instead."""

    def __init__(
        self,
        project: str,
        kind: str,
        *,
        dry_run: bool = False,
        out: Callable[[str], None] = print,
    ) -> None:
        self.project = project
        self.kind = kind
        self.subject = SUBJECTS[kind]
        self.dry_run = dry_run
        self.say = out
        self.compose = [
            "docker",
            "compose",
            "-f",
            BASE_COMPOSE,
            "-f",
            SCENARIO_COMPOSE,
            "-p",
            project,
        ]
        self.profiles = ["--profile", self.subject, "--profile", "monitor", "--profile", "probe"]
        self.commands: list[list[str]] = []
        self._cids: dict[str, str] = {}

    def sh(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str] | None = None,
        check: bool = True,
        fake: str = "",
        merge_stderr: bool = False,
    ) -> str:
        self.commands.append(list(argv))
        if self.dry_run:
            self.say("+ " + " ".join(argv))
            return fake
        p = subprocess.run(
            list(argv),
            env={**os.environ, **env} if env else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
            text=True,
            errors="replace",
            check=False,
        )
        if check and p.returncode != 0:
            raise RuntimeError(
                f"{' '.join(argv[:6])} ...: exit {p.returncode}: {p.stderr.strip()[-500:]}"
            )
        return p.stdout

    def c(
        self, *args: str, env: Mapping[str, str] | None = None, check: bool = True, fake: str = ""
    ) -> str:
        return self.sh([*self.compose, *self.profiles, *args], env=env, check=check, fake=fake)

    def cid(self, service: str) -> str:
        if service == "subject":
            service = self.subject
        if service not in self._cids:
            cid = self.c("ps", "-aq", service, fake=f"<{service}>").strip()
            if not cid:
                raise RuntimeError(f"no container for {service}")
            self._cids[service] = cid
        return self._cids[service]

    def network(self, name: str) -> str:
        return f"{self.project}_{name}"

    def aliases(self, service: str, net: str) -> list[str]:
        if service == "subject":
            return [self.subject, "vibe-node"]
        return [service]

    def cut(self, link: str) -> None:
        service, net = LINKS[link]
        self.sh(["docker", "network", "disconnect", self.network(net), self.cid(service)])

    def heal(self, link: str) -> None:
        service, net = LINKS[link]
        alias = [x for a in self.aliases(service, net) for x in ("--alias", a)]
        self.sh(["docker", "network", "connect", *alias, self.network(net), self.cid(service)])

    def probe(self, magic: int, targets: Sequence[str]) -> dict[str, Any]:
        out = self.c(
            "run",
            "--rm",
            "-T",
            "--no-deps",
            "probe",
            "/opt/devnet/probe_tip.py",
            str(magic),
            *targets,
            check=False,
            fake='{"tips": {}}',
        )
        try:
            return json.loads(out or '{"tips": {}}')
        except ValueError:
            return {"tips": {}}

    def cat_env(self, path: str) -> str:
        return self.c(
            "run", "--rm", "-T", "--no-deps", "--entrypoint", "cat", "probe", path, fake="{}"
        )

    def running(self, service: str) -> bool:
        out = self.sh(
            ["docker", "inspect", "-f", "{{.State.Running}}", self.cid(service)],
            check=False,
            fake="true",
        )
        return out.strip() == "true"

    def argv_of(self, service: str) -> list[str]:
        out = self.sh(
            [
                "docker",
                "inspect",
                "-f",
                "{{json .Config.Entrypoint}}\n{{json .Config.Cmd}}",
                self.cid(service),
            ],
            fake="null\n[]",
        )
        words: list[str] = []
        for part in out.splitlines():
            v = json.loads(part) if part.strip() else None
            words += list(v or [])
        return words

    def logs(self, service: str, since: float, *, merge_stderr: bool = False) -> list[str]:
        out = self.sh(
            ["docker", "logs", "--since", f"{since:.3f}", self.cid(service)],
            check=False,
            merge_stderr=merge_stderr,
        )
        return out.splitlines()

    def image_id(self, service: str) -> str | None:
        out = self.sh(
            ["docker", "inspect", "-f", "{{.Image}}", self.cid(service)],
            check=False,
            fake="sha256:<id>",
        )
        return out.strip() or None


#: An argv word that would make a node forge (killcycle.sh's forge guard).
_KEY_FLAGS = ("--shelley-", "--bulk-credentials-file", "--byron-signing-key", "--byron-delegation")


def due_at(a: Action) -> float:
    """When the timeline reaches action ``a``.

    That is its earliest moment if a condition may bring it forward, else its time.
    """
    return a.earliest if a.when is not None and a.earliest is not None else a.at


def unpinned_haskell(images: Mapping[str, str | None], kind: str) -> list[str]:
    """The Haskell containers whose image is not a pinned cardano-node 11.2.4 build.

    The producers always, and the control subject: a run on any other image is
    no Haskell evidence (``vibe.tools.oracle.toolbox.PINNED_IMAGES``, either
    store's ID; ``infra/haskell-oracle/README.md``).
    """
    pinned = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    names = [*PRODUCERS, *(["subject"] if kind == "haskell" else [])]
    return [n for n in names if images.get(n) not in pinned]


def forge_guard(argv: Sequence[str]) -> list[str]:
    """The argv words that name a key: the node under test must be keyless."""
    return [w for w in argv if any(w.startswith(f) for f in _KEY_FLAGS)]


def _now() -> float:
    return time.time()


def _utc(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _tips_by_role(probe: Mapping[str, Any]) -> dict[str, Any]:
    tips = probe.get("tips") or {}
    # probe_tip.py keys each answer by host (no port).
    return {role: tips.get(target.rpartition(":")[0]) for role, target in TIPMON_TARGETS.items()}


def final_convergence(
    probe: Callable[[], Mapping[str, Any]],
    timeout_s: float,
    poll_s: float = 2.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    """Probe every node until all three report the same tip, or ``timeout_s`` passes."""
    start = clock()
    tries = 0
    last: dict[str, Any] = {}
    while True:
        tries += 1
        last = _tips_by_role(probe())
        hashes = {(t or {}).get("hash") for t in last.values()}
        if len(hashes) == 1 and None not in hashes:
            return {
                "converged": True,
                "after_s": round(clock() - start, 1),
                "probes": tries,
                "tips": last,
            }
        if clock() - start >= timeout_s:
            return {
                "converged": False,
                "after_s": round(clock() - start, 1),
                "probes": tries,
                "tips": last,
            }
        sleep(poll_s)


def run_subject(
    plan: Plan,
    kind: str,
    project: str,
    out_dir: Path,
    *,
    dry_run: bool = False,
    warmup_blocks: int = WARMUP_BLOCKS,
    say: Callable[[str], None] = print,
) -> dict[str, object]:
    """Run ``plan`` once with ``kind`` (``haskell`` control or ``vibe``) as the node under test."""
    dn = Devnet(project, kind, dry_run=dry_run, out=say)
    out_dir.mkdir(parents=True, exist_ok=True)
    events: dict[str, dict[str, float]] = {}
    result: dict[str, object] = {
        "subject": kind,
        "service": dn.subject,
        "project_suffix": project.rsplit("-", 1)[-1],
    }
    snap_stop = threading.Event()
    snapper: threading.Thread | None = None
    try:
        dn.c("build", "devnet-init")
        if kind == "vibe":
            dn.c("build", "vibe-relay")
        dn.c("run", "--rm", "-T", "devnet-init")
        dn.c("up", "-d", "--no-deps", *PRODUCERS)
        devnet = json.loads(dn.cat_env("/env/devnet.json") or "{}")
        magic = int(devnet.get("testnet_magic", 42))
        genesis_text = dn.cat_env("/env/shelley-genesis.json")
        (out_dir / "shelley-genesis.json").write_text(genesis_text)
        horizon: tipmon.Horizon | None = None
        risks = []
        if not dry_run:
            g = json.loads(genesis_text)
            horizon = tipmon.Horizon.from_genesis(g)
            k = int(g["securityParam"])
            f = Fraction(str(g["activeSlotsCoeff"]))
            sl = Fraction(str(g["slotLength"]))
            for a, b in plan.partitions:
                risks.append(
                    {
                        "partition": [a, b],
                        **partition_risk(plan.at(b) - plan.at(a), k, f, sl, Fraction(1, 3)),
                    }
                )
            result["genesis"] = {
                "k": k,
                "f": str(f),
                "slot_length_s": str(sl),
                "epoch_length": g.get("epochLength"),
            }
        result["partition_risk"] = risks
        # Warm-up: both producers past warmup_blocks (as killcycle.sh's WARMUP_BLOCKS).
        deadline = _now() + 900
        prod_targets = [TIPMON_TARGETS[p] for p in PRODUCERS]
        while not dry_run:
            tips = (dn.probe(magic, prod_targets).get("tips") or {}).values()
            if (
                all((t or {}).get("block_no", -1) >= warmup_blocks for t in tips)
                and len(tips) == 2
            ):
                break
            if _now() > deadline:
                raise RuntimeError("the producers did not reach the warm-up block in 900 s")
            time.sleep(3)
        dn.c("up", "--no-start", "--no-deps", dn.subject)
        keys = forge_guard(dn.argv_of("subject"))
        if keys:
            raise RuntimeError(f"forge guard: the node under test's argv names keys {keys}")
        images = {
            "subject": dn.image_id("subject"),
            "haskell-node-1": dn.image_id("haskell-node-1"),
            "haskell-node-2": dn.image_id("haskell-node-2"),
        }
        result["images"] = images
        unpinned = [] if dry_run else unpinned_haskell(images, kind)
        if unpinned:
            raise RuntimeError(f"image pin: {unpinned} not a pinned Haskell 11.2.4 image")
        env = {
            "TIPMON_NODES": tipmon_nodes_env(kind),
            "TIPMON_DURATION": str(int(plan.duration_s + 60)),
            "TIPMON_ARGS": "--haskell-control" if kind == "haskell" else "",
            "DEVNET_MAGIC": str(magic),
        }
        dn.c("up", "-d", "--no-deps", "tipmon", env=env)
        tm = dn.cid("tipmon")

        def snapshot() -> None:
            dn.sh(["docker", "cp", f"{tm}:/out/.", str(out_dir)], check=False)

        if not dry_run:

            def loop() -> None:
                while not snap_stop.wait(60):
                    snapshot()

            snapper = threading.Thread(target=loop, daemon=True)
            snapper.start()
        t0 = _now()
        events["begin"] = {"call": t0, "done": t0}
        say(f"scenario {plan.scenario} seed {plan.seed} ({kind}): begin {_utc(t0)}")
        for a in plan.actions:
            wait = t0 + due_at(a) - _now()
            if wait > 0 and not dry_run:
                time.sleep(wait)
            early = None
            polls = unreadable = 0
            if a.when is not None and a.earliest is not None and not dry_run:
                early = False
                live = out_dir / "live-samples.jsonl"
                while _now() < t0 + a.at:
                    polls += 1
                    # docker cp, as the snapshots: the short slot's docker allows it.
                    dn.sh(["docker", "cp", f"{tm}:/out/samples.jsonl", str(live)], check=False)
                    try:
                        lines = live.read_text().splitlines()
                        # The monitor may be writing the last line.
                        rounds_now = tipmon.read_rounds(lines[:-1] if lines else [])
                    except (OSError, ValueError, KeyError):
                        rounds_now = []
                    if not rounds_now:
                        unreadable += 1
                    elif producers_forked(rounds_now):
                        early = True
                        break
                    time.sleep(1.0)
            call = _now()
            if a.op in ("start", "restart"):
                dn.sh(["docker", "start", dn.cid("subject")])
            elif a.op == "stop":
                if a.signal == "KILL":
                    dn.sh(["docker", "kill", "--signal", "KILL", dn.cid("subject")])
                else:
                    dn.sh(["docker", "stop", "-t", str(STOP_TIMEOUT_S), dn.cid("subject")])
            elif a.op == "cut":
                for link in a.links:
                    dn.cut(link)
            elif a.op == "heal":
                for link in a.links:
                    dn.heal(link)
            events[a.label] = {"call": call, "done": _now()}
            if early is not None:
                events[a.label].update(early=float(early), polls=polls, unreadable=unreadable)
            say(
                f"  {a.label} ({a.op}{' ' + a.signal if a.signal else ''}{' ' + ','.join(a.links) if a.links else ''}) at +{call - t0:.1f} s"
            )
        wait = t0 + plan.duration_s - _now()
        if wait > 0 and not dry_run:
            time.sleep(wait)
        events["end"] = {"call": _now(), "done": _now()}
        all_targets = [TIPMON_TARGETS[r] for r in ("haskell-node-1", "haskell-node-2", "subject")]
        final = (
            final_convergence(lambda: dn.probe(magic, all_targets), FINAL_TIMEOUT_S)
            if not dry_run
            else {"converged": True, "after_s": 0.0, "probes": 0, "tips": {}}
        )
        running = dn.running("subject")
        dn.sh(["docker", "stop", "-t", "20", tm], check=False)
        snap_stop.set()
        snapshot()
        since = t0 - 30
        hlogs = {p: dn.logs(p, since) for p in PRODUCERS}
        if kind == "haskell":
            hlogs[dn.subject] = dn.logs("subject", since)
            slog = None
        else:
            slog = dn.logs("subject", since, merge_stderr=True)
        rounds: list[tipmon.Round] = []
        samples = out_dir / "samples.jsonl"
        if samples.exists():
            rounds = tipmon.read_rounds(samples.read_text().splitlines())
        verdict = judge_run(
            plan,
            kind,
            rounds,
            events,
            horizon=horizon,
            haskell_logs=hlogs,
            subject_log=slog,
            final=final,
            subject_running=running,
        )
        result["events"] = {
            k: {"call": round(v["call"] - t0, 3), "done": round(v["done"] - t0, 3)}
            | (
                {
                    "early": bool(v["early"]),
                    "polls": int(v["polls"]),
                    "unreadable": int(v["unreadable"]),
                }
                if "early" in v
                else {}
            )
            for k, v in events.items()
        }
        result["started_utc"] = _utc(t0)
        result["t0"] = round(t0, 3)
        result["rounds"] = len(rounds)
        result.update(verdict)
    except Exception as exc:  # noqa: BLE001 - the report records any failure, then the run fails
        result["ok"] = False
        result.setdefault("reasons", [])
        result["reasons"] = [*result["reasons"], f"harness: {type(exc).__name__}: {exc}"]  # type: ignore[misc]
        say(f"scenario {plan.scenario} ({kind}): harness error: {exc}")
    finally:
        snap_stop.set()
        if snapper is not None:
            snapper.join(timeout=5)
        log = dn.c("logs", "--no-color", "--timestamps", check=False)
        if not dry_run:
            (out_dir / "compose.log").write_text(log)
        dn.c("down", "-v", "--remove-orphans", check=False)
    return result


def control_counts(control: Mapping[str, object] | None) -> bool:
    """Does a control run make the scenario fair: it passed, and every
    disruption had its effect (``exercised``)?
    """
    return control is not None and bool(control.get("ok")) and bool(control.get("exercised"))


def report_passes(report: Mapping[str, Any]) -> bool:
    """A scenario report's pass: what the CLI's exit status and ScenarioReport say.

    Every requested run passed; a control run also exercised every planned
    disruption (an unexercised control is no evidence); and a vibe run counts
    only beside such a control of the same plan (``vibe_counts``), so a vibe
    pass alone, or beside a control that did nothing, is not a pass.
    """
    runs = report.get("runs") or {}
    if not runs or not all(bool(r.get("ok")) for r in runs.values()):
        return False
    if "haskell" in runs and not control_counts(runs["haskell"]):
        return False
    return "vibe" not in runs or report.get("vibe_counts") is True


def run_scenario(
    plan: Plan,
    subjects: Sequence[str],
    project: str,
    out_dir: Path,
    *,
    dry_run: bool = False,
    warmup_blocks: int = WARMUP_BLOCKS,
    say: Callable[[str], None] = print,
) -> dict[str, object]:
    """The control first (if asked), then vibe; each on a fresh devnet of its own sub-project."""
    runs: dict[str, dict[str, object]] = {}
    for kind in subjects:
        suffix = "h" if kind == "haskell" else "v"
        runs[kind] = run_subject(
            plan,
            kind,
            f"{project}-{suffix}",
            out_dir / kind,
            dry_run=dry_run,
            warmup_blocks=warmup_blocks,
            say=say,
        )
    control = runs.get("haskell")
    vibe = runs.get("vibe")
    report: dict[str, object] = {
        "tool": "vibe.tools.oracle.scenarios",
        "format": REPORT_FORMAT,
        "scenario": plan.scenario,
        "seed": plan.seed,
        "plan": plan.to_dict(),
        "runs": runs,
        "control_ok": None if control is None else bool(control.get("ok")),
        "vibe_ok": None if vibe is None else bool(vibe.get("ok")),
        # A vibe result counts only beside a passing control of the same plan
        # whose disruptions did something.
        "vibe_counts": None if vibe is None else control_counts(control),
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return report


def to_scenario_report(report: Mapping[str, Any], artifacts: Sequence[str] = ()) -> ScenarioReport:
    """The report as :class:`vibe.tools.oracle.types.ScenarioReport` (passed: every requested run ok)."""
    runs = report.get("runs") or {}
    passed = report_passes(report)
    details = "; ".join(
        f"{k}: {'ok' if r.get('ok') else 'FAIL ' + ' | '.join(r.get('reasons') or [])}"
        for k, r in runs.items()
    )
    return ScenarioReport(str(report.get("scenario")), passed, details, tuple(artifacts))


def compact(report: Mapping[str, Any]) -> dict[str, object]:
    """The report without the per-window tip-monitor detail: what the console prints."""
    runs = {}
    for k, r in (report.get("runs") or {}).items():
        j = r.get("judges") or {}
        tips = j.get("tips") or {}
        runs[k] = {
            "ok": r.get("ok"),
            "reasons": r.get("reasons"),
            "rounds": r.get("rounds"),
            "events": r.get("events"),
            "images": r.get("images"),
            "genesis": r.get("genesis"),
            "partition_risk": r.get("partition_risk"),
            "windows": [
                {
                    "since": round(w["since"] - (r.get("t0") or 0), 1) if "since" in w else None,
                    "until": round(w["until"] - (r.get("t0") or 0), 1) if "until" in w else None,
                    "ok": (w.get("verdict") or {}).get("ok"),
                    "watchdog": w.get("watchdog"),
                    "window_classes": w.get("window_classes"),
                    "forks": w.get("forks"),
                }
                for w in tips.get("windows") or []
            ],
            "settle": (j.get("settle") or {}).get("rows"),
            "bridge": [
                {x: b.get(x) for x in ("ok", "longest_apart_s", "rounds", "agreed", "forks")}
                for b in ((j.get("bridge") or {}).get("rows") or [])
            ],
            "logs": {
                n: {
                    "hard": d.get("hard"),
                    "warning_or_above": d.get("warning_or_above"),
                    "records": d.get("records"),
                }
                for n, d in ((j.get("logs") or {}).get("nodes") or {}).items()
            },
            "converged": {
                x: (j.get("converged") or {}).get(x) for x in ("ok", "after_s", "probes")
            },
            "exercised": r.get("exercised"),
            "effects": r.get("effects"),
            "reported": r.get("reported"),
        }
    return {
        k: report.get(k)
        for k in (
            "tool",
            "format",
            "scenario",
            "seed",
            "plan",
            "control_ok",
            "vibe_ok",
            "vibe_counts",
        )
    } | {"runs": runs}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _cmd_list(_a: argparse.Namespace) -> int:
    for s in SCENARIOS.values():
        print(f"{s.name:20s} {s.summary}")
    return 0


def _cmd_plan(a: argparse.Namespace) -> int:
    print(
        json.dumps(make_plan(a.scenario, a.seed, a.duration).to_dict(), indent=2, sort_keys=True)
    )
    return 0


def _new_seed() -> int:
    return random.SystemRandom().randrange(1, 2**31)


def _cmd_run(a: argparse.Namespace) -> int:
    seed = a.seed if a.seed is not None else _new_seed()
    plan = make_plan(a.scenario, seed, a.duration)
    subjects = {"both": ["haskell", "vibe"], "haskell": ["haskell"], "vibe": ["vibe"]}[a.subject]
    project = os.environ.get("PROJECT", "vibe-devnet-dryrun" if a.dry_run else "")
    log_dir = os.environ.get("DEVNET_LOG_DIR", "")
    if not a.dry_run and (not project or not log_dir):
        raise SystemExit("run through infra/devnet/devnet-run (PROJECT and DEVNET_LOG_DIR)")
    out_dir = (
        Path(a.out)
        if a.out
        else Path(log_dir or ".") / f"{project}.scenario-{plan.scenario}-{seed}"
    )
    print(f"scenario {plan.scenario} seed {seed}: {json.dumps(plan.to_dict(), sort_keys=True)}")

    def on_term(signum: int, _frame: object) -> None:
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, on_term)
    if a.dry_run:
        out_dir = (
            Path(a.out) if a.out else Path(os.environ.get("TMPDIR", "/tmp")) / "scenario-dry-run"
        )
    report = run_scenario(
        plan, subjects, project, out_dir, dry_run=a.dry_run, warmup_blocks=a.warmup_blocks
    )
    print("SCENARIO-REPORT " + json.dumps(compact(report), sort_keys=True))
    if report_passes(report):
        return 0
    if all(bool(r.get("ok")) for r in report["runs"].values()):  # type: ignore[union-attr]
        print("scenario: every run ok, but no passing, exercised control backs it: not a pass")
    return 1


def _cmd_judge(a: argparse.Namespace) -> int:
    """Re-judge a recorded run: samples.jsonl and the events of report.json."""
    report = json.loads(Path(a.report).read_text())
    plan = Plan.from_dict(report["plan"])
    run = report["runs"][a.subject]
    rounds = tipmon.read_rounds(Path(a.samples).read_text().splitlines())
    t0 = float(run["t0"]) if a.t0 is None else a.t0
    events = {
        k: {"call": v["call"] + t0, "done": v["done"] + t0} for k, v in run["events"].items()
    }
    horizon = tipmon.load_horizon(Path(a.genesis)) if a.genesis else None
    # The live-only judges (the final probe, the subject's state, the traces)
    # are taken from the recorded run as they were.
    recorded = run.get("judges") or {}
    running = (recorded.get("subject_running") or {}).get("ok")
    v = judge_run(
        plan,
        a.subject,
        rounds,
        events,
        horizon=horizon,
        final=recorded.get("converged"),
        subject_running=running,
    )
    if "logs" in recorded:
        v["judges"]["logs"] = recorded["logs"]  # type: ignore[index]
        if not recorded["logs"].get("ok"):
            v["ok"] = False
            v["reasons"] = [*v["reasons"], *recorded["logs"].get("reasons", [])]  # type: ignore[misc]
    # A recorded run without a live-only judge cannot be re-judged as passing.
    absent = [j for j in ("logs", "converged", "subject_running") if j not in recorded]
    if absent:
        v["ok"] = False
        v["reasons"] = [*v["reasons"], f"judge: the recorded run has no {', '.join(absent)}"]  # type: ignore[misc]
    print(json.dumps(v, indent=2, sort_keys=True, default=str))
    return 0 if v["ok"] else 1


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="python3 -m vibe.tools.oracle.scenarios", description=__doc__.split("\n")[0]
    )
    sub = p.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("list", help="the scenarios")
    q.set_defaults(func=_cmd_list)
    q = sub.add_parser("plan", help="print a scenario's plan for a seed (no docker)")
    q.add_argument("scenario", choices=sorted(SCENARIOS))
    q.add_argument("--seed", type=int, required=True)
    q.add_argument(
        "--duration",
        type=float,
        help="relay-steady: seconds; relay-late-join: seconds after the join",
    )
    q.set_defaults(func=_cmd_plan)
    q = sub.add_parser("run", help="run a scenario on the devnet (inside devnet-run)")
    q.add_argument("scenario", choices=sorted(SCENARIOS))
    q.add_argument("--seed", type=int, help="default: a new random seed (printed and recorded)")
    q.add_argument("--subject", choices=("both", "haskell", "vibe"), default="both")
    q.add_argument("--duration", type=float)
    q.add_argument("--warmup-blocks", type=int, default=WARMUP_BLOCKS)
    q.add_argument(
        "--out", help="output directory (default $DEVNET_LOG_DIR/$PROJECT.scenario-NAME-SEED)"
    )
    q.add_argument(
        "--dry-run", action="store_true", help="print the plan and the commands, run nothing"
    )
    q.set_defaults(func=_cmd_run)
    q = sub.add_parser("judge", help="re-judge a recorded run")
    q.add_argument("--report", required=True)
    q.add_argument("--samples", required=True)
    q.add_argument("--subject", choices=("haskell", "vibe"), required=True)
    q.add_argument("--genesis")
    q.add_argument(
        "--t0", type=float, help="epoch seconds of the timeline's begin (default: the run's t0)"
    )
    q.set_defaults(func=_cmd_judge)
    a = p.parse_args(argv)
    return int(a.func(a))


if __name__ == "__main__":
    sys.exit(main())
