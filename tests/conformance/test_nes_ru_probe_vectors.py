"""vibe's typed ``nesRu`` codecs against Haskell's verdicts on altered terms (M7.4.15a).

Each row of ``vectors/consensus/era-translation/nes_ru_probes.json`` is the golden
``LedgerState_Babbage`` with its ``nesRu`` replaced by a probe, and the ledger
oracle's ``translate_era`` answer for it (written by
``python -m vibe.tools.oracle.nes_ru_probe_vectors``, which lists what each probe
exercises). vibe must decode the same inputs Haskell decodes and write the same
translated Conway state, and refuse the others at the same byte.

Haskell: ``Cardano.Ledger.Shelley.RewardUpdate`` (cardano-ledger 8af7a3a9,
RewardUpdate.hs:89-355), read by ``decodeDisk`` at Babbage's version and written
at Conway's.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "tests/conformance/vectors/consensus/era-translation/nes_ru_probes.json"


def _file() -> dict:  # type: ignore[type-arg]
    if not VECTORS.exists():
        pytest.fail(
            "nesRu probe vectors not frozen (python -m vibe.tools.oracle.nes_ru_probe_vectors)"
        )
    body = json.loads(VECTORS.read_text())
    if not (ROOT / body["golden_dir"]).is_dir():
        pytest.skip("vendor/ouroboros-consensus not checked out")
    return body


def test_probes_record_a_pinned_image() -> None:
    from vibe.tools.oracle.ledger import PINNED_IMAGES

    oracle = _file()["oracle"]
    pins = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    assert oracle["image_id"] in pins
    assert oracle["target"] == "cardano-node 11.2.4"
    assert oracle["ops"] == ["translate_era"]


def test_probes_cover_both_verdicts_and_complete() -> None:
    rows = _file()["rows"]
    assert any(r["ok"] for r in rows) and any(not r["ok"] for r in rows)
    assert any(r["ok"] and r["name"].startswith("complete") for r in rows)


def test_nes_ru_probes_match_haskell() -> None:
    from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
    from vibe.cardano.consensus.hardfork.cardano import can_hard_fork as chf
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
    from vibe.cardano.consensus.shelley.ledger import encode_shelley_ledger_state
    from vibe.cardano.node.cardano_config import build_node_configuration
    from vibe.tools.oracle.nes_ru_probe_vectors import splice

    body = _file()
    golden = (ROOT / body["golden_dir"] / body["golden"]).read_bytes()
    npc = build_node_configuration(["run", "--config", str(ROOT / body["config"])]).protocol_config
    translate = chf.cardano_ledger_translations(
        cardano_ledger_config(read_cardano_protocol_params(npc))
    )[CardanoEra.CONWAY - 1]
    wrong = []
    for row in body["rows"]:
        data = splice(
            golden, body["nes_ru_at"], body["nes_ru_length"], bytes.fromhex(row["nes_ru"])
        )
        try:
            st = sd.decode_disk_ledger_state(data).current.current_state
        except DecoderErrorDeserialiseFailure as e:
            if row["ok"]:
                wrong.append(f"{row['name']}: Haskell accepts, vibe refuses: {e}")
                continue
            # cborg's DeserialiseFailure carries the offset: "decode: DeserialiseFailure N ..."
            m = re.search(r"DeserialiseFailure (\d+)", row["error_text"])
            assert m, row["error_text"]
            if e.offset != int(m.group(1)):
                wrong.append(f"{row['name']}: refused at byte {e.offset}, Haskell at {m.group(1)}")
            continue
        if not row["ok"]:
            wrong.append(f"{row['name']}: Haskell refuses ({row['error_text']}), vibe accepts")
            continue
        out = translate.translate_with(body["epoch"], st)
        if encode_shelley_ledger_state(CardanoEra.CONWAY, out).hex() != row["ledger_state_cbor"]:
            wrong.append(f"{row['name']}: translated Conway state differs")
    assert not wrong, "\n".join(wrong)
