"""VRF (Verifiable Random Function) for Ouroboros Praos leader election.

Cardano uses ECVRF-ED25519-SHA512-Elligator2 (draft-irtf-cfrg-vrf-03)
for slot leader election. The cryptographic operations are provided by
the IOG fork of libsodium which adds ``crypto_vrf_*`` functions.

This module provides:

1. **Pure Python leader check math** — the ``certified_nat_max_check``
   function implements the Praos leader eligibility formula using
   ``decimal.Decimal`` for exact arithmetic. This is what consensus needs.

2. **Native VRF operations** — ``vrf_verify``, ``vrf_prove``,
   ``vrf_proof_to_hash`` and the key generators call the mandatory ``_sodium``
   extension, built from vendor/libsodium-iog at the commit cardano-node
   11.2.4 pins (input-output-hk/libsodium @ dbb48cce), through the same
   ``crypto_vrf_ietfdraft03_*`` symbols Haskell imports (Praos.hs:172-199).
   There is no fallback: a missing extension is an ``ImportError``.

Spec references:
    - Ouroboros Praos paper, Section 4 (leader election)
    - Cardano Shelley formal spec, Section 16.1 (VRF verification)
    - draft-irtf-cfrg-vrf-03 (ECVRF construction)
    - Haskell: Cardano.Protocol.TPraos.Rules.Overlay (certifiedVRF)

M7 contract (rework plan §2.2, S1 row): this module is the VRF contract,
mirroring ``Cardano.Crypto.VRF.Class``
(vendor/cardano-base/cardano-crypto-class/src/Cardano/Crypto/VRF/Class.hs) for
``PraosVRF`` (vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs).
It imports only the standard library at import time; the mandatory native
extension is loaded on first use. Consensus m7.3.6 deletes
``certified_nat_max_check``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from decimal import Decimal, getcontext
from types import ModuleType
from typing import Any, Final

__haskell_api__ = "Cardano.Crypto.VRF.Class"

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

VRF_SEED_SIZE: Final[int] = 32
"""Size of a VRF seed in bytes (``SeedSizeVRF PraosVRF`` = ``crypto_vrf_seedbytes``)."""

# The maximum value of a 256-bit unsigned integer, used as the denominator
# when converting a Praos leader value to a rational number in [0, 1).
# Praos derives a 32-byte leader hash from the VRF output via
# blake2b_256("L" || vrf_output), so the range is 2^256, not 2^512.
# Haskell ref: vrfLeaderValue in Praos/VRF.hs
_2_POW_256: Final[int] = 2**256

# ---------------------------------------------------------------------------
# Native VRF bindings (the mandatory _sodium extension; loaded on first use)
# ---------------------------------------------------------------------------

_lib: ModuleType | None = None


def _native() -> ModuleType:
    """The mandatory ``_sodium`` extension.

    Loaded lazily so that importing this contract module runs only standard
    library code (rework plan §2.1 layering rule). A missing extension raises
    ``ImportError``: there is no fallback.
    """
    global _lib
    if _lib is None:
        try:
            from vibe.cardano.crypto import _sodium as lib
        except ImportError as exc:  # pragma: no cover - CI fails unless it is built
            raise ImportError(
                "vibe.cardano.crypto._sodium (the Praos VRF extension) is not built, and "
                "there is no fallback. Run `git submodule update --init vendor/libsodium-iog "
                "&& ./scripts/build-sodium.sh` (needs a C/C++ compiler and make)."
            ) from exc
        _lib = lib
    return _lib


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

    def enc_cbor(self, e: Any) -> None:
        """``[output, proof]``: ``encodeListLen 2 <> encCBOR output <> encodeFixedSized proof``.

        Haskell: ``EncCBOR (CertifiedVRF v a)``
        (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Encoding/EncCBOR.hs:408-412).
        """
        e.encode_list_len(2)
        e.encode_bytes(self.output)
        e.encode_bytes(self.proof)

    @classmethod
    def decode(cls, d: Any) -> CertifiedVRF:
        """Decode ``[output, proof]`` with the ledger's version-gated rules.

        Below version 12 the list must be definite of length 2 (``enforceSize``)
        and the output may have any length; from version 12 the list may be
        indefinite (``decodeRecordNamed``) and the output must be
        ``sizeOutputVRF`` = 64 bytes. The proof is always ``decodeFixedSized``
        (80 bytes).

        Haskell: ``DecCBOR (CertifiedVRF v a)`` and ``DecCBOR (OutputVRF v)``
        (vendor/cardano-ledger/libs/cardano-ledger-binary/src/Cardano/Ledger/Binary/Decoding/DecCBOR.hs:627-652).
        """
        from vibe.cardano.binary.decoder import decode_record_named, enforce_size

        def output() -> bytes:
            out = d.decode_bytes()
            if d.version >= 12 and len(out) != VRF_OUTPUT_SIZE:
                d.fail(
                    f"OutputVRF is expected to be {VRF_OUTPUT_SIZE} bytes, but received {len(out)}"
                )
            return out

        if d.version >= 12:
            return decode_record_named(
                d,
                "CertifiedVRF",
                lambda _: 2,
                lambda _d: cls(output(), d.decode_fixed_sized(VRF_PROOF_SIZE)),
            )
        enforce_size(d, "CertifiedVRF", 2)
        return cls(output(), d.decode_fixed_sized(VRF_PROOF_SIZE))


def vrf_output_to_nat(output: bytes) -> int:
    """The VRF output read as a big-endian natural number.

    Haskell: ``Cardano.Crypto.VRF.Class.getOutputVRFNatural`` (Class.hs:270-271).
    """
    return int.from_bytes(output, "big")


def hash_vrf_vkey(vk: bytes) -> bytes:
    """Blake2b-256 of the raw 32-byte VRF verification key (a pool's ``VRFVerKeyHash``).

    Haskell: ``Cardano.Crypto.VRF.Class.hashVerKeyVRF = hashWith rawEncodeFixedSized``
    (Class.hs:131-132), at ``Blake2b_256`` as used by ``Cardano.Protocol.Crypto.hashVerKeyVRF``
    (vendor/cardano-ledger-protocol/libs/cardano-protocol/src/Cardano/Protocol/Crypto.hs:26-27).

    Raises:
        ValueError: if ``vk`` is not 32 bytes.
    """
    if len(vk) != VRF_PK_SIZE:
        raise ValueError(f"VRF verification key must be {VRF_PK_SIZE} bytes, got {len(vk)}")
    return hashlib.blake2b(bytes(vk), digest_size=32).digest()


# ---------------------------------------------------------------------------
# VRF operations
# ---------------------------------------------------------------------------


def vrf_keypair_from_seed(seed: bytes) -> tuple[bytes, bytes]:
    """Derive a VRF keypair ``(public_key 32, secret_key 64)`` from a 32-byte seed.

    Haskell: ``Cardano.Crypto.VRF.Praos.keypairFromSeed``
    (vendor/cardano-base/cardano-crypto-praos/src/Cardano/Crypto/VRF/Praos.hs:433-441),
    ``crypto_vrf_ietfdraft03_keypair_from_seed``; the secret key is ``seed || pk``.

    Raises:
        ValueError: if ``seed`` is not 32 bytes.
    """
    return _native().vrf_keypair_from_seed(bytes(seed))


def vrf_keypair() -> tuple[bytes, bytes]:
    """Generate a VRF keypair ``(public_key 32, secret_key 64)`` from a random seed.

    Haskell: ``genKeyPairVRF`` (Praos.hs:563-568) over ``keypairFromSeed`` (Praos.hs:433-441).
    """
    return _native().vrf_keypair()


def vrf_prove(sk: bytes, alpha: bytes) -> bytes:
    """Generate the 80-byte VRF proof of ``alpha`` under the 64-byte secret key ``sk``.

    Haskell: ``Cardano.Crypto.VRF.Praos.prove`` (Praos.hs:464-473), used by ``evalVRF``
    (Praos.hs:551-555).

    Raises:
        ValueError: if ``sk`` is not 64 bytes.
    """
    if len(sk) != VRF_SK_SIZE:
        raise ValueError(f"VRF secret key must be {VRF_SK_SIZE} bytes, got {len(sk)}")
    return _native().vrf_prove(bytes(sk), bytes(alpha))


def vrf_verify(pk: bytes, proof: bytes, alpha: bytes) -> bytes | None:
    """Verify a VRF proof; return the 64-byte output, or ``None`` if it does not verify.

    Haskell: ``Cardano.Crypto.VRF.Praos.verify`` (Praos.hs:502-512), used by ``verifyVRF``
    (Praos.hs:557-558), which returns ``Nothing`` on failure.

    Raises:
        ValueError: if ``pk`` is not 32 bytes or ``proof`` is not 80 bytes (Haskell's
            fixed-size types make these unrepresentable).
    """
    if len(pk) != VRF_PK_SIZE:
        raise ValueError(f"VRF public key must be {VRF_PK_SIZE} bytes, got {len(pk)}")
    if len(proof) != VRF_PROOF_SIZE:
        raise ValueError(f"VRF proof must be {VRF_PROOF_SIZE} bytes, got {len(proof)}")
    return _native().vrf_verify(bytes(pk), bytes(proof), bytes(alpha))


def vrf_proof_to_hash(proof: bytes) -> bytes:
    """The 64-byte VRF output of a proof, without verifying it.

    Haskell: ``Cardano.Crypto.VRF.Praos.outputFromProof`` (Praos.hs:514-522). Callers must
    have verified the proof with ``vrf_verify`` first.

    Raises:
        ValueError: if ``proof`` is not 80 bytes, or does not decode (``outputFromProof``
            returns ``Nothing``).
    """
    if len(proof) != VRF_PROOF_SIZE:
        raise ValueError(f"VRF proof must be {VRF_PROOF_SIZE} bytes, got {len(proof)}")
    output = _native().vrf_proof_to_hash(bytes(proof))
    if output is None:
        raise ValueError("VRF proof does not decode (outputFromProof returned Nothing)")
    return output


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
