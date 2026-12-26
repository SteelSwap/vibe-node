"""Operational Certificate (OCert): the cold-key signature check.

An operational certificate creates a chain of trust from a cold (offline)
stake pool key to a hot (online) KES key that signs block headers. This
module keeps only the cold-key signature check, :func:`verify_ocert_cold_sig`.
The OCERT checks of a Praos header (the KES period window, the cold and KES
signatures, the counter rule, in Haskell's order and with Haskell's
``PraosValidationErr`` constructors) are ``doValidateKESSignature`` in
``vibe.cardano.consensus.protocol.praos`` (plan module 3.9a); the spec-shaped
``validate_ocert`` with its ``OCertFailure``/``OCertError`` that stood here
(a different check order, and no ``CounterOverIncrementedOCERT``) was deleted
in plan part 3.9b and is a retired name (tests/binary/test_forbidden_imports.py).

The certificate itself is ``vibe.cardano.protocol.praos.header.OCert`` (the
single owner of the type, its codec, ``OCertSignable`` and ``kesPeriod``):
    * ``vk_hot``     — the hot KES verification key (32 bytes)
    * ``n``          — certificate issue number (monotonically non-decreasing)
    * ``kes_period`` — KES period start (c_0)
    * ``sigma``      — Ed25519 signature by the cold key over
                        ``vk_hot || word64BE n || word64BE c_0``

Spec references:
    * Shelley formal spec, Section "Blockchain layer", Figure 16 (OCERT rule)
    * Shelley formal spec, crypto-details.tex — KES section
    * Shelley delegation design spec, Section "Operational Key Certificates"

Haskell references:
    * ``OCert``, ``OCertSignable`` in ``Cardano.Protocol.TPraos.OCert``
      (vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/TPraos/OCert.hs)
    * ``doValidateKESSignature`` in ``Ouroboros.Consensus.Protocol.Praos``
      (vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:626-671)

The cold-key signature is verified by ``vibe.cardano.crypto.dsign`` (the pinned
libsodium), as Haskell's ``verifySignedDSIGN`` does.
"""

from __future__ import annotations

from vibe.cardano.protocol.praos.header import OCert, ocert_signable

from .dsign import (
    ED25519_SIG_SIZE,
    ED25519_VER_KEY_SIZE,
    SigDSIGN,
    VerKeyDSIGN,
    ed25519_verify,
)

# ---------------------------------------------------------------------------
# Cold Key Signature Verification
# ---------------------------------------------------------------------------


def verify_ocert_cold_sig(
    cold_vk: bytes,
    ocert: OCert,
) -> bool:
    """Verify the cold key signature on an operational certificate.

    Checks: V_{vk_cold}(serialize(vk_hot, n, c_0))_tau

    Spec ref: Shelley formal spec, OCERT rule, predicate:
        ``V_{vk_cold}{serialised{(vk_hot, n, c_0)}}_{tau}``

    Haskell ref: ``DSIGN.verifySignedDSIGN () vkcold (ocertToSignable oc) tau`` in
        ``Ouroboros.Consensus.Protocol.Praos.doValidateKESSignature`` (Praos.hs:626-645), i.e. libsodium's
        ``crypto_sign_ed25519_verify_detached``. A key or signature of the wrong size
        cannot be decoded in Haskell; here it is ``False``.

    Args:
        cold_vk: 32-byte Ed25519 cold verification key.
        ocert: The operational certificate.

    Returns:
        True if the cold signature is valid.
    """
    if len(cold_vk) != ED25519_VER_KEY_SIZE or len(ocert.sigma) != ED25519_SIG_SIZE:
        return False
    payload = ocert_signable(ocert.vk_hot, ocert.n, ocert.kes_period)
    return ed25519_verify(VerKeyDSIGN(cold_vk), payload, SigDSIGN(ocert.sigma))
