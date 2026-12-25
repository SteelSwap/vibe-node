"""The legacy kernel's stake snapshot record.

Only :class:`StakeSnapshot` is left here: the kernel's snapshot ring
(``node/kernel.py``), ``consensus/snap.py`` and the forge loop still read it,
until M7.8.18 moves them to the ledger's ``SnapShots``.

The epoch-boundary rules themselves are ports of the Haskell ledger:

* SNAP: ``vibe.cardano.ledger.eras.shelley.rules.snap`` (Shelley Rules/Snap.hs);
* POOLREAP: ``vibe.cardano.ledger.eras.shelley.rules.pool_reap``
  (Shelley Rules/PoolReap.hs);
* the snapshot functions (``snapShotFromInstantStake``, ``calculatePoolDistr``):
  ``vibe.cardano.ledger.core.state.snapshots`` (Cardano/Ledger/State/SnapShots.hs);
* ``nesPd``: ``vibe.cardano.ledger.eras.conway.rules.new_epoch``
  (Conway Rules/NewEpoch.hs:178-188).

M7.4.13 removed this module's own boundary processing (``compute_stake_distribution``,
``relative_stake``, ``EpochTransition``, ``process_epoch_boundary``): nothing on the
live path called it, and it did not follow the Haskell rules.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pycardano.certificate import PoolParams

__all__ = ["StakeSnapshot"]


@dataclass(frozen=True, slots=True)
class StakeSnapshot:
    """Snapshot of the stake distribution at an epoch boundary.

    Cardano uses a 2-epoch lag for stake:

        Epoch N-2 end -> snapshot taken
        Epoch N-1     -> snapshot is "set" (immutable)
        Epoch N       -> snapshot used for leader election

    This ensures leader election is deterministic — all nodes agree on the
    stake distribution used for slot assignment.

    Spec ref: Shelley spec Section 11, Figure 46 (SNAP rule).
    Haskell ref: ``SnapShot`` in ``Cardano.Ledger.Shelley.LedgerState``
        contains ``ssStake`` (delegator stake), ``ssDelegations``, ``ssPoolParams``.

    Attributes:
        pool_stakes: Mapping from pool_key_hash -> total stake delegated to
            that pool (including the operator's pledge), in lovelace.
        total_stake: Denominator for sigma. Haskell ``SnapShot._stake`` is
            the sum over ALL registered credentials' stake (delegated or
            not). The live path (``take_mark_snapshot``) and Mithril
            bootstrap (``compact_total_stake`` from ``nesPd[1]``) both
            populate this correctly.
        pool_params: Mapping from pool_key_hash -> PoolParams at snapshot time.
    """

    pool_stakes: dict[bytes, int] = field(default_factory=dict)
    """pool_key_hash -> total delegated stake (lovelace)."""

    total_stake: int = 0
    """Network-wide registered stake total (sigma denominator)."""

    pool_params: dict[bytes, PoolParams] = field(default_factory=dict)
    """pool_key_hash -> PoolParams at the time of the snapshot."""
