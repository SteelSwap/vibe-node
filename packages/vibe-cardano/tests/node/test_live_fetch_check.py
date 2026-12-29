"""The LIVE-1 / LIVE-10 checker (``vibe.tools.devnet.live_fetch``) over synthetic fetch traces.

The lines are the node's own: ``n2n_trace._emit`` through the node's text and
JSON formatters (``logging_config``), so the parser reads what the node
writes. The two-node loopback test (``test_two_node_loopback.py``) runs the
same checker over a real sync's log; the devnet battery step
``infra/devnet/scripts/battery_steps/live_fetch.sh`` over vibe-relay's.
"""

from __future__ import annotations

import io
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.node import n2n_trace
from vibe.cardano.node.logging_config import JsonFormatter
from vibe.tools.devnet import live_fetch as lf

P1 = "127.0.0.1:1-127.0.0.1:3001"
P2 = "127.0.0.1:2-127.0.0.1:3002"
RNG = [[10, "aa"], [20, "bb"], 2]
TEXT_FORMAT = "%(asctime)s %(name)s %(levelname)s %(message)s"


def _render(events: list[tuple[str, dict[str, Any]]], *, json_format: bool = False) -> str:
    """The node's log lines of ``events``, through ``n2n_trace._emit`` and the node's formatter."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setFormatter(JsonFormatter() if json_format else logging.Formatter(TEXT_FORMAT))
    loggers = [
        logging.getLogger(n)
        for n in (
            n2n_trace.BLOCK_FETCH_CLIENT_LOGGER,
            n2n_trace.BLOCK_FETCH_DECISION_LOGGER,
            n2n_trace.CHAIN_SYNC_CLIENT_LOGGER,
        )
    ]
    saved = [(lg.level, lg.propagate) for lg in loggers]
    for lg in loggers:
        lg.addHandler(handler)
        lg.setLevel(logging.DEBUG)
        lg.propagate = False
    try:
        for name, body in events:
            lg = loggers[
                0
                if name.startswith("BlockFetch.Client.")
                else 1
                if name.startswith("BlockFetch.Decision.")
                else 2
            ]
            n2n_trace._emit(lg, logging.INFO, name, body)
    finally:
        for lg, (level, prop) in zip(loggers, saved, strict=True):
            lg.removeHandler(handler)
            lg.setLevel(level)
            lg.propagate = prop
    return buf.getvalue()


def _add(peer: str, rng: list[Any] = RNG) -> tuple[str, dict[str, Any]]:
    return ("BlockFetch.Client.AddedFetchRequest", {"peer": peer, "ranges": [rng]})


def _batch(kind: str, peer: str, rng: list[Any] = RNG) -> tuple[str, dict[str, Any]]:
    return (f"BlockFetch.Client.{kind}FetchBatch", {"peer": peer, "range": rng[:2]})


def _decision(*peers: tuple[str, object]) -> tuple[str, dict[str, Any]]:
    return (
        "BlockFetch.Decision.PeersFetch",
        {"decisions": [{"peer": p, "decision": d} for p, d in peers]},
    )


# ---- LIVE-1, the decision rule (logs with PeersFetch) ----------------------


def test_the_decision_rule_flags_only_a_block_asked_of_a_second_live_peer() -> None:
    """P1 fetched slots 10 to 20, then P2 is asked for them.

    P1 still in P2's decision (idle after its batch, or with it in flight) is
    a violation, whatever P1 logs afterwards. P1 gone from the decision (its
    chain-sync client ended), shutting down, or having refused the range is not.
    """

    def log(*, p1_decision: object, p1_rejects: bool = False) -> lf.FetchLog:
        decisions: list[tuple[str, object]] = [(P2, [RNG[0], RNG[1]])]
        if p1_decision is not None:
            decisions.append((P1, p1_decision))
        events = [
            _decision((P1, [])),
            _add(P1),
            _batch("Rejected" if p1_rejects else "Completed", P1),
            _decision(*decisions),
            _add(P2),
        ]
        return lf.parse(_render(events))

    idle = log(p1_decision="FetchDeclineAlreadyFetched")
    assert [(v.first.peer, v.later.peer) for v in lf.live1_violations(idle) if v.first] == [
        (P1, P2)
    ]
    assert lf.live1_violations(log(p1_decision="FetchDeclineInFlightThisPeer"))
    assert not lf.live1_violations(log(p1_decision=None))
    assert not lf.live1_violations(log(p1_decision="FetchDeclinePeerShutdown"))
    assert not lf.live1_violations(log(p1_decision="FetchDeclineAlreadyFetched", p1_rejects=True))


def test_the_decision_rule_fails_a_request_its_decision_does_not_name() -> None:
    fetch = lf.parse(_render([_decision((P1, [])), _add(P1), _decision((P1, [])), _add(P2)]))
    # P2 overlaps P1 and is missing from the decision that made its request.
    [v] = lf.live1_violations(fetch)
    assert v.first is None and v.later.peer == P2


# ---- LIVE-1, the in-flight rule (INFO only) --------------------------------


def test_in_flight_pass_one_peer_at_a_time() -> None:
    """Each range asked once; P2 asks for P1's slots only after P1's batch completed."""
    log = _render(
        [
            _add(P1),
            _add(P1, [[21, "cc"], [30, "dd"], 2]),
            _batch("Completed", P1),
            _add(P2, [[31, "ee"], [40, "ff"], 2]),
            _batch("Completed", P1, [[21, "cc"], [30, "dd"]]),
            _batch("Completed", P2, [[31, "ee"], [40, "ff"]]),
        ]
    )
    report = lf.check(log)
    assert report["live1"]["rule"] == "in-flight"
    assert report["live1"]["verdict"] == "pass", report["live1"]
    assert report["live1"]["judged"] == 3
    assert report["counts"]["requests_per_peer"] == {P1: 2, P2: 1}


def test_in_flight_fail_a_point_asked_of_two_peers() -> None:
    """P2 is asked for slots 15 to 25 while P1's request for 10 to 20 is outstanding."""
    log = _render([_add(P1), _add(P2, [[15, "ab"], [25, "cd"], 2]), _batch("Completed", P1)])
    report = lf.check(log)
    assert report["live1"]["verdict"] == "fail"
    [v] = report["live1"]["violations"]
    assert v["first"]["peer"] == P1 and v["later"]["peer"] == P2
    assert v["later"]["slots"] == [15, 25]


def test_in_flight_a_merged_batch_releases_every_fragment_it_spans() -> None:
    """``addNewFetchRequest`` merges requests: one batch over both fragments ends both."""
    log = _render(
        [
            _add(P1),
            _add(P1, [[21, "cc"], [30, "dd"], 2]),
            _batch("Completed", P1, [[10, "aa"], [30, "dd"]]),
            _add(P2, [[10, "aa"], [30, "dd"], 4]),
        ]
    )
    assert not lf.in_flight_violations(lf.parse(log))


def test_in_flight_a_part_still_outstanding_is_a_violation() -> None:
    log = _render(
        [
            _add(P1, [[10, "aa"], [30, "dd"], 4]),
            _batch("Completed", P1, [[10, "aa"], [20, "bb"]]),
            _add(P2, [[25, "ee"], [26, "ff"], 1]),
        ]
    )
    [v] = lf.in_flight_violations(lf.parse(log))
    assert (v.first.lo, v.first.hi) == (21, 30)


@pytest.mark.parametrize(
    "end",
    [
        ("BlockFetch.Client.ClientTerminating", {"peer": P1, "outstanding": 1}),
        ("ChainSync.Client.Termination", {"peer": P1, "reason": "x"}),
        ("ChainSync.Client.Exception", {"peer": P1, "exception": "x"}),
    ],
)
def test_in_flight_a_peer_that_ended_holds_nothing(end: tuple[str, dict[str, Any]]) -> None:
    """``PeerFetchStatusShutdown`` blocks do not count; a peer whose chain-sync ended left the decision."""
    assert not lf.in_flight_violations(lf.parse(_render([_add(P1), end, _add(P2)])))


# ---- LIVE-10 ---------------------------------------------------------------


def test_live10_pass_a_refused_range_goes_to_another_peer() -> None:
    log = _render([_add(P1), _batch("Rejected", P1), _add(P2), _batch("Completed", P2)])
    report = lf.check(log)
    assert report["live10"]["verdict"] == "pass"
    assert report["live10"]["refetched"] == 1
    # The refused range is no longer in flight with P1: no LIVE-1 violation either.
    assert report["live1"]["verdict"] == "pass"


def test_live10_fail_a_refused_range_never_asked_of_another_peer() -> None:
    """Asked again of the same peer only, or of another peer before the refusal, is not a refetch."""
    log = _render([_add(P1), _batch("Rejected", P1), _add(P1)])
    report = lf.check(log)
    assert report["live10"]["verdict"] == "fail"
    assert report["live10"]["unrefetched"] == [{"line": 2, "peer": P1, "slots": [10, 20]}]


def test_live10_void_without_msg_no_blocks() -> None:
    report = lf.check(_render([_add(P1), _batch("Completed", P1)]))
    assert report["live10"]["verdict"] == "void"
    assert "no RejectedFetchBatch (MsgNoBlocks)" in report["live10"]["reason"]
    assert lf.verdict(report) == ("void", lf.verdict(report)[1])
    assert lf.verdict(report, ("live1",))[0] == "pass"


def test_live1_void_without_requests() -> None:
    report = lf.check("2026-01-01 00:00:00,000 vibe.cardano.node.run INFO Node started\n")
    assert report["live1"]["verdict"] == "void"
    assert report["live1"]["reason"] == "no AddedFetchRequest in the log"


# ---- the clock: only bulk-sync requests are judged -------------------------


def _at(t: str, line: str) -> str:
    """``line`` behind docker's ``--timestamps`` prefix."""
    return f"{t} {line}"


def test_with_a_clock_only_requests_far_behind_the_wall_clock_are_judged() -> None:
    """Deadline mode keeps blocks in flight with other peers, so a duplicate near the tip is not judged.

    Slot length 1 s from 2026-01-01T00:00:00Z. At 00:50:00 (slot 3000) a
    request ending at slot 20 is 2980 slots behind: bulk sync. The same
    duplicate at 00:00:30 (slot 30) is within 1000 + 1000 slots: not judged.
    """
    clock = lf.Clock(datetime(2026, 1, 1, tzinfo=UTC).timestamp(), 1.0)
    lines = _render([_add(P1), _add(P2)]).splitlines()

    far = "\n".join(_at("2026-01-01T00:50:00.000000001Z", ln) for ln in lines)
    report = lf.check(far, clock)
    assert report["live1"]["judged"] == 2 and report["live1"]["verdict"] == "fail"

    near = "\n".join(_at("2026-01-01T00:00:30.5Z", ln) for ln in lines)
    report = lf.check(near, clock)
    assert report["live1"]["not_bulk_sync"] == 2
    assert report["live1"]["verdict"] == "void"
    assert "bulk sync" in report["live1"]["reason"]


def test_parse_time_reads_docker_and_asctime_stamps() -> None:
    t0 = datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC).timestamp()
    assert lf.parse_time("2026-01-01T00:00:01.250000000Z x") == pytest.approx(t0 + 0.25)
    assert lf.parse_time("2026-01-01 00:00:01,500 vibe INFO x") == pytest.approx(t0 + 0.5)
    assert lf.parse_time("no time here") is None


# ---- formats and the CLI ---------------------------------------------------


def test_the_node_s_json_format_parses_the_same() -> None:
    events = [_add(P1), _batch("Rejected", P1), _add(P2)]
    text, js = lf.parse(_render(events)), lf.parse(_render(events, json_format=True))
    assert [(r.peer, r.lo, r.hi) for r in text.requests] == [
        (r.peer, r.lo, r.hi) for r in js.requests
    ]
    assert len(js.rejected) == 1


@pytest.mark.parametrize(
    ("events", "checks", "code", "verdict"),
    [
        ([_add(P1), _batch("Rejected", P1), _add(P2)], "live1,live10", 0, "pass"),
        ([_add(P1), _add(P2)], "live1", 1, "fail"),
        ([_add(P1), _batch("Completed", P1)], "live1,live10", 2, "void"),
        ([_add(P1), _batch("Completed", P1)], "live1", 0, "pass"),
    ],
)
def test_cli(tmp_path: Path, events: list[Any], checks: str, code: int, verdict: str) -> None:
    log = tmp_path / "vibe-relay.log"
    log.write_text(_render(events))
    out = tmp_path / "report.json"
    assert lf.main([str(log), "--out", str(out), "--checks", checks]) == code
    report = json.loads(out.read_text())
    assert report["verdict"] == verdict
    assert report["checks"] == checks.split(",")
