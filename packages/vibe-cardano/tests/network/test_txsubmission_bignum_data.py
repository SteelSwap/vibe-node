"""TxSubmission2 ``GenTx`` carrying plutus ``Data`` bignums over indefinite chunks.

plutus-core writes an integer above 64 bytes as a bignum tag over an
indefinite chunked byte string (``c2 5f 58 40 ... ff``, Note [Evading the
64-byte limit]), and its ``decodeData`` reads it back
(``decodeBoundedBigInteger``, plutus 261766ad
``plutus-core/plutus-core/src/PlutusCore/Data.hs:232-245``). cborg's
``decodeTerm`` refuses that form ("expected integer"), so a codec that skips
transaction fields with ``decodeTerm``'s rules refuses a transaction Haskell's
N2N ``GenTx`` decoder accepts (``unwrapCBORinCBOR (eraDecoder (runAnnotator <$>
decCBOR))``, ouroboros-consensus 88ae3dbc ``Shelley/Ledger/Mempool.hs:285-290``,
the ``AlonzoTx`` decoder of cardano-ledger 8af7a3a9
``eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Tx.hs:587``) and tears the whole
connection down.

The real case is preview Babbage block 376687 (slot 7995211, hash
``89340fd7...``, block 126 of ImmutableDB chunk 01850, public chain data in
``tests/ledger/golden/chunked_bignum/preview-01850-126.block.cbor``): its
second transaction has such a datum in its witness set. The synthetic Conway transactions put one in a redeemer and a
datum. Haskell's verdicts and TxIds are the pinned 11.2.4 ledger oracle's
(``gentx`` kind, image ID ``sha256:0d75268a...``, 2026-12-27), frozen here and
re-asked live by the ``oracle`` test.

Since m7.8.7d the N2N codec decodes each ``GenTx`` with the era's production
ledger decoder (:func:`~vibe.cardano.network.txsubmission.cardano_codec.
decode_node_to_node_gentx`), which reads ``Data`` with ``decodeData``'s rules
and frames the other parts as well-formed CBOR (M7.1.12c), so these are its
checks now; M7.1.12c wrote them against the interim envelope codec.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.reader import CborReader
from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
from vibe.cardano.network.txsubmission import codec as ts
from vibe.cardano.network.txsubmission.cardano_codec import (
    cardano_codec_tx_submission2,
    decode_node_to_node_gentx,
)
from vibe.cardano.serialization.gentx import encode_gentx
from vibe.core.protocols.codec import CodecError

BLOCK = (
    Path(__file__).resolve().parents[1]
    / "ledger/golden/chunked_bignum/preview-01850-126.block.cbor"
)
BLOCK_HASH = "89340fd7f80d2224b020495a8f34c88985e196e9a34159832c8c110de4d5a416"
CODEC = cardano_codec_tx_submission2()
_BABBAGE = 5
_CONWAY = 6
_DIJKSTRA = 7


def _blake(b: bytes) -> bytes:
    return hashlib.blake2b(b, digest_size=32).digest()


def _bstr(b: bytes) -> bytes:
    n = len(b)
    if n < 24:
        return bytes([0x40 + n]) + b
    if n < 256:
        return bytes([0x58, n]) + b
    return bytes([0x59]) + n.to_bytes(2, "big") + b


def _gentx(era_index: int, tx: bytes) -> bytes:
    """``[era, #6.24(tx)]`` (``encodeNS`` of ``wrapCBORinCBOR``)."""
    return bytes([0x82, era_index, 0xD8, 0x18]) + _bstr(tx)


def _block_parts() -> tuple[bytes, list[bytes], list[bytes], bytes, bytes, bytes]:
    """The disk block's header, tx bodies, witness sets, aux map and invalid list, as stored."""
    raw = BLOCK.read_bytes()
    r = CborReader(raw)

    def item() -> bytes:
        start = r.offset()
        r.skip_well_formed()
        return raw[start : r.offset()]

    def array() -> tuple[bytes, list[bytes]]:
        start = r.offset()
        n = r.decode_list_len()
        items = [item() for _ in range(n)]
        return raw[start : r.offset()], items

    assert r.decode_list_len() == 2
    assert r.decode_word() == 6  # the disk tag of a Babbage block
    assert r.decode_list_len() == 5
    header = item()
    bodies_raw, bodies = array()
    wits_raw, wits = array()
    aux = item()
    invalid = item()
    assert r.at_end()
    return header, bodies, wits, bodies_raw + wits_raw, aux, invalid


def _header_body_hash(header: bytes) -> bytes:
    """``hbBodyHash``, the eighth field of the Babbage header body."""
    r = CborReader(header)
    assert r.decode_list_len() == 2
    assert r.decode_list_len() == 10
    for _ in range(7):
        r.skip_well_formed()
    return r.decode_bytes()


def _babbage_tx(i: int) -> bytes:
    """Transaction ``i`` of the block as a node gossips it: ``[body, wits, true, null]``.

    The block's ``invalid_transactions`` is empty and only transaction 0 has
    auxiliary data, so transaction 1's flag is true and its aux data null.
    """
    _, bodies, wits, _, _, _ = _block_parts()
    return b"\x84" + bodies[i] + wits[i] + b"\xf5\xf6"


# 65-byte positive and negative integers, as plutus-core writes them.
_BIG = b"\xc2\x5f\x58\x40" + bytes([1]) * 64 + b"\x41\x01\xff"
_NBIG = b"\xc3\x5f\x58\x40" + bytes([2]) * 64 + b"\x41\x03\xff"
_SMALL_CHUNKED = b"\xc2\x5f\x41\x05\xff"  # 5, as one chunk
_CONWAY_BODY = (
    b"\xa3\x00\xd9\x01\x02\x81\x82\x58\x20" + bytes([0xAA]) * 32 + b"\x00\x01\x80\x02\x00"
)


def _conway_tx(redeemer: bytes, datum: bytes = _BIG) -> bytes:
    """``[body, {4: #6.258([datum]), 5: [[0, 0, redeemer, [0, 0]]]}, true, null]``."""
    wits = (
        b"\xa2\x04\xd9\x01\x02\x81" + datum + b"\x05\x81\x84\x00\x00" + redeemer + b"\x82\x00\x00"
    )
    return b"\x84" + _CONWAY_BODY + wits + b"\xf5\xf6"


def _dijkstra_body(datum: bytes) -> bytes:
    """A Dijkstra body whose sub-transaction (key 23) carries ``datum`` in its witnesses.

    No body decoder of 11.2.4 reads plutus ``Data`` outside CBOR-in-CBOR
    except through a Dijkstra sub-transaction (``decodeSubTransactions``,
    cardano-ledger 8af7a3a9 ``eras/dijkstra/impl/src/Cardano/Ledger/Dijkstra/
    TxBody.hs:438-440, :472-476``; the sub-transaction is ``[body, wits,
    aux]``, ``Dijkstra/Tx.hs:184-195``), so this is where the body slice
    itself must pass a bignum over chunks. (A ``Data`` in the
    required-top-level-guards field, key 24, the oracle refuses: "Decoder was
    expected to provide the original ByteString".)
    """
    sub_body = b"\xa2\x00\xd9\x01\x02\x81\x82\x58\x20" + bytes([0xCC]) * 32 + b"\x01\x01\x80"
    sub_tx = b"\x83" + sub_body + b"\xa1\x04\xd9\x01\x02\x81" + datum + b"\xf6"
    return (
        b"\xa4\x00\xd9\x01\x02\x81\x82\x58\x20"
        + bytes([0xAA]) * 32
        + b"\x00\x01\x80\x02\x00\x17\xd9\x01\x02\x81"
        + sub_tx
    )


def _dijkstra_tx(datum: bytes) -> bytes:
    """``[body, {}, true, null]``."""
    return b"\x84" + _dijkstra_body(datum) + b"\xa0\xf5\xf6"


# Haskell's answers (the pinned 11.2.4 ledger oracle, ``gentx`` kind).
ACCEPTED = {
    "preview babbage tx 0": (
        _BABBAGE,
        lambda: _babbage_tx(0),
        "d06f8c4f872d51df786d633f7af417b3d766013a0f6418d5c4b28c297a2567ea",
    ),
    "preview babbage tx 1 (datum c2 5f 58 40 ...)": (
        _BABBAGE,
        lambda: _babbage_tx(1),
        "2977beac931e5f9d851ff421e70b0d7681aa056842d366ce003080c53e5e1bf9",
    ),
    "preview babbage tx 1 as an indefinite array": (
        _BABBAGE,
        lambda: b"\x9f" + _babbage_tx(1)[1:] + b"\xff",
        "2977beac931e5f9d851ff421e70b0d7681aa056842d366ce003080c53e5e1bf9",
    ),
    "conway redeemer c2 5f 41 05 ff, datum 65 bytes": (
        _CONWAY,
        lambda: _conway_tx(_SMALL_CHUNKED),
        "0b742ee2b2ac380c40e3249dd6c9642cd38f9c0dd97b11731291fdf2a6ec3bab",
    ),
    "conway redeemer -(65 bytes), datum 65 bytes": (
        _CONWAY,
        lambda: _conway_tx(_NBIG),
        "0b742ee2b2ac380c40e3249dd6c9642cd38f9c0dd97b11731291fdf2a6ec3bab",
    ),
    "dijkstra sub-tx datum 65 bytes (in the body)": (
        _DIJKSTRA,
        lambda: _dijkstra_tx(_BIG),
        "89f3748fceb43fa15bbcc86cc029f3eb9f6b9998483d7e5b007c1599788d71ae",
    ),
    "dijkstra sub-tx datum c2 5f 41 05 ff (in the body)": (
        _DIJKSTRA,
        lambda: _dijkstra_tx(_SMALL_CHUNKED),
        "11cda41d99a6a962f27cd76eba67cc6853eedfb1a774b991f17af5080b56815c",
    ),
}

# ``0xf8 0x10`` where Haskell reads ``Data``: refused by Haskell and by vibe.
REFUSED = (
    (_CONWAY, lambda: _conway_tx(_SMALL_CHUNKED, datum=b"\xf8\x10")),
    (_DIJKSTRA, lambda: _dijkstra_tx(b"\xf8\x10")),
)

_CONWAY_WITS = b"\xa1\x04\xd9\x01\x02\x81"  # {4: #6.258([datum])}
_SHELLEY_BODY = b"\xa4\x00\x81\x82\x58\x20" + bytes([0xAA]) * 32 + b"\x00\x01\x80\x02\x00\x03\x01"

# The other items the well-formed skip refuses, each where a transaction
# decoder reads it: the oracle's error, then vibe's. A two-byte simple value is
# no Bool to Alonzo's ``peekTokenType`` (``Alonzo/Tx.hs:594-599``), so it falls
# to the auxiliary data, which no simple value is (``decodeNullStrictMaybe``);
# Shelley's auxiliary data the same. An indefinite map that ends after a key is
# refused by ``decodeData`` (and by cborg ``decodeTerm``, "unexpected break";
# the build-free ``skip_term`` passed it). A bignum's chunk that is itself an
# indefinite string is refused by ``decodeBoundedBytes``.
REFUSED_BY_BOTH = {
    "conway isValid as f8 14": (
        _CONWAY,
        lambda: b"\x84" + _CONWAY_BODY + _CONWAY_WITS + _BIG + b"\xf8\x14\xf6",
        "Failed to decode AlonzoTxAuxData",
        "invalid two-byte encoding of simple value 20",
    ),
    "conway aux data as f8 16": (
        _CONWAY,
        lambda: b"\x84" + _CONWAY_BODY + _CONWAY_WITS + _BIG + b"\xf5\xf8\x16",
        "Failed to decode AlonzoTxAuxData",
        "invalid two-byte encoding of simple value 22",
    ),
    "shelley aux data as f8 16": (
        1,
        lambda: b"\x83" + _SHELLEY_BODY + b"\xa0\xf8\x16",
        "expected map len or indef",
        "invalid two-byte encoding of simple value 22",
    ),
    "conway datum bf 00 ff (a key without its value)": (
        _CONWAY,
        lambda: b"\x84" + _CONWAY_BODY + _CONWAY_WITS + b"\xbf\x00\xff\xf5\xf6",
        "Unrecognized value of type TypeBreak",
        "missing value for key in indefinite-length map",
    ),
    "conway datum c2 5f 5f ff ff (a chunk that is indefinite)": (
        _CONWAY,
        lambda: b"\x84" + _CONWAY_BODY + _CONWAY_WITS + b"\xc2\x5f\x5f\xff\xff\xf5\xf6",
        "expected bytes",
        "invalid chunk (initial byte 0x5f)",
    ),
}


def test_the_fixture_is_the_preview_block() -> None:
    """The header hash is the block's, and its body hash commits to the stored parts.

    ``hashAlonzoSegWits`` (cardano-ledger 8af7a3a9
    ``eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs``): the
    hash of the four segments' hashes, so the body slices hashed into the
    TxIds below are the bytes the block commits to.
    """
    header, bodies, wits, _, aux, invalid = _block_parts()
    assert _blake(header).hex() == BLOCK_HASH
    raw = BLOCK.read_bytes()
    bodies_seg = raw[raw.index(bodies[0]) - 1 : raw.index(bodies[-1]) + len(bodies[-1])]
    wits_seg = raw[raw.index(wits[0]) - 1 : raw.index(wits[-1]) + len(wits[-1])]
    assert bodies_seg[:1] == b"\x82" and wits_seg[:1] == b"\x82"
    committed = _blake(_blake(bodies_seg) + _blake(wits_seg) + _blake(aux) + _blake(invalid))
    assert committed == _header_body_hash(header)
    assert _blake(bodies[1]).hex() == ACCEPTED["preview babbage tx 1 (datum c2 5f 58 40 ...)"][2]
    # The datum decodeTerm refuses sits in transaction 1's witness set.
    assert b"\xc2\x5f\x58\x40" in wits[1]


# Haskell's re-encoding (``toCBORForMempoolSubmission``, ``Rec AlonzoTx``,
# cardano-ledger 8af7a3a9 ``eras/alonzo/impl/src/Cardano/Ledger/Alonzo/
# Tx.hs:547-554``) writes the four fields as a definite array, so the
# indefinite-array case goes back out as the definite one; the body and the
# witnesses keep their original bytes.
_REENCODED = {
    "preview babbage tx 1 as an indefinite array": lambda: _babbage_tx(1),
}


@pytest.mark.parametrize("name", list(ACCEPTED))
def test_gentx_with_chunked_bignum_data_is_accepted(name: str) -> None:
    """Haskell accepts; vibe's production ``GenTx`` decoder (m7.8.7d) accepts, with
    Haskell's TxId, and writes back Haskell's re-encoding.

    The two Dijkstra cases carry the datum in a sub-transaction (body key 23),
    Dijkstra-only content that vibe's decode-only Dijkstra ``GenTx`` codec
    (m7.1.13b) refuses: the known Dijkstra residual of the upgrade track
    (VNODE-598), strict xfails in ``tests/conformance/divergences/network.toml``.
    """
    era, tx, txid = ACCEPTED[name]
    wire = _gentx(era, tx())
    value, rest = run_decoder(decode_node_to_node_gentx, wire)
    assert rest == b""
    assert value.era_index == era
    assert bytes(value.tx_id).hex() == txid
    expected = _gentx(era, _REENCODED[name]()) if name in _REENCODED else wire
    assert encode_gentx(value) == expected


def test_txid_is_the_hash_of_the_body_slice() -> None:
    """``txIdTx`` (``Shelley/Ledger/Mempool.hs:228-230``): the body's original bytes."""
    value, _ = run_decoder(
        decode_node_to_node_gentx, _gentx(_CONWAY, _conway_tx(_SMALL_CHUNKED))
    )
    assert bytes(value.tx_id) == _blake(_CONWAY_BODY)
    _, bodies, _, _, _, _ = _block_parts()
    for i in range(2):
        value, _ = run_decoder(decode_node_to_node_gentx, _gentx(_BABBAGE, _babbage_tx(i)))
        assert bytes(value.tx_id) == _blake(bodies[i])


def test_reply_txs_carrying_the_preview_tx_decodes() -> None:
    """A whole ``MsgReplyTxs`` with the preview transaction decodes and re-encodes."""
    wire = _gentx(_BABBAGE, _babbage_tx(1))
    expected = bytes([0x82, 0x03, 0x9F]) + wire + _gentx(_CONWAY, _conway_tx(_NBIG)) + b"\xff"
    msg = CODEC.decode(expected)
    assert isinstance(msg, ts.MsgReplyTxs)
    assert [bytes(t.tx_id).hex() for t in msg.txs] == [
        ACCEPTED["preview babbage tx 1 (datum c2 5f 58 40 ...)"][2],
        ACCEPTED["conway redeemer -(65 bytes), datum 65 bytes"][2],
    ]
    assert CODEC.encode(msg) == expected


def test_a_simple_value_haskell_refuses_is_still_refused() -> None:
    """``0xf8 0x10``: ``decodeData`` answers "Unrecognized value of type TypeSimple"
    (the oracle, at byte 76 in the witnesses and 115 in a Dijkstra body); vibe's
    decoder refuses it too, at the same bytes.
    """
    for era, tx in REFUSED:
        with pytest.raises(CodecError, match="invalid two-byte encoding of simple value 16"):
            run_decoder(decode_node_to_node_gentx, _gentx(era, tx()))
    wire = _gentx(_CONWAY, _conway_tx(_SMALL_CHUNKED, datum=b"\xf8\x10"))
    with pytest.raises(CodecError):
        CODEC.decode(bytes([0x82, 0x03, 0x9F]) + wire + b"\xff")


@pytest.mark.parametrize("name", list(REFUSED_BY_BOTH))
def test_what_the_well_formed_skip_refuses_haskell_refuses(name: str) -> None:
    """Each other form the well-formed framing refuses, Haskell (the oracle) refuses too."""
    era, tx, _, vibe = REFUSED_BY_BOTH[name]
    with pytest.raises(CodecError, match=re.escape(vibe)):
        run_decoder(decode_node_to_node_gentx, _gentx(era, tx()))


def test_a_truncated_transaction_still_ends_in_end_of_input() -> None:
    """A transaction cut inside its witness set fails with cborg's ``end of input``.

    Haskell (the oracle) says ``end of input`` too, at the byte where its
    decoder ran out (2927 here); since m7.8.7d vibe's full decoder reports the
    same byte. The offset is diagnostics only: either way the message fails
    and the connection closes.
    """
    tx = _babbage_tx(1)
    cut = tx[: len(tx) - 40]
    with pytest.raises(CodecError, match='2927 "end of input"'):
        run_decoder(decode_node_to_node_gentx, _gentx(_BABBAGE, cut))


@pytest.mark.oracle
def test_frozen_answers_are_the_live_oracles() -> None:
    """The pinned ledger oracle still gives every frozen answer (skips without the image)."""
    from vibe.tools.oracle.ledger import (
        DEFAULT_IMAGE,
        SubprocessLedgerOracle,
        image_available,
        image_id,
        is_pinned,
    )

    if not image_available(DEFAULT_IMAGE) or not is_pinned(image_id(DEFAULT_IMAGE)):
        pytest.skip(f"pinned ledger oracle image {DEFAULT_IMAGE} is not available")
    with SubprocessLedgerOracle() as oracle:
        for era, tx, txid in ACCEPTED.values():
            answer = oracle.decode_detailed("gentx", _gentx(era, tx()))
            assert answer.ok
            assert answer.hash is not None and answer.hash.hex() == txid
        for era, tx in REFUSED:
            refused = oracle.decode_detailed("gentx", _gentx(era, tx()))
            assert not refused.ok
            assert "TypeSimple" in (refused.error or "")
        for era, tx, haskell, _ in REFUSED_BY_BOTH.values():
            refused = oracle.decode_detailed("gentx", _gentx(era, tx()))
            assert not refused.ok
            assert haskell in (refused.error or "")
