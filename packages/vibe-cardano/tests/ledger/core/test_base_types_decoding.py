"""Accept/reject behaviour of the base-type decoders on non-golden inputs.

These pin our reading of the Haskell decoders (cited per case) for inputs no
Haskell golden covers: non-normalised and negative rationals, indefinite
arrays, bignums, wrong tags, out-of-range words, trailing bytes. They are
regression pins of our reading of the cited Haskell decoders. The
``BlocksMade`` pins are also Haskell evidence: the test at the bottom checks
them against the 11.2.4 ledger oracle's frozen answers
(``blocks_made_decode.oracle.jsonl``, M7.4.1).
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import (
    DecoderError,
    DecoderErrorDeserialiseFailure,
    Version,
    show_decoder_error,
)
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.ledger.core.base_types import (
    MAX_VERSION,
    BlocksMade,
    Network,
    Nonce,
    NonZero,
    PositiveUnitInterval,
    ProtVer,
    TxIx,
    UnitInterval,
    Url,
    decode_prot_ver,
    non_zero,
    non_zero_or,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin, DeltaCoin

H = bytes.fromhex

# (cls, version, hex, expected normalised (n, d) or None for reject)
# Haskell: Plain.decodeRationalWithTag (cardano-ledger-binary Plain.hs:159-168),
# FromCBOR/DecCBOR (BoundedRatio b Word64) (BaseTypes.hs:387-429).
RATIONAL_CASES = [
    (UnitInterval, 10, "d81e820102", (1, 2)),
    (UnitInterval, 10, "d81e820204", (1, 2)),  # n % d normalises
    (UnitInterval, 10, "d81e822021", (1, 2)),  # -1 % -2 = 1 % 2 (decodeInteger)
    (UnitInterval, 10, "d81e9f0102ff", (1, 2)),  # decodeListLenOrIndef
    (UnitInterval, 10, "d81e821801190002", (1, 2)),  # non-shortest ints
    # 2^64 % 2^65 (tag-2 bignums) normalises to 1 % 2
    (UnitInterval, 10, "d81e82c249010000000000000000c249020000000000000000", (1, 2)),
    (UnitInterval, 10, "820102", None),  # tag 30 required
    (UnitInterval, 10, "d81f820102", None),  # wrong tag
    (UnitInterval, 10, "d81e83010203", None),  # three values
    (UnitInterval, 10, "d81e8101", None),  # one value
    (UnitInterval, 10, "d81e820100", None),  # zero denominator
    (UnitInterval, 10, "d81e820302", None),  # 3/2 > maxBound
    (UnitInterval, 10, "d81e822002", None),  # -1/2 < minBound
    (PositiveUnitInterval, 10, "d81e820001", None),  # 0 < minBound
    (UnitInterval, 10, "d81e8201", None),  # truncated
    (UnitInterval, 10, "d81e82010200", None),  # trailing byte (decodeFullDecoder)
    # v12: decodeIntegralRational @Word64 (DecCBOR.hs:271-280): negatives rejected.
    (UnitInterval, 12, "d81e822021", None),
    (UnitInterval, 12, "d81e820204", (1, 2)),
]


@pytest.mark.parametrize(("cls", "version", "hexs", "expected"), RATIONAL_CASES)
def test_bounded_ratio_decoding(cls, version, hexs, expected):
    data = H(hexs)
    if expected is None:
        with pytest.raises(DecoderError):
            cls.from_cbor(data, version)
    else:
        v = cls.from_cbor(data, version)
        assert (v.numerator, v.denominator) == expected


def _failure(decode, hexs: str, version: int) -> tuple[int, str]:
    """``(offset, text)`` of a failing decode: what cborg's ``DeserialiseFailure`` carries.

    A ``fail`` keeps its own text; a ``cborError`` is its ``Buildable`` text
    (cardano-base cardano-binary FromCBOR.hs:131-183, 638-640), ``str(e)``.
    """
    d = VersionedDecoder(H(hexs), Version(version))
    with pytest.raises(DecoderError) as info:
        decode(d)
    e = info.value
    if isinstance(e, DecoderErrorDeserialiseFailure):
        return e.offset, e.message
    return d.offset(), str(e)


#: Haskell's text and offset for each failing rational step (M7.4.1, the held texts):
#: ``assertTag`` (Plain.hs:180-196: peeks, "Expected tag" at the token's start; a wrong
#: tag "Expecteg tag", Haskell's spelling, after it), ``decodeRationalWithTag`` /
#: ``decodeIntegralRational`` (Plain.hs:159-168, DecCBOR.hs:271-280: all values read,
#: then ``DecoderErrorSizeMismatch "Rational" 2 n`` or "Denominator cannot be zero")
#: and ``boundRational``'s ``DecoderErrorCustom "BoundedRatio" (show r)``
#: (BaseTypes.hs:396-403, 419-427; ``show`` of a ``Rational`` parenthesises a negative
#: numerator, GHC.Real ``showsPrec``).
RATIONAL_FAILURES = [
    (10, "820102", 0, "Expected tag"),
    (10, "c249010000000000000000", 0, "Expected tag"),  # a bignum is no TypeTag
    (10, "d81f820102", 2, "Expecteg tag 30 but got tag 31"),
    (10, "d81e83010203", 6, "Size mismatch when decoding Rational.\nExpected 2, but found 3."),
    (10, "d81e9f01ff", 5, "Size mismatch when decoding Rational.\nExpected 2, but found 1."),
    (10, "d81e820100", 5, "Denominator cannot be zero"),
    (10, "d81e820302", 5, "An error occured while decoding BoundedRatio.\nError: 3 % 2"),
    (10, "d81e822002", 5, "An error occured while decoding BoundedRatio.\nError: (-1) % 2"),
    (10, "d81e820220", 5, "An error occured while decoding BoundedRatio.\nError: (-2) % 1"),
    (12, "d81e83010203", 6, "Size mismatch when decoding Rational.\nExpected 2, but found 3."),
    (12, "d81e820100", 5, "Denominator cannot be zero"),
    (12, "d81e820604", 5, "An error occured while decoding BoundedRatio.\nError: 3 % 2"),
    (12, "820102", 0, "Expected tag"),
]


@pytest.mark.parametrize(("version", "hexs", "offset", "text"), RATIONAL_FAILURES)
def test_bounded_ratio_failures_are_haskells_texts(version, hexs, offset, text):
    assert _failure(UnitInterval.decode, hexs, version) == (offset, text)


def test_text_size_n_failure_shows_the_text():
    """``textSizeN``: ``Text exceeds n bytes:`` ``show t`` and the UTF-8 length (BaseTypes.hs:645-658).

    ``show`` of a ``Text`` escapes a non-ASCII character as its decimal code point
    (GHC.Show ``showLitChar``). The oracle rows of ``test_certs_governance.py`` pin
    the ASCII text against the 11.2.4 node.
    """
    data = serialize_encoding(Version(10), lambda e: e.encode_string("é" * 65))
    want = "Text exceeds 128 bytes:" + '"' + "\\233" * 65 + '"' + "\n  Got 130 bytes instead.\n"
    assert _failure(Url.decode, data.hex(), 10) == (len(data), want)
    with pytest.raises(ValueError) as info:
        Url.text_to_url(4, "abcde")
    assert str(info.value) == 'Text exceeds 4 bytes:"abcde"\n  Got 5 bytes instead.\n'


def test_decode_prot_ver_texts():
    """``decodeProtVer``'s ``show`` of a ``Version`` is ``Version n`` (BaseTypes.hs:255-263)."""

    def dec(high):
        return lambda d: decode_prot_ver(d, high)

    assert _failure(dec(11), "820d00", 3) == (
        3,
        "Protocol version Version 13 exceeds the maximum expected version of Version 12",
    )
    # succVersion 13 = mkVersion32 14 (Version.hs:111-123, 153-156), before any byte.
    assert _failure(dec(13), "820900", 10) == (
        0,
        "Unsupported version value: 14. Expected value in bounds: [0, 13]",
    )


@pytest.mark.parametrize(
    ("hexs", "ok"),
    [
        ("820a00", True),
        ("9f0a00ff", True),  # decodeRecordNamed accepts indefinite
        (f"82{MAX_VERSION:02x}00", True),
        (f"82{MAX_VERSION + 1:02x}00", False),  # mkVersion32 (Decoder.hs:452-454)
        ("830a0000", False),  # matchSize
        ("820a1a00000000", True),  # Word32 minor, non-shortest
        ("820a1b0000000100000000", False),  # minor > Word32
    ],
)
def test_protver_decoding(hexs, ok):
    if ok:
        ProtVer.from_cbor(H(hexs), 10)
    else:
        with pytest.raises(DecoderError):
            ProtVer.from_cbor(H(hexs), 10)


@pytest.mark.parametrize(
    ("hexs", "ok"),
    [
        ("8100", True),
        ("9f00ff", True),
        ("820158" + "20" + "00" * 32, True),
        ("820058" + "20" + "00" * 32, False),  # Sum size mismatch
        ("820158" + "1f" + "00" * 31, False),  # 31-byte hash
        ("8102", False),  # Invalid k
    ],
)
def test_nonce_decoding(hexs, ok):
    # decodeRecordSum "Nonce" (BaseTypes.hs:580-596; Decoder.hs:660-665).
    if ok:
        Nonce.from_cbor(H(hexs), 10)
    else:
        with pytest.raises(DecoderError):
            Nonce.from_cbor(H(hexs), 10)


def test_word_decoders():
    # Network: decodeWord8 + word8ToNetwork (BaseTypes.hs:899-915).
    assert Network.from_cbor(H("01"), 10) is Network.MAINNET
    with pytest.raises(DecoderError):
        Network.from_cbor(H("02"), 10)
    # TxIx: decodeWord16.
    assert TxIx.from_cbor(H("19ffff"), 10) == TxIx(0xFFFF)
    with pytest.raises(DecoderError):
        TxIx.from_cbor(H("1a00010000"), 10)
    # Coin: decodeWord64 only (Coin.hs:107-112), DeltaCoin: decodeInteger.
    with pytest.raises(DecoderError):
        Coin.from_cbor(H("20"), 10)
    assert DeltaCoin.from_cbor(H("20"), 10) == DeltaCoin(-1)
    assert Coin(2**64).to_cbor() == H("c249010000000000000000")


def test_bignum_needs_the_one_byte_tag_head():
    # cborg's decodeInteger takes a bignum only as 0xc2/0xc3 + bytes: a tag 2 written
    # with a wider head (0xd8 0x02) is "expected integer". 11.2.4 oracle row
    # "integer-wide-tag" (tests/binary/golden/primitive_decoders.oracle.jsonl). The
    # interim ledger reader (deleted with VNODE-625) accepted it.
    assert DeltaCoin.from_cbor(H("c24101"), 10) == DeltaCoin(1)
    for version in (2, 9, 10):
        with pytest.raises(DecoderError):
            DeltaCoin.from_cbor(H("d8024101"), version)
    with pytest.raises(DecoderError):
        UnitInterval.from_cbor(H("d81e82d8024101d8024102"), 10)


def test_decode_errors_are_decoder_errors_with_the_type_label():
    # decodeFullDecoder labels a failure with the type (Decoding.hs:109-127);
    # trailing bytes are DecoderErrorLeftover.
    from vibe.cardano.binary.decoding import (
        DecoderErrorDeserialiseFailure,
        DecoderErrorLeftover,
    )

    with pytest.raises(DecoderErrorDeserialiseFailure) as e:
        Network.from_cbor(H("02"), 10)
    assert e.value.label == "Network"
    with pytest.raises(DecoderErrorLeftover):
        TxIx.from_cbor(H("0100"), 10)


def test_url_byte_limit_is_version_dependent():
    # textDecCBOR 128 from v9, 64 before (BaseTypes.hs:679-686).
    def enc_text(t: str) -> bytes:
        return serialize_encoding(Version(10), lambda e: e.encode_string(t))

    data = enc_text("a" * 100)
    assert Url.from_cbor(data, 9).text == "a" * 100
    with pytest.raises(DecoderError):
        Url.from_cbor(data, 8)
    with pytest.raises(DecoderError):
        Url.from_cbor(enc_text("é" * 65), 10)  # 130 UTF-8 bytes


def test_indefinite_text_is_decoded_chunk_by_chunk():
    # decodeString from v12 = decodeStringDefOrIndef; an indefinite string's
    # chunks each go through decodeStringDefinite (Decoder.hs:1557-1590), so a
    # UTF-8 character split across chunks fails. Before v12 indefinite text fails.
    whole = H("7f" + "62c3a9" + "61" + "61" + "ff")  # "é" | "a"
    assert Url.from_cbor(whole, 12).text == "éa"
    with pytest.raises(DecoderError):
        Url.from_cbor(whole, 11)
    split = H("7f" + "61c3" + "61a9" + "ff")  # 0xC3 | 0xA9: "é" split in two
    with pytest.raises(DecoderError):
        Url.from_cbor(split, 12)


@pytest.mark.parametrize(
    ("hexs", "high", "ok"),
    [
        ("820c00", 11, True),  # Conway: up to succVersion 11 = 12
        ("820d00", 11, False),  # 13 > 12
        ("820a00", 11, True),
        ("820900", 12, True),
        ("820900", 13, False),  # succVersion 13 = 14 > MaxVersion: always fails
    ],
)
def test_decode_prot_ver_era_bound(hexs, high, ok):
    # decodeProtVer @era (BaseTypes.hs:246-263); succVersion (Version.hs:153-156).
    r = VersionedDecoder(H(hexs), Version(10))
    if ok:
        assert decode_prot_ver(r, high) == ProtVer.from_cbor(H(hexs), 10)
    else:
        with pytest.raises(DecoderError):
            decode_prot_ver(r, high)


def test_non_zero_refuses_zero():
    # nonZero / nonZeroM / nonZeroOr / unsafeNonZero (NonZero.hs:123-141);
    # HasZero: integral types, Ratio (numerator), Coin (Coin.hs:245-246).
    word64 = lambda r: r.decode_word()  # noqa: E731
    assert NonZero.from_cbor(H("0a"), 10, word64) == NonZero(10)
    with pytest.raises(DecoderError, match="Encountered zero"):
        NonZero.from_cbor(H("00"), 10, word64)  # decCBOR >>= nonZeroM
    for zero in (0, Fraction(0, 5), Coin(0)):
        assert non_zero(zero) is None
        with pytest.raises(ValueError):
            NonZero(zero)
    assert non_zero_or(0, NonZero(7)) == NonZero(7)
    assert non_zero_or(3, NonZero(7)) == NonZero(3)
    # CompactForm Coin has no HasZero instance: only unsafeNonZero wraps it.
    with pytest.raises(TypeError):
        non_zero(CompactCoin(1))
    assert unsafe_non_zero(CompactCoin(1)).un_non_zero == CompactCoin(1)


_PA, _PB = "581c" + "01" * 28, "581c" + "02" * 28


# decodeMap = decodeMapByKey (cardano-ledger-binary Decoder.hs:791-820): v >= 9
# rejects duplicates (Decoder.hs:824-845, 1033-1053); v 2-8 is Map.fromList
# (last duplicate wins); v < 2 is decodeMapSkel, definite and strictly
# increasing keys (Decoder.hs:726-756). Keys: 28-byte hashes (packByteString);
# values: decodeNatural (Decoder.hs:1463-1469). Haskell's own checks: the
# decodeMap doctests (Decoder.hs:783-790: v1 refuses an indefinite map, v2
# accepts it) and prop_shouldFailMapWithDupKeys (duplicates fail from v9,
# vendor/cardano-ledger/libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/Failure.hs:54-60).
_BLOCKS_MADE_PINS = [
    (10, f"a2{_PA}01{_PB}02", {1, 2}),
    (10, f"bf{_PA}01{_PB}02ff", {1, 2}),
    (9, f"a2{_PA}01{_PA}02", None),  # duplicate key, from v9
    (8, f"a2{_PA}01{_PA}02", {2}),  # Map.fromList: last wins
    (1, f"a2{_PA}01{_PB}02", {1, 2}),
    (1, f"a2{_PB}02{_PA}01", None),  # keys not increasing
    (1, f"bf{_PA}01ff", None),  # decodeMapLen: definite only
    (10, "a1581b" + "01" * 27 + "01", None),  # 27-byte key hash
    (10, f"a1{_PA}20", None),  # negative Natural
    (10, f"a1{_PA}c249010000000000000000", {2**64}),  # bignum Natural
]


@pytest.mark.parametrize(("version", "hexs", "expected"), _BLOCKS_MADE_PINS)
def test_blocks_made_decoding(version, hexs, expected):
    if expected is None:
        with pytest.raises(DecoderError):
            BlocksMade.from_cbor(H(hexs), version)
    else:
        bm = BlocksMade.from_cbor(H(hexs), version)
        assert set(bm.un_blocks_made.values()) == expected


def test_blocks_made_encoding_switches_to_indefinite_above_23():
    # encodeMap: variableMapLenEncoding from v2, lengthThreshold = 23
    # (Encoder.hs:397-408, 427-443); keys ascending (Map.foldMapWithKey).
    def bm(n):
        return BlocksMade({bytes([i]) * 28: i for i in reversed(range(n))})

    entries = lambda n: "".join(f"581c{f'{i:02x}' * 28}{i:02x}" for i in range(n))  # noqa: E731
    assert bm(23).to_cbor().hex() == "b7" + entries(23)
    assert bm(24).to_cbor().hex() == "bf" + entries(24) + "ff"
    assert bm(24).to_cbor(1).hex()[:2] == "b8"
    with pytest.raises(TypeError):  # immutable, as a Haskell Map
        bm(1).un_blocks_made[bytes(28)] = 1  # type: ignore[index]


#: Haskell's answers to the BlocksMade pins (the 11.2.4 ledger oracle's ``encode`` op
#: with ``value_cbor``: ``decodeFullDecoder version`` of ``decCBOR @BlocksMade``, then
#: the value's ``ToJSON``), frozen by ``python -m vibe.tools.oracle.blocks_made_decode_vectors``;
#: the meta beside it names the pinned image.
_BM_ORACLE = Path(__file__).resolve().parents[1] / "golden" / "blocks_made_decode.oracle.jsonl"


def test_blocks_made_pins_agree_with_haskell_oracle():
    """Every ``test_blocks_made_decoding`` pin against Haskell's own decode.

    The accept/reject verdict at the pin's version; on acceptance the whole map
    (pool hash to count, duplicates resolved as Haskell resolved them); on refusal
    the whole ``show DecoderError`` text, offset included. The outer label is the
    caller's argument to ``decodeFullDecoder`` (Decoding.hs:109-127): the oracle
    passes its request type name ``blocks_made``, ``BlocksMade.from_cbor`` passes
    ``BlocksMade``, so that label alone is swapped before comparing. The pins'
    bytes and versions are the frozen rows', in order, so a new pin needs a new
    Haskell row.
    """
    import json

    rows = [json.loads(line) for line in _BM_ORACLE.read_text().splitlines() if line]
    assert [(r["version"], r["cbor"]) for r in rows] == [(v, h) for v, h, _ in _BLOCKS_MADE_PINS]
    for (version, hexs, expected), row in zip(_BLOCKS_MADE_PINS, rows, strict=True):
        assert (expected is not None) == row["ok"], (version, hexs, row)
        if row["ok"]:
            bm = BlocksMade.from_cbor(H(hexs), version)
            assert {k.hex(): v for k, v in bm.un_blocks_made.items()} == row["value"]
        else:
            with pytest.raises(DecoderError) as e:
                BlocksMade.from_cbor(H(hexs), version)
            haskell = row["error"].replace('"blocks_made"', '"BlocksMade"', 1)
            assert show_decoder_error(e.value) == haskell, (version, hexs)
