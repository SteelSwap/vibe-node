"""Native scripts (``Timelock``) and ``ValidityInterval`` decode as cardano-ledger-allegra does.

The verdicts come from the cardano-node 11.2.4 ledger oracle, frozen in
``../../golden/plutus_data_scripts.oracle.jsonl``
(``vibe.tools.oracle.plutus_script_vectors``): each crafted script is the only
native script of a witness set (key 1), which Haskell decodes with
``decCBOR @(Annotator (Timelock era))`` (Allegra/Scripts.hs:286-287). vibe
must accept the same bytes and fail at the same byte offset. The duplicate rows
at version 12 (``noDuplicatesNativeScriptsDecoder``, keyed by ``hashScript``)
are the oracle's evidence that a native script is hashed over its original
bytes.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    DecoderErrorDeserialiseFailure,
    Version,
)
from vibe.cardano.binary.encoder import serialize, serialize_encoding
from vibe.cardano.ledger.eras.allegra.scripts import (
    Timelock,
    TimelockAllOf,
    TimelockMOf,
    TimelockSignature,
    ValidityInterval,
    dec_timelock,
    dec_validity_interval,
    enc_validity_interval,
    eq_timelock_raw,
    mk_require_all_of,
    mk_require_any_of,
    mk_require_m_of,
    mk_require_signature,
    mk_time_expire,
    mk_time_start,
)
from vibe.cardano.ledger.eras.alonzo.scripts import hash_script

pytestmark = [pytest.mark.golden]

GOLDEN = Path(__file__).parents[2] / "golden" / "plutus_data_scripts.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
FAILURE = re.compile(r'DecoderErrorDeserialiseFailure "\w+" \(DeserialiseFailure (\d+) ')
ALLEGRA = ERA_PROT_VER_LOW["Allegra"]
KH = bytes(range(28))


def blake2b_224(b: bytes) -> bytes:
    return hashlib.blake2b(b, digest_size=28).digest()


def _rows(*prefixes: str) -> list[dict]:
    rows = [r for r in ROWS if r["id"].startswith(prefixes)]
    assert rows, prefixes
    return rows


@pytest.mark.parametrize(
    "row", _rows("wits/timelock/", "wits/allegra/timelock/"), ids=lambda r: r["id"]
)
def test_native_script_verdict_is_haskells(row: dict) -> None:
    """Accept/reject and, on rejection, the failing byte offset agree with Haskell.

    Covered: the six constructors with their arities (``Summands``, size
    checked after the fields), a 27/29-byte key hash, ``m`` at the ``Int``
    bounds, slots at the ``Word64`` bounds, unknown tags 6 and 2^64-1,
    indefinite lists (accepted), the set tag on the script list (rejected) and
    2000 nested ``RequireAllOf`` scripts.
    """
    (item,) = row["items"]
    raw = bytes.fromhex(item["cbor"])
    try:
        t = decode_full(Version(row["decoder_version"]), "Timelock", dec_timelock, raw)
    except DecoderErrorDeserialiseFailure as e:
        assert not row["ok"], f"vibe rejects ({e}), Haskell accepts"
        m = FAILURE.match(row["error"])
        assert m and item["offset"] + e.offset == int(m.group(1)), (str(e), row["error"])
        return
    assert row["ok"], f"vibe accepts, Haskell: {row['error']}"
    assert t.original_bytes == raw
    assert serialize(Version(row["decoder_version"]), t) == raw
    assert hash_script(t) == blake2b_224(b"\x00" + raw)


@pytest.mark.parametrize("row", _rows("wits/dup/timelock_"), ids=lambda r: r["id"])
def test_native_script_hash_is_over_original_bytes(row: dict) -> None:
    """Vibe's ``hashScript`` collides exactly where Haskell's duplicate check fires.

    From version 12 ``noDuplicatesNativeScriptsDecoder`` (Alonzo/TxWits.hs:
    704-712) rejects two scripts with one ``hashScript``; below 12 the list is
    merged into a map. The same script spelt with a one-byte tag head
    (``0x18 0x00``) is a different script to Haskell.
    """
    v = Version(row["decoder_version"])
    scripts = [
        decode_full(v, "Timelock", dec_timelock, bytes.fromhex(i["cbor"])) for i in row["items"]
    ]
    hashes = [hash_script(s) for s in scripts]
    duplicate = len(set(hashes)) < len(hashes)
    assert row["ok"] == (not duplicate or v < Version(12)), row["error"]
    assert (scripts[0] == scripts[1]) == duplicate  # Eq compares hashes (Scripts.hs:271-275)
    assert eq_timelock_raw(scripts[0], scripts[1])


def test_deep_nesting_is_iterative() -> None:
    """50 000 nested ``RequireAnyOf`` decode without Python recursion (the oracle row has 2000)."""
    raw = b"\x82\x02\x81" * 50_000 + b"\x82\x00\x58\x1c" + KH
    t = decode_full(ALLEGRA, "Timelock", dec_timelock, raw)
    assert t.original_bytes == raw
    assert eq_timelock_raw(t, decode_full(ALLEGRA, "Timelock", dec_timelock, raw))


def test_smart_constructors_memoize_canonical_bytes() -> None:
    """``mkMemoizedEra`` of each constructor (Scripts.hs:446-486) writes ``encodeRaw``'s bytes."""
    sig = mk_require_signature(ALLEGRA, KH)
    assert sig.original_bytes == b"\x82\x00\x58\x1c" + KH
    assert isinstance(sig.raw, TimelockSignature)
    start, expire = mk_time_start(ALLEGRA, 5), mk_time_expire(ALLEGRA, 2**64 - 1)
    assert start.original_bytes == b"\x82\x04\x05"
    assert expire.original_bytes == b"\x82\x05\x1b" + b"\xff" * 8
    all_of = mk_require_all_of(ALLEGRA, (sig, start))
    assert all_of.original_bytes == b"\x82\x01\x82" + sig.original_bytes + start.original_bytes
    any_of = mk_require_any_of(ALLEGRA, ())
    assert any_of.original_bytes == b"\x82\x02\x80"
    m_of = mk_require_m_of(ALLEGRA, -1, (expire,))
    assert m_of.original_bytes == b"\x83\x03\x20\x81" + expire.original_bytes
    for t in (sig, start, expire, all_of, any_of, m_of):
        back = decode_full(ALLEGRA, "Timelock", dec_timelock, t.original_bytes)
        assert back == t and eq_timelock_raw(back, t)


def test_inner_scripts_carry_no_bytes() -> None:
    """``decodeNoBytesTimelock`` (Scripts.hs:289-291): inner scripts memoize empty bytes."""
    raw = b"\x83\x03\x01\x82" + b"\x82\x00\x58\x1c" + KH + b"\x82\x04\x00"
    t = decode_full(ALLEGRA, "Timelock", dec_timelock, raw)
    assert isinstance(t.raw, TimelockMOf) and t.raw.m == 1
    inner = t.raw.scripts
    assert [s.original_bytes for s in inner] == [b"", b""]
    # Both memoize ``def`` (32 zero bytes, Orphans.hs:62-66) as their hash, so
    # they compare equal, and below the outer script (Ord compares hashes).
    assert inner[0] == inner[1]
    assert inner[0]._hash == bytes(32)
    assert inner[0] < t and inner[1] < t
    assert not eq_timelock_raw(inner[0], inner[1])
    assert isinstance(Timelock, type) and not isinstance(t.raw, TimelockAllOf)


# --- ValidityInterval (Scripts.hs:132-170) ------------------------------------------
#
# No oracle kind decodes a ValidityInterval on its own and no transaction field
# holds one (Allegra bodies carry its bounds as keys 3 and 8), so these cases
# check the composition of oracle-verified primitives: the Word64 slot decoder
# and the RecD / decodeRecordNamed record rules exercised by the rows above.


def _vi(v: int, raw: bytes) -> ValidityInterval:
    return decode_full(Version(v), "ValidityInterval", dec_validity_interval, raw)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"\x82\x80\x80", ValidityInterval()),
        (b"\x82\x81\x05\x80", ValidityInterval(5, None)),
        (b"\x82\x80\x81\x1b" + b"\xff" * 8, ValidityInterval(None, 2**64 - 1)),
        (b"\x82\x81\x00\x81\x01", ValidityInterval(0, 1)),
    ],
)
@pytest.mark.parametrize("v", [9, 12])
def test_validity_interval_round_trip(raw: bytes, expected: ValidityInterval, v: int) -> None:
    assert _vi(v, raw) == expected
    assert serialize_encoding(Version(v), lambda e: enc_validity_interval(e, expected)) == raw


@pytest.mark.parametrize(
    "raw",
    [
        b"\x81\x80",  # one field
        b"\x83\x80\x80\x80",  # three fields
        b"\x82\x81\x20\x80",  # a negative slot
        b"\x82\x81\xc2\x49\x01" + b"\x00" * 8 + b"\x80",  # a slot of 2^64 (bignum)
        b"\x82\x82\x00\x00\x80",  # StrictMaybe of two elements
    ],
)
@pytest.mark.parametrize("v", [9, 12])
def test_validity_interval_rejects(raw: bytes, v: int) -> None:
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _vi(v, raw)


def test_validity_interval_indefinite_from_12_only() -> None:
    """``RecD`` reads a definite length before the fields; ``decodeRecordNamed`` also takes a break."""
    raw = b"\x9f\x80\x81\x07\xff"
    with pytest.raises(DecoderErrorDeserialiseFailure):
        _vi(11, raw)
    assert _vi(12, raw) == ValidityInterval(None, 7)
