"""PraosVRF (ECVRF-ED25519-SHA512-Elligator2, IETF draft 03) against Haskell vectors.

``fixtures/vrf_ver03/`` is a verbatim copy of cardano-base's
``cardano-crypto-praos/test_vectors/vrf_ver03_*`` (the vectors cardano-base's own
``Test.Crypto.VRF`` checks ``Cardano.Crypto.VRF.Praos`` against). The cardano-cli
VRF verification key tests ``hashVerKeyVRF``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.cardano.crypto.text_envelope import decode_vrf_verification_key, parse_text_envelope
from vibe.cardano.crypto.vrf import (
    hash_vrf_vkey,
    vrf_keypair_from_seed,
    vrf_output_to_nat,
    vrf_proof_to_hash,
    vrf_prove,
    vrf_verify,
)

pytestmark = pytest.mark.golden

_FIXTURES = Path(__file__).parent / "fixtures"
_VECTORS = sorted((_FIXTURES / "vrf_ver03").iterdir())


def _parse(path: Path) -> dict[str, bytes]:
    fields = dict(line.split(": ", 1) for line in path.read_text().splitlines() if line)
    assert fields["ver"] == "ietfdraft03" and fields["vrf"] == "PraosVRF"
    return {
        k: b"" if fields[k] == "empty" else bytes.fromhex(fields[k])
        for k in ("sk", "pk", "alpha", "pi", "beta")
    }


def test_extension_is_the_pinned_libsodium_vrf_only() -> None:
    """``_sodium`` links vendor/libsodium-iog (1.0.18) and binds only the Praos VRF."""
    from vibe.cardano.crypto import _sodium

    assert _sodium.SODIUM_VERSION == "1.0.18"
    public = {name for name in dir(_sodium) if not name.startswith("_")}
    assert {n for n in public if not n.isupper()} == {
        "vrf_keypair",
        "vrf_keypair_from_seed",
        "vrf_prove",
        "vrf_verify",
        "vrf_proof_to_hash",
    }


def test_all_vectors_present() -> None:
    assert len(_VECTORS) == 7


@pytest.mark.parametrize("path", _VECTORS, ids=[p.name for p in _VECTORS])
def test_vrf_ver03_vector(path: Path) -> None:
    """keypairFromSeed, prove, verify and proofToHash reproduce the vector."""
    v = _parse(path)
    pk, sk = vrf_keypair_from_seed(v["sk"])
    assert sk == v["sk"] + v["pk"]  # libsodium sk layout: seed || pk (Praos.hs:433-441)
    assert pk == v["pk"]
    assert vrf_prove(sk, v["alpha"]) == v["pi"]
    assert vrf_verify(pk, v["pi"], v["alpha"]) == v["beta"]
    assert vrf_proof_to_hash(v["pi"]) == v["beta"]


@pytest.mark.parametrize("path", _VECTORS[:2], ids=[p.name for p in _VECTORS[:2]])
def test_vrf_ver03_vector_rejections(path: Path) -> None:
    """A changed alpha, key or proof does not verify (``verifyVRF`` returns ``Nothing``)."""
    v = _parse(path)
    assert vrf_verify(v["pk"], v["pi"], v["alpha"] + b"\x00") is None
    tampered = bytearray(v["pi"])
    tampered[40] ^= 1
    assert vrf_verify(v["pk"], bytes(tampered), v["alpha"]) is None
    other = _parse(_VECTORS[-1])
    assert vrf_verify(other["pk"], v["pi"], v["alpha"]) is None


def test_output_to_nat_is_big_endian() -> None:
    """``getOutputVRFNatural`` is ``bytesToNatural``: big-endian (Class.hs:270-271)."""
    assert vrf_output_to_nat(b"\x01" + b"\x00" * 63) == 1 << 504
    assert vrf_output_to_nat(b"\x00" * 63 + b"\x01") == 1


def test_hash_vrf_vkey_matches_cardano_cli() -> None:
    """``hashVerKeyVRF`` equals ``cardano-cli node key-hash-VRF``."""
    cli = _FIXTURES / "cardano-cli"
    vk = decode_vrf_verification_key(parse_text_envelope((cli / "throwaway.vrf.vkey").read_text()))
    assert hash_vrf_vkey(vk).hex() == (cli / "throwaway.vrf.hash").read_text().strip()
