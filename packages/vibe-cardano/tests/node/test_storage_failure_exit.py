"""A storage failure ends the node, as the Haskell ChainDB's background runners do (VNODE-711).

Haskell's ChainDB runs ``addBlockRunner``, ``copyToImmutableDBRunner`` and
``snapshotRunner`` as ``forkLinkedThread``s of its registry
(ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Background.hs:107-143``)
and none of them catches anything: ``addBlockRunner``'s ``bracketOnError``
only fails the waiting caller and rethrows (Background.hs:684-719),
``copyToImmutableDB`` lets the ``appendBlock`` failure out so "that we shut
down the node and that the next time we start, validation will be enabled"
(Background.hs:196-202), and ``snapshotRunner`` calls ``copyToImmutableDB``
then ``writeSnapshots`` with no handler (Background.hs:365-394). The forger
stores its block through the same runner (``addBlockAsync``,
NodeKernel/Forge.hs:279-300), so a failed write ends the node there too.

The exception is the one the M7.0.14 power-loss run saw on the VolatileDB
write: ``ENOTCONN`` raised by the file system, wrapped by ``HasFS`` as
Haskell's ``rethrowFsError`` (fs-api ``System/FS/IO.hs:105-116``) wraps it.

The ported runners are tested in ``storage/chain_db`` (``snapshotRunner``:
test_snapshot_runner.py); the legacy snapshot loop and its fork in the
receive thread went with the legacy boot in M7.6.9d. The legacy block
processors, which now only hand fetched blocks to the ported ChainDB, lost
their catch-all in M7.6.9d step 2: any exception ends them, and so the node.
"""

from __future__ import annotations

import asyncio
import errno
import hashlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node import exit as node_exit
from vibe.cardano.node.config import NodeConfig, PeerAddress
from vibe.cardano.node.db_marker import NoDbMarkerAndNotEmpty
from vibe.cardano.node.exit import ExitReason, is_storage_failure, to_exit_reason
from vibe.cardano.node.peer_manager import PeerManager, _FetchedBlock, _PeerConnection
from vibe.cardano.node.recovery import exception_requires_recovery
from vibe.cardano.storage.chain_db.api import ChainDbFailure, LgrDbFailure
from vibe.cardano.storage.chaindb import ChainDB
from vibe.cardano.storage.fs.api import FsError, FsErrorPath, FsErrorType, MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import IoHasFS
from vibe.cardano.storage.immutable_db import api as imm
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.storage.volatile_db import api as vol
from vibe.cardano.testing.chain_blocks import (
    add,
    add_inline,
    open_immutable_db,
    open_volatile_db,
    synth_block,
)
from vibe.core.resource_registry import ExceptionInLinkedThread

from .test_node import _make_pool_keys

MAGIC = 42


def _fs_error_from_os(code: int, text: str) -> FsError:
    """The ``FsError`` ``HasFS`` raises for an ``OSError`` with ``code`` (``rethrowFsError``)."""
    fs = IoHasFS(MountPoint("/db"))
    try:
        with fs._rethrow(mk_fs_path(["volatile", "blocks-0.dat"])):
            raise OSError(code, text)
    except FsError as e:
        return e
    raise AssertionError("rethrow did not raise")  # pragma: no cover


def _enotconn() -> FsError:
    """The M7.0.14 failure: LazyFS's FUSE mount gone during a block write."""
    return _fs_error_from_os(errno.ENOTCONN, "Transport endpoint is not connected")


# ---------------------------------------------------------------------------
# The exit reason of the failure (E1, E2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "fs_type", "reason", "recovery"),
    [
        # ENOTCONN: errnoToIOError gives InvalidArgument, ioToFsErrorType
        # FsInvalidArgument (Types.hs:440-459), fsError DatabaseCorruption
        # (Exit.hs:140-144); exceptionRequiresRecovery holds
        # (Recovery.hs:66-74), so no clean marker and ValidateAll next time.
        (
            errno.ENOTCONN,
            FsErrorType.FS_INVALID_ARGUMENT,
            ExitReason.DATABASE_CORRUPTION,
            True,
        ),
        (errno.EIO, FsErrorType.FS_OTHER, ExitReason.DATABASE_CORRUPTION, True),
        # ENOSPC and EACCES: DiskFull and InsufficientPermissions. Haskell
        # still exits 1, but exceptionRequiresRecovery is True only for
        # DatabaseCorruption (Recovery.hs:72-74), so it writes clean.
        (errno.ENOSPC, FsErrorType.FS_DEVICE_FULL, ExitReason.DISK_FULL, False),
        (
            errno.EACCES,
            FsErrorType.FS_INSUFFICIENT_PERMISSIONS,
            ExitReason.INSUFFICIENT_PERMISSIONS,
            False,
        ),
    ],
)
def test_a_linked_runner_fs_error_is_classified_as_haskell_does(
    code: int, fs_type: FsErrorType, reason: ExitReason, recovery: bool
) -> None:
    err = _fs_error_from_os(code, "x")
    assert err.fs_error_type is fs_type
    linked = ExceptionInLinkedThread("ChainDB.addBlockRunner", err)
    assert to_exit_reason(linked) is reason
    assert exception_requires_recovery(linked) is recovery
    assert is_storage_failure(err)
    assert is_storage_failure(linked)


def _fs_kind(kind: FsErrorType) -> FsError:
    return FsError(kind, FsErrorPath(None, mk_fs_path(["x"])), "x", None, False)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (_enotconn(), True),
        (ChainDbFailure("x"), True),
        (LgrDbFailure(_fs_kind(FsErrorType.FS_DEVICE_FULL)), True),
        (vol.FileSystemError(_enotconn()), True),
        (imm.FileSystemError(_enotconn()), True),
        (imm.InvalidFileError("00001.chunk", "crc"), True),
        # The legacy ChainDB's and LedgerDB's raw I/O: in Haskell every
        # IOException is an FsError by the time it gets here (ioHasFS), and fatal.
        (OSError(errno.EIO, "Input/output error"), True),
        (OSError(errno.ENOTCONN, "Transport endpoint is not connected"), True),
        (ValueError("bug"), False),
        (RuntimeError("bug"), False),
        (imm.ClosedDBError(), False),  # ApiMisuse: Other (Exit.hs:127-129)
        (vol.ClosedDBError(None), False),  # ApiMisuse: Other (Exit.hs:118-121)
        (KeyboardInterrupt(), False),  # Killed
        (NoDbMarkerAndNotEmpty("/db/protocolMagicId"), False),  # WrongDatabase
        # ApiMisuse: Other (Exit.hs:127-129).
        (
            imm.AppendBlockNotNewerThanTipError(new_block=RealPoint(1, b"\x01" * 32), tip=ORIGIN),
            False,
        ),
    ],
)
def test_is_storage_failure_table(error: BaseException, expected: bool) -> None:
    assert is_storage_failure(error) is expected


def test_is_storage_failure_is_exported() -> None:
    assert "is_storage_failure" in node_exit.__all__


# ---------------------------------------------------------------------------
# The block processors (stand-ins for addBlockRunner)
# ---------------------------------------------------------------------------


class _Blk:
    """A fetched block: only its header fields are read on the way to the ChainDB."""

    def __init__(self, slot: int) -> None:
        self.slot = slot
        self.era_index = CardanoEra.CONWAY

    def get_header_fields(self) -> Any:
        h = hashlib.blake2b(self.slot.to_bytes(8, "big"), digest_size=32).digest()
        return SimpleNamespace(slot=self.slot, block_no=self.slot, hash=h)


class _ChainDb:
    """The connection's ``addFetchedBlock``: raises the queued exceptions in turn, then queues."""

    def __init__(self, *errors: BaseException, on_call: Any = None) -> None:
        self.errors = list(errors)
        self.calls = 0
        self.on_call = on_call

    async def add(self, _point: Any, _blk: Any) -> None:
        self.calls += 1
        if self.on_call is not None:
            self.on_call(self.calls)
        if self.errors:
            raise self.errors.pop(0)


_DB = _ChainDb()


def _fetched(slot: int = 10, chain_db: _ChainDb = _DB) -> _FetchedBlock:
    return _FetchedBlock(_Blk(slot), chain_db.add)


def _pm(*, producer: bool = False, fork_linked_task: Any = None) -> PeerManager:
    keys = _make_pool_keys() if producer else None
    cfg = NodeConfig(network_magic=MAGIC, pool_keys=keys)
    if fork_linked_task is None:
        return PeerManager(cfg)
    return PeerManager(cfg, fork_linked_task=fork_linked_task)


async def test_the_shared_processor_lets_a_storage_failure_out() -> None:
    """Today it logged "Block process error" and kept reading the queue."""
    err = _enotconn()
    pm = _pm()
    _, blocks = pm._ensure_shared_queues()
    await blocks.put(_fetched(chain_db=_ChainDb(err)))
    with pytest.raises(FsError) as ei:
        await asyncio.wait_for(pm._shared_block_processor(asyncio.Event()), 5)
    assert ei.value is err


async def test_the_shared_processor_lets_a_raw_os_error_out() -> None:
    err = OSError(errno.EIO, "Input/output error")
    pm = _pm()
    _, blocks = pm._ensure_shared_queues()
    await blocks.put(_fetched(chain_db=_ChainDb(err)))
    with pytest.raises(OSError) as ei:
        await asyncio.wait_for(pm._shared_block_processor(asyncio.Event()), 5)
    assert ei.value is err


async def test_the_shared_processor_catches_nothing_else_either() -> None:
    """M7.6.9d deleted the legacy catch-all: a non-storage error is not logged and
    dropped any more, it ends the processor (a linked task: the node).
    """
    chain_db = _ChainDb(ValueError("not a storage failure"))
    pm = _pm()
    _, blocks = pm._ensure_shared_queues()
    await blocks.put(_fetched(10, chain_db))
    await blocks.put(_fetched(11, chain_db))
    with pytest.raises(ValueError, match="not a storage failure"):
        await asyncio.wait_for(pm._shared_block_processor(asyncio.Event()), 5)
    assert chain_db.calls == 1


async def test_the_inline_processor_lets_a_storage_failure_out() -> None:
    err = _enotconn()
    pm = _pm(producer=True)
    queue: asyncio.Queue = asyncio.Queue()
    await queue.put(_fetched(chain_db=_ChainDb(err)))
    with pytest.raises(FsError) as ei:
        await asyncio.wait_for(pm._inline_block_processor(queue, asyncio.Event()), 5)
    assert ei.value is err


async def test_process_block_inline_lets_a_storage_failure_out() -> None:
    pm = _pm(producer=True)
    with pytest.raises(FsError):
        await pm._process_block_inline(_fetched(chain_db=_ChainDb(_enotconn())), [0])


async def test_the_inline_processor_drain_lets_a_storage_failure_out() -> None:
    """A failure while storing the blocks left on cancel replaces the cancellation."""
    pm = _pm(producer=True)
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(pm._inline_block_processor(queue, asyncio.Event()))
    await asyncio.sleep(0.05)
    await queue.put(_fetched(chain_db=_ChainDb(_enotconn())))
    task.cancel()
    with pytest.raises(FsError):
        await task


async def test_process_block_inline_catches_nothing_else_either() -> None:
    pm = _pm(producer=True)
    with pytest.raises(ValueError, match="not a storage failure"):
        await pm._process_block_inline(
            _fetched(chain_db=_ChainDb(ValueError("not a storage failure"))), [0]
        )


# ---------------------------------------------------------------------------
# The processors are linked tasks (KERN-1, in part)
# ---------------------------------------------------------------------------


class _RecordingFork:
    def __init__(self) -> None:
        self.forked: list[tuple[str, Any]] = []

    def __call__(self, label: str, coro: Any) -> asyncio.Task:
        self.forked.append((label, coro))
        return asyncio.get_running_loop().create_task(coro, name=label)


async def test_the_shared_processor_is_forked_as_the_linked_add_block_runner() -> None:
    fork = _RecordingFork()
    pm = _pm(fork_linked_task=fork)
    pm._ensure_shared_queues()
    stop = asyncio.Event()
    task = pm._start_shared_block_processor(stop)
    assert pm._processor_task is task
    [(label, coro)] = fork.forked
    # Background.hs:108-110: the label of addBlockRunner's linked thread.
    assert label == "ChainDB.addBlockRunner"
    # The processor itself, not run_miniprotocol's logging wrapper.
    assert coro.__qualname__ == "PeerManager._shared_block_processor"
    stop.set()
    await asyncio.wait_for(task, 5)


async def test_the_inline_processor_is_forked_linked_and_kept_on_the_peer() -> None:
    fork = _RecordingFork()
    pm = _pm(producer=True, fork_linked_task=fork)
    peer = _PeerConnection(address=PeerAddress(host="127.0.0.1", port=3001))
    stop = asyncio.Event()
    task = pm._start_inline_block_processor(peer, asyncio.Queue(), stop)
    [(label, coro)] = fork.forked
    assert label == "ChainDB.addBlockRunner.inline-127.0.0.1:3001"
    assert coro.__qualname__ == "PeerManager._inline_block_processor"
    # Disconnecting the peer still cancels it.
    assert peer.protocol_tasks == [task]
    stop.set()
    await asyncio.wait_for(task, 5)


async def test_without_a_registry_the_processor_failure_stays_on_its_task() -> None:
    """Tools and unit tests build a bare PeerManager: a plain task, no logging wrapper."""
    err = _enotconn()
    pm = _pm()
    _, blocks = pm._ensure_shared_queues()
    await blocks.put(_fetched(chain_db=_ChainDb(err)))
    task = pm._start_shared_block_processor(asyncio.Event())
    with pytest.raises(FsError):
        await asyncio.wait_for(task, 5)


# ---------------------------------------------------------------------------
# The copy to the ImmutableDB (stand-in for copyToImmutableDB)
# ---------------------------------------------------------------------------

K = 2


def _chain_db(tmp_path: Path) -> tuple[ChainDB, Any]:
    # The Haskell-format ImmutableDB the node runs (M7.2.7).
    imm_db = open_immutable_db(tmp_path / "immutable", chunk_size=432_000)
    vol_db = open_volatile_db(tmp_path / "volatile")
    return ChainDB(imm_db, vol_db, LedgerDB(k=K), k=K), imm_db


def _failing_append(error: BaseException) -> Any:
    # The ported appendBlock is synchronous (ImmutableDB/Impl.hs:498-623).
    def append_block(_blk: Any) -> None:
        raise error

    return append_block


def _blocks(n: int) -> list[Any]:
    blocks, prev = [], None
    for i in range(n):
        blk = synth_block(i + 1, i, prev, salt="fserror")
        blocks.append(blk)
        prev = blk.hash
    return blocks


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        # ENOTCONN is FsInvalidArgument, DatabaseCorruption (Exit.hs:140-144).
        (imm.FileSystemError(fs_error=_enotconn()), ExitReason.DATABASE_CORRUPTION),
        (
            imm.FileSystemError(fs_error=_fs_error_from_os(errno.ENOSPC, "No space left")),
            ExitReason.DISK_FULL,
        ),
    ],
    ids=["fs-error", "fs-error-disk-full"],
)
def test_a_failed_chunk_append_fails_add_block_inline(
    tmp_path: Path, error: BaseException, reason: ExitReason
) -> None:
    """Background.hs:196-202: the ``appendBlock`` failure is not caught. The
    ported ImmutableDB wraps its I/O errors in ``FileSystemError`` (API.hs:396),
    a storage failure whose exit reason is the ``FsError``'s (``toExitReason``,
    cardano-node Exit.hs:96-139): not ``Other``, so the node writes no
    ``clean`` marker and validates everything at the next start.

    A raw ``OSError`` can no longer reach this path: the port wraps every
    file-system call (the old ``raw-os-error`` case, which the legacy store
    could raise, is dropped).
    """
    chain_db, imm_db = _chain_db(tmp_path)
    imm_db.append_block = _failing_append(error)  # type: ignore[method-assign]
    blocks = _blocks(K + 1)
    for blk in blocks[:K]:
        assert add_inline(chain_db, blk).adopted
    # Block number K puts the tip k+1 past Origin: the first copy runs, and fails.
    with pytest.raises(type(error)) as ei:
        add_inline(chain_db, blocks[K])
    assert ei.value is error
    assert is_storage_failure(error)
    assert to_exit_reason(error) is reason
    assert to_exit_reason(error) is not ExitReason.OTHER
    chain_db.close()


def test_a_failed_chunk_append_reaches_the_add_block_caller(tmp_path: Path) -> None:
    """Through the ChainSel runner the class survives: add_block re-raises ``entry.error``."""
    err = _enotconn()
    chain_db, imm_db = _chain_db(tmp_path)
    imm_db.append_block = _failing_append(err)  # type: ignore[method-assign]
    chain_db.start_chain_sel_runner()
    try:
        blocks = _blocks(K + 1)
        for blk in blocks[:K]:
            assert add(chain_db, blk).adopted
        with pytest.raises(FsError) as ei:
            add(chain_db, blocks[K])
        assert ei.value is err
    finally:
        chain_db.stop_chain_sel_runner()
        chain_db.close()


def test_advance_immutable_lets_a_storage_failure_out(tmp_path: Path) -> None:
    err = _enotconn()
    chain_db, imm_db = _chain_db(tmp_path)
    blocks = _blocks(K)
    for blk in blocks:
        assert add_inline(chain_db, blk).adopted
    imm_db.append_block = _failing_append(err)  # type: ignore[method-assign]
    with pytest.raises(FsError) as ei:
        asyncio.run(chain_db.advance_immutable(blocks[-1].slot))
    assert ei.value is err
    chain_db.close()


def test_the_copy_legacy_catch_all_still_skips_a_not_newer_append(tmp_path: Path) -> None:
    """``AppendBlockNotNewerThanTipError`` keeps the debug skip (STOR-IV-1, M7.6.7)."""
    chain_db, imm_db = _chain_db(tmp_path)
    imm_db.append_block = _failing_append(  # type: ignore[method-assign]
        imm.AppendBlockNotNewerThanTipError(new_block=RealPoint(1, b"\x01" * 32), tip=ORIGIN)
    )
    for blk in _blocks(K + 3):
        assert add_inline(chain_db, blk).adopted
    assert asyncio.run(chain_db.advance_immutable(1)) == 0
    chain_db.close()


# ---------------------------------------------------------------------------
# The forge loop (the forged block goes through addBlockAsync in Haskell)
# ---------------------------------------------------------------------------


def _run_forge_loop_until_store(error: BaseException) -> tuple[BaseException | None, int]:
    """The real loop over a fake ChainDB whose ``addBlockAsync`` raises ``error``."""
    from .forge_harness import FakeChainDb, run_loop

    stores = [0]

    class _Failing(FakeChainDb):
        async def add_block_async(self, punish: Any, blk: Any) -> Any:
            stores[0] += 1
            raise error

    run = run_loop(_make_pool_keys(), chain_db=lambda clock: _Failing(clock), slots=4)
    return run.raised, stores[0]


def test_the_forge_loop_lets_a_storage_failure_out() -> None:
    """Today it logged "Failed to forge block" and forged on."""
    err = _enotconn()
    raised, stores = _run_forge_loop_until_store(err)
    assert raised is err
    assert stores == 1


def test_the_forge_loop_legacy_catch_all_still_logs_other_errors() -> None:
    raised, stores = _run_forge_loop_until_store(ValueError("not a storage failure"))
    assert raised is None
    assert stores >= 2  # it went on to the next elected slot
