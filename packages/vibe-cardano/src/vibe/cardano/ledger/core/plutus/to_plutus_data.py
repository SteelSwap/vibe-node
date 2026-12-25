"""``Cardano.Ledger.Plutus.ToPlutusData``: ledger values as Plutus ``Data`` and back.

Ports ``vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/ToPlutusData.hs``
(cardano-ledger 8af7a3a9, the cardano-node 11.2.4 pin; ``ToPlutusData.hs`` below).
The class has one ``toPlutusData``/``fromPlutusData`` pair per type; here each
instance is a pair of functions, and a ``fromPlutusData`` ``Nothing`` is ``None``.
The instances for type constructors (lists, ``StrictMaybe``, ``Map``) take the
element functions.

PlutusV1/V2 contexts carry none of these (module 5.9a ports them for completeness
of the shared core); PlutusV3's ``ParameterChange`` proposals and the
``ChangedParameters`` of the governance context use them (5.9b).

| Python | Haskell (ToPlutusData.hs) |
|---|---|
| :func:`list_to_data` / :func:`list_from_data` | ``[a]`` (:55-58): ``List`` |
| :func:`strict_maybe_to_data` / :func:`strict_maybe_from_data` | ``StrictMaybe a`` (:60-65): ``Constr 1 []`` / ``Constr 0 [x]`` |
| :func:`map_to_data` / :func:`map_from_data` | ``Map a b`` (:67-73): ``Map`` of ``toAscList``; ``fromList`` back (last key wins) |
| :func:`version_to_data` / :func:`version_from_data` | ``Version`` (:77-80): ``mkVersion`` |
| :func:`prot_ver_to_data` / :func:`prot_ver_from_data` | ``ProtVer`` (:82-85) |
| :func:`rational_to_data` / :func:`rational_from_data` | ``Rational`` (:87-90): ``List [I n, I d]``, ``%.`` with a non-zero denominator |
| :func:`bounded_ratio_to_data` / :func:`bounded_ratio_from_data` | ``UnitInterval``, ``NonNegativeInterval``, ``PositiveInterval`` (:92-102): ``boundRational`` |
| :func:`cost_models_to_data` / :func:`cost_models_from_data` | ``CostModels`` (:104-108): ``flattenCostModels`` / ``mkCostModelsLenient`` |
| :func:`ex_units_to_data` / :func:`ex_units_from_data` | ``ExUnits`` (:110-113) |
| :func:`prices_to_data` / :func:`prices_from_data` | ``Prices`` (:115-120) |
| :func:`integer_to_data` / :func:`integer_from_data` | ``Integer``; ``Coin`` and its newtypes (``Milliseconds32``, ``SlotInterval``, ``OrdExUnits``, ``EpochInterval`` derive the field's) |
| :func:`natural_from_data`, :func:`word_from_data` | ``Natural``, ``Word8``/``16``/``32``/``Word`` (:131-169): bounds checked; ``CompactForm Coin`` and ``CoinPerByte`` (:122-129) are ``Word64`` |

``NonZero a`` (:171-173) is ``a`` with zero refused (``nonZero``); ``Nonce`` (:175-177)
is ``error "unsupported"`` in both directions (:func:`nonce_to_data` raises).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from fractions import Fraction
from typing import TypeVar

from vibe.cardano.core_types import PlutusConstr, PlutusData, PlutusInteger, PlutusList, PlutusMap

__all__ = [
    "bounded_ratio_from_data",
    "bounded_ratio_to_data",
    "cost_models_from_data",
    "cost_models_to_data",
    "ex_units_from_data",
    "ex_units_to_data",
    "integer_from_data",
    "integer_to_data",
    "list_from_data",
    "list_to_data",
    "map_from_data",
    "map_to_data",
    "natural_from_data",
    "non_zero_from_data",
    "nonce_to_data",
    "prices_from_data",
    "prices_to_data",
    "prot_ver_from_data",
    "prot_ver_to_data",
    "rational_from_data",
    "rational_to_data",
    "strict_maybe_from_data",
    "strict_maybe_to_data",
    "version_from_data",
    "version_to_data",
    "word_from_data",
]

A = TypeVar("A")
B = TypeVar("B")

#: ``maxBound`` of ``Word8``, ``Word16``, ``Word32``, ``Word64`` / ``Word``.
WORD_MAX = {8: 0xFF, 16: 0xFFFF, 32: 0xFFFF_FFFF, 64: 0xFFFF_FFFF_FFFF_FFFF}


def _int(d: PlutusData) -> int | None:
    return d.value if isinstance(d, PlutusInteger) else None


def _list(d: PlutusData) -> list[PlutusData] | None:
    return list(d.value) if isinstance(d, PlutusList) else None


# --- type constructors (ToPlutusData.hs:55-73) ---------------------------------------


def list_to_data(xs: Sequence[A], f: Callable[[A], PlutusData]) -> PlutusData:
    """``toPlutusData xs = List (map toPlutusData xs)``."""
    return PlutusList([f(x) for x in xs])


def list_from_data(d: PlutusData, f: Callable[[PlutusData], A | None]) -> list[A] | None:
    """``fromPlutusData (List xs) = mapM fromPlutusData xs``."""
    xs = _list(d)
    if xs is None:
        return None
    out = []
    for x in xs:
        v = f(x)
        if v is None:
            return None
        out.append(v)
    return out


def strict_maybe_to_data(x: A | None, f: Callable[[A], PlutusData]) -> PlutusData:
    """``SNothing`` is ``Constr 1 []``, ``SJust x`` is ``Constr 0 [x]``."""
    return PlutusConstr(1, []) if x is None else PlutusConstr(0, [f(x)])


def strict_maybe_from_data(
    d: PlutusData, f: Callable[[PlutusData], A | None]
) -> tuple[bool, A | None] | None:
    """``Just SNothing`` is ``(True, None)``, ``Just (SJust x)`` ``(True, x)``, ``Nothing`` ``None``."""
    if isinstance(d, PlutusConstr):
        if d.constructor == 1 and len(d.fields) == 0:
            return True, None
        if d.constructor == 0 and len(d.fields) == 1:
            v = f(d.fields[0])
            return None if v is None else (True, v)
    return None


def map_to_data(
    m: Mapping[A, B], fk: Callable[[A], PlutusData], fv: Callable[[B], PlutusData]
) -> PlutusData:
    """``Map $ map (\\(a, b) -> ...) (Map.toAscList m)``: ascending keys."""
    return PlutusMap(tuple((fk(k), fv(m[k])) for k in sorted(m)))


def map_from_data(
    d: PlutusData, fk: Callable[[PlutusData], A | None], fv: Callable[[PlutusData], B | None]
) -> dict[A, B] | None:
    """``Map.fromList <$> mapM ...``: every pair must parse; a repeated key keeps the last."""
    if not isinstance(d, PlutusMap):
        return None
    out: dict[A, B] = {}
    for k, v in d.items():
        kk, vv = fk(k), fv(v)
        if kk is None or vv is None:
            return None
        out[kk] = vv
    return dict(sorted(out.items()))  # type: ignore[type-var]


# --- numbers (ToPlutusData.hs:122-169) -----------------------------------------------


def integer_to_data(n: int) -> PlutusData:
    """``Integer`` (and ``Coin``, ``Natural``, the ``Word`` types): ``I n``."""
    return PlutusInteger(int(n))


def integer_from_data(d: PlutusData) -> int | None:
    """``fromPlutusData (I n) = Just n``."""
    return _int(d)


def natural_from_data(d: PlutusData) -> int | None:
    """``Natural``: ``I n`` with ``n >= 0``."""
    n = _int(d)
    return n if n is not None and n >= 0 else None


def word_from_data(d: PlutusData, bits: int) -> int | None:
    """``Word8``/``Word16``/``Word32``/``Word``: ``I n`` with ``0 <= n <= maxBound``.

    ``CompactForm Coin`` and ``CoinPerByte`` are ``Word64`` (``toCompact`` refuses
    a value outside it).
    """
    n = _int(d)
    return n if n is not None and 0 <= n <= WORD_MAX[bits] else None


def non_zero_from_data(d: PlutusData, f: Callable[[PlutusData], A | None]) -> A | None:
    """``NonZero a``: ``nonZero =<< fromPlutusData x``."""
    v = f(d)
    return None if v is None or v == 0 else v


def nonce_to_data(_nonce: object) -> PlutusData:
    """``instance ToPlutusData Nonce``: ``error "unsupported"`` (ToPlutusData.hs:175-177)."""
    raise NotImplementedError("unsupported")


# --- protocol-parameter types (ToPlutusData.hs:77-120) -------------------------------


def version_to_data(v: int) -> PlutusData:
    """``I (getVersion v)``."""
    return PlutusInteger(int(v))


def version_from_data(d: PlutusData) -> object | None:
    """``mkVersion n``: ``Nothing`` outside ``Word32`` or ``[MinVersion, MaxVersion]``."""
    from vibe.cardano.binary.decoding import MAX_VERSION, MIN_VERSION, Version

    n = _int(d)
    if n is None or not MIN_VERSION <= n <= MAX_VERSION:
        return None
    return Version(n)


def prot_ver_to_data(pv: object) -> PlutusData:
    """``List [toPlutusData (pvMajor pv), toPlutusData (pvMinor pv)]``."""
    return PlutusList([version_to_data(pv.major), integer_to_data(pv.minor)])  # type: ignore[attr-defined]


def prot_ver_from_data(d: PlutusData) -> object | None:
    """``List [major, minor]``: a ``Version`` and a ``Word32`` (``pvMinor :: Word32``)."""
    from vibe.cardano.ledger.core.base_types import ProtVer

    xs = _list(d)
    if xs is None or len(xs) != 2:
        return None
    major, minor = version_from_data(xs[0]), word_from_data(xs[1], 32)
    if major is None or minor is None:
        return None
    return ProtVer(int(major), minor)  # type: ignore[call-overload,arg-type]


def rational_to_data(r: Fraction) -> PlutusData:
    """``toPlutusData (num :% denom) = List [I num, I denom]`` (normalised, positive denominator)."""
    r = Fraction(r)
    return PlutusList([PlutusInteger(r.numerator), PlutusInteger(r.denominator)])


def rational_from_data(d: PlutusData) -> Fraction | None:
    """``List [I num, I denom]`` with ``denom /= 0``: ``num %. denom`` (reduced)."""
    xs = _list(d)
    if xs is None or len(xs) != 2:
        return None
    n, m = _int(xs[0]), _int(xs[1])
    if n is None or m is None or m == 0:
        return None
    return Fraction(n, m)


def bounded_ratio_to_data(x: object) -> PlutusData:
    """``UnitInterval``, ``NonNegativeInterval``, ``PositiveInterval``: ``toPlutusData . unboundRational``."""
    return rational_to_data(x.unbound_rational())  # type: ignore[attr-defined]


def bounded_ratio_from_data(d: PlutusData, cls: type) -> object | None:
    """``boundRational =<< fromPlutusData x`` for the bounded-ratio class ``cls``."""
    r = rational_from_data(d)
    return None if r is None else cls.bound_rational(r)  # type: ignore[attr-defined]


def cost_models_to_data(cms: object) -> PlutusData:
    """``toPlutusData $ fmap toInteger <$> flattenCostModels costModels``."""
    from vibe.cardano.ledger.core.plutus.cost_models import flatten_cost_models

    flat = flatten_cost_models(cms)  # type: ignore[arg-type]
    return map_to_data(flat, integer_to_data, lambda ps: list_to_data(ps, integer_to_data))


def cost_models_from_data(d: PlutusData) -> object | None:
    """``Map Word8 [Integer]`` then ``mkCostModelsLenient (Map.map (map fromInteger) ...)``.

    ``fromInteger`` to ``Int64`` wraps around, as GHC's does; a known language whose
    model fails to build is ``Nothing`` (``MonadFail Maybe``).
    """
    from vibe.cardano.ledger.core.plutus.cost_models import mk_cost_models_lenient

    raw = map_from_data(
        d, lambda k: word_from_data(k, 8), lambda v: list_from_data(v, integer_from_data)
    )
    if raw is None:
        return None
    wrapped = {k: [((p + 2**63) % 2**64) - 2**63 for p in ps] for k, ps in raw.items()}
    try:
        return mk_cost_models_lenient(wrapped)
    except ValueError:
        return None


def ex_units_to_data(ex: object) -> PlutusData:
    """``toPlutusData (ExUnits a b) = List [toPlutusData a, toPlutusData b]`` (mem, steps)."""
    return PlutusList([integer_to_data(ex.mem), integer_to_data(ex.steps)])  # type: ignore[attr-defined]


def ex_units_from_data(d: PlutusData) -> object | None:
    """``List [x, y]`` of two ``Natural``."""
    from vibe.cardano.ledger.core.plutus.ex_units import ExUnits

    xs = _list(d)
    if xs is None or len(xs) != 2:
        return None
    mem, steps = natural_from_data(xs[0]), natural_from_data(xs[1])
    return None if mem is None or steps is None else ExUnits(mem, steps)


def prices_to_data(p: object) -> PlutusData:
    """``List [toPlutusData (prMem p), toPlutusData (prSteps p)]``."""
    return PlutusList([bounded_ratio_to_data(p.pr_mem), bounded_ratio_to_data(p.pr_steps)])  # type: ignore[attr-defined]


def prices_from_data(d: PlutusData) -> object | None:
    """``List [x, y]`` of two ``NonNegativeInterval``."""
    from vibe.cardano.ledger.core.base_types import NonNegativeInterval
    from vibe.cardano.ledger.core.plutus.ex_units import Prices

    xs = _list(d)
    if xs is None or len(xs) != 2:
        return None
    m = bounded_ratio_from_data(xs[0], NonNegativeInterval)
    s = bounded_ratio_from_data(xs[1], NonNegativeInterval)
    return None if m is None or s is None else Prices(m, s)  # type: ignore[arg-type]
