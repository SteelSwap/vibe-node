"""Ed25519 digital signatures: the contract for ``Cardano.Crypto.DSIGN.Class``.

Cardano's ``DSIGN`` is ``Ed25519DSIGN``, implemented on libsodium's
``crypto_sign_ed25519_*`` (non-``ED25519_COMPAT`` verification, which rejects
S >= L, small-order R and non-canonical or small-order public keys). Module
m7.1.2 (dsign-libsodium) fills the stubs through the node's pinned libsodium
(vendor/libsodium-iog); until then nothing calls them.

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


def raw_deserialise_ver_key_dsign(raw: bytes) -> VerKeyDSIGN | None:
    """``None`` unless ``raw`` is exactly 32 bytes.

    Haskell: ``rawDeserialiseVerKeyDSIGN = rawDecodeFixedSized`` (Class.hs:217-218).
    """
    raise NotImplementedError("m7.1.2 dsign-libsodium")


def raw_deserialise_sig_dsign(raw: bytes) -> SigDSIGN | None:
    """``None`` unless ``raw`` is exactly 64 bytes.

    Haskell: ``rawDeserialiseSigDSIGN = rawDecodeFixedSized`` (Class.hs:221-222).
    """
    raise NotImplementedError("m7.1.2 dsign-libsodium")


def ed25519_derive_vk(sk: SignKeyDSIGN) -> VerKeyDSIGN:
    """The verification key of a seed.

    Haskell: ``deriveVerKeyDSIGN`` for ``Ed25519DSIGN``, via
    ``crypto_sign_ed25519_seed_keypair`` / ``crypto_sign_ed25519_sk_to_pk``
    (Class.hs:157; Ed25519.hs:171-180, 215-226).
    """
    raise NotImplementedError("m7.1.2 dsign-libsodium")


def ed25519_sign(sk: SignKeyDSIGN, msg: bytes) -> SigDSIGN:
    """Sign ``msg`` (the signable representation, already serialised).

    Haskell: ``signDSIGN`` for ``Ed25519DSIGN``, via ``crypto_sign_ed25519_detached``
    (Class.hs:179-184; Ed25519.hs:185-196).
    """
    raise NotImplementedError("m7.1.2 dsign-libsodium")


def ed25519_verify(vk: VerKeyDSIGN, msg: bytes, sig: SigDSIGN) -> bool:
    """Verify an Ed25519 signature exactly as libsodium does.

    Haskell: ``verifyDSIGN`` for ``Ed25519DSIGN``, via
    ``crypto_sign_ed25519_verify_detached`` (Class.hs:186-191; Ed25519.hs:198-213);
    the C code is vendor/libsodium-iog/src/libsodium/crypto_sign/ed25519/ref10/open.c.
    Haskell returns ``Either String ()``; ``True`` here is ``Right ()``.

    Raises:
        ValueError: if ``vk`` or ``sig`` has the wrong size (Haskell's types make
            that unrepresentable; callers decode with ``decode_fixed_sized``).
    """
    raise NotImplementedError("m7.1.2 dsign-libsodium")
