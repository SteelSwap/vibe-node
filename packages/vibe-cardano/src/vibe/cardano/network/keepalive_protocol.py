"""Keep-Alive mini-protocol: the client and server runners.

The protocol type, codec and limits are in :mod:`vibe.cardano.network.keepalive`
and are re-exported here, so the import path the node uses keeps working.

Haskell counterparts (ouroboros-network at the pin, ``vendor/ouroboros-network``):

* ``keepAliveClientPeer``
  (ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/KeepAlive/Client.hs:33-53):
  send a ping, wait for the echo, fail with ``KeepAliveCookieMissmatch`` when
  it differs.
* ``keepAliveClient`` (ouroboros-network/lib/Ouroboros/Network/KeepAlive.hs:42-103):
  ping at once, fold each round trip into the peer's ``PeerGSV`` and trace
  ``AddSample``, wait ``keepAliveInterval``, then ping again or send
  ``MsgDone`` on ``Terminate``. The node runs it with ``KeepAliveInterval 10``
  (ouroboros-consensus ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/
  Ouroboros/Consensus/Network/NodeToNode.hs:1107).
* ``keepAliveServer`` (KeepAlive.hs:106-116): echo every ping until ``MsgDone``.
* the driver runs both under ``timeLimitsKeepAlive``: a peer silent past the
  state's limit is ``ExceededTimeLimit``
  (ouroboros-network/framework/lib/Ouroboros/Network/Driver/Limits.hs). Until
  the shared driver takes limits (m7.7.3) the runners here apply the receive
  time limit themselves; the byte limit waits for the driver.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Hashable

from vibe.cardano.network.keepalive import (
    COOKIE_MAX,
    COOKIE_MIN,
    KEEP_ALIVE_TIME_LIMITS,
    KaMsgDone,
    KaMsgKeepAlive,
    KaMsgKeepAliveResponse,
    KeepAliveCodec,
    KeepAliveCookieMismatch,
    KeepAliveProtocol,
    KeepAliveState,
)
from vibe.cardano.network.keepalive_registry import add_sample
from vibe.cardano.network.mux.api import ExceededTimeLimit, ProtocolTimeLimits
from vibe.cardano.network.peer_gsv import monotonic_time
from vibe.core.protocols.agency import Message, PeerRole, ProtocolError
from vibe.core.protocols.runner import ProtocolRunner
from vibe.core.stm import TVar, atomically

__all__ = [
    "KaMsgDone",
    "KaMsgKeepAlive",
    "KaMsgKeepAliveResponse",
    "KeepAliveClient",
    "KeepAliveCodec",
    "KeepAliveProtocol",
    "KeepAliveState",
    "run_keep_alive_client",
    "run_keep_alive_server",
]

logger = logging.getLogger(__name__)

#: ``KeepAliveInterval 10`` (NodeToNode.hs:1107).
KEEP_ALIVE_INTERVAL: float = 10.0


async def _recv_within(
    runner: ProtocolRunner[KeepAliveState], limit: float | None
) -> Message[KeepAliveState]:
    """Receive one message, failing with ``ExceededTimeLimit`` past ``limit`` seconds."""
    state = runner.state
    if limit is None:
        return await runner.recv_message()
    try:
        async with asyncio.timeout(limit):
            return await runner.recv_message()
    except TimeoutError:
        raise ExceededTimeLimit(state) from None


class KeepAliveClient:
    """A keep-alive client over a :class:`ProtocolRunner` (``keepAliveClientPeer``).

    ``response_timeout`` is the ``StServer`` time limit, ``None`` for none.
    """

    __slots__ = ("_response_timeout", "_runner")

    def __init__(
        self,
        runner: ProtocolRunner[KeepAliveState],
        response_timeout: float | None = None,
    ) -> None:
        self._runner = runner
        self._response_timeout = response_timeout

    @property
    def state(self) -> KeepAliveState:
        """Current protocol state."""
        return self._runner.state

    @property
    def is_done(self) -> bool:
        """Whether the protocol has terminated."""
        return self._runner.is_done

    async def ping(self, cookie: int | None = None) -> int:
        """``SendMsgKeepAlive``: send a ping, wait for its echo (Client.hs:49-53).

        Raises:
            KeepAliveCookieMismatch: the echoed cookie differs.
            ExceededTimeLimit: no reply within the ``StServer`` limit.
            ProtocolError: any other message.
        """
        if cookie is None:
            cookie = random.randint(COOKIE_MIN, COOKIE_MAX)
        await self._runner.send_message(KaMsgKeepAlive(cookie))
        response = await _recv_within(self._runner, self._response_timeout)
        if not isinstance(response, KaMsgKeepAliveResponse):
            raise ProtocolError(f"Expected MsgKeepAliveResponse, got: {type(response).__name__}")
        if response.cookie != cookie:
            raise KeepAliveCookieMismatch(cookie, response.cookie)
        return response.cookie

    async def done(self) -> None:
        """``SendMsgDone``: terminate the protocol."""
        await self._runner.send_message(KaMsgDone())


async def run_keep_alive_client(
    channel: object,
    *,
    interval: float = KEEP_ALIVE_INTERVAL,
    timeout: float | None = KEEP_ALIVE_TIME_LIMITS.SERVER,
    stop_event: asyncio.Event | None = None,
    peer_info: str = "unknown",
    dq_registry: TVar | None = None,
    gsv_peer: Hashable | None = None,
) -> None:
    """``keepAliveClient`` (KeepAlive.hs:42-103) on a mux channel.

    Pings at once, even when ``stop_event`` is already set, then every
    ``interval`` seconds after each echo, and sends ``MsgDone`` once
    ``stop_event`` is set (Haskell's ``Terminate``, read only after a pong).

    Parameters
    ----------
    interval : float
        ``keepAliveInterval``, 10 s in the node (NodeToNode.hs:1107).
    timeout : float | None
        The ``StServer`` time limit, 60 s (``timeLimitsKeepAlive``).
    dq_registry, gsv_peer
        When both are given, each round trip updates ``gsv_peer``'s entry of
        ``dq_registry`` (the ``dqCtx`` ``TVar`` that ``bracketKeepAliveClient``
        hands the client) in one transaction (KeepAlive.hs:79-91,
        :func:`~vibe.cardano.network.keepalive_registry.add_sample`); the peer
        must be registered. Not wired in the node yet.

    Raises:
    ------
    ExceededTimeLimit
        No echo within ``timeout`` (state ``StServer``).
    KeepAliveCookieMismatch
        The echoed cookie differs.
    """
    runner = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=KeepAliveProtocol(),
        codec=KeepAliveCodec(),
        channel=channel,
    )
    client = KeepAliveClient(runner, response_timeout=timeout)

    # The first ping goes out unconditionally (KeepAlive.hs:55-59);
    # ``Terminate`` is only consulted after each pong (:94-103).
    while True:
        cookie = random.randint(COOKIE_MIN, COOKIE_MAX)
        start = monotonic_time()
        await client.ping(cookie)
        end = monotonic_time()
        rtt = (end - start) / 1e12

        if dq_registry is not None and gsv_peer is not None:
            registry, peer = dq_registry, gsv_peer
            gsv = atomically(lambda tx: add_sample(tx, registry, peer, start, end))
            logger.debug("KeepAlive.Client.AddSample: peer=%s gsv=%s", peer_info, gsv)
        # Haskell's TraceKeepAliveClient AddSample, for log correlation.
        logger.info("KeepAlive.Client.AddSample: peer=%s rtt=%.6fs", peer_info, rtt)

        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval)
                break
            except TimeoutError:
                continue
        else:
            await asyncio.sleep(interval)

    await client.done()


async def run_keep_alive_server(
    channel: object,
    *,
    stop_event: asyncio.Event | None = None,
    time_limits: ProtocolTimeLimits[KeepAliveState] = KEEP_ALIVE_TIME_LIMITS,
) -> None:
    """``keepAliveServer`` (KeepAlive.hs:106-116): echo each ping until ``MsgDone``.

    The first wait of a run has no limit. Haskell starts the keep-alive
    responder ``StartOnDemandAny`` (cardano-diffusion
    Cardano/Network/NodeToNode.hs:318-321, framework
    Ouroboros/Network/Mux.hs:314-317): the mux forks the protocol thread, and
    with it ``runPeerWithLimits``'s timer, only when ingress data arrives
    (network-mux Network/Mux.hs:592-605, 750-770), and the inbound governor
    restarts it the same way after ``MsgDone`` (InboundGovernor.hs:466). So an
    idle responder runs no timer. That first unlimited wait stands in for the
    mux's on-demand start until the vibe mux has one (m7.7.2); it waits for
    this protocol's own data, where ``StartOnDemandAny`` also starts on data
    for any other on-demand responder.

    Every later wait in ``StClient`` is limited by ``time_limits`` (97 s in
    Haskell); a silent client is ``ExceededTimeLimit``. ``stop_event`` is
    checked before each wait.
    """
    runner = ProtocolRunner(
        role=PeerRole.Responder,
        protocol=KeepAliveProtocol(),
        codec=KeepAliveCodec(),
        channel=channel,
    )
    started = False
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        limit = time_limits.time_limit_for_state(runner.state) if started else None
        msg = await _recv_within(runner, limit)
        started = True
        if isinstance(msg, KaMsgKeepAlive):
            await runner.send_message(KaMsgKeepAliveResponse(msg.cookie))
        elif isinstance(msg, KaMsgDone):
            return
        else:  # unreachable: the runner admits only StClient's messages
            raise ProtocolError(f"Keep-alive server: unexpected {type(msg).__name__}")
