"""vibe's ``upgradeTxOut`` against Haskell's on outputs with datums and scripts (plan module m7.3.15).

Each row of ``vectors/consensus/era-translation/datum_memo_probes.json`` is the
golden ``LedgerState_Alonzo`` or ``LedgerState_Babbage`` with its ``utxosUtxo``
replaced by probe outputs, and the ledger oracle's ``translate_era`` answer for
it (written by ``python -m vibe.tools.oracle.datum_memo_probe_vectors``, which
lists what each probe exercises). vibe must decode the same inputs Haskell
decodes, write the same translated state byte for byte (an inline datum keeps
its memoised, non-canonical bytes, as do native reference scripts), give the
same table diff, keep no ``UndecodedTerm``, and refuse the other inputs at the
same byte.

Haskell: ``upgradeBabbageTxOut`` (cardano-ledger 8af7a3a9,
eras/conway/impl/src/Cardano/Ledger/Conway/TxOut.hs:68-83), ``upgradeAlonzoTxOut``
(eras/babbage/impl/src/Cardano/Ledger/Babbage/TxOut.hs:233-238), ``translateDatum``
(libs/cardano-ledger-core/src/Cardano/Ledger/Plutus/Data.hs:344-350),
``translateTimelock`` (eras/allegra/impl/src/Cardano/Ledger/Allegra/Scripts.hs:214-230).
"""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "tests/conformance/vectors/consensus/era-translation/datum_memo_probes.json"
DATUM_NONCANONICAL = "d8799f180140ff"
DATUM_CANONICAL = "d879820140"
TIMELOCK_NONCANONICAL = "82019f82041a00000005ff"


def _file() -> dict:  # type: ignore[type-arg]
    if not VECTORS.exists():
        pytest.fail(
            "datum memo probe vectors not frozen "
            "(python -m vibe.tools.oracle.datum_memo_probe_vectors)"
        )
    body = json.loads(VECTORS.read_text())
    if not (ROOT / body["golden_dir"]).is_dir():
        pytest.skip("vendor/ouroboros-consensus not checked out")
    return body


@functools.cache
def _translations():  # type: ignore[no-untyped-def]
    from vibe.cardano.consensus.hardfork.cardano import can_hard_fork as chf
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration

    body = _file()
    npc = build_node_configuration(["run", "--config", str(ROOT / body["config"])]).protocol_config
    return chf.cardano_ledger_translations(
        cardano_ledger_config(read_cardano_protocol_params(npc))
    )


def _input(body: dict, row: dict) -> bytes:  # type: ignore[type-arg]
    from vibe.tools.oracle.datum_memo_probe_vectors import splice

    g = body["goldens"][row["golden"]]
    golden = (ROOT / body["golden_dir"] / row["golden"]).read_bytes()
    return splice(golden, g["utxo_at"], g["utxo_length"], bytes.fromhex(row["utxo"]))


def _translate(body: dict, row: dict, st):  # type: ignore[no-untyped-def,type-arg]
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra

    to_era = CardanoEra[row["to_era"].upper()]
    return to_era, _translations()[to_era - 1].translate_with(
        body["goldens"][row["golden"]]["epoch"], st
    )


def test_probes_record_a_pinned_image() -> None:
    from vibe.tools.oracle.ledger import PINNED_IMAGES

    oracle = _file()["oracle"]
    pins = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    assert oracle["image_id"] in pins
    assert oracle["target"] == "cardano-node 11.2.4"
    assert oracle["ops"] == ["translate_era"]


def test_probes_are_not_vacuous() -> None:
    """Both eras, both verdicts, and Haskell's output keeps the non-canonical bytes."""
    rows = _file()["rows"]
    for golden in ("LedgerState_Alonzo", "LedgerState_Babbage"):
        mine = [r for r in rows if r["golden"] == golden]
        assert any(r["ok"] for r in mine) and any(not r["ok"] for r in mine), golden
    kept = {r["name"] for r in rows if r["ok"] and DATUM_NONCANONICAL in r["ledger_state_cbor"]}
    assert {"inline_datum_noncanonical", "ref_script_inline_datum_native_noncanonical"} <= kept
    assert any(r["ok"] and TIMELOCK_NONCANONICAL in r["ledger_state_cbor"] for r in rows)
    assert not any(r["ok"] and DATUM_CANONICAL in r["ledger_state_cbor"] for r in rows)


def test_datum_memo_probes_match_haskell() -> None:
    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
    from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
    from vibe.cardano.consensus.shelley.ledger import encode_shelley_ledger_state
    from vibe.tools.oracle.era_translation_vectors import undecoded_terms, vibe_translation_diff

    body = _file()
    wrong = []
    for row in body["rows"]:
        name = f"{row['golden']}/{row['name']}"
        try:
            st = sd.decode_disk_ledger_state(_input(body, row)).current.current_state
        except DecoderErrorDeserialiseFailure as e:
            if row["ok"]:
                wrong.append(f"{name}: Haskell accepts, vibe refuses: {e}")
                continue
            # cborg's DeserialiseFailure carries the offset: "decode: DeserialiseFailure N ..."
            m = re.search(r"DeserialiseFailure (\d+)", row["error_text"])
            assert m, row["error_text"]
            if e.offset != int(m.group(1)):
                wrong.append(f"{name}: refused at byte {e.offset}, Haskell at {m.group(1)}")
            continue
        if not row["ok"]:
            wrong.append(f"{name}: Haskell refuses ({row['error_text']}), vibe accepts")
            continue
        to_era, out = _translate(body, row, st)
        if encode_shelley_ledger_state(to_era, out).hex() != row["ledger_state_cbor"]:
            wrong.append(f"{name}: translated state differs")
        diff = vibe_translation_diff(row["from_era"], st, out)
        if diff != (row["diff_inserts"], row["diff_deletes"]):
            wrong.append(
                f"{name}: diff {diff}, Haskell {row['diff_inserts'], row['diff_deletes']}"
            )
        if left := undecoded_terms(out):
            wrong.append(f"{name}: undecoded terms left at {[p for p, _ in left]}")
    assert not wrong, "\n".join(wrong)


def test_canonicalised_datum_is_caught() -> None:
    """Mutation: an ``upgradeTxOut`` that re-encoded the datum canonically would differ."""
    from dataclasses import replace

    from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
    from vibe.cardano.consensus.shelley.ledger import encode_shelley_ledger_state
    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.tx_out import CompactTxOut

    body = _file()
    row = next(r for r in body["rows"] if r["name"] == "inline_datum_noncanonical")
    st = sd.decode_disk_ledger_state(_input(body, row)).current.current_state
    to_era, out = _translate(body, row, st)
    nes = out.shelley_ledger_state
    us = nes.nes_es.es_l_state.ls_utxo_state
    noncanonical = bytes([len(DATUM_NONCANONICAL) // 2]) + bytes.fromhex(DATUM_NONCANONICAL)
    canonical = bytes([len(DATUM_CANONICAL) // 2]) + bytes.fromhex(DATUM_CANONICAL)
    mutated = {
        k: CompactTxOut(v.mempack().replace(noncanonical, canonical))
        for k, v in us.utxos_utxo.un_utxo.items()
    }
    assert mutated != us.utxos_utxo.un_utxo
    us2 = replace(us, utxos_utxo=UTxO(mutated))
    nes2 = replace(
        nes,
        nes_es=replace(nes.nes_es, es_l_state=replace(nes.nes_es.es_l_state, ls_utxo_state=us2)),
    )
    enc = encode_shelley_ledger_state(to_era, replace(out, shelley_ledger_state=nes2)).hex()
    assert enc != row["ledger_state_cbor"]
    assert encode_shelley_ledger_state(to_era, out).hex() == row["ledger_state_cbor"]
