"""``LoopChannel``: a mux channel used from a client running on another thread's event loop.

The mux is a real :class:`~vibe.core.multiplexer.mux.Multiplexer` pair over an
in-memory bearer pair, run on a "connection" loop in its own thread, as the
node runs a connection's mux (network-mux ``Network/Mux.hs:207-489``, ``run``). The
client runs on a second thread with its own loop, as each N2N initiator
mini-protocol does from m7.7.12b. The expectations are the channel's own
(``muxChannel``, ``Network/Mux.hs:850-917``): bytes keep their order, a
cancelled ``recv`` leaves nothing waiting, and a closed mux ends ``recv``
with the channel's closed error.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from vibe.core.multiplexer.bearer import BearerClosedError
from vibe.core.multiplexer.errors import MuxClosedError
from vibe.core.multiplexer.mux import Multiplexer
from vibe.core.multiplexer.segment import MuxSegment
from vibe.core.multiplexer.thread_channel import LoopChannel

PROTO = 2


class _PipeEnd:
    """One end of an in-memory bearer pair: writes go to the other end's reads."""

    def __init__(self) -> None:
        self.reads: asyncio.Queue[MuxSegment | None] = asyncio.Queue()
        self.peer: _PipeEnd | None = None
        self.closed = False

    async def read_segment(self) -> MuxSegment:
        if self.closed:
            raise BearerClosedError("pipe closed")
        seg = await self.reads.get()
        if seg is None:
            self.closed = True
            raise ConnectionError("peer closed")
        return seg

    async def write_many(self, segments: list[MuxSegment]) -> None:
        if self.closed:
            raise BearerClosedError("pipe closed")
        assert self.peer is not None
        for s in segments:
            self.peer.reads.put_nowait(s)

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.reads.put_nowait(None)
            if self.peer is not None:
                self.peer.reads.put_nowait(None)


class _Connection:
    """A mux pair on a loop of its own thread; the responder side echoes protocol ``PROTO``."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.received: list[bytes] = []

        async def setup() -> tuple[Any, Any]:
            a, b = _PipeEnd(), _PipeEnd()
            a.peer, b.peer = b, a
            self.mux_a = Multiplexer(a, is_initiator=True)
            self.mux_b = Multiplexer(b, is_initiator=False)
            init = self.mux_a.add_protocol(PROTO)
            resp = self.mux_b.add_protocol(PROTO)
            self.runs = [asyncio.ensure_future(m.run()) for m in (self.mux_a, self.mux_b)]
            return init, resp

        self.initiator, self.responder = self.call(setup())

    def call(self, coro: Coroutine[Any, Any, Any]) -> Any:
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(5)

    def start_echo(self) -> None:
        async def echo() -> None:
            while True:
                msg = await self.responder.recv()
                self.received.append(msg)
                await self.responder.send(msg)

        self.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(echo()))

    def recv_tasks(self) -> int:
        """The number of tasks on the mux loop running a channel ``recv``."""

        async def count() -> int:
            n = 0
            for t in asyncio.all_tasks():
                coro = t.get_coro()
                if coro is not None and getattr(coro, "__qualname__", "").endswith("recv"):
                    n += 1
            return n

        return int(self.call(count()))

    def close(self) -> None:
        async def stop() -> None:
            for m in (self.mux_a, self.mux_b):
                await m.close()
            for r in self.runs:
                r.cancel()

        self.call(stop())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


def _on_thread(fn: Callable[[], Any]) -> Any:
    out: dict[str, Any] = {}

    def run() -> None:
        try:
            out["result"] = fn()
        except BaseException as exc:
            out["error"] = exc

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(10)
    assert not t.is_alive()
    if "error" in out:
        raise out["error"]
    return out.get("result")


@pytest.fixture
def conn() -> Any:
    c = _Connection()
    yield c
    c.close()


def test_bytes_keep_their_order_both_ways(conn: _Connection) -> None:
    """Messages sent from the client's loop reach the mux loop in order, and the replies come back."""
    conn.start_echo()
    msgs = [bytes([i]) * (i + 1) for i in range(20)]

    async def client() -> list[bytes]:
        ch = LoopChannel(conn.initiator, conn.loop)
        out = []
        for m in msgs:
            await ch.send(m)
        while sum(map(len, out)) < sum(map(len, msgs)):
            out.append(await ch.recv())
        return out

    replies = _on_thread(lambda: asyncio.run(client()))
    assert b"".join(conn.received) == b"".join(msgs)
    assert b"".join(replies) == b"".join(msgs)
    assert threading.get_ident() != conn.thread.ident


def test_cancelled_recv_leaves_no_task_on_the_mux_loop(conn: _Connection) -> None:
    """Cancelling a pending ``recv`` on the client cancels its task on the mux loop."""
    seen: dict[str, int] = {}

    async def client() -> None:
        ch = LoopChannel(conn.initiator, conn.loop)
        task = asyncio.ensure_future(ch.recv())
        for _ in range(100):
            await asyncio.sleep(0.01)
            if conn.recv_tasks() == 1:
                break
        seen["pending"] = conn.recv_tasks()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _on_thread(lambda: asyncio.run(client()))
    assert seen["pending"] == 1
    for _ in range(100):
        if conn.recv_tasks() == 0:
            break
        threading.Event().wait(0.01)
    assert conn.recv_tasks() == 0


def test_client_loop_shutdown_cancels_the_pending_recv(conn: _Connection) -> None:
    """A client loop that ends with a ``recv`` pending (``asyncio.run`` cancels its tasks) leaves nothing behind."""

    async def client() -> None:
        ch = LoopChannel(conn.initiator, conn.loop)
        asyncio.ensure_future(ch.recv())  # left pending when main returns
        for _ in range(100):
            await asyncio.sleep(0.01)
            if conn.recv_tasks() == 1:
                return

    _on_thread(lambda: asyncio.run(client()))
    for _ in range(100):
        if conn.recv_tasks() == 0:
            break
        threading.Event().wait(0.01)
    assert conn.recv_tasks() == 0


def test_closing_the_mux_ends_recv_with_the_closed_error(conn: _Connection) -> None:
    """``recv`` on a channel whose mux closes raises ``MuxClosedError`` on the client's loop."""

    async def client() -> None:
        ch = LoopChannel(conn.initiator, conn.loop)
        task = asyncio.ensure_future(ch.recv())
        await asyncio.sleep(0.05)
        await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(conn.mux_a.close(), conn.loop))
        with pytest.raises(MuxClosedError):
            await asyncio.wait_for(task, 5)
        assert ch.is_closed
        with pytest.raises(MuxClosedError):
            await ch.send(b"x")

    _on_thread(lambda: asyncio.run(client()))


def test_a_closed_mux_loop_raises_the_closed_error() -> None:
    """A call after the mux loop itself has closed fails as a closed channel does."""
    c = _Connection()
    ch = LoopChannel(c.initiator, c.loop)
    c.close()

    async def client() -> None:
        with pytest.raises(MuxClosedError):
            await ch.recv()

    _on_thread(lambda: asyncio.run(client()))
    assert ch.egress_buffered == 0
