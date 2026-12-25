"""ChainDB ``Paths`` (m7.6.2) against Haskell's test property and reference model.

* ``test_prop_is_reachable`` ports all of
  ``Test.Ouroboros.Storage.ChainDB.Paths``
  (vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/Paths.hs):
  ``prop_isReachable`` (:42-45) with the ``ReachableSetup`` generator
  (``generateChain``, ``generateFork``, ``generateDisconnectedHeaders``,
  ``chainDiffForkTip`` and the ``Arbitrary`` instance, :151-290). The
  generator builds the expected ``ChainDiff`` itself (the fork it grew), so
  the oracle is independent of ``isReachable``. Shrinking is Hypothesis's.
* ``maximal_candidates``, ``extend_with_successors``,
  ``compute_reverse_path`` and ``compute_path`` are checked against the
  ChainDB reference model, ``Test.Ouroboros.Storage.ChainDB.Model``
  (``chains`` with its "Always Extend" rule, ``successors`` and
  ``getFragmentBetween``), and against the documented contract of each
  ``Path`` constructor (Paths.hs:220-255).
* The REV CDB-08 scenario: B2 and B3 arrive before B1; the candidate built
  when B1 arrives is B1, B2, B3, on the current chain's tip and on a fork,
  at any depth, through the Haskell-format VolatileDB (m7.2.5) as well.

Haskell has no other Paths tests; the iterator tests that use
``computePath`` through ``newIterator`` belong to plan module 6.5.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from hypothesis import HealthCheck, assume, given, settings
from hypothesis import strategies as st

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import (
    GENESIS_HASH,
    ORIGIN,
    BlockHash,
    HeaderFields,
    Origin,
    Point,
    block_point,
)
from vibe.cardano.storage.chain_db import paths
from vibe.cardano.storage.chain_db.chain_diff import (
    ChainDiff,
    apply,
    extend,
    get_tip,
    rollback_exceeds_suffix,
)
from vibe.cardano.storage.chain_db.paths import (
    CompletelyInVolatileDB,
    NotInVolatileDB,
    PartiallyInVolatileDB,
    ReversePathSnoc,
    StoppedAt,
    StoppedAtGenesis,
    compute_path,
    compute_reverse_path,
    extend_with_successors,
    header_fields_from_block_info,
    is_reachable,
    maximal_candidates,
)
from vibe.cardano.storage.immutable_db.api import (
    StreamFromExclusive,
    StreamFromInclusive,
    StreamToInclusive,
)
from vibe.cardano.testing.chain_db_test_block import (
    TestBody,
    TestHeader,
    first_block,
    header_prev_info,
    header_to_is_ebb,
    headers_to_block_info,
    mk_next_block_,
)

from .testblock_gen import (
    CURRENT_CHAIN_BODY,
    FORK_BODY,
    block_trees,
    gen_chain_helper,
    model_chains_from,
    model_get_fragment_between,
)

pytestmark = pytest.mark.property

ROOT = Path(__file__).resolve().parents[5]

PROPS = settings(
    max_examples=300,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)


def _fields(h: TestHeader) -> HeaderFields:
    return h.get_header_fields()


def _lookups(hdrs):
    """``(succsOf, lookupBlockInfo)`` over a dict of block infos, as the VolatileDB gives them."""
    info = headers_to_block_info(hdrs)
    succs: dict = {}
    for bi in info.values():
        succs.setdefault(bi.prev_hash, set()).add(bi.hash)

    def succs_of(ch):
        return frozenset(succs.get(ch, ()))

    return succs_of, info.get


# ---------------------------------------------------------------------------
# prop_isReachable (Paths.hs:42-290)
# ---------------------------------------------------------------------------


def _generate_chain(draw, size: int):
    """``generateChain`` (Paths.hs:153-164): the chain and the header at its anchor."""
    take_newest = draw(st.integers(0, size))
    full = gen_chain_helper(draw, st.just(CURRENT_CHAIN_BODY), size, None)
    head = full.drop_newest(take_newest).head()
    mb_anchor_hdr = head if isinstance(head, TestHeader) else None
    return full.anchor_newest(take_newest), mb_anchor_hdr


def _generate_fork(draw, size: int, chain, mb_anchor_hdr):
    """``generateFork`` (Paths.hs:166-203): roll back 0 or more headers, add 0 or more."""
    rollback = draw(st.integers(0, chain.length()))
    head = chain.drop_newest(rollback).head()
    mb_prev = head if isinstance(head, TestHeader) else mb_anchor_hdr
    prev_info = None if mb_prev is None else header_prev_info(mb_prev)
    to_add = draw(st.integers(0, size))
    suffix = gen_chain_helper(draw, FORK_BODY, to_add, prev_info)
    diff = ChainDiff(rollback, suffix.map_anchored_fragment(_fields))
    return diff, suffix.to_oldest_first()


def _chain_diff_fork_tip(diff) -> RealPoint | None:
    """``chainDiffForkTip`` (Paths.hs:226-233)."""
    tip = get_tip(diff)
    return None if isinstance(tip, Origin) else RealPoint(slot=tip.slot, hash=tip.hash)


def _such_that_map(draw, gen, f, tries: int = 20):
    """QuickCheck's ``suchThatMap``: regenerate until ``f`` gives a value."""
    for _ in range(tries):
        out = f(gen())
        if out is not None:
            return out
    assume(False)
    raise AssertionError("unreachable")


@st.composite
def reachable_setups(draw):
    """``Arbitrary (ReachableSetup TestBlock)`` (Paths.hs:258-290)."""
    size = draw(st.integers(0, 50))  # QuickCheck's ``sized``
    chain, mb_anchor_hdr = _generate_chain(draw, size)

    def gen():
        return _generate_fork(draw, size, chain, mb_anchor_hdr)

    if draw(st.sampled_from(["connected"] * 3 + ["disconnected"])) == "connected":
        # generateConnectedFork
        def with_tip(r):
            tip = _chain_diff_fork_tip(r[0])
            return None if tip is None else (tip, r[0], r[1])

        fork_tip, fork, hdrs_on_fork = _such_that_map(draw, gen, with_tip)
        fork_info = headers_to_block_info(hdrs_on_fork)
    else:
        # generateDisconnectedFork via generateDisconnectedHeaders and dropConnectingBlock
        def drop_connecting_block(r):
            diff, hdrs = r
            last = diff.get_suffix.last()
            if not isinstance(last, HeaderFields):
                return None
            connecting = block_point(last)
            rest = [h for h in hdrs if block_point(h) != connecting]
            return rest or None

        disconnected = _such_that_map(draw, gen, drop_connecting_block)
        h = draw(st.sampled_from(disconnected))
        fork_tip, fork = RealPoint(slot=h.slot, hash=h.hash), None
        fork_info = headers_to_block_info(disconnected)
    block_info = {
        **fork_info,
        **headers_to_block_info([mb_anchor_hdr] if mb_anchor_hdr else []),
        **headers_to_block_info(chain.to_oldest_first()),
    }
    return chain, fork_tip, fork, block_info


@PROPS
@given(reachable_setups())
def test_prop_is_reachable(setup):
    """``prop_isReachable`` (Paths.hs:42-45): ``isReachable`` finds exactly the generated fork."""
    chain, fork_tip, fork, block_info = setup
    got = is_reachable(block_info.get, chain, fork_tip, header_to_is_ebb=header_to_is_ebb)
    assert got == fork


# ---------------------------------------------------------------------------
# maximalCandidates and extendWithSuccessors against Model.chains
# ---------------------------------------------------------------------------


@PROPS
@given(block_trees())
def test_maximal_candidates_from_genesis_are_the_model_chains(tree):
    """From genesis, the candidates are ``Model.chains`` (Model.hs:970-994), in its order."""
    hdrs, _removed = tree
    succs_of, _ = _lookups(hdrs)
    want = [tuple(b.hash for b in c) for c in model_chains_from(hdrs, GENESIS_HASH) if c]
    assert maximal_candidates(succs_of, None, ORIGIN) == want


@PROPS
@given(block_trees(), st.data())
def test_maximal_candidates_from_a_block(tree, data):
    """From a VolatileDB block B: the model's maximal chains after B, none a prefix of another."""
    hdrs, _removed = tree
    assume(hdrs)
    b = data.draw(st.sampled_from(hdrs))
    succs_of, _ = _lookups(hdrs)
    got = maximal_candidates(succs_of, None, Point(b.slot, b.hash))
    want = [tuple(x.hash for x in c) for c in model_chains_from(hdrs, BlockHash(b.hash)) if c]
    assert got == want
    for i, c in enumerate(got):
        assert all(c != d[: len(c)] for j, d in enumerate(got) if j != i)
        # The first hash is a successor of B, and every next one a successor of the previous.
        prev = BlockHash(b.hash)
        for h in c:
            assert h in succs_of(prev)
            prev = BlockHash(h)
        assert not succs_of(prev)


@PROPS
@given(block_trees(), st.integers(0, 12))
def test_maximal_candidates_size_limit(tree, limit):
    """``trimToSizeLimit`` then ``NE.nonEmpty`` (Paths.hs:85-98): duplicates are kept."""
    hdrs, _removed = tree
    succs_of, _ = _lookups(hdrs)
    full = maximal_candidates(succs_of, None, ORIGIN)
    got = maximal_candidates(succs_of, limit, ORIGIN)
    assert got == ([c[:limit] for c in full] if limit else [])


def test_maximal_candidates_word64_limit():
    """``fromIntegral`` wraps a Word64 limit of 2^63 or more to a negative ``Int``."""
    hdrs = [first_block(0, TestBody(1)).header]
    succs_of, _ = _lookups(hdrs)
    assert maximal_candidates(succs_of, (1 << 63) - 1, ORIGIN) == [(hdrs[0].hash,)]
    assert maximal_candidates(succs_of, 1 << 63, ORIGIN) == []
    with pytest.raises(ValueError):
        maximal_candidates(succs_of, 1 << 64, ORIGIN)
    with pytest.raises(ValueError):
        maximal_candidates(succs_of, -1, ORIGIN)


@PROPS
@given(block_trees(), st.data())
def test_extend_with_successors(tree, data):
    """Every maximal extension of the diff's tip, never the diff itself unless there is none."""
    hdrs, _removed = tree
    assume(hdrs)
    b = data.draw(st.sampled_from(hdrs))
    succs_of, lookup = _lookups(hdrs)
    rollback = data.draw(st.integers(0, 5))
    base = model_get_fragment_between({h.hash: h for h in hdrs}, ANCHOR_GENESIS, BlockHash(b.hash))
    if base is None:
        # B does not reach genesis: start the suffix at B's own anchor instead.
        base = AnchoredFragment(anchor_from_block(b), [])
    diff = ChainDiff(rollback, base.map_anchored_fragment(_fields))
    got = extend_with_successors(succs_of, lookup, diff)
    chains = [c for c in model_chains_from(hdrs, BlockHash(b.hash)) if c]
    if not chains:
        assert got == [diff]
        return
    old = diff.get_suffix.to_oldest_first()
    assert got == [
        ChainDiff(rollback, AnchoredFragment(base.anchor, [*old, *map(_fields, c)]))
        for c in chains
    ]
    assert diff not in got
    assert all(diff.get_suffix.is_prefix_of(d.get_suffix) for d in got)


def test_extend_with_successors_missing_info_is_an_invariant_error():
    """A successor without block info: Haskell ``error "successor must in the VolatileDB"``."""
    b0 = first_block(0, TestBody(1)).header
    b1 = mk_next_block_(_fields(b0), b0.chain_length, 1, TestBody(1)).header
    succs_of, _ = _lookups([b0, b1])
    lookup = headers_to_block_info([b0]).get
    with pytest.raises(RuntimeError, match="successor must in the VolatileDB"):
        extend_with_successors(
            succs_of, lookup, extend(AnchoredFragment(ANCHOR_GENESIS, [_fields(b0)]))
        )


# ---------------------------------------------------------------------------
# computeReversePath and computePath against Model.getFragmentBetween
# ---------------------------------------------------------------------------


def _walk(rp):
    """The fields of a reverse path, newest first, and its terminal constructor."""
    out = []
    while isinstance(rp, ReversePathSnoc):
        out.append((rp.fields, rp.is_ebb))
        rp = rp.prefix
    return out, rp


@PROPS
@given(block_trees())
def test_compute_reverse_path_against_the_model(tree):
    """The reverse path is the model's fragment back to genesis or out of the VolatileDB.

    ``StoppedAt``'s block number is the oldest block's minus one, or the same
    number when the oldest block is an EBB (Paths.hs:285-300, 344-362).
    """
    hdrs, removed = tree
    bs = {h.hash: h for h in hdrs}
    lookup = headers_to_block_info(hdrs).get
    for gone in removed:
        if gone.hash not in bs:
            assert compute_reverse_path(lookup, gone.hash) is None
    for h in hdrs:
        entries, end = _walk(compute_reverse_path(lookup, h.hash))
        assert entries[0][0] == _fields(h)
        oldest_fields, oldest_is_ebb = entries[-1]
        oldest = bs[oldest_fields.hash]
        assert [e for e in entries] == [(_fields(x), x.is_ebb) for x in _newest_first(bs, h)]
        if isinstance(end, StoppedAtGenesis):
            frag = model_get_fragment_between(bs, ANCHOR_GENESIS, BlockHash(h.hash))
            assert frag is not None
            assert [_fields(x) for x in frag.to_newest_first()] == [e[0] for e in entries]
            assert oldest.prev_hash == GENESIS_HASH
        else:
            assert isinstance(end, StoppedAt)
            assert oldest.prev_hash == BlockHash(end.hash) and end.hash not in bs
            assert end.block_no == oldest.block_no - (0 if oldest_is_ebb else 1)
            anchor = Anchor(slot=0, hash=end.hash, block_no=end.block_no)
            frag = model_get_fragment_between(bs, anchor, BlockHash(h.hash))
            assert frag is not None and frag.length() == len(entries)


def _newest_first(bs, h):
    out = []
    while True:
        out.append(h)
        p = h.prev_hash
        if not isinstance(p, BlockHash) or p.hash not in bs:
            return out
        h = bs[p.hash]


def test_compute_reverse_path_is_lazy():
    """Only the blocks a walk reaches are looked up (the spine is lazy, Paths.hs:304-307)."""
    b0 = first_block(0, TestBody(1)).header
    chain = [b0]
    for i in range(1, 50):
        prev = chain[-1]
        chain.append(mk_next_block_(_fields(prev), prev.chain_length, i, TestBody(1)).header)
    info = headers_to_block_info(chain)
    seen = []

    def lookup(h):
        seen.append(h)
        return info.get(h)

    rp = compute_reverse_path(lookup, chain[-1].hash)
    assert seen == [chain[-1].hash]
    assert rp.prefix.prefix.fields == _fields(chain[-3])
    assert seen == [chain[-1].hash, chain[-2].hash, chain[-3].hash]
    _ = rp.prefix  # forced once, not again
    assert len(seen) == 3


def _model_path(bs, removed_ok, from_, to):
    """The ``Path`` the ``Path`` documentation (Paths.hs:220-255) prescribes, via the model."""
    end = to.point
    if end.hash not in bs:
        return NotInVolatileDB(end)
    chain = list(reversed(_newest_first(bs, bs[end.hash])))  # oldest first, ends at ``end``
    pts = [RealPoint(slot=x.slot, hash=x.hash) for x in chain]
    oldest = chain[0]
    reaches_genesis = oldest.prev_hash == GENESIS_HASH
    if isinstance(from_, StreamFromExclusive) and isinstance(from_.point, Origin):
        if reaches_genesis:
            return CompletelyInVolatileDB(tuple(pts))
        return PartiallyInVolatileDB(oldest.prev_hash.hash, tuple(pts))
    if isinstance(from_, StreamFromExclusive):
        # The model's getFragmentBetween matches the anchor by hash only, as computePath does.
        anchor = Anchor(slot=from_.point.slot, hash=from_.point.hash, block_no=0)
        frag = model_get_fragment_between(bs, anchor, BlockHash(end.hash))
        if frag is not None:
            return CompletelyInVolatileDB(
                tuple(RealPoint(slot=x.slot, hash=x.hash) for x in frag.to_oldest_first())
            )
    else:
        if from_.point in pts:
            return CompletelyInVolatileDB(tuple(pts[pts.index(from_.point) :]))
    if reaches_genesis:
        return None  # not streaming from genesis, so the range is invalid
    return PartiallyInVolatileDB(oldest.prev_hash.hash, tuple(pts))


@PROPS
@given(block_trees(), st.data())
def test_compute_path_against_the_model(tree, data):
    hdrs, removed = tree
    assume(hdrs)
    bs = {h.hash: h for h in hdrs}
    lookup = headers_to_block_info(hdrs).get
    every = hdrs + removed
    end = data.draw(st.sampled_from(every))
    kind = data.draw(st.sampled_from(["genesis", "exclusive", "inclusive"]))
    if kind == "genesis":
        from_ = StreamFromExclusive(ORIGIN)
    else:
        start = data.draw(st.sampled_from(every))
        slot = start.slot + data.draw(st.sampled_from([0, 0, 0, 1]))  # sometimes a wrong slot
        if kind == "exclusive":
            from_ = StreamFromExclusive(Point(slot, start.hash))
        else:
            from_ = StreamFromInclusive(RealPoint(slot=slot, hash=start.hash))
    to = StreamToInclusive(RealPoint(slot=end.slot, hash=end.hash))
    got = compute_path(lookup, from_, to)
    assert got == _model_path(bs, removed, from_, to)
    # Invariant: the blocks of the points fit onto each other.
    if isinstance(got, (CompletelyInVolatileDB, PartiallyInVolatileDB)):
        for older, newer in zip(got.points, got.points[1:], strict=False):
            assert bs[newer.hash].prev_hash == BlockHash(older.hash)
        if got.points:
            assert got.points[-1] == to.point
        if isinstance(got, PartiallyInVolatileDB) and got.points:
            assert bs[got.points[0].hash].prev_hash == BlockHash(got.predecessor)


def test_compute_path_cases():
    """The cases of ``computePath`` (Paths.hs:182-218), one by one, on G <- b0 <- b1 <- b2."""
    b0 = first_block(0, TestBody(1)).header
    b1 = mk_next_block_(_fields(b0), 1, 1, TestBody(1)).header
    b2 = mk_next_block_(_fields(b1), 2, 2, TestBody(1)).header
    rp = [RealPoint(slot=b.slot, hash=b.hash) for b in (b0, b1, b2)]
    full = headers_to_block_info([b0, b1, b2]).get
    partial = headers_to_block_info([b1, b2]).get
    to = StreamToInclusive(rp[2])
    excl = StreamFromExclusive
    assert compute_path(full, excl(ORIGIN), to) == CompletelyInVolatileDB(tuple(rp))
    assert compute_path(full, excl(Point(0, b0.hash)), to) == CompletelyInVolatileDB(tuple(rp[1:]))
    assert compute_path(full, excl(Point(9, b0.hash)), to) == CompletelyInVolatileDB(tuple(rp[1:]))
    assert compute_path(full, excl(Point(2, b2.hash)), to) == CompletelyInVolatileDB(())
    assert compute_path(full, StreamFromInclusive(rp[1]), to) == CompletelyInVolatileDB(
        tuple(rp[1:])
    )
    # Walk reaches genesis without meeting the lower bound: invalid range.
    assert compute_path(full, excl(Point(5, b"\x01" * 32)), to) is None
    assert compute_path(full, StreamFromInclusive(RealPoint(9, b1.hash)), to) is None
    # Walk leaves the VolatileDB.
    assert compute_path(partial, excl(ORIGIN), to) == PartiallyInVolatileDB(b0.hash, tuple(rp[1:]))
    assert compute_path(partial, excl(Point(0, b0.hash)), to) == CompletelyInVolatileDB(
        tuple(rp[1:])
    )
    assert compute_path(partial, excl(Point(7, b"\x02" * 32)), to) == PartiallyInVolatileDB(
        b0.hash, tuple(rp[1:])
    )
    assert compute_path(partial, StreamFromInclusive(rp[0]), to) == PartiallyInVolatileDB(
        b0.hash, tuple(rp[1:])
    )
    # End not in the VolatileDB.
    assert compute_path(partial, excl(ORIGIN), StreamToInclusive(rp[0])) == NotInVolatileDB(rp[0])


# ---------------------------------------------------------------------------
# isReachable: EBB ordering and the CDB-08 scenario
# ---------------------------------------------------------------------------


def _line(n: int, body: int, prev: TestHeader | None = None, slot0: int = 0) -> list[TestHeader]:
    """``n`` regular headers after ``prev`` (or genesis), one slot apart."""
    out = []
    for i in range(n):
        if prev is None:
            h = first_block(slot0, TestBody(body)).header
        else:
            h = mk_next_block_(
                _fields(prev), prev.chain_length, prev.slot + 1, TestBody(body)
            ).header
        out.append(h)
        prev = h
    return out


def _rp(h: TestHeader) -> RealPoint:
    return RealPoint(slot=h.slot, hash=h.hash)


def _hf(hdrs) -> list[HeaderFields]:
    return [_fields(h) for h in hdrs]


def test_cdb08_successors_that_arrived_first_join_the_tip_candidate():
    """REV CDB-08 on the tip: chain A0; B2 and B3 arrive, then B1; the candidate is B1-B3."""
    (a0,) = _line(1, 0)
    b1, b2, b3 = _line(3, 1, a0)
    cur = AnchoredFragment(ANCHOR_GENESIS, [a0])
    vol = [a0, b2, b3]
    succs_of, lookup = _lookups(vol)
    # B2 and B3 do not connect yet (their predecessor B1 is missing).
    for b in (b2, b3):
        assert is_reachable(lookup, cur, _rp(b), header_to_is_ebb=header_to_is_ebb) is None
    vol.append(b1)
    succs_of, lookup = _lookups(vol)
    # ChainSel's "fits onto the current chain" branch (ChainSel.hs:740-753):
    # prepend B1 to each of its maximal candidates.
    suffixes = maximal_candidates(succs_of, None, Point(b1.slot, b1.hash))
    assert suffixes == [(b2.hash, b3.hash)]
    # The reachability branch gives the same candidate (ChainSel.hs:756-769).
    d = is_reachable(lookup, cur, _rp(b1), header_to_is_ebb=header_to_is_ebb)
    assert d == ChainDiff(0, AnchoredFragment(anchor_from_block(a0), _hf([b1])))
    [cand] = extend_with_successors(succs_of, lookup, d)
    assert cand == ChainDiff(0, AnchoredFragment(anchor_from_block(a0), _hf([b1, b2, b3])))
    assert not rollback_exceeds_suffix(cur, cand)
    assert apply(cur.map_anchored_fragment(_fields), cand).to_oldest_first() == _hf(
        [a0, b1, b2, b3]
    )


@pytest.mark.parametrize(("fork_at", "cur_len", "gap"), [(1, 3, 2), (0, 4, 5), (10, 110, 2300)])
def test_cdb08_fork_from_the_true_intersection_with_a_deep_gap(fork_at, cur_len, gap):
    """REV CDB-08 on a fork, any depth: B2..Bn arrive before B1; the candidate holds B1..Bn.

    The diff is anchored at the true intersection (the fork point), however
    far back, and the gap is filled at any depth (here past k = 2160).
    """
    a = _line(cur_len, 0)
    base = a[fork_at - 1] if fork_at else None
    bs = _line(gap + 1, 1, base, slot0=0)
    cur = AnchoredFragment(ANCHOR_GENESIS, a)
    vol = a + bs[1:]
    assert (
        is_reachable(
            headers_to_block_info(vol).get, cur, _rp(bs[-1]), header_to_is_ebb=header_to_is_ebb
        )
        is None
    )
    vol.append(bs[0])
    succs_of, lookup = _lookups(vol)
    d = is_reachable(lookup, cur, _rp(bs[0]), header_to_is_ebb=header_to_is_ebb)
    anchor = anchor_from_block(base) if base is not None else ANCHOR_GENESIS
    assert d == ChainDiff(cur_len - fork_at, AnchoredFragment(anchor, _hf([bs[0]])))
    [cand] = extend_with_successors(succs_of, lookup, d)
    assert cand == ChainDiff(cur_len - fork_at, AnchoredFragment(anchor, _hf(bs)))
    assert rollback_exceeds_suffix(cur, cand) == (cur_len - fork_at > len(bs))
    new = apply(cur.map_anchored_fragment(_fields), cand)
    assert new.to_oldest_first() == _hf(a[:fork_at] + bs)


def test_cdb08_through_the_haskell_format_volatile_db():
    """The CDB-08 scenario with the m7.2.5 VolatileDB's own lookups (snapshot callables)."""
    from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
    from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db
    from vibe.cardano.testing.fakes.fs import SimHasFS

    from ..volatile_db.synthetic_block import synthetic_block

    db = open_db(
        VolatileDbArgs(check_integrity=bool, codec=CardanoVolatileCodec(), has_fs=SimHasFS())
    )
    try:
        a0 = synthetic_block(1, 0, None)
        a1 = synthetic_block(2, 1, a0.header.hash)
        b1 = synthetic_block(2, 1, a0.header.hash, salt=b"fork")
        b2 = synthetic_block(3, 2, b1.header.hash, salt=b"fork")
        b3 = synthetic_block(4, 3, b2.header.hash, salt=b"fork")
        for blk in (a0, a1, b2, b3):
            db.put_block(blk)
        info = db.get_block_info()
        cur = AnchoredFragment(
            ANCHOR_GENESIS, [header_fields_from_block_info(info(b.header.hash)) for b in (a0, a1)]
        )

        def rp(b):
            i = info(b.header.hash)
            return RealPoint(slot=i.slot_no, hash=i.hash)

        assert is_reachable(info, cur, rp(b3), header_to_is_ebb=lambda h: False) is None
        db.put_block(b1)
        info, succs_of = db.get_block_info(), db.filter_by_predecessor()
        d = is_reachable(info, cur, rp(b1), header_to_is_ebb=lambda h: False)
        assert d is not None and d.get_rollback == 1
        [cand] = extend_with_successors(succs_of, info, d)
        want = [header_fields_from_block_info(info(b.header.hash)) for b in (b1, b2, b3)]
        assert cand.get_suffix.to_oldest_first() == want
        assert cand.get_suffix.anchor == anchor_from_block(cur.to_oldest_first()[0])
    finally:
        db.close_db()


def test_is_reachable_orders_an_ebb_after_the_regular_block_of_its_number():
    """``ebbAwareCompare`` (Paths.hs:475-482): G <- r0 <- ebb(bno 0) <- r1 vs a fork r1'."""
    from vibe.cardano.testing.chain_db_test_block import mk_next_ebb_

    r0 = first_block(0, TestBody(0)).header
    ebb = mk_next_ebb_(_fields(r0), 1, 1, 1, TestBody(0)).header
    assert ebb.block_no == r0.block_no == 0
    r1 = mk_next_block_(_fields(ebb), 2, 1, TestBody(0)).header
    fork = mk_next_block_(_fields(r0), 1, 1, TestBody(2)).header  # bno 1, off r0
    cur = AnchoredFragment(ANCHOR_GENESIS, [r0, ebb, r1])
    lookup = headers_to_block_info([r0, ebb, r1, fork]).get
    d = is_reachable(lookup, cur, _rp(fork), header_to_is_ebb=header_to_is_ebb)
    # Roll back r1 and the EBB (same block number as r0, ordered after it), keep r0.
    assert d == ChainDiff(2, AnchoredFragment(anchor_from_block(r0), _hf([fork])))
    # The tip itself: no rollback, empty suffix.
    assert is_reachable(lookup, cur, _rp(r1), header_to_is_ebb=header_to_is_ebb) == ChainDiff(
        0, AnchoredFragment(anchor_from_block(r1), [])
    )
    # Not in the VolatileDB at all.
    assert (
        is_reachable(lookup, cur, RealPoint(5, b"\x03" * 32), header_to_is_ebb=header_to_is_ebb)
        is None
    )


def test_is_reachable_genesis_rollback_counts_the_whole_chain():
    """``(_, StoppedAtGenesis)`` with a genesis-anchored chain rolls back all of it (Paths.hs:450-455)."""
    a = _line(4, 0)
    b = _line(2, 5)
    cur = AnchoredFragment(ANCHOR_GENESIS, a)
    lookup = headers_to_block_info(a + b).get
    d = is_reachable(lookup, cur, _rp(b[-1]), header_to_is_ebb=header_to_is_ebb)
    assert d == ChainDiff(4, AnchoredFragment(ANCHOR_GENESIS, _hf(b)))
    # A chain not anchored at genesis cannot connect a genesis-rooted fork.
    assert (
        is_reachable(lookup, cur.anchor_newest(2), _rp(b[-1]), header_to_is_ebb=header_to_is_ebb)
        is None
    )


def test_stopped_at_block_number_is_lazy_as_in_haskell():
    """``StoppedAt``'s ``BlockNo`` is lazy (no bang, no ``StrictData``; Paths.hs:300).

    A non-EBB with block number 0 whose predecessor is a missing ``BlockHash``
    makes ``prevBlockNo`` hit ``error "precondition violated"`` (Paths.hs:358-362),
    but only when the field is forced. ``computePath`` binds it as ``_bno``
    (Paths.hs:196) and never forces it; ``isReachable`` on an empty
    genesis-anchored chain compares ``Origin == NotOrigin bno`` (Paths.hs:428-433),
    which is ``False`` without forcing it. Comparing against a real block
    number forces it, in Haskell and here.
    """
    from vibe.cardano.storage.volatile_db.api import BlockInfo

    h = b"\x11" * 32
    missing = b"\x22" * 32
    info = {
        h: BlockInfo(
            hash=h,
            slot_no=5,
            block_no=0,
            prev_hash=BlockHash(missing),
            is_ebb=False,
            header_offset=0,
            header_size=0,
        )
    }
    pt = RealPoint(slot=5, hash=h)
    path = compute_reverse_path(info.get, h)
    assert isinstance(path, ReversePathSnoc)
    stopped = path.prefix
    assert isinstance(stopped, StoppedAt)
    assert stopped.hash == missing
    with pytest.raises(RuntimeError, match="precondition violated"):
        _ = stopped.block_no
    # ``computePath``: ``StoppedAt hash _bno`` with a genesis lower bound.
    assert compute_path(
        info.get, StreamFromExclusive(ORIGIN), StreamToInclusive(pt)
    ) == PartiallyInVolatileDB(missing, (pt,))
    # ``isReachable``: ``(AF.Empty anchor, StoppedAt hash bno)`` with a genesis anchor.
    empty = AnchoredFragment(ANCHOR_GENESIS, [])
    assert is_reachable(info.get, empty, pt, header_to_is_ebb=header_to_is_ebb) is None
    # A block-anchored empty chain compares ``NotOrigin x == NotOrigin bno``: forced.
    (a0,) = _line(1, 3)
    with pytest.raises(RuntimeError, match="precondition violated"):
        is_reachable(
            info.get,
            AnchoredFragment(anchor_from_block(a0), []),
            pt,
            header_to_is_ebb=header_to_is_ebb,
        )


# ---------------------------------------------------------------------------
# Citations
# ---------------------------------------------------------------------------

CITE = re.compile(
    r"Haskell: ``(?P<sym>[A-Za-z0-9_.']+)``[^(]*\((?P<path>vendor/\S+?\.hs):(?P<a>\d+)(?:-(?P<b>\d+))?\)"
)


def test_every_paths_symbol_cites_haskell_and_the_citations_resolve():
    """Each public symbol of ``paths`` cites its Haskell definition, at the right lines."""
    tree = ast.parse(Path(paths.__file__).read_text())
    docs = {"<module>": ast.get_docstring(tree) or ""}
    body = tree.body
    for i, node in enumerate(body):
        if isinstance(node, ast.TypeAlias):
            nxt = body[i + 1] if i + 1 < len(body) else None
            if isinstance(nxt, ast.Expr) and isinstance(nxt.value, ast.Constant):
                docs[node.name.id] = nxt.value.value
        elif isinstance(node, (ast.ClassDef, ast.FunctionDef)):
            docs[node.name] = ast.get_docstring(node) or ""
    problems, seen = [], 0
    for name in [*paths.__all__, "<module>"]:
        doc = " ".join(docs.get(name, "").split())
        cites = list(CITE.finditer(doc))
        if not cites:
            problems.append(f"{name}: no Haskell citation")
        for m in cites:
            lines = (ROOT / m["path"]).read_text().splitlines()
            a, b = int(m["a"]), int(m["b"] or m["a"])
            ident = m["sym"].split(".")[-1]
            window = "\n".join(lines[a - 1 : b])
            if not re.search(rf"(?<![A-Za-z0-9_']){re.escape(ident)}(?![A-Za-z0-9_'])", window):
                problems.append(f"{name}: {ident} not at {m['path']}:{a}-{b}")
            seen += 1
    assert not problems, "\n".join(problems)
    assert seen >= len(paths.__all__)
