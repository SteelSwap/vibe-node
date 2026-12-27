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

Haskell: vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/API/Wallet.hs
at cardano-ledger 8af7a3a9 (``poolsByTotalStakeFraction`` :185-202, ``getTotalStake``
:205-209, ``getNonMyopicMemberRewards`` :217-253, ``currentSnapshot`` :260-267);
``circulation``
(vendor/cardano-ledger/eras/shelley/impl/src/Cardano/Ledger/Shelley/LedgerState/PulsingReward.hs:304-306).
"""

from __future__ import annotations

from collections.abc import Set
from fractions import Fraction
from typing import TYPE_CHECKING

from vibe.cardano.core_types import Credential, KeyHash
from vibe.cardano.ledger.core.coin import Coin

if TYPE_CHECKING:
    from vibe.cardano.ledger.core.base_types import Globals
    from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
    from vibe.cardano.ledger.core.state.snapshots import SnapShot
    from vibe.cardano.ledger.eras.shelley.ledger_state import EpochState, NewEpochState

__all__ = [
    "circulation",
    "current_snapshot",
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
