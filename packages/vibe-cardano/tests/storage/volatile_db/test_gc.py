"""Garbage collection: whole files go exactly when Haskell removes them.

``garbageCollectImpl`` (Impl.hs:440-505) deletes a file when every block in
it has a slot **less than** the GC slot (``canGC``, FileInfo.hs:88-97) and it
is not the current file; then it recomputes ``MaxSlotNo`` from the remaining
files. The expected file sets here come from the independent decode of the
Haskell fixture, split 100 blocks per file (files 0-6 full, file 7 current
with 74 blocks).
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from vibe.cardano.network.block import NO_MAX_SLOT_NO, MaxSlotNo
from vibe.cardano.storage.volatile_db.cardano_codec import decode_cardano_disk_block
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file

from .fixture import fixture_bytes, independent_blocks, open_dir

pytestmark = pytest.mark.golden

DATA = fixture_bytes()
EXPECTED, _ = independent_blocks(DATA)
PER_FILE = 100
FILES = {i: EXPECTED[i * PER_FILE : (i + 1) * PER_FILE] for i in range(8)}
CURRENT = 7
MAX_SLOT = {i: max(b.slot for b in bs) for i, bs in FILES.items()}


def _put_all(directory: Path):
    db = open_dir(directory, max_blocks_per_file=mk_blocks_per_file(PER_FILE))
    for b in EXPECTED:
        db.put_block(decode_cardano_disk_block(DATA[b.offset : b.offset + b.size]))
    return db


def _files_on_disk(directory: Path) -> set[int]:
    return {int(p.name[len("blocks-") : -len(".dat")]) for p in directory.iterdir()}


def _expected_kept(gc_slots: list[int]) -> set[int]:
    kept = set(FILES)
    for s in gc_slots:
        kept = {i for i in kept if i == CURRENT or not MAX_SLOT[i] < s}
    return kept


def _check(db, directory: Path, kept: set[int]) -> None:
    assert _files_on_disk(directory) == kept
    live = [b for i in kept for b in FILES[i]]
    gone = [b for i in set(FILES) - kept for b in FILES[i]]
    info = db.get_block_info()
    assert all(info(b.hash) is not None for b in live)
    assert all(info(b.hash) is None for b in gone)
    succ = db.filter_by_predecessor()
    gone_hashes = {b.hash for b in gone}
    for b in EXPECTED:
        assert not (succ(b.prev_hash) & gone_hashes)
        if b in live:
            assert b.hash in succ(b.prev_hash)
    assert db.get_max_slot_no() == MaxSlotNo(max(MAX_SLOT[i] for i in kept))


GC_SLOTS = sorted(
    {MAX_SLOT[i] + d for i in range(CURRENT) for d in (0, 1)}
    | {min(b.slot for b in EXPECTED), 0, MAX_SLOT[CURRENT] + 10**6}
)


@pytest.mark.parametrize("slot", GC_SLOTS)
def test_gc_removes_exactly_the_haskell_files(tmp_path: Path, slot: int) -> None:
    db = _put_all(tmp_path)
    db.garbage_collect(slot)
    kept = _expected_kept([slot])
    _check(db, tmp_path, kept)
    db.close_db()
    # The files are the truth: a reopen sees the same blocks.
    db = open_dir(tmp_path, max_blocks_per_file=mk_blocks_per_file(PER_FILE))
    _check(db, tmp_path, kept)
    db.close_db()


def test_gc_slot_equal_to_max_keeps_the_file(tmp_path: Path) -> None:
    """``latest < slot``, not ``<=``: EBBs share their successor's slot."""
    db = _put_all(tmp_path)
    db.garbage_collect(MAX_SLOT[0])
    assert 0 in _files_on_disk(tmp_path)
    db.garbage_collect(MAX_SLOT[0] + 1)
    assert 0 not in _files_on_disk(tmp_path)
    db.close_db()


def test_increasing_gc_slots(tmp_path: Path) -> None:
    db = _put_all(tmp_path)
    done: list[int] = []
    for s in GC_SLOTS:
        db.garbage_collect(s)
        done.append(s)
        _check(db, tmp_path, _expected_kept(done))
    assert _files_on_disk(tmp_path) == {CURRENT}
    db.close_db()


def test_current_file_is_never_collected(tmp_path: Path) -> None:
    """Even when all its blocks are older than the GC slot (Impl.hs:502-505)."""
    db = _put_all(tmp_path)
    db.garbage_collect(10**12)
    assert _files_on_disk(tmp_path) == {CURRENT}
    assert len(db._env.state.rev_map) == len(FILES[CURRENT])
    assert db.get_max_slot_no() == MaxSlotNo(MAX_SLOT[CURRENT])
    # Appending continues in the same file.
    st = db._env.state
    assert st.write_id == CURRENT
    db.close_db()


def test_gc_of_everything_leaves_no_max_slot(tmp_path: Path) -> None:
    """With 774 blocks per file the first file fills up and an empty current
    file follows; collecting the full one leaves ``NoMaxSlotNo``
    (Impl.hs:481-489).
    """
    db = open_dir(tmp_path, max_blocks_per_file=mk_blocks_per_file(774))
    for b in EXPECTED:
        db.put_block(decode_cardano_disk_block(DATA[b.offset : b.offset + b.size]))
    assert _files_on_disk(tmp_path) == {0, 1}
    db.garbage_collect(max(b.slot for b in EXPECTED) + 1)
    assert _files_on_disk(tmp_path) == {1}
    assert db.get_max_slot_no() == NO_MAX_SLOT_NO
    assert db._env.state.rev_map == {} and db._env.state.succ_map == {}
    db.close_db()


def test_gc_with_nothing_to_collect_changes_nothing(tmp_path: Path) -> None:
    db = _put_all(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    db.garbage_collect(min(MAX_SLOT[i] for i in range(CURRENT)))
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
    db.close_db()


def test_getters_never_see_a_collection_half_done(tmp_path: Path) -> None:
    """A getter that runs while a collection removes files waits for it and
    sees only the state after it. Haskell's getters ``RAWLock.read`` the
    state, which retries while the writer holds the lock (``getterSTM``,
    Impl.hs:605-616).

    The getter thread is started from inside each ``remove_file``; it must
    still be waiting when the removal returns, and must see all of the
    collected files' blocks gone, never a part of them.
    """
    db = _put_all(tmp_path)
    slot = MAX_SLOT[2] + 1  # collects files 0, 1 and 2
    kept = _expected_kept([slot])
    fs = db._env.has_fs
    orig = fs.remove_file
    seen: list[tuple[int, MaxSlotNo]] = []
    threads: list[threading.Thread] = []
    blocked: list[bool] = []

    def getter() -> None:
        info = db.get_block_info()
        indexed = sum(info(b.hash) is not None for b in EXPECTED)
        seen.append((indexed, db.get_max_slot_no()))

    def remove_file(path) -> None:
        orig(path)
        t = threading.Thread(target=getter)
        t.start()
        t.join(0.05)
        blocked.append(t.is_alive())
        threads.append(t)

    fs.remove_file = remove_file  # type: ignore[method-assign]
    db.garbage_collect(slot)
    for t in threads:
        t.join(5)
    assert len(threads) == 3
    assert blocked == [True, True, True]
    after = (sum(len(FILES[i]) for i in kept), MaxSlotNo(max(MAX_SLOT[i] for i in kept)))
    assert seen == [after] * 3
    db.close_db()
