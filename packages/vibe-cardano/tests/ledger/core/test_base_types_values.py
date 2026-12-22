"""Value semantics of the ledger base types, transcribed from Haskell.

Each expectation cites the Haskell source it is transcribed from (11.2.4 pins,
vendor/cardano-ledger). Codec goldens live in test_base_types_cbor.py
(m7.4.1).
"""

from fractions import Fraction

import pytest

from vibe.cardano.ledger.core.base_types import (
    NEUTRAL_NONCE,
    Nonce,
    NonNegativeInterval,
    PositiveInterval,
    PositiveUnitInterval,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import (
    Coin,
    CompactCoin,
    DeltaCoin,
    add_compact_coin,
    from_delta_coin,
    integer_to_word64,
    rational_to_coin_via_ceiling,
    rational_to_coin_via_floor,
    subtract_compact_coin,
)

W64 = 2**64 - 1


# BaseTypes.hs:323-334 (doctest of boundRational):
#   boundRational @UnitInterval (2 % 3)  == Just (2 % 3)
#   boundRational @UnitInterval (-0.5)   == Nothing
#   boundRational @UnitInterval 1.5      == Nothing
#   boundRational @UnitInterval 0        == Just (0 % 1)
#   boundRational @PositiveUnitInterval 0 == Nothing
@pytest.mark.parametrize(
    ("cls", "r", "ok"),
    [
        (UnitInterval, Fraction(2, 3), True),
        (UnitInterval, Fraction(-1, 2), False),
        (UnitInterval, Fraction(3, 2), False),
        (UnitInterval, Fraction(0), True),
        (PositiveUnitInterval, Fraction(0), False),
    ],
)
def test_bound_rational_doctest(cls, r, ok):
    v = cls.bound_rational(r)
    assert (v is not None) == ok
    if ok:
        assert v.unbound_rational() == r


# Bounds: BaseTypes.hs:482-484 (NonNegativeInterval [0, maxBound Word64]),
# 502-504 (PositiveInterval [1 % 10^19, maxBound]), 509-510 (epsilon),
# 527-529 (PositiveUnitInterval [epsilon, 1]), 557-559 (UnitInterval [0, 1]).
@pytest.mark.parametrize(
    ("cls", "lo", "hi"),
    [
        (UnitInterval, Fraction(0), Fraction(1)),
        (PositiveUnitInterval, Fraction(1, 10**19), Fraction(1)),
        (PositiveInterval, Fraction(1, 10**19), Fraction(W64)),
        (NonNegativeInterval, Fraction(0), Fraction(W64)),
    ],
)
def test_bounds(cls, lo, hi):
    assert cls.min_bound().unbound_rational() == lo
    assert cls.max_bound().unbound_rational() == hi
    assert cls.bound_rational(lo) is not None
    assert cls.bound_rational(hi) is not None
    # Just outside the bounds (still representable in Word64 / Word64).
    if lo > 0:
        assert cls.bound_rational(Fraction(1, 10**19 + 1)) is None
    assert cls.bound_rational(hi + Fraction(1, W64)) is None


def test_bound_rational_word64_overflow():
    # fromRationalBoundedRatio (BaseTypes.hs:349-364): numerator or denominator
    # of the *normalised* rational beyond Word64 → Nothing, even inside [0, 1].
    assert UnitInterval.bound_rational(Fraction(1, W64 + 1)) is None
    assert UnitInterval.bound_rational(Fraction(1, W64)) is not None
    # 2^64 / 2^65 normalises to 1/2, which is representable.
    assert UnitInterval.bound_rational(Fraction(2**64, 2**65)) is not None


def test_bounded_ratio_is_immutable_and_only_built_by_bound_rational():
    with pytest.raises(TypeError):
        UnitInterval(Fraction(1, 2))
    v = UnitInterval.bound_rational(Fraction(1, 2))
    with pytest.raises(AttributeError):
        v._value = Fraction(1)  # type: ignore[misc]


def test_nonce_ord_matches_derived_instance():
    # data Nonce = Nonce !(Hash ..) | NeutralNonce deriving Ord (BaseTypes.hs:566-571):
    # constructors compare in declaration order.
    assert Nonce(b"\xff" * 32) < NEUTRAL_NONCE
    assert Nonce(b"\x00" * 32) < Nonce(b"\x01" * 32)
    with pytest.raises(ValueError):
        Nonce(b"\x00" * 31)


def test_protver_ord_and_bounds():
    # deriving Ord on ProtVer {pvMajor, pvMinor} (BaseTypes.hs:212-213); Version is
    # 0..MaxVersion = 13 (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Version.hs:59-63).
    assert ProtVer(10, 5) < ProtVer(11, 0)
    with pytest.raises(ValueError):
        ProtVer(14, 0)


def test_coin_compact_and_rounding():
    # integerToWord64 (Coin.hs:176-182), toCompact (Coin.hs:153), rationalToCoinVia* (Coin.hs:141-145).
    assert integer_to_word64(-1) is None
    assert integer_to_word64(W64 + 1) is None
    assert Coin(W64).to_compact() == CompactCoin(W64)
    assert Coin(W64 + 1).to_compact() is None
    assert rational_to_coin_via_floor(Fraction(-3, 2)) == Coin(-2)
    assert rational_to_coin_via_ceiling(Fraction(-3, 2)) == Coin(-1)
    assert from_delta_coin(DeltaCoin(-1)) is None
    # Word64 arithmetic wraps (Coin.hs:202-218 do not guard against overflow).
    assert add_compact_coin(CompactCoin(W64), CompactCoin(1)) == CompactCoin(0)
    assert subtract_compact_coin(CompactCoin(1), CompactCoin(0)) == CompactCoin(W64)
