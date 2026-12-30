"""The Limit on Eagerness in vibe's ChainSel (M7.6.10, Genesis mode).

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel`` (``CS`` below),
``.Impl.Types`` (``T``), ``.Impl.Background`` (``BG``), ``.Impl`` (``Impl``),
``.Impl.Args`` (``Args``) and ``.API`` (``API``), ouroboros-consensus 5.5.0.0
(88ae3dbc), under
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/.

These are **hand-traced** tests: every expectation is transcribed from the
Haskell lines cited next to it, not recorded from a Haskell run. Haskell's own
answers for the same operations (``set_loe``, ``trigger_reprocess``,
``restart`` over the frozen forks) come from the M7.0.16 oracle image; their
consumer is ``tests/conformance/differential/chainsel/test_chainsel_loe_differential.py``,
skipped until those vectors exist.

The ChainDB is the one ``test_chain_sel.py`` builds: vibe's real ImmutableDB,
VolatileDB, V2 LedgerDB and followers over the storage ``TestBlock``, with
``k = 2``. The longest chain wins (the TestBlock's ``SelectView`` is the block
number first).

The property test at the end checks :func:`trim_to_loe` against a port of
the Haskell ChainDB **model**'s ``trimToLoE``
(ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/Model.hs:599-640),
the specification the q-s-m holds the real ChainDB to: "the longest prefix
that is valid according to the LoE".
"""

from __future__ import annotations

import asyncio
import dataclasses
import random
import threading
from fractions import Fraction
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import block_real_point
from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.header_validation import HeaderWithTime
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import ORIGIN, Point
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainSelStarvationEndedAt,
    ChainSelStarvationOngoing,
    initial_with_fingerprint,
)
from vibe.cardano.storage.chain_db import background as bg
from vibe.cardano.storage.chain_db import chain_diff as Diff
from vibe.cardano.storage.chain_db.api import (
    LOE_DISABLED,
    LoE,
    LoEDisabled,
    LoEEnabled,
    no_punishment,
    trigger_chain_selection,
)
from vibe.cardano.storage.chain_db.args import ChainDbSpecificArgs, default_specific_args
from vibe.cardano.storage.chain_db.chain_sel import (
    add_block_async,
    chain_sel_sync,
    initial_chain_selection,
    sanitize_loe_frag,
    trigger_chain_selection_async,
    trim_to_loe,
)
from vibe.cardano.storage.chain_db.chain_sel_types import (
    AddBlockTraceEvent,
    AddedReprocessLoEBlocksToQueue,
    AddedToCurrentChain,
    ChainSelAddBlock,
    ChainSelectionLoEDebug,
    ChainSelReprocessLoEBlocks,
    ChainSelStarvationEvent,
    FallingEdgeWith,
    PoppedReprocessLoEBlocksFromQueue,
    RisingEdge,
    StoreButDontChange,
    SwitchedToAFork,
    TryAddToCurrentChain,
    Var,
    close_chain_sel_queue,
    get_chain_sel_message,
    member_chain_sel_queue,
    processed_chain_sel_message,
)
from vibe.cardano.storage.chain_db.types import ChainDbEnv
from vibe.cardano.testing.chain_db_test_block import TestBlock, first_block, mk_next_block
from vibe.core.resource_registry import with_registry

from .test_chain_sel import ChainDb, fork, pt, run
from .test_impl import Fs, env_of, mk_args, open_internal, run_runner, wait_until

K = 2


def linear(
    n: int, f: int = 0, *, start: TestBlock | None = None, slot0: int = 0
) -> list[TestBlock]:
    """``n`` blocks of fork ``f`` one slot apart, from genesis or after ``start``."""
    out: list[TestBlock] = []
    prev = start
    slot = slot0
    for _ in range(n):
        b = first_block(slot, fork(f)) if prev is None else mk_next_block(prev, slot, fork(f))
        out.append(b)
        prev = b
        slot += 1
    return out


def frag(blocks: list[TestBlock], anchor: TestBlock | None = None) -> AnchoredFragment[Any]:
    """The headers of ``blocks``, anchored at ``anchor`` (genesis if ``None``)."""
    a = ANCHOR_GENESIS if anchor is None else anchor_from_block(anchor.header)
    return AnchoredFragment.from_oldest_first(a, [b.header for b in blocks])


def hashes(f: AnchoredFragment[Any]) -> list[bytes]:
    return [h.get_header_fields().hash for h in f.to_oldest_first()]


class LoEVar:
    """``varLoEFragment`` with ``cdbsLoE = readTVarIO`` of it (as the q-s-m's ``varLoEFragment``,
    StateMachine.hs:441, :529-534).
    """

    def __init__(self, loe: LoE[Any] = LOE_DISABLED) -> None:
        self.value: LoE[Any] = loe
        self.reads = 0

    def __call__(self) -> LoE[Any]:
        self.reads += 1
        return self.value


def with_loe(db: ChainDb, loe: LoE[Any]) -> LoEVar:
    var = LoEVar(loe)
    db.cdb.cdb_loe = var
    return var


async def _reprocess(cdb: ChainDbEnv[Any, Any], trace: list[Any]) -> None:
    """``triggerChainSelection`` with one ``addBlockRunner`` round (API.hs:631-633, BG:682-720)."""
    promise = await trigger_chain_selection_async(cdb)
    msg = get_chain_sel_message(
        trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
    )
    assert isinstance(msg, ChainSelReprocessLoEBlocks)
    await chain_sel_sync(cdb, msg)
    processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
    await promise.wait_chain_selection_promise()


def reprocess(db: ChainDb) -> None:
    run(_reprocess(db.cdb, db.trace))


def selected(db: ChainDb) -> list[TestBlock]:
    return db.chain()


# ---------------------------------------------------------------------------
# The LoE type and the default (API.hs:1141-1152, Args.hs:91-93/:136)
# ---------------------------------------------------------------------------


def test_loe_is_maybe_and_disabled_by_default() -> None:
    """``data LoE a = LoEDisabled | LoEEnabled !a`` (API.hs:1141-1147); ``cdbsLoE = pure LoEDisabled`` (Args.hs:136)."""
    assert LoEDisabled() == LOE_DISABLED
    assert LoEEnabled(3) == LoEEnabled(3) and LoEEnabled(3) != LoEEnabled(4)
    assert LoEEnabled(None) != LOE_DISABLED
    assert default_specific_args().loe() == LOE_DISABLED
    assert ChainDbSpecificArgs().loe() is LOE_DISABLED
    db = ChainDb()
    assert db.cdb.cdb_loe() == LOE_DISABLED


# ---------------------------------------------------------------------------
# sanitizeLoEFrag (CS:795-806)
# ---------------------------------------------------------------------------


def test_sanitize_keeps_the_suffix_after_the_immutable_tip() -> None:
    """``AF.splitAfterPoint loeFrag0 (AF.anchorPoint curChain)``: ``Just (_, frag) -> frag`` (CS:798-799)."""
    a = linear(4)
    cur = frag(a[2:], anchor=a[1])  # the immutable tip is a1
    got = sanitize_loe_frag(cur, frag(a))  # the LoE fragment from genesis
    assert got.anchor_point() == pt(a[1])
    assert hashes(got) == hashes(frag(a[2:], anchor=a[1]))
    # Anchored at the immutable tip itself: the whole fragment.
    same = frag(a[2:3], anchor=a[1])
    assert sanitize_loe_frag(cur, same) == same


def test_sanitize_is_the_immutable_tip_when_the_fragment_misses_it() -> None:
    """``Nothing -> AF.Empty (AF.castAnchor (AF.anchor curChain))`` (CS:800-806).

    PreSyncing's ``Empty AnchorGenesis`` (NG:271-272) contains the immutable
    tip only while it is Origin; after that it sanitises to the empty
    fragment at the immutable tip, and so does a fragment on another fork.
    """
    a = linear(3)
    at_genesis = AnchoredFragment.empty(ANCHOR_GENESIS)
    cur0 = frag(a)  # immutable tip = genesis
    assert sanitize_loe_frag(cur0, at_genesis) == at_genesis
    cur = frag(a[1:], anchor=a[0])  # immutable tip = a0
    got = sanitize_loe_frag(cur, at_genesis)
    assert got.null() and got.anchor == cur.anchor
    other = linear(3, f=1)
    got2 = sanitize_loe_frag(cur, frag(other))
    assert got2.null() and got2.anchor_point() == pt(a[0])
    # A fragment that stops before the immutable tip misses it too.
    got3 = sanitize_loe_frag(frag(a[2:], anchor=a[1]), frag(a[:1]))
    assert got3.null() and got3.anchor_point() == pt(a[1])


# ---------------------------------------------------------------------------
# trimToLoE (CS:808-850)
# ---------------------------------------------------------------------------


def test_trim_disabled_is_the_identity() -> None:
    """``trimToLoE LoEDisabled diff = diff`` (CS:833)."""
    a = linear(5)
    d = Diff.extend(frag(a))
    assert trim_to_loe(K, AnchoredFragment.empty(ANCHOR_GENESIS), LOE_DISABLED, d) is d


def test_trim_keeps_k_blocks_past_the_loe_tip() -> None:
    """``AF.null loeSuffix``: ``candPrefix`` joined with ``AF.takeOldest k candSuffix`` (CS:845-848)."""
    a = linear(6)
    cur = AnchoredFragment.empty(ANCHOR_GENESIS)
    d = Diff.extend(frag(a))
    # LoE tip at genesis: at most k = 2 blocks.
    t = trim_to_loe(K, cur, LoEEnabled(AnchoredFragment.empty(ANCHOR_GENESIS)), d)
    assert t.get_rollback == 0 and hashes(t.get_suffix) == hashes(frag(a[:2]))
    # LoE tip at a1: the prefix to a1 and 2 more.
    t = trim_to_loe(K, cur, LoEEnabled(frag(a[:2])), d)
    assert hashes(t.get_suffix) == hashes(frag(a[:4]))
    # The candidate is the whole LoE plus k: unchanged.
    t = trim_to_loe(K, cur, LoEEnabled(frag(a[:4])), d)
    assert hashes(t.get_suffix) == hashes(frag(a))


def test_trim_cuts_a_fork_before_the_loe_tip_to_the_shared_prefix() -> None:
    """``otherwise -> candPrefix``: a candidate that forks off before the LoE tip (CS:849)."""
    a = linear(4)
    b = linear(3, f=1, start=a[0], slot0=1)  # forks off after a0
    cur = frag(a[:2])
    d = Diff.diff(cur, frag([a[0], *b]))
    assert d.get_rollback == 1
    t = trim_to_loe(K, cur, LoEEnabled(frag(a[:3])), d)
    # The most recent intersection with the LoE is a0: only [a0] survives,
    # which as a diff on [a0, a1] rolls a1 back and adds nothing.
    assert t.get_rollback == 1 and t.get_suffix.null()
    assert Diff.apply(cur, t) == frag(a[:1])


def test_trim_keeps_a_candidate_inside_the_loe() -> None:
    """A candidate the LoE fragment extends: ``loeSuffix`` is not null, ``candPrefix`` is the candidate (CS:849)."""
    a = linear(4)
    cur = AnchoredFragment.empty(ANCHOR_GENESIS)
    d = Diff.extend(frag(a[:1]))
    t = trim_to_loe(K, cur, LoEEnabled(frag(a)), d)
    assert hashes(t.get_suffix) == hashes(frag(a[:1]))


def test_trim_uses_the_most_recent_intersection() -> None:
    """``AF.intersect cand loe`` is the *most recent* intersection (CS:840-844; AnchoredFragment.hs:656-717)."""
    a = linear(7)
    cur = AnchoredFragment.empty(ANCHOR_GENESIS)
    d = Diff.extend(frag(a))
    # An LoE anchored at a1: the intersection is a3, the LoE tip, not a1, its
    # anchor; so a0..a3 and k = 2 more (an intersection at a1 would give a0..a3).
    loe = frag(a[2:4], anchor=a[1])
    t = trim_to_loe(K, cur, LoEEnabled(loe), d)
    assert hashes(t.get_suffix) == hashes(frag(a[:6]))


def test_trim_preconditions_raise() -> None:
    """The two ``error`` calls of ``trimToLoE`` (CS:835-843): Haskell crashes the node."""
    a = linear(3)
    other = linear(2, f=1)
    cur = frag(a[:1])
    off = Diff.ChainDiff(0, frag(a[2:], anchor=a[1]))  # does not fit on cur's head
    with pytest.raises(RuntimeError, match="precondition 1"):
        trim_to_loe(K, cur, LoEEnabled(frag(a)), off)
    # An LoE anchored on another fork does not intersect the candidate.
    with pytest.raises(RuntimeError, match="precondition 2"):
        trim_to_loe(
            K,
            cur,
            LoEEnabled(frag(other[1:], anchor=other[0])),
            Diff.extend(frag(a[1:2], anchor=a[0])),
        )


# ---------------------------------------------------------------------------
# constructPreferableCandidates: the LoE read, the trace, trim before preference
# (CS:707-782)
# ---------------------------------------------------------------------------


def test_loe_at_genesis_stops_the_selection_k_blocks_ahead() -> None:
    """PreSyncing's LoE (``Empty AnchorGenesis``, NG:271-272): the selection holds at most k blocks.

    The third block's candidate is trimmed to the current chain (CS:772-776),
    which is not preferable to itself (CS:777-782): ``StoreButDontChange``
    (CS:691-705). The block is in the VolatileDB, and the ImmutableDB tip
    cannot move (``copyToImmutableDB`` copies only what is older than the
    newest k, BG:171-181).
    """
    db = ChainDb()
    var = with_loe(db, LoEEnabled(AnchoredFragment.empty(ANCHOR_GENESIS)))
    a = linear(4)
    for b in a:
        run(db.add(b))
    assert selected(db) == a[:2]
    evs = db.add_block_events()
    assert StoreButDontChange(block_real_point(a[2])) in evs
    assert StoreButDontChange(block_real_point(a[3])) in evs
    assert db.vol.get_block_info()(a[3].header.hash) is not None
    db.persist()
    assert db.immutable == []
    # One read of cdbLoE per candidate construction (CS:730).
    assert var.reads == 4


def test_loe_debug_traces_the_sanitised_fragment_without_times() -> None:
    """``ChainSelectionLoEDebug curChain (AF.mapAnchoredFragment hwtHeader <$> loeFrag)`` (CS:731-733, T:944)."""
    db = ChainDb()
    a = linear(3)
    run(db.add(a[0]))
    dbg = [e for e in db.add_block_events() if isinstance(e, ChainSelectionLoEDebug)]
    assert dbg == [ChainSelectionLoEDebug(AnchoredFragment.empty(ANCHOR_GENESIS), LOE_DISABLED)]
    t0 = RelativeTime(Fraction(0))
    hwt = AnchoredFragment.from_oldest_first(
        ANCHOR_GENESIS, [HeaderWithTime(b.header, t0) for b in a]
    )
    with_loe(db, LoEEnabled(hwt))
    run(db.add(a[1]))
    dbg = [e for e in db.add_block_events() if isinstance(e, ChainSelectionLoEDebug)]
    assert dbg[-1].cur_chain == frag(a[:1])
    assert dbg[-1].loe == LoEEnabled(frag(a))  # the headers, not the HeaderWithTime


def test_trim_happens_before_the_preference_filter() -> None:
    """A fork preferable untrimmed but cut by the LoE to the shared prefix switches nothing (CS:772-782).

    Control: with ``LoEDisabled`` the same blocks switch to the longer fork.
    """
    a = linear(2)
    b = linear(3, f=1)  # a different first block: forks at genesis
    for loe, want in [(LOE_DISABLED, b), (LoEEnabled(frag(a)), a)]:
        db = ChainDb()
        with_loe(db, loe)
        for blk in [*a, *b]:
            run(db.add(blk))
        assert selected(db) == want
        if want is a:
            assert StoreButDontChange(block_real_point(b[2])) in db.add_block_events()


def test_a_fork_after_the_loe_tip_is_selected_within_k() -> None:
    """Candidates that contain the LoE tip compete as usual, each trimmed to k past it (CS:845-848)."""
    a = linear(4)
    b = linear(3, f=1, start=a[0], slot0=1)  # forks off after a0
    db = ChainDb()
    with_loe(db, LoEEnabled(frag(a[:1])))
    for blk in [*a[:2], *b]:
        run(db.add(blk))
    # b's candidate [a0, b0, b1, b2] keeps a0 and k = 2 more: [a0, b0, b1],
    # longer than [a0, a1]: switch (a rollback of 1).
    assert selected(db) == [a[0], *b[:2]]


# ---------------------------------------------------------------------------
# ChainSelReprocessLoEBlocks (CS:333-340, :377-418; T:610-705, :744-774)
# ---------------------------------------------------------------------------


def test_reprocess_adopts_what_the_loe_postponed() -> None:
    """When the LoE moves, ``triggerChainSelection`` selects the postponed blocks (CS:363-418).

    ``loePoints``: the successors of the chain's anchor and blocks not on the
    chain (here only a2); its candidate [a2, a3] is trimmed to k past the new
    LoE tip; ``switchTo cdb weights Nothing``: no trigger block (CS:409-416,
    T:883-889).
    """
    db = ChainDb()
    var = with_loe(db, LoEEnabled(AnchoredFragment.empty(ANCHOR_GENESIS)))
    a = linear(4)
    for b in a:
        run(db.add(b))
    assert selected(db) == a[:2]
    var.value = LoEEnabled(frag(a[:1]))
    n = len(db.trace)
    reprocess(db)
    assert selected(db) == a[:3]
    evs = [e.event for e in db.trace[n:] if isinstance(e, AddBlockTraceEvent)]
    assert TryAddToCurrentChain(block_real_point(a[2])) in evs
    added = [e for e in evs if isinstance(e, AddedToCurrentChain)]
    assert len(added) == 1 and added[0].info.new_tip_trigger is None
    assert added[0].info.new_tip_point == block_real_point(a[2])
    # CaughtUp: LoEDisabled (NG:277-278); the rest is adopted.
    var.value = LOE_DISABLED
    reprocess(db)
    assert selected(db) == a


def test_reprocess_with_nothing_postponed_changes_nothing() -> None:
    """No ``loePoints`` (or no preferable candidate): ``Nothing -> pure ()``, the promise is still filled (CS:415-418)."""
    db = ChainDb()
    a = linear(2)
    for b in a:
        run(db.add(b))
    n = len(db.trace)
    reprocess(db)
    assert selected(db) == a
    evs = [e.event for e in db.trace[n:] if isinstance(e, AddBlockTraceEvent)]
    assert not any(isinstance(e, AddedToCurrentChain) for e in evs)


def test_reprocess_considers_all_candidates_at_once() -> None:
    """All diffs go to one ``chainSelection`` "to avoid transient chain switches" (CS:408-416).

    Two postponed forks off the selection's tip; the longer one is selected
    in one switch, whichever successor comes first in ``loePoints``.
    """
    a = linear(1)
    b = linear(2, f=1, start=a[0], slot0=1)
    c = linear(3, f=2, start=a[0], slot0=1)
    db = ChainDb(k=3)
    var = with_loe(db, LoEEnabled(frag(a)))
    run(db.add(a[0]))
    var.value = LoEEnabled(AnchoredFragment.empty(ANCHOR_GENESIS))
    for blk in [*b, *c]:
        run(db.add(blk))
    # Held to k = 3 past genesis: [a0, b0, b1] or [a0, c0, c1] were possible;
    # the first fork added wins the tie at length 3.
    before = selected(db)
    assert len(before) == 3
    var.value = LOE_DISABLED
    n = len(db.trace)
    reprocess(db)
    assert selected(db) == [a[0], *c]
    evs = [e.event for e in db.trace[n:] if isinstance(e, AddBlockTraceEvent)]
    assert len([e for e in evs if isinstance(e, AddedToCurrentChain | SwitchedToAFork)]) == 1


def test_reprocess_points_are_chain_oldest_first_successors_by_hash() -> None:
    """``loePoints``: anchor then chain oldest first; ``Set.toList`` of successors, ascending hash (CS:390-399)."""
    a = linear(2)
    forks = [linear(1, f=i, start=a[0], slot0=5) for i in (3, 4, 5)]
    late = linear(1, f=6, slot0=7)  # a successor of genesis, the anchor
    db = ChainDb()
    var = with_loe(db, LoEEnabled(frag(a)))
    for blk in [*a, *(f[0] for f in forks), late[0]]:
        run(db.add(blk))
    assert selected(db) == a
    var.value = LOE_DISABLED
    n = len(db.trace)
    reprocess(db)
    tried = [
        e.point
        for e in (x.event for x in db.trace[n:] if isinstance(x, AddBlockTraceEvent))
        if type(e).__name__ in ("TryAddToCurrentChain", "TrySwitchToAFork")
    ]
    want = [block_real_point(late[0])] + sorted(
        (block_real_point(f[0]) for f in forks), key=lambda p: p.hash
    )
    assert tried == want


def test_reprocess_message_shares_the_fifo_and_has_no_point() -> None:
    """``addReprocessLoEBlocks`` writes to the same ``TBQueue`` and no point (T:689-705, :762-774)."""
    db = ChainDb()
    cdb = db.cdb
    b0 = linear(1)[0]

    async def go() -> list[Any]:
        p_blk = await add_block_async(cdb, no_punishment(), b0)
        p_re = await trigger_chain_selection_async(cdb)
        assert len(cdb.cdb_chain_sel_queue) == 2
        assert member_chain_sel_queue(cdb.cdb_chain_sel_queue)(block_real_point(b0))
        first = get_chain_sel_message(
            db.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
        )
        second = get_chain_sel_message(
            db.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
        )
        assert isinstance(first, ChainSelAddBlock)
        assert isinstance(second, ChainSelReprocessLoEBlocks)
        await chain_sel_sync(cdb, first)
        processed_chain_sel_message(cdb.cdb_chain_sel_queue, first)
        await chain_sel_sync(cdb, second)
        processed_chain_sel_message(cdb.cdb_chain_sel_queue, second)  # no point: a no-op
        await p_re.wait_chain_selection_promise()
        return [await p_blk.block_processed()]

    run(go())
    queued = [e for e in db.add_block_events() if isinstance(e, AddedReprocessLoEBlocksToQueue)]
    assert queued == [
        AddedReprocessLoEBlocksToQueue(RisingEdge()),
        AddedReprocessLoEBlocksToQueue(FallingEdgeWith(2)),
    ]
    assert not member_chain_sel_queue(cdb.cdb_chain_sel_queue)(block_real_point(b0))
    assert selected(db) == [b0]


def test_a_reprocess_message_does_not_end_a_starvation() -> None:
    """``terminateStarvationMeasure``: ``ChainSelReprocessLoEBlocks{} -> pure ()`` (T:737-744)."""
    db = ChainDb()
    cdb = db.cdb
    cdb.cdb_chain_sel_starvation.write(ChainSelStarvationEndedAt(0.0))
    got: list[Any] = []

    def reader() -> None:
        got.append(
            get_chain_sel_message(
                db.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
            )
        )

    t = threading.Thread(target=reader)
    t.start()
    wait_until(lambda: any(isinstance(e, ChainSelStarvationEvent) for e in db.trace))
    run(trigger_chain_selection_async(cdb))
    t.join(10)
    assert isinstance(got[0], ChainSelReprocessLoEBlocks)
    starv = [e for e in db.trace if isinstance(e, ChainSelStarvationEvent)]
    assert starv == [ChainSelStarvationEvent(RisingEdge())]  # no falling edge
    assert cdb.cdb_chain_sel_starvation.read() == ChainSelStarvationOngoing()


def test_close_chain_sel_queue_fills_the_reprocess_promise() -> None:
    """``closeChainSelQueue``: ``ChainSelReprocessLoEBlocks varProcessed -> tryPutTMVar varProcessed ()`` (T:747-759)."""
    db = ChainDb()

    async def go() -> None:
        p = await trigger_chain_selection_async(db.cdb)
        close_chain_sel_queue(db.cdb.cdb_chain_sel_queue)
        await asyncio.wait_for(p.wait_chain_selection_promise(), 5)

    run(go())
    assert len(db.cdb.cdb_chain_sel_queue) == 0


def test_add_block_runner_traces_and_releases_a_reprocess_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``addBlockRunner``: ``PoppedReprocessLoEBlocksFromQueue``; on error ``tryPutTMVar varProcessed ()`` (BG:682-720)."""
    fs = Fs()
    trace: list[Any] = []
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, trace))
        run_runner(reg, internal)

        async def go() -> None:
            await trigger_chain_selection(db)

        asyncio.run(go())
        assert AddBlockTraceEvent(PoppedReprocessLoEBlocksFromQueue()) in trace

    fs = Fs()
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, []))
        env = env_of(db)
        promise = asyncio.run(trigger_chain_selection_async(env))

        async def boom(_cdb: Any, _msg: Any) -> None:
            raise RuntimeError("chain selection failed")

        monkeypatch.setattr(bg, "chain_sel_sync", boom)
        from vibe.cardano.consensus.util.fuse import new_fuse

        with pytest.raises(RuntimeError, match="chain selection failed"):
            bg.add_block_runner(new_fuse("loe"), env)
        asyncio.run(asyncio.wait_for(promise.wait_chain_selection_promise(), 5))


# ---------------------------------------------------------------------------
# initialChainSelection with the LoE (CS:115-266, :199-210; Impl.hs:219-230)
# ---------------------------------------------------------------------------


def test_initial_chain_selection_caps_at_k_with_the_loe_enabled() -> None:
    """``limit = case loE of LoEDisabled -> Nothing; LoEEnabled () -> Just k`` (CS:205-210)."""
    a = linear(5)
    for loe, want in [(LOE_DISABLED, a), (LoEEnabled(None), a[:K])]:
        db = ChainDb()
        for b in a:
            db.vol.put_block(b)
        chain = run(
            initial_chain_selection(
                db.imm,
                db.vol,
                db.ldb,
                lambda _e: None,
                db.cfg,
                Var(initial_with_fingerprint({})),
                loe,
            )
        )
        assert hashes(chain) == [b.header.hash for b in want]


def test_open_db_reads_the_loe_once_and_caps_a_restart() -> None:
    """``openDBInternal``: ``initialLoE <- cdbsLoE``, ``void initialLoE`` to initial selection (Impl.hs:219-230).

    A Genesis restart (``LoEEnabled (Empty AnchorGenesis)`` until the kernel
    sets the real action, Node/Genesis.hs:225-247) selects at most k blocks past the
    ImmutableDB tip, even when the VolatileDB holds a longer chain
    (CS:199-204). ``cdbLoE`` is the same action afterwards (Impl.hs:282).
    """
    a = linear(5)
    for loe, want in [
        (LOE_DISABLED, a),
        (LoEEnabled(AnchoredFragment.empty(ANCHOR_GENESIS)), a[:K]),
    ]:
        fs = Fs()
        with with_registry() as reg:
            db, _ = open_internal(mk_args(reg, fs, []))
            for b in a:
                env_of(db).cdb_volatile_db.put_block(b)
        var = LoEVar(loe)
        with with_registry() as reg:
            args = mk_args(reg, fs, [])
            args = dataclasses.replace(args, specific=dataclasses.replace(args.specific, loe=var))
            db, _ = open_internal(args)
            assert var.reads == 1
            selection = env_of(db).cdb_chain.read().ic_without_time
            assert hashes(selection) == [b.header.hash for b in want]
            assert env_of(db).cdb_loe is var


def test_chain_sel_async_reprocesses_through_the_record() -> None:
    """``chainSelAsync = getEnv h ChainSel.triggerChainSelectionAsync`` (Impl.hs:296); ``triggerChainSelection`` waits (API.hs:631-633)."""
    fs = Fs()
    a = linear(4)
    var = LoEVar(LoEEnabled(AnchoredFragment.empty(ANCHOR_GENESIS)))
    with with_registry() as reg:
        args = mk_args(reg, fs, [])
        args = dataclasses.replace(args, specific=dataclasses.replace(args.specific, loe=var))
        db, internal = open_internal(args)
        run_runner(reg, internal)

        async def go() -> None:
            from vibe.cardano.storage.chain_db.api import add_block

            for b in a:
                await add_block(db, no_punishment(), b)

        asyncio.run(go())
        assert hashes(db.get_current_chain()) == [b.header.hash for b in a[:K]]
        var.value = LOE_DISABLED
        asyncio.run(trigger_chain_selection(db))
        assert db.get_tip_point() == pt(a[-1])


# ---------------------------------------------------------------------------
# The ChainDB model's trimToLoE (Model.hs:599-640), on random trees
# ---------------------------------------------------------------------------


def _model_trim(k: int, candidate: list[Any], loe_points: list[Point]) -> list[Any]:
    """``go`` of the model's ``trimToLoE`` (Model.hs:626-638), over whole chains from genesis."""
    out: list[Any] = []
    i = 0
    for blk in candidate:
        if i == len(loe_points):
            return out + candidate[len(out) : len(out) + k]
        f = blk.get_header_fields()
        if Point(slot=f.slot, hash=f.hash) != loe_points[i]:
            return out
        out.append(blk)
        i += 1
    return out


def _random_tree(rng: random.Random, n: int) -> list[TestBlock]:
    """``n`` blocks, each on a random earlier block (or genesis), fork bodies distinct."""
    blocks: list[TestBlock] = []
    for i in range(n):
        if not blocks or rng.random() < 0.15:
            blocks.append(first_block(rng.randrange(0, 3), fork(100 + i)))
        else:
            prev = rng.choice(blocks)
            blocks.append(
                mk_next_block(prev, prev.header.slot + 1 + rng.randrange(2), fork(100 + i))
            )
    return blocks


def _chain_to(blocks: dict[bytes, TestBlock], tip: TestBlock) -> list[TestBlock]:
    out = [tip]
    while (ph := getattr(out[-1].header.prev_hash, "hash", None)) is not None:
        out.append(blocks[ph])
    return out[::-1]


@pytest.mark.parametrize("seed", range(40))
def test_trim_to_loe_is_the_models_longest_valid_prefix(seed: int) -> None:
    """``trimToLoE`` (CS:808-850) on a sanitised LoE equals the model's (Model.hs:599-640).

    The current chain is anchored at an immutable block ``i``; the LoE is a
    chain through ``i``, sanitised (CS:795-806); the candidate is any chain
    through ``i``. The model trims the whole chain from genesis; ChainSel
    trims the fragment after ``i``: the heads must agree.
    """
    rng = random.Random(seed)
    tree = _random_tree(rng, 18)
    by_hash = {b.header.hash: b for b in tree}
    chains = [_chain_to(by_hash, b) for b in tree]
    k = rng.choice([1, 2, 3])
    for _ in range(25):
        imm_chain = rng.choice(chains)
        n_imm = rng.randrange(0, len(imm_chain))
        imm = imm_chain[:n_imm]
        through = [c for c in chains if c[:n_imm] == imm]
        cur_full = rng.choice(through)
        cand_full = rng.choice(through)
        loe_full = rng.choice(through)[: rng.randrange(n_imm, n_imm + 4)]
        loe_full = loe_full if len(loe_full) >= n_imm else imm
        anchor = imm[-1] if imm else None
        cur = frag(cur_full[n_imm:][:k], anchor=anchor)
        cand = frag(cand_full[n_imm:], anchor=anchor)
        loe = sanitize_loe_frag(cur, frag(loe_full))
        d = Diff.diff(cur, cand)
        got = Diff.apply(cur, trim_to_loe(k, cur, LoEEnabled(loe), d))
        assert got is not None
        loe_pts = [Point(slot=b.header.slot, hash=b.header.hash) for b in loe_full]
        want = _model_trim(k, cand_full, loe_pts)
        want_head = (
            ORIGIN if not want else Point(slot=want[-1].header.slot, hash=want[-1].header.hash)
        )
        assert got.head_point() == want_head, (seed, k, n_imm)
