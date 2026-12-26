"""``Fragment.Diff`` (m7.6.2) against its Haskell definitions and documented contracts.

Haskell has no test module for ``Ouroboros.Consensus.Fragment.Diff``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Fragment/Diff.hs);
it is exercised through ``Test.Ouroboros.Storage.ChainDB.Paths`` (ported in
``test_paths.py``) and the ChainDB state machine (whose traces plan module
0.10b exports). These properties check each function against its Haddock
contract, stated over the network ``AnchoredFragment`` operations that m7.7.1
verified against ``Test.Ouroboros.Network.AnchoredFragment``:

* ``diff``: the rollback is the length of the current chain after the most
  recent intersection and the suffix is the candidate after it; applying it
  gives a chain with the candidate's head and the current chain's anchor;
* ``rollbackExceedsSuffix``: true iff applying the diff shortens the chain
  (weight = length while the Peras weight snapshot is empty);
* ``apply``, ``append``, ``truncate``, ``takeWhileOldest``, ``map``, ``mapM``
  and ``extend``: their definitions, and ``error`` on a violated
  precondition.

Fork generation reuses the storage ``TestBlock`` port (:mod:`vibe.cardano.testing.chain_db_test_block`).
"""

from __future__ import annotations

import asyncio

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, Anchor, AnchoredFragment
from vibe.cardano.network.block import HeaderFields, Point, block_point
from vibe.cardano.storage.chain_db import chain_diff as Diff
from vibe.cardano.storage.chain_db.chain_diff import ChainDiff
from vibe.cardano.testing.chain_db_test_block import (
    TestHeader,
    header_prev_info,
)

from .testblock_gen import (
    CURRENT_CHAIN_BODY,
    FORK_BODY,
    gen_chain_helper,
    gen_successor,
)

pytestmark = pytest.mark.property

PROPS = settings(
    max_examples=300,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)


def _fields(h) -> HeaderFields:
    return h.get_header_fields()


@st.composite
def forks(draw):
    """A current chain and a candidate that share a trunk, each anchored anywhere on it.

    The trunk grows from genesis; the candidate leaves it at a random point
    and adds its own blocks; each fragment then keeps only some of its newest
    blocks (``anchorNewest``), so the two may or may not intersect.
    """
    n = draw(st.integers(0, 30))
    trunk = gen_chain_helper(draw, st.just(CURRENT_CHAIN_BODY), n, None)
    p = draw(st.integers(0, n))
    base = trunk.take_oldest(p)
    head = base.head()
    prev = header_prev_info(head) if isinstance(head, TestHeader) else None
    fork = gen_chain_helper(draw, FORK_BODY, draw(st.integers(0, 30)), prev)
    cand_full = base.join(fork)
    assert cand_full is not None
    cur = trunk.anchor_newest(draw(st.integers(0, trunk.length())))
    cand = cand_full.anchor_newest(draw(st.integers(0, cand_full.length())))
    return cur, cand


@PROPS
@given(forks())
def test_diff_is_taken_at_the_most_recent_intersection(fork):
    """``diff`` (Diff.hs:108-129) over ``AF.intersect``, and ``apply`` (Diff.hs:135-151) of it."""
    cur, cand = fork
    ip = cur.intersection_point(cand)
    if ip is None:
        with pytest.raises(ValueError, match="candidate fragment doesn't intersect"):
            Diff.diff(cur, cand)
        return
    d = Diff.diff(cur, cand)
    after_cur = cur.split_after_point(ip)
    after_cand = cand.split_after_point(ip)
    assert after_cur is not None and after_cand is not None
    assert d.get_rollback == after_cur[1].length()
    assert d.get_suffix == after_cand[1]
    assert Diff.get_anchor_point(d) == ip
    assert Diff.get_tip(d) == cand.head_point()
    # The oldest suffix block is not on the current chain: the intersection is the most recent.
    if not d.get_suffix.null():
        assert not cur.point_on_fragment(block_point(d.get_suffix.last()))
    new = Diff.apply(cur, d)
    assert new is not None
    assert new.anchor == cur.anchor
    assert new.head_point() == cand.head_point()
    k = d.get_suffix.length()
    assert new.length() == cur.length() - d.get_rollback + k
    assert new.to_oldest_first()[new.length() - k :] == d.get_suffix.to_oldest_first()


@PROPS
@given(forks())
def test_rollback_exceeds_suffix_iff_the_chain_gets_shorter(fork):
    """``rollbackExceedsSuffix`` (Diff.hs:74-98): "applying will result in a chain with less weight"."""
    cur, cand = fork
    assume(cur.intersection_point(cand) is not None)
    d = Diff.diff(cur, cand)
    new = Diff.apply(cur, d)
    assert Diff.rollback_exceeds_suffix(cur, d) == (new.length() < cur.length())
    assert Diff.rollback_exceeds_suffix(cur, d) == (
        cur.anchor_newest(d.get_rollback).length() > d.get_suffix.length()
    )


@PROPS
@given(forks(), st.integers(0, 40))
def test_apply_rolls_back_then_joins(fork, extra):
    """``apply`` is ``AF.join (AF.dropNewest n cur) suffix``: ``None`` when the anchor does not fit."""
    cur, cand = fork
    d = ChainDiff(extra, cand)
    want = cur.drop_newest(extra).join(cand)
    got = Diff.apply(cur, d)
    assert got == want
    if got is not None:
        assert got.anchor == cur.anchor


def test_apply_converts_the_rollback_with_from_integral():
    """A rollback of 2^63 or more is a negative ``Int`` in ``dropNewest``: nothing is dropped."""
    a = AnchoredFragment(ANCHOR_GENESIS, [])
    d = ChainDiff((1 << 64) - 1, AnchoredFragment(ANCHOR_GENESIS, []))
    assert Diff.apply(a, d) == a


def test_rollback_is_a_word64():
    with pytest.raises(ValueError):
        ChainDiff(-1, AnchoredFragment(ANCHOR_GENESIS, []))
    with pytest.raises(ValueError):
        ChainDiff(1 << 64, AnchoredFragment(ANCHOR_GENESIS, []))


@st.composite
def diffs(draw):
    """A ``ChainDiff`` of ``HeaderFields`` over a generated chain, with a random rollback."""
    cur, cand = draw(forks())
    return ChainDiff(draw(st.integers(0, 50)), cand.map_anchored_fragment(_fields)), cand


@PROPS
@given(diffs(), st.data())
def test_truncate(dc, data):
    """``truncate`` (Diff.hs:163-180): roll the suffix back to a point within its bounds."""
    d, _cand = dc
    s = d.get_suffix
    pts = [s.anchor_point(), *(block_point(b) for b in s.to_oldest_first())]
    pt = data.draw(st.sampled_from(pts))
    t = Diff.truncate(pt, d)
    assert t == ChainDiff(d.get_rollback, s.rollback(pt))
    assert Diff.get_tip(t) == pt
    bogus = Point(slot=10**9, hash=b"\xff" * 32)
    with pytest.raises(ValueError, match="rollback point not on the candidate suffix"):
        Diff.truncate(bogus, d)


@PROPS
@given(diffs(), st.integers(0, 40))
def test_take_while_oldest(dc, max_slot):
    """``takeWhileOldest`` (Diff.hs:182-192): the rollback is kept, the suffix filtered oldest first."""
    d, _cand = dc
    t = Diff.take_while_oldest(lambda b: b.slot <= max_slot, d)
    want = []
    for b in d.get_suffix.to_oldest_first():
        if b.slot > max_slot:
            break
        want.append(b)
    assert t == ChainDiff(d.get_rollback, AnchoredFragment(d.get_suffix.anchor, want))


@PROPS
@given(diffs())
def test_map_and_map_m(dc):
    """``map`` and ``mapM`` (Diff.hs:194-218): same rollback, same anchor, elements mapped."""
    d, cand = dc
    hdr_diff = ChainDiff(d.get_rollback, cand)
    assert Diff.map(_fields, hdr_diff) == d

    async def f(h):
        await asyncio.sleep(0)
        return _fields(h)

    assert asyncio.run(Diff.map_m(f, hdr_diff)) == d


@PROPS
@given(forks(), st.data())
def test_append_and_extend(fork, data):
    """``append`` (Diff.hs:157-161) is ``suffix :> b``; ``extend`` (Diff.hs:104-106) rolls back nothing."""
    cur, _cand = fork
    e = Diff.extend(cur)
    assert e == ChainDiff(0, cur)
    head = cur.head()
    if isinstance(head, TestHeader):
        nxt = gen_successor(data.draw, header_prev_info(head), FORK_BODY).header
        a = Diff.append(e, nxt)
        assert a == ChainDiff(0, cur.add_block(nxt))
        assert Diff.get_tip(a) == block_point(nxt)
        # ChainSel's extension of the current chain: ``Diff.extend`` of a
        # fragment anchored at its head (ChainSel.hs:740-753), then appended.
        tip_diff = Diff.append(Diff.extend(AnchoredFragment(cur.head_anchor(), [])), nxt)
        assert Diff.apply(cur, tip_diff) == cur.add_block(nxt)
        assert Diff.apply(cur, a) is None  # its suffix is anchored at cur's anchor, not its head


def test_get_tip_and_anchor_of_an_empty_suffix():
    """``getTip`` of an empty suffix is its anchor point (``AF.headPoint``)."""
    anchor = Anchor(slot=5, hash=b"\x01" * 32, block_no=3)
    d = ChainDiff(2, AnchoredFragment(anchor, []))
    assert Diff.get_tip(d) == Diff.get_anchor_point(d) == Point(slot=5, hash=b"\x01" * 32)


def test_diffs_are_unhashable_like_fragments():
    d = Diff.extend(AnchoredFragment(ANCHOR_GENESIS, []))
    with pytest.raises(TypeError):
        hash(d)
