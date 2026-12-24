"""``AlonzoScript``, ``PlutusBinary`` and ``hashScript`` agree with cardano-ledger-alonzo.

Evidence, all of it Haskell's:

* the frozen 11.2.4 ledger-oracle rows (``../../golden/plutus_data_scripts.oracle.jsonl``):
  Plutus script bytes in a witness set (keys 3/6/7), the duplicate check that
  keys them by ``hashScript`` from version 9 (two byte-string heads over the
  same content are one script: the hash is over the content), and reference
  scripts in Babbage and Conway outputs (``decodeCIC "Script"``), including a
  PlutusV3 script in Babbage and a PlutusV4 one in Conway (both rejected);
* preview chain data (``tests/fixtures/haskell-db/preview/immutable``, chunks
  30380-30382, written and validated by a Haskell node): every witness script
  vibe hashes must be a hash its transaction names, since Haskell's UTXOW
  rule rejects a witness script that no part of the transaction needs
  (``ExtraneousScriptWitnessesUTXOW``);
* cardano-ledger ``golden/tx.cbor`` witness and reference scripts.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from vibe.cardano.binary.decoder import decode_full
from vibe.cardano.binary.decoding import (
    ERA_PROT_VER_LOW,
    DecoderError,
    DecoderErrorDeserialiseFailure,
    Version,
)
from vibe.cardano.binary.encoder import serialize_encoding
from vibe.cardano.ledger.core.plutus.data import InlineDatum, dec_datum, enc_datum
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    hash_plutus_script,
)
from vibe.cardano.ledger.eras.allegra.scripts import dec_timelock
from vibe.cardano.ledger.eras.alonzo.scripts import (
    ERA_LANGUAGES,
    PlutusLanguageNotInEra,
    PlutusScript,
    TimelockScript,
    alonzo_script_prefix_tag,
    dec_alonzo_script,
    dec_plutus_binary,
    enc_alonzo_script,
    era_max_language,
    hash_script,
    mk_plutus_script,
)
from vibe.cardano.testing.tx_walk import chunk_txs, golden_tx_items

pytestmark = [pytest.mark.golden]

TESTS = Path(__file__).resolve().parents[3]
ROOT = TESTS.parents[2]
LEDGER = ROOT / "vendor/cardano-ledger"
IMMUTABLE = TESTS / "fixtures/haskell-db/preview/immutable"
GOLDEN = TESTS / "ledger/golden/plutus_data_scripts.oracle.jsonl"
ROWS = [json.loads(line) for line in GOLDEN.read_text().splitlines() if line]
CONWAY = ERA_PROT_VER_LOW["Conway"]

needs_ledger = pytest.mark.skipif(
    not (LEDGER / "eras/conway/impl/golden/tx.cbor").exists(),
    reason="vendor/cardano-ledger submodule not checked out",
)


def _rows(*prefixes: str) -> list[dict]:
    rows = [r for r in ROWS if r["id"].startswith(prefixes)]
    assert rows, prefixes
    return rows


def _era(name: str) -> str:
    return name.capitalize()


def _plutus(raw: bytes, version: Version, language: int) -> PlutusScript:
    pb = decode_full(version, "PlutusBinary", dec_plutus_binary, raw)
    return mk_plutus_script("Conway", Plutus(Language(language), pb))


# --- the frozen 11.2.4 oracle table ------------------------------------------------


@pytest.mark.parametrize(
    "row", _rows("wits/plutus_v1/", "wits/plutus_v2/", "wits/plutus_v3/"), ids=lambda r: r["id"]
)
def test_witness_plutus_script_verdict_is_haskells(row: dict) -> None:
    """A script byte string at key 3/6/7 is ``decodeByteArray``: definite below version 12."""
    (item,) = row["items"]
    raw = bytes.fromhex(item["cbor"])
    try:
        script = _plutus(raw, Version(row["decoder_version"]), item["language"])
    except DecoderErrorDeserialiseFailure as e:
        assert not row["ok"], f"vibe rejects ({e}), Haskell accepts"
        return
    assert row["ok"], f"vibe accepts, Haskell: {row['error']}"
    assert script.language == Language(item["language"])


@pytest.mark.parametrize("row", _rows("wits/dup/plutus_"), ids=lambda r: r["id"])
def test_plutus_script_hash_is_over_the_script_bytes(row: dict) -> None:
    """``scriptDecoderV9`` (Alonzo/TxWits.hs:735-760) refuses two scripts with one ``hashScript``.

    ``58 0e`` and ``59 00 0e`` heads over one content are one script to
    Haskell: the hash covers the byte string's content (``originalBytes`` of
    ``PlutusBinary``), not its CBOR head.
    """
    v = Version(row["decoder_version"])
    scripts = [_plutus(bytes.fromhex(i["cbor"]), v, i["language"]) for i in row["items"]]
    hashes = [hash_script(s) for s in scripts]
    assert row["ok"] == (len(set(hashes)) == len(hashes)), row["error"]


@pytest.mark.parametrize("row", _rows("body/babbage/", "body/conway/"), ids=lambda r: r["id"])
def test_reference_script_verdict_is_haskells(row: dict) -> None:
    """``decodeCIC "Script"`` of an output's key 3: a full decode of ``AlonzoScript`` in the era.

    Babbage takes PlutusV1-V2, Conway V1-V3 (``mkPlutusScript``); tags 5 and 6
    are not keys; a definite list must have length 2 and an indefinite one
    takes its break (``Summands`` is ``decodeRecordSum``); trailing bytes inside
    the tag-24 payload fail ``decodeFull'``.
    """
    (item,) = row["items"]
    raw = bytes.fromhex(item["cbor"])
    era = _era(row["era"])
    v = Version(row["decoder_version"])
    try:
        script = decode_full(v, "Script", lambda d: dec_alonzo_script(d, era), raw)
    except DecoderError as e:  # a failure inside, or DecoderErrorLeftover
        assert not row["ok"], f"vibe rejects ({e}), Haskell accepts"
        return
    assert row["ok"], f"vibe accepts, Haskell: {row['error']}"
    if raw[0] == 0x82:
        assert serialize_encoding(v, lambda e: enc_alonzo_script(e, script)) == raw


# --- era rules ----------------------------------------------------------------------


def test_era_languages() -> None:
    """``eraMaxLanguage`` and ``mkPlutusScript`` of each era (Alonzo, Babbage, Conway Scripts.hs)."""
    assert era_max_language("Alonzo") is Language.PlutusV1
    assert era_max_language("Babbage") is Language.PlutusV2
    assert era_max_language("Conway") is Language.PlutusV3
    pb = PlutusBinary(b"\x4d\x01\x00")
    for era, langs in ERA_LANGUAGES.items():
        for lang in Language:
            if lang in langs:
                assert mk_plutus_script(era, Plutus(lang, pb)).language is lang
            else:
                with pytest.raises(PlutusLanguageNotInEra, match="isn't supported in the"):
                    mk_plutus_script(era, Plutus(lang, pb))


def test_prefix_tags_and_hash() -> None:
    """``scriptPrefixTag``: 0 native, 1-3 PlutusV1-V3; ``hashScript`` = Blake2b-224(tag ‖ bytes)."""
    import hashlib

    timelock = decode_full(CONWAY, "Timelock", dec_timelock, b"\x82\x04\x00")
    native = TimelockScript(timelock)
    assert alonzo_script_prefix_tag(native) == b"\x00"
    assert hash_script(native) == hash_script(timelock)
    assert hash_script(native) == hashlib.blake2b(b"\x00\x82\x04\x00", digest_size=28).digest()
    for lang in (Language.PlutusV1, Language.PlutusV2, Language.PlutusV3):
        p = mk_plutus_script("Conway", Plutus(lang, PlutusBinary(b"\x01\x02")))
        assert alonzo_script_prefix_tag(p) == bytes([lang + 1])
        assert hash_script(p) == hash_plutus_script(p.plutus)
        assert hash_script(p) == hashlib.blake2b(bytes([lang + 1, 1, 2]), digest_size=28).digest()


# --- preview chain (Haskell-validated) ---------------------------------------------


def _chain() -> list[tuple[str, object]]:
    out = []
    for c in (30380, 30381, 30382):
        for tid, era, tx in chunk_txs(IMMUTABLE, c):
            assert era == "Conway"
            out.append((tid, tx))
    return out


@pytest.fixture(scope="module")
def chain() -> list:
    return _chain()


def test_preview_witness_scripts_hash_to_what_the_tx_names(chain) -> None:
    """Each witness script's vibe ``hashScript`` is a hash the chain needs it for.

    Plutus scripts hash over the byte string's content, native scripts over
    the exact bytes Haskell's ``withSlice`` kept. A needed script is named by
    the tx itself (an output or collateral-return address, a withdrawal, a
    mint policy, a certificate, a voter, a proposal policy) or is the payment
    credential of an output it spends; the spent outputs are looked up among
    the outputs of the three chunks. All 97 scripts (26 native, 71 PlutusV3
    in 418 transactions) resolve: 89 through an output of their own tx, 5
    through a withdrawal and 3 through an earlier output. A wrong hash
    resolves nowhere.
    """
    earlier: dict[bytes, int] = {}  # hash -> position of the first tx with it in an output
    for i, (_, tx) in enumerate(chain):
        for h, w in tx.body_hashes.items():
            if w in ("output", "collateral return"):
                earlier.setdefault(h, i)
    where: dict[str, int] = {}
    n_native = n_plutus = 0
    for i, (tid, tx) in enumerate(chain):
        hashes = []
        for raw in tx.native_scripts:
            t = decode_full(CONWAY, "Timelock", dec_timelock, raw)
            assert t.original_bytes == raw
            hashes.append(hash_script(TimelockScript(t)))
            n_native += 1
        for lang, raw in tx.plutus_scripts:
            hashes.append(hash_script(_plutus(raw, CONWAY, lang)))
            n_plutus += 1
        for h in hashes:
            if h in tx.body_hashes:
                found = tx.body_hashes[h]
            else:
                assert h in earlier and earlier[h] < i, (tid, h.hex())
                found = "spent output"
            where[found] = where.get(found, 0) + 1
    assert (n_native, n_plutus) == (26, 71)
    assert where == {"output": 89, "withdrawal": 5, "spent output": 3}


def test_preview_output_datums_and_reference_scripts_decode(chain) -> None:
    """All 703 datum options and the reference script Haskell accepted decode in vibe, bytes kept."""
    n_inline = n_ref = 0
    for tid, tx in chain:
        for raw in tx.datum_options:
            datum = decode_full(CONWAY, "Datum", dec_datum, raw)
            assert serialize_encoding(CONWAY, lambda e, x=datum: enc_datum(e, x)) == raw, tid
            n_inline += isinstance(datum, InlineDatum)
        for raw in tx.script_refs:
            script = decode_full(CONWAY, "Script", lambda d: dec_alonzo_script(d, "Conway"), raw)
            assert serialize_encoding(CONWAY, lambda e, x=script: enc_alonzo_script(e, x)) == raw
            n_ref += 1
    assert (n_inline, n_ref) == (703, 1)


# --- cardano-ledger goldens ---------------------------------------------------------


@needs_ledger
@pytest.mark.parametrize("era", ["alonzo", "babbage", "conway"])
def test_golden_tx_scripts(era: str) -> None:
    """The ``alwaysSucceeds`` witness and reference scripts of ``golden/tx.cbor`` decode in their era.

    Alonzo Examples.hs:207 (PlutusV1 witness), Babbage Examples.hs:169-190
    (PlutusV2 witness, PlutusV1/V2 reference scripts); Conway reuses them.
    """
    v = ERA_PROT_VER_LOW[_era(era)]
    tx = golden_tx_items(LEDGER / f"eras/{era}/impl/golden/tx.cbor")
    assert tx.plutus_scripts
    for lang, raw in tx.plutus_scripts:
        pb = decode_full(v, "PlutusBinary", dec_plutus_binary, raw)
        mk_plutus_script(_era(era), Plutus(Language(lang), pb))
    for raw in tx.script_refs:
        s = decode_full(v, "Script", lambda d: dec_alonzo_script(d, _era(era)), raw)
        assert isinstance(s, PlutusScript | TimelockScript)
    assert bool(tx.script_refs) == (era != "alonzo")
