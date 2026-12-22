"""The decoder's check hooks, depth safety and encode refusals (m7.5.1).

The hooks are ``decodeTerm``'s ``constantPred``/``builtinPred``/``constrPred``
(``UntypedPlutusCore.Core.Instance.Flat``, decodeTerm :132-186): module 5.7
passes the ledger's bounds through them. What matters here is *when* each one
runs and what it is given, which these tests pin against Haskell's code:

* ``constantPred`` sees the decoded constant type before its value is read;
* ``builtinPred`` sees the decoded builtin;
* ``constrPred`` sees the number of fields, after the fields are decoded.
"""

from __future__ import annotations

import pytest

from vibe.cardano.plutus.core.data import Data, I
from vibe.cardano.plutus.core.data import List as DList
from vibe.cardano.plutus.core.default_fun import DefaultFun
from vibe.cardano.plutus.core.flat import (
    FlatDecodeError,
    FlatEncodeError,
    decode_program,
    encode_program,
)
from vibe.cardano.plutus.core.term import (
    PLC_VERSION_110,
    Apply,
    Builtin,
    Constant,
    Constr,
    Delay,
    Error,
    LamAbs,
    Program,
    Var,
)
from vibe.cardano.plutus.core.text import parse_program, pretty_program
from vibe.cardano.plutus.core.universe import DefaultUni, uni_list

pytestmark = pytest.mark.unit


def _flat(text: str) -> bytes:
    return encode_program(parse_program(text))


def test_constant_hook_sees_type_and_can_reject() -> None:
    seen = []

    def hook(uni):
        seen.append(uni)
        return "too big" if uni == uni_list(DefaultUni.Integer) else None

    decode_program(_flat("(program 1.1.0 (con integer 1))"), check_constant=hook)
    assert seen == [DefaultUni.Integer]
    with pytest.raises(FlatDecodeError, match="too big"):
        decode_program(_flat("(program 1.1.0 (con (list integer) [1]))"), check_constant=hook)


def test_constant_hook_runs_before_the_value_is_read() -> None:
    """A rejected type stops decoding before its (here malformed) value."""
    raw = bytearray(_flat('(program 1.1.0 (con string "a"))'))
    raw[-3] = 0xFF  # make the UTF-8 payload invalid
    with pytest.raises(FlatDecodeError, match="invalid UTF-8"):
        decode_program(bytes(raw))
    with pytest.raises(FlatDecodeError, match="no strings"):
        decode_program(bytes(raw), check_constant=lambda u: "no strings")


def test_builtin_hook() -> None:
    raw = _flat("(program 1.1.0 (builtin addInteger))")
    assert decode_program(raw, check_builtin=lambda f: None).term == Builtin(DefaultFun.AddInteger)
    with pytest.raises(FlatDecodeError, match="not available"):
        decode_program(raw, check_builtin=lambda f: f"{f.name} not available")


def test_constr_hook_sees_field_count() -> None:
    seen: list[int] = []
    raw = _flat("(program 1.1.0 (constr 7 (constr 1) (error) (error)))")
    decode_program(raw, check_constr=lambda n: seen.append(n))
    assert seen == [0, 3]  # inner constr completes first
    with pytest.raises(FlatDecodeError, match="arity"):
        decode_program(raw, check_constr=lambda n: "arity" if n > 2 else None)


def test_free_variables_decode_without_the_closedness_check() -> None:
    """On chain ``deserialiseScript`` does not reject free variables; they fail at evaluation."""
    program = decode_program(_flat_var(0))
    assert program.term == Var(0)


def _flat_var(index: int) -> bytes:
    return encode_program(Program(PLC_VERSION_110, Var(index)))


def test_deep_terms_compare_hash_print_and_encode_without_recursion() -> None:
    term = Error()
    for _ in range(200_000):
        term = Delay(term)
    other = Error()
    for _ in range(200_000):
        other = Delay(other)
    assert term == other
    assert hash(term) == hash(other)
    assert repr(term) == "Delay(<Delay>)"
    raw = encode_program(Program(PLC_VERSION_110, term))
    assert decode_program(raw).term == term
    assert len(pretty_program(Program(PLC_VERSION_110, term))) > 200_000


def test_deep_constant_values() -> None:
    uni = DefaultUni.Integer
    value: object = 5
    for _ in range(3000):
        uni = uni_list(uni)
        value = (value,)
    c = Constant(uni, value)
    raw = encode_program(Program(PLC_VERSION_110, c))
    back = decode_program(raw).term
    assert back == c
    assert hash(back) == hash(c)


def test_deep_data_constant_decodes_without_recursion() -> None:
    """A ``Data`` constant decodes through module 5.2's iterative ``decode_data_at``.

    ``FlatViaSerialise`` runs ``deserialiseOrFail`` on the CBOR bytes, which
    has no depth limit; a ``RecursionError`` here would split vibe from Haskell.
    """
    d: Data = I(0)
    for _ in range(200_000):
        d = DList((d,))
    c = Constant(DefaultUni.Data, d)
    raw = encode_program(Program(PLC_VERSION_110, c))
    assert decode_program(raw).term == c


def test_equality_is_structural_on_de_bruijn_terms() -> None:
    a = parse_program("(program 1.1.0 (lam x (lam y [x y])))")
    b = parse_program("(program 1.1.0 (lam p (lam q [p q])))")
    c = parse_program("(program 1.1.0 (lam p (lam q [q p])))")
    assert a == b and hash(a) == hash(b)
    assert a != c
    assert a.term == LamAbs(LamAbs(Apply(Var(2), Var(1))))
    assert Constant(DefaultUni.Integer, 1) != Constant(DefaultUni.Bool, True)
    assert Constr(0, ()) != Constr(1, ())


def test_bls_constants_have_no_flat_encoding() -> None:
    """Haskell's ``encode`` raises for BLS12-381 elements (G1.hs:86-98 and friends)."""
    with pytest.raises(FlatEncodeError):
        encode_program(Program(PLC_VERSION_110, Constant(DefaultUni.BLS12_381_G1_Element, b"")))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (r'"\"\\\a\b\n\t\DEL"', '"\\\a\b\n\t\x7f'),
        (r'"\x41\o102\67\8712"', "ABC\u2208"),
        (r'"\SOH\SO\^A"', "\x01\x0e\x01"),
        (r'"\55296"', "\ufffd"),
    ],
)
def test_string_literal_escapes(text: str, expected: str) -> None:
    """``readLitChar`` escapes; lone surrogates become U+FFFD as ``Text.pack`` does."""
    program = parse_program(f"(program 1.1.0 (con string {text}))")
    assert program.term == Constant(DefaultUni.String, expected)
    assert parse_program(pretty_program(program)) == program


def test_text_comments_and_unique_suffixes() -> None:
    program = parse_program(
        "-- a comment\n(program 1.1.0 {- outer {- nested -} -} (lam x-1 (lam x-2 x-1)))"
    )
    assert program.term == LamAbs(LamAbs(Var(2)))
