"""LocalTxSubmission, LocalTxMonitor and LocalStateQuery: Type and Codec against Haskell.

Every expectation here is transcribed from the Haskell sources at the 11.2.4
pins, or is Haskell-produced bytes, never vibe's own output:

* the agency tables and the from/to state of every message:
  ``Ouroboros.Network.Protocol.{LocalTxSubmission,LocalTxMonitor,LocalStateQuery}.Type``
  (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/
  LocalTxSubmission/Type.hs:104-132, LocalTxMonitor/Type.hs:200-289,
  LocalStateQuery/Type.hs:139-200);
* the exact bytes of every constructor, from ``encode`` in each ``Codec.hs``
  (LocalTxSubmission/Codec.hs:107-128, LocalTxMonitor/Codec.hs:59-113,183-208,
  LocalStateQuery/Codec.hs:63-141); cborg writes every head in its shortest
  form and ``encodeInteger`` outside the 64-bit range as a tag 2/3 bignum;
* the decoder's acceptance table, from ``decode`` in each ``Codec.hs``
  (LocalTxSubmission/Codec.hs:148-169, LocalTxMonitor/Codec.hs:120-174,191-215,
  LocalStateQuery/Codec.hs:67-73,143-206): every message is tried in every
  active state and must decode exactly where Haskell's ``case`` has a branch;
* the payloads framed by the codecs are the consensus N2C goldens
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/
  QueryVersion3/CardanoNodeToClientVersion19/{GenTx,GenTxId,ApplyTxErr,SlotNo,
  Query,Result}_*), written by Haskell's ``encodeNodeToClient`` /
  ``queryEncodeNodeToClient`` / ``encodeResult``, the encoders
  ``defaultCodecs`` passes to these codecs
  (ouroboros-consensus-diffusion/.../Ouroboros/Consensus/Network/NodeToClient.hs:199-247).

The CDDL lane (tests/conformance/cddl/test_{encode,decode}_network.py) checks
the same codecs against the Haskell CDDL specs with the Haskell tools; the
live-node session vectors (tests/conformance/test_n2c_session_vectors.py) are
the third leg once captured.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.network.block import ORIGIN, Point, encode_point, read_point
from vibe.cardano.network.node_to_client.local_state_query import codec as lsq_codec
from vibe.cardano.network.node_to_client.local_state_query import type as lsq
from vibe.cardano.network.node_to_client.local_tx_monitor import codec as ltm_codec
from vibe.cardano.network.node_to_client.local_tx_monitor import type as ltm
from vibe.cardano.network.node_to_client.local_tx_submission import codec as lts_codec
from vibe.cardano.network.node_to_client.local_tx_submission import type as lts
from vibe.cardano.network.node_to_client.version import NodeToClientVersion
from vibe.core.protocols.agency import Agency, ProtocolError
from vibe.core.protocols.codec import CodecError

pytestmark = pytest.mark.conformance

ROOT = Path(__file__).resolve().parents[5]
GOLDEN = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "QueryVersion3/CardanoNodeToClientVersion19"
)


def golden(name: str) -> bytes:
    path = GOLDEN / name
    if not path.is_file():
        pytest.skip(
            f"{name} missing: run `git submodule update --init vendor/ouroboros-consensus`"
        )
    return path.read_bytes()


# ---------------------------------------------------------------------------
# Payload codecs
#
# The Haskell CDDL suite instantiates every payload with ``Any`` (Serialise of a
# CBOR term, ouroboros-network/protocols/tests-lib/.../Codec/CDDL.hs); here the
# payload is the raw bytes of one CBOR term, so a Haskell-written payload is
# carried byte for byte.
# ---------------------------------------------------------------------------


def raw(b: bytes) -> bytes:
    return b


def read_raw(d: Decoder) -> bytes:
    return d.with_slice(lambda d: d.skip_term())[1]  # type: ignore[attr-defined]


def encode_word64(n: int) -> bytes:
    # ``Serialise SlotNo``: ``encodeWord64`` in its shortest form.
    from vibe.cardano.binary.decoding import MIN_VERSION
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(MIN_VERSION)
    e.encode_word64(n)
    return e.result()


def read_word64(d: Decoder) -> int:
    return d.decode_word64()


LTS = lts_codec.codec_local_tx_submission(raw, read_raw, raw, read_raw)
LTM_V2 = ltm_codec.codec_local_tx_monitor(
    ltm.LocalTxMonitorVersion.LocalTxMonitor_V2,
    raw,
    read_raw,
    raw,
    read_raw,
    encode_word64,
    read_word64,
)
LTM_V1 = ltm_codec.codec_local_tx_monitor(
    ltm.LocalTxMonitorVersion.LocalTxMonitor_V1,
    raw,
    read_raw,
    raw,
    read_raw,
    encode_word64,
    read_word64,
)
LSQ = lsq_codec.codec_local_state_query(
    lsq.LocalStateQueryVersion.LocalStateQuery_V2,
    encode_point,
    read_point,
    raw,
    read_raw,
    lambda _q, r: r,
    lambda _q, d: read_raw(d),
)

TX = bytes.fromhex("84a0a0f5f6")
TXID = bytes.fromhex("5820") + bytes(range(32))
HASH = bytes(range(32))
PT = Point(slot=123_456_789, hash=HASH)
PT_BYTES = bytes.fromhex("821a075bcd155820") + HASH


# ===========================================================================
# LocalTxSubmission
# ===========================================================================


def test_lts_agency_and_transitions() -> None:
    """Type.hs:104-132: agency per state and the from/to state of each message."""
    assert lts.state_agency(lts.StIdle) is Agency.Client
    assert lts.state_agency(lts.StBusy) is Agency.Server
    assert lts.state_agency(lts.StDone) is Agency.Nobody
    table = {
        lts.MsgSubmitTx: (lts.StIdle, lts.StBusy),
        lts.MsgAcceptTx: (lts.StBusy, lts.StIdle),
        lts.MsgRejectTx: (lts.StBusy, lts.StIdle),
        lts.MsgDone: (lts.StIdle, lts.StDone),
    }
    for cls, (a, b) in table.items():
        assert (cls.from_state, cls.to_state) == (a, b), cls


LTS_MESSAGES = {
    # Codec.hs:112-128
    "submit": (lts.MsgSubmitTx(TX), bytes.fromhex("8200") + TX, lts.StIdle),
    "accept": (lts.MsgAcceptTx(), bytes.fromhex("8101"), lts.StBusy),
    "reject": (lts.MsgRejectTx(bytes.fromhex("01")), bytes.fromhex("820201"), lts.StBusy),
    "done": (lts.MsgDone(), bytes.fromhex("8103"), lts.StIdle),
}


@pytest.mark.parametrize("name", list(LTS_MESSAGES))
def test_lts_encode_bytes(name: str) -> None:
    msg, wire, _ = LTS_MESSAGES[name]
    assert LTS.encode(msg) == wire


@pytest.mark.parametrize("state", [lts.StIdle, lts.StBusy])
@pytest.mark.parametrize("name", list(LTS_MESSAGES))
def test_lts_decode_table(name: str, state: lts.LocalTxSubmissionState) -> None:
    """Codec.hs:152-169: a message decodes only in the state of its branch."""
    msg, wire, at = LTS_MESSAGES[name]
    if state is at:
        assert LTS.decode(state, wire) == (msg, b"")
    else:
        with pytest.raises(CodecError, match="codecLocalTxSubmission"):
            LTS.decode(state, wire)


@pytest.mark.parametrize(
    ("state", "wire"),
    [
        (lts.StIdle, "8100"),  # (SingIdle, 1, 0): wrong length for MsgSubmitTx
        (lts.StIdle, "830084a0a0f5f600"),  # (SingIdle, 3, 0)
        (lts.StIdle, "820300"),  # (SingIdle, 2, 3): wrong length for MsgDone
        (lts.StBusy, "820100"),  # (SingBusy, 2, 1)
        (lts.StBusy, "8102"),  # (SingBusy, 1, 2): MsgRejectTx without a reason
        (lts.StBusy, "8104"),  # unknown key
        (lts.StIdle, "9f03ff"),  # decodeListLen: definite lengths only
        (lts.StIdle, "8120"),  # decodeWord: a negative key
        (lts.StIdle, "03"),  # not a list
        (lts.StIdle, ""),  # end of input
    ],
)
def test_lts_decode_rejects(state: lts.LocalTxSubmissionState, wire: str) -> None:
    with pytest.raises(CodecError):
        LTS.decode(state, bytes.fromhex(wire))


def test_lts_non_canonical_heads_accepted() -> None:
    """Cborg's ``decodeListLen``/``decodeWord`` accept any argument width."""
    assert LTS.decode(lts.StIdle, bytes.fromhex("98011803")) == (
        lts.MsgDone(),
        b"",
    )


def test_lts_done_state_is_not_active() -> None:
    """``(SingDone, _, _) -> notActiveState`` (Codec.hs:167)."""
    with pytest.raises(ProtocolError):
        LTS.decode(lts.StDone, bytes.fromhex("8103"))


def test_lts_trailing_bytes_are_returned() -> None:
    """MkCodecCborLazyBS hands the bytes after the message to the next decode."""
    assert LTS.decode(lts.StIdle, bytes.fromhex("81038101")) == (lts.MsgDone(), b"\x81\x01")


@pytest.mark.parametrize("era", ["Byron", "Shelley", "Alonzo", "Babbage", "Conway"])
def test_lts_frames_haskell_gentx_and_applytxerr(era: str) -> None:
    """``MsgSubmitTx`` carries Haskell's ``GenTx`` and ``MsgRejectTx`` its ``ApplyTxErr``."""
    gentx = golden(f"GenTx_{era}")
    err = golden(f"ApplyTxErr_{era}")
    assert LTS.encode(lts.MsgSubmitTx(gentx)) == b"\x82\x00" + gentx
    assert LTS.decode(lts.StIdle, b"\x82\x00" + gentx) == (lts.MsgSubmitTx(gentx), b"")
    assert LTS.encode(lts.MsgRejectTx(err)) == b"\x82\x02" + err
    assert LTS.decode(lts.StBusy, b"\x82\x02" + err) == (lts.MsgRejectTx(err), b"")


N2C_SUBMIT = ROOT / "tests/conformance/vectors/ledger/n2c_submit.jsonl"


def test_lts_reads_a_live_nodes_answers() -> None:
    """The answers a live 11.2.4 node sent over LocalTxSubmission (m7.0.10b devnet run,
    tests/conformance/vectors/ledger/n2c_submit.jsonl) decode in ``StBusy`` and re-encode
    to the node's bytes; the frames the node took as ``MsgSubmitTx`` decode in ``StIdle``
    with the GenTx as their payload.
    """
    import json

    rows = [json.loads(x) for x in N2C_SUBMIT.read_text().splitlines() if x]
    answered = [r for r in rows if r["node"].get("answer_hex")]
    assert {r["node"]["outcome"] for r in answered} == {"MsgAcceptTx", "MsgRejectTx"}
    for r in answered:
        answer = bytes.fromhex(r["node"]["answer_hex"])
        msg, rest = LTS.decode(lts.StBusy, answer)
        assert rest == b""
        assert type(msg).__name__ == r["node"]["outcome"]
        assert LTS.encode(msg) == answer
        frame = bytes.fromhex(r["sent_hex"])
        sub, rest = LTS.decode(lts.StIdle, frame)
        assert rest == b""
        assert isinstance(sub, lts.MsgSubmitTx)
        assert LTS.encode(sub) == frame


def test_lts_payload_decoder_failure_is_a_codec_failure() -> None:
    """A tx that its decoder rejects fails the message (``decodeTx`` runs inside ``decode``)."""

    def strict_tx(d: Decoder) -> bytes:
        return d.decode_bytes()

    codec = lts_codec.codec_local_tx_submission(raw, strict_tx, raw, read_raw)
    with pytest.raises(CodecError):
        codec.decode(lts.StIdle, bytes.fromhex("820001"))


def test_lts_submit_result() -> None:
    """Type.hs:86-89: ``SubmitSuccess`` / ``SubmitFail reason``."""
    assert lts.SubmitSuccess() == lts.SubmitSuccess()
    assert lts.SubmitFail(3).reason == 3


# ===========================================================================
# LocalTxMonitor
# ===========================================================================

BUSY = {k: ltm.StBusy(k) for k in ltm.StBusyKind}


def test_ltm_agency_and_transitions() -> None:
    """Type.hs:200-289."""
    assert ltm.state_agency(ltm.StIdle) is Agency.Client
    assert ltm.state_agency(ltm.StAcquiring) is Agency.Server
    assert ltm.state_agency(ltm.StAcquired) is Agency.Client
    for b in BUSY.values():
        assert ltm.state_agency(b) is Agency.Server
    assert ltm.state_agency(ltm.StDone) is Agency.Nobody
    K = ltm.StBusyKind
    table = {
        ltm.MsgAcquire: (ltm.StIdle, ltm.StAcquiring),
        ltm.MsgAcquired: (ltm.StAcquiring, ltm.StAcquired),
        ltm.MsgAwaitAcquire: (ltm.StAcquired, ltm.StAcquiring),
        ltm.MsgNextTx: (ltm.StAcquired, BUSY[K.NextTx]),
        ltm.MsgReplyNextTx: (BUSY[K.NextTx], ltm.StAcquired),
        ltm.MsgHasTx: (ltm.StAcquired, BUSY[K.HasTx]),
        ltm.MsgReplyHasTx: (BUSY[K.HasTx], ltm.StAcquired),
        ltm.MsgGetSizes: (ltm.StAcquired, BUSY[K.GetSizes]),
        ltm.MsgReplyGetSizes: (BUSY[K.GetSizes], ltm.StAcquired),
        ltm.MsgGetMeasures: (ltm.StAcquired, BUSY[K.GetMeasures]),
        ltm.MsgReplyGetMeasures: (BUSY[K.GetMeasures], ltm.StAcquired),
        ltm.MsgRelease: (ltm.StAcquired, ltm.StIdle),
        ltm.MsgDone: (ltm.StIdle, ltm.StDone),
    }
    assert len(table) == 13
    for cls, (a, b) in table.items():
        assert (cls.from_state, cls.to_state) == (a, b), cls


SIZES = ltm.MempoolSizeAndCapacity(
    capacity_in_bytes=1_000_000, size_in_bytes=1_200, number_of_txs=3
)
MEASURES = ltm.MempoolMeasures(
    tx_count=3,
    measures_map={
        ltm.MeasureName("b"): ltm.SizeAndCapacity(size=1, capacity=2),
        ltm.MeasureName("a"): ltm.SizeAndCapacity(size=-1, capacity=1 << 64),
    },
)
# Map.foldMapWithKey walks keys in ascending order: "a" before "b"; 2^64 is a
# tag 2 bignum (cborg integerMP), -1 is 0x20.
MEASURES_BYTES = bytes.fromhex(
    "830c03a2" + "6161" + "8220c249010000000000000000" + "6162" + "820102"
)
K = ltm.StBusyKind
LTM_MESSAGES = {
    # Codec.hs:63-113 (bytes) and 123-169 (the state each one decodes in)
    "done": (ltm.MsgDone(), "8100", ltm.StIdle),
    "acquire": (ltm.MsgAcquire(), "8101", ltm.StIdle),
    "await-acquire": (ltm.MsgAwaitAcquire(), "8101", ltm.StAcquired),
    "release": (ltm.MsgRelease(), "8103", ltm.StAcquired),
    "next-tx": (ltm.MsgNextTx(), "8105", ltm.StAcquired),
    "has-tx": (ltm.MsgHasTx(TXID), "8207" + TXID.hex(), ltm.StAcquired),
    "get-sizes": (ltm.MsgGetSizes(), "8109", ltm.StAcquired),
    "get-measures": (ltm.MsgGetMeasures(), "810b", ltm.StAcquired),
    "acquired": (ltm.MsgAcquired(123_456_789), "82021a075bcd15", ltm.StAcquiring),
    "reply-next-tx-nothing": (ltm.MsgReplyNextTx(None), "8106", BUSY[K.NextTx]),
    "reply-next-tx-just": (ltm.MsgReplyNextTx(TX), "8206" + TX.hex(), BUSY[K.NextTx]),
    "reply-has-tx": (ltm.MsgReplyHasTx(True), "8208f5", BUSY[K.HasTx]),
    "reply-has-tx-false": (ltm.MsgReplyHasTx(False), "8208f4", BUSY[K.HasTx]),
    "reply-get-sizes": (ltm.MsgReplyGetSizes(SIZES), "820a831a000f42401904b003", BUSY[K.GetSizes]),
    "reply-get-measures": (
        ltm.MsgReplyGetMeasures(MEASURES),
        MEASURES_BYTES.hex(),
        BUSY[K.GetMeasures],
    ),
}
LTM_ACTIVE = [ltm.StIdle, ltm.StAcquiring, ltm.StAcquired, *BUSY.values()]


@pytest.mark.parametrize("name", list(LTM_MESSAGES))
def test_ltm_encode_bytes(name: str) -> None:
    msg, wire, _ = LTM_MESSAGES[name]
    assert LTM_V2.encode(msg).hex() == wire


@pytest.mark.parametrize("state", LTM_ACTIVE, ids=str)
@pytest.mark.parametrize("name", list(LTM_MESSAGES))
def test_ltm_decode_table(name: str, state: object) -> None:
    """Codec.hs:123-174; Acquire and AwaitAcquire share ``[1]`` and differ by state."""
    _, wire, at = LTM_MESSAGES[name]
    data = bytes.fromhex(wire)
    expected = {n: m for n, (m, w, s) in LTM_MESSAGES.items() if w == wire and s == state}
    if expected:
        assert LTM_V2.decode(state, data) == (next(iter(expected.values())), b"")
    else:
        with pytest.raises(CodecError, match="codecLocalTxMonitor"):
            LTM_V2.decode(state, data)


def test_ltm_get_measures_is_gated_on_encode_only() -> None:
    """Codec.hs:57, 78-86, 102-113: below V2 the encoder errors; the decoder (140-141, 165-169)
    has no version guard.
    """
    with pytest.raises(ValueError, match="MsgGetMeasures is only supported"):
        LTM_V1.encode(ltm.MsgGetMeasures())
    with pytest.raises(ValueError, match="MsgReplyGetMeasures is only supported"):
        LTM_V1.encode(ltm.MsgReplyGetMeasures(MEASURES))
    assert LTM_V1.decode(ltm.StAcquired, bytes.fromhex("810b")) == (ltm.MsgGetMeasures(), b"")
    assert LTM_V1.decode(BUSY[K.GetMeasures], MEASURES_BYTES) == (
        ltm.MsgReplyGetMeasures(MEASURES),
        b"",
    )
    # Every other message encodes the same at V1.
    for name, (msg, wire, _) in LTM_MESSAGES.items():
        if "measures" not in name:
            assert LTM_V1.encode(msg).hex() == wire


def test_ltm_cardano_codec_ignores_the_n2c_version() -> None:
    """``Cardano.Network.Protocol.LocalTxMonitor.Codec.codecLocalTxMonitor _version =
    Codec.codecLocalTxMonitor LocalTxMonitor_V2`` (cardano-diffusion/protocols/lib/
    Cardano/Network/Protocol/LocalTxMonitor/Codec.hs:29-42).
    """
    codec = ltm_codec.cardano_codec_local_tx_monitor(
        NodeToClientVersion.NodeToClientV_23,
        raw,
        read_raw,
        raw,
        read_raw,
        encode_word64,
        read_word64,
    )
    assert codec.version is ltm.LocalTxMonitorVersion.LocalTxMonitor_V2
    assert codec.encode(ltm.MsgGetMeasures()) == bytes.fromhex("810b")


@pytest.mark.parametrize(
    ("state", "wire", "expected", "trailing"),
    [
        # Codec.hs:157-163: the inner list length is read and ignored.
        (BUSY[K.GetSizes], "820a80010203", ltm.MempoolSizeAndCapacity(1, 2, 3), ""),
        (BUSY[K.GetSizes], "820a8401020304", ltm.MempoolSizeAndCapacity(1, 2, 3), "04"),
        # Codec.hs:210-215: so is the pair's.
        (
            BUSY[K.GetMeasures],
            "830c00a1616181010203",
            ltm.MempoolMeasures(0, {ltm.MeasureName("a"): ltm.SizeAndCapacity(1, 2)}),
            "03",
        ),
        # Codec.hs:191-196: Map.fromList keeps the last duplicate.
        (
            BUSY[K.GetMeasures],
            "830c00a26161820102616182030" + "4",
            ltm.MempoolMeasures(0, {ltm.MeasureName("a"): ltm.SizeAndCapacity(3, 4)}),
            "",
        ),
        (BUSY[K.GetMeasures], "830c00a0", ltm.MempoolMeasures(0, {}), ""),
    ],
)
def test_ltm_haskell_leniencies(state: object, wire: str, expected: object, trailing: str) -> None:
    msg, rest = LTM_V2.decode(state, bytes.fromhex(wire))
    payload = msg.sizes if isinstance(msg, ltm.MsgReplyGetSizes) else msg.measures
    assert payload == expected
    assert rest.hex() == trailing


@pytest.mark.parametrize(
    ("state", "wire"),
    [
        (BUSY[K.GetSizes], "820a9f010203ff"),  # decodeListLen: definite only
        (BUSY[K.GetSizes], "820a831b0000000100000000" + "0203"),  # decodeWord32 range
        (BUSY[K.GetSizes], "830a83010203"),  # (SingBusy SingGetSizes, 3, 10)
        (BUSY[K.GetMeasures], "820c00"),  # (SingBusy SingGetMeasures, 2, 12)
        (BUSY[K.GetMeasures], "830c00bfff"),  # decodeMapLen: definite only
        (BUSY[K.GetMeasures], "830c00a1018201" + "02"),  # decodeString: a key that is not text
        (BUSY[K.GetMeasures], "830c1b0000000100000000a0"),  # txCount is a Word32
        (BUSY[K.HasTx], "820800"),  # decodeBool
        (BUSY[K.NextTx], "8306" + TX.hex() + "00"),  # (SingBusy SingNextTx, 3, 6)
        (ltm.StAcquiring, "8102"),  # (SingAcquiring, 1, 2): Acquired without a slot
        (ltm.StAcquired, "8107"),  # (SingAcquired, 1, 7): HasTx without a txid
        (ltm.StIdle, "8104"),  # unused tag 4
        (ltm.StIdle, "810d"),  # past the last tag
    ],
)
def test_ltm_decode_rejects(state: object, wire: str) -> None:
    with pytest.raises(CodecError):
        LTM_V2.decode(state, bytes.fromhex(wire))


def test_ltm_word32_range_on_encode() -> None:
    """``capacityInBytes`` etc. are ``Word32`` (Type.hs:159-167)."""
    with pytest.raises(ValueError):
        LTM_V2.encode(ltm.MsgReplyGetSizes(ltm.MempoolSizeAndCapacity(1 << 32, 0, 0)))


def test_ltm_done_state_is_not_active() -> None:
    with pytest.raises(ProtocolError):
        LTM_V2.decode(ltm.StDone, bytes.fromhex("8100"))


@pytest.mark.parametrize("era", ["Byron", "Shelley", "Alonzo", "Babbage", "Conway"])
def test_ltm_frames_haskell_payloads(era: str) -> None:
    """``MsgHasTx`` carries a ``GenTxId``, ``MsgReplyNextTx`` a ``GenTx``, ``MsgAcquired`` a ``SlotNo``."""
    txid = golden(f"GenTxId_{era}")
    gentx = golden(f"GenTx_{era}")
    slot = golden(f"SlotNo_{era}")
    assert LTM_V2.encode(ltm.MsgHasTx(txid)) == b"\x82\x07" + txid
    assert LTM_V2.decode(ltm.StAcquired, b"\x82\x07" + txid) == (ltm.MsgHasTx(txid), b"")
    busy_next = BUSY[K.NextTx]
    assert LTM_V2.decode(busy_next, b"\x82\x06" + gentx) == (ltm.MsgReplyNextTx(gentx), b"")
    msg, rest = LTM_V2.decode(ltm.StAcquiring, b"\x82\x02" + slot)
    assert rest == b""
    assert LTM_V2.encode(msg) == b"\x82\x02" + slot


def test_ltm_version_enum() -> None:
    """Type.hs:316-318: V1 is below NodeToClientV_20, V2 from it; V2 > V1."""
    assert (
        ltm.LocalTxMonitorVersion.LocalTxMonitor_V2 > ltm.LocalTxMonitorVersion.LocalTxMonitor_V1
    )


# ===========================================================================
# LocalStateQuery
# ===========================================================================

QUERYING = lsq.StateQuerying(b"\x81\x00")


def test_lsq_agency_and_transitions() -> None:
    """Type.hs:139-200."""
    assert lsq.state_agency(lsq.StIdle) is Agency.Client
    assert lsq.state_agency(lsq.StAcquiring) is Agency.Server
    assert lsq.state_agency(lsq.StAcquired) is Agency.Client
    assert lsq.state_agency(lsq.StQuerying) is Agency.Server
    assert lsq.state_agency(lsq.StDone) is Agency.Nobody
    table = {
        lsq.MsgAcquire: (lsq.StIdle, lsq.StAcquiring),
        lsq.MsgAcquired: (lsq.StAcquiring, lsq.StAcquired),
        lsq.MsgFailure: (lsq.StAcquiring, lsq.StIdle),
        lsq.MsgQuery: (lsq.StAcquired, lsq.StQuerying),
        lsq.MsgResult: (lsq.StQuerying, lsq.StAcquired),
        lsq.MsgRelease: (lsq.StAcquired, lsq.StIdle),
        lsq.MsgReAcquire: (lsq.StAcquired, lsq.StAcquiring),
        lsq.MsgDone: (lsq.StIdle, lsq.StDone),
    }
    for cls, (a, b) in table.items():
        assert (cls.from_state, cls.to_state) == (a, b), cls


def test_lsq_acquire_failure_tags() -> None:
    """Codec.hs:63-65: TooOld is 0, NotOnChain is 1."""
    assert lsq.AcquireFailure.AcquireFailurePointTooOld == 0
    assert lsq.AcquireFailure.AcquireFailurePointNotOnChain == 1


LSQ_MESSAGES = {
    # Codec.hs:80-141 (bytes) and 152-191 (the state each one decodes in)
    "acquire-point": (lsq.MsgAcquire(lsq.SpecificPoint(PT)), "8200" + PT_BYTES.hex(), lsq.StIdle),
    "acquire-origin": (lsq.MsgAcquire(lsq.SpecificPoint(ORIGIN)), "820080", lsq.StIdle),
    "acquire-volatile-tip": (lsq.MsgAcquire(lsq.VOLATILE_TIP), "8108", lsq.StIdle),
    "acquire-immutable-tip": (lsq.MsgAcquire(lsq.IMMUTABLE_TIP), "810a", lsq.StIdle),
    "acquired": (lsq.MsgAcquired(), "8101", lsq.StAcquiring),
    "failure-too-old": (
        lsq.MsgFailure(lsq.AcquireFailure.AcquireFailurePointTooOld),
        "820200",
        lsq.StAcquiring,
    ),
    "failure-not-on-chain": (
        lsq.MsgFailure(lsq.AcquireFailure.AcquireFailurePointNotOnChain),
        "820201",
        lsq.StAcquiring,
    ),
    "query": (lsq.MsgQuery(b"\x81\x00"), "820381" + "00", lsq.StAcquired),
    "result": (lsq.MsgResult(b"\x82\x01\x02"), "8204820102", lsq.StQuerying),
    "release": (lsq.MsgRelease(), "8105", lsq.StAcquired),
    "reacquire-point": (
        lsq.MsgReAcquire(lsq.SpecificPoint(PT)),
        "8206" + PT_BYTES.hex(),
        lsq.StAcquired,
    ),
    "reacquire-volatile-tip": (lsq.MsgReAcquire(lsq.VOLATILE_TIP), "8109", lsq.StAcquired),
    "reacquire-immutable-tip": (lsq.MsgReAcquire(lsq.IMMUTABLE_TIP), "810b", lsq.StAcquired),
    "done": (lsq.MsgDone(), "8107", lsq.StIdle),
}
#: (state token, protocol state f): the four SomeAgencySt of unit_decodeLocalStateQuery
#: (cardano-diffusion/protocols/cddl/Main.hs:963-981).
LSQ_ACTIVE = [
    (lsq.StIdle, lsq.STATE_IDLE),
    (lsq.StAcquiring, lsq.STATE_ACQUIRING),
    (lsq.StAcquired, lsq.STATE_ACQUIRED),
    (lsq.StQuerying, QUERYING),
]
F_OF = dict(LSQ_ACTIVE)


@pytest.mark.parametrize("name", list(LSQ_MESSAGES))
def test_lsq_encode_bytes(name: str) -> None:
    msg, wire, state = LSQ_MESSAGES[name]
    assert LSQ.encode(F_OF[state], msg).hex() == wire


@pytest.mark.parametrize(("stok", "f"), LSQ_ACTIVE, ids=lambda x: str(x))
@pytest.mark.parametrize("name", list(LSQ_MESSAGES))
def test_lsq_decode_table(name: str, stok: object, f: object) -> None:
    """Codec.hs:148-206."""
    msg, wire, at = LSQ_MESSAGES[name]
    if stok is at:
        assert LSQ.decode(stok, f, bytes.fromhex(wire)) == (msg, b"")
    else:
        with pytest.raises(CodecError, match="codecLocalStateQuery"):
            LSQ.decode(stok, f, bytes.fromhex(wire))


@pytest.mark.parametrize(
    ("stok", "wire", "match"),
    [
        (lsq.StAcquiring, "820202", "decodeFailure: invalid tag 2"),  # Codec.hs:73
        (lsq.StAcquiring, "8202190100", "expected word8"),  # decodeWord8
        (lsq.StIdle, "820081" + "00", "decodePoint"),  # decodePoint: invalid tag
        (lsq.StIdle, "8200825820" + HASH.hex(), "expected word"),  # slot must be a word
        (lsq.StIdle, "8208", "codecLocalStateQuery"),  # (SingIdle, 1, 8) only
        (
            lsq.StAcquired,
            "8203",
            "end of input",
        ),  # (SingAcquired, 2, 3) matches; decodeQuery fails
        (lsq.StQuerying, "8104", "codecLocalStateQuery"),  # MsgResult without a result
        (lsq.StIdle, "9f08ff", "expected list len"),
    ],
)
def test_lsq_decode_rejects(stok: object, wire: str, match: str) -> None:
    with pytest.raises(CodecError, match=match):
        LSQ.decode(stok, F_OF[stok], bytes.fromhex(wire))


def test_lsq_non_canonical_failure_tag() -> None:
    """``decodeWord8`` accepts a wide head (cborg)."""
    assert LSQ.decode(lsq.StAcquiring, lsq.STATE_ACQUIRING, bytes.fromhex("82021801")) == (
        lsq.MsgFailure(lsq.AcquireFailure.AcquireFailurePointNotOnChain),
        b"",
    )


def test_lsq_result_decoder_sees_the_query() -> None:
    """``(SingQuerying, StateQuerying query, 2, 4) -> decodeResult query`` (Codec.hs:173-175),
    and ``encode (StateQuerying query) (MsgResult r) = ... encodeResult query r`` (112-115).
    """
    seen: list[object] = []

    def enc_result(q: object, r: bytes) -> bytes:
        seen.append(("enc", q))
        return r

    def dec_result(q: object, d: Decoder) -> bytes:
        seen.append(("dec", q))
        return read_raw(d)

    codec = lsq_codec.codec_local_state_query(
        lsq.LocalStateQueryVersion.LocalStateQuery_V2,
        encode_point,
        read_point,
        raw,
        read_raw,
        enc_result,
        dec_result,
    )
    f = lsq.StateQuerying("the-query")
    assert codec.encode(f, lsq.MsgResult(b"\x01")) == b"\x82\x04\x01"
    assert codec.decode(lsq.StQuerying, f, b"\x82\x04\x01") == (lsq.MsgResult(b"\x01"), b"")
    assert seen == [("enc", "the-query"), ("dec", "the-query")]
    with pytest.raises(ValueError):
        codec.encode(lsq.STATE_ACQUIRED, lsq.MsgResult(b"\x01"))
    # The token says StQuerying but the protocol state is not StateQuerying: no branch
    # matches but ``(SingQuerying {}, _, _, _) -> fail`` (Codec.hs:203-204).
    with pytest.raises(CodecError, match="codecLocalStateQuery"):
        codec.decode(lsq.StQuerying, lsq.STATE_ACQUIRED, b"\x82\x04\x01")


def test_lsq_done_state_is_not_active() -> None:
    with pytest.raises(ProtocolError):
        LSQ.decode(lsq.StDone, lsq.STATE_DONE, bytes.fromhex("8107"))


@pytest.mark.parametrize(
    ("query", "result"),
    [
        ("Query_Shelley_GetEpochNo", "Result_Shelley_EpochNo"),
        ("Query_Conway_GetCurrentPParams", "Result_Conway_EmptyPParams"),
        ("Query_Conway_GetEpochNo", "Result_Conway_EpochNo"),
        ("Query_HardFork", None),
        ("Query_AnytimeShelley", None),
    ],
)
def test_lsq_frames_haskell_queries_and_results(query: str, result: str | None) -> None:
    """``MsgQuery`` carries a Haskell block query, ``MsgResult`` Haskell's result bytes.

    The ``Query_*`` goldens are ``encodeNodeToClient`` of a ``SomeBlockQuery``
    and the ``Result_*`` goldens ``encodeBlockQueryResult`` (consensus
    Test/Util/Serialisation/Golden.hs:384-391). On the wire the query is
    ``queryEncodeNodeToClient (BlockQuery q) = [0, q]`` (Ledger/Query.hs:422-426)
    and the result ``encodeResult (BlockQuery q) = encodeBlockQueryResult``
    (Query.hs:518-519).
    """
    q = b"\x82\x00" + golden(query)
    assert LSQ.encode(lsq.STATE_ACQUIRED, lsq.MsgQuery(q)) == b"\x82\x03" + q
    assert LSQ.decode(lsq.StAcquired, lsq.STATE_ACQUIRED, b"\x82\x03" + q) == (
        lsq.MsgQuery(q),
        b"",
    )
    if result is not None:
        r = golden(result)
        f = lsq.StateQuerying(q)
        assert LSQ.encode(f, lsq.MsgResult(r)) == b"\x82\x04" + r
        assert LSQ.decode(lsq.StQuerying, f, b"\x82\x04" + r) == (lsq.MsgResult(r), b"")


def test_lsq_cardano_codec_always_uses_v2() -> None:
    """``Cardano.Network.Protocol.LocalStateQuery.Codec.codecLocalStateQuery _version =
    Codec.codecLocalStateQuery LocalStateQuery_V2`` (cardano-diffusion/protocols/lib/
    Cardano/Network/Protocol/LocalStateQuery/Codec.hs:28-43), so ImmutableTip encodes.
    """
    codec = lsq_codec.cardano_codec_local_state_query(
        NodeToClientVersion.NodeToClientV_23,
        encode_point,
        read_point,
        raw,
        read_raw,
        lambda _q, r: r,
        lambda _q, d: read_raw(d),
    )
    assert codec.version is lsq.LocalStateQueryVersion.LocalStateQuery_V2
    assert codec.encode(lsq.STATE_IDLE, lsq.MsgAcquire(lsq.IMMUTABLE_TIP)) == b"\x81\x0a"
