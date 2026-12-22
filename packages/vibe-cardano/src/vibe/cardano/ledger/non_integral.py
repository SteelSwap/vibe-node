"""Cardano.Ledger.NonIntegral at ``FixedPoint`` -- ``exp'`` and ``ln'``.

Port of the non-integral library
(vendor/cardano-ledger/libs/non-integral/src/Cardano/Ledger/NonIntegral.hs)
specialised to the ledger's ``FixedPoint = Fixed E34``
(vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/BaseTypes.hs:266-276).
The ledger needs it for ``mkActiveSlotCoeff`` (``ln' (1 - f)``); the Praos
leader check (``***``, ``taylorExpCmp``) is consensus's (m7.3.6).

A ``Fixed E34`` value is held as its raw integer (value × 10^34) and every
operation is ``Data.Fixed``'s, so results agree with Haskell to the last digit:

* ``a * b = (a·b) div 10^34`` and ``a / b = (a·10^34) div b`` (``div`` floors),
* ``fromInteger i = i·10^34``, ``fromRational r = floor (r·10^34)``,
* ``ceiling`` is the ceiling of ``raw / 10^34``.

Verified against the reference vectors shipped with the Haskell library
(vendor/cardano-ledger/libs/non-integral/reference/golden_tests{,_result}.txt,
written by the library's GMP reference implementation non_integral.c):
columns ``exp' x`` and ``-ln' a``, all digits. Every intermediate value in
``exp'``/``ln'`` is non-negative, so the reference's truncating division and
``Data.Fixed``'s flooring ``div`` agree.
"""

from __future__ import annotations

from fractions import Fraction

__all__ = [
    "EPS",
    "FP_ONE",
    "FP_RESOLUTION",
    "exp_",
    "find_e",
    "fp_from_rational",
    "ipow",
    "ln_",
    "split_ln",
]

#: ``resolution (Proxy @E34)`` (BaseTypes.hs:266-270).
FP_RESOLUTION = 10**34
#: ``1 :: FixedPoint``.
FP_ONE = FP_RESOLUTION


def _mul(a: int, b: int) -> int:
    return (a * b) // FP_RESOLUTION


def _div(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError("FixedPoint division by zero")
    return (a * FP_RESOLUTION) // b


def fp_from_rational(r: Fraction) -> int:
    """``fromRational :: Rational -> FixedPoint`` (floor of ``r · 10^34``)."""
    return (r.numerator * FP_RESOLUTION) // r.denominator


#: ``eps = 1 / 10 ^ 24`` (NonIntegral.hs:59-60).
EPS = _div(FP_ONE, 10**24 * FP_ONE)


def _ipow_pos(x: int, n: int) -> int:
    # ipow' (NonIntegral.hs:31-37): square-and-multiply in the same order.
    if n == 0:
        return FP_ONE
    d, m = divmod(n, 2)
    if m == 0:
        y = _ipow_pos(x, d)
        return _mul(y, y)
    return _mul(x, _ipow_pos(x, n - 1))


def ipow(x: int, n: int) -> int:
    """``ipow`` (NonIntegral.hs:39-42): integer power, ``1 / x^-n`` for negative ``n``."""
    if n < 0:
        return _div(FP_ONE, _ipow_pos(x, -n))
    return _ipow_pos(x, n)


def _taylor_exp(max_n: int, n: int, x: int, last_x: int, acc: int, divisor: int) -> int:
    # taylorExp (NonIntegral.hs:184-191).
    while True:
        if max_n == n:
            return acc
        next_x = _div(_mul(last_x, x), divisor)
        if abs(next_x) < EPS:
            return acc
        n, last_x, acc, divisor = n + 1, next_x, acc + next_x, divisor + FP_ONE


def exp_(x: int) -> int:
    """``exp'`` (NonIntegral.hs:176-182): ``e^x`` via ``scaleExp`` and a Taylor series."""
    if x < 0:
        return _div(FP_ONE, exp_(-x))
    # scaleExp (NonIntegral.hs:18-22): n = ceiling x, x_ = x / fromIntegral n.
    n = -((-x) // FP_RESOLUTION)
    if n == 0:
        # ipow _ 0 = 1 never forces the (division-by-zero) Taylor term.
        return FP_ONE
    x_ = _div(x, n * FP_ONE)
    return ipow(_taylor_exp(1000, 1, x_, FP_ONE, FP_ONE, FP_ONE), n)


#: ``exp1 = exp' 1`` (NonIntegral.hs:151-152).
EXP1 = exp_(FP_ONE)


def find_e(e: int, x: int) -> int:
    """``findE`` (NonIntegral.hs:155-160): the integer ``n`` with ``e^n <= x < e^(n+1)``."""
    # bound (NonIntegral.hs:117-130)
    lo_x, hi_x, lower, upper = _div(FP_ONE, e), e, -1, 1
    while not (lo_x <= x <= hi_x):
        lo_x, hi_x, lower, upper = _mul(lo_x, lo_x), _mul(hi_x, hi_x), 2 * lower, 2 * upper
    # contract (NonIntegral.hs:132-149)
    while lower + 1 != upper:
        mid = lower + (upper - lower) // 2
        if x < ipow(e, mid):
            upper = mid
        else:
            lower = mid
    return lower


def split_ln(x: int) -> tuple[int, int]:
    """``splitLn`` (NonIntegral.hs:169-174): ``(n, x / e^n - 1)``."""
    n = find_e(EXP1, x)
    return n, _div(x, ipow(EXP1, n)) - FP_ONE


def _lncf(max_n: int, x: int) -> int:
    # lncf + cf (NonIntegral.hs:52-57, 89-115): continued fraction for ln(1 + x)
    # with a = x : map (* x) (logAs 1) and b = [1, 2 ..].
    if x < 0:
        raise ValueError("lncf: x is not inside domain [0,..)")

    def partial_numerators():  # type: ignore[no-untyped-def]
        yield x
        k = 1
        while True:
            a = _mul(k * FP_ONE, k * FP_ONE)
            yield _mul(a, x)
            yield _mul(a, x)
            k += 1

    an_iter = partial_numerators()
    n = 0
    bn = 0
    last: int | None = None
    a_nm2, b_nm2, a_nm1, b_nm1 = FP_ONE, 0, 0, FP_ONE
    while True:
        an = next(an_iter)
        bn += FP_ONE
        a_n = _mul(bn, a_nm1) + _mul(an, a_nm2)
        b_n = _mul(bn, b_nm1) + _mul(an, b_nm2)
        xn = _div(a_n, b_n)
        if max_n == n:
            return xn
        if last is not None and abs(last - xn) < EPS:
            return xn
        n, last = n + 1, xn
        a_nm2, b_nm2, a_nm1, b_nm1 = a_nm1, b_nm1, a_n, b_n


def ln_(x: int) -> int:
    """``ln'`` (NonIntegral.hs:162-167): natural logarithm, ``x > 0``."""
    if x <= 0:
        raise ValueError(f"{x} is not in domain of ln")
    n, x_ = split_ln(x)
    return n * FP_ONE + _lncf(1000, x_)
