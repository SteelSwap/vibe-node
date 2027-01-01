"""Open the ChainDB: ``openDBInternal``, the ``ChainDB`` record over the handle, ``closeDB``.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl.hs,
cited below as ``Impl.hs``), ouroboros-consensus 5.5.0.0 (88ae3dbc):
``withDB`` and ``openDB`` (:108-139), ``openDBInternal`` (:141-390),
``mkLedgerDbGetVolatileSuffix`` (:392-422), ``isOpen`` and ``closeDB``
(:424-466) and ``chunkIndexOfPoint`` (:472-477). Plan module 6.7, part b
(m7.6.7b).

:func:`open_db_internal` opens, in Haskell's order, the ImmutableDB, the
VolatileDB and the LedgerDB (``initialize``: a snapshot or genesis, then a
replay of the ImmutableDB), runs ``initialChainSelection`` from the
ImmutableDB tip over the VolatileDB, builds the one
:class:`~vibe.cardano.storage.chain_db.types.ChainDbEnv`, hands
``getCurrentChain`` to the LedgerDB as its volatile-suffix criterion, wraps
the environment in a handle, and returns the :class:`ChainDbRecord` (the
``ChainDB`` record) and the
:class:`~vibe.cardano.storage.chain_db.types.Internal` record. With
``launch_bg_tasks`` it starts the background threads
(:func:`~vibe.cardano.storage.chain_db.background.launch_bg_tasks`); the
ChainDB is registered in ``cdbRegistry``, whose closing closes it.

Python shape and deviations (docs/specs/gaps/storage.md, "the opened ChainDB
takes ``unnest`` explicitly, tracks only the LedgerDB while opening, and has
no LoE or Peras fields"):

* ``cdbsTopLevelConfig`` is the chain-selection config
  (:class:`~vibe.cardano.storage.chain_db.chain_sel.ChainSelConfig`);
  ``configCodec``'s ``unnest`` and ``encodeDiskDep`` for the followers are
  the explicit ``unnest`` argument.
* ``initialChainSelection`` is a coroutine only because a punishment may be
  enacted; it has none, never suspends, and is run to completion here.
* ``runWithTempRegistry`` tracks only the LedgerDB's resources (Impl.hs
  :186-190): a failure after the LedgerDB opened closes it.
* Peras (``PerasCertDB``, ``PerasVoteDB`` and every ``*Peras*`` field of
  the record) is absent (plan §7.2). The LoE is in (M7.6.10): ``cdbsLoE`` is
  run once before initial chain selection, which gets only its shape
  (Impl.hs:219-230), the action becomes ``cdbLoE`` (Impl.hs:282), and
  ``chain_sel_async`` queues a ``ChainSelReprocessLoEBlocks``
  (``triggerChainSelectionAsync``, Impl.hs:296).
* ``intTryTakeSnapshot`` (m7.6.7c) is the LedgerDB's ``tryTakeSnapshot``
  then ``tryServeSnapshotRequestNow`` (Impl.hs:354-359).
"""

# Haskell counterpart: Ouroboros.Consensus.Storage.ChainDB.Impl. An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.util.fuse import new_fuse
from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import Origin, PointOrOrigin
from vibe.cardano.network.blockfetch.consensus_interface import Fingerprint, WithFingerprint
from vibe.cardano.storage.chain_db import background as Background
from vibe.cardano.storage.chain_db import chain_sel as ChainSel
from vibe.cardano.storage.chain_db import query as Query
from vibe.cardano.storage.chain_db.api import (
    AddBlockPromise,
    ChainSelectionPromise,
    InvalidBlockPunishment,
    LoEDisabled,
    LoEEnabled,
)
from vibe.cardano.storage.chain_db.args import ChainDbArgs
from vibe.cardano.storage.chain_db.chain_sel_types import (
    InitChainSelTraceEvent,
    InitialChainSelected,
    InternalChain,
    StartedInitChainSelection,
    Var,
)
from vibe.cardano.storage.chain_db.follower_impl import close_all_followers, new_follower
from vibe.cardano.storage.chain_db.iterator_impl import close_all_iterators, new_iterator
from vibe.cardano.storage.chain_db.types import (
    CHAIN_DB_CLOSED,
    ChainDbEnv,
    ChainDbHandle,
    ChainDbOpen,
    ChainDbState,
    ClosedDB,
    Internal,
    OpenedDB,
    OpenedImmutableDB,
    OpenedLgrDB,
    OpenedVolatileDB,
    StartedOpeningDB,
    StartedOpeningImmutableDB,
    StartedOpeningLgrDB,
    StartedOpeningVolatileDB,
    TraceFollowerEvent,
    TraceIteratorEvent,
    TraceOpenEvent,
    get_env,
    get_env_stm,
)
from vibe.cardano.storage.fs.api import FsError, mk_fs_path
from vibe.cardano.storage.immutable_db.api import tip_to_point
from vibe.cardano.storage.immutable_db.chunks import FIRST_CHUNK_NO, chunk_index_of_slot
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.immutable_db.stream import stream_api
from vibe.cardano.storage.ledger_db.args import GetVolatileSuffix
from vibe.cardano.storage.ledger_db.open_db import open_db as open_ledger_db
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.core import stm

__all__ = [
    "ChainDbRecord",
    "chunk_index_of_point",
    "close_db",
    "is_open",
    "mk_ledger_db_get_volatile_suffix",
    "open_db",
    "open_db_internal",
    "with_db",
]


# ---------------------------------------------------------------------------
# Initialization (Impl.hs:108-390)
# ---------------------------------------------------------------------------


@contextmanager
def with_db(args: ChainDbArgs, *, unnest: Callable[[Any], tuple[object, bytes]]) -> Iterator[Any]:
    """Open the ChainDB with its background threads for the ``with`` block, then close it.

    Haskell: ``withDB args = bracket (fst <$> openDBInternal args True) API.closeDB`` (Impl.hs:108-122).
    """
    chain_db, _internal = open_db_internal(args, True, unnest=unnest)
    try:
        yield chain_db
    finally:
        close_db(chain_db.handle)


def open_db(args: ChainDbArgs, *, unnest: Callable[[Any], tuple[object, bytes]]) -> ChainDbRecord:
    """Haskell: ``openDB args = fst <$> openDBInternal args True`` (Impl.hs:124-139)."""
    return open_db_internal(args, True, unnest=unnest)[0]


def _run_to_completion[R](coro: Coroutine[Any, Any, R]) -> R:
    """Run a coroutine that never suspends (``initialChainSelection``: no punishment to enact)."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value  # type: ignore[no-any-return]
    coro.close()
    raise AssertionError("initialChainSelection suspended; it enacts no punishment")


def _ledger_dir(has_fs: Any) -> Path | None:
    """The LedgerDB's directory on disk, for a backend that keeps a store there; ``None`` off disk.

    Haskell's ``openDB`` gives ``mkResources`` the LedgerDB's ``SomeHasFS``
    (``lgrHasFS args``, ``Ouroboros/Consensus/Storage/LedgerDB.hs:77-95``); vibe's
    backends take a directory
    (:meth:`~vibe.cardano.storage.ledger_db.v2.backend.BackendArgs.mk_resources`),
    so the ChainDB passes the file path the LedgerDB's file system is
    mounted at, and ``None`` for a simulated file system, where only the
    in-memory backend runs (gap entry, storage: "a backend gets the
    LedgerDB's directory, not its file system").
    """
    try:
        return Path(has_fs.unsafe_to_file_path(mk_fs_path([])))
    except FsError, AttributeError:
        return None


def open_db_internal(
    args: ChainDbArgs,
    launch_bg_tasks: bool,
    *,
    unnest: Callable[[Any], tuple[object, bytes]],
) -> tuple[ChainDbRecord, Internal]:
    """Open the three databases, select the initial chain and build the ChainDB and ``Internal``.

    ``launch_bg_tasks`` starts the background threads (the node); the tests
    pass ``False`` and run ``Internal.int_add_block_runner`` themselves. The
    ChainDB is registered in ``args.specific.registry`` (``cdbsRegistry``),
    which closes it when the registry closes.

    Haskell: ``openDBInternal`` (Impl.hs:141-390).
    """
    specific = args.specific
    tracer = specific.tracer
    registry = specific.registry
    if registry is None:
        raise ValueError("openDBInternal needs cdbsRegistry")
    if launch_bg_tasks and specific.snapshot_delay_rng is None:
        # ``cdbsSnapshotDelayRNG = noDefault`` (Args.hs:137): Haskell cannot
        # build the complete arguments without one. Refused before anything
        # is opened; the snapshot runner would otherwise fail at its first
        # delayed request, long after boot.
        raise ValueError("openDBInternal needs cdbsSnapshotDelayRNG (a random.Random)")
    cfg = specific.top_level_config

    def trace_open(ev: Any) -> None:
        tracer(TraceOpenEvent(ev))

    trace_open(StartedOpeningDB())
    trace_open(StartedOpeningImmutableDB())
    immutable_db = open_immutable_db(args.imm_db_args)
    immutable_db_tip = immutable_db.get_tip()
    immutable_db_tip_point = tip_to_point(immutable_db_tip)
    immutable_db_tip_chunk = chunk_index_of_point(
        args.imm_db_args.chunk_info, immutable_db_tip_point
    )
    trace_open(OpenedImmutableDB(immutable_db_tip_point, immutable_db_tip_chunk))

    trace_open(StartedOpeningVolatileDB())
    volatile_db = open_volatile_db(args.vol_db_args)
    trace_open(OpenedVolatileDB(volatile_db.get_max_slot_no()))
    trace_open(StartedOpeningLgrDB())
    ledger_db_get_volatile_suffix, set_get_current_chain_for_ledger_db = (
        mk_ledger_db_get_volatile_suffix()
    )

    lgr_db = open_ledger_db(
        args.lgr_db_args,
        stream_api(immutable_db),
        immutable_db_tip_point,
        False if isinstance(immutable_db_tip, Origin) else immutable_db_tip.is_ebb,
        lambda rp: Query.get_any_known_block(immutable_db, volatile_db, rp),
        ledger_db_get_volatile_suffix,
        ledger_dir=_ledger_dir(args.lgr_db_args.lgr_has_fs),
    )
    try:
        trace_open(OpenedLgrDB())

        var_invalid: Var[Any] = Var(WithFingerprint({}, Fingerprint(0)))

        def init_chain_sel_tracer(ev: Any) -> None:
            tracer(InitChainSelTraceEvent(ev))

        init_chain_sel_tracer(StartedInitChainSelection())
        # ``initialLoE <- Args.cdbsLoE cdbSpecificArgs`` (Impl.hs:219), passed
        # as ``void initialLoE`` (Impl.hs:229): only whether it is enabled.
        initial_loe = specific.loe()
        chain = _run_to_completion(
            ChainSel.initial_chain_selection(
                immutable_db,
                volatile_db,
                lgr_db,
                init_chain_sel_tracer,
                cfg,
                var_invalid,
                initial_loe if isinstance(initial_loe, LoEDisabled) else LoEEnabled(None),
            )
        )
        init_chain_sel_tracer(InitialChainSelected())

        # The volatile tip's ledger state can translate the slots of the volatile headers.
        cur_ledger = lgr_db.get_volatile_tip()
        chain_with_time = chain.map_anchored_fragment(
            lambda h: cfg.mk_header_with_time(cur_ledger, h)
        )

        env: ChainDbEnv[Any, Any] = ChainDbEnv(
            immutable_db=immutable_db,
            volatile_db=volatile_db,
            ledger_db=lgr_db,
            unnest=unnest,
            top_level_config=cfg,
            chain=InternalChain(chain, chain_with_time),
            invalid=var_invalid,
            gc_delay=specific.gc_delay,
            gc_interval=specific.gc_interval,
            registry=registry,
            tracer=tracer,
            follower_tracer=lambda ev: tracer(TraceFollowerEvent(ev)),
            iterator_tracer=lambda ev: tracer(TraceIteratorEvent(ev)),
            blocks_to_add_size=specific.blocks_to_add_size,
            loe=specific.loe,
            snapshot_delay_rng=specific.snapshot_delay_rng,
            delay_snapshots=specific.delay_snapshots,
        )

        set_get_current_chain_for_ledger_db(lambda: Query.get_current_chain(env))

        h = ChainDbHandle(stm.TVar(ChainDbOpen(env)))
        chain_db = ChainDbRecord(h)
        add_block_test_fuse = new_fuse("test chain selection")

        def int_garbage_collect(slot: int) -> None:
            def gc(e: ChainDbEnv[Any, Any]) -> None:
                Background.garbage_collect_blocks(e, slot)
                # ``garbageCollectPeras``: no Peras.
                e.cdb_ledger_db.garbage_collect(slot)

            get_env(h, gc)

        def int_try_take_snapshot() -> None:
            # ``tryTakeSnapshot`` only enqueues a request; the background
            # thread that would serve it usually does not run in the tests
            # that use this, so serve it here, without a copy or a delay
            # (Impl.hs:354-359).
            def take(e: ChainDbEnv[Any, Any]) -> None:
                e.cdb_ledger_db.try_take_snapshot()
                Background.try_serve_snapshot_request_now(e)

            get_env(h, take)

        testing = Internal(
            int_copy_to_immutable_db=lambda: get_env(h, Background.copy_to_immutable_db),
            int_garbage_collect=int_garbage_collect,
            int_try_take_snapshot=int_try_take_snapshot,
            int_add_block_runner=lambda: get_env(
                h, lambda e: Background.add_block_runner(add_block_test_fuse, e)
            ),
            int_kill_bg_threads=env.cdb_kill_bg_threads,
        )

        trace_open(OpenedDB(chain.anchor_point(), chain.head_point()))

        if launch_bg_tasks:
            Background.launch_bg_tasks(env)

        registry.allocate(lambda _rid: chain_db, lambda _db: close_db(h))
    except BaseException:
        # ``runWithTempRegistry``: the LedgerDB is the one resource it tracks.
        lgr_db.close_db()
        raise
    return chain_db, testing


def mk_ledger_db_get_volatile_suffix() -> tuple[
    GetVolatileSuffix, Callable[[Callable[[], AnchoredFragment[Any]]], None]
]:
    """The LedgerDB's volatile-suffix criterion, and the setter that hands it ``getCurrentChain``.

    Until the setter runs (during the LedgerDB's opening and initial chain
    selection) every state is volatile (``id``): nothing rolls back then.
    After it, the volatile suffix has the length of ``getCurrentChain``
    (``AF.anchorNewest (length curChain)``).

    Haskell: ``mkLedgerDbGetVolatileSuffix`` (Impl.hs:392-422), a
    ``StrictTMVar`` read with ``tryReadTMVar`` and set with ``writeTMVar``.
    """
    var_get_current_chain: Var[Callable[[], AnchoredFragment[Any]] | None] = Var(None)

    def get_volatile_suffix() -> Callable[[Any], Any]:
        get_current_chain = var_get_current_chain.read()
        if get_current_chain is None:
            return lambda seq: seq
        cur_chain_len = get_current_chain().length()
        return lambda seq: seq.anchor_newest(cur_chain_len)

    def set_var_chain(get_current_chain: Callable[[], AnchoredFragment[Any]]) -> None:
        var_get_current_chain.write(get_current_chain)

    return GetVolatileSuffix(get_volatile_suffix), set_var_chain


def is_open(h: ChainDbHandle) -> bool:
    """Haskell: ``isOpen`` (Impl.hs:424-428)."""
    return isinstance(h.var_state.value, ChainDbOpen)


def close_db(h: ChainDbHandle) -> None:
    """Close the ChainDB once; a second call does nothing.

    Marks the handle closed (every later call raises ``ClosedDBError``),
    closes the followers and the iterators, kills the background threads,
    closes the ImmutableDB, the VolatileDB and the LedgerDB, and traces
    ``ClosedDB`` with the anchor and head of the last ``cdbChain``.

    Haskell: ``closeDB`` (Impl.hs:430-466).
    """

    def mark_closed(tx: stm.Transaction) -> ChainDbState:
        # ``atomically $ do st <- readTVar varState; writeTVar varState ChainDbClosed``:
        # one commit, so a transaction that read the state (``getEnvSTM``) is
        # invalidated and one blocked in ``retry`` wakes and raises ``ClosedDBError``.
        st = tx.read(h.var_state)
        if isinstance(st, ChainDbOpen):
            tx.write(h.var_state, CHAIN_DB_CLOSED)
        return st  # type: ignore[no-any-return]

    st = stm.atomically(mark_closed)
    if not isinstance(st, ChainDbOpen):
        return  # Idempotent
    cdb = st.env
    close_all_followers(cdb.follower_env)
    close_all_iterators(cdb.iterator_env)
    cdb.cdb_kill_bg_threads.read()()
    cdb.cdb_immutable_db.close_db()
    cdb.cdb_volatile_db.close_db()
    cdb.cdb_ledger_db.close_db()
    chain = cdb.cdb_chain.read().ic_without_time
    cdb.cdb_tracer(TraceOpenEvent(ClosedDB(chain.anchor_point(), chain.head_point())))


def chunk_index_of_point(chunk_info: Any, point: PointOrOrigin) -> int:
    """The chunk of ``point``'s slot; ``firstChunkNo`` for genesis.

    Haskell: ``chunkIndexOfPoint`` (Impl.hs:472-477).
    """
    if isinstance(point, Origin):
        return FIRST_CHUNK_NO
    return chunk_index_of_slot(chunk_info, point.slot)


# ---------------------------------------------------------------------------
# The ChainDB record (Impl.hs:290-345)
# ---------------------------------------------------------------------------


class ChainDbRecord:
    """The ``API.ChainDB`` record over a handle: every field checks the handle first.

    Satisfies :class:`~vibe.cardano.storage.chain_db.api.ChainDB`; each
    method is the Haskell field's ``getEnv h Query.f`` (or ``ChainSel``,
    ``Iterator``, ``Follower``), so a closed ChainDB raises ``ClosedDBError``
    from every one but :meth:`close_db` and :meth:`is_open`. The ``STM``
    fields over ``cdbChain`` (``getCurrentChain``, ``getCurrentChainWithTime``,
    ``getTipPoint``, and ``getMaxSlotNo``'s chain part) take an optional
    ``vibe.core.stm`` transaction, so a block-fetch ``ChainDbView`` reads them
    inside its own transaction (``defaultChainDbView``,
    MiniProtocol/BlockFetch/ClientInterface.hs:74-84).

    Haskell: ``chainDB = API.ChainDB {..}`` in ``openDBInternal`` (Impl.hs:290-345).
    """

    __slots__ = ("handle",)

    def __init__(self, handle: ChainDbHandle) -> None:
        self.handle = handle

    def _get_env(self) -> ChainDbEnv[Any, Any]:
        return get_env(self.handle, lambda e: e)

    async def add_block_async(self, punish: InvalidBlockPunishment, blk: Any) -> AddBlockPromise:
        """``addBlockAsync = getEnv2 h ChainSel.addBlockAsync``."""
        return await get_env(self.handle, ChainSel.add_block_async, punish, blk)

    async def chain_sel_async(self) -> ChainSelectionPromise:
        """``chainSelAsync = getEnv h ChainSel.triggerChainSelectionAsync`` (Impl.hs:296)."""
        return await get_env(self.handle, ChainSel.trigger_chain_selection_async)

    def get_current_chain(self, tx: stm.Transaction | None = None) -> AnchoredFragment[Any]:
        """``getCurrentChain = getEnvSTM h Query.getCurrentChain``; inside ``tx`` when given (m7.6.9c)."""
        return get_env_stm(self.handle, Query.get_current_chain, tx)

    def get_current_chain_with_time(
        self, tx: stm.Transaction | None = None
    ) -> AnchoredFragment[Any]:
        """``getCurrentChainWithTime = getEnvSTM h Query.getCurrentChainWithTime``; inside ``tx`` when given (m7.6.9c)."""
        return get_env_stm(self.handle, Query.get_current_chain_with_time, tx)

    def get_current_ledger(self) -> Any:
        """``getCurrentLedger = getEnvSTM h Query.getCurrentLedger``."""
        return get_env(self.handle, Query.get_current_ledger)

    def get_immutable_ledger(self) -> Any:
        """``getImmutableLedger = getEnvSTM h Query.getImmutableLedger``."""
        return get_env(self.handle, Query.get_immutable_ledger)

    def get_past_ledger(self, point: PointOrOrigin) -> Any:
        """``getPastLedger = getEnvSTM1 h Query.getPastLedger``."""
        return get_env(self.handle, Query.get_past_ledger, point)

    def get_header_state_history(self) -> Any:
        """``getHeaderStateHistory = getEnvSTM h Query.getHeaderStateHistory``."""
        return get_env(self.handle, Query.get_header_state_history)

    def get_current_chain_and_header_state_history(self) -> tuple[Any, Any]:
        """vibe-only: ``getCurrentChain`` and ``getHeaderStateHistory`` of one selection (``findIntersection``'s ``atomically``)."""
        return get_env(self.handle, Query.get_current_chain_and_header_state_history)

    def chain_lock(self) -> Any:
        """vibe-only: the ``cdbChain`` lock (``FollowerEnv.lock``), a re-entrant lock.

        ``switchTo`` publishes the LedgerDB and writes ``cdbChain`` inside it
        (:func:`~vibe.cardano.storage.chain_db.chain_sel.switch_to`), so
        :meth:`get_current_chain` and :meth:`get_past_ledger` read under it see
        one selection, as one ``atomically`` would. The chain-sync client's
        ``readLedgerState`` re-reads under it
        (:class:`~vibe.cardano.network.chainsync_header_checks.ChainSyncHeaderChecks`);
        Haskell reads both in one STM transaction
        (``MiniProtocol/ChainSync/Client.hs:1800-1825``).
        """
        return get_env(self.handle, lambda e: e.cdb_chain.lock)

    def alloc_in_registry_read_only_forker_at_point(self, target: Any, registry: Any) -> Any:
        """``getEnv2 h Query.allocInRegistryReadOnlyForkerAtPoint``."""
        return get_env(
            self.handle, Query.alloc_in_registry_read_only_forker_at_point, target, registry
        )

    def open_read_only_forker_at_point(self, target: Any) -> Any:
        """``getEnv1 h Query.openReadOnlyForkerAtPoint``."""
        return get_env(self.handle, Query.open_read_only_forker_at_point, target)

    def with_read_only_forker_at_point(self, target: Any) -> Any:
        """``getEnvTrans2 h Query.withReadOnlyForkerAtPoint``: a context manager."""
        return get_env(self.handle, Query.with_read_only_forker_at_point, target)

    async def get_tip_block(self) -> Any:
        """``getTipBlock = getEnv h Query.getTipBlock``."""
        return get_env(self.handle, Query.get_tip_block)

    async def get_tip_header(self) -> Any:
        """``getTipHeader = getEnv h Query.getTipHeader``."""
        return get_env(self.handle, Query.get_tip_header)

    def get_tip_point(self, tx: stm.Transaction | None = None) -> PointOrOrigin:
        """``getTipPoint = getEnvSTM h Query.getTipPoint``; inside ``tx`` when given (m7.6.9c)."""
        return get_env_stm(self.handle, Query.get_tip_point, tx)

    async def get_block_component(self, component: Any, point: RealPoint) -> Any:
        """``getBlockComponent = getEnv2 h Query.getBlockComponent``."""
        return get_env(self.handle, Query.get_block_component, component, point)

    def get_is_fetched(self) -> Callable[[PointOrOrigin], bool]:
        """``getIsFetched = getEnvSTM h Query.getIsFetched``."""
        return get_env(self.handle, Query.get_is_fetched)

    def get_is_valid(self) -> Callable[[RealPoint], bool | None]:
        """``getIsValid = getEnvSTM h Query.getIsValid``."""
        return get_env(self.handle, Query.get_is_valid)

    def get_max_slot_no(self, tx: stm.Transaction | None = None) -> Any:
        """``getMaxSlotNo = getEnvSTM h Query.getMaxSlotNo``; ``cdbChain`` inside ``tx`` when given."""
        return get_env_stm(self.handle, Query.get_max_slot_no, tx)

    async def stream(self, registry: Any, component: Any, stream_from: Any, stream_to: Any) -> Any:
        """``stream = Iterator.stream h``: ``getEnv h`` then ``newIterator`` over ``fromChainDbEnv``.

        Haskell: ``Iterator.stream`` (Iterator.hs:192-212).
        """
        env = self._get_env()

        def get_it_env() -> Any:
            return get_env(self.handle, lambda e: e.iterator_env)

        return await new_iterator(
            env.iterator_env, get_it_env, registry, component, stream_from, stream_to
        )

    async def new_follower(self, registry: Any, chain_type: Any, component: Any) -> Any:
        """``newFollower = Follower.newFollower h``: ``getEnv h`` then ``newFollower``.

        Haskell: ``Follower.newFollower`` (Follower.hs:92-129).
        """
        env = self._get_env()

        def get_follower_env() -> Any:
            return get_env(self.handle, lambda e: e.follower_env)

        return await new_follower(
            env.follower_env, get_follower_env, registry, chain_type, component
        )

    def get_is_invalid_block(self) -> Any:
        """``getIsInvalidBlock = getEnvSTM h Query.getIsInvalidBlock``."""
        return get_env(self.handle, Query.get_is_invalid_block)

    def get_chain_sel_starvation(self) -> Any:
        """``getChainSelStarvation = getEnvSTM h Query.getChainSelStarvation``."""
        return get_env(self.handle, Query.get_chain_sel_starvation)

    def get_statistics(self) -> Any:
        """``getStatistics = getEnv h Query.getStatistics``."""
        return get_env(self.handle, Query.get_statistics)

    async def wait_for_immutable_block(self, point: RealPoint) -> RealPoint:
        """``waitForImmutableBlock = getEnv1 h Query.waitForImmutableBlock``."""
        return await get_env(self.handle, Query.wait_for_immutable_block, point)

    async def close_db(self) -> None:
        """``closeDB = closeDB h``."""
        close_db(self.handle)

    def is_open(self) -> bool:
        """``isOpen = isOpen h``."""
        return is_open(self.handle)
