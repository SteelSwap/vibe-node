"""The node-to-node chain-sync codec (m7.7.7b): Haskell's ``codecChainSync``.

Every expectation is Haskell's:

* the bytes of each message are ``encode`` (ouroboros-network f4bf3dd0,
  ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/ChainSync/Codec.hs:101-139``,
  cited as ``Codec.hs``) with ``encodeList`` (:204-207) for the points;
* the ``RollForward`` payloads are the ``SerialisedHeader_*`` goldens of
  ``CardanoNodeToNodeVersion2`` (vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/),
  the bytes consensus's ``encodeNodeToNode`` writes for ``cChainSyncCodecSerialised``;
* which ``(key, len, state)`` decode and which fail is the case table of
  ``decode stok`` (Codec.hs:148-194), and cborg's ``decodeListLen``/``decodeWord``
  rules (definite lists only, any head width);
* the codec properties are ``prop_codec_ChainSyncSerialised``,
  ``prop_codec_splits2_ChainSyncSerialised``, ``prop_codec_splits3_ChainSyncSerialised``
  and ``prop_codec_valid_cbor`` (ouroboros-network
  ``protocols/tests-lib/Ouroboros/Network/Protocol/ChainSync/Test.hs:79-90, 483-560``;
  ``splits2``/``splits3`` from ``Test.Ouroboros.Network.Protocol.Utils``), run
  through the driver's framing and the M7.7.3 prefix check.

The byte-level agreement with a running Haskell server is
tests/conformance/network/test_chainsync_server_vectors.py.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import cbor2
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.network.block import ORIGIN, Point, Tip, encode_point, encode_tip
from vibe.cardano.network.chainsync_codec import (
    ChainSyncCodec,
    codec_chain_sync_serialised,
)
from vibe.cardano.network.chainsync_protocol import (
    ChainSyncStateToken,
    CsMsgAwaitReply,
    CsMsgDone,
    CsMsgFindIntersect,
    CsMsgIntersectFound,
    CsMsgIntersectNotFound,
    CsMsgRequestNext,
    CsMsgRollBackward,
    CsMsgRollForward,
)
from vibe.cardano.serialization.cardano_block import (
    NestedCtxt,
    SerialisedHeader,
    encode_serialised_header,
)
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure
from vibe.core.protocols.runner import ChannelReader

T = ChainSyncStateToken
REPO = Path(__file__).resolve().parents[4]
GOLDEN = (
    REPO
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2"
)

H = bytes(range(32))
P = Point(slot=123_456_789, hash=H)
TIP = Tip(point=P, block_number=4_242_424)
HDR = SerialisedHeader(NestedCtxt(6), b"\x82\x00\x00")

SERVER = codec_chain_sync_serialised(PeerRole.Responder)
CLIENT = codec_chain_sync_serialised(PeerRole.Initiator)


def _p(point: object) -> bytes:
    return encode_point(point)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# encode (Codec.hs:106-139)
# ---------------------------------------------------------------------------

ENCODINGS = [
    ("request-next", CsMsgRequestNext(), b"\x81\x00"),
    ("await-reply", CsMsgAwaitReply(), b"\x81\x01"),
    (
        "roll-forward",
        CsMsgRollForward(header=HDR, tip=TIP),
        b"\x83\x02" + encode_serialised_header(HDR) + encode_tip(TIP),
    ),
    ("roll-backward", CsMsgRollBackward(point=P, tip=TIP), b"\x83\x03" + _p(P) + encode_tip(TIP)),
    (
        "roll-backward-origin",
        CsMsgRollBackward(point=ORIGIN, tip=Tip(point=ORIGIN, block_number=0)),
        b"\x83\x03\x80\x82\x80\x00",
    ),
    # encodeList: the empty list is the definite 0x80 (Codec.hs:205).
    ("find-intersect-empty", CsMsgFindIntersect(points=[]), b"\x82\x04\x80"),
    # otherwise encodeListLenIndef, the points, encodeBreak (Codec.hs:206-207).
    (
        "find-intersect",
        CsMsgFindIntersect(points=[P, ORIGIN]),
        b"\x82\x04\x9f" + _p(P) + b"\x80\xff",
    ),
    (
        "intersect-found",
        CsMsgIntersectFound(point=P, tip=TIP),
        b"\x83\x05" + _p(P) + encode_tip(TIP),
    ),
    ("intersect-not-found", CsMsgIntersectNotFound(tip=TIP), b"\x82\x06" + encode_tip(TIP)),
    # TipGenesis: encodeTip writes [[], 0] (ouroboros-network Block.hs:302-314).
    (
        "intersect-not-found-genesis",
        CsMsgIntersectNotFound(tip=Tip(point=ORIGIN, block_number=0)),
        b"\x82\x06\x82\x80\x00",
    ),
    ("done", CsMsgDone(), b"\x81\x07"),
]


@pytest.mark.parametrize(("name", "msg", "expected"), ENCODINGS, ids=[e[0] for e in ENCODINGS])
def test_encode_is_haskells(name: str, msg: object, expected: bytes) -> None:
    assert SERVER.encode(msg) == expected  # type: ignore[arg-type]


def _goldens() -> list[Path]:
    return sorted(GOLDEN.glob("SerialisedHeader_*"))


def test_serialised_header_goldens_present() -> None:
    names = {p.name for p in _goldens()}
    assert {"SerialisedHeader_Byron_EBB", "SerialisedHeader_Conway"} <= names


@pytest.mark.parametrize("golden", _goldens(), ids=lambda p: p.name)
def test_roll_forward_payload_is_the_golden(golden: Path) -> None:
    """``MsgRollForward`` splices ``encodeNodeToNode`` of the stored ``SerialisedHeader``.

    The golden decodes to a ``SerialisedHeader`` (in ``StNext``) and is
    written back byte for byte inside ``[2, header, tip]``.
    """
    raw = golden.read_bytes()
    msg = CLIENT.decode_in(T.StNextCanAwait, b"\x83\x02" + raw + encode_tip(TIP))
    assert isinstance(msg, CsMsgRollForward)
    assert isinstance(msg.header, SerialisedHeader)
    assert msg.tip == TIP
    assert SERVER.encode(CsMsgRollForward(header=msg.header, tip=TIP)) == (
        b"\x83\x02" + raw + encode_tip(TIP)
    )


# ---------------------------------------------------------------------------
# decode stok (Codec.hs:148-194)
# ---------------------------------------------------------------------------

#: Which tokens Haskell's ``case (key, len, stok)`` accepts each message in.
ACCEPTED_IN = {
    "request-next": {T.StIdle},
    "await-reply": {T.StNextCanAwait},
    "roll-forward": {T.StNextCanAwait, T.StNextMustReply},
    "roll-backward": {T.StNextCanAwait, T.StNextMustReply},
    "roll-backward-origin": {T.StNextCanAwait, T.StNextMustReply},
    "find-intersect-empty": {T.StIdle},
    "find-intersect": {T.StIdle},
    "intersect-found": {T.StIntersect},
    "intersect-not-found": {T.StIntersect},
    "intersect-not-found-genesis": {T.StIntersect},
    "done": {T.StIdle},
}
ACTIVE = (T.StIdle, T.StNextCanAwait, T.StNextMustReply, T.StIntersect)


@pytest.mark.parametrize("token", ACTIVE, ids=lambda t: t.name)
@pytest.mark.parametrize(("name", "msg", "data"), ENCODINGS, ids=[e[0] for e in ENCODINGS])
def test_decode_case_table(token: T, name: str, msg: object, data: bytes) -> None:
    """Each message decodes in exactly the states Codec.hs:149-178 list; elsewhere ``fmterr``."""
    if token in ACCEPTED_IN[name]:
        got = CLIENT.decode_in(token, data)
        assert type(got) is type(msg)
        assert CLIENT.encode(got) == data  # prop_codec
    else:
        with pytest.raises(CodecError, match="unexpected key"):
            CLIENT.decode_in(token, data)


def test_decode_in_done_is_not_an_active_state() -> None:
    """``notActiveState`` (Codec.hs:194)."""
    with pytest.raises(ProtocolError):
        CLIENT.decode_in(T.StDone, b"\x81\x07")


MALFORMED = [
    # an unknown key, a known key with a wrong length (fmterr)
    ("unknown-key", b"\x81\x08"),
    ("request-next-len-2", b"\x82\x00\x00"),
    ("find-intersect-len-3", b"\x83\x04\x80\x80"),
    # decodeListLen takes definite lists only (cborg)
    ("indefinite-outer-list", b"\x9f\x00\xff"),
    # decodeWord: a negative or non-integer key
    ("negative-key", b"\x81\x20"),
    ("bytes-key", b"\x81\x40"),
    # decodeRawHash: a 31-byte hash fails (Abstract.hs:307-314)
    ("hash-31-bytes", b"\x82\x04\x9f\x82\x01\x58\x1f" + bytes(31) + b"\xff"),
    ("hash-33-bytes", b"\x82\x04\x81\x82\x01\x58\x21" + bytes(33)),
    # decodePoint: a list of length 1 or 3 is "invalid tag" (Block.hs:417-428)
    ("point-len-1", b"\x82\x04\x81\x81\x01"),
    # decodeSequenceLenN: fewer points than declared
    ("points-short", b"\x82\x04\x82\x80"),
    # decodeWord64 on the slot: a negative slot
    ("negative-slot", b"\x82\x04\x81\x82\x20\x58\x20" + bytes(32)),
    # an indefinite byte string as the hash (decodeByteArray: definite only)
    ("indefinite-hash", b"\x82\x04\x81\x82\x01\x5f\x58\x20" + bytes(32) + b"\xff"),
]


@pytest.mark.parametrize(("name", "data"), MALFORMED, ids=[m[0] for m in MALFORMED])
def test_server_rejects_malformed_client_messages(name: str, data: bytes) -> None:
    with pytest.raises(CodecError):
        SERVER.decode(data)


ACCEPTED_ODD = [
    # cborg's decodeListLen and decodeWord accept any width of head.
    ("wide-list-len", b"\x98\x01\x00", CsMsgRequestNext),
    ("wide-key", b"\x81\x18\x00", CsMsgRequestNext),
    ("wider-key", b"\x81\x1b" + bytes(8), CsMsgRequestNext),
    # decodeList: definite or indefinite, empty or not (Codec.hs:209-214)
    ("indefinite-empty-points", b"\x82\x04\x9f\xff", CsMsgFindIntersect),
    ("definite-points", b"\x82\x04\x82" + _p(P) + b"\x80", CsMsgFindIntersect),
    # a wide slot head (decodeWord64 accepts it)
    ("wide-slot", b"\x82\x04\x81\x82\x1b" + (5).to_bytes(8, "big") + b"\x58\x20" + H, None),
]


@pytest.mark.parametrize(("name", "data", "cls"), ACCEPTED_ODD, ids=[a[0] for a in ACCEPTED_ODD])
def test_server_accepts_what_cborg_accepts(name: str, data: bytes, cls: type | None) -> None:
    msg = SERVER.decode(data)
    if cls is not None:
        assert isinstance(msg, cls)
    if name == "wide-slot":
        assert isinstance(msg, CsMsgFindIntersect)
        assert msg.points == [Point(slot=5, hash=H)]
    if name == "definite-points":
        assert isinstance(msg, CsMsgFindIntersect)
        assert msg.points == [P, ORIGIN]


def test_server_decode_reads_only_client_messages() -> None:
    """A responder awaits only in ``StIdle``: server messages fail there (Codec.hs:184-185)."""
    for name, _msg, data in ENCODINGS:
        if T.StIdle in ACCEPTED_IN[name]:
            SERVER.decode(data)
        else:
            with pytest.raises(CodecError):
                SERVER.decode(data)


def test_client_codec_subclass_encodes_as_haskell() -> None:
    """A subclass that sets only its header decoder (the consensus client) uses the class defaults."""

    class Sub(ChainSyncCodec):
        def __init__(self) -> None:
            self._read_header = lambda d: d.skip_term()

    assert Sub().encode(CsMsgFindIntersect(points=[P])) == b"\x82\x04\x9f" + _p(P) + b"\xff"
    assert Sub().encode(CsMsgRequestNext()) == b"\x81\x00"


# ---------------------------------------------------------------------------
# prop_codec / splits2 / splits3 / valid cbor (Test.hs:79-90), through the driver
# ---------------------------------------------------------------------------


class _Chunks:
    """A channel that returns the given chunks, then end of input."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def recv(self) -> bytes | None:
        return self._chunks.pop(0) if self._chunks else None


def _frame(token: T, chunks: list[bytes]) -> bytes:
    reader = ChannelReader(_Chunks(chunks), prefix_check=ChainSyncCodec.prefix_check)
    return asyncio.run(reader.read(token))


def splits2(b: bytes) -> list[list[bytes]]:
    """``splits2``: every split of ``b`` into two pieces (Utils.hs)."""
    return [[b[:i], b[i:]] for i in range(len(b) + 1)]


def splits3(b: bytes) -> list[list[bytes]]:
    """``splits3``: every split of ``b`` into three pieces (Utils.hs)."""
    return [[b[:i], b[i:j], b[j:]] for i in range(len(b) + 1) for j in range(i, len(b) + 1)]


_hash = st.binary(min_size=32, max_size=32)
_points = st.one_of(
    st.just(ORIGIN),
    st.builds(Point, slot=st.integers(0, 2**64 - 1), hash=_hash),
)
_tips = st.one_of(
    st.just(Tip(point=ORIGIN, block_number=0)),
    st.builds(
        Tip,
        point=st.builds(Point, slot=st.integers(0, 2**64 - 1), hash=_hash),
        block_number=st.integers(0, 2**64 - 1),
    ),
)
_headers = st.builds(
    SerialisedHeader,
    ctxt=st.integers(1, 6).map(NestedCtxt),
    raw=st.binary(max_size=40).map(cbor2.dumps),
)


def _messages() -> st.SearchStrategy[tuple[T, object]]:
    """``Arbitrary (AnyMessage (ChainSync ...))`` (Test.hs:347-413) for ``SerialisedHeader``."""
    return st.one_of(
        st.just((T.StIdle, CsMsgRequestNext())),
        st.just((T.StNextCanAwait, CsMsgAwaitReply())),
        st.builds(
            lambda tok, h, t: (tok, CsMsgRollForward(header=h, tip=t)),
            st.sampled_from(_NEXT_TOKENS),
            _headers,
            _tips,
        ),
        st.builds(
            lambda tok, p, t: (tok, CsMsgRollBackward(point=p, tip=t)),
            st.sampled_from(_NEXT_TOKENS),
            _points,
            _tips,
        ),
        st.builds(
            lambda ps: (T.StIdle, CsMsgFindIntersect(points=ps)), st.lists(_points, max_size=4)
        ),
        st.builds(
            lambda p, t: (T.StIntersect, CsMsgIntersectFound(point=p, tip=t)), _points, _tips
        ),
        st.builds(lambda t: (T.StIntersect, CsMsgIntersectNotFound(tip=t)), _tips),
        st.just((T.StIdle, CsMsgDone())),
    )


_NEXT_TOKENS = (T.StNextCanAwait, T.StNextMustReply)


@settings(max_examples=200, deadline=None)
@given(_messages())
def test_prop_codec(tm: tuple[T, object]) -> None:
    """``prop_codec_ChainSyncSerialised``: decode (encode msg) == msg, in the message's state."""
    token, msg = tm
    data = CLIENT.encode(msg)  # type: ignore[arg-type]
    got = CLIENT.decode_in(token, data)
    assert type(got) is type(msg)
    assert CLIENT.encode(got) == data
    for attr in ("header", "tip", "point", "points"):
        if hasattr(msg, attr):
            assert getattr(got, attr) == getattr(msg, attr)


@settings(max_examples=60, deadline=None)
@given(_messages())
def test_prop_codec_splits2(tm: tuple[T, object]) -> None:
    """``prop_codec_splits2_ChainSyncSerialised``: any 2-split frames and decodes the same."""
    token, msg = tm
    data = CLIENT.encode(msg)  # type: ignore[arg-type]
    for chunks in splits2(data):
        assert _frame(token, chunks) == data


@settings(max_examples=15, deadline=None)
@given(_messages())
def test_prop_codec_splits3(tm: tuple[T, object]) -> None:
    """``prop_codec_splits3_ChainSyncSerialised`` (``withMaxSize 30``)."""
    token, msg = tm
    data = CLIENT.encode(msg)  # type: ignore[arg-type]
    if len(data) > 120:
        data = CLIENT.encode(CsMsgIntersectNotFound(tip=Tip(point=ORIGIN, block_number=0)))
        token = T.StIntersect
    for chunks in splits3(data):
        assert _frame(token, chunks) == data


@settings(max_examples=200, deadline=None)
@given(_messages())
def test_prop_codec_valid_cbor(tm: tuple[T, object]) -> None:
    """``prop_codec_valid_cbor``: every encoding is one well-formed CBOR item."""
    _, msg = tm
    data = CLIENT.encode(msg)  # type: ignore[arg-type]
    cbor2.loads(data)  # raises on trailing or malformed bytes


def test_prefix_check_fails_await_reply_in_must_reply() -> None:
    """``(1, 1, SingNext SingCanAwait)`` only (Codec.hs:152-153): ``[1]`` in ``StMustReply``
    fails as its key arrives, before the item is complete.
    """
    with pytest.raises(DecoderFailure):
        _frame(T.StNextMustReply, [b"\x81", b"\x01"])
    assert _frame(T.StNextCanAwait, [b"\x81", b"\x01"]) == b"\x81\x01"


def test_prefix_check_fails_a_wrong_key_before_the_item_ends() -> None:
    """A server message's key in ``StIdle`` fails with the rest still to come."""
    with pytest.raises(DecoderFailure):
        _frame(T.StIdle, [b"\x83\x05"])
