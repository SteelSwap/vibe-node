"""Cardano.Ledger.Plutus.ExUnits -- execution units and their prices.

Contract module (rework plan §11.1 coordinator ruling: ``ExUnits``, ``Prices``
and ``OrdExUnits`` live here; ledger 4.2 creates the file because the Conway
protocol parameters are the first thing that needs it, S5 owns the rest of
``ledger/core/plutus/``). It is the one definition of these types in the repo.

Haskell: ``Cardano.Ledger.Plutus.ExUnits``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/ExUnits.hs,
``ExUnits.hs`` below).

CBOR goes through the serialization layer (``vibe.cardano.binary``, the port of
``cardano-ledger-binary``): ``enc_cbor`` writes to its ``Encoder``, ``decode``
reads from its ``Decoder``. JSON follows the aeson instances
(:mod:`vibe.cardano.ledger.core._aeson`). The encoder and the JSON helpers are
imported lazily, so this module imports only the standard library and other
contracts at import time.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self

from vibe.cardano.binary.decoding import Decoder, Version, decode_full_decoder

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import NonNegativeInterval
    from vibe.cardano.ledger.core.coin import Coin

__haskell_api__ = "Cardano.Ledger.Plutus.ExUnits"

__all__ = [
    "ExUnits",
    "OrdExUnits",
    "Prices",
    "point_wise_ex_units",
    "txscriptfee",
    "zip_semi_ex_units",
]

#: ``vibe.cardano.binary.encoder.Encoder`` (not a contract module: imported when
#: an encoding runs).
_Encoder = Any
_INT64_MAX = 2**63 - 1
_WORD64_MAX = 2**64 - 1


def _aeson():  # type: ignore[no-untyped-def]
    from vibe.cardano.ledger.core import _aeson

    return _aeson


def _serialize(encoding: Callable[[_Encoder], None]) -> bytes:
    """``serialize'``: the bytes ``encoding`` writes (no encoder here reads the version)."""
    from vibe.cardano.binary.encoder import serialize_encoding

    return serialize_encoding(Version(9), encoding)


def _full(data: bytes, version: int, decode: Callable[[Decoder], Any], label: str) -> Any:
    """``decodeFullDecoder version label`` (Decoding.hs:109-127)."""
    return decode_full_decoder(Version(version), label, decode, data)


#: ``natVersion @12``: from here ``ExUnits``/``Prices`` decode with
#: ``decodeRecordNamed``; below it with the ``RecD`` coder (ExUnits.hs:208-243).
_RECORD_NAMED_VERSION = 12


def _decode_record(d: Decoder, name: str, arity: int, body: Callable[[Decoder], Any]) -> Any:
    """The version-gated record decoder of ``ExUnits`` and ``Prices``.

    From version 12, ``decodeRecordNamed name (const arity)``: a definite
    length ``arity``, or an indefinite list closed by a break after the fields
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Decoder.hs:644-698).

    Below version 12, ``decode (RecD c <! … <! …)``. ``decodeCount (RecD cn) n
    = decodeRecordNamed "RecD" (const n) (pure (n, cn))``
    (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/Coders.hs:482)
    runs the list-length check around ``pure``, *before* the fields are read:
    a definite length must equal ``arity``, and an indefinite list must be
    followed at once by a break ("Excess terms in array"). So a non-empty
    record in indefinite-length encoding is rejected. The 11.2.4 ledger oracle
    agrees: a Conway tx whose ``ParameterChange`` carries an indefinite-length
    ``maxTxExUnits`` or ``executionUnitPrices`` fails at protocol versions 9
    and 11 with ``"An error occured while decoding RecD. Error: Excess terms
    in array"``.
    """
    from vibe.cardano.binary.decoder import decode_record_named

    if d.version >= _RECORD_NAMED_VERSION:
        return decode_record_named(d, name, lambda _x: arity, body)
    decode_record_named(d, "RecD", lambda _x: arity, lambda _d: None)
    return body(d)


@dataclass(frozen=True, slots=True)
class ExUnits:
    """Execution units: memory and CPU steps (``pattern ExUnits``, ExUnits.hs:104-144).

    Both are ``Natural``. Haskell deliberately has no ``Ord`` instance (the comment
    among the deriving clauses of ``data ExUnits' a``, ExUnits.hs:81-86): compare with
    :func:`point_wise_ex_units`, or wrap in :class:`OrdExUnits`.
    """

    mem: int
    steps: int

    def __post_init__(self) -> None:
        if self.mem < 0 or self.steps < 0:
            raise ValueError("ExUnits fields are Natural")

    def __add__(self, other: ExUnits) -> ExUnits:
        """``Semigroup`` (``Measure``, pointwise sum, ExUnits.hs:81-92)."""
        return ExUnits(self.mem + other.mem, self.steps + other.steps)

    def enc_cbor(self, e: _Encoder) -> None:
        """``encCBOR``: ``Rec ExUnits !> To m !> To s`` = ``[mem, steps]`` (ExUnits.hs:205-206)."""
        e.encode_list_len(2)
        e.encode_natural(self.mem)
        e.encode_natural(self.steps)

    def to_cbor(self) -> bytes:
        """``serialize'`` of :meth:`enc_cbor`."""
        return _serialize(self.enc_cbor)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        """``decCBOR`` (ExUnits.hs:208-230): a 2-record of ``Word64``s, each ≤ ``maxBound :: Int64``."""

        def dec_nat(d: Decoder) -> int:
            x = d.decode_word64()
            if x > _INT64_MAX:
                d.fail("ExUnits field: values must not exceed maxBound :: Int64")
            return x

        return _decode_record(d, "ExUnits", 2, lambda d: cls(dec_nat(d), dec_nat(d)))

    def to_json(self) -> dict[str, int]:
        """``toJSON`` (ExUnits.hs:112-118): ``object ["memory", "steps"]``."""
        return {"memory": self.mem, "steps": self.steps}

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON`` (ExUnits.hs:120-130): ``memory``/``exUnitsMem``, ``steps``/``exUnitsSteps``.

        Each is ``checkWord64Bounds =<< (o .: primary <|> o .: alt)``: the
        ``Natural`` parse picks the key, and the ``Word64`` bound is checked
        after the alternative, so an out-of-bounds ``memory`` fails even when
        ``exUnitsMem`` is present and valid.
        """
        a = _aeson()
        o = a.with_object("exUnits", v)

        def field(primary: str, alt: str) -> int:
            n = a.alternative(
                lambda: a.field(o, primary, a.parse_natural),
                lambda: a.field(o, alt, a.parse_natural),
            )
            if n > _WORD64_MAX:
                raise a.JsonParseError(f"Unit out of bounds for Word64: {n}")
            return n

        return cls(field("memory", "exUnitsMem"), field("steps", "exUnitsSteps"))


def zip_semi_ex_units(f: Callable[[int, int], Any], a: ExUnits, b: ExUnits) -> tuple[Any, Any]:
    """``zipSemiExUnits f a b = f m1 m2 <> f s1 s2`` (ExUnits.hs:156-157).

    Returns the two results; callers combine them with their semigroup.
    """
    return f(a.mem, b.mem), f(a.steps, b.steps)


def point_wise_ex_units(op: Callable[[int, int], bool], a: ExUnits, b: ExUnits) -> bool:
    """``pointWiseExUnits op a b = op memA memB && op stepsA stepsB`` (ExUnits.hs:152-153)."""
    m, s = zip_semi_ex_units(op, a, b)
    return bool(m) and bool(s)


@dataclass(frozen=True, slots=True)
class OrdExUnits:
    """``newtype OrdExUnits = OrdExUnits {unOrdExUnits :: ExUnits}`` (ExUnits.hs:162-167).

    ``Ord`` is ``zipSemiExUnits compare``: memory first, then steps
    (lexicographic). CBOR and JSON are the inner ``ExUnits``'.
    """

    un_ord_ex_units: ExUnits

    def _key(self) -> tuple[int, int]:
        return (self.un_ord_ex_units.mem, self.un_ord_ex_units.steps)

    def __lt__(self, other: OrdExUnits) -> bool:
        return self._key() < other._key()

    def __le__(self, other: OrdExUnits) -> bool:
        return self._key() <= other._key()

    def __gt__(self, other: OrdExUnits) -> bool:
        return self._key() > other._key()

    def __ge__(self, other: OrdExUnits) -> bool:
        return self._key() >= other._key()

    def enc_cbor(self, e: _Encoder) -> None:
        """Newtype-derived: the inner ``ExUnits``."""
        self.un_ord_ex_units.enc_cbor(e)

    def to_cbor(self) -> bytes:
        """``serialize'`` of :meth:`enc_cbor`."""
        return _serialize(self.enc_cbor)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        return cls(ExUnits.decode(d))

    def to_json(self) -> dict[str, int]:
        return self.un_ord_ex_units.to_json()

    @classmethod
    def from_json(cls, v: object) -> Self:
        return cls(ExUnits.from_json(v))


@dataclass(frozen=True, slots=True)
class Prices:
    """Prices per execution unit: ``Prices {prMem, prSteps :: NonNegativeInterval}`` (ExUnits.hs:172-178).

    ``Ord`` is the derived one (``prMem`` first, then ``prSteps``).
    """

    pr_mem: NonNegativeInterval
    pr_steps: NonNegativeInterval

    def __lt__(self, other: Prices) -> bool:
        return (self.pr_mem, self.pr_steps) < (other.pr_mem, other.pr_steps)

    def enc_cbor(self, e: _Encoder) -> None:
        """``encCBOR (Prices m s) = Rec Prices !> To m !> To s`` (ExUnits.hs:232-233)."""
        e.encode_list_len(2)
        self.pr_mem.enc_cbor(e)
        self.pr_steps.enc_cbor(e)

    def to_cbor(self) -> bytes:
        """``serialize'`` of :meth:`enc_cbor`."""
        return _serialize(self.enc_cbor)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode, cls.__name__)

    @classmethod
    def decode(cls, d: Decoder) -> Self:
        """``decCBOR`` (ExUnits.hs:235-243): a 2-record of ``NonNegativeInterval``s."""
        from vibe.cardano.ledger.core.base_types import NonNegativeInterval

        return _decode_record(
            d,
            "Prices",
            2,
            lambda d: cls(NonNegativeInterval.decode(d), NonNegativeInterval.decode(d)),
        )

    def to_json(self) -> dict[str, object]:
        """``toJSON`` (ExUnits.hs:182-187): ``object`` → keys in aeson ``KeyMap`` order."""
        return {"priceMemory": self.pr_mem.to_json(), "priceSteps": self.pr_steps.to_json()}

    @classmethod
    def from_json(cls, v: object) -> Self:
        """``parseJSON`` (ExUnits.hs:189-194): ``priceSteps``/``prSteps``, ``priceMemory``/``prMem``."""
        from vibe.cardano.ledger.core.base_types import NonNegativeInterval

        a = _aeson()
        o = a.with_object("prices", v)

        def field(primary: str, alt: str) -> NonNegativeInterval:
            return a.alternative(
                lambda: a.field(o, primary, NonNegativeInterval.from_json),
                lambda: a.field(o, alt, NonNegativeInterval.from_json),
            )

        steps = field("priceSteps", "prSteps")
        mem = field("priceMemory", "prMem")
        return cls(pr_mem=mem, pr_steps=steps)


def txscriptfee(prices: Prices, ex_units: ExUnits) -> Coin:
    """``txscriptfee``: ⌈mem·prMem + steps·prSteps⌉ lovelace (ExUnits.hs:198-203)."""
    from vibe.cardano.ledger.core.coin import Coin

    total = ex_units.mem * prices.pr_mem.unbound_rational() + (
        ex_units.steps * prices.pr_steps.unbound_rational()
    )
    return Coin(math.ceil(total))
