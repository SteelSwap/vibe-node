"""Unit tests for ``hard_fork_blockchain_time`` and ``real_header_in_future_check`` (m7.3.17a).

These cover the control flow of Haskell's ``hardForkBlockchainTime`` loop
(``checkValidClockChange``, HardFork.hs:121-151) and of
``handleHeaderArrival`` (InFutureCheck.hs:155-176) with fake clocks. The
slot, onset and past-horizon answers themselves are checked against Haskell's
data in tests/conformance/consensus/test_hard_fork_time_vectors.py.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
from dataclasses import dataclass
from fractions import Fraction

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.blockchain_time import (
    CURRENT_SLOT_UNKNOWN,
    BackoffDelay,
    HardForkBlockchainTimeArgs,
    RelativeTime,
    SystemClockMovedBackException,
    TraceSystemClockMovedBack,
    check_valid_clock_change,
    hard_fork_blockchain_time,
    slot_length_from_millisec,
)
from vibe.cardano.consensus.hardfork.combinator import ledger as hfc_ledger
from vibe.cardano.consensus.hardfork.history import (
    INIT_BOUND,
    Bound,
    EraSummary,
    Summary,
    default_era_params,
)
from vibe.cardano.consensus.in_future_check import (
    DEFAULT_CLOCK_SKEW,
    FarFutureHeaderException,
    clock_skew_in_seconds,
    real_header_in_future_check,
)
from vibe.cardano.network.block import HeaderFields
from vibe.cardano.testing.fakes.clock import FakeClock
from vibe.core.resource_registry import with_registry

pytestmark = pytest.mark.unit

T = RelativeTime
REWIND = Fraction(20)
HASH = bytes(range(32))


def _t(s: Fraction | int) -> RelativeTime:
    return RelativeTime(Fraction(s))


# --- checkValidClockChange ---------------------------------------------------


@pytest.mark.parametrize(
    ("prev", "new", "want"),
    [
        ((CURRENT_SLOT_UNKNOWN, _t(5)), (7, _t(6)), 7),
        ((7, _t(5)), (CURRENT_SLOT_UNKNOWN, _t(6)), CURRENT_SLOT_UNKNOWN),
        ((CURRENT_SLOT_UNKNOWN, _t(5)), (CURRENT_SLOT_UNKNOWN, _t(6)), CURRENT_SLOT_UNKNOWN),
        ((7, _t(5)), (8, _t(6)), 8),
        ((7, _t(5)), (12, _t(10)), 12),  # missed slots under load
        ((7, _t(100)), (8, _t(1)), 8),  # slot went up: no rewind check at all
    ],
)
def test_clock_change_accepts_new_slot(prev, new, want) -> None:
    traced: list[object] = []
    assert check_valid_clock_change(traced.append, REWIND, prev, new) == want
    assert traced == []


def test_clock_change_keeps_slot_within_max_rewind() -> None:
    for prev, new in [
        ((9, _t(10)), (9, _t(10))),  # same slot: Haskell's m >= n arm, traced
        ((9, _t(10)), (8, _t(9))),
        ((9, _t(30)), (8, _t(10))),  # exactly max_clock_rewind
    ]:
        traced: list[object] = []
        assert check_valid_clock_change(traced.append, REWIND, prev, new) == 9
        assert traced == [TraceSystemClockMovedBack(prev[1], new[1])]


def test_clock_change_beyond_max_rewind_is_fatal() -> None:
    with pytest.raises(SystemClockMovedBackException) as e:
        check_valid_clock_change(
            lambda _: None,
            REWIND,
            (9, _t(30)),
            (8, RelativeTime(Fraction(10) - Fraction(1, 10**12))),
        )
    assert (e.value.previous_slot, e.value.new_slot) == (9, 8)
    assert str(e.value) == "SystemClockMovedBack 9 8"


# --- the loop ----------------------------------------------------------------

SLOT = slot_length_from_millisec(50)
ONE_ERA = Summary((EraSummary(INIT_BOUND, None, default_era_params(10, SLOT)),))


async def _backoff() -> BackoffDelay:
    return BackoffDelay(Fraction(1, 100))


async def _wait_for(pred, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not pred():
        assert asyncio.get_running_loop().time() < deadline, "condition not reached"
        await asyncio.sleep(0.005)


async def test_loop_publishes_new_slots_and_never_decreases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hfc_ledger, "hard_fork_summary", lambda _cfg, st: st)
    clock = FakeClock(_t(Fraction(1, 100)))
    traced: list[object] = []
    with with_registry() as registry:
        btime = await hard_fork_blockchain_time(
            HardForkBlockchainTimeArgs(
                backoff_delay=_backoff,
                get_ledger_state=lambda: ONE_ERA,
                ledger_config=None,
                registry=registry,
                system_time=clock,
                tracer=traced.append,
                max_clock_rewind=Fraction(1),
            )
        )
        assert btime.get_current_slot() == 0
        await clock.set(_t(1))  # 1 s / 50 ms
        await _wait_for(lambda: btime.get_current_slot() == 20)
        await clock.set(_t(Fraction(1, 2)))  # back 0.5 s: within the rewind
        await _wait_for(lambda: any(isinstance(e, TraceSystemClockMovedBack) for e in traced))
        assert btime.get_current_slot() == 20
        await clock.set(_t(Fraction(21, 20)))
        await _wait_for(lambda: btime.get_current_slot() == 21)


async def test_loop_goes_unknown_past_the_horizon_and_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hfc_ledger, "hard_fork_summary", lambda _cfg, st: st)
    end = Bound(_t(1), 20, 0, 0)
    bounded = Summary((EraSummary(INIT_BOUND, end, default_era_params(10, SLOT)),))
    state = {"summary": bounded}
    clock = FakeClock(_t(Fraction(1, 2)))
    with with_registry() as registry:
        btime = await hard_fork_blockchain_time(
            HardForkBlockchainTimeArgs(
                backoff_delay=_backoff,
                get_ledger_state=lambda: state["summary"],
                ledger_config=None,
                registry=registry,
                system_time=clock,
                tracer=lambda _: None,
                max_clock_rewind=Fraction(1),
            )
        )
        assert btime.get_current_slot() == 10
        await clock.set(_t(2))
        await _wait_for(lambda: btime.get_current_slot() is CURRENT_SLOT_UNKNOWN)
        state["summary"] = ONE_ERA  # the ledger tip moved on: the cache refreshes
        await _wait_for(lambda: btime.get_current_slot() == 40)


def test_rewind_beyond_the_limit_ends_the_process() -> None:
    """``SystemClockMovedBack`` in the linked task reaches the registry's owner, as in Haskell."""
    script = textwrap.dedent(
        """
        import asyncio
        from fractions import Fraction
        from vibe.cardano.consensus.blockchain_time import (
            BackoffDelay, HardForkBlockchainTimeArgs, RelativeTime, hard_fork_blockchain_time,
            slot_length_from_millisec,
        )
        from vibe.cardano.consensus.hardfork.combinator import ledger
        from vibe.cardano.consensus.hardfork.history import (
            INIT_BOUND, EraSummary, Summary, default_era_params,
        )
        from vibe.cardano.testing.fakes.clock import FakeClock
        from vibe.core.resource_registry import with_registry

        ledger.hard_fork_summary = lambda _cfg, st: st
        era = default_era_params(10, slot_length_from_millisec(50))
        summary = Summary((EraSummary(INIT_BOUND, None, era),))

        async def backoff():
            return BackoffDelay(Fraction(1, 100))

        async def main(registry):
            clock = FakeClock(RelativeTime(Fraction(10)))
            await hard_fork_blockchain_time(HardForkBlockchainTimeArgs(
                backoff_delay=backoff, get_ledger_state=lambda: summary, ledger_config=None,
                registry=registry, system_time=clock, tracer=lambda _: None,
                max_clock_rewind=Fraction(1),
            ))
            await clock.set(RelativeTime(Fraction(5)))
            await asyncio.Event().wait()

        with with_registry() as registry:
            asyncio.run(main(registry))
        print("UNREACHABLE")
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 1, result.stderr
    assert "SystemClockMovedBack 200 100" in result.stderr
    assert "UNREACHABLE" not in result.stdout


# --- realHeaderInFutureCheck ---------------------------------------------------


@dataclass(frozen=True)
class _Header:
    fields: HeaderFields

    def get_header_fields(self) -> HeaderFields:
        return self.fields


async def test_record_header_arrival_takes_point_and_current_time() -> None:
    clock = FakeClock(_t(7))
    check = real_header_in_future_check(DEFAULT_CLOCK_SKEW, clock)
    hdr = _Header(HeaderFields(slot=42, block_no=3, hash=HASH))
    assert await check.record_header_arrival(hdr) == (RealPoint(42, HASH), _t(7))


async def test_handle_waits_until_onset_when_within_skew() -> None:
    onset = _t(100)
    clock = FakeClock(RelativeTime(onset.seconds - Fraction(1, 20)))
    check = real_header_in_future_check(DEFAULT_CLOCK_SKEW, clock)
    p = RealPoint(1, HASH)
    loop = asyncio.get_running_loop()
    start = loop.time()
    assert await check.handle_header_arrival((p, _t(99), onset)) == onset
    assert loop.time() - start >= 0.04  # slept until the onset, ~0.05 s


async def test_handle_rejects_far_future_without_waiting() -> None:
    clock = FakeClock(_t(0))  # onset is 100 s away: a wait would hang the test
    skew = clock_skew_in_seconds(Fraction(1, 2))
    check = real_header_in_future_check(skew, clock)
    p = RealPoint(1, HASH)
    arrival = RelativeTime(Fraction(100) - Fraction(1, 2) - Fraction(1, 10**12))
    with pytest.raises(FarFutureHeaderException) as e:
        await asyncio.wait_for(check.handle_header_arrival((p, arrival, _t(100))), 1)
    assert e.value.tolerable_clock_skew == Fraction(1, 2)
    assert e.value.age_upon_arrival == arrival.seconds - 100


async def test_handle_uses_arrival_time_not_judgement_time() -> None:
    """A header that arrived 3 s early is rejected even if the clock has since reached its onset."""
    clock = FakeClock(_t(100))
    check = real_header_in_future_check(DEFAULT_CLOCK_SKEW, clock)
    with pytest.raises(FarFutureHeaderException):
        await check.handle_header_arrival((RealPoint(1, HASH), _t(97), _t(100)))


async def test_handle_accepts_a_header_from_the_past_at_once() -> None:
    clock = FakeClock(_t(500))
    check = real_header_in_future_check(DEFAULT_CLOCK_SKEW, clock)
    got = await asyncio.wait_for(
        check.handle_header_arrival((RealPoint(1, HASH), _t(400), _t(100))), 1
    )
    assert got == _t(100)


# --- m7.3.17b: the pieces the node wiring needs -------------------------------


async def test_btime_get_current_slot_reads_inside_a_callers_transaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``getCurrentSlot = readTVar slotVar`` (HardFork.hs:89-92): an STM read a caller can compose."""
    from vibe.core.stm import atomically

    monkeypatch.setattr(hfc_ledger, "hard_fork_summary", lambda _cfg, st: st)
    clock = FakeClock(_t(Fraction(1, 2)))
    with with_registry() as registry:
        btime = await hard_fork_blockchain_time(
            HardForkBlockchainTimeArgs(
                backoff_delay=_backoff,
                get_ledger_state=lambda: ONE_ERA,
                ledger_config=None,
                registry=registry,
                system_time=clock,
                tracer=lambda _: None,
                max_clock_rewind=REWIND,
            )
        )
        assert atomically(lambda tx: btime.get_current_slot(tx)) == 10
        assert btime.get_current_slot() == 10


def test_default_system_time_reads_the_wall_clock() -> None:
    """``systemTimeCurrent = toRelativeTime start <$> getCurrentTime`` (Default.hs:19)."""
    from datetime import UTC, datetime, timedelta

    from vibe.cardano.consensus.blockchain_time import SystemStart, default_system_time

    start = SystemStart(datetime.now(UTC) - timedelta(seconds=100))
    traced: list[object] = []
    st = default_system_time(start, traced.append)
    now = asyncio.run(st.system_time_current())
    assert Fraction(100) <= now.seconds < Fraction(110)
    asyncio.run(st.system_time_wait())  # the start is past: returns at once, no trace
    assert traced == []


def test_default_system_time_waits_for_a_future_start() -> None:
    """``waitForSystemStart`` traces ``TraceStartTimeInTheFuture`` and sleeps the delay (Default.hs:23-33)."""
    import time
    from datetime import UTC, datetime, timedelta

    from vibe.cardano.consensus.blockchain_time import (
        SystemStart,
        TraceStartTimeInTheFuture,
        default_system_time,
    )

    start = SystemStart(datetime.now(UTC) + timedelta(milliseconds=300))
    traced: list[object] = []
    st = default_system_time(start, traced.append)
    t0 = time.monotonic()
    asyncio.run(st.system_time_wait())
    assert time.monotonic() - t0 >= 0.2
    assert len(traced) == 1
    ev = traced[0]
    assert isinstance(ev, TraceStartTimeInTheFuture)
    assert ev.system_start == start
    assert Fraction(0) < ev.delay <= Fraction(3, 10)
    assert asyncio.run(st.system_time_current()).seconds >= 0


def test_known_slot_watcher_shape_and_reader() -> None:
    """``knownSlotWatcher`` (API.hs:57-77): fingerprint ``id``, no initial value, the
    reader ``retry`` s while the slot is unknown.
    """
    from vibe.cardano.consensus.blockchain_time import known_slot_watcher
    from vibe.cardano.testing.fakes.clock import FakeBlockchainTime
    from vibe.core.stm import RetryTransaction, Transaction

    seen: list[int] = []
    bt = FakeBlockchainTime(CURRENT_SLOT_UNKNOWN)
    w = known_slot_watcher(bt, seen.append)
    assert w.w_initial is None
    assert w.w_fingerprint(7) == 7
    with pytest.raises(RetryTransaction):
        w.w_reader(Transaction())
    bt.set(5)
    assert w.w_reader(Transaction()) == 5
    w.w_notify(5)
    assert seen == [5]


def test_known_slot_watcher_notifies_each_known_slot_change() -> None:
    """Run under ``runWatcher``: nothing while unknown, then each change once; a skipped
    slot is not notified (only the latest value is).
    """
    import threading
    import time

    from vibe.cardano.consensus.blockchain_time import known_slot_watcher
    from vibe.cardano.testing.fakes.clock import FakeBlockchainTime
    from vibe.core.resource_registry import fork_linked_watcher

    seen: list[int] = []
    cond = threading.Condition()

    def notify(slot: int) -> None:
        with cond:
            seen.append(slot)
            cond.notify_all()

    def wait_seen(n: int) -> None:
        with cond:
            assert cond.wait_for(lambda: len(seen) >= n, timeout=5), seen

    bt = FakeBlockchainTime(CURRENT_SLOT_UNKNOWN)
    with with_registry() as registry:
        fork_linked_watcher(registry, "knownSlotWatcher", known_slot_watcher(bt, notify))
        time.sleep(0.05)
        assert seen == []
        bt.set(3)
        wait_seen(1)
        bt.set(3)  # same slot: no notification
        bt.set(4)
        wait_seen(2)
        bt.set(CURRENT_SLOT_UNKNOWN)  # unknown again: the reader retries
        time.sleep(0.05)
        bt.set(6)
        wait_seen(3)
    assert seen == [3, 4, 6]


def test_fake_blockchain_time_set_wakes_a_blocked_transaction() -> None:
    """The fake's slot is a ``TVar``: ``set`` wakes a transaction that ``retry`` ed on it."""
    import threading
    import time

    from vibe.cardano.testing.fakes.clock import FakeBlockchainTime
    from vibe.core.stm import BLOCKING, RetryTransaction, atomically

    bt = FakeBlockchainTime(1)
    out: list[object] = []

    def reader(tx: object) -> object:
        s = bt.get_current_slot(tx)
        if s == 1:
            raise RetryTransaction
        return s

    t = threading.Thread(target=lambda: out.append(atomically(reader, max_retries=BLOCKING)))
    t.start()
    time.sleep(0.05)
    t0 = time.monotonic()
    bt.set(2)
    t.join(5)
    assert out == [2]
    assert time.monotonic() - t0 < 0.9  # woken by the commit, not the 1 s re-check
