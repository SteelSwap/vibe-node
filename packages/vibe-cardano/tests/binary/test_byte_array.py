"""``decode_byte_array``: cborg's ``decodeByteArray`` under ledger-binary's version gate.

Haskell (cardano-ledger 8af7a3a9, ``D`` = libs/cardano-ledger-binary/src/Cardano/
Ledger/Binary/Decoding/Decoder.hs): ``decodeByteArray`` is ``decodeByteArrayDefinite``
(cborg's ``decodeByteArray``) below version 12 and ``decodeByteArrayDefOrIndef`` from
12 (D:1376-1384, 1614-1630). cborg's ``ConsumeByteArray`` fails with
``expected string`` where ``decodeBytes`` says ``expected bytes``. The texts are the
11.2.4 ledger oracle's: the fork's frozen ``conway_tx_decode.json`` gives
``expected string`` for a text, integer, null, array, map, tag 24 or indefinite-length
byte string where address bytes (``decCBOR @ShortByteString``) are due
(``test_fork_record_differential.py`` runs vibe's address decoders on those rows).
"""

from __future__ import annotations

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure, Version

pytestmark = pytest.mark.unit

NOT_BYTES = {
    "text": "6161",
    "uint": "01",
    "null": "f6",
    "array": "80",
    "map": "a0",
    "tag 24": "d81841ff",
    "indefinite bytes": "5f4101ff",
    "indefinite bytes, one chunk": "5f41014102ff",
    "length above maxBound Int": "5b8000000000000000",
}


def _fail(hexs: str, version: int, method: str) -> DecoderErrorDeserialiseFailure:
    d = VersionedDecoder(bytes.fromhex(hexs), Version(version))
    with pytest.raises(DecoderErrorDeserialiseFailure) as e:
        getattr(d, method)()
    return e.value


@pytest.mark.parametrize("version", [2, 7, 9, 11])
@pytest.mark.parametrize("hexs", NOT_BYTES.values(), ids=NOT_BYTES.keys())
def test_byte_array_says_expected_string(hexs: str, version: int) -> None:
    e = _fail(hexs, version, "decode_byte_array")
    assert (e.message, e.offset) == ("expected string", 0)


@pytest.mark.parametrize("hexs", ["6161", "01", "5f4101ff", "5b8000000000000000"])
def test_bytes_keeps_its_own_text(hexs: str) -> None:
    """The sibling: ``decodeBytes`` still fails with cborg's ``expected bytes``."""
    e = _fail(hexs, 9, "decode_bytes")
    assert (e.message, e.offset) == ("expected bytes", 0)


@pytest.mark.parametrize("version", [9, 12])
def test_definite_byte_array(version: int) -> None:
    d = VersionedDecoder(bytes.fromhex("4301020300"), Version(version))
    assert d.decode_byte_array() == b"\x01\x02\x03"
    assert d.offset() == 4


def test_cut_payload_is_end_of_input() -> None:
    e = _fail("4201", 9, "decode_byte_array")
    assert (e.message, e.offset) == ("end of input", 1)


def test_indefinite_byte_array_from_version_12() -> None:
    d = VersionedDecoder(bytes.fromhex("5f41014102ff"), Version(12))
    assert d.decode_byte_array() == b"\x01\x02"
    assert d.at_end()


def test_indefinite_chunk_must_be_a_definite_byte_array() -> None:
    """``decodeByteArrayIndefLen`` reads each chunk with ``decodeByteArrayDefinite``."""
    e = _fail("5f6161ff", 12, "decode_byte_array")
    assert (e.message, e.offset) == ("expected string", 1)
