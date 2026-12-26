"""The legacy delegation state the live node still reads (M7.4.26 deletes it).

What is left of the flat Shelley delegation module: ``DelegationState``,
``promote_future_pools`` and the two hash helpers, used by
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
    """stake_credential_hash -> queued deposit refund (lovelace); written, never read.

    The legacy certificate path (``ledger/delegation.py``, Conway ``UnregCert``) still
    queues refunds here, so the field stays until M7.4.26 deletes this module with the
    legacy kernel. Nothing reads it: its fold (``apply_pending_rewards``) had no caller
    and was deleted in M7.4.15b. The ported reward update is
    ``eras/shelley/pulsing_reward.py`` (RUPD) and NEWEPOCH's ``updateRewards``.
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
