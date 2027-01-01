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
import random
import time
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
#: 2026-01-01T00:50:00Z: slot 3000 at 1 s slots, so slots 10 to 40 are far behind it.
BASE = datetime(2026, 1, 1, 0, 50, tzinfo=UTC).timestamp()


def _ts(i: int, base: float = BASE, step: float = 10.0) -> str:
    """Docker's ``--timestamps`` prefix of the ``i``-th line, ``step`` seconds apart."""
    t = datetime.fromtimestamp(base + i * step, tz=UTC)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond:06d}000Z"


def _render(
    events: list[tuple[str, dict[str, Any]]],
    *,
    json_format: bool = False,
    times: list[float] | None = None,
) -> str:
    """The node's log lines of ``events``, through ``n2n_trace._emit`` and the node's formatter.

    Each line goes behind docker's ``--timestamps`` prefix: ``times`` (seconds
    after ``BASE``) per line, else 10 s apart, so no batch end falls inside
    the checker's ordering window unless a test puts it there.
    """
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
    lines = buf.getvalue().splitlines()
    assert len(lines) == len(events)
    stamps = (
        [_ts(i) for i in range(len(lines))]
        if times is None
        else [_ts(0, BASE + t, 0) for t in times]
    )
    return "".join(f"{ts} {ln}\n" for ts, ln in zip(stamps, lines, strict=True))


def _found(peer: str) -> tuple[str, dict[str, Any]]:
    """The chain-sync client of ``peer`` found its intersection: the peer takes part."""
    return (
        "ChainSync.Client.FoundIntersection",
        {"peer": peer, "intersection": None, "ourTip": [None, None, 0], "theirTip": [9, "ff", 1]},
    )


def _header(peer: str, slot: int, h: str) -> tuple[str, dict[str, Any]]:
    return (
        "ChainSync.Client.DownloadedHeader",
        {"peer": peer, "slot": slot, "block": 1, "hash": h},
    )


BOTH = [_found(P1), _found(P2)]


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


def test_the_decision_rule_counts_the_peers_of_the_decision() -> None:
    """LIVE-1 needs two peers: the decisions rule takes them from the request's PeersFetch."""
    one = lf.check(_render([*BOTH, _decision((P1, [RNG[0], RNG[1]])), _add(P1)]))
    assert one["live1"]["rule"] == "decisions"
    assert (one["live1"]["verdict"], one["live1"]["peers_max"]) == ("void", 1)
    two = lf.check(
        _render(
            [_decision((P1, [RNG[0], RNG[1]]), (P2, "FetchDeclineInFlightOtherPeer")), _add(P1)]
        )
    )
    assert (two["live1"]["verdict"], two["live1"]["peers_max"]) == ("pass", 2), two["live1"]


def test_the_decision_rule_ambiguous_when_the_refusal_is_logged_just_after() -> None:
    """Vibe traces RejectedFetchBatch after the transaction that released the range.

    The decision, woken by that release, can log P2's request first. A
    refusal by P1 within the ordering window after it is ambiguous, not a
    violation; one 5 s later is a violation.
    """
    events = [
        _decision((P1, [])),
        _add(P1),
        _decision((P1, "FetchDeclineAlreadyFetched"), (P2, [])),
        _add(P2),
        _batch("Rejected", P1),
    ]
    amb: list[lf.Violation] = []
    assert not lf.live1_violations(lf.parse(_render(events, times=[0, 1, 2, 2.1, 2.3])), None, amb)
    assert [(v.first.peer, v.later.peer) for v in amb if v.first] == [(P1, P2)]
    assert lf.live1_violations(lf.parse(_render(events, times=[0, 1, 2, 2.1, 7.1])))


def test_the_sweep_finds_the_pairs_all_pairs_would() -> None:
    """``_overlapping_pairs`` is the all-pairs comparison, by a sweep by slot."""
    rnd = random.Random(7)
    reqs = []
    for n in range(400):
        lo = rnd.randrange(0, 2000)
        reqs.append(lf.Request(n, rnd.choice((P1, P2, "p3")), lo, lo + rnd.randrange(0, 30)))
    brute = [
        (i, j)
        for i in range(len(reqs))
        for j in range(i + 1, len(reqs))
        if reqs[i].peer != reqs[j].peer and reqs[i].overlaps(reqs[j])
    ]
    assert lf._overlapping_pairs(reqs) == brute
    assert brute


def test_a_long_debug_log_is_checked_in_about_its_sort() -> None:
    """20000 disjoint requests over two peers, each with its PeersFetch: no quadratic scan."""
    fetch = lf.FetchLog()
    for k in range(20000):
        fetch.decisions.append((2 * k, {P1: [], P2: []}))
        fetch.requests.append(lf.Request(2 * k + 1, (P1, P2)[k % 2], 10 * k, 10 * k + 9))
    t0 = time.monotonic()
    assert not lf.live1_violations(fetch)
    assert time.monotonic() - t0 < 5


# ---- LIVE-1, the in-flight rule (INFO only) --------------------------------


def test_in_flight_pass_one_peer_at_a_time() -> None:
    """Each range asked once; P2 asks for P1's slots only after P1's batch completed."""
    log = _render(
        [
            *BOTH,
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
    assert report["live1"]["peers_max"] == 2
    assert report["counts"]["requests_per_peer"] == {P1: 2, P2: 1}


def test_live1_void_when_one_peer_took_part() -> None:
    """With one peer's chain-sync up no duplicate can happen: void, not pass.

    The requests per peer cannot show it (bulk sync asks one peer at a time),
    so the peers are counted by chain-sync intersections that have not ended.
    """
    lone = lf.check(_render([_found(P1), _add(P1), _batch("Completed", P1)]))
    assert (lone["live1"]["verdict"], lone["live1"]["peers_max"]) == ("void", 1)
    assert "a duplicate needs two" in lone["live1"]["reason"]
    # Two intersections, both requests to P1: two peers took part, a pass.
    both = lf.check(_render([*BOTH, _add(P1), _batch("Completed", P1)]))
    assert (both["live1"]["verdict"], both["live1"]["peers_max"]) == ("pass", 2)
    # P2's chain-sync ended before the request: one peer took part.
    gone = ("ChainSync.Client.Termination", {"peer": P2, "reason": "x"})
    ended = lf.check(_render([*BOTH, gone, _add(P1), _batch("Completed", P1)]))
    assert (ended["live1"]["verdict"], ended["live1"]["peers_max"]) == ("void", 1)
    # No intersection in the window (it began after them): nothing shows two peers.
    assert (
        lf.check(_render([_add(P1), _add(P2, [[30, "x"], [40, "y"], 2])]))["live1"]["verdict"]
        == "void"
    )


def test_in_flight_fail_a_point_asked_of_two_peers() -> None:
    """P2 is asked for slots 15 to 25 while P1's request for 10 to 20 is outstanding."""
    log = _render(
        [*BOTH, _add(P1), _add(P2, [[15, "ab"], [25, "cd"], 2]), _batch("Completed", P1)]
    )
    report = lf.check(log)
    assert report["live1"]["verdict"] == "fail"
    [v] = report["live1"]["violations"]
    assert v["first"]["peer"] == P1 and v["later"]["peer"] == P2
    assert v["later"]["slots"] == [15, 25]


def test_in_flight_ambiguous_when_the_batch_end_is_logged_just_after() -> None:
    """The same duplicate with P1's batch end 0.3 s after P2's request is ordering-ambiguous.

    vibe updates the in-flight set, then traces the batch's end; the woken
    decision can log P2's request in between.
    """
    events = [*BOTH, _add(P1), _add(P2), _batch("Completed", P1)]
    report = lf.check(_render(events, times=[0, 0, 1, 5, 5.3]))
    assert report["live1"]["verdict"] == "pass", report["live1"]
    assert report["live1"]["ambiguous_count"] == 1
    assert "ordering-ambiguous" in report["live1"]["reason"]
    report = lf.check(_render(events, times=[0, 0, 1, 5, 6.5]))
    assert report["live1"]["verdict"] == "fail"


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
        ("BlockFetch.Client.ClientTerminating", {"peer": P1, "outstanding": 0}),
        ("ChainSync.Client.Termination", {"peer": P1, "reason": "x"}),
        ("ChainSync.Client.Exception", {"peer": P1, "exception": "x"}),
    ],
)
def test_in_flight_a_peer_that_ended_holds_nothing(end: tuple[str, dict[str, Any]]) -> None:
    """A fetch client with nothing outstanding unregisters (``PeerFetchStatusShutdown``); a
    peer whose chain-sync ended left the decision.
    """
    assert not lf.in_flight_violations(lf.parse(_render([_add(P1), end, _add(P2)])))


def test_in_flight_a_terminating_client_holds_its_outstanding_batches() -> None:
    """``ClientTerminating 1``: the sender still collects one batch, and the status turns
    ``PeerFetchStatusShutdown`` only at ``unregister`` after it (``senderTerminate``,
    ``ClientRegistry.unregister``), so P1's range still counts until its batch ends.
    """
    term = ("BlockFetch.Client.ClientTerminating", {"peer": P1, "outstanding": 1})
    other = [[40, "x"], [50, "y"], 2]
    [v] = lf.in_flight_violations(lf.parse(_render([_add(P1), _add(P1, other), term, _add(P2)])))
    assert (v.first.peer, v.later.peer) == (P1, P2)
    # Its one outstanding batch ended: the client unregisters and every range it held goes.
    done = _batch("Completed", P1, other)
    assert not lf.in_flight_violations(
        lf.parse(_render([_add(P1), _add(P1, other), term, done, _add(P2)]))
    )


# ---- LIVE-1, the rule by part of the log -----------------------------------


def test_requests_before_the_first_peers_fetch_go_by_the_in_flight_rule() -> None:
    """DEBUG decisions that start mid-window do not fail the requests before them.

    P1's chain-sync ends, then P2 is asked for the same slots, all before the
    first PeersFetch: the in-flight rule passes it. The request after the
    first PeersFetch is read by the decisions rule.
    """
    gone = ("ChainSync.Client.Termination", {"peer": P1, "reason": "x"})
    later = [[60, "g"], [70, "h"], 2]
    log = _render(
        [
            *BOTH,
            _found(P1 + "x"),
            _add(P1),
            gone,
            _add(P2),
            _decision((P2, []), (P1 + "x", [])),
            _add(P2, later),
        ]
    )
    report = lf.check(log)
    assert report["live1"]["rule"] == "mixed"
    assert (report["live1"]["judged_in_flight"], report["live1"]["judged_by_decisions"]) == (2, 1)
    assert report["live1"]["verdict"] == "pass", report["live1"]


# ---- LIVE-10 ---------------------------------------------------------------


def test_live10_pass_a_refused_range_goes_to_another_peer() -> None:
    log = _render([*BOTH, _add(P1), _batch("Rejected", P1), _add(P2), _batch("Completed", P2)])
    report = lf.check(log)
    assert report["live10"]["verdict"] == "pass"
    assert report["live10"]["refetched"] == 1
    # The refused range is no longer in flight with P1: no LIVE-1 violation either.
    assert report["live1"]["verdict"] == "pass"


def test_live10_the_same_slots_on_another_fork_are_not_a_refetch() -> None:
    """P2 asked for slots 10 to 20 with other hashes: not P1's refused blocks.

    Nothing shows P2 had them either (P1 likely rolled back off that fork):
    void, not pass and not fail.
    """
    fork = [[10, "f1"], [20, "f2"], 2]
    report = lf.check(_render([*BOTH, _add(P1), _batch("Rejected", P1), _add(P2, fork)]))
    assert report["live10"]["verdict"] == "void", report["live10"]
    assert report["live10"]["unresolved"] == [{"line": 4, "peer": P1, "slots": [10, 20]}]


def test_live10_void_when_no_other_peer_has_the_range() -> None:
    """Haskell refetches only from a peer whose candidate holds the blocks."""
    report = lf.check(_render([*BOTH, _add(P1), _batch("Rejected", P1), _add(P1)]))
    assert report["live10"]["verdict"] == "void"
    assert "no other peer with them" in report["live10"]["reason"]


def test_live10_fail_a_refused_range_another_peer_has_and_is_never_asked() -> None:
    """P2 downloaded the header of the range's newest block, and is never asked for it."""
    report = lf.check(
        _render([*BOTH, _header(P2, 20, "bb"), _add(P1), _batch("Rejected", P1), _add(P1)])
    )
    assert report["live10"]["verdict"] == "fail"
    assert report["live10"]["unrefetched"] == [{"line": 5, "peer": P1, "slots": [10, 20]}]
    # P2 rolled back below it afterwards: it no longer has it, void again.
    rb = ("ChainSync.Client.RolledBack", {"peer": P2, "tip": [5, "e"]})
    report = lf.check(
        _render([*BOTH, _header(P2, 20, "bb"), rb, _add(P1), _batch("Rejected", P1)])
    )
    assert report["live10"]["verdict"] == "void"


def test_live10_an_earlier_request_of_another_peer_or_a_wider_one_counts() -> None:
    """Near the tip the other peer may already hold the blocks: an earlier request counts.

    A wider request whose slots hold an endpoint of the range, whose header
    the peer downloaded, counts too.
    """
    early = lf.check(_render([*BOTH, _add(P2), _add(P1), _batch("Rejected", P1)]))
    assert early["live10"]["verdict"] == "pass", early["live10"]
    wide = [[5, "w1"], [30, "w2"], 6]
    report = lf.check(
        _render([*BOTH, _header(P2, 20, "bb"), _add(P1), _batch("Rejected", P1), _add(P2, wide)])
    )
    assert report["live10"]["verdict"] == "pass", report["live10"]


def test_live10_judges_only_refusals_in_bulk_sync() -> None:
    """With the clock, a MsgNoBlocks near the tip (deadline mode) is not judged."""
    clock = lf.Clock(datetime(2026, 1, 1, tzinfo=UTC).timestamp(), 1.0)
    events = [*BOTH, _add(P1), _batch("Rejected", P1)]
    near = lf.check(_render(events, times=[-2990.0] * 4), clock)  # 00:00:10, slot 10
    assert (near["live10"]["verdict"], near["live10"]["not_judged"]) == ("void", 1)
    assert "made in bulk sync" in near["live10"]["reason"]


def test_live10_void_without_msg_no_blocks() -> None:
    report = lf.check(_render([*BOTH, _add(P1), _batch("Completed", P1)]))
    assert report["live10"]["verdict"] == "void"
    assert "no RejectedFetchBatch (MsgNoBlocks)" in report["live10"]["reason"]
    assert lf.verdict(report) == ("void", lf.verdict(report)[1])
    assert lf.verdict(report, ("live1",))[0] == "pass"


def test_live1_void_without_requests() -> None:
    report = lf.check("2026-01-01 00:00:00,000 vibe.cardano.node.run INFO Node started\n")
    assert report["live1"]["verdict"] == "void"
    assert report["live1"]["reason"] == "no AddedFetchRequest in the log"


# ---- lines that do not parse ----------------------------------------------


def test_a_split_trace_line_voids_both_checks() -> None:
    """Docker splits a line over 16 KiB; the cut PeersFetch or request is counted, both void."""
    lines = _render([*BOTH, _add(P1), _batch("Rejected", P1), _add(P2)]).splitlines()
    cut = lines[2][:-12]  # the cut keeps the namespace, not the whole body
    log = "\n".join([*lines[:2], cut, _ts(9) + ' "bb"],2]]}', *lines[3:]]) + "\n"
    report = lf.check(log)
    assert report["counts"]["unparsed_event_lines"] == 1
    assert report["live1"]["verdict"] == "void" and report["live10"]["verdict"] == "void"
    assert "do not parse (first at line 3" in report["live1"]["reason"]
    # A known event whose body lacks a field the checker reads is counted too.
    bad = _render([("BlockFetch.Client.AddedFetchRequest", {"peer": P1})])
    assert lf.parse(bad).unparsed == [0]


# ---- the clock: only bulk-sync requests are judged -------------------------


def test_with_a_clock_only_requests_far_behind_the_wall_clock_are_judged() -> None:
    """Deadline mode keeps blocks in flight with other peers, so a duplicate near the tip is not judged.

    Slot length 1 s from 2026-01-01T00:00:00Z. At 00:50:00 (slot 3000) a
    request ending at slot 20 is 2980 slots behind: bulk sync. The same
    duplicate at 00:00:30 (slot 30) is within 1000 + 1000 slots: not judged.
    """
    clock = lf.Clock(datetime(2026, 1, 1, tzinfo=UTC).timestamp(), 1.0)
    events = [*BOTH, _add(P1), _add(P2)]

    report = lf.check(_render(events, times=[0, 0, 0, 0]), clock)
    assert report["live1"]["judged"] == 2 and report["live1"]["verdict"] == "fail"

    report = lf.check(_render(events, times=[-2970.0] * 4), clock)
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
    events = [*BOTH, _add(P1), _batch("Rejected", P1), _add(P2)]
    text, js = lf.parse(_render(events)), lf.parse(_render(events, json_format=True))
    assert [(r.peer, r.lo, r.hi, r.lo_hash) for r in text.requests] == [
        (r.peer, r.lo, r.hi, r.lo_hash) for r in js.requests
    ]
    assert len(js.rejected) == 1 and len(js.intersections) == 2 and not js.unparsed


@pytest.mark.parametrize(
    ("events", "checks", "code", "verdict"),
    [
        ([*BOTH, _add(P1), _batch("Rejected", P1), _add(P2)], "live1,live10", 0, "pass"),
        ([*BOTH, _add(P1), _add(P2)], "live1", 1, "fail"),
        ([*BOTH, _add(P1), _batch("Completed", P1)], "live1,live10", 2, "void"),
        ([*BOTH, _add(P1), _batch("Completed", P1)], "live1", 0, "pass"),
        # One peer took part: LIVE-1 cannot have seen a duplicate.
        ([_found(P1), _add(P1), _batch("Completed", P1)], "live1", 2, "void"),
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
