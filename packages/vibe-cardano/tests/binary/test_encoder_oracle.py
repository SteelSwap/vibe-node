"""vibe's encoder writes the bytes the 11.2.4 ledger oracle writes.

``golden/coders.oracle.jsonl`` holds, for every ``encode_primitive`` row of
``coders_corpus.ENCODE_CASES``, Haskell's ``serialize' version`` of one
cardano-ledger-binary encoder (cardano-ledger-binary 1.10.1.0, cborg 0.2.10.0;
infra/ledger-oracle ``LedgerOracle.Coders``). Each row is re-encoded here
with ``vibe.cardano.binary.encoder`` (and, for the ``coders_*`` rows,
``vibe.cardano.binary.coders``) and must give the same bytes: integers at every
head-width boundary and as bignums, the three float widths and their NaN,
tags, simple values, the version-gated list/set/map length rules, the
``StrictMaybe`` forms, ratios, IP addresses, nested CBOR, ``Term`` and the
Coders record, sum and sparse layouts.

Regenerate the table with ``python -m vibe.tools.oracle.coders_table``.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.binary import encoder as enc
from vibe.cardano.binary.decoding import Version, decode_full_decoder
from vibe.cardano.binary.encoder import Encoder, serialize_encoding
from vibe.cardano.binary.term import decode_term

from .coders_corpus import ENCODE_CASES, to_jsonl
from .coders_types import ENCODERS as CODERS_ENCODERS

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

GOLDEN = Path(__file__).parent / "golden" / "coders.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
ENCODE_ROWS = [r for r in ROWS if r["op"] == "encode_primitive"]


def _float(v: object) -> float:
    special = {"nan": float("nan"), "inf": float("inf"), "-inf": float("-inf"), "-0": -0.0}
    return special.get(v, v)  # type: ignore[arg-type,return-value]


def _integer(e: Encoder, n: int) -> None:
    e.encode_integer(n)


def _ratio(v: list[int]) -> Fraction:
    return Fraction(v[0], v[1])


def _term(e: Encoder, hex_: str) -> None:
    t = decode_full_decoder(e.version, "term", decode_term, bytes.fromhex(hex_))
    enc.encode_term(e, t)


def _foldable_map(e: Encoder, xs: list[int | None]) -> None:
    def entry(i: int, x: int | None):
        if x is None:
            return None
        return lambda e: (e.encode_word(i), e.encode_integer(x))

    enc.encode_foldable_map_encoder(e, entry, xs)


PRIMITIVES: dict[str, Callable[[Encoder, Any], None]] = {
    "integer": Encoder.encode_integer,
    "natural": Encoder.encode_natural,
    "word": Encoder.encode_word,
    "word8": Encoder.encode_word8,
    "word16": Encoder.encode_word16,
    "word32": Encoder.encode_word32,
    "word64": Encoder.encode_word64,
    "int": Encoder.encode_int,
    "int8": Encoder.encode_int8,
    "int16": Encoder.encode_int16,
    "int32": Encoder.encode_int32,
    "int64": Encoder.encode_int64,
    "bytes": lambda e, v: e.encode_bytes(bytes.fromhex(v)),
    "string": Encoder.encode_string,
    "bool": Encoder.encode_bool,
    "null": lambda e, _: e.encode_null(),
    "undef": lambda e, _: e.encode_undef(),
    "simple": Encoder.encode_simple,
    "tag": lambda e, v: (e.encode_tag(v[0]), e.encode_integer(v[1])),
    "half": lambda e, v: e.encode_float16(_float(v)),
    "float": lambda e, v: e.encode_float(_float(v)),
    "double": lambda e, v: e.encode_double(_float(v)),
    "list_len": Encoder.encode_list_len,
    "map_len": Encoder.encode_map_len,
    "pre_encoded": lambda e, v: e.encode_pre_encoded(bytes.fromhex(v)),
    "term": _term,
    "list": lambda e, v: enc.encode_list(e, _integer, v),
    "nested_list": lambda e, v: enc.encode_list(
        e, lambda e, xs: enc.encode_list(e, _integer, xs), v
    ),
    "seq": lambda e, v: enc.encode_strict_seq(e, _integer, v),
    "set": lambda e, v: enc.encode_set(e, _integer, set(v)),
    "map": lambda e, v: enc.encode_map(e, _integer, _integer, {k: x for k, x in v}),
    "map_of_sets": lambda e, v: enc.encode_map(
        e, _integer, lambda e, xs: enc.encode_set(e, _integer, xs), {k: set(x) for k, x in v}
    ),
    "foldable_encoder": lambda e, v: enc.encode_foldable_encoder(e, _integer, v),
    "def_len_list": lambda e, v: enc.encode_foldable_as_def_len_list(e, _integer, v),
    "indef_len_list": lambda e, v: enc.encode_foldable_as_indef_len_list(e, _integer, v),
    "foldable_map_encoder": _foldable_map,
    "maybe": lambda e, v: enc.encode_maybe(e, _integer, v),
    "strict_maybe": lambda e, v: enc.encode_strict_maybe(e, _integer, v),
    "null_maybe": lambda e, v: enc.encode_null_maybe(e, _integer, v),
    "null_strict_maybe": lambda e, v: enc.encode_null_strict_maybe(e, _integer, v),
    "tuple": lambda e, v: enc.encode_tuple(e, _integer, _integer, tuple(v)),
    "rational": lambda e, v: enc.encode_rational(e, _ratio(v)),
    "ratio_no_tag": lambda e, v: enc.encode_ratio_no_tag(e, _integer, _ratio(v)),
    "ratio_with_tag": lambda e, v: enc.encode_ratio_with_tag(e, _integer, _ratio(v)),
    "version": lambda e, v: enc.encode_version(e, Version(v)),
    "ipv4": lambda e, v: enc.encode_ipv4(e, ipaddress.IPv4Address(v)),
    "ipv6": lambda e, v: enc.encode_ipv6(e, ipaddress.IPv6Address(v)),
    "nested_cbor": enc.encode_nested_cbor,
}
ALL_ENCODERS = PRIMITIVES | CODERS_ENCODERS

# ``Term`` keeps an indefinite-length string as one chunk; cborg's ``TBytesI`` /
# ``TStringI`` keep the chunk boundaries (gap: "Term flattens indefinite-length
# string chunks", docs/specs/gaps/serialization.md).
TERM_CHUNKS = {"term-8-5f41014102ff"}


def test_golden_covers_the_corpus() -> None:
    corpus = [json.loads(line) for line in to_jsonl().splitlines()]
    corpus = [r for r in corpus if r["op"] == "encode_primitive"]
    assert [(r["id"], r["encoder"], r["version"], r["value"]) for r in corpus] == [
        (r["id"], r["encoder"], r["version"], r["value"]) for r in ENCODE_ROWS
    ]
    assert {c.encoder for c in ENCODE_CASES} == set(ALL_ENCODERS)


def _param(row: dict):
    marks = ()
    if row["id"] in TERM_CHUNKS:
        marks = pytest.mark.xfail(
            strict=True, reason="Term flattens indefinite-length string chunks (gap, m7.1.3)"
        )
    return pytest.param(row, id=f"{row['id']}-v{row['version']}", marks=marks)


@pytest.mark.parametrize("row", [_param(r) for r in ENCODE_ROWS])
def test_vibe_encoding_is_haskells(row: dict) -> None:
    f = ALL_ENCODERS[row["encoder"]]
    got = serialize_encoding(Version(row["version"]), lambda e: f(e, row["value"]))
    assert got.hex() == row["cbor"]


def test_term_round_trip_keeps_every_other_golden_byte() -> None:
    """Every ``term`` row's oracle bytes decode and re-encode to themselves in vibe."""
    rows = [r for r in ENCODE_ROWS if r["encoder"] == "term" and r["id"] not in TERM_CHUNKS]
    assert rows
    for r in rows:
        b = bytes.fromhex(r["cbor"])
        v = Version(r["version"])
        t = decode_full_decoder(v, "term", decode_term, b)
        assert serialize_encoding(v, lambda e, t=t: enc.encode_term(e, t)) == b, r["id"]
