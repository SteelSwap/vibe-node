"""The ChainDB environment, its in-memory chain and the invalid-block map.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs,
cited below as ``Types.hs``): ``InternalChain`` and ``checkInternalChain``
(:263-293), ``ChainDbEnv`` (:295-389), ``InvalidBlocks`` and
``InvalidBlockInfo`` (:545-560), and the ``TraceCopyToImmutableDBEvent`` and
``TraceGCEvent`` constructors of ``TraceEvent`` (:1075-1088). Plan module 6.7,
part a (m7.6.7a).

Python shape:

* ``ChainDbEnv`` is one mutable record shared by every ChainDB thread. The
  ``StrictTVar`` fields that are read and written together (``cdbChain``,
  ``cdbTentativeHeader``, ``cdbFollowers``, ``cdbNextFollowerKey``,
  ``cdbInvalid``) are attributes guarded by :attr:`ChainDbEnv.lock`, one
  re-entrant lock standing in for their ``atomically`` blocks, as
  :class:`~vibe.cardano.storage.chain_db.follower_impl.FollowerEnv` already
  does. Waiting on them (``check`` / ``retry``) is
  :meth:`ChainDbEnv.wait_chain` (a ``threading.Condition`` over the same
  lock) for threads, and the follower waiters for coroutines.
* The followers' and the iterators' environments are views of this record:
  :attr:`ChainDbEnv.follower_env` shares the lock, the ImmutableDB and
  VolatileDB handles and holds ``icWithoutTime`` of ``cdbChain`` (the one
  copy of it), and :attr:`ChainDbEnv.iterator_env` is ``fromChainDbEnv``
  (Iterator.hs:192-236) built once, holding ``cdbIterators`` and
  ``cdbNextIteratorKey``. Write ``cdbChain`` only with
  :meth:`ChainDbEnv.write_chain`, which keeps both halves of the
  ``InternalChain`` and every waiter in step.
* ``cdbImmutableDBLock`` is a ``RAWLock`` in Haskell; its only use is
  ``withWriteAccess`` in ``copyToImmutableDB`` (Background.hs:171), so it is a
  :class:`~vibe.core.resource_registry.MaskedLock` (acquire and release
  masked, as ``generalBracket`` does).
* The fields that belong to chain selection (``cdbTentativeState``,
  ``cdbChainSelFuse``, ``cdbChainSelQueue``, ``cdbLoE``,
  ``cdbChainSelStarvation``) and to the snapshot runner
  (``cdbSnapshotDelayRNG``, ``cdbDelaySnapshots``) are plain attributes that
  plan modules 6.6 and 6.7b fill; ``chain_sel_queue`` is ``None`` (an empty
  queue) until then. The Peras databases (``cdbPerasCertDB``,
  ``cdbPerasVoteDB``) are absent: Peras is NEW in this pin and 11.2.4 runs
  none of it, so the Peras weight snapshot is always empty (plan §7.2).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.header_validation import HeaderWithTime
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import Point, PointOrOrigin
from vibe.cardano.network.blockfetch.consensus_interface import (
    Fingerprint,
    WithFingerprint,
)
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv
from vibe.cardano.storage.chain_db.iterator_impl import IteratorEnv
from vibe.cardano.storage.immutable_db.api import ImmutableDB
from vibe.cardano.storage.volatile_db.api import VolatileDB
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "ChainDbEnv",
    "CopiedBlockToImmutableDB",
    "InternalChain",
    "InvalidBlockInfo",
    "InvalidBlocks",
    "NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB",
    "NoBlocksToCopyToImmutableDB",
    "PerformedGC",
    "ScheduledGC",
    "TraceCopyToImmutableDBEvent",
    "TraceGCEvent",
    "check_internal_chain",
]


# ---------------------------------------------------------------------------
# InternalChain (Types.hs:251-293)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InternalChain[Hdr]:
    """The current chain, without and with slot times, kept exactly in parallel.

    INVARIANT: ``with_time`` mapped through ``hwt_header`` is ``without_time``
    (:func:`check_internal_chain`).

    Haskell: ``InternalChain { icWithoutTime, icWithTime }`` (Types.hs:251-267).
    """

    without_time: AnchoredFragment[Hdr]
    with_time: AnchoredFragment[HeaderWithTime[Hdr]]


def _point_of(h: Any) -> Point:
    f = h.get_header_fields()
    return Point(slot=f.slot, hash=f.hash)


def check_internal_chain(ic: InternalChain[Any]) -> str | None:
    """``None`` when both fragments have the same anchor point and the same header points.

    Haskell: ``checkInternalChain`` (Types.hs:271-293): it compares
    ``(castPoint (anchorPoint af), headerPoint <$> toNewestFirst af)`` of the
    two fragments and returns the message below when they differ.
    """

    def cnv(
        af: AnchoredFragment[Any], f: Callable[[Any], Any]
    ) -> tuple[PointOrOrigin, list[Point]]:
        return af.anchor_point(), [_point_of(f(h)) for h in af.to_newest_first()]

    cur = cnv(ic.without_time, lambda h: h)
    with_time = cnv(ic.with_time, lambda h: h.hwt_header)
    if cur == with_time:
        return None
    return "\n".join(
        ["cdbChain and cdbChainWithTime were out of sync:", repr(cur), repr(with_time), ""]
    )


# ---------------------------------------------------------------------------
# Invalid blocks (Types.hs:539-560)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InvalidBlockInfo:
    """Why a block is invalid, and its slot (so that a GC at a slot can forget it).

    Haskell: ``InvalidBlockInfo { invalidBlockReason, invalidBlockSlotNo }`` (Types.hs:551-555).
    """

    invalid_block_reason: Any
    invalid_block_slot_no: int


type InvalidBlocks = dict[bytes, InvalidBlockInfo]
"""Haskell: ``type InvalidBlocks blk = Map (HeaderHash blk) (InvalidBlockInfo blk)`` (Types.hs:545).

A ``dict`` that is never mutated in place: every change writes a new one
into ``ChainDbEnv.invalid``, as a ``Map`` in a ``StrictTVar`` is replaced.
"""


# ---------------------------------------------------------------------------
# Trace events (Types.hs:1075-1088)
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

    Fields, by their Haskell names (``CDB``, Types.hs:295-389):

    * ``immutable_db`` (``cdbImmutableDB``), ``immutable_db_lock``
      (``cdbImmutableDBLock``), ``volatile_db`` (``cdbVolatileDB``),
      ``ledger_db`` (``cdbLedgerDB``);
    * ``chain`` (``cdbChain``): an :class:`InternalChain`. INVARIANT: its
      anchor is the tip of the ImmutableDB, so it never holds a block that
      is in the ImmutableDB; it may be shorter than ``k`` (a short chain, a
      damaged VolatileDB) or longer (blocks not copied yet);
    * ``tentative_state`` (``cdbTentativeState``) and, through
      ``follower_env``, ``cdbTentativeHeader``, ``cdbFollowers`` and
      ``cdbNextFollowerKey``; through ``iterator_env``, ``cdbIterators`` and
      ``cdbNextIteratorKey``;
    * ``top_level_config`` (``cdbTopLevelConfig``) and ``security_param``
      (``configSecurityParam cdbTopLevelConfig``, read once: it is static);
    * ``invalid`` (``cdbInvalid``): ``WithFingerprint InvalidBlocks``; the
      fingerprint changes when a hash is added, not when one is collected;
    * ``tracer`` (``cdbTracer``), ``registry`` (``cdbRegistry``),
      ``gc_delay`` and ``gc_interval`` (``cdbGcDelay``, ``cdbGcInterval``, in
      picoseconds, Haskell's ``DiffTime`` resolution), ``kill_bg_threads``
      (``cdbKillBgThreads``);
    * ``chain_sel_fuse``, ``chain_sel_queue``, ``loe``,
      ``chain_sel_starvation``, ``snapshot_delay_rng`` and
      ``delay_snapshots``: chain selection's and the snapshot runner's, set
      by plan modules 6.6 and 6.7b.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.ChainDbEnv``
    (Types.hs:295-389); built by ``openDBInternal`` (Impl.hs:212-290).
    """

    def __init__(
        self,
        *,
        immutable_db: ImmutableDB[Blk],
        volatile_db: VolatileDB[Blk],
        ledger_db: Any,
        chain: InternalChain[Hdr] | None = None,
        unnest: Callable[[Hdr], tuple[object, bytes]],
        top_level_config: Any,
        security_param: SecurityParam,
        gc_delay: int,
        gc_interval: int,
        registry: Any = None,
        tracer: Callable[[object], None] = _null_tracer,
        follower_tracer: Callable[[Any], None] | None = None,
        iterator_tracer: Callable[[Any], None] | None = None,
    ) -> None:
        if chain is None:
            empty: AnchoredFragment[Any] = AnchoredFragment.empty(ANCHOR_GENESIS)
            chain = InternalChain(empty, empty)
        self.immutable_db = immutable_db
        self.immutable_db_lock = MaskedLock()
        self.volatile_db = volatile_db
        self.ledger_db = ledger_db
        self.lock = threading.RLock()
        self._chain_changed = threading.Condition(self.lock)
        self._chain_with_time: AnchoredFragment[HeaderWithTime[Hdr]] = chain.with_time
        follower_kw: dict[str, Any] = {}
        if follower_tracer is not None:
            follower_kw["tracer"] = follower_tracer
        self.follower_env: FollowerEnv[Blk, Hdr] = FollowerEnv(
            immutable_db,
            volatile_db,
            unnest=unnest,
            chain=chain.without_time,
            lock=self.lock,
            **follower_kw,
        )
        iterator_kw: dict[str, Any] = {}
        if iterator_tracer is not None:
            iterator_kw["tracer"] = iterator_tracer
        self.iterator_env: IteratorEnv[Blk] = IteratorEnv(immutable_db, volatile_db, **iterator_kw)
        self.tentative_state: Any = None
        self.top_level_config = top_level_config
        self.security_param = security_param
        self.invalid: WithFingerprint[InvalidBlocks] = WithFingerprint({}, Fingerprint(0))
        self.tracer = tracer
        self.registry = registry
        self.gc_delay = gc_delay
        self.gc_interval = gc_interval
        self.kill_bg_threads: Callable[[], None] = lambda: None
        self.chain_sel_fuse: Any = None
        self.chain_sel_queue: Any = None
        self.loe: Any = None
        self.chain_sel_starvation: Any = None
        self.snapshot_delay_rng: Any = None
        self.delay_snapshots: Callable[[], bool] = lambda: True

    # -- cdbChain --------------------------------------------------------------

    @property
    def chain(self) -> InternalChain[Hdr]:
        """``readTVar cdbChain`` (a consistent snapshot of both halves)."""
        with self.lock:
            return InternalChain(self.follower_env.chain, self._chain_with_time)

    def write_chain(self, ic: InternalChain[Hdr]) -> None:
        """``writeTVar cdbChain``: set both halves and wake every waiter (threads and followers)."""
        with self.lock:
            self._chain_with_time = ic.with_time
            self.follower_env.write_chain(ic.without_time)
            self._chain_changed.notify_all()

    def wait_chain[R](self, ready: Callable[[InternalChain[Hdr]], R | None]) -> R:
        """Block until ``ready(cdbChain)`` is not ``None`` and return it: an STM ``check`` loop.

        Re-checks at least every second (the period of
        :func:`vibe.core.stm.atomically`'s ``retry`` wake-up), so that an
        asynchronous exception thrown into a waiting thread lands promptly.
        """
        with self._chain_changed:
            while True:
                r = ready(InternalChain(self.follower_env.chain, self._chain_with_time))
                if r is not None:
                    return r
                self._chain_changed.wait(timeout=1.0)

    # -- cdbInvalid -----------------------------------------------------------

    def modify_invalid(self, f: Callable[[InvalidBlocks], InvalidBlocks]) -> None:
        """``modifyTVar cdbInvalid (fmap f)``: the map changes, the fingerprint does not."""
        with self.lock:
            cur = self.invalid
            self.invalid = WithFingerprint(f(cur.forget_fingerprint), cur.get_fingerprint)
