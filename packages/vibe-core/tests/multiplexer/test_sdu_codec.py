"""SDU header codec: Haskell's wire format, and its rejection of short SDUs.

``prop_sdu_codec`` (ouroboros-network f4bf3dd0,
vendor/ouroboros-network/network-mux/test/Test/Mux.hs:1278-1335) checks
``encodeSDU`` byte for byte against a reference ``Bin.runPut`` encoder
(``putWord32be ts; putWord16be (num | 0x8000 for ResponderDir); putWord16be
len``) over boundary timestamps, numbers and lengths, and that the decoder
rejects every truncated header and every zero-length SDU with
``SDUDecodeError`` (``decodeSDUHeader``, src/Network/Mux/Codec.hs:70-99:
"not enough bytes" and "short SDU"). The socket bearer decodes each header the
same way, so a zero-length SDU on the wire fails the mux
(Bearer/Socket.hs readSocket, ``Left e -> throwIO e``).
"""

from __future__ import annotations

import asyncio
import struct

import pytest

from vibe.core.multiplexer import Bearer, SDUDecodeError
from vibe.core.multiplexer.segment import (
    SEGMENT_HEADER_SIZE,
    MuxSegment,
    decode_segment,
    encode_segment,
)

pytestmark = pytest.mark.unit

_TIMESTAMPS = [0, 1, 0x7FFFFFFF, 0xFFFFFFFF]
_NUMS = [0, 2, 0x7FFF]
_LENGTHS = [1, 2, 12_288, 0xFFFF]


def _reference(ts: int, num: int, initiator: bool, length: int) -> bytes:
    """The reference encoder ``refPut`` (Test/Mux.hs:1330-1335)."""
    word = num if initiator else num | 0x8000
    return struct.pack(">IHH", ts, word, length) + b"\xa5" * length


@pytest.mark.parametrize("ts", _TIMESTAMPS)
@pytest.mark.parametrize("num", _NUMS)
@pytest.mark.parametrize("initiator", [True, False], ids=["InitiatorDir", "ResponderDir"])
@pytest.mark.parametrize("length", _LENGTHS)
def test_encode_matches_the_haskell_reference_encoder(
    ts: int, num: int, initiator: bool, length: int
) -> None:
    seg = MuxSegment(ts, num, initiator, b"\xa5" * length)
    wire = encode_segment(seg)
    assert wire == _reference(ts, num, initiator, length)
    decoded, used = decode_segment(wire)
    assert used == SEGMENT_HEADER_SIZE + length
    assert decoded == seg


@pytest.mark.parametrize("k", range(SEGMENT_HEADER_SIZE))
def test_a_truncated_header_is_an_sdu_decode_error(k: int) -> None:
    """decodeSDUHeader: fewer than msHeaderLength bytes (Codec.hs:73-74)."""
    wire = _reference(7, 2, True, 3)
    with pytest.raises(SDUDecodeError):
        decode_segment(wire[:k])


@pytest.mark.parametrize("initiator", [True, False])
def test_a_zero_length_sdu_is_an_sdu_decode_error(initiator: bool) -> None:
    """decodeSDUHeader: mhLength 0 is "short SDU" (Codec.hs:75-83)."""
    with pytest.raises(SDUDecodeError, match="short SDU"):
        decode_segment(_reference(0, 2, initiator, 0))


async def test_the_bearer_rejects_a_zero_length_sdu() -> None:
    """The socket bearer throws the decode error (Bearer/Socket.hs readSocket)."""
    reader = asyncio.StreamReader()
    reader.feed_data(_reference(0, 2, True, 0) + _reference(0, 2, True, 1))
    bearer = Bearer(reader, _NullWriter())  # type: ignore[arg-type]
    with pytest.raises(SDUDecodeError):
        await bearer.read_segment()


class _NullWriter:
    def write(self, data: bytes) -> None:
        pass

    async def drain(self) -> None:
        pass

    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass
