"""M7.4.15b: the reward pulser's phases (``PulsingReward.hs``) and step (``RewardUpdate.hs``).

* Golden: the reward updates of the Shelley test suite's PoolLifetime example
  (vendor/cardano-ledger/eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/
  Examples/PoolLifetime.hs at cardano-ledger 8af7a3a9, ``PL.hs``): ``makeCompletedPulser``
  (``Complete . fst . completeRupd . startStep``, PL.hs:316-331) of the example's epoch
  states gives ``rewardUpdateEx4`` (PL.hs:454-462), ``rewardUpdateEx6`` (:575-583) and
  ``rewardUpdateEx8`` (:684-722), exactly. The states are built from the example's
  values (Shelley parameters ``ppEx``, Examples/Init.hs:42-54, so ``d = 0.5`` and the
  pre-Babbage reward prefilter apply), with ``testGlobals``
  (libs/cardano-ledger-core/testlib/Test/Cardano/Ledger/Core/Utils.hs:39-52).
* Unit: each phase against its Haskell definition: ``pulseSize``, ``eta``,
  ``pulseM``'s ``clearRecent`` and its empty-balance case, ``completeRupd``'s
  never-pulsed event, the persistent answer, ``updateNonMyopic``.

The 11.2.4 ledger's own pulser on a real chain is ``test_rupd_vectors.py``.
"""

from __future__ import annotations

import dataclasses
from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.core_types import KeyHash
from vibe.cardano.ledger.core.base_types import (
    BlocksMade,
    PositiveUnitInterval,
    ProtVer,
    mk_active_slot_coeff,
    unsafe_non_zero,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin, DeltaCoin
from vibe.cardano.ledger.core.rewards import Reward, RewardType
from vibe.cardano.ledger.core.state.governance import NoPParamsUpdate
from vibe.cardano.ledger.core.state.snapshots import GoSnapShot, mk_snap_shot
from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
from vibe.cardano.ledger.eras.shelley import pool_rank
from vibe.cardano.ledger.eras.shelley import pulsing_reward as P
from vibe.cardano.ledger.eras.shelley.governance import ShelleyGovState
from vibe.cardano.ledger.eras.shelley.pparams import ShelleyPParams
from vibe.cardano.ledger.eras.shelley.reward_update import (
    AscendingBalance,
    Complete,
    Pulsing,
    RewardAccum,
    RewardAns,
    RewardPulser,
    pulser_complete_m,
    pulser_pulse_m,
)

from ._boundary import account, base_nes, cred, kh, with_ledger
from .test_rewards import (
    ALICE_CRED,
    ALICE_EX2_BASE,
    ALICE_EX2_PTR,
    ALICE_POOL,
    ALICE_R_ACNT8,
    ALICE_STAKE,
    BOB_CRED,
    BOB_INIT,
    BOB_R_ACNT8,
    CARL_CRED,
    DELTA_R8,
    DELTA_T8,
    MAX_LL_SUPPLY,
    RESERVES7,
    REWARD_POT8,
    _snap,
    _ui,
)

pytestmark = pytest.mark.unit

# testGlobals (Core/Utils.hs:39-52): epochs of 100 slots, k = 10, f = 0.9.
EPOCH_SIZE, K = 100, 10
_F = PositiveUnitInterval.bound_rational(Fraction(9, 10))
assert _F is not None
ASC = mk_active_slot_coeff(_F)
FEE_TX1, FEE_TX2, FEE_TX4 = 3, 4, 5  # PL.hs:165-166, :259-260, :408-409


def _pp_ex() -> ShelleyPParams:
    """``ppEx`` (Examples/Init.hs:42-54) on ``emptyPParams`` (Shelley, protocol version 2)."""
    return dataclasses.replace(
        ShelleyPParams.empty(),
        spp_d=_ui(Fraction(1, 2)),
        spp_tau=_ui(Fraction(1, 5)),
        spp_rho=_ui(Fraction(21, 10000)),
    )


def _epoch_state(
    *,
    reserves: int,
    fee: int,
    active: dict[Any, int] | None = None,
    pools: dict[KeyHash, Any] | None = None,
    registered: tuple[Any, ...] = (ALICE_CRED, BOB_CRED, CARL_CRED),
    non_myopic: pool_rank.NonMyopic | None = None,
) -> Any:
    """An epoch state of the example: its reserves, ``ssFee``, go snapshot, registered
    accounts, ``ppEx`` as the previous parameters, and the ``NonMyopic``.
    """
    nes = with_ledger(base_nes(), accounts={c: account(0, ALICE_POOL) for c in registered})
    pp = _pp_ex()
    gov = ShelleyGovState({}, {}, pp, pp, NoPParamsUpdate())
    nes = with_ledger(nes, gov=gov)
    es = nes.nes_es
    swd = {
        c: StakeWithDelegation(unsafe_non_zero(CompactCoin(v)), ALICE_POOL)
        for c, v in (active or {}).items()
    }
    go = mk_snap_shot(ActiveStake(swd), pools or {})
    snaps = dataclasses.replace(es.es_snapshots, ss_stake_go=GoSnapShot(go), ss_fee=Coin(fee))
    cas = dataclasses.replace(es.es_chain_account_state, cas_reserves=Coin(reserves))
    return dataclasses.replace(
        es,
        es_snapshots=snaps,
        es_chain_account_state=cas,
        es_non_myopic=non_myopic or pool_rank.NonMyopic({}, Coin(0)),
    )


def _completed(blocks: BlocksMade, es: Any) -> Any:
    """``makeCompletedPulser`` (PL.hs:329-331)."""
    p = P.start_step(EPOCH_SIZE, blocks, es, Coin(MAX_LL_SUPPLY), ASC, K)
    return P.complete_rupd(p)[0]


# ---------------------------------------------------------------------------
# PoolLifetime
# ---------------------------------------------------------------------------


def test_pool_lifetime_reward_update_ex4() -> None:
    """``rewardUpdateEx4`` (PL.hs:454-462): no blocks counted, epoch 1's fees 3 + 4.

    ``eta = 0 % 45``, so ``deltaR1 = 0``; ``rPot = 7``, ``deltaT = floor (0.2 * 7) = 1``,
    ``_R = 6`` with no pool in the go snapshot: ``deltaR = 6``, ``deltaF = -7``.
    """
    es = _epoch_state(reserves=RESERVES7, fee=FEE_TX1 + FEE_TX2)
    ru = _completed(BlocksMade({}), es)
    assert (ru.delta_t, ru.delta_r, ru.delta_f) == (DeltaCoin(1), DeltaCoin(6), DeltaCoin(-7))
    assert dict(ru.rs) == {}
    assert ru.non_myopic == pool_rank.NonMyopic({}, Coin(6))  # def {rewardPotNM = Coin 6}


def test_pool_lifetime_reward_update_ex6() -> None:
    """``rewardUpdateEx6`` (PL.hs:575-583): ``deltaT = 1``, ``deltaR = 4``, ``deltaF = -feeTx4``."""
    es = _epoch_state(reserves=RESERVES7, fee=FEE_TX4)
    ru = _completed(BlocksMade({}), es)
    assert (ru.delta_t, ru.delta_r, ru.delta_f) == (DeltaCoin(1), DeltaCoin(4), DeltaCoin(-5))
    assert dict(ru.rs) == {} and ru.non_myopic == pool_rank.NonMyopic({}, Coin(4))


def _ex7() -> Any:
    """``expectedStEx7``'s epoch state: snapEx3 is the go snapshot (PL.hs:375-387), the
    reserves are ``reserves7`` (:679-680), no fees in epoch 2, ``nonMyopic`` of
    ``rewardUpdateEx6`` (no likelihoods).
    """
    alice = ALICE_EX2_BASE + ALICE_EX2_PTR
    total = alice + BOB_INIT
    pool = _snap(
        stake=total,
        total_active=total,
        owners=frozenset({ALICE_STAKE}),
        owners_stake=alice,
        pledge=1,
        cost=5,
        margin=Fraction(1, 10),
        delegators=2,
        account=ALICE_STAKE,
    )
    return _epoch_state(
        reserves=RESERVES7,
        fee=0,
        active={ALICE_CRED: alice, BOB_CRED: BOB_INIT},
        pools={ALICE_POOL: pool},
        non_myopic=pool_rank.NonMyopic({}, Coin(4)),
    )


def test_pool_lifetime_reward_update_ex8() -> None:
    """``rewardUpdateEx8`` (PL.hs:684-722): the first non-trivial update.

    ``pulserEx8 = makeCompletedPulser (BlocksMade {alice: 1}) expectedStEx7``: Alice's
    leader reward, Bob's member reward, ``deltaT8``, ``deltaR8``, ``deltaF = 0`` and
    ``nonMyopicEx8`` (``alicePerfEx8 = likelihood 1 (leaderProbability f sigma 0.5)
    (epochSize 3)``, ``rewardPot8``).
    """
    ru = _completed(BlocksMade({ALICE_POOL: 1}), _ex7())
    assert ru.delta_t == DeltaCoin(DELTA_T8)
    assert ru.delta_r == DeltaCoin(DELTA_R8)
    assert ru.delta_f == DeltaCoin(0)
    assert dict(ru.rs) == {
        ALICE_CRED: (Reward(RewardType.LEADER_REWARD, ALICE_POOL, Coin(ALICE_R_ACNT8)),),
        BOB_CRED: (Reward(RewardType.MEMBER_REWARD, ALICE_POOL, Coin(BOB_R_ACNT8)),),
    }
    stake = ALICE_EX2_BASE + ALICE_EX2_PTR + BOB_INIT
    sigma = Fraction(stake, MAX_LL_SUPPLY - RESERVES7)
    alice_perf = pool_rank.likelihood(
        1, pool_rank.leader_probability(ASC, sigma, _ui(Fraction(1, 2))), EPOCH_SIZE
    )
    nm = ru.non_myopic
    assert nm.reward_pot_nm == Coin(REWARD_POT8)
    assert set(nm.likelihoods_nm) == {ALICE_POOL}
    # Eq Likelihood compares normalized weights (PoolRank.hs:107-108)
    assert pool_rank.likelihood_eq(tuple(nm.likelihoods_nm[ALICE_POOL]), alice_perf)


def test_pool_lifetime_ex8_pulsed_one_delegator_at_a_time() -> None:
    """The same update through the rule's path: ``startStep``, one ``pulseStep`` per
    delegator (``pulseSize = max 1 (ceiling (2 % 40)) = 1``), then the completion.
    """
    p = P.start_step(EPOCH_SIZE, BlocksMade({ALICE_POOL: 1}), _ex7(), Coin(MAX_LL_SUPPLY), ASC, K)
    assert p.pulser.pulse_size == 1
    events = []
    while isinstance(p, Pulsing):
        p, ev = P.pulse_step(p)
        events.append(dict(ev))
    assert isinstance(p, Complete)
    assert p.reward_update == _completed(BlocksMade({ALICE_POOL: 1}), _ex7())
    # Alice (an owner) earns no member reward; Bob's comes with his pulse; the
    # completion tells the leader rewards (it pulsed before, so not the members again)
    assert events[0] == {} and events[1] == {BOB_CRED: p.reward_update.rs[BOB_CRED]}
    assert events[2] == {ALICE_CRED: p.reward_update.rs[ALICE_CRED]}


def test_pool_lifetime_prefilter_leaves_an_unregistered_leader_out() -> None:
    """``collectLRs``: before Babbage a leader reward needs a registered account (PL.hs
    PV 2; PulsingReward.hs:177-183), and a member reward one too (``fvAddrsRew``).
    """
    es = dataclasses.replace(
        _ex7(),
        es_l_state=with_ledger(
            dataclasses.replace(base_nes(), nes_es=_ex7()), accounts={CARL_CRED: account(0, None)}
        ).nes_es.es_l_state,
    )
    ru = _completed(BlocksMade({ALICE_POOL: 1}), es)
    assert dict(ru.rs) == {}
    assert ru.delta_r == DeltaCoin(DELTA_R8 + ALICE_R_ACNT8 + BOB_R_ACNT8)  # all back to reserves


# ---------------------------------------------------------------------------
# Unit: the phases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n", "k", "size"), [(0, 10, 1), (1, 10, 1), (40, 10, 1), (41, 10, 2), (1_300_000, 2160, 151)]
)
def test_pulse_size(n: int, k: int, size: int) -> None:
    """``max 1 (ceiling (numStakeCreds %. (4 * k)))`` (PulsingReward.hs:114)."""
    assert P.pulse_size(n, k) == size


def test_eta_is_one_from_d_eight_tenths_and_zero_expected_blocks_raises() -> None:
    """``eta | d >= 0.8 = 1 | otherwise = blocksMade % expectedBlocks`` (:133-138)."""
    es = _epoch_state(reserves=RESERVES7, fee=0)
    gov = es.es_l_state.ls_utxo_state.utxos_gov_state

    def with_d(d: Fraction) -> Any:
        pp = dataclasses.replace(_pp_ex(), spp_d=_ui(d))
        us = dataclasses.replace(
            es.es_l_state.ls_utxo_state,
            utxos_gov_state=dataclasses.replace(gov, sgs_prev_pparams=pp),
        )
        return dataclasses.replace(
            es, es_l_state=dataclasses.replace(es.es_l_state, ls_utxo_state=us)
        )

    rho = Fraction(21, 10000)
    p = P.start_step(
        EPOCH_SIZE, BlocksMade({}), with_d(Fraction(4, 5)), Coin(MAX_LL_SUPPLY), ASC, K
    )
    assert p.snapshot.rew_delta_r1 == Coin(int(rho * RESERVES7))  # min 1 eta = 1
    # d = 1: expectedBlocks = floor (0 * f * 100) = 0, but d >= 0.8 so eta is not forced
    P.start_step(EPOCH_SIZE, BlocksMade({}), with_d(Fraction(1)), Coin(MAX_LL_SUPPLY), ASC, K)
    # d = 0.5 and a one-slot epoch: floor (0.5 * 0.9) = 0, "Ratio has zero denominator"
    with pytest.raises(ZeroDivisionError):
        P.start_step(1, BlocksMade({}), with_d(Fraction(1, 2)), Coin(MAX_LL_SUPPLY), ASC, K)


def _pulser(n: int, size: int = 2) -> Pulsing:
    p = P.start_step(EPOCH_SIZE, BlocksMade({ALICE_POOL: 1}), _ex7(), Coin(MAX_LL_SUPPLY), ASC, K)
    balance = {
        cred(i): StakeWithDelegation(unsafe_non_zero(CompactCoin(10**12)), ALICE_POOL)
        for i in range(10, 10 + n)
    }
    free = dataclasses.replace(p.pulser.free_vars, fv_addrs_rew=frozenset(balance))
    return Pulsing(p.snapshot, RewardPulser(size, free, balance, RewardAns({}, {})))


def test_pulse_m_clears_recent_and_an_empty_balance_returns_the_pulser_itself() -> None:
    """``pulseM`` (RewardUpdate.hs:303-309): ``clearRecent`` before the fold; with nothing
    left, ``pure p``, the recent rewards *not* cleared.
    """
    p = _pulser(3).pulser
    p1 = pulser_pulse_m(p)
    p2 = pulser_pulse_m(p1)
    assert len(p1.ans.recent_reward_ans) == 2 and len(p2.ans.recent_reward_ans) == 1
    assert set(p2.ans.recent_reward_ans).isdisjoint(p1.ans.recent_reward_ans)
    assert len(p2.ans.accum_reward_ans) == 3 and len(p2.balance) == 0
    assert pulser_pulse_m(p2) is p2
    assert len(p1.ans.accum_reward_ans) == 2  # the older answer is unchanged (persistent)
    # completeM clears recent too, then folds the rest (nothing here)
    assert dict(pulser_complete_m(p2).recent_reward_ans) == {}


def test_complete_rupd_tells_the_members_only_if_it_never_pulsed() -> None:
    """``newevent = if neverpulsed then Map.unionWith Set.union rs' events' else events'``
    (PulsingReward.hs:266-270).
    """
    fresh = _pulser(3)
    ru0, ev0 = P.complete_rupd(fresh)
    assert set(ev0) == set(ru0.rs)  # every member and the leader
    once, _ = P.pulse_step(fresh)
    ru1, ev1 = P.complete_rupd(once)
    assert ru1 == ru0
    assert set(ev1) == set(ru1.rs) - set(once.pulser.ans.accum_reward_ans)


def test_pulse_step_of_a_done_pulser_completes_and_complete_stays() -> None:
    """``pulseStep p | done pulser = completeStep p``; ``pulseStep (Complete r) = (Complete r,
    mempty)`` (PulsingReward.hs:217-221).
    """
    p = _pulser(0)
    c, ev = P.pulse_step(p)
    assert isinstance(c, Complete) and c.reward_update == P.complete_rupd(p)[0]
    assert P.pulse_step(c) == (c, {}) and P.complete_step(c) == (c, {})
    assert P.complete_rupd(c) == (c.reward_update, {})


def test_create_rupd_is_start_one_pulse_and_complete() -> None:
    """``createRUpd`` (PulsingReward.hs:284-299)."""
    ru = P.create_rupd(
        EPOCH_SIZE, BlocksMade({ALICE_POOL: 1}), _ex7(), Coin(MAX_LL_SUPPLY), ASC, K
    )
    assert ru == _completed(BlocksMade({ALICE_POOL: 1}), _ex7())


def test_update_non_myopic_decays_the_history_and_drops_unknown_pools() -> None:
    """``updateNonMyopic`` (PulsingReward.hs:311-329), ``decayFactor = 0.9`` as a ``Float``."""
    new = {kh(1): (1.0, 2.0), kh(2): (0.5, 0.25)}
    nm = pool_rank.NonMyopic({kh(1): (4.0, 3.0), kh(9): (1.0, 1.0)}, Coin(1))
    out = P.update_non_myopic(nm, Coin(77), new)
    assert out.reward_pot_nm == Coin(77) and set(out.likelihoods_nm) == {kh(1), kh(2)}
    decayed = pool_rank.apply_decay(P.DECAY_FACTOR, (4.0, 3.0))
    assert out.likelihoods_nm[kh(1)] == pool_rank.likelihood_append(decayed, new[kh(1)])
    zero = pool_rank.likelihood_mempty()
    assert out.likelihoods_nm[kh(2)] == pool_rank.likelihood_append(zero, new[kh(2)])
    assert P.DECAY_FACTOR == pool_rank.float32_from_rational(Fraction(9, 10)) != 0.9


def test_reward_accum_is_persistent_and_keeps_map_insert_semantics() -> None:
    """``Map.insert`` of each pulse into ``accumRewardAns``: appended chunks in ``Ord``;
    an out-of-order key (a hand-made answer) takes the exact merge.
    """
    r = Reward(RewardType.MEMBER_REWARD, kh(1), Coin(1))
    a = RewardAccum.of({cred(5): r})
    b = a.inserted({cred(7): r, cred(6): r})
    assert list(b) == sorted([cred(5), cred(6), cred(7)]) and len(a) == 1
    r2 = dataclasses.replace(r, reward_amount=Coin(2))
    c = b.inserted({cred(1): r2, cred(6): r2})
    assert list(c) == sorted([cred(1), cred(5), cred(6), cred(7)])
    assert (
        c[cred(6)] == r2 and b[cred(6)] == r and dict(c) == {**dict(b), cred(1): r2, cred(6): r2}
    )


def test_an_in_memory_balance_is_split_without_copying() -> None:
    """``VMap.splitAt`` shares the array: :class:`AscendingBalance` splits share its tuple."""
    m = AscendingBalance.of({cred(i): i for i in (3, 1, 2)})  # type: ignore[misc]
    head, rest = m.split_at(1)
    assert head == [(cred(1), 1)] and list(rest) == [cred(2), cred(3)]
    assert rest._items is m._items  # noqa: SLF001
    assert rest.split_at(5)[1] == {} and dict(rest) == {cred(2): 2, cred(3): 3}


def test_protocol_version_gates_the_prefilter_through_fv_prot_ver() -> None:
    """From Babbage (``pvMajor > 6``) every pool's leader reward is collected."""
    es = dataclasses.replace(
        _ex7(),
        es_l_state=with_ledger(
            dataclasses.replace(base_nes(), nes_es=_ex7()), accounts={}
        ).nes_es.es_l_state,
    )
    gov = es.es_l_state.ls_utxo_state.utxos_gov_state
    pp = dataclasses.replace(_pp_ex(), spp_protocol_version=ProtVer(7, 0))
    us = dataclasses.replace(
        es.es_l_state.ls_utxo_state, utxos_gov_state=dataclasses.replace(gov, sgs_prev_pparams=pp)
    )
    es = dataclasses.replace(es, es_l_state=dataclasses.replace(es.es_l_state, ls_utxo_state=us))
    ru = _completed(BlocksMade({ALICE_POOL: 1}), es)
    assert set(ru.rs) == {ALICE_CRED, BOB_CRED}


def test_two_pools_with_one_reward_account_give_it_both_leader_rewards() -> None:
    """``Map.insertWith Set.union account (Set.singleton lr)`` (PulsingReward.hs:177-183):
    the account of two block-producing pools holds both leader rewards.
    """
    es = _ex7()
    go = es.es_snapshots.ss_stake_go.gs_snap_shot
    other = kh(0x31)
    pools = {**go.ss_stake_pools_snap_shot, other: go.ss_stake_pools_snap_shot[ALICE_POOL]}
    snaps = dataclasses.replace(
        es.es_snapshots,
        ss_stake_go=GoSnapShot(mk_snap_shot(go.ss_active_stake, pools)),
    )
    es = dataclasses.replace(es, es_snapshots=snaps)
    p = P.start_step(
        EPOCH_SIZE, BlocksMade({ALICE_POOL: 1, other: 1}), es, Coin(MAX_LL_SUPPLY), ASC, K
    )
    rewards = p.snapshot.rew_leaders[ALICE_CRED]
    assert [r.reward_pool for r in rewards] == sorted([ALICE_POOL, other])
    assert all(r.reward_type is RewardType.LEADER_REWARD for r in rewards)


def test_pulses_take_the_balance_in_haskell_credential_ord(tmp_path: Any) -> None:
    """``VMap.splitAt n balance`` (RewardUpdate.hs:303-309) takes the first ``n`` of the
    balance in ``Ord (Credential kr)``: derived, so every ``ScriptHashObj`` before every
    ``KeyHashObj``, then the hash (Credential.hs:98-101), not the raw hash bytes. The
    same pulses, one delegator each, from an in-memory balance and from the go snapshot's
    store table (``FrozenMap``).
    """
    from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
    from vibe.cardano.ledger.state_store import StateStore
    from vibe.cardano.ledger.state_store.rows import cred_key
    from vibe.cardano.ledger.state_store.snapshots import ACTIVE, RUPD_DDL, FrozenMap

    creds = [
        key_hash_obj(KeyHash(b"\x00" * 28)),
        script_hash_obj(b"\xff" * 28),
        key_hash_obj(KeyHash(b"\x80" * 28)),
        script_hash_obj(b"\x01" * 28),
    ]
    want = [creds[3], creds[1], creds[0], creds[2]]  # scripts first, then key hashes
    base = _pulser(0)
    swd = StakeWithDelegation(unsafe_non_zero(CompactCoin(10**12)), ALICE_POOL)
    free = dataclasses.replace(base.pulser.free_vars, fv_addrs_rew=frozenset(creds))

    def order(balance: Any) -> list[Any]:
        p = RewardPulser(1, free, balance, RewardAns({}, {}))
        seen = []
        while len(p.balance):
            p = pulser_pulse_m(p)
            [c] = p.ans.recent_reward_ans
            seen.append(c)
        return seen

    assert order({c: swd for c in creds}) == want
    with StateStore.open(tmp_path) as store:

        def fill(g: Any) -> Any:
            store._db.executemany(
                ACTIVE.insert_sql(g.tables["active"]),
                [(cred_key(c), 10**12, bytes(ALICE_POOL)) for c in creds],
            )
            return FrozenMap(g, ACTIVE, len(creds))

        stored = store.building("rupd", RUPD_DDL, fill)
        assert order(stored) == want


def test_reward_pparams_view_reads_each_eras_getters() -> None:
    """``startStep``'s getters per era: ``ppDG`` is the record's ``d`` through Alonzo
    (``hkdDL``, Shelley/PParams.hs:197, Alonzo/PParams.hs:337) and ``const minBound``
    from Babbage (Babbage/PParams.hs:199, Conway/PParams.hs:857); ``ppRhoL``, ``ppTauL``,
    ``ppProtocolVersionL``, ``ppA0L`` and ``ppNOptL`` are the record's.
    """
    from vibe.cardano.ledger.core.base_types import NonNegativeInterval, UnitInterval
    from vibe.cardano.ledger.eras.alonzo.pparams import AlonzoPParams
    from vibe.cardano.ledger.eras.babbage.pparams import BabbagePParams

    d, rho, tau = _ui(Fraction(1, 2)), _ui(Fraction(3, 1000)), _ui(Fraction(1, 5))
    a0 = NonNegativeInterval.bound_rational(Fraction(3, 10))
    assert a0 is not None
    pv = ProtVer(6, 0)
    alonzo = dataclasses.replace(
        AlonzoPParams.empty(),
        app_d=d,
        app_rho=rho,
        app_tau=tau,
        app_a0=a0,
        app_n_opt=7,
        app_protocol_version=pv,
    )
    v = P.reward_pparams_view(alonzo)
    assert (v.rho, v.tau, v.d, v.protocol_version) == (rho, tau, d, pv)
    assert (v.reward.pp_d, v.reward.pp_a0, v.reward.pp_n_opt) == (d, a0, 7)
    assert v.reward.pp_max_pledge_leverage is None
    babbage = dataclasses.replace(
        BabbagePParams.empty(),
        bpp_rho=rho,
        bpp_tau=tau,
        bpp_a0=a0,
        bpp_n_opt=9,
        bpp_protocol_version=ProtVer(8, 0),
    )
    b = P.reward_pparams_view(babbage)
    assert (b.rho, b.tau, b.d, b.protocol_version) == (
        rho,
        tau,
        UnitInterval.min_bound(),
        ProtVer(8, 0),
    )
    assert (b.reward.pp_d, b.reward.pp_a0, b.reward.pp_n_opt) == (UnitInterval.min_bound(), a0, 9)
    with pytest.raises(TypeError, match="not an era's PParams"):
        P.reward_pparams_view(object())


@pytest.mark.parametrize("major", [2, 3])
def test_a_member_and_a_leader_reward_on_one_credential(major: int) -> None:
    """``rs'' = Map.unionWith Set.union rs' lrewards`` (PulsingReward.hs:262): Bob, a
    member of Alice's pool and the reward account of a second block-producing pool,
    holds both rewards; ``deltaR2 = oldr <-> sumRewards protVer rs''`` (:265) counts only
    the least of them (``Set.deleteFindMin``, the leader reward by ``Ord Reward``,
    Rewards.hs:80-83) at protocol version 2 and both from 3
    (``filterRewards``/``hardforkAllegraAggregatedRewards``, Shelley/Rewards.hs:176-181,
    Shelley/Era.hs:231-232).
    """
    from vibe.cardano.ledger.core.address import AccountId

    es = _ex7()
    gov = es.es_l_state.ls_utxo_state.utxos_gov_state
    pp = dataclasses.replace(_pp_ex(), spp_protocol_version=ProtVer(major, 0))
    us = dataclasses.replace(
        es.es_l_state.ls_utxo_state, utxos_gov_state=dataclasses.replace(gov, sgs_prev_pparams=pp)
    )
    es = dataclasses.replace(es, es_l_state=dataclasses.replace(es.es_l_state, ls_utxo_state=us))
    go = es.es_snapshots.ss_stake_go.gs_snap_shot
    other = kh(0x31)
    bobs_pool = dataclasses.replace(
        go.ss_stake_pools_snap_shot[ALICE_POOL], spss_account_id=AccountId(BOB_CRED)
    )
    pools = {**go.ss_stake_pools_snap_shot, other: bobs_pool}
    snaps = dataclasses.replace(
        es.es_snapshots, ss_stake_go=GoSnapShot(mk_snap_shot(go.ss_active_stake, pools))
    )
    es = dataclasses.replace(es, es_snapshots=snaps)
    blocks = BlocksMade({ALICE_POOL: 1, other: 1})
    p = P.start_step(EPOCH_SIZE, blocks, es, Coin(MAX_LL_SUPPLY), ASC, K)
    ru = P.complete_rupd(p)[0]
    bob = ru.rs[BOB_CRED]
    assert [(r.reward_type, r.reward_pool) for r in bob] == [
        (RewardType.LEADER_REWARD, other),
        (RewardType.MEMBER_REWARD, ALICE_POOL),
    ]
    assert all(r.reward_amount.un_coin > 0 for r in bob)
    [alice] = ru.rs[ALICE_CRED]
    counted = alice.reward_amount.un_coin + (
        bob[0].reward_amount.un_coin if major == 2 else sum(r.reward_amount.un_coin for r in bob)
    )
    snap = p.snapshot
    assert ru.delta_r == DeltaCoin(-snap.rew_delta_r1.un_coin + snap.rew_r.un_coin - counted)
