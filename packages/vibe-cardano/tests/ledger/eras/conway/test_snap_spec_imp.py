"""Transcription of the Conway Imp ``SnapSpec`` (M7.4.13, M7.4.23a): the boundary cases.

Source: cardano-ledger 8af7a3a9
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/SnapSpec.hs (``SnapSpec.hs``),
with ``registerAndRetirePoolToMakeReward`` from
eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/ImpTest.hs:2328-2342 and
``setupSingleDRep`` from eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/ImpTest.hs:500-515.

The Imp tests build their state by submitting transactions; vibe's transaction rules
are other modules' (M7.4.22), so each scenario here writes the state those
transactions leave (registrations, delegations, retirement certificates) and then
runs ``passEpoch`` as Conway's EPOCH rule plus NEWEPOCH's ``nesPd`` step
(``_boundary.boundary``; ``rules.epoch.EPOCH``). Reward updates are empty in these
scenarios (no blocks), so nothing is lost by not running RUPD.

The cases built on proposals (M7.4.23 verification, wave V): "SPO voting stake exceeds
leader election stake by the active proposal deposit" (SnapSpec.hs:168-181) and the #5014
cases built on an expired proposal (:188-198), an enacted treasury withdrawal (:206-211)
and both (:213-220) run at the end of this file, with RATIFY and ENACT inside the pulsers
EPOCH builds (M7.4.16b, M7.4.17), in the Imp world of ``test_ratify_active_voting_stake.py``
and with ``passEpoch`` as one TICK inside the epoch then the boundary
(``test_epoch_spec_imp_gov.py``).
"""

from __future__ import annotations

from typing import Any

import pytest

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.state.snapshots import calculate_pool_distr
from vibe.cardano.ledger.eras.conway.governance.drep_pulser import (
    DRPulsing,
    finish_pulsing_snapshot,
)
from vibe.cardano.ledger.eras.conway.state.vstate import DRepState
from vibe.cardano.ledger.eras.conway.tx_cert import DRepKeyHash

from ..shelley._boundary import (
    account,
    base_nes,
    boundary,
    cred,
    kh,
    params,
    pool_state,
    vrf,
    with_ledger,
)

pytestmark = pytest.mark.unit

STAKE = 500_000_000  # setupSingleDRep 500_000_000 (SnapSpec.hs:65)
POOL_DEPOSIT = 500_000_000  # the deposit the scenario's pool registrations record
KEY_DEPOSIT = 400_000
DREP_DEPOSIT = 500_000_000
DREP = 30  # the DRep's key hash index


def _setup_delegator_and_pool() -> tuple[Any, Any, Any]:
    """``setupDelegatorAndPool`` (SnapSpec.hs:62-69): ``setupSingleDRep`` (a registered
    DRep, and a registered credential with stake vote-delegating to it), a registered
    pool, and the credential stake-delegating to that pool.
    """
    pool, c = kh(1), cred(20)
    nes = with_ledger(
        base_nes(),
        accounts={c: account(0, pool, KEY_DEPOSIT, DRepKeyHash(kh(DREP)))},
        instant={c: STAKE},
        pools={pool: pool_state(params(pool, vrf(1), cred(21)), POOL_DEPOSIT, [c])},
        vrfs={vrf(1): 1},
        dreps={cred(DREP): DRepState(100, None, CompactCoin(DREP_DEPOSIT), frozenset({c}))},
        deposited=POOL_DEPOSIT + KEY_DEPOSIT + DREP_DEPOSIT,
    )
    return nes, pool, c


def _pass_n_epochs(nes: Any, n: int) -> Any:
    for _ in range(n):
        nes, _ = boundary(nes)
    return nes


def _in_leader_distr(nes: Any, pool: Any) -> bool:
    """``isPoolInLeaderDistr`` (SnapSpec.hs:141-142): membership in ``nesPd``."""
    return pool in nes.nes_pd.un_pool_distr


def _in_reward_snapshot(nes: Any, pool: Any) -> bool:
    """``isPoolInRewardSnapshot`` (SnapSpec.hs:144-147): the go snapshot's ``PoolDistr``."""
    go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot
    return pool in calculate_pool_distr(go).un_pool_distr


def _setup_retired_pool_in_leader_distr() -> tuple[Any, Any]:
    """``setupRetiredPoolInLeaderDistr`` (SnapSpec.hs:149-161)."""
    nes, pool, _ = _setup_delegator_and_pool()
    nes = _pass_n_epochs(nes, 3)
    assert _in_leader_distr(nes, pool)
    cur = nes.nes_el
    nes = with_ledger(nes, retiring={pool: cur + 1})  # RetirePoolTxCert pool (cur + 1)
    nes = _pass_n_epochs(nes, 1)
    assert _in_leader_distr(nes, pool)
    return nes, pool


def test_a_reaped_pool_remains_in_the_leader_election_distribution_for_an_extra_epoch() -> None:
    """SnapSpec.hs:222-227."""
    nes, pool = _setup_retired_pool_in_leader_distr()
    assert pool not in nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools  # reaped
    nes = _pass_n_epochs(nes, 1)
    assert _in_leader_distr(nes, pool)
    nes = _pass_n_epochs(nes, 1)
    assert not _in_leader_distr(nes, pool)


def test_a_reaped_pool_remains_in_the_reward_stake_snapshot_for_an_extra_epoch() -> None:
    """SnapSpec.hs:229-235."""
    nes, pool = _setup_retired_pool_in_leader_distr()
    assert _in_reward_snapshot(nes, pool)
    nes = _pass_n_epochs(nes, 2)
    assert _in_reward_snapshot(nes, pool)
    nes = _pass_n_epochs(nes, 1)
    assert not _in_reward_snapshot(nes, pool)


def _setup_reaped_pool_scenario() -> tuple[Any, Any, Any]:
    """``setupReapedPoolScenario`` (SnapSpec.hs:87-93) with
    ``registerAndRetirePoolToMakeReward cred`` (ImpTest.hs:2328-2342): a temporary pool
    paying the delegator's account is registered, one epoch passes, it retires two
    epochs later (``RetirePoolTxCert poolId (cur + 2)``), and two epochs pass.
    """
    nes, pool_active, c = _setup_delegator_and_pool()
    temp = kh(2)
    ps = nes.nes_es.es_l_state.ls_cert_state.pstate
    pools = {**ps.ps_stake_pools, temp: pool_state(params(temp, vrf(2), c), POOL_DEPOSIT, [])}
    nes = with_ledger(nes, pools=pools, vrfs={vrf(1): 1, vrf(2): 1})
    nes = _pass_n_epochs(nes, 1)
    nes = with_ledger(nes, retiring={temp: nes.nes_el + 2})
    nes = _pass_n_epochs(nes, 2)
    assert temp not in nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools
    return nes, pool_active, c


def test_5014_spo_voting_stake_lags_drep_voting_stake_by_a_reaped_pools_refund() -> None:
    """Reproduces #5014: SPO voting stake lags DRep voting stake by a reaped pool's
    refunded deposit (SnapSpec.hs:200-204).

    Both sides are read from the fresh DRep pulser EPOCH leaves (``getDRepVotingStake``
    :43-46 is ``psDRepDistrG``; ``getSpoVotingStake`` :38-41 is ``psPoolDistr . fst .
    finishDRepPulser``; neither runs RATIFY). The pulser's SPO side is the new mark's
    pool distribution, taken by SNAP before POOLREAP refunded the reaped pool's deposit
    to the delegator's account (``stakePoolDistr = ssStakeMarkPoolDistr snapshots1``,
    Epoch.hs:297); its DRep side folds the accounts after the refund. So they differ by
    exactly ``poolDeposit``.
    """
    nes, pool_active, c = _setup_reaped_pool_scenario()
    pulser = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_drep_pulsing_state
    assert isinstance(pulser, DRPulsing)
    snap = finish_pulsing_snapshot(pulser)
    drep_voting_stake = snap.ps_drep_distr[DRepKeyHash(kh(DREP))].un_compact_coin
    spo_voting_stake = snap.ps_pool_distr[pool_active].un_compact_coin
    assert drep_voting_stake - spo_voting_stake == POOL_DEPOSIT
    # Not vacuous: the refund is in the account, the SPO side is the instant stake alone.
    acct = nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map[c]
    assert acct.balance == CompactCoin(POOL_DEPOSIT)
    assert spo_voting_stake == STAKE
    mark = nes.nes_es.es_snapshots.ss_stake_mark_pool_distr.un_pool_distr[pool_active]
    assert mark.individual_total_pool_stake == CompactCoin(STAKE)


# ---------------------------------------------------------------------------
# The cases built on proposals (M7.4.23 verification): RATIFY and ENACT run inside the
# pulsers EPOCH builds, in the Imp world of ``test_ratify_active_voting_stake.py`` (the
# Imp genesis committee and thresholds) with the passEpoch and proposal helpers of
# ``test_epoch_spec_imp_gov.py`` (one TICK inside the epoch, then the boundary).
# ---------------------------------------------------------------------------


def _voting_stakes(nes: Any, pool: Any, drep_cred: Any) -> tuple[int, int]:
    """``getDRepVotingStake`` (SnapSpec.hs:43-46) and ``getSpoVotingStake`` (:38-41)."""
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    snap = finish_pulsing_snapshot(gov.cgs_drep_pulsing_state)
    from vibe.cardano.ledger.core.credential import credential_hash

    drep = snap.ps_drep_distr[DRepKeyHash(credential_hash(drep_cred))].un_compact_coin
    return drep, snap.ps_pool_distr[pool].un_compact_coin


def _imp_delegator_and_pool(**pp: Any) -> tuple[Any, Any, Any, Any]:
    """``setupDelegatorAndPool`` (SnapSpec.hs:62-69) in the Imp world: a DRep, a
    registered pool and a credential with 500,000,000 delegating its stake to the pool and
    its vote to the DRep.
    """
    from .test_ratify_active_voting_stake import Imp, deleg, drep, pool

    c = deleg(1)
    w = Imp(accounts={c: (STAKE, 0, pool(1), drep(1))}, dreps=[drep(1)], pools=[pool(1)], pp=pp)
    return w.nes(), pool(1), drep(1), c


def test_spo_voting_stake_exceeds_leader_election_stake_by_the_active_proposal_deposit() -> None:
    """SnapSpec.hs:168-181: lifetime 10, deposit 1,000,000, a pool with 500,000,000 and an
    ``InfoAction`` whose deposit returns to its delegator. After one epoch the SPO voting
    stake counts the deposit; the leader-election stake of the next epoch does not.
    """
    from vibe.cardano.ledger.core.base_types import EpochInterval
    from vibe.cardano.ledger.eras.conway.governance.procedures import InfoAction
    from vibe.cardano.ledger.eras.conway.governance.proposals import proposals_deposits

    from .test_epoch_spec_imp_gov import add, pass_epoch, proposal

    nes, pool, drep_cred, c = _imp_delegator_and_pool(
        cpp_gov_action_lifetime=EpochInterval(10), cpp_gov_action_deposit=CompactCoin(1_000_000)
    )
    nes = add(nes, proposal(1, InfoAction(), epoch=0, lifetime=10, deposit=1_000_000, to=c))
    nes, _ = pass_epoch(nes)
    _drep, spo_this_epoch = _voting_stakes(nes, pool, drep_cred)
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    active = sum(
        v.un_compact_coin for k, v in proposals_deposits(gov.cgs_proposals).items() if k == c
    )
    assert active == 1_000_000
    nes, _ = pass_epoch(nes)
    leader = nes.nes_pd.un_pool_distr[pool].individual_total_pool_stake.un_compact_coin
    assert spo_this_epoch - leader == active


def test_5014_spo_voting_stake_lags_drep_voting_stake_by_the_refunded_deposit() -> None:
    """SnapSpec.hs:188-198 with ``setupExpiredRefundScenario`` (:71-85): lifetime 1, deposit
    1,000,000, an ``InfoAction`` returning to the delegator; after 3 epochs it is gone and
    refunded; the SPO side lags by the deposit, and catches up one epoch later.
    """
    from vibe.cardano.ledger.core.base_types import EpochInterval
    from vibe.cardano.ledger.eras.conway.governance.procedures import InfoAction

    from .test_epoch_spec_imp_gov import _ids, add, pass_epoch, pass_n, proposal

    nes, pool, drep_cred, c = _imp_delegator_and_pool(
        cpp_gov_action_lifetime=EpochInterval(1), cpp_gov_action_deposit=CompactCoin(1_000_000)
    )
    gas = proposal(1, InfoAction(), epoch=0, lifetime=1, deposit=1_000_000, to=c)
    nes = add(nes, gas)
    assert gas.gas_id in _ids(nes)
    nes = pass_n(nes, 3)
    assert gas.gas_id not in _ids(nes)
    drep, spo = _voting_stakes(nes, pool, drep_cred)
    assert drep - spo == 1_000_000
    nes, _ = pass_epoch(nes)
    drep, spo = _voting_stakes(nes, pool, drep_cred)
    assert spo == drep


def _withdrawal(n: int, c: Any, amount: int, epoch: int) -> Any:
    """``submitTreasuryWithdrawals [(returnAddr, amount)]`` (ImpTest.hs)."""
    from vibe.cardano.ledger.core.address import AccountAddress, AccountId
    from vibe.cardano.ledger.eras.conway.governance.procedures import TreasuryWithdrawals

    from .test_epoch_spec_imp_gov import proposal

    action = TreasuryWithdrawals({AccountAddress(0, AccountId(c)): amount}, None)
    return proposal(n, action, epoch=epoch, lifetime=30)


def test_5014_spo_voting_stake_lags_drep_voting_stake_by_an_enacted_treasury_withdrawal() -> None:
    """SnapSpec.hs:206-211 with ``setupWithdrawalScenario`` (:95-109): lifetime 30, the
    committee's hot keys, a 1,000,000 donation and a withdrawal of it to the delegator,
    voted by the DRep and the committee; after 2 epochs it is enacted, and the SPO side
    lags by the amount.
    """
    from vibe.cardano.ledger.core.base_types import EpochInterval

    from .test_epoch_spec_imp_gov import (
        _ids,
        add,
        pass_n,
        replace_proposal,
        voted,
        with_cc_hot_keys,
    )

    nes, pool, drep_cred, c = _imp_delegator_and_pool(cpp_gov_action_lifetime=EpochInterval(30))
    nes = with_ledger(with_cc_hot_keys(nes), donation=1_000_000)
    gas = _withdrawal(1, c, 1_000_000, 0)
    nes = replace_proposal(add(nes, gas), voted(gas, cc=True, drep_=drep_cred))
    nes = pass_n(nes, 2)
    assert gas.gas_id not in _ids(nes)
    drep, spo = _voting_stakes(nes, pool, drep_cred)
    assert drep - spo == 1_000_000


def test_5014_spo_voting_stake_lags_drep_voting_stake_by_the_combined_refunds_and_withdrawal() -> (
    None
):
    """SnapSpec.hs:213-220 with ``setupCombinedScenario`` (:111-139): lifetime 1, deposit
    1,000,000, the committee, a donation, an ``InfoAction`` returning to the delegator and
    a temporary pool paying the delegator's account; one epoch; the pool retires two
    epochs on, the lifetime becomes 30 and a withdrawal to the delegator is voted; two
    epochs. The SPO side lags by the proposal deposit, the pool deposit and the amount.
    """
    import dataclasses

    from vibe.cardano.ledger.core.base_types import EpochInterval
    from vibe.cardano.ledger.eras.conway.governance.procedures import InfoAction

    from .test_epoch_spec_imp_gov import (
        _ids,
        add,
        pass_epoch,
        pass_n,
        proposal,
        replace_proposal,
        voted,
        with_cc_hot_keys,
    )
    from .test_ratify_active_voting_stake import POOL_DEPOSIT as IMP_POOL_DEPOSIT

    nes, pool, drep_cred, c = _imp_delegator_and_pool(
        cpp_gov_action_lifetime=EpochInterval(1), cpp_gov_action_deposit=CompactCoin(1_000_000)
    )
    nes = with_ledger(with_cc_hot_keys(nes), donation=1_000_000)
    info = proposal(1, InfoAction(), epoch=0, lifetime=1, deposit=1_000_000, to=c)
    nes = add(nes, info)
    temp = kh(2)
    ps = nes.nes_es.es_l_state.ls_cert_state.pstate
    pools = {**ps.ps_stake_pools, temp: pool_state(params(temp, vrf(2), c), IMP_POOL_DEPOSIT, [])}
    nes = with_ledger(nes, pools=pools, vrfs={**{k: 1 for k in ps.ps_vrf_key_hashes}, vrf(2): 1})
    nes, _ = pass_epoch(nes)
    nes = with_ledger(nes, retiring={temp: nes.nes_el + 2})
    gov = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state
    pp = dataclasses.replace(gov.cgs_cur_pparams, cpp_gov_action_lifetime=EpochInterval(30))
    nes = with_ledger(nes, gov=dataclasses.replace(gov, cgs_cur_pparams=pp))
    gas = _withdrawal(2, c, 1_000_000, nes.nes_el)
    nes = replace_proposal(add(nes, gas), voted(gas, cc=True, drep_=drep_cred))
    nes = pass_n(nes, 2)
    assert info.gas_id not in _ids(nes) and gas.gas_id not in _ids(nes)
    drep, spo = _voting_stakes(nes, pool, drep_cred)
    assert drep - spo == 1_000_000 + IMP_POOL_DEPOSIT + 1_000_000
