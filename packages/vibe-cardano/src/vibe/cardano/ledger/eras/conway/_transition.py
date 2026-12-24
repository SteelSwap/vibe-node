"""The genesis initial state and test-state injection, for the Conway era.

Implements the contracts of :mod:`vibe.cardano.ledger.eras.shelley.transition`
and :mod:`vibe.cardano.ledger.eras.conway.transition` (rework plan §2.1: the
contracts import only contracts, so the code is here). The repair scope is
Conway only, so every function takes the Conway ``TransitionConfig`` and builds
a Conway ``NewEpochState``.

Haskell (cardano-ledger 8af7a3a9):

* ``Cardano.Ledger.Shelley.Transition``
  (vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Transition.hs,
  ``T.hs`` below): ``tcNetworkIDG`` (:232-233), ``injectInitialFundsAndStaking``
  (:239-267), ``protectMainnet``/``protectMainnetLens`` (:379-400),
  ``createInitialState`` (:412-467), ``validateProtVerBounds`` (:474-492),
  ``injectStakePools`` (:527-545), ``resetStakeDistribution`` (:596-614),
  ``registerInitialFunds`` (:636-713).
* ``Cardano.Ledger.Conway.Transition``
  (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Transition.hs,
  ``CT.hs``): ``injectDRepsThenDelegs`` (:94-118), ``tcDelegsL``/``tcInitialDRepsL``
  (:140-150), ``conwayInjectIntoTestState`` (:161-169),
  ``conwayRegisterInitialFundsThenStaking`` (:171-185), ``injectStakeCredentials``
  (:214-237).
* ``Cardano.Ledger.Alonzo.Transition.alonzoInjectCostModels``/``overrideCostModels``
  (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/Transition.hs:63-82).
* ``tcInitialPParamsG`` (T.hs:165-180, Shelley :342): the Shelley genesis
  parameters translated era by era (``TranslateEra ... PParams``): Allegra and
  Mary unchanged, Alonzo ``upgradeAlonzoPParams``
  (vendor/cardano-ledger/eras/alonzo/impl/src/Cardano/Ledger/Alonzo/PParams.hs:588-621),
  Babbage ``upgradeBabbagePParams True``
  (vendor/cardano-ledger/eras/babbage/impl/src/Cardano/Ledger/Babbage/PParams.hs:317-354,
  ``coinsPerUTxOWordToCoinsPerUTxOByte`` :391-392), Conway ``upgradeConwayPParams``
  (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/PParams.hs:1098-1148).
* ``processDelegation`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/Rules/Deleg.hs:308-380),
  ``unDelegReDelegStakePool``
  (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/CertState.hs:287-306),
  ``unDelegReDelegDRep`` (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/VState.hs:120-145),
  ``registerConwayAccount`` and ``mkConwayAccountState``
  (vendor/cardano-ledger/eras/conway/impl/src/Cardano/Ledger/Conway/State/Account.hs:282-324).
  The DELEG rule port (m7.4.10) takes these over when it lands.

``createInitialState`` builds the state Haskell's test and benchmark tooling
starts from. The epoch-0 state of a devnet node is reached differently in
consensus (``mkInitExtLedgerStateCardano``, Cardano/Node.hs:883-958): the Byron
genesis state is translated era by era (m7.3.15; Conway's ``translateGovState``
sets the committee and constitution, Conway/Translation.hs:160-175), then this
module's :func:`inject_into_test_state` runs on it and the stake snapshots are
seeded (m7.3.16).
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Callable
from types import MappingProxyType
from typing import Any

from vibe.cardano.ledger.core.base_types import BlocksMade, Network, unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CoinPerByte, CompactCoin, DeltaCoin
from vibe.cardano.ledger.core.credential import Credential, KeyHashObj, ScriptHashObj
from vibe.cardano.ledger.core.keys import GenDelegs, KeyHash
from vibe.cardano.ledger.core.plutus.cost_models import (
    CostModelsUpdate,
    mk_cost_models,
    update_cost_models,
)
from vibe.cardano.ledger.core.plutus.ex_units import OrdExUnits
from vibe.cardano.ledger.core.plutus.language import Language
from vibe.cardano.ledger.core.state.cert_state import (
    CommitteeState,
    DState,
    InstantaneousRewards,
    PState,
)
from vibe.cardano.ledger.core.state.chain_account import ChainAccountState
from vibe.cardano.ledger.core.state.governance import NoPParamsUpdate
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.core.state.snapshots import (
    calculate_pool_distr,
    empty_snap_shots,
    snap_shot_from_instant_stake,
)
from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state
from vibe.cardano.ledger.core.state.utxo import UTxO, sum_coin_utxo
from vibe.cardano.ledger.core.tx_in import TxId, TxIn
from vibe.cardano.ledger.core.tx_out import mk_tx_out
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import DRComplete, PulsingSnapshot
from vibe.cardano.ledger.eras.conway.governance.enact import EnactState, RatifyState
from vibe.cardano.ledger.eras.conway.governance.procedures import Anchor, Constitution
from vibe.cardano.ledger.eras.conway.governance.proposals import GovRelation, empty_proposals
from vibe.cardano.ledger.eras.conway.governance.state import ConwayGovState
from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
from vibe.cardano.ledger.eras.conway.state.cert_state import ConwayCertState
from vibe.cardano.ledger.eras.conway.state.stake import ConwayInstantStake
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState, VState
from vibe.cardano.ledger.eras.conway.transition import ConwayTransitionConfig
from vibe.cardano.ledger.eras.conway.tx_cert import (
    DelegStake,
    DelegStakeVote,
    DelegVote,
    DRepKeyHash,
    DRepScriptHash,
)
from vibe.cardano.ledger.eras.shelley._injection import (
    InjectionNotAllowedOnMainnet,
    fold_injection_data,
    resolve_injection_source,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import (
    EpochState,
    LedgerState,
    NewEpochState,
    UTxOState,
)
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic

# Conway's ``eraProtVerLow``/``eraProtVerHigh`` (Conway/Era.hs).
_CONWAY_PROT_VER_LOW = 9
_CONWAY_PROT_VER_HIGH = 11
_ZERO_HASH32 = bytes(32)


# ---------------------------------------------------------------------------
# The transition config: network, initial protocol parameters
# ---------------------------------------------------------------------------


def tc_network_id(tc: Any) -> Network:
    """``tcNetworkIDG = tcShelleyGenesisL . to sgNetworkId`` (T.hs:232-233)."""
    return tc.shelley_genesis.sg_network_id


def tc_initial_p_params(tc: ConwayTransitionConfig) -> ConwayPParams:
    """``tcInitialPParamsG`` for Conway: the Shelley genesis parameters, upgraded era by era.

    Shelley to Mary: unchanged (``upgradePParams ()``). Alonzo adds the Alonzo
    genesis parameters, the cost models being ``{PlutusV1}``; the Shelley
    ``minUTxOValue`` is dropped. Babbage drops ``d`` and ``extraEntropy`` and
    turns ``coinsPerUTxOWord`` into ``coinsPerUTxOByte`` (``div 8``). Conway
    adds the Conway genesis parameters and the PlutusV3 cost model
    (``updateCostModels``).
    """
    spp = tc.shelley_genesis.sg_protocol_params
    ag = tc.alonzo_genesis
    up = tc.ctc_conway_genesis.cg_upgrade_pparams
    alonzo_cost_models = mk_cost_models({Language.PlutusV1: ag.ag_plutus_v1_cost_model})
    cost_models = update_cost_models(
        alonzo_cost_models,
        CostModelsUpdate(mk_cost_models({Language.PlutusV3: up.plutus_v3_cost_model})),
    )
    return ConwayPParams(
        cpp_tx_fee_per_byte=spp.tx_fee_per_byte,
        cpp_tx_fee_fixed=spp.tx_fee_fixed,
        cpp_max_b_b_size=spp.max_bb_size,
        cpp_max_tx_size=spp.max_tx_size,
        cpp_max_b_h_size=spp.max_bh_size,
        cpp_key_deposit=spp.key_deposit,
        cpp_pool_deposit=spp.pool_deposit,
        cpp_e_max=spp.e_max,
        cpp_n_opt=spp.n_opt,
        cpp_a0=spp.a0,
        cpp_rho=spp.rho,
        cpp_tau=spp.tau,
        cpp_protocol_version=spp.protocol_version,
        cpp_min_pool_cost=spp.min_pool_cost,
        # coinsPerUTxOWordToCoinsPerUTxOByte (Babbage/PParams.hs:391-392):
        # ``fromIntegral (c `div` 8)`` to Word64 wraps (measured: -9 gives
        # 2^64 - 2, 2^67 + 17 gives 2; injection.json).
        cpp_coins_per_u_tx_o_byte=CoinPerByte(
            CompactCoin((ag.ag_coins_per_utxo_word.un_coin // 8) % 2**64)
        ),
        cpp_cost_models=cost_models,
        cpp_prices=ag.ag_prices,
        cpp_max_tx_ex_units=OrdExUnits(ag.ag_max_tx_ex_units),
        cpp_max_block_ex_units=OrdExUnits(ag.ag_max_block_ex_units),
        cpp_max_val_size=ag.ag_max_val_size,
        cpp_collateral_percentage=ag.ag_collateral_percentage,
        cpp_max_collateral_inputs=ag.ag_max_collateral_inputs,
        cpp_pool_voting_thresholds=up.pool_voting_thresholds,
        cpp_d_rep_voting_thresholds=up.drep_voting_thresholds,
        cpp_committee_min_size=up.committee_min_size,
        cpp_committee_max_term_length=up.committee_max_term_length,
        cpp_gov_action_lifetime=up.gov_action_lifetime,
        # asCompactCoinHKD (compactCoinOrError): a Coin above Word64 is an error.
        cpp_gov_action_deposit=CompactCoin(up.gov_action_deposit.un_coin),
        cpp_d_rep_deposit=CompactCoin(up.drep_deposit.un_coin),
        cpp_d_rep_activity=up.drep_activity,
        cpp_min_fee_ref_script_cost_per_byte=up.min_fee_ref_script_cost_per_byte,
    )


def _protect_mainnet[T](name: str, tc: Any, is_mainnet_safe: Callable[[T], bool], m: T) -> T:
    """``protectMainnet`` (T.hs:391-400): ``error`` on mainnet unless ``m`` is safe."""
    if tc_network_id(tc) == Network.MAINNET and not is_mainnet_safe(m):
        raise RuntimeError(f"Injection of {name} is not possible on Mainnet")
    return m


def tc_delegs(tc: ConwayTransitionConfig) -> tuple[tuple[Credential, Any], ...]:
    """``tcDelegsL`` (CT.hs:140-144): ``protectMainnetLens "ConwayDelegs" null``."""
    return _protect_mainnet("ConwayDelegs", tc, _null, tc.ctc_conway_genesis.cg_delegs)


def tc_initial_dreps(tc: ConwayTransitionConfig) -> tuple[tuple[Credential, DRepState], ...]:
    """``tcInitialDRepsL`` (CT.hs:146-150): ``protectMainnetLens "InitialDReps" null``."""
    return _protect_mainnet("InitialDReps", tc, _null, tc.ctc_conway_genesis.cg_initial_dreps)


def _null(m: tuple[Any, ...]) -> bool:
    return not m


# ---------------------------------------------------------------------------
# Defaults (the Haskell ``Default`` instances createInitialState relies on)
# ---------------------------------------------------------------------------


def _default_constitution() -> Constitution:
    """``def = Constitution def def``: ``Anchor (Url "") def`` and no script
    (Conway/Governance/Procedures.hs:1041-1042; BaseTypes.hs:1033-1034).
    """
    return Constitution(Anchor("", _ZERO_HASH32), None)  # type: ignore[arg-type]


def _default_enact_state() -> EnactState:
    """``def :: EnactState`` (Conway/Governance/Internal.hs:208-217)."""
    empty = ConwayPParams.empty()
    return EnactState(
        ens_committee=None,
        ens_constitution=_default_constitution(),
        ens_cur_pparams=empty,
        ens_prev_pparams=empty,
        ens_treasury=Coin(0),
        ens_withdrawals=MappingProxyType({}),
        ens_prev_gov_action_ids=GovRelation(None, None, None, None),
    )


def empty_conway_gov_state() -> ConwayGovState:
    """``emptyGovState = def`` for Conway: ``ConwayGovState def def def def def def
    (DRComplete def def)`` (Conway/Governance.hs:381-382;
    libs/cardano-ledger-core/src/Cardano/Ledger/State/Governance.hs:69-70).
    """
    empty = ConwayPParams.empty()
    return ConwayGovState(
        cgs_proposals=empty_proposals(),
        cgs_committee=None,
        cgs_constitution=_default_constitution(),
        cgs_cur_pparams=empty,
        cgs_prev_pparams=empty,
        cgs_future_pparams=NoPParamsUpdate(),
        cgs_drep_pulsing_state=DRComplete(
            PulsingSnapshot(),
            RatifyState(_default_enact_state(), (), frozenset(), False),
        ),
    )


def _default_cert_state(gen_delegs: GenDelegs) -> ConwayCertState:
    """``def & certDStateL . dsGenDelegsL .~ GenDelegs (sgGenDelegs sg)`` (T.hs:446-447).

    ``ConwayCertState def def def``: ``VState def def 0``, ``PState`` all empty,
    ``DState def Map.empty (GenDelegs empty) def`` (core State/CertState.hs).
    """
    return ConwayCertState(
        conway_cert_v_state=VState({}, CommitteeState(MappingProxyType({})), 0),
        conway_cert_p_state=PState(
            MappingProxyType({}), MappingProxyType({}), MappingProxyType({}), MappingProxyType({})
        ),
        conway_cert_d_state=DState(
            ds_accounts=ConwayAccounts({}),
            ds_future_gen_delegs=MappingProxyType({}),
            ds_gen_delegs=gen_delegs,
            ds_i_rewards=InstantaneousRewards(
                MappingProxyType({}), MappingProxyType({}), DeltaCoin(0), DeltaCoin(0)
            ),
        ),
    )


# ---------------------------------------------------------------------------
# createInitialState
# ---------------------------------------------------------------------------


def validate_prot_ver_bounds(nes: NewEpochState) -> NewEpochState:
    """``validateProtVerBounds`` (T.hs:474-492), for Conway's bounds [9, 11].

    Raises ``RuntimeError`` (``either error id``) with Haskell's text.
    """
    pv = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_cur_pparams.cpp_protocol_version
    if not _CONWAY_PROT_VER_LOW <= pv.major <= _CONWAY_PROT_VER_HIGH:
        # ``show`` of a ``Version`` is ``Version n`` (measured, injection.json).
        raise RuntimeError(
            f"Current protocol version Version {pv.major} is out of current era bounds: "
            f"[Version {_CONWAY_PROT_VER_LOW}, Version {_CONWAY_PROT_VER_HIGH}]"
        )
    return nes


def create_initial_state(tc: ConwayTransitionConfig) -> NewEpochState:
    """``createInitialState`` (T.hs:412-467).

    Epoch 0, no blocks, the whole ``maxLovelaceSupply`` in the reserves (the
    initial UTxO is empty), the genesis delegations, the initial protocol
    parameters as both current and previous. ``protectMainnet "InitialState"``
    with ``const False`` runs first, then ``validateProtVerBounds``; both are
    ``error`` (``RuntimeError``).
    """
    sg = tc.shelley_genesis
    _protect_mainnet("InitialState", tc, lambda _m: False, None)
    pp = tc_initial_p_params(tc)
    gov_state = dataclasses.replace(
        empty_conway_gov_state(), cgs_cur_pparams=pp, cgs_prev_pparams=pp
    )
    initial_utxo = UTxO(MappingProxyType({}))
    reserves = Coin(sg.sg_max_lovelace_supply - sum_coin_utxo(initial_utxo).un_coin)
    nes = NewEpochState(
        nes_el=0,
        nes_bprev=BlocksMade(),
        nes_bcur=BlocksMade(),
        nes_es=EpochState(
            es_chain_account_state=ChainAccountState(cas_treasury=Coin(0), cas_reserves=reserves),
            es_l_state=LedgerState(
                ls_utxo_state=UTxOState(
                    # smartUTxOState pp initialUtxo zero zero govState zero
                    # (Shelley/LedgerState/IncrementalStake.hs:59-74).
                    utxos_utxo=initial_utxo,
                    utxos_deposited=Coin(0),
                    utxos_fees=Coin(0),
                    utxos_gov_state=gov_state,
                    utxos_instant_stake=ConwayInstantStake({}).add_instant_stake(initial_utxo),
                    utxos_donation=Coin(0),
                ),
                ls_cert_state=_default_cert_state(
                    GenDelegs(MappingProxyType(dict(sg.sg_gen_delegs)))
                ),
            ),
            es_snapshots=empty_snap_shots(),
            es_non_myopic=NonMyopic(MappingProxyType({}), Coin(0)),
        ),
        nes_ru=None,
        # def :: PoolDistr = PoolDistr mempty (knownNonZeroCoin @1).
        nes_pd=PoolDistr(MappingProxyType({}), unsafe_non_zero(Coin(1))),
        stashed_avvm_addresses=None,
    )
    return validate_prot_ver_bounds(nes)


# ---------------------------------------------------------------------------
# Record helpers
# ---------------------------------------------------------------------------


def _with_cert_state(nes: NewEpochState, cs: ConwayCertState) -> NewEpochState:
    ls = dataclasses.replace(nes.nes_es.es_l_state, ls_cert_state=cs)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, es_l_state=ls))


def _cert_state(nes: NewEpochState) -> ConwayCertState:
    return nes.nes_es.es_l_state.ls_cert_state


def _cur_pparams(nes: NewEpochState) -> ConwayPParams:
    return nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_cur_pparams


def _check_not_mainnet(network: Network) -> None:
    if network == Network.MAINNET:
        raise InjectionNotAllowedOnMainnet()


# ---------------------------------------------------------------------------
# Initial funds
# ---------------------------------------------------------------------------


def initial_funds_pseudo_tx_in(addr: bytes) -> TxIn:
    """``initialFundsPseudoTxIn`` (Shelley/Genesis.hs:660-671).

    ``TxIn (TxId (Blake2b-256 (serialiseAddr addr))) minBound``. ``addr`` is
    the address's bytes as the genesis gives them; for a canonical address they
    are ``serialiseAddr`` of the decoded address (gap "Genesis files:
    initialFunds addresses are not decoded").
    """
    return TxIn(TxId(hashlib.blake2b(addr, digest_size=32).digest()), 0)  # type: ignore[arg-type]


def register_initial_funds(
    has_fs: Any, tc: ConwayTransitionConfig, nes: NewEpochState
) -> NewEpochState:
    """``registerInitialFunds`` (T.hs:636-713).

    Each fund becomes ``mkBasicTxOut addr (inject amount)`` at its pseudo
    ``TxIn``; the total leaves the reserves; the instant stake is rebuilt from
    the whole merged UTxO (``addInstantStake utxo' mempty``). A pseudo input
    already in the UTxO is an ``error`` (``mergeUtxoNoOverlap``).
    """
    from vibe.cardano.ledger.eras.shelley._genesis_json import parse_addr_key

    if tc_network_id(tc) == Network.MAINNET:
        raise InjectionNotAllowedOnMainnet()
    sg = tc.shelley_genesis
    source = resolve_injection_source(
        "initialFunds", sg.sg_extra_config, lambda e: e.sec_initial_funds, sg.sg_initial_funds
    )

    def add_initial_fund(
        acc: tuple[dict[TxIn, Any], int], kv: tuple[bytes, Coin]
    ) -> tuple[dict[TxIn, Any], int]:
        entries, coins = acc
        addr, amount = kv
        c = amount.un_coin
        if not 0 <= c < 2**64:
            # ``mkBasicTxOut addr (inject amount)``: the compact ``BabbageTxOut``
            # pattern ``error``s, forced by the strict ``Map.insert`` (measured,
            # injection.json; ``show`` of a negative ``Coin`` is parenthesised).
            shown = f"({c})" if c < 0 else str(c)
            raise RuntimeError(
                f"Illegal Value in TxOut: MaryValue (Coin {shown}) (MultiAsset (fromList []))"
            )
        entries[initial_funds_pseudo_tx_in(addr)] = mk_tx_out(addr, c)
        return entries, coins + amount.un_coin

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
        us, utxos_utxo=utxo2, utxos_instant_stake=ConwayInstantStake({}).add_instant_stake(utxo2)
    )
    ls2 = dataclasses.replace(es.es_l_state, ls_utxo_state=us2)
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_chain_account_state=cas, es_l_state=ls2)
    )


# ---------------------------------------------------------------------------
# Stake pools and stake credentials
# ---------------------------------------------------------------------------


def inject_stake_pools(
    network: Network, has_fs: Any, source: Any, nes: NewEpochState
) -> NewEpochState:
    """``injectStakePools`` (T.hs:527-545).

    Each pool becomes ``mkStakePoolState (nesEL) poolDeposit mempty params``.
    The map starts empty, so pools already in the state are dropped.
    """
    from vibe.cardano.ledger.core._ledger_json import parse_key_hash_key, parse_stake_pool_params

    _check_not_mainnet(network)
    deposit = _cur_pparams(nes).cpp_pool_deposit
    epoch = nes.nes_el

    def add(acc: dict[KeyHash, Any], kv: tuple[KeyHash, Any]) -> dict[KeyHash, Any]:
        pool_id, params = kv
        acc[pool_id] = mk_stake_pool_state(epoch, deposit, frozenset(), params)
        return acc

    pools = fold_injection_data(
        has_fs, source, parse_key_hash_key, parse_stake_pool_params, add, {}
    )
    cs = _cert_state(nes)
    ps = dataclasses.replace(cs.conway_cert_p_state, ps_stake_pools=MappingProxyType(pools))
    return _with_cert_state(nes, dataclasses.replace(cs, conway_cert_p_state=ps))


def _mk_conway_account_state(deposit: CompactCoin) -> ConwayAccountState:
    """``mkConwayAccountState`` (Conway/State/Account.hs:282-293)."""
    return ConwayAccountState(CompactCoin(0), deposit, None, None)


def _delegation_invariant_msg(stake_key_hash: bytes, stake_pool: bytes) -> str:
    """``delegationInvariantMsg`` (CT.hs:239-244; ``show`` of the two key hashes)."""
    return (
        f'Delegation of KeyHash {{unKeyHash = "{stake_key_hash.hex()}"}} to an unregistered '
        f'stake pool KeyHash {{unKeyHash = "{stake_pool.hex()}"}}'
    )


def inject_stake_credentials(
    network: Network, has_fs: Any, source: Any, nes: NewEpochState
) -> NewEpochState:
    """Conway ``injectStakeCredentials`` (CT.hs:214-237).

    Each staking key is registered (``registerConwayAccount (KeyHashObj k)
    keyDeposit (Just (DelegStake pool))``) and added to the pool's delegators.
    A pool that is not registered is an ``error``.
    """
    from vibe.cardano.ledger.core._ledger_json import parse_key_hash, parse_key_hash_key

    _check_not_mainnet(network)
    cs = _cert_state(nes)
    stake_pools = cs.conway_cert_p_state.ps_stake_pools
    deposit = _cur_pparams(nes).cpp_key_deposit

    def register_and_delegate(
        acc: tuple[dict[Credential, ConwayAccountState], dict[KeyHash, Any]],
        kv: tuple[KeyHash, KeyHash],
    ) -> tuple[dict[Credential, ConwayAccountState], dict[KeyHash, Any]]:
        accounts, pools = acc
        stake_key_hash, stake_pool = kv
        if stake_pool not in stake_pools:
            raise RuntimeError(_delegation_invariant_msg(stake_key_hash, stake_pool))
        cred = KeyHashObj(stake_key_hash)
        accounts[cred] = dataclasses.replace(
            _mk_conway_account_state(deposit), stake_pool_delegation=stake_pool
        )
        if stake_pool in pools:
            sps = pools[stake_pool]
            pools[stake_pool] = dataclasses.replace(
                sps, sps_delegators=frozenset(sps.sps_delegators) | {cred}
            )
        return accounts, pools

    accounts_delta, pools = fold_injection_data(
        has_fs,
        source,
        parse_key_hash_key,
        parse_key_hash,
        register_and_delegate,
        ({}, dict(stake_pools)),
    )
    ds = cs.conway_cert_d_state
    ds2 = dataclasses.replace(ds, ds_accounts=ds.ds_accounts.with_delta(accounts_delta))
    ps2 = dataclasses.replace(cs.conway_cert_p_state, ps_stake_pools=MappingProxyType(pools))
    return _with_cert_state(
        nes, dataclasses.replace(cs, conway_cert_d_state=ds2, conway_cert_p_state=ps2)
    )


# ---------------------------------------------------------------------------
# DReps and delegations
# ---------------------------------------------------------------------------


def _drep_to_cred(drep: Any) -> Credential | None:
    """``dRepToCred``: the credential of a ``DRepCredential``, else ``Nothing``."""
    if isinstance(drep, DRepKeyHash):
        return KeyHashObj(drep.key_hash)
    if isinstance(drep, DRepScriptHash):
        return ScriptHashObj(drep.script_hash)
    return None


class _CertStateBuilder:
    """A mutable view of a ``ConwayCertState`` for a fold of ``processDelegation``.

    ``Map.adjust`` on a missing key is a no-op throughout, as in Haskell.
    """

    def __init__(self, cs: ConwayCertState) -> None:
        self.base = cs
        self.accounts = cs.conway_cert_d_state.ds_accounts.accounts_map
        self.account_delta: dict[Credential, ConwayAccountState] = {}
        self.pools: dict[KeyHash, Any] = dict(cs.conway_cert_p_state.ps_stake_pools)
        self.dreps: dict[Credential, DRepState] = dict(cs.conway_cert_v_state.vs_dreps.items())

    def lookup_account(self, cred: Credential) -> ConwayAccountState | None:
        if cred in self.account_delta:
            return self.account_delta[cred]
        return self.accounts.get(cred)

    def adjust_account(self, cred: Credential, **changes: Any) -> None:
        cur = self.lookup_account(cred)
        if cur is not None:
            self.account_delta[cred] = dataclasses.replace(cur, **changes)

    def adjust_pool_delegators(self, pool: KeyHash, f: Callable[[frozenset], frozenset]) -> None:
        sps = self.pools.get(pool)
        if sps is not None:
            self.pools[pool] = dataclasses.replace(
                sps, sps_delegators=f(frozenset(sps.sps_delegators))
            )

    def adjust_drep_delegs(self, cred: Credential, f: Callable[[frozenset], frozenset]) -> None:
        ds = self.dreps.get(cred)
        if ds is not None:
            self.dreps[cred] = dataclasses.replace(ds, drep_delegs=f(frozenset(ds.drep_delegs)))

    def build(self) -> ConwayCertState:
        cs = self.base
        ds = cs.conway_cert_d_state
        ds2 = dataclasses.replace(ds, ds_accounts=ds.ds_accounts.with_delta(self.account_delta))
        ps2 = dataclasses.replace(
            cs.conway_cert_p_state, ps_stake_pools=MappingProxyType(self.pools)
        )
        vs2 = dataclasses.replace(cs.conway_cert_v_state, vs_dreps=self.dreps)
        return ConwayCertState(
            conway_cert_v_state=vs2, conway_cert_p_state=ps2, conway_cert_d_state=ds2
        )


def _un_deleg_re_deleg_stake_pool(
    b: _CertStateBuilder, cred: Credential, account: ConwayAccountState, new_pool: KeyHash | None
) -> None:
    """``unDelegReDelegStakePool`` (core State/CertState.hs:287-306)."""

    def add_new() -> None:
        if new_pool is not None:
            b.adjust_pool_delegators(new_pool, lambda s: s | {cred})

    cur = account.stake_pool_delegation
    if cur is None:
        add_new()
    elif cur != new_pool:
        b.adjust_pool_delegators(cur, lambda s: s - {cred})
        add_new()


def _un_deleg_re_deleg_drep(
    b: _CertStateBuilder, cred: Credential, account: ConwayAccountState, new_drep: Any
) -> None:
    """``unDelegReDelegDRep`` (Conway/State/VState.hs:120-145)."""

    def add_new() -> None:
        new_cred = _drep_to_cred(new_drep)
        if new_cred is not None:
            b.adjust_drep_delegs(new_cred, lambda s: s | {cred})

    old = account.drep_delegation
    old_cred = None if old is None else _drep_to_cred(old)
    if old_cred is None:  # no delegation, or to a predefined DRep: the pattern fails
        add_new()
    elif old != new_drep:
        b.adjust_drep_delegs(old_cred, lambda s: s - {cred})
        add_new()


def _process_delegation(b: _CertStateBuilder, cred: Credential, delegatee: Any) -> None:
    """``processDelegation`` = ``processDelegationInternal False`` (Deleg.hs:308-380).

    The account state is looked up once, before the delegation; for
    ``DelegStakeVote`` the stake delegation runs first.
    """
    m_account = b.lookup_account(cred)

    def deleg_stake(pool: KeyHash) -> None:
        b.adjust_account(cred, stake_pool_delegation=pool)
        if m_account is None:
            b.adjust_pool_delegators(pool, lambda s: s | {cred})
        else:
            _un_deleg_re_deleg_stake_pool(b, cred, m_account, pool)

    def deleg_vote(drep: Any) -> None:
        b.adjust_account(cred, drep_delegation=drep)
        drep_cred = _drep_to_cred(drep)
        if drep_cred is not None and m_account is None:
            b.adjust_drep_delegs(drep_cred, lambda s: s | {cred})
        elif m_account is not None:
            _un_deleg_re_deleg_drep(b, cred, m_account, drep)

    if isinstance(delegatee, DelegStake):
        deleg_stake(delegatee.pool_id)
    elif isinstance(delegatee, DelegVote):
        deleg_vote(delegatee.drep)
    elif isinstance(delegatee, DelegStakeVote):
        deleg_stake(delegatee.pool_id)
        deleg_vote(delegatee.drep)
    else:
        raise TypeError(f"not a Delegatee: {delegatee!r}")


def inject_dreps_then_delegs(
    network: Network,
    has_fs: Any,
    dreps_source: Any,
    delegs_source: Any,
    nes: NewEpochState,
) -> NewEpochState:
    """``injectDRepsThenDelegs`` (CT.hs:94-118).

    The DRep map is replaced by the injected DReps (folded from an empty map),
    then every delegation runs through ``processDelegation`` in source order.
    """
    from vibe.cardano.ledger.core._ledger_json import parse_credential_key, parse_drep_state
    from vibe.cardano.ledger.eras.conway._genesis_json import delegatee_from_json

    _check_not_mainnet(network)

    def add_drep(acc: dict[Credential, DRepState], kv: tuple[Credential, DRepState]) -> dict:
        acc[kv[0]] = kv[1]
        return acc

    dreps = fold_injection_data(
        has_fs, dreps_source, parse_credential_key, parse_drep_state, add_drep, {}
    )
    cs = _cert_state(nes)
    cs1 = dataclasses.replace(
        cs, conway_cert_v_state=dataclasses.replace(cs.conway_cert_v_state, vs_dreps=dreps)
    )
    builder = _CertStateBuilder(cs1)

    def deleg(b: _CertStateBuilder, kv: tuple[Credential, Any]) -> _CertStateBuilder:
        _process_delegation(b, kv[0], kv[1])
        return b

    fold_injection_data(
        has_fs, delegs_source, parse_credential_key, delegatee_from_json, deleg, builder
    )
    return _with_cert_state(nes, builder.build())


# ---------------------------------------------------------------------------
# The whole injection
# ---------------------------------------------------------------------------


def inject_initial_funds_and_staking(
    has_fs: Any, tc: ConwayTransitionConfig, nes: NewEpochState
) -> NewEpochState:
    """``injectInitialFundsAndStaking hasFS injectStakeCredentials`` (T.hs:239-267).

    Both sources are resolved first, then the funds are registered, then the
    pools, then the credentials.
    """
    network = tc_network_id(tc)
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
    nes = register_initial_funds(has_fs, tc, nes)
    nes = inject_stake_pools(network, has_fs, pools_source, nes)
    return inject_stake_credentials(network, has_fs, creds_source, nes)


def alonzo_inject_cost_models(tc: ConwayTransitionConfig, nes: NewEpochState) -> NewEpochState:
    """``alonzoInjectCostModels`` and ``overrideCostModels`` (Alonzo/Transition.hs:63-82).

    The Alonzo genesis ``extraConfig`` cost models, if any, override the
    current parameters' (``updateCostModels``); the previous parameters keep
    the translated ones.
    """
    aec = tc.alonzo_genesis.ag_extra_config
    if aec is None or aec.aec_cost_models is None:
        return nes
    us = nes.nes_es.es_l_state.ls_utxo_state
    gs = us.utxos_gov_state
    pp = gs.cgs_cur_pparams
    pp2 = dataclasses.replace(
        pp,
        cpp_cost_models=update_cost_models(
            pp.cpp_cost_models, CostModelsUpdate(aec.aec_cost_models)
        ),
    )
    us2 = dataclasses.replace(us, utxos_gov_state=dataclasses.replace(gs, cgs_cur_pparams=pp2))
    ls2 = dataclasses.replace(nes.nes_es.es_l_state, ls_utxo_state=us2)
    return dataclasses.replace(nes, nes_es=dataclasses.replace(nes.nes_es, es_l_state=ls2))


def reset_stake_distribution(nes: NewEpochState) -> NewEpochState:
    """``resetStakeDistribution`` (T.hs:596-614).

    A "fake" mark snapshot from the instant stake of the whole UTxO, the
    registrations and the pools; its pool distribution becomes the mark's
    ``ssStakeMarkPoolDistr`` and ``nesPd``.
    """
    es = nes.nes_es
    cs = es.es_l_state.ls_cert_state
    utxo = es.es_l_state.ls_utxo_state.utxos_utxo
    init_snap_shot = snap_shot_from_instant_stake(
        ConwayInstantStake({}).add_instant_stake(utxo), cs.dstate, cs.pstate
    )
    pool_distr = calculate_pool_distr(init_snap_shot)
    ss = es.es_snapshots
    mark = dataclasses.replace(ss.ss_stake_mark, ms_snap_shot=init_snap_shot)
    ss2 = dataclasses.replace(ss, ss_stake_mark=mark, ss_stake_mark_pool_distr=pool_distr)
    return dataclasses.replace(
        nes, nes_es=dataclasses.replace(es, es_snapshots=ss2), nes_pd=pool_distr
    )


def inject_into_test_state(
    has_fs: Any, tc: ConwayTransitionConfig, nes: NewEpochState
) -> NewEpochState:
    """``conwayInjectIntoTestState`` (CT.hs:161-185).

    ``alonzoInjectCostModels``, then ``conwayRegisterInitialFundsThenStaking``:
    the DRep and delegation sources are resolved (from ``cgDelegs``/
    ``cgInitialDReps`` directly, not through the mainnet-protected lenses), the
    funds and staking injected, the DReps and delegations injected, and the
    stake distribution reset.
    """
    nes = alonzo_inject_cost_models(tc, nes)
    cg = tc.ctc_conway_genesis
    network = tc_network_id(tc)
    dreps_source = resolve_injection_source(
        "initialDReps", cg.cg_extra_config, lambda e: e.cec_initial_dreps, cg.cg_initial_dreps
    )
    delegs_source = resolve_injection_source(
        "delegs", cg.cg_extra_config, lambda e: e.cec_delegs, cg.cg_delegs
    )
    nes = inject_initial_funds_and_staking(has_fs, tc, nes)
    nes = inject_dreps_then_delegs(network, has_fs, dreps_source, delegs_source, nes)
    return reset_stake_distribution(nes)


__all__ = [
    "alonzo_inject_cost_models",
    "create_initial_state",
    "empty_conway_gov_state",
    "initial_funds_pseudo_tx_in",
    "inject_dreps_then_delegs",
    "inject_initial_funds_and_staking",
    "inject_into_test_state",
    "inject_stake_credentials",
    "inject_stake_pools",
    "register_initial_funds",
    "reset_stake_distribution",
    "tc_delegs",
    "tc_initial_dreps",
    "tc_initial_p_params",
    "tc_network_id",
    "validate_prot_ver_bounds",
]
