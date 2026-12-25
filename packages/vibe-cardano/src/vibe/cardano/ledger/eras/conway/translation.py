"""Cardano.Ledger.Conway.Translation -- ``translateEra`` from Babbage to Conway.

The translation context is the Conway genesis (``ConwayGenesis``):

* parameters: ``upgradePParams cgUpgradePParams`` (``upgradeConwayPParams``,
  below), for the current, previous and future parameters;
* governance: ``emptyGovState`` with those parameters, ``SJust cgCommittee``
  and ``cgConstitution`` (``translateGovState``); the Babbage proposals are
  dropped;
* cert state: ``def`` with the ``DState`` (accounts become ``ConwayAccounts``:
  balance, deposit, ``strictMaybeToMaybe`` pool, no DRep; the pointers are
  dropped) and the ``PState`` (``coerce``); the ``VState`` is ``def``;
* instant stake: ``ConwayInstantStake . sisCredentialStake`` (the pointer
  stake is dropped);
* ``nesEs`` gets a completed DRep pulser: ``setCompleteDRepPulsingState def
  ratifyState`` with ``ratifyState = def & rsEnactStateL .~ mkEnactState``
  of the translated gov state.

Haskell: vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Translation.hs;
``upgradeConwayPParams`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:1098-1148);
``setCompleteDRepPulsingState``
(vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Governance.hs:449).

Created by plan module 3.15 (m7.3.15-hfc-era-translations).
"""

from __future__ import annotations

import dataclasses
from typing import Any

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.plutus.cost_models import (
    CostModelsUpdate,
    mk_cost_models,
    update_cost_models,
)
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.state.cert_state import CommitteeState, DState
from vibe.cardano.ledger.core.translation import (
    translate_epoch_state,
    translate_utxo_state,
)
from vibe.cardano.ledger.core.translation import (
    translate_new_epoch_state as _translate_nes,
)
from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import DRComplete, PulsingSnapshot
from vibe.cardano.ledger.eras.conway.governance.enact import RatifyState
from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState, mk_enact_state
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.cert_state import ConwayCertState
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.conway.state.vstate import VState
from vibe.cardano.ledger.eras.shelley._translation import shelley_gov_state_of
from vibe.cardano.ledger.eras.shelley.governance import translate_future_pparams
from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState
from vibe.cardano.ledger.eras.shelley.state import ShelleyCertState, ShelleyInstantStake

__all__ = [
    "translate_cert_state",
    "translate_d_state",
    "translate_gov_state",
    "translate_new_epoch_state",
    "upgrade_conway_pparams",
]


def upgrade_conway_pparams(up: Any, pp: BabbagePParams) -> ConwayPParams:
    """``upgradeConwayPParams`` at ``f = Identity``; ``up`` is the genesis ``UpgradeConwayPParams``.

    The Babbage fields are kept; the PlutusV3 cost model is added with
    ``updateCostModels``; the governance parameters come from ``up``, the two
    deposits through ``asCompactCoinHKD`` (``compactCoinOrError``: a ``Coin``
    outside ``Word64`` is an error, as :class:`CompactCoin` checks).
    """
    return ConwayPParams(
        cpp_tx_fee_per_byte=pp.bpp_tx_fee_per_byte,
        cpp_tx_fee_fixed=pp.bpp_tx_fee_fixed,
        cpp_max_b_b_size=pp.bpp_max_b_b_size,
        cpp_max_tx_size=pp.bpp_max_tx_size,
        cpp_max_b_h_size=pp.bpp_max_b_h_size,
        cpp_key_deposit=pp.bpp_key_deposit,
        cpp_pool_deposit=pp.bpp_pool_deposit,
        cpp_e_max=pp.bpp_e_max,
        cpp_n_opt=pp.bpp_n_opt,
        cpp_a0=pp.bpp_a0,
        cpp_rho=pp.bpp_rho,
        cpp_tau=pp.bpp_tau,
        cpp_protocol_version=pp.bpp_protocol_version,
        cpp_min_pool_cost=pp.bpp_min_pool_cost,
        cpp_coins_per_u_tx_o_byte=pp.bpp_coins_per_u_tx_o_byte,
        cpp_cost_models=update_cost_models(
            pp.bpp_cost_models,
            CostModelsUpdate(mk_cost_models({Language.PlutusV3: up.plutus_v3_cost_model})),
        ),
        cpp_prices=pp.bpp_prices,
        cpp_max_tx_ex_units=pp.bpp_max_tx_ex_units,
        cpp_max_block_ex_units=pp.bpp_max_block_ex_units,
        cpp_max_val_size=pp.bpp_max_val_size,
        cpp_collateral_percentage=pp.bpp_collateral_percentage,
        cpp_max_collateral_inputs=pp.bpp_max_collateral_inputs,
        cpp_pool_voting_thresholds=up.pool_voting_thresholds,
        cpp_d_rep_voting_thresholds=up.drep_voting_thresholds,
        cpp_committee_min_size=up.committee_min_size,
        cpp_committee_max_term_length=up.committee_max_term_length,
        cpp_gov_action_lifetime=up.gov_action_lifetime,
        cpp_gov_action_deposit=CompactCoin(up.gov_action_deposit.un_coin),
        cpp_d_rep_deposit=CompactCoin(up.drep_deposit.un_coin),
        cpp_d_rep_activity=up.drep_activity,
        cpp_min_fee_ref_script_cost_per_byte=up.min_fee_ref_script_cost_per_byte,
    )


def translate_gov_state(ctx: Any, gov: Any) -> ConwayGovState:
    """``translateGovState``: ``emptyGovState`` with the upgraded parameters, the genesis
    committee and constitution.
    """
    from vibe.cardano.ledger.eras.conway._transition import empty_conway_gov_state

    sgs = shelley_gov_state_of(gov, "Babbage")

    def pp(x: BabbagePParams) -> ConwayPParams:
        return upgrade_conway_pparams(ctx.cg_upgrade_pparams, x)

    return dataclasses.replace(
        empty_conway_gov_state(),
        cgs_cur_pparams=pp(sgs.sgs_cur_pparams),
        cgs_prev_pparams=pp(sgs.sgs_prev_pparams),
        cgs_future_pparams=translate_future_pparams(sgs.sgs_future_pparams, pp),
        cgs_committee=ctx.cg_committee,
        cgs_constitution=ctx.cg_constitution,
    )


def translate_d_state(ds: DState) -> DState:
    """``TranslateEra ConwayEra DState``: every account as a ``ConwayAccountState``, the rest kept."""
    accounts = ConwayAccounts(
        {
            cred: ConwayAccountState(
                balance=st.balance,
                deposit=st.deposit,
                stake_pool_delegation=st.stake_pool_delegation,
                drep_delegation=None,
            )
            for cred, st in ds.ds_accounts.sa_states.items()  # type: ignore[attr-defined]
        }
    )
    return dataclasses.replace(ds, ds_accounts=accounts)


def translate_cert_state(cs: ShelleyCertState) -> ConwayCertState:
    """``translateCertState``: ``def & certDStateL .~ … & certPStateL .~ …`` (``VState`` is ``def``)."""
    return ConwayCertState(
        conway_cert_v_state=VState({}, CommitteeState({}), 0),
        conway_cert_p_state=cs.shelley_cert_p_state,
        conway_cert_d_state=translate_d_state(cs.shelley_cert_d_state),
    )


def _instant_stake(s: ShelleyInstantStake) -> ConwayInstantStake:
    return ConwayInstantStake(s.sis_credential_stake)


def translate_new_epoch_state(ctx: Any, nes: NewEpochState) -> NewEpochState:
    """``TranslateEra ConwayEra NewEpochState``; ``ctx`` is the ``ConwayGenesis``."""

    def epoch_state(es: EpochState) -> EpochState:
        translated = translate_epoch_state(
            es,
            lambda us: translate_utxo_state(
                us, lambda g: translate_gov_state(ctx, g), _instant_stake
            ),
            translate_cert_state,
        )
        us = translated.es_l_state.ls_utxo_state
        gov = us.utxos_gov_state
        ratify = RatifyState(mk_enact_state(gov), (), frozenset(), False)
        gov = dataclasses.replace(
            gov, cgs_drep_pulsing_state=DRComplete(PulsingSnapshot(), ratify)
        )
        ls = dataclasses.replace(
            translated.es_l_state, ls_utxo_state=dataclasses.replace(us, utxos_gov_state=gov)
        )
        return dataclasses.replace(translated, es_l_state=ls)

    return _translate_nes(nes, epoch_state)
