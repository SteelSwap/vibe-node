"""The tip monitor's ancestry rule on followed chains (m7.0.7b, VNODE-643).

Docker-free. Rounds are built as the follower pool writes them (``format`` 2:
each node's followed head and the round's new headers) and judged by
:class:`~vibe.tools.oracle.tipmon.AncestryEvaluator`: a pair agrees when one
head is the other's ancestor (or the same block, or genesis) within 2160
slots, and a vibe head counts only once it is on a Haskell node's followed
chain (within the lookahead).
"""

from __future__ import annotations

import hashlib
import json

import pytest

from vibe.tools.oracle import tipmon
from vibe.tools.oracle.tipmon import (
    GENESIS_TIP,
    AncestryEvaluator,
    Horizon,
    NodeSample,
    NodeSpec,
    Round,
    Tip,
    TipMon,
    read_rounds,
    replay,
)

H1 = NodeSpec.parse("haskell-node-1=haskell:n2n:haskell-node-1:3001")
H2 = NodeSpec.parse("haskell-node-2=haskell:n2n:haskell-node-2:3001")
V = NodeSpec.parse("vibe=vibe:n2n:vibe-uv-standin:3001")
NODES = [H1, H2, V]
PAIRS = [
    ("haskell-node-1", "haskell-node-2"),
    ("haskell-node-1", "vibe"),
    ("haskell-node-2", "vibe"),
]


class Blk:
    """A header as a round carries it: ``(hash, slot, block, prev)``."""

    def __init__(self, block: int, slot: int, prev: Blk | None, fork: str = "a") -> None:
        self.block, self.slot, self.prev = block, slot, prev
        digest = hashlib.sha256(f"{fork}/{block}/{slot}".encode()).hexdigest()
        self.hash = "0x" + digest

    @property
    def row(self) -> tuple[str, int, int, str | None]:
        return (self.hash, self.slot, self.block, None if self.prev is None else self.prev.hash)

    @property
    def tip(self) -> Tip:
        return Tip(self.slot, self.block, self.hash)


def blocks(n: int, start: Blk | None = None, fork: str = "a", step: int = 20) -> list[Blk]:
    out = []
    prev = start
    for _ in range(n):
        b = Blk(
            0 if prev is None else prev.block + 1,
            1 if prev is None else prev.slot + step,
            prev,
            fork,
        )
        out.append(b)
        prev = b
    return out


class Run:
    """Feeds rounds: each new head's headers are published once, as the pool does."""

    def __init__(self, nodes=NODES, grace: float = 0.0, **kw) -> None:
        self.ev = AncestryEvaluator(nodes, grace_s=grace, **kw)
        self.published: set[str] = set()
        self.rounds: list[Round] = []
        self.out = []
        self.t = 1000.0

    def _chain_rows(self, b: Blk | None) -> list[tuple]:
        rows = []
        while b is not None and b.hash not in self.published:
            rows.append(b.row)
            self.published.add(b.hash)
            b = b.prev
        return rows[::-1]

    def round(self, heads: dict[str, Blk | None | NodeSample], dt: float = 1.0) -> Round:
        samples, headers = {}, []
        for name, h in heads.items():
            if isinstance(h, NodeSample):
                samples[name] = h
                continue
            headers.extend(self._chain_rows(h))
            samples[name] = NodeSample(GENESIS_TIP if h is None else h.tip)
        r = Round(len(self.rounds), self.t, samples, False, 2, tuple(headers))
        self.t += dt
        self.rounds.append(r)
        self.out.extend(self.ev.ingest(r))
        return r

    def finish(self):
        self.out.extend(self.ev.finish())
        return self.out


def kinds(out, pair):
    return [e.pairs[pair].kind for e in out]


def test_identical_followed_chains_agree():
    c = blocks(5)
    run = Run()
    for b in c:
        run.round({"haskell-node-1": b, "haskell-node-2": b, "vibe": b})
    out = run.finish()
    for p in PAIRS:
        assert kinds(out, p) == ["agree"] * 5
        assert {e.pairs[p].match for e in out} == {"same"}


def test_a_node_a_few_blocks_behind_is_on_the_others_chain():
    c = blocks(10)
    run = Run()
    for i in range(3, 10):
        run.round({"haskell-node-1": c[i], "haskell-node-2": c[i - 3], "vibe": c[i - 1]})
    out = run.finish()
    for p in PAIRS:
        assert kinds(out, p) == ["agree"] * 7
        assert {e.pairs[p].match for e in out} == {"ancestor"}
    assert out[0].pairs[PAIRS[0]].slot_distance == 60


def test_a_burst_of_four_blocks_is_not_a_divergence():
    """The m7.0.7 run B false divergence, followed: 1973-1976 within 1.5 s.

    Sampled, haskell-node-1 at 1973 and haskell-node-2 at 1974 were in each
    other's tip histories only if each had been sampled at the other's block;
    followed, every header is on both chains, so ancestry decides.
    """
    base = Blk(1972, 58385, None)
    c = [base] + blocks(4, start=base, step=5)  # 1973..1976 at slots 58390..58405
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[0], "haskell-node-2": c[0]})
    run.round({"haskell-node-1": c[1], "haskell-node-2": c[2]}, dt=0.5)
    run.round({"haskell-node-1": c[3], "haskell-node-2": c[2]}, dt=0.5)
    run.round({"haskell-node-1": c[4], "haskell-node-2": c[4]})
    out = run.finish()
    assert kinds(out, PAIRS[0]) == ["agree"] * 4
    moves = run.ev.head_moves["haskell-node-2"]
    # 1972 -> 1974 -> 1976: two rounds advanced two blocks at once, no switch.
    assert moves["advance_multi"] == 2 and moves["max_advance"] == 2 and moves["switch"] == 0


def test_two_blocks_at_one_height_are_a_divergence_while_the_fork_lasts():
    c = blocks(5)
    a6, b6 = Blk(5, c[4].slot + 20, c[4], "a"), Blk(5, c[4].slot + 21, c[4], "b")
    a7 = Blk(6, a6.slot + 20, a6, "a")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[4], "haskell-node-2": c[4]})
    run.round({"haskell-node-1": a6, "haskell-node-2": b6})  # the fork
    run.round({"haskell-node-1": a6, "haskell-node-2": b6})
    run.round({"haskell-node-1": a7, "haskell-node-2": b6})  # still two chains
    run.round({"haskell-node-1": a7, "haskell-node-2": a7})  # node 2 switched
    out = run.finish()
    assert kinds(out, PAIRS[0]) == ["agree", "diverged", "diverged", "diverged", "agree"]
    assert run.ev.head_moves["haskell-node-2"]["switch"] == 1


def test_two_blocks_in_one_slot_are_two_chains():
    c = blocks(2)
    x, y = Blk(2, c[1].slot + 3, c[1], "x"), Blk(2, c[1].slot + 3, c[1], "y")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": x, "haskell-node-2": y})
    assert kinds(run.finish(), PAIRS[0]) == ["diverged"]


def test_a_partition_fork_is_a_divergence_until_it_heals():
    """haskell-node-2 is cut off for three blocks, forges its own, then adopts the longer chain."""
    c = blocks(52)
    side1 = blocks(4, start=c[-1], fork="one")  # 52..55 on haskell-node-1's side
    side2 = blocks(3, start=c[-1], fork="two", step=23)  # 52..54 on haskell-node-2's side
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[-1], "haskell-node-2": c[-1]})
    for i in range(3):
        run.round({"haskell-node-1": side1[i], "haskell-node-2": side2[i]})
    run.round({"haskell-node-1": side1[3], "haskell-node-2": side2[2]})
    run.round({"haskell-node-1": side1[3], "haskell-node-2": side1[3]})  # healed
    out = run.finish()
    assert kinds(out, PAIRS[0]) == ["agree"] + ["diverged"] * 4 + ["agree"]
    assert run.ev.head_moves["haskell-node-2"]["switch"] == 1


def test_more_than_2160_slots_apart_on_one_chain_is_slot_distance():
    c = blocks(140, step=20)  # 2780 slots
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[139], "haskell-node-2": c[20]})
    run.round({"haskell-node-1": c[139], "haskell-node-2": c[139 - 108]})  # exactly 2160
    out = run.finish()
    assert kinds(out, PAIRS[0]) == ["slot_distance", "agree"]
    assert out[0].pairs[PAIRS[0]].slot_distance == 2380


def test_far_apart_on_two_chains_is_diverged_not_slot_distance():
    c = blocks(10)
    other = blocks(130, start=c[3], fork="b")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": other[-1], "haskell-node-2": c[9]})
    assert kinds(run.finish(), PAIRS[0]) == ["diverged"]


def test_a_head_whose_ancestry_the_monitor_never_received_is_not_agreement():
    c = blocks(4)
    run = Run(nodes=[H1, H2])
    run.published.add(c[2].hash)  # as if no follower had delivered block 2
    run.round({"haskell-node-1": c[3], "haskell-node-2": c[1]})
    assert kinds(run.finish(), PAIRS[0]) == ["diverged"]


def test_genesis_is_on_every_chain():
    c = blocks(3)
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[2], "haskell-node-2": None})
    out = run.finish()
    assert out[0].pairs[PAIRS[0]].ok and out[0].pairs[PAIRS[0]].match == "origin"


# ---------------------------------------------------------------------------
# vibe must be on a Haskell node's chain
# ---------------------------------------------------------------------------


def test_a_vibe_head_no_haskell_node_ever_adopts_is_unconfirmed():
    """Vibe extends the Haskell tip with a block the Haskell nodes never take (rejected, or garbage)."""
    c = blocks(5)
    junk = Blk(5, c[4].slot + 1, c[4], "junk")
    run = Run(grace=3.0)
    run.round({"haskell-node-1": c[4], "haskell-node-2": c[4], "vibe": c[4]})
    for _ in range(6):
        run.round({"haskell-node-1": c[4], "haskell-node-2": c[4], "vibe": junk})
    out = run.finish()
    assert kinds(out, PAIRS[1]) == ["agree"] + ["unconfirmed"] * 6
    assert kinds(out, PAIRS[0]) == ["agree"] * 7


def test_a_vibe_block_a_haskell_node_adopts_within_the_lookahead_agrees():
    """Vibe forged block 5; haskell-node-2 adopts it at once, haskell-node-1 two rounds later."""
    c = blocks(5)
    v5 = Blk(5, c[4].slot + 4, c[4], "v")
    run = Run(grace=3.0)
    run.round({"haskell-node-1": c[4], "haskell-node-2": c[4], "vibe": v5})
    run.round({"haskell-node-1": c[4], "haskell-node-2": c[4], "vibe": v5})
    run.round({"haskell-node-1": c[4], "haskell-node-2": v5, "vibe": v5})
    run.round({"haskell-node-1": v5, "haskell-node-2": v5, "vibe": v5})
    out = run.finish()
    assert kinds(out, PAIRS[1]) == ["agree"] * 4
    assert [e.pairs[PAIRS[1]].match for e in out] == ["ancestor"] * 3 + ["same"]


def test_a_vibe_block_adopted_only_after_the_lookahead_is_unconfirmed_until_then():
    c = blocks(5)
    v5 = Blk(5, c[4].slot + 4, c[4], "v")
    run = Run(grace=2.0)
    for _ in range(4):
        run.round({"haskell-node-1": c[4], "haskell-node-2": c[4], "vibe": v5})
    run.round({"haskell-node-1": v5, "haskell-node-2": v5, "vibe": v5})
    out = run.finish()
    assert kinds(out, PAIRS[1]) == ["unconfirmed", "unconfirmed", "agree", "agree", "agree"]


def test_a_vibe_head_behind_on_the_haskell_chain_needs_nothing_more():
    c = blocks(6)
    run = Run()
    run.round({"haskell-node-1": c[5], "haskell-node-2": c[5], "vibe": c[2]})
    out = run.finish()
    assert kinds(out, PAIRS[1]) == ["agree"]


def test_a_vibe_head_while_every_haskell_node_is_at_genesis_is_unconfirmed():
    run = Run()
    run.round({"haskell-node-1": None, "haskell-node-2": None, "vibe": blocks(1, fork="v")[0]})
    out = run.finish()
    assert kinds(out, PAIRS[1]) == ["unconfirmed"]


def test_a_vibe_on_a_fork_is_diverged_not_unconfirmed():
    c = blocks(4)
    vf = blocks(2, start=c[1], fork="v")
    run = Run()
    run.round({"haskell-node-1": c[3], "haskell-node-2": c[3], "vibe": vf[1]})
    assert kinds(run.finish(), PAIRS[1]) == ["diverged"]


@pytest.mark.parametrize(
    "kind",
    [
        "unreachable",
        "timeout",
        "handshake",
        "protocol",
        "invalid_header",
        "rollback",
        "no_intersection",
        "syncing",
        "lagging",
    ],
)
def test_a_follower_failure_is_a_failure_of_its_pairs_never_agreement(kind):
    c = blocks(3)
    run = Run()
    run.round(
        {"haskell-node-1": c[2], "haskell-node-2": c[2], "vibe": NodeSample(None, kind, "x")}
    )
    out = run.finish()
    assert kinds(out, PAIRS[1]) == [kind] and kinds(out, PAIRS[2]) == [kind]
    assert out[0].pairs[PAIRS[0]].ok
    assert kind in tipmon.FAILURE_KINDS


# ---------------------------------------------------------------------------
# Rounds on disk, replay, summary, watchdog
# ---------------------------------------------------------------------------


def _mon_rounds(rows, nodes=NODES, horizon=None, **kw):
    run = Run(nodes=nodes)
    for heads in rows:
        run.round(heads)
    mon = TipMon(
        nodes, lambda n: None, horizon=horizon, started=1000.0, clock=lambda: 1000.0, **kw
    )
    for r in run.rounds:
        mon.ingest(r)
    mon.finish()
    return mon, run.rounds


def test_format_2_rounds_round_trip_through_jsonl_and_replay_the_same():
    c = blocks(8)
    a, b = Blk(8, c[7].slot + 20, c[7], "a"), Blk(8, c[7].slot + 21, c[7], "b")
    rows = [
        {"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i - 1]} for i in range(1, 8)
    ]
    rows += [{"haskell-node-1": a, "haskell-node-2": b, "vibe": c[7]}] * 2
    rows += [{"haskell-node-1": a, "haskell-node-2": a, "vibe": a}]
    mon, rounds = _mon_rounds(rows, grace_s=0.0)
    d = mon.summary.to_dict(1010.0)
    lines = [r.to_json() for r in rounds]
    assert json.loads(lines[0])["format"] == 2 and json.loads(lines[0])["headers"]
    again = replay(read_rounds(lines), NODES, grace_s=0.0)
    assert again["rule"] == d["rule"] == "ancestry"
    assert again["classes"] == d["classes"] and again["spans"] == d["spans"]
    assert d["classes"]["control"]["failures"] == {"diverged": 2}
    assert d["nodes"]["haskell-node-2"]["head_moves"]["switch"] == 1
    assert d["format"] == tipmon.SUMMARY_FORMAT == 3
    # The two-round fork at block 8 fails strict; under the window rule (the
    # default) it is a fork one block deep, within 2160 slots: agreement.
    assert d["verdicts"]["strict"]["ok"] is False
    assert d["verdicts"]["strict"]["reasons"] == ["control: 2 of 10 rounds did not agree"]
    assert d["verdict_rule"] == "window" and d["verdict"] == d["verdicts"]["window"]
    assert d["verdict"]["ok"] is True
    assert again["window"]["classes"] == d["window"]["classes"]
    strict = replay(read_rounds(lines), NODES, grace_s=0.0, verdict_rule="strict")
    assert strict["verdict_rule"] == "strict" and strict["verdict"]["ok"] is False


def test_replay_refuses_samples_that_mix_formats():
    c = blocks(2)
    r2 = Round(0, 1.0, {"haskell-node-1": NodeSample(c[0].tip)}, False, 2, (c[0].row,))
    r1 = Round(1, 2.0, {"haskell-node-1": NodeSample(c[1].tip)})
    with pytest.raises(ValueError, match="mix formats"):
        replay([r2, r1], [H1, H2])


def test_an_unknown_samples_format_is_refused():
    with pytest.raises(ValueError, match="unknown samples format"):
        Round.from_dict({"round": 0, "ts": 1.0, "nodes": {}, "format": 3})


def test_the_ancestry_rule_is_the_default():
    """Every node is followed (n2n is the only method since m7.0.7b), so ancestry is the default."""
    assert TipMon(NODES, lambda n: None, clock=lambda: 0.0).rule == "ancestry"
    assert TipMon(NODES, lambda n: None, clock=lambda: 0.0, rule="sampled").rule == "sampled"


def test_the_watchdog_trips_on_a_followed_chain_that_stops_growing():
    h = Horizon(5, "1/20", "1/10", 0.0, 300, 30.0, 60.0)
    c = blocks(10)
    rows = [{"haskell-node-1": c[i], "haskell-node-2": c[i]} for i in range(10)]
    rows += [{"haskell-node-1": c[9], "haskell-node-2": c[9]}] * 65
    mon, _ = _mon_rounds(rows, nodes=[H1, H2], horizon=h, grace_s=0.0)
    d = mon.summary.to_dict()
    assert {t["node"] for t in d["watchdog"]["trips"]} == {"haskell-node-1", "haskell-node-2"}
    assert d["verdict"]["watchdog_ok"] is False
    # The chains still agree: a stall is the watchdog's finding, not a divergence.
    assert d["classes"]["control"]["agreed"] == d["classes"]["control"]["rounds"]


@pytest.mark.parametrize("rule", ["window", "strict"])
def test_the_verdict_rules_hold_under_the_ancestry_rule(rule):
    """The fail-closed guards hold under either verdict rule."""
    c = blocks(6)
    ok_rows = [{"haskell-node-1": b, "haskell-node-2": b, "vibe": b} for b in c]
    mon, _ = _mon_rounds(ok_rows, grace_s=0.0, verdict_rule=rule)
    assert mon.summary.verdict()["ok"] is True
    silent = [{"haskell-node-1": b, "haskell-node-2": b, "vibe": None} for b in c]
    mon, _ = _mon_rounds(silent, grace_s=0.0, verdict_rule=rule)
    v = mon.summary.verdict()
    assert v["ok"] is False and v["vibe_observed"] is False
    control = [{"haskell-node-1": b, "haskell-node-2": b} for b in c]
    mon, _ = _mon_rounds(
        control, nodes=[H1, H2], grace_s=0.0, haskell_control=True, verdict_rule=rule
    )
    assert (
        mon.summary.verdict()["ok"] is True and mon.summary.verdict()["run"] == "haskell-control"
    )
    mon, _ = _mon_rounds(control, nodes=[H1, H2], grace_s=0.0, verdict_rule=rule)
    assert mon.summary.verdict()["ok"] is False  # a run without vibe fails closed
    # Every Haskell node must leave genesis; the watchdog's trips fail the run.
    stuck = [{"haskell-node-1": b, "haskell-node-2": None, "vibe": b} for b in c]
    mon, _ = _mon_rounds(stuck, grace_s=0.0, verdict_rule=rule)
    assert mon.summary.verdict()["ok"] is False
    h = Horizon(5, "1/20", "1/10", 0.0, 300, 30.0, 60.0)
    frozen = [{"haskell-node-1": c[5], "haskell-node-2": c[5], "vibe": c[5]}] * 70
    mon, _ = _mon_rounds(frozen, horizon=h, grace_s=0.0, verdict_rule=rule)
    v = mon.summary.verdict()
    assert v["ok"] is False and v["watchdog_ok"] is False


def test_the_stored_m7_0_7_samples_still_replay_with_the_sampled_rule():
    from pathlib import Path

    recorded = Path(__file__).parent / "recorded" / "samples.jsonl"
    rounds = read_rounds(recorded.read_text().splitlines())
    # Sampled with cli and ping; a replay names each node's kind, whatever its method.
    nodes = [
        NodeSpec.parse("haskell-node-1=haskell:n2n:tipmon-haskell-node-1:3001"),
        NodeSpec.parse("haskell-node-2=haskell:n2n:tipmon-haskell-node-2:3001"),
        NodeSpec.parse("vibe-uv-standin=vibe:n2n:tipmon-vibe-uv-standin:3001"),
    ]
    d = replay(rounds, nodes)
    assert d["rule"] == "sampled" and d["classes"]["control"]["agreed"] == 88


# ---------------------------------------------------------------------------
# The m7.0.7b review
# ---------------------------------------------------------------------------


def test_the_window_boundary_is_inclusive_at_2160_slots_on_a_chain_and_from_genesis():
    c = blocks(2, step=2161)  # slots 1 and 2162
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[1], "haskell-node-2": c[0]})  # 2161 apart
    run.round({"haskell-node-1": Blk(9, 2160, None), "haskell-node-2": None})  # genesis, 2160
    run.round({"haskell-node-1": Blk(9, 2161, None), "haskell-node-2": None})  # genesis, 2161
    assert kinds(run.finish(), PAIRS[0]) == ["slot_distance", "agree", "slot_distance"]


def test_a_divergence_says_what_proves_it():
    """``evidence``: same_slot, fork (the walk passed the lower head) or unknown (a header missing)."""
    c = blocks(4)
    x, y = Blk(4, c[3].slot + 3, c[3], "x"), Blk(4, c[3].slot + 3, c[3], "y")
    z = Blk(4, c[3].slot + 5, c[3], "z")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": x, "haskell-node-2": y})
    run.round({"haskell-node-1": x, "haskell-node-2": z})
    gap = blocks(3, start=z, fork="g")
    run.published.add(gap[1].hash)  # no follower delivered it
    run.round({"haskell-node-1": c[3], "haskell-node-2": gap[2]})
    out = run.finish()
    assert [e.pairs[PAIRS[0]].evidence for e in out] == ["same_slot", "fork", "unknown"]
    mon = TipMon([H1, H2], lambda n: None, rule="ancestry", clock=lambda: 0.0, started=1000.0)
    for r in run.rounds:
        mon.ingest(r)
    mon.finish()
    d = mon.summary.to_dict(2000.0)
    assert d["classes"]["control"]["diverged_evidence"] == {
        "fork": 1,
        "same_slot": 1,
        "unknown": 1,
    }
    assert d["pairs"]["haskell-node-1|haskell-node-2"]["diverged_evidence"]["unknown"] == 1


def test_a_fork_that_heals_between_two_rounds_is_recorded_though_no_round_diverged():
    """A slot battle that resolves within one round interval.

    No round sees two heads on two chains, so every round agrees (criterion
    7 is about tips), but both blocks reached the monitor: the summary lists
    the fork (two headers at one block number).
    """
    c = blocks(3)
    lost = Blk(3, c[2].slot + 4, c[2], "lost")
    won = Blk(3, c[2].slot + 4, c[2], "won")
    nxt = Blk(4, won.slot + 20, won, "won")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[2], "haskell-node-2": c[2]})
    # Between the rounds node 2 forged `lost`, then adopted `won` and `nxt`.
    r = Round(
        1,
        run.t,
        {"haskell-node-1": NodeSample(nxt.tip), "haskell-node-2": NodeSample(nxt.tip)},
        False,
        2,
        (lost.row, won.row, nxt.row),
    )
    run.rounds.append(r)
    run.out.extend(run.ev.ingest(r))
    out = run.finish()
    assert kinds(out, PAIRS[0]) == ["agree", "agree"]
    assert [(f["block"], sorted(f["hashes"])) for f in run.ev.forks] == [
        (3, sorted([lost.hash, won.hash]))
    ]
    mon = TipMon([H1, H2], lambda n: None, rule="ancestry", clock=lambda: 0.0, started=1000.0)
    for rr in run.rounds:
        mon.ingest(rr)
    mon.finish()
    forks = mon.summary.to_dict(2000.0)["forks"]
    assert forks["count"] == 1 and forks["listed"][0]["block"] == 3


# ---------------------------------------------------------------------------
# The window rule (m7.0.7b follow-up, VNODE-643): criterion 7's own wording
# ---------------------------------------------------------------------------


def wkinds(out, pair):
    return [e.window[pair].kind for e in out]


def _verdicts(rows, nodes=NODES, **kw):
    mon, rounds = _mon_rounds(rows, nodes=nodes, grace_s=kw.pop("grace_s", 0.0), **kw)
    d = mon.summary.to_dict(2000.0)
    return d, rounds


def test_a_one_block_slot_battle_agrees_under_window_but_not_strict():
    """Two producers forge block 5 at once; for three rounds each holds its own, then one switches."""
    c = blocks(5)
    a5, b5 = Blk(5, c[4].slot + 20, c[4], "a"), Blk(5, c[4].slot + 20, c[4], "b")
    a6 = Blk(6, a5.slot + 20, a5, "a")
    rows = [{"haskell-node-1": b, "haskell-node-2": b, "vibe": b} for b in c]
    rows += [{"haskell-node-1": a5, "haskell-node-2": b5, "vibe": a5}] * 3
    rows += [{"haskell-node-1": a6, "haskell-node-2": a6, "vibe": a6}] * 2
    run = Run()
    for heads in rows:
        run.round(heads)
    out = run.finish()
    assert kinds(out, PAIRS[0])[5:8] == ["diverged"] * 3
    assert wkinds(out, PAIRS[0]) == ["agree"] * 10
    assert [e.window[PAIRS[0]].match for e in out[5:8]] == ["fork"] * 3
    assert {e.window[PAIRS[0]].depth for e in out[5:8]} == {20}
    d, _ = _verdicts(rows)
    assert d["verdict_rule"] == "window" and d["verdict"]["ok"] is True
    assert d["verdicts"]["strict"]["ok"] is False
    assert d["verdicts"]["strict"]["control_agreed"] is False
    pair = d["window"]["pairs"]["haskell-node-1|haskell-node-2"]
    assert pair["match"] == {"fork": 3, "same": 7} and pair["max_depth"] == 20
    # summary.json keeps every strict count: diverged, evidence, forks.
    assert d["classes"]["control"]["failures"] == {"diverged": 3}
    assert d["classes"]["control"]["diverged_evidence"] == {"same_slot": 3}
    assert d["forks"]["count"] == 1


def test_a_partition_within_2160_slots_of_the_fork_point_agrees_under_window():
    c = blocks(52)
    side1 = blocks(40, start=c[-1], fork="one")  # 800 slots
    side2 = blocks(30, start=c[-1], fork="two", step=23)  # 690 slots
    rows = [{"haskell-node-1": c[-1], "haskell-node-2": c[-1]}]
    rows += [{"haskell-node-1": side1[i], "haskell-node-2": side2[i]} for i in range(30)]
    rows += [{"haskell-node-1": side1[-1], "haskell-node-2": side1[-1]}]  # healed
    run = Run(nodes=[H1, H2])
    for heads in rows:
        run.round(heads)
    out = run.finish()
    assert kinds(out, PAIRS[0]) == ["agree"] + ["diverged"] * 30 + ["agree"]
    assert wkinds(out, PAIRS[0]) == ["agree"] * 32
    assert max(e.window[PAIRS[0]].depth for e in out) == 690  # side2's 30th block
    d, _ = _verdicts(rows, nodes=[H1, H2], haskell_control=True)
    assert d["verdict"]["ok"] is True and d["verdicts"]["strict"]["ok"] is False
    assert d["window"]["classes"]["control"]["max_depth"] == 690


def test_a_partition_that_grows_beyond_2160_slots_fails_under_window():
    """Each side forges on: once a head is more than 2160 slots above the fork point, it is out."""
    c = blocks(3)
    side1 = blocks(120, start=c[-1], fork="one")  # 20 slots a block
    side2 = blocks(120, start=c[-1], fork="two", step=21)
    run = Run(nodes=[H1, H2])
    for i in range(120):
        run.round({"haskell-node-1": side1[i], "haskell-node-2": side2[i]})
    out = run.finish()
    got = wkinds(out, PAIRS[0])
    # side2's head is 21 * (i + 1) slots above the fork point c[2].
    inside = [i for i in range(120) if 21 * (i + 1) <= 2160]
    assert got[: len(inside)] == ["agree"] * len(inside)
    assert set(got[len(inside) :]) == {"outside_window"} and len(inside) < 120
    assert out[len(inside) - 1].window[PAIRS[0]].depth == 2142  # 102 blocks
    mon = TipMon(
        [H1, H2], lambda n: None, clock=lambda: 1000.0, started=1000.0, haskell_control=True
    )
    for r in run.rounds:
        mon.ingest(r)
    mon.finish()
    v = mon.summary.verdict()
    assert v["ok"] is False and v["control_agreed"] is False
    assert mon.summary.window.class_tally["control"].failures == {
        "outside_window": 120 - len(inside)
    }


def test_the_window_boundary_is_inclusive_at_2160_slots_above_the_common_ancestor():
    base = Blk(0, 1, None)
    x = Blk(1, 1 + 2160, base, "x")  # 2160 above the ancestor
    y = Blk(1, 1 + 2159, base, "y")
    z = Blk(1, 1 + 2161, base, "z")  # 2161 above it
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": x, "haskell-node-2": y})
    run.round({"haskell-node-1": z, "haskell-node-2": y})
    out = run.finish()
    assert wkinds(out, PAIRS[0]) == ["agree", "outside_window"]
    assert out[0].window[PAIRS[0]].depth == 2160


def test_startup_unreachability_before_the_first_reachable_round_is_not_judged():
    """The m7.0.13 soak control: nodes not yet listening for the first seconds."""
    c = blocks(20)
    down = NodeSample(None, "unreachable", "connection refused")
    rows = []
    for i in range(20):
        rows.append(
            {
                "haskell-node-1": c[i] if i >= 2 else down,
                "haskell-node-2": c[i] if i >= 4 else down,
                "vibe": c[i - 1] if i >= 6 else down,
            }
        )
    run = Run()
    for heads in rows:
        run.round(heads)
    out = run.finish()
    assert wkinds(out, PAIRS[0])[:5] == ["not_started"] * 4 + ["agree"]
    assert wkinds(out, PAIRS[1])[:7] == ["not_started"] * 6 + ["agree"]
    assert kinds(out, PAIRS[0])[:4] == ["unreachable"] * 4  # strict judges every round
    d, _ = _verdicts(rows)
    assert d["verdict"]["ok"] is True, d["verdict"]
    assert d["verdicts"]["strict"]["ok"] is False
    w = d["window"]
    assert w["startup"]["first_reachable"] == {
        "haskell-node-1": 2.0,
        "haskell-node-2": 4.0,
        "vibe": 6.0,
    }
    assert w["classes"]["control"]["not_started"] == 4
    assert w["classes"]["control"]["rounds"] == 16
    assert w["classes"]["vibe"]["not_started"] == 6
    assert w["classes"]["vibe"]["rounds"] == 14
    assert w["pairs"]["haskell-node-1|vibe"]["not_started"] == 6


def test_unreachability_after_a_nodes_first_reachable_round_counts():
    c = blocks(10)
    down = NodeSample(None, "unreachable", "connection refused")
    rows = [{"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i]} for i in range(10)]
    rows[6]["vibe"] = down
    d, _ = _verdicts(rows)
    assert d["window"]["classes"]["vibe"]["failures"] == {"unreachable": 1}
    assert d["verdict"]["ok"] is False
    assert d["verdict"]["reasons"] == ["vibe: 1 of 10 rounds did not agree"]


def test_a_node_never_reachable_fails_the_run():
    c = blocks(10)
    down = NodeSample(None, "unreachable", "connection refused")
    rows = [{"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": down} for i in range(10)]
    # A run shorter than the start-up timeout: no vibe round is judged at all.
    d, _ = _verdicts(rows)
    v = d["verdict"]
    assert v["ok"] is False
    assert "startup: vibe was never reachable" in v["reasons"]
    assert "vibe: no round was judged" in v["reasons"]
    assert d["window"]["startup"]["first_reachable"]["vibe"] is None
    # Past the start-up timeout its rounds are judged, each a failure.
    d, _ = _verdicts(rows, startup_timeout_s=5.0)
    w = d["window"]["classes"]["vibe"]
    assert w["not_started"] == 5 and w["failures"] == {"unreachable": 5}
    assert d["verdict"]["ok"] is False
    assert "startup: vibe was never reachable" in d["verdict"]["reasons"]


def test_a_node_first_reachable_only_after_the_startup_timeout_fails_the_run():
    c = blocks(12)
    down = NodeSample(None, "unreachable", "connection refused")
    rows = [
        {"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i] if i >= 8 else down}
        for i in range(12)
    ]
    d, _ = _verdicts(rows, startup_timeout_s=5.0)
    v = d["verdict"]
    assert v["ok"] is False
    assert (
        "startup: vibe was first reachable 8.0 s after the first round, past the 5 s"
        " start-up timeout"
    ) in v["reasons"]
    assert d["window"]["classes"]["vibe"]["failures"] == {"unreachable": 3}


def test_an_unknown_header_on_the_walk_fails_closed_under_window():
    c = blocks(4)
    run = Run(nodes=[H1, H2])
    run.published.add(c[2].hash)  # as if no follower had delivered block 2
    run.round({"haskell-node-1": c[3], "haskell-node-2": c[1]})
    out = run.finish()
    assert wkinds(out, PAIRS[0]) == ["unknown_ancestry"]
    assert out[0].window[PAIRS[0]].evidence == "unknown"
    assert kinds(out, PAIRS[0]) == ["diverged"]


def test_an_unknown_head_header_fails_closed_under_window():
    """Two different heads, one of whose own header never arrived: no walk, no agreement."""
    c = blocks(3)
    ghost = Blk(3, c[2].slot + 20, c[2], "ghost")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[2], "haskell-node-2": c[2]})
    r = Round(
        1,
        run.t,
        {"haskell-node-1": NodeSample(ghost.tip), "haskell-node-2": NodeSample(c[2].tip)},
        False,
        2,
        (),
    )
    run.rounds.append(r)
    run.out.extend(run.ev.ingest(r))
    out = run.finish()
    assert wkinds(out, PAIRS[0]) == ["agree", "unknown_ancestry"]


def test_genesis_against_a_head_more_than_2160_slots_up_fails_under_window():
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": Blk(9, 2160, None), "haskell-node-2": None})
    run.round({"haskell-node-1": Blk(9, 2161, None), "haskell-node-2": None})
    out = run.finish()
    assert wkinds(out, PAIRS[0]) == ["agree", "outside_window"]
    assert [e.window[PAIRS[0]].match for e in out] == ["origin", None]
    assert [e.window[PAIRS[0]].depth for e in out] == [2160, 2161]


def test_two_chains_from_genesis_meet_at_genesis():
    a = blocks(3, fork="a")
    b = blocks(3, fork="b")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": a[2], "haskell-node-2": b[2]})
    out = run.finish()
    assert wkinds(out, PAIRS[0]) == ["agree"]
    assert out[0].window[PAIRS[0]].match == "fork" and out[0].window[PAIRS[0]].depth == 41


def test_unconfirmed_is_a_diagnostic_under_window_and_a_failure_under_strict():
    """A vibe head on top of the Haskell tip that no Haskell node adopts: validity is the 0.9/0.11 differentials' job."""
    c = blocks(5)
    junk = Blk(5, c[4].slot + 1, c[4], "junk")
    rows = [{"haskell-node-1": c[4], "haskell-node-2": c[4], "vibe": c[4]}]
    rows += [{"haskell-node-1": c[4], "haskell-node-2": c[4], "vibe": junk}] * 4
    d, _ = _verdicts(rows)
    assert d["classes"]["vibe"]["failures"] == {"unconfirmed": 4}
    assert d["verdicts"]["strict"]["ok"] is False
    w = d["window"]["classes"]["vibe"]
    assert w["agreed"] == w["rounds"] == 5 and w["unconfirmed"] == 4
    assert d["verdict"]["ok"] is True


def test_the_rule_option_selects_the_verdict_and_the_exit_status(tmp_path):
    c = blocks(5)
    a5, b5 = Blk(5, c[4].slot + 20, c[4], "a"), Blk(5, c[4].slot + 20, c[4], "b")
    rows = [{"haskell-node-1": b, "haskell-node-2": b, "vibe": b} for b in c]
    rows += [{"haskell-node-1": a5, "haskell-node-2": b5, "vibe": a5}] * 2
    rows += [{"haskell-node-1": a5, "haskell-node-2": a5, "vibe": a5}]
    _, rounds = _verdicts(rows)
    samples = tmp_path / "samples.jsonl"
    samples.write_text("".join(r.to_json() + "\n" for r in rounds))
    nodes = [a for n in NODES for a in ("--node", f"{n.name}={n.kind}:n2n:{n.target}")]
    base = ["replay", "--samples", str(samples), "--grace", "0", *nodes]
    assert tipmon.main([*base, "--out", str(tmp_path / "w.json")]) == 0
    assert tipmon.main([*base, "--rule", "strict", "--out", str(tmp_path / "s.json")]) == 1
    w = json.loads((tmp_path / "w.json").read_text())
    s = json.loads((tmp_path / "s.json").read_text())
    assert w["verdict_rule"] == "window" and s["verdict_rule"] == "strict"
    assert w["verdicts"] == s["verdicts"]  # both judgements, whichever decides
    assert w["classes"] == s["classes"] and w["window"] == s["window"]


def test_a_sampled_run_has_only_the_strict_judgement():
    """Format-1 (sampled) rounds replay with the sampled rule, which has only strict."""
    cli = [
        NodeSpec.parse("haskell-node-1=haskell:n2n:h1:3001"),
        NodeSpec.parse("haskell-node-2=haskell:n2n:h2:3001"),
    ]
    t = Tip(100, 5, "0x" + "ab" * 32)
    rounds = [Round(i, 1000.0 + i, {n.name: NodeSample(t) for n in cli}) for i in range(5)]
    d = replay(rounds, cli, grace_s=0.0, haskell_control=True)
    assert d["rule"] == "sampled" and d["verdict_rule"] == "strict"
    assert d["window"] is None and list(d["verdicts"]) == ["strict"]


def test_the_live_agreement_report_follows_the_verdict_rule():
    c = blocks(5)
    a5, b5 = Blk(5, c[4].slot + 20, c[4], "a"), Blk(5, c[4].slot + 20, c[4], "b")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": a5, "haskell-node-2": b5})
    for rule, agreed in (("window", True), ("strict", False)):
        mon = TipMon(
            [H1, H2], lambda n: None, clock=lambda: 1000.0, started=1000.0, verdict_rule=rule
        )
        mon.ingest(run.rounds[0])
        assert mon.agreement().agreed is agreed, rule


def test_an_unknown_verdict_rule_is_refused():
    with pytest.raises(ValueError, match="unknown verdict rule"):
        TipMon([H1, H2], lambda n: None, clock=lambda: 0.0, verdict_rule="lenient")


def test_the_soak_report_embeds_both_verdicts_and_the_window_counts(tmp_path):
    """The m7.0.13 report (memsampler report --tip-summary) carries the window judgement too."""
    from vibe.tools.oracle import memsampler

    c = blocks(6)
    d, _ = _verdicts([{"haskell-node-1": b, "haskell-node-2": b, "vibe": b} for b in c])
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(d))
    got = memsampler._tip_agreement(path)
    assert got["verdict_rule"] == "window" and set(got["verdicts"]) == {"window", "strict"}
    assert got["window_classes"]["vibe"]["agreed"] == 6


# ---------------------------------------------------------------------------
# The window rule under adversarial review (m7.0.7b follow-up): each test
# below kills a mutant of the window comparison, the ancestor search, the
# start-up gate or the rule switch that the tests above let live.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["invalid_header", "protocol", "handshake", "no_intersection"])
def test_a_node_that_misbehaves_before_its_first_head_is_judged_from_then(kind):
    """Only not-yet-up failures (unreachable, timeout, syncing) are start-up; misbehaviour counts."""
    c = blocks(10)
    bad = NodeSample(None, kind, "the node answered, wrongly")
    rows = [
        {"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i] if i >= 3 else bad}
        for i in range(10)
    ]
    d, _ = _verdicts(rows)
    w = d["window"]
    assert w["startup"]["first_reachable"]["vibe"] == 0.0
    assert w["classes"]["vibe"]["not_started"] == 0
    assert w["classes"]["vibe"]["failures"] == {kind: 3}
    assert d["verdict"]["ok"] is False


@pytest.mark.parametrize("kind", ["unreachable", "timeout", "syncing"])
def test_a_node_not_up_yet_before_its_first_head_is_not_judged(kind):
    c = blocks(10)
    down = NodeSample(None, kind, "not up yet")
    rows = [
        {"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i] if i >= 3 else down}
        for i in range(10)
    ]
    d, _ = _verdicts(rows)
    assert d["window"]["startup"]["first_reachable"]["vibe"] == 3.0
    assert d["window"]["classes"]["vibe"]["not_started"] == 3
    assert d["verdict"]["ok"] is True, d["verdict"]


def test_the_startup_gate_holds_with_the_lookahead():
    """With a 10 s lookahead a later round is recorded before an earlier one is judged."""
    c = blocks(20)
    down = NodeSample(None, "unreachable", "connection refused")
    rows = [
        {"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i] if i >= 4 else down}
        for i in range(20)
    ]
    d, _ = _verdicts(rows, grace_s=10.0)
    w = d["window"]["classes"]["vibe"]
    assert w["not_started"] == 4 and w["failures"] == {}
    assert d["verdict"]["ok"] is True, d["verdict"]


def test_a_node_first_reachable_exactly_at_the_startup_timeout_is_in_time():
    c = blocks(10)
    down = NodeSample(None, "unreachable", "connection refused")
    rows = [
        {"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i] if i >= 5 else down}
        for i in range(10)
    ]
    d, _ = _verdicts(rows, startup_timeout_s=5.0)
    assert d["window"]["startup"]["first_reachable"]["vibe"] == 5.0
    assert d["window"]["classes"]["vibe"]["not_started"] == 5
    assert d["verdict"]["ok"] is True, d["verdict"]


def test_a_vibe_round_under_window_needs_every_haskell_node():
    """Agreeing with one Haskell node is not a vibe round that agrees."""
    c = blocks(10)
    down = NodeSample(None, "unreachable", "connection refused")
    rows = [{"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i]} for i in range(10)]
    rows[6]["haskell-node-2"] = down
    d, _ = _verdicts(rows)
    v = d["window"]["classes"]["vibe"]
    assert v["rounds"] == 10 and v["agreed"] == 9 and v["failures"] == {"unreachable": 1}
    assert d["window"]["pairs"]["haskell-node-1|vibe"]["agreed"] == 10


def test_skipped_rounds_are_missing_under_window_too():
    c = blocks(3)
    run = Run()
    run.round({"haskell-node-1": c[0], "haskell-node-2": c[0], "vibe": c[0]})
    run.round({"haskell-node-1": c[1], "haskell-node-2": c[1], "vibe": c[1]}, dt=30.0)
    run.round({"haskell-node-1": c[2], "haskell-node-2": c[2], "vibe": c[2]})
    mon = TipMon(NODES, lambda n: None, started=1000.0, clock=lambda: 1000.0, grace_s=0.0)
    for r in run.rounds:
        mon.ingest(r)
    mon.finish()
    d = mon.summary.to_dict(2000.0)
    assert d["classes"]["vibe"]["failures"] == {"missing": 29}
    assert d["window"]["classes"]["vibe"]["failures"] == {"missing": 29}
    assert d["verdict"]["ok"] is False


def test_an_unknown_ancestry_is_a_failure_of_the_verdict():
    c = blocks(4)
    rows = [{"haskell-node-1": c[3], "haskell-node-2": c[1]}]
    run = Run(nodes=[H1, H2])
    run.published.add(c[2].hash)
    for heads in rows:
        run.round(heads)
    out = run.finish()
    assert out[0].window[PAIRS[0]].ok is False
    mon = TipMon(
        [H1, H2], lambda n: None, started=1000.0, clock=lambda: 1000.0, haskell_control=True
    )
    for r in run.rounds:
        mon.ingest(r)
    mon.finish()
    v = mon.summary.verdict()
    assert v["ok"] is False and v["control_agreed"] is False


def test_two_chains_from_genesis_meet_there_when_one_walk_arrives_first():
    a = blocks(3, fork="a")  # slots 1, 21, 41
    b0 = Blk(0, 7, None, "b")
    b1 = Blk(1, 30, b0, "b")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": a[2], "haskell-node-2": b1})
    out = run.finish()
    r = out[0].window[PAIRS[0]]
    assert (r.kind, r.match, r.depth) == ("agree", "fork", 41)


def test_a_node_behind_on_the_same_chain_is_an_ancestor_match():
    c = blocks(5)
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": c[4], "haskell-node-2": c[2]})
    out = run.finish()
    r = out[0].window[PAIRS[0]]
    assert (r.kind, r.match, r.depth) == ("agree", "ancestor", 40)


def test_the_walk_stops_a_window_below_the_higher_head():
    """A fork deeper than the window is outside it, though headers below the window never arrived."""
    base = blocks(2)
    one = blocks(120, start=base[-1], fork="one")
    two = blocks(120, start=base[-1], fork="two")
    run = Run(nodes=[H1, H2])
    run.published.update({one[0].hash, two[0].hash})  # never delivered
    run.round({"haskell-node-1": one[-1], "haskell-node-2": two[-1]})
    out = run.finish()
    assert wkinds(out, PAIRS[0]) == ["outside_window"]


def test_a_head_one_slot_below_the_window_is_outside_without_a_walk():
    """The lower head is 2161 slots down: the walk stops at once, needing no header below the window."""
    g = Blk(0, 1, None)
    p = Blk(1, 2, g)
    q = Blk(2, 3, p)  # never delivered: a walk below the window would need it
    x = Blk(3, 2 + 2161, q)
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": p, "haskell-node-2": p})
    run.published.add(q.hash)
    run.round({"haskell-node-1": x, "haskell-node-2": p})
    out = run.finish()
    assert wkinds(out, PAIRS[0]) == ["agree", "outside_window"]


def test_a_same_slot_fork_deeper_than_the_window_reports_its_depth():
    base = Blk(0, 1, None)
    x = Blk(1, 1 + 2161, base, "x")
    y = Blk(1, 1 + 2161, base, "y")
    run = Run(nodes=[H1, H2])
    run.round({"haskell-node-1": x, "haskell-node-2": y})
    out = run.finish()
    r = out[0].window[PAIRS[0]]
    assert (r.kind, r.depth) == ("outside_window", 2161)


def test_replay_passes_the_startup_timeout(tmp_path):
    c = blocks(12)
    down = NodeSample(None, "unreachable", "connection refused")
    rows = [
        {"haskell-node-1": c[i], "haskell-node-2": c[i], "vibe": c[i] if i >= 8 else down}
        for i in range(12)
    ]
    _, rounds = _verdicts(rows)
    samples = tmp_path / "samples.jsonl"
    samples.write_text("".join(r.to_json() + "\n" for r in rounds))
    nodes = [a for n in NODES for a in ("--node", f"{n.name}={n.kind}:n2n:{n.target}")]
    base = ["replay", "--samples", str(samples), "--grace", "0", *nodes]
    assert tipmon.main([*base, "--out", str(tmp_path / "a.json")]) == 0
    assert tipmon.main([*base, "--startup-timeout", "5", "--out", str(tmp_path / "b.json")]) == 1
    assert (
        json.loads((tmp_path / "b.json").read_text())["window"]["startup"]["startup_timeout_s"]
        == 5.0
    )


def test_run_passes_the_rule_and_the_startup_timeout(tmp_path, monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def fake(*args, **kw):
        seen.update(kw)
        raise Stop

    class NoFollowers:
        def __init__(self, *args, **kw):
            pass

        def start(self):
            return self

    monkeypatch.setattr(tipmon, "TipMon", fake)
    monkeypatch.setattr(tipmon, "FollowerPool", NoFollowers)
    nodes = [
        "--node",
        "haskell-node-1=haskell:n2n:h1:3001",
        "--node",
        "haskell-node-2=haskell:n2n:h2:3001",
    ]
    argv = ["run", *nodes, "--out", str(tmp_path), "--rule", "strict", "--startup-timeout", "7"]
    with pytest.raises(Stop):
        tipmon.main(argv)
    assert seen["verdict_rule"] == "strict" and seen["startup_timeout_s"] == 7.0


# ---------------------------------------------------------------------------
# The window rule: an unconfirmed vibe head may last at most the window
# ---------------------------------------------------------------------------


def hchain(slots, start=None, fork="a"):
    """A Haskell chain with its blocks at the given slots."""
    out, prev = [], start
    for s in slots:
        b = Blk(0 if prev is None else prev.block + 1, s, prev, fork)
        out.append(b)
        prev = b
    return out


def junk_on(b):
    """A block on top of ``b`` that no Haskell node adopts (rejected, or garbage)."""
    return Blk(b.block + 1, b.slot + 1, b, "junk")


def held(haskell):
    """Each round, vibe keeps a block the Haskell nodes never adopt on top of their tip."""
    return [{"haskell-node-1": h, "haskell-node-2": h, "vibe": junk_on(h)} for h in haskell]


def episodes(d):
    return d["window"]["unconfirmed_episodes"]


def test_an_unconfirmed_vibe_head_confirmed_within_the_window_agrees():
    """For 2000 slots vibe's head is unconfirmed, then the Haskell nodes adopt its block."""
    h = hchain([1, 501, 1001, 1501, 2001])
    rows = held(h)
    j = junk_on(h[-1])
    rows += [{"haskell-node-1": j, "haskell-node-2": j, "vibe": j}]
    run = Run()
    for heads in rows:
        run.round(heads)
    out = run.finish()
    assert wkinds(out, PAIRS[1]) == wkinds(out, PAIRS[2]) == ["agree"] * 6
    assert kinds(out, PAIRS[1]) == ["unconfirmed"] * 5 + ["agree"]
    d, _ = _verdicts(rows)
    assert d["verdict"]["ok"] is True
    assert d["window"]["classes"]["vibe"]["unconfirmed"] == 5
    assert episodes(d) == {"vibe": {"count": 1, "max_slots": 2000, "max_seconds": 4.0}}


def test_a_block_held_on_top_of_the_haskell_tip_past_2160_slots_fails_under_window():
    """The review gap: vibe always one rejected block ahead "agrees" forever without the episode rule."""
    h = hchain([1, 1001, 2161, 2162, 3000])  # 0, 1000, 2160, 2161, 2999 slots in
    rows = held(h)
    run = Run()
    for heads in rows:
        run.round(heads)
    out = run.finish()
    expect = ["agree"] * 3 + ["unconfirmed_too_long"] * 2
    assert wkinds(out, PAIRS[1]) == wkinds(out, PAIRS[2]) == expect
    assert wkinds(out, PAIRS[0]) == ["agree"] * 5
    assert all(e.window[PAIRS[1]].unconfirmed for e in out)
    # Strict is unchanged: every round of the held block is ``unconfirmed``.
    assert kinds(out, PAIRS[1]) == kinds(out, PAIRS[2]) == ["unconfirmed"] * 5
    assert "unconfirmed_too_long" in tipmon.FAILURE_KINDS
    d, _ = _verdicts(rows)
    assert d["verdict_rule"] == "window" and d["verdict"]["ok"] is False
    assert d["window"]["classes"]["vibe"]["failures"] == {"unconfirmed_too_long": 2}
    assert d["verdict"]["reasons"] == ["vibe: 2 of 5 rounds did not agree"]
    assert d["classes"]["vibe"]["failures"] == {"unconfirmed": 5}
    assert d["verdicts"]["strict"]["ok"] is False
    assert episodes(d) == {"vibe": {"count": 1, "max_slots": 2999, "max_seconds": 4.0}}


def test_an_unconfirmed_episode_of_exactly_2160_slots_agrees():
    h = hchain([7, 2167])
    run = Run()
    for heads in held(h):
        run.round(heads)
    assert wkinds(run.finish(), PAIRS[1]) == ["agree", "agree"]
    d, _ = _verdicts(held(h))
    assert d["verdict"]["ok"] is True
    assert episodes(d)["vibe"]["max_slots"] == 2160


def test_an_unconfirmed_episode_that_ends_and_restarts_is_measured_afresh():
    h = hchain([1, 1001, 2001, 2002, 3002, 4002])
    rows = held(h[:3])
    rows += [{"haskell-node-1": h[3], "haskell-node-2": h[3], "vibe": h[3]}]  # confirmed
    rows += held(h[4:])
    run = Run()
    for heads in rows:
        run.round(heads)
    out = run.finish()
    assert wkinds(out, PAIRS[1]) == ["agree"] * 6
    d, _ = _verdicts(rows)
    assert d["verdict"]["ok"] is True
    assert episodes(d) == {"vibe": {"count": 2, "max_slots": 2000, "max_seconds": 2.0}}


def test_a_round_without_a_vibe_head_does_not_end_an_unconfirmed_episode():
    """Dropping the connection is no way out: the episode runs on until a confirmed head."""
    h = hchain([1, 1001, 2001, 2201])
    rows = held(h)
    rows[2]["vibe"] = NodeSample(None, "unreachable", "connection refused")
    run = Run()
    for heads in rows:
        run.round(heads)
    out = run.finish()
    assert wkinds(out, PAIRS[1]) == ["agree", "agree", "unreachable", "unconfirmed_too_long"]


def test_the_episode_is_measured_on_the_latest_haskell_tip():
    """The latest Haskell tip is the highest Haskell head of the round."""
    h = hchain([1, 1001, 2162])
    rows = held(h[:2])
    rows += [{"haskell-node-1": h[1], "haskell-node-2": h[2], "vibe": junk_on(h[2])}]
    run = Run()
    for heads in rows:
        run.round(heads)
    out = run.finish()
    assert out[2].window[PAIRS[1]].depth == 1162  # within the window of haskell-node-1
    assert wkinds(out, PAIRS[1])[2] == wkinds(out, PAIRS[2])[2] == "unconfirmed_too_long"


def test_runs_without_an_unconfirmed_head_are_unaffected():
    c = blocks(200)  # 4000 slots
    d, _ = _verdicts(
        [{"haskell-node-1": b, "haskell-node-2": b} for b in c],
        nodes=[H1, H2],
        haskell_control=True,
    )
    assert d["verdict"]["ok"] is True and episodes(d) == {}
    d, _ = _verdicts([{"haskell-node-1": b, "haskell-node-2": b, "vibe": b} for b in c])
    assert d["verdict"]["ok"] is True
    assert episodes(d) == {"vibe": {"count": 0, "max_slots": 0, "max_seconds": 0.0}}


def test_replay_judges_unconfirmed_episodes_as_the_live_monitor_did(tmp_path):
    h = hchain([1, 1001, 2001, 2002, 3002, 4002, 4500])
    rows = held(h[:3])
    rows += [{"haskell-node-1": h[3], "haskell-node-2": h[3], "vibe": h[3]}]
    rows += held(h[3:])  # restarts at 2002, 2498 slots by 4500
    d, rounds = _verdicts(rows)
    assert d["verdict"]["ok"] is False
    assert d["window"]["classes"]["vibe"]["failures"] == {"unconfirmed_too_long": 1}
    lines = [r.to_json() for r in rounds]
    again = replay(read_rounds(lines), NODES, grace_s=0.0)
    assert again["window"] == d["window"] and again["verdicts"] == d["verdicts"]
    assert again["verdict"] == d["verdict"]
