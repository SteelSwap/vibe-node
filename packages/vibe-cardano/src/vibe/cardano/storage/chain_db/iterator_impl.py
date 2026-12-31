"""ChainDB iterators: stream a fixed block range across the ImmutableDB and the VolatileDB.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Iterator.hs,
cited below as ``Iterator.hs``), and the iterator parts of ``ChainDB.Impl.Types``
(``IteratorKey``, ``TraceIteratorEvent``, ``Impl/Types.hs:442-447, 1090-1121``).
Plan module 6.5, iterator half (m7.6.5a). It fills the contract
:mod:`vibe.cardano.storage.chain_db.iterator`; that module cannot hold the
implementation because a contract may not import implementation modules
(``chain_db/paths.py`` here), and ``chain_db/impl.py`` is the name plan module
6.7 keeps for ``ChainDB.Impl``.

How a stream is planned (``stream``'s documentation, Iterator.hs:63-191):

* the end bound at or before the ImmutableDB tip: an ImmutableDB iterator;
* after it: a path of points back through the VolatileDB
  (:func:`~vibe.cardano.storage.chain_db.paths.compute_path`); a complete path
  is read from the VolatileDB, an incomplete one only if it fits onto the
  ImmutableDB tip (read that part first, then switch), else ``ForkTooOld``;
* a block that goes missing from the VolatileDB while streaming is looked
  for in the ImmutableDB (it may have been copied there), and
  ``IteratorBlockGCed`` ends the stream if it is in neither.

Python shape:

* ``IteratorEnv`` is built once and shared (Haskell's ``fromChainDbEnv``
  copies the ``StrictTVar`` references of the ``ChainDbEnv`` into a new record
  each time; here the record itself holds the map of open iterators and the
  next key, so the ChainDB environment,
  :class:`~vibe.cardano.storage.chain_db.types.ChainDbEnv` (plan module 6.7),
  keeps one as its ``iterator_env`` view). The ``atomically`` blocks over the shared map and key are
  sections under ``IteratorEnv.lock``; an iterator's ``StrictTVar`` state is
  an attribute holding an immutable state value, written whole.
* ``getItEnv`` (``forall r. (IteratorEnv m blk -> m r) -> m r``) is a function
  returning the environment, which raises once the ChainDB is closed.
* The ImmutableDB and VolatileDB calls are synchronous (their M7.2 shape), so
  ``iterator_next`` reads inline in the coroutine, as ``iteratorNext`` reads in
  its thread.
* The ``ResourceRegistry`` argument is accepted and not used: the M7.2
  ImmutableDB ``stream`` takes none (its iterators release their handle when
  closed, exhausted or garbage-collected; ``docs/specs/gaps/storage.md``).
* ``ExceptT (UnknownRange blk)`` results are returned values
  (``MissingBlock | ForkTooOld`` or the iterator); ``throwIO`` and ``error``
  raise.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint, real_point_to_point
from vibe.cardano.network.block import Origin, Point
from vibe.cardano.storage.chain_db.api import InvalidIteratorRange
from vibe.cardano.storage.chain_db.iterator import (
    ForkTooOld,
    Iterator,
    IteratorBlockGCed,
    IteratorExhausted,
    IteratorResult,
    MissingBlock,
    UnknownRange,
)
from vibe.cardano.storage.chain_db.paths import (
    CompletelyInVolatileDB,
    NotInVolatileDB,
    Path,
    compute_path,
)
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    BlockComponentSpec,
    EmptySlot,
    GetApply,
    GetPure,
    ImmutableDB,
    NewerThanTip,
    StreamFrom,
    StreamFromExclusive,
    StreamTo,
    StreamToInclusive,
    WrongHash,
    missing_block_point,
    tip_to_real_point,
    valid_bounds,
)
from vibe.cardano.storage.immutable_db.api import Iterator as ImmIterator
from vibe.cardano.storage.immutable_db.api import IteratorResult as ImmIteratorResult
from vibe.cardano.storage.volatile_db.api import VolatileDB
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "CLOSED",
    "STREAM_ALL",
    "BlockGCedFromVolatileDB",
    "BlockMissingFromVolatileDB",
    "BlockWasCopiedToImmutableDB",
    "Closed",
    "InImmutableDB",
    "InImmutableDBEnd",
    "InImmutableDBRetry",
    "InVolatileDB",
    "IteratorEnv",
    "IteratorKey",
    "IteratorState",
    "StreamAll",
    "StreamFromBoth",
    "StreamFromImmutableDB",
    "StreamFromVolatileDB",
    "StreamToBound",
    "SwitchBackToVolatileDB",
    "SwitchToVolatileDBFrom",
    "TraceIteratorEvent",
    "UnknownRangeRequested",
    "close_all_iterators",
    "compute_path_volatile_db",
    "new_iterator",
]


# ---------------------------------------------------------------------------
# IteratorKey and the trace events (ChainDB.Impl.Types)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class IteratorKey:
    """The key of an open iterator in the ChainDB's map of iterators.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.IteratorKey`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:436-447),
    a newtype over ``Word``.
    """

    key: int


@dataclass(frozen=True, slots=True)
class UnknownRangeRequested:
    """An unknown range was requested, see ``UnknownRange``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.UnknownRangeRequested`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1090-1092).
    """

    unknown_range: UnknownRange


@dataclass(frozen=True, slots=True)
class StreamFromVolatileDB:
    """Stream only from the VolatileDB, along ``points``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.StreamFromVolatileDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1093-1097).
    """

    stream_from: StreamFrom
    stream_to: StreamTo
    points: tuple[RealPoint, ...]


@dataclass(frozen=True, slots=True)
class StreamFromImmutableDB:
    """Stream only from the ImmutableDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.StreamFromImmutableDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1098-1101).
    """

    stream_from: StreamFrom
    stream_to: StreamTo


@dataclass(frozen=True, slots=True)
class StreamFromBoth:
    """Stream from the ImmutableDB, then the VolatileDB part ``points``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.StreamFromBoth`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1102-1106).
    """

    stream_from: StreamFrom
    stream_to: StreamTo
    points: tuple[RealPoint, ...]


@dataclass(frozen=True, slots=True)
class BlockMissingFromVolatileDB:
    """A block is no longer in the VolatileDB (garbage-collected); it may be in the ImmutableDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.BlockMissingFromVolatileDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1107-1110).
    """

    point: RealPoint


@dataclass(frozen=True, slots=True)
class BlockWasCopiedToImmutableDB:
    """A block garbage-collected from the VolatileDB was streamed from the ImmutableDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.BlockWasCopiedToImmutableDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1111-1113).
    """

    point: RealPoint


@dataclass(frozen=True, slots=True)
class BlockGCedFromVolatileDB:
    """A block is in neither DB: it was not on the current chain.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.BlockGCedFromVolatileDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1114-1116).
    """

    point: RealPoint


@dataclass(frozen=True, slots=True)
class SwitchBackToVolatileDB:
    """After streaming copied blocks from the ImmutableDB, look in the VolatileDB again.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.SwitchBackToVolatileDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1117-1121).
    """


type TraceIteratorEvent = (
    UnknownRangeRequested
    | StreamFromVolatileDB
    | StreamFromImmutableDB
    | StreamFromBoth
    | BlockMissingFromVolatileDB
    | BlockWasCopiedToImmutableDB
    | BlockGCedFromVolatileDB
    | SwitchBackToVolatileDB
)
"""Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.TraceIteratorEvent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1090-1122)."""


def _no_trace(_ev: TraceIteratorEvent) -> None:
    return None


# ---------------------------------------------------------------------------
# IteratorEnv
# ---------------------------------------------------------------------------


@dataclass(eq=False, slots=True)
class IteratorEnv[Blk]:
    """Everything the iterators need: the two DBs, the open iterators, the next key, a tracer.

    ``iterators`` maps each registered iterator's key to its closer
    (``cdbIterators``); ``next_iterator_key`` is ``cdbNextIteratorKey``;
    ``lock`` makes the ``atomically`` sections over them atomic. It is a
    :class:`~vibe.core.resource_registry.MaskedLock` (M7.7.12f, survey row
    6b, which lists this module's sections): a ``throwTo`` into a section (a
    teardown cancel of a block-fetch server streaming from the ChainDB) can
    never leave it held for ``closeDB``'s :func:`close_all_iterators` to wait
    on. Haskell has no lock here: ``itIterators`` and ``itNextIteratorKey``
    are ``StrictTVar``\\ s.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.IteratorEnv`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Iterator.hs:214-225).
    """

    immutable_db: ImmutableDB[Blk]
    volatile_db: VolatileDB[Blk]
    tracer: Callable[[TraceIteratorEvent], None] = _no_trace
    iterators: dict[IteratorKey, Callable[[], None]] = field(default_factory=dict)
    next_iterator_key: int = 0
    lock: MaskedLock = field(default_factory=MaskedLock)


# ---------------------------------------------------------------------------
# Iterator states (Iterator.hs:522-622)
# ---------------------------------------------------------------------------


class StreamAll:
    """Don't stop streaming from the ImmutableDB until its iterator is exhausted.

    Never constructed by Haskell's ``newIterator`` either; kept for the full type.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.StreamAll`` (Iterator.hs:614-616),
    a constructor of ``InImmutableDBEnd``. A singleton.
    """

    __slots__ = ()
    _instance: StreamAll | None = None

    def __new__(cls) -> StreamAll:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "StreamAll"


STREAM_ALL = StreamAll()


@dataclass(frozen=True, slots=True)
class StreamToBound:
    """Stream from the ImmutableDB to the upper bound.

    Haskell: the ``StreamTo !(StreamTo blk)`` constructor of ``InImmutableDBEnd``
    (Iterator.hs:617-618), renamed because ``StreamTo`` is the bound's type here.
    """

    stream_to: StreamTo


@dataclass(frozen=True, slots=True)
class SwitchToVolatileDBFrom:
    """Stream from the ImmutableDB to the upper bound, then the path ``points`` from the VolatileDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.SwitchToVolatileDBFrom`` (Iterator.hs:619-621).
    """

    stream_to: StreamTo
    points: tuple[RealPoint, ...]


type InImmutableDBEnd = StreamAll | StreamToBound | SwitchToVolatileDBFrom
"""When to stop streaming from the ImmutableDB and what to do next.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.InImmutableDBEnd`` (Iterator.hs:612-622).
"""


@dataclass(frozen=True, slots=True)
class InImmutableDB:
    """Streaming from the ImmutableDB; ``continue_after`` opens an iterator at the same next block.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.InImmutableDB`` (Iterator.hs:554-568).
    """

    continue_after: StreamFrom
    immutable_iterator: ImmIterator[tuple[Point, Any]]
    end: InImmutableDBEnd


@dataclass(frozen=True, slots=True)
class InVolatileDB:
    """Streaming the (non-empty) path ``points`` from the VolatileDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.InVolatileDB`` (Iterator.hs:569-582).
    """

    continue_from: StreamFrom
    points: tuple[RealPoint, ...]


@dataclass(frozen=True, slots=True)
class InImmutableDBRetry:
    """A path block went missing from the VolatileDB: try the ImmutableDB for it.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.InImmutableDBRetry`` (Iterator.hs:583-592).
    """

    continue_from: StreamFrom
    immutable_iterator: ImmIterator[tuple[Point, Any]]
    points: tuple[RealPoint, ...]


class Closed:
    """The iterator is closed or done.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.Closed`` (Iterator.hs:593). A singleton.
    """

    __slots__ = ()
    _instance: Closed | None = None

    def __new__(cls) -> Closed:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "Closed"


CLOSED = Closed()

type IteratorState = InImmutableDB | InVolatileDB | InImmutableDBRetry | Closed
"""Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.IteratorState`` (Iterator.hs:522-594)."""


def _iterator_state_immutable_it(st: IteratorState) -> ImmIterator[Any] | None:
    """Haskell: ``iteratorStateImmutableIt`` (Iterator.hs:602-610)."""
    if isinstance(st, InImmutableDB | InImmutableDBRetry):
        return st.immutable_iterator
    return None


# ---------------------------------------------------------------------------
# Block components with their point
# ---------------------------------------------------------------------------


def _point(slot: int) -> Callable[[bytes], Point]:
    return lambda h: Point(slot=slot, hash=h)


_GET_POINT: BlockComponentSpec = GetApply(
    GetApply(GetPure(_point), BlockComponent.GET_SLOT), BlockComponent.GET_HASH
)
"""``getPoint = BlockPoint <$> GetSlot <*> GetHash`` (ChainDB/API.hs:765-766)."""


def _pair(p: Point) -> Callable[[Any], tuple[Point, Any]]:
    return lambda b: (p, b)


def _with_point(component: BlockComponentSpec) -> BlockComponentSpec:
    """``(,) <$> getPoint <*> blockComponent`` (Iterator.hs:375, :448, :685)."""
    return GetApply(GetApply(GetPure(_pair), _GET_POINT), component)


def _is_missing(res: object) -> bool:
    """``Left (MissingBlock blk)`` from ``ImmutableDB.stream``."""
    return isinstance(res, EmptySlot | WrongHash | NewerThanTip)


def _missing_block_to_unknown_range(missing: Any) -> MissingBlock:
    """Haskell: ``missingBlockToUnknownRange`` (Iterator.hs:827-830)."""
    return MissingBlock(missing_block_point(missing))


# ---------------------------------------------------------------------------
# newIterator (Iterator.hs:238-489)
# ---------------------------------------------------------------------------


def compute_path_volatile_db(
    volatile_db: VolatileDB[Any], from_: StreamFrom, to: StreamTo
) -> Path:
    """``computePath`` over a snapshot of the VolatileDB; ``InvalidIteratorRange`` if it gives ``Nothing``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.computePathVolatileDB`` (Iterator.hs:491-504).
    """
    lookup_block_info = volatile_db.get_block_info()
    path = compute_path(lookup_block_info, from_, to)
    if path is None:
        raise InvalidIteratorRange(from_, to)
    return path


async def new_iterator[Blk](
    it_env: IteratorEnv[Blk],
    get_it_env: Callable[[], IteratorEnv[Blk]],
    registry: Any,
    block_component: BlockComponentSpec,
    from_: StreamFrom,
    to: StreamTo,
) -> UnknownRange | Iterator[Any]:
    """Open an iterator over ``[from_, to]``, or say why the range is unknown.

    ``get_it_env`` gives the environment to every later ``iterator_next`` and
    ``iterator_close``; it raises once the ChainDB is closed. Bounds that fail
    ``valid_bounds`` raise :class:`~vibe.cardano.storage.chain_db.api.InvalidIteratorRange`.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.newIterator`` (Iterator.hs:238-489).
    """
    return _Planner(it_env, get_it_env, registry, block_component, from_, to).new_iterator()


class _Planner[Blk]:
    """The ``where`` block of ``newIterator`` (Iterator.hs:263-489)."""

    def __init__(
        self,
        it_env: IteratorEnv[Blk],
        get_it_env: Callable[[], IteratorEnv[Blk]],
        registry: Any,
        block_component: BlockComponentSpec,
        from_: StreamFrom,
        to: StreamTo,
    ) -> None:
        self.env = it_env
        self.get_it_env = get_it_env
        self.registry = registry
        self.component = block_component
        self.from_ = from_
        self.to = to
        self.trace = it_env.tracer

    def new_iterator(self) -> UnknownRange | Iterator[Any]:
        """Iterator.hs:254-262."""
        if not valid_bounds(self.from_, self.to):
            raise InvalidIteratorRange(self.from_, self.to)
        res = self.start()
        if isinstance(res, MissingBlock | ForkTooOld):
            self.trace(UnknownRangeRequested(res))
        return res

    def start(self) -> UnknownRange | Iterator[Any]:
        """Use the ImmutableDB tip to decide where to look first (Iterator.hs:270-337)."""
        end_point = self.to.point
        tip = self.env.immutable_db.get_tip()
        if isinstance(tip, Origin):
            return self.find_path_in_volatile_db()
        if end_point.slot < tip.slot_no:
            # The end point is < the tip of the ImmutableDB.
            return self.stream_from_immutable_db()
        if end_point.slot == tip.slot_no:
            if end_point.hash == tip.hash:
                # The end point == the tip of the ImmutableDB.
                return self.stream_from_immutable_db()
            if not tip.is_ebb:
                # Cases 1-3 (Iterator.hs:294-305, 325-333): a 'MissingBlock'
                # from the ImmutableDB becomes the more correct 'ForkTooOld'.
                res = self.stream_from_immutable_db()
                if isinstance(res, MissingBlock | ForkTooOld):
                    return ForkTooOld(self.from_)
                return res
            # Cases 4-6 (Iterator.hs:306-316, 334-335).
            return self.find_path_in_volatile_db()
        # The end point is > the tip of the ImmutableDB.
        return self.find_path_in_volatile_db()

    def find_path_in_volatile_db(self) -> UnknownRange | Iterator[Any]:
        """PRECONDITION: the upper bound >= the ImmutableDB tip (Iterator.hs:339-350)."""
        path = compute_path_volatile_db(self.env.volatile_db, self.from_, self.to)
        if isinstance(path, NotInVolatileDB):
            return ForkTooOld(self.from_)
        if isinstance(path, CompletelyInVolatileDB):
            if path.points:
                return self.stream_from_volatile_db(path.points)
            return self.empty_iterator()
        return self.stream_from_both(path.predecessor, path.points)

    def stream_from_volatile_db(self, pts: tuple[RealPoint, ...]) -> Iterator[Any]:
        """Iterator.hs:352-355."""
        self.trace(StreamFromVolatileDB(self.from_, self.to, pts))
        return self.create_iterator(InVolatileDB(self.from_, pts))

    def stream_from_immutable_db(self) -> UnknownRange | Iterator[Any]:
        """Iterator.hs:357-360."""
        self.trace(StreamFromImmutableDB(self.from_, self.to))
        return self.stream_from_immutable_db_helper(self.to)

    def stream_from_immutable_db_helper(self, to_: StreamTo) -> UnknownRange | Iterator[Any]:
        """``ImmutableDB.stream`` checks the hashes at both bounds (Iterator.hs:362-377)."""
        imm_it = self.env.immutable_db.stream(_with_point(self.component), self.from_, to_)
        if _is_missing(imm_it):
            return _missing_block_to_unknown_range(imm_it)
        return self.create_iterator(InImmutableDB(self.from_, imm_it, StreamToBound(to_)))

    def stream_from_both(
        self, pred_hash: bytes, pts: tuple[RealPoint, ...]
    ) -> UnknownRange | Iterator[Any]:
        """Only the current ImmutableDB tip may be the switchover point (Iterator.hs:379-433)."""
        self.trace(StreamFromBoth(self.from_, self.to, pts))
        tip = self.env.immutable_db.get_tip()
        if isinstance(tip, Origin):
            # The ImmutableDB is empty.
            return ForkTooOld(self.from_)
        pt = tip_to_real_point(tip)
        if pt.hash == pred_hash:
            # The incomplete path fits onto the tip of the ImmutableDB.
            if pts:
                return self.start_stream(pt, pts)
            # The path in the VolatileDB is empty (Iterator.hs:404-409).
            return self.stream_from_immutable_db_helper(StreamToInclusive(pt))
        # The path doesn't fit onto the tip; it may have moved since the path
        # was built (Iterator.hs:411-416).
        if pt not in pts:
            # The path never fitted onto the tip of the ImmutableDB.
            return ForkTooOld(self.from_)
        rest = pts[pts.index(pt) + 1 :]
        if rest:
            # Blocks of the path moved to the ImmutableDB: shift the switchover.
            return self.start_stream(pt, rest)
        # The tip is the end of the path: stream the ImmutableDB alone, to the
        # tip (Iterator.hs:427-433).
        return self.stream_from_immutable_db_helper(StreamToInclusive(pt))

    def start_stream(
        self, imm_tip: RealPoint, pts: tuple[RealPoint, ...]
    ) -> UnknownRange | Iterator[Any]:
        """Iterator.hs:435-451."""
        imm_end = SwitchToVolatileDBFrom(StreamToInclusive(imm_tip), pts)
        imm_it = self.env.immutable_db.stream(
            _with_point(self.component), self.from_, StreamToInclusive(imm_tip)
        )
        if _is_missing(imm_it):
            return _missing_block_to_unknown_range(imm_it)
        return self.create_iterator(InImmutableDB(self.from_, imm_it, imm_end))

    def make_iterator(self, register: bool, it_state: IteratorState) -> Iterator[Any]:
        """Iterator.hs:453-476. The registered closer uses ``it_env`` itself, not
        ``get_it_env``, so it still works once the ChainDB is closed (:464-467).
        """
        env = self.env
        key = self.make_new_iterator_key()
        it = _ChainDbIterator(self.get_it_env, self.registry, self.component, key, it_state)
        if register:
            with env.lock:
                env.iterators[key] = lambda: _impl_iterator_close(it, key, env)
        return it

    def empty_iterator(self) -> Iterator[Any]:
        """Iterator.hs:478-479: closed from the start and not registered."""
        return self.make_iterator(False, CLOSED)

    def create_iterator(self, it_state: IteratorState) -> Iterator[Any]:
        """``makeIterator`` + register it in ``cdbIterators`` (Iterator.hs:481-483)."""
        return self.make_iterator(True, it_state)

    def make_new_iterator_key(self) -> IteratorKey:
        """Iterator.hs:485-489."""
        env = self.env
        with env.lock:
            key = IteratorKey(env.next_iterator_key)
            env.next_iterator_key += 1
        return key


# ---------------------------------------------------------------------------
# The iterator (Iterator.hs:468-476, :506-520, :624-825)
# ---------------------------------------------------------------------------


class _ChainDbIterator[Blk]:
    """The ``Iterator`` record ``makeIterator`` returns (Iterator.hs:468-476).

    ``_state`` is the iterator's ``StrictTVar (IteratorState m blk b)``.
    """

    __slots__ = ("_component", "_get_it_env", "_key", "_registry", "_state")

    def __init__(
        self,
        get_it_env: Callable[[], IteratorEnv[Blk]],
        registry: Any,
        component: BlockComponentSpec,
        key: IteratorKey,
        state: IteratorState,
    ) -> None:
        self._get_it_env = get_it_env
        self._registry = registry
        self._component = component
        self._key = key
        self._state: IteratorState = state

    async def iterator_next(self) -> IteratorExhausted | IteratorResult[Any] | IteratorBlockGCed:
        """``getItEnv $ implIteratorNext registry varItState blockComponent`` (Iterator.hs:470-472)."""
        return _impl_iterator_next(self, self._get_it_env())

    async def iterator_close(self) -> None:
        """``getItEnv $ implIteratorClose varItState iteratorKey`` (Iterator.hs:473-475)."""
        _impl_iterator_close(self, self._key, self._get_it_env())


def _impl_iterator_close(
    it: _ChainDbIterator[Any], key: IteratorKey, env: IteratorEnv[Any]
) -> None:
    """Close the iterator and remove it from the map of iterators. Idempotent.

    Haskell: ``implIteratorClose`` (Iterator.hs:506-520).
    """
    # One masked section, as the ``atomically`` it stands for: a throw cannot
    # leave the iterator dropped from the map with its state still open
    # (M7.7.12f row 6b).
    with env.lock.masked():
        env.iterators.pop(key, None)
        imm_it = _iterator_state_immutable_it(it._state)
        it._state = CLOSED
    if imm_it is not None:
        imm_it.close()


class _Done:
    """The ImmutableDB iterator is exhausted or past its bound (``Done``, Iterator.hs:817-821)."""

    __slots__ = ()


_DONE = _Done()


@dataclass(frozen=True, slots=True)
class _DoneAfter:
    """The last value of the ImmutableDB iterator (``DoneAfter``, Iterator.hs:822-823)."""

    value: tuple[Point, Any]


@dataclass(frozen=True, slots=True)
class _NotDone:
    """A value with more to come (``NotDone``, Iterator.hs:824-825)."""

    value: tuple[Point, Any]


def _select_result(imm_it: ImmIterator[tuple[Point, Any]]) -> _Done | _DoneAfter | _NotDone:
    """Step the ImmutableDB iterator; close it on ``Done`` or ``DoneAfter``.

    Haskell: ``selectResult`` (Iterator.hs:794-815).
    """
    it_res = imm_it.next()
    has_next = imm_it.has_next() is not None
    if isinstance(it_res, ImmIteratorResult):
        if has_next:
            return _NotDone(it_res.value)
        imm_it.close()
        return _DoneAfter(it_res.value)
    return _DONE


def _impl_iterator_next(
    it: _ChainDbIterator[Any], env: IteratorEnv[Any]
) -> IteratorExhausted | IteratorResult[Any] | IteratorBlockGCed:
    """The next block component of the stream.

    Haskell: ``implIteratorNext`` (Iterator.hs:624-641).
    """
    st = it._state
    if isinstance(st, Closed):
        return IteratorExhausted()
    if isinstance(st, InImmutableDB):
        return _next_in_immutable_db(it, env, st.continue_after, st.immutable_iterator, st.end)
    if isinstance(st, InImmutableDBRetry):
        return _next_in_immutable_db_retry(
            it, env, st.continue_from, st.immutable_iterator, st.points
        )
    return _next_in_volatile_db(it, env, st.continue_from, st.points)


def _next_in_volatile_db(
    it: _ChainDbIterator[Any],
    env: IteratorEnv[Any],
    continue_from: StreamFrom,
    pts: tuple[RealPoint, ...],
) -> IteratorExhausted | IteratorResult[Any] | IteratorBlockGCed:
    """Read the next block while in the ``InVolatileDB`` state.

    ``continue_from`` opens an ImmutableDB iterator at the first point, in
    case that block was copied there and garbage-collected.

    Haskell: ``nextInVolatileDB`` (Iterator.hs:645-705).
    """
    pt, rest = pts[0], pts[1:]
    b = env.volatile_db.get_block_component(it._component, pt.hash)
    if b is None:
        # Block is missing.
        env.tracer(BlockMissingFromVolatileDB(pt))
        tip = env.immutable_db.get_tip()
        if isinstance(tip, Origin):
            # GC only runs after blocks were copied, so the ImmutableDB
            # cannot be empty here (Iterator.hs:672-679).
            raise RuntimeError("nextInVolatileDB: impossible")
        err_or_it = env.immutable_db.stream(
            _with_point(it._component), continue_from, StreamToInclusive(tip_to_real_point(tip))
        )
        if _is_missing(err_or_it):
            # The block was not found in the ImmutableDB, it must have been
            # garbage-collected. The state is left as it is (Iterator.hs:691-693).
            env.tracer(BlockGCedFromVolatileDB(pt))
            return IteratorBlockGCed(pt)
        return _next_in_immutable_db_retry(it, env, None, err_or_it, pts)
    if rest:
        # Block is there.
        it._state = InVolatileDB(StreamFromExclusive(real_point_to_point(pt)), rest)
        return IteratorResult(b)
    # No more points, so we can stop.
    it._state = CLOSED
    return IteratorResult(b)


def _next_in_immutable_db(
    it: _ChainDbIterator[Any],
    env: IteratorEnv[Any],
    continue_from: StreamFrom,
    imm_it: ImmIterator[tuple[Point, Any]],
    imm_end: InImmutableDBEnd,
) -> IteratorExhausted | IteratorResult[Any] | IteratorBlockGCed:
    """Read the next block while in the ``InImmutableDB`` state.

    Haskell: ``nextInImmutableDB`` (Iterator.hs:707-733).
    """
    res = _select_result(imm_it)
    if isinstance(res, _NotDone):
        pt, b = res.value
        it._state = InImmutableDB(StreamFromExclusive(pt), imm_it, imm_end)
        return IteratorResult(b)
    if isinstance(res, _DoneAfter):
        pt, b = res.value
        if isinstance(imm_end, SwitchToVolatileDBFrom):
            it._state = InVolatileDB(StreamFromExclusive(pt), imm_end.points)
        else:
            it._state = CLOSED
        return IteratorResult(b)
    if isinstance(imm_end, SwitchToVolatileDBFrom):
        return _next_in_volatile_db(it, env, continue_from, imm_end.points)
    # No need to switch to the VolatileDB, so we can stop.
    it._state = CLOSED
    return IteratorExhausted()


def _next_in_immutable_db_retry(
    it: _ChainDbIterator[Any],
    env: IteratorEnv[Any],
    mb_continue_from: StreamFrom | None,
    imm_it: ImmIterator[tuple[Point, Any]],
    pts: tuple[RealPoint, ...],
) -> IteratorExhausted | IteratorResult[Any] | IteratorBlockGCed:
    """Read the next block while in the ``InImmutableDBRetry`` state.

    The blocks we suspect were copied to the ImmutableDB must match the
    expected points. ``mb_continue_from`` is ``None`` iff the ImmutableDB
    iterator was just opened and nothing was streamed from it yet.

    Haskell: ``nextInImmutableDBRetry`` (Iterator.hs:735-792).
    """
    expected_pt, rest = pts[0], pts[1:]
    expected = real_point_to_point(expected_pt)
    res = _select_result(imm_it)
    if isinstance(res, _NotDone) and res.value[0] == expected:
        env.tracer(BlockWasCopiedToImmutableDB(expected_pt))
        continue_from = StreamFromExclusive(expected)
        if not rest:
            it._state = CLOSED
            imm_it.close()
        else:
            it._state = InImmutableDBRetry(continue_from, imm_it, rest)
        return IteratorResult(res.value[1])
    if isinstance(res, _DoneAfter) and res.value[0] == expected:
        # 'selectResult' has closed the ImmutableDB iterator already.
        env.tracer(BlockWasCopiedToImmutableDB(expected_pt))
        continue_from = StreamFromExclusive(expected)
        if not rest:
            it._state = CLOSED
        else:
            it._state = InVolatileDB(continue_from, rest)
            env.tracer(SwitchBackToVolatileDB())
        return IteratorResult(res.value[1])
    # Point mismatch or 'Done'. Close the ImmutableDB iterator (idempotent).
    imm_it.close()
    if mb_continue_from is None:
        # The iterator was just opened: the block is in neither DB.
        it._state = CLOSED
        env.tracer(BlockGCedFromVolatileDB(expected_pt))
        return IteratorBlockGCed(expected_pt)
    # We streamed something from the ImmutableDB: look in the VolatileDB again.
    env.tracer(SwitchBackToVolatileDB())
    return _next_in_volatile_db(it, env, mb_continue_from, pts)


# ---------------------------------------------------------------------------
# closeAllIterators (Iterator.hs:832-839)
# ---------------------------------------------------------------------------


def close_all_iterators(env: IteratorEnv[Any]) -> None:
    """Close every open iterator; each closer removes its own entry. Works on a closed ChainDB.

    Haskell takes the ``ChainDbEnv`` and reads ``cdbIterators``; here the map
    is ``env.iterators``. It is read in one locked section, then the closers
    run (each takes the lock itself), as Haskell reads the map in one
    ``atomically`` and then runs them.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Iterator.closeAllIterators`` (Iterator.hs:832-839).
    """
    with env.lock:
        closers = list(env.iterators.values())
    for closer in closers:
        closer()
