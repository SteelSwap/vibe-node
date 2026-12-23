"""Plutus ``Data`` CBOR through :mod:`vibe.cardano.core_types`, against Haskell-produced bytes.

``Data`` and its codec have one owner, the uplc fork (``uplc.ast`` and
``uplc.data_codec``, a port of plutus-core 1.71 ``PlutusCore.Data``); vibe
reaches them only through the core-types facade. The fork's own suite tests
the codec; these are vibe's integration checks that the facade vibe imports
gives Haskell's bytes on the ledger's goldens. Every expectation comes from
Haskell, never from vibe or uplc:

* plutus-core ``test/CBOR/DataStability.hs``: pairs of encodings and the
  ``Data`` both must decode to, read from the vendored source;
* cardano-ledger's Alonzo/Babbage/Conway ``golden/tx.cbor``: every datum,
  redeemer and inline datum, compared with ``exampleDatum``/``redeemerData``
  read from each era's ``Examples.hs``;
* cardano-ledger's ``golden/translations.cbor``: every ``Data`` inside the
  100 random txs and UTxOs per era (Haskell ``Arbitrary`` values, encoded by
  ``encodeData``);
* ``golden/data_oracle_1.71.0.0.json``: the plutus 1.71.0.0 ``uplc`` oracle's
  answers for the boundary cases of :mod:`vibe.cardano.testing.plutus_data_oracle`
  (recorded with ``python -m vibe.cardano.testing.plutus_data_oracle --record``).

Values are compared with :func:`~vibe.cardano.core_types.data_eq` (Haskell's
derived ``Eq Data``), as ledger code must.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.core_types import (
    DataDecodeError,
    data_eq,
    decode_data,
    decode_data_at,
    encode_data,
    memory_usage,
)
from vibe.cardano.testing.haskell_data import data_stability_vectors, haskell_data_binding
from vibe.cardano.testing.plutus_data_oracle import (
    DECODE_CASES,
    ENCODE_CASES,
    MEMORY_BASELINE_USAGE,
    vibe_decode_answer,
    vibe_encode_answer,
)

pytestmark = pytest.mark.golden

ROOT = Path(__file__).resolve().parents[5]
PLUTUS = ROOT / "vendor/plutus"
LEDGER = ROOT / "vendor/cardano-ledger"
DATA_STABILITY = PLUTUS / "plutus-core/plutus-core/test/CBOR/DataStability.hs"
ORACLE_GOLDEN = Path(__file__).parent / "golden/data_oracle_1.71.0.0.json"
ERAS = ("alonzo", "babbage", "conway")

needs_plutus = pytest.mark.skipif(
    not DATA_STABILITY.exists(), reason="vendor/plutus submodule not checked out"
)
needs_ledger = pytest.mark.skipif(
    not (LEDGER / "eras/conway/impl/golden/tx.cbor").exists(),
    reason="vendor/cardano-ledger submodule not checked out",
)


# --- plutus-core CBOR/DataStability.hs -------------------------------------------


@needs_plutus
def test_data_stability_vectors():
    """Both encodings of each ``testData`` entry decode to the Haskell value (DataStability.hs:53-75).

    The second encoding of each pair is today's ``encodeData`` output (indefinite
    non-empty lists), so re-encoding the expected value must reproduce it byte
    for byte.
    """
    vectors = data_stability_vectors(DATA_STABILITY)
    assert len(vectors) >= 9
    for v in vectors:
        assert data_eq(decode_data(v.cbor_old), v.expected), v.name
        assert data_eq(decode_data(v.cbor_new), v.expected), v.name
        assert encode_data(v.expected) == v.cbor_new, v.name


# --- a minimal CBOR span walker (test support, iterative) -------------------------


def _head(buf: bytes, pos: int) -> tuple[int, int | None, int]:
    ib = buf[pos]
    major, ai = ib >> 5, ib & 0x1F
    pos += 1
    if ai < 24:
        return major, ai, pos
    if ai == 31:
        return major, None, pos
    size = 1 << (ai - 24)
    return major, int.from_bytes(buf[pos : pos + size], "big"), pos + size


def _skip(buf: bytes, pos: int) -> int:
    """Offset just past the CBOR item at ``pos``."""
    stack = [1]
    while stack:
        if stack[-1] == 0:
            stack.pop()
            continue
        if stack[-1] < 0 and buf[pos] == 0xFF:
            pos += 1
            stack.pop()
            continue
        if stack[-1] > 0:
            stack[-1] -= 1
        major, arg, pos = _head(buf, pos)
        if major in (2, 3):
            if arg is None:
                stack.append(-1)
            else:
                pos += arg
        elif major == 4:
            stack.append(-1 if arg is None else arg)
        elif major == 5:
            stack.append(-1 if arg is None else 2 * arg)
        elif major == 6:
            stack.append(1)
    return pos


def _array(buf: bytes, pos: int) -> list[int]:
    """Start offsets of the items of the array at ``pos`` (a tag-258 set prefix is skipped)."""
    if buf[pos : pos + 3] == b"\xd9\x01\x02":
        pos += 3
    major, n, pos = _head(buf, pos)
    assert major == 4
    out = []
    while (buf[pos] != 0xFF) if n is None else (len(out) < n):
        out.append(pos)
        pos = _skip(buf, pos)
    return out


def _map(buf: bytes, pos: int) -> list[tuple[int, int]]:
    """(key, value) start offsets of the map at ``pos``."""
    major, n, pos = _head(buf, pos)
    assert major == 5
    out = []
    while (buf[pos] != 0xFF) if n is None else (len(out) < n):
        v = _skip(buf, pos)
        out.append((pos, v))
        pos = _skip(buf, v)
    return out


def _uint(buf: bytes, pos: int) -> int:
    major, arg, _ = _head(buf, pos)
    assert major == 0
    return arg  # type: ignore[return-value]


def _slice(buf: bytes, pos: int) -> bytes:
    return buf[pos : _skip(buf, pos)]


def _inline_datum(buf: bytes, out_pos: int) -> bytes | None:
    """The ``Data`` bytes inside a Babbage-style output's ``[1, #6.24(bytes)]`` datum."""
    if buf[out_pos] >> 5 != 5:  # legacy array output: no inline datum
        return None
    for k, v in _map(buf, out_pos):
        if _uint(buf, k) == 2:
            opt = _array(buf, v)
            if _uint(buf, opt[0]) != 1:
                return None
            tag_pos = opt[1]
            assert buf[tag_pos : tag_pos + 2] == b"\xd8\x18"
            _, n, start = _head(buf, tag_pos + 2)
            return buf[start : start + n]  # type: ignore[operator]
    return None


def _tx_data(buf: bytes, tx_pos: int) -> list[tuple[str, bytes]]:
    """Every datum, redeemer and inline datum of the ledger ``Tx`` at ``tx_pos``."""
    body, wits = _array(buf, tx_pos)[:2]
    found: list[tuple[str, bytes]] = []
    for k, v in _map(buf, wits):
        key = _uint(buf, k)
        if key == 4:  # TxDats (Alonzo TxWits.hs: plutus_data)
            found += [("datum", _slice(buf, p)) for p in _array(buf, v)]
        elif key == 5:  # Redeemers: Alonzo list [tag, ix, data, exunits] or Conway map
            if buf[v] >> 5 == 4:
                found += [("redeemer", _slice(buf, _array(buf, r)[2])) for r in _array(buf, v)]
            else:
                found += [("redeemer", _slice(buf, _array(buf, rv)[0])) for _, rv in _map(buf, v)]
    for k, v in _map(buf, body):
        key = _uint(buf, k)
        outs = _array(buf, v) if key == 1 else [v] if key == 16 else []
        for o in outs:
            d = _inline_datum(buf, o)
            if d is not None:
                found.append(("inline", d))
    return found


# --- cardano-ledger golden/tx.cbor --------------------------------------------------


def _examples_hs(era: str) -> Path:
    name = era.capitalize()
    return LEDGER / f"eras/{era}/impl/testlib/Test/Cardano/Ledger/{name}/Examples.hs"


@needs_ledger
@pytest.mark.parametrize("era", ERAS)
def test_ledger_golden_tx_data(era):
    """Each ``Data`` in ``golden/tx.cbor`` decodes to its Haskell value and re-encodes to its bytes.

    The values are ``exampleDatum`` and the ``where``-bound ``redeemerData`` of
    the era's ``Examples.hs`` (Alonzo Examples.hs:206-250; Babbage/Conway
    reuse ``exampleDatum`` for inline datums).
    """
    buf = (LEDGER / f"eras/{era}/impl/golden/tx.cbor").read_bytes()
    alonzo_examples = _examples_hs("alonzo")
    datum = haskell_data_binding(alonzo_examples, "exampleDatum")
    redeemer_src = _examples_hs("conway") if era == "conway" else alonzo_examples
    redeemer = haskell_data_binding(redeemer_src, "redeemerData")
    expected = {"datum": datum, "inline": datum, "redeemer": redeemer}

    found = _tx_data(buf, 0)
    kinds = {k for k, _ in found}
    assert {"datum", "redeemer"} <= kinds
    if era != "alonzo":
        assert "inline" in kinds
    for kind, raw in found:
        assert data_eq(decode_data(raw), expected[kind]), (era, kind)
        assert encode_data(expected[kind]) == raw, (era, kind)


@needs_ledger
@pytest.mark.parametrize("era", ERAS)
def test_ledger_translations_data(era):
    """Every ``Data`` in ``golden/translations.cbor`` (txs and UTxOs) decodes and re-encodes exactly.

    ``TranslationInstance`` = ``[protVer, language, utxo, tx, purpose, result]``
    (Alonzo Translation/TranslationInstance.hs:219-226). The txs and UTxOs are
    Haskell ``Arbitrary`` values whose ``Data`` bytes ``encodeData`` produced.
    """
    buf = (LEDGER / f"eras/{era}/impl/golden/translations.cbor").read_bytes()
    count = 0
    for inst in _array(buf, 0):
        fields = _array(buf, inst)
        utxo, tx = fields[2], fields[3]
        items = _tx_data(buf, tx)
        for _, out in _map(buf, utxo):
            d = _inline_datum(buf, out)
            if d is not None:
                items.append(("inline", d))
        for kind, raw in items:
            assert encode_data(decode_data(raw)) == raw, (era, kind, raw.hex()[:120])
            count += 1
    assert count >= 100


# --- the recorded plutus 1.71 oracle -----------------------------------------------


@pytest.fixture(scope="module")
def oracle_golden() -> dict:
    return json.loads(ORACLE_GOLDEN.read_text())


@pytest.mark.parametrize("case", DECODE_CASES, ids=lambda c: c.name)
def test_decode_boundaries_match_recorded_oracle(case, oracle_golden):
    """Accept/reject and the decoded value agree with ``uplc`` 1.71 on each boundary case."""
    assert vibe_decode_answer(case) == oracle_golden["decode"][case.name]


@pytest.mark.parametrize("case", ENCODE_CASES, ids=lambda c: c.name)
def test_encode_boundaries_match_recorded_oracle(case, oracle_golden):
    """``encode_data`` equals the ``serialiseData`` builtin of ``uplc`` 1.71 byte for byte."""
    assert vibe_encode_answer(case) == oracle_golden["encode"][case.name]


@pytest.mark.parametrize("case", ENCODE_CASES, ids=lambda c: c.name)
def test_memory_usage_matches_recorded_oracle(case, oracle_golden):
    """``memory_usage`` equals Haskell's ``memoryUsage``, read off ``equalsData`` CPU budgets.

    ``equalsData`` costs ``intercept + slope * min(size a, size b)``; with the
    same value on both sides, the CPU difference to ``I 0`` (size 5) divided
    by the slope is the size difference.
    """
    mem = oracle_golden["memory"]
    delta = mem["cpu"][case.name] - mem["baseline_cpu"]
    slope = mem["equalsData_cpu_slope"]
    assert delta % slope == 0
    assert memory_usage(case.build()) == MEMORY_BASELINE_USAGE + delta // slope


def test_trailing_bytes_rejected_by_full_decode():
    """``decodeFull'`` (``makeBinaryData``) rejects leftover bytes; the prefix decode stops before them.

    cardano-ledger-core Plutus/Data.hs:225-239; the oracle's ``trailing_byte``
    answer covers the prefix half.
    """
    with pytest.raises(DataDecodeError):
        decode_data(b"\x00\x00")
    value, end = decode_data_at(b"\x00\x00")
    assert data_eq(value, decode_data(b"\x00")) and end == 1
    assert decode_data_at(b"\xff\x82\x00\x01\xff", 1)[1] == 4
