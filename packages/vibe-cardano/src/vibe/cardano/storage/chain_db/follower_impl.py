"""ChainDB followers: follow the current chain across the ImmutableDB and the in-memory fragment.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Follower``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Follower.hs,
cited below as ``Follower.hs``), the follower parts of ``ChainDB.Impl.Types``
(``FollowerKey``, ``FollowerHandle``, ``FollowerState``, ``FollowerRollState``,
``TraceFollowerEvent``; ``Impl/Types.hs:465-537, 1051-1073``) and the two
lookups of ``ChainDB.Impl.Query`` a follower makes
(``getAnyKnownBlockComponent`` and ``getAnyBlockComponent``,
``Impl/Query.hs:558-626``). Plan module 6.5, follower half (m7.6.5b). It fills
the contract :mod:`vibe.cardano.storage.chain_db.follower`; that module
cannot hold the implementation for the reason
:mod:`~vibe.cardano.storage.chain_db.iterator_impl` gives.

What a follower does (``Follower.hs:199-212``, ``Impl/Types.hs:492-533``):

* it starts at genesis (``FollowerInit``, which is ``RollBackTo genesis``
  without an open ImmutableDB iterator);
* while its position is older than the in-memory fragment ``cdbChain`` it
  streams from the ImmutableDB (``FollowerInImmutableDB``), and when that
  iterator is exhausted at the ImmutableDB tip it switches to the fragment
  (``FollowerInMem``);
* a fork switch moves a follower whose position is on the orphaned suffix
  to ``RollBackTo`` the intersection (:func:`switch_fork`), so its next
  instruction is that rollback;
* ``follower_forward`` takes the first offered point on the chain, or returns
  ``None`` (the chain-sync server answers ``IntersectNotFound``).

Python shape, as in :mod:`~vibe.cardano.storage.chain_db.iterator_impl`:

* ``FollowerEnv`` is the part of ``ChainDbEnv`` followers read: the two
  DBs, ``cdbChain`` (only ``icWithoutTime``: followers never read the
  fragment with times), ``cdbTentativeHeader``, ``cdbFollowers``,
  ``cdbNextFollowerKey``, the tracer and the codec config's
  ``encodeDiskDep``. The ChainDB environment
  (:class:`~vibe.cardano.storage.chain_db.types.ChainDbEnv`, plan module 6.7)
  holds one as its ``follower_env`` view, sharing its lock and its one copy
  of ``cdbChain``.
  The ``atomically`` blocks are sections under ``FollowerEnv.lock``; a
  follower's ``StrictTVar`` state is an attribute holding an immutable
  state value, written whole.
* ``getEnv`` is ``get_env``, a function returning the environment that
  raises :class:`~vibe.cardano.storage.chain_db.api.ClosedDBError` once the
  ChainDB is closed.
* The ImmutableDB and VolatileDB calls are synchronous, so the follower
  methods read inline in the coroutine. ``followerInstructionBlocking``'s
  ``blockUntilJust`` (an STM ``retry``) waits for
  :meth:`FollowerEnv.write_chain` or :meth:`FollowerEnv.write_tentative_header`,
  the only writers of the two variables it reads.
* The ``ResourceRegistry`` argument is accepted and not used, as for the
  iterators: the M7.2 ImmutableDB ``stream`` takes none.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import (
    ORIGIN,
    AddBlock,
    ChainUpdate,
    Origin,
    Point,
    PointOrOrigin,
    RollBack,
)
from vibe.cardano.storage.chain_db.api import (
    ChainDbMissingBlock,
    ClosedFollowerError,
)
from vibe.cardano.storage.chain_db.follower import ChainType, Follower
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    BlockComponentSpec,
    EmptySlot,
    GetApply,
    GetPure,
    ImmutableDB,
    NewerThanTip,
    WrongHash,
    get_tip_point,
    get_tip_slot,
    stream_after_known_point,
    stream_after_point,
)
from vibe.cardano.storage.immutable_db.api import Iterator as ImmIterator
from vibe.cardano.storage.immutable_db.api import IteratorResult as ImmIteratorResult
from vibe.cardano.storage.volatile_db.api import VolatileDB
from vibe.core.resource_registry import MaskedLock

__all__ = [
    "FOLLOWER_INIT",
    "NEW_FOLLOWER",
    "FollowerEnv",
    "FollowerHandle",
    "FollowerInImmutableDB",
    "FollowerInMem",
    "FollowerInit",
    "FollowerKey",
    "FollowerNewImmIterator",
    "FollowerNoLongerInMem",
    "FollowerRollState",
    "FollowerState",
    "FollowerSwitchToMem",
    "NewFollower",
    "RollBackTo",
    "RollForwardFrom",
    "TraceFollowerEvent",
    "close_all_followers",
    "follower_roll_state_point",
    "get_any_block_component",
    "get_any_known_block_component",
    "new_follower",
    "notify_switch_fork",
    "switch_fork",
]


# ---------------------------------------------------------------------------
# FollowerKey, FollowerRollState, FollowerState (ChainDB.Impl.Types)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, order=True)
class FollowerKey:
    """The key of an open follower in ``cdbFollowers``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerKey`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:465-469),
    a newtype over ``Word``.
    """

    key: int


@dataclass(frozen=True, slots=True)
class RollBackTo:
    """The position is unknown; the next instruction is a rollback to ``point``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.RollBackTo`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:524-530).
    """

    point: PointOrOrigin


@dataclass(frozen=True, slots=True)
class RollForwardFrom:
    """The follower is at ``point``; the next instruction adds the block after it.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.RollForwardFrom`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:528-531).
    """

    point: PointOrOrigin


type FollowerRollState = RollBackTo | RollForwardFrom
"""Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerRollState`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:524-531), deriving ``Eq``."""


def follower_roll_state_point(rs: FollowerRollState) -> PointOrOrigin:
    """The point to roll back to or forward from.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.followerRollStatePoint`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:535-537).
    """
    return rs.point


class FollowerInit:
    """The initial state, equivalent to ``RollBackTo genesis`` with no iterator opened yet.

    Opening an ImmutableDB iterator after genesis costs index reads, and the
    user almost always moves the follower forward first, so the iterator is
    only opened when it is needed.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerInit`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:493-506). A singleton.
    """

    __slots__ = ()
    _instance: FollowerInit | None = None

    def __new__(cls) -> FollowerInit:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "FollowerInit"


FOLLOWER_INIT = FollowerInit()


@dataclass(frozen=True, slots=True)
class FollowerInImmutableDB:
    """Reading from the ImmutableDB; the iterator yields ``(point, component)``.

    INVARIANT: the predecessor of the next block ``immutable_iterator``
    streams is the block at ``follower_roll_state_point(roll_state)``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerInImmutableDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:507-518).
    """

    roll_state: FollowerRollState
    immutable_iterator: ImmIterator[tuple[PointOrOrigin, Any]]


@dataclass(frozen=True, slots=True)
class FollowerInMem:
    """Reading from the in-memory current chain fragment.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerInMem`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:519-520).
    """

    roll_state: FollowerRollState


type FollowerState = FollowerInit | FollowerInImmutableDB | FollowerInMem
"""Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerState`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:492-521)."""


@dataclass(eq=False, slots=True)
class FollowerHandle:
    """A follower in ``cdbFollowers``, whatever its block component.

    ``switch_fork`` receives the suffix of the old chain anchored at the
    intersection with the new one (it is part of the caller's ``atomically``
    block in Haskell, so it must not block); ``close`` releases the
    follower's resources without removing it from the map (that is
    :func:`close_all_followers`' job).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerHandle`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:472-489).
    """

    chain_type: ChainType
    switch_fork: Callable[[AnchoredFragment[Any]], None]
    close: Callable[[], None]


# ---------------------------------------------------------------------------
# TraceFollowerEvent (ChainDB.Impl.Types)
# ---------------------------------------------------------------------------


class NewFollower:
    """A new follower was created.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.NewFollower`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1052-1053). A singleton.
    """

    __slots__ = ()
    _instance: NewFollower | None = None

    def __new__(cls) -> NewFollower:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "NewFollower"


NEW_FOLLOWER = NewFollower()


@dataclass(frozen=True, slots=True)
class FollowerNoLongerInMem:
    """The follower's point left the in-memory fragment; it switches to the ImmutableDB.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerNoLongerInMem`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1054-1057).
    """

    roll_state: FollowerRollState


@dataclass(frozen=True, slots=True)
class FollowerSwitchToMem:
    """The follower reached the ImmutableDB tip and switches to the in-memory fragment.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerSwitchToMem`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1058-1064):
    the follower's point and the slot of the ImmutableDB tip (``ORIGIN`` or an int).
    """

    point: PointOrOrigin
    slot_no_at_immutable_db_tip: Origin | int


@dataclass(frozen=True, slots=True)
class FollowerNewImmIterator:
    """The ImmutableDB iterator was exhausted but the ImmutableDB grew: open a new one.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.FollowerNewImmIterator`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1065-1072).
    """

    point: PointOrOrigin
    slot_no_at_immutable_db_tip: Origin | int


type TraceFollowerEvent = (
    NewFollower | FollowerNoLongerInMem | FollowerSwitchToMem | FollowerNewImmIterator
)
"""Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.TraceFollowerEvent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:1051-1073)."""


def _no_trace(_ev: TraceFollowerEvent) -> None:
    return None


# ---------------------------------------------------------------------------
# FollowerEnv
# ---------------------------------------------------------------------------


@dataclass(eq=False, slots=True)
class FollowerEnv[Blk, Hdr]:
    r"""What followers read and write of the ChainDB environment.

    * ``chain``: ``icWithoutTime`` of ``cdbChain``, the current chain's
      headers not yet copied to the ImmutableDB (anchored at its tip);
    * ``tentative_header``: ``cdbTentativeHeader`` (``None`` is ``SNothing``);
    * ``followers``, ``next_follower_key``: ``cdbFollowers`` and
      ``cdbNextFollowerKey``;
    * ``unnest``: ``unnest`` followed by the codec config's
      ``encodeDiskDep`` (Follower.hs:342-348): a header's nested context and
      its serialisation as stored inside its block (the original bytes);
    * ``lock`` makes the ``atomically`` sections atomic. It is a re-entrant
      :class:`~vibe.core.resource_registry.MaskedLock` (M7.7.12f, survey row
      6b): a ``throwTo`` into a section (a teardown cancel of
      ``addBlockRunner``) can never leave it held for ``closeDB``'s
      ``close_all_followers`` to wait on. Haskell has no lock here:
      ``cdbChain`` and ``cdbFollowers`` are ``StrictTVar``\ s.

    Write ``chain`` and ``tentative_header`` with :meth:`write_chain` and
    :meth:`write_tentative_header`, so blocked ``follower_instruction_blocking``
    calls wake up. Inside a ChainDB, write ``cdbChain`` with
    ``ChainDbEnv.write_chain`` instead, which also keeps ``icWithTime`` in step.

    Haskell: the fields of ``Ouroboros.Consensus.Storage.ChainDB.Impl.Types.ChainDbEnv`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Types.hs:295-389)
    the follower code reads (``cdbImmutableDB``, ``cdbVolatileDB``,
    ``cdbChain``, ``cdbTentativeHeader``, ``cdbFollowers``,
    ``cdbNextFollowerKey``, ``cdbTracer``, ``configCodec cdbTopLevelConfig``).
    """

    immutable_db: ImmutableDB[Blk]
    volatile_db: VolatileDB[Blk]
    unnest: Callable[[Hdr], tuple[object, bytes]]
    chain: AnchoredFragment[Hdr] = field(
        default_factory=lambda: AnchoredFragment.empty(ANCHOR_GENESIS)
    )
    tentative_header: Hdr | None = None
    tracer: Callable[[TraceFollowerEvent], None] = _no_trace
    followers: dict[FollowerKey, FollowerHandle] = field(default_factory=dict)
    next_follower_key: int = 0
    lock: MaskedLock = field(default_factory=lambda: MaskedLock(reentrant=True))
    _waiters: list[tuple[asyncio.AbstractEventLoop, asyncio.Event]] = field(default_factory=list)

    def write_chain(self, chain: AnchoredFragment[Hdr]) -> None:
        """``writeTVar cdbChain``: set the fragment and wake blocked followers."""
        with self.lock:
            self.chain = chain
            self._wake()

    def write_tentative_header(self, hdr: Hdr | None) -> None:
        """``writeTVar cdbTentativeHeader``: set it and wake blocked followers."""
        with self.lock:
            self.tentative_header = hdr
            self._wake()

    def _wake(self) -> None:
        waiters, self._waiters = self._waiters, []
        for loop, ev in waiters:
            try:
                loop.call_soon_threadsafe(ev.set)
            except RuntimeError:  # that loop has closed: nobody is waiting there any more
                pass

    def _register_waiter(self) -> asyncio.Event:
        """Called under ``lock`` by a transaction about to ``retry``."""
        ev = asyncio.Event()
        self._waiters.append((asyncio.get_running_loop(), ev))
        return ev

    def _unregister_waiter(self, ev: asyncio.Event) -> None:
        """Drop ``ev``'s registration, if a write has not already taken it.

        A ``retry`` that ends without a wake-up (the re-check period ran out,
        or the waiting coroutine was cancelled) leaves no registration behind,
        as a GHC transaction blocked in ``retry`` leaves its ``TVar`` watch
        queues when it is woken or interrupted: an abandoned waiter would
        otherwise stay until the next write, which would then wake a loop that
        may have closed.
        """
        with self.lock:
            self._waiters = [w for w in self._waiters if w[1] is not ev]


# ---------------------------------------------------------------------------
# Query.getAnyBlockComponent / getAnyKnownBlockComponent (Impl/Query.hs)
# ---------------------------------------------------------------------------


def get_any_block_component(
    immutable_db: ImmutableDB[Any],
    volatile_db: VolatileDB[Any],
    component: BlockComponentSpec,
    point: RealPoint,
) -> Any | None:
    """``component`` of the block at ``point`` from the VolatileDB, else the ImmutableDB, else ``None``.

    The VolatileDB is asked first: a block copied to the ImmutableDB and
    then garbage-collected between reading the ImmutableDB tip and the
    VolatileDB lookup would otherwise be missed. If it is not there, a slot
    after the ImmutableDB tip means the block is unknown.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Query.getAnyBlockComponent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Query.hs:576-622).
    """
    mb = volatile_db.get_block_component(component, point.hash)
    if mb is not None:
        return mb
    imm_tip_slot = get_tip_slot(immutable_db)
    # ``NotOrigin slot > immTipSlot``: Origin is below every slot.
    if isinstance(imm_tip_slot, Origin) or point.slot > imm_tip_slot:
        return None
    res = immutable_db.get_block_component(component, point)
    if isinstance(res, EmptySlot | WrongHash | NewerThanTip):
        return None
    return res


def get_any_known_block_component(
    immutable_db: ImmutableDB[Any],
    volatile_db: VolatileDB[Any],
    component: BlockComponentSpec,
    point: RealPoint,
) -> Any:
    """Like :func:`get_any_block_component`; a missing block raises ``ChainDbMissingBlock`` (disk failure).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Query.getAnyKnownBlockComponent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Query.hs:555-574)
    with ``mustExist`` (:624-626).
    """
    b = get_any_block_component(immutable_db, volatile_db, component, point)
    if b is None:
        raise ChainDbMissingBlock(point)
    return b


# ---------------------------------------------------------------------------
# Helpers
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
    """``(,) <$> getPoint <*> blockComponent`` (Follower.hs:282, :412, :514)."""
    return GetApply(GetApply(GetPure(_pair), _GET_POINT), component)


def _header_point(hdr: Any) -> Point:
    """``headerPoint``."""
    f = hdr.get_header_fields()
    return Point(slot=f.slot, hash=f.hash)


def _header_real_point(hdr: Any) -> RealPoint:
    """``headerRealPoint``."""
    f = hdr.get_header_fields()
    return RealPoint(f.slot, f.hash)


def _close_follower_state(st: FollowerState) -> None:
    """Close the ImmutableDB iterator the state holds, if any.

    Haskell: ``closeFollowerState`` (Follower.hs:189-197).
    """
    if isinstance(st, FollowerInImmutableDB):
        # The main reason followers are closed: this iterator holds a file handle.
        st.immutable_iterator.close()


# ---------------------------------------------------------------------------
# newFollower (Follower.hs:92-165)
# ---------------------------------------------------------------------------


async def new_follower[Blk, Hdr](
    env: FollowerEnv[Blk, Hdr],
    get_env: Callable[[], FollowerEnv[Blk, Hdr]],
    registry: Any,
    chain_type: ChainType,
    block_component: BlockComponentSpec,
) -> Follower[Any]:
    """Open a follower of the current chain (``chain_type``), starting at genesis.

    ``get_env`` gives the environment to every later call; it raises
    ``ClosedDBError`` once the ChainDB is closed. Haskell runs ``newFollower``
    under ``getEnv`` too, so call it with ``env = get_env()``.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Follower.newFollower`` (Follower.hs:92-129).
    Its two transactions need not be one (Follower.hs:106).
    """
    with env.lock:
        key = FollowerKey(env.next_follower_key)
        env.next_follower_key += 1
    flr = _ChainDbFollower(get_env, key, chain_type, registry, block_component)
    handle = FollowerHandle(
        chain_type=chain_type,
        switch_fork=lambda old_suffix: flr._switch_fork(old_suffix),
        close=flr._fh_close,
    )
    with env.lock:
        env.followers[key] = handle
    env.tracer(NEW_FOLLOWER)
    return flr


class _ChainDbFollower[Blk, Hdr]:
    """The ``Follower`` record ``makeNewFollower`` returns (Follower.hs:131-165).

    ``_state`` is the follower's ``StrictTVar (FollowerState m blk b)``.
    """

    __slots__ = ("_chain_type", "_component", "_get_env", "_key", "_registry", "_state")

    def __init__(
        self,
        get_env: Callable[[], FollowerEnv[Blk, Hdr]],
        key: FollowerKey,
        chain_type: ChainType,
        registry: Any,
        component: BlockComponentSpec,
    ) -> None:
        self._get_env = get_env
        self._key = key
        self._chain_type = chain_type
        self._registry = registry
        self._component = component
        self._state: FollowerState = FOLLOWER_INIT

    # -- FollowerHandle (Follower.hs:116-129) --------------------------------

    def _fh_close(self) -> None:
        """``fhClose``: only called by ``closeAllFollowers``; releases resources, no open check."""
        _close_follower_state(self._state)

    def _switch_fork(self, old_suffix: AnchoredFragment[Any]) -> None:
        """``fhSwitchFork = modifyTVar varFollower . switchFork`` (Follower.hs:127-128)."""
        self._state = switch_fork(old_suffix, self._state)

    # -- the Follower record --------------------------------------------------

    def _get_follower(self) -> FollowerEnv[Blk, Hdr]:
        """The environment, if the ChainDB and this follower are open.

        Haskell: ``getFollower`` (Follower.hs:58-75): ``ClosedDBError``, then
        ``ClosedFollowerError``.
        """
        env = self._get_env()
        with env.lock:
            if self._key not in env.followers:
                raise ClosedFollowerError()
        return env

    async def follower_instruction(self) -> ChainUpdate[Any] | None:
        """Haskell: ``followerInstruction`` (Follower.hs:148-151): ``instructionHelper ... id``."""
        env = self._get_follower()
        return await _instruction_helper(self, env, blocking=False)

    async def follower_instruction_blocking(self) -> ChainUpdate[Any]:
        """Haskell: ``followerInstructionBlocking`` (Follower.hs:153-157): ``fmap Identity . blockUntilJust``."""
        env = self._get_follower()
        res = await _instruction_helper(self, env, blocking=True)
        assert res is not None
        return res

    async def follower_forward(self, points: Sequence[PointOrOrigin]) -> PointOrOrigin | None:
        """Haskell: ``followerForward`` (Follower.hs:159-162) via ``forward`` (:444-538)."""
        env = self._get_follower()
        return _forward(self, env, points)

    async def follower_close(self) -> None:
        """Haskell: ``followerClose = getEnv h $ close followerKey varFollower`` (Follower.hs:164-187).

        Idempotent; raises ``ClosedDBError`` only through ``get_env``.
        """
        env = self._get_env()
        # If the key is not in the map, the follower was closed already.
        with env.lock:
            env.followers.pop(self._key, None)
            st = self._state
        _close_follower_state(st)


# ---------------------------------------------------------------------------
# instructionHelper (Follower.hs:199-415) and instructionSTM (:417-442)
# ---------------------------------------------------------------------------


def _current_chain_by_type(
    env: FollowerEnv[Any, Any], chain_type: ChainType
) -> AnchoredFragment[Any]:
    """``getCurrentChainByType`` (Follower.hs:293-300); call under ``env.lock``."""
    cur = env.chain
    if chain_type is ChainType.SelectedChain:
        return cur
    if env.tentative_header is not None:
        return cur.add_block(env.tentative_header)
    return cur


def _instruction_stm(
    roll_state: FollowerRollState,
    cur_chain: AnchoredFragment[Any],
    save_roll_state: Callable[[FollowerRollState], None],
) -> ChainUpdate[Any] | None:
    """The next instruction of a ``FollowerInMem`` follower, with the header as component.

    PRECONDITION (Haskell's ``assert``): the roll state's point is within
    the fragment's bounds.

    Haskell: ``instructionSTM`` (Follower.hs:417-442).
    """
    assert cur_chain.within_fragment_bounds(follower_roll_state_point(roll_state))
    if isinstance(roll_state, RollForwardFrom):
        hdr = cur_chain.successor_block(roll_state.point)
        if hdr is None:
            # There is no successor block because the follower is at the head.
            return None
        save_roll_state(RollForwardFrom(_header_point(hdr)))
        return AddBlock(hdr)
    save_roll_state(RollForwardFrom(roll_state.point))
    return RollBack(roll_state.point)


def _component_from_header(
    env: FollowerEnv[Any, Any], hdr: Any, component: BlockComponentSpec
) -> Any:
    """Read ``component`` for an in-memory header; the whole block is read only if needed.

    The raw header is the header re-serialised as it is stored in its block
    (``encodeDiskDep``), which is the original bytes.

    Haskell: ``getBlockComponentFromHeader`` (Follower.hs:313-348).
    """
    if isinstance(component, GetPure):
        return component.value
    if isinstance(component, GetApply):
        fn = _component_from_header(env, hdr, component.fn)
        return fn(_component_from_header(env, hdr, component.arg))
    match component:
        case (
            BlockComponent.GET_VERIFIED_BLOCK
            | BlockComponent.GET_BLOCK
            | BlockComponent.GET_RAW_BLOCK
            | BlockComponent.GET_BLOCK_SIZE
        ):
            return get_any_known_block_component(
                env.immutable_db, env.volatile_db, component, _header_real_point(hdr)
            )
        case BlockComponent.GET_HEADER:
            return hdr
        case BlockComponent.GET_RAW_HEADER:
            return env.unnest(hdr)[1]
        case BlockComponent.GET_HASH:
            return hdr.get_header_fields().hash
        case BlockComponent.GET_SLOT:
            return hdr.get_header_fields().slot
        case BlockComponent.GET_IS_EBB:
            return hdr.header_is_ebb() is not None
        case BlockComponent.GET_HEADER_SIZE:
            # The serialisation is in memory as an annotation: cheaper and
            # less stateful than the VolatileDB index (Follower.hs:325-329).
            return len(env.unnest(hdr)[1])
        case BlockComponent.GET_NESTED_CTXT:
            return env.unnest(hdr)[0]
    raise TypeError(f"not a block component: {component!r}")


def _header_update_to_component_update(
    env: FollowerEnv[Any, Any], update: ChainUpdate[Any] | None, component: BlockComponentSpec
) -> ChainUpdate[Any] | None:
    """``headerUpdateToBlockComponentUpdate`` (Follower.hs:305-308)."""
    if isinstance(update, AddBlock):
        return AddBlock(_component_from_header(env, update.block, component))
    return update


async def _in_mem_transaction(
    env: FollowerEnv[Any, Any],
    stm: Callable[[], ChainUpdate[Any] | None | _Left],
    blocking: bool,
) -> ChainUpdate[Any] | None | _Left:
    """Run ``stm`` under the lock; with ``blocking``, ``retry`` on ``None`` (``blockUntilJust``)."""
    while True:
        with env.lock:
            res = stm()
            if res is not None or not blocking:
                return res
            ev = env._register_waiter()
        try:
            await ev.wait()
        finally:
            env._unregister_waiter(ev)


@dataclass(frozen=True, slots=True)
class _Left:
    """``Left (rollState, mbImmIt)`` of ``instructionHelper``'s transaction (Follower.hs:240-265)."""

    roll_state: FollowerRollState
    immutable_iterator: ImmIterator[Any] | None


async def _instruction_helper(
    flr: _ChainDbFollower[Any, Any], env: FollowerEnv[Any, Any], blocking: bool
) -> ChainUpdate[Any] | None:
    """The next instruction; ``blocking`` waits at the tip of the in-memory chain.

    In the ``FollowerInImmutableDB`` state it never blocks: the next block
    is streamed from the ImmutableDB.

    Haskell: ``instructionHelper`` (Follower.hs:213-291).
    """

    def save(rs: FollowerRollState) -> None:
        flr._state = FollowerInMem(rs)

    def transaction() -> ChainUpdate[Any] | None | _Left:
        cur_chain = _current_chain_by_type(env, flr._chain_type)
        st = flr._state
        if isinstance(st, FollowerInit):
            return _Left(RollBackTo(ORIGIN), None)
        if isinstance(st, FollowerInImmutableDB):
            return _Left(st.roll_state, st.immutable_iterator)
        if cur_chain.within_fragment_bounds(follower_roll_state_point(st.roll_state)):
            # The point is still in the current chain fragment.
            return _instruction_stm(st.roll_state, cur_chain, save)
        # The point is no longer on the fragment: blocks must have moved to
        # the ImmutableDB ('switchFork' keeps it on the fragment on a fork).
        return _Left(st.roll_state, None)

    res = await _in_mem_transaction(env, transaction, blocking)
    if not isinstance(res, _Left):
        # In the 'FollowerInMem' state: convert the header to the component.
        return _header_update_to_component_update(env, res, flr._component)
    roll_state, imm_it = res.roll_state, res.immutable_iterator
    if imm_it is None:
        # From 'FollowerInMem' to 'FollowerInImmutableDB'. Haskell traces
        # 'FollowerNoLongerInMem' from 'FollowerInit' too (Follower.hs:245-246,
        # :277-278): both reach this branch with 'Nothing'.
        env.tracer(FollowerNoLongerInMem(roll_state))
        imm_it = stream_after_known_point(
            env.immutable_db, _with_point(flr._component), follower_roll_state_point(roll_state)
        )
    if isinstance(roll_state, RollForwardFrom):
        return await _roll_forward_immutable_db(flr, env, imm_it, roll_state.point, blocking)
    with env.lock:
        flr._state = FollowerInImmutableDB(RollForwardFrom(roll_state.point), imm_it)
    return RollBack(roll_state.point)


async def _roll_forward_immutable_db(
    flr: _ChainDbFollower[Any, Any],
    env: FollowerEnv[Any, Any],
    imm_it: ImmIterator[Any],
    pt: PointOrOrigin,
    blocking: bool,
) -> ChainUpdate[Any] | None:
    """Stream the next block from the ImmutableDB, or move to the fragment at its tip.

    Haskell: ``rollForwardImmutableDB`` (Follower.hs:358-415).
    """
    while True:
        nxt = imm_it.next()
        if isinstance(nxt, ImmIteratorResult):
            pt_, b = nxt.value
            with env.lock:
                flr._state = FollowerInImmutableDB(RollForwardFrom(pt_), imm_it)
            return AddBlock(b)
        # Exhausted (it closed itself); close again, idempotently, as Haskell
        # does to unregister the clean-up action.
        imm_it.close()
        # The end of the ImmutableDB when the iterator was opened: is it
        # still the end?
        point_at_imm_tip = get_tip_point(env.immutable_db)
        slot_at_imm_tip = _point_slot(point_at_imm_tip)
        cmp = _compare_with_origin(_point_slot(pt), slot_at_imm_tip)
        if cmp > 0:
            # The ImmutableDB somehow rolled back.
            raise RuntimeError("follower streamed beyond tip of the ImmutableDB")
        if cmp == 0 and pt == point_at_imm_tip:
            # The tip is still the same, so switch to the in-memory chain.
            env.tracer(FollowerSwitchToMem(pt, slot_at_imm_tip))

            def save(rs: FollowerRollState) -> None:
                flr._state = FollowerInMem(rs)

            def transaction() -> ChainUpdate[Any] | None:
                cur_chain = _current_chain_by_type(env, flr._chain_type)
                return _instruction_stm(RollForwardFrom(pt), cur_chain, save)

            fupdate = await _in_mem_transaction(env, transaction, blocking)
            assert not isinstance(fupdate, _Left)
            # Only the header: convert it to the right block component.
            return _header_update_to_component_update(env, fupdate, flr._component)
        # EQ with a different tip (an EBB was at the tip and the regular
        # block of its slot was appended) or LT (the ImmutableDB grew).
        env.tracer(FollowerNewImmIterator(pt, slot_at_imm_tip))
        imm_it = stream_after_known_point(env.immutable_db, _with_point(flr._component), pt)
        # Try again with the new iterator.


def _point_slot(p: PointOrOrigin) -> Origin | int:
    """``pointSlot``: ``WithOrigin SlotNo``."""
    return ORIGIN if isinstance(p, Origin) else p.slot


def _compare_with_origin(a: Origin | int, b: Origin | int) -> int:
    """``compare`` on ``WithOrigin SlotNo``: ``Origin`` is below every slot."""
    ka = -1 if isinstance(a, Origin) else a
    kb = -1 if isinstance(b, Origin) else b
    return (ka > kb) - (ka < kb)


# ---------------------------------------------------------------------------
# forward (Follower.hs:444-538)
# ---------------------------------------------------------------------------


def _forward(
    flr: _ChainDbFollower[Any, Any], env: FollowerEnv[Any, Any], points: Sequence[PointOrOrigin]
) -> PointOrOrigin | None:
    """Move to the first of ``points`` on the current chain; ``None`` if none is.

    Haskell: ``forward`` (Follower.hs:444-538): ``findM checkIfPointOnChain``.
    """
    for pt in points:
        if _check_if_point_on_chain(flr, env, pt):
            return pt
    return None


def _update_state(flr: _ChainDbFollower[Any, Any], new_state: FollowerState) -> Callable[[], None]:
    """Write ``new_state``; return the action closing the old state's iterator (call it after the section).

    Haskell: ``updateState`` (Follower.hs:527-538).
    """
    old = flr._state
    flr._state = new_state
    if isinstance(old, FollowerInImmutableDB):
        return old.immutable_iterator.close
    return lambda: None


def _check_if_point_on_chain(
    flr: _ChainDbFollower[Any, Any], env: FollowerEnv[Any, Any], pt: PointOrOrigin
) -> bool:
    """Haskell: ``checkIfPointOnChain`` (Follower.hs:460-525)."""
    with env.lock:
        # 'cdbChain', not 'Query.getCurrentChain' (only the last k headers):
        # the headers not yet copied to the ImmutableDB count too.
        cur_chain = env.chain
        st = flr._state
        if cur_chain.within_fragment_bounds(pt):
            # It's in the in-memory chain fragment.
            action = _update_state(flr, FollowerInMem(RollBackTo(pt)))
            in_mem = True
        else:
            in_mem = False
    if in_mem:
        action()
        return True
    # Not in the fragment, so older than k: it should be in the ImmutableDB,
    # if it is on our chain. Avoid ImmutableDB IO when the follower's state
    # already answers.
    if isinstance(st, FollowerInit) and isinstance(pt, Origin):
        # 'FollowerInit' is 'RollBackTo genesisPoint': nothing changes.
        return True
    if isinstance(st, FollowerInImmutableDB):
        if st.roll_state == RollBackTo(pt):
            # Already rolling back to it: keep the open iterator.
            return True
        if st.roll_state == RollForwardFrom(pt):
            # Already rolling forward from it: reuse the iterator, but the next
            # instruction is the rollback.
            with env.lock:
                flr._state = FollowerInImmutableDB(RollBackTo(pt), st.immutable_iterator)
            return True
    if isinstance(pt, Origin):
        # Genesis is always "in" the ImmutableDB.
        with env.lock:
            action = _update_state(flr, FOLLOWER_INIT)
        action()
        return True
    res = stream_after_point(env.immutable_db, _with_point(flr._component), pt)
    if isinstance(res, EmptySlot | WrongHash | NewerThanTip):
        # The point is not on the current chain.
        return False
    with env.lock:
        action = _update_state(flr, FollowerInImmutableDB(RollBackTo(pt), res))
    action()
    return True


# ---------------------------------------------------------------------------
# switchFork (Follower.hs:540-564) and closeAllFollowers (:566-576)
# ---------------------------------------------------------------------------


def switch_fork(old_suffix: AnchoredFragment[Any], st: FollowerState) -> FollowerState:
    """The follower's state after a switch away from ``old_suffix``.

    ``old_suffix`` is the suffix of the old chain anchored at the
    intersection with the new chain. A follower in memory whose point is on
    it (not counting the anchor) rolls back to the intersection; every other
    state is unchanged (a follower in the ImmutableDB or at the intersection
    is on the new chain too).

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Follower.switchFork`` (Follower.hs:540-564).
    """
    if isinstance(st, FollowerInMem) and old_suffix.point_on_fragment(st.roll_state.point):
        return FollowerInMem(RollBackTo(old_suffix.anchor_point()))
    return st


def close_all_followers(env: FollowerEnv[Any, Any]) -> None:
    """Empty ``cdbFollowers`` in one section, then release each follower's resources.

    Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Follower.closeAllFollowers`` (Follower.hs:566-576).
    """
    with env.lock:
        handles = list(env.followers.values())
        env.followers.clear()
    for h in handles:
        h.close()


def notify_switch_fork(env: FollowerEnv[Any, Any], old_suffix: AnchoredFragment[Any]) -> None:
    """Call ``fhSwitchFork`` on every follower, as ``switchTo`` does in its transaction.

    Call it under ``env.lock`` together with :meth:`FollowerEnv.write_chain`
    (``env.lock`` is re-entrant), and only when the chain diff's rollback is
    positive: adding blocks never recedes the intersection.

    Haskell: the follower update in ``Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel.switchTo`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/ChainSel.hs:946-957),
    ``oldSuffix = AF.anchorNewest (getRollback chainDiff) curChain``. The other
    caller, ``clearTentativeHeader`` (ChainSel.hs:1214-1224), passes the
    trapped tentative header to the tentative followers only; plan module 6.6
    calls :attr:`FollowerHandle.switch_fork` itself there.
    """
    with env.lock:
        for h in list(env.followers.values()):
            h.switch_fork(old_suffix)
