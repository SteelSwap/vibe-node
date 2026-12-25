"""LIVE-6: an N2N connection that ends leaves no task behind.

Each inbound connection waited on the node-long shutdown event through a
task that was never cancelled, so a Haskell relay that reconnected after
every rejected intersection leaked one task per retry.
"""

from __future__ import annotations

import asyncio
import socket

import cbor2
import pytest

from vibe.cardano.network.handshake.codec import N2N_V14, N2N_V15
from vibe.cardano.node.inbound_server import run_n2n_server
from vibe.core.multiplexer.segment import MuxSegment, decode_segment, encode_segment

MAGIC = 2


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _shutdown_waiters(event: asyncio.Event) -> list[asyncio.Task]:
    """Pending tasks parked in ``event.wait()``."""
    out = []
    for t in asyncio.all_tasks():
        coro = t.get_coro()
        frame = getattr(coro, "cr_frame", None)
        if (
            not t.done()
            and getattr(coro, "__qualname__", "") == "Event.wait"
            and frame is not None
            and frame.f_locals.get("self") is event
        ):
            out.append(t)
    return out


async def _connect_and_drop(port: int) -> None:
    for _ in range(100):
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            break
        except OSError:
            await asyncio.sleep(0.02)
    else:
        raise AssertionError("listener did not come up")
    vd = [MAGIC, False, 0, False]
    propose = cbor2.dumps([0, {N2N_V14: vd, N2N_V15: vd}])
    writer.write(encode_segment(MuxSegment(0, 0, True, propose)))
    await writer.drain()
    header = await asyncio.wait_for(reader.readexactly(8), 5)
    length = int.from_bytes(header[6:8], "big")
    segment, _ = decode_segment(header + await reader.readexactly(length))
    assert cbor2.loads(segment.payload)[0] == 1  # MsgAcceptVersion
    writer.close()
    await writer.wait_closed()


@pytest.mark.asyncio
async def test_closed_connections_leave_no_shutdown_waiter() -> None:
    port = _free_port()
    shutdown = asyncio.Event()
    server = asyncio.create_task(run_n2n_server("127.0.0.1", port, MAGIC, None, None, shutdown))
    try:
        for _ in range(5):
            await _connect_and_drop(port)
        for _ in range(100):
            # The listener awaits the event inline, not in a task of its own.
            if not _shutdown_waiters(shutdown):
                break
            await asyncio.sleep(0.02)
        assert _shutdown_waiters(shutdown) == []
    finally:
        shutdown.set()
        await asyncio.wait_for(server, 5)
