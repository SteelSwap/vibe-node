"""``LedgerSeq`` operations (V2/LedgerSeq.hs) and ``praosGetVolatileSuffix`` (Args.hs:135-140)."""

from __future__ import annotations

import pytest

from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.storage.ledger_db.api import LedgerDbPruneBeforeSlot, StateRef
from vibe.cardano.storage.ledger_db.args import (
    DefaultQueryBatchSize,
    RequestedQueryBatchSize,
    default_query_batch_size,
    praos_get_volatile_suffix,
    query_batch_size_from_config,
)
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.storage.ledger_db.v2.ledger_seq import empty, prune, prune_to_imm_tip_only
from vibe.cardano.testing.ledger_db_test_block import TestBlockLedger, gen_blocks, genesis

OPS = TestBlockLedger()


def _seq(n: int):
    res = InMemoryArgs().mk_resources(lambda _e: None, None)
    st, tables = genesis()
    seq = empty(OPS.get_tip, res.create_and_populate_state_ref_from_genesis(st, tables))
    blocks = gen_blocks(n, ORIGIN)
    for b in blocks:
        ref = seq.current_handle()
        vals = ref.tables.read(ref.state, OPS.get_block_key_sets(b))
        st2, d = OPS.tick_then_apply(None, b, ref.state, vals)
        seq = seq.extend(StateRef(st2, ref.tables.duplicate_with_diffs(ref.state, st2, d)))
    return seq, blocks, res


def test_queries():
    """``current``, ``anchor``, ``tip``, ``maxRollback``, ``isSaturated``, ``snapshots``."""
    seq, blocks, _ = _seq(5)
    assert seq.tip() == blocks[-1].point()
    assert seq.anchor_tip() == ORIGIN
    assert seq.max_rollback() == 5
    assert seq.is_saturated(5) and not seq.is_saturated(6)
    assert [i for i, _ in seq.snapshots()] == [0, 1, 2, 3, 4]
    assert seq.snapshots()[0][1] == seq.current()
    assert seq.immutable_tip_slot() == -1


def test_rollback_n_and_points():
    """``rollbackN`` within ``maxRollback`` only; ``rollback`` to the anchor and to elements."""
    seq, blocks, _ = _seq(5)
    assert seq.rollback_n(6) is None
    assert seq.rollback_n(5).tip() == ORIGIN
    assert seq.rollback_n(2).tip() == blocks[2].point()
    assert seq.rollback(ORIGIN).max_rollback() == 0
    assert seq.rollback(blocks[1].point()).tip() == blocks[1].point()
    assert seq.rollback(Point(blocks[1].slot, b"\x00" * 8)) is None
    assert seq.get_past_ledger_at(blocks[3].point()).last_applied_point == blocks[3].point()
    assert seq.get_past_ledger_at(Point(99, b"x")) is None


def test_split_after_measure_tries_anchor_then_newest_first():
    """``splitAfterMeasure``: anchor first, then the elements with the measure."""
    seq, blocks, _ = _seq(3)
    left, right = seq.split_after_measure(blocks[1].slot, lambda r: True)
    assert left.tip() == blocks[1].point()
    assert right.anchor_tip() == blocks[1].point() and right.max_rollback() == 1
    left, right = seq.split_after_measure(-1, lambda r: True)
    assert left.max_rollback() == 0 and right is seq
    assert seq.split_after_measure(blocks[1].slot, lambda r: False) is None


def test_prune_before_slot_closes_all_but_the_new_anchor():
    """``prune (LedgerDbPruneBeforeSlot s)``: the new anchor may be older than ``s``."""
    seq, blocks, res = _seq(5)
    before = list(seq.states_oldest_first())
    close, after = prune(LedgerDbPruneBeforeSlot(blocks[2].slot), seq)
    assert after.anchor_tip() == blocks[1].point()
    assert [r.state.last_applied_point for r in after.refs] == [b.point() for b in blocks[2:]]
    close()
    closed = [r.tables.closed for r in before]
    assert closed == [True, True, False, False, False, False]
    assert res.open_handles == 4


def test_prune_all_keeps_only_the_tip():
    """``pruneToImmTipOnly``."""
    seq, blocks, res = _seq(4)
    close, after = prune_to_imm_tip_only(seq)
    close()
    assert after.max_rollback() == 0 and after.anchor_tip() == blocks[-1].point()
    assert res.open_handles == 1
    close2, again = prune_to_imm_tip_only(after)
    close2()
    assert res.open_handles == 1 and again.anchor_tip() == blocks[-1].point()


def test_praos_volatile_suffix_and_anchor_newest():
    """``praosGetVolatileSuffix k = AS.anchorNewest k``."""
    seq, blocks, _ = _seq(6)
    cut = praos_get_volatile_suffix(4).get_volatile_suffix()
    vol = cut(seq)
    assert vol.max_rollback() == 4 and vol.anchor_tip() == blocks[1].point()
    assert praos_get_volatile_suffix(10).get_volatile_suffix()(seq) is seq
    with pytest.raises(ValueError):
        praos_get_volatile_suffix(0)


def test_query_batch_size():
    """``defaultQueryBatchSize``: 100 000 by default; any ``Word64`` is accepted, 0 included."""
    assert default_query_batch_size(DefaultQueryBatchSize()) == 100_000
    assert default_query_batch_size(RequestedQueryBatchSize(7)) == 7
    assert default_query_batch_size(RequestedQueryBatchSize(0)) == 0
    with pytest.raises(ValueError):
        RequestedQueryBatchSize(-1)
    with pytest.raises(ValueError):
        RequestedQueryBatchSize(2**64)


def test_query_batch_size_from_config():
    """``parseLedgerDbConfig`` (POM.hs:491-542, at line 542): an absent ``QueryBatchSize``
    is ``DefaultQueryBatchSize``, a set one ``RequestedQueryBatchSize``; nothing else is a
    batch size.
    """
    assert query_batch_size_from_config("DefaultQueryBatchSize") == DefaultQueryBatchSize()
    assert query_batch_size_from_config(7) == RequestedQueryBatchSize(7)
    for bad in (True, "7", None, 7.0):
        with pytest.raises(ValueError):
            query_batch_size_from_config(bad)


class _St:
    def __init__(self, point):
        self.point = point


def _equal_slot_seq():
    """Anchor at slot 5, then ``a``@5 and ``b``@5 (an EBB and its successor), then ``c``@6."""
    res = InMemoryArgs().mk_resources(lambda _e: None, None)
    anchor = res.create_and_populate_state_ref_from_genesis(_St(Point(5, b"z")), {})
    seq = empty(lambda s: s.point, anchor)
    for slot, h in [(5, b"a"), (5, b"b"), (6, b"c")]:
        seq = seq.extend(StateRef(_St(Point(slot, h)), anchor.tables.duplicate()))
    return seq


def test_equal_measures_split_newest_first_after_the_anchor():
    """``splitAfterMeasure`` with several states at one slot (EBBs).

    AnchoredSeq.hs:581-606: the anchor is tried first; otherwise ``FT.split
    (> k)`` and then ``viewr`` walks the elements with measure ``k`` from the
    newest, so the split is after the newest one that satisfies ``p``.
    """
    seq = _equal_slot_seq()
    tips = lambda s: [r.state.point.hash for r in s.refs]  # noqa: E731
    left, right = seq.split_after_measure(5, lambda r: r.state.point.hash == b"a")
    assert tips(left) == [b"a"] and right.anchor_tip() == Point(5, b"a")
    assert tips(right) == [b"b", b"c"]
    left, right = seq.split_after_measure(5, lambda r: True)
    assert left.anchor_tip() == Point(5, b"z") and tips(left) == []  # the anchor matches first
    assert right is seq
    left, right = seq.split_after_measure(5, lambda r: r.state.point.hash != b"z")
    assert tips(left) == [b"a", b"b"] and tips(right) == [b"c"]
    assert seq.split_after_measure(5, lambda r: r.state.point.hash == b"c") is None


def test_equal_measures_rollback_to_each_point():
    """``rollback`` to any of several states at one slot keeps exactly the prefix up to it."""
    seq = _equal_slot_seq()
    assert seq.rollback(Point(5, b"a")).tip() == Point(5, b"a")
    assert seq.rollback(Point(5, b"a")).max_rollback() == 1
    assert seq.rollback(Point(5, b"b")).tip() == Point(5, b"b")
    assert seq.rollback(Point(5, b"b")).max_rollback() == 2
    assert seq.rollback(Point(5, b"z")).max_rollback() == 0
    assert seq.rollback(Point(5, b"q")) is None
    assert seq.get_past_ledger_at(Point(5, b"a")).point == Point(5, b"a")
