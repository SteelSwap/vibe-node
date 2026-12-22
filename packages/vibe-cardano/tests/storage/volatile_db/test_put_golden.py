"""Golden put: the blocks of the Haskell-written file, put in file order into
an empty VolatileDB, give Haskell's bytes.

With Haskell's 1000 blocks per file the result is one ``blocks-0.dat``
(numbering starts at 0 for an empty DB, State.hs:376-379) identical to
``blocks-6.dat``. With smaller files the blocks split at every
``max_blocks_per_file``-th block, and a file that fills up is followed at once
by an empty next file (``nextFile``, Impl.hs:399 and 572-603).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.volatile_db.cardano_codec import decode_cardano_disk_block
from vibe.cardano.storage.volatile_db.types import BlockAlreadyHere, mk_blocks_per_file

from .fixture import FIXTURE_SHA256, fixture_bytes, independent_blocks, open_dir, sha256

pytestmark = pytest.mark.golden

DATA = fixture_bytes()
EXPECTED, _ = independent_blocks(DATA)


def _blocks() -> list:
    return [decode_cardano_disk_block(DATA[b.offset : b.offset + b.size]) for b in EXPECTED]


def test_reput_is_byte_identical(tmp_path: Path) -> None:
    db = open_dir(tmp_path)
    for blk in _blocks():
        db.put_block(blk)
    db.close_db()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["blocks-0.dat"]
    assert sha256(tmp_path / "blocks-0.dat") == FIXTURE_SHA256


@pytest.mark.parametrize("per_file", [1, 100, 387, 774, 1000])
def test_reput_splits_like_haskell(tmp_path: Path, per_file: int) -> None:
    db = open_dir(tmp_path, max_blocks_per_file=mk_blocks_per_file(per_file))
    for blk in _blocks():
        db.put_block(blk)
    db.close_db()
    n_full, rest = divmod(774, per_file)
    # Every full file is followed by the next one, created empty if no block
    # came after it.
    names = [f"blocks-{i}.dat" for i in range(n_full + 1)]
    assert sorted((p.name for p in tmp_path.iterdir()), key=lambda n: int(n[7:-4])) == names
    for i in range(n_full + 1):
        chunk = EXPECTED[i * per_file : (i + 1) * per_file]
        expected = b"".join(DATA[b.offset : b.offset + b.size] for b in chunk)
        assert (tmp_path / f"blocks-{i}.dat").read_bytes() == expected
    if rest == 0:
        assert (tmp_path / f"blocks-{n_full}.dat").stat().st_size == 0
    # The split files reopen to the same index, appending to the last one.
    db = open_dir(tmp_path, max_blocks_per_file=mk_blocks_per_file(per_file))
    st = db._env.state
    assert len(st.rev_map) == 774
    assert st.write_id == n_full
    joined = b"".join((tmp_path / n).read_bytes() for n in names)
    assert hashlib.sha256(joined).hexdigest() == FIXTURE_SHA256
    db.close_db()


def test_put_is_idempotent(tmp_path: Path) -> None:
    events: list[object] = []
    db = open_dir(tmp_path, tracer=events.append)
    blocks = _blocks()
    for blk in blocks:
        db.put_block(blk)
    for blk in blocks:
        db.put_block(blk)
    assert events == [BlockAlreadyHere(b.hash) for b in EXPECTED]
    assert sha256(tmp_path / "blocks-0.dat") == FIXTURE_SHA256
    db.close_db()


def test_reads_after_put_come_from_the_file(tmp_path: Path) -> None:
    db = open_dir(tmp_path)
    for blk in _blocks():
        db.put_block(blk)
    for b in EXPECTED[::50]:
        raw = db.get_block_component(BlockComponent.GET_RAW_BLOCK, b.hash)
        assert raw == DATA[b.offset : b.offset + b.size]
    db.close_db()
