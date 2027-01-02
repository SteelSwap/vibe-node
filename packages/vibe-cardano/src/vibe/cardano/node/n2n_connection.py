"""The per-connection initiator runner: one outbound connection's initiator apps, each on its own thread.

The N2N initiator apps (:mod:`vibe.cardano.node.n2n_apps`) are blocking
functions of ``(version, context, channel)``. This module is the connection
layer that starts them over a connection's
:class:`~vibe.core.multiplexer.mux.Multiplexer` and ends the connection when
one of them fails, as Haskell's connection handler, peer state actions and
mux do:

* ``ConnectionHandler.makeConnectionHandler``'s outbound handler (ouroboros-network
  f4bf3dd0, ``ouroboros-network/framework/lib/Ouroboros/Network/ConnectionHandler.hs:339-394``):
  after the handshake, a ``controlMessageBundle`` of three ``newTVarIO
  Continue`` (hot, warm, established; :class:`ControlMessageBundle`), then
  ``Mx.run mux bearer`` in the handler's thread (here the mux's own thread
  and event loop, when the runner owns the mux);
* ``startProtocols`` (``ouroboros-network/lib/Ouroboros/Network/PeerSelection/PeerStateActions.hs:1149-1196``):
  for each initiator of a temperature, ``Mux.runMiniProtocol`` with the
  context ``mkInitiatorContext tok isBigLedgerPeer extraFlags`` (:452-470,
  :func:`mk_initiator_context`): the established protocols at
  ``establishPeerConnection`` (:828-829), the hot ones at
  ``activatePeerConnection`` (:979); the bundle is ``nodeToNodeProtocols``
  (cardano-diffusion ``Cardano/Network/NodeToNode.hs:259-334``): chain-sync,
  block-fetch and tx-submission hot, keep-alive and peer sharing established;
* ``runMiniProtocol`` (network-mux ``Network/Mux.hs:1003-1060``): each runs
  in a thread of the mux's job pool over ``muxChannel`` (:850-917); the
  mux's ``monitor`` (:600-660) leaves a protocol that returns alone and
  fails the mux with the exception of one that throws, which ends ``Mx.run``
  and so the connection and every other protocol thread.

* ``peerMonitoringLoop`` (PeerStateActions.hs:662-770): a hot protocol
  that returns deactivates the connection (``deactivatePeerConnection``,
  :985-1030: ``Terminate`` to the hot variable, the other hot protocols
  given ``spsDeactivateTimeout``, 300 s, ``Diffusion/Policies.hs:31-32``,
  to end); an established one that returns closes it
  (``closePeerConnection``, :1048-1110: ``Terminate`` to every variable,
  ``spsCloseConnectionTimeout``, 120 s, ``Diffusion/Policies.hs:41-42``).
  Once every hot protocol has returned the connection is warm and stays up
  (``AllSucceeded``: ``PeerWarm``, :1006-1014); a later
  :meth:`InitiatorConnection.start_protocols` of the hot temperature is
  ``activatePeerConnection`` (:952-979): ``Continue`` to the hot variable
  and the hot protocols started again on the same mux. Haskell's governor
  re-promotes a warm local root once the delay ``monitorPeerConnection``
  (:908-948) computed from the return values has passed: ``returnPolicy``
  (ouroboros-consensus ``Ouroboros/Consensus/Node/ExitPolicy.hs:24-37``) and
  the governor's ``connections`` (``PeerSelection/Governor/Monitor.hs:114-190``). vibe has no governor (m7.7.12c), so the
  runner does it itself when it is given a ``return_policy``
  (:func:`node_to_node_return_policy`): on going warm it arms that delay,
  then starts the hot protocols again. :attr:`InitiatorConnection.peer_status`
  is ``pchPeerStatus`` (:437).

Here each app's thread is a linked thread of a registry private to the
connection, and reaches the mux loop through a
:class:`~vibe.core.multiplexer.thread_channel.LoopChannel` (the thread model
Elder decided, 2026-12-26: one OS thread per app; with M7.7.11b's
tx-submission client, four per upstream peer, Elder, 2026-12-29). The monitor
waits in STM on the apps' results, on start requests and on the two
timeouts (``registerDelay`` variables, :func:`vibe.core.timer.register_delay`),
with no polling. The
first app to raise, the mux's end, or a timeout ends the connection: the
runner cancels the apps still running, oldest first, each waited for, and
only then closes the mux. That is ``withJobPool``'s ``closeJobPool``
(network-mux ``Control/Concurrent/JobPool.hs:105-109``, ``mapM_
uninterruptibleCancel`` over the jobs keyed ``(group, ThreadId)``, :131),
which ends every mini-protocol thread with ``AsyncCancelled``: a channel of
network-mux never fails because the mux stops (``recv`` retries on an
empty ingress queue, Mux.hs:902-916), so a thread the teardown reaches
blocked in ``recv`` ends with the cancel, not with this mux's
``MuxClosedError`` (m7.7.12d; ``docs/specs/gaps/networking.md``). Once
every started app has returned, the runner closes the mux too. Peer sharing
runs in the responder bundle, so the hot set here is chain-sync, block-fetch
and tx-submission (since M7.7.11b) and the established set keep-alive.

m7.7.12d built this as a library. Since the m7.7.12c cutover
:class:`~vibe.cardano.node.static_peers.StaticPeerConnector` runs one per
outbound connection, over the connection's mux and channels, on a linked
thread of the node's registry, and redials when it ends.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import asyncio
import enum
import threading
from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.network.chainsync_client import (
    AskedToTerminate,
    ChainSyncClientResult,
    ControlMessage,
    ForkTooDeep,
    NoMoreIntersection,
    RolledBackPastIntersection,
)
from vibe.cardano.network.control_message import ControlMessageVar, write_control_messages
from vibe.cardano.network.node_to_node import (
    BLOCK_FETCH_MINI_PROTOCOL_NUM,
    CHAIN_SYNC_MINI_PROTOCOL_NUM,
    KEEP_ALIVE_MINI_PROTOCOL_NUM,
    TX_SUBMISSION_MINI_PROTOCOL_NUM,
)
from vibe.cardano.node.n2n_apps import ExpandedInitiatorContext, N2NInitiatorApps
from vibe.core.multiplexer.thread_channel import LoopChannel
from vibe.core.resource_registry import (
    AsyncCancelled,
    ExceptionInLinkedThread,
    ExitCaseException,
    ExitCaseSuccess,
    Thread,
    asyncio_run,
    general_bracket,
    with_registry,
)
from vibe.core.stm import BLOCKING, RetryTransaction, Transaction, TVar, atomically
from vibe.core.timer import register_delay

__all__ = [
    "INITIATOR_PROTOCOLS",
    "REPROMOTE_ERROR_DELAY",
    "ControlMessageBundle",
    "InitiatorConnection",
    "MiniProtocolOutcome",
    "PeerStatus",
    "ProtocolTemperature",
    "ReturnPolicy",
    "mk_initiator_context",
    "node_to_node_return_policy",
]


class ProtocolTemperature(enum.Enum):
    """``ProtocolTemperature`` (ouroboros-network ``Ouroboros/Network/Mux.hs``): ``Hot``, ``Warm``, ``Established``."""

    HOT = "Hot"
    WARM = "Warm"
    ESTABLISHED = "Established"


class PeerStatus(enum.Enum):
    """``PeerStatus`` (ouroboros-network ``Ouroboros/Network/PeerSelection/Types.hs:23-38``).

    The runner writes ``PeerWarm`` when the established protocols start,
    ``PeerHot`` when the hot ones start, ``PeerWarm`` again when they have all
    returned, and ``PeerCold`` once the connection has ended (``PeerCooling``,
    the connection manager's wait for the connection to close, is not
    modelled: the runner returns only once its mux is closed).
    """

    COLD = "PeerCold"
    COOLING = "PeerCooling"
    WARM = "PeerWarm"
    HOT = "PeerHot"


@dataclass(frozen=True, slots=True)
class ControlMessageBundle:
    """``TemperatureBundle (WithHot a) (WithWarm b) (WithEstablished c)`` of control-message variables.

    Haskell: the ``controlMessageBundle`` of the connection handler, three
    ``newTVarIO Continue`` (ConnectionHandler.hs:364-368), read with
    ``getControlVar tok`` (PeerStateActions.hs:317-320).
    """

    hot: ControlMessageVar = field(default_factory=ControlMessageVar)
    warm: ControlMessageVar = field(default_factory=ControlMessageVar)
    established: ControlMessageVar = field(default_factory=ControlMessageVar)

    def get(self, temperature: ProtocolTemperature) -> ControlMessageVar:
        """``getControlVar tok``."""
        if temperature is ProtocolTemperature.HOT:
            return self.hot
        if temperature is ProtocolTemperature.WARM:
            return self.warm
        return self.established

    def terminate(self) -> None:
        """``closePeerConnection``'s writes: ``Terminate`` to every temperature (PeerStateActions.hs:1058-1060)."""
        write_control_messages(
            (var, ControlMessage.TERMINATE) for var in (self.warm, self.established, self.hot)
        )


def mk_initiator_context(
    temperature: ProtocolTemperature,
    connection_id: Hashable,
    bundle: ControlMessageBundle,
    *,
    is_big_ledger_peer: bool = False,
    peer_trustable: bool = False,
) -> ExpandedInitiatorContext:
    """The context of an initiator of ``temperature`` on this connection.

    Haskell: ``mkInitiatorContext tok isBigLedgerPeer extraFlags`` (PeerStateActions.hs:452-470):
    ``eicConnectionId = connectionId``, ``eicControlMessage = readTVar
    (getControlVar tok appHandles)``; ``extraFlags`` is ``PeerTrustable``.
    """
    return ExpandedInitiatorContext(
        eic_connection_id=connection_id,
        eic_control_message=bundle.get(temperature),
        eic_is_big_ledger_peer=is_big_ledger_peer,
        eic_extra_flags=peer_trustable,
    )


#: The initiators this runner starts, by temperature: ``(label, mini-protocol
#: number, app)`` (``nodeToNodeProtocols``, ``Cardano/Network/NodeToNode.hs:259-334``, less
#: peer sharing; see the module docstring). The labels are ``labelThisThread``'s.
INITIATOR_PROTOCOLS: dict[ProtocolTemperature, tuple[tuple[str, int, str], ...]] = {
    ProtocolTemperature.ESTABLISHED: (
        ("KeepAliveClient", KEEP_ALIVE_MINI_PROTOCOL_NUM, "a_keep_alive_client"),
    ),
    ProtocolTemperature.WARM: (),
    ProtocolTemperature.HOT: (
        ("ChainSyncClient", CHAIN_SYNC_MINI_PROTOCOL_NUM, "a_chain_sync_client"),
        ("BlockFetchClient", BLOCK_FETCH_MINI_PROTOCOL_NUM, "a_block_fetch_client"),
        ("TxSubmissionClient", TX_SUBMISSION_MINI_PROTOCOL_NUM, "a_tx_submission_client"),
    ),
}

#: The label of the mux's outcome, when the runner runs the mux.
MUX = "Mux"

#: ``repromoteErrorDelay = 10`` (ouroboros-network
#: ``Ouroboros/Network/Diffusion/Policies.hs:82-83``): the node's
#: ``epErrorDelay``, the re-promotion delay of a mini-protocol that ended with
#: an exception (the consensus node passes it as ``daRepromoteErrorDelay``).
REPROMOTE_ERROR_DELAY = 10.0

#: ``RepromoteDelay`` of a return that is not chain-sync's
#: (``returnPolicy NoInitiatorResult``, ExitPolicy.hs:24-25).
_NO_INITIATOR_RESULT_DELAY = 10.0

#: ``spsDeactivateTimeout = deactivateTimeout`` (Diffusion/Policies.hs:31-32).
DEACTIVATE_TIMEOUT = 300.0
#: ``spsCloseConnectionTimeout = closeConnectionTimeout`` (Diffusion/Policies.hs:41-42).
CLOSE_CONNECTION_TIMEOUT = 120.0

#: How long :meth:`InitiatorConnection._close_mux` waits for the mux's close
#: (vibe-only: Haskell's ``Mux.stop`` only queues the shutdown; the 5 s bound
#: is the one the wait had before M7.7.12f).
CLOSE_MUX_WAIT_S = 5.0


def _acquire_nothing() -> None:
    """The acquire of :meth:`InitiatorConnection._record`'s bracket: the job holds no resource."""


_TEMPERATURE_OF = {
    label: temp for temp, protos in INITIATOR_PROTOCOLS.items() for label, _n, _a in protos
}


@dataclass(frozen=True, slots=True)
class MiniProtocolOutcome:
    """How one thread of the connection ended: its result, or what it raised.

    Haskell: the ``Either SomeException a`` of ``runMiniProtocol``'s
    completion action, ``MiniProtocolShutdown`` / ``MiniProtocolException``
    of the mux's job results (Mux.hs:836-840).
    """

    result: Any = None
    error: BaseException | None = None


#: ``SomeAsyncException``s: a mini-protocol thread killed from outside.
_ASYNC_EXCEPTIONS = (AsyncCancelled, ExceptionInLinkedThread)

#: A return policy over the connection's outcomes, by label: the re-promotion
#: delay in seconds, or ``None`` when no app has ended (``monitorPeerConnection``'s
#: ``Maybe RepromoteDelay``).
ReturnPolicy = Callable[[dict[str, MiniProtocolOutcome]], float | None]


def _chain_sync_return_delay(result: ChainSyncClientResult) -> float:
    """``returnPolicy (ChainSyncInitiatorResult result)`` (ExitPolicy.hs:26-37)."""
    if isinstance(result, ForkTooDeep | NoMoreIntersection):
        return 120.0
    if isinstance(result, RolledBackPastIntersection):
        return 180.0
    assert isinstance(result, AskedToTerminate), result
    return 10.0


def node_to_node_return_policy(outcomes: dict[str, MiniProtocolOutcome]) -> float | None:
    """The re-promotion delay of a connection's ended apps, the largest of them.

    Haskell: ``monitorPeerConnection`` (ouroboros-network
    ``Ouroboros/Network/PeerSelection/PeerStateActions.hs:908-948``) folds
    every app's result with ``RepromoteDelay``'s ``Max`` semigroup
    (``Ouroboros/Network/ExitPolicy.hs:17-21``): a returned app gives
    ``epReturnDelay`` of its value, the node's ``returnPolicy``
    (ouroboros-consensus ``Ouroboros/Consensus/Node/ExitPolicy.hs:24-37``:
    chain-sync's ``ForkTooDeep`` and ``NoMoreIntersection`` 120 s,
    ``RolledBackPastIntersection`` 180 s, ``AskedToTerminate`` 10 s, every
    other app's ``NoInitiatorResult`` 10 s), an app that raised gives
    ``epErrorDelay`` (:data:`REPROMOTE_ERROR_DELAY`), and an app still running
    gives nothing. ``None`` when nothing has ended. The mux's own outcome
    (:data:`MUX`) is not an app and is skipped.
    """
    delays = [
        REPROMOTE_ERROR_DELAY
        if out.error is not None
        else (
            _chain_sync_return_delay(out.result)
            if isinstance(out.result, ChainSyncClientResult)
            else _NO_INITIATOR_RESULT_DELAY
        )
        for label, out in outcomes.items()
        if label != MUX
    ]
    return max(delays) if delays else None


class InitiatorConnection:
    """One outbound connection's initiator side: its apps on their threads, and their monitor.

    Build it after the handshake, with the negotiated ``version``, the
    connection's ``ConnectionId`` and either the channels of a mux that
    runs elsewhere (``channels`` and ``mux_loop``: the node's connection
    layer) or a mux that is not running yet (the runner adds the initiators'
    channels and runs it on a thread of its own). Then call :meth:`run` in
    the connection's thread: it blocks until the connection ends and returns
    every thread's outcome.

    Args:
        apps: the kernel's initiator apps (:func:`~vibe.cardano.node.n2n_apps.mk_initiator_apps`).
        version: the negotiated ``NodeToNodeVersion``.
        connection_id: ``eicConnectionId``, the peer's registry key.
        mux: the connection's mux; with no ``channels`` it must not be
            running yet.
        channels: the mux channels by mini-protocol number, when the mux
            runs elsewhere.
        mux_loop: the loop the mux runs on, with ``channels``.
        control: the connection's control-message variables (a fresh
            ``Continue`` bundle by default).
        is_big_ledger_peer: ``IsBigLedgerPeer``.
        peer_trustable: ``PeerTrustable`` (``IsTrustable``).
        start_established: start the established protocols (keep-alive) at
            once, as ``establishPeerConnection`` does; ``False`` holds them
            until :meth:`start_protocols` (tests).
        deactivate_timeout: ``spsDeactivateTimeout``.
        close_timeout: ``spsCloseConnectionTimeout``.
        return_policy: when given, a warm connection re-promotes itself: on
            going warm the runner waits the delay ``return_policy`` gives for
            the outcomes so far (:func:`node_to_node_return_policy`, plus the
            caller's fuzz), then starts the hot protocols again, as the
            governor's ``connections`` monitor and then its promotion do for
            a warm local root of a hot target (``Governor/Monitor.hs:114-190``).
            ``None`` (the default) leaves a warm connection warm until
            :meth:`start_protocols`.
        on_peer_status: called with ``(old, new)`` on the connection's
            thread after each change of :attr:`peer_status`, outside the
            transaction that wrote it (M7.7.17b: the connector reports the
            hot-to-warm and warm-to-hot transitions to the governor, whose
            ``connections`` monitor reads ``pchPeerStatus`` through
            ``monitorPeerConnection``, Governor/Monitor.hs:114-190).
            ``None`` (the default) calls nothing.
    """

    def __init__(
        self,
        apps: N2NInitiatorApps,
        version: object,
        connection_id: Hashable,
        mux: Any,
        *,
        channels: Mapping[int, Any] | None = None,
        mux_loop: asyncio.AbstractEventLoop | None = None,
        control: ControlMessageBundle | None = None,
        is_big_ledger_peer: bool = False,
        peer_trustable: bool = False,
        start_established: bool = True,
        deactivate_timeout: float = DEACTIVATE_TIMEOUT,
        close_timeout: float = CLOSE_CONNECTION_TIMEOUT,
        return_policy: ReturnPolicy | None = None,
        on_peer_status: Callable[[PeerStatus, PeerStatus], None] | None = None,
    ) -> None:
        if (channels is None) != (mux_loop is None):
            raise ValueError("give both channels and mux_loop, or neither")
        self.apps = apps
        self.version = version
        self.connection_id = connection_id
        self.mux = mux
        self.control = control if control is not None else ControlMessageBundle()
        self.is_big_ledger_peer = is_big_ledger_peer
        self.peer_trustable = peer_trustable
        self._owns_mux = channels is None
        self._channels: dict[int, Any] = dict(channels) if channels is not None else {}
        if self._owns_mux:
            for temp in INITIATOR_PROTOCOLS.values():
                for _label, num, _app in temp:
                    self._channels[num] = mux.add_protocol(num)
        self._mux_loop = mux_loop
        self._mux_ready = threading.Event()
        #: ``label -> MiniProtocolOutcome``, written as each thread ends.
        self.outcomes = TVar({})
        #: Temperatures asked for while the runner runs (from any thread).
        self._requests = TVar(())
        self._initial = [ProtocolTemperature.ESTABLISHED] if start_established else []
        self._initial.append(ProtocolTemperature.HOT)
        self._started: set[ProtocolTemperature] = set()
        self._expected: set[str] = set()
        #: Each app's latest thread, oldest first (``jobsVar``, in ``ThreadId`` order).
        self._threads: dict[str, Thread[None]] = {}
        #: Labels whose outcome the monitor has handled.
        self._seen: set[str] = set()
        #: ``PeerWarm``: the hot protocols ran and all returned (deactivated).
        self._warm = False
        self.deactivate_timeout = deactivate_timeout
        self.close_timeout = close_timeout
        self.return_policy = return_policy
        #: ``pchPeerStatus`` (PeerStateActions.hs:437).
        self._status = TVar(PeerStatus.COLD)
        self._on_peer_status = on_peer_status

    # -- reading ----------------------------------------------------------------

    def results(self) -> dict[str, MiniProtocolOutcome]:
        """The outcomes so far (``atomically`` of the completion actions)."""
        return dict(self.outcomes.value)

    def _set_status(self, status: PeerStatus) -> None:
        def stm(tx: Transaction) -> PeerStatus:
            old = tx.read(self._status)
            tx.write(self._status, status)
            return old

        old = atomically(stm, max_retries=BLOCKING)
        if self._on_peer_status is not None and old is not status:
            self._on_peer_status(old, status)

    @property
    def peer_status(self) -> PeerStatus:
        """The connection's :class:`PeerStatus`: ``readTVar pchPeerStatus``."""
        return self._status.value

    @property
    def failure(self) -> BaseException | None:
        """The exception that ended the connection, if any: the first synchronous one.

        Haskell: ``miniProtocolKilled`` (network-mux ``Mux.hs:547-579``). A
        mini-protocol killed from outside (``AsyncCancelled``,
        ``ExceptionInLinkedThread``: ``SomeAsyncException``) may be the cleanup
        after another one failed, e.g. ``bracketFetchClient``'s release throws
        ``AsyncCancelled`` to the chain-sync client once a block-fetch failure
        has waited ``onExceptionTimeout`` for it (ClientRegistry.hs:160-191).
        The mux then fails with "the first published synchronous mini-protocol
        exception", so the original failure is the one the layers above see;
        only with none does it fail with the kill (``MiniProtocolAsyncException``).
        """
        errors = [o.error for o in self.results().values() if o.error is not None]
        for error in errors:
            if not isinstance(error, _ASYNC_EXCEPTIONS):
                return error
        return errors[0] if errors else None

    # -- the connection ---------------------------------------------------------

    def _record(self, label: str, body: Callable[[], Any]) -> Callable[[], None]:
        """The body of the thread that runs ``body``: run it, then record how it ended under ``label``.

        Haskell: ``forkJob'`` (network-mux ``Control/Concurrent/JobPool.hs:117-163``)
        forks under ``mask_`` and runs ``restore action`` inside the job's
        handler; the handler runs masked and the result is written with
        ``atomically`` while still masked, and ``miniProtocolJob``'s
        ``handleAsyncException`` records a kill the same way
        (``Network/Mux.hs:402-430``). So nothing can skip the write. Here the
        write is :func:`~vibe.core.resource_registry.general_bracket`'s
        release, masked, with the body's result or the exception it raised;
        that exception is then the outcome, not the thread's failure, as the
        job pool reports it rather than rethrowing it. It used to be written
        from an unmasked ``except`` clause, and a throw that landed between
        the clause and the transaction (a cancel at a connection's end, a
        punishment) ended the thread with no outcome, so the monitor waited
        out its whole timeout (M7.7.12f row 9).
        """

        def release(_nothing: None, exit_case: ExitCaseSuccess[Any] | ExitCaseException) -> None:
            if isinstance(exit_case, ExitCaseSuccess):
                out = MiniProtocolOutcome(result=exit_case.value)
            else:
                out = MiniProtocolOutcome(error=exit_case.exception)

            def stm(tx: Transaction) -> None:
                tx.write(self.outcomes, {**tx.read(self.outcomes), label: out})

            atomically(stm, max_retries=BLOCKING)

        def run() -> None:
            try:
                general_bracket(_acquire_nothing, release, lambda _nothing: body())
            except BaseException:  # noqa: BLE001 - recorded by the release: the outcome reports it
                pass

        return run

    def _run_mux(self) -> None:
        async def main() -> None:
            self._mux_loop = asyncio.get_running_loop()
            self._mux_ready.set()
            await self.mux.run()

        asyncio_run(main())

    def _close_mux(self) -> None:
        """``Mux.stop``, then wait (at most :data:`CLOSE_MUX_WAIT_S`) for the close to finish.

        Haskell: ``stop`` is one ``atomically (writeTQueue muxControlCmdQueue
        CmdShutdown)`` (network-mux ``Network/Mux.hs:195-197``). Here the close
        is a coroutine on the mux's loop. The coroutine sets a ``TVar`` as it
        ends, and this thread waits for it in STM, raced against a
        ``registerDelay``: a throw interrupts that wait and leaves nothing
        held. It used to wait on the ``concurrent.futures.Future`` of the
        coroutine, whose ``result`` takes the future's ``Condition`` (an
        ``RLock``) in Python code; a throw that landed just after the acquire
        left the lock owned by this thread, and the loop's ``set_result``,
        and with it the whole loop, blocked on it (M7.7.12f row 16). A close
        that fails, or a loop that has stopped, leaves the mux down either way.
        """
        loop = self._mux_loop
        if loop is None or loop.is_closed():
            return
        closed = TVar(False)

        async def close() -> None:
            try:
                await self.mux.close()
            except Exception:  # noqa: BLE001 - the close failed: the mux is down either way
                pass
            finally:
                atomically(lambda tx: tx.write(closed, True))

        coro = close()
        try:
            asyncio.run_coroutine_threadsafe(coro, loop)
        except RuntimeError:  # the loop has closed
            coro.close()
            return
        expired = register_delay(CLOSE_MUX_WAIT_S)

        def ended(tx: Transaction) -> None:
            if not tx.read(closed) and not tx.read(expired):
                raise RetryTransaction

        atomically(ended, max_retries=BLOCKING)

    def start_protocols(self, temperature: ProtocolTemperature) -> None:
        """``startProtocols tok``: ask for each initiator of ``temperature`` to be started.

        Callable from any thread while :meth:`run` runs: the connection's
        thread forks them (PeerStateActions.hs:1149-1196, ``activatePeerConnection``
        starting the hot protocols on a running connection). A temperature
        starts once, except that the hot one starts again on a warm
        connection (``activatePeerConnection``, PeerStateActions.hs:952-979);
        a hot request on a hot or deactivating connection is ignored (Haskell
        throws ``ColdActivationException`` there; the governor never asks).
        """
        atomically(lambda tx: tx.write(self._requests, (*tx.read(self._requests), temperature)))

    def _fork(self, registry: Any, temperature: ProtocolTemperature) -> None:
        if temperature in self._started:
            if temperature is not ProtocolTemperature.HOT or not self._warm:
                return
            self._reactivate()
        self._started.add(temperature)
        ctx = mk_initiator_context(
            temperature,
            self.connection_id,
            self.control,
            is_big_ledger_peer=self.is_big_ledger_peer,
            peer_trustable=self.peer_trustable,
        )
        loop = self._mux_loop
        assert loop is not None
        if temperature is ProtocolTemperature.HOT:
            # activatePeerConnection writes PeerHot (PeerStateActions.hs:952-979)
            self._set_status(PeerStatus.HOT)
        elif self._status.value is PeerStatus.COLD:
            # establishPeerConnection's PeerWarm (PeerStateActions.hs:777-860)
            self._set_status(PeerStatus.WARM)
        for label, num, app in INITIATOR_PROTOCOLS[temperature]:
            self._expected.add(label)
            channel = LoopChannel(self._channels[num], loop)
            fn = getattr(self.apps, app)
            # a re-activated app's previous thread has returned: the new one is the newest
            self._threads.pop(label, None)
            self._threads[label] = registry.fork_linked_thread(
                f"{label} {self.connection_id}",
                self._record(label, lambda fn=fn, channel=channel: fn(self.version, ctx, channel)),
            )

    def _reactivate(self) -> None:
        """``activatePeerConnection`` on a ``PeerWarm`` connection (PeerStateActions.hs:952-979).

        ``Continue`` to the hot variable; the hot protocols' last outcomes
        are dropped (``startProtocols`` replaces their ``NotRunning`` entries,
        :1149-1196) so the monitor waits for the new runs. There are no warm
        protocols, so the warm variable's ``Quiesce`` is not written.
        """
        labels = {label for label, _n, _a in INITIATOR_PROTOCOLS[ProtocolTemperature.HOT]}

        def stm(tx: Transaction) -> None:
            outs = tx.read(self.outcomes)
            tx.write(self.outcomes, {k: v for k, v in outs.items() if k not in labels})

        # no hot app runs while warm, so the two need not share a transaction
        self.control.hot.write(ControlMessage.CONTINUE)
        atomically(stm, max_retries=BLOCKING)
        self._seen -= labels
        self._warm = False

    def run(self) -> dict[str, MiniProtocolOutcome]:
        """Run the connection's initiator side until it ends; return every thread's outcome.

        The monitor (``monitor``, Mux.hs:600-660, and ``peerMonitoringLoop``,
        PeerStateActions.hs:662-770) waits in STM for a start request or an
        outcome it has not seen:

        * an exception, or the mux's end: the connection ends now;
        * a hot app's return: ``Terminate`` to the hot variable, and the
          other hot apps have ``deactivate_timeout`` to end, else the
          connection ends;
        * an established app's return: ``Terminate`` to every variable, and
          every app has ``close_timeout`` to end, else the connection ends;
        * every started app returned: the connection ends;
        * every hot app returned after a deactivation: the connection is
          warm, and a hot start request re-activates it; with a
          ``return_policy`` the runner makes that request itself once the
          policy's delay has passed.

        The runner then cancels the apps still running, oldest first, and
        closes the mux once they have ended (:meth:`_cancel_apps`); leaving
        the registry ends the mux's thread. :attr:`peer_status` is then
        ``PeerCold``.
        """
        with with_registry() as reg:
            if self._owns_mux:
                reg.fork_linked_thread(
                    f"Mux {self.connection_id}", self._record(MUX, self._run_mux)
                )
                # in slices, so that a throwTo (the parent registry's cancel) lands
                while not self._mux_ready.wait(0.05):
                    if MUX in self.outcomes.value:
                        break
            if self._mux_loop is not None:
                for temp in self._initial:
                    self._fork(reg, temp)
                self._monitor(reg)
            self._cancel_apps()
            self._close_mux()
            if self._owns_mux:
                self._await_mux_end()
        self._set_status(PeerStatus.COLD)
        return self.results()

    def _cancel_apps(self) -> None:
        """``closeJobPool``: cancel every app thread still running, oldest first, each waited for.

        Haskell: ``withJobPool``'s release, ``mapM_ uninterruptibleCancel``
        over ``jobsVar`` (network-mux ``Control/Concurrent/JobPool.hs:105-109``),
        a ``Map`` keyed ``(group, ThreadId)`` (:131), so the mini-protocol jobs
        go in the order they were forked. It runs before the mux is closed:
        closing it would fail an app's blocked ``recv`` with
        ``MuxClosedError`` first, and in network-mux a channel never fails
        because the mux stops (``recv``, ``Network/Mux.hs:902-916``), so the
        apps there end with the cancel (``AsyncCancelled``). Haskell cancels
        the muxer and demuxer jobs first (the ``MuxJob`` group sorts first,
        Mux.hs:202-204); here the mux is closed after the apps, so the
        difference is one of timing: until its own cancel lands, an app still
        running can receive what the demuxer delivers and send through the
        muxer. Each wait is bounded by
        :data:`~vibe.core.resource_registry.THREAD_CANCEL_GRACE_S`, where
        ``uninterruptibleCancel`` waits without bound. A thread that has
        ended is skipped.
        """
        for thread in list(self._threads.values()):
            thread.cancel_thread()

    def _await_mux_end(self, timeout: float = 5.0) -> None:
        """Let the closed mux's thread return before the registry cancels it (at most ``timeout``)."""
        expired = register_delay(timeout)

        def ended(tx: Transaction) -> None:
            if MUX not in tx.read(self.outcomes) and not tx.read(expired):
                raise RetryTransaction

        atomically(ended, max_retries=BLOCKING)

    def _arm_repromote(self) -> TVar | None:
        """The re-promotion timer of a connection that just went warm, if it has a policy.

        The governor's ``connections`` (``Governor/Monitor.hs:114-190``) sets
        the warm peer's activate time to now plus the delay
        ``monitorPeerConnection`` returned; ``Nothing`` sets none.
        """
        if self.return_policy is None:
            return None
        delay = self.return_policy({k: v for k, v in self.results().items() if k != MUX})
        return None if delay is None else register_delay(delay)

    def _monitor(self, reg: Any) -> None:
        seen = self._seen
        hot_timeout: TVar | None = None  # registerDelay spsDeactivateTimeout
        close_timeout: TVar | None = None  # registerDelay spsCloseConnectionTimeout
        repromote: TVar | None = None  # the warm connection's activate time

        def wait(
            tx: Transaction,
        ) -> tuple[tuple[ProtocolTemperature, ...], dict[str, Any], bool, bool, bool]:
            requests = tx.read(self._requests)
            outs = tx.read(self.outcomes)
            if requests:
                tx.write(self._requests, ())
            fresh = {k: v for k, v in outs.items() if k not in seen}
            hot = hot_timeout is not None and bool(tx.read(hot_timeout))
            close = close_timeout is not None and bool(tx.read(close_timeout))
            due = repromote is not None and bool(tx.read(repromote))
            if requests or fresh or hot or close or due:
                return requests, fresh, hot, close, due
            raise RetryTransaction

        while True:
            requests, fresh, hot_expired, close_expired, repromote_due = atomically(
                wait, max_retries=BLOCKING
            )
            if repromote_due:
                repromote = None
                requests = (*requests, ProtocolTemperature.HOT)
            if close_timeout is None:
                for temp in requests:
                    self._fork(reg, temp)
            if not self._warm:
                repromote = None  # re-activated already, by a request
            for label, out in fresh.items():
                seen.add(label)
                if out.error is not None or label == MUX:
                    return  # Mux.hs:614-620: the mux fails, every protocol with it
                temp = _TEMPERATURE_OF.get(label)
                if temp is ProtocolTemperature.HOT and hot_timeout is None:
                    # deactivatePeerConnection (PeerStateActions.hs:996-1004)
                    self.control.hot.write(ControlMessage.TERMINATE)
                    hot_timeout = register_delay(self.deactivate_timeout)
                elif temp is ProtocolTemperature.ESTABLISHED and close_timeout is None:
                    # closePeerConnection (PeerStateActions.hs:1048-1110)
                    self.control.terminate()
                    close_timeout = register_delay(self.close_timeout)
            running = self._expected - seen
            if not running or close_expired:
                return
            if hot_timeout is not None:
                if not any(_TEMPERATURE_OF[lbl] is ProtocolTemperature.HOT for lbl in running):
                    hot_timeout = None  # AllSucceeded: PeerWarm (PeerStateActions.hs:1006-1014)
                    self._warm = True
                    self._set_status(PeerStatus.WARM)
                    repromote = self._arm_repromote()
                elif hot_expired:
                    return  # deactivate timed out: Mux.stop (PeerStateActions.hs:1024-1033)
