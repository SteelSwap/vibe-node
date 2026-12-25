"""Handshake miniprotocol FSM and version negotiation logic.

Implements the handshake as a typed protocol using the vibe.core.protocols
framework, following the Haskell reference implementation:

* ``Ouroboros.Network.Protocol.Handshake.Type`` — states and messages
* ``Ouroboros.Network.Protocol.Handshake.Client`` — client peer
* ``Ouroboros.Network.Protocol.Handshake.Direct`` — pureHandshake

**State machine:**

    StPropose (Client agency)
        |
        | MsgProposeVersions
        v
    StConfirm (Server agency)
        |
        +-- MsgAcceptVersion --> StDone (Nobody)
        |
        +-- MsgRefuse --------> StDone (Nobody)

**Version negotiation** (from ``pureHandshake``):
    The server intersects its known versions with the client's proposed
    versions, picks the **highest common version** (Map.toDescList), then
    calls ``acceptVersion`` to merge the version data from both sides.
    If no common version exists, it sends ``MsgRefuse(VersionMismatch)``.

This is the pre-M7 node-to-node handshake. Since m7.7.4b the node runs the
port for N2N as well (:mod:`vibe.cardano.network.handshake.node_to_node_version`,
:func:`vibe.cardano.network.handshake.server.run_n2n_handshake_server`,
:func:`vibe.cardano.network.handshake.client.run_n2n_handshake_client_on_bearer`),
on the bearer before the mux; the runners here are left only for test peers
and tools. :func:`peer_sharing_enabled` works on either version-data type.
The node-to-client handshake is the port in :mod:`vibe.cardano.network.handshake.server`,
which the N2C listener runs (m7.8.1 part b deleted the N2C runner here).
"""

from __future__ import annotations

import asyncio
import enum
from typing import Protocol as TypingProtocol

from vibe.core.protocols import Agency, Message, Protocol

from .handshake.codec import (
    HANDSHAKE_TIMEOUT_S,
    HandshakeResponse,
    MsgAcceptVersion,
    MsgProposeVersions,
    MsgRefuse,
    NodeToNodeVersionData,
    PeerSharing,
    RefuseReasonVersionMismatch,
    build_version_table,
    decode_handshake_response,
    encode_propose_versions,
    encode_refuse,
)

__all__ = [
    "HandshakeState",
    "HandshakeProtocol",
    "HandshakeError",
    "HandshakeRefusedError",
    "MsgProposeVersionsMsg",
    "MsgAcceptVersionMsg",
    "MsgRefuseMsg",
    "accept_n2n_version_data",
    "negotiate_version",
    "peer_sharing_enabled",
    "run_handshake_client",
    "run_handshake_server",
]


# ---------------------------------------------------------------------------
# Protocol states
# ---------------------------------------------------------------------------


class HandshakeState(enum.Enum):
    """States of the handshake miniprotocol.

    Reference: ``Handshake`` data type in
    ``Ouroboros.Network.Protocol.Handshake.Type``
    """

    StPropose = "propose"
    """Initial state. Client has agency — sends MsgProposeVersions."""

    StConfirm = "confirm"
    """Server has agency — responds with MsgAcceptVersion or MsgRefuse."""

    StDone = "done"
    """Terminal state. Nobody has agency. Protocol complete."""


# ---------------------------------------------------------------------------
# Protocol messages (typed transitions)
# ---------------------------------------------------------------------------


class MsgProposeVersionsMsg(Message[HandshakeState]):
    """Transition: StPropose -> StConfirm.

    Client sends its version table to the server.
    """

    __slots__ = ("propose",)

    def __init__(self, propose: MsgProposeVersions) -> None:
        super().__init__(HandshakeState.StPropose, HandshakeState.StConfirm)
        self.propose = propose


class MsgAcceptVersionMsg(Message[HandshakeState]):
    """Transition: StConfirm -> StDone.

    Server accepts a mutually supported version.
    """

    __slots__ = ("accept",)

    def __init__(self, accept: MsgAcceptVersion) -> None:
        super().__init__(HandshakeState.StConfirm, HandshakeState.StDone)
        self.accept = accept


class MsgRefuseMsg(Message[HandshakeState]):
    """Transition: StConfirm -> StDone.

    Server refuses the handshake.
    """

    __slots__ = ("refuse",)

    def __init__(self, refuse: MsgRefuse) -> None:
        super().__init__(HandshakeState.StConfirm, HandshakeState.StDone)
        self.refuse = refuse


# ---------------------------------------------------------------------------
# Protocol definition
# ---------------------------------------------------------------------------


class HandshakeProtocol(Protocol[HandshakeState]):
    """Handshake miniprotocol state machine.

    Three states, two transitions from StConfirm (accept or refuse).
    The handshake is always miniprotocol number 0 and must complete
    within the spec-mandated 10 second timeout.

    Reference: ``Handshake`` type class instances in
    ``Ouroboros.Network.Protocol.Handshake.Type``
    """

    def initial_state(self) -> HandshakeState:
        return HandshakeState.StPropose

    def agency(self, state: HandshakeState) -> Agency:
        match state:
            case HandshakeState.StPropose:
                return Agency.Client
            case HandshakeState.StConfirm:
                return Agency.Server
            case HandshakeState.StDone:
                return Agency.Nobody
        raise ValueError(f"Unknown handshake state: {state}")  # pragma: no cover

    def valid_messages(self, state: HandshakeState) -> frozenset[type[Message[HandshakeState]]]:
        match state:
            case HandshakeState.StPropose:
                return frozenset({MsgProposeVersionsMsg})
            case HandshakeState.StConfirm:
                return frozenset({MsgAcceptVersionMsg, MsgRefuseMsg})
            case HandshakeState.StDone:
                return frozenset()
        raise ValueError(f"Unknown handshake state: {state}")  # pragma: no cover


# ---------------------------------------------------------------------------
# Error types
# ---------------------------------------------------------------------------


class HandshakeError(Exception):
    """Base exception for handshake failures."""


class HandshakeRefusedError(HandshakeError):
    """Raised when the server refuses the handshake."""

    def __init__(self, refuse: MsgRefuse) -> None:
        self.refuse = refuse
        super().__init__(f"Handshake refused: {refuse.reason}")


class HandshakeTimeoutError(HandshakeError):
    """Raised when the handshake exceeds the spec-mandated timeout."""


# ---------------------------------------------------------------------------
# Channel protocol — abstract byte-level I/O
# ---------------------------------------------------------------------------


class Channel(TypingProtocol):
    """Minimal async channel for sending/receiving raw bytes.

    In production this wraps the multiplexer's sub-channel for
    miniprotocol 0. For testing, a simple asyncio.Queue pair suffices.
    """

    async def send(self, data: bytes) -> None: ...
    async def recv(self) -> bytes: ...


# ---------------------------------------------------------------------------
# Version negotiation (pure logic)
# ---------------------------------------------------------------------------


def negotiate_version(
    client_versions: dict[int, NodeToNodeVersionData],
    server_versions: dict[int, NodeToNodeVersionData],
) -> MsgAcceptVersion | None:
    """Pure version negotiation — select highest common version.

    Mirrors ``pureHandshake`` from
    ``Ouroboros.Network.Protocol.Handshake.Direct``:

        Map.toDescList $ serverVersions `Map.intersection` clientVersions

    The highest version number present in both maps wins. Version data
    is taken from the server's perspective (the server's version data
    for the negotiated version number).

    The server's version data is the ``local`` argument of
    :func:`accept_n2n_version_data` and the client's is ``remote``, as in
    the Haskell server (``acceptOrRefuse``, Handshake/Server.hs).

    Args:
        client_versions: Client's proposed version table.
        server_versions: Server's known version table.

    Returns:
        ``MsgAcceptVersion`` if a common version is found, ``None`` otherwise.
    """
    # Intersection: versions present in both tables
    common = set(client_versions.keys()) & set(server_versions.keys())
    if not common:
        return None

    # Highest common version (Map.toDescList picks the first = highest)
    best = max(common)

    agreed = accept_n2n_version_data(server_versions[best], client_versions[best])
    if agreed is None:
        return None
    return MsgAcceptVersion(version_number=best, version_data=agreed)


def accept_n2n_version_data(
    local: NodeToNodeVersionData, remote: NodeToNodeVersionData
) -> NodeToNodeVersionData | None:
    """``acceptableVersion`` for ``NodeToNodeVersionData``.

    Haskell: ``instance Acceptable NodeToNodeVersionData``
    (cardano-diffusion/api/lib/Cardano/Network/NodeToNode/Version.hs:129-148
    at ouroboros-network f4bf3dd0). Both sides must use the same network
    magic (``None`` here is Haskell's ``Refuse``). Then:

    - ``diffusionMode = min local remote``: ``InitiatorOnlyDiffusionMode``
      sorts first, so the connection is initiator-only if either side is;
    - ``peerSharing = local <> remote``: the ``PeerSharing`` semigroup
      (PeerSelection/PeerSharing.hs:29-33) gives ``PeerSharingEnabled``
      only when both sides enable it;
    - ``query = local || remote``;
    - ``networkMagic`` is the local one.

    Peer sharing runs on a connection only when the agreed value is
    ``PeerSharingEnabled``. The server applies this to the client's proposal;
    the client applies it again to the server's accepted data
    (Handshake/Client.hs:161-172), so both ends hold the same value.
    """
    if local.network_magic != remote.network_magic:
        return None
    both_enabled = (
        local.peer_sharing == PeerSharing.ENABLED and remote.peer_sharing == PeerSharing.ENABLED
    )
    return NodeToNodeVersionData(
        network_magic=local.network_magic,
        initiator_only_diffusion_mode=(
            local.initiator_only_diffusion_mode or remote.initiator_only_diffusion_mode
        ),
        peer_sharing=PeerSharing.ENABLED if both_enabled else PeerSharing.DISABLED,
        query=local.query or remote.query,
    )


# ---------------------------------------------------------------------------
# Client-side handshake runner
# ---------------------------------------------------------------------------


async def run_handshake_client(
    channel: Channel,
    network_magic: int,
    *,
    peer_sharing: PeerSharing = PeerSharing.ENABLED,
    timeout: float = HANDSHAKE_TIMEOUT_S,
) -> MsgAcceptVersion:
    """Run the client side of the handshake miniprotocol.

    High-level function that:
    1. Builds a version table for the given network magic
    2. Encodes and sends MsgProposeVersions
    3. Receives and decodes the server response
    4. On MsgAcceptVersion, checks that the version is one we proposed and
       applies :func:`accept_n2n_version_data` to our data and the server's
       (Handshake/Client.hs:147-172); raises on Refuse

    The entire exchange must complete within ``timeout`` seconds
    (spec-mandated 10 s for the handshake miniprotocol).

    Args:
        channel: Async byte-level channel (wraps multiplexer sub-channel).
        network_magic: Network discriminator (e.g. 764824073 for mainnet).
        peer_sharing: Our ``PeerSharing`` setting (the node's
            ``PeerSharing`` configuration).
        timeout: Maximum time for the handshake (default: 10 s per spec).

    Returns:
        ``MsgAcceptVersion`` with the negotiated version and the agreed
        version data.

    Raises:
        HandshakeRefusedError: If the server sends MsgRefuse.
        HandshakeTimeoutError: If the handshake exceeds the timeout.
        HandshakeError: For unexpected protocol errors, a version we did not
            propose (``NotRecognisedVersion``) or version data we cannot
            accept (``InvalidServerSelection``).
    """
    # Build version table with InitiatorAndResponder (the default).
    # Our mux now supports dual channels per protocol, so we can serve
    # responder-side traffic on outbound connections.
    version_table = build_version_table(network_magic, peer_sharing=peer_sharing)

    # Encode MsgProposeVersions
    propose_bytes = encode_propose_versions(version_table)

    try:
        async with asyncio.timeout(timeout):
            # Send proposal
            await channel.send(propose_bytes)

            # Receive response
            response_bytes = await channel.recv()
    except TimeoutError:
        raise HandshakeTimeoutError(f"Handshake timed out after {timeout}s") from None

    # Decode response
    response: HandshakeResponse = decode_handshake_response(response_bytes)

    if isinstance(response, MsgAcceptVersion):
        ours = version_table.get(response.version_number)
        if ours is None:
            raise HandshakeError(f"NotRecognisedVersion {response.version_number}")
        agreed = accept_n2n_version_data(ours, response.version_data)
        if agreed is None:
            raise HandshakeError(
                f"InvalidServerSelection {response.version_number}: "
                f"version data mismatch: {ours} /= {response.version_data}"
            )
        return MsgAcceptVersion(version_number=response.version_number, version_data=agreed)
    elif isinstance(response, MsgRefuse):
        raise HandshakeRefusedError(response)
    else:
        raise HandshakeError(f"Unexpected handshake response: {response!r}")


def peer_sharing_enabled(version_data: NodeToNodeVersionData) -> bool:
    """Whether the PeerSharing mini-protocol runs on this connection.

    Haskell builds the PeerSharing initiator and responder only when the
    agreed ``peerSharing`` is ``PeerSharingEnabled``
    (Ouroboros/Consensus/Network/NodeToNode.hs ``mkApps`` and
    cardano-diffusion ``nodeToNodeProtocols``). Sending on protocol 10 when
    it was not agreed makes the remote mux fail with
    ``UnknownMiniProtocol 10`` and tear the connection down.
    """
    return version_data.peer_sharing == PeerSharing.ENABLED


# ---------------------------------------------------------------------------
# Server-side handshake runner
# ---------------------------------------------------------------------------


async def run_handshake_server(
    channel: Channel,
    network_magic: int,
    *,
    peer_sharing: PeerSharing = PeerSharing.ENABLED,
    timeout: float = HANDSHAKE_TIMEOUT_S,
) -> MsgAcceptVersion:
    """Run the server side of the handshake miniprotocol.

    Receives MsgProposeVersions from the client, negotiates a common
    version, and responds with MsgAcceptVersion or MsgRefuse.

    Haskell ref:
        ``Ouroboros.Network.Protocol.Handshake.Server``
        ``pureHandshake`` in ``Ouroboros.Network.Protocol.Handshake.Direct``

    Args:
        channel: Async byte-level channel (wraps multiplexer sub-channel).
        network_magic: Our network magic for version negotiation.
        peer_sharing: Our ``PeerSharing`` setting (the node's
            ``PeerSharing`` configuration).
        timeout: Maximum time for the handshake (default: 10 s per spec).

    Returns:
        ``MsgAcceptVersion`` with the negotiated version and the agreed
        version data (:func:`accept_n2n_version_data`).

    Raises:
        HandshakeRefusedError: If no common version exists.
        HandshakeTimeoutError: If the handshake exceeds the timeout.
        HandshakeError: For unexpected protocol errors.
    """
    # Build our version table with InitiatorAndResponder (the default).
    server_versions = build_version_table(network_magic, peer_sharing=peer_sharing)

    try:
        async with asyncio.timeout(timeout):
            # Receive client's proposal
            propose_bytes = await channel.recv()
    except TimeoutError:
        raise HandshakeTimeoutError(f"Handshake server timed out after {timeout}s") from None

    # Decode the proposal
    from vibe.cardano.serialization import legacy_cbor

    proposal = legacy_cbor.loads(propose_bytes)
    # proposal = [0, {version: version_data, ...}]
    # A definite-length array only: Haskell reads the message with decodeListLen,
    # which fails on an indefinite one (0x9f), and IndefiniteArray subclasses list.
    if type(proposal) is not list or len(proposal) < 2 or proposal[0] != 0:
        raise HandshakeError(f"Invalid MsgProposeVersions: {proposal!r}")

    version_map = proposal[1]

    client_versions: dict[int, NodeToNodeVersionData] = {}
    for ver_num, ver_data in version_map.items():
        if isinstance(ver_data, list) and len(ver_data) >= 4:
            client_versions[ver_num] = NodeToNodeVersionData(
                network_magic=ver_data[0],
                initiator_only_diffusion_mode=bool(ver_data[1]),
                peer_sharing=PeerSharing(ver_data[2]),
                query=bool(ver_data[3]),
            )

    # Negotiate
    result = negotiate_version(client_versions, server_versions)

    if result is not None:
        # Accept — encode and send
        from .handshake.codec import encode_accept_version

        accept_bytes = encode_accept_version(result)
        try:
            async with asyncio.timeout(timeout):
                await channel.send(accept_bytes)
        except TimeoutError:
            raise HandshakeTimeoutError(
                f"Handshake server send timed out after {timeout}s"
            ) from None
        return result
    else:
        # Refuse — version mismatch
        refuse = MsgRefuse(
            reason=RefuseReasonVersionMismatch(versions=list(server_versions.keys()))
        )
        refuse_bytes = encode_refuse(refuse)
        try:
            async with asyncio.timeout(timeout):
                await channel.send(refuse_bytes)
        except TimeoutError:
            pass
        raise HandshakeRefusedError(refuse)
