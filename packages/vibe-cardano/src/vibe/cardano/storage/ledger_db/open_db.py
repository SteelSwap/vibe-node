"""Open the LedgerDB: make the backend, initialise from a snapshot or genesis, replay.

Haskell: ``Ouroboros.Consensus.Storage.LedgerDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB.hs,
pin 88ae3dbc = cardano-node 11.2.4): ``openDB`` (:50-108), ``doOpenDB``
(:113-129) and ``openDBInternal`` (:131-168). Plan module 6.4, part b (m7.6.4b).

``openDB`` builds the V2 backend's resources (``mkResources``), its
``SnapshotManager`` (``snapshotManager res codec snapTracer fs``) and
``mkInitDb``, then ``openDBInternal`` creates the snapshot directory, runs
:func:`~vibe.cardano.storage.ledger_db.api.initialize` and ``mkLedgerDb``.
The two tracers are the LedgerDB tracer seen through ``LedgerReplayEvent``
and ``LedgerDBSnapshotEvent``. Haskell runs ``openDB`` inside
``WithTempRegistry``; the ChainDB opener (M7.6.7) owns that registry here.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.storage.fs.api import mk_fs_path
from vibe.cardano.storage.ledger_db.api import (
    InitDB,
    TraceReplayEvent,
    initialize,
)
from vibe.cardano.storage.ledger_db.args import GetVolatileSuffix, LedgerDbArgs
from vibe.cardano.storage.ledger_db.snapshots import SnapshotManager, TraceSnapshotEvent
from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB, V2LedgerDB, V2TestInternals

__haskell_module__ = "Ouroboros.Consensus.Storage.LedgerDB"

__all__ = [
    "LedgerDBSnapshotEvent",
    "LedgerReplayEvent",
    "do_open_db",
    "open_db",
    "open_db_internal",
]


@dataclass(frozen=True, slots=True)
class LedgerReplayEvent:
    """A replay event on the LedgerDB tracer.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.TraceEvent.LedgerReplayEvent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/TraceEvent.hs:25-27), the constructor.
    """

    event: TraceReplayEvent


@dataclass(frozen=True, slots=True)
class LedgerDBSnapshotEvent:
    """A snapshot event on the LedgerDB tracer.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.TraceEvent.LedgerDBSnapshotEvent`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB/TraceEvent.hs:25-27), the constructor.
    """

    event: TraceSnapshotEvent


def _no_ledger_events(_old: Any, _new: Any) -> Sequence[Any]:
    return ()


def open_db_internal[DB, Blk](
    args: LedgerDbArgs,
    init_db: InitDB[DB, Blk],
    snap_manager: SnapshotManager[Any],
    stream: Any,
    replay_goal: Any,
    replay_goal_is_ebb: bool,
    *,
    inspect_ledger: Callable[[Any, Any], Sequence[Any]] = _no_ledger_events,
) -> tuple[Any, Any]:
    """Create the snapshot directory, ``initialize``, then ``mkLedgerDb``.

    Returns the LedgerDB and its test internals; the ``InitLog`` is dropped,
    as in Haskell.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.openDBInternal`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB.hs:131-168).
    """
    tracer = args.lgr_tracer
    args.lgr_has_fs.create_directory_if_missing(True, mk_fs_path([]))
    _init_log, db = initialize(
        lambda ev: tracer(LedgerReplayEvent(ev)),
        lambda ev: tracer(LedgerDBSnapshotEvent(ev)),
        args.lgr_config,
        stream,
        replay_goal,
        replay_goal_is_ebb,
        init_db,
        snap_manager,
        inspect_ledger=inspect_ledger,
    )
    return init_db.mk_ledger_db(db)


def do_open_db[DB, Blk](
    args: LedgerDbArgs,
    init_db: InitDB[DB, Blk],
    snap_manager: SnapshotManager[Any],
    stream: Any,
    replay_goal: Any,
    replay_goal_is_ebb: bool,
    *,
    inspect_ledger: Callable[[Any, Any], Sequence[Any]] = _no_ledger_events,
) -> Any:
    """``fst <$> openDBInternal …``.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.doOpenDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB.hs:113-129).
    """
    return open_db_internal(
        args,
        init_db,
        snap_manager,
        stream,
        replay_goal,
        replay_goal_is_ebb,
        inspect_ledger=inspect_ledger,
    )[0]


def open_db(
    args: LedgerDbArgs,
    stream: Any,
    replay_goal: Any,
    replay_goal_is_ebb: bool,
    get_block: Callable[[RealPoint], Any],
    get_volatile_suffix: GetVolatileSuffix,
    *,
    ledger_dir: Path | None = None,
    project_ledger_state: Callable[[Any], Any] = lambda s: s,
    inspect_ledger: Callable[[Any, Any], Sequence[Any]] = _no_ledger_events,
    internals: bool = False,
) -> V2LedgerDB[Any, Any, Any] | tuple[V2LedgerDB[Any, Any, Any], V2TestInternals[Any, Any]]:
    """Open a V2 LedgerDB over ``args.lgr_backend_args``.

    ``mkResources`` gets the backend tracer and ``ledger_dir`` (vibe's
    backends take a directory; Haskell passes ``lgrHasFS``); the snapshot
    manager is the backend's, over ``args.lgr_snapshot_codec`` and
    ``args.lgr_has_fs``, tracing ``LedgerDBSnapshotEvent``.
    ``project_ledger_state`` is ``mkInitDb``'s ``currentTip`` projection
    (:class:`~vibe.cardano.storage.ledger_db.v2.impl.V2InitDB`).
    ``internals=True`` returns ``openDBInternal``'s pair instead of
    ``doOpenDB``'s LedgerDB.

    Haskell: ``Ouroboros.Consensus.Storage.LedgerDB.openDB`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/LedgerDB.hs:50-108).
    """
    tracer = args.lgr_tracer
    res = args.lgr_backend_args.mk_resources(tracer, ledger_dir)
    snap_manager = res.snapshot_manager(
        args.lgr_snapshot_codec, lambda ev: tracer(LedgerDBSnapshotEvent(ev)), args.lgr_has_fs
    )
    init_db: V2InitDB[Any, Any] = V2InitDB(
        args,
        get_block,
        get_volatile_suffix,
        res,
        project_ledger_state,
        snap_manager=snap_manager,
    )
    pair = open_db_internal(
        args,
        init_db,
        snap_manager,
        stream,
        replay_goal,
        replay_goal_is_ebb,
        inspect_ledger=inspect_ledger,
    )
    return pair if internals else pair[0]
