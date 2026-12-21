"""LedgerSeq tests — anchored PraosState checkpoint sequence.

Covers:
- Empty seq tip is anchor state
- extend changes tip, is pure (doesn't mutate original)
- rollback 1, rollback all, rollback too many (None)
- rollback then extend on different fork -> different nonce
- GC trims beyond max_rollback, preserves rollback within k
- extend across epoch boundary ticks epoch
- rollback across epoch restores epoch
- rollback_to_hash for anchor, for checkpoint, for missing hash
- B-2 Step 5: warm-boot fork rollback recompute with 2k retention
- B-2 Step 5: chaindb WARNING fires when rollback exceeds 2k window

Haskell references:
    Ouroboros.Consensus.Storage.LedgerDB.LedgerSeq
    Test.Ouroboros.Storage.LedgerDB

Antithesis compatibility:
    All tests use deterministic data and can be replayed.
"""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

import pytest

from vibe.cardano.consensus.praos_state import genesis_praos_state
from vibe.cardano.storage.ledger_seq import (
    MIN_RETENTION,
    LedgerSeq,
    compute_retention_window,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

GENESIS_HASH = b"\xaa" * 32
EPOCH_LENGTH = 100
SECURITY_PARAM = 10
ACTIVE_SLOT_COEFF = 0.05


def _anchor() -> tuple:
    """Return (genesis_state, genesis_hash) for tests."""
    state = genesis_praos_state(GENESIS_HASH, EPOCH_LENGTH, SECURITY_PARAM, ACTIVE_SLOT_COEFF)
    return state, GENESIS_HASH


def _block_hash(n: int) -> bytes:
    """Deterministic block hash from integer."""
    return hashlib.blake2b(n.to_bytes(8, "big"), digest_size=32).digest()


def _vrf_output(n: int) -> bytes:
    """Deterministic VRF output from integer.

    The Praos nonce path requires raw 64-byte VRF outputs to match
    Haskell's ``getOutputVRFBytes``; the strict length check in
    ``vrf_nonce_value`` rejects any other size.
    """
    return hashlib.blake2b(b"vrf" + n.to_bytes(8, "big"), digest_size=64).digest()


def _make_seq(max_rollback: int = 5) -> LedgerSeq:
    """Create an empty LedgerSeq with genesis anchor."""
    state, ghash = _anchor()
    return LedgerSeq(anchor_state=state, anchor_hash=ghash, max_rollback=max_rollback)


def _extend_n(seq: LedgerSeq, start_slot: int, count: int) -> LedgerSeq:
    """Extend seq with `count` blocks starting at `start_slot`."""
    for i in range(count):
        slot = start_slot + i
        bh = _block_hash(slot)
        prev = seq.tip_hash()
        vrf = _vrf_output(slot)
        seq = seq.extend(slot=slot, block_hash=bh, prev_hash=prev, vrf_output=vrf)
    return seq


# ---------------------------------------------------------------------------
# Tests: basic properties
# ---------------------------------------------------------------------------


class TestEmpty:
    def test_tip_is_anchor_state(self):
        state, ghash = _anchor()
        seq = LedgerSeq(anchor_state=state, anchor_hash=ghash, max_rollback=5)
        assert seq.tip_state() is state
        assert seq.tip_hash() == ghash

    def test_length_is_zero(self):
        seq = _make_seq()
        assert seq.length() == 0


class TestExtend:
    def test_extend_changes_tip(self):
        seq = _make_seq()
        bh = _block_hash(1)
        new_seq = seq.extend(
            slot=1, block_hash=bh, prev_hash=seq.tip_hash(), vrf_output=_vrf_output(1)
        )
        assert new_seq.tip_hash() == bh
        assert new_seq.length() == 1

    def test_extend_is_pure(self):
        """Original seq is not mutated by extend."""
        seq = _make_seq()
        original_tip = seq.tip_hash()
        _ = seq.extend(
            slot=1, block_hash=_block_hash(1), prev_hash=seq.tip_hash(), vrf_output=_vrf_output(1)
        )
        assert seq.tip_hash() == original_tip
        assert seq.length() == 0

    def test_extend_updates_praos_state(self):
        """After extend, the tip state should differ from anchor."""
        state, _ = _anchor()
        seq = _make_seq()
        new_seq = seq.extend(
            slot=1, block_hash=_block_hash(1), prev_hash=seq.tip_hash(), vrf_output=_vrf_output(1)
        )
        assert new_seq.tip_state() != state


# ---------------------------------------------------------------------------
# Tests: rollback
# ---------------------------------------------------------------------------


class TestRollback:
    def test_rollback_one(self):
        seq = _extend_n(_make_seq(), 1, 3)
        assert seq.length() == 3
        rolled = seq.rollback(1)
        assert rolled is not None
        assert rolled.length() == 2

    def test_rollback_all(self):
        seq = _extend_n(_make_seq(), 1, 3)
        rolled = seq.rollback(3)
        assert rolled is not None
        assert rolled.length() == 0
        # Tip should be anchor
        state, ghash = _anchor()
        assert rolled.tip_hash() == ghash

    def test_rollback_too_many_returns_none(self):
        seq = _extend_n(_make_seq(), 1, 3)
        assert seq.rollback(4) is None

    def test_rollback_zero(self):
        seq = _extend_n(_make_seq(), 1, 3)
        rolled = seq.rollback(0)
        assert rolled is not None
        assert rolled.length() == 3
        assert rolled.tip_hash() == seq.tip_hash()

    def test_rollback_restores_state(self):
        """Rolling back should restore the nonce state to that checkpoint."""
        seq = _extend_n(_make_seq(), 1, 3)
        after_2 = _extend_n(_make_seq(), 1, 2)
        rolled = seq.rollback(1)
        assert rolled is not None
        assert rolled.tip_state() == after_2.tip_state()


class TestRollbackThenExtendFork:
    def test_fork_produces_different_nonce(self):
        """Rollback then extend with different VRF -> different nonce."""
        seq = _extend_n(_make_seq(), 1, 3)
        rolled = seq.rollback(1)
        assert rolled is not None

        # Extend on a fork with a different VRF output
        fork_vrf = _vrf_output(999)
        fork_hash = _block_hash(999)
        forked = rolled.extend(
            slot=3, block_hash=fork_hash, prev_hash=rolled.tip_hash(), vrf_output=fork_vrf
        )

        # The nonce state should differ from the original chain
        assert forked.tip_state().evolving_nonce != seq.tip_state().evolving_nonce


# ---------------------------------------------------------------------------
# Tests: GC
# ---------------------------------------------------------------------------


class TestGC:
    def test_gc_trims_beyond_max_rollback(self):
        seq = _make_seq(max_rollback=3)
        seq = _extend_n(seq, 1, 6)
        # After 6 extends with max_rollback=3, length should be 3
        assert seq.length() == 3

    def test_gc_preserves_rollback_within_k(self):
        seq = _make_seq(max_rollback=3)
        seq = _extend_n(seq, 1, 6)
        # Can still rollback up to 3
        rolled = seq.rollback(3)
        assert rolled is not None
        assert rolled.length() == 0

    def test_gc_advances_anchor(self):
        """After GC, the anchor should have advanced from genesis."""
        state, ghash = _anchor()
        seq = _make_seq(max_rollback=2)
        seq = _extend_n(seq, 1, 5)
        # Anchor should no longer be genesis
        assert seq.tip_hash() != ghash
        # Rolling back max should give non-genesis anchor
        rolled = seq.rollback(2)
        assert rolled is not None
        assert rolled.tip_hash() != ghash


# ---------------------------------------------------------------------------
# Tests: epoch boundary
# ---------------------------------------------------------------------------


class TestEpochBoundary:
    def test_extend_across_epoch_ticks(self):
        """Extending into a new epoch should tick the epoch."""
        seq = _make_seq()
        # Fill epoch 0 with a block near the end
        seq = seq.extend(
            slot=99,
            block_hash=_block_hash(99),
            prev_hash=seq.tip_hash(),
            vrf_output=_vrf_output(99),
        )
        assert seq.tip_state().current_epoch == 0

        # Block in epoch 1
        seq = seq.extend(
            slot=100,
            block_hash=_block_hash(100),
            prev_hash=seq.tip_hash(),
            vrf_output=_vrf_output(100),
        )
        assert seq.tip_state().current_epoch == 1

    def test_rollback_across_epoch_restores_epoch(self):
        """Rolling back across an epoch boundary restores the previous epoch."""
        seq = _make_seq()
        seq = seq.extend(
            slot=99,
            block_hash=_block_hash(99),
            prev_hash=seq.tip_hash(),
            vrf_output=_vrf_output(99),
        )
        seq = seq.extend(
            slot=100,
            block_hash=_block_hash(100),
            prev_hash=seq.tip_hash(),
            vrf_output=_vrf_output(100),
        )
        assert seq.tip_state().current_epoch == 1

        rolled = seq.rollback(1)
        assert rolled is not None
        assert rolled.tip_state().current_epoch == 0


# ---------------------------------------------------------------------------
# Tests: rollback_to_hash
# ---------------------------------------------------------------------------


class TestRollbackToHash:
    def test_rollback_to_anchor_hash(self):
        _, ghash = _anchor()
        seq = _extend_n(_make_seq(), 1, 3)
        rolled = seq.rollback_to_hash(ghash)
        assert rolled is not None
        assert rolled.length() == 0
        assert rolled.tip_hash() == ghash

    def test_rollback_to_checkpoint_hash(self):
        seq = _make_seq()
        # Extend 3 blocks
        hashes = []
        for i in range(1, 4):
            bh = _block_hash(i)
            hashes.append(bh)
            seq = seq.extend(
                slot=i, block_hash=bh, prev_hash=seq.tip_hash(), vrf_output=_vrf_output(i)
            )

        # Rollback to 2nd block
        rolled = seq.rollback_to_hash(hashes[1])
        assert rolled is not None
        assert rolled.length() == 2
        assert rolled.tip_hash() == hashes[1]

    def test_rollback_to_missing_hash_returns_none(self):
        seq = _extend_n(_make_seq(), 1, 3)
        assert seq.rollback_to_hash(b"\xff" * 32) is None


# ---------------------------------------------------------------------------
# Tests: find_hash
# ---------------------------------------------------------------------------


class TestFindHash:
    def test_find_existing(self):
        seq = _make_seq()
        hashes = []
        for i in range(1, 4):
            bh = _block_hash(i)
            hashes.append(bh)
            seq = seq.extend(
                slot=i, block_hash=bh, prev_hash=seq.tip_hash(), vrf_output=_vrf_output(i)
            )

        assert seq.find_hash(hashes[0]) == 0
        assert seq.find_hash(hashes[1]) == 1
        assert seq.find_hash(hashes[2]) == 2

    def test_find_missing(self):
        seq = _extend_n(_make_seq(), 1, 3)
        assert seq.find_hash(b"\xff" * 32) is None

    def test_find_anchor_hash_not_in_checkpoints(self):
        """Anchor hash is not a checkpoint, so find_hash should not find it."""
        _, ghash = _anchor()
        seq = _extend_n(_make_seq(), 1, 2)
        assert seq.find_hash(ghash) is None


# ---------------------------------------------------------------------------
# B-2 Step 5: retention-window policy
# ---------------------------------------------------------------------------


class TestRetentionWindow:
    """``compute_retention_window`` enforces the ``2*k`` + MIN_RETENTION rule."""

    def test_preview_k_yields_2k(self):
        """Preview k=432 -> retention=864 (above the 50-block hard floor)."""
        assert compute_retention_window(432) == 864

    def test_mainnet_k_yields_2k(self):
        """Mainnet k=2160 -> retention=4320."""
        assert compute_retention_window(2160) == 4320

    def test_tiny_k_clamped_to_hard_floor(self):
        """Tiny k (testnet/devnet) clamps to MIN_RETENTION=50."""
        assert compute_retention_window(2) == MIN_RETENTION
        assert compute_retention_window(10) == MIN_RETENTION
        assert compute_retention_window(24) == MIN_RETENTION  # 2*24=48 < 50

    def test_floor_threshold_is_exact(self):
        """At k=25 (2*k=50) the floor is reached exactly."""
        assert compute_retention_window(25) == 50
        assert compute_retention_window(26) == 52


# ---------------------------------------------------------------------------
# B-2 Step 5: warm-boot fork rollback recompute
# ---------------------------------------------------------------------------


class TestWarmBootForkRecompute:
    """Verify that 2k retention enables nonce recompute after a fork that
    intersects deep into the volatile history — the exact failure mode that
    motivated B-2 Step 5.

    Scenario:
        1. Cold start with ``compute_retention_window(k)`` checkpoints.
        2. Extend with N > 2k blocks (the GC must run).
        3. Find a hash from somewhere in the middle of the retained window.
        4. ``rollback_to_hash`` returns a valid LedgerSeq (recompute is
           feasible) and the post-rollback tip state matches the canonical
           tick_praos_state path.
    """

    def test_warm_boot_fork_rollback_recompute(self):
        """N=900 blocks with k=432 (preview): fork at slot inside 2k window."""
        k = 432
        retention = compute_retention_window(k)
        assert retention == 864  # sanity — exactly 2k for preview

        state, ghash = _anchor()
        seq = LedgerSeq(anchor_state=state, anchor_hash=ghash, max_rollback=retention)

        # Extend with 900 blocks (just over 2k=864). The first 36 will be
        # GC'd into the anchor; the remaining 864 must stay retained.
        hashes: list[bytes] = []
        for i in range(900):
            slot = i + 1
            bh = _block_hash(slot)
            hashes.append(bh)
            seq = seq.extend(
                slot=slot,
                block_hash=bh,
                prev_hash=seq.tip_hash(),
                vrf_output=_vrf_output(slot),
            )

        # GC bound: at most `retention` checkpoints retained.
        assert seq.length() == retention, (
            f"Expected exactly {retention} checkpoints after 900 extends, got {seq.length()}"
        )

        # The first 900 - 864 = 36 hashes were absorbed into the anchor.
        # Any hash at index >= 36 must still be a checkpoint.
        gced_count = 900 - retention
        assert gced_count == 36

        # Pick a fork point well inside the retained window — block index 500
        # corresponds to slot 501 and is far from both boundaries.
        fork_point_idx = 500
        fork_hash = hashes[fork_point_idx]
        assert seq.find_hash(fork_hash) is not None, (
            "Fork point should still be in the retained checkpoint window"
        )

        # Rollback recompute: the rolled seq must have its tip at fork_hash
        # and the checkpoint count must equal the number of retained
        # checkpoints up to and including the fork point.
        rolled = seq.rollback_to_hash(fork_hash)
        assert rolled is not None, "rollback_to_hash must succeed for a hash inside the 2k window"
        assert rolled.tip_hash() == fork_hash

        # The number of checkpoints in the rolled seq equals
        # (fork_point_idx + 1) - gced_count: indices 36..500 inclusive.
        expected_len = fork_point_idx + 1 - gced_count
        assert rolled.length() == expected_len, (
            f"Expected {expected_len} checkpoints after rollback, got {rolled.length()}"
        )

        # Recompute: extending the rolled seq with a NEW fork block must
        # succeed (proving tick/reupdate_praos_state runs on a valid base).
        new_fork_slot = fork_point_idx + 2  # +1 because slot=i+1, then +1 more
        new_fork_vrf = _vrf_output(99999)
        new_fork_hash = _block_hash(99999)
        forked = rolled.extend(
            slot=new_fork_slot,
            block_hash=new_fork_hash,
            prev_hash=rolled.tip_hash(),
            vrf_output=new_fork_vrf,
        )
        assert forked.tip_hash() == new_fork_hash
        # The new chain's evolving nonce must differ from the original chain's,
        # confirming that the recompute actually mixed in the new VRF output.
        original_tip_evolving = seq.tip_state().evolving_nonce
        new_tip_evolving = forked.tip_state().evolving_nonce
        assert new_tip_evolving != original_tip_evolving, (
            "Forked nonce should differ from the pre-rollback chain"
        )


# ---------------------------------------------------------------------------
# B-2 Step 5: WARNING fires when rollback exceeds the retained window
# ---------------------------------------------------------------------------


class TestRollbackOverflowWarning:
    """Verify that ChainDB emits a structured WARNING (``LedgerSeq.RollbackOverflow``)
    when a fork-switch rollback lands on an intersection that has aged out of
    the retained checkpoint window.

    This is the diagnostic that future operators will see if a fork ever
    exceeds 2k — without code changes, the incident is captured in logs.
    """

    @pytest.mark.asyncio
    async def test_rollback_beyond_2k_logs_warning(
        self,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Local imports keep the top-of-file lightweight for the pure
        # LedgerSeq tests above and only pull ChainDB in for this scenario.
        from vibe.cardano.storage.chaindb import ChainDB
        from vibe.cardano.storage.immutable import ImmutableDB
        from vibe.cardano.storage.ledger import LedgerDB
        from vibe.cardano.storage.volatile import VolatileDB

        def _bh(n: int) -> bytes:
            return n.to_bytes(32, "big")

        def _cbor(n: int) -> bytes:
            return (n.to_bytes(4, "big") * 16)[:64]

        def _vrf(n: int) -> bytes:
            return n.to_bytes(8, "big") * 8

        genesis = hashlib.blake2b(b"overflow-test-genesis", digest_size=32).digest()

        k = 100
        immutable = ImmutableDB(base_dir=tmp_path / "immutable", epoch_size=100)
        volatile = VolatileDB(db_dir=None)
        ledger = LedgerDB(k=k)
        db = ChainDB(
            immutable_db=immutable,
            volatile_db=volatile,
            ledger_db=ledger,
            k=k,
        )
        db.init_praos_state(
            genesis_hash=genesis,
            epoch_length=10_000,  # large to avoid epoch transitions
            security_param=k,
            active_slot_coeff=0.05,
        )
        db.start_chain_sel_runner()
        try:
            # Build main chain: 3 blocks from genesis. The middle block (1)
            # is going to be our fork-point intersection — it is a real chain
            # fragment entry, so _compute_chain_diff will recognise it.
            prev = genesis
            for i in range(1, 4):
                db.add_block(
                    slot=i,
                    block_hash=_bh(i),
                    predecessor_hash=prev,
                    block_number=i,
                    cbor_bytes=_cbor(i),
                    vrf_output=_vrf(i),
                )
                prev = _bh(i)

            # Simulate the warm-boot fork-overflow condition by collapsing
            # the LedgerSeq into a checkpoint-less, anchor-only state whose
            # anchor hash is the *tip* of the main chain. A fork switch then
            # references an intersection (one of the earlier chain blocks)
            # that the LedgerSeq cannot find — exactly the scenario the
            # WARNING was added for.
            from vibe.cardano.storage.ledger_seq import LedgerSeq as _LS

            tip_state = db._ledger_seq.tip_state()
            tip_hash = db._ledger_seq.tip_hash()
            db._ledger_seq = _LS(
                anchor_state=tip_state,
                anchor_hash=tip_hash,
                # Use the same retention the production code chose.
                max_rollback=compute_retention_window(k),
                checkpoints=[],
            )
            assert db._ledger_seq.length() == 0

            # Trigger a fork switch by adding a longer competing chain
            # rooted at main-chain block #1 (an in-fragment ancestor).
            # ``_compute_chain_diff`` will return intersection=_bh(1),
            # rollback_depth=2 — but the LedgerSeq has been collapsed, so
            # rollback_to_hash(_bh(1)) returns None and the WARNING fires.
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="vibe.cardano.storage.chaindb"):
                db.add_block(
                    slot=10,
                    block_hash=_bh(102),
                    predecessor_hash=_bh(1),
                    block_number=2,
                    cbor_bytes=_cbor(102),
                    vrf_output=_vrf(102),
                )
                db.add_block(
                    slot=11,
                    block_hash=_bh(103),
                    predecessor_hash=_bh(102),
                    block_number=3,
                    cbor_bytes=_cbor(103),
                    vrf_output=_vrf(103),
                )
                db.add_block(
                    slot=12,
                    block_hash=_bh(104),
                    predecessor_hash=_bh(103),
                    block_number=4,
                    cbor_bytes=_cbor(104),
                    vrf_output=_vrf(104),
                )

            # The structured WARNING must have fired with the expected
            # metadata fields: rollback_depth, seq_len, retention, k.
            warn_records = [
                r
                for r in caplog.records
                if r.levelno == logging.WARNING and "LedgerSeq.RollbackOverflow" in r.getMessage()
            ]
            assert warn_records, (
                "Expected a `LedgerSeq.RollbackOverflow` WARNING to be "
                "emitted when rollback intersects outside the retained window; "
                f"captured records: {[(r.levelname, r.getMessage()) for r in caplog.records]}"
            )
            msg = warn_records[0].getMessage()
            assert "rollback_depth=" in msg
            assert "seq_len=0" in msg
            assert f"retention={compute_retention_window(k)}" in msg
            assert f"k={k}" in msg
        finally:
            db.stop_chain_sel_runner()
