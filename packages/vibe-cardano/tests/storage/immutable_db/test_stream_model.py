"""Streaming against a port of the Haskell ImmutableDB model.

Ports the ``Stream``, ``StreamAll``, ``IteratorNext``, ``IteratorHasNext``
and ``IteratorClose`` commands of
vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/
Storage/ImmutableDB/StateMachine.hs (``Cmd``, StateMachine.hs:138-142;
``run``, :258-262; ``genBounds``, :694-750) and their semantics in
``Model.hs`` (``lookupBlock``, Model.hs:190-218; ``streamModel``, :542-618;
``streamAllModel``, :620-633; ``iteratorNextModel``, ``iteratorHasNextModel``,
``iteratorCloseModel``, :635-675). Chains of the ported ``TestBlock``
(:mod:`.synthetic_block`) are generated on small EBB-capable chunks, so
EBB/regular pairs in one slot, empty slots and empty chunks all occur. A
prefix of the chain is appended to a real ``ImmutableDBImpl`` on the
in-memory file system before the first command, and the rest by
``AppendBlock`` commands (``appendBlockImpl``; ``appendBlockModel``,
Model.hs:521-540) mixed with the stream commands, as ``generateCmd``
mixes them (StateMachine.hs:551-570). So iterators stay open while blocks
are appended to their chunk, while new chunks are started and while the
cache moves the current chunk to the past chunks; an open iterator keeps
the blocks it had when it was opened (``IteratorModel``, Model.hs:167).
Only valid (newer than the tip) appends are generated here; the invalid
ones are in ``test_model.py``. Every command reads every block component
(``allComponents``), so decoding through the DB's codec is checked too.

Responses are compared as ``postcondition`` does (StateMachine.hs:852-859),
except that an ``EmptySlot`` is compared by its point only: the model does
not know the chunk geometry and fills in chunk 0 and no offsets
(Model.hs:217-218). Extra invariant: every open iterator holds exactly one
chunk handle, and a closed or exhausted one holds none.

Deterministic (``derandomize=True``), so it can run on Antithesis too.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from vibe.cardano.consensus.block.real_point import (
    RealPoint,
    point_to_with_origin_real_point,
    real_point_to_point,
)
from vibe.cardano.network.block import ORIGIN, Origin
from vibe.cardano.storage.fs.api import ReadMode
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    CompareTip,
    EmptySlot,
    InvalidIteratorRangeError,
    IteratorExhausted,
    IteratorResult,
    MissingBlock,
    NewerThanTip,
    StreamFrom,
    StreamFromExclusive,
    StreamFromInclusive,
    StreamTo,
    StreamToInclusive,
    WrongHash,
    iterator_to_list,
    stream_all,
    valid_bounds,
)
from vibe.cardano.storage.immutable_db.chunks import ChunkInfo, simple_chunk_info, slot_no_of_ebb
from vibe.cardano.storage.immutable_db.impl import ImmutableDBImpl
from vibe.cardano.testing.fakes.fs import SimHasFS

from .imm_db import open_db_at
from .synthetic_block import (
    ALL_COMPONENTS,
    SynBlock,
    SynCodec,
    all_components,
    block_tip,
    is_valid,
    mk_block,
    point,
)

pytestmark = pytest.mark.property

PROPERTY = settings(
    max_examples=200,
    deadline=None,
    derandomize=True,
    database=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)

C = BlockComponent
ALL = ALL_COMPONENTS


def open_synth_db(fs: SimHasFS, chunk_info: ChunkInfo, blocks: list[SynBlock]) -> ImmutableDBImpl:
    """An empty DB on ``fs`` with ``blocks`` appended in order."""
    db = open_db_at(
        None, has_fs=fs, chunk_info=chunk_info, codec=SynCodec(), check_integrity=is_valid
    )
    for b in blocks:
        db.append_block(b)
    return db


def ebb(epoch_size: int, epoch: int, block_no: int, salt: int) -> SynBlock:
    return mk_block(epoch * epoch_size, block_no, ebb_epoch=epoch, salt=salt)


# ---------------------------------------------------------------------------
# Chains
# ---------------------------------------------------------------------------


@st.composite
def chains(draw: st.DrawFn) -> tuple[int, list[SynBlock]]:
    """An epoch (chunk) size and a valid chain: each block newer than the last
    by ``CompareTip``; an EBB sits at the first slot of its epoch and may be
    followed by a regular block in the same slot (``genAppendBlock``/
    ``genAppendEBB``, StateMachine.hs:640-680).
    """
    epoch_size = draw(st.integers(2, 5))
    steps = draw(st.lists(st.tuples(st.booleans(), st.integers(0, 2 * epoch_size)), max_size=24))
    blocks: list[SynBlock] = []
    for salt, (is_ebb, gap) in enumerate(steps):
        last = blocks[-1].header if blocks else None
        if is_ebb:
            epoch = 0 if last is None else last.slot // epoch_size + 1
            # EBBs share the block number of their predecessor.
            blocks.append(ebb(epoch_size, epoch, 0 if last is None else last.block_no, salt))
            continue
        if last is None:
            slot = gap
        elif last.ebb_epoch is not None:
            # Favour the regular block sharing the EBB's slot (gap 0).
            slot = last.slot + (0 if gap % 2 == 0 else gap)
        else:
            slot = last.slot + 1 + gap
        block_no = 0 if last is None else last.block_no + 1
        blocks.append(mk_block(slot, block_no, salt=salt))
    return epoch_size, blocks


# ---------------------------------------------------------------------------
# The model (Model.hs)
# ---------------------------------------------------------------------------


@dataclass
class Model:
    blocks: list[SynBlock]
    iterators: dict[int, list[SynBlock]] = field(default_factory=dict)
    next_id: int = 0

    def tip(self) -> SynBlock | None:
        return self.blocks[-1] if self.blocks else None

    def lookup(self, pt: RealPoint) -> SynBlock | MissingBlock:
        """``lookupBlock`` (Model.hs:190-218)."""
        in_slot = [b for b in self.blocks if b.header.slot == pt.slot]
        for b in in_slot:
            if b.header.hash == pt.hash:
                return b
        if in_slot:
            return WrongHash(pt, tuple(b.header.hash for b in in_slot))
        tip = self.tip()
        if tip is None or pt.slot > tip.header.slot:
            tip_point = ORIGIN if tip is None else real_point_to_point(point(tip))
            return NewerThanTip(pt, tip_point)
        return EmptySlot(pt, 0, (), None)

    def stream(self, start: StreamFrom, end: StreamTo) -> int | MissingBlock:
        """``streamModel`` (Model.hs:542-618); raises like the real DB."""
        if not valid_bounds(start, end):
            raise InvalidIteratorRangeError(start, end)
        to_blk = self.lookup(end.point)
        if not isinstance(to_blk, SynBlock):
            return to_blk
        from_blk: SynBlock | None
        match start:
            case StreamFromInclusive(point=pt):
                found = self.lookup(pt)
                if not isinstance(found, SynBlock):
                    return found
                from_blk = found
            case StreamFromExclusive(point=p):
                rp = point_to_with_origin_real_point(p)
                if isinstance(rp, Origin):
                    from_blk = None
                else:
                    found = self.lookup(rp)
                    if not isinstance(found, SynBlock):
                        return found
                    from_blk = found
        if from_blk is not None and CompareTip(block_tip(from_blk)) > CompareTip(
            block_tip(to_blk)
        ):
            raise InvalidIteratorRangeError(start, end)
        blks = list(self.blocks)
        # applyLowerBound
        match start:
            case StreamFromInclusive(point=pt):
                blks = blks[[point(b) for b in blks].index(pt) :]
            case StreamFromExclusive(point=p) if not isinstance(p, Origin):
                rp = point_to_with_origin_real_point(p)
                blks = blks[[point(b) for b in blks].index(rp) + 1 :]
        # applyUpperBound: takeUntil (== end)
        cut = [point(b) for b in blks].index(end.point)
        it_id = self.next_id
        self.next_id += 1
        self.iterators[it_id] = blks[: cut + 1]
        return it_id

    def next(self, it_id: int) -> IteratorResult[Any] | IteratorExhausted:
        """``iteratorNextModel`` (Model.hs:635-660)."""
        blks = self.iterators.get(it_id)
        if blks is None:
            return IteratorExhausted.ITERATOR_EXHAUSTED
        if not blks:
            del self.iterators[it_id]
            return IteratorExhausted.ITERATOR_EXHAUSTED
        b = blks.pop(0)
        return IteratorResult(all_components(b))

    def has_next(self, it_id: int) -> RealPoint | None:
        """``iteratorHasNextModel`` (Model.hs:662-671)."""
        blks = self.iterators.get(it_id)
        return point(blks[0]) if blks else None

    def close(self, it_id: int) -> None:
        """``iteratorCloseModel`` (Model.hs:673-675)."""
        self.iterators.pop(it_id, None)


def same_missing(a: object, b: object) -> bool:
    if isinstance(a, EmptySlot) and isinstance(b, EmptySlot):
        return a.point == b.point
    return a == b


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def bounds(draw: st.DrawFn, blocks: list[SynBlock], fresh: bytes) -> tuple[StreamFrom, StreamTo]:
    """``genBounds`` (StateMachine.hs:738-750): likely-invalid random/existing
    bounds, or a valid range of existing blocks.
    """
    max_slot = (blocks[-1].header.slot if blocks else 0) + 3
    hashes = [b.header.hash for b in blocks] + [fresh]

    def random_point() -> RealPoint:
        return RealPoint(draw(st.integers(0, max_slot)), draw(st.sampled_from(hashes)))

    def random_or_existing() -> RealPoint:
        if blocks and draw(st.booleans()):
            return point(draw(st.sampled_from(blocks)))
        return random_point()

    def from_with(pt: RealPoint) -> StreamFrom:
        if draw(st.booleans()):
            return StreamFromInclusive(pt)
        if draw(st.integers(0, 4)) == 0:
            return StreamFromExclusive(ORIGIN)
        return StreamFromExclusive(real_point_to_point(pt))

    if not blocks or draw(st.integers(0, 3)) == 0:
        return from_with(random_or_existing()), StreamToInclusive(random_or_existing())
    pts = [point(b) for b in blocks]
    start = from_with(draw(st.sampled_from(pts)))
    lo = 0
    if isinstance(start, StreamFromInclusive):
        lo = pts.index(start.point)
    elif not isinstance(rp := point_to_with_origin_real_point(start.point), Origin):
        lo = pts.index(rp)
    return start, StreamToInclusive(draw(st.sampled_from(pts[lo:])))


def open_handles(fs: SimHasFS) -> int:
    return sum(1 for f in fs._handles.values() if f.is_open and isinstance(f.mode, ReadMode))


@PROPERTY
@given(chain=chains(), data=st.data())
def test_streaming_matches_the_model(chain: tuple[int, list[SynBlock]], data: Any) -> None:
    epoch_size, chain_blocks = chain
    initial = data.draw(st.integers(0, len(chain_blocks)))
    pending = list(chain_blocks[initial:])
    fs = SimHasFS()
    db = open_synth_db(fs, simple_chunk_info(epoch_size), chain_blocks[:initial])
    model = Model(list(chain_blocks[:initial]))
    blocks = model.blocks
    real_its: dict[int, Any] = {}
    fresh = b"\xee" * 32

    for _ in range(data.draw(st.integers(1, 40))):
        open_ids = sorted(real_its)
        cmd = data.draw(
            st.sampled_from(
                ["stream", "stream", "stream_all"]
                + (["append", "append", "append"] if pending else [])
                + (["next", "next", "has_next", "close"] if open_ids else [])
            )
        )
        if cmd == "append":
            blk = pending.pop(0)
            if any(it.has_next() is not None for it in real_its.values()):
                new_chunk = not blocks or blk.header.slot // epoch_size > (
                    blocks[-1].header.slot // epoch_size
                )
                event(f"append with an open iterator (new chunk: {new_chunk})")
            db.append_block(blk)
            blocks.append(blk)
            assert db.get_tip() == block_tip(blk)
        elif cmd == "stream":
            start, end = bounds(data.draw, blocks, fresh)
            try:
                expected = model.stream(start, end)
            except InvalidIteratorRangeError:
                with pytest.raises(InvalidIteratorRangeError):
                    db.stream(ALL, start, end)
                continue
            got = db.stream(ALL, start, end)
            if isinstance(expected, int):
                assert not isinstance(got, EmptySlot | WrongHash | NewerThanTip), (start, end)
                real_its[expected] = got
            else:
                assert same_missing(got, expected), (start, end, got, expected)
        elif cmd == "stream_all":
            if not blocks:
                assert iterator_to_list(stream_all(db, ALL)) == []
            else:
                got_all = iterator_to_list(stream_all(db, ALL))
                assert got_all == [all_components(b) for b in blocks]
        else:
            it_id = data.draw(st.sampled_from(open_ids))
            it = real_its[it_id]
            if cmd == "next":
                assert it.next() == model.next(it_id)
            elif cmd == "has_next":
                assert it.has_next() == model.has_next(it_id)
            else:
                it.close()
                model.close(it_id)
        # Every open iterator holds one chunk handle; exhausted ones none.
        live = sum(1 for i in real_its.values() if i.has_next() is not None)
        assert open_handles(fs) == live
        for i, it in real_its.items():
            assert it.has_next() == model.has_next(i)

    for it in real_its.values():
        it.close()
    assert open_handles(fs) == 0
    db.close_db()


def test_ebb_and_regular_block_in_one_slot() -> None:
    """Streaming from the regular block to the EBB of the same slot is the one
    invalid range ``validBounds`` cannot see (Iterator.hs:151-159).
    """
    ci = simple_chunk_info(3)
    blocks = [
        ebb(3, 0, 0, 0),
        mk_block(0, 0, salt=1),
        mk_block(2, 1, salt=2),
        ebb(3, 1, 1, 3),
        mk_block(3, 2, salt=4),
    ]
    assert slot_no_of_ebb(ci, 1) == 3
    db = open_synth_db(SimHasFS(), ci, blocks)
    e, reg = point(blocks[3]), point(blocks[4])
    with pytest.raises(InvalidIteratorRangeError):
        db.stream(ALL, StreamFromInclusive(reg), StreamToInclusive(e))
    it = db.stream(C.GET_IS_EBB, StreamFromInclusive(e), StreamToInclusive(reg))
    assert iterator_to_list(it) == [True, False]  # type: ignore[arg-type]
    it = db.stream(C.GET_HASH, StreamFromExclusive(real_point_to_point(e)), StreamToInclusive(reg))
    assert iterator_to_list(it) == [reg.hash]  # type: ignore[arg-type]
    # A wrong hash in a slot with both: both hashes, the EBB's first.
    pt = RealPoint(3, b"\x00" * 32)
    assert db.stream(ALL, StreamFromInclusive(pt), StreamToInclusive(reg)) == WrongHash(
        pt, (e.hash, reg.hash)
    )
    assert iterator_to_list(stream_all(db, C.GET_SLOT)) == [0, 0, 2, 3, 3]
    db.close_db()


def test_streaming_skips_empty_chunks() -> None:
    ci = simple_chunk_info(2)
    blocks = [mk_block(1, 0, salt=0), mk_block(9, 1, salt=1), ebb(2, 5, 1, 2)]
    fs = SimHasFS()
    db = open_synth_db(fs, ci, blocks)
    assert iterator_to_list(stream_all(db, ALL)) == [all_components(b) for b in blocks]
    assert iterator_to_list(stream_all(db, C.GET_SLOT)) == [1, 9, 10]
    assert open_handles(fs) == 0
    db.close_db()
