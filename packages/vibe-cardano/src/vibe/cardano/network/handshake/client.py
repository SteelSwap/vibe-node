"""The handshake client: propose the local versions, then act on the server's reply.

Two layers, as for the server (:mod:`.server`):

* :func:`handshake_client_peer` is ``handshakeClientPeer``
  (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
  Protocol/Handshake/Client.hs:31-172), pure: the proposal it yields, and the
  result it ends with for each reply;
* :func:`run_handshake_client_on_bearer` is ``runHandshakeClient``
  (.../Ouroboros/Network/Protocol/Handshake.hs:140-176): it writes the
  proposal as one initiator-direction SDU on mini-protocol 0 straight on the
  bearer, before any mux exists, and reads the reply with ``codecHandshake``
  in ``StConfirm`` under ``byteLimitsHandshake`` and the time limits it is
  given. The connection handler runs it first on every outbound connection
  (``outboundConnectionHandler``, .../Ouroboros/Network/ConnectionHandler.hs:339-394).

:func:`run_n2n_handshake_client_on_bearer` fills in the node-to-node
arguments (``daNtnHandshakeArguments``,
vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/Diffusion.hs:82-91):
``nodeToNodeHandshakeCodec``, ``nodeToNodeVersionDataCodec``,
``acceptableVersion`` and ``timeLimitsHandshake`` (``shortWait``, 10 s).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from vibe.cardano.binary.decoding import DecoderErrorDeserialiseFailure
from vibe.cardano.network.handshake.api import (
    MAX_TRANSMISSION_UNIT,
    SHORT_WAIT_S,
    Accept,
    HandshakeDecodeError,
    HandshakeError,
    HandshakeMessage,
    HandshakeNegotiationResult,
    HandshakeQueryResult,
    HandshakeState,
    InvalidServerSelection,
    MsgAcceptVersion,
    MsgProposeVersions,
    MsgQueryReply,
    MsgRefuse,
    MsgReplyVersions,
    NotRecognisedVersion,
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
from vibe.cardano.network.handshake.server import (
    DecodeFailure,
    ExceededSizeLimit,
    ExceededTimeLimit,
)

__all__ = [
    "HandshakeClientRun",
    "handshake_client_peer",
    "handshake_client_proposal",
    "run_handshake_client_on_bearer",
    "run_n2n_handshake_client_on_bearer",
]


type ClientResult = (
    HandshakeNegotiationResult
    | HandshakeQueryResult
    | HandshakeError
    | NotRecognisedVersion
    | InvalidServerSelection
)
"""``Either (HandshakeProtocolError vNumber) (HandshakeResult r vNumber vData)``."""


def handshake_client_proposal(
    codec: VersionDataCodec[VNumber, VData], versions: Versions[VNumber, VData, R]
) -> MsgProposeVersions[VNumber]:
    """The message the client yields first: ``MsgProposeVersions (encodeVersions encodeData versions)``.

    Haskell: Client.hs:118-120.
    """
    return MsgProposeVersions(encode_versions(codec.encode_data, versions))


def handshake_client_peer(
    codec: VersionDataCodec[VNumber, VData],
    accept_version: Callable[[VData, VData], Accept[VData] | Refuse],
    versions: Versions[VNumber, VData, R],
    reply: HandshakeMessage,
) -> ClientResult:
    """The result of ``handshakeClientPeer`` for the server's ``reply`` (Client.hs:122-172).

    * ``MsgReplyVersions vMap`` (simultaneous open): ``acceptOrRefuse`` on
      ``vMap``: ``HandshakeNegotiationResult`` or ``HandshakeError reason``;
    * ``MsgQueryReply vMap``: ``decodeQueryResult decodeData vMap``;
    * ``MsgRefuse reason``: ``HandshakeError reason``;
    * ``MsgAcceptVersion v params``: ``NotRecognisedVersion v`` if ``v`` is not
      in the local table; ``HandshakeError (HandshakeDecodeError v err)`` if
      ``params`` do not decode; else ``acceptVersion localData remoteData``:
      ``HandshakeNegotiationResult (app agreed) v agreed`` or
      ``InvalidServerSelection v err``.
    """
    if isinstance(reply, MsgReplyVersions):
        outcome = accept_or_refuse(codec, accept_version, versions, reply.versions)
        if isinstance(outcome, tuple):
            app, number, agreed = outcome
            return HandshakeNegotiationResult(app, number, agreed)
        return HandshakeError(outcome)
    if isinstance(reply, MsgQueryReply):
        return decode_query_result(codec.decode_data, reply.versions)
    if isinstance(reply, MsgRefuse):
        return HandshakeError(reply.reason)
    if isinstance(reply, MsgAcceptVersion):
        number = reply.version_number
        version = versions.get_versions.get(number)
        if version is None:
            return NotRecognisedVersion(number)
        remote = codec.decode_data(number, reply.version_params)
        if isinstance(remote, str):
            return HandshakeError(HandshakeDecodeError(number, remote))
        accepted = accept_version(version.version_data, remote)
        if isinstance(accepted, Refuse):
            return InvalidServerSelection(number, accepted.reason)
        return HandshakeNegotiationResult(
            version.version_application(accepted.version_data), number, accepted.version_data
        )
    raise TypeError(f"not a reply in StConfirm: {reply!r}")


type HandshakeClientOutcome = ClientResult | DecodeFailure | ExceededSizeLimit | ExceededTimeLimit


@dataclass(frozen=True)
class HandshakeClientRun:
    """What the client sent and how the handshake ended.

    ``reply`` is the decoded server message, ``None`` when there was none (a
    limit or a decoder failure).
    """

    proposal: bytes
    reply: HandshakeMessage | None
    outcome: HandshakeClientOutcome


async def run_handshake_client_on_bearer(
    bearer: object,
    versions: Versions[VNumber, VData, R],
    *,
    version_number_codec: object,
    version_data_codec: VersionDataCodec[VNumber, VData],
    accept_version: Callable[[VData, VData], Accept[VData] | Refuse],
    time_limit: float | None,
    size_limit: int = MAX_TRANSMISSION_UNIT,
) -> HandshakeClientRun:
    """Run the client side of the handshake on a bearer, before the mux starts.

    Haskell: ``runHandshakeClient`` (.../Ouroboros/Network/Protocol/Handshake.hs:158-176)
    over ``bearerAsChannel bearer handshakeProtocolNum InitiatorDir``
    (vendor/ouroboros-network/network-mux/src/Network/Mux/Types.hs:507-530):

    * ``send`` writes the encoded proposal as one initiator-direction SDU on
      mini-protocol 0, whatever its length;
    * ``recv`` is the payload of the next SDU, whatever its number and
      direction; payloads are fed to the decoder in ``StConfirm`` until the
      reply is complete (``runDecoderWithLimit``, Driver/Limits.hs:281-330).
      A decoder failure is :class:`DecodeFailure`, more than ``size_limit``
      bytes :class:`ExceededSizeLimit`, and no complete reply within
      ``time_limit`` seconds of the proposal :class:`ExceededTimeLimit`
      (``timeLimitsHandshake``, ``StConfirm`` is ``shortWait``,
      Handshake/Codec.hs:80-88);
    * bytes after the reply in the same SDU are dropped with the channel.

    The bearer's own errors (the server closing, a bad SDU header) propagate,
    as ``runHandshakeClient`` leaves ``IOException`` and ``MuxError`` to the
    connection handler (ConnectionHandler.hs:350-356).
    """
    from vibe.core.multiplexer.bearer import timestamp_now
    from vibe.core.multiplexer.segment import MuxSegment

    proposal = encode_handshake_message(
        version_number_codec, handshake_client_proposal(version_data_codec, versions)
    )
    await bearer.write_segment(  # type: ignore[attr-defined]
        MuxSegment(
            timestamp=timestamp_now(),
            protocol_id=HANDSHAKE_PROTOCOL_ID,
            is_initiator=True,
            payload=proposal,
        )
    )

    async def read_reply() -> HandshakeMessage | DecodeFailure | ExceededSizeLimit:
        data = b""
        while True:
            segment = await bearer.read_segment()  # type: ignore[attr-defined]
            data += segment.payload
            try:
                msg, consumed = decode_handshake_message(
                    version_number_codec, HandshakeState.StConfirm, data
                )
            except DecoderErrorDeserialiseFailure as e:
                if e.message == "end of input":
                    if len(data) > size_limit:
                        return ExceededSizeLimit(len(data))
                    continue
                return DecodeFailure(e.offset, e.message)
            if consumed > size_limit:
                return ExceededSizeLimit(consumed)
            return msg

    try:
        if time_limit is None:
            got = await read_reply()
        else:
            async with asyncio.timeout(time_limit):
                got = await read_reply()
    except TimeoutError:
        return HandshakeClientRun(proposal, None, ExceededTimeLimit(time_limit or 0.0))
    if isinstance(got, (DecodeFailure, ExceededSizeLimit)):
        return HandshakeClientRun(proposal, None, got)
    return HandshakeClientRun(
        proposal, got, handshake_client_peer(version_data_codec, accept_version, versions, got)
    )


async def run_n2n_handshake_client_on_bearer(
    bearer: object, versions: Versions[VNumber, VData, R]
) -> HandshakeClientRun:
    """:func:`run_handshake_client_on_bearer` with the node-to-node arguments.

    Haskell: ``daNtnHandshakeArguments`` (cardano-diffusion/lib/Cardano/Network/
    Diffusion.hs:82-91): ``nodeToNodeHandshakeCodec``,
    ``nodeToNodeVersionDataCodec``, ``acceptableVersion`` and
    ``timeLimitsHandshake`` (10 s in ``StConfirm``).
    """
    from vibe.cardano.network.handshake.node_to_node_version import (
        node_to_node_version_codec,
        node_to_node_version_data_codec,
    )

    return await run_handshake_client_on_bearer(
        bearer,
        versions,
        version_number_codec=node_to_node_version_codec,
        version_data_codec=node_to_node_version_data_codec,
        accept_version=lambda local, remote: local.acceptable_version(remote),
        time_limit=SHORT_WAIT_S,
    )
