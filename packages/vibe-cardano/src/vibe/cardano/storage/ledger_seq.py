"""Anchored PraosState checkpoint sequence — the nonce-tracking LedgerDB.

This is the Python equivalent of Haskell's ``LedgerSeq`` / ``AnchoredSeq``
from ``Ouroboros.Consensus.Storage.LedgerDB``.  It maintains an ordered
sequence of per-block ``PraosState`` snapshots with:

- **O(1) rollback** — drop the N newest checkpoints
- **O(1) extend** — append a new checkpoint (with automatic epoch tick)
- **GC** — trim checkpoints beyond ``max_rollback``, advancing the anchor
- **Hash-based lookup** — ``rollback_to_hash`` for chain selection

The sequence is *anchored*: there is always a base state (the anchor) that
represents the oldest retained state.  Checkpoints are stored oldest-first
in a plain list.  The data structure is immutable — all operations return
new ``LedgerSeq`` instances.

Haskell references:
    Ouroboros.Consensus.Storage.LedgerDB.LedgerSeq
    Ouroboros.Consensus.Ledger.Abstract (AnchoredSeq)
    Ouroboros.Consensus.Protocol.Praos (tickChainDepState, reupdateChainDepState)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from vibe.cardano.consensus.praos_state import (
    PraosState,
    reupdate_praos_state,
    tick_praos_state,
)

__all__ = ["LedgerSeq", "MIN_RETENTION", "compute_retention_window"]

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Retention policy
# ---------------------------------------------------------------------------
#
# B-2 STEP 5: warm-boot fork recovery requires more checkpoints than ``k``.
#
# Background: ChainDB's prior behaviour was to anchor LedgerSeq with
# ``max_rollback = k`` and to clear all checkpoints on warm boot. When a peer
# advertised a fork whose intersection lay more than zero (and up to ``k``)
# blocks behind the current tip, ``rollback_to_hash`` returned ``None`` and
# the node logged ``"no checkpoint at intersection ... nonce CANNOT be
# recomputed without a Mithril re-sync."``
#
# Fix: retain ``2 * k`` checkpoints so the post-boot rollback window can
# absorb a typical fork (≤ k) plus the volatile fragment we have already
# extended past it. The hard floor (``MIN_RETENTION``) prevents tiny test
# values of ``k`` from yielding a degenerate retention window.
#
# Where ``k`` lives: ``ChainDB.__init__`` receives ``k`` from
# ``run.py`` (which reads ``securityParam`` from the Shelley genesis JSON).
# We deliberately compute the retention window at the ChainDB layer rather
# than baking ``2 * k`` into ``LedgerSeq``; the sequence does not need to
# know what ``k`` means, only how many checkpoints to keep.
MIN_RETENTION: int = 50


def compute_retention_window(security_param: int) -> int:
    """Return the LedgerSeq retention window for a given ``k``.

    Used by ``ChainDB.init_praos_state`` to size the checkpoint buffer
    so that rollback recompute can cover any fork up to ``k`` blocks
    even after a warm boot has cleared the volatile fragment.

    Args:
        security_param: Cardano security parameter ``k`` (typically 432
            on preview/preprod, 2160 on mainnet).

    Returns:
        ``max(2 * k, MIN_RETENTION)`` — never below ``MIN_RETENTION``
        to keep test/devnet topologies (small ``k``) behaved.
    """
    return max(2 * security_param, MIN_RETENTION)


# ---------------------------------------------------------------------------
# Internal checkpoint
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Checkpoint:
    """A single checkpoint: block hash + the PraosState after that block."""

    block_hash: bytes
    state: PraosState


# ---------------------------------------------------------------------------
# LedgerSeq
# ---------------------------------------------------------------------------


class LedgerSeq:
    """Anchored sequence of PraosState checkpoints.

    Immutable — all mutating operations return a new instance.

    Args:
        anchor_state: The PraosState at the anchor point.
        anchor_hash: The block hash at the anchor point.
        max_rollback: Maximum number of checkpoints to retain. Callers in
            production should size this via ``compute_retention_window(k)``
            so that rollback recompute covers any fork up to ``k`` blocks
            (B-2 Step 5). Tests may pass small values directly.
        checkpoints: Optional pre-existing list of checkpoints (oldest-first).
    """

    __slots__ = ("_anchor_state", "_anchor_hash", "_max_rollback", "_checkpoints")

    def __init__(
        self,
        anchor_state: PraosState,
        anchor_hash: bytes,
        max_rollback: int,
        checkpoints: list[_Checkpoint] | None = None,
    ) -> None:
        self._anchor_state = anchor_state
        self._anchor_hash = anchor_hash
        self._max_rollback = max_rollback
        self._checkpoints: list[_Checkpoint] = list(checkpoints) if checkpoints else []

    # -- Queries -----------------------------------------------------------

    def tip_state(self) -> PraosState:
        """State at current tip (last checkpoint or anchor)."""
        if self._checkpoints:
            return self._checkpoints[-1].state
        return self._anchor_state

    def tip_hash(self) -> bytes:
        """Hash at current tip (last checkpoint or anchor)."""
        if self._checkpoints:
            return self._checkpoints[-1].block_hash
        return self._anchor_hash

    def length(self) -> int:
        """Number of checkpoints (not counting anchor)."""
        return len(self._checkpoints)

    @property
    def retention_window(self) -> int:
        """Retention window (max checkpoints kept before GC trims oldest)."""
        return self._max_rollback

    def find_hash(self, block_hash: bytes) -> int | None:
        """Index of hash in checkpoints, or None if not found.

        Note: the anchor hash is NOT searched — only checkpoints.
        """
        for i, cp in enumerate(self._checkpoints):
            if cp.block_hash == block_hash:
                return i
        return None

    # -- Extend ------------------------------------------------------------

    def extend(
        self,
        slot: int,
        block_hash: bytes,
        prev_hash: bytes,
        vrf_output: bytes,
    ) -> LedgerSeq:
        """Append a block, returning a new LedgerSeq.

        Handles epoch boundary ticks automatically: if the slot falls in a
        new epoch (``slot // epoch_length > state.current_epoch``), calls
        ``tick_praos_state`` before ``reupdate_praos_state``.

        After appending, GC trims if length exceeds ``max_rollback``.
        """
        current = self.tip_state()

        # Epoch boundary tick — fires AT MOST ONCE per extend(), matching
        # Haskell's ``tickChainDepState`` semantics exactly.
        #
        # Haskell ref: ``tickChainDepState`` in
        #   ``Ouroboros.Consensus.Protocol.Praos`` evaluates ``isNewEpoch``
        #   ONCE against the slot. If True, it performs a SINGLE rotation
        #   regardless of how many epoch boundaries the slot crosses; if
        #   False, the state is returned unchanged.
        #
        # Earlier versions of this loop iterated ``for intermediate_epoch in
        # range(old_epoch + 1, new_epoch + 1)`` — but that path collapses to
        # a fixed point after the first iteration because ``tick_praos_state``
        # only updates ``epoch_nonce`` and ``last_epoch_block_nonce``, while
        # ``candidate_nonce`` / ``lab_nonce`` / ``evolving_nonce`` are only
        # rotated by ``reupdate_praos_state``. With no blocks between epochs,
        # iterating produces N-1 colliding nonces (see
        # tests/consensus/test_praos_long_walk.py for the reproduction).
        #
        # The correct semantics is a SINGLE tick to ``new_epoch`` — i.e. the
        # Haskell behavior — which performs exactly one rotation no matter
        # how many empty epochs are bridged.
        new_epoch = slot // current.epoch_length
        if new_epoch > current.current_epoch:
            logger.info(
                "Epoch %d->%d cand=%s lab=%s lastEpochBlk=%s ev=%s",
                current.current_epoch,
                new_epoch,
                current.candidate_nonce.hex(),
                current.lab_nonce.hex(),
                current.last_epoch_block_nonce.hex(),
                current.evolving_nonce.hex(),
            )
            current = tick_praos_state(current, new_epoch)
            logger.info(
                "Epoch tick result epoch=%d nonce=%s",
                current.current_epoch,
                current.epoch_nonce.hex(),
            )

        # Per-block nonce update
        new_state = reupdate_praos_state(current, slot, block_hash, prev_hash, vrf_output)

        # Build new checkpoint list
        new_cps = list(self._checkpoints)
        new_cps.append(_Checkpoint(block_hash=block_hash, state=new_state))

        # GC: trim oldest if beyond the retention window.
        # ``max_rollback`` is the retention window — callers should size it
        # via ``compute_retention_window(k)`` so the buffer holds ``2 * k``
        # checkpoints (B-2 Step 5).
        anchor_state = self._anchor_state
        anchor_hash = self._anchor_hash

        while len(new_cps) > self._max_rollback:
            trimmed = new_cps.pop(0)
            anchor_state = trimmed.state
            anchor_hash = trimmed.block_hash

        return LedgerSeq(
            anchor_state=anchor_state,
            anchor_hash=anchor_hash,
            max_rollback=self._max_rollback,
            checkpoints=new_cps,
        )

    # -- Rollback ----------------------------------------------------------

    def rollback(self, n: int) -> LedgerSeq | None:
        """Drop n newest checkpoints.

        Returns None if n > length.  rollback(0) returns a copy.
        """
        if n > len(self._checkpoints):
            return None

        new_cps = (
            self._checkpoints[: len(self._checkpoints) - n] if n > 0 else list(self._checkpoints)
        )

        return LedgerSeq(
            anchor_state=self._anchor_state,
            anchor_hash=self._anchor_hash,
            max_rollback=self._max_rollback,
            checkpoints=new_cps,
        )

    def rollback_to_hash(self, block_hash: bytes) -> LedgerSeq | None:
        """Rollback to the checkpoint with the given hash.

        If ``block_hash`` is the anchor hash, returns an empty seq.
        Returns None if the hash is not found in checkpoints or anchor.
        """
        if block_hash == self._anchor_hash:
            return LedgerSeq(
                anchor_state=self._anchor_state,
                anchor_hash=self._anchor_hash,
                max_rollback=self._max_rollback,
            )

        idx = self.find_hash(block_hash)
        if idx is None:
            return None

        # Keep checkpoints up to and including idx
        new_cps = self._checkpoints[: idx + 1]
        return LedgerSeq(
            anchor_state=self._anchor_state,
            anchor_hash=self._anchor_hash,
            max_rollback=self._max_rollback,
            checkpoints=new_cps,
        )
