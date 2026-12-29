"""Mux egress: one shared queue of demands, chopped into SDUs and batched.

Port of ``Network.Mux.Egress`` (ouroboros-network f4bf3dd0,
vendor/ouroboros-network/network-mux/src/Network/Mux/Egress.hs) and of the
``send`` half of ``muxChannel`` (src/Network/Mux.hs:847-900).

* Each channel owns one :class:`Wanton`, the bytes it has sent that the muxer
  has not yet taken (``newtype Wanton``, Egress.hs:132-135).
* ``send`` appends a whole message to the Wanton while it holds fewer than
  :data:`EGRESS_SOFT_BUFFER_LIMIT` bytes, else waits, and queues a demand only
  when the Wanton was empty (Mux.hs:871-900). So the queue holds at most one
  demand per mini-protocol and direction, and every queued Wanton is
  non-empty unless an empty message was sent.
* The muxer takes the demand at the head of the queue, cuts at most
  ``sdu_size`` bytes off its Wanton and, if any are left, puts the demand
  back at the tail (``processSingleWanton``, Egress.hs:292-325). Every other
  demand gets an SDU before this one gets another: the round-robin.
* It keeps taking demands without waiting until the batch holds
  :data:`MAX_SDUS_PER_BATCH` SDUs or ``batch_size`` bytes, headers included,
  writes the batch with one bearer call, and, if the queue is empty, sleeps
  out the rest of ``egress_interval`` (``muxer`` and ``buildBatch``,
  Egress.hs:177-286).

The muxer's per-protocol byte counters (``ByteSlots``, Egress.hs:154-268) are
not ported: vibe-node has no mux counters tracer.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import NamedTuple, Protocol

from vibe.core.multiplexer.errors import MuxClosedError
from vibe.core.multiplexer.segment import SEGMENT_HEADER_SIZE, MuxSegment

__all__ = [
    "BATCH_SIZE",
    "EGRESS_SOFT_BUFFER_LIMIT",
    "MAX_SDUS_PER_BATCH",
    "SDU_SIZE",
    "EgressDemand",
    "EgressQueue",
    "Wanton",
    "build_batch",
    "channel_send",
    "muxer",
    "process_single_wanton",
]

#: ``SDUSize 12_288`` of ``makeSocketBearer`` (Bearer.hs:79-87), the bearer of
#: both node-to-node (TCP) and node-to-client (Unix socket; ``makeLocalBearer``,
#: ouroboros-network framework Snocket.hs:455-456) connections.
SDU_SIZE: int = 12_288

#: The socket bearer's ``batchSize`` (Bearer.hs:87): bytes, headers included.
BATCH_SIZE: int = 131_072

#: ``egressSoftBufferLimit = 0x3ffff`` (Egress.hs:137-151).
EGRESS_SOFT_BUFFER_LIMIT: int = 0x3FFFF

#: ``maxSDUsPerBatch = 100`` (Egress.hs:232-233).
MAX_SDUS_PER_BATCH: int = 100


class Wanton:
    """The bytes a channel has sent that the muxer has not taken yet.

    Haskell: ``newtype Wanton m = Wanton { want :: StrictTVar m BL.ByteString }``
    (Egress.hs:132-135). Held as a ``bytearray`` with a read offset, so taking
    an SDU does not move the rest; the taken prefix is dropped once it is
    half the buffer.

    :meth:`close` stands in for the mux cancelling the job that is blocked in
    ``send``: Haskell runs every mini-protocol as a job of the mux's JobPool
    and shuts the outstanding jobs down when the mux stops or fails
    (``withJobPool``, Mux.hs:280-290), so a ``send`` waiting in its ``retry``
    never outlives the mux. A run of the mux's own job pool
    (:meth:`~vibe.core.multiplexer.mux.MiniProtocolChannel.run_mini_protocol`,
    since M7.7.4d) is cancelled before the channels close; for a caller that
    still runs a mini-protocol in a task of its own, the closed Wanton wakes
    its waiters and they raise.
    """

    __slots__ = ("_buf", "_off", "_space", "_closed")

    def __init__(self) -> None:
        self._buf = bytearray()
        self._off = 0
        self._space = asyncio.Event()
        self._space.set()
        self._closed = False

    def __len__(self) -> int:
        return len(self._buf) - self._off

    def append(self, data: bytes) -> None:
        """``writeTVar w (BL.append buf encoding)`` (Mux.hs:890)."""
        self._buf += data

    def take(self, n: int) -> bytes:
        """``BL.splitAt n``, keeping the rest (Egress.hs:303-312)."""
        end = self._off + n
        frag = bytes(self._buf[self._off : end])
        if end >= len(self._buf):
            self._buf.clear()
            self._off = 0
        else:
            self._off = end
            if self._off > len(self._buf) // 2:
                del self._buf[: self._off]
                self._off = 0
        if len(self) < EGRESS_SOFT_BUFFER_LIMIT:
            self._space.set()
        return frag

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        """Wake every send waiting for space; they raise :class:`MuxClosedError`.

        Haskell: the job cancellation that ends a ``send`` blocked in its
        ``retry`` when the mux stops or fails (Mux.hs:280-290). The bytes
        stay; nothing serves them any more.
        """
        self._closed = True
        self._space.set()

    async def wait_for_space(self) -> None:
        """Block while the Wanton holds :data:`EGRESS_SOFT_BUFFER_LIMIT` or more.

        Haskell: the ``retry`` in ``send`` (Mux.hs:887-893), which reruns the
        transaction once the muxer has changed the Wanton.

        Raises:
            MuxClosedError: If the Wanton is closed, before or while waiting.
        """
        while True:
            if self._closed:
                raise MuxClosedError("the mux was shut down while the send waited")
            if len(self) < EGRESS_SOFT_BUFFER_LIMIT:
                return
            self._space.clear()
            await self._space.wait()


class EgressDemand(NamedTuple):
    """``TLSRDemand !MiniProtocolNum !MiniProtocolDir !(Wanton m)`` (Egress.hs:129-130)."""

    num: int
    is_initiator: bool
    wanton: Wanton


class EgressQueue:
    """The mux's single FIFO of demands (``type EgressQueue``, Egress.hs:122).

    Haskell bounds it at 100 (``newTBQueue 100``, Mux.hs:270); with at most one
    demand per mini-protocol and direction it never fills, so this queue is
    unbounded.
    """

    __slots__ = ("_items", "_nonempty")

    def __init__(self) -> None:
        self._items: deque[EgressDemand] = deque()
        self._nonempty = asyncio.Event()

    def __len__(self) -> int:
        return len(self._items)

    def empty(self) -> bool:
        """``isEmptyTBQueue`` (Egress.hs:226)."""
        return not self._items

    def put(self, demand: EgressDemand) -> None:
        """``writeTBQueue``."""
        self._items.append(demand)
        self._nonempty.set()

    def try_get(self) -> EgressDemand | None:
        """``tryReadTBQueue`` (Egress.hs:281)."""
        if not self._items:
            return None
        demand = self._items.popleft()
        if not self._items:
            self._nonempty.clear()
        return demand

    async def get(self) -> EgressDemand:
        """``readTBQueue`` (Egress.hs:213)."""
        while not self._items:
            await self._nonempty.wait()
        demand = self._items.popleft()
        if not self._items:
            self._nonempty.clear()
        return demand


async def channel_send(
    queue: EgressQueue, wanton: Wanton, num: int, is_initiator: bool, data: bytes
) -> None:
    """``send`` of ``muxChannel`` (Mux.hs:871-900).

    Waits while the Wanton holds :data:`EGRESS_SOFT_BUFFER_LIMIT` bytes or
    more, then appends the whole message, and queues a demand if the Wanton
    was empty. The message itself is not bounded: one under the limit is
    admitted whole, so a channel may hold up to about twice the limit.

    Raises:
        MuxClosedError: If the Wanton is closed (the mux has ended) before
            the message is admitted.
    """
    await wanton.wait_for_space()
    was_empty = len(wanton) == 0
    wanton.append(data)
    if was_empty:
        queue.put(EgressDemand(num, is_initiator, wanton))


def process_single_wanton(queue: EgressQueue, sdu_size: int, demand: EgressDemand) -> MuxSegment:
    """``processSingleWanton`` (Egress.hs:288-325).

    Takes at most ``sdu_size`` bytes from the demand's Wanton; if bytes are
    left, puts the demand back at the tail of the queue in the same step, so
    the mini-protocol's bytes keep their order and every other demand is
    served first. The SDU's timestamp is 0: the bearer sets it as it writes
    (``mhTimestamp = RemoteClockModel 0``, Egress.hs:318).
    """
    frag = demand.wanton.take(sdu_size)
    if len(demand.wanton) > 0:
        queue.put(demand)
    return MuxSegment(
        timestamp=0,
        protocol_id=demand.num,
        is_initiator=demand.is_initiator,
        payload=frag,
    )


def _sdu_length(sdu: MuxSegment) -> int:
    """``sduLength``: header plus payload (Egress.hs:235-236)."""
    return SEGMENT_HEADER_SIZE + len(sdu.payload)


def build_batch(
    queue: EgressQueue, sdu_size: int, batch_size: int, first: MuxSegment
) -> list[MuxSegment]:
    """``buildBatch`` (Egress.hs:270-286).

    Adds one SDU per queued demand, without waiting, while the batch holds
    fewer than :data:`MAX_SDUS_PER_BATCH` SDUs and fewer than ``batch_size``
    bytes. The SDU that reaches ``batch_size`` stays in the batch.
    """
    sdus = [first]
    length = _sdu_length(first)
    while len(sdus) < MAX_SDUS_PER_BATCH and length < batch_size:
        demand = queue.try_get()
        if demand is None:
            break
        sdu = process_single_wanton(queue, sdu_size, demand)
        sdus.append(sdu)
        length += _sdu_length(sdu)
    return sdus


class _BatchWriter(Protocol):
    async def write_many(self, segments: list[MuxSegment]) -> None: ...


async def muxer(
    queue: EgressQueue,
    bearer: _BatchWriter,
    *,
    sdu_size: int = SDU_SIZE,
    batch_size: int = BATCH_SIZE,
    egress_interval: float = 0.0,
) -> None:
    """``muxer`` (Egress.hs:177-230): serve the egress queue forever.

    Each round takes the head demand (waiting if there is none), builds a
    batch, and hands it to the bearer in one ``write_many``
    (``writeMany``). If the queue is then empty it sleeps out what is left of
    ``egress_interval`` since the round started; the socket bearer's default
    is 0 (``makeSocketBearer``, Bearer.hs:76-77; ``defaultEgressPollInterval``,
    ouroboros-network Diffusion/Configuration.hs:115-116). Bearer errors
    propagate to the caller.
    """
    while True:
        start = time.monotonic()
        demand = await queue.get()
        sdu = process_single_wanton(queue, sdu_size, demand)
        sdus = build_batch(queue, sdu_size, batch_size, sdu)
        await bearer.write_many(sdus)
        if queue.empty() and egress_interval > 0:
            delay = egress_interval - (time.monotonic() - start)
            if delay > 0:
                await asyncio.sleep(delay)
