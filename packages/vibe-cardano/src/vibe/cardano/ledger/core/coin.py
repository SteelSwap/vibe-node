"""Cardano.Ledger.Coin -- ``Coin``, ``DeltaCoin``, ``CompactForm Coin``, ``CoinPerByte``.

Contract module (M7 rework plan §2.2, S4a row; §2.3 conflict 11). The single
definition of lovelace amounts; every other package imports them from here.

Haskell: ``Cardano.Ledger.Coin``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Coin.hs).

* ``Coin`` wraps an unbounded ``Integer``; ``CompactForm Coin``
  (:class:`CompactCoin`) wraps a ``Word64`` and is what ledger state and
  protocol parameters store. ``to_compact`` fails (``None``) outside
  ``[0, 2^64-1]`` exactly like ``toCompact``.
* Arithmetic is the ``Sum Integer`` / ``Sum Word64`` monoid; ``CompactCoin``
  addition does **not** check for overflow, like Haskell (``Word64`` wraps).

CBOR goes through the serialization layer (``vibe.cardano.binary``): ``enc_cbor``
writes to its ``Encoder``, ``decode`` reads from its ``Decoder``, and ``from_cbor``
is ``decodeFullDecoder`` at the given protocol version. JSON
(``to_json``/``from_json``) is the newtype-derived aeson instance of the
wrapped number (the derived ``ToJSON`` and ``FromJSON``, Coin.hs:100-101, 119, 150, 222).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from fractions import Fraction
from typing import Self

from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.core.base_types import _aeson, _Encoder, _full, _serialize

__haskell_api__ = "Cardano.Ledger.Coin"

__all__ = [
    "Coin",
    "CoinPerByte",
    "CompactCoin",
    "CompactDeltaCoin",
    "DeltaCoin",
    "add_compact_coin",
    "add_delta_coin",
    "coin_to_rational",
    "compact_coin_or_error",
    "from_delta_coin",
    "integer_to_word64",
    "rational_to_coin_via_ceiling",
    "rational_to_coin_via_floor",
    "subtract_compact_coin",
    "sum_compact_coin",
    "to_delta_coin",
    "word64_to_coin",
]

_WORD64_MAX = 2**64 - 1
_WORD64_MOD = 2**64


def integer_to_word64(c: int) -> int | None:
    """``integerToWord64``: ``None`` outside ``[0, maxBound Word64]`` (Coin.hs:176-182)."""
    if c < 0 or c > _WORD64_MAX:
        return None
    return c


@dataclass(frozen=True, order=True, slots=True)
class Coin:
    """``newtype Coin = Coin {unCoin :: Integer}`` (Coin.hs:93-112).

    CBOR: encodes the ``Integer`` (``encodeInteger``); decodes a ``Word64``
    (``decodeWord64``), so negative or oversized amounts never decode.
    """

    un_coin: int

    def __add__(self, other: Coin) -> Coin:
        return Coin(self.un_coin + other.un_coin)

    def __sub__(self, other: Coin) -> Coin:
        # Group instance (via Sum Integer): plain integer subtraction.
        return Coin(self.un_coin - other.un_coin)

    def __neg__(self) -> Coin:
        return Coin(-self.un_coin)

    def is_zero(self) -> bool:
        """``isZero`` (``HasZero Coin``)."""
        return self.un_coin == 0

    def to_compact(self) -> CompactCoin | None:
        """``toCompact``: ``None`` unless the amount fits in a ``Word64`` (Coin.hs:147-155)."""
        w = integer_to_word64(self.un_coin)
        return None if w is None else CompactCoin(w)

    def enc_cbor(self, e: _Encoder) -> None:
        """``encCBOR``: the ``Integer`` (``encodeInteger``, newtype-derived ``EncCBOR``, Coin.hs:106)."""
        e.encode_integer(self.un_coin)

    def to_cbor(self) -> bytes:
        """``serialize'`` of :meth:`enc_cbor`."""
        return _serialize(self.enc_cbor)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR``: ``Coin . toInteger <$> decodeWord64`` (Coin.hs:107-112)."""
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        return cls(d.decode_word64())

    def to_json(self) -> int:
        return self.un_coin

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON :: Integer`` (newtype-derived, Coin.hs:100-101)."""
        return cls(_aeson().parse_integer(v))


@dataclass(frozen=True, order=True, slots=True)
class DeltaCoin:
    """``newtype DeltaCoin = DeltaCoin Integer`` (Coin.hs:114-119): CBOR is the ``Integer``."""

    delta: int

    def __add__(self, other: DeltaCoin) -> DeltaCoin:
        return DeltaCoin(self.delta + other.delta)

    def __sub__(self, other: DeltaCoin) -> DeltaCoin:
        return DeltaCoin(self.delta - other.delta)

    def __neg__(self) -> DeltaCoin:
        return DeltaCoin(-self.delta)

    def enc_cbor(self, e: _Encoder) -> None:
        """``encodeInteger``."""
        e.encode_integer(self.delta)

    def to_cbor(self) -> bytes:
        """``serialize'`` of :meth:`enc_cbor`."""
        return _serialize(self.enc_cbor)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        """``decodeInteger`` (``instance DecCBOR Integer``, DecCBOR.hs:154-156).

        Ints and tag 2/3 bignums.
        """
        return cls(d.decode_integer())


@dataclass(frozen=True, order=True, slots=True)
class CompactCoin:
    """``CompactForm Coin = CompactCoin {unCompactCoin :: Word64}`` (Coin.hs:147-170).

    CBOR: the ``Word64`` (encodes like the equal ``Coin``). MemPack: tag 0
    then ``VarLen Word64`` (m7.4.4 owns MemPack).
    """

    un_compact_coin: int

    def __post_init__(self) -> None:
        if not 0 <= self.un_compact_coin <= _WORD64_MAX:
            raise ValueError(f"CompactCoin {self.un_compact_coin} is not a Word64")

    def from_compact(self) -> Coin:
        """``fromCompact``."""
        return Coin(self.un_compact_coin)

    def enc_cbor(self, e: _Encoder) -> None:
        """``encCBOR (CompactCoin c) = encCBOR c`` (Word64; Coin.hs:190-191)."""
        e.encode_word64(self.un_compact_coin)

    def to_cbor(self) -> bytes:
        """``serialize'`` of :meth:`enc_cbor`."""
        return _serialize(self.enc_cbor)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        """``CompactCoin <$> decCBOR`` = ``decodeWord64`` (Coin.hs:193-194)."""
        return cls(d.decode_word64())

    def to_json(self) -> int:
        return self.un_compact_coin

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON :: Word64`` (newtype-derived, Coin.hs:150)."""
        return cls(_aeson().parse_bounded_integral(v, 0, _WORD64_MAX, "Word64"))


@dataclass(frozen=True, order=True, slots=True)
class CompactDeltaCoin:
    """``CompactForm DeltaCoin = CompactDeltaCoin Word64`` (Coin.hs:170-175, 196-200)."""

    word: int

    def __post_init__(self) -> None:
        if not 0 <= self.word <= _WORD64_MAX:
            raise ValueError(f"CompactDeltaCoin {self.word} is not a Word64")


@dataclass(frozen=True, order=True, slots=True)
class CoinPerByte:
    """``newtype CoinPerByte = CoinPerByte {unCoinPerByte :: CompactForm Coin}`` (Coin.hs:220-222).

    CBOR: the inner ``CompactForm Coin``.
    """

    un_coin_per_byte: CompactCoin

    def enc_cbor(self, e: _Encoder) -> None:
        """Newtype-derived ``EncCBOR``: the inner ``CompactForm Coin`` (Coin.hs:220-222)."""
        self.un_coin_per_byte.enc_cbor(e)

    def to_cbor(self) -> bytes:
        """``serialize'`` of :meth:`enc_cbor`."""
        return _serialize(self.enc_cbor)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        return cls(CompactCoin.decode(d))

    def to_json(self) -> int:
        return self.un_coin_per_byte.to_json()

    @classmethod
    def from_json(cls, v: object) -> Self:
        """The inner ``CompactForm Coin`` (newtype-derived ``FromJSON``, Coin.hs:222)."""
        return cls(CompactCoin.from_json(v))


def add_delta_coin(c: Coin, d: DeltaCoin) -> Coin:
    """``addDeltaCoin`` (Coin.hs:124-125)."""
    return Coin(c.un_coin + d.delta)


def to_delta_coin(c: Coin) -> DeltaCoin:
    """``toDeltaCoin`` (Coin.hs:127-128)."""
    return DeltaCoin(c.un_coin)


def from_delta_coin(d: DeltaCoin) -> Coin | None:
    """``fromDeltaCoin``: ``None`` for negative deltas (Coin.hs:130-133)."""
    return None if d.delta < 0 else Coin(d.delta)


def word64_to_coin(w: int) -> Coin:
    """``word64ToCoin`` (Coin.hs:135-136)."""
    return Coin(w)


def coin_to_rational(c: Coin) -> Fraction:
    """``coinToRational`` (Coin.hs:138-139)."""
    return Fraction(c.un_coin)


def rational_to_coin_via_floor(r: Fraction) -> Coin:
    """``rationalToCoinViaFloor`` (Coin.hs:141-142)."""
    return Coin(math.floor(r))


def rational_to_coin_via_ceiling(r: Fraction) -> Coin:
    """``rationalToCoinViaCeiling`` (Coin.hs:144-145)."""
    return Coin(math.ceil(r))


def compact_coin_or_error(c: Coin) -> CompactCoin:
    """``compactCoinOrError``: raises on a value that is not a ``Word64`` (Coin.hs:184-188)."""
    cc = c.to_compact()
    if cc is None:
        raise ValueError(f"Invalid ADA value: {c}")
    return cc


def add_compact_coin(x: CompactCoin, y: CompactCoin) -> CompactCoin:
    """``addCompactCoin``: ``Word64`` addition (wraps on overflow, Coin.hs:202-203)."""
    return CompactCoin((x.un_compact_coin + y.un_compact_coin) % _WORD64_MOD)


def sum_compact_coin(cs: object) -> CompactCoin:
    """``sumCompactCoin``: strict left fold of :func:`add_compact_coin` (Coin.hs:205-206)."""
    acc = CompactCoin(0)
    for c in cs:  # type: ignore[attr-defined]
        acc = add_compact_coin(acc, c)
    return acc


def subtract_compact_coin(amount: CompactCoin, source: CompactCoin) -> CompactCoin:
    """``subtractCompactCoin amount source`` = ``source - amount`` in ``Word64`` (Coin.hs:208-218).

    Like Haskell it does not guard against underflow (``Word64`` wraps).
    """
    return CompactCoin((source.un_compact_coin - amount.un_compact_coin) % _WORD64_MOD)
