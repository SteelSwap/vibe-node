"""SNAP and the snapshot functions (M7.4.13, EPOCH-12).

Each test names the Haskell function it checks (cardano-ledger 8af7a3a9):
``SnapShots.hs`` is libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs,
``Snap.hs`` eras/shelley/impl/src/Cardano/Ledger/Shelley/Rules/Snap.hs.
"""

from __future__ import annotations

import random
from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.core_types import ScriptHash
from vibe.cardano.ledger.core.base_types import unsafe_non_zero
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.state.leios_committee import (
    EMPTY_LEIOS_COMMITTEE,
    select_leios_committee,
)
from vibe.cardano.ledger.core.state.pool_distr import IndividualPoolStake, PoolDistr
from vibe.cardano.ledger.core.state.snapshots import (
    MarkSnapShot,
    SnapShot,
    calculate_pool_distr,
    calculate_pool_stake,
    empty_snap_shots,
    mk_go_snap_shot,
    mk_set_snap_shot,
    snap_shot_from_instant_stake,
    sum_stake_per_pool,
)
from vibe.cardano.ledger.core.state.stake import ActiveStake, Stake, StakeWithDelegation
from vibe.cardano.ledger.eras.shelley.rules.snap import SNAP, SnapEnv, StakeDistEvent
from vibe.cardano.ledger.small_steps import (
    IRC,
    TRC,
    VALIDATE_ALL,
    ApplySTSOpts,
    AssertionPolicy,
    EventPolicy,
    apply_sts,
    apply_sts_opts,
    reapply_sts,
)

from ._boundary import account, base_nes, boundary, cred, kh, params, pool_state, vrf, with_ledger

pytestmark = pytest.mark.unit

_U64 = 2**64


def _swd(stake: int, pool: int) -> StakeWithDelegation:
    return StakeWithDelegation(unsafe_non_zero(CompactCoin(stake)), kh(pool))


def test_empty_snap_shots_is_haskells() -> None:
    """``emptySnapShots`` (SnapShots.hs:578-587): total 1, epoch 0, size 0, fee 0."""
    ss = empty_snap_shots()
    assert ss.ss_stake_mark.ms_epoch_no == 0 and ss.ss_stake_mark.ms_leios_committee_size == 0
    for snap in (ss.ss_stake_mark.ms_snap_shot, ss.ss_stake_set.ss_snap_shot):
        assert dict(snap.ss_active_stake.un_active_stake) == {}
        assert snap.ss_total_active_stake.un_non_zero == Coin(1)
        assert dict(snap.ss_stake_pools_snap_shot) == {}
    assert ss.ss_stake_go.gs_snap_shot == ss.ss_stake_set.ss_snap_shot
    empty_pd = PoolDistr({}, unsafe_non_zero(Coin(1)))
    assert ss.ss_stake_mark_pool_distr == empty_pd == ss.ss_stake_set.ss_pool_distr
    assert ss.ss_stake_set.ss_leios_committee == EMPTY_LEIOS_COMMITTEE
    assert ss.ss_fee == Coin(0)
    # The SNAP rule's initial rule is the same value.
    assert apply_sts(SNAP, IRC(None)) == ss


def _three_pool_state() -> tuple[object, dict[str, object]]:
    """Pools 1 (two delegators, one owner self-delegating), 2 (one delegator with no
    stake), 3 (no delegators); a credential delegating to unregistered pool 9.
    """
    p1 = params(kh(1), vrf(1), cred(50), pledge=7, cost=3, margin=Fraction(1, 10),
                owners=[kh(10), kh(99)])  # fmt: skip
    p2 = params(kh(2), vrf(2), cred(51))
    p3 = params(kh(3), vrf(3), cred(52))
    accounts = {
        cred(10): account(5, kh(1)),  # owner of pool 1, delegating to it
        cred(11): account(0, kh(1)),
        cred(12): account(0, kh(2)),  # registered and delegating, but no stake
        cred(13): account(4, kh(9)),  # to an unregistered pool: still active stake
        cred(14): account(8, None),  # not delegating
    }
    instant = {cred(10): 100, cred(11): 30, cred(13): 6, cred(14): 1000, cred(15): 77}
    pools = {
        kh(1): pool_state(p1, 500, [cred(10), cred(11)]),
        kh(2): pool_state(p2, 500, [cred(12)]),
        kh(3): pool_state(p3, 500, []),
    }
    nes = with_ledger(base_nes(), accounts=accounts, instant=instant, pools=pools, fees=21)
    return nes, {"p1": p1, "p2": p2, "p3": p3}


def test_snap_shot_from_instant_stake_is_haskells() -> None:
    """``snapShotFromInstantStake`` (SnapShots.hs:619-631) with ``mkStakePoolSnapShot``
    (:217-258): active stake is registered + delegated + non-zero (stake + balance,
    Stake.hs:225-255); the denominator counts stake delegated to unregistered pools.
    """
    nes, _ = _three_pool_state()
    ls = nes.nes_es.es_l_state
    cs = ls.ls_cert_state
    snap = snap_shot_from_instant_stake(ls.ls_utxo_state.utxos_instant_stake, cs.dstate, cs.pstate)
    active = dict(snap.ss_active_stake.un_active_stake)
    assert active == {cred(10): _swd(105, 1), cred(11): _swd(30, 1), cred(13): _swd(10, 9)}
    assert snap.ss_total_active_stake.un_non_zero == Coin(145)
    pools = snap.ss_stake_pools_snap_shot
    assert list(pools) == [kh(1), kh(2), kh(3)]
    s1 = pools[kh(1)]
    assert s1.spss_stake == CompactCoin(135)
    assert s1.spss_stake_ratio == Fraction(135, 145)
    assert s1.spss_self_delegated_owners == frozenset({kh(10)})
    assert s1.spss_self_delegated_owners_stake == Coin(105)
    assert (s1.spss_pledge, s1.spss_cost, s1.spss_num_delegators) == (Coin(7), Coin(3), 1 + 1)
    assert s1.spss_vrf == vrf(1) and s1.spss_account_id.credential == cred(50)
    assert (pools[kh(2)].spss_stake, pools[kh(2)].spss_num_delegators) == (CompactCoin(0), 1)
    assert pools[kh(2)].spss_stake_ratio == Fraction(0)
    assert (pools[kh(3)].spss_stake, pools[kh(3)].spss_num_delegators) == (CompactCoin(0), 0)


def test_calculate_pool_distr_keeps_pools_with_delegators_only() -> None:
    """``calculatePoolDistr'`` (SnapShots.hs:650-667): ``guard (spssNumDelegators > 0)``.

    Pool 2 has a delegator and no stake: it stays, with sigma 0. Pool 3 has no
    delegator: it is dropped. The total is the snapshot's total active stake (145),
    not the sum over registered pools (135).
    """
    nes, _ = _three_pool_state()
    ls = nes.nes_es.es_l_state
    cs = ls.ls_cert_state
    snap = snap_shot_from_instant_stake(ls.ls_utxo_state.utxos_instant_stake, cs.dstate, cs.pstate)
    pd = calculate_pool_distr(snap)
    assert pd == PoolDistr(
        {
            kh(1): IndividualPoolStake(Fraction(135, 145), CompactCoin(135), vrf(1), None),
            kh(2): IndividualPoolStake(Fraction(0), CompactCoin(0), vrf(2), None),
        },
        unsafe_non_zero(Coin(145)),
    )
    assert all(type(v.individual_pool_stake) is Fraction for v in pd.un_pool_distr.values())


def test_snap_rotates_mark_set_go() -> None:
    """``snapTransition`` (Snap.hs:75-104): new mark stamped with the epoch entered,
    old mark -> set (with its PoolDistr), old set -> go, the fee pot recorded.
    """
    nes, _ = _three_pool_state()
    old = nes.nes_es.es_snapshots
    ls = nes.nes_es.es_l_state
    ((s1, failures), events) = apply_sts_opts(
        SNAP, _return_events(), TRC(SnapEnv(ls, None), old, 7)
    )
    assert failures == ()
    cs = ls.ls_cert_state
    mark = snap_shot_from_instant_stake(ls.ls_utxo_state.utxos_instant_stake, cs.dstate, cs.pstate)
    assert s1.ss_stake_mark == MarkSnapShot(mark, 7, 0)
    assert s1.ss_stake_mark_pool_distr == calculate_pool_distr(mark)
    assert s1.ss_stake_set == mk_set_snap_shot(old.ss_stake_mark, 0)
    assert s1.ss_stake_set.ss_snap_shot is old.ss_stake_mark.ms_snap_shot
    assert s1.ss_stake_go == mk_go_snap_shot(old.ss_stake_set)
    assert s1.ss_fee == Coin(21)
    (event,) = events
    assert isinstance(event, StakeDistEvent)
    assert event.stake_map == {
        cred(10): (Coin(105), kh(1)),
        cred(11): (Coin(30), kh(1)),
        cred(13): (Coin(10), kh(9)),
    }
    # reapplySTS (no events) gives the same snapshots
    assert reapply_sts(SNAP, TRC(SnapEnv(ls, None), old, 7)) == s1


def _return_events() -> ApplySTSOpts:
    return ApplySTSOpts(
        AssertionPolicy.ASSERTIONS_ALL, VALIDATE_ALL, EventPolicy.EVENT_POLICY_RETURN
    )


def test_two_epoch_lag_through_nes_pd() -> None:
    """The mark taken at boundary N is ``nesPd`` from boundary N+1 (NewEpoch.hs:178, ADR-7),
    and equals ``calculatePoolDistr`` of the set snapshot then (Shelley NewEpoch.hs:170-185).
    """
    nes, _ = _three_pool_state()
    n1, _ = boundary(nes)
    assert n1.nes_pd == nes.nes_es.es_snapshots.ss_stake_mark_pool_distr  # the empty one
    assert dict(n1.nes_pd.un_pool_distr) == {}
    n2, _ = boundary(n1)
    assert n2.nes_pd == n1.nes_es.es_snapshots.ss_stake_mark_pool_distr
    assert n2.nes_pd == calculate_pool_distr(n2.nes_es.es_snapshots.ss_stake_set.ss_snap_shot)
    assert set(n2.nes_pd.un_pool_distr) == {kh(1), kh(2)}
    assert (n2.nes_el, n2.nes_ru) == (2, None)


def test_select_leios_committee_size_zero_is_empty() -> None:
    """``selectLeiosCommittee _ _ 0 _ = emptyLeiosCommittee`` (LeiosCommittee.hs:67)."""
    assert select_leios_committee(5, 3, 0, ()) == EMPTY_LEIOS_COMMITTEE
    with pytest.raises(NotImplementedError, match="Dijkstra"):
        select_leios_committee(5, 3, 1, ())


def test_calculate_pool_stake_and_sum_stake_per_pool() -> None:
    """``calculatePoolStake`` (SnapShots.hs:634-645, Word64 ``<>``) and the deprecated
    ``sumStakePerPool`` (:128-139, ``Coin`` ``<+>``).
    """
    big = _U64 - 1
    active = ActiveStake({cred(1): _swd(big, 1), cred(2): _swd(2, 1), cred(3): _swd(5, 2)})
    assert calculate_pool_stake(lambda p: True, active) == {
        kh(1): CompactCoin(1),
        kh(2): CompactCoin(5),
    }
    assert calculate_pool_stake(lambda p: p == kh(2), active) == {kh(2): CompactCoin(5)}
    script = script_hash_obj(ScriptHash(b"\x07" * 28))
    stake = Stake({cred(1): CompactCoin(big), cred(2): CompactCoin(2), script: CompactCoin(9)})
    assert sum_stake_per_pool({cred(1): kh(1), cred(2): kh(1)}, stake) == {kh(1): Coin(big + 2)}


# -- properties ------------------------------------------------------------------------


def _ref_pool_distr(snap: SnapShot) -> dict[object, tuple[Fraction, int]]:
    """An independent reading of ``calculatePoolDistr'`` over ``mkStakePoolSnapShot``."""
    out = {}
    total = snap.ss_total_active_stake.un_non_zero.un_coin
    for pid, spss in snap.ss_stake_pools_snap_shot.items():
        if spss.spss_num_delegators > 0:
            out[pid] = (
                Fraction(spss.spss_stake.un_compact_coin, total),
                spss.spss_stake.un_compact_coin,
            )
    return out


@settings(max_examples=60, deadline=None, derandomize=True)
@given(st.integers(min_value=0, max_value=2**32))
def test_pool_distr_property(seed: int) -> None:
    """Random registrations, delegations (some to unregistered pools), balances and
    instant stake (some near 2^64): every pool's sigma is its delegators' active stake
    over the total active stake, exactly; pools without delegators are absent; the
    total is ``sumAllActiveStake`` (1 when there is none).
    """
    rng = random.Random(seed)
    n_pools = rng.randint(0, 5)
    pool_ids = [kh(100 + i) for i in range(n_pools)]
    creds = [key_hash_obj(kh(1 + i)) for i in range(rng.randint(0, 12))]
    accounts, instant, delegators = {}, {}, {p: [] for p in pool_ids}
    for c in creds:
        target = rng.choice([*pool_ids, kh(250), None])
        if rng.random() < 0.8:
            bal = rng.choice([0, rng.randint(1, 10**6), _U64 - rng.randint(1, 10)])
            accounts[c] = account(bal, target)
            if target in delegators:
                delegators[target].append(c)
        if rng.random() < 0.7:
            instant[c] = rng.choice([rng.randint(1, 10**9), _U64 - rng.randint(1, 10)])
    pools = {
        p: pool_state(params(p, vrf(i + 1), creds[0] if creds else cred(1)), 5, delegators[p])
        for i, p in enumerate(pool_ids)
    }
    nes = with_ledger(base_nes(), accounts=accounts, instant=instant, pools=pools)
    ls = nes.nes_es.es_l_state
    cs = ls.ls_cert_state
    snap = snap_shot_from_instant_stake(ls.ls_utxo_state.utxos_instant_stake, cs.dstate, cs.pstate)
    want_total = 0
    for c, acc in accounts.items():
        if acc.stake_pool_delegation is None or (
            c not in instant and acc.balance.un_compact_coin == 0
        ):
            continue
        # Stake.hs:236-249: instant stake + balance (Word64 ``<>``, ``unsafeNonZero``),
        # else the balance when it is non-zero
        want_total += (instant.get(c, 0) + acc.balance.un_compact_coin) % _U64
    assert snap.ss_total_active_stake.un_non_zero.un_coin == (want_total or 1)
    pd = calculate_pool_distr(snap)
    assert pd.pd_total_active_stake == snap.ss_total_active_stake
    got = {
        p: (v.individual_pool_stake, v.individual_total_pool_stake.un_compact_coin)
        for p, v in pd.un_pool_distr.items()
    }
    assert got == _ref_pool_distr(snap)
    assert set(pd.un_pool_distr) == {p for p in pool_ids if delegators[p]}
