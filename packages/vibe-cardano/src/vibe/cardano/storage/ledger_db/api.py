"""LedgerDB contract: the ``LedgerDB`` record, forkers, table handles and init types.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:174-221),
with the types it re-exports from ``LedgerDB.Forker``, ``LedgerDB.V2.LedgerSeq``
(``StateRef``, ``LedgerTablesHandle``) and ``LedgerDB.Snapshots`` (the types
``InitDB`` and ``InitLog`` mention). Plan module 6.1 (M7 rework §2.2).

Every record field is a member here, named in ``snake_case`` exactly as in
Haskell (``forkerReadTables`` → ``forker_read_tables``). Everything in the
LedgerDB is **synchronous and thread-safe** (decision C2, 2026-12-22): async
callers (LocalStateQuery, the mempool) cross into it with one
``asyncio.to_thread`` per query or transaction. Haskell's effect types map to
Python as follows:

- ``STM m a`` that only reads (``getVolatileTip``): a plain method that takes
  no lock and reads one published immutable value. It never blocks.
- ``m a`` (``openForkerAtTarget``): a plain method. It may block on a lock or
  do I/O, and it is safe to call from any thread.
- ``STM m (m ())`` (``forkerCommit``): ``forker_commit(txn)`` stages its
  changes in the caller's :class:`PublishTxn` and returns a synchronous
  cleanup that the caller runs only if the transaction committed.
- Tracers (``TraceValidateEvent blk -> m ()``): a synchronous callable.
- Continuation brackets (``withTipForker``): a ``contextlib`` context manager.

The ledger state type is a parameter ``L``, as Haskell's ``l`` (the node uses
``ExtLedgerState``). A Haskell ``l blk DiffMK`` (a state with table diffs) is
passed as the pair ``(state, diffs)``; ``LedgerTables blk KeysMK`` is an
``Collection[TxIn]`` and ``LedgerTables blk ValuesMK`` a ``Mapping[TxIn, TxOut]``.
``Blk`` and ``Hdr`` stand for ``blk`` and ``Header blk``.

Contract module: imports only the standard library and other contract modules.
Implementations: 6.3 (:mod:`vibe.cardano.storage.ledger_db.v2`: ``LedgerSeq``,
forkers, the in-memory reference backend; :mod:`~vibe.cardano.storage.ledger_db.forker`:
``validate``), 6.4 (:mod:`~vibe.cardano.storage.ledger_db.snapshots`; ``initialize``
and ``replay_starting_with`` here, 6.4b; the opener in
:mod:`~vibe.cardano.storage.ledger_db.open_db`).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from vibe.cardano.consensus.block.real_point import (
    RealPoint,
    block_real_point,
    real_point_to_point,
)
from vibe.cardano.network.block import ORIGIN, PointOrOrigin

__haskell_api__ = "Ouroboros.Consensus.Storage.LedgerDB.API"

# --- Consumed contract types -------------------------------------------------
# Each is defined once, by the owner named in the comment (plan §2.2). Those
# contract PRs had not merged when this contract was written, so the names are
# typing.Any placeholders; when an owner merges, its line becomes an import
# from the owner's module. They are not part of this module's API (__all__).
type Point = PointOrOrigin  # Haskell ``Point blk`` (genesis included), m7.7.0
type HeaderStateHistory = Any  # vibe.cardano.consensus.header_validation (m7.3.0a)
type ExtValidationError = Any  # vibe.cardano.consensus.ledger.extended (m7.3.0b)
type LedgerState = Any  # LedgerState blk EmptyMK, HFC ledger state (m7.3.0b)
type TxIn = Any  # vibe.cardano.ledger.core.tx_in.TxIn (m7.1.0)
type TxOut = Any  # in-state TxOut (m7.4.4, representation chosen with 6.3)
type ComputeLedgerEvents = Any  # Ouroboros.Consensus.Ledger.Basics (m7.3.0b)

__all__ = [
    "AnnLedgerError",
    "Delete",
    "Delta",
    "Diff",
    "DiskSnapshot",
    "ExceededRollback",
    "Forker",
    "GetForkerError",
    "ImmutableTip",
    "InitDB",
    "InitFailure",
    "InitFailureGenesis",
    "InitFailureRead",
    "InitFailureTooRecent",
    "InitFromGenesis",
    "InitFromSnapshot",
    "InitLog",
    "Insert",
    "LedgerDB",
    "LedgerDbCfg",
    "LedgerDbClosedDBError",
    "LedgerDbError",
    "LedgerDbPrune",
    "LedgerDbPruneAll",
    "LedgerDbPruneBeforeSlot",
    "LedgerTablesHandle",
    "MetadataBackendMismatch",
    "MetadataErr",
    "MetadataFileDoesNotExist",
    "MetadataInvalid",
    "NoPreviousQuery",
    "PointNotOnChain",
    "PointTooOld",
    "PreviousQueryWasFinal",
    "PreviousQueryWasUpTo",
    "PublishTxn",
    "RangeQuery",
    "RangeQueryPrevious",
    "ReadMetadataError",
    "ReadOnlyForker",
    "ReadSnapshotDataCorruption",
    "ReadSnapshotErr",
    "ReadSnapshotFailed",
    "ReadSnapshotIsLegacy",
    "ReplayFromGenesis",
    "ReplayFromSnapshot",
    "ReplayGoal",
    "ReplayStart",
    "ReplayedBlock",
    "ResolveBlock",
    "SnapshotFailure",
    "SpecificPoint",
    "StartedPushingBlockToTheLedgerDb",
    "StateRef",
    "Statistics",
    "StreamCorruptedError",
    "SuccessForkerAction",
    "Target",
    "TestInternals",
    "TraceReplayEvent",
    "TraceReplayProgressEvent",
    "TraceReplayStartEvent",
    "TraceValidateEvent",
    "ValidateArgs",
    "ValidateExceededRollBack",
    "ValidateLedgerError",
    "ValidateResult",
    "ValidateSuccessful",
    "VolatileTip",
    "WhereToTakeSnapshot",
    "config_ledger_db",
    "current_point",
    "forker_current_point",
    "get_tip_statistics",
    "initialize",
    "ledger_state_read_only_forker",
    "open_read_only_forker",
    "read_only_forker",
    "replay_starting_with",
    "validate",
    "with_tip_forker",
]


# --- Target ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class VolatileTip:
    """The tip of the volatile chain; cannot fail to be acquired.

    Haskell: ``Ouroboros.Network.Protocol.LocalStateQuery.Type.VolatileTip`` (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalStateQuery/Type.hs:114-117).
    """


@dataclass(frozen=True, slots=True)
class SpecificPoint:
    """A specific point; fails if it is not between the volatile and immutable tips.

    Haskell: ``Ouroboros.Network.Protocol.LocalStateQuery.Type.SpecificPoint`` (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalStateQuery/Type.hs:119-123).
    """

    point: Point


@dataclass(frozen=True, slots=True)
class ImmutableTip:
    """The tip of the immutable chain; cannot fail to be acquired.

    Haskell: ``Ouroboros.Network.Protocol.LocalStateQuery.Type.ImmutableTip`` (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalStateQuery/Type.hs:125-130).
    """


type Target = VolatileTip | SpecificPoint | ImmutableTip
"""Which ledger state a forker is opened at (``Target (Point blk)``).

Haskell: ``Ouroboros.Network.Protocol.LocalStateQuery.Type.Target`` (vendor/ouroboros-network/ouroboros-network/protocols/lib/Ouroboros/Network/Protocol/LocalStateQuery/Type.hs:114-130).
"""


# --- Table diffs ---------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Insert:
    """Insert (or overwrite) ``value`` at a key.

    Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.Insert`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Tables/Diff.hs:82-84).
    """

    value: TxOut


@dataclass(frozen=True, slots=True)
class Delete:
    """Delete the key.

    Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.Delete`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Tables/Diff.hs:82-84).
    """


type Delta = Insert | Delete
"""One table change. Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.Delta`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Tables/Diff.hs:82-84)."""

type Diff = Mapping[TxIn, Delta]
"""The ``DiffMK`` tables of a state. Haskell: ``Ouroboros.Consensus.Ledger.Tables.Diff.Diff`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Ledger/Tables/Diff.hs:66-69)."""


# --- Forker value types ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NoPreviousQuery:
    """First range read: start from the smallest key.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.NoPreviousQuery`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:154).
    """


@dataclass(frozen=True, slots=True)
class PreviousQueryWasFinal:
    """The previous range read reached the end of the tables.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.PreviousQueryWasFinal`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:154).
    """


@dataclass(frozen=True, slots=True)
class PreviousQueryWasUpTo:
    """The previous range read ended at ``tx_in`` (exclusive start of the next).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.PreviousQueryWasUpTo`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:154).
    """

    tx_in: TxIn


type RangeQueryPrevious = NoPreviousQuery | PreviousQueryWasFinal | PreviousQueryWasUpTo
"""Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.RangeQueryPrevious`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:154)."""


@dataclass(frozen=True, slots=True)
class RangeQuery:
    """A range read: where the previous one stopped and how many values to read.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.RangeQuery`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:156-159).
    """

    rq_prev: RangeQueryPrevious
    rq_count: int


@dataclass(frozen=True, slots=True)
class Statistics:
    """Size of the ledger tables at a point of the LedgerDB.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.Statistics`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:166-168).
    """

    ledger_table_size: int


@dataclass(frozen=True, slots=True)
class ExceededRollback:
    """A rollback deeper than the LedgerDB holds: supported and requested depth.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ExceededRollback`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:188-192).
    """

    rollback_maximum: int
    rollback_requested: int


@dataclass(frozen=True, slots=True)
class PointNotOnChain:
    """The point is recent enough but on an unselected fork.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.PointNotOnChain`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:171-175).
    """


@dataclass(frozen=True, slots=True)
class PointTooOld:
    """The point is older than the immutable tip.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.PointTooOld`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:176-178).
    """

    exceeded: ExceededRollback | None


type GetForkerError = PointNotOnChain | PointTooOld
"""Why a forker could not be opened. Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.GetForkerError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:171-179)."""


@dataclass(frozen=True, slots=True)
class AnnLedgerError:
    """A ledger error annotated with the last valid point and the failing block.

    ``ann_ledger_err`` is ``LedgerErr l blk``; for ``ExtLedgerState`` that is
    ``ExtValidationError``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.AnnLedgerError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:543-550).
    """

    ann_ledger_base_ref: Point
    ann_ledger_err_ref: RealPoint
    ann_ledger_err: ExtValidationError


@dataclass(frozen=True, slots=True)
class ValidateSuccessful:
    """Every block validated and the success continuation ran.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ValidateSuccessful`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:533-536).
    """


@dataclass(frozen=True, slots=True)
class ValidateLedgerError:
    """A block failed the ledger rules.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ValidateLedgerError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:533-536).
    """

    error: AnnLedgerError


@dataclass(frozen=True, slots=True)
class ValidateExceededRollBack:
    """The fork needs a deeper rollback than the LedgerDB holds.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ValidateExceededRollBack`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:533-536).
    """

    exceeded: ExceededRollback


type ValidateResult = ValidateSuccessful | ValidateLedgerError | ValidateExceededRollBack
"""Outcome of ``validate_fork``. Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ValidateResult`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:533-536)."""


@dataclass(frozen=True, slots=True)
class StartedPushingBlockToTheLedgerDb:
    """About to push ``pushing``; pushes run from ``start`` to ``goal``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.StartedPushingBlockToTheLedgerDb`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:567-578).
    """

    start: RealPoint
    goal: RealPoint
    pushing: RealPoint


type TraceValidateEvent = StartedPushingBlockToTheLedgerDb
"""Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.TraceValidateEvent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:567-578)."""

type ResolveBlock[Blk] = Callable[[RealPoint], Blk]
"""Read a block the LedgerDB knows exists. Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ResolveBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:510)."""

type SuccessForkerAction[L] = Callable[[Forker[L]], None]
"""Continuation run inside the forker bracket when a fork validated. Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.SuccessForkerAction`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:528-530)."""


# --- Publication ---------------------------------------------------------------------


class PublishTxn[S](Protocol):
    """The caller's publish transaction, which ``forker_commit`` stages its changes in.

    Python form of the single STM transaction that switches the LedgerDB's
    ``LedgerSeq`` (``stateTVar (foeSwitchVar env)`` in ``implForkerCommit``):
    one lock plus one reference swap when the transaction ends. ChainSel's
    transaction also switches the chain, the tentative header and the
    followers; until the ChainDB owns it, the LedgerDB uses its own. Nothing
    staged is visible before the swap, and an exception inside the
    transaction discards everything staged, as an aborted STM transaction
    does. It has no retry.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.Forker.implForkerCommit`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Forker.hs:127-172).
    """

    @property
    def ledger_seq(self) -> S:
        """The ``LedgerSeq`` as staged so far in this transaction.

        Haskell: ``Control.Concurrent.Class.MonadSTM.stateTVar`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Forker.hs:139-142), the read half.
        """
        ...

    def set_ledger_seq(self, new: S) -> None:
        """Stage ``new`` as the ``LedgerSeq`` to publish.

        Haskell: ``Control.Concurrent.Class.MonadSTM.stateTVar`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Forker.hs:139-154), the write half.
        """
        ...

    def on_commit(self, action: Callable[[], None]) -> None:
        """Run ``action`` after the swap succeeded, still inside the transaction.

        The forker's own changes (``foeWasCommitted``, its emptied private
        sequence) are staged this way, so they take effect only if the swap does.

        Haskell: ``Control.Concurrent.Class.MonadSTM.writeTVar`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/Forker.hs:155-158).
        """
        ...


# --- Forkers -----------------------------------------------------------------------


class ReadOnlyForker[L](Protocol):
    """A forker that cannot push or commit (LocalStateQuery, forging, mempool).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ReadOnlyForker`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:238-250).
    """

    def roforker_close(self) -> None:
        """Close the forker (idempotent).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.roforkerClose`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:239-240).
        """
        ...

    def roforker_read_tables(self, keys: Collection[TxIn]) -> Mapping[TxIn, TxOut]:
        """Read the values of ``keys`` at this forker's state.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.roforkerReadTables`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:241-242).
        """
        ...

    def roforker_range_read_tables(
        self, prev: RangeQueryPrevious
    ) -> tuple[Mapping[TxIn, TxOut], TxIn | None]:
        """Read the next batch of values after ``prev`` and the largest key read.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.roforkerRangeReadTables`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:243-245).
        """
        ...

    def roforker_get_ledger_state(self) -> L:
        """The ledger state at this forker, without tables (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.roforkerGetLedgerState`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:246-247).
        """
        ...

    def roforker_read_statistics(self) -> Statistics:
        """Statistics about this forker's tables.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.roforkerReadStatistics`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:248-249).
        """
        ...


class Forker[L](Protocol):
    """An independent handle to a LedgerDB point, advanced to evaluate a fork.

    Only chain selection pushes and commits.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.Forker`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:84-135).
    """

    def forker_close(self) -> None:
        """Close the forker and every handle it owns.

        After a commit it owns only its first duplicate. V2 does not check
        later calls on a closed forker (the ``ClosedForkError`` mentioned in
        the Haskell comment is not raised by this pin).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.forkerClose`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:85-95).
        """
        ...

    def forker_read_tables(self, keys: Collection[TxIn]) -> Mapping[TxIn, TxOut]:
        """Read the values of ``keys`` at the forker's tip.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.forkerReadTables`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:98-99).
        """
        ...

    def forker_range_read_tables(
        self, prev: RangeQueryPrevious
    ) -> tuple[Mapping[TxIn, TxOut], TxIn | None]:
        """Read the next batch of values after ``prev``; ``None`` key means the end.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.forkerRangeReadTables`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:100-114).
        """
        ...

    def forker_get_ledger_state(self) -> L:
        """The ledger state at the forker's tip, without tables (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.forkerGetLedgerState`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:115-119).
        """
        ...

    def forker_read_statistics(self) -> Statistics:
        """Statistics about the forker's tables.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.forkerReadStatistics`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:120-123).
        """
        ...

    def forker_push(self, state: L, diffs: Diff) -> None:
        """Push a new state (``l blk DiffMK`` = ``state`` plus ``diffs``) onto the fork.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.forkerPush`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:126-128).
        """
        ...

    def forker_commit(self, txn: PublishTxn[Any]) -> Callable[[], None]:
        """Make the fork the LedgerDB's current version, inside the caller's ``txn``.

        The changes are staged in ``txn`` and published when it commits. Returns
        the cleanup that closes the orphaned handles; the caller runs it after
        the transaction committed and after releasing its own locks.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.forkerCommit`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:129-134).
        """
        ...


class _ReadOnlyView[L]:
    """Adapter behind :func:`read_only_forker`.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.readOnlyForker`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:261-269).
    """

    __slots__ = ("_forker",)

    def __init__(self, forker: Forker[L]) -> None:
        self._forker = forker

    def roforker_close(self) -> None:
        self._forker.forker_close()

    def roforker_read_tables(self, keys: Collection[TxIn]) -> Mapping[TxIn, TxOut]:
        return self._forker.forker_read_tables(keys)

    def roforker_range_read_tables(
        self, prev: RangeQueryPrevious
    ) -> tuple[Mapping[TxIn, TxOut], TxIn | None]:
        return self._forker.forker_range_read_tables(prev)

    def roforker_get_ledger_state(self) -> L:
        return self._forker.forker_get_ledger_state()

    def roforker_read_statistics(self) -> Statistics:
        return self._forker.forker_read_statistics()


def read_only_forker[L](forker: Forker[L]) -> ReadOnlyForker[L]:
    """View a forker as a read-only forker (no push, no commit).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.readOnlyForker`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:261-269).
    """
    return _ReadOnlyView(forker)


def _ext_get_tip(state: Any) -> Point:
    """``getTip`` of an ``ExtLedgerState`` (the LedgerDB's ``l``), imported lazily."""
    from vibe.cardano.storage.ledger_db.ext_ledger import ext_get_tip

    return ext_get_tip(state)


def forker_current_point[L](
    forker: Forker[L], get_tip: Callable[[L], Point] | None = None
) -> Point:
    """The point of the forker's tip: ``castPoint . getTip <$> forkerGetLedgerState``.

    ``get_tip`` is the ``GetTip l`` instance, ``ExtLedgerState``'s by default
    (``castPoint . getTip . ledgerState``, Ledger/Extended.hs:164-165).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.forkerCurrentPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:194-202).
    """
    return (get_tip or _ext_get_tip)(forker.forker_get_ledger_state())


class _LedgerStateView:
    """Adapter behind :func:`ledger_state_read_only_forker`: every field as given, the
    ledger state projected out of the ``ExtLedgerState``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ledgerStateReadOnlyForker`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:204-221).
    """

    __slots__ = ("_frk",)

    def __init__(self, frk: ReadOnlyForker[Any]) -> None:
        self._frk = frk

    def roforker_close(self) -> None:
        self._frk.roforker_close()

    def roforker_read_tables(self, keys: Collection[TxIn]) -> Mapping[TxIn, TxOut]:
        return self._frk.roforker_read_tables(keys)

    def roforker_range_read_tables(
        self, prev: RangeQueryPrevious
    ) -> tuple[Mapping[TxIn, TxOut], TxIn | None]:
        return self._frk.roforker_range_read_tables(prev)

    def roforker_get_ledger_state(self) -> LedgerState:
        return self._frk.roforker_get_ledger_state().ledger_state  # type: ignore[no-any-return]

    def roforker_read_statistics(self) -> Statistics:
        return self._frk.roforker_read_statistics()


def ledger_state_read_only_forker(frk: ReadOnlyForker[Any]) -> ReadOnlyForker[LedgerState]:
    """View an ``ExtLedgerState`` read-only forker as a ``LedgerState`` one.

    The tables, the statistics and ``close`` are the forker's own (the tables
    of an ``ExtLedgerState`` are its ledger state's, Ledger/Extended.hs:528-545);
    the state read is ``ledgerState`` of the forker's.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ledgerStateReadOnlyForker`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:204-221).
    """
    return _LedgerStateView(frk)


@dataclass(frozen=True, slots=True)
class ValidateArgs[L, Blk, Hdr]:
    """Arguments of ``validate`` (the implementation behind ``validateFork``).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.ValidateArgs`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:275-297).
    """

    resolve: ResolveBlock[Blk]
    validate_config: Any
    add_prev_applied: Callable[[Sequence[RealPoint]], None]
    prev_applied: Callable[[], AbstractSet[RealPoint]]
    with_forker_at_from_tip: Callable[[int, Callable[[Forker[L]], Any]], Any | GetForkerError]
    on_success: SuccessForkerAction[L]
    trace: Callable[[TraceValidateEvent], None]
    block_cache: Mapping[bytes, Blk]
    num_rollbacks: int
    hdrs: Sequence[Hdr]


def validate[L](evs: ComputeLedgerEvents, args: ValidateArgs[L, Any, Any]) -> ValidateResult:
    """Roll back, then push the blocks of ``args.hdrs``, reapplying previously applied ones.

    ``args.validate_config`` is the ledger configuration; it also carries the
    ``ApplyBlock``/``GetTip`` operations (the Haskell type-class dictionary,
    :class:`vibe.cardano.storage.ledger_db.forker.ApplyBlock`).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Forker.validate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Forker.hs:299-366).
    """
    from vibe.cardano.storage.ledger_db.forker import validate as _validate

    return _validate(evs, args)


# --- Table handles and state references (V2) -------------------------------------


class LedgerTablesHandle[L](Protocol):
    """A handle on the UTxO tables of one ledger state; duplicating is O(1).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.LedgerTablesHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:88-137).
    """

    def close(self) -> None:
        """Close the handle.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.close`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:89-90).
        """
        ...

    def duplicate_with_diffs(
        self, state_before: L, state_after: L, diffs: Diff
    ) -> LedgerTablesHandle[L]:
        """Duplicate the handle and apply the diffs of one block to the copy.

        ``state_after`` plus ``diffs`` is Haskell's ``l blk DiffMK`` argument.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicateWithDiffs`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:91-102).
        """
        ...

    def duplicate(self) -> LedgerTablesHandle[L]:
        """Duplicate the handle (read-only forkers, first chain-selection handle).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.duplicate`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:103-106).
        """
        ...

    def read(self, state: L, keys: Collection[TxIn]) -> Mapping[TxIn, TxOut]:
        """Read the values of ``keys``, decoded for ``state``'s era; absent keys are omitted.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.read`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:107-109).
        """
        ...

    def read_range(
        self, state: L, start: TxIn | None, count: int
    ) -> tuple[Mapping[TxIn, TxOut], TxIn | None]:
        """Read at most ``count`` values strictly after ``start``.

        Returns them with the largest key returned, which is ``None`` if and
        only if nothing was returned (the end of the tables).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.readRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:110-125).
        """
        ...

    def read_all(self, state: L) -> Iterator[tuple[TxIn, TxOut]]:
        """Iterate over every entry, in batches (tools and snapshots only, never consensus).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.readAll`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:126-129).
        """
        ...

    def take_handle_snapshot(self, state: L, name: str) -> int | None:
        """Write the tables of snapshot ``name``; return its CRC32 if the backend has one.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.takeHandleSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:130-134).
        """
        ...

    @property
    def tables_size(self) -> int:
        """Number of entries in the tables.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.tablesSize`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:135-136).
        """
        ...


@dataclass(frozen=True, slots=True)
class StateRef[L]:
    """A full ledger state: the state without tables, and a handle on its tables.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.V2.LedgerSeq.StateRef`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/V2/LedgerSeq.hs:161-164).
    """

    state: L
    tables: LedgerTablesHandle[L]


# --- Snapshot types used by initialisation ----------------------------------------


@dataclass(frozen=True, slots=True)
class DiskSnapshot:
    """Name of a ledger snapshot: ``<ds_number>[_<ds_suffix>]``; the number is a slot.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.DiskSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:166-185).
    """

    ds_number: int
    ds_suffix: str | None


@dataclass(frozen=True, slots=True)
class MetadataFileDoesNotExist:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.MetadataFileDoesNotExist`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:270-276)."""


@dataclass(frozen=True, slots=True)
class MetadataInvalid:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.MetadataInvalid`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:270-276)."""

    reason: str


@dataclass(frozen=True, slots=True)
class MetadataBackendMismatch:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.MetadataBackendMismatch`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:270-276)."""


type MetadataErr = MetadataFileDoesNotExist | MetadataInvalid | MetadataBackendMismatch
"""Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.MetadataErr`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:270-276)."""


@dataclass(frozen=True, slots=True)
class ReadSnapshotFailed:
    """Deserialising the snapshot failed (``ReadIncrementalErr`` as text).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.ReadSnapshotFailed`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:200-210).
    """

    reason: str


@dataclass(frozen=True, slots=True)
class ReadSnapshotDataCorruption:
    """The snapshot's checksum differs from its metadata file.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.ReadSnapshotDataCorruption`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:200-210).
    """


@dataclass(frozen=True, slots=True)
class ReadMetadataError:
    """Reading the metadata file at ``path`` failed.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.ReadMetadataError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:200-210).
    """

    path: str
    error: MetadataErr


@dataclass(frozen=True, slots=True)
class ReadSnapshotIsLegacy:
    """The snapshot is in a legacy (pre-UTxO-HD) format.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.ReadSnapshotIsLegacy`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:200-210).
    """


type ReadSnapshotErr = (
    ReadSnapshotFailed | ReadSnapshotDataCorruption | ReadMetadataError | ReadSnapshotIsLegacy
)
"""Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.ReadSnapshotErr`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:200-210)."""


@dataclass(frozen=True, slots=True)
class InitFailureRead:
    """The snapshot could not be read.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.InitFailureRead`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:187-198).
    """

    error: ReadSnapshotErr


@dataclass(frozen=True, slots=True)
class InitFailureTooRecent:
    """The snapshot is ahead of the immutable tip.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.InitFailureTooRecent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:187-198).
    """

    snapshot: DiskSnapshot
    point: Point


@dataclass(frozen=True, slots=True)
class InitFailureGenesis:
    """The snapshot is of the genesis state, which is never snapshotted.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.InitFailureGenesis`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:187-198).
    """


type SnapshotFailure = InitFailureRead | InitFailureTooRecent | InitFailureGenesis
"""Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.Snapshots.SnapshotFailure`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/Snapshots.hs:187-198)."""


# --- LedgerDB ------------------------------------------------------------------------


class LedgerDB[L, Blk, Hdr](Protocol):
    """The LedgerDB record: ledger states of the volatile chain, forkers, snapshots.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.LedgerDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:290-353).
    """

    def get_volatile_tip(self) -> L:
        """The ledger state (without tables) at the volatile tip (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.getVolatileTip`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:291-292).
        """
        ...

    def get_immutable_tip(self) -> L:
        """The ledger state (without tables) at the immutable tip (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.getImmutableTip`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:293-294).
        """
        ...

    def get_past_ledger_state(self, point: Point) -> L | None:
        """The ledger state at ``point`` if the LedgerDB holds it (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.getPastLedgerState`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:295-297).
        """
        ...

    def get_header_state_history(self) -> HeaderStateHistory:
        """The header states of every ledger state in the LedgerDB (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.getHeaderStateHistory`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:298-301).
        """
        ...

    def open_forker_at_target(self, target: Target) -> Forker[L] | GetForkerError:
        """Open a forker at ``target``; the caller must close it.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.openForkerAtTarget`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:302-310).
        """
        ...

    def validate_fork(
        self,
        trace: Callable[[TraceValidateEvent], None],
        block_cache: Mapping[bytes, Blk],
        num_rollbacks: int,
        hdrs: Sequence[Hdr],
        on_success: SuccessForkerAction[L],
    ) -> ValidateResult:
        """Roll back ``num_rollbacks`` blocks, then apply the blocks of ``hdrs`` (non-empty).

        ``block_cache`` maps header hashes to blocks already in memory. On full
        success ``on_success`` runs inside the forker bracket.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.validateFork`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:311-322).
        """
        ...

    def get_prev_applied(self) -> AbstractSet[RealPoint]:
        """Points of blocks applied before (they are reapplied, not revalidated).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.getPrevApplied`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:323-324).
        """
        ...

    def garbage_collect(self, slot: int) -> None:
        """Drop states and previously-applied points older than ``slot``.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.garbageCollect`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:325-333).
        """
        ...

    def try_take_snapshot(self) -> None:
        """Enqueue a snapshot request if the snapshot policy says so; never writes.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.tryTakeSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:334-342).
        """
        ...

    @property
    def snapshot_request_queue(self) -> Any:
        """The queue ``try_take_snapshot`` fills, served by a ChainDB background thread.

        Its type is ``SnapshotRequestQueue``, defined with the snapshot policy (6.4c).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.snapshotRequestQueue`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:343-346).
        """
        ...

    def close_db(self) -> None:
        """Close the LedgerDB (idempotent; shutdown only).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.closeDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:347-352).
        """
        ...


def current_point[L](
    ldb: LedgerDB[L, Any, Any], get_tip: Callable[[L], Point] | None = None
) -> Point:
    """The point of the volatile tip: ``castPoint . getTip <$> getVolatileTip ldb``.

    ``get_tip`` is the ``GetTip l`` instance, ``ExtLedgerState``'s by default.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.currentPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:360-364).
    """
    return (get_tip or _ext_get_tip)(ldb.get_volatile_tip())


class WhereToTakeSnapshot(Enum):
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.WhereToTakeSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:366)."""

    TakeAtImmutableTip = "TakeAtImmutableTip"
    TakeAtVolatileTip = "TakeAtVolatileTip"


class TestInternals[L, Blk](Protocol):
    """Test-only operations returned next to a LedgerDB.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.TestInternals`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:368-384).
    """

    __test__ = False  # not a pytest test class

    def wipe_ledger_db(self) -> None:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.wipeLedgerDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:369)."""
        ...

    def take_snapshot_now(self, where: WhereToTakeSnapshot, suffix: str | None) -> None:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.takeSnapshotNOW`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:370)."""
        ...

    def push(self, state: L, diffs: Diff) -> None:
        """Push a state and prune to the immutable tip; previously-applied set unchanged.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.push`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:371-374).
        """
        ...

    def reapply_then_push_now(self, blk: Blk) -> None:
        """Reapply ``blk`` to the tip and prune to the immutable tip.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.reapplyThenPushNOW`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:375-379).
        """
        ...

    def truncate_snapshots(self) -> None:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.truncateSnapshots`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:380)."""
        ...

    def close_ledger_db(self) -> None:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.closeLedgerDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:381)."""
        ...

    def get_num_ledger_tables_handles(self) -> int:
        """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.getNumLedgerTablesHandles`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:382-383)."""
        ...


@dataclass(frozen=True, slots=True)
class LedgerDbCfg:
    """LedgerDB configuration: security parameter, ledger config, ledger events.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.LedgerDbCfgF`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:393-397).
    """

    ledger_db_cfg_sec_param: int
    ledger_db_cfg: Any
    ledger_db_cfg_compute_ledger_events: ComputeLedgerEvents


def config_ledger_db(config: Any, evs: ComputeLedgerEvents) -> LedgerDbCfg:
    """The LedgerDB configuration from the node's ``TopLevelConfig``.

    ``ledgerDbCfgSecParam = configSecurityParam config`` (the consensus
    protocol's ``protocolSecurityParam``: ``hardForkConsensusConfigK`` for the
    hard fork protocol, HardFork/Combinator/Protocol.hs:133; Config.hs:117-120),
    ``ledgerDbCfg = ExtLedgerCfg config``, here as the ``ExtLedgerState``
    ``ApplyBlock`` dictionary closed over it (the V2 LedgerDB takes the
    dictionary in that field), and ``evs``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.configLedgerDb`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:404-414).
    """
    from vibe.cardano.consensus.ledger.extended import ExtLedgerCfg
    from vibe.cardano.storage.ledger_db.ext_ledger import ExtLedgerApplyBlock

    return LedgerDbCfg(
        ledger_db_cfg_sec_param=config.protocol.k,
        ledger_db_cfg=ExtLedgerApplyBlock(ExtLedgerCfg(config)),
        ledger_db_cfg_compute_ledger_events=evs,
    )


class LedgerDbError(Exception):
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.LedgerDbError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:423-430)."""


class LedgerDbClosedDBError(LedgerDbError):
    """The LedgerDB is closed; carries the call stack of the failed operation.

    Haskell constructor ``ClosedDBError`` (renamed here: ``ChainDB.API`` has a
    constructor of the same name).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.ClosedDBError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:423-430).
    """


@contextmanager
def with_tip_forker[L](ldb: LedgerDB[L, Any, Any]) -> Iterator[Forker[L]]:
    """Run with a forker at the volatile tip, closing it afterwards.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.withTipForker`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:437-450).
    """
    frk = ldb.open_forker_at_target(VolatileTip())
    if isinstance(frk, (PointNotOnChain, PointTooOld)):
        raise AssertionError("Unreachable, volatile tip MUST be in the LedgerDB")
    try:
        yield frk
    finally:
        frk.forker_close()


def get_tip_statistics(ldb: LedgerDB[Any, Any, Any]) -> Statistics:
    """Statistics of the tables at the volatile tip.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.getTipStatistics`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:453-457).
    """
    with with_tip_forker(ldb) as frk:
        return frk.forker_read_statistics()


def open_read_only_forker[L](
    ldb: LedgerDB[L, Any, Any], target: Target
) -> ReadOnlyForker[L] | GetForkerError:
    """Open a read-only forker at ``target``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.openReadOnlyForker`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:459-464).
    """
    frk = ldb.open_forker_at_target(target)
    if isinstance(frk, (PointNotOnChain, PointTooOld)):
        return frk
    return read_only_forker(frk)


# --- Initialisation -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InitFromGenesis:
    """Initialised from the genesis state (outside genesis: only after corruption).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.InitFromGenesis`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:475-490).
    """


@dataclass(frozen=True, slots=True)
class InitFromSnapshot:
    """Initialised from ``snapshot``, whose tip is ``point``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.InitFromSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:475-490).
    """

    snapshot: DiskSnapshot
    point: RealPoint


@dataclass(frozen=True, slots=True)
class InitFailure:
    """``snapshot`` was skipped for ``failure``; ``log`` says what happened next.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.InitFailure`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:475-490).
    """

    snapshot: DiskSnapshot
    failure: SnapshotFailure
    log: InitLog


type InitLog = InitFromGenesis | InitFromSnapshot | InitFailure
"""How the LedgerDB was initialised. Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.InitLog`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:475-490)."""


class InitDB[DB, Blk](Protocol):
    """How a backend builds its initial database (used by ``initialize``).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.InitDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:494-508).
    """

    def init_from_genesis(self) -> DB:
        """Create the database from the genesis ledger state.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.initFromGenesis`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:495-496).
        """
        ...

    def init_from_snapshot(self, snapshot: DiskSnapshot) -> SnapshotFailure | tuple[DB, RealPoint]:
        """Create the database from ``snapshot``; return it with the snapshot's tip.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.initFromSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:497-498).
        """
        ...

    def init_reapply_block(self, cfg: LedgerDbCfg, blk: Blk, db: DB) -> DB:
        """Reapply an ImmutableDB block during replay, keeping no volatile states.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.initReapplyBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:499-501).
        """
        ...

    def current_tip(self, db: DB) -> LedgerState:
        """The ledger state at the database's tip (for tracing ledger events).

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.currentTip`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:502-503).
        """
        ...

    def mk_ledger_db(self, db: DB) -> tuple[LedgerDB[Any, Blk, Any], TestInternals[Any, Blk]]:
        """Build the LedgerDB from the initialised database.

        Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.mkLedgerDb`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:504-507).
        """
        ...


@dataclass(frozen=True, slots=True)
class ReplayStart:
    """The point a replay started from.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.ReplayStart`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:735-736).
    """

    point: Point


@dataclass(frozen=True, slots=True)
class ReplayGoal:
    """The point a replay is expected to end at (the ImmutableDB tip).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.ReplayGoal`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:738-739).
    """

    point: Point


@dataclass(frozen=True, slots=True)
class ReplayFromGenesis:
    """No usable snapshot: every ImmutableDB block is replayed on the genesis state.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.ReplayFromGenesis`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:745-756).
    """


@dataclass(frozen=True, slots=True)
class ReplayFromSnapshot:
    """``snapshot`` loaded; the blocks after ``start`` are replayed on it.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.ReplayFromSnapshot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:745-756).
    """

    snapshot: DiskSnapshot
    start: ReplayStart


@dataclass(frozen=True, slots=True)
class ReplayedBlock:
    """One ImmutableDB block was reapplied during the replay.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.ReplayedBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:762-773).
    """

    point: RealPoint
    events: Sequence[Any]
    start: ReplayStart
    goal: ReplayGoal


@dataclass(frozen=True, slots=True)
class TraceReplayStartEvent:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.TraceReplayStartEvent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:712-715), the constructor."""

    event: ReplayFromGenesis | ReplayFromSnapshot


@dataclass(frozen=True, slots=True)
class TraceReplayProgressEvent:
    """Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.TraceReplayProgressEvent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:712-715), the constructor."""

    event: ReplayedBlock


type TraceReplayEvent = TraceReplayStartEvent | TraceReplayProgressEvent
"""Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.TraceReplayEvent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:712-715)."""


def _no_ledger_events(_old: Any, _new: Any) -> Sequence[Any]:
    """``InspectLedger``'s default ``inspectLedger``: no events."""
    return ()


def initialize[DB, Blk](
    replay_tracer: Callable[[TraceReplayEvent], None],
    snap_tracer: Callable[[Any], None],
    cfg: LedgerDbCfg,
    stream: Any,
    replay_goal: Point,
    replay_goal_is_ebb: bool,
    db_iface: InitDB[DB, Blk],
    snap_manager: Any,
    *,
    inspect_ledger: Callable[[Any, Any], Sequence[Any]] = _no_ledger_events,
) -> tuple[InitLog, DB]:
    """Open the newest usable snapshot (else genesis) and replay the ImmutableDB to its tip.

    ``snap_manager`` is a :class:`~vibe.cardano.storage.ledger_db.snapshots.SnapshotManager`,
    ``stream`` an ImmutableDB ``StreamAPI``
    (:class:`vibe.cardano.storage.immutable_db.stream.StreamAPI`),
    ``replay_goal_is_ebb`` Haskell's ``IsEBB`` and ``inspect_ledger`` the
    ``InspectLedger`` instance (``inspectLedger (configLedger cfg) old new``
    on the two ``LedgerState`` s ``current_tip`` gives; the default reports
    nothing). The snapshots are tried newest first (``tryNewestFirst``):

    * ``snapshotTooRecent``: a goal at ``Origin`` makes every snapshot too
      recent; otherwise one named after a slot above the goal's (or equal to
      it when the goal is an EBB) is. It is deleted if temporary, then traced
      ``InvalidSnapshot s (InitFailureTooRecent s goal)``.
    * ``initFromSnapshot`` fails with a missing ``meta``, a ``meta`` of another
      backend or a legacy (file) snapshot: traced and skipped, **not** deleted.
    * Any other failure: deleted if temporary, *then* traced.
    * It loads: ``ReplayFromSnapshot s (ReplayStart pt)``, replay from ``pt``.
    * None left: ``ReplayFromGenesis``, ``initFromGenesis``, replay from Origin.

    The ``InitLog`` nests outer-first, as Haskell's ``acc . InitFailure s e``
    does. ``traceMarkerIO`` (GHC eventlog markers) has no counterpart.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.initialize`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:532-662).
    """
    # Snapshots.hs imports this module, so the trace type is imported here.
    from vibe.cardano.storage.ledger_db.snapshots import InvalidSnapshot

    def snapshot_too_recent(s: DiskSnapshot) -> bool:
        """``snapshotTooRecent`` (API.hs:579-584)."""
        slot = getattr(replay_goal, "slot", None)
        if slot is None:  # pointSlot replayGoal == Origin
            return True
        return s.ds_number >= slot if replay_goal_is_ebb else s.ds_number > slot

    def progress_tracer(start: Point) -> Callable[[RealPoint, Sequence[Any]], None]:
        """``decorateReplayTracerWithStart start (decorateReplayTracerWithGoal goal …)`` (API.hs:718-733)."""

        def trace(pt: RealPoint, events: Sequence[Any]) -> None:
            replay_tracer(
                TraceReplayProgressEvent(
                    ReplayedBlock(pt, events, ReplayStart(start), ReplayGoal(replay_goal))
                )
            )

        return trace

    def replay(db: DB, start: Point) -> DB:
        return replay_starting_with(
            progress_tracer(start), cfg, stream, db, start, db_iface, inspect_ledger=inspect_ledger
        )

    failures: list[tuple[DiskSnapshot, SnapshotFailure]] = []

    def logged(final: InitLog) -> InitLog:
        # ``acc``: the earlier failures wrap the later ones (outer-first).
        for s, e in reversed(failures):
            final = InitFailure(s, e, final)
        return final

    for s in snap_manager.list_snapshots():
        if snapshot_too_recent(s):
            err: SnapshotFailure = InitFailureTooRecent(s, replay_goal)
            snap_manager.delete_snapshot_if_temporary(s)
            snap_tracer(InvalidSnapshot(s, err))
            failures.append((s, err))
            continue
        res = db_iface.init_from_snapshot(s)
        if isinstance(res, tuple):
            db0, pt = res
            start = real_point_to_point(pt)
            replay_tracer(TraceReplayStartEvent(ReplayFromSnapshot(s, ReplayStart(start))))
            return logged(InitFromSnapshot(s, pt)), replay(db0, start)
        if _skipped_not_deleted(res):
            # API.hs:609-623: a missing or foreign meta, or a legacy snapshot.
            snap_tracer(InvalidSnapshot(s, res))
        else:
            # API.hs:626-630: delete (if temporary), then trace.
            snap_manager.delete_snapshot_if_temporary(s)
            snap_tracer(InvalidSnapshot(s, res))
        failures.append((s, res))
    # API.hs:590-606: out of snapshots, start at genesis.
    replay_tracer(TraceReplayStartEvent(ReplayFromGenesis()))
    db = db_iface.init_from_genesis()
    return logged(InitFromGenesis()), replay(db, ORIGIN)


def _skipped_not_deleted(err: SnapshotFailure) -> bool:
    """The failures ``initialize`` traces and skips without deleting (API.hs:609-623)."""
    if not isinstance(err, InitFailureRead):
        return False
    e = err.error
    if isinstance(e, ReadSnapshotIsLegacy):
        return True
    return isinstance(e, ReadMetadataError) and isinstance(
        e.error, (MetadataFileDoesNotExist, MetadataBackendMismatch)
    )


class StreamCorruptedError(Exception):
    """The replay's start point is not in the ImmutableDB any more.

    Haskell calls ``error`` with this text (a programming error, never caught).

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.replayStartingWith`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:686-692).
    """


def replay_starting_with[DB, Blk](
    tracer: Callable[[RealPoint, Sequence[Any]], None],
    cfg: LedgerDbCfg,
    stream: Any,
    init_db: DB,
    from_point: Point,
    db_iface: InitDB[DB, Blk],
    *,
    inspect_ledger: Callable[[Any, Any], Sequence[Any]] = _no_ledger_events,
) -> DB:
    """Reapply every ImmutableDB block after ``from_point`` on ``init_db``.

    ``streamAll stream from id initDb push``: each block goes through
    ``initReapplyBlock``, then ``inspectLedger`` of the tips before and after,
    then the ``ReplayedBlock`` trace (``tracer(point, events)``, the start
    and goal already applied by ``initialize``). A start point the stream does
    not hold raises :class:`StreamCorruptedError` with Haskell's ``error`` text.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.replayStartingWith`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:664-707).
    """
    from vibe.cardano.storage.immutable_db.stream import stream_all

    def push(blk: Blk, db: DB) -> DB:
        db2 = db_iface.init_reapply_block(cfg, blk, db)
        events = inspect_ledger(db_iface.current_tip(db), db_iface.current_tip(db2))
        tracer(block_real_point(blk), events)
        return db2

    missing = object()
    res = stream_all(stream, from_point, lambda _pt: missing, init_db, push)
    if res is missing:
        raise StreamCorruptedError(
            "Critical invariant violation: block "
            + _show_point(from_point)
            + " that was in immutable db is gone before we could open ledgerdb"
        )
    return res  # type: ignore[return-value]


def _show_point(p: Point) -> str:
    """``show`` of a ``Point blk`` for the error text (ouroboros-network ``Show (Point blk)``).

    ``Point Origin`` or ``Point (At (Block {blockPointSlot = SlotNo s,
    blockPointHash = h}))``; the hash is shown as hex here (``Show
    (HeaderHash blk)`` is the block type's).
    """
    slot = getattr(p, "slot", None)
    if slot is None:
        return "Point Origin"
    return (
        f"Point (At (Block {{blockPointSlot = SlotNo {slot}, "
        f"blockPointHash = {p.hash.hex()}}}))"  # type: ignore[union-attr]
    )


# --- Pruning ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class LedgerDbPruneAll:
    """Prune every state but the tip.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.LedgerDbPruneAll`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:778-784).
    """


@dataclass(frozen=True, slots=True)
class LedgerDbPruneBeforeSlot:
    """Prune so that no non-anchor state is older than ``slot``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.LedgerDbPruneBeforeSlot`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:778-784).
    """

    slot: int


type LedgerDbPrune = LedgerDbPruneAll | LedgerDbPruneBeforeSlot
"""Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.API.LedgerDbPrune`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/API.hs:778-784)."""
