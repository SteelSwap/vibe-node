"""A stand-in node for the run-shell tests: the real shell, a stub ChainDB and stub threads.

Run as ``python run_shell_stub.py <db> <out> <magic> <mode>``. Everything from
``run_shell`` down (marker, lock, clean marker, SIGTERM handler, registry,
linked threads, ``maybe_validate_all``, the registry's ``closeDB``) is the
production code; only the ChainDB and the thread bodies are stubs. The stub
``open_node`` allocates its ``closeDB`` in the registry, as ``openDBInternal``
does. Files written to ``<out>``:

* ``args.json``: the validation policies ``maybe_validate_all`` of the last
  shutdown's marker gives (``ChainDbArgs`` overrides over the stores' defaults);
* ``ready``: the threads are running (the ChainDB is "initialised");
* ``closing``: ``closeDB`` started;
* ``closed``: written when ``closeDB`` ends, saying whether ``clean`` existed then;
* ``idle-stopped``: the idle thread saw the shutdown event;
* ``crash-at``: wall-clock time just before a crashing thread raises;
* ``lock-refused-after``: seconds from this process's lock attempt
  (``with_lock_db``) to its ``DbLocked``, so the lock-retry span is measured
  without the process's start-up and exit.

``mode``: ``idle`` (run until a signal), ``crash`` (a linked thread raises
``RuntimeError``), ``corrupt`` (a linked thread raises ``ChainDbFailure``),
``corrupt-slow-close`` (``corrupt``, and ``close()`` takes 1.5 s),
``corrupt-close-raises`` (``corrupt``, and ``close()`` raises ``RuntimeError``),
``fail-on-stop`` (the idle thread raises ``ConnectionResetError`` once it sees
the shutdown event), ``idle-sigterm-elsewhere`` (``idle``, with ``SIGTERM``
blocked in the main thread once the threads run, so the kernel hands it to
another thread, as it may for any process-directed signal). The ``task-*`` modes run an event loop in a linked thread
and fork a task on it with ``NodeThreads.fork_linked_task``, as the receive
thread forks the block processors: ``task-fserror`` (the task raises the
``FsError`` of an ``ENOTCONN`` write, the M7.0.14 failure), ``task-enospc``
(the ``FsError`` of a full disk) and ``task-fserror-on-stop`` (the task raises
the ``ENOTCONN`` ``FsError`` once it sees the shutdown event; ``task-stopping``
is written just before). ``chaindb-fail-on-stop`` forks a thread on the
registry itself, as ``launchBgTasks`` forks the ChainDB's, that raises
``RuntimeError`` when the registry cancels it (``chaindb-stopping`` is written
just before).
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import signal
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

from vibe.cardano.node import run as node_run
from vibe.cardano.node.chain_db_open import maybe_validate_all
from vibe.cardano.node.db_lock import DbLocked
from vibe.cardano.node.run import NodeThreads, run_shell
from vibe.cardano.storage.chain_db.api import ChainDbFailure
from vibe.cardano.storage.chain_db.args import default_args
from vibe.cardano.storage.fs.api import FsError, MountPoint, mk_fs_path
from vibe.cardano.storage.fs.io import IoHasFS
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.core.resource_registry import ResourceRegistry


def fs_error(db: Path, code: int, text: str) -> FsError:
    """The ``FsError`` ``HasFS`` raises for this ``OSError`` (``rethrowFsError``)."""
    fs = IoHasFS(MountPoint(str(db)))
    try:
        with fs._rethrow(mk_fs_path(["volatile", "blocks-0.dat"])):
            raise OSError(code, text)
    except FsError as e:
        return e
    raise AssertionError("rethrow did not raise")


def main() -> None:
    db, out, magic, mode = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)

    class StubChainDB:
        def close(self) -> None:
            (out / "closing").write_text("1")
            if mode == "corrupt-slow-close":
                time.sleep(1.5)
            if mode == "corrupt-close-raises":
                raise RuntimeError("stub close failure")
            state = "clean-present" if (db / "clean").exists() else "clean-absent"
            (out / "closed").write_text(state)

    def loop_thread(threads: NodeThreads) -> None:
        loop = asyncio.new_event_loop()

        async def failing() -> None:
            if mode == "task-fserror-on-stop":
                while not threads.shutdown.is_set():
                    await asyncio.sleep(0.01)
                (out / "task-stopping").write_text("1")
            else:
                await asyncio.sleep(0.2)
                (out / "crash-at").write_text(repr(time.time()))
            if mode == "task-enospc":
                raise fs_error(db, errno.ENOSPC, "No space left on device")
            raise fs_error(db, errno.ENOTCONN, "Transport endpoint is not connected")

        async def main() -> None:
            task = threads.fork_linked_task(loop, "ChainDB.addBlockRunner", failing())
            while not threads.shutdown.is_set():
                await asyncio.sleep(0.01)
            await asyncio.gather(task, return_exceptions=True)

        try:
            loop.run_until_complete(main())
        finally:
            loop.close()

    def open_node(registry: ResourceRegistry, clean: bool) -> tuple[StubChainDB, object]:
        args = maybe_validate_all(clean)(default_args())
        imm = args.imm_overrides.get(
            "validation_policy", ImmutableDbArgs.__dataclass_fields__["validation_policy"].default
        )
        vol = args.vol_overrides.get(
            "validation_policy", VolatileDbArgs.__dataclass_fields__["validation_policy"].default
        )
        (out / "args.json").write_text(json.dumps([imm.value, vol.value]))
        chain_db = StubChainDB()
        registry.allocate(lambda _rid: chain_db, lambda db: db.close())
        if mode == "chaindb-fail-on-stop":

            def copy_to_immutable() -> None:
                try:
                    while True:
                        time.sleep(0.01)
                except BaseException:
                    (out / "chaindb-stopping").write_text("1")
                    raise RuntimeError("stub copy failure while stopping") from None

            registry.fork_linked_thread("ChainDB.copyToImmutableDB", copy_to_immutable)

        def start(threads: NodeThreads) -> None:
            def idle() -> None:
                threads.shutdown.wait()
                (out / "idle-stopped").write_text("1")
                if mode == "fail-on-stop":
                    raise ConnectionResetError("peer reset while stopping")

            threads.fork_linked_thread("stub-idle", idle)
            if mode in ("crash", "corrupt", "corrupt-slow-close", "corrupt-close-raises"):

                def crash() -> None:
                    time.sleep(0.2)
                    (out / "crash-at").write_text(repr(time.time()))
                    if mode.startswith("corrupt"):
                        raise ChainDbFailure("stub corruption")
                    raise RuntimeError("stub crash")

                threads.fork_linked_thread("stub-crash", crash)
            if mode.startswith("task-"):
                threads.fork_linked_thread("stub-loop", lambda: loop_thread(threads))
            if mode == "idle-sigterm-elsewhere":
                # after the fork: the threads keep SIGTERM unblocked, the main thread not
                signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
            (out / "ready").write_text(threading.current_thread().name)

        return chain_db, start

    production_lock = node_run.with_lock_db

    @contextlib.contextmanager
    def timed_lock(mount_point: MountPoint) -> Iterator[None]:
        with contextlib.ExitStack() as stack:
            started = time.monotonic()
            try:
                stack.enter_context(production_lock(mount_point))
            except DbLocked:
                (out / "lock-refused-after").write_text(repr(time.monotonic() - started))
                raise
            yield

    node_run.with_lock_db = timed_lock
    run_shell(db, magic, open_node)


if __name__ == "__main__":
    main()
