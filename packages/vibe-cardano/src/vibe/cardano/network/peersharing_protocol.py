"""Peer-Sharing mini-protocol: the client and server runners.

The protocol type, codec and limits are in :mod:`vibe.cardano.network.peersharing`
and are re-exported here, so the import path the node uses keeps working.

Haskell counterparts (ouroboros-network at the pin, ``vendor/ouroboros-network``):

* ``peerSharingClient`` (ouroboros-network/lib/Ouroboros/Network/PeerSharing.hs:102-133):
  a request per governor demand; a reply with more peers than requested is
  ``PeerSharingProtocolViolation`` (:94-100, :126-130).
* ``peerSharingServer`` (PeerSharing.hs:135-145): answer each request with
  ``computePeerSharingPeers``.
* ``aPeerSharingClient``/``aPeerSharingServer`` run them with ``runPeerWithLimits
  codecPeerSharing byteLimitsPeerSharing timeLimitsPeerSharing``
  (ouroboros-consensus 88ae3dbc, ouroboros-consensus-diffusion/src/
  ouroboros-consensus-diffusion/Ouroboros/Consensus/Network/NodeToNode.hs:1146-1169,
  ``blPeerSharing`` at :750). Both runners here receive through the shared
  driver, :class:`~vibe.core.protocols.runner.ProtocolRunner`, with
  ``PEER_SHARING_BYTE_LIMITS`` (5752 bytes) and the time limits (``StBusy``
  waits at most 60 s). The codec frames by decoder, so a message ends where
  ``decodeMsg`` stops and the bytes after it start the next message.

vibe-node has no peer-selection governor, so nothing in the node starts the
client (see the peer-sharing gap entries in docs/specs/gaps/networking.md); the
periodic loop below is kept for tests and tools.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from vibe.cardano.network.mux.api import ProtocolTimeLimits
from vibe.cardano.network.peersharing import (
    AMOUNT_MAX,
    PEER_SHARING_BYTE_LIMITS,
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
from vibe.core.protocols.agency import PeerRole, ProtocolError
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
        ExceededSizeLimit: a reply longer than 5752 bytes.
        DecoderFailure: a reply that is not ``MsgSharePeers``, at its first wrong token.
    """
    runner = ProtocolRunner(
        role=PeerRole.Initiator,
        protocol=PeerSharingProtocol(),
        codec=PeerSharingCodec(),
        channel=channel,
        size_limits=PEER_SHARING_BYTE_LIMITS,
        time_limits=time_limits,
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
        response = await runner.recv_message()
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
) -> bytes | None:
    """``peerSharingServer`` (PeerSharing.hs:135-145): answer each request until ``MsgDone``.

    ``peer_provider`` stands in for ``computePeerSharingPeers``. Haskell's
    server can only hold ``SockAddr``s, so an entry that is not an IP literal
    (a topology hostname) is left out instead of failing the encoder, and the
    reply is cut to the requested amount. ``StIdle`` waits forever.

    Returns the driver's trailing bytes (``runPeerWithLimits``'s ``Maybe bytes``,
    :attr:`~vibe.core.protocols.runner.ProtocolRunner.trailing`), which the
    mux pushes back to the channel's ingress queue when the run ends.
    """
    runner = ProtocolRunner(
        role=PeerRole.Responder,
        protocol=PeerSharingProtocol(),
        codec=PeerSharingCodec(),
        channel=channel,
        size_limits=PEER_SHARING_BYTE_LIMITS,
        time_limits=time_limits,
    )
    while True:
        if stop_event is not None and stop_event.is_set():
            return runner.trailing
        msg = await runner.recv_message()
        if isinstance(msg, PsMsgShareRequest):
            peers = [p for p in await peer_provider(msg.amount) if is_ip_literal(p.ip)]
            await runner.send_message(PsMsgSharePeers(peers[: msg.amount]))
        elif isinstance(msg, PsMsgDone):
            return runner.trailing
        else:  # unreachable: the runner admits only StIdle's messages
            raise ProtocolError(f"Peer-sharing server: unexpected {type(msg).__name__}")
