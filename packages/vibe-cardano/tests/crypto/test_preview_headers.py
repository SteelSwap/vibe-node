"""The crypto of 100 real preview block headers, as a Haskell node accepted them.

``fixtures/preview_headers.json`` holds 100 Conway headers captured from a Haskell
cardano-node's preview ImmutableDB (10 blocks from each of 10 chunks across
~12M slots, protocol versions 10.1-10.3). Every one was validated and adopted by
that node, so each of the checks below is a verdict Haskell has already given:

* the OCert cold signature: ``DSIGN.verifySignedDSIGN () vkcold
  (ocertToSignable oc) tau`` (``doValidateKESSignature``, Praos.hs:626-645);
* the KES signature over the header body at ``t = kesPeriod slot - c_0``:
  ``KES.verifySignedKES () vk_hot t (hvSigned b) (hvSignature b)`` (same place);
* the VRF output is ``proofToHash`` of the proof (``verifyCertified``).

The header hash from the ImmutableDB index pins the bytes.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_verify
from vibe.cardano.crypto.ocert import OperationalCert, slot_to_kes_period, verify_ocert_cold_sig
from vibe.cardano.crypto.vrf import vrf_proof_to_hash

pytestmark = pytest.mark.golden

_DATA = json.loads((Path(__file__).parent / "fixtures" / "preview_headers.json").read_text())
_SLOTS_PER_KES_PERIOD = _DATA["slots_per_kes_period"]
_HEADERS = _DATA["headers"]

# A Conway header is ``[header_body, bytes(448)]``; the KES signature is the last
# 448 bytes behind the 3-byte head ``59 01 c0``.
_KES_SIG_HEAD = b"\x59\x01\xc0"


def test_fixture_size() -> None:
    assert len(_HEADERS) == 100


@pytest.mark.parametrize("row", _HEADERS, ids=[str(r["slot"]) for r in _HEADERS])
def test_preview_header_crypto(row: dict[str, object]) -> None:
    header = bytes.fromhex(str(row["header"]))
    assert hashlib.blake2b(header, digest_size=32).hexdigest() == row["hash"]

    body, kes_sig = cbor2.loads(header)
    slot, issuer_vk, (vrf_output, vrf_proof), (hot_vk, counter, c0, sigma) = (
        body[1],
        body[3],
        body[5],
        body[8],
    )
    assert slot == row["slot"]

    ocert = OperationalCert(kes_vk=hot_vk, cert_count=counter, kes_period_start=c0, cold_sig=sigma)
    assert verify_ocert_cold_sig(issuer_vk, ocert)

    assert header[0] == 0x82 and header[-451:-448] == _KES_SIG_HEAD and header[-448:] == kes_sig
    signed = header[1:-451]  # the original header_body bytes
    t = slot_to_kes_period(slot, slots_per_kes_period=_SLOTS_PER_KES_PERIOD) - c0
    assert kes_verify(hot_vk, CARDANO_KES_DEPTH, t, kes_sig, signed)
    # The same signature at a neighbouring period does not verify.
    assert not kes_verify(hot_vk, CARDANO_KES_DEPTH, t + 1, kes_sig, signed)

    assert vrf_proof_to_hash(vrf_proof) == vrf_output


def test_tampered_header_fails() -> None:
    """One flipped bit in the body or the opcert signature fails the check."""
    header = bytes.fromhex(str(_HEADERS[0]["header"]))
    body, kes_sig = cbor2.loads(header)
    signed = bytearray(header[1:-451])
    signed[-1] ^= 1
    t = slot_to_kes_period(body[1], slots_per_kes_period=_SLOTS_PER_KES_PERIOD) - body[8][2]
    assert not kes_verify(body[8][0], CARDANO_KES_DEPTH, t, kes_sig, bytes(signed))
    hot_vk, counter, c0, sigma = body[8]
    bad = bytes([sigma[0] ^ 1]) + sigma[1:]
    ocert = OperationalCert(kes_vk=hot_vk, cert_count=counter, kes_period_start=c0, cold_sig=bad)
    assert not verify_ocert_cold_sig(body[3], ocert)
