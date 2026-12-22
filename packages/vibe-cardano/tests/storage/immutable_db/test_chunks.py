"""Chunk geometry: the Cardano chunk size, the Haskell ``Chunks`` properties,
and the layout laws on generated data.

The Cardano chunk size (10·k with an EBB slot) is checked against the cited
Haskell sources and against the preview fixtures written by Haskell (every
block's slot lands in its file's chunk, and a finalised primary index has
``10·k + 2`` offsets). The properties port
vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ImmutableDB/Chunks.hs;
the layout laws restate Chunks/Layout.hs (extra evidence, not verification).
"""

from __future__ import annotations

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.storage.immutable_db.api import Tip
from vibe.cardano.storage.immutable_db.chunks import (
    FIRST_CHUNK_NO,
    ChunkCannotContainEBBs,
    ChunkSize,
    ChunkSlot,
    NoMoreRelativeSlots,
    NotSameChunk,
    NotWithinBounds,
    RelativeSlot,
    UniformChunkSize,
    cardano_chunk_info,
    chunk_index_of_slot,
    chunk_info_supports_ebbs,
    chunk_slot_for_block_or_ebb,
    chunk_slot_for_boundary_block,
    chunk_slot_for_regular_block,
    chunk_slot_for_relative_slot,
    chunk_slot_for_tip,
    chunk_slot_for_unknown_block,
    chunk_slot_to_block_or_ebb,
    chunk_slot_to_slot,
    chunks_between,
    compare_relative_slot,
    count_chunks,
    first_block_or_ebb,
    max_relative_index,
    max_relative_slot,
    mk_relative_slot,
    next_chunk_no,
    next_relative_slot,
    prev_chunk_no,
    relative_slot_is_ebb,
    simple_chunk_info,
    single_chunk_info,
    slot_might_be_ebb,
    slot_no_of_block_or_ebb,
    slot_no_of_ebb,
    unsafe_next_relative_slot,
)
from vibe.cardano.storage.immutable_db.types import EBB, Block

from .haskell_db import CHUNKS, PREVIEW_CHUNK_INFO, REPO, entries_of, fixture_bytes

PROPERTY = settings(max_examples=500, deadline=None, derandomize=True, database=None)

CHUNK_NOS = st.integers(0, 10_000)
"""Haskell: ``instance Arbitrary ChunkNo`` (Arbitrary.hs:167-169), 0-10000."""

CHUNK_SIZES = st.builds(ChunkSize, st.booleans(), st.integers(1, 100))
"""Haskell: ``instance Arbitrary ChunkSize`` (Arbitrary.hs:171-175)."""

SLOTS = st.integers(0, 2**40)


# ---------------------------------------------------------------------------
# Cardano chunk size: 10·k from the first era
# ---------------------------------------------------------------------------


def _lines(path: str, first: int, last: int) -> str:
    return "\n".join((REPO / path).read_text().splitlines()[first - 1 : last])


@pytest.mark.golden
def test_cardano_chunk_info_follows_the_cited_haskell_sources() -> None:
    cardano = "vendor/ouroboros-consensus/ouroboros-consensus-cardano/src"
    hfc = _lines(
        "vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/"
        "Ouroboros/Consensus/HardFork/Combinator/Node/InitStorage.hs",
        21,
        29,
    )
    assert "chunk info from the first era" in hfc and "(hd cfgs)" in hfc
    byron = _lines(f"{cardano}/byron/Ouroboros/Consensus/Byron/Node.hs", 311, 319)
    assert "simpleChunkInfo" in byron and "kEpochSlots" in byron and "gdK" in byron
    shelley = _lines(f"{cardano}/shelley/Ouroboros/Consensus/Shelley/Node/Common.hs", 101, 111)
    assert "simpleChunkInfo" in shelley and "(* 10)" in shelley and "maxRollbacks" in shelley
    eras = _lines(
        f"{cardano}/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Block.hs", 246, 246
    )
    assert eras == "type CardanoEras c = ByronBlock ': CardanoShelleyEras c"  # Byron is first

    assert cardano_chunk_info(432) == UniformChunkSize(ChunkSize(True, 4320))
    assert cardano_chunk_info(2160) == simple_chunk_info(21600)  # mainnet: one chunk per epoch
    assert chunk_info_supports_ebbs(cardano_chunk_info(2160))


@pytest.mark.golden
@pytest.mark.parametrize("chunk", CHUNKS)
def test_preview_fixtures_have_cardano_geometry(chunk: int) -> None:
    ci = PREVIEW_CHUNK_INFO
    for entry in entries_of(chunk):
        assert isinstance(entry.block_or_ebb, Block)
        slot = entry.block_or_ebb.slot
        assert chunk_index_of_slot(ci, slot) == chunk
        cs = chunk_slot_for_regular_block(ci, slot)
        assert cs.chunk_index == chunk
        assert 1 <= cs.chunk_relative.index <= 4320
        assert chunk_slot_to_slot(ci, cs) == slot
    assert len(fixture_bytes(chunk, "primary")) == 1 + 4 * (max_relative_index(ci.chunk_size) + 2)


# ---------------------------------------------------------------------------
# Ported: Test/Ouroboros/Storage/ImmutableDB/Chunks.hs
# ---------------------------------------------------------------------------


@pytest.mark.property
@PROPERTY
@given(CHUNK_NOS, CHUNK_NOS)
def test_property_chunks_between_is_never_empty(a: int, b: int) -> None:
    """Haskell: ``property_chunksBetween_is_never_empty`` (Chunks.hs:11-13)."""
    assert chunks_between(a, b)


@pytest.mark.property
@PROPERTY
@given(CHUNK_NOS)
def test_property_chunks_between_is_singleton_when_bounds_are_equal(a: int) -> None:
    """Haskell: ``property_chunksBetween_is_singleton_when_bounds_are_equal`` (Chunks.hs:15-17)."""
    assert chunks_between(a, a) == [a]


@pytest.mark.property
@PROPERTY
@given(CHUNK_NOS, CHUNK_NOS)
def test_property_chunks_between_is_invariant_to_argument_order(a: int, b: int) -> None:
    """Haskell: ``property_chunksBetween_is_invariant_to_argument_order`` (Chunks.hs:19-21)."""
    assert chunks_between(a, b) == chunks_between(b, a)


@pytest.mark.property
@PROPERTY
@given(CHUNK_NOS, CHUNK_NOS)
def test_property_chunks_between_result_is_sorted(a: int, b: int) -> None:
    """Haskell: ``property_chunksBetween_result_is_sorted`` (Chunks.hs:23-26)."""
    result = chunks_between(a, b)
    assert result == sorted(result)


@pytest.mark.property
@PROPERTY
@given(CHUNK_NOS, CHUNK_NOS)
def test_property_chunks_between_result_length_indicates_inclusive_bounds(a: int, b: int) -> None:
    """Haskell: ``property_chunksBetween_result_length_indicates_inclusive_bounds`` (Chunks.hs:28-32)."""
    assert len(chunks_between(a, b)) == 1 + abs(a - b)
    assert count_chunks(a, b) == abs(a - b)


# ---------------------------------------------------------------------------
# Layout laws (Chunks/Layout.hs), on generated geometry
# ---------------------------------------------------------------------------


@pytest.mark.property
@PROPERTY
@given(CHUNK_SIZES, SLOTS)
def test_regular_slot_round_trips(size: ChunkSize, slot: int) -> None:
    ci = single_chunk_info(size)
    cs = chunk_slot_for_regular_block(ci, slot)
    assert cs.chunk_index == chunk_index_of_slot(ci, slot)
    assert not relative_slot_is_ebb(cs.chunk_relative)
    assert 0 <= cs.chunk_relative.index <= max_relative_index(size)
    assert chunk_slot_to_slot(ci, cs) == slot
    assert chunk_slot_to_block_or_ebb(ci, cs) == Block(slot)
    assert chunk_slot_for_block_or_ebb(ci, Block(slot)) == cs
    assert slot_no_of_block_or_ebb(ci, Block(slot)) == slot


@pytest.mark.property
@PROPERTY
@given(st.integers(1, 100), CHUNK_NOS)
def test_ebb_is_relative_slot_zero_and_shares_the_first_regular_slot(n: int, epoch: int) -> None:
    ci = simple_chunk_info(n)
    cs = chunk_slot_for_boundary_block(ci, epoch)
    assert cs == ChunkSlot(epoch, first_block_or_ebb(ci, epoch))
    assert relative_slot_is_ebb(cs.chunk_relative)
    assert chunk_slot_to_block_or_ebb(ci, cs) == EBB(epoch)
    first_regular = chunk_slot_for_regular_block(ci, epoch * n)
    assert slot_no_of_ebb(ci, epoch) == epoch * n == chunk_slot_to_slot(ci, first_regular)
    assert cs < first_regular  # the EBB comes first in its slot
    assert slot_might_be_ebb(ci, epoch * n) == epoch
    chunk, if_ebb, if_regular = chunk_slot_for_unknown_block(ci, epoch * n)
    assert (chunk, if_ebb, if_regular) == (epoch, cs, first_regular)
    tip = Tip(slot_no=epoch * n, is_ebb=True, block_no=0, hash=b"")
    assert chunk_slot_for_tip(ci, tip) == cs
    assert chunk_slot_for_tip(ci, Tip(epoch * n, False, 0, b"")) == first_regular


@pytest.mark.property
@PROPERTY
@given(CHUNK_SIZES, SLOTS)
def test_slot_might_be_ebb_only_for_the_first_regular_slot(size: ChunkSize, slot: int) -> None:
    ci = single_chunk_info(size)
    expected = (
        slot // size.num_regular_blocks
        if size.chunk_can_contain_ebb and slot % size.num_regular_blocks == 0
        else None
    )
    assert slot_might_be_ebb(ci, slot) == expected
    _, if_ebb, _ = chunk_slot_for_unknown_block(ci, slot)
    assert (if_ebb is None) == (expected is None)


@pytest.mark.property
@PROPERTY
@given(CHUNK_SIZES, st.lists(st.tuples(SLOTS, st.booleans()), min_size=2, max_size=8))
def test_chunk_slot_order_is_slot_order_with_ebb_first(
    size: ChunkSize, blocks: list[tuple[int, bool]]
) -> None:
    """``ChunkSlot``'s ``Ord`` (Layout.hs:145-153) agrees with ``CompareTip``:
    by slot, and an EBB before the regular block sharing its slot.
    """
    ci = single_chunk_info(size)
    n = size.num_regular_blocks
    keyed = []
    for slot, is_ebb in blocks:
        if is_ebb and size.chunk_can_contain_ebb:
            epoch = slot // n
            keyed.append(((epoch * n, 0), chunk_slot_for_boundary_block(ci, epoch)))
        else:
            keyed.append(((slot, 1), chunk_slot_for_regular_block(ci, slot)))
    by_key = [cs for _, cs in sorted(keyed, key=lambda kv: kv[0])]
    assert sorted(cs for _, cs in keyed) == by_key


@pytest.mark.property
@PROPERTY
@given(CHUNK_SIZES, CHUNK_NOS)
def test_relative_slots_enumerate_the_chunk(size: ChunkSize, chunk: int) -> None:
    ci = single_chunk_info(size)
    rel: RelativeSlot | NoMoreRelativeSlots = first_block_or_ebb(ci, chunk)
    seen = []
    while isinstance(rel, RelativeSlot):
        seen.append(rel.index)
        chunk_slot_for_relative_slot(chunk, rel)
        rel = next_relative_slot(rel)
    assert seen == list(range(max_relative_index(size) + 1))
    assert max_relative_slot(ci, chunk).index == seen[-1]
    assert relative_slot_is_ebb(first_block_or_ebb(ci, chunk)) == size.chunk_can_contain_ebb
    with pytest.raises(NotWithinBounds):
        unsafe_next_relative_slot(max_relative_slot(ci, chunk))
    with pytest.raises(NotWithinBounds):
        mk_relative_slot(ci, chunk, max_relative_index(size) + 1)


def test_assertions_and_chunk_numbers() -> None:
    ci = single_chunk_info(ChunkSize(False, 10))
    with pytest.raises(ChunkCannotContainEBBs):
        chunk_slot_for_boundary_block(ci, 3)
    with pytest.raises(NotSameChunk):
        compare_relative_slot(mk_relative_slot(ci, 0, 1), mk_relative_slot(ci, 1, 1))
    assert compare_relative_slot(mk_relative_slot(ci, 2, 1), mk_relative_slot(ci, 2, 3)) == -1
    assert mk_relative_slot(ci, 0, 1) != mk_relative_slot(ci, 1, 1)
    assert FIRST_CHUNK_NO == 0 and prev_chunk_no(0) is None and prev_chunk_no(5) == 4
    assert next_chunk_no(5) == 6
