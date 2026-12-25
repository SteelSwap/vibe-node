"""The Byron-only parts of cardano-ledger-binary and Byron's ``Common.CBOR``.

Byron's block decoders run at ``byronProtVer`` (version 1) on the versioned
decoder (:class:`~vibe.cardano.binary.decoder.VersionedDecoder`), whose
version gates already follow cardano-ledger-binary (lists indefinite only,
maps definite and strictly ascending, ``Maybe`` of exact length below 2).
This module adds what Byron needs on top:

* the ``Dropper`` combinators (``Cardano.Ledger.Binary.Decoding.Drop``),
  which check structure and keep nothing;
* nested CBOR (``decodeNestedCbor``/``decodeNestedCborBytes``) and the
  CRC-protected address envelope (``decodeCrcProtected``);
* the canonical primitives Byron uses (``decodeWord8Canonical``,
  ``decodeWord32Canonical``, ``decodeBytesCanonical``) and ``decodeVector``;
* :func:`build_decoder_error`, the ``Buildable DecoderError`` text a nested
  failure is reported with (``cborError = fail . formatToString build``).

Haskell (``LB`` = vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary,
``CB`` = vendor/cardano-base/cardano-binary/src/Cardano/Binary,
``CC`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Common):
``byronProtVer`` (LB/Version.hs:163), ``Drop.hs`` (LB/Decoding/Drop.hs:28-68),
``decodeNestedCborTag``/``decodeNestedCbor``/``decodeNestedCborBytes``
(LB/Decoding.hs:213-240), ``decodeFull'``/``decodeFullDecoder``
(LB/Decoding.hs:93-127), ``decodeVector`` (LB/Decoding/Decoder.hs:1130-1136),
``decodeTuple`` (LB/Decoding/DecCBOR.hs:297-303), the canonical primitives
(LB/Decoding/Decoder.hs:1391-1393, 1676-1678, 1692-1694),
``decodeKnownCborDataItem``/``decodeUnknownCborDataItem`` and
``decodeCrcProtected`` (CC/CBOR.hs:96-140), ``Buildable DecoderError``
(CB/FromCBOR.hs:132-183), ``cborError``/``toCborError`` (CB/FromCBOR.hs:635-640).

The canonical primitives are cborg's (``Codec.CBOR.Read``, cborg-0.2.10.0,
not vendored): their failure text (``non-canonical word8`` ...) follows the
form the repo's ``decode_word_canonical`` uses and has not been compared
with the oracle (``docs/specs/gaps/serialization.md``).
"""

from __future__ import annotations

import zlib
from collections.abc import Callable
from typing import TypeVar

from vibe.cardano.binary.decoder import decode_full, match_size
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderError,
    DecoderErrorCanonicityViolation,
    DecoderErrorCustom,
    DecoderErrorDeserialiseFailure,
    DecoderErrorEmptyList,
    DecoderErrorLeftover,
    DecoderErrorSizeMismatch,
    DecoderErrorUnknownTag,
    DecoderErrorVoid,
    TokenType,
    Version,
)
from vibe.cardano.binary.term_show import show_string

__all__ = [
    "BYRON_PROT_VER",
    "build_decoder_error",
    "decode_bytes_canonical",
    "decode_crc_protected",
    "decode_full_byron",
    "decode_known_cbor_data_item",
    "decode_nested_cbor_bytes",
    "decode_tuple",
    "decode_vector",
    "decode_word32_canonical",
    "decode_word8_canonical",
    "drop_bytes",
    "drop_int32",
    "drop_list",
    "drop_map",
    "drop_set",
    "drop_triple",
    "drop_word64",
    "drop_word8",
    "haskell_failure_message",
]

A = TypeVar("A")

BYRON_PROT_VER = Version(1)
"""Haskell: ``byronProtVer = natVersion @1`` (LB/Version.hs:163). Every Byron
block decoder runs at it (``toPlainDecoder Nothing byronProtVer``, ouroboros-consensus
Byron/Ledger/Serialisation.hs:190-255)."""


# ---------------------------------------------------------------------------
# Error text
# ---------------------------------------------------------------------------


def haskell_failure_message(e: DecoderError) -> str:
    """The ``fail`` string Haskell carries for ``e`` raised inside a decoder.

    A typed error (``enforceSize``'s ``DecoderErrorSizeMismatch``, a
    ``DecoderErrorUnknownTag`` ...) reaches cborg through ``cborError``, so
    its text is :func:`build_decoder_error`; a plain ``fail`` keeps its own
    words. vibe raises the typed error and converts it to a
    ``DecoderErrorDeserialiseFailure`` only at the top (``decode_full``),
    with ``str(cause)`` as the message: the cause is rendered instead.
    """
    if isinstance(e, DecoderErrorDeserialiseFailure):
        cause = e.__cause__
        if (
            isinstance(cause, DecoderError)
            and not isinstance(cause, DecoderErrorDeserialiseFailure)
            and e.message == str(cause)
        ):
            return build_decoder_error(cause)
        return e.message
    return build_decoder_error(e)


def build_decoder_error(e: DecoderError) -> str:
    """``Buildable DecoderError`` (CB/FromCBOR.hs:132-183), every constructor.

    ``DecoderErrorDeserialiseFailure`` shows cborg's ``DeserialiseFailure
    offset message`` with ``show`` (derived ``Show``: the message as a
    Haskell string literal); ``DecoderErrorLeftover`` shows the strict
    ``ByteString`` (a ``Char8`` string literal) and keeps Haskell's ``./n``
    typo.
    """
    if isinstance(e, DecoderErrorCanonicityViolation):
        return f"Canonicity violation while decoding {e.label}"
    if isinstance(e, DecoderErrorCustom):
        return f"An error occured while decoding {e.label}.\nError: {e.message}"
    if isinstance(e, DecoderErrorDeserialiseFailure):
        failure = f"DeserialiseFailure {e.offset} {show_string(haskell_failure_message(e))}"
        return (
            f"Deserialisation failure while decoding {e.label}.\nCBOR failed with error: {failure}"
        )
    if isinstance(e, DecoderErrorEmptyList):
        return f"Found unexpected empty list while decoding {e.label}"
    if isinstance(e, DecoderErrorLeftover):
        shown = show_string(bytes(e.leftover).decode("latin-1"))
        return f"Found unexpected leftover bytes while decoding {e.label}./nLeftover: {shown}"
    if isinstance(e, DecoderErrorSizeMismatch):
        return (
            f"Size mismatch when decoding {e.label}.\nExpected {e.expected}, but found {e.actual}."
        )
    if isinstance(e, DecoderErrorUnknownTag):
        return f"Found unknown tag {e.tag} while decoding {e.label}"
    if isinstance(e, DecoderErrorVoid):
        return "Attempted to decode Void"
    return str(e)


def _fail_with(d: Decoder, inner: DecoderError) -> None:
    """``either cborError pure``: fail ``d`` here with the text of ``inner``."""
    try:
        d.fail(build_decoder_error(inner))
    except DecoderError as outer:
        raise outer from inner


# ---------------------------------------------------------------------------
# Full decoding at a version
# ---------------------------------------------------------------------------


def decode_full_byron(
    d: Decoder, version: Version, label: str, dec: Callable[[Decoder], A], data: bytes
) -> A:
    """``toCborError (decodeFull version data)`` inside ``d``: decode all of
    ``data`` with ``dec``; a failure (``DecoderErrorDeserialiseFailure label``
    or ``DecoderErrorLeftover label``) fails ``d`` at its current offset with
    that error's ``Buildable`` text.

    Haskell: ``decodeFull'``/``decodeFullDecoder`` (LB/Decoding.hs:93-127)
    under ``toCborError`` (CB/FromCBOR.hs:635-636).
    """
    try:
        return decode_full(version, label, dec, data)
    except DecoderError as e:
        _fail_with(d, e)
        raise AssertionError("unreachable") from e


# ---------------------------------------------------------------------------
# Droppers (LB/Decoding/Drop.hs)
# ---------------------------------------------------------------------------


def drop_bytes(d: Decoder) -> None:
    """``dropBytes = void decodeBytes`` (Drop.hs:28-29)."""
    d.decode_bytes()


def drop_int32(d: Decoder) -> None:
    """``dropInt32 = void decodeInt32`` (Drop.hs:31-32)."""
    d.decode_int32()


def drop_word8(d: Decoder) -> None:
    """``dropWord8 = void decodeWord8`` (Drop.hs:64-65)."""
    d.decode_word8()


def drop_word64(d: Decoder) -> None:
    """``dropWord64 = void decodeWord64`` (Drop.hs:67-68)."""
    d.decode_word64()


def drop_list(d: Decoder, drop_elem: Callable[[Decoder], None]) -> None:
    """``dropList``: an indefinite list only, every element dropped (Drop.hs:35-38)."""
    d.decode_list_len_indef()
    while not d.decode_break_or():
        drop_elem(d)


def drop_map(
    d: Decoder, drop_key: Callable[[Decoder], None], drop_value: Callable[[Decoder], None]
) -> None:
    """``dropMap``: a definite map, no key order checked (Drop.hs:40-43)."""
    for _ in range(d.decode_map_len()):
        drop_key(d)
        drop_value(d)


def drop_set(d: Decoder, drop_elem: Callable[[Decoder], None]) -> None:
    """``dropSet``: any tag (its value is not checked), then a definite list (Drop.hs:45-49)."""
    d.decode_tag()
    for _ in range(d.decode_list_len()):
        drop_elem(d)


def drop_triple(
    d: Decoder,
    drop_a: Callable[[Decoder], None],
    drop_b: Callable[[Decoder], None],
    drop_c: Callable[[Decoder], None],
) -> None:
    """``dropTriple``: ``decodeListLenOf 3`` then the three items (Drop.hs:57-62)."""
    d.decode_list_len_of(3)
    drop_a(d)
    drop_b(d)
    drop_c(d)


# ---------------------------------------------------------------------------
# Collections
# ---------------------------------------------------------------------------


def decode_vector(d: Decoder, dec: Callable[[Decoder], A]) -> list[A]:
    """``decodeVector``: a definite list only, at every version (Decoder.hs:1130-1136)."""
    return [dec(d) for _ in range(d.decode_list_len())]


def decode_tuple(d: Decoder, n: int, body: Callable[[Decoder], A]) -> A:
    """``decodeTuple n``: ``decodeListLenOf n *> body`` below version 12 (DecCBOR.hs:297-303).

    Byron decodes at version 1, so only that branch is ported.
    """
    if d.version >= Version(12):
        raise NotImplementedError("decodeTuple at version 12 (decodeRecordNamed) is not Byron's")
    d.decode_list_len_of(n)
    return body(d)


# ---------------------------------------------------------------------------
# Canonical primitives (cborg, via LB/Decoding/Decoder.hs)
# ---------------------------------------------------------------------------


def _canonical_word(d: Decoder, limit: int, what: str) -> int:
    if d.peek_token_type() not in (TokenType.UINT, TokenType.UINT64):
        d.fail(f"expected {what}")
    t = d.read_token()  # type: ignore[attr-defined]
    if t.argument > limit:
        raise DecoderErrorDeserialiseFailure("", t.start, f"expected {what}")
    if not t.preferred:
        raise DecoderErrorDeserialiseFailure("", t.start, f"non-canonical {what}")
    return t.argument  # type: ignore[no-any-return]


def decode_word8_canonical(d: Decoder) -> int:
    """``decodeWord8Canonical`` (Decoder.hs:1692-1694): a shortest-form word8."""
    return _canonical_word(d, 0xFF, "word8")


def decode_word32_canonical(d: Decoder) -> int:
    """``decodeWord32Canonical`` (Decoder.hs:1676-1678): a shortest-form word32."""
    return _canonical_word(d, 0xFFFFFFFF, "word32")


def decode_bytes_canonical(d: Decoder) -> bytes:
    """``decodeBytesCanonical`` (Decoder.hs:1391-1393): a definite byte string
    whose length head is in shortest form.
    """
    if d.peek_token_type() is not TokenType.BYTES:
        d.fail("expected bytes")
    t = d.read_token()  # type: ignore[attr-defined]
    if not t.preferred:
        raise DecoderErrorDeserialiseFailure("", t.start, "non-canonical byte string")
    return bytes(t.value)


# ---------------------------------------------------------------------------
# Nested CBOR (LB/Decoding.hs:213-240, CC/CBOR.hs:96-110)
# ---------------------------------------------------------------------------


def decode_nested_cbor_bytes(d: Decoder) -> bytes:
    """``tag24(bytes)``, the bytes not decoded.

    ``decodeNestedCborTag``: any tag other than 24 is ``DecoderErrorUnknownTag
    "decodeNestedCborTag"``; then ``decodeBytes`` (definite at Byron's
    version). Haskell: ``decodeNestedCborBytes`` (LB/Decoding.hs:213-240), which
    is ``decodeUnknownCborDataItem`` (CC/CBOR.hs:108-110).
    """
    t = d.decode_tag()
    if t != 24:
        raise DecoderErrorUnknownTag("decodeNestedCborTag", t)
    return d.decode_bytes()


def decode_known_cbor_data_item(d: Decoder, label: str, dec: Callable[[Decoder], A]) -> A:
    """``tag24(bytes)`` with ``bytes`` decoded in full by ``dec`` at ``d``'s version.

    ``label`` is ``label (Proxy @a)`` (``show (typeRep @a)``), the label of the
    inner ``decodeFull'`` failure. Haskell: ``decodeKnownCborDataItem =
    decodeNestedCbor`` (CC/CBOR.hs:96-100, LB/Decoding.hs:222-227).
    """
    data = decode_nested_cbor_bytes(d)
    return decode_full_byron(d, d.version, label, dec, data)


def decode_crc_protected(d: Decoder, type_label: str, dec: Callable[[Decoder], A]) -> A:
    """``[tag24(body), crc32]``: the CRC is checked before ``body`` is decoded.

    ``enforceSize ("decodeCrcProtected: " <> show (typeOf (Proxy :: Proxy a))) 2``;
    the body is ``decodeUnknownCborDataItem``; the expected CRC a ``Word32``;
    a mismatch fails with ``decodeCrcProtected, expected CRC <e> was not the
    computed one, which was <a>``; then ``decodeFull' byronProtVer body``.
    ``type_label`` is ``show (typeRep @a)`` (the ``decodeFull'`` label; the
    size label shows the ``Proxy``).

    Haskell: ``decodeCrcProtected`` (CC/CBOR.hs:125-140); ``crc32`` is the
    zlib CRC-32 (``Data.Digest.CRC32``).
    """
    n = d.decode_list_len()
    match_size(f"decodeCrcProtected: Proxy * {type_label}", 2, n)
    body = decode_nested_cbor_bytes(d)
    expected = d.decode_word32()
    actual = zlib.crc32(body)
    if actual != expected:
        d.fail(
            f"decodeCrcProtected, expected CRC {expected} was not the computed one, "
            f"which was {actual}"
        )
    return decode_full_byron(d, BYRON_PROT_VER, type_label, dec, body)
