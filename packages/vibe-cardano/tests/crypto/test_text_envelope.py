"""Text-envelope decoders against files written by cardano-cli.

cardano-node refuses to start when a credential file has the wrong type or does
not decode (``readFileTextEnvelope``); the decoders must fail the same way and
never fabricate a key or a certificate (CRYPTO-15).
"""

from __future__ import annotations

import json
import re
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
    assert cert.ocert.n == 0
    assert cert.ocert.kes_period == 7
    assert cert.ocert.vk_hot == decode_kes_verification_key(_env("throwaway.kes.vkey"))
    assert verify_ocert_cold_sig(cold_vk, cert.ocert)


def test_second_opcert_increments_counter() -> None:
    cert = decode_operational_certificate(_env("throwaway2.opcert"))
    assert (cert.ocert.n, cert.ocert.kes_period) == (1, 9)
    assert verify_ocert_cold_sig(cert.cold_vk, cert.ocert)


def test_opcert_does_not_verify_for_other_kes_key() -> None:
    """The cold signature covers the KES vk: swapping in another key breaks it."""
    from dataclasses import replace

    cert = decode_operational_certificate(_env("throwaway.opcert"))
    other = decode_kes_verification_key(_env("other.kes.vkey"))
    assert other != cert.ocert.vk_hot
    assert not verify_ocert_cold_sig(cert.cold_vk, replace(cert.ocert, vk_hot=other))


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


# Edge cases whose verdicts were recorded by running the cardano-cli of the 11.2.4
# release on the same bytes (`latest stake-pool id --stake-pool-verification-key-file`
# for the cold vkey, the decode step of `latest query kes-period-info --op-cert-file`
# for the opcert). True = cardano-cli decoded the file.
_COLD_HEX = "5820071faa7b72e11bc239c9837c18f95914695ce70acbdcac6bfe2d09d51fa12f3f"


@pytest.mark.parametrize(
    ("envelope", "haskell_accepts"),
    [
        ({"type": "StakePoolVerificationKey_ed25519", "cborHex": _COLD_HEX}, False),
        (
            {"type": "StakePoolVerificationKey_ed25519", "description": 3, "cborHex": _COLD_HEX},
            False,
        ),
        (
            {
                "type": "StakePoolVerificationKey_ed25519",
                "description": "",
                "cborHex": _COLD_HEX,
                "x": 1,
            },
            True,
        ),
        (
            {
                "type": "StakePoolVerificationKey_ed25519",
                "description": "",
                "cborHex": _COLD_HEX.upper(),
            },
            True,
        ),
        (
            {
                "type": "StakePoolVerificationKey_ed25519",
                "description": "",
                "cborHex": "5820 " + _COLD_HEX[4:],
            },
            False,
        ),
        (
            {
                "type": "StakePoolVerificationKey_ed25519",
                "description": "",
                "cborHex": " " + _COLD_HEX,
            },
            False,
        ),
        (
            {
                "type": "StakePoolVerificationKey_ed25519",
                "description": "",
                "cborHex": _COLD_HEX[1:],
            },
            False,
        ),
        # non-minimal length head: cborg's decodeBytes accepts it
        (
            {
                "type": "StakePoolVerificationKey_ed25519",
                "description": "",
                "cborHex": "590020" + _COLD_HEX[4:],
            },
            True,
        ),
        # indefinite-length (chunked) byte string: decodeBytes rejects it
        (
            {
                "type": "StakePoolVerificationKey_ed25519",
                "description": "",
                "cborHex": "5f5810" + _COLD_HEX[4:36] + "5810" + _COLD_HEX[36:] + "ff",
            },
            False,
        ),
    ],
)
def test_envelope_edge_cases_match_cardano_cli(envelope: dict, haskell_accepts: bool) -> None:
    try:
        vk = decode_stake_pool_verification_key(parse_text_envelope(json.dumps(envelope)))
    except TextEnvelopeDecodeError:
        assert not haskell_accepts
    else:
        assert haskell_accepts
        assert vk == bytes.fromhex(_COLD_HEX[4:])


def _opcert_parts() -> tuple[str, str]:
    """The cardano-cli opcert's hex split into the four OCert fields and the cold vk."""
    h = _cbor_hex("throwaway.opcert")
    assert h[:4] == "8284" and h[-68:-64] == "5820"
    return h[4:-68], h[-68:]


@pytest.mark.parametrize(
    ("shape", "haskell_accepts"),
    [
        ("definite", True),
        ("indefinite_inner", True),  # decodeRecordNamed accepts 9f ... ff
        ("indefinite_inner_extra", False),  # "Excess terms in array"
        ("indefinite_inner_short", False),  # "expected bytes"
        ("indefinite_outer", False),  # decodeListLenOf 2: "expected list len"
    ],
)
def test_opcert_list_forms_match_cardano_cli(shape: str, haskell_accepts: bool) -> None:
    fields, cold = _opcert_parts()
    cbor_hex = {
        "definite": "8284" + fields + cold,
        "indefinite_inner": "829f" + fields + "ff" + cold,
        "indefinite_inner_extra": "829f" + fields + "00ff" + cold,
        "indefinite_inner_short": "829f" + fields[:72] + "ff" + cold,
        "indefinite_outer": "9f84" + fields + cold + "ff",
    }[shape]
    try:
        cert = decode_operational_certificate(_with_cbor("throwaway.opcert", cbor_hex))
    except TextEnvelopeDecodeError:
        assert not haskell_accepts
    else:
        assert haskell_accepts
        assert cert == decode_operational_certificate(_env("throwaway.opcert"))


# Indefinite-length (chunked) byte strings in an opcert: the KES vk and the cold
# signature inside the OCert, the cold vk outside it, and the indefinite outer list
# as a control. cardano-cli 11.2.4's verdicts are recorded in the fixture below; it
# rejects every one with "expected bytes" at the chunked string's head, which is
# cardano-ledger-binary's decodeBytes below version 12 (Decoder.hs:358-363).
_INDEF_VERDICTS_FILE = _CLI / "opcert-indefinite-bytes.verdicts.json"
_INDEF_VERDICTS = json.loads(_INDEF_VERDICTS_FILE.read_text())["cases"]
_CLI_DECODE_ERROR = re.compile(
    r'TextEnvelope decode error: (\w+) "([^"]*)" \(DeserialiseFailure (\d+) "([^"]*)"\)'
)


@pytest.mark.parametrize("case", _INDEF_VERDICTS, ids=lambda c: c["name"])
def test_opcert_indefinite_byte_strings_match_cardano_cli(case: dict) -> None:
    """Same verdict, ``DecoderError`` constructor, label, offset and message as cardano-cli."""
    env = _with_cbor("throwaway.opcert", case["cborHex"])
    if case["decoded"]:
        assert decode_operational_certificate(env) == decode_operational_certificate(
            _env("throwaway.opcert")
        )
        return
    with pytest.raises(TextEnvelopeDecodeError) as info:
        decode_operational_certificate(env)
    cause = info.value.__cause__
    assert type(cause).__name__ == case["error"]
    assert (cause.label, cause.offset, cause.message) == (
        case["label"],
        case["offset"],
        case["message"],
    )


def test_opcert_indefinite_verdicts_cover_each_byte_string() -> None:
    """The fixture holds the decoded control and every chunked byte string."""
    names = {c["name"] for c in _INDEF_VERDICTS}
    assert {
        "definite",
        "vk_hot_indef_2chunks",
        "sigma_indef_2chunks",
        "cold_vk_indef_2chunks",
        "outer_list_indef",
    } <= names
    assert [c["name"] for c in _INDEF_VERDICTS if c["decoded"]] == ["definite"]


@pytest.mark.oracle
def test_opcert_indefinite_verdicts_rerun_on_cardano_cli(tmp_path: Path) -> None:
    """Re-run cardano-cli 11.2.4 (the pinned toolbox image) on the fixture's opcerts.

    ``query kes-period-info`` reads the opcert with ``readFileTextEnvelope`` before
    it connects, so a file that decodes fails afterwards on the absent socket.
    """
    from vibe.tools.oracle.toolbox import IMAGE_ENV, DockerOracleToolbox, _Mounts

    toolbox = DockerOracleToolbox()
    if not toolbox.available():
        pytest.skip(
            f"Haskell oracle image {toolbox.image!r} not available (set {IMAGE_ENV}; "
            "docker load infra/haskell-oracle)"
        )
    if not toolbox.is_pinned():
        pytest.skip(f"Haskell oracle image {toolbox.image!r} is not a pinned build")
    template = json.loads((_CLI / "throwaway.opcert").read_text())
    for case in _INDEF_VERDICTS:
        path = tmp_path / f"{case['name']}.opcert"
        path.write_text(json.dumps({**template, "cborHex": case["cborHex"]}))
        mounts = _Mounts()
        r = toolbox.run(
            "cardano-cli",
            "latest",
            "query",
            "kes-period-info",
            "--testnet-magic",
            "2",
            "--socket-path",
            "/nonexistent/absent.socket",
            "--op-cert-file",
            mounts.file(path),
            mounts=mounts,
            check=False,
        )
        out = r.stdout + r.stderr
        assert r.returncode != 0, out
        found = _CLI_DECODE_ERROR.search(out)
        if case["decoded"]:
            assert found is None and "Network.Socket.connect" in out, out
        else:
            assert found is not None, out
            assert found.groups() == (
                case["error"],
                case["label"],
                str(case["offset"]),
                case["message"],
            )


# The payloads go through the shared decoder (vibe.cardano.binary), which has cborg's
# acceptance rules: heads of any width are accepted (cborg's decodeWord64,
# decodeListLenOf and decodeBytes are not the *Canonical variants), and leftover
# bytes after the value are DecoderErrorLeftover (decodeFull').


def _non_canonical_opcert_hex() -> str:
    """The cardano-cli opcert with every head widened: list lengths, ints, byte strings."""
    fields, cold = _opcert_parts()
    vk_hot, rest = fields[:68], fields[68:]
    assert vk_hot[:4] == "5820" and rest[:4] == "0007" and rest[4:8] == "5840"
    sigma = rest[8:]
    return (
        "9802"  # list(2), one-byte length head
        + "9a00000004"  # list(4), four-byte length head
        + "590020"
        + vk_hot[4:]
        + "1b0000000000000000"  # n = 0, eight-byte head
        + "190007"  # c_0 = 7, two-byte head
        + "590040"
        + sigma
        + "5a00000020"
        + cold[4:]
    )


def test_non_canonical_heads_decode_as_the_shared_decoder_does() -> None:
    from vibe.cardano.binary.decoding import ERA_PROT_VER_LOW, decode_full_decoder

    cbor_hex = _non_canonical_opcert_hex()
    cert = decode_operational_certificate(_with_cbor("throwaway.opcert", cbor_hex))
    assert cert == decode_operational_certificate(_env("throwaway.opcert"))

    def fields(d):  # noqa: ANN001, ANN202
        d.decode_list_len_of(2)
        assert d.decode_list_len_or_indef() == 4
        return (
            d.decode_bytes(),
            d.decode_word64(),
            d.decode_word(),
            d.decode_bytes(),
            d.decode_bytes(),
        )

    raw = decode_full_decoder(ERA_PROT_VER_LOW["Shelley"], "t", fields, bytes.fromhex(cbor_hex))
    assert raw == (
        cert.ocert.vk_hot,
        cert.ocert.n,
        cert.ocert.kes_period,
        cert.ocert.sigma,
        cert.cold_vk,
    )


@pytest.mark.parametrize(
    ("decoder", "name"),
    [
        (decode_operational_certificate, "throwaway.opcert"),
        (decode_stake_pool_verification_key, "cold.vkey"),
        (decode_kes_verification_key, "throwaway.kes.vkey"),
        (decode_kes_signing_key, "throwaway.kes.skey"),
        (decode_vrf_verification_key, "throwaway.vrf.vkey"),
    ],
)
def test_trailing_bytes_are_leftover_as_in_the_shared_decoder(decoder, name: str) -> None:  # noqa: ANN001
    """``decodeFull'`` rejects leftover input with ``DecoderErrorLeftover``, even after
    a value that decoded completely; a non-canonical value followed by junk too.
    """
    from vibe.cardano.binary.decoding import DecoderErrorLeftover

    for cbor_hex in (_cbor_hex(name) + "00", _cbor_hex(name) + "f6ff"):
        with pytest.raises(TextEnvelopeDecodeError) as info:
            decoder(_with_cbor(name, cbor_hex))
        assert isinstance(info.value.__cause__, DecoderErrorLeftover)
        assert info.value.__cause__.leftover == bytes.fromhex(cbor_hex[len(_cbor_hex(name)) :])
    with pytest.raises(TextEnvelopeDecodeError) as info:
        decode_operational_certificate(
            _with_cbor("throwaway.opcert", _non_canonical_opcert_hex() + "00")
        )
    assert isinstance(info.value.__cause__, DecoderErrorLeftover)
