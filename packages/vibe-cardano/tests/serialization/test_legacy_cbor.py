"""``legacy_cbor`` keeps the deployed node's CBOR values and bytes on the cbor2 6.x fork (m7.1.1c).

The baseline is what ``main``'s node did at runtime, not plain ``cbor2pure``: the node
always imported pycardano 0.19.2, which patches cbor2pure 5.8.1 on import (tag 258
stays ``CBORTag(258, [...])`` in wire order; an indefinite-length array decodes as
``IndefiniteFrozenList``, which is not a ``list`` and which ``cbor2pure.dumps`` cannot
encode). ``golden/legacy_cbor_main_runtime.jsonl`` was recorded that way by
``golden/record_legacy_cbor_baseline.py`` in ``main``'s environment (cbor2pure fork
commit ``f59150a``, pycardano 0.19.2, ``PYTHONHASHSEED=0``); that script says how to
recreate it. Rows, each input with ``raw_tags`` off and on:

* ``cbor``: 417 small inputs (71 hand-written indefinite/tag/simple-value cases and
  random structures): the decoded value (described by ``_describe``; ``IAK`` marks an
  indefinite array in an immutable position), the bytes ``dumps`` and
  ``dumps(canonical=True)`` gave (or the error), and the same through pycardano's
  ``default_encoder``;
* ``path``: every vendored consensus golden and ledger ``.cbor`` file, as SHA-256
  digests of the same;
* ``error_cbor``: 4,743 mutated and random inputs with the decode outcome (both
  ``raw_tags`` settings). The 68 ``cbor`` rows the patched decoder rejects carry an
  outcome too, and are tallied with them.

Where ``legacy_cbor`` differs from the deployed node, the tests below pin the
difference and its count; ``legacy_cbor``'s docstring lists them.
"""

from __future__ import annotations

import collections
import hashlib
import io
import json
import sys
from pathlib import Path
from typing import Any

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
GOLDEN = Path(__file__).parent / "golden" / "legacy_cbor_main_runtime.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines()]
SMALL = [r for r in ROWS if "cbor" in r and "outcome" not in r]
REAL = [r for r in ROWS if "path" in r]
OUTCOMES = [r for r in ROWS if "outcome" in r]


def _describe(v: object, depth: int = 0) -> object:
    """Type-exact description of a decoded value (as the recorder describes it)."""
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


def _immutable_as_tuple(d: Any) -> Any:
    """``IAK`` (main: ``IndefiniteFrozenList`` in a map key) is a tuple in legacy_cbor."""
    if isinstance(d, list):
        if len(d) == 2 and d[0] == "IAK":
            return ["T", _immutable_as_tuple(d[1])]
        return [_immutable_as_tuple(x) for x in d]
    return d


def _has_iak(d: Any) -> bool:
    return isinstance(d, list) and (d[:1] == ["IAK"] or any(_has_iak(x) for x in d))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_json(d: Any) -> str:
    return _sha(json.dumps(d, sort_keys=True).encode())


def _expected_bytes(row: dict, field: str) -> Any:
    # main's cbor2pure.dumps raised CBOREncodeTypeError on IndefiniteFrozenList;
    # legacy_cbor writes it back indefinite, as pycardano's default_encoder does.
    want = row[field]
    return row[f"{field}_pycardano"] if isinstance(want, dict) else want


def _kind(exc: BaseException) -> list[str]:
    return [
        n for n, c in (("V", ValueError), ("E", EOFError), ("T", TypeError)) if isinstance(exc, c)
    ]


def test_golden_is_complete() -> None:
    assert len(SMALL) == 766
    assert len(REAL) == 856
    assert len(OUTCOMES) == 4_811


def _has_fraction(d: Any) -> bool:
    return isinstance(d, list) and (d[:1] == ["Fraction"] or any(_has_fraction(x) for x in d))


@pytest.mark.parametrize("row", SMALL, ids=lambda r: f"{r['cbor'][:24]}-{r['raw_tags']}")
def test_small_inputs_match_main_runtime(row: dict) -> None:
    data = bytes.fromhex(row["cbor"])
    if row["cbor"] in MALFORMED_RATIONALS and not row["raw_tags"]:
        # main decoded a tag 30 that is not a two-element array (an empty
        # indefinite array gave Fraction(0, 1)); cbor2 6 rejects it.
        assert _has_fraction(row["value"])
        with pytest.raises(ValueError, match="rational"):
            legacy_cbor.loads(data)
        return
    value = legacy_cbor.loads(data, raw_tags=row["raw_tags"])
    assert _describe(value) == _immutable_as_tuple(row["value"])
    for field, canonical in (("dumps", False), ("canonical", True)):
        got = legacy_cbor.dumps(value, canonical=canonical).hex()
        if _has_iak(row["value"]):
            # main could not encode these at all; the key re-encodes definite here.
            assert isinstance(row[field], dict)
            assert _describe(legacy_cbor.loads(bytes.fromhex(got), raw_tags=row["raw_tags"])) == (
                _describe(value)
            )
        else:
            assert got == _expected_bytes(row, field)


def test_vendored_goldens_match_main_runtime() -> None:
    if not (ROOT / REAL[0]["path"]).exists():
        pytest.skip("vendor submodules are not checked out")
    mismatches = []
    for row in REAL:
        value = legacy_cbor.loads((ROOT / row["path"]).read_bytes(), raw_tags=row["raw_tags"])
        got = (
            _sha_json(_describe(value)),
            _sha(legacy_cbor.dumps(value)),
            _sha(legacy_cbor.dumps(value, canonical=True)),
        )
        want = (row["value"], _expected_bytes(row, "dumps"), _expected_bytes(row, "canonical"))
        if got != want:
            mismatches.append((row["path"], row["raw_tags"]))
    # The one vendored file with an indefinite array inside a map key (IAK): main
    # decoded it as IndefiniteFrozenList and could not re-encode it.
    iak = "vendor/cardano-ledger/eras/alonzo/impl/golden/translations.cbor"
    assert mismatches == [(iak, False), (iak, True)]


def test_behaviour_changes_are_the_documented_ones() -> None:
    """Pin the count of each difference from the deployed node (see the docstring)."""
    iak = sum(_has_iak(r["value"]) for r in SMALL)
    reencoded = sum(isinstance(r["dumps"], dict) for r in SMALL)
    real_reencoded = sum(isinstance(r["dumps"], dict) for r in REAL)
    rationals = sum(r["cbor"] in MALFORMED_RATIONALS and not r["raw_tags"] for r in SMALL)
    assert (iak, reencoded, real_reencoded, rationals) == (6, 292, 120, 9)


MALFORMED_RATIONALS = frozenset(
    (
        "9f827fffbf0044774bdcd3017fffffbf00d81e80ffff",
        "d905009fbf00a3007f6168ff01d81e5f41624191ff02d8181201a200c67f616aff01bf00f93c0001f93c00"
        "ffffbf00060182a300f93c000143ef5355022481f93c0002bf00bf00310143aef831ff01817f61756178ff"
        "02a0ffffa100a200817f6176ff01bfffff",
        "d81e9fff",
        "837f6178ff815fff9f7f61776176ff83d81e8081809f03ffff",
        "81a2000d01d81ebf00a1005fff01bf004191017f616e616dff025f4177415fffffff",
        "d866a20082a300bf000fff010c02f93c00bfff019fd81ea2002201f93c00a300bf007f6175ffff01bfff02"
        "bf004164010b025f4196ffffa0ff",
        "8340a100c6a10082446dfc3a8af93c009fc7d81ea200410301f93c009f9fff9fff815fffff9f81bf0044e8"
        "f5489effd87943de72c7ffff",
        "a300d905007f61766176ff0182835fffd81e5f41a1ff7fffbf00d818bf007f61666161ffffff029fff",
        "a300d81e4001f93c000236",
    )
)


def test_decode_outcomes_match_main_runtime() -> None:
    """Decode verdicts and error classes against the deployed node, as a pinned tally."""
    tally: collections.Counter[tuple[str, str]] = collections.Counter()
    cases = [(r["cbor"], r["raw_tags"], r["outcome"]) for r in OUTCOMES if "cbor" in r]
    for r in OUTCOMES:
        if "error_cbor" in r:
            cases.append((r["error_cbor"], False, r["outcome"]))
            cases.append((r["error_cbor"], True, r["outcome_raw_tags"]))
    for hex_in, raw_tags, outcome in cases:
        try:
            legacy_cbor.loads(bytes.fromhex(hex_in), raw_tags=raw_tags)
            got = "ok"
        except Exception as exc:
            got = "".join(_kind(exc))
        want = outcome if outcome == "ok" else "".join(outcome)
        tally[(want, got)] += 1
    assert dict(tally) == EXPECTED_OUTCOMES


# (main's outcome, legacy_cbor's): "ok" or the error's classes, V = ValueError,
# E = EOFError, T = TypeError. Each off-diagonal entry is a documented difference:
EXPECTED_OUTCOMES: dict[tuple[str, str], int] = {
    ("ok", "ok"): 4094,
    ("V", "V"): 1905,
    ("E", "E"): 3181,
    # main read on past a lone break code or a 0xf8 simple value below 32 and ran
    # out of input; cbor2 6 rejects the byte itself (79). Since cbor2 6.3.0.post1
    # (M7.1.4d, theeldermillenial/cbor2#4 and #7) also a malformed tag-30 element
    # that main read on past (14): cbor2 refuses it in place, "error decoding
    # rational: expected integer", as Haskell's decodeRationalWithoutTag does.
    ("E", "V"): 93,
    # malformed standard tags (tag 0/1 content, bignum content): main raised
    # TypeError from the tag decoder; now a decode error (a ValueError).
    ("T", "V"): 58,
    # a length beyond sys.maxsize: main said ValueError, cbor2 6 says end of input
    # (one more such row, behind a malformed tag-30 element, is a ValueError again
    # since 6.3.0.post1, counted in ("V", "V")).
    ("V", "E"): 17,
    # an empty bignum (c240, c25fff): main rejected it, cbor2 6 decodes 0.
    ("V", "ok"): 2,
    # main accepted, cbor2 6 rejects: a top-level lone break code, 0xf8 below 32,
    # malformed tags (tag 30 not a pair, tag 0 not a string, ...).
    ("ok", "V"): 204,
}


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
