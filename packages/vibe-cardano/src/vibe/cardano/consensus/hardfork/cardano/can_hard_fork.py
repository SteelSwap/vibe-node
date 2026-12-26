"""CanHardFork for Cardano: the era translations of the hard fork combinator.

At each era boundary the HFC translates three things into the next era:

* the **ledger state** (``translateLedgerState``): Byron → Shelley builds the
  first Shelley ``NewEpochState`` from the Byron UTxO and the Shelley genesis;
  every later boundary runs the ledger's ``translateEra``
  (``vibe.cardano.ledger.eras.<era>.translation``) on the ``NewEpochState``,
  with the next era's translation context (Alonzo and Conway genesis);
* the **protocol state** (``translateChainDepState``): the PBFT state becomes
  the first TPraos state (its last signed slot and the initial nonce); TPraos
  stays TPraos up to Alonzo; Alonzo → Babbage turns it into a ``PraosState``
  (``TranslateProto TPraos Praos``); Praos stays Praos;
* the **ledger view** of a forecast across the boundary (``crossEraForecast``).

The table entries are :class:`~vibe.cardano.consensus.hardfork.combinator.state.Translate`
values, as ``extendToSlot`` calls them: ``translate_with(epoch, state)``. The
ledger-table diffs of a translation are the LedgerDB's (plan module 6.3):
``extendToSlot`` translates the state without its tables
(``forgetLedgerTables``), and every translation here either produces no diff
(``noNewTickingDiffs``; ``upgradeTxOut`` keeps the bytes), or, from Byron, moves
the genesis UTxO into the Shelley state's tables (plan module 3.16; a non-empty
AVVM stash still raises ``ByronUTxONotTranslated``, DEFER-LOW). Dijkstra is the
upgrade track: crossing into it raises ``UnsupportedEra`` in ``extend_to_slot``
before this table is read.

Haskell (ouroboros-consensus 88ae3dbc):

* ``Ouroboros.Consensus.Cardano.CanHardFork``
  (ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/CanHardFork.hs,
  ``CHF`` below): ``hardForkEraTranslation`` (:139-174),
  ``translatePointByronToShelley`` (:322-340),
  ``translateLedgerStateByronToShelleyWrapper`` (:342-367),
  ``translateChainDepStateByronToShelley`` (:388-417),
  ``crossEraForecastByronToShelleyWrapper`` (:419-475),
  ``translateLedgerStateShelleyToAllegraWrapper`` (:481-545) and the
  Allegra..Conway wrappers (:560-711); the HFC tx measures
  ``HardForkTxMeasurePhase1 = AlonzoMeasure``, ``HardForkTxMeasurePhase2 =
  RefScriptSize`` (:135-136), ``hardForkInjTxMeasurePhase1``/``Phase2``
  (:185-231) with ``fromByteSize``/``fromTrivial`` (:295-299);
* ``Ouroboros.Consensus.Shelley.ShelleyHFC``
  (ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/ShelleyHFC.hs):
  ``translateChainDepStateAcrossShelley`` (:272-287), ``forecastAcrossShelley``
  (:300-345).

Created by plan module 3.15 (m7.3.15-hfc-era-translations); the tx measure
injections are plan module 8.9 part a (m7.8.9a-matchtx-redecode).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from vibe.cardano.consensus.byron.ledger import ByronLedgerState
from vibe.cardano.consensus.forecast import OutsideForecastRange
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, UnsupportedEra
from vibe.cardano.consensus.hardfork.combinator.state import HardForkLedgerConfig, Translate
from vibe.cardano.consensus.protocol.pbft_state import PBftState, last_signed_slot
from vibe.cardano.consensus.protocol.praos import (
    translate_chain_dep_state_from_tpraos,
    translate_ledger_view_from_tpraos,
)
from vibe.cardano.consensus.protocol.tpraos_state import (
    ChainDepState,
    PrtclState,
    TicknState,
    TPraosState,
)
from vibe.cardano.consensus.shelley.ledger import (
    ShelleyLedgerState,
    ShelleyPartialLedgerConfig,
    ShelleyTip,
    ShelleyTransitionInfo,
)
from vibe.cardano.consensus.shelley.mempool import AlonzoMeasure, ExUnitsNatural, RefScriptSize
from vibe.cardano.ledger.core.base_types import NEUTRAL_NONCE, Nonce
from vibe.cardano.ledger.core.state_codec import UndecodedTerm

__all__ = [
    "cardano_chain_dep_state_translations",
    "cardano_ledger_translations",
    "forecast_across_shelley",
    "forecast_byron_to_shelley",
    "hard_fork_inj_tx_measure_phase1",
    "hard_fork_inj_tx_measure_phase2",
    "translate_chain_dep_state_across_shelley",
    "translate_chain_dep_state_byron_to_shelley",
    "translate_ledger_state_allegra_to_mary",
    "translate_ledger_state_alonzo_to_babbage",
    "translate_ledger_state_babbage_to_conway",
    "translate_ledger_state_byron_to_shelley",
    "translate_ledger_state_mary_to_alonzo",
    "translate_ledger_state_shelley_to_allegra",
    "translate_point_byron_to_shelley",
]


# ---------------------------------------------------------------------------
# Byron -> Shelley
# ---------------------------------------------------------------------------


def translate_point_byron_to_shelley(
    point: tuple[int, bytes] | None, block_no: int | None
) -> ShelleyTip | None:
    """``translatePointByronToShelley`` (CHF:322-340).

    ``(GenesisPoint, Origin)`` is ``Origin``; ``(BlockPoint s h, NotOrigin n)``
    the tip ``(s, n, h)`` (both hashes are 32-byte Blake2b-256, so the bytes
    carry over, ``translateHeaderHashByronToShelley``); any other pair is
    Haskell's ``error "translatePointByronToShelley: invalid Byron state"``.
    """
    if point is None and block_no is None:
        return None
    if point is not None and block_no is not None:
        slot, header_hash = point
        if len(header_hash) != 32:
            raise ValueError("translatePointByronToShelley: a Byron header hash has 32 bytes")
        return ShelleyTip(slot, block_no, header_hash)
    raise ValueError("translatePointByronToShelley: invalid Byron state")


def translate_ledger_state_byron_to_shelley(
    cfg_shelley: ShelleyPartialLedgerConfig, epoch_no: int, ledger_byron: Any
) -> ShelleyLedgerState:
    """``translateLedgerStateByronToShelleyWrapper`` (CHF:342-367).

    ``SL.translateToShelleyLedgerState (toFromByronTranslationContext
    (shelleyLedgerGenesis cfgShelley)) epochNo (byronLedgerState ledgerByron)``
    with ``shelleyAfterVoting = 0``. The translated UTxO becomes table
    insertions (``valuesAsDiffs . unstowLedgerTables``): the ``NewEpochState``
    is returned with an empty UTxO and the outputs as its tables, so the
    later translations (Shelley/Allegra stows only the AVVM stash) carry them
    unchanged. An empty translated UTxO keeps ``shelley_ledger_tables =
    None`` (no diff).
    """
    from vibe.cardano.consensus.ledger.tables import unstow_ledger_tables
    from vibe.cardano.ledger.eras.shelley.api.byron_translation import (
        ByronUTxONotTranslated,
        to_from_byron_translation_context,
        translate_to_shelley_ledger_state_from_utxo,
    )

    if not isinstance(ledger_byron, ByronLedgerState):
        raise ByronUTxONotTranslated(
            f"a Byron ledger state is translated from a ByronLedgerState, got "
            f"{type(ledger_byron).__name__}"
        )
    genesis = cfg_shelley.shelley_ledger_config.shelley_ledger_genesis
    nes = translate_to_shelley_ledger_state_from_utxo(
        to_from_byron_translation_context(genesis), epoch_no, ledger_byron.cvs_utxo
    )
    tables = None
    if nes.nes_es.es_l_state.ls_utxo_state.utxos_utxo.un_utxo:
        nes, tables = unstow_ledger_tables(nes)
    return ShelleyLedgerState(
        shelley_ledger_tip=translate_point_byron_to_shelley(
            ledger_byron.ledger_tip_point(), ledger_byron.byron_ledger_tip_block_no
        ),
        shelley_ledger_state=nes,
        shelley_ledger_transition=ShelleyTransitionInfo(0),
        shelley_ledger_tables=tables,
    )


def translate_chain_dep_state_byron_to_shelley(
    tpraos_initial_nonce: Nonce, pbft_state: PBftState
) -> TPraosState:
    """``translateChainDepStateByronToShelley`` (CHF:388-417).

    The last signed slot of the PBFT window; no opcert counters; the
    evolving, candidate and epoch nonces are ``tpraosInitialNonce`` (the
    Shelley genesis hash, ``shelleyBasedInitialNonce``); the previous hash
    nonce and the lab nonce are neutral.
    """
    nonce = tpraos_initial_nonce
    return TPraosState(
        last_signed_slot(pbft_state),
        ChainDepState(
            cs_protocol=PrtclState({}, nonce, nonce),
            cs_tickn=TicknState(nonce, NEUTRAL_NONCE),
            cs_lab_nonce=NEUTRAL_NONCE,
        ),
    )


def forecast_byron_to_shelley(
    cfg_shelley: ShelleyPartialLedgerConfig, bound_slot: int, forecast_for: int, byron: Any
) -> Any:
    """``forecast`` of ``crossEraForecastByronToShelleyWrapper`` (CHF:419-475).

    Below ``maxFor = boundSlot + stabilityWindow`` (Shelley's) the ledger view
    is the initial Shelley forecast's (``forecastToTPraosLedgerView
    (mkInitialShelleyForecast ctx)``, the ledger's forecast module, m7.4.24);
    at or above it ``OutsideForecastRange`` at the Byron tip
    (``ledgerTipSlot currentByronState``). There a Byron ledger state vibe
    holds undecoded has no known tip, so it raises ``ByronUTxONotTranslated``
    rather than report ``Origin``.
    """
    globals_ = cfg_shelley.shelley_ledger_config.shelley_ledger_globals
    max_for = bound_slot + globals_.stability_window
    if forecast_for < max_for:
        raise NotImplementedError(
            "m7.4.24-tick-tickf-forecast: mkInitialShelleyForecast / forecastToTPraosLedgerView"
        )
    if not isinstance(byron, ByronLedgerState):
        from vibe.cardano.ledger.eras.shelley.api.byron_translation import (
            ByronUTxONotTranslated,
        )

        raise ByronUTxONotTranslated(
            f"the tip of a Byron ledger state is read from a ByronLedgerState, got "
            f"{type(byron).__name__}"
        )
    from vibe.cardano.network.block import ORIGIN

    tip = byron.ledger_tip_slot()
    raise OutsideForecastRange(ORIGIN if tip is None else tip, max_for, forecast_for)


# ---------------------------------------------------------------------------
# Across Shelley-based eras
# ---------------------------------------------------------------------------


def _nes_translated(st: ShelleyLedgerState, nes: Any) -> ShelleyLedgerState:
    """The state with its ``NewEpochState`` replaced; tip, transition info and tables kept."""
    return replace(st, shelley_ledger_state=nes)


def translate_ledger_state_shelley_to_allegra(
    _epoch_no: int, ls: ShelleyLedgerState
) -> ShelleyLedgerState:
    """``translateLedgerStateShelleyToAllegraWrapper`` (CHF:481-545).

    The stashed AVVM outputs are stowed as the UTxO, ``translateEra'
    NoGenesis`` returns their coin to the reserves, and they become table
    deletions. With an empty stash (no AVVM balances in the Byron genesis) the stowed UTxO
    is empty and there is nothing to delete.
    """
    from vibe.cardano.ledger.eras.allegra.translation import (
        shelley_to_allegra_avvms_to_delete,
        translate_new_epoch_state,
    )

    nes = ls.shelley_ledger_state
    avvms = shelley_to_allegra_avvms_to_delete(nes)
    us = nes.nes_es.es_l_state.ls_utxo_state
    stowed_ls = replace(nes.nes_es.es_l_state, ls_utxo_state=replace(us, utxos_utxo=avvms))
    stowed = replace(nes, nes_es=replace(nes.nes_es, es_l_state=stowed_ls))
    return _nes_translated(ls, translate_new_epoch_state(stowed))


def translate_ledger_state_allegra_to_mary(
    _epoch_no: int, ls: ShelleyLedgerState
) -> ShelleyLedgerState:
    """``translateLedgerStateAllegraToMaryWrapper`` (CHF:560-576): ``translateEra' NoGenesis``."""
    from vibe.cardano.ledger.eras.mary.translation import translate_new_epoch_state

    return _nes_translated(ls, translate_new_epoch_state(ls.shelley_ledger_state))


def translate_ledger_state_mary_to_alonzo(
    cfg_alonzo: ShelleyPartialLedgerConfig, _epoch_no: int, ls: ShelleyLedgerState
) -> ShelleyLedgerState:
    """``translateLedgerStateMaryToAlonzoWrapper`` (CHF:594-610): the Alonzo genesis as context."""
    from vibe.cardano.ledger.eras.alonzo.translation import translate_new_epoch_state

    ctx = cfg_alonzo.shelley_ledger_config.shelley_ledger_translation_context
    return _nes_translated(ls, translate_new_epoch_state(ctx, ls.shelley_ledger_state))


def translate_ledger_state_alonzo_to_babbage(
    _epoch_no: int, ls: ShelleyLedgerState
) -> ShelleyLedgerState:
    """``translateLedgerStateAlonzoToBabbageWrapper`` (CHF:632-657).

    ``transPraosLS`` (``castShelleyTip``) changes only the protocol index of
    the tip, which vibe's ``ShelleyTip`` does not carry.
    """
    from vibe.cardano.ledger.eras.babbage.translation import translate_new_epoch_state

    return _nes_translated(ls, translate_new_epoch_state(ls.shelley_ledger_state))


def translate_ledger_state_babbage_to_conway(
    cfg_conway: ShelleyPartialLedgerConfig, _epoch_no: int, ls: ShelleyLedgerState
) -> ShelleyLedgerState:
    """``translateLedgerStateBabbageToConwayWrapper`` (CHF:673-689): the Conway genesis as context."""
    from vibe.cardano.ledger.eras.conway.translation import translate_new_epoch_state

    ctx = cfg_conway.shelley_ledger_config.shelley_ledger_translation_context
    return _nes_translated(ls, translate_new_epoch_state(ctx, ls.shelley_ledger_state))


def _into_dijkstra(_epoch_no: int, _ls: Any) -> Any:
    raise UnsupportedEra("Dijkstra")


def cardano_ledger_translations(cfg: HardForkLedgerConfig) -> tuple[Translate[Any, Any], ...]:
    """``translateLedgerState hardForkEraTranslation`` with both eras' configs (CHF:139-148).

    ``cfg.per_era[i]`` is era ``i``'s partial config; the Byron/Shelley,
    Mary/Alonzo and Babbage/Conway entries read the target era's
    (``RequireBoth``), the others neither (``ignoringBoth``).
    """
    per_era = cfg.per_era
    return (
        Translate(lambda e, st: translate_ledger_state_byron_to_shelley(per_era[1], e, st)),
        Translate(translate_ledger_state_shelley_to_allegra),
        Translate(translate_ledger_state_allegra_to_mary),
        Translate(lambda e, st: translate_ledger_state_mary_to_alonzo(per_era[4], e, st)),
        Translate(translate_ledger_state_alonzo_to_babbage),
        Translate(lambda e, st: translate_ledger_state_babbage_to_conway(per_era[6], e, st)),
        Translate(_into_dijkstra),
    )[: len(cfg.shape.eras) - 1]


# ---------------------------------------------------------------------------
# Protocol states
# ---------------------------------------------------------------------------


def translate_chain_dep_state_across_shelley(from_era: int, _epoch_no: int, state: Any) -> Any:
    """``translateChainDepStateAcrossShelley`` (ShelleyHFC.hs:272-287).

    ``translateChainDepState (Proxy @(protoFrom, protoTo))``: the identity
    within TPraos (Shelley..Alonzo) and within Praos (Babbage, Conway);
    ``TranslateProto TPraos Praos`` from Alonzo to Babbage. No epoch-change
    work: ticking does that.
    """
    if from_era == CardanoEra.ALONZO:
        if not isinstance(state, TPraosState):
            raise TypeError(
                f"an Alonzo ChainDepState is a TPraosState, got {type(state).__name__}"
            )
        return translate_chain_dep_state_from_tpraos(state)
    if isinstance(state, UndecodedTerm):
        raise TypeError("an undecoded ChainDepState cannot be translated")
    return state


def cardano_chain_dep_state_translations(
    tpraos_initial_nonce: Nonce,
) -> tuple[Translate[Any, Any], ...]:
    """``translateChainDepState hardForkEraTranslation`` (CHF:157-165).

    ``tpraos_initial_nonce`` is ``tpraosInitialNonce`` of Shelley's TPraos
    parameters (the Shelley genesis hash).
    """
    return (
        Translate(
            lambda _e, st: translate_chain_dep_state_byron_to_shelley(tpraos_initial_nonce, st)
        ),
        *(
            Translate(lambda e, st, i=i: translate_chain_dep_state_across_shelley(i, e, st))
            for i in range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1)
        ),
    )


# ---------------------------------------------------------------------------
# Forecasts across Shelley-based eras
# ---------------------------------------------------------------------------


def forecast_across_shelley(
    cfg_from: ShelleyPartialLedgerConfig,
    cfg_to: ShelleyPartialLedgerConfig,
    from_era: int,
    transition_slot: int,
    forecast_for: int,
    ledger_state_from: ShelleyLedgerState,
) -> Any:
    """``forecastAcrossShelley`` (ShelleyHFC.hs:300-345).

    ``maxFor = crossEraForecastBound (ledgerTipSlot from) (boundSlot transition)
    (stabilityWindow from) (stabilityWindow to)``; below it the source era's
    forecast (``ledgerViewForecastAt``) at ``forecast_for``, translated
    (``translateLedgerView``: TPraos to Praos from Alonzo); at or above it
    ``OutsideForecastRange``. The bound and the forecast are plan module
    3.11's (``consensus.forecast``).

    ``ledgerViewForecastAt`` is the source era's protocol's instance. Only
    the Praos one is ported (3.11a): out of Shelley … Alonzo it is TPraos's
    (``forecastToTPraosLedgerView``, plan module 3.18), so inside the bound
    those eras raise ``NotImplementedError`` naming it rather than return a
    Praos view.
    """
    from vibe.cardano.consensus.forecast import cross_era_forecast_bound, ledger_view_forecast_at
    from vibe.cardano.network.block import ORIGIN

    tip = ledger_state_from.ledger_tip_slot()
    at = ORIGIN if tip is None else tip
    max_for = cross_era_forecast_bound(
        at,
        transition_slot,
        cfg_from.shelley_ledger_config.shelley_ledger_globals.stability_window,
        cfg_to.shelley_ledger_config.shelley_ledger_globals.stability_window,
    )
    if not forecast_for < max_for:
        raise OutsideForecastRange(at, max_for, forecast_for)
    if from_era <= CardanoEra.ALONZO:
        raise NotImplementedError(
            "m7.3.18-tpraos-validation: ledgerViewForecastAt (TPraos) / forecastToTPraosLedgerView"
        )
    view = ledger_view_forecast_at(cfg_from.shelley_ledger_config, ledger_state_from).forecast_for(
        forecast_for
    )
    if from_era == CardanoEra.ALONZO:
        return translate_ledger_view_from_tpraos(view)
    return view


# ---------------------------------------------------------------------------
# The HFC tx measures (CHF:135-136, 185-231, 295-299)
# ---------------------------------------------------------------------------

#: ``CardanoEras`` index 0..7 (Byron .. Dijkstra).
_CARDANO_ERA_COUNT = 8


def hard_fork_inj_tx_measure_phase1(era_index: int, m: Any) -> AlonzoMeasure:
    """``hardForkInjTxMeasurePhase1``: the era's phase-1 measure as an ``AlonzoMeasure``.

    ``fromByteSize`` for Byron, Shelley, Allegra and Mary (their measure is
    ``IgnoringOverflow ByteSize32``, vibe's ``ByteSize32``), ``id`` for Alonzo
    .. Dijkstra (already an ``AlonzoMeasure``); ``fromByteSize x =
    AlonzoMeasure x mempty`` (CHF:185-207, 295-296). Any other index is
    Haskell's empty ``nil`` case, a ``ValueError`` here.
    """
    if 0 <= era_index < 4:
        return AlonzoMeasure(m, ExUnitsNatural.zero())
    if 4 <= era_index < _CARDANO_ERA_COUNT:
        return m
    raise ValueError(f"hardForkInjTxMeasurePhase1: invalid CardanoEras index {era_index}")


def hard_fork_inj_tx_measure_phase2(era_index: int, m: Any) -> RefScriptSize:
    """``hardForkInjTxMeasurePhase2``: the era's phase-2 measure as a ``RefScriptSize``.

    ``fromTrivial`` for Byron .. Babbage (``TrivialTxMeasurePhase2``), ``id``
    for Conway and Dijkstra (already a ``RefScriptSize``); ``fromTrivial
    TrivialTxMeasurePhase2 = mempty`` (CHF:209-231, 298-299). Any other index
    is a ``ValueError``.
    """
    if 0 <= era_index < 6:
        return RefScriptSize.zero()
    if 6 <= era_index < _CARDANO_ERA_COUNT:
        return m
    raise ValueError(f"hardForkInjTxMeasurePhase2: invalid CardanoEras index {era_index}")
