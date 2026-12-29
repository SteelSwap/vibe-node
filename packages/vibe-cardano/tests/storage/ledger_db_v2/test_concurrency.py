"""Thread safety of the V2 LedgerDB: consistent views, held handles, lock order.

In Haskell, ``openStateRef`` reads the ``LedgerSeq`` in one STM transaction
and duplicates under ``ldbOpenHandlesLock`` (V2.hs:609-619), garbage
collection prunes under the write lock (V2.hs:348-355), and commit cleanup
closes the orphans under it (V2/Forker.hs:160-166). Here the same guarantees
come from the published cell plus the L1 lock; these tests run readers
against a writer that commits forks and collects garbage.

The TestBlock ledger gives a sharp check: the tables of every state hold
exactly one token, the token of that state's tip. A reader that got a state
from one version and tables from another would see a different token.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from vibe.cardano.network.block import ORIGIN, Origin
from vibe.cardano.storage.ledger_db.api import (
    ImmutableTip,
    SpecificPoint,
    ValidateSuccessful,
    VolatileTip,
)
from vibe.cardano.storage.ledger_db.v2.locks import (
    LockLevel,
    LockOrderViolation,
    held_levels,
    ordered,
)
from vibe.cardano.testing.ledger_db_test_block import TestBlockLedger, Token, gen_blocks
from vibe.cardano.testing.ledger_db_v2 import open_ledger_db
from vibe.core.resource_registry import AsyncCancelled, with_registry
from vibe.core.rwlock import RWLock

OPS = TestBlockLedger()


def _gc(db) -> None:
    pt = db.ldb.get_immutable_tip().last_applied_point
    db.ldb.garbage_collect(0 if isinstance(pt, Origin) else pt.slot)


def _check_forker(frk) -> None:
    st = frk.forker_get_ledger_state()
    tok = Token(st.last_applied_point)
    assert frk.forker_read_tables([tok]) == {tok: ()}
    assert frk.forker_read_statistics().ledger_table_size == 1


def test_readers_never_see_a_mixed_view():
    """Readers at the tip, the immutable tip and past points, while a writer forks and collects."""
    k = 4
    db = open_ledger_db(k)
    stop = threading.Event()
    errors: list[BaseException] = []
    reads = [0]

    def reader(target_kind: str) -> None:
        try:
            while not stop.is_set():
                # two separate reads: the immutable tip only moves forward, so
                # reading it first keeps imm <= vol without a joint snapshot
                imm = db.ldb.get_immutable_tip()
                vol = db.ldb.get_volatile_tip()
                assert _slot(imm) <= _slot(vol)
                if target_kind == "tip":
                    target = VolatileTip()
                elif target_kind == "imm":
                    target = ImmutableTip()
                else:
                    target = SpecificPoint(vol.last_applied_point)
                frk = db.ldb.open_forker_at_target(target)
                if not hasattr(frk, "forker_close"):
                    continue  # the point moved away: PointNotOnChain / PointTooOld
                try:
                    _check_forker(frk)
                    reads[0] += 1
                finally:
                    frk.forker_close()
        except BaseException as e:  # noqa: BLE001 - reported below
            errors.append(e)

    threads = [
        threading.Thread(target=reader, args=(kind,)) for kind in ("tip", "imm", "pt", "tip")
    ]
    for t in threads:
        t.start()
    fork = 1
    deadline = time.monotonic() + 1.5
    try:
        while time.monotonic() < deadline and not errors:
            pts = _volatile_points(db)
            n = min(len(pts) - 1, 2)
            blks = gen_blocks(n + 1, pts[len(pts) - 1 - n], fork_no=fork if n else 0)
            fork += 1
            assert isinstance(db.validate(n, blks), ValidateSuccessful)
            _gc(db)
    finally:
        stop.set()
        for t in threads:
            t.join()
    assert not errors, errors[0]
    assert reads[0] > 0
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles()


def _slot(st) -> int:
    pt = st.last_applied_point
    return -1 if isinstance(pt, Origin) else pt.slot


def _volatile_points(db) -> list:
    """The points of the volatile window, oldest first, anchor included."""
    seq = db.ldb.env.get_volatile_suffix.get_volatile_suffix()(db.ldb.env.seq.value)
    return [r.state.last_applied_point for r in seq.states_oldest_first()]


def test_held_forker_stays_readable_across_commits_and_gc():
    """A forker held while the chain moves on by more than ``k`` keeps answering."""
    k = 3
    db = open_ledger_db(k)
    blks = gen_blocks(2, ORIGIN)
    assert isinstance(db.validate(0, blks), ValidateSuccessful)
    held = db.ldb.open_forker_at_target(VolatileTip())
    more = gen_blocks(10, blks[-1].point())
    for b in more:
        assert isinstance(db.validate(0, [b]), ValidateSuccessful)
        _gc(db)
    # the held state is long pruned from the LedgerDB, but the forker owns its handle
    assert db.ldb.get_past_ledger_state(blks[-1].point()) is None
    _check_forker(held)
    held.forker_close()
    assert db.handle_balance() == db.internals.get_num_ledger_tables_handles()


def test_held_forker_in_another_thread():
    """The same, with the holder and the writer on different threads."""
    k = 2
    db = open_ledger_db(k)
    assert isinstance(db.validate(0, gen_blocks(1, ORIGIN)), ValidateSuccessful)
    opened, done = threading.Event(), threading.Event()
    errors: list[BaseException] = []

    def holder() -> None:
        try:
            frk = db.ldb.open_forker_at_target(VolatileTip())
            opened.set()
            done.wait(5)
            _check_forker(frk)
            frk.forker_close()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    t = threading.Thread(target=holder)
    t.start()
    opened.wait(5)
    tip = db.ldb.get_volatile_tip().last_applied_point
    for b in gen_blocks(6, tip):
        assert isinstance(db.validate(0, [b]), ValidateSuccessful)
        _gc(db)
    done.set()
    t.join()
    assert not errors, errors[0]


def test_lock_order_is_enforced():
    """Taking a lock at or below a level already held is a ``LockOrderViolation``."""
    l1, l2 = RWLock(), threading.Lock()
    with ordered(LockLevel.L0_CHAIN_SEL, threading.Lock()):
        with ordered(LockLevel.L1_OPEN_HANDLES, l1.read()):
            with ordered(LockLevel.L2_PUBLISH, l2):
                assert held_levels() == (
                    LockLevel.L0_CHAIN_SEL,
                    LockLevel.L1_OPEN_HANDLES,
                    LockLevel.L2_PUBLISH,
                )
    assert held_levels() == ()
    with ordered(LockLevel.L2_PUBLISH, l2), pytest.raises(LockOrderViolation):
        with ordered(LockLevel.L1_OPEN_HANDLES, l1.write()):
            pass
    with ordered(LockLevel.L1_OPEN_HANDLES, l1.read()), pytest.raises(LockOrderViolation):
        with ordered(LockLevel.L1_OPEN_HANDLES, l1.read()):  # L1 is never nested
            pass
    assert held_levels() == ()


def test_commit_cleanup_inside_the_transaction_is_a_lock_order_violation():
    """The cleanup takes L1; running it under the publish lock (L2) would invert the order."""
    db = open_ledger_db(3)
    blks = gen_blocks(2, ORIGIN)
    assert isinstance(db.validate(0, blks), ValidateSuccessful)
    frk = db.ldb.open_forker_at_target(SpecificPoint(blks[0].point()))
    b = gen_blocks(1, blks[0].point(), fork_no=7)[0]
    st = frk.forker_get_ledger_state()
    frk.forker_push(
        *OPS.tick_then_apply(None, b, st, frk.forker_read_tables([Token(st.last_applied_point)]))
    )
    with pytest.raises(LockOrderViolation), db.ldb.publish_txn() as txn:
        frk.forker_commit(txn)()  # wrong: cleanup must run after the transaction
    frk.forker_close()


def test_validate_under_chain_sel_lock():
    """ChainSel holds L0 for the whole validate-and-commit; the LedgerDB's locks nest under it."""
    db = open_ledger_db(3)
    with ordered(LockLevel.L0_CHAIN_SEL, threading.Lock()):
        assert isinstance(db.validate(0, gen_blocks(3, ORIGIN)), ValidateSuccessful)
        _gc(db)


def _plain_lock() -> tuple[Callable[[], Any], Callable[[], bool]]:
    lk = threading.Lock()
    return (lambda: lk), lk.locked


def _rw_write() -> tuple[Callable[[], Any], Callable[[], bool]]:
    rw = RWLock()
    return rw.write, lambda: rw._writer_active or rw._writers_waiting > 0


@pytest.mark.parametrize(
    ("level", "make"),
    [
        (LockLevel.L3_LEAF, _plain_lock),
        (LockLevel.L2_PUBLISH, _plain_lock),
        (LockLevel.L1_OPEN_HANDLES, _rw_write),
    ],
    ids=["L3", "L2", "L1"],
)
def test_a_cancel_never_leaves_a_lock_or_its_level_held(level, make):
    """A registry cancel landing anywhere in a section leaves nothing held.

    Haskell takes and releases these under ``mask`` (``atomically``, or the
    ``RAWLock``'s ``generalBracket``), so ``uninterruptibleCancel`` cannot
    leave a lock held. Before the sections were masked, about one cancel in
    six left the level recorded as held and one in thirty the lock itself
    (3,000 trials through the registry's ``throwTo``).
    """
    rng = random.Random(7)
    leaked = []
    with with_registry() as reg:
        for trial in range(200):
            cm, is_held = make()
            started = threading.Event()
            after: list[tuple[LockLevel, ...]] = []

            def body(cm=cm, started=started, after=after) -> None:
                try:
                    started.set()
                    while True:
                        with ordered(level, cm()):
                            pass
                except AsyncCancelled:
                    after.append(held_levels())
                    raise

            t = reg.fork_thread(f"locker-{trial}", body)
            started.wait()
            time.sleep(rng.random() * 0.002)
            t.cancel_thread()
            if after != [()] or is_held():
                leaked.append((trial, after, is_held()))
    assert leaked == []
