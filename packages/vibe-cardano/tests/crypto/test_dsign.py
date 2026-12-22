"""Ed25519 DSIGN against RFC 8032, cardano-base and libsodium verdicts.

``Cardano.Crypto.DSIGN.Ed25519`` (cardano-base) is a binding of libsodium:
``genKeyDSIGN`` is ``crypto_sign_ed25519_seed_keypair`` (Ed25519.hs:215-224),
``signDSIGN`` is ``crypto_sign_ed25519_detached`` (185-196) and ``verifyDSIGN``
is ``crypto_sign_ed25519_verify_detached`` (198-210). vibe calls the same
functions through PyNaCl's bundled libsodium, so every verdict must equal the
verdict of the libsodium commit cardano-node 11.2.4 pins (vendor/libsodium-iog);
``test_ed25519_differential.py`` checks that on a large corpus.

``fixtures/ed25519_edge_cases.json`` holds signatures crafted at the edges where
Ed25519 implementations disagree (non-canonical S, small-order R and A,
non-canonical point encodings, mixed-order keys). Their ``libsodium`` verdicts
were recorded by a C harness linked against libsodium built from the pinned
commit, calling ``crypto_sign_ed25519_verify_detached`` directly.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.crypto.dsign import (
    DSIGNSizeError,
    SigDSIGN,
    SignKeyDSIGN,
    VerKeyDSIGN,
    ed25519_derive_vk,
    ed25519_sign,
    ed25519_verify,
    gen_key_dsign,
    raw_deserialise_sig_dsign,
    raw_deserialise_sign_key_dsign,
    raw_deserialise_ver_key_dsign,
)

pytestmark = pytest.mark.golden

_FIXTURES = Path(__file__).parent / "fixtures"

# RFC 8032 section 7.1, TEST 1-3: (secret key = seed, public key, message, signature).
RFC8032 = [
    (
        "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60",
        "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a",
        "",
        "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e06522490155"
        "5fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b",
    ),
    (
        "4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb",
        "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c",
        "72",
        "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da"
        "085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00",
    ),
    (
        "c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7",
        "fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025",
        "af82",
        "6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac"
        "18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a",
    ),
]


def test_only_dsign_backend_is_pynacl() -> None:
    """``dsign`` goes through PyNaCl's bindings (tech decision B4)."""
    import nacl.bindings

    from vibe.cardano.crypto import dsign

    assert dsign._nacl() is nacl.bindings


@pytest.mark.parametrize(("sk", "pk", "msg", "sig"), RFC8032)
def test_rfc8032_vectors(sk: str, pk: str, msg: str, sig: str) -> None:
    """Key derivation, deterministic signing and verification match RFC 8032."""
    sign_key = gen_key_dsign(bytes.fromhex(sk))
    assert ed25519_derive_vk(sign_key) == bytes.fromhex(pk)
    assert ed25519_sign(sign_key, bytes.fromhex(msg)) == bytes.fromhex(sig)
    assert ed25519_verify(
        VerKeyDSIGN(bytes.fromhex(pk)), bytes.fromhex(msg), SigDSIGN(bytes.fromhex(sig))
    )


def test_regression_sign_key_33_nul_bytes() -> None:
    """cardano-base Test.Crypto.Regressions: sign-key decode of 33 NUL bytes is ``Nothing``."""
    assert raw_deserialise_sign_key_dsign(b"\x00" * 33) is None


@pytest.mark.parametrize("size", [0, 31, 33, 64])
def test_raw_deserialise_ver_key_size(size: int) -> None:
    """``rawDeserialiseVerKeyDSIGN`` accepts exactly 32 bytes (Ed25519.hs:321-327)."""
    assert raw_deserialise_ver_key_dsign(b"\x01" * size) is None
    assert raw_deserialise_ver_key_dsign(b"\x01" * 32) == b"\x01" * 32


@pytest.mark.parametrize("size", [0, 63, 65, 128])
def test_raw_deserialise_sig_size(size: int) -> None:
    """``rawDeserialiseSigDSIGN`` accepts exactly 64 bytes (Ed25519.hs:349-354)."""
    assert raw_deserialise_sig_dsign(b"\x01" * size) is None
    assert raw_deserialise_sig_dsign(b"\x01" * 64) == b"\x01" * 64


def test_raw_deserialise_sign_key_is_seed() -> None:
    """``rawDeserialiseSignKeyDSIGN`` of 32 bytes is ``genKeyDSIGN`` of that seed (Ed25519.hs:346)."""
    seed = bytes(range(32))
    assert raw_deserialise_sign_key_dsign(seed) == gen_key_dsign(seed)


def test_wrong_sizes_raise() -> None:
    """Callers that bypass decoding get a size error, never a libsodium read past the buffer."""
    sk = SignKeyDSIGN(b"\x07" * 32)
    vk = ed25519_derive_vk(sk)
    sig = ed25519_sign(sk, b"m")
    with pytest.raises(DSIGNSizeError):
        ed25519_verify(VerKeyDSIGN(vk[:31]), b"m", sig)
    with pytest.raises(DSIGNSizeError):
        ed25519_verify(vk, b"m", SigDSIGN(sig + b"\x00"))
    with pytest.raises(DSIGNSizeError):
        ed25519_sign(SignKeyDSIGN(b"\x07" * 31), b"m")
    with pytest.raises(DSIGNSizeError):
        ed25519_derive_vk(SignKeyDSIGN(b"\x07" * 33))


_EDGE = json.loads((_FIXTURES / "ed25519_edge_cases.json").read_text())


def test_edge_cases_recorded_against_pinned_libsodium() -> None:
    """The recorded verdicts come from the libsodium cardano-node 11.2.4 pins (1.0.18)."""
    assert _EDGE["libsodium"] == "1.0.18"


@pytest.mark.parametrize("case", _EDGE["cases"], ids=[c["name"] for c in _EDGE["cases"]])
def test_edge_case_verdict_equals_libsodium(case: dict[str, str]) -> None:
    """Each crafted signature gets exactly libsodium's verdict.

    Among them: S >= L, small-order R, order-8 and identity A, non-canonical
    encodings of the identity are all rejected; a mixed-order A (A + T8) with a
    cofactorless-consistent signature is accepted, because libsodium does no
    subgroup check on A.
    """
    accepted = ed25519_verify(
        VerKeyDSIGN(bytes.fromhex(case["vk"])),
        bytes.fromhex(case["msg"]),
        SigDSIGN(bytes.fromhex(case["sig"])),
    )
    assert accepted == (case["libsodium"] == "ACCEPT")
