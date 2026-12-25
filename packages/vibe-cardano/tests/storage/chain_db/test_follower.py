"""ChainDB followers (m7.6.5b): Haskell's unit cases and every branch of ``Impl/Follower.hs``.

The four cases of Haskell's ``Test.Ouroboros.Storage.ChainDB.Unit``
(vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/ChainDB/Unit.hs,
cited as ``Unit.hs``) check what Haskell states: the first instruction on an
empty ChainDB (:120-125), the switch to a fork (:127-165), issue 4183
(:172-193) and issue 3999 (:195-243, an iterator case). They run with
``k = 2`` and ``simpleChunkInfo 100`` (Unit.hs:379-380) and the minimal
ChainDB arguments' four blocks per VolatileDB file
(``Test/Util/ChainDB.hs:119``), over vibe's real ImmutableDB and VolatileDB.

The ChainDB around the followers is driven as Haskell's is: ``select`` is
``ChainSel.switchTo``'s follower part (``Diff.apply``, then ``fhSwitchFork``
with ``anchorNewest rollback`` of the old chain when the rollback is
positive, ChainSel.hs:946-957), and ``persist`` is
``Background.copyToImmutableDB`` (Background.hs:161-230): copy all but the
newest ``k`` headers' blocks and drop them from the fragment. Where a unit
case leaves the choice between two equally long chains to the hash
tie-break (``BftWithEBBsTiebreakerView``, TestBlock.hs:509-538), both
outcomes are run: Haskell's stated result holds for either.

The branch tests after them cite the ``Follower.hs`` lines they reach. The
pass-3 trace replay (tests/conformance/storage/test_chaindb_follower_traces.py)
checks the same code against Haskell's own ChainDB model.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import ORIGIN, AddBlock, Point, RollBack
from vibe.cardano.storage.chain_db import chain_diff
from vibe.cardano.storage.chain_db.api import (
    ChainDbMissingBlock,
    ClosedDBError,
    ClosedFollowerError,
)
from vibe.cardano.storage.chain_db.follower import ChainType, traverse_follower
from vibe.cardano.storage.chain_db.follower_impl import (
    FOLLOWER_INIT,
    NEW_FOLLOWER,
    FollowerEnv,
    FollowerInImmutableDB,
    FollowerInMem,
    FollowerNewImmIterator,
    FollowerNoLongerInMem,
    FollowerSwitchToMem,
    RollBackTo,
    RollForwardFrom,
    close_all_followers,
    follower_roll_state_point,
    get_any_block_component,
    get_any_known_block_component,
    new_follower,
    notify_switch_fork,
    switch_fork,
)
from vibe.cardano.storage.chain_db.iterator import (
    IteratorBlockGCed,
    IteratorExhausted,
    IteratorResult,
)
from vibe.cardano.storage.chain_db.iterator_impl import IteratorEnv, new_iterator
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    GetApply,
    GetPure,
    StreamFromInclusive,
    StreamToInclusive,
    stream_after_known_point,
)
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.chain_db_test_block import (
    ImmTestBlockCodec,
    TestBlock,
    TestBody,
    TestHeader,
    VolTestBlockCodec,
    block_real_point,
    encode_test_block,
    encode_test_header,
    first_block,
    first_ebb,
    mk_next_block,
    test_block_is_valid,
)
from vibe.cardano.testing.fakes.fs import SimHasFS

GET_BLOCK = BlockComponent.GET_BLOCK
#: ``k`` of the unit tests (Unit.hs:380).
K = 2


def fork(i: int) -> TestBody:
    """``fork i = TestBody i True Nothing`` (Unit.hs:139, :180)."""
    return TestBody(i, True)


def pt(b: TestBlock) -> Point:
    """``blockPoint``."""
    return Point(slot=b.header.slot, hash=b.header.hash)


def _unnest(hdr: TestHeader) -> tuple[object, bytes]:
    """``unnest`` and ``encodeDiskDep`` of ``TestBlock`` (TestBlock.hs:862-880): trivial context."""
    return "CtxtTestBlock", encode_test_header(hdr)


class Db:
    """The parts of a ChainDB the followers see, over vibe's real ImmutableDB and VolatileDB."""

    def __init__(self, chunk: int = 100, blocks_per_file: int = 4) -> None:
        self.imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=SimHasFS(),
                chunk_info=simple_chunk_info(chunk),
                codec_config=ImmTestBlockCodec(),
                check_integrity=test_block_is_valid,
                spawn=lambda _fn: None,
            )
        )
        self.vol = open_volatile_db(
            VolatileDbArgs(
                check_integrity=test_block_is_valid,
                codec=VolTestBlockCodec(),
                has_fs=SimHasFS(),
                max_blocks_per_file=mk_blocks_per_file(blocks_per_file),
            )
        )
        self.trace: list[object] = []
        self.env: FollowerEnv[TestBlock, TestHeader] = FollowerEnv(
            self.imm, self.vol, unnest=_unnest, tracer=self.trace.append
        )
        self.it_env = IteratorEnv(self.imm, self.vol)
        self.is_open = True
        self.immutable: list[TestBlock] = []
        self.blocks: dict[bytes, TestBlock] = {}

    def get_env(self) -> FollowerEnv[TestBlock, TestHeader]:
        """``getEnv``: ``ClosedDBError`` once closed."""
        if not self.is_open:
            raise ClosedDBError()
        return self.env

    def add(self, *blocks: TestBlock) -> None:
        for b in blocks:
            self.blocks[b.header.hash] = b
            self.vol.put_block(b)

    def select(self, *chain: TestBlock) -> None:
        """Switch to ``chain`` (from genesis), as ``switchTo`` does (ChainSel.hs:903-958)."""
        n = len(self.immutable)
        assert list(chain[:n]) == self.immutable
        anchor = ANCHOR_GENESIS if n == 0 else anchor_from_block(self.immutable[-1])
        new = AnchoredFragment.from_oldest_first(anchor, [b.header for b in chain[n:]])
        with self.env.lock:
            cur = self.env.chain
            d = chain_diff.diff(cur, new)
            if d.get_rollback > 0:
                notify_switch_fork(self.env, cur.anchor_newest(d.get_rollback))
            applied = chain_diff.apply(cur, d)
            assert applied is not None
            self.env.write_chain(applied)

    def persist(self, gc: bool = False) -> None:
        """``copyToImmutableDB`` (Background.hs:161-230), then ``garbageCollect`` if ``gc``."""
        cur = self.env.chain
        to_copy = cur.to_oldest_first()[: max(0, cur.length() - K)]
        for hdr in to_copy:
            blk = self.blocks[hdr.hash]
            self.imm.append_block(blk)
            self.immutable.append(blk)
            with self.env.lock:
                # ``removeFromChain``: drop the copied header from the fragment.
                rest = self.env.chain.to_oldest_first()[1:]
                self.env.write_chain(
                    AnchoredFragment.from_oldest_first(anchor_from_block(hdr), rest)
                )
        if gc and self.immutable:
            self.vol.garbage_collect(self.immutable[-1].header.slot)

    async def follower(
        self, chain_type: ChainType = ChainType.SelectedChain, component: Any = GET_BLOCK
    ) -> Any:
        return await new_follower(self.env, self.get_env, None, chain_type, component)


# ---------------------------------------------------------------------------
# Unit.hs
# ---------------------------------------------------------------------------


async def test_follower_instruction_on_empty_chain() -> None:
    """``followerInstructionOnEmptyChain`` (Unit.hs:120-125): the first instruction is ``Just``.

    It is the rollback to genesis of the initial state (``FollowerInit``,
    Follower.hs:243-244, :287-290).
    """
    db = Db()
    f = await db.follower()
    instr = await f.follower_instruction()
    assert instr is not None
    assert instr == RollBack(ORIGIN)


@pytest.mark.parametrize("b3_wins_tie", [False, True])
async def test_follower_switches_to_new_chain(b3_wins_tie: bool) -> None:
    """``followerSwitchesToNewChain`` (Unit.hs:127-165)::

        G --- b1 --- b2
               \\
                \\--- b3 -- b4

    Forwarded to ``b2``, then the chain moves to ``[b1, b3, b4]``: the
    instructions are ``RollBack b1``, ``AddBlock b3``, ``AddBlock b4``.
    ``b3`` ties with ``b2`` (both block 1); whether the hash tie-break
    switches at ``b3`` or only at ``b4`` the result is the same.
    """
    db = Db()
    b1 = first_block(0, fork(0))
    b2 = mk_next_block(b1, 1, fork(0))
    db.add(b1)
    db.select(b1)
    db.add(b2)
    db.select(b1, b2)
    f = await db.follower()
    assert await f.follower_forward([pt(b2)]) == pt(b2)
    b3 = mk_next_block(b1, 2, fork(1))
    db.add(b3)
    if b3_wins_tie:
        db.select(b1, b3)
    b4 = mk_next_block(b3, 3, fork(1))
    db.add(b4)
    db.select(b1, b3, b4)
    assert await f.follower_instruction() == RollBack(pt(b1))
    assert await f.follower_instruction() == AddBlock(b3)
    assert await f.follower_instruction() == AddBlock(b4)


@pytest.mark.parametrize("b4_wins_tie", [False, True])
@pytest.mark.parametrize("b6_wins_tie", [False, True])
async def test_ouroboros_network_4183(b4_wins_tie: bool, b6_wins_tie: bool) -> None:
    """Issue 4183 (Unit.hs:172-193): an EBB and a block share slot 0.

    The follower is forwarded to the EBB ``b1``, ``b1`` and ``b2`` are
    copied to the ImmutableDB, and a fork is added; the next instruction is
    ``RollBack b1`` (from the ImmutableDB, Follower.hs:273-290). ``b4`` ties
    with ``b3`` and ``b6`` with ``b5``; every tie-break outcome is run.
    """
    db = Db()
    b1 = first_ebb(fork(0))
    b2 = mk_next_block(b1, 0, fork(0))
    b3 = mk_next_block(b2, 1, fork(1))
    b4 = mk_next_block(b2, 1, fork(0))
    db.add(b1)
    db.select(b1)
    db.add(b2)
    db.select(b1, b2)
    db.add(b3)
    db.select(b1, b2, b3)
    db.add(b4)
    if b4_wins_tie:
        db.select(b1, b2, b4)
    f = await db.follower()
    assert await f.follower_forward([pt(b1)]) == pt(b1)
    b5 = mk_next_block(b4, 4, fork(0))
    db.add(b5)
    db.select(b1, b2, b4, b5)
    db.persist()
    assert db.immutable == [b1, b2]
    b6 = mk_next_block(b3, 3, fork(1))
    db.add(b6)
    if b6_wins_tie:
        db.select(b1, b2, b3, b6)
    assert await f.follower_instruction() == RollBack(pt(b1))


def _tag(res: Any) -> tuple[Any, ...]:
    if isinstance(res, IteratorExhausted):
        return ("Exhausted",)
    if isinstance(res, IteratorBlockGCed):
        return ("GCed", res.point)
    assert isinstance(res, IteratorResult)
    return ("Result", res.value)


async def test_ouroboros_network_3999() -> None:
    """Issue 3999 (Unit.hs:195-243): an iterator over a fork that is garbage-collected.

    ``b1`` is on the current chain and always streamed; the rest of the
    dead fork gives one of Haskell's three outcomes (Unit.hs:220-236). With
    four blocks per VolatileDB file the first file holds ``b1..b4``, all
    before the GC slot, so the implementation's outcome is the first one.
    """
    db = Db()
    b1 = first_block(0, fork(1))
    b2 = mk_next_block(b1, 1, fork(1))
    b3 = mk_next_block(b2, 2, fork(1))
    db.add(b1, b2, b3)
    db.select(b1, b2, b3)
    it = await new_iterator(
        db.it_env,
        lambda: db.it_env,
        None,
        GET_BLOCK,
        StreamFromInclusive(block_real_point(b1)),
        StreamToInclusive(block_real_point(b3)),
    )
    b4 = mk_next_block(b1, 3, fork(2))
    b5 = mk_next_block(b4, 4, fork(2))
    b6 = mk_next_block(b5, 5, fork(2))
    b7 = mk_next_block(b6, 6, fork(2))
    db.add(b4, b5, b6, b7)
    db.select(b1, b4, b5, b6, b7)
    db.persist(gc=True)
    assert db.immutable == [b1, b4, b5]
    assert await it.iterator_next() == IteratorResult(b1)
    actual = [_tag(await it.iterator_next()), _tag(await it.iterator_next())]
    gced = ("GCed", block_real_point(b2))
    options = [
        [gced, ("Exhausted",)],
        [gced, gced],
        [("Result", b2), ("Result", b3)],
    ]
    assert actual in options
    assert actual == options[0]


# ---------------------------------------------------------------------------
# Branches of Follower.hs
# ---------------------------------------------------------------------------


def _chain(n: int, slot0: int = 0) -> list[TestBlock]:
    out = [first_block(slot0, fork(0))]
    for i in range(1, n):
        out.append(mk_next_block(out[-1], slot0 + i, fork(0)))
    return out


async def _db_with(chain: list[TestBlock], persist: bool = False) -> Db:
    db = Db()
    db.add(*chain)
    db.select(*chain)
    if persist:
        db.persist()
    return db


async def test_new_follower_keys_trace_and_handle() -> None:
    """``newFollower`` (Follower.hs:92-129): consecutive keys, a handle per follower, ``NewFollower`` traced."""
    db = await _db_with(_chain(1))
    f0 = await db.follower()
    f1 = await db.follower(ChainType.TentativeChain)
    assert sorted(k.key for k in db.env.followers) == [0, 1]
    assert [h.chain_type for h in db.env.followers.values()] == [
        ChainType.SelectedChain,
        ChainType.TentativeChain,
    ]
    assert db.trace == [NEW_FOLLOWER, NEW_FOLLOWER]
    assert f0._state is FOLLOWER_INIT and f1._state is FOLLOWER_INIT


async def test_closed_db_and_closed_follower_errors() -> None:
    """``getFollower`` (Follower.hs:58-75) and ``close`` (:175-187).

    A closed follower raises ``ClosedFollowerError``; closing twice is fine;
    a closed DB raises ``ClosedDBError``, also from ``follower_close``.
    """
    db = await _db_with(_chain(1))
    f = await db.follower()
    await f.follower_close()
    await f.follower_close()
    assert db.env.followers == {}
    with pytest.raises(ClosedFollowerError):
        await f.follower_instruction()
    with pytest.raises(ClosedFollowerError):
        await f.follower_instruction_blocking()
    with pytest.raises(ClosedFollowerError):
        await f.follower_forward([ORIGIN])
    g = await db.follower()
    db.is_open = False
    for call in (
        g.follower_instruction(),
        g.follower_instruction_blocking(),
        g.follower_forward([ORIGIN]),
        g.follower_close(),
    ):
        with pytest.raises(ClosedDBError):
            await call


async def test_close_releases_immutable_iterator() -> None:
    """``closeFollowerState`` (Follower.hs:191-197): closing a follower in the ImmutableDB closes its iterator."""
    chain = _chain(4)
    db = await _db_with(chain, persist=True)
    f = await db.follower()
    assert await f.follower_instruction() == RollBack(ORIGIN)
    st = f._state
    assert isinstance(st, FollowerInImmutableDB)
    assert st.immutable_iterator.has_next() is not None
    await f.follower_close()
    assert st.immutable_iterator.has_next() is None


async def test_close_all_followers() -> None:
    """``closeAllFollowers`` (Follower.hs:567-576): empties the map, then each ``fhClose``."""
    chain = _chain(4)
    db = await _db_with(chain, persist=True)
    f = await db.follower()
    g = await db.follower()
    await f.follower_instruction()
    st = f._state
    assert isinstance(st, FollowerInImmutableDB)
    close_all_followers(db.env)
    assert db.env.followers == {}
    assert st.immutable_iterator.has_next() is None
    with pytest.raises(ClosedFollowerError):
        await g.follower_instruction()


async def test_in_memory_instructions_and_tip() -> None:
    """``instructionSTM`` (Follower.hs:418-442): roll back, then each successor, ``Nothing`` at the tip."""
    chain = _chain(2)
    db = await _db_with(chain)
    f = await db.follower()
    assert await f.follower_forward([ORIGIN]) == ORIGIN
    assert f._state == FollowerInMem(RollBackTo(ORIGIN))
    assert await f.follower_instruction() == RollBack(ORIGIN)
    assert f._state == FollowerInMem(RollForwardFrom(ORIGIN))
    assert await f.follower_instruction() == AddBlock(chain[0])
    assert await f.follower_instruction() == AddBlock(chain[1])
    assert f._state == FollowerInMem(RollForwardFrom(pt(chain[1])))
    assert await f.follower_instruction() is None
    assert db.trace == [NEW_FOLLOWER]


async def test_blocking_instruction_waits_for_the_chain() -> None:
    """``followerInstructionBlocking`` (Follower.hs:153-157): ``blockUntilJust`` retries when the chain grows."""
    chain = _chain(2)
    db = await _db_with(chain[:1])
    f = await db.follower()
    await f.follower_forward([pt(chain[0])])
    assert await f.follower_instruction_blocking() == RollBack(pt(chain[0]))
    task = asyncio.ensure_future(f.follower_instruction_blocking())
    await asyncio.sleep(0.01)
    assert not task.done()
    db.add(chain[1])
    db.select(*chain)
    assert await asyncio.wait_for(task, 5) == AddBlock(chain[1])


async def test_tentative_chain_follower_sees_tentative_header() -> None:
    """``getCurrentChainByType`` (Follower.hs:293-300): only ``TentativeChain`` appends ``cdbTentativeHeader``."""
    chain = _chain(2)
    db = await _db_with(chain[:1])
    db.add(chain[1])
    db.env.write_tentative_header(chain[1].header)
    sel = await db.follower(ChainType.SelectedChain)
    ten = await db.follower(ChainType.TentativeChain)
    for f in (sel, ten):
        await f.follower_forward([pt(chain[0])])
        assert await f.follower_instruction() == RollBack(pt(chain[0]))
    assert await sel.follower_instruction() is None
    assert await ten.follower_instruction() == AddBlock(chain[1])


async def test_tentative_blocking_follower_wakes_on_tentative_header() -> None:
    """``blockUntilJust`` reads ``cdbTentativeHeader`` too (Follower.hs:153-157, :293-300)."""
    chain = _chain(2)
    db = await _db_with(chain[:1])
    db.add(chain[1])
    f = await db.follower(ChainType.TentativeChain)
    await f.follower_forward([pt(chain[0])])
    await f.follower_instruction()
    task = asyncio.ensure_future(f.follower_instruction_blocking())
    await asyncio.sleep(0.01)
    assert not task.done()
    db.env.write_tentative_header(chain[1].header)
    assert await asyncio.wait_for(task, 5) == AddBlock(chain[1])


async def test_stream_from_immutable_db_then_switch_to_memory() -> None:
    """``instructionHelper`` and ``rollForwardImmutableDB`` (Follower.hs:213-291, :358-415).

    From genesis the follower streams the copied blocks from the ImmutableDB,
    and at its tip moves to the fragment (``FollowerSwitchToMem``).
    """
    chain = _chain(4)
    db = await _db_with(chain, persist=True)
    assert db.immutable == chain[:2]
    f = await db.follower()
    assert await f.follower_instruction() == RollBack(ORIGIN)
    assert db.trace[1:] == [FollowerNoLongerInMem(RollBackTo(ORIGIN))]
    assert isinstance(f._state, FollowerInImmutableDB)
    assert await f.follower_instruction() == AddBlock(chain[0])
    assert await f.follower_instruction() == AddBlock(chain[1])
    assert f._state.roll_state == RollForwardFrom(pt(chain[1]))
    assert await f.follower_instruction() == AddBlock(chain[2])
    assert db.trace[2:] == [FollowerSwitchToMem(pt(chain[1]), chain[1].header.slot)]
    assert f._state == FollowerInMem(RollForwardFrom(pt(chain[2])))
    assert await f.follower_instruction() == AddBlock(chain[3])
    assert await f.follower_instruction() is None


async def test_switch_to_memory_at_tip_without_successor() -> None:
    """``rollForwardImmutableDB`` at the tip with nothing in memory: ``Nothing`` (Follower.hs:386-396, :424-427).

    ``instructionSTM`` writes no state when it returns ``Nothing``, so the
    follower stays in ``FollowerInImmutableDB`` with its exhausted iterator
    and tries the switch again on the next call.
    """
    chain = _chain(3)
    db = await _db_with(chain)
    # Copy everything (``k = 0`` for this test) so that the fragment is empty.
    for b in chain:
        db.imm.append_block(b)
        db.immutable.append(b)
    db.env.write_chain(AnchoredFragment.empty(anchor_from_block(chain[-1])))
    f = await db.follower()
    await f.follower_forward([pt(chain[1])])
    assert f._state.roll_state == RollBackTo(pt(chain[1]))
    assert await f.follower_instruction() == RollBack(pt(chain[1]))
    assert await f.follower_instruction() == AddBlock(chain[2])
    assert await f.follower_instruction() is None
    st = f._state
    assert isinstance(st, FollowerInImmutableDB)
    assert st.roll_state == RollForwardFrom(pt(chain[2]))
    switch = FollowerSwitchToMem(pt(chain[2]), chain[2].header.slot)
    assert db.trace[-1] == switch
    assert await f.follower_instruction() is None
    assert db.trace[-2:] == [switch, switch]
    nxt = mk_next_block(chain[2], 3, fork(0))
    db.add(nxt)
    db.select(*chain, nxt)
    assert await f.follower_instruction() == AddBlock(nxt)
    assert f._state == FollowerInMem(RollForwardFrom(pt(nxt)))


async def test_new_imm_iterator_when_immutable_db_grew() -> None:
    """``rollForwardImmutableDB``'s ``FollowerNewImmIterator`` (Follower.hs:397-415): the ImmutableDB grew."""
    chain = _chain(6)
    db = await _db_with(chain[:4], persist=True)
    f = await db.follower()
    assert await f.follower_instruction() == RollBack(ORIGIN)
    assert await f.follower_instruction() == AddBlock(chain[0])
    assert await f.follower_instruction() == AddBlock(chain[1])
    db.add(*chain[4:])
    db.select(*chain)
    db.persist()
    assert db.immutable == chain[:4]
    assert await f.follower_instruction() == AddBlock(chain[2])
    assert db.trace[-1] == FollowerNewImmIterator(pt(chain[1]), chain[3].header.slot)
    assert await f.follower_instruction() == AddBlock(chain[3])
    assert await f.follower_instruction() == AddBlock(chain[4])
    assert isinstance(f._state, FollowerInMem)


async def test_new_imm_iterator_when_regular_block_follows_ebb() -> None:
    """``rollForwardImmutableDB``'s ``EQ`` case with another tip (Follower.hs:397-404): an EBB was the tip."""
    ebb = first_ebb(fork(0))
    b1 = mk_next_block(ebb, 0, fork(0))
    b2 = mk_next_block(b1, 1, fork(0))
    b3 = mk_next_block(b2, 2, fork(0))
    db = Db()
    db.add(ebb, b1, b2, b3)
    db.select(ebb)
    db.imm.append_block(ebb)
    db.immutable.append(ebb)
    db.env.write_chain(AnchoredFragment.empty(anchor_from_block(ebb)))
    f = await db.follower()
    assert await f.follower_instruction() == RollBack(ORIGIN)
    # The iterator opened at genesis ends at the EBB; then b1 (same slot) is copied.
    db.select(ebb, b1, b2, b3)
    db.persist()
    assert db.immutable == [ebb, b1]
    assert await f.follower_instruction() == AddBlock(ebb)
    assert await f.follower_instruction() == AddBlock(b1)
    assert FollowerNewImmIterator(pt(ebb), 0) in db.trace
    assert await f.follower_instruction() == AddBlock(b2)


async def test_streamed_beyond_immutable_tip_is_an_error() -> None:
    """``rollForwardImmutableDB``'s ``GT`` case (Follower.hs:376-379): ``error``."""
    chain = _chain(3)
    db = await _db_with(chain, persist=True)
    f = await db.follower()
    await f.follower_instruction()
    imm_it = stream_after_known_point(db.imm, GetPure(None), ORIGIN)
    imm_it.close()
    # A state no Haskell run reaches: rolling forward from a point after the tip.
    f._state = FollowerInImmutableDB(RollForwardFrom(pt(chain[2])), imm_it)
    with pytest.raises(RuntimeError, match="beyond tip of the ImmutableDB"):
        await f.follower_instruction()


async def test_in_memory_point_moved_to_immutable_db() -> None:
    """``instructionHelper``'s ``otherwise`` (Follower.hs:259-265): the point left the fragment."""
    chain = _chain(5)
    db = await _db_with(chain)
    f = await db.follower()
    await f.follower_forward([pt(chain[0])])
    assert await f.follower_instruction() == RollBack(pt(chain[0]))
    db.persist()
    assert db.immutable == chain[:3]
    assert await f.follower_instruction() == AddBlock(chain[1])
    assert FollowerNoLongerInMem(RollForwardFrom(pt(chain[0]))) in db.trace
    assert await f.follower_instruction() == AddBlock(chain[2])
    assert await f.follower_instruction() == AddBlock(chain[3])


async def test_forward_branches() -> None:
    """``forward`` (Follower.hs:444-538): each case of ``checkIfPointOnChain``."""
    chain = _chain(5)
    db = await _db_with(chain, persist=True)
    assert db.immutable == chain[:3]
    other = mk_next_block(chain[0], 7, fork(3))
    f = await db.follower()
    # FollowerInit and genesis: no change (:478-483).
    assert await f.follower_forward([ORIGIN]) == ORIGIN
    assert f._state is FOLLOWER_INIT
    # No offered point is on the chain: Nothing (findM).
    assert await f.follower_forward([pt(other), Point(slot=99, hash=b"\x00" * 32)]) is None
    assert f._state is FOLLOWER_INIT
    # The first point on the chain wins; in the ImmutableDB: a new iterator (:510-523).
    assert await f.follower_forward([pt(other), pt(chain[1]), pt(chain[0])]) == pt(chain[1])
    st = f._state
    assert isinstance(st, FollowerInImmutableDB) and st.roll_state == RollBackTo(pt(chain[1]))
    # Already rolling back to it: the same iterator (:484-490).
    assert await f.follower_forward([pt(chain[1])]) == pt(chain[1])
    assert f._state is st
    # Rolling forward from it: the same iterator, now rolling back (:491-501).
    assert await f.follower_instruction() == RollBack(pt(chain[1]))
    it = f._state.immutable_iterator
    assert f._state.roll_state == RollForwardFrom(pt(chain[1]))
    assert await f.follower_forward([pt(chain[1])]) == pt(chain[1])
    assert f._state == FollowerInImmutableDB(RollBackTo(pt(chain[1])), it)
    # Another ImmutableDB point: the old iterator is closed (updateState, :530-538).
    assert await f.follower_forward([pt(chain[0])]) == pt(chain[0])
    assert it.has_next() is None
    it0 = f._state.immutable_iterator
    # Genesis from another state: FollowerInit, old iterator closed (:503-508).
    assert await f.follower_forward([ORIGIN]) == ORIGIN
    assert f._state is FOLLOWER_INIT
    assert it0.has_next() is None
    # In the fragment (its anchor counts): FollowerInMem (RollBackTo pt) (:468-472).
    assert await f.follower_forward([pt(chain[2])]) == pt(chain[2])
    assert f._state == FollowerInMem(RollBackTo(pt(chain[2])))
    assert await f.follower_forward([pt(chain[4])]) == pt(chain[4])
    assert f._state == FollowerInMem(RollBackTo(pt(chain[4])))
    # From memory into the ImmutableDB.
    assert await f.follower_forward([pt(chain[0])]) == pt(chain[0])
    it1 = f._state.immutable_iterator
    # From the ImmutableDB into memory: the iterator is closed.
    assert await f.follower_forward([pt(chain[3])]) == pt(chain[3])
    assert it1.has_next() is None
    # A point not on the chain from FollowerInMem: an ImmutableDB lookup that fails.
    assert await f.follower_forward([pt(other)]) is None
    assert f._state == FollowerInMem(RollBackTo(pt(chain[3])))


def test_switch_fork_branches() -> None:
    """``switchFork`` (Follower.hs:543-564): only in-memory states on the old suffix move."""
    chain = _chain(4)
    hdrs = [b.header for b in chain]
    old_suffix = AnchoredFragment.from_oldest_first(anchor_from_block(chain[1]), hdrs[2:])
    ipoint = pt(chain[1])
    on, anchor, off = pt(chain[3]), pt(chain[1]), pt(chain[0])
    for rs in (RollBackTo(on), RollForwardFrom(on)):
        assert switch_fork(old_suffix, FollowerInMem(rs)) == FollowerInMem(RollBackTo(ipoint))
    for rs in (RollBackTo(anchor), RollForwardFrom(anchor), RollBackTo(off), RollForwardFrom(off)):
        assert switch_fork(old_suffix, FollowerInMem(rs)) == FollowerInMem(rs)
    assert switch_fork(old_suffix, FOLLOWER_INIT) is FOLLOWER_INIT
    st = FollowerInImmutableDB(RollBackTo(on), None)  # type: ignore[arg-type]
    assert switch_fork(old_suffix, st) is st
    assert follower_roll_state_point(RollForwardFrom(on)) == on


async def test_fork_switch_rolls_back_in_memory_followers() -> None:
    """``fhSwitchFork`` via ``switchTo`` (ChainSel.hs:946-957, Follower.hs:127-128)."""
    chain = _chain(3)
    db = await _db_with(chain)
    f = await db.follower()
    await f.follower_forward([pt(chain[2])])
    alt = mk_next_block(chain[0], 5, fork(1))
    alt2 = mk_next_block(alt, 6, fork(1))
    alt3 = mk_next_block(alt2, 7, fork(1))
    db.add(alt, alt2, alt3)
    db.select(chain[0], alt, alt2, alt3)
    assert f._state == FollowerInMem(RollBackTo(pt(chain[0])))
    assert await f.follower_instruction() == RollBack(pt(chain[0]))
    assert await f.follower_instruction() == AddBlock(alt)


async def test_fork_switch_keeps_follower_at_the_intersection() -> None:
    """A follower rolling forward from the intersection is not rolled back again.

    ``switchFork`` moves a follower only if ``isOnOldSuffix pt``, which is
    ``AF.pointOnFragment pt oldSuffix`` (Follower.hs:556-559, :564): the
    anchor of ``oldSuffix`` (the intersection) does not count, "ignoring the
    anchor" (:552-555). The follower is forwarded to ``b1`` and has sent
    ``RollBack b1``, so it is at ``FollowerInMem (RollForwardFrom b1)``
    (``instructionSTM``); the chain then switches from ``[b0, b1, b2]`` to
    ``[b0, b1, b3, b4]``, whose old suffix is ``b2`` anchored at ``b1``. The
    state is unchanged and the next instruction is ``AddBlock b3``; counting
    the anchor (``withinFragmentBounds``) would send ``RollBack b1`` twice.
    """
    chain = _chain(3)
    b0, b1, b2 = chain
    db = await _db_with(chain)
    f = await db.follower()
    assert await f.follower_forward([pt(b1)]) == pt(b1)
    assert await f.follower_instruction() == RollBack(pt(b1))
    assert f._state == FollowerInMem(RollForwardFrom(pt(b1)))
    b3 = mk_next_block(b1, 5, fork(1))
    b4 = mk_next_block(b3, 6, fork(1))
    db.add(b3, b4)
    db.select(b0, b1, b3, b4)
    assert db.env.chain.point_on_fragment(pt(b3)) and not db.env.chain.point_on_fragment(pt(b2))
    assert f._state == FollowerInMem(RollForwardFrom(pt(b1)))
    assert await f.follower_instruction() == AddBlock(b3)
    assert await f.follower_instruction() == AddBlock(b4)


def _all_components() -> Any:
    """Haskell's ``allComponents`` (StateMachine.hs:347-378), as a tuple."""
    comps = [
        BlockComponent.GET_VERIFIED_BLOCK,
        BlockComponent.GET_BLOCK,
        BlockComponent.GET_HEADER,
        BlockComponent.GET_RAW_BLOCK,
        BlockComponent.GET_RAW_HEADER,
        BlockComponent.GET_HASH,
        BlockComponent.GET_SLOT,
        BlockComponent.GET_IS_EBB,
        BlockComponent.GET_BLOCK_SIZE,
        BlockComponent.GET_HEADER_SIZE,
        BlockComponent.GET_NESTED_CTXT,
    ]
    spec: Any = GetPure(())
    for c in comps:
        spec = GetApply(GetApply(GetPure(lambda acc: lambda x: (*acc, x)), spec), c)
    return spec


async def test_components_in_memory_match_the_immutable_db() -> None:
    """``getBlockComponentFromHeader`` (Follower.hs:313-348): the in-memory components equal the stored ones.

    The raw header is the header's own serialisation, the bytes inside the
    stored block.
    """
    # An EBB and four regular blocks, the first in the EBB's slot.
    chain = [first_ebb(fork(0))]
    for slot in (0, 1, 2, 3):
        chain.append(mk_next_block(chain[-1], slot, fork(0)))
    db = await _db_with(chain, persist=True)
    assert db.immutable == chain[:3]
    f = await db.follower(component=_all_components())
    got = []
    while (u := await f.follower_instruction()) is not None:
        got.append(u)
    assert got[0] == RollBack(ORIGIN)
    comps = [u.block for u in got[1:]]
    assert [c[1] for c in comps] == chain
    for blk, c in zip(chain, comps, strict=True):
        raw = encode_test_block(blk)
        hdr = encode_test_header(blk.header)
        assert c == (
            blk,
            blk,
            blk.header,
            raw,
            hdr,
            blk.header.hash,
            blk.header.slot,
            blk.header.is_ebb,
            len(raw),
            len(hdr),
            "CtxtTestBlock",
        )
    # Two from the ImmutableDB, then in memory after the switch.
    assert isinstance(f._state, FollowerInMem)


async def test_get_any_block_component() -> None:
    """``getAnyBlockComponent`` / ``getAnyKnownBlockComponent`` (Query.hs:555-626)."""
    chain = _chain(6)
    db = await _db_with(chain, persist=True)
    assert db.immutable == chain[:4]
    # The first VolatileDB file holds blocks 0-3, all before slot 4.
    db.vol.garbage_collect(chain[4].header.slot)
    rp = lambda b: RealPoint(b.header.slot, b.header.hash)  # noqa: E731
    # In the VolatileDB.
    assert get_any_block_component(db.imm, db.vol, GET_BLOCK, rp(chain[5])) == chain[5]
    # Only in the ImmutableDB (garbage-collected from the VolatileDB).
    assert db.vol.get_block_component(GET_BLOCK, chain[0].header.hash) is None
    assert get_any_block_component(db.imm, db.vol, GET_BLOCK, rp(chain[0])) == chain[0]
    # After the ImmutableDB tip and not in the VolatileDB: Nothing.
    missing = RealPoint(50, b"\x01" * 32)
    assert get_any_block_component(db.imm, db.vol, GET_BLOCK, missing) is None
    # At or before the tip with the wrong hash: the ImmutableDB says it is missing.
    assert get_any_block_component(db.imm, db.vol, GET_BLOCK, RealPoint(0, b"\x02" * 32)) is None
    with pytest.raises(ChainDbMissingBlock):
        get_any_known_block_component(db.imm, db.vol, GET_BLOCK, missing)
    empty = Db()
    assert get_any_block_component(empty.imm, empty.vol, GET_BLOCK, missing) is None


async def test_traverse_follower() -> None:
    """``traverseFollower`` (ChainDB/API.hs:1031-1043): ``f`` on each ``AddBlock``."""
    chain = _chain(2)
    db = await _db_with(chain)
    f = await db.follower()

    async def slot_of(b: TestBlock) -> int:
        return b.header.slot

    t = traverse_follower(slot_of, f)
    assert await t.follower_forward([ORIGIN]) == ORIGIN
    assert await t.follower_instruction() == RollBack(ORIGIN)
    assert await t.follower_instruction_blocking() == AddBlock(0)
    assert await t.follower_instruction() == AddBlock(1)
    assert await t.follower_instruction() is None
    await t.follower_close()
    assert db.env.followers == {}


async def test_singletons_default_tracer_and_bad_component() -> None:
    """The nullary states and events are singletons; the default tracer drops events."""
    from vibe.cardano.storage.chain_db.follower_impl import FollowerInit, NewFollower

    assert FollowerInit() is FOLLOWER_INIT and repr(FOLLOWER_INIT) == "FollowerInit"
    assert NewFollower() is NEW_FOLLOWER and repr(NEW_FOLLOWER) == "NewFollower"
    chain = _chain(1)
    db = await _db_with(chain)
    env = FollowerEnv(db.imm, db.vol, unnest=_unnest)
    env.write_chain(db.env.chain)
    f = await new_follower(env, lambda: env, None, ChainType.SelectedChain, "not-a-component")
    await f.follower_forward([ORIGIN])
    assert await f.follower_instruction() == RollBack(ORIGIN)
    with pytest.raises(TypeError, match="not a block component"):
        await f.follower_instruction()
