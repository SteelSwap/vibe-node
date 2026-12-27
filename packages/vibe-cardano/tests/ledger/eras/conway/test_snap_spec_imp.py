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

Not transcribed, and why: "SPO voting stake exceeds leader election stake by the
active proposal deposit" (SnapSpec.hs:168-181) and the #5014 cases built on an expired
proposal (:188-198), an enacted treasury withdrawal (:206-211) and both (:213-220) need
RATIFY over proposals and ENACT (M7.4.17). Held off, owner M7.4.23 (VNODE-577,
docs/development/milestones.md). Their condition is met since M7.4.16b: every pulser runs
RATIFY, and EPOCH can drive them as ``test_ratify_active_voting_stake.py`` does.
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
