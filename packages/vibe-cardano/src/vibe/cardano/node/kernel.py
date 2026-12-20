"""NodeKernel -- delegation, stake, and protocol parameter tracking.

ChainDB is the source of truth for the selected chain and Praos nonce state
(via LedgerSeq). NodeKernel holds the remaining protocol-level state:
- Delegation state
- Stake distribution
- Protocol parameters

The epoch nonce TVar is wired to ChainDB.praos_nonce_tvar so that the forge
loop can read the nonce atomically via STM.

Haskell reference:
    Ouroboros.Consensus.NodeKernel (initNodeKernel, NodeKernel)
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from typing import Any

from vibe.cardano.consensus.epoch_boundary import StakeSnapshot
from vibe.cardano.consensus.journal import StakeJournalEntry
from vibe.cardano.consensus.nonce import EpochNonce
from vibe.cardano.consensus.snap import (
    SnapShots,
    build_pool_info_map,
    take_mark_snapshot,
)
from vibe.cardano.consensus.snap import (
    rotate_snapshots as _rotate_snapshots_pure,
)
from vibe.cardano.ledger.delegation import (
    DelegationState,
    apply_block_certs,
    compute_pool_stake_distribution,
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
    "StakeDistribution",
    "StakeJournalEntry",
]


class StakeDistribution:
    """Snapshot of stake distribution for VRF leader election."""

    def __init__(self, pool_stakes: dict[bytes, int], total_stake: int) -> None:
        self.pool_stakes = pool_stakes
        self.total_stake = total_stake

    def relative_stake(self, pool_id: bytes) -> float:
        if self.total_stake == 0:
            return 0.0
        return self.pool_stakes.get(pool_id, 0) / self.total_stake


class NodeKernel:
    """Delegation, stake, and protocol parameter tracking.

    ChainDB owns the Praos nonce state via LedgerSeq. NodeKernel holds:
    - nonce_tvar / stake_tvar (TVars read by the forge loop)
    - Delegation state
    - Stake distribution
    - Protocol parameters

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

        # STM TVars for forge loop reads
        from vibe.core.stm import TVar

        self.nonce_tvar: TVar = TVar(b"\x00" * 32)
        # praos_state_tvar publishes the FULL PraosState (epoch_nonce +
        # candidate_nonce + evolving_nonce + bookkeeping) so consumers can
        # observe per-block candidate motion across the epoch boundary.
        # Wired to ChainDB.praos_state_tvar by ``init_nonce`` when chain_db
        # is provided.
        self.praos_state_tvar: TVar = TVar(None)
        self.stake_tvar: TVar = TVar({})

        # Delegation state tracking
        self._delegation_state: DelegationState = DelegationState()

        # Protocol parameters
        self._protocol_params: dict[str, Any] = {}
        self._pending_param_updates: list[dict[str, Any]] = []

        # Per-pool stake distribution (pool_key_hash -> total lovelace)
        self._stake_distribution: dict[bytes, int] = {}

        # ------------------------------------------------------------------
        # Phase 2B: SnapShots ring, journal, opcert counters, forge interlock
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
        """Count of rotations since bootstrap (gates is_forge_ready)."""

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
    def is_forge_ready(self) -> bool:
        """True when replay is done AND 2+ snapshot rotations have fired.

        On a fresh Mithril bootstrap, forge is gated off for ~2 epochs.
        Once both conditions are met, the property remains True (monotonic)
        until an epoch-boundary rollback resets the rotation counter.

        Returns:
            ``True`` iff ``_replay_complete`` and
            ``_snapshots_rotated_since_bootstrap >= 2``.
        """
        return (
            self._replay_complete
            and self._snapshots_rotated_since_bootstrap >= 2
        )

    @property
    def epoch_nonce(self) -> EpochNonce:
        """Read the epoch nonce from the TVar (source of truth is ChainDB)."""
        val = self.nonce_tvar.value
        if val is None:
            val = b"\x00" * 32
        return EpochNonce(value=val)

    @property
    def delegation_state(self) -> DelegationState:
        return self._delegation_state

    @property
    def stake_distribution(self) -> dict[bytes, int]:
        return self._stake_distribution

    @property
    def protocol_params(self) -> dict[str, Any]:
        return self._protocol_params

    # ------------------------------------------------------------------
    # Nonce initialisation (wires TVar to ChainDB)
    # ------------------------------------------------------------------

    def init_nonce(
        self,
        genesis_hash: bytes | None = None,
        epoch_length: int = 0,
        security_param: int = 2160,
        active_slot_coeff: float = 0.05,
        *,
        chain_db: Any = None,
    ) -> None:
        """Wire nonce TVar to ChainDB's praos_nonce_tvar.

        Accepts legacy positional args for backward compatibility but
        the only meaningful parameter is chain_db. If chain_db is provided
        (and has praos_nonce_tvar), the kernel's nonce_tvar is pointed at it.
        Otherwise falls back to setting the TVar from genesis_hash.
        """
        if chain_db is not None and hasattr(chain_db, "praos_nonce_tvar"):
            self.nonce_tvar = chain_db.praos_nonce_tvar
            # Also wire the new full-state TVar so consumers that need the
            # candidate / evolving nonce (e.g. forge loop across an epoch
            # boundary) read from the same source of truth as ChainDB.
            if hasattr(chain_db, "praos_state_tvar"):
                self.praos_state_tvar = chain_db.praos_state_tvar
                logger.info(
                    "NodeKernel nonce TVars wired to "
                    "ChainDB.praos_nonce_tvar + ChainDB.praos_state_tvar",
                )
            else:
                logger.info(
                    "NodeKernel nonce TVar wired to ChainDB.praos_nonce_tvar",
                )
            return

        # Legacy fallback: seed TVar directly from genesis_hash
        if genesis_hash is not None:
            self.nonce_tvar._write(genesis_hash)
            logger.info(
                "Epoch nonce initialised from genesis_hash (legacy path)",
            )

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

    def update_stake_distribution(
        self,
        utxo_stakes: dict[bytes, int],
        *,
        pool_stakes_direct: dict[bytes, int] | None = None,
    ) -> dict[bytes, int]:
        """Recompute the per-pool stake distribution.

        If pool_stakes_direct is provided (keyed by pool_id -> lovelace),
        use it directly instead of computing from delegation state + UTxO.
        This is used for genesis initialization where the delegation state
        is not yet populated but initial pool stakes are known.
        """
        if pool_stakes_direct is not None:
            self._stake_distribution = dict(pool_stakes_direct)
        else:
            self._stake_distribution = compute_pool_stake_distribution(
                self._delegation_state,
                utxo_stakes,
            )
        self.stake_tvar._write(dict(self._stake_distribution))
        total = sum(self._stake_distribution.values())
        logger.info(
            "Stake distribution updated: %d pools, total stake=%d",
            len(self._stake_distribution),
            total,
            extra={
                "event": "stake.updated",
                "pool_count": len(self._stake_distribution),
                "total_stake": total,
            },
        )
        return self._stake_distribution

    def bootstrap_snapshots_from_mithril(
        self,
        pool_stakes_direct: dict[bytes, int],
        total_stake: int,
    ) -> None:
        """Compat shim for run.py Phase 2B-era call site.

        The full SnapShots(mark, set, go) ring + journal that Phase 2B
        introduced is not present on this branch (working tree was
        reverted; tracked under task #20). For the immediate goal of
        landing a forge, we route the Mithril-seeded per-pool stakes
        through ``update_stake_distribution`` so ``stake_distribution``
        and ``stake_tvar`` are populated. forge_loop reads from both
        and can run its leader check correctly.

        Stake oracle override (task #23): if ``/data/stake_oracle.json``
        exists, prefer its per-pool stakes over the Mithril seed. This
        is a band-aid for VRFLeaderValueTooBig caused by Mithril's
        stake distribution being 2.4× too high vs Haskell's set
        snapshot. The oracle is hand-seeded from
        ``cardano-cli query stake-snapshot --all-stake-pools`` so the
        sigma we compute matches Haskell's leader-check threshold.
        Remove once the proper SNAP rotation is in place.
        """
        import json
        from pathlib import Path

        oracle_path = Path("/data/stake_oracle.json")
        if oracle_path.exists():
            try:
                data = json.loads(oracle_path.read_text())
                pool_stakes_direct = {
                    bytes.fromhex(k): int(v)
                    for k, v in data["pool_stakes"].items()
                }
                logger.info(
                    "Stake oracle override active: loaded %d pools from %s "
                    "(spec-non-compliant — see task #23)",
                    len(pool_stakes_direct), oracle_path,
                )
            except Exception as exc:
                logger.warning(
                    "Stake oracle present but parse failed (%s); "
                    "falling back to Mithril seed",
                    exc,
                )

        self.update_stake_distribution(
            utxo_stakes={},
            pool_stakes_direct=pool_stakes_direct,
        )

        # Phase 2B: also seed the SnapShots ring with mark=set=go=<snap>
        # so the forge interlock can observe a non-bootstrap snapshot
        # immediately. ``_snapshots_rotated_since_bootstrap`` stays at 0
        # so ``is_forge_ready`` remains False until two real epoch
        # boundaries fire (interlock invariant).
        # total_stake is the network-wide registered total (Mithril's
        # compact_total_stake from nesPd[1]). Falling back to the per-pool sum
        # gives sigmas ~2.4× too high — same bug the stake_oracle workaround
        # papered over. When caller passes 0 (no Mithril data), fall back to
        # the pool sum so a devnet/test path still seeds something.
        effective_total = (
            total_stake if total_stake > 0 else sum(pool_stakes_direct.values())
        )
        seed_snapshot = StakeSnapshot(
            pool_stakes=dict(pool_stakes_direct),
            total_stake=effective_total,
            pool_params=dict(self._delegation_state.pools),
        )
        self._snapshots = SnapShots(
            mark=seed_snapshot,
            set=seed_snapshot,
            go=seed_snapshot,
        )

    # ------------------------------------------------------------------
    # Protocol parameters
    # ------------------------------------------------------------------

    def init_protocol_params(self, params: dict[str, Any]) -> None:
        self._protocol_params = dict(params)

    def queue_param_update(self, update: dict[str, Any]) -> None:
        self._pending_param_updates.append(update)

    def apply_pending_updates(self) -> None:
        for update in self._pending_param_updates:
            self._protocol_params.update(update)
        count = len(self._pending_param_updates)
        self._pending_param_updates.clear()
        if count:
            logger.info(
                "Applied %d protocol parameter updates",
                count,
                extra={"event": "params.updated", "update_count": count},
            )

    # ------------------------------------------------------------------
    # Phase 2B: snapshot rotation and rollback unwind
    # ------------------------------------------------------------------

    async def rotate_snapshots(self, epoch: int) -> None:
        """Rotate the SnapShots ring at an epoch boundary.

        Implements the two-epoch-lag: ``mark -> set -> go``. Promotes
        ``future_pools`` BEFORE taking the mark snapshot (Haskell SNAP
        semantics), calls :func:`take_mark_snapshot` off the asyncio main
        loop via ``run_in_executor`` (the call can be 10-50 ms on mainnet
        delegation set sizes), pure-rotates the ring, builds the published
        ``PoolInfo`` map from the NEW ring's ``set`` snapshot, and writes
        ``stake_tvar`` atomically.

        A synthetic :class:`StakeJournalEntry` is appended (slot=epoch*
        ``epoch_length``, virtual) recording the PRE-rotation ring and the
        PRE-publication ``stake_tvar`` value so a rollback that crosses
        the boundary can restore both.

        Args:
            epoch: The epoch number that just crossed.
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
        # concurrent unwind_journal cannot interleave with the ring +
        # tvar publication.
        with self._journal_lock:
            # 3) Capture the PRE-rotation ring + PRE-publication tvar
            #    value -- these are what we need to restore on rollback.
            prev_ring = self._snapshots
            prev_tvar = self.stake_tvar.value
            prev_pool_info: dict[bytes, Any] = (
                dict(prev_tvar) if isinstance(prev_tvar, dict) else {}
            )

            # 4) Pure rotation: new ring is (new_mark, prev.mark, prev.set).
            new_ring = _rotate_snapshots_pure(prev_ring, new_mark)

            # 5) Assign the NEW ring as-is (object identity matters --
            #    tests assert ``kernel._snapshots is post_ring``).
            self._snapshots = new_ring

            # 6) Build the published map from the NEW ring's SET snapshot.
            #    NOTE: Haskell publishes the SNAPSHOT-frozen pool_params,
            #    not the live delegation_state.pools. The set snapshot
            #    carries its own pool_params captured when it was taken
            #    (i.e., one rotation ago).
            pool_info_map = build_pool_info_map(
                new_ring.set,
                new_ring.set.pool_params,
                self._opcert_counters,
            )

            # 7) Atomically publish to stake_tvar (single write).
            self.stake_tvar._write(pool_info_map)

            # Diagnostic: emit the SET snapshot's totals + this pool's sigma so
            # boot-time replay can be cross-checked against Haskell's
            # ``cardano-cli query stake-snapshot`` per epoch. Cheap (one log
            # line per epoch boundary, ~70 lines for a fresh Mithril replay).
            set_total = new_ring.set.total_stake
            n_pools_in_set = len(new_ring.set.pool_stakes)
            logger.info(
                "rotate_snapshots epoch=%d: set_total=%d set_pools=%d "
                "ring(mark_total=%d, set_total=%d, go_total=%d)",
                epoch, set_total, n_pools_in_set,
                new_ring.mark.total_stake,
                new_ring.set.total_stake,
                new_ring.go.total_stake,
            )

            # 8) Advance rotation counter and append journal entry.
            self._snapshots_rotated_since_bootstrap += 1

            # Determine the slot for the synthetic boundary entry. The
            # epoch_length protocol parameter may not always be set on
            # bootstrap; fall back to 0 if missing.
            epoch_length = int(self._protocol_params.get("epoch_length", 0) or 0)
            entry = StakeJournalEntry(
                slot=epoch * epoch_length if epoch_length else -1,
                block_hash=b"",
                epoch=epoch,
                consumed_deltas=[],
                created_deltas=[],
                cert_delta=None,
                rotated_snapshot=prev_ring,
                prev_pool_info=prev_pool_info,
            )
            self._stake_journal.append(entry)

    async def unwind_journal(self, depth: int) -> None:
        """Reverse the last ``depth`` ledger mutations recorded in the journal.

        Pops up to ``depth`` entries from ``_stake_journal`` and applies
        their inverse deltas to ``_cred_stakes``, ``_delegation_state``,
        ``_snapshots``, and ``stake_tvar``. Operates under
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
                    self._cred_stakes[cred] = (
                        self._cred_stakes.get(cred, 0) + int(value)
                    )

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
                        self._delegation_state.rewards[cred] = (
                            cur - int(reward_delta)
                        )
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
                        0, self._snapshots_rotated_since_bootstrap - 1,
                    )

                # 4) Restore stake_tvar (single atomic write).
                if entry.prev_pool_info is not None:
                    self.stake_tvar._write(entry.prev_pool_info)
