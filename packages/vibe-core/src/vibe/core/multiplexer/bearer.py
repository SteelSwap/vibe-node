"""Async TCP bearer — read/write mux segments over asyncio streams.

Wraps asyncio.StreamReader / asyncio.StreamWriter to transport Ouroboros
multiplexer segments (SDUs) over a TCP connection. Each segment is framed
with an 8-byte header followed by a variable-length payload, as defined in
the Ouroboros network spec, Section 1.1 "Wire Format".

Haskell reference (ouroboros-network f4bf3dd0,
vendor/ouroboros-network/network-mux/src/Network/Mux/):
    Bearer/Socket.hs ``socketAsBearer``: ``read`` decodes each header with
    ``decodeSDUHeader`` and throws its ``SDUDecodeError``; ``writeMany``
    (``writeSocketMany``) stamps every SDU of a batch with one timestamp,
    the low 32 bits of the monotonic clock in microseconds
    (``timestampMicrosecondsLow32Bits``, Time.hs:28-30), and sends them in one
    call.
    Codec.hs ``encodeSDU`` / ``decodeSDUHeader``.

Spec reference:
    Ouroboros network spec, Chapter 1 "Multiplexing mini-protocols",
    Section 1.1 "Wire Format", Table 1.1 (segment header layout).
"""

from __future__ import annotations

import asyncio
import time

from vibe.core.multiplexer.segment import (
    SEGMENT_HEADER_SIZE,
    MuxSegment,
    decode_sdu_header,
    encode_segment,
)


def timestamp_now() -> int:
    """The low 32 bits of the monotonic clock in microseconds.

    Haskell: ``timestampMicrosecondsLow32Bits`` (Time.hs:28-30) of
    ``getMonotonicTime``, taken once per write (Bearer/Socket.hs).
    """
    return int(time.monotonic() * 1_000_000) & 0xFFFFFFFF


class BearerError(Exception):
    """Base exception for bearer-level errors."""


class BearerClosedError(BearerError):
    """Raised when an operation is attempted on a closed bearer.

    Haskell reference: Network.Mux.Types.MuxBearerClosed
    """


class Bearer:
    """Async TCP bearer for Ouroboros multiplexer segments.

    Reads and writes framed mux segments over asyncio streams. Each segment
    consists of an 8-byte header (timestamp, mode|protocol_id, payload length)
    followed by the payload bytes.

    Haskell reference: Network.Mux.Bearer.Socket.socketAsBearer
    """

    __slots__ = ("_reader", "_writer", "_closed", "_transport_closed")

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self._reader = reader
        self._writer = writer
        self._closed = False
        self._transport_closed = False

    @property
    def is_closed(self) -> bool:
        """True if the bearer has been closed."""
        return self._closed

    async def read_segment(self) -> MuxSegment:
        """Read exactly one mux segment from the stream.

        Reads the 8-byte header, parses the payload length, then reads
        exactly that many payload bytes.

        Returns:
            The decoded MuxSegment.

        Raises:
            BearerClosedError: If the bearer is already closed.
            ConnectionError: On broken pipe or connection reset.
            asyncio.IncompleteReadError: On unexpected disconnect mid-read.
            SDUDecodeError: On a header that does not decode, a zero payload
                length included (``decodeSDUHeader``, Codec.hs:75-83).
        """
        if self._closed:
            raise BearerClosedError("bearer is closed")

        try:
            # Read exactly 8 header bytes.
            # StreamReader.readexactly raises IncompleteReadError if the
            # connection closes before delivering all requested bytes.
            header = await self._reader.readexactly(SEGMENT_HEADER_SIZE)
        except asyncio.IncompleteReadError as exc:
            self._closed = True
            if len(exc.partial) == 0:
                raise ConnectionError("connection closed by peer") from exc
            raise
        except (ConnectionError, OSError) as exc:
            self._closed = True
            raise ConnectionError(str(exc)) from exc

        # Parse header fields; a zero length is "short SDU" (Codec.hs:75-83).
        timestamp, protocol_id, is_initiator, payload_len = decode_sdu_header(header)

        # Read exact payload bytes.
        try:
            payload = await self._reader.readexactly(payload_len)
        except asyncio.IncompleteReadError:
            self._closed = True
            raise
        except (ConnectionError, OSError) as exc:
            self._closed = True
            raise ConnectionError(str(exc)) from exc

        return MuxSegment(
            timestamp=timestamp,
            protocol_id=protocol_id,
            is_initiator=is_initiator,
            payload=payload,
        )

    async def write_segment(self, segment: MuxSegment) -> None:
        """Encode and write a mux segment to the stream.

        Args:
            segment: The MuxSegment to send.

        Raises:
            BearerClosedError: If the bearer is already closed.
            ConnectionError: On broken pipe or connection reset.
            ValueError: If the segment fields are out of range (from encode_segment).
        """
        if self._closed:
            raise BearerClosedError("bearer is closed")

        wire = encode_segment(segment)

        try:
            self._writer.write(wire)
            # Drain immediately so the bytes reach the peer. The muxer
            # uses write_many() per batch; write_segment is for direct
            # callers (integration tests, raw protocol usage).
            await self._writer.drain()
        except (ConnectionError, OSError) as exc:
            self._closed = True
            raise ConnectionError(str(exc)) from exc

    async def write_many(self, segments: list[MuxSegment]) -> None:
        """Write a batch of SDUs in one call, all stamped with one timestamp.

        Haskell: ``writeSocketMany`` (Bearer/Socket.hs): one
        ``getMonotonicTime``, ``setTimestamp`` on every SDU, one ``sendMany``.
        The muxer calls this once per batch (Egress.hs:218).

        Raises:
            BearerClosedError: If the bearer is already closed.
            ConnectionError: On broken pipe or connection reset.
        """
        if self._closed:
            raise BearerClosedError("bearer is closed")
        ts = timestamp_now()
        wire = b"".join(
            encode_segment(MuxSegment(ts, s.protocol_id, s.is_initiator, s.payload))
            for s in segments
        )
        try:
            self._writer.write(wire)
            await self._writer.drain()
        except (ConnectionError, OSError) as exc:
            self._closed = True
            raise ConnectionError(str(exc)) from exc

    def buffer_segment(self, segment: MuxSegment) -> None:
        """Buffer a segment without flushing to the socket.

        Call flush() after buffering one or more segments to send them
        all in a single syscall. For direct callers; the muxer uses
        :meth:`write_many`.

        Raises:
            BearerClosedError: If the bearer is already closed.
        """
        if self._closed:
            raise BearerClosedError("bearer is closed")
        wire = encode_segment(segment)
        self._writer.write(wire)

    async def flush(self) -> None:
        """Flush all buffered writes to the socket.

        Raises:
            BearerClosedError: If the bearer is already closed.
            ConnectionError: On broken pipe or connection reset.
        """
        if self._closed:
            raise BearerClosedError("bearer is closed")
        try:
            await self._writer.drain()
        except (ConnectionError, OSError) as exc:
            self._closed = True
            raise ConnectionError(str(exc)) from exc

    async def close(self) -> None:
        """Close the underlying transport.

        Safe to call multiple times — subsequent calls are no-ops. A bearer
        that already failed (the peer closed, a reset) still closes its
        transport here: ``is_closed`` only means no more I/O, so the socket
        is released once, by the first ``close``.
        """
        self._closed = True
        if self._transport_closed:
            return
        self._transport_closed = True
        try:
            self._writer.close()
            await self._writer.wait_closed()
        except ConnectionError, OSError:
            # Already broken — nothing to do.
            pass


async def connect(host: str, port: int) -> Bearer:
    """Open a TCP connection and return a Bearer.

    Args:
        host: Hostname or IP address.
        port: TCP port number.

    Returns:
        A connected Bearer ready for segment I/O.

    Raises:
        ConnectionError: If the TCP connection cannot be established.
        OSError: On DNS or network-level failures.
    """
    reader, writer = await asyncio.open_connection(host, port)
    return Bearer(reader, writer)
