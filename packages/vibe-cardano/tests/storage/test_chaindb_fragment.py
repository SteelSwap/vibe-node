"""Tests for ChainDB chain fragment and ChainSelectionResult.

Blocks are synthetic Conway disk blocks (:mod:`vibe.cardano.testing.chain_blocks`)
in the Haskell-format VolatileDB, in memory.
"""

from __future__ import annotations

import pytest

from vibe.cardano.storage.chaindb import ChainDB
from vibe.cardano.storage.immutable import ImmutableDB
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import ZERO_HASH, add, open_volatile_db, synth_block


@pytest.fixture
def chain_db(tmp_path):
    """Create a ChainDB with in-memory volatile and minimal immutable/ledger."""
    vol = open_volatile_db()  # in-memory
    imm = ImmutableDB(base_dir=tmp_path / "immutable")
    led = LedgerDB()
    db = ChainDB(imm, vol, led, k=10)
    db.start_chain_sel_runner()
    yield db
    db.stop_chain_sel_runner()


class TestChainFragment:
    """Test that add_block maintains the chain fragment correctly."""

    def test_first_block_creates_fragment(self, chain_db):
        b1 = synth_block(1, 1, ZERO_HASH)
        result = add(chain_db, b1)
        assert result.adopted is True
        frag = chain_db.get_current_chain()
        assert len(frag) == 1
        assert frag[0].block_hash == b1.hash

    def test_extending_chain_appends_to_fragment(self, chain_db):
        b1 = synth_block(1, 1, ZERO_HASH)
        b2 = synth_block(2, 2, b1.hash)
        add(chain_db, b1)
        result = add(chain_db, b2)
        assert result.adopted is True
        assert result.rollback_depth == 0
        frag = chain_db.get_current_chain()
        assert len(frag) == 2
        assert frag[0].block_hash == b1.hash
        assert frag[1].block_hash == b2.hash

    def test_worse_block_not_adopted(self, chain_db):
        b1 = synth_block(1, 1, ZERO_HASH)
        b2 = synth_block(2, 2, b1.hash, vrf_output=b"\x01" * 64)
        add(chain_db, b1)
        add(chain_db, b2)
        # Block at same height with a higher VRF output — not adopted
        b99 = synth_block(3, 2, b1.hash, vrf_output=b"\x02" * 64)
        result = add(chain_db, b99)
        assert result.adopted is False

    def test_fragment_trimmed_to_k(self, chain_db):
        # k=10, add 15 blocks
        prev = ZERO_HASH
        for i in range(1, 16):
            b = synth_block(i, i, prev)
            add(chain_db, b)
            prev = b.hash
        frag = chain_db.get_current_chain()
        assert len(frag) <= 10


class TestChainSelectionResult:
    """Test ChainSelectionResult fields for different scenarios."""

    def test_fork_switch_result(self, chain_db):
        # Build chain: 0 → 1 → 2
        b1 = synth_block(1, 1, ZERO_HASH)
        b2 = synth_block(2, 2, b1.hash)
        add(chain_db, b1)
        add(chain_db, b2)
        # Fork: 0 → 1 → 3 (block_number=3, better than 2)
        b3 = synth_block(3, 3, b1.hash)
        result = add(chain_db, b3)
        assert result.adopted is True
        assert result.rollback_depth == 1
        assert b2.hash in result.removed_hashes
        assert result.intersection_hash == b1.hash

    def test_fragment_correct_after_fork_switch(self, chain_db):
        b1 = synth_block(1, 1, ZERO_HASH)
        b2 = synth_block(2, 2, b1.hash)
        b3 = synth_block(3, 3, b1.hash)
        for b in (b1, b2, b3):
            add(chain_db, b)
        frag = chain_db.get_current_chain()
        hashes = [e.block_hash for e in frag]
        assert b1.hash in hashes
        assert b3.hash in hashes
        assert b2.hash not in hashes  # orphaned

    def test_below_immutable_tip_not_adopted(self, chain_db):
        """Block below immutable tip should be ignored."""
        # Manually set immutable tip
        chain_db._immutable_tip_block_number = 5
        result = add(chain_db, synth_block(3, 3, (2).to_bytes(32, "big")))
        assert result.adopted is False
