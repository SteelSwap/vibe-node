"""The aeson and scientific behaviour the ledger's JSON instances rely on.

The Haskell ledger's ``ToJSON``/``FromJSON`` instances are written against
``aeson`` (JSON values, the ``Parser`` monad) and ``scientific`` (every JSON
number is a ``Scientific``: an arbitrary-precision coefficient and a base-10
exponent). This module ports the parts the ledger types use, so their JSON
decodes and encodes exactly as Haskell's does:

* JSON numbers are read as :class:`int` (no fraction or exponent) or
  :class:`decimal.Decimal` (everything else), never ``float``: a
  ``Decimal``'s ``(digits, exponent)`` is a ``Scientific`` and keeps every
  digit. ``NaN``/``Infinity`` are rejected, as aeson does.
* Output numbers: an ``int`` prints as an integer; a ``Decimal`` prints as
  aeson prints a ``Scientific``: an integer when the exponent is in
  ``[0, 1024]``, otherwise ``formatScientific Generic Nothing``.
* Objects keep insertion order. Haskell values built with ``object`` go
  through aeson's ``KeyMap`` and come out in key order, so callers build those
  dicts with sorted keys; values built with ``pairs`` (``KeyValuePairs``) keep
  the order the instance lists them in.

Haskell sources (not vendored; versions pinned by cardano-node 11.2.4's
``cabal.project`` freeze): ``Data.Aeson.Types.FromJSON`` (``parseBoundedIntegral``,
``parseIntegral``, the ``Natural``/``Ratio`` instances),
``Data.Aeson.Encoding.Builder.scientific``, ``Data.Scientific``
(``normalize``, ``toDecimalDigits``, ``formatScientificBuilder``,
``fromRationalRepetendLimited``). Where a ledger instance depends on one of
these, its docstring cites the ledger line; this module is the shared port.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from decimal import Decimal
from fractions import Fraction
from typing import Any, TypeVar

__all__ = [
    "JsonParseError",
    "alternative",
    "dumps",
    "from_rational_repetend_limited",
    "loads",
    "optional",
    "parse_bounded_integral",
    "parse_integer",
    "parse_natural",
    "parse_word_key",
    "rational_from_json",
    "rational_to_json",
    "required",
    "scientific",
    "with_array",
    "with_object",
]

T = TypeVar("T")

#: aeson refuses to turn a ``Scientific`` with a larger exponent into an
#: integral type (``withBoundedScientific``); guards against huge ``10^e``.
_MAX_EXPONENT = 1024


class JsonParseError(ValueError):
    """A failed aeson ``Parser`` (``fail`` / ``typeMismatch``)."""


# ---------------------------------------------------------------------------
# Reading and writing JSON text
# ---------------------------------------------------------------------------


def _reject_constant(name: str) -> Any:
    raise JsonParseError(f"not a JSON number: {name}")


def loads(text: str | bytes) -> Any:
    """Parse JSON text; numbers become ``int`` or exact ``Decimal`` (``Scientific``)."""
    return json.loads(text, parse_float=Decimal, parse_int=int, parse_constant=_reject_constant)


def _is_number(v: object) -> bool:
    return isinstance(v, (int, Decimal)) and not isinstance(v, bool)


def scientific(v: object) -> tuple[int, int]:
    """The normalised ``(coefficient, base10Exponent)`` of a JSON number.

    ``Data.Scientific.normalize``: trailing zeros of the coefficient move into
    the exponent; zero is ``(0, 0)``.
    """
    if not _is_number(v):
        raise JsonParseError(f"expected Number, but encountered {_kind(v)}")
    if isinstance(v, int):
        c, e = v, 0
    else:
        if not v.is_finite():
            raise JsonParseError(f"not a JSON number: {v}")
        sign, digits, exp = v.as_tuple()
        c = int("".join(map(str, digits)) or "0") * (-1 if sign else 1)
        e = int(exp)
    if c == 0:
        return 0, 0
    while c % 10 == 0:
        c //= 10
        e += 1
    return c, e


def _to_decimal_digits(c: int, e: int) -> tuple[str, int]:
    """``toDecimalDigits`` of the non-negative ``c·10^e``: ``(digits, E)`` with value ``0.digits·10^E``."""
    if c == 0:
        return "0", 0
    ds = str(c)
    stripped = ds.rstrip("0")
    e += len(ds) - len(stripped)
    return stripped, len(stripped) + e


def _format_generic(c: int, e: int) -> str:
    """``formatScientificBuilder Generic Nothing`` (Data.Scientific)."""
    sign = "-" if c < 0 else ""
    ds, ex = _to_decimal_digits(abs(c), e)
    if ex < 0 or ex > 7:  # Exponent
        if ds == "0":
            return sign + "0.0e0"
        if len(ds) == 1:
            return f"{sign}{ds}.0e{ex - 1}"
        return f"{sign}{ds[0]}.{ds[1:]}e{ex - 1}"
    if ex <= 0:  # Fixed, |value| < 1
        return f"{sign}0.{'0' * -ex}{ds}"
    whole = ds[:ex].ljust(ex, "0")
    frac = ds[ex:]
    return f"{sign}{whole or '0'}.{frac or '0'}"


def _number_text(v: int | Decimal) -> str:
    """Aeson's number encoder (``Data.Aeson.Encoding.Builder.scientific``)."""
    if isinstance(v, int):
        return str(v)
    sign, digits, exp = v.as_tuple()
    c = int("".join(map(str, digits)) or "0") * (-1 if sign else 1)
    e = int(exp)
    if e < 0 or e > _MAX_EXPONENT:
        return _format_generic(c, e)
    return str(c * 10**e)


def _dump(v: Any, out: list[str]) -> None:
    if v is None:
        out.append("null")
    elif v is True:
        out.append("true")
    elif v is False:
        out.append("false")
    elif _is_number(v):
        out.append(_number_text(v))
    elif isinstance(v, str):
        out.append(json.dumps(v, ensure_ascii=False))
    elif isinstance(v, Mapping):
        out.append("{")
        for i, (k, x) in enumerate(v.items()):
            if i:
                out.append(",")
            out.append(json.dumps(k, ensure_ascii=False))
            out.append(":")
            _dump(x, out)
        out.append("}")
    elif isinstance(v, (list, tuple)):
        out.append("[")
        for i, x in enumerate(v):
            if i:
                out.append(",")
            _dump(x, out)
        out.append("]")
    else:
        raise TypeError(f"not a JSON value: {type(v).__name__}")


def dumps(v: Any) -> str:
    """Compact JSON text as aeson's ``encode`` writes it (no whitespace)."""
    out: list[str] = []
    _dump(v, out)
    return "".join(out)


# ---------------------------------------------------------------------------
# Parser combinators
# ---------------------------------------------------------------------------


def _kind(v: object) -> str:
    if v is None:
        return "Null"
    if isinstance(v, bool):
        return "Boolean"
    if _is_number(v):
        return "Number"
    if isinstance(v, str):
        return "String"
    if isinstance(v, list):
        return "Array"
    if isinstance(v, dict):
        return "Object"
    return type(v).__name__


def with_object(name: str, v: object) -> dict[str, Any]:
    """``withObject name``."""
    if not isinstance(v, dict):
        raise JsonParseError(f"parsing {name} failed, expected Object, but encountered {_kind(v)}")
    return v


def with_array(name: str, v: object) -> list[Any]:
    """``withArray name``."""
    if not isinstance(v, list):
        raise JsonParseError(f"parsing {name} failed, expected Array, but encountered {_kind(v)}")
    return v


_MISSING = object()


def required(o: Mapping[str, Any], key: str) -> Any:
    """``o .: key``: the value, failing when the key is absent."""
    v = o.get(key, _MISSING)
    if v is _MISSING:
        raise JsonParseError(f"key {key!r} not found")
    return v


def optional(o: Mapping[str, Any], key: str) -> tuple[bool, Any]:
    """``o .:! key`` (and ``.:?``): ``(present, value)``; a present key is parsed, even ``null``."""
    v = o.get(key, _MISSING)
    return (False, None) if v is _MISSING else (True, v)


def alternative(first: Callable[[], T], second: Callable[[], T]) -> T:
    """``p <|> q`` in ``Parser``: ``q`` runs when ``p`` fails; ``q``'s failure is reported."""
    try:
        return first()
    except JsonParseError:
        return second()


def _integral(v: object, name: str) -> int:
    c, e = scientific(v)
    if e < 0:
        raise JsonParseError(f"parsing {name} failed, unexpected floating number {v}")
    if e > _MAX_EXPONENT:
        raise JsonParseError(f"parsing {name} failed, found a number with exponent {e}")
    return c * 10**e


def parse_integer(v: object, name: str = "Integer") -> int:
    """``parseJSON :: Integer`` (``parseIntegral``): an integral number."""
    return _integral(v, name)


def parse_natural(v: object) -> int:
    """``parseJSON :: Natural``: a non-negative integral number."""
    n = _integral(v, "Natural")
    if n < 0:
        raise JsonParseError("parsing Natural failed, unexpected negative number")
    return n


def parse_bounded_integral(v: object, lo: int, hi: int, name: str) -> int:
    """``parseBoundedIntegral`` (``Word8``…``Word64``, ``Int64``): integral and in ``[lo, hi]``."""
    if not _is_number(v):
        raise JsonParseError(f"parsing {name} failed, expected Number, but encountered {_kind(v)}")
    c, e = scientific(v)
    if e < 0 or e > _MAX_EXPONENT or not lo <= c * 10**e <= hi:
        raise JsonParseError(
            f"parsing {name} failed, value is either floating or will cause over or underflow {v}"
        )
    return c * 10**e


_NUMBER_TEXT = re.compile(r"-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?")


def parse_word_key(key: str, bits: int) -> int:
    """``FromJSONKey Word8``/``Word16``…: the object key read as a JSON number, then bounded."""
    if not _NUMBER_TEXT.fullmatch(key):
        raise JsonParseError(f"parsing Word{bits} failed, expected a number but got {key!r}")
    return parse_bounded_integral(loads(key), 0, 2**bits - 1, f"Word{bits}")


# ---------------------------------------------------------------------------
# Rationals and Scientific
# ---------------------------------------------------------------------------


def rational_to_json(r: Fraction) -> dict[str, int]:
    """``toJSON :: Rational`` = ``object ["numerator", "denominator"]`` (key order: KeyMap)."""
    return {"denominator": r.denominator, "numerator": r.numerator}


def rational_from_json(v: object) -> Fraction:
    """``parseJSON :: Rational``: ``numerator`` and ``denominator`` integers; zero denominator fails."""
    o = with_object("Rational", v)
    n = parse_integer(required(o, "numerator"))
    d = parse_integer(required(o, "denominator"))
    if d == 0:
        raise JsonParseError("Ratio denominator was 0")
    return Fraction(n, d)


def from_rational_repetend_limited(limit: int, r: Fraction) -> Decimal | None:
    """``fromRationalRepetendLimited limit r``, ``Right (s, Nothing)`` case only.

    Long division of ``r`` that stops as soon as the expansion terminates
    (returns the ``Scientific`` ``s`` as an exact ``Decimal`` with the same
    coefficient and exponent), and gives ``None`` for a repeating expansion
    or one that needs ``limit`` or more decimal places. Port of
    ``Data.Scientific.fromRationalRepetendLimited``/``longDivWithLimit``.
    """
    num, d = r.numerator, r.denominator
    neg = num < 0
    n = -num if neg else num
    c, e = 0, 0
    seen: set[int] = set()
    while True:
        if n == 0:
            coeff = -c if neg else c
            return Decimal(f"{coeff}E{e}")
        if n in seen or e <= -limit:
            return None
        if n < d:
            seen.add(n)
            c *= 10
            e -= 1
            n *= 10
        else:
            q, n = divmod(n, d)
            c += q
