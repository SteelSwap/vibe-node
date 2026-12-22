"""A stand-in node for the run-shell tests: the real shell, a stub ChainDB and stub threads.

Run as ``python run_shell_stub.py <db> <out> <magic> <mode>``. Everything from
``run_shell`` down (marker, lock, clean marker, SIGTERM handler, registry,
linked threads, ChainDB close) is the production code; only the ChainDB and
the thread bodies are stubs. Files written to ``<out>``:

* ``args.json``: the validation policies the ChainDB was opened with;
* ``ready``: the threads are running (the ChainDB is "initialised");
* ``closing``: ``close()`` started;
* ``closed``: written when ``close()`` ends, saying whether ``clean`` existed then;
* ``idle-stopped``: the idle thread saw the shutdown event;
* ``crash-at``: wall-clock time just before a crashing thread raises.

``mode``: ``idle`` (run until a signal), ``crash`` (a linked thread raises
``RuntimeError``), ``corrupt`` (a linked thread raises ``ChainDbFailure``),
``corrupt-slow-close`` (``corrupt``, and ``close()`` takes 1.5 s),
``corrupt-close-raises`` (``corrupt``, and ``close()`` raises ``RuntimeError``),
``fail-on-stop`` (the idle thread raises ``ConnectionResetError`` once it sees
the shutdown event).
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from pathlib import Path

from vibe.cardano.node.run import ChainDbArgs, NodeThreads, run_shell
from vibe.cardano.storage.chain_db.api import ChainDbFailure


def main() -> None:
    db, out, magic, mode = Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)

    class StubChainDB:
        def stop_chain_sel_runner(self) -> None:
            pass

        def close(self) -> None:
            (out / "closing").write_text("1")
            if mode == "corrupt-slow-close":
                time.sleep(1.5)
            if mode == "corrupt-close-raises":
                raise RuntimeError("stub close failure")
            state = "clean-present" if (db / "clean").exists() else "clean-absent"
            (out / "closed").write_text(state)

    def open_chain_db(args: ChainDbArgs) -> tuple[StubChainDB, object]:
        (out / "args.json").write_text(
            json.dumps([args.imm_validation_policy.value, args.vol_validation_policy.value])
        )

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
            (out / "ready").write_text(threading.current_thread().name)

        return StubChainDB(), start

    run_shell(db, magic, ChainDbArgs(), open_chain_db)


if __name__ == "__main__":
    main()
