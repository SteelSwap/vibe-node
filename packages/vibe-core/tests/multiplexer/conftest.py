"""Shared fixtures for the multiplexer tests.

``RecordingBearer`` stands in for ``Network.Mux.Types.Bearer``: ``read`` hands
out SDUs injected by the test (``None`` is the peer closing the connection,
which the socket bearer reports as ``BearerClosed``), and ``writeMany`` records
each batch the muxer hands it, so a test sees the SDUs and their grouping into
batches exactly as the bearer would (ouroboros-network f4bf3dd0,
network-mux/src/Network/Mux/Types.hs, ``Bearer``; Bearer/Socket.hs,
``writeSocketMany``).
"""

from __future__ import annotations

import asyncio

import pytest

from vibe.core.multiplexer.bearer import BearerClosedError
from vibe.core.multiplexer.segment import MuxSegment


class RecordingBearer:
    """In-memory bearer: injected reads, recorded batches of writes."""

    def __init__(self) -> None:
        self.batches: list[list[MuxSegment]] = []
        self._reads: asyncio.Queue[MuxSegment | None] = asyncio.Queue()
        self.closed = False
        self._wrote = asyncio.Event()

    @property
    def is_closed(self) -> bool:
        return self.closed

    @property
    def segments(self) -> list[MuxSegment]:
        """Every SDU written, in order, across batches."""
        return [s for batch in self.batches for s in batch]

    def inject(self, segment: MuxSegment | None) -> None:
        """Queue an SDU from the peer; ``None`` closes the connection."""
        self._reads.put_nowait(segment)

    async def read_segment(self) -> MuxSegment:
        if self.closed:
            raise BearerClosedError("recording bearer closed")
        item = await self._reads.get()
        if item is None:
            self.closed = True
            raise ConnectionError("peer closed the connection")
        return item

    async def write_many(self, segments: list[MuxSegment]) -> None:
        if self.closed:
            raise BearerClosedError("recording bearer closed")
        self.batches.append(list(segments))
        self._wrote.set()

    async def wait_for_bytes(self, n: int, timeout: float = 2.0) -> None:
        """Wait until at least ``n`` payload bytes have been written."""

        async def _wait() -> None:
            while sum(len(s.payload) for s in self.segments) < n:
                self._wrote.clear()
                await self._wrote.wait()

        await asyncio.wait_for(_wait(), timeout)

    async def close(self) -> None:
        self.closed = True
        self._reads.put_nowait(None)


def sdu(num: int, payload: bytes, *, from_initiator: bool) -> MuxSegment:
    """An SDU as the peer sends it: ``from_initiator`` is its wire direction."""
    return MuxSegment(timestamp=0, protocol_id=num, is_initiator=from_initiator, payload=payload)


@pytest.fixture
def bearer() -> RecordingBearer:
    return RecordingBearer()


@pytest.fixture
def make_sdu():
    return sdu
