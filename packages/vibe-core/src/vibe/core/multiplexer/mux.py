"""Ouroboros multiplexer: mini-protocol channels over one bearer.

Port of the Haskell mux (ouroboros-network f4bf3dd0,
vendor/ouroboros-network/network-mux/src/Network/Mux.hs) on the egress and
ingress paths of :mod:`vibe.core.multiplexer.egress` and
:mod:`vibe.core.multiplexer.ingress`:

* :class:`MiniProtocolChannel` is ``muxChannel`` (Mux.hs:847-916): ``send``
  appends to the channel's Wanton on the shared egress queue, ``recv`` reads
  the channel's byte-counted ingress queue.
* :meth:`Multiplexer.run` is ``run`` (Mux.hs:207-330): it runs the muxer
  and the demuxer, and a mux error from either fails the whole mux
  (``MuxerException`` / ``DemuxerException``, Mux.hs:631-660), as does a
  mini-protocol run of its job pool that throws: ``run`` cancels the runs
  still going, closes every channel and the bearer, and raises it. The peer
  closing the connection ends ``run`` normally.

Mini-protocols are keyed by ``(MiniProtocolNum, MiniProtocolDir)``, here
``(protocol_id, is_initiator)`` in the local direction; the demuxer flips the
wire direction (Ingress.hs:127-129).

* :meth:`MiniProtocolChannel.start` is ``runMiniProtocolSTM``
  (Mux.hs:930-990) together with the monitor's on-demand start
  (``EventStartOnDemand``, ``EventStartOnDemandAny``, ``doStartOnDemand``;
  Mux.hs:581-606, 694-803): a ``StartOnDemand`` direction runs once its own
  first SDU is queued, a ``StartOnDemandAny`` one on its own first SDU or
  when any ``StartOnDemand`` direction of the same mux starts. The pending
  Any directions are :class:`OnDemandStart`, the monitor's
  ``mcOnDemandAnyProtocols`` (``MonitorCtx``, Mux.hs:472-482).

* :meth:`MiniProtocolChannel.run_mini_protocol` is ``runMiniProtocol``
  (Mux.hs:1048-1060; ``runMiniProtocolSTM``, :930-1003) with the job it
  starts, ``miniProtocolJob`` (Mux.hs:321-396), in the mux's job pool (``withJobPool``, Mux.hs:280-290;
  :class:`~vibe.core.multiplexer.job_pool.JobPool`): the run waits for its
  start, runs the action, and at a clean end makes the end-of-run checks
  (``UnexpectedIngress`` for a ``StartEagerly`` direction with bytes left),
  marks the direction idle and pushes the action's unread bytes back to the
  ingress queue (``pushBackIngressQueue``, Mux.hs:366-393). A run that
  throws fails the mux (``MiniProtocolException``, Mux.hs:614-621); when the
  mux stops or fails, the runs still going are cancelled
  (``closeJobPool``) and their completions answer ``Shutdown``.

Not ported here (see docs/specs/gaps/networking.md, the M7.7.2 entry): the
wait for the run's egress to drain before it is marked idle
(``readTVar w >>= check . BL.null``, Mux.hs:386), the monitor ending the mux
when a run is cancelled from outside it (``CmdMiniProtocolKilled``,
Mux.hs:397-436; the direction is killed, but the mux runs on), and the mux
counters.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from vibe.core.multiplexer.bearer import BearerClosedError
from vibe.core.multiplexer.egress import (
    BATCH_SIZE,
    SDU_SIZE,
    EgressQueue,
    Wanton,
    channel_send,
    muxer,
)
from vibe.core.multiplexer.errors import (
    IngressQueueOverRun,
    MuxClosedError,
    MuxError,
    MuxShutdown,
    ProtocolAlreadyRunning,
    UnexpectedIngress,
)
from vibe.core.multiplexer.ingress import (
    IngressQueue,
    MiniProtocolStatus,
    StartMode,
    demuxer,
)
from vibe.core.multiplexer.job_pool import JobPool
from vibe.core.multiplexer.segment import MuxSegment

logger = logging.getLogger(__name__)

#: Kept for callers of the old name: the error is Haskell's
#: ``IngressQueueOverRun``, which fails the whole mux.
IngressOverflowError = IngressQueueOverRun


class MuxBearer(Protocol):
    """What the mux needs of a bearer (Haskell: ``Network.Mux.Types.Bearer``)."""

    async def read_segment(self) -> MuxSegment: ...

    async def write_many(self, segments: list[MuxSegment]) -> None: ...

    async def close(self) -> None: ...


class OnDemandStart:
    """The directions of one mux waiting for a ``StartOnDemandAny`` start.

    Haskell: ``mcOnDemandAnyProtocols`` of the monitor's ``MonitorCtx``
    (Mux.hs:472-482). A ``StartOnDemand`` direction needs no entry: it waits
    on its own ingress queue, as the monitor's ``mcOnDemandProtocols`` wait
    does (Mux.hs:592-598). Every channel a :class:`Multiplexer` registers
    shares the mux's instance; a channel built on its own has a private one.
    """

    __slots__ = ("pending",)

    def __init__(self) -> None:
        #: Each waiting Any channel and the event that releases it.
        self.pending: dict[MiniProtocolChannel, asyncio.Event] = {}

    def start_all(self) -> None:
        """``mapM_ (uncurry doStartOnDemand) mcOnDemandAnyProtocols`` and empty the map.

        ``EventStartOnDemand`` (Mux.hs:757-763) and ``EventStartOnDemandAny``
        (:767-770): each pending Any direction is ``StatusRunning``
        (``doStartOnDemand``, :786) and its waiter released.
        """
        pending, self.pending = self.pending, {}
        for channel, released in pending.items():
            if not channel.is_closed:
                channel.status = MiniProtocolStatus.RUNNING
            released.set()


class MiniProtocolChannel:
    """One mini-protocol direction's byte channel over the mux.

    Haskell: ``muxChannel`` (Mux.hs:847-916) with the mini-protocol's
    ``MiniProtocolState`` (``miniProtocolIngressQueue``,
    ``miniProtocolStatusVar``; Types.hs) and its ``MiniProtocolInfo`` limits
    and start mode.

    Args:
        protocol_id: ``MiniProtocolNum`` (0..32767).
        is_initiator: ``True`` for ``InitiatorDir``.
        max_ingress_size: ``maximumIngressQueue`` in bytes, SDU headers
            included (Types.hs:109-117). ``0`` means no limit: the shim
            default until the node-to-node and node-to-client protocol tables
            set the Haskell budgets.
        start_mode: ``miniProtocolStartMode``; the default ``ON_DEMAND``
            queues ingress whatever the status.
        egress_queue: the mux's egress queue. A channel made on its own gets a
            private one, which nothing serves.
        on_demand: the mux's :class:`OnDemandStart`. A channel made on its
            own gets a private one, so only its own data starts it.
        jobs: the mux's :class:`~vibe.core.multiplexer.job_pool.JobPool`,
            which :meth:`run_mini_protocol` runs in. A channel made on its own
            gets a private one, which no mux closes and whose failures fail
            nothing but the run's completion.
    """

    __slots__ = (
        "protocol_id",
        "is_initiator",
        "max_ingress_size",
        "start_mode",
        "status",
        "ingress",
        "egress_queue",
        "_wanton",
        "_closed",
        "_on_demand",
        "_jobs",
        "_run_pending",
    )

    def __init__(
        self,
        protocol_id: int,
        is_initiator: bool,
        max_ingress_size: int = 0,
        *,
        start_mode: StartMode = StartMode.ON_DEMAND,
        egress_queue: EgressQueue | None = None,
        on_demand: OnDemandStart | None = None,
        jobs: JobPool | None = None,
    ) -> None:
        self.protocol_id = protocol_id
        self.is_initiator = is_initiator
        self.max_ingress_size = max_ingress_size
        self.start_mode = start_mode
        #: ``StatusIdle`` until a run marks it (``newTVarIO StatusIdle``, Mux.hs:184).
        self.status = MiniProtocolStatus.IDLE
        self.ingress = IngressQueue()
        self.egress_queue = egress_queue if egress_queue is not None else EgressQueue()
        self._wanton = Wanton()
        self._closed = False
        self._on_demand = on_demand if on_demand is not None else OnDemandStart()
        self._jobs = jobs if jobs is not None else JobPool()
        #: A run was asked for and has not ended (its job sets the status).
        self._run_pending = False

    def __repr__(self) -> str:
        d = "initiator" if self.is_initiator else "responder"
        return f"MiniProtocolChannel({self.protocol_id}, {d}, {self.status.value})"

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def egress_buffered(self) -> int:
        """Bytes sent on this channel that the muxer has not taken yet."""
        return len(self._wanton)

    async def send(self, payload: bytes) -> None:
        """``send`` (Mux.hs:871-900): queue bytes for the muxer.

        Waits while :data:`~vibe.core.multiplexer.egress.EGRESS_SOFT_BUFFER_LIMIT`
        bytes or more are still waiting; the message itself is taken whole and
        split into SDUs by the muxer.

        Raises:
            MuxClosedError: If the channel has been closed, including while
                the send waited for space (Haskell cancels the job blocked in
                the ``retry`` when the mux ends, Mux.hs:280-290).
        """
        if self._closed:
            raise MuxClosedError(f"channel for protocol {self.protocol_id} is closed")
        await channel_send(
            self.egress_queue, self._wanton, self.protocol_id, self.is_initiator, payload
        )

    async def recv(self) -> bytes:
        """``recv`` (Mux.hs:902-916): ingress bytes from the peer.

        Waits until something is queued. The first read after the queue was
        empty takes the whole queue out of the byte count
        (``takeIngressQueue``); the bytes come back one SDU payload per read.

        Raises:
            MuxClosedError: If the channel is closed and nothing is left to read.
        """
        while True:
            payload = self.ingress.take()
            if payload is not None:
                return payload
            if self._closed:
                raise MuxClosedError(f"channel for protocol {self.protocol_id} is closed")
            await self.ingress.wait()

    async def start(self) -> None:
        """Start a run of this direction by its start mode; return once it runs.

        Haskell: ``runMiniProtocolSTM`` (Mux.hs:930-990) and the monitor's
        start of the run (Mux.hs:581-606, 694-803). The caller runs the
        mini-protocol once this returns and calls :meth:`mark_idle` after a
        clean end, as the job does (Mux.hs:387).

        * ``StartEagerly``: ``StatusRunning`` at once.
        * ``StartOnDemand``: ``StatusStartOnDemand`` until the ingress queue
          is non-empty (``checkNonEmptyQueue``, :805-808), then
          ``StatusRunning``, and every pending ``StartOnDemandAny``
          direction of the mux starts with it (``EventStartOnDemand``,
          :747-765).
        * ``StartOnDemandAny``: ``StatusStartOnDemandAny`` until its own
          ingress queue is non-empty, which starts every pending Any
          direction (``EventStartOnDemandAny``, :767-770), or until a
          ``StartOnDemand`` direction of the mux starts.

        The queue counts as non-empty while it holds bytes queued or staged
        (``bool(self.ingress)``): bytes a finished run did not read start the
        next run at once, as Haskell's pushed-back trailing bytes do
        (:390-393). The start does not consume them.

        A cancelled start leaves the direction ``StatusIdle`` and out of the
        pending set.

        Raises:
            MuxClosedError: The channel is closed, or closes while the start
                waits (Haskell: ``Shutdown``, :956-961).
            ProtocolAlreadyRunning: The status is not ``StatusIdle``
                (:962-965).
        """
        if self._closed:
            raise MuxClosedError(f"channel for protocol {self.protocol_id} is closed")
        if self.status is not MiniProtocolStatus.IDLE:
            raise ProtocolAlreadyRunning(self.protocol_id, self.is_initiator, self.status)
        mode = self.start_mode
        if mode is StartMode.EAGERLY:
            self.status = MiniProtocolStatus.RUNNING
            return
        if mode is StartMode.ON_DEMAND:
            self.status = MiniProtocolStatus.START_ON_DEMAND
            try:
                while not self.ingress:
                    if self._closed:
                        break
                    await self.ingress.wait()
            except BaseException:
                self._abandon_start()
                raise
            if self._closed:
                raise MuxClosedError(f"channel for protocol {self.protocol_id} is closed")
            self.status = MiniProtocolStatus.RUNNING
            self._on_demand.start_all()
            return
        await self._start_on_demand_any()

    async def _start_on_demand_any(self) -> None:
        """The ``StartOnDemandAny`` branch of :meth:`start`."""
        self.status = MiniProtocolStatus.START_ON_DEMAND_ANY
        released = asyncio.Event()
        self._on_demand.pending[self] = released
        try:
            while not released.is_set():
                if self._closed:
                    break
                if self.ingress:
                    self._on_demand.start_all()
                    break
                own = asyncio.ensure_future(self.ingress.wait())
                other = asyncio.ensure_future(released.wait())
                try:
                    await asyncio.wait((own, other), return_when=asyncio.FIRST_COMPLETED)
                finally:
                    own.cancel()
                    other.cancel()
        except BaseException:
            self._abandon_start()
            raise
        if self._closed:
            self._on_demand.pending.pop(self, None)
            raise MuxClosedError(f"channel for protocol {self.protocol_id} is closed")

    def _abandon_start(self) -> None:
        """Undo a start that did not complete: out of the pending set, ``StatusIdle``."""
        self._on_demand.pending.pop(self, None)
        if not self._closed:
            self.status = MiniProtocolStatus.IDLE

    def mark_running(self) -> None:
        """Set ``StatusRunning``, as starting the mini-protocol does (Mux.hs:786, 964-970)."""
        self.status = MiniProtocolStatus.RUNNING

    def mark_idle(self) -> None:
        """Set ``StatusIdle``, as a mini-protocol's clean exit does (Mux.hs:387)."""
        self.status = MiniProtocolStatus.IDLE

    def run_mini_protocol[A](
        self, action: Callable[[MiniProtocolChannel], Awaitable[tuple[A, bytes | None]]]
    ) -> MiniProtocolCompletion[A]:
        """``runMiniProtocol``: run ``action`` once on this direction, as a job of the mux.

        Haskell: ``runMiniProtocol`` / ``runMiniProtocolSTM`` (Mux.hs:930-1060)
        and the job the monitor forks for it, ``miniProtocolJob``
        (Mux.hs:321-396). ``action`` is the mini-protocol: it gets this
        channel and returns its result and the bytes it read and did not use
        (the driver's ``Maybe bytes``, as ``runPeerWithLimits`` returns it),
        or ``None``. The job:

        1. waits for the start by the start mode (:meth:`start`);
        2. runs ``action``;
        3. on a clean end, in the order of the job's last transaction
           (Mux.hs:366-393): a ``StartEagerly`` direction with bytes still
           in its ingress queue or in the remainder is
           :class:`~vibe.core.multiplexer.errors.UnexpectedIngress`; the
           direction goes ``StatusIdle``; the remainder is pushed back to the
           front of the ingress queue (``pushBackIngressQueue``), so the next
           run starts on it at once;
        4. if anything throws, the run's completion holds the exception and
           the mux fails with it (``MiniProtocolException``, Mux.hs:614-621);
           a closed channel or bearer is the mux already ending and fails
           nothing more.

        When the mux stops or fails, the job is cancelled with the rest of
        the pool (``closeJobPool``) and the completion answers
        :class:`~vibe.core.multiplexer.errors.MuxShutdown`, also for a job
        cancelled before it first ran (:meth:`_job_ended`).

        Raises:
            MuxShutdown: The channel is closed: the mux has stopped or
                failed (Mux.hs:954-959).
            ProtocolAlreadyRunning: A run of this direction has not ended,
                or the direction was killed (Mux.hs:962-965).
        """
        if self._closed:
            raise MuxShutdown(self._jobs.failure)
        if self._run_pending or self.status is not MiniProtocolStatus.IDLE:
            raise ProtocolAlreadyRunning(self.protocol_id, self.is_initiator, self.status)
        completion: MiniProtocolCompletion[A] = MiniProtocolCompletion()
        d = "initiator" if self.is_initiator else "responder"
        self._run_pending = True
        try:
            job = self._jobs.fork_job(
                self._mini_protocol_job(action, completion),
                name=f"prtcl-{self.protocol_id}.{d}",
            )
        except BaseException:
            self._run_pending = False
            raise
        job.add_done_callback(lambda _job: self._job_ended(completion))
        return completion

    def _job_ended(self, completion: MiniProtocolCompletion[Any]) -> None:
        """The job's task is done: answer ``Shutdown`` if the job never did.

        A task cancelled before its first step never runs the coroutine
        body, so the job's own handlers in :meth:`_mini_protocol_job` never
        run either: ``closeJobPool`` cancels a run forked in the same turn
        the mux stops in this way. Haskell answers the completion from the
        mux status, not from the job (``completionAction``, Mux.hs:992-1003:
        ``Shutdown`` once the status is ``Stopping``, ``Stopped`` or
        ``Failed`` and the completion is empty), and a job cancelled from
        outside the mux kills its direction first (``handleAsyncException``,
        Mux.hs:428-436). This callback does both for a job that ended without
        setting its completion, and frees the direction for the next run.
        """
        if not completion.done():
            if not self._jobs.closing:
                self.kill()
            completion.set_exception(MuxShutdown(self._jobs.failure))
        self._run_pending = False

    async def _mini_protocol_job[A](
        self,
        action: Callable[[MiniProtocolChannel], Awaitable[tuple[A, bytes | None]]],
        completion: MiniProtocolCompletion[A],
    ) -> None:
        """``miniProtocolJob``'s ``jobAction`` and its handlers (Mux.hs:358-436)."""
        try:
            await self.start()
            result, remainder = await action(self)
            self._end_run(remainder)
        except asyncio.CancelledError:
            # closeJobPool (the mux stopping or failing), or a cancel from
            # outside the mux. Haskell's handleAsyncException kills the
            # direction (StatusKilled, dropIngressQueue, Mux.hs:428-436).
            if not self._jobs.closing:
                self.kill()
            completion.set_exception(MuxShutdown(self._jobs.failure))
            raise
        except (MuxClosedError, BearerClosedError) as exc:
            completion.set_exception(exc)
        except Exception as exc:
            completion.set_exception(exc)
            self._jobs.fail(exc)
        else:
            completion.set_result(result)
        finally:
            self._run_pending = False

    def _end_run(self, remainder: bytes | None) -> None:
        """The clean end of a run: the job's last transaction (Mux.hs:366-393).

        Raises:
            UnexpectedIngress: A ``StartEagerly`` direction ends with bytes in
                its ingress queue or in ``remainder`` (Mux.hs:374-380).
        """
        if self.start_mode is StartMode.EAGERLY and (self.ingress or remainder):
            raise UnexpectedIngress(self.protocol_id, self.is_initiator)
        if not self._closed:
            self.status = MiniProtocolStatus.IDLE
        self.ingress.push_back(remainder)

    def kill(self) -> None:
        """``StatusKilled`` and ``dropIngressQueue`` (Mux.hs:430-433).

        Later ingress is discarded but counted (Ingress.hs:151-156).
        """
        self.status = MiniProtocolStatus.KILLED
        self.ingress.drop()

    def close(self) -> None:
        """Close the channel: ``send`` fails, ``recv`` fails once drained.

        A ``send`` blocked at the soft limit is woken and raises
        :class:`MuxClosedError`, as Haskell's job cancellation ends a ``send``
        blocked in its ``retry`` when the mux stops or fails
        (``withJobPool``, Mux.hs:280-290). Ingress that arrives afterwards is
        discarded but counted, as for a killed mini-protocol. Safe to call
        more than once.
        """
        if self._closed:
            return
        self._closed = True
        self.status = MiniProtocolStatus.KILLED
        self.ingress.wake()
        self._wanton.close()


class MiniProtocolCompletion[A]:
    """The completion of one mini-protocol run: ``runMiniProtocol``'s STM action.

    Haskell: the ``STM m (Either SomeException a)`` that ``runMiniProtocol``
    returns (``completionAction``, Mux.hs:992-1003): the run's result, its
    exception, or ``Shutdown`` when the mux ended first. :meth:`wait` returns
    the result or raises the exception; it can be awaited any number of
    times, and cancelling a waiter does not touch the run.
    """

    __slots__ = ("_outcome", "_done")

    def __init__(self) -> None:
        self._outcome: tuple[bool, Any] | None = None
        self._done = asyncio.Event()

    def done(self) -> bool:
        """``True`` once the run has completed, failed or been shut down."""
        return self._outcome is not None

    def set_result(self, result: A) -> None:
        if self._outcome is None:
            self._outcome = (True, result)
            self._done.set()

    def set_exception(self, exc: BaseException) -> None:
        if self._outcome is None:
            self._outcome = (False, exc)
            self._done.set()

    async def wait(self) -> A:
        """Wait for the run; return its result or raise what ended it."""
        await self._done.wait()
        assert self._outcome is not None
        ok, value = self._outcome
        if ok:
            return value  # type: ignore[no-any-return]
        raise value


class Multiplexer:
    """Mini-protocol channels over one bearer: the muxer and the demuxer.

    Haskell: ``Network.Mux.new`` registers the mini-protocols and
    ``Network.Mux.run`` (Mux.hs:207-330) forks the muxer and demuxer jobs.

    Args:
        bearer: reads SDUs (``read_segment``) and writes batches
            (``write_many``).
        is_initiator: the direction :meth:`add_protocol` registers.
        sdu_size: the most payload bytes per SDU; the socket bearer's
            12,288 (Bearer.hs:86).
        batch_size: the bytes, headers included, past which a batch is
            written; the socket bearer's 131,072 (Bearer.hs:87).
        egress_interval: the muxer's poll interval in seconds; 0, as
            ``defaultEgressPollInterval`` (Diffusion/Configuration.hs:115-116).
    """

    __slots__ = (
        "_bearer",
        "_is_initiator",
        "_channels",
        "_egress",
        "_sdu_size",
        "_batch_size",
        "_egress_interval",
        "_sender_task",
        "_receiver_task",
        "_running",
        "_closed",
        "_failure",
        "_on_demand",
        "_jobs",
    )

    def __init__(
        self,
        bearer: MuxBearer,
        is_initiator: bool,
        *,
        sdu_size: int = SDU_SIZE,
        batch_size: int = BATCH_SIZE,
        egress_interval: float = 0.0,
    ) -> None:
        if sdu_size <= 0:
            raise ValueError(f"sdu_size must be positive, got {sdu_size}")
        self._bearer = bearer
        self._is_initiator = is_initiator
        self._channels: dict[tuple[int, bool], MiniProtocolChannel] = {}
        self._egress = EgressQueue()
        self._sdu_size = sdu_size
        self._batch_size = batch_size
        self._egress_interval = egress_interval
        self._sender_task: asyncio.Task[None] | None = None
        self._receiver_task: asyncio.Task[None] | None = None
        self._running = False
        self._closed = False
        self._failure: BaseException | None = None
        #: The monitor's pending ``StartOnDemandAny`` directions (MonitorCtx).
        self._on_demand = OnDemandStart()
        #: The mini-protocol runs (``withJobPool``, Mux.hs:280-290).
        self._jobs = JobPool()

    @property
    def is_initiator(self) -> bool:
        return self._is_initiator

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def failure(self) -> BaseException | None:
        """The mux error that failed the mux (Haskell: ``Failed e``), if any."""
        return self._failure

    def _register(
        self, protocol_id: int, is_initiator: bool, max_ingress_size: int, start_mode: StartMode
    ) -> MiniProtocolChannel:
        channel = MiniProtocolChannel(
            protocol_id=protocol_id,
            is_initiator=is_initiator,
            max_ingress_size=max_ingress_size,
            start_mode=start_mode,
            egress_queue=self._egress,
            on_demand=self._on_demand,
            jobs=self._jobs,
        )
        self._channels[(protocol_id, is_initiator)] = channel
        return channel

    def _check_new(self, protocol_id: int) -> None:
        if self._closed:
            raise MuxClosedError("multiplexer is closed")
        if not (0 <= protocol_id <= 0x7FFF):
            raise ValueError(f"protocol_id must be 0..32767, got {protocol_id}")

    def add_protocol(
        self,
        protocol_id: int,
        max_ingress_size: int = 0,
        *,
        start_mode: StartMode = StartMode.ON_DEMAND,
    ) -> MiniProtocolChannel:
        """Register a mini-protocol in the mux's own direction; return its channel.

        Shim over Haskell's ``MiniProtocolInfo`` list (``Network.Mux.new``,
        Mux.hs:142-166) kept for the existing callers: a ``Multiplexer`` made
        with ``is_initiator=True`` registers ``InitiatorDir``, otherwise
        ``ResponderDir``. For both directions use :meth:`add_protocol_pair`.

        Args:
            protocol_id: The mini-protocol number (0-32767).
            max_ingress_size: ``maximumIngressQueue`` in bytes, headers
                included; 0 = no limit.
            start_mode: ``miniProtocolStartMode``.

        Raises:
            ValueError: If the (protocol_id, direction) is already registered or out of range.
            MuxClosedError: If the multiplexer has been closed.
        """
        self._check_new(protocol_id)
        if (protocol_id, self._is_initiator) in self._channels:
            d = "initiator" if self._is_initiator else "responder"
            raise ValueError(f"protocol {protocol_id} direction {d} is already registered")
        return self._register(protocol_id, self._is_initiator, max_ingress_size, start_mode)

    def add_protocol_pair(
        self,
        protocol_id: int,
        max_ingress_size: int = 0,
        *,
        initiator_start_mode: StartMode = StartMode.ON_DEMAND,
        responder_start_mode: StartMode = StartMode.ON_DEMAND,
    ) -> tuple[MiniProtocolChannel, MiniProtocolChannel]:
        """Register both directions of a mini-protocol (``InitiatorResponderMode``).

        Returns ``(initiator_channel, responder_channel)``. Shim kept for the
        existing callers; see :meth:`add_protocol`.

        Raises:
            ValueError: If either direction is already registered or protocol_id
                is out of range.
            MuxClosedError: If the multiplexer has been closed.
        """
        self._check_new(protocol_id)
        if (protocol_id, True) in self._channels or (protocol_id, False) in self._channels:
            raise ValueError(f"protocol {protocol_id} is already registered")
        init = self._register(protocol_id, True, max_ingress_size, initiator_start_mode)
        resp = self._register(protocol_id, False, max_ingress_size, responder_start_mode)
        return init, resp

    async def run(self) -> None:
        """Run the muxer and the demuxer until the connection ends or fails.

        Haskell: ``Network.Mux.run`` (Mux.hs:207-330). The peer closing the
        connection, or a write to a closed bearer, ends ``run`` normally. A
        mux error (``UnknownMiniProtocol``, ``InitiatorOnly``,
        ``UnexpectedIngress``, ``IngressQueueOverRun``, ``SDUDecodeError``)
        fails the whole mux, and so does the exception of a mini-protocol run
        of the job pool (:meth:`MiniProtocolChannel.run_mini_protocol`;
        ``MiniProtocolException``, Mux.hs:614-621). Either way the runs still
        going are cancelled (``closeJobPool`` on leaving ``withJobPool``,
        Mux.hs:280-290), every channel is closed, and on a failure the bearer
        is closed and the error raised.

        Raises:
            MuxClosedError: If the multiplexer has already been closed.
            Exception: The mux error or mini-protocol exception that failed
                the mux.
        """
        if self._closed:
            raise MuxClosedError("multiplexer is closed")
        if self._running:
            raise MuxError("multiplexer is already running")

        self._running = True
        self._sender_task = asyncio.create_task(self._sender_loop(), name="mux-sender")
        self._receiver_task = asyncio.create_task(self._receiver_loop(), name="mux-receiver")
        job_failed = asyncio.create_task(self._jobs.failed(), name="mux-job-failed")
        failure: BaseException | None = None
        try:
            done, pending = await asyncio.wait(
                [self._sender_task, self._receiver_task, job_failed],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError, Exception:
                    pass
            for task in done:
                if task.cancelled():
                    continue
                if task is job_failed:
                    failure = task.result()
                    break
                exc = task.exception()
                if exc is not None and not isinstance(exc, MuxClosedError):
                    failure = exc
                    break
        finally:
            self._running = False
            if not job_failed.done():
                job_failed.cancel()
            if failure is not None:
                self._failure = failure
                # The shutdown cause the cancelled runs' completions carry.
                self._jobs.fail(failure)
            try:
                await self._jobs.close()
            finally:
                self._shutdown_channels()
                if failure is not None:
                    logger.info("mux failed: %s (%s)", failure, type(failure).__name__)
                    await self._bearer.close()
        if failure is not None:
            raise failure

    async def close(self) -> None:
        """Shut down the multiplexer: cancel tasks and runs, close channels, close bearer.

        Haskell: ``Network.Mux.stop`` (Mux.hs:191-197), after which ``run``
        leaves ``withJobPool`` and the mini-protocol runs still going are
        cancelled (``closeJobPool``, Mux.hs:280-290), before any channel is
        closed. Safe to call more than once.
        """
        if self._closed:
            return
        self._closed = True
        for task in (self._sender_task, self._receiver_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError, Exception:
                    pass
        try:
            await self._jobs.close()
        finally:
            self._shutdown_channels()
            await self._bearer.close()

    def _shutdown_channels(self) -> None:
        """Close all registered channels."""
        for channel in self._channels.values():
            channel.close()

    async def _sender_loop(self) -> None:
        """The muxer job (Egress.hs:177-230); a closed bearer ends it."""
        try:
            await muxer(
                self._egress,
                self._bearer,
                sdu_size=self._sdu_size,
                batch_size=self._batch_size,
                egress_interval=self._egress_interval,
            )
        except (BearerClosedError, ConnectionError) as exc:
            logger.debug("sender: bearer disconnected: %s", exc)

    async def _receiver_loop(self) -> None:
        """The demuxer job (Ingress.hs:102-161); the peer closing ends it."""
        try:
            await demuxer(self._channels, self._bearer)
        except (BearerClosedError, ConnectionError) as exc:
            logger.debug("receiver: bearer disconnected: %s", exc)
        except asyncio.IncompleteReadError:
            logger.debug("receiver: incomplete read — bearer disconnected")
