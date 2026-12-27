"""The binary decoder against the Haskell-derived corpus (``primitive_corpus.CASES``).

For every case and version, ``decode_full_decoder`` must give the verdict
Haskell's ``decodeFullDecoder`` gives: the same value, a
``DecoderErrorDeserialiseFailure``, or a ``DecoderErrorLeftover``. The
expectations come from the ledger-binary source and test suite at the 11.2.4
pins (see each case's ``why``). The 11.2.4 oracle run over the same table
(``to_jsonl``, module m7.0.10) confirmed the rows once marked
``oracle_pending``; ``test_decoder_oracle.py`` checks its frozen verdicts.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable

import pytest

from vibe.cardano.binary import decoder as D
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    Version,
    decode_full_decoder,
    decode_nested_cbor,
)

from .primitive_corpus import CASES, FAIL, LEFTOVER, Case, to_jsonl

pytestmark = [pytest.mark.serialization, pytest.mark.unit]


def _int(d: Decoder) -> int:
    return d.decode_int()


def _sum01(d: Decoder, tag: int) -> tuple[int, object]:
    if tag == 0:
        return 1, "C0"
    if tag == 1:
        return 2, ("C1", d.decode_int())
    d.fail(f"bad tag {tag}")


def _sparse(acc: dict[int, int], key: int) -> Callable[[Decoder], dict[int, int]] | None:
    if key in (0, 1):
        return lambda d: {**acc, key: d.decode_int()}
    return None


DECODERS: dict[str, Callable[[Decoder], object]] = {
    "word": lambda d: d.decode_word(),
    "word8": lambda d: d.decode_word8(),
    "word16": lambda d: d.decode_word16(),
    "word32": lambda d: d.decode_word32(),
    "word64": lambda d: d.decode_word64(),
    "word_canonical": lambda d: d.decode_word_canonical(),
    "int": lambda d: d.decode_int(),
    "int8": lambda d: d.decode_int8(),
    "integer": lambda d: d.decode_integer(),
    "natural": lambda d: d.decode_natural(),
    "double": lambda d: d.decode_double(),
    "float": lambda d: d.decode_float(),
    "bool": lambda d: d.decode_bool(),
    "null": lambda d: d.decode_null(),
    "simple": lambda d: d.decode_simple(),
    "bytes": lambda d: d.decode_bytes(),
    "string": lambda d: d.decode_string(),
    # The oracle's ``Fixed2`` runs ``guardFixedSized @Fixed2`` (infra/ledger-oracle Primitive.hs:121-126).
    "fixed2": lambda d: d.decode_fixed_sized(2, "Fixed2"),
    "list_len": lambda d: d.decode_list_len(),
    "list_len_or_indef": lambda d: d.decode_list_len_or_indef(),
    "map_len_or_indef": lambda d: d.decode_map_len_or_indef(),
    "tag": lambda d: d.decode_tag(),
    "set_int": lambda d: D.decode_set(d, _int),
    "map_int": lambda d: D.decode_map(d, _int, _int),
    "list_int": lambda d: D.decode_list(d, _int),
    "nonempty_int": lambda d: D.decode_non_empty_list(d, _int),
    "maybe_int": lambda d: D.decode_maybe(d, _int),
    "smaybe_int": lambda d: D.decode_strict_maybe(d, _int),
    "either_int": lambda d: D.decode_either(d, _int, _int),
    "rational": D.decode_rational,
    "record2": lambda d: D.decode_record_named(
        d, "R", lambda _r: 2, lambda d: (d.decode_int(), d.decode_int())
    ),
    "sum01": lambda d: D.decode_record_sum(d, "S", _sum01),
    "sparse": lambda d: D.decode_sparse_keyed(d, "R", [(0, "a")], {}, _sparse),
    "nested_int": lambda d: decode_nested_cbor(d, _int, "Int"),  # ``label (Proxy @Int)``
    "term": lambda d: d.decode_term(),
}


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
def test_corpus_case(case: Case) -> None:
    decoder = DECODERS[case.decoder]
    for version in case.versions:
        v = Version(version)
        if case.expect == FAIL:
            with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
                decode_full_decoder(v, case.id, decoder, case.data)
            assert ei.value.label == case.id
        elif case.expect == LEFTOVER:
            with pytest.raises(DecoderErrorLeftover):
                decode_full_decoder(v, case.id, decoder, case.data)
        elif case.expect == "nan":
            got = decode_full_decoder(v, case.id, decoder, case.data)
            assert isinstance(got, float) and math.isnan(got)
        else:
            got = decode_full_decoder(v, case.id, decoder, case.data)
            assert got == case.expect, f"v{version}"
            assert case.expect is None or type(got) is type(case.expect), f"v{version}"
            if case.decoder == "map_int":
                # Haskell's Map iterates in ascending key order (Decoder.hs:800-846).
                assert list(got) == sorted(case.expect), f"v{version}"


def test_every_decoder_is_exercised() -> None:
    assert {c.decoder for c in CASES} == set(DECODERS)


def test_corpus_exports_for_the_oracle() -> None:
    rows = [json.loads(line) for line in to_jsonl().splitlines()]
    assert len(rows) == sum(len(c.versions) for c in CASES)
    assert {r["version"] for r in rows} == {1, 2, 8, 9, 12}
    assert all(set(r) >= {"id", "decoder", "version", "cbor", "expect"} for r in rows)


@pytest.mark.parametrize("version", [1, 9, 12])
def test_nested_cbor_inner_failure_fails_the_outer_decoder_with_its_text(version: int) -> None:
    """An inner ``DeserialiseFailure`` reaches the outer decoder through ``cborError``.

    ``decodeNestedCbor`` is ``either cborError pure $ decodeFull' version bs``
    (cardano-ledger-binary Decoding.hs:222-226): the inner failure is rendered with
    ``Buildable DecoderError`` (cardano-binary FromCBOR.hs:131-183) under the inner
    type's label, and the outer decoder fails with that text where it stands, after
    the tag-24 bytes (offset 4), not at the inner offset. The oracle table has no
    such row (its nested cases are accepted, a leftover or a bad tag), so this pins
    the Haskell source's behaviour.
    """
    with pytest.raises(DecoderErrorDeserialiseFailure) as ei:
        # 24(h'f6'): the inner item is ``null`` where an ``Int`` is due.
        decode_full_decoder(
            Version(version), "outer", DECODERS["nested_int"], bytes.fromhex("d81841f6")
        )
    assert ei.value.offset == 4
    assert ei.value.message == (
        "Deserialisation failure while decoding Int.\n"
        'CBOR failed with error: DeserialiseFailure 0 "expected int"'
    )
