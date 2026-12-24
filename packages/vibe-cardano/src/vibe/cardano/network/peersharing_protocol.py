"""Peer-Sharing mini-protocol: the client and server runners.

The protocol type, codec and limits are in :mod:`vibe.cardano.network.peersharing`
and are re-exported here, so the import path the node uses keeps working.

Haskell counterparts (ouroboros-network at the pin, ``vendor/ouroboros-network``):

* ``peerSharingClient`` (ouroboros-network/lib/Ouroboros/Network/PeerSharing.hs:102-133):
  a request per governor demand; a reply with more peers than requested is
  ``PeerSharingProtocolViolation`` (:94-100, :126-130).
* ``peerSharingServer`` (PeerSharing.hs:135-145): answer each request with
  ``computePeerSharingPeers``.
* the driver applies ``timeLimitsPeerSharing``: ``StBusy`` waits at most 60 s.
  Until the shared driver takes limits (m7.7.3) the runners here apply the
  receive time limit themselves; the byte limit waits for the driver.

vibe-node has no peer-selection governor, so nothing in the node starts the
client (see the peer-sharing gap entries in docs/specs/gaps/networking.md); the
periodic loop below is kept for tests and tools.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from vibe.cardano.network.mux.api import ExceededTimeLimit, ProtocolTimeLimits
from vibe.cardano.network.peersharing import (
    AMOUNT_MAX,
    PEER_SHARING_TIME_LIMITS,
    PeerAddress,
    PeerSharingCodec,
    PeerSharingProtocol,
    PeerSharingState,
    PsMsgDone,
    PsMsgSharePeers,
    PsMsgShareRequest,
    is_ip_literal,
)
from vibe.core.protocols.agency import Message, PeerRole, ProtocolError
from vibe.core.protocols.runner import ProtocolRunner

__all__ = [
    "PeerSharingCodec",
    "PeerSharingProtocol",
    "PeerSharingProtocolViolation",
    "PeerSharingState",
    "PsMsgDone",
    "PsMsgSharePeers",
    "PsMsgShareRequest",
    "run_peer_sharing_client",
    "run_peer_sharing_server",
]

logger = logging.getLogger(__name__)


class PeerSharingProtocolViolation(ProtocolError):
    """``PeerSharingProtocolViolation PeerSharingAmount Int`` (PeerSharing.hs:94-100).

    The server sent more peers than were requested.
    """

    def __init__(self, amount: int, received: int) -> None:
        super().__init__(f"peer sharing: requested {amount} peers, received {received}")
        self.amount = amount
        self.received = received


async def _recv_within(
    runner: ProtocolRunner[PeerSharingState], limits: ProtocolTimeLimits[PeerSharingState]
) -> Message[PeerSharingState]:
    """Receive one message under the state's time limit (``ExceededTimeLimit`` past it)."""
    state = runner.state
    limit = limits.time_limit_for_state(state)
    if limit is None:
        return await runner.recv_message()
    try:
        async with asyncio.timeout(limit):
            return await runner.recv_message()
    except TimeoutError:
        raise ExceededTimeLimit(state) from None


async def run_peer_sharing_client(
    channel: object,
    *,
    on_peers_received: Callable[[list[PeerAddress]], Awaitable[None]],
    request_interval: float = 60.0,
    max_peers_per_request: int = 10,
    stop_event: asyncio.Event | None = None,
    peer_info: str = "",
    time_limits: ProtocolTimeLimits[PeerSharingState] = PEER_SHARING_TIME_LIMITS,
) -> None:
    """A periodic peer-sharing client: request, deliver, repeat, ``MsgDone`` on stop.

    Each reply is checked as ``peerSharingClient`` checks it (PeerSharing.hs:126-130).

    Raises:
        PeerSharingProtocolViolation: the server sent more peers than requested.
        ExceededTimeLimit: no reply within the ``StBusy`` limit.
    """
    runner = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=PeerSharingProtocol(),
        codec=PeerSharingCodec(),
        channel=channel,
    )
    amount = min(max_peers_per_request, AMOUNT_MAX)

    while True:
        if stop_event is not None and stop_event.is_set():
            break
        if stop_event is not None:
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=request_interval)
                break
            except TimeoutError:
                pass
        else:
            await asyncio.sleep(request_interval)

        await runner.send_message(PsMsgShareRequest(amount))
        response = await _recv_within(runner, time_limits)
        if not isinstance(response, PsMsgSharePeers):
            raise ProtocolError(f"Expected MsgSharePeers, got: {type(response).__name__}")
        if len(response.peers) > amount:
            raise PeerSharingProtocolViolation(amount, len(response.peers))
        logger.info(
            "PeerSharing.Client: peer=%s received=%d peers",
            peer_info or "unknown",
            len(response.peers),
        )
        await on_peers_received(list(response.peers))

    await runner.send_message(PsMsgDone())


async def run_peer_sharing_server(
    channel: object,
    *,
    peer_provider: Callable[[int], Awaitable[list[PeerAddress]]],
    stop_event: asyncio.Event | None = None,
    time_limits: ProtocolTimeLimits[PeerSharingState] = PEER_SHARING_TIME_LIMITS,
) -> None:
    """``peerSharingServer`` (PeerSharing.hs:135-145): answer each request until ``MsgDone``.

    ``peer_provider`` stands in for ``computePeerSharingPeers``. Haskell's
    server can only hold ``SockAddr``s, so an entry that is not an IP literal
    (a topology hostname) is left out instead of failing the encoder, and the
    reply is cut to the requested amount. ``StIdle`` waits forever.
    """
    runner = ProtocolRunner(
        role=PeerRole.Responder,
        protocol=PeerSharingProtocol(),
        codec=PeerSharingCodec(),
        channel=channel,
    )
    while True:
        if stop_event is not None and stop_event.is_set():
            return
        msg = await _recv_within(runner, time_limits)
        if isinstance(msg, PsMsgShareRequest):
            peers = [p for p in await peer_provider(msg.amount) if is_ip_literal(p.ip)]
            await runner.send_message(PsMsgSharePeers(peers[: msg.amount]))
        elif isinstance(msg, PsMsgDone):
            return
        else:  # unreachable: the runner admits only StIdle's messages
            raise ProtocolError(f"Peer-sharing server: unexpected {type(msg).__name__}")
