"""The serve thread: linked N2N and N2C servers (KERN-1) and a stop that leaves no task pending.

Haskell runs the diffusion's remote and local threads under ``Async.race`` in
the node's main thread (``runM``, ouroboros-network
``ouroboros-network/lib/Ouroboros/Network/Diffusion.hs:164, :268-275``; labels
``diffusion-local`` :337, ``diffusion-remote`` :428), so an exception in
either ends the node. vibe's ``_run_serve_thread`` forks the two servers as
linked tasks of the node's registry (``NodeThreads.fork_linked_task``,
``forkLinkedThread``): the failure reaches the main thread as
``ExceptionInLinkedThread`` with the server's label, and the node exits
non-zero (``test_run_shell.py`` covers the exit status of a linked failure).

On ``SIGTERM`` the main thread sets the shutdown event: the servers are then
cancelled and awaited, each awaiting its connection handlers and their
mini-protocol tasks, so nothing is pending when the thread's loop closes
(Haskell's ``ResourceRegistry`` closes every thread it forked before
``withRegistry`` returns; ``Task was destroyed but it is pending!`` was seen
at 2 of 3 stops of the M7.7.7e relay-restart run).
"""

from __future__ import annotations

import asyncio
import gc
import logging
import socket
import struct
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.node import run as node_run
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.run import NodeThreads, _run_threads_until_exception
from vibe.core.resource_registry import ExceptionInLinkedThread, with_registry

MAGIC = 42


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _config(tmp: Path, *, socket_path: bool = True) -> NodeConfig:
    return NodeConfig(
        network_magic=MAGIC,
        db_path=tmp,
        host="127.0.0.1",
        port=_free_port(),
        socket_path=str(tmp / "node.socket") if socket_path else None,
    )


def _run_serve_until_exception(config: NodeConfig) -> None:
    """The serve thread, alone, on a registry run as the node runs it (``run_with``)."""
    first_box: list[BaseException] = []

    def start(threads: NodeThreads) -> None:
        threads.fork_linked_thread(
            "vibe-serve",
            lambda: node_run._run_serve_thread(
                config, None, None, threads.shutdown, threads.fork_linked_task
            ),
        )

    with with_registry() as registry:
        _run_threads_until_exception(registry, start, first_box)


async def _idle_server(*_args: Any, **_kw: Any) -> None:
    await asyncio.Event().wait()


@pytest.mark.parametrize(
    ("patched", "label"),
    [("_run_n2n_server", "diffusion-remote"), ("_run_n2c_server", "diffusion-local")],
)
def test_a_server_failure_reaches_the_main_thread(
    patched: str, label: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KERN-1: a server task that raises ends the node through the registry, with its label."""

    async def failing(*_args: Any, **_kw: Any) -> None:
        await asyncio.sleep(0.05)
        raise RuntimeError(f"stub: {label} failed")

    for name in ("_run_n2n_server", "_run_n2c_server"):
        monkeypatch.setattr(node_run, name, failing if name == patched else _idle_server)
    started = time.monotonic()
    with pytest.raises(ExceptionInLinkedThread) as info:
        _run_serve_until_exception(_config(tmp_path))
    assert time.monotonic() - started < 5.0
    assert info.value.label == label
    assert isinstance(info.value.exception, RuntimeError)


# Hand-written N2N proposal (V14 and V15 at MAGIC, InitiatorAndResponder, no
# peer sharing, no query; Version.hs:177-189, Handshake/Codec.hs:119-150).
_VD = b"\x84\x18\x2a\xf5\x00\xf4"
_PROPOSAL = b"\x82\x00\xa2\x0e" + _VD + b"\x0f" + _VD
_KEEP_ALIVE = 8


def _sdu(num: int, payload: bytes) -> bytes:
    return struct.pack(">IHH", 0, num, len(payload)) + payload


async def _read_sdu(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    head = await asyncio.wait_for(reader.readexactly(8), 5)
    _ts, word, n = struct.unpack(">IHH", head)
    return word & 0x7FFF, await asyncio.wait_for(reader.readexactly(n), 5)


def test_sigterm_leaves_no_task_pending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """With live connections at the stop, every task has ended before the loop closes.

    One agreed N2N connection (its mux, responders and initiators running, a
    keep-alive answered) and one N2C connection waiting in its handshake are
    open when the shutdown event is set. What the serve thread's loop still
    holds right before its final ``_cancel_remaining_tasks`` must be nothing:
    the servers awaited their own tasks. No ``Task was destroyed`` is logged.
    """
    caplog.set_level(logging.ERROR, logger="asyncio")
    leftovers: list[list[str]] = []
    real_cancel = node_run._cancel_remaining_tasks

    def recording_cancel(loop: asyncio.AbstractEventLoop) -> None:
        leftovers.append(sorted(t.get_name() for t in asyncio.all_tasks(loop) if not t.done()))
        real_cancel(loop)

    monkeypatch.setattr(node_run, "_cancel_remaining_tasks", recording_cancel)
    with tempfile.TemporaryDirectory(prefix="vn-serve-") as short:
        config = _config(Path(short))
        shutdown = threading.Event()
        serve = threading.Thread(
            target=node_run._run_serve_thread,
            args=(config, None, None, shutdown),
            name="vibe-serve",
        )
        serve.start()
        ready = threading.Event()

        async def clients() -> None:
            for _ in range(500):
                try:
                    r, w = await asyncio.open_connection(config.host, config.port)
                    break
                except OSError:
                    await asyncio.sleep(0.01)
            w.write(_sdu(0, _PROPOSAL))
            await w.drain()
            num, _accept = await _read_sdu(r)
            assert num == 0
            w.write(_sdu(_KEEP_ALIVE, b"\x82\x00\x07"))
            await w.drain()
            assert await _read_sdu(r) == (_KEEP_ALIVE, b"\x82\x01\x07")
            assert config.socket_path is not None
            for _ in range(500):
                try:
                    _ur, uw = await asyncio.open_unix_connection(config.socket_path)
                    break
                except OSError:
                    await asyncio.sleep(0.01)
            await asyncio.sleep(0.2)  # the N2C handler is in its handshake
            ready.set()
            shutdown.set()
            await asyncio.get_running_loop().run_in_executor(None, serve.join, 10)
            w.close()
            uw.close()

        asyncio.run(clients())
    assert ready.is_set() and not serve.is_alive()
    gc.collect()
    assert leftovers == [[]], leftovers
    assert not [r for r in caplog.records if "Task was destroyed" in r.getMessage()]
