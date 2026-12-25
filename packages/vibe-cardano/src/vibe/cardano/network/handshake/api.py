"""Handshake mini-protocol contract: version tables, negotiation and refusal.

Mirrors the Haskell Handshake API at the cardano-node 11.2.4 pins
(ouroboros-network 2.1.1.0). Paths below are relative to
``vendor/ouroboros-network/ouroboros-network/``:

* ``framework/lib/Ouroboros/Network/Protocol/Handshake/Type.hs`` —
  protocol states, messages, ``RefuseReason``, ``HandshakeProtocolError``,
  ``HandshakeResult``;
* ``framework/lib/Ouroboros/Network/Protocol/Handshake/Version.hs`` —
  ``Versions``, ``Version``, ``simpleSingletonVersions``,
  ``updateVersionData``, ``combineVersions``;
* ``framework/lib/Ouroboros/Network/Protocol/Handshake/Client.hs`` —
  ``acceptOrRefuse``, ``encodeVersions``, ``decodeQueryResult`` (shared by
  the client and ``Handshake.Server.handshakeServerPeer``);
* ``framework/lib/Ouroboros/Network/Protocol/Handshake/Codec.hs`` and
  ``api/lib/Ouroboros/Network/Protocol/Limits.hs`` — byte and time limits;
* ``api/lib/Ouroboros/Network/Handshake/{Acceptable,Queryable}.hs`` and
  ``api/lib/Ouroboros/Network/Handshake.hs`` — ``Accept``, ``Acceptable``,
  ``Queryable``, ``HandshakeCallbacks``;
* ``api/lib/Ouroboros/Network/CodecCBORTerm.hs`` — ``CodecCBORTerm`` and
  ``VersionDataCodec``.

The handshake is generic over the version number (``vNumber``) and the
version data (``vData``). Node-to-client instantiates them with
:mod:`vibe.cardano.network.node_to_client.version`; node-to-node with the N2N
version module (m7.7.4).

Haskell's ``Version.hs`` also defines a ``VersionMismatch`` GADT
(``NoCommonVersion`` / ``InconsistentVersion``, Version.hs:92-94). Nothing in
ouroboros-network or ouroboros-consensus 11.2.4 uses it, so it is not mirrored
here; ``VersionMismatch`` below is the ``RefuseReason`` constructor.

The CBOR codec (``codecHandshake``, ``encodeRefuseReason``) and the server
peer are implementations, owned by m7.8.1 (N2C) and m7.7.4 (N2N). They live
next to this module in :mod:`vibe.cardano.network.handshake`, never here.

Wire values: a ``CBORTerm`` is a decoded CBOR data item (``Codec.CBOR.Term``)
as produced by the project's CBOR decoder. A Haskell ``Either Text a`` result
is returned as ``a | str`` (the ``str`` is the ``Left``); version data is never
a ``str``.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Generic, Protocol, Self, TypeVar, runtime_checkable

__haskell_api__ = "Ouroboros.Network.Protocol.Handshake"

VNumber = TypeVar("VNumber")
VData = TypeVar("VData")
R = TypeVar("R")
A = TypeVar("A")
Fail = TypeVar("Fail")
X = TypeVar("X")

type CBORTerm = object
"""A decoded CBOR data item (Haskell ``Codec.CBOR.Term.Term``)."""

# ---------------------------------------------------------------------------
# Limits (Codec.hs:54-88, Limits.hs:111-112)
# ---------------------------------------------------------------------------

MAX_TRANSMISSION_UNIT: int = 4 * 1440
"""Byte limit of every handshake message, in both ``StPropose`` and ``StConfirm``.

Haskell: ``Ouroboros.Network.Protocol.Handshake.Codec.maxTransmissionUnit`` and
``byteLimitsHandshake``
(vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
Protocol/Handshake/Codec.hs:54-68).
"""

SHORT_WAIT_S: float = 10.0
"""Time limit of ``StPropose`` and ``StConfirm`` (``timeLimitsHandshake``).

Haskell: ``Ouroboros.Network.Protocol.Limits.shortWait``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Protocol/
Limits.hs:111-112), used by ``timeLimitsHandshake``
(.../Protocol/Handshake/Codec.hs:80-88).
"""


# ---------------------------------------------------------------------------
# Protocol states (Type.hs:43-46, 129-131)
# ---------------------------------------------------------------------------


class HandshakeState(enum.Enum):
    """States of the handshake protocol, with the agency each one gives.

    Haskell: ``Ouroboros.Network.Protocol.Handshake.Type.Handshake`` and its
    ``StateAgency`` instance
    (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
    Protocol/Handshake/Type.hs:43-46, 129-131).
    """

    StPropose = "client"
    StConfirm = "server"
    StDone = "nobody"

    @property
    def agency(self) -> str:
        """``"client"``, ``"server"`` or ``"nobody"`` (``StateAgency``)."""
        return self.value


# ---------------------------------------------------------------------------
# Refuse reasons (Type.hs:68-81)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VersionMismatch(Generic[VNumber]):
    """No proposed version is known to the server.

    ``versions`` are the versions the server knows; ``unknown_tags`` are raw
    tags the receiving side could not decode as a version number (the encoder
    drops them; Codec.hs:247-251, 271-277).

    Haskell: ``RefuseReason.VersionMismatch [vNumber] [Int]``
    (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
    Protocol/Handshake/Type.hs:68-73).
    """

    versions: tuple[VNumber, ...]
    unknown_tags: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class HandshakeDecodeError(Generic[VNumber]):
    """The server failed to decode the version data of ``version_number``.

    Haskell: ``RefuseReason.HandshakeDecodeError vNumber Text``
    (.../Protocol/Handshake/Type.hs:75-77).
    """

    version_number: VNumber
    message: str


@dataclass(frozen=True, slots=True)
class Refused(Generic[VNumber]):
    """The server refused to run ``version_number`` with the proposed data.

    Haskell: ``RefuseReason.Refused vNumber Text``
    (.../Protocol/Handshake/Type.hs:79-81).
    """

    version_number: VNumber
    message: str


type RefuseReason = VersionMismatch | HandshakeDecodeError | Refused
"""Haskell ``RefuseReason vNumber`` (.../Protocol/Handshake/Type.hs:68-81)."""


# ---------------------------------------------------------------------------
# Messages (Type.hs:89-127)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MsgProposeVersions(Generic[VNumber]):
    """Client → server: the version table, ``StPropose → StConfirm``.

    ``versions`` maps each version number to its encoded version data; it is
    sent in ascending key order (the CDDL ``versionTable``).

    Haskell: ``MsgProposeVersions :: Map vNumber vParams``
    (.../Protocol/Handshake/Type.hs:91-96).
    """

    versions: Mapping[VNumber, CBORTerm]


@dataclass(frozen=True)
class MsgReplyVersions(Generic[VNumber]):
    """A ``MsgProposeVersions`` received in ``StConfirm`` (simultaneous open).

    Never sent explicitly. Haskell: ``MsgReplyVersions``
    (.../Protocol/Handshake/Type.hs:98-105).
    """

    versions: Mapping[VNumber, CBORTerm]


@dataclass(frozen=True)
class MsgQueryReply(Generic[VNumber]):
    """Server → client: the server's full version table, sent instead of
    ``MsgAcceptVersion`` when the agreed version data has ``query`` set. The
    connection then terminates.

    Haskell: ``MsgQueryReply`` (.../Protocol/Handshake/Type.hs:107-113),
    sent by ``handshakeServerPeer`` (.../Protocol/Handshake/Server.hs:38-40).
    """

    versions: Mapping[VNumber, CBORTerm]


@dataclass(frozen=True)
class MsgAcceptVersion(Generic[VNumber]):
    """Server → client: the chosen version and its (possibly modified) data.

    Haskell: ``MsgAcceptVersion :: vNumber -> vParams``
    (.../Protocol/Handshake/Type.hs:115-121).
    """

    version_number: VNumber
    version_params: CBORTerm


@dataclass(frozen=True)
class MsgRefuse(Generic[VNumber]):
    """Server → client: refuse every proposed version.

    Haskell: ``MsgRefuse :: RefuseReason vNumber``
    (.../Protocol/Handshake/Type.hs:123-127).
    """

    reason: RefuseReason


type HandshakeMessage = (
    MsgProposeVersions | MsgReplyVersions | MsgQueryReply | MsgAcceptVersion | MsgRefuse
)
"""Haskell ``Message (Handshake vNumber vParams)`` (.../Handshake/Type.hs:89-127)."""


# ---------------------------------------------------------------------------
# Errors and results (Type.hs:160-171)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HandshakeError(Generic[VNumber]):
    """The handshake was refused (by either side).

    Haskell: ``HandshakeProtocolError.HandshakeError (RefuseReason vNumber)``
    (.../Protocol/Handshake/Type.hs:160-161).
    """

    reason: RefuseReason


@dataclass(frozen=True, slots=True)
class NotRecognisedVersion(Generic[VNumber]):
    """The server accepted a version the client never proposed.

    Haskell: ``HandshakeProtocolError.NotRecognisedVersion vNumber``
    (.../Protocol/Handshake/Type.hs:162).
    """

    version_number: VNumber


@dataclass(frozen=True, slots=True)
class InvalidServerSelection(Generic[VNumber]):
    """The client cannot accept the version data the server chose.

    Haskell: ``HandshakeProtocolError.InvalidServerSelection vNumber Text``
    (.../Protocol/Handshake/Type.hs:163).
    """

    version_number: VNumber
    message: str


@dataclass(frozen=True, slots=True)
class QueryNotSupported:
    """Haskell: ``HandshakeProtocolError.QueryNotSupported``
    (.../Protocol/Handshake/Type.hs:164).
    """


type HandshakeProtocolError = (
    HandshakeError | NotRecognisedVersion | InvalidServerSelection | QueryNotSupported
)
"""Haskell ``HandshakeProtocolError vNumber`` (.../Protocol/Handshake/Type.hs:160-165)."""


@dataclass(frozen=True, slots=True)
class HandshakeNegotiationResult(Generic[R, VNumber, VData]):
    """A version was agreed: the application, the version and the agreed data.

    Haskell: ``HandshakeResult.HandshakeNegotiationResult r vNumber vData``
    (.../Protocol/Handshake/Type.hs:169-170).
    """

    application: R
    version_number: VNumber
    version_data: VData


@dataclass(frozen=True)
class HandshakeQueryResult(Generic[VNumber, VData]):
    """A version query was answered: each version's data, or its decode error.

    Haskell: ``HandshakeResult.HandshakeQueryResult (Map vNumber (Either Text vData))``
    (.../Protocol/Handshake/Type.hs:171).
    """

    versions: Mapping[VNumber, VData | str]


type HandshakeResult = HandshakeNegotiationResult | HandshakeQueryResult
"""Haskell ``HandshakeResult r vNumber vData`` (.../Protocol/Handshake/Type.hs:169-171)."""


# ---------------------------------------------------------------------------
# Accept / Acceptable / Queryable (api/lib/Ouroboros/Network/Handshake/*)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Accept(Generic[VData]):
    """Both sides agree on ``version_data``.

    Haskell: ``Accept versionData`` constructor of ``Accept``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/
    Handshake/Acceptable.hs:11-14). Haskell's ``Accept vData`` type is
    ``Accept[VData] | Refuse`` here.
    """

    version_data: VData


@dataclass(frozen=True, slots=True)
class Refuse:
    """The version data are not acceptable; ``reason`` goes into ``Refused``.

    Haskell: ``Refuse !Text`` constructor of ``Accept``
    (.../api/lib/Ouroboros/Network/Handshake/Acceptable.hs:11-14).
    """

    reason: str


@runtime_checkable
class Acceptable(Protocol):
    """Version data that can be negotiated.

    Haskell: class ``Acceptable versionData``
    (.../api/lib/Ouroboros/Network/Handshake/Acceptable.hs:17-20).
    """

    def acceptable_version(self, remote: Self) -> Accept[Self] | Refuse:
        """``acceptableVersion local remote`` with ``self`` as ``local``.

        Must be symmetric so that both sides agree on the same data.
        """
        ...


@runtime_checkable
class Queryable(Protocol):
    """Version data that can ask for a version query.

    Haskell: class ``Queryable versionData``
    (.../api/lib/Ouroboros/Network/Handshake/Queryable.hs:3-5).
    """

    def query_version(self) -> bool:
        """``queryVersion``: whether the data ask for a version query."""
        ...


@dataclass(frozen=True, slots=True)
class HandshakeCallbacks(Generic[VData]):
    """The two callbacks a handshake needs.

    Haskell: ``Ouroboros.Network.Handshake.HandshakeCallbacks``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/
    Handshake.hs:8-11).
    """

    accept_cb: Callable[[VData, VData], Accept[VData] | Refuse]
    query_cb: Callable[[VData], bool]


# ---------------------------------------------------------------------------
# CBOR term codecs (api/lib/Ouroboros/Network/CodecCBORTerm.hs)
# ---------------------------------------------------------------------------


class CodecCBORTerm(Protocol[Fail, A]):
    """A pure codec to and from a CBOR term (used for version numbers).

    Haskell: ``Ouroboros.Network.CodecCBORTerm.CodecCBORTerm fail a``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/
    CodecCBORTerm.hs:20-23). ``decode_term`` returns the ``fail`` value for
    Haskell's ``Left``; version-number codecs use ``(message, raw tag)``
    (``(Text, Maybe Int)``), whose raw tag ``VersionMismatch.unknown_tags``
    collects.
    """

    def encode_term(self, value: A) -> CBORTerm:
        """``encodeTerm``."""
        ...

    def decode_term(self, term: CBORTerm) -> A | Fail:
        """``decodeTerm``."""
        ...


class VersionDataCodec(Protocol[VNumber, VData]):
    """A codec for version data that depends on the version number.

    Haskell: ``VersionDataCodec vNumber vData`` =
    ``VersionedCodecCBORTerm Text vNumber vData`` with the pattern fields
    ``encodeData``/``decodeData``
    (.../api/lib/Ouroboros/Network/CodecCBORTerm.hs:29-32, 54-63).
    """

    def encode_data(self, version_number: VNumber, data: VData) -> CBORTerm:
        """``encodeData``."""
        ...

    def decode_data(self, version_number: VNumber, term: CBORTerm) -> VData | str:
        """``decodeData``; a ``str`` is Haskell's ``Left Text``."""
        ...


# ---------------------------------------------------------------------------
# Version tables (framework/.../Handshake/Version.hs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Version(Generic[VData, R]):
    """One supported version: the application to run and the local version data.

    Haskell: ``Ouroboros.Network.Protocol.Handshake.Version.Version``
    (vendor/ouroboros-network/ouroboros-network/framework/lib/Ouroboros/Network/
    Protocol/Handshake/Version.hs:86-89).
    """

    version_application: Callable[[VData], R]
    version_data: VData


@dataclass(frozen=True)
class Versions(Generic[VNumber, VData, R]):
    """The versions the local side supports, keyed by version number.

    Encoded with :func:`encode_versions` it becomes the version table
    (``versionTable`` in the handshake CDDL) of ``MsgProposeVersions`` and
    ``MsgQueryReply``.

    Haskell: ``newtype Versions vNumber vData r = Versions { getVersions :: Map vNumber (Version vData r) }``
    (.../Protocol/Handshake/Version.hs:51-53).
    """

    get_versions: Mapping[VNumber, Version[VData, R]]


type VersionTable[V] = Mapping[V, CBORTerm]
"""An encoded version table, ``Map vNumber vParams`` (CDDL ``versionTable``).

The payload of ``MsgProposeVersions``, ``MsgReplyVersions`` and
``MsgQueryReply`` (.../Protocol/Handshake/Type.hs:94-113).
"""


def simple_singleton_versions(
    version_number: VNumber, version_data: VData, application: Callable[[VData], R]
) -> Versions[VNumber, VData, R]:
    """A table with one version.

    Haskell: ``simpleSingletonVersions``
    (.../Protocol/Handshake/Version.hs:102-113).
    """
    return Versions({version_number: Version(application, version_data)})


def update_version_data(
    fn: Callable[[VData], VData], versions: Versions[VNumber, VData, R]
) -> Versions[VNumber, VData, R]:
    """Apply ``fn`` to the version data of every version in the table.

    The connection manager uses it to set the diffusion mode in the N2N
    version data before the handshake (``Ouroboros.Network.ConnectionHandler``,
    framework/lib/Ouroboros/Network/ConnectionHandler.hs:349, 434).

    Haskell: ``updateVersionData``
    (.../Protocol/Handshake/Version.hs:56-60).
    """
    return Versions(
        {
            number: Version(version.version_application, fn(version.version_data))
            for number, version in versions.get_versions.items()
        }
    )


def fold_map_versions(
    f: Callable[[X], Versions[VNumber, VData, R]], xs: Iterable[X]
) -> Versions[VNumber, VData, R]:
    """Map each ``x`` to a table and union the tables, left-biased.

    ``Versions`` derives its ``Semigroup`` from ``Map``, whose ``<>`` is a
    left-biased union: the first table that has a version number wins.
    ``xs`` must not be empty.

    Haskell: ``foldMapVersions`` (.../Protocol/Handshake/Version.hs:66-78).
    """
    tables = [f(x) for x in xs]
    if not tables:
        raise ValueError("foldMapVersions: precondition violated")
    merged: dict[VNumber, Version[VData, R]] = {}
    for table in tables:
        for number, version in table.get_versions.items():
            merged.setdefault(number, version)
    return Versions(merged)


def combine_versions(
    versions: Iterable[Versions[VNumber, VData, R]],
) -> Versions[VNumber, VData, R]:
    """Left-biased union of non-empty ``versions``.

    Haskell: ``combineVersions = foldMapVersions id``
    (.../Protocol/Handshake/Version.hs:80-83).
    """
    return fold_map_versions(lambda table: table, versions)


def encode_versions(
    encoder: Callable[[VNumber, VData], CBORTerm], versions: Versions[VNumber, VData, R]
) -> Mapping[VNumber, CBORTerm]:
    """Encode the local version table (each version's ``version_data``).

    The result keeps the table's keys in ascending order, the order Haskell's
    ``Map.mapWithKey`` gives and ``codecHandshake`` writes.

    Haskell: ``Ouroboros.Network.Protocol.Handshake.Client.encodeVersions``
    (.../Protocol/Handshake/Client.hs:180-188).
    """
    table = versions.get_versions
    return {number: encoder(number, table[number].version_data) for number in sorted(table)}


def decode_query_result(
    decode_data: Callable[[VNumber, CBORTerm], VData | str],
    version_map: Mapping[VNumber, CBORTerm],
) -> HandshakeQueryResult[VNumber, VData]:
    """Decode a ``MsgQueryReply`` (or a proposal answered by one).

    Every entry is decoded, a failure kept as its ``str`` (``Left Text``).

    Haskell: ``Ouroboros.Network.Protocol.Handshake.Client.decodeQueryResult``
    (.../Protocol/Handshake/Client.hs:175-178).
    """
    return HandshakeQueryResult(
        {number: decode_data(number, version_map[number]) for number in sorted(version_map)}
    )


def accept_or_refuse(
    codec: VersionDataCodec[VNumber, VData],
    accept_version: Callable[[VData, VData], Accept[VData] | Refuse],
    versions: Versions[VNumber, VData, R],
    version_map: Mapping[VNumber, CBORTerm],
) -> RefuseReason | tuple[R, VNumber, VData]:
    """Pick the greatest version both sides know and negotiate its data.

    * no common version → ``VersionMismatch(local version numbers, ())``;
    * the remote data do not decode → ``HandshakeDecodeError(v, err)``;
    * ``accept_version(local, remote)`` refuses → ``Refused(v, err)``;
    * otherwise ``(application(agreed), v, agreed)``.

    The server answers ``MsgQueryReply`` instead of ``MsgAcceptVersion`` when
    the agreed data ask for a query (``handshakeServerPeer``,
    .../Protocol/Handshake/Server.hs:34-48).

    ``VersionMismatch`` lists the local version numbers in ascending order
    (``Map.keys``) and no unknown tags.

    Haskell: ``Ouroboros.Network.Protocol.Handshake.Client.acceptOrRefuse`` and
    ``lookupGreatestCommonKey``
    (.../Protocol/Handshake/Client.hs:191-222).
    """
    local = versions.get_versions
    # lookupGreatestCommonKey l r = Map.lookupMax (Map.intersectionWith (,) l r)
    common = [number for number in version_map if number in local]
    if not common:
        return VersionMismatch(tuple(sorted(local)), ())
    number = max(common)
    version = local[number]
    remote = codec.decode_data(number, version_map[number])
    if isinstance(remote, str):
        return HandshakeDecodeError(number, remote)
    accepted = accept_version(version.version_data, remote)
    if isinstance(accepted, Refuse):
        return Refused(number, accepted.reason)
    return (version.version_application(accepted.version_data), number, accepted.version_data)


__all__ = [
    "MAX_TRANSMISSION_UNIT",
    "SHORT_WAIT_S",
    "Accept",
    "Acceptable",
    "CBORTerm",
    "CodecCBORTerm",
    "HandshakeCallbacks",
    "HandshakeDecodeError",
    "HandshakeError",
    "HandshakeMessage",
    "HandshakeNegotiationResult",
    "HandshakeProtocolError",
    "HandshakeQueryResult",
    "HandshakeResult",
    "HandshakeState",
    "InvalidServerSelection",
    "MsgAcceptVersion",
    "MsgProposeVersions",
    "MsgQueryReply",
    "MsgRefuse",
    "MsgReplyVersions",
    "NotRecognisedVersion",
    "QueryNotSupported",
    "Queryable",
    "Refuse",
    "RefuseReason",
    "Refused",
    "Version",
    "VersionDataCodec",
    "VersionMismatch",
    "VersionTable",
    "Versions",
    "accept_or_refuse",
    "combine_versions",
    "decode_query_result",
    "encode_versions",
    "fold_map_versions",
    "simple_singleton_versions",
    "update_version_data",
]
