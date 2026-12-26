"""LocalStateQuery ``Query`` contract: top-level queries and the hard-fork layer.

Types, the version checks and the top-level codec
(``queryEncodeNodeToClient``/``queryDecodeNodeToClient``, m7.8.6a). The hard
fork query envelope is
``vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client`` and the
Shelley ``BlockQuery`` tags ``vibe.cardano.consensus.shelley.query`` (m7.8.6a;
the tags with ledger-typed arguments are m7.8.6b); answering is m7.8.12 (top
level and hard fork) and m7.8.13 (Shelley results).

Mirrors, at the cardano-node 11.2.4 pins (ouroboros-consensus 5.5.0.0), with
paths relative to
``vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/``:

* ``Ledger/Query.hs`` — ``Query blk result``, ``QueryFootprint``,
  ``BlockSupportsLedgerQuery``, ``answerQuery``, ``queryName``, the version
  checks and ``QueryEncoderException``;
* ``Ledger/Query/Version.hs`` — ``QueryVersion``;
* ``HardFork/Combinator/Ledger/Query.hs`` — ``BlockQuery (HardForkBlock xs)``
  (``QueryIfCurrent``/``QueryAnytime``/``QueryHardFork``), ``QueryAnytime``,
  ``QueryHardFork``, ``HardForkQueryResult``;
* ``HardFork/Combinator/Info.hs`` and ``HardFork/Combinator/AcrossEras.hs`` —
  ``SingleEraInfo``, ``MismatchEraInfo``, ``EraMismatch``.

Haskell indexes each query by its result type. Python cannot, so each
constructor's docstring names its result; :data:`HardForkQueryResult` is the
``Either`` that wraps every ``QueryIfCurrent`` answer.

Era indices are plain ``int`` positions in the Cardano era list (Byron = 0 …
Conway = 6), the ``EraIndex`` of the hard-fork combinator. The era enumeration
itself is m7.3.2's ``CardanoEra``; this module does not redefine it.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import ClassVar, Protocol

from vibe.cardano.network.node_to_client.version import NodeToClientVersion

__haskell_api__ = "Ouroboros.Consensus.Ledger.Query"


# ---------------------------------------------------------------------------
# Footprints and versions
# ---------------------------------------------------------------------------


class QueryFootprint(enum.Enum):
    """What a query needs from the ledger tables.

    Haskell: ``Ouroboros.Consensus.Ledger.Query.QueryFootprint``
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
    Ouroboros/Consensus/Ledger/Query.hs:101-109).
    """

    QFNoTables = "no-tables"
    """Answered from the ledger state alone."""
    QFLookupTables = "lookup-tables"
    """Needs some table entries, without traversing the backing store."""
    QFTraverseTables = "traverse-tables"
    """Traverses the whole backing store."""


class EraBlockQuery(Protocol):
    """An era's own ``BlockQuery`` constructor (``vibe.cardano.consensus.shelley.query``).

    In Haskell the footprint is a type index of ``BlockQuery blk footprint
    result``, and ``Query.BlockQuery`` stores its ``SingI footprint``
    dictionary (Query.hs:227-228); ``answerQuery`` dispatches on it
    (Query.hs:257-266). Python reifies that index as the class attribute
    ``footprint`` of every block-query constructor.
    """

    footprint: ClassVar[QueryFootprint]


class QueryVersion(enum.IntEnum):
    """Version of the top-level ``Query`` type.

    Haskell: ``Ouroboros.Consensus.Ledger.Query.Version.QueryVersion``
    (.../Ouroboros/Consensus/Ledger/Query/Version.hs:12-15). Only
    ``QueryVersion3`` exists in 11.2.4.
    """

    QueryVersion3 = 3


def node_to_client_version_to_query_version(version: NodeToClientVersion) -> QueryVersion:
    """The ``QueryVersion`` a node-to-client version speaks.

    Haskell: ``nodeToClientVersionToQueryVersion``
    (.../Ouroboros/Consensus/Ledger/Query/Version.hs:18-20): ``NodeToClientV_23``
    → ``QueryVersion3``.
    """
    match version:
        case NodeToClientVersion.NodeToClientV_23:
            return QueryVersion.QueryVersion3
    raise ValueError(f"unknown NodeToClientVersion: {version!r}")


# ---------------------------------------------------------------------------
# Hard-fork combinator queries (HardFork/Combinator/Ledger/Query.hs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GetEraStart:
    """Start of an era; result ``Maybe Bound`` (``None`` for a future era).

    Haskell: ``QueryAnytime.GetEraStart``
    (.../Ouroboros/Consensus/HardFork/Combinator/Ledger/Query.hs:462-463).
    """


type QueryAnytimeQuery = GetEraStart
"""Haskell's ``QueryAnytime result`` GADT (.../HardFork/Combinator/Ledger/Query.hs:462-463)."""


@dataclass(frozen=True, slots=True)
class GetInterpreter:
    """The hard-fork ``History.Interpreter`` (era summaries).

    Haskell: ``QueryHardFork.GetInterpreter``
    (.../HardFork/Combinator/Ledger/Query.hs:520-521).
    """


@dataclass(frozen=True, slots=True)
class GetCurrentEra:
    """The ``EraIndex`` of the ledger's current era.

    Haskell: ``QueryHardFork.GetCurrentEra``
    (.../HardFork/Combinator/Ledger/Query.hs:520-522).
    """


type QueryHardForkQuery = GetInterpreter | GetCurrentEra
"""Haskell's ``QueryHardFork xs result`` GADT (.../HardFork/Combinator/Ledger/Query.hs:520-522)."""


@dataclass(frozen=True, slots=True)
class QueryIfCurrent:
    """Run an era's own block query if that era is the ledger's current era.

    ``era_index`` is the era the query belongs to (Haskell's ``QZ``/``QS``
    position); ``query`` is that era's ``BlockQuery`` (the Shelley-family
    queries are ``vibe.cardano.consensus.shelley.query``'s). Result: :data:`HardForkQueryResult` of the era
    query's result, ``MismatchEraInfo`` when the eras differ.

    Haskell: ``BlockQuery (HardForkBlock xs)`` constructor ``QueryIfCurrent``
    and the ``QueryIfCurrent xs footprint result`` NS
    (.../HardFork/Combinator/Ledger/Query.hs:97-101, 368-371).
    """

    era_index: int
    query: EraBlockQuery

    @property
    def footprint(self) -> QueryFootprint:
        """The era query's footprint (``QueryIfCurrent xs footprint result``)."""
        return self.query.footprint


@dataclass(frozen=True, slots=True)
class QueryAnytime:
    """Answer ``query`` about the era at ``era_index`` from any era.

    Haskell: ``BlockQuery (HardForkBlock xs)`` constructor ``QueryAnytime``
    (.../HardFork/Combinator/Ledger/Query.hs:102-110). Its footprint is
    ``QFNoTables`` (Query.hs:110).
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    query: QueryAnytimeQuery
    era_index: int


@dataclass(frozen=True, slots=True)
class QueryHardFork:
    """A query about the hard-fork combinator itself.

    Haskell: ``BlockQuery (HardForkBlock xs)`` constructor ``QueryHardFork``
    (.../HardFork/Combinator/Ledger/Query.hs:111-118). Its footprint is
    ``QFNoTables`` (Query.hs:118).
    """

    footprint: ClassVar[QueryFootprint] = QueryFootprint.QFNoTables
    query: QueryHardForkQuery


type HardForkBlockQuery = QueryIfCurrent | QueryAnytime | QueryHardFork
"""Haskell ``BlockQuery (HardForkBlock xs) footprint result``
(.../HardFork/Combinator/Ledger/Query.hs:97-118)."""


# ---------------------------------------------------------------------------
# Era mismatch (HardFork/Combinator/{Info,AcrossEras}.hs)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SingleEraInfo:
    """Name of an era, used in mismatch errors.

    Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Info.SingleEraInfo``
    (.../HardFork/Combinator/Info.hs:22-25). ``LedgerEraInfo`` (Info.hs:32-34)
    is a newtype around it that marks the ledger's side of a mismatch.
    """

    single_era_name: str


@dataclass(frozen=True, slots=True)
class MismatchEraInfo:
    """A query, tx, block or header from one era met a ledger in another.

    Haskell stores a ``Mismatch SingleEraInfo LedgerEraInfo xs``; its two
    sides, each an era position plus a name, are exactly what goes on the wire
    (``encodeEitherMismatch`` via ``Match.mismatchToNS``,
    .../HardFork/Combinator/Serialisation/Common.hs:534-560).

    Haskell: ``Ouroboros.Consensus.HardFork.Combinator.AcrossEras.MismatchEraInfo``
    (.../HardFork/Combinator/AcrossEras.hs:469-475).
    """

    other_era_index: int
    other_era: SingleEraInfo
    ledger_era_index: int
    ledger_era: SingleEraInfo

    def __post_init__(self) -> None:
        """``Data.SOP.Match.Mismatch`` (sop-extras) cannot name one era twice."""
        if self.other_era_index == self.ledger_era_index:
            raise ValueError(f"MismatchEraInfo needs two different eras, got {self!r}")


@dataclass(frozen=True, slots=True)
class EraMismatch:
    """Untyped form of :class:`MismatchEraInfo`: the two era names.

    Haskell: ``Ouroboros.Consensus.HardFork.Combinator.AcrossEras.EraMismatch``
    (.../HardFork/Combinator/AcrossEras.hs:495-501).
    """

    ledger_era_name: str
    """Name of the era of the ledger."""
    other_era_name: str
    """Era of the block, header, transaction or query."""


def mk_era_mismatch(mismatch: MismatchEraInfo) -> EraMismatch:
    """Project a :class:`MismatchEraInfo` to its era names.

    Haskell: ``mkEraMismatch`` (.../HardFork/Combinator/AcrossEras.hs:508-530).
    """
    return EraMismatch(
        ledger_era_name=mismatch.ledger_era.single_era_name,
        other_era_name=mismatch.other_era.single_era_name,
    )


type HardForkQueryResult[T] = MismatchEraInfo | T
"""``Either (MismatchEraInfo xs) result``: a :class:`MismatchEraInfo` is the ``Left``.

Haskell: ``HardForkQueryResult`` (.../HardFork/Combinator/Ledger/Query.hs:95).
"""


# ---------------------------------------------------------------------------
# Top-level queries (Ledger/Query.hs:223-247)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BlockQuery:
    """A block-specific query; for Cardano a :data:`HardForkBlockQuery`.

    Supported by ``QueryVersion3``; the inner query is versioned by the
    ``BlockNodeToClientVersion``.

    Haskell: ``Query.BlockQuery`` (.../Ouroboros/Consensus/Ledger/Query.hs:225-228).
    """

    query: HardForkBlockQuery

    @property
    def footprint(self) -> QueryFootprint:
        """The block query's footprint (the ``SingI footprint`` the constructor stores)."""
        return self.query.footprint


@dataclass(frozen=True, slots=True)
class GetSystemStart:
    """The ``SystemStart`` time. Haskell: ``Query.GetSystemStart`` (Query.hs:229-232)."""


@dataclass(frozen=True, slots=True)
class GetChainBlockNo:
    """``WithOrigin BlockNo`` of the acquired tip. Haskell: ``Query.GetChainBlockNo``
    (Query.hs:233-236).
    """


@dataclass(frozen=True, slots=True)
class GetChainPoint:
    """``Point`` of the acquired tip. Haskell: ``Query.GetChainPoint`` (Query.hs:237-240)."""


@dataclass(frozen=True, slots=True)
class DebugLedgerConfig:
    """The ``LedgerConfig`` (debug; not stable across node versions).

    Haskell: ``Query.DebugLedgerConfig`` (Query.hs:241-247).
    """


type Query = BlockQuery | GetSystemStart | GetChainBlockNo | GetChainPoint | DebugLedgerConfig
"""Haskell ``Ouroboros.Consensus.Ledger.Query.Query blk result``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/
Ouroboros/Consensus/Ledger/Query.hs:223-247)."""


def query_name(query: Query) -> str:
    """The constructor name of a top-level query.

    Haskell: ``queryName`` (.../Ouroboros/Consensus/Ledger/Query.hs:211-217).
    """
    match query:
        case (
            BlockQuery()
            | GetSystemStart()
            | GetChainBlockNo()
            | GetChainPoint()
            | DebugLedgerConfig()
        ):
            return type(query).__name__
    raise TypeError(f"not a Query: {query!r}")


class QueryEncoderUnsupportedQuery(Exception):
    """The encoder was given a query the negotiated versions do not support.

    Haskell: ``QueryEncoderException.QueryEncoderUnsupportedQuery``
    (.../Ouroboros/Consensus/Ledger/Query.hs:353-359), thrown by
    :func:`query_encode_node_to_client`.
    """

    def __init__(self, query: Query, query_version: QueryVersion, block_version: object) -> None:
        """Record the query and the two versions it was checked against."""
        super().__init__(query, query_version, block_version)
        self.query = query
        self.query_version = query_version
        self.block_version = block_version


class BlockSupportsLedgerQuery(Protocol):
    """How a block type answers its own ``BlockQuery`` values.

    ``config`` is the ``ExtLedgerCfg``; ``forker`` is m7.6.1's read-only
    ``Forker``. ``answer_query`` calls the method matching the query's
    footprint. For the Cardano block the lookup and traverse methods are the
    hard-fork ``answerBlockQueryHFLookup``/``answerBlockQueryHFTraverse``
    (m7.8.12).

    Haskell: class ``BlockSupportsLedgerQuery``
    (.../Ouroboros/Consensus/Ledger/Query.hs:142-205).
    """

    def answer_pure_block_query(
        self, config: object, query: EraBlockQuery | HardForkBlockQuery, ext_ledger_state: object
    ) -> object:
        """``answerPureBlockQuery``: a ``QFNoTables`` query on the ledger state alone."""
        ...

    def answer_block_query_lookup(
        self, config: object, query: EraBlockQuery | HardForkBlockQuery, forker: object
    ) -> object:
        """``answerBlockQueryLookup``: a ``QFLookupTables`` query."""
        ...

    def answer_block_query_traverse(
        self, config: object, query: EraBlockQuery | HardForkBlockQuery, forker: object
    ) -> object:
        """``answerBlockQueryTraverse``: a ``QFTraverseTables`` query."""
        ...

    def block_query_is_supported_on_version(
        self, query: EraBlockQuery | HardForkBlockQuery, block_version: object
    ) -> bool:
        """``blockQueryIsSupportedOnVersion``: is the query in this block N2C version?"""
        ...


# ---------------------------------------------------------------------------
# Version checks and the top-level codec (m7.8.6a; Query.hs:316-499)
#
# vibe answers queries for the Cardano block only, so ``block_version`` is a
# ``HardForkNodeToClientVersion``
# (``vibe.cardano.consensus.hardfork.combinator.network_version``) and the
# ``BlockQuery`` layer is the hard fork codec
# (``vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client``).
# Those implementation modules are imported inside the functions: this
# contract module imports only the standard library and other contracts.
# ---------------------------------------------------------------------------


def query_is_supported_on_version(
    query: Query, query_version: QueryVersion, block_version: object
) -> bool:
    """Whether ``query`` is supported at ``query_version`` and the block N2C version.

    ``BlockQuery`` needs ``QueryVersion3`` and the block's own
    ``blockQueryIsSupportedOnVersion`` (for the Cardano block the hard fork
    one, HardFork/Combinator/Ledger/Query.hs:250-266); the other four need
    ``QueryVersion3``.

    Haskell: ``queryIsSupportedOnVersion``
    (.../Ouroboros/Consensus/Ledger/Query.hs:329-340).
    """
    from vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client import (
        block_query_is_supported_on_version,
    )

    match query:
        case BlockQuery(block_query):
            return query_version >= QueryVersion.QueryVersion3 and (
                block_query_is_supported_on_version(block_query, block_version)  # type: ignore[arg-type]
            )
        case GetSystemStart() | GetChainBlockNo() | GetChainPoint() | DebugLedgerConfig():
            return query_version >= QueryVersion.QueryVersion3
    raise TypeError(f"not a Query: {query!r}")


def query_is_supported_on_node_to_client_version(
    query: Query, version: NodeToClientVersion
) -> bool:
    """``query_is_supported_on_version`` at the block version ``version`` maps to.

    ``False`` when ``supportedNodeToClientVersions`` has no entry for
    ``version`` (for the Cardano block, Cardano/Node.hs:344-347).

    Haskell: ``queryIsSupportedOnNodeToClientVersion``
    (.../Ouroboros/Consensus/Ledger/Query.hs:316-327).
    """
    from vibe.cardano.consensus.hardfork.cardano.node_to_client_versions import (
        supported_node_to_client_versions,
    )

    block_version = supported_node_to_client_versions().get(version)
    if block_version is None:
        return False
    return query_is_supported_on_version(
        query, node_to_client_version_to_query_version(version), block_version
    )


def query_supported_versions(query: Query) -> list[NodeToClientVersion]:
    """Every ``NodeToClientVersion`` that supports ``query``, in ascending order.

    Haskell: ``querySupportedVersions``
    (.../Ouroboros/Consensus/Ledger/Query.hs:342-351), over ``[minBound .. maxBound]``.
    """
    return [
        v
        for v in sorted(NodeToClientVersion)
        if query_is_supported_on_node_to_client_version(query, v)
    ]


def query_encode_node_to_client_into(
    e: object, query: Query, query_version: QueryVersion, block_version: object
) -> None:
    """Write ``query`` to the encoder ``e`` (a ``vibe.cardano.binary.encoder.Encoder``).

    ``[0, block query]``, ``[1]`` ``GetSystemStart``, ``[2]``
    ``GetChainBlockNo``, ``[3]`` ``GetChainPoint``, ``[4]``
    ``DebugLedgerConfig``. A query :func:`query_is_supported_on_version`
    rejects raises :class:`QueryEncoderUnsupportedQuery` (``requireVersion``),
    before anything is written.

    Haskell: ``queryEncodeNodeToClient``
    (.../Ouroboros/Consensus/Ledger/Query.hs:408-465).
    """
    from vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client import (
        encode_hard_fork_block_query_into,
    )

    if not query_is_supported_on_version(query, query_version, block_version):
        raise QueryEncoderUnsupportedQuery(query, query_version, block_version)
    match query:
        case BlockQuery(block_query):
            e.encode_list_len(2)  # type: ignore[attr-defined]
            e.encode_word8(0)  # type: ignore[attr-defined]
            encode_hard_fork_block_query_into(e, block_query, block_version)  # type: ignore[arg-type]
            return
        case GetSystemStart():
            tag = 1
        case GetChainBlockNo():
            tag = 2
        case GetChainPoint():
            tag = 3
        case DebugLedgerConfig():
            tag = 4
        case _:
            raise TypeError(f"not a Query: {query!r}")
    e.encode_list_len(1)  # type: ignore[attr-defined]
    e.encode_word8(tag)  # type: ignore[attr-defined]


def query_encode_node_to_client(
    query: Query, query_version: QueryVersion, block_version: object
) -> bytes:
    """The bytes of :func:`query_encode_node_to_client_into`."""
    from vibe.cardano.binary.decoding import MIN_VERSION
    from vibe.cardano.binary.encoder import Encoder

    e = Encoder(MIN_VERSION)
    query_encode_node_to_client_into(e, query, query_version, block_version)
    return e.result()


def query_decode_node_to_client(
    d: object, query_version: QueryVersion, block_version: object
) -> Query:
    """Read a top-level query from the decoder ``d`` (a ``vibe.cardano.binary.decoding.Decoder``).

    ``decodeListLen``, ``decodeWord8``, then ``(2, 0)`` decodes the block
    query, ``(1, 1)``..``(1, 4)`` are the four other constructors, and
    anything else fails ``Query: invalid size and tag(<size>,<tag>)``. Each
    case then checks ``requireVersion QueryVersion3`` (``Query: <name>
    requires at least QueryVersion3``; unreachable while ``QueryVersion3`` is
    the only version). The block query's own version support is not checked
    here, as in Haskell.

    Haskell: ``queryDecodeNodeToClient``
    (.../Ouroboros/Consensus/Ledger/Query.hs:467-499).
    """
    from vibe.cardano.consensus.hardfork.combinator.serialise_node_to_client import (
        decode_hard_fork_block_query,
    )

    dec = d  # typed as object so the contract needs no implementation import
    size = dec.decode_list_len()  # type: ignore[attr-defined]
    tag = dec.decode_word8()  # type: ignore[attr-defined]
    query: Query
    match (size, tag):
        case (2, 0):
            query = BlockQuery(decode_hard_fork_block_query(dec, block_version))  # type: ignore[arg-type]
        case (1, 1):
            query = GetSystemStart()
        case (1, 2):
            query = GetChainBlockNo()
        case (1, 3):
            query = GetChainPoint()
        case (1, 4):
            query = DebugLedgerConfig()
        case _:
            # Haskell's show of an (Int, Word8) pair: no space after the comma.
            dec.fail(f"Query: invalid size and tag({size},{tag})")  # type: ignore[attr-defined]
    if query_version < QueryVersion.QueryVersion3:  # requireVersion QueryVersion3
        dec.fail(  # type: ignore[attr-defined]
            f"Query: {query_name(query)} requires at least {QueryVersion.QueryVersion3.name}"
        )
    return query


class UnsupportedQuery(Exception):
    """vibe cannot answer this query yet: it fails closed, and the connection is closed.

    Haskell answers every query it decodes; vibe raises this instead of
    answering wrongly. Nothing catches it in the LocalStateQuery server, so it
    ends the mini-protocol thread and the N2C mux closes the connection, as an
    exception from any Haskell mini-protocol thread does. ``reason`` names the
    module that will answer it. A deliberate divergence (gap entry
    "LocalStateQuery fails closed on the queries vibe cannot answer yet").

    No Haskell counterpart.
    """

    def __init__(self, query: object, reason: str) -> None:
        """Record the query and why it is not answered."""
        super().__init__(f"{reason}: {query!r}")
        self.query = query
        self.reason = reason


def answer_query(config: object, forker: object, query: Query) -> object:
    """Answer ``query`` against the ledger state a read-only forker holds.

    ``config`` is the ``ExtLedgerCfg``; ``forker`` is m7.6.1's read-only
    ``Forker`` (``roforker_get_ledger_state`` is its STM read of the
    ``ExtLedgerState``). The arms, in Haskell's order:

    * ``BlockQuery``: by the block query's footprint, ``answerPureBlockQuery``
      on the forker's ledger state (``QFNoTables``), or
      ``answerBlockQueryLookup``/``answerBlockQueryTraverse`` on the forker.
      vibe answers for the Cardano block, so these are the hard fork
      instance's (``vibe.cardano.consensus.hardfork.combinator.query_answer``);
    * ``GetSystemStart``: ``getSystemStart`` of the block config (for the
      Cardano block the first era's, Byron's), as the ``UTCTime`` the result
      codec writes (``vibe.cardano.consensus.ledger.query_result``);
    * ``GetChainBlockNo``: ``headerStateBlockNo`` of the header state;
    * ``GetChainPoint``: ``headerStatePoint`` of the header state;
    * ``DebugLedgerConfig``: Haskell answers ``topLevelConfigLedger``; its
      result encoder needs the Byron ledger config's (DEFER-LOW, M7.4.27), so
      vibe raises :class:`UnsupportedQuery`.

    Haskell: ``answerQuery`` (.../Ouroboros/Consensus/Ledger/Query.hs:250-276).
    """
    from vibe.cardano.consensus.header_validation import (
        header_state_block_no,
        header_state_point,
    )

    match query:
        case BlockQuery(block_query):
            from vibe.cardano.consensus.hardfork.combinator import query_answer

            match block_query.footprint:
                case QueryFootprint.QFNoTables:
                    return query_answer.answer_pure_block_query(
                        config,
                        block_query,
                        forker.roforker_get_ledger_state(),  # type: ignore[attr-defined]
                    )
                case QueryFootprint.QFLookupTables:
                    return query_answer.answer_block_query_lookup(config, block_query, forker)
                case QueryFootprint.QFTraverseTables:
                    return query_answer.answer_block_query_traverse(config, block_query, forker)
            raise TypeError(f"not a QueryFootprint: {block_query.footprint!r}")
        case GetSystemStart():
            from vibe.cardano.consensus.config.supports_node import get_system_start
            from vibe.cardano.consensus.ledger.query_result import utc_time_of_system_start

            block_config = config.top_level_config.block  # type: ignore[attr-defined]
            return utc_time_of_system_start(get_system_start(block_config))
        case GetChainBlockNo():
            ext = forker.roforker_get_ledger_state()  # type: ignore[attr-defined]
            return header_state_block_no(ext.header_state)
        case GetChainPoint():
            ext = forker.roforker_get_ledger_state()  # type: ignore[attr-defined]
            return header_state_point(ext.header_state)
        case DebugLedgerConfig():
            raise UnsupportedQuery(
                query,
                "DebugLedgerConfig: the LedgerConfig result needs the Byron ledger config "
                "codec (DEFER-LOW, M7.4.27)",
            )
    raise TypeError(f"not a Query: {query!r}")


__all__ = [
    "BlockQuery",
    "BlockSupportsLedgerQuery",
    "DebugLedgerConfig",
    "EraBlockQuery",
    "EraMismatch",
    "GetChainBlockNo",
    "GetChainPoint",
    "GetCurrentEra",
    "GetEraStart",
    "GetInterpreter",
    "GetSystemStart",
    "HardForkBlockQuery",
    "HardForkQueryResult",
    "MismatchEraInfo",
    "Query",
    "QueryAnytime",
    "QueryAnytimeQuery",
    "QueryEncoderUnsupportedQuery",
    "QueryFootprint",
    "QueryHardFork",
    "QueryHardForkQuery",
    "QueryIfCurrent",
    "QueryVersion",
    "SingleEraInfo",
    "UnsupportedQuery",
    "answer_query",
    "mk_era_mismatch",
    "node_to_client_version_to_query_version",
    "query_is_supported_on_node_to_client_version",
    "query_decode_node_to_client",
    "query_encode_node_to_client",
    "query_encode_node_to_client_into",
    "query_is_supported_on_version",
    "query_name",
    "query_supported_versions",
]
