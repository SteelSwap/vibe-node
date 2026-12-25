"""ChainDB iterators (m7.6.5a) against Haskell's iterator tests and Haskell-written blocks.

* ``test_haskell_iterator_case`` transcribes all eight unit cases of
  ``Test.Ouroboros.Storage.ChainDB.Iterator``
  (vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/Iterator.hs:62-282):
  ``prop_773_bug``, ``prop_773_working`` and ``prop_1435_case1`` to
  ``prop_1435_case6``, each with the result Haskell states. Haskell runs them
  over the mock ImmutableDB and VolatileDB (``initIteratorEnv``, :396-439:
  ``simpleChunkInfo 10``, one block per VolatileDB file); here they run over
  vibe's real ImmutableDB and VolatileDB with the same geometry, storing the
  ported storage ``TestBlock`` (:mod:`vibe.cardano.testing.chain_db_test_block`). ``runIterator``'s
  ``consume`` (:378-390) is :func:`_consume`.
* The other tests cover the remaining branches of ``newIterator`` and
  ``implIteratorNext`` (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/Iterator.hs:239-830).
  Haskell has no unit case for them (its model-based ChainDB test covers them);
  the expected results here are the outcomes the code and its comments in
  ``Impl/Iterator.hs`` state, cited per test, so they are code-derived. Since
  m7.6.5c Haskell's ChainDB model traces check most of them as well
  (``tests/conformance/storage/test_chaindb_iterator_traces.py``, whose
  docstring names the two branches the traces cannot check).
* ``test_haskell_written_*`` stream Haskell-written preview blocks (the
  ImmutableDB chunks and the VolatileDB ``blocks-6.dat`` that m7.2.4 and
  m7.2.5 already use) and require the exact block bytes, read independently
  of the module under test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.block.real_point import RealPoint, real_point_to_point
from vibe.cardano.network.block import ORIGIN, BlockHash, Point
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.chain_db import iterator_impl
from vibe.cardano.storage.chain_db.api import InvalidIteratorRange
from vibe.cardano.storage.chain_db.iterator import (
    ForkTooOld,
    IteratorBlockGCed,
    IteratorExhausted,
    IteratorResult,
    MissingBlock,
)
from vibe.cardano.storage.chain_db.iterator_impl import (
    BlockGCedFromVolatileDB,
    BlockMissingFromVolatileDB,
    BlockWasCopiedToImmutableDB,
    IteratorEnv,
    IteratorKey,
    StreamFromBoth,
    StreamFromImmutableDB,
    StreamFromVolatileDB,
    SwitchBackToVolatileDB,
    UnknownRangeRequested,
    close_all_iterators,
    new_iterator,
)
from vibe.cardano.storage.chain_db.paths import CompletelyInVolatileDB, PartiallyInVolatileDB
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    StreamFromExclusive,
    StreamFromInclusive,
    StreamToInclusive,
)
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.chain_db_test_block import (
    ImmTestBlockCodec,
    TestBlock,
    TestBody,
    VolTestBlockCodec,
    block_real_point,
    first_block,
    first_ebb,
    mk_next_block,
    test_block_is_valid,
)
from vibe.cardano.testing.fakes.fs import SimHasFS

from ..immutable_db.haskell_db import entries_of, fixture_bytes
from ..immutable_db.imm_db import open_fixture_db
from ..volatile_db import fixture as vol_fixture

GET_BLOCK = BlockComponent.GET_BLOCK

# ---------------------------------------------------------------------------
# Haskell's setup (Iterator.hs:116-122, :396-439)
# ---------------------------------------------------------------------------

# All blocks on the same chain (Iterator.hs:117-122).
A = first_block(0, TestBody(0, True))
B = mk_next_block(A, 1, TestBody(0, True))
C = mk_next_block(B, 2, TestBody(0, True))
D = mk_next_block(C, 3, TestBody(0, True))
E = mk_next_block(D, 4, TestBody(0, True))

# The #1435 blocks (Iterator.hs:178-282): EBB, B and B' in slot 0.
EBB = first_ebb(TestBody(0, True))
B_AFTER_EBB = mk_next_block(EBB, 0, TestBody(0, True))
B_PRIME = mk_next_block(EBB, 0, TestBody(1, True))
EBB_PRIME = first_ebb(TestBody(1, True))


class Setup:
    """``initIteratorEnv`` (Iterator.hs:396-439) over vibe's real DBs.

    The ImmutableDB uses ``simpleChunkInfo 10`` and the VolatileDB one block
    per file (``mkBlocksPerFile 1``), so a garbage collection removes single
    blocks, as in Haskell's test. Both live on the in-memory file system.
    """

    def __init__(self, immutable: list[TestBlock], volatile: list[TestBlock]) -> None:
        self.imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=SimHasFS(),
                chunk_info=simple_chunk_info(10),
                codec_config=ImmTestBlockCodec(),
                check_integrity=test_block_is_valid,
                spawn=lambda _fn: None,
            )
        )
        for blk in immutable:
            self.imm.append_block(blk)
        self.vol = open_volatile_db(
            VolatileDbArgs(
                check_integrity=test_block_is_valid,
                codec=VolTestBlockCodec(),
                has_fs=SimHasFS(),
                max_blocks_per_file=mk_blocks_per_file(1),
            )
        )
        for blk in volatile:
            self.vol.put_block(blk)
        self.trace: list[object] = []
        self.env = IteratorEnv(self.imm, self.vol, tracer=self.trace.append)

    def copy_to_immutable(self, *blocks: TestBlock) -> None:
        for blk in blocks:
            self.imm.append_block(blk)

    def gc(self, slot: int) -> None:
        self.vol.garbage_collect(slot)

    async def open(self, from_: Any, to: Any, component: Any = GET_BLOCK) -> Any:
        return await new_iterator(self.env, lambda: self.env, None, component, from_, to)


async def _consume(it: Any) -> list[Any]:
    """``consume`` of ``runIterator`` (Iterator.hs:378-390): ``Right blk`` per
    block, a final ``Left pt`` for ``IteratorBlockGCed``, closing at the end.
    """
    out: list[Any] = []
    while True:
        res = await it.iterator_next()
        if isinstance(res, IteratorResult):
            out.append(("Right", res.value))
            continue
        await it.iterator_close()
        if isinstance(res, IteratorBlockGCed):
            out.append(("Left", res.point))
        else:
            assert isinstance(res, IteratorExhausted)
        return out


async def _run(setup: Setup, from_: Any, to: Any) -> Any:
    """``runIterator`` (Iterator.hs:364-376): the ``UnknownRange`` or the stream."""
    it = await setup.open(from_, to)
    if isinstance(it, MissingBlock | ForkTooOld):
        return it
    return await _consume(it)


def _right(*blocks: TestBlock) -> list[Any]:
    return [("Right", b) for b in blocks]


def incl(b: TestBlock) -> StreamFromInclusive:
    return StreamFromInclusive(block_real_point(b))


def excl(b: TestBlock) -> StreamFromExclusive:
    return StreamFromExclusive(real_point_to_point(block_real_point(b)))


def to(b: TestBlock) -> StreamToInclusive:
    return StreamToInclusive(block_real_point(b))


# ---------------------------------------------------------------------------
# The eight Haskell unit cases (Iterator.hs:62-282)
# ---------------------------------------------------------------------------

HASKELL_CASES = [
    # prop_773_bug (Iterator.hs:134-143): ImmutableDB A..D, VolatileDB C, D; A -> C.
    pytest.param([A, B, C, D], [C, D], incl(A), to(C), _right(A, B, C), id="773_bug"),
    # prop_773_working (Iterator.hs:151-160): ImmutableDB A..D, VolatileDB C, D, E; A -> E.
    pytest.param([A, B, C, D], [C, D, E], incl(A), to(E), _right(A, B, C, D, E), id="773_working"),
    # prop_1435_case1 (Iterator.hs:167-181): ImmutableDB EBB, B; B' -> B'.
    pytest.param(
        [EBB, B_AFTER_EBB],
        [],
        incl(B_PRIME),
        to(B_PRIME),
        ForkTooOld(incl(B_PRIME)),
        id="1435_case1",
    ),
    # prop_1435_case2 (Iterator.hs:188-202): ImmutableDB EBB, B; EBB' -> EBB'.
    pytest.param(
        [EBB, B_AFTER_EBB],
        [],
        incl(EBB_PRIME),
        to(EBB_PRIME),
        ForkTooOld(incl(EBB_PRIME)),
        id="1435_case2",
    ),
    # prop_1435_case3 (Iterator.hs:209-222): ImmutableDB EBB, B; EBB -> EBB.
    pytest.param([EBB, B_AFTER_EBB], [], incl(EBB), to(EBB), _right(EBB), id="1435_case3"),
    # prop_1435_case4 (Iterator.hs:229-242): ImmutableDB EBB, VolatileDB B; EBB -> EBB.
    pytest.param([EBB], [B_AFTER_EBB], incl(EBB), to(EBB), _right(EBB), id="1435_case4"),
    # prop_1435_case5 (Iterator.hs:249-262): ImmutableDB EBB; B' -> B'.
    pytest.param(
        [EBB], [], incl(B_PRIME), to(B_PRIME), ForkTooOld(incl(B_PRIME)), id="1435_case5"
    ),
    # prop_1435_case6 (Iterator.hs:269-282): ImmutableDB EBB; EBB' -> EBB'.
    pytest.param(
        [EBB], [], incl(EBB_PRIME), to(EBB_PRIME), ForkTooOld(incl(EBB_PRIME)), id="1435_case6"
    ),
]


@pytest.mark.parametrize(("immutable", "volatile", "from_", "to_", "expected"), HASKELL_CASES)
async def test_haskell_iterator_case(immutable, volatile, from_, to_, expected) -> None:
    """``prop_general_test`` (Iterator.hs:285-312): the error or the stream Haskell states."""
    assert await _run(Setup(immutable, volatile), from_, to_) == expected


def test_the_1435_blocks_share_slot_0() -> None:
    """The #1435 setup (Iterator.hs:162-282): EBB, B, B' and EBB' are distinct blocks in slot 0."""
    blocks = [EBB, B_AFTER_EBB, B_PRIME, EBB_PRIME]
    assert {b.header.slot for b in blocks} == {0}
    assert len({b.header.hash for b in blocks}) == 4
    assert EBB.header.is_ebb and EBB_PRIME.header.is_ebb
    assert not B_AFTER_EBB.header.is_ebb and not B_PRIME.header.is_ebb


# The trace events each case emits, read off ``newIterator`` (Impl/Iterator.hs:254-451).
# Haskell's test records them (``recordingTracerTVar``, Iterator.hs:370) but does not
# check them, so these are code-derived.
TRACE_CASES = [
    pytest.param(0, [StreamFromImmutableDB(incl(A), to(C))], id="773_bug"),
    pytest.param(
        1,
        [
            StreamFromBoth(
                incl(A), to(E), (block_real_point(C), block_real_point(D), block_real_point(E))
            )
        ],
        id="773_working",
    ),
    pytest.param(
        2,
        [
            StreamFromImmutableDB(incl(B_PRIME), to(B_PRIME)),
            UnknownRangeRequested(ForkTooOld(incl(B_PRIME))),
        ],
        id="1435_case1",
    ),
    pytest.param(6, [UnknownRangeRequested(ForkTooOld(incl(B_PRIME)))], id="1435_case5"),
]


@pytest.mark.parametrize(("case", "expected"), TRACE_CASES)
async def test_trace_of_haskell_case(case, expected) -> None:
    immutable, volatile, from_, to_, _ = HASKELL_CASES[case].values
    setup = Setup(immutable, volatile)
    await _run(setup, from_, to_)
    assert setup.trace == expected


# ---------------------------------------------------------------------------
# newIterator: the remaining branches (Impl/Iterator.hs:254-451)
# ---------------------------------------------------------------------------


async def test_invalid_bounds_raise_invalid_iterator_range() -> None:
    """``unless (validBounds from to) $ throwIO $ InvalidIteratorRange from to`` (:255-257)."""
    setup = Setup([A, B, C], [])
    with pytest.raises(InvalidIteratorRange) as exc:
        await setup.open(incl(C), to(B))
    assert exc.value.stream_from == incl(C) and exc.value.stream_to == to(B)
    with pytest.raises(InvalidIteratorRange):
        await setup.open(excl(B), to(B))


async def test_empty_immutable_db_streams_the_volatile_db() -> None:
    """``Origin -> findPathInVolatileDB`` (:279), ``CompletelyInVolatileDB`` (:348-349)."""
    setup = Setup([], [A, B, C])
    got = await _run(setup, StreamFromExclusive(ORIGIN), to(C))
    assert got == _right(A, B, C)
    pts = (block_real_point(A), block_real_point(B), block_real_point(C))
    assert setup.trace == [StreamFromVolatileDB(StreamFromExclusive(ORIGIN), to(C), pts)]


async def test_end_not_in_volatile_db_is_fork_too_old() -> None:
    """``NotInVolatileDB _hash -> throwError $ ForkTooOld from`` (:346)."""
    setup = Setup([], [A])
    assert await _run(setup, incl(A), to(B)) == ForkTooOld(incl(A))
    assert setup.trace == [UnknownRangeRequested(ForkTooOld(incl(A)))]


async def test_partial_path_on_an_empty_immutable_db_is_fork_too_old() -> None:
    """``streamFromBoth``: ``Origin -> throwError $ ForkTooOld from`` (:397-398)."""
    setup = Setup([], [C, D])
    assert await _run(setup, incl(A), to(D)) == ForkTooOld(incl(A))


async def test_partial_path_fitting_the_immutable_tip_streams_both() -> None:
    """``tipHash == predHash`` with points: ``startStream`` (:401-403, :440-451)."""
    setup = Setup([A, B], [C, D])
    assert await _run(setup, incl(A), to(D)) == _right(A, B, C, D)
    assert await _run(setup, excl(A), to(D)) == _right(B, C, D)


async def test_states_while_streaming_both() -> None:
    """``nextInImmutableDB`` (:713-726): ``NotDone`` keeps ``InImmutableDB`` with
    ``StreamFromExclusive pt``; ``DoneAfter`` with ``SwitchToVolatileDBFrom`` moves to
    ``InVolatileDB``; ``nextInVolatileDB`` (:697-705) then walks the path to ``Closed``.
    """
    setup = Setup([A, B], [C, D])
    it = await setup.open(incl(A), to(D))
    rp = block_real_point
    assert it._state.continue_after == incl(A)
    assert it._state.end == iterator_impl.SwitchToVolatileDBFrom(to(B), (rp(C), rp(D)))
    assert await it.iterator_next() == IteratorResult(A)
    assert it._state.continue_after == excl(A)
    assert await it.iterator_next() == IteratorResult(B)
    assert it._state == iterator_impl.InVolatileDB(excl(B), (rp(C), rp(D)))
    assert await it.iterator_next() == IteratorResult(C)
    assert it._state == iterator_impl.InVolatileDB(excl(C), (rp(D),))
    assert await it.iterator_next() == IteratorResult(D)
    assert it._state is iterator_impl.CLOSED
    assert await it.iterator_next() == IteratorExhausted()


async def test_ebb_tip_and_the_block_after_it_streams_both() -> None:
    """Case 4 of the ``EQ`` comment (:306-308): ImmutableDB ``.. :> EBB``, end point B:
    "find path in the VolatileDB", which then fits onto the EBB.
    """
    setup = Setup([EBB], [B_AFTER_EBB])
    assert await _run(setup, incl(EBB), to(B_AFTER_EBB)) == _right(EBB, B_AFTER_EBB)


async def test_path_not_fitting_the_immutable_tip_is_fork_too_old() -> None:
    """``dropWhile (/= pt) pts`` is ``[]``: "the path never fitted onto the tip" (:417-421)."""
    c2 = mk_next_block(B, 2, TestBody(1, True))
    d2 = mk_next_block(c2, 3, TestBody(1, True))
    e2 = mk_next_block(d2, 4, TestBody(1, True))
    setup = Setup([A, B, C, D], [c2, d2, e2])
    assert await _run(setup, incl(A), to(e2)) == ForkTooOld(incl(A))


class _StaleTipImmutableDB:
    """The ImmutableDB, but the first ``get_tip`` returns ``stale``: the tip as it was
    before a block was copied in, which is what ``streamFromBoth`` sees when the copy
    runs between ``start``'s and its own ``getTip`` (comment at :411-416).
    """

    def __init__(self, db: Any, stale: Any) -> None:
        self._db = db
        self._stale = stale

    def get_tip(self) -> Any:
        if self._stale is not None:
            tip, self._stale = self._stale, None
            return tip
        return self._db.get_tip()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)


async def test_path_ending_at_the_moved_tip_streams_only_the_immutable_db() -> None:
    """``[_tipPt] -> streamFromImmutableDBHelper (StreamToInclusive pt)`` (:427-433)."""
    setup = Setup([A, B, C], [C, D])
    stale = setup.imm.get_tip()
    setup.copy_to_immutable(D)
    setup.env.immutable_db = _StaleTipImmutableDB(setup.imm, stale)
    assert await _run(setup, incl(A), to(D)) == _right(A, B, C, D)
    assert setup.trace[-1] == StreamFromBoth(
        incl(A), to(D), (block_real_point(C), block_real_point(D))
    )


async def test_moved_tip_inside_the_path_shifts_the_switchover() -> None:
    """``_tipPt : pt' : pts' -> startStream pt (pt' NE.:| pts')`` (:422-426), with the
    tip moved since ``start`` read it.
    """
    setup = Setup([A, B], [B, C, D])
    stale = setup.imm.get_tip()
    setup.copy_to_immutable(C)
    setup.env.immutable_db = _StaleTipImmutableDB(setup.imm, stale)
    # start sees tip B; the path from A misses A (not in the VolatileDB)
    assert await _run(setup, incl(A), to(D)) == _right(A, B, C, D)


async def test_missing_lower_bound_in_the_immutable_db_is_missing_block() -> None:
    """``withExceptT missingBlockToUnknownRange`` (:369-370, :827-830): a wrong hash."""
    setup = Setup([A, B, C, D], [])
    wrong = RealPoint(1, b"\x11" * 32)
    got = await _run(setup, StreamFromInclusive(wrong), to(C))
    assert got == MissingBlock(wrong)
    assert setup.trace == [
        StreamFromImmutableDB(StreamFromInclusive(wrong), to(C)),
        UnknownRangeRequested(MissingBlock(wrong)),
    ]


async def test_missing_lower_bound_before_a_switch_is_missing_block() -> None:
    """``startStream``'s ``withExceptT missingBlockToUnknownRange`` (:442-450)."""
    setup = Setup([A, B], [C, D])
    wrong = RealPoint(0, b"\x11" * 32)
    assert await _run(setup, StreamFromInclusive(wrong), to(D)) == MissingBlock(wrong)


async def test_empty_paths_branches(monkeypatch) -> None:
    """The two empty-path branches (:348-350 ``emptyIterator``, :409-410 stream the
    ImmutableDB to its tip). ``computePath`` never returns an empty path for bounds
    that pass ``validBounds`` (the end block is always on it), so they are reached
    by forcing ``computePathVolatileDB``'s result.
    """
    setup = Setup([A, B], [])
    monkeypatch.setattr(
        iterator_impl, "compute_path_volatile_db", lambda *_a: CompletelyInVolatileDB(())
    )
    it = await setup.open(incl(B), to(E))
    assert await it.iterator_next() == IteratorExhausted()
    assert setup.env.iterators == {}  # ``makeIterator False``: not registered
    assert setup.env.next_iterator_key == 1  # but a key was taken
    monkeypatch.setattr(
        iterator_impl,
        "compute_path_volatile_db",
        lambda *_a: PartiallyInVolatileDB(B.header.hash, ()),
    )
    assert await _run(setup, incl(A), to(E)) == _right(A, B)


# ---------------------------------------------------------------------------
# implIteratorNext: copy and garbage collection while streaming (Impl/Iterator.hs:624-815)
# ---------------------------------------------------------------------------


async def test_blocks_copied_to_the_immutable_db_are_streamed_from_there() -> None:
    """The "Garbage collection" paragraph (:103-137) and ``InImmutableDBRetry``
    case 2 (:549-552): B and C are copied and collected before they are read;
    they come from the ImmutableDB, then the stream switches back for D and E.
    """
    setup = Setup([A], [B, C, D, E])
    it = await setup.open(excl(A), to(E))
    setup.copy_to_immutable(B, C)
    setup.gc(3)
    assert await it.iterator_next() == IteratorResult(B)
    assert isinstance(it._state, iterator_impl.InImmutableDBRetry)
    imm_it = it._state.immutable_iterator
    assert await it.iterator_next() == IteratorResult(C)  # the ImmutableDB tip: DoneAfter
    assert it._state == iterator_impl.InVolatileDB(
        excl(C), (block_real_point(D), block_real_point(E))
    )
    assert imm_it.has_next() is None  # closed by selectResult
    assert await _consume(it) == _right(D, E)
    rp = block_real_point
    assert setup.trace == [
        StreamFromVolatileDB(excl(A), to(E), (rp(B), rp(C), rp(D), rp(E))),
        BlockMissingFromVolatileDB(rp(B)),
        BlockWasCopiedToImmutableDB(rp(B)),
        BlockWasCopiedToImmutableDB(rp(C)),
        SwitchBackToVolatileDB(),
    ]


async def test_last_point_copied_with_more_in_the_immutable_db_closes() -> None:
    """``NotDone`` with the expected point and no points left: close (:750-757)."""
    setup = Setup([A], [B])
    it = await setup.open(excl(A), to(B))
    setup.copy_to_immutable(B, C)
    setup.gc(2)
    assert await it.iterator_next() == IteratorResult(B)
    assert it._state is iterator_impl.CLOSED
    assert await it.iterator_next() == IteratorExhausted()


async def test_last_point_is_the_immutable_tip_closes() -> None:
    """``DoneAfter`` with the expected point and no points left: ``Closed`` (:762-768)."""
    setup = Setup([A], [B])
    it = await setup.open(excl(A), to(B))
    setup.copy_to_immutable(B)
    setup.gc(2)
    assert await _consume(it) == _right(B)


@pytest.mark.parametrize("copied", [(B,), (B, C)], ids=["DoneAfter", "NotDone"])
async def test_garbage_collected_fork_block_is_iterator_block_gced(copied) -> None:
    """Point mismatch right after switching (``Nothing``): ``IteratorBlockGCed`` (:781-784),
    whether the ImmutableDB block read instead is its last (``DoneAfter``) or not.
    """
    b2 = mk_next_block(A, 1, TestBody(1, True))
    setup = Setup([A], [b2])
    it = await setup.open(excl(A), to(b2))
    setup.copy_to_immutable(*copied)
    setup.gc(2)
    assert await it.iterator_next() == IteratorBlockGCed(block_real_point(b2))
    assert it._state is iterator_impl.CLOSED
    assert setup.trace == [
        StreamFromVolatileDB(excl(A), to(b2), (block_real_point(b2),)),
        BlockMissingFromVolatileDB(block_real_point(b2)),
        BlockGCedFromVolatileDB(block_real_point(b2)),
    ]
    assert await it.iterator_next() == IteratorExhausted()


async def test_garbage_collected_block_not_in_the_immutable_db_is_iterator_block_gced() -> None:
    """``ImmutableDB.stream`` fails (``Left _``): ``IteratorBlockGCed`` (:688-693).

    Haskell leaves the state ``InVolatileDB`` in this branch; the next call
    finds the block missing again.
    """
    b2 = mk_next_block(A, 1, TestBody(1, True))
    setup = Setup([A], [b2])
    it = await setup.open(incl(b2), to(b2))
    setup.copy_to_immutable(B)
    setup.gc(2)
    assert await it.iterator_next() == IteratorBlockGCed(block_real_point(b2))
    assert isinstance(it._state, iterator_impl.InVolatileDB)
    assert await it.iterator_next() == IteratorBlockGCed(block_real_point(b2))
    await it.iterator_close()


async def test_mismatch_after_progress_switches_back_to_the_volatile_db() -> None:
    """Point mismatch after streaming from the ImmutableDB (``Just continueFrom``):
    ``SwitchBackToVolatileDB`` and read the VolatileDB again (:786-792).
    """
    c2 = mk_next_block(B, 2, TestBody(1, True))
    setup = Setup([A], [B, c2])
    it = await setup.open(excl(A), to(c2))
    setup.copy_to_immutable(B, C)
    setup.gc(2)
    assert await _consume(it) == _right(B, c2)
    assert setup.trace[-1] == SwitchBackToVolatileDB()


async def test_missing_block_with_an_empty_immutable_db_is_impossible() -> None:
    """``Origin -> error "nextInVolatileDB: impossible"`` (:672-679)."""
    setup = Setup([], [A])
    it = await setup.open(StreamFromExclusive(ORIGIN), to(A))
    setup.gc(1)
    with pytest.raises(RuntimeError, match="nextInVolatileDB: impossible"):
        await it.iterator_next()


class _EmptyStreamImmutableDB:
    """The ImmutableDB, but ``stream`` gives an iterator that is exhausted at once:
    what ``nextInImmutableDB`` sees as ``Done`` (:727-733).
    """

    def __init__(self, db: Any) -> None:
        self._db = db

    def stream(self, component: Any, start: Any, end: Any) -> Any:
        res = self._db.stream(component, start, end)
        res.close()
        return res

    def __getattr__(self, name: str) -> Any:
        return getattr(self._db, name)


async def test_done_in_the_immutable_db() -> None:
    """``Done`` with ``SwitchToVolatileDBFrom``: read the path from the VolatileDB;
    ``Done`` otherwise: ``Closed``, ``IteratorExhausted`` (:727-733).
    """
    setup = Setup([A, B], [C, D])
    setup.env.immutable_db = _EmptyStreamImmutableDB(setup.imm)
    assert await _run(setup, incl(A), to(D)) == _right(C, D)
    assert await _run(setup, incl(A), to(B)) == []


# ---------------------------------------------------------------------------
# Closing (Impl/Iterator.hs:453-520, :832-839)
# ---------------------------------------------------------------------------


async def test_iterators_are_registered_and_closed() -> None:
    """``createIterator`` registers the closer under a fresh key (:461-467, :485-489);
    ``implIteratorClose`` removes it and closes the ImmutableDB iterator (:514-520);
    ``closeAllIterators`` runs every closer (:835-839).
    """
    setup = Setup([A, B, C], [])
    it1 = await setup.open(incl(A), to(C))
    it2 = await setup.open(incl(B), to(C))
    assert set(setup.env.iterators) == {IteratorKey(0), IteratorKey(1)}
    imm_it = it1._state.immutable_iterator
    await it1.iterator_close()
    assert set(setup.env.iterators) == {IteratorKey(1)}
    assert imm_it.has_next() is None  # closed
    await it1.iterator_close()  # idempotent
    assert await it1.iterator_next() == IteratorExhausted()
    close_all_iterators(setup.env)
    assert setup.env.iterators == {}
    assert await it2.iterator_next() == IteratorExhausted()


async def test_operations_go_through_get_it_env() -> None:
    """``iteratorNext``/``iteratorClose`` obtain the environment through ``getItEnv``,
    which throws once the ChainDB is closed (:243-248, :469-476); the registered
    closer uses the environment directly, so ``closeAllIterators`` still works (:464-467).
    """
    setup = Setup([A, B], [])
    closed = False

    def get_it_env() -> IteratorEnv:
        if closed:
            raise RuntimeError("ClosedDBError")
        return setup.env

    it = await new_iterator(setup.env, get_it_env, None, GET_BLOCK, incl(A), to(B))
    closed = True
    with pytest.raises(RuntimeError, match="ClosedDBError"):
        await it.iterator_next()
    with pytest.raises(RuntimeError, match="ClosedDBError"):
        await it.iterator_close()
    close_all_iterators(setup.env)
    assert setup.env.iterators == {}


async def test_block_components_come_with_their_point() -> None:
    """``(,) <$> getPoint <*> blockComponent`` (:375, :448): any component streams."""
    setup = Setup([A, B], [C])
    it = await setup.open(incl(A), to(C), BlockComponent.GET_HASH)
    assert [v for _, v in await _consume(it)] == [A.header.hash, B.header.hash, C.header.hash]


# ---------------------------------------------------------------------------
# Haskell-written blocks
# ---------------------------------------------------------------------------


def _chunk_blocks(chunk: int) -> list[tuple[RealPoint, bytes]]:
    """The points and exact bytes of a fixture chunk's blocks, from the secondary
    index decoded with ``int.from_bytes`` (independent of the module under test).
    """
    data = fixture_bytes(chunk, "chunk")
    entries = entries_of(chunk)
    ends = [e.block_offset for e in entries[1:]] + [len(data)]
    return [
        (RealPoint(e.block_or_ebb.slot, e.header_hash), data[e.block_offset : end])  # type: ignore[union-attr]
        for e, end in zip(entries, ends, strict=True)
    ]


def _prev_hash(raw: bytes) -> bytes | None:
    """The previous hash of a Shelley-based disk block, read with cbor2."""
    _tag, era_block = cbor2.loads(raw)
    return era_block[0][0][2]


@pytest.mark.golden
async def test_haskell_written_blocks_across_the_immutable_volatile_boundary(
    tmp_path: Path,
) -> None:
    """ImmutableDB: the Haskell-written chunks 30380 and 30381. VolatileDB: the first
    20 blocks of chunk 30382 (the next blocks of the same chain). A stream from the
    tenth-last block of 30381 to the 20th of 30382 switches DBs at the immutable tip
    and yields exactly the Haskell-written bytes.
    """
    imm_blocks = _chunk_blocks(30381)
    vol_blocks = _chunk_blocks(30382)[:20]
    assert _prev_hash(vol_blocks[0][1]) == imm_blocks[-1][0].hash
    imm = open_fixture_db(tmp_path / "immutable", (30380, 30381))
    vol = open_volatile_db(
        VolatileDbArgs(check_integrity=bool, codec=CardanoVolatileCodec(), has_fs=SimHasFS())
    )
    try:
        for _pt, raw in vol_blocks:
            vol.put_block(decode_cardano_disk_block(raw))
        trace: list[object] = []
        env = IteratorEnv(imm, vol, tracer=trace.append)
        start, end = imm_blocks[-10][0], vol_blocks[-1][0]
        it = await new_iterator(
            env,
            lambda: env,
            None,
            BlockComponent.GET_RAW_BLOCK,
            StreamFromInclusive(start),
            StreamToInclusive(end),
        )
        got = [v for _, v in await _consume(it)]
        assert got == [raw for _, raw in imm_blocks[-10:] + vol_blocks]
        assert trace == [
            StreamFromBoth(
                StreamFromInclusive(start),
                StreamToInclusive(end),
                tuple(pt for pt, _ in vol_blocks),
            )
        ]
        # The same range ending at the immutable tip streams the ImmutableDB alone.
        it = await new_iterator(
            env,
            lambda: env,
            None,
            BlockComponent.GET_RAW_BLOCK,
            StreamFromInclusive(start),
            StreamToInclusive(imm_blocks[-1][0]),
        )
        assert [v for _, v in await _consume(it)] == [raw for _, raw in imm_blocks[-10:]]
    finally:
        vol.close_db()
        imm.close_db()


def _vol_chain(blocks: list[vol_fixture.ExpectedBlock], n: int) -> list[Any]:
    """A chain of ``n`` blocks of ``blocks-6.dat`` ending at its highest block, oldest first."""
    by_hash = {b.hash: b for b in blocks}
    tip = max(blocks, key=lambda b: (b.block_no, b.slot))
    chain = [tip]
    while len(chain) < n:
        prev = chain[-1].prev_hash
        assert isinstance(prev, BlockHash) and prev.hash in by_hash
        chain.append(by_hash[prev.hash])
    return chain[::-1]


@pytest.mark.golden
async def test_haskell_written_volatile_db_streams_exact_bytes(tmp_path: Path) -> None:
    """The Haskell-written ``blocks-6.dat`` (forks included): a 40-block range of its
    longest chain is ``CompletelyInVolatileDB`` and streams the exact bytes; a range
    from the immutable tip whose path leaves the VolatileDB elsewhere (the file's
    root block's predecessor is in neither DB) is ``ForkTooOld``.
    """
    data = vol_fixture.fixture_bytes()
    blocks, _ = vol_fixture.independent_blocks(data)
    chain = _vol_chain(blocks, 41)
    vol = vol_fixture.open_dir(vol_fixture.copy_fixture(tmp_path / "volatile").parent)
    imm = open_fixture_db(tmp_path / "immutable", (30380, 30381))
    try:
        env = IteratorEnv(imm, vol)

        def rp(b: Any) -> RealPoint:
            return RealPoint(b.slot, b.hash)

        start = StreamFromExclusive(Point(chain[0].slot, chain[0].hash))
        end = StreamToInclusive(rp(chain[-1]))
        it = await new_iterator(env, lambda: env, None, BlockComponent.GET_RAW_BLOCK, start, end)
        got = [v for _, v in await _consume(it)]
        assert got == [data[b.offset : b.offset + b.size] for b in chain[1:]]
        hashes = {b.hash for b in blocks}
        roots = [b for b in blocks if b.prev_hash.hash not in hashes]  # type: ignore[union-attr]
        assert len(roots) == 1
        tip = imm.get_tip()
        from_tip = StreamFromInclusive(RealPoint(tip.slot_no, tip.hash))
        res = await new_iterator(
            env, lambda: env, None, GET_BLOCK, from_tip, StreamToInclusive(rp(chain[-1]))
        )
        assert res == ForkTooOld(from_tip)
    finally:
        vol.close_db()
        imm.close_db()
