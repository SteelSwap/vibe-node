"""Test harness for :class:`~vibe.cardano.node.static_peers.StaticPeerConnector` (m7.7.12c).

* :class:`LoopThread`: an event loop on a linked thread of the test's
  registry, as the node's ``vibe-receive`` thread is one of the node's: the
  connector runs there and forks its ``Connection <ConnectionId>`` threads on
  the same registry.
* :class:`ConnectorApps`: initiator apps that read their channel until it
  closes (``MuxClosedError``, as the real clients' ``recv`` fails) or their
  control variable says ``Terminate``; a body per app can replace that.
* :class:`Sleeps`: the connector's ``sleep``: it records every redial wait
  and returns at once for the first ``limit``, then holds the dial loop.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Coroutine
from typing import Any

from vibe.cardano.network.chainsync_client import ControlMessage
from vibe.core.resource_registry import ResourceRegistry, asyncio_run

__all__ = ["ConnectorApps", "LoopThread", "Sleeps", "serve", "wait_until"]


def wait_until(cond: Callable[[], Any], timeout: float, what: str) -> None:
    """Poll ``cond`` in short slices (so that a ``throwTo`` lands) until true or ``timeout``."""
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            raise AssertionError(f"timed out waiting for {what}")
        time.sleep(0.01)


class LoopThread:
    """An asyncio loop on a linked thread of ``registry`` (the node's receive thread)."""

    def __init__(self, registry: ResourceRegistry, label: str = "receive under test") -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        ready = threading.Event()

        async def main() -> None:
            self.loop = asyncio.get_running_loop()
            self._stop = asyncio.Event()
            ready.set()
            await self._stop.wait()

        registry.fork_linked_thread(label, lambda: asyncio_run(main()))
        assert ready.wait(5), "the loop thread did not start"

    def call[A](self, coro: Coroutine[Any, Any, A], timeout: float = 15.0) -> A:
        """Run ``coro`` on the loop; wait for its result here (in slices)."""
        assert self.loop is not None
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)
        end = time.monotonic() + timeout
        while not fut.done():
            if time.monotonic() > end:
                fut.cancel()
                raise AssertionError("timed out on the loop thread")
            time.sleep(0.01)
        return fut.result()

    def close(self) -> None:
        """Let the loop's main return (the thread then ends)."""
        if self.loop is not None and self._stop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._stop.set)


def serve(ctx: Any, channel: Any) -> None:
    """An app that reads its channel until it closes, or returns on ``Terminate``.

    A closed channel raises ``MuxClosedError`` (the real clients' ``recv``
    fails the same way when the mux stops).
    """

    async def main() -> None:
        recv = asyncio.ensure_future(channel.recv())
        term = asyncio.ensure_future(ctx.eic_control_message.wait_for(ControlMessage.TERMINATE))
        try:
            done, _ = await asyncio.wait({recv, term}, return_when=asyncio.FIRST_COMPLETED)
            if recv in done:
                recv.result()
        finally:
            recv.cancel()
            term.cancel()
            await asyncio.gather(recv, term, return_exceptions=True)

    asyncio_run(main())


class ConnectorApps:
    """``N2NInitiatorApps``' four apps; each records its call and runs its body (``serve``)."""

    def __init__(self, **bodies: Callable[[Any, Any], Any]) -> None:
        self.bodies = bodies
        self.calls: list[tuple[str, Any, Any]] = []
        self._lock = threading.Lock()

    def _call(self, name: str, version: Any, ctx: Any, channel: Any) -> Any:
        with self._lock:
            self.calls.append((name, version, ctx))
        return self.bodies.get(name, serve)(ctx, channel)

    def a_chain_sync_client(self, version: Any, ctx: Any, channel: Any) -> Any:
        return self._call("cs", version, ctx, channel)

    def a_block_fetch_client(self, version: Any, ctx: Any, channel: Any) -> Any:
        return self._call("bf", version, ctx, channel)

    def a_keep_alive_client(self, version: Any, ctx: Any, channel: Any) -> Any:
        return self._call("ka", version, ctx, channel)

    def a_tx_submission_client(self, version: Any, ctx: Any, channel: Any) -> Any:
        return self._call("tx", version, ctx, channel)

    def count(self, name: str) -> int:
        with self._lock:
            return sum(1 for n, _v, _c in self.calls if n == name)


class Sleeps:
    """The connector's ``sleep``: record each wait; return at once for ``limit`` of them, then hold."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.delays: list[float] = []

    async def __call__(self, delay: float) -> None:
        self.delays.append(delay)
        if len(self.delays) > self.limit:
            await asyncio.Event().wait()
        await asyncio.sleep(0)
