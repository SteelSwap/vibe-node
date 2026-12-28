"""Open a V2 LedgerDB over the in-memory backend for tests (TestBlock or any ledger).

Mirrors the setup of the Haskell state machine test (``openLedgerDB`` in
``Test.Ouroboros.Storage.LedgerDB.StateMachine``,
vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine.hs:528-597).
Without a file system it starts from genesis and replays the immutable blocks
with ``initReapplyBlock``, then ``mkLedgerDb``. Given a file system and a
snapshot codec it opens exactly as Haskell's does: the backend's
``SnapshotManager``, ``mkInitDb`` and ``openDBInternal`` (``initialize``:
the newest usable snapshot, else genesis, then the replay of the immutable
blocks through :class:`ChainStream`, Haskell's ``dbStreamAPI``). In both
cases the volatile blocks are added afterwards with ``validateFork``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.block.real_point import (
    RealPoint,
    block_real_point,
    real_point_to_point,
)
from vibe.cardano.network.block import ORIGIN, Origin
from vibe.cardano.storage.immutable_db.stream import NextItem, NoMoreItems
from vibe.cardano.storage.ledger_db.api import LedgerDbCfg, ValidateResult
from vibe.cardano.storage.ledger_db.args import (
    LedgerDbArgs,
    RequestedQueryBatchSize,
    praos_get_volatile_suffix,
)
from vibe.cardano.storage.ledger_db.open_db import LedgerDBSnapshotEvent, open_db_internal
from vibe.cardano.storage.ledger_db.v2.backend import (
    TraceLedgerTablesHandleClose,
    TraceLedgerTablesHandleCreate,
)
from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB, V2LedgerDB, V2TestInternals
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs, InMemoryResources
from vibe.cardano.testing.ledger_db_test_block import TestBlockLedger, genesis

__all__ = ["ChainStream", "LedgerDbParts", "OpenedLedgerDB", "ledger_db_parts", "open_ledger_db"]


class ChainStream:
    """A ``StreamAPI`` over a list of immutable blocks, oldest first.

    ``streamAfter tip``: a ``tip`` that is not ``Origin`` and not one of the
    blocks is answered with its ``RealPoint`` (the ``Left``); otherwise the
    blocks after it are streamed.

    Haskell: ``dbStreamAPI``'s ``streamAfter`` and ``blocksToStream``
    (StateMachine.hs:449-498).
    """

    def __init__(self, blocks: Sequence[Any]) -> None:
        self._blocks = list(blocks)

    def stream_after[B](self, tip: Any, k: Callable[[Any], B]) -> B:
        pts = [block_real_point(b) for b in self._blocks]
        if isinstance(tip, Origin):
            rest: list[Any] = self._blocks
        else:
            rp = RealPoint(tip.slot, tip.hash)
            if rp not in pts:
                return k(rp)
            rest = self._blocks[pts.index(rp) + 1 :]
        it: Iterator[Any] = iter(rest)

        def get_next() -> NextItem[Any] | NoMoreItems:
            for b in it:
                return NextItem(b)
            return NoMoreItems.NO_MORE_ITEMS

        return k(get_next)


@dataclass
class OpenedLedgerDB:
    """A V2 LedgerDB opened for a test, with its trace and block store."""

    ldb: V2LedgerDB[Any, Any, Any]
    internals: V2TestInternals[Any, Any]
    resources: InMemoryResources
    events: list[Any] = field(default_factory=list)
    blocks: dict[RealPoint, Any] = field(default_factory=dict)

    def handle_balance(self) -> int:
        """Created minus closed handles in the trace (``checkNoLeakedHandles``)."""
        made = sum(isinstance(e, TraceLedgerTablesHandleCreate) for e in self.events)
        gone = sum(isinstance(e, TraceLedgerTablesHandleClose) for e in self.events)
        return made - gone

    def snapshot_events(self) -> list[Any]:
        """The ``TraceSnapshotEvent`` s on the LedgerDB tracer, in order."""
        return [e.event for e in self.events if isinstance(e, LedgerDBSnapshotEvent)]

    def validate(self, num_rollbacks: int, blks: Sequence[Any]) -> ValidateResult:
        """``validateFork`` on the given blocks, committing on success (as ChainSel does)."""
        for b in blks:
            self.blocks[block_real_point(b)] = b

        def commit(frk: Any) -> None:
            with self.ldb.publish_txn() as txn:
                cleanup = frk.forker_commit(txn)
            cleanup()

        return self.ldb.validate_fork(lambda _ev: None, {}, num_rollbacks, list(blks), commit)


@dataclass
class LedgerDbParts:
    """What ``openLedgerDB`` builds before ``openDBInternal``: the pieces ``initialize`` takes."""

    args: LedgerDbArgs
    init_db: V2InitDB[Any, Any]
    snap_manager: Any
    resources: InMemoryResources
    events: list[Any]
    store: dict[RealPoint, Any]


def ledger_db_parts(
    k: int,
    *,
    ops: Any = None,
    genesis_fn: Callable[[], tuple[Any, Mapping[Any, Any]]] = genesis,
    blocks: Mapping[RealPoint, Any] | None = None,
    query_batch_size: int | None = None,
    backend_args: Any = None,
    has_fs: Any = None,
    codec: Any = None,
    snapshot_policy_args: Any = None,
    clock: Callable[[], float] | None = None,
) -> LedgerDbParts:
    """The arguments, resources, snapshot manager and ``mkInitDb`` (StateMachine.hs:540-575).

    Without ``has_fs`` and ``codec`` there is no snapshot manager (``None``)
    and ``mkInitDb`` gets :data:`~vibe.cardano.storage.ledger_db.v2.impl.NO_SNAPSHOTS`.
    ``snapshot_policy_args`` defaults to ``defaultSnapshotPolicyArgs``
    (``lgrSnapshotPolicyArgs``); ``clock`` is the LedgerDB's monotonic clock.
    """
    ops = ops if ops is not None else TestBlockLedger()
    events: list[Any] = []
    store: dict[RealPoint, Any] = dict(blocks or {})
    cfg = LedgerDbCfg(
        ledger_db_cfg_sec_param=k, ledger_db_cfg=ops, ledger_db_cfg_compute_ledger_events=None
    )
    qbs = None if query_batch_size is None else RequestedQueryBatchSize(query_batch_size)
    args = LedgerDbArgs(
        lgr_config=cfg,
        lgr_genesis=genesis_fn,
        lgr_backend_args=backend_args if backend_args is not None else InMemoryArgs(),
        lgr_tracer=events.append,
        lgr_has_fs=has_fs,
        lgr_snapshot_codec=codec,
        **({"lgr_query_batch_size": qbs} if qbs else {}),
        **(
            {"lgr_snapshot_policy_args": snapshot_policy_args}
            if snapshot_policy_args is not None
            else {}
        ),
    )
    clock_kw: dict[str, Any] = {} if clock is None else {"clock": clock}
    res = args.lgr_backend_args.mk_resources(events.append, None)
    if has_fs is not None and codec is not None:
        snap_manager = res.snapshot_manager(
            codec, lambda ev: events.append(LedgerDBSnapshotEvent(ev)), has_fs
        )
        init = V2InitDB(
            args,
            store.__getitem__,
            praos_get_volatile_suffix(k),
            res,
            snap_manager=snap_manager,
            **clock_kw,
        )
    else:
        snap_manager = None
        init = V2InitDB(args, store.__getitem__, praos_get_volatile_suffix(k), res, **clock_kw)
    return LedgerDbParts(args, init, snap_manager, res, events, store)


def open_ledger_db(
    k: int,
    immutable: Sequence[Any] = (),
    *,
    ops: Any = None,
    genesis_fn: Callable[[], tuple[Any, Mapping[Any, Any]]] = genesis,
    blocks: Mapping[RealPoint, Any] | None = None,
    query_batch_size: int | None = None,
    backend_args: Any = None,
    has_fs: Any = None,
    codec: Any = None,
    replay_goal: Any = None,
    snapshot_policy_args: Any = None,
    clock: Callable[[], float] | None = None,
) -> OpenedLedgerDB:
    """Open a LedgerDB with security parameter ``k`` whose immutable chain is ``immutable``.

    ``backend_args`` defaults to the in-memory backend (``InMemoryArgs()``);
    ``vibe.cardano.testing.store_mirror.MirrorArgs`` runs a store under it.
    With ``has_fs`` and ``codec`` the LedgerDB opens through
    ``open_db_internal``; ``replay_goal`` then defaults to the greatest point
    of every stored block (``last . Map.keys`` of ``dbBlocks``,
    StateMachine.hs:537), ``Origin`` if there is none, never an EBB.
    """
    parts = ledger_db_parts(
        k,
        ops=ops,
        genesis_fn=genesis_fn,
        blocks=blocks,
        query_batch_size=query_batch_size,
        backend_args=backend_args,
        has_fs=has_fs,
        codec=codec,
        snapshot_policy_args=snapshot_policy_args,
        clock=clock,
    )
    store, init, cfg = parts.store, parts.init_db, parts.args.lgr_config
    for b in immutable:
        store[block_real_point(b)] = b
    if parts.snap_manager is None:
        db = init.init_from_genesis()
        for b in immutable:
            db = init.init_reapply_block(cfg, b, db)
        ldb, internals = init.mk_ledger_db(db)
    else:
        if replay_goal is None:
            # Haskell's ``last []`` is forced only once a snapshot exists, which
            # needs a stored block, so an empty store never reaches it.
            replay_goal = real_point_to_point(max(store)) if store else ORIGIN
        ldb, internals = open_db_internal(
            parts.args, init, parts.snap_manager, ChainStream(immutable), replay_goal, False
        )
    return OpenedLedgerDB(ldb, internals, parts.resources, parts.events, store)
