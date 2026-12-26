"""The node-to-node block-fetch codec (m7.7.7c): Haskell's ``codecBlockFetch``.

Every expectation is Haskell's:

* the bytes of each message are ``encode`` (ouroboros-network f4bf3dd0,
  ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:93-105``,
  cited as ``Codec.hs``);
* the ``MsgBlock`` payloads are the ``SerialisedBlock_*`` goldens of
  ``CardanoNodeToNodeVersion2`` (``tag24(raw block)``, the bytes consensus's
  ``encodeNodeToNode`` writes for ``cBlockFetchCodecSerialised``);
* which ``(state, key, len)`` decode and which fail is ``decode stok``
  (Codec.hs:111-138), with Haskell's ``fmterr`` text (Codec.hs:139-145);
* the codec properties are ``prop_codec_BlockFetchSerialised``, its 2- and
  3-splits and ``prop_codec_valid_cbor`` (ouroboros-network
  ``protocols/tests-lib/Ouroboros/Network/Protocol/BlockFetch/Test.hs:74-87``),
  through the driver's framing and the M7.7.3 prefix check.

The byte-level agreement with a running Haskell server is
tests/conformance/network/test_blockfetch_server_vectors.py.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import cbor2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import MIN_VERSION, DecoderErrorDeserialiseFailure
from vibe.cardano.network.block import ORIGIN, Point, encode_point
from vibe.cardano.network.blockfetch.server_codec import (
    BlockFetchServerCodec,
    codec_block_fetch_serialised,
)
from vibe.cardano.network.blockfetch_protocol import (
    BfMsgBatchDone,
    BfMsgBlock,
    BfMsgClientDone,
    BfMsgNoBlocks,
    BfMsgRequestRange,
    BfMsgStartBatch,
    BlockFetchState,
)
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader

S = BlockFetchState
REPO = Path(__file__).resolve().parents[4]
GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)

H = bytes(range(32))
P = Point(slot=123_456_789, hash=H)
RAW = b"\x82\x07\x80"

SERVER = codec_block_fetch_serialised(PeerRole.Responder)
CLIENT = codec_block_fetch_serialised(PeerRole.Initiator)

ENCODINGS = [
    ("request-range", BfMsgRequestRange(P, P), b"\x83\x00" + encode_point(P) * 2),
    ("request-range-origin", BfMsgRequestRange(ORIGIN, P), b"\x83\x00\x80" + encode_point(P)),
    ("client-done", BfMsgClientDone(), b"\x81\x01"),
    ("start-batch", BfMsgStartBatch(), b"\x81\x02"),
    ("no-blocks", BfMsgNoBlocks(), b"\x81\x03"),
    ("block", BfMsgBlock(RAW), b"\x82\x04\xd8\x18\x43" + RAW),
    ("batch-done", BfMsgBatchDone(), b"\x81\x05"),
]

ACCEPTED_IN = {
    "request-range": S.BFIdle,
    "request-range-origin": S.BFIdle,
    "client-done": S.BFIdle,
    "start-batch": S.BFBusy,
    "no-blocks": S.BFBusy,
    "block": S.BFStreaming,
    "batch-done": S.BFStreaming,
}
ACTIVE = (S.BFIdle, S.BFBusy, S.BFStreaming)
SING = {S.BFIdle: "ClientHasAgency, SingBFIdle", S.BFBusy: "ServerHasAgency, SingBFBusy"}
SING[S.BFStreaming] = "ServerHasAgency, SingBFStreaming"


@pytest.mark.parametrize(("name", "msg", "data"), ENCODINGS, ids=[e[0] for e in ENCODINGS])
def test_encode_is_haskells(name: str, msg: object, data: bytes) -> None:
    assert SERVER.encode(msg) == data  # type: ignore[arg-type]


@pytest.mark.parametrize("state", ACTIVE, ids=lambda s: s.name)
@pytest.mark.parametrize(("name", "msg", "data"), ENCODINGS, ids=[e[0] for e in ENCODINGS])
def test_decode_case_table(state: S, name: str, msg: object, data: bytes) -> None:
    """Each message decodes only in its state (Codec.hs:115-129); elsewhere ``fmterr``."""
    if state is ACCEPTED_IN[name]:
        got = CLIENT.decode_in(state, data)
        assert type(got) is type(msg)
        assert CLIENT.encode(got) == data
    else:
        d = VersionedDecoder(data, MIN_VERSION)
        with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
            CLIENT.read(state, d)
        key, n = data[1] & 0x1F, data[0] & 0x1F
        assert ei.value.message == f"codecBlockFetch ({SING[state]}) unexpected key ({key}, {n})"
        assert ei.value.offset == 2


def test_decode_in_done_is_not_an_active_state() -> None:
    with pytest.raises(ProtocolError):
        CLIENT.decode_in(S.BFDone, b"\x81\x01")


def _goldens() -> list[Path]:
    return sorted(GOLDEN.glob("SerialisedBlock_*"))


def test_serialised_block_goldens_present() -> None:
    assert {"SerialisedBlock_Byron_EBB", "SerialisedBlock_Conway"} <= {p.name for p in _goldens()}


@pytest.mark.parametrize("golden", _goldens(), ids=lambda p: p.name)
def test_block_payload_is_the_golden(golden: Path) -> None:
    """``MsgBlock`` is ``[4, encodeNodeToNode (Serialised blk)]``: the golden, byte for byte."""
    raw = golden.read_bytes()
    msg = CLIENT.decode_in(S.BFStreaming, b"\x82\x04" + raw)
    assert isinstance(msg, BfMsgBlock)
    assert SERVER.encode(msg) == b"\x82\x04" + raw


MALFORMED = [
    (
        "server-key",
        b"\x81\x02",
        2,
        "codecBlockFetch (ClientHasAgency, SingBFIdle) unexpected key (2, 1)",
    ),
    (
        "unknown-key",
        b"\x81\x09",
        2,
        "codecBlockFetch (ClientHasAgency, SingBFIdle) unexpected key (9, 1)",
    ),
    (
        "extra-element",
        b"\x84\x00" + encode_point(P) * 2 + b"\x00",
        2,
        "codecBlockFetch (ClientHasAgency, SingBFIdle) unexpected key (0, 4)",
    ),
    ("indefinite-outer", b"\x9f\x01\xff", 0, "expected list len"),
    (
        "hash-31",
        b"\x83\x00\x82\x01\x58\x1f" + bytes(31) + encode_point(P),
        37,
        "decodeRawHash: hash has unexpected size",
    ),
]


@pytest.mark.parametrize(
    ("name", "data", "offset", "message"), MALFORMED, ids=[m[0] for m in MALFORMED]
)
def test_server_rejects_malformed_messages_as_cborg(
    name: str, data: bytes, offset: int, message: str
) -> None:
    """The offsets and messages are those immdb-server's decoder reported (traces.json)."""
    d = VersionedDecoder(data, MIN_VERSION)
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        SERVER.read(S.BFIdle, d)
    assert (ei.value.offset, ei.value.message) == (offset, message)
    with pytest.raises(CodecError):
        SERVER.decode(data)


def test_server_accepts_wide_heads() -> None:
    """Cborg's ``decodeListLen`` and ``decodeWord`` accept non-canonical widths."""
    msg = SERVER.decode(b"\x98\x01\x19\x00\x01")
    assert isinstance(msg, BfMsgClientDone)


def test_block_payload_must_be_tag_24() -> None:
    with pytest.raises(CodecError):
        CLIENT.decode_in(S.BFStreaming, b"\x82\x04\xd8\x19\x43" + RAW)
    with pytest.raises(CodecError):
        CLIENT.decode_in(S.BFStreaming, b"\x82\x04" + RAW)


# ---------------------------------------------------------------------------
# Properties (BlockFetch/Test.hs:74-87), through the driver
# ---------------------------------------------------------------------------


class _Chunks:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def recv(self) -> bytes | None:
        return self._chunks.pop(0) if self._chunks else None


def _frame(state: S, chunks: list[bytes]) -> bytes:
    reader = ChannelReader(_Chunks(chunks), prefix_check=BlockFetchServerCodec.prefix_check)
    return asyncio.run(reader.read(state))


_hash = st.binary(min_size=32, max_size=32)
_points = st.one_of(st.just(ORIGIN), st.builds(Point, slot=st.integers(0, 2**64 - 1), hash=_hash))
_messages = st.one_of(
    st.builds(lambda a, b: (S.BFIdle, BfMsgRequestRange(a, b)), _points, _points),
    st.just((S.BFIdle, BfMsgClientDone())),
    st.just((S.BFBusy, BfMsgStartBatch())),
    st.just((S.BFBusy, BfMsgNoBlocks())),
    st.builds(lambda b: (S.BFStreaming, BfMsgBlock(cbor2.dumps(b))), st.binary(max_size=60)),
    st.just((S.BFStreaming, BfMsgBatchDone())),
)


@settings(max_examples=200, deadline=None)
@given(_messages)
def test_prop_codec(sm: tuple[S, object]) -> None:
    state, msg = sm
    data = CLIENT.encode(msg)  # type: ignore[arg-type]
    got = CLIENT.decode_in(state, data)
    assert type(got) is type(msg) and CLIENT.encode(got) == data
    if isinstance(msg, BfMsgRequestRange):
        assert (got.point_from, got.point_to) == (msg.point_from, msg.point_to)  # type: ignore[attr-defined]
    if isinstance(msg, BfMsgBlock):
        assert got.block_cbor == msg.block_cbor  # type: ignore[attr-defined]


@settings(max_examples=60, deadline=None)
@given(_messages)
def test_prop_codec_splits2(sm: tuple[S, object]) -> None:
    state, msg = sm
    data = CLIENT.encode(msg)  # type: ignore[arg-type]
    for i in range(len(data) + 1):
        assert _frame(state, [data[:i], data[i:]]) == data


@settings(max_examples=30, deadline=None)
@given(_messages)
def test_prop_codec_splits3(sm: tuple[S, object]) -> None:
    state, msg = sm
    data = CLIENT.encode(msg)  # type: ignore[arg-type]
    if len(data) > 90:
        state, data = S.BFBusy, b"\x81\x03"
    for i in range(len(data) + 1):
        for j in range(i, len(data) + 1):
            assert _frame(state, [data[:i], data[i:j], data[j:]]) == data


@settings(max_examples=200, deadline=None)
@given(_messages)
def test_prop_codec_valid_cbor(sm: tuple[S, object]) -> None:
    cbor2.loads(CLIENT.encode(sm[1]))  # type: ignore[arg-type]


def test_prefix_check_fails_a_server_key_in_idle_at_once() -> None:
    with pytest.raises(DecoderFailure):
        _frame(S.BFIdle, [b"\x81\x02"])
    with pytest.raises(DecoderFailure):
        _frame(S.BFIdle, [b"\x83\x05"])
