"""M7.4.14: the ``Cardano.Ledger.Shelley.PoolRank`` likelihoods, in Haskell's ``Double``/``Float``.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/PoolRank.hs at
cardano-ledger 8af7a3a9. The bit-for-bit comparison with Haskell's own values is
``test_reward_info_devnet.py``; these are the unit and property checks.
"""

from __future__ import annotations

import math
import struct
from fractions import Fraction

from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.ledger.core.base_types import (
    PositiveUnitInterval,
    UnitInterval,
    mk_active_slot_coeff,
)
from vibe.cardano.ledger.eras.shelley import pool_rank as P


def _is_f32(x: float) -> bool:
    return math.isnan(x) or struct.unpack("<f", struct.pack("<f", x))[0] == x


def _asc(q: Fraction):  # type: ignore[no-untyped-def]
    v = PositiveUnitInterval.bound_rational(q)
    assert v is not None
    return mk_active_slot_coeff(v)


def _ui(q: Fraction) -> UnitInterval:
    v = UnitInterval.bound_rational(q)
    assert v is not None
    return v


def test_sample_positions() -> None:
    assert len(P.SAMPLE_POSITIONS) == 100
    assert P.SAMPLE_POSITIONS[0] == 0.005 and P.SAMPLE_POSITIONS[-1] == 0.995
    assert P.SAMPLE_POSITIONS[37] == (37.0 + 0.5) / 100.0


def test_leader_probability() -> None:
    asc = _asc(Fraction(1, 20))
    assert P.leader_probability(asc, Fraction(1, 3), _ui(Fraction(1))) == 0.0  # d = 1
    assert P.leader_probability(asc, Fraction(0), _ui(Fraction(0))) == 0.0
    assert P.leader_probability(asc, Fraction(1), _ui(Fraction(0))) == 1.0 - (1.0 - 0.05) ** 1.0
    half = P.leader_probability(asc, Fraction(1, 2), _ui(Fraction(1, 2)))
    assert half == (1.0 - 0.95**0.5) * 0.5


def test_likelihood_shape() -> None:
    lk = P.likelihood(3, 0.01, 500)
    assert len(lk) == 100 and all(_is_f32(x) for x in lk)
    n, m = 3.0, 497.0
    for x, w in zip(P.SAMPLE_POSITIONS, lk, strict=True):
        assert (
            w
            == struct.unpack(
                "<f", struct.pack("<f", n * math.log(x) + m * math.log(1.0 - 0.01 * x))
            )[0]
        )
    # t = 0: only n * log x; no blocks and t = 0: all zero
    assert P.likelihood(0, 0.0, 500) == P.likelihood_mempty()


def test_likelihood_wraps_the_word64_subtraction() -> None:
    """``unEpochSize slotsPerEpoch - fromIntegral blocks`` is ``Word64`` arithmetic."""
    lk = P.likelihood(11, 0.0, 10)  # m = 2^64 - 1, times log 1 = 0
    assert lk == tuple(
        struct.unpack("<f", struct.pack("<f", 11.0 * math.log(x)))[0] for x in P.SAMPLE_POSITIONS
    )


def test_semigroup_normalizes_and_mempty_is_an_identity_under_eq() -> None:
    a = P.likelihood(2, 0.02, 100)
    b = P.likelihood(0, 0.03, 100)
    ab = P.likelihood_append(a, b)
    assert min(ab) == 0.0 and all(_is_f32(x) for x in ab)
    assert ab == P.likelihood_append(b, a)
    assert P.likelihood_eq(P.likelihood_append(P.likelihood_mempty(), a), a)
    assert not P.likelihood_eq(a, b)


def test_empty_likelihood_normalizes_to_empty() -> None:
    """``normalizeLikelihood`` of an empty sequence is empty, not an error.

    Haskell's result is ``(\\x -> x - m) <$> xs`` (PoolRank.hs:121-124): over an empty
    ``StrictSeq`` the ``fmap`` never evaluates ``m = minimum xs``. The same holds for the
    ``Semigroup`` (``zipWith`` stops at the shorter side) and so for ``Eq``.
    """
    a = P.likelihood(2, 0.02, 100)
    assert P.normalize_likelihood(()) == ()
    assert P.likelihood_append((), a) == ()
    assert P.likelihood_eq((), ())
    assert not P.likelihood_eq((), a)


def test_apply_decay_is_single_precision() -> None:
    decay = P.float32_from_rational(Fraction(9, 10))  # decayFactor = 0.9 :: Float
    assert decay == struct.unpack("<f", struct.pack("<f", 0.9))[0]
    a = P.likelihood(2, 0.02, 100)
    got = P.apply_decay(decay, a)
    assert all(_is_f32(x) for x in got)
    assert got == tuple(struct.unpack("<f", struct.pack("<f", decay * x))[0] for x in a)


def test_f32_overflow_is_an_infinity() -> None:
    assert P._f32(1e300) == math.inf and P._f32(-1e300) == -math.inf
    flt_max = float.fromhex("0x1.fffffep+127")
    assert P._f32(flt_max + 2.0**102) == flt_max  # a quarter ulp above: rounds down
    assert P._f32(flt_max + 2.0**103) == math.inf  # the midpoint: ties to even, 2^128


@settings(max_examples=400, deadline=None, derandomize=True)
@given(st.fractions(min_value=-(10**6), max_value=10**6, max_denominator=10**9))
def test_float32_from_rational_is_correctly_rounded(q: Fraction) -> None:
    v = P.float32_from_rational(q)
    assert _is_f32(v)
    lo, hi = P._f32_neighbours(v)
    err = abs(Fraction(v) - q)
    assert err <= abs(Fraction(lo) - q) and err <= abs(Fraction(hi) - q)


@settings(max_examples=200, deadline=None, derandomize=True)
@given(
    blocks=st.integers(min_value=0, max_value=200),
    stake=st.fractions(min_value=0, max_value=1, max_denominator=10**12),
)
def test_likelihood_values_are_singles_and_finite(blocks: int, stake: Fraction) -> None:
    t = P.leader_probability(_asc(Fraction(1, 20)), stake, _ui(Fraction(0)))
    lk = P.likelihood(blocks, t, 432000)
    assert all(_is_f32(x) and math.isfinite(x) for x in lk)
