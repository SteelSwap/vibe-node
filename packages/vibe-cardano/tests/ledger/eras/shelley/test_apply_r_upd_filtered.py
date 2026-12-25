"""M7.4.23a (VNODE-688) unit A: ``applyRUpdFiltered`` and ``filterAllRewards'``.

Haskell (cardano-ledger 8af7a3a9):

* ``applyRUpdFiltered`` (eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/IncrementalStake.hs:95-128):
  treasury ``+ deltaT + frTotalUnregistered``, reserves ``+ deltaR``, fees ``+ deltaF``,
  ``addToBalanceAccounts (aggregateCompactRewards prevPV frRegistered)``,
  ``esNonMyopic = nonMyopic ru``; the snapshots are untouched;
* ``filterAllRewards'`` (:154-169): partition on ``isAccountRegistered``, the
  unregistered total is ``fold (aggregateRewards pv ..)``;
* ``filterRewards`` / ``aggregateRewards`` / ``aggregateCompactRewards``
  (eras/shelley/impl/src/Cardano/Ledger/Shelley/Rewards.hs:170-210): before Allegra
  (``pvMajor <= 2``) only each credential's minimum reward is delivered;
* ``addToBalanceAccounts`` (libs/cardano-ledger-core/src/Cardano/Ledger/State/Account.hs:132-149):
  ``Word64`` addition.

Every case checks the pre-state is unchanged afterwards (encoded bytes before and after).
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.ledger.core.base_types import ProtVer
from vibe.cardano.ledger.core.coin import Coin, DeltaCoin
from vibe.cardano.ledger.core.credential import Credential, KeyHashObj
from vibe.cardano.ledger.core.keys import KeyHash
from vibe.cardano.ledger.core.rewards import Reward, RewardType, reward_set_from_list
from vibe.cardano.ledger.eras.alonzo.pparams import AlonzoPParams
from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams
from vibe.cardano.ledger.eras.conway.state.account import ConwayAccounts, ConwayAccountState
from vibe.cardano.ledger.eras.shelley.incremental_stake import (
    FilteredRewards,
    apply_r_upd_filtered,
    filter_all_rewards,
)
from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, encode_new_epoch_state
from vibe.cardano.ledger.eras.shelley.pool_rank import NonMyopic
from vibe.cardano.ledger.eras.shelley.pparams import ShelleyPParams
from vibe.cardano.ledger.eras.shelley.reward_update import RewardUpdate
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import with_cert_state

from ._boundary import base_nes, with_ledger

pytestmark = pytest.mark.unit

WORD64 = 2**64
CONWAY_PV = ProtVer(10, 0)
SHELLEY_PV = ProtVer(2, 0)
ALLEGRA_PV = ProtVer(3, 0)


def cred(n: int) -> Credential:
    """The one place this file builds a staking credential (a key hash ``n``)."""
    return KeyHashObj(KeyHash(bytes([n]) * 28))


def pool(n: int) -> KeyHash:
    return KeyHash(bytes([100 + n]) * 28)


def leader(p: int, amount: int) -> Reward:
    return Reward(RewardType.LEADER_REWARD, pool(p), Coin(amount))


def member(p: int, amount: int) -> Reward:
    return Reward(RewardType.MEMBER_REWARD, pool(p), Coin(amount))


def acct(balance: int) -> ConwayAccountState:
    from vibe.cardano.ledger.core.coin import CompactCoin

    return ConwayAccountState(CompactCoin(balance), CompactCoin(400_000), None, None)


REG1, REG2, UNREG = cred(1), cred(2), cred(3)
NM_OLD = NonMyopic({pool(1): (0.5, 0.25)}, Coin(77))
NM_NEW = NonMyopic({pool(2): (0.125,)}, Coin(5))


def _es(
    *,
    balances: dict[Credential, int] | None = None,
    prev_pv: ProtVer = CONWAY_PV,
    cur_pv: ProtVer = CONWAY_PV,
    treasury: int = 1_000,
    fees: int = 300,
    non_myopic: NonMyopic = NM_OLD,
) -> Any:
    """A devnet-genesis ``NewEpochState`` with registered accounts and chosen pots/PVs."""
    if balances is None:
        balances = {REG1: 10, REG2: 0}
    nes = with_ledger(
        base_nes(),
        accounts={c: acct(b) for c, b in balances.items()},
        fees=fees,
        treasury=treasury,
    )
    es = nes.nes_es
    us = es.es_l_state.ls_utxo_state
    gov = us.utxos_gov_state
    gov = dataclasses.replace(
        gov,
        cgs_cur_pparams=dataclasses.replace(gov.cgs_cur_pparams, cpp_protocol_version=cur_pv),
        cgs_prev_pparams=dataclasses.replace(gov.cgs_prev_pparams, cpp_protocol_version=prev_pv),
    )
    ls = dataclasses.replace(
        es.es_l_state, ls_utxo_state=dataclasses.replace(us, utxos_gov_state=gov)
    )
    es = dataclasses.replace(es, es_l_state=ls, es_non_myopic=non_myopic)
    return dataclasses.replace(nes, nes_es=es)


def _rewards() -> dict[Credential, tuple[Reward, ...]]:
    """REG1: a leader and a member reward (aggregated), REG2: one, UNREG: two."""
    return {
        REG1: reward_set_from_list([member(2, 7), leader(1, 100)]),
        REG2: reward_set_from_list([member(1, 5)]),
        UNREG: reward_set_from_list([member(1, 50), leader(3, 9)]),
    }


def _ru(rs: Any, *, dt: int = 300, dr: int = -482, df: int = 20) -> RewardUpdate:
    return RewardUpdate(DeltaCoin(dt), DeltaCoin(dr), rs, DeltaCoin(df), NM_NEW)


def _balance(es: EpochState, c: Credential) -> int | None:
    st = es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map.get(c)
    return None if st is None else st.balance.un_compact_coin


def _apply(nes: Any, ru: RewardUpdate) -> tuple[EpochState, FilteredRewards]:
    before = encode_new_epoch_state(nes)
    out = apply_r_upd_filtered(ru, nes.nes_es)
    assert encode_new_epoch_state(nes) == before  # the input is not modified
    return out


# ---------------------------------------------------------------------------
# filterAllRewards' (IncrementalStake.hs:154-169)
# ---------------------------------------------------------------------------


def test_filter_all_rewards_partitions_on_registration() -> None:
    nes = _es()
    rs = _rewards()
    fr = filter_all_rewards(rs, CONWAY_PV, nes.nes_es.es_l_state.ls_cert_state.dstate)
    assert fr.fr_registered == {REG1: rs[REG1], REG2: rs[REG2]}
    assert list(fr.fr_registered) == [REG1, REG2]  # partitionWithKey keeps key order
    assert fr.fr_shelley_ignored == {}
    assert fr.fr_unregistered == frozenset({UNREG})
    assert fr.fr_total_unregistered == Coin(59)  # both of UNREG's rewards, from Allegra


def test_filter_all_rewards_reads_the_accounts_not_the_reward_map() -> None:
    """A registered credential with no reward and an unknown one: only keys of ``rs`` count."""
    nes = _es(balances={REG1: 0, cred(9): 0})
    rs = {REG2: reward_set_from_list([member(1, 4)])}
    fr = filter_all_rewards(rs, CONWAY_PV, nes.nes_es.es_l_state.ls_cert_state.dstate)
    assert fr.fr_registered == {}
    assert fr.fr_unregistered == frozenset({REG2})
    assert fr.fr_total_unregistered == Coin(4)


def test_filter_all_rewards_before_allegra_keeps_only_the_minimum() -> None:
    """``filterRewards`` at PV 2: ``Set.deleteFindMin``; a leader reward sorts first
    (``Ord Reward``, libs/cardano-ledger-core/src/Cardano/Ledger/Rewards.hs:80-83).
    """
    nes = _es()
    rs = _rewards()
    fr = filter_all_rewards(rs, SHELLEY_PV, nes.nes_es.es_l_state.ls_cert_state.dstate)
    assert fr.fr_registered == {REG1: (leader(1, 100),), REG2: (member(1, 5),)}
    assert fr.fr_shelley_ignored == {REG1: (member(2, 7),)}
    # aggregateRewards filters the unregistered side too: only UNREG's minimum, its
    # leader reward of 9 (not the larger member reward of 50)
    assert fr.fr_total_unregistered == Coin(9)
    assert fr.fr_unregistered == frozenset({UNREG})


def test_filter_all_rewards_unregistered_total_is_an_integer() -> None:
    """``fold`` over ``Map Coin`` is ``Integer`` addition: no ``Word64`` wrap."""
    nes = _es(balances={})
    big = WORD64 - 1
    rs = {
        cred(5): reward_set_from_list([member(1, big)]),
        cred(6): reward_set_from_list([member(1, big)]),
    }
    fr = filter_all_rewards(rs, CONWAY_PV, nes.nes_es.es_l_state.ls_cert_state.dstate)
    assert fr.fr_total_unregistered == Coin(2 * big)


# ---------------------------------------------------------------------------
# applyRUpdFiltered (IncrementalStake.hs:95-128)
# ---------------------------------------------------------------------------


def test_apply_r_upd_filtered_moves_every_pot() -> None:
    nes = _es(treasury=1_000, fees=300)
    es0 = nes.nes_es
    reserves0 = es0.es_chain_account_state.cas_reserves.un_coin
    es1, fr = _apply(nes, _ru(_rewards()))
    cas = es1.es_chain_account_state
    assert cas.cas_treasury == Coin(1_000 + 300 + 59)  # T + deltaT + frTotalUnregistered
    assert cas.cas_reserves == Coin(reserves0 - 482)  # R + deltaR
    assert es1.es_l_state.ls_utxo_state.utxos_fees == Coin(300 + 20)  # fees + deltaF
    # aggregated per registered credential, added to the balance
    assert _balance(es1, REG1) == 10 + 107
    assert _balance(es1, REG2) == 5
    assert _balance(es1, UNREG) is None  # not registered: no account is created
    assert fr.fr_unregistered == frozenset({UNREG})
    # deposits and delegations are not touched
    st = es1.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map[REG1]
    assert st.deposit.un_compact_coin == 400_000


def test_apply_r_upd_filtered_replaces_the_non_myopic_state() -> None:
    """``esNonMyopic = nonMyopic ru``: the old likelihoods are dropped, not merged."""
    nes = _es(non_myopic=NM_OLD)
    es1, _ = _apply(nes, _ru(_rewards()))
    assert es1.es_non_myopic is NM_NEW
    assert pool(1) not in es1.es_non_myopic.likelihoods_nm


def test_apply_r_upd_filtered_leaves_the_rest_of_the_state() -> None:
    nes = _es()
    es0 = nes.nes_es
    es1, _ = _apply(nes, _ru(_rewards()))
    assert es1.es_snapshots is es0.es_snapshots
    us0, us1 = es0.es_l_state.ls_utxo_state, es1.es_l_state.ls_utxo_state
    assert us1.utxos_gov_state is us0.utxos_gov_state
    assert us1.utxos_deposited == us0.utxos_deposited
    assert us1.utxos_donation == us0.utxos_donation
    assert us1.utxos_instant_stake is us0.utxos_instant_stake
    cs0, cs1 = es0.es_l_state.ls_cert_state, es1.es_l_state.ls_cert_state
    assert cs1.pstate is cs0.pstate and cs1.vstate is cs0.vstate


def test_apply_r_upd_filtered_uses_the_previous_protocol_version() -> None:
    """``prevProVer = es ^. prevPParamsEpochStateL . ppProtocolVersionL`` (:110-111)."""
    pre_allegra = _es(prev_pv=SHELLEY_PV, cur_pv=CONWAY_PV)
    es1, fr = _apply(pre_allegra, _ru(_rewards()))
    assert _balance(es1, REG1) == 10 + 100  # only the minimum (the leader reward)
    assert fr.fr_shelley_ignored == {REG1: (member(2, 7),)}
    assert es1.es_chain_account_state.cas_treasury == Coin(1_000 + 300 + 9)
    allegra = _es(prev_pv=ALLEGRA_PV, cur_pv=SHELLEY_PV)
    es2, fr2 = _apply(allegra, _ru(_rewards()))
    assert _balance(es2, REG1) == 10 + 107 and fr2.fr_shelley_ignored == {}


def test_apply_r_upd_filtered_balance_addition_is_word64() -> None:
    nes = _es(balances={REG1: WORD64 - 1})
    es1, _ = _apply(nes, _ru({REG1: reward_set_from_list([member(1, 3)])}))
    assert _balance(es1, REG1) == 2


def test_apply_r_upd_filtered_pots_are_integer_coins() -> None:
    """``addDeltaCoin`` and ``<>`` on ``Coin`` are ``Integer``: a negative delta can take a
    pot below zero (Haskell's assert of the zero sum is compiled out).
    """
    nes = _es(treasury=0, fees=0)
    es1, _ = _apply(nes, _ru({}, dt=-5, dr=0, df=-7))
    assert es1.es_chain_account_state.cas_treasury == Coin(-5)
    assert es1.es_l_state.ls_utxo_state.utxos_fees == Coin(-7)


def test_apply_r_upd_filtered_empty_update_only_replaces_non_myopic() -> None:
    nes = _es()
    es1, fr = _apply(nes, _ru({}, dt=0, dr=0, df=0))
    es0 = nes.nes_es
    assert es1.es_chain_account_state == es0.es_chain_account_state
    assert es1.es_l_state.ls_utxo_state.utxos_fees == es0.es_l_state.ls_utxo_state.utxos_fees
    assert _balance(es1, REG1) == 10 and _balance(es1, REG2) == 0
    assert fr == FilteredRewards({}, {}, frozenset(), Coin(0))
    assert es1.es_non_myopic is NM_NEW


def test_apply_r_upd_filtered_on_conway_accounts_type() -> None:
    nes = _es()
    es1, _ = _apply(nes, _ru(_rewards()))
    assert isinstance(es1.es_l_state.ls_cert_state.dstate.ds_accounts, ConwayAccounts)


@pytest.mark.parametrize(
    ("prev_pparams", "delivered"),
    [
        (ShelleyPParams.empty(2), 100),  # Shelley: only the minimum (the leader reward)
        (ShelleyPParams.empty(3), 107),  # Allegra
        (AlonzoPParams.empty(), 107),
        (BabbagePParams.empty(), 107),
    ],
    ids=["shelley", "allegra", "alonzo", "babbage"],
)
def test_apply_r_upd_filtered_reads_any_eras_protocol_version(
    prev_pparams: Any, delivered: int
) -> None:
    """``ppProtocolVersionL`` is era-generic (``EraPParams``,
    libs/cardano-ledger-core/src/Cardano/Ledger/Core/PParams.hs:495-497): a pre-Conway
    ``PParams`` record's version drives the filter just as Conway's does.
    """
    nes = _es()
    us = nes.nes_es.es_l_state.ls_utxo_state
    gov = dataclasses.replace(us.utxos_gov_state, cgs_prev_pparams=prev_pparams)
    ls = dataclasses.replace(
        nes.nes_es.es_l_state, ls_utxo_state=dataclasses.replace(us, utxos_gov_state=gov)
    )
    es1, _ = apply_r_upd_filtered(_ru(_rewards()), dataclasses.replace(nes.nes_es, es_l_state=ls))
    assert _balance(es1, REG1) == 10 + delivered


def test_apply_r_upd_filtered_on_a_store_backed_accounts_map(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``SqliteStateMap`` of accounts gets the top-up as one ``with_delta``: the result
    stays store-backed, the pre-state's version of the map is not changed.
    """
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import ACCOUNTS
    from vibe.cardano.ledger.state_store.views import SqliteStateMap

    store = StateStore(tmp_path / "s.sqlite")
    try:
        accounts = ConwayAccounts(store.empty_map(ACCOUNTS)).with_delta(
            {REG1: acct(10), REG2: acct(0)}
        )
        nes = _es()
        cs = nes.nes_es.es_l_state.ls_cert_state
        nes = dataclasses.replace(
            nes,
            nes_es=dataclasses.replace(
                nes.nes_es,
                es_l_state=dataclasses.replace(
                    nes.nes_es.es_l_state,
                    ls_cert_state=with_cert_state(
                        cs, dstate=dataclasses.replace(cs.dstate, ds_accounts=accounts)
                    ),
                ),
            ),
        )
        calls: list[Any] = []
        with_delta = ConwayAccounts.with_delta

        def spy(self: ConwayAccounts, delta: Any) -> ConwayAccounts:
            calls.append(dict(delta))
            return with_delta(self, delta)

        monkeypatch.setattr(ConwayAccounts, "with_delta", spy)
        es1, _ = _apply(nes, _ru(_rewards()))
        assert len(calls) == 1 and set(calls[0]) == {REG1, REG2}
        out = es1.es_l_state.ls_cert_state.dstate.ds_accounts
        assert isinstance(out.ca_states, SqliteStateMap)
        assert _balance(es1, REG1) == 10 + 107 and _balance(es1, REG2) == 5
        assert _balance(es1, UNREG) is None
        assert _balance(nes.nes_es, REG1) == 10 and _balance(nes.nes_es, REG2) == 0
    finally:
        store.close()
