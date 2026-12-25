"""Transcription of the Shelley Imp ``PoolSpec`` (M7.4.10), run at Conway PV 9, 10 and 11.

Source: cardano-ledger 8af7a3a9
eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/Imp/PoolSpec.hs (``PoolSpec.hs``).
Conway runs it once per era version (``withImpInitEachEraVersion``,
eras/shelley/impl/testlib/Test/Cardano/Ledger/Shelley/ImpTest.hs:743-753; Conway
Imp.hs runs ``Babbage.spec`` then the Shelley spec), so every case is parametrised over
PV 9, 10 and 11. The harness (``conway/_certs.py``) runs the certificates through POOL and
DELEG as CERTS does, and ``passEpoch`` as SNAP and POOLREAP.

Not transcribed, and why:

* "register a pool with an owner w/o a vkey witness" (PoolSpec.hs:79-96) is a UTXOW
  failure (``MissingVKeyWitnessesUTXOW``): UTXOW is M7.4.8's.
* "Two Pools" (PoolSpec.hs:441-556) checks the reward update's events (RUPD, M7.4.15).
* Babbage ``Imp/PoolSpec.hs`` has one case, "Pool to pool member rewards"
  (eras/babbage/impl/testlib/Test/Cardano/Ledger/Babbage/Imp/PoolSpec.hs:37-98): it is in
  ``babbageEraSpecificSpec`` (pre-Conway accounts) and checks reward events (M7.4.15).
"""

from __future__ import annotations

import dataclasses

import pytest

from vibe.cardano.ledger.core.base_types import Mismatch
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state.stake_pool import PoolMetadata
from vibe.cardano.ledger.eras.conway.tx_cert import ConwayUnRegCert, RegPool, RetirePool
from vibe.cardano.ledger.eras.shelley.rules.pool import (
    PoolMedataHashTooBig,
    StakePoolCostTooLowPOOL,
    StakePoolNotRegisteredOnKeyPOOL,
    StakePoolRetirementWrongEpochPOOL,
    VRFKeyHashAlreadyRegistered,
    WrongNetworkPOOL,
)

from ..conway._certs import E_MAX, KEY_DEPOSIT, MIN_POOL_COST, Imp, PoolFailure

pytestmark = pytest.mark.unit

PVS = pytest.mark.parametrize("pv", [9, 10, 11])


def _pf(f: object) -> PoolFailure:
    return PoolFailure(f)


def _future_vrf(imp: Imp, pool: object) -> object:
    fps = imp.pstate.ps_future_stake_pool_params
    return None if pool not in fps else fps[pool].spp_vrf


def _pool_vrf(imp: Imp, pool: object) -> object:
    sps = imp.pstate.ps_stake_pools.get(pool)
    return None if sps is None else sps.sps_vrf


def _retiring(imp: Imp, pool: object) -> bool:
    return pool in imp.pstate.ps_retiring


def _retire(imp: Imp, pool: object, interval: int) -> RetirePool:
    """``retirePoolTx`` (PoolSpec.hs:566-571)."""
    return RetirePool(pool, imp.epoch + interval)  # type: ignore[arg-type]


# -- Register and re-register pools ----------------------------------------------------


@PVS
def test_register_a_pool_with_too_low_cost(pv: int) -> None:
    """PoolSpec.hs:42-50."""
    imp = Imp(pv)
    kh, v = imp.fresh_key_hash(), imp.fresh_vrf()
    too_low = MIN_POOL_COST - 1
    imp.submit_failing(
        [RegPool(imp.pool_params(kh, v, cost=too_low))],
        [_pf(StakePoolCostTooLowPOOL(Mismatch(Coin(too_low), Coin(MIN_POOL_COST))))],
    )


@PVS
def test_re_register_a_pool_with_too_low_cost(pv: int) -> None:
    """PoolSpec.hs:52-60."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    imp.submit_failing(
        [RegPool(imp.pool_params(kh, v, cost=0))],
        [_pf(StakePoolCostTooLowPOOL(Mismatch(Coin(0), Coin(MIN_POOL_COST))))],
    )


@PVS
def test_register_a_pool_with_a_staking_address_having_the_wrong_network_id(pv: int) -> None:
    """PoolSpec.hs:62-77 (PV 5 on: ``WrongNetworkPOOL (Mismatch Mainnet Testnet)``)."""
    from vibe.cardano.ledger.core.base_types import Network

    imp = Imp(pv)
    bad = imp.account_address(imp.fresh_cred(), network=1)
    kh = imp.fresh_key_hash()
    imp.submit_failing(
        [RegPool(imp.pool_params(kh, account=bad))],
        [_pf(WrongNetworkPOOL(Mismatch(Network.MAINNET, Network.TESTNET), kh))],
    )


@PVS
@pytest.mark.parametrize("extra", [1, 50])
def test_register_a_pool_with_too_big_metadata(pv: int, extra: int) -> None:
    """PoolSpec.hs:100-114 (``hashSize`` of Blake2b-256 is 32; sizes 33 to 82)."""
    from vibe.cardano.ledger.core.base_types import Url

    imp = Imp(pv)
    size = 32 + extra
    md = PoolMetadata(Url("https://example.com"), bytes(size))
    kh = imp.fresh_key_hash()
    imp.submit_failing(
        [RegPool(imp.pool_params(kh, metadata=md))], [_pf(PoolMedataHashTooBig(kh, size))]
    )


@PVS
def test_register_a_new_pool_with_an_already_registered_vrf(pv: int) -> None:
    """PoolSpec.hs:116-128."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    kh_new = imp.fresh_key_hash()
    certs = [RegPool(imp.pool_params(kh_new, v))]
    if pv < 11:
        imp.submit(*certs)
        assert _pool_vrf(imp, kh_new) == v
    else:
        imp.submit_failing(certs, [_pf(VRFKeyHashAlreadyRegistered(kh_new, v))])
        assert _pool_vrf(imp, kh_new) is None
    assert _pool_vrf(imp, kh) == v


@PVS
def test_new_pool_parameters_are_adopted_at_the_epoch_boundary_after_re_registration(
    pv: int,
) -> None:
    """PoolSpec.hs:130-154."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    initial = imp.pstate.ps_stake_pools[kh].sps_cost
    new_cost = Coin(initial.un_coin + 100)
    imp.register_pool_params(imp.pool_params(kh, v, cost=new_cost.un_coin))
    assert imp.pstate.ps_stake_pools[kh].sps_cost == initial
    assert imp.pstate.ps_future_stake_pool_params[kh].spp_cost == new_cost
    imp.pass_epoch()
    assert imp.pstate.ps_stake_pools[kh].sps_cost == new_cost
    assert kh not in imp.pstate.ps_future_stake_pool_params


@PVS
def test_re_register_a_pool_and_change_its_delegations_in_the_same_epoch(pv: int) -> None:
    """PoolSpec.hs:156-187."""
    from vibe.cardano.ledger.eras.conway.tx_cert import ConwayDelegCert, DelegStake

    imp = Imp(pv)
    pool, _ = imp.register_new_pool()
    pool2, _ = imp.register_new_pool()
    s1, s2 = imp.fresh_cred(), imp.fresh_cred()
    imp.register_stake_credential(s1)
    imp.register_stake_credential(s2)
    imp.submit(ConwayDelegCert(s1, DelegStake(pool)))
    imp.register_pool_params(imp.pool_params(pool, imp.fresh_vrf()))
    assert imp.pool_delegs(pool) == {s1}
    imp.submit(ConwayDelegCert(s2, DelegStake(pool)))
    assert imp.pool_delegs(pool) == {s1, s2}
    imp.pass_epoch()
    assert imp.pool_delegs(pool) == {s1, s2}
    imp.register_pool_params(imp.pool_params(pool, imp.fresh_vrf()))
    assert imp.pool_delegs(pool) == {s1, s2}
    imp.submit(ConwayUnRegCert(s2, KEY_DEPOSIT))
    assert imp.pool_delegs(pool) == {s1}
    imp.submit(ConwayDelegCert(s1, DelegStake(pool2)))
    assert imp.pool_delegs(pool) == frozenset()
    imp.pass_epoch()
    assert imp.pool_delegs(pool) == frozenset()


@PVS
def test_re_register_a_pool_with_an_already_registered_vrf(pv: int) -> None:
    """PoolSpec.hs:189-205."""
    imp = Imp(pv)
    kh1, v1 = imp.register_new_pool()
    kh2, v2 = imp.register_new_pool()
    certs = [RegPool(imp.pool_params(kh1, v2))]
    if pv < 11:
        imp.submit(*certs)
        assert _pool_vrf(imp, kh1) == v1
        assert _future_vrf(imp, kh1) == v2
        imp.pass_epoch()
        assert _pool_vrf(imp, kh1) == v2
        assert _pool_vrf(imp, kh2) == v2
    else:
        imp.submit_failing(certs, [_pf(VRFKeyHashAlreadyRegistered(kh1, v2))])
        assert _pool_vrf(imp, kh1) == v1
        assert _future_vrf(imp, kh1) is None


@PVS
def test_re_register_a_pool_with_its_own_vrf(pv: int) -> None:
    """PoolSpec.hs:207-214."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    imp.register_pool_params(imp.pool_params(kh, v))
    assert _pool_vrf(imp, kh) == v
    assert _future_vrf(imp, kh) == v
    imp.pass_epoch()
    assert _pool_vrf(imp, kh) == v
    assert _future_vrf(imp, kh) is None


@PVS
def test_re_register_a_pool_with_a_fresh_vrf(pv: int) -> None:
    """PoolSpec.hs:216-228."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    v_new = imp.fresh_vrf()
    imp.register_pool_params(imp.pool_params(kh, v_new))
    assert _pool_vrf(imp, kh) == v
    assert _future_vrf(imp, kh) == v_new
    imp.pass_epoch()
    assert _pool_vrf(imp, kh) == v_new
    imp.expect_vrfs(v_new)
    kh_new = imp.fresh_key_hash()
    imp.register_pool_params(imp.pool_params(kh_new, v))
    imp.expect_vrfs(v, v_new)


@PVS
def test_register_a_new_pool_with_the_vrf_of_a_re_registered_pool(pv: int) -> None:
    """PoolSpec.hs:230-246."""
    imp = Imp(pv)
    kh, _ = imp.register_new_pool()
    v_new = imp.fresh_vrf()
    imp.register_pool_params(imp.pool_params(kh, v_new))
    imp.pass_epoch()
    kh_new = imp.fresh_key_hash()
    certs = [RegPool(imp.pool_params(kh_new, v_new))]
    if pv < 11:
        imp.submit(*certs)
        assert _pool_vrf(imp, kh) == v_new
        assert _pool_vrf(imp, kh_new) == v_new
    else:
        imp.submit_failing(certs, [_pf(VRFKeyHashAlreadyRegistered(kh_new, v_new))])


@PVS
def test_after_the_epoch_changes_reuse_vrfs_that_get_overwritten(pv: int) -> None:
    """PoolSpec.hs:248-276."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    v1 = imp.fresh_vrf()
    imp.register_pool_params(imp.pool_params(kh, v1))
    imp.expect_vrfs(v, v1)
    v2 = imp.fresh_vrf()
    imp.register_pool_params(imp.pool_params(kh, v2))
    imp.expect_vrfs(v, v2)
    v3 = imp.fresh_vrf()
    imp.register_pool_params(imp.pool_params(kh, v3))
    imp.expect_vrfs(v, v3)
    imp.pass_epoch()
    assert _pool_vrf(imp, kh) == v3
    imp.expect_vrfs(v3)
    kh_new = imp.fresh_key_hash()
    imp.register_pool_params(imp.pool_params(kh_new, v1))
    assert _pool_vrf(imp, kh_new) == v1
    imp.expect_vrfs(v1, v3)
    imp.register_pool_params(imp.pool_params(kh, v2))
    imp.expect_vrfs(v1, v2, v3)
    imp.pass_epoch()
    imp.expect_vrfs(v1, v2)
    imp.register_pool_params(imp.pool_params(kh, v))
    imp.expect_vrfs(v, v1, v2)
    imp.pass_epoch()
    imp.expect_vrfs(v, v1)


@PVS
def test_before_the_epoch_changes_try_to_reuse_vrfs_that_get_overwritten(pv: int) -> None:
    """PoolSpec.hs:278-295."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    v_new = imp.fresh_vrf()
    imp.register_pool_params(imp.pool_params(kh, v_new))
    kh_new = imp.fresh_key_hash()
    certs = [RegPool(imp.pool_params(kh_new, v))]
    if pv < 11:
        imp.submit(*certs)
        assert _pool_vrf(imp, kh) == v
        assert _pool_vrf(imp, kh_new) == v
        imp.pass_epoch()
        assert _pool_vrf(imp, kh) == v_new
        assert _pool_vrf(imp, kh_new) == v
    else:
        imp.submit_failing(certs, [_pf(VRFKeyHashAlreadyRegistered(kh_new, v))])


# -- Retiring pools ----------------------------------------------------------------------


@PVS
def test_retire_an_unregistered_pool(pv: int) -> None:
    """PoolSpec.hs:298-301."""
    imp = Imp(pv)
    kh_new = imp.fresh_key_hash()
    imp.submit_failing([_retire(imp, kh_new, 10)], [_pf(StakePoolNotRegisteredOnKeyPOOL(kh_new))])


@PVS
def test_retire_a_pool_with_too_high_a_retirement_epoch(pv: int) -> None:
    """PoolSpec.hs:303-319."""
    imp = Imp(pv)
    kh, _ = imp.register_new_pool()
    cur = imp.epoch
    supplied = cur + E_MAX + 1
    imp.submit_failing(
        [_retire(imp, kh, E_MAX + 1)],
        [
            _pf(
                StakePoolRetirementWrongEpochPOOL(
                    Mismatch(supplied, cur), Mismatch(supplied, cur + E_MAX)
                )
            )
        ],
    )
    assert not _retiring(imp, kh)


@PVS
def test_retire_a_pool_with_too_low_a_retirement_epoch(pv: int) -> None:
    """PoolSpec.hs:321-333."""
    imp = Imp(pv)
    kh, _ = imp.register_new_pool()
    cur = imp.epoch
    imp.submit_failing(
        [_retire(imp, kh, 0)],
        [_pf(StakePoolRetirementWrongEpochPOOL(Mismatch(cur, cur), Mismatch(cur, cur + E_MAX)))],
    )
    assert not _retiring(imp, kh)


@PVS
def test_re_register_a_retiring_pool_with_an_already_registered_vrf(pv: int) -> None:
    """PoolSpec.hs:335-351."""
    imp = Imp(pv)
    kh1, _ = imp.register_new_pool()
    _, v2 = imp.register_new_pool()
    imp.submit(_retire(imp, kh1, 10))
    certs = [RegPool(imp.pool_params(kh1, v2))]
    if pv < 11:
        imp.submit(*certs)
        assert not _retiring(imp, kh1)
        assert _future_vrf(imp, kh1) == v2
        imp.pass_epoch()
        assert _pool_vrf(imp, kh1) == v2
    else:
        imp.submit_failing(certs, [_pf(VRFKeyHashAlreadyRegistered(kh1, v2))])
        assert _retiring(imp, kh1)
        assert _future_vrf(imp, kh1) is None


@PVS
def test_re_register_retiring_pool_with_its_own_vrf(pv: int) -> None:
    """PoolSpec.hs:353-359."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    imp.submit(_retire(imp, kh, 10))
    assert _retiring(imp, kh)
    imp.register_pool_params(imp.pool_params(kh, v))
    assert _pool_vrf(imp, kh) == v
    assert not _retiring(imp, kh)


@PVS
def test_re_register_a_retiring_pool_with_a_fresh_vrf(pv: int) -> None:
    """PoolSpec.hs:361-373."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    imp.submit(_retire(imp, kh, 10))
    v_new = imp.fresh_vrf()
    imp.register_pool_params(imp.pool_params(kh, v_new))
    assert not _retiring(imp, kh)
    assert _future_vrf(imp, kh) == v_new
    imp.pass_epoch()
    assert _pool_vrf(imp, kh) == v_new
    imp.expect_vrfs(v_new)
    imp.register_pool_params(imp.pool_params(imp.fresh_key_hash(), v))


@PVS
def test_register_a_pool_with_the_vrf_of_a_retiring_pool(pv: int) -> None:
    """PoolSpec.hs:375-392."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    imp.submit(_retire(imp, kh, 1))
    kh_new = imp.fresh_key_hash()
    certs = [RegPool(imp.pool_params(kh_new, v))]
    if pv < 11:
        imp.submit(*certs)
        assert _pool_vrf(imp, kh_new) == v
    else:
        imp.submit_failing(certs, [_pf(VRFKeyHashAlreadyRegistered(kh_new, v))])
        assert _pool_vrf(imp, kh_new) is None
    assert _retiring(imp, kh)
    imp.pass_epoch(1)
    assert not _retiring(imp, kh_new)
    assert _pool_vrf(imp, kh) is None


@PVS
def test_retiring_a_pool_clears_its_delegations(pv: int) -> None:
    """PoolSpec.hs:394-413."""
    from vibe.cardano.ledger.eras.conway.tx_cert import ConwayDelegCert, DelegStake

    imp = Imp(pv)
    pool, _ = imp.register_new_pool()
    s1 = imp.fresh_cred()
    imp.register_stake_credential(s1)
    imp.submit(ConwayDelegCert(s1, DelegStake(pool)))
    imp.submit(_retire(imp, pool, 1))
    assert imp.pool_delegs(pool) == {s1}
    s2 = imp.fresh_cred()
    imp.register_stake_credential(s2)
    imp.submit(ConwayDelegCert(s2, DelegStake(pool)))
    assert imp.pool_delegs(pool) == {s1, s2}
    imp.pass_epoch(1)
    assert imp.pool_delegs(pool) is None


# -- Retired pools -------------------------------------------------------------------------


@PVS
def test_re_register_a_pool_with_the_same_keyhash_and_vrf(pv: int) -> None:
    """PoolSpec.hs:416-424."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    imp.submit(_retire(imp, kh, 1))
    imp.pass_epoch(1)
    assert _pool_vrf(imp, kh) is None
    imp.register_pool_params(imp.pool_params(kh, v))
    assert _pool_vrf(imp, kh) == v
    imp.expect_vrfs(v)


@PVS
def test_register_a_pool_with_the_vrf_of_a_retired_pool(pv: int) -> None:
    """PoolSpec.hs:426-437."""
    imp = Imp(pv)
    kh, v = imp.register_new_pool()
    imp.submit(_retire(imp, kh, 1))
    assert _retiring(imp, kh)
    imp.pass_epoch(1)
    assert not _retiring(imp, kh)
    kh_new = imp.fresh_key_hash()
    imp.register_pool_params(imp.pool_params(kh_new, v))
    assert _pool_vrf(imp, kh_new) == v
    assert not _retiring(imp, kh_new)
    imp.expect_vrfs(v)


# -- POOL's own events and state (Pool.hs:262-324) ----------------------------------------


@PVS
def test_registration_events_and_deposit(pv: int) -> None:
    """``RegisterPool`` / ``ReregisterPool`` events (Pool.hs:271, 296); the deposit is the
    current ``ppPoolDeposit`` and does not change on re-registration (Pool.hs:275, 300).
    """
    from vibe.cardano.ledger.eras.shelley.rules.pool import RegisterPool, ReregisterPool

    imp = Imp(pv)
    kh, v = imp.fresh_key_hash(), imp.fresh_vrf()
    pps = imp.pool_params(kh, v)
    imp.register_pool_params(pps)
    assert imp.events == [RegisterPool(kh)]
    sps = imp.pstate.ps_stake_pools[kh]
    assert sps.sps_deposit.un_compact_coin == imp.pparams.cpp_pool_deposit.un_compact_coin
    assert sps.sps_delegators == frozenset()
    imp.register_pool_params(dataclasses.replace(pps, spp_pledge=Coin(7)))
    assert imp.events == [ReregisterPool(kh)]
    assert imp.pstate.ps_stake_pools[kh] == sps
