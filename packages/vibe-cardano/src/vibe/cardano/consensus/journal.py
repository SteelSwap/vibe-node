"""Bounded stake journal for ledger state rollback (VNODE-416 Phase 2B).

The :class:`StakeJournalEntry` records every per-block ledger mutation
(UTxO deltas, cert changes, snapshot rotations) so that ChainDB rollbacks
can unwind state in-place without recomputation or replay.

This module is **pure**: no I/O, no logger calls. The NodeKernel
orchestrator (``kernel.unwind_journal``) is what reads and applies the
inverse logic.

Rollback journal invariant
--------------------------
For any sequence of ``StakeJournalEntry`` values appended in slot order::

    apply_forward(s0, [e1, e2, ..., eN]) == sN
    apply_inverse(sN, reversed([e1, ..., eN])) == s0

That is, walking the journal forward from a snapshot reproduces the
state at the journal head, and unwinding the journal backwards from any
state restores the snapshot that preceded it.

The kernel maintains a ``deque(maxlen=2160)`` (security parameter k for
Cardano mainnet) — anything older than k blocks is permanently committed
and cannot be rolled back.

Spec ref:
    Shelley formal spec, Section 9 (UTXO), Section 8 (Delegation),
    Section 11 (SNAP rule) — together define the state transitions
    that must be reversible.
"""

from __future__ import annotations

from typing import NamedTuple

from vibe.cardano.consensus.snap import SnapShots
from vibe.cardano.ledger.core.state.pool_distr import PoolDistr
from vibe.cardano.ledger.delegation import DelegationStateDelta

__all__ = ["StakeJournalEntry"]


class StakeJournalEntry(NamedTuple):
    """One block's ledger mutations: UTxO, certs, and snapshot state.

    Appended to ``NodeKernel._stake_journal`` (bounded deque, maxlen=2160)
    on every accepted block AFTER replay completes. Used by
    ``unwind_journal`` to reverse state on ChainDB rollbacks.

    Attributes:
        slot: Block slot number (or ``-1`` for synthetic epoch-boundary
            entries written by ``rotate_snapshots``).
        block_hash: 32-byte block hash (or ``b''`` if unknown / synthetic).
        epoch: Epoch number of this block.
        consumed_deltas: ``[(cred_hash, lovelace), ...]`` UTxOs removed.
        created_deltas: ``[(cred_hash, lovelace), ...]`` UTxOs added.
        cert_delta: :class:`DelegationStateDelta` capturing stake/pool cert
            changes, or ``None`` if no delegation certs in this block.
        rotated_snapshot: ``SnapShots`` ring BEFORE the rotation that fired
            at this block's epoch boundary (set by ``rotate_snapshots`` via
            ``apply_adopted_block``, ``None`` otherwise).
        prev_pool_distrs: The kernel's per-epoch ``PoolDistr`` map (the
            ledger view's stake for the epochs after the held
            ``NewEpochState``) BEFORE the rotation added the next epoch's
            (same entry as ``rotated_snapshot`` if set, ``None``
            otherwise). Restored on rollback.
    """

    slot: int
    block_hash: bytes
    epoch: int
    consumed_deltas: list[tuple[bytes | None, int]]
    created_deltas: list[tuple[bytes | None, int]]
    cert_delta: DelegationStateDelta | None = None
    rotated_snapshot: SnapShots | None = None
    prev_pool_distrs: dict[int, PoolDistr] | None = None
