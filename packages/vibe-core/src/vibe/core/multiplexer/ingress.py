"""Mux ingress: byte-counted queues and the demuxer's dispatch.

Port of ``Network.Mux.Ingress.demuxer`` (ouroboros-network f4bf3dd0,
vendor/ouroboros-network/network-mux/src/Network/Mux/Ingress.hs:102-170), of
the ingress queue (``IngressQueueState``, ``queueIngress``,
``takeIngressQueue``, ``dropIngressQueue``; src/Network/Mux/Types.hs:229-408)
and of the mini-protocol status and start mode the demuxer checks
(``MiniProtocolStatus``, Types.hs:429-439; ``StartOnDemandOrEagerly``,
Types.hs:185-207).

For every SDU the demuxer looks up the mini-protocol by number and by the
*flipped* direction (the peer's initiator talks to our responder), then:

1. no such number: :class:`~vibe.core.multiplexer.errors.UnknownMiniProtocol`;
2. the number but not that direction: ``InitiatorOnly``;
3. started eagerly and neither running nor killed: ``UnexpectedIngress``;
4. killed: the bytes are discarded, but counted as received;
5. if ``length + 8 + len(payload)`` is within ``maximumIngressQueue``: queued;
6. otherwise: ``IngressQueueOverRun``.

The errors end the demuxer, which fails the whole mux (Mux.hs:637-660).
"""

from __future__ import annotations

import asyncio
import enum
from collections import deque
from collections.abc import Mapping
from typing import TYPE_CHECKING, Protocol

from vibe.core.multiplexer.errors import (
    IngressQueueOverRun,
    InitiatorOnly,
    UnexpectedIngress,
    UnknownMiniProtocol,
)
from vibe.core.multiplexer.segment import SEGMENT_HEADER_SIZE, MuxSegment

if TYPE_CHECKING:
    from vibe.core.multiplexer.mux import MiniProtocolChannel

__all__ = [
    "IngressQueue",
    "MiniProtocolStatus",
    "StartMode",
    "demuxer",
    "dispatch_sdu",
]


class StartMode(enum.Enum):
    """How a mini-protocol is started.

    Haskell: ``StartOnDemandOrEagerly`` (Types.hs:185-207). ``EAGERLY`` is for
    the side that sends the first message: ingress while it is not running is
    ``UnexpectedIngress``. ``ON_DEMAND`` and ``ON_DEMAND_ANY`` queue it (up to
    the limit) until the mini-protocol runs.
    """

    EAGERLY = "StartEagerly"
    ON_DEMAND = "StartOnDemand"
    ON_DEMAND_ANY = "StartOnDemandAny"


class MiniProtocolStatus(enum.Enum):
    """Haskell: ``MiniProtocolStatus`` (Types.hs:429-439)."""

    IDLE = "StatusIdle"
    START_ON_DEMAND = "StatusStartOnDemand"
    RUNNING = "StatusRunning"
    START_ON_DEMAND_ANY = "StatusStartOnDemandAny"
    KILLED = "StatusKilled"


class IngressQueue:
    """One mini-protocol direction's ingress queue.

    Haskell: ``IngressQueueState`` (Types.hs:229-259). ``length`` is
    ``iqLength``, the bytes queued since the last read, each SDU's 8-byte
    header included; ``received`` is ``iqReceived``, every byte read for the
    mini-protocol since the mux started, headers included, discarded bytes
    too.

    Haskell's ``recv`` takes the whole queue in one read
    (``takeIngressQueue``, Types.hs:376-388) and the driver keeps what it does
    not decode yet. Here :meth:`take` moves the whole queue out of the count
    in the same way, but hands the payloads back one SDU per read from a
    staging list, so bytes a mini-protocol run did not reach stay with the
    channel for its next run. The count, and so the limit, is Haskell's.
    """

    __slots__ = ("length", "received", "_queued", "_staged", "_ready")

    def __init__(self) -> None:
        self.length = 0
        self.received = 0
        self._queued: deque[bytes] = deque()
        self._staged: deque[bytes] = deque()
        self._ready = asyncio.Event()

    def __bool__(self) -> bool:
        return bool(self._queued or self._staged)

    def queue(self, payload: bytes, new_length: int) -> None:
        """``queueIngress`` with the demuxer's ``iqLength`` update (Ingress.hs:157-159)."""
        self._queued.append(payload)
        self.length = new_length
        self._ready.set()

    def take(self) -> bytes | None:
        """The next payload, taking the whole queue first if nothing is staged.

        ``takeIngressQueue`` (Types.hs:376-388): ``iqLength`` drops to 0 and
        ``iqReceived`` is kept. ``None`` if nothing is queued.
        """
        if not self._staged:
            if not self._queued:
                return None
            self._staged, self._queued = self._queued, deque()
            self.length = 0
        payload = self._staged.popleft()
        if not self:
            self._ready.clear()
        return payload

    def push_back(self, trailing: bytes | None) -> None:
        """``pushBackIngressQueue`` (Types.hs:400-405): unread bytes go back to the front.

        Haskell's ``recv`` takes the whole queue, so everything a finished run
        took and did not use is in its remainder, which the mini-protocol job
        pushes back (Mux.hs:390-393): ``iqLength`` grows by the bytes, with no
        SDU header, and they come out before anything queued since. Here a
        run's unused bytes are the driver's ``trailing`` and the staged
        payloads it did not read, so both go back, in that order, in front of
        the queue and into ``length``. The next :meth:`take` takes them out of
        the count with the rest of the queue, as ``takeIngressQueue`` does.
        ``received`` is unchanged: these bytes were counted when they arrived.
        """
        back: list[bytes] = []
        if trailing:
            back.append(bytes(trailing))
        back.extend(self._staged)
        self._staged.clear()
        if not back:
            return
        self.length += sum(len(b) for b in back)
        self._queued.extendleft(reversed(back))
        self._ready.set()

    def drop(self) -> None:
        """``dropIngressQueue`` (Types.hs:390-396): empty it, keep ``received``."""
        self._queued.clear()
        self._staged.clear()
        self.length = 0
        self._ready.clear()

    async def wait(self) -> None:
        """Wait until there is something to take (``check (iqLength /= 0)``)."""
        await self._ready.wait()

    def wake(self) -> None:
        """Wake a waiting reader (the channel is shutting down)."""
        self._ready.set()


def dispatch_sdu(
    channels: Mapping[tuple[int, bool], MiniProtocolChannel], segment: MuxSegment
) -> None:
    """The body of ``demuxer``'s loop for one SDU (Ingress.hs:126-161).

    ``channels`` is keyed by ``(num, is_initiator)`` in the local direction;
    the lookup flips the SDU's wire direction (``flipMiniProtocolDir``,
    Ingress.hs:31-33, 127-129). Raises the mux error that ends the demuxer.
    """
    num = segment.protocol_id
    local_initiator = not segment.is_initiator
    channel = channels.get((num, local_initiator))
    if channel is None:
        # lookupMiniProtocol: Nothing for an unused number, MiniProtocolDirUnused
        # for an unused direction of a used one (Ingress.hs:163-170, 197-205).
        if (num, segment.is_initiator) in channels:
            raise InitiatorOnly(num)
        raise UnknownMiniProtocol(num)

    status = channel.status
    if channel.start_mode is StartMode.EAGERLY and status not in (
        MiniProtocolStatus.RUNNING,
        MiniProtocolStatus.KILLED,
    ):
        raise UnexpectedIngress(num, local_initiator)

    q = channel.ingress
    blob_len = len(segment.payload)
    new_length = q.length + SEGMENT_HEADER_SIZE + blob_len
    q.received += SEGMENT_HEADER_SIZE + blob_len
    if status is MiniProtocolStatus.KILLED:
        return
    limit = channel.max_ingress_size
    if limit <= 0 or new_length <= limit:
        q.queue(segment.payload, new_length)
        return
    # The write that would have counted the SDU aborts with the throw
    # (Test/Mux.hs:1394-1397): the overrun SDU is not counted as received.
    q.received -= SEGMENT_HEADER_SIZE + blob_len
    raise IngressQueueOverRun(num, segment.is_initiator)


class _SegmentReader(Protocol):
    async def read_segment(self) -> MuxSegment: ...


async def demuxer(
    channels: Mapping[tuple[int, bool], MiniProtocolChannel], bearer: _SegmentReader
) -> None:
    """``demuxer`` (Ingress.hs:102-161): read SDUs and dispatch them forever.

    Mux errors and bearer errors propagate to the caller, which ends the mux.
    """
    while True:
        segment = await bearer.read_segment()
        dispatch_sdu(channels, segment)
