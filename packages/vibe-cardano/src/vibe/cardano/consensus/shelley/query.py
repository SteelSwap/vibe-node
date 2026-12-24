"""The Shelley-based ``BlockQuery`` and its node-to-client codec (part a: no ledger-typed arguments).

Haskell, ``S`` =
vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Query.hs
at ouroboros-consensus 88ae3dbc (cardano-node 11.2.4):

* ``data instance BlockQuery (ShelleyBlock proto era) fp result`` (S:123-330),
  one frozen dataclass per constructor, with the footprint index reified as
  the class attribute ``footprint`` (``EraBlockQuery``);
* ``encodeShelleyQuery`` (S:721-808) and ``decodeShelleyQuery`` (S:810-889);
* ``blockQueryIsSupportedOnVersion`` (S:476-513);
* the N2C instance ``SerialiseNodeToClient (ShelleyBlock proto era)
  (SomeBlockQuery ...)`` with ``ShelleyEncoderUnsupportedQuery``
  (Shelley/Node/Serialisation.hs:238-246, 407-417).

Part a (m7.8.6a) has the constructors without a ledger-typed argument (tags 0,
1, 3, 7, 8, 9 ``GetCBOR``, 11-14, 16, 18, 23, 24, 29, 32, 33, 34
``GetLedgerPeerSnapshot``, 37, 38). The decoder already takes Haskell's branch
for every ``(len, tag)`` of S:838-889, including the ``requireCG`` gate of the
Conway-only queries, and fails with Haskell's exact text for the rest; the
tags whose argument needs a ledger decoder that does not exist yet (2, 6, 10,
15, 17, 19, 20, 22, 36 need M7.1.4's ``Addr``/``Credential``/``TxIn``/
``KeyHash``; 25-28, 30, 31, 35, 39 need M7.1.9's ``DRep``/``GovActionId``/
``MemberStatus``) raise ``NotImplementedError`` naming part b once they are
past the gate, before the argument is read.

The era is the ``CardanoEras`` position (Shelley = 1 ... Conway = 6). Only
``requireCG`` depends on it: ``getConwayEraGovDict`` is ``Just`` for Conway
and Dijkstra and ``Nothing`` before (Shelley/Eras.hs:176-225).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import ClassVar

from vibe.cardano.binary.decoding import MIN_VERSION, Decoder
from vibe.cardano.binary.encoder import Encoder
from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.ledger.query import QueryFootprint
from vibe.cardano.consensus.shelley.network_protocol_version import ShelleyNodeToClientVersion

__all__ = [
    "DebugChainDepState",
    "DebugEpochState",
    "DebugNewEpochState",
    "GetAccountState",
    "GetCBOR",
    "GetConstitution",
    "GetCurrentPParams",
    "GetEpochNo",
    "GetFuturePParams",
    "GetGenesisConfig",
    "GetGovState",
    "GetLedgerPeerSnapshot",
    "GetLedgerTip",
    "GetMaxMajorProtocolVersion",
    "GetRatifyState",
    "GetRewardInfoPools",
    "GetRewardProvenance",
    "GetStakeDistribution2",
    "GetStakePools",
    "GetUTxOWhole",
    "LedgerPeersKind",
    "ShelleyBlockQuery",
    "ShelleyEncoderUnsupportedQuery",
    "block_query_is_supported_on_version",
    "decode_shelley_query",
    "encode_shelley_query",
    "encode_shelley_query_node_to_client",
    "encode_shelley_query_node_to_client_into",
]


class LedgerPeersKind(enum.Enum):
    """Which ledger peers a ``GetLedgerPeerSnapshot`` asks for.

    Haskell: ``type data LedgerPeersKind = AllLedgerPeers | BigLedgerPeers``
    and its singletons ``SingAllLedgerPeers``/``SingBigLedgerPeers``
    (vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/PeerSelection/LedgerPeers/Type.hs:84-91).
    The wire tag (0, 1) is the codec's (S:795-799, 878-883), not this value's.
    """

    AllLedgerPeers = "all"
    BigLedgerPeers = "big"


# ---------------------------------------------------------------------------
# Constructors (S:123-330), in Haskell's order
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GetLedgerTip:
    """Result ``Point (ShelleyBlock proto era)``. Haskell: ``GetLedgerTip`` (S:124)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetEpochNo:
    """Result ``EpochNo``. Haskell: ``GetEpochNo`` (S:125)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetCurrentPParams:
    """Result ``PParams era``. Haskell: ``GetCurrentPParams`` (S:131-132)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetUTxOWhole:
    """Result the whole ``UTxO era`` (debug only). Haskell: ``GetUTxOWhole`` (S:141-144)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFTraverseTables


@dataclass(frozen=True, slots=True)
class DebugEpochState:
    """Result ``EpochState era``. Haskell: ``DebugEpochState`` (S:145-148)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetCBOR:
    """Wrap ``query``'s result in CBOR-in-CBOR; result ``Serialised result``.

    The footprint is the wrapped query's (``BlockQuery blk fp result ->
    BlockQuery blk fp (Serialised result)``). Haskell: ``GetCBOR`` (S:149-164).
    """

    query: ShelleyBlockQuery

    @property
    def footprint(self) -> QueryFootprint:
        """The wrapped query's footprint."""
        return self.query.footprint


@dataclass(frozen=True, slots=True)
class GetGenesisConfig:
    """Result ``CompactGenesis``. Haskell: ``GetGenesisConfig`` (S:171-172)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class DebugNewEpochState:
    """Result ``NewEpochState era``. Haskell: ``DebugNewEpochState`` (S:173-176)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class DebugChainDepState:
    """Result ``ChainDepState proto``. Haskell: ``DebugChainDepState`` (S:177-180)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetRewardProvenance:
    """Result ``RewardProvenance``. Haskell: ``GetRewardProvenance`` (S:181-182)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetStakePools:
    """Result ``Set (KeyHash StakePool)``. Haskell: ``GetStakePools`` (S:188-192)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetRewardInfoPools:
    """Result ``(RewardParams, Map (KeyHash StakePool) RewardInfoPool)``.

    Haskell: ``GetRewardInfoPools`` (S:199-207).
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetConstitution:
    """Result ``Constitution era``; Conway only. Haskell: ``GetConstitution`` (S:227-230)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetGovState:
    """Result ``GovState era``; every era (not gated). Haskell: ``GetGovState`` (S:231-234)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetAccountState:
    """Result ``ChainAccountState``. Haskell: ``GetAccountState`` (S:279-280)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetRatifyState:
    """Result ``RatifyState era``; Conway only. Haskell: ``GetRatifyState`` (S:295-297)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetFuturePParams:
    """Result ``Maybe (PParams era)``. Haskell: ``GetFuturePParams`` (S:298-299).

    The constructor has no ``ConwayEraGov`` constraint, but the decoder gates
    it with ``requireCG`` (S:874), so it only decodes from Conway on.
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetLedgerPeerSnapshot:
    """Result ``LedgerPeerSnapshot kind``. Haskell: ``GetLedgerPeerSnapshot`` (S:300-304)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    kind: LedgerPeersKind


@dataclass(frozen=True, slots=True)
class GetStakeDistribution2:
    """Result ``PoolDistr`` (total, not active, stake). Haskell: ``GetStakeDistribution2`` (S:315-322)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


@dataclass(frozen=True, slots=True)
class GetMaxMajorProtocolVersion:
    """Result ``MaxMajorProtVer``. Haskell: ``GetMaxMajorProtocolVersion`` (S:323-324)."""

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables


type ShelleyBlockQuery = (
    GetLedgerTip
    | GetEpochNo
    | GetCurrentPParams
    | GetUTxOWhole
    | DebugEpochState
    | GetCBOR
    | GetGenesisConfig
    | DebugNewEpochState
    | DebugChainDepState
    | GetRewardProvenance
    | GetStakePools
    | GetRewardInfoPools
    | GetConstitution
    | GetGovState
    | GetAccountState
    | GetRatifyState
    | GetFuturePParams
    | GetLedgerPeerSnapshot
    | GetStakeDistribution2
    | GetMaxMajorProtocolVersion
)
"""The part-a constructors of ``BlockQuery (ShelleyBlock proto era)`` (S:123-330)."""


_NULLARY_TAGS: dict[type, int] = {
    GetLedgerTip: 0,
    GetEpochNo: 1,
    GetCurrentPParams: 3,
    GetUTxOWhole: 7,
    DebugEpochState: 8,
    GetGenesisConfig: 11,
    DebugNewEpochState: 12,
    DebugChainDepState: 13,
    GetRewardProvenance: 14,
    GetStakePools: 16,
    GetRewardInfoPools: 18,
    GetConstitution: 23,
    GetGovState: 24,
    GetAccountState: 29,
    GetRatifyState: 32,
    GetFuturePParams: 33,
    GetStakeDistribution2: 37,
    GetMaxMajorProtocolVersion: 38,
}
"""``encodeListLen 1 <> encodeWord8 tag`` of each argument-free constructor (S:725-808)."""

_NULLARY_BY_TAG: dict[int, type] = {tag: cls for cls, tag in _NULLARY_TAGS.items()}

_CONWAY_GOV_NULLARY = frozenset({23, 32, 33})
"""Argument-free tags the decoder wraps in ``requireCG`` (S:859, 873, 874)."""

_PEER_KIND_TAGS = {LedgerPeersKind.AllLedgerPeers: 0, LedgerPeersKind.BigLedgerPeers: 1}
"""``peerKindTag`` (S:795-799)."""

_WITH_ARGUMENT: dict[tuple[int, int], tuple[str, bool, str]] = {
    (2, 2): ("GetNonMyopicMemberRewards", False, "M7.1.4 Credential"),
    (2, 6): ("GetUTxOByAddress", False, "M7.1.4 Addr"),
    (2, 10): ("GetFilteredDelegationsAndRewardAccounts", False, "M7.1.4 Credential"),
    (2, 15): ("GetUTxOByTxIn", False, "M7.1.4 TxIn"),
    (2, 17): ("GetStakePoolParams", False, "M7.1.4 KeyHash"),
    (2, 19): ("GetPoolState", False, "M7.1.4 KeyHash"),
    (2, 20): ("GetStakeSnapshots", False, "M7.1.4 KeyHash"),
    (2, 22): ("GetStakeDelegDeposits", False, "M7.1.4 Credential"),
    (2, 25): ("GetDRepState", True, "M7.1.9 DRep credential"),
    (2, 26): ("GetDRepStakeDistr", True, "M7.1.9 DRep"),
    (4, 27): ("GetCommitteeMembersState", True, "M7.1.9 MemberStatus"),
    (2, 28): ("GetFilteredVoteDelegatees", True, "M7.1.4 Credential"),
    (2, 30): ("GetSPOStakeDistr", True, "M7.1.4 KeyHash"),
    (2, 31): ("GetProposals", True, "M7.1.9 GovActionId"),
    (2, 35): ("QueryStakePoolDefaultVote", True, "M7.1.4 KeyHash"),
    (2, 36): ("GetPoolDistr2", False, "M7.1.4 KeyHash"),
    (2, 39): ("GetDRepDelegations", True, "M7.1.9 DRep"),
}
"""The ``(len, tag)`` cases with a ledger-typed argument (part b): constructor,
whether ``requireCG`` gates it (S:838-888), and the decoder it waits for."""


# ---------------------------------------------------------------------------
# Codec (S:721-889)
# ---------------------------------------------------------------------------


def encode_shelley_query(e: Encoder, query: ShelleyBlockQuery) -> None:
    """Write ``query``. Haskell: ``encodeShelleyQuery`` (S:721-808).

    Argument-free constructors are ``[tag]``; ``GetCBOR q`` is ``[9, q]``;
    ``GetLedgerPeerSnapshot k`` is ``[34, 0 | 1]``.
    """
    match query:
        case GetCBOR(inner):
            e.encode_list_len(2)
            e.encode_word8(9)
            encode_shelley_query(e, inner)
        case GetLedgerPeerSnapshot(kind):
            e.encode_list_len(2)
            e.encode_word8(34)
            e.encode_word8(_PEER_KIND_TAGS[kind])
        case _:
            tag = _NULLARY_TAGS.get(type(query))
            if tag is None:
                raise TypeError(f"not a Shelley BlockQuery: {query!r}")
            e.encode_list_len(1)
            e.encode_word8(tag)


def _has_conway_era_gov(era: CardanoEra) -> bool:
    """``getConwayEraGovDict`` is ``Just`` from Conway on (Shelley/Eras.hs:176-225)."""
    return era >= CardanoEra.CONWAY


def decode_shelley_query(d: Decoder, era: CardanoEra) -> ShelleyBlockQuery:
    """Read a query of the Shelley-based ``era``. Haskell: ``decodeShelleyQuery`` (S:810-889).

    ``decodeListLen`` then ``decodeWord8``, then a case on ``(len, tag)``:

    * an argument-free case returns its constructor (``requireCG`` first for
      23, 32 and 33);
    * ``(2, 9)`` decodes the wrapped query recursively (``GetCBOR``);
    * ``(1, 34)`` fails, telling the client to send a peer kind; ``(2, 34)``
      reads a ``Word8`` peer kind, 0 or 1, else fails ``invalid peer kind``;
    * a case with a ledger-typed argument is part b: past ``requireCG`` it
      raises ``NotImplementedError``;
    * anything else fails ``invalid``.

    Every failure is ``fail`` with Haskell's text, ``"decodeShelleyQuery: <msg>
    (len, tag) = (<len>, <tag>)"`` (``failmsg``, S:819-828).
    """
    length = d.decode_list_len()
    tag = d.decode_word8()

    def failmsg(msg: str) -> None:
        d.fail(f"decodeShelleyQuery: {msg} (len, tag) = ({length}, {tag})")

    def require_cg() -> None:
        # requireCG (S:830-836)
        if not _has_conway_era_gov(era):
            failmsg("that query is not supported before Conway,")

    if length == 1 and tag in _NULLARY_BY_TAG:
        if tag in _CONWAY_GOV_NULLARY:
            require_cg()
        return _NULLARY_BY_TAG[tag]()
    if (length, tag) == (2, 9):
        return GetCBOR(decode_shelley_query(d, era))
    if (length, tag) == (1, 34):
        failmsg(
            "GetLedgerPeerSnapshot takes a peer kind: send [34, 0] for all peers "
            "or [34, 1] for big peers,"
        )
    if (length, tag) == (2, 34):
        peer_kind = d.decode_word8()
        match peer_kind:
            case 0:
                return GetLedgerPeerSnapshot(LedgerPeersKind.AllLedgerPeers)
            case 1:
                return GetLedgerPeerSnapshot(LedgerPeersKind.BigLedgerPeers)
        failmsg(f"invalid peer kind {peer_kind}")
    if (case := _WITH_ARGUMENT.get((length, tag))) is not None:
        name, gated, needs = case
        if gated:
            require_cg()
        raise NotImplementedError(
            f"m7.8.6b: decodeShelleyQuery {name} ({length}, {tag}) needs the {needs} decoder"
        )
    failmsg("invalid")
    raise AssertionError("unreachable")  # failmsg always raises


def block_query_is_supported_on_version(
    query: ShelleyBlockQuery, version: ShelleyNodeToClientVersion
) -> bool:
    """Haskell: ``blockQueryIsSupportedOnVersion`` of the Shelley block (S:476-513).

    Every constructor is ``const True`` at ``ShelleyNodeToClientVersion15``;
    ``GetCBOR q`` asks ``q``.
    """
    match query:
        case GetCBOR(inner):
            return block_query_is_supported_on_version(inner, version)
    return True


class ShelleyEncoderUnsupportedQuery(Exception):
    """A query the ``ShelleyNodeToClientVersion`` does not support was encoded.

    Haskell: ``ShelleyEncoderException.ShelleyEncoderUnsupportedQuery``
    (Shelley/Node/Serialisation.hs:238-246).
    """

    def __init__(self, query: ShelleyBlockQuery, version: ShelleyNodeToClientVersion) -> None:
        """Record the query and the version it was checked against."""
        super().__init__(query, version)
        self.query = query
        self.version = version


def encode_shelley_query_node_to_client_into(
    e: Encoder, query: ShelleyBlockQuery, version: ShelleyNodeToClientVersion
) -> None:
    """``encodeNodeToClient`` of a Shelley ``SomeBlockQuery`` (Shelley/Node/Serialisation.hs:407-416).

    ``encodeShelleyQuery`` when ``blockQueryIsSupportedOnVersion``, else
    :class:`ShelleyEncoderUnsupportedQuery`.
    """
    if not block_query_is_supported_on_version(query, version):
        raise ShelleyEncoderUnsupportedQuery(query, version)
    encode_shelley_query(e, query)


def encode_shelley_query_node_to_client(
    query: ShelleyBlockQuery, version: ShelleyNodeToClientVersion
) -> bytes:
    """The bytes of :func:`encode_shelley_query_node_to_client_into`."""
    e = Encoder(MIN_VERSION)
    encode_shelley_query_node_to_client_into(e, query, version)
    return e.result()
