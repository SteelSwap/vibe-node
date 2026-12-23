"""Coders: ``Cardano.Ledger.Binary.Coders``, typed encoders and their dual decoders.

A record or sum type is described once as a chain of coders, and the list
length (or map size) is counted from the chain, so the field count on the wire
cannot drift from the fields written. ``Encode``/``Decode`` are the two halves;
each Haskell constructor is one class here, and Haskell's application
operators are Python operators:

=====================  ==========================  ========================
Haskell                Python                      meaning
=====================  ==========================  ========================
``Rec C !> To a``      ``Rec(C) >> To(a)``         ``[a, ...]``
``Sum C 2 !> To a``    ``Sum(C, 2) >> To(a)``      ``[2, a, ...]``
``Keyed C !> Key 0 x`` ``Keyed(C) >> Key(0, x)``   ``{0: x, ...}``
``RecD C <! From``     ``RecD(C) << From(dec)``    decode ``[a, ...]``
``SumD C <! From``     ``SumD(C) << From(dec)``    one ``Summands`` case
``f <? x``             ``ApplyErr(f, x)``          ``f`` may return ``Left``
=====================  ==========================  ========================

Haskell constructors are curried; Python ones are not. A chain ``Rec(C) >> a >>
b`` calls ``C(a, b)`` once all fields are in (``run_e`` / ``decode``); a bare
``Rec(x)`` / ``RecD(x)`` with no fields is the value ``x`` itself, as in Haskell.

Behaviour that is easy to get wrong and is checked against the oracle
(``tests/binary/coders_corpus.py``):

* ``RecD`` reads its list header and checks the field count *before* the
  fields (``decodeCount (RecD cn) n = decodeRecordNamed "RecD" (const n) (pure
  (n, cn))``, Coders.hs:452), so an indefinite-length record fails with
  "Excess terms in array" unless it has no fields; ``Summands`` decodes the
  fields inside ``decodeRecordSum``, so a sum may be indefinite;
* a ``RecD`` (or ``Rec``) nested as a field adds no header: its fields are
  inlined into the enclosing record (``decodeClosed (RecD cn) = pure cn``,
  ``encodeClosed (Rec _) = mempty``);
* ``Summands`` and ``SparseKeyed`` count as one field, ``FromGroup``/``ToGroup``
  as the group's ``list_len``, ``TagD``/``Tag`` as one, ``Emit``/``OmitC`` as none,
  ``Omit p x`` as none when ``p`` holds;
* ``decode_sparse`` reads keys with ``decodeWord``, fails on a repeated key with
  ``duplicateKey`` before looking the key up, and checks the required keys
  after the map.

Annotator coders (``Ann``, ``ApplyAnn``, ``fieldA``, ``fieldAA``...) are not
ported: vibe decodes with the whole input in hand and takes original bytes
with ``Decoder.with_slice`` (rework plan §2.2), so a plain coder does their job.

Haskell: vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs,
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Coders.hs.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, NoReturn

from vibe.cardano.binary.decoder import assert_tag, decode_record_named, decode_record_sum
from vibe.cardano.binary.decoding import Decoder, DecoderErrorCustom, Version
from vibe.cardano.binary.encoder import Encoder, enc_cbor

__all__ = [
    "D",
    "E",
    "ApplyD",
    "ApplyE",
    "ApplyErr",
    "Decode",
    "Emit",
    "Encode",
    "Field",
    "From",
    "FromGroup",
    "Invalid",
    "Key",
    "Keyed",
    "KeyedD",
    "Left",
    "MapD",
    "MapE",
    "Omit",
    "OmitC",
    "Rec",
    "RecD",
    "SparseKeyed",
    "Sum",
    "SumD",
    "Summands",
    "Tag",
    "TagD",
    "To",
    "ToGroup",
    "decode",
    "decode_sparse",
    "duplicate_key",
    "encode",
    "encode_keyed_strict_maybe",
    "encode_keyed_strict_maybe_with",
    "field",
    "field_guarded",
    "guard_until_at_least",
    "invalid_field",
    "invalid_key",
    "ofield",
    "run_e",
    "unused_required_keys",
]


# ===========================================================================
# Encode (Encoding/Coders.hs)
# ===========================================================================


class Encode:
    """Base of the ``Encode`` constructors. ``a >> b`` is Haskell's ``a !> b``."""

    __slots__ = ()

    def __rshift__(self, other: Encode) -> ApplyE:
        return ApplyE(self, other)


@dataclass(frozen=True, slots=True)
class Rec(Encode):
    """A record's constructor: ``[fields...]``. Haskell: ``Rec``."""

    cn: Any


@dataclass(frozen=True, slots=True)
class Sum(Encode):
    """One constructor of a sum: ``[tag, fields...]``. Haskell: ``Sum``."""

    cn: Any
    tag: int


@dataclass(frozen=True, slots=True)
class Keyed(Encode):
    """A record written sparsely, as a map of ``Key`` fields. Haskell: ``Keyed``."""

    cn: Any


@dataclass(frozen=True, slots=True)
class To(Encode):
    """A field written with its own ``EncCBOR`` (``enc_cbor``). Haskell: ``To``."""

    x: Any


@dataclass(frozen=True, slots=True)
class ToGroup(Encode):
    """A field group written inline (``enc_cbor_group``, ``list_len`` fields). Haskell: ``ToGroup``."""

    x: Any


@dataclass(frozen=True, slots=True)
class E(Encode):
    """A field written with the given encoder. Haskell: ``E``."""

    enc: Callable[[Encoder, Any], None]
    x: Any


@dataclass(frozen=True, slots=True)
class MapE(Encode):
    """``f`` applied to the value of ``inner`` (the bytes are ``inner``'s). Haskell: ``MapE``."""

    f: Callable[[Any], Any]
    inner: Encode


@dataclass(frozen=True, slots=True)
class OmitC(Encode):
    """A field that is not written at all. Haskell: ``OmitC``."""

    x: Any


@dataclass(frozen=True, slots=True)
class Tag(Encode):
    """A CBOR tag before ``inner``. Haskell: ``Tag``."""

    tag: int
    inner: Encode


@dataclass(frozen=True, slots=True)
class Omit(Encode):
    """``inner`` (a ``Key`` field), left out when ``p(value)`` holds. Haskell: ``Omit``."""

    p: Callable[[Any], bool]
    inner: Encode


@dataclass(frozen=True, slots=True)
class Key(Encode):
    """A sparse field: the key word, then ``inner``. Haskell: ``Key``."""

    key: int
    inner: Encode


@dataclass(frozen=True, slots=True)
class ApplyE(Encode):
    """``fn`` applied to one more field ``arg``. Haskell: ``ApplyE`` / ``!>``."""

    fn: Encode
    arg: Encode


def _spine(c: Encode) -> tuple[Encode, list[Encode]]:
    args: list[Encode] = []
    while isinstance(c, ApplyE):
        args.append(c.arg)
        c = c.fn
    args.reverse()
    return c, args


def run_e(c: Encode) -> Any:
    """The value an ``Encode`` describes. Haskell: ``runE`` (Encoding/Coders.hs:198-210)."""
    if isinstance(c, ApplyE):
        head, args = _spine(c)
        values = [run_e(a) for a in args]
        if isinstance(head, Rec | Sum | Keyed):
            return head.cn(*values)
        return run_e(head)(*values)
    if isinstance(c, Rec | Sum | Keyed):
        return c.cn
    if isinstance(c, To | ToGroup | E | OmitC):
        return c.x
    if isinstance(c, MapE):
        return c.f(run_e(c.inner))
    if isinstance(c, Omit | Tag | Key):
        return run_e(c.inner)
    raise TypeError(f"not an Encode: {c!r}")


def _gsize(c: Encode) -> int:
    """The number of fields ``c`` writes. Haskell: ``gsize`` (Encoding/Coders.hs:212-224)."""
    if isinstance(c, To | E | Tag):
        return 1
    if isinstance(c, ApplyE):
        return _gsize(c.fn) + _gsize(c.arg)
    if isinstance(c, Key | MapE):
        return _gsize(c.inner)
    if isinstance(c, Omit):
        return 0 if c.p(run_e(c.inner)) else _gsize(c.inner)
    if isinstance(c, ToGroup):
        return type(c.x).list_len()
    if isinstance(c, Rec | Sum | Keyed | OmitC):
        return 0
    raise TypeError(f"not an Encode: {c!r}")


def _encode_prefix(e: Encoder, n: int, c: Encode) -> None:
    """Haskell: ``encodeCountPrefix`` (Encoding/Coders.hs:226-246)."""
    if isinstance(c, ApplyE):
        head, args = _spine(c)
        _encode_prefix(e, n + sum(_gsize(a) for a in args), head)
        for a in args:
            _encode_closed(e, a)
    elif isinstance(c, Sum):
        e.encode_list_len(n + 1)
        e.encode_word(c.tag)
    elif isinstance(c, Keyed):
        e.encode_map_len(n)
    elif isinstance(c, Rec):
        e.encode_list_len(n)
    elif isinstance(c, MapE):
        _encode_prefix(e, n, c.inner)
    elif isinstance(c, Tag):
        e.encode_tag(c.tag)
        _encode_prefix(e, n, c.inner)
    elif isinstance(c, Key):
        e.encode_word(c.key)
        _encode_prefix(e, n, c.inner)
    elif isinstance(c, Omit):
        if not c.p(run_e(c.inner)):
            _encode_prefix(e, n, c.inner)
    else:
        _encode_leaf(e, c)


def _encode_closed(e: Encoder, c: Encode) -> None:
    """A field: nested ``Rec``/``Keyed`` add no header. Haskell: ``encodeClosed``."""
    if isinstance(c, ApplyE):
        head, args = _spine(c)
        _encode_closed(e, head)
        for a in args:
            _encode_closed(e, a)
    elif isinstance(c, Rec | Keyed):
        return
    elif isinstance(c, MapE):
        _encode_closed(e, c.inner)
    elif isinstance(c, Tag):
        e.encode_tag(c.tag)
        _encode_closed(e, c.inner)
    elif isinstance(c, Key):
        e.encode_word(c.key)
        _encode_closed(e, c.inner)
    elif isinstance(c, Omit):
        if not c.p(run_e(c.inner)):
            _encode_closed(e, c.inner)
    elif isinstance(c, Sum):
        raise TypeError("Sum is an open coder: it cannot be a field")
    else:
        _encode_leaf(e, c)


def _encode_leaf(e: Encoder, c: Encode) -> None:
    if isinstance(c, To):
        enc_cbor(e, c.x)
    elif isinstance(c, E):
        c.enc(e, c.x)
    elif isinstance(c, ToGroup):
        c.x.enc_cbor_group(e)
    elif isinstance(c, OmitC):
        return
    else:
        raise TypeError(f"not an Encode: {c!r}")


def encode(e: Encoder, c: Encode) -> None:
    """Write ``c``. Haskell: ``encode`` (Encoding/Coders.hs:226-227)."""
    _encode_prefix(e, 0, c)


def encode_keyed_strict_maybe_with(
    key: int, enc: Callable[[Encoder, Any], None], x: Any | None
) -> Encode:
    """``Key key (E enc x)``, or nothing for ``None``.

    Haskell: ``encodeKeyedStrictMaybeWith`` (Encoding/Coders.hs:248-255).
    """
    if x is None:
        return OmitC(None)
    return Key(key, E(enc, x))


def encode_keyed_strict_maybe(key: int, x: Any | None) -> Encode:
    """Haskell: ``encodeKeyedStrictMaybe`` (Encoding/Coders.hs:257-262)."""
    return encode_keyed_strict_maybe_with(key, enc_cbor, x)


# ===========================================================================
# Decode (Decoding/Coders.hs)
# ===========================================================================


class Decode:
    """Base of the ``Decode`` constructors. ``a << b`` is Haskell's ``a <! b``."""

    __slots__ = ()

    def __lshift__(self, other: Decode) -> ApplyD:
        return ApplyD(self, other)


@dataclass(frozen=True, slots=True)
class RecD(Decode):
    """A record's constructor: a definite list of exactly its fields. Haskell: ``RecD``."""

    cn: Any


@dataclass(frozen=True, slots=True)
class SumD(Decode):
    """One constructor of a sum (a ``Summands`` case). Haskell: ``SumD``."""

    cn: Any


@dataclass(frozen=True, slots=True)
class Summands(Decode):
    """A sum: ``[tag, fields...]``, the case chosen by ``pick(tag)``. Haskell: ``Summands``."""

    name: str
    pick: Callable[[int], Decode]


@dataclass(frozen=True, slots=True)
class SparseKeyed(Decode):
    """A record stored as a map from small keys to fields. Haskell: ``SparseKeyed``.

    ``pick(key)`` returns the key's ``Field`` (``invalid_field(key)`` for an
    unknown key); ``required`` lists the ``(key, name)`` pairs that must occur.
    """

    name: str
    initial: Any
    pick: Callable[[int], Field]
    required: Sequence[tuple[int, str]]


@dataclass(frozen=True, slots=True)
class KeyedD(Decode):
    """Haskell: ``KeyedD``."""

    cn: Any


@dataclass(frozen=True, slots=True)
class From(Decode):
    """A field decoded by ``dec`` (the field type's ``DecCBOR``). Haskell: ``From``."""

    dec: Callable[[Decoder], Any]


@dataclass(frozen=True, slots=True)
class D(Decode):
    """A field decoded by ``dec``. Haskell: ``D``."""

    dec: Callable[[Decoder], Any]


@dataclass(frozen=True, slots=True)
class FromGroup(Decode):
    """A group of ``cls.list_len()`` inline fields (``cls.dec_cbor_group``). Haskell: ``FromGroup``."""

    cls: Any


@dataclass(frozen=True, slots=True)
class ApplyD(Decode):
    """``fn`` applied to one more field. Haskell: ``ApplyD`` / ``<!``."""

    fn: Decode
    arg: Decode


@dataclass(frozen=True, slots=True)
class ApplyErr(Decode):
    """Like ``ApplyD``, but the constructor may return ``Left(message)``. Haskell: ``ApplyErr`` / ``<?``."""

    fn: Decode
    arg: Decode


@dataclass(frozen=True, slots=True)
class Invalid(Decode):
    """An out-of-range tag or key: fails with ``invalidKey``. Haskell: ``Invalid``.

    ``type_name`` is the Haskell ``typeRep`` the error message names.
    """

    key: int
    type_name: str = ""


@dataclass(frozen=True, slots=True)
class MapD(Decode):
    """``f`` applied to what ``inner`` decodes. Haskell: ``Map`` (``mapCoder``)."""

    f: Callable[[Any], Any]
    inner: Decode


@dataclass(frozen=True, slots=True)
class TagD(Decode):
    """Require CBOR tag ``tag``, then decode ``inner``. Haskell: ``TagD``."""

    tag: int
    inner: Decode


@dataclass(frozen=True, slots=True)
class Emit(Decode):
    """A field not on the wire: ``x`` is returned as it is. Haskell: ``Emit``."""

    x: Any


@dataclass(frozen=True, slots=True)
class Left:
    """``Left message``: what an ``ApplyErr`` constructor returns to refuse its fields."""

    message: str


@dataclass(frozen=True, slots=True)
class Field:
    """One sparse field: its decoder and how it updates the record. Haskell: ``Field``."""

    update: Callable[[Any, Any], Any]
    dec: Callable[[Decoder], Any]


def _hsize(c: Decode) -> int:
    """Fields ``c`` reads. Haskell: ``hsize`` (Decoding/Coders.hs:416-434)."""
    if isinstance(c, Summands | SparseKeyed | From | D | TagD):
        return 1
    if isinstance(c, ApplyD | ApplyErr):
        return _hsize(c.fn) + _hsize(c.arg)
    if isinstance(c, MapD):
        return _hsize(c.inner)
    if isinstance(c, FromGroup):
        return c.cls.list_len()
    if isinstance(c, SumD | RecD | KeyedD | Invalid | Emit):
        return 0
    raise TypeError(f"not a Decode: {c!r}")


def _dspine(c: Decode) -> tuple[Decode, list[Decode], bool]:
    """Head, fields and whether the outermost application is ``ApplyErr``."""
    err = isinstance(c, ApplyErr)
    args: list[Decode] = []
    while isinstance(c, ApplyD | ApplyErr):
        if isinstance(c, ApplyErr) and args:
            raise TypeError("ApplyErr is supported only as the last application")
        args.append(c.arg)
        c = c.fn
    args.reverse()
    return c, args, err


def _apply(fn: Any, values: list[Any], err: bool) -> Any:
    result = fn(*values)
    if err:
        if isinstance(result, Left):
            raise DecoderErrorCustom("decoding error:", result.message)
        return result
    return result


def _decode_count(d: Decoder, c: Decode, n: int) -> tuple[int, Any]:
    """Haskell: ``decodeCount`` (Decoding/Coders.hs:444-484)."""
    if isinstance(c, ApplyD | ApplyErr):
        head, args, err = _dspine(c)
        i, fn = _decode_count(d, head, n + sum(_hsize(a) for a in args))
        values = [_decode_closed(d, a) for a in args]
        return i, _apply(fn, values, err)
    if isinstance(c, Summands):
        return n + 1, _decode_summands(d, c)
    if isinstance(c, SumD | KeyedD):
        return n + 1, c.cn
    if isinstance(c, RecD):
        decode_record_named(d, "RecD", lambda _: n, lambda _d: None)
        return n, c.cn
    if isinstance(c, From | D):
        return n, c.dec(d)
    if isinstance(c, FromGroup):
        return n, c.cls.dec_cbor_group(d)
    if isinstance(c, Invalid):
        invalid_key(c.key, f"(Int,{c.type_name})")
    if isinstance(c, MapD):
        m, y = _decode_count(d, c.inner, n)
        return m, c.f(y)
    if isinstance(c, Emit):
        return n, c.x
    if isinstance(c, TagD):
        assert_tag(d, c.tag)
        return _decode_count(d, c.inner, n)
    if isinstance(c, SparseKeyed):
        return n + 1, decode_sparse(d, c.name, c.initial, c.pick, c.required)
    raise TypeError(f"not a Decode: {c!r}")


def _decode_closed(d: Decoder, c: Decode) -> Any:
    """A field: a nested ``RecD`` reads no header. Haskell: ``decodeClosed`` (:488-517)."""
    if isinstance(c, From | D):
        return c.dec(d)
    if isinstance(c, ApplyD | ApplyErr):
        head, args, err = _dspine(c)
        fn = _decode_closed(d, head)
        values = [_decode_closed(d, a) for a in args]
        return _apply(fn, values, err)
    if isinstance(c, Summands):
        return _decode_summands(d, c)
    if isinstance(c, KeyedD | RecD):
        return c.cn
    if isinstance(c, FromGroup):
        return c.cls.dec_cbor_group(d)
    if isinstance(c, Invalid):
        invalid_key(c.key, c.type_name)
    if isinstance(c, MapD):
        return c.f(_decode_closed(d, c.inner))
    if isinstance(c, Emit):
        return c.x
    if isinstance(c, TagD):
        assert_tag(d, c.tag)
        return _decode_closed(d, c.inner)
    if isinstance(c, SparseKeyed):
        return decode_sparse(d, c.name, c.initial, c.pick, c.required)
    if isinstance(c, SumD):
        raise TypeError("SumD is an open coder: use it inside Summands")
    raise TypeError(f"not a Decode: {c!r}")


def _decode_summands(d: Decoder, c: Summands) -> Any:
    return decode_record_sum(d, c.name, lambda d, tag: _decode_count(d, c.pick(tag), 0))


def decode(d: Decoder, c: Decode) -> Any:
    """Decode with ``c``. Haskell: ``decode`` (Decoding/Coders.hs:436-438)."""
    return _decode_count(d, c, 0)[1]


# ---------------------------------------------------------------------------
# Sparse fields (Decoding/Coders.hs:101-175, 519-571)
# ---------------------------------------------------------------------------


def field(update: Callable[[Any, Any], Any], dec: Decode) -> Field:
    """``update(value, record)`` with the value ``dec`` decodes. Haskell: ``field``."""
    return Field(update, lambda d: decode(d, dec))


def field_guarded(
    fail_msg: str, check: Callable[[Any], bool], update: Callable[[Any, Any], Any], dec: Decode
) -> Field:
    """Like ``field``, but ``fail_msg`` when ``check(value)`` holds. Haskell: ``fieldGuarded``.

    The failure is at the offset after the value (``x <$ when (check x) (fail
    failMsg)``).
    """

    def guarded(d: Decoder) -> Any:
        x = decode(d, dec)
        if check(x):
            d.fail(fail_msg)
        return x

    return Field(update, guarded)


def ofield(update: Callable[[Any, Any], Any], dec: Decode) -> Field:
    """Like ``field``; the value is ``SJust``-wrapped in Haskell, plain here. Haskell: ``ofield``."""
    return field(update, dec)


def invalid_field(n: int) -> Field:
    """A key that must not occur: fails with ``invalidKey n``. Haskell: ``invalidField``.

    ``invalidField n = field (flip (const @t @Void)) (Invalid n)`` (Decoding/Coders.hs:159-160):
    the ``Invalid`` is decoded at type ``Void``, so the error names ``(Int,Void)``.
    """
    return field(lambda _x, t: t, Invalid(n, "Void"))


def _apply_field(
    d: Decoder, pick: Callable[[int], Field], seen: set[int], name: str
) -> Callable[[Any], Any]:
    """Haskell: ``applyField`` (Decoding/Coders.hs:547-555)."""
    tag = d.decode_word()
    if tag in seen:
        duplicate_key(name, tag)
    f = pick(tag)
    v = f.dec(d)
    seen.add(tag)
    return lambda t: f.update(v, t)


def decode_sparse(
    d: Decoder,
    name: str,
    initial: Any,
    pick: Callable[[int], Field],
    required: Sequence[tuple[int, str]],
) -> Any:
    """A sparse record: a definite or indefinite map of keyed fields.

    Haskell: ``decodeSparse`` (Decoding/Coders.hs:524-541) with ``applyField``,
    ``getSparseBlock`` and ``getSparseBlockIndef`` (:547-581).
    """
    seen: set[int] = set()
    v = initial
    n = d.decode_map_len_or_indef()
    if n is not None:
        for _ in range(n):
            v = _apply_field(d, pick, seen, name)(v)
    else:
        while not d.decode_break_or():
            v = _apply_field(d, pick, seen, name)(v)
    if all(k in seen for k, _ in required):
        return v
    unused_required_keys(seen, required, type(initial).__name__)


def duplicate_key(name: str, k: int) -> NoReturn:
    """Haskell: ``duplicateKey`` (Decoding/Coders.hs:634-640)."""
    raise DecoderErrorCustom("Duplicate key:", f"{k} while decoding type {name}")


def unused_required_keys(
    used: set[int], required: Sequence[tuple[int, str]], name: str
) -> NoReturn:
    """Haskell: ``unusedRequiredKeys`` (Decoding/Coders.hs:642-654)."""
    missing = [(k, f) for k, f in required if k not in used]
    message = ", and ".join(f"field {f} with key {k}" for k, f in missing) + ", not decoded."
    raise DecoderErrorCustom(f"value of type {name}", message)


def invalid_key(k: int, type_name: str = "") -> NoReturn:
    """Haskell: ``invalidKey`` (Plain.hs:95-98)."""
    raise DecoderErrorCustom(f"{type_name} not a valid key:", str(k))


def guard_until_at_least(err_message: str, v: Version, dec: Callable[[Decoder], Any]) -> D:
    """Fail with ``err_message`` below version ``v``, else decode. Haskell: ``guardUntilAtLeast``."""

    def guarded(d: Decoder) -> Any:
        if d.version < v:
            d.fail(err_message)
        return dec(d)

    return D(guarded)
