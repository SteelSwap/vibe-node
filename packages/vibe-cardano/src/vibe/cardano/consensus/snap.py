"""SNAP rule — mark/set/go stake snapshot ring (VNODE-416, Phase 2B).

Implements the Haskell SNAP transition: the 2-epoch stake-distribution lag
used by Ouroboros Praos for leader election. Three snapshots are kept at
all times:

    mark -- end-of-current-epoch in-progress
    set  -- frozen at end of epoch e-1; this is what nesPd reads
    go   -- frozen at end of epoch e-2; this is what rewards calculation
            reads

At every real epoch boundary AFTER `psFutureStakePoolParams` promotion and
pending-rewards credit have landed, the ring rotates::

    SnapShots(mark, set, go)  ->  SnapShots(new_mark, mark, set)

Spec ref:
    Shelley formal spec, Section 11 (SNAP rule, Figure 46).

Haskell ref:
    ``Cardano.Ledger.Shelley.Rules.Snap`` (snapTransition);
    ``SnapShots`` in ``Cardano.Ledger.Shelley.LedgerState`` is the
    canonical triple of frozen ``SnapShot`` values.

This module is **pure**: no I/O, no logger calls, no mutation of inputs.
The NodeKernel orchestrator (``kernel.rotate_snapshots``) is what wires it
into the live chain and runs the heavy ``take_mark_snapshot`` and
:func:`mark_pool_distr` calls in an executor. :func:`mark_pool_distr` is the
exact ``PoolDistr`` the kernel's ledger view uses for the epochs after the held
``NewEpochState`` (M7.3.11b); the float ``PoolInfo`` map it replaces is gone.
"""

from __future__ import annotations

from fractions import Fraction
from typing import NamedTuple

from vibe.cardano.consensus.epoch_boundary import StakeSnapshot
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.shelley_delegation import DelegationState

__all__ = [
    "SnapShots",
    "mark_pool_distr",
    "rotate_snapshots",
    "take_mark_snapshot",
]


class SnapShots(NamedTuple):
    """Mark/Set/Go ring of frozen ``StakeSnapshot`` values.

    Attributes:
        mark: End-of-current-epoch in-progress snapshot. Built every
            epoch boundary from the freshly-promoted ``DelegationState``.
        set: Snapshot frozen at end of epoch (e - 1). Nothing reads its
            stake any more: the leader check reads the exact ``PoolDistr``
            of the kernel's ledger view (:func:`mark_pool_distr`, M7.3.11b).
        go: Snapshot frozen at end of epoch (e - 2). Reserved for the
            rewards calculation (RUPD/REWARD rules).

    Haskell ref:
        ``data SnapShots = SnapShots { ssStakeMark :: !SnapShot,
                                       ssStakeSet  :: !SnapShot,
                                       ssStakeGo   :: !SnapShot,
                                       ssFee       :: !Coin }``
        from ``Cardano.Ledger.Shelley.LedgerState``. We omit ``ssFee``
        here because reward calculation is out of scope for Phase 2B
        (see ``docs/specs/gaps/vnode-416-phase-2b.md``).
    """

    mark: StakeSnapshot
    set: StakeSnapshot
    go: StakeSnapshot


def take_mark_snapshot(
    cred_stakes: dict[bytes, int],
    delegation_state: DelegationState,
) -> StakeSnapshot:
    """Compute the end-of-epoch ``mark`` snapshot.

    Implements ``aggregateUtxoCoinByCredential + (dom rewards <| delegs |> dom registeredPools)``
    from the Haskell SNAP rule.

    For each registered (cred -> pool) delegation:

      * skip if the credential is NOT registered (``cred not in rewards``)
      * skip if the target pool is NOT registered (``pool not in pools``)
        -- NOTE: this is the POST-future-promotion ``pools`` map, so a pool
        that re-registered during the previous epoch has its VRF VK
        updated BEFORE the snapshot is taken
      * sum ``cred_stakes[cred] + rewards[cred]`` and add to the
        pool's accumulator

    Filter rules verbatim from Haskell SNAP::

        delegStakeFromCreds creds = ...
            stkPart cred
              | cred ∉ dom rewards            = (Coin 0, mempty)
              | cred ∉ dom delegs             = (Coin 0, mempty)
              | otherwise                     = ...

    Performance note:
        On the dev machine with ~200k delegations this runs in ~10-50 ms.
        ``kernel.rotate_snapshots`` calls this inside
        ``loop.run_in_executor`` so the asyncio main loop is not stalled
        for the duration.

    Args:
        cred_stakes: ``cred -> lovelace`` map of per-credential UTxO
            balances, maintained incrementally on the inline path.
        delegation_state: Current delegation state. Caller MUST have
            already promoted ``future_pools`` into ``pools`` via
            ``promote_future_pools`` -- this function reads ``pools``
            verbatim.

    Returns:
        StakeSnapshot with ``pool_stakes``, ``total_stake``, and
        ``pool_params`` populated. ``pool_params`` is a snapshot copy of
        ``delegation_state.pools``; mutating ``delegation_state`` after
        the call does NOT alter the returned snapshot.
    """
    pool_stakes: dict[bytes, int] = {}

    rewards = delegation_state.rewards
    pools = delegation_state.pools
    delegations = delegation_state.delegations

    for cred, pool in delegations.items():
        # cred ∈ rewards  (used as the "registered" membership predicate)
        if cred not in rewards:
            continue
        # pool ∈ stpools  (post-future-promotion)
        if pool not in pools:
            continue
        # cred_stakes already holds Haskell's ``ssStake`` value per credential
        # (UTxO + accumulated rewards, combined). Adding ``rewards[cred]`` on
        # top double-counts because, on this branch, the Mithril extractor
        # populates ``rewards`` from the MARK snapshot's ``_stake`` map as a
        # registration-membership index — not as a separate reward balance.
        # See mithril.py:bootstrap_delegation_state.
        stake_amount = cred_stakes.get(cred, 0)
        if stake_amount <= 0:
            continue
        pool_stakes[pool] = pool_stakes.get(pool, 0) + stake_amount

    # total_stake denominator must match Haskell's ``_stake`` field semantics:
    # the sum of stake over ALL registered credentials (delegated to a
    # registered pool or not). Summing pool_stakes excludes
    # undelegated-but-registered credentials and inflates sigma ~2.4× on
    # preview, causing VRFLeaderValueTooBig at the leader check.
    # Haskell ref: ``SnapShot { ssStake = aggregateUtxoCoinByCredential ... }``
    total = sum(cred_stakes.get(cred, 0) for cred in rewards)
    return StakeSnapshot(
        pool_stakes=pool_stakes,
        total_stake=total,
        pool_params=dict(pools),
    )


def rotate_snapshots(
    prev: SnapShots,
    new_mark: StakeSnapshot,
) -> SnapShots:
    """Pure two-epoch-lag rotation of the snapshot ring.

    Mirrors Haskell::

        ssStakeMark' = newMark
        ssStakeSet'  = ssStakeMark
        ssStakeGo'   = ssStakeSet
        -- ssStakeGo drops off

    Args:
        prev: The current ring (mark, set, go).
        new_mark: Freshly-computed end-of-current-epoch snapshot.

    Returns:
        A new ``SnapShots`` triple. ``prev`` is NOT mutated.
    """
    return SnapShots(mark=new_mark, set=prev.mark, go=prev.set)


def mark_pool_distr(
    cred_stakes: dict[bytes, int],
    delegation_state: DelegationState,
) -> PoolDistr:
    """The ``PoolDistr`` of the mark snapshot SNAP takes now, from the kernel's legacy stake copy.

    ``calculatePoolDistr`` of a ledger ``SnapShot`` built as ``snapShotFromInstantStake``
    builds it: the active stake is every registered credential (``cred in
    delegation_state.rewards``) that delegates to a registered pool and has non-zero
    stake; the total is ``sumAllActiveStake`` (1 when there is none); each registered
    pool's entry has its stake, the exact ratio ``stake %. total`` (``mkStakePoolSnapShot``,
    SnapShots.hs:217-258), its VRF key hash and its number of registered delegators;
    ``calculatePoolDistr`` keeps the pools with at least one delegator
    (SnapShots.hs:647-667). No float is involved.

    This is the interim source of the leader-check stake for the epochs after the held
    ``NewEpochState`` (M7.3.11b, decision D-I2): the kernel's legacy copy of the stake
    (``cred_stakes``, ``delegation_state``) is the epoch-boundary hook's input, and it is
    not the ledger's (it keeps only 28-byte credential hashes, and the live path updates
    it from block bodies outside the ledger rules). Exactness from the epoch after next
    needs the ledger's own boundary (M7.4.23a, M7.4.15b) and per-block application
    (M7.4.25, M7.6.9); M7.8.18 deletes this copy. The credential kind is not kept by
    the legacy copy, so every active credential is held as a key-hash credential: it is
    only summed, never compared with a ledger credential. The ``StakePoolSnapShot``
    fields ``calculatePoolDistr`` does not read (owners, pledge, cost, margin, account)
    are copied from the legacy pool parameters where they are present; the account id
    is not kept by the legacy copy and is ``None``.

    Haskell: Cardano.Ledger.State.SnapShots.snapShotFromInstantStake,
    mkStakePoolSnapShot, calculatePoolDistr
    (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/State/SnapShots.hs:217-258,
    :589-596, :647-667); Cardano.Ledger.State.Stake.sumAllActiveStake (Stake.hs:157-160).
    """
    from vibe.cardano.ledger.core.base_types import UnitInterval, unsafe_non_zero
    from vibe.cardano.ledger.core.coin import Coin, CompactCoin
    from vibe.cardano.ledger.core.credential import key_hash_obj
    from vibe.cardano.ledger.core.state.snapshots import (
        StakePoolSnapShot,
        calculate_pool_distr,
        mk_snap_shot,
    )
    from vibe.cardano.ledger.core.state.stake import ActiveStake, StakeWithDelegation
    from vibe.cardano.ledger.core.state_codec import sum_all_active_stake

    registered = delegation_state.rewards
    pools = delegation_state.pools
    delegators: dict[bytes, list[bytes]] = {}
    active: dict[object, StakeWithDelegation] = {}
    for cred, pool in delegation_state.delegations.items():
        if cred not in registered or pool not in pools:
            continue
        delegators.setdefault(pool, []).append(cred)
        stake = cred_stakes.get(cred, 0)
        if stake > 0:
            active[key_hash_obj(cred)] = StakeWithDelegation(
                unsafe_non_zero(CompactCoin(stake)), pool
            )
    active_stake = ActiveStake(active)
    total = sum_all_active_stake(active_stake).un_non_zero.un_coin

    stake_pools: dict[bytes, StakePoolSnapShot] = {}
    for pool, params in pools.items():
        creds = delegators.get(pool, [])
        stake = sum(cred_stakes.get(c, 0) for c in creds if cred_stakes.get(c, 0) > 0)
        cred_set = set(creds)
        owners = frozenset(
            bytes(o) for o in (getattr(params, "pool_owners", None) or ()) if bytes(o) in cred_set
        )
        margin = UnitInterval.bound_rational(Fraction(getattr(params, "margin", 0) or 0))
        stake_pools[pool] = StakePoolSnapShot(
            spss_stake=CompactCoin(stake),
            spss_stake_ratio=Fraction(stake, total),
            spss_self_delegated_owners=owners,
            spss_self_delegated_owners_stake=Coin(sum(cred_stakes.get(o, 0) for o in owners)),
            spss_vrf=bytes(getattr(params, "vrf_keyhash", b"") or b""),
            spss_bls_key=None,
            spss_pledge=Coin(int(getattr(params, "pledge", 0) or 0)),
            spss_cost=Coin(int(getattr(params, "cost", 0) or 0)),
            spss_margin=margin if margin is not None else UnitInterval.bound_rational(0),
            spss_num_delegators=len(creds),
            spss_account_id=None,
        )
    return calculate_pool_distr(mk_snap_shot(active_stake, stake_pools))
