"""The run shell in a real process: markers, lock, signals and linked-thread crashes.

Each test starts ``run_shell_stub.py``: the production shell
(``vibe.cardano.node.run.run_shell``) with a stub ChainDB and stub threads.
The Haskell behaviour being reproduced:

* ``stdWithCheckedDB`` (Node.hs:822-848): marker check, then the lock, then
  ``runWithCheckedDB``;
* ``runWithCheckedDB`` (Recovery.hs:93-143): ``clean`` is removed once the
  ChainDB is open and written back on any exception except a corruption;
* ``maybeValidateAll`` (Node.hs:516-522): no ``clean`` at start-up opens the
  ChainDB with ``ValidateAllChunks``/``ValidateAll``;
* ``installSigTermHandler`` (TopLevel.hs:100-121): ``SIGTERM`` ends the node
  with ``ExitSuccess``;
* ``forkLinkedThread``: a crashed thread ends the process with status 1;
  a linked asyncio task (``NodeThreads.fork_linked_task``, the block
  processors' fork) too, so a storage ``FsError`` in it ends the node as one
  in a ChainDB runner does in Haskell (Storage/ChainDB/Impl/
  Background.hs:107-143, VNODE-711).

* GHC's masking of the exit path: a signal while the node ends, a thread
  failing while it stops, or a ChainDB close error, cannot replace the
  exception that ended the node.

``test_haskell_clean_marker_lifecycle`` hands one directory back and forth
between this stub and cardano-node 11.2.4 from the oracle image
(``vibe.tools.oracle.haskell_node``, marked ``oracle``); it skips, with the
reason, unless the host is Linux and has the image.
"""

from __future__ import annotations

import json
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from vibe.tools.oracle.haskell_node import HaskellNodeOnDb, haskell_node_skip_reason

STUB = Path(__file__).with_name("run_shell_stub.py")
PREVIEW_MAGIC = 2

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals and flock")


class Node:
    """One stub-node process on ``db``."""

    def __init__(self, tmp: Path, db: Path, mode: str = "idle", magic: int = PREVIEW_MAGIC):
        self.db = db
        self.out = tmp / f"out-{time.monotonic_ns()}"
        self.out.mkdir()
        self.proc = subprocess.Popen(
            [sys.executable, str(STUB), str(db), str(self.out), str(magic), mode],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self.stderr = ""

    def wait_ready(self, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        while not (self.out / "ready").exists():
            if self.proc.poll() is not None:
                self.finish()
                pytest.fail(f"stub exited early ({self.proc.returncode}):\n{self.stderr}")
            if time.monotonic() > deadline:
                self.proc.kill()
                pytest.fail("stub node never became ready")
            time.sleep(0.02)

    def finish(self, timeout: float = 20.0) -> int:
        try:
            _, self.stderr = self.proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            _, self.stderr = self.proc.communicate()
            pytest.fail(f"stub node did not exit:\n{self.stderr}")
        return self.proc.returncode

    def signal(self, signum: int) -> int:
        self.proc.send_signal(signum)
        return self.finish()

    def args(self) -> list[str]:
        return json.loads((self.out / "args.json").read_text())

    def read(self, name: str) -> str | None:
        p = self.out / name
        return p.read_text() if p.exists() else None


VALIDATE_ALL = ["ValidateAllChunks", "ValidateAll"]
DEFAULTS = ["ValidateMostRecentChunk", "NoValidation"]


def _clean_boot(tmp_path: Path, db: Path) -> None:
    node = Node(tmp_path, db)
    node.wait_ready()
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert (db / "clean").exists()


def test_fresh_db_gets_marker_lock_and_full_validation(tmp_path: Path) -> None:
    db = tmp_path / "db"
    node = Node(tmp_path, db)
    node.wait_ready()
    # DbMarker.hs:171-173: decimal ASCII, no newline.
    assert (db / "protocolMagicId").read_bytes() == b"2"
    assert (db / "lock").exists()
    assert not (db / "clean").exists()
    # A new DB has no clean marker either, so Haskell validates it all too.
    assert node.args() == VALIDATE_ALL
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert "TraceLastShutdownUnclean" in node.stderr


def test_sigterm_stops_threads_closes_chain_db_then_writes_clean(tmp_path: Path) -> None:
    db = tmp_path / "db"
    node = Node(tmp_path, db)
    node.wait_ready()
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert node.read("idle-stopped") == "1"
    assert node.read("closed") == "clean-absent"  # closed first, marker after
    assert (db / "clean").exists()
    assert (db / "clean").read_bytes() == b""


def test_clean_then_sigkill_then_full_validation(tmp_path: Path) -> None:
    db = tmp_path / "db"
    _clean_boot(tmp_path, db)

    node = Node(tmp_path, db)
    node.wait_ready()
    assert node.args() == DEFAULTS
    # Removed once the ChainDB is open (Recovery.hs:113-118).
    assert not (db / "clean").exists()
    assert node.signal(signal.SIGKILL) == -signal.SIGKILL
    assert "TraceLastShutdownUnclean" not in node.stderr
    assert not (db / "clean").exists()

    node = Node(tmp_path, db)
    node.wait_ready()
    assert node.args() == VALIDATE_ALL
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert "TraceLastShutdownUnclean" in node.stderr
    assert (db / "clean").exists()


def test_sigint_is_clean(tmp_path: Path) -> None:
    db = tmp_path / "db"
    node = Node(tmp_path, db)
    node.wait_ready()
    # UserInterrupt -> Killed, not a corruption (Exit.hs:103-107); CPython,
    # like GHC's top handler, ends with the default SIGINT action.
    assert node.signal(signal.SIGINT) == -signal.SIGINT, node.stderr
    assert (db / "clean").exists()


def _crash(tmp_path: Path, db: Path, mode: str, label: str = "stub-crash") -> tuple[Node, float]:
    node = Node(tmp_path, db, mode=mode)
    node.wait_ready()
    code = node.finish()
    exited = time.time()
    crash_at = float(node.read("crash-at") or "nan")
    assert code == 1, node.stderr
    assert f"ExceptionInLinkedThread {label!r}" in node.stderr
    return node, exited - crash_at


def test_linked_thread_corruption_exits_non_zero_without_clean(tmp_path: Path) -> None:
    db = tmp_path / "db"
    _clean_boot(tmp_path, db)
    node, elapsed = _crash(tmp_path, db, "corrupt")
    assert elapsed < 2.0, elapsed
    assert node.read("idle-stopped") == "1"
    assert node.read("closed") == "clean-absent"
    # ChainDbFailure -> DatabaseCorruption (Exit.hs:112-115): no marker.
    assert not (db / "clean").exists()

    node = Node(tmp_path, db)
    node.wait_ready()
    assert node.args() == VALIDATE_ALL
    assert node.signal(signal.SIGTERM) == 0


def test_linked_thread_ordinary_crash_exits_non_zero_and_is_clean(tmp_path: Path) -> None:
    """Haskell writes ``clean`` after a crash that is not a corruption.

    ``ExceptionInLinkedThread _ e`` is classified by ``e`` (Exit.hs:108-109);
    a ``RuntimeError`` is ``Other``, so ``createMarkerOnCleanShutdown``
    (Recovery.hs:140-143) writes the marker even though the node failed.
    """
    db = tmp_path / "db"
    node, elapsed = _crash(tmp_path, db, "crash")
    assert elapsed < 2.0, elapsed
    assert node.read("closed") == "clean-absent"
    assert (db / "clean").exists()


def test_linked_task_fs_error_exits_non_zero_without_clean(tmp_path: Path) -> None:
    """The M7.0.14 cut: an ``ENOTCONN`` ``FsError`` in the block-adding runner.

    The 11.2.4 control exited 1 and traced ``LastShutdownUnclean`` on the next
    start. ``ENOTCONN`` is ``FsInvalidArgument`` (``ioToFsErrorType``), so
    ``DatabaseCorruption`` (Exit.hs:140-144): no ``clean``, and the next start
    opens with ``ValidateAllChunks``/``ValidateAll`` (Node.hs:516-522).
    """
    db = tmp_path / "db"
    _clean_boot(tmp_path, db)
    node, elapsed = _crash(tmp_path, db, "task-fserror", "ChainDB.addBlockRunner")
    assert elapsed < 2.0, elapsed
    assert "Transport endpoint is not connected" in node.stderr
    assert node.read("closed") == "clean-absent"
    assert not (db / "clean").exists()

    node = Node(tmp_path, db)
    node.wait_ready()
    assert node.args() == VALIDATE_ALL
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert "TraceLastShutdownUnclean" in node.stderr


def test_linked_task_disk_full_exits_non_zero_and_is_clean(tmp_path: Path) -> None:
    """``FsDeviceFull`` is ``DiskFull`` (Exit.hs:140-144), not a corruption.

    The node still exits 1, but ``exceptionRequiresRecovery`` is true only for
    ``DatabaseCorruption`` (Recovery.hs:66-74), so ``clean`` is written and
    the next start opens with the default policies.
    """
    db = tmp_path / "db"
    _clean_boot(tmp_path, db)
    node, elapsed = _crash(tmp_path, db, "task-enospc", "ChainDB.addBlockRunner")
    assert elapsed < 2.0, elapsed
    assert (db / "clean").exists()

    node = Node(tmp_path, db)
    node.wait_ready()
    assert node.args() == DEFAULTS
    assert node.signal(signal.SIGTERM) == 0, node.stderr


def test_sigterm_taken_by_another_thread_still_stops_the_node(tmp_path: Path) -> None:
    """The kernel may hand ``SIGTERM`` to any thread; the main thread still runs its handler.

    CPython runs the Python handler in the main thread at its next bytecode, and a main
    thread parked in an ``Event.wait()`` without a timeout never got there: this hung every
    time (wave 8.16c; once in 150 loaded runs of the ``task-fserror-on-stop`` stub, when the
    kernel picked another thread). The main thread's wait is bounded
    (``run._MAIN_WAIT_SLICE_S``), as GHC's RTS throws to the main thread whichever thread
    received the signal (TopLevel.hs:101-105).
    """
    db = tmp_path / "db"
    node = Node(tmp_path, db, mode="idle-sigterm-elsewhere")
    node.wait_ready()
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert node.read("idle-stopped") == "1"
    assert (db / "clean").exists()


def test_linked_task_failing_while_stopping_keeps_sigterm_clean(tmp_path: Path) -> None:
    """As for a thread: once the node is ending, the first exception decides."""
    db = tmp_path / "db"
    node = Node(tmp_path, db, mode="task-fserror-on-stop")
    node.wait_ready()
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert node.read("task-stopping") == "1"
    assert "Task 'ChainDB.addBlockRunner' failed while stopping" in node.stderr
    assert (db / "clean").exists()


def test_second_process_gets_db_locked_after_two_seconds(tmp_path: Path) -> None:
    """``withLockDB`` (DbLock.hs:51-91) gives up after ``dbLockTimeout`` (2 s).

    The span is the second process's own, from its lock attempt to its
    ``DbLocked`` (``lock-refused-after``): timed from the test, it also held
    the process's start-up and imports, which went past the bound on a loaded
    CI runner (6.07 s).
    """
    db = tmp_path / "db"
    first = Node(tmp_path, db)
    first.wait_ready()
    second = Node(tmp_path, db)
    code = second.finish()
    assert code == 1
    assert f'The db is used by another process. File "{db / "lock"}" is locked' in second.stderr
    refused_after = second.read("lock-refused-after")
    assert refused_after is not None, second.stderr
    elapsed = float(refused_after)
    assert 2.0 <= elapsed < 6.0, elapsed
    assert second.read("args.json") is None  # never opened the ChainDB
    assert first.signal(signal.SIGTERM) == 0


def test_wrong_magic_is_refused_before_the_lock(tmp_path: Path) -> None:
    db = tmp_path / "db"
    db.mkdir()
    (db / "protocolMagicId").write_bytes(b"764824073")
    node = Node(tmp_path, db)
    assert node.finish() == 1
    assert (
        f'Wrong NetworkMagic in "{db / "protocolMagicId"}": NetworkMagic 764824073, '
        "but expected: NetworkMagic 2" in node.stderr
    )
    assert not (db / "lock").exists()


def test_non_empty_dir_without_marker_is_refused(tmp_path: Path) -> None:
    db = tmp_path / "db"
    db.mkdir()
    (db / "immutable").mkdir()
    node = Node(tmp_path, db)
    assert node.finish() == 1
    assert f'Missing "{db / "protocolMagicId"}" but the folder was not empty' in node.stderr
    assert not (db / "protocolMagicId").exists()
    assert not (db / "lock").exists()


def _wait_for(path: Path, node: Node, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if node.proc.poll() is not None or time.monotonic() > deadline:
            node.finish()
            pytest.fail(f"{path.name} never appeared:\n{node.stderr}")
        time.sleep(0.01)


def test_sigterm_during_close_after_corruption_changes_nothing(tmp_path: Path) -> None:
    """A signal while the node ends neither aborts the close nor replaces the corruption.

    GHC runs the exit path masked (Recovery.hs:157-160 is a ``catch``
    handler), so the ``throwTo`` of a ``SIGTERM`` there is never delivered.
    """
    db = tmp_path / "db"
    node = Node(tmp_path, db, mode="corrupt-slow-close")
    node.wait_ready()
    _wait_for(node.out / "closing", node)
    node.proc.send_signal(signal.SIGTERM)
    assert node.finish() == 1, node.stderr
    assert node.read("closed") == "clean-absent"  # the close finished
    assert not (db / "clean").exists()
    assert "Received SIGTERM while the node is already ending: ignored" in node.stderr
    assert "ExceptionInLinkedThread 'stub-crash'" in node.stderr


def test_close_error_does_not_replace_the_corruption(tmp_path: Path) -> None:
    db = tmp_path / "db"
    node = Node(tmp_path, db, mode="corrupt-close-raises")
    node.wait_ready()
    assert node.finish() == 1, node.stderr
    assert "ChainDB close failed while the node was ending" in node.stderr
    assert not (db / "clean").exists()
    assert node.stderr.rstrip().splitlines()[-1].startswith("ExceptionInLinkedThread 'stub-crash'")


def test_thread_failing_while_stopping_keeps_sigterm_clean(tmp_path: Path) -> None:
    """Haskell only cancels threads at this point; ``SIGTERM`` still ends with status 0."""
    db = tmp_path / "db"
    node = Node(tmp_path, db, mode="fail-on-stop")
    node.wait_ready()
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert "Thread 'stub-idle' failed while stopping" in node.stderr
    assert (db / "clean").exists()


def test_chain_db_thread_failing_while_stopping_keeps_sigterm_clean(tmp_path: Path) -> None:
    """A ChainDB thread (forked on the registry itself) that fails when the
    registry cancels it does not replace the ``SIGTERM``: status 0, clean marker.
    """
    db = tmp_path / "db"
    node = Node(tmp_path, db, mode="chaindb-fail-on-stop")
    node.wait_ready()
    assert node.signal(signal.SIGTERM) == 0, node.stderr
    assert node.read("chaindb-stopping") == "1"
    assert "stub copy failure while stopping" in node.stderr
    assert node.read("closed") == "clean-absent"
    assert (db / "clean").exists()


_HASKELL_NODE_SKIP = haskell_node_skip_reason()
_PREVIEW_CONFIG = (
    Path(__file__).resolve().parents[4] / "infra/preview-deploy/haskell-preview/config"
)


@pytest.mark.oracle
@pytest.mark.skipif(_HASKELL_NODE_SKIP is not None, reason=_HASKELL_NODE_SKIP or "")
def test_haskell_clean_marker_lifecycle(tmp_path: Path) -> None:
    """cardano-node 11.2.4 and vibe hand the same DB back and forth; each reads the other's ``clean``.

    ``SIGTERM`` leaves ``clean`` in both; after a ``SIGKILL`` the next start of
    either node traces ``LastShutdownUnclean`` and validates everything.
    """
    db = tmp_path / "db"
    haskell = HaskellNodeOnDb(db, _PREVIEW_CONFIG)
    try:
        # Haskell creates the DB and shuts down cleanly.
        haskell.start()
        haskell.wait_ready()
        assert haskell.stop() == 0, haskell.logs()
        assert (db / "clean").exists()

        # vibe sees Haskell's clean marker, then dies by SIGKILL.
        node = Node(tmp_path, db)
        node.wait_ready()
        assert node.args() == DEFAULTS
        assert not (db / "clean").exists()
        assert node.signal(signal.SIGKILL) == -signal.SIGKILL

        # Haskell sees the unclean shutdown, then dies by SIGKILL itself.
        haskell.remove()
        haskell.start()
        haskell.wait_ready()
        assert "LastShutdownUnclean" in haskell.logs()
        assert not (db / "clean").exists()
        assert haskell.kill() != 0
        assert not (db / "clean").exists()

        # vibe sees the unclean shutdown and stops cleanly.
        node = Node(tmp_path, db)
        node.wait_ready()
        assert node.args() == VALIDATE_ALL
        assert node.signal(signal.SIGTERM) == 0, node.stderr
        assert "TraceLastShutdownUnclean" in node.stderr
        assert (db / "clean").exists()

        # Haskell sees vibe's clean marker.
        haskell.remove()
        haskell.start()
        haskell.wait_ready()
        assert "LastShutdownUnclean" not in haskell.logs()
        assert haskell.stop() == 0, haskell.logs()
    finally:
        haskell.close()
