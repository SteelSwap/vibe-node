"""Accept/reject behaviour of the base-type decoders on non-golden inputs.

These pin our reading of the Haskell decoders (cited per case) for inputs no
Haskell golden covers: non-normalised and negative rationals, indefinite
arrays, bignums, wrong tags, out-of-range words, trailing bytes. They are
regression pins, not Haskell evidence: each one is confirmed against the
11.2.4 node by the oracle test at the bottom once the oracle harness (m7.0.8)
exists.
"""

from __future__ import annotations

import pytest

from vibe.cardano.ledger.core._cbor import CborDecodeError
from vibe.cardano.ledger.core.base_types import (
    MAX_VERSION,
    Network,
    Nonce,
    PositiveUnitInterval,
    ProtVer,
    TxIx,
    UnitInterval,
    Url,
    decode_prot_ver,
)
from vibe.cardano.ledger.core.coin import Coin, DeltaCoin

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
        with pytest.raises(CborDecodeError):
            cls.from_cbor(data, version)
    else:
        v = cls.from_cbor(data, version)
        assert (v.numerator, v.denominator) == expected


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
        with pytest.raises(CborDecodeError):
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
        with pytest.raises(CborDecodeError):
            Nonce.from_cbor(H(hexs), 10)


def test_word_decoders():
    # Network: decodeWord8 + word8ToNetwork (BaseTypes.hs:899-915).
    assert Network.from_cbor(H("01"), 10) is Network.MAINNET
    with pytest.raises(CborDecodeError):
        Network.from_cbor(H("02"), 10)
    # TxIx: decodeWord16.
    assert TxIx.from_cbor(H("19ffff"), 10) == TxIx(0xFFFF)
    with pytest.raises(CborDecodeError):
        TxIx.from_cbor(H("1a00010000"), 10)
    # Coin: decodeWord64 only (Coin.hs:107-112), DeltaCoin: decodeInteger.
    with pytest.raises(CborDecodeError):
        Coin.from_cbor(H("20"), 10)
    assert DeltaCoin.from_cbor(H("20"), 10) == DeltaCoin(-1)
    assert Coin(2**64).to_cbor() == H("c249010000000000000000")


def test_url_byte_limit_is_version_dependent():
    # textDecCBOR 128 from v9, 64 before (BaseTypes.hs:679-686).
    from vibe.cardano.ledger.core._cbor import enc_text

    data = enc_text("a" * 100)
    assert Url.from_cbor(data, 9).text == "a" * 100
    with pytest.raises(CborDecodeError):
        Url.from_cbor(data, 8)
    with pytest.raises(CborDecodeError):
        Url.from_cbor(enc_text("é" * 65), 10)  # 130 UTF-8 bytes


def test_indefinite_text_is_decoded_chunk_by_chunk():
    # decodeString from v12 = decodeStringDefOrIndef; an indefinite string's
    # chunks each go through decodeStringDefinite (Decoder.hs:1557-1590), so a
    # UTF-8 character split across chunks fails. Before v12 indefinite text fails.
    whole = H("7f" + "62c3a9" + "61" + "61" + "ff")  # "é" | "a"
    assert Url.from_cbor(whole, 12).text == "éa"
    with pytest.raises(CborDecodeError):
        Url.from_cbor(whole, 11)
    split = H("7f" + "61c3" + "61a9" + "ff")  # 0xC3 | 0xA9: "é" split in two
    with pytest.raises(CborDecodeError):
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
    from vibe.cardano.ledger.core._cbor import Reader

    r = Reader(H(hexs), 10)
    if ok:
        assert decode_prot_ver(r, high) == ProtVer.from_cbor(H(hexs), 10)
    else:
        with pytest.raises(CborDecodeError):
            decode_prot_ver(r, high)


@pytest.mark.oracle
@pytest.mark.skip(
    reason="oracle: needs the live 11.2.4 decode oracle (m7.0.8, not on main yet); "
    "confirms every accept/reject pin in this module against Haskell decodeFullDecoder"
)
def test_decoding_pins_agree_with_haskell_oracle():
    raise AssertionError("unreachable until the oracle harness lands")
