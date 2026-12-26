"""``injectIntoTestState`` of the Shelley to Babbage eras: genesis funds and staking.

A test network that forks straight into Shelley, Allegra, Mary, Alonzo or
Babbage at epoch 0 (``TestXHardForkAtEpoch 0`` up to that era) starts from the
genesis state of that era with the Shelley genesis's test data injected
(``mkInitExtLedgerStateCardano``, plan module 3.16). Every one of these eras
runs ``shelleyRegisterInitialFundsThenStaking``; Alonzo and Babbage first
override the cost models (``alonzoInjectCostModels``):

* ``registerInitialFunds``: each initial fund is ``mkBasicTxOut addr (inject
  amount)`` at ``initialFundsPseudoTxIn addr``, its coin leaves the reserves,
  and the instant stake is rebuilt from the whole UTxO (base addresses by
  credential, pointer addresses by pointer);
* ``injectStakePools``: each genesis pool is a ``StakePoolState`` with the
  pool deposit;
* the Shelley ``injectStakeCredentials``: each staking key is registered as a
  Shelley account with a synthetic pointer (``Ptr 0 (i div 65536) (i mod
  65536)`` for the ``i``-th key) and the key deposit, delegated to its pool;
* ``resetStakeDistribution``: the mark snapshot and ``nesPd`` from the instant
  stake.

The Conway version is :mod:`vibe.cardano.ledger.eras.conway._transition`
(plan module 4.18), which this module mirrors for the pre-Conway types
(``ShelleyCertState``, ``ShelleyAccounts``, ``ShelleyInstantStake``, the era
``PParams`` records). The functions that do not depend on the era are reused
from there.

Haskell (cardano-ledger 8af7a3a9):

* ``Cardano.Ledger.Shelley.Transition``
  (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs,
  ``T.hs``): ``injectInitialFundsAndStaking`` (:239-267),
  ``injectStakeCredentials`` (:269-305), ``shelleyRegisterInitialFundsThenStaking``
  (:307-316), ``injectStakePools`` (:527-545), ``resetStakeDistribution``
  (:596-614), ``registerInitialFunds`` (:636-713);
* ``injectIntoTestState`` of each era: Shelley (T.hs:327), Allegra and Mary
  (``shelleyRegisterInitialFundsThenStaking``), Alonzo
  (eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Transition.hs:49-50) and Babbage
  (eras/babbage/impl/src/Cardano/Ledger/Babbage/Transition.hs:26-30), with
  ``alonzoInjectCostModels`` (Alonzo/Transition.hs:63-82);
* ``registerShelleyAccount`` (eras/shelley/impl/src/Cardano/Ledger/Shelley/State/Account.hs:195-219);
* ``applyUTxOShelleyInstantStake`` (eras/shelley/impl/src/Cardano/Ledger/Shelley/State/Stake.hs:108-146);
* the ``mkBasicTxOut`` errors: ``ShelleyTxOut`` (Shelley/TxOut.hs:139-145,
  Shelley to Mary), ``AlonzoTxOut`` (Alonzo/TxOut.hs:329), ``BabbageTxOut``
  (Babbage/TxOut.hs:463).

Created by plan module 3.16 (m7.3.16-cardano-initial-state).
"""

from __future__ import annotations

import dataclasses
from types import MappingProxyType
from typing import Any

from vibe.cardano.core_types import Credential, KeyHash, TxIn
from vibe.cardano.ledger.core.base_types import Network
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import Ptr, key_hash_obj
from vibe.cardano.ledger.core.state.utxo import UTxO
from vibe.cardano.ledger.core.tx_out import TxOutEra, mk_tx_out
from vibe.cardano.ledger.eras.shelley._injection import (
    InjectionNotAllowedOnMainnet,
    fold_injection_data,
    resolve_injection_source,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import NewEpochState
from vibe.cardano.ledger.eras.shelley.state import (
    ShelleyAccounts,
    ShelleyAccountState,
    ShelleyCertState,
    ShelleyInstantStake,
)

__all__ = [
    "inject_into_test_state",
    "inject_stake_credentials",
    "inject_stake_pools",
    "register_initial_funds",
    "reset_stake_distribution",
]

#: The era index (``CardanoEras``) of each pre-Conway Shelley-based era.
SHELLEY, ALLEGRA, MARY, ALONZO, BABBAGE = 1, 2, 3, 4, 5

_TX_OUT_ERA = {
    SHELLEY: TxOutEra.SHELLEY,
    ALLEGRA: TxOutEra.ALLEGRA,
    MARY: TxOutEra.MARY,
    ALONZO: TxOutEra.ALONZO,
    BABBAGE: TxOutEra.BABBAGE,
}

#: ``maxBound :: CertIx`` + 1: ``CertIx`` is a ``Word16`` (T.hs:279).
_CERT_IX_RANGE = 2**16


def _network(tc: Any) -> Network:
    """``tcNetworkIDG = tcShelleyGenesisL . to sgNetworkId`` (T.hs:232-233)."""
    return tc.shelley_genesis.sg_network_id


def _gov(nes: NewEpochState) -> Any:
    return nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state


def _pp_field(era: int, pp: Any, name: str) -> Any:
    """The era record's ``ppKeyDepositCompactL`` / ``ppPoolDepositCompactL`` / ``ppCostModelsL``."""
    prefix = {ALONZO: "app", BABBAGE: "bpp"}.get(era, "spp")
    return getattr(pp, f"{prefix}_{name}")


def _show_value(era: int, c: int) -> str:
    """``show`` of ``inject (Coin c)`` in the era's ``Value``: ``Coin`` to Allegra, ``MaryValue`` after."""
    shown = f"({c})" if c < 0 else str(c)
    if era < MARY:
        return f"Coin {shown}"
    return f"MaryValue (Coin {shown}) (MultiAsset (fromList []))"


def _illegal_value(era: int, c: int) -> RuntimeError:
    """The ``error`` of the era's ``mkBasicTxOut`` when the value has no compact form.

    ``ShelleyTxOut`` and ``AlonzoTxOut`` say "Illegal value in TxOut", the
    ``BabbageTxOut`` pattern "Illegal Value in TxOut" (measured, the 11.2.4
    start-up goldens ``shelley_initialfunds_neg_coin``).
    """
    word = "Value" if era == BABBAGE else "value"
    return RuntimeError(f"Illegal {word} in TxOut: {_show_value(era, c)}")


# ---------------------------------------------------------------------------
# Cost models (Alonzo, Babbage)
# ---------------------------------------------------------------------------


def alonzo_inject_cost_models(era: int, tc: Any, nes: NewEpochState) -> NewEpochState:
    """``alonzoInjectCostModels`` / ``overrideCostModels`` (Alonzo/Transition.hs:63-82).

    The Alonzo genesis ``extraConfig`` cost models, if any, override the
    current parameters' (``updateCostModels``).
    """
    from vibe.cardano.ledger.core.plutus.cost_models import CostModelsUpdate, update_cost_models

    ag = (
        tc.atc_alonzo_genesis
        if era == ALONZO
        else tc.btc_alonzo_transition_config.atc_alonzo_genesis
    )
    aec = ag.ag_extra_config
    if aec is None or aec.aec_cost_models is None:
        return nes
    gs = _gov(nes)
    pp = gs.sgs_cur_pparams
    field = "app_cost_models" if era == ALONZO else "bpp_cost_models"
    pp2 = dataclasses.replace(
        pp,
        **{field: update_cost_models(getattr(pp, field), CostModelsUpdate(aec.aec_cost_models))},
    )
    return _with_gov(nes, dataclasses.replace(gs, sgs_cur_pparams=pp2))


def _with_gov(nes: NewEpochState, gs: Any) -> NewEpochState:
    es = nes.nes_es
    us = dataclasses.replace(es.es_l_state.ls_utxo_state, utxos_gov_state=gs)
    ls = dataclasses.replace(es.es_l_state, ls_utxo_state=us)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls))


def _with_cert_state(nes: NewEpochState, cs: ShelleyCertState) -> NewEpochState:
    es = nes.nes_es
    ls = dataclasses.replace(es.es_l_state, ls_cert_state=cs)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(es, es_l_state=ls))


# ---------------------------------------------------------------------------
# Initial funds
# ---------------------------------------------------------------------------


def register_initial_funds(era: int, has_fs: Any, tc: Any, nes: NewEpochState) -> NewEpochState:
    """``registerInitialFunds`` (T.hs:636-713) in a pre-Conway era.

    Each fund becomes the era's ``mkBasicTxOut addr (inject amount)`` at its
    pseudo ``TxIn``, forced as the strict ``Map.insert`` forces it; the total
    leaves the reserves; the instant stake is rebuilt from the whole merged
    UTxO (``addInstantStake utxo' mempty``). A pseudo input already in the
    UTxO is an ``error`` (``mergeUtxoNoOverlap``).
    """
    from vibe.cardano.ledger.eras.conway._transition import initial_funds_pseudo_tx_in
    from vibe.cardano.ledger.eras.shelley._genesis_json import parse_addr_key

    if _network(tc) == Network.MAINNET:
        raise InjectionNotAllowedOnMainnet()
    sg = tc.shelley_genesis
    source = resolve_injection_source(
        "initialFunds", sg.sg_extra_config, lambda e: e.sec_initial_funds, sg.sg_initial_funds
    )
    tx_out_era = _TX_OUT_ERA[era]

    def add_initial_fund(
        acc: tuple[dict[TxIn, Any], int], kv: tuple[bytes, Coin]
    ) -> tuple[dict[TxIn, Any], int]:
        entries, coins = acc
        addr, amount = kv
        c = amount.un_coin
        if not 0 <= c < 2**64:
            raise _illegal_value(era, c)
        entries[initial_funds_pseudo_tx_in(addr)] = mk_tx_out(addr, c, era=tx_out_era)
        return entries, coins + c

    new_entries, total = fold_injection_data(
        has_fs, source, parse_addr_key, Coin.from_json, add_initial_fund, ({}, 0)
    )
    us = nes.nes_es.es_l_state.ls_utxo_state
    merged = dict(us.utxos_utxo.un_utxo)
    for txin, txout in new_entries.items():
        if txin in merged:
            raise RuntimeError(f"initial fund part of UTxO: {txin!r}")
        merged[txin] = txout
    utxo2 = UTxO(MappingProxyType(merged))
    es = nes.nes_es
    cas = dataclasses.replace(
        es.es_chain_account_state,
        cas_reserves=Coin(es.es_chain_account_state.cas_reserves.un_coin - total),
    )
    us2 = dataclasses.replace(
        us,
        utxos_utxo=utxo2,
        utxos_instant_stake=ShelleyInstantStake({}, {}).add_instant_stake(utxo2),
    )
    ls2 = dataclasses.replace(es.es_l_state, ls_utxo_state=us2)
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_chain_account_state=cas, es_l_state=ls2)
    )


# ---------------------------------------------------------------------------
# Stake pools and stake credentials
# ---------------------------------------------------------------------------


def inject_stake_pools(
    era: int, network: Network, has_fs: Any, source: Any, nes: NewEpochState
) -> NewEpochState:
    """``injectStakePools`` (T.hs:527-545).

    Each pool becomes ``mkStakePoolState (nesEL) poolDeposit mempty params``;
    the map starts empty, so pools already in the state are dropped.
    """
    from vibe.cardano.ledger.core._ledger_json import parse_key_hash_key, parse_stake_pool_params
    from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state

    if network == Network.MAINNET:
        raise InjectionNotAllowedOnMainnet()
    deposit = _pp_field(era, _gov(nes).sgs_cur_pparams, "pool_deposit")
    epoch = nes.nes_el

    def add(acc: dict[KeyHash, Any], kv: tuple[KeyHash, Any]) -> dict[KeyHash, Any]:
        pool_id, params = kv
        acc[pool_id] = mk_stake_pool_state(epoch, deposit, frozenset(), params)
        return acc

    pools = fold_injection_data(
        has_fs, source, parse_key_hash_key, parse_stake_pool_params, add, {}
    )
    cs = nes.nes_es.es_l_state.ls_cert_state
    ps = dataclasses.replace(cs.shelley_cert_p_state, ps_stake_pools=MappingProxyType(pools))
    return _with_cert_state(nes, dataclasses.replace(cs, shelley_cert_p_state=ps))


def inject_stake_credentials(
    era: int, network: Network, has_fs: Any, source: Any, nes: NewEpochState
) -> NewEpochState:
    """The Shelley ``injectStakeCredentials`` (T.hs:269-305).

    The ``i``-th staking key (in the source's order) is registered
    (``registerShelleyAccount (KeyHashObj k) (indexToPtr i) keyDeposit (Just
    pool)``: the account map gets the state, the pointer map the pointer) and
    added to its pool's delegators (``Map.adjust``). A pool missing from the
    state's pools is an ``error``.
    """
    from vibe.cardano.ledger.core._ledger_json import parse_key_hash, parse_key_hash_key
    from vibe.cardano.ledger.eras.conway._transition import _delegation_invariant_msg

    if network == Network.MAINNET:
        raise InjectionNotAllowedOnMainnet()
    cs = nes.nes_es.es_l_state.ls_cert_state
    stake_pools = cs.shelley_cert_p_state.ps_stake_pools
    accounts = cs.shelley_cert_d_state.ds_accounts
    deposit = _pp_field(era, _gov(nes).sgs_cur_pparams, "key_deposit")

    def register_and_delegate(
        acc: tuple[dict[Credential, ShelleyAccountState], dict[Ptr, Credential], dict, int],
        kv: tuple[KeyHash, KeyHash],
    ) -> tuple[dict[Credential, ShelleyAccountState], dict[Ptr, Credential], dict, int]:
        states, ptrs, pools, i = acc
        stake_key_hash, stake_pool = kv
        if stake_pool not in stake_pools:
            raise RuntimeError(_delegation_invariant_msg(stake_key_hash, stake_pool))
        ptr = Ptr(0, i // _CERT_IX_RANGE, i % _CERT_IX_RANGE)  # indexToPtr (T.hs:278-283)
        cred = key_hash_obj(stake_key_hash)
        states[cred] = ShelleyAccountState(ptr, CompactCoin(0), deposit, stake_pool)
        ptrs[ptr] = cred  # shelleyAddAccountState: Map.insert into both maps
        if stake_pool in pools:
            sps = pools[stake_pool]
            pools[stake_pool] = dataclasses.replace(
                sps, sps_delegators=frozenset(sps.sps_delegators) | {cred}
            )
        return states, ptrs, pools, i + 1

    states, ptrs, pools, _ = fold_injection_data(
        has_fs,
        source,
        parse_key_hash_key,
        parse_key_hash,
        register_and_delegate,
        (dict(accounts.sa_states.items()), dict(accounts.sa_ptrs.items()), dict(stake_pools), 0),
    )
    ds = dataclasses.replace(cs.shelley_cert_d_state, ds_accounts=ShelleyAccounts(states, ptrs))
    ps = dataclasses.replace(cs.shelley_cert_p_state, ps_stake_pools=MappingProxyType(pools))
    return _with_cert_state(
        nes, dataclasses.replace(cs, shelley_cert_d_state=ds, shelley_cert_p_state=ps)
    )


def reset_stake_distribution(nes: NewEpochState) -> NewEpochState:
    """``resetStakeDistribution`` (T.hs:596-614) with the Shelley instant stake.

    A "fake" mark snapshot from the instant stake of the whole UTxO, the
    registrations and the pools; its pool distribution becomes the mark's
    ``ssStakeMarkPoolDistr`` and ``nesPd``.
    """
    from vibe.cardano.ledger.core.state.snapshots import (
        calculate_pool_distr,
        snap_shot_from_instant_stake,
    )

    es = nes.nes_es
    cs = es.es_l_state.ls_cert_state
    utxo = es.es_l_state.ls_utxo_state.utxos_utxo
    init_snap_shot = snap_shot_from_instant_stake(
        ShelleyInstantStake({}, {}).add_instant_stake(utxo), cs.dstate, cs.pstate
    )
    pool_distr = calculate_pool_distr(init_snap_shot)
    ss = es.es_snapshots
    mark = dataclasses.replace(ss.ss_stake_mark, ms_snap_shot=init_snap_shot)
    ss2 = dataclasses.replace(ss, ss_stake_mark=mark, ss_stake_mark_pool_distr=pool_distr)
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_snapshots=ss2), nes_pd=pool_distr
    )


def inject_into_test_state(era: int, has_fs: Any, tc: Any, nes: NewEpochState) -> NewEpochState:
    """``injectIntoTestState`` of Shelley-based era ``era`` (1 Shelley .. 5 Babbage).

    ``shelleyRegisterInitialFundsThenStaking``: ``resetStakeDistribution`` of
    ``injectInitialFundsAndStaking`` (mainnet refused, the pool and credential
    sources resolved, then funds, pools, credentials). Alonzo and Babbage run
    ``alonzoInjectCostModels`` first. ``tc`` is the era's ``TransitionConfig``.
    """
    if era not in _TX_OUT_ERA:
        raise ValueError(f"era index {era} is not a pre-Conway Shelley-based era")
    if era in (ALONZO, BABBAGE):
        nes = alonzo_inject_cost_models(era, tc, nes)
    network = _network(tc)
    if network == Network.MAINNET:
        raise InjectionNotAllowedOnMainnet()
    sg = tc.shelley_genesis
    staking = sg.sg_staking
    pools_source = resolve_injection_source(
        "stakePools", sg.sg_extra_config, lambda e: e.sec_stake_pools, staking.sgs_pools
    )
    creds_source = resolve_injection_source(
        "stakeCredentials",
        sg.sg_extra_config,
        lambda e: e.sec_stake_credentials,
        staking.sgs_stake,
    )
    nes = register_initial_funds(era, has_fs, tc, nes)
    nes = inject_stake_pools(era, network, has_fs, pools_source, nes)
    nes = inject_stake_credentials(era, network, has_fs, creds_source, nes)
    return reset_stake_distribution(nes)
