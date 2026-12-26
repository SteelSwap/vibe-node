"""The m7.0.12 devnet scenario layer (vibe.tools.oracle.scenarios), Docker-free.

Plans are seeded and reproducible; the judges are pure functions of the
tip monitor's recorded rounds, the run's events and the Haskell nodes'
traces, so every verdict rule is pinned here on synthetic rounds built the
way the follower pool writes them (``format`` 2). The runner itself is
exercised with ``dry_run`` (the docker commands it would issue), and the
compose override is checked against the base devnet file.
"""

from __future__ import annotations

import hashlib
import json
import math
from fractions import Fraction
from pathlib import Path

import pytest
import yaml

from vibe.tools.oracle import scenarios as sc
from vibe.tools.oracle.tipmon import GENESIS_TIP, NodeSample, Round, Tip

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
T0 = 1_000_000.0
H1, H2 = sc.PRODUCERS


class Blk:
    def __init__(self, block: int, slot: int, prev: Blk | None, fork: str = "a") -> None:
        self.block, self.slot, self.prev = block, slot, prev
        self.hash = "0x" + hashlib.sha256(f"{fork}/{block}/{slot}".encode()).hexdigest()

    @property
    def row(self) -> tuple[str, int, int, str | None]:
        return (self.hash, self.slot, self.block, None if self.prev is None else self.prev.hash)

    @property
    def tip(self) -> Tip:
        return Tip(self.slot, self.block, self.hash)


def chain(n: int, start: Blk | None = None, fork: str = "a", step: int = 10) -> list[Blk]:
    out, prev = [], start
    for _ in range(n):
        b = Blk(
            1 if prev is None else prev.block + 1,
            5 if prev is None else prev.slot + step,
            prev,
            fork,
        )
        out.append(b)
        prev = b
    return out


DOWN = NodeSample(None, "unreachable", "connection refused")


class Rounds:
    """One round a second from T0; each head's new headers are published once."""

    def __init__(self) -> None:
        self.rounds: list[Round] = []
        self.published: set[str] = set()

    def add(self, heads: dict[str, Blk | NodeSample | None]) -> None:
        samples, headers = {}, []
        for name, h in heads.items():
            if isinstance(h, NodeSample):
                samples[name] = h
                continue
            b, rows = h, []
            while b is not None and b.hash not in self.published:
                rows.append(b.row)
                self.published.add(b.hash)
                b = b.prev
            headers.extend(rows[::-1])
            samples[name] = NodeSample(GENESIS_TIP if h is None else h.tip)
        ts = T0 + len(self.rounds)
        self.rounds.append(Round(len(self.rounds), ts, samples, False, 2, tuple(headers)))


def ev(**labels: float) -> dict[str, dict[str, float]]:
    """Events at T0 + seconds (call = done)."""
    return {k.replace("_", "-"): {"call": T0 + v, "done": T0 + v} for k, v in labels.items()}


def steady_rounds(n: int, subject: str, *, subject_heads=None) -> Rounds:
    """Everyone on one chain advancing a block every 3 s; ``subject_heads(i, blk)`` overrides."""
    c = chain(n // 3 + 2)
    r = Rounds()
    for i in range(n):
        b = c[i // 3]
        s = b if subject_heads is None else subject_heads(i, b)
        r.add({H1: b, H2: b, subject: s})
    return r


# -- plans -------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(sc.SCENARIOS))
def test_a_seed_gives_the_same_plan_and_another_seed_another(name):
    a = sc.make_plan(name, 7).to_dict()
    assert a == sc.make_plan(name, 7).to_dict()
    assert json.dumps(a, sort_keys=True) == json.dumps(
        sc.make_plan(name, 7).to_dict(), sort_keys=True
    )
    if name != "relay-steady":  # the only plan with nothing drawn
        assert any(sc.make_plan(name, s).to_dict() != a for s in range(8, 20))


def test_the_generator_is_a_string_seed_so_runs_agree_across_interpreters():
    # random.Random(str) hashes with SHA-512 (seed version 2), never hash():
    # the first draw of the late-join plan for seed 7 is fixed.
    assert sc.make_plan("relay-late-join", 7).params["late_s"] == 177.1
    assert sc.make_plan("relay-bridge", 7).params == {"at_s": 66.3, "bridge_s": 180.0}


@pytest.mark.parametrize("seed", range(40))
def test_plans_stay_inside_their_ranges(seed):
    p = sc.make_plan("relay-late-join", seed)
    assert 60 <= p.params["late_s"] <= 180 and p.duration_s == p.params["late_s"] + 240
    p = sc.make_plan("relay-restart", seed)
    stops = [a for a in p.actions if a.op == "stop"]
    assert len(stops) == 3 and {a.signal for a in stops} <= {"TERM", "KILL"}
    for r in p.params["restarts"]:
        assert 2 <= r["down_s"] <= 15
    p = sc.make_plan("relay-isolate", seed)
    assert 20 <= p.params["cut_s"] <= 40  # under the 60 s stall watchdog
    p = sc.make_plan("relay-bridge", seed)
    assert 120 <= p.params["bridge_s"] <= 180
    p = sc.make_plan("producer-partition", seed)
    assert 15 <= p.params["max_s"] <= 25 and p.params["min_s"] == 5
    heal = p.actions[-1]
    assert heal.when == "producers-forked" and heal.earliest == round(p.params["at_s"] + 5, 1)
    for name in sc.SCENARIOS:
        p = sc.make_plan(name, seed)
        # Every plan fits the short slot (900 s) with the set-up and the end.
        assert p.duration_s <= 600


def test_the_steady_duration_is_an_argument_for_the_long_c1_form():
    assert sc.make_plan("relay-steady", 1, 21600).duration_s == 21600
    assert sc.make_plan("relay-steady", 1).duration_s == 300


def test_a_plan_round_trips_through_its_dict():
    for name in sc.SCENARIOS:
        p = sc.make_plan(name, 3)
        assert sc.Plan.from_dict(json.loads(json.dumps(p.to_dict()))).to_dict() == p.to_dict()


def test_bad_plans_are_refused():
    with pytest.raises(ValueError, match="unknown scenario"):
        sc.make_plan("nope", 1)
    with pytest.raises(ValueError, match="needs links"):
        sc.Action(1, "cut", "x", links=("h9-h9",))
    with pytest.raises(ValueError, match="signal"):
        sc.Action(1, "stop", "x")
    start = sc.Action(0, "start", "start")
    with pytest.raises(ValueError, match="no settle"):
        sc.Plan("p", 1, 10, (start,), outages=(("begin", "start"),))
    with pytest.raises(ValueError, match="exactly one start"):
        sc.Plan("p", 1, 10, ())
    with pytest.raises(ValueError, match="out of order"):
        sc.Plan("p", 1, 10, (start, sc.Action(20, "restart", "r")))


def test_an_early_action_needs_its_condition_and_bounds():
    with pytest.raises(ValueError, match="go together"):
        sc.Action(9, "heal", "h", links=("h1-h2",), when="producers-forked")
    with pytest.raises(ValueError, match="earliest <= at"):
        sc.Action(9, "heal", "h", links=("h1-h2",), earliest=10, when="producers-forked")
    with pytest.raises(ValueError, match="earliest <= at"):
        sc.Action(9, "heal", "h", links=("h1-h2",), earliest=5, when="sunrise")


def test_fork_state_finds_two_forks_and_their_depths():
    base = chain(4)
    a = chain(2, base[-1], "a")
    b = chain(1, base[-1], "b", 11)
    r = Rounds()
    r.add({H1: base[-1], H2: base[-1]})
    assert sc.fork_state(r.rounds, H1, H2) == {
        "known": True,
        "forked": False,
        "depth": {H1: 0, H2: 0},
        "blocks": {H1: 4, H2: 4},
    }
    assert not sc.producers_forked(r.rounds)
    r.add({H1: a[0], H2: base[-1]})  # one side ahead: not a fork
    assert sc.fork_state(r.rounds, H1, H2)["forked"] is False
    r.add({H1: a[1], H2: b[0]})
    st = sc.fork_state(r.rounds, H1, H2)
    assert st["forked"] is True and st["depth"] == {H1: 2, H2: 1}
    assert sc.producers_forked(r.rounds)
    # As of an earlier moment the producers were still together.
    assert sc.fork_state(r.rounds, H1, H2, until=T0 + 1)["forked"] is False
    # A head whose headers never arrived is unknown, never "not forked".
    lost = Blk(9, 500, None, "lost")
    odd = Round(9, T0 + 9, {H1: NodeSample(a[1].tip), H2: NodeSample(lost.tip)}, False, 2, ())
    assert sc.fork_state([*r.rounds, odd], H1, H2) == {"known": False}


def test_effects_say_whether_each_disruption_did_its_job():
    p = sc.make_plan("producer-partition", 1)
    at, heal = p.params["at_s"], p.params["at_s"] + 10
    base = chain(30)
    side_a = chain(3, base[int(at) // 3], "a", 13)
    side_b = chain(2, base[int(at) // 3], "b", 17)
    r = Rounds()
    for i in range(int(heal) + 30):
        if i < at:
            hh = (base[i // 3], base[i // 3])
        elif i < heal:
            hh = (side_a[min(2, int(i - at) // 4)], side_b[min(1, int(i - at) // 5)])
        else:
            hh = (side_a[2], side_a[2])
        r.add({H1: hh[0], H2: hh[1], "vibe-relay": hh[0]})
    e = sc.effects(p, "vibe", r.rounds, ev(begin=0, start=0, partition=at, heal=heal))
    assert e[0]["kind"] == "partition" and e[0]["exercised"] is True
    assert e[0]["depth"] == {H1: 3, H2: 2}
    # A partition in which one side forged nothing did not exercise a fork.
    r2 = steady_rounds(int(heal) + 30, "vibe-relay")
    e2 = sc.effects(p, "vibe", r2.rounds, ev(begin=0, start=0, partition=at, heal=heal))
    assert e2[0]["exercised"] is False


def test_partition_risk_is_the_poisson_tail_of_both_sides():
    r = sc.partition_risk(15, 5, Fraction(1, 20), Fraction(1, 10), Fraction(1, 3))
    phi = 1 - (1 - 0.05) ** (1 / 3)
    lam = 150 * phi
    tail = 1 - sum(math.exp(-lam) * lam**i / math.factorial(i) for i in range(6))
    assert r["mean_blocks_per_side"] == round(lam, 3)
    assert r["p_both_over_k"] == pytest.approx(tail**2)
    # A 15 s partition on the default devnet (k = 5, f = 0.05,
    # 0.1 s slots) cannot fork for good more than about once in 500 runs.
    assert r["p_both_over_k"] < 0.0025


# -- judges ------------------------------------------------------------------


def test_settle_is_the_first_round_with_one_head_on_every_node():
    c = chain(5)
    r = Rounds()
    r.add({H1: c[1], H2: c[1], "s": None})
    r.add({H1: c[2], H2: c[1], "s": c[0]})
    r.add({H1: c[2], H2: c[2], "s": c[2]})
    names = [H1, H2, "s"]
    assert sc.settle_time(r.rounds, T0, names, 60) == 2.0
    assert sc.settle_time(r.rounds, T0 + 2, names, 60) == 0.0
    assert sc.settle_time(r.rounds, T0, names, 1.5) is None
    # Genesis on every node is not a meeting.
    g = Rounds()
    g.add({H1: None, H2: None, "s": None})
    assert sc.settle_time(g.rounds, T0, names, 60) is None


def test_judged_windows_cut_out_each_outage_and_the_settle_after_it():
    p = sc.Plan(
        "p",
        1,
        100,
        (
            sc.Action(0, "start", "start"),
            sc.Action(30, "stop", "stop-1", signal="KILL"),
            sc.Action(40, "restart", "restart-1"),
        ),
        outages=(("begin", "start"), ("stop-1", "restart-1")),
        settles=("start", "restart-1"),
    )
    events = ev(begin=0, start=1, stop_1=30, restart_1=41)
    events["stop-1"]["done"] = T0 + 32  # a stop takes effect at its call
    w = sc.judged_windows(p, events, {"start": 4.0, "restart-1": 6.0}, T0 + 100)
    assert w == [(T0 + 5, T0 + 29.5), (T0 + 47, T0 + 100)]
    # A settle that never came: the window resumes at the bound (and the settle judge fails).
    w = sc.judged_windows(p, events, {"start": 4.0, "restart-1": None}, T0 + 100)
    assert w == [(T0 + 5, T0 + 29.5)]


def test_a_conditional_action_is_due_at_its_earliest_moment():
    # The live run polls the condition from `earliest`; it waited until `at`
    # (the limit) before, so the seed-7 partitions healed at their limit.
    p = sc.make_plan("producer-partition", 7)
    acts = {a.label: a for a in p.actions}
    heal = acts["heal"]
    assert sc.due_at(heal) == heal.earliest < heal.at
    assert sc.due_at(acts["partition"]) == acts["partition"].at


def test_the_watchdog_is_off_only_from_an_isolation_until_every_node_met_again():
    w = sc.split_watchdog([(0, 100), (110, 200)], [(40, 70)])
    assert w == [(0, 40, True), (40, 70, False), (70, 100, True), (110, 200, True)]
    assert sc.split_watchdog([(0, 100)], [(90, 130)]) == [(0, 90, True), (90, 100, False)]
    assert sc.split_watchdog([(0, 100)], []) == [(0, 100, True)]


def test_an_isolated_subject_trips_no_watchdog_but_a_stall_elsewhere_does():
    # Stall timeout max(60, 2 * horizon): a 0.1 s slot, k = 5, f = 0.05 genesis.
    from vibe.tools.oracle.tipmon import Horizon

    hz = Horizon.from_genesis(
        {
            "securityParam": 5,
            "activeSlotsCoeff": 0.05,
            "slotLength": 0.1,
            "systemStart": "1970-01-12T13:46:40Z",  # T0
        }
    )
    p = sc.make_plan("relay-isolate", 1)
    cut, rejoin = 60.0, 140.0  # 80 s cut off: past the 60 s stall timeout
    n = 220

    def frozen(i, b):
        return frozen.last if cut <= i < rejoin + 2 else setattr(frozen, "last", b) or b

    frozen.last = None
    r = steady_rounds(n, "vibe-relay", subject_heads=frozen)
    events = ev(begin=0, start=0, isolate=cut, rejoin=rejoin, end=n - 5)
    v = sc.judge_run(
        p,
        "vibe",
        r.rounds,
        events,
        horizon=hz,
        haskell_logs=_logs(),
        final=_final(),
        subject_running=True,
    )
    assert v["ok"], v["reasons"]
    assert [w["watchdog"] for w in v["judges"]["tips"]["windows"]] == [True, False, True]
    assert v["effects"][0]["exercised"] and v["effects"][0]["subject_lag_blocks"] > 0
    # Without the isolation in the plan the same rounds are a stall.
    q = sc.make_plan("relay-steady", 1, n)
    v = sc.judge_run(
        q,
        "vibe",
        r.rounds,
        events,
        horizon=hz,
        haskell_logs=_logs(),
        final=_final(),
        subject_running=True,
    )
    assert any("watchdog" in x for x in v["reasons"])


def test_judge_logs_counts_warnings_and_fails_on_a_hard_namespace():
    ok_lines = [
        json.dumps(
            {"at": "x", "ns": "ChainDB.AddBlockEvent.AddedToCurrentChain", "sev": "Notice"}
        ),
        json.dumps({"at": "x", "ns": "Net.ConnectionManager.Remote.ConnectError", "sev": "Info"}),
        json.dumps({"at": "x", "ns": "Net.InboundGovernor.Remote.x", "sev": "Warning"}),
        "not json",
    ]
    j = sc.judge_logs({H1: ok_lines})
    assert j["ok"] and j["nodes"][H1]["warning_or_above"] == {
        "Warning Net.InboundGovernor.Remote.x": 1
    }
    assert j["nodes"][H1]["unparsed_lines"] == 1
    bad = [
        *ok_lines,
        json.dumps(
            {
                "ns": "ChainSync.Client.Exception",
                "sev": "Warning",
                "data": {"kind": "InvalidIntersection"},
            }
        ),
        json.dumps(
            {"ns": "ChainDB.AddBlockEvent.AddBlockValidation.InvalidBlock", "sev": "Error"}
        ),
    ]
    j = sc.judge_logs({H1: ok_lines, H2: bad})
    assert not j["ok"]
    assert j["nodes"][H2]["hard"] == {
        "ChainDB.AddBlockEvent.AddBlockValidation.InvalidBlock": 1,
        "ChainSync.Client.Exception": 1,
    }
    # A node with no trace record at all fails closed (wrong stream, empty log).
    assert not sc.judge_logs({H1: ok_lines, H2: []})["ok"]


def test_the_bridge_holds_while_the_producers_stay_on_one_chain():
    r = steady_rounds(60, "vibe-relay")
    j = sc.judge_bridge(r.rounds, T0 + 5, T0 + 55, 30)
    assert j["ok"] and j["longest_apart_s"] == 0 and j["rounds"] == 51


def test_a_broken_bridge_leaves_the_producers_on_two_forks():
    base = chain(3)
    a = chain(20, base[-1], "a", 30)
    b = chain(20, base[-1], "b", 31)
    r = Rounds()
    for i in range(60):
        r.add({H1: a[i // 3], H2: b[i // 3], "vibe-relay": a[i // 3]})
    j = sc.judge_bridge(r.rounds, T0, T0 + 59, 30)
    assert not j["ok"] and j["longest_apart_s"] > 30
    assert any("apart" in x for x in j["reasons"])


def _final(ok: bool = True) -> dict:
    return {"converged": ok, "after_s": 1.0, "probes": 1, "tips": {}}


def _logs():
    line = json.dumps({"ns": "ChainDB.AddBlockEvent.AddedToCurrentChain", "sev": "Notice"})
    return {H1: [line], H2: [line]}


def test_a_steady_vibe_run_on_the_haskell_chain_passes():
    p = sc.make_plan("relay-steady", 1, 60)
    r = steady_rounds(70, "vibe-relay")
    v = sc.judge_run(
        p,
        "vibe",
        r.rounds,
        ev(begin=0, start=0, end=65),
        haskell_logs=_logs(),
        final=_final(),
        subject_running=True,
    )
    assert v["ok"], v["reasons"]
    assert v["judges"]["settle"]["rows"][0]["settle_s"] == 0.0
    assert v["reported"]["subject"]["vibe-relay"]["head_moves"]["advance"] > 0


def test_the_control_run_is_judged_as_a_haskell_only_control():
    p = sc.make_plan("relay-steady", 1, 60)
    r = steady_rounds(70, "haskell-subject")
    v = sc.judge_run(
        p,
        "haskell",
        r.rounds,
        ev(begin=0, start=0, end=65),
        haskell_logs=_logs(),
        final=_final(),
        subject_running=True,
    )
    assert v["ok"], v["reasons"]
    w = v["judges"]["tips"]["windows"][0]
    assert w["verdict"]["run"] == "haskell-control"


def test_a_vibe_fork_that_outgrows_the_window_fails_the_tip_judge():
    # 300 slots a block: the Haskell chain grows past 2160 slots above the
    # fork point within the run, while vibe stays on a fork of its own.
    p = sc.make_plan("relay-steady", 1, 60)
    c = chain(30, None, "a", 300)
    junk = chain(30, c[5], "junk", 301)
    r = Rounds()
    for i in range(70):
        b = c[i // 3]
        r.add({H1: b, H2: b, "vibe-relay": b if i < 18 else junk[(i - 18) // 3]})
    v = sc.judge_run(
        p,
        "vibe",
        r.rounds,
        ev(begin=0, start=0, end=65),
        haskell_logs=_logs(),
        final=_final(),
        subject_running=True,
    )
    assert not v["ok"]
    assert any(x.startswith("window") for x in v["reasons"])
    w = v["judges"]["tips"]["windows"][0]["window_classes"]["vibe"]
    assert w["failures"] and w["agreed"] < w["rounds"]


def test_a_planned_outage_is_not_judged_but_an_unplanned_one_is():
    p = sc.Plan(
        "relay-restart",
        1,
        60,
        (
            sc.Action(0, "start", "start"),
            sc.Action(20, "stop", "stop-1", signal="KILL"),
            sc.Action(30, "restart", "restart-1"),
        ),
        outages=(("begin", "start"), ("stop-1", "restart-1")),
        settles=("start", "restart-1"),
    )
    events = ev(begin=0, start=0, stop_1=20, restart_1=30, end=65)

    def planned(i, b):
        return DOWN if 20 <= i < 33 else b  # down 20-33 s: back 3 s after the restart

    r = steady_rounds(70, "vibe-relay", subject_heads=planned)
    v = sc.judge_run(
        p, "vibe", r.rounds, events, haskell_logs=_logs(), final=_final(), subject_running=True
    )
    assert v["ok"], v["reasons"]
    assert [x["settle_s"] for x in v["judges"]["settle"]["rows"]] == [0.0, 3.0]

    def unplanned(i, b):
        return DOWN if 20 <= i < 33 or 45 <= i < 50 else b

    r = steady_rounds(70, "vibe-relay", subject_heads=unplanned)
    v = sc.judge_run(
        p, "vibe", r.rounds, events, haskell_logs=_logs(), final=_final(), subject_running=True
    )
    assert not v["ok"]
    assert any("did not agree" in x for x in v["reasons"])


def test_a_node_that_never_meets_the_others_after_a_restart_fails_settle():
    p = sc.make_plan("relay-late-join", 3, 60)
    late = p.params["late_s"]
    n = int(late + 70)

    def never(i, b):
        return DOWN

    r = steady_rounds(n, "vibe-relay", subject_heads=never)
    events = ev(begin=0, start=late, end=n - 5)
    v = sc.judge_run(
        p,
        "vibe",
        r.rounds,
        events,
        haskell_logs=_logs(),
        final=_final(False),
        subject_running=True,
    )
    assert not v["ok"]
    assert any(x.startswith("settle:") for x in v["reasons"])
    assert any(x.startswith("converged:") for x in v["reasons"])


def test_hard_traces_and_a_dead_subject_fail_the_run():
    p = sc.make_plan("relay-steady", 1, 60)
    r = steady_rounds(70, "vibe-relay")
    logs = _logs()
    logs[H1] = [*logs[H1], json.dumps({"ns": "ChainSync.Client.Exception", "sev": "Warning"})]
    v = sc.judge_run(
        p,
        "vibe",
        r.rounds,
        ev(begin=0, start=0, end=65),
        haskell_logs=logs,
        final=_final(),
        subject_running=False,
    )
    assert not v["ok"]
    assert any(x.startswith("logs:") for x in v["reasons"])
    assert "subject: the node under test was not running at the end" in v["reasons"]


def test_no_rounds_is_a_failure_never_agreement():
    p = sc.make_plan("relay-steady", 1, 60)
    v = sc.judge_run(p, "vibe", [], ev(begin=0, start=0, end=65))
    assert not v["ok"]


def test_final_convergence_waits_for_one_tip_on_every_node():
    same = {"slot": 9, "hash": "aa", "block_no": 3}
    answers = iter(
        [
            {
                "tips": {
                    "tipmon-haskell-node-1": same,
                    "tipmon-haskell-node-2": same,
                    "tipmon-subject": {"error": "x"},
                }
            },
            {
                "tips": {
                    "tipmon-haskell-node-1": same,
                    "tipmon-haskell-node-2": same,
                    "tipmon-subject": same,
                }
            },
        ]
    )
    clock = iter([0.0, 0.0, 2.0, 2.0])
    r = sc.final_convergence(
        lambda: next(answers), 60, clock=lambda: next(clock), sleep=lambda s: None
    )
    assert r["converged"] and r["probes"] == 2
    stuck = {"tips": {"tipmon-haskell-node-1": same}}
    t = iter([0.0, 0.0, 61.0, 61.0])
    r = sc.final_convergence(lambda: stuck, 60, clock=lambda: next(t), sleep=lambda s: None)
    assert not r["converged"]


def test_every_haskell_container_must_run_a_pinned_image():
    from vibe.tools.oracle.toolbox import PINNED_IMAGES

    pin = PINNED_IMAGES[-1]
    ok = {"haskell-node-1": pin.config_digest, "haskell-node-2": pin.manifest_digest}
    assert sc.unpinned_haskell({**ok, "subject": "sha256:vibe"}, "vibe") == []
    assert sc.unpinned_haskell({**ok, "subject": pin.config_digest}, "haskell") == []
    assert sc.unpinned_haskell({**ok, "subject": "sha256:other"}, "haskell") == ["subject"]
    assert sc.unpinned_haskell({**ok, "subject": None}, "haskell") == ["subject"]
    assert sc.unpinned_haskell({"haskell-node-1": pin.config_digest}, "vibe") == ["haskell-node-2"]


def test_the_forge_guard_names_any_key_flag():
    assert sc.forge_guard(["run", "--config", "c", "--port", "3001"]) == []
    assert sc.forge_guard(["run", "--shelley-kes-key", "k"]) == ["--shelley-kes-key"]
    assert sc.forge_guard(["--bulk-credentials-file", "f"]) == ["--bulk-credentials-file"]


# -- the runner (dry run) and the compose override ---------------------------


def test_the_dry_run_cuts_the_planned_links_and_tears_down(tmp_path):
    said: list[str] = []
    p = sc.make_plan("producer-partition", 7)
    rep = sc.run_scenario(
        p, ["haskell", "vibe"], "vibe-devshort-t-1", tmp_path, dry_run=True, say=said.append
    )
    cmds = [line[2:] for line in said if line.startswith("+ ")]
    joined = "\n".join(cmds)
    for proj in ("vibe-devshort-t-1-h", "vibe-devshort-t-1-v"):
        assert f"docker network disconnect {proj}_default <haskell-node-2>" in joined
        assert f"-p {proj} " in joined
    assert "docker network disconnect vibe-devshort-t-1-h_side-2 <haskell-subject>" in joined
    assert (
        "docker network connect --alias vibe-relay --alias vibe-node vibe-devshort-t-1-v_side-2 <vibe-relay>"
        in joined
    )
    assert "--alias haskell-node-2 vibe-devshort-t-1-h_default <haskell-node-2>" in joined
    # The control first, each run torn down with its volumes, the vibe image built only for vibe.
    downs = [i for i, c in enumerate(cmds) if c.endswith("down -v --remove-orphans")]
    builds = [c for c in cmds if c.endswith("build vibe-relay")]
    assert len(downs) == 2 and len(builds) == 1 and "-p vibe-devshort-t-1-v " in builds[0]
    assert cmds.index(builds[0]) > downs[0]
    assert rep["runs"]["haskell"]["subject"] == "haskell" and rep["vibe_counts"] is not None
    assert json.loads((tmp_path / "report.json").read_text())["scenario"] == "producer-partition"


def test_a_vibe_result_counts_only_beside_a_passing_control(tmp_path):
    p = sc.make_plan("relay-steady", 1, 10)
    rep = sc.run_scenario(
        p, ["vibe"], "vibe-devshort-t-2", tmp_path, dry_run=True, say=lambda s: None
    )
    assert rep["control_ok"] is None and rep["vibe_counts"] is False


def test_a_control_whose_partition_did_nothing_does_not_count():
    assert sc.control_counts({"ok": True, "exercised": True})
    assert not sc.control_counts({"ok": True, "exercised": False})
    assert not sc.control_counts({"ok": False, "exercised": True})
    assert not sc.control_counts(None)


def _rep(**runs: dict) -> dict:
    control = runs.get("haskell")
    return {
        "scenario": "producer-partition",
        "runs": runs,
        "vibe_counts": None if "vibe" not in runs else sc.control_counts(control),
    }


@pytest.mark.parametrize(
    ("runs", "passes"),
    [
        ({"haskell": {"ok": True, "exercised": True}, "vibe": {"ok": True}}, True),
        ({"haskell": {"ok": True, "exercised": True}}, True),
        # run-b's producer-partition: the control did nothing, so nothing counts.
        ({"haskell": {"ok": True, "exercised": False}, "vibe": {"ok": True}}, False),
        ({"haskell": {"ok": True, "exercised": False}}, False),
        # A vibe pass with no control beside it.
        ({"vibe": {"ok": True}}, False),
        ({"haskell": {"ok": True, "exercised": True}, "vibe": {"ok": False}}, False),
        ({}, False),
    ],
)
def test_the_exit_status_and_scenario_report_need_an_exercised_control(
    runs, passes, monkeypatch, tmp_path, capsys
):
    rep = _rep(**runs)
    assert sc.report_passes(rep) is passes
    assert sc.to_scenario_report(rep).passed is passes
    monkeypatch.setenv("PROJECT", "vibe-devshort-t-3")
    monkeypatch.setenv("DEVNET_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(sc, "run_scenario", lambda *a, **k: rep)
    monkeypatch.setattr(sc.signal, "signal", lambda *a: None)  # keep pytest's own SIGTERM
    subject = {frozenset({"haskell", "vibe"}): "both", frozenset({"haskell"}): "haskell"}.get(
        frozenset(runs), "vibe"
    )
    rc = sc.main(["run", "relay-steady", "--seed", "1", "--subject", subject])
    capsys.readouterr()
    assert rc == (0 if passes else 1)


def test_tipmon_nodes_name_the_subject_by_its_kind():
    assert sc.tipmon_nodes_env("vibe").endswith("vibe-relay=vibe:n2n:tipmon-subject:3001")
    assert "haskell-subject=haskell:n2n:tipmon-subject:3001" in sc.tipmon_nodes_env("haskell")


def _compose(*files: str) -> dict:
    merged: dict = {}
    for f in files:
        doc = yaml.safe_load((ROOT / f).read_text())
        for top in ("services", "networks", "volumes"):
            for name, body in (doc.get(top) or {}).items():
                merged.setdefault(top, {}).setdefault(name, {})
                for k, v in (body or {}).items():
                    if k == "networks" and isinstance(v, dict):
                        merged[top][name].setdefault("networks", {}).update(v)
                    else:
                        merged[top][name][k] = v
    return merged


def test_the_override_puts_the_subject_on_the_side_networks_only():
    raw = yaml.safe_load((ROOT / sc.SCENARIO_COMPOSE).read_text())
    for svc in sc.SUBJECTS.values():
        nets = raw["services"][svc]["networks"]
        assert set(nets) == {"side-1", "side-2", "tipmon-subject"}  # never default
        assert (
            "vibe-node" in nets["side-1"]["aliases"] and "vibe-node" in nets["side-2"]["aliases"]
        )
        assert nets["tipmon-subject"]["aliases"] == ["tipmon-subject"]
    m = _compose(sc.BASE_COMPOSE, sc.SCENARIO_COMPOSE)
    # Every link the runner cuts is a network its endpoint is on.
    for link, (endpoint, net) in sc.LINKS.items():
        svc = sc.SUBJECTS["vibe"] if endpoint == "subject" else endpoint
        assert net in m["services"][svc]["networks"], link
        assert net in m["networks"], link
    assert set(m["services"]["haskell-node-1"]["networks"]) >= {
        "default",
        "side-1",
        "tipmon-haskell-node-1",
    }
    assert set(m["services"]["haskell-node-2"]["networks"]) >= {
        "default",
        "side-2",
        "tipmon-haskell-node-2",
    }
    # The monitor and the probe reach every node over networks no link uses.
    cut = {net for _e, net in sc.LINKS.values()}
    for svc in ("tipmon", "probe"):
        nets = set(m["services"][svc]["networks"])
        assert {"tipmon-haskell-node-1", "tipmon-haskell-node-2", "tipmon-subject"} <= nets
    assert not cut & {"tipmon-haskell-node-1", "tipmon-haskell-node-2", "tipmon-subject"}


def test_the_haskell_subject_is_keyless_and_mirrors_vibe_relay():
    m = _compose(sc.BASE_COMPOSE, sc.SCENARIO_COMPOSE)
    hs = m["services"]["haskell-subject"]["command"]
    vr = m["services"]["vibe-relay"]["command"]
    assert sc.forge_guard(hs) == [] and sc.forge_guard(vr) == []
    assert hs[0] == "cardano-node" and hs[1:] == vr
    assert "/env/node-data/node3/topology.json" in hs


def test_cli_list_and_plan(capsys):
    assert sc.main(["list"]) == 0
    assert set(capsys.readouterr().out.split()) >= set(sc.SCENARIOS)
    assert sc.main(["plan", "relay-isolate", "--seed", "5"]) == 0
    assert json.loads(capsys.readouterr().out) == sc.make_plan("relay-isolate", 5).to_dict()


def test_to_scenario_report():
    rep = {
        "scenario": "relay-steady",
        "runs": {"haskell": {"ok": True}, "vibe": {"ok": False, "reasons": ["x"]}},
    }
    r = sc.to_scenario_report(rep)
    assert r.name == "relay-steady" and not r.passed and "vibe: FAIL x" in r.details


def test_windows_all_too_short_to_judge_are_a_failure_not_agreement():
    r = steady_rounds(10, "vibe-relay")
    v = sc.judge_tips(r.rounds, "vibe", [(T0 + 1, T0 + 2, True), (T0 + 5, T0 + 6, True)], None)
    assert not v["ok"] and any("no judged window" in x for x in v["reasons"])
    v = sc.judge_tips(r.rounds, "vibe", [(T0 + 1, T0 + 2, True), (T0 + 2, T0 + 9, True)], None)
    assert v["ok"], v["reasons"]


# -- a recorded control run --------------------------------------------------

REC = Path(__file__).parent / "recorded" / "relay-isolate-7-haskell"


def test_the_recorded_isolate_control_passes_once_the_isolation_is_quiet(capsys):
    """The devnet's relay-isolate control (seed 7): its 31 s cut plus the
    Haskell relay's 24.7 s to reconnect tripped the 60 s stall watchdog on the
    isolated node in the live run (the run's own verdict, before the watchdog
    was quieted for planned isolations). Judged again, the rounds pass.
    """
    rc = sc.main(
        [
            "judge",
            "--report",
            str(REC / "report.json"),
            "--samples",
            str(REC / "samples.jsonl"),
            "--genesis",
            str(REC / "shelley-genesis.json"),
            "--subject",
            "haskell",
        ]
    )
    v = json.loads(capsys.readouterr().out)
    assert rc == 0 and v["ok"] and v["exercised"], v["reasons"]
    assert [w["watchdog"] for w in v["judges"]["tips"]["windows"]] == [True, False, True]
    live = json.loads((REC / "report.json").read_text())["runs"]["haskell"]
    assert not live["ok"] and any("watchdog" in r for r in live["reasons"])


@pytest.mark.parametrize("judge", ["logs", "converged", "subject_running"])
def test_a_recorded_run_missing_a_live_judge_is_not_re_judged_as_passing(judge, tmp_path, capsys):
    report = json.loads((REC / "report.json").read_text())
    del report["runs"]["haskell"]["judges"][judge]
    (tmp_path / "report.json").write_text(json.dumps(report))
    rc = sc.main(
        [
            "judge",
            "--report",
            str(tmp_path / "report.json"),
            "--samples",
            str(REC / "samples.jsonl"),
            "--genesis",
            str(REC / "shelley-genesis.json"),
            "--subject",
            "haskell",
        ]
    )
    v = json.loads(capsys.readouterr().out)
    assert rc == 1 and not v["ok"] and any(judge in r for r in v["reasons"]), v["reasons"]
