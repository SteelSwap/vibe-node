"""Tests for vibe.cardano.storage.chaindb — ChainDB coordinator.

Covers the test specifications from the database for the storage subsystem:
- test_chain_selection_prefers_higher_select_view
- test_chain_selection_equal_select_view_incomparable
- test_chain_selection_rejects_fork_beyond_k
- test_get_block_queries_volatile_first_then_immutable
- test_get_block_component_not_in_volatile_falls_back_to_immutable
- test_blocks_is_union_of_volatile_and_immutable
- test_ignore_block_older_than_immutable_tip
- test_ignore_block_equal_to_immutable_tip
- test_accept_block_one_above_immutable_tip
- test_immutable_tip_never_rolled_back

Blocks are synthetic Conway disk blocks (:mod:`vibe.cardano.testing.chain_blocks`)
in the Haskell-format VolatileDB on disk, one block per file so that garbage
collection (whole files whose blocks all lie below the slot) is visible per
block. ``make_hash(n)`` is the real hash of the block a test added under the
number ``n`` (``add_chain``'s ``hash_offset + i``), or ``n`` as 32 bytes for a
block no test added.
"""

from __future__ import annotations

import pytest

from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.chaindb import ChainDB
from vibe.cardano.storage.immutable_db.api import get_tip_slot
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import (
    ZERO_HASH,
    SynthBlock,
    immutable_raw_block,
    open_immutable_db,
    open_volatile_db,
    synth_block,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_BLOCKS: dict[int, SynthBlock] = {}


def make_hash(n: int) -> bytes:
    """The hash of the block added as number ``n``, else ``n`` as 32 bytes."""
    blk = _BLOCKS.get(n)
    return blk.hash if blk is not None else n.to_bytes(32, "big")


GENESIS_HASH = ZERO_HASH


def make_block(
    n: int,
    slot: int,
    block_number: int,
    predecessor: bytes,
    *,
    vrf_output: bytes | None = None,
) -> SynthBlock:
    """Block number ``n`` (``make_hash(n)`` afterwards)."""
    blk = synth_block(slot, block_number, predecessor, vrf_output=vrf_output, salt=n)
    _BLOCKS[n] = blk
    return blk


def add_block(chain_db: ChainDB, blk: SynthBlock):
    return chain_db.add_block(blk.slot, blk.hash, blk.prev_hash, blk.block_no, blk.raw)


def in_volatile(chain_db: ChainDB, block_hash: bytes) -> bytes | None:
    """The block's bytes if the VolatileDB holds it."""
    from vibe.cardano.storage.immutable_db.api import BlockComponent

    return chain_db.volatile_db.get_block_component(BlockComponent.GET_RAW_BLOCK, block_hash)


def add_chain(
    chain_db: ChainDB,
    start_slot: int,
    count: int,
    start_block_number: int = 1,
    predecessor: bytes | None = None,
    hash_offset: int = 1,
    tip_vrf: bytes | None = None,
) -> list[tuple[int, bytes, bytes, int, bytes]]:
    """Add a linear chain of blocks to the ChainDB.

    ``tip_vrf`` sets the VRF output of the last block.

    Returns list of (slot, hash, predecessor_hash, block_number, cbor) tuples.
    """
    blocks = []
    pred = predecessor or GENESIS_HASH
    for i in range(count):
        slot = start_slot + i
        bn = start_block_number + i
        vrf = tip_vrf if i == count - 1 else None
        blk = make_block(hash_offset + i, slot, bn, pred, vrf_output=vrf)
        add_block(chain_db, blk)
        blocks.append((slot, blk.hash, pred, bn, blk.raw))
        pred = blk.hash
    return blocks


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def chain_db(tmp_path):
    """Create a ChainDB with k=3 for fast testing."""
    imm = open_immutable_db(tmp_path / "immutable")
    vol = open_volatile_db(tmp_path / "volatile", max_blocks_per_file=1)
    led = LedgerDB(k=3, snapshot_dir=tmp_path / "ledger")
    db = ChainDB(immutable_db=imm, volatile_db=vol, ledger_db=led, k=3)
    db.start_chain_sel_runner()
    yield db
    db.stop_chain_sel_runner()


@pytest.fixture
def chain_db_k10(tmp_path):
    """Create a ChainDB with k=10 for immutable-tip tests."""
    imm = open_immutable_db(tmp_path / "immutable")
    vol = open_volatile_db(tmp_path / "volatile", max_blocks_per_file=1)
    led = LedgerDB(k=10, snapshot_dir=tmp_path / "ledger")
    db = ChainDB(immutable_db=imm, volatile_db=vol, ledger_db=led, k=10)
    db.start_chain_sel_runner()
    yield db
    db.stop_chain_sel_runner()


# ---------------------------------------------------------------------------
# Test: add blocks and verify tip advances
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_add_block_updates_tip(chain_db):
    """Adding blocks should advance the chain tip."""
    assert await chain_db.get_tip() is None

    blocks = add_chain(chain_db, start_slot=1, count=3)
    tip = await chain_db.get_tip()
    assert tip is not None
    assert tip[0] == 3  # slot
    assert tip[1] == blocks[2][1]  # hash of last block


@pytest.mark.asyncio
async def test_tip_advances_with_each_block(chain_db):
    """Tip should update after every block with a higher block_number."""
    for i in range(1, 6):
        add_block(chain_db, make_block(i, i, i, make_hash(i - 1) if i > 1 else GENESIS_HASH))
        tip = await chain_db.get_tip()
        assert tip is not None
        assert tip[0] == i
        assert tip[1] == make_hash(i)


# ---------------------------------------------------------------------------
# Test: chain selection picks longest chain
# test_chain_selection_prefers_higher_select_view
# test_chain_selection_equal_select_view_incomparable
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_chain_selection_prefers_higher_block_number(chain_db):
    """Chain with higher block_number should be selected as tip.

    Spec: test_chain_selection_prefers_higher_select_view
    """
    # Chain A: blocks 1,2,3
    add_chain(chain_db, start_slot=1, count=3, hash_offset=100)

    # Chain B (fork from genesis): blocks 1,2,3,4 — higher block_number
    add_chain(chain_db, start_slot=10, count=4, hash_offset=200)

    tip = await chain_db.get_tip()
    assert tip is not None
    # Chain B has block_number 4 at slot 13
    assert tip[0] == 13
    assert tip[1] == make_hash(203)


@pytest.mark.asyncio
async def test_chain_selection_equal_block_number_keeps_existing(chain_db):
    """When two chains have equal block_number and the candidate's VRF output
    is not lower, keep the current tip.

    Spec: test_chain_selection_equal_select_view_incomparable
    """
    # Chain A: blocks 1,2,3
    blocks_a = add_chain(chain_db, start_slot=1, count=3, hash_offset=100, tip_vrf=b"\x01" * 64)

    # Chain B (fork from genesis): also blocks 1,2,3 — same height, higher VRF
    add_chain(chain_db, start_slot=10, count=3, hash_offset=200, tip_vrf=b"\x02" * 64)

    tip = await chain_db.get_tip()
    assert tip is not None
    # Chain A was added first and has block_number=3, chain B also has 3
    # Since equal and B's VRF is higher, we keep the first tip (chain A)
    assert tip[1] == blocks_a[2][1]


# ---------------------------------------------------------------------------
# Test: blocks move from volatile to immutable after k confirmations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_blocks_promoted_to_immutable_after_k(chain_db):
    """Blocks should move from volatile to immutable when chain grows past k.

    With k=3, after adding blocks 1..7, blocks 1..4 should be in immutable
    (tip block_number=7, immutable tip = 7-3 = 4).
    """
    blocks = add_chain(chain_db, start_slot=1, count=7)

    # The immutable tip should have advanced
    imm_tip_slot = get_tip_slot(chain_db.immutable_db)
    assert imm_tip_slot is not None
    assert imm_tip_slot == 4  # block_number 4 is at slot 4

    # Blocks 1-4 should be in immutable
    for slot, bh, _, bn, cbor in blocks[:4]:
        result = immutable_raw_block(chain_db.immutable_db, slot, bh)
        assert result == cbor, f"Block at slot {slot} missing from immutable"

    # Blocks 4-7 should still be in volatile: GC removes the files whose
    # blocks all lie strictly below the immutable tip's slot 4
    for slot, bh, _, bn, cbor in blocks[3:]:
        result = in_volatile(chain_db, bh)
        assert result == cbor, f"Block at slot {slot} missing from volatile"


@pytest.mark.asyncio
async def test_gc_cleans_volatile_after_promotion(chain_db):
    """After promotion, volatile GC should remove finalized blocks.

    With k=3, after adding blocks 1..7, blocks 1..4 get promoted; the
    VolatileDB files of blocks 1..3 (slots below the immutable tip's slot 4)
    are garbage-collected. The block at slot 4 stays: GC is strict, as
    Haskell's ``garbageCollect`` (VolatileDB/Impl.hs:440-505).
    """
    blocks = add_chain(chain_db, start_slot=1, count=7)

    for slot, bh, _, bn, cbor in blocks[:3]:
        result = in_volatile(chain_db, bh)
        assert result is None, f"Block at slot {slot} should have been GC'd from volatile"
    assert in_volatile(chain_db, blocks[3][1]) == blocks[3][4]


# ---------------------------------------------------------------------------
# Test: block lookup searches volatile then immutable
# test_get_block_queries_volatile_first_then_immutable
# test_get_block_component_not_in_volatile_falls_back_to_immutable
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_block_searches_volatile_then_immutable(chain_db):
    """get_block should check volatile first, then fall back to immutable.

    Spec: test_get_block_queries_volatile_first_then_immutable
    """
    blocks = add_chain(chain_db, start_slot=1, count=7)

    # Block at slot 2 (promoted to immutable, GC'd from volatile): the
    # ImmutableDB is read by point, so the slot is given.
    result = await chain_db.get_block(blocks[1][1], blocks[1][0])
    assert result == blocks[1][4], "Should find promoted block via immutable"

    # Block at slot 6 (still in volatile)
    result = await chain_db.get_block(blocks[5][1])
    assert result == blocks[5][4], "Should find volatile block"

    # Non-existent block
    result = await chain_db.get_block(make_hash(999))
    assert result is None


@pytest.mark.asyncio
async def test_get_block_fallback_to_immutable(chain_db):
    """Block not in volatile but in immutable should be found.

    Spec: test_get_block_component_not_in_volatile_falls_back_to_immutable
    """
    blocks = add_chain(chain_db, start_slot=1, count=7)

    # Slot 1 block: promoted to immutable, GC'd from volatile
    bh = blocks[0][1]
    assert in_volatile(chain_db, bh) is None
    assert immutable_raw_block(chain_db.immutable_db, blocks[0][0], bh) is not None

    # ChainDB should still find it, by point
    result = await chain_db.get_block(bh, blocks[0][0])
    assert result == blocks[0][4]


# ---------------------------------------------------------------------------
# Test: blocks is union of volatile and immutable
# test_blocks_is_union_of_volatile_and_immutable
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_all_blocks_accessible(chain_db):
    """Every added block should be accessible via get_block, regardless
    of which sub-store holds it.

    Spec: test_blocks_is_union_of_volatile_and_immutable
    """
    blocks = add_chain(chain_db, start_slot=1, count=7)

    for slot, bh, _, bn, cbor in blocks:
        result = await chain_db.get_block(bh, slot)
        assert result == cbor, f"Block at slot {slot} not found"


# ---------------------------------------------------------------------------
# Test: ignore blocks at or below immutable tip
# test_ignore_block_older_than_immutable_tip
# test_ignore_block_equal_to_immutable_tip
# test_accept_block_one_above_immutable_tip
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ignore_block_older_than_immutable_tip(chain_db):
    """A block with blockNo < immutable tip blockNo should be ignored.

    Spec: test_ignore_block_older_than_immutable_tip
    """
    # Build chain long enough to advance immutable tip
    add_chain(chain_db, start_slot=1, count=7)
    # Immutable tip is at block_number=4

    # Try to add a block with block_number=2 (below immutable tip)
    max_slot_before = chain_db.volatile_db.get_max_slot_no()
    old = make_block(900, 50, 2, GENESIS_HASH)
    add_block(chain_db, old)
    # Should not have been added to volatile
    assert chain_db.volatile_db.get_max_slot_no() == max_slot_before
    assert in_volatile(chain_db, old.hash) is None


@pytest.mark.asyncio
async def test_ignore_block_equal_to_immutable_tip(chain_db):
    """A block with blockNo == immutable tip blockNo should be ignored.

    Spec: test_ignore_block_equal_to_immutable_tip
    """
    add_chain(chain_db, start_slot=1, count=7)
    # Immutable tip at block_number=4

    eq = make_block(901, 51, 4, GENESIS_HASH)
    add_block(chain_db, eq)
    assert in_volatile(chain_db, eq.hash) is None


@pytest.mark.asyncio
async def test_accept_block_one_above_immutable_tip(chain_db):
    """A block with blockNo == immutableTipBlockNo + 1 should be accepted.

    Spec: test_accept_block_one_above_immutable_tip
    """
    add_chain(chain_db, start_slot=1, count=7)
    # Immutable tip at block_number=4

    new = make_block(902, 52, 5, make_hash(4))
    add_block(chain_db, new)
    # Should be in volatile
    assert in_volatile(chain_db, new.hash) is not None


# ---------------------------------------------------------------------------
# Test: immutable tip never rolls back
# test_immutable_tip_never_rolled_back
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_immutable_tip_never_rolls_back(chain_db_k10):
    """The immutable tip should only advance, never retreat.

    Spec: test_immutable_tip_never_rolled_back
    """
    db = chain_db_k10  # k=10

    # Build a chain of 15 blocks — immutable tip advances to blockNo 5
    add_chain(db, start_slot=1, count=15)

    imm_bn_1 = db._immutable_tip_block_number
    assert imm_bn_1 is not None
    assert imm_bn_1 == 5  # 15 - 10 = 5

    # Extend the chain further
    add_chain(
        db,
        start_slot=16,
        count=5,
        start_block_number=16,
        predecessor=make_hash(15),
        hash_offset=100,
    )

    imm_bn_2 = db._immutable_tip_block_number
    assert imm_bn_2 is not None
    assert imm_bn_2 >= imm_bn_1, "Immutable tip must not roll back"
    assert imm_bn_2 == 10  # 20 - 10 = 10


# ---------------------------------------------------------------------------
# Test: explicit advance_immutable
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_advance_immutable_explicit(chain_db):
    """Explicitly advancing the immutable tip should move blocks."""
    # Add 5 blocks (not enough for automatic promotion with k=3)
    blocks = add_chain(chain_db, start_slot=1, count=3)

    # All should be in volatile
    for _, bh, _, _, cbor in blocks:
        assert in_volatile(chain_db, bh) == cbor

    # Manually advance immutable to slot 2
    copied = await chain_db.advance_immutable(2)
    assert copied == 2  # blocks at slot 1 and 2

    # Blocks 1-2 should now be in immutable
    for slot, bh, _, _, cbor in blocks[:2]:
        assert immutable_raw_block(chain_db.immutable_db, slot, bh) == cbor

    # GC below slot 2 removed block 1's file; blocks 2 and 3 stay in volatile
    assert in_volatile(chain_db, blocks[0][1]) is None
    assert in_volatile(chain_db, blocks[1][1]) is not None
    assert in_volatile(chain_db, blocks[2][1]) is not None


# ---------------------------------------------------------------------------
# Test: empty ChainDB
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_empty_chaindb_tip_is_none(chain_db):
    """An empty ChainDB should return None for tip."""
    assert await chain_db.get_tip() is None


@pytest.mark.asyncio
async def test_empty_chaindb_get_block_returns_none(chain_db):
    """An empty ChainDB should return None for any block lookup."""
    assert await chain_db.get_block(make_hash(42)) is None


# ---------------------------------------------------------------------------
# Test: repr
# ---------------------------------------------------------------------------


def test_repr_empty(chain_db):
    """Repr of empty ChainDB should be informative."""
    r = repr(chain_db)
    assert "empty" in r
    assert "k=3" in r


@pytest.mark.asyncio
async def test_repr_with_blocks(chain_db):
    """Repr of ChainDB with blocks should show tip info."""
    add_chain(chain_db, start_slot=1, count=2)
    r = repr(chain_db)
    assert "slot=2" in r
    assert "blockNo=2" in r


# ---------------------------------------------------------------------------
# Test: chain selection rejects fork beyond k
# test_chain_selection_rejects_fork_beyond_k
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fork_blocks_older_than_immutable_ignored(chain_db):
    """A fork with blocks older than the immutable tip is rejected.

    Spec: test_chain_selection_rejects_fork_beyond_k

    With k=3, after building a 7-block chain (immutable tip at blockNo=4),
    a competing fork starting at blockNo=1 should have its early blocks
    ignored because they're at or below the immutable tip.
    """
    add_chain(chain_db, start_slot=1, count=7)
    # Immutable tip at blockNo=4

    # Try a competing fork from genesis with block_numbers 1-3
    # These should all be ignored (below immutable tip)
    for i in range(1, 4):
        fork = make_block(800 + i, 100 + i, i, make_hash(800 + i - 1) if i > 1 else GENESIS_HASH)
        add_block(chain_db, fork)
        assert in_volatile(chain_db, fork.hash) is None

    # Tip should still be the original chain
    tip = await chain_db.get_tip()
    assert tip is not None
    assert tip[0] == 7


# ---------------------------------------------------------------------------
# Test: concurrent reads during writes
# test_concurrent_read_during_write
# test_concurrent_add_blocks
# Test: future block rejection
# test_add_future_block_rejected
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrent_read_during_write(chain_db):
    """Use threads for writing, async for reading. No crashes.

    This tests that the ChainDB is safe for concurrent access.
    A writer thread adds blocks while a reader task queries get_block
    and get_tip. Neither should crash or produce corrupted results.
    """
    import asyncio
    import threading

    NUM_BLOCKS = 20
    read_results = []
    write_done = threading.Event()
    chain = []
    pred = GENESIS_HASH
    for i in range(1, NUM_BLOCKS + 1):
        chain.append(make_block(i, i, i, pred))
        pred = chain[-1].hash

    def writer():
        """Add blocks sequentially via sync add_block."""
        for blk in chain:
            add_block(chain_db, blk)
        write_done.set()

    async def reader():
        """Read blocks and tip concurrently with writer."""
        while not write_done.is_set():
            tip = await chain_db.get_tip()
            if tip is not None:
                read_results.append(("tip", tip))
                # Try to read the tip block
                result = await chain_db.get_block(tip[1])
                read_results.append(("block", result is not None))
            await asyncio.sleep(0.001)  # yield back

    # Run writer in thread, reader as async task
    t = threading.Thread(target=writer)
    t.start()
    await reader()
    t.join()

    # Verify: no crashes occurred, writer completed, final state is valid
    tip = await chain_db.get_tip()
    assert tip is not None
    assert tip[0] == NUM_BLOCKS
    assert tip[1] == make_hash(NUM_BLOCKS)

    # All blocks should be retrievable
    for i in range(1, NUM_BLOCKS + 1):
        block = await chain_db.get_block(make_hash(i), chain[i - 1].slot)
        assert block == chain[i - 1].raw, f"Block {i} not found after concurrent write"

    # Reader should have gotten some results (not necessarily all)
    assert len(read_results) > 0, "Reader should have observed at least one state"


@pytest.mark.asyncio
async def test_concurrent_add_blocks(chain_db):
    """Multiple threads adding blocks simultaneously. State remains consistent.

    This verifies that the ChainDB doesn't crash or corrupt state when
    multiple producers feed it blocks concurrently. In practice this
    simulates multiple chain-sync peers delivering blocks to the same
    ChainDB instance.

    The final state must be consistent: tip is the highest block_number,
    and every block that was added is retrievable.
    """
    import threading

    NUM_CHAINS = 3
    BLOCKS_PER_CHAIN = 5  # Keep small to avoid immutable promotion complexity

    all_blocks: list[list[SynthBlock]] = [[] for _ in range(NUM_CHAINS)]
    for chain_id in range(NUM_CHAINS):
        pred = GENESIS_HASH
        base_offset = chain_id * 1000
        bn_offset = chain_id * BLOCKS_PER_CHAIN
        for i in range(1, BLOCKS_PER_CHAIN + 1):
            blk = make_block(base_offset + i, base_offset + i, bn_offset + i, pred)
            all_blocks[chain_id].append(blk)
            pred = blk.hash

    def add_fork(chain_id: int):
        """Add a chain of blocks from a fork."""
        for blk in all_blocks[chain_id]:
            add_block(chain_db, blk)

    # Run all fork writers concurrently in threads
    threads = [threading.Thread(target=add_fork, args=(c,)) for c in range(NUM_CHAINS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # Verify final state consistency
    tip = await chain_db.get_tip()
    assert tip is not None

    # All blocks should be retrievable from at least the winning chain. Its
    # oldest blocks beyond k are copied to the ImmutableDB and collected from
    # the VolatileDB, and the ImmutableDB is read by point (no hash index,
    # as in Haskell), so each lookup passes the block's slot.
    found_count = 0
    for chain_id in range(NUM_CHAINS):
        for b in all_blocks[chain_id]:
            block = await chain_db.get_block(b.hash, b.slot)
            if block is not None:
                found_count += 1

    # At minimum, one complete chain's blocks should be accessible
    assert found_count >= BLOCKS_PER_CHAIN, (
        f"Expected at least {BLOCKS_PER_CHAIN} blocks retrievable, got {found_count}"
    )

    # The chain tip must point to a real block
    tip_block = await chain_db.get_block(tip[1])
    assert tip_block is not None, "Tip block must be retrievable"


@pytest.mark.asyncio
async def test_add_future_block_rejected(chain_db):
    """Block with slot far in the future should be accepted by storage
    (future-slot filtering is a consensus-layer concern, not storage).

    NOTE: The Haskell ChainDB does NOT reject future blocks at the storage
    layer — that's handled by the chain selection and block validation
    pipeline. However, a block with block_number > current best tip gets
    stored and may become the new tip. This test verifies the storage layer
    accepts future-slotted blocks (the consensus layer filters them).

    Since our ChainDB doesn't have wallclock-based slot filtering yet,
    we verify the block is stored but the test documents the expected
    behavior for when we add it.
    """
    # Add a base chain
    add_chain(chain_db, start_slot=1, count=3)

    # Add a block at a very high slot — should be accepted by storage
    future = make_block(999, 999_999, 4, make_hash(3))
    add_block(chain_db, future)
    # Block should be stored in volatile
    assert in_volatile(chain_db, future.hash) is not None


# ---------------------------------------------------------------------------
# Test: get_max_slot
# test_get_max_slot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_max_slot(chain_db):
    """ChainDB reports correct max slot.

    The max slot should always match the current chain tip's slot.
    """
    assert await chain_db.get_max_slot() is None

    blocks = add_chain(chain_db, start_slot=5, count=4)
    max_slot = await chain_db.get_max_slot()
    assert max_slot == 8  # slots 5, 6, 7, 8

    # Add more blocks
    add_chain(
        chain_db,
        start_slot=20,
        count=2,
        start_block_number=5,
        predecessor=blocks[-1][1],
        hash_offset=50,
    )
    max_slot = await chain_db.get_max_slot()
    assert max_slot == 21  # slots 20, 21


# ---------------------------------------------------------------------------
# Test: close then reopen
# test_close_then_reopen
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_close_then_reopen(tmp_path):
    """Close ChainDB, reopen, verify state persists.

    Both stores are on disk: the immutable blocks and the volatile blocks
    survive close/reopen, and initial chain selection restores the tip.
    """
    # Create and populate
    imm = open_immutable_db(tmp_path / "immutable")
    vol = open_volatile_db(tmp_path / "volatile", max_blocks_per_file=1)
    led = LedgerDB(k=3, snapshot_dir=tmp_path / "ledger")
    db = ChainDB(immutable_db=imm, volatile_db=vol, ledger_db=led, k=3)
    db.start_chain_sel_runner()

    blocks = add_chain(db, start_slot=1, count=7)
    # After 7 blocks with k=3, immutable tip is at blockNo=4 (slot 4)
    imm_tip = get_tip_slot(db.immutable_db)
    assert imm_tip == 4

    db.stop_chain_sel_runner()

    # Close
    db.close()
    assert db.is_closed

    # Reopen with new sub-stores pointing to same directories
    imm2 = open_immutable_db(tmp_path / "immutable")
    vol2 = open_volatile_db(tmp_path / "volatile", max_blocks_per_file=1)
    led2 = LedgerDB(k=3, snapshot_dir=tmp_path / "ledger")
    db2 = ChainDB(immutable_db=imm2, volatile_db=vol2, ledger_db=led2, k=3)

    # Immutable state should persist
    assert get_tip_slot(db2.immutable_db) == 4

    # Immutable blocks should be retrievable
    for slot, bh, _, bn, cbor in blocks[:4]:
        result = immutable_raw_block(db2.immutable_db, slot, bh)
        assert result == cbor, f"Block at slot {slot} should persist in immutable"

    # Volatile blocks persist and the tip is restored from them
    for slot, bh, _, bn, cbor in blocks[3:]:
        assert in_volatile(db2, bh) == cbor, f"Block at slot {slot} should persist in volatile"
    assert await db2.initial_chain_selection() == 3
    assert await db2.get_tip() == (7, blocks[-1][1], 7)


# ---------------------------------------------------------------------------
# Test: block after GC returns None
# test_get_block_after_gc_returns_none
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_block_after_gc_returns_none(tmp_path):
    """Block that was GC'd from volatile and NOT in immutable is not findable.

    If a block was only ever in volatile (e.g., on a fork that was
    abandoned) and then GC'd, it should not be findable via ChainDB.
    """
    imm = open_immutable_db(tmp_path / "immutable")
    vol = open_volatile_db(tmp_path / "volatile", max_blocks_per_file=1)
    led = LedgerDB(k=10, snapshot_dir=tmp_path / "ledger")
    db = ChainDB(immutable_db=imm, volatile_db=vol, ledger_db=led, k=10)

    # Add a fork block directly to volatile (not on the main chain)
    fork = make_block(500, 3, 1, GENESIS_HASH)
    vol.put_block(decode_cardano_disk_block(fork.raw))

    # Block should be findable initially
    assert await db.get_block(fork.hash) is not None

    # GC the volatile DB below slot 5 (removes the file of the block at slot 3)
    vol.garbage_collect(5)

    # Block should no longer be findable
    assert await db.get_block(fork.hash) is None
