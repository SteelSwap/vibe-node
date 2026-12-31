"""The ChainDB environment, its handle, the test ``Internal`` record and the open/copy/GC traces.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs,
cited below as ``Types.hs``), ouroboros-consensus 5.5.0.0 (88ae3dbc):
``ChainDbHandle``, ``getEnv`` and its variants, ``ChainDbState``
(:167-250), ``ChainDbEnv`` (:295-389), ``Internal`` (:412-431) and the
``TraceOpenEvent``, ``TraceCopyToImmutableDBEvent`` and ``TraceGCEvent``
constructors of ``TraceEvent`` (:808-861, :1075-1088). Plan module 6.7,
parts a and b (m7.6.7a, m7.6.7b). The chain-selection parts of the same
Haskell module (``InternalChain``, ``InvalidBlocks``, the queue, the
chain-selection traces) are
:mod:`~vibe.cardano.storage.chain_db.chain_sel_types`.

Python shape:

* :class:`ChainDbEnv` is the one record that chain selection
  (:mod:`~vibe.cardano.storage.chain_db.chain_sel`, through its
  ``ChainSelDb`` protocol), the background tasks, the queries, the followers
  and the iterators share. Its fields keep Haskell's record names
  (``cdbImmutableDB`` is ``cdb_immutable_db``).
* The ``StrictTVar`` fields read and written together (``cdbChain``,
  ``cdbTentativeHeader``, ``cdbFollowers``, ``cdbNextFollowerKey``) live in
  :attr:`ChainDbEnv.follower_env`, the followers' view, under its re-entrant
  lock; ``cdbChain`` is the
  :class:`~vibe.cardano.storage.chain_db.chain_sel_types.ChainVar` over it:
  a ``vibe.core.stm`` ``TVar`` (since m7.6.9c) committed under that lock, so
  lock-free and in-transaction reads, and ``ChainVar.wait`` for a thread
  that would ``retry``. The handle's ``varState`` is a ``vibe.core.stm``
  ``TVar`` too (:class:`ChainDbHandle`, :func:`get_env_stm`). The other TVars are
  :class:`~vibe.cardano.storage.chain_db.chain_sel_types.Var` s.
* :attr:`ChainDbEnv.iterator_env` is ``fromChainDbEnv`` (Iterator.hs:192-236)
  built once, holding ``cdbIterators`` and ``cdbNextIteratorKey``.
* ``cdbImmutableDBLock`` is a ``RAWLock`` whose only use is
  ``withWriteAccess`` in ``copyToImmutableDB`` (Background.hs:171): a
  :class:`~vibe.core.resource_registry.MaskedLock`.
* ``cdbTopLevelConfig`` is the
  :class:`~vibe.cardano.storage.chain_db.chain_sel.ChainSelConfig` (the
  block-type dictionaries chain selection reads); ``security_param`` is
  ``configSecurityParam`` of it, read once (it is static).
* The Peras databases (``cdbPerasCertDB``, ``cdbPerasVoteDB``) are absent:
  Peras is NEW in this pin and 11.2.4 runs none of it, so the Peras weight
  snapshot is always empty (plan §7.2). ``cdbLoE`` is the ``GetLoEFragment``
  action of the arguments (``LoEDisabled`` by default; M7.6.10).
"""

# Haskell counterpart: Ouroboros.Consensus.Storage.ChainDB.Impl.Types. An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.util.fuse import Fuse, new_fuse
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import MaxSlotNo, Point, PointOrOrigin
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainSelStarvation,
    ChainSelStarvationOngoing,
    Fingerprint,
    WithFingerprint,
)
from vibe.cardano.storage.chain_db.api import LOE_DISABLED, ClosedDBError, GetLoEFragment
from vibe.cardano.storage.chain_db.chain_sel_types import (
    ChainSelQueue,
    ChainVar,
    InternalChain,
    InvalidBlocks,
    Var,
    new_chain_sel_queue,
)
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv
from vibe.cardano.storage.chain_db.iterator_impl import IteratorEnv
from vibe.core import stm
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "BLOCKS_TO_ADD_SIZE",
    "CHAIN_DB_CLOSED",
    "LOE_DISABLED",
    "NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB",
    "ChainDbClosed",
    "ChainDbEnv",
    "ChainDbHandle",
    "ChainDbOpen",
    "ChainDbState",
    "ClosedDB",
    "CopiedBlockToImmutableDB",
    "Internal",
    "NoBlocksToCopyToImmutableDB",
    "OpenedDB",
    "OpenedImmutableDB",
    "OpenedLgrDB",
    "OpenedVolatileDB",
    "PerformedGC",
    "ScheduledGC",
    "StartedOpeningDB",
    "StartedOpeningImmutableDB",
    "StartedOpeningLgrDB",
    "StartedOpeningVolatileDB",
    "TraceCopyToImmutableDBEvent",
    "TraceFollowerEvent",
    "TraceGCEvent",
    "TraceImmutableDBEvent",
    "TraceIteratorEvent",
    "TraceLedgerDBEvent",
    "TraceOpenEvent",
    "TraceVolatileDBEvent",
    "get_env",
    "get_env_stm",
]

#: ``cdbsBlocksToAddSize = 10`` (Args.hs:129), the queue's default capacity.
BLOCKS_TO_ADD_SIZE = 10
#: ``cdbsGcDelay = secondsToDiffTime 60`` (Args.hs:130), picoseconds.
_GC_DELAY = 60 * 10**12
#: ``cdbsGcInterval = secondsToDiffTime 10`` (Args.hs:131), picoseconds.
_GC_INTERVAL = 10 * 10**12


# ---------------------------------------------------------------------------
# Trace events: TraceOpenEvent (Types.hs:829-861)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StartedOpeningDB:
    """Haskell: ``StartedOpeningDB`` (Types.hs:831)."""


@dataclass(frozen=True, slots=True)
class OpenedDB:
    """The ChainDB was opened: the immutable tip and the tip of the current chain.

    Haskell: ``OpenedDB (Point blk) (Point blk)`` (Types.hs:833-838).
    """

    immutable_tip: PointOrOrigin
    tip: PointOrOrigin


@dataclass(frozen=True, slots=True)
class ClosedDB:
    """The ChainDB was closed: the immutable tip and the tip of the current chain.

    Haskell: ``ClosedDB (Point blk) (Point blk)`` (Types.hs:839-844).
    """

    immutable_tip: PointOrOrigin
    tip: PointOrOrigin


@dataclass(frozen=True, slots=True)
class StartedOpeningImmutableDB:
    """Haskell: ``StartedOpeningImmutableDB`` (Types.hs:845-846)."""


@dataclass(frozen=True, slots=True)
class OpenedImmutableDB:
    """The ImmutableDB was opened: its tip and the chunk number of the tip.

    Haskell: ``OpenedImmutableDB (Point blk) ImmutableDB.ChunkNo`` (Types.hs:847-852).
    """

    immutable_tip: PointOrOrigin
    chunk: int


@dataclass(frozen=True, slots=True)
class StartedOpeningVolatileDB:
    """Haskell: ``StartedOpeningVolatileDB`` (Types.hs:853-854)."""


@dataclass(frozen=True, slots=True)
class OpenedVolatileDB:
    """The VolatileDB was opened, with the highest slot of any block in it.

    Haskell: ``OpenedVolatileDB MaxSlotNo`` (Types.hs:855-857).
    """

    max_slot: MaxSlotNo


@dataclass(frozen=True, slots=True)
class StartedOpeningLgrDB:
    """Haskell: ``StartedOpeningLgrDB`` (Types.hs:858-859)."""


@dataclass(frozen=True, slots=True)
class OpenedLgrDB:
    """Haskell: ``OpenedLgrDB`` (Types.hs:860-861)."""


@dataclass(frozen=True, slots=True)
class TraceOpenEvent:
    """``TraceEvent``'s ``TraceOpenEvent`` constructor (Types.hs:808)."""

    event: (
        StartedOpeningDB
        | OpenedDB
        | ClosedDB
        | StartedOpeningImmutableDB
        | OpenedImmutableDB
        | StartedOpeningVolatileDB
        | OpenedVolatileDB
        | StartedOpeningLgrDB
        | OpenedLgrDB
    )


@dataclass(frozen=True, slots=True)
class TraceFollowerEvent:
    """``TraceEvent``'s ``TraceFollowerEvent`` constructor (Types.hs:805): a follower's event."""

    event: Any


@dataclass(frozen=True, slots=True)
class TraceIteratorEvent:
    """``TraceEvent``'s ``TraceIteratorEvent`` constructor (Types.hs:809): an iterator's event."""

    event: Any


@dataclass(frozen=True, slots=True)
class TraceLedgerDBEvent:
    """``TraceEvent``'s ``TraceLedgerDBEvent`` constructor (Types.hs:810): a LedgerDB event.

    The ChainDB's tracer receives it once ``updateTracer`` (Args.hs:249-264)
    has set the LedgerDB's ``lgrTracer`` (m7.6.9c).
    """

    event: Any


@dataclass(frozen=True, slots=True)
class TraceImmutableDBEvent:
    """``TraceEvent``'s ``TraceImmutableDBEvent`` constructor (Types.hs:811): an ImmutableDB event."""

    event: Any


@dataclass(frozen=True, slots=True)
class TraceVolatileDBEvent:
    """``TraceEvent``'s ``TraceVolatileDBEvent`` constructor (Types.hs:812): a VolatileDB event."""

    event: Any


# ---------------------------------------------------------------------------
# Trace events: copying and GC (Types.hs:1075-1088)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CopiedBlockToImmutableDB:
    """A block was copied to the ImmutableDB.

    Haskell: ``CopiedBlockToImmutableDB (Point blk)`` (Types.hs:1076-1077).
    """

    point: Point


class NoBlocksToCopyToImmutableDB:
    """There was no block to copy (only when called by hand, as the tests do).

    Haskell: ``NoBlocksToCopyToImmutableDB`` (Types.hs:1078-1079). A singleton.
    """

    __slots__ = ()
    _instance: NoBlocksToCopyToImmutableDB | None = None

    def __new__(cls) -> NoBlocksToCopyToImmutableDB:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "NoBlocksToCopyToImmutableDB"


NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB = NoBlocksToCopyToImmutableDB()


@dataclass(frozen=True, slots=True)
class TraceCopyToImmutableDBEvent:
    """``TraceEvent``'s ``TraceCopyToImmutableDBEvent`` constructor (Types.hs:1075-1080)."""

    event: CopiedBlockToImmutableDB | NoBlocksToCopyToImmutableDB


@dataclass(frozen=True, slots=True)
class ScheduledGC:
    """A garbage collection for ``slot`` was scheduled at ``time`` (picoseconds of the monotonic clock).

    Haskell: ``ScheduledGC SlotNo Time`` (Types.hs:1083-1085).
    """

    slot: int
    time: int


@dataclass(frozen=True, slots=True)
class PerformedGC:
    """A garbage collection for ``slot`` was performed.

    Haskell: ``PerformedGC SlotNo`` (Types.hs:1086-1087).
    """

    slot: int


@dataclass(frozen=True, slots=True)
class TraceGCEvent:
    """``TraceEvent``'s ``TraceGCEvent`` constructor (Types.hs:1082-1088)."""

    event: ScheduledGC | PerformedGC


def _null_tracer(_ev: object) -> None:
    return None


# ---------------------------------------------------------------------------
# ChainDbEnv (Types.hs:295-389)
# ---------------------------------------------------------------------------


class ChainDbEnv[Blk, Hdr]:
    """The ChainDB's environment: its three databases, its in-memory chain and its threads.

    Fields, with their Haskell names (``CDB``, Types.hs:295-389):

    * ``cdb_immutable_db``, ``cdb_immutable_db_lock``, ``cdb_volatile_db``,
      ``cdb_ledger_db`` (``cdbImmutableDB``, ``cdbImmutableDBLock``,
      ``cdbVolatileDB``, ``cdbLedgerDB``);
    * ``cdb_chain`` (``cdbChain``): a ``ChainVar`` (a ``vibe.core.stm``
      ``TVar``) over the ``InternalChain``. INVARIANT: its anchor is the tip of the
      ImmutableDB, so it never holds a block that is in the ImmutableDB; it
      may be shorter than ``k`` (a short chain, a damaged VolatileDB) or
      longer (blocks not copied yet);
    * ``cdb_tentative_state`` (``cdbTentativeState``); through
      ``follower_env``, ``cdbTentativeHeader``, ``cdbFollowers`` and
      ``cdbNextFollowerKey``; through ``iterator_env``, ``cdbIterators`` and
      ``cdbNextIteratorKey``;
    * ``cdb_top_level_config`` (``cdbTopLevelConfig``) and ``security_param``
      (``configSecurityParam cdbTopLevelConfig``);
    * ``cdb_invalid`` (``cdbInvalid``): ``WithFingerprint InvalidBlocks``;
      the fingerprint changes when a hash is added, not when one is
      collected;
    * ``cdb_tracer``, ``cdb_registry``, ``cdb_gc_delay`` and
      ``cdb_gc_interval`` (picoseconds, Haskell's ``DiffTime`` resolution),
      ``cdb_kill_bg_threads`` (``cdbKillBgThreads``, a ``Var`` of the action);
    * ``cdb_chain_sel_fuse``, ``cdb_chain_sel_queue``, ``cdb_loe`` (the
      ``GetLoEFragment`` action, ``cdbLoE``, T:374-380; ChainSel calls it once per
      candidate construction),
      ``cdb_chain_sel_starvation``, ``cdb_snapshot_delay_rng`` and
      ``cdb_delay_snapshots``;
    * ``cdb_chain_sel_lock`` (vibe-only, the L0 lock of
      ``ledger_db/v2/locks.py``): chain selection runs one block at a time.

    ``security_param`` defaults to ``SecurityParam(top_level_config.k)``;
    callers without a chain-selection config (the copy/GC replay) pass it.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.ChainDbEnv``
    (Types.hs:295-389); built by ``openDBInternal`` (Impl.hs:212-290).
    """

    def __init__(
        self,
        *,
        immutable_db: Any,
        volatile_db: Any,
        ledger_db: Any,
        unnest: Callable[[Hdr], tuple[object, bytes]],
        top_level_config: Any,
        chain: InternalChain[Hdr] | None = None,
        security_param: SecurityParam | None = None,
        invalid: Var[WithFingerprint[InvalidBlocks]] | None = None,
        gc_delay: int = _GC_DELAY,
        gc_interval: int = _GC_INTERVAL,
        registry: Any = None,
        tracer: Callable[[Any], None] = _null_tracer,
        follower_tracer: Callable[[Any], None] | None = None,
        iterator_tracer: Callable[[Any], None] | None = None,
        blocks_to_add_size: int = BLOCKS_TO_ADD_SIZE,
        loe: GetLoEFragment[Any] = lambda: LOE_DISABLED,
        snapshot_delay_rng: Any = None,
        delay_snapshots: Callable[[], bool] = lambda: True,
    ) -> None:
        if chain is None:
            empty: AnchoredFragment[Any] = AnchoredFragment.empty(ANCHOR_GENESIS)
            chain = InternalChain(empty, empty)
        if security_param is None:
            security_param = SecurityParam(top_level_config.k)
        self.cdb_immutable_db = immutable_db
        self.cdb_immutable_db_lock = MaskedLock()
        self.cdb_volatile_db = volatile_db
        self.cdb_ledger_db = ledger_db
        follower_kw: dict[str, Any] = {}
        if follower_tracer is not None:
            follower_kw["tracer"] = follower_tracer
        self.follower_env: FollowerEnv[Blk, Hdr] = FollowerEnv(
            immutable_db,
            volatile_db,
            unnest=unnest,
            lock=MaskedLock(reentrant=True),
            **follower_kw,
        )
        self.cdb_chain: ChainVar[Hdr] = ChainVar(self.follower_env, chain)
        iterator_kw: dict[str, Any] = {}
        if iterator_tracer is not None:
            iterator_kw["tracer"] = iterator_tracer
        self.iterator_env: IteratorEnv[Blk] = IteratorEnv(immutable_db, volatile_db, **iterator_kw)
        pipelining = getattr(top_level_config, "pipelining", None)
        self.cdb_tentative_state: Var[Any] = Var(
            None if pipelining is None else pipelining.initial_tentative_header_state()
        )
        self.cdb_top_level_config = top_level_config
        self.security_param = security_param
        self.cdb_invalid: Var[WithFingerprint[InvalidBlocks]] = (
            Var(WithFingerprint({}, Fingerprint(0))) if invalid is None else invalid
        )
        self.cdb_tracer = tracer
        self.cdb_registry = registry
        self.cdb_gc_delay = gc_delay
        self.cdb_gc_interval = gc_interval
        self.cdb_kill_bg_threads: Var[Callable[[], None]] = Var(lambda: None)
        self.cdb_chain_sel_fuse: Fuse = new_fuse("chain selection")
        self.cdb_chain_sel_queue: ChainSelQueue = new_chain_sel_queue(blocks_to_add_size)
        self.cdb_loe = loe
        self.cdb_chain_sel_starvation: Var[ChainSelStarvation] = Var(ChainSelStarvationOngoing())
        self.cdb_chain_sel_lock = threading.Lock()
        self.cdb_snapshot_delay_rng: Var[Any] = Var(snapshot_delay_rng)
        self.cdb_delay_snapshots = delay_snapshots


# ---------------------------------------------------------------------------
# The handle (Types.hs:167-250)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ChainDbOpen[Blk, Hdr]:
    """Haskell: constructor ``ChainDbOpen !(ChainDbEnv m blk)`` of ``ChainDbState`` (Types.hs:247)."""

    env: ChainDbEnv[Blk, Hdr]


class ChainDbClosed:
    """Haskell: constructor ``ChainDbClosed`` of ``ChainDbState`` (Types.hs:248). A singleton."""

    __slots__ = ()
    _instance: ChainDbClosed | None = None

    def __new__(cls) -> ChainDbClosed:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "ChainDbClosed"


CHAIN_DB_CLOSED = ChainDbClosed()

type ChainDbState = ChainDbOpen[Any, Any] | ChainDbClosed
"""Haskell: ``data ChainDbState m blk = ChainDbOpen !(ChainDbEnv m blk) | ChainDbClosed`` (Types.hs:246-250)."""


@dataclass(frozen=True, slots=True)
class ChainDbHandle:
    """A handle to the internal ChainDB state.

    ``var_state`` is a :class:`vibe.core.stm.TVar` holding the
    :data:`ChainDbState` (since m7.6.9c), so a reader given a transaction
    reads it there, as ``getEnvSTM`` does: ``closeDB``'s write invalidates a
    transaction that read the ChainDB and wakes one blocked in ``retry``
    (which then raises ``ClosedDBError``).

    Haskell: ``newtype ChainDbHandle m blk = CDBHandle (StrictTVar m (ChainDbState m blk))`` (Types.hs:167-168).
    """

    var_state: stm.TVar


def get_env[R](h: ChainDbHandle, f: Callable[..., R], *args: Any) -> R:
    """``f env *args`` if the ChainDB is open, else raise ``ClosedDBError``.

    One function for Haskell's ``getEnv``, ``getEnv1``, ``getEnv2``,
    ``getEnvSTM``, ``getEnvSTM1`` and ``getEnvTrans2``: in Python an ``STM``
    read and an ``m`` action are both plain calls (or a coroutine ``f``,
    whose call is checked before it is awaited, as ``getEnv`` reads the
    state when the action runs).

    Haskell: ``getEnv`` (Types.hs:170-180) and its variants (:182-245).
    """
    st = h.var_state.value
    if isinstance(st, ChainDbOpen):
        return f(st.env, *args)
    raise ClosedDBError()


def get_env_stm[R](
    h: ChainDbHandle, f: Callable[..., R], tx: stm.Transaction | None, *args: Any
) -> R:
    """``getEnvSTM``: ``f env tx *args``, the handle's state read inside ``tx`` when one is given.

    ``readTVar varState`` runs in the caller's transaction, so ``closeDB``
    invalidates it, and a transaction ``retry``-ing on what ``f`` read
    (``cdbChain``) wakes at the close and raises ``ClosedDBError``. Without
    ``tx`` it is :func:`get_env` with ``tx = None`` passed to ``f``.

    Haskell: ``getEnvSTM`` (Types.hs:224-233).
    """
    st = h.var_state.value if tx is None else tx.read(h.var_state)
    if isinstance(st, ChainDbOpen):
        return f(st.env, tx, *args)
    raise ClosedDBError()


# ---------------------------------------------------------------------------
# Internal (Types.hs:412-431)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Internal:
    """Internals exposed for the tests (the q-s-m drives the ChainDB through them).

    * ``int_copy_to_immutable_db()``: copy the blocks older than ``k`` to the
      ImmutableDB and drop them from ``cdbChain``; the ImmutableDB tip's slot
      (``ORIGIN`` or an ``int``);
    * ``int_garbage_collect(slot)``: the VolatileDB, ``cdbInvalid`` and the
      LedgerDB below ``slot``;
    * ``int_try_take_snapshot()``: the LedgerDB's ``tryTakeSnapshot``, then
      the request it enqueued (if any) served at once, without a copy to the
      ImmutableDB or a delay (``tryServeSnapshotRequestNow``, m7.6.7c);
    * ``int_add_block_runner()``: the chain-selection loop, never returns;
      run it in a thread of its own;
    * ``int_kill_bg_threads``: the ``Var`` of the action that kills the
      background threads.

    Haskell: ``data Internal m blk`` (Types.hs:412-431).
    """

    int_copy_to_immutable_db: Callable[[], Any]
    int_garbage_collect: Callable[[int], None]
    int_try_take_snapshot: Callable[[], None]
    int_add_block_runner: Callable[[], Any]
    int_kill_bg_threads: Var[Callable[[], None]]
