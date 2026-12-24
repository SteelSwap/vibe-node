"""Handshake miniprotocol CBOR message types (miniprotocol ID 0).

Implements the three handshake messages defined in the Ouroboros network
specification and the Haskell reference implementation
(``Ouroboros.Network.Protocol.Handshake.Codec``):

* **MsgProposeVersions** — client proposes a version table to the server
* **MsgAcceptVersion** — server accepts a mutually supported version
* **MsgRefuse** — server refuses the handshake with a typed reason

Wire format references:
    - ``codecHandshake`` in ``Ouroboros.Network.Protocol.Handshake.Codec``
    - ``nodeToNodeCodecCBORTerm`` in ``Ouroboros.Network.NodeToNode.Version``
    - ``nodeToNodeVersionCodec`` in ``Ouroboros.Network.NodeToNode.Version``
    - ``encodeRefuseReason`` / ``decodeRefuseReason`` in the same Codec module

Version data encoding (N2N V14+):
    ``[networkMagic :: uint32, initiatorOnly :: bool, peerSharing :: uint8, query :: bool]``

This is the pre-M7 codec, moved here unchanged from ``network/handshake.py``
when the handshake contract package (:mod:`.api`) was created. The N2C
version data type is the contract's
:class:`~vibe.cardano.network.node_to_client.version.NodeToClientVersionData`.
m7.8.1 (N2C) and m7.7.4 (N2N) replace the remaining message types and
encoders with ports of ``codecHandshake`` over the :mod:`.api` types.

The port is at the end of this module (m7.8.1a):
:func:`encode_handshake_message` and :func:`decode_handshake_message`, generic
over the version-number codec. The N2C server
(:mod:`vibe.cardano.network.handshake.server`) uses it; the running node does
not yet (m7.8.1 part b).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Union

from vibe.cardano.binary.decoding import MIN_VERSION, DecoderErrorDeserialiseFailure
from vibe.cardano.binary.encoder import Encoder, encode_term
from vibe.cardano.binary.reader import CborReader
from vibe.cardano.binary.term import decode_term
from vibe.cardano.network.handshake import api
from vibe.cardano.network.node_to_client.version import NodeToClientVersionData
from vibe.cardano.serialization import legacy_cbor

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

HANDSHAKE_PROTOCOL_ID: int = 0
"""Handshake is always miniprotocol number 0."""

HANDSHAKE_TIMEOUT_S: float = 10.0
"""SDU timeout for the handshake miniprotocol (spec-mandated 10 s)."""

# Well-known network magic values.
MAINNET_NETWORK_MAGIC: int = 764824073
PREPROD_NETWORK_MAGIC: int = 1
PREVIEW_NETWORK_MAGIC: int = 2

# Current node-to-node protocol versions supported by the Haskell node.
# Reference: ``NodeToNodeVersion`` data type in
# ``ouroboros-network-api/src/Ouroboros/Network/NodeToNode/Version.hs``
# As of ouroboros-network-0.22, only V14 and V15 are active.
N2N_V14: int = 14
N2N_V15: int = 15

# Current node-to-client protocol versions supported by the Haskell node.
# Reference: ``NodeToClientVersion`` data type in
# ``ouroboros-network-api/src/Ouroboros/Network/NodeToClient/Version.hs``
# N2C versions use a 2-element version data: [networkMagic, query].
N2C_V16: int = 16
N2C_V17: int = 17
N2C_V18: int = 18
N2C_V19: int = 19
N2C_V20: int = 20

# CBOR message tags (first element of the outer list).
_MSG_PROPOSE_VERSIONS: int = 0
_MSG_ACCEPT_VERSION: int = 1
_MSG_REFUSE: int = 2

# Refuse-reason sub-tags (first element of the reason list).
_REFUSE_VERSION_MISMATCH: int = 0
_REFUSE_DECODE_ERROR: int = 1
_REFUSE_REFUSED: int = 2


# ---------------------------------------------------------------------------
# Peer-sharing enum
# ---------------------------------------------------------------------------


class PeerSharing(enum.IntEnum):
    """Peer sharing mode negotiated during handshake.

    Reference: ``PeerSharing`` in ``Ouroboros.Network.PeerSelection.PeerSharing``
    V14+ codec uses 0 = disabled, 1 = enabled.
    """

    DISABLED = 0
    ENABLED = 1


# ---------------------------------------------------------------------------
# Version data
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NodeToNodeVersionData:
    """Parameters carried alongside each proposed version number.

    Encoding (V14+): ``[networkMagic, initiatorOnly, peerSharing, query]``
    Reference: ``nodeToNodeCodecCBORTerm`` in
    ``Ouroboros.Network.NodeToNode.Version``
    """

    network_magic: int
    """Network discriminator (e.g. 764824073 for mainnet)."""

    initiator_only_diffusion_mode: bool = False
    """True  -> InitiatorOnlyDiffusionMode (no responder).
    False -> InitiatorAndResponderDiffusionMode."""

    peer_sharing: PeerSharing = PeerSharing.DISABLED
    """Whether this node participates in peer sharing."""

    query: bool = False
    """Query flag — when True the initiator only wants to query, not sync."""


# ---------------------------------------------------------------------------
# Message dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MsgProposeVersions:
    """Client -> Server: propose a set of versions with their parameters.

    Wire format: ``[0, {versionNumber: versionData, ...}]``
    The version table is a CBOR map keyed by integer version numbers.
    """

    version_table: dict[int, NodeToNodeVersionData]


@dataclass(frozen=True, slots=True)
class MsgAcceptVersion:
    """Server -> Client: accept a mutually supported version.

    Wire format: ``[1, versionNumber, versionData]``
    """

    version_number: int
    version_data: NodeToNodeVersionData


@dataclass(frozen=True, slots=True)
class RefuseReasonVersionMismatch:
    """No common version.  Wire: ``[0, [versionNumbers...]]``."""

    versions: list[int]


@dataclass(frozen=True, slots=True)
class RefuseReasonHandshakeDecodeError:
    """Decode error for a specific version.  Wire: ``[1, versionNumber, msg]``."""

    version_number: int
    message: str


@dataclass(frozen=True, slots=True)
class RefuseReasonRefused:
    """Explicit refusal for a version.  Wire: ``[2, versionNumber, msg]``."""

    version_number: int
    message: str


RefuseReason = Union[
    RefuseReasonVersionMismatch,
    RefuseReasonHandshakeDecodeError,
    RefuseReasonRefused,
]


@dataclass(frozen=True, slots=True)
class MsgRefuse:
    """Server -> Client: refuse the handshake.

    Wire format: ``[2, reason]``
    """

    reason: RefuseReason


HandshakeResponse = Union[MsgAcceptVersion, MsgRefuse]


# ---------------------------------------------------------------------------
# Version-data encoding helpers
# ---------------------------------------------------------------------------


def _encode_version_data(vd: NodeToNodeVersionData) -> list:
    """Encode ``NodeToNodeVersionData`` to a CBOR-serialisable list.

    Reference: ``encodeTerm`` inside ``nodeToNodeCodecCBORTerm`` (V14+ branch).
    """
    return [
        vd.network_magic,
        vd.initiator_only_diffusion_mode,
        int(vd.peer_sharing),
        vd.query,
    ]


def _decode_version_data(term: list) -> NodeToNodeVersionData:
    """Decode a CBOR list back to ``NodeToNodeVersionData``.

    Reference: ``decodeTerm`` inside ``nodeToNodeCodecCBORTerm`` (V14+ branch).

    Raises:
        ValueError: If the term structure is invalid.
    """
    if not isinstance(term, list) or len(term) != 4:
        raise ValueError(f"Expected list of 4 elements, got: {term!r}")

    network_magic = term[0]
    if not isinstance(network_magic, int) or network_magic < 0 or network_magic > 0xFFFFFFFF:
        raise ValueError(f"networkMagic out of bound: {network_magic}")

    initiator_only = term[1]
    if not isinstance(initiator_only, bool):
        raise ValueError(f"Expected bool for initiatorOnly, got: {initiator_only!r}")

    peer_sharing_raw = term[2]
    if not isinstance(peer_sharing_raw, int) or peer_sharing_raw not in (0, 1):
        raise ValueError(f"peerSharing out of bound: {peer_sharing_raw}")

    query = term[3]
    if not isinstance(query, bool):
        raise ValueError(f"Expected bool for query, got: {query!r}")

    return NodeToNodeVersionData(
        network_magic=network_magic,
        initiator_only_diffusion_mode=initiator_only,
        peer_sharing=PeerSharing(peer_sharing_raw),
        query=query,
    )


# ---------------------------------------------------------------------------
# Public API — building version tables
# ---------------------------------------------------------------------------


def build_version_table(
    network_magic: int,
    *,
    initiator_only: bool = False,
    peer_sharing: PeerSharing = PeerSharing.ENABLED,
    query: bool = False,
) -> dict[int, NodeToNodeVersionData]:
    """Build a version table with current N2N versions (V14, V15).

    This is the table a client sends inside ``MsgProposeVersions``.

    Args:
        network_magic: The network discriminator (e.g. ``MAINNET_NETWORK_MAGIC``).
        initiator_only: Whether to run in initiator-only diffusion mode.
        peer_sharing: Peer sharing preference.
        query: Whether this is a query-only connection.

    Returns:
        A dict mapping version numbers to ``NodeToNodeVersionData``.
    """
    vd = NodeToNodeVersionData(
        network_magic=network_magic,
        initiator_only_diffusion_mode=initiator_only,
        peer_sharing=peer_sharing,
        query=query,
    )
    return {N2N_V14: vd, N2N_V15: vd}


def build_n2c_version_table(
    network_magic: int,
    *,
    query: bool = False,
) -> dict[int, NodeToClientVersionData]:
    """Build a version table with current N2C versions (V16--V20).

    This is the table a server advertises for node-to-client handshake.

    Reference: ``nodeToClientVersions`` in
    ``Ouroboros.Network.NodeToClient.Version``

    Args:
        network_magic: The network discriminator (e.g. ``MAINNET_NETWORK_MAGIC``).
        query: Whether this is a query-only connection.

    Returns:
        A dict mapping version numbers to ``NodeToClientVersionData``.
    """
    vd = NodeToClientVersionData(
        network_magic=network_magic,
        query=query,
    )
    return {
        N2C_V16: vd,
        N2C_V17: vd,
        N2C_V18: vd,
        N2C_V19: vd,
        N2C_V20: vd,
    }


def _encode_n2c_version_data(vd: NodeToClientVersionData) -> list:
    """Encode ``NodeToClientVersionData`` to a CBOR-serialisable list.

    Reference: ``encodeTerm`` inside ``nodeToClientCodecCBORTerm``.
    """
    return [vd.network_magic, vd.query]


def _decode_n2c_version_data(term: list) -> NodeToClientVersionData:
    """Decode a CBOR list back to ``NodeToClientVersionData``.

    Reference: ``decodeTerm`` inside ``nodeToClientCodecCBORTerm``.

    Raises:
        ValueError: If the term structure is invalid.
    """
    if not isinstance(term, list) or len(term) != 2:
        raise ValueError(f"Expected list of 2 elements for N2C version data, got: {term!r}")

    network_magic = term[0]
    if not isinstance(network_magic, int) or network_magic < 0 or network_magic > 0xFFFFFFFF:
        raise ValueError(f"networkMagic out of bound: {network_magic}")

    query = term[1]
    if not isinstance(query, bool):
        raise ValueError(f"Expected bool for query, got: {query!r}")

    return NodeToClientVersionData(
        network_magic=network_magic,
        query=query,
    )


def encode_n2c_propose_versions(versions: dict[int, NodeToClientVersionData]) -> bytes:
    """Encode a ``MsgProposeVersions`` message for N2C to CBOR bytes.

    Wire format: ``[0, {versionNumber: versionData, ...}]``

    Args:
        versions: Mapping from version number to N2C version data.

    Returns:
        CBOR-encoded bytes ready for multiplexer framing.
    """
    version_map = {k: _encode_n2c_version_data(v) for k, v in sorted(versions.items())}
    msg = [_MSG_PROPOSE_VERSIONS, version_map]
    return legacy_cbor.dumps(msg)


def encode_n2c_accept_version(version_number: int, version_data: NodeToClientVersionData) -> bytes:
    """Encode a ``MsgAcceptVersion`` message for N2C to CBOR bytes.

    Wire format: ``[1, versionNumber, versionData]``
    """
    ver_data = _encode_n2c_version_data(version_data)
    msg = [_MSG_ACCEPT_VERSION, version_number, ver_data]
    return legacy_cbor.dumps(msg)


# ---------------------------------------------------------------------------
# Public API — CBOR encoding
# ---------------------------------------------------------------------------


def encode_propose_versions(versions: dict[int, NodeToNodeVersionData]) -> bytes:
    """Encode a ``MsgProposeVersions`` message to CBOR bytes.

    Wire format (from ``codecHandshake``):
        ``[0, {versionNumber: versionData, ...}]``

    The version table is a CBOR **map** whose keys are integer version
    numbers and whose values are the encoded version-data lists.

    Args:
        versions: Mapping from version number to version data.

    Returns:
        CBOR-encoded bytes ready for multiplexer framing.
    """
    # Build the CBOR map: {int -> list}
    # Keys must be sorted (CBOR canonical / deterministic) to match Haskell's
    # Map.toAscList serialisation order.
    version_map = {k: _encode_version_data(v) for k, v in sorted(versions.items())}
    msg = [_MSG_PROPOSE_VERSIONS, version_map]
    return legacy_cbor.dumps(msg)


def encode_accept_version(accept: MsgAcceptVersion) -> bytes:
    """Encode a ``MsgAcceptVersion`` message to CBOR bytes.

    Wire format: ``[1, versionNumber, versionData]``
    """
    ver_data = _encode_version_data(accept.version_data)
    msg = [_MSG_ACCEPT_VERSION, accept.version_number, ver_data]
    return legacy_cbor.dumps(msg)


def encode_refuse(refuse: MsgRefuse) -> bytes:
    """Encode a ``MsgRefuse`` message to CBOR bytes.

    Wire format: ``[2, [reason_tag, ...]]``
    """
    reason = refuse.reason
    if isinstance(reason, RefuseReasonVersionMismatch):
        reason_term = [_REFUSE_VERSION_MISMATCH, reason.versions]
    elif isinstance(reason, RefuseReasonHandshakeDecodeError):
        reason_term = [_REFUSE_DECODE_ERROR, reason.version_number, reason.message]
    elif isinstance(reason, RefuseReasonRefused):
        reason_term = [_REFUSE_REFUSED, reason.version_number, reason.message]
    else:
        raise ValueError(f"Unknown refuse reason: {reason!r}")
    msg = [_MSG_REFUSE, reason_term]
    return legacy_cbor.dumps(msg)


# ---------------------------------------------------------------------------
# Public API — CBOR decoding
# ---------------------------------------------------------------------------


def _decode_refuse_reason(reason_term: list) -> RefuseReason:
    """Decode a refuse-reason CBOR term.

    Reference: ``decodeRefuseReason`` in
    ``Ouroboros.Network.Protocol.Handshake.Codec``
    """
    if not isinstance(reason_term, list) or len(reason_term) < 2:
        raise ValueError(f"Invalid refuse reason: {reason_term!r}")

    tag = reason_term[0]

    if tag == _REFUSE_VERSION_MISMATCH:
        # [0, [versionNumbers...]]
        if len(reason_term) != 2:
            raise ValueError(f"VersionMismatch expects 2 elements, got {len(reason_term)}")
        version_list = reason_term[1]
        if not isinstance(version_list, list):
            raise ValueError(f"Expected list of versions, got: {version_list!r}")
        return RefuseReasonVersionMismatch(versions=version_list)

    elif tag == _REFUSE_DECODE_ERROR:
        # [1, versionNumber, errorMessage]
        if len(reason_term) != 3:
            raise ValueError(f"HandshakeDecodeError expects 3 elements, got {len(reason_term)}")
        return RefuseReasonHandshakeDecodeError(
            version_number=reason_term[1],
            message=reason_term[2],
        )

    elif tag == _REFUSE_REFUSED:
        # [2, versionNumber, errorMessage]
        if len(reason_term) != 3:
            raise ValueError(f"Refused expects 3 elements, got {len(reason_term)}")
        return RefuseReasonRefused(
            version_number=reason_term[1],
            message=reason_term[2],
        )

    else:
        raise ValueError(f"Unknown refuse reason tag: {tag}")


def decode_handshake_response(cbor_bytes: bytes) -> HandshakeResponse:
    """Decode a server handshake response (``MsgAcceptVersion`` or ``MsgRefuse``).

    Wire formats:
        - AcceptVersion: ``[1, versionNumber, versionData]``
        - Refuse:        ``[2, reason]``

    Args:
        cbor_bytes: Raw CBOR bytes of the response message.

    Returns:
        Either ``MsgAcceptVersion`` or ``MsgRefuse``.

    Raises:
        ValueError: If the message tag is unrecognised or structure is invalid.
    """
    decoded = legacy_cbor.loads(cbor_bytes)
    # A definite-length array only: Haskell reads the message with decodeListLen,
    # which fails on an indefinite one (0x9f), and IndefiniteArray subclasses list.
    if type(decoded) is not list or len(decoded) < 2:
        raise ValueError(
            f"Expected CBOR list with >= 2 elements, got {type(decoded).__name__}: {decoded!r}"
        )

    tag = decoded[0]

    if tag == _MSG_ACCEPT_VERSION:
        # [1, versionNumber, versionData]
        if len(decoded) != 3:
            raise ValueError(f"MsgAcceptVersion expects list of 3, got {len(decoded)}")
        version_number = decoded[1]
        version_data = _decode_version_data(decoded[2])
        return MsgAcceptVersion(
            version_number=version_number,
            version_data=version_data,
        )

    elif tag == _MSG_REFUSE:
        # [2, reason]
        if len(decoded) != 2:
            raise ValueError(f"MsgRefuse expects list of 2, got {len(decoded)}")
        reason = _decode_refuse_reason(decoded[1])
        return MsgRefuse(reason=reason)

    else:
        raise ValueError(f"Expected MsgAcceptVersion (tag=1) or MsgRefuse (tag=2), got tag={tag}")


# ---------------------------------------------------------------------------
# codecHandshake over the contract types (m7.8.1a)
# ---------------------------------------------------------------------------
#
# A port of ``Ouroboros.Network.Protocol.Handshake.Codec.codecHandshake``
# (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
# Protocol/Handshake/Codec.hs:108-288), generic over the version-number codec
# (a ``CodecCBORTerm (failure, Maybe Int) vNumber``, here any object with
# ``encode_term``/``decode_term`` whose failure is a ``(message, raw tag)``
# tuple). Version parameters are cborg terms
# (:class:`vibe.cardano.binary.term.Term`). The N2C instantiation is
# ``nodeToClientHandshakeCodec = codecHandshake nodeToClientVersionCodec``
# (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs).
#
# The pre-M7 helpers above (``build_n2c_version_table``,
# ``encode_n2c_accept_version``, ``_decode_n2c_version_data``) still serve the
# running N2C server; the cut-over (m7.8.1 part b) deletes them.


def _show_version_failure(failure: object) -> str:
    """Haskell ``show`` of a version codec failure ``(Text, Maybe Int)``.

    Only used in decoder failure messages (``fail``), never on the wire.
    """
    from vibe.cardano.binary.term_show import show_string

    if isinstance(failure, tuple) and len(failure) == 2 and isinstance(failure[0], str):
        msg, tag = failure
        if tag is None:
            shown = "Nothing"
        else:
            shown = f"Just ({tag})" if tag < 0 else f"Just {tag}"
        return f"({show_string(msg)},{shown})"
    return repr(failure)


def _is_failure(value: object) -> bool:
    """A version codec ``Left``: the ``(message, raw tag)`` tuple."""
    return isinstance(value, tuple)


def _write_versions(e: Encoder, codec: object, vs: object) -> None:
    """``encodeVersions``: a definite map in ascending key order (Codec.hs:197-207)."""
    items = sorted(vs.items())  # type: ignore[attr-defined]
    e.encode_map_len(len(items))
    for number, params in items:
        encode_term(e, codec.encode_term(number))  # type: ignore[attr-defined]
        encode_term(e, params)


def _write_refuse_reason(e: Encoder, codec: object, reason: api.RefuseReason) -> None:
    """``encodeRefuseReason`` (Codec.hs:244-261); unknown tags are not written."""
    if isinstance(reason, api.VersionMismatch):
        e.encode_list_len(2)
        e.encode_word(0)
        e.encode_list_len(len(reason.versions))
        for number in reason.versions:
            encode_term(e, codec.encode_term(number))  # type: ignore[attr-defined]
    elif isinstance(reason, api.HandshakeDecodeError):
        e.encode_list_len(3)
        e.encode_word(1)
        encode_term(e, codec.encode_term(reason.version_number))  # type: ignore[attr-defined]
        e.encode_string(reason.message)
    elif isinstance(reason, api.Refused):
        e.encode_list_len(3)
        e.encode_word(2)
        encode_term(e, codec.encode_term(reason.version_number))  # type: ignore[attr-defined]
        e.encode_string(reason.message)
    else:
        raise TypeError(f"not a RefuseReason: {reason!r}")


def encode_handshake_message(version_number_codec: object, msg: api.HandshakeMessage) -> bytes:
    """``encodeMsg`` of ``codecHandshake`` (Codec.hs:119-150).

    * ``MsgProposeVersions`` / ``MsgReplyVersions``: ``[0, versionTable]``;
    * ``MsgAcceptVersion``: ``[1, versionNumber, versionParams]``;
    * ``MsgRefuse``: ``[2, refuseReason]``;
    * ``MsgQueryReply``: ``[3, versionTable]``.
    """
    e = Encoder(MIN_VERSION)
    if isinstance(msg, (api.MsgProposeVersions, api.MsgReplyVersions)):
        e.encode_list_len(2)
        e.encode_word(0)
        _write_versions(e, version_number_codec, msg.versions)
    elif isinstance(msg, api.MsgAcceptVersion):
        e.encode_list_len(3)
        e.encode_word(1)
        encode_term(e, version_number_codec.encode_term(msg.version_number))  # type: ignore[attr-defined]
        encode_term(e, msg.version_params)
    elif isinstance(msg, api.MsgRefuse):
        e.encode_list_len(2)
        e.encode_word(2)
        _write_refuse_reason(e, version_number_codec, msg.reason)
    elif isinstance(msg, api.MsgQueryReply):
        e.encode_list_len(2)
        e.encode_word(3)
        _write_versions(e, version_number_codec, msg.versions)
    else:
        raise TypeError(f"not a handshake message: {msg!r}")
    return e.result()


def _read_versions(r: CborReader, codec: object, size: int) -> dict:
    """``decodeVersions`` (Codec.hs:210-241).

    Reads ``size`` key/value terms. A key the version codec cannot decode is
    dropped (with its value); the others must be strictly ascending, or the
    decoder fails with ``codecHandshake.Propose: unordered version``.
    """
    out: dict = {}
    prev = None
    for _ in range(size):
        key_term = decode_term(r)
        params = decode_term(r)
        number = codec.decode_term(key_term)  # type: ignore[attr-defined]
        if _is_failure(number):
            continue
        # next > prev with Maybe's order: Nothing is below every Just.
        if prev is not None and not number > prev:
            r.fail("codecHandshake.Propose: unordered version")
        prev = number
        out[number] = params
    return out


def _read_refuse_reason(r: CborReader, codec: object) -> api.RefuseReason:
    """``decodeRefuseReason`` (Codec.hs:264-288). The outer list length is not checked."""
    r.decode_list_len()
    tag = r.decode_word()
    if tag == 0:
        n = r.decode_list_len()
        numbers = []
        unknown = []
        for _ in range(n):
            v = codec.decode_term(decode_term(r))  # type: ignore[attr-defined]
            if _is_failure(v):
                if v[1] is not None:
                    unknown.append(v[1])
            else:
                numbers.append(v)
        return api.VersionMismatch(tuple(numbers), tuple(unknown))
    if tag in (1, 2):
        v = codec.decode_term(decode_term(r))  # type: ignore[attr-defined]
        if _is_failure(v):
            what = "decode HandshakeDecodeError: unknow version: "
            if tag == 2:
                what = "decode Refused: unknonwn version: "
            r.fail(what + _show_version_failure(v))
        text = r.decode_string()
        return api.HandshakeDecodeError(v, text) if tag == 1 else api.Refused(v, text)
    r.fail(f"decode RefuseReason: unknown tag {tag}")


_SING = {api.HandshakeState.StPropose: "SingPropose", api.HandshakeState.StConfirm: "SingConfirm"}


def decode_handshake_message(
    version_number_codec: object, state: api.HandshakeState, data: bytes
) -> tuple[api.HandshakeMessage, int]:
    """``decodeMsg`` of ``codecHandshake`` in ``state`` (Codec.hs:152-192).

    Returns the message and the number of bytes it took; whatever follows is
    left to the caller (the driver keeps it as trailing input). A failure
    raises ``DecoderErrorDeserialiseFailure`` labelled ``codecHandshake``.

    * ``StPropose``: only ``[0, versionTable]`` (``MsgProposeVersions``);
    * ``StConfirm``: ``[0, versionTable]`` (``MsgReplyVersions``),
      ``[1, v, params]`` (``MsgAcceptVersion``; a version the codec cannot
      decode fails), ``[2, reason]`` (``MsgRefuse``) and ``[3, versionTable]``
      (``MsgQueryReply``);
    * any other ``(key, length)``: ``codecHandshake (Sing..) unexpected key (k, n)``.

    The message is a definite list and the version table a definite map
    (``decodeListLen``/``decodeMapLen``); the key may use any integer width
    (``decodeWord``).
    """
    if state is api.HandshakeState.StDone:
        raise ValueError("decodeMsg: StDone is not an active state (notActiveState)")
    r = CborReader(data)
    try:
        n = r.decode_list_len()
        key = r.decode_word()
        msg: api.HandshakeMessage
        if state is api.HandshakeState.StPropose and (key, n) == (0, 2):
            msg = api.MsgProposeVersions(
                _read_versions(r, version_number_codec, r.decode_map_len())
            )
        elif state is api.HandshakeState.StConfirm and (key, n) == (0, 2):
            msg = api.MsgReplyVersions(_read_versions(r, version_number_codec, r.decode_map_len()))
        elif state is api.HandshakeState.StConfirm and (key, n) == (1, 3):
            v = version_number_codec.decode_term(decode_term(r))  # type: ignore[attr-defined]
            if _is_failure(v):
                r.fail(
                    "codecHandshake.MsgAcceptVersion: not recognized version: "
                    + _show_version_failure(v)
                )
            msg = api.MsgAcceptVersion(v, decode_term(r))
        elif state is api.HandshakeState.StConfirm and (key, n) == (2, 2):
            msg = api.MsgRefuse(_read_refuse_reason(r, version_number_codec))
        elif state is api.HandshakeState.StConfirm and (key, n) == (3, 2):
            msg = api.MsgQueryReply(_read_versions(r, version_number_codec, r.decode_map_len()))
        else:
            r.fail(f"codecHandshake ({_SING[state]}) unexpected key ({key}, {n})")
    except DecoderErrorDeserialiseFailure as e:
        raise DecoderErrorDeserialiseFailure("codecHandshake", e.offset, e.message) from e
    return msg, r.offset()
