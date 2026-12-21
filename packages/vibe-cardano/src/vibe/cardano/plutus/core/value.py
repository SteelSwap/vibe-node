"""The built-in ``Value`` type: a canonical nested map of currency → token → quantity.

Haskell: ``PlutusCore.Value``
(``vendor/plutus/plutus-core/plutus-core/src/PlutusCore/Value.hs``),
plutus-core 1.71.0.0. ``Value`` became a built-in type with batch 6 (PV 11).

Module 5.1 needs the type and its validating constructor because ``value``
constants appear in flat-encoded scripts and in the textual syntax; the
``Value`` builtins (``insertCoin``, ``unionValue``, ``valueData`` …) are added
to this module by 5.5c.

Invariants, enforced by :func:`build_value_with` exactly as ``buildValueWith``
(Value.hs:692-757) does: currency symbols strictly ascending; token names
strictly ascending within a currency; no empty inner map; no zero quantity;
keys at most :data:`MAX_KEY_LEN` bytes (``k``, Value.hs:99-101); quantities in
the signed 128-bit range (``quantity``, Value.hs:157-161).

Haskell's ``Value`` also caches sizes and negative counts (Value.hs:181-207);
they are pure functions of the map, so they do not take part in equality here
and 5.5c adds them where costing needs them.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "MAX_KEY_LEN",
    "QUANTITY_MAX",
    "QUANTITY_MIN",
    "Value",
    "ValueBuildError",
    "build_value_with",
    "is_key",
    "is_quantity",
]

#: ``maxKeyLen = 32`` (Value.hs:87-88).
MAX_KEY_LEN = 32
#: ``minBound :: Quantity`` and ``maxBound :: Quantity`` (Value.hs:150-154).
QUANTITY_MIN = -(2**127)
QUANTITY_MAX = 2**127 - 1


class ValueBuildError(ValueError):
    """A ``fail`` in ``buildValueWith``, ``k`` or ``quantity`` (Value.hs)."""


@dataclass(frozen=True, slots=True)
class Value:
    """``Value``: ``Map K (Map K Quantity)`` in ascending key order (Value.hs:181-207).

    ``entries`` is ``toList``: ``((currency, ((token, quantity), ...)), ...)``.
    Build one with :func:`build_value_with`; the constructor does not
    re-check the invariants.
    """

    entries: tuple[tuple[bytes, tuple[tuple[bytes, int], ...]], ...] = ()


def is_key(b: bytes) -> bool:
    """``k``: a currency symbol or token name of at most 32 bytes (Value.hs:99-101)."""
    return len(b) <= MAX_KEY_LEN


def is_quantity(i: int) -> bool:
    """``quantity``: a signed 128-bit integer (Value.hs:157-161)."""
    return QUANTITY_MIN <= i <= QUANTITY_MAX


def build_value_with(
    ctx: str, outer: list[tuple[bytes, list[tuple[bytes, int]]]] | tuple
) -> Value:
    """``buildValueWith ctx pure pure`` (Value.hs:692-757): validate a decoded entry list.

    The keys and quantities are assumed already range-checked by the caller,
    as the ``Flat``/``Serialise`` instances of ``K`` and ``Quantity`` do while
    decoding (Value.hs:103-145). Raises :class:`ValueBuildError` with
    Haskell's messages.
    """
    entries: list[tuple[bytes, tuple[tuple[bytes, int], ...]]] = []
    prev_currency: bytes | None = None
    for currency, inner in outer:
        if prev_currency is not None and not prev_currency < currency:
            raise ValueBuildError(f"{ctx}: currency symbols not strictly ascending")
        tokens: list[tuple[bytes, int]] = []
        prev_token: bytes | None = None
        for token, qty in inner:
            if prev_token is not None and not prev_token < token:
                raise ValueBuildError(f"{ctx}: token names not strictly ascending")
            if qty == 0:
                raise ValueBuildError(f"{ctx}: zero quantity")
            tokens.append((token, qty))
            prev_token = token
        if not tokens:
            raise ValueBuildError(f"{ctx}: empty inner map")
        entries.append((currency, tuple(tokens)))
        prev_currency = currency
    return Value(tuple(entries))
