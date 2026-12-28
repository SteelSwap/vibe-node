"""The versioned encoder: ``Cardano.Ledger.Binary.Encoding`` and its ``Encoder``.

Haskell's ``Encoding`` is ``newtype Encoding = Encoding (Version -> C.Encoding)``
(Encoder.hs:132-133): a cborg token stream that sees the protocol version it is
written at, turned into bytes by cborg's ``Codec.CBOR.Write.toBuilder``. Here an
*encoding* is a writer, ``Callable[[Encoder], None]``, and ``Encoder`` is the
token sink: it carries the version (``ifEncodingVersionAtLeast`` reads it) and
writes every token through the cbor2 6.x fork's ``CBOREncoder`` (tech decision
B2: cbor2 writes the bytes, vibe keeps only the ledger-binary layer).

What cborg writes, and so what ``Encoder`` writes (cborg 0.2.10.0
``Codec.CBOR.Write``, ``buildStep`` and the ``*MP`` primitives; cborg is not
vendored, so its ``Codec/CBOR/*.hs`` lines here are from the cborg-0.2.10.0
release on Hackage):

* every head (ints, lengths, tags) in its shortest form;
* an ``Integer`` in the 64-bit range as a plain int, outside it as a tag 2/3
  bignum with the minimal big-endian magnitude (``integerMP``);
* ``encodeFloat16``/``encodeFloat``/``encodeDouble`` always at their own width
  (``0xf9``/``0xfa``/``0xfb``), never shortened, and every NaN as the canonical
  ``0xf9 0x7e00`` (``canonicalNaN``);
* ``encodeSimple w`` as ``0xe0 + w`` below 24 and ``0xf8 w`` otherwise;
* definite strings, arrays and maps unless an ``*Indef`` token is used.

The ledger's version-gated container encoders (Encoder.hs:397-518;
``encodeRatio`` at 301-306):

========================  ======================  ==========================
encoder                   ``< 2``                 ``>= 2``
========================  ======================  ==========================
``encode_map``            definite                definite up to 23 entries,
                                                  else indefinite
``encode_set``            tag 258, definite       as ``encode_map``'s rule; tag
                                                  258 only from version 9
``encode_list``           indefinite              as ``encode_map``'s rule
``encode_seq``            definite up to 23, else indefinite (every version)
``encode_ratio``          ``[n, d]``              tag 30 from version 9
========================  ======================  ==========================

A Haskell ``Map``/``Set`` iterates in ascending ``Ord``. Python collections do
not, so ``encode_map``/``encode_set`` sort, by the natural Python order or by
``key`` (pass the Haskell ``Ord`` as a sort key when they differ). Python's
``bytes`` order is the lexicographic order of Haskell's ``ByteString`` and
``ShortByteString`` (hashes, key hashes).

Haskell: vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding.hs,
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs.
"""

from __future__ import annotations

import io
import ipaddress
import math
import struct
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from fractions import Fraction
from typing import Any, Protocol, TypeVar, runtime_checkable

import cbor2

from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.term import Term, TermKind

__all__ = [
    "LENGTH_THRESHOLD",
    "SET_TAG",
    "OrderedMap",
    "OrderedSet",
    "EncCBOR",
    "Encoder",
    "Encoding",
    "enc_cbor",
    "encode_foldable_as_def_len_list",
    "encode_foldable_as_indef_len_list",
    "encode_foldable_encoder",
    "encode_foldable_map_encoder",
    "encode_ipv4",
    "encode_ipv6",
    "encode_list",
    "encode_map",
    "encode_map_ascending",
    "encode_maybe",
    "encode_nested_cbor",
    "encode_nested_cbor_bytes",
    "encode_null_maybe",
    "encode_null_strict_maybe",
    "encode_ratio",
    "encode_ratio_no_tag",
    "encode_ratio_with_tag",
    "encode_rational",
    "encode_seq",
    "encode_set",
    "encode_strict_maybe",
    "encode_strict_seq",
    "encode_term",
    "encode_tuple",
    "encode_vector",
    "encode_version",
    "encode_vmap",
    "encode_with_origin",
    "if_encoding_version_at_least",
    "ipv4_to_bytes",
    "ipv6_to_bytes",
    "serialize",
    "serialize_encoding",
    "variable_list_len_encoding",
    "variable_map_len_encoding",
]

A = TypeVar("A")
K = TypeVar("K")
V = TypeVar("V")

LENGTH_THRESHOLD = 23
"""Haskell: ``lengthThreshold = 23`` (Encoder.hs:442-443)."""

SET_TAG = 258
"""Haskell: ``setTag = 258`` (Decoder.hs:893-894)."""

_V2 = Version(2)
_V9 = Version(9)
_U64 = 1 << 64
_I64 = 1 << 63
_CANONICAL_NAN = b"\xf9\x7e\x00"


def _double2float(f: float) -> float:
    """GHC's ``double2Float`` (``GHC.Float``): round-to-nearest-even to float32.

    A double beyond Float's range becomes ±Infinity.
    """
    try:
        return struct.unpack(">f", struct.pack(">f", f))[0]
    except OverflowError:
        return math.copysign(math.inf, f)


class Encoder:
    """A token sink at a fixed protocol version: one ``serialize'`` in progress.

    Each ``encode_*`` method is the ledger-binary token of the same name
    (Encoder.hs:181-275, each a ``fromPlainEncoding`` of the cborg token),
    written straight away through cbor2's ``CBOREncoder``.
    """

    __slots__ = ("_enc", "_fp", "_version")

    def __init__(self, version: Version) -> None:
        self._version = version
        self._fp = io.BytesIO()
        self._enc = cbor2.CBOREncoder(self._fp)

    @property
    def version(self) -> Version:
        """The version this encoding is written at (``withCurrentEncodingVersion``)."""
        return self._version

    def result(self) -> bytes:
        """The bytes written so far (``toBuilder`` then ``toStrict``)."""
        return self._fp.getvalue()

    def enforce_encoding_version(self, version: Version, encoding: Encoding) -> None:
        """Write ``encoding`` at ``version`` whatever this encoder's version.

        Haskell: ``enforceEncodingVersion`` (Encoder.hs:153-154).
        """
        saved = self._version
        self._version = version
        try:
            encoding(self)
        finally:
            self._version = saved

    # -- unsigned and signed words (Encoder.hs:181-209) ----------------------

    def _uint(self, n: int, bound: int, name: str) -> None:
        if not 0 <= n < bound:
            raise ValueError(f"{name}: {n} out of range")
        self._enc.encode_int(n)

    def encode_word(self, n: int) -> None:
        """Haskell: ``encodeWord`` (a 64-bit ``Word``)."""
        self._uint(n, _U64, "encodeWord")

    def encode_word8(self, n: int) -> None:
        """Haskell: ``encodeWord8``."""
        self._uint(n, 1 << 8, "encodeWord8")

    def encode_word16(self, n: int) -> None:
        """Haskell: ``encodeWord16``."""
        self._uint(n, 1 << 16, "encodeWord16")

    def encode_word32(self, n: int) -> None:
        """Haskell: ``encodeWord32``."""
        self._uint(n, 1 << 32, "encodeWord32")

    def encode_word64(self, n: int) -> None:
        """Haskell: ``encodeWord64``."""
        self._uint(n, _U64, "encodeWord64")

    def _sint(self, n: int, bits: int, name: str) -> None:
        half = 1 << (bits - 1)
        if not -half <= n < half:
            raise ValueError(f"{name}: {n} out of range")
        self._enc.encode_int(n)

    def encode_int(self, n: int) -> None:
        """Haskell: ``encodeInt`` (a 64-bit ``Int``)."""
        self._sint(n, 64, "encodeInt")

    def encode_int8(self, n: int) -> None:
        """Haskell: ``encodeInt8``."""
        self._sint(n, 8, "encodeInt8")

    def encode_int16(self, n: int) -> None:
        """Haskell: ``encodeInt16``."""
        self._sint(n, 16, "encodeInt16")

    def encode_int32(self, n: int) -> None:
        """Haskell: ``encodeInt32``."""
        self._sint(n, 32, "encodeInt32")

    def encode_int64(self, n: int) -> None:
        """Haskell: ``encodeInt64``."""
        self._sint(n, 64, "encodeInt64")

    def encode_integer(self, n: int) -> None:
        """Any ``Integer``: a plain int in ``[-2^64, 2^64)``, else a tag 2/3 bignum.

        Haskell: ``encodeInteger`` (Encoder.hs:211-212); cborg ``TkInteger`` in
        ``buildStep`` and ``integerMP`` (Codec/CBOR/Write.hs:150-178, 703-706).
        """
        self._enc.encode_int(n)

    def encode_natural(self, n: int) -> None:
        """Haskell: ``EncCBOR Natural`` = ``encodeInteger . toInteger``."""
        if n < 0:
            raise ValueError(f"Natural: {n} is negative")
        self._enc.encode_int(n)

    # -- strings (Encoder.hs:214-230) -----------------------------------------

    def encode_bytes(self, b: bytes) -> None:
        """A definite byte string. Haskell: ``encodeBytes``."""
        self._enc.encode_bytes(bytes(b))

    def encode_bytes_indef(self) -> None:
        """``0x5f``. Haskell: ``encodeBytesIndef``."""
        self._enc.encode_length(2, None)

    def encode_string(self, s: str) -> None:
        """A definite UTF-8 text string. Haskell: ``encodeString``."""
        self._enc.encode_string(s)

    def encode_string_indef(self) -> None:
        """``0x7f``. Haskell: ``encodeStringIndef``."""
        self._enc.encode_length(3, None)

    # -- arrays, maps, tags (Encoder.hs:232-251) ------------------------------

    def encode_list_len(self, n: int) -> None:
        """Haskell: ``encodeListLen``."""
        if not 0 <= n < _U64:
            raise ValueError(f"encodeListLen: {n} out of range")
        self._enc.encode_length(4, n)

    def encode_list_len_indef(self) -> None:
        """``0x9f``. Haskell: ``encodeListLenIndef``."""
        self._enc.encode_length(4, None)

    def encode_map_len(self, n: int) -> None:
        """Haskell: ``encodeMapLen``."""
        if not 0 <= n < _U64:
            raise ValueError(f"encodeMapLen: {n} out of range")
        self._enc.encode_length(5, n)

    def encode_map_len_indef(self) -> None:
        """``0xbf``. Haskell: ``encodeMapLenIndef``."""
        self._enc.encode_length(5, None)

    def encode_break(self) -> None:
        """``0xff``. Haskell: ``encodeBreak``."""
        self._enc.encode_break()

    def encode_tag(self, t: int) -> None:
        """Haskell: ``encodeTag`` (a ``Word`` tag)."""
        if not 0 <= t < _U64:
            raise ValueError(f"encodeTag: {t} out of range")
        self._enc.encode_length(6, t)

    encode_tag64 = encode_tag
    """Haskell: ``encodeTag64``."""

    # -- simple values and floats (Encoder.hs:253-272) ------------------------

    def encode_bool(self, b: bool) -> None:
        """Haskell: ``encodeBool``."""
        self._enc.write(b"\xf5" if b else b"\xf4")

    def encode_undef(self) -> None:
        """``0xf7``. Haskell: ``encodeUndef``."""
        self._enc.write(b"\xf7")

    def encode_null(self) -> None:
        """``0xf6``. Haskell: ``encodeNull``."""
        self._enc.write(b"\xf6")

    def encode_simple(self, w: int) -> None:
        """``0xe0 + w`` below 24, else ``0xf8 w``. cborg ``simpleMP`` (Codec/CBOR/Write.hs:563-566)."""
        if not 0 <= w < 256:
            raise ValueError(f"encodeSimple: {w} out of range")
        self._enc.write(bytes((0xE0 + w,)) if w <= 0x17 else bytes((0xF8, w)))

    def encode_float16(self, f: float) -> None:
        """A half float, or canonical NaN. cborg ``halfMP`` (Codec/CBOR/Write.hs:585-587).

        ``encodeFloat16`` takes a Haskell ``Float``, so a Python float (a
        double) is first rounded to float32, as GHC's ``double2Float`` does,
        and only then to half (cborg ``floatToWord16`` = ``Half.toHalf``).
        Rounding double -> half directly differs by one half ulp for a double
        just off a half-way point (``half-dr-*`` in the Coders corpus).
        """
        if math.isnan(f):
            self._enc.write(_CANONICAL_NAN)
            return
        f32 = _double2float(f)
        try:
            packed = struct.pack(">e", f32)
        except OverflowError:
            packed = struct.pack(">e", math.copysign(math.inf, f32))
        self._enc.write(b"\xf9" + packed)

    def encode_float(self, f: float) -> None:
        """A single float, or canonical NaN. cborg ``floatMP`` (Codec/CBOR/Write.hs:589-591)."""
        if math.isnan(f):
            self._enc.write(_CANONICAL_NAN)
            return
        self._enc.write(b"\xfa" + struct.pack(">f", _double2float(f)))

    def encode_double(self, f: float) -> None:
        """A double float, or canonical NaN. cborg ``doubleMP`` (Codec/CBOR/Write.hs:593-595)."""
        if math.isnan(f):
            self._enc.write(_CANONICAL_NAN)
        else:
            self._enc.write(b"\xfb" + struct.pack(">d", f))

    # -- pre-encoded bytes ----------------------------------------------------

    def encode_pre_encoded(self, b: bytes) -> None:
        """Splice ``b`` verbatim (it must be valid CBOR). Haskell: ``encodePreEncoded``.

        cborg ``TkEncoded`` writes the bytes as they are (Codec/CBOR/Write.hs:191-193).
        """
        self._enc.write(bytes(b))


Encoding = Callable[[Encoder], None]
"""A Haskell ``Encoding``: something that writes tokens to an ``Encoder``."""


@runtime_checkable
class EncCBOR(Protocol):
    """A value with its own ledger encoder. Haskell: ``class EncCBOR a`` (EncCBOR.hs:113-116)."""

    def enc_cbor(self, e: Encoder) -> None:
        """Write this value. Haskell: ``encCBOR``."""
        ...


def enc_cbor(e: Encoder, value: object) -> None:
    """``encCBOR`` for an ``EncCBOR`` value or a primitive.

    Primitives use the Haskell instance of the matching type: ``bool`` →
    ``encodeBool``; ``int`` → ``encodeInteger`` (every Haskell integral type
    writes the same shortest head for the same value); ``bytes`` →
    ``encodeBytes``; ``str`` → ``encodeString``; ``Fraction`` → ``Rational``'s
    ``encodeRatio encodeInteger``. Anything else must implement ``enc_cbor``.
    """
    if isinstance(value, bool):
        e.encode_bool(value)
    elif isinstance(value, int):
        e.encode_integer(value)
    elif isinstance(value, bytes | bytearray | memoryview):
        e.encode_bytes(bytes(value))
    elif isinstance(value, str):
        e.encode_string(value)
    elif isinstance(value, Fraction):
        encode_rational(e, value)
    elif isinstance(value, EncCBOR):
        value.enc_cbor(e)
    else:
        raise TypeError(f"no EncCBOR instance for {type(value).__name__}")


# ---------------------------------------------------------------------------
# Running an encoding (Cardano.Ledger.Binary.Encoding)
# ---------------------------------------------------------------------------


def serialize_encoding(version: Version, encoding: Encoding) -> bytes:
    """Write ``encoding`` at ``version`` and return the bytes.

    Haskell: ``toBuilder version`` (Encoder.hs:144-145) then ``toLazyByteString``
    (``serialize``, Encoding.hs:44-51).
    """
    e = Encoder(version)
    encoding(e)
    return e.result()


def serialize(version: Version, value: object) -> bytes:
    """``serialize' version value``: the value's ``EncCBOR`` bytes at ``version``.

    Haskell: ``serialize'`` (Encoding.hs:56-57).
    """
    e = Encoder(version)
    enc_cbor(e, value)
    return e.result()


def if_encoding_version_at_least(
    e: Encoder, at_least: Version, newer: Encoding, older: Encoding
) -> None:
    """Haskell: ``ifEncodingVersionAtLeast`` (Encoder.hs:163-175)."""
    (newer if e.version >= at_least else older)(e)


def encode_nested_cbor_bytes(e: Encoder, b: bytes) -> None:
    """Tag 24 around ``b``. Haskell: ``encodeNestedCborBytes`` (Encoding.hs:91-92)."""
    e.encode_tag(24)
    e.encode_bytes(b)


def encode_nested_cbor(e: Encoder, value: object) -> None:
    """Tag 24 around ``serialize' v value`` at the current version.

    Haskell: ``encodeNestedCbor`` (Encoding.hs:82-85).
    """
    encode_nested_cbor_bytes(e, serialize(e.version, value))


# ---------------------------------------------------------------------------
# Small combinators (Encoder.hs:284-349)
# ---------------------------------------------------------------------------


def encode_version(e: Encoder, v: Version) -> None:
    """Haskell: ``encodeVersion = encodeWord32 . getVersion32`` (Encoder.hs:284-285)."""
    e.encode_word32(v)


def encode_ratio_no_tag(e: Encoder, enc: Callable[[Encoder, int], None], r: Fraction) -> None:
    """``[numerator, denominator]``. Haskell: ``encodeRatioNoTag`` (Encoder.hs:287-291)."""
    e.encode_list_len(2)
    enc(e, r.numerator)
    enc(e, r.denominator)


def encode_ratio_with_tag(e: Encoder, enc: Callable[[Encoder, int], None], r: Fraction) -> None:
    """Tag 30 then ``[n, d]``. Haskell: ``encodeRatioWithTag`` (Encoder.hs:297-299)."""
    e.encode_tag(30)
    encode_ratio_no_tag(e, enc, r)


def encode_ratio(e: Encoder, enc: Callable[[Encoder, int], None], r: Fraction) -> None:
    """Tag 30 from version 9, bare ``[n, d]`` below. Haskell: ``encodeRatio`` (Encoder.hs:301-306)."""
    if e.version >= _V9:
        encode_ratio_with_tag(e, enc, r)
    else:
        encode_ratio_no_tag(e, enc, r)


def encode_rational(e: Encoder, r: Fraction) -> None:
    """Haskell: ``EncCBOR Rational`` = ``encodeRatio encodeInteger`` (EncCBOR.hs:184-185)."""
    encode_ratio(e, Encoder.encode_integer, r)


def encode_maybe(e: Encoder, enc: Callable[[Encoder, A], None], x: A | None) -> None:
    """``[]`` or ``[x]``. Haskell: ``encodeMaybe`` (Encoder.hs:318-321)."""
    if x is None:
        e.encode_list_len(0)
    else:
        e.encode_list_len(1)
        enc(e, x)


encode_strict_maybe = encode_maybe
"""Haskell: ``encodeStrictMaybe`` (Encoder.hs:331-334), the same bytes as ``encodeMaybe``."""

encode_with_origin = encode_maybe
"""Haskell: ``encodeWithOrigin f = encodeMaybe f . withOriginToMaybe`` (Encoder.hs:311-312);
``None`` is ``Origin``."""


def encode_null_maybe(e: Encoder, enc: Callable[[Encoder, A], None], x: A | None) -> None:
    """``null`` or ``x``. Haskell: ``encodeNullMaybe`` (Encoder.hs:326-329)."""
    if x is None:
        e.encode_null()
    else:
        enc(e, x)


encode_null_strict_maybe = encode_null_maybe
"""Haskell: ``encodeNullStrictMaybe`` (Encoder.hs:340-343)."""


def encode_tuple(
    e: Encoder,
    enc_a: Callable[[Encoder, A], None],
    enc_b: Callable[[Encoder, V], None],
    pair: tuple[A, V],
) -> None:
    """Haskell: ``encodeTuple`` (Encoder.hs:345-349)."""
    e.encode_list_len(2)
    enc_a(e, pair[0])
    enc_b(e, pair[1])


# ---------------------------------------------------------------------------
# Length rules (Encoder.hs:352-385, 427-468)
# ---------------------------------------------------------------------------


def variable_list_len_encoding(e: Encoder, n: int, contents: Encoding) -> None:
    """Definite up to 23 items, else indefinite. Haskell: ``variableListLenEncoding`` (:458-468)."""
    if n <= LENGTH_THRESHOLD:
        e.encode_list_len(n)
        contents(e)
    else:
        e.encode_list_len_indef()
        contents(e)
        e.encode_break()


def variable_map_len_encoding(e: Encoder, n: int, contents: Encoding) -> None:
    """Definite up to 23 entries, else indefinite. Haskell: ``variableMapLenEncoding`` (:433-438)."""
    if n <= LENGTH_THRESHOLD:
        e.encode_map_len(n)
        contents(e)
    else:
        e.encode_map_len_indef()
        contents(e)
        e.encode_break()


def _each(enc: Callable[[Encoder, A], None], xs: Sequence[A]) -> Encoding:
    def contents(e: Encoder) -> None:
        for x in xs:
            enc(e, x)

    return contents


def encode_foldable_as_indef_len_list(
    e: Encoder, enc: Callable[[Encoder, A], None], xs: Iterable[A]
) -> None:
    """Haskell: ``encodeFoldableAsIndefLenList`` (Encoder.hs:352-354)."""
    e.encode_list_len_indef()
    for x in xs:
        enc(e, x)
    e.encode_break()


def encode_foldable_as_def_len_list(
    e: Encoder, enc: Callable[[Encoder, A], None], xs: Iterable[A]
) -> None:
    """Haskell: ``encodeFoldableAsDefLenList`` (Encoder.hs:356-359)."""
    items = list(xs)
    e.encode_list_len(len(items))
    for x in items:
        enc(e, x)


def encode_foldable_encoder(
    e: Encoder, enc: Callable[[Encoder, A], None], xs: Iterable[A]
) -> None:
    """Haskell: ``encodeFoldableEncoder`` (Encoder.hs:363-367): the variable length rule."""
    items = list(xs)
    variable_list_len_encoding(e, len(items), _each(enc, items))


def encode_foldable_map_encoder(
    e: Encoder, enc: Callable[[int, A], Encoding | None], xs: Iterable[A]
) -> None:
    """A map of the entries ``enc`` returns for each ``(index, item)``; ``None`` skips one.

    Haskell: ``encodeFoldableMapEncoder`` (Encoder.hs:372-385).
    """
    entries = [w for i, x in enumerate(xs) if (w := enc(i, x)) is not None]

    def contents(e: Encoder) -> None:
        for w in entries:
            w(e)

    variable_map_len_encoding(e, len(entries), contents)


# ---------------------------------------------------------------------------
# Containers (Encoder.hs:397-543)
# ---------------------------------------------------------------------------


class OrderedMap(Protocol[K, V]):
    """A map that scans its entries in the ascending order of its own ``key_order``.

    ``vibe.cardano.ledger.core.state.state_map.StateMap`` is one: a ledger map a
    disk store may hold. ``encode_map`` streams it when asked for that order.
    """

    @property
    def key_order(self) -> Callable[[K], Any]: ...

    def ordered_items(self) -> Iterator[tuple[K, V]]: ...

    def __len__(self) -> int: ...


class OrderedSet(Protocol[A]):
    """A set that scans its elements in the ascending order of its own ``key_order``.

    ``vibe.cardano.ledger.core.state.state_map.StateSet`` is one (a delegator set
    a store holds). ``encode_set`` streams it when asked for that order.
    """

    @property
    def key_order(self) -> Callable[[A], Any]: ...

    def ordered(self) -> Iterator[A]: ...

    def __len__(self) -> int: ...


def _sorted_items(m: Mapping[K, V] | Iterable[tuple[K, V]], key: Callable[[K], Any] | None):
    items = list(m.items()) if isinstance(m, Mapping) else list(m)
    if key is None:
        items.sort(key=lambda kv: kv[0])
    else:
        items.sort(key=lambda kv: key(kv[0]))
    return items


def encode_map(
    e: Encoder,
    enc_k: Callable[[Encoder, K], None],
    enc_v: Callable[[Encoder, V], None],
    m: Mapping[K, V] | Iterable[tuple[K, V]],
    key: Callable[[K], Any] | None = None,
) -> None:
    """A ``Map``: ascending keys; definite below version 2, the variable rule from 2.

    ``m`` is a mapping or ``(key, value)`` pairs with distinct keys; ``key`` is
    the Haskell ``Ord`` of the keys when Python's own order differs.

    Haskell: ``encodeMap`` (Encoder.hs:397-408).

    A map that already scans in ``key`` order (an ``OrderedMap`` whose
    ``key_order`` is ``key``, such as a ledger ``StateMap`` a store holds) is
    streamed with ``encode_map_ascending`` instead of being collected and
    sorted: ``Map.foldMapWithKey`` walks the map in ascending order without
    copying it.
    """
    if key is not None and getattr(m, "key_order", None) is key:
        om: OrderedMap[K, V] = m  # type: ignore[assignment]
        encode_map_ascending(e, enc_k, enc_v, len(om), om.ordered_items())
        return
    items = _sorted_items(m, key)

    def contents(e: Encoder) -> None:
        for k, v in items:
            enc_k(e, k)
            enc_v(e, v)

    if e.version >= _V2:
        variable_map_len_encoding(e, len(items), contents)
    else:
        e.encode_map_len(len(items))
        contents(e)


encode_vmap = encode_map
"""Haskell: ``encodeVMap`` (Encoder.hs:411-423), the same rule as ``encodeMap``."""


def encode_map_ascending(
    e: Encoder,
    enc_k: Callable[[Encoder, K], None],
    enc_v: Callable[[Encoder, V], None],
    n: int,
    items: Iterable[tuple[K, V]],
) -> None:
    """``encodeMap`` of ``n`` entries that ``items`` yields already in ascending ``Ord``.

    Streams ``items`` (a ledger table is never collected into a list) under the
    same length rule as ``encode_map``. Fails if ``items`` yields a different
    number of entries than ``n``, the size the header was written with.

    Haskell: ``encodeMap`` (Encoder.hs:397-408): ``Map.size`` heads the map and
    ``Map.foldMapWithKey`` writes the entries in ascending key order.
    """

    def contents(e: Encoder) -> None:
        count = 0
        for k, v in items:
            enc_k(e, k)
            enc_v(e, v)
            count += 1
        if count != n:
            raise ValueError(f"encode_map_ascending: header says {n} entries, got {count}")

    if e.version >= _V2:
        variable_map_len_encoding(e, n, contents)
    else:
        e.encode_map_len(n)
        contents(e)


def encode_set(
    e: Encoder,
    enc: Callable[[Encoder, A], None],
    xs: Iterable[A],
    key: Callable[[A], Any] | None = None,
) -> None:
    """A ``Set``: ascending elements.

    Below version 2: tag 258 and a definite array. Versions 2 to 8: the
    variable rule, no tag. From 9: tag 258 and the variable rule.

    Haskell: ``encodeSet`` (Encoder.hs:479-491).

    A set that already scans in ``key`` order (an ``OrderedSet`` whose
    ``key_order`` is ``key``, such as a ledger ``StateSet`` a store holds) is
    streamed instead of being sorted, as ``foldMap'`` walks a ``Set`` in
    ascending order; it fails if the scan yields a
    different number of elements than the set's size.
    """
    if key is not None and getattr(xs, "key_order", None) is key:
        os_: OrderedSet[A] = xs  # type: ignore[assignment]
        n = len(os_)
        scan = os_.ordered()

        def contents(e: Encoder) -> None:
            count = 0
            for x in scan:
                enc(e, x)
                count += 1
            if count != n:
                raise ValueError(f"encode_set: header says {n} elements, got {count}")

    else:
        items = sorted(xs, key=key)  # type: ignore[arg-type]
        n = len(items)
        contents = _each(enc, items)
    v = e.version
    if v >= _V9:
        e.encode_tag(SET_TAG)
        variable_list_len_encoding(e, n, contents)
    elif v >= _V2:
        variable_list_len_encoding(e, n, contents)
    else:
        e.encode_tag(SET_TAG)
        e.encode_list_len(n)
        contents(e)


def encode_list(e: Encoder, enc: Callable[[Encoder, A], None], xs: Iterable[A]) -> None:
    """A list: indefinite below version 2; the variable rule from 2.

    Haskell: ``encodeList`` (Encoder.hs:499-508).
    """
    items = list(xs)
    if e.version >= _V2 and len(items) <= LENGTH_THRESHOLD:
        encode_foldable_as_def_len_list(e, enc, items)
    else:
        encode_foldable_as_indef_len_list(e, enc, items)


def encode_seq(e: Encoder, enc: Callable[[Encoder, A], None], xs: Iterable[A]) -> None:
    """The variable rule at every version. Haskell: ``encodeSeq`` (Encoder.hs:512-514)."""
    items = list(xs)
    variable_list_len_encoding(e, len(items), _each(enc, items))


encode_strict_seq = encode_seq
"""Haskell: ``encodeStrictSeq`` (Encoder.hs:516-518)."""


def encode_vector(e: Encoder, enc: Callable[[Encoder, A], None], xs: Iterable[A]) -> None:
    """Always definite. Haskell: ``encodeVector`` (Encoder.hs:536-543)."""
    encode_foldable_as_def_len_list(e, enc, xs)


# ---------------------------------------------------------------------------
# IP addresses (Encoder.hs:563-578)
# ---------------------------------------------------------------------------


def ipv4_to_bytes(ip: ipaddress.IPv4Address) -> bytes:
    """``putWord32be . fromIPv4w``: network order. Haskell: ``ipv4ToBytes``."""
    return ip.packed


def ipv6_to_bytes(ip: ipaddress.IPv6Address) -> bytes:
    """Each 32-bit group of the address little-endian (``putWord32le``), as Haskell does.

    Haskell: ``ipv6ToBytes`` (Encoder.hs:569-575).
    """
    p = ip.packed
    return b"".join(p[i : i + 4][::-1] for i in range(0, 16, 4))


def encode_ipv4(e: Encoder, ip: ipaddress.IPv4Address) -> None:
    """Haskell: ``encodeIPv4 = encodeBytes . ipv4ToBytes``."""
    e.encode_bytes(ipv4_to_bytes(ip))


def encode_ipv6(e: Encoder, ip: ipaddress.IPv6Address) -> None:
    """Haskell: ``encodeIPv6 = encodeBytes . ipv6ToBytes``."""
    e.encode_bytes(ipv6_to_bytes(ip))


# ---------------------------------------------------------------------------
# Terms (cborg Codec.CBOR.Term.encodeTerm)
# ---------------------------------------------------------------------------


def encode_term(e: Encoder, term: Term) -> None:
    """Write a generic ``Term``, as cborg's ``encodeTerm`` does.

    Lists and maps keep their definite/indefinite form; ints get their shortest
    form; an indefinite string is written chunk by chunk, each a definite
    string (``LBS.toChunks``/``LT.toChunks``: the non-empty chunks ``decodeTerm``
    kept). Iterative, so nesting depth is unbounded.

    Haskell: ``encodeTerm`` (Encoder.hs:277-278), cborg-0.2.10.0
    Codec/CBOR/Term.hs:90-121.
    """
    stack: list[object] = [term]
    while stack:
        item = stack.pop()
        if item is _BREAK:
            e.encode_break()
            continue
        t: Term = item  # type: ignore[assignment]
        k = t.kind
        v = t.value
        if k is TermKind.INT or k is TermKind.INTEGER:
            e.encode_integer(v)  # type: ignore[arg-type]
        elif k is TermKind.BYTES:
            e.encode_bytes(v)  # type: ignore[arg-type]
        elif k is TermKind.STRING:
            e.encode_string(v)  # type: ignore[arg-type]
        elif k is TermKind.BYTES_I:
            e.encode_bytes_indef()
            for chunk in v:  # type: ignore[attr-defined]
                e.encode_bytes(chunk)
            e.encode_break()
        elif k is TermKind.STRING_I:
            e.encode_string_indef()
            for chunk in v:  # type: ignore[attr-defined]
                e.encode_string(chunk)
            e.encode_break()
        elif k is TermKind.LIST or k is TermKind.LIST_I:
            xs: tuple[Term, ...] = v  # type: ignore[assignment]
            if k is TermKind.LIST:
                e.encode_list_len(len(xs))
            else:
                e.encode_list_len_indef()
                stack.append(_BREAK)
            stack.extend(reversed(xs))
        elif k is TermKind.MAP or k is TermKind.MAP_I:
            kvs: tuple[tuple[Term, Term], ...] = v  # type: ignore[assignment]
            if k is TermKind.MAP:
                e.encode_map_len(len(kvs))
            else:
                e.encode_map_len_indef()
                stack.append(_BREAK)
            for key_term, val_term in reversed(kvs):
                stack.append(val_term)
                stack.append(key_term)
        elif k is TermKind.TAGGED:
            tag, inner = v  # type: ignore[misc]
            e.encode_tag(tag)
            stack.append(inner)
        elif k is TermKind.BOOL:
            e.encode_bool(v)  # type: ignore[arg-type]
        elif k is TermKind.NULL:
            e.encode_null()
        elif k is TermKind.SIMPLE:
            e.encode_simple(v)  # type: ignore[arg-type]
        elif k is TermKind.HALF:
            e.encode_float16(v)  # type: ignore[arg-type]
        elif k is TermKind.FLOAT:
            e.encode_float(v)  # type: ignore[arg-type]
        else:
            e.encode_double(v)  # type: ignore[arg-type]


_BREAK = object()
