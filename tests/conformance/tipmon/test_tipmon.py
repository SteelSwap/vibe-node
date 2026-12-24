"""The devnet tip monitor (m7.0.7, VNODE-462): agreement rule, fail-closed paths, watchdog.

Docker-free. The tip parsers are checked against tips the 11.2.4 binaries
printed (``tests/conformance/toolbox/recorded/``: ``cardano-cli query tip``
and ``cardano-cli ping --mode tip`` of the same block). The watchdog numbers
are checked against ``Testnet.ChainWatchdog``'s definitions
(vendor/cardano-node/cardano-testnet/src/Testnet/ChainWatchdog.hs:63-76) and
``computeStabilityWindow`` (cardano-ledger StabilityWindow.hs:18-21). The
agreement rule is checked on constructed and recorded round sequences.
"""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from vibe.tools.oracle import tipmon
from vibe.tools.oracle.tipmon import (
    GENESIS_TIP,
    CliProbe,
    Evaluator,
    Horizon,
    NodeSample,
    NodeSpec,
    Round,
    StallWatchdog,
    Tip,
    TipMon,
    chain_forecast_horizon,
    chain_stall_timeout,
    compute_stability_window,
    read_rounds,
    replay,
)
from vibe.tools.oracle.toolbox import parse_ping_tip, parse_query_tip
from vibe.tools.oracle.types import TipMonitor

TOOLBOX = Path(__file__).parent.parent / "toolbox" / "recorded"
RECORDED = Path(__file__).parent / "recorded"
REPO = Path(__file__).resolve().parents[3]

H1 = NodeSpec("haskell-node-1", "haskell", "cli", "/sockets/haskell-node-1/node.socket")
H2 = NodeSpec("haskell-node-2", "haskell", "cli", "/sockets/haskell-node-2/node.socket")
V = NodeSpec("vibe", "vibe", "ping", "vibe-uv-standin:3001")
NODES = [H1, H2, V]


def tip(slot: int, block: int, tag: str = "a") -> Tip:
    """A fake tip whose hash names its chain (``tag``) and height."""
    return Tip(slot, block, f"0x{tag}{block:x}")


def ok(t: Tip) -> NodeSample:
    return NodeSample(t)


def rounds_from(rows: list[dict[str, NodeSample]], start: float = 1000.0, step: float = 1.0):
    return [Round(i, start + i * step, row) for i, row in enumerate(rows)]


def evaluate(rows, nodes=NODES, grace=3.0, **kw):
    ev = Evaluator(nodes, grace_s=grace, **kw)
    out = []
    for r in rounds_from(rows):
        out.extend(ev.ingest(r))
    out.extend(ev.finish())
    return out


# ---------------------------------------------------------------------------
# Tips from the 11.2.4 binaries
# ---------------------------------------------------------------------------


def test_query_tip_and_ping_tip_of_the_same_block_are_the_same_tip():
    """cardano-cli's hash rendered with hexStr equals ping's (no zero padding, Ping.hs:530-531)."""
    q = Tip.from_query(parse_query_tip((TOOLBOX / "query-tip.json").read_text()))
    p = Tip.from_ping(parse_ping_tip((TOOLBOX / "ping-tip.json").read_text()))
    assert q == p
    assert (q.slot, q.block) == (1096, 57)
    # The recorded hash has a 0x01 byte, which ping prints as "1".
    assert len(q.hash) < 66


def test_genesis_tips_from_both_tools_are_genesis():
    q = Tip.from_query(parse_query_tip((TOOLBOX / "query-tip-genesis.json").read_text()))
    p = Tip.from_ping(parse_ping_tip((TOOLBOX / "ping-tip-genesis.json").read_text()))
    assert q == p == GENESIS_TIP
    assert q.origin


def test_tip_to_ping_keeps_the_printed_hash():
    p = Tip.from_ping(parse_ping_tip((TOOLBOX / "ping-tip.json").read_text()))
    pt = p.to_ping(0.5)
    assert (pt.slot_no, pt.block_no, pt.hash_hex) == (p.slot, p.block, p.hash)
    assert pt.hash is None  # ambiguous rendering: fewer than 64 digits


def test_node_spec_parse():
    assert NodeSpec.parse("vibe=vibe:ping:vibe-uv-standin:3001") == V
    assert NodeSpec.parse("h=haskell:cli:/s/node.socket").target == "/s/node.socket"
    for bad in ("h", "h=haskell:cli", "h=other:cli:/s", "h=haskell:n2c:/s", "v=vibe:ping:host"):
        with pytest.raises(ValueError):
            NodeSpec.parse(bad)


# ---------------------------------------------------------------------------
# The ChainWatchdog horizon
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("k", "f", "slots"),
    [
        (2160, Fraction(1, 20), 129600),
        (2160, Fraction(1, 2), 12960),
        (10, Fraction(1, 10), 300),
        (1, Fraction(7, 10), 5),  # ceiling (3 / 0.7) = ceiling 4.28...
        (2160, Fraction(1, 1), 6480),
    ],
)
def test_stability_window_is_ceiling_3k_over_f(k, f, slots):
    assert compute_stability_window(k, f) == slots


def test_stability_window_rejects_bad_coefficients():
    for f in (Fraction(0), Fraction(-1, 2), Fraction(3, 2)):
        with pytest.raises(ValueError):
            compute_stability_window(2160, f)


def test_stall_timeout_is_twice_the_horizon_with_a_60_s_floor():
    devnet = chain_forecast_horizon(2160, Fraction(1, 20), Fraction(1, 10))
    assert devnet == 12960
    assert chain_stall_timeout(devnet) == 25920
    assert chain_stall_timeout(chain_forecast_horizon(10, Fraction(1, 10), Fraction(1, 10))) == 60


def test_horizon_from_a_create_env_genesis(tmp_path):
    """Fields as ``cardano-testnet create-env`` 11.2.4 writes them (k = 2160 default)."""
    g = tmp_path / "shelley-genesis.json"
    g.write_text(
        '{"activeSlotsCoeff": 0.05, "securityParam": 2160, "slotLength": 0.1,'
        ' "systemStart": "2026-12-22T10:00:00.5Z", "epochLength": 500}'
    )
    h = tipmon.load_horizon(g)
    assert h.stability_window_slots == 129600
    assert h.horizon_s == 12960.0
    assert h.stall_timeout_s == 25920.0
    assert h.active_slots_coeff == "1/20"
    assert h.system_start == 1797933600.5
    assert tipmon.main(["horizon", "--genesis", str(g)]) == 0


# ---------------------------------------------------------------------------
# The agreement rule
# ---------------------------------------------------------------------------


def test_same_tips_agree():
    t = tip(100, 5)
    out = evaluate([{"haskell-node-1": ok(t), "haskell-node-2": ok(t), "vibe": ok(t)}] * 3)
    assert all(r.ok and r.match == "same" for e in out for r in e.pairs.values())


def test_a_node_one_block_behind_agrees_through_history():
    t5, t6 = tip(100, 5), tip(103, 6)
    rows = [
        {"haskell-node-1": ok(t5), "haskell-node-2": ok(t5), "vibe": ok(t5)},
        {"haskell-node-1": ok(t6), "haskell-node-2": ok(t6), "vibe": ok(t5)},
    ]
    out = evaluate(rows, grace=0.0)
    r = out[1].pairs[("haskell-node-1", "vibe")]
    assert r.ok and r.match == "history" and r.slot_distance == 3


def test_a_skipped_block_is_resolved_only_by_the_lookahead():
    """Haskell went 5 -> 7 between rounds while vibe was sampled at 6."""
    t5, t6, t7 = tip(100, 5), tip(102, 6), tip(104, 7)
    rows = [
        {"haskell-node-1": ok(t5), "haskell-node-2": ok(t5), "vibe": ok(t5)},
        {"haskell-node-1": ok(t7), "haskell-node-2": ok(t7), "vibe": ok(t6)},
        {"haskell-node-1": ok(t7), "haskell-node-2": ok(t7), "vibe": ok(t7)},
    ]
    strict = evaluate(rows, grace=0.0)
    assert strict[1].pairs[("haskell-node-1", "vibe")].kind == "diverged"
    relaxed = evaluate(rows, grace=1.0)
    r = relaxed[1].pairs[("haskell-node-1", "vibe")]
    assert r.ok and r.match == "lookahead"


def test_two_forks_are_divergence_whatever_the_lookahead():
    rows = [
        {
            "haskell-node-1": ok(tip(100 + i, 5 + i, "a")),
            "haskell-node-2": ok(tip(101 + i, 5 + i, "b")),
        }
        for i in range(20)
    ]
    out = evaluate(rows, nodes=[H1, H2], grace=10.0)
    assert [e.pairs[("haskell-node-1", "haskell-node-2")].kind for e in out] == ["diverged"] * 20


def test_in_history_but_more_than_2160_slots_apart_fails():
    old = tip(100, 5)
    rows = [{"haskell-node-1": ok(old), "haskell-node-2": ok(old)}]
    rows += [{"haskell-node-1": ok(tip(100 + 3000, 6)), "haskell-node-2": ok(old)}]
    out = evaluate(rows, nodes=[H1, H2], grace=0.0)
    r = out[1].pairs[("haskell-node-1", "haskell-node-2")]
    assert (r.ok, r.kind, r.match, r.slot_distance) == (False, "slot_distance", "history", 3000)
    # At exactly 2160 it agrees (criterion 7: "within 2160 slots").
    rows[1] = {"haskell-node-1": ok(tip(100 + 2160, 6)), "haskell-node-2": ok(old)}
    assert (
        evaluate(rows, nodes=[H1, H2], grace=0.0)[1].pairs[("haskell-node-1", "haskell-node-2")].ok
    )


def test_genesis_is_an_ancestor_within_the_window():
    rows = [
        {"haskell-node-1": ok(tip(50, 1)), "haskell-node-2": ok(GENESIS_TIP)},
        {"haskell-node-1": ok(tip(5000, 9)), "haskell-node-2": ok(GENESIS_TIP)},
    ]
    out = evaluate(rows, nodes=[H1, H2], grace=0.0)
    kinds = [e.pairs[("haskell-node-1", "haskell-node-2")] for e in out]
    assert (kinds[0].ok, kinds[0].match) == (True, "origin")
    assert kinds[1].kind == "slot_distance"


def test_vibe_vibe_pairs_are_not_judged():
    v2 = NodeSpec("vibe-2", "vibe", "ping", "v2:3001")
    ev = Evaluator([H1, V, v2])
    assert ev.pairs == [("haskell-node-1", "vibe"), ("haskell-node-1", "vibe-2")]


def test_history_is_bounded_by_the_slot_window():
    ev = Evaluator([H1, H2], grace_s=0.0, window_slots=100)
    for i in range(1000):
        t = tip(i * 10, i)
        ev.ingest(Round(i, 1000.0 + i, {"haskell-node-1": ok(t), "haskell-node-2": ok(t)}))
    assert all(len(s) <= 12 for s in ev.seen.values())


# ---------------------------------------------------------------------------
# Fail closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["unreachable", "timeout", "parse"])
def test_a_failed_node_is_a_failure_never_agreement(kind):
    t = tip(100, 5)
    bad = NodeSample(None, kind, "x")
    out = evaluate([{"haskell-node-1": ok(t), "haskell-node-2": ok(t), "vibe": bad}], grace=0.0)
    pairs = out[0].pairs
    assert pairs[("haskell-node-1", "vibe")].kind == kind
    assert pairs[("haskell-node-2", "vibe")].kind == kind
    assert pairs[("haskell-node-1", "haskell-node-2")].ok  # the control is unaffected


def test_a_node_missing_from_a_round_is_a_failure():
    t = tip(100, 5)
    out = evaluate([{"haskell-node-1": ok(t), "haskell-node-2": ok(t)}], grace=0.0)
    assert out[0].pairs[("haskell-node-1", "vibe")].kind == "missing"


def test_a_gap_between_rounds_counts_the_skipped_rounds_as_missing():
    t = tip(100, 5)
    row = {"haskell-node-1": ok(t), "haskell-node-2": ok(t), "vibe": ok(t)}
    ev = Evaluator(NODES, grace_s=0.0, interval_s=1.0, probe_timeout_s=5.0)
    rounds = [Round(0, 1000.0, row), Round(1, 1001.0, row), Round(2, 1031.0, row)]
    out = [e for r in rounds for e in ev.ingest(r)]
    assert [e.missing_before for e in out] == [0, 0, 29]
    s = tipmon.Summary(ev, horizon=None, started=1000.0)
    for e in out:
        s.add(e)
    d = s.to_dict(1031.0)
    assert d["classes"]["vibe"]["rounds"] == 32
    assert d["classes"]["vibe"]["failures"] == {"missing": 29}
    assert d["verdict"]["ok"] is False


def test_probe_classifies_every_failure():
    node = H1

    def runner(result):
        def run(argv, **kw):
            if isinstance(result, BaseException):
                raise result
            return result

        return run

    def cp(rc, out="", err=""):
        return subprocess.CompletedProcess([], rc, out, err)

    query = (TOOLBOX / "query-tip.json").read_text()
    cases = [
        (cp(0, query), None),
        (cp(1, "", "cardano-cli: Network.Socket.connect: does not exist\n"), "unreachable"),
        (subprocess.TimeoutExpired("cardano-cli", 5), "timeout"),
        (FileNotFoundError("cardano-cli"), "unreachable"),
        (cp(0, "not json"), "parse"),
        (cp(0, '{"era": "Conway", "hash": "ab"}'), "parse"),
    ]
    for result, kind in cases:
        s = CliProbe(42, run=runner(result))(node)
        assert s.error == kind, (result, s)
        assert (s.tip is None) == (kind is not None)


def test_ping_resolves_the_name_first():
    seen = []

    def run(argv, **kw):
        seen.append(argv[-1])
        return subprocess.CompletedProcess([], 0, (TOOLBOX / "ping-tip.json").read_text(), "")

    s = CliProbe(42, run=run, resolve=lambda h, p: f"192.0.2.4:{p}")(V)
    assert s.tip is not None and seen == ["192.0.2.4:3001"]

    def nxdomain(host, port):
        raise OSError("Name or service not known")

    s = CliProbe(42, run=run, resolve=nxdomain)(V)
    assert s.error == "unreachable" and "vibe-uv-standin" in s.detail
    assert tipmon._resolve("127.0.0.1", 3001) == "127.0.0.1:3001"


def test_probe_command_lines():
    p = CliProbe(42)
    assert p.argv(H1) == [
        "cardano-cli",
        "query",
        "tip",
        "--socket-path",
        "/sockets/haskell-node-1/node.socket",
        "--testnet-magic",
        "42",
    ]
    assert p.argv(V)[1:4] == ["ping", "--mode", "tip"]
    assert p.argv(V)[-3:] == ["--network-magic", "42", "vibe-uv-standin:3001"]


def test_a_crashing_probe_is_a_failure():
    def probe(node):
        raise RuntimeError("boom")

    mon = TipMon([H1, H2], probe, grace_s=0.0)
    mon.poll()
    assert mon.agreement().agreed is False
    assert isinstance(mon, TipMonitor)


def test_agreement_before_any_sample_fails_closed():
    mon = TipMon([H1, H2], lambda n: NodeSample(tip(1, 1)))
    rep = mon.agreement()
    assert rep.agreed is False and rep.reason == "no sample yet"
    assert mon.sample()["haskell-node-1"].slot_no == 1
    assert mon.agreement().agreed is True


# ---------------------------------------------------------------------------
# The stall watchdog (chainStallWatchdog)
# ---------------------------------------------------------------------------


def test_watchdog_trips_at_the_stall_timeout_after_the_last_height_change():
    wd = StallWatchdog("n", 60.0, start=0.0)
    assert wd.observe(1, tip(10, 1)) is None  # baseline
    assert wd.observe(5, tip(12, 2)) is None  # height change: clock restarts at 5
    for t in range(6, 65):
        assert wd.observe(t, tip(12, 2)) is None
    trip = wd.observe(65, tip(12, 2))
    assert trip is not None and trip.elapsed_s == 60 and trip.last_block == 2
    assert wd.observe(66, tip(12, 2)) is None  # latched
    assert wd.observe(67, tip(13, 3)) is None  # re-armed by the next block
    assert wd.observe(127, None) is not None


def test_watchdog_failures_and_genesis_keep_the_clock_running():
    wd = StallWatchdog("n", 60.0, start=0.0)
    assert wd.observe(10, GENESIS_TIP) is None
    assert wd.observe(30, None) is None
    trip = wd.observe(60, None)
    assert trip is not None and trip.last_block is None  # "No chain state update was observed"


def test_watchdog_ignores_a_reorg_at_the_same_height():
    wd = StallWatchdog("n", 60.0, start=0.0)
    wd.observe(0, tip(10, 4, "a"))
    assert wd.observe(30, tip(11, 4, "b")) is None
    assert wd.observe(60, tip(11, 4, "b")) is not None


def test_watchdog_counts_a_height_decrease_as_activity():
    wd = StallWatchdog("n", 60.0, start=0.0)
    wd.observe(0, tip(10, 4))
    assert wd.observe(50, tip(5, 2)) is None  # replay after a restart (ChainWatchdog.hs:115-120)
    assert wd.observe(100, tip(5, 2)) is None
    assert wd.observe(110, tip(5, 2)) is not None


def test_watchdog_starts_no_earlier_than_system_start():
    h = Horizon(10, "1/10", "1/10", 5000.0, 300, 30.0, 60.0)
    mon = TipMon([H1, H2], lambda n: NodeSample(None, "unreachable"), horizon=h, started=1000.0)
    assert {w.last_advance for w in mon.summary.watchdogs.values()} == {5000.0}


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------


def _run_fake(rows, nodes=NODES, horizon=None, **kw):
    it = iter(rows)
    clock_t = [1000.0]

    def clock():
        return clock_t[0]

    current: dict[str, NodeSample] = {}

    def probe(node):
        return current.get(node.name, tipmon.MISSING)

    sunk: list[Round] = []
    mon = TipMon(nodes, probe, horizon=horizon, clock=clock, sink=sunk.append, **kw)
    for row in it:
        current.clear()
        current.update(row)
        mon.poll()
        clock_t[0] += 1.0
    mon.finish()
    return mon, sunk


def test_summary_of_a_stopped_vibe_reports_a_failure_span():
    rows = []
    for i in range(30):
        t = tip(100 + 2 * i, 5 + i)
        rows.append(
            {
                "haskell-node-1": ok(t),
                "haskell-node-2": ok(t),
                "vibe": ok(t) if i < 20 else NodeSample(None, "unreachable", "stopped"),
            }
        )
    mon, sunk = _run_fake(rows, grace_s=2.0)
    d = mon.summary.to_dict(1030.0)
    assert d["classes"]["control"] == {
        "rounds": 30,
        "agreed": 30,
        "ratio": 1.0,
        "max_slot_distance": 0,
        "failures": {},
        "match": {},
    }
    assert d["classes"]["vibe"]["agreed"] == 20
    assert d["classes"]["vibe"]["failures"] == {"unreachable": 10}
    assert d["spans"]["vibe"] == [
        {
            "start": 1020.0,
            "end": 1029.0,
            "duration_s": 9.0,
            "rounds": 10,
            "kinds": {"unreachable": 10},
        }
    ]
    assert d["verdict"] == {
        "run": "vibe",
        "vibe_observed": True,
        "vibe_agreed": False,
        "control_agreed": True,
        "watchdog_ok": True,
        "ok": False,
        "reasons": ["vibe: 10 of 30 rounds did not agree"],
    }
    assert d["nodes"]["vibe"]["failures"] == {"unreachable": 10}
    json.dumps(d)  # serialisable
    # Replaying the JSONL gives the same verdicts.
    again = replay(read_rounds(r.to_json() for r in sunk), NODES, grace_s=2.0)
    assert again["classes"] == d["classes"] and again["spans"] == d["spans"]


def test_summary_records_watchdog_trips_against_the_horizon():
    h = Horizon(10, "1/10", "1/10", 0.0, 300, 30.0, 60.0)
    frozen = tip(500, 40)
    rows = [
        {"haskell-node-1": ok(tip(400 + i, 30 + i)), "haskell-node-2": ok(tip(400 + i, 30 + i))}
        for i in range(10)
    ]
    rows += [
        {"haskell-node-1": ok(frozen), "haskell-node-2": NodeSample(None, "timeout")}
        for _ in range(70)
    ]
    mon, _ = _run_fake(rows, nodes=[H1, H2], horizon=h, grace_s=0.0)
    d = mon.summary.to_dict()
    trips = d["watchdog"]["trips"]
    assert {t["node"] for t in trips} == {"haskell-node-1", "haskell-node-2"}
    assert all(t["elapsed_s"] == 60.0 for t in trips)
    assert d["failures_by_kind"]["stall"] == 2
    assert d["verdict"]["watchdog_ok"] is False


def test_replay_range_uses_outside_rounds_as_context():
    rows = []
    for i in range(40):
        t = tip(100 + i, 5 + i)
        lag = tip(100 + i - 1, 4 + i)
        # haskell-node-2 is one block behind; its tip is in node 1's history.
        rows.append({"haskell-node-1": ok(t), "haskell-node-2": ok(lag if i else t)})
    _, sunk = _run_fake(rows, nodes=[H1, H2], grace_s=0.0)
    part = replay(sunk, [H1, H2], since=1010.0, until=1019.0, grace_s=0.0)
    assert part["classes"]["control"]["rounds"] == 10
    assert part["classes"]["control"]["agreed"] == 10


# ---------------------------------------------------------------------------
# The verdict needs vibe: a run in which vibe produced nothing fails closed
# ---------------------------------------------------------------------------


def _chain_rows(n, vibe=None):
    """``n`` rounds of one chain on both Haskell nodes; ``vibe(i, t)`` is vibe's sample."""
    rows = []
    for i in range(n):
        t = tip(100 + 2 * i, 5 + i)
        row = {"haskell-node-1": ok(t), "haskell-node-2": ok(t)}
        if vibe is not None:
            row["vibe"] = vibe(i, t)
        rows.append(row)
    return rows


def test_normal_agreement_is_ok():
    mon, _ = _run_fake(_chain_rows(20, lambda i, t: ok(t)), grace_s=2.0)
    d = mon.summary.to_dict(1020.0)
    assert d["run"] == "vibe"
    assert d["verdict"] == {
        "run": "vibe",
        "vibe_observed": True,
        "vibe_agreed": True,
        "control_agreed": True,
        "watchdog_ok": True,
        "ok": True,
        "reasons": [],
    }
    assert d["nodes"]["vibe"]["past_genesis"] == 20


def test_a_run_without_vibe_is_not_ok_unless_declared_a_control():
    """Two Haskell nodes in agreement and no vibe node: nothing disagreed, but nothing was tested."""
    mon, _ = _run_fake(_chain_rows(20), nodes=[H1, H2], grace_s=2.0)
    v = mon.summary.to_dict(1020.0)["verdict"]
    assert v["run"] == "vibe"
    assert v["control_agreed"] is True and v["vibe_agreed"] is None
    assert v["vibe_observed"] is False
    assert v["ok"] is False
    assert any("no vibe node is monitored" in r for r in v["reasons"])


def test_a_vibe_that_only_reports_genesis_is_not_ok():
    """Genesis agrees with every Haskell tip within the slot window, but vibe followed nothing."""
    mon, _ = _run_fake(_chain_rows(20, lambda i, t: ok(GENESIS_TIP)), grace_s=2.0)
    v = mon.summary.to_dict(1020.0)["verdict"]
    assert v["vibe_agreed"] is True  # every round agrees through genesis
    assert v["vibe_observed"] is False
    assert v["ok"] is False
    assert v["reasons"] == ["vibe: no vibe node reported a tip past genesis in a judged round"]


def test_every_monitored_vibe_node_must_report_a_tip_past_genesis():
    """One vibe node following the chain does not cover another that only reports genesis."""
    v2 = NodeSpec("vibe-2", "vibe", "ping", "vibe-2:3001")
    rows = _chain_rows(20, lambda i, t: ok(t))
    for row in rows:
        row["vibe-2"] = ok(GENESIS_TIP)
    mon, _ = _run_fake(rows, nodes=[H1, H2, V, v2], grace_s=2.0)
    v = mon.summary.to_dict(1020.0)["verdict"]
    assert v["vibe_agreed"] is True  # vibe-2 agrees through genesis
    assert v["vibe_observed"] is False
    assert v["ok"] is False
    assert v["reasons"] == ["vibe: vibe-2 reported no tip past genesis in a judged round"]


def test_a_vibe_with_no_haskell_node_to_compare_is_not_ok():
    v2 = NodeSpec("vibe-2", "vibe", "ping", "vibe-2:3001")
    t = tip(100, 5)
    mon, _ = _run_fake([{"vibe": ok(t), "vibe-2": ok(t)}] * 5, nodes=[V, v2], grace_s=0.0)
    v = mon.summary.to_dict(1005.0)["verdict"]
    assert v["vibe_agreed"] is None and v["control_agreed"] is None
    assert v["ok"] is False
    assert v["reasons"] == ["vibe: no Haskell node to compare vibe with"]


def test_a_declared_haskell_control_run_is_ok_without_vibe_and_labelled():
    mon, sunk = _run_fake(_chain_rows(20), nodes=[H1, H2], grace_s=2.0, haskell_control=True)
    d = mon.summary.to_dict(1020.0)
    assert d["run"] == "haskell-control"
    assert d["verdict"] == {
        "run": "haskell-control",
        "vibe_observed": None,
        "vibe_agreed": None,
        "control_agreed": True,
        "watchdog_ok": True,
        "ok": True,
        "reasons": [],
    }
    # A replay judges the same rounds as a control only when told so.
    rounds = read_rounds(r.to_json() for r in sunk)
    assert replay(rounds, [H1, H2], grace_s=2.0, haskell_control=True)["verdict"]["ok"] is True
    assert replay(rounds, [H1, H2], grace_s=2.0)["verdict"]["ok"] is False


def test_a_haskell_control_run_whose_nodes_never_leave_genesis_is_not_ok():
    """Two Haskell nodes at genesis agree with each other in every round, but nothing was produced.

    Without a horizon no watchdog runs, so only the past-genesis check stops this
    control from passing on a devnet that never forged.
    """
    rows = [{"haskell-node-1": ok(GENESIS_TIP), "haskell-node-2": ok(GENESIS_TIP)}] * 20
    mon, _ = _run_fake(rows, nodes=[H1, H2], grace_s=2.0, haskell_control=True)
    v = mon.summary.to_dict(1020.0)["verdict"]
    assert v["control_agreed"] is True  # every round agrees through genesis
    assert v["ok"] is False
    assert v["reasons"] == [
        "control: haskell-node-1, haskell-node-2 reported no tip past genesis in a judged round"
    ]


def test_a_vibe_run_with_a_haskell_node_stuck_at_genesis_is_not_ok():
    """One Haskell node never leaves genesis while vibe and the other follow the chain."""
    rows = _chain_rows(20, lambda i, t: ok(t))
    for r in rows:
        r["haskell-node-2"] = ok(GENESIS_TIP)
    mon, _ = _run_fake(rows, grace_s=2.0)
    v = mon.summary.to_dict(1020.0)["verdict"]
    assert v["vibe_observed"] is True
    assert v["ok"] is False
    assert "control: haskell-node-2 reported no tip past genesis in a judged round" in v["reasons"]


def test_a_haskell_control_run_still_fails_on_a_haskell_divergence():
    rows = _chain_rows(10)
    rows[5]["haskell-node-2"] = ok(tip(110, 10, "b"))
    mon, _ = _run_fake(rows, nodes=[H1, H2], grace_s=0.0, haskell_control=True)
    v = mon.summary.to_dict(1010.0)["verdict"]
    assert v["run"] == "haskell-control" and v["ok"] is False
    assert v["reasons"] == ["control: 1 of 10 rounds did not agree"]


def test_a_haskell_control_run_refuses_a_vibe_node():
    with pytest.raises(ValueError, match="monitors no vibe node"):
        TipMon(NODES, lambda n: tipmon.MISSING, clock=lambda: 0.0, haskell_control=True)
    with pytest.raises(SystemExit, match="monitors no vibe node"):
        tipmon.main(
            [
                "replay",
                "--haskell-control",
                "--samples",
                "x",
                "--node",
                f"vibe=vibe:ping:{V.target}",
            ]
        )


def test_the_cli_exit_status_follows_the_verdict(tmp_path):
    """``tipmon replay``: 1 for a Haskell-only run, 0 when it is declared a control."""
    _, sunk = _run_fake(_chain_rows(20), nodes=[H1, H2], grace_s=2.0)
    samples = tmp_path / "samples.jsonl"
    samples.write_text("".join(r.to_json() + "\n" for r in sunk))
    nodes = [a for n in (H1, H2) for a in ("--node", f"{n.name}=haskell:cli:{n.target}")]
    base = ["replay", "--samples", str(samples), "--grace", "2", *nodes]
    assert tipmon.main([*base, "--out", str(tmp_path / "a.json")]) == 1
    assert tipmon.main([*base, "--haskell-control", "--out", str(tmp_path / "b.json")]) == 0
    assert json.loads((tmp_path / "b.json").read_text())["run"] == "haskell-control"


RECORDED_NODES = [
    NodeSpec.parse("haskell-node-1=haskell:cli:/sockets/haskell-node-1/node.socket"),
    NodeSpec.parse("haskell-node-2=haskell:cli:/sockets/haskell-node-2/node.socket"),
    NodeSpec.parse("vibe-uv-standin=vibe:ping:vibe-uv-standin:3001"),
]


def _recorded():
    return read_rounds((RECORDED / "samples.jsonl").read_text().splitlines())


def test_recorded_devnet_control_rounds():
    """88 rounds of a devnet run: two 11.2.4 nodes and vibe-uv-standin (``recorded/``).

    The Haskell tips come from ``cardano-cli query tip``. vibe-node's come from
    ``cardano-cli ping --mode tip``, which printed no tip in every round. vibe's
    chain-sync server answers ``MsgFindIntersect []`` with ``MsgIntersectFound``
    at Origin (vibe/cardano/storage/chain_follower.py:101-103), where Haskell
    answers ``MsgIntersectNotFound``, and ping then ends without printing
    (Ping.hs:803-808). The monitor must report those rounds as failures.
    """
    rounds = _recorded()
    assert len(rounds) == 88
    h = tipmon.load_horizon(RECORDED / "shelley-genesis.json")
    assert (h.security_param, h.stability_window_slots, h.stall_timeout_s) == (5, 300, 60.0)
    d = replay(rounds, RECORDED_NODES, horizon=h)
    assert d["classes"]["control"]["agreed"] == 88
    assert d["pairs"]["haskell-node-1|haskell-node-2"]["match"] == {"same": 88}
    assert d["classes"]["vibe"]["agreed"] == 0
    assert d["classes"]["vibe"]["failures"] == {"parse": 88}
    # Blocks 46 to 86 in 88 s: no Haskell stall; vibe was never observed.
    assert [t["node"] for t in d["watchdog"]["trips"]] == ["vibe-uv-standin"]
    assert d["nodes"]["haskell-node-1"]["max_quiet_s"] < h.stall_timeout_s
    assert d["verdict"] == {
        "run": "vibe",
        "vibe_observed": False,
        "vibe_agreed": False,
        "control_agreed": True,
        "watchdog_ok": False,
        "ok": False,
        "reasons": [
            "vibe: 88 of 88 rounds did not agree",
            "watchdog: 1 stall trip(s)",
            "vibe: no vibe node reported a tip past genesis in a judged round",
        ],
    }


def test_recorded_rounds_with_a_lagging_node_and_a_lost_sample():
    """The recorded tips, with haskell-node-2 one round behind and one sample lost."""
    rounds = _recorded()
    lagged = []
    for i, r in enumerate(rounds):
        samples = dict(r.samples)
        samples["haskell-node-2"] = rounds[max(0, i - 1)].samples["haskell-node-2"]
        if i == 40:
            del samples["haskell-node-1"]
        lagged.append(Round(r.index, r.ts, samples))
    d = replay(lagged, RECORDED_NODES[:2], grace_s=0.0)
    c = d["classes"]["control"]
    assert c["rounds"] == 88 and c["agreed"] == 87
    assert c["failures"] == {"missing": 1}
    assert d["pairs"]["haskell-node-1|haskell-node-2"]["match"]["history"] > 30


def test_recorded_partition_fork_is_not_masked_by_the_lookahead():
    """49 rounds of run B's partition (``recorded/partition-samples.jsonl``).

    haskell-node-2 left the network at 1798042146.433 and rejoined 25.2 s
    later. Each side forged its own blocks 53 to 55. In rounds 141-144
    haskell-node-1 had forged 56 on its fork while haskell-node-2 still sat at
    its own 55. After the reconnect haskell-node-2 switched to haskell-node-1's
    chain and reported its tip 56, within the 10 s lookahead of those rounds.
    Without fork evidence they would score as agreement; haskell-node-1's own
    report of a different block 55 voids the match.
    """
    rounds = read_rounds((RECORDED / "partition-samples.jsonl").read_text().splitlines())
    assert len(rounds) == 49
    ev = Evaluator(RECORDED_NODES[:2], grace_s=10.0)
    out = [e for r in rounds for e in ev.ingest(r)] + ev.finish()
    pair = ("haskell-node-1", "haskell-node-2")
    by_round = {e.round.index: e.pairs[pair] for e in out}
    for i in (141, 142, 143, 144):
        assert by_round[i].kind == "diverged", i
    diverged = [i for i, r in sorted(by_round.items()) if not r.ok]
    assert diverged == list(range(diverged[0], 145))  # one span, ending at the switch
    assert len(diverged) == 18
    assert by_round[145].ok and by_round[145].match == "same"
    # With the fork evidence switched off (as before run B), the four rounds
    # are lookahead matches: the false agreement this rule removes.
    ev = Evaluator(RECORDED_NODES[:2], grace_s=10.0)
    ev._contradicted = lambda tip, node, t: False  # type: ignore[method-assign]
    out = [e for r in rounds for e in ev.ingest(r)] + ev.finish()
    masked = {e.round.index: e.pairs[pair] for e in out}
    assert [masked[i].match for i in (141, 142, 143, 144)] == ["lookahead"] * 4


def test_a_node_merely_behind_is_not_judged_by_the_block_it_forges_later():
    """Fork evidence counts only reports up to the round."""
    t52, t53a, t53b = tip(100, 52, "c"), tip(102, 53, "a"), tip(104, 53, "b")
    rows = [
        {"haskell-node-1": ok(t53a), "haskell-node-2": ok(t52)},
        {"haskell-node-1": ok(t53a), "haskell-node-2": ok(t53b)},
    ]
    ev = Evaluator([H1, H2], grace_s=10.0)
    ev.ingest(Round(0, 0.0, {"haskell-node-1": ok(t52), "haskell-node-2": ok(t52)}))
    out = [
        e for i, r in enumerate(rows) for e in ev.ingest(Round(i + 1, i + 1.0, r))
    ] + ev.finish()
    kinds = [e.pairs[("haskell-node-1", "haskell-node-2")].kind for e in out]
    assert kinds == ["agree", "agree", "diverged"]


def test_recorded_block_burst_is_reported_diverged_not_agreed():
    """26 rounds of the 2 h control run around its one diverged round (``recorded/burst-samples.jsonl``).

    Blocks 1973 to 1976 came within 1.5 s (slots 58390-58405). In round 5672,
    haskell-node-1 was read at 1973 and haskell-node-2 at 1974. Both nodes'
    ChainDB traces show one chain, 1972 -> 1973 -> 1974 -> 1975 -> 1976, with
    no fork (``AddedToCurrentChain`` on both). But haskell-node-2 passed 1973
    between two of its samples, and haskell-node-1 passed 1974, so neither
    tip is in the other's sampled history. The rule compares sampled tips,
    not chains, so it reports the round as ``diverged``: a false divergence,
    never a false agreement, which is the fail-closed direction.
    """
    rounds = read_rounds((RECORDED / "burst-samples.jsonl").read_text().splitlines())
    assert len(rounds) == 26
    d = replay(rounds, RECORDED_NODES[:2])
    c = d["classes"]["control"]
    assert (c["rounds"], c["agreed"], c["failures"]) == (26, 25, {"diverged": 1})
    (span,) = d["spans"]["control"]
    burst = next(r for r in rounds if r.index == 5672)
    assert span["start"] == span["end"] == burst.ts
    h1, h2 = (burst.samples[n].tip for n in ("haskell-node-1", "haskell-node-2"))
    assert (h1.block, h2.block) == (1973, 1974)


# ---------------------------------------------------------------------------
# Adversarial review: inputs that must never score as agreement
# ---------------------------------------------------------------------------


def test_a_vibe_tip_no_haskell_node_reports_is_never_agreement():
    """Vibe shares tip 5, then reports a block 6 that no Haskell node ever reports.

    Both Haskell nodes stay at 5 (alive, not forging). Haskell's tip 5 is in
    vibe's history, so without a further check the pairs match through
    "history": a garbage or foreign tip ahead of every Haskell node would
    score as agreement for as long as the Haskell nodes do not reach its
    height (the fork evidence only sees heights they reported).
    """
    t5, junk = tip(100, 5), tip(104, 6, "dead")
    rows = [{"haskell-node-1": ok(t5), "haskell-node-2": ok(t5), "vibe": ok(t5)}]
    rows += [{"haskell-node-1": ok(t5), "haskell-node-2": ok(t5), "vibe": ok(junk)}] * 6
    out = evaluate(rows, grace=3.0)
    for e in out[1:]:
        for pair in (("haskell-node-1", "vibe"), ("haskell-node-2", "vibe")):
            assert e.pairs[pair].kind == "diverged", (e.round.index, pair, e.pairs[pair])
        assert e.pairs[("haskell-node-1", "haskell-node-2")].ok


def test_vibe_ahead_of_one_haskell_node_agrees_when_the_other_reports_its_tip():
    """The keyless relay got block 6 from haskell-node-2 while haskell-node-1 still sits at 5."""
    t5, t6 = tip(100, 5), tip(104, 6)
    rows = [{"haskell-node-1": ok(t5), "haskell-node-2": ok(t5), "vibe": ok(t5)}]
    rows += [{"haskell-node-1": ok(t5), "haskell-node-2": ok(t6), "vibe": ok(t6)}] * 3
    out = evaluate(rows, grace=0.0)
    for e in out[1:]:
        r = e.pairs[("haskell-node-1", "vibe")]
        assert r.ok and r.match == "history", r
        assert e.pairs[("haskell-node-2", "vibe")].match == "same"


def test_a_vibe_tip_reported_by_haskell_only_after_the_lookahead_is_not_agreement():
    """Vibe's block 6 reaches a Haskell node 5 s later, past a 3 s lookahead."""
    t5, t6 = tip(100, 5), tip(104, 6)
    rows = [{"haskell-node-1": ok(t5), "haskell-node-2": ok(t5), "vibe": ok(t5)}]
    rows += [{"haskell-node-1": ok(t5), "haskell-node-2": ok(t5), "vibe": ok(t6)}] * 5
    rows += [{"haskell-node-1": ok(t6), "haskell-node-2": ok(t6), "vibe": ok(t6)}] * 2
    out = evaluate(rows, grace=3.0)
    kinds = [e.pairs[("haskell-node-1", "vibe")].kind for e in out]
    # Rounds 1-2 are more than 3 s before Haskell's first report of 6.
    assert kinds[:3] == ["agree", "diverged", "diverged"]
    assert kinds[3:] == ["agree"] * 5


def test_a_vibe_regress_to_an_unconfirmed_old_tip_is_not_agreement():
    """Vibe reported Haskell's tip 7, then reports a block 4 no Haskell node ever reported.

    Haskell's tip 7 is in vibe's history; the fork evidence cannot help
    because the monitor never saw Haskell at height 4 (it started later).
    """
    t7, junk4 = tip(110, 7), tip(90, 4, "dead")
    rows = [{"haskell-node-1": ok(t7), "haskell-node-2": ok(t7), "vibe": ok(t7)}]
    rows += [{"haskell-node-1": ok(t7), "haskell-node-2": ok(t7), "vibe": ok(junk4)}] * 3
    out = evaluate(rows, grace=0.0)
    assert [e.pairs[("haskell-node-1", "vibe")].kind for e in out[1:]] == ["diverged"] * 3


def test_a_vibe_tip_while_every_haskell_node_is_at_genesis_is_not_agreement():
    """Genesis is the ancestor of every chain, but a keyless vibe tip must come from a Haskell node."""
    rows = [
        {
            "haskell-node-1": ok(GENESIS_TIP),
            "haskell-node-2": ok(GENESIS_TIP),
            "vibe": ok(tip(5, 1, "dead")),
        }
    ] * 3
    out = evaluate(rows, grace=0.0)
    assert all(e.pairs[("haskell-node-1", "vibe")].kind == "diverged" for e in out)
    # vibe at genesis while Haskell has blocks is still an ancestor within the window.
    rows = [
        {
            "haskell-node-1": ok(tip(50, 1)),
            "haskell-node-2": ok(tip(50, 1)),
            "vibe": ok(GENESIS_TIP),
        }
    ]
    out = evaluate(rows, grace=0.0)
    assert out[0].pairs[("haskell-node-1", "vibe")].match == "origin"


@pytest.mark.parametrize(
    "out",
    [
        # Ping's decoder takes any ByteString as the hash (HeaderHash
        # ChainSyncBlock = ByteString, Ping.hs:782): an empty hash with a
        # non-zero slot prints "0x" but is no genesis (genesis is (0, "", 0),
        # Ping.hs:813).
        '{"blockNo":90,"hash":"0x","rtt":0.001,"slotNo":2000}',
        '{"blockNo":0,"hash":"0x","rtt":0.001,"slotNo":7}',
        # Not a 32-byte header hash: hexStr prints 32 bytes as 32 to 64 digits.
        '{"blockNo":9,"hash":"0x' + "ab" * 33 + '","rtt":0.001,"slotNo":20}',
        '{"blockNo":9,"hash":"0xabcd","rtt":0.001,"slotNo":20}',
    ],
)
def test_a_garbage_ping_tip_is_a_parse_failure_not_genesis(out):
    probe = CliProbe(
        42,
        run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, out, ""),
        resolve=lambda h, p: f"10.0.0.1:{p}",
    )
    s = probe(V)
    assert (s.tip, s.error) == (None, "parse"), s


def test_a_query_tip_with_a_slot_but_no_hash_is_a_parse_failure_not_genesis():
    out = '{"era":"Conway","slot":2000,"block":90,"epoch":1,"syncProgress":"100.00"}'
    probe = CliProbe(42, run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, out, ""))
    s = probe(H1)
    assert (s.tip, s.error) == (None, "parse"), s


def test_a_backward_clock_step_does_not_hide_fork_evidence():
    """The monitor's clock steps back 1.5 s after haskell-node-1 went 5a -> 5b -> 6b.

    vibe stays on 5a, which haskell-node-1 left for another block at height 5.
    Without monotonic round times the fork-evidence scan stops at the first
    report "after" the stepped-back round and misses the switch to 5b, so
    that round scores as a history match (5a is in haskell-node-1's history,
    and vibe never reported height 6).
    """
    x, y, z = tip(100, 5, "a"), tip(101, 5, "b"), tip(103, 6, "b")
    ev = Evaluator([H1, V], grace_s=0.0)
    rounds = [
        Round(0, 50.0, {"haskell-node-1": ok(x), "vibe": ok(x)}),
        Round(1, 51.0, {"haskell-node-1": ok(y), "vibe": ok(x)}),
        Round(2, 52.0, {"haskell-node-1": ok(z), "vibe": ok(x)}),
        Round(3, 50.5, {"haskell-node-1": ok(z), "vibe": ok(x)}),  # the step back
    ]
    out = [e for r in rounds for e in ev.ingest(r)] + ev.finish()
    kinds = [e.pairs[("haskell-node-1", "vibe")].kind for e in out]
    assert kinds == ["agree", "diverged", "diverged", "diverged"]


def test_the_live_clock_is_monotonic_across_a_wall_clock_step():
    """Round times come from the monotonic clock anchored once to the wall clock."""
    wall = iter([1000.0, 900.0, 900.5])
    mono = iter([5.0, 6.0, 7.0])
    clock = tipmon.steady_clock(wall=lambda: next(wall), mono=lambda: next(mono))
    assert [clock(), clock()] == [1001.0, 1002.0]


# ---------------------------------------------------------------------------
# The devnet service
# ---------------------------------------------------------------------------


def test_the_monitor_service_runs_on_the_toolbox_image():
    yaml = pytest.importorskip("yaml")
    compose = yaml.safe_load((REPO / "infra/devnet/docker-compose.yml").read_text())
    svc = compose["services"]["tipmon"]
    assert svc["image"] == compose["services"]["probe"]["image"] == "vibe-devnet-init:11.2.4"
    assert "build" not in svc
    assert "vibe.tools.oracle.tipmon" in " ".join(svc["entrypoint"])
    assert not (REPO / "infra/devnet/scripts/monitor-tips.py").exists()


def test_the_soak_report_embeds_the_summary(tmp_path):
    """m7.0.13's report reads the fields it needs (memsampler report --tip-summary)."""
    from vibe.tools.oracle import memsampler

    t = tip(100, 5)
    mon, _ = _run_fake([{"haskell-node-1": ok(t), "haskell-node-2": ok(t), "vibe": ok(t)}] * 5)
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(mon.summary.to_dict(1005.0)))
    got = memsampler._tip_agreement(path)
    assert got["verdict"]["ok"] is True
    assert got["classes"]["vibe"]["ratio"] == 1.0
    assert got["watchdog_trips"] == 0 and got["windows"]
