"""Tests for Mithril snapshot import — vibe.cardano.sync.mithril.

Covers:
- Haskell primary index parsing
- Chunk file iteration (parse_immutable_chunks)
- Block header extraction (slot + hash)
- Full import_mithril_snapshot flow
- Edge cases: empty chunks, missing indexes, corrupt blocks

Test spec references (from test_specifications DB):
- test_immutable_db_recovery_truncation
- test_init_from_genesis_when_no_snapshots
- test_init_from_valid_snapshot_on_chain
"""

from __future__ import annotations

import struct
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.storage.immutable import ImmutableDB
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.sync.mithril import (
    _extract_slot_and_hash,
    _read_blocks_from_secondary,
    _read_haskell_primary_index,
    import_mithril_snapshot,
    parse_immutable_chunks,
)

# ---------------------------------------------------------------------------
# Helpers: build synthetic Haskell-format chunk + primary index
# ---------------------------------------------------------------------------


def _make_shelley_block(slot: int, block_number: int = 1) -> bytes:
    """Create a minimal tagged Shelley block for testing.

    Structure: [2, [header, tx_bodies, witnesses, auxiliary]]
    header = [header_body, body_signature]
    header_body = [block_number, slot, prev_hash, issuer_vkey, vrf_vkey,
                   nonce_vrf, leader_vrf, body_size, body_hash,
                   hot_vkey, seq_num, kes_period, sigma,
                   proto_major, proto_minor]
    """
    header_body = [
        block_number,  # [0] block_number
        slot,  # [1] slot
        b"\x00" * 32,  # [2] prev_hash
        b"\x01" * 32,  # [3] issuer_vkey
        b"\x02" * 32,  # [4] vrf_vkey
        [b"\x03" * 32, b"\x04" * 64],  # [5] nonce_vrf
        [b"\x05" * 32, b"\x06" * 64],  # [6] leader_vrf
        100,  # [7] block_body_size
        b"\x07" * 32,  # [8] block_body_hash
        b"\x08" * 32,  # [9] hot_vkey (op cert)
        1,  # [10] sequence_number
        100,  # [11] kes_period
        b"\x09" * 64,  # [12] sigma
        7,  # [13] proto major
        0,  # [14] proto minor
    ]
    header = [header_body, b"\xaa" * 448]  # body_signature
    block = [header, [], {}, None]  # [header, txs, witnesses, aux]

    # Haskell ImmutableDB stores blocks as ``[era_tag, block_body]`` where
    # era_tag is a plain integer (2 = Shelley), not a CBOR semantic tag.
    return cbor2.dumps([2, block])


def _make_haskell_primary_index(offsets: list[int]) -> bytes:
    """Build a Haskell-format primary index file from a list of offsets.

    Format (``Ouroboros.Consensus.Storage.ImmutableDB.Impl.Index.Primary``):
    a 1-byte version (``currentVersionNumber = 1``) followed by one
    Word32 BE offset into the *secondary* index per relative slot, plus a
    final sentinel.
    """
    return b"\x01" + b"".join(struct.pack(">I", o) for o in offsets)


def _secondary_entry(block_offset: int, header_hash: bytes, slot: int) -> bytes:
    """Build one 56-byte Haskell ImmutableDB secondary-index entry.

    Layout: blockOffset (Word64 BE), headerOffset (Word16 BE),
    headerSize (Word16 BE), checksum (Word32 BE), headerHash (32 bytes),
    blockOrEBB (Word64 BE).
    """
    return struct.pack(">QHHI", block_offset, 0, 0, 0) + header_hash + struct.pack(">Q", slot)


def _build_chunk_and_index(
    blocks: list[bytes | None],
) -> tuple[bytes, bytes, bytes]:
    """Build a chunk file plus its matching primary and secondary indexes.

    Args:
        blocks: One entry per relative slot: CBOR block bytes for a filled
            slot, or ``None`` for an empty slot.

    Returns:
        ``(chunk_data, primary_index_data, secondary_index_data)``
    """
    chunk = b""
    secondary = b""
    offsets: list[int] = []
    for block in blocks:
        # Primary entry = offset of this slot's entry in the secondary index;
        # an empty slot repeats the previous offset.
        offsets.append(len(secondary))
        if block is None:
            continue
        slot, header_hash = _extract_slot_and_hash(block)
        secondary += _secondary_entry(len(chunk), header_hash, slot)
        chunk += block
    offsets.append(len(secondary))  # sentinel
    return chunk, _make_haskell_primary_index(offsets), secondary


def _write_chunk(directory: Path, number: int, blocks: list[bytes | None]) -> None:
    """Write ``NNNNN.chunk``/``.primary``/``.secondary`` into ``directory``."""
    chunk, primary, secondary = _build_chunk_and_index(blocks)
    (directory / f"{number:05d}.chunk").write_bytes(chunk)
    (directory / f"{number:05d}.primary").write_bytes(primary)
    (directory / f"{number:05d}.secondary").write_bytes(secondary)


# ---------------------------------------------------------------------------
# Tests: primary index parsing
# ---------------------------------------------------------------------------


class TestHaskellPrimaryIndex:
    """Tests for _read_haskell_primary_index."""

    def test_empty_file(self, tmp_path: Path) -> None:
        idx_path = tmp_path / "00000.primary"
        idx_path.write_bytes(b"")
        assert _read_haskell_primary_index(idx_path) == []

    def test_header_only(self, tmp_path: Path) -> None:
        """A file with just the 1-byte version and no offsets."""
        idx_path = tmp_path / "00000.primary"
        idx_path.write_bytes(b"\x01")
        assert _read_haskell_primary_index(idx_path) == []

    def test_single_block(self, tmp_path: Path) -> None:
        """Two offsets: start=0 and end=100."""
        offsets = [0, 100]
        idx_path = tmp_path / "00000.primary"
        idx_path.write_bytes(_make_haskell_primary_index(offsets))
        assert _read_haskell_primary_index(idx_path) == [0, 100]

    def test_multiple_blocks_with_gaps(self, tmp_path: Path) -> None:
        """Offsets with repeated values for empty slots."""
        offsets = [0, 100, 100, 200, 300]  # slot 1 is empty
        idx_path = tmp_path / "00000.primary"
        idx_path.write_bytes(_make_haskell_primary_index(offsets))
        result = _read_haskell_primary_index(idx_path)
        assert result == [0, 100, 100, 200, 300]


# ---------------------------------------------------------------------------
# Tests: block boundary extraction
# ---------------------------------------------------------------------------


class TestReadBlocksFromSecondary:
    """Tests for _read_blocks_from_secondary (secondary-index block bounds)."""

    def test_single_block(self, tmp_path: Path) -> None:
        sec = tmp_path / "00000.secondary"
        sec.write_bytes(_secondary_entry(0, b"\x11" * 32, 42))
        # Primary offsets index into the secondary file: one filled slot.
        blocks = list(_read_blocks_from_secondary(sec, [0, 56], 100))
        assert blocks == [(0, 100, b"\x11" * 32, 42)]

    def test_empty_slot_skipped(self, tmp_path: Path) -> None:
        """Empty slots (repeated primary offsets) produce no block."""
        sec = tmp_path / "00000.secondary"
        sec.write_bytes(
            _secondary_entry(0, b"\x01" * 32, 10) + _secondary_entry(100, b"\x02" * 32, 12)
        )
        blocks = list(_read_blocks_from_secondary(sec, [0, 56, 56, 112], 200))
        assert blocks == [
            (0, 100, b"\x01" * 32, 10),
            (100, 200, b"\x02" * 32, 12),
        ]

    def test_truncated_secondary_entry_skipped(self, tmp_path: Path) -> None:
        """A primary offset pointing past the secondary data is skipped."""
        sec = tmp_path / "00000.secondary"
        sec.write_bytes(_secondary_entry(0, b"\x01" * 32, 10))
        blocks = list(_read_blocks_from_secondary(sec, [0, 56, 112], 100))
        assert blocks == [(0, 100, b"\x01" * 32, 10)]

    def test_no_filled_slots(self, tmp_path: Path) -> None:
        sec = tmp_path / "00000.secondary"
        sec.write_bytes(b"")
        assert list(_read_blocks_from_secondary(sec, [], 0)) == []
        assert list(_read_blocks_from_secondary(sec, [0, 0, 0], 0)) == []


# ---------------------------------------------------------------------------
# Tests: slot + hash extraction from CBOR blocks
# ---------------------------------------------------------------------------


class TestExtractSlotAndHash:
    """Tests for _extract_slot_and_hash."""

    def test_shelley_block(self) -> None:
        """Extract slot and hash from a synthetic Shelley block."""
        cbor_bytes = _make_shelley_block(slot=42, block_number=1)
        slot, block_hash = _extract_slot_and_hash(cbor_bytes)
        assert slot == 42
        assert len(block_hash) == 32
        assert isinstance(block_hash, bytes)

    def test_different_slots_produce_different_hashes(self) -> None:
        """Two blocks at different slots have different hashes."""
        b1 = _make_shelley_block(slot=100)
        b2 = _make_shelley_block(slot=200)
        _, h1 = _extract_slot_and_hash(b1)
        _, h2 = _extract_slot_and_hash(b2)
        assert h1 != h2

    def test_malformed_block_raises(self) -> None:
        """A tagged but malformed block should raise ValueError."""
        # Tag 2 (Shelley) + empty array
        bad_block = b"\xc2" + cbor2.dumps([])
        with pytest.raises(ValueError):
            _extract_slot_and_hash(bad_block)


# ---------------------------------------------------------------------------
# Tests: parse_immutable_chunks
# ---------------------------------------------------------------------------


class TestParseImmutableChunks:
    """Tests for parse_immutable_chunks."""

    def test_single_chunk_single_block(self, tmp_path: Path) -> None:
        """One chunk with one Shelley block."""
        block = _make_shelley_block(slot=10)
        _write_chunk(tmp_path, 0, [block])

        results = list(parse_immutable_chunks(tmp_path))
        assert len(results) == 1
        slot, bhash, cbor = results[0]
        assert slot == 10
        assert len(bhash) == 32
        assert cbor == block

    def test_multiple_blocks_in_chunk(self, tmp_path: Path) -> None:
        """One chunk with three blocks."""
        blocks = [
            _make_shelley_block(slot=10),
            _make_shelley_block(slot=20),
            _make_shelley_block(slot=30),
        ]
        _write_chunk(tmp_path, 0, blocks)

        results = list(parse_immutable_chunks(tmp_path))
        assert len(results) == 3
        assert [r[0] for r in results] == [10, 20, 30]

    def test_multiple_chunks(self, tmp_path: Path) -> None:
        """Two chunk files, each with one block."""
        for i, slot in enumerate([100, 200]):
            _write_chunk(tmp_path, i, [_make_shelley_block(slot=slot)])

        results = list(parse_immutable_chunks(tmp_path))
        assert len(results) == 2
        assert results[0][0] == 100
        assert results[1][0] == 200

    def test_missing_primary_index_skipped(self, tmp_path: Path) -> None:
        """A chunk without a primary index is skipped."""
        block = _make_shelley_block(slot=10)
        chunk_data, _, _ = _build_chunk_and_index([block])
        (tmp_path / "00000.chunk").write_bytes(chunk_data)
        # No primary index written.

        results = list(parse_immutable_chunks(tmp_path))
        assert len(results) == 0

    def test_empty_chunk_dir(self, tmp_path: Path) -> None:
        """An empty directory yields no blocks."""
        results = list(parse_immutable_chunks(tmp_path))
        assert len(results) == 0

    def test_nonexistent_dir_raises(self) -> None:
        with pytest.raises(FileNotFoundError):
            list(parse_immutable_chunks(Path("/nonexistent/dir")))

    def test_chunk_with_empty_slots(self, tmp_path: Path) -> None:
        """Blocks with empty slots between them are correctly parsed."""
        blocks = [
            _make_shelley_block(slot=10),
            _make_shelley_block(slot=30),
        ]
        # One empty relative slot between the two blocks.
        _write_chunk(tmp_path, 0, [blocks[0], None, blocks[1]])

        results = list(parse_immutable_chunks(tmp_path))
        assert len(results) == 2
        assert results[0][0] == 10
        assert results[1][0] == 30


# ---------------------------------------------------------------------------
# Tests: import_mithril_snapshot
# ---------------------------------------------------------------------------


class TestImportMithrilSnapshot:
    """Tests for import_mithril_snapshot."""

    @pytest.mark.asyncio
    async def test_basic_import(self, tmp_path: Path) -> None:
        """Import a snapshot with a few blocks into fresh storage."""
        # Set up snapshot directory structure.
        immutable_dir = tmp_path / "snapshot" / "immutable"
        immutable_dir.mkdir(parents=True)

        blocks = [
            _make_shelley_block(slot=10),
            _make_shelley_block(slot=20),
            _make_shelley_block(slot=30),
        ]
        _write_chunk(immutable_dir, 0, blocks)

        # Create storage instances.
        db_dir = tmp_path / "our_db"
        immutable_db = ImmutableDB(db_dir / "immutable", epoch_size=100)
        ledger_db = LedgerDB(k=10, snapshot_dir=db_dir / "snapshots")

        tip_slot, tip_hash = await import_mithril_snapshot(
            tmp_path / "snapshot", immutable_db, ledger_db
        )

        assert tip_slot == 30
        assert len(tip_hash) == 32
        assert immutable_db.get_tip_slot() == 30

    @pytest.mark.asyncio
    async def test_missing_snapshot_dir_raises(self, tmp_path: Path) -> None:
        db_dir = tmp_path / "db"
        immutable_db = ImmutableDB(db_dir / "immutable")
        ledger_db = LedgerDB()

        with pytest.raises(FileNotFoundError):
            await import_mithril_snapshot(tmp_path / "nonexistent", immutable_db, ledger_db)

    @pytest.mark.asyncio
    async def test_missing_immutable_dir_raises(self, tmp_path: Path) -> None:
        snapshot_dir = tmp_path / "snapshot"
        snapshot_dir.mkdir()
        # No immutable/ subdirectory.

        db_dir = tmp_path / "db"
        immutable_db = ImmutableDB(db_dir / "immutable")
        ledger_db = LedgerDB()

        with pytest.raises(FileNotFoundError):
            await import_mithril_snapshot(snapshot_dir, immutable_db, ledger_db)

    @pytest.mark.asyncio
    async def test_empty_snapshot_raises(self, tmp_path: Path) -> None:
        """An empty immutable dir (no chunks) raises ValueError."""
        immutable_dir = tmp_path / "snapshot" / "immutable"
        immutable_dir.mkdir(parents=True)

        db_dir = tmp_path / "db"
        immutable_db = ImmutableDB(db_dir / "immutable")
        ledger_db = LedgerDB()

        with pytest.raises(ValueError, match="No blocks imported"):
            await import_mithril_snapshot(tmp_path / "snapshot", immutable_db, ledger_db)

    @pytest.mark.asyncio
    async def test_idempotent_import(self, tmp_path: Path) -> None:
        """Importing the same snapshot twice doesn't duplicate blocks."""
        immutable_dir = tmp_path / "snapshot" / "immutable"
        immutable_dir.mkdir(parents=True)

        blocks = [_make_shelley_block(slot=10)]
        _write_chunk(immutable_dir, 0, blocks)

        db_dir = tmp_path / "our_db"
        immutable_db = ImmutableDB(db_dir / "immutable", epoch_size=100)
        ledger_db = LedgerDB(k=10)

        # First import succeeds.
        tip_slot, _ = await import_mithril_snapshot(tmp_path / "snapshot", immutable_db, ledger_db)
        assert tip_slot == 10

        # Second import of same data — should raise (all blocks skipped).
        with pytest.raises(ValueError, match="No blocks imported"):
            await import_mithril_snapshot(tmp_path / "snapshot", immutable_db, ledger_db)
