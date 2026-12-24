"""CborItemScanner: CBOR item boundaries, checked against Haskell and RFC 8949 bytes.

The scanner stands in for the framing half of ``cborg``'s incremental decoder
as driven by ``Ouroboros.Network.Driver.Limits.runDecoderWithLimit``
(vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs:281-331):
``None`` is ``DecodePartial``, an offset is ``DecodeDone`` with the trailing
bytes after it, and ``CborFramingError`` is ``DecodeFail``.

Evidence:

* Haskell-produced bytes: every N2N golden of the pinned ouroboros-consensus
  (``ouroboros-consensus-cardano/golden/cardano/CardanoNodeToNodeVersion2/``,
  blocks, headers, transactions and ids of every era, written by the Haskell
  encoders) is one CBOR item. The scanner must end each exactly at its last
  byte, report every proper prefix incomplete, and find the boundary between
  two concatenated goldens.
* RFC 8949 Appendix A (well-formed examples) and Appendix F.1 (not
  well-formed examples), transcribed below.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.core.protocols.cbor_framing import CborFramingError, CborItemScanner

ROOT = Path(__file__).resolve().parents[3]
GOLDEN_N2N = (
    ROOT
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
    / "CardanoNodeToNodeVersion2"
)
GOLDENS = sorted(p for p in GOLDEN_N2N.glob("*") if p.is_file()) if GOLDEN_N2N.is_dir() else []

needs_goldens = pytest.mark.skipif(
    not GOLDENS, reason="vendor/ouroboros-consensus not checked out"
)


def _scan_once(data: bytes) -> int | None:
    return CborItemScanner().scan(data)


# RFC 8949 Appendix A: (diagnostic, hex). Every entry is one complete item.
RFC8949_APPENDIX_A = [
    ("0", "00"),
    ("23", "17"),
    ("24", "1818"),
    ("1000000", "1a000f4240"),
    ("18446744073709551615", "1bffffffffffffffff"),
    ("bignum", "c249010000000000000000"),
    ("-1", "20"),
    ("-1000", "3903e7"),
    ("0.0 half", "f90000"),
    ("1.1 double", "fb3ff199999999999a"),
    ("100000.0 single", "fa47c35000"),
    ("false", "f4"),
    ("null", "f6"),
    ("simple(16)", "f0"),
    ("simple(255)", "f8ff"),
    ("tag 0 date", "c074323031332d30332d32315432303a30343a30305a"),
    ("tag 1 epoch", "c11a514b67b0"),
    ("tag 23 h''", "d74401020304"),
    ("tag 24 cbor", "d818456449455446"),
    ("h''", "40"),
    ("h'01020304'", "4401020304"),
    ('""', "60"),
    ('"IETF"', "6449455446"),
    ("[]", "80"),
    ("[1, 2, 3]", "83010203"),
    ("[1, [2, 3], [4, 5]]", "8301820203820405"),
    ("[1..25]", "98190102030405060708090a0b0c0d0e0f101112131415161718181819"),
    ("{}", "a0"),
    ("{1: 2, 3: 4}", "a201020304"),
    ('{"a": 1, "b": [2, 3]}', "a26161016162820203"),
    ('["a", {"b": "c"}]', "826161a161626163"),
    ("(_ h'0102', h'030405')", "5f42010243030405ff"),
    ('(_ "strea", "ming")', "7f657374726561646d696e67ff"),
    ("[_ ]", "9fff"),
    ("[_ 1, [2, 3], [_ 4, 5]]", "9f018202039f0405ffff"),
    ("[_ 1, [2, 3], [4, 5]]", "9f01820203820405ff"),
    ("[1, [2, 3], [_ 4, 5]]", "83018202039f0405ff"),
    ("[1, [_ 2, 3], [4, 5]]", "83019f0203ff820405"),
    ("[_ 1..25]", "9f0102030405060708090a0b0c0d0e0f101112131415161718181819ff"),
    ('{_ "a": 1, "b": [_ 2, 3]}', "bf61610161629f0203ffff"),
    ('["a", {_ "b": "c"}]', "826161bf61626163ff"),
    ('{_ "Fun": true, "Amt": -2}', "bf6346756ef563416d7421ff"),
]

# RFC 8949 Appendix F.1: not well-formed, so no item boundary exists.
RFC8949_APPENDIX_F1 = [
    # Reserved additional information 28-30.
    ("reserved ai 28", "1c"),
    ("reserved ai 29", "3d"),
    ("reserved ai 30", "fe"),
    # Indefinite length on major types 0, 1 and 6.
    ("indefinite uint", "1f"),
    ("indefinite nint", "3f"),
    ("indefinite tag", "df"),
    # Break outside an indefinite container.
    ("lone break", "ff"),
    ("break in definite array", "81ff"),
    ("break in definite map", "a1ff"),
    # Indefinite string chunks of another type or of indefinite length.
    ("int chunk in indef bytes", "5f00ff"),
    ("text chunk in indef bytes", "5f61ff"),
    ("indef chunk in indef bytes", "5f5fffff"),
    ("bytes chunk in indef text", "7f40ff"),
    # Indefinite map with an odd number of items.
    ("odd indefinite map", "bf00ff"),
]


@pytest.mark.parametrize(("name", "hexs"), RFC8949_APPENDIX_A, ids=lambda x: str(x))
def test_rfc8949_appendix_a_items_end_at_their_last_byte(name: str, hexs: str) -> None:
    data = bytes.fromhex(hexs)
    assert _scan_once(data) == len(data)
    # Trailing bytes (the next message) do not move the boundary.
    assert _scan_once(data + b"\x00\x83") == len(data)
    # Every proper prefix is DecodePartial.
    for i in range(len(data)):
        assert _scan_once(data[:i]) is None, i


@pytest.mark.parametrize(("name", "hexs"), RFC8949_APPENDIX_F1, ids=lambda x: str(x))
def test_rfc8949_appendix_f_not_well_formed_raises(name: str, hexs: str) -> None:
    with pytest.raises(CborFramingError):
        _scan_once(bytes.fromhex(hexs))


@needs_goldens
@pytest.mark.parametrize("path", GOLDENS, ids=lambda p: p.name)
def test_haskell_n2n_golden_is_one_item(path: Path) -> None:
    """A Haskell-encoded block, header, tx or tx id frames as exactly one item."""
    data = path.read_bytes()
    assert _scan_once(data) == len(data)
    assert _scan_once(data[:-1]) is None
    other = GOLDENS[0].read_bytes()
    assert _scan_once(data + other) == len(data)


@needs_goldens
@pytest.mark.parametrize("chunk", [1, 7, 12288])
def test_haskell_goldens_scanned_incrementally(chunk: int) -> None:
    """Fed in SDU-sized pieces, the scanner finds the same boundary, resuming each time."""
    for path in GOLDENS:
        data = path.read_bytes()
        scanner = CborItemScanner()
        buf = bytearray()
        result = None
        for i in range(0, len(data), chunk):
            buf += data[i : i + chunk]
            result = scanner.scan(buf)
            if i + chunk < len(data):
                assert result is None, (path.name, i)
        assert result == len(data), path.name


def test_scanner_resumes_inside_a_split_head() -> None:
    """A head whose argument bytes are split across chunks is re-read, not mis-read."""
    data = bytes.fromhex("5a00010000") + b"\x00" * 0x10000  # 64 KiB byte string
    scanner = CborItemScanner()
    assert scanner.scan(data[:3]) is None
    assert scanner.scan(data[:5]) is None
    assert scanner.scan(data[:-1]) is None
    assert scanner.scan(data) == len(data)


def test_scanner_start_offset() -> None:
    """``start`` frames the next message of a buffer that holds earlier ones."""
    data = bytes.fromhex("8100") + bytes.fromhex("820105")
    assert CborItemScanner(2).scan(data) == len(data)


def test_deep_nesting_needs_no_recursion() -> None:
    depth = 100_000
    data = b"\x81" * depth + b"\x00"
    assert _scan_once(data) == len(data)
    assert _scan_once(data[:-1]) is None
