"""Cardano.Ledger.BaseTypes -- era-independent ledger base types.

Contract module (M7 rework plan §2.2, S4a row; §2.3 conflict 11). This is the
single definition of ``ProtVer``, ``Network``, ``Nonce``, the bounded rational
family (``UnitInterval``, ``PositiveUnitInterval``, ``PositiveInterval``,
``NonNegativeInterval``), ``ActiveSlotCoeff``, ``Url``/``DnsName``/``Port``,
``TxIx``/``CertIx``, ``Mismatch`` and ``Globals``. Every other package imports
them from here; nobody keeps a copy.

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

CBOR: every type here carries ``to_cbor()`` (``EncCBOR``) and
``from_cbor(data, version)`` (``DecCBOR`` run by ``decodeFullDecoder`` at the
given major protocol version). The codecs are implemented and verified against
Haskell goldens by m7.4.1-sts-basetypes; in this contract PR they are stubs.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, ClassVar, Generic, Protocol, Self, TypeVar

if TYPE_CHECKING:
    from datetime import datetime

__haskell_api__ = "Cardano.Ledger.BaseTypes"

__all__ = [
    "MAX_VERSION",
    "MIN_VERSION",
    "ActiveSlotCoeff",
    "BoundedRatio",
    "CertIx",
    "DnsName",
    "Globals",
    "Mismatch",
    "Network",
    "NonNegativeInterval",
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
    "compute_randomness_stabilisation_window",
    "compute_stability_window",
    "mk_active_slot_coeff",
    "mk_nonce_from_number",
    "mk_nonce_from_output_vrf",
    "mk_shelley_globals",
    "nonce_combine",
]

_WORD8_MAX = 2**8 - 1
_WORD16_MAX = 2**16 - 1
_WORD32_MAX = 2**32 - 1
_WORD64_MAX = 2**64 - 1

#: ``MinVersion`` / ``MaxVersion``: the range of ``Cardano.Ledger.Binary.Version``
#: (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs:59-63).
MIN_VERSION = 0
MAX_VERSION = 13


def _codec_stub(name: str) -> NotImplementedError:
    return NotImplementedError(f"{name}: CBOR codec lands in m7.4.1-sts-basetypes")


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
        raise _codec_stub("ProtVer")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR`` (``CBORGroup``, ``decodeRecordNamed``) over the whole input."""
        raise _codec_stub("ProtVer")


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
        raise _codec_stub("Network")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Network:
        """``decodeWord8`` then ``word8ToNetwork`` (fails on unknown ids)."""
        raise _codec_stub("Network")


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
        """``toCBOR``: ``encodeRatioWithTag`` → tag 30 ``[n, d]``."""
        raise _codec_stub(type(self).__name__)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR``: ``decodeRationalWithTag`` then ``boundRational``."""
        raise _codec_stub(cls.__name__)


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
        """``encCBOR``: ``[0]`` or ``[1, hash]``."""
        raise _codec_stub("Nonce")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR`` (``Summands "Nonce"`` before v12)."""
        raise _codec_stub("Nonce")


def _nonce_key(n: Nonce) -> tuple[int, bytes]:
    # Derived Ord: constructors in declaration order (Nonce first), then fields.
    return (1, b"") if n.hash is None else (0, n.hash)


#: ``NeutralNonce``, the identity of :func:`nonce_combine`.
NEUTRAL_NONCE = Nonce(None)


def nonce_combine(a: Nonce, b: Nonce) -> Nonce:
    """``(⭒)``: evolve a nonce (Blake2b-256 of the concatenated hashes).

    Haskell: Cardano.Ledger.BaseTypes.(⭒) (BaseTypes.hs:606-612).
    """
    raise NotImplementedError("nonce_combine lands in m7.4.1-sts-basetypes")


def mk_nonce_from_output_vrf(output_vrf: bytes) -> Nonce:
    """``mkNonceFromOutputVRF``: ``Nonce (blake2b_256 outputBytes)`` (BaseTypes.hs:614-619)."""
    raise NotImplementedError("mk_nonce_from_output_vrf lands in m7.4.1-sts-basetypes")


def mk_nonce_from_number(n: int) -> Nonce:
    """``mkNonceFromNumber``: Blake2b-256 of the big-endian ``Word64`` (BaseTypes.hs:621-626)."""
    raise NotImplementedError("mk_nonce_from_number lands in m7.4.1-sts-basetypes")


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
        raise _codec_stub("Url")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``decCBOR``: text of at most 128 bytes (v ≥ 9) or 64 bytes."""
        raise _codec_stub("Url")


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
        raise _codec_stub("DnsName")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        raise _codec_stub("DnsName")


@dataclass(frozen=True, order=True, slots=True)
class Port:
    """``newtype Port = Port Word16`` (BaseTypes.hs:700-702)."""

    port: int

    def __post_init__(self) -> None:
        if not 0 <= self.port <= _WORD16_MAX:
            raise ValueError(f"Port {self.port} is not a Word16")

    def to_cbor(self) -> bytes:
        raise _codec_stub("Port")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        raise _codec_stub("Port")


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
        raise _codec_stub("TxIx")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        raise _codec_stub("TxIx")


@dataclass(frozen=True, order=True, slots=True)
class CertIx:
    """``newtype CertIx = CertIx Word16``: certificate index (BaseTypes.hs:953-982)."""

    ix: int

    def __post_init__(self) -> None:
        if not 0 <= self.ix <= _WORD16_MAX:
            raise ValueError(f"CertIx {self.ix} is not a Word16")

    def to_cbor(self) -> bytes:
        raise _codec_stub("CertIx")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        raise _codec_stub("CertIx")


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
        raise _codec_stub("ActiveSlotCoeff")

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        """``mkActiveSlotCoeff <$> decCBOR``."""
        raise _codec_stub("ActiveSlotCoeff")


def mk_active_slot_coeff(v: PositiveUnitInterval) -> ActiveSlotCoeff:
    """``mkActiveSlotCoeff`` (BaseTypes.hs:742-756)."""
    raise NotImplementedError("mk_active_slot_coeff lands in m7.4.1-sts-basetypes")


# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Globals:
    """``Globals``: the ``ShelleyBase`` reader environment of every STS rule.

    Field names are the Haskell record fields in snake_case. ``epoch_info`` is
    the HFC system's ``EpochInfo (Either Text)`` (m7.3.0b contract,
    ``vibe.cardano.consensus.hardfork.history``); ``system_start`` is the
    ``SystemStart`` UTC time. ``security_parameter`` is a ``NonZero Word64``.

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
    raise NotImplementedError("compute_stability_window lands in m7.4.1-sts-basetypes")


def compute_randomness_stabilisation_window(k: int, asc: ActiveSlotCoeff) -> int:
    """``computeRandomnessStabilisationWindow``: ⌈4k/f⌉ (StabilityWindow.hs:28-34)."""
    raise NotImplementedError(
        "compute_randomness_stabilisation_window lands in m7.4.1-sts-basetypes"
    )


def mk_shelley_globals(genesis: ShelleyGenesisGlobalsSource, epoch_info: object) -> Globals:
    """``mkShelleyGlobals``: ``Globals`` from the Shelley genesis and the HFC ``EpochInfo``.

    Haskell: Cardano.Ledger.Shelley.Genesis.mkShelleyGlobals
    (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Genesis.hs:768-791).
    """
    raise NotImplementedError("mk_shelley_globals lands in m7.4.1-sts-basetypes")
