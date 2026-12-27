"""Memory: the VolatileDB keeps only its index in RAM (tech decision A5).

Putting 10,000 synthetic blocks of about 4.9 KB each writes about 48.6 MB to
disk. If any block bytes stayed in memory, the traced heap would grow by
that much. It stays below :data:`PER_BLOCK_BOUND` bytes per block, the size
of the index entries (``InternalBlockInfo``, ``BlockInfo``, the hash, the
predecessor, the nested context, and the per-file and successor sets), both
after the puts and after reopening the DB from its files. The peak during
either stays within the same bound plus one block's decode
(:data:`DECODE_PEAK_BOUND`), so no file or block was held whole along the way.
"""

from __future__ import annotations

import gc
import tracemalloc
from pathlib import Path

import pytest

from .fixture import open_dir
from .synthetic_block import synthetic_chain

N_BLOCKS = 10_000
FILLER = 4_000
PER_BLOCK_BOUND = 1_024
"""Bytes of traced heap per stored block. Measured at about 870 on CPython
3.14 (the successor ``frozenset`` is about 245 of it), 885 with the full
decode (VNODE-763)."""
DECODE_PEAK_BOUND = 256 * 1_024
"""Transient heap of decoding one block, freed before the next. The codec
decodes each block in full, as Haskell's ``decodeDisk`` does (VNODE-763):
measured at about 62 KB for one of these 4.9 KB blocks (2.7 KB when only the
header was read). It holds no block beyond the one being decoded."""


@pytest.fixture
def traced():
    # The codec decodes each block in full (VNODE-763); its first decode imports
    # and registers the ledger's era decoders once per process. Do that before
    # tracing starts: the bound then measures only what each stored block keeps,
    # and the import's many allocations are not traced. Traced, they slowed
    # every later allocation threefold and took the test past CI's 60 s timeout.
    next(synthetic_chain(1, filler=FILLER, salt=b"warm-up"))
    gc.collect()
    tracemalloc.start()
    try:
        yield
    finally:
        tracemalloc.stop()


def _retained(base: int) -> tuple[int, int]:
    gc.collect()
    cur, peak = tracemalloc.get_traced_memory()
    return cur - base, peak - base


def test_index_only_in_ram(tmp_path: Path, traced: None) -> None:
    tracemalloc.reset_peak()
    base = tracemalloc.get_traced_memory()[0]
    db = open_dir(tmp_path)
    written = 0
    for blk in synthetic_chain(N_BLOCKS, filler=FILLER):
        db.put_block(blk)
        written += len(blk.raw)
    del blk
    retained, peak = _retained(base)
    assert written > 48_000_000
    assert len(db._env.state.rev_map) == N_BLOCKS
    assert retained < N_BLOCKS * PER_BLOCK_BOUND, retained
    assert peak < N_BLOCKS * PER_BLOCK_BOUND + DECODE_PEAK_BOUND, peak
    assert retained < written // 5
    db.close_db()
    del db

    gc.collect()
    base = tracemalloc.get_traced_memory()[0]
    tracemalloc.reset_peak()
    db = open_dir(tmp_path)
    retained, peak = _retained(base)
    assert len(db._env.state.rev_map) == N_BLOCKS
    assert retained < N_BLOCKS * PER_BLOCK_BOUND, retained
    assert peak < N_BLOCKS * PER_BLOCK_BOUND + DECODE_PEAK_BOUND, peak
    db.close_db()
