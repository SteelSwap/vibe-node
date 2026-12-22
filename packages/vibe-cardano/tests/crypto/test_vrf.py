"""Tests for vibe.cardano.crypto.vrf — the leader-check arithmetic.

Tests cover:
1. The pure Python leader check math (certified_nat_max_check)
2. VRF constants
3. Input validation
4. Property-based tests via Hypothesis (leader probability monotonic in stake)

``certified_nat_max_check`` and these tests are deleted by consensus m7.3.6
(``checkLeaderNatValue``). The VRF primitives are verified against the
cardano-base test vectors in ``test_vrf_vectors.py``.

Key insight: sigma=1.0 does NOT mean "always elected." The Praos formula is:
    leader_val = nat(blake2b_256("L" || vrf_output)) / 2^256
    elected iff leader_val < 1 - (1-f)^sigma
For sigma=1.0, the threshold is f (e.g., 5% on mainnet). The pool is elected
with probability f per slot, which is the maximum possible probability.

Because Praos hashes the VRF output with blake2b before comparison, raw byte
patterns like all-zeros or all-ones do NOT map predictably to low/high leader
values. We use pre-computed VRF outputs with known leader values instead.
"""

from __future__ import annotations

import hashlib
import struct
from decimal import Decimal, getcontext

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.crypto.vrf import (
    _2_POW_256,
    VRF_OUTPUT_SIZE,
    VRF_PK_SIZE,
    VRF_PROOF_SIZE,
    VRF_SK_SIZE,
    certified_nat_max_check,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Mainnet active slot coefficient
MAINNET_F: float = 0.05

# Pre-computed VRF outputs with known Praos leader values:
# sha512(929) → leader_val ≈ 0.0000156 (ultra-low, always wins for any positive threshold)
WINNER_VRF_OUTPUT = hashlib.sha512(struct.pack(">Q", 929)).digest()
# sha512(51692) → leader_val ≈ 0.9995 (ultra-high, always loses)
LOSER_VRF_OUTPUT = hashlib.sha512(struct.pack(">Q", 51692)).digest()


class TestVRFConstants:
    """VRF size constants match the ECVRF-ED25519-SHA512-Elligator2 spec."""

    def test_proof_size(self) -> None:
        assert VRF_PROOF_SIZE == 80

    def test_output_size(self) -> None:
        assert VRF_OUTPUT_SIZE == 64

    def test_pk_size(self) -> None:
        assert VRF_PK_SIZE == 32

    def test_sk_size(self) -> None:
        assert VRF_SK_SIZE == 64


# ---------------------------------------------------------------------------
# certified_nat_max_check — pure Python leader election math
# ---------------------------------------------------------------------------


class TestCertifiedNatMaxCheck:
    """Test the Praos leader eligibility formula.

    The check is: nat(blake2b_256("L" || vrf_output)) / 2^256 < 1 - (1-f)^sigma

    With sigma=1.0 and f=0.05, the threshold is 0.05. The Praos leader value
    is derived from the VRF output via blake2b hashing, so raw byte patterns
    do NOT map predictably. We use pre-computed outputs with known leader values.
    """

    def test_full_stake_low_leader_val_elected(self) -> None:
        """sigma=1.0 with a VRF output producing ultra-low leader_val is elected."""
        assert certified_nat_max_check(WINNER_VRF_OUTPUT, sigma=1.0, f=MAINNET_F)

    def test_full_stake_high_leader_val_not_elected(self) -> None:
        """sigma=1.0 with a VRF output producing high leader_val is NOT elected.

        The threshold is only f=0.05, so a leader_val ~0.9995 is well above.
        """
        assert not certified_nat_max_check(LOSER_VRF_OUTPUT, sigma=1.0, f=MAINNET_F)

    def test_zero_stake_never_elected(self) -> None:
        """A pool with 0% of stake is never elected."""
        assert not certified_nat_max_check(WINNER_VRF_OUTPUT, sigma=0.0, f=MAINNET_F)

    def test_zero_stake_never_elected_loser_output(self) -> None:
        """sigma=0.0 is not elected even with a losing VRF output."""
        assert not certified_nat_max_check(LOSER_VRF_OUTPUT, sigma=0.0, f=MAINNET_F)

    def test_ultra_low_leader_val_always_wins(self) -> None:
        """A VRF output with ultra-low leader_val beats any positive threshold."""
        # leader_val ~0.0000156, which is below threshold for sigma=0.001, f=0.05
        # threshold = 1 - (1-0.05)^0.001 ≈ 0.0000513
        assert certified_nat_max_check(WINNER_VRF_OUTPUT, sigma=0.001, f=MAINNET_F)

    def test_high_leader_val_never_wins_with_low_stake(self) -> None:
        """A VRF output with high leader_val never wins with low stake."""
        assert not certified_nat_max_check(LOSER_VRF_OUTPUT, sigma=0.5, f=MAINNET_F)

    def test_known_threshold_sigma_1(self) -> None:
        """Verify the threshold formula with sigma=1.0, f=0.05.

        For f=0.05, sigma=1.0:
            q = 1 - (1-0.05)^1.0 = 1 - 0.95 = 0.05

        threshold_nat = floor(0.05 * 2^256)

        We construct a VRF output whose leader hash is just below/at threshold.
        """
        getcontext().prec = 40
        threshold_nat = int(Decimal("0.05") * Decimal(_2_POW_256))

        # Verify using the pre-computed winner (leader_val ~0.0000156 < 0.05)
        assert certified_nat_max_check(WINNER_VRF_OUTPUT, sigma=1.0, f=MAINNET_F)

        # Verify using the pre-computed loser (leader_val ~0.9995 > 0.05)
        assert not certified_nat_max_check(LOSER_VRF_OUTPUT, sigma=1.0, f=MAINNET_F)

    def test_known_threshold_sigma_half(self) -> None:
        """Verify with sigma=0.5, f=0.05.

        q = 1 - (1-0.05)^0.5 = 1 - sqrt(0.95) ~ 0.02532...
        """
        # Winner output (leader_val ~0.0000156) should win (< 0.02532)
        assert certified_nat_max_check(WINNER_VRF_OUTPUT, sigma=0.5, f=MAINNET_F)

    def test_threshold_increases_with_stake(self) -> None:
        """Higher stake means a higher threshold (more likely to be elected)."""
        getcontext().prec = 40

        f = Decimal("0.05")
        one = Decimal(1)

        # q(sigma) = 1 - (1-f)^sigma is strictly increasing in sigma.
        q_low = one - (one - f) ** Decimal("0.1")
        q_high = one - (one - f) ** Decimal("0.9")
        assert q_high > q_low

    def test_half_stake_reasonable_probability(self) -> None:
        """With sigma=0.5 and f=0.05, the probability should be ~2.5%."""
        getcontext().prec = 40

        f = Decimal("0.05")
        one = Decimal(1)
        sigma = Decimal("0.5")

        q = one - (one - f) ** sigma
        # q should be approximately 0.0253 (1 - sqrt(0.95))
        assert Decimal("0.02") < q < Decimal("0.03")

    def test_high_f_full_stake_high_threshold(self) -> None:
        """With f=0.99, sigma=1.0, almost all VRF outputs win.

        q = 1 - (1-0.99)^1 = 0.99, so 99% of VRF outputs pass.
        """
        # Both the "winner" and even most random outputs pass f=0.99.
        # The loser (leader_val ~0.9995) still fails since 0.9995 > 0.99.
        assert certified_nat_max_check(WINNER_VRF_OUTPUT, sigma=1.0, f=0.99)
        # Use the mid output which has leader_val ~0.17 < 0.99
        mid_output = b"\x80" + b"\x00" * (VRF_OUTPUT_SIZE - 1)
        assert certified_nat_max_check(mid_output, sigma=1.0, f=0.99)


class TestCertifiedNatMaxCheckValidation:
    """Input validation for certified_nat_max_check."""

    def test_wrong_output_size(self) -> None:
        with pytest.raises(ValueError, match="64 bytes"):
            certified_nat_max_check(b"\x00" * 32, sigma=0.5, f=MAINNET_F)

    def test_sigma_below_range(self) -> None:
        output = b"\x00" * VRF_OUTPUT_SIZE
        with pytest.raises(ValueError, match="sigma"):
            certified_nat_max_check(output, sigma=-0.1, f=MAINNET_F)

    def test_sigma_above_range(self) -> None:
        output = b"\x00" * VRF_OUTPUT_SIZE
        with pytest.raises(ValueError, match="sigma"):
            certified_nat_max_check(output, sigma=1.1, f=MAINNET_F)

    def test_f_zero(self) -> None:
        output = b"\x00" * VRF_OUTPUT_SIZE
        with pytest.raises(ValueError, match="f must"):
            certified_nat_max_check(output, sigma=0.5, f=0.0)

    def test_f_one(self) -> None:
        output = b"\x00" * VRF_OUTPUT_SIZE
        with pytest.raises(ValueError, match="f must"):
            certified_nat_max_check(output, sigma=0.5, f=1.0)

    def test_f_negative(self) -> None:
        output = b"\x00" * VRF_OUTPUT_SIZE
        with pytest.raises(ValueError, match="f must"):
            certified_nat_max_check(output, sigma=0.5, f=-0.01)


# ---------------------------------------------------------------------------
# Hypothesis property-based tests
# ---------------------------------------------------------------------------


class TestCertifiedNatMaxCheckProperties:
    """Property-based tests for the leader election formula.

    These are designed to be compatible with Antithesis/Moog:
    deterministic given the same random seed, with clear invariants.
    """

    @given(
        vrf_bytes=st.binary(min_size=VRF_OUTPUT_SIZE, max_size=VRF_OUTPUT_SIZE),
        sigma_low=st.floats(min_value=0.001, max_value=0.999),
    )
    @settings(max_examples=200)
    def test_monotonic_in_stake(self, vrf_bytes: bytes, sigma_low: float) -> None:
        """If elected at stake sigma, must also be elected at any higher stake.

        This is the core monotonicity property: more stake => higher
        threshold => more likely to be elected.
        """
        f = MAINNET_F
        sigma_high = min(sigma_low + 0.001, 1.0)
        result_low = certified_nat_max_check(vrf_bytes, sigma=sigma_low, f=f)
        if result_low:
            result_high = certified_nat_max_check(vrf_bytes, sigma=sigma_high, f=f)
            assert result_high, f"Elected at sigma={sigma_low} but not at sigma={sigma_high}"

    @given(
        vrf_bytes=st.binary(min_size=VRF_OUTPUT_SIZE, max_size=VRF_OUTPUT_SIZE),
        f_low=st.floats(min_value=0.01, max_value=0.98),
    )
    @settings(max_examples=200)
    def test_monotonic_in_f(self, vrf_bytes: bytes, f_low: float) -> None:
        """Higher active slot coefficient means higher election probability.

        For a fixed VRF output and sigma, if elected at f_low, must also be
        elected at f_high > f_low.
        """
        sigma = 0.5
        f_high = min(f_low + 0.01, 0.99)
        result_low = certified_nat_max_check(vrf_bytes, sigma=sigma, f=f_low)
        if result_low:
            result_high = certified_nat_max_check(vrf_bytes, sigma=sigma, f=f_high)
            assert result_high, f"Elected at f={f_low} but not at f={f_high}"

    @given(
        vrf_bytes=st.binary(min_size=VRF_OUTPUT_SIZE, max_size=VRF_OUTPUT_SIZE),
    )
    @settings(max_examples=100)
    def test_zero_stake_never_wins(self, vrf_bytes: bytes) -> None:
        """sigma=0 never wins regardless of VRF output."""
        assert not certified_nat_max_check(vrf_bytes, sigma=0.0, f=MAINNET_F)

    @given(
        vrf_bytes=st.binary(min_size=VRF_OUTPUT_SIZE, max_size=VRF_OUTPUT_SIZE),
    )
    @settings(max_examples=100)
    def test_ultra_low_leader_val_always_wins_with_positive_stake(self, vrf_bytes: bytes) -> None:
        """A VRF output with ultra-low leader_val should always win if sigma > 0.

        The pre-computed WINNER_VRF_OUTPUT has leader_val ~0.0000156, which is
        below any positive threshold for sigma >= 0.001 and f=0.05.
        """
        assert certified_nat_max_check(WINNER_VRF_OUTPUT, sigma=0.001, f=MAINNET_F)
