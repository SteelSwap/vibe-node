"""Test ImmutableDB.iter_from_blocking — VNODE-416 Step 3.

The new sync iterator must return the same data the async ``iter_from``
generator yields, just as a list. This is the deterministic, race-free
path used by the nonce bootstrap and replay loops to avoid the
cbor2pure/asyncio interleaving bug that silently dropped ~4,985 of
4.3M preview blocks under load.

These tests build a tiny ImmutableDB on disk so they run fast on any CI
machine — no Mithril snapshot fixture required.
"""

from __future__ import annotations

import struct

import pytest

from vibe.cardano.storage.immutable import ImmutableDB

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _hash(seed: int) -> bytes:
    """Stable 32-byte hash for a given block index."""
    return seed.to_bytes(4, "big").rjust(32, b"\xaa")


async def _populate(db: ImmutableDB, slots: list[int]) -> list[tuple[int, bytes, bytes]]:
    """Append one synthetic block per slot. Returns (slot, hash, body) triples."""
    written: list[tuple[int, bytes, bytes]] = []
    for slot in slots:
        # The body is a small CBOR-shaped blob; the contents are
        # arbitrary because iter_from_blocking is a byte-level iterator
        # — it does not decode CBOR.
        body = b"\x82\x06" + slot.to_bytes(8, "big") + b"\x00" * 16
        h = _hash(slot)
        await db.append_block(slot, h, body)
        written.append((slot, h, body))
    return written


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


async def test_blocking_matches_iter_from(tmp_path):
    """iter_from_blocking must return exactly the same (key, body) sequence
    as the async iter_from generator, in slot order, for a populated DB.
    """
    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=100)
    slots = [5, 50, 99, 100, 150, 250, 280]
    await _populate(db, slots)

    # Async path — reference.
    async_out: list[tuple[bytes, bytes]] = []
    async for key, body in db.iter_from(b"\x00" * 40):
        async_out.append((key, body))

    # Sync path — the one we care about.
    sync_out = db.iter_from_blocking(b"\x00" * 40)

    assert sync_out == async_out, (
        f"iter_from_blocking diverged from iter_from\n"
        f"  sync ({len(sync_out)}): {[s[0].hex()[:24] for s in sync_out]}\n"
        f"  async({len(async_out)}): {[s[0].hex()[:24] for s in async_out]}"
    )


async def test_blocking_returns_slot_ordered_keys(tmp_path):
    """Keys must come back in strictly ascending slot order."""
    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=100)
    # Out-of-order would fail append (monotonic check), so the
    # iterator is the only ordering surface we care about.
    await _populate(db, [10, 20, 30, 110, 210])

    out = db.iter_from_blocking(b"\x00" * 40)
    slots = [struct.unpack(">Q", k[:8])[0] for k, _ in out]
    assert slots == sorted(slots), f"slot order not preserved: {slots}"
    assert slots == [10, 20, 30, 110, 210]


async def test_blocking_respects_start_key(tmp_path):
    """A non-zero start key must skip earlier blocks in the same chunk
    and start from the requested slot inclusive.
    """
    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=100)
    await _populate(db, [5, 25, 50, 75, 125, 175])

    start = struct.pack(">Q", 50) + b"\x00" * 32
    out = db.iter_from_blocking(start)
    slots = [struct.unpack(">Q", k[:8])[0] for k, _ in out]
    assert slots == [50, 75, 125, 175], (
        f"start_key=50 should yield [50, 75, 125, 175], got {slots}"
    )


async def test_blocking_empty_db_returns_empty_list(tmp_path):
    """No-op on an empty DB — no async generator subtlety, just []."""
    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=100)
    out = db.iter_from_blocking(b"\x00" * 40)
    assert out == []
    assert isinstance(out, list)


async def test_blocking_returns_list_not_generator(tmp_path):
    """iter_from_blocking must be a concrete list — that's the whole
    point of the API: it pre-collects results so there's no interleaving.
    """
    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=100)
    await _populate(db, [1, 2, 3])

    out = db.iter_from_blocking(b"\x00" * 40)
    assert isinstance(out, list), f"expected list, got {type(out).__name__}"


async def test_blocking_no_missing_entries_across_chunks(tmp_path):
    """Blocks spanning multiple chunks must all appear — guards against
    an off-by-one in the start_chunk/end_chunk loop.
    """
    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=10)
    # Spread blocks across 4 chunks.
    slots = [1, 9, 11, 19, 21, 25, 38]
    await _populate(db, slots)

    out = db.iter_from_blocking(b"\x00" * 40)
    out_slots = [struct.unpack(">Q", k[:8])[0] for k, _ in out]
    assert out_slots == slots, (
        f"Missing or reordered blocks across chunks: expected {slots}, got {out_slots}"
    )


@pytest.mark.parametrize("start_slot", [0, 5, 11, 99, 1000])
async def test_blocking_matches_iter_from_for_various_starts(tmp_path, start_slot):
    """Parity check at a few different start-slot values."""
    db = ImmutableDB(base_dir=tmp_path / "imm", epoch_size=50)
    await _populate(db, [1, 5, 11, 25, 49, 51, 99, 101, 200, 250])

    start_key = struct.pack(">Q", start_slot) + b"\x00" * 32

    async_out: list[tuple[bytes, bytes]] = []
    async for key, body in db.iter_from(start_key):
        async_out.append((key, body))

    sync_out = db.iter_from_blocking(start_key)
    assert sync_out == async_out
