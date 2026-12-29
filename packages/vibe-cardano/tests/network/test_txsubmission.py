"""TxSubmission2 codec against Haskell's bytes: the consensus goldens and Codec.hs.

Evidence, in order of strength:

* Every ``GenTxId_*``/``GenTx_*`` golden of ``CardanoNodeToNodeVersion2``
  (ouroboros-consensus 88ae3dbc,
  ``ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2/``,
  written by Haskell's ``encodeNodeToNode``) decodes and re-encodes byte for
  byte, alone and inside the messages that carry them.
* The Shelley-based examples define ``exampleGenTxId = txId tx`` for the
  example transaction (``unstable-shelley-testlib/Test/Consensus/Shelley/
  Examples.hs:105, :241``), so the ``txId`` of each decoded ``GenTx`` golden
  is the ``GenTxId`` golden of the same era. Byron's does not:
  ``exampleGenTx = ByronTx CC.exampleTxId ...`` pairs the transaction with an
  arbitrary example hash (``unstable-byron-testlib/Test/Consensus/Byron/
  Examples.hs:262-266``), and the 11.2.4 oracle's ``gentx`` id of
  ``GenTx_Byron`` is the hash of the transaction (checked in
  ``tests/mempool/test_mempool_gentx.py``).
* Messages are compared with encodings written out from
  ``encodeTxSubmission2`` (ouroboros-network f4bf3dd0,
  ``ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/TxSubmission2/
  Codec.hs:311-360``; ``Codec.hs`` below), and the decoder's acceptance table
  is ``decodeTxSubmission2``'s ``case (stok, len, key)`` (Codec.hs:394-456).
"""

from __future__ import annotations

import logging
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
from vibe.cardano.network.txsubmission import codec as ts
from vibe.cardano.network.txsubmission.cardano_codec import (
    cardano_codec_tx_submission2,
    decode_node_to_node_gentx,
)
from vibe.cardano.serialization.gentx import (
    GenTx,
    GenTxId,
    decode_gentxid,
    encode_gentx,
    encode_gentxid,
    gentx_id,
)
from vibe.core.protocols.agency import Agency, ProtocolError
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import LARGE_BYTE_LIMIT, SHORT_WAIT, SMALL_BYTE_LIMIT

GOLDEN = (
    Path(__file__).resolve().parents[4]
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2"
)
ERAS = ("Byron", "Shelley", "Allegra", "Mary", "Alonzo", "Babbage", "Conway", "Dijkstra")
SHELLEY_BASED = ERAS[1:]
T = ts.TxSubmissionStateToken
CODEC = cardano_codec_tx_submission2()


def golden(name: str) -> bytes:
    return (GOLDEN / name).read_bytes()


def gentxid(era: str) -> GenTxId:
    value, rest = run_decoder(decode_gentxid, golden(f"GenTxId_{era}"))
    assert rest == b""
    return value


def gentx(era: str) -> GenTx:
    value, rest = run_decoder(decode_node_to_node_gentx, golden(f"GenTx_{era}"))
    assert rest == b""
    return value


# ---------------------------------------------------------------------------
# GenTxId / GenTx: the consensus goldens
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("era", ERAS)
def test_gentxid_golden_decodes_and_reencodes(era: str) -> None:
    """``[era, txid]`` through the hard-fork NS (SerialiseNodeToNode.hs:154-166)."""
    value = gentxid(era)
    assert value.era_index == ERAS.index(era)
    assert len(bytes(value.tx_id)) == 32
    assert encode_gentxid(value) == golden(f"GenTxId_{era}")


@pytest.mark.parametrize("era", ERAS)
def test_gentx_golden_decodes_and_reencodes(era: str) -> None:
    """``[era, #6.24(tx)]`` (Shelley-based) and ``[0, MempoolPayload]`` (Byron)."""
    value = gentx(era)
    assert value.era_index == ERAS.index(era)
    assert encode_gentx(value) == golden(f"GenTx_{era}")


@pytest.mark.parametrize("era", SHELLEY_BASED)
def test_gentx_id_is_the_golden_gentxid(era: str) -> None:
    """``exampleGenTxId = txId tx`` (Shelley/Examples.hs:105, :241): the id the
    writer's ``txId`` gives a decoded ``GenTx`` is the era's ``GenTxId`` golden.
    """
    assert gentx_id(gentx(era)) == gentxid(era)
    assert encode_gentxid(gentx_id(gentx(era))) == golden(f"GenTxId_{era}")


def test_byron_gentxid_golden_carries_its_constructor_tag() -> None:
    """``encodeByronGenTxId`` (Byron/Ledger/Mempool.hs:365-374): ``[0, [0, hash]]``."""
    value = gentxid("Byron")
    assert value.byron_tag == 0
    assert golden("GenTxId_Byron")[:4] == bytes.fromhex("82008200")


def test_gentxid_equality_and_order_ignore_the_era() -> None:
    """``Eq``/``Ord`` of ``OneEraGenTxId`` compare the raw hash only
    (AcrossEras.hs:449-463; OptimizedTxIdComparison.hs:56-133).

    The Allegra..Babbage goldens share one hash, as do Conway and Dijkstra.
    """
    allegra, mary, conway, dijkstra = (
        gentxid(e) for e in ("Allegra", "Mary", "Conway", "Dijkstra")
    )
    assert allegra.era_index != mary.era_index
    assert allegra == mary and hash(allegra) == hash(mary)
    assert conway == dijkstra
    assert {allegra, mary, conway, dijkstra} == {allegra, conway}
    ordered = sorted([gentxid(e) for e in ERAS])
    assert [bytes(t.tx_id) for t in ordered] == sorted(bytes(t.tx_id) for t in ordered)


def test_unknown_era_index_is_rejected() -> None:
    """``decodeNS``: an index past the last era fails (AcrossEras.hs:140-158)."""
    bad = bytes([0x82, 0x08]) + golden("GenTxId_Conway")[2:]
    with pytest.raises(CodecError):
        run_decoder(decode_gentxid, bad)


def test_shelley_txid_of_the_wrong_size_fails_the_packed_bytes_guard() -> None:
    """``packedBytesSizeGuard`` (cardano-base PackedBytes/Internal.hs:391-399): a decode
    failure. The text is ``decode_gentxid``'s, not Haskell's "Number of bytes
    mismatch. Expected 32 number of bytes, but got 31" (error text only: a held-off
    row of m7.8.7d, owner M7.1.13).
    """
    bad = bytes([0x82, 0x06, 0x58, 0x1F]) + bytes(31)
    with pytest.raises(CodecError):
        run_decoder(decode_gentxid, bad)


def test_shelley_txid_indefinite_bytes_only_from_dijkstra() -> None:
    """``decodeBytes`` takes indefinite strings from version 12 (Decoder.hs:358-363);
    ``fromEraCBOR`` reads at ``eraProtVerLow``: Conway 9, Dijkstra 12.
    """
    chunks = bytes([0x5F, 0x50]) + bytes(16) + bytes([0x50]) + bytes(16) + bytes([0xFF])
    with pytest.raises(CodecError):
        run_decoder(decode_gentxid, bytes([0x82, 0x06]) + chunks)
    value, rest = run_decoder(decode_gentxid, bytes([0x82, 0x07]) + chunks)
    assert rest == b"" and bytes(value.tx_id) == bytes(32)


def test_byron_txid_tag_and_hash_size_are_checked() -> None:
    """``decodeByronGenTxId`` (Byron/Ledger/Mempool.hs:376-386) and
    ``DecCBOR AbstractHash`` (cardano-ledger byron Hashing.hs:155-167).
    """
    hash32 = bytes([0x58, 0x20]) + bytes(32)
    for tag in range(4):
        value, _ = run_decoder(decode_gentxid, bytes([0x82, 0x00, 0x82, tag]) + hash32)
        assert value.byron_tag == tag
    with pytest.raises(CodecError):
        run_decoder(decode_gentxid, bytes([0x82, 0x00, 0x82, 0x04]) + hash32)
    with pytest.raises(CodecError, match="AbstractHash"):
        run_decoder(decode_gentxid, bytes([0x82, 0x00, 0x82, 0x00, 0x58, 0x1F]) + bytes(31))
    with pytest.raises(CodecError):
        run_decoder(decode_gentxid, bytes([0x82, 0x00, 0x83, 0x00]) + hash32 + b"\x00")


def test_shelley_gentx_must_be_cbor_in_cbor() -> None:
    """``unwrapCBORinCBOR``: tag 24 around a byte string (Shelley/Ledger/Mempool.hs:285-290)."""
    inner = golden("GenTx_Conway")[2:]
    assert inner[:2] == bytes([0xD8, 0x18])
    untagged = bytes([0x82, 0x06]) + inner[2:]
    with pytest.raises(CodecError):
        run_decoder(decode_node_to_node_gentx, untagged)


# ---------------------------------------------------------------------------
# Messages carrying the goldens, against encodeTxSubmission2
# ---------------------------------------------------------------------------

SIZE_300 = bytes([0x19, 0x01, 0x2C])  # encodeWord32 300


@pytest.mark.parametrize("era", ERAS)
def test_reply_tx_ids_with_golden_txids_is_byte_identical(era: str) -> None:
    """``MsgReplyTxIds``: ``[1, [_ [txid, word32], ...]]`` (Codec.hs:328-342)."""
    gid = golden(f"GenTxId_{era}")
    expected = (
        bytes([0x82, 0x01, 0x9F, 0x82])
        + gid
        + SIZE_300
        + bytes([0x82])
        + gid
        + b"\x18\x2a"
        + b"\xff"
    )
    msg = ts.MsgReplyTxIds(((gentxid(era), 300), (gentxid(era), 42)))
    assert CODEC.encode(msg) == expected
    decoded = CODEC.decode(expected)
    assert decoded == msg
    assert [t.era_index for t, _ in decoded.txids] == [ERAS.index(era)] * 2


@pytest.mark.parametrize("era", ERAS)
def test_request_txs_with_golden_txids_is_byte_identical(era: str) -> None:
    """``MsgRequestTxs``: ``[2, [_ txid, ...]]`` (Codec.hs:344-348)."""
    gid = golden(f"GenTxId_{era}")
    expected = bytes([0x82, 0x02, 0x9F]) + gid + b"\xff"
    msg = ts.MsgRequestTxs((gentxid(era),))
    assert CODEC.encode(msg) == expected
    assert CODEC.decode(expected) == msg


@pytest.mark.parametrize("era", ERAS)
def test_reply_txs_with_golden_txs_is_byte_identical(era: str) -> None:
    """``MsgReplyTxs``: ``[3, [_ tx, ...]]`` (Codec.hs:350-354)."""
    gtx = golden(f"GenTx_{era}")
    expected = bytes([0x82, 0x03, 0x9F]) + gtx + gtx + b"\xff"
    msg = ts.MsgReplyTxs((gentx(era), gentx(era)))
    assert CODEC.encode(msg) == expected
    decoded = CODEC.decode(expected)
    assert decoded == msg
    assert gentx_id(decoded.txs[0]) == gentx_id(gentx(era))


@pytest.mark.parametrize(
    ("msg", "hex_"),
    [
        (ts.MsgInit(), "8106"),  # Codec.hs:316-318
        (ts.MsgRequestTxIds(True, 0, 3), "8400f50003"),  # Codec.hs:320-326
        (ts.MsgRequestTxIds(False, 2, 3), "8400f40203"),
        (ts.MsgRequestTxIds(False, 300, 65535), "8400f419012c19ffff"),  # encodeWord16
        (ts.MsgReplyTxIds(()), "82019fff"),
        (ts.MsgRequestTxs(()), "82029fff"),
        (ts.MsgReplyTxs(()), "82039fff"),
        (ts.MsgDone(), "8104"),  # Codec.hs:356-358
    ],
)
def test_fixed_messages_match_encode_tx_submission2(msg: object, hex_: str) -> None:
    assert CODEC.encode(msg).hex() == hex_
    assert CODEC.decode(bytes.fromhex(hex_)) == msg


def test_net18_44_and_84_byte_reply_tx_ids_decode() -> None:
    """NET-18: the 44- and 84-byte tx-submission messages the preview host's
    peers sent, which the old decoder failed on, are the size of a
    ``MsgReplyTxIds`` with one or two Conway ``GenTxId``s and a size of
    256..65535 bytes. Built from the Conway golden, both decode in either
    ``StTxIds`` token and through the runner-facing :meth:`decode`.
    """
    gid = golden("GenTxId_Conway")
    one = bytes([0x82, 0x01, 0x9F, 0x82]) + gid + SIZE_300 + b"\xff"
    two = bytes([0x82, 0x01, 0x9F]) + (bytes([0x82]) + gid + SIZE_300) * 2 + b"\xff"
    assert (len(one), len(two)) == (44, 84)
    for data, n in ((one, 1), (two, 2)):
        for stok in (T.StTxIdsBlocking, T.StTxIdsNonBlocking):
            msg, rest = CODEC.decode_in(stok, data)
            assert rest == b"" and len(msg.txids) == n
            assert all(t == gentxid("Conway") and size == 300 for t, size in msg.txids)
        assert CODEC.decode(data).txids[0][0].era_index == 6


# ---------------------------------------------------------------------------
# decodeTxSubmission2's table (Codec.hs:394-456)
# ---------------------------------------------------------------------------

#: One message per (len, key) of the protocol, with opaque-free payloads.
SAMPLES = {
    "MsgInit": "8106",
    "MsgRequestTxIds": "8400f50003",
    "MsgReplyTxIds": "82019fff",
    "MsgRequestTxs": "82029fff",
    "MsgReplyTxs": "82039fff",
    "MsgDone": "8104",
}

#: ``(stok, len, key)`` cases Haskell accepts (Codec.hs:395-439).
ACCEPTED = {
    (T.StInit, "MsgInit"),
    (T.StIdle, "MsgRequestTxIds"),
    (T.StTxIdsBlocking, "MsgReplyTxIds"),
    (T.StTxIdsNonBlocking, "MsgReplyTxIds"),
    (T.StIdle, "MsgRequestTxs"),
    (T.StTxs, "MsgReplyTxs"),
    (T.StTxIdsBlocking, "MsgDone"),
}
ACTIVE = (T.StInit, T.StIdle, T.StTxIdsBlocking, T.StTxIdsNonBlocking, T.StTxs)


@pytest.mark.parametrize("stok", ACTIVE, ids=lambda s: s.value)
@pytest.mark.parametrize("name", SAMPLES)
def test_decode_accepts_exactly_haskells_cases(stok: ts.TxSubmissionStateToken, name: str) -> None:
    data = bytes.fromhex(SAMPLES[name])
    if (stok, name) == (T.StTxIdsBlocking, "MsgReplyTxIds"):
        # The empty list is the one blocking reply Haskell refuses (Codec.hs:425).
        with pytest.raises(CodecError, match="MsgReplyTxIds: empty list not permitted"):
            CODEC.decode_in(stok, data)
        return
    if (stok, name) in ACCEPTED:
        msg, rest = CODEC.decode_in(stok, data)
        assert type(msg).__name__ == name and rest == b""
        return
    term = cbor2.loads(data)
    agency = "ClientHasAgency" if ts.token_agency(stok) is Agency.Client else "ServerHasAgency"
    expected = (
        f"codecTxSubmission2 ({agency}, {stok.value}) unexpected key ({term[0]}, {len(term)})"
    )
    with pytest.raises(CodecError) as info:
        CODEC.decode_in(stok, data)
    assert expected in str(info.value)


@pytest.mark.parametrize("hex_", SAMPLES.values())
def test_an_indefinite_message_array_is_rejected(hex_: str) -> None:
    """``decodeListLen`` (Codec.hs:392) fails on an indefinite array head."""
    definite = bytes.fromhex(hex_)
    indefinite = b"\x9f" + definite[1:] + b"\xff"
    for stok in ACTIVE:
        with pytest.raises(CodecError):
            CODEC.decode_in(stok, indefinite)
    with pytest.raises(CodecError):
        CODEC.decode(indefinite)


def test_nonempty_blocking_reply_is_accepted() -> None:
    data = bytes([0x82, 0x01, 0x9F, 0x82]) + golden("GenTxId_Shelley") + b"\x01\xff"
    msg, _ = CODEC.decode_in(T.StTxIdsBlocking, data)
    assert msg.txids == ((gentxid("Shelley"), 1),)


@pytest.mark.parametrize("definite", ["820180", "820280", "820380"])
def test_definite_lists_are_rejected(definite: str) -> None:
    """The lists are read with ``decodeListLenIndef`` (Codec.hs:408, :428, :433)."""
    for stok in ACTIVE:
        with pytest.raises(CodecError):
            CODEC.decode_in(stok, bytes.fromhex(definite))


def test_reply_tx_ids_pair_must_have_length_two_and_a_word32() -> None:
    """``decodeListLenOf 2; decodeTxId; decodeWord32`` (Codec.hs:411-414)."""
    gid = golden("GenTxId_Shelley")
    with pytest.raises(CodecError):
        CODEC.decode_in(
            T.StTxIdsNonBlocking, bytes([0x82, 0x01, 0x9F, 0x83]) + gid + b"\x01\x01\xff"
        )
    too_big = bytes([0x1B]) + (1 << 32).to_bytes(8, "big")
    with pytest.raises(CodecError):
        CODEC.decode_in(
            T.StTxIdsNonBlocking, bytes([0x82, 0x01, 0x9F, 0x82]) + gid + too_big + b"\xff"
        )


def test_request_counts_are_word16() -> None:
    """``decodeWord16`` (Codec.hs:399-400): 65536 does not fit."""
    with pytest.raises(CodecError):
        CODEC.decode_in(T.StIdle, bytes.fromhex("8400f5001a00010000"))


def test_done_state_is_not_active() -> None:
    """``(SingDone, _, _) -> notActiveState stok`` (Codec.hs:441)."""
    with pytest.raises(ProtocolError):
        CODEC.decode_in(T.StDone, bytes.fromhex("8104"))


def test_runner_decode_logs_the_raw_hex_on_failure(caplog: pytest.LogCaptureFixture) -> None:
    """NET-18 asks for the bytes of every failed decode."""
    bad = bytes([0x82, 0x01, 0x9F, 0x82, 0x82, 0x06, 0x41, 0x00, 0x01, 0xFF])
    with caplog.at_level(logging.WARNING), pytest.raises(CodecError):
        CODEC.decode(bad)
    assert bad.hex() in caplog.text
    with caplog.at_level(logging.WARNING), pytest.raises(CodecError):
        CODEC.decode(bytes.fromhex("8105"))
    assert "8105" in caplog.text


def test_runner_decode_rejects_trailing_bytes() -> None:
    with pytest.raises(CodecError, match="trailing"):
        CODEC.decode(bytes.fromhex("810600"))


# ---------------------------------------------------------------------------
# Protocol, limits
# ---------------------------------------------------------------------------


def test_agency_is_type_hs_state_agency() -> None:
    """``type StateAgency`` (Type.hs:291-295)."""
    S = ts.TxSubmissionState
    assert {s: ts.state_agency(s) for s in S} == {
        S.StInit: Agency.Client,
        S.StIdle: Agency.Server,
        S.StTxIds: Agency.Client,
        S.StTxs: Agency.Client,
        S.StDone: Agency.Nobody,
    }


def test_state_token_follows_the_blocking_style_of_the_request() -> None:
    protocol = ts.TxSubmissionProtocol()
    S = ts.TxSubmissionState
    assert protocol.state_token(S.StTxIds, ts.MsgRequestTxIds(True, 0, 1)) is T.StTxIdsBlocking
    assert protocol.state_token(S.StTxIds, ts.MsgRequestTxIds(False, 0, 1)) is T.StTxIdsNonBlocking
    assert protocol.state_token(S.StIdle, ts.MsgInit()) is T.StIdle


def test_limits_are_codec_hs() -> None:
    """``byteLimitsTxSubmission2`` (Codec.hs:54-59), ``timeLimitsTxSubmission2`` (:83-88)."""
    size = ts.byte_limits_tx_submission2()
    time = ts.time_limits_tx_submission2()
    assert [size.size_limit_for_state(s) for s in ACTIVE] == [
        SMALL_BYTE_LIMIT,
        SMALL_BYTE_LIMIT,
        LARGE_BYTE_LIMIT,
        LARGE_BYTE_LIMIT,
        LARGE_BYTE_LIMIT,
    ]
    assert [time.time_limit_for_state(s) for s in ACTIVE] == [
        None,
        None,
        None,
        SHORT_WAIT,
        SHORT_WAIT,
    ]
    with pytest.raises(ProtocolError):
        size.size_limit_for_state(T.StDone)
    with pytest.raises(ProtocolError):
        time.time_limit_for_state(T.StDone)
