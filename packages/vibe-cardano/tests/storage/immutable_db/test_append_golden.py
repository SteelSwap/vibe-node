"""Golden append: re-appending every block Haskell wrote must reproduce
Haskell's ``.chunk``, ``.primary`` and ``.secondary`` files byte for byte.

The blocks are streamed from the fixture chunks with the M7.2.1 readers and
decoded with the Cardano adapter, which finds each header's offset and size
in the block bytes itself (it does not copy them from Haskell's secondary
entries). ``append_block`` (``appendBlockImpl``, Impl.hs:498-623) then has to
produce the same CRCs, header offsets/sizes, hashes, backfilled empty slots
and chunk transitions.

The fixture chunks are two contiguous runs, 0-1 and 30380-30382, so each run
is appended into its own DB:

* 0-1 starts from an empty DB at chunk 0 (``mkOpenState ... MustBeNew``).
* 30380-30382 starts from a DB open at chunk 30379 whose tip is the first
  fixture block's predecessor (its hash is the first block's previous hash,
  its block number one less; its slot is put at the end of chunk 30379, which
  only decides how chunk 30379's own index is padded). The first append then
  takes the ``startNewChunk`` path into chunk 30380, as Haskell's did.

Haskell finalised the last fixture chunk of each run (padded its primary
index to the end) when it started the next chunk, whose blocks are not in the
fixture. A stub block in the next chunk makes our DB do the same; the stub's
own chunk is not compared.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.storage.immutable_db import primary
from vibe.cardano.storage.immutable_db.api import Tip
from vibe.cardano.storage.immutable_db.cache import CacheConfig
from vibe.cardano.storage.immutable_db.impl import ImmutableDBImpl

from .haskell_db import CONSECUTIVE_RUNS, PREVIEW_CHUNK_INFO, fixture_bytes, fixture_path, sha256
from .imm_db import (
    StubAwareCodec,
    StubBlock,
    StubHeader,
    decoded_fixture_blocks,
    index_of,
    open_db_at,
)

pytestmark = pytest.mark.golden
CHUNK_SLOTS = PREVIEW_CHUNK_INFO.chunk_size.num_regular_blocks


def open_for_run(
    db_dir: Path, run: tuple[int, ...], cache: CacheConfig | None
) -> ImmutableDBImpl[Any, Any]:
    kwargs: dict[str, Any] = {"codec": StubAwareCodec()}
    if cache is not None:
        kwargs["cache_config"] = cache
    if run[0] == 0:
        return open_db_at(db_dir, **kwargs)
    first = next(decoded_fixture_blocks(run[0]))
    prev = first.header.prev_hash
    predecessor = Tip(
        slot_no=run[0] * CHUNK_SLOTS - 1,
        is_ebb=False,
        block_no=first.header.block_no - 1,
        hash=prev.hash,  # type: ignore[union-attr]
    )
    return open_db_at(db_dir, chunk=run[0] - 1, tip=predecessor, **kwargs)


def append_run(db: ImmutableDBImpl[Any, Any], run: tuple[int, ...]) -> int:
    n = 0
    for chunk in run:
        for block in decoded_fixture_blocks(chunk):
            db.append_block(block)
            n += 1
    return n


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("run", CONSECUTIVE_RUNS, ids=lambda r: f"chunks-{r[0]}-{r[-1]}")
@pytest.mark.parametrize(
    "cache",
    [None, CacheConfig(past_chunks_to_cache=1, expire_unused_after=300)],
    ids=["default-cache", "one-past-chunk"],
)
def test_append_reproduces_haskell_files(
    tmp_path: Path, run: tuple[int, ...], cache: CacheConfig | None
) -> None:
    db = open_for_run(tmp_path, run, cache)
    n = append_run(db, run)
    assert n == sum(len(fixture_bytes(c, "secondary")) // 56 for c in run)
    last = run[-1]

    # Before the next chunk starts, the last chunk's primary index ends at its
    # last filled slot: Haskell's finalised file, unfinalised.
    ours = (tmp_path / f"{last:05d}.primary").read_bytes()
    theirs = primary.decode(last, fixture_bytes(last, "primary"))
    last_filled = primary.last_filled_slot(PREVIEW_CHUNK_INFO, theirs)
    assert last_filled is not None
    assert ours == fixture_bytes(last, "primary")[: 1 + 4 * (last_filled.index + 2)]

    # The tip is the last fixture block.
    tip = db.get_tip()
    assert isinstance(tip, Tip)
    last_block = list(decoded_fixture_blocks(last))[-1]
    assert (tip.slot_no, tip.block_no, tip.hash, tip.is_ebb) == (
        last_block.header.slot,
        last_block.header.block_no,
        last_block.header.hash,
        False,
    )

    db.append_block(StubBlock(StubHeader((last + 1) * CHUNK_SLOTS, 0, b"\x11" * 32)))
    assert index_of(db).check_invariants() is None
    db.close_db()

    for chunk in run:
        for ext in ("chunk", "primary", "secondary"):
            assert file_sha256(tmp_path / f"{chunk:05d}.{ext}") == sha256(
                fixture_path(chunk, ext)
            ), f"{chunk:05d}.{ext}"
