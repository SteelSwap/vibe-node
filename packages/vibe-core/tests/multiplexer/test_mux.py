"""Tests for dual-channel (bidirectional) multiplexer support.

Validates that the mux supports both initiator and responder channels
per protocol_id, matching Haskell's (MiniProtocolNum, MiniProtocolDir) keying.

Haskell reference:
    Network.Mux.Types — MuxMode InitiatorResponderMode keys by (num, dir).
    Network.Mux.demux — flips direction on receive: remote initiator → local responder.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable

import pytest

from vibe.core.multiplexer.bearer import BearerClosedError
from vibe.core.multiplexer.mux import (
    MiniProtocolChannel,
    Multiplexer,
    MuxClosedError,
)
from vibe.core.multiplexer.segment import MuxSegment

#: The most event-loop turns ``settle`` waits. The waits here run on in-memory
#: queues with no timer, so they finish in a fixed number of turns however
#: loaded the machine is, where a wall-clock deadline fails when the process is
#: held off (M7.7.2b; the rationale is ``SETTLE_TURNS`` in tests/unit/test_mux.py).
SETTLE_TURNS = 100


async def settle[T](aw: Awaitable[T], turns: int = SETTLE_TURNS) -> T:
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
# MockBearer — in-memory bearer for unit tests
# ---------------------------------------------------------------------------


class MockBearer:
    """In-memory bearer that records written segments and feeds reads from a queue.

    Implements the same interface as Bearer (write_segment, read_segment, close)
    without needing real TCP sockets.
    """

    def __init__(self) -> None:
        self.written_segments: list[MuxSegment] = []
        self._read_queue: asyncio.Queue[MuxSegment | None] = asyncio.Queue()
        self._closed = False

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def write_segment(self, segment: MuxSegment) -> None:
        if self._closed:
            raise BearerClosedError("mock bearer closed")
        self.written_segments.append(segment)

    async def read_segment(self) -> MuxSegment:
        if self._closed:
            raise BearerClosedError("mock bearer closed")
        item = await self._read_queue.get()
        if item is None:
            self._closed = True
            raise BearerClosedError("mock bearer closed")
        return item

    def feed_segment(self, segment: MuxSegment) -> None:
        """Enqueue a segment for the receiver to read."""
        self._read_queue.put_nowait(segment)

    async def close(self) -> None:
        self._closed = True
        # Unblock any pending read_segment
        try:
            self._read_queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    def buffer_segment(self, segment: MuxSegment) -> None:
        self.written_segments.append(segment)

    async def write_many(self, segments: list[MuxSegment]) -> None:
        for segment in segments:
            self.buffer_segment(segment)
        await self.flush()

    async def flush(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Tests: add_protocol_pair
# ---------------------------------------------------------------------------


class TestAddProtocolPair:
    """Tests for the new add_protocol_pair() method."""

    def test_returns_two_channels_with_correct_directions(self) -> None:
        """add_protocol_pair returns (initiator_channel, responder_channel)."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]

        init_ch, resp_ch = mux.add_protocol_pair(protocol_id=2)

        assert isinstance(init_ch, MiniProtocolChannel)
        assert isinstance(resp_ch, MiniProtocolChannel)
        assert init_ch.protocol_id == 2
        assert resp_ch.protocol_id == 2
        assert init_ch.is_initiator is True
        assert resp_ch.is_initiator is False

    def test_channels_keyed_by_tuple(self) -> None:
        """Both channels should be registered under (protocol_id, direction) keys."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]

        mux.add_protocol_pair(protocol_id=5)

        assert (5, True) in mux._channels
        assert (5, False) in mux._channels

    def test_duplicate_raises_value_error(self) -> None:
        """Registering the same protocol_id pair twice raises ValueError."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]

        mux.add_protocol_pair(protocol_id=3)

        with pytest.raises(ValueError, match="already registered"):
            mux.add_protocol_pair(protocol_id=3)

    def test_max_ingress_size_applied(self) -> None:
        """max_ingress_size is applied to both channels."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]

        init_ch, resp_ch = mux.add_protocol_pair(protocol_id=7, max_ingress_size=10)

        assert init_ch.max_ingress_size == 10
        assert resp_ch.max_ingress_size == 10

    def test_on_closed_mux_raises(self) -> None:
        """add_protocol_pair on a closed mux raises MuxClosedError."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]
        mux._closed = True

        with pytest.raises(MuxClosedError):
            mux.add_protocol_pair(protocol_id=1)


# ---------------------------------------------------------------------------
# Tests: add_protocol backward compat
# ---------------------------------------------------------------------------


class TestAddProtocolBackwardCompat:
    """Tests that the original add_protocol still works, keying by direction."""

    def test_initiator_mux_keys_by_true(self) -> None:
        """On an initiator mux, add_protocol keys by (pid, True)."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]

        ch = mux.add_protocol(protocol_id=4)

        assert (4, True) in mux._channels
        assert ch.is_initiator is True

    def test_responder_mux_keys_by_false(self) -> None:
        """On a responder mux, add_protocol keys by (pid, False)."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=False)  # type: ignore[arg-type]

        ch = mux.add_protocol(protocol_id=4)

        assert (4, False) in mux._channels
        assert ch.is_initiator is False

    def test_duplicate_single_direction_raises(self) -> None:
        """Registering same protocol+direction twice raises ValueError."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]

        mux.add_protocol(protocol_id=4)

        with pytest.raises(ValueError, match="already registered"):
            mux.add_protocol(protocol_id=4)


# ---------------------------------------------------------------------------
# Tests: sender uses per-channel is_initiator for direction bit
# ---------------------------------------------------------------------------


class TestSenderDirectionBit:
    """Sender must use channel.is_initiator, not mux._is_initiator, for segments.

    Haskell: each TLSRDemand carries the channel's own MiniProtocolDir
    (Egress.hs:129-130, 316-322), encoded as bit 15 (Codec.hs:51-53).
    """

    @pytest.mark.asyncio
    async def test_sender_uses_channel_direction(self) -> None:
        """When sending, the segment's is_initiator matches the channel, not the mux."""
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]

        init_ch, resp_ch = mux.add_protocol_pair(protocol_id=2)
        await init_ch.send(b"from-initiator")
        await resp_ch.send(b"from-responder")

        run_task = asyncio.create_task(mux.run())
        await asyncio.sleep(0.05)
        await mux.close()
        await asyncio.gather(run_task, return_exceptions=True)

        init_seg = [s for s in bearer.written_segments if s.payload == b"from-initiator"]
        resp_seg = [s for s in bearer.written_segments if s.payload == b"from-responder"]

        assert len(init_seg) == 1
        assert init_seg[0].is_initiator is True
        assert init_seg[0].protocol_id == 2

        assert len(resp_seg) == 1
        assert resp_seg[0].is_initiator is False
        assert resp_seg[0].protocol_id == 2


# ---------------------------------------------------------------------------
# Tests: receiver flips direction when routing
# ---------------------------------------------------------------------------


class TestReceiverDirectionFlip:
    """Receiver must flip direction: remote's initiator → local's responder.

    Haskell: flipMiniProtocolDir in the demuxer's lookup (Ingress.hs:31-33, 126-129).
    """

    @pytest.mark.parametrize(
        ("remote_initiator", "payload"),
        [(True, b"hello-from-remote-init"), (False, b"hello-from-remote-resp")],
    )
    @pytest.mark.asyncio
    async def test_receiver_routes_to_flipped_direction(
        self, remote_initiator: bool, payload: bytes
    ) -> None:
        bearer = MockBearer()
        mux = Multiplexer(bearer, is_initiator=True)  # type: ignore[arg-type]
        init_ch, resp_ch = mux.add_protocol_pair(protocol_id=2)
        bearer.feed_segment(
            MuxSegment(timestamp=0, protocol_id=2, is_initiator=remote_initiator, payload=payload)
        )
        bearer.feed_segment(None)  # type: ignore[arg-type]
        await settle(mux.run())

        target, other = (resp_ch, init_ch) if remote_initiator else (init_ch, resp_ch)
        assert await target.recv() == payload
        assert not other.ingress
