"""Ed25519 digital signatures: the contract for ``Cardano.Crypto.DSIGN.Class``.

Cardano's ``DSIGN`` is ``Ed25519DSIGN``, implemented on libsodium's
``crypto_sign_ed25519_*`` (non-``ED25519_COMPAT`` verification, which rejects
S >= L, small-order R and non-canonical or small-order public keys). Every
function here calls the mandatory ``_sodium`` extension, built from
vendor/libsodium-iog at the commit cardano-node 11.2.4 pins
(input-output-hk/libsodium @ dbb48cce), so each verdict is libsodium's, exactly
as in Haskell. There is no other Ed25519 backend in vibe-node.

The extension is imported on first use (this contract module imports only the
standard library at import time, rework plan §2.1); if it is missing the call
raises ``ImportError``, never a silent fallback.

Haskell counterparts (11.2.4 pins):

* ``Cardano.Crypto.DSIGN.Class``:
  vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/DSIGN/Class.hs
* ``Cardano.Crypto.DSIGN.Ed25519``:
  vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/DSIGN/Ed25519.hs

Keys and signatures are raw bytes of fixed size. On the wire they are CBOR
byte strings decoded with ``decodeFixedSized`` (wrong length = decode error,
Ed25519.hs:356-375), which is the decoder layer's job, not this module's.
"""

from __future__ import annotations

from types import ModuleType
from typing import NewType

__haskell_api__ = "Cardano.Crypto.DSIGN.Class"

ED25519_VER_KEY_SIZE = 32
"""``SizeVerKeyDSIGN Ed25519DSIGN`` = ``CRYPTO_SIGN_ED25519_PUBLICKEYBYTES``."""

ED25519_SIGN_KEY_SIZE = 32
"""``SizeSignKeyDSIGN Ed25519DSIGN`` = ``CRYPTO_SIGN_ED25519_SEEDBYTES``: the serialised
sign key is the 32-byte seed (Ed25519.hs:329-347)."""

ED25519_SIG_SIZE = 64
"""``SizeSigDSIGN Ed25519DSIGN`` = ``CRYPTO_SIGN_ED25519_BYTES`` (Ed25519.hs:349-354)."""

VerKeyDSIGN = NewType("VerKeyDSIGN", bytes)
"""A 32-byte Ed25519 verification key.

Haskell: ``VerKeyDSIGN Ed25519DSIGN`` = ``VerKeyEd25519DSIGN (PinnedSizedBytes 32)``
(Ed25519.hs:147-149).
"""

SignKeyDSIGN = NewType("SignKeyDSIGN", bytes)
"""A 32-byte Ed25519 seed (the serialised sign key).

Haskell: ``SignKeyDSIGN Ed25519DSIGN`` (Ed25519.hs:156-159); libsodium expands it to
64 bytes internally.
"""

SigDSIGN = NewType("SigDSIGN", bytes)
"""A 64-byte Ed25519 signature. Haskell: ``SigDSIGN Ed25519DSIGN`` (Ed25519.hs:161-163)."""


class DSIGNSizeError(ValueError):
    """A key, seed or signature of the wrong size reached a DSIGN primitive.

    Haskell's fixed-size types make this unrepresentable (``PinnedSizedBytes``); the
    decoder layer rejects wrong sizes with ``decodeFixedSized`` (Ed25519.hs:356-375).
    Here it is a programming error at the call site, never a verification verdict.
    """


_lib: ModuleType | None = None


def _sodium() -> ModuleType:
    """The mandatory ``_sodium`` extension (imported once, on first use)."""
    global _lib
    if _lib is None:
        try:
            from vibe.cardano.crypto import _sodium as lib
        except ImportError as exc:  # pragma: no cover - CI fails unless it is built
            raise ImportError(
                "vibe.cardano.crypto._sodium is not built, and there is no fallback. Run "
                "`git submodule update --init vendor/libsodium-iog && ./scripts/build-sodium.sh` "
                "(needs a C/C++ compiler and make)."
            ) from exc
        _lib = lib
    return _lib


def _check_size(value: bytes, size: int, what: str) -> None:
    if len(value) != size:
        raise DSIGNSizeError(f"{what} must be {size} bytes, got {len(value)}")


def raw_deserialise_ver_key_dsign(raw: bytes) -> VerKeyDSIGN | None:
    """``None`` unless ``raw`` is exactly 32 bytes.

    Haskell: ``rawDeserialiseVerKeyDSIGN = rawDecodeFixedSized`` (Class.hs:217-218).
    No point validation: like Haskell, an off-curve key decodes and fails at verify.
    """
    raw = bytes(raw)
    return VerKeyDSIGN(raw) if len(raw) == ED25519_VER_KEY_SIZE else None


def raw_deserialise_sig_dsign(raw: bytes) -> SigDSIGN | None:
    """``None`` unless ``raw`` is exactly 64 bytes.

    Haskell: ``rawDeserialiseSigDSIGN = rawDecodeFixedSized`` (Class.hs:221-222).
    """
    raw = bytes(raw)
    return SigDSIGN(raw) if len(raw) == ED25519_SIG_SIZE else None


def raw_deserialise_sign_key_dsign(raw: bytes) -> SignKeyDSIGN | None:
    """``None`` unless ``raw`` is exactly 32 bytes (the seed).

    Haskell: ``rawDeserialiseSignKeyDSIGN = rawDecodeFixedSized`` (Class.hs:219-220), whose
    Ed25519 instance is ``guardFixedSized bs $ pure . genKeyDSIGN $ mkSeedFromBytes bs``
    (Ed25519.hs:346); cardano-base's regression test rejects 33 NUL bytes
    (testlib/Test/Crypto/Regressions.hs).
    """
    raw = bytes(raw)
    return SignKeyDSIGN(raw) if len(raw) == ED25519_SIGN_KEY_SIZE else None


def gen_key_dsign(seed: bytes) -> SignKeyDSIGN:
    """The sign key of a 32-byte seed.

    Haskell: ``genKeyDSIGN`` for ``Ed25519DSIGN`` runs ``crypto_sign_ed25519_seed_keypair``
    on the seed (Ed25519.hs:215-224) and serialises back to the same seed
    (Ed25519.hs:329-345), so the serialised sign key *is* the seed.

    Raises:
        DSIGNSizeError: if ``seed`` is not 32 bytes.
    """
    seed = bytes(seed)
    _check_size(seed, ED25519_SIGN_KEY_SIZE, "Ed25519 seed")
    return SignKeyDSIGN(seed)


def ed25519_derive_vk(sk: SignKeyDSIGN) -> VerKeyDSIGN:
    """The verification key of a seed.

    Haskell: ``deriveVerKeyDSIGN`` for ``Ed25519DSIGN``, via
    ``crypto_sign_ed25519_seed_keypair`` / ``crypto_sign_ed25519_sk_to_pk``
    (Class.hs:157; Ed25519.hs:171-177, 215-224).

    Raises:
        DSIGNSizeError: if ``sk`` is not 32 bytes.
    """
    _check_size(sk, ED25519_SIGN_KEY_SIZE, "Ed25519 seed")
    return VerKeyDSIGN(_sodium().ed25519_derive_vk(bytes(sk)))


def ed25519_sign(sk: SignKeyDSIGN, msg: bytes) -> SigDSIGN:
    """Sign ``msg`` (the signable representation, already serialised).

    Haskell: ``signDSIGN`` for ``Ed25519DSIGN``, via ``crypto_sign_ed25519_detached``
    (Class.hs:179-184; Ed25519.hs:185-196). The 32-byte seed is expanded to libsodium's
    64-byte secret key in C and wiped after signing.

    Raises:
        DSIGNSizeError: if ``sk`` is not 32 bytes.
    """
    _check_size(sk, ED25519_SIGN_KEY_SIZE, "Ed25519 seed")
    return SigDSIGN(_sodium().ed25519_sign(bytes(sk), bytes(msg)))


def ed25519_verify(vk: VerKeyDSIGN, msg: bytes, sig: SigDSIGN) -> bool:
    """Verify an Ed25519 signature exactly as libsodium does.

    Haskell: ``verifyDSIGN`` for ``Ed25519DSIGN``, via
    ``crypto_sign_ed25519_verify_detached`` (Class.hs:186-191; Ed25519.hs:198-213);
    the C code is vendor/libsodium-iog/src/libsodium/crypto_sign/ed25519/ref10/open.c.
    Haskell returns ``Either String ()``; ``True`` here is ``Right ()``.

    Raises:
        DSIGNSizeError: (a ``ValueError``) if ``vk`` or ``sig`` has the wrong size
            (Haskell's types make that unrepresentable; callers decode with
            ``decode_fixed_sized`` or ``raw_deserialise_*``).
    """
    _check_size(vk, ED25519_VER_KEY_SIZE, "Ed25519 verification key")
    _check_size(sig, ED25519_SIG_SIZE, "Ed25519 signature")
    return _sodium().ed25519_verify(bytes(vk), bytes(msg), bytes(sig))
