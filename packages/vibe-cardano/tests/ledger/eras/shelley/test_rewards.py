"""M7.4.14: the reward formulas of ``Cardano.Ledger.Shelley.Rewards`` and ``maxPool'``.

* Golden: the exact reward numbers of the Shelley test suite's PoolLifetime example
  (vendor/cardano-ledger/eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/
  Examples/PoolLifetime.hs at cardano-ledger 8af7a3a9), rebuilt from the example's
  own inputs.
* Unit: each branch of the formulas, including Haskell's laziness (a zero
  denominator errors only when Haskell forces the term).
* Properties (Hypothesis, derandomized): the floors sit where Haskell puts them, and
  a pool never pays out more than its pot.
* A grep guard: no floating point in the reward modules.
"""

from __future__ import annotations

import ast
import math
from fractions import Fraction
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.binary.decoder import VersionedDecoder, decode_full
from vibe.cardano.binary.decoding import Version
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.core_types import KeyHash, VRFVerKeyHash
from vibe.cardano.ledger.core.address import AccountId
from vibe.cardano.ledger.core.base_types import (
    BlocksMade,
    NonNegativeInterval,
    NonZero,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import Coin, CompactCoin
from vibe.cardano.ledger.core.credential import key_hash_obj, script_hash_obj
from vibe.cardano.ledger.core.rewards import Reward, RewardType, reward_set_from_list
from vibe.cardano.ledger.core.state.snapshots import StakePoolSnapShot, max_pool, max_pool_
from vibe.cardano.ledger.eras.shelley import rewards as R
from vibe.cardano.ledger.eras.shelley.rewards import (
    LeaderOnlyReward,
    PoolRewardInfo,
    RewardPParams,
    StakeShare,
)

SRC = Path(R.__file__).resolve()


def _ui(q: Fraction | int) -> UnitInterval:
    v = UnitInterval.bound_rational(Fraction(q))
    assert v is not None
    return v


def _nn(q: Fraction | int) -> NonNegativeInterval:
    v = NonNegativeInterval.bound_rational(Fraction(q))
    assert v is not None
    return v


def _kh(b: int) -> KeyHash:
    return KeyHash(bytes([b]) * 28)


def _snap(
    *,
    stake: int,
    total_active: int,
    owners: frozenset[KeyHash] = frozenset(),
    owners_stake: int = 0,
    pledge: int = 0,
    cost: int = 0,
    margin: Fraction = Fraction(0),
    delegators: int = 1,
    account: KeyHash | None = None,
) -> StakePoolSnapShot:
    return StakePoolSnapShot(
        spss_stake=CompactCoin(stake),
        spss_stake_ratio=Fraction(stake, total_active),
        spss_self_delegated_owners=owners,
        spss_self_delegated_owners_stake=Coin(owners_stake),
        spss_vrf=VRFVerKeyHash(b"\x07" * 32),
        spss_bls_key=None,
        spss_pledge=Coin(pledge),
        spss_cost=Coin(cost),
        spss_margin=_ui(margin),
        spss_num_delegators=delegators,
        spss_account_id=AccountId(key_hash_obj(account or _kh(0xAA))),
    )


# ---------------------------------------------------------------------------
# PoolLifetime (cardano-ledger 8af7a3a9,
# eras/shelley/test-suite/test/Test/Cardano/Ledger/Shelley/Examples/PoolLifetime.hs)
# ---------------------------------------------------------------------------

# Inputs, as the example defines them.
ALICE_INIT = 10_000_000_000_000_000  # aliceInitCoin :121-122
BOB_INIT = 1_000_000_000_000_000  # bobInitCoin :124-125
ALICE_EX1 = ALICE_INIT - 250 - 3 * 7 - 3  # aliceCoinEx1 :150-155
FEE_TX2 = 4  # feeTx2 :257-258
ALICE_EX2_BASE = 5 * 1000 * 1000 * 1000 * 1000 * 1000  # aliceCoinEx2Base :260-261
ALICE_EX2_PTR = ALICE_EX1 - (ALICE_EX2_BASE + FEE_TX2)  # aliceCoinEx2Ptr :263-264
ALICE_EX4_BASE = ALICE_EX2_BASE - 5  # aliceCoinEx4Base :411-412 (feeTx4 = 5)
CARL_MIR = 110  # carlMIR :157-158
MAX_LL_SUPPLY = 45 * 1000 * 1000 * 1000 * 1000 * 1000  # testGlobals maxLovelaceSupply
RESERVES7 = 33999999999999900  # reserves7 :679-680
DELTA_R8 = -330026666665  # deltaR8 :676-677
DELTA_T8 = 317333333333  # deltaT8' :670-671
REWARD_POT8 = 1269333333333  # rewardPot8 :681-682 (the pot _R after the treasury cut)
ALICE_R_ACNT8 = 11654787878  # aliceRAcnt8 :663-664 (leader reward)
BOB_R_ACNT8 = 1038545454  # bobRAcnt8 :666-667 (member reward)

# ppEx (Examples/Init.hs:42-54) on emptyShelleyPParams (Shelley/PParams.hs:205-217):
# d = 0.5, tau = 0.2, rho = 0.0021, a0 = minBound, nOpt = 100; Shelley's protocol version 2.
PP_EX = RewardPParams(pp_d=_ui(Fraction(1, 2)), pp_a0=_nn(0), pp_n_opt=100)
PV_SHELLEY = ProtVer(2, 0)

# Cast.aliceStakePoolParams (Examples/Cast.hs:123-141): pledge 1, cost 5, margin 0.1,
# owners = {alice's stake key}; Alice and Bob both delegate to it.
ALICE_POOL = _kh(0x01)
ALICE_STAKE = _kh(0x02)
BOB_STAKE = _kh(0x03)
CARL_STAKE = _kh(0x04)
ALICE_CRED = key_hash_obj(ALICE_STAKE)
BOB_CRED = key_hash_obj(BOB_STAKE)
CARL_CRED = key_hash_obj(CARL_STAKE)


def _alice_go_snapshot_ex8() -> tuple[StakePoolSnapShot, int]:
    """snapEx3 (PoolLifetime.hs:362-373): the go snapshot of the epoch-3 reward update."""
    alice = ALICE_EX2_BASE + ALICE_EX2_PTR
    total = alice + BOB_INIT
    snap = _snap(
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
    return snap, total


def _ex8_info() -> PoolRewardInfo:
    snap, total_active = _alice_go_snapshot_ex8()
    total_stake = MAX_LL_SUPPLY - RESERVES7  # circulation: maxLLSupply <-> reserves7
    info = R.mk_pool_reward_info(
        PP_EX,
        Coin(REWARD_POT8),
        BlocksMade({ALICE_POOL: 1}),  # pulserEx8 :701-703
        1,
        Coin(total_stake),
        NonZero(Coin(total_active)),
        ALICE_POOL,
        snap,
    )
    assert isinstance(info, PoolRewardInfo)
    return info


def test_pool_lifetime_ex8_reward_pot_and_split() -> None:
    """rewardUpdateEx8 (PoolLifetime.hs:704-722): Alice's leader and Bob's member reward."""
    info = _ex8_info()
    # maxPool' with a0 = 0 is floor (R * min sigma z0) = floor (R / 100); the apparent
    # performance is 1 (one block, the only pool), so the pot is that.
    assert info.pool_pot == Coin(REWARD_POT8 // 100) == Coin(12693333333)
    assert info.pool_blocks == 1
    assert info.pool_leader_reward == LeaderOnlyReward(ALICE_POOL, Coin(ALICE_R_ACNT8))
    total_stake = Coin(MAX_LL_SUPPLY - RESERVES7)
    registered = {ALICE_CRED, BOB_CRED, CARL_CRED}
    bob = R.reward_one_pool_member(
        PV_SHELLEY, total_stake, registered, info, BOB_CRED, Coin(BOB_INIT)
    )
    assert bob == Coin(BOB_R_ACNT8)
    # Alice is an owner who self-delegates: no member reward (notPoolOwner).
    alice = R.reward_one_pool_member(
        PV_SHELLEY, total_stake, registered, info, ALICE_CRED, Coin(ALICE_EX2_BASE + ALICE_EX2_PTR)
    )
    assert alice is None


def test_pool_lifetime_ex8_matches_the_examples_reserve_and_treasury_deltas() -> None:
    """The split agrees with deltaR8/deltaT8 (PoolLifetime.hs:670-677): ``deltaR = -deltaR1 +
    (R - sumRewards)`` with ``deltaR1 = R + deltaT1`` (no fees in epoch 2).
    """
    info = _ex8_info()
    paid = reward_set_from_list(
        [
            R.leader_reward_to_general(info.pool_leader_reward),
            Reward(RewardType.MEMBER_REWARD, ALICE_POOL, Coin(BOB_R_ACNT8)),
        ]
    )
    rs = {ALICE_CRED: paid[:1], BOB_CRED: paid[1:]}
    total = R.sum_rewards(PV_SHELLEY, rs)
    assert total == Coin(ALICE_R_ACNT8 + BOB_R_ACNT8)
    delta_r1 = REWARD_POT8 + DELTA_T8
    assert -delta_r1 + (REWARD_POT8 - total.un_coin) == DELTA_R8


def test_pool_lifetime_ex11_no_blocks_gives_left_sigma() -> None:
    """alicePerfEx11 (PoolLifetime.hs:915-925): no block in epoch 4, so ``Left sigma`` with
    sigma = the active stake of snapEx5 over ``maxLLSupply - reserves12``.
    """
    stake = ALICE_EX4_BASE + ALICE_EX2_PTR + CARL_MIR + BOB_INIT  # snapEx5 :506-518
    reserves12 = RESERVES7 + DELTA_R8  # :912-913
    snap = _snap(
        stake=stake,
        total_active=stake,
        owners=frozenset({ALICE_STAKE}),
        owners_stake=ALICE_EX4_BASE + ALICE_EX2_PTR,
        pledge=1,
        cost=5,
        margin=Fraction(1, 10),
        delegators=3,
    )
    out = R.mk_pool_reward_info(
        PP_EX,
        Coin(0),
        BlocksMade({}),  # pulserEx11 :933-934: BlocksMade mempty
        0,
        Coin(MAX_LL_SUPPLY - reserves12),
        NonZero(Coin(stake)),
        ALICE_POOL,
        snap,
    )
    assert not isinstance(out, PoolRewardInfo)
    assert out == Fraction(stake, MAX_LL_SUPPLY - reserves12)


# ---------------------------------------------------------------------------
# Units
# ---------------------------------------------------------------------------


def test_apparent_performance_branches() -> None:
    d0, d08 = _ui(0), _ui(Fraction(4, 5))
    assert R.mk_apparent_performance(d0, Fraction(0), 5, 10) == 0
    assert R.mk_apparent_performance(d0, Fraction(1, 4), 5, 10) == 2  # (5/10) / (1/4)
    assert R.mk_apparent_performance(d0, Fraction(1, 4), 0, 0) == 0  # max 1 blocksTotal
    assert R.mk_apparent_performance(d0, Fraction(1, 4), 3, 0) == 12
    assert R.mk_apparent_performance(d08, Fraction(1, 4), 0, 10) == 1  # d >= 0.8
    assert R.mk_apparent_performance(d08, Fraction(0), 0, 10) == 0  # sigma == 0 first
    assert R.mk_apparent_performance(_ui(Fraction(79, 100)), Fraction(1, 2), 1, 2) == 1


def test_operator_reward() -> None:
    m = _ui(Fraction(1, 10))
    # f <= cost: the whole pot, without touching s / sigma (sigma 0 would divide by zero)
    assert R.calc_stake_pool_operator_reward(
        Coin(5), Coin(5), m, StakeShare(Fraction(1)), StakeShare(Fraction(0))
    ) == Coin(5)
    # cost + floor ((f - cost) * (m + (1 - m) * s / sigma))
    got = R.calc_stake_pool_operator_reward(
        Coin(105), Coin(5), m, StakeShare(Fraction(1, 3)), StakeShare(Fraction(1, 2))
    )
    assert got == Coin(5 + math.floor(100 * (Fraction(1, 10) + Fraction(9, 10) * Fraction(2, 3))))
    with pytest.raises(ZeroDivisionError):
        R.calc_stake_pool_operator_reward(
            Coin(6), Coin(5), m, StakeShare(Fraction(1)), StakeShare(Fraction(0))
        )


def test_member_reward() -> None:
    m = _ui(Fraction(1, 10))
    assert R.calc_stake_pool_member_reward(
        Coin(5), Coin(5), m, StakeShare(Fraction(1)), StakeShare(Fraction(0))
    ) == Coin(0)
    got = R.calc_stake_pool_member_reward(
        Coin(105), Coin(5), m, StakeShare(Fraction(1, 7)), StakeShare(Fraction(1, 2))
    )
    assert got == Coin(
        math.floor(Fraction(100) * Fraction(9, 10) * Fraction(1, 7) / Fraction(1, 2))
    )


def _info(
    *,
    pot: int,
    cost: int = 0,
    margin: Fraction = Fraction(0),
    sigma: Fraction = Fraction(1, 2),
    owners: frozenset[KeyHash] = frozenset(),
) -> PoolRewardInfo:
    return PoolRewardInfo(
        StakeShare(sigma),
        Coin(pot),
        _snap(stake=50, total_active=100, owners=owners, cost=cost, margin=margin),
        1,
        LeaderOnlyReward(_kh(9), Coin(0)),
    )


def test_reward_one_pool_member_prefilter_owner_and_zero() -> None:
    cred = key_hash_obj(_kh(0x11))
    script = script_hash_obj(_kh(0x11))
    info = _info(pot=1000, owners=frozenset({_kh(0x11)}))
    babbage, alonzo = ProtVer(7, 0), ProtVer(6, 0)
    # before Babbage an unregistered credential gets nothing; from Babbage it is not filtered
    plain = _info(pot=1000)
    assert R.reward_one_pool_member(alonzo, Coin(100), set(), plain, cred, Coin(10)) is None
    assert R.reward_one_pool_member(babbage, Coin(100), set(), plain, cred, Coin(10)) == Coin(200)
    assert R.reward_one_pool_member(alonzo, Coin(100), {cred}, plain, cred, Coin(10)) == Coin(200)
    # a self-delegating owner is excluded; a script credential never is an owner
    assert R.reward_one_pool_member(babbage, Coin(100), set(), info, cred, Coin(10)) is None
    assert R.reward_one_pool_member(babbage, Coin(100), set(), info, script, Coin(10)) == Coin(200)
    # a reward that floors to 0 is Nothing
    assert R.reward_one_pool_member(babbage, Coin(10**9), set(), plain, cred, Coin(1)) is None


def test_reward_one_pool_member_forces_the_share_only_when_haskell_does() -> None:
    cred = key_hash_obj(_kh(0x11))
    pv = ProtVer(9, 0)
    # pot <= cost: calcStakePoolMemberReward is mempty, ``c % 0`` never forced
    assert (
        R.reward_one_pool_member(pv, Coin(0), set(), _info(pot=5, cost=5), cred, Coin(1)) is None
    )
    # prefilter false: nothing forced either
    assert (
        R.reward_one_pool_member(ProtVer(6, 0), Coin(0), set(), _info(pot=9), cred, Coin(1))
        is None
    )
    # otherwise the share is formed and a zero total stake errors, as in Haskell
    with pytest.raises(ZeroDivisionError):
        R.reward_one_pool_member(pv, Coin(0), set(), _info(pot=9), cred, Coin(1))


def _pool_info(
    pp: RewardPParams,
    snap: StakePoolSnapShot,
    *,
    total: int,
    total_active: int,
    r: int = 10**9,
    n: int = 1,
    blocks_total: int = 1,
) -> R.StakeShare | PoolRewardInfo:
    return R.mk_pool_reward_info(
        pp,
        Coin(r),
        BlocksMade({ALICE_POOL: n}),
        blocks_total,
        Coin(total),
        NonZero(Coin(total_active)),
        ALICE_POOL,
        snap,
    )


def test_mk_pool_reward_info_unmet_pledge_pays_nothing() -> None:
    pp = RewardPParams(_ui(0), _nn(Fraction(3, 10)), 0)  # nOpt 0 never forced
    snap = _snap(stake=50, total_active=100, owners_stake=9, pledge=10, cost=3)
    info = _pool_info(pp, snap, total=0, total_active=100)  # pledge % 0 never forced
    assert isinstance(info, PoolRewardInfo)
    assert info.pool_pot == Coin(0)
    assert info.pool_leader_reward.l_reward_amount == Coin(0)  # f <= cost: f
    assert info.pool_relative_stake == 0  # 50 %? 0


def test_mk_pool_reward_info_forces_n_opt_and_pledge_ratio_when_haskell_does() -> None:
    snap = _snap(stake=50, total_active=100, owners_stake=10, pledge=10)
    with pytest.raises(ValueError, match="nOpt is zero"):
        _pool_info(RewardPParams(_ui(0), _nn(0), 0), snap, total=200, total_active=100)
    with pytest.raises(ZeroDivisionError):
        _pool_info(RewardPParams(_ui(0), _nn(0), 10), snap, total=0, total_active=100)


def test_mk_pool_reward_info_uses_active_stake_for_performance() -> None:
    pp = RewardPParams(_ui(0), _nn(Fraction(3, 10)), 10)
    snap = _snap(
        stake=50, total_active=100, owners_stake=20, pledge=20, cost=7, margin=Fraction(1, 5)
    )
    info = _pool_info(pp, snap, total=1000, total_active=100, n=2, blocks_total=8)
    assert isinstance(info, PoolRewardInfo)
    sigma, sigma_a, p_r = Fraction(50, 1000), Fraction(50, 100), Fraction(20, 1000)
    max_p = max_pool_(_nn(Fraction(3, 10)), NonZero(10), Coin(10**9), sigma, p_r, None)
    app = Fraction(2, 8) / sigma_a
    assert info.pool_pot == Coin(math.floor(app * max_p.un_coin))
    assert info.pool_relative_stake == sigma
    lead = R.calc_stake_pool_operator_reward(
        info.pool_pot,
        Coin(7),
        _ui(Fraction(1, 5)),
        StakeShare(Fraction(20, 1000)),
        StakeShare(sigma),
    )
    assert info.pool_leader_reward == LeaderOnlyReward(ALICE_POOL, lead)


def test_max_pool_matches_the_closed_form() -> None:
    a0, r = Fraction(3, 10), 31_000_000_000
    z0 = Fraction(1, 500)
    for sigma, p_r in [
        (Fraction(1, 1000), Fraction(1, 10**6)),
        (Fraction(1, 100), Fraction(1, 100)),
    ]:
        s_, p_ = min(sigma, z0), min(p_r, z0)
        want = math.floor(
            Fraction(r) / (1 + a0) * (s_ + p_ * a0 * (s_ - p_ * (z0 - s_) / z0) / z0)
        )
        assert max_pool_(_nn(a0), NonZero(500), Coin(r), sigma, p_r, None) == Coin(want)
    # CIP-50: sigma' is also capped at maxPledgeLeverage * pR
    capped = max_pool_(
        _nn(a0), NonZero(500), Coin(r), Fraction(1, 1000), Fraction(1, 10**6), _nn(100)
    )
    s_ = min(Fraction(100, 10**6), Fraction(1, 1000), z0)
    p_ = Fraction(1, 10**6)
    want = math.floor(Fraction(r) / (1 + a0) * (s_ + p_ * a0 * (s_ - p_ * (z0 - s_) / z0) / z0))
    assert capped == Coin(want)
    # maxPool reads nOpt = 0 as 1 (nonZeroOr knownNonZeroBounded @1)
    zero = RewardPParams(_ui(0), _nn(a0), 0)
    one = max_pool_(_nn(a0), NonZero(1), Coin(r), Fraction(1, 3), Fraction(1, 7), None)
    assert max_pool(zero, Coin(r), Fraction(1, 3), Fraction(1, 7)) == one


def test_reward_pparams_of_conway_reads_d_zero_and_no_leverage() -> None:
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

    pp = ConwayPParams.empty()
    rp = RewardPParams.of_conway(pp)
    assert rp.pp_d.unbound_rational() == 0
    assert rp.pp_max_pledge_leverage is None
    assert rp.pp_n_opt == pp.cpp_n_opt and rp.pp_a0 == pp.cpp_a0


# ---------------------------------------------------------------------------
# Aggregation and the Reward set
# ---------------------------------------------------------------------------


def test_filter_rewards_before_allegra_keeps_the_minimum() -> None:
    lead = Reward(RewardType.LEADER_REWARD, _kh(0x30), Coin(7))
    mem_lo = Reward(RewardType.MEMBER_REWARD, _kh(0x10), Coin(5))
    mem_hi = Reward(RewardType.MEMBER_REWARD, _kh(0x20), Coin(3))
    rs = {
        ALICE_CRED: reward_set_from_list([mem_hi, lead, mem_lo]),
        BOB_CRED: reward_set_from_list([mem_hi, mem_lo]),
    }
    delivered, ignored = R.filter_rewards(ProtVer(2, 0), rs)
    assert delivered == {ALICE_CRED: (lead,), BOB_CRED: (mem_lo,)}
    assert ignored == {ALICE_CRED: (mem_lo, mem_hi), BOB_CRED: (mem_hi,)}
    assert R.aggregate_rewards(ProtVer(2, 0), rs) == {ALICE_CRED: Coin(7), BOB_CRED: Coin(5)}
    assert R.sum_rewards(ProtVer(3, 0), rs) == Coin(7 + 5 + 3 + 5 + 3)
    assert R.sum_compact_rewards(ProtVer(3, 0), rs) == CompactCoin(23)
    with pytest.raises(ValueError):
        R.filter_rewards(ProtVer(2, 0), {ALICE_CRED: ()})


# ---------------------------------------------------------------------------
# CBOR
# ---------------------------------------------------------------------------


def _enc(f, x) -> bytes:  # type: ignore[no-untyped-def]
    e = Encoder(Version(9))
    f(e, x)
    return e.result()


def test_pool_reward_info_round_trips() -> None:
    info = _ex8_info()
    b = _enc(R.enc_pool_reward_info, info)
    assert b[0] == 0x85  # a 5-element Rec
    back = decode_full(9, "PoolRewardInfo", R.dec_pool_reward_info, b)
    assert back == info
    lo = LeaderOnlyReward(_kh(1), Coin(3))
    assert _enc(R.enc_leader_only_reward, lo) == bytes.fromhex("82581c" + "01" * 28 + "03")


def test_pool_reward_info_rejects_a_wrong_length() -> None:
    from vibe.cardano.binary.decoding import DecoderError

    b = _enc(R.enc_pool_reward_info, _ex8_info())
    with pytest.raises(DecoderError):
        decode_full(9, "PoolRewardInfo", R.dec_pool_reward_info, bytes([0x84]) + b[1:])


# ---------------------------------------------------------------------------
# Properties
# ---------------------------------------------------------------------------

_coin = st.integers(min_value=0, max_value=45 * 10**15)
_ratio = st.fractions(min_value=0, max_value=1, max_denominator=10**12)


@settings(max_examples=300, deadline=None, derandomize=True)
@given(
    f=_coin,
    cost=_coin,
    margin=_ratio,
    t=_ratio,
    sigma=st.fractions(min_value=Fraction(1, 10**12), max_value=1, max_denominator=10**12),
)
def test_member_reward_is_the_floor_of_the_exact_share(
    f: int, cost: int, margin: Fraction, t: Fraction, sigma: Fraction
) -> None:
    got = R.calc_stake_pool_member_reward(
        Coin(f), Coin(cost), _ui(margin), StakeShare(t), StakeShare(sigma)
    ).un_coin
    if f <= cost:
        assert got == 0
        return
    exact = Fraction(f - cost) * (1 - margin) * t / sigma
    assert got <= exact < got + 1


@settings(max_examples=200, deadline=None, derandomize=True)
@given(
    pot=st.integers(min_value=0, max_value=10**13),
    cost=st.integers(min_value=0, max_value=10**9),
    margin=_ratio,
    stakes=st.lists(st.integers(min_value=1, max_value=10**15), min_size=1, max_size=8),
    owner_stake=st.integers(min_value=0, max_value=10**15),
    extra=st.integers(min_value=0, max_value=10**16),
)
def test_a_pool_never_pays_more_than_its_pot(
    pot: int, cost: int, margin: Fraction, stakes: list[int], owner_stake: int, extra: int
) -> None:
    pool_stake = sum(stakes) + owner_stake
    total = pool_stake + extra
    sigma = StakeShare(Fraction(pool_stake, total))
    leader = R.calc_stake_pool_operator_reward(
        Coin(pot), Coin(cost), _ui(margin), StakeShare(Fraction(owner_stake, total)), sigma
    )
    members = sum(
        R.calc_stake_pool_member_reward(
            Coin(pot), Coin(cost), _ui(margin), StakeShare(Fraction(s, total)), sigma
        ).un_coin
        for s in stakes
    )
    assert leader.un_coin + members <= pot


@settings(max_examples=200, deadline=None, derandomize=True)
@given(
    a0=st.fractions(min_value=0, max_value=10, max_denominator=1000),
    n_opt=st.integers(min_value=1, max_value=2**16 - 1),
    r=st.integers(min_value=0, max_value=10**16),
    sigma=_ratio,
    p_r=_ratio,
)
def test_max_pool_never_exceeds_a_saturated_share(
    a0: Fraction, n_opt: int, r: int, sigma: Fraction, p_r: Fraction
) -> None:
    """With pledge at most the stake, maxPool' is at most ``R / nOpt`` (the pot of a
    saturated, fully pledged pool) and never negative.
    """
    p_r = min(p_r, sigma)
    got = max_pool_(_nn(a0), NonZero(n_opt), Coin(r), sigma, p_r, None).un_coin
    assert 0 <= got <= Fraction(r, n_opt)


# ---------------------------------------------------------------------------
# Haskell's own spec of maxPool': libs/cardano-ledger-core/test/Test/Cardano/Ledger/
# State/SnapShotsSpec.hs at cardano-ledger 8af7a3a9, ported with its generators
# ---------------------------------------------------------------------------


def _pre_dijkstra_max_pool(
    a0: Fraction, n_opt: int, r: int, sigma: Fraction, p_r: Fraction
) -> int:
    """``preDijkstraMaxPool`` (SnapShotsSpec.hs:28-43): Haskell's frozen copy of the pot
    formula before CIP-50, transcribed as written there (``z0 = 1 % nOpt``).
    """
    z0 = Fraction(1, n_opt)
    s_ = min(sigma, z0)
    p_ = min(p_r, z0)
    factor1 = Fraction(r, 1) / (1 + a0)
    factor4 = (z0 - s_) / z0
    factor3 = (s_ - p_ * factor4) / z0
    factor2 = s_ + p_ * a0 * factor3
    return math.floor(factor1 * factor2)


@st.composite
def _spec_inputs(draw: st.DrawFn) -> tuple[Fraction, int, int, Fraction, Fraction]:
    """``genNOpt`` and ``genSigmaAndRelativePledge`` (SnapShotsSpec.hs:49-73): sigma around
    saturation (0 to 2 z0), the pledge a leverage of 1 to 20,000 below it; ``a0`` and
    ``r`` arbitrary (non-negative).
    """
    n_opt = draw(st.integers(min_value=1, max_value=2000))
    saturation = draw(st.integers(min_value=0, max_value=2000))
    leverage = draw(st.integers(min_value=1, max_value=20_000))
    sigma = Fraction(1, n_opt) * Fraction(saturation, 1000)
    a0 = draw(st.fractions(min_value=0, max_value=20, max_denominator=10**6))
    r = draw(st.integers(min_value=0, max_value=2**64 - 1))
    return a0, n_opt, r, sigma, sigma / leverage


_leverage = st.integers(min_value=1, max_value=10_000)  # genMaxPledgeLeverage :75-78


@settings(max_examples=300, deadline=None, derandomize=True)
@given(x=_spec_inputs())
def test_haskell_spec_no_cap_reproduces_the_pre_dijkstra_pot(
    x: tuple[Fraction, int, int, Fraction, Fraction],
) -> None:
    """SnapShotsSpec.hs:88-92."""
    a0, n_opt, r, sigma, p_r = x
    got = max_pool_(_nn(a0), NonZero(n_opt), Coin(r), sigma, p_r, None)
    assert got == Coin(_pre_dijkstra_max_pool(a0, n_opt, r, sigma, p_r))


@settings(max_examples=300, deadline=None, derandomize=True)
@given(x=_spec_inputs(), l1=_leverage, l2=_leverage)
def test_haskell_spec_leverage_cap_properties(
    x: tuple[Fraction, int, int, Fraction, Fraction], l1: int, l2: int
) -> None:
    """SnapShotsSpec.hs:94-144: a cap L is capping sigma at L * pR; it never raises the
    pot; the pot is monotonic in L; a non-binding cap changes nothing; no pledge, no pot.
    """
    a0, n_opt, r, sigma, p_r = x
    nz, a, c = NonZero(n_opt), _nn(a0), Coin(r)

    def mp(s: Fraction, p: Fraction, lev: int | None) -> Coin:
        return max_pool_(a, nz, c, s, p, None if lev is None else _nn(lev))

    capped = mp(sigma, p_r, l1)
    assert capped == mp(min(sigma, l1 * p_r), p_r, None)
    assert capped.un_coin <= mp(sigma, p_r, None).un_coin
    assert mp(sigma, p_r, min(l1, l2)).un_coin <= mp(sigma, p_r, max(l1, l2)).un_coin
    if l1 * p_r >= min(sigma, Fraction(1, n_opt)):
        assert capped == mp(sigma, p_r, None)
    assert mp(sigma, Fraction(0), l1) == Coin(0)


def test_haskell_spec_the_cap_binds_at_exactly_l_times_the_relative_pledge() -> None:
    """SnapShotsSpec.hs:146-162: a0 = 0, k = 10, r = 1000, sigma = 1/10, pR = 1/1000."""
    args = (_nn(0), NonZero(10), Coin(1000), Fraction(1, 10), Fraction(1, 1000))
    assert max_pool_(*args, None) == Coin(100)
    assert max_pool_(*args, _nn(50)) == Coin(50)


def test_compact_aggregation_wraps_like_word64_and_rejects_a_non_word64_amount() -> None:
    """``aggregateCompactRewards``: ``foldMap' (compactCoinOrError . rewardAmount)`` over
    ``CompactForm Coin``, whose ``Monoid`` is ``Sum Word64`` (Coin.hs:151, 184-188).
    """
    big = 2**64 - 1
    rs = {
        ALICE_CRED: reward_set_from_list(
            [
                Reward(RewardType.LEADER_REWARD, _kh(0x30), Coin(big)),
                Reward(RewardType.MEMBER_REWARD, _kh(0x10), Coin(2)),
            ]
        )
    }
    assert R.aggregate_compact_rewards(ProtVer(9, 0), rs) == {ALICE_CRED: CompactCoin(1)}
    assert R.aggregate_rewards(ProtVer(9, 0), rs) == {ALICE_CRED: Coin(big + 2)}  # Integer
    too_big = {ALICE_CRED: (Reward(RewardType.MEMBER_REWARD, _kh(0x10), Coin(2**64)),)}
    with pytest.raises(ValueError, match="Invalid ADA value"):
        R.aggregate_compact_rewards(ProtVer(9, 0), too_big)


# ---------------------------------------------------------------------------
# No floating point in the reward modules (card acceptance)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        SRC,
        SRC.parents[2] / "core" / "rewards.py",
    ],
    ids=["shelley/rewards.py", "core/rewards.py"],
)
def test_no_floating_point_in_the_reward_modules(path: Path) -> None:
    tree = ast.parse(path.read_text())
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, float):
            bad.append(f"float literal {node.value!r} at line {node.lineno}")
        if isinstance(node, ast.Name) and node.id == "float":
            bad.append(f"float at line {node.lineno}")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] + [getattr(node, "module", None) or ""]
            if any(n in ("math", "struct", "decimal", "numpy") for n in names):
                bad.append(f"import of {names} at line {node.lineno}")
    assert not bad, bad


def test_max_pool_has_no_floating_point() -> None:
    import inspect

    src = inspect.getsource(max_pool_) + inspect.getsource(max_pool)
    tree = ast.parse(src)
    floats = [
        n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, float)
    ]
    assert not floats
    assert "float(" not in src


def test_decoder_is_used_at_the_snapshot_version() -> None:
    """``PoolRewardInfo`` decodes from a version-9 decoder (the rational's tag 30)."""
    b = _enc(R.enc_pool_reward_info, _ex8_info())
    assert b[1:3] == bytes([0xD8, 0x1E])  # tag 30 on the relative stake
    d = VersionedDecoder(b, 9)
    assert R.dec_pool_reward_info(d).pool_blocks == 1
