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
    assert d["format"] == tipmon.SUMMARY_FORMAT == 2


def test_replay_refuses_samples_that_mix_formats():
    c = blocks(2)
    r2 = Round(0, 1.0, {"haskell-node-1": NodeSample(c[0].tip)}, False, 2, (c[0].row,))
    r1 = Round(1, 2.0, {"haskell-node-1": NodeSample(c[1].tip)})
    with pytest.raises(ValueError, match="mix formats"):
        replay([r2, r1], [H1, H2])


def test_an_unknown_samples_format_is_refused():
    with pytest.raises(ValueError, match="unknown samples format"):
        Round.from_dict({"round": 0, "ts": 1.0, "nodes": {}, "format": 3})


def test_the_rule_follows_the_node_methods():
    assert tipmon.rule_for(NODES) == "ancestry"
    cli = NodeSpec.parse("haskell-node-1=haskell:cli:/sockets/haskell-node-1/node.socket")
    assert tipmon.rule_for([cli]) == "sampled"
    with pytest.raises(ValueError, match="do not mix"):
        tipmon.rule_for([cli, V])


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


def test_the_verdict_rules_hold_under_the_ancestry_rule():
    c = blocks(6)
    ok_rows = [{"haskell-node-1": b, "haskell-node-2": b, "vibe": b} for b in c]
    mon, _ = _mon_rounds(ok_rows, grace_s=0.0)
    assert mon.summary.verdict()["ok"] is True
    silent = [{"haskell-node-1": b, "haskell-node-2": b, "vibe": None} for b in c]
    mon, _ = _mon_rounds(silent, grace_s=0.0)
    v = mon.summary.verdict()
    assert v["ok"] is False and v["vibe_observed"] is False
    control = [{"haskell-node-1": b, "haskell-node-2": b} for b in c]
    mon, _ = _mon_rounds(control, nodes=[H1, H2], grace_s=0.0, haskell_control=True)
    assert (
        mon.summary.verdict()["ok"] is True and mon.summary.verdict()["run"] == "haskell-control"
    )
    mon, _ = _mon_rounds(control, nodes=[H1, H2], grace_s=0.0)
    assert mon.summary.verdict()["ok"] is False  # a run without vibe fails closed


def test_the_stored_m7_0_7_samples_still_replay_with_the_sampled_rule():
    from pathlib import Path

    recorded = Path(__file__).parent / "recorded" / "samples.jsonl"
    rounds = read_rounds(recorded.read_text().splitlines())
    nodes = [
        NodeSpec.parse("haskell-node-1=haskell:cli:/sockets/haskell-node-1/node.socket"),
        NodeSpec.parse("haskell-node-2=haskell:cli:/sockets/haskell-node-2/node.socket"),
        NodeSpec.parse("vibe-uv-standin=vibe:ping:vibe-uv-standin:3001"),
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
