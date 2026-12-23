"""Tests for ChainDB out-of-order block arrival (multi-peer support).

Blocks are synthetic Conway disk blocks (:mod:`vibe.cardano.testing.chain_blocks`),
built in chain order and then added in the order a test needs.
"""

from __future__ import annotations

from vibe.cardano.storage.chaindb import ChainDB
from vibe.cardano.storage.immutable import ImmutableDB
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import add, open_volatile_db, synth_block, synth_chain


def _make_chaindb(tmp_path, k: int = 10) -> ChainDB:
    """Create a ChainDB with disk-backed stores (matches existing test pattern)."""
    imm = ImmutableDB(base_dir=tmp_path / "immutable", epoch_size=1000)
    vol = open_volatile_db(tmp_path / "volatile")
    led = LedgerDB(k=k, snapshot_dir=tmp_path / "ledger")
    return ChainDB(immutable_db=imm, volatile_db=vol, ledger_db=led, k=k)


class TestOutOfOrderArrival:
    """Verify ChainDB handles blocks arriving out of chain order."""

    def test_successor_arrives_before_predecessor(self, tmp_path):
        """Block N+2 arrives before N+1. After N+1 arrives, chain extends to N+2."""
        db = _make_chaindb(tmp_path)
        db.start_chain_sel_runner()
        try:
            b1, b2, b3 = synth_chain(3)
            # Block 1 (genesis child)
            r1 = add(db, b1)
            assert r1.adopted

            # Block 3 arrives BEFORE block 2 — predecessor not yet stored
            add(db, b3)
            # Block 3 stored but chain can't extend (predecessor not reachable)
            assert db._tip.block_number == 1

            # Block 2 arrives — fills the gap
            r2 = add(db, b2)
            # Now chain should extend through 1 -> 2 -> 3
            assert r2.adopted
            assert db._tip.block_number == 3
        finally:
            db.stop_chain_sel_runner()

    def test_multiple_successors_picks_longest(self, tmp_path):
        """Multiple forward paths from a new block — picks the longest."""
        db = _make_chaindb(tmp_path)
        db.start_chain_sel_runner()
        try:
            b1, b2, b3, b4, b5 = synth_chain(5)
            # Block 1
            add(db, b1)

            # Blocks 3, 4, 5 arrive (chain fragment without block 2)
            for b in (b3, b4, b5):
                add(db, b)
            assert db._tip.block_number == 1  # can't extend yet

            # Block 2 fills the gap — chain extends to 5
            add(db, b2)
            assert db._tip.block_number == 5
        finally:
            db.stop_chain_sel_runner()

    def test_unreachable_block_stored_but_no_switch(self, tmp_path):
        """Block whose predecessor is not reachable is stored but tip unchanged."""
        db = _make_chaindb(tmp_path)
        db.start_chain_sel_runner()
        try:
            add(db, synth_block(1, 1, None))

            # Block on a different chain (predecessor 99, not stored)
            orphan = synth_block(10, 10, (99).to_bytes(32, "big"))
            add(db, orphan)
            assert db._tip.block_number == 1
            assert db.volatile_db.get_block_info()(orphan.hash) is not None
        finally:
            db.stop_chain_sel_runner()

    def test_sibling_chain_picked_when_longer(self, tmp_path):
        """When gap-filler arrives, evaluate ALL successor paths from predecessor."""
        db = _make_chaindb(tmp_path)
        db.start_chain_sel_runner()
        try:
            # Main chain: 0 -> 1
            b1 = synth_block(1, 1, None)
            add(db, b1)

            # Fork A (stored out of order): 1 -> 2a -> 3a
            b2a = synth_block(2, 2, b1.hash, salt=b"a")
            b3a = synth_block(3, 3, b2a.hash, salt=b"a")
            add(db, b3a)
            add(db, b2a)
            # Should extend to 3a via successor walk
            assert db._tip.block_number == 3
        finally:
            db.stop_chain_sel_runner()
