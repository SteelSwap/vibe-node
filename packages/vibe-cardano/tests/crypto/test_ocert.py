"""Tests for Operational Certificate (OCert) verification.

Tests cover:
    * Cold key signature verification (valid/invalid)
    * Full OCERT transition validation with all predicate failures
    * KES period bounds checking
    * Certificate counter validation
    * Hypothesis property tests

Spec references:
    * Shelley formal spec, Figure 16 (OCERT rule) — six predicate failures
    * Shelley delegation design spec — Operational Key Certificates
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk, ed25519_sign
from vibe.cardano.crypto.kes import (
    KesSecretKey,
    kes_derive_vk,
    kes_keygen,
    kes_sign,
    kes_update,
)
from vibe.cardano.crypto.ocert import (
    OCertFailure,
    validate_ocert,
    verify_ocert_cold_sig,
)
from vibe.cardano.protocol.praos.header import OCert, ocert_signable

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


# Mainnet/preview Shelley genesis ``slotsPerKESPeriod`` (a genesis value, passed explicitly).
SLOTS_PER_KES_PERIOD = 129600


@dataclass(frozen=True)
class _ColdKey:
    """A test cold key: a 32-byte Ed25519 seed signing through dsign (libsodium)."""

    seed: bytes

    def sign(self, msg: bytes) -> bytes:
        return ed25519_sign(SignKeyDSIGN(self.seed), msg)


def _make_cold_keypair() -> tuple[_ColdKey, bytes]:
    """Generate a cold key pair, returning (sign key, verification key bytes)."""
    seed = os.urandom(32)
    return _ColdKey(seed), ed25519_derive_vk(SignKeyDSIGN(seed))


def _kes_sign_at(kes_sk: KesSecretKey, period: int, msg: bytes) -> bytes:
    """Evolve a fresh KES key to ``period`` and sign there (as the forging node does)."""
    for p in range(period):
        evolved = kes_update(kes_sk, p)
        assert evolved is not None
        kes_sk = evolved
    return kes_sign(kes_sk, period, msg)


def _make_ocert(
    cold_sk: _ColdKey,
    kes_vk: bytes,
    cert_count: int = 0,
    kes_period_start: int = 0,
) -> OCert:
    """Create a valid operational certificate signed by the cold key."""
    payload = ocert_signable(kes_vk, cert_count, kes_period_start)
    cold_sig = cold_sk.sign(payload)
    return OCert(
        vk_hot=kes_vk,
        n=cert_count,
        kes_period=kes_period_start,
        sigma=cold_sig,
    )


def _make_full_test_data(
    kes_depth: int = 2,
    cert_count: int = 0,
    kes_period_start: int = 0,
    current_kes_period: int = 0,
) -> dict:
    """Create a complete set of test data for OCERT validation."""
    cold_sk, cold_vk = _make_cold_keypair()
    kes_sk = kes_keygen(kes_depth)
    kes_vk = kes_derive_vk(kes_sk)
    ocert = _make_ocert(cold_sk, kes_vk, cert_count, kes_period_start)

    msg = b"test block header body"
    relative_period = current_kes_period - kes_period_start
    kes_sig = _kes_sign_at(kes_sk, relative_period, msg)

    return {
        "cold_sk": cold_sk,
        "cold_vk": cold_vk,
        "kes_sk": kes_sk,
        "kes_vk": kes_vk,
        "ocert": ocert,
        "msg": msg,
        "kes_sig": kes_sig,
        "current_kes_period": current_kes_period,
        "kes_depth": kes_depth,
    }


# ---------------------------------------------------------------------------
# Cold signature verification tests
# ---------------------------------------------------------------------------


class TestColdSigVerification:
    """Test OCert cold key signature verification."""

    def test_valid_signature(self) -> None:
        """A properly signed OCert should verify."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_vk = b"\xab" * 32
        ocert = _make_ocert(cold_sk, kes_vk, cert_count=5, kes_period_start=10)
        assert verify_ocert_cold_sig(cold_vk, ocert)

    def test_wrong_cold_key(self) -> None:
        """Verifying with wrong cold key should fail."""
        cold_sk, _ = _make_cold_keypair()
        _, wrong_vk = _make_cold_keypair()
        kes_vk = b"\xab" * 32
        ocert = _make_ocert(cold_sk, kes_vk)
        assert not verify_ocert_cold_sig(wrong_vk, ocert)

    def test_tampered_kes_vk(self) -> None:
        """Changing the KES VK after signing should invalidate."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_vk = b"\xab" * 32
        ocert = _make_ocert(cold_sk, kes_vk)
        # Tamper with the KES VK
        tampered = OCert(
            vk_hot=b"\xcd" * 32,
            n=ocert.n,
            kes_period=ocert.kes_period,
            sigma=ocert.sigma,
        )
        assert not verify_ocert_cold_sig(cold_vk, tampered)

    def test_tampered_counter(self) -> None:
        """Changing the cert counter after signing should invalidate."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_vk = b"\xab" * 32
        ocert = _make_ocert(cold_sk, kes_vk, cert_count=5)
        tampered = OCert(
            vk_hot=ocert.vk_hot,
            n=6,  # changed
            kes_period=ocert.kes_period,
            sigma=ocert.sigma,
        )
        assert not verify_ocert_cold_sig(cold_vk, tampered)

    def test_tampered_kes_period(self) -> None:
        """Changing the KES period after signing should invalidate."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_vk = b"\xab" * 32
        ocert = _make_ocert(cold_sk, kes_vk, kes_period_start=10)
        tampered = OCert(
            vk_hot=ocert.vk_hot,
            n=ocert.n,
            kes_period=11,  # changed
            sigma=ocert.sigma,
        )
        assert not verify_ocert_cold_sig(cold_vk, tampered)


# ---------------------------------------------------------------------------
# Full OCERT validation tests
# ---------------------------------------------------------------------------


class TestValidateOcert:
    """Test the full OCERT transition rule validation."""

    def test_valid_ocert(self) -> None:
        """A fully valid OCert should pass all checks."""
        data = _make_full_test_data(
            kes_depth=2,
            cert_count=0,
            kes_period_start=0,
            current_kes_period=0,
        )
        errors = validate_ocert(
            ocert=data["ocert"],
            cold_vk=data["cold_vk"],
            current_kes_period=data["current_kes_period"],
            current_issue_no=0,
            header_body_cbor=data["msg"],
            kes_sig=data["kes_sig"],
            max_kes_evo=4,  # depth 2 = 4 periods
            kes_depth=data["kes_depth"],
        )
        assert errors == [], f"Expected no errors, got: {errors}"

    def test_kes_before_start(self) -> None:
        """KES period before cert start should fail."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_sk = kes_keygen(2)
        kes_vk = kes_derive_vk(kes_sk)
        ocert = _make_ocert(cold_sk, kes_vk, kes_period_start=10)

        errors = validate_ocert(
            ocert=ocert,
            cold_vk=cold_vk,
            current_kes_period=5,  # before start
            current_issue_no=0,
            header_body_cbor=b"msg",
            kes_sig=b"\x00" * 192,  # will also fail KES sig
            max_kes_evo=4,
            kes_depth=2,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.KES_BEFORE_START in failures

    def test_kes_after_end(self) -> None:
        """KES period at or after cert end should fail."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_sk = kes_keygen(2)
        kes_vk = kes_derive_vk(kes_sk)
        ocert = _make_ocert(cold_sk, kes_vk, kes_period_start=0)

        errors = validate_ocert(
            ocert=ocert,
            cold_vk=cold_vk,
            current_kes_period=4,  # at the end (max_kes_evo=4)
            current_issue_no=0,
            header_body_cbor=b"msg",
            kes_sig=b"\x00" * 192,
            max_kes_evo=4,
            kes_depth=2,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.KES_AFTER_END in failures

    def test_counter_too_small(self) -> None:
        """On-chain counter > cert counter should fail."""
        data = _make_full_test_data(
            kes_depth=2,
            cert_count=3,
            current_kes_period=0,
        )
        errors = validate_ocert(
            ocert=data["ocert"],
            cold_vk=data["cold_vk"],
            current_kes_period=0,
            current_issue_no=5,  # > cert_count of 3
            header_body_cbor=data["msg"],
            kes_sig=data["kes_sig"],
            max_kes_evo=4,
            kes_depth=2,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.COUNTER_TOO_SMALL in failures

    def test_counter_equal_is_valid(self) -> None:
        """On-chain counter == cert counter is valid (m <= n)."""
        data = _make_full_test_data(
            kes_depth=2,
            cert_count=5,
            current_kes_period=0,
        )
        errors = validate_ocert(
            ocert=data["ocert"],
            cold_vk=data["cold_vk"],
            current_kes_period=0,
            current_issue_no=5,  # == cert_count
            header_body_cbor=data["msg"],
            kes_sig=data["kes_sig"],
            max_kes_evo=4,
            kes_depth=2,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.COUNTER_TOO_SMALL not in failures

    def test_no_counter_for_key_hash(self) -> None:
        """Missing counter entry should fail."""
        data = _make_full_test_data(kes_depth=2, current_kes_period=0)
        errors = validate_ocert(
            ocert=data["ocert"],
            cold_vk=data["cold_vk"],
            current_kes_period=0,
            current_issue_no=None,  # no entry
            header_body_cbor=data["msg"],
            kes_sig=data["kes_sig"],
            max_kes_evo=4,
            kes_depth=2,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.NO_COUNTER_FOR_KEY_HASH in failures

    def test_invalid_cold_signature(self) -> None:
        """Invalid cold signature should fail."""
        data = _make_full_test_data(kes_depth=2, current_kes_period=0)
        # Create an OCert with a bad cold signature
        bad_ocert = OCert(
            vk_hot=data["ocert"].vk_hot,
            n=data["ocert"].n,
            kes_period=data["ocert"].kes_period,
            sigma=b"\x00" * 64,  # invalid signature
        )
        errors = validate_ocert(
            ocert=bad_ocert,
            cold_vk=data["cold_vk"],
            current_kes_period=0,
            current_issue_no=0,
            header_body_cbor=data["msg"],
            kes_sig=data["kes_sig"],
            max_kes_evo=4,
            kes_depth=2,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.INVALID_SIGNATURE in failures

    def test_invalid_kes_signature(self) -> None:
        """Invalid KES signature should fail."""
        data = _make_full_test_data(kes_depth=2, current_kes_period=0)
        errors = validate_ocert(
            ocert=data["ocert"],
            cold_vk=data["cold_vk"],
            current_kes_period=0,
            current_issue_no=0,
            header_body_cbor=data["msg"],
            kes_sig=b"\x00" * 192,  # invalid KES sig
            max_kes_evo=4,
            kes_depth=2,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.INVALID_KES_SIGNATURE in failures

    def test_valid_at_nonzero_period(self) -> None:
        """Valid OCert at a non-zero KES period."""
        kes_depth = 2
        kes_period_start = 5
        current_kes_period = 7  # relative period = 2

        cold_sk, cold_vk = _make_cold_keypair()
        kes_sk = kes_keygen(kes_depth)
        kes_vk = kes_derive_vk(kes_sk)
        ocert = _make_ocert(
            cold_sk,
            kes_vk,
            cert_count=0,
            kes_period_start=kes_period_start,
        )

        msg = b"nonzero period block"
        relative_period = current_kes_period - kes_period_start
        kes_sig = _kes_sign_at(kes_sk, relative_period, msg)

        errors = validate_ocert(
            ocert=ocert,
            cold_vk=cold_vk,
            current_kes_period=current_kes_period,
            current_issue_no=0,
            header_body_cbor=msg,
            kes_sig=kes_sig,
            max_kes_evo=4,
            kes_depth=kes_depth,
        )
        assert errors == []


# ---------------------------------------------------------------------------
# Hypothesis property tests
# ---------------------------------------------------------------------------


class TestOcertHypothesis:
    """Property-based tests for OCert validation."""

    @given(
        cert_count=st.integers(min_value=0, max_value=1000),
        issue_no=st.integers(min_value=0, max_value=1000),
    )
    @settings(max_examples=50, deadline=10000)
    def test_counter_monotonicity(self, cert_count: int, issue_no: int) -> None:
        """Counter check: fails iff issue_no > cert_count."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_sk = kes_keygen(1)
        kes_vk = kes_derive_vk(kes_sk)
        ocert = _make_ocert(cold_sk, kes_vk, cert_count=cert_count)

        msg = b"counter test"
        kes_sig = kes_sign(kes_sk, 0, msg)

        errors = validate_ocert(
            ocert=ocert,
            cold_vk=cold_vk,
            current_kes_period=0,
            current_issue_no=issue_no,
            header_body_cbor=msg,
            kes_sig=kes_sig,
            max_kes_evo=2,
            kes_depth=1,
        )
        failures = {e.failure for e in errors}

        if issue_no > cert_count:
            assert OCertFailure.COUNTER_TOO_SMALL in failures
        else:
            assert OCertFailure.COUNTER_TOO_SMALL not in failures

    @given(
        kes_period_start=st.integers(min_value=0, max_value=100),
        current_period=st.integers(min_value=0, max_value=200),
    )
    @settings(max_examples=50, deadline=10000)
    def test_kes_period_bounds(self, kes_period_start: int, current_period: int) -> None:
        """KES period bounds: c_0 <= current < c_0 + max_kes_evo."""
        max_kes_evo = 2  # small for testing
        cold_sk, cold_vk = _make_cold_keypair()
        kes_sk = kes_keygen(1)
        kes_vk = kes_derive_vk(kes_sk)
        ocert = _make_ocert(cold_sk, kes_vk, kes_period_start=kes_period_start)

        errors = validate_ocert(
            ocert=ocert,
            cold_vk=cold_vk,
            current_kes_period=current_period,
            current_issue_no=0,
            header_body_cbor=b"bounds test",
            kes_sig=b"\x00" * 128,  # we only care about period checks
            max_kes_evo=max_kes_evo,
            kes_depth=1,
        )
        failures = {e.failure for e in errors}

        if current_period < kes_period_start:
            assert OCertFailure.KES_BEFORE_START in failures
        else:
            assert OCertFailure.KES_BEFORE_START not in failures

        if current_period >= kes_period_start + max_kes_evo:
            assert OCertFailure.KES_AFTER_END in failures
        else:
            assert OCertFailure.KES_AFTER_END not in failures


# ---------------------------------------------------------------------------
# Test 4: OCert counter increment across blocks
# ---------------------------------------------------------------------------


class TestOcertCounterSequence:
    """Simulate a sequence of blocks from the same pool where the OCert
    counter must be non-decreasing.

    The OCERT rule requires: m <= n, where m is the on-chain counter and
    n is the cert's counter. When a new cert is issued, the on-chain
    counter updates to max(m, n).

    Spec ref: Shelley formal spec, Figure 16 (OCERT rule), predicate:
        currentIssueNo(oce, cs, hk) = m AND m <= n

    Haskell ref: ocertTransition in Cardano.Ledger.Shelley.Rules.OCert
    """

    def test_incrementing_counters_accepted(self) -> None:
        """A sequence of OCerts with increasing counters should all validate."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_depth = 2
        kes_sk = kes_keygen(kes_depth)
        kes_vk = kes_derive_vk(kes_sk)

        on_chain_counter = 0

        for cert_count in [0, 1, 2, 5, 10]:
            ocert = _make_ocert(
                cold_sk,
                kes_vk,
                cert_count=cert_count,
                kes_period_start=0,
            )
            msg = f"block with counter {cert_count}".encode()
            kes_sig = kes_sign(kes_sk, 0, msg)

            errors = validate_ocert(
                ocert=ocert,
                cold_vk=cold_vk,
                current_kes_period=0,
                current_issue_no=on_chain_counter,
                header_body_cbor=msg,
                kes_sig=kes_sig,
                max_kes_evo=4,
                kes_depth=kes_depth,
            )
            failures = {e.failure for e in errors}
            assert OCertFailure.COUNTER_TOO_SMALL not in failures, (
                f"Counter {cert_count} rejected with on-chain {on_chain_counter}"
            )

            # Simulate on-chain counter update: max(m, n)
            on_chain_counter = max(on_chain_counter, cert_count)

    def test_decremented_counter_rejected(self) -> None:
        """An OCert with counter lower than on-chain should be rejected."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_depth = 2
        kes_sk = kes_keygen(kes_depth)
        kes_vk = kes_derive_vk(kes_sk)

        # Simulate: on-chain counter is 5, new cert says 3
        ocert = _make_ocert(
            cold_sk,
            kes_vk,
            cert_count=3,
            kes_period_start=0,
        )
        msg = b"block with stale counter"
        kes_sig = kes_sign(kes_sk, 0, msg)

        errors = validate_ocert(
            ocert=ocert,
            cold_vk=cold_vk,
            current_kes_period=0,
            current_issue_no=5,  # on-chain > cert counter
            header_body_cbor=msg,
            kes_sig=kes_sig,
            max_kes_evo=4,
            kes_depth=kes_depth,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.COUNTER_TOO_SMALL in failures

    def test_equal_counter_accepted(self) -> None:
        """An OCert with counter equal to on-chain should be accepted."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_depth = 2
        kes_sk = kes_keygen(kes_depth)
        kes_vk = kes_derive_vk(kes_sk)

        ocert = _make_ocert(
            cold_sk,
            kes_vk,
            cert_count=5,
            kes_period_start=0,
        )
        msg = b"block with equal counter"
        kes_sig = kes_sign(kes_sk, 0, msg)

        errors = validate_ocert(
            ocert=ocert,
            cold_vk=cold_vk,
            current_kes_period=0,
            current_issue_no=5,  # equal to cert counter
            header_body_cbor=msg,
            kes_sig=kes_sig,
            max_kes_evo=4,
            kes_depth=kes_depth,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.COUNTER_TOO_SMALL not in failures

    def test_counter_sequence_with_gaps(self) -> None:
        """Non-contiguous counter increments (0, 3, 7, 100) should all pass.

        The spec only requires m <= n, not n == m + 1.
        """
        cold_sk, cold_vk = _make_cold_keypair()
        kes_depth = 2
        kes_sk = kes_keygen(kes_depth)
        kes_vk = kes_derive_vk(kes_sk)

        on_chain_counter = 0
        for cert_count in [0, 3, 7, 100]:
            ocert = _make_ocert(
                cold_sk,
                kes_vk,
                cert_count=cert_count,
                kes_period_start=0,
            )
            msg = f"gap-counter-{cert_count}".encode()
            kes_sig = kes_sign(kes_sk, 0, msg)

            errors = validate_ocert(
                ocert=ocert,
                cold_vk=cold_vk,
                current_kes_period=0,
                current_issue_no=on_chain_counter,
                header_body_cbor=msg,
                kes_sig=kes_sig,
                max_kes_evo=4,
                kes_depth=kes_depth,
            )
            failures = {e.failure for e in errors}
            assert OCertFailure.COUNTER_TOO_SMALL not in failures
            on_chain_counter = max(on_chain_counter, cert_count)

    def test_replay_old_counter_after_increment(self) -> None:
        """After counter advances to 5, replaying counter=2 fails."""
        cold_sk, cold_vk = _make_cold_keypair()
        kes_depth = 2
        kes_sk = kes_keygen(kes_depth)
        kes_vk = kes_derive_vk(kes_sk)

        # First: valid cert with counter 5
        ocert5 = _make_ocert(cold_sk, kes_vk, cert_count=5, kes_period_start=0)
        msg = b"valid block"
        kes_sig = kes_sign(kes_sk, 0, msg)

        errors = validate_ocert(
            ocert=ocert5,
            cold_vk=cold_vk,
            current_kes_period=0,
            current_issue_no=0,
            header_body_cbor=msg,
            kes_sig=kes_sig,
            max_kes_evo=4,
            kes_depth=kes_depth,
        )
        assert not any(e.failure == OCertFailure.COUNTER_TOO_SMALL for e in errors)

        # Now on-chain counter is 5. Replay counter=2 should fail.
        ocert2 = _make_ocert(cold_sk, kes_vk, cert_count=2, kes_period_start=0)
        msg2 = b"replay block"
        kes_sig2 = kes_sign(kes_sk, 0, msg2)

        errors = validate_ocert(
            ocert=ocert2,
            cold_vk=cold_vk,
            current_kes_period=0,
            current_issue_no=5,
            header_body_cbor=msg2,
            kes_sig=kes_sig2,
            max_kes_evo=4,
            kes_depth=kes_depth,
        )
        failures = {e.failure for e in errors}
        assert OCertFailure.COUNTER_TOO_SMALL in failures
