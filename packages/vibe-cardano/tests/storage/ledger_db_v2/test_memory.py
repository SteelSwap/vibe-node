"""Memory of the in-memory backend: one base plus one diff per state, never k copies.

Haskell's V2InMemory keeps one ``Data.Map`` per state, and the persistent map
shares every untouched node between them, so k states cost about one table
plus k diffs. The Python reference backend must do the same with plain
dicts: the bound checked here is ``(base + sum of diffs) x 1.1``, where the
reference is the same data held in one plain dict (the tables at the
LedgerSeq anchor) and one plain dict per state above it.

1 000 000 entries with 34-byte keys (the size of a serialised ``TxIn``) and
40-byte values, ``k = 432`` (the preview/devnet security parameter), 532
blocks of two spends and two new outputs each, so the anchor moves and
garbage collection runs 100 times.
"""

from __future__ import annotations

import gc
import tracemalloc
from dataclasses import dataclass

import pytest

from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.storage.ledger_db.api import Delete, Insert, VolatileTip
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db

pytestmark = pytest.mark.slow

N = 1_000_000
K = 432
BLOCKS = K + 100


def _key(i: int) -> bytes:
    return i.to_bytes(32, "big") + (i & 0xFFFF).to_bytes(2, "big")


def _val(i: int) -> bytes:
    return i.to_bytes(8, "big") * 5


def _block_diff(j: int) -> dict[bytes, object]:
    """Block ``j`` spends genesis entries ``2j, 2j+1`` and creates ``N+2j, N+2j+1``."""
    return {
        _key(2 * j): Delete(),
        _key(2 * j + 1): Delete(),
        _key(N + 2 * j): Insert(_val(N + 2 * j)),
        _key(N + 2 * j + 1): Insert(_val(N + 2 * j + 1)),
    }


@dataclass(frozen=True, slots=True)
class _St:
    point: object


class _Ops:
    """A ledger whose state is only its tip (the forker API is driven directly)."""

    ledger_error = ValueError

    def get_tip(self, st: _St):
        return st.point


def _measure(build) -> tuple[int, object]:
    gc.collect()
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        keep = build()
        gc.collect()
        after = tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()
    return after - before, keep


def _reference(anchor_index: int) -> object:
    """Plain dicts: the tables at the anchor, then one diff per state above it."""
    base = {_key(i): _val(i) for i in range(N)}
    for j in range(anchor_index):
        for k, d in _block_diff(j).items():
            if isinstance(d, Insert):
                base[k] = d.value
            else:
                base.pop(k, None)
    diffs = [
        {k: (d.value if isinstance(d, Insert) else None) for k, d in _block_diff(j).items()}
        for j in range(anchor_index, BLOCKS)
    ]
    return base, diffs


def _ledger_db() -> object:
    def genesis():
        return _St(ORIGIN), {_key(i): _val(i) for i in range(N)}

    db = open_ledger_db(K, ops=_Ops(), genesis_fn=genesis)
    for j in range(BLOCKS):
        frk = db.ldb.open_forker_at_target(VolatileTip())
        frk.forker_push(_St(Point(j + 1, j.to_bytes(32, "big"))), _block_diff(j))
        with db.ldb.publish_txn() as txn:
            cleanup = frk.forker_commit(txn)
        cleanup()
        frk.forker_close()
        imm = db.ldb.get_immutable_tip().point
        db.ldb.garbage_collect(0 if imm == ORIGIN else imm.slot)
    db.events.clear()
    return db


def test_k_states_cost_one_base_plus_diffs():
    """Traced memory of the LedgerDB <= 1.1 x (one plain base dict + one plain dict per state)."""
    used, db = _measure(_ledger_db)
    seq = db.ldb.env.seq.value
    states = seq.max_rollback()
    assert K <= states <= K + 1
    anchor_index = BLOCKS - states
    ref, _keep = _measure(lambda: _reference(anchor_index))
    assert used <= ref * 1.1, f"LedgerDB {used / 2**20:.1f} MiB, reference {ref / 2**20:.1f} MiB"
    # and the tables are right: the newest state sees its own outputs, not the spent ones
    tip = seq.current_handle()
    j = BLOCKS - 1
    assert tip.tables.read(tip.state, [_key(2 * j), _key(N + 2 * j)]) == {
        _key(N + 2 * j): _val(N + 2 * j)
    }
    assert tip.tables.tables_size == N
    db.ldb.close_db()
