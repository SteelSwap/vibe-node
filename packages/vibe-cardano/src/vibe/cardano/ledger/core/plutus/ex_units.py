"""Cardano.Ledger.Plutus.ExUnits -- execution units and their prices.

Contract module (rework plan §11.1 coordinator ruling: ``ExUnits``, ``Prices``
and ``OrdExUnits`` live here; ledger 4.2 creates the file because the Conway
protocol parameters are the first thing that needs it, S5 owns the rest of
``ledger/core/plutus/``). It is the one definition of these types in the repo.

Haskell: ``Cardano.Ledger.Plutus.ExUnits``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/ExUnits.hs,
``ExUnits.hs`` below).

CBOR follows ``cardano-ledger-binary`` token by token through the interim
:mod:`vibe.cardano.ledger.core._cbor` reader; JSON follows the aeson instances
(:mod:`vibe.cardano.ledger.core._aeson`). Both are imported lazily, so this
module imports only the standard library and other contracts at import time.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Self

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

_Reader = Any
_INT64_MAX = 2**63 - 1
_WORD64_MAX = 2**64 - 1


def _cbor():  # type: ignore[no-untyped-def]
    from vibe.cardano.ledger.core import _cbor

    return _cbor


def _aeson():  # type: ignore[no-untyped-def]
    from vibe.cardano.ledger.core import _aeson

    return _aeson


def _full(data: bytes, version: int, decode: Callable[[_Reader], Any]) -> Any:
    from vibe.cardano.ledger.core._cbor import Reader

    r = Reader(data, version)
    out = decode(r)
    r.finish()
    return out


#: ``natVersion @12``: from here ``ExUnits``/``Prices`` decode with
#: ``decodeRecordNamed``; below it with the ``RecD`` coder (ExUnits.hs:208-243).
_RECORD_NAMED_VERSION = 12


def _decode_record(r: _Reader, name: str, arity: int, body: Callable[[], Any]) -> Any:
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
    if r.version >= _RECORD_NAMED_VERSION:
        n = r.decode_list_len_or_indef()
        out = body()
        r.end_list_like(name, n, arity)
        return out
    n = r.decode_list_len_or_indef()
    r.end_list_like("RecD", n, arity)
    return body()


@dataclass(frozen=True, slots=True)
class ExUnits:
    """Execution units: memory and CPU steps (``pattern ExUnits``, ExUnits.hs:104-144).

    Both are ``Natural``. Haskell deliberately has no ``Ord`` instance
    (ExUnits.hs:86): compare with :func:`point_wise_ex_units`, or wrap in
    :class:`OrdExUnits`.
    """

    mem: int
    steps: int

    def __post_init__(self) -> None:
        if self.mem < 0 or self.steps < 0:
            raise ValueError("ExUnits fields are Natural")

    def __add__(self, other: ExUnits) -> ExUnits:
        """``Semigroup`` (``Measure``, pointwise sum, ExUnits.hs:81-92)."""
        return ExUnits(self.mem + other.mem, self.steps + other.steps)

    def to_cbor(self) -> bytes:
        """``encCBOR``: ``Rec ExUnits !> To m !> To s`` = ``[mem, steps]`` (ExUnits.hs:205-206)."""
        c = _cbor()
        return c.enc_list_len(2) + c.enc_integer(self.mem) + c.enc_integer(self.steps)

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decCBOR`` (ExUnits.hs:208-230): a 2-record of ``Word64``s, each ≤ ``maxBound :: Int64``."""

        def dec_nat() -> int:
            x = r.decode_word(_WORD64_MAX)
            if x > _INT64_MAX:
                raise _cbor().CborDecodeError(
                    "ExUnits field: values must not exceed maxBound :: Int64"
                )
            return x

        return _decode_record(r, "ExUnits", 2, lambda: cls(dec_nat(), dec_nat()))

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
                lambda: a.parse_natural(a.required(o, primary)),
                lambda: a.parse_natural(a.required(o, alt)),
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

    def to_cbor(self) -> bytes:
        return self.un_ord_ex_units.to_cbor()

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        return cls(ExUnits.decode(r))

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

    def to_cbor(self) -> bytes:
        """``encCBOR (Prices m s) = Rec Prices !> To m !> To s`` (ExUnits.hs:232-233)."""
        return _cbor().enc_list_len(2) + self.pr_mem.to_cbor() + self.pr_steps.to_cbor()

    @classmethod
    def from_cbor(cls, data: bytes, version: int) -> Self:
        return _full(data, version, cls.decode)

    @classmethod
    def decode(cls, r: _Reader) -> Self:
        """``decCBOR`` (ExUnits.hs:235-243): a 2-record of ``NonNegativeInterval``s."""
        from vibe.cardano.ledger.core.base_types import NonNegativeInterval

        return _decode_record(
            r,
            "Prices",
            2,
            lambda: cls(NonNegativeInterval.decode(r), NonNegativeInterval.decode(r)),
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
                lambda: NonNegativeInterval.from_json(a.required(o, primary)),
                lambda: NonNegativeInterval.from_json(a.required(o, alt)),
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
