"""Ingress: the demuxer's dispatch and byte-counted queues, as Haskell's.

Transcribed from ``demuxer`` (ouroboros-network f4bf3dd0,
vendor/ouroboros-network/network-mux/src/Network/Mux/Ingress.hs:104-161) and
its tests (network-mux/test/Test/Mux.hs). Every branch of the per-SDU case:

* no such mini-protocol number: ``UnknownMiniProtocol`` (Ingress.hs:130);
* the number is known but not in the flipped direction: ``InitiatorOnly``
  (Ingress.hs:131-132);
* an eagerly started mini-protocol that is neither running nor killed:
  ``UnexpectedIngress`` with the local direction (Ingress.hs:138-143);
* killed: the bytes are discarded but counted (Ingress.hs:151-156);
* ``len' = len + msHeaderLength + blobLen`` within ``maximumIngressQueue``:
  queued (Ingress.hs:146-159);
* otherwise ``IngressQueueOverRun`` with the SDU's own direction
  (Ingress.hs:160-161).

Any of these ends the demuxer, and a demuxer exception fails the whole mux
(``DemuxerException``, Mux.hs:637-660), so ``run`` raises and every channel of
the connection is torn down. A channel's ``recv`` takes everything queued and
resets the counted length (``takeIngressQueue``, Types.hs:376-395; Mux.hs:902-916).
"""

from __future__ import annotations

import asyncio

import pytest

from vibe.core.multiplexer import (
    IngressQueueOverRun,
    InitiatorOnly,
    MiniProtocolStatus,
    Multiplexer,
    MuxClosedError,
    MuxError,
    StartMode,
    UnexpectedIngress,
    UnknownMiniProtocol,
)

pytestmark = pytest.mark.unit


async def _recv_all(ch) -> bytes:
    out = bytearray()
    while True:
        try:
            out += await asyncio.wait_for(ch.recv(), 1)
        except MuxClosedError:
            return bytes(out)


@pytest.mark.parametrize(
    ("slack", "overrun"),
    [(0, False), (-1, True)],
    ids=["exact-fit", "one-byte-over"],
)
async def test_the_ingress_limit_counts_each_sdu_header(bearer, make_sdu, slack, overrun) -> None:
    """unit_demux_ingress_limit (Test/Mux.hs:1337-1358).

    Two SDUs, "first" and "second", queue before the responder reads. Their
    encoded lengths (8 + 5 + 8 + 6 = 27) are the exact limit that admits
    both; one byte less rejects the second with IngressQueueOverRun on 2.
    """
    wire_bytes = (8 + len(b"first")) + (8 + len(b"second"))
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(2, max_ingress_size=wire_bytes + slack)
    bearer.inject(make_sdu(2, b"first", from_initiator=True))
    bearer.inject(make_sdu(2, b"second", from_initiator=True))
    bearer.inject(None)
    if overrun:
        with pytest.raises(IngressQueueOverRun) as exc:
            await mux.run()
        assert exc.value.num == 2
        # Haskell reports the SDU's own direction (Ingress.hs:161).
        assert exc.value.is_initiator is True
    else:
        await mux.run()
        assert ch.ingress.length == wire_bytes
        assert await _recv_all(ch) == b"firstsecond"


@pytest.mark.parametrize(
    ("over", "overrun"),
    [(0, False), (1, True)],
    ids=["largest-fitting", "too-large"],
)
async def test_one_sdu_over_a_small_limit_overruns(bearer, make_sdu, over, overrun) -> None:
    """TooLargeSdu in Test/Mux.hs:324-332 with smallMiniProtocolLimit 16 KiB.

    The largest payload that fits is limit - msHeaderLength (Test/Mux.hs:325);
    one byte more overruns on its own.
    """
    limit = 16 * 1024
    mux = Multiplexer(bearer, is_initiator=False)
    mux.add_protocol(2, max_ingress_size=limit)
    bearer.inject(make_sdu(2, b"\x07" * (limit - 8 + over), from_initiator=True))
    bearer.inject(None)
    if overrun:
        with pytest.raises(IngressQueueOverRun):
            await mux.run()
    else:
        await mux.run()


async def test_recv_takes_the_queue_and_resets_its_length(bearer, make_sdu) -> None:
    """TakeIngressQueue sets iqLength to 0 (Types.hs:389-395, Mux.hs:902-916).

    With room for one 10-byte SDU, a second one fits once the first is read.
    """
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(2, max_ingress_size=8 + 10)
    task = asyncio.create_task(mux.run())
    try:
        bearer.inject(make_sdu(2, b"a" * 10, from_initiator=True))
        assert await asyncio.wait_for(ch.recv(), 1) == b"a" * 10
        assert ch.ingress.length == 0
        bearer.inject(make_sdu(2, b"b" * 10, from_initiator=True))
        assert await asyncio.wait_for(ch.recv(), 1) == b"b" * 10
        # Received bytes stay counted, headers included (iqReceived).
        assert ch.ingress.received == 36
    finally:
        await mux.close()
        await asyncio.gather(task, return_exceptions=True)


async def test_an_unknown_mini_protocol_tears_down_the_mux(bearer, make_sdu) -> None:
    """UnknownMiniProtocol (Ingress.hs:130); unknownMiniProtocol, Test/Mux.hs:334-343.

    Before the repair the SDU was logged and dropped and the connection lived
    on. Now run raises, every channel is closed, and the bearer is closed.
    """
    mux = Multiplexer(bearer, is_initiator=True)
    ch = mux.add_protocol(2)
    pending = asyncio.create_task(ch.recv())
    bearer.inject(make_sdu(99, b"\x00" * 4, from_initiator=False))
    with pytest.raises(UnknownMiniProtocol) as exc:
        await mux.run()
    assert exc.value.num == 99
    assert isinstance(exc.value, MuxError)
    with pytest.raises(MuxClosedError):
        await asyncio.wait_for(pending, 1)
    assert bearer.closed


async def test_data_for_an_unused_direction_is_initiator_only(bearer, make_sdu) -> None:
    """MiniProtocolDirUnused gives InitiatorOnly (Ingress.hs:131-132).

    An initiator-only mux runs protocol 2 in InitiatorDir; the peer's
    initiator SDU on 2 would go to the local responder, which does not exist.
    """
    mux = Multiplexer(bearer, is_initiator=True)
    mux.add_protocol(2)
    bearer.inject(make_sdu(2, b"\x00", from_initiator=True))
    with pytest.raises(InitiatorOnly) as exc:
        await mux.run()
    assert exc.value.num == 2


async def test_data_for_an_idle_eager_protocol_is_unexpected(bearer, make_sdu) -> None:
    """EagerBeforeStart (Test/Mux.hs:3626-3660): UnexpectedIngress, local dir."""
    mux = Multiplexer(bearer, is_initiator=True)
    ch = mux.add_protocol(2, start_mode=StartMode.EAGERLY)
    assert ch.status is MiniProtocolStatus.IDLE
    bearer.inject(make_sdu(2, b"\x00", from_initiator=False))
    with pytest.raises(UnexpectedIngress) as exc:
        await mux.run()
    assert exc.value.num == 2
    # The local direction (flipMiniProtocolDir, Ingress.hs:142-143).
    assert exc.value.is_initiator is True


async def test_data_for_a_running_eager_protocol_is_queued(bearer, make_sdu) -> None:
    """StatusRunning passes the eager check (Ingress.hs:140)."""
    mux = Multiplexer(bearer, is_initiator=True)
    ch = mux.add_protocol(2, start_mode=StartMode.EAGERLY)
    ch.mark_running()
    bearer.inject(make_sdu(2, b"\x82\x01\x02", from_initiator=False))
    bearer.inject(None)
    await mux.run()
    assert await _recv_all(ch) == b"\x82\x01\x02"


@pytest.mark.parametrize("mode", [StartMode.EAGERLY, StartMode.ON_DEMAND])
async def test_data_for_a_killed_protocol_is_discarded_but_counted(bearer, make_sdu, mode) -> None:
    """StatusKilled (Ingress.hs:141, 151-156): no error, nothing queued, counted.

    EagerAfterKill / OnDemandAfterKill (Test/Mux.hs:3631-3645): the data is
    discarded rather than failing with UnexpectedIngress or
    IngressQueueOverRun, even past the limit.
    """
    mux = Multiplexer(bearer, is_initiator=True)
    ch = mux.add_protocol(2, max_ingress_size=10, start_mode=mode)
    ch.kill()
    assert ch.status is MiniProtocolStatus.KILLED
    bearer.inject(make_sdu(2, b"\x00" * 100, from_initiator=False))
    bearer.inject(None)
    await mux.run()
    assert ch.ingress.length == 0
    assert ch.ingress.received == 108


async def test_on_demand_data_before_start_is_queued(bearer, make_sdu) -> None:
    """OnDemandBeforeStart (Test/Mux.hs:3639-3640): queued up to the limit."""
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(2, start_mode=StartMode.ON_DEMAND)
    assert ch.status is MiniProtocolStatus.IDLE
    bearer.inject(make_sdu(2, b"\x80", from_initiator=True))
    bearer.inject(None)
    await mux.run()
    assert await _recv_all(ch) == b"\x80"


async def test_an_overrun_closes_every_channel_and_the_bearer(bearer, make_sdu) -> None:
    """A demuxer exception fails the whole mux (Mux.hs:637-660), not one channel.

    Before the repair only the overflowing channel was closed and the
    connection lived on.
    """
    mux = Multiplexer(bearer, is_initiator=False)
    _, other = mux.add_protocol_pair(2, max_ingress_size=20)
    victim = mux.add_protocol_pair(3, max_ingress_size=20)[1]
    waiter = asyncio.create_task(other.recv())
    bearer.inject(make_sdu(3, b"\x00" * 13, from_initiator=True))
    with pytest.raises(IngressQueueOverRun) as exc:
        await mux.run()
    assert exc.value.num == 3
    with pytest.raises(MuxClosedError):
        await asyncio.wait_for(waiter, 1)
    with pytest.raises(MuxClosedError):
        await victim.send(b"\x00")
    assert bearer.closed


async def test_the_peer_closing_the_connection_ends_run_cleanly(bearer, make_sdu) -> None:
    """BearerClosed after the mini-protocols stopped is a normal end (Mux.hs:637-656)."""
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(2)
    bearer.inject(make_sdu(2, b"\x01", from_initiator=True))
    bearer.inject(None)
    await mux.run()
    assert await _recv_all(ch) == b"\x01"
