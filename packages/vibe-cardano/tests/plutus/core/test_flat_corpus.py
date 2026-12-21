"""The flat codec reproduces the plutus-conformance 1.71 corpus and the Haskell tag tables (m7.5.1).

Every ``<case>.flat`` in ``vendor/plutus/plutus-conformance`` was produced by
the Haskell ``uplc`` from ``<case>.uplc``; every ``<case>.flat.expected`` is
the Haskell result of evaluating it, or a failure marker. The conformance
runner decodes them with ``unflat`` of ``UnrestrictedProgram`` followed by
``unDeBruijnProgram`` (``decodeFlatProg``, plutus-conformance
``src/PlutusConformance/Common.hs``), so a free variable is a decode error
there too. For each case:

* the ``.flat`` input decodes iff Haskell's ``.flat.expected`` is not
  ``parse/decode error``;
* the decoded program is alpha-equivalent to the ``.uplc`` text and
  re-encodes to the identical bytes;
* a program in ``.flat.expected`` decodes, is alpha-equivalent to
  ``.uplc.expected``, and re-encodes to the identical bytes.

The builtin and universe tag tables are read out of the vendored Haskell
sources and compared with ours.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from vibe.cardano.plutus.core.default_fun import DefaultFun, builtin_by_name
from vibe.cardano.plutus.core.flat import FlatDecodeError, decode_program, encode_program
from vibe.cardano.plutus.core.term import FreeVariableError, Program, check_closed
from vibe.cardano.plutus.core.text import parse_program
from vibe.cardano.plutus.core.universe import DefaultUni, encode_uni, uni_list, uni_pair

ROOT = Path(__file__).resolve().parents[5]
PLUTUS = ROOT / "vendor/plutus/plutus-core"
CORPUS = ROOT / "vendor/plutus/plutus-conformance/test-cases/uplc/evaluation"
PARSE_ERROR = b"parse/decode error"
EVALUATION_FAILURE = b"evaluation failure"

_FLAT_CASES = sorted(p.parent for p in CORPUS.rglob("*.flat") if p.stem == p.parent.name)


def _id(case: Path) -> str:
    return case.relative_to(CORPUS).as_posix()


def _conformance_decode(raw: bytes) -> Program:
    """``decodeFlatProg``: unrestricted flat decode, then the free-variable check."""
    program = decode_program(raw)
    check_closed(program.term)
    return program


_DATA_STUB = "m7.5.2-plutus-data implements"


def _data_pending(exc: NotImplementedError) -> None:
    """Mark the test xfail only on the ``decode_data``/``encode_data`` contract stub (module 5.2); re-raise anything else."""
    if not str(exc).startswith(_DATA_STUB):
        raise exc
    pytest.xfail(f"Data CBOR codec not implemented yet (module 5.2): {exc}")


@pytest.mark.golden
def test_corpus_is_present() -> None:
    """The vendored corpus is checked out (CI checks submodules out recursively)."""
    assert len(_FLAT_CASES) >= 900


@pytest.mark.golden
@pytest.mark.parametrize("case", _FLAT_CASES, ids=_id)
def test_corpus_flat_input(case: Path) -> None:
    """The ``.flat`` input is accepted or rejected as Haskell did, and round-trips byte-for-byte."""
    raw = (case / f"{case.name}.flat").read_bytes()
    expected = (case / f"{case.name}.flat.expected").read_bytes()
    try:
        if expected == PARSE_ERROR:
            with pytest.raises((FlatDecodeError, FreeVariableError)):
                _conformance_decode(raw)
            return
        program = _conformance_decode(raw)
        assert encode_program(program) == raw
        assert program == parse_program((case / f"{case.name}.uplc").read_text())
    except NotImplementedError as exc:  # pragma: no cover - until module 5.2 lands
        _data_pending(exc)


_OUTPUT_CASES = [
    c
    for c in _FLAT_CASES
    if (c / f"{c.name}.flat.expected").read_bytes() not in (PARSE_ERROR, EVALUATION_FAILURE)
]


@pytest.mark.golden
@pytest.mark.parametrize("case", _OUTPUT_CASES, ids=_id)
def test_corpus_flat_expected_output(case: Path) -> None:
    """The Haskell-encoded result program decodes, matches ``.uplc.expected`` and re-encodes identically."""
    raw = (case / f"{case.name}.flat.expected").read_bytes()
    try:
        program = _conformance_decode(raw)
        assert encode_program(program) == raw
        assert program == parse_program((case / f"{case.name}.uplc.expected").read_text())
    except NotImplementedError as exc:  # pragma: no cover - until module 5.2 lands
        _data_pending(exc)


# --- tag tables read from the Haskell sources ---------------------------------------------


@pytest.mark.golden
def test_builtin_tags_match_flat_instance() -> None:
    """``instance Flat DefaultFun`` (Builtins.hs): the encode table, the decode table and ours agree."""
    src = (PLUTUS / "plutus-core/src/PlutusCore/Default/Builtins.hs").read_text()
    body = src[src.index("instance Flat DefaultFun where") :]
    body = body[: body.index("\n\n  size")] if "\n\n  size" in body else body[:20000]
    enc_part, dec_part = body.split("decode = go", 1)
    encode = {name: int(tag) for name, tag in re.findall(r"^\s+(\w+) -> (\d+)$", enc_part, re.M)}
    decode = {name: int(tag) for tag, name in re.findall(r"go (\d+) = pure (\w+)", dec_part)}
    ours = {f.name: int(f) for f in DefaultFun}
    assert encode == decode == ours
    assert len(ours) == 106


@pytest.mark.golden
def test_builtin_pretty_names_round_trip() -> None:
    """Builtins are written in text with a lower-case first letter (Builtins.hs:239-240)."""
    for f in DefaultFun:
        assert builtin_by_name(f.pretty_name) is f
    assert DefaultFun.Bls12_381_G1_add.pretty_name == "bls12_381_G1_add"
    assert builtin_by_name("AddInteger") is None


@pytest.mark.golden
def test_universe_tags_match_encode_uni() -> None:
    """``encodeUni`` (Universe.hs:1084-1097) lists one tag per atom, ``7`` for application."""
    src = (PLUTUS / "plutus-core/src/PlutusCore/Default/Universe.hs").read_text()
    table = dict(re.findall(r"encodeUni DefaultUni(\w+) = \[(\d+)\]", src))
    assert {name: int(t) for name, t in table.items()} == {u.name: int(u) for u in DefaultUni}
    assert "encodeUni (DefaultUniApply uniF uniA) = 7 : encodeUni uniF ++ encodeUni uniA" in src
    assert encode_uni(uni_list(uni_pair(DefaultUni.Integer, DefaultUni.Data))) == [
        7,
        5,
        7,
        7,
        6,
        0,
        8,
    ]
