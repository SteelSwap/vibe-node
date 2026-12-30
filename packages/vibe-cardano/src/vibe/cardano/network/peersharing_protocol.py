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

* ``PeerSharingAPI``, ``newPeerSharingAPI`` and ``computePeerSharingPeers``
  (PeerSharing.hs:154-237), with ``ps_POLICY_PEER_SHARE_STICKY_TIME`` (823 s)
  and ``ps_POLICY_PEER_SHARE_MAX_PEERS`` (10): the server answers from the
  node-wide public peer-selection state, the set of known peers the governor
  may share (``availableToShare``,
  :mod:`vibe.cardano.network.peer_selection.governor.types`). One API per
  node (``newPeerSharingAPI`` in ``initNodeKernel``, ouroboros-consensus
  NodeKernel.hs:229-570), so the salt and its stickiness are shared by every
  connection, inbound and outbound.

vibe-node has no peer-selection governor that asks for peers, so nothing in
the node starts the client (see the peer-sharing gap entries in
docs/specs/gaps/networking.md); the periodic loop below is kept for tests and
tools.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network.mux.api import ProtocolTimeLimits
from vibe.cardano.network.peer_selection.governor.types import PublicPeerSelectionState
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
)
from vibe.core.protocols.agency import PeerRole, ProtocolError
from vibe.core.protocols.runner import ProtocolRunner
from vibe.core.stm import TVar, atomically

__all__ = [
    "PS_POLICY_PEER_SHARE_MAX_PEERS",
    "PS_POLICY_PEER_SHARE_STICKY_TIME",
    "PeerSharingAPI",
    "PeerSharingCodec",
    "PeerSharingProtocol",
    "PeerSharingProtocolViolation",
    "PeerSharingState",
    "PsMsgDone",
    "PsMsgSharePeers",
    "PsMsgShareRequest",
    "compute_peer_sharing_peers",
    "hash_with_salt",
    "mk_salt",
    "new_peer_sharing_api",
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

    Each reply is checked as ``peerSharingClient`` checks it (PeerSharing.hs:104-133).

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


# ---------------------------------------------------------------------------
# PeerSharingAPI and computePeerSharingPeers (PeerSharing.hs:154-237)
# ---------------------------------------------------------------------------

PS_POLICY_PEER_SHARE_STICKY_TIME: float = 823.0
"""``ps_POLICY_PEER_SHARE_STICKY_TIME`` (PeerSharing.hs:168-169), seconds between re-salts."""

PS_POLICY_PEER_SHARE_MAX_PEERS: int = 10
"""``ps_POLICY_PEER_SHARE_MAX_PEERS`` (PeerSharing.hs:173-174): the most peers one reply holds."""


def mk_salt(gen: int) -> tuple[int, int]:
    """``mkSalt`` (ouroboros-network framework/lib/Ouroboros/Network/Hashable.hs:20-21).

    ``Salt <$> random``: a salt and the next generator. The generator is an
    integer seed here; which salt is drawn is not observable on the wire.
    """
    r = random.Random(gen)
    return r.getrandbits(64), r.getrandbits(64)


def hash_with_salt(salt: int, addr: Any) -> int:
    """``hashWithSalt`` (Hashable.hs:33-34): a keyed hash of the address.

    Haskell's is ``Data.Hashable`` over ``SockAddr``; the order it gives is
    not observable, so any keyed hash with the salt does (BLAKE2b keyed with
    the salt, over the address and port).
    """
    h = hashlib.blake2b(
        f"{getattr(addr, 'ip', addr)}|{getattr(addr, 'port', '')}".encode(),
        digest_size=8,
        key=salt.to_bytes(8, "big"),
    )
    return int.from_bytes(h.digest(), "big")


@dataclass(frozen=True, slots=True)
class PeerSharingAPI:
    """``PeerSharingAPI`` (PeerSharing.hs:154-163).

    ``public_state_var`` holds the governor's ``PublicPeerSelectionState``;
    ``gen_var`` the generator the salt is drawn from and ``re_salt_at_var``
    the time of the next re-salt. ``clock`` is ``getMonotonicTime``,
    injectable for tests.
    """

    public_state_var: TVar
    gen_var: TVar
    re_salt_at_var: TVar
    policy_peer_share_sticky_time: float = PS_POLICY_PEER_SHARE_STICKY_TIME
    policy_peer_share_max_peers: int = PS_POLICY_PEER_SHARE_MAX_PEERS
    clock: Callable[[], float] = time.monotonic


def new_peer_sharing_api(
    public_state_var: TVar,
    rng: int | None = None,
    policy_peer_share_sticky_time: float = PS_POLICY_PEER_SHARE_STICKY_TIME,
    policy_peer_share_max_peers: int = PS_POLICY_PEER_SHARE_MAX_PEERS,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> PeerSharingAPI:
    """``newPeerSharingAPI`` (PeerSharing.hs:178-196).

    The re-salt time starts at ``Time 0``, so the first request re-salts.
    ``rng`` is the node's peer-sharing generator (a seed; ``None`` draws one).
    """
    return PeerSharingAPI(
        public_state_var=public_state_var,
        gen_var=TVar(random.getrandbits(64) if rng is None else rng),
        re_salt_at_var=TVar(0.0),
        policy_peer_share_sticky_time=policy_peer_share_sticky_time,
        policy_peer_share_max_peers=policy_peer_share_max_peers,
        clock=clock,
    )


def compute_peer_sharing_peers(api: PeerSharingAPI, amount: int) -> list[Any]:
    """``computePeerSharingPeers`` (PeerSharing.hs:203-237).

    Reads the public state, then picks the salt in one transaction: when the
    re-salt time has come (``reSaltAt <= now``) the next re-salt is set to
    ``now + 823 s`` and the salt is drawn from the stored generator, which is
    replaced by the next one (``stateTVar psGenVar mkSalt``); otherwise the
    salt is drawn from the stored generator without changing it. So in one
    sticky window every request after the first uses the same salt, and the
    first (the re-salting one) a different one. The shareable addresses are
    sorted by their salted hash (a stable sort over the set's ascending
    order) and the first ``min maxPeers amount`` are returned; the requester
    is not left out.
    """
    now = api.clock()
    public_state: PublicPeerSelectionState = api.public_state_var.value

    def pick_salt(tx: Any) -> int:
        re_salt_at = tx.read(api.re_salt_at_var)
        if re_salt_at <= now:
            tx.write(api.re_salt_at_var, now + api.policy_peer_share_sticky_time)
            salt, gen = mk_salt(tx.read(api.gen_var))
            tx.write(api.gen_var, gen)
            return salt
        return mk_salt(tx.read(api.gen_var))[0]

    salt = atomically(pick_salt)
    available = public_state.available_to_share
    n = min(api.policy_peer_share_max_peers, amount)
    random_list = sorted(sorted(available), key=lambda a: hash_with_salt(salt, a))[:n]
    if not available:
        return []
    return random_list


async def run_peer_sharing_server(
    channel: object,
    peer_sharing_api: PeerSharingAPI,
    *,
    stop_event: asyncio.Event | None = None,
    time_limits: ProtocolTimeLimits[PeerSharingState] = PEER_SHARING_TIME_LIMITS,
) -> bytes | None:
    """``peerSharingServer`` (PeerSharing.hs:135-146): answer each request until ``MsgDone``.

    Each ``MsgShareRequest amount`` is answered with
    ``computePeerSharingPeers peerSharingAPI amount``; the server keeps no
    state of its own. ``StIdle`` waits forever.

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
            peers = compute_peer_sharing_peers(peer_sharing_api, msg.amount)
            await runner.send_message(PsMsgSharePeers(peers))
        elif isinstance(msg, PsMsgDone):
            return runner.trailing
        else:  # unreachable: the runner admits only StIdle's messages
            raise ProtocolError(f"Peer-sharing server: unexpected {type(msg).__name__}")
