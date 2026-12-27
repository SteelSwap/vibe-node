"""The versioned decoder and its combinators: ``Cardano.Ledger.Binary.Decoding.Decoder``.

``VersionedDecoder`` is the concrete implementation of the
``vibe.cardano.binary.decoding.Decoder`` Protocol: cborg's token reader
(``vibe.cardano.binary.reader``) plus the protocol version the bytes are read
at and the full input (for ``with_slice`` / ``get_original_bytes``). The
module-level functions are the ledger-binary combinators, each a line-by-line
port of its Haskell namesake, with the same version gates:

========================  =========  ===============  ==============================
combinator                ``< 2``    ``2 .. 8``       ``>= 9``
========================  =========  ===============  ==============================
``decode_set``            tag 258    no tag 258,      optional tag 258,
                          required,  dups collapse    dups fail
                          ascending  (last wins)
``decode_map``            definite,  dups collapse    dups fail
                          ascending  (last wins)
``decode_list``           indef only definite or indefinite
``decode_maybe``          exact len  definite or indefinite
``decode_rational``       ``[n,d]``  definite or      optional tag 30
                                     indefinite
========================  =========  ===============  ==============================

A decoded ``Map`` (``decode_map``, ``decode_map_by_key``, ``decode_vmap``)
iterates in ascending key order at every version, like Haskell's ``Map``,
whatever the wire order; where duplicates collapse, the last entry on the
wire wins (``Map.fromList`` / ``Set.fromList``, see ``_map_from_list``).

``decode_bytes`` and ``decode_string`` accept indefinite strings only from
version 12 (Decoder.hs:358-363, 1555-1560), so every Conway decode (version 9)
rejects them.

Failures inside a decoder are raised as ``DecoderError`` subclasses; the
top-level ``decode_full_decoder`` reports every one of them as
``DecoderErrorDeserialiseFailure`` (the inner error is the ``__cause__``),
because in Haskell ``cborError`` is ``fail . show`` and cborg turns every
``fail`` into a ``DeserialiseFailure`` (Decoding.hs:120-127).

Haskell: vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs.
"""

from __future__ import annotations

import mmap
from collections.abc import Callable, Iterator, Sequence
from fractions import Fraction
from typing import Any, TypeVar

from vibe.cardano.binary.decoding import (
    MAX_VERSION,
    MIN_VERSION,
    Decoder,
    DecoderError,
    DecoderErrorCanonicityViolation,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorLeftover,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
    TokenType,
    Version,
    fixed_size_failure,
)
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.binary.term import Term, decode_term
from vibe.cardano.binary.term_show import show_string

__all__ = [
    "SET_TAG",
    "VersionedDecoder",
    "allow_tag",
    "assert_tag",
    "decode_collection",
    "decode_collection_with_len",
    "decode_either",
    "decode_enum_bounded",
    "decode_full",
    "decode_list",
    "decode_list_like",
    "decode_list_like_enforce_no_duplicates",
    "decode_list_like_with_count",
    "decode_map",
    "decode_map_by_key",
    "decode_map_contents",
    "decode_map_into",
    "decode_map_like_enforce_no_duplicates",
    "decode_maybe",
    "decode_non_empty_list",
    "decode_non_empty_set_like_enforce_no_duplicates",
    "decode_null_maybe",
    "decode_null_strict_maybe",
    "decode_rational",
    "decode_rational_with_tag",
    "decode_rec_d",
    "decode_record_named",
    "decode_record_sum",
    "decode_seq",
    "decode_set",
    "decode_set_into",
    "decode_set_like_enforce_no_duplicates",
    "decode_set_tag",
    "decode_sparse_keyed",
    "decode_strict_maybe",
    "decode_term",
    "decode_version",
    "decode_vmap",
    "decode_vmap_into",
    "enforce_size",
    "match_size",
]

A = TypeVar("A")
B = TypeVar("B")
C = TypeVar("C")
K = TypeVar("K")
V = TypeVar("V")

_V2 = Version(2)
_V9 = Version(9)
_V12 = Version(12)

SET_TAG = 258
"""Haskell: ``setTag = 258`` (Decoder.hs:893-894)."""

ORIGINAL_BYTES_EXPECTED = "Decoder was expected to provide the original ByteString"
"""Haskell: ``originalBytesExpectedFailureMessage`` (Decoder.hs:379-381)."""


class VersionedDecoder(CborReader):
    """A cborg token reader that knows its protocol version and its full input.

    Haskell: ``newtype Decoder s a = Decoder {runDecoder :: Maybe BSL.ByteString
    -> Version -> C.Decoder s a}`` (Decoder.hs:299-301). ``original`` plays the
    role of the ``Maybe BSL.ByteString``: ``decode_full_decoder`` always
    supplies it, as ``deserialiseDecoder`` does (Decoding.hs:143-150).
    """

    __slots__ = ("_has_original", "_version")

    def __init__(
        self,
        data: bytes | bytearray | memoryview | mmap.mmap,
        version: Version,
        *,
        offset: int = 0,
        original: bool = True,
    ) -> None:
        super().__init__(data, offset)
        self._version = version
        self._has_original = original

    # -- version -----------------------------------------------------------

    @property
    def version(self) -> Version:
        """Haskell: ``getDecoderVersion`` (Decoder.hs:393-395)."""
        return self._version

    def if_version_at_least(
        self, at_least: Version, newer: Callable[[], A], older: Callable[[], A]
    ) -> A:
        """Haskell: ``ifDecoderVersionAtLeast`` (Decoder.hs:411-424)."""
        return newer() if self._version >= at_least else older()

    def when_version_at_least(self, at_least: Version, action: Callable[[], object]) -> None:
        """Haskell: ``whenDecoderVersionAtLeast`` (Decoder.hs:427-436)."""
        if self._version >= at_least:
            action()

    def unless_version_at_least(self, at_least: Version, action: Callable[[], object]) -> None:
        """Haskell: ``unlessDecoderVersionAtLeast`` (Decoder.hs:439-448)."""
        if self._version < at_least:
            action()

    def enforce_decoder_version(self, version: Version, f: Callable[[Decoder], A]) -> A:
        """Run ``f`` at ``version`` regardless of the current one.

        Haskell: ``enforceDecoderVersion`` (Decoder.hs:349-351).
        """
        saved = self._version
        self._version = version
        try:
            return f(self)
        finally:
            self._version = saved

    # -- original bytes ----------------------------------------------------

    def get_original_bytes(self) -> bytes:
        """The whole input being decoded. Haskell: ``getOriginalBytes`` (Decoder.hs:370-376).

        Over an ``mmap`` this copies the whole input (no decoder of a mapped snapshot
        asks for it).
        """
        if not self._has_original:
            self.fail(ORIGINAL_BYTES_EXPECTED)
        data = self._data
        return data if type(data) is bytes else bytes(data)

    def with_slice(self, f: Callable[[Decoder], A]) -> tuple[A, bytes]:
        """Run ``f`` and return the exact input bytes it consumed, as ``bytes``.

        Haskell: ``withSlice`` (Annotated.hs:227-231); the slice is taken now
        instead of through an ``Annotator`` because the input is in hand.
        """
        tr = self._tr
        start = tr.position
        value = f(self)
        return value, self._data[start : tr.position]

    def from_plain_decoder(self, plain: Callable[[bytes, int], tuple[A, int]]) -> A:
        """Haskell: ``fromPlainDecoder`` (Decoder.hs:325-329).

        ``plain`` gets the whole input and the current offset and returns the
        value with the offset just past it. An ``mmap`` input is copied to
        ``bytes`` first (no plain decoder runs over a mapped snapshot).
        """
        tr = self._tr
        data = self._data
        value, end = plain(data if type(data) is bytes else bytes(data), tr.position)
        if not tr.position <= end <= self._end:
            raise ValueError(f"plain decoder returned offset {end} outside the input")
        tr.position = end
        return value

    def decode_with_byte_span(self, f: Callable[[Decoder], A]) -> tuple[A, int, int]:
        """Haskell: ``decodeWithByteSpan`` (Decoder.hs:1656-1657)."""
        tr = self._tr
        start = tr.position
        value = f(self)
        return value, start, tr.position

    # -- version-gated strings (Decoder.hs:353-363, 1551-1612) ---------------

    def decode_bytes_definite(self) -> bytes:
        """Haskell: ``decodeBytesDefinite`` (Decoder.hs:353-354)."""
        return CborReader.decode_bytes(self)

    def decode_bytes_indef_len(self) -> bytes:
        """``0x5f`` then definite chunks until a break. Haskell: ``decodeBytesIndefLen`` (Decoder.hs:1594-1601)."""
        self.decode_bytes_indef()
        chunks = []
        while not self.decode_break_or():
            chunks.append(CborReader.decode_bytes(self))
        return b"".join(chunks)

    def decode_bytes_def_or_indef(self) -> bytes:
        """Haskell: ``decodeBytesDefOrIndef`` (Decoder.hs:1606-1610)."""
        if self.peek_token_type() is TokenType.BYTES_INDEF:
            return self.decode_bytes_indef_len()
        return CborReader.decode_bytes(self)

    def decode_bytes(self) -> bytes:
        """Definite bytes below version 12, either form from 12.

        Haskell: ``decodeBytes`` (Decoder.hs:358-363).
        """
        if self._version >= _V12:
            return self.decode_bytes_def_or_indef()
        return CborReader.decode_bytes(self)

    def decode_byte_array_definite(self) -> bytes:
        """A definite byte string; fails with cborg's ``expected string``.

        Haskell: ``decodeByteArrayDefinite = fromPlainDecoder C.decodeByteArray``
        (Decoder.hs:1376-1377).
        """
        return CborReader.decode_byte_array(self)

    def decode_byte_array_indef_len(self) -> bytes:
        """``0x5f`` then definite chunks until a break, each read as a ``ByteArray``.

        Haskell: ``decodeByteArrayIndefLen`` (Decoder.hs:1614-1622).
        """
        self.decode_bytes_indef()
        chunks = []
        while not self.decode_break_or():
            chunks.append(CborReader.decode_byte_array(self))
        return b"".join(chunks)

    def decode_byte_array_def_or_indef(self) -> bytes:
        """Haskell: ``decodeByteArrayDefOrIndef`` (Decoder.hs:1625-1630)."""
        if self.peek_token_type() is TokenType.BYTES_INDEF:
            return self.decode_byte_array_indef_len()
        return CborReader.decode_byte_array(self)

    def decode_byte_array(self) -> bytes:
        """Definite below version 12, either form from 12, failing as cborg's ``ByteArray``.

        A sibling of :meth:`decode_bytes` with the same version gate but its own
        error text: ``expected string`` where ``decode_bytes`` says ``expected bytes``.

        Haskell: ``decodeByteArray`` (Decoder.hs:1379-1384).
        """
        if self._version >= _V12:
            return self.decode_byte_array_def_or_indef()
        return CborReader.decode_byte_array(self)

    def decode_fixed_sized(self, size: int, type_name: str | None = None) -> bytes:
        """Bytes of exactly ``size`` octets, failing with Haskell's text for the type.

        ``type_name=None`` is a hash (``PackedBytes``): ``DecCBOR (Hash h a)`` and
        ``decodeFixedSized`` at ``PackedBytes n`` both run ``packByteString``.
        Otherwise the type's ``rawDecodeFixedSized`` runs ``guardFixedSized`` and
        ``type_name`` is its ``show (typeRep ...)``; see ``vibe.cardano.binary.decoding.fixed_size_failure``.

        Haskell: ``decodeFixedSized = FSC.rawDecodeFixedSized =<< decodeBytes``
        (Decoder.hs:365-366).
        """
        b = self.decode_bytes()
        if len(b) != size:
            self.fail(fixed_size_failure(size, len(b), type_name))
        return b

    def decode_string_definite(self) -> str:
        """Haskell: ``decodeStringDefinite`` (Decoder.hs:1551-1552)."""
        return CborReader.decode_string(self)

    def decode_string_indef_len(self) -> str:
        """Haskell: ``decodeStringIndefLen`` (Decoder.hs:1573-1580)."""
        self.decode_string_indef()
        parts = []
        while not self.decode_break_or():
            parts.append(CborReader.decode_string(self))
        return "".join(parts)

    def decode_string_def_or_indef(self) -> str:
        """Haskell: ``decodeStringDefOrIndef`` (Decoder.hs:1585-1589)."""
        if self.peek_token_type() is TokenType.STRING_INDEF:
            return self.decode_string_indef_len()
        return CborReader.decode_string(self)

    def decode_string(self) -> str:
        """Definite text below version 12, either form from 12.

        Haskell: ``decodeString`` (Decoder.hs:1555-1560).
        """
        if self._version >= _V12:
            return self.decode_string_def_or_indef()
        return CborReader.decode_string(self)

    # -- derived numerics ----------------------------------------------------

    def decode_natural(self) -> int:
        """Haskell: ``decodeNatural`` (Decoder.hs:1463-1468)."""
        n = self.decode_integer()
        if n < 0:
            raise DecoderErrorCustom("Natural", "got a negative number")
        return n

    def decode_term(self) -> Term:
        """Haskell: ``decodeTerm`` (Decoder.hs:1708-1709)."""
        term = decode_term(self)
        assert term is not None
        return term


# ---------------------------------------------------------------------------
# Full decoding (Cardano.Ledger.Binary.Decoding)
# ---------------------------------------------------------------------------


def decode_full(
    version: Version, label: str, decoder: Callable[[Decoder], A], data: bytes | mmap.mmap
) -> A:
    """Decode all of ``data`` at ``version``; implementation of ``decode_full_decoder``.

    Haskell: ``decodeFullDecoder`` (Decoding.hs:109-127): a decoder failure is
    ``DecoderErrorDeserialiseFailure lbl``, unconsumed input is
    ``DecoderErrorLeftover lbl leftover``.
    """
    d = VersionedDecoder(data, version)
    try:
        value = decoder(d)
    except DecoderErrorDeserialiseFailure as e:
        raise DecoderErrorDeserialiseFailure(label, e.offset, e.message) from e
    except DecoderError as e:
        raise DecoderErrorDeserialiseFailure(label, d.offset(), str(e)) from e
    if not d.at_end():
        raise DecoderErrorLeftover(label, d._data[d.offset() :])
    return value


# ---------------------------------------------------------------------------
# Error reporting (Decoder.hs:1334-1366)
# ---------------------------------------------------------------------------


def match_size(label: str, requested_size: int, actual_size: int) -> None:
    """Fail unless the two sizes agree. Haskell: ``matchSize`` (Decoder.hs:1358-1366)."""
    if actual_size != requested_size:
        raise DecoderErrorSizeMismatch(label, requested_size, actual_size)


def enforce_size(d: Decoder, label: str, requested_size: int) -> None:
    """A definite array header of exactly ``requested_size``.

    Haskell: ``enforceSize lbl n = decodeListLen >>= matchSize lbl n`` (Decoder.hs:1353-1355).
    """
    match_size(label, requested_size, d.decode_list_len())


def _decode_tag_maybe(d: Decoder) -> int | None:
    # Haskell: Plain.decodeTagMaybe (Cardano/Ledger/Binary/Plain.hs:191-196); only
    # TypeTag/TypeTag64 count, so a 0xc2/0xc3 bignum header is not a tag here.
    tt = d.peek_token_type()
    if tt is TokenType.TAG or tt is TokenType.TAG64:
        return d.decode_tag64()
    return None


def allow_tag(d: Decoder, tag: int) -> None:
    """Consume ``tag`` if a tag is next; fail on any other tag.

    Haskell: ``allowTag`` (Decoder.hs:1338-1345).
    """
    received = _decode_tag_maybe(d)
    if received is not None and received != tag:
        d.fail(f"Expecteg tag {tag} but got tag {received}")


def assert_tag(d: Decoder, tag: int) -> None:
    """Require ``tag``. Haskell: ``assertTag`` (Plain.hs:180-189, re-exported at Decoder.hs:1347-1348)."""
    received = _decode_tag_maybe(d)
    if received is None:
        d.fail("Expected tag")
    if received != tag:
        d.fail(f"Expecteg tag {tag} but got tag {received}")


def decode_set_tag(d: Decoder) -> None:
    """Haskell: ``decodeSetTag`` (Decoder.hs:896-899)."""
    t = d.decode_tag()
    if t != SET_TAG:
        raise DecoderErrorUnknownTag("Set", t)


def decode_version(d: Decoder) -> Version:
    """Haskell: ``decodeVersion = decodeWord32 >>= mkVersion32`` (Decoder.hs:452-454)."""
    v = d.decode_word32()
    if not MIN_VERSION <= v <= MAX_VERSION:
        d.fail(
            f"Unsupported version value: {v}. Expected value in bounds: "
            f"[{MIN_VERSION}, {MAX_VERSION}]"
        )
    return Version(v)


def decode_enum_bounded(d: Decoder, lo: int, hi: int) -> int:
    """An ``Int`` in ``[lo, hi]`` (the enum's ``fromEnum`` range).

    Haskell: ``decodeEnumBounded`` (Decoder.hs:701-709).
    """
    n = d.decode_int()
    if not lo <= n <= hi:
        d.fail(f"Failed to decode an Enum: {n}")
    return n


# ---------------------------------------------------------------------------
# Rational (Decoder.hs:456-532)
# ---------------------------------------------------------------------------


def decode_rational(d: Decoder) -> Fraction:
    """A ``Rational``.

    * ``>= 9``: definite or indefinite ``[n, d]``; consumes tag 30 if present.
    * ``>= 2``: definite or indefinite ``[n, d]``.
    * ``< 2``: exactly ``[n, d]`` with a positive denominator.

    Haskell: ``decodeRational`` (Decoder.hs:464-485).
    """
    v = d.version
    if v >= _V9:
        allow_tag(d, 30)
        return _decode_rational_without_tag(d)
    if v >= _V2:
        return _decode_rational_without_tag(d)
    enforce_size(d, "Rational", 2)
    n = d.decode_integer()
    den = d.decode_integer()
    if den <= 0:
        raise DecoderErrorCustom("Rational", "invalid denominator")
    return Fraction(n, den)


def decode_rational_with_tag(d: Decoder) -> Fraction:
    """Tag 30 required. Haskell: ``decodeRationalWithTag`` (Decoder.hs:514-516)."""
    assert_tag(d, 30)
    return _decode_rational_without_tag(d)


def _decode_rational_without_tag(d: Decoder) -> Fraction:
    # Haskell: decodeRationalWithoutTag (Decoder.hs:518-526): all elements are decoded
    # before the count is checked.
    count, values = decode_collection_with_len(
        d, lambda d: d.decode_list_len_or_indef(), lambda d: d.decode_integer()
    )
    if count == 2:
        n, den = values
        if den == 0:
            d.fail("Denominator cannot be zero")
        return Fraction(n, den)
    raise DecoderErrorSizeMismatch("Rational", 2, count)


# ---------------------------------------------------------------------------
# Records and list-like structures (Decoder.hs:634-698)
# ---------------------------------------------------------------------------


def decode_list_like(
    d: Decoder,
    name: str,
    decoder: Callable[[Decoder], A],
    act_on_length: Callable[[A, int], None],
) -> A:
    """A definite or indefinite array decoded by ``decoder``.

    For a definite array ``act_on_length(result, n)`` checks the count; for an
    indefinite one the break must follow, else ``DecoderErrorCustom name
    "Excess terms in array"``.

    Haskell: ``decodeListLike`` / ``decodeListLikeT`` (Decoder.hs:669-698).
    """
    len_or_indef = d.decode_list_len_or_indef()
    result = decoder(d)
    if len_or_indef is not None:
        act_on_length(result, len_or_indef)
    elif not d.decode_break_or():
        raise DecoderErrorCustom(name, "Excess terms in array")
    return result


def decode_record_named(
    d: Decoder, name: str, record_size: Callable[[A], int], decoder: Callable[[Decoder], A]
) -> A:
    """A record whose definite length must equal ``record_size(result)``.

    Haskell: ``decodeRecordNamed`` / ``decodeRecordNamedT`` (Decoder.hs:644-658):
    ``matchSize ("Record " <> name) n (getRecordSize result)``.
    """

    def check(result: A, n: int) -> None:
        match_size(f"Record {name}", n, record_size(result))

    return decode_list_like(d, name, decoder, check)


def decode_rec_d(d: Decoder, n: int, body: Callable[[Decoder], A]) -> A:
    """``decode (RecD cn <! f1 <! ... <! fn)``: an ``n``-field record, definite length only.

    Haskell: ``decodeCount (RecD cn) n = decodeRecordNamed "RecD" (const n) (pure (n,
    cn))`` (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/
    Decoding/Coders.hs:482): the length is checked around a decoder that reads no field,
    so a definite length must equal ``n`` ("Record RecD") and an indefinite-length array
    fails with "Excess terms in array" (its first field is not a break). Unlike
    ``decode_record_named``, which accepts an indefinite array. The fields follow.
    """
    decode_list_like(
        d, "RecD", lambda _: None, lambda _, length: match_size("Record RecD", length, n)
    )
    return body(d)


def decode_record_sum(
    d: Decoder, name: str, decoder: Callable[[Decoder, int], tuple[int, A]]
) -> A:
    """A sum type ``[tag, fields...]``; ``decoder(d, tag)`` returns ``(size, value)``.

    Haskell: ``decodeRecordSum`` (Decoder.hs:660-666):
    ``matchSize ("Sum " <> name) size n``.
    """

    def body(d: Decoder) -> tuple[int, A]:
        return decoder(d, d.decode_word())

    def check(result: tuple[int, A], n: int) -> None:
        match_size(f"Sum {name}", result[0], n)

    return decode_list_like(d, name, body, check)[1]


def decode_either(
    d: Decoder, left: Callable[[Decoder], A], right: Callable[[Decoder], B]
) -> tuple[bool, A | B]:
    """``[0, a]`` or ``[1, b]``; returns ``(is_right, value)``.

    Haskell: ``decodeEither`` (Decoder.hs:634-641).
    """
    d.decode_list_len_of(2)
    t = d.decode_word()
    if t == 0:
        return False, left(d)
    if t == 1:
        return True, right(d)
    raise DecoderErrorUnknownTag("Either", t)


# ---------------------------------------------------------------------------
# Maybe (Decoder.hs:559-631)
# ---------------------------------------------------------------------------


def _decode_maybe_var_len(d: Decoder, decoder: Callable[[Decoder], A]) -> A | None:
    # Haskell: decodeMaybeVarLen (Decoder.hs:584-602)
    n = d.decode_list_len_or_indef()
    if n == 0:
        return None
    if n == 1:
        return decoder(d)
    if n is not None:
        d.fail("too many elements in length-style decoding of Maybe.")
    if d.decode_break_or():
        return None
    x = decoder(d)
    if not d.decode_break_or():
        d.fail("too many elements in break-style decoding of Maybe.")
    return x


def decode_maybe(d: Decoder, decoder: Callable[[Decoder], A]) -> A | None:
    """``[]`` / ``[x]``: definite or indefinite from version 2, exact length below.

    ``None`` stands for ``Nothing``; use it only where the value itself can
    never be ``None``.

    Haskell: ``decodeMaybe`` (Decoder.hs:565-571), ``decodeMaybeExactLen`` (:573-581).
    """
    if d.version >= _V2:
        return _decode_maybe_var_len(d, decoder)
    n = d.decode_list_len()
    if n == 0:
        return None
    if n == 1:
        return decoder(d)
    d.fail("too many elements while decoding Maybe.")


def decode_strict_maybe(d: Decoder, decoder: Callable[[Decoder], A]) -> A | None:
    """``StrictMaybe`` as ``[]`` / ``[x]``, definite or indefinite at every version.

    Haskell: ``decodeStrictMaybe`` (Decoder.hs:617-619).
    """
    return _decode_maybe_var_len(d, decoder)


def decode_null_maybe(d: Decoder, decoder: Callable[[Decoder], A]) -> A | None:
    """``null`` or the value. Haskell: ``decodeNullMaybe`` (Decoder.hs:606-612)."""
    if d.peek_token_type() is TokenType.NULL:
        d.decode_null()
        return None
    return decoder(d)


def decode_null_strict_maybe(d: Decoder, decoder: Callable[[Decoder], A]) -> A | None:
    """Haskell: ``decodeNullStrictMaybe`` (Decoder.hs:625-631)."""
    return decode_null_maybe(d, decoder)


# ---------------------------------------------------------------------------
# Collections (Decoder.hs:537-557, 758-1170)
# ---------------------------------------------------------------------------


def decode_list_like_with_count(
    d: Decoder,
    decode_len_or_indef: Callable[[Decoder], int | None],
    insert: Callable[[A, B], B],
    initial: B,
    decode_element: Callable[[Decoder, B], A],
) -> tuple[int, B]:
    """Fold the elements of a definite or indefinite container; return ``(count, acc)``.

    ``decode_element`` receives the current accumulator, as in Haskell.

    Haskell: ``decodeListLikeWithCount`` (Decoder.hs:970-1001).
    """
    n = decode_len_or_indef(d)
    count = 0
    acc = initial
    if n is not None:
        while count < n:
            acc = insert(decode_element(d, acc), acc)
            count += 1
    else:
        while not d.decode_break_or():
            acc = insert(decode_element(d, acc), acc)
            count += 1
    return count, acc


def decode_collection_with_len(
    d: Decoder,
    decode_len_or_indef: Callable[[Decoder], int | None],
    decode_element: Callable[[Decoder], A],
) -> tuple[int, list[A]]:
    """Haskell: ``decodeCollectionWithLen`` (Decoder.hs:762-768)."""
    n = decode_len_or_indef(d)
    items: list[A] = []
    if n is not None:
        for _ in range(n):
            items.append(decode_element(d))
    else:
        while not d.decode_break_or():
            items.append(decode_element(d))
    return len(items), items


def decode_collection(
    d: Decoder,
    decode_len_or_indef: Callable[[Decoder], int | None],
    decode_element: Callable[[Decoder], A],
) -> list[A]:
    """Haskell: ``decodeCollection`` (Decoder.hs:758-760)."""
    return decode_collection_with_len(d, decode_len_or_indef, decode_element)[1]


def _list_len_or_indef(d: Decoder) -> int | None:
    return d.decode_list_len_or_indef()


def _map_len_or_indef(d: Decoder) -> int | None:
    return d.decode_map_len_or_indef()


def decode_list(d: Decoder, decoder: Callable[[Decoder], A]) -> list[A]:
    """A list: definite or indefinite from version 2, indefinite only below.

    Haskell: ``decodeList`` (Decoder.hs:537-543), ``decodeListWith`` (:554-557).
    """
    if d.version >= _V2:
        return decode_collection(d, _list_len_or_indef, decoder)
    d.decode_list_len_indef()
    items: list[A] = []
    while not d.decode_break_or():
        items.append(decoder(d))
    return items


def decode_non_empty_list(d: Decoder, decoder: Callable[[Decoder], A]) -> list[A]:
    """Haskell: ``decodeNonEmptyList`` (Decoder.hs:545-551)."""
    xs = decode_list(d, decoder)
    if not xs:
        d.fail("Empty list found, expected non-empty")
    return xs


def decode_seq(d: Decoder, decoder: Callable[[Decoder], A]) -> list[A]:
    """``Seq``/``StrictSeq``: definite or indefinite at every version.

    Haskell: ``decodeSeq`` / ``decodeStrictSeq`` (Decoder.hs:1140-1148).
    """
    return decode_collection(d, _list_len_or_indef, decoder)


def decode_map_contents(d: Decoder, decoder: Callable[[Decoder], A]) -> list[A]:
    """Each map entry decoded by ``decoder`` as one unit, in wire order.

    Haskell: ``decodeMapContents`` (Decoder.hs:1150-1152).
    """
    return decode_collection(d, _map_len_or_indef, decoder)


def decode_list_like_enforce_no_duplicates(
    d: Decoder,
    decode_len_or_indef: Callable[[Decoder], int | None],
    decode_element: Callable[[Decoder], A],
    finalize: Callable[[list[A]], tuple[int, C]],
) -> C:
    """Decode a container whose final size must equal the number of elements decoded.

    ``finalize`` gets the elements in wire order and returns ``(size, result)``;
    a smaller size means a duplicate (by decoded value) and fails.

    Haskell: ``decodeListLikeEnforceNoDuplicates`` (Decoder.hs:1033-1052).
    """
    count, items = decode_collection_with_len(d, decode_len_or_indef, decode_element)
    size, result = finalize(items)
    if size != count:
        d.fail(
            f"Final number of elements: {size} does not match the total count "
            f"that was decoded: {count}"
        )
    return result


def _finalize_frozenset(items: list[Any]) -> tuple[int, frozenset[Any]]:
    s = _set_from_list(items)
    return len(s), s


def _set_from_list(items: list[A]) -> frozenset[A]:
    """Haskell ``Set.fromList``: of equal elements, the LAST one on the wire is kept.

    ``Set.fromList`` folds ``Set.insert`` over the list, and ``insert`` replaces
    an equal element with the new one (containers ``Data.Set.Internal.insert``,
    ``EQ -> Bin sz (lazy orig) l r``). A Python set keeps the first equal
    element it saw, so the list is fed in reverse. This matters only for
    elements that are equal but distinguishable, e.g. the same value carrying
    different original bytes (``01`` vs ``18 01``).

    A ``frozenset`` has no iteration order; Haskell's ``Set`` iterates in
    ascending ``Ord``. Callers that need that order sort by the element's
    Haskell ``Ord``.
    """
    return frozenset(reversed(items))


def decode_set_like_enforce_no_duplicates(
    d: Decoder,
    decode_element: Callable[[Decoder], A],
    finalize: Callable[[list[A]], tuple[int, C]] = _finalize_frozenset,  # type: ignore[assignment]
) -> C:
    """An optional tag 258, then a definite or indefinite array without duplicates.

    Haskell: ``decodeSetLikeEnforceNoDuplicates`` (Decoder.hs:1057-1077).
    """
    allow_tag(d, SET_TAG)
    return decode_list_like_enforce_no_duplicates(d, _list_len_or_indef, decode_element, finalize)


def decode_non_empty_set_like_enforce_no_duplicates(
    d: Decoder,
    decode_element: Callable[[Decoder], A],
    finalize: Callable[[list[A]], tuple[int, C]] = _finalize_frozenset,  # type: ignore[assignment]
) -> C:
    """``decode_set_like_enforce_no_duplicates`` that also rejects an empty set.

    Haskell: ``decodeNonEmptySetLikeEnforceNoDuplicates`` (Decoder.hs:1079-1097).
    """

    def keep_len(items: list[A]) -> tuple[int, tuple[int, C]]:
        n, c = finalize(items)
        return n, (n, c)

    n, result = decode_set_like_enforce_no_duplicates(d, decode_element, keep_len)
    if n == 0:
        d.fail("Expected a non-empty set, but got an empty set")
    return result


def _decode_strictly_ascending(
    d: Decoder, n: int, decode_item: Callable[[Decoder], A], key: Callable[[A], Any], label: str
) -> list[A]:
    # Haskell: decodeMapSkel / decodeSetSkel entry loops (Decoder.hs:726-756, 902-940).
    items: list[A] = []
    prev: Any = None
    for i in range(n):
        item = decode_item(d)
        k = key(item)
        if i and not k > prev:
            raise DecoderErrorCanonicityViolation(label)
        prev = k
        items.append(item)
    return items


def decode_set(
    d: Decoder, decoder: Callable[[Decoder], A], key: Callable[[A], Any] | None = None
) -> frozenset[A]:
    """A ``Set``.

    * ``>= 9``: optional tag 258, definite or indefinite, any order, duplicates
      fail with ``fail "Final number of elements: ..."``
      (``decodeSetEnforceNoDuplicates`` :954-965, ``decodeListLikeEnforceNoDuplicates``
      :1033-1052, ``decodeSetLikeEnforceNoDuplicates`` :1057-1077).
    * ``2 .. 8``: no tag 258, definite or indefinite, any order, duplicates
      collapse to the LAST equal element (``Set.fromList <$> decodeCollection``
      :949; see ``_set_from_list``).
    * ``< 2``: tag 258 required, definite, strictly ascending, so no
      duplicates; an out-of-order or repeated element fails with
      ``DecoderErrorCanonicityViolation "Set"`` (``decodeSetSkel`` :902-928).

    ``key`` gives the Haskell ``Ord`` for the ascending check below version 2
    (default: the value itself). The result is a ``frozenset`` (unordered).

    Haskell: ``decodeSet`` (Decoder.hs:942-952), ``decodeSetSkel`` (:902-940),
    ``decodeSetEnforceNoDuplicates`` (:954-965).
    """
    v = d.version
    if v >= _V9:
        return decode_set_like_enforce_no_duplicates(d, decoder)
    if v >= _V2:
        return _set_from_list(decode_collection(d, _list_len_or_indef, decoder))
    decode_set_tag(d)
    n = d.decode_list_len()
    return frozenset(_decode_strictly_ascending(d, n, decoder, key or _identity, "Set"))


def _identity(x: A) -> A:
    return x


def _first(kv: tuple[K, V]) -> K:
    return kv[0]


def _map_from_list(items: list[tuple[K, V]], key: Callable[[K], Any] | None = None) -> dict[K, V]:
    """Haskell ``Map.fromList``: last entry wins on equal keys; ascending key order.

    * Duplicates: ``Map.fromList`` folds ``insert`` over the list and
      ``Data.Map.Strict.insert`` answers ``EQ -> Bin sz kx x l r``, replacing
      both the key and the value with the later ones. So the LAST key object
      and the LAST value survive. (``dict(items)`` would keep the last value but
      the FIRST key object and the first key's position.)
    * Order: a ``Map`` iterates (``toList``, ``foldr``, re-encoding) in
      ascending ``Ord`` of the key, whatever the wire order was, so the
      returned ``dict`` is built in that order.

    Equality and ordering use ``key(k)`` when given (the caller's Haskell
    ``Ord``), else the decoded key itself. Python's ``<`` on ``int``,
    ``bytes`` (lexicographic, as ``ByteString``), ``str`` (code points, as
    ``Text``) and tuples of those matches Haskell's derived ``Ord``, and
    ``Term`` carries cborg's derived ``Eq`` and ``Ord`` (``binary/term.py``).
    A key type with no Python ordering is a caller bug and raises
    ``TypeError``.
    """
    ordering: Callable[[K], Any] = _identity if key is None else key
    last: dict[Any, tuple[K, V]] = {}
    for k, v in items:
        last[ordering(k)] = (k, v)
    return {k: v for _o, (k, v) in sorted(last.items(), key=_first)}


def _finalize_dict_by(
    key: Callable[[K], Any] | None,
) -> Callable[[list[tuple[K, V]]], tuple[int, dict[K, V]]]:
    def finalize(items: list[tuple[K, V]]) -> tuple[int, dict[K, V]]:
        m = _map_from_list(items, key)
        return len(m), m

    return finalize


def decode_map_like_enforce_no_duplicates(
    d: Decoder,
    decode_len_or_indef: Callable[[Decoder], int | None],
    decode_key_value: Callable[[Decoder], tuple[K, V]],
    key: Callable[[K], Any] | None = None,
) -> dict[K, V]:
    """Pairs into a ``Map``; a duplicate key (by decoded value) fails.

    The pairs are put through ``Map.fromList`` (``_map_from_list``) and the
    size compared with the number decoded; a shortfall fails with Haskell's
    ``fail`` message "Final number of elements: N does not match the total
    count that was decoded: M" (``DecoderErrorDeserialiseFailure`` at the top).
    Wire order is not checked; the result is in ascending key order.

    Haskell: ``decodeMapLikeEnforceNoDuplicates`` (Decoder.hs:824-846),
    ``decodeListLikeEnforceNoDuplicates`` (:1033-1052).
    """
    return decode_list_like_enforce_no_duplicates(
        d, decode_len_or_indef, decode_key_value, _finalize_dict_by(key)
    )


def decode_map_by_key(
    d: Decoder,
    decode_key: Callable[[Decoder], K],
    decode_value: Callable[[Decoder, K], V],
    key: Callable[[K], Any] | None = None,
) -> dict[K, V]:
    """A ``Map`` whose value decoder sees the key.

    * ``>= 9``: definite or indefinite, any wire order, a duplicate key fails
      with ``fail "Final number of elements: ..."``
      (``decodeMapLikeEnforceNoDuplicates`` Decoder.hs:810, 824-846, 1033-1052).
    * ``2 .. 8``: definite or indefinite, any wire order, duplicate keys
      collapse: the LAST key and value win (``Map.fromList <$> decodeCollection``
      :811; see ``_map_from_list``).
    * ``< 2``: definite length only, keys strictly ascending, so no
      duplicates; an out-of-order or repeated key fails with
      ``DecoderErrorCanonicityViolation "Map"`` (``decodeMapSkel`` :726-756, :813).

    At every version the result iterates in ascending key order, as a Haskell
    ``Map`` does. ``key`` gives the Haskell ``Ord`` of the decoded key (for the
    ascending check, duplicate detection and result order); default: the key.

    Haskell: ``decodeMapByKey`` (Decoder.hs:800-821).
    """

    def kv(d: Decoder) -> tuple[K, V]:
        k = decode_key(d)
        return k, decode_value(d, k)

    v = d.version
    if v >= _V9:
        return decode_map_like_enforce_no_duplicates(d, _map_len_or_indef, kv, key)
    if v >= _V2:
        return _map_from_list(decode_collection(d, _map_len_or_indef, kv), key)
    n = d.decode_map_len()
    ordering = _first if key is None else (lambda p: key(p[0]))
    return dict(_decode_strictly_ascending(d, n, kv, ordering, "Map"))


def decode_map(
    d: Decoder,
    decode_key: Callable[[Decoder], K],
    decode_value: Callable[[Decoder], V],
    key: Callable[[K], Any] | None = None,
) -> dict[K, V]:
    """Haskell: ``decodeMap`` (Decoder.hs:791-797). Version gates as ``decode_map_by_key``."""
    return decode_map_by_key(d, decode_key, lambda d, _k: decode_value(d), key)


def decode_vmap(
    d: Decoder,
    decode_key: Callable[[Decoder], K],
    decode_value: Callable[[Decoder], V],
    key: Callable[[K], Any] | None = None,
) -> dict[K, V]:
    """A ``VMap``: duplicates fail at every version; ascending key order.

    Haskell: ``decodeVMap`` (Decoder.hs:872-882): ``VMap.fromMap`` of
    ``decodeMapLikeEnforceNoDuplicates``.
    """
    return decode_map_like_enforce_no_duplicates(
        d, _map_len_or_indef, lambda d: (decode_key(d), decode_value(d)), key
    )


# ---------------------------------------------------------------------------
# Streaming forms: the same version gates, entries handed to a sink
# ---------------------------------------------------------------------------


def _fail_size(d: Decoder, size: int, count: int) -> None:
    if size != count:
        d.fail(
            f"Final number of elements: {size} does not match the total count "
            f"that was decoded: {count}"
        )


def decode_map_into(
    d: Decoder,
    decode_key: Callable[[Decoder], K],
    decode_value: Callable[[Decoder, K], V],
    sink: Callable[[Iterator[tuple[K, V]]], int],
    key: Callable[[K], Any] | None = None,
) -> int:
    """``decode_map_by_key`` without building the ``Map``: the entries go to ``sink``.

    ``sink`` consumes the whole iterator (wire order) and returns the number of
    distinct keys it now holds; it must keep the LAST entry of equal keys, as
    ``Map.fromList`` does. The version gates are ``decode_map_by_key``'s:

    * ``>= 9``: a size below the decoded count (a duplicate) fails with
      ``fail "Final number of elements: ..."`` (Decoder.hs:824-846, 1033-1052);
    * ``2 .. 8``: duplicates collapse, last wins (Decoder.hs:811);
    * ``< 2``: definite length, keys strictly ascending in ``key`` order, else
      ``DecoderErrorCanonicityViolation "Map"`` (``decodeMapSkel`` :726-756).

    Returns the size. This is how a disk-backed ledger table is loaded from a
    snapshot without a full in-memory map (decision A3, VNODE-18).

    Haskell: ``decodeMapByKey`` (Decoder.hs:800-821).
    """
    count = 0

    def entries(n: int | None) -> Iterator[tuple[K, V]]:
        nonlocal count
        if n is not None:
            for _ in range(n):
                k = decode_key(d)
                count += 1
                yield k, decode_value(d, k)
        else:
            while not d.decode_break_or():
                k = decode_key(d)
                count += 1
                yield k, decode_value(d, k)

    v = d.version
    if v >= _V2:
        size = sink(entries(d.decode_map_len_or_indef()))
        if v >= _V9:
            _fail_size(d, size, count)
        return size
    n = d.decode_map_len()
    ordering: Callable[[K], Any] = _identity if key is None else key

    def ascending() -> Iterator[tuple[K, V]]:
        prev: Any = None
        for i, (k, val) in enumerate(entries(n)):
            o = ordering(k)
            if i and not o > prev:
                raise DecoderErrorCanonicityViolation("Map")
            prev = o
            yield k, val

    return sink(ascending())


def decode_vmap_into(
    d: Decoder,
    decode_key: Callable[[Decoder], K],
    decode_value: Callable[[Decoder, K], V],
    sink: Callable[[Iterator[tuple[K, V]]], int],
) -> int:
    """``decode_vmap`` without building the ``VMap``: the entries go to ``sink``.

    ``sink`` consumes the whole iterator (wire order) and returns the number of
    distinct keys it now holds. As ``decode_vmap``: definite or indefinite length at
    every version, any wire order, and a duplicate key fails at every version with
    ``fail "Final number of elements: ..."`` once the whole map is read.

    Haskell: ``decodeVMap`` (Decoder.hs:872-882): ``VMap.fromMap`` of
    ``decodeMapLikeEnforceNoDuplicates`` (:824-846, :1033-1052).
    """
    count = 0

    def entries(n: int | None) -> Iterator[tuple[K, V]]:
        nonlocal count
        if n is not None:
            for _ in range(n):
                k = decode_key(d)
                count += 1
                yield k, decode_value(d, k)
        else:
            while not d.decode_break_or():
                k = decode_key(d)
                count += 1
                yield k, decode_value(d, k)

    size = sink(entries(d.decode_map_len_or_indef()))
    _fail_size(d, size, count)
    return size


def decode_set_into(
    d: Decoder,
    decoder: Callable[[Decoder], A],
    sink: Callable[[Iterator[A]], int],
    key: Callable[[A], Any] | None = None,
) -> int:
    """``decode_set`` without building the ``Set``: the elements go to ``sink``.

    ``sink`` consumes the whole iterator and returns the number of distinct
    elements it now holds. The version gates are ``decode_set``'s:

    * ``>= 9``: optional tag 258; a duplicate fails (Decoder.hs:954-965, 1057-1077);
    * ``2 .. 8``: no tag 258; duplicates collapse (Decoder.hs:949);
    * ``< 2``: tag 258 required, definite, strictly ascending, else
      ``DecoderErrorCanonicityViolation "Set"`` (``decodeSetSkel`` :902-928).

    Returns the size.

    Haskell: ``decodeSet`` (Decoder.hs:942-952).
    """
    count = 0

    def elems(n: int | None) -> Iterator[A]:
        nonlocal count
        if n is not None:
            for _ in range(n):
                x = decoder(d)
                count += 1
                yield x
        else:
            while not d.decode_break_or():
                x = decoder(d)
                count += 1
                yield x

    v = d.version
    if v >= _V9:
        allow_tag(d, SET_TAG)
        size = sink(elems(d.decode_list_len_or_indef()))
        _fail_size(d, size, count)
        return size
    if v >= _V2:
        return sink(elems(d.decode_list_len_or_indef()))
    decode_set_tag(d)
    n = d.decode_list_len()
    ordering: Callable[[A], Any] = _identity if key is None else key

    def ascending() -> Iterator[A]:
        prev: Any = None
        for i, x in enumerate(elems(n)):
            o = ordering(x)
            if i and not o > prev:
                raise DecoderErrorCanonicityViolation("Set")
            prev = o
            yield x

    return sink(ascending())


# ---------------------------------------------------------------------------
# Sparse-keyed maps (Decoder.hs:1170-1280)
# ---------------------------------------------------------------------------


def decode_sparse_keyed(
    d: Decoder,
    name: str,
    required_fields: Sequence[tuple[int, str]],
    initial: A,
    decoder_by_key: Callable[[A, int], Callable[[Decoder], A] | None],
) -> A:
    """A record encoded as a map from small ``Word`` keys to optional fields.

    The map may be definite or indefinite. Each key is read with
    ``decodeWord``; a repeated key fails, a key for which ``decoder_by_key``
    returns ``None`` fails, and after the map every key in
    ``required_fields`` must have been seen. The failure texts are Haskell's:
    ``show name`` of a ``TypeNameString`` is the bare name, each missing field is
    ``show n <> ": " <> show k`` (the field name as a string literal).

    Haskell: ``decodeSparseKeyed`` (Decoder.hs:1219-1280), ``Show (TypeName a)``
    (cardano-base cardano-base/src/Cardano/Base/Typeable.hs:20-23).
    """
    seen: set[int] = set()
    acc = initial

    def step() -> None:
        nonlocal acc
        k = d.decode_word()
        if k in seen:
            d.fail(f"{name}: Duplicate field key {k}")
        field = decoder_by_key(acc, k)
        if field is None:
            d.fail(f"{name}: Unknown field key {k}")
        acc = field(d)
        seen.add(k)

    n = d.decode_map_len_or_indef()
    if n is not None:
        for _ in range(n):
            step()
    else:
        while not d.decode_break_or():
            step()
    missing = [f"{show_string(fname)}: {k}" for k, fname in required_fields if k not in seen]
    if missing:
        d.fail(f"{name}: Missing required field(s): " + ", ".join(missing))
    return acc
