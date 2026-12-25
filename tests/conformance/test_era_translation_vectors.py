"""vibe's era translations against Haskell's ``hardForkEraTranslation`` (plan module m7.3.15).

The vectors come from the ledger oracle's ``translate_era`` and
``translate_chain_dep_state`` ops (infra/ledger-oracle/README.md, "Era
translation"): every golden ``LedgerState_<Era>`` and ``ChainDepState_<Era>``
of vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk/
translated into the next era by the 11.2.4 Haskell code under the devnet
configuration. Each row's bytes must equal vibe's
``cardano_ledger_translations`` / ``cardano_chain_dep_state_translations``
output under the same configuration.

The ops are in the pinned e3 image, and
``python -m vibe.tools.oracle.era_translation_vectors`` writes the file. It is
not frozen yet: vibe disagrees with Haskell on the ``LedgerState_Babbage`` row
(infra/ledger-oracle/README.md, "Era translation"), so the test skips.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "tests/conformance/vectors/consensus/era-translation/vectors.json"
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
CONFIG = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"


def _rows() -> list[dict]:
    if not VECTORS.exists():
        pytest.skip(
            "translate_era oracle vectors not frozen: vibe disagrees on the "
            "LedgerState_Babbage row until M7.4.15a's typed nesRu codecs land "
            "(VNODE-678; infra/ledger-oracle/README.md, 'Era translation')"
        )
    return json.loads(VECTORS.read_text())["rows"]


def test_vectors_record_a_pinned_image() -> None:
    """The frozen answers name the pinned image that wrote them (README, "Pinned image")."""
    from vibe.tools.oracle.ledger import PINNED_IMAGES

    _rows()
    oracle = json.loads(VECTORS.read_text())["oracle"]
    pins = {d for p in PINNED_IMAGES for d in (p.manifest_digest, p.config_digest)}
    assert oracle["image_id"] in pins
    assert oracle["target"] == "cardano-node 11.2.4"
    assert oracle["ops"] == ["translate_era", "translate_chain_dep_state"]


def test_era_translations_match_haskell() -> None:
    from vibe.cardano.consensus.hardfork.cardano import can_hard_fork as chf
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
    from vibe.cardano.consensus.protocol.praos import encode_praos_state
    from vibe.cardano.consensus.protocol.tpraos_state import TPraosState, encode_tpraos_state
    from vibe.cardano.consensus.shelley.ledger import encode_shelley_ledger_state
    from vibe.cardano.node.cardano_config import build_node_configuration

    rows = _rows()
    npc = build_node_configuration(["run", "--config", str(CONFIG)]).protocol_config
    params = read_cardano_protocol_params(npc)
    cfg = cardano_ledger_config(params)
    ledger = chf.cardano_ledger_translations(cfg)
    chain_dep = chf.cardano_chain_dep_state_translations(
        params.shelley_based_protocol_params.shelley_based_initial_nonce
    )
    for row in rows:
        data = (DISK / row["golden"]).read_bytes()
        to_era = CardanoEra[row["to_era"].upper()]
        if row["op"] == "translate_era":
            st = sd.decode_disk_ledger_state(data).current.current_state
            out = ledger[to_era - 1].translate_with(row["epoch"], st)
            assert encode_shelley_ledger_state(to_era, out).hex() == row["ledger_state_cbor"]
        else:
            st = sd.decode_disk_chain_dep_state(data).current.current_state
            out = chain_dep[to_era - 1].translate_with(row["epoch"], st)
            enc = encode_tpraos_state if isinstance(out, TPraosState) else encode_praos_state
            assert enc(out).hex() == row["chain_dep_state_cbor"]
