"""Cardano.Ledger.BaseTypes -- era-independent ledger base types.

Contract module (M7 rework plan §2.2, S4a row; §2.3 conflict 11). This is the
single definition of ``ProtVer``, ``Network``, ``Nonce``, the bounded rational
family (``UnitInterval``, ``PositiveUnitInterval``, ``PositiveInterval``,
``NonNegativeInterval``), ``ActiveSlotCoeff``, ``Url``/``DnsName``/``Port``,
``EpochInterval``, ``TxIx``/``CertIx``, ``NonZero``, ``BlocksMade``,
``Mismatch`` and ``Globals``. Every other package imports them from here;
nobody keeps a copy.

Haskell: ``Cardano.Ledger.BaseTypes``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs),
plus ``mkShelleyGlobals`` and the stability-window helpers from
``Cardano.Ledger.Shelley.{Genesis,StabilityWindow}``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:768-791,
StabilityWindow.hs:14-34).

Representation choices (Haskell → Python):

* ``Word8``/``Word16``/``Word32``/``Word64``/``Natural`` → ``int`` with the
  range checked where Haskell checks it (smart constructors and decoders).
* ``Rational`` → :class:`fractions.Fraction` (both normalise ``n % d`` the same
  way: lowest terms, positive denominator).
* ``StrictMaybe a`` → ``a | None``.
* ``Text`` → ``str``; byte-length limits are on the UTF-8 encoding, as
  ``Data.Text.Foreign.lengthWord8``.

JSON: the types with Haskell ``ToJSON``/``FromJSON`` instances carry
``to_json()`` and ``from_json(value)`` with aeson's semantics
(:mod:`vibe.cardano.ledger.core._aeson`; numbers are exact ``Decimal``s).

CBOR: every type here carries ``to_cbor()`` (``EncCBOR``) and
``from_cbor(data, version)`` (``DecCBOR`` run by ``decodeFullDecoder`` at the
given major protocol version: the whole input must be consumed). The
primitives follow ``cborg`` token by token (see
:mod:`vibe.cardano.ledger.core._cbor`); goldens from vendor/cardano-ledger and
vendor/ouroboros-consensus pin the bytes (tests/ledger/core).
"""

from __future__ import annotations

import enum
import hashlib
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Generic, Protocol, Self, TypeVar

if TYPE_CHECKING:
    from datetime import datetime

T = TypeVar("T")

#: ``vibe.cardano.ledger.core._cbor.Reader`` (interim decoder; contracts may not
#: import it at import time, even under ``TYPE_CHECKING``).
_Reader = Any
U = TypeVar("U", "Url", "DnsName")

__haskell_api__ = "Cardano.Ledger.BaseTypes"

__all__ = [
    "MAX_VERSION",
    "MIN_VERSION",
    "ActiveSlotCoeff",
    "BlocksMade",
    "BoundedRatio",
    "CertIx",
    "DnsName",
    "EpochInterval",
    "Globals",
    "Mismatch",
    "Network",
    "NonNegativeInterval",
    "NonZero",
    "Nonce",
    "NEUTRAL_NONCE",
    "Port",
    "PositiveInterval",
    "PositiveUnitInterval",
    "ProtVer",
    "ShelleyGenesisGlobalsSource",
    "TxIx",
    "UnitInterval",
    "Url",
    "add_epoch_interval",
    "compute_randomness_stabilisation_window",
    "compute_stability_window",
    "decode_prot_ver",
    "mk_active_slot_coeff",
    "mk_nonce_from_number",
    "mk_nonce_from_output_vrf",
    "mk_shelley_globals",
    "non_zero",
    "non_zero_or",
    "nonce_combine",
    "unsafe_non_zero",
]

_WORD8_MAX = 2**8 - 1
_WORD16_MAX = 2**16 - 1
_WORD32_MAX = 2**32 - 1
_WORD64_MAX = 2**64 - 1

#: ``MinVersion`` / ``MaxVersion``: the range of ``Cardano.Ledger.Binary.Version``
#: (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs:59-63).
MIN_VERSION = 0
MAX_VERSION = 13


def _reader(data: bytes, version: int) -> _Reader:
    # Imported lazily: contract modules import only stdlib and contracts at
    # import time (tests/contracts/test_api_layering.py).
    from vibe.cardano.ledger.core._cbor import Reader

    return Reader(data, version)


def _cbor():  # type: ignore[no-untyped-def]
    from vibe.cardano.ledger.core import _cbor

    return _cbor


def _full(data: bytes, version: int, decode: Callable[[_Reader], T]) -> T:
    """``decodeFullDecoder``: run ``decode`` and require that all input is consumed."""
    r = _reader(data, version)
    out = decode(r)
    r.finish()
    return out


def _decode_error(msg: str) -> Exception:
    return _cbor().CborDecodeError(msg)


def _aeson():  # type: ignore[no-untyped-def]
    # JSON helpers (aeson/scientific semantics), imported lazily like _cbor.
    from vibe.cardano.ledger.core import _aeson

    return _aeson


# ---------------------------------------------------------------------------
# ProtVer
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True, slots=True)
class ProtVer:
    """Protocol version ``ProtVer {pvMajor :: Version, pvMinor :: Word32}``.

    ``pvMajor`` is a ``Version`` (``MIN_VERSION``..``MAX_VERSION``); ``Ord`` is
    lexicographic on ``(major, minor)`` like the derived Haskell instance.

    Haskell: Cardano.Ledger.BaseTypes.ProtVer
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:212-245).
    CBOR: ``CBORGroup`` → ``[major, minor]`` (BaseTypes.hs:214-245,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Group.hs:28-35).
    """

    major: int
    minor: int

    def __post_init__(self) -> None:
        if not MIN_VERSION <= self.major <= MAX_VERSION:
            raise ValueError(f"ProtVer major {self.major} outside Version range")
        if not 0 <= self.minor <= _WORD32_MAX:
            raise ValueError(f"ProtVer minor {self.minor} is not a Word32")

    def to_cbor(self) -> bytes:
        """``encCBOR`` (``CBORGroup``): ``[major, minor]``."""
        c = _cbor()
        return c.enc_list_len(2) + c.enc_uint(self.major) + c.enc_uint(self.minor)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR`` (``CBORGroup``, ``decodeRecordNamed``) over the whole input."""
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``groupRecord``: ``decodeRecordNamed "CBORGroup"`` of ``decodeVersion``, ``decodeWord32``.

        Group.hs:33-35; ``decodeVersion = decodeWord32 >>= mkVersion32``
        (Decoder.hs:452-454) fails above ``MaxVersion``.
        """
        n = r.decode_list_len_or_indef()
        major = r.decode_word(_WORD32_MAX)
        if major > MAX_VERSION:
            raise _decode_error(f"Unsupported protocol version {major}")
        minor = r.decode_word(_WORD32_MAX)
        r.end_list_like("CBORGroup", n, 2)
        return cls(major, minor)

    def to_json(self) -> dict[str, int]:
        """``toJSON``: ``object ["major", "minor"]`` (BaseTypes.hs:225-230)."""
        return {"major": self.major, "minor": self.minor}

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON`` (BaseTypes.hs:232-237): ``major`` via ``mkVersion32``, ``minor`` a ``Word32``.

        ``mkVersion32`` fails outside ``[MinVersion, MaxVersion]``
        (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs:111-123).
        """
        a = _aeson()
        o = a.with_object("ProtVer", v)
        major = a.field(
            o, "major", lambda x: a.parse_bounded_integral(x, 0, _WORD32_MAX, "Word32")
        )
        if not MIN_VERSION <= major <= MAX_VERSION:
            raise a.JsonParseError(
                f"Unsupported version value: {major}. "
                f"Expected value in bounds: [{MIN_VERSION}, {MAX_VERSION}]"
            )
        minor = a.field(
            o, "minor", lambda x: a.parse_bounded_integral(x, 0, _WORD32_MAX, "Word32")
        )
        return cls(major, minor)


def decode_prot_ver(r: _Reader, prot_ver_high: int) -> ProtVer:
    """``decodeProtVer @era``: a :class:`ProtVer` whose major is at most ``succVersion high``.

    ``prot_ver_high`` is the era's ``ProtVerHigh`` (11 for Conway). The
    ``ProtVer`` is decoded first (``decCBOR``), then a major above
    ``prot_ver_high + 1`` fails; ``succVersion`` itself fails when
    ``prot_ver_high + 1`` exceeds ``MaxVersion``. Used by the
    ``HardForkInitiation`` governance action and the Shelley ``PParamsUpdate``.

    Haskell: Cardano.Ledger.BaseTypes.decodeProtVer
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:246-263);
    succVersion (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs:153-156).
    """
    max_major = prot_ver_high + 1
    if not MIN_VERSION <= max_major <= MAX_VERSION:
        raise _decode_error(f"Unsupported protocol version {max_major}")
    pv = ProtVer.decode(r)
    if pv.major > max_major:
        raise _decode_error(
            f"Protocol version {pv.major} exceeds the maximum expected version of {max_major}"
        )
    return pv


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------


class Network(enum.IntEnum):
    """``data Network = Testnet | Mainnet`` (``Enum``: Testnet = 0, Mainnet = 1).

    Haskell: Cardano.Ledger.BaseTypes.Network, networkToWord8, word8ToNetwork
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:885-915).
    """

    TESTNET = 0
    MAINNET = 1

    def to_cbor(self) -> bytes:
        """``toCBOR . networkToWord8``."""
        return _cbor().enc_uint(int(self))

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Network:
        """``decodeWord8`` then ``word8ToNetwork`` (fails on unknown ids)."""
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Network:
        w8 = r.decode_word(_WORD8_MAX)
        if w8 > 1:
            raise _decode_error("Network: Unknown network id")
        return cls(w8)


# ---------------------------------------------------------------------------
# Bounded rationals
# ---------------------------------------------------------------------------


class BoundedRatio:
    """Common base of the ``BoundedRatio b Word64`` newtypes.

    A value is a normalised :class:`~fractions.Fraction` within
    ``[min_bound, max_bound]`` whose numerator and denominator fit in a
    ``Word64``. Construct values only through :meth:`bound_rational`, which is
    ``boundRational`` (= ``fromRationalBoundedRatio``): it returns ``None``
    instead of a value when the rational is out of bounds or too precise.
    ``Ord`` goes through ``Rational`` like the Haskell instance.

    Haskell: Cardano.Ledger.BaseTypes.BoundedRatio, BoundedRational,
    fromRationalBoundedRatio, fromRatioBoundedRatio
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:291-381).
    CBOR: tag 30 ``[numerator, denominator]`` (``ToCBOR``/``FromCBOR``,
    BaseTypes.hs:383-431).
    """

    __slots__ = ("_value",)

    #: Inclusive lower and upper bounds (``minBound``/``maxBound``).
    MIN_BOUND: ClassVar[Fraction]
    MAX_BOUND: ClassVar[Fraction]

    _value: Fraction

    def __init__(self, value: Fraction, *, _checked: bool = False) -> None:
        if not _checked:
            raise TypeError(f"construct {type(self).__name__} with bound_rational()")
        object.__setattr__(self, "_value", value)

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")

    @classmethod
    def bound_rational(cls, r: Fraction | int) -> Self | None:
        """``boundRational``: ``Nothing`` (``None``) when out of bounds or too precise.

        Haskell: fromRationalBoundedRatio / fromRatioBoundedRatio
        (BaseTypes.hs:349-381): first both numerator and denominator of the
        normalised rational must be within ``Word64``, then the value within
        ``[minBound, maxBound]``.
        """
        r = Fraction(r)
        n, d = r.numerator, r.denominator
        if n < 0 or d < 0 or n > _WORD64_MAX or d > _WORD64_MAX:
            return None
        if r < cls.MIN_BOUND or r > cls.MAX_BOUND:
            return None
        return cls(r, _checked=True)

    def unbound_rational(self) -> Fraction:
        """``unboundRational``: the underlying rational."""
        return self._value

    @property
    def numerator(self) -> int:
        return self._value.numerator

    @property
    def denominator(self) -> int:
        return self._value.denominator

    def __eq__(self, other: object) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return self._value == other._value  # type: ignore[attr-defined]

    def __hash__(self) -> int:
        return hash((type(self).__name__, self._value))

    def __lt__(self, other: Self) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return self._value < other._value

    def __le__(self, other: Self) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return self._value <= other._value

    def __gt__(self, other: Self) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return self._value > other._value

    def __ge__(self, other: Self) -> bool:
        if type(other) is not type(self):
            return NotImplemented
        return self._value >= other._value

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self._value.numerator} % {self._value.denominator})"

    @classmethod
    def min_bound(cls) -> Self:
        """``minBound``."""
        return cls(cls.MIN_BOUND, _checked=True)

    @classmethod
    def max_bound(cls) -> Self:
        """``maxBound``."""
        return cls(cls.MAX_BOUND, _checked=True)

    def to_cbor(self) -> bytes:
        """``toCBOR``: ``encodeRatioWithTag toCBOR`` → tag 30 ``[n, d]`` as ``Word64``s.

        vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Plain.hs:173-178;
        BaseTypes.hs:381-385.
        """
        c = _cbor()
        return (
            c.enc_tag(30)
            + c.enc_list_len(2)
            + c.enc_uint(self._value.numerator)
            + c.enc_uint(self._value.denominator)
        )

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR``: ``decodeRationalWithTag`` then ``boundRational``."""
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decCBOR`` of ``BoundedRatio b Word64`` (BaseTypes.hs:407-429).

        Before v12 (``fromCBOR``, BaseTypes.hs:387-403): ``assertTag 30``, an
        array (definite or indefinite) of ``decodeInteger``s that must hold
        exactly two values, a non-zero denominator, ``n % d`` (normalised,
        so ``[2, 4]`` is accepted as 1/2), then ``boundRational``
        (Plain.hs:159-168, 180-188). From v12: ``decodeIntegralRational
        @Word64`` (DecCBOR.hs:271-280), whose elements are ``Word64``s.
        """
        if r.decode_tag() != 30:
            raise _decode_error("Expected tag 30")
        length = r.decode_list_len_or_indef()
        values: list[int] = []
        decode_elem = (lambda: r.decode_word(_WORD64_MAX)) if r.version >= 12 else r.decode_integer
        if length is None:
            while not r.decode_break_or():
                values.append(decode_elem())
        else:
            for _ in range(length):
                values.append(decode_elem())
        if len(values) != 2:
            raise _decode_error(f"Rational: size mismatch, expected 2, got {len(values)}")
        n, d = values
        if d == 0:
            raise _decode_error("Denominator cannot be zero")
        bounded = cls.bound_rational(Fraction(n, d))
        if bounded is None:
            raise _decode_error(f"BoundedRatio: {n} % {d} out of bounds")
        return bounded

    def to_json(self) -> object:
        """``toJSON`` (BaseTypes.hs:430-436): a number when the decimal expansion ends early, else a ratio.

        ``fromRationalRepetendLimited maxDecimalsWord64`` (19): a terminating
        expansion within the limit is the JSON number (an exact ``Decimal``,
        printed as aeson prints the ``Scientific``); anything else is the
        ``Rational`` object ``{"denominator", "numerator"}``.
        """
        a = _aeson()
        s = a.from_rational_repetend_limited(_MAX_DECIMALS_WORD64, self._value)
        return a.rational_to_json(self._value) if s is None else s

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON`` (BaseTypes.hs:438-465): a ``Rational`` object or a bounded ``Scientific``.

        A number is normalised; a negative one fails, more than 19 decimal
        places fail ("too precise"), an exponent above 19 fails ("too big");
        then ``boundRational`` must succeed ("outside of bounds").
        """
        a = _aeson()
        if isinstance(v, dict):
            r = a.rational_from_json(v)
        else:
            coeff, exp10 = a.scientific(v)
            if coeff < 0:
                raise a.JsonParseError(f"Value is negative: {a.show_scientific(v)}")
            if exp10 <= 0:
                if exp10 < -_MAX_DECIMALS_WORD64:
                    raise a.JsonParseError(f"Value is too precise: {a.show_scientific(v)}")
                r = Fraction(coeff, 10**-exp10)
            else:
                if exp10 > _MAX_DECIMALS_WORD64:
                    raise a.JsonParseError(f"Value is too big: {a.show_scientific(v)}")
                r = Fraction(coeff * 10**exp10)
        bounded = cls.bound_rational(r)
        if bounded is None:
            raise a.JsonParseError(f"Value is outside of bounds: {a.show_rational(r)}")
        return bounded


#: ``maxDecimalsWord64`` (BaseTypes.hs:209-210): the most decimal places a
#: ``BoundedRatio`` JSON number may carry.
_MAX_DECIMALS_WORD64 = 19

#: ``positiveIntervalEpsilon`` = 1 % 10^19 (BaseTypes.hs:509-510).
_POSITIVE_INTERVAL_EPSILON = Fraction(1, 10**19)


class UnitInterval(BoundedRatio):
    """``UnitInterval``: [0, 1] (BaseTypes.hs:543-563)."""

    __slots__ = ()
    MIN_BOUND = Fraction(0)
    MAX_BOUND = Fraction(1)


class PositiveUnitInterval(BoundedRatio):
    """``PositiveUnitInterval``: (0, 1], minBound = 1 % 10^19 (BaseTypes.hs:512-531)."""

    __slots__ = ()
    MIN_BOUND = _POSITIVE_INTERVAL_EPSILON
    MAX_BOUND = Fraction(1)


class PositiveInterval(BoundedRatio):
    """``PositiveInterval``: (0, +∞), bounds [1 % 10^19, maxBound Word64] (BaseTypes.hs:488-506)."""

    __slots__ = ()
    MIN_BOUND = _POSITIVE_INTERVAL_EPSILON
    MAX_BOUND = Fraction(_WORD64_MAX)


class NonNegativeInterval(BoundedRatio):
    """``NonNegativeInterval``: [0, +∞), bounds [0, maxBound Word64] (BaseTypes.hs:468-486)."""

    __slots__ = ()
    MIN_BOUND = Fraction(0)
    MAX_BOUND = Fraction(_WORD64_MAX)


# ---------------------------------------------------------------------------
# Nonce
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Nonce:
    """Evolving nonce: ``Nonce (Hash Blake2b_256 Nonce) | NeutralNonce``.

    ``hash`` is the 32-byte Blake2b-256 digest, or ``None`` for
    ``NeutralNonce`` (use :data:`NEUTRAL_NONCE`). ``Ord`` follows the derived
    Haskell instance: ``Nonce _ < NeutralNonce``.

    Haskell: Cardano.Ledger.BaseTypes.Nonce
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:566-627).
    CBOR: ``[0]`` for NeutralNonce, ``[1, bytes(32)]`` for Nonce (BaseTypes.hs:575-596).
    """

    hash: bytes | None

    def __post_init__(self) -> None:
        if self.hash is not None and len(self.hash) != 32:
            raise ValueError(f"Nonce hash must be 32 bytes, got {len(self.hash)}")

    @property
    def is_neutral(self) -> bool:
        return self.hash is None

    def __lt__(self, other: Nonce) -> bool:
        if not isinstance(other, Nonce):
            return NotImplemented
        return _nonce_key(self) < _nonce_key(other)

    def to_cbor(self) -> bytes:
        """``encCBOR``: ``[0]`` or ``[1, hash]`` (BaseTypes.hs:575-578)."""
        c = _cbor()
        if self.hash is None:
            return c.enc_list_len(1) + c.enc_uint(0)
        return c.enc_list_len(2) + c.enc_uint(1) + c.enc_bytes(self.hash)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR`` (``Summands "Nonce"`` before v12, ``decodeRecordSum`` from v12)."""
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decodeRecordSum "Nonce"`` (BaseTypes.hs:580-596; Decoder.hs:660-665).

        Both version branches are ``decodeRecordSum``: list (definite or
        indefinite), ``decodeWord`` constructor tag, fields, then the size
        check. The hash is ``decodeBytes`` checked to 32 bytes
        (``packByteString``, DecCBOR.hs:555-561).
        """
        n = r.decode_list_len_or_indef()
        tag = r.decode_word()
        if tag == 0:
            out, size = cls(None), 1
        elif tag == 1:
            h = r.decode_bytes()
            if len(h) != 32:
                raise _decode_error(f"Nonce: hash of {len(h)} bytes, expected 32")
            out, size = cls(h), 2
        else:
            raise _decode_error(f"Nonce: invalid key {tag}")
        r.end_list_like("Sum Nonce", n, size)
        return out


def _nonce_key(n: Nonce) -> tuple[int, bytes]:
    # Derived Ord: constructors in declaration order (Nonce first), then fields.
    return (1, b"") if n.hash is None else (0, n.hash)


#: ``NeutralNonce``, the identity of :func:`nonce_combine`.
NEUTRAL_NONCE = Nonce(None)


def nonce_combine(a: Nonce, b: Nonce) -> Nonce:
    """``(⭒)``: evolve a nonce (Blake2b-256 of the concatenated hashes).

    Haskell: Cardano.Ledger.BaseTypes.(⭒) (BaseTypes.hs:606-612).
    """
    if a.hash is None:
        return b
    if b.hash is None:
        return a
    return Nonce(hashlib.blake2b(a.hash + b.hash, digest_size=32).digest())


def mk_nonce_from_output_vrf(output_vrf: bytes) -> Nonce:
    """``mkNonceFromOutputVRF``: ``Nonce (blake2b_256 outputBytes)`` (BaseTypes.hs:614-619)."""
    return Nonce(hashlib.blake2b(output_vrf, digest_size=32).digest())


def mk_nonce_from_number(n: int) -> Nonce:
    """``mkNonceFromNumber``: Blake2b-256 of the big-endian ``Word64`` (BaseTypes.hs:621-626)."""
    if not 0 <= n <= _WORD64_MAX:
        raise ValueError(f"{n} is not a Word64")
    return Nonce(hashlib.blake2b(n.to_bytes(8, "big"), digest_size=32).digest())


# ---------------------------------------------------------------------------
# Url, DnsName, Port
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True, slots=True)
class Url:
    """``newtype Url = Url Text``, at most 128 UTF-8 bytes (64 before v9) when decoded.

    Construct with :meth:`text_to_url` (``textToUrl``), which enforces a byte bound.

    Haskell: Cardano.Ledger.BaseTypes.Url, textToUrl, textSizeN
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:641-686).
    """

    text: str

    @classmethod
    def text_to_url(cls, n: int, t: str) -> Self:
        """``textToUrl n t``: fail when ``t`` is longer than ``n`` UTF-8 bytes."""
        if len(t.encode("utf-8")) > n:
            raise ValueError(f"Text exceeds {n} bytes")
        return cls(t)

    def to_cbor(self) -> bytes:
        """``encCBOR``: a CBOR text string."""
        return _cbor().enc_text(self.text)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR``: text of at most 128 bytes (v ≥ 9) or 64 bytes."""
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``textDecCBOR 128`` from v9, else ``textDecCBOR 64`` (BaseTypes.hs:679-686)."""
        return _decode_text_bounded(r, cls)


@dataclass(frozen=True, order=True, slots=True)
class DnsName:
    """``newtype DnsName = DnsName Text``, same byte bounds as :class:`Url` (BaseTypes.hs:688-698)."""

    text: str

    @classmethod
    def text_to_dns(cls, n: int, t: str) -> Self:
        """``textToDns n t``."""
        if len(t.encode("utf-8")) > n:
            raise ValueError(f"Text exceeds {n} bytes")
        return cls(t)

    def to_cbor(self) -> bytes:
        return _cbor().enc_text(self.text)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """Same bounds as :meth:`Url.decode` (BaseTypes.hs:692-698)."""
        return _decode_text_bounded(r, cls)


def _decode_text_bounded(r: _Reader, cls: type[U]) -> U:
    # textDecCBOR n = decCBOR >>= textSizeN n (BaseTypes.hs:645-661).
    limit = 128 if r.version >= 9 else 64
    t = r.decode_string()
    if len(t.encode("utf-8")) > limit:
        raise _decode_error(f"Text exceeds {limit} bytes")
    return cls(t)


@dataclass(frozen=True, order=True, slots=True)
class Port:
    """``newtype Port = Port Word16`` (BaseTypes.hs:700-702)."""

    port: int

    def __post_init__(self) -> None:
        if not 0 <= self.port <= _WORD16_MAX:
            raise ValueError(f"Port {self.port} is not a Word16")

    def to_cbor(self) -> bytes:
        """``encCBOR`` of the ``Word16``."""
        return _cbor().enc_uint(self.port)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decodeWord16`` (newtype-derived ``DecCBOR``)."""
        return cls(r.decode_word(_WORD16_MAX))


# ---------------------------------------------------------------------------
# EpochInterval
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True, slots=True)
class EpochInterval:
    """``newtype EpochInterval = EpochInterval {unEpochInterval :: Word32}``.

    A number of epochs (a positive change to an ``EpochNo``). Defined in
    cardano-slotting and re-exported by ``Cardano.Ledger.BaseTypes``
    (BaseTypes.hs:147, 152); rework plan §11.1 places it here.

    Haskell: Cardano.Slotting.Slot.EpochInterval
    (vendor/cardano-base/cardano-slotting/src/Cardano/Slotting/Slot.hs:128-133).
    CBOR: the ``Word32`` (``ToCBOR``/``FromCBOR`` newtype-derived; ledger
    ``EncCBOR``/``DecCBOR`` via them,
    vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/EncCBOR.hs:451,
    Decoding/DecCBOR.hs:679). JSON: the ``Word32`` number.
    """

    un_epoch_interval: int

    def __post_init__(self) -> None:
        if not 0 <= self.un_epoch_interval <= _WORD32_MAX:
            raise ValueError(f"EpochInterval {self.un_epoch_interval} is not a Word32")

    def to_cbor(self) -> bytes:
        """``encodeWord32``."""
        return _cbor().enc_uint(self.un_epoch_interval)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decodeWord32``."""
        return cls(r.decode_word(_WORD32_MAX))

    def to_json(self) -> int:
        return self.un_epoch_interval

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON :: Word32`` (``parseBoundedIntegral``)."""
        return cls(_aeson().parse_bounded_integral(v, 0, _WORD32_MAX, "Word32"))


def add_epoch_interval(epoch_no: int, interval: EpochInterval) -> int:
    """``addEpochInterval (EpochNo n) (EpochInterval m) = EpochNo (n + m)`` (Slot.hs:140-141)."""
    return epoch_no + interval.un_epoch_interval


# ---------------------------------------------------------------------------
# TxIx, CertIx
# ---------------------------------------------------------------------------


@dataclass(frozen=True, order=True, slots=True)
class TxIx:
    """``newtype TxIx = TxIx Word16``: transaction index (BaseTypes.hs:924-951)."""

    ix: int

    def __post_init__(self) -> None:
        if not 0 <= self.ix <= _WORD16_MAX:
            raise ValueError(f"TxIx {self.ix} is not a Word16")

    def to_cbor(self) -> bytes:
        """``encCBOR`` of the ``Word16``."""
        return _cbor().enc_uint(self.ix)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decodeWord16`` (newtype-derived ``DecCBOR``)."""
        return cls(r.decode_word(_WORD16_MAX))


@dataclass(frozen=True, order=True, slots=True)
class CertIx:
    """``newtype CertIx = CertIx Word16``: certificate index (BaseTypes.hs:953-982)."""

    ix: int

    def __post_init__(self) -> None:
        if not 0 <= self.ix <= _WORD16_MAX:
            raise ValueError(f"CertIx {self.ix} is not a Word16")

    def to_cbor(self) -> bytes:
        """``encCBOR`` of the ``Word16``."""
        return _cbor().enc_uint(self.ix)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decodeWord16`` (newtype-derived ``DecCBOR``)."""
        return cls(r.decode_word(_WORD16_MAX))


# ---------------------------------------------------------------------------
# NonZero
# ---------------------------------------------------------------------------

_NON_ZERO_FAIL = "Encountered zero while trying to construct a NonZero value"


def _is_zero(x: object) -> bool:
    """``isZero`` of the ``HasZero`` instances.

    ``Word8``..``Word64``, ``Integer``, ``Int``, ``Natural`` (``int``) and
    ``Ratio a`` (:class:`~fractions.Fraction`: ``isZero . numerator``) compare
    with 0 (NonZero.hs:80-100); ``Coin`` is ``(== Coin 0)``
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Coin.hs:245-246).
    Any other type has no instance, so only :func:`unsafe_non_zero` wraps it
    (as ``NonZero (CompactForm Coin)`` is built in Haskell, Coin.hs:248-249).
    """
    from vibe.cardano.ledger.core.coin import Coin

    if isinstance(x, Coin):
        return x.un_coin == 0
    if isinstance(x, bool) or not isinstance(x, (int, Fraction)):
        raise TypeError(f"no HasZero instance for {type(x).__name__}")
    return x == 0


@dataclass(frozen=True, order=True, slots=True)
class NonZero(Generic[T]):
    """``newtype NonZero a = NonZero {unNonZero :: a}``: a value that is not zero.

    The Haskell constructor is not exported. Here ``NonZero(x)`` is
    ``nonZeroM x``: it raises ``ValueError`` when ``x`` is zero.
    :func:`non_zero` (``nonZero``) returns ``None`` instead, and
    :func:`unsafe_non_zero` (``unsafeNonZero``) skips the check. ``Eq``/``Ord``
    are the inner type's (newtype-derived).

    Haskell: Cardano.Ledger.BaseTypes.NonZero, re-exported by
    Cardano.Ledger.BaseTypes (BaseTypes.hs:28, 106)
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes/NonZero.hs:76-78,
    123-141).
    CBOR: the inner value's encoding (``deriving newtype EncCBOR``,
    NonZero.hs:78); decoding is the inner ``decCBOR >>= nonZeroM``, so a zero
    fails (NonZero.hs:102-103, 126-129). The inner codec is passed in, as
    Haskell picks it by the type argument.
    """

    un_non_zero: T

    def __post_init__(self) -> None:
        if _is_zero(self.un_non_zero):
            raise ValueError(_NON_ZERO_FAIL)

    def to_cbor(self, enc: Callable[[T], bytes]) -> bytes:
        """``encCBOR``: ``enc`` of the inner value."""
        return enc(self.un_non_zero)

    @classmethod
    def from_cbor(cls, data: bytes, version: int, dec: Callable[[_Reader], T]) -> NonZero[T]:
        """``decCBOR`` over the whole input, the inner value decoded by ``dec``."""
        return _full(data, version, lambda r: cls.decode(r, dec))

    @classmethod
    def from_json(cls, v: object, parse: Callable[[object], T]) -> NonZero[T]:
        """``parseJSON v >>= nonZeroM`` (NonZero.hs:108-109, 126-129).

        ``parse`` is the inner type's ``parseJSON``. A zero fails with Haskell's
        ``"Encountered zero while trying to construct a NonZero value"``. This is
        the path ``sgSecurityParam`` (``NonZero Word64``) takes when a Shelley
        genesis is read (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:312, 502).
        """
        x = parse(v)
        if _is_zero(x):
            raise _aeson().JsonParseError(_NON_ZERO_FAIL)
        return unsafe_non_zero(x)

    @classmethod
    def decode(cls, r: _Reader, dec: Callable[[_Reader], T]) -> NonZero[T]:
        """``decCBOR >>= nonZeroM`` (NonZero.hs:102-103)."""
        x = dec(r)
        if _is_zero(x):
            raise _decode_error(_NON_ZERO_FAIL)
        return unsafe_non_zero(x)


def non_zero(x: T) -> NonZero[T] | None:
    """``nonZero``: ``Nothing`` (``None``) for zero (NonZero.hs:123-124)."""
    return None if _is_zero(x) else unsafe_non_zero(x)


def non_zero_or(x: T, d: NonZero[T]) -> NonZero[T]:
    """``nonZeroOr x d``: ``x`` when it is not zero, else ``d`` (NonZero.hs:131-132)."""
    nz = non_zero(x)
    return d if nz is None else nz


def unsafe_non_zero(x: T) -> NonZero[T]:
    """``unsafeNonZero``: wrap without checking (NonZero.hs:140-141)."""
    out = object.__new__(NonZero)
    object.__setattr__(out, "un_non_zero", x)
    return out


# ---------------------------------------------------------------------------
# BlocksMade
# ---------------------------------------------------------------------------

#: ``lengthThreshold``: maps above this size encode with indefinite length
#: (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/Encoder.hs:442-443).
_LENGTH_THRESHOLD = 23
_KEY_HASH_SIZE = 28


@dataclass(frozen=True, slots=True)
class BlocksMade:
    """``newtype BlocksMade = BlocksMade {unBlocksMade :: Map (KeyHash StakePool) Natural}``.

    Blocks made per stake pool in an epoch (``nesBprev``/``nesBcur``). Keys
    are 28-byte pool key hashes (``KeyHash``); their Haskell ``Ord`` compares
    big-endian packed words, which is byte order
    (vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/PackedBytes/Internal.hs:91-94,
    323-330). Values are ``Natural`` counts. ``Eq`` only, like Haskell; the
    default is the empty map (``Default`` via ``Map``). The map is copied into
    a read-only view, so the invariants checked here cannot be broken later,
    as a Haskell ``Map`` is immutable.

    Haskell: Cardano.Ledger.BaseTypes.BlocksMade
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:916-922).
    CBOR: the ``Map`` codec (``deriving newtype EncCBOR, DecCBOR``):
    ``encodeMap`` / ``decodeMap`` with ``KeyHash`` (``Hash``) keys and
    ``Natural`` values (cardano-ledger-binary EncCBOR.hs:189-190, 318-319,
    379-380; DecCBOR.hs:158-159, 481-483, 555-561).
    """

    un_blocks_made: Mapping[bytes, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        m = dict(self.un_blocks_made)
        for k, v in m.items():
            if not isinstance(k, bytes) or len(k) != _KEY_HASH_SIZE:
                raise ValueError(f"KeyHash must be {_KEY_HASH_SIZE} bytes, got {k!r}")
            if isinstance(v, bool) or not isinstance(v, int) or v < 0:
                raise ValueError(f"block count {v!r} is not a Natural")
        object.__setattr__(self, "un_blocks_made", MappingProxyType(m))

    def to_cbor(self, version: int = MAX_VERSION) -> bytes:
        """``encodeMap`` (Encoder.hs:397-408, 427-438): keys ascending.

        From v2 a map of more than 23 entries is indefinite-length (``bf ...
        ff``), otherwise definite; below v2 always definite. Keys are
        ``encodeBytes``; values ``encodeInteger`` (``Natural``).
        """
        c = _cbor()
        body = b"".join(
            c.enc_bytes(k) + c.enc_integer(self.un_blocks_made[k])
            for k in sorted(self.un_blocks_made)
        )
        n = len(self.un_blocks_made)
        if version >= 2 and n > _LENGTH_THRESHOLD:
            return c.enc_map_len_indef() + body + c.enc_break()
        return c.enc_map_len(n) + body

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR`` over the whole input."""
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decodeMap decCBOR decCBOR`` = ``decodeMapByKey`` (Decoder.hs:791-820).

        * v ≥ 9: definite or indefinite; a duplicate key fails
          (``decodeMapLikeEnforceNoDuplicates``, Decoder.hs:824-845, 1033-1053).
        * v 2-8: definite or indefinite; ``Map.fromList``, so a later
          duplicate replaces an earlier one.
        * v < 2: definite only, keys strictly increasing (``decodeMapSkel``,
          Decoder.hs:726-756).

        Keys: ``decodeBytes`` checked to 28 bytes (``packByteString``);
        values: ``decodeNatural`` (``decodeInteger``, negatives fail,
        Decoder.hs:1463-1469).
        """
        out: dict[bytes, int] = {}
        if r.version < 2:
            n = r.decode_map_len()
            prev: bytes | None = None
            for _ in range(n):
                k, v = _decode_pool_count(r)
                if prev is not None and not k > prev:
                    raise _decode_error("Canonicity violation: Map")
                out[k] = v
                prev = k
            return cls(out)
        length = r.decode_map_len_or_indef()
        count = 0
        while (count < length) if length is not None else not r.decode_break_or():
            k, v = _decode_pool_count(r)
            out[k] = v
            count += 1
        if r.version >= 9 and len(out) != count:
            raise _decode_error(
                f"Final number of elements: {len(out)} does not match the total "
                f"count that was decoded: {count}"
            )
        return cls(out)


def _decode_pool_count(r: _Reader) -> tuple[bytes, int]:
    k = r.decode_bytes()
    if len(k) != _KEY_HASH_SIZE:
        raise _decode_error(f"KeyHash: {len(k)} bytes, expected {_KEY_HASH_SIZE}")
    v = r.decode_integer()
    if v < 0:
        raise _decode_error("Natural: got a negative number")
    return k, v


# ---------------------------------------------------------------------------
# Mismatch
# ---------------------------------------------------------------------------

A = TypeVar("A")


@dataclass(frozen=True, slots=True)
class Mismatch(Generic[A]):
    """``Mismatch r a = Mismatch {mismatchSupplied, mismatchExpected}``.

    The relation ``r`` (``RelEQ``, ``RelLT``, …) is a phantom type in Haskell;
    here it is documentation only. Predicate failures of every era use it.

    Haskell: Cardano.Ledger.BaseTypes.Mismatch
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:823-883).
    CBOR: ``[supplied, expected]`` (``Rec``), or the two fields inline when used
    as a ``CBORGroup``.
    """

    supplied: A
    expected: A


# ---------------------------------------------------------------------------
# Active slot coefficient
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActiveSlotCoeff:
    """``ActiveSlotCoeff {unActiveSlotVal :: PositiveUnitInterval, unActiveSlotLog :: Integer}``.

    ``log`` is ``floor (fpPrecision * ln' (1 - f))`` in 34-digit fixed point
    (0 when f = 1). Build values with :func:`mk_active_slot_coeff`; the leader
    check (m7.3.6) reads ``log`` through ``activeSlotLog``.

    Haskell: Cardano.Ledger.BaseTypes.ActiveSlotCoeff, mkActiveSlotCoeff
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:710-762).
    CBOR: only ``unActiveSlotVal`` is encoded; the log is recomputed on decode.
    """

    val: PositiveUnitInterval
    log: int

    def to_cbor(self) -> bytes:
        """``toCBOR unActiveSlotVal``."""
        return self.val.to_cbor()

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``mkActiveSlotCoeff <$> decCBOR``."""
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        return mk_active_slot_coeff(PositiveUnitInterval.decode(r))  # type: ignore[return-value]


def mk_active_slot_coeff(v: PositiveUnitInterval) -> ActiveSlotCoeff:
    """``mkActiveSlotCoeff`` (BaseTypes.hs:742-756).

    ``unActiveSlotLog = floor (fpPrecision * ln' ((1 :: FixedPoint) - fromRational f))``,
    or 0 when ``f == maxBound``. With ``FixedPoint = Fixed E34`` that is the
    raw 34-digit fixed-point integer of ``ln' (1 - f)``.
    """
    from vibe.cardano.ledger import non_integral as ni

    if v == PositiveUnitInterval.max_bound():
        return ActiveSlotCoeff(v, 0)
    one_minus_f = ni.FP_ONE - ni.fp_from_rational(v.unbound_rational())
    return ActiveSlotCoeff(v, ni.ln_(one_minus_f))


# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Globals:
    """``Globals``: the ``ShelleyBase`` reader environment of every STS rule.

    Field names are the Haskell record fields in snake_case. ``epoch_info`` is
    the HFC system's ``EpochInfo (Either Text)`` (m7.3.0b contract,
    ``vibe.cardano.consensus.hardfork.history``); ``system_start`` is the
    ``SystemStart`` UTC time. ``security_parameter`` is Haskell's
    ``NonZero Word64``, kept as a plain ``int`` with the non-zero check in
    ``__post_init__``: wrapping it in :class:`NonZero` would change the type
    every caller reads (``mk_shelley_globals`` and the stability-window
    arithmetic take the ``int``), so it is not a pure refactor.

    Haskell: Cardano.Ledger.BaseTypes.Globals
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:768-801).
    """

    epoch_info: object
    slots_per_kes_period: int
    stability_window: int
    randomness_stabilisation_window: int
    security_parameter: int
    max_kes_evo: int
    quorum: int
    max_lovelace_supply: int
    active_slot_coeff: ActiveSlotCoeff
    network_id: Network
    system_start: datetime

    def __post_init__(self) -> None:
        if self.security_parameter <= 0:
            raise ValueError("securityParameter is NonZero")


class ShelleyGenesisGlobalsSource(Protocol):
    """The ``ShelleyGenesis`` fields :func:`mk_shelley_globals` reads.

    The typed ``ShelleyGenesis`` record (m7.4.0b contract,
    ``vibe.cardano.ledger.eras.shelley.genesis``) satisfies this structurally;
    the names are the Haskell ``sg*`` record fields in snake_case
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs).
    """

    sg_system_start: datetime
    sg_network_id: Network
    sg_active_slot_coeff: ActiveSlotCoeff
    sg_security_param: int
    sg_max_kes_evolutions: int
    sg_slots_per_kes_period: int
    sg_update_quorum: int
    sg_max_lovelace_supply: int


def compute_stability_window(k: int, asc: ActiveSlotCoeff) -> int:
    """``computeStabilityWindow``: ⌈3k/f⌉.

    Haskell: Cardano.Ledger.Shelley.StabilityWindow.computeStabilityWindow
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/StabilityWindow.hs:14-22).
    """
    return math.ceil(Fraction(3 * k) / asc.val.unbound_rational())


def compute_randomness_stabilisation_window(k: int, asc: ActiveSlotCoeff) -> int:
    """``computeRandomnessStabilisationWindow``: ⌈4k/f⌉ (StabilityWindow.hs:28-34)."""
    return math.ceil(Fraction(4 * k) / asc.val.unbound_rational())


def mk_shelley_globals(genesis: ShelleyGenesisGlobalsSource, epoch_info: object) -> Globals:
    """``mkShelleyGlobals``: ``Globals`` from the Shelley genesis and the HFC ``EpochInfo``.

    Haskell: Cardano.Ledger.Shelley.Genesis.mkShelleyGlobals
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:768-791).
    """
    k = genesis.sg_security_param
    asc = genesis.sg_active_slot_coeff
    return Globals(
        epoch_info=epoch_info,
        slots_per_kes_period=genesis.sg_slots_per_kes_period,
        stability_window=compute_stability_window(k, asc),
        randomness_stabilisation_window=compute_randomness_stabilisation_window(k, asc),
        security_parameter=k,
        max_kes_evo=genesis.sg_max_kes_evolutions,
        quorum=genesis.sg_update_quorum,
        max_lovelace_supply=genesis.sg_max_lovelace_supply,
        active_slot_coeff=asc,
        network_id=genesis.sg_network_id,
        system_start=genesis.sg_system_start,
    )
