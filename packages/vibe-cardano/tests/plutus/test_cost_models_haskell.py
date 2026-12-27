"""Cost models, language views and script checks (m7.5.8) against the Haskell node.

Evidence, all from the cardano-node 11.2.4 package set:

* ``Golden.hs`` language views: cardano-ledger's own golden test of
  ``getLanguageView`` (eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs:274-323),
  read from the vendored source so a bump that changes them fails here.
* ``../ledger/golden/cost_models.oracle.jsonl``: the pinned ledger oracle's
  answers (``python -m vibe.tools.oracle.cost_model_vectors``):

  - the ``costModels`` of the cardano-ledger ``pparams.json`` goldens, parsed
    by Haskell's ``FromJSON CostModels`` and re-encoded;
  - hand-built ``Map Word8 [Int64]`` bytes on both sides of version 9, through
    ``decodeCostModels`` (accepted ones re-encoded, rejected ones with cborg's
    offset and message);
  - Conway minting transactions with a zero ``script_data_hash`` applied to
    the devnet snapshot: ``PPViewHashesDontMatch`` names the hash Haskell
    computed from the language views, the policy ids match the scripts
    (``hashPlutusScript``), and ``MalformedScriptWitnesses`` names exactly the
    scripts ``isValidPlutus`` rejects.

* ``../ledger/golden/encode.oracle.jsonl`` (m7.0.10b): the ``cost_models``
  encode rows and the ``updateCostModels`` rows.

The whole ``hashScriptIntegrity`` (the redeemer and datum bytes) is m7.1.10's
(SER-11); here the redeemer and datum bytes are the transaction's own and only
the language-view part is vibe's.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from vibe.cardano.binary.decoding import (
    DecoderErrorDeserialiseFailure,
    Version,
    decode_full_decoder,
)
from vibe.cardano.ledger.core.plutus.cost_models import (
    CostModels,
    CostModelsUpdate,
    LangDepView,
    cost_model_init_param_count,
    cost_models_to_json,
    decode_cost_models,
    encode_cost_models,
    encode_lang_views,
    flatten_cost_models,
    get_language_view,
    mk_cost_model,
    mk_cost_models,
    mk_cost_models_lenient_lazy,
    parse_cost_models,
    update_cost_models,
)
from vibe.cardano.ledger.core.plutus.language import (
    Language,
    Plutus,
    PlutusBinary,
    decode_plutus_runnable,
    hash_plutus_script,
    is_valid_plutus,
    is_valid_plutus_runnable,
)
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

pytestmark = [pytest.mark.golden, pytest.mark.conformance]

ROOT = Path(__file__).resolve().parents[4]
GOLDEN = ROOT / "packages/vibe-cardano/tests/ledger/golden"
GOLDEN_HS = (
    ROOT / "vendor/cardano-ledger/eras/alonzo/test-suite/test/Test/Cardano/Ledger/Alonzo/Golden.hs"
)
APPLY_TX_META = ROOT / "tests/conformance/vectors/ledger/apply_tx.meta.json"


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line]


ROWS = _jsonl(GOLDEN / "cost_models.oracle.jsonl")
ENCODE_ROWS = _jsonl(GOLDEN / "encode.oracle.jsonl")


def _group(name: str) -> list[dict]:
    return [r for r in ROWS if r["group"] == name]


def _decode(version: int, data: bytes) -> CostModels:
    return decode_full_decoder(Version(version), "cost_models", decode_cost_models, data)


def _zero_testing_cost_models(*langs: Language) -> CostModels:
    """``zeroTestingCostModels`` = ``mkCostModelConst lang 0`` per language (testlib Plutus.hs:63-85)."""
    return mk_cost_models(
        {lang: mk_cost_model(lang, [0] * cost_model_init_param_count(lang)) for lang in langs}
    )


# --- getLanguageView: the cardano-ledger golden ----------------------------------


def _golden_hs_view(name: str) -> LangDepView:
    """``LangDepView b1 b2`` of ``name`` in Golden.hs: the hex literals, concatenated."""
    src = GOLDEN_HS.read_text()
    m = re.search(rf"^{name} = LangDepView b1 b2\n(.*?)\n\n", src, re.M | re.S)
    assert m, name
    b1, b2 = m.group(1).split("b2 =")
    return LangDepView(
        tag=bytes.fromhex("".join(re.findall(r'"([0-9a-f]*)"', b1))),
        params=bytes.fromhex("".join(re.findall(r'"([0-9a-f]*)"', b2))),
    )


@pytest.mark.skipif(not GOLDEN_HS.exists(), reason="vendor/cardano-ledger not checked out")
@pytest.mark.parametrize(
    ("lang", "name"),
    [(Language.PlutusV1, "exampleLangDepViewPV1"), (Language.PlutusV2, "exampleLangDepViewPV2")],
)
def test_language_view_matches_cardano_ledger_golden(lang: Language, name: str) -> None:
    """``getLanguageView exPP lang`` (Golden.hs:311-323); ``exPP`` is ``emptyPParams``
    (Alonzo, protocol version 5) with ``zeroTestingCostModels [PlutusV1, PlutusV2]``.
    """
    expected = _golden_hs_view(name)
    cms = _zero_testing_cost_models(Language.PlutusV1, Language.PlutusV2)
    assert get_language_view(5, cms, lang) == expected


def test_language_view_shapes() -> None:
    """The V1 bugs are kept; V2+ is plain; no cost model is CBOR ``null`` (Alonzo/PParams.hs:554-573)."""
    cms = _zero_testing_cost_models(Language.PlutusV1, Language.PlutusV2, Language.PlutusV3)
    v1 = get_language_view(9, cms, Language.PlutusV1)
    assert v1.tag == bytes.fromhex("4100")
    # A bytestring of 168 bytes holding an indefinite list of 166 zeros.
    assert v1.params == bytes.fromhex("58a8") + b"\x9f" + bytes(166) + b"\xff"
    v3 = get_language_view(9, cms, Language.PlutusV3)
    assert v3.tag == b"\x02"
    assert v3.params == bytes.fromhex("98fb") + bytes(251)
    missing = get_language_view(9, CostModels(), Language.PlutusV3)
    assert missing == LangDepView(tag=b"\x02", params=b"\xf6")
    missing_v1 = get_language_view(9, CostModels(), Language.PlutusV1)
    assert missing_v1 == LangDepView(tag=bytes.fromhex("4100"), params=bytes.fromhex("41f6"))


def test_encode_lang_views_is_a_shortlex_sorted_definite_map() -> None:
    """``encodeLangViews``: ``encodeMapLen`` then ``sortBy (shortLex `on` tag)`` (Alonzo/PParams.hs:575-585)."""
    cms = _zero_testing_cost_models(Language.PlutusV1, Language.PlutusV2, Language.PlutusV3)
    views = [get_language_view(10, cms, lang) for lang in reversed(Language)]
    out = encode_lang_views(views + views)  # a Set: duplicates count once
    v1, v2, v3 = (get_language_view(10, cms, lang) for lang in Language if lang < 3)
    v4 = get_language_view(10, cms, Language.PlutusV4)
    # One-byte tags 01, 02, 03 before V1's two-byte 4100.
    expected = b"\xa4" + b"".join(v.tag + v.params for v in (v2, v3, v4, v1))
    assert out == expected
    assert encode_lang_views([]) == b"\xa0"


# --- cost models: the oracle -----------------------------------------------------------


@pytest.mark.parametrize(
    "row", _group("cost_models_json"), ids=lambda r: f"{r['name']}-v{r['version']}"
)
def test_json_golden_cost_models_match_haskell(row: dict) -> None:
    """``parseJSON`` (``parseCostModels True []``, CostModels.hs:204-237) then ``encCBOR`` and ``toJSON``."""
    assert row["ok"]
    cms = parse_cost_models(True, [], row["value"])
    assert encode_cost_models(cms, row["version"]).hex() == row["cbor"]
    assert cost_models_to_json(cms) == row["json"]


@pytest.mark.parametrize(
    "row", _group("cost_models_cbor"), ids=lambda r: f"{r['name']}-v{r['version']}"
)
def test_cost_models_decoder_matches_haskell(row: dict) -> None:
    """``decodeCostModels`` (CostModels.hs:370-409) accepts and rejects what Haskell does."""
    data = bytes.fromhex(row["value_cbor"])
    if row["ok"]:
        cms = _decode(row["version"], data)
        assert encode_cost_models(cms, row["version"]).hex() == row["cbor"]
        assert cost_models_to_json(cms) == row["json"]
        return
    with pytest.raises(DecoderErrorDeserialiseFailure) as e:
        _decode(row["version"], data)
    assert (e.value.offset, e.value.message) == (row["error_offset"], row["error_message"])


@pytest.mark.parametrize(
    "row", [r for r in ENCODE_ROWS if r.get("type") == "cost_models"], ids=lambda r: str(r["case"])
)
def test_cost_models_encode_rows_round_trip(row: dict) -> None:
    """m7.0.10b's ``encode cost_models`` rows: decode the input, re-encode, compare."""
    cms = _decode(row["version"], bytes.fromhex(row["value_cbor"]))
    assert encode_cost_models(cms, row["version"]).hex() == row["cbor"]
    assert cost_models_to_json(cms) == row["json"]


@pytest.mark.parametrize(
    "row",
    [r for r in ENCODE_ROWS if r["op"] == "update_cost_models"],
    ids=lambda r: f"{r['name']}-v{r['version']}",
)
def test_update_cost_models_matches_haskell(row: dict) -> None:
    """``updateCostModels`` (CostModels.hs:469-485); both sides built by ``mkCostModelsLenientLazy``."""

    def build(m: dict) -> CostModels:
        return mk_cost_models_lenient_lazy({int(k): v for k, v in m.items()})

    new = update_cost_models(build(row["old"]), CostModelsUpdate(build(row["update"])))
    flat = {str(k): list(v) for k, v in flatten_cost_models(new).items()}
    assert flat == row["result"]["flat"]
    assert sorted(lang.name for lang in new.valid) == sorted(row["result"]["valid_names"])
    assert {str(k): list(v) for k, v in new.unknown.items()} == row["result"]["unknown"]
    assert encode_cost_models(new, row["version"]).hex() == row["cbor"]


# --- language views, script hashes and script validity through applyTx ---------------


def _snapshot_cost_models() -> tuple[int, CostModels]:
    meta = json.loads(APPLY_TX_META.read_text())
    pp = ConwayPParams.from_cbor(bytes.fromhex(meta["snapshot_digests"]["pparams_cbor"]), 10)
    return pp.cpp_protocol_version.major, pp.cpp_cost_models


INTEGRITY = _group("script_integrity")


def test_integrity_rows_reached_the_hash_check() -> None:
    """Every crafted transaction got as far as ``ppViewHashesMatch`` (Babbage/Rules/Utxow.hs)."""
    assert len(INTEGRITY) == 7
    for row in INTEGRITY:
        assert not row["accepted"] and row["stage"] == "applyTx"
        assert row["expected_hash"] is not None, row["name"]


@pytest.mark.parametrize("row", INTEGRITY, ids=lambda r: r["name"])
def test_language_views_give_haskells_script_integrity_hash(row: dict) -> None:
    """``hashScriptIntegrity`` (Alonzo/Tx.hs:428-460): blake2b-256 of the redeemer bytes,
    the datum bytes (absent when there are none) and ``encodeLangViews`` of the
    languages of the transaction's Plutus scripts under the snapshot's cost models.
    """
    pv, cms = _snapshot_cost_models()
    assert pv == row["version"] == 10
    langs = {Language(s["language"]) for s in row["scripts"]}
    preimage = (
        bytes.fromhex(row["redeemers_cbor"])
        + bytes.fromhex(row["datums_cbor"])
        + encode_lang_views({get_language_view(pv, cms, lang) for lang in langs})
    )
    assert hashlib.blake2b(preimage, digest_size=32).hexdigest() == row["expected_hash"]


@pytest.mark.parametrize("row", INTEGRITY, ids=lambda r: r["name"])
def test_script_hashes_and_validity_match_haskell(row: dict) -> None:
    """``hashPlutusScript`` (Language.hs:199-205) and ``isValidPlutus`` (Language.hs:237).

    The minted policy ids are the hashes Haskell reports (and no script is
    missing or extraneous, so the witnesses hashed to them too);
    ``MalformedScriptWitnesses`` lists exactly the scripts that do not
    deserialise at protocol version 10.
    """
    reported = set(re.findall(r'policyID = ScriptHash "([0-9a-f]{56})"', row["err_text"]))
    assert "MissingScriptWitnessesUTXOW" not in row["err_text"]
    assert "ExtraneousScriptWitnessesUTXOW" not in row["err_text"]
    m = re.search(
        r"MalformedScriptWitnesses \(NonEmptySet \(fromList \[(.*?)\]\)\)", row["err_text"]
    )
    malformed = set(re.findall(r'ScriptHash "([0-9a-f]{56})"', m.group(1))) if m else set()
    ours = set()
    ours_malformed = set()
    for s in row["scripts"]:
        p = Plutus(Language(s["language"]), PlutusBinary(bytes.fromhex(s["script"])))
        h = hash_plutus_script(p).hex()
        assert h == s["hash"]
        ours.add(h)
        if not is_valid_plutus(row["version"], p):
            ours_malformed.add(h)
    assert ours == reported
    assert ours_malformed == malformed


def test_decode_plutus_runnable_keeps_the_error() -> None:
    """``decodePlutusRunnable`` never fails; the ``ScriptDecodeError`` is the result (Language.hs:136-143)."""
    trailing = PlutusBinary(bytes.fromhex("45010000249900"))
    v3 = decode_plutus_runnable(10, Plutus(Language.PlutusV3, trailing))
    assert not is_valid_plutus_runnable(v3)
    assert v3.decoded.kind == "RemainderError"
    assert v3.decoded.show() == 'RemainderError "\\NUL"'
    v1 = decode_plutus_runnable(10, Plutus(Language.PlutusV1, trailing))
    assert is_valid_plutus_runnable(v1)
    assert v3.script_hash == hash_plutus_script(Plutus(Language.PlutusV3, trailing))


def test_language_not_available_before_its_protocol_version() -> None:
    """``deserialiseScript`` rejects a ledger language before it is enabled
    (plutus-ledger-api 1.71 ``ledgerLanguageIntroducedIn``: V2 at 7, V3 at 9).
    """
    two_arg = PlutusBinary(bytes.fromhex("46010000224981"))
    assert is_valid_plutus(5, Plutus(Language.PlutusV1, two_arg))
    assert not is_valid_plutus(6, Plutus(Language.PlutusV2, two_arg))
    assert is_valid_plutus(7, Plutus(Language.PlutusV2, two_arg))
    one_arg = PlutusBinary(bytes.fromhex("450100002499"))
    assert not is_valid_plutus(8, Plutus(Language.PlutusV3, one_arg))
    assert is_valid_plutus(9, Plutus(Language.PlutusV3, one_arg))


# --- devnet -------------------------------------------------------------------------


@pytest.mark.devnet
def test_devnet_script_data_hash_agrees_with_haskell() -> None:
    """A Plutus tx accepted by the devnet's Haskell nodes has the integrity hash vibe computes.

    On a ``plutus_battery.sh`` console (``VIBE_DEVNET_PLUTUS_CONSOLE``, M7.5.10's live
    battery): ``cardano-cli`` wrote body key 11 of every transaction and
    ``haskell-node-1`` accepted some of them. Through the 11.2.4 oracle,
    ``tests/plutus/ledger/test_phase2_haskell.py`` already shows the same hash.
    """
    import os

    from .ledger import plutus_devnet as P

    path = os.environ.get("VIBE_DEVNET_PLUTUS_CONSOLE")
    if not path:
        pytest.skip("VIBE_DEVNET_PLUTUS_CONSOLE is not set (held: the live battery, VNODE-571)")
    run = P.Run(P.parse_console(Path(path).read_text()))
    assert P.run_problems(run) == []
    pparams = run.pparams()
    accepted = [r for r in run.cases if r.get("outcome") == "MsgAcceptTx"]
    assert accepted
    for r in accepted:
        assert P.script_data_hash_agrees(bytes.fromhex(r["cbor"]), pparams), r["label"]
