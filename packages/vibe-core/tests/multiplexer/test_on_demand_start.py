"""The mux's on-demand start of responders (``runMiniProtocolSTM`` + the monitor).

Haskell (ouroboros-network f4bf3dd0, ``network-mux/src/Network/Mux.hs``):

* ``runMiniProtocolSTM`` (:930-990) requires ``StatusIdle``, else
  ``ProtocolAlreadyRunning`` (:964-965; ``Types.hs:540-543``), and writes
  ``StatusStartOnDemand`` / ``StatusStartOnDemandAny`` / ``StatusRunning`` by
  the start mode (:966-970); a stopped or failed mux is ``Shutdown``
  (:956-961).
* the monitor waits, per pending on-demand protocol, for a non-empty ingress
  queue (:581-606, ``checkNonEmptyQueue`` :805-808). ``EventStartOnDemand``
  (:747-765) starts that protocol and every pending ``StartOnDemandAny``
  one; ``EventStartOnDemandAny`` (:767-770) starts every pending Any protocol;
  ``doStartOnDemand`` (:772-803) sets ``StatusRunning`` and forks the job.
* a clean end sets ``StatusIdle`` (:387) and pushes the trailing bytes back
  (:390-393), so a restarted run starts at once on bytes left over.

The property test is ``prop_mux_start`` for ``DummyResponderApps``
(network-mux/test/Test/Mux.hs:1626-1636, 1762-1810, 2040-2068) in logical
time: every app sends one byte at its ``daStartAfter``; a ``StartOnDemand``
app runs from its own trigger, every ``StartOnDemandAny`` app from the first
trigger of any app (``anyStartAfter = minimum (map daStartAfter as)``,
Test/Mux.hs:1792-1797, checked by ``checkRes`` :1801-1807).
"""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.core.multiplexer import (
    MiniProtocolChannel,
    MiniProtocolStatus,
    Multiplexer,
    MuxClosedError,
    ProtocolAlreadyRunning,
    StartMode,
)

IDLE = MiniProtocolStatus.IDLE
RUNNING = MiniProtocolStatus.RUNNING
WAIT = MiniProtocolStatus.START_ON_DEMAND
WAIT_ANY = MiniProtocolStatus.START_ON_DEMAND_ANY


class _Bearer:
    """A bearer the tests never run: the mux only registers channels."""

    async def read_segment(self):  # pragma: no cover - never called
        raise ConnectionError

    async def write_many(self, segments) -> None:  # pragma: no cover
        return None

    async def close(self) -> None:
        return None


def _mux() -> Multiplexer:
    return Multiplexer(_Bearer(), is_initiator=False)


def _feed(ch: MiniProtocolChannel, data: bytes = b"\xa5") -> None:
    """Queue one SDU on the channel's ingress as the demuxer does (Ingress.hs:157-159)."""
    ch.ingress.queue(data, ch.ingress.length + 8 + len(data))


async def _settle(n: int = 10) -> None:
    """Let every woken waiter run (logical time: no wall clock involved)."""
    for _ in range(n):
        await asyncio.sleep(0)


async def test_on_demand_waits_for_ingress() -> None:
    """StartOnDemand: StatusStartOnDemand until data, then StatusRunning (Mux.hs:581-606, 772-803)."""
    ch = _mux().add_protocol(2, start_mode=StartMode.ON_DEMAND)
    task = asyncio.create_task(ch.start())
    await _settle()
    assert not task.done()
    assert ch.status is WAIT
    _feed(ch)
    await asyncio.wait_for(task, 1)
    assert ch.status is RUNNING
    # The start does not consume the data: the run reads it.
    assert await ch.recv() == b"\xa5"


async def test_eager_start_is_running_at_once() -> None:
    """StartEagerly: ``runMiniProtocolSTM`` writes StatusRunning (Mux.hs:966-970)."""
    ch = _mux().add_protocol(2, start_mode=StartMode.EAGERLY)
    await asyncio.wait_for(ch.start(), 1)
    assert ch.status is RUNNING


async def test_on_demand_any_starts_with_any_on_demand_protocol() -> None:
    """EventStartOnDemand also starts every pending Any protocol (Mux.hs:747-765)."""
    mux = _mux()
    cs = mux.add_protocol(2, start_mode=StartMode.ON_DEMAND)
    ka = mux.add_protocol(8, start_mode=StartMode.ON_DEMAND_ANY)
    t_cs = asyncio.create_task(cs.start())
    t_ka = asyncio.create_task(ka.start())
    await _settle()
    assert (cs.status, ka.status) == (WAIT, WAIT_ANY)
    _feed(cs)
    await asyncio.wait_for(asyncio.gather(t_cs, t_ka), 1)
    assert (cs.status, ka.status) == (RUNNING, RUNNING)
    assert not ka.ingress  # keep-alive started without data of its own


async def test_on_demand_any_own_data_starts_all_any() -> None:
    """EventStartOnDemandAny starts all pending Any protocols, no StartOnDemand one (Mux.hs:767-770)."""
    mux = _mux()
    a1 = mux.add_protocol(8, start_mode=StartMode.ON_DEMAND_ANY)
    a2 = mux.add_protocol(9, start_mode=StartMode.ON_DEMAND_ANY)
    od = mux.add_protocol(3, start_mode=StartMode.ON_DEMAND)
    tasks = [asyncio.create_task(c.start()) for c in (a1, a2, od)]
    await _settle()
    _feed(a2)
    await asyncio.wait_for(asyncio.gather(tasks[0], tasks[1]), 1)
    await _settle()
    assert (a1.status, a2.status, od.status) == (RUNNING, RUNNING, WAIT)
    assert not tasks[2].done()
    tasks[2].cancel()
    await asyncio.gather(tasks[2], return_exceptions=True)


async def test_any_waits_for_a_later_on_demand_start() -> None:
    """An Any protocol registered while a StartOnDemand one is pending starts with it."""
    mux = _mux()
    od = mux.add_protocol(2, start_mode=StartMode.ON_DEMAND)
    t_od = asyncio.create_task(od.start())
    await _settle()
    ka = mux.add_protocol(8, start_mode=StartMode.ON_DEMAND_ANY)
    t_ka = asyncio.create_task(ka.start())
    await _settle()
    assert ka.status is WAIT_ANY
    _feed(od)
    await asyncio.wait_for(asyncio.gather(t_od, t_ka), 1)
    assert ka.status is RUNNING


async def test_any_with_queued_data_starts_at_once() -> None:
    """Data already queued: the monitor's next ``checkNonEmptyQueue`` fires at once."""
    mux = _mux()
    ka = mux.add_protocol(8, start_mode=StartMode.ON_DEMAND_ANY)
    _feed(ka)
    await asyncio.wait_for(ka.start(), 1)
    assert ka.status is RUNNING


@pytest.mark.parametrize("status", [RUNNING, WAIT, WAIT_ANY, MiniProtocolStatus.KILLED])
async def test_already_running_is_protocol_already_running(status: MiniProtocolStatus) -> None:
    """``unless (status == StatusIdle) $ throwSTM (ProtocolAlreadyRunning ...)`` (Mux.hs:962-965)."""
    ch = _mux().add_protocol(2, start_mode=StartMode.ON_DEMAND)
    ch.status = status
    with pytest.raises(ProtocolAlreadyRunning) as info:
        await ch.start()
    assert (info.value.num, info.value.is_initiator, info.value.status) == (2, False, status)
    assert ch.status is status


async def test_second_start_while_waiting_is_protocol_already_running() -> None:
    ch = _mux().add_protocol(2, start_mode=StartMode.ON_DEMAND)
    first = asyncio.create_task(ch.start())
    await _settle()
    with pytest.raises(ProtocolAlreadyRunning):
        await ch.start()
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)


@pytest.mark.parametrize("mode", [StartMode.ON_DEMAND, StartMode.ON_DEMAND_ANY, StartMode.EAGERLY])
async def test_closed_channel_start_is_mux_closed(mode: StartMode) -> None:
    """A stopped mux is ``Shutdown`` (Mux.hs:956-961)."""
    ch = _mux().add_protocol(2, start_mode=mode)
    ch.close()
    with pytest.raises(MuxClosedError):
        await ch.start()


@pytest.mark.parametrize("mode", [StartMode.ON_DEMAND, StartMode.ON_DEMAND_ANY])
async def test_close_while_waiting_is_mux_closed(mode: StartMode) -> None:
    """Closing the channel (the mux stopping) ends a pending start with ``MuxClosedError``."""
    mux = _mux()
    ch = mux.add_protocol(2, start_mode=mode)
    task = asyncio.create_task(ch.start())
    await _settle()
    ch.close()
    with pytest.raises(MuxClosedError):
        await asyncio.wait_for(task, 1)
    assert not mux._on_demand.pending  # noqa: SLF001


async def test_mux_close_ends_pending_starts() -> None:
    mux = _mux()
    chans = [
        mux.add_protocol(2, start_mode=StartMode.ON_DEMAND),
        mux.add_protocol(8, start_mode=StartMode.ON_DEMAND_ANY),
    ]
    tasks = [asyncio.create_task(c.start()) for c in chans]
    await _settle()
    await mux.close()
    results = await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 1)
    assert all(isinstance(r, MuxClosedError) for r in results)


@pytest.mark.parametrize("mode", [StartMode.ON_DEMAND, StartMode.ON_DEMAND_ANY])
async def test_cancelled_start_leaves_channel_idle(mode: StartMode) -> None:
    """Teardown cancels a pending start: the channel is idle and out of the Any set."""
    mux = _mux()
    ch = mux.add_protocol(2, start_mode=mode)
    task = asyncio.create_task(ch.start())
    await _settle()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert ch.status is IDLE
    assert not mux._on_demand.pending  # noqa: SLF001
    # A later on-demand start of another protocol does not touch it.
    od = mux.add_protocol(3, start_mode=StartMode.ON_DEMAND)
    _feed(od)
    await asyncio.wait_for(od.start(), 1)
    assert ch.status is IDLE


async def test_restart_waits_again() -> None:
    """After a clean end (StatusIdle, Mux.hs:387) the restarted run waits on demand again."""
    ch = _mux().add_protocol(2, start_mode=StartMode.ON_DEMAND)
    _feed(ch, b"a")
    await asyncio.wait_for(ch.start(), 1)
    assert await ch.recv() == b"a"
    ch.mark_idle()
    task = asyncio.create_task(ch.start())
    await _settle()
    assert not task.done() and ch.status is WAIT
    _feed(ch, b"b")
    await asyncio.wait_for(task, 1)
    assert ch.status is RUNNING


async def test_restart_with_leftover_bytes_starts_at_once() -> None:
    """Bytes a finished run did not read start the next run at once (push-back, Mux.hs:390-393)."""
    ch = _mux().add_protocol(2, start_mode=StartMode.ON_DEMAND)
    _feed(ch, b"done")
    _feed(ch, b"next")
    await asyncio.wait_for(ch.start(), 1)
    assert await ch.recv() == b"done"  # the run reads one message and ends
    ch.mark_idle()
    await asyncio.wait_for(ch.start(), 1)
    assert ch.status is RUNNING
    assert await ch.recv() == b"next"


async def test_standalone_channel_starts_on_its_own_data() -> None:
    """A channel built without a mux has a private on-demand state."""
    ka = MiniProtocolChannel(8, is_initiator=False, start_mode=StartMode.ON_DEMAND_ANY)
    task = asyncio.create_task(ka.start())
    await _settle()
    assert ka.status is WAIT_ANY
    _feed(ka)
    await asyncio.wait_for(task, 1)
    assert ka.status is RUNNING


# ---------------------------------------------------------------------------
# prop_mux_start, DummyResponderApps (Test/Mux.hs:1626-1636, 1762-1810, 2040-2068)
# ---------------------------------------------------------------------------


@st.composite
def _dummy_apps(draw: st.DrawFn) -> tuple[list[tuple[int, StartMode]], list[int]]:
    """Distinct protocol numbers (``nub nums``), each ``DummyStart``, and a trigger order."""
    nums = draw(st.lists(st.integers(0, 0x7FFF), min_size=1, max_size=6, unique=True))
    modes = draw(
        st.lists(
            st.sampled_from([StartMode.ON_DEMAND, StartMode.ON_DEMAND_ANY]),
            min_size=len(nums),
            max_size=len(nums),
        )
    )
    order = draw(st.permutations(range(len(nums))))
    return list(zip(nums, modes, strict=True)), list(order)


@settings(derandomize=True, max_examples=100, deadline=None)
@given(_dummy_apps())
def test_prop_mux_start(case: tuple[list[tuple[int, StartMode]], list[int]]) -> None:
    apps, order = case

    async def main() -> None:
        mux = _mux()
        chans = [mux.add_protocol(n, start_mode=m) for n, m in apps]
        tasks = [asyncio.create_task(c.start()) for c in chans]
        await _settle()
        assert not any(t.done() for t in tasks)
        triggered: set[int] = set()
        for i in order:
            _feed(chans[i])
            triggered.add(i)
            await _settle()
            for j, (_, mode) in enumerate(apps):
                # checkRes: StartOnDemand runs from daStartAfter, Any from anyStartAfter.
                running = j in triggered if mode is StartMode.ON_DEMAND else bool(triggered)
                assert (chans[j].status is RUNNING) is running, (apps, order, j)
                assert tasks[j].done() is running
        await mux.close()

    asyncio.run(main())
