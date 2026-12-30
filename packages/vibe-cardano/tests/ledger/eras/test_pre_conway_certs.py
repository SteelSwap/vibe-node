"""Shelley to Babbage certificates decode field by field as Haskell decodes them (M7.1.15).

The decoder under test is ``decode_shelley_tx_certs`` (``eras/shelley/tx_cert.py``), the
port of ``DecCBOR (ShelleyTxCert era)`` (cardano-ledger 8af7a3a9,
eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:518-537) over a body's key 4.

Evidence, the pycardano fork's frozen 11.2.4 verdicts at protocol versions 2 to 8
(``conway_tx_decode.json``, the rows ``test_certs_governance._fork_rows`` leaves to this
module):

* every certificate of a row Haskell accepts decodes and equals the fork's, converted
  field by field (the fork's ``certificate.py`` is what the pre-Conway transaction
  decoders run, design D-I1);
* every row Haskell refuses inside key 4 fails there in vibe, at Haskell's offset and
  with Haskell's text (``invalidKey`` names the era: ``(Int,(ShelleyTxCert BabbageEra))``).

Mutation checks: a decoder that drops the certificate record-length check, or names the wrong era,
breaks one of them.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import DecoderError, DecoderErrorDeserialiseFailure, Version
from vibe.cardano.core_types import Tx
from vibe.cardano.ledger.core import _aeson
from vibe.cardano.ledger.eras.shelley import tx_cert as stc

from .conway.test_certs_governance import (
    FORK_VECTORS,
    _body_of,
    _cred,
    _fields,
    _pool_params,
    _require,
    haskell_text,
)

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

#: What the walk reached: rows the fork decodes at versions 2 to 8, the certificates in
#: them (by tag), and refused rows whose Haskell failure lies inside key 4.
ACCEPTED_COUNTS = {"txs": 536, "certs": 326}
REFUSED_IN_CERTS = 195
#: Refused rows whose verdict and offset are Haskell's but whose text is not: an unknown
#: credential tag. ``invalidKey`` names the credential's role (``(Int,(Credential
#: Staking))``) and m7.1.4's ``decode_credential`` has none: the text-only row Conway's
#: test holds as ``TEXT_ONLY`` ("cert 0 credential tag 2"), here inside MIR maps.
CREDENTIAL_TEXT_ONLY = 9
_CREDENTIAL_KEY = "An error occured while decoding (Int,(Credential Staking)) not a valid key:."
_PREFIX = 'DecoderErrorDeserialiseFailure "Tx" (DeserialiseFailure '


def _pre_conway_rows() -> list[dict]:
    rows = json.loads(_require(FORK_VECTORS).read_text())["vectors"]
    return [v for v in rows if 2 <= v.get("protocol_version", 10) <= 8]


def from_fork_shelley_cert(c: Any) -> stc.ShelleyTxCert:
    """The fork's certificate classes (pycardano/certificate.py) as vibe's dataclasses."""
    code = c._CODE
    if code == 0:
        return stc.ShelleyRegCert(_cred(c.stake_credential))
    if code == 1:
        return stc.ShelleyUnRegCert(_cred(c.stake_credential))
    if code == 2:
        return stc.ShelleyDelegCertV(_cred(c.stake_credential), bytes(c.pool_keyhash))
    if code == 3:
        return stc.RegPool(_pool_params(c.pool_params))
    if code == 4:
        return stc.RetirePool(bytes(c.pool_keyhash), c.epoch)
    if code == 5:
        return stc.GenesisDelegCert(
            bytes(c.genesis_hash), bytes(c.genesis_delegate_hash), bytes(c.vrf_keyhash)
        )
    assert code == 6, code
    m = c.move_instantaneous_rewards
    rewards = m.rewards
    target: stc.MIRTarget
    if isinstance(rewards, dict):
        target = stc.StakeAddressesMIR({_cred(k): v for k, v in rewards.items()})
    else:
        target = stc.SendToOppositePotMIR(rewards)
    return stc.MIRCert(m.pot.value, target)


def vibe_certs(raw: bytes, start: int, version: int) -> tuple[bool, Any]:
    """``(True, certificates)`` or ``(False, (offset, Haskell text))``, offsets into ``raw``."""
    d = VersionedDecoder(raw, Version(version), offset=start)
    try:
        return True, stc.decode_shelley_tx_certs(d)
    except DecoderErrorDeserialiseFailure as e:
        return False, (e.offset, e.message)
    except DecoderError as e:
        return False, (d.offset(), haskell_text(e))


def _accepted() -> Iterator[tuple[str, bytes, int]]:
    for v in _pre_conway_rows():
        if v["haskell_ok"] in (True, "True"):
            yield v["name"], bytes.fromhex(v["cbor"]), v["protocol_version"]


def _walk_accepted() -> dict[str, int]:
    counts = {"txs": 0, "certs": 0}
    for name, raw, version in _accepted():
        tx = Tx.from_cbor(raw, protocol_version=version)
        counts["txs"] += 1
        body = _body_of(raw)
        start = _fields(body, version).get(4)
        if start is None:
            continue
        ok, value = vibe_certs(body, start, version)
        assert ok, (name, value)
        fork = [from_fork_shelley_cert(c) for c in tx.transaction_body.certificates]
        assert value == fork, name
        counts["certs"] += len(value)
    return counts


def _refused_in_certs() -> Iterator[tuple[dict, bytes, int, int, str]]:
    """``(row, tx, key-4 start, Haskell's offset, Haskell's text)``, offsets into the tx.

    The decoder runs over the whole transaction, as Haskell's does: a record that is
    short of its fields reads on past the body, into the witness set.
    """
    for v in _pre_conway_rows():
        if v["haskell_ok"] in (True, "True"):
            continue
        err = v.get("haskell_error") or ""
        if not err.startswith(_PREFIX):
            continue
        offset, _, quoted = err[len(_PREFIX) :].partition(" ")
        text = _aeson.loads(quoted[:-1])  # the ``show`` of a String, without the ")"
        raw = bytes.fromhex(v["cbor"])
        version = v["protocol_version"]
        try:
            d = VersionedDecoder(raw, Version(version))
            d.decode_list_len_or_indef()
            body_at = d.offset()
            start = _fields(_body_of(raw), version).get(4)
            if start is None:
                continue
            d = VersionedDecoder(raw, Version(version), offset=body_at + start)
            d.skip_term()
        except DecoderError:
            continue
        if body_at + start <= int(offset) <= d.offset():
            yield v, raw, body_at + start, int(offset), text


def test_the_accepted_pre_conway_certificates_are_the_forks() -> None:
    counts = _walk_accepted()
    assert counts == ACCEPTED_COUNTS, counts


def test_a_refusal_inside_the_certificates_is_haskells() -> None:
    """Same verdict, same offset and same text on every refused row failing in key 4."""
    checked = text_only = 0
    for v, raw, start, at, text in _refused_in_certs():
        ok, got = vibe_certs(raw, start, v["protocol_version"])
        assert not ok, (v["name"], got)
        if text.startswith(_CREDENTIAL_KEY):
            assert got[0] == at and got[1].startswith("Unexpected tag"), (v["name"], got)
            text_only += 1
        else:
            assert got == (at, text), (v["name"], got, (at, text))
        checked += 1
    assert (checked, text_only) == (REFUSED_IN_CERTS, CREDENTIAL_TEXT_ONLY)


def test_the_invalid_key_text_names_the_decoders_era(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutation: naming one era at every version breaks the ``invalidKey`` rows."""
    monkeypatch.setattr(stc, "era_name_at", lambda _v: "ShelleyEra")
    wrong = [
        v["name"]
        for v, raw, start, at, text in _refused_in_certs()
        if "not a valid key" in text
        and vibe_certs(raw, start, v["protocol_version"]) != (False, (at, text))
    ]
    assert wrong, "the era in invalidKey's text is not checked"


def test_the_mir_record_length_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutation: a MIR record of any length breaks the "Size mismatch" rows."""
    from vibe.cardano.binary import decoder as binary_decoder

    real = binary_decoder.decode_record_sum

    def loose(d: Any, name: str, dec: Any) -> Any:
        if name != "ShelleyTxCert":
            return real(d, name, dec)
        n = d.decode_list_len_or_indef()
        _, value = dec(d, d.decode_word())
        if n is None:
            while not d.decode_break_or():
                d.skip_term()
        return value

    monkeypatch.setattr(binary_decoder, "decode_record_sum", loose)
    wrong = [
        v["name"]
        for v, raw, start, at, text in _refused_in_certs()
        if "Size mismatch" in text or "Excess terms" in text
        if vibe_certs(raw, start, v["protocol_version"]) != (False, (at, text))
    ]
    assert wrong, "the certificate's record length is not checked"
