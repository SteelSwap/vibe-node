"""``read_leader_credentials``: the ``--shelley-*`` credential files, no fabrication.

Haskell: ``readLeaderCredentials`` and friends (vendor/cardano-node/cardano-node/
src/Cardano/Node/Protocol/Shelley.hs:157-288). The opcert and KES key are files
cardano-cli wrote (packages/vibe-cardano/tests/crypto/fixtures/cardano-cli). No
VRF signing key is committed, so the tests write a VRF sign-key envelope of the
right size; it is only decoded here, never used to prove anything.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_derive_vk, kes_keygen
from vibe.cardano.crypto.kes_serialization import serialize_kes_sk
from vibe.cardano.node.config import PoolKeys
from vibe.cardano.node.configuration import (
    KESAgentSocketPath,
    KESKeyFilePath,
    ProtocolFilepaths,
)
from vibe.cardano.node.protocol import byron
from vibe.cardano.node.protocol._credentials import KESAgentNotSupported
from vibe.cardano.node.protocol.shelley import (
    EnvelopeParseError,
    FileError,
    KESKeyNotSpecified,
    MismatchedKesKey,
    OCertNotSpecified,
    VRFKeyNotSpecified,
    read_leader_credentials,
)

FIXTURES = Path(__file__).resolve().parents[1] / "crypto/fixtures/cardano-cli"
KES_SKEY = FIXTURES / "throwaway.kes.skey"
OPCERT = FIXTURES / "throwaway.opcert"
COLD_VKEY = FIXTURES / "cold.vkey"


def _envelope(path: Path, type_: str, cbor: bytes) -> str:
    path.write_text(json.dumps({"type": type_, "description": "", "cborHex": cbor.hex()}))
    return str(path)


@pytest.fixture
def vrf_skey(tmp_path: Path) -> str:
    sk = os.urandom(32) + os.urandom(32)
    return _envelope(tmp_path / "vrf.skey", "VrfSigningKey_PraosVRF", b"\x58\x40" + sk)


def _files(
    cert: str | None = None,
    vrf: str | None = None,
    kes: KESKeyFilePath | KESAgentSocketPath | None = None,
    bulk: str | None = None,
    byron_cert: str | None = None,
    byron_key: str | None = None,
) -> ProtocolFilepaths:
    return ProtocolFilepaths(byron_cert, byron_key, kes, vrf, cert, bulk)


def test_no_files_no_credentials() -> None:
    assert read_leader_credentials(None) == []
    assert read_leader_credentials(_files()) == []


def test_reads_cardano_cli_files(vrf_skey: str) -> None:
    creds = read_leader_credentials(_files(str(OPCERT), vrf_skey, KESKeyFilePath(str(KES_SKEY))))
    assert len(creds) == 1
    cred = creds[0]
    assert cred.label == "Shelley"
    cbl = cred.can_be_leader
    cold_vk = bytes.fromhex(json.loads(COLD_VKEY.read_text())["cborHex"])[2:]
    assert bytes(cbl.praos_can_be_leader_cold_ver_key) == cold_vk
    source = cbl.praos_can_be_leader_credentials_source
    assert source.ocert.kes_period == 7
    assert source.ocert.n == 0
    assert source.ocert.vk_hot == kes_derive_vk(source.sign_key)
    keys = PoolKeys.from_leader_credentials(cred)
    assert keys.cold_vk == cold_vk
    assert keys.ocert.kes_period_start == 7
    assert keys.vrf_vk == keys.vrf_sk[32:]


@pytest.mark.parametrize(
    ("given", "error", "flag"),
    [
        ({"vrf": True, "kes": True}, OCertNotSpecified, "shelley-operational-certificate"),
        ({"cert": True, "kes": True}, VRFKeyNotSpecified, "shelley-vrf-key"),
        ({"cert": True, "vrf": True}, KESKeyNotSpecified, "shelley-kes-key"),
        ({"kes": True}, OCertNotSpecified, "shelley-operational-certificate"),
        ({"cert": True}, VRFKeyNotSpecified, "shelley-vrf-key"),
    ],
)
def test_partial_set_is_an_error(vrf_skey: str, given: dict, error: type, flag: str) -> None:
    """``readLeaderCredentialsSingleton`` (Shelley.hs:203-208): the first missing of
    opcert, VRF key, KES key is the error; nothing is generated in its place.
    """
    files = _files(
        cert=str(OPCERT) if given.get("cert") else None,
        vrf=vrf_skey if given.get("vrf") else None,
        kes=KESKeyFilePath(str(KES_SKEY)) if given.get("kes") else None,
    )
    with pytest.raises(error) as info:
        read_leader_credentials(files)
    assert str(info.value) == f"To create blocks, the --{flag} must also be specified"


def test_mismatched_kes_key(tmp_path: Path, vrf_skey: str) -> None:
    """``opCertKesKeyCheck`` (Shelley.hs:210-227)."""
    other = serialize_kes_sk(kes_keygen(CARDANO_KES_DEPTH))
    kes = _envelope(
        tmp_path / "other.kes.skey",
        "KesSigningKey_ed25519_kes_2^6",
        b"\x59" + len(other).to_bytes(2, "big") + other,
    )
    with pytest.raises(MismatchedKesKey):
        read_leader_credentials(_files(str(OPCERT), vrf_skey, KESKeyFilePath(kes)))


def test_unreadable_or_wrong_type_files(tmp_path: Path, vrf_skey: str) -> None:
    with pytest.raises(FileError):
        read_leader_credentials(
            _files(str(tmp_path / "missing.cert"), vrf_skey, KESKeyFilePath(str(KES_SKEY)))
        )
    # A KES key where the VRF key should be: TextEnvelopeTypeError -> FileError.
    with pytest.raises(FileError, match="VrfSigningKey_PraosVRF"):
        read_leader_credentials(_files(str(OPCERT), str(KES_SKEY), KESKeyFilePath(str(KES_SKEY))))


def test_kes_agent_is_refused(vrf_skey: str) -> None:
    with pytest.raises(KESAgentNotSupported):
        read_leader_credentials(_files(str(OPCERT), vrf_skey, KESAgentSocketPath("/run/kes.sock")))


def test_bulk_credentials(tmp_path: Path, vrf_skey: str) -> None:
    """``readLeaderCredentialsBulk`` (Shelley.hs:236-269): a list of [cert, vrf, kes]."""
    triple = [json.loads(Path(p).read_text()) for p in (OPCERT, vrf_skey, KES_SKEY)]
    bulk = tmp_path / "bulk.json"
    bulk.write_text(json.dumps([triple, triple]))
    creds = read_leader_credentials(_files(bulk=str(bulk)))
    assert len(creds) == 2
    bulk.write_text(json.dumps({"not": "a list"}))
    with pytest.raises(EnvelopeParseError):
        read_leader_credentials(_files(bulk=str(bulk)))
    bulk.write_text(json.dumps([[triple[1], triple[1], triple[2]]]))
    with pytest.raises(FileError, match=r"bulk\.json\.0cert"):
        read_leader_credentials(_files(bulk=str(bulk)))


def test_byron_credentials_pairing(tmp_path: Path) -> None:
    """``Byron.readLeaderCredentials`` (Byron.hs:125-152)."""
    cert = tmp_path / "d.cert"
    key = tmp_path / "d.key"
    cert.write_text("{}")
    key.write_bytes(b"\x00")
    assert byron.read_leader_credentials(_files(byron_cert=str(cert), byron_key=str(key))) == (
        str(cert),
        str(key),
    )
    with pytest.raises(byron.SigningKeyFilepathNotSpecified):
        byron.read_leader_credentials(_files(byron_cert=str(cert)))
    with pytest.raises(byron.DelegationCertificateFilepathNotSpecified):
        byron.read_leader_credentials(_files(byron_key=str(key)))
    assert byron.read_leader_credentials(_files()) is None
