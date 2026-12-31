r"""The chain-selection parts of ``ChainDB.Impl.Types``: invalid blocks, the queue, ``cdbChain``, traces.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs,
``T`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc). Plan module 6.6
(m7.6.6a). The rest of that module (``ChainDbEnv``, the handle, ``Internal``)
is plan module 6.7's; the follower and iterator types are 6.5's.

What is here, in Haskell order:

* ``InternalChain`` (T:255-292) and :class:`ChainVar`, the ``cdbChain`` TVar (a
  ``vibe.core.stm`` ``TVar`` since m7.6.9c);
* ``InvalidBlocks`` and ``InvalidBlockInfo`` (T:539-574);
* ``ChainSelQueue``, ``BlockToAdd``, ``ChainSelMessage`` and their operations
  (T:576-797). The ``ChainSelAddBlock`` and ``ChainSelReprocessLoEBlocks``
  messages are ported (the second, the Limit on Eagerness's, since M7.6.10:
  docs/development/genesis-mode.md); ``ChainSelAddPerasCert`` is NEW (plan
  §7.2; 11.2.4 runs no Peras);
* the chain-selection trace types (T:802-1158): ``TraceAddBlockEvent``,
  ``SelectionChangedInfo``, ``TraceValidationEvent``,
  ``TracePipeliningEvent``, ``TraceInitChainSelEvent`` and
  ``TraceChainSelStarvationEvent``, without the Peras constructors.

Python shapes of the STM pieces (the storage gap entry "ChainDB and LedgerDB
publish state through one immutable snapshot swap, not STM"):

* a ``StrictTVar`` holding an immutable value is a :class:`Var`: readers take
  the one published reference without a lock; writers swap it under a leaf
  lock;
* a ``StrictTMVar`` that is filled once (``varBlockWrittenToDisk``,
  ``varBlockProcessed``) is a :class:`PromiseVar`, awaitable from any event
  loop and waitable from a thread;
* the ``TBQueue`` plus the ``MultiSet`` of queued points is one
  :class:`ChainSelQueue` under one lock, so a write and its point insertion are
  one step as in ``addBlockToAdd``'s transaction. Writers (peer tasks) await
  space; the reader is the chain-selection thread, which blocks.

Their locks are :class:`~vibe.core.resource_registry.MaskedLock`\ s and the
sections that stand for one Haskell transaction run masked
(``withMVarMasked``), and the thread waits are STM ``retry`` waits on a
``vibe.core.stm`` ``TVar`` (M7.7.12f, survey rows 6b, 13 and 14; Elder's D3
(b), 2026-12-30): a ``throwTo`` can neither leave a lock held nor stop a
section half way, which an STM transaction cannot be in Haskell.
"""

# Haskell counterpart: Ouroboros.Consensus.Storage.ChainDB.Impl.Types. An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

import asyncio
import time
from collections import Counter, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint, block_real_point
from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import (
    NO_MAX_SLOT_NO,
    MaxSlotNo,
    PointOrOrigin,
    block_point,
    max_slot_no_from_maybe,
)
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainSelStarvation,
    ChainSelStarvationEndedAt,
    ChainSelStarvationOngoing,
)
from vibe.cardano.storage.chain_db.api import (
    AddBlockResult,
    FailedToAddBlock,
    InvalidBlockPunishment,
    LoE,
)
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv
from vibe.core import stm, timer
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "CHAIN_WAIT_RECHECK_S",
    "PIPELINING_NOT_TRACED",
    "AddBlockTraceEvent",
    "AddBlockValidation",
    "AddedBlockToQueue",
    "AddedBlockToVolatileDB",
    "AddedReprocessLoEBlocksToQueue",
    "AddedToCurrentChain",
    "BlockToAdd",
    "ChainSelAddBlock",
    "ChainSelMessage",
    "ChainSelQueue",
    "ChainSelReprocessLoEBlocks",
    "ChainSelStarvationEvent",
    "ChainSelStarvationTraceEvent",
    "ChainSelectionLoEDebug",
    "ChainVar",
    "ChangingSelection",
    "FallingEdgeWith",
    "IgnoreBlockAlreadyInVolatileDB",
    "IgnoreBlockOlderThanImmTip",
    "IgnoreInvalidBlock",
    "InitChainSelTraceEvent",
    "InitChainSelValidation",
    "InitialChainSelected",
    "InternalChain",
    "InvalidBlock",
    "InvalidBlockInfo",
    "InvalidBlocks",
    "OutdatedTentativeHeader",
    "PipeliningEvent",
    "PoppedBlockFromQueue",
    "PoppedReprocessLoEBlocksFromQueue",
    "PoppingFromQueue",
    "PromiseVar",
    "RisingEdge",
    "SelectionChangedInfo",
    "SetTentativeHeader",
    "StartedInitChainSelection",
    "StoreButDontChange",
    "SwitchedToAFork",
    "TrapTentativeHeader",
    "TryAddToCurrentChain",
    "TrySwitchToAFork",
    "UpdateLedgerDbTraceEvent",
    "ValidCandidate",
    "Var",
    "WeightedSelectView",
    "add_block_to_add",
    "add_reprocess_loe_blocks",
    "check_internal_chain",
    "close_chain_sel_queue",
    "get_chain_sel_message",
    "get_max_slot_no_chain_sel_queue",
    "member_chain_sel_queue",
    "new_chain_sel_queue",
    "processed_chain_sel_message",
]

#: How often :meth:`ChainVar.wait_async` re-checks its condition without a
#: ``cdbChain`` write (vibe-only), seconds.
CHAIN_WAIT_RECHECK_S = 1.0


# ---------------------------------------------------------------------------
# STM shapes: StrictTVar and a once-filled StrictTMVar
# ---------------------------------------------------------------------------


class Var[A]:
    """A ``StrictTVar`` over an immutable value: lock-free reads, swaps under a leaf lock.

    The leaf lock is a :class:`~vibe.core.resource_registry.MaskedLock`
    (M7.7.12f row 13): each write is one store under it, done or not done
    whatever lands, as a ``writeTVar`` commits or does not.
    """

    __slots__ = ("_lock", "_value")

    def __init__(self, value: A) -> None:
        self._value = value
        self._lock = MaskedLock()

    def read(self) -> A:
        """``readTVar``: the published value (one reference, never torn)."""
        return self._value

    def write(self, value: A) -> None:
        """``writeTVar``."""
        with self._lock:
            self._value = value

    def swap(self, value: A) -> A:
        """``swapTVar``: write ``value``, return the old one."""
        with self._lock:
            old, self._value = self._value, value
        return old

    def modify(self, f: Callable[[A], A]) -> None:
        """``modifyTVar``."""
        with self._lock:
            self._value = f(self._value)


def _wake_all(waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]]) -> None:
    for loop, ev in waiters:
        try:
            loop.call_soon_threadsafe(ev.set)
        except RuntimeError:  # that loop has closed: nobody is waiting there any more
            pass


class PromiseVar[A]:
    """A ``StrictTMVar`` that is filled at most once and read many times.

    Haskell's ``putTMVar`` blocks while the variable is full; chain selection
    puts each promise variable once (``deliverWrittenToDisk``,
    ``deliverProcessed``) and the error paths use ``tryPutTMVar``, so a second
    :meth:`put` is a bug and raises.
    """

    __slots__ = ("_filled", "_full", "_lock", "_value", "_waiters")

    def __init__(self) -> None:
        self._lock = MaskedLock()
        self._full = False
        self._value: A | None = None
        # Thread waiters ``retry`` on this ``TVar`` (M7.7.12f row 13: the
        # ``threading.Event`` it replaces could be left with its lock held).
        self._filled = stm.TVar(False)
        self._waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []

    def try_put(self, value: A) -> bool:
        """``tryPutTMVar``: fill the variable if empty; ``False`` if it was full.

        One masked section, as the ``atomically`` it stands for: a throw
        cannot leave the variable full with its waiters never woken.
        """
        filled = self._filled
        with self._lock.masked():
            if self._full:
                return False
            self._value, self._full = value, True
            waiters, self._waiters = self._waiters, []
            stm.atomically(lambda tx: tx.write(filled, True))
            _wake_all(waiters)
        return True

    def put(self, value: A) -> None:
        """``putTMVar`` on an empty variable."""
        if not self.try_put(value):
            raise RuntimeError("putTMVar on a full promise variable")

    def poll(self) -> tuple[bool, A | None]:
        """``tryReadTMVar``: ``(True, value)`` once filled, else ``(False, None)``."""
        with self._lock:
            return self._full, self._value

    async def read(self) -> A:
        """``readTMVar``: wait until filled, return the value (the variable stays full)."""
        while True:
            with self._lock:
                if self._full:
                    return self._value  # type: ignore[return-value]
                ev = asyncio.Event()
                self._waiters.append((asyncio.get_running_loop(), ev))
            await ev.wait()

    def read_blocking(self, timeout: float | None = None) -> A:
        """``readTMVar`` from a thread; raises ``TimeoutError`` after ``timeout`` seconds.

        An STM ``retry`` on the filled ``TVar`` (with ``timeout``, io-classes'
        ``timeout`` over it): interruptible, masked or not.
        """
        if not self._full:
            filled = self._filled

            def ready(tx: stm.Transaction) -> bool:
                stm.check(tx.read(filled))
                return True

            if timeout is None:
                stm.atomically(ready, max_retries=stm.BLOCKING)
            elif timer.timeout(max(timeout, 0.0), ready) is None:
                raise TimeoutError("promise variable not filled")
        return self._value  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# InternalChain and cdbChain (T:255-292, :300)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InternalChain[H]:
    """The current chain fragment, without and with the slot times of its headers.

    INVARIANT: ``ic_with_time`` mapped through ``hwt_header`` is
    ``ic_without_time`` (:func:`check_internal_chain`).

    Haskell: ``data InternalChain blk = InternalChain {icWithoutTime, icWithTime}`` (T:263-267).
    """

    ic_without_time: AnchoredFragment[H]
    ic_with_time: AnchoredFragment[Any]


def check_internal_chain(ic: InternalChain[Any]) -> str | None:
    """``None`` if the two fragments have the same anchor and points, else the complaint.

    The fragment with times is compared through ``hwtHeader``: ``cnv id cur
    == cnv hwtHeader curWithTime``, ``cnv f af = (castPoint (anchorPoint af),
    (headerPoint . f) <$> toNewestFirst af)``; the complaint is ``unlines`` of
    the header line and both sides.

    Haskell: ``checkInternalChain`` (T:271-292).
    """
    a = (ic.ic_without_time.anchor_point(), _points(ic.ic_without_time, lambda h: h))
    b = (ic.ic_with_time.anchor_point(), _points(ic.ic_with_time, lambda h: h.hwt_header))
    if a == b:
        return None
    return "\n".join(["cdbChain and cdbChainWithTime were out of sync:", repr(a), repr(b), ""])


def _points(frag: AnchoredFragment[Any], f: Callable[[Any], Any]) -> list[PointOrOrigin]:
    return [block_point(f(h)) for h in frag.to_newest_first()]


class ChainVar[H]:
    """``cdbChain``: the :class:`InternalChain` in a ``vibe.core.stm`` ``TVar``, mirrored to the followers.

    The value lives in :attr:`tvar`, a :class:`vibe.core.stm.TVar`. Every
    write is one ``vibe.core.stm`` commit (``writeTVar cdbChain``), so a
    transaction that read ``cdbChain`` with :meth:`read_stm` (the block-fetch
    decision loop's ``readCurrentChain``) is invalidated by the switch and a
    transaction blocked in ``retry`` on it wakes at the commit, as in Haskell
    (m7.6.9c). :meth:`write` commits under ``FollowerEnv.lock``, the lock of
    the ChainDB's sections over ``cdbChain``, ``cdbTentativeHeader`` and
    ``cdbFollowers``, and sets the followers' ``FollowerEnv.chain`` in the
    same section, so the followers, lock-taking readers and :meth:`read` see
    one chain. ``switchTo`` writes it inside its publish section
    (:func:`~vibe.cardano.storage.chain_db.chain_sel.switch_to`), and so does
    ``copyToImmutableDB``'s ``removeFromChain``.
    ``newTVarWithInvariantIO checkInternalChain`` (Impl.hs:244) becomes the
    check in :meth:`write`. A thread that would ``retry`` until ``cdbChain``
    changes may also wait with :meth:`wait`, an STM ``retry`` on the
    ``TVar`` (M7.7.12f row 6b: the ``threading.Condition`` over
    ``FollowerEnv.lock`` it replaces left that lock held when a throw landed
    in its wait).

    Haskell: ``cdbChain :: StrictTVar m (InternalChain blk)`` (T:300).
    """

    __slots__ = ("_env", "_tvar")

    def __init__(self, env: FollowerEnv[Any, H], ic: InternalChain[H]) -> None:
        self._env = env
        self._tvar = stm.TVar(ic)
        self.write(ic)

    @property
    def env(self) -> FollowerEnv[Any, H]:
        """The followers' environment whose ``chain`` mirrors ``icWithoutTime``."""
        return self._env

    @property
    def lock(self) -> MaskedLock:
        """The lock of the ChainDB's STM sections (``FollowerEnv.lock``, re-entrant)."""
        return self._env.lock

    @property
    def tvar(self) -> stm.TVar:
        """The ``vibe.core.stm`` ``TVar`` holding the :class:`InternalChain`."""
        return self._tvar

    def read(self) -> InternalChain[H]:
        """``readTVarIO cdbChain``: the committed value, one reference, no lock."""
        return self._tvar.value  # type: ignore[no-any-return]

    def read_stm(self, tx: stm.Transaction) -> InternalChain[H]:
        """``readTVar cdbChain`` inside the ``vibe.core.stm`` transaction ``tx``."""
        return tx.read(self._tvar)  # type: ignore[no-any-return]

    def write(self, ic: InternalChain[H]) -> None:
        """``writeTVar cdbChain``: one ``vibe.core.stm`` commit of ``ic``; wake followers and waiters.

        The commit wakes the threads waiting in :meth:`wait` (an STM
        ``retry`` on the ``TVar``).
        """
        problem = check_internal_chain(ic)
        if problem is not None:
            raise AssertionError(problem)

        def commit(tx: stm.Transaction) -> None:
            tx.write(self._tvar, ic)

        with self._env.lock:
            # A write-only transaction: its one read is its own write, which no
            # other writer races (every write holds this lock), so it commits
            # at the first attempt.
            stm.atomically(commit)
            self._env.write_chain(ic.ic_without_time)

    def wait[R](self, ready: Callable[[InternalChain[H]], R | None]) -> R:
        """Block the calling thread until ``ready(cdbChain)`` is not ``None``; return it.

        ``atomically $ readTVar cdbChain >>= maybe retry return . ready``: a
        ``vibe.core.stm`` transaction that reads the ``TVar`` and retries
        while ``ready`` gives ``None``. ``ready`` runs inside the
        transaction (masked, so it must not block); a ``cdbChain`` it reads
        again outside the transaction (``Query.get_current_chain``, as
        ``copyToImmutableDB``'s wait does) is checked at the commit, which
        retries if the ``TVar`` moved. Woken by every ``cdbChain`` commit,
        re-checked at least every second (``atomically``'s ``retry``), so a
        change made without a ``cdbChain`` write is seen too; interruptible,
        masked or not.

        Haskell: ``copyToImmutableDBRunner``'s wait (Background.hs:270-279).
        """

        def ready_or_retry(tx: stm.Transaction) -> R:
            r = ready(self.read_stm(tx))
            if r is None:
                raise stm.RetryTransaction
            return r

        return stm.atomically(ready_or_retry, max_retries=stm.BLOCKING)

    async def wait_async[R](self, ready: Callable[[InternalChain[H]], R | None]) -> R:
        """:meth:`wait` for a coroutine: the event loop keeps running while it waits.

        Woken by every ``cdbChain`` write (the followers' waiters of
        ``FollowerEnv``), and re-checks at least every
        :data:`CHAIN_WAIT_RECHECK_S` seconds.
        """
        while True:
            with self._env.lock:
                r = ready(self.read())
                if r is not None:
                    return r
                ev = self._env._register_waiter()
            try:
                await asyncio.wait_for(ev.wait(), CHAIN_WAIT_RECHECK_S)
            except TimeoutError:
                pass
            finally:  # a timed-out or cancelled wait leaves no waiter behind
                self._env._unregister_waiter(ev)


# ---------------------------------------------------------------------------
# Invalid blocks (T:539-574)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class InvalidBlockInfo:
    """Why a block is invalid, and its slot (so garbage collection can forget it).

    Haskell: ``data InvalidBlockInfo blk = InvalidBlockInfo {invalidBlockReason, invalidBlockSlotNo}`` (T:551-554).
    """

    invalid_block_reason: Any  # ExtValidationError blk
    invalid_block_slot_no: int


type InvalidBlocks = Mapping[bytes, InvalidBlockInfo]
"""Haskell: ``type InvalidBlocks blk = Map (HeaderHash blk) (InvalidBlockInfo blk)`` (T:545)."""


# ---------------------------------------------------------------------------
# The ChainSel queue (T:576-797)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class BlockToAdd[Blk]:
    """A queued block with its punishment and the two promise variables.

    Haskell: ``data BlockToAdd m blk = BlockToAdd {blockPunish, blockToAdd,
    varBlockWrittenToDisk, varBlockProcessed}`` (T:598-607).
    """

    block_punish: InvalidBlockPunishment
    block_to_add: Blk
    var_block_written_to_disk: PromiseVar[bool]
    var_block_processed: PromiseVar[AddBlockResult]


@dataclass(frozen=True, slots=True)
class ChainSelAddBlock[Blk]:
    """Haskell: constructor ``ChainSelAddBlock !(BlockToAdd m blk)`` of ``ChainSelMessage`` (T:611-612).

    ``ChainSelAddPerasCert`` is NEW (plan §7.2).
    """

    block_to_add: BlockToAdd[Blk]


@dataclass(frozen=True, slots=True)
class ChainSelReprocessLoEBlocks:
    """Reprocess the blocks the LoE postponed; ``var_processed`` is the ``ChainSelectionPromise``'s.

    It shares the FIFO with the blocks, so it sees every block queued before
    it, and it has no point (it is not in the queue's multiset).

    Haskell: constructor ``ChainSelReprocessLoEBlocks !(StrictTMVar m ())`` of
    ``ChainSelMessage`` (T:618-621).
    """

    var_processed: PromiseVar[None]


type ChainSelMessage = ChainSelAddBlock[Any] | ChainSelReprocessLoEBlocks
"""Haskell: ``data ChainSelMessage m blk`` (T:610-621), without ``ChainSelAddPerasCert``."""


class _AddBlockPromise[Blk]:
    """``AddBlockPromise`` over a :class:`BlockToAdd`'s variables (``readTMVar`` of each)."""

    __slots__ = ("_processed", "_written")

    def __init__(self, written: PromiseVar[bool], processed: PromiseVar[AddBlockResult]) -> None:
        self._written = written
        self._processed = processed

    async def block_written_to_disk(self) -> bool:
        return await self._written.read()

    async def block_processed(self) -> AddBlockResult:
        return await self._processed.read()


class ChainSelQueue:
    """The bounded FIFO of messages plus the multiset of the queued blocks' points.

    INVARIANT (T:584-588): counted with multiplicity, the points hold exactly
    the queued blocks' points, or those plus the one block chain selection is
    processing (removed by :func:`processed_chain_sel_message`).

    The reader waits in a ``vibe.core.stm`` ``retry`` on ``_signal``, a
    ``TVar`` every write bumps (vibe-only): that wait is interruptible under
    ``vibe.core.resource_registry.masked``, as ``readTBQueue`` is under
    ``mask`` in GHC, so ``addBlockRunner`` can take a message masked and
    still be cancelled while the queue is empty.

    Haskell: ``data ChainSelQueue m blk = ChainSelQueue {varChainSelQueue :: TBQueue,
    varChainSelPoints :: StrictTVar (MultiSet (RealPoint blk))}`` (T:590-594).
    """

    __slots__ = ("_items", "_lock", "_points", "_signal", "_space_waiters", "capacity")

    def __init__(self, capacity: int) -> None:
        if capacity < 1:
            raise ValueError("the queue capacity must be positive (newTBQueue)")
        self.capacity = capacity
        # Masked sections below stand for Haskell's transactions (M7.7.12f row 13).
        self._lock = MaskedLock()
        self._items: deque[ChainSelMessage] = deque()
        self._points: Counter[RealPoint] = Counter()
        self._space_waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = []
        self._signal: stm.TVar = stm.TVar(0)

    def __len__(self) -> int:
        """``lengthTBQueue``."""
        with self._lock:
            return len(self._items)

    async def _write(self, msg: ChainSelMessage, pt: RealPoint | None) -> int:
        """``writeTBQueue`` and the ``MultiSet.insert``, one step; returns the new length.

        ``pt`` is ``None`` for a message without a point
        (``ChainSelReprocessLoEBlocks``: ``addReprocessLoEBlocks`` inserts none, T:689-705).
        """
        while True:
            with self._lock.masked():
                if len(self._items) < self.capacity:
                    self._items.append(msg)
                    if pt is not None:
                        self._points[pt] += 1
                    n = len(self._items)
                    self._bump()
                else:
                    n = 0
                    ev = asyncio.Event()
                    self._space_waiters.append((asyncio.get_running_loop(), ev))
            if n:
                return n
            await ev.wait()

    def _bump(self) -> None:
        """Wake a reader blocked in :meth:`read_blocking` (a write to ``_signal``)."""
        stm.atomically(
            lambda tx: tx.write(self._signal, tx.read(self._signal) + 1), max_retries=stm.BLOCKING
        )

    def _await_items(self, tx: stm.Transaction) -> None:
        tx.read(self._signal)
        stm.check(len(self) > 0)

    def _pop_locked(self) -> ChainSelMessage:
        msg = self._items.popleft()
        waiters, self._space_waiters = self._space_waiters, []
        _wake_all(waiters)
        return msg

    def try_read(self) -> ChainSelMessage | None:
        """``tryReadTBQueue``."""
        with self._lock.masked():
            return self._pop_locked() if self._items else None

    def read_blocking(self) -> ChainSelMessage:
        """``readTBQueue`` from the chain-selection thread, the only reader.

        Waits in an STM ``retry`` (re-checked at least every second, and at
        once on a write); interruptible, masked or not.
        """
        while True:
            msg = self.try_read()
            if msg is not None:
                return msg
            stm.atomically(self._await_items, max_retries=stm.BLOCKING)

    def flush(self) -> list[ChainSelMessage]:
        """``flushTBQueue``: take every message."""
        with self._lock.masked():
            out = list(self._items)
            self._items.clear()
            waiters, self._space_waiters = self._space_waiters, []
            _wake_all(waiters)
        return out

    def _delete_point(self, pt: RealPoint) -> None:
        with self._lock.masked():
            n = self._points[pt] - 1
            if n > 0:
                self._points[pt] = n
            else:
                self._points.pop(pt, None)

    def _member(self) -> Callable[[RealPoint], bool]:
        with self._lock:
            snapshot = frozenset(self._points)
        return snapshot.__contains__

    def _max_point(self) -> RealPoint | None:
        with self._lock:
            # ``Ord RealPoint`` orders by slot first (RealPoint.hs), so the
            # maximal key has the greatest slot.
            return max(self._points, key=lambda p: (p.slot, p.hash), default=None)


def new_chain_sel_queue(capacity: int) -> ChainSelQueue:
    """Haskell: ``newChainSelQueue`` (T:624-633)."""
    return ChainSelQueue(capacity)


async def add_block_to_add[Blk](
    tracer: Callable[[Any], None],
    queue: ChainSelQueue,
    punish: InvalidBlockPunishment,
    blk: Blk,
) -> _AddBlockPromise[Blk]:
    """Queue ``blk`` for chain selection; waits while the queue is full.

    ``tracer`` takes ``TraceAddBlockEvent``s: ``AddedBlockToQueue pt
    RisingEdge`` before and ``FallingEdgeWith`` the new queue length after.

    Haskell: ``addBlockToAdd`` (T:635-669).
    """
    written: PromiseVar[bool] = PromiseVar()
    processed: PromiseVar[AddBlockResult] = PromiseVar()
    to_add = BlockToAdd(punish, blk, written, processed)
    pt = block_real_point(blk)  # type: ignore[arg-type]
    tracer(AddedBlockToQueue(pt, RisingEdge()))
    size = await queue._write(ChainSelAddBlock(to_add), pt)
    tracer(AddedBlockToQueue(pt, FallingEdgeWith(size)))
    return _AddBlockPromise(written, processed)


class _ChainSelectionPromise:
    """``ChainSelectionPromise`` over a reprocess message's variable (``readTMVar``)."""

    __slots__ = ("_processed",)

    def __init__(self, processed: PromiseVar[None]) -> None:
        self._processed = processed

    async def wait_chain_selection_promise(self) -> None:
        await self._processed.read()


async def add_reprocess_loe_blocks(
    tracer: Callable[[Any], None], queue: ChainSelQueue
) -> _ChainSelectionPromise:
    """Queue a ``ChainSelReprocessLoEBlocks``; waits while the queue is full.

    ``tracer`` takes ``TraceAddBlockEvent``s: ``AddedReprocessLoEBlocksToQueue
    RisingEdge`` before and ``FallingEdgeWith`` the new queue length after.
    No point enters the multiset.

    Haskell: ``addReprocessLoEBlocks`` (T:689-705).
    """
    processed: PromiseVar[None] = PromiseVar()
    tracer(AddedReprocessLoEBlocksToQueue(RisingEdge()))
    size = await queue._write(ChainSelReprocessLoEBlocks(processed), None)
    tracer(AddedReprocessLoEBlocksToQueue(FallingEdgeWith(size)))
    return _ChainSelectionPromise(processed)


def get_chain_sel_message(
    starvation_tracer: Callable[[ChainSelStarvationEvent], None],
    starvation_var: Var[ChainSelStarvation],
    queue: ChainSelQueue,
) -> ChainSelMessage:
    """The oldest message; while the queue is empty, record and trace the starvation.

    Blocks the calling (chain-selection) thread.

    Haskell: ``getChainSelMessage`` (T:710-745).
    """
    msg = queue.try_read()
    if msg is not None:
        return msg
    # startStarvationMeasure
    prev = starvation_var.swap(ChainSelStarvationOngoing())
    if prev is not ChainSelStarvationOngoing():
        starvation_tracer(ChainSelStarvationEvent(RisingEdge()))
    msg = queue.read_blocking()
    # terminateStarvationMeasure: only a ChainSelAddBlock ends it (T:737-744);
    # a ChainSelReprocessLoEBlocks leaves the starvation ongoing.
    if isinstance(msg, ChainSelAddBlock):
        pt = block_real_point(msg.block_to_add.block_to_add)
        starvation_tracer(ChainSelStarvationEvent(FallingEdgeWith(pt)))
        starvation_var.write(ChainSelStarvationEndedAt(time.monotonic()))
    return msg


def close_chain_sel_queue(queue: ChainSelQueue) -> None:
    """Flush the queue and deliver every flushed message's promise.

    A block's ``block_processed`` gets ``FailedToAddBlock "Queue flushed"``;
    a reprocess message's promise gets ``()``.

    Haskell: ``closeChainSelQueue`` (T:747-759).
    """
    for msg in queue.flush():
        if isinstance(msg, ChainSelReprocessLoEBlocks):
            msg.var_processed.try_put(None)
        else:
            msg.block_to_add.var_block_processed.try_put(FailedToAddBlock("Queue flushed"))


def processed_chain_sel_message(queue: ChainSelQueue, msg: ChainSelMessage) -> None:
    """Drop the processed block's point from the multiset (a reprocess message has none).

    Haskell: ``processedChainSelMessage`` (T:762-774).
    """
    if isinstance(msg, ChainSelAddBlock):
        queue._delete_point(block_real_point(msg.block_to_add.block_to_add))


def member_chain_sel_queue(queue: ChainSelQueue) -> Callable[[RealPoint], bool]:
    """Membership in the multiset of queued points.

    Haskell: ``memberChainSelQueue`` (T:776-781).
    """
    return queue._member()


def get_max_slot_no_chain_sel_queue(queue: ChainSelQueue) -> MaxSlotNo:
    """The greatest slot of a queued block, ``NoMaxSlotNo`` if none.

    Haskell: ``getMaxSlotNoChainSelQueue`` (T:783-797).
    """
    pt = queue._max_point()
    return NO_MAX_SLOT_NO if pt is None else max_slot_no_from_maybe(pt.slot)


# ---------------------------------------------------------------------------
# Traces (T:802-1158)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RisingEdge:
    """Haskell: ``Enclosing'`` constructor ``RisingEdge`` (Ouroboros/Consensus/Util/Enclose.hs)."""


@dataclass(frozen=True, slots=True)
class FallingEdgeWith[A]:
    """Haskell: ``Enclosing'`` constructor ``FallingEdgeWith a`` (Ouroboros/Consensus/Util/Enclose.hs)."""

    value: A


# --- TraceEvent: the wrappers chain selection uses (T:802-818) ---------------------


@dataclass(frozen=True, slots=True)
class AddBlockTraceEvent:
    """Haskell: constructor ``TraceAddBlockEvent`` of ``TraceEvent`` (T:803)."""

    event: Any


@dataclass(frozen=True, slots=True)
class InitChainSelTraceEvent:
    """Haskell: constructor ``TraceInitChainSelEvent`` of ``TraceEvent`` (T:807)."""

    event: Any


@dataclass(frozen=True, slots=True)
class ChainSelStarvationTraceEvent:
    """Haskell: constructor ``TraceChainSelStarvationEvent`` of ``TraceEvent`` (T:816)."""

    event: Any


# --- SelectionChangedInfo (T:870-909) -----------------------------------------------


@dataclass(frozen=True, slots=True)
class WeightedSelectView[TV]:
    """The select view of a fragment's tip with its Peras weight boost.

    The boost is always 0: the weight snapshot is empty in 11.2.4 (Peras is NEW).

    Haskell: ``data WeightedSelectView proto = WeightedSelectView {wsvBlockNo,
    wsvWeightBoost, wsvTiebreaker}`` (Ouroboros/Consensus/Peras/SelectView.hs:41-48).
    """

    wsv_block_no: int
    wsv_weight_boost: int
    wsv_tiebreaker: TV


@dataclass(frozen=True, slots=True)
class SelectionChangedInfo:
    """What changed when the selection moved to a new tip.

    Haskell: ``data SelectionChangedInfo blk`` (T:870-909).
    """

    new_tip_point: RealPoint
    new_tip_epoch: int
    new_tip_slot_in_epoch: int
    new_tip_trigger: RealPoint | None
    new_suffix_select_view: WeightedSelectView[Any]
    old_suffix_select_view: WeightedSelectView[Any] | None


# --- TraceAddBlockEvent (T:911-990) --------------------------------------------------


@dataclass(frozen=True, slots=True)
class IgnoreBlockOlderThanImmTip:
    """Haskell: ``IgnoreBlockOlderThanImmTip (RealPoint blk)`` (T:913)."""

    point: RealPoint


@dataclass(frozen=True, slots=True)
class IgnoreBlockAlreadyInVolatileDB:
    """Haskell: ``IgnoreBlockAlreadyInVolatileDB (RealPoint blk)`` (T:915)."""

    point: RealPoint


@dataclass(frozen=True, slots=True)
class IgnoreInvalidBlock:
    """Haskell: ``IgnoreInvalidBlock (RealPoint blk) (ExtValidationError blk)`` (T:917)."""

    point: RealPoint
    reason: Any


@dataclass(frozen=True, slots=True)
class AddedBlockToQueue:
    """Haskell: ``AddedBlockToQueue (RealPoint blk) (Enclosing' Word)`` (T:920)."""

    point: RealPoint
    edge: RisingEdge | FallingEdgeWith[int]


@dataclass(frozen=True, slots=True)
class PoppingFromQueue:
    """Haskell: ``PoppingFromQueue`` (T:923)."""


@dataclass(frozen=True, slots=True)
class PoppedBlockFromQueue:
    """Haskell: ``PoppedBlockFromQueue (RealPoint blk)`` (T:926)."""

    point: RealPoint


@dataclass(frozen=True, slots=True)
class AddedReprocessLoEBlocksToQueue:
    """Haskell: ``AddedReprocessLoEBlocksToQueue (Enclosing' Word)`` (T:929)."""

    edge: RisingEdge | FallingEdgeWith[int]


@dataclass(frozen=True, slots=True)
class PoppedReprocessLoEBlocksFromQueue:
    """Haskell: ``PoppedReprocessLoEBlocksFromQueue`` (T:931)."""


@dataclass(frozen=True, slots=True)
class AddedBlockToVolatileDB:
    """Haskell: ``AddedBlockToVolatileDB (RealPoint blk) BlockNo IsEBB Enclosing`` (T:933).

    ``edge`` is ``RisingEdge`` before the write and ``FallingEdgeWith`` the
    elapsed seconds after it (``encloseWith``).
    """

    point: RealPoint
    block_no: int
    is_ebb: bool
    edge: RisingEdge | FallingEdgeWith[float]


@dataclass(frozen=True, slots=True)
class TryAddToCurrentChain:
    """Haskell: ``TryAddToCurrentChain (RealPoint blk)`` (T:936)."""

    point: RealPoint


@dataclass(frozen=True, slots=True)
class TrySwitchToAFork:
    """Haskell: ``TrySwitchToAFork (RealPoint blk) (ChainDiff (HeaderFields blk))`` (T:939)."""

    point: RealPoint
    diff: Any


@dataclass(frozen=True, slots=True)
class StoreButDontChange:
    """Haskell: ``StoreButDontChange (RealPoint blk)`` (T:942)."""

    point: RealPoint


@dataclass(frozen=True, slots=True)
class ChainSelectionLoEDebug:
    """The current chain and the sanitised LoE fragment (its headers without the time).

    Haskell: ``ChainSelectionLoEDebug (AnchoredFragment (Header blk)) (LoE
    (AnchoredFragment (Header blk)))`` (T:944).
    """

    cur_chain: AnchoredFragment[Any]
    loe: LoE[AnchoredFragment[Any]]


@dataclass(frozen=True, slots=True)
class AddedToCurrentChain:
    """Haskell: ``AddedToCurrentChain [LedgerEvent blk] (SelectionChangedInfo blk) old new reason`` (T:948-954)."""

    events: Sequence[Any]
    info: SelectionChangedInfo
    old_chain: AnchoredFragment[Any]
    new_chain: AnchoredFragment[Any]
    reason: Any


@dataclass(frozen=True, slots=True)
class SwitchedToAFork:
    """Haskell: ``SwitchedToAFork [LedgerEvent blk] (SelectionChangedInfo blk) old new reason`` (T:958-964)."""

    events: Sequence[Any]
    info: SelectionChangedInfo
    old_chain: AnchoredFragment[Any]
    new_chain: AnchoredFragment[Any]
    reason: Any


@dataclass(frozen=True, slots=True)
class AddBlockValidation:
    """Haskell: ``AddBlockValidation (TraceValidationEvent blk)`` (T:966)."""

    event: Any


@dataclass(frozen=True, slots=True)
class PipeliningEvent:
    """Haskell: ``PipeliningEvent (TracePipeliningEvent blk)`` (T:969)."""

    event: Any


@dataclass(frozen=True, slots=True)
class ChangingSelection:
    """Haskell: ``ChangingSelection (Point blk)`` (T:972)."""

    point: PointOrOrigin


# --- TraceValidationEvent (T:992-1000) ----------------------------------------------


@dataclass(frozen=True, slots=True)
class InvalidBlock:
    """Haskell: ``InvalidBlock (ExtValidationError blk) (RealPoint blk)`` (T:994-996)."""

    error: Any
    point: RealPoint


@dataclass(frozen=True, slots=True)
class ValidCandidate:
    """Haskell: ``ValidCandidate (AnchoredFragment (Header blk))`` (T:998)."""

    fragment: AnchoredFragment[Any]


@dataclass(frozen=True, slots=True)
class UpdateLedgerDbTraceEvent:
    """Haskell: ``UpdateLedgerDbTraceEvent (LedgerDB.TraceValidateEvent blk)`` (T:999)."""

    event: Any


# --- TracePipeliningEvent (T:1015-1022) ---------------------------------------------


@dataclass(frozen=True, slots=True)
class SetTentativeHeader:
    """Haskell: ``SetTentativeHeader (Header blk) Enclosing`` (T:1017)."""

    header: Any
    edge: RisingEdge | FallingEdgeWith[float]


@dataclass(frozen=True, slots=True)
class TrapTentativeHeader:
    """Haskell: ``TrapTentativeHeader (Header blk)`` (T:1019)."""

    header: Any


@dataclass(frozen=True, slots=True)
class OutdatedTentativeHeader:
    """Haskell: ``OutdatedTentativeHeader (Header blk)`` (T:1022)."""

    header: Any


#: ``nullTracer`` for the pipelining events of initial chain selection (ChainSel.hs:278-279).
PIPELINING_NOT_TRACED: Callable[[Any], None] = lambda _ev: None  # noqa: E731


# --- TraceInitChainSelEvent (T:1027-1036) -------------------------------------------


@dataclass(frozen=True, slots=True)
class StartedInitChainSelection:
    """Haskell: ``StartedInitChainSelection`` (T:1030)."""


@dataclass(frozen=True, slots=True)
class InitialChainSelected:
    """Haskell: ``InitialChainSelected`` (T:1032)."""


@dataclass(frozen=True, slots=True)
class InitChainSelValidation:
    """Haskell: ``InitChainSelValidation (TraceValidationEvent blk)`` (T:1035)."""

    event: Any


# --- TraceChainSelStarvationEvent (T:1133-1135) -------------------------------------


@dataclass(frozen=True, slots=True)
class ChainSelStarvationEvent:
    """Haskell: ``newtype TraceChainSelStarvationEvent blk = ChainSelStarvation (Enclosing' (RealPoint blk))`` (T:1133-1135)."""

    edge: RisingEdge | FallingEdgeWith[RealPoint]
