"""The ChainDB's GC schedule (m7.6.7a) against Haskell's own ``GcSchedule`` test.

Haskell: ``Test.Ouroboros.Storage.ChainDB.GcSchedule``
(vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/GcSchedule.hs,
cited below as ``GcSchedule.hs``) tests the schedule of
``Ouroboros.Consensus.Storage.ChainDB.Impl.Background`` (``Background.hs``,
:564-662) with a model and with ``runGcSchedule``, which runs the real
``scheduleGC`` and ``gcScheduleRunner`` in io-sim.

* The vectors (``tests/conformance/vectors/storage/gc-schedule/``, frozen by
  :mod:`vibe.tools.oracle.gc_schedule_vectors` from the ``storage-traces``
  image at the ``11.2.4-m767a`` tag) hold, for 100 of Haskell's own
  ``TestSetup`` cases, the real schedule's queue after every block and every
  GC it ran. :func:`run_gc_schedule` is ``runGcSchedule`` transcribed, with
  vibe's :func:`schedule_gc` and :func:`gc_schedule_runner` on
  :class:`SimIO`, a deterministic stand-in for io-sim; the queues and the GCs
  (slot and time) must be Haskell's, exactly.
* ``prop_queueLength`` (GcSchedule.hs:63-89), ``prop_overlap`` (:91-100) and
  ``prop_unnecessaryOverlap`` (:102-113) are transcribed and checked on
  vibe's run, and the summaries vibe's run implies must equal the model's
  (``GcStateSummary``, :296-316), whose verdicts the vectors also carry.
* The examples of ``Background.hs`` (the ``roundUpToInterval`` doctest,
  :607-611, and the 8:43 batching example, :504-526) and the ChainDB's
  default ``gcDelay``/``gcInterval`` (``Args.hs``:126-139).
* The real runner as a ResourceRegistry linked thread with the wall clock.
"""

from __future__ import annotations

import hashlib
import heapq
import itertools
import threading
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from vibe.cardano.storage.chain_db import args as cdb_args
from vibe.cardano.storage.chain_db.background import (
    PICOSECONDS_PER_SECOND,
    REAL_IO,
    GcParams,
    IOLike,
    ScheduledGc,
    compute_time_for_gc,
    dump_gc_schedule,
    gc_schedule_runner,
    new_gc_schedule,
    round_up_to_interval,
    schedule_gc,
    seconds_to_diff_time,
)
from vibe.cardano.storage.chain_db.types import ScheduledGC
from vibe.core import stm
from vibe.core.resource_registry import with_registry
from vibe.tools.oracle import gc_schedule_vectors as vectors

REPO = Path(__file__).resolve().parents[5]
S = PICOSECONDS_PER_SECOND


# ---------------------------------------------------------------------------
# A deterministic simulation of io-sim's scheduler
# ---------------------------------------------------------------------------


class _SimRetry(Exception):
    """A transaction called ``retry`` (``vibe.core.stm.RetryTransaction``) inside the simulation."""


class _SimExit(BaseException):
    """The simulation is over: unwind a simulated thread."""


class SimIO:
    """io-sim's scheduling, for the threads ``runGcSchedule`` runs.

    One simulated thread runs at a time (a baton over real threads). As in
    io-sim's ``runSimOrThrow``: a forked thread joins the run queue and the
    parent continues; a thread keeps running after an ``atomically`` commits,
    and the threads blocked in ``retry`` join the run queue; ``threadDelay d``
    registers a timer at ``now + d`` (also for ``d = 0``) and blocks. When no
    thread can run, the clock jumps to the earliest timer and every timer at
    that time fires, in the order they were registered. Time is picoseconds.
    """

    def __init__(self) -> None:
        self.now = 0
        self._cv = threading.Condition()
        self._running = "main"
        self._runq: deque[str] = deque()
        self._timers: list[tuple[int, int, str]] = []
        self._seq = itertools.count()
        self._stm_blocked: list[str] = []
        self._shutdown = False
        self._names: dict[int, str] = {threading.get_ident(): "main"}
        self.errors: list[BaseException] = []
        self.io = IOLike(self.get_monotonic_time, self.thread_delay, self.atomically)

    def _me(self) -> str:
        return self._names[threading.get_ident()]

    def _pick_next(self) -> str | None:
        if not self._runq and self._timers:
            t = self._timers[0][0]
            self.now = t
            while self._timers and self._timers[0][0] == t:
                self._runq.append(heapq.heappop(self._timers)[2])
        return self._runq.popleft() if self._runq else None

    def _switch(self, me: str) -> None:
        nxt = self._pick_next()
        if nxt is None:
            raise AssertionError("deadlock: no thread can run and no timer is set")
        self._running = nxt
        self._cv.notify_all()
        while self._running != me and not self._shutdown:
            self._cv.wait()
        if self._shutdown:
            raise _SimExit

    def fork(self, name: str, body: Callable[[], Any]) -> threading.Thread:
        def run() -> None:
            self._names[threading.get_ident()] = name
            with self._cv:
                while self._running != name and not self._shutdown:
                    self._cv.wait()
                if self._shutdown:
                    return
            try:
                body()
            except _SimExit:
                return
            except BaseException as e:  # noqa: BLE001 - reported by the test
                self.errors.append(e)
            with self._cv:
                nxt = self._pick_next()
                if nxt is not None:
                    self._running = nxt
                    self._cv.notify_all()

        t = threading.Thread(target=run, name=f"sim-{name}", daemon=True)
        with self._cv:
            self._runq.append(name)
        t.start()
        return t

    def get_monotonic_time(self) -> int:
        return self.now

    def thread_delay(self, d: int) -> None:
        with self._cv:
            me = self._me()
            heapq.heappush(self._timers, (self.now + max(0, d), next(self._seq), me))
            self._switch(me)

    def atomically(self, f: Callable[[stm.Transaction], Any]) -> Any:
        def tx(t: stm.Transaction) -> Any:
            try:
                return f(t)
            except stm.RetryTransaction:
                raise _SimRetry from None

        while True:
            try:
                r = stm.atomically(tx, max_retries=1)
            except _SimRetry:
                with self._cv:
                    me = self._me()
                    self._stm_blocked.append(me)
                    self._switch(me)
                continue
            with self._cv:
                self._runq.extend(self._stm_blocked)
                self._stm_blocked.clear()
            return r

    def shutdown(self) -> None:
        with self._cv:
            self._shutdown = True
            self._cv.notify_all()


def run_gc_schedule(
    gc_params: GcParams, blocks: list[tuple[int, int]]
) -> tuple[list[list[ScheduledGc]], list[tuple[int, int]]]:
    """``runGcSchedule`` (GcSchedule.hs:353-397) over vibe's GC schedule.

    The GC thread records ``(slot, now)`` at the front of a list, as
    ``gcThread`` does; after each block's ``scheduleGC`` the main thread
    waits 1 ps and dumps the queue; at the end it waits for an empty queue.
    """
    sim = SimIO()
    io = sim.io
    gcs: list[tuple[int, int]] = []
    gc_schedule = new_gc_schedule()
    sim.fork(
        "gc",
        lambda: gc_schedule_runner(
            gc_schedule, lambda slot: gcs.insert(0, (slot, io.get_monotonic_time())), io
        ),
    )
    queues: list[list[ScheduledGc]] = []
    try:
        for slot, arrival in blocks:
            io.thread_delay(max(0, arrival - io.get_monotonic_time()))  # waitUntil
            schedule_gc(lambda _ev: None, slot, gc_params, gc_schedule, io)
            io.thread_delay(1)  # picosecondsToDiffTime 1
            queues.append(io.atomically(lambda tx: dump_gc_schedule(tx, gc_schedule)))
        io.atomically(lambda tx: stm.check(not dump_gc_schedule(tx, gc_schedule)))
    finally:
        sim.shutdown()
    assert not sim.errors, sim.errors
    return queues, gcs


# ---------------------------------------------------------------------------
# The vectors
# ---------------------------------------------------------------------------


def _vector_cases() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for f in vectors.files():
        out.extend(vectors.load(f.read_bytes()))
    return out


class _CaseRef(NamedTuple):
    """One case of a part file: where its line is, and the fields its test id is built from."""

    path: Path
    offset: int
    length: int
    case: int
    seed: int

    def load(self) -> dict[str, Any]:
        """A fresh parse of the case's line, with ``vectors.load``."""
        with self.path.open("rb") as f:
            f.seek(self.offset)
            (case,) = vectors.load(f.read(self.length))
        return case


def _vector_refs() -> list[_CaseRef]:
    """The cases of every part file as :class:`_CaseRef`: each test parses only its own line.

    The decoded cases are not kept at collection, where every worker would hold
    all of them for the whole session.
    """
    out: list[_CaseRef] = []
    for f in vectors.files():
        offset = 0
        for line in f.read_bytes().splitlines(keepends=True):
            (c,) = vectors.load(line)
            out.append(_CaseRef(f, offset, len(line), c["case"], c["seed"]))
            offset += len(line)
    return out


CASE_REFS = _vector_refs()
needs_vectors = pytest.mark.conformance  # frozen Haskell evidence: never skips (m7.0.15b audit)


@needs_vectors
def test_vectors_are_the_pinned_haskell_sources() -> None:
    """The meta's files and modules are those on disk and in vendor/ouroboros-consensus."""
    import json

    meta = json.loads(vectors.META_PATH.read_text())
    assert meta["exporter"]["image_id"] in {
        d for p in vectors.PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)
    }
    assert meta["files"] == {
        f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in vectors.files()
    }
    assert meta["haskell"]["modules"] == vectors.HASKELL_MODULES
    for path, sha in vectors.HASKELL_MODULES.items():
        vendored = REPO / "vendor/ouroboros-consensus" / path
        assert hashlib.sha256(vendored.read_bytes()).hexdigest() == sha, path
    cov = meta["coverage"]
    assert cov["cases"] == len(_vector_cases()) == vectors.COUNT
    # The branches the replay must reach: a zero delay (the GC fires at the
    # arrival time, before the main thread's 1 ps wait), batching, a delay
    # the interval divides and one it does not.
    assert cov["zero_delay"] >= 1
    assert cov["batched"] >= 1
    assert 1 <= cov["interval_divides_delay"] < cov["delay_ge_interval"]


def _params(case: dict[str, Any]) -> GcParams:
    p = case["gc_params"]
    assert p["gc_delay"] == seconds_to_diff_time(case["delay"])
    assert p["gc_interval"] == seconds_to_diff_time(case["interval"])
    return GcParams(gc_delay=p["gc_delay"], gc_interval=p["gc_interval"])


def _summaries(
    case: dict[str, Any], queues: list[list[ScheduledGc]], gcs: list[tuple[int, int]]
) -> list[list[int]]:
    """``[now, queue length, overlap, unnecessary overlap]`` per block, from vibe's run.

    ``overlap`` (GcSchedule.hs:211-213) counts the blocks scheduled so far
    that no GC has removed yet (the test removes slots ``<=`` the GC's,
    :174-180); ``unnecessaryOverlap`` (:215-222) those of them whose
    ``arrival + gcDelay`` is not after now. A GC counts when it ran at or
    before the block's arrival (the model's ``runGc now``); none can run in
    the 1 ps that follows, as GC times are whole multiples of ``gcInterval``.
    """
    delay = case["gc_params"]["gc_delay"]
    oldest_first = sorted(gcs, key=lambda g: g[1])
    out: list[list[int]] = []
    for i, ((_slot, now), queue) in enumerate(zip(case["blocks"], queues, strict=True)):
        gced = max((s for s, t in oldest_first if t <= now), default=0)
        live = [(s, a) for s, a in case["blocks"][: i + 1] if s > gced]
        unnecessary = sum(a + delay <= now for _s, a in live)
        out.append([now, len(queue), len(live), unnecessary])
    return out


def _blocks_in_interval(d: int) -> int:
    """``blocksInInterval = round . realToFrac`` (GcSchedule.hs:120-121); a block per second."""
    return round(d / S)


def _check_properties(case: dict[str, Any], summaries: list[list[int]]) -> dict[str, str]:
    """The three properties on vibe's summaries, as QuickCheck would judge them."""
    p = _params(case)
    verdicts: dict[str, str] = {}
    # prop_queueLength (GcSchedule.hs:76-89): testDelay >= testInterval ==> ...
    if case["delay"] >= case["interval"]:
        slack = 1 if case["delay"] % case["interval"] == 0 else 2
        bound = p.gc_delay // p.gc_interval + slack  # div'
        verdicts["queue_length"] = (
            "holds" if all(q <= bound for _n, q, _o, _u in summaries) else "fails"
        )
    else:
        verdicts["queue_length"] = "discarded"
    # prop_overlap (GcSchedule.hs:95-100)
    ov = _blocks_in_interval(p.gc_delay + p.gc_interval)
    verdicts["overlap"] = "holds" if all(o < ov for _n, _q, o, _u in summaries) else "fails"
    # prop_unnecessaryOverlap (GcSchedule.hs:108-113)
    un = _blocks_in_interval(p.gc_interval)
    verdicts["unnecessary_overlap"] = (
        "holds" if all(u < un for _n, _q, _o, u in summaries) else "fails"
    )
    return verdicts


@needs_vectors
@pytest.mark.parametrize("ref", CASE_REFS, ids=[f"case{r.case}-seed{r.seed}" for r in CASE_REFS])
def test_run_gc_schedule_matches_haskell(ref: _CaseRef) -> None:
    """Vibe's schedule gives Haskell's queues, GCs, model summaries and property verdicts."""
    case = ref.load()
    params = _params(case)
    blocks = [(s, a) for s, a in case["blocks"]]
    assert blocks == [(n, n * S) for n in range(1, case["num_blocks"] + 1)]  # genBlocks
    queues, gcs = run_gc_schedule(params, blocks)

    assert [[[q.scheduled_gc_time, q.scheduled_gc_slot] for q in qs] for qs in queues] == case[
        "impl_queues"
    ]
    assert [[s, t] for s, t in gcs] == case["impl_gcs"]
    # prop_model_vs_impl (GcSchedule.hs:128-142), on vibe's side.
    assert case["properties"]["model_vs_impl"] == "holds"
    assert case["model_queues_equal_impl"] is True
    assert [[s, t] for s, t in gcs] == case["model_gcs"]

    summaries = _summaries(case, queues, gcs)
    assert summaries == case["model"]
    verdicts = _check_properties(case, summaries)
    assert verdicts == {k: case["properties"][k] for k in verdicts}
    assert "fails" not in verdicts.values()


# ---------------------------------------------------------------------------
# Haskell's documented examples
# ---------------------------------------------------------------------------


def test_round_up_to_interval_doctest() -> None:
    """``roundUpToInterval``'s Haddock examples (Background.hs:607-611)."""
    assert [round_up_to_interval(5, n) for n in range(1, 16)] == [5] * 5 + [10] * 5 + [15] * 5
    assert round_up_to_interval(5, 0) == 0


def test_compute_time_for_gc_rounds_up() -> None:
    """``computeTimeForGC`` rounds ``now + gcDelay`` up, never down (Background.hs:588-601)."""
    p = GcParams(gc_delay=seconds_to_diff_time(5), gc_interval=seconds_to_diff_time(10))
    assert compute_time_for_gc(p, 0) == 10 * S
    assert compute_time_for_gc(p, 5 * S) == 10 * S
    assert compute_time_for_gc(p, 5 * S + 1) == 20 * S


class _FixedClock:
    def __init__(self) -> None:
        self.now = 0
        self.io = IOLike(lambda: self.now, lambda _d: None, REAL_IO.atomically)


def test_schedule_gc_batching_example() -> None:
    """The 8:43 example of the GC schedule's Haddock (Background.hs:504-526).

    ``gcDelay = 5min``, ``gcInterval = 10s``: slot 10 at 8:43:22 is scheduled
    for 8:48:30; slot 11 at 8:43:24 replaces it; slot 12 at 8:44:02 is
    appended for 8:49:10. Each schedule is traced as ``ScheduledGC``.
    """

    def hms(h: int, m: int, s: int) -> int:
        return seconds_to_diff_time(h * 3600 + m * 60 + s)

    clock = _FixedClock()
    p = GcParams(gc_delay=seconds_to_diff_time(5 * 60), gc_interval=seconds_to_diff_time(10))
    sched = new_gc_schedule()
    traced: list[ScheduledGC] = []

    def dump() -> list[tuple[int, int]]:
        return [
            (g.scheduled_gc_time, g.scheduled_gc_slot)
            for g in REAL_IO.atomically(lambda tx: dump_gc_schedule(tx, sched))
        ]

    clock.now = hms(8, 43, 22)
    schedule_gc(traced.append, 10, p, sched, clock.io)
    assert dump() == [(hms(8, 48, 30), 10)]
    clock.now = hms(8, 43, 24)
    schedule_gc(traced.append, 11, p, sched, clock.io)
    assert dump() == [(hms(8, 48, 30), 11)]
    clock.now = hms(8, 44, 2)
    schedule_gc(traced.append, 12, p, sched, clock.io)
    assert dump() == [(hms(8, 48, 30), 11), (hms(8, 49, 10), 12)]
    assert traced == [
        ScheduledGC(10, hms(8, 48, 30)),
        ScheduledGC(11, hms(8, 48, 30)),
        ScheduledGC(12, hms(8, 49, 10)),
    ]


def test_default_gc_args() -> None:
    """``defaultSpecificArgs``: blocksToAddSize 10, gcDelay 60 s, gcInterval 10 s (Args.hs:126-139)."""
    a = cdb_args.default_specific_args()
    assert a.blocks_to_add_size == 10
    assert a.gc_delay == 60 * S
    assert a.gc_interval == 10 * S
    assert a.loe() == cdb_args.LOE_DISABLED
    assert a.delay_snapshots() is True
    assert cdb_args.default_args().specific == a


def test_gc_schedule_runner_pop_on_empty_queue_is_an_error() -> None:
    """``gcScheduleRunner`` errors when the queue it peeked is empty at the pop (Background.hs:646-652).

    Only the runner removes entries, so this cannot happen in the node; a
    clock whose delay empties the queue forces it.
    """
    sched = new_gc_schedule()

    def delay_and_steal(_d: int) -> None:
        REAL_IO.atomically(lambda tx: tx.write(sched.var_queue, ()))

    io = IOLike(lambda: 0, delay_and_steal, REAL_IO.atomically)
    schedule_gc(lambda _ev: None, 3, GcParams(0, 1 * S), sched, io)
    with pytest.raises(AssertionError, match="queue empty after waiting"):
        gc_schedule_runner(sched, lambda _slot: None, io)


# ---------------------------------------------------------------------------
# The real runner, as a linked thread on the wall clock
# ---------------------------------------------------------------------------


def test_gc_schedule_runner_as_linked_thread() -> None:
    """The runner waits for the scheduled time, then runs the GC for the batched slot; cancel stops it."""
    ran: list[tuple[int, int]] = []
    p = GcParams(gc_delay=0, gc_interval=seconds_to_diff_time(1) // 5)  # 200 ms buckets
    sched = new_gc_schedule()
    with with_registry() as reg:
        t = reg.fork_linked_thread(
            "ChainDB.gcBlocksAndPerasScheduleRunner",
            lambda: gc_schedule_runner(
                sched, lambda slot: ran.append((slot, REAL_IO.get_monotonic_time())), REAL_IO
            ),
        )
        before = REAL_IO.get_monotonic_time()
        schedule_gc(lambda _ev: None, 7, p, sched, REAL_IO)
        want = compute_time_for_gc(p, before)
        deadline = time.monotonic() + 5
        while not ran and time.monotonic() < deadline:
            time.sleep(0.01)
        t.cancel_thread()
    assert [s for s, _t in ran] == [7]
    assert ran[0][1] >= want  # not before its rounded-up time
    assert REAL_IO.atomically(lambda tx: dump_gc_schedule(tx, sched)) == []
