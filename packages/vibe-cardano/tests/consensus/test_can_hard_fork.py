"""The Cardano era translations (plan module 3.15) on Haskell-produced states.

Inputs are the consensus golden files
(vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk/):
``ChainDepState_<Era>`` and ``LedgerState_<Era>``, written by the Haskell
encoders. The expected values follow the Haskell definitions named in each
test; the byte-for-byte comparison with Haskell's own translation needs the
``translate_era`` oracle op (tests/conformance/test_era_translation_vectors.py).

Haskell: ``Ouroboros.Consensus.Cardano.CanHardFork`` (CHF),
``Ouroboros.Consensus.Shelley.ShelleyHFC``, ``Ouroboros.Consensus.Protocol.Praos``
(``TranslateProto``, Praos.hs:760-789), and the ledger's ``translateEra``
instances.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from vibe.cardano.consensus.byron.ledger import ByronLedgerState
from vibe.cardano.consensus.forecast import OutsideForecastRange
from vibe.cardano.consensus.hardfork.cardano import can_hard_fork as chf
from vibe.cardano.consensus.hardfork.cardano.eras import DIJKSTRA_ERA_INDEX, CardanoEra
from vibe.cardano.consensus.hardfork.cardano.node import cardano_ledger_config
from vibe.cardano.consensus.hardfork.cardano.protocol_params import (
    read_cardano_protocol_params,
)
from vibe.cardano.consensus.hardfork.combinator import serialise_disk as sd
from vibe.cardano.consensus.protocol.pbft_state import PBftState, last_signed_slot
from vibe.cardano.consensus.protocol.praos import PraosState
from vibe.cardano.consensus.protocol.tpraos_state import TPraosState
from vibe.cardano.consensus.shelley.ledger import (
    ShelleyTip,
    decode_shelley_ledger_state,
    encode_shelley_ledger_state,
)
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE, Nonce
from vibe.cardano.ledger.eras.alonzo.pparams import AlonzoPParams
from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState
from vibe.cardano.ledger.eras.conway.state.cert_state import ConwayCertState
from vibe.cardano.ledger.eras.shelley.governance import ShelleyGovState
from vibe.cardano.node.cardano_config import build_node_configuration

ROOT = Path(__file__).resolve().parents[4]
DISK = ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano/disk"
CONFIG = ROOT / "tests/conformance/vectors/ledger/devnet-conway/env/configuration.yaml"
ERAS = ["Shelley", "Allegra", "Mary", "Alonzo", "Babbage"]


def _golden(name: str) -> bytes:
    path = DISK / name
    if not path.exists():
        pytest.skip("vendor/ouroboros-consensus not checked out")
    return path.read_bytes()


def _cfg():  # noqa: ANN202
    if not CONFIG.exists():
        pytest.skip(f"not checked out: {CONFIG.relative_to(ROOT)}")
    npc = build_node_configuration(["run", "--config", str(CONFIG)]).protocol_config
    return cardano_ledger_config(read_cardano_protocol_params(npc))


def _chain_dep(era: str):  # noqa: ANN202
    return sd.decode_disk_chain_dep_state(_golden(f"ChainDepState_{era}")).current.current_state


def _ledger(era: str):  # noqa: ANN202
    return sd.decode_disk_ledger_state(_golden(f"LedgerState_{era}")).current.current_state


# ---------------------------------------------------------------------------
# Protocol states
# ---------------------------------------------------------------------------


def test_tpraos_to_praos_of_the_alonzo_golden() -> None:
    """``translateChainDepState`` of ``TranslateProto (TPraos c) (Praos c)`` (Praos.hs:769-786)."""
    st = _chain_dep("Alonzo")
    assert isinstance(st, TPraosState)
    out = chf.translate_chain_dep_state_across_shelley(CardanoEra.ALONZO, 0, st)
    cds = st.tpraos_state_chain_dep_state
    assert out == PraosState(
        praos_state_last_slot=st.tpraos_state_last_slot,
        praos_state_ocert_counters=cds.cs_protocol.prtcl_ocert_counters,
        praos_state_evolving_nonce=cds.cs_protocol.prtcl_evolving_nonce,
        praos_state_candidate_nonce=cds.cs_protocol.prtcl_candidate_nonce,
        praos_state_epoch_nonce=cds.cs_tickn.tickn_state_epoch_nonce,
        praos_state_previous_epoch_nonce=cds.cs_tickn.tickn_state_epoch_nonce,
        praos_state_lab_nonce=cds.cs_lab_nonce,
        praos_state_last_epoch_block_nonce=cds.cs_tickn.tickn_state_prev_hash_nonce,
    )


@pytest.mark.parametrize("era", ["Shelley", "Allegra", "Mary"])
def test_tpraos_states_cross_tpraos_boundaries_unchanged(era: str) -> None:
    """Within TPraos, ``translateChainDepState`` is the identity (ShelleyHFC.hs:272-287)."""
    st = _chain_dep(era)
    assert isinstance(st, TPraosState)
    assert chf.translate_chain_dep_state_across_shelley(CardanoEra[era.upper()], 0, st) is st


def test_praos_state_crosses_into_conway_unchanged() -> None:
    st = _chain_dep("Babbage")
    assert isinstance(st, PraosState)
    assert chf.translate_chain_dep_state_across_shelley(CardanoEra.BABBAGE, 0, st) is st


def test_byron_to_shelley_chain_dep_state_of_the_byron_golden() -> None:
    """``translateChainDepStateByronToShelley`` (CHF:388-417) of the golden PBFT state."""
    pbft = _chain_dep("Byron")
    assert isinstance(pbft, PBftState)
    nonce = Nonce(bytes(range(32)))
    out = chf.translate_chain_dep_state_byron_to_shelley(nonce, pbft)
    assert out.tpraos_state_last_slot == last_signed_slot(pbft) == 4
    cds = out.tpraos_state_chain_dep_state
    assert cds.cs_protocol.prtcl_ocert_counters == {}
    assert cds.cs_protocol.prtcl_evolving_nonce == nonce
    assert cds.cs_protocol.prtcl_candidate_nonce == nonce
    assert cds.cs_tickn.tickn_state_epoch_nonce == nonce
    assert cds.cs_tickn.tickn_state_prev_hash_nonce == NEUTRAL_NONCE
    assert cds.cs_lab_nonce == NEUTRAL_NONCE


def test_chain_dep_table_has_one_entry_per_boundary() -> None:
    table = chf.cardano_chain_dep_state_translations(NEUTRAL_NONCE)
    assert len(table) == DIJKSTRA_ERA_INDEX
    alonzo = _chain_dep("Alonzo")
    assert isinstance(table[CardanoEra.ALONZO].translate_with(0, alonzo), PraosState)


# ---------------------------------------------------------------------------
# Ledger states
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("index", range(len(ERAS)))
def test_golden_ledger_state_translates_and_reencodes(index: int) -> None:
    """Every golden state crosses into the next era, and the result is a valid next-era state."""
    era = ERAS[index]
    src = _ledger(era)
    table = chf.cardano_ledger_translations(_cfg())
    out = table[index + 1].translate_with(src.shelley_ledger_state.nes_el + 1, src)
    nxt = CardanoEra(index + 2)
    assert out.shelley_ledger_tip == src.shelley_ledger_tip
    assert out.shelley_ledger_transition == src.shelley_ledger_transition
    assert out.shelley_ledger_state.stashed_avvm_addresses is None
    raw = encode_shelley_ledger_state(nxt, out)
    assert encode_shelley_ledger_state(nxt, decode_shelley_ledger_state(nxt, raw)) == raw
    gov = out.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    assert isinstance(gov, ConwayGovState if nxt == CardanoEra.CONWAY else ShelleyGovState)


def test_mary_to_alonzo_upgrades_the_golden_pparams() -> None:
    """``upgradeAlonzoPParams`` (Alonzo/PParams.hs): the Alonzo genesis supplies the new fields."""
    cfg = _cfg()
    src = _ledger("Mary")
    out = chf.cardano_ledger_translations(cfg)[CardanoEra.MARY].translate_with(0, src)
    gov = out.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    pp = gov.sgs_cur_pparams
    assert isinstance(pp, AlonzoPParams)
    ag = cfg.per_era[CardanoEra.ALONZO].shelley_ledger_config.shelley_ledger_translation_context
    assert pp.app_coins_per_u_tx_o_word.un_coin_per_word == ag.ag_coins_per_utxo_word
    assert pp.app_max_collateral_inputs == ag.ag_max_collateral_inputs


def test_alonzo_to_babbage_derives_coins_per_byte() -> None:
    """``upgradeBabbagePParams``: ``coinsPerUTxOByte = coinsPerUTxOWord div 8``, d and eE dropped."""
    src = _ledger("Alonzo")
    gov_in = chf.translate_ledger_state_alonzo_to_babbage(0, src)
    out = gov_in.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    from vibe.cardano.ledger.eras.shelley._translation import shelley_gov_state_of

    before = shelley_gov_state_of(
        src.shelley_ledger_state.nes_es.es_l_state.ls_utxo_state.utxos_gov_state, "Alonzo"
    )
    pp = out.sgs_cur_pparams
    assert isinstance(pp, BabbagePParams)
    word = before.sgs_cur_pparams.app_coins_per_u_tx_o_word.un_coin_per_word.un_coin
    assert pp.bpp_coins_per_u_tx_o_byte.un_coin_per_byte.un_compact_coin == word // 8
    assert pp.bpp_protocol_version == before.sgs_cur_pparams.app_protocol_version
    assert not hasattr(pp, "bpp_d")


def test_babbage_to_conway_takes_the_genesis_governance() -> None:
    """``translateGovState`` and ``translateCertState`` (Conway/Translation.hs)."""
    cfg = _cfg()
    src = _ledger("Babbage")
    out = chf.cardano_ledger_translations(cfg)[CardanoEra.BABBAGE].translate_with(0, src)
    ctx = cfg.per_era[CardanoEra.CONWAY].shelley_ledger_config.shelley_ledger_translation_context
    ls = out.shelley_ledger_state.nes_es.es_l_state
    gov = ls.ls_utxo_state.utxos_gov_state
    assert gov.cgs_committee == ctx.cg_committee
    assert gov.cgs_constitution == ctx.cg_constitution
    assert (
        gov.cgs_cur_pparams.cpp_d_rep_deposit.un_compact_coin
        == ctx.cg_upgrade_pparams.drep_deposit.un_coin
    )
    assert isinstance(ls.ls_cert_state, ConwayCertState)
    assert ls.ls_cert_state.conway_cert_v_state.vs_dreps == {}


# ---------------------------------------------------------------------------
# Byron -> Shelley
# ---------------------------------------------------------------------------


def test_translate_point_byron_to_shelley() -> None:
    """``translatePointByronToShelley`` (CHF:322-340)."""
    h = bytes(32)
    assert chf.translate_point_byron_to_shelley(None, None) is None
    assert chf.translate_point_byron_to_shelley((7, h), 3) == ShelleyTip(7, 3, h)
    with pytest.raises(ValueError, match="invalid Byron state"):
        chf.translate_point_byron_to_shelley(None, 3)
    with pytest.raises(ValueError, match="invalid Byron state"):
        chf.translate_point_byron_to_shelley((7, h), None)


def test_forecast_byron_to_shelley_outside_the_range() -> None:
    """At or past ``boundSlot + stabilityWindow`` the forecast is ``OutsideForecastRange`` (CHF:450-475)."""
    cfg = _cfg()
    shelley = cfg.per_era[CardanoEra.SHELLEY]
    window = shelley.shelley_ledger_config.shelley_ledger_globals.stability_window
    byron = ByronLedgerState(
        byron_ledger_tip_block_no=2, cvs_last_slot=9, cvs_previous_hash=bytes(32)
    )
    with pytest.raises(OutsideForecastRange) as info:
        chf.forecast_byron_to_shelley(shelley, 100, 100 + window, byron)
    assert info.value == OutsideForecastRange(9, 100 + window, 100 + window)


def test_forecast_byron_to_shelley_refuses_an_undecoded_byron_tip() -> None:
    """``outsideForecastAt = ledgerTipSlot``: an undecoded Byron state has no tip to report."""
    from vibe.cardano.ledger.core.state_codec import UndecodedTerm
    from vibe.cardano.ledger.eras.shelley.api.byron_translation import ByronUTxONotTranslated

    cfg = _cfg()
    shelley = cfg.per_era[CardanoEra.SHELLEY]
    window = shelley.shelley_ledger_config.shelley_ledger_globals.stability_window
    undecoded = UndecodedTerm("m7.4.27-byron-ledger-pbft", b"\x80")
    with pytest.raises(ByronUTxONotTranslated):
        chf.forecast_byron_to_shelley(shelley, 100, 100 + window, undecoded)


@pytest.mark.parametrize(
    ("era", "index"),
    [("Shelley", CardanoEra.SHELLEY), ("Mary", CardanoEra.MARY), ("Alonzo", CardanoEra.ALONZO)],
)
def test_forecast_across_shelley_out_of_a_tpraos_era_waits_for_3_18(
    era: str, index: CardanoEra
) -> None:
    """Inside the bound, ``ledgerViewForecastAt`` is the TPraos instance (ShelleyHFC.hs:315-336).

    Only the Praos instance is ported (3.11a). Out of a TPraos era the forecast
    names its owner rather than answer with a Praos-shaped view.
    """
    cfg = _cfg()
    st = _ledger(era)
    tip = st.ledger_tip_slot()
    assert tip is not None
    with pytest.raises(NotImplementedError, match="m7.3.18-tpraos-validation"):
        chf.forecast_across_shelley(
            cfg.per_era[index], cfg.per_era[index + 1], index, tip + 1, tip, st
        )


def test_forecast_across_shelley_outside_the_range() -> None:
    """At or past ``crossEraForecastBound`` the answer is ``OutsideForecastRange`` (ShelleyHFC.hs:317-324)."""
    cfg = _cfg()
    st = _ledger("Alonzo")
    tip = st.ledger_tip_slot()
    assert tip is not None
    frm, to = cfg.per_era[CardanoEra.ALONZO], cfg.per_era[CardanoEra.BABBAGE]
    window_to = to.shelley_ledger_config.shelley_ledger_globals.stability_window
    transition = tip + 1
    max_for = transition + window_to  # succ(tip) is not before the transition
    with pytest.raises(OutsideForecastRange) as info:
        chf.forecast_across_shelley(frm, to, CardanoEra.ALONZO, transition, max_for, st)
    assert info.value == OutsideForecastRange(tip, max_for, max_for)


@pytest.mark.xfail(
    raises=NotImplementedError,
    strict=True,
    reason="emptySnapShots is plan module m7.4.13's (ledger.core.state.snapshots)",
)
def test_byron_genesis_state_crosses_into_shelley() -> None:
    """``translateToShelleyLedgerState`` of an empty Byron ledger (a Byron genesis with no balances)."""
    cfg = _cfg()
    out = chf.translate_ledger_state_byron_to_shelley(
        cfg.per_era[CardanoEra.SHELLEY], 0, ByronLedgerState()
    )
    assert out.shelley_ledger_tip is None
    assert dataclasses.replace(out).shelley_ledger_transition.shelley_after_voting == 0
