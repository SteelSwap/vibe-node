"""Egress: messages split into SDUs, served fairly, batched as Haskell does.

Every expectation is transcribed from the Haskell mux at the pinned
ouroboros-network (f4bf3dd066553e48695800a4df0c5b0870060400); paths are under
vendor/ouroboros-network/network-mux/.

* ``processSingleWanton`` (src/Network/Mux/Egress.hs:292-325) takes at most
  ``sduSize`` bytes (``BL.splitAt``) and re-queues the rest at the back of the
  shared egress queue in the same transaction, so every other demand gets an
  SDU first.
* ``buildBatch`` (Egress.hs:270-286) adds SDUs to the batch while it holds
  fewer than ``maxSDUsPerBatch = 100`` (Egress.hs:232-233) and fewer than the
  bearer's ``batchSize`` bytes, headers included (``sduLength``,
  Egress.hs:235-236).
* ``makeSocketBearer`` (src/Network/Mux/Bearer.hs:79-87): ``SDUSize 12_288``,
  batch ``131_072``.
* ``muxChannel``'s ``send`` (src/Network/Mux.hs:871-900) appends the message to
  the channel's ``Wanton`` while it holds fewer than ``egressSoftBufferLimit =
  0x3ffff`` bytes (Egress.hs:137-151) and queues a demand only when the
  ``Wanton`` was empty.
* ``prop_mux_starvation`` (test/Test/Mux.hs:1102-1250): two mini-protocols with
  replies over ``2 * sduSize`` bytes alternate SDU by SDU.
"""

from __future__ import annotations

import asyncio
import socket

import pytest

from vibe.core.multiplexer import (
    BATCH_SIZE,
    EGRESS_SOFT_BUFFER_LIMIT,
    MAX_SDUS_PER_BATCH,
    SDU_SIZE,
    Bearer,
    MiniProtocolChannel,
    Multiplexer,
)
from vibe.core.multiplexer.errors import MuxClosedError
from vibe.core.multiplexer.segment import SEGMENT_HEADER_SIZE, decode_segment

pytestmark = pytest.mark.unit


async def _run_until_written(mux: Multiplexer, bearer, n: int) -> None:
    task = asyncio.create_task(mux.run())
    try:
        await bearer.wait_for_bytes(n)
    finally:
        await mux.close()
        await asyncio.gather(task, return_exceptions=True)


def test_socket_bearer_constants() -> None:
    """Bearer.hs:86-87 and Egress.hs:151, 232-233."""
    assert SDU_SIZE == 12_288
    assert BATCH_SIZE == 131_072
    assert EGRESS_SOFT_BUFFER_LIMIT == 0x3FFFF
    assert MAX_SDUS_PER_BATCH == 100


async def test_a_message_over_65535_bytes_is_split_at_sdu_size(bearer) -> None:
    """BL.splitAt sduSize (Egress.hs:304): 70,000 bytes go as 5 x 12,288 + 8,560.

    Before the repair the whole message went into one SDU and encode_segment
    raised for anything over 65,535 bytes, so a full-size block could not be
    sent at all.
    """
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(3)
    msg = bytes(range(256)) * 273 + b"\x01" * 112  # 70,000 bytes
    assert len(msg) == 70_000
    await ch.send(msg)
    await _run_until_written(mux, bearer, len(msg))

    sizes = [len(s.payload) for s in bearer.segments]
    assert sizes == [12_288] * 5 + [8_560]
    assert b"".join(s.payload for s in bearer.segments) == msg
    # Responder direction: the bit-15 flag is set on the wire (Codec.hs:51-53).
    assert all(s.protocol_id == 3 and not s.is_initiator for s in bearer.segments)


async def test_messages_sent_before_the_muxer_runs_share_sdus(bearer) -> None:
    """Send appends to the Wanton (Mux.hs:884-892): two messages, one SDU."""
    mux = Multiplexer(bearer, is_initiator=True)
    ch = mux.add_protocol(8)
    await ch.send(b"\x82\x00\x01")
    await ch.send(b"\x82\x00\x02")
    await _run_until_written(mux, bearer, 6)
    assert [s.payload for s in bearer.segments] == [b"\x82\x00\x01\x82\x00\x02"]


async def test_two_protocols_alternate_sdu_by_sdu(bearer) -> None:
    """prop_mux_starvation (Test/Mux.hs:1102-1250) with SDUSize 1280.

    Both replies are over 2 * sduSize bytes. processSingleWanton re-queues the
    rest at the back (Egress.hs:306-313), so the SDUs alternate 2, 3, 2, 3 ...
    """
    mux = Multiplexer(bearer, is_initiator=False, sdu_size=1280)
    ch2 = mux.add_protocol(2)
    ch3 = mux.add_protocol(3)
    await ch2.send(b"\xaa" * (3 * 1280 + 5))
    await ch3.send(b"\xbb" * (3 * 1280 + 7))
    await _run_until_written(mux, bearer, 6 * 1280 + 12)

    order = [(s.protocol_id, len(s.payload)) for s in bearer.segments]
    assert order == [
        (2, 1280),
        (3, 1280),
        (2, 1280),
        (3, 1280),
        (2, 1280),
        (3, 1280),
        (2, 5),
        (3, 7),
    ]


async def test_a_batch_stops_once_it_holds_batch_size_bytes(bearer) -> None:
    """BuildBatch (Egress.hs:276-286) on the socket bearer (12,288 / 131,072).

    Each SDU is 12,296 bytes with its header: ten hold 122,960 < 131,072, the
    eleventh reaches 135,256, so a batch is 11 SDUs. 1,000,000 bytes are 82
    SDUs (81 x 12,288 + 4,672): seven batches of 11, then one of 5.
    """
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(3)
    await ch.send(b"\x5a" * 1_000_000)
    await _run_until_written(mux, bearer, 1_000_000)
    assert [len(b) for b in bearer.batches] == [11] * 7 + [5]
    assert [len(s.payload) for s in bearer.segments] == [12_288] * 81 + [4_672]


async def test_a_batch_holds_at_most_100_sdus(bearer) -> None:
    """MaxSDUsPerBatch = 100 (Egress.hs:232-233, 278): 200 SDUs of 100 bytes."""
    mux = Multiplexer(bearer, is_initiator=False, sdu_size=100)
    ch = mux.add_protocol(3)
    await ch.send(b"\x11" * 20_000)
    await _run_until_written(mux, bearer, 20_000)
    assert [len(b) for b in bearer.batches] == [100, 100]


async def test_a_batch_takes_one_sdu_per_demand_in_queue_order(bearer) -> None:
    """BuildBatch serves the queue one SDU at a time (Egress.hs:270-286).

    Three demands queued in the order 2, 3, 8: one batch, one SDU each.
    """
    mux = Multiplexer(bearer, is_initiator=True)
    chans = [mux.add_protocol(n) for n in (2, 3, 8)]
    for i, ch in enumerate(chans):
        await ch.send(bytes([i]) * 10)
    await _run_until_written(mux, bearer, 30)
    assert [[s.protocol_id for s in b] for b in bearer.batches] == [[2, 3, 8]]


async def test_send_is_admitted_whole_while_the_buffer_is_under_the_soft_limit() -> None:
    """MuxChannel send (Mux.hs:884-895): admitted while held < 0x3ffff, whole."""
    ch = MiniProtocolChannel(protocol_id=3, is_initiator=False)
    await ch.send(b"\x00" * (EGRESS_SOFT_BUFFER_LIMIT - 1))
    # One byte under the limit: a 10-byte message still goes in, whole.
    await asyncio.wait_for(ch.send(b"\x01" * 10), 1)
    assert ch.egress_buffered == EGRESS_SOFT_BUFFER_LIMIT + 9


async def test_send_blocks_once_the_buffer_reaches_the_soft_limit(bearer) -> None:
    """The STM retry in send (Mux.hs:887-893) holds the sender at the limit.

    Before the repair send never blocked, so a sender could queue without
    bound. The blocked send completes once the muxer has taken bytes.
    """
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(3)
    await ch.send(b"\x00" * EGRESS_SOFT_BUFFER_LIMIT)
    blocked = asyncio.create_task(ch.send(b"\x01"))
    await asyncio.sleep(0.05)
    assert not blocked.done()

    task = asyncio.create_task(mux.run())
    try:
        await asyncio.wait_for(blocked, 2)
        await bearer.wait_for_bytes(EGRESS_SOFT_BUFFER_LIMIT + 1)
    finally:
        await mux.close()
        await asyncio.gather(task, return_exceptions=True)
    assert b"".join(s.payload for s in bearer.segments)[-1:] == b"\x01"


class _StalledBearer:
    """A bearer whose writes never complete: a peer that stopped reading.

    ``inject(None)`` is the peer closing the connection, which the demuxer
    sees as a ``ConnectionError`` (as the conftest ``RecordingBearer``).
    """

    def __init__(self) -> None:
        self.writing = asyncio.Event()
        self._reads: asyncio.Queue[None] = asyncio.Queue()

    def inject(self, item: None) -> None:
        self._reads.put_nowait(item)

    async def read_segment(self):
        await self._reads.get()
        raise ConnectionError("peer closed the connection")

    async def write_many(self, segments) -> None:
        self.writing.set()
        await asyncio.Event().wait()

    async def close(self) -> None:
        self._reads.put_nowait(None)


async def _blocked_send(ch: MiniProtocolChannel) -> asyncio.Task[None]:
    """Fill the channel's Wanton past the soft limit and block a second send.

    Twice the limit, as one message (admitted whole into the empty Wanton,
    Mux.hs:884-892), so one muxer batch of 131,072 bytes still leaves the
    Wanton at the limit and the second send stays blocked.
    """
    await ch.send(b"\x00" * (2 * EGRESS_SOFT_BUFFER_LIMIT))
    blocked = asyncio.create_task(ch.send(b"\x01" * EGRESS_SOFT_BUFFER_LIMIT))
    await asyncio.sleep(0.05)
    assert not blocked.done()
    return blocked


async def test_a_send_blocked_at_the_soft_limit_fails_when_the_peer_closes(bearer) -> None:
    """A send blocked in the retry never outlives the mux.

    Haskell runs every mini-protocol as a job of the mux's JobPool and cancels
    the outstanding jobs when the mux stops or fails (``withJobPool``,
    Mux.hs:280-290; the jobs are cancelled on shutdown or failure,
    Mux.hs:414-416). The ``retry`` in ``send`` (Mux.hs:887-893) runs inside
    the job, so it ends with it. vibe-node's callers own their tasks, so a
    closed channel wakes its blocked senders, which raise MuxClosedError.

    Before the repair the blocked send stayed pending after the mux ended,
    holding its task and the Wanton's bytes.
    """
    stalled = _StalledBearer()
    mux = Multiplexer(stalled, is_initiator=False)
    ch = mux.add_protocol(3)
    blocked = await _blocked_send(ch)
    run = asyncio.create_task(mux.run())
    # The muxer is stuck in its first write, as against a peer that stopped
    # reading; then the peer closes and run ends normally.
    await asyncio.wait_for(stalled.writing.wait(), 1)
    assert not blocked.done()
    stalled.inject(None)
    await asyncio.wait_for(run, 2)
    with pytest.raises(MuxClosedError):
        await asyncio.wait_for(blocked, 1)


async def test_a_send_blocked_at_the_soft_limit_fails_when_the_mux_closes(bearer) -> None:
    """Mux close (``stop``, Mux.hs:191-197) cancels the jobs, so the send ends."""
    mux = Multiplexer(bearer, is_initiator=False)
    ch = mux.add_protocol(3)
    blocked = await _blocked_send(ch)
    await mux.close()
    with pytest.raises(MuxClosedError):
        await asyncio.wait_for(blocked, 1)


async def test_a_send_blocked_at_the_soft_limit_fails_when_its_channel_closes() -> None:
    """Closing the channel alone wakes the blocked send, which then raises."""
    ch = MiniProtocolChannel(protocol_id=3, is_initiator=False)
    blocked = await _blocked_send(ch)
    ch.close()
    with pytest.raises(MuxClosedError):
        await asyncio.wait_for(blocked, 1)


async def test_an_empty_send_queues_an_empty_sdu(bearer) -> None:
    """An empty message to an empty Wanton still queues a demand.

    send writes the TLSRDemand whenever the buffer was empty (Mux.hs:887-892),
    and an empty message leaves it empty, so the next send queues a second
    demand for the same Wanton. The first demand takes both messages' bytes;
    the second finds the Wanton empty and processSingleWanton sends a
    zero-length SDU (Egress.hs:299-325), which a Haskell peer rejects as
    "short SDU" (Codec.hs:75-83). No Haskell codec produces an empty message;
    this pins the ported behaviour.
    """
    mux = Multiplexer(bearer, is_initiator=True)
    ch = mux.add_protocol(8)
    await ch.send(b"")
    await ch.send(b"\x81\x00")
    await _run_until_written(mux, bearer, 2)
    await asyncio.sleep(0)
    assert [s.payload for s in bearer.segments] == [b"\x81\x00", b""]


async def test_a_batch_on_a_socket_shares_one_timestamp() -> None:
    """WriteSocketMany stamps every SDU of a batch with one time (Socket.hs).

    It reads the monotonic clock once and sets that RemoteClockModel on each
    SDU it encodes (Bearer/Socket.hs, writeSocketMany).
    """
    a, b = socket.socketpair()
    ra, wa = await asyncio.open_connection(sock=a)
    rb, wb = await asyncio.open_connection(sock=b)
    mux = Multiplexer(Bearer(ra, wa), is_initiator=False)
    ch = mux.add_protocol(3)
    await ch.send(b"\x33" * (3 * SDU_SIZE))
    task = asyncio.create_task(mux.run())
    try:
        raw = await asyncio.wait_for(rb.readexactly(3 * (SDU_SIZE + SEGMENT_HEADER_SIZE)), 2)
    finally:
        await mux.close()
        await asyncio.gather(task, return_exceptions=True)
        wb.close()
    segs = []
    off = 0
    while off < len(raw):
        seg, used = decode_segment(raw[off:])
        segs.append(seg)
        off += used
    assert [len(s.payload) for s in segs] == [SDU_SIZE] * 3
    assert len({s.timestamp for s in segs}) == 1
