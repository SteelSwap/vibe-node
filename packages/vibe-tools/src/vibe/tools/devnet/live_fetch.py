"""The LIVE-1 / LIVE-10 checker over vibe-node's block-fetch traces (M7.7.12c).

vibe-node logs its N2N fetch events at ``INFO``, one line each, the
namespace then a compact JSON body (``vibe.cardano.node.n2n_trace``):
``BlockFetch.Client.AddedFetchRequest`` (every fragment the decision adds,
``[oldest, newest, length]``), ``BlockFetch.Client.CompletedFetchBatch`` and
``BlockFetch.Client.RejectedFetchBatch`` (a batch's ``[lower, upper]``, the
second when the peer answered ``MsgNoBlocks``), ``BlockFetch.Client.ClientTerminating``
and ``ChainSync.Client.Termination`` / ``ChainSync.Client.Exception``; at
``DEBUG`` the decision logger adds ``BlockFetch.Decision.PeersFetch``, each
peer the decision saw and its decision. Points are ``[slot, hash hex]``. This
reads those lines from a log (the node's own text or JSON format, with or
without docker's RFC 3339 timestamps) and judges two rules of the Haskell
fetch logic:

LIVE-1, one peer per block in bulk sync. ``defaultBlockFetchConfiguration``
sets ``bfcMaxConcurrencyBulkSync = 1``
(``cardano-diffusion/lib/Cardano/Network/Diffusion/Configuration.hs:89-99``),
and in bulk sync the decision drops every block already in flight with
another peer (``filterNotAlreadyInFlightWithOtherPeers``,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision.hs:651-692``),
over the peers that have both a candidate and a fetch client
(``fetchDecisionsForStateSnapshot``,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:204-281``). A
violation is a request whose slot range overlaps a range still in flight with
another peer the decision counted. Two rules read that, by what the log holds:

* ``decisions`` (the log has ``PeersFetch`` lines): :func:`live1_violations`,
  the loopback test's rule. The decision of a request is the last
  ``PeersFetch`` before it (``fetchLogicIteration`` traces it, then posts the
  requests, on one thread). Two connections' overlapping requests are a
  violation when that decision still saw the first connection, unless it had
  refused the range first or the decision declined it as shutting down
  (``FetchDeclinePeerShutdown``).
* ``in-flight`` (``INFO`` only): a peer's ranges are in flight from its
  ``AddedFetchRequest`` until a ``CompletedFetchBatch`` or a
  ``RejectedFetchBatch`` of the peer covers them (the in-flight set loses a
  block when it arrives or is refused: ``completeBlockDownload`` and
  ``rejectedFetchBatch``,
  ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientState.hs:580-694``),
  or until the peer's fetch client ends (``ClientTerminating``: its status is
  then ``PeerFetchStatusShutdown``, whose blocks the filter skips) or its
  chain-sync client ends (the peer leaves the decision). Batches are matched
  by slot interval, not by fragment: ``addNewFetchRequest`` merges a request
  with the unacknowledged one (``ClientState.hs:484-541``), so a batch may
  span several added fragments.

Deadline mode keeps every block (``filterNotAlreadyInFlightWithOtherPeers
FetchModeDeadline``), so a block may be in flight with two peers there; only
requests made in bulk sync are judged. ``praosFetchMode`` is bulk sync when
the selected chain's head is at least ``maxSlotsBehind = 1000`` slots behind
the wall-clock slot (``Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs:102-129``,
vibe's ``praos_fetch_mode``). The log has no fetch mode and no chain head,
so with a :class:`Clock` (the devnet's ``systemStart`` and ``slotLength``) a
request is judged when its newest slot is at least 1000 + ``margin`` slots
behind the slot of its log line: the head is at or below that slot unless the
request is on a fork, and the margin (default 1000 slots) covers the fork.
Requests nearer the tip, or on lines with no time, are counted, not judged.
Without a clock every request is judged: the caller states the whole log is
bulk sync (a chain whose slots are all long past, as the loopback test's).

LIVE-10, a refused range goes to another peer: every ``RejectedFetchBatch``
range must be overlapped by an ``AddedFetchRequest`` of another peer later in
the log (``rejectedFetchBatch`` takes the range out of the peer's in-flight
set, so the next decision can give it to a peer that has it). A log with no
``RejectedFetchBatch`` is ``void``: no peer answered ``MsgNoBlocks``, so the
rule was never exercised.

Standard library only: the battery step ``infra/devnet/scripts/battery_steps/live_fetch.sh``
runs it on the devnet host's own python3 with ``PYTHONPATH=packages/vibe-tools/src``::

    python3 -m vibe.tools.devnet.live_fetch LOG --out report.json \\
        [--system-start 2026-01-01T00:00:00Z --slot-length 0.1] [--checks live1,live10]

Exit 0 pass, 1 fail, 2 void (the worst verdict of the checks asked for).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

ADDED_FETCH_REQUEST = "BlockFetch.Client.AddedFetchRequest"
COMPLETED_FETCH_BATCH = "BlockFetch.Client.CompletedFetchBatch"
REJECTED_FETCH_BATCH = "BlockFetch.Client.RejectedFetchBatch"
CLIENT_TERMINATING = "BlockFetch.Client.ClientTerminating"
PEERS_FETCH = "BlockFetch.Decision.PeersFetch"
CHAIN_SYNC_TERMINATION = "ChainSync.Client.Termination"
CHAIN_SYNC_EXCEPTION = "ChainSync.Client.Exception"
#: ``maxSlotsBehind`` of ``praosFetchMode``.
MAX_SLOTS_BEHIND = 1000
#: Slots past ``MAX_SLOTS_BEHIND`` a request must be to be judged with a clock.
DEFAULT_MARGIN_SLOTS = 1000
#: How many violations or unrefetched ranges a report lists.
REPORT_LIMIT = 20
CHECKS = ("live1", "live10")

_EVENT = re.compile(
    r"(?<![\w.])((?:BlockFetch\.(?:Client|Decision)|ChainSync\.Client)\.\w+) (\{.*\})\s*$"
)
_DOCKER_TS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z\s")
_ASCTIME = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3}) ")


@dataclass(frozen=True)
class Request:
    """One fragment of an ``AddedFetchRequest``, or a batch's range: the log
    line, the connection, its slot interval and the line's time (POSIX
    seconds, ``None`` if the line has none).
    """

    line: int
    peer: str
    lo: int
    hi: int
    at: float | None = None

    def overlaps(self, other: Request) -> bool:
        return self.lo <= other.hi and other.lo <= self.hi

    def as_json(self) -> dict[str, Any]:
        return {"line": self.line + 1, "peer": self.peer, "slots": [self.lo, self.hi]}


@dataclass
class FetchLog:
    """The fetch traces of one log, in log order.

    ``requests``: every fragment of every ``AddedFetchRequest``.
    ``completed`` and ``rejected``: the batches that ended, and the ranges a
    peer answered with ``MsgNoBlocks``. ``ended``: ``(line, peer, event)``
    of each ``ClientTerminating`` and chain-sync ``Termination`` /
    ``Exception``. ``decisions``: each ``PeersFetch`` as its line and each
    peer the decision saw, with its decision (the points requested, or the
    decline).
    """

    requests: list[Request] = field(default_factory=list)
    completed: list[Request] = field(default_factory=list)
    rejected: list[Request] = field(default_factory=list)
    ended: list[tuple[int, str, str]] = field(default_factory=list)
    decisions: list[tuple[int, dict[str, Any]]] = field(default_factory=list)

    def peers_deciding(self, line: int) -> dict[str, Any] | None:
        """The peers of the decision whose ``AddedFetchRequest`` is at ``line``.

        ``fetchLogicIteration`` traces ``PeersFetch``, then posts the requests,
        each traced ``AddedFetchRequest`` (ouroboros-network
        ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:122-199``),
        all on the decision thread: the request's decision is the last
        ``PeersFetch`` before it. ``None`` when there is none.
        """
        before = [peers for n, peers in self.decisions if n < line]
        return before[-1] if before else None


@dataclass(frozen=True)
class Clock:
    """The devnet's slot clock: ``systemStart`` (POSIX seconds) and ``slotLength``."""

    system_start: float
    slot_length: float

    def slot_at(self, t: float) -> int:
        return int((t - self.system_start) // self.slot_length)


@dataclass(frozen=True)
class Violation:
    """A LIVE-1 violation: ``later`` asked for slots ``first`` (another peer's) still held.

    ``first`` is ``None`` when the request has no ``PeersFetch`` before it in
    a log that has decisions, or its own peer is missing from its decision:
    the decision rule cannot be read for it, which fails the check.
    """

    first: Request | None
    later: Request
    why: str

    def as_json(self) -> dict[str, Any]:
        return {
            "first": None if self.first is None else self.first.as_json(),
            "later": self.later.as_json(),
            "why": self.why,
        }


def _slots(lo: Any, hi: Any) -> tuple[int, int]:
    slots = [p[0] for p in (lo, hi) if p is not None]
    return min(slots), max(slots)


def parse_time(line: str) -> float | None:
    """The time of a log line: docker's RFC 3339 prefix, else the node's ``asctime`` (UTC)."""
    m = _DOCKER_TS.match(line)
    if m:
        frac = float(m.group(2) or 0.0)
        return datetime.fromisoformat(m.group(1)).replace(tzinfo=UTC).timestamp() + frac
    m = _ASCTIME.search(line)
    if m:
        t = datetime.fromisoformat(m.group(1)).replace(tzinfo=UTC).timestamp()
        return t + int(m.group(2)) / 1000
    return None


def _event(line: str) -> tuple[str, dict[str, Any]] | None:
    """The namespace and body of an N2N trace line, or ``None``.

    A line of the node's JSON format (``VIBE_LOG_FORMAT=json``) carries the
    trace in its ``message``.
    """
    j = line.find("{")
    if j >= 0 and '"message"' in line:
        try:
            obj = json.loads(line[j:])
        except ValueError:
            obj = None
        if isinstance(obj, dict) and isinstance(obj.get("message"), str):
            line = obj["message"]
    m = _EVENT.search(line)
    if not m:
        return None
    try:
        body = json.loads(m.group(2))
    except ValueError:
        return None
    return (m.group(1), body) if isinstance(body, dict) else None


def parse(log: str) -> FetchLog:
    """The fetch traces of a log."""
    out = FetchLog()
    for n, line in enumerate(log.splitlines()):
        ev = _event(line)
        if ev is None:
            continue
        name, body = ev
        if name == PEERS_FETCH:
            out.decisions.append((n, {d["peer"]: d["decision"] for d in body["decisions"]}))
            continue
        peer = body.get("peer")
        if not isinstance(peer, str):
            continue
        if name == ADDED_FETCH_REQUEST:
            at = parse_time(line)
            for lo, hi, _n in body["ranges"]:
                out.requests.append(Request(n, peer, *_slots(lo, hi), at))
        elif name in (COMPLETED_FETCH_BATCH, REJECTED_FETCH_BATCH):
            r = Request(n, peer, *_slots(*body["range"]), parse_time(line))
            (out.rejected if name == REJECTED_FETCH_BATCH else out.completed).append(r)
        elif name in (CLIENT_TERMINATING, CHAIN_SYNC_TERMINATION, CHAIN_SYNC_EXCEPTION):
            out.ended.append((n, peer, name))
    return out


def in_bulk_sync(
    req: Request, clock: Clock | None, margin: int = DEFAULT_MARGIN_SLOTS
) -> bool | None:
    """Whether ``req`` is judged as a bulk-sync request: ``None`` when its line has no time."""
    if clock is None:
        return True
    if req.at is None:
        return None
    return clock.slot_at(req.at) - req.hi >= MAX_SLOTS_BEHIND + margin


def live1_violations(fetch: FetchLog, judged: set[int] | None = None) -> list[Violation]:
    """The LIVE-1 violations of a log with ``PeersFetch`` decisions, as ``(first, later)``.

    In bulk sync the decision drops the blocks already in flight with other
    peers (``filterNotAlreadyInFlightWithOtherPeers``, ouroboros-network
    ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision.hs:651-692``),
    over the peers that have both a candidate and a fetch client
    (``fetchDecisionsForStateSnapshot``, ``Map.intersectionWith``,
    ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:204-281``).
    Its blocks leave a peer's in-flight set when the batch completes (they
    are then fetched, and never asked again) or is refused
    (``rejectedFetchBatch``, LIVE-10,
    ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientState.hs:658-694``).
    When the peer's chain-sync client ends, the peer leaves the decision
    with its blocks; a peer whose fetch client is ending
    (``PeerFetchStatusShutdown``) stays in it, but its blocks no longer count.

    So when two connections' requests overlap, the decision that made the
    later one must not have seen the first connection, unless that
    connection had refused the range or was shutting down
    (``FetchDeclinePeerShutdown``). The check reads the decision's peers
    from its ``PeersFetch`` trace, logged on the decision thread just before
    the request: an idle connection that already fetched the blocks is still
    in it, a connection whose chain-sync client ended is not. A shutting-down
    peer whose decision was declined for another reason first is not told
    apart.

    ``judged`` is the set of indexes into ``fetch.requests`` taken as bulk
    sync (``None``: all). A later request with no ``PeersFetch`` before it,
    or missing from its own decision, is a :class:`Violation` with no
    ``first``.
    """
    out: list[Violation] = []
    for i, first in enumerate(fetch.requests):
        for j in range(i + 1, len(fetch.requests)):
            later = fetch.requests[j]
            if judged is not None and j not in judged:
                continue
            if later.peer == first.peer or not later.overlaps(first):
                continue
            if any(
                r.peer == first.peer and r.line < later.line and r.overlaps(later)
                for r in fetch.rejected
            ):
                continue
            deciding = fetch.peers_deciding(later.line)
            if deciding is None or later.peer not in deciding:
                out.append(Violation(None, later, "its own peer is not in a PeersFetch before it"))
                continue
            if "FetchDeclinePeerShutdown" in str(deciding.get(first.peer)):
                continue
            if first.peer in deciding:
                out.append(Violation(first, later, "the decision still saw the first peer"))
    return out


def _subtract(held: list[Request], cut: Request) -> list[Request]:
    """``held`` less the slots of ``cut`` (integer slot intervals)."""
    out = []
    for r in held:
        if not r.overlaps(cut):
            out.append(r)
            continue
        if r.lo < cut.lo:
            out.append(Request(r.line, r.peer, r.lo, cut.lo - 1, r.at))
        if cut.hi < r.hi:
            out.append(Request(r.line, r.peer, cut.hi + 1, r.hi, r.at))
    return out


def in_flight_violations(fetch: FetchLog, judged: set[int] | None = None) -> list[Violation]:
    """The LIVE-1 violations of an ``INFO``-only log: a request overlapping another peer's in-flight range.

    Replays the log: an ``AddedFetchRequest`` adds its ranges to its peer's
    in-flight slots; a ``CompletedFetchBatch`` or ``RejectedFetchBatch``
    takes its range out (``completeBlockDownload`` / ``rejectedFetchBatch``);
    ``ClientTerminating`` and a chain-sync ``Termination`` or ``Exception``
    clear the peer (its status is ``PeerFetchStatusShutdown``, or it left the
    decision). ``judged`` as in :func:`live1_violations`.
    """
    events: list[tuple[int, int, str, Any]] = []
    for i, r in enumerate(fetch.requests):
        events.append((r.line, 0, "add", (i, r)))
    for r in fetch.completed + fetch.rejected:
        events.append((r.line, 1, "done", r))
    for n, peer, _name in fetch.ended:
        events.append((n, 2, "end", peer))
    events.sort(key=lambda e: (e[0], e[1]))
    held: dict[str, list[Request]] = {}
    out: list[Violation] = []
    for _n, _k, kind, x in events:
        if kind == "add":
            i, r = x
            if judged is None or i in judged:
                for peer, ranges in held.items():
                    if peer == r.peer:
                        continue
                    out.extend(
                        Violation(h, r, "overlaps a range in flight with another peer")
                        for h in ranges
                        if h.overlaps(r)
                    )
            held.setdefault(r.peer, []).append(r)
        elif kind == "done":
            held[x.peer] = _subtract(held.get(x.peer, []), x)
        else:
            held.pop(x, None)
    return out


def live10_unrefetched(fetch: FetchLog) -> list[Request]:
    """The ``RejectedFetchBatch`` ranges no other peer is asked for later in the log."""
    return [
        rej
        for rej in fetch.rejected
        if not any(
            r.line > rej.line and r.peer != rej.peer and r.overlaps(rej) for r in fetch.requests
        )
    ]


def check(
    log: str,
    clock: Clock | None = None,
    margin: int = DEFAULT_MARGIN_SLOTS,
) -> dict[str, Any]:
    """The report of both checks over a log: counts, and per check a verdict and its reason."""
    fetch = parse(log)
    judged: set[int] = set()
    untimed = 0
    for i, r in enumerate(fetch.requests):
        bulk = in_bulk_sync(r, clock, margin)
        if bulk:
            judged.add(i)
        elif bulk is None:
            untimed += 1
    peers: dict[str, int] = {}
    for r in fetch.requests:
        peers[r.peer] = peers.get(r.peer, 0) + 1
    counts = {
        "added_fetch_request_ranges": len(fetch.requests),
        "completed_fetch_batch": len(fetch.completed),
        "rejected_fetch_batch": len(fetch.rejected),
        "peers_fetch": len(fetch.decisions),
        "client_or_chain_sync_ended": len(fetch.ended),
        "requests_per_peer": peers,
    }

    rule = "decisions" if fetch.decisions else "in-flight"
    live1: dict[str, Any] = {
        "rule": rule,
        "judged": len(judged),
        "not_bulk_sync": len(fetch.requests) - len(judged) - untimed,
        "untimed": untimed,
        "clock": None
        if clock is None
        else {"system_start": clock.system_start, "slot_length": clock.slot_length},
        "margin_slots": margin,
    }
    if not judged:
        live1["verdict"] = "void"
        live1["reason"] = (
            "no AddedFetchRequest in the log"
            if not fetch.requests
            else "no AddedFetchRequest made in bulk sync "
            f"(each within {MAX_SLOTS_BEHIND} + {margin} slots of the wall-clock slot, or untimed)"
        )
        live1["violations"] = []
    else:
        found = (
            live1_violations(fetch, judged)
            if rule == "decisions"
            else in_flight_violations(fetch, judged)
        )
        live1["violation_count"] = len(found)
        live1["violations"] = [v.as_json() for v in found[:REPORT_LIMIT]]
        if found:
            live1["verdict"] = "fail"
            live1["reason"] = (
                f"{len(found)} request(s) overlap a range another peer held "
                f"(rule {rule}, {len(judged)} bulk-sync ranges judged)"
            )
        else:
            live1["verdict"] = "pass"
            live1["reason"] = (
                f"{len(judged)} bulk-sync ranges over {len(peers)} peer(s), "
                f"none in flight with two peers (rule {rule})"
            )

    unrefetched = live10_unrefetched(fetch)
    live10: dict[str, Any] = {
        "rejected": len(fetch.rejected),
        "refetched": len(fetch.rejected) - len(unrefetched),
        "unrefetched": [r.as_json() for r in unrefetched[:REPORT_LIMIT]],
    }
    if not fetch.rejected:
        live10["verdict"] = "void"
        live10["reason"] = (
            "no RejectedFetchBatch (MsgNoBlocks) in the log: no peer refused a range"
        )
    elif unrefetched:
        live10["verdict"] = "fail"
        live10["reason"] = (
            f"{len(unrefetched)} of {len(fetch.rejected)} MsgNoBlocks range(s) "
            "never requested from another peer"
        )
    else:
        live10["verdict"] = "pass"
        live10["reason"] = (
            f"each of {len(fetch.rejected)} MsgNoBlocks range(s) requested from another peer"
        )
    return {"counts": counts, "live1": live1, "live10": live10}


_ORDER = {"pass": 0, "void": 1, "fail": 2}


def verdict(report: dict[str, Any], checks: tuple[str, ...] = CHECKS) -> tuple[str, str]:
    """The worst verdict of ``checks`` (pass, void, fail) and the reasons joined."""
    worst = max((report[c]["verdict"] for c in checks), key=_ORDER.__getitem__)
    reason = "; ".join(
        f"{c.upper()} {report[c]['verdict']}: {report[c]['reason']}" for c in checks
    )
    return worst, reason


def _clock(system_start: str | None, slot_length: float | None) -> Clock | None:
    if system_start is None and slot_length is None:
        return None
    if system_start is None or slot_length is None:
        raise SystemExit("--system-start and --slot-length go together")
    t = datetime.fromisoformat(system_start.replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=UTC)
    return Clock(t.timestamp(), float(slot_length))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python3 -m vibe.tools.devnet.live_fetch")
    p.add_argument("log", type=Path, help="vibe-node's log (text or JSON format)")
    p.add_argument("--out", type=Path, required=True, help="the report JSON")
    p.add_argument("--system-start", help="the devnet's systemStart (RFC 3339)")
    p.add_argument("--slot-length", type=float, help="the devnet's slotLength (s)")
    p.add_argument("--margin-slots", type=int, default=DEFAULT_MARGIN_SLOTS)
    p.add_argument("--checks", default=",".join(CHECKS), help="live1, live10 or both")
    a = p.parse_args(argv)
    checks = tuple(c for c in a.checks.split(",") if c)
    if not checks or any(c not in CHECKS for c in checks):
        p.error(f"--checks takes {', '.join(CHECKS)}")
    report = check(
        a.log.read_text(errors="replace"), _clock(a.system_start, a.slot_length), a.margin_slots
    )
    v, reason = verdict(report, checks)
    report.update(checks=list(checks), verdict=v, reason=reason)
    a.out.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    print(f"live fetch check: {v}: {reason}")
    return {"pass": 0, "fail": 1}.get(v, 2)


if __name__ == "__main__":
    sys.exit(main())
