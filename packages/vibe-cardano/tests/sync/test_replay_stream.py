"""``replay._stream_raw_blocks_from``: the replay's read of the ImmutableDB
since M7.2.7 (was the old store's ``iter_from_blocking``).

``getBlockAtOrAfterPoint`` (ImmutableDB/Impl/Iterator.hs:805-818) finds the
first block at or after the slot, then ``stream`` (Impl/Iterator.hs:119-267)
reads from it inclusive to the tip.

TODO(chaindb-ledgerdb: delete with replay.py).
"""

from __future__ import annotations

import pytest

from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.sync.replay import _stream_raw_blocks_from
from vibe.cardano.testing.chain_blocks import open_immutable_db, synth_chain

CHAIN = synth_chain(5, start_slot=10, slot_step=10)  # slots 10, 20, ..., 50


@pytest.fixture
def db():
    db = open_immutable_db(chunk_size=20)  # three chunks
    for blk in CHAIN:
        db.append_block(decode_cardano_disk_block(blk.raw))
    yield db
    db.close_db()


@pytest.mark.parametrize(
    ("slot", "first"),
    [(0, 0), (10, 0), (11, 1), (20, 1), (25, 2), (50, 4), (51, None)],
)
def test_streams_from_the_first_block_at_or_after_the_slot(db, slot, first) -> None:
    got = list(_stream_raw_blocks_from(db, slot))
    expected = [] if first is None else [b.raw for b in CHAIN[first:]]
    assert got == expected


def test_empty_db_streams_nothing() -> None:
    db = open_immutable_db()
    assert list(_stream_raw_blocks_from(db, 0)) == []
    db.close_db()


def test_closing_the_generator_closes_the_iterator(db) -> None:
    gen = _stream_raw_blocks_from(db, 0)
    assert next(gen) == CHAIN[0].raw
    gen.close()
    # The DB is still usable and a new stream starts afresh.
    assert list(_stream_raw_blocks_from(db, 40)) == [CHAIN[3].raw, CHAIN[4].raw]
