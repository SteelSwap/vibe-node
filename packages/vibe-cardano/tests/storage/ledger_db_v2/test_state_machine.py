"""The LedgerDB state machine test, ported from ``Test.Ouroboros.Storage.LedgerDB.StateMachine``.

Haskell: vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/LedgerDB/StateMachine.hs
(``Model``, ``nextState``, ``precondition``, ``perform``, ``postcondition``,
``checkNoLeakedHandles``), run against the V2 in-memory backend
(``inMemV2TestArguments``). Actions: ``Init``, ``GetState``,
``ValidateAndCommit``, ``OpenAndCloseForker`` and ``DropAndRestore``; the
snapshot actions (``WipeLedgerDB``, ``TruncateSnapshots``,
``ForceTakeSnapshot``) are module 6.4, so ``DropAndRestore`` reopens from
genesis and replays, as an open with no snapshot does.

Two additions over the Haskell test: the first new block of a
``ValidateAndCommit`` may be on another fork (``genBlock`` always rebuilds the
dropped blocks, which only exercises reapplication), and a rule sends the
invalid rollbacks the Haskell generator produces but its precondition
filters out, expecting ``ValidateExceededRollBack``. Every step also checks
that every state in the volatile window has the model's tables.

The same machine also runs with a store under the in-memory backend
(``vibe.cardano.testing.store_mirror``): every ``compact_to`` folds the
LedgerDB anchor into the sqlite UTxO backend (and, as the model, into the
reference store), one fold in three skipped while the store is held busy,
and after every fold the store's newest version must equal the anchor's
tables and each earlier pinned base must still read its own version. The
LedgerDB's answers still come from the in-memory handles (the layered
handle over the store seam is not built yet), so these runs check the store
under the LedgerDB's real call pattern (initial replay, garbage collection,
reopen), not reads through it.
"""

from __future__ import annotations

import shutil

import pytest
from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    rule,
)

from vibe.cardano.consensus.block.real_point import block_real_point
from vibe.cardano.ledger.state_store import StateStore
from vibe.cardano.network.block import ORIGIN, Origin
from vibe.cardano.storage.ledger_db.api import (
    ExceededRollback,
    NoPreviousQuery,
    PreviousQueryWasUpTo,
    SpecificPoint,
    ValidateExceededRollBack,
    ValidateSuccessful,
    with_tip_forker,
)
from vibe.cardano.storage.ledger_db.diff import apply_diff
from vibe.cardano.storage.ledger_db.v2.reference_store import ReferenceTableStore, TxnDB
from vibe.cardano.storage.ledger_db.v2.sqlite_backend import SqliteTableBackend
from vibe.cardano.testing.ledger_db_test_block import TestBlockLedger, gen_blocks, genesis
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db
from vibe.cardano.testing.ram_dir import make_ram_dir
from vibe.cardano.testing.store_mirror import MirrorArgs, StoreMirror

pytestmark = pytest.mark.property

OPS = TestBlockLedger()


def _slot(pt) -> int:
    return -1 if isinstance(pt, Origin) else pt.slot


class LedgerDBStateMachine(RuleBasedStateMachine):
    """Model: the whole chain with full states, the immutable tip, ``k``."""

    def __init__(self) -> None:
        super().__init__()
        self.db = None
        self.chain: list = []  # [(block, state, tables)], genesis not included
        self.imm_tip = ORIGIN
        self.k = 1
        g_state, g_tables = genesis()
        self.genesis = (None, g_state, g_tables)

    # --- model helpers ----------------------------------------------------------------

    def _entries(self):
        return [self.genesis, *self.chain]

    def _tip_point(self, chain):
        return chain[-1][1].last_applied_point if chain else ORIGIN

    def _imm_index(self) -> int:
        """Index in ``_entries()`` of the state at the immutable tip."""
        for i, (_b, s, _t) in enumerate(self._entries()):
            if s.last_applied_point == self.imm_tip:
                return i
        raise AssertionError("the immutable tip is not on the model chain")

    def _max_rollback(self) -> int:
        return min(self.k, len(self.chain), len(self._entries()) - 1 - self._imm_index())

    def _gc(self) -> None:
        imm = self.db.ldb.get_immutable_tip()
        self.db.ldb.garbage_collect(max(_slot(OPS.get_tip(imm)), 0))

    def _backend_args(self):
        return None  # the in-memory backend

    def _open(self) -> None:
        idx = self._imm_index()
        immutable = [b for b, _s, _t in self._entries()[1 : idx + 1]]
        volatile = [b for b, _s, _t in self._entries()[idx + 1 :]]
        self.db = open_ledger_db(
            self.k, immutable, query_batch_size=3, backend_args=self._backend_args()
        )
        if volatile:
            assert isinstance(self.db.validate(0, volatile), ValidateSuccessful)
        self._gc()

    # --- actions ---------------------------------------------------------------------

    @initialize(k=st.integers(1, 6))
    def init(self, k):
        """``Init``: open from genesis (no snapshots)."""
        self.k = k
        self._open()

    @rule(data=st.data())
    def validate_and_commit(self, data):
        """``ValidateAndCommit n blks`` with a valid ``n``; the SUT commits and collects."""
        max_rb = min(self.k, len(self.chain))
        n = data.draw(st.integers(0, max_rb), label="n")
        kept = self.chain[: len(self.chain) - n]
        # precondition: immTip <= tip of the rolled-back chain
        if _slot(self.imm_tip) > _slot(self._tip_point(kept)):
            return
        n_new = data.draw(st.integers(max(n, 1), n + 2), label="n_new")
        fork_no = data.draw(st.sampled_from([0, 0, 1, 2]), label="fork") if n else 0
        blks = gen_blocks(n_new, self._tip_point(kept), fork_no)
        vr = self.db.validate(n, blks)
        assert isinstance(vr, ValidateSuccessful), vr
        self._gc()
        # nextState: switch, then immTip := max immTip (headAnchor (dropNewest k ch'))
        new_chain = list(kept)
        for b in blks:
            _bb, st0, t0 = new_chain[-1] if new_chain else self.genesis
            st1, d = OPS.tick_then_apply(
                None, b, st0, {k: t0[k] for k in OPS.get_block_key_sets(b) if k in t0}
            )
            new_chain.append((b, st1, apply_diff(t0, d)))
        self.chain = new_chain
        drop_k = self._entries()[: max(len(self._entries()) - self.k, 1)]
        cand = drop_k[-1][1].last_applied_point
        if _slot(cand) > _slot(self.imm_tip):
            self.imm_tip = cand

    @rule(extra=st.integers(1, 5))
    def validate_exceeding_rollback(self, extra):
        """The invalid ``ValidateAndCommit`` the Haskell generator makes: rollback too deep."""
        max_rb = self._max_rollback()
        n = max_rb + extra
        blks = gen_blocks(1, ORIGIN)
        vr = self.db.validate(n, blks)
        assert vr == ValidateExceededRollBack(ExceededRollback(max_rb, n))

    @rule()
    def open_and_close_forker(self):
        """``OpenAndCloseForker``."""
        with with_tip_forker(self.db.ldb):
            pass

    @rule(data=st.data())
    def drop_and_restore(self, data):
        """``DropAndRestore n``: forget the newest ``n`` blocks, close, reopen."""
        n = data.draw(st.integers(0, len(self.chain)), label="n")
        kept = self.chain[: len(self.chain) - n]
        if _slot(self.imm_tip) > _slot(self._tip_point(kept)):
            return
        self.db.internals.close_ledger_db()
        self.chain = kept
        self._open()

    # --- postconditions -----------------------------------------------------------------

    @invariant()
    def get_state(self):
        """``GetState``'s postcondition, plus the tables of every volatile state."""
        if self.db is None:
            return
        ldb = self.db.ldb
        entries = self._entries()
        idx = self._imm_index()
        assert ldb.get_volatile_tip() == entries[-1][1]
        assert ldb.get_immutable_tip() == entries[idx][1]
        for _b, s, tables in entries[idx:]:
            frk = ldb.open_forker_at_target(SpecificPoint(s.last_applied_point))
            try:
                assert frk.forker_get_ledger_state() == s
                assert frk.forker_read_tables(list(tables) + [object()]) == tables
                got, prev = {}, NoPreviousQuery()
                while True:
                    batch, last = frk.forker_range_read_tables(prev)
                    got.update(batch)
                    if last is None:
                        break
                    prev = PreviousQueryWasUpTo(last)
                assert got == tables
                assert frk.forker_read_statistics().ledger_table_size == len(tables)
            finally:
                frk.forker_close()

    @invariant()
    def no_leaked_handles(self):
        """``checkNoLeakedHandles``: open handles in the trace == ``1 + maxRollback``."""
        if self.db is None:
            return
        assert self.db.handle_balance() == self.db.internals.get_num_ledger_tables_handles()
        assert self.db.resources.open_handles == self.db.handle_balance()

    @invariant()
    def prev_applied_is_volatile(self):
        """Garbage collection drops previously-applied points older than the immutable tip."""
        if self.db is None:
            return
        imm_slot = _slot(self.imm_tip)
        for p in self.db.ldb.get_prev_applied():
            assert p.slot >= max(imm_slot, 0)
        on_chain = {block_real_point(b) for b, _s, _t in self.chain}
        assert self.db.ldb.get_prev_applied() >= {p for p in on_chain if p.slot > imm_slot}

    def teardown(self):
        if self.db is not None:
            self.db.internals.close_ledger_db()


LedgerDBStateMachine.TestCase.settings = settings(
    max_examples=200, stateful_step_count=50, deadline=None
)
TestLedgerDBStateMachine = LedgerDBStateMachine.TestCase


class _ReferenceStoreMachine(LedgerDBStateMachine):
    """The machine with the reference store folded under the in-memory backend."""

    def _new_backend(self):
        return ReferenceTableStore(TxnDB(), batch_rows=2)

    def _backend_args(self):
        if not hasattr(self, "mirror"):
            self.mirror = StoreMirror(self._new_backend, busy_every=3)
        return MirrorArgs(self.mirror)

    def teardown(self):
        super().teardown()
        if hasattr(self, "mirror"):
            self.mirror.release()
            assert self.mirror.checks >= 1


class _SqliteStoreMachine(_ReferenceStoreMachine):
    """The machine with the sqlite UTxO backend folded under the in-memory backend."""

    def _new_backend(self):
        if not hasattr(self, "_root"):
            # a RAM filesystem where there is one: the machine tests the LedgerDB's
            # semantics, not durability, and each store's open pays an fsync per schema
            # statement (vibe.cardano.testing.ram_dir, M7.8.16d)
            self._root = make_ram_dir("vibe-ldb-sm-")
            self._stores: list[StateStore] = []
        store = StateStore.open(self._root / f"store-{len(self._stores)}")
        self._stores.append(store)
        return SqliteTableBackend(store, batch_rows=2)

    def teardown(self):
        try:
            super().teardown()
        finally:
            for store in getattr(self, "_stores", ()):
                store.close()
            if hasattr(self, "_root"):
                shutil.rmtree(self._root, ignore_errors=True)


_ReferenceStoreMachine.TestCase.settings = settings(
    max_examples=60, stateful_step_count=40, deadline=None
)
TestLedgerDBStateMachineOverReferenceStore = _ReferenceStoreMachine.TestCase
_SqliteStoreMachine.TestCase.settings = settings(
    max_examples=30, stateful_step_count=40, deadline=None
)
TestLedgerDBStateMachineOverSqliteStore = _SqliteStoreMachine.TestCase
