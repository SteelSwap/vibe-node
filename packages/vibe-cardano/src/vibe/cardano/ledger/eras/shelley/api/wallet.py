"""Wallet queries: ``Cardano.Ledger.Shelley.API.Wallet`` (the parts the state queries read).

``getNonMyopicMemberRewards`` answers ``GetNonMyopicMemberRewards``
(``Ouroboros.Consensus.Shelley.Ledger.Query.answerPureBlockQuery``, through
``Cardano.Ledger.Api.State.Query.queryNonMyopicMemberRewards``): for each stake amount
or credential, the reward each pool would pay it under non-myopic delegation
(delegation design spec §5.6). The ranking and the per-pool reward are
``ledger.eras.shelley.pool_rank``'s query-side functions.

``poolsByTotalStakeFraction`` answers ``GetStakeDistribution2`` (consensus
``answerPureBlockQuery``, Query.hs:448-449, with the ledger ``Globals``): the current
snapshot's pool distribution with each pool's relative stake rescaled from active to
total stake (M7.4.20b).

``RewardInfoPool`` and ``RewardParams`` are the result of ``GetRewardInfoPools``
(m7.8.13b): the records and their ``EncCBOR``/``DecCBOR``; computing them
(``getRewardInfoPools``) is the LSQ answer's.

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Wallet.hs
at cardano-ledger 8af7a3a9 (``poolsByTotalStakeFraction`` :185-202, ``getTotalStake``
:205-209, ``getNonMyopicMemberRewards`` :217-253, ``currentSnapshot`` :260-267,
``RewardInfoPool`` :271-287, ``RewardParams`` :298-308, their codecs :406-444);
``circulation``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/PulsingReward.hs:304-306).
"""

from __future__ import annotations

from collections.abc import Set
from dataclasses import dataclass
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.binary.decoder import VersionedDecoder, decode_rec_d
from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core._encoder import Enc
from vibe.cardano.ledger.core.base_types import NonNegativeInterval, UnitInterval
from vibe.cardano.ledger.core.coin import Coin
from vibe.cardano.ledger.core.state_codec import (
    dec_coin,
    dec_unit_interval,
    enc_coin,
    enc_unit_interval,
)

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.ledger.core.state.snapshots import SnapShot
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState

__all__ = [
    "RewardInfoPool",
    "RewardParams",
    "circulation",
    "current_snapshot",
    "dec_reward_info_pool",
    "dec_reward_params",
    "enc_double",
    "enc_reward_info_pool",
    "enc_reward_params",
    "get_non_myopic_member_rewards",
    "get_total_stake",
    "pools_by_total_stake_fraction",
]


def circulation(es: EpochState, supply: Coin) -> Coin:
    """``circulation (EpochState acnt _ _ _) supply = supply <-> casReserves acnt``.

    Haskell: PulsingReward.hs:304-306 (``Coin`` subtraction, unbounded).
    """
    return Coin(supply.un_coin - es.es_chain_account_state.cas_reserves.un_coin)


def current_snapshot(nes: NewEpochState) -> SnapShot:
    """``currentSnapshot`` (Wallet.hs:260-267): a snapshot of the current ledger state.

    ``snapShotFromInstantStake`` of the instant stake, the delegation state and the pool
    state; with a state store behind the accounts the store builds it
    (``core.state.snapshots.snap_shot_from_instant_stake``).
    """
    from vibe.cardano.ledger.core.state.snapshots import snap_shot_from_instant_stake

    ls = nes.nes_es.es_l_state
    cert = ls.ls_cert_state
    return snap_shot_from_instant_stake(
        ls.ls_utxo_state.utxos_instant_stake, cert.dstate, cert.pstate
    )


def pools_by_total_stake_fraction(globals_: Globals, nes: NewEpochState) -> PoolDistr:
    """``poolsByTotalStakeFraction`` (Wallet.hs:185-202): pool sizes as fractions of total stake.

    ``calculatePoolDistr`` of the current snapshot (active stake), then every pool's
    ``individualPoolStake`` times ``stakeRatio = unCoin (unNonZero totalActiveStake) %?
    totalStake``, where ``totalStake`` is :func:`get_total_stake` and ``%?`` is 0 when
    the denominator is 0 (``Cardano.Ledger.BaseTypes.NonZero``, NonZero.hs:150-153).
    ``individualTotalPoolStake``, the VRF and BLS keys and ``pdTotalActiveStake`` stay
    as the active-stake distribution has them. Exact ``Rational`` arithmetic
    (``Fraction``), as in Haskell; a negative total stake (reserves above
    ``maxLovelaceSupply``) gives negative fractions there too.
    """
    from dataclasses import replace

    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.ledger.core.state.snapshots import calculate_pool_distr

    total_stake = get_total_stake(globals_, nes).un_coin
    pd = calculate_pool_distr(current_snapshot(nes))
    total_active = pd.pd_total_active_stake
    active = total_active.un_non_zero.un_coin
    stake_ratio = Fraction(0) if total_stake == 0 else Fraction(active, total_stake)
    return PoolDistr(
        {
            pool_id: replace(ips, individual_pool_stake=ips.individual_pool_stake * stake_ratio)
            for pool_id, ips in pd.un_pool_distr.items()
        },
        total_active,
    )


def get_total_stake(globals_: Globals, nes: NewEpochState) -> Coin:
    """``getTotalStake`` (Wallet.hs:205-209): ``circulation`` of the epoch state at
    ``maxLovelaceSupply``.
    """
    return circulation(nes.nes_es, Coin(globals_.max_lovelace_supply))


def get_non_myopic_member_rewards(
    globals_: Globals, nes: NewEpochState, keys: Set[Coin | Credential]
) -> dict[Coin | Credential, dict[KeyHash, Coin]]:
    """``getNonMyopicMemberRewards`` (Wallet.hs:217-253).

    ``totalStake = circulation es maxSupply``; a share is ``x %? totalStake`` (0 when the
    total is 0); a credential's share is its active stake in the current snapshot (0
    when absent), a ``Coin`` key's is the coin itself. Every pool of the current
    snapshot gets an entry: ``calcNonMyopicMemberReward`` with the pool's pledge share
    as ``s``, its snapshot stake share as ``sigma`` and ``percentile'`` of its
    likelihood (``mempty`` when it has none) as the hit-rate estimate, when its pledge
    is at most its self-delegated owners' stake, else 0. The top pools are ranked from
    the pools that have both a likelihood and a snapshot entry.

    A key's result map is built in ascending pool-id order; the keys are the given set.
    """
    from vibe.cardano.ledger.eras.shelley.ledger_state import cur_pparams_epoch_state
    from vibe.cardano.ledger.eras.shelley.pool_rank import (
        calc_non_myopic_member_reward,
        get_top_ranked_pools,
        likelihood_mempty,
        percentile_,
    )

    es = nes.nes_es
    max_supply = Coin(globals_.max_lovelace_supply)
    total_stake_coin = circulation(es, max_supply)
    total_stake = total_stake_coin.un_coin

    def to_share(x: int) -> Fraction:
        return Fraction(0) if total_stake == 0 else Fraction(x, total_stake)

    pp = cur_pparams_epoch_state(es)  # ``es ^. curPParamsEpochStateL`` (Wallet.hs:236)
    ls = es.es_non_myopic.likelihoods_nm
    r_pot = es.es_non_myopic.reward_pot_nm
    snap = current_snapshot(nes)
    active = snap.ss_active_stake.un_active_stake
    pools = sorted(snap.ss_stake_pools_snap_shot.items(), key=lambda kv: bytes(kv[0]))

    estimates: dict[KeyHash, float] = {}

    def hit_rate(pool_id: KeyHash) -> float:
        pe = estimates.get(pool_id)
        if pe is None:
            lk = ls.get(pool_id)
            pe = percentile_(likelihood_mempty() if lk is None else tuple(lk))
            estimates[pool_id] = pe
        return pe

    top_pools = get_top_ranked_pools(
        r_pot,
        total_stake_coin,
        pp,
        {pool_id: (hit_rate(pool_id), spss) for pool_id, spss in pools if pool_id in ls},
    )

    def mem_share(key: Coin | Credential) -> Fraction:
        if isinstance(key, Coin):
            return to_share(key.un_coin)
        swd = active.get(key)
        return to_share(0 if swd is None else swd.swd_stake.un_non_zero.un_compact_coin)

    out: dict[Coin | Credential, dict[KeyHash, Coin]] = {}
    for key in keys:
        t = mem_share(key)
        per_pool: dict[KeyHash, Coin] = {}
        for pool_id, spss in pools:
            if spss.spss_pledge.un_coin <= spss.spss_self_delegated_owners_stake.un_coin:
                per_pool[pool_id] = calc_non_myopic_member_reward(
                    pp,
                    r_pot,
                    pool_id,
                    spss.spss_cost,
                    spss.spss_margin,
                    to_share(spss.spss_pledge.un_coin),
                    to_share(spss.spss_stake.un_compact_coin),
                    t,
                    top_pools,
                    hit_rate(pool_id),
                )
            else:
                per_pool[pool_id] = Coin(0)
        out[key] = per_pool
    return out


# ---------------------------------------------------------------------------
# RewardInfoPool / RewardParams (GetRewardInfoPools' result)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RewardInfoPool:
    """``data RewardInfoPool`` (Wallet.hs:271-287): what one pool's member rewards depend on.

    ``performance_estimate`` is a Haskell ``Double`` (blocks made over blocks expected).
    """

    stake: Coin
    owner_pledge: Coin
    owner_stake: Coin
    cost: Coin
    margin: UnitInterval
    performance_estimate: float


@dataclass(frozen=True, slots=True)
class RewardParams:
    """``data RewardParams`` (Wallet.hs:298-308): the global reward inputs."""

    n_opt: int  # Word16
    a0: NonNegativeInterval
    r_pot: Coin
    total_stake: Coin


def enc_double(e: Enc, x: float) -> None:
    """``encodeDouble``: cborg's ``TkFloat64``, always 8 bytes; a NaN is the canonical half NaN.

    cborg ``doubleMP`` (Codec/CBOR/Write.hs:593-595), as
    :meth:`vibe.cardano.binary.encoder.Encoder.encode_double`.
    """
    import math
    import struct

    e.raw(b"\xf9\x7e\x00" if math.isnan(x) else b"\xfb" + struct.pack(">d", x))


def enc_reward_params(e: Enc, p: RewardParams) -> None:
    """``EncCBOR RewardParams``: ``Rec RewardParams !> To nOpt !> To a0 !> To rPot !> To totalStake``.

    Haskell: Wallet.hs:406-413. ``nOpt`` is ``encodeWord16``.
    """
    if not 0 <= p.n_opt < 2**16:
        raise ValueError(f"nOpt {p.n_opt} is not a Word16")
    e.list_len(4)
    e.word(p.n_opt)
    e.raw(p.a0.to_cbor())
    enc_coin(e, p.r_pot)
    enc_coin(e, p.total_stake)


def dec_reward_params(d: VersionedDecoder) -> RewardParams:
    """``DecCBOR RewardParams``: ``RecD RewardParams <! From <! From <! From <! From`` (Wallet.hs:415-422)."""

    def body(d: VersionedDecoder) -> RewardParams:
        return RewardParams(
            d.decode_word16(), NonNegativeInterval.decode(d), dec_coin(d), dec_coin(d)
        )

    return decode_rec_d(d, 4, body)


def enc_reward_info_pool(e: Enc, p: RewardInfoPool) -> None:
    """``EncCBOR RewardInfoPool``: five ``To`` fields then ``E encodeDouble`` (Wallet.hs:424-433)."""
    e.list_len(6)
    enc_coin(e, p.stake)
    enc_coin(e, p.owner_pledge)
    enc_coin(e, p.owner_stake)
    enc_coin(e, p.cost)
    enc_unit_interval(e, p.margin)
    enc_double(e, p.performance_estimate)


def dec_reward_info_pool(d: VersionedDecoder) -> RewardInfoPool:
    """``DecCBOR RewardInfoPool``: five ``From`` fields then ``D decodeDouble`` (Wallet.hs:435-444)."""

    def body(d: VersionedDecoder) -> RewardInfoPool:
        return RewardInfoPool(
            dec_coin(d),
            dec_coin(d),
            dec_coin(d),
            dec_coin(d),
            dec_unit_interval(d),
            d.decode_double(),
        )

    return decode_rec_d(d, 6, body)
