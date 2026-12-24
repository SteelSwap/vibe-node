"""Sum6KES against a key written by cardano-cli (``node key-gen-KES``).

A round trip through our own ``kes_keygen_from_seed`` would agree with itself
whatever the seed expansion or byte layout is. These tests load a Haskell-written
key instead, so they fail if the layout (Sum.hs:277-311), the seed expansion
(``expandHashWith``, Libsodium/Hash.hs:43-66) or the evolution (``updateKESWith``,
Sum.hs:223-241) diverges from cardano-base.

Haskell-produced KES signatures (real preview headers) are verified in
``tests/protocol/praos/test_header_preview.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vibe.cardano.crypto.kes import (
    CARDANO_KES_DEPTH,
    kes_derive_vk,
    kes_sig_size,
    kes_sign,
    kes_update,
    kes_verify,
)
from vibe.cardano.crypto.kes_serialization import (
    deserialize_kes_sk,
    kes_sk_serialized_size,
    serialize_kes_sk,
)
from vibe.cardano.crypto.text_envelope import (
    decode_kes_signing_key,
    decode_kes_verification_key,
    parse_text_envelope,
)

pytestmark = pytest.mark.golden

_CLI = Path(__file__).parent / "fixtures" / "cardano-cli"


def _skey_bytes() -> bytes:
    """The raw 608-byte ``rawSerialiseSignKeyKES`` from the cardano-cli file."""
    cbor = parse_text_envelope((_CLI / "throwaway.kes.skey").read_text()).cbor
    assert cbor[:3] == b"\x59\x02\x60"  # bytes(608)
    return cbor[3:]


def _root_vk() -> bytes:
    return decode_kes_verification_key(
        parse_text_envelope((_CLI / "throwaway.kes.vkey").read_text())
    )


def test_haskell_sizes() -> None:
    """``SizeSignKeyKES`` and ``SizeSigKES`` for Sum6KES (Sum.hs:204-208, 163-170)."""
    assert kes_sk_serialized_size(CARDANO_KES_DEPTH) == 608
    assert len(_skey_bytes()) == 608
    assert kes_sig_size(CARDANO_KES_DEPTH) == 448


def test_derived_vk_matches_cardano_cli() -> None:
    """``deriveVerKeyKES`` of the decoded sign key is the vk cardano-cli wrote."""
    sk = decode_kes_signing_key(parse_text_envelope((_CLI / "throwaway.kes.skey").read_text()))
    assert kes_derive_vk(sk) == _root_vk()


def test_serialization_is_byte_identical() -> None:
    """``rawSerialiseSignKeyKES . rawDeserialiseSignKeyKES`` is the identity on cardano-cli bytes."""
    raw = _skey_bytes()
    assert serialize_kes_sk(deserialize_kes_sk(raw, CARDANO_KES_DEPTH)) == raw


@pytest.mark.parametrize("size", [0, 607, 609, 640])
def test_wrong_size_sign_key_rejected(size: int) -> None:
    """``rawDeserialiseSignKeyKES`` fails on any other length."""
    with pytest.raises(ValueError):
        deserialize_kes_sk(b"\x00" * size, CARDANO_KES_DEPTH)


def test_sign_verify_every_period_with_evolution() -> None:
    """Evolve the cardano-cli key through all 64 periods, signing at each one.

    Each signature verifies under the cardano-cli root vk at its own period and
    at no neighbouring period, and the key is exhausted after period 63
    (``updateKES`` returns ``Nothing``).
    """
    root_vk = _root_vk()
    sk = deserialize_kes_sk(_skey_bytes(), CARDANO_KES_DEPTH)
    msg = b"vibe-node KES conformance test message"
    for period in range(1 << CARDANO_KES_DEPTH):
        sig = kes_sign(sk, period, msg)
        assert len(sig) == 448
        assert kes_verify(root_vk, CARDANO_KES_DEPTH, period, sig, msg), period
        for other in (period - 1, period + 1):
            if 0 <= other < 64:
                assert not kes_verify(root_vk, CARDANO_KES_DEPTH, other, sig, msg)
        evolved = kes_update(sk, period)
        if period == 63:
            assert evolved is None
        else:
            assert evolved is not None
            assert kes_derive_vk(evolved) == root_vk
            sk = evolved


def test_evolved_key_cannot_sign_past_period() -> None:
    """Forward security: after evolving to period 33 the key cannot sign period 32 or 0."""
    sk = deserialize_kes_sk(_skey_bytes(), CARDANO_KES_DEPTH)
    for p in range(33):
        nxt = kes_update(sk, p)
        assert nxt is not None
        sk = nxt
    for past in (0, 31, 32):
        with pytest.raises(ValueError):
            kes_sign(sk, past, b"m")
