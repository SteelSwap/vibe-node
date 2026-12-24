"""Transcription of the Conway Imp ``SnapSpec`` (M7.4.13): the SNAP and POOLREAP parts.

Source: cardano-ledger 8af7a3a9
eras/conway/impl/testlib/Test/Cardano/Ledger/Conway/Imp/SnapSpec.hs (``SnapSpec.hs``),
with ``registerAndRetirePoolToMakeReward`` from
eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/ImpTest.hs:2328-2342.

The Imp tests build their state by submitting transactions; vibe's transaction rules
are other modules' (M7.4.22), so each scenario here writes the state those
transactions leave (registrations, delegations, retirement certificates) and then
runs ``passEpoch`` as the parts of NEWEPOCH this module ports: SNAP, POOLREAP and
``nesPd`` (``_boundary.boundary``). Reward updates are empty in these scenarios
(no blocks), so nothing is lost by not running RUPD.

Not transcribed, and why:

* "SPO voting stake exceeds leader election stake by the active proposal deposit"
  (SnapSpec.hs:184-200) and the #5014 cases built on expired proposals and
  enacted withdrawals (:206-231) read the DRep pulser and proposal deposits
  (M7.4.16, M7.4.17).
* For "#5014 ... a reaped pool's refunded deposit" (:213-217) the DRep side is the
  pulser's (M7.4.16); the SNAP/POOLREAP half is below: the refund lands after the
  mark is taken, so account stake and the mark differ by the pool deposit.
"""

from __future__ import annotations

import pytest

from vibe.cardano.ledger.core.coin import CompactCoin
from vibe.cardano.ledger.core.state.snapshots import calculate_pool_distr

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

STAKE = 500_000_000  # setupSingleDRep 500_000_000 (SnapSpec.hs:63-70)
POOL_DEPOSIT = 500_000_000  # the devnet genesis ppPoolDeposit
KEY_DEPOSIT = 400_000


def _setup_delegator_and_pool() -> tuple[object, object, object]:
    """``setupDelegatorAndPool`` (SnapSpec.hs:63-70): a registered pool and a credential
    with stake delegating to it.
    """
    pool, c = kh(1), cred(20)
    nes = with_ledger(
        base_nes(),
        accounts={c: account(0, pool, KEY_DEPOSIT)},
        instant={c: STAKE},
        pools={pool: pool_state(params(pool, vrf(1), cred(21)), POOL_DEPOSIT, [c])},
        vrfs={vrf(1): 1},
        deposited=POOL_DEPOSIT + KEY_DEPOSIT,
    )
    return nes, pool, c


def _pass_n_epochs(nes: object, n: int) -> object:
    for _ in range(n):
        nes, _ = boundary(nes)
    return nes


def _in_leader_distr(nes: object, pool: object) -> bool:
    """``isPoolInLeaderDistr`` (SnapSpec.hs:156-157): membership in ``nesPd``."""
    return pool in nes.nes_pd.un_pool_distr  # type: ignore[attr-defined]


def _in_reward_snapshot(nes: object, pool: object) -> bool:
    """``isPoolInRewardSnapshot`` (SnapSpec.hs:159-162): the go snapshot's ``PoolDistr``."""
    go = nes.nes_es.es_snapshots.ss_stake_go.gs_snap_shot  # type: ignore[attr-defined]
    return pool in calculate_pool_distr(go).un_pool_distr


def _setup_retired_pool_in_leader_distr() -> tuple[object, object]:
    """``setupRetiredPoolInLeaderDistr`` (SnapSpec.hs:164-175)."""
    nes, pool, _ = _setup_delegator_and_pool()
    nes = _pass_n_epochs(nes, 3)
    assert _in_leader_distr(nes, pool)
    cur = nes.nes_el  # type: ignore[attr-defined]
    nes = with_ledger(nes, retiring={pool: cur + 1})  # RetirePoolTxCert pool (cur + 1)
    nes = _pass_n_epochs(nes, 1)
    assert _in_leader_distr(nes, pool)
    return nes, pool


def test_a_reaped_pool_remains_in_the_leader_election_distribution_for_an_extra_epoch() -> None:
    """SnapSpec.hs:233-238."""
    nes, pool = _setup_retired_pool_in_leader_distr()
    assert pool not in nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools  # reaped
    nes = _pass_n_epochs(nes, 1)
    assert _in_leader_distr(nes, pool)
    nes = _pass_n_epochs(nes, 1)
    assert not _in_leader_distr(nes, pool)


def test_a_reaped_pool_remains_in_the_reward_stake_snapshot_for_an_extra_epoch() -> None:
    """SnapSpec.hs:240-246."""
    nes, pool = _setup_retired_pool_in_leader_distr()
    assert _in_reward_snapshot(nes, pool)
    nes = _pass_n_epochs(nes, 2)
    assert _in_reward_snapshot(nes, pool)
    nes = _pass_n_epochs(nes, 1)
    assert not _in_reward_snapshot(nes, pool)


def test_a_reaped_pools_refund_lands_after_the_mark_is_taken() -> None:
    """The SNAP/POOLREAP half of "#5014: SPO voting stake lags DRep voting stake by a
    reaped pool's refunded deposit" (SnapSpec.hs:213-217, ``setupReapedPoolScenario``
    :82-87, ``registerAndRetirePoolToMakeReward`` ImpTest.hs:2328-2342).

    A temporary pool pays its rewards to the delegator's account; it is registered,
    one epoch passes, it retires two epochs later. At the boundary that reaps it the
    deposit is added to the account after SNAP took the mark, so the account's stake
    (instant stake + balance, what the DRep distribution reads after EPOCH) exceeds the
    active pool's stake in the new mark's ``PoolDistr`` (the SPO voting stake,
    ``ssStakeMarkPoolDistr``, Epoch.hs:297) by exactly the pool deposit.
    """
    nes, pool_active, c = _setup_delegator_and_pool()
    temp = kh(2)
    ps = nes.nes_es.es_l_state.ls_cert_state.pstate
    pools = {**ps.ps_stake_pools, temp: pool_state(params(temp, vrf(2), c), POOL_DEPOSIT, [])}
    nes = with_ledger(
        nes, pools=pools, vrfs={vrf(1): 1, vrf(2): 1}, deposited=2 * POOL_DEPOSIT + KEY_DEPOSIT
    )
    nes = _pass_n_epochs(nes, 1)
    nes = with_ledger(nes, retiring={temp: nes.nes_el + 2})
    nes = _pass_n_epochs(nes, 2)
    assert temp not in nes.nes_es.es_l_state.ls_cert_state.pstate.ps_stake_pools
    ls = nes.nes_es.es_l_state
    acct = ls.ls_cert_state.dstate.ds_accounts.accounts_map[c]
    inst = ls.ls_utxo_state.utxos_instant_stake.instant_stake_credentials[c]
    drep_stake = inst.un_compact_coin + acct.balance.un_compact_coin
    spo = nes.nes_es.es_snapshots.ss_stake_mark_pool_distr.un_pool_distr[pool_active]
    assert spo.individual_total_pool_stake == CompactCoin(STAKE)
    assert drep_stake - spo.individual_total_pool_stake.un_compact_coin == POOL_DEPOSIT
