"""``exp'`` / ``ln'`` against the reference vectors shipped with the Haskell library.

vendor/cardano-ledger/libs/non-integral/reference/golden_tests.txt holds inputs
``x a b`` as raw 34-digit fixed-point integers; golden_tests_result.txt holds,
per line, ``exp' x`` and ``-ln' a`` printed with 34 decimals (truncated), as
written by reference/non_integral_test.cpp. All 100,000 lines agree with our
port; CI checks every 25th line to stay fast.
"""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from vibe.cardano.ledger import non_integral as ni
from vibe.cardano.ledger.core.base_types import PositiveUnitInterval, mk_active_slot_coeff

pytestmark = pytest.mark.golden

REF = Path(__file__).resolve().parents[4] / "vendor/cardano-ledger/libs/non-integral/reference"
STRIDE = 25


def _fmt(v: int) -> str:
    # print_fixedp: truncating division by 10^34, 34-digit zero-padded remainder.
    q = abs(v) // ni.FP_RESOLUTION
    r = abs(v) - q * ni.FP_RESOLUTION
    sign = "-" if v < 0 else ""
    return f"{sign}{q}.{r:034d}"


def _rows():
    inputs = REF / "golden_tests.txt"
    results = REF / "golden_tests_result.txt"
    if not inputs.exists():
        pytest.skip("vendor/cardano-ledger not initialised")
    with inputs.open() as fi, results.open() as fr:
        for i, (line_in, line_out) in enumerate(zip(fi, fr, strict=True)):
            if i % STRIDE == 0:
                x, a, _b = (int(t) for t in line_in.split())
                cols = line_out.split()
                yield i, x, a, cols[0], cols[1]


def test_exp_and_ln_match_reference_vectors():
    checked = 0
    for i, x, a, exp_ref, neg_ln_ref in _rows():
        assert _fmt(ni.exp_(x)) == exp_ref, f"exp' line {i}"
        assert _fmt(-ni.ln_(a)) == neg_ln_ref, f"ln' line {i}"
        checked += 1
    assert checked == 100_000 // STRIDE


def test_active_slot_log_is_raw_fixed_ln():
    # mkActiveSlotCoeff (BaseTypes.hs:742-756): floor (fpPrecision * ln' (1 - f))
    # is the raw E34 integer of ln' (1 - f); f = 1 gives 0.
    f = PositiveUnitInterval.bound_rational(Fraction(1, 20))
    asc = mk_active_slot_coeff(f)
    assert asc.log == ni.ln_(ni.FP_ONE - ni.fp_from_rational(Fraction(1, 20)))
    assert mk_active_slot_coeff(PositiveUnitInterval.max_bound()).log == 0
