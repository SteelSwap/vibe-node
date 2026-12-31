"""The stall-rate analysis of ``vibe.tools.devnet.stall`` (M7.0.6d, VNODE-809), offline.

Synthetic producer logs in cardano-node 11.2.4's machine format (the
``Forge.Loop`` and ``ChainDB.AddBlockEvent`` traces of
ouroboros-consensus ``tracing/Ouroboros/Consensus/Tracing/Consensus.hs:1419-1530``
and ``ChainDB.hs:724-735``, ``BlockchainTime.CurrentSlotUnknown`` of
Consensus.hs:2010-2013) drive the parser and the classification: a halt logs
at most ``B - (t+L+1)`` NoLedgerView lines per producer, then
CurrentSlotUnknown every 60 s.
"""

from __future__ import annotations

import gzip
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from vibe.tools.devnet import stall

START = 1_800_000_000.0
CURRENT = stall.Params(slot_length=0.1, f=0.05, k=5, epoch_length=500)
P2 = stall.Params(slot_length=0.1, f=0.1, k=10, epoch_length=500)


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z"


def _line(node: str, t: float, ns: str, data: dict, compose: bool = True) -> str:
    body = json.dumps({"at": _iso(t), "ns": ns, "data": data, "sev": "Info", "host": "c"})
    return f"{node}-1  | {_iso(t)} {body}" if compose else f"{_iso(t)} {body}"


def simulate(
    leaders: dict[str, set[int]],
    until: int,
    params: stall.Params = CURRENT,
    skip: dict[str, set[int]] | None = None,
) -> list[str]:
    """Two producers on one chain with instant propagation; halts by the forecast rule."""
    skip = skip or {}
    nodes = list(leaders)
    tip_slot, tip_hash, block_no = None, "GenesisHash", -1
    out: list[str] = []
    horizon = None
    L = params.window
    for s in range(until):
        t = START + s * params.slot_length
        if tip_slot is not None and horizon is not None and s >= horizon:
            if (s - horizon) % 600 == 0:  # CurrentSlotUnknown, then a 60 s back-off
                for n in nodes:
                    out.append(
                        _line(
                            n,
                            t,
                            "BlockchainTime.CurrentSlotUnknown",
                            {"kind": "CurrentSlotUnknown"},
                        )
                    )
            continue
        for n in nodes:
            if s in skip.get(n, set()):
                continue
            out.append(_line(n, t, "Forge.Loop.StartLeadershipCheck", {"slot": s}))
            if tip_slot is not None and s > tip_slot + L:
                out.append(_line(n, t, "Forge.Loop.NoLedgerView", {"slot": s}))
                continue
            if s in leaders[n]:
                block_no += 1
                h = f"{s:064x}"
                out.append(_line(n, t, "Forge.Loop.NodeIsLeader", {"slot": s}))
                fb = {"slot": s, "block": h, "blockNo": block_no, "blockPrev": tip_hash}
                out.append(_line(n, t, "Forge.Loop.ForgedBlock", fb))
                out.append(_line(n, t, "Forge.Loop.AdoptedBlock", {"slot": s, "blockHash": h}))
                for m in nodes:
                    out.append(
                        _line(
                            m,
                            t + 0.01,
                            "ChainDB.AddBlockEvent.AddedToCurrentChain",
                            {"newtip": f"{h}@{s}", "newSuffixSelectView": {"blockNo": block_no}},
                        )
                    )
                tip_slot, tip_hash = s, h
                horizon = params.horizon(s)
            else:
                out.append(_line(n, t, "Forge.Loop.NodeNotLeader", {"slot": s}))
    return out


def _events(lines: list[str]):
    for ln in lines:
        parsed = stall.parse_line(ln)
        if parsed:
            yield parsed


def test_model_numbers_match_the_derivation() -> None:
    assert CURRENT.window == 300 and P2.window == 300
    assert CURRENT.p == pytest.approx(0.03362, abs=1e-5)
    assert CURRENT.phi(1 / 3) == pytest.approx(0.016952, abs=1e-6)
    assert CURRENT.halt_rate() == pytest.approx(0.0424, rel=0.01)
    assert CURRENT.gaps_per_hour(100) == pytest.approx(39.6, rel=0.01)
    assert CURRENT.gaps_per_hour(250) == pytest.approx(0.23, rel=0.05)
    assert P2.halt_rate() == pytest.approx(1.7e-6, rel=0.05)
    assert P2.gaps_per_hour(100) == pytest.approx(2.17, rel=0.01)
    k5f02 = stall.Params(slot_length=0.1, f=0.2, k=5, epoch_length=500)
    assert k5f02.window == 75 and k5f02.halt_rate() == pytest.approx(7.1e-2, rel=0.02)
    assert CURRENT.horizon(1800) == 2500  # relay-bridge: 2500 - 2101 = 399 NoLedgerView
    assert CURRENT.horizon(8618) == 9000 and CURRENT.horizon(8745) == 9500
    assert CURRENT.horizon(199) == 500  # t+L+1 = 500 is itself the boundary


def test_parse_line_forms() -> None:
    data = {"kind": "TraceNodeIsLeader", "slot": 12}
    compose = _line("haskell-node-2", START, "Forge.Loop.NodeIsLeader", data)
    svc, ev = stall.parse_line(compose)
    assert svc == "haskell-node-2" and ev == {"t": pytest.approx(START), "k": "leader", "s": 12}
    svc, ev = stall.parse_line(_line("x", START, "Forge.Loop.NodeIsLeader", data, compose=False))
    assert svc is None and ev["k"] == "leader"
    chain = _line(
        "haskell-node-1",
        START,
        "ChainDB.AddBlockEvent.SwitchedToAFork",
        {"newtip": "ab@77", "newSuffixSelectView": {"blockNo": 3}},
    )
    assert stall.parse_line(chain)[1] | {"t": 0} == {
        "t": 0,
        "k": "fork",
        "h": "ab",
        "s": 77,
        "b": 3,
    }
    assert stall.parse_line('vibe-relay-1 | {"ns": "Other", "at": "x"}') is None
    assert stall.parse_line("not json") is None
    assert stall.epoch_seconds("2026-12-30 06:15:00.00057648 UTC") == pytest.approx(
        stall.epoch_seconds("2026-12-30T06:15:00.000576Z"), abs=1e-6
    )


def test_halt_is_classified_with_the_noview_count_rule() -> None:
    lines = simulate({"haskell-node-1": {10, 120}, "haskell-node-2": {50}}, until=1800)
    seg = stall.analyze_segment(_events(lines), CURRENT)
    halt = seg["halt"]
    assert halt["tip_slot"] == 120 and halt["tip_block_no"] == 2
    assert halt["horizon_B"] == 500 and halt["predicted_noview_max"] == 79
    assert halt["producer_tips_equal"] and halt["leaders_in_window"] == []
    for n in stall.PRODUCERS:
        nv = halt["per_node"][n]["noview"]
        assert (nv["first_slot"], nv["last_slot"], nv["count"]) == (421, 499, 79)
        assert halt["per_node"][n]["checks_in_window"] == 300
        assert halt["per_node"][n]["csu_after_tip"] >= 2
    assert halt["union_checks_in_window"] == 300
    assert seg["system_start"] == pytest.approx(START, abs=1e-3)
    assert seg["exposure_s"] == pytest.approx(42.1, abs=0.01)
    assert seg["chain"]["blocks"] == 3 and seg["chain"]["orphans"] == 0
    assert seg["chain"]["gaps"]["50"] == 1 and seg["chain"]["max_gap"] == 70
    assert seg["stalls"] == []


def test_no_halt_while_blocks_keep_coming() -> None:
    leaders = {
        "haskell-node-1": set(range(5, 3000, 40)),
        "haskell-node-2": set(range(25, 3000, 40)),
    }
    seg = stall.analyze_segment(_events(simulate(leaders, until=3000)), CURRENT)
    assert seg["halt"] is None
    assert seg["union"]["max_leader_gap"] == 20
    assert seg["union"]["p_hat_both"] == pytest.approx(len(leaders["haskell-node-1"]) * 2 / 3000)
    assert seg["per_node"]["haskell-node-1"]["coverage"] == 1.0


def test_skipped_checks_and_unchecked_runs() -> None:
    leaders = {
        "haskell-node-1": set(range(5, 2000, 40)),
        "haskell-node-2": set(range(25, 2000, 40)),
    }
    skip = {
        "haskell-node-1": set(range(200, 210)) | set(range(300, 330)),
        "haskell-node-2": set(range(300, 330)),
    }
    seg = stall.analyze_segment(_events(simulate(leaders, until=2000, skip=skip)), CURRENT)
    n1 = seg["per_node"]["haskell-node-1"]
    assert n1["checks"] == 2000 - 40 and n1["longest_skip"] == 30
    assert n1["skipped_runs"][">=10"] == 2 and n1["skipped_runs"][">=50"] == 0
    assert seg["union"]["checked_by_none"] == 30 and seg["union"]["longest_unchecked_run"] == 30


def test_recovered_stall_ends_with_an_adoption() -> None:
    log = stall.NodeLog()
    log.ingest({"t": 1.0, "k": "chain", "s": 100, "h": "a", "b": 1})
    for s in range(401, 420):
        log.ingest({"t": 2.0, "k": "check", "s": s})
        log.ingest({"t": 2.0, "k": "noview", "s": s})
    log.ingest({"t": 3.0, "k": "csu"})
    log.ingest({"t": 4.0, "k": "chain", "s": 380, "h": "b", "b": 9})
    log.ingest({"t": 4.1, "k": "notleader", "s": 421})
    log.finish()
    (burst,) = log.bursts
    assert burst["tip_slot"] == 100 and burst["count"] == 19 and burst["csu"] == 1
    assert burst["ended_by"] == "chain" and burst["end_slot"] == 380


def test_poisson_and_wilson_intervals() -> None:
    assert stall.poisson_ci(0) == pytest.approx((0.0, 3.689), abs=1e-3)
    assert stall.poisson_ci(1) == pytest.approx((0.0253, 5.5716), abs=1e-3)
    assert stall.poisson_ci(10) == pytest.approx((4.7954, 18.390), abs=1e-3)
    lo, hi = stall.wilson_ci(50, 1000)
    assert lo == pytest.approx(0.0381, abs=1e-3) and hi == pytest.approx(0.0653, abs=1e-3)


def test_combine_and_compact_round_trip(tmp_path: Path) -> None:
    halted = simulate({"haskell-node-1": {10, 120}, "haskell-node-2": {50}}, until=1800)
    alive = simulate(
        {"haskell-node-1": set(range(5, 3000, 40)), "haskell-node-2": set(range(25, 3000, 40))},
        until=3000,
    )
    path = tmp_path / "events-s1.jsonl.gz"
    with gzip.open(path, "wt") as gz:
        for node, ev in _events(halted):
            gz.write(json.dumps({"n": node, **ev}) + "\n")
    segs = [
        stall.analyze_segment(stall.read_events(path), CURRENT),
        stall.analyze_segment(_events(alive), CURRENT),
    ]
    assert segs[0]["halt"]["tip_slot"] == 120
    out = stall.combine(segs, CURRENT)
    assert out["halts"]["count"] == 1 and out["segments"] == 2
    assert out["halts"]["ci95"][0] < out["halts"]["per_hour"] < out["halts"]["ci95"][1]
    assert out["blocks"] == 3 + len(range(5, 3000, 40)) + len(range(25, 3000, 40))
    assert out["prediction"]["halts_per_hour"] == pytest.approx(0.0424, rel=0.01)
    assert out["leader_gaps"]["100"]["predicted_nominal"] > 0


def test_analyze_takes_the_runs_devnet_json(tmp_path: Path) -> None:
    """A conway-k10 log is analysed with its own k and f, never the conway defaults."""
    log = tmp_path / "events-s1.jsonl.gz"
    with gzip.open(log, "wt") as gz:
        lines = simulate({"haskell-node-1": {10, 120}, "haskell-node-2": {50}}, 1800, P2)
        for node, ev in _events(lines):
            gz.write(json.dumps({"n": node, **ev}) + "\n")
    meta = tmp_path / "devnet.json"
    meta.write_text(
        json.dumps(
            {
                "slot_length": 0.1,
                "active_slots_coeff": 0.1,
                "security_param": 10,
                "epoch_length": 500,
                "profile": "conway-k10",
            }
        )  # fmt: skip
    )
    out = tmp_path / "out.json"
    assert stall.main(["analyze", str(log), "--devnet-json", str(meta), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["combined"]["params"] == P2.to_json()
    assert stall.main(["analyze", str(log), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["combined"]["params"] == CURRENT.to_json()
    with pytest.raises(SystemExit, match="--devnet-json with k: give one or the other"):
        stall.main(["analyze", str(log), "--devnet-json", str(meta), "--k", "5"])
