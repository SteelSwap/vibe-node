"""Versioned CBOR decoding: the contract for ``Cardano.Ledger.Binary.Decoding``.

This module is the M7 contract (rework plan §2.2, S1 row) for the strict,
version-indexed decoder of cardano-ledger-binary. Module m7.1.1
(binary-decoder) filled the stubs in place: the concrete ``Decoder``
(``VersionedDecoder``) and the ledger-binary combinators (``decode_set``,
``decode_map``, ``decode_record_named``, ``decode_sparse_keyed``, ...) live in
the implementation module ``vibe.cardano.binary.decoder``, on top of the
cborg token reader ``vibe.cardano.binary.reader``. Every consumer imports the
names below from this path.

Haskell counterparts (11.2.4 pins, ``vendor/`` paths):

* ``Cardano.Ledger.Binary.Decoding``:
  vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs
* ``Cardano.Ledger.Binary.Decoding.Decoder``:
  vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs
* ``Cardano.Ledger.Binary.Decoding.Annotated``:
  vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Annotated.hs
* ``Cardano.Ledger.Binary.Version``:
  vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs
* ``Cardano.Binary.FromCBOR.DecoderError``:
  vendor/cardano-base/cardano-binary/src/Cardano/Binary/FromCBOR.hs

Key fact: every ledger type is decoded at its era's ``eraProtVerLow``
(``ERA_PROT_VER_LOW``), never at the chain's current protocol version
(``Cardano.Ledger.Core.Era.eraDecoder``,
vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/Era.hs:259-265).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from enum import Enum
from types import MappingProxyType
from typing import NewType, NoReturn, Protocol, TypeVar

__haskell_api__ = "Cardano.Ledger.Binary.Decoding"

T = TypeVar("T")

# ---------------------------------------------------------------------------
# Version
# ---------------------------------------------------------------------------

Version = NewType("Version", int)
"""A decoder/encoder version: the protocol major version the bytes are read at.

Haskell: ``Cardano.Ledger.Binary.Version.Version`` (``newtype Version = Version Word32``),
vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs:55.
"""

MIN_VERSION = Version(0)
"""Haskell: ``type MinVersion = 0`` (Version.hs:59)."""

MAX_VERSION = Version(13)
"""Haskell: ``type MaxVersion = 13`` (Version.hs:63)."""

ERA_PROT_VER_LOW: Mapping[str, Version] = MappingProxyType(
    {
        "Byron": Version(0),
        "Shelley": Version(2),
        "Allegra": Version(3),
        "Mary": Version(4),
        "Alonzo": Version(5),
        "Babbage": Version(7),
        "Conway": Version(9),
        "Dijkstra": Version(12),
    }
)
"""The lowest protocol version of each era, keyed by Haskell era name.

Every ledger type of an era is decoded and memoized at this version
(``eraProtVerLow``), so a Conway tx is always read at version 9 even when the
chain is at protocol version 10 or 11.

Haskell: ``Cardano.Ledger.Core.Era.eraProtVerLow``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core/Era.hs:182-183);
the values are the ``type ProtVerLow`` instances in
vendor/cardano-ledger/libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:87-140.
The era index type itself (``CardanoEra``) is consensus's (m7.3.2); this table is
keyed by name so the contract does not depend on it.
"""


def mk_version(v: int) -> Version:
    """Construct a ``Version``, failing outside ``[MIN_VERSION, MAX_VERSION]``.

    Haskell: ``Cardano.Ledger.Binary.Version.mkVersion`` (Version.hs:101-108) and
    ``mkVersion32`` (Version.hs:111-116).

    Raises:
        ValueError: if ``v`` is not a supported version number.
    """
    if not MIN_VERSION <= v <= MAX_VERSION:
        raise ValueError(
            f"Unsupported version value: {v}. Expected value in bounds: "
            f"[{MIN_VERSION}, {MAX_VERSION}]"
        )
    return Version(v)


# ---------------------------------------------------------------------------
# DecoderError
# ---------------------------------------------------------------------------


class DecoderError(Exception):
    """Base of the decoder error hierarchy; one subclass per Haskell constructor.

    Differential tests compare the error *class* with the Haskell constructor,
    so every subclass maps to exactly one constructor. ``str(e)`` is Haskell's
    text for the error: its ``Buildable`` rendering (:func:`build_decoder_error`),
    which is what ``cborError`` hands to ``fail`` when the error is raised
    inside a decoder. ``show_decoder_error`` gives the derived ``Show`` form
    that an ``Either DecoderError a`` prints.

    Haskell: ``Cardano.Binary.FromCBOR.DecoderError``
    (vendor/cardano-base/cardano-binary/src/Cardano/Binary/FromCBOR.hs:105-116).
    """

    label: str

    def __init__(self, label: str, detail: str = "") -> None:
        self.label = label
        super().__init__(f"{label}: {detail}" if detail else label)

    def __str__(self) -> str:
        return build_decoder_error(self)


class DecoderErrorCanonicityViolation(DecoderError):
    """Haskell: ``DecoderErrorCanonicityViolation Text`` (FromCBOR.hs:106)."""


class DecoderErrorCustom(DecoderError):
    """Haskell: ``DecoderErrorCustom Text Text``: a validation failure (FromCBOR.hs:108)."""

    def __init__(self, label: str, message: str) -> None:
        self.message = message
        super().__init__(label, message)


class DecoderErrorDeserialiseFailure(DecoderError):
    """A token-level failure from the CBOR reader.

    Haskell: ``DecoderErrorDeserialiseFailure Text DeserialiseFailure``
    (FromCBOR.hs:109); cborg's ``DeserialiseFailure`` carries the byte offset and
    a message.
    """

    def __init__(self, label: str, offset: int, message: str) -> None:
        self.offset = offset
        self.message = message
        super().__init__(label, f"at byte {offset}: {message}")


class DecoderErrorEmptyList(DecoderError):
    """Haskell: ``DecoderErrorEmptyList Text`` (FromCBOR.hs:110)."""


class DecoderErrorLeftover(DecoderError):
    """Trailing bytes after a full decode.

    Haskell: ``DecoderErrorLeftover Text ByteString`` (FromCBOR.hs:111), raised by
    ``decodeFullDecoder`` (Decoding.hs:120-126).
    """

    def __init__(self, label: str, leftover: bytes) -> None:
        self.leftover = leftover
        super().__init__(label, f"{len(leftover)} leftover bytes")


class DecoderErrorSizeMismatch(DecoderError):
    """Haskell: ``DecoderErrorSizeMismatch Text Int Int`` (expected, actual) (FromCBOR.hs:113)."""

    def __init__(self, label: str, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(label, f"expected size {expected}, got {actual}")


class DecoderErrorUnknownTag(DecoderError):
    """Haskell: ``DecoderErrorUnknownTag Text Word`` (FromCBOR.hs:114)."""

    def __init__(self, label: str, tag: int) -> None:
        self.tag = tag
        super().__init__(label, f"unknown tag {tag}")


class DecoderErrorVoid(DecoderError):
    """Haskell: ``DecoderErrorVoid`` (FromCBOR.hs:115)."""

    def __init__(self) -> None:
        super().__init__("Void")


def _show_bytes(b: bytes | bytearray | memoryview) -> str:
    """``show`` of a strict ``ByteString``: the bytes as a ``Char8`` string literal.

    Haskell: bytestring ``Data.ByteString.Internal``
    ``showsPrec p ps = showsPrec p (unpackChars ps)``.
    """
    from vibe.cardano.binary.term_show import show_string

    return show_string(bytes(b).decode("latin-1"))


def build_decoder_error(e: DecoderError) -> str:
    """Haskell's ``Buildable DecoderError`` text, every constructor.

    This is the text a ``DecoderError`` raised inside a decoder carries
    (``cborError = fail . formatToString build``), so it is also the message of
    the ``DeserialiseFailure`` that ``decode_full_decoder`` reports for it.
    ``DecoderErrorDeserialiseFailure`` shows cborg's ``DeserialiseFailure
    offset message`` with the derived ``Show`` (the message as a Haskell string
    literal); ``DecoderErrorLeftover`` shows the strict ``ByteString`` (a
    ``Char8`` string literal) and keeps Haskell's ``./n`` typo; and ``occured``
    is Haskell's spelling.

    Haskell: ``instance Buildable DecoderError``
    (vendor/cardano-base/cardano-binary/src/Cardano/Binary/FromCBOR.hs:131-183);
    ``cborError = fail . formatToString build`` (FromCBOR.hs:638-640, re-exported by
    Cardano.Ledger.Binary.Decoding.Decoder).
    """
    from vibe.cardano.binary.term_show import show_string

    if isinstance(e, DecoderErrorCanonicityViolation):
        return f"Canonicity violation while decoding {e.label}"
    if isinstance(e, DecoderErrorCustom):
        return f"An error occured while decoding {e.label}.\nError: {e.message}"
    if isinstance(e, DecoderErrorDeserialiseFailure):
        failure = f"DeserialiseFailure {e.offset} {show_string(e.message)}"
        return (
            f"Deserialisation failure while decoding {e.label}.\nCBOR failed with error: {failure}"
        )
    if isinstance(e, DecoderErrorEmptyList):
        return f"Found unexpected empty list while decoding {e.label}"
    if isinstance(e, DecoderErrorLeftover):
        shown = _show_bytes(e.leftover)
        return f"Found unexpected leftover bytes while decoding {e.label}./nLeftover: {shown}"
    if isinstance(e, DecoderErrorSizeMismatch):
        return (
            f"Size mismatch when decoding {e.label}.\nExpected {e.expected}, but found {e.actual}."
        )
    if isinstance(e, DecoderErrorUnknownTag):
        return f"Found unknown tag {e.tag} while decoding {e.label}"
    if isinstance(e, DecoderErrorVoid):
        return "Attempted to decode Void"
    return Exception.__str__(e)


def _show_int(n: int) -> str:
    # GHC.Show ``showsPrec 11`` of an ``Int``/``Word``: a negative value in parentheses.
    return f"({n})" if n < 0 else str(n)


def show_decoder_error(e: DecoderError) -> str:
    """Haskell's derived ``Show DecoderError`` text, as the oracles print an error.

    Each field is shown at precedence 11: ``Text`` and the ``ByteString`` as
    string literals, ``Int``/``Word`` in decimal, cborg's ``DeserialiseFailure``
    (``data DeserialiseFailure = DeserialiseFailure ByteOffset String deriving
    Show``) in parentheses.

    Haskell: ``deriving (Eq, Show)`` on ``DecoderError``
    (vendor/cardano-base/cardano-binary/src/Cardano/Binary/FromCBOR.hs:105-116);
    cborg ``Codec.CBOR.Read.DeserialiseFailure``.
    """
    from vibe.cardano.binary.term_show import show_string

    lbl = show_string(e.label)
    if isinstance(e, DecoderErrorCanonicityViolation):
        return f"DecoderErrorCanonicityViolation {lbl}"
    if isinstance(e, DecoderErrorCustom):
        return f"DecoderErrorCustom {lbl} {show_string(e.message)}"
    if isinstance(e, DecoderErrorDeserialiseFailure):
        failure = f"DeserialiseFailure {_show_int(e.offset)} {show_string(e.message)}"
        return f"DecoderErrorDeserialiseFailure {lbl} ({failure})"
    if isinstance(e, DecoderErrorEmptyList):
        return f"DecoderErrorEmptyList {lbl}"
    if isinstance(e, DecoderErrorLeftover):
        return f"DecoderErrorLeftover {lbl} {_show_bytes(e.leftover)}"
    if isinstance(e, DecoderErrorSizeMismatch):
        return f"DecoderErrorSizeMismatch {lbl} {_show_int(e.expected)} {_show_int(e.actual)}"
    if isinstance(e, DecoderErrorUnknownTag):
        return f"DecoderErrorUnknownTag {lbl} {_show_int(e.tag)}"
    if isinstance(e, DecoderErrorVoid):
        return "DecoderErrorVoid"
    return Exception.__str__(e)


# ---------------------------------------------------------------------------
# Fixed-size values
# ---------------------------------------------------------------------------

#: ``show (typeRep ...)`` of the fixed-size types whose ``rawDecodeFixedSized``
#: runs ``guardFixedSized``: an Ed25519 key and signature (``PinnedSizedBytes``,
#: ``psbFromByteStringM``, cardano-base PinnedSizedBytes.hs:259-269), a Praos VRF
#: key and proof (cardano-crypto-praos VRF/Praos.hs:281-305), and the mainnet KES
#: signature, ``Sum6KES Ed25519DSIGN Blake2b_256`` with its synonyms expanded, whose
#: ``rawDecodeFixedSized`` is the ``FixedSizeCodec (SigKES (SumKES h d))`` instance's
#: (KES/Sum.hs:323-341). A hash, and a ``SumKES`` verification key (a hash,
#: ``hashFromByteStringM``, KES/Sum.hs:317-321), take ``None``.
ED25519_VKEY_TYPE = "PinnedSizedBytes 32"
ED25519_SIG_TYPE = "PinnedSizedBytes 64"
PRAOS_VRF_VKEY_TYPE = "VerKey"
PRAOS_VRF_PROOF_TYPE = "Proof"
SUM6_KES_SIG_TYPE = (
    "SigKES (SumKES Blake2b_256 (SumKES Blake2b_256 (SumKES Blake2b_256 (SumKES Blake2b_256"
    " (SumKES Blake2b_256 (SumKES Blake2b_256 (SingleKES Ed25519DSIGN)))))))"
)


def fixed_size_failure(expected: int, actual: int, type_name: str | None = None) -> str:
    """Haskell's ``fail`` text for a fixed-size value of the wrong length.

    * ``type_name=None``: ``packedBytesSizeGuard`` (``PackedBytes n``, so every
      ``Hash``): ``Number of bytes mismatch. Expected N number of bytes, but got M``
      (cardano-base cardano-crypto-class PackedBytes/Internal.hs:391-405).
    * otherwise ``guardFixedSized``: ``<type>: wrong length, expected N bytes but
      got M`` (cardano-base cardano-binary Cardano/Binary/FixedSizeCodec.hs:31-49),
      ``<type>`` being ``show (typeRep (Proxy @a))``; the ``*_TYPE`` constants
      above name the ones the ledger and the headers decode.
    """
    if type_name is None:
        return f"Number of bytes mismatch. Expected {expected} number of bytes, but got {actual}"
    return f"{type_name}: wrong length, expected {expected} bytes but got {actual}"


# ---------------------------------------------------------------------------
# Decoder
# ---------------------------------------------------------------------------


class TokenType(Enum):
    """The type of the next CBOR token, as ``peekTokenType`` reports it.

    Haskell: cborg ``Codec.CBOR.Decoding.TokenType`` (cborg is a Hackage
    dependency of cardano-ledger-binary and is not vendored), returned by
    ``Cardano.Ledger.Binary.Decoding.Decoder.peekTokenType`` (Decoder.hs:1720).
    """

    UINT = "TypeUInt"
    UINT64 = "TypeUInt64"
    NINT = "TypeNInt"
    NINT64 = "TypeNInt64"
    INTEGER = "TypeInteger"
    FLOAT16 = "TypeFloat16"
    FLOAT32 = "TypeFloat32"
    FLOAT64 = "TypeFloat64"
    BYTES = "TypeBytes"
    BYTES_INDEF = "TypeBytesIndef"
    STRING = "TypeString"
    STRING_INDEF = "TypeStringIndef"
    LIST_LEN = "TypeListLen"
    LIST_LEN64 = "TypeListLen64"
    LIST_LEN_INDEF = "TypeListLenIndef"
    MAP_LEN = "TypeMapLen"
    MAP_LEN64 = "TypeMapLen64"
    MAP_LEN_INDEF = "TypeMapLenIndef"
    TAG = "TypeTag"
    TAG64 = "TypeTag64"
    BOOL = "TypeBool"
    NULL = "TypeNull"
    SIMPLE = "TypeSimple"
    BREAK = "TypeBreak"
    INVALID = "TypeInvalid"


class Decoder(Protocol):
    """A CBOR token reader that knows the version it decodes at.

    Mirrors ``newtype Decoder s a = Decoder (Maybe BSL.ByteString -> Version ->
    C.Decoder s a)`` (Decoder.hs:299-301): a cborg decoder plus the version and
    (for annotated decoding) the full input. Every primitive below enforces the
    same acceptance rules as its Haskell namesake at ``self.version``.

    Haskell: ``Cardano.Ledger.Binary.Decoding.Decoder``,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs.
    """

    @property
    def version(self) -> Version:
        """Haskell: ``getDecoderVersion`` (Decoder.hs:393-394)."""
        ...

    def offset(self) -> int:
        """Byte offset of the next token. Haskell: ``peekByteOffset`` (Decoder.hs:1716-1717)."""
        ...

    def peek_token_type(self) -> TokenType:
        """Haskell: ``peekTokenType`` (Decoder.hs:1720)."""
        ...

    def peek_available(self) -> int:
        """Bytes left in the input. Haskell: ``peekAvailable`` (Decoder.hs:1712-1713)."""
        ...

    def fail(self, message: str) -> NoReturn:
        """Abort the decode with ``message``, like ``fail`` in a cborg decoder.

        ``decode_full_decoder`` reports it as ``DecoderErrorDeserialiseFailure``.
        """
        ...

    def decode_word(self) -> int:
        """Haskell: ``decodeWord`` (Decoder.hs:1660)."""
        ...

    def decode_word8(self) -> int:
        """Haskell: ``decodeWord8`` (Decoder.hs:1688)."""
        ...

    def decode_word16(self) -> int:
        """Haskell: ``decodeWord16`` (Decoder.hs:1664)."""
        ...

    def decode_word32(self) -> int:
        """Haskell: ``decodeWord32`` (Decoder.hs:1672)."""
        ...

    def decode_word64(self) -> int:
        """Haskell: ``decodeWord64`` (Decoder.hs:1680)."""
        ...

    def decode_word_canonical(self) -> int:
        """Haskell: ``decodeWordCanonical`` (Decoder.hs:1696)."""
        ...

    def decode_neg_word(self) -> int:
        """Major type 1; the raw argument ``n`` of ``-1 - n``. Haskell: ``decodeNegWord`` (Decoder.hs:1515)."""
        ...

    def decode_int(self) -> int:
        """Haskell: ``decodeInt`` (Decoder.hs:1419)."""
        ...

    def decode_int8(self) -> int:
        """Haskell: ``decodeInt8`` (Decoder.hs:1447)."""
        ...

    def decode_int16(self) -> int:
        """Haskell: ``decodeInt16`` (Decoder.hs:1423)."""
        ...

    def decode_int32(self) -> int:
        """Haskell: ``decodeInt32`` (Decoder.hs:1431)."""
        ...

    def decode_int64(self) -> int:
        """Haskell: ``decodeInt64`` (Decoder.hs:1439)."""
        ...

    def decode_integer(self) -> int:
        """Haskell: ``decodeInteger``, including bignum tags 2/3 (Decoder.hs:1459)."""
        ...

    def decode_natural(self) -> int:
        """Haskell: ``decodeNatural`` (Decoder.hs:1463)."""
        ...

    def decode_float(self) -> float:
        """Half or single precision. Haskell: ``decodeFloat`` (Decoder.hs:1407)."""
        ...

    def decode_double(self) -> float:
        """Haskell: ``decodeDouble`` (Decoder.hs:1399)."""
        ...

    def decode_bytes(self) -> bytes:
        """Definite-length bytes below version 12, either form from 12.

        Haskell: ``decodeBytes`` (Decoder.hs:358-363).
        """
        ...

    def decode_byte_array(self) -> bytes:
        """A ``ShortByteString`` / ``ByteArray``: definite below version 12, either form from 12.

        Fails with cborg's ``expected string`` where :meth:`decode_bytes` says
        ``expected bytes``.

        Haskell: ``decodeByteArray`` (Decoder.hs:1379-1384).
        """
        ...

    def decode_bytes_indef(self) -> None:
        """The ``0x5f`` start of an indefinite byte string. Haskell: ``decodeBytesIndef`` (Decoder.hs:1395)."""
        ...

    def decode_string(self) -> str:
        """Definite-length text below version 12, either form from 12.

        Haskell: ``decodeString`` (Decoder.hs:1555-1560).
        """
        ...

    def decode_list_len(self) -> int:
        """Haskell: ``decodeListLen`` (Decoder.hs:1475)."""
        ...

    def decode_list_len_of(self, n: int) -> None:
        """A definite array header of exactly ``n``. Haskell: ``decodeListLenOf`` (Decoder.hs:1491)."""
        ...

    def decode_list_len_indef(self) -> None:
        """The ``0x9f`` start of an indefinite array. Haskell: ``decodeListLenIndef`` (Decoder.hs:1487)."""
        ...

    def decode_list_len_or_indef(self) -> int | None:
        """``None`` for an indefinite list. Haskell: ``decodeListLenOrIndef`` (Decoder.hs:1495)."""
        ...

    def decode_map_len(self) -> int:
        """Haskell: ``decodeMapLen`` (Decoder.hs:1499)."""
        ...

    def decode_map_len_indef(self) -> None:
        """The ``0xbf`` start of an indefinite map. Haskell: ``decodeMapLenIndef`` (Decoder.hs:1507)."""
        ...

    def decode_map_len_or_indef(self) -> int | None:
        """``None`` for an indefinite map. Haskell: ``decodeMapLenOrIndef`` (Decoder.hs:1511)."""
        ...

    def decode_break_or(self) -> bool:
        """Consume a break token if present. Haskell: ``decodeBreakOr`` (Decoder.hs:1372)."""
        ...

    def decode_string_indef(self) -> None:
        """The ``0x7f`` start of an indefinite text string. Haskell: ``decodeStringIndef`` (Decoder.hs:1567)."""
        ...

    def decode_tag(self) -> int:
        """Haskell: ``decodeTag`` (Decoder.hs:1632)."""
        ...

    def decode_tag64(self) -> int:
        """Haskell: ``decodeTag64`` (Decoder.hs:1636)."""
        ...

    def decode_null(self) -> None:
        """Haskell: ``decodeNull`` (Decoder.hs:1531)."""
        ...

    def decode_bool(self) -> bool:
        """Haskell: ``decodeBool`` (Decoder.hs:1368)."""
        ...

    def decode_simple(self) -> int:
        """Haskell: ``decodeSimple`` (Decoder.hs:1543)."""
        ...

    def decode_fixed_sized(self, size: int, type_name: str | None = None) -> bytes:
        """Bytes of exactly ``size`` octets (keys, signatures, hashes).

        A wrong length fails with the type's ``rawDecodeFixedSized`` text: a hash's
        (``type_name=None``) or ``guardFixedSized``'s for ``type_name``
        (:func:`fixed_size_failure`).

        Haskell: ``decodeFixedSized`` = ``rawDecodeFixedSized =<< decodeBytes``
        (Decoder.hs:365-366).
        """
        ...

    def with_slice(self, f: Callable[[Decoder], T]) -> tuple[T, bytes]:
        """Run ``f`` and also return the exact input bytes it consumed.

        This is how original bytes reach ``MemoBytes``: Haskell's ``withSlice``
        returns an ``Annotator BSL.ByteString`` that is later applied to the full
        input; here the full input is in hand, so the slice is returned directly.

        Haskell: ``Cardano.Ledger.Binary.Decoding.Annotated.withSlice``
        (Annotated.hs:227-233).
        """
        ...

    def from_plain_decoder(self, plain: Callable[[bytes, int], tuple[T, int]]) -> T:
        """Run a plain, unversioned decoder at the current offset.

        ``plain(data, offset)`` reads one value of the input starting at
        ``offset`` and returns it with the offset just past it; the decoder then
        continues from there. This is how a codec written outside
        cardano-ledger-binary (plutus-core's ``decodeData``) runs inside a
        ledger decode.

        Haskell: ``fromPlainDecoder d = Decoder (\\_ _ -> d)``
        (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:325-329).
        """
        ...

    def if_version_at_least(
        self, at_least: Version, newer: Callable[[], T], older: Callable[[], T]
    ) -> T:
        """Run ``newer`` if ``self.version >= at_least``, else ``older``.

        Haskell: ``ifDecoderVersionAtLeast`` (Decoder.hs:411-424).
        """
        ...


Annotator = Callable[[bytes], T]
"""A value that still needs the full input bytes to be built.

Haskell: ``newtype Annotator a = Annotator {runAnnotator :: FullByteString ->
Either DecoderError a}`` (Annotated.hs:196). Python decoders can usually take
slices eagerly through ``Decoder.with_slice``; ``Annotator`` remains for
``decode_full_annotator``.
"""


# ---------------------------------------------------------------------------
# Full decoding
# ---------------------------------------------------------------------------


def decode_full_decoder(
    version: Version, label: str, decoder: Callable[[Decoder], T], data: bytes
) -> T:
    """Decode all of ``data`` at ``version`` with ``decoder``.

    Trailing bytes raise ``DecoderErrorLeftover``; a token-level failure raises
    ``DecoderErrorDeserialiseFailure`` labelled ``label``.

    Haskell: ``Cardano.Ledger.Binary.Decoding.decodeFullDecoder``
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding.hs:109-127).
    """
    from vibe.cardano.binary.decoder import decode_full

    return decode_full(version, label, decoder, data)


def decode_full_annotator(
    version: Version, label: str, decoder: Callable[[Decoder], Annotator[T]], data: bytes
) -> T:
    """Decode all of ``data``, then run the resulting annotator on ``data``.

    Errors raised by the annotator itself propagate unchanged (Haskell's
    ``runAnnotator`` returns its ``DecoderError`` as is).

    Haskell: ``Cardano.Ledger.Binary.Decoding.decodeFullAnnotator``
    (Decoding.hs:171-179).
    """
    return decode_full_decoder(version, label, decoder, data)(data)


def decode_nested_cbor_bytes(d: Decoder) -> bytes:
    """Strip tag 24 and return the enclosed bytes unchanged.

    A tag other than 24 raises ``DecoderErrorUnknownTag``.

    Haskell: ``decodeNestedCborTag`` / ``decodeNestedCborBytes`` (Decoding.hs:213-217,
    238-239).
    """
    t = d.decode_tag()
    if t != 24:
        raise DecoderErrorUnknownTag("decodeNestedCborTag", t)
    return d.decode_bytes()


def decode_nested_cbor(
    d: Decoder, f: Callable[[Decoder], T], label: str = "decodeNestedCbor"
) -> T:
    """Decode a tag-24 CBOR-in-CBOR item with ``f``, consuming the inner bytes in full.

    The inner decode runs at the outer decoder's version.

    A failure of the inner decode (including leftover inner bytes) fails the
    outer decode with that error's ``Buildable`` text (Haskell: ``either
    cborError pure``). ``label`` is the inner ``decodeFull'``'s: the inner
    type's ``label`` (``DecCBOR``'s default is its ``typeRep``, e.g. ``Int``).

    Haskell: ``Cardano.Ledger.Binary.Decoding.decodeNestedCbor`` (Decoding.hs:222-226),
    ``decodeFull`` (Decoding.hs:93-95), ``DecCBOR``'s default ``label`` (DecCBOR.hs:125-126).
    """
    inner = decode_nested_cbor_bytes(d)
    try:
        return decode_full_decoder(d.version, label, f, inner)
    except DecoderError as e:
        d.fail(str(e))
