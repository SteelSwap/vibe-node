"""Plutus data as the ledger holds it: ``Cardano.Ledger.Plutus.Data``.

Ports cardano-ledger-core 1.23 (the cardano-node 11.2.4 package set),
``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Data.hs``
(written ``Data.hs`` below). The ``Data`` *value* and its CBOR codec are
plutus-core's (``PlutusCore.Data``), owned by the uplc fork and reached only
through :mod:`vibe.cardano.core_types` (Elder's decision 5, 2026-12-23: the
value is always decoded by uplc). This module adds what the ledger wraps
around it:

* :class:`Data`: ``newtype Data era = MkData (MemoBytes (PlutusData era))``
  (Data.hs:111-113), the value with the bytes it was received in. Witness
  datums and redeemers are this type.
* :class:`BinaryData`: ``newtype BinaryData era = BinaryData ShortByteString``
  (Data.hs:211-213), only the bytes, checked once by :func:`make_binary_data`.
  Inline datums in outputs are this type: the UTxO keeps bytes, not values.
* the ``Datum`` sum of an output (``NoDatum | DatumHash | Datum``, Data.hs:272-276).
* :func:`hash_data` and :func:`hash_binary_data`: Blake2b-256 of the original
  bytes (``hashAnnotated``, Data.hs:254-260), never of a re-encoding.

Haskell's phantom ``era`` is not modelled: the bytes do not depend on it.
``mkMemoizedEra`` writes them with plutus-core's ``encodeData``, which has no
version (``EncCBOR (PlutusData era)`` is ``fromPlainEncoding``, Data.hs:96-97).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from vibe.cardano.binary.coders import invalid_key
from vibe.cardano.binary.decoder import decode_record_sum
from vibe.cardano.binary.decoding import (
    Decoder,
    DecoderErrorDeserialiseFailure,
    decode_nested_cbor_bytes,
)
from vibe.cardano.binary.encoder import Encoder, encode_nested_cbor_bytes
from vibe.cardano.binary.memo_bytes import MemoBytes, SafeHash, hash_annotated
from vibe.cardano.core_types import (
    DataDecodeError,
    PlutusData,
    data_eq,
    decode_data,
    decode_data_at,
    encode_data,
)
from vibe.cardano.ledger.core.keys import DataHash

__all__ = [
    "NO_DATUM",
    "BinaryData",
    "Data",
    "Datum",
    "DatumHash",
    "InlineDatum",
    "InvalidBinaryData",
    "NoDatum",
    "binary_data_to_data",
    "data_to_binary_data",
    "datum_data_hash",
    "dec_binary_data",
    "dec_data",
    "dec_datum",
    "dec_plutus_data",
    "decode_binary_data",
    "enc_datum",
    "hash_binary_data",
    "hash_data",
    "make_binary_data",
    "mk_data",
    "mk_hashed_datum",
    "mk_inline_datum",
    "un_data",
]

_HASH32: Final = 32


# ---------------------------------------------------------------------------
# PlutusData era: the plutus-core codec inside a ledger decode (Data.hs:93-103)
# ---------------------------------------------------------------------------


def _plain_decode_data(data: bytes, offset: int) -> tuple[PlutusData, int]:
    try:
        return decode_data_at(data, offset)
    except DataDecodeError as e:
        # cborg's DeserialiseFailure, at the offset of the failing token.
        raise DecoderErrorDeserialiseFailure(
            "", offset if e.offset is None else e.offset, e.message
        ) from e


def dec_plutus_data(d: Decoder) -> PlutusData:
    """One plutus-core ``Data`` value at the decoder's position.

    Haskell: ``instance DecCBOR (PlutusData era)`` =
    ``fromPlainDecoder Cborg.decode`` (Data.hs:99-100), where ``Cborg.decode``
    is plutus-core's ``decodeData`` (the uplc fork's ``decode_data_at``,
    through the core-types facade). The decoder version plays no part: the
    64-byte chunk limit, the bignum rules and the constructor tags are
    plutus-core's at every protocol version.
    """
    return d.from_plain_decoder(_plain_decode_data)


# ---------------------------------------------------------------------------
# Data era (Data.hs:111-205)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class Data:
    """A Plutus datum or redeemer with the bytes it was decoded from.

    Haskell: ``newtype Data era = MkData (MemoBytes (PlutusData era))``
    (Data.hs:111-113). ``Eq`` is ``MemoBytes``'s: the bytes and the value
    (MemoBytes/Internal.hs:183-185), the value compared with Haskell's derived
    ``Eq Data`` (:func:`~vibe.cardano.core_types.data_eq`).

    Attributes:
        memo: The ``MemoBytes`` (``getMemoBytes``); its ``raw_type`` is the
            plutus-core value.
    """

    memo: MemoBytes[PlutusData]

    @property
    def original_bytes(self) -> bytes:
        """``originalBytes`` (``SafeToHash``, derived through ``MemoBytes``)."""
        return self.memo.original_bytes

    @property
    def value(self) -> PlutusData:
        """``getPlutusData`` / ``unData`` (Data.hs:193-197, 204-205)."""
        return self.memo.raw_type

    def enc_cbor(self, e: Encoder) -> None:
        """The memoized bytes, unchanged (``EncCBOR (Data era)``, Data.hs:115-116)."""
        e.encode_pre_encoded(self.memo.original_bytes)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Data):
            return NotImplemented
        return self.memo.original_bytes == other.memo.original_bytes and data_eq(
            self.memo.raw_type, other.memo.raw_type
        )

    def __hash__(self) -> int:
        return hash(self.memo.original_bytes)


def dec_data(d: Decoder) -> Data:
    """Decode a ``Data`` and memoize the exact slice it came from.

    Haskell: ``deriving via Mem (PlutusData era) instance DecCBOR (Annotator
    (Data era))`` (Data.hs:121-125): ``decodeMemoized`` over
    :func:`dec_plutus_data`.
    """
    value, raw = d.with_slice(dec_plutus_data)
    return Data(MemoBytes(value, raw))


def mk_data(value: PlutusData) -> Data:
    """Build a ``Data`` from a value, memoizing ``encodeData`` of it.

    Haskell: the ``Data`` pattern's builder, ``mkMemoizedEra @era . PlutusData``
    (Data.hs:186-190); ``EncCBOR (PlutusData era)`` is plutus-core's
    ``encodeData`` at every version (Data.hs:96-97).
    """
    return Data(MemoBytes(value, encode_data(value)))


def un_data(d: Data) -> PlutusData:
    """Haskell: ``unData`` / ``getPlutusData`` (Data.hs:193-197, 204-205)."""
    return d.memo.raw_type


def hash_data(d: Data) -> DataHash:
    """Blake2b-256 of the datum's original bytes.

    Haskell: ``hashData = hashAnnotated`` (Data.hs:259-260), through
    ``HashAnnotated (Data era) EraIndependentData`` = ``getMemoSafeHash``
    (Data.hs:131-132).
    """
    return DataHash(d.memo.safe_hash())


# ---------------------------------------------------------------------------
# BinaryData era (Data.hs:207-260)
# ---------------------------------------------------------------------------


class InvalidBinaryData(ValueError):
    """``makeBinaryData`` returned ``Left``: the bytes are not one plutus-core ``Data``."""


@dataclass(frozen=True, slots=True)
class BinaryData:
    """An inline datum: only its bytes, which are known to decode as ``Data``.

    Haskell: ``newtype BinaryData era = BinaryData ShortByteString``
    (Data.hs:211-213); its constructor is not exported, so build one with
    :func:`make_binary_data` (which checks the bytes) or
    :func:`data_to_binary_data`. ``Eq``/``Ord`` are the bytes'.
    """

    binary: bytes

    @property
    def original_bytes(self) -> bytes:
        """``originalBytes`` (``SafeToHash``, newtype-derived from ``ShortByteString``)."""
        return self.binary

    def enc_cbor(self, e: Encoder) -> None:
        """``encodeTag 24 <> encCBOR sbs`` (Data.hs:217-218)."""
        encode_nested_cbor_bytes(e, self.binary)


def make_binary_data(sbs: bytes) -> BinaryData:
    """Check that ``sbs`` is exactly one plutus-core ``Data`` and keep the bytes.

    Haskell: ``makeBinaryData`` (Data.hs:225-233), which runs
    :func:`decode_binary_data`: ``decodeFull'`` (no trailing bytes) of
    ``decodeData``. Raises :class:`InvalidBinaryData` with Haskell's
    ``"Invalid CBOR for Data: "`` prefix where Haskell returns ``Left``.
    """
    sbs = bytes(sbs)
    try:
        decode_data(sbs)
    except DataDecodeError as e:
        raise InvalidBinaryData(f"Invalid CBOR for Data: {e}") from e
    return BinaryData(sbs)


def decode_binary_data(bd: BinaryData) -> Data:
    """The ``Data`` of a ``BinaryData``, memoizing the same bytes.

    Haskell: ``decodeBinaryData`` (Data.hs:235-239): ``decodeFull'`` then
    ``mkMemoBytesShort plutusData sbs``. Raises the facade's
    ``DataDecodeError`` where Haskell returns ``Left``.
    """
    return Data(MemoBytes(decode_data(bd.binary), bd.binary))


def binary_data_to_data(bd: BinaryData) -> Data:
    """Haskell: ``binaryDataToData`` (Data.hs:241-249): safe, ``BinaryData`` is checked."""
    return decode_binary_data(bd)


def data_to_binary_data(d: Data) -> BinaryData:
    """The original bytes of ``d`` as ``BinaryData``. Haskell: ``dataToBinaryData`` (Data.hs:251-252)."""
    return BinaryData(d.memo.original_bytes)


def hash_binary_data(bd: BinaryData) -> DataHash:
    """Blake2b-256 of the inline datum's bytes.

    Haskell: ``hashBinaryData = hashAnnotated`` (Data.hs:254-255), with
    ``HashAnnotated (BinaryData era) EraIndependentData`` over the
    newtype-derived ``originalBytes`` (Data.hs:211-215).
    """
    return DataHash(SafeHash(hash_annotated(bd.binary)))


def dec_binary_data(d: Decoder) -> BinaryData:
    """A tag-24 byte string holding one plutus-core ``Data``.

    Haskell: ``instance DecCBOR (BinaryData era)`` (Data.hs:220-223):
    ``decodeNestedCborBytes`` (tag 24, then ``decodeBytes``: definite only
    below version 12) and ``either fail pure . makeBinaryData``, so bad bytes
    fail the enclosing decode at the offset after the byte string.
    """
    sbs = decode_nested_cbor_bytes(d)
    try:
        return make_binary_data(sbs)
    except InvalidBinaryData as e:
        d.fail(str(e))


# ---------------------------------------------------------------------------
# Datum era (Data.hs:262-347)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NoDatum:
    """``NoDatum``: an output with neither a datum hash nor an inline datum (Data.hs:273)."""


NO_DATUM: Final = NoDatum()


@dataclass(frozen=True, slots=True)
class DatumHash:
    """``DatumHash !DataHash`` (Data.hs:274): the output commits to a datum by its hash."""

    data_hash: DataHash


@dataclass(frozen=True, slots=True)
class InlineDatum:
    """Haskell's ``Datum !(BinaryData era)`` constructor (Data.hs:275): the datum itself.

    Python cannot give a constructor the name of its type, so the constructor
    is named after ``mkInlineDatum`` (Data.hs:331-332).
    """

    binary_data: BinaryData


Datum = NoDatum | DatumHash | InlineDatum
"""``data Datum era = NoDatum | DatumHash !DataHash | Datum !(BinaryData era)`` (Data.hs:272-276)."""


def _dec_data_hash(d: Decoder) -> DataHash:
    # DecCBOR (SafeHash i) = DecCBOR (Hash HASH i): 32 bytes.
    return DataHash(SafeHash(d.decode_fixed_sized(_HASH32)))


def dec_datum(d: Decoder) -> DatumHash | InlineDatum:
    """``[0, hash]`` or ``[1, #6.24(data bytes)]``; ``NoDatum`` is never on the wire.

    Haskell: ``instance DecCBOR (Datum era)`` (Data.hs:303-318): below version
    12 ``decode (Summands "Datum" decodeDatum)``, from 12 ``decodeRecordSum
    "Datum"`` with the same cases. Both are ``decodeRecordSum`` (Coders.hs:479):
    a definite list whose length must be 2 or an indefinite one closed by a
    break, then ``0 -> DatumHash``, ``1 -> Datum`` (:func:`dec_binary_data`)
    and ``invalidKey`` for any other tag.
    """
    name = "Datum"

    def case(d: Decoder, tag: int) -> tuple[int, DatumHash | InlineDatum]:
        if tag == 0:
            return 2, DatumHash(_dec_data_hash(d))
        if tag == 1:
            return 2, InlineDatum(dec_binary_data(d))
        # Both paths fail with ``invalidKey @(Int, Datum era)``: the case
        # function returns ``(Int, a)`` under Summands and decodeRecordSum alike.
        invalid_key(tag, f"(Int,{name})")

    return decode_record_sum(d, name, case)


def enc_datum(e: Encoder, datum: DatumHash | InlineDatum) -> None:
    """Haskell: ``instance EncCBOR (Datum era)`` (Data.hs:297-301).

    ``NoDatum`` is ``OmitC``: the enclosing output leaves the field out, so it
    cannot be written on its own.
    """
    if isinstance(datum, DatumHash):
        e.encode_list_len(2)
        e.encode_word(0)
        e.encode_bytes(datum.data_hash)
    elif isinstance(datum, InlineDatum):
        e.encode_list_len(2)
        e.encode_word(1)
        datum.binary_data.enc_cbor(e)
    else:
        raise TypeError(f"{datum!r} has no encoding of its own (NoDatum is omitted)")


def mk_inline_datum(value: PlutusData) -> InlineDatum:
    """Haskell: ``mkInlineDatum = Datum . dataToBinaryData . Data`` (Data.hs:331-332)."""
    return InlineDatum(data_to_binary_data(mk_data(value)))


def mk_hashed_datum(value: PlutusData) -> DatumHash:
    """Haskell: ``mkHashedDatum = DatumHash . hashData . Data`` (Data.hs:334-335)."""
    return DatumHash(hash_data(mk_data(value)))


def datum_data_hash(datum: Datum) -> DataHash | None:
    """The hash a datum commits to; ``None`` for ``NoDatum``.

    Haskell: ``datumDataHash`` (Data.hs:337-342): an inline datum's hash is
    :func:`hash_binary_data` of its bytes.
    """
    if isinstance(datum, DatumHash):
        return datum.data_hash
    if isinstance(datum, InlineDatum):
        return hash_binary_data(datum.binary_data)
    return None
