"""Open a V2 LedgerDB over the in-memory backend for tests (TestBlock or any ledger).

Mirrors the setup of the Haskell state machine test (``openLedgerDB`` in
``Test.Ouroboros.Storage.LedgerDB.StateMachine``): genesis, then replay of
the immutable blocks with ``initReapplyBlock``, then ``mkLedgerDb``; the
volatile blocks are added afterwards with ``validateFork``. Snapshots are
module 6.4, so this never opens one.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from vibe.cardano.consensus.block.real_point import RealPoint, block_real_point
from vibe.cardano.storage.ledger_db.api import LedgerDbCfg, ValidateResult
from vibe.cardano.storage.ledger_db.args import (
    LedgerDbArgs,
    RequestedQueryBatchSize,
    praos_get_volatile_suffix,
)
from vibe.cardano.storage.ledger_db.v2.backend import (
    TraceLedgerTablesHandleClose,
    TraceLedgerTablesHandleCreate,
)
from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB, V2LedgerDB, V2TestInternals
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs, InMemoryResources
from vibe.cardano.testing.ledger_db_test_block import TestBlockLedger, genesis

__all__ = ["OpenedLedgerDB", "open_ledger_db"]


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

    def validate(self, num_rollbacks: int, blks: Sequence[Any]) -> ValidateResult:
        """``validateFork`` on the given blocks, committing on success (as ChainSel does)."""
        for b in blks:
            self.blocks[block_real_point(b)] = b

        def commit(frk: Any) -> None:
            with self.ldb.publish_txn() as txn:
                cleanup = frk.forker_commit(txn)
            cleanup()

        return self.ldb.validate_fork(lambda _ev: None, {}, num_rollbacks, list(blks), commit)


def open_ledger_db(
    k: int,
    immutable: Sequence[Any] = (),
    *,
    ops: Any = None,
    genesis_fn: Callable[[], tuple[Any, Mapping[Any, Any]]] = genesis,
    blocks: Mapping[RealPoint, Any] | None = None,
    query_batch_size: int | None = None,
    backend_args: Any = None,
) -> OpenedLedgerDB:
    """Open a LedgerDB with security parameter ``k``, replaying ``immutable`` first.

    ``backend_args`` defaults to the in-memory backend (``InMemoryArgs()``);
    ``vibe.cardano.testing.store_mirror.MirrorArgs`` runs a store under it.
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
        **({"lgr_query_batch_size": qbs} if qbs else {}),
    )
    res = args.lgr_backend_args.mk_resources(events.append, None)
    init = V2InitDB(args, store.__getitem__, praos_get_volatile_suffix(k), res)
    db = init.init_from_genesis()
    for b in immutable:
        store[block_real_point(b)] = b
        db = init.init_reapply_block(cfg, b, db)
    ldb, internals = init.mk_ledger_db(db)
    return OpenedLedgerDB(ldb, internals, res, events, store)
