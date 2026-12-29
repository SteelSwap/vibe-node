"""The ChainDB's snapshot runner and ``intTryTakeSnapshot`` (m7.6.7c), against Haskell.

Haskell, under
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/:

* ``ChainDB/Impl/Background.hs``: ``launchBgTasks`` (:96-143), which forks
  ``ChainDB.snapshotRunner`` last and kills it last; ``snapshotRunner``
  (:347-400); ``tryServeSnapshotRequestNow`` (:402-420);
  ``mkRandomSnapshotDelay`` (:422-435);
* ``ChainDB/Impl.hs``: ``intTryTakeSnapshot`` (:354-359) and ``closeDB``
  (:430-466);
* ``LedgerDB/Snapshots.hs``: ``withSnapshotRequest`` (:1024-1042), whose
  ``finally`` frees the queue when the serving raises or is cancelled.

The runner is driven on a simulated clock (``vibe.cardano.testing.sim_time.SimTime``): the LedgerDB's
``getMonotonicTime`` and the ChainDB's ``IOLike`` read the same time, and
only the runner's ``threadDelay`` moves it, as in io-sim, where Haskell's own
``LedgerSnapshots`` test runs (test/storage-test/Test/Ouroboros/Storage/ChainDB/LedgerSnapshots.hs).
The checks are that test's ``checkTestOutcome`` clauses on the delays
(:513-526): each served request waited exactly the delay it was given, a
delay inside ``onDiskSnapshotDelayRange`` when ``cdbsDelaySnapshots`` says
so and 0 otherwise. The requests here are built by hand on the TestBlock
ChainDB of ``test_impl.py`` (whose ledger has no snapshot codec); the whole
``ledgerDbTaskWatcher`` -> queue -> runner path, with the LedgerDB's own
requests and that test's ``expectedSnapshots`` model, runs over the frozen
Haskell devnet chain in ``tests/node/test_chain_db_open.py``.

Findings: STOR-IV-1, CDB-04, CDB-18, RUN-8, STOR-IV-M4 (module m7.6.7).
"""

from __future__ import annotations

import dataclasses
import random
import threading
from collections.abc import Callable
from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.storage.chain_db import background as bg
from vibe.cardano.storage.chain_db import impl
from vibe.cardano.storage.chain_db.api import ClosedDBError
from vibe.cardano.storage.chain_db.types import (
    ClosedDB,
    CopiedBlockToImmutableDB,
    TraceCopyToImmutableDBEvent,
    TraceLedgerDBEvent,
    TraceOpenEvent,
)
from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent
from vibe.cardano.storage.ledger_db.snapshot_policy import (
    RequestedSnapshotInterval,
    SnapshotDelayRange,
    SnapshotFrequencyArgs,
    SnapshotPolicyArgs,
    SnapshotRequest,
    SnapshotRequestCompleted,
    SnapshotRequestDelayed,
    snapshot_request_in_flight,
    try_enqueue_snapshot_request,
    try_with_snapshot_request,
)
from vibe.cardano.testing.sim_time import SimTime
from vibe.core import stm
from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

from .test_impl import (
    LABELS,
    Fs,
    K,
    _SpyRegistry,
    add_all,
    chain,
    env_of,
    mk_args,
    open_internal,
    run_runner,
    wait_until,
)

S = bg.PICOSECONDS_PER_SECOND


def _policy(lo: int | Fraction, hi: int | Fraction) -> SnapshotPolicyArgs:
    return SnapshotPolicyArgs(
        SnapshotFrequencyArgs(RequestedSnapshotInterval(10), 0, 0, SnapshotDelayRange(lo, hi)),
        2,
    )


def _open(
    reg: Any,
    sim: SimTime,
    *,
    delay_range: tuple[int, int] = (300, 450),
    delay_snapshots: Callable[[], bool] = lambda: True,
    rng: Any = None,
) -> tuple[impl.ChainDbRecord, Any]:
    """The TestBlock ChainDB of ``test_impl.py`` with the given policy delay range, RNG and tracer."""
    args = mk_args(reg, Fs(), [])
    args = dataclasses.replace(
        args,
        lgr_db_args=dataclasses.replace(
            args.lgr_db_args, lgr_snapshot_policy_args=_policy(*delay_range)
        ),
        specific=dataclasses.replace(
            args.specific,
            tracer=sim.tracer(),
            snapshot_delay_rng=rng,
            delay_snapshots=delay_snapshots,
        ),
    )
    db, internal = open_internal(args)
    env_of(db).cdb_ledger_db.env.clock = sim.ledger_clock
    return db, internal


def _request(env: Any, sim: SimTime, slots: tuple[int, ...]) -> SnapshotRequest:
    """A request like ``implTryTakeSnapshot``'s: its ``writeSnapshots`` logs, then traces ``SnapshotRequestCompleted``."""

    def write() -> None:
        sim.log.append(("write", slots))
        env.cdb_tracer(TraceLedgerDBEvent(LedgerDBSnapshotEvent(SnapshotRequestCompleted())))

    return SnapshotRequest(requested_at=sim.now, slots=slots, write_snapshots=write)


def _snapshot_events(sim: SimTime) -> list[tuple[Fraction, Any]]:
    return [
        (e[0], e[1].event.event)
        for e in sim.log
        if isinstance(e[1], TraceLedgerDBEvent) and isinstance(e[1].event, LedgerDBSnapshotEvent)
    ]


def _completed(sim: SimTime) -> int:
    return sum(isinstance(ev, SnapshotRequestCompleted) for _t, ev in _snapshot_events(sim))


def _served(sim: SimTime) -> list[tuple[int | Fraction, Fraction]]:
    """``servedRequests`` (LedgerSnapshots.hs:536-551): each delay and how long it took to complete."""
    out: list[tuple[int | Fraction, Fraction]] = []
    evs = _snapshot_events(sim)
    for i, (t1, ev) in enumerate(evs):
        if isinstance(ev, SnapshotRequestDelayed):
            t2 = next(t for t, e in evs[i + 1 :] if isinstance(e, SnapshotRequestCompleted))
            out.append((ev.delay, t2 - t1))
    return out


def _run_requests(env: Any, sim: SimTime, n: int) -> list[SnapshotRequest]:
    """Enqueue ``n`` requests one after the other, each once the previous one completed."""
    q = env.cdb_ledger_db.snapshot_request_queue
    reqs: list[SnapshotRequest] = []
    for i in range(n):
        req = _request(env, sim, (10 * i + 1,))
        assert try_enqueue_snapshot_request(q, req)
        reqs.append(req)
        wait_until(lambda i=i: _completed(sim) == i + 1 and not snapshot_request_in_flight(q))
        sim.now += 1  # the producer's own ``threadDelay 1`` (LedgerSnapshots.hs:361-364)
    return reqs


# ---------------------------------------------------------------------------
# The randomised delay (Background.hs:375-394, :422-435)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("lo", "hi"), [(300, 450), (600, 900), (420, 420), (0, 0)])
def test_each_request_waits_a_drawn_delay_in_the_range_and_traces_it(lo: int, hi: int) -> None:
    """``SnapshotRequestDelayed (snapshotRequestedAt req) delay (snapshotRequestSlots req)``, then ``threadDelay delay``.

    The delay is drawn from ``cdbSnapshotDelayRNG`` uniformly in the
    queue's delay range, whole seconds, a new draw per request; the request
    is then written exactly that long after it was traced
    (``checkTestOutcome``'s ``waited === delay`` and range clauses,
    LedgerSnapshots.hs:513-526).
    """
    sim = SimTime()
    seed = 20261227
    with with_registry() as reg:
        db, _ = _open(reg, sim, delay_range=(lo, hi), rng=random.Random(seed))
        env = env_of(db)
        reg.fork_linked_thread("ChainDB.snapshotRunner", lambda: bg.snapshot_runner(env, sim.io()))
        reqs = _run_requests(env, sim, 6)
        draws = random.Random(seed)
        want = [draws.randint(lo, hi) for _ in reqs]
        delayed = [
            ev for _t, ev in _snapshot_events(sim) if isinstance(ev, SnapshotRequestDelayed)
        ]
        assert delayed == [
            SnapshotRequestDelayed(r.requested_at, d, r.slots)
            for r, d in zip(reqs, want, strict=True)
        ]
        assert all(lo <= d <= hi for d in want)
        assert _served(sim) == [(d, Fraction(d)) for d in want]
        assert [e[1] for e in sim.log if e[0] == "thread_delay"] == [d * S for d in want]


def test_without_delay_snapshots_each_request_is_written_at_once_and_draws_nothing() -> None:
    """``delaySnapshots <- cdbDelaySnapshots``, asked for every request; ``False``: a delay of 0 and no draw."""
    sim = SimTime()
    rng = random.Random(7)
    state = rng.getstate()
    asked: list[int] = []

    def delay_snapshots() -> bool:
        asked.append(1)
        return False

    with with_registry() as reg:
        db, _ = _open(reg, sim, delay_snapshots=delay_snapshots, rng=rng)
        env = env_of(db)
        reg.fork_linked_thread("ChainDB.snapshotRunner", lambda: bg.snapshot_runner(env, sim.io()))
        reqs = _run_requests(env, sim, 3)
    assert len(asked) == len(reqs)
    assert rng.getstate() == state
    assert _served(sim) == [(0, Fraction(0))] * 3
    assert [e[1] for e in sim.log if e[0] == "thread_delay"] == [0, 0, 0]


def test_the_delay_is_whole_seconds_from_the_floored_range() -> None:
    """``uniformR (floor minimumDelay, floor maximumDelay)``, ``fromInteger`` (Background.hs:432-435).

    A range ``SnapshotDelayRangeInverted`` reports ("sampled from an inverted
    range", SupportsSanityCheck.hs:81-89) is sampled between its ends; with
    no RNG (``cdbsSnapshotDelayRNG = noDefault``, Args.hs:137) the draw raises.
    """
    sim = SimTime()
    with with_registry() as reg:
        db, _ = _open(reg, sim, rng=random.Random(3))
        env = env_of(db)
        draws = [
            bg.mk_random_snapshot_delay(env, SnapshotDelayRange(Fraction(601, 2), 300.9))
            for _ in range(50)
        ]
        assert set(draws) == {300}
        inverted = {
            bg.mk_random_snapshot_delay(env, SnapshotDelayRange(12, 10)) for _ in range(200)
        }
        assert inverted == {10, 11, 12}
        # ``floor``, not truncation: -1.5 floors to -2 (``int`` would give -1).
        # A negative minimum is ``SnapshotDelayRangeNegativeMinimum``
        # (SupportsSanityCheck.hs), still drawn from.
        negative = {
            bg.mk_random_snapshot_delay(env, SnapshotDelayRange(Fraction(-3, 2), 2))
            for _ in range(300)
        }
        assert negative == {-2, -1, 0, 1, 2}
        env.cdb_snapshot_delay_rng.write(None)
        with pytest.raises(ValueError, match="cdbsSnapshotDelayRNG"):
            bg.mk_random_snapshot_delay(env, SnapshotDelayRange(1, 2))


# ---------------------------------------------------------------------------
# One request at a time, copy first (Background.hs:375-394)
# ---------------------------------------------------------------------------


def test_a_request_is_served_copy_trace_delay_write_one_at_a_time_in_order() -> None:
    """Serving one request: ``copyToImmutableDB``, the trace, ``threadDelay``, ``writeSnapshots``; then the next.

    ``k + 2`` blocks are selected and none copied, so the runner's own copy
    moves 2 to the ImmutableDB before the request is traced (the LedgerDB
    assumes every snapshot is of an immutable block). While a request is
    served the queue refuses another (``withSnapshotRequest`` keeps it busy,
    Snapshots.hs:1024-1042); the next one, enqueued after, is served next.
    """
    sim = SimTime()
    blocks = chain(K + 2)
    gate_open = stm.TVar(False)
    in_delay = threading.Event()

    def gate() -> None:
        in_delay.set()
        stm.atomically(lambda tx: stm.check(bool(tx.read(gate_open))), stm.BLOCKING)

    with with_registry() as reg:
        db, internal = _open(reg, sim, rng=random.Random(11))
        env = env_of(db)
        runner = run_runner(reg, internal)
        add_all(db, blocks)
        assert env.cdb_chain.read().ic_without_time.length() == K + 2
        q = env.cdb_ledger_db.snapshot_request_queue
        first = _request(env, sim, (1,))
        assert try_enqueue_snapshot_request(q, first)
        # Served later than requested: the trace carries ``snapshotRequestedAt req``,
        # not the time the runner reaches it.
        sim.now += 7
        reg.fork_linked_thread(
            "ChainDB.snapshotRunner", lambda: bg.snapshot_runner(env, sim.io(gate))
        )
        assert in_delay.wait(10)
        traced_at, first_delayed = next(
            (t, ev) for t, ev in _snapshot_events(sim) if isinstance(ev, SnapshotRequestDelayed)
        )
        assert first_delayed.time == first.requested_at == traced_at - 7
        # Busy while served: a second request is dropped.
        assert not try_enqueue_snapshot_request(q, _request(env, sim, (99,)))
        assert ("write", (1,)) not in sim.log
        stm.atomically(lambda tx: tx.write(gate_open, True))
        wait_until(lambda: _completed(sim) == 1 and not snapshot_request_in_flight(q))
        second = _request(env, sim, (2,))
        assert try_enqueue_snapshot_request(q, second)
        wait_until(lambda: _completed(sim) == 2 and not snapshot_request_in_flight(q))
        runner.cancel_thread()

    def kind(e: Any) -> Any:
        if isinstance(e[0], str):
            return e
        ev = e[1]
        if isinstance(ev, TraceCopyToImmutableDBEvent):
            return (
                "copied" if isinstance(ev.event, CopiedBlockToImmutableDB) else "nothing to copy"
            )
        if isinstance(ev, TraceLedgerDBEvent) and isinstance(ev.event, LedgerDBSnapshotEvent):
            inner = ev.event.event
            return (
                ("delayed", inner.slots) if isinstance(inner, SnapshotRequestDelayed) else "done"
            )
        return None

    order = [k for k in map(kind, sim.log) if k is not None]
    d1, d2 = (e[1] for e in sim.log if e[0] == "thread_delay")
    assert order == [
        "copied",
        "copied",
        ("delayed", (1,)),
        ("thread_delay", d1),
        ("write", (1,)),
        "done",
        "nothing to copy",
        ("delayed", (2,)),
        ("thread_delay", d2),
        ("write", (2,)),
        "done",
    ]
    assert d1 > 0 and d2 > 0
    assert env.cdb_chain.read().ic_without_time.length() == K


# ---------------------------------------------------------------------------
# launchBgTasks and closeDB (Background.hs:96-143, Impl.hs:430-466)
# ---------------------------------------------------------------------------


def _runner_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "ChainDB.snapshotRunner"]


def _assert_runner_cancelled(spy: Any, mine: set[threading.Thread]) -> None:
    """``closeDB`` returned with the runner's cancel complete (``uninterruptibleCancel``).

    The guarantee is the registry thread's outcome: ``cancel_thread`` waits for
    it, as ``uninterruptibleCancel`` waits for the thread's result. The OS
    thread itself exits a moment after that outcome is recorded, so its
    ``is_alive()`` is checked only after a bounded ``join``: on a loaded
    2-core runner the main thread can run before the runner's OS thread has
    finished unwinding.
    """
    (runner,) = [t for t in spy.threads if t.thread_label == "ChainDB.snapshotRunner"]
    assert runner._done.is_set(), "close_db returned before the runner's cancel completed"
    for t in mine:
        t.join(5)
    assert not any(t.is_alive() for t in mine)


def test_close_db_cancels_the_runner_inside_a_delay_and_abandons_its_request() -> None:
    """``closeDB`` runs ``cdbKillBgThreads`` before closing the databases (Impl.hs:430-466).

    What Haskell does with a request in flight: ``launchBgTasks``' kill
    action ends with ``snapshotThread``, a ``cancelThread`` that throws
    ``AsyncCancelled`` into the runner and waits for it (Background.hs:132-141).
    The runner is inside ``threadDelay``, within ``withSnapshotRequest``'s
    ``restore (serve req) `finally` releaseSnapshotRequest q``
    (Snapshots.hs:1034-1042): ``writeSnapshots`` never runs, the
    ``finally`` frees the queue, and the request is dropped. Nothing drains
    the queue, and ``closeDB`` then closes the three databases and traces
    ``ClosedDB``. Releasing the delay afterwards writes nothing: no runner is
    left.
    """
    sim = SimTime()
    gate_open = stm.TVar(False)
    in_delay = threading.Event()

    def gate() -> None:
        in_delay.set()
        stm.atomically(lambda tx: stm.check(bool(tx.read(gate_open))), stm.BLOCKING)

    before = set(_runner_threads())
    with with_registry() as reg:
        db, _ = _open(reg, sim, rng=random.Random(5))
        env = env_of(db)
        spy = _SpyRegistry(reg)
        env.cdb_registry = spy
        bg.launch_bg_tasks(env, sim.io(gate))
        assert spy.forked == LABELS
        mine = set(_runner_threads()) - before
        assert len(mine) == 1
        q = env.cdb_ledger_db.snapshot_request_queue
        assert try_enqueue_snapshot_request(q, _request(env, sim, (3,)))
        assert in_delay.wait(10)
        assert snapshot_request_in_flight(q)
        impl.close_db(db.handle)
        assert spy.cancelled == LABELS  # the snapshot runner last
        _assert_runner_cancelled(spy, mine)
        assert not snapshot_request_in_flight(q)  # freed by the ``finally``
        stm.atomically(lambda tx: tx.write(gate_open, True))
        left: list[SnapshotRequest] = []
        try_with_snapshot_request(q, left.append)
        assert left == []  # the abandoned request is gone, not put back
        with pytest.raises(ClosedDBError):
            db.get_tip_point()
    assert ("write", (3,)) not in sim.log
    assert _completed(sim) == 0
    closed = [i for i, e in enumerate(sim.log) if isinstance(e[1], TraceOpenEvent)]
    delayed = [
        i
        for i, e in enumerate(sim.log)
        if isinstance(e[1], TraceLedgerDBEvent)
        and isinstance(e[1].event.event, SnapshotRequestDelayed)
    ]
    assert isinstance(sim.log[closed[-1]][1].event, ClosedDB) and delayed[0] < closed[-1]


def test_close_db_cancels_a_waiting_runner_and_leaves_the_queue_undrained() -> None:
    """A runner parked on the empty queue is cancelled with nothing taken (``atomically`` is interruptible).

    A request enqueued after ``closeDB`` (the LedgerDB's queue object
    outlives it) stays pending: nothing serves or drains it.
    """
    sim = SimTime()
    before = set(_runner_threads())
    with with_registry() as reg:
        db, _ = _open(reg, sim, rng=random.Random(5))
        env = env_of(db)
        spy = _SpyRegistry(reg)
        env.cdb_registry = spy
        bg.launch_bg_tasks(env, sim.io())
        mine = set(_runner_threads()) - before
        assert len(mine) == 1
        q = env.cdb_ledger_db.snapshot_request_queue
        impl.close_db(db.handle)
        _assert_runner_cancelled(spy, mine)
        assert try_enqueue_snapshot_request(q, _request(env, sim, (4,)))
        assert snapshot_request_in_flight(q)
    assert _completed(sim) == 0 and sim.log.count(("write", (4,))) == 0


def test_a_failing_snapshot_write_reaches_the_registry_owner() -> None:
    """``snapshotRunner`` is a ``forkLinkedThread`` of ``cdbRegistry`` (Background.hs:128-130, :143).

    An ``FsError`` from ``writeSnapshots`` is not caught by the runner: it
    leaves ``withSnapshotRequest``, whose ``finally`` frees the queue
    (Snapshots.hs:1034-1042), ends the thread, and is re-raised in the
    registry's owner as ``ExceptionInLinkedThread``, which closes the
    ChainDB (the node stops, as Haskell's does).
    """
    from vibe.cardano.storage.fs.api import FsError, FsErrorPath, FsErrorType, mk_fs_path

    sim = SimTime()
    boom = FsError(
        FsErrorType.FS_DEVICE_FULL,
        FsErrorPath(None, mk_fs_path(["100", "state"])),
        "write snapshot",
        None,
        False,
    )

    def write() -> None:
        raise boom

    q: Any = None
    with pytest.raises(ExceptionInLinkedThread) as e:
        with with_registry() as reg:
            db, _ = _open(reg, sim, delay_snapshots=lambda: False, rng=random.Random(2))
            env = env_of(db)
            bg.launch_bg_tasks(env, sim.io())
            q = env.cdb_ledger_db.snapshot_request_queue
            assert try_enqueue_snapshot_request(q, SnapshotRequest(sim.now, (5,), write))
            wait_until(lambda: False)  # the linked failure interrupts this wait
    assert e.value.label == "ChainDB.snapshotRunner"
    assert e.value.exception is boom
    assert not snapshot_request_in_flight(q)
    assert not db.is_open()  # closing the registry closed the ChainDB
    assert _completed(sim) == 0


# ---------------------------------------------------------------------------
# intTryTakeSnapshot (Impl.hs:354-359)
# ---------------------------------------------------------------------------


class _RecordingLedgerDb:
    """The LedgerDB, logging ``tryTakeSnapshot`` and, like the real one, enqueueing from it.

    ``requests`` are popped one per call and enqueued as the call's own
    request (``implTryTakeSnapshot`` enqueues, V2.hs:357-441), so a serve
    that runs before the take finds the queue empty.
    """

    def __init__(self, ldb: Any, log: list[str], requests: list[SnapshotRequest]) -> None:
        self._ldb = ldb
        self._log = log
        self._requests = requests

    def try_take_snapshot(self) -> None:
        self._log.append("try_take_snapshot")
        self._ldb.try_take_snapshot()
        if self._requests:
            assert try_enqueue_snapshot_request(
                self._ldb.snapshot_request_queue, self._requests.pop(0)
            )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ldb, name)


def test_int_try_take_snapshot_takes_then_serves_now_without_copying() -> None:
    """``LedgerDB.tryTakeSnapshot (cdbLedgerDB e) >> Background.tryServeSnapshotRequestNow e``.

    It asks the LedgerDB first, then serves at once the request that call
    queued: no copy to the ImmutableDB (``cdbChain`` keeps its ``k + 2``
    headers) and no delay, and nothing is left in flight when it returns
    (a serve before the take would find the queue empty and leave the
    request pending). With nothing queued it returns. Closed, it raises
    ``ClosedDBError`` (``getEnv``). The snapshots it writes over Haskell's
    devnet chain are compared with the LedgerDB's own in
    ``tests/node/test_chain_db_open.py``.
    """
    sim = SimTime()
    calls: list[str] = []
    with with_registry() as reg:
        db, internal = _open(reg, sim, rng=random.Random(1))
        env = env_of(db)
        runner = run_runner(reg, internal)
        add_all(db, chain(K + 2))
        env.cdb_ledger_db = _RecordingLedgerDb(
            env.cdb_ledger_db, calls, [_request(env, sim, (8,))]
        )
        q = env.cdb_ledger_db.snapshot_request_queue
        assert not snapshot_request_in_flight(q)
        internal.int_try_take_snapshot()
        assert calls == ["try_take_snapshot"]
        assert sim.log[-1][1] == TraceLedgerDBEvent(
            LedgerDBSnapshotEvent(SnapshotRequestCompleted())
        )
        assert ("write", (8,)) in sim.log
        assert not snapshot_request_in_flight(q)
        assert not [e for e in sim.log if e[0] == "thread_delay"]
        assert not any(isinstance(e[1], TraceCopyToImmutableDBEvent) for e in sim.log)
        assert env.cdb_chain.read().ic_without_time.length() == K + 2
        internal.int_try_take_snapshot()  # nothing queued: returns
        assert calls == ["try_take_snapshot"] * 2
        runner.cancel_thread()
        impl.close_db(db.handle)
        with pytest.raises(ClosedDBError):
            internal.int_try_take_snapshot()
