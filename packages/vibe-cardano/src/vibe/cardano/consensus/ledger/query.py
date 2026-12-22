"""LocalStateQuery ``Query`` contract: top-level queries and the hard-fork layer.

Types only. The codecs (``queryEncodeNodeToClient``/``queryDecodeNodeToClient``,
the HFC query envelope and the Shelley ``BlockQuery`` tags 0-39) are m7.8.6;
answering is m7.8.12 (top level and hard fork) and m7.8.13 (Shelley results).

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
    """An era's own ``BlockQuery`` constructor (the Shelley-family ones are m7.8.6's).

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
    queries are m7.8.6's). Result: :data:`HardForkQueryResult` of the era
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
    ``queryEncodeNodeToClient`` (m7.8.6).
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
# Stubs filled by m7.8.6 / m7.8.12
# ---------------------------------------------------------------------------


def query_is_supported_on_version(
    query: Query, query_version: QueryVersion, block_version: object
) -> bool:
    """Whether ``query`` is supported at ``query_version`` and the block N2C version.

    Haskell: ``queryIsSupportedOnVersion``
    (.../Ouroboros/Consensus/Ledger/Query.hs:329-340).
    """
    raise NotImplementedError("m7.8.6 implements query_is_supported_on_version")


def query_is_supported_on_node_to_client_version(
    query: Query, version: NodeToClientVersion
) -> bool:
    """``query_is_supported_on_version`` at the block version ``version`` maps to.

    ``False`` when ``supportedNodeToClientVersions`` (m7.8.1) has no entry
    for ``version``.

    Haskell: ``queryIsSupportedOnNodeToClientVersion``
    (.../Ouroboros/Consensus/Ledger/Query.hs:316-327).
    """
    raise NotImplementedError("m7.8.6 implements query_is_supported_on_node_to_client_version")


def query_supported_versions(query: Query) -> list[NodeToClientVersion]:
    """Every ``NodeToClientVersion`` that supports ``query``.

    Haskell: ``querySupportedVersions``
    (.../Ouroboros/Consensus/Ledger/Query.hs:342-351).
    """
    raise NotImplementedError("m7.8.6 implements query_supported_versions")


def answer_query(config: object, forker: object, query: Query) -> object:
    """Answer ``query`` against the ledger state a read-only forker holds.

    ``config`` is the ``ExtLedgerCfg``; ``forker`` is m7.6.1's read-only
    ``Forker``. Unsupported queries fail closed (plan §2.4, m7.8.13).

    Haskell: ``answerQuery`` (.../Ouroboros/Consensus/Ledger/Query.hs:250-276).
    """
    raise NotImplementedError("m7.8.12 implements answer_query")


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
    "answer_query",
    "mk_era_mismatch",
    "node_to_client_version_to_query_version",
    "query_is_supported_on_node_to_client_version",
    "query_is_supported_on_version",
    "query_name",
    "query_supported_versions",
]
