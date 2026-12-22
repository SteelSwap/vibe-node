"""``legacy_cbor`` keeps cbor2pure 5.8.1's values and bytes on the cbor2 6.x fork (m7.1.1c).

``golden/legacy_cbor_cbor2pure.jsonl`` was recorded with ``cbor2pure`` 5.8.1 (Elder's
fork, branch ``fix/cbor2pure-indefinite-roundtrip``, commit ``f59150a``) in ``main``'s
environment before the migration, with ``PYTHONHASHSEED=0``. It cannot be regenerated:
``cbor2pure`` does not install next to cbor2 6. Rows:

* small inputs (71 hand-written indefinite/tag/simple-value cases and 500 random
  structures with indefinite forms and tags), each with ``raw_tags`` off and on: the
  decoded value (described by ``_describe``, types and string chunks included), the
  bytes ``dumps`` gives back and the bytes ``dumps(canonical=True)`` gives back;
* every vendored consensus golden and ledger ``.cbor`` file, as SHA-256 digests of
  the same three things.

``dumps`` is left out (``null``) for values holding a tag-258 set: re-encoding a set
walks a Python set, whose order is process-random for elements holding byte strings.

Inputs on which ``legacy_cbor`` and ``cbor2pure`` disagree are not in the golden; each
kind is pinned by a test below (see ``legacy_cbor``'s docstring for the list).
"""

from __future__ import annotations

import hashlib
import io
import json
import sys
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.serialization.legacy_cbor import (
    CBORTag,
    IndefiniteArray,
    IndefiniteByteString,
    IndefiniteMap,
    IndefiniteTextString,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = Path(__file__).parent / "golden" / "legacy_cbor_cbor2pure.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines()]
SMALL = [r for r in ROWS if "cbor" in r]
REAL = [r for r in ROWS if "path" in r]


def _describe(v: object, depth: int = 0) -> object:
    """Type-exact description of a decoded value (the one the golden was recorded with)."""
    t = type(v).__name__
    if depth > 200:
        return "DEEP"
    if t == "IndefiniteArray":
        return ["IA", [_describe(x, depth + 1) for x in v]]  # type: ignore[attr-defined]
    if t == "IndefiniteMap":
        return ["IM", [[_describe(k, depth + 1), _describe(x, depth + 1)] for k, x in v.items()]]  # type: ignore[attr-defined]
    if t == "IndefiniteByteString":
        return ["IB", v.hex(), [c.hex() for c in v.chunks]]  # type: ignore[attr-defined]
    if t == "IndefiniteTextString":
        return ["IT", str(v), list(v.chunks)]  # type: ignore[attr-defined]
    if t == "CBORSimpleValue":
        return ["Simple", v.value]  # type: ignore[attr-defined]
    if t in ("UndefinedType", "undefined_type"):
        return ["undef"]
    if isinstance(v, bool):
        return ["bool", v]
    if isinstance(v, int):
        return ["int", str(v)]
    if isinstance(v, float):
        return ["float", v.hex()]
    if isinstance(v, bytes):
        return ["B", v.hex()]
    if isinstance(v, str):
        return ["S", v]
    if v is None:
        return ["None"]
    if isinstance(v, list):
        return ["L", [_describe(x, depth + 1) for x in v]]
    if isinstance(v, tuple):
        return ["T", [_describe(x, depth + 1) for x in v]]
    if t in ("FrozenDict", "frozendict"):
        return ["FD", [[_describe(k, depth + 1), _describe(x, depth + 1)] for k, x in v.items()]]  # type: ignore[attr-defined]
    if isinstance(v, dict):
        return ["D", [[_describe(k, depth + 1), _describe(x, depth + 1)] for k, x in v.items()]]
    if isinstance(v, set | frozenset):
        return [t, sorted(json.dumps(_describe(x, depth + 1)) for x in v)]
    if t == "CBORTag":
        return ["Tag", v.tag, _describe(v.value, depth + 1)]  # type: ignore[attr-defined]
    return [t, repr(v)]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_golden_is_complete() -> None:
    assert len(SMALL) == 1039
    assert len(REAL) == 856


@pytest.mark.parametrize("row", SMALL, ids=lambda r: f"{r['cbor'][:24]}-{r['raw_tags']}")
def test_small_inputs_match_cbor2pure(row: dict) -> None:
    value = legacy_cbor.loads(bytes.fromhex(row["cbor"]), raw_tags=row["raw_tags"])
    assert _describe(value) == row["value"]
    if row["dumps"] is not None:
        assert legacy_cbor.dumps(value).hex() == row["dumps"]
    assert legacy_cbor.dumps(value, canonical=True).hex() == row["canonical"]


def test_vendored_goldens_match_cbor2pure() -> None:
    if not (ROOT / REAL[0]["path"]).exists():
        pytest.skip("vendor submodules are not checked out")
    mismatches = []
    for row in REAL:
        value = legacy_cbor.loads((ROOT / row["path"]).read_bytes(), raw_tags=row["raw_tags"])
        got = (
            _sha(json.dumps(_describe(value), sort_keys=True).encode()),
            None if row["dumps_sha256"] is None else _sha(legacy_cbor.dumps(value)),
            _sha(legacy_cbor.dumps(value, canonical=True)),
        )
        want = (row["value_sha256"], row["dumps_sha256"], row["canonical_sha256"])
        if got != want:
            mismatches.append((row["path"], row["raw_tags"]))
    assert mismatches == []


# --- indefinite framing ------------------------------------------------------------


@pytest.mark.parametrize(
    "hex_in",
    [
        "9f010203ff",
        "9f9f01ff9fffff",
        "bf0102ff",
        "5f420102410340ff",
        "7f62c3a96161ff",
        "84009f0102ff5f4101ff7f6161ff",
        "d8799f01ff",
    ],
)
def test_indefinite_items_round_trip(hex_in: str) -> None:
    assert legacy_cbor.dumps(legacy_cbor.loads(bytes.fromhex(hex_in))).hex() == hex_in


def test_indefinite_types_and_chunks() -> None:
    v = legacy_cbor.loads(bytes.fromhex("849f01ffbf0102ff5f42010241ffff7f61616162ff"))
    assert type(v[0]) is IndefiniteArray and v[0] == [1]
    assert type(v[1]) is IndefiniteMap and v[1] == {1: 2}
    assert type(v[2]) is IndefiniteByteString and v[2].chunks == [b"\x01\x02", b"\xff"]
    assert type(v[3]) is IndefiniteTextString and v[3].chunks == ["a", "b"]


def test_empty_indefinite_string_keeps_one_empty_chunk() -> None:
    # As cbor2pure: chunks or [data], so 5fff re-encodes as 5f40ff.
    assert legacy_cbor.dumps(legacy_cbor.loads(bytes.fromhex("5fff"))).hex() == "5f40ff"
    assert legacy_cbor.dumps(legacy_cbor.loads(bytes.fromhex("7fff"))).hex() == "7f60ff"


def test_immutable_positions_are_plain() -> None:
    # A map key decodes immutable: an indefinite array is a tuple, a map a frozendict.
    (key,) = legacy_cbor.loads(bytes.fromhex("a19f01ff02")).keys()
    assert type(key) is tuple
    (key,) = legacy_cbor.loads(bytes.fromhex("a1bf0102ff03")).keys()
    assert type(key) is cbor2.frozendict


def test_text_chunk_splitting_a_character_fails() -> None:
    # cbor2pure said "error decoding unicode string", cbor2 6 "error decoding text string".
    with pytest.raises(ValueError, match="string"):
        legacy_cbor.loads(bytes.fromhex("7f61c361a9ff"))


def test_canonical_indefinite_map_sorts_keys_length_first() -> None:
    m = IndefiniteMap({b"aa": 1, 24: 2, -1: 3, 1: 4})
    assert legacy_cbor.dumps(m, canonical=True).hex() == "bf0104200318180242616101ff"


# --- tags --------------------------------------------------------------------------

BUILTIN_TAGS = (0, 1, 2, 3, 4, 5, 25, 28, 29, 30, 35, 36, 37, 52, 54, 100, 256, 258)
BUILTIN_TAGS += (260, 261, 1004, 43000, 55799)


@pytest.mark.parametrize("tag", BUILTIN_TAGS)
def test_raw_tags_returns_every_tag_raw(tag: int) -> None:
    data = cbor2.dumps(CBORTag(tag, [1, 2]))
    v = legacy_cbor.loads(data, raw_tags=True)
    assert type(v) is CBORTag and v.tag == tag and v.value == [1, 2]
    assert legacy_cbor.dumps(v) == data


@pytest.mark.parametrize("hex_in", ["d8344401020304", "d8365020010db8000000000000000000000001"])
def test_ip_tags_stay_tags(hex_in: str) -> None:
    # cbor2 6 decodes tags 52 and 54 (IP addresses); cbor2pure 5.8 did not.
    assert type(legacy_cbor.loads(bytes.fromhex(hex_in))) is CBORTag


def test_self_describe_content_is_not_forced_immutable() -> None:
    assert legacy_cbor.loads(bytes.fromhex("d9d9f7820102")) == [1, 2]


# --- errors, limits ----------------------------------------------------------------


@pytest.mark.parametrize("hex_in", ["82ff", "f810", "c0626161", "d81e9fff", "ff"])
def test_decode_failures_are_value_errors(hex_in: str) -> None:
    with pytest.raises(ValueError) as err:
        legacy_cbor.loads(bytes.fromhex(hex_in))
    assert isinstance(err.value, cbor2.CBORDecodeError)


@pytest.mark.parametrize("hex_in", ["8201", "5a00000010aa", "9f01", ""])
def test_truncated_input_is_eof(hex_in: str) -> None:
    with pytest.raises(EOFError) as err:
        legacy_cbor.loads(bytes.fromhex(hex_in))
    assert isinstance(err.value, cbor2.CBORDecodeError)


def test_encode_failures_are_type_errors() -> None:
    with pytest.raises(TypeError):
        legacy_cbor.dumps(memoryview(b"a"))  # cbor2 6 alone would write an array
    with pytest.raises(TypeError):
        legacy_cbor.dumps(object())


def test_no_nesting_limit() -> None:
    depth = 20_000  # cbor2 6 stops at 400 by default
    v = legacy_cbor.loads(b"\x81" * depth + b"\x00")
    for _ in range(depth):
        v = v[0]
    assert v == 0
    assert sys.getrecursionlimit() < depth  # decoding is iterative


def test_load_leaves_the_stream_after_the_item() -> None:
    fp = io.BytesIO(bytes.fromhex("83019f0203ff5f4161ff"))
    fp.seek(1)
    assert legacy_cbor.load(fp) == 1 and fp.tell() == 2
    assert legacy_cbor.load(fp) == [2, 3] and fp.tell() == 6
    assert legacy_cbor.load(fp) == b"a" and fp.tell() == 10


def test_trailing_bytes_are_ignored() -> None:
    assert legacy_cbor.loads(bytes.fromhex("0102")) == 1


@pytest.mark.parametrize(
    ("hex_in", "value"),
    [("c240", 0), ("c25fff", 0)],
)
def test_bignums_cbor2pure_rejected(hex_in: str, value: int) -> None:
    # Documented difference: cbor2pure 5.8 rejected these, cbor2 6 decodes them.
    assert legacy_cbor.loads(bytes.fromhex(hex_in)) == value
