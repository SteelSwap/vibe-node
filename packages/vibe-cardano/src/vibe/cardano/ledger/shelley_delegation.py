"""The legacy delegation state the live node still reads (M7.4.26 deletes it).

What is left of the flat Shelley delegation module: ``DelegationState``,
``promote_future_pools``, ``apply_pending_rewards`` and the two hash helpers, used by
``ledger/delegation.py``, ``consensus/snap.py`` and ``node/kernel.py``. The strict
certificate path that was here (``DelegationError``, ``process_certificate(s)``,
``compute_certificate_deposits``) was deleted in M7.4.10: nothing on the live path
imported it. The ported rules are Conway DELEG
(``vibe.cardano.ledger.eras.conway.rules.deleg``) and Shelley POOL
(``vibe.cardano.ledger.eras.shelley.rules.pool``).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pycardano.certificate import (
    PoolParams,
    StakeCredential,
)
from pycardano.hash import PoolKeyHash

# ---------------------------------------------------------------------------
# Delegation state
# ---------------------------------------------------------------------------


@dataclass
class DelegationState:
    """Tracks the delegation and staking state across the ledger.

    This corresponds to the DState and PState components from the Shelley
    formal spec (Figures 30-31), combined into a single dataclass for
    ergonomic use.

    Spec ref: Shelley ledger formal spec, Section 8, Figures 30-31.
    Haskell ref: ``DState`` and ``PState`` in
        ``Cardano.Ledger.Shelley.LedgerState``

    Attributes:
        rewards: Map from stake credential hash -> accumulated rewards (lovelace).
            A credential being present in this map means it is registered.
            Spec: rewards ∈ StakeCredential ↦ Coin
        delegations: Map from stake credential hash -> pool key hash.
            Spec: delegations ∈ StakeCredential ↦ KeyHash
        pools: Map from pool key hash -> PoolParams.
            Spec: stpools ∈ KeyHash ↦ PoolParams
        retiring: Map from pool key hash -> epoch number when pool retires.
            Spec: retiring ∈ KeyHash ↦ Epoch
    """

    rewards: dict[bytes, int] = field(default_factory=dict)
    """stake_credential_hash -> reward balance (lovelace)"""

    delegations: dict[bytes, bytes] = field(default_factory=dict)
    """stake_credential_hash -> pool_key_hash"""

    pools: dict[bytes, PoolParams] = field(default_factory=dict)
    """pool_key_hash -> PoolParams"""

    retiring: dict[bytes, int] = field(default_factory=dict)
    """pool_key_hash -> retirement epoch"""

    future_pools: dict[bytes, PoolParams] = field(default_factory=dict)
    """pool_key_hash -> PoolParams for re-registered pools (pending promotion).

    Conway/Babbage re-registrations land here and are promoted into ``pools``
    at the next epoch boundary via :func:`promote_future_pools`. This
    preserves the 2-epoch lag for VRF VK updates (Haskell SNAP semantics).
    """

    pending_rewards: dict[bytes, int] = field(default_factory=dict)
    """stake_credential_hash -> queued reward delta (lovelace).

    Reward refunds and grants observed mid-epoch accumulate here and are
    applied to ``rewards`` at the next boundary via
    :func:`apply_pending_rewards`. This matches the Haskell ``rewardUpdate``
    pipeline which folds pending updates into the live reward map at
    epoch boundaries (RUPD/REWARD rules).
    """


# ---------------------------------------------------------------------------
# Epoch-boundary state promotions (VNODE-416 Phase 2B)
# ---------------------------------------------------------------------------


def promote_future_pools(state: DelegationState) -> None:
    """Promote pending pool re-registrations into the live ``pools`` map.

    Mutates ``state`` in place. Called at epoch boundaries
    BEFORE :func:`take_mark_snapshot` so the snapshot sees the
    POST-promotion pool params (matching Haskell SNAP rule semantics).

    Idempotent: a second call without any new re-registrations is a no-op.

    Spec ref: Shelley spec Section 11 (SNAP rule) — psFutureStakePoolParams
        is folded into psStakePoolParams at the SNAP boundary.
    Haskell ref: ``Cardano.Ledger.Shelley.LedgerState.applyPParams`` (snap
        boundary) folds ``psFutureStakePoolParams`` into ``psStakePoolParams``.

    Args:
        state: ``DelegationState`` to mutate.
    """
    for pool_id, params in state.future_pools.items():
        state.pools[pool_id] = params
    state.future_pools.clear()


def apply_pending_rewards(
    state: DelegationState,
    rewards: dict[bytes, int] | None = None,
) -> None:
    """Fold queued reward deltas into the live ``rewards`` map.

    Mutates ``state`` in place. Called at epoch boundaries to apply
    any rewards (grants from RUPD or refunds from deregistration) that
    were observed mid-epoch and queued in ``pending_rewards``.

    The optional ``rewards`` argument allows callers to inject additional
    rewards (e.g. computed by the RUPD rule) on top of the queued ones.
    Both maps are folded; existing entries in ``state.rewards`` receive
    the signed delta. Credentials whose final balance drops to zero are
    NOT removed (Haskell behaviour — the credential remains registered
    with a zero balance).

    Spec ref: Shelley spec Section 11 (REWARD/RUPD rules).
    Haskell ref: ``Cardano.Ledger.Shelley.Rules.Rupd``,
        ``Cardano.Ledger.Shelley.LedgerState.applyRUpd``.

    Args:
        state: ``DelegationState`` to mutate.
        rewards: Optional additional ``cred -> signed delta`` to apply on
            top of ``state.pending_rewards``. Defaults to ``None``
            (only the queued deltas are folded).
    """
    for cred, delta in state.pending_rewards.items():
        if cred in state.rewards:
            state.rewards[cred] = state.rewards[cred] + int(delta)
        else:
            # Lenient: if the credential is no longer registered, drop
            # the queued delta silently (Haskell folds at RUPD time, when
            # the credential is guaranteed to be registered).
            continue
    state.pending_rewards.clear()

    if rewards:
        for cred, delta in rewards.items():
            if cred in state.rewards:
                state.rewards[cred] = state.rewards[cred] + int(delta)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _credential_hash(cred: StakeCredential) -> bytes:
    """Extract the raw 28-byte hash from a StakeCredential.

    Works for both VerificationKeyHash and ScriptHash credentials.
    """
    return bytes(cred.credential)


def _pool_key_hash(pkh: PoolKeyHash) -> bytes:
    """Extract raw bytes from a PoolKeyHash."""
    return bytes(pkh)
