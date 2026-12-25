"""The adversarial-peer harness: targets for the same script, vibe and Haskell.

* ``vibe_n2n_target``: vibe-node's real node-to-node listener
  (``vibe.cardano.node.inbound_server.run_n2n_server``) on a free localhost
  port, with no chain, mempool or kernel: the handshake, the mux and the
  keep-alive responder run as on a node.
* ``haskell_n2n_target``: a live Haskell node, from ``VIBE_HASKELL_N2N``
  (``host:port``) and ``VIBE_HASKELL_MAGIC``; skipped when unset. On the
  devnet the recorded vectors (``vectors/mux_teardown.json``, written by
  ``capture_mux_teardown.py``) stand in for it.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import sys
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path

import pytest

_THIS_DIR = Path(__file__).parent
if str(_THIS_DIR) not in sys.path:
    sys.path.insert(0, str(_THIS_DIR))

#: The devnet's network magic (infra/devnet); any value works for vibe.
VIBE_TARGET_MAGIC = 42


@dataclass(frozen=True)
class Target:
    host: str
    port: int
    magic: int


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
async def vibe_n2n_target() -> AsyncIterator[Target]:
    from vibe.cardano.node.inbound_server import run_n2n_server

    port = _free_port()
    shutdown = asyncio.Event()
    server = asyncio.create_task(
        run_n2n_server(
            "127.0.0.1",
            port,
            VIBE_TARGET_MAGIC,
            None,
            None,
            shutdown,
            None,
            peer_sharing=False,
        )
    )
    for _ in range(200):
        try:
            _, w = await asyncio.open_connection("127.0.0.1", port)
        except OSError:
            await asyncio.sleep(0.01)
            continue
        w.close()
        with contextlib.suppress(OSError):
            await w.wait_closed()
        break
    try:
        yield Target("127.0.0.1", port, VIBE_TARGET_MAGIC)
    finally:
        shutdown.set()
        try:
            await asyncio.wait_for(server, 5)
        except TimeoutError:
            server.cancel()
            await asyncio.gather(server, return_exceptions=True)


@pytest.fixture
def haskell_n2n_target() -> Target:
    spec = os.environ.get("VIBE_HASKELL_N2N")
    magic = os.environ.get("VIBE_HASKELL_MAGIC")
    if not spec or not magic:
        pytest.skip("no live Haskell node: set VIBE_HASKELL_N2N=host:port and VIBE_HASKELL_MAGIC")
    host, _, port = spec.rpartition(":")
    return Target(host, int(port), int(magic))
