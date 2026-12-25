"""Unit tests of vibe's ChainSel over the storage ``TestBlock`` (m7.6.6a).

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.ChainSel`` (``CS`` below,
ouroboros-consensus 5.5.0.0), its ``Types`` (the queue, ``InvalidBlocks``),
``BlockCache``, ``SupportsDiffusionPipelining`` and
``InvalidBlockPunishment``. The trace replay
(``tests/conformance/storage/test_chaindb_chainsel_traces.py``) checks
vibe's answers against Haskell's ChainDB on 882 generated cases; these tests
pin each branch on its own, with the expectations transcribed from the
Haskell source at the cited lines, and re-run ``Unit.hs``'s
``followerSwitchesToNewChain`` and ``ouroboros_network_4183`` through the
real chain selection instead of a scripted one.

The ChainDB here is vibe's real ImmutableDB and VolatileDB (in-memory file
system), a V2 LedgerDB over the TestBlock's ``ExtLedgerState`` and the
followers, with ``k = 2`` and chunks of 100 slots that may hold an EBB
(``Unit.hs:379-382``).
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint, block_real_point
from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
    NO_LAST_INVALID_SELECT_VIEW,
    DisableDiffusionPipelining,
    LastInvalidSelectView,
    SelectViewDiffusionPipelining,
    update_tentative_header_state,
)
from vibe.cardano.consensus.ledger.extended import (
    ExtValidationErrorHeader,
    ExtValidationErrorLedger,
    ExtValidationErrorPerasEpochContextResolver,
)
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import ORIGIN, AddBlock, Point, RollBack
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainSelStarvationEndedAt,
    ChainSelStarvationOngoing,
    initial_with_fingerprint,
)
from vibe.cardano.storage.chain_db import block_cache as BC
from vibe.cardano.storage.chain_db import chain_diff as Diff
from vibe.cardano.storage.chain_db.api import (
    FailedToAddBlock,
    Invalidity,
    PeerSentAnInvalidBlockException,
    SuccesfullyAddedBlock,
    mk_punish_this_thread,
    no_punishment,
)
from vibe.cardano.storage.chain_db.chain_sel import (
    ChainSelCdb,
    add_block_async,
    chain_sel_sync,
    compare_chain_diffs,
    get_current_chain,
    get_tip_point,
    ignore_invalid,
    ignore_invalid_suc,
    initial_chain_selection,
    is_pipelineable,
    older_than_imm_tip,
)
from vibe.cardano.storage.chain_db.chain_sel_types import (
    AddBlockTraceEvent,
    AddBlockValidation,
    AddedBlockToQueue,
    AddedBlockToVolatileDB,
    AddedToCurrentChain,
    ChainSelStarvationEvent,
    ChainVar,
    FallingEdgeWith,
    IgnoreBlockAlreadyInVolatileDB,
    IgnoreBlockOlderThanImmTip,
    IgnoreInvalidBlock,
    InternalChain,
    InvalidBlock,
    InvalidBlockInfo,
    OutdatedTentativeHeader,
    PipeliningEvent,
    PromiseVar,
    RisingEdge,
    SetTentativeHeader,
    StoreButDontChange,
    SwitchedToAFork,
    TrapTentativeHeader,
    TryAddToCurrentChain,
    TrySwitchToAFork,
    Var,
    add_block_to_add,
    check_internal_chain,
    close_chain_sel_queue,
    get_chain_sel_message,
    get_max_slot_no_chain_sel_queue,
    member_chain_sel_queue,
    new_chain_sel_queue,
    processed_chain_sel_message,
)
from vibe.cardano.storage.chain_db.follower import ChainType
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv, new_follower
from vibe.cardano.storage.immutable_db.api import BlockComponent
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.ledger_db.api import LedgerDbCfg
from vibe.cardano.storage.ledger_db.args import LedgerDbArgs, praos_get_volatile_suffix
from vibe.cardano.storage.ledger_db.v2.impl import V2InitDB
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.chain_db_test_block import (
    ImmTestBlockCodec,
    InvalidHash,
    TestBlock,
    TestBlockConfig,
    TestBody,
    TestExtLedger,
    TestHeader,
    UnexpectedEBBInSlot,
    VolTestBlockCodec,
    chain_sel_config,
    compare_bft_with_ebbs,
    encode_test_header,
    first_block,
    first_ebb,
    mk_block,
    mk_next_block,
    select_view,
    test_block_is_valid,
    test_ext_genesis,
    tie_break_hash,
)
from vibe.cardano.testing.fakes.fs import SimHasFS

#: ``k`` and the chunk size of the unit tests (Unit.hs:379-380).
K = 2
CHUNK = 100


def fork(i: int, valid: bool = True, cert: int | None = None) -> TestBody:
    """``fork i = TestBody i True Nothing`` (Unit.hs:138, :175), optionally invalid or with a certificate."""
    return TestBody(i, valid, cert)


def pt(b: TestBlock) -> Point:
    return Point(slot=b.header.slot, hash=b.header.hash)


def _unnest(hdr: TestHeader) -> tuple[object, bytes]:
    return "CtxtTestBlock", encode_test_header(hdr)


class Punish:
    """A punishment that records its invalidity."""

    def __init__(self) -> None:
        self.enacted: list[Invalidity] = []

    async def enact(self, invalidity: Invalidity) -> None:
        self.enacted.append(invalidity)


class ChainDb:
    """A ChainDB over the TestBlock: real ImmutableDB, VolatileDB, LedgerDB and followers."""

    def __init__(self, k: int = K, chunk: int = CHUNK, ebbs: bool = True) -> None:
        self.tb_cfg = TestBlockConfig(k=k, epoch_size=chunk, ebbs_allowed=ebbs)
        self.cfg = chain_sel_config(self.tb_cfg)
        self.imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=SimHasFS(),
                chunk_info=simple_chunk_info(chunk),
                codec_config=ImmTestBlockCodec(),
                check_integrity=test_block_is_valid,
                spawn=lambda _fn: None,
            )
        )
        self.vol_fs = SimHasFS()
        self.vol = self._open_vol()
        self.trace: list[Any] = []
        self.immutable: list[TestBlock] = []
        self.ldb = self._open_ledger_db()
        self.env: FollowerEnv[TestBlock, TestHeader] = FollowerEnv(
            self.imm, self.vol, unnest=_unnest
        )
        frag = AnchoredFragment.empty(ANCHOR_GENESIS)
        self.cdb = ChainSelCdb(
            cdb_immutable_db=self.imm,
            cdb_volatile_db=self.vol,
            cdb_ledger_db=self.ldb,
            cdb_chain=ChainVar(self.env, InternalChain(frag, frag)),
            cdb_tentative_state=Var(self.cfg.pipelining.initial_tentative_header_state()),
            cdb_invalid=Var(initial_with_fingerprint({})),
            cdb_top_level_config=self.cfg,
            cdb_tracer=self.trace.append,
            cdb_chain_sel_queue=new_chain_sel_queue(4),
            cdb_chain_sel_starvation=Var(ChainSelStarvationOngoing()),
        )

    def _open_vol(self) -> Any:
        return open_volatile_db(
            VolatileDbArgs(
                check_integrity=test_block_is_valid,
                codec=VolTestBlockCodec(),
                has_fs=self.vol_fs,
                max_blocks_per_file=mk_blocks_per_file(4),
            )
        )

    def _open_ledger_db(self) -> Any:
        lcfg = LedgerDbCfg(
            ledger_db_cfg_sec_param=self.tb_cfg.k,
            ledger_db_cfg=TestExtLedger(self.tb_cfg),
            ledger_db_cfg_compute_ledger_events=None,
        )
        args = LedgerDbArgs(
            lgr_config=lcfg,
            lgr_genesis=test_ext_genesis,
            lgr_backend_args=InMemoryArgs(),
            lgr_tracer=lambda _ev: None,
        )
        res = args.lgr_backend_args.mk_resources(lambda _ev: None, None)

        def resolve(rp: RealPoint) -> TestBlock:
            from vibe.cardano.storage.chain_db.follower_impl import (
                get_any_known_block_component,
            )

            return get_any_known_block_component(  # type: ignore[no-any-return]
                self.imm, self.vol, BlockComponent.GET_BLOCK, rp
            )

        init = V2InitDB(args, resolve, praos_get_volatile_suffix(self.tb_cfg.k), res)
        db = init.init_from_genesis()
        for b in self.immutable:
            db = init.init_reapply_block(lcfg, b, db)
        ldb, _ = init.mk_ledger_db(db)
        return ldb

    async def add(self, b: TestBlock, punish: Any = None) -> tuple[bool, Any]:
        """``addBlock`` and one ``addBlockRunner`` round: ``(written, processed)``."""
        cdb = self.cdb
        p = punish if punish is not None else no_punishment()
        promise = await add_block_async(cdb, p, b)
        msg = get_chain_sel_message(
            self.trace.append, cdb.cdb_chain_sel_starvation, cdb.cdb_chain_sel_queue
        )
        await chain_sel_sync(cdb, msg)
        processed_chain_sel_message(cdb.cdb_chain_sel_queue, msg)
        return await promise.block_written_to_disk(), await promise.block_processed()

    def chain(self) -> list[TestBlock]:
        """The selected chain from genesis: ImmutableDB blocks, then ``cdbChain``."""
        frag = self.cdb.cdb_chain.read().ic_without_time
        return self.immutable + [self.vol_block(h.hash) for h in frag.to_oldest_first()]

    def vol_block(self, h: bytes) -> TestBlock:
        return self.vol.get_block_component(BlockComponent.GET_BLOCK, h)  # type: ignore[no-any-return]

    def persist(self) -> None:
        """``copyToImmutableDB`` (Background.hs:161-230): the blocks beyond the newest ``k``."""
        cvar = self.cdb.cdb_chain
        ic = cvar.read()
        hdrs = ic.ic_without_time.to_oldest_first()
        n = max(0, len(hdrs) - min(self.tb_cfg.k, len(hdrs)))
        for h in hdrs[:n]:
            blk = self.vol_block(h.hash)
            self.imm.append_block(blk)
            self.immutable.append(blk)
        if n:
            anchor = anchor_from_block(hdrs[n - 1])
            wt = ic.ic_with_time.to_oldest_first()
            cvar.write(
                InternalChain(
                    AnchoredFragment.from_oldest_first(anchor, hdrs[n:]),
                    AnchoredFragment.from_oldest_first(anchor, wt[n:]),
                )
            )

    def add_block_events(self) -> list[Any]:
        return [e.event for e in self.trace if isinstance(e, AddBlockTraceEvent)]

    def invalid(self) -> dict[bytes, InvalidBlockInfo]:
        return dict(self.cdb.cdb_invalid.read().forget_fingerprint)


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Helpers (CS:572-586, :1401-1443)
# ---------------------------------------------------------------------------


def test_older_than_imm_tip() -> None:
    """``olderThanImmTip`` (CS:572-586): ``NotOrigin bNo <= immBlockNo``, except an EBB at the tip's number."""
    b0 = first_block(0, fork(0))
    b1 = mk_next_block(b0, 1, fork(0))
    ebb = mk_block(fork(0), b0.header.prev_hash, 0, 0, 1, 0)  # block number 0, an EBB
    is_ebb = lambda h: h.is_ebb  # noqa: E731
    assert not older_than_imm_tip(b0.header, ORIGIN, is_ebb)  # Origin is below every NotOrigin
    assert older_than_imm_tip(b0.header, 0, is_ebb)  # equal block number, regular block
    assert not older_than_imm_tip(ebb.header, 0, is_ebb)  # the EBB special case
    assert older_than_imm_tip(ebb.header, 1, is_ebb)  # an older EBB is older
    assert not older_than_imm_tip(b1.header, 0, is_ebb)  # newer


def test_ignore_invalid_and_ignore_invalid_suc() -> None:
    """``ignoreInvalid`` (CS:1401-1409) and ``ignoreInvalidSuc`` (CS:1413-1420)."""
    invalid = {b"x": InvalidBlockInfo("e", 3)}
    get = ignore_invalid(invalid, lambda h: h + b"!")
    assert get(b"x") is None and get(b"y") == b"y!"
    succs = ignore_invalid_suc(invalid, lambda _h: frozenset({b"x", b"y"}))
    assert succs(ORIGIN) == frozenset({b"y"})  # type: ignore[arg-type]


def test_compare_chain_diffs() -> None:
    """``compareChainDiffs`` (CS:1425-1443) is ``compareAnchoredFragments`` of the applied diffs.

    The order is the TestBlock's ``SelectView``: block number, then an EBB
    first, then the chain length, then the hash (TB:518-539).
    """
    db = ChainDb()
    cfg = db.cfg
    b0 = first_block(0, fork(0))
    a1 = mk_next_block(b0, 1, fork(1))
    a2 = mk_next_block(a1, 2, fork(1))
    c1 = mk_next_block(b0, 1, fork(2))
    cur = AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [b0.header])

    def ext(*bs: TestBlock) -> Any:
        return Diff.extend(
            AnchoredFragment.from_oldest_first(
                anchor_from_block(b0.header), [b.header for b in bs]
            )
        )

    longer, shorter, other = ext(a1, a2), ext(a1), ext(c1)
    assert compare_chain_diffs(cfg, cur, longer, shorter) == 1
    assert compare_chain_diffs(cfg, cur, shorter, longer) == -1
    assert compare_chain_diffs(cfg, cur, shorter, shorter) == 0
    # Equal block number and chain length: the hash decides, as compare does.
    want = compare_bft_with_ebbs(
        select_view(db.tb_cfg, a1.header).sv_tiebreaker_view,
        select_view(db.tb_cfg, c1.header).sv_tiebreaker_view,
    )
    assert want != 0
    assert compare_chain_diffs(cfg, cur, shorter, other) == want
    # An empty suffix is the current chain: a strict extension is greater.
    assert compare_chain_diffs(cfg, cur, ext(), shorter) == -1
    # An EBB beats the regular block with its block number (TB:527), whatever the hashes.
    e0 = first_ebb(fork(3))
    g = AnchoredFragment.empty(ANCHOR_GENESIS)
    d_ebb = Diff.extend(AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [e0.header]))
    d_blk = Diff.extend(AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [b0.header]))
    assert compare_chain_diffs(cfg, g, d_ebb, d_blk) == 1
    assert compare_chain_diffs(cfg, g, d_blk, d_ebb) == -1
    with pytest.raises(RuntimeError, match="precondition"):
        # A suffix anchored off the current chain does not apply.
        off = AnchoredFragment.from_oldest_first(anchor_from_block(a1.header), [a2.header])
        compare_chain_diffs(cfg, cur, Diff.ChainDiff(0, off), shorter)


# ---------------------------------------------------------------------------
# chainSelSync (CS:419-485)
# ---------------------------------------------------------------------------


def test_add_block_extends_the_chain() -> None:
    """A new block is written, traced, selected; the processed promise has the new tip (CS:451-461)."""
    db = ChainDb()
    b0 = first_block(0, fork(0))
    written, processed = run(db.add(b0))
    assert written is True
    assert processed == SuccesfullyAddedBlock(pt(b0))
    assert db.chain() == [b0]
    evs = db.add_block_events()
    p = block_real_point(b0)
    assert AddedBlockToQueue(p, RisingEdge()) == evs[0]
    assert isinstance(evs[1], AddedBlockToQueue) and evs[1].edge == FallingEdgeWith(1)
    assert AddedBlockToVolatileDB(p, 0, False, RisingEdge()) in evs
    assert TryAddToCurrentChain(p) in evs
    added = [e for e in evs if isinstance(e, AddedToCurrentChain)]
    assert len(added) == 1 and added[0].info.new_tip_point == p
    assert added[0].info.new_tip_trigger == p
    assert added[0].info.old_suffix_select_view is None
    assert added[0].info.new_suffix_select_view.wsv_weight_boost == 0
    assert db.ldb.get_prev_applied() == frozenset({p})


def test_add_block_already_in_volatile_db() -> None:
    """``isMember``: ignored, but written (CS:436-438)."""
    db = ChainDb()
    b0 = first_block(0, fork(0))
    run(db.add(b0))
    n = len(db.trace)
    written, processed = run(db.add(b0))
    assert written is True and processed == SuccesfullyAddedBlock(pt(b0))
    assert IgnoreBlockAlreadyInVolatileDB(block_real_point(b0)) in db.add_block_events()[-n:]


def test_add_block_older_than_the_immutable_tip() -> None:
    """``olderThanImmTip``: ignored, not written (CS:433-435)."""
    db = ChainDb(k=1)
    chain = [first_block(0, fork(0))]
    for s in (1, 2, 3):
        chain.append(mk_next_block(chain[-1], s, fork(0)))
    for b in chain:
        run(db.add(b))
    # getCurrentChain is the newest k = 1 header, anchored at block 2.
    assert get_current_chain(db.cdb).anchor_block_no() == 2
    old = mk_next_block(chain[1], 5, fork(7))  # block number 2
    written, processed = run(db.add(old))
    assert written is False
    assert processed == SuccesfullyAddedBlock(pt(chain[-1]))
    assert IgnoreBlockOlderThanImmTip(block_real_point(old)) in db.add_block_events()
    assert db.vol.get_block_component(BlockComponent.GET_HASH, old.header.hash) is None


def test_add_known_invalid_block_punishes_block_itself() -> None:
    """A block in ``cdbInvalid``: ignored, not written, ``BlockItself`` (CS:439-449)."""
    db = ChainDb()
    b0 = first_block(0, fork(0, valid=False))
    p1 = Punish()
    written, processed = run(db.add(b0, p1))
    assert written is True and processed == SuccesfullyAddedBlock(ORIGIN)
    assert p1.enacted == [Invalidity.BlockItself]  # validateCandidate, EQ slot, lastValid /= p
    info = db.invalid()[b0.header.hash]
    assert info.invalid_block_slot_no == 0
    assert isinstance(info.invalid_block_reason, ExtValidationErrorLedger)
    assert db.cdb.cdb_invalid.read().get_fingerprint == 1
    # Delete it from the VolatileDB's view by wiping, then add it again: known invalid.
    db.vol_fs = SimHasFS()
    db.vol = db._open_vol()
    db.cdb.cdb_volatile_db = db.vol
    p2 = Punish()
    written, processed = run(db.add(b0, p2))
    assert written is False
    assert p2.enacted == [Invalidity.BlockItself]
    assert any(isinstance(e, IgnoreInvalidBlock) for e in db.add_block_events())


def test_chain_sel_sync_holds_chain_sel_lock() -> None:
    """``chain_sel_sync`` runs under the L0 ``chain_sel_lock`` (``v2/locks.py``)."""
    db = ChainDb()
    seen: list[bool] = []
    real = db.vol.put_block

    def spy(b: TestBlock) -> None:
        seen.append(db.cdb.cdb_chain_sel_lock.locked())
        real(b)

    db.vol.put_block = spy  # type: ignore[method-assign]
    run(db.add(first_block(0, fork(0))))
    assert seen == [True] and not db.cdb.cdb_chain_sel_lock.locked()


# ---------------------------------------------------------------------------
# constructPreferableCandidates, chainSelection, validateCandidate (CS:707-882, :1115-1370)
# ---------------------------------------------------------------------------


def test_out_of_order_blocks_are_connected_by_maximal_candidates() -> None:
    """A block that fills a gap extends the tip with every maximal chain of successors (CS:745-754)."""
    db = ChainDb()
    b0 = first_block(0, fork(0))
    b1 = mk_next_block(b0, 1, fork(0))
    b2 = mk_next_block(b1, 2, fork(0))
    run(db.add(b2))
    run(db.add(b1))
    assert db.chain() == []
    assert StoreButDontChange(block_real_point(b1)) in db.add_block_events()
    run(db.add(b0))
    assert db.chain() == [b0, b1, b2]


def test_chain_selection_tries_the_best_gap_fill_candidate_first() -> None:
    """``chainSelection`` sorts the candidates best first and adopts the head (CS:1145-1147, :1157-1189).

    ``x1`` fills the gap under two chains of successors, ``[y2]`` and
    ``[z2, z3]``, so ``maximalCandidates`` gives two suffixes, in ascending
    hash order of ``y2`` and ``z2`` (Paths.hs:73-98). Both are valid and
    preferable; ``sortBy (flip compareChainDiffs)`` puts the longer one first
    whatever that order, so it is the one validated and adopted. The fork
    numbers vary the hashes; both input orders must occur, and the insertion
    order of the two successor chains is varied too.
    """
    orders: set[bool] = set()
    for seed in range(8):
        for y_first in (True, False):
            db = ChainDb()
            b0 = first_block(0, fork(0))
            x1 = mk_next_block(b0, 1, fork(0))
            y2 = mk_next_block(x1, 2, fork(10 + seed))
            z2 = mk_next_block(x1, 2, fork(50 + seed))
            z3 = mk_next_block(z2, 3, fork(50 + seed))
            orders.add(y2.header.hash < z2.header.hash)
            run(db.add(b0))
            for b in (y2, z2, z3) if y_first else (z2, z3, y2):
                run(db.add(b))
            assert db.chain() == [b0]
            run(db.add(x1))
            assert db.chain() == [b0, x1, z2, z3], (seed, y_first)
    # The shorter candidate came first from ``maximalCandidates`` at least once.
    assert orders == {True, False}


def test_chain_selection_tries_the_best_fork_candidate_first() -> None:
    """A fork block with two successor chains: the longest candidate wins (CS:758-769, :1145-1147).

    ``c1`` forks off ``b0`` under ``[c2]`` and ``[d2, d3]``. Both candidates
    roll back ``a1`` and are preferable; the sort puts ``[c1, d2, d3]`` first.
    """
    orders: set[bool] = set()
    for seed in range(8):
        db = ChainDb()
        b0 = first_block(0, fork(0))
        a1 = mk_next_block(b0, 1, fork(0))
        c1 = mk_next_block(b0, 2, fork(1))
        c2 = mk_next_block(c1, 3, fork(10 + seed))
        d2 = mk_next_block(c1, 3, fork(50 + seed))
        d3 = mk_next_block(d2, 4, fork(50 + seed))
        orders.add(c2.header.hash < d2.header.hash)
        for b in (b0, a1, c2, d2, d3):
            run(db.add(b))
        assert db.chain() == [b0, a1]
        run(db.add(c1))
        assert db.chain() == [b0, c1, d2, d3], seed
        assert any(isinstance(e, SwitchedToAFork) for e in db.add_block_events())
    assert orders == {True, False}


def test_chain_selection_breaks_a_length_tie_by_the_hash() -> None:
    """Equal-length candidates: the greater ``TestHeaderHash`` is preferred and adopted (TB:518-539, CS:1145-1147).

    ``maximalCandidates`` lists ``[y2]`` and ``[w2]`` in ascending hash order
    (Paths.hs:73-98), so the best one is always last before the sort.
    """
    for seed in range(4):
        db = ChainDb()
        b0 = first_block(0, fork(0))
        x1 = mk_next_block(b0, 1, fork(0))
        y2 = mk_next_block(x1, 2, fork(10 + seed))
        w2 = mk_next_block(x1, 2, fork(50 + seed))
        best = max((y2, w2), key=lambda b: tie_break_hash(b.header.hash))
        for b in (b0, y2, w2):
            run(db.add(b))
        assert db.chain() == [b0]
        run(db.add(x1))
        assert db.chain() == [b0, x1, best], seed


def test_switch_to_a_longer_fork() -> None:
    """``TrySwitchToAFork``: ``isReachable``, ``extendWithSuccessors`` and ``SwitchedToAFork`` (CS:758-769, :968-977)."""
    db = ChainDb()
    b0 = first_block(0, fork(0))
    a1 = mk_next_block(b0, 1, fork(0))
    c1 = mk_next_block(b0, 2, fork(1))
    c2 = mk_next_block(c1, 3, fork(1))
    for b in (b0, a1, c2):
        run(db.add(b))
    assert db.chain() == [b0, a1]
    run(db.add(c1))
    assert db.chain() == [b0, c1, c2]
    evs = db.add_block_events()
    assert any(isinstance(e, TrySwitchToAFork) for e in evs)
    sw = [e for e in evs if isinstance(e, SwitchedToAFork)]
    assert len(sw) == 1 and sw[0].info.old_suffix_select_view is not None


def test_fork_that_rolls_back_more_than_it_adds_is_dropped() -> None:
    """``rollbackExceedsSuffix`` filters the candidate before the preference check (CS:766).

    ``k = 4`` keeps the whole chain in ``getCurrentChain``, so ``c0`` (on
    genesis) is reachable and not older than the immutable tip.
    """
    db = ChainDb(k=4)
    b0 = first_block(0, fork(0))
    a1 = mk_next_block(b0, 1, fork(0))
    a2 = mk_next_block(a1, 2, fork(0))
    c0 = first_block(1, fork(1))
    for b in (b0, a1, a2, c0):
        run(db.add(b))
    assert db.chain() == [b0, a1, a2]
    assert StoreButDontChange(block_real_point(c0)) in db.add_block_events()


def test_invalid_block_truncates_the_candidate_and_is_remembered() -> None:
    """``ValidateLedgerError``: ``Diff.truncate`` to the last valid point, ``addInvalidBlock`` (CS:1318-1349).

    The valid prefix is adopted when it is still preferable; the invalid
    block's successors are never candidates again (``ignoreInvalidSuc``).
    """
    db = ChainDb()
    b0 = first_block(0, fork(0))
    b1 = mk_next_block(b0, 1, fork(0, valid=False))
    b2 = mk_next_block(b1, 2, fork(0))
    run(db.add(b2))
    run(db.add(b1))
    p = Punish()
    run(db.add(b0, p))
    assert db.chain() == [b0]
    assert set(db.invalid()) == {b1.header.hash}
    assert p.enacted == []  # the invalid block is newer than the added one (GT)
    vals = [e.event for e in db.add_block_events() if isinstance(e, AddBlockValidation)]
    assert any(isinstance(v, InvalidBlock) and v.point == block_real_point(b1) for v in vals)


def test_punishment_for_an_invalid_prefix() -> None:
    """``BlockPrefix`` when the invalid block is older than the added one (CS:1331-1338, ``LT``)."""
    db = ChainDb(k=4)
    b0 = first_block(0, fork(0))
    a = [b0]
    for s in (1, 2, 3):
        a.append(mk_next_block(a[-1], s, fork(0)))
    c0 = mk_next_block(b0, 1, fork(1))
    c1 = mk_next_block(c0, 2, fork(1, valid=False))
    c2 = mk_next_block(c1, 3, fork(1))
    c3 = mk_next_block(c2, 4, fork(1))
    for b in (*a, c1, c3):
        run(db.add(b))
    run(db.add(c0))  # [c0, c1] rolls back more than it adds: not validated
    assert db.invalid() == {}
    p = Punish()
    run(db.add(c2, p))  # [c0 .. c3] is longer than [a1 .. a3]: validated, c1 is invalid
    assert p.enacted == [Invalidity.BlockPrefix]
    assert set(db.invalid()) == {c1.header.hash}
    assert db.chain() == a


def test_no_punishment_for_the_successor_of_an_added_ebb() -> None:
    """``EQ`` slot and ``lastValid == addedPt``: an EBB and its invalid successor share a slot (CS:1340)."""
    db = ChainDb()
    ebb = first_ebb(fork(0))
    b = mk_next_block(ebb, 0, fork(0, valid=False))
    run(db.add(b))
    p = Punish()
    run(db.add(ebb, p))
    assert p.enacted == []
    assert db.chain() == [ebb]
    assert set(db.invalid()) == {b.header.hash}


def test_header_and_peras_errors_make_a_block_invalid() -> None:
    """``applyHelper``'s order: ledger, header, Peras certificate (Extended.hs:288-333).

    An EBB where the chunks allow none is ``UnexpectedEBBInSlot`` (TB:714-735);
    a block with a Peras certificate fails ``resolveRoundNo`` (Context.hs:382-420).
    """
    db = ChainDb(ebbs=False)
    ebb = first_ebb(fork(0))
    run(db.add(ebb))
    reason = db.invalid()[ebb.header.hash].invalid_block_reason
    assert isinstance(reason, ExtValidationErrorHeader)
    assert isinstance(reason.error.error.error, UnexpectedEBBInSlot)  # type: ignore[attr-defined]
    db2 = ChainDb()
    certified = first_block(0, fork(0, cert=3))
    run(db2.add(certified))
    reason2 = db2.invalid()[certified.header.hash].invalid_block_reason
    assert isinstance(reason2, ExtValidationErrorPerasEpochContextResolver)
    assert db2.chain() == []
    # InvalidHash: a block whose predecessor is not the ledger tip never reaches
    # the ledger through ChainSel; the dictionary still rejects it.
    b0 = first_block(0, fork(0))
    stray = mk_next_block(mk_next_block(b0, 1, fork(0)), 2, fork(0))
    st, _ = test_ext_genesis()
    with pytest.raises(ExtValidationErrorLedger) as ei:
        TestExtLedger(db.tb_cfg).tick_then_apply(None, stray, st, {})
    assert isinstance(ei.value.error, InvalidHash)
    assert ei.value.error.expected == st.ledger_state.last_applied_hash


# ---------------------------------------------------------------------------
# Diffusion pipelining (CS:1193-1226, :1381-1394; SupportsDiffusionPipelining.hs)
# ---------------------------------------------------------------------------


def test_is_pipelineable() -> None:
    """Exactly one header, at the tip (rollback 0), accepted by the criterion (CS:1381-1394)."""
    db = ChainDb()
    cfg = db.cfg
    b0 = first_block(0, fork(0))
    b1 = mk_next_block(b0, 1, fork(0))
    one = Diff.extend(AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [b0.header]))
    two = Diff.extend(AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [b0.header, b1.header]))
    st0 = NO_LAST_INVALID_SELECT_VIEW
    res = is_pipelineable(cfg, st0, one)
    assert res is not None and res[0] == b0.header
    assert res[1] == LastInvalidSelectView(select_view(db.tb_cfg, b0.header))
    assert is_pipelineable(cfg, st0, two) is None
    assert is_pipelineable(cfg, st0, Diff.ChainDiff(1, one.get_suffix)) is None
    # After a trap at b0's view, only a strictly better header is pipelined.
    assert is_pipelineable(cfg, res[1], one) is None


def _sibling(
    db: ChainDb, parent: TestBlock, slot: int, better: bool, than: TestBlock
) -> TestBlock:
    """A valid block on ``parent`` whose select view is above (or below) ``than``'s."""
    want = 1 if better else -1
    sv = select_view(db.tb_cfg, than.header)
    for i in range(1, 64):
        b = mk_next_block(parent, slot, fork(i))
        if db.cfg.compare_select_views(select_view(db.tb_cfg, b.header), sv) == want:
            return b
    raise AssertionError("no sibling found")


def _drive(coro: Any) -> Any:
    """Run a coroutine that does not suspend (an answer that is ready) to its result."""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    coro.close()
    raise AssertionError("suspended")


def test_trap_tentative_header() -> None:
    """An invalid pipelined header is cleared, its state kept, and traced as a trap (CS:1216-1226).

    Afterwards only a header with a better select view than the trap's is
    pipelined (SDP:279-283); a pipelined header is ``OutdatedTentativeHeader``
    once the switch clears it (CS:944, :978-980).
    """
    db = ChainDb()
    b0 = first_block(0, fork(0))
    run(db.add(b0))
    bad = mk_next_block(b0, 1, fork(0, valid=False))
    run(db.add(bad))
    pipe = [e.event for e in db.add_block_events() if isinstance(e, PipeliningEvent)]
    assert SetTentativeHeader(bad.header, RisingEdge()) in pipe
    assert TrapTentativeHeader(bad.header) in pipe
    assert db.env.tentative_header is None
    assert db.cdb.cdb_tentative_state.read() == LastInvalidSelectView(
        select_view(db.tb_cfg, bad.header)
    )
    worse = _sibling(db, b0, 1, better=False, than=bad)
    n = len(db.trace)
    run(db.add(worse))
    assert db.chain() == [b0, worse]
    later = [e.event for e in db.add_block_events()[n:] if isinstance(e, PipeliningEvent)]
    assert later == []  # not pipelined: the trap's view is not below it
    better = _sibling(db, worse, 2, better=True, than=bad)
    n = len(db.trace)
    run(db.add(better))
    assert db.chain() == [b0, worse, better]
    later = [e.event for e in db.add_block_events()[n:] if isinstance(e, PipeliningEvent)]
    assert SetTentativeHeader(better.header, RisingEdge()) in later
    assert OutdatedTentativeHeader(better.header) in later
    assert db.env.tentative_header is None


def test_trap_switches_tentative_followers_back() -> None:
    """``clearTentativeHeader`` rolls ``TentativeChain`` followers back over the trap (CS:1221-1223).

    A ``TentativeChain`` follower is served the tentative header while the
    block is validated; once it is a trap, the follower's next instruction is
    the rollback to the tip before it.
    """
    db = ChainDb()
    b0 = first_block(0, fork(0))
    run(db.add(b0))

    async def go() -> list[Any]:
        f = await new_follower(
            db.env, lambda: db.env, None, ChainType.TentativeChain, BlockComponent.GET_HASH
        )
        assert await f.follower_instruction() == RollBack(ORIGIN)
        assert await f.follower_instruction() == AddBlock(b0.header.hash)
        bad = mk_next_block(b0, 1, fork(0, valid=False))
        orig = db.ldb.validate_fork
        seen: list[Any] = []

        def peek(*a: Any) -> Any:
            seen.append(_drive(f.follower_instruction()))
            return orig(*a)

        db.ldb.validate_fork = peek  # type: ignore[method-assign]
        await db.add(bad)
        return [seen, bad, await f.follower_instruction()]

    seen, bad, instr = run(go())
    assert seen == [AddBlock(bad.header.hash)]
    assert instr == RollBack(pt(b0))


def test_selection_view_pipelining_criterion() -> None:
    """``SelectViewDiffusionPipelining`` (SDP:243-283) and ``DisableDiffusionPipelining`` (SDP:198-224)."""
    pl = SelectViewDiffusionPipelining(lambda _c, h: h, lambda a, b: (a > b) - (a < b))
    st = pl.initial_tentative_header_state()
    assert st is NO_LAST_INVALID_SELECT_VIEW
    assert update_tentative_header_state(pl, None, 5, st) == LastInvalidSelectView(5)
    trapped = LastInvalidSelectView(5)
    assert update_tentative_header_state(pl, None, 5, trapped) is None  # not sv < sv'
    assert update_tentative_header_state(pl, None, 4, trapped) is None
    assert update_tentative_header_state(pl, None, 6, trapped) == LastInvalidSelectView(6)
    off = DisableDiffusionPipelining()
    assert off.initial_tentative_header_state() is None
    assert update_tentative_header_state(off, None, object(), None) is None


# ---------------------------------------------------------------------------
# Unit.hs re-run through the real chain selection
# ---------------------------------------------------------------------------


def test_follower_switches_to_new_chain() -> None:
    """``followerSwitchesToNewChain`` (Unit.hs:129-161) with vibe's ChainSel selecting.

    ``RollBack b1``, ``AddBlock b3``, ``AddBlock b4``, whichever way the
    hash tie between ``b2`` and ``b3`` goes.
    """
    db = ChainDb()

    async def go() -> None:
        b1 = first_block(0, fork(0))
        b2 = mk_next_block(b1, 1, fork(0))
        await db.add(b1)
        await db.add(b2)
        f = await new_follower(
            db.env, lambda: db.env, None, ChainType.SelectedChain, BlockComponent.GET_BLOCK
        )
        assert await f.follower_forward([pt(b2)]) == pt(b2)
        b3 = mk_next_block(b1, 2, fork(1))
        b4 = mk_next_block(b3, 3, fork(1))
        await db.add(b3)
        await db.add(b4)
        assert db.chain() == [b1, b3, b4]
        assert await f.follower_instruction() == RollBack(pt(b1))
        assert await f.follower_instruction() == AddBlock(b3)
        assert await f.follower_instruction() == AddBlock(b4)

    run(go())


def test_ouroboros_network_4183() -> None:
    """Issue 4183 (Unit.hs:168-189) with vibe's ChainSel selecting: the follower rolls back to the EBB."""
    db = ChainDb()

    async def go() -> None:
        b1 = first_ebb(fork(0))
        b2 = mk_next_block(b1, 0, fork(0))
        b3 = mk_next_block(b2, 1, fork(1))
        b4 = mk_next_block(b2, 1, fork(0))
        for b in (b1, b2, b3, b4):
            await db.add(b)
        f = await new_follower(
            db.env, lambda: db.env, None, ChainType.SelectedChain, BlockComponent.GET_BLOCK
        )
        await f.follower_forward([pt(b1)])
        await db.add(mk_next_block(b4, 4, fork(0)))
        db.persist()
        assert db.immutable == [b1, b2]
        await db.add(mk_next_block(b3, 3, fork(1)))
        assert await f.follower_instruction() == RollBack(pt(b1))

    run(go())


# ---------------------------------------------------------------------------
# initialChainSelection (CS:115-266)
# ---------------------------------------------------------------------------


def test_initial_chain_selection_from_the_immutable_tip() -> None:
    """The best valid chain of VolatileDB successors of the ImmutableDB tip; empty VolatileDB → the tip (STOR-IV-8)."""
    db = ChainDb()
    b0 = first_block(0, fork(0))
    b1 = mk_next_block(b0, 1, fork(0))
    b2 = mk_next_block(b1, 2, fork(0))
    b3 = mk_next_block(b2, 3, fork(0))
    c3 = mk_next_block(b2, 3, fork(1, valid=False))
    for b in (b0, b1, b2, b3, c3):
        run(db.add(b))
    db.persist()
    assert db.immutable == [b0, b1]
    # Reopen: a fresh LedgerDB and cdbInvalid, the same VolatileDB.
    db.ldb = db._open_ledger_db()
    var_invalid = Var(initial_with_fingerprint({}))
    trace: list[Any] = []
    chain = run(initial_chain_selection(db.imm, db.vol, db.ldb, trace.append, db.cfg, var_invalid))
    assert chain.anchor_point() == pt(b1)
    assert [h.hash for h in chain.to_oldest_first()] == [b2.header.hash, b3.header.hash]
    # c3 is invalid but [b2, b3] wins before it is tried (equal length, then
    # the hash), or c3 is tried first and fails; b3 is selected either way.
    assert db.ldb.get_volatile_tip().ledger_state.last_applied_point == pt(b3)
    # Wipe the VolatileDB: the chain is the empty fragment at the ImmutableDB tip.
    db.vol_fs = SimHasFS()
    db.vol = db._open_vol()
    db.ldb = db._open_ledger_db()
    empty = run(
        initial_chain_selection(
            db.imm, db.vol, db.ldb, trace.append, db.cfg, Var(initial_with_fingerprint({}))
        )
    )
    assert empty.null() and empty.anchor_point() == pt(b1)
    assert empty.anchor_block_no() == 1


# ---------------------------------------------------------------------------
# switchTo (CS:884-1028)
# ---------------------------------------------------------------------------


def test_switch_to_publishes_chain_ledger_and_followers_together() -> None:
    """``switchTo``: ``cdbChain``, the LedgerDB tip and the followers' view move in one step (CS:908-959)."""
    db = ChainDb()
    b0 = first_block(0, fork(0))
    run(db.add(b0))
    ic = db.cdb.cdb_chain.read()
    assert check_internal_chain(ic) is None
    assert ic.ic_with_time.head().hwt_slot_relative_time.seconds == 0
    assert db.env.chain.head_point() == pt(b0)
    assert db.ldb.get_volatile_tip().ledger_state.last_applied_point == pt(b0)
    assert get_tip_point(db.cdb) == pt(b0)
    b1 = mk_next_block(b0, 3, fork(0))
    run(db.add(b1))
    assert db.cdb.cdb_chain.read().ic_with_time.head().hwt_slot_relative_time.seconds == 60


def test_chain_var_checks_the_internal_chain_invariant() -> None:
    """``checkInternalChain`` (Types.hs:271-292) guards every write of ``cdbChain``."""
    db = ChainDb()
    b0 = first_block(0, fork(0))
    frag = AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [b0.header])
    with pytest.raises(AssertionError, match="out of sync"):
        db.cdb.cdb_chain.write(InternalChain(frag, AnchoredFragment.empty(ANCHOR_GENESIS)))


# ---------------------------------------------------------------------------
# The queue (Types.hs:576-797) and the promises
# ---------------------------------------------------------------------------


def test_queue_starvation_membership_and_close() -> None:
    """``getChainSelMessage`` starvation edges, ``memberChainSelQueue``, ``getMaxSlotNoChainSelQueue``, ``closeChainSelQueue``."""
    q = new_chain_sel_queue(2)
    starv = Var(ChainSelStarvationEndedAt(0.0))
    trace: list[Any] = []
    b0 = first_block(4, fork(0))
    b1 = first_block(9, fork(1))

    async def go() -> None:
        events: list[Any] = []
        p0 = await add_block_to_add(events.append, q, no_punishment(), b0)
        await add_block_to_add(events.append, q, no_punishment(), b1)
        assert events[1] == AddedBlockToQueue(block_real_point(b0), FallingEdgeWith(1))
        assert events[3] == AddedBlockToQueue(block_real_point(b1), FallingEdgeWith(2))
        assert member_chain_sel_queue(q)(block_real_point(b1))
        assert get_max_slot_no_chain_sel_queue(q).slot == 9
        msg = get_chain_sel_message(trace.append, starv, q)  # not empty: no starvation
        assert trace == [] and msg.block_to_add.block_to_add == b0
        processed_chain_sel_message(q, msg)
        assert not member_chain_sel_queue(q)(block_real_point(b0))
        close_chain_sel_queue(q)
        assert len(q) == 0
        _ = p0
        # The flushed block's promise fails.

    run(go())
    # Starvation: an empty queue traces the rising edge, then the falling one with the point.
    b2 = first_block(1, fork(2))

    def feed() -> None:
        time.sleep(0.05)
        asyncio.run(add_block_to_add(lambda _e: None, q, no_punishment(), b2))

    t = threading.Thread(target=feed)
    t.start()
    msg = get_chain_sel_message(trace.append, starv, q)
    t.join()
    assert msg.block_to_add.block_to_add == b2
    assert trace[0] == ChainSelStarvationEvent(RisingEdge())
    assert trace[1] == ChainSelStarvationEvent(FallingEdgeWith(block_real_point(b2)))
    assert isinstance(starv.read(), ChainSelStarvationEndedAt)


def test_close_chain_sel_queue_fails_queued_promises() -> None:
    """``closeChainSelQueue``: ``FailedToAddBlock "Queue flushed"`` (Types.hs:747-759)."""
    q = new_chain_sel_queue(1)

    async def go() -> Any:
        p = await add_block_to_add(lambda _e: None, q, no_punishment(), first_block(0, fork(0)))
        close_chain_sel_queue(q)
        return await p.block_processed()

    assert run(go()) == FailedToAddBlock("Queue flushed")


def test_promise_var_is_filled_once() -> None:
    """``putTMVar`` once, ``tryPutTMVar`` afterwards is ``False``; readable from a thread."""
    v: PromiseVar[int] = PromiseVar()
    assert v.poll() == (False, None)
    v.put(1)
    assert not v.try_put(2)
    with pytest.raises(RuntimeError):
        v.put(3)
    assert v.read_blocking(0) == 1 and run(v.read()) == 1


def test_block_cache() -> None:
    """``BlockCache`` (BlockCache.hs:24-34)."""
    b0 = first_block(0, fork(0))
    b1 = first_block(1, fork(1))
    c = BC.cache_block(b1, BC.singleton(b0))
    assert BC.lookup(b0.header.hash, c) == b0 and c[b1.header.hash] == b1
    assert BC.lookup(b"nope", BC.empty()) is None and len(c) == 2


# ---------------------------------------------------------------------------
# mkPunishThisThread (InvalidBlockPunishment.hs:48-53)
# ---------------------------------------------------------------------------


def test_mk_punish_this_thread_kills_the_calling_thread() -> None:
    """Enacting throws ``PeerSentAnInvalidBlockException`` to the thread that made the punishment."""
    box: dict[str, Any] = {}
    ready = threading.Event()

    def peer() -> None:
        try:
            box["p"] = mk_punish_this_thread()
            ready.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                time.sleep(0.005)
            box["survived"] = True
        except PeerSentAnInvalidBlockException:
            box["killed"] = True

    t = threading.Thread(target=peer)
    t.start()
    assert ready.wait(5)
    run(box["p"].enact(Invalidity.BlockPrefix))  # from another thread
    t.join(5)
    assert box.get("killed") is True and "survived" not in box
    # A punishment made in this thread raises here at once (throwTo myThreadId).
    with pytest.raises(PeerSentAnInvalidBlockException):
        run(mk_punish_this_thread().enact(Invalidity.BlockItself))


def test_chain_selection_for_block_rechecks_after_storing() -> None:
    """``chainSelectionForBlock`` checks the immutable tip and ``cdbInvalid`` again (CS:649-662).

    Between storing a block and selecting, the ImmutableDB may have moved on
    or the block may have been found invalid; both stop chain selection, the
    second with ``BlockItself``.
    """
    from vibe.cardano.storage.chain_db import chain_sel as CS

    db = ChainDb(k=1)
    chain = [first_block(0, fork(0))]
    for s in (1, 2):
        chain.append(mk_next_block(chain[-1], s, fork(0)))
    for b in chain:
        run(db.add(b))
    old = mk_next_block(chain[0], 4, fork(5))  # block number 1, the immutable tip's
    db.vol.put_block(old)
    p = Punish()
    run(CS.chain_selection_for_block(db.cdb, BC.singleton(old), old.header, p))
    assert db.add_block_events()[-1] == IgnoreBlockOlderThanImmTip(block_real_point(old))
    new = mk_next_block(chain[-1], 3, fork(0))
    db.vol.put_block(new)
    info = InvalidBlockInfo("found invalid", 3)
    db.cdb.cdb_invalid.write(initial_with_fingerprint({new.header.hash: info}))
    run(CS.chain_selection_for_block(db.cdb, BC.singleton(new), new.header, p))
    assert db.add_block_events()[-1] == IgnoreInvalidBlock(block_real_point(new), "found invalid")
    assert p.enacted == [Invalidity.BlockItself]
    assert db.chain() == chain


def test_chain_sel_sync_takes_add_block_messages_only() -> None:
    """``ChainSelReprocessLoEBlocks`` and ``ChainSelAddPerasCert`` are not ported (plan §7.2)."""
    with pytest.raises(TypeError, match="ChainSelAddBlock"):
        run(chain_sel_sync(ChainDb().cdb, object()))  # type: ignore[arg-type]
