"""The ledger-binary Coders test types, written with vibe's Coders.

A line-for-line port of the oracle's ``LedgerOracle.Coders`` (itself the
ledger-binary test suite's
vendor/cardano-ledger/libs/cardano-ledger-binary/test/Test/Cardano/Ledger/Binary/Vintage/Coders.hs
plus four small types), so ``test_encoder_oracle.py`` and
``test_coders_oracle.py`` can compare vibe's bytes and verdicts with
Haskell's. Each Haskell type is a NamedTuple; ``*_json`` gives the oracle's
JSON form of a value and ``*_from_json`` reads it back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from vibe.cardano.binary.coders import (
    ApplyErr,
    D,
    Decode,
    E,
    Emit,
    Encode,
    From,
    FromGroup,
    Invalid,
    Key,
    Keyed,
    Left,
    MapD,
    Omit,
    OmitC,
    Rec,
    RecD,
    SparseKeyed,
    Sum,
    SumD,
    Summands,
    Tag,
    TagD,
    To,
    ToGroup,
    decode,
    encode,
    encode_keyed_strict_maybe,
    field,
    field_guarded,
    invalid_field,
    ofield,
)
from vibe.cardano.binary.decoder import decode_list
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.binary.encoder import Encoder, enc_cbor, encode_list

# Field decoders: the ``DecCBOR`` instance of each Haskell field type.
INT = From(lambda d: d.decode_int())
BOOL = From(lambda d: d.decode_bool())
INTEGER = From(lambda d: d.decode_integer())
TEXT = From(lambda d: d.decode_string())
BOOLS = From(lambda d: decode_list(d, lambda d: d.decode_bool()))
INTS = From(lambda d: decode_list(d, lambda d: d.decode_int()))


def _enc_list(e: Encoder, xs: list[Any]) -> None:
    """``EncCBOR [a]`` = ``encodeList encCBOR`` (EncCBOR.hs)."""
    encode_list(e, enc_cbor, xs)


class Two(NamedTuple):
    a: int
    b: bool


class Test(NamedTuple):
    a: int
    two: Two
    c: int


class Three(NamedTuple):
    con: str  # "In" | "N" | "F"
    args: tuple[Any, ...]


class Big(NamedTuple):
    a: int
    b: bool
    c: int


class Bigger(NamedTuple):
    test: Test
    two: Two
    big: Big


class M(NamedTuple):
    n: int
    bs: list[bool]
    t: str


class G(NamedTuple):
    a: int
    b: list[int] | None
    c: int | None


class Wrap(NamedTuple):
    three: Three
    i: int


class P3(NamedTuple):
    pair: Pair
    c: int


class Pair(NamedTuple):
    """The ``(Int, Int)`` ``EncCBORGroup``/``DecCBORGroup`` instance (Group.hs:56-65)."""

    x: int
    y: int

    @classmethod
    def list_len(cls) -> int:
        return 2

    def enc_cbor_group(self, e: Encoder) -> None:
        e.encode_int(self.x)
        e.encode_int(self.y)

    @classmethod
    def dec_cbor_group(cls, d: Decoder) -> Pair:
        return cls(d.decode_int(), d.decode_int())


def _in(x: int) -> Three:
    return Three("In", (x,))


def _n(b: bool, i: int) -> Three:
    return Three("N", (b, i))


def _f(t: Two) -> Three:
    return Three("F", (t,))


# --- Two / Test / Three / Bigger -------------------------------------------

DEC_TWO: Decode = RecD(Two) << INT << BOOL


def enc_two(t: Two) -> Encode:
    return Rec(Two) >> To(t.a) >> To(t.b)


DEC_TEST: Decode = RecD(Test) << INT << DEC_TWO << INTEGER


def enc_test(t: Test) -> Encode:
    return Rec(Test) >> To(t.a) >> enc_two(t.two) >> To(t.c)


def dec_three(k: int) -> Decode:
    if k == 0:
        return SumD(_in) << INT
    if k == 1:
        return SumD(_n) << BOOL << INTEGER
    if k == 2:
        return SumD(_f) << DEC_TWO
    return Invalid(k, "Three")


def enc_three(t: Three) -> Encode:
    if t.con == "In":
        return Sum(_in, 0) >> To(t.args[0])
    if t.con == "N":
        return Sum(_n, 1) >> To(t.args[0]) >> To(t.args[1])
    return Sum(_f, 2) >> enc_two(t.args[0])


DEC_BIGGER: Decode = (
    RecD(Bigger)
    << (RecD(Test) << INT << (RecD(Two) << INT << BOOL) << INTEGER)
    << (RecD(Two) << INT << BOOL)
    << (RecD(Big) << INT << BOOL << INTEGER)
)


def enc_bigger(b: Bigger) -> Encode:
    t, w, g = b
    return (
        Rec(Bigger)
        >> (Rec(Test) >> To(t.a) >> (Rec(Two) >> To(t.two.a) >> To(t.two.b)) >> To(t.c))
        >> (Rec(Two) >> To(w.a) >> To(w.b))
        >> (Rec(Big) >> To(g.a) >> To(g.b) >> To(g.c))
    )


# --- M: virtual constructors and sparse -------------------------------------


def enc_m_virtual(m: M) -> Encode:
    n, bs, t = m
    if n == 0 and not bs:
        return Sum(M, 0) >> OmitC(0) >> OmitC([]) >> To(t)
    if n == 0:
        return Sum(M, 1) >> OmitC(0) >> E(_enc_list, bs) >> To(t)
    if not bs:
        return Sum(M, 2) >> To(n) >> OmitC([]) >> To(t)
    return Sum(M, 3) >> To(n) >> E(_enc_list, bs) >> To(t)


def dec_m_virtual(k: int) -> Decode:
    if k == 0:
        return SumD(M) << Emit(0) << Emit([]) << TEXT
    if k == 1:
        return SumD(M) << Emit(0) << BOOLS << TEXT
    if k == 2:
        return SumD(M) << INT << Emit([]) << TEXT
    if k == 3:
        return SumD(M) << INT << BOOLS << TEXT
    return Invalid(k, "M")


def enc_m_sparse(m: M) -> Encode:
    return (
        Keyed(M)
        >> Omit(lambda n: n == 0, Key(0, To(m.n)))
        >> Omit(lambda xs: not xs, Key(1, E(_enc_list, m.bs)))
        >> Key(2, To(m.t))
    )


def _box_m(k: int):
    if k == 0:
        return field(lambda n, m: m._replace(n=n), INT)
    if k == 1:
        return field(lambda bs, m: m._replace(bs=bs), BOOLS)
    if k == 2:
        return field(lambda t, m: m._replace(t=t), TEXT)
    return invalid_field(k)


DEC_M_SPARSE: Decode = SparseKeyed("M", M(0, [], "a"), _box_m, [(2, "Stringpart")])

# --- G: guarded and optional sparse fields ---------------------------------


def enc_g(g: G) -> Encode:
    return (
        Keyed(G)
        >> Key(0, To(g.a))
        >> encode_keyed_strict_maybe_list(1, g.b)
        >> encode_keyed_strict_maybe(2, g.c)
    )


def encode_keyed_strict_maybe_list(k: int, xs: list[int] | None) -> Encode:
    return OmitC(None) if xs is None else Key(k, E(_enc_list, xs))


def _box_g(k: int):
    if k == 0:
        return field(lambda a, g: g._replace(a=a), INT)
    if k == 1:
        return field_guarded("empty list", lambda xs: not xs, lambda b, g: g._replace(b=b), INTS)
    if k == 2:
        return ofield(lambda c, g: g._replace(c=c), INTEGER)
    return invalid_field(k)


DEC_G: Decode = SparseKeyed("G", G(0, None, None), _box_g, [(0, "first")])

# --- Wrap / P3 / tagged / ApplyErr / Map ------------------------------------

DEC_WRAP: Decode = RecD(Wrap) << Summands("Three", dec_three) << D(lambda d: d.decode_int())


def enc_wrap(w: Wrap) -> Encode:
    return Rec(Wrap) >> E(lambda e, t: encode(e, enc_three(t)), w.three) >> To(w.i)


DEC_P3: Decode = RecD(P3) << FromGroup(Pair) << INT


def enc_p3(p: P3) -> Encode:
    return Rec(P3) >> ToGroup(p.pair) >> To(p.c)


DEC_TAGGED: Decode = TagD(30, RecD(Two) << INT << BOOL)


def enc_tagged(t: Two) -> Encode:
    return Tag(30, Rec(Two) >> To(t.a) >> To(t.b))


def _non_negative(i: int) -> int | Left:
    return Left("negative") if i < 0 else i


DEC_NON_NEGATIVE: Decode = ApplyErr(RecD(_non_negative), INT)
DEC_SUCC: Decode = MapD(lambda i: i + 1, RecD(lambda i: i) << INT)


def _dec_group(d: Decoder) -> Pair:
    from vibe.cardano.binary.group import CBORGroup

    return CBORGroup.decode(d, Pair).value


def _enc_group(e: Encoder, p: Pair) -> None:
    from vibe.cardano.binary.group import CBORGroup

    CBORGroup(p).enc_cbor(e)


# --- JSON forms (the oracle's) ---------------------------------------------


def three_json(t: Three) -> object:
    if t.con == "In":
        return {"In": t.args[0]}
    if t.con == "N":
        return {"N": list(t.args)}
    return {"F": list(t.args[0])}


def three_from_json(v: dict) -> Three:
    ((con, x),) = v.items()
    if con == "In":
        return _in(x)
    if con == "N":
        return _n(*x)
    return _f(Two(*x))


def _test_from(v: list) -> Test:
    return Test(v[0], Two(*v[1]), v[2])


DECODERS: dict[str, tuple[Callable[[Decoder], Any], Callable[[Any], object]]] = {
    "coders_two": (lambda d: decode(d, DEC_TWO), list),
    "coders_test": (lambda d: decode(d, DEC_TEST), lambda t: [t.a, list(t.two), t.c]),
    "coders_three": (lambda d: decode(d, Summands("Three", dec_three)), three_json),
    "coders_bigger": (
        lambda d: decode(d, DEC_BIGGER),
        lambda b: [[b.test.a, list(b.test.two), b.test.c], list(b.two), list(b.big)],
    ),
    "coders_m_virtual": (lambda d: decode(d, Summands("M", dec_m_virtual)), list),
    "coders_m_sparse": (lambda d: decode(d, DEC_M_SPARSE), list),
    "coders_g": (lambda d: decode(d, DEC_G), list),
    "coders_wrap": (lambda d: decode(d, DEC_WRAP), lambda w: [three_json(w.three), w.i]),
    "coders_p3": (lambda d: decode(d, DEC_P3), lambda p: [list(p.pair), p.c]),
    "coders_group": (_dec_group, list),
    "coders_tagged": (lambda d: decode(d, DEC_TAGGED), list),
    "coders_non_negative": (lambda d: decode(d, DEC_NON_NEGATIVE), lambda i: i),
    "coders_succ": (lambda d: decode(d, DEC_SUCC), lambda i: i),
}
"""Oracle decoder name -> (vibe decoder, JSON form of its value)."""


ENCODERS: dict[str, Callable[[Encoder, Any], None]] = {
    "coders_two": lambda e, v: encode(e, enc_two(Two(*v))),
    "coders_test": lambda e, v: encode(e, enc_test(_test_from(v))),
    "coders_three": lambda e, v: encode(e, enc_three(three_from_json(v))),
    "coders_bigger": lambda e, v: encode(
        e, enc_bigger(Bigger(_test_from(v[0]), Two(*v[1]), Big(*v[2])))
    ),
    "coders_m_virtual": lambda e, v: encode(e, enc_m_virtual(M(*v))),
    "coders_m_sparse": lambda e, v: encode(e, enc_m_sparse(M(*v))),
    "coders_g": lambda e, v: encode(e, enc_g(G(*v))),
    "coders_wrap": lambda e, v: encode(e, enc_wrap(Wrap(three_from_json(v[0]), v[1]))),
    "coders_p3": lambda e, v: encode(e, enc_p3(P3(Pair(*v[0]), v[1]))),
    "coders_group": lambda e, v: _enc_group(e, Pair(*v)),
    "coders_tagged": lambda e, v: encode(e, enc_tagged(Two(*v))),
}
"""Oracle encoder name -> vibe encoder of the JSON value (the Coders ones)."""
