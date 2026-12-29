"""``Cardano.Ledger.Shelley.Rewards``: the per-pool and per-member reward formulas (M7.4.14).

Everything here is exact: ``int``, ``fractions.Fraction`` and the ledger's bounded
rationals, with Haskell's ``floor`` (``rationalToCoinViaFloor``) in the same places.
There is no floating point in this module (a test greps for it); the pool-ranking
likelihoods, which Haskell computes in ``Double``/``Float``, are in ``pool_rank``.

The functions work on one pool, or one member of one pool, at a time, so the reward
pulser (M7.4.15) can stream the go snapshot's delegators from the state store
(Q38): ``mk_pool_reward_info`` once per pool of the snapshot, then
``reward_one_pool_member`` once per delegator.

**Laziness.** Haskell evaluates these lazily, and a few sub-terms divide by a value
that can be zero (``pledge % totalStake``, ``c % unCoin totalStake``, ``t / sigma``).
Haskell raises "Ratio has zero denominator" only when such a term is forced; the code
below forces terms in the same order, so it raises ``ZeroDivisionError`` in exactly the
cases Haskell errors and returns a value in all others.

**PParams.** Python has no era-polymorphic ``PParams``. ``RewardPParams`` holds the
four getters the formulas read (``ppDG``, ``ppA0L``, ``ppNOptL``,
``ppMaxPledgeLeverageG``); ``RewardPParams.of_conway`` reads them from Conway's
parameters exactly as Conway's instances do (``ppDG = const minBound``,
Conway/PParams.hs:857; ``ppMaxPledgeLeverageG = const (MaxPledgeLeverage SNothing)``
before Dijkstra, Core/PParams.hs:511-514).

Haskell: Cardano.Ledger.Shelley.Rewards
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/Rewards.hs at
cardano-ledger 8af7a3a9): ``StakeShare`` :78-83, ``mkApparentPerformance`` :86-97,
``calcStakePoolOperatorReward`` :110-127, ``calcStakePoolMemberReward`` :140-157,
``leaderRew``/``memberRew`` :100-137, ``sumRewards``/``filterRewards``/``aggregateRewards``
:159-191, the compact versions :196-210, ``LeaderOnlyReward`` :221-238,
``PoolRewardInfo`` :242-280, ``notPoolOwner`` :282-288, ``rewardOnePoolMember``
:291-321, ``mkPoolRewardInfo`` :331-394. ``maxPool'``/``maxPool`` are ledger-core's
(``vibe.cardano.ledger.core.state.snapshots``).
"""

from __future__ import annotations

from collections.abc import Container, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING, NewType

from vibe.cardano.binary.decoder import VersionedDecoder, decode_rational, decode_rec_d
from vibe.cardano.binary.encoder import Encoder, encode_rational
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.base_types import (
    BlocksMade,
    NonNegativeInterval,
    NonZero,
    ProtVer,
    UnitInterval,
)
from vibe.cardano.ledger.core.coin import (
    Coin,
    CompactCoin,
    compact_coin_or_error,
    rational_to_coin_via_floor,
)
from vibe.cardano.ledger.core.credential import cred_key_hash
from vibe.cardano.ledger.core.rewards import Reward, RewardSet, RewardType
from vibe.cardano.ledger.core.state.snapshots import StakePoolSnapShot, max_pool_
from vibe.cardano.ledger.eras.conway.era import (
    hardfork_allegra_aggregated_rewards,
    hardfork_babbage_forgo_reward_prefilter,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.state.stake_pool import StakePoolParams
    from vibe.cardano.ledger.core.state_codec import Interns
    from vibe.cardano.ledger.eras.conway.pparams import ConwayPParams

__all__ = [
    "LeaderOnlyReward",
    "PoolRewardInfo",
    "RewardPParams",
    "StakeShare",
    "aggregate_compact_rewards",
    "aggregate_rewards",
    "calc_stake_pool_member_reward",
    "calc_stake_pool_operator_reward",
    "dec_leader_only_reward",
    "dec_pool_reward_info",
    "enc_leader_only_reward",
    "enc_pool_reward_info",
    "filter_rewards",
    "leader_rew",
    "leader_reward_to_general",
    "member_rew",
    "mk_apparent_performance",
    "mk_pool_reward_info",
    "not_pool_owner",
    "reward_one_pool_member",
    "sum_compact_rewards",
    "sum_rewards",
]

#: ``newtype StakeShare = StakeShare {unStakeShare :: Rational}`` (Rewards.hs:78-81).
StakeShare = NewType("StakeShare", Fraction)

_EIGHT_TENTHS = Fraction(4, 5)  # the literal ``0.8 :: Rational`` (Rewards.hs:94)


@dataclass(frozen=True, slots=True)
class RewardPParams:
    """The protocol parameters the reward formulas read, one field per Haskell getter.

    * ``pp_d``: ``ppDG`` (``UnitInterval``; 0 from Babbage on).
    * ``pp_a0``: ``ppA0L`` (pledge influence).
    * ``pp_n_opt``: ``ppNOptL`` (``Word16``; may be 0 in the record, see the callers).
    * ``pp_max_pledge_leverage``: ``unMaxPledgeLeverage . ppMaxPledgeLeverageG``
      (CIP-50, Dijkstra only; ``None`` is ``SNothing``).
    """

    pp_d: UnitInterval
    pp_a0: NonNegativeInterval
    pp_n_opt: int
    pp_max_pledge_leverage: NonNegativeInterval | None = None

    @classmethod
    def of_conway(cls, pp: ConwayPParams) -> RewardPParams:
        """Conway's getters: ``ppDG = to (const minBound)`` (Conway/PParams.hs:857), the
        default ``ppMaxPledgeLeverageG`` (``SNothing``, Core/PParams.hs:511-514).
        """
        return cls(UnitInterval.min_bound(), pp.cpp_a0, pp.cpp_n_opt, None)


def mk_apparent_performance(
    d: UnitInterval, sigma: Fraction, blocks_n: int, blocks_total: int
) -> Fraction:
    """``mkApparentPerformance`` (Rewards.hs:86-97).

    0 when the pool has no stake; ``beta / sigma`` while ``d < 0.8``, else 1, where
    ``beta = blocksN % max 1 blocksTotal``.
    """
    if sigma == 0:
        return Fraction(0)
    if d.unbound_rational() < _EIGHT_TENTHS:
        beta = Fraction(blocks_n, max(1, blocks_total))
        return beta / sigma
    return Fraction(1)


def calc_stake_pool_operator_reward(
    f: Coin, cost: Coin, margin: UnitInterval, s: StakeShare, sigma: StakeShare
) -> Coin:
    """``calcStakePoolOperatorReward`` (Rewards.hs:110-127): the pool leader's reward.

    ``f`` when ``f <= cost``; otherwise
    ``cost <> floor ((f - cost) * (m + (1 - m) * s / sigma))``.
    """
    if f.un_coin <= cost.un_coin:
        return f
    m = margin.unbound_rational()
    share = Fraction(f.un_coin - cost.un_coin) * (m + (1 - m) * s / sigma)
    return cost + rational_to_coin_via_floor(share)


def calc_stake_pool_member_reward(
    f: Coin, cost: Coin, margin: UnitInterval, t: StakeShare, sigma: StakeShare
) -> Coin:
    """``calcStakePoolMemberReward`` (Rewards.hs:140-157): one member's reward.

    0 when ``f <= cost``; otherwise ``floor (fromIntegral (f - cost) * (1 - m) * t / sigma)``,
    the products taken left to right as Haskell does (exact either way).
    """
    if f.un_coin <= cost.un_coin:
        return Coin(0)
    m = margin.unbound_rational()
    return rational_to_coin_via_floor(Fraction(f.un_coin - cost.un_coin) * (1 - m) * t / sigma)


def leader_rew(f: Coin, pool: StakePoolParams, s: StakeShare, sigma: StakeShare) -> Coin:
    """``leaderRew`` (deprecated in Haskell, Rewards.hs:100-107): from ``StakePoolParams``."""
    return calc_stake_pool_operator_reward(f, pool.spp_cost, pool.spp_margin, s, sigma)


def member_rew(f: Coin, pool: StakePoolParams, t: StakeShare, sigma: StakeShare) -> Coin:
    """``memberRew`` (deprecated in Haskell, Rewards.hs:130-137): from ``StakePoolParams``."""
    return calc_stake_pool_member_reward(f, pool.spp_cost, pool.spp_margin, t, sigma)


# ---------------------------------------------------------------------------
# Aggregation of a reward map (the pulser's answer, M7.4.15; applied in M7.4.23)
# ---------------------------------------------------------------------------


def filter_rewards(
    pv: ProtVer, rewards: Mapping[Credential, RewardSet]
) -> tuple[dict[Credential, RewardSet], dict[Credential, RewardSet]]:
    """``filterRewards`` (Rewards.hs:170-181): the rewards delivered, and those ignored.

    From Allegra (``hardforkAllegraAggregatedRewards``) everything is delivered. Before,
    each credential receives only its minimum reward under ``Ord Reward``
    (``Set.deleteFindMin``: a leader reward if it has one, else the member reward of
    the smallest pool id); the rest are ignored. ``Data.Map.Strict.map`` forces each
    ``deleteFindMin``, so an empty set is an error in Haskell; it raises here.
    """
    if hardfork_allegra_aggregated_rewards(pv):
        return dict(rewards), {}
    delivered: dict[Credential, RewardSet] = {}
    ignored: dict[Credential, RewardSet] = {}
    for cred, rs in rewards.items():
        if not rs:
            raise ValueError(
                "Set.deleteFindMin: can not return the minimal element of an empty set"
            )
        delivered[cred] = (rs[0],)
        if len(rs) > 1:
            ignored[cred] = rs[1:]
    return delivered, ignored


def aggregate_rewards(
    pv: ProtVer, rewards: Mapping[Credential, RewardSet]
) -> dict[Credential, Coin]:
    """``aggregateRewards`` (Rewards.hs:186-191): each delivered credential's total."""
    delivered, _ = filter_rewards(pv, rewards)
    return {c: Coin(sum(r.reward_amount.un_coin for r in rs)) for c, rs in delivered.items()}


def sum_rewards(pv: ProtVer, rewards: Mapping[Credential, RewardSet]) -> Coin:
    """``sumRewards`` (Rewards.hs:159-163): ``fold`` of :func:`aggregate_rewards`."""
    return Coin(sum(c.un_coin for c in aggregate_rewards(pv, rewards).values()))


def aggregate_compact_rewards(
    pv: ProtVer, rewards: Mapping[Credential, RewardSet]
) -> dict[Credential, CompactCoin]:
    """``aggregateCompactRewards`` (Rewards.hs:205-210).

    ``foldMap' (compactCoinOrError . rewardAmount)``: every single amount must be a
    ``Word64`` and so must each running sum (``CompactCoin``'s ``Monoid`` is ``Word64``
    addition); a value outside raises, where Haskell's ``compactCoinOrError`` errors.
    """
    delivered, _ = filter_rewards(pv, rewards)
    out: dict[Credential, CompactCoin] = {}
    for c, rs in delivered.items():
        total = 0
        for r in rs:
            total += compact_coin_or_error(r.reward_amount).un_compact_coin
        out[c] = CompactCoin(total & 0xFFFFFFFFFFFFFFFF)
    return out


def sum_compact_rewards(pv: ProtVer, rewards: Mapping[Credential, RewardSet]) -> CompactCoin:
    """``sumCompactRewards`` (Rewards.hs:196-200)."""
    total = sum(c.un_compact_coin for c in aggregate_compact_rewards(pv, rewards).values())
    return CompactCoin(total & 0xFFFFFFFFFFFFFFFF)


# ---------------------------------------------------------------------------
# Per-pool reward information
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LeaderOnlyReward:
    """``LeaderOnlyReward {lRewardPool, lRewardAmount}`` (Rewards.hs:221-235)."""

    l_reward_pool: KeyHash
    l_reward_amount: Coin


def leader_reward_to_general(r: LeaderOnlyReward) -> Reward:
    """``leaderRewardToGeneral`` (Rewards.hs:237-238)."""
    return Reward(RewardType.LEADER_REWARD, r.l_reward_pool, r.l_reward_amount)


def enc_leader_only_reward(e: Encoder, r: LeaderOnlyReward) -> None:
    """``encode $ Rec LeaderOnlyReward !> To pool !> To c`` (Rewards.hs:231-232)."""
    e.encode_list_len(2)
    e.encode_bytes(r.l_reward_pool)
    e.encode_integer(r.l_reward_amount.un_coin)


def dec_leader_only_reward(d: VersionedDecoder) -> LeaderOnlyReward:
    """``decode $ RecD LeaderOnlyReward <! From <! From`` (Rewards.hs:234-235)."""
    return decode_rec_d(
        d,
        2,
        lambda d: LeaderOnlyReward(KeyHash(d.decode_fixed_sized(28)), Coin(d.decode_word64())),
    )


@dataclass(frozen=True, slots=True)
class PoolRewardInfo:
    """What one block-producing pool's members need: ``PoolRewardInfo`` (Rewards.hs:242-254).

    * ``pool_relative_stake``: the pool's stake over the total stake (sigma).
    * ``pool_pot``: the most the whole pool can earn this epoch.
    * ``pool_ps``: the pool's entry in the go snapshot.
    * ``pool_blocks``: blocks it made (``Natural``).
    * ``pool_leader_reward``: the operator's reward.
    """

    pool_relative_stake: StakeShare
    pool_pot: Coin
    pool_ps: StakePoolSnapShot
    pool_blocks: int
    pool_leader_reward: LeaderOnlyReward


def enc_pool_reward_info(e: Encoder, p: PoolRewardInfo) -> None:
    """``EncCBOR PoolRewardInfo``: a 5-element ``Rec`` (Rewards.hs:260-269)."""
    from vibe.cardano.ledger.core.state_codec import enc_stake_pool_snap_shot

    e.encode_list_len(5)
    encode_rational(e, p.pool_relative_stake)
    e.encode_integer(p.pool_pot.un_coin)
    enc_stake_pool_snap_shot(e, p.pool_ps)
    e.encode_integer(p.pool_blocks)
    enc_leader_only_reward(e, p.pool_leader_reward)


def dec_pool_reward_info(d: VersionedDecoder, ix: Interns | None = None) -> PoolRewardInfo:
    """``DecCBOR PoolRewardInfo``: ``RecD`` of 5 fields, the snapshot by ``decNoShareCBOR``
    (fresh interns: Rewards.hs:271-280).
    """
    from vibe.cardano.ledger.core.state_codec import Interns, dec_stake_pool_snap_shot

    interns = ix if ix is not None else Interns()

    def body(d: VersionedDecoder) -> PoolRewardInfo:
        sigma = StakeShare(decode_rational(d))
        pot = Coin(d.decode_word64())
        ps = dec_stake_pool_snap_shot(d, interns)
        blocks = d.decode_natural()
        return PoolRewardInfo(sigma, pot, ps, blocks, dec_leader_only_reward(d))

    return decode_rec_d(d, 5, body)


def not_pool_owner(owners: Container[KeyHash], cred: Credential) -> bool:
    """``notPoolOwner`` (Rewards.hs:282-288): a script credential is never an owner."""
    kh = cred_key_hash(cred)
    return kh is None or kh not in owners


def reward_one_pool_member(
    pv: ProtVer,
    total_stake: Coin,
    addrs_rew: Container[Credential],
    reward_info: PoolRewardInfo,
    cred: Credential,
    stake: Coin,
) -> Coin | None:
    """``rewardOnePoolMember`` (Rewards.hs:291-321): one delegator's member reward.

    ``None`` (``Nothing``) when the credential is filtered out (before Babbage it must
    be registered: ``hardforkBabbageForgoRewardPrefilter``), is an owner that
    self-delegates, or earns 0. The three conditions are tested in Haskell's ``&&``
    order, so the share ``c % totalStake`` is only formed when Haskell forms it.
    """
    if not (hardfork_babbage_forgo_reward_prefilter(pv) or cred in addrs_rew):
        return None
    ps = reward_info.pool_ps
    if not not_pool_owner(ps.spss_self_delegated_owners, cred):
        return None
    pool_r = reward_info.pool_pot
    if pool_r.un_coin <= ps.spss_cost.un_coin:
        return None  # calcStakePoolMemberReward is mempty without forcing the share
    # warning (Haskell's own): totalStake could be zero
    stake_share = StakeShare(Fraction(stake.un_coin, total_stake.un_coin))
    r = calc_stake_pool_member_reward(
        pool_r, ps.spss_cost, ps.spss_margin, stake_share, reward_info.pool_relative_stake
    )
    return r if r.un_coin != 0 else None


def _ratio_or_zero(x: int, y: int) -> Fraction:
    """``x %? y``: 0 when ``y`` is 0 (BaseTypes/NonZero.hs:148-153)."""
    return Fraction(0) if y == 0 else Fraction(x, y)


def mk_pool_reward_info(
    pp: RewardPParams,
    r: Coin,
    blocks: BlocksMade,
    blocks_total: int,
    total_stake: Coin,
    total_active_stake: NonZero[Coin],
    stake_pool_id: KeyHash,
    snap: StakePoolSnapShot,
) -> StakeShare | PoolRewardInfo:
    """``mkPoolRewardInfo`` (Rewards.hs:331-394): ``Left sigma`` or ``Right PoolRewardInfo``.

    A pool that made no blocks gets ``Left`` its relative stake (a ``StakeShare``, for
    the ranking likelihood only); otherwise its ``PoolRewardInfo``. ``r`` is the
    epoch's reward pot after the treasury cut, ``blocks_total`` all blocks of the
    epoch, ``total_stake`` the circulation and ``total_active_stake`` the snapshot's.

    The pool pot is ``floor (appPerf * maxP)``, where ``maxP`` is ``maxPool'`` when the
    owners' stake covers the pledge and 0 otherwise; the apparent performance uses
    the pool's share of the *active* stake (``sigmaA``), the pot its share of the
    *total* stake (``sigma``).
    """
    pool_total_stake = snap.spss_stake.un_compact_coin
    sigma = _ratio_or_zero(pool_total_stake, total_stake.un_coin)
    n = blocks.un_blocks_made.get(stake_pool_id)
    if n is None:
        return StakeShare(sigma)
    self_delegated_owners_stake = snap.spss_self_delegated_owners_stake.un_coin
    pledge = snap.spss_pledge.un_coin
    if pledge <= self_delegated_owners_stake:
        if pp.pp_n_opt == 0:
            raise ValueError("nOpt is zero")  # nonZeroOr ... error (Rewards.hs:384)
        # pledge % totalStake: Haskell errors here when the total stake is 0
        pool_relative_pledge = Fraction(pledge, total_stake.un_coin)
        max_p = max_pool_(
            pp.pp_a0,
            NonZero(pp.pp_n_opt),
            r,
            sigma,
            pool_relative_pledge,
            pp.pp_max_pledge_leverage,
        ).un_coin
    else:
        max_p = 0
    sigma_a = Fraction(pool_total_stake, total_active_stake.un_non_zero.un_coin)
    app_perf = mk_apparent_performance(pp.pp_d, sigma_a, n, blocks_total)
    pool_r = rational_to_coin_via_floor(app_perf * max_p)
    pool_owner_relative_stake = _ratio_or_zero(self_delegated_owners_stake, total_stake.un_coin)
    operator_reward = calc_stake_pool_operator_reward(
        pool_r,
        snap.spss_cost,
        snap.spss_margin,
        StakeShare(pool_owner_relative_stake),
        StakeShare(sigma),
    )
    return PoolRewardInfo(
        pool_relative_stake=StakeShare(sigma),
        pool_pot=pool_r,
        pool_ps=snap,
        pool_blocks=n,
        pool_leader_reward=LeaderOnlyReward(stake_pool_id, operator_reward),
    )
