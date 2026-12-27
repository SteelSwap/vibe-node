"""Transcription of the boundary halves of the Imp specs EPOCH answers in Conway (M7.4.23a).

Sources (cardano-ledger 8af7a3a9, ``eras/*/impl/testlib/Test/Cardano/Ledger/``):

* Conway/Imp/EpochSpec.hs:339-345 "DRep registration should succeed" (the file's other
  cases are in ``test_epoch_spec_imp_gov.py``);
* Conway/Imp/DelegSpec.hs:473-539 "Delegate, retire and re-register pool";
* Shelley/Imp/PoolSpec.hs (run in Conway for every Conway protocol version,
  Shelley/Imp.hs:32-38 via Conway/Imp.hs:54-70): :130-154, :156-187, :248-276,
  :278-295 (its PV < 11 branch), :394-413, :416-424 and :426-437.

The Imp tests submit transactions; vibe's transaction rules are other modules'
(M7.4.10, M7.4.22), so each step here writes by hand the state the transaction leaves,
following the Haskell rule it would run, and ``passEpoch`` is Conway's EPOCH plus
NEWEPOCH's ``nesPd`` step (``_boundary.boundary``). The rules transcribed by hand:

* POOL registration (Shelley/Rules/Pool.hs:262-306): a new pool gets
  ``mkStakePoolState cEpoch poolDeposit {} params``; a registered pool's new parameters
  go to ``psFutureStakePoolParams`` and its retirement is cancelled. From PV 11
  (``hardforkConwayDisallowDuplicatedVRFKeys``) ``psVRFKeyHashes`` counts the VRF keys
  (a re-registration replaces the VRF a previous re-registration in the same epoch
  added); POOLREAP's VRF bookkeeping is not version-gated, so the PV 11 cases write
  that map and the PV < 11 case leaves it empty. ``expectVRFs`` only checks from PV 11
  (PoolSpec.hs:586-588).
* POOL retirement (:307-324): ``psRetiring[pool] = e``.
* DELEG (Conway/Rules/Deleg.hs): a stake delegation sets the account's pool and adds
  the credential to the pool's ``spsDelegators`` (removing it from the old pool's);
  an unregistration removes the account and its delegator entry.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.stake_pool import mk_stake_pool_state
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

KEY_DEPOSIT = 400_000  # the devnet genesis keyDeposit
DREP_DEPOSIT = 1_000_000  # the devnet genesis dRepDeposit
POOL_DEPOSIT = 0  # the devnet genesis poolDeposit


# ---------------------------------------------------------------------------
# The hand-written transaction effects
# ---------------------------------------------------------------------------


def _ps(nes: Any) -> Any:
    return nes.nes_es.es_l_state.ls_cert_state.pstate


def _accts(nes: Any) -> dict[Any, Any]:
    return dict(nes.nes_es.es_l_state.ls_cert_state.dstate.ds_accounts.accounts_map)


def _vrfs(nes: Any) -> dict[Any, int]:
    return {k: v.un_non_zero for k, v in _ps(nes).ps_vrf_key_hashes.items()}


def register_account(nes: Any, c: Any) -> Any:
    """``RegDepositTxCert c keyDeposit``: a fresh account, no delegation."""
    return with_ledger(nes, accounts={**_accts(nes), c: account(0, None, KEY_DEPOSIT)})


def register_pool(nes: Any, pool: Any, vrf_hash: Any, reward: Any, *, pv11: bool = True) -> Any:
    """``RegPoolTxCert`` (Pool.hs:262-306) of ``params(pool, vrf_hash, reward)``."""
    ps = _ps(nes)
    spp = params(pool, vrf_hash, reward)
    vrfs = _vrfs(nes)
    if pool not in ps.ps_stake_pools:  # register new
        if pv11:
            vrfs[vrf_hash] = 1
        pools = {
            **ps.ps_stake_pools,
            pool: mk_stake_pool_state(nes.nes_el, CompactCoin(POOL_DEPOSIT), frozenset(), spp),
        }
        return with_ledger(nes, pools=dict(sorted(pools.items())), vrfs=vrfs)
    if pv11:  # re-register: updateFutureVRFKeyHash
        prev = ps.ps_future_stake_pool_params.get(pool)
        if prev is None:
            vrfs[vrf_hash] = 1
        elif prev.spp_vrf != vrf_hash:
            vrfs.pop(prev.spp_vrf, None)
            vrfs[vrf_hash] = 1
    retiring = {k: v for k, v in ps.ps_retiring.items() if k != pool}
    future = {**ps.ps_future_stake_pool_params, pool: spp}
    return with_ledger(nes, future=future, retiring=retiring, vrfs=dict(sorted(vrfs.items())))


def retire_pool(nes: Any, pool: Any, epoch: int) -> Any:
    """``RetirePoolTxCert pool epoch`` (Pool.hs:307-324)."""
    return with_ledger(nes, retiring={**_ps(nes).ps_retiring, pool: epoch})


def _set_delegators(nes: Any, pool: Any, delegators: frozenset[Any]) -> Any:
    ps = _ps(nes)
    sps = dataclasses.replace(ps.ps_stake_pools[pool], sps_delegators=delegators)
    return with_ledger(nes, pools={**ps.ps_stake_pools, pool: sps})


def delegate_stake(nes: Any, c: Any, pool: Any) -> Any:
    """``DelegTxCert c (DelegStake pool)``: the account's pool, and both pools' delegators."""
    acc = _accts(nes)
    old = acc[c].stake_pool_delegation
    nes = with_ledger(
        nes, accounts={**acc, c: dataclasses.replace(acc[c], stake_pool_delegation=pool)}
    )
    ps = _ps(nes)
    if old is not None and old in ps.ps_stake_pools:
        nes = _set_delegators(nes, old, ps.ps_stake_pools[old].sps_delegators - {c})
    return _set_delegators(nes, pool, _ps(nes).ps_stake_pools[pool].sps_delegators | {c})


def unregister_account(nes: Any, c: Any) -> Any:
    """``UnRegDepositTxCert c``: the account goes, and its delegator entry."""
    acc = _accts(nes)
    pool = acc.pop(c).stake_pool_delegation
    nes = with_ledger(nes, accounts=acc)
    if pool is not None:
        nes = _set_delegators(nes, pool, _ps(nes).ps_stake_pools[pool].sps_delegators - {c})
    return nes


def pass_epochs(nes: Any, n: int = 1) -> Any:
    for _ in range(n):
        nes, _ = boundary(nes)
    return nes


def _delegated_to(nes: Any, c: Any) -> Any:
    return _accts(nes)[c].stake_pool_delegation


def _pool_delegs(nes: Any, pool: Any) -> frozenset[Any] | None:
    """``expectPoolDelegs`` (PoolSpec.hs): the pool's ``spsDelegators``, ``None`` if gone."""
    sps = _ps(nes).ps_stake_pools.get(pool)
    return None if sps is None else sps.sps_delegators


def _pool_vrf(nes: Any, pool: Any) -> Any:
    """``expectPool``: the registered pool's VRF key hash, ``None`` if not registered."""
    sps = _ps(nes).ps_stake_pools.get(pool)
    return None if sps is None else sps.sps_vrf


def _future_vrf(nes: Any, pool: Any) -> Any:
    """``expectFuturePool``: the future parameters' VRF key hash, if any."""
    spp = _ps(nes).ps_future_stake_pool_params.get(pool)
    return None if spp is None else spp.spp_vrf


# ---------------------------------------------------------------------------
# Conway EpochSpec
# ---------------------------------------------------------------------------


def test_drep_registration_should_succeed() -> None:
    """Conway/Imp/EpochSpec.hs:339-345: ``registerDRep`` then ``passEpoch``.

    The boundary keeps the DRep, recomputes the deposit pot with its deposit
    (``totalObligation``) and, with no proposals, counts a dormant epoch.
    """
    drep = DRepState(100, None, CompactCoin(DREP_DEPOSIT), frozenset())
    nes = with_ledger(base_nes(), dreps={cred(30): drep}, deposited=DREP_DEPOSIT)
    nes = pass_epochs(nes)
    vs = nes.nes_es.es_l_state.ls_cert_state.vstate
    assert dict(vs.vs_dreps) == {cred(30): drep}
    assert vs.vs_num_dormant_epochs == 1
    assert nes.nes_es.es_l_state.ls_utxo_state.utxos_deposited == Coin(DREP_DEPOSIT)
    p = nes.nes_es.es_l_state.ls_utxo_state.utxos_gov_state.cgs_drep_pulsing_state.pulser
    assert dict(p.dp_drep_state) == {cred(30): drep}


# ---------------------------------------------------------------------------
# Conway DelegSpec
# ---------------------------------------------------------------------------


def test_delegate_retire_and_re_register_pool() -> None:
    """Conway/Imp/DelegSpec.hs:473-539: POOLREAP clears the stake delegations of a
    reaped pool's delegators (``removeStakePoolDelegations``, PoolReap.hs:220-221,
    236-238) and keeps their vote delegations; a re-registration before the retirement
    epoch, or in the same transaction as the retirement, cancels it, and POOLREAP's
    promotion keeps the delegators.
    """
    cred_, pool, reward, drep = cred(10), kh(1), cred(20), kh(30)
    nes = register_account(base_nes(), reward)  # registerAccountAddress
    nes = register_pool(nes, pool, vrf(1), reward)
    drep_state = DRepState(100, None, CompactCoin(DREP_DEPOSIT), frozenset({cred_}))
    nes = with_ledger(nes, dreps={cred(30): drep_state})  # registerDRep
    # RegDepositDelegTxCert cred (DelegStakeVote pool (DRepCredential drep))
    acc = {**_accts(nes), cred_: account(0, None, KEY_DEPOSIT, DRepKeyHash(drep))}
    nes = delegate_stake(with_ledger(nes, accounts=acc), cred_, pool)
    assert _delegated_to(nes, cred_) == pool
    pool_lifetime = 2

    # Retired after its expiration: the delegations are cleared.
    nes = retire_pool(nes, pool, nes.nes_el + pool_lifetime)
    nes = pass_epochs(nes, pool_lifetime)
    assert _delegated_to(nes, cred_) is None
    assert _pool_vrf(nes, pool) is None
    nes = register_pool(nes, pool, vrf(1), reward)
    assert _delegated_to(nes, cred_) is None
    assert _accts(nes)[cred_].drep_delegation == DRepKeyHash(drep)  # the vote is kept

    # Re-delegate; re-registered before its expiration: the delegations are kept.
    nes = delegate_stake(nes, cred_, pool)
    nes = retire_pool(nes, pool, nes.nes_el + pool_lifetime)
    nes = pass_epochs(nes, pool_lifetime - 1)
    nes = register_pool(nes, pool, vrf(1), reward)
    assert _delegated_to(nes, cred_) == pool
    nes = pass_epochs(nes, 2)
    assert _delegated_to(nes, cred_) == pool
    assert _pool_delegs(nes, pool) == frozenset({cred_})

    # Retired and re-registered in the same transaction: the delegations are kept.
    nes = retire_pool(nes, pool, nes.nes_el + pool_lifetime)
    nes = register_pool(nes, pool, vrf(1), reward)
    assert dict(_ps(nes).ps_retiring) == {}
    nes = pass_epochs(nes, pool_lifetime)
    assert _delegated_to(nes, cred_) == pool
    assert _accts(nes)[cred_].drep_delegation == DRepKeyHash(drep)


# ---------------------------------------------------------------------------
# Shelley PoolSpec, boundary halves
# ---------------------------------------------------------------------------


def _register_new_pool(nes: Any, n: int, *, pv11: bool = True) -> Any:
    """``registerNewPool`` (pool ``kh(n)``, VRF ``vrf(n)``, reward account ``cred(100+n)``)."""
    reward = cred(100 + n)
    return register_pool(register_account(nes, reward), kh(n), vrf(n), reward, pv11=pv11)


def test_new_pool_parameters_are_adopted_at_the_epoch_boundary_after_re_registration() -> None:
    """PoolSpec.hs:130-154."""
    nes = _register_new_pool(base_nes(), 1)
    initial = _ps(nes).ps_stake_pools[kh(1)].sps_cost
    new = dataclasses.replace(params(kh(1), vrf(1), cred(101)), spp_cost=initial + Coin(100))
    nes = with_ledger(nes, future={kh(1): new})  # the re-registration (same VRF)
    assert _ps(nes).ps_stake_pools[kh(1)].sps_cost == initial
    assert _ps(nes).ps_future_stake_pool_params[kh(1)].spp_cost == initial + Coin(100)
    nes = pass_epochs(nes)
    assert _ps(nes).ps_stake_pools[kh(1)].sps_cost == initial + Coin(100)
    assert kh(1) not in _ps(nes).ps_future_stake_pool_params


def test_re_register_a_pool_and_change_its_delegations_in_the_same_epoch() -> None:
    """PoolSpec.hs:156-187: the promotion keeps the delegators as they are at the
    boundary (``mkStakePoolState e deposit delegators futureParams``, PoolReap.hs:151-166).
    """
    nes = _register_new_pool(_register_new_pool(base_nes(), 1), 2)
    c1, c2 = cred(10), cred(11)
    nes = register_account(register_account(nes, c1), c2)
    nes = delegate_stake(nes, c1, kh(1))
    nes = register_pool(nes, kh(1), vrf(7), cred(101))
    assert _pool_delegs(nes, kh(1)) == frozenset({c1})
    nes = delegate_stake(nes, c2, kh(1))
    assert _pool_delegs(nes, kh(1)) == frozenset({c1, c2})
    nes = pass_epochs(nes)
    assert _pool_delegs(nes, kh(1)) == frozenset({c1, c2})
    assert _pool_vrf(nes, kh(1)) == vrf(7)

    nes = register_pool(nes, kh(1), vrf(8), cred(101))
    assert _pool_delegs(nes, kh(1)) == frozenset({c1, c2})
    nes = unregister_account(nes, c2)
    assert _pool_delegs(nes, kh(1)) == frozenset({c1})
    nes = delegate_stake(nes, c1, kh(2))
    assert _pool_delegs(nes, kh(1)) == frozenset()
    nes = pass_epochs(nes)
    assert _pool_delegs(nes, kh(1)) == frozenset()
    assert _pool_vrf(nes, kh(1)) == vrf(8)


def test_after_the_epoch_changes_reuse_vrfs_that_get_overwritten() -> None:
    """PoolSpec.hs:248-276 (``expectVRFs`` from PV 11): POOLREAP drops the VRF key hash a
    promotion replaces (``danglingVRFKeyHashes``, PoolReap.hs:138-149, 225-228).
    """
    k, v, v1, v2, v3 = kh(1), vrf(1), vrf(11), vrf(12), vrf(13)
    nes = _register_new_pool(base_nes(), 1)
    nes = register_pool(nes, k, v1, cred(101))
    assert set(_vrfs(nes)) == {v, v1}
    nes = register_pool(nes, k, v2, cred(101))
    assert set(_vrfs(nes)) == {v, v2}
    nes = register_pool(nes, k, v3, cred(101))
    assert set(_vrfs(nes)) == {v, v3}
    nes = pass_epochs(nes)
    assert _pool_vrf(nes, k) == v3
    assert set(_vrfs(nes)) == {v3}
    # reuse VRFs that did not get used
    nes = register_pool(register_account(nes, cred(102)), kh(2), v1, cred(102))
    assert _pool_vrf(nes, kh(2)) == v1
    assert set(_vrfs(nes)) == {v1, v3}
    # the original pool can be re-registered with one of the discarded VRFs too
    nes = register_pool(nes, k, v2, cred(101))
    assert set(_vrfs(nes)) == {v1, v2, v3}
    nes = pass_epochs(nes)
    assert set(_vrfs(nes)) == {v1, v2}
    # the original pool can be re-registered with the original VRF too
    nes = register_pool(nes, k, v, cred(101))
    assert set(_vrfs(nes)) == {v, v1, v2}
    nes = pass_epochs(nes)
    assert set(_vrfs(nes)) == {v, v1}


def test_before_the_epoch_changes_reuse_a_vrf_that_gets_overwritten_before_pv11() -> None:
    """PoolSpec.hs:278-295, the ``pvMajor pv < 11`` branch (the devnet genesis is PV 10;
    from PV 11 the registration fails in POOL): the new pool keeps the old VRF, the
    re-registered pool takes its new one at the boundary.
    """
    k, v, v_new, k_new = kh(1), vrf(1), vrf(11), kh(2)
    nes = _register_new_pool(base_nes(), 1, pv11=False)
    nes = register_pool(nes, k, v_new, cred(101), pv11=False)
    nes = register_pool(register_account(nes, cred(102)), k_new, v, cred(102), pv11=False)
    assert (_pool_vrf(nes, k), _pool_vrf(nes, k_new)) == (v, v)
    nes = pass_epochs(nes)
    assert (_pool_vrf(nes, k), _pool_vrf(nes, k_new)) == (v_new, v)
    assert _vrfs(nes) == {}


def test_retiring_a_pool_clears_its_delegations() -> None:
    """PoolSpec.hs:394-413: a delegation made after the retirement certificate is
    cleared too (``delegsToClear`` reads ``spsDelegators`` at the boundary).
    """
    nes = _register_new_pool(base_nes(), 1)
    c1, c2 = cred(10), cred(11)
    nes = delegate_stake(register_account(nes, c1), c1, kh(1))
    nes = retire_pool(nes, kh(1), nes.nes_el + 1)
    assert _pool_delegs(nes, kh(1)) == frozenset({c1})
    nes = delegate_stake(register_account(nes, c2), c2, kh(1))
    assert _pool_delegs(nes, kh(1)) == frozenset({c1, c2})
    nes = pass_epochs(nes)
    assert _pool_delegs(nes, kh(1)) is None
    assert (_delegated_to(nes, c1), _delegated_to(nes, c2)) == (None, None)


@pytest.mark.parametrize("same_key", [True, False], ids=["same-keyhash", "new-keyhash"])
def test_a_retired_pools_vrf_can_be_registered_again(same_key: bool) -> None:
    """PoolSpec.hs:416-424 ("re-register a pool with the same keyhash and VRF") and
    :426-437 ("register a pool with the VRF of a retired pool"): reaping removes the pool, its retirement
    and its VRF occurrence (``removeVRFKeyHashOccurrence``), so the VRF is free again.
    """
    nes = _register_new_pool(base_nes(), 1)
    nes = retire_pool(nes, kh(1), nes.nes_el + 1)
    assert kh(1) in _ps(nes).ps_retiring
    nes = pass_epochs(nes)
    assert _pool_vrf(nes, kh(1)) is None
    assert kh(1) not in _ps(nes).ps_retiring
    assert _vrfs(nes) == {}
    new = kh(1) if same_key else kh(2)
    nes = register_pool(register_account(nes, cred(102)), new, vrf(1), cred(102))
    assert _pool_vrf(nes, new) == vrf(1)
    assert new not in _ps(nes).ps_retiring
    assert set(_vrfs(nes)) == {vrf(1)}


def test_a_pool_registration_is_not_vacuous() -> None:
    """The hand-written POOL effect matches ``pool_state`` (used by the other boundary
    tests) for a new pool.
    """
    nes = _register_new_pool(base_nes(), 1)
    assert _ps(nes).ps_stake_pools[kh(1)] == pool_state(params(kh(1), vrf(1), cred(101)), 0, [])
