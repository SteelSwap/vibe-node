"""KES (Key-Evolving Signatures) — Sum-composition over Ed25519.

Implements the iterated sum construction from MMM (Malkin-Micciancio-Miner,
Section 3.1 of https://eprint.iacr.org/2001/034) as used by Cardano's
Ouroboros Praos for block header signatures.

Cardano uses ``Sum6KES Ed25519DSIGN Blake2b_256`` — a depth-6 binary tree of
Ed25519 key pairs, giving 2^6 = 64 total time periods. The KES verification
key is a 32-byte Blake2b-256 hash (at internal nodes) or a 32-byte Ed25519
public key (at leaves).

Spec references:
    * Shelley formal spec, Section "Cryptographic primitives", Figure 2
      (KES cryptographic definitions)
    * Shelley formal spec, crypto-details.tex — "The sign_ev and verify_ev
      functions use the iterated sum construction from Section 3.1 of
      [MMM paper]. We allow up to 2^7 key evolutions."
    * ``cardano-crypto-class`` — ``Cardano.Crypto.KES.Sum``
    * ``cardano-crypto-class`` — ``Cardano.Crypto.KES.Class``

Haskell references:
    * ``SumKES`` in ``Cardano.Crypto.KES.Sum``
    * ``verifySignedKES`` in ``Cardano.Crypto.KES.Class``
    * ``rawSerialiseSigKES`` / ``rawDeserialiseSigKES``
    * ``deriveVerKeyKES`` / ``hashVerKeyKES``

This module focuses on **verification** (needed for chain sync). Signing
is also implemented for testing completeness.

M7 contract (rework plan §2.2, S1 row): this module is the KES contract,
mirroring ``Cardano.Crypto.KES.Class``
(vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/KES/Class.hs) for
``Sum6KES Ed25519DSIGN Blake2b_256``
(vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/KES/Sum.hs:104). It
imports only the standard library at import time. The leaf (``SingleKES``) signs
and verifies through ``vibe.cardano.crypto.dsign``, i.e. the pinned libsodium,
imported on first use.

Key layout mirrors Haskell exactly: a ``SumKES`` sign key is ``(sk, r_1, vk_0,
vk_1)`` (Sum.hs:139-145), holding only the *active* half plus the seed of the
right half (zeroed once the right half is in use), never the whole tree. That
makes ``rawSerialiseSignKeyKES`` a field-by-field concatenation (Sum.hs:278-288)
and keeps a depth-6 key at 7 nodes instead of 127.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass

__haskell_api__ = "Cardano.Crypto.KES.Class"

# ---------------------------------------------------------------------------
# Constants (type-level in Haskell: they are fixed by Sum6KES, not by genesis)
# ---------------------------------------------------------------------------

ED25519_VK_SIZE = 32
"""``VerKeySizeKES`` at every level: an Ed25519 key at the leaf, a Blake2b-256 hash above."""

ED25519_SIG_SIZE = 64
"""Size of an Ed25519 signature (the ``SingleKES`` signature) in bytes."""

HASH_SIZE = 32
"""Blake2b-256 digest size used for KES VK hashing and seed expansion."""

SEED_SIZE = 32
"""``SeedSizeKES`` at every level (= ``SeedSizeDSIGN Ed25519DSIGN``)."""

CARDANO_KES_DEPTH = 6
"""Tree depth of ``Sum6KES`` (``KES StandardCrypto``): 2^6 = 64 periods.

The number of evolutions a node may actually use is the genesis parameter
``maxKESEvolutions``; callers pass it explicitly (it is not a constant here)."""

_ZERO_SEED = bytes(SEED_SIZE)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _blake2b_256(data: bytes) -> bytes:
    """Compute Blake2b-256 hash."""
    return hashlib.blake2b(data, digest_size=HASH_SIZE).digest()


def _expand_seed(seed: bytes) -> tuple[bytes, bytes]:
    """Split a seed into the seeds of the two halves.

    Haskell: ``Cardano.Crypto.Libsodium.Hash.expandHashWith``
    (vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/Libsodium/Hash.hs:43-66):
    ``r_0 = H(0x01 || seed)``, ``r_1 = H(0x02 || seed)``, H = Blake2b-256. The domain
    byte is a prefix, not a Blake2b personalization (VNODE-417).
    """
    return _blake2b_256(b"\x01" + seed), _blake2b_256(b"\x02" + seed)


def kes_vk_hash(left_vk: bytes, right_vk: bytes) -> bytes:
    """Hash two child verification keys to produce a parent KES VK.

    In the sum-composition scheme, an internal node's verification key
    is ``Blake2b-256(vk_left || vk_right)``.

    Haskell ref: ``Cardano.Crypto.KES.Class.hashPairOfVKeys``
        (vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/KES/Class.hs:655-661), used by ``SumKES``'s ``verifyKES`` and ``deriveVerKeyKES`` (Sum.hs:190-196, 210-211).

    Args:
        left_vk: 32-byte verification key of the left child.
        right_vk: 32-byte verification key of the right child.

    Returns:
        32-byte Blake2b-256 hash.
    """
    return _blake2b_256(left_vk + right_vk)


# ---------------------------------------------------------------------------
# KES sign key
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KesSecretKey:
    """A KES sign key, laid out as Haskell's ``SignKeyKES``.

    * depth 0 (``SignKeySingleKES``, Single.hs): ``seed`` is the 32-byte Ed25519
      seed (the serialised ``SignKeyDSIGN Ed25519DSIGN``).
    * depth d > 0 (``SignKeySumKES sk r_1 vk_0 vk_1``, Sum.hs:139-145): ``sk`` is the
      sign key of the half currently in use (depth d-1), ``r1`` the seed of the right
      half (all zero once the right half is in use), ``vk0``/``vk1`` the verification
      keys of the two halves.

    Haskell keeps sign keys in mlocked memory; Python cannot, so a key evolved past
    a period simply drops its reference to the old leaf seed.
    """

    depth: int
    seed: bytes | None = None
    sk: KesSecretKey | None = None
    r1: bytes | None = None
    vk0: bytes | None = None
    vk1: bytes | None = None


def kes_keygen_from_seed(seed: bytes, depth: int) -> KesSecretKey:
    """Generate the KES sign key of a 32-byte seed.

    Haskell ref: ``genKeyKESWith`` — ``SingleKES`` is ``genKeyDSIGN`` of the seed
    (Single.hs:134-135); ``SumKES``'s ``genKeyKESWith`` (Sum.hs:247-258) expands the seed into ``(r_0, r_1)``,
    generates both halves to get ``vk_0``/``vk_1``, then keeps only ``sk_0`` and ``r_1``.

    Raises:
        ValueError: If seed is not 32 bytes.
    """
    if len(seed) != SEED_SIZE:
        raise ValueError(f"KES seed must be {SEED_SIZE} bytes, got {len(seed)}")
    seed = bytes(seed)
    if depth == 0:
        return KesSecretKey(depth=0, seed=seed)
    r0, r1 = _expand_seed(seed)
    sk0 = kes_keygen_from_seed(r0, depth - 1)
    vk1 = kes_derive_vk(kes_keygen_from_seed(r1, depth - 1))
    return KesSecretKey(depth=depth, sk=sk0, r1=r1, vk0=kes_derive_vk(sk0), vk1=vk1)


def kes_keygen(depth: int) -> KesSecretKey:
    """Generate a fresh KES sign key from a random 32-byte seed.

    Haskell ref: ``Cardano.Crypto.KES.Class.genKeyKES`` (Class.hs:307-312) takes the seed
    from the caller; cardano-cli draws it from the system CSPRNG, as ``os.urandom`` does.
    """
    return kes_keygen_from_seed(os.urandom(SEED_SIZE), depth)


def kes_derive_vk(sk: KesSecretKey) -> bytes:
    """Derive the 32-byte verification key from a KES sign key.

    Haskell ref: ``Cardano.Crypto.KES.Class.deriveVerKeyKES`` (Class.hs:217);
        ``SingleKES``: ``deriveVerKeyKES`` via ``deriveVerKeyDSIGNM`` (Single.hs:117-118);
        ``SumKES``: ``deriveVerKeyKES`` is ``hashPairOfVKeys (vk_0, vk_1)`` (Sum.hs:210-211).
    """
    if sk.depth == 0:
        if sk.seed is None:
            raise ValueError("KES leaf key has been forgotten")
        from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_derive_vk

        return ed25519_derive_vk(SignKeyDSIGN(sk.seed))
    assert sk.vk0 is not None and sk.vk1 is not None
    return kes_vk_hash(sk.vk0, sk.vk1)


# ---------------------------------------------------------------------------
# KES Signature Format
# ---------------------------------------------------------------------------

# A SumKES signature is ``SigSumKES sigma vk_0 vk_1`` (Sum.hs:163-169), serialised as
# ``rawEncode sigma || vk_0 || vk_1`` (Sum.hs:331-336): the child signature first, then
# the verification keys of *both* halves of that level. With 32-byte keys at every
# level the size is 64 + 64 * depth, i.e. 448 bytes for Sum6KES.


def kes_sig_size(depth: int) -> int:
    """Calculate the KES signature size for a given depth.

    sig_size(0) = 64 (Ed25519 signature)
    sig_size(d) = sig_size(d-1) + 2 * 32 = 64 * (d + 1)

    Haskell ref: ``type FixedSize (SigKES (SumKES h d)) = SigSizeKES d + VerKeySizeKES d * 2``
        in the ``FixedSizeCodec (SigKES (SumKES h d))`` instance of ``Cardano.Crypto.KES.Sum``
        (Sum.hs:323-330).

    Args:
        depth: KES tree depth.

    Returns:
        Signature size in bytes.
    """
    return ED25519_SIG_SIZE + depth * 2 * ED25519_VK_SIZE


# ---------------------------------------------------------------------------
# KES Sign
# ---------------------------------------------------------------------------


def kes_sign(sk: KesSecretKey, period: int, msg: bytes) -> bytes:
    """Sign ``msg`` at KES ``period``.

    The signature is ``sigma || vk_0 || vk_1`` at each level (``SigSumKES``,
    Sum.hs:163-170), with the Ed25519 leaf signature innermost.

    Haskell ref: ``Cardano.Crypto.KES.Class.signKES`` (Class.hs:223-231);
        ``signKES`` of ``SumKES`` (Sum.hs:213-221) and ``signKES`` of ``SingleKES``
        (Single.hs:124-126).
        Haskell signs with a key already evolved to ``period`` (``updateKES``,
        Sum.hs:223-241). A key that is still behind ``period`` is evolved forward
        here on the fly: where the period lies in a right half whose key is not
        generated yet, the half is generated from ``r_1`` exactly as
        ``updateKESWith`` does at the boundary, so the result equals
        ``signKES t (updateKES^k sk)``. A key that has moved past ``period`` has
        erased that leaf (forward security). Haskell's ``SingleKES`` asserts
        ``t == 0`` and its ``SumKES`` would emit a signature that does not verify;
        here that is a ``ValueError``.

    Raises:
        ValueError: If ``period`` is out of range, or the key has evolved past it.
    """
    if period < 0 or period >= (1 << sk.depth):
        raise ValueError(f"KES period {period} out of range [0, {1 << sk.depth})")
    return _sign(sk, period, msg)


def _sign(sk: KesSecretKey, t: int, msg: bytes) -> bytes:
    if sk.depth == 0:
        if t != 0 or sk.seed is None:
            raise ValueError("KES key has evolved past the requested period")
        from vibe.cardano.crypto.dsign import SignKeyDSIGN, ed25519_sign

        return ed25519_sign(SignKeyDSIGN(sk.seed), msg)
    half = 1 << (sk.depth - 1)
    assert sk.sk is not None and sk.vk0 is not None and sk.vk1 is not None
    # r_1 is zeroed exactly when the right half is the one in use (Sum.hs:232-233).
    right_active = sk.r1 == _ZERO_SEED
    if t < half:
        if right_active:
            raise ValueError("KES key has evolved past the requested period")
        sigma = _sign(sk.sk, t, msg)
    elif right_active:
        sigma = _sign(sk.sk, t - half, msg)
    else:
        # Still in the left half: generate the right half from r_1 (Sum.hs:236-238).
        sigma = _sign(kes_keygen_from_seed(sk.r1, sk.depth - 1), t - half, msg)
    return sigma + sk.vk0 + sk.vk1


# ---------------------------------------------------------------------------
# KES Verify
# ---------------------------------------------------------------------------


def kes_verify(vk: bytes, depth: int, period: int, sig: bytes, msg: bytes) -> bool:
    """Verify a KES signature, exactly as ``verifyKES`` does.

    Haskell ref: ``Cardano.Crypto.KES.Class.verifyKES`` (Class.hs:181-189) and
        ``verifySignedKES`` (Class.hs:576-584); ``verifyKES`` of ``SumKES`` (Sum.hs:190-196)
        and ``verifyKES`` of ``SingleKES`` (Single.hs:104-106).

    At each level the embedded ``(vk_0, vk_1)`` must hash to the expected key; the
    walk goes left for ``t < T`` and right with ``t - T`` otherwise, and the leaf
    is ``verifyDSIGN`` (libsodium). Like Haskell, a period beyond ``2^depth`` is
    not rejected here: it walks the right spine (``SingleKES`` only *asserts*
    ``t == 0``). Praos rejects such periods before verifying (``KESAfterEnd``,
    because ``maxKESEvo <= 2^depth``).

    Returns:
        ``True`` iff Haskell's ``verifyKES`` returns ``Right ()``. A signature or key of
        the wrong size is ``False`` (``rawDeserialise*KES`` gives ``Nothing``).
    """
    if period < 0:
        return False
    if len(sig) != kes_sig_size(depth) or len(vk) != ED25519_VK_SIZE:
        return False
    return verify_kes(vk, depth, period, msg, sig) is None


KES_SUM_REJECT = "Reject"
"""The ``Left`` message of ``SumKES``'s ``verifyKES`` when ``(vk_0, vk_1)`` do not hash to the key
(Sum.hs:190-192)."""


def verify_kes(vk: bytes, depth: int, period: int, msg: bytes, sig: bytes) -> str | None:
    """``verifyKES`` as Haskell's ``Either String ()``: ``None`` is ``Right ()``.

    The arguments follow Haskell's order (``verifyKES ctxt vk t a sig``), with
    the type-level ``depth`` after the key; ``msg`` is the signable
    representation. At each ``SumKES`` level the signature's ``(vk_0, vk_1)``
    must hash to the key, else ``Left "Reject"``; the walk goes left for
    ``t < T`` and right with ``t - T`` otherwise, and the leaf is
    ``verifyDSIGN`` (``Left "Verification failed"``). A period beyond
    ``2^depth`` walks the right spine, as in Haskell (``SingleKES`` only
    asserts ``t == 0``).

    Haskell: ``verifyKES`` of ``SumKES`` (Sum.hs:190-196) and ``verifyKES`` of
    ``SingleKES`` (Single.hs:104-106); ``verifySignedKES`` (Class.hs:576-584) is the same
    call on the ``SignedKES`` wrapper.

    Raises:
        ValueError: ``vk`` or ``sig`` has the wrong size, or ``period`` is
            negative (Haskell's types make these unrepresentable).
    """
    if period < 0:
        raise ValueError(f"KES period {period} is negative")
    if len(sig) != kes_sig_size(depth) or len(vk) != ED25519_VK_SIZE:
        raise ValueError(
            f"KES key of {len(vk)} bytes or signature of {len(sig)} bytes at depth {depth}"
        )
    from vibe.cardano.crypto.dsign import SigDSIGN, VerKeyDSIGN, verify_dsign

    vk = bytes(vk)
    sig = bytes(sig)
    t = period
    end = len(sig)
    for d in range(depth, 0, -1):
        child_end = end - 2 * ED25519_VK_SIZE
        vk0 = sig[child_end : child_end + ED25519_VK_SIZE]
        vk1 = sig[child_end + ED25519_VK_SIZE : end]
        if kes_vk_hash(vk0, vk1) != vk:
            return KES_SUM_REJECT
        half = 1 << (d - 1)
        if t < half:
            vk = vk0
        else:
            vk = vk1
            t -= half
        end = child_end
    return verify_dsign(VerKeyDSIGN(vk), msg, SigDSIGN(sig[:end]))


# ---------------------------------------------------------------------------
# KES Key Update (Evolution)
# ---------------------------------------------------------------------------


def kes_update(sk: KesSecretKey, current_period: int) -> KesSecretKey | None:
    """Evolve a KES key from ``current_period`` to ``current_period + 1``.

    Returns ``None`` once the key is exhausted.

    Haskell ref: ``Cardano.Crypto.KES.Class.updateKES`` (Class.hs:329-337);
        ``SumKES`` ``updateKESWith`` (Sum.hs:223-241), ``SingleKES`` ``updateKESWith``
        (Single.hs:128):
        inside a half the active key evolves; at the boundary the right half is
        generated from ``r_1`` and ``r_1`` is zeroed.
    """
    if current_period < 0:
        raise ValueError(f"KES period {current_period} must be >= 0")
    return _update(sk, current_period)


def _update(sk: KesSecretKey, t: int) -> KesSecretKey | None:
    if sk.depth == 0:
        return None
    half = 1 << (sk.depth - 1)
    assert sk.sk is not None and sk.r1 is not None
    if t + 1 < half:
        child = _update(sk.sk, t)
        if child is None:
            return None
        return KesSecretKey(depth=sk.depth, sk=child, r1=sk.r1, vk0=sk.vk0, vk1=sk.vk1)
    if t + 1 == half:
        child = kes_keygen_from_seed(sk.r1, sk.depth - 1)
        return KesSecretKey(depth=sk.depth, sk=child, r1=_ZERO_SEED, vk0=sk.vk0, vk1=sk.vk1)
    child = _update(sk.sk, t - half)
    if child is None:
        return None
    return KesSecretKey(depth=sk.depth, sk=child, r1=sk.r1, vk0=sk.vk0, vk1=sk.vk1)


# ---------------------------------------------------------------------------
# Convenience: verify from raw CBOR-decoded block header data
# ---------------------------------------------------------------------------


def kes_verify_block_signature(
    kes_vk: bytes,
    kes_period: int,
    kes_sig: bytes,
    header_body_cbor: bytes,
    *,
    depth: int = CARDANO_KES_DEPTH,
) -> bool:
    """Verify a KES signature on a Cardano block header body.

    This is the top-level function used during block validation to check
    the KES signature ``sigma`` in the OCERT rule:
        V^KES_{vk_hot}(serialised(bhb))_sigma^t

    Haskell: ``verifySignedKES`` (Class.hs:576-584), as Praos's ``validateKESSignature``
    calls it on the header body (vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos.hs:608-645).

    Args:
        kes_vk: 32-byte KES verification key (the hot key from the OCert).
        kes_period: The relative KES period ``t = kesPeriod(slot) - c_0``.
        kes_sig: The KES signature from the block header.
        header_body_cbor: The serialized block header body (the signed message).
        depth: KES tree depth (6: ``Sum6KES``, fixed by the protocol's crypto).

    Returns:
        True if the signature is valid.
    """
    return kes_verify(kes_vk, depth, kes_period, kes_sig, header_body_cbor)
