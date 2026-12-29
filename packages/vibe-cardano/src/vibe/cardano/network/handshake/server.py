"""The handshake server, pure: from the client's proposal to the reply and the result.

Two layers, both without I/O:

* :func:`handshake_server_peer` is ``handshakeServerPeer``
  (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/Protocol/Handshake/Server.hs:23-48):
  given the ``MsgProposeVersions`` it received, the message it yields and the
  result it ends with.
* :func:`run_handshake_server` is what ``runHandshakeServer``
  (.../Ouroboros/Network/Protocol/Handshake.hs:238-277) does with the bytes of
  that proposal: ``codecHandshake`` decodes them in ``StPropose`` under
  ``byteLimitsHandshake`` (``runPeerWithLimits``, the size rule of
  ``runDecoderWithLimit``, .../Ouroboros/Network/Driver/Limits.hs:281-330),
  the peer runs, and the reply is encoded. When the decoder fails or the size
  limit is exceeded the server writes nothing and the connection ends.

* :func:`run_handshake_server_on_bearer` is the I/O around it (m7.8.1 part b):
  ``runHandshakeServer`` reads the proposal from the bearer through
  ``bearerAsChannel`` (vendor/ouroboros-network/network-mux/src/Network/Mux/Types.hs:507-530)
  before any mux exists, and writes the reply as one SDU. The running N2C
  listener (:func:`vibe.cardano.node.inbound_server.run_n2c_server`) calls it
  with :func:`run_n2c_handshake_server`, the N2N listener
  (:func:`vibe.cardano.node.inbound_server.run_n2n_server`, m7.7.4b) with
  :func:`run_n2n_handshake_server` and the 10 s ``timeLimitsHandshake``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
from vibe.cardano.network.handshake.api import (
    MAX_TRANSMISSION_UNIT,
    Accept,
    HandshakeError,
    HandshakeMessage,
    HandshakeNegotiationResult,
    HandshakeQueryResult,
    HandshakeState,
    MsgAcceptVersion,
    MsgProposeVersions,
    MsgQueryReply,
    MsgRefuse,
    R,
    Refuse,
    VData,
    VersionDataCodec,
    Versions,
    VNumber,
    accept_or_refuse,
    decode_query_result,
    encode_versions,
)
from vibe.cardano.network.handshake.codec import (
    HANDSHAKE_PROTOCOL_ID,
    decode_handshake_message,
    encode_handshake_message,
)

__all__ = [
    "HANDSHAKE_QUERY_SHUTDOWN_DELAY_S",
    "DecodeFailure",
    "ExceededSizeLimit",
    "ExceededTimeLimit",
    "HandshakeServerRun",
    "NeedMoreInput",
    "ServerStep",
    "handshake_server_peer",
    "run_handshake_server",
    "run_handshake_server_on_bearer",
    "run_n2c_handshake_server",
    "run_n2n_handshake_server",
]


HANDSHAKE_QUERY_SHUTDOWN_DELAY_S: float = 20.0
"""How long the connection handler sleeps after answering a version query.

The connection handler sleeps this long after ``HandshakeQueryResult``; the
client is expected to close first. The socket does not wait for it: the
connection manager ends a query connection as soon as the handler reports it
(``HandshakeConnectionQuery``, .../ConnectionManager/Core.hs:903-905) and the
server closes the socket (.../Ouroboros/Network/Server.hs:241-248). The N2C
listener therefore closes right after ``MsgQueryReply`` (M7.8.1d); the N2N
listener still holds the connection this long.

Haskell: ``handshake_QUERY_SHUTDOWN_DELAY = 20``
(vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
Protocol/Handshake.hs:279-283), used by ``makeConnectionHandler``
(.../Ouroboros/Network/ConnectionHandler.hs:475-479).
"""


@dataclass(frozen=True)
class ServerStep(Generic[R, VNumber, VData]):
    """What ``handshakeServerPeer`` yields and returns for one proposal.

    ``result`` is Haskell's ``Either (HandshakeProtocolError vNumber)
    (HandshakeResult r vNumber vData)``: a :class:`HandshakeError` is the
    ``Left``.
    """

    reply: HandshakeMessage
    result: HandshakeNegotiationResult | HandshakeQueryResult | HandshakeError


def handshake_server_peer(
    codec: VersionDataCodec[VNumber, VData],
    accept_version: Callable[[VData, VData], Accept[VData] | Refuse],
    query: Callable[[VData], bool],
    versions: Versions[VNumber, VData, R],
    message: MsgProposeVersions[VNumber],
) -> ServerStep[R, VNumber, VData]:
    """Answer a proposal (Server.hs:34-48).

    * ``acceptOrRefuse`` agrees on a version and the agreed data ask for a
      query (``query agreedData``): ``MsgQueryReply`` with the *local* table
      (``encodeVersions encodeData versions``) and the result
      ``decodeQueryResult decodeData vMap`` of the *remote* table;
    * agreed otherwise: ``MsgAcceptVersion vNumber (encodeData vNumber
      agreedData)`` and ``HandshakeNegotiationResult r vNumber agreedData``;
    * refused: ``MsgRefuse vReason`` and ``HandshakeError vReason``.
    """
    v_map = message.versions
    outcome = accept_or_refuse(codec, accept_version, versions, v_map)
    if isinstance(outcome, tuple):
        app, number, agreed = outcome
        if query(agreed):
            return ServerStep(
                MsgQueryReply(encode_versions(codec.encode_data, versions)),
                decode_query_result(codec.decode_data, v_map),
            )
        return ServerStep(
            MsgAcceptVersion(number, codec.encode_data(number, agreed)),
            HandshakeNegotiationResult(app, number, agreed),
        )
    return ServerStep(MsgRefuse(outcome), HandshakeError(outcome))


# ---------------------------------------------------------------------------
# Bytes in, bytes out
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DecodeFailure:
    """``codecHandshake`` rejected the proposal (cborg ``DeserialiseFailure``).

    The driver throws; the server writes nothing and the connection ends.
    """

    offset: int
    message: str


@dataclass(frozen=True, slots=True)
class ExceededSizeLimit:
    """More than ``byteLimitsHandshake`` (5760 bytes) for one message.

    Haskell: ``runDecoderWithLimit`` returns ``Left Nothing``, which the driver
    raises as ``ExceededSizeLimit StPropose`` (Driver/Limits.hs:316-327).
    """

    consumed: int


@dataclass(frozen=True, slots=True)
class ExceededTimeLimit:
    """No complete message within the state's time limit.

    Haskell: ``runPeerWithLimits`` throws ``ExceededTimeLimit`` (a
    ``ProtocolLimitFailure``, .../Ouroboros/Network/Driver/Limits.hs) when the
    message of a state with a time limit does not arrive in time; the
    handshake fails with ``HandshakeProtocolLimit`` and nothing is written.
    Node-to-node runs both states with ``shortWait`` (10 s,
    ``timeLimitsHandshake``, Handshake/Codec.hs:80-88).
    """

    seconds: float


@dataclass(frozen=True, slots=True)
class NeedMoreInput:
    """The bytes end inside the proposal and are within the limit.

    The Haskell server keeps reading. Node-to-node runs with
    ``timeLimitsHandshake`` (``shortWait``, 10 s in ``StPropose``); the local
    (N2C) server runs with ``noTimeLimitsHandshake``, so it waits until the
    client closes (cardano-diffusion/lib/Cardano/Network/Diffusion.hs:82-100,
    Handshake/Codec.hs:80-99).
    """

    received: int


type HandshakeServerOutcome = (
    HandshakeNegotiationResult
    | HandshakeQueryResult
    | HandshakeError
    | DecodeFailure
    | ExceededSizeLimit
    | ExceededTimeLimit
    | NeedMoreInput
)


@dataclass(frozen=True)
class HandshakeServerRun:
    """The server's answer to some bytes on the handshake channel.

    ``reply`` is the encoded message the server writes, ``None`` when it
    writes nothing; ``consumed`` the bytes the proposal took (the driver keeps
    the rest as trailing input, which the handshake never reads).
    """

    reply: bytes | None
    outcome: HandshakeServerOutcome
    consumed: int = 0


def run_handshake_server(
    data: bytes,
    versions: Versions[VNumber, VData, R],
    *,
    version_number_codec: object,
    version_data_codec: VersionDataCodec[VNumber, VData],
    accept_version: Callable[[VData, VData], Accept[VData] | Refuse],
    query_version: Callable[[VData], bool],
    size_limit: int = MAX_TRANSMISSION_UNIT,
) -> HandshakeServerRun:
    """Decode a proposal from ``data``, run :func:`handshake_server_peer`, encode the reply.

    The size rule is ``runDecoderWithLimit``'s for input that arrived at once:
    a decoder failure stands whatever the size; a finished message longer than
    ``size_limit`` is ``ExceededSizeLimit``; input that ends inside the message
    is ``ExceededSizeLimit`` past the limit and :class:`NeedMoreInput` within it.

    Haskell: ``runHandshakeServer`` (.../Ouroboros/Network/Protocol/Handshake.hs:256-277)
    with ``byteLimitsHandshake`` (Codec.hs:54-68).
    """
    try:
        msg, consumed = decode_handshake_message(
            version_number_codec, HandshakeState.StPropose, data
        )
    except DecoderErrorDeserialiseFailure as e:
        if e.message == "end of input":
            if len(data) > size_limit:
                return HandshakeServerRun(None, ExceededSizeLimit(len(data)))
            return HandshakeServerRun(None, NeedMoreInput(len(data)))
        return HandshakeServerRun(None, DecodeFailure(e.offset, e.message))
    if consumed > size_limit:
        return HandshakeServerRun(None, ExceededSizeLimit(consumed), consumed)
    assert isinstance(msg, MsgProposeVersions)
    step = handshake_server_peer(version_data_codec, accept_version, query_version, versions, msg)
    return HandshakeServerRun(
        encode_handshake_message(version_number_codec, step.reply), step.result, consumed
    )


def run_n2c_handshake_server(
    data: bytes, versions: Versions[VNumber, VData, R]
) -> HandshakeServerRun:
    """:func:`run_handshake_server` with the node-to-client arguments.

    Haskell: the local ``HandshakeArguments`` of cardano-diffusion
    (vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100):
    ``nodeToClientHandshakeCodec``, ``nodeToClientVersionDataCodec``,
    ``acceptableVersion`` and ``queryVersion``.
    """
    from vibe.cardano.network.node_to_client.version import (
        node_to_client_version_codec,
        node_to_client_version_data_codec,
    )

    return run_handshake_server(
        data,
        versions,
        version_number_codec=node_to_client_version_codec,
        version_data_codec=node_to_client_version_data_codec,
        accept_version=lambda local, remote: local.acceptable_version(remote),
        query_version=lambda d: d.query_version(),
    )


def run_n2n_handshake_server(
    data: bytes, versions: Versions[VNumber, VData, R]
) -> HandshakeServerRun:
    """:func:`run_handshake_server` with the node-to-node arguments.

    Haskell: ``daNtnHandshakeArguments``
    (vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion.hs:82-91):
    ``nodeToNodeHandshakeCodec`` (``codecHandshake nodeToNodeVersionCodec``),
    ``nodeToNodeVersionDataCodec``, ``acceptableVersion`` and ``queryVersion``
    of ``NodeToNodeVersionData``. Its ``timeLimitsHandshake`` is the
    ``time_limit`` of :func:`run_handshake_server_on_bearer`.
    """
    from vibe.cardano.network.handshake.node_to_node_version import (
        node_to_node_version_codec,
        node_to_node_version_data_codec,
    )

    return run_handshake_server(
        data,
        versions,
        version_number_codec=node_to_node_version_codec,
        version_data_codec=node_to_node_version_data_codec,
        accept_version=lambda local, remote: local.acceptable_version(remote),
        query_version=lambda d: d.query_version(),
    )


async def run_handshake_server_on_bearer(
    bearer: object,
    answer: Callable[[bytes], HandshakeServerRun],
    *,
    time_limit: float | None = None,
) -> HandshakeServerRun:
    """Run the server side of the handshake on a bearer, before the mux starts.

    Haskell: ``runHandshakeServer``
    (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
    Protocol/Handshake.hs:256-277) runs ``handshakeServerPeer`` with
    ``runPeerWithLimits`` over ``bearerAsChannel bearer handshakeProtocolNum
    ResponderDir`` (vendor/ouroboros-network/network-mux/src/Network/Mux/Types.hs:507-530):

    * ``recv`` is the payload of the next SDU, whatever its mini-protocol
      number and direction (``msBlob . fst <$> read bearer``); the driver
      feeds the payloads to the incremental decoder until the message is
      complete or the decoder fails (``runDecoderWithLimit``,
      .../Ouroboros/Network/Driver/Limits.hs:281-330). Here ``answer`` is
      re-run on the bytes so far while it returns :class:`NeedMoreInput`;
    * ``send`` writes the encoded reply as one responder-direction SDU on
      mini-protocol 0, whatever its length (``wrap blob``, Types.hs:520-530);
    * the node-to-client arguments carry ``noTimeLimitsHandshake``
      (vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion.hs:92-100),
      so the read waits as long as the client keeps the connection
      (``time_limit=None``); the node-to-node ones ``timeLimitsHandshake``
      (Diffusion.hs:82-91), ``shortWait`` in ``StPropose``: with
      ``time_limit=SHORT_WAIT_S`` a proposal not complete in 10 s ends the
      handshake with :class:`ExceededTimeLimit` and no reply.

    ``answer`` is the pure server for the protocol, e.g.
    ``lambda data: run_n2c_handshake_server(data, versions)``. Returns the
    run whose outcome is not :class:`NeedMoreInput`; the caller acts on it as
    the connection handler does (ConnectionHandler.hs:443-479). The bearer's
    own errors (the client closing, a bad SDU header) propagate.
    """
    from vibe.core.multiplexer.bearer import timestamp_now
    from vibe.core.multiplexer.segment import MuxSegment

    async def read_proposal() -> HandshakeServerRun:
        data = b""
        while True:
            segment = await bearer.read_segment()  # type: ignore[attr-defined]
            data += segment.payload
            run = answer(data)
            if not isinstance(run.outcome, NeedMoreInput):
                return run

    if time_limit is None:
        run = await read_proposal()
    else:
        try:
            async with asyncio.timeout(time_limit):
                run = await read_proposal()
        except TimeoutError:
            return HandshakeServerRun(None, ExceededTimeLimit(time_limit))
    if run.reply is not None:
        await bearer.write_segment(  # type: ignore[attr-defined]
            MuxSegment(
                timestamp=timestamp_now(),
                protocol_id=HANDSHAKE_PROTOCOL_ID,
                is_initiator=False,
                payload=run.reply,
            )
        )
    return run
