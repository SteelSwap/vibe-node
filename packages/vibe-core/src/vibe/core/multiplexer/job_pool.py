"""The mux's job pool: the mini-protocol runs the mux owns and cancels.

Port of ``Control.Concurrent.JobPool`` as ``Network.Mux.run`` uses it
(ouroboros-network f4bf3dd0,
vendor/ouroboros-network/network-mux/src/Control/Concurrent/JobPool.hs):
``withJobPool`` (:69-98) brackets the mux's life, ``forkJob`` (:112-176)
starts each mini-protocol thread in it, and ``closeJobPool`` (:105-109)
cancels whatever is still running when the mux stops or fails, one job at
a time, each waited for (``uninterruptibleCancel``).

Haskell's pool reports each job's result to the mux monitor (``monitor``,
Mux.hs:490-621), which leaves a mini-protocol that returned alone and fails
the mux with the exception of one that threw. The two results are
``JobResult``'s ``MiniProtocolShutdown`` and ``MiniProtocolException``
(Mux.hs:830-838). Here the job itself reports a failure with :meth:`fail`;
:meth:`vibe.core.multiplexer.mux.Multiplexer.run` waits on :meth:`failed`
alongside the muxer and the demuxer and ends with the first one.

The jobs are asyncio tasks of the mux's event loop. A job starts when it is
forked, not when ``run`` starts: a mini-protocol waits on its channel's start
(:meth:`~vibe.core.multiplexer.mux.MiniProtocolChannel.start`) anyway, and
nothing reaches an on-demand channel before the demuxer runs.
"""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

from vibe.core.multiplexer.errors import MuxClosedError

__all__ = ["JobPool"]


class JobPool:
    """``JobPool`` (JobPool.hs:56-62) with the monitor's view of job failures.

    The jobs are kept in the order they were forked (``jobsVar``, a map keyed
    by ``(group, ThreadId)``), and a finished job removes itself
    (``deregister``, :138-144).
    """

    __slots__ = ("_jobs", "_closing", "_failure", "_failed")

    def __init__(self) -> None:
        self._jobs: dict[asyncio.Task[Any], None] = {}
        self._closing = False
        self._failure: BaseException | None = None
        self._failed: asyncio.Event | None = None

    @property
    def closing(self) -> bool:
        """``True`` once :meth:`close` has begun: the mux is stopping or has failed."""
        return self._closing

    @property
    def failure(self) -> BaseException | None:
        """The first exception a job reported with :meth:`fail`, if any."""
        return self._failure

    def __len__(self) -> int:
        return len(self._jobs)

    def fork_job(self, coro: Coroutine[Any, Any, Any], name: str) -> asyncio.Task[Any]:
        """``forkJob`` (JobPool.hs:112-176): run ``coro`` as a job of this pool.

        Raises:
            MuxClosedError: The pool is closed (the mux has stopped or failed).
        """
        if self._closing:
            coro.close()
            raise MuxClosedError("the mux is shut down: no new mini-protocol run")
        task = asyncio.get_running_loop().create_task(coro, name=name)
        self._jobs[task] = None
        task.add_done_callback(self._deregister)
        return task

    def _deregister(self, task: asyncio.Task[Any]) -> None:
        self._jobs.pop(task, None)

    def fail(self, exc: BaseException) -> None:
        """A job threw: ``JobResult``'s ``MiniProtocolException`` (Mux.hs:830-838), a failure of the mux.

        The first failure is kept; the mux waiting in :meth:`failed` ends
        with it.
        """
        if self._failure is None:
            self._failure = exc
        self._event().set()

    async def failed(self) -> BaseException:
        """Wait until a job fails; return its exception."""
        await self._event().wait()
        assert self._failure is not None
        return self._failure

    def _event(self) -> asyncio.Event:
        if self._failed is None:
            self._failed = asyncio.Event()
            if self._failure is not None:
                self._failed.set()
        return self._failed

    async def close(self) -> None:
        """``closeJobPool`` (JobPool.hs:105-109): cancel every job, oldest first.

        Each job is cancelled and waited for before the next, as
        ``mapM_ uninterruptibleCancel`` does; a cancellation of the caller
        while it waits is held until every job has ended, then re-raised.
        Safe to call more than once; no job can be forked afterwards.
        """
        self._closing = True
        interrupted = False
        for job in list(self._jobs):
            job.cancel()
            while not job.done():
                try:
                    await asyncio.wait((job,))
                except asyncio.CancelledError:
                    interrupted = True
        if interrupted:
            raise asyncio.CancelledError
