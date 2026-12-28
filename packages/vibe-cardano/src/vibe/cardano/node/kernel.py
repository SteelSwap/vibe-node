"""NodeKernel -- the record the node's threads share, and the legacy stake copy.

The ledger state, the ledger view and the chain-dependent state (the epoch
nonce among them) are the ChainDB's: every consumer reads them through the
ChainDB API (``getCurrentLedger``, the read-only forker at a point,
``getHeaderStateHistory``). The forge reads the ledger state at
``bcPrevPoint`` (NodeKernel/Forge.hs:84-102), and the stake it leads with is
that state's ``nesPd``, which the ledger's NEWEPOCH writes inside ChainSel's
``validateFork`` (M7.6.9d).

What is left here until M7.8.18 replaces the record with Haskell's
``NodeKernel``: the legacy delegation and stake copy, the snapshot ring and
its journal, which only ``node.ledger_updater`` and ``sync.replay`` still
write (both have no live caller and are deleted in M7.6.9d's last step).

Haskell reference:
    Ouroboros.Consensus.NodeKernel (initNodeKernel, NodeKernel).
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from typing import Any

from vibe.cardano.consensus.epoch_boundary import StakeSnapshot
from vibe.cardano.consensus.journal import StakeJournalEntry
from vibe.cardano.consensus.snap import SnapShots, take_mark_snapshot
from vibe.cardano.consensus.snap import (
    rotate_snapshots as _rotate_snapshots_pure,
)
from vibe.cardano.ledger.delegation import (
    DelegationState,
    apply_block_certs,
)
from vibe.cardano.ledger.shelley_delegation import promote_future_pools

logger = logging.getLogger(__name__)


def _empty_snapshot() -> StakeSnapshot:
    """Construct an empty bootstrap snapshot.

    Used to seed the ``SnapShots`` ring on a fresh kernel; the three
    bootstrap snapshots stay in place until two real epoch boundaries
    fire and the ring rotates them out (interlock).
    """
    return StakeSnapshot(pool_stakes={}, total_stake=0, pool_params={})


__all__ = [
    "NodeKernel",
    "StakeJournalEntry",
]


class NodeKernel:
    """The record the node's threads share, and the legacy stake copy.

    Holds the ChainDB and the legacy delegation state, stake copy, snapshot
    ring and journal that ``node.ledger_updater`` and ``sync.replay`` write
    (no live caller since M7.6.9d; both are deleted in its last step). The
    record itself is M7.8.18's.

    Haskell reference:
        Ouroboros.Consensus.NodeKernel -- owns ChainDB and protocol state.
    """

    def __init__(self, chain_db: Any = None, lock: Any = None) -> None:
        self._chain_db = chain_db

        # Thread-safety: RWLock for concurrent reads / exclusive writes
        if lock is None:
            from vibe.core.rwlock import RWLock

            lock = RWLock()
        self._lock = lock

        # Delegation state tracking
        self._delegation_state: DelegationState = DelegationState()

        # ------------------------------------------------------------------
        # Phase 2B: SnapShots ring, journal, opcert counters
        # ------------------------------------------------------------------

        self._cred_stakes: dict[bytes, int] = {}
        """Mutable per-credential lovelace balance (incremental UTxO mirror)."""

        self._snapshots: SnapShots = SnapShots(
            mark=_empty_snapshot(),
            set=_empty_snapshot(),
            go=_empty_snapshot(),
        )
        """Mark/Set/Go ring rotated at each epoch boundary (Haskell SNAP)."""

        self._opcert_counters: dict[bytes, int] = {}
        """Pool ID -> current on-chain opcert issue number (zero-based)."""

        self._replay_complete: bool = False
        """True after initial immutable DB replay finishes."""

        self._snapshots_rotated_since_bootstrap: int = 0
        """Count of rotations since bootstrap."""

        self._compact_counter: int = 0
        """Throttle LedgerDB.compact() — every 21,600 blocks on live path."""

        self._stake_journal: deque[StakeJournalEntry] = deque(maxlen=2160)
        """Bounded journal of per-block ledger mutations (reversible)."""

        self._journal_lock: threading.RLock = threading.RLock()
        """Serialises access to _stake_journal and associated state mutations."""

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def delegation_state(self) -> DelegationState:
        return self._delegation_state

    # ------------------------------------------------------------------
    # Delegation and stake
    # ------------------------------------------------------------------

    def apply_delegation_certs(self, transactions: list[Any], current_epoch: int) -> None:
        """Apply delegation certificates from a block's transactions."""
        self._delegation_state = apply_block_certs(
            self._delegation_state,
            transactions,
            current_epoch,
        )

    # ------------------------------------------------------------------
    # Phase 2B: snapshot rotation and rollback unwind
    # ------------------------------------------------------------------

    async def rotate_snapshots(self, epoch: int) -> None:
        """Rotate the legacy SnapShots ring at an epoch boundary.

        Implements the two-epoch-lag: ``mark -> set -> go``. Promotes
        ``future_pools`` BEFORE taking the mark snapshot (Haskell SNAP
        semantics), calls :func:`take_mark_snapshot` off the asyncio main loop
        via ``run_in_executor`` and pure-rotates the ring. The stake the forge
        leads with is not this ring's any more: it is the ``nesPd`` of the
        ledger state at ``bcPrevPoint`` (M7.6.9d).

        A synthetic :class:`StakeJournalEntry` is appended (virtual slot ``-1``)
        recording the PRE-rotation ring so a rollback that crosses the
        boundary can restore it.

        Args:
            epoch: The epoch number that just started.
        """
        import asyncio

        loop = asyncio.get_event_loop()

        # 1) Promote future_pools BEFORE taking the mark snapshot so the
        #    snapshot sees the POST-promotion pool_params (Haskell SNAP).
        promote_future_pools(self._delegation_state)

        # 2) Heavy compute off-loaded to executor (~10-50 ms on mainnet).
        try:
            new_mark = await loop.run_in_executor(
                None,
                take_mark_snapshot,
                self._cred_stakes,
                self._delegation_state,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.error("take_mark_snapshot failed: %s", exc)
            return

        # Mutation + journal append serialised by _journal_lock so a
        # concurrent unwind_journal cannot interleave with the ring
        # publication.
        with self._journal_lock:
            # 3) Capture the PRE-rotation ring -- what a rollback restores.
            prev_ring = self._snapshots

            # 4) Pure rotation: new ring is (new_mark, prev.mark, prev.set).
            new_ring = _rotate_snapshots_pure(prev_ring, new_mark)

            # 5) Assign the NEW ring as-is (object identity matters --
            #    tests assert ``kernel._snapshots is post_ring``).
            self._snapshots = new_ring

            logger.info(
                "rotate_snapshots epoch=%d: ring(mark_total=%d, set_total=%d, go_total=%d)",
                epoch,
                new_ring.mark.total_stake,
                new_ring.set.total_stake,
                new_ring.go.total_stake,
            )

            # 8) Advance rotation counter and append journal entry.
            self._snapshots_rotated_since_bootstrap += 1

            # The synthetic boundary entry has no block: virtual slot -1.
            entry = StakeJournalEntry(
                slot=-1,
                block_hash=b"",
                epoch=epoch,
                consumed_deltas=[],
                created_deltas=[],
                cert_delta=None,
                rotated_snapshot=prev_ring,
            )
            self._stake_journal.append(entry)

    async def unwind_journal(self, depth: int) -> None:
        """Reverse the last ``depth`` ledger mutations recorded in the journal.

        Pops up to ``depth`` entries from ``_stake_journal`` and applies
        their inverse deltas to ``_cred_stakes``, ``_delegation_state`` and
        ``_snapshots``. Operates under
        ``_journal_lock`` to serialise with concurrent appends.

        The journal protects ONLY the in-memory kernel state. The
        underlying ``LedgerDB`` rollback (Arrow table truncation) is
        the caller's responsibility.

        Args:
            depth: Number of entries to pop and invert. Clamped to the
                current journal size.
        """
        with self._journal_lock:
            actual = min(depth, len(self._stake_journal))
            for _ in range(actual):
                entry = self._stake_journal.pop()

                # 1) Reverse UTxO deltas: swap consumed <-> created.
                #    Forward apply credited created_deltas and debited
                #    consumed_deltas, so the inverse credits the
                #    consumed and debits the created.
                for cred, value in entry.created_deltas:
                    if cred is None:
                        continue
                    cur = self._cred_stakes.get(cred, 0)
                    new = cur - int(value)
                    if new <= 0:
                        self._cred_stakes.pop(cred, None)
                    else:
                        self._cred_stakes[cred] = new
                for cred, value in entry.consumed_deltas:
                    if cred is None:
                        continue
                    self._cred_stakes[cred] = self._cred_stakes.get(cred, 0) + int(value)

                # 2) Reverse cert delta (swap added <-> removed,
                #    negate reward_changes, drop future_pool_writes).
                if entry.cert_delta is not None:
                    delta = entry.cert_delta
                    for cred in delta.added_delegations:
                        self._delegation_state.delegations.pop(cred, None)
                    for cred, pool in delta.removed_delegations.items():
                        self._delegation_state.delegations[cred] = pool
                    for cred, reward_delta in delta.reward_changes.items():
                        cur = self._delegation_state.rewards.get(cred, 0)
                        self._delegation_state.rewards[cred] = cur - int(reward_delta)
                    for pool_id in delta.added_pools:
                        self._delegation_state.pools.pop(pool_id, None)
                    for pool_id, params in delta.removed_pools.items():
                        self._delegation_state.pools[pool_id] = params  # type: ignore[assignment]
                    # future_pool_writes were queued but never promoted
                    # (promote_future_pools runs at the next boundary),
                    # so drop them.
                    if hasattr(self._delegation_state, "future_pools"):
                        for pool_id in delta.future_pool_writes:
                            self._delegation_state.future_pools.pop(pool_id, None)

                # 3) Restore snapshot ring (object identity preserved
                #    -- tests assert ``kernel._snapshots is pre_ring``).
                if entry.rotated_snapshot is not None:
                    self._snapshots = entry.rotated_snapshot
                    self._snapshots_rotated_since_bootstrap = max(
                        0,
                        self._snapshots_rotated_since_bootstrap - 1,
                    )
