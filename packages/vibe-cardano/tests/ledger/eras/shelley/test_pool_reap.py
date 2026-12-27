"""POOLREAP (M7.4.13, EPOCH-04, EPOCH-13).

``PoolReap.hs`` is cardano-ledger 8af7a3a9
eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/PoolReap.hs.
"""

from __future__ import annotations

from fractions import Fraction

import pytest

from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.state.stake_pool import BlsKey, BlsKeyState
from vibe.cardano.ledger.eras.shelley.rules.pool_reap import RetiredPools

from ._boundary import (
    account,
    base_nes,
    boundary,
    cred,
    kh,
    params,
    pool_reap,
    pool_state,
    vrf,
    with_ledger,
)

pytestmark = pytest.mark.unit

DEPOSIT = 500


def _world(**kw: object) -> object:
    """Pools 1 and 2 (reward accounts 50 and 51, account 51 unregistered), pool 3 (reward
    account 50 too); delegators 10, 11 -> pool 1, 12 -> pool 2, 13 -> pool 3.
    """
    p = {i: params(kh(i), vrf(i), cred(50 if i != 2 else 51)) for i in (1, 2, 3)}
    accounts = {
        cred(10): account(1, kh(1), 2),
        cred(11): account(0, kh(1), 2),
        cred(12): account(3, kh(2), 2),
        cred(13): account(4, kh(3), 2),
        cred(50): account(9, None, 2),
    }
    pools = {
        kh(1): pool_state(p[1], DEPOSIT, [cred(10), cred(11)]),
        kh(2): pool_state(p[2], DEPOSIT, [cred(12)]),
        kh(3): pool_state(p[3], DEPOSIT, [cred(13)]),
    }
    base = dict(
        accounts=accounts,
        instant={cred(10): 100, cred(12): 50, cred(13): 70},
        pools=pools,
        vrfs={vrf(1): 1, vrf(2): 1, vrf(3): 1},
        deposited=3 * DEPOSIT + 5 * 2,
        treasury=1000,
    )
    base.update(kw)
    return with_ledger(base_nes(), **base), p


def _ls(nes: object) -> object:
    return nes.nes_es.es_l_state  # type: ignore[attr-defined]


def test_retirement_refunds_clears_delegations_and_removes_the_pools() -> None:
    """Pools 1 and 2 retire at epoch 1 (PoolReap.hs:168-229).

    Pool 1's deposit goes to its registered reward account 50; pool 2's account 51 is
    not registered, so its deposit goes to the treasury. The deposit pot drops by both.
    Their delegators (10, 11, 12) lose their pool delegation, 13 keeps it; the pools
    leave ``psStakePools``/``psRetiring`` and their VRF key hashes lose a reference.
    """
    nes, _ = _world(retiring={kh(1): 1, kh(2): 1, kh(3): 2})
    n1, events = boundary(nes, 1)
    ls = _ls(n1)
    ps = ls.ls_cert_state.pstate
    acc = ls.ls_cert_state.dstate.ds_accounts.accounts_map
    assert list(ps.ps_stake_pools) == [kh(3)]
    assert dict(ps.ps_retiring) == {kh(3): 2}
    assert {k: v.un_non_zero for k, v in ps.ps_vrf_key_hashes.items()} == {vrf(3): 1}
    assert acc[cred(50)].balance == CompactCoin(9 + DEPOSIT)
    assert [acc[cred(c)].stake_pool_delegation for c in (10, 11, 12, 13)] == [
        None,
        None,
        None,
        kh(3),
    ]
    assert len(acc) == 5  # PoolReap may not create or remove accounts
    assert ls.ls_utxo_state.utxos_deposited == Coin(3 * DEPOSIT + 10 - 2 * DEPOSIT)
    assert n1.nes_es.es_chain_account_state.cas_treasury == Coin(1000 + DEPOSIT)
    reaped = [e for e in events if isinstance(e, RetiredPools)]
    assert reaped == [
        RetiredPools(
            {cred(50): {kh(1): CompactCoin(DEPOSIT)}},
            {cred(51): {kh(2): CompactCoin(DEPOSIT)}},
            1,
        )
    ]


def test_two_pools_paying_one_account_add_up() -> None:
    """``Map.fromListWith (<>)`` of the refunds (PoolReap.hs:176-180)."""
    nes, _ = _world(retiring={kh(1): 1, kh(3): 1})
    n1, events = boundary(nes, 1)
    acc = _ls(n1).ls_cert_state.dstate.ds_accounts.accounts_map
    assert acc[cred(50)].balance == CompactCoin(9 + 2 * DEPOSIT)
    (ev,) = [e for e in events if isinstance(e, RetiredPools)]
    assert ev.refund_pools == {
        cred(50): {kh(1): CompactCoin(DEPOSIT), kh(3): CompactCoin(DEPOSIT)}
    }


def test_snap_runs_before_poolreap() -> None:
    """EPOCH runs SNAP, then POOLREAP (Conway Epoch.hs:289-294): the mark taken at the
    boundary where a pool retires still has the pool, its delegations, and not the
    refund; the next mark has neither the pool nor the refund's absence.
    """
    nes, _ = _world(retiring={kh(1): 1})
    n1, _ = boundary(nes, 1)
    mark1 = n1.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot
    assert kh(1) in mark1.ss_stake_pools_snap_shot
    assert mark1.ss_stake_pools_snap_shot[kh(1)].spss_stake == CompactCoin(101)
    assert cred(50) not in mark1.ss_active_stake.un_active_stake  # not delegating
    n2, _ = boundary(n1, 2)
    mark2 = n2.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot
    assert kh(1) not in mark2.ss_stake_pools_snap_shot
    assert cred(10) not in mark2.ss_active_stake.un_active_stake


def test_future_params_promoted_after_snap() -> None:
    """EPOCH-04: re-registered parameters take effect in POOLREAP, after SNAP
    (PoolReap.hs:151-166): the mark taken at that boundary still has the old pledge,
    cost and VRF key; the pool keeps its deposit and delegators; the new BLS key is
    stamped with the epoch entered; the replaced VRF key hash is dropped.
    """
    nes, p = _world()
    new = params(kh(1), vrf(7), cred(50), pledge=11, cost=13, margin=Fraction(1, 3))
    new = type(new)(**{**{f: getattr(new, f) for f in new.__dataclass_fields__},
                       "spp_bls_key": BlsKey(b"\x01" * 96, b"\x02" * 48)})  # fmt: skip
    orphan = params(kh(8), vrf(8), cred(50))  # future params of an unregistered pool
    nes = with_ledger(
        nes, future={kh(1): new, kh(8): orphan}, vrfs={vrf(1): 1, vrf(7): 1, vrf(2): 1, vrf(3): 1}
    )
    n1, _ = boundary(nes, 4)
    spss = n1.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot.ss_stake_pools_snap_shot[kh(1)]
    assert (spss.spss_vrf, spss.spss_pledge, spss.spss_cost) == (vrf(1), Coin(0), Coin(0))
    ps = _ls(n1).ls_cert_state.pstate
    sps = ps.ps_stake_pools[kh(1)]
    assert (sps.sps_vrf, sps.sps_pledge, sps.sps_cost) == (vrf(7), Coin(11), Coin(13))
    assert sps.sps_margin.unbound_rational() == Fraction(1, 3)
    assert sps.sps_deposit == CompactCoin(DEPOSIT)
    assert sps.sps_delegators == frozenset({cred(10), cred(11)})
    assert sps.sps_bls_key == BlsKeyState(BlsKey(b"\x01" * 96, b"\x02" * 48), 4)
    assert kh(8) not in ps.ps_stake_pools
    assert dict(ps.ps_future_stake_pool_params) == {}
    assert {k: v.un_non_zero for k, v in ps.ps_vrf_key_hashes.items()} == {
        vrf(7): 1,
        vrf(2): 1,
        vrf(3): 1,
    }
    n2, _ = boundary(n1, 5)
    spss2 = n2.nes_es.es_snapshots.ss_stake_mark.ms_snap_shot.ss_stake_pools_snap_shot[kh(1)]
    assert (spss2.spss_vrf, spss2.spss_pledge) == (vrf(7), Coin(11))


def test_promoted_and_retiring_pool_refunds_from_the_promoted_state() -> None:
    """``retiringPools`` is read from the promoted ``psStakePools`` (PoolReap.hs:168-174):
    a pool that re-registered with a new reward account and retires at the same
    boundary is refunded to the new account, and its new VRF key loses the reference.
    """
    nes, _ = _world(retiring={kh(2): 1}, vrfs={vrf(1): 1, vrf(2): 1, vrf(3): 1, vrf(9): 1})
    nes = with_ledger(nes, future={kh(2): params(kh(2), vrf(9), cred(50))})
    n1, _ = boundary(nes, 1)
    ls = _ls(n1)
    acc = ls.ls_cert_state.dstate.ds_accounts.accounts_map
    assert acc[cred(50)].balance == CompactCoin(9 + DEPOSIT)
    assert n1.nes_es.es_chain_account_state.cas_treasury == Coin(1000)
    assert {k: v.un_non_zero for k, v in ls.ls_cert_state.pstate.ps_vrf_key_hashes.items()} == {
        vrf(1): 1,
        vrf(3): 1,
    }


def test_vrf_key_hash_counts_drop_by_one() -> None:
    """``removeVRFKeyHashOccurrence`` = ``Map.update (mapNonZero (subtract 1))``
    (CertState.hs:513-519): a count of 2 becomes 1, a count of 1 goes.
    """
    nes, _ = _world(retiring={kh(1): 1, kh(2): 1}, vrfs={vrf(1): 2, vrf(2): 1, vrf(3): 1})
    n1, _ = boundary(nes, 1)
    vrfs = _ls(n1).ls_cert_state.pstate.ps_vrf_key_hashes
    assert {k: v.un_non_zero for k, v in vrfs.items()} == {vrf(1): 1, vrf(3): 1}


def test_nothing_retires_outside_its_epoch() -> None:
    nes, _ = _world(retiring={kh(1): 3})
    n1, events = boundary(nes, 2)
    ps = _ls(n1).ls_cert_state.pstate
    assert set(ps.ps_stake_pools) == {kh(1), kh(2), kh(3)} and dict(ps.ps_retiring) == {kh(1): 3}
    assert _ls(n1).ls_utxo_state.utxos_deposited == _ls(nes).ls_utxo_state.utxos_deposited
    assert [e for e in events if isinstance(e, RetiredPools)] == [RetiredPools({}, {}, 2)]


def test_the_deposit_pot_drops_by_the_word64_sum_of_unclaimed_and_refunded() -> None:
    """``utxosDeposited <-> fromCompact (unclaimed <> refunded)`` (PoolReap.hs:219): the
    two pot shares add as ``CompactForm Coin``, whose ``<>`` is ``Sum Word64``
    (cardano-ledger-core Coin.hs:148-151), so a sum of 2^64 wraps to 0 before the
    subtraction. Only the treasury and the account see the shares. EPOCH then sets the
    pot to the total obligation (Conway Epoch.hs:357), so POOLREAP's own output is read.
    """
    half = 2**63
    p = {i: params(kh(i), vrf(i), cred(50 if i != 2 else 51)) for i in (1, 2)}
    nes, _ = _world(
        pools={
            kh(1): pool_state(p[1], half, [cred(10), cred(11)]),
            kh(2): pool_state(p[2], half, [cred(12)]),
        },
        retiring={kh(1): 1, kh(2): 1},
        deposited=1234,
    )
    assert pool_reap(nes, 1).pr_utxo_st.utxos_deposited == Coin(1234)
    n1, _ = boundary(nes, 1)
    ls = _ls(n1)
    assert ls.ls_utxo_state.utxos_deposited == Coin(5 * 2)  # the account deposits
    assert n1.nes_es.es_chain_account_state.cas_treasury == Coin(1000 + half)
    assert ls.ls_cert_state.dstate.ds_accounts.accounts_map[cred(50)].balance == CompactCoin(
        9 + half
    )
