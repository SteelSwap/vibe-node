"""Mini-protocol runs as jobs of the mux: the end of a run and the job pool (M7.7.4d).

Haskell (ouroboros-network f4bf3dd0, ``network-mux/src/Network/Mux.hs``):

* ``runMiniProtocol`` (:1048-1060, ``runMiniProtocolSTM`` :930-1003) asks
  the monitor to fork ``miniProtocolJob`` (:321-396) into the mux's job pool
  (``withJobPool``, :280-290). The job runs the action, which returns its
  result and the bytes it read and did not use, ``(a, Maybe trailing)``.
* the job's last transaction (:366-393): a ``StartEagerly`` direction with
  bytes in its ingress queue or remainder is ``UnexpectedIngress``
  (:374-380); otherwise the direction goes ``StatusIdle`` and the remainder
  is pushed back to the front of the ingress queue
  (``pushBackIngressQueue``, ``Types.hs:400-405``), counted in ``iqLength``.
* a job that throws fails the mux (``MiniProtocolException``, :614-621);
  leaving ``withJobPool`` cancels the jobs still running (``closeJobPool``,
  ``Control/Concurrent/JobPool.hs:105-109``), and their completion actions
  answer ``Shutdown`` (``completionAction``, :992-1003).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable

import pytest

from vibe.core.multiplexer import (
    Multiplexer,
    MuxClosedError,
    ProtocolAlreadyRunning,
    StartMode,
    UnexpectedIngress,
)
from vibe.core.multiplexer.errors import MuxShutdown
from vibe.core.multiplexer.ingress import IngressQueue, MiniProtocolStatus
from vibe.core.multiplexer.job_pool import JobPool

from .conftest import RecordingBearer, sdu

IDLE = MiniProtocolStatus.IDLE
RUNNING = MiniProtocolStatus.RUNNING


def _feed(ch, data: bytes) -> None:
    """Queue one SDU on ``ch`` as the demuxer does (``iqLength`` + header + payload)."""
    ch.ingress.queue(data, ch.ingress.length + 8 + len(data))


#: The most event-loop turns ``_within`` waits. Every wait here is on
#: in-memory queues with no timer and no thread, so it ends in a fixed number of
#: turns however loaded the machine is (the M7.7.2b rule, ``SETTLE_TURNS`` in
#: test_mux.py).
SETTLE_TURNS = 200


async def _within[T](aw: Awaitable[T], turns: int = SETTLE_TURNS) -> T:
    """Await ``aw``; fail if it is not done within ``turns`` event-loop turns."""
    fut = asyncio.ensure_future(aw)
    for _ in range(turns):
        if fut.done():
            return fut.result()
        await asyncio.sleep(0)
    if fut.done():
        return fut.result()
    fut.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await fut
    raise AssertionError(f"not done within {turns} event-loop turns")


# ---------------------------------------------------------------------------
# pushBackIngressQueue
# ---------------------------------------------------------------------------


def test_push_back_puts_the_bytes_in_front_and_counts_them() -> None:
    """``pushBackIngressQueue``: ``iqLength + length trailing``, oldest first."""
    q = IngressQueue()
    q.queue(b"ab", 10)
    q.queue(b"cd", 20)
    assert q.take() == b"ab"  # takeIngressQueue: the count drops to 0
    assert q.length == 0
    q.queue(b"ef", 10)  # arrives while the run still holds "cd"
    # The run ends having framed nothing more: its driver holds "x" and it
    # never read "cd" (Haskell's recv took both at once, so both are its
    # remainder).
    q.push_back(b"x")
    assert q.length == 10 + len(b"x") + len(b"cd")
    assert q.received == 0  # nothing new arrived
    assert [q.take(), q.take(), q.take()] == [b"x", b"cd", b"ef"]
    assert q.length == 0
    assert not q


def test_push_back_of_nothing_keeps_the_queue() -> None:
    q = IngressQueue()
    q.push_back(None)
    q.push_back(b"")
    assert not q and q.length == 0


# ---------------------------------------------------------------------------
# The end of a run
# ---------------------------------------------------------------------------


async def test_clean_end_pushes_the_remainder_back_and_the_next_run_starts_on_it() -> None:
    mux = Multiplexer(RecordingBearer(), is_initiator=False)
    ch = mux.add_protocol(8)
    seen: list[bytes] = []

    async def first(channel):
        data = await channel.recv()
        seen.append(data[:2])
        return "first", data[2:]  # the driver read past its last message

    async def second(channel):
        seen.append(await channel.recv())
        return "second", None

    _feed(ch, b"\x81\x02\x00")
    assert await _within(ch.run_mini_protocol(first).wait()) == "first"
    assert ch.status is IDLE
    assert ch.ingress.length == 1  # the pushed-back byte, no SDU header
    # The trailing byte is in the queue, so the restart runs at once.
    assert await _within(ch.run_mini_protocol(second).wait()) == "second"
    assert seen == [b"\x81\x02", b"\x00"]
    await mux.close()


async def test_eager_direction_ending_with_a_remainder_is_unexpected_ingress() -> None:
    """``miniProtocolJob`` (Mux.hs:321-396): an eager direction's unread bytes at the end are ``UnexpectedIngress``."""
    bearer = RecordingBearer()
    mux = Multiplexer(bearer, is_initiator=True)
    ch = mux.add_protocol(2, start_mode=StartMode.EAGERLY)
    mux_task = asyncio.create_task(mux.run())

    async def done_with_leftover(channel):
        return None, b"\x00"

    completion = ch.run_mini_protocol(done_with_leftover)
    with pytest.raises(UnexpectedIngress):
        await _within(completion.wait())
    with pytest.raises(UnexpectedIngress):
        await _within(mux_task)
    assert bearer.closed


async def test_eager_direction_ending_with_queued_ingress_is_unexpected_ingress() -> None:
    mux = Multiplexer(RecordingBearer(), is_initiator=True)
    ch = mux.add_protocol(2, start_mode=StartMode.EAGERLY)

    async def leaves_ingress(channel):
        _feed(channel, b"\x01")  # arrived after the run's last read
        return None, None

    with pytest.raises(UnexpectedIngress):
        await _within(ch.run_mini_protocol(leaves_ingress).wait())
    await mux.close()


async def test_eager_direction_ending_clean_goes_idle() -> None:
    mux = Multiplexer(RecordingBearer(), is_initiator=True)
    ch = mux.add_protocol(2, start_mode=StartMode.EAGERLY)

    async def clean(channel):
        assert channel.status is RUNNING
        return 7, b""

    assert await _within(ch.run_mini_protocol(clean).wait()) == 7
    assert ch.status is IDLE
    await mux.close()


async def test_a_second_run_while_one_is_pending_is_protocol_already_running() -> None:
    mux = Multiplexer(RecordingBearer(), is_initiator=False)
    ch = mux.add_protocol(8)

    async def waits(channel):
        await channel.recv()
        return None, None

    ch.run_mini_protocol(waits)
    with pytest.raises(ProtocolAlreadyRunning):
        ch.run_mini_protocol(waits)
    await mux.close()


# ---------------------------------------------------------------------------
# The job pool
# ---------------------------------------------------------------------------


async def test_a_run_that_throws_fails_the_mux_and_cancels_the_others() -> None:
    """``MiniProtocolException`` fails the mux; ``closeJobPool`` ends the rest with ``Shutdown``."""
    bearer = RecordingBearer()
    mux = Multiplexer(bearer, is_initiator=False)
    bad = mux.add_protocol(8)
    other = mux.add_protocol(2)
    mux_task = asyncio.create_task(mux.run())
    other_started = asyncio.Event()
    cleaned: list[str] = []

    async def fails(channel):
        await channel.recv()
        raise ValueError("decoder failure")

    async def waits(channel):
        try:
            await channel.recv()
            other_started.set()
            await channel.recv()
        finally:
            cleaned.append("other")
        return None, None

    other_done = other.run_mini_protocol(waits)
    bearer.inject(sdu(2, b"\x80", from_initiator=True))
    await _within(other_started.wait())
    failing = bad.run_mini_protocol(fails)
    bearer.inject(sdu(8, b"\x00", from_initiator=True))
    with pytest.raises(ValueError, match="decoder failure"):
        await _within(mux_task)
    with pytest.raises(ValueError):
        await failing.wait()
    with pytest.raises(MuxShutdown) as info:
        await other_done.wait()
    assert isinstance(info.value.cause, ValueError)
    assert cleaned == ["other"]
    assert isinstance(mux.failure, ValueError)
    assert bearer.closed


async def test_closing_the_mux_cancels_the_runs_and_answers_shutdown() -> None:
    """``closeJobPool``: the run is cancelled before its channel closes; ``Shutdown``."""
    mux = Multiplexer(RecordingBearer(), is_initiator=False)
    ch = mux.add_protocol(8)
    ended: list[BaseException] = []

    first_read = asyncio.Event()

    async def waits(channel):
        try:
            await channel.recv()
            first_read.set()
            await channel.recv()
        except BaseException as exc:
            ended.append(exc)
            raise
        return None, None

    _feed(ch, b"\x80")  # start it; the run then waits for more
    completion = ch.run_mini_protocol(waits)
    await _within(first_read.wait())
    await mux.close()
    with pytest.raises(MuxShutdown):
        await completion.wait()
    # The run ended by the cancel, not by a closed channel (network-mux
    # channels never fail because the mux stops).
    assert len(ended) == 1 and isinstance(ended[0], asyncio.CancelledError)
    with pytest.raises(MuxClosedError):
        ch.run_mini_protocol(waits)


async def test_the_peer_closing_ends_the_runs_with_the_mux() -> None:
    bearer = RecordingBearer()
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(8)

    async def waits(channel):
        await channel.recv()
        await channel.recv()
        return None, None

    mux_task = asyncio.create_task(mux.run())
    completion = ch.run_mini_protocol(waits)
    bearer.inject(sdu(8, b"\x80", from_initiator=True))
    bearer.inject(None)
    await _within(mux_task)  # a peer close ends run normally
    with pytest.raises(MuxShutdown) as info:
        await _within(completion.wait())
    assert info.value.cause is None


async def test_a_run_cancelled_before_its_first_step_answers_shutdown() -> None:
    """A run forked in the turn the mux closes: ``completionAction`` answers ``Shutdown``.

    ``closeJobPool`` cancels the job before the event loop has stepped it
    once, so the coroutine body, and its handlers, never run. Haskell answers
    from the mux status, not from the job (``completionAction``,
    Mux.hs:992-1003): the completion still holds ``Shutdown`` and the
    direction takes no new run.
    """
    mux = Multiplexer(RecordingBearer(), is_initiator=False)
    ch = mux.add_protocol(8)
    entered: list[str] = []

    async def action(channel):
        entered.append("run")
        return None, None

    completion = ch.run_mini_protocol(action)
    await mux.close()  # no task is running: nothing yields before closeJobPool
    with pytest.raises(MuxShutdown) as info:
        await _within(completion.wait())
    assert info.value.cause is None
    assert entered == []
    with pytest.raises(MuxShutdown):
        ch.run_mini_protocol(action)


async def test_a_run_cancelled_from_outside_before_its_first_step_kills_the_direction() -> None:
    """``handleAsyncException`` (Mux.hs:428-436) for a job cancelled before it ran.

    The mux is not closing, so the direction is ``StatusKilled`` with its
    ingress dropped, and the completion answers ``Shutdown``.
    """
    mux = Multiplexer(RecordingBearer(), is_initiator=False)
    ch = mux.add_protocol(8)

    async def action(channel):
        return None, None

    _feed(ch, b"\x80")
    completion = ch.run_mini_protocol(action)
    (job,) = [t for t in asyncio.all_tasks() if t.get_name() == "prtcl-8.responder"]
    job.cancel()
    with pytest.raises(MuxShutdown):
        await _within(completion.wait())
    assert ch.status is MiniProtocolStatus.KILLED
    assert not ch.ingress
    with pytest.raises(ProtocolAlreadyRunning):
        ch.run_mini_protocol(action)
    await mux.close()


async def test_a_restart_loop_ends_when_the_peer_closes() -> None:
    """A responder restarted after each run ends with the mux, whatever the timing."""
    bearer = RecordingBearer()
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(8)

    async def one_message(channel):
        await channel.recv()
        return None, None

    async def restarting() -> None:
        while True:
            await ch.run_mini_protocol(one_message).wait()

    mux_task = asyncio.create_task(mux.run())
    restarter = asyncio.create_task(restarting())
    for _ in range(3):
        bearer.inject(sdu(8, b"\x80", from_initiator=True))
    bearer.inject(None)
    await _within(mux_task)
    with pytest.raises(MuxShutdown):
        await _within(restarter)


async def test_job_pool_close_cancels_oldest_first_and_waits_for_each() -> None:
    pool = JobPool()
    order: list[str] = []

    async def job(name: str) -> None:
        try:
            await asyncio.Event().wait()
        finally:
            order.append(f"{name}-start")
            await asyncio.sleep(0)  # the cleanup takes a turn of the loop
            order.append(f"{name}-end")

    pool.fork_job(job("a"), name="a")
    pool.fork_job(job("b"), name="b")
    await asyncio.sleep(0)
    await pool.close()
    assert order == ["a-start", "a-end", "b-start", "b-end"]
    assert len(pool) == 0
    coro = job("c")
    with pytest.raises(MuxClosedError):
        pool.fork_job(coro, name="c")
