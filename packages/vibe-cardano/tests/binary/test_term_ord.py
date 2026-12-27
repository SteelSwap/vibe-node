"""Maps and sets keyed by a cborg ``Term`` order and collapse as Haskell's do (VNODE-624).

``term_ord_corpus.py`` gives, for each case, the ``Map``/``Set`` that
``decodeMap decodeTerm decodeTerm`` / ``decodeSet decodeTerm`` build at each
version, read from cborg-0.2.10.0's derived ``Ord Term`` and the
cardano-ledger-binary container decoders (see its docstring).

Two checks:

* vibe's ``decode_map`` / ``decode_set`` over ``decode_term`` give the
  corpus's result: order, the surviving key's chunks and value, or failure;
* vibe gives the 11.2.4 ledger oracle's answer, frozen in
  ``golden/term_ord.oracle.jsonl`` (``decode_primitive``, decoders
  ``map_term`` / ``set_term``, infra/ledger-oracle ``LedgerOracle.Primitive``),
  and the corpus agrees with it. The pinned image predates those decoders, so
  these tests skip until the image is rebuilt and the table recorded with
  ``python -m vibe.tools.oracle.primitive_table --corpus
  packages/vibe-cardano/tests/binary/term_ord_corpus.py --out
  packages/vibe-cardano/tests/binary/golden/term_ord.oracle.jsonl``.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

import pytest

from vibe.cardano.binary import decoder as D
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorDeserialiseFailure,
    Version,
    decode_full_decoder,
)
from vibe.cardano.binary.encoder import encode_term, serialize_encoding
from vibe.cardano.binary.term import Term, TermKind
from vibe.tools.conformance.divergences import require_frozen

from .term_ord_corpus import CASES, FAIL, Case, project_value, to_jsonl

pytestmark = [pytest.mark.serialization, pytest.mark.golden]

GOLDEN = Path(__file__).parent / "golden" / "term_ord.oracle.jsonl"
PENDING = (
    "VNODE-624: term_ord oracle table not recorded: the map_term/set_term decode_primitive "
    "decoders are in the pinned e4 ledger-oracle image, and the table is held off "
    "(docs/development/milestones.md, held off, S0/S4)"
)


def _term(d: Decoder) -> Term:
    return d.decode_term()


DECODERS = {
    "map_term": lambda d: D.decode_map(d, _term, _term),
    "set_term": lambda d: D.decode_set(d, _term),
}


def _decode(case: Case, version: int) -> object:
    """The vibe result, or ``(FAIL, offset)``."""
    try:
        return decode_full_decoder(Version(version), case.id, DECODERS[case.decoder], case.data)
    except DecoderErrorDeserialiseFailure as e:
        return (FAIL, e.offset)


def _cbor(version: int, t: Term) -> str:
    return serialize_encoding(Version(version), lambda e: encode_term(e, t)).hex()


def _items(got: object) -> list[tuple[Term, ...]]:
    if isinstance(got, dict):
        return list(got.items())
    assert isinstance(got, frozenset)
    return [(x,) for x in sorted(got)]


def _term_json(t: object) -> object:
    """``termJson`` (LedgerOracle/Primitive.hs): a lazy string shows its content."""
    if isinstance(t, Term):
        v = t.value
        if t.kind is TermKind.BYTES_I or t.kind is TermKind.STRING_I:
            v = (b"" if t.kind is TermKind.BYTES_I else "").join(v)  # type: ignore[arg-type]
        return {"term": t.kind.value, "value": _term_json(v)}
    if isinstance(t, bytes):
        return {"bytes": t.hex()}
    if isinstance(t, tuple):
        return [_term_json(x) for x in t]
    if isinstance(t, float):
        if math.isnan(t):
            return "nan"
        if math.isinf(t):
            return {"float": "inf" if t > 0 else "-inf"}
    return t


def _oracle_value(version: int, got: object) -> object:
    """The vibe result in the oracle's ``map_term`` / ``set_term`` JSON."""

    def out(t: Term) -> dict:
        return {"term": _term_json(t), "cbor": _cbor(version, t)}

    if isinstance(got, dict):
        return {"map": [[out(k), out(v)] for k, v in got.items()]}
    return {"set": [out(x) for x in sorted(got)]}  # type: ignore[call-overload]


@pytest.mark.parametrize(
    ("case", "version"),
    [pytest.param(c, v, id=f"{c.id}-v{v}") for c in CASES for v in c.versions],
)
def test_vibe_matches_the_corpus(case: Case, version: int) -> None:
    got = _decode(case, version)
    if case.expect == FAIL:
        assert isinstance(got, tuple) and got[0] == FAIL, got
        return
    assert not (isinstance(got, tuple) and got[:1] == (FAIL,)), got
    assert [[_cbor(version, t) for t in item] for item in _items(got)] == case.expect


def _golden_rows() -> list[dict]:
    return [
        json.loads(line)
        for line in require_frozen(GOLDEN, PENDING).read_text().splitlines()
        if line
    ]


def _same(a: object, b: object) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    return a == b


def test_golden_covers_and_confirms_the_corpus() -> None:
    rows = _golden_rows()
    corpus = [json.loads(line) for line in to_jsonl().splitlines()]
    assert [(r["id"], r["version"], r["decoder"], r["cbor"]) for r in corpus] == [
        (r["id"], r["version"], r["decoder"], r["cbor"]) for r in rows
    ]
    for c, r in zip(corpus, rows, strict=True):
        want = project_value(r["verdict"]["value"]) if r["verdict"]["ok"] else FAIL
        assert _same(c["expect"], want), (c["id"], c["version"], c["expect"], want)


_OFFSET = re.compile(r"^DeserialiseFailure (\d+) ")


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_vibe_matches_the_oracle(case: Case) -> None:
    rows = [r for r in _golden_rows() if r["id"] == case.id]
    assert sorted(r["version"] for r in rows) == sorted(case.versions)
    for r in rows:
        got = _decode(case, r["version"])
        verdict = r["verdict"]
        if verdict["ok"]:
            assert _same(_oracle_value(r["version"], got), verdict["value"]), r["version"]
        else:
            m = _OFFSET.match(verdict["error"]["text"])
            assert m, verdict
            assert got == (FAIL, int(m.group(1))), (r["version"], got, verdict)
