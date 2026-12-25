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
``python -m vibe.tools.oracle.era_translation_vectors`` writes the file (frozen
by M7.4.15a, VNODE-678, once the typed ``nesRu`` codecs let the
``LedgerState_Babbage`` row re-encode the pulsing reward update at Conway's
version, as Haskell does).

Beyond the bytes, each ``translate_era`` row is checked two more ways (the E3
review's asks, VNODE-530, closing BHFC-5 and BHFC-9):

* its ``diff_inserts`` / ``diff_deletes`` equal the UTxO table diff vibe's
  translation implies (``vibe_translation_diff``: Byron→Shelley inserts the
  translated UTxO, Shelley→Allegra deletes the AVVM stash, every other boundary
  is ``noNewTickingDiffs``);
* the translated state holds no ``UndecodedTerm`` (``undecoded_terms``): a term
  kept undecoded across the boundary would be written back at the source era's
  version, where Haskell re-encodes it at the target's. The chain-dependent
  translations are walked the same way.
"""

from __future__ import annotations

import functools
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
            "translate_era oracle vectors not frozen "
            "(python -m vibe.tools.oracle.era_translation_vectors)"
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


@functools.cache
def _translations():  # type: ignore[no-untyped-def]
    from vibe.cardano.consensus.hardfork.cardano import can_hard_fork as chf
    from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
    from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
        read_cardano_protocol_params,
    )
    from vibe.cardano.node.cardano_config import build_node_configuration

    npc = build_node_configuration(["run", "--config", str(CONFIG)]).protocol_config
    params = read_cardano_protocol_params(npc)
    ledger = chf.cardano_ledger_translations(cardano_ledger_config(params))
    chain_dep = chf.cardano_chain_dep_state_translations(
        params.shelley_based_protocol_params.shelley_based_initial_nonce
    )
    return ledger, chain_dep


def _translated(row: dict):  # type: ignore[no-untyped-def,type-arg]
    """``(input, output)`` of vibe's translation of the row's golden state."""
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
    from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd

    ledger, chain_dep = _translations()
    data = (DISK / row["golden"]).read_bytes()
    to_era = CardanoEra[row["to_era"].upper()]
    if row["op"] == "translate_era":
        st = sd.decode_disk_ledger_state(data).current.current_state
        return st, ledger[to_era - 1].translate_with(row["epoch"], st)
    st = sd.decode_disk_chain_dep_state(data).current.current_state
    return st, chain_dep[to_era - 1].translate_with(row["epoch"], st)


def test_translation_diff_counts_match_haskell() -> None:
    """``diff_inserts`` / ``diff_deletes`` of every ``translate_era`` row (BHFC-5)."""
    from vibe.tools.oracle.era_translation_vectors import vibe_translation_diff

    rows = [r for r in _rows() if r["op"] == "translate_era"]
    assert len(rows) == 5
    for row in rows:
        before, after = _translated(row)
        assert vibe_translation_diff(row["from_era"], before, after) == (
            row["diff_inserts"],
            row["diff_deletes"],
        ), row["golden"]


def test_translation_diff_mutations() -> None:
    """The diff helper reads the branch's own source: AVVM stash, translated UTxO, tables."""
    from dataclasses import replace

    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.state_codec import UndecodedTerm
    from vibe.tools.oracle.era_translation_vectors import vibe_translation_diff

    row = next(r for r in _rows() if r["golden"] == "LedgerState_Shelley")
    before, after = _translated(row)
    nes = before.shelley_ledger_state
    # Shelley's stash as decoded from disk (UndecodedTerm), with two outputs.
    two = UndecodedTerm("m7.1.8-value-txout", bytes.fromhex("a28200000082010000"))
    stashed = replace(before, shelley_ledger_state=replace(nes, stashed_avvm_addresses=two))
    assert vibe_translation_diff("shelley", stashed, after) == (0, 2)
    # Byron→Shelley inserts the translated state's UTxO.
    allegra = next(r for r in _rows() if r["golden"] == "LedgerState_Allegra")
    _, with_utxo = _translated(allegra)
    n = len(with_utxo.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo)
    assert n == 1
    assert vibe_translation_diff("byron", None, with_utxo) == (1, 0)
    # The same UTxO unstowed into the tables (what 3.16's Byron→Shelley returns)
    # is still one insert.
    from vibe.cardano.consensus.ledger.tables import unstow_ledger_tables

    emptied, tables = unstow_ledger_tables(with_utxo.shelley_ledger_state)
    unstowed = replace(with_utxo, shelley_ledger_state=emptied, shelley_ledger_tables=tables)
    assert vibe_translation_diff("byron", None, unstowed) == (1, 0)
    assert vibe_translation_diff("shelley", before, after) == (0, 0)
    empty = replace(before, shelley_ledger_state=replace(nes, stashed_avvm_addresses=UTxO({})))
    assert vibe_translation_diff("shelley", empty, after) == (0, 0)
    # noNewTickingDiffs: a translation that touched the tables is caught.
    moved = replace(with_utxo, shelley_ledger_tables=object())
    with pytest.raises(AssertionError, match="noNewTickingDiffs"):
        vibe_translation_diff("allegra", with_utxo, moved)


def test_translated_states_hold_no_undecoded_terms() -> None:
    """No ``UndecodedTerm`` survives a translation (BHFC-9).

    The inputs hold some (the gov state, which every ledger translation types
    first), so the walk is not vacuous. Shelley's ``stashedAVVMAddresses``
    is no longer one: M7.1.8 decodes it as a typed ``UTxO ShelleyEra``.
    """
    from vibe.tools.oracle.era_translation_vectors import undecoded_terms

    seen_in_inputs = 0
    for row in _rows():
        before, after = _translated(row)
        seen_in_inputs += len(undecoded_terms(before))
        left = undecoded_terms(after)
        passthrough = {bytes(t.raw) for _, t in undecoded_terms(before)}
        assert not left, f"{row['golden']} → {row['to_era']}: " + ", ".join(
            f"{p} ({t.owner}{', passed through' if bytes(t.raw) in passthrough else ''})"
            for p, t in left
        )
    assert seen_in_inputs >= 5


def test_undecoded_walk_mutation() -> None:
    """An ``UndecodedTerm`` put back into a translated state is found, at its path."""
    from dataclasses import replace

    from vibe.cardano.ledger.eras.shelley.ledger_state_codec import UndecodedGovState
    from vibe.tools.oracle.era_translation_vectors import undecoded_terms

    row = next(r for r in _rows() if r["golden"] == "LedgerState_Babbage")
    _, after = _translated(row)
    nes = after.shelley_ledger_state
    us = nes.nes_es.es_l_state.ls_utxo_state
    gov = UndecodedGovState("m7.4.3-conway-gov-types", b"\x80")
    us2 = replace(us, utxos_gov_state=gov)
    nes2 = replace(
        nes,
        nes_es=replace(nes.nes_es, es_l_state=replace(nes.nes_es.es_l_state, ls_utxo_state=us2)),
    )
    found = undecoded_terms(replace(after, shelley_ledger_state=nes2))
    assert [p for p, _ in found] == [
        "state.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state"
    ]
    # A term held in a read-only map (the ``MappingProxyType`` maps the state is
    # built from) is found too: a walk over ``dict`` only would miss it.
    from types import MappingProxyType

    from vibe.cardano.ledger.core.state.utxo import UTxO
    from vibe.cardano.ledger.core.state_codec import UndecodedTerm

    term = UndecodedTerm("m7.1.8-value-txout", b"\x80")
    utxo = UTxO(MappingProxyType({**dict(us.utxos_utxo.un_utxo), "probe": term}))
    us3 = replace(us, utxos_utxo=utxo)
    nes3 = replace(
        nes,
        nes_es=replace(nes.nes_es, es_l_state=replace(nes.nes_es.es_l_state, ls_utxo_state=us3)),
    )
    found = undecoded_terms(replace(after, shelley_ledger_state=nes3))
    assert [p for p, _ in found] == [
        "state.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo['probe']"
    ]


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
