"""Tests for the operational certificate's cold-key signature (``verify_ocert_cold_sig``).

The OCERT checks of a Praos header (the KES period window, the cold and KES
signatures and the counter rule) are ``doValidateKESSignature``'s, ported in
``vibe.cardano.consensus.protocol.praos`` (plan module 3.9a) and checked against
Haskell there: tests/conformance/consensus/test_genheader_vectors.py,
test_genheader_oracle.py and test_praos_header_replay.py (plan part 3.9b). The
spec-shaped ``validate_ocert`` these tests also covered was deleted in 3.9b.

Spec references:
    * Shelley formal spec, Figure 16 (OCERT rule), the cold-key signature predicate
    * Shelley delegation design spec — Operational Key Certificates
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk, ed25519_sign
from vibe.cardano.crypto.ocert import verify_ocert_cold_sig
from vibe.cardano.protocol.praos.header import OCert, ocert_signable

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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
