"""Forkers, ``validate`` and the V2 LedgerDB record on the TestBlock ledger.

Haskell counterparts: ``openStateRefAtTarget`` (V2.hs:635-665: ``PointTooOld``,
``PointNotOnChain``, ``ExceededRollback``), ``implForkerCommit``
(V2/Forker.hs:127-172: double commit, lost intersection), ``validate``
(Forker.hs:299-366: reapply versus apply, block cache, previously-applied
points of the valid prefix), ``implGarbageCollect`` (V2.hs:348-355),
``implCloseDB`` (V2.hs:443-459) and ``mkInternals`` (V2.hs:198-252).
"""

from __future__ import annotations

import pytest

from vibe.cardano.consensus.block.real_point import block_real_point
from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.storage.ledger_db.api import (
    ExceededRollback,
    ImmutableTip,
    LedgerDbClosedDBError,
    NoPreviousQuery,
    PointNotOnChain,
    PointTooOld,
    PreviousQueryWasFinal,
    PreviousQueryWasUpTo,
    SpecificPoint,
    StartedPushingBlockToTheLedgerDb,
    ValidateExceededRollBack,
    ValidateLedgerError,
    ValidateSuccessful,
    VolatileTip,
    get_tip_statistics,
    open_read_only_forker,
    with_tip_forker,
)
from vibe.cardano.storage.ledger_db.forker import (
    ForkerClose,
    ForkerOpen,
    ForkerWasCommitted,
    TraceForkerEventWithKey,
)
from vibe.cardano.storage.ledger_db.v2.forker import CriticalInvariantViolation
from vibe.cardano.testing.ledger_db_test_block import (
    TestBlock,
    TestBlockLedger,
    TestLedger,
    Token,
    TokenDoesNotExist,
    Tx,
    gen_block,
    gen_blocks,
)
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db


class CountingLedger(TestBlockLedger):
    """TestBlock ledger that counts full applications and reapplications."""

    def __init__(self) -> None:
        self.applied: list = []
        self.reapplied: list = []

    def tick_then_apply(self, evs, blk, state, values):
        self.applied.append(blk)
        return super().tick_then_apply(evs, blk, state, values)

    def tick_then_reapply(self, evs, blk, state, values):
        self.reapplied.append(blk)
        return super().tick_then_reapply(evs, blk, state, values)


def _commit(db, frk):
    with db.ldb.publish_txn() as txn:
        cleanup = frk.forker_commit(txn)
    cleanup()


def test_targets_and_forker_errors():
    """``PointNotOnChain`` for an unknown recent point, ``PointTooOld Nothing`` below the anchor."""
    chain = gen_blocks(8, ORIGIN)
    db = open_ledger_db(3, chain[:2])
    assert isinstance(db.validate(0, chain[2:]), ValidateSuccessful)
    db.ldb.garbage_collect(_imm_slot(db))
    ldb = db.ldb
    assert ldb.get_volatile_tip().last_applied_point == chain[-1].point()
    assert ldb.get_immutable_tip().last_applied_point == chain[4].point()
    for target, want in [
        (VolatileTip(), chain[-1].point()),
        (ImmutableTip(), chain[4].point()),
        (SpecificPoint(chain[5].point()), chain[5].point()),
    ]:
        frk = ldb.open_forker_at_target(target)
        assert frk.forker_get_ledger_state().last_applied_point == want
        frk.forker_close()
    assert ldb.open_forker_at_target(SpecificPoint(Point(chain[6].slot, b"\x07" * 8))) == (
        PointNotOnChain()
    )
    assert ldb.open_forker_at_target(SpecificPoint(chain[1].point())) == PointTooOld(None)
    assert ldb.open_forker_at_target(SpecificPoint(ORIGIN)) == PointTooOld(None)
    assert ldb.get_past_ledger_state(chain[0].point()) is None
    assert ldb.get_past_ledger_state(chain[6].point()).last_applied_point == chain[6].point()
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles()


def _imm_slot(db) -> int:
    pt = db.ldb.get_immutable_tip().last_applied_point
    return 0 if pt == ORIGIN else pt.slot


def test_validate_exceeding_rollback():
    """``rewrap (Left (PointTooOld (Just e))) = ValidateExceededRollBack e``; nothing recorded."""
    chain = gen_blocks(3, ORIGIN)
    db = open_ledger_db(5)
    assert isinstance(db.validate(0, chain), ValidateSuccessful)
    before = set(db.ldb.get_prev_applied())
    other = gen_blocks(1, ORIGIN, fork_no=9)
    assert db.validate(4, other) == ValidateExceededRollBack(
        ExceededRollback(rollback_maximum=3, rollback_requested=4)
    )
    assert set(db.ldb.get_prev_applied()) == before
    assert db.ldb.get_volatile_tip().last_applied_point == chain[-1].point()


def test_validate_ledger_error_keeps_valid_prefix():
    """``ValidateLedgerError``: the tip is unchanged; only the valid prefix is previously applied."""
    chain = gen_blocks(4, ORIGIN)
    bad = TestBlock(chain[2].path, chain[2].slot, False, chain[2].payload)
    db = open_ledger_db(5)
    events = []
    db.blocks.update({block_real_point(b): b for b in chain[:2]})
    cache = {bad.hash: bad}
    res = db.ldb.validate_fork(events.append, cache, 0, [chain[0], chain[1], bad], lambda f: None)
    assert isinstance(res, ValidateLedgerError)
    assert res.error.ann_ledger_err_ref == block_real_point(bad)
    assert res.error.ann_ledger_base_ref == chain[1].point()
    assert db.ldb.get_prev_applied() == {block_real_point(chain[0]), block_real_point(chain[1])}
    assert db.ldb.get_volatile_tip().last_applied_point == ORIGIN
    start, goal = block_real_point(chain[0]), block_real_point(bad)
    assert events == [
        StartedPushingBlockToTheLedgerDb(start, goal, block_real_point(b))
        for b in (chain[0], chain[1], bad)
    ]
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles()


def test_payload_error_is_annotated():
    """A ``TxErr`` from the payload is a ledger error, not an exception."""
    b0 = gen_blocks(1, ORIGIN)[0]
    tx = type(b0.payload)(consumed=b0.payload.produced, produced=b0.payload.produced)
    bad = TestBlock(b0.path, b0.slot, True, tx)
    db = open_ledger_db(2)
    res = db.ldb.validate_fork(lambda _e: None, {b0.hash: bad}, 0, [bad], lambda f: None)
    assert isinstance(res, ValidateLedgerError)
    assert isinstance(res.error.ann_ledger_err, TokenDoesNotExist)


def test_validate_reapplies_previously_applied_and_uses_block_cache():
    """``mkAps``: ``ReapplyRef`` for known points, ``ApplyVal`` for cached blocks."""
    ops = CountingLedger()
    chain = gen_blocks(3, ORIGIN)
    db = open_ledger_db(5, ops=ops)
    db.blocks.update({block_real_point(b): b for b in chain})
    cache = {chain[0].hash: chain[0]}
    commits = []
    res = db.ldb.validate_fork(lambda _e: None, cache, 0, chain, commits.append)
    assert isinstance(res, ValidateSuccessful) and len(commits) == 1
    assert ops.applied == chain and ops.reapplied == []
    # Nothing was committed (the success action did not commit): validate again.
    res = db.ldb.validate_fork(lambda _e: None, {}, 0, chain, lambda f: _commit(db, f))
    assert isinstance(res, ValidateSuccessful)
    assert ops.reapplied == chain and ops.applied == chain
    assert db.ldb.get_volatile_tip().last_applied_point == chain[-1].point()


def test_switch_to_fork_and_commit_closes_orphans():
    """A rollback-and-switch commit orphans the old suffix; its handles are closed."""
    chain = gen_blocks(4, ORIGIN)
    db = open_ledger_db(6)
    assert isinstance(db.validate(0, chain), ValidateSuccessful)
    fork = gen_blocks(3, chain[1].point(), fork_no=5)
    assert isinstance(db.validate(2, fork), ValidateSuccessful)
    assert db.ldb.get_volatile_tip().last_applied_point == fork[-1].point()
    assert db.ldb.get_past_ledger_state(chain[3].point()) is None
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles() == 6


def test_commit_twice_and_lost_intersection_are_critical():
    """``CriticalInvariantViolation`` as ``implForkerCommit`` throws it."""
    chain = gen_blocks(4, ORIGIN)
    db = open_ledger_db(3)
    assert isinstance(db.validate(0, chain[:2]), ValidateSuccessful)
    frk = db.ldb.open_forker_at_target(VolatileTip())
    _commit(db, frk)
    with pytest.raises(CriticalInvariantViolation, match="committed twice"):
        _commit(db, frk)
    frk.forker_close()
    assert isinstance(db.validate(0, chain[2:3]), ValidateSuccessful)
    lost = db.ldb.open_forker_at_target(SpecificPoint(chain[2].point()))
    assert isinstance(
        db.validate(1, gen_blocks(1, chain[1].point(), fork_no=4)), ValidateSuccessful
    )
    with pytest.raises(CriticalInvariantViolation, match="no longer intersect"):
        _commit(db, lost)
    lost.forker_close()
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles()


def test_aborted_publish_discards_the_commit():
    """An exception inside the publish transaction leaves the LedgerDB as it was."""
    chain = gen_blocks(2, ORIGIN)
    db = open_ledger_db(3)
    frk = db.ldb.open_forker_at_target(VolatileTip())
    for b in chain:
        st = frk.forker_get_ledger_state()
        vals = frk.forker_read_tables(TestBlockLedger().get_block_key_sets(b))
        frk.forker_push(*TestBlockLedger().tick_then_apply(None, b, st, vals))
    with pytest.raises(RuntimeError), db.ldb.publish_txn() as txn:
        frk.forker_commit(txn)
        raise RuntimeError("abort")
    assert db.ldb.get_volatile_tip().last_applied_point == ORIGIN
    _commit(db, frk)  # still committable: the aborted attempt did not count
    assert db.ldb.get_volatile_tip().last_applied_point == chain[-1].point()
    frk.forker_close()
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles()


def test_forker_trace_and_statistics_and_range_reads():
    """Forker keys, ``ForkerClose`` kinds, ``getTipStatistics``, range reads in batches."""
    tables = {i: i for i in range(7)}
    db = open_ledger_db(3, genesis_fn=lambda: (_empty_state(), tables), query_batch_size=3)
    assert get_tip_statistics(db.ldb).ledger_table_size == 7
    ro = open_read_only_forker(db.ldb, VolatileTip())
    got, prev, batches = {}, NoPreviousQuery(), 0
    while True:
        batch, last = ro.roforker_range_read_tables(prev)
        if last is None:
            break
        batches += 1
        assert len(batch) <= 3
        got.update(batch)
        prev = PreviousQueryWasUpTo(last)
    assert got == tables and batches == 3
    assert ro.roforker_range_read_tables(PreviousQueryWasFinal()) == ({}, None)
    ro.roforker_close()
    forker_events = [e for e in db.events if isinstance(e, TraceForkerEventWithKey)]
    assert [e.key.key for e in forker_events if isinstance(e.event, ForkerOpen)] == [0, 1]
    closes = [e.event for e in forker_events if isinstance(e.event, ForkerClose)]
    assert {c.was_committed for c in closes} == {ForkerWasCommitted.UNCOMMITTED}


def _empty_state():
    return TestLedger(ORIGIN, frozenset())


def test_internals_push_and_reapply():
    """``push`` and ``reapplyThenPushNOW`` prune to the tip only."""
    chain = gen_blocks(3, ORIGIN)
    db = open_ledger_db(5)
    ops = TestBlockLedger()
    db.internals.reapply_then_push_now(chain[0])
    assert db.internals.get_num_ledger_tables_handles() == 1
    with with_tip_forker(db.ldb) as frk:
        st = frk.forker_get_ledger_state()
        vals = frk.forker_read_tables(ops.get_block_key_sets(chain[1]))
        st2, d = ops.tick_then_apply(None, chain[1], st, vals)
    db.internals.push(st2, d)
    assert db.ldb.get_volatile_tip().last_applied_point == chain[1].point()
    assert db.ldb.get_immutable_tip().last_applied_point == chain[1].point()
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles() == 1
    with pytest.raises(NotImplementedError):
        db.internals.take_snapshot_now(None, None)


def test_garbage_collect_and_close_db():
    """GC drops points older than the slot; ``closeDB`` is idempotent and closes every handle."""
    chain = gen_blocks(5, ORIGIN)
    db = open_ledger_db(2)
    assert isinstance(db.validate(0, chain), ValidateSuccessful)
    db.ldb.garbage_collect(chain[3].slot)
    assert {p.slot for p in db.ldb.get_prev_applied()} == {chain[3].slot, chain[4].slot}
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles() == 3
    db.ldb.close_db()
    db.ldb.close_db()
    assert db.resources.open_handles == 0 and db.resources.released
    with pytest.raises(LedgerDbClosedDBError):
        db.ldb.get_volatile_tip()
    with pytest.raises(LedgerDbClosedDBError):
        db.ldb.open_forker_at_target(VolatileTip())


def test_point_older_than_the_volatile_anchor_is_too_old_before_gc():
    """``PointTooOld`` comes from projecting the volatile suffix, not from GC.

    ``openStateRefAtTarget`` rolls back on ``getVolatileLedgerSeq``
    (V2.hs:594-599, :635-665): a state the published sequence still holds
    but that lies below the volatile anchor cannot be acquired, even before
    ``garbageCollect`` drops it.
    """
    chain = gen_blocks(8, ORIGIN)
    db = open_ledger_db(3)
    assert isinstance(db.validate(0, chain), ValidateSuccessful)
    ldb = db.ldb
    assert db.internals.get_num_ledger_tables_handles() == 9  # nothing collected yet
    assert ldb.open_forker_at_target(SpecificPoint(chain[1].point())) == PointTooOld(None)
    assert ldb.open_forker_at_target(SpecificPoint(ORIGIN)) == PointTooOld(None)
    assert ldb.get_immutable_tip().last_applied_point == chain[4].point()
    frk = ldb.open_forker_at_target(SpecificPoint(chain[4].point()))
    assert frk.forker_get_ledger_state().last_applied_point == chain[4].point()
    frk.forker_close()
    # getPastLedgerState reads the same volatile projection.
    assert ldb.get_past_ledger_state(chain[1].point()) is None
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles()


def _same_slot_successor(pt: Point) -> TestBlock:
    """A successor of ``pt`` in the same slot (an EBB-like pair of states at one slot)."""
    b = gen_block(pt)
    return TestBlock(b.path, pt.slot, True, Tx(Token(pt), Token(Point(pt.slot, b.hash))))


def test_commit_with_equal_slot_states_splits_after_the_forker_anchor():
    """``implForkerCommit`` finds the forker's anchor among states that share its slot.

    ``splitAfterMeasure`` (AnchoredSeq.hs:581-606) with ``tipHashEquals``
    (Forker.hs:136-146): the prefix up to the anchor is kept, the states
    after it, including a newer state at the same slot, are orphaned and
    closed.
    """
    b0, b1 = gen_blocks(2, ORIGIN)
    e = _same_slot_successor(b1.point())
    b3 = gen_block(e.point())
    assert e.slot == b1.slot
    db = open_ledger_db(6)
    assert isinstance(db.validate(0, [b0, b1, e, b3]), ValidateSuccessful)
    # Roll back past e (same slot as b1) and switch: the anchor is b1, not e.
    fork = gen_blocks(1, b1.point(), fork_no=7)
    assert isinstance(db.validate(2, fork), ValidateSuccessful)
    ldb = db.ldb
    assert ldb.get_volatile_tip().last_applied_point == fork[0].point()
    assert ldb.get_past_ledger_state(b1.point()).last_applied_point == b1.point()
    assert ldb.get_past_ledger_state(e.point()) is None
    assert ldb.get_past_ledger_state(b3.point()) is None
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles() == 4
    # A forker anchored at the newer of two equal-slot states keeps both.
    e2 = _same_slot_successor(fork[0].point())
    assert isinstance(db.validate(0, [e2]), ValidateSuccessful)
    frk = ldb.open_forker_at_target(SpecificPoint(e2.point()))
    nxt = gen_block(e2.point())
    st = frk.forker_get_ledger_state()
    vals = frk.forker_read_tables(TestBlockLedger().get_block_key_sets(nxt))
    frk.forker_push(*TestBlockLedger().tick_then_apply(None, nxt, st, vals))
    _commit(db, frk)
    frk.forker_close()
    assert ldb.get_volatile_tip().last_applied_point == nxt.point()
    for b in (fork[0], e2):
        assert ldb.get_past_ledger_state(b.point()).last_applied_point == b.point()
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles()


def test_query_batch_size_zero_answers_empty():
    """``QueryBatchSize 0`` is accepted, as cardano-node does; ``Map.take 0`` reads nothing."""
    db = open_ledger_db(3, genesis_fn=lambda: (_empty_state(), {1: 1}), query_batch_size=0)
    ro = open_read_only_forker(db.ldb, VolatileTip())
    assert ro.roforker_range_read_tables(NoPreviousQuery()) == ({}, None)
    ro.roforker_close()
