"""AnchoredFragment (m7.7.1): Hypothesis ports of the Haskell property suite.

Ports ``Test.Ouroboros.Network.AnchoredFragment``
(vendor/ouroboros-network/ouroboros-network/api/tests/Test/Ouroboros/Network/AnchoredFragment.hs)
with its generators (``TestBlockAnchoredFragment``, ``TestAddBlock``,
``TestAnchoredFragmentAndPoint``, ``TestAnchoredFragmentAndSlot``,
``TestJoinableAnchoredFragments``, ``TestAnchoredFragmentFork``, lines
352-795) over a port of the mock ``ConcreteBlock`` (tests-lib
Ouroboros/Network/Mock/ConcreteBlock.hs: ``fixupBlock`` sets the previous hash
and block number from the anchor and hashes the header) and the slot-gap
distribution of ``genSlotGap`` (Mock/ChainGenerators.hs:153-169). Each
``prop_*`` keeps the Haskell property's name and invariants; the Haskell
reference implementations (``selectPointsSpec``, ``pointOnFragmentSpec``,
``filterWithStopSpec``) are ported next to them.

The tree under the fragment is exercised at leaf capacity 3 (many inner
nodes for short fragments) and at the production capacity, and every result
is checked for the AVL and measure invariants. The memory test measures the
per-block overhead.
"""

from __future__ import annotations

import hashlib
import math
import sys
from dataclasses import dataclass, field

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from vibe.cardano.network import anchored_fragment as afm
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
    AnchorGenesis,
    anchor_from_block,
    anchor_to_block_no,
    anchor_to_hash,
    anchor_to_point,
    anchor_to_slot_no,
)
from vibe.cardano.network.block import (
    ORIGIN,
    AddBlock,
    ChainHash,
    GenesisHash,
    HeaderFields,
    Origin,
    Point,
    RollBack,
    block_point,
    point_hash,
)

pytestmark = pytest.mark.property

# ---------------------------------------------------------------------------
# The mock block (Ouroboros.Network.Mock.ConcreteBlock)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TBlock:
    """``Block`` of ConcreteBlock.hs: header fields, previous hash and a body."""

    slot: int
    block_no: int
    prev_hash: ChainHash
    body: int
    hash: bytes = field(compare=True)

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)


def _hash_header(slot: int, block_no: int, prev: ChainHash, body: int) -> bytes:
    """``hashHeader`` (ConcreteBlock.hs:136-137): a hash of the header contents."""
    prev_bytes = b"G" if isinstance(prev, GenesisHash) else prev.hash
    data = b"%d|%d|%d|" % (slot, block_no, body) + prev_bytes
    return hashlib.blake2b(data, digest_size=32).digest()


def fixup_block(prev: AnchorGenesis | Anchor, slot: int, body: int) -> TBlock:
    """``fixupBlock`` (ConcreteBlock.hs:258-278)."""
    prev_hash = anchor_to_hash(prev)
    bn = anchor_to_block_no(prev)
    block_no = 0 if isinstance(bn, Origin) else bn + 1
    return TBlock(slot, block_no, prev_hash, body, _hash_header(slot, block_no, prev_hash, body))


def add_slot_gap(gap: int, ws) -> int:
    """``addSlotGap`` (ChainGenerators.hs:166-169)."""
    if isinstance(ws, Origin):
        return 0 if gap == 0 else gap - 1
    return ws + gap


def mk_fragment(anchor, slots_bodies) -> AnchoredFragment[TBlock]:
    """``mkAnchoredFragment`` (ConcreteBlock.hs:217-223)."""
    blocks = []
    prev = anchor
    for slot, body in slots_bodies:
        b = fixup_block(prev, slot, body)
        blocks.append(b)
        prev = anchor_from_block(b)
    return AnchoredFragment.from_oldest_first(anchor, blocks)


def block_prev_hash(b: TBlock) -> ChainHash:
    return b.prev_hash


def valid(c: AnchoredFragment[TBlock]) -> bool:
    """``valid`` (AnchoredFragment.hs:253-256) with ``isValidSuccessorOf'`` (:273-318)."""
    prev = c.anchor
    for b in c.to_oldest_first():
        if anchor_to_hash(prev) != b.prev_hash:
            return False
        s = anchor_to_slot_no(prev)
        if not isinstance(s, Origin) and s > b.slot:
            return False
        bn = anchor_to_block_no(prev)
        if not isinstance(bn, Origin) and b.block_no < bn:
            return False
        if b.block_no > (0 if isinstance(bn, Origin) else bn + 1):
            return False
        if b.hash != _hash_header(b.slot, b.block_no, b.prev_hash, b.body):
            return False
        prev = anchor_from_block(b)
    return True


def checked(c: AnchoredFragment[TBlock]) -> AnchoredFragment[TBlock]:
    c._check_invariants()
    return c


# ---------------------------------------------------------------------------
# Generators (ChainGenerators.hs and the test module's Arbitrary instances)
# ---------------------------------------------------------------------------

#: ``genSlotGap``: frequency [(25, 1), (5, 0), (5, 2), (1, 3)] (ChainGenerators.hs:153-161).
SLOT_GAP = st.sampled_from([1] * 25 + [0] * 5 + [2] * 5 + [3])
#: ``genNonNegative``: ``abs . getSmall`` at QuickCheck's default size bound of 100.
NON_NEGATIVE = st.integers(min_value=0, max_value=100)
BODY = st.integers(min_value=0, max_value=1 << 30)
# ``Arbitrary SlotNo``/``BlockNo`` are Word64; stay far enough below 2^64 - 1
# that 100 gaps of 3 cannot reach it (see test_lookup_at_max_slot for that edge).
ANCHOR = st.one_of(
    st.just(ANCHOR_GENESIS),
    st.builds(
        Anchor,
        slot=st.integers(0, (1 << 64) - 1000),
        hash=st.binary(min_size=32, max_size=32),
        block_no=st.integers(0, (1 << 64) - 1000),
    ),
)


@st.composite
def fragments(draw) -> AnchoredFragment[TBlock]:
    """``Arbitrary TestBlockAnchoredFragment`` (AnchoredFragment.hs:367-380)."""
    anchor = draw(ANCHOR)
    n = draw(NON_NEGATIVE)
    bodies = draw(st.lists(BODY, min_size=n, max_size=n))
    gaps = draw(st.lists(SLOT_GAP, min_size=n, max_size=n))
    s = anchor_to_slot_no(anchor)
    prev = 0 if isinstance(s, Origin) else s
    slots = []
    for g in gaps:
        prev += g
        slots.append(prev)
    return mk_fragment(anchor, list(zip(slots, bodies, strict=True)))


def gen_add_block(draw, c: AnchoredFragment[TBlock]) -> TBlock:
    """``genAddBlock`` (AnchoredFragment.hs:422-428)."""
    body = draw(BODY)
    slot = add_slot_gap(draw(SLOT_GAP), c.head_slot())
    return fixup_block(c.head_anchor(), slot, body)


def add_blocks(draw, n: int, c, forbidden: TBlock | None = None):
    """``genAddBlocks`` (AnchoredFragment.hs:756-771)."""
    for _ in range(n):
        b = gen_add_block(draw, c)
        if forbidden is not None:
            while b == forbidden:
                b = gen_add_block(draw, c)
            forbidden = None
        c = c.add_block(b)
    return c


@st.composite
def fragment_and_point(draw):
    """``Arbitrary TestAnchoredFragmentAndPoint`` (AnchoredFragment.hs:468-478)."""
    c = draw(fragments())
    choices = [0, 0] + ([1] * 7 if not c.null() else []) + [2]
    kind = draw(st.sampled_from(choices))
    if kind == 0:
        p = c.anchor_point()
    elif kind == 1:
        p = block_point(draw(st.sampled_from(c.to_newest_first())))
    else:
        p = draw(
            st.one_of(
                st.just(ORIGIN),
                st.builds(
                    Point,
                    slot=st.integers(0, (1 << 64) - 1),
                    hash=st.binary(min_size=32, max_size=32),
                ),
            )
        )
    return c, p


@st.composite
def fragment_and_slot(draw):
    """``Arbitrary TestAnchoredFragmentAndSlot`` (AnchoredFragment.hs:530-541)."""
    c = draw(fragments())
    a = anchor_to_slot_no(c.anchor)
    slot0 = 0 if isinstance(a, Origin) else a + 1
    h = c.head_slot()
    slot1 = 0 if isinstance(h, Origin) else h + 1
    kind = draw(st.sampled_from([0] * 18 + [1, 2]))
    if kind == 0:
        slot = draw(st.integers(min(slot0, slot1), max(slot0, slot1)))
    elif kind == 1:
        slot = draw(st.integers(0, slot0 - 1 if slot0 > 0 else 0))
    else:
        slot = draw(st.integers(slot1, slot1 + 20))
    return c, slot


@st.composite
def joinable_fragments(draw):
    """``Arbitrary TestJoinableAnchoredFragments`` (AnchoredFragment.hs:624-639)."""
    if draw(st.booleans()):
        c, p = draw(fragment_and_point())
        assume(c.point_on_fragment(p))  # validJoinable
        c1, c2 = c.split_after_point(p)
        return True, c1, c2
    c1 = draw(fragments())
    c2 = draw(fragments())
    assume(c1.head_point() != c2.anchor_point())  # validUnjoinable
    return False, c1, c2


@st.composite
def fragment_forks(draw):
    """``Arbitrary TestAnchoredFragmentFork`` (AnchoredFragment.hs:721-754)."""
    c = draw(fragments())
    kind = draw(st.sampled_from([0] * 10 + [1] * 9 + [2]))
    if kind == 0:
        l1, l2 = c, c
    elif kind == 1:
        k1 = draw(st.integers(0, c.length()))
        k2 = draw(st.integers(0, c.length()))
        l1, l2 = c.anchor_newest(k1), c.anchor_newest(k2)
    else:
        a = draw(ANCHOR.filter(lambda a: not c.within_fragment_bounds(anchor_to_point(a))))
        l1, l2 = c, add_blocks(draw, draw(NON_NEGATIVE), AnchoredFragment.empty(a))
    if draw(st.sampled_from([True] + [False] * 19)):
        c1, c2 = l1, l2
    else:
        c1 = add_blocks(draw, draw(NON_NEGATIVE), l1)
        ex1 = c1.to_oldest_first()[l1.length() :]
        c2 = add_blocks(draw, draw(NON_NEGATIVE), l2, ex1[0] if ex1 else None)
    return l1, l2, c1, c2


BLOCK_PREDICATES = st.functions(like=lambda b: True, returns=st.booleans(), pure=True)


@pytest.fixture(scope="module", autouse=True, params=[3, 64], ids=["chunk3", "chunk64"])
def leaf_capacity(request):
    """Run every property with tiny leaves (deep trees) and with production leaves."""
    saved = afm._CHUNK
    afm._CHUNK = request.param
    yield request.param
    afm._CHUNK = saved


PROPS = settings(
    max_examples=150,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)


# ---------------------------------------------------------------------------
# Haskell reference implementations
# ---------------------------------------------------------------------------


def select_points_spec(offsets, c) -> list:
    """``selectPointsSpec`` (AnchoredFragment.hs:405-413)."""
    ps = [block_point(b) for b in c.to_newest_first()] + [c.anchor_point()]
    return [ps[o] for o in offsets if o < len(ps)]


def select_offsets_model(offsets, c) -> list:
    """``selectOffsets`` (AnchoredSeq.hs:670-688) over a list, for any offsets."""
    blocks = c.to_oldest_first()
    out, prev = [], 0
    for off in offsets:
        rel, prev = off - prev, off
        i = len(blocks) - rel
        if i < 0:
            break
        blocks = blocks[: max(i, 0)]
        out.append(block_point(blocks[-1]) if blocks else c.anchor_point())
    return out


def point_on_fragment_spec(p, c) -> bool:
    """``pointOnFragmentSpec`` (AnchoredFragment.hs:440-447)."""
    return any(block_point(b) == p for b in c.to_newest_first())


def filter_with_stop_spec(p, stop, c) -> list:
    """``filterWithStopSpec`` (AnchoredSeq.hs:797-832)."""
    out, cur, rest = [], AnchoredFragment.empty(c.anchor), c
    while not rest.null():
        b = rest.last()
        tail = rest.split_at(1)[1]
        if stop(b):
            joined = cur.join(rest)
            assert joined is not None
            out.append(joined)
            return [f for f in out if not f.null()]
        if p(b):
            cur = cur.add_block(b)
        else:
            if not cur.null():
                out.append(cur)
            cur = AnchoredFragment.empty(tail.anchor)
        rest = tail
    if not cur.null():
        out.append(cur)
    return out


# ---------------------------------------------------------------------------
# Properties (AnchoredFragment.hs:102-349, 801-876)
# ---------------------------------------------------------------------------


def test_prop_length_empty():
    assert AnchoredFragment.empty(ANCHOR_GENESIS).length() == 0


@PROPS
@given(fragments())
def test_prop_generator_is_valid(c):
    """``prop_arbitrary_TestBlockAnchoredFragment``: the generator gives valid chains."""
    assert valid(checked(c))


@PROPS
@given(fragments())
def test_prop_drop_newest_empty(c):
    assert checked(c.drop_newest(c.length())) == AnchoredFragment.empty(c.anchor)


@PROPS
@given(fragments())
def test_prop_from_to_newest_and_oldest_first(c):
    assert AnchoredFragment.from_newest_first(c.anchor, c.to_newest_first()) == c
    assert AnchoredFragment.from_oldest_first(c.anchor, c.to_oldest_first()) == c


@PROPS
@given(fragments())
def test_prop_to_list_head_and_last(c):
    newest, oldest = c.to_newest_first(), c.to_oldest_first()
    assert c.head() == (newest[0] if newest else c.anchor)
    assert c.last() == (oldest[0] if oldest else c.anchor)


@PROPS
@given(fragments())
def test_prop_split_at(c):
    blocks = c.to_oldest_first()
    for n in range(len(blocks) + 1):
        before, after = c.split_at(n)
        checked(before), checked(after)
        assert before.to_oldest_first() == blocks[:n]
        assert after.to_oldest_first() == blocks[n:]
        assert before.anchor_point() == c.anchor_point()
        assert before.head_point() == after.anchor_point()
        assert after.head_point() == c.head_point()
        assert before.join(after) == c


@PROPS
@given(fragments())
def test_prop_drop_newest_and_take_oldest(c):
    newest, oldest = c.to_newest_first(), c.to_oldest_first()
    for n in range(len(newest) + 1):
        assert checked(c.drop_newest(n)) == AnchoredFragment.from_newest_first(
            c.anchor, newest[n:]
        )
        assert checked(c.take_oldest(n)) == AnchoredFragment.from_oldest_first(
            c.anchor, oldest[:n]
        )


@PROPS
@given(BLOCK_PREDICATES, fragments())
def test_prop_drop_while_newest_and_take_while_oldest(p, c):
    newest = c.to_newest_first()
    k = next((i for i, b in enumerate(newest) if not p(b)), len(newest))
    assert checked(c.drop_while_newest(p)) == AnchoredFragment.from_newest_first(
        c.anchor, newest[k:]
    )
    oldest = c.to_oldest_first()
    k = next((i for i, b in enumerate(oldest) if not p(b)), len(oldest))
    assert checked(c.take_while_oldest(p)) == AnchoredFragment.from_oldest_first(
        c.anchor, oldest[:k]
    )


@PROPS
@given(st.data())
def test_prop_add_block(data):
    c = data.draw(fragments())
    b = gen_add_block(data.draw, c)
    c2 = checked(c.add_block(b))
    assert c2.head_point() == block_point(b)
    assert valid(c2)
    assert c2.rollback(c.head_point()) == c
    assert c2.drop_newest(1) == c
    assert c2.length() == c.length() + 1


@PROPS
@given(fragment_and_point())
def test_prop_rollback(cp):
    c, p = cp
    r = c.rollback(p)
    if r is None:
        assert not c.within_fragment_bounds(p)
    else:
        checked(r)
        assert r.is_prefix_of(c)
        assert r.head_point() == p


@PROPS
@given(fragments())
def test_prop_rollback_head(c):
    assert c.rollback(c.head_point()) == c


@PROPS
@given(fragment_and_point())
def test_prop_successor_block(cp):
    c, p = cp
    assume(c.within_fragment_bounds(p))
    b = c.successor_block(p)
    if b is None:
        assert c.head_point() == p
    else:
        assert c.within_fragment_bounds(block_point(b))
        assert block_prev_hash(b) == point_hash(p)


@PROPS
@given(fragment_and_point())
def test_prop_point_on_fragment(cp):
    c, p = cp
    assert c.point_on_fragment(p) == point_on_fragment_spec(p, c)


#: The offsets of ``prop_selectPoints`` (AnchoredFragment.hs:233).
FIB_OFFSETS = [0, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610, 987, 1597, 2584]


@PROPS
@given(fragments())
def test_prop_select_points(c):
    assert c.select_points(FIB_OFFSETS) == select_points_spec(FIB_OFFSETS, c)
    assert c.select_points([]) == select_points_spec([], c)
    assert c.select_points([1, 1]) == select_points_spec([1, 1], c)


@PROPS
@given(fragments(), st.lists(st.integers(-5, 120), max_size=12))
def test_select_points_is_select_offsets_for_any_offsets(c, offsets):
    """Non-monotone offsets follow ``selectOffsets``, not ``selectPointsSpec``."""
    assert c.select_points(offsets) == select_offsets_model(offsets, c)


@PROPS
@given(fragment_and_point())
def test_prop_split_after_point(cp):
    c, pt = cp
    r = c.split_after_point(pt)
    if r is None:
        assert not c.within_fragment_bounds(pt)
        return
    p, s = r
    checked(p), checked(s)
    assert c.within_fragment_bounds(pt)
    assert p.anchor_point() == c.anchor_point()
    assert p.head_point() == pt
    assert s.anchor_point() == pt
    assert s.head_point() == c.head_point()
    assert p.join(s) == c


@PROPS
@given(fragment_and_point())
def test_prop_split_before_point(cp):
    c, pt = cp
    r = c.split_before_point(pt)
    if r is None:
        assert not c.point_on_fragment(pt)
        return
    p, s = r
    checked(p), checked(s)
    assert c.point_on_fragment(pt)
    assert block_point(s.last()) == pt
    assert p.join(s) == c


@PROPS
@given(fragment_and_slot())
def test_prop_split_at_slot(cs):
    c, slot = cs
    p, s = c.split_at_slot(slot)
    checked(p), checked(s)
    assert p.anchor_point() == c.anchor_point()
    assert p.head_point() == s.anchor_point()
    assert s.head_point() == c.head_point()
    assert p.join(s) == c
    assert p.to_oldest_first() == [b for b in c.to_oldest_first() if b.slot < slot]
    assert s.to_oldest_first() == [b for b in c.to_oldest_first() if slot <= b.slot]


@PROPS
@given(st.data())
def test_prop_slice_range(data):
    """``prop_sliceRange`` with ``TestChainAndRange`` (two points of one chain, in order)."""
    c = data.draw(fragments().filter(lambda f: not f.null()))
    pts = [block_point(b) for b in c.to_oldest_first()]
    i = data.draw(st.integers(0, len(pts) - 1))
    j = data.draw(st.integers(i, len(pts) - 1))
    p1, p2 = pts[i], pts[j]
    if data.draw(st.booleans()):  # occasionally a point off the chain
        p2 = Point(p2.slot, bytes(32))
    sl = c.slice_range(p1, p2)
    if sl is not None:
        checked(sl)
        assert valid(sl) and not sl.null()
        assert sl.head_point() == p2 and sl.last_point() == p1
    else:
        assert not c.point_on_fragment(p1) or not c.point_on_fragment(p2)


@PROPS
@given(joinable_fragments())
def test_prop_join(t):
    joinable, c1, c2 = t
    joined = c1.join(c2)
    if joined is not None:
        checked(joined)
        assert joinable
        assert c1.head_point() == c2.anchor_point()
        assert joined.to_newest_first() == c2.to_newest_first() + c1.to_newest_first()
    else:
        assert not joinable
        assert c1.head_point() != c2.anchor_point()


def _points_list(c) -> list:
    return [c.anchor_point()] + [block_point(b) for b in c.to_oldest_first()]


@PROPS
@given(fragment_forks())
def test_prop_intersect(fork):
    orig_p1, orig_p2, c1, c2 = fork
    r = c1.intersect(c2)
    if r is None:
        assert not set(_points_list(c1)) & set(_points_list(c2))
        return
    p1, p2, s1, s2 = r
    for f in r:
        checked(f)
    assert p1 == orig_p1
    assert p2 == orig_p2
    assert p1.join(s1) == c1
    assert p2.join(s2) == c2
    assert p1.head_point() == p2.head_point()
    assert p1.anchor_point() == c1.anchor_point()
    assert p2.anchor_point() == c2.anchor_point()
    assert s1.anchor_point() == p1.head_point()
    assert s2.anchor_point() == p2.head_point()
    assert c1.intersection_point(c2) == s1.anchor_point()


@PROPS
@given(fragment_forks())
def test_prop_intersect_bounds(fork):
    _, _, c1, c2 = fork
    intersects = c1.intersect(c2) is not None or c2.intersect(c1) is not None
    assert intersects == (
        c2.within_fragment_bounds(c1.anchor_point())
        or c1.within_fragment_bounds(c2.anchor_point())
    )


@PROPS
@given(st.integers(0, 150), fragments())
def test_prop_anchor_newest(n, c):
    c2 = checked(c.anchor_newest(n))
    assert c2.length() == min(c.length(), n)
    assert [block_point(b) for b in c2.to_newest_first()] + [c2.anchor_point()] == (
        [block_point(b) for b in c.to_newest_first()] + [c.anchor_point()]
    )[: n + 1]


@PROPS
@given(BLOCK_PREDICATES, fragments())
def test_prop_filter(p, c):
    frags = c.filter(p)
    for f in frags:
        checked(f)
    assert [block_point(b) for b in c.to_oldest_first() if p(b)] == [
        block_point(b) for f in frags for b in f.to_oldest_first()
    ]
    assert all(not f.null() for f in frags)
    assert all(a.join(b) is None for a, b in zip(frags, frags[1:], strict=False))


@PROPS
@given(BLOCK_PREDICATES, fragments())
def test_prop_filter_with_stop_always_and_never_stop(p, c):
    assert c.filter_with_stop(p, lambda _b: True) == ([] if c.null() else [c])
    assert c.filter_with_stop(p, lambda _b: False) == c.filter(p)


@PROPS
@given(BLOCK_PREDICATES, BLOCK_PREDICATES, fragments())
def test_prop_filter_with_stop(p, stop, c):
    """``prop_filterWithStop`` (AnchoredFragment.hs:832-861)."""
    result = c.filter_with_stop(p, stop)
    if c.null():
        assert result == []
        return
    blocks = c.to_oldest_first()
    k = next((i for i, b in enumerate(blocks) if stop(b)), len(blocks))
    before, stopped = blocks[:k], blocks[k:]
    expected = AnchoredFragment.from_oldest_first(c.anchor, before).filter(p)
    if stopped:
        anchor2 = c.anchor if not before else anchor_from_block(before[-1])
        stopped_frag = AnchoredFragment.from_oldest_first(anchor2, stopped)
        joined = expected[-1].join(stopped_frag) if expected else None
        expected = expected[:-1] + [joined] if joined is not None else expected + [stopped_frag]
    assert result == expected


@PROPS
@given(BLOCK_PREDICATES, BLOCK_PREDICATES, fragments())
def test_prop_filter_with_stop_vs_spec(p, stop, c):
    assert c.filter_with_stop(p, stop) == filter_with_stop_spec(p, stop, c)


@PROPS
@given(fragments())
def test_prop_filter_with_stop_filter(c):
    def p(b):
        return b.slot > 5

    def stop(b):
        return b.slot > 10

    assert c.filter_with_stop(p, stop) == c.filter(p)


# ---------------------------------------------------------------------------
# Further checks of the port (not in the Haskell suite)
# ---------------------------------------------------------------------------


@PROPS
@given(
    fragments(), st.lists(st.tuples(st.sampled_from("arsjn"), st.integers(0, 120)), max_size=25)
)
def test_operation_sequences_keep_invariants(c, ops):
    """Random op sequences on a fragment and on a list model stay equal and balanced."""
    model = c.to_oldest_first()
    anchor = c.anchor
    for op, n in ops:
        if op == "a":
            b = fixup_block(c.head_anchor(), add_slot_gap(n % 3, c.head_slot()), n)
            c, model = c.add_block(b), model + [b]
        elif op == "r":
            k = min(n, len(model))
            c, model = c.drop_newest(k), model[: len(model) - k]
        elif op == "s":
            k = min(n, len(model))
            c = c.anchor_newest(len(model) - k)
            if k:
                anchor = anchor_from_block(model[k - 1])
            model = model[k:]
        elif op == "j":
            before, after = c.split_at(n)
            c = before.join(after)
        else:
            c = AnchoredFragment.from_oldest_first(c.anchor, c.to_oldest_first())
        checked(c)
        assert c.anchor == anchor
        assert c.to_oldest_first() == model
        if c._root is not None:
            # The AVL height bound h < 1.4405 log2(n + 2) over the blocks (leaves
            # can be partial, so this bounds the tree more loosely than its leaves).
            assert c._root.height <= 1.4405 * math.log2(c.length() + 2)


def test_apply_chain_updates():
    """``applyChainUpdate(s)`` (AnchoredFragment.hs:468-480)."""
    c = mk_fragment(ANCHOR_GENESIS, [(1, 1), (2, 2), (3, 3)])
    b1, b2, _ = c.to_oldest_first()
    b4 = fixup_block(anchor_from_block(b2), 4, 4)
    up = c.apply_chain_updates([RollBack(block_point(b2)), AddBlock(b4)])
    assert up == AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [b1, b2, b4])
    assert c.apply_chain_updates([]) == c
    assert c.apply_chain_update(RollBack(Point(99, bytes(32)))) is None
    assert c.apply_chain_updates([RollBack(Point(99, bytes(32))), AddBlock(b4)]) is None


def test_fragment_is_immutable_and_unhashable():
    c = mk_fragment(ANCHOR_GENESIS, [(1, 1)])
    with pytest.raises(AttributeError):
        c._root = None  # type: ignore[misc]
    with pytest.raises(TypeError):
        hash(c)


def test_rollback_to_genesis_and_anchor():
    c = mk_fragment(ANCHOR_GENESIS, [(0, 1), (1, 2)])
    assert c.rollback(ORIGIN) == AnchoredFragment.empty(ANCHOR_GENESIS)
    anchored = c.anchor_newest(1)
    assert anchored.rollback(ORIGIN) is None
    assert anchored.rollback(anchored.anchor_point()) == AnchoredFragment.empty(anchored.anchor)


def test_lookup_at_max_slot_follows_the_finger_tree_search():
    """A block at slot ``2^64 - 1`` is invisible to ``lookupByMeasure``, as in Haskell.

    ``lookupByMeasureFT`` searches with ``measureMax ml >= k && measureMin mr >
    k`` (AnchoredSeq.hs:401-402); with ``k = At maxBound`` the right-hand
    condition is false even on ``mempty`` (``measureMin mempty = maxBound``),
    so ``FT.search`` reports no position and ``pointOnFragment`` is ``False``,
    while ``rollback`` (via ``splitAfterMeasure``) still finds the block.
    """
    top = (1 << 64) - 1
    anchor = Anchor(slot=top - 1, hash=bytes(32), block_no=5)
    c = mk_fragment(anchor, [(top, 1)])
    p = block_point(c.head())
    assert not c.point_on_fragment(p)
    assert not c.within_fragment_bounds(p)
    assert c.rollback(p) == c
    assert c.split_after_point(p) is not None


def test_anchor_newest_word64_wraparound():
    """``anchorNewest`` converts its ``Word64`` with ``fromIntegral`` (AnchoredSeq.hs:518-520)."""
    c = mk_fragment(ANCHOR_GENESIS, [(i, i) for i in range(10)])
    assert c.anchor_newest((1 << 64) - 1).null()  # -1 as Int: drop len + 1
    assert c.anchor_newest(1 << 63) == c  # len - minBound overflows to a negative
    with pytest.raises(ValueError):
        c.anchor_newest(-1)


def test_ebb_slots_share_a_measure():
    """Two blocks in one slot (an EBB and its successor): point queries pick by hash."""
    c = mk_fragment(ANCHOR_GENESIS, [(0, 1), (0, 2), (1, 3)])
    b0, b1, _ = c.to_oldest_first()
    assert c.point_on_fragment(block_point(b0)) and c.point_on_fragment(block_point(b1))
    assert c.rollback(block_point(b0)).length() == 1
    assert c.rollback(block_point(b1)).length() == 2
    assert c.split_before_point(block_point(b1))[0].length() == 1
    assert c.successor_block(block_point(b0)) == b1


def test_header_with_time_is_a_fragment_element():
    """Chain-sync candidates are ``AnchoredFragment (HeaderWithTime blk)``.

    Haskell: ``instance HasHeader (HeaderWithTime blk)`` (consensus
    HeaderValidation.hs:627-638) delegates to the wrapped header.
    """
    from fractions import Fraction

    from vibe.cardano.consensus.blockchain_time import RelativeTime
    from vibe.cardano.consensus.header_validation import HeaderWithTime

    blocks = mk_fragment(ANCHOR_GENESIS, [(0, 1), (2, 2), (5, 3)]).to_oldest_first()
    hwts = [HeaderWithTime(b, RelativeTime(Fraction(b.slot))) for b in blocks]
    c = AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, hwts)
    assert [h.get_header_fields() for h in hwts] == [b.get_header_fields() for b in blocks]
    assert c.head_point() == block_point(blocks[-1])
    assert c.rollback(block_point(blocks[1])).to_oldest_first() == hwts[:2]


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------

K = 2160


def _blocks(n: int) -> list[TBlock]:
    out, prev = [], ANCHOR_GENESIS
    for i in range(n):
        b = fixup_block(prev, 10_000_000 + 2 * i, i)
        out.append(b)
        prev = anchor_from_block(b)
    return out


def _tree_objects(c: AnchoredFragment) -> dict[int, object]:
    """Every object the fragment's tree owns, by id; the blocks are excluded.

    That is the fragment itself, each ``_Node``, each ``_Leaf`` with its
    ``items`` tuple and ``slots`` array, and the non-cached ints held in the
    cached measures. Shared subtrees and ints are counted once.
    """
    owned: dict[int, object] = {id(c): c}
    stack = [c._root] if c._root is not None else []
    while stack:
        t = stack.pop()
        if id(t) in owned:
            continue
        owned[id(t)] = t
        for v in (t.size, t.lo, t.hi):
            if not -5 <= v <= 256:  # CPython caches small ints
                owned.setdefault(id(v), v)
        if t.height == 0:
            owned[id(t.items)] = t.items
            owned[id(t.slots)] = t.slots
        else:
            stack.extend((t.left, t.right))
    return owned


def _retained_bytes(c: AnchoredFragment, shared_with: AnchoredFragment | None = None) -> int:
    """``sys.getsizeof`` total of the tree, minus what ``shared_with`` already owns.

    Deterministic, unlike a ``tracemalloc`` diff, which also sees allocations
    by other threads of the test process (pytest-xdist workers).
    """
    owned = _tree_objects(c)
    if shared_with is not None:
        for k in _tree_objects(shared_with):
            owned.pop(k, None)
    return sum(sys.getsizeof(o) for o in owned.values())


@pytest.mark.parametrize("how", ["from_oldest_first", "add_block", "anchor_newest", "fork_switch"])
def test_per_block_overhead_is_small(how, leaf_capacity):
    """A k = 2160 fragment costs at most 24 bytes a block beyond the blocks themselves.

    16 bytes are the tuple slot and the unboxed slot number; the rest is leaf
    and inner-node overhead amortised over ``_CHUNK`` blocks. (A plain list
    of the blocks alone costs 8 bytes a block.) ``anchor_newest`` is the
    ChainDB steady state: add a block, then trim back to k. ``fork_switch``
    switches to a fork on every block: roll back one block, ``join`` a
    two-block suffix, trim back to k.
    """
    if leaf_capacity != 64:
        pytest.skip("measured at the production leaf capacity only")
    blocks = _blocks(K + 500)
    if how == "from_oldest_first":
        c = AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, blocks[:K])
    elif how == "add_block":
        c = AnchoredFragment.empty(ANCHOR_GENESIS)
        for b in blocks[:K]:
            c = c.add_block(b)
    elif how == "anchor_newest":
        c = AnchoredFragment.empty(ANCHOR_GENESIS).add_block(blocks[0])
        for b in blocks[1:]:
            c = c.add_block(b).anchor_newest(K)
    else:
        c = AnchoredFragment.empty(ANCHOR_GENESIS).add_block(blocks[0])
        for b in blocks[1:]:
            base = c.drop_newest(1)
            suffix = AnchoredFragment.from_oldest_first(base.head_anchor(), [c.head(), b])
            joined = base.join(suffix)
            assert joined is not None
            c = joined.anchor_newest(K)
    assert c.length() == K
    per_block = _retained_bytes(c) / K
    print(f"\n{how}: {per_block:.1f} bytes/block over {K} blocks")
    assert per_block <= 24


def test_rollback_and_extend_share_structure(leaf_capacity):
    """Rolling back one block and adding one allocates O(log n) nodes, not O(n)."""
    if leaf_capacity != 64:
        pytest.skip("measured at the production leaf capacity only")
    blocks = _blocks(K + 1)
    c = AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, blocks[:K])
    c2 = c.drop_newest(1).add_block(blocks[K - 1])
    assert c2 == c
    size = _retained_bytes(c2, shared_with=c)
    print(f"\nrollback+extend: {size} bytes")
    assert size < 4096  # one leaf copy (two arrays and a tuple) plus a path of nodes
