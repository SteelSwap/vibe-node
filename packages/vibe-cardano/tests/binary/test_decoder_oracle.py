"""The binary decoder against the 11.2.4 ledger oracle's frozen verdicts.

``golden/primitive_decoders.oracle.jsonl`` is the ledger oracle's answer
(infra/ledger-oracle, ``decode_primitive``; module m7.0.10) for every row of
``primitive_corpus.to_jsonl()``: ``decodeFullDecoder version label <decoder>
bytes`` run by cardano-ledger-binary 1.10.1.0 and cborg 0.2.10.0, the
libraries cardano-node 11.2.4 links
(vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:109-127).
Regenerate it with ``python -m vibe.tools.oracle.primitive_table`` (needs the
oracle image; ``--check`` compares without writing).

Two checks, both offline:

* the corpus's own expectations equal the oracle's verdicts, so every
  ``why`` citation is confirmed by running Haskell;
* vibe's ``decode_full_decoder`` gives the oracle's verdict, value for value.
  A row where vibe differs is a strict-xfail entry in
  ``tests/conformance/divergences/serialization.toml`` owned by m7.1.1.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    Version,
    decode_full_decoder,
)

from .primitive_corpus import CASES, FAIL, LEFTOVER, Case, _json_value, to_jsonl
from .test_decoder_corpus import DECODERS

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

GOLDEN = Path(__file__).parent / "golden" / "primitive_decoders.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
BY_CASE: dict[str, list[dict]] = {}
for _row in ROWS:
    BY_CASE.setdefault(_row["id"], []).append(_row)

KIND = {"DeserialiseFailure": FAIL, "Leftover": LEFTOVER}


def _same(a: object, b: object) -> bool:
    """JSON equality where 1 == 1.0 but bools only equal bools."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def _expectation(verdict: dict) -> object:
    return verdict["value"] if verdict["ok"] else KIND[verdict["error"]["kind"]]


def _vibe(case: Case, version: int) -> object:
    """Return vibe's verdict in the oracle's vocabulary."""
    try:
        got = decode_full_decoder(Version(version), case.id, DECODERS[case.decoder], case.data)
    except DecoderErrorDeserialiseFailure:
        return FAIL
    except DecoderErrorLeftover:
        return LEFTOVER
    if isinstance(got, float) and math.isnan(got):
        return "nan"
    if case.decoder == "sparse":
        # The accumulator is the harness's own (a dict here, a Map in the
        # oracle), so only its contents count, not the order keys arrived in.
        got = dict(sorted(got.items()))
    # Round-trip through JSON so tuples compare as the oracle's lists.
    return json.loads(json.dumps(_json_value(got)))


def test_golden_covers_the_corpus_and_confirms_it() -> None:
    corpus = [json.loads(line) for line in to_jsonl().splitlines()]
    assert [(r["id"], r["version"], r["decoder"], r["cbor"]) for r in corpus] == [
        (r["id"], r["version"], r["decoder"], r["cbor"]) for r in ROWS
    ]
    disagree = [
        (c["id"], c["version"], c["expect"], _expectation(o["verdict"]))
        for c, o in zip(corpus, ROWS, strict=True)
        if not _same(c["expect"], _expectation(o["verdict"]))
    ]
    assert disagree == []
    assert not any(c["oracle_pending"] for c in corpus)


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_vibe_matches_oracle(case: Case) -> None:
    rows = BY_CASE[case.id]
    assert sorted(r["version"] for r in rows) == sorted(case.versions)
    for row in rows:
        want = _expectation(row["verdict"])
        got = _vibe(case, row["version"])
        assert _same(got, want), f"v{row['version']}: vibe {got!r}, Haskell {want!r}"


# Every failure, cborg's own (``expected word``) or cardano-ledger-binary's (a
# ``DecoderError`` through ``cborError``, a ``fail`` of a combinator), must be
# Haskell's whole text at Haskell's offset (m7.1.1b: the ``Buildable
# DecoderError`` texts, ``guardFixedSized``, ``decodeSparseKeyed``).
FAILURE_ROWS = [
    r
    for r in ROWS
    if not r["verdict"]["ok"] and r["verdict"]["error"]["kind"] == "DeserialiseFailure"
]
LEFTOVER_ROWS = [
    r for r in ROWS if not r["verdict"]["ok"] and r["verdict"]["error"]["kind"] == "Leftover"
]


def _failure_text(row: dict) -> str:
    """Render the failure in the oracle's ``show`` form: ``DeserialiseFailure <offset> "<message>"``."""
    case = next(c for c in CASES if c.id == row["id"])
    try:
        decode_full_decoder(Version(row["version"]), case.id, DECODERS[case.decoder], case.data)
    except DecoderErrorDeserialiseFailure as e:
        return f"DeserialiseFailure {e.offset} {json.dumps(e.message)}"
    return "no failure"


@pytest.mark.parametrize(
    "row", FAILURE_ROWS, ids=[f"{r['id']}-v{r['version']}" for r in FAILURE_ROWS]
)
def test_failure_offset_and_message_match_oracle(row: dict) -> None:
    """The failure's byte offset and its whole message are Haskell's.

    m7.1.1c fix: cbor2 reports every failure at the token's start in its own
    words; the reader maps them back to cborg's (a string cut short in its
    payload fails after its head, ``end of input``, ``invalid UTF8``). m7.1.1b:
    the cardano-ledger-binary failures carry Haskell's texts too.
    """
    want = row["verdict"]["error"]["text"]
    assert _failure_text(row) == want


@pytest.mark.parametrize(
    "row", LEFTOVER_ROWS, ids=[f"{r['id']}-v{r['version']}" for r in LEFTOVER_ROWS]
)
def test_leftover_bytes_match_oracle(row: dict) -> None:
    """``DecoderErrorLeftover`` carries the bytes Haskell left (the oracle shows them in hex)."""
    case = next(c for c in CASES if c.id == row["id"])
    with pytest.raises(DecoderErrorLeftover) as ei:
        decode_full_decoder(Version(row["version"]), case.id, DECODERS[case.decoder], case.data)
    left = bytes(ei.value.leftover)
    assert row["verdict"]["error"]["text"] == f'leftover {len(left)} bytes: "{left.hex()}"'
