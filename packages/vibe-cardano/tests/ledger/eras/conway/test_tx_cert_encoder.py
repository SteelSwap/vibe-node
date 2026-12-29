"""m7.1.9: the ``ConwayTxCert`` encoder against certificates Haskell's encoder wrote.

``encode_conway_tx_cert`` ports ``EncCBOR (ConwayTxCert era)``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/TxCert.hs:783-787),
``EncCBOR ConwayDelegCert`` (TxCert.hs:491-537), ``encodePoolCert`` and
``encodeShelleyDelegCert`` (eras/shelley/impl/src/Cardano/Ledger/Shelley/TxCert.hs:477-497),
``withStakePoolParamsFlatEncoding``
(libs/cardano-ledger-core/src/Cardano/Ledger/State/StakePool.hs:701-725) and
``EncCBOR ConwayGovCert`` (Conway/TxCert.hs:647-673).

The Haskell bytes, all in the pinned cardano-ledger (8af7a3a9):

* ``eras/conway/impl/golden/tx.cbor``: ``exampleTx`` written by ``toCBOR`` at
  ``eraProtVerLow`` (9); ``ledgerEraTestMain`` holds the encoder to it with
  ``cborAnnGoldenSpec`` (libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Era.hs:143-169).
  19 certificates, tags 0-4, 7-11 and 14-18, ``ConwayUpdateDRep`` among them.
* ``eras/conway/impl/golden/translations.cbor``: 100 generated ``TranslationInstance``s
  written by ``serialize (eraProtVerHigh @ConwayEra)`` (11;
  eras/alonzo/impl/testlib/Test/Cardano/Ledger/Alonzo/Translation/Golden.hs:40-44), each
  transaction by its ``EncCBOR``. 1644 certificates, every constructor but
  ``ConwayUpdateDRep`` (which ``tx.cbor`` has), tags 12 and 13 included, pools with more
  than 23 owners and relays (the indefinite-length lists).

Each certificate is decoded with ``decode_conway_tx_cert`` and written again; the bytes
must be the slice Haskell wrote. The UTXOW ``MissingRedeemers`` of a certifying purpose,
which writes the certificate, is checked against the frozen 11.2.4 ``ApplyTxError`` bytes
in ``tests/conformance/differential/tx/test_scripts_needed_oracle.py``.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import VersionedDecoder
from vibe.cardano.binary.decoding import TokenType, Version
from vibe.cardano.binary.encoder import Encoder, serialize_encoding
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.eras.conway import tx_cert as tc
from vibe.cardano.ledger.eras.conway.governance import _wire
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

REPO = Path(__file__).resolve().parents[6]
CONWAY_GOLDEN = REPO / "vendor/cardano-ledger/eras/conway/impl/golden"
FORK_VECTORS = REPO / "vendor/pycardano/test/resources/haskell/ledger_oracle/conway_tx_decode.json"

#: ``eraProtVerLow @ConwayEra`` and ``eraProtVerHigh @ConwayEra``
#: (libs/cardano-ledger-core/internal/Cardano/Ledger/Internal/Definition/Era.hs:133).
CONWAY_LOW, CONWAY_HIGH = 9, 11


def _require(path: Path) -> Path:
    if not path.exists():
        pytest.fail(f"{path.relative_to(REPO)} is missing: run `git submodule update --init`")
    return path


def _encode(cert: tc.ConwayTxCert, version: int) -> bytes:
    return serialize_encoding(Version(version), lambda e: _wire.encode_conway_tx_cert(e, cert))


def _body_of(tx: bytes) -> bytes:
    d = VersionedDecoder(tx, Version(CONWAY_HIGH))
    d.decode_list_len_or_indef()
    start = d.offset()
    d.skip_term()
    return tx[start : d.offset()]


def _certs(body: bytes, version: int) -> Iterator[tuple[bytes, tc.ConwayTxCert]]:
    """Each certificate of a body's field 4: the bytes as written, and the decoded value."""
    d = VersionedDecoder(body, Version(version))
    n = d.decode_map_len_or_indef()
    i = 0
    while (n is None and not d.decode_break_or()) or (n is not None and i < n):
        i += 1
        if d.decode_word() != 4:
            d.skip_term()
            continue
        if d.peek_token_type() is TokenType.TAG:
            d.decode_tag()  # the OSet's 258
        m = d.decode_list_len_or_indef()
        j = 0
        while (m is None and not d.decode_break_or()) or (m is not None and j < m):
            j += 1
            start = d.offset()
            cert = tc.decode_conway_tx_cert(d)
            yield body[start : d.offset()], cert


def _translation_txs() -> Iterator[bytes]:
    """The transaction of each ``TranslationInstance`` (``encodeListLen 6``, the fourth field;
    TranslationInstance.hs:217-226).
    """
    raw = _require(CONWAY_GOLDEN / "translations.cbor").read_bytes()
    d = VersionedDecoder(raw, Version(CONWAY_HIGH))
    n = d.decode_list_len_or_indef()
    i = 0
    while (n is None and not d.decode_break_or()) or (n is not None and i < n):
        i += 1
        assert d.decode_list_len() == 6
        for _ in range(3):
            d.skip_term()
        start = d.offset()
        d.skip_term()
        yield raw[start : d.offset()]
        d.skip_term()
        d.skip_term()


def _shape(cert: tc.ConwayTxCert) -> str:
    """The constructor, and the branch the encoder takes for it."""
    name = type(cert).__name__
    if isinstance(cert, tc.ConwayRegCert | tc.ConwayUnRegCert):
        return f"{name}/{'deposit' if cert.deposit is not None else 'shelley'}"
    if isinstance(cert, tc.ConwayDelegCert | tc.ConwayRegDelegCert):
        return f"{name}/{type(cert.delegatee).__name__}"
    if isinstance(cert, tc.ConwayRegDRep | tc.ConwayUpdateDRep | tc.ConwayResignCommitteeColdKey):
        return f"{name}/{'anchor' if cert.anchor is not None else 'null'}"
    return name


def _check(txs: Iterator[bytes], version: int) -> Counter[str]:
    shapes: Counter[str] = Counter()
    for tx in txs:
        for raw, cert in _certs(_body_of(tx), version):
            assert _encode(cert, version) == raw, (raw.hex(), cert)
            shapes[_shape(cert)] += 1
    return shapes


GOLDEN_TX_SHAPES = {
    "ConwayAuthCommitteeHotKey": 1,
    "ConwayDelegCert/DelegStake": 2,
    "ConwayDelegCert/DelegStakeVote": 1,
    "ConwayDelegCert/DelegVote": 4,
    "ConwayRegCert/deposit": 1,
    "ConwayRegCert/shelley": 1,
    "ConwayRegDRep/anchor": 1,
    "ConwayRegDelegCert/DelegStake": 1,
    "ConwayResignCommitteeColdKey/anchor": 1,
    "ConwayUnRegCert/deposit": 1,
    "ConwayUnRegCert/shelley": 1,
    "ConwayUnRegDRep": 1,
    "ConwayUpdateDRep/anchor": 1,
    "RegPool": 1,
    "RetirePool": 1,
}

TRANSLATION_SHAPES = {
    "ConwayAuthCommitteeHotKey": 42,
    "ConwayDelegCert/DelegStake": 216,
    "ConwayDelegCert/DelegStakeVote": 13,
    "ConwayDelegCert/DelegVote": 14,
    "ConwayRegCert/deposit": 181,
    "ConwayRegCert/shelley": 47,
    "ConwayRegDRep/anchor": 23,
    "ConwayRegDRep/null": 11,
    "ConwayRegDelegCert/DelegStake": 18,
    "ConwayRegDelegCert/DelegStakeVote": 6,
    "ConwayRegDelegCert/DelegVote": 9,
    "ConwayResignCommitteeColdKey/anchor": 26,
    "ConwayResignCommitteeColdKey/null": 13,
    "ConwayUnRegCert/deposit": 194,
    "ConwayUnRegCert/shelley": 71,
    "ConwayUnRegDRep": 32,
    "RegPool": 361,
    "RetirePool": 367,
}


def test_the_conway_golden_tx_certificates_encode_as_haskell() -> None:
    raw = _require(CONWAY_GOLDEN / "tx.cbor").read_bytes()
    assert _check(iter([raw]), CONWAY_LOW) == GOLDEN_TX_SHAPES


@pytest.mark.parametrize("version", [CONWAY_HIGH])
def test_the_translation_golden_certificates_encode_as_haskell(version: int) -> None:
    assert _check(_translation_txs(), version) == TRANSLATION_SHAPES


def test_the_goldens_reach_every_constructor_and_branch() -> None:
    """Every ``ConwayTxCert`` constructor (tags 0-4 and 7-18) in Haskell's bytes, and the
    null and non-null anchor branches. ``ConwayUpdateDRep`` is only in ``tx.cbor``, with an
    anchor; its null anchor is the same ``encodeNullStrictMaybe`` write the other two
    anchored certificates take on Haskell's bytes here.
    """
    seen = set(GOLDEN_TX_SHAPES) | set(TRANSLATION_SHAPES)
    constructors = {s.split("/")[0] for s in seen}
    assert constructors == {
        "ConwayRegCert",
        "ConwayUnRegCert",
        "ConwayDelegCert",
        "ConwayRegDelegCert",
        "RegPool",
        "RetirePool",
        "ConwayAuthCommitteeHotKey",
        "ConwayResignCommitteeColdKey",
        "ConwayRegDRep",
        "ConwayUnRegDRep",
        "ConwayUpdateDRep",
    }
    for name in ("ConwayRegCert", "ConwayUnRegCert"):
        assert {f"{name}/deposit", f"{name}/shelley"} <= seen
    for name in ("ConwayDelegCert", "ConwayRegDelegCert"):
        assert {f"{name}/DelegStake", f"{name}/DelegVote", f"{name}/DelegStakeVote"} <= seen
    assert {"ConwayRegDRep/null", "ConwayResignCommitteeColdKey/null"} <= seen


def test_the_translation_golden_pools_take_the_long_list_forms() -> None:
    """Owners (``encodeSet``) and relays (``encodeStrictSeq``) of more than 23 entries are
    indefinite-length (Encoder.hs:458-491); the generated pools hold both, and every relay kind.
    """
    owners = relays = 0
    kinds: set[str] = set()
    for tx in _translation_txs():
        for _raw, cert in _certs(_body_of(tx), CONWAY_HIGH):
            if isinstance(cert, tc.RegPool):
                owners += len(cert.params.spp_owners) > 23
                relays += len(cert.params.spp_relays) > 23
                kinds.update(type(r).__name__ for r in cert.params.spp_relays)
    assert owners > 0 and relays > 0
    assert kinds == {"SingleHostAddr", "SingleHostName", "MultiHostName"}


# --- round trip on the accepted fork vectors ------------------------------------------


def _fork_certs() -> Iterator[tuple[bytes, tc.ConwayTxCert, int]]:
    """The certificates of the fork's Conway vectors that the 11.2.4 oracle accepted."""
    rows = json.loads(_require(FORK_VECTORS).read_text())["vectors"]
    for v in rows:
        version = v.get("protocol_version", 10)
        if version < 9 or v["haskell_ok"] not in (True, "True"):
            continue
        try:
            yield from (
                (raw, c, version) for raw, c in _certs(_body_of(bytes.fromhex(v["cbor"])), version)
            )
        except Exception:
            continue  # refused before or outside field 4 (test_certs_governance covers it)


def test_the_accepted_fork_certificates_round_trip() -> None:
    """``decode . encode == id`` on every certificate Haskell accepted in the fork's vectors.

    65 of the 111 inputs are already in the form Haskell writes and come back byte for byte.
    The other 46 are hand-made forms the decoders accept and the encoders do not write: an
    indefinite-length certificate, credential or ``DRep`` array, a pool margin that is not in
    lowest terms or has bignum or negative-pair parts (``boundRational`` reduces it), an owner
    set without tag 258. Each comes back in the written form, which decodes to the same value.
    """
    n = same = 0
    for raw, cert, version in _fork_certs():
        out = _encode(cert, version)
        d = VersionedDecoder(out, Version(version))
        assert tc.decode_conway_tx_cert(d) == cert
        assert d.offset() == len(out)
        n += 1
        same += out == raw
    assert (n, same) == (111, 65)


# --- the entry points ------------------------------------------------------------------

H28 = bytes(range(28))
H32 = bytes(range(32))


def test_enc_tx_cert_is_the_writer_at_conways_low_version() -> None:
    cert = tc.ConwayRegDRep(script_hash_obj(H28), 500_000_000, Anchor("https://x", H32))  # type: ignore[arg-type]
    assert _wire.enc_tx_cert(cert) == _encode(cert, CONWAY_LOW)
    assert _wire.enc_tx_cert(cert).hex() == (
        "8410"
        + "8201581c"
        + H28.hex()
        + "1a1dcd6500"
        + "82"
        + "6968747470733a2f2f78"
        + "5820"
        + H32.hex()
    )


@pytest.mark.parametrize(
    ("cert", "hex_"),
    [
        # Coin is encodeInteger: past Word32 and past Word64 (a bignum, tag 2).
        (
            tc.ConwayRegCert(key_hash_obj(H28), 2**40),
            "8307" + "8200581c" + H28.hex() + "1b0000010000000000",
        ),
        (
            tc.ConwayUnRegDRep(key_hash_obj(H28), 2**64),
            "8311" + "8200581c" + H28.hex() + "c249010000000000000000",
        ),
        # EpochNo is encodeWord64.
        (tc.RetirePool(H28, 2**33), "8304" + "581c" + H28.hex() + "1b0000000200000000"),  # type: ignore[arg-type]
        (tc.ConwayUpdateDRep(key_hash_obj(H28), None), "8312" + "8200581c" + H28.hex() + "f6"),
    ],
)
def test_the_leaf_encodings(cert: tc.ConwayTxCert, hex_: str) -> None:
    assert _encode(cert, CONWAY_LOW).hex() == hex_


def test_a_non_certificate_is_refused() -> None:
    e = Encoder(Version(CONWAY_LOW))
    with pytest.raises(TypeError, match="not a ConwayTxCert"):
        _wire.encode_conway_tx_cert(e, object())  # type: ignore[arg-type]
