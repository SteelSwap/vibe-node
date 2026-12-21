"""Text-envelope decoders against files written by cardano-cli.

cardano-node refuses to start when a credential file has the wrong type or does
not decode (``readFileTextEnvelope``); the decoders must fail the same way and
never fabricate a key or a certificate (CRYPTO-15).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.crypto.kes import kes_derive_vk
from vibe.cardano.crypto.ocert import verify_ocert_cold_sig
from vibe.cardano.crypto.text_envelope import (
    TextEnvelope,
    TextEnvelopeDecodeError,
    TextEnvelopeTypeError,
    decode_kes_signing_key,
    decode_kes_verification_key,
    decode_operational_certificate,
    decode_stake_pool_verification_key,
    decode_vrf_signing_key,
    decode_vrf_verification_key,
    parse_text_envelope,
)

pytestmark = pytest.mark.golden

_CLI = Path(__file__).parent / "fixtures" / "cardano-cli"


def _env(name: str) -> TextEnvelope:
    return parse_text_envelope((_CLI / name).read_text())


def test_opcert_decodes_and_cold_signature_verifies() -> None:
    """``issue-op-cert`` output: fields as issued, signed by the cold key, for the KES key."""
    cert = decode_operational_certificate(_env("throwaway.opcert"))
    cold_vk = decode_stake_pool_verification_key(_env("cold.vkey"))
    assert cert.cold_vk == cold_vk
    assert cert.ocert.cert_count == 0
    assert cert.ocert.kes_period_start == 7
    assert cert.ocert.kes_vk == decode_kes_verification_key(_env("throwaway.kes.vkey"))
    assert verify_ocert_cold_sig(cold_vk, cert.ocert)


def test_second_opcert_increments_counter() -> None:
    cert = decode_operational_certificate(_env("throwaway2.opcert"))
    assert (cert.ocert.cert_count, cert.ocert.kes_period_start) == (1, 9)
    assert verify_ocert_cold_sig(cert.cold_vk, cert.ocert)


def test_opcert_does_not_verify_for_other_kes_key() -> None:
    """The cold signature covers the KES vk: swapping in another key breaks it."""
    from dataclasses import replace

    cert = decode_operational_certificate(_env("throwaway.opcert"))
    other = decode_kes_verification_key(_env("other.kes.vkey"))
    assert other != cert.ocert.kes_vk
    assert not verify_ocert_cold_sig(cert.cold_vk, replace(cert.ocert, kes_vk=other))


def test_kes_signing_key_matches_its_vkey() -> None:
    sk = decode_kes_signing_key(_env("throwaway.kes.skey"))
    assert kes_derive_vk(sk) == decode_kes_verification_key(_env("throwaway.kes.vkey"))


# cardano-base vrf_ver03_standard_10: seed and pk. A cardano-cli VRF sign key file is
# {"type": "VrfSigningKey_PraosVRF", "cborHex": bytes(64) = seed || pk}.
_VRF_SEED = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
_VRF_PK = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
_VRF_SKEY = json.dumps(
    {
        "type": "VrfSigningKey_PraosVRF",
        "description": "VRF Signing Key",
        "cborHex": "5840" + _VRF_SEED + _VRF_PK,
    }
)


def test_vrf_keys_decode() -> None:
    sk = decode_vrf_signing_key(parse_text_envelope(_VRF_SKEY))
    assert sk == bytes.fromhex(_VRF_SEED + _VRF_PK)
    assert len(decode_vrf_verification_key(_env("throwaway.vrf.vkey"))) == 32
    short = json.dumps({"type": "VrfSigningKey_PraosVRF", "cborHex": "5820" + _VRF_SEED})
    with pytest.raises(TextEnvelopeDecodeError):  # 32 bytes, not 64
        decode_vrf_signing_key(parse_text_envelope(short))


@pytest.mark.parametrize(
    ("decoder", "name"),
    [
        (decode_kes_signing_key, "throwaway.kes.vkey"),
        (decode_kes_verification_key, "throwaway.vrf.vkey"),
        (decode_vrf_signing_key, "throwaway.kes.skey"),
        (decode_vrf_verification_key, "cold.vkey"),
        (decode_stake_pool_verification_key, "throwaway.kes.vkey"),
        (decode_operational_certificate, "cold.vkey"),
    ],
)
def test_wrong_file_type_is_an_error(decoder, name: str) -> None:  # noqa: ANN001
    """A file of another type is ``TextEnvelopeTypeError``, never a reinterpretation."""
    with pytest.raises(TextEnvelopeTypeError):
        decoder(_env(name))


def _with_cbor(name: str, cbor_hex: str) -> TextEnvelope:
    obj = json.loads((_CLI / name).read_text())
    obj["cborHex"] = cbor_hex
    return parse_text_envelope(json.dumps(obj))


def _cbor_hex(name: str) -> str:
    return json.loads((_CLI / name).read_text())["cborHex"]


@pytest.mark.parametrize(
    ("decoder", "name", "mutate"),
    [
        (decode_kes_signing_key, "throwaway.kes.skey", lambda h: h[:-2]),  # truncated
        (decode_kes_signing_key, "throwaway.kes.skey", lambda h: "5902610" + h[5:] + "00"),
        (decode_kes_verification_key, "throwaway.kes.vkey", lambda h: h + "00"),  # trailing
        (decode_stake_pool_verification_key, "cold.vkey", lambda h: "5f" + h[4:] + "ff"),  # indef
        (decode_operational_certificate, "throwaway.opcert", lambda h: h[:-66]),  # no cold vk
        (decode_operational_certificate, "throwaway.opcert", lambda h: "83" + h[2:] + "00"),
        (decode_operational_certificate, "throwaway.opcert", lambda h: "8285" + h[4:]),
        (decode_operational_certificate, "throwaway.opcert", lambda h: h + "00"),
    ],
)
def test_malformed_cbor_is_an_error(decoder, name: str, mutate) -> None:  # noqa: ANN001
    with pytest.raises(TextEnvelopeDecodeError):
        decoder(_with_cbor(name, mutate(_cbor_hex(name))))


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        '{"type": "VrfVerificationKey_PraosVRF"}',
        '{"type": 1, "cborHex": "00"}',
        '{"type": "VrfVerificationKey_PraosVRF", "cborHex": "zz"}',
        '{"type": "VrfVerificationKey_PraosVRF", "description": 3, "cborHex": "00"}',
    ],
)
def test_malformed_envelope_is_an_error(text: str) -> None:
    with pytest.raises(TextEnvelopeDecodeError):
        parse_text_envelope(text)
