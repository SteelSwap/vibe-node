"""ChainDB contract: the ``ChainDB`` record, ``AddBlockPromise`` and their types.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:12-92),
and ``ChainDB.API.Types.InvalidBlockPunishment``. Plan module 6.1 (M7 rework §2.2).

The ``ChainDB`` record is copied field by field, in Haskell order, names in
``snake_case`` (``addBlockAsync`` → ``add_block_async``). The Peras fields
(``getPerasWeightSnapshot`` … ``getTimeResolutionContextHandle``,
API.hs:454-500) are NEW (plan §7.2) and absent. The Limit on Eagerness types
(``LoE``, ``GetLoEFragment``) are here since M7.6.10 (Genesis mode,
docs/development/genesis-mode.md). ``Follower`` and ``ChainType`` live in
:mod:`~vibe.cardano.storage.chain_db.follower`, ``Iterator`` and
``UnknownRange`` in :mod:`~vibe.cardano.storage.chain_db.iterator`.

Haskell's effect types map to Python as follows (the same rule for every
contract of this system):

- ``STM m a`` that only reads (``getCurrentChain``, ``getTipPoint``): a plain
  method that returns a consistent snapshot and never blocks.
- ``STM m a`` that waits (``blockProcessed``) and every ``m a``
  (``addBlockAsync``, ``stream``): an ``async`` method, except the fields that
  only open or read LedgerDB forkers (``allocInRegistryReadOnlyForkerAtPoint``,
  ``openReadOnlyForkerAtPoint``, ``withReadOnlyForkerAtPoint``,
  ``getStatistics``): the LedgerDB is synchronous and thread-safe (decision
  C2, 2026-12-22), so they are plain methods, and async callers use
  ``asyncio.to_thread`` for the reads.
- A continuation-passing bracket (``withReadOnlyForkerAtPoint``): a
  ``contextlib`` context manager.

``Blk`` and ``Hdr`` stand for ``blk`` and ``Header blk``; ``HeaderHash blk``
is ``bytes``.

Contract module: imports only the standard library and other contract modules.
Implementation: plan modules 6.5 (followers, iterators), 6.6 (ChainSel,
``add_block_async``), 6.7 (``openDB``, background tasks, queries) and 6.9
(cutover of the running node).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Protocol

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.chain_db.follower import ChainType, Follower
from vibe.cardano.storage.chain_db.iterator import Iterator, UnknownRange
from vibe.cardano.storage.ledger_db.api import GetForkerError, ReadOnlyForker, Statistics, Target

__haskell_api__ = "Ouroboros.Consensus.Storage.ChainDB.API"

# --- Consumed contract types (see ledger_db/api.py for the convention) -------
type Point = Any  # vibe.cardano.network.block.Point (m7.7.0)
type Transaction = Any  # vibe.core.stm.Transaction (the cdbChain readers' optional tx, m7.6.9c)
type Tip = Any  # vibe.cardano.network.block.Tip (m7.7.0)
type MaxSlotNo = Any  # vibe.cardano.network.block.MaxSlotNo (m7.7.0)
type AnchoredFragment[H] = Any  # vibe.cardano.network.anchored_fragment (m7.7.0)
type WithFingerprint[A] = Any  # vibe.cardano.network.blockfetch.consensus_interface (m7.7.0)
type ChainSelStarvation = Any  # vibe.cardano.network.blockfetch.consensus_interface (m7.7.0)
type BlockComponent[B] = Any  # Ouroboros.Consensus.Storage.Common (m7.2.0)
type StreamFrom = Any  # Ouroboros.Consensus.Storage.Common (m7.2.0)
type StreamTo = Any  # Ouroboros.Consensus.Storage.Common (m7.2.0)
type SeekBlockError = Any  # vibe.cardano.storage.immutable_db.api (m7.2.0)
type FsError = Any  # vibe.cardano.storage.fs.api (m7.2.0)
type HeaderStateHistory = Any  # vibe.cardano.consensus.header_validation (m7.3.0a)
type HeaderWithTime[H] = Any  # vibe.cardano.consensus.header_validation (m7.3.0a)
type ExtLedgerState = Any  # vibe.cardano.consensus.ledger.extended (m7.3.0b)
type ExtValidationError = Any  # vibe.cardano.consensus.ledger.extended (m7.3.0b)
type ResourceRegistry = Any  # vibe.core.resource_registry (m7.8.0b)
type ResourceKey = Any  # vibe.core.resource_registry (m7.8.0b)

__all__ = [
    "AddBlockPromise",
    "AddBlockResult",
    "ChainDB",
    "ChainDbError",
    "ChainDbFailure",
    "ChainDbMissingBlock",
    "ChainSelectionPromise",
    "ChainType",
    "ClosedDBError",
    "ClosedFollowerError",
    "FailedToAddBlock",
    "GetLoEFragment",
    "InvalidBlockPunishment",
    "InvalidIteratorRange",
    "Invalidity",
    "LgrDbFailure",
    "LoE",
    "LoEDisabled",
    "LoEEnabled",
    "PeerSentAnInvalidBlockException",
    "SuccesfullyAddedBlock",
    "WithPoint",
    "add_block",
    "add_block_",
    "add_block_wait_written_to_disk",
    "branch",
    "from_chain",
    "get_current_tip",
    "get_point",
    "get_serialised_block_with_point",
    "get_serialised_header_with_point",
    "get_tip_block_no",
    "mk_punish_this_thread",
    "no_punishment",
    "stream_all",
    "stream_from",
    "to_chain",
    "trigger_chain_selection",
    "trigger_chain_selection_async",
]


# --- Invalid block punishment ------------------------------------------------------


class Invalidity(Enum):
    """Is the added block itself invalid, or is its prefix invalid?

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment.Invalidity`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:26-29).
    """

    BlockItself = "BlockItself"
    BlockPrefix = "BlockPrefix"


class InvalidBlockPunishment(Protocol):
    """What chain selection does to the block's sender when it finds the block invalid.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment.InvalidBlockPunishment`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:31-42).
    """

    async def enact(self, invalidity: Invalidity) -> None:
        """Carry out the punishment.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment.enact`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:37-39).
        """
        ...


class _Punishment:
    """A punishment from a coroutine function (the ``InvalidBlockPunishment`` constructor)."""

    __slots__ = ("_enact",)

    def __init__(self, enact: Callable[[Invalidity], Any]) -> None:
        self._enact = enact

    async def enact(self, invalidity: Invalidity) -> None:
        await self._enact(invalidity)


async def _no_op(_invalidity: Invalidity) -> None:
    return None


def no_punishment() -> InvalidBlockPunishment:
    """A punishment that does nothing (forged and replayed blocks).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment.noPunishment`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:44-46).
    """
    return _Punishment(_no_op)


def branch(f: Callable[[Invalidity], InvalidBlockPunishment]) -> InvalidBlockPunishment:
    """Choose the punishment by the kind of invalidity.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment.branch`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:89-92).
    """

    async def _enact(invalidity: Invalidity) -> None:
        await f(invalidity).enact(invalidity)

    return _Punishment(_enact)


class PeerSentAnInvalidBlockException(Exception):
    """Raised in the sending peer's thread by :func:`mk_punish_this_thread`.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment.PeerSentAnInvalidBlockException`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:58-62).
    """


def mk_punish_this_thread() -> InvalidBlockPunishment:
    """A punishment that kills the calling (peer) thread.

    The calling thread is taken now (``myThreadId``); enacting throws a
    new :class:`PeerSentAnInvalidBlockException` to that thread
    (``throwTo``), whichever thread enacts it (the chain-selection thread).
    The throw is the resource registry's asynchronous exception
    (``vibe.core.resource_registry``, m7.8.16): it honours that module's
    masks, and a throw to the calling thread itself raises at once, as in
    GHC. The handle pins the thread, not its OS ident
    (``vibe.core.resource_registry.ThreadId``, M7.7.12f core-A): a throw
    after the thread has ended does nothing, as GHC's ``throwTo`` to a
    finished thread, even when CPython has given the ident to a new thread
    by then (survey row 1). The caller must be a registry thread, as the
    node's block fetch client is (``my_thread_id`` raises
    ``AssertionError`` otherwise). The whole thread is the target, as
    Haskell's peer threads are; a caller on an asyncio event loop shared
    with other peers must therefore run its block fetch client in a thread
    of its own.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.Types.InvalidBlockPunishment.mkPunishThisThread`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:48-53).
    """
    # Lazy: a contract imports only the standard library and contracts at import time.
    from vibe.core.resource_registry import my_thread_id

    tid = my_thread_id()

    async def _enact(_invalidity: Invalidity) -> None:
        tid.throw_to(PeerSentAnInvalidBlockException())

    return _Punishment(_enact)


# --- Adding a block ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SuccesfullyAddedBlock:
    """Chain selection ran for the block; ``point`` is the tip afterwards.

    The spelling is Haskell's.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.SuccesfullyAddedBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:583-586).
    """

    point: Point


@dataclass(frozen=True, slots=True)
class FailedToAddBlock:
    """The block could not be processed (for example the ChainDB closed).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.FailedToAddBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:583-586).
    """

    reason: str


type AddBlockResult = SuccesfullyAddedBlock | FailedToAddBlock
"""Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.AddBlockResult`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:583-586)."""


class AddBlockPromise(Protocol):
    """Handles to wait on a block given to ``add_block_async``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.AddBlockPromise`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:542-563).
    """

    async def block_written_to_disk(self) -> bool:
        """Wait until the block is in the VolatileDB (``False``: ignored, e.g. older than k).

        Once this returns ``True``, ``get_is_fetched`` is true for the block.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.blockWrittenToDisk`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:543-555).
        """
        ...

    async def block_processed(self) -> AddBlockResult:
        """Wait until the block is written and chain selection has run for it.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.blockProcessed`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:556-563).
        """
        ...


class ChainSelectionPromise(Protocol):
    """Wait for a chain-selection run triggered by ``chain_sel_async``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ChainSelectionPromise`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:622-627).
    """

    async def wait_chain_selection_promise(self) -> None:
        """Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.waitChainSelectionPromise`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:622-627)."""
        ...


# --- The Limit on Eagerness (M7.6.10) -----------------------------------------------


@dataclass(frozen=True, slots=True)
class LoEDisabled:
    """The LoE is off: chain selection does not hold the selection back.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.LoEDisabled``, a constructor of ``data LoE a`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1141-1147).
    """


@dataclass(frozen=True, slots=True)
class LoEEnabled[A]:
    """The LoE is on, with its value (the LoE fragment, or ``None`` for ``LoE ()``).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.LoEEnabled``, a constructor of ``data LoE a`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1141-1147).
    """

    value: A


type LoE[A] = LoEDisabled | LoEEnabled[A]
"""Whether the Limit on Eagerness is on, and its value: isomorphic to ``Maybe a``.

The LoE tip is the youngest header on every candidate fragment; the LoE keeps
the selection on the LoE tip's chain and at most ``k`` blocks past it. The
Genesis Density Disconnector resolves the stalls it causes.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.LoE`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1141-1147).
"""

#: ``LoEDisabled``, the one value; ``defaultSpecificArgs`` (Args.hs:126-139) makes it the default.
LOE_DISABLED = LoEDisabled()

type GetLoEFragment[H] = Callable[[], LoE[AnchoredFragment[HeaderWithTime[H]]]]
"""The action that reads the current LoE fragment, anchored at a recent immutable point.

Python shape: a function the chain-selection thread calls; it must not block.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.GetLoEFragment`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1149-1152).
"""


@dataclass(frozen=True, slots=True)
class WithPoint[B]:
    """A block component together with the point of its block.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.WithPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:757-760).
    """

    without_point: B
    point: Point


# --- Errors -------------------------------------------------------------------------


class ChainDbFailure(Exception):
    """A disk failure; every one triggers the same recovery on the next start.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ChainDbFailure`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1057-1063).
    """


class LgrDbFailure(ChainDbFailure):
    """The LedgerDB hit a file-system error (``args[0]`` is the ``FsError``).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.LgrDbFailure`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1058-1059).
    """

    def __init__(self, fs_error: FsError) -> None:
        super().__init__(fs_error)
        self.fs_error = fs_error


class ChainDbMissingBlock(ChainDbFailure):
    """A block that must exist is missing (``args[0]`` is its ``RealPoint``).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ChainDbMissingBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1060-1063).
    """

    def __init__(self, point: RealPoint) -> None:
        super().__init__(point)
        self.point = point


class ChainDbError(Exception):
    """Incorrect use of the ChainDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ChainDbError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1086-1104).
    """


class ClosedDBError(ChainDbError):
    """The ChainDB is closed (any call but ``is_open`` and ``close_db``).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ClosedDBError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1087-1092).
    """


class ClosedFollowerError(ChainDbError):
    """The follower is closed (any call but ``follower_close``).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ClosedFollowerError`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1093-1097).
    """


class InvalidIteratorRange(ChainDbError):
    """No chain or fork satisfies the bounds given to ``stream``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.InvalidIteratorRange`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:1098-1104).
    """

    def __init__(self, stream_from: StreamFrom, stream_to: StreamTo) -> None:
        super().__init__(stream_from, stream_to)
        self.stream_from = stream_from
        self.stream_to = stream_to


# --- ChainDB ----------------------------------------------------------------------------


class ChainDB[Blk, Hdr](Protocol):
    """The chain database: chain selection over ImmutableDB + VolatileDB + LedgerDB.

    The readers of ``cdbChain`` (``get_current_chain``,
    ``get_current_chain_with_time``, ``get_tip_point``, ``get_max_slot_no``)
    take an optional ``vibe.core.stm`` transaction: given one, they read in
    it, as Haskell's ``STM`` fields are read inside the caller's
    ``atomically`` (block fetch's ``defaultChainDbView``); without one they
    read the committed value (since m7.6.9c). The other ``STM`` readers stay
    plain calls.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.ChainDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:179-522).
    """

    async def add_block_async(self, punish: InvalidBlockPunishment, blk: Blk) -> AddBlockPromise:
        """Queue ``blk`` for chain selection; returns at once unless the queue is full.

        The block is not assumed valid, and need not end up on the chain.
        PRECONDITION: the block is not from the future.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.addBlockAsync`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:180-204).
        """
        ...

    async def chain_sel_async(self) -> ChainSelectionPromise:
        """Trigger reprocessing of blocks postponed by the LoE (a no-op without LoE).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.chainSelAsync`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:205-206).
        """
        ...

    def get_current_chain(self, tx: Transaction | None = None) -> AnchoredFragment[Hdr]:
        """The last k headers of the selected chain, anchored k blocks back (STM read).

        Shorter near genesis or after VolatileDB data loss (then anchored at the
        ImmutableDB tip).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getCurrentChain`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:207-240).
        """
        ...

    def get_current_chain_with_time(
        self, tx: Transaction | None = None
    ) -> AnchoredFragment[HeaderWithTime[Hdr]]:
        """``get_current_chain`` with each header's slot onset time (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getCurrentChainWithTime`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:241-247).
        """
        ...

    def get_current_ledger(self) -> ExtLedgerState:
        """The ledger state at the tip of the selected chain (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getCurrentLedger`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:248-249).
        """
        ...

    def get_immutable_ledger(self) -> ExtLedgerState:
        """The ledger state at the immutable tip, typically k blocks back (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getImmutableLedger`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:250-251).
        """
        ...

    def get_past_ledger(self, point: Point) -> ExtLedgerState | None:
        """The ledger state at ``point`` if it is among the last k of the chain (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getPastLedger`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:252-257).
        """
        ...

    def get_header_state_history(self) -> HeaderStateHistory:
        """Header states of the last k blocks of the selected chain (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getHeaderStateHistory`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:258-260).
        """
        ...

    def alloc_in_registry_read_only_forker_at_point(
        self, target: Target, registry: ResourceRegistry
    ) -> GetForkerError | tuple[ResourceKey, ReadOnlyForker[ExtLedgerState]]:
        """Open a read-only forker at ``target``, owned by ``registry`` (LocalStateQuery).

        On ``PointNotOnChain``/``PointTooOld`` the registry key is released at
        once and the error returned. Call it on the registry's owner thread
        (the LocalStateQuery loop): opening is a read lock plus an O(1)
        duplicate, never I/O.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.allocInRegistryReadOnlyForkerAtPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:261-269).
        """
        ...

    def open_read_only_forker_at_point(
        self, target: Target
    ) -> GetForkerError | ReadOnlyForker[ExtLedgerState]:
        """Open an untracked read-only forker at ``target`` (mempool).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.openReadOnlyForkerAtPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:270-277).
        """
        ...

    def with_read_only_forker_at_point(
        self, target: Target
    ) -> AbstractContextManager[GetForkerError | ReadOnlyForker[ExtLedgerState]]:
        """Run a block with a read-only forker at ``target``, closed on exit (forging).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.withReadOnlyForkerAtPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:278-286).
        """
        ...

    async def get_tip_block(self) -> Blk | None:
        """The block at the tip, or ``None`` if the ChainDB is empty.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getTipBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:287-290).
        """
        ...

    async def get_tip_header(self) -> Hdr | None:
        """The header at the tip (usually in memory), or ``None`` if empty.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getTipHeader`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:291-298).
        """
        ...

    def get_tip_point(self, tx: Transaction | None = None) -> Point:
        """The tip point; genesis if empty, the ImmutableDB tip after data loss (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getTipPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:299-304).
        """
        ...

    async def get_block_component[B](
        self, component: BlockComponent[B], point: RealPoint
    ) -> B | None:
        """The given component of the block at ``point``, or ``None`` if there is none.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getBlockComponent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:305-311).
        """
        ...

    def get_is_fetched(self) -> Callable[[Point], bool]:
        """Membership test for recent blocks, queued ones included (STM read).

        Reliable only up to k blocks from the tip.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getIsFetched`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:312-319).
        """
        ...

    def get_is_valid(self) -> Callable[[RealPoint], bool | None]:
        """Known validity of VolatileDB blocks; ``None`` if unknown or not volatile (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getIsValid`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:320-337).
        """
        ...

    def get_max_slot_no(self, tx: Transaction | None = None) -> MaxSlotNo:
        """The highest slot stored, on any fork or queued (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getMaxSlotNo`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:338-344).
        """
        ...

    async def stream[B](
        self,
        registry: ResourceRegistry,
        component: BlockComponent[B],
        stream_from: StreamFrom,
        stream_to: StreamTo,
    ) -> UnknownRange | Iterator[B]:
        """Stream a fixed range across the ImmutableDB and the VolatileDB.

        The path must be unbroken when the iterator opens; a fork older than k
        gives ``UnknownRange``; nonsensical bounds raise ``InvalidIteratorRange``.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.stream`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:345-396).
        """
        ...

    async def new_follower[B](
        self, registry: ResourceRegistry, chain_type: ChainType, component: BlockComponent[B]
    ) -> Follower[B]:
        """A follower of the current chain, starting at genesis.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.newFollower`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:397-419).
        """
        ...

    def get_is_invalid_block(
        self,
    ) -> WithFingerprint[Callable[[bytes], ExtValidationError | None]]:
        """Known-invalid test by header hash; the fingerprint changes per new invalid block.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getIsInvalidBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:420-447).
        """
        ...

    def get_chain_sel_starvation(self) -> ChainSelStarvation:
        """Whether ChainSel is starved, or when it last stopped being (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getChainSelStarvation`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:448-450).
        """
        ...

    def get_statistics(self) -> Statistics:
        """LedgerDB statistics (number of table entries).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getStatistics`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:451-453).
        """
        ...

    async def wait_for_immutable_block(self, point: RealPoint) -> SeekBlockError | RealPoint:
        """Wait until the immutable tip reaches ``point``'s slot; return the block there or next.

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.waitForImmutableBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:503-515).
        """
        ...

    async def close_db(self) -> None:
        """Close the ChainDB (idempotent; shutdown only).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.closeDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:516-521).
        """
        ...

    def is_open(self) -> bool:
        """Whether the database is open (STM read).

        Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.isOpen`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:522-526).
        """
        ...


def get_current_tip(chain_db: ChainDB[Any, Any]) -> Tip:
    """The tip of the current chain: the head anchor of ``get_current_chain`` (STM read).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getCurrentTip`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:528-531).
    """
    # ``fmap (AF.anchorToTip . AF.headAnchor) . getCurrentChain``: an empty
    # chain anchored at genesis is ``TipGenesis``, never a zero-hash point.
    from vibe.cardano.network.anchored_fragment import anchor_to_tip

    return anchor_to_tip(chain_db.get_current_chain().head_anchor())


def get_tip_block_no(chain_db: ChainDB[Any, Any]) -> int | None:
    """The block number of ``get_current_tip``; ``None`` is ``Origin`` (STM read).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getTipBlockNo`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:533-536).
    """
    raise NotImplementedError("needs the m7.7.0 Tip contract (plan module 6.2)")


async def add_block_wait_written_to_disk(
    chain_db: ChainDB[Any, Any], punish: InvalidBlockPunishment, blk: Any
) -> bool:
    """Add a block and wait until it is written to disk.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.addBlockWaitWrittenToDisk`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:590-593).
    """
    promise = await chain_db.add_block_async(punish, blk)
    return await promise.block_written_to_disk()


async def add_block(
    chain_db: ChainDB[Any, Any], punish: InvalidBlockPunishment, blk: Any
) -> AddBlockResult:
    """Add a block and wait until chain selection has processed it.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.addBlock`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:602-605).
    """
    promise = await chain_db.add_block_async(punish, blk)
    return await promise.block_processed()


async def add_block_(
    chain_db: ChainDB[Any, Any], punish: InvalidBlockPunishment, blk: Any
) -> None:
    """``add_block`` without the result (test support).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.addBlock_`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:607-612).
    """
    await add_block(chain_db, punish, blk)


async def trigger_chain_selection_async(chain_db: ChainDB[Any, Any]) -> ChainSelectionPromise:
    """Alias of ``chain_sel_async``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.triggerChainSelectionAsync`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:614-617).
    """
    return await chain_db.chain_sel_async()


async def trigger_chain_selection(chain_db: ChainDB[Any, Any]) -> None:
    """Trigger chain selection and wait until it has run.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.triggerChainSelection`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:631-633).
    """
    promise = await chain_db.chain_sel_async()
    await promise.wait_chain_selection_promise()


# --- Block components with their point, streaming helpers, test support -------


def get_point() -> BlockComponent[Point]:
    """The block component that is the block's point (slot and hash).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:765-766).
    """
    raise NotImplementedError("needs the m7.2.0 BlockComponent contract (plan module 6.5)")


def get_serialised_block_with_point() -> BlockComponent[WithPoint[Any]]:
    """The raw block bytes with the block's point (BlockFetch and local chain-sync servers).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getSerialisedBlockWithPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:768-771):
    ``WithPoint <$> (Serialised <$> GetRawBlock) <*> getPoint``, with
    ``getPoint = BlockPoint <$> GetSlot <*> GetHash`` (API.hs:765-766).
    ``Serialised blk`` is the raw bytes themselves (m7.8.14a).
    """
    from vibe.cardano.network.block import Point as _Point
    from vibe.cardano.storage.immutable_db.api import BlockComponent as _Component
    from vibe.cardano.storage.immutable_db.api import GetApply, GetPure

    block_point = GetApply(
        GetApply(GetPure(lambda s: lambda h: _Point(slot=s, hash=h)), _Component.GET_SLOT),
        _Component.GET_HASH,
    )
    return GetApply(
        GetApply(GetPure(lambda raw: lambda p: WithPoint(raw, p)), _Component.GET_RAW_BLOCK),
        block_point,
    )


def get_serialised_header_with_point() -> BlockComponent[WithPoint[Any]]:
    """The nested-context raw header with the block's point (N2N chain-sync server).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.getSerialisedHeaderWithPoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:779-782).
    """
    raise NotImplementedError("needs the m7.2.0 BlockComponent contract (plan module 6.5)")


async def stream_all[B](
    chain_db: ChainDB[Any, Any], registry: ResourceRegistry, component: BlockComponent[B]
) -> Iterator[B]:
    """Stream every block of the current chain (empty iterator for an empty ChainDB).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.streamAll`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:907-913).
    """
    raise NotImplementedError("needs the m7.2.0 StreamFrom contract (plan module 6.5)")


async def stream_from[B](
    stream_from: StreamFrom,
    chain_db: ChainDB[Any, Any],
    registry: ResourceRegistry,
    component: BlockComponent[B],
) -> Iterator[B]:
    """Stream from ``stream_from`` to the current tip; an empty ChainDB gives an empty iterator.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.streamFrom`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:928-949).
    """
    raise NotImplementedError("needs the m7.2.0 StreamFrom contract (plan module 6.5)")


async def to_chain(chain_db: ChainDB[Any, Any]) -> Any:
    """The current chain as a ``Chain`` of blocks (test support).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.toChain`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:788-802).
    """
    raise NotImplementedError("needs the m7.7.0 Chain type (plan module 6.5)")


async def from_chain(open_db: Callable[[], Any], chain: Any) -> ChainDB[Any, Any]:
    """Open a ChainDB and add every block of ``chain``, oldest first (test support).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.API.fromChain`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/API.hs:804-813).
    """
    raise NotImplementedError("needs the m7.7.0 Chain type (plan module 6.5)")
