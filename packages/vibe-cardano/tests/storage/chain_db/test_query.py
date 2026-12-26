"""ChainDB queries and background copy/GC (m7.6.7a): every branch, against Haskell's definitions.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl.Query`` (``Query.hs``),
``.Background`` (``Background.hs``), ``.Types`` (``Types.hs``) and ``.Args``
(``Args.hs``) under
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/ChainDB/Impl/.
Haskell tests these through the ChainDB state machine; the pass-3 trace
replay (tests/conformance/storage/test_chaindb_background_traces.py) checks
the same code against Haskell's model. The cases here reach the branches
the traces rarely do, each with the Haskell lines it follows, over vibe's
real ImmutableDB and VolatileDB with the storage ``TestBlock``
(``k = 2``, ``simpleChunkInfo 100``, as Unit.hs:379-380).
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.header_validation import HeaderWithTime
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import NO_MAX_SLOT_NO, ORIGIN, MaxSlotNo, Point
from vibe.cardano.network.blockfetch.consensus_interface import Fingerprint
from vibe.cardano.storage.chain_db import args as cdb_args
from vibe.cardano.storage.chain_db import background as bg
from vibe.cardano.storage.chain_db import query as q
from vibe.cardano.storage.chain_db.api import ChainDbMissingBlock
from vibe.cardano.storage.chain_db.types import (
    NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB,
    ChainDbEnv,
    CopiedBlockToImmutableDB,
    InternalChain,
    InvalidBlockInfo,
    PerformedGC,
    ScheduledGC,
    TraceCopyToImmutableDBEvent,
    TraceGCEvent,
    check_internal_chain,
)
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    get_tip_anchor,
    iterator_to_list,
    stream_all,
)
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.immutable_db.types import ValidationPolicy
from vibe.cardano.storage.ledger_db.api import PointNotOnChain, VolatileTip
from vibe.cardano.storage.volatile_db.api import (
    CorruptBlockError,
    MissingBlockError,
    get_is_member,
)
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy, mk_blocks_per_file
from vibe.cardano.testing.chain_db_test_block import (
    ImmTestBlockCodec,
    TestBlock,
    TestBody,
    TestHeader,
    VolTestBlockCodec,
    encode_test_header,
    first_block,
    first_ebb,
    mk_next_block,
    test_block_is_valid,
)
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.core.resource_registry import with_registry

K = 2
S = bg.PICOSECONDS_PER_SECOND


def _unnest(hdr: TestHeader) -> tuple[object, bytes]:
    return "CtxtTestBlock", encode_test_header(hdr)


def pt(b: TestBlock) -> Point:
    return Point(slot=b.header.slot, hash=b.header.hash)


def rp(b: TestBlock) -> RealPoint:
    return RealPoint(slot=b.header.slot, hash=b.header.hash)


def with_time(frag: AnchoredFragment[Any]) -> AnchoredFragment[Any]:
    """``icWithTime`` with a trivial time: the TestBlock's slot in seconds (no HFC summary here)."""
    return frag.map_anchored_fragment(lambda h: HeaderWithTime(h, h.slot))


class Db:
    """A ChainDbEnv over vibe's real ImmutableDB and VolatileDB, without chain selection."""

    def __init__(
        self, *, gc_delay: int = 60 * S, gc_interval: int = 10 * S, blocks_per_file: int = 1
    ) -> None:
        # One block per VolatileDB file, so that a GC (file-granular,
        # VolatileDB/Impl.hs:440-543) removes exactly the blocks below its slot.
        self.imm = open_immutable_db(
            ImmutableDbArgs(
                has_fs=SimHasFS(),
                chunk_info=simple_chunk_info(100),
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
        self.ledger = FakeLedgerDb()
        self.cdb: ChainDbEnv[TestBlock, TestHeader] = ChainDbEnv(
            immutable_db=self.imm,
            volatile_db=self.vol,
            ledger_db=self.ledger,
            unnest=_unnest,
            top_level_config=None,
            security_param=SecurityParam(K),
            gc_delay=gc_delay,
            gc_interval=gc_interval,
            tracer=self.trace.append,
        )

    def add(self, *blocks: TestBlock) -> None:
        for b in blocks:
            self.vol.put_block(b)

    def select(self, *chain: TestBlock) -> None:
        """Set ``cdbChain`` to the part of ``chain`` after the ImmutableDB tip (what ChainSel writes)."""
        anchor = get_tip_anchor(self.imm)
        n = 0 if anchor == ANCHOR_GENESIS else anchor.block_no + 1
        frag = AnchoredFragment.from_oldest_first(anchor, [b.header for b in chain[n:]])
        self.cdb.write_chain(InternalChain(frag, with_time(frag)))


def imm_hashes(db: Db) -> list[bytes]:
    """The ImmutableDB's blocks, oldest first (``streamAll`` of ``GetHash``)."""
    return iterator_to_list(stream_all(db.imm, BlockComponent.GET_HASH))


def chain(n: int, body: int = 0, start: TestBlock | None = None) -> list[TestBlock]:
    """``n`` blocks in consecutive slots from genesis (or after ``start``)."""
    out: list[TestBlock] = []
    prev = start
    for i in range(n):
        if prev is None:
            b = first_block(0, TestBody(body, True))
        else:
            b = mk_next_block(prev, prev.header.slot + 1, TestBody(body, True))
        out.append(b)
        prev = b
    return out


class FakeForker:
    def __init__(self) -> None:
        self.closed = False

    def forker_close(self) -> None:
        self.closed = True


class FakeLedgerDb:
    """The four LedgerDB calls the queries delegate to, recording their arguments."""

    def __init__(self) -> None:
        self.forkers: list[FakeForker] = []
        self.forker_error: Any = None

    def get_volatile_tip(self) -> str:
        return "volatile-tip"

    def get_immutable_tip(self) -> str:
        return "immutable-tip"

    def get_past_ledger_state(self, point: Any) -> tuple[str, Any]:
        return ("past", point)

    def open_forker_at_target(self, target: Any) -> Any:
        if self.forker_error is not None:
            return self.forker_error
        f = FakeForker()
        self.forkers.append(f)
        return f


# ---------------------------------------------------------------------------
# copyToImmutableDB (Background.hs:161-227)
# ---------------------------------------------------------------------------


def test_copy_copies_the_selected_chain_beyond_k_and_reanchors() -> None:
    """The oldest ``length cdbChain - k`` headers' blocks go to the ImmutableDB, oldest first.

    ``cdbChain`` is then anchored at the new ImmutableDB tip, with its block
    number (the anchor of ``getCurrentChain``); the VolatileDB keeps every
    block (the GC is scheduled, Background.hs:153-159); each copy is traced
    (:208-210); the result is the ImmutableDB tip slot (:212). A fork block
    at a copied height stays out of the ImmutableDB (STOR-IV-1, CDB-04).
    """
    db = Db()
    main = chain(5)
    fork = mk_next_block(main[1], main[1].header.slot + 1, TestBody(1, True))
    assert fork.header.block_no == main[2].header.block_no
    db.add(*main, fork)
    db.select(*main)
    assert bg.copy_to_immutable_db(db.cdb) == main[2].header.slot
    assert imm_hashes(db) == [b.header.hash for b in main[:3]]
    frag = db.cdb.chain.without_time
    assert frag.anchor == anchor_from_block(main[2].header) == get_tip_anchor(db.imm)
    assert [h.hash for h in frag.to_oldest_first()] == [b.header.hash for b in main[3:]]
    assert check_internal_chain(db.cdb.chain) is None
    assert all(get_is_member(db.vol)(b.header.hash) for b in [*main, fork])
    assert db.trace == [
        TraceCopyToImmutableDBEvent(CopiedBlockToImmutableDB(pt(b))) for b in main[:3]
    ]
    # getCurrentChain is now all of cdbChain (Query.hs:141-151).
    assert q.get_current_chain(db.cdb) == frag


def test_slot_battle_only_the_selected_fork_becomes_immutable() -> None:
    """A slot battle: two blocks per slot on two forks; chain selection picked fork B.

    ``copyToImmutableDB`` copies ``cdbChain``'s own headers (Background.hs:
    176-206), so only fork B's blocks reach the ImmutableDB, and the GC at
    the new tip's slot (``garbageCollectBlocks``, :453-458, strict ``<``)
    removes fork A's blocks below it but none of fork B's volatile blocks
    (STOR-IV-1, CDB-04, RUN-8).
    """
    db = Db()
    root = first_block(0, TestBody(0, True))
    fork_a, fork_b = [root], [root]
    for slot in range(1, 6):
        fork_a.append(mk_next_block(fork_a[-1], slot, TestBody(1, True)))
        fork_b.append(mk_next_block(fork_b[-1], slot, TestBody(2, True)))
    db.add(*fork_a, *fork_b[1:])
    db.select(*fork_b)
    tip = bg.copy_to_immutable_db(db.cdb)
    assert imm_hashes(db) == [b.header.hash for b in fork_b[:4]]
    assert tip == fork_b[3].header.slot
    bg.garbage_collect_blocks(db.cdb, tip)
    member = get_is_member(db.vol)
    assert [member(b.header.hash) for b in fork_a[1:]] == [False, False, True, True, True]
    assert all(member(b.header.hash) for b in fork_b[4:])
    assert db.cdb.chain.without_time.anchor == get_tip_anchor(db.imm)


def test_copy_with_nothing_to_copy_traces_and_returns_the_tip_slot() -> None:
    """``NoBlocksToCopyToImmutableDB`` (Background.hs:183-188); the tip slot is ``Origin`` when empty."""
    db = Db()
    assert bg.copy_to_immutable_db(db.cdb) == ORIGIN
    blocks = chain(2)
    db.add(*blocks)
    db.select(*blocks)
    assert bg.copy_to_immutable_db(db.cdb) == ORIGIN
    assert db.trace == [TraceCopyToImmutableDBEvent(NO_BLOCKS_TO_COPY_TO_IMMUTABLE_DB)] * 2


def test_copy_of_a_block_missing_from_the_volatile_db_raises() -> None:
    """``getKnownBlockComponent`` throws for a block on ``cdbChain`` the VolatileDB lacks (Background.hs:195-197)."""
    db = Db()
    blocks = chain(3)
    db.add(*blocks[1:])
    db.select(*blocks)
    with pytest.raises(MissingBlockError):
        bg.copy_to_immutable_db(db.cdb)
    assert imm_hashes(db) == []


def test_copy_of_a_corrupt_block_raises() -> None:
    """``GetVerifiedBlock`` checks the block's integrity (Background.hs:195-197, VolatileDB/Impl.hs)."""
    db = Db()
    good = chain(3)
    bad = TestBlock(good[0].header, TestBody(5, True))  # body hash no longer matches
    assert not test_block_is_valid(bad)
    db.add(bad, *good[1:])
    db.select(*good)
    with pytest.raises(CorruptBlockError):
        bg.copy_to_immutable_db(db.cdb)


def test_remove_from_chain_checks_the_oldest_header() -> None:
    """``removeFromChain`` errors unless the copied point is the oldest header (Background.hs:214-227)."""
    db = Db()
    blocks = chain(3)
    db.add(*blocks)
    db.select(*blocks)
    with pytest.raises(AssertionError, match="header to remove not on the current chain"):
        bg._remove_from_chain(db.cdb, pt(blocks[1]))
    db.select()
    with pytest.raises(AssertionError, match="header to remove not on the current chain"):
        bg._remove_from_chain(db.cdb, pt(blocks[0]))


def test_copy_and_trigger_schedules_the_gc_and_triggers_the_ledger_db() -> None:
    """``copyAndTrigger`` then ``scheduleGC'`` with ``GcParams cdbGcDelay cdbGcInterval`` (Background.hs:270-297)."""
    db = Db(gc_delay=60 * S, gc_interval=10 * S)
    blocks = chain(4)
    db.add(*blocks)
    db.select(*blocks)
    trigger = bg.new_ledger_db_tasks_trigger()
    sched = bg.new_gc_schedule()
    io = bg.IOLike(lambda: 3 * S, lambda _d: None, bg.REAL_IO.atomically)
    assert bg.REAL_IO.atomically(lambda tx: tx.read(trigger.var)) == ORIGIN
    bg.copy_and_trigger(db.cdb, trigger, sched, io)
    tip = blocks[1].header.slot
    assert bg.REAL_IO.atomically(lambda tx: tx.read(trigger.var)) == tip
    queue = bg.REAL_IO.atomically(lambda tx: bg.dump_gc_schedule(tx, sched))
    assert queue == [bg.ScheduledGc(70 * S, tip)]
    assert db.trace[-1] == TraceGCEvent(ScheduledGC(tip, 70 * S))


def test_schedule_gc_prime_on_origin_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """``scheduleGC' Origin = return ()`` (Background.hs:285-286), after triggering the LedgerDB."""
    db = Db()
    blocks = chain(3)
    db.select(*blocks)
    monkeypatch.setattr(bg, "copy_to_immutable_db", lambda _cdb: ORIGIN)
    trigger = bg.new_ledger_db_tasks_trigger()
    bg.REAL_IO.atomically(lambda tx: tx.write(trigger.var, 99))
    sched = bg.new_gc_schedule()
    bg.copy_and_trigger(db.cdb, trigger, sched)
    assert bg.REAL_IO.atomically(lambda tx: tx.read(trigger.var)) == ORIGIN
    assert bg.REAL_IO.atomically(lambda tx: bg.dump_gc_schedule(tx, sched)) == []


def test_garbage_collect_blocks_is_strict_and_prunes_invalid() -> None:
    """``garbageCollectBlocks`` (Background.hs:453-458).

    The VolatileDB drops blocks with a slot ``< slot`` (an EBB keeps the
    slot of the block after it); ``cdbInvalid`` keeps ``invalidBlockSlotNo
    >= slot``, under the same fingerprint (a GC is not an addition, Types.hs
    :329-337); ``PerformedGC`` is traced.
    """
    db = Db()
    ebb = first_ebb(TestBody(0, True))
    b1 = mk_next_block(ebb, 0, TestBody(0, True))
    b2 = mk_next_block(b1, 1, TestBody(0, True))
    db.add(ebb, b1, b2)
    db.cdb.invalid = type(db.cdb.invalid)(
        {b"\x01" * 32: InvalidBlockInfo("r0", 0), b"\x02" * 32: InvalidBlockInfo("r1", 1)},
        Fingerprint(5),
    )
    bg.garbage_collect_blocks(db.cdb, 0)
    member = get_is_member(db.vol)
    assert member(ebb.header.hash) and member(b1.header.hash)
    bg.garbage_collect_blocks(db.cdb, 1)
    member = get_is_member(db.vol)
    assert not member(ebb.header.hash) and not member(b1.header.hash) and member(b2.header.hash)
    assert db.cdb.invalid.forget_fingerprint == {b"\x02" * 32: InvalidBlockInfo("r1", 1)}
    assert db.cdb.invalid.get_fingerprint == Fingerprint(5)
    assert db.trace == [TraceGCEvent(PerformedGC(0)), TraceGCEvent(PerformedGC(1))]


def test_launched_runners_copy_and_collect_in_linked_threads() -> None:
    """``launchBgTasks``' copy and GC runners as ``forkLinkedThread`` threads (Background.hs:112-143).

    With ``gcDelay = 0``, a chain of ``k + 3`` blocks is copied down to ``k``
    blocks and the VolatileDB is collected below the new tip at the next
    ``gcInterval``; the kill action stops both threads.
    """
    db = Db(gc_delay=0, gc_interval=S // 10)
    blocks = chain(K + 3)
    db.add(*blocks)
    with with_registry() as reg:
        db.cdb.registry = reg
        _trigger, kill = bg.launch_copy_and_gc_tasks(db.cdb)
        db.select(*blocks)
        deadline = time.monotonic() + 10
        tip = blocks[2].header.slot
        while time.monotonic() < deadline and TraceGCEvent(PerformedGC(tip)) not in db.trace:
            time.sleep(0.01)
        kill()
    assert imm_hashes(db) == [b.header.hash for b in blocks[:3]]
    assert TraceGCEvent(PerformedGC(tip)) in db.trace
    member = get_is_member(db.vol)
    assert [member(b.header.hash) for b in blocks] == [False, False, True, True, True]


def test_launch_needs_a_registry() -> None:
    db = Db()
    with pytest.raises(ValueError, match="cdbRegistry"):
        bg.launch_copy_and_gc_tasks(db.cdb)


# ---------------------------------------------------------------------------
# Query.hs
# ---------------------------------------------------------------------------


def test_get_current_chain_is_the_newest_k() -> None:
    """``getCurrentChain = takeVolatileSuffix`` = ``anchorNewest k`` without Peras weight (Query.hs:141-151)."""
    db = Db()
    blocks = chain(5)
    db.add(*blocks)
    db.select(*blocks)
    cur = q.get_current_chain(db.cdb)
    assert [h.hash for h in cur.to_oldest_first()] == [b.header.hash for b in blocks[3:]]
    assert cur.anchor == anchor_from_block(blocks[2].header)
    wt = q.get_current_chain_with_time(db.cdb)
    assert [h.hwt_header.hash for h in wt.to_oldest_first()] == [b.header.hash for b in blocks[3:]]
    db.select(*blocks[:1])
    assert q.get_current_chain(db.cdb).length() == 1  # shorter than k: all of it


def test_get_tip_point_block_and_header() -> None:
    """``getTipPoint`` (Query.hs:230-235), ``getTipBlock`` (:192-204), ``getTipHeader`` (:206-228)."""
    db = Db()
    assert q.get_tip_point(db.cdb) == ORIGIN
    assert q.get_tip_block(db.cdb) is None
    assert q.get_tip_header(db.cdb) is None  # empty at genesis
    blocks = chain(4)
    db.add(*blocks)
    db.select(*blocks)
    assert q.get_tip_point(db.cdb) == pt(blocks[-1])
    assert q.get_tip_block(db.cdb) == blocks[-1]
    assert q.get_tip_header(db.cdb) == blocks[-1].header
    bg.copy_to_immutable_db(db.cdb)
    # A VolatileDB that lost its blocks: cdbChain empty, anchored at the ImmutableDB tip.
    anchor = get_tip_anchor(db.imm)
    empty = AnchoredFragment.empty(anchor)
    db.cdb.write_chain(InternalChain(empty, with_time(empty)))
    assert q.get_tip_point(db.cdb) == pt(blocks[1])
    assert q.get_tip_header(db.cdb) == blocks[1].header  # read from the ImmutableDB
    assert q.get_tip_block(db.cdb) == blocks[1]


def test_get_tip_block_of_a_missing_block_raises() -> None:
    """``getAnyKnownBlock`` throws ``ChainDbMissingBlock`` (Query.hs:543-553, :624-626)."""
    db = Db()
    blocks = chain(2)
    db.select(*blocks)
    with pytest.raises(ChainDbMissingBlock):
        q.get_tip_block(db.cdb)
    with pytest.raises(ChainDbMissingBlock):
        q.get_any_known_block(db.imm, db.vol, rp(blocks[0]))


def test_get_block_component_reads_either_database() -> None:
    """``getBlockComponent = getAnyBlockComponent`` (Query.hs:237-244, :576-622)."""
    db = Db()
    blocks = chain(4)
    db.add(*blocks)
    db.select(*blocks)
    bg.copy_to_immutable_db(db.cdb)
    get_hash = BlockComponent.GET_HASH
    assert (
        q.get_block_component(db.cdb, get_hash, rp(blocks[0])) == blocks[0].header.hash
    )  # ImmutableDB
    assert (
        q.get_block_component(db.cdb, get_hash, rp(blocks[3])) == blocks[3].header.hash
    )  # VolatileDB
    other = first_block(7, TestBody(9, True))
    assert q.get_block_component(db.cdb, get_hash, rp(other)) is None


class FakeQueue:
    def __init__(self, members: set[RealPoint], max_slot: MaxSlotNo) -> None:
        self.members = members
        self.max_slot = max_slot

    def member(self, p: RealPoint) -> bool:
        return p in self.members

    def get_max_slot_no(self) -> MaxSlotNo:
        return self.max_slot


def test_get_is_fetched() -> None:
    """``getIsFetched`` (Query.hs:246-256): genesis never; the queue or the VolatileDB."""
    db = Db()
    blocks = chain(3)
    db.add(blocks[0])
    is_fetched = q.get_is_fetched(db.cdb)
    assert is_fetched(ORIGIN) is False
    assert is_fetched(pt(blocks[0])) is True
    assert is_fetched(pt(blocks[1])) is False
    db.cdb.chain_sel_queue = FakeQueue({rp(blocks[1])}, NO_MAX_SLOT_NO)
    is_fetched = q.get_is_fetched(db.cdb)
    assert is_fetched(pt(blocks[1])) is True
    assert is_fetched(pt(blocks[2])) is False


def test_get_is_invalid_block() -> None:
    """``getIsInvalidBlock`` (Query.hs:258-264): the reason by hash, with the fingerprint."""
    db = Db()
    db.cdb.invalid = type(db.cdb.invalid)({b"h" * 32: InvalidBlockInfo("bad", 3)}, Fingerprint(2))
    wf = q.get_is_invalid_block(db.cdb)
    assert wf.get_fingerprint == Fingerprint(2)
    assert wf.forget_fingerprint(b"h" * 32) == "bad"
    assert wf.forget_fingerprint(b"x" * 32) is None


def test_get_max_slot_no_example() -> None:
    """``getMaxSlotNo`` (Query.hs:290-310), including its corrupted-VolatileDB example.

    Blocks 1-10 in the ImmutableDB and only 9' in the VolatileDB: the chain
    is empty at the ImmutableDB tip and the answer is its slot, 10, not 9.
    Then the VolatileDB's and the queue's maxima count too.
    """
    db = Db()
    assert q.get_max_slot_no(db.cdb) == NO_MAX_SLOT_NO
    blocks = chain(10)
    for b in blocks:
        db.imm.append_block(b)
    fork9 = mk_next_block(blocks[7], blocks[8].header.slot, TestBody(1, True))
    db.add(fork9)
    anchor = get_tip_anchor(db.imm)
    empty = AnchoredFragment.empty(anchor)
    db.cdb.write_chain(InternalChain(empty, with_time(empty)))
    assert q.get_max_slot_no(db.cdb) == MaxSlotNo(blocks[-1].header.slot)
    later = mk_next_block(blocks[-1], 20, TestBody(0, True))
    db.add(later)
    assert q.get_max_slot_no(db.cdb) == MaxSlotNo(20)
    db.cdb.chain_sel_queue = FakeQueue(set(), MaxSlotNo(30))
    assert q.get_max_slot_no(db.cdb) == MaxSlotNo(30)


def test_ledger_queries_delegate() -> None:
    """``getCurrentLedger``, ``getImmutableLedger``, ``getPastLedger`` (Query.hs:312-329)."""
    db = Db()
    assert q.get_current_ledger(db.cdb) == "volatile-tip"
    assert q.get_immutable_ledger(db.cdb) == "immutable-tip"
    assert q.get_past_ledger(db.cdb, ORIGIN) == ("past", ORIGIN)


def test_read_only_forkers() -> None:
    """``withReadOnlyForkerAtPoint`` closes its forker (Query.hs:354-365);
    ``allocInRegistryReadOnlyForkerAtPoint`` releases the key on an error (:331-345).
    """
    db = Db()
    with q.with_read_only_forker_at_point(db.cdb, VolatileTip()) as frk:
        assert not db.ledger.forkers[-1].closed
    assert db.ledger.forkers[-1].closed
    with with_registry() as reg:
        res = q.alloc_in_registry_read_only_forker_at_point(db.cdb, VolatileTip(), reg)
        assert isinstance(res, tuple)
        key, frk = res
        reg.release(key)
        assert db.ledger.forkers[-1].closed
        db.ledger.forker_error = PointNotOnChain()
        assert (
            q.alloc_in_registry_read_only_forker_at_point(db.cdb, VolatileTip(), reg)
            == PointNotOnChain()
        )
        with q.with_read_only_forker_at_point(db.cdb, VolatileTip()) as err:
            assert err == PointNotOnChain()
    del frk


def test_must_exist() -> None:
    """``mustExist`` (Query.hs:624-626)."""
    p = RealPoint(slot=1, hash=b"\x00" * 32)
    e = q.must_exist(p, None)
    assert isinstance(e, ChainDbMissingBlock) and e.point == p
    assert q.must_exist(p, "x") == "x"


# ---------------------------------------------------------------------------
# Types.hs and Args.hs
# ---------------------------------------------------------------------------


def test_check_internal_chain() -> None:
    """``checkInternalChain`` (Types.hs:271-293): same anchor point and header points, or a message."""
    blocks = chain(3)
    frag = AnchoredFragment.from_oldest_first(ANCHOR_GENESIS, [b.header for b in blocks])
    assert check_internal_chain(InternalChain(frag, with_time(frag))) is None
    shorter = frag.take_oldest(2)
    msg = check_internal_chain(InternalChain(frag, with_time(shorter)))
    assert msg is not None and msg.startswith("cdbChain and cdbChainWithTime were out of sync:")


def test_complete_chain_db_args_mount_points_and_validate_all() -> None:
    """``completeChainDbArgs`` (Args.hs:177-247) and ``ensureValidateAll`` (:162-175)."""
    mounted: list[str] = []

    def fs(m: cdb_args.RelativeMountPoint) -> str:
        mounted.append(m.path)
        return f"fs:{m.path}"

    a = cdb_args.complete_chain_db_args(
        registry="reg",
        top_level_config="cfg",
        init_ledger=lambda: ("ledger", {}),
        chunk_info=simple_chunk_info(10),
        check_integrity=test_block_is_valid,
        mk_imm_fs=fs,
        mk_vol_fs=fs,
        snapshot_delay_rng="rng",
        flavor_args="inmem",
        def_args=cdb_args.ensure_validate_all(cdb_args.default_args()),
        imm_codec=ImmTestBlockCodec(),
        vol_codec=VolTestBlockCodec(),
        lgr_config="lgr-cfg",  # type: ignore[arg-type]
    )
    assert mounted == ["immutable", "volatile", "ledger", "gsm"]
    assert a.imm_db_args.has_fs == "fs:immutable"
    assert a.imm_db_args.validation_policy is ValidationPolicy.VALIDATE_ALL_CHUNKS
    assert a.vol_db_args.has_fs == "fs:volatile"
    assert a.vol_db_args.validation_policy is BlockValidationPolicy.VALIDATE_ALL
    assert a.lgr_db_args.lgr_has_fs == "fs:ledger"
    assert a.lgr_db_args.lgr_backend_args == "inmem"
    assert a.specific.has_fs_gsm_db == "fs:gsm"
    assert (a.specific.registry, a.specific.top_level_config) == ("reg", "cfg")
    assert a.specific.snapshot_delay_rng == "rng"
    assert (a.specific.gc_delay, a.specific.gc_interval) == (60 * S, 10 * S)
    plain = cdb_args.complete_chain_db_args(
        registry="reg",
        top_level_config="cfg",
        init_ledger=lambda: ("ledger", {}),
        chunk_info=simple_chunk_info(10),
        check_integrity=test_block_is_valid,
        mk_imm_fs=fs,
        mk_vol_fs=fs,
        snapshot_delay_rng="rng",
        flavor_args="inmem",
        def_args=cdb_args.default_args(),
        imm_codec=ImmTestBlockCodec(),
        vol_codec=VolTestBlockCodec(),
        lgr_config="lgr-cfg",  # type: ignore[arg-type]
    )
    assert plain.imm_db_args.validation_policy is ValidationPolicy.VALIDATE_MOST_RECENT_CHUNK
    assert plain.vol_db_args.validation_policy is BlockValidationPolicy.NO_VALIDATION
