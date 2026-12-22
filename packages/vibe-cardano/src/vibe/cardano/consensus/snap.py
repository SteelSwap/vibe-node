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
into the live chain, takes the asyncio executor lock around the heavy
``take_mark_snapshot`` call, and publishes the ``PoolInfo`` map via an
``atomically()`` write to ``stake_tvar``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import NamedTuple

from pycardano.certificate import PoolParams

from vibe.cardano.consensus.epoch_boundary import StakeSnapshot
from vibe.cardano.ledger.shelley_delegation import DelegationState

__all__ = [
    "PoolInfo",
    "SnapShots",
    "build_pool_info_map",
    "rotate_snapshots",
    "take_mark_snapshot",
]


@dataclass(frozen=True, slots=True)
class PoolInfo:
    """Stake distribution entry for a single pool, as published to ``stake_tvar``.

    Interim type: it lived in the old ``consensus/header_validation.py`` (now the
    ``Ouroboros.Consensus.HeaderValidation`` contract) and is replaced by the
    ledger's ``PoolDistr``/``IndividualPoolStake`` when plan module 3.8 wires
    header validation (rework plan §3).

    Attributes:
        vrf_vk: 32-byte VRF verification key for this pool.
        relative_stake: Pool's relative stake as a float in [0.0, 1.0].
        cold_vk: 32-byte cold (pool operator) verification key.
        ocert_issue_number: Current on-chain OCert issue number for this pool.
    """

    vrf_vk: bytes
    relative_stake: float
    cold_vk: bytes
    ocert_issue_number: int


class SnapShots(NamedTuple):
    """Mark/Set/Go ring of frozen ``StakeSnapshot`` values.

    Attributes:
        mark: End-of-current-epoch in-progress snapshot. Built every
            epoch boundary from the freshly-promoted ``DelegationState``.
        set: Snapshot frozen at end of epoch (e - 1). This is what
            ``nesPd`` reads — the value consulted by inbound header
            validation AND the value forge_loop uses to compute its own
            relative-stake at the boundary.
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


def build_pool_info_map(
    snapshot: StakeSnapshot,
    pool_params: dict[bytes, PoolParams],
    opcert_counters: dict[bytes, int],
) -> dict[bytes, PoolInfo]:
    """Construct the ``dict[bytes, PoolInfo]`` published to ``stake_tvar``.

    The published map is read by:

      * ``forge_loop`` -- to compute its own relative_stake AND read its
        VRF VK / cold VK / opcert counter for forge eligibility
      * ``node.run`` / ``node.kernel`` -- the leader-stake source
        (snapshot-frozen, NOT live)

    Both consumers therefore see the SAME 2-epoch-lagged view, which is
    the whole point of the SnapShots ring (critique correctness #1).

    Behaviour:

      * A pool present in ``pool_params`` but absent from
        ``snapshot.pool_stakes`` is emitted with ``relative_stake=0.0``.
        This is needed so opcert validation works for newly-registered
        pools that have zero stake in their first appearance.

      * A pool present in ``snapshot.pool_stakes`` but absent from
        ``pool_params`` is silently DROPPED. This should not happen in
        practice -- ``take_mark_snapshot`` filters on the same ``pools``
        map -- but the defensive drop avoids constructing a malformed
        PoolInfo with empty vrf_vk.

    Args:
        snapshot: The ``set`` snapshot (the one being published).
        pool_params: Map of pool key hash -> PoolParams from the
            DelegationState that produced the snapshot (post-promotion).
        opcert_counters: Map of pool key hash -> current on-chain opcert
            issue number. Missing entries default to 0.

    Returns:
        Map of pool_id -> PoolInfo suitable for direct write to
        ``stake_tvar``.
    """
    total = snapshot.total_stake
    pool_info_map: dict[bytes, PoolInfo] = {}

    # First pass: every registered pool gets an entry (default zero stake).
    for pool_id, params in pool_params.items():
        stake = snapshot.pool_stakes.get(pool_id, 0)
        relative = (stake / total) if total > 0 else 0.0
        vrf_vk = bytes(getattr(params, "vrf_keyhash", b"") or b"")
        cold_vk = bytes(getattr(params, "operator", b"") or b"")
        issue_no = int(opcert_counters.get(pool_id, 0))
        pool_info_map[pool_id] = PoolInfo(
            vrf_vk=vrf_vk,
            relative_stake=relative,
            cold_vk=cold_vk,
            ocert_issue_number=issue_no,
        )

    # Second pass is a no-op for now -- pools in snapshot but absent
    # from pool_params are dropped (see docstring).

    return pool_info_map
