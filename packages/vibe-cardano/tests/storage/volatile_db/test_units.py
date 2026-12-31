"""Unit tests of the VolatileDB modules: file names, ``FileInfo``, ``Index``,
the map-of-set helpers, the RAW lock, the derived API functions, snapshots,
and the error paths that close the DB (Impl/State.hs ``modifyOpenState`` and
``withOpenState``), using :class:`~vibe.cardano.testing.fakes.fs.SimHasFS`
to inject file-system failures.
"""

from __future__ import annotations

import threading
import time

import pytest

from vibe.cardano.network.block import GENESIS_HASH, NO_MAX_SLOT_NO, BlockHash, MaxSlotNo
from vibe.cardano.storage.fs.api import FsError, FsErrorType, FsPath, mk_fs_path
from vibe.cardano.storage.immutable_db.api import BlockComponent, GetApply, GetPure
from vibe.cardano.storage.volatile_db import api
from vibe.cardano.storage.volatile_db import file_info as FileInfo
from vibe.cardano.storage.volatile_db import index as Index
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import (
    DEFAULT_MAX_BLOCKS_PER_FILE,
    VolatileDbArgs,
    open_db,
)
from vibe.cardano.storage.volatile_db.state import RAWLock
from vibe.cardano.storage.volatile_db.types import (
    BlockValidationPolicy,
    DBAlreadyClosed,
    DBClosed,
    mk_blocks_per_file,
)
from vibe.cardano.storage.volatile_db.util import (
    delete_map_set,
    file_path,
    find_last_fd,
    insert_map_set,
    parse_all_fds,
    parse_fd,
)
from vibe.cardano.testing.fakes.fs import SimHasFS

from .synthetic_block import synthetic_block, synthetic_chain

# ---------------------------------------------------------------------------
# Util.hs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "fid"),
    [
        ("blocks-6.dat", 6),
        ("blocks-100.dat", 100),
        ("x-42.dat", 42),
        ("42.dat", 42),
        ("blocks-6", 6),
        ("blocks-6.dat.bak", 6),
        ("blocks-0x1A.dat", 26),
        ("blocks-0o17.dat", 15),
        ("blocks-(7).dat", 7),
        ("blocks-( (7) ).dat", 7),
        ("blocks- 7 .dat", 7),
        ("blocks-.dat", None),
        ("blocks-1e3.dat", None),
        ("blocks-+5.dat", None),
        ("blocks-1_0.dat", None),
        ("blocks-\u0663.dat", None),  # a non-ASCII digit
        (".hidden", None),
        ("lock", None),
    ],
)
def test_parse_fd(name: str, fid: int | None) -> None:
    """``parseFd`` (Util.hs:45-56): ``readMaybe`` of the text between the last
    ``-`` and the first ``.``.
    """
    assert parse_fd(mk_fs_path([name])) == fid


def test_parse_fd_wraps_like_int() -> None:
    assert parse_fd(mk_fs_path([f"blocks-{2**64 + 3}.dat"])) == 3
    assert parse_fd(mk_fs_path([f"blocks-{2**63}.dat"])) == -(2**63)


def test_parse_all_fds_orders_numerically() -> None:
    paths = [mk_fs_path([n]) for n in ("blocks-100.dat", "blocks-20.dat", "x", "blocks-3.dat")]
    valid, invalid = parse_all_fds(paths)
    assert [fid for fid, _ in valid] == [3, 20, 100]
    assert invalid == [mk_fs_path(["x"])]
    assert find_last_fd(paths) == (100, [mk_fs_path(["x"])])
    assert file_path(20) == mk_fs_path(["blocks-20.dat"])


def test_map_set_helpers() -> None:
    m: dict[str, frozenset[int]] = {}
    insert_map_set("a", 1, m)
    insert_map_set("a", 2, m)
    held = m["a"]
    delete_map_set("a", 1, m)
    assert m == {"a": frozenset({2})} and held == frozenset({1, 2})
    delete_map_set("a", 2, m)
    delete_map_set("b", 1, m)
    assert m == {}


# ---------------------------------------------------------------------------
# FileInfo.hs, Index.hs, Types.hs
# ---------------------------------------------------------------------------


def test_file_info() -> None:
    fi = FileInfo.empty()
    assert FileInfo.can_gc(fi, 0)
    FileInfo.add_block(10, b"a", fi)
    FileInfo.add_block(5, b"b", fi)
    FileInfo.add_block(5, b"b", fi)
    assert fi.max_slot_no == MaxSlotNo(10) and fi.hashes == {b"a", b"b"}
    assert not FileInfo.can_gc(fi, 10) and FileInfo.can_gc(fi, 11)
    assert FileInfo.is_full(mk_blocks_per_file(2), fi)
    assert not FileInfo.is_full(mk_blocks_per_file(3), fi)
    assert FileInfo.max_slot_no_in_files([]) == NO_MAX_SLOT_NO
    assert FileInfo.max_slot_no_in_files([FileInfo.empty(), fi]) == MaxSlotNo(10)


def test_index_is_persistent() -> None:
    a = Index.insert(3, FileInfo.empty(), Index.empty())
    b = Index.insert(10, FileInfo.empty(), a)
    assert [fid for fid, _ in Index.to_asc_list(b)] == [3, 10]
    assert [fid for fid, _ in Index.to_asc_list(a)] == [3]
    assert Index.last_file(b)[0] == 10 and Index.last_file(Index.empty()) is None
    assert Index.lookup(3, Index.delete(3, b)) is None and Index.lookup(3, b) is not None


def test_blocks_per_file_and_defaults() -> None:
    with pytest.raises(ValueError, match="positive"):
        mk_blocks_per_file(0)
    assert DEFAULT_MAX_BLOCKS_PER_FILE.un_blocks_per_file == 1000
    args = VolatileDbArgs(check_integrity=bool, codec=CardanoVolatileCodec(), has_fs=SimHasFS())
    assert args.validation_policy is BlockValidationPolicy.NO_VALIDATION
    assert args.max_blocks_per_file == DEFAULT_MAX_BLOCKS_PER_FILE


# ---------------------------------------------------------------------------
# RAWLock
# ---------------------------------------------------------------------------


def test_raw_lock_append_runs_with_readers_writer_excludes() -> None:
    lock = RAWLock()
    log: list[str] = []
    done = threading.Event()

    def writer() -> None:
        lock.with_write_access(lambda: log.append("write"))
        done.set()

    def reader() -> threading.Thread:
        # an appender does not wait for readers
        lock.with_append_access(lambda: log.append("append"))
        t = threading.Thread(target=writer)
        t.start()
        time.sleep(0.05)
        assert not done.is_set()  # the writer waits for the reader
        log.append("read-done")
        return t

    t = lock.with_read_access(reader)
    t.join(5)
    assert log == ["append", "read-done", "write"]


# ---------------------------------------------------------------------------
# The DB over the simulated file system
# ---------------------------------------------------------------------------


def _sim_db(fs: SimHasFS, per_file: int = 1000, **kw):
    events: list[object] = []
    db = open_db(
        VolatileDbArgs(
            check_integrity=kw.pop("check", lambda b: True),
            codec=CardanoVolatileCodec(),
            has_fs=fs,
            max_blocks_per_file=mk_blocks_per_file(per_file),
            tracer=events.append,
            **kw,
        )
    )
    return db, events


def test_empty_db_starts_file_zero() -> None:
    fs = SimHasFS()
    db, _ = _sim_db(fs)
    assert ("blocks-0.dat",) in fs.files
    assert db.get_max_slot_no() == NO_MAX_SLOT_NO
    assert db.get_block_component(BlockComponent.GET_HASH, b"\x00" * 32) is None


def test_rotation_and_components() -> None:
    fs = SimHasFS()
    db, _ = _sim_db(fs, per_file=3)
    blocks = list(synthetic_chain(7))
    for b in blocks:
        db.put_block(b)
    assert sorted(fs.files) == [(f"blocks-{i}.dat",) for i in range(3)]
    assert bytes(fs.files[("blocks-1.dat",)]) == b"".join(b.raw for b in blocks[3:6])
    h = blocks[4].header.hash
    pair = GetApply(
        GetApply(GetPure(lambda s: lambda n: (s, n)), BlockComponent.GET_SLOT),
        BlockComponent.GET_BLOCK_SIZE,
    )
    assert db.get_block_component(pair, h) == (blocks[4].header.slot, len(blocks[4].raw))
    assert db.get_block_component(BlockComponent.GET_NESTED_CTXT, h).disk_tag == 7
    assert db.get_max_slot_no() == MaxSlotNo(blocks[-1].header.slot)


def test_genesis_predecessor_and_derived_functions() -> None:
    db, _ = _sim_db(SimHasFS())
    first, second = list(synthetic_chain(2))
    db.put_block(first)
    db.put_block(second)
    assert first.header.prev_hash == GENESIS_HASH
    assert db.filter_by_predecessor()(GENESIS_HASH) == frozenset({first.header.hash})
    assert db.filter_by_predecessor()(BlockHash(first.header.hash)) == {second.header.hash}
    assert api.get_is_member(db)(second.header.hash)
    assert not api.get_is_member(db)(b"\x01" * 32)
    assert api.get_predecessor(db)(second.header.hash) == BlockHash(first.header.hash)
    assert api.get_predecessor(db)(b"\x01" * 32) is None
    raw = api.get_known_block_component(db, BlockComponent.GET_RAW_BLOCK, first.header.hash)
    assert raw == first.raw
    with pytest.raises(api.MissingBlockError):
        api.get_known_block_component(db, BlockComponent.GET_RAW_BLOCK, b"\x01" * 32)


def test_getters_return_snapshots() -> None:
    """``getBlockInfo``/``filterByPredecessor`` are ``STM (a -> b)``: the
    function sees the state at the time it was taken (Impl.hs:545-559).
    """
    db, _ = _sim_db(SimHasFS(), per_file=2)
    blocks = list(synthetic_chain(5))
    db.put_block(blocks[0])
    info, succ = db.get_block_info(), db.filter_by_predecessor()
    for b in blocks[1:]:
        db.put_block(b)
    assert info(blocks[1].header.hash) is None
    assert succ(BlockHash(blocks[0].header.hash)) == frozenset()
    info2 = db.get_block_info()
    db.garbage_collect(blocks[-1].header.slot + 1)  # removes files 0 and 1
    assert info2(blocks[0].header.hash) is not None
    assert db.get_block_info()(blocks[0].header.hash) is None


def test_with_db_closes() -> None:
    fs = SimHasFS()
    with api.with_db(lambda: _sim_db(fs)[0]) as db:
        db.put_block(synthetic_block(1, 0, None))
    with pytest.raises(api.ClosedDBError):
        db.get_max_slot_no()


def test_close_twice_traces() -> None:
    db, events = _sim_db(SimHasFS())
    db.close_db()
    db.close_db()
    assert events == [DBClosed(), DBAlreadyClosed()]
    for call in (
        db.get_max_slot_no,
        db.get_block_info,
        db.filter_by_predecessor,
        lambda: db.put_block(synthetic_block(1, 0, None)),
        lambda: db.garbage_collect(1),
        lambda: db.get_block_component(BlockComponent.GET_HASH, b"\x00" * 32),
    ):
        with pytest.raises(api.ClosedDBError) as ei:
            call()
        assert ei.value.cause is None


def _failing(op: str, after: int = 0):
    count = {"n": 0}

    def errors(name: str, _path: FsPath) -> FsErrorType | None:
        if name == op:
            count["n"] += 1
            if count["n"] > after:
                return FsErrorType.FS_DEVICE_FULL
        return None

    return errors


def test_write_failure_closes_the_db_and_reopen_recovers() -> None:
    """An exception while appending closes the DB; the cause is kept
    (State.hs:157-173). The files are the truth: a reopen sees what was written.
    """
    fs = SimHasFS(errors=_failing("h_put_some", after=2))
    db, _ = _sim_db(fs)
    blocks = list(synthetic_chain(4))
    db.put_block(blocks[0])
    db.put_block(blocks[1])
    with pytest.raises(api.FileSystemError) as ei:
        db.put_block(blocks[2])
    assert ei.value.fs_error.fs_error_type is FsErrorType.FS_DEVICE_FULL
    with pytest.raises(api.ClosedDBError) as closed:
        db.get_block_info()
    assert isinstance(closed.value.cause, FsError)
    with pytest.raises(api.ClosedDBError):
        db.close_db()  # the poisoned lock
    fs._errors = None
    db2, events = _sim_db(fs)
    assert events == []
    assert set(db2._env.state.rev_map) == {b.header.hash for b in blocks[:2]}


def test_next_file_must_be_new() -> None:
    """``nextFile`` opens ``AppendMode MustBeNew`` (Impl.hs:586-591): a stray
    next file closes the DB instead of being appended to.
    """
    fs = SimHasFS()
    db, _ = _sim_db(fs, per_file=1)
    fs.files[("blocks-1.dat",)] = bytearray()
    with pytest.raises(api.FileSystemError) as ei:
        db.put_block(synthetic_block(1, 0, None))
    assert ei.value.fs_error.fs_error_type is FsErrorType.FS_RESOURCE_ALREADY_EXIST
    with pytest.raises(api.ClosedDBError):
        db.get_max_slot_no()


def test_read_of_a_corrupted_block_closes_the_db() -> None:
    """A block that no longer decodes raises ``ParseError`` and closes the DB
    (``throwParseErrors``, Impl.hs:336-358; ``withOpenState``, State.hs:281-288).
    """
    fs = SimHasFS()
    db, _ = _sim_db(fs)
    blk = synthetic_block(1, 0, None)
    db.put_block(blk)
    fs.files[("blocks-0.dat",)][0] = 0xFF
    assert db.get_block_component(BlockComponent.GET_RAW_BLOCK, blk.header.hash)[0] == 0xFF
    with pytest.raises(api.ParseError) as ei:
        db.get_block_component(BlockComponent.GET_BLOCK, blk.header.hash)
    assert ei.value.point.hash == blk.header.hash
    with pytest.raises(api.ClosedDBError) as closed:
        db.get_max_slot_no()
    assert isinstance(closed.value.cause, api.ParseError)


def test_verified_block_failing_the_check_closes_the_db() -> None:
    db, _ = _sim_db(SimHasFS(), check=lambda b: False)
    blk = synthetic_block(1, 0, None)
    db.put_block(blk)
    assert db.get_block_component(BlockComponent.GET_BLOCK, blk.header.hash).raw == blk.raw
    with pytest.raises(api.CorruptBlockError):
        db.get_block_component(BlockComponent.GET_VERIFIED_BLOCK, blk.header.hash)
    with pytest.raises(api.ClosedDBError):
        db.get_max_slot_no()


def test_read_failure_of_a_missing_file_closes_the_db() -> None:
    fs = SimHasFS()
    db, _ = _sim_db(fs)
    blk = synthetic_block(1, 0, None)
    db.put_block(blk)
    fs.files[("blocks-0.dat",)] = fs.files[("blocks-0.dat",)][:10]
    with pytest.raises(api.FileSystemError):
        db.get_block_component(BlockComponent.GET_RAW_BLOCK, blk.header.hash)
    with pytest.raises(api.ClosedDBError):
        db.get_max_slot_no()


def test_gc_removal_failure_closes_the_db() -> None:
    fs = SimHasFS(errors=_failing("remove_file"))
    db, _ = _sim_db(fs, per_file=1)
    blocks = list(synthetic_chain(3))
    for b in blocks:
        db.put_block(b)
    with pytest.raises(api.FileSystemError):
        db.garbage_collect(blocks[-1].header.slot + 1)
    with pytest.raises(api.ClosedDBError):
        db.get_max_slot_no()
