"""M6.7.3 — Storage and UTxO benchmarks.

Measures performance of the core operational code paths:
- VolatileDB read/write

(The pre-M7 LedgerDB UTxO benchmarks were deleted with it at the M7.6.9d
ChainDB cutover; the ported LedgerDB's UTxO tables are benchmarked in
``test_bench_sqlite_utxo_backend.py``.)

Run: uv run pytest tests/benchmark/test_bench_operations.py -v --benchmark-only
"""

from __future__ import annotations

import hashlib

from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.testing.chain_blocks import open_volatile_db, synth_block

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_hash(seed: int) -> bytes:
    """Deterministic 32-byte hash from an integer seed."""
    return hashlib.blake2b(seed.to_bytes(8, "big"), digest_size=32).digest()


# ---------------------------------------------------------------------------
# VolatileDB benchmarks
# ---------------------------------------------------------------------------


class TestVolatileDB:
    """Benchmark VolatileDB read/write on the in-memory file system.

    The VolatileDB is the Haskell-format store
    (Ouroboros.Consensus.Storage.VolatileDB.Impl); ``SimHasFS`` keeps the
    file I/O in memory so the numbers measure the store, not the disk.
    """

    @staticmethod
    def _blocks(count: int) -> list:
        prev = None
        out = []
        for i in range(count):
            b = synth_block(i * 10, i, prev, filler=4096)
            out.append(decode_cardano_disk_block(b.raw))
            prev = b.hash
        return out

    def test_volatile_add_block(self, benchmark) -> None:
        """Add a block to the VolatileDB."""
        (blk,) = self._blocks(1)

        def add_one():
            db = open_volatile_db()
            db.put_block(blk)

        benchmark.pedantic(add_one, rounds=100)

    def test_volatile_get_block(self, benchmark) -> None:
        """Retrieve a block from a VolatileDB with 1000 blocks."""
        db = open_volatile_db()
        blocks = self._blocks(1000)
        for blk in blocks:
            db.put_block(blk)
        target_hash = blocks[500].get_header_fields().hash

        def get_one():
            return db.get_block_component(BlockComponent.GET_RAW_BLOCK, target_hash)

        result = benchmark.pedantic(get_one, rounds=100)
        assert result is not None

    def test_volatile_add_100_blocks(self, benchmark) -> None:
        """Add 100 blocks to the VolatileDB."""
        blocks = self._blocks(100)

        def add_batch():
            db = open_volatile_db()
            for blk in blocks:
                db.put_block(blk)

        benchmark.pedantic(add_batch, rounds=100)
