"""The LIVE-1 / LIVE-10 checker over vibe-node's block-fetch traces (M7.7.12c).

vibe-node logs its N2N fetch events at ``INFO``, one line each, the
namespace then a compact JSON body (``vibe.cardano.node.n2n_trace``):
``BlockFetch.Client.AddedFetchRequest`` (every fragment the decision adds,
``[oldest, newest, length]``), ``BlockFetch.Client.CompletedFetchBatch`` and
``BlockFetch.Client.RejectedFetchBatch`` (a batch's ``[lower, upper]``, the
second when the peer answered ``MsgNoBlocks``), ``BlockFetch.Client.ClientTerminating``
(with the pipelined requests still outstanding), and
``ChainSync.Client.FoundIntersection`` / ``RolledBack`` / ``Termination`` /
``Exception``; at ``DEBUG`` the decision logger adds
``BlockFetch.Decision.PeersFetch``, each peer the decision saw and its
decision, and the chain-sync logger ``ChainSync.Client.DownloadedHeader``.
Points are ``[slot, hash hex]``. This reads those lines from a log (the
node's own text or JSON format, with or without docker's RFC 3339
timestamps) and judges two rules of the Haskell fetch logic.

A line that names one of those events but does not parse (docker splits a
line over 16 KiB, and a DEBUG ``PeersFetch`` lists every point it asks for)
is counted, and makes both checks void: a request judged against the wrong
decision, or a refetch that went missing, could decide the verdict.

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
another peer the decision counted. Two rules read that:

* ``decisions``, for the requests after the first ``PeersFetch`` line:
  :func:`live1_violations`, the loopback test's rule. The decision of a
  request is the last ``PeersFetch`` before it (``fetchLogicIteration``
  traces it, then posts the requests, on one thread). Two connections'
  overlapping requests are a violation when that decision still saw the
  first connection, unless it had refused the range first or the decision
  declined it as shutting down (``FetchDeclinePeerShutdown``).
* ``in-flight``, for the requests before it (an ``INFO``-only log, or the
  part of a log before ``DEBUG`` decisions start): a peer's ranges are in
  flight from its ``AddedFetchRequest`` until a ``CompletedFetchBatch`` or a
  ``RejectedFetchBatch`` of the peer covers them (``completeBlockDownload``
  and ``rejectedFetchBatch``,
  ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/ClientState.hs:580-694``),
  or until the peer leaves: its chain-sync client ends, or its fetch client
  ends. The sender's ``senderAwait`` traces ``ClientTerminating n`` when it
  sees ``Terminate`` (``BlockFetch/Client.hs:109-129``); it then collects its
  ``n`` pipelined responses (``senderTerminate``, :186-190), and only the
  registry's ``unregister`` sets ``PeerFetchStatusShutdown``
  (``ClientRegistry.hs:155-168``). ``filterNotAlreadyInFlightWithOtherPeers``
  skips the blocks of a peer in that status (``Decision.hs:651-688``). So the
  peer's ranges stay in flight until ``n`` more of its batches end (at once when
  ``n = 0``). Batches are matched by slot interval, not by fragment:
  ``addNewFetchRequest`` merges a request with the unacknowledged one
  (``ClientState.hs:484-541``), so a batch may span several added fragments.

vibe updates a peer's in-flight set in one transaction and traces the batch's
end after it (``blockfetch_client_state.py``: ``atomically(stm)`` then
``tracer(...)``), so the decision thread, woken by that update, may log the
next request before the end line. An overlap whose range its peer releases
(a batch end, or its chain-sync end) within :data:`ORDER_WINDOW_S` seconds
after the request is ``ordering-ambiguous``: reported, not failed. Lines with
no time are never ambiguous.

LIVE-1 needs two peers: a run that fetched from one peer can show no
duplicate. The peers that took part are, per judged request, the peers of its
``PeersFetch`` (decisions rule) or the peers with a chain-sync
``FoundIntersection`` and no chain-sync end before it (in-flight rule).
LIVE-1 is void when no judged request had two; a window that begins after
the intersections were found counts none. With
``bfcMaxConcurrencyBulkSync = 1`` the requests themselves may all go to one
peer, so the requests per peer cannot show it.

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

LIVE-10, a refused range goes to another peer that has it. On ``MsgNoBlocks``
the client's ``receiverBusy`` runs ``rejectedFetchBatch``
(``BlockFetch/Client.hs:193-215``), which takes the range out of the peer's in-flight set, so a later decision can give those
blocks to another peer whose candidate has them; when the serving peer
rolled back off that fork, often no peer has them and Haskell asks no one.
Each ``RejectedFetchBatch`` made in bulk sync (the clock as for LIVE-1) is:

* ``refetched`` when another peer's request, before or after it, covers it
  by hash: an endpoint hash of the request is an endpoint hash of the
  refused range, or the request's slots hold an endpoint of the range whose
  header that peer had downloaded (``DownloadedHeader``, ``DEBUG``) before
  the request. A request at the same slots on another fork is not one.
* ``unrefetched`` (fail) when not refetched and the log shows another peer
  with the blocks: a ``DownloadedHeader`` of an endpoint hash that its
  chain-sync did not roll back below, and did not end after.
* ``unresolved`` (void) otherwise: nothing shows that another peer had them.

LIVE-10 is void when no range was refused in bulk sync, or any is unresolved
and none failed.

Standard library only: the battery step ``infra/devnet/scripts/battery_steps/live_fetch.sh``
runs it on the devnet host's own python3 with ``PYTHONPATH=packages/vibe-tools/src``::

    python3 -m vibe.tools.devnet.live_fetch LOG --out report.json \\
        [--system-start 2026-01-01T00:00:00Z --slot-length 0.1] [--checks live1,live10]

Exit 0 pass, 1 fail, 2 void (the worst verdict of the checks asked for).
"""

from __future__ import annotations

import argparse
import bisect
import heapq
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
CHAIN_SYNC_FOUND_INTERSECTION = "ChainSync.Client.FoundIntersection"
CHAIN_SYNC_ROLLED_BACK = "ChainSync.Client.RolledBack"
CHAIN_SYNC_DOWNLOADED_HEADER = "ChainSync.Client.DownloadedHeader"
CHAIN_SYNC_TERMINATION = "ChainSync.Client.Termination"
CHAIN_SYNC_EXCEPTION = "ChainSync.Client.Exception"
#: The events the checker reads; a line naming one that does not parse is counted.
KNOWN_EVENTS = (
    ADDED_FETCH_REQUEST,
    COMPLETED_FETCH_BATCH,
    REJECTED_FETCH_BATCH,
    CLIENT_TERMINATING,
    PEERS_FETCH,
    CHAIN_SYNC_FOUND_INTERSECTION,
    CHAIN_SYNC_ROLLED_BACK,
    CHAIN_SYNC_DOWNLOADED_HEADER,
    CHAIN_SYNC_TERMINATION,
    CHAIN_SYNC_EXCEPTION,
)
CHAIN_SYNC_ENDS = (CHAIN_SYNC_TERMINATION, CHAIN_SYNC_EXCEPTION)
#: ``maxSlotsBehind`` of ``praosFetchMode``.
MAX_SLOTS_BEHIND = 1000
#: Slots past ``MAX_SLOTS_BEHIND`` a request must be to be judged with a clock.
DEFAULT_MARGIN_SLOTS = 1000
#: Seconds after a request within which its peer's release line makes an overlap ambiguous.
ORDER_WINDOW_S = 1.0
#: How many violations or unrefetched ranges a report lists.
REPORT_LIMIT = 20
CHECKS = ("live1", "live10")

_EVENT = re.compile(
    r"(?<![\w.])((?:BlockFetch\.(?:Client|Decision)|ChainSync\.Client)\.\w+) (\{.*\})\s*$"
)
_KNOWN = re.compile(r"(?<![\w.])(?:" + "|".join(re.escape(e) for e in KNOWN_EVENTS) + r") \{")
_DOCKER_TS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z\s")
_ASCTIME = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),(\d{3}) ")


@dataclass(frozen=True)
class Request:
    """One fragment of an ``AddedFetchRequest``, or a batch's range: the log
    line, the connection, its slot interval, the line's time (POSIX
    seconds, ``None`` if the line has none) and the hashes of its oldest and
    newest point (``None`` when unknown).
    """

    line: int
    peer: str
    lo: int
    hi: int
    at: float | None = None
    lo_hash: str | None = None
    hi_hash: str | None = None

    def overlaps(self, other: Request) -> bool:
        return self.lo <= other.hi and other.lo <= self.hi

    def hashes(self) -> set[str]:
        return {h for h in (self.lo_hash, self.hi_hash) if h}

    def as_json(self) -> dict[str, Any]:
        return {"line": self.line + 1, "peer": self.peer, "slots": [self.lo, self.hi]}


@dataclass(frozen=True)
class End:
    """A peer's end line: ``ClientTerminating`` (``outstanding`` pipelined
    requests) or a chain-sync ``Termination`` / ``Exception``.
    """

    line: int
    peer: str
    name: str
    outstanding: int | None = None
    at: float | None = None


@dataclass
class FetchLog:
    """The fetch traces of one log, in log order.

    ``requests``: every fragment of every ``AddedFetchRequest``.
    ``completed`` and ``rejected``: the batches that ended, and the ranges a
    peer answered with ``MsgNoBlocks``. ``ended``: each ``ClientTerminating``
    and chain-sync ``Termination`` / ``Exception``. ``decisions``: each
    ``PeersFetch`` as its line and each peer the decision saw, with its
    decision (the points requested, or the decline). ``intersections``:
    ``(line, peer)`` of each chain-sync ``FoundIntersection``. ``headers``:
    ``(line, peer, slot, hash)`` of each ``DownloadedHeader``. ``rollbacks``:
    ``(line, peer, slot)`` of each ``RolledBack`` (``None`` slot: genesis).
    ``unparsed``: the lines that name a known event but do not parse.
    """

    requests: list[Request] = field(default_factory=list)
    completed: list[Request] = field(default_factory=list)
    rejected: list[Request] = field(default_factory=list)
    ended: list[End] = field(default_factory=list)
    decisions: list[tuple[int, dict[str, Any]]] = field(default_factory=list)
    intersections: list[tuple[int, str]] = field(default_factory=list)
    headers: list[tuple[int, str, int, str]] = field(default_factory=list)
    rollbacks: list[tuple[int, str, int | None]] = field(default_factory=list)
    unparsed: list[int] = field(default_factory=list)
    _decision_lines: list[int] | None = field(default=None, repr=False, compare=False)

    def peers_deciding(self, line: int) -> dict[str, Any] | None:
        """The peers of the decision whose ``AddedFetchRequest`` is at ``line``.

        ``fetchLogicIteration`` traces ``PeersFetch``, then posts the requests,
        each traced ``AddedFetchRequest`` (ouroboros-network
        ``ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:122-199``),
        all on the decision thread: the request's decision is the last
        ``PeersFetch`` before it. ``None`` when there is none.
        """
        if self._decision_lines is None or len(self._decision_lines) != len(self.decisions):
            self._decision_lines = [n for n, _ in self.decisions]
        k = bisect.bisect_left(self._decision_lines, line)
        return self.decisions[k - 1][1] if k else None

    def first_decision_line(self) -> int | None:
        return self.decisions[0][0] if self.decisions else None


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


def _req(n: int, peer: str, lo: Any, hi: Any, at: float | None) -> Request:
    """The request or batch of two points (either may be ``None``, genesis)."""
    slots = [int(p[0]) for p in (lo, hi) if p is not None]
    return Request(
        n,
        peer,
        min(slots),
        max(slots),
        at,
        None if lo is None else str(lo[1]),
        None if hi is None else str(hi[1]),
    )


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


def _record(out: FetchLog, n: int, line: str, name: str, body: dict[str, Any]) -> None:
    """Add one parsed event. Raises ``KeyError``, ``TypeError``, ``ValueError``
    or ``IndexError`` when its body lacks a field the checker reads.
    """
    if name == PEERS_FETCH:
        out.decisions.append((n, {d["peer"]: d["decision"] for d in body["decisions"]}))
        return
    peer = body["peer"]
    if not isinstance(peer, str):
        raise TypeError("peer is not a string")
    at = parse_time(line)
    if name == ADDED_FETCH_REQUEST:
        out.requests.extend(_req(n, peer, lo, hi, at) for lo, hi, _n in body["ranges"])
    elif name in (COMPLETED_FETCH_BATCH, REJECTED_FETCH_BATCH):
        lo, hi = body["range"]
        r = _req(n, peer, lo, hi, at)
        (out.rejected if name == REJECTED_FETCH_BATCH else out.completed).append(r)
    elif name == CLIENT_TERMINATING:
        out.ended.append(End(n, peer, name, int(body["outstanding"]), at))
    elif name in CHAIN_SYNC_ENDS:
        out.ended.append(End(n, peer, name, None, at))
    elif name == CHAIN_SYNC_FOUND_INTERSECTION:
        out.intersections.append((n, peer))
    elif name == CHAIN_SYNC_DOWNLOADED_HEADER:
        out.headers.append((n, peer, int(body["slot"]), str(body["hash"])))
    elif name == CHAIN_SYNC_ROLLED_BACK:
        tip = body["tip"]
        out.rollbacks.append((n, peer, None if tip is None else int(tip[0])))


def parse(log: str) -> FetchLog:
    """The fetch traces of a log; a line naming a known event that does not parse is counted."""
    out = FetchLog()
    for n, line in enumerate(log.splitlines()):
        ev = _event(line)
        if ev is None or ev[0] not in KNOWN_EVENTS:
            if _KNOWN.search(line):
                out.unparsed.append(n)
            continue
        try:
            _record(out, n, line, *ev)
        except KeyError, TypeError, ValueError, IndexError:
            out.unparsed.append(n)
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


def _soon_after(later: float | None, earlier: float | None) -> bool:
    return later is not None and earlier is not None and 0 <= later - earlier <= ORDER_WINDOW_S


def _released_soon(fetch: FetchLog, peer: str, rng: Request, after: Request) -> bool:
    """Whether ``peer`` releases slots of ``rng`` on a line just after ``after``.

    A batch end of ``peer`` overlapping ``rng``, or ``peer``'s chain-sync end,
    logged after ``after`` and within :data:`ORDER_WINDOW_S` of it: vibe
    traces a batch's end after the transaction that released it, so the
    decision may have logged ``after`` first. Needs both lines' times.
    """
    if any(
        r.peer == peer and r.line > after.line and _soon_after(r.at, after.at) and r.overlaps(rng)
        for r in fetch.completed + fetch.rejected
    ):
        return True
    return any(
        e.peer == peer
        and e.name in CHAIN_SYNC_ENDS
        and e.line > after.line
        and _soon_after(e.at, after.at)
        for e in fetch.ended
    )


def _overlapping_pairs(requests: list[Request]) -> list[tuple[int, int]]:
    """Every pair ``(i, j)``, ``i < j``, of requests of different peers whose slots overlap.

    A sweep by slot: requests sorted by their lowest slot, the active ones in
    a heap by their highest slot, so the cost is the sort plus the pairs.
    """
    order = sorted(range(len(requests)), key=lambda k: requests[k].lo)
    active: list[tuple[int, int]] = []
    pairs: list[tuple[int, int]] = []
    for k in order:
        r = requests[k]
        while active and active[0][0] < r.lo:
            heapq.heappop(active)
        pairs.extend((min(a, k), max(a, k)) for _hi, a in active if requests[a].peer != r.peer)
        heapq.heappush(active, (r.hi, k))
    pairs.sort()
    return pairs


def live1_violations(
    fetch: FetchLog,
    judged: set[int] | None = None,
    ambiguous: list[Violation] | None = None,
) -> list[Violation]:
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
    apart. A refusal by the first connection logged within
    :data:`ORDER_WINDOW_S` after the later request is ordering-ambiguous: the
    pair goes to ``ambiguous`` (when given), not to the violations.

    The overlapping pairs come from a sweep by slot and each decision from a
    bisection, so a long ``DEBUG`` log costs about its sort.

    ``judged`` is the set of indexes into ``fetch.requests`` taken as bulk
    sync (``None``: all). A later request with no ``PeersFetch`` before it,
    or missing from its own decision, is one :class:`Violation` with no
    ``first``.
    """
    out: list[Violation] = []
    unread: set[int] = set()
    rejected_by: dict[str, list[Request]] = {}
    for r in fetch.rejected:
        rejected_by.setdefault(r.peer, []).append(r)
    for i, j in _overlapping_pairs(fetch.requests):
        first, later = fetch.requests[i], fetch.requests[j]
        if judged is not None and j not in judged:
            continue
        refused = [r for r in rejected_by.get(first.peer, []) if r.overlaps(later)]
        if any(r.line < later.line for r in refused):
            continue
        deciding = fetch.peers_deciding(later.line)
        if deciding is None or later.peer not in deciding:
            if j not in unread:
                unread.add(j)
                out.append(Violation(None, later, "its own peer is not in a PeersFetch before it"))
            continue
        if "FetchDeclinePeerShutdown" in str(deciding.get(first.peer)):
            continue
        if first.peer not in deciding:
            continue
        v = Violation(first, later, "the decision still saw the first peer")
        if any(r.line > later.line and _soon_after(r.at, later.at) for r in refused):
            if ambiguous is not None:
                ambiguous.append(v)
            continue
        out.append(v)
    return out


def _subtract(held: list[Request], cut: Request) -> list[Request]:
    """``held`` less the slots of ``cut`` (integer slot intervals)."""
    out = []
    for r in held:
        if not r.overlaps(cut):
            out.append(r)
            continue
        if r.lo < cut.lo:
            out.append(Request(r.line, r.peer, r.lo, cut.lo - 1, r.at, r.lo_hash, None))
        if cut.hi < r.hi:
            out.append(Request(r.line, r.peer, cut.hi + 1, r.hi, r.at, None, r.hi_hash))
    return out


def in_flight_violations(
    fetch: FetchLog,
    judged: set[int] | None = None,
    ambiguous: list[Violation] | None = None,
) -> list[Violation]:
    """The LIVE-1 violations of an ``INFO``-only log: a request overlapping another peer's in-flight range.

    Replays the log: an ``AddedFetchRequest`` adds its ranges to its peer's
    in-flight slots; a ``CompletedFetchBatch`` or ``RejectedFetchBatch``
    takes its range out (``completeBlockDownload`` / ``rejectedFetchBatch``);
    a chain-sync ``Termination`` or ``Exception`` clears the peer (it left
    the decision). ``ClientTerminating n`` clears the peer once ``n`` more of
    its batches have ended (at once when ``n = 0``): the sender collects its
    outstanding responses first, and the status turns
    ``PeerFetchStatusShutdown`` only at ``unregister``. An overlap whose
    range its peer releases within :data:`ORDER_WINDOW_S` after the request
    goes to ``ambiguous`` (when given). ``judged`` as in
    :func:`live1_violations`.
    """
    events: list[tuple[int, int, str, Any]] = []
    for i, r in enumerate(fetch.requests):
        events.append((r.line, 0, "add", (i, r)))
    for r in fetch.completed + fetch.rejected:
        events.append((r.line, 1, "done", r))
    for e in fetch.ended:
        events.append((e.line, 2, "end", e))
    events.sort(key=lambda e: (e[0], e[1]))
    held: dict[str, list[Request]] = {}
    draining: dict[str, int] = {}
    out: list[Violation] = []
    for _n, _k, kind, x in events:
        if kind == "add":
            i, r = x
            if judged is None or i in judged:
                for peer, ranges in held.items():
                    if peer == r.peer:
                        continue
                    for h in ranges:
                        if not h.overlaps(r):
                            continue
                        v = Violation(h, r, "overlaps a range in flight with another peer")
                        cut = Request(r.line, peer, max(h.lo, r.lo), min(h.hi, r.hi))
                        if not _released_soon(fetch, peer, cut, r):
                            out.append(v)
                        elif ambiguous is not None:
                            ambiguous.append(v)
            held.setdefault(r.peer, []).append(r)
        elif kind == "done":
            held[x.peer] = _subtract(held.get(x.peer, []), x)
            if x.peer in draining:
                draining[x.peer] -= 1
                if draining[x.peer] <= 0:
                    del draining[x.peer]
                    held.pop(x.peer, None)
        elif x.name == CLIENT_TERMINATING and x.outstanding:
            draining[x.peer] = x.outstanding
        else:
            draining.pop(x.peer, None)
            held.pop(x.peer, None)
    return out


def peers_taking_part(fetch: FetchLog, judged: set[int], first_decision: int | None) -> list[int]:
    """Per judged request, in log order, how many peers its decision could choose from.

    After the first ``PeersFetch``: the peers of the request's decision.
    Before it: the peers with a chain-sync ``FoundIntersection`` and no
    chain-sync end before the request.
    """
    marks = sorted(
        [(n, 0, p) for n, p in fetch.intersections]
        + [(e.line, 1, e.peer) for e in fetch.ended if e.name in CHAIN_SYNC_ENDS]
    )
    live: set[str] = set()
    k = 0
    out: list[int] = []
    for i in sorted(judged, key=lambda i: fetch.requests[i].line):
        r = fetch.requests[i]
        if first_decision is not None and r.line > first_decision:
            out.append(len(fetch.peers_deciding(r.line) or {}))
            continue
        while k < len(marks) and marks[k][0] < r.line:
            _n, kind, p = marks[k]
            if kind == 0:
                live.add(p)
            else:
                live.discard(p)
            k += 1
        out.append(len(live))
    return out


def _has_blocks(fetch: FetchLog, peer: str, rej: Request) -> bool:
    """Whether the log shows ``peer`` holding one of ``rej``'s endpoint headers.

    A ``DownloadedHeader`` of an endpoint hash, with no later ``RolledBack``
    of ``peer`` below its slot and no later chain-sync end of ``peer``.
    """
    want = rej.hashes()
    for n, p, slot, h in fetch.headers:
        if p != peer or h not in want:
            continue
        if any(m > n and q == peer and (s is None or s < slot) for m, q, s in fetch.rollbacks):
            continue
        if any(e.line > n and e.peer == peer and e.name in CHAIN_SYNC_ENDS for e in fetch.ended):
            continue
        return True
    return False


def _covers(fetch: FetchLog, req: Request, rej: Request) -> bool:
    """Whether ``req`` asks for ``rej``'s blocks, by hash (see the module docstring)."""
    if not req.overlaps(rej):
        return False
    if req.hashes() & rej.hashes():
        return True
    ends = [(s, h) for s, h in ((rej.lo, rej.lo_hash), (rej.hi, rej.hi_hash)) if h]
    return any(
        n < req.line and p == req.peer and h == eh and slot == es and req.lo <= es <= req.hi
        for n, p, slot, h in fetch.headers
        for es, eh in ends
    )


def live10_classify(
    fetch: FetchLog, clock: Clock | None = None, margin: int = DEFAULT_MARGIN_SLOTS
) -> dict[str, list[Request]]:
    """The ``RejectedFetchBatch`` ranges by outcome: ``refetched``, ``unrefetched``,
    ``unresolved``, and ``not_judged`` (not in bulk sync, or untimed with a clock).
    """
    out: dict[str, list[Request]] = {
        "refetched": [],
        "unrefetched": [],
        "unresolved": [],
        "not_judged": [],
    }
    peers = {r.peer for r in fetch.requests} | {p for _n, p in fetch.intersections}
    peers |= {p for _n, p, _s, _h in fetch.headers}
    for rej in fetch.rejected:
        if not in_bulk_sync(rej, clock, margin):
            out["not_judged"].append(rej)
        elif any(r.peer != rej.peer and _covers(fetch, r, rej) for r in fetch.requests):
            out["refetched"].append(rej)
        elif any(q != rej.peer and _has_blocks(fetch, q, rej) for q in peers):
            out["unrefetched"].append(rej)
        else:
            out["unresolved"].append(rej)
    return out


def live10_unrefetched(fetch: FetchLog) -> list[Request]:
    """The refused ranges another peer is shown to have but is never asked for."""
    return live10_classify(fetch)["unrefetched"]


def _unparsed_reason(fetch: FetchLog) -> str:
    return (
        f"{len(fetch.unparsed)} line(s) name a fetch or chain-sync event but do not parse "
        f"(first at line {fetch.unparsed[0] + 1}; docker splits lines over 16 KiB): "
        "a request, decision or refetch may be missing"
    )


def _live1(
    fetch: FetchLog, judged: set[int], untimed: int, clock: Clock | None, margin: int
) -> dict[str, Any]:
    first_dec = fetch.first_decision_line()
    by_dec = {i for i in judged if first_dec is not None and fetch.requests[i].line > first_dec}
    by_inf = judged - by_dec
    rule = "in-flight" if not by_dec else "decisions" if not by_inf else "mixed"
    taking_part = peers_taking_part(fetch, judged, first_dec)
    live1: dict[str, Any] = {
        "rule": rule,
        "judged": len(judged),
        "judged_by_decisions": len(by_dec),
        "judged_in_flight": len(by_inf),
        "not_bulk_sync": len(fetch.requests) - len(judged) - untimed,
        "untimed": untimed,
        "peers_max": max(taking_part, default=0),
        "judged_with_two_peers": sum(1 for c in taking_part if c >= 2),
        "clock": None
        if clock is None
        else {"system_start": clock.system_start, "slot_length": clock.slot_length},
        "margin_slots": margin,
        "violations": [],
        "ambiguous": [],
    }
    if fetch.unparsed:
        live1["verdict"], live1["reason"] = "void", _unparsed_reason(fetch)
        return live1
    if not judged:
        live1["verdict"] = "void"
        live1["reason"] = (
            "no AddedFetchRequest in the log"
            if not fetch.requests
            else "no AddedFetchRequest made in bulk sync "
            f"(each within {MAX_SLOTS_BEHIND} + {margin} slots of the wall-clock slot, or untimed)"
        )
        return live1
    ambiguous: list[Violation] = []
    found = live1_violations(fetch, by_dec, ambiguous) + in_flight_violations(
        fetch, by_inf, ambiguous
    )
    live1["violation_count"] = len(found)
    live1["violations"] = [v.as_json() for v in found[:REPORT_LIMIT]]
    live1["ambiguous_count"] = len(ambiguous)
    live1["ambiguous"] = [v.as_json() for v in ambiguous[:REPORT_LIMIT]]
    if found:
        live1["verdict"] = "fail"
        live1["reason"] = (
            f"{len(found)} request(s) overlap a range another peer held "
            f"(rule {rule}, {len(judged)} bulk-sync ranges judged)"
        )
    elif live1["peers_max"] < 2:
        live1["verdict"] = "void"
        live1["reason"] = (
            f"at most {live1['peers_max']} peer(s) took part in a judged request (chain-sync "
            "FoundIntersection with no end, or the PeersFetch peers): a duplicate needs two"
        )
    else:
        note = f"; {len(ambiguous)} ordering-ambiguous overlap(s) reported" if ambiguous else ""
        live1["verdict"] = "pass"
        live1["reason"] = (
            f"{len(judged)} bulk-sync ranges, {live1['judged_with_two_peers']} of them with "
            f"two or more peers taking part (at most {live1['peers_max']}), none in flight "
            f"with two peers (rule {rule}{note})"
        )
    return live1


def _live10(fetch: FetchLog, clock: Clock | None, margin: int) -> dict[str, Any]:
    c = live10_classify(fetch, clock, margin)
    judged = len(fetch.rejected) - len(c["not_judged"])
    live10: dict[str, Any] = {
        "rejected": len(fetch.rejected),
        "judged": judged,
        "refetched": len(c["refetched"]),
        "not_judged": len(c["not_judged"]),
        "unrefetched": [r.as_json() for r in c["unrefetched"][:REPORT_LIMIT]],
        "unresolved": [r.as_json() for r in c["unresolved"][:REPORT_LIMIT]],
    }
    if fetch.unparsed:
        live10["verdict"], live10["reason"] = "void", _unparsed_reason(fetch)
    elif not fetch.rejected:
        live10["verdict"] = "void"
        live10["reason"] = (
            "no RejectedFetchBatch (MsgNoBlocks) in the log: no peer refused a range"
        )
    elif not judged:
        live10["verdict"] = "void"
        live10["reason"] = (
            f"no RejectedFetchBatch (MsgNoBlocks) made in bulk sync ({len(fetch.rejected)} "
            "near the tip or untimed)"
        )
    elif c["unrefetched"]:
        live10["verdict"] = "fail"
        live10["reason"] = (
            f"{len(c['unrefetched'])} of {judged} MsgNoBlocks range(s) never requested from "
            "another peer that had downloaded their header"
        )
    elif c["unresolved"]:
        live10["verdict"] = "void"
        live10["reason"] = (
            f"{len(c['unresolved'])} of {judged} MsgNoBlocks range(s) not asked again of "
            "another peer, and the log shows no other peer with them (DownloadedHeader at "
            "DEBUG): Haskell refetches only from a peer whose candidate has the blocks"
        )
    else:
        live10["verdict"] = "pass"
        live10["reason"] = (
            f"each of {judged} MsgNoBlocks range(s) requested from another peer, by hash"
        )
    return live10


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
        "chain_sync_found_intersection": len(fetch.intersections),
        "downloaded_header": len(fetch.headers),
        "unparsed_event_lines": len(fetch.unparsed),
        "requests_per_peer": peers,
    }
    return {
        "counts": counts,
        "live1": _live1(fetch, judged, untimed, clock, margin),
        "live10": _live10(fetch, clock, margin),
    }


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
