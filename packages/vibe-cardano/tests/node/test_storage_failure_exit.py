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
test_snapshot_runner.py; the ``copyToImmutableDB`` failure reaching the registry
owner: test_impl.py ``test_a_failing_background_thread_reaches_the_registry_owner``);
the legacy ChainDB's copy, the legacy snapshot loop and its fork in the
receive thread went with the legacy boot in M7.6.9d. The legacy block
processors went with ``node/peer_manager.py`` in M7.7.12c: a block-fetch
client hands each fetched block to the ChainDB itself (``addFetchedBlock``),
and a storage failure raised on a connection's thread ends the node through
the static-peer connector's rethrow policy (``consensusRethrowPolicy``,
``static_peers.shuts_down_node``; tested in test_resilience.py).
"""

from __future__ import annotations

import errno
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.node import exit as node_exit
from vibe.cardano.node.db_marker import NoDbMarkerAndNotEmpty
from vibe.cardano.node.exit import ExitReason, is_storage_failure, to_exit_reason
from vibe.cardano.node.recovery import exception_requires_recovery
from vibe.cardano.storage.chain_db.api import ChainDbFailure, LgrDbFailure
from vibe.cardano.storage.fs.api import FsError, FsErrorPath, FsErrorType, MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import IoHasFS
from vibe.cardano.storage.immutable_db import api as imm
from vibe.cardano.storage.volatile_db import api as vol
from vibe.core.resource_registry import ExceptionInLinkedThread

from .test_node import _make_pool_keys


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
        # Raw I/O outside HasFS: in Haskell every IOException is an FsError by
        # the time it gets here (ioHasFS), and fatal.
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
