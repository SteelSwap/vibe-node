"""``RealPoint`` against ``Ouroboros.Consensus.Block.RealPoint``.

Haskell file: vendor/ouroboros-consensus/ouroboros-consensus/src/
ouroboros-consensus/Ouroboros/Consensus/Block/RealPoint.hs (pin
``release-ouroboros-consensus-5.5.0.0``); ``RealPoint.hs:N`` below means that
file.

The CBOR vectors are derived by hand from the Haskell encoder, which is::

    encodeRealPoint encodeHash (RealPoint s h) =        -- RealPoint.hs:81
      mconcat [ encodeListLen 2, encode s, encodeHash h ] -- RealPoint.hs:82-86

* ``encodeListLen 2`` is the CBOR array head with length 2: ``0x82``.
* ``encode s`` for ``SlotNo`` is ``Word64``'s ``Serialise`` (``SlotNo`` derives
  it newtype-wise, cardano-slotting ``Cardano/Slotting/Slot.hs:38-41``), i.e.
  cborg ``encodeWord64``, which writes the shortest major-type-0 head:
  ``0x00-0x17`` inline, then ``0x18`` + 1 byte, ``0x19`` + 2, ``0x1a`` + 4,
  ``0x1b`` + 8 (big-endian).
* ``encodeHash h`` for the Cardano block is ``OneEraHash``'s ``Serialise``,
  which is ``ShortByteString``'s (``AcrossEras.hs:436-437``): a major-type-2
  byte string, so a 32-byte hash is ``0x58 0x20`` + the 32 bytes.

The decoder (``RealPoint.hs:91-93``) is ``enforceSize "RealPoint" 2`` (cborg
``decodeListLen`` then ``matchSize``), ``decode @SlotNo`` (``decodeWord64``)
and ``decodeHash``. cborg's non-canonical decoders accept non-shortest heads
and reject indefinite-length lists and byte strings.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorSizeMismatch,
)
from vibe.cardano.consensus.block import real_point as rp_mod
from vibe.cardano.consensus.block.real_point import (
    RealPoint,
    block_real_point,
    decode_real_point,
    encode_real_point,
    header_real_point,
    point_to_with_origin_real_point,
    real_point_hash,
    real_point_slot,
    real_point_to_point,
    with_origin_real_point_to_point,
)
from vibe.cardano.network.block import GENESIS_POINT, ORIGIN, HeaderFields, Point

ROOT = Path(__file__).resolve().parents[4]
REAL_POINT_HS = (
    ROOT / "vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus"
    "/Ouroboros/Consensus/Block/RealPoint.hs"
)

H0 = bytes(32)
H1 = bytes(range(32))
HFF = b"\xff" * 32


# ---------------------------------------------------------------------------
# Conversions with Point (RealPoint.hs:99-131)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_accessors():
    p = RealPoint(slot=7, hash=H1)
    assert real_point_slot(p) == 7
    assert real_point_hash(p) == H1


@pytest.mark.unit
def test_real_point_to_point_is_block_point():
    assert real_point_to_point(RealPoint(slot=7, hash=H1)) == Point(slot=7, hash=H1)


@pytest.mark.unit
def test_genesis_maps_to_origin_and_back():
    assert point_to_with_origin_real_point(GENESIS_POINT) is ORIGIN
    assert with_origin_real_point_to_point(ORIGIN) is GENESIS_POINT


@pytest.mark.unit
@pytest.mark.parametrize(
    "point", [GENESIS_POINT, Point(0, H0), Point(42, H1), Point(2**64 - 1, HFF)]
)
def test_point_round_trip(point):
    assert with_origin_real_point_to_point(point_to_with_origin_real_point(point)) == point


@pytest.mark.unit
def test_block_point_becomes_real_point():
    assert point_to_with_origin_real_point(Point(42, H1)) == RealPoint(42, H1)


@pytest.mark.unit
@pytest.mark.parametrize("wo", [ORIGIN, RealPoint(0, H0), RealPoint(9, H1)])
def test_with_origin_round_trip(wo):
    assert point_to_with_origin_real_point(with_origin_real_point_to_point(wo)) == wo


@pytest.mark.unit
def test_real_point_is_not_a_point():
    """Coordinator ruling: a separate type, not an alias of ``Point``."""
    assert RealPoint is not Point
    assert RealPoint(1, H1) != Point(1, H1)
    with pytest.raises(TypeError):
        _ = RealPoint(1, H1) < Point(2, H1)


class _Hdr:
    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=11, block_no=5, hash=H1)


@pytest.mark.unit
def test_block_and_header_real_point():
    """``blockRealPoint`` / ``headerRealPoint`` read slot and hash (RealPoint.hs:105-120)."""
    assert block_real_point(_Hdr()) == RealPoint(11, H1)
    assert header_real_point(_Hdr()) == RealPoint(11, H1)


# ---------------------------------------------------------------------------
# Ordering: derived Ord, slot then hash (RealPoint.hs:60, 66)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_ordering_slot_first():
    assert RealPoint(1, HFF) < RealPoint(2, H0)


@pytest.mark.unit
def test_ordering_hash_breaks_ties():
    assert RealPoint(5, H0) < RealPoint(5, H1) < RealPoint(5, HFF)


@pytest.mark.unit
def test_sorted_and_hashable():
    pts = [RealPoint(5, HFF), RealPoint(1, H1), RealPoint(5, H0), RealPoint(1, H0)]
    assert sorted(pts) == [RealPoint(1, H0), RealPoint(1, H1), RealPoint(5, H0), RealPoint(5, HFF)]
    assert len({RealPoint(1, H0), RealPoint(1, H0)}) == 1


@pytest.mark.unit
def test_frozen():
    p = RealPoint(1, H0)
    with pytest.raises(AttributeError):
        p.slot = 2  # type: ignore[misc]


# ---------------------------------------------------------------------------
# CBOR goldens (hand-derived from RealPoint.hs:81-86, see module docstring)
# ---------------------------------------------------------------------------

GOLDENS = [
    # slot 0 is inline 0x00; hash is 0x58 0x20 + 32 zero bytes.
    pytest.param(RealPoint(0, H0), "82" + "00" + "5820" + "00" * 32, id="slot0"),
    # 23 is the largest inline uint: 0x17.
    pytest.param(RealPoint(23, H1), "82" + "17" + "5820" + H1.hex(), id="slot23"),
    # 24 needs the one-byte form: 0x18 0x18.
    pytest.param(RealPoint(24, H1), "82" + "1818" + "5820" + H1.hex(), id="slot24"),
    # 256 needs the two-byte form: 0x19 0x01 0x00.
    pytest.param(RealPoint(256, H1), "82" + "190100" + "5820" + H1.hex(), id="slot256"),
    # 100000000 = 0x05f5e100, four-byte form: 0x1a 05 f5 e1 00.
    pytest.param(
        RealPoint(100_000_000, HFF), "82" + "1a05f5e100" + "5820" + "ff" * 32, id="slot1e8"
    ),
    # 2^32 needs the eight-byte form: 0x1b 00 00 00 01 00 00 00 00.
    pytest.param(
        RealPoint(2**32, H0), "82" + "1b0000000100000000" + "5820" + "00" * 32, id="2^32"
    ),
    # maxBound :: Word64.
    pytest.param(
        RealPoint(2**64 - 1, H0), "82" + "1bffffffffffffffff" + "5820" + "00" * 32, id="maxWord64"
    ),
    # encodeHash is Serialise ShortByteString: no length is enforced (a
    # 3-byte hash is 0x43 + 3 bytes).
    pytest.param(RealPoint(1, b"\xaa\xbb\xcc"), "82" + "01" + "43aabbcc", id="short-hash"),
]


@pytest.mark.unit
@pytest.mark.golden
@pytest.mark.parametrize(("point", "hex_"), GOLDENS)
def test_encode_golden(point, hex_):
    assert encode_real_point(point).hex() == hex_


@pytest.mark.unit
@pytest.mark.golden
@pytest.mark.parametrize(("point", "hex_"), GOLDENS)
def test_decode_golden(point, hex_):
    data = bytes.fromhex(hex_)
    assert decode_real_point(data) == (point, len(data))


@pytest.mark.unit
@pytest.mark.golden
def test_custom_hash_codec():
    """``encodeHash``/``decodeHash`` are parameters (RealPoint.hs:79, 89)."""
    enc = encode_real_point(RealPoint(2, b"\x01\x02"), encode_hash=lambda h: h)
    assert enc == bytes.fromhex("82020102")
    got = decode_real_point(enc, decode_hash=lambda d, o: (d[o : o + 2], o + 2))
    assert got == (RealPoint(2, b"\x01\x02"), 4)


@pytest.mark.unit
@pytest.mark.golden
@pytest.mark.parametrize(
    ("hex_", "point"),
    [
        # decodeListLen accepts a non-shortest list head: 0x98 0x02.
        pytest.param("9802" + "01" + "5820" + H0.hex(), RealPoint(1, H0), id="listlen-1byte"),
        # decodeWord64 accepts a non-shortest uint: 0x18 0x05 is 5.
        pytest.param("82" + "1805" + "5820" + H0.hex(), RealPoint(5, H0), id="slot-1byte"),
        pytest.param(
            "82" + "1b0000000000000005" + "5820" + H0.hex(), RealPoint(5, H0), id="slot-8"
        ),
        # decodeBytes accepts a non-shortest length: 0x59 0x00 0x20.
        pytest.param("82" + "01" + "590020" + H0.hex(), RealPoint(1, H0), id="bytes-2byte-len"),
    ],
)
def test_decode_accepts_non_canonical(hex_, point):
    data = bytes.fromhex(hex_)
    assert decode_real_point(data) == (point, len(data))


@pytest.mark.unit
@pytest.mark.golden
@pytest.mark.parametrize(
    ("hex_", "actual"),
    [
        pytest.param("80", 0, id="len0"),
        pytest.param("81" + "01", 1, id="len1"),
        pytest.param("83" + "01" + "5820" + H0.hex() + "00", 3, id="len3"),
    ],
)
def test_decode_wrong_list_length_is_size_mismatch(hex_, actual):
    """``enforceSize "RealPoint" 2`` raises ``DecoderErrorSizeMismatch`` (FromCBOR.hs:195-202)."""
    with pytest.raises(DecoderErrorSizeMismatch) as e:
        decode_real_point(bytes.fromhex(hex_))
    assert (e.value.label, e.value.expected, e.value.actual) == ("RealPoint", 2, actual)


@pytest.mark.unit
@pytest.mark.golden
@pytest.mark.parametrize(
    "hex_",
    [
        pytest.param("", id="empty"),
        pytest.param("9f" + "01" + "5820" + H0.hex() + "ff", id="indefinite-list"),
        pytest.param("a2" + "01" + "02", id="map"),
        pytest.param("9bffffffffffffffff", id="listlen-over-Int"),
        pytest.param("82" + "20" + "5820" + H0.hex(), id="negative-slot"),
        pytest.param("82" + "c2" + "4101" + "5820" + H0.hex(), id="tagged-slot"),
        pytest.param("82" + "f97c00" + "5820" + H0.hex(), id="float-slot"),
        pytest.param("82" + "01" + "5f" + "4100" + "ff", id="indefinite-bytes"),
        pytest.param("82" + "01" + "7820" + H0.hex(), id="text-hash"),
        pytest.param("82" + "1a0000", id="truncated-slot"),
        pytest.param("82" + "01" + "5820" + "00" * 31, id="truncated-hash"),
        pytest.param("82" + "01", id="missing-hash"),
    ],
)
def test_decode_rejects(hex_):
    with pytest.raises(DecoderErrorDeserialiseFailure):
        decode_real_point(bytes.fromhex(hex_))


@pytest.mark.unit
def test_decode_composes_at_offset():
    """Like a Haskell ``Decoder``: reads one value, returns where it stopped."""
    a, b = RealPoint(1, H0), RealPoint(2, H1)
    data = encode_real_point(a) + encode_real_point(b)
    got_a, off = decode_real_point(data)
    got_b, end = decode_real_point(data, off)
    assert (got_a, got_b, end) == (a, b, len(data))


@pytest.mark.unit
@pytest.mark.parametrize("slot", [-1, 2**64])
def test_encode_rejects_non_word64_slot(slot):
    with pytest.raises(ValueError):
        encode_real_point(RealPoint(slot, H0))


@pytest.mark.property
@given(slot=st.integers(0, 2**64 - 1), h=st.binary(max_size=64))
def test_cbor_round_trip(slot, h):
    p = RealPoint(slot, h)
    data = encode_real_point(p)
    assert decode_real_point(data) == (p, len(data))


# ---------------------------------------------------------------------------
# Export coverage against the vendored Haskell module
# ---------------------------------------------------------------------------

PORTED = {
    "RealPoint": "RealPoint",
    "decodeRealPoint": "decode_real_point",
    "encodeRealPoint": "encode_real_point",
    "blockRealPoint": "block_real_point",
    "headerRealPoint": "header_real_point",
    "pointToWithOriginRealPoint": "point_to_with_origin_real_point",
    "realPointHash": "real_point_hash",
    "realPointSlot": "real_point_slot",
    "realPointToPoint": "real_point_to_point",
    "withOriginRealPointToPoint": "with_origin_real_point_to_point",
}
EXCLUDED = {
    "castRealPoint": "coerces the phantom hash type; HeaderHash is bytes everywhere",
    "Bytes32RealPoint": "Peras only",
    "bytes32RealPointHash": "Peras only",
    "bytes32RealPointSlot": "Peras only",
    "decodeBytes32RealPoint": "Peras only",
    "encodeBytes32RealPoint": "Peras only",
    "fromBytes32RealPoint": "Peras only",
    "toBytes32RealPoint": "Peras only",
}


@pytest.mark.conformance
def test_every_haskell_export_is_ported_or_excluded():
    src = REAL_POINT_HS.read_text()
    head = src[src.index("module Ouroboros.Consensus.Block.RealPoint") : src.index(") where")]
    body = re.sub(r"--.*", "", head).split("(", 1)[1]
    exports = {item.split()[0] for item in body.split(",")}
    assert exports == set(PORTED) | set(EXCLUDED)
    for py in PORTED.values():
        assert py in rp_mod.__all__ and hasattr(rp_mod, py)
