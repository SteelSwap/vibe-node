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

The socket loop that feeds it (the bearer, the time limits, the N2C TaskGroup) is the cut-over's (m7.8.1 part b); nothing here is
wired into the running node yet.
"""

from __future__ import annotations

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
    decode_handshake_message,
    encode_handshake_message,
)

__all__ = [
    "DecodeFailure",
    "ExceededSizeLimit",
    "HandshakeServerRun",
    "NeedMoreInput",
    "ServerStep",
    "handshake_server_peer",
    "run_handshake_server",
    "run_n2c_handshake_server",
]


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
