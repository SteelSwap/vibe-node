"""Transaction-part slices over a chunked Plutus bignum (m7.1.12c).

plutus-core's ``encodeInteger`` writes an integer above 64 bytes as tag 2/3
over an *indefinite* byte string of 64-byte chunks (``c2 5f 58 40 ... ff``,
plutus 261766ad ``PlutusCore/Data.hs`` Note [The 64-byte limit]), and
``decodeData``'s ``decodeBoundedBigInteger`` reads it back (Data.hs:232-246,
``TypeBytesIndef``). cborg's ``decodeTerm`` refuses a bignum over anything but
a definite byte string, so a part sliced with ``decodeTerm`` rules refused
bytes that Haskell's era decoders accept.

Haskell takes each part of a block body with ``withSlice`` over the era's
typed part decoders (cardano-ledger 8af7a3a9,
``Shelley/BlockBody/Internal.hs:258-265``,
``Alonzo/BlockBody/Internal.hs:222-232``), and ``extractTx`` (consensus
88ae3dbc ``Shelley/Ledger/Forge.hs:78-79``) reads no CBOR at all. So the
slice extent is RFC 8949 well-formedness (``block_body._skip``) and content
is judged by the era part decoders, never by ``decodeTerm``.

Evidence:

* **Haskell-adopted chain**: the public preview Babbage block at slot
  7995211 (header hash ``89340fd7...a416``), as an 11.2.4 node wrote it to
  ImmutableDB chunk 01850 (offset 747928, 4476 bytes;
  ``tests/ledger/golden/chunked_bignum/preview-01850-126.block.cbor``). Its
  second transaction's redeemer carries ``c2 5f 58 40`` at witness byte 112. Every hash it commits to (its
  header hash, the body hash and size in its header) must come out of the
  slices.
* **Oracle verdicts** (pinned ``vibe-node/ledger-oracle:11.2.4``, frozen
  below, re-asked by the ``oracle`` test): both of its transactions decode as
  Babbage and Conway ``tx`` with the tx ids below, and a crafted Conway
  transaction with a chunked bignum in a datum and in a redeemer (``c2 5f 41
  05 ff`` and a 66-byte integer) decodes too.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import DecoderError, Version
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.binary.term import decode_term
from vibe.cardano.ledger.eras import block as lb
from vibe.cardano.ledger.eras.alonzo.block_body import (
    AlonzoSegWitTx,
    decode_alonzo_block_body,
    mk_alonzo_block_body,
)
from vibe.cardano.ledger.eras.shelley.block_body import RAW_TX_PARTS, SegWitTx, raw_item

FIXTURE = (
    Path(__file__).resolve().parents[1] / "golden/chunked_bignum/preview-01850-126.block.cbor"
)
DISK = FIXTURE.read_bytes()
DISK_SHA256 = "55381cc4f481baf5eb16236f1ed1f3d4eb898be377993f0ef83c2e50261fad2c"
HEADER_HASH = "89340fd7f80d2224b020495a8f34c88985e196e9a34159832c8c110de4d5a416"
BODY_HASH = "30bac76e09768312fd236ca3eb705ef2be04ec520c29426a8370a5d3bae2d6c3"
SLOT = 7995211
BABBAGE_INDEX = 5  # NS index; disk tag 6
#: Haskell's tx ids of the block's transactions (oracle ``tx``, Babbage and Conway).
TX_IDS = (
    "d06f8c4f872d51df786d633f7af417b3d766013a0f6418d5c4b28c297a2567ea",
    "2977beac931e5f9d851ff421e70b0d7681aa056842d366ce003080c53e5e1bf9",
)
#: Haskell's tx id of :func:`_crafted_conway_tx` (oracle ``tx``, Conway at 9.0 and 10.0).
CRAFTED_TX_ID = "04ee7879a6746b62733f27a1c289a6f3bc13f09dcbf6937917e9c1bb7c765043"
CHUNKED = bytes.fromhex("c25f5840")

ERA_BLOCK = DISK[2:]  # the disk encoding is ``[6, era block]``: 0x82 0x06


def _block() -> lb.Block:
    return decode_full(
        lb.era_version("Babbage"), "Block", lambda d: lb.decode_block(d, "Babbage"), ERA_BLOCK
    )


def _tx(body: bytes, wits: bytes, aux: bytes | None) -> bytes:
    return b"\x84" + body + wits + b"\xf5" + (b"\xf6" if aux is None else aux)


def _block_txs() -> list[bytes]:
    body = _block().block_body
    return [
        _tx(b, w, a) for b, w, a in zip(body.abb_tx_bodies, body.abb_tx_wits, body.abb_tx_aux_data)
    ]


def _bstr(b: bytes) -> bytes:
    assert len(b) < 256
    return (bytes([0x40 + len(b)]) if len(b) < 24 else bytes([0x58, len(b)])) + b


#: plutus-core's ``encodeInteger`` of a 66-byte integer: tag 2 over 64 + 2 byte chunks.
BIG = (1 << 520) + 12345
_BIG_BYTES = BIG.to_bytes(66, "big")
CHUNKED_BIG = b"\xc2\x5f" + _bstr(_BIG_BYTES[:64]) + _bstr(_BIG_BYTES[64:]) + b"\xff"
#: ``5`` as a one-chunk indefinite bignum: well-formed, ``decodeData`` accepts it.
CHUNKED_FIVE = bytes.fromhex("c25f4105ff")


def _crafted_parts() -> tuple[bytes, bytes]:
    """A Conway body and a witness set with chunked bignums in a datum and a redeemer."""
    txin = b"\x82" + _bstr(b"\x11" * 32) + b"\x00"
    out = b"\x82" + _bstr(b"\x60" + b"\x22" * 28) + b"\x1a\x00\x1e\x84\x80"
    body = (
        b"\xa4\x00\x81" + txin + b"\x01\x81" + out + b"\x02\x1a\x00\x03\x0d\x40"
        b"\x0b" + _bstr(b"\x33" * 32)
    )
    datum = b"\xd8\x79\x9f" + CHUNKED_BIG + b"\xff"  # Constr 0 [I BIG]
    redeemer = b"\xd8\x79\x9f" + CHUNKED_FIVE + CHUNKED_BIG + b"\xff"  # Constr 0 [I 5, I BIG]
    # Conway map-form redeemers: {[Spend, 0]: [data, [mem, steps]]}
    redeemers = b"\xa1\x82\x00\x00\x82" + redeemer + b"\x82\x19\x03\xe8\x1a\x00\x01\x86\xa0"
    wits = b"\xa2\x04\x81" + datum + b"\x05" + redeemers
    return body, wits


def _crafted_conway_tx() -> bytes:
    return _tx(*_crafted_parts(), None)


# ---------------------------------------------------------------------------
# The fixture
# ---------------------------------------------------------------------------


def test_fixture_is_the_chunk_01850_block() -> None:
    assert len(DISK) == 4476
    assert hashlib.sha256(DISK).hexdigest() == DISK_SHA256
    assert DISK[:2] == b"\x82\x06"


def test_decode_term_refuses_the_redeemer() -> None:
    """Why the slice rule matters: cborg ``decodeTerm`` rules refuse the chunked bignum."""
    wits = _block().block_body.abb_tx_wits[1]
    assert wits[112:116] == CHUNKED
    with pytest.raises(DecoderError, match="expected integer"):
        decode_full(Version(7), "TxWits", lambda d: decode_term(d, build=False), wits)
    with pytest.raises(DecoderError, match="expected integer"):
        decode_full(Version(9), "Data", lambda d: decode_term(d, build=False), CHUNKED_FIVE)


# ---------------------------------------------------------------------------
# Block decode with the default RAW_TX_PARTS
# ---------------------------------------------------------------------------


def test_decode_block_raw_parts_accepts_the_block_and_its_hashes() -> None:
    blk = _block()
    body = blk.block_body
    hb = blk.block_header.body
    assert hb.slot_no == SLOT
    assert body.hash.hex() == BODY_HASH == bytes(hb.body_hash).hex()
    assert body.size == hb.body_size
    assert hashlib.blake2b(blk.block_header.memo.original_bytes, digest_size=32).hexdigest() == (
        HEADER_HASH
    )
    assert tuple(hashlib.blake2b(b, digest_size=32).hexdigest() for b in body.abb_tx_bodies) == (
        TX_IDS
    )
    # The slices are the block's own bytes: re-encoding the block replays them.
    assert serialize_encoding(lb.era_version("Babbage"), lambda e: lb.encode_block(e, blk)) == (
        ERA_BLOCK
    )
    assert body.abb_tx_wits[1] in ERA_BLOCK


def test_raw_item_slices_a_chunked_bignum() -> None:
    for item in (CHUNKED_FIVE, CHUNKED_BIG):
        assert decode_full(Version(9), "Data", raw_item, item) == item


def test_raw_tx_parts_still_refuses_a_cut_item() -> None:
    """The slice extent is still enforced: a part cut inside the bignum ends input."""
    for cut in (CHUNKED_BIG[:-1], CHUNKED_BIG[:10]):
        with pytest.raises(DecoderError, match="end of input"):
            decode_full(Version(9), "Data", RAW_TX_PARTS.wits, cut)


def test_strict_disk_decode_accepts_the_block() -> None:
    """The verdict path agrees with the oracle's ``disk-block`` ok: the era part decoders read it."""
    from vibe.cardano.serialization import cardano_block as cb

    lb.register_block_decoders()
    blk, value = decode_full(Version(0), "CardanoBlock", cb.decode_disk_block_strict, DISK)
    assert blk.raw == ERA_BLOCK
    assert hashlib.blake2b(value.block_header.memo.original_bytes, digest_size=32).hexdigest() == (
        HEADER_HASH
    )
    assert value.block_body.abb_tx_wits == _block().block_body.abb_tx_wits


def test_every_raw_part_slices_without_judging_content() -> None:
    """Body, witnesses and auxiliary data alike: well-formedness only, as ``_skip`` (m7.1.12c review).

    ``c2 5f 41 05 ff`` is well-formed and refused by ``decodeTerm``; in the
    auxiliary data it is content the era decoder refuses, not the slicer.
    """
    for parts in (
        (CHUNKED_FIVE, b"\xa0", None),
        (b"\xa0", CHUNKED_FIVE, None),
        (b"\xa0", b"\xa0", CHUNKED_FIVE),
    ):
        seg = AlonzoSegWitTx.from_tx_bytes(_tx(*parts))
        assert (seg.body, seg.wits, seg.aux_data) == parts
        shelley = SegWitTx.from_tx_bytes(b"\x83" + parts[0] + parts[1] + (parts[2] or b"\xf6"))
        assert (shelley.body, shelley.wits, shelley.aux_data) == parts
        v = lb.era_version("Babbage")
        group = b"".join(mk_alonzo_block_body([seg], v).segments())
        raw = decode_full(v, "BlockBody", decode_alonzo_block_body, group)
        assert (raw.abb_tx_bodies, raw.abb_tx_wits, raw.abb_tx_aux_data) == tuple(
            (p,) for p in parts
        )


def test_get_header_of_the_raw_cardano_block() -> None:
    from vibe.cardano.consensus.ledger.extended import _get_header
    from vibe.cardano.serialization.cardano_block import CardanoBlock

    hdr = _get_header(CardanoBlock(BABBAGE_INDEX, ERA_BLOCK))
    assert hdr.era_index == BABBAGE_INDEX
    assert bytes(hdr.header.shelley_header_hash).hex() == HEADER_HASH


# ---------------------------------------------------------------------------
# Transactions split into their parts
# ---------------------------------------------------------------------------


def test_alonzo_seg_wit_tx_splits_the_block_transactions() -> None:
    body = _block().block_body
    for i, tx in enumerate(_block_txs()):
        seg = AlonzoSegWitTx.from_tx_bytes(tx)
        assert seg.body == body.abb_tx_bodies[i]
        assert seg.wits == body.abb_tx_wits[i]
        assert seg.aux_data == body.abb_tx_aux_data[i]
        assert seg.is_valid
        assert hashlib.blake2b(seg.body, digest_size=32).hexdigest() == TX_IDS[i]
    assert AlonzoSegWitTx.from_tx_bytes(_block_txs()[1]).wits[112:116] == CHUNKED


def test_seg_wit_tx_splits_a_shelley_shaped_transaction() -> None:
    body = _block().block_body
    tx = b"\x83" + body.abb_tx_bodies[1] + body.abb_tx_wits[1] + b"\xf6"
    seg = SegWitTx.from_tx_bytes(tx)
    assert (seg.body, seg.wits, seg.aux_data) == (body.abb_tx_bodies[1], body.abb_tx_wits[1], None)


def test_forge_extract_tx_accepts_the_transactions() -> None:
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.forge.block import _extract_tx

    for tx in (*_block_txs(), _crafted_conway_tx()):
        assert _extract_tx(tx, CardanoEra.CONWAY) == AlonzoSegWitTx.from_tx_bytes(tx)


def test_crafted_conway_tx_parts_and_body_round_trip() -> None:
    body, wits = _crafted_parts()
    seg = AlonzoSegWitTx.from_tx_bytes(_crafted_conway_tx())
    assert (seg.body, seg.wits, seg.is_valid, seg.aux_data) == (body, wits, True, None)
    assert hashlib.blake2b(seg.body, digest_size=32).hexdigest() == CRAFTED_TX_ID
    assert CHUNKED_FIVE in seg.wits and CHUNKED_BIG in seg.wits

    v = lb.era_version("Conway")
    blk_body = mk_alonzo_block_body([seg], v)
    group = b"".join(blk_body.segments())
    raw = decode_full(v, "BlockBody", decode_alonzo_block_body, group)
    assert raw.abb_tx_wits == (wits,)
    assert raw.abb_hash == blk_body.abb_hash


def test_crafted_conway_body_through_the_era_part_decoders() -> None:
    """The content judgement is the era decoders': Conway's ``TX_PARTS`` accept it too."""
    from vibe.cardano.ledger.eras.conway.block_body import TX_PARTS

    v = lb.era_version("Conway")
    seg = AlonzoSegWitTx.from_tx_bytes(_crafted_conway_tx())
    blk_body = mk_alonzo_block_body([seg], v)
    group = b"".join(blk_body.segments())
    typed = decode_full(v, "BlockBody", lambda d: decode_alonzo_block_body(d, TX_PARTS), group)
    assert typed.abb_tx_wits == (seg.wits,)
    assert typed.abb_hash == blk_body.abb_hash


# ---------------------------------------------------------------------------
# The live oracle
# ---------------------------------------------------------------------------


@pytest.mark.oracle
def test_frozen_verdicts_are_haskells() -> None:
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
        for era in ("babbage", "conway"):
            for tx, txid in zip(_block_txs(), TX_IDS):
                a = oracle.decode_detailed("tx", tx, era=era, protocol_version=None)
                assert a.ok and a.hash is not None and a.hash.hex() == txid
        for pv in ((9, 0), (10, 0)):
            a = oracle.decode_detailed(
                "tx", _crafted_conway_tx(), era="conway", protocol_version=pv
            )
            assert a.ok and a.hash is not None and a.hash.hex() == CRAFTED_TX_ID
        a = oracle.decode_detailed("disk-block", DISK, era="babbage", protocol_version=None)
        assert a.ok and a.hash is not None and a.hash.hex() == HEADER_HASH
