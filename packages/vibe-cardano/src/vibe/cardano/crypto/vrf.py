"""VRF (Verifiable Random Function) for Ouroboros Praos leader election.

Cardano uses ECVRF-ED25519-SHA512-Elligator2 (draft-irtf-cfrg-vrf-03)
for slot leader election. The cryptographic operations are provided by
the IOG fork of libsodium which adds ``crypto_vrf_*`` functions.

This module provides:

1. **Pure Python leader check math** — the ``certified_nat_max_check``
   function implements the Praos leader eligibility formula using
   ``decimal.Decimal`` for exact arithmetic. This is what consensus needs.

2. **Optional native VRF operations** — if the ``_vrf_native`` pybind11
   extension is built (wrapping the IOG libsodium fork), ``vrf_verify``,
   ``vrf_prove``, ``vrf_proof_to_hash``, and ``vrf_keypair`` delegate
   to the C library. Otherwise they raise ``NotImplementedError``.

   The pybind11 extension replaces the previous ctypes-based approach
   for better type safety, error handling, and build reproducibility.

Spec references:
    - Ouroboros Praos paper, Section 4 (leader election)
    - Cardano Shelley formal spec, Section 16.1 (VRF verification)
    - draft-irtf-cfrg-vrf-03 (ECVRF construction)
    - Haskell: Cardano.Protocol.TPraos.Rules.Overlay (certifiedVRF)

M7 contract (rework plan §2.2, S1 row): this module is the VRF contract,
mirroring ``Cardano.Crypto.VRF.Class``
(vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/VRF/Class.hs) for
``PraosVRF`` (vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs).
It imports only the standard library at import time; the native extension is
loaded on first use. Module m7.1.2 (dsign-libsodium) makes the extension
mandatory, and consensus m7.3.6 deletes ``certified_nat_max_check``.
"""

from __future__ import annotations

import functools
import hashlib
import logging
from dataclasses import dataclass
from decimal import Decimal, getcontext
from typing import Final

__haskell_api__ = "Cardano.Crypto.VRF.Class"

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VRF_PROOF_SIZE: Final[int] = 80
"""Size of a VRF proof in bytes (Gamma || c || s)."""

VRF_OUTPUT_SIZE: Final[int] = 64
"""Size of a VRF output (hash) in bytes — SHA-512 of the proof."""

VRF_PK_SIZE: Final[int] = 32
"""Size of a VRF public key in bytes (Ed25519 point)."""

VRF_SK_SIZE: Final[int] = 64
"""Size of a VRF secret key in bytes (Ed25519 scalar + public key)."""

# The maximum value of a 256-bit unsigned integer, used as the denominator
# when converting a Praos leader value to a rational number in [0, 1).
# Praos derives a 32-byte leader hash from the VRF output via
# blake2b_256("L" || vrf_output), so the range is 2^256, not 2^512.
# Haskell ref: vrfLeaderValue in Praos/VRF.hs
_2_POW_256: Final[int] = 2**256

# ---------------------------------------------------------------------------
# Native VRF bindings via pybind11 (optional; loaded on first use)
# ---------------------------------------------------------------------------


@functools.cache
def _native():
    """The ``_vrf_native`` extension module, or ``None`` if it is not built.

    Loaded lazily so that importing this contract module runs only standard
    library code (rework plan §2.1 layering rule).
    """
    try:
        from vibe.cardano.crypto import _vrf_native
    except ImportError:
        logger.debug(
            "_vrf_native extension not available — VRF operations "
            "will raise NotImplementedError. Build with CMake to enable."
        )
        return None
    logger.info("Native VRF extension loaded", extra={"event": "vrf.native_loaded"})
    return _vrf_native


def __getattr__(name: str):
    """Module attribute ``HAS_VRF_NATIVE``: True if the extension is available."""
    if name == "HAS_VRF_NATIVE":
        return _native() is not None
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


@dataclass(frozen=True, slots=True)
class CertifiedVRF:
    """A VRF output together with the proof that certifies it.

    Haskell: ``data CertifiedVRF v a = CertifiedVRF {certifiedOutput, certifiedProof}``
    (vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/VRF/Class.hs:314-318);
    on the wire a 2-element list ``[output, proof]`` (Class.hs:328-332).

    Attributes:
        output: The 64-byte VRF output (``OutputVRF PraosVRF``).
        proof: The 80-byte proof (``CertVRF PraosVRF``).
    """

    output: bytes
    proof: bytes


def vrf_output_to_nat(output: bytes) -> int:
    """The VRF output read as a big-endian natural number.

    Haskell: ``Cardano.Crypto.VRF.Class.getOutputVRFNatural`` (Class.hs:270-271).
    """
    raise NotImplementedError("m7.1.2 dsign-libsodium")


def hash_vrf_vkey(vk: bytes) -> bytes:
    """Blake2b-256 of the raw 32-byte VRF verification key (a pool's ``VRFVerKeyHash``).

    Haskell: ``Cardano.Crypto.VRF.Class.hashVerKeyVRF = hashWith rawEncodeFixedSized``
    (Class.hs:131-132), at ``Blake2b_256`` as used by ``Cardano.Protocol.Crypto.hashVerKeyVRF``
    (vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Crypto.hs:26-27).
    """
    raise NotImplementedError("m7.1.2 dsign-libsodium")


# ---------------------------------------------------------------------------
# VRF operations
# ---------------------------------------------------------------------------


def vrf_keypair() -> tuple[bytes, bytes]:
    """Generate a VRF keypair.

    Returns a tuple ``(public_key, secret_key)`` where:
      - ``public_key`` is 32 bytes (Ed25519 point)
      - ``secret_key`` is 64 bytes (Ed25519 scalar + public key)

    Uses the ECVRF-ED25519-SHA512-Elligator2 (draft-03) construction
    from the IOG libsodium fork.

    Haskell: ``Cardano.Crypto.VRF.Praos.keypairFromSeed`` (vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:433-441) behind
    ``genKeyPairVRF`` (Praos.hs:563-568).

    Raises:
    ------
    NotImplementedError
        If the native VRF extension is not available.
    """
    native = _native()
    if native is None:
        raise NotImplementedError(
            "VRF keypair generation requires the _vrf_native extension. "
            "Build with CMake to enable native VRF support."
        )
    return native.vrf_keypair()


def vrf_prove(sk: bytes, alpha: bytes) -> bytes:
    """Generate a VRF proof for the given alpha string.

    Haskell: ``Cardano.Crypto.VRF.Praos.prove`` (vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:464-473), used by
    ``evalVRF`` (Praos.hs:551-555).

    Parameters
    ----------
    sk:
        VRF secret key (64 bytes).
    alpha:
        Input message / alpha string (arbitrary length). Typically
        the encoded slot number or epoch nonce.

    Returns:
    -------
    bytes
        The 80-byte VRF proof.

    Raises:
    ------
    NotImplementedError
        If the native VRF extension is not available.
    ValueError
        If ``sk`` has incorrect size.
    """
    native = _native()
    if native is None:
        raise NotImplementedError(
            "VRF prove requires the _vrf_native extension. "
            "Build with CMake to enable native VRF support."
        )

    if len(sk) != VRF_SK_SIZE:
        msg = f"VRF secret key must be {VRF_SK_SIZE} bytes, got {len(sk)}"
        raise ValueError(msg)

    return native.vrf_prove(sk, alpha)


def vrf_verify(pk: bytes, proof: bytes, alpha: bytes) -> bytes | None:
    """Verify a VRF proof and return the output hash, or None on failure.

    Haskell: ``Cardano.Crypto.VRF.Praos.verify`` (vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:502-512), used by
    ``verifyVRF`` (Praos.hs:557-558).

    Parameters
    ----------
    pk:
        VRF public key (32 bytes).
    proof:
        VRF proof (80 bytes).
    alpha:
        Input message (the VRF "alpha string" — typically the encoded
        slot number or nonce).

    Returns:
    -------
    bytes | None
        The 64-byte VRF output if verification succeeds, or ``None``
        if the proof is invalid.

    Raises:
    ------
    NotImplementedError
        If the native VRF extension is not available.
    ValueError
        If ``pk`` or ``proof`` have incorrect sizes.
    """
    native = _native()
    if native is None:
        raise NotImplementedError(
            "VRF verification requires the _vrf_native extension. "
            "Build with CMake to enable native VRF support."
        )

    if len(pk) != VRF_PK_SIZE:
        msg = f"VRF public key must be {VRF_PK_SIZE} bytes, got {len(pk)}"
        raise ValueError(msg)
    if len(proof) != VRF_PROOF_SIZE:
        msg = f"VRF proof must be {VRF_PROOF_SIZE} bytes, got {len(proof)}"
        raise ValueError(msg)

    try:
        return native.vrf_verify(pk, proof, alpha)
    except RuntimeError:
        # Verification failed — invalid proof. Return None per our API.
        return None


def vrf_proof_to_hash(proof: bytes) -> bytes:
    """Extract the 64-byte VRF output from a proof without verification.

    Haskell: ``Cardano.Crypto.VRF.Praos.outputFromProof`` (vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:514-522).

    This converts a valid VRF proof into its corresponding output hash.
    It does NOT verify the proof — the caller must ensure the proof has
    already been verified via ``vrf_verify``.

    Parameters
    ----------
    proof:
        VRF proof (80 bytes).

    Returns:
    -------
    bytes
        The 64-byte VRF output hash.

    Raises:
    ------
    NotImplementedError
        If the native VRF extension is not available.
    ValueError
        If ``proof`` has incorrect size or conversion fails.
    """
    native = _native()
    if native is None:
        raise NotImplementedError(
            "VRF proof_to_hash requires the _vrf_native extension. "
            "Build with CMake to enable native VRF support."
        )

    if len(proof) != VRF_PROOF_SIZE:
        msg = f"VRF proof must be {VRF_PROOF_SIZE} bytes, got {len(proof)}"
        raise ValueError(msg)

    return native.vrf_proof_to_hash(proof)


# ---------------------------------------------------------------------------
# Praos leader election math (pure Python — no native dependency)
# ---------------------------------------------------------------------------


def vrf_leader_value(vrf_output: bytes) -> bytes:
    """Derive the Praos leader value from a VRF output.

    Praos uses range extension via domain-separated hashing:
        leaderHash = blake2b_256("L" || vrf_output)

    The leader check then uses this 32-byte hash (interpreted as a
    natural number) divided by 2^256 as the lottery value.

    Haskell ref: ``Cardano.Protocol.Praos.VRF.vrfLeaderValue`` / ``hashVRF SVRFLeader``
        (vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/VRF.hs:97-118)
    """
    return hashlib.blake2b(b"L" + vrf_output, digest_size=32).digest()


def vrf_nonce_value(vrf_output: bytes) -> bytes:
    """Derive the Praos nonce contribution from a VRF output.

    Praos uses double hashing with an "N" domain separator:
        nonceHash = blake2b_256("N" || vrf_output)
        nonce     = blake2b_256(nonceHash)

    The input MUST be the raw 64-byte VRF output (``getOutputVRFBytes`` in
    Haskell). Accepting any other length silently produces a wrong hash
    input that diverges from the Haskell node for every block thereafter.

    Haskell ref: ``Cardano.Protocol.Praos.VRF.vrfNonceValue`` / ``hashVRF SVRFNonce``
        (vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Praos/VRF.hs:121-134)
    """
    if len(vrf_output) != 64:
        raise ValueError(
            f"vrf_nonce_value: expected 64-byte raw VRF output, got {len(vrf_output)} bytes"
        )
    inner = hashlib.blake2b(b"N" + vrf_output, digest_size=32).digest()
    return hashlib.blake2b(inner, digest_size=32).digest()


def certified_nat_max_check(
    vrf_output: bytes,
    sigma: float,
    f: float,
) -> bool:
    """Check whether a VRF output wins the Praos leader lottery.

    The Ouroboros Praos leader check derives a 32-byte leader value
    from the VRF output via domain-separated hashing, then checks:

        nat(blake2b_256("L" || vrf_output)) / 2^256 < 1 - (1 - f)^sigma

    where:
        - ``vrf_output`` is the 64-byte VRF output
        - ``sigma`` is the pool's relative stake (proportion of total
          active stake, in [0.0, 1.0])
        - ``f`` is the active slot coefficient (fraction of slots that
          should have blocks, typically 0.05 on mainnet)

    We use ``decimal.Decimal`` with 40 digits of precision for the
    threshold calculation to avoid floating-point rounding errors that
    could cause leader schedule disagreements with the Haskell node.

    Spec reference:
        Ouroboros Praos, Section 4, Definition 6 (slot leader election)

    Haskell reference:
        vrfLeaderValue in Ouroboros.Consensus.Protocol.Praos.VRF
        checkLeaderNatValue in Cardano.Protocol.TPraos.BHeader

    Parameters
    ----------
    vrf_output:
        The 64-byte VRF output hash.
    sigma:
        Relative stake of the pool (0.0 to 1.0 inclusive).
    f:
        Active slot coefficient (0.0 to 1.0 exclusive).

    Returns:
    -------
    bool
        True if the pool is elected as slot leader, False otherwise.

    Raises:
    ------
    ValueError
        If ``vrf_output`` is not 64 bytes, or ``sigma``/``f`` are
        out of range.
    """
    if len(vrf_output) != VRF_OUTPUT_SIZE:
        msg = f"VRF output must be {VRF_OUTPUT_SIZE} bytes, got {len(vrf_output)}"
        raise ValueError(msg)

    if not (0.0 <= sigma <= 1.0):
        msg = f"sigma must be in [0.0, 1.0], got {sigma}"
        raise ValueError(msg)

    if not (0.0 < f < 1.0):
        msg = f"f must be in (0.0, 1.0), got {f}"
        raise ValueError(msg)

    # Edge cases: sigma=0 => never elected, sigma=1 => always elected
    # (when f > 0, which we've already validated).
    if sigma == 0.0:
        return False

    # Praos leader value: blake2b_256("L" || vrf_output) as a 256-bit nat.
    # Haskell ref: vrfLeaderValue → hashVRF SVRFLeader → hash("L" <> out)
    leader_hash = vrf_leader_value(vrf_output)
    vrf_nat = int.from_bytes(leader_hash, byteorder="big")

    # Compute threshold q = 1 - (1 - f)^sigma using Decimal for precision.
    ctx = getcontext()
    old_prec = ctx.prec
    try:
        ctx.prec = 40

        d_sigma = Decimal(str(sigma))
        d_f = Decimal(str(f))

        # q = 1 - (1 - f)^sigma
        one = Decimal(1)
        complement = one - d_f  # (1 - f)
        if d_sigma == one:
            threshold = d_f
        elif d_sigma == Decimal(0):
            return False
        else:
            ln_complement = complement.ln()
            power = (ln_complement * d_sigma).exp()
            threshold = one - power

        # Compare: vrf_nat / 2^256 < threshold
        # Equivalently: vrf_nat < threshold * 2^256
        threshold_nat = int(threshold * Decimal(_2_POW_256))

        return vrf_nat < threshold_nat

    finally:
        ctx.prec = old_prec
