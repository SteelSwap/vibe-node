"""A mux channel for a mini-protocol that runs on another thread's event loop.

Each N2N initiator mini-protocol runs in its own OS thread (m7.7.12b): the
block-fetch registries block in STM, take ``myThreadId`` and are ``throwTo``
targets, and ``mkPunishThisThread`` kills the calling thread, so a client
cannot share an event loop with other peers' clients (VNODE-701). The
connection's :class:`~vibe.core.multiplexer.mux.Multiplexer` stays on its own
loop. :class:`LoopChannel` gives the client the ``send``/``recv`` of the
mux's :class:`~vibe.core.multiplexer.mux.MiniProtocolChannel` on the client's
loop: each call is scheduled on the mux loop with
``asyncio.run_coroutine_threadsafe`` and awaited on the client's loop.

No Haskell counterpart: Haskell's mini-protocol threads use the mux's
``Channel`` directly (network-mux ``Network/Mux.hs:850-917``, ``muxChannel``).
The extra hop is recorded in ``docs/specs/gaps/networking.md``, "each initiator
mini-protocol runs on its own thread and event loop".
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from collections.abc import Coroutine
from typing import Any, Protocol

from vibe.core.multiplexer.errors import MuxClosedError

__all__ = ["LoopChannel"]


class _Channel(Protocol):
    """What :class:`LoopChannel` needs of the mux channel."""

    @property
    def is_closed(self) -> bool: ...

    @property
    def egress_buffered(self) -> int: ...

    async def send(self, payload: bytes) -> None: ...

    async def recv(self) -> bytes: ...


class LoopChannel:
    """``send``/``recv`` of a mux channel, called from another thread's event loop.

    A call that is cancelled on the client's loop (the client's task is
    cancelled, or its loop shuts down and cancels its tasks) cancels the
    call's task on the mux loop, so no ``recv`` is left waiting there. A
    call made once the mux loop has closed raises
    :class:`~vibe.core.multiplexer.errors.MuxClosedError`, as a call on a
    closed channel does.

    Args:
        channel: the mux channel (a :class:`~vibe.core.multiplexer.mux.MiniProtocolChannel`).
        mux_loop: the event loop the mux runs on.
    """

    __slots__ = ("_channel", "_mux_loop")

    def __init__(self, channel: _Channel, mux_loop: asyncio.AbstractEventLoop) -> None:
        self._channel = channel
        self._mux_loop = mux_loop

    @property
    def is_closed(self) -> bool:
        """The mux channel's ``is_closed``."""
        return self._channel.is_closed

    @property
    def egress_buffered(self) -> int:
        """The mux channel's ``egress_buffered``."""
        return self._channel.egress_buffered

    async def _on_mux_loop[A](self, coro: Coroutine[Any, Any, A]) -> A:
        try:
            fut: concurrent.futures.Future[A] = asyncio.run_coroutine_threadsafe(
                coro, self._mux_loop
            )
        except RuntimeError as exc:  # the mux loop has closed
            coro.close()
            raise MuxClosedError(f"the mux loop is closed: {exc}") from None
        try:
            return await asyncio.wrap_future(fut)
        except BaseException:
            # ``wrap_future`` forwards a cancel too; cancelling here also covers
            # an exception raised on this loop while the call is pending.
            fut.cancel()
            raise

    async def send(self, payload: bytes) -> None:
        """The channel's ``send``, run on the mux loop."""
        await self._on_mux_loop(self._channel.send(payload))

    async def recv(self) -> bytes:
        """The channel's ``recv``, run on the mux loop."""
        return await self._on_mux_loop(self._channel.recv())
