"""The opened ChainDB (m7.6.7b): ``openDBInternal``, the records, ``closeDB`` and the runners, against Haskell.

Haskell: ``Ouroboros.Consensus.Storage.ChainDB.Impl`` (``Impl.hs``),
``.Impl.Background`` (``Background.hs``), ``.Impl.Query`` (``Query.hs``),
``.Impl.Types`` (``Types.hs``) and ``Ouroboros.Consensus.Util.withFuse``
(``Util.hs``) under
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/.
The q-s-m replay (tests/conformance/storage/test_chaindb_chainsel_traces.py)
drives the same records over Haskell's traces; the cases here pin the
branches the traces do not reach, each with the Haskell lines it follows, over
vibe's real ImmutableDB, VolatileDB and V2 LedgerDB with the storage
``TestBlock`` (``k = 2``, ``simpleChunkInfo 100``, as Unit.hs:379-380).

Findings: STOR-IV-1, CDB-04, RUN-8, STOR-IV-M4, CDB-18.
"""

from __future__ import annotations

import asyncio
import dataclasses
import random
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.consensus.util.fuse import FuseBlownException, new_fuse, with_fuse
from vibe.cardano.network.block import NO_MAX_SLOT_NO, ORIGIN, MaxSlotNo, Point
from vibe.cardano.network.blockfetch.consensus_interface import Fingerprint, WithFingerprint
from vibe.cardano.storage.chain_db import background as bg
from vibe.cardano.storage.chain_db import impl
from vibe.cardano.storage.chain_db.api import (
    ClosedDBError,
    FailedToAddBlock,
    add_block,
    no_punishment,
)
from vibe.cardano.storage.chain_db.args import ChainDbArgs, ChainDbSpecificArgs
from vibe.cardano.storage.chain_db.chain_sel import ChainSelDb
from vibe.cardano.storage.chain_db.chain_sel_types import (
    AddBlockTraceEvent,
    InitChainSelTraceEvent,
    InitialChainSelected,
    InternalChain,
    InvalidBlockInfo,
    PoppingFromQueue,
    StartedInitChainSelection,
    add_block_to_add,
)
from vibe.cardano.storage.chain_db.follower import ChainType
from vibe.cardano.storage.chain_db.types import (
    ChainDbEnv,
    ClosedDB,
    OpenedDB,
    OpenedImmutableDB,
    OpenedLgrDB,
    OpenedVolatileDB,
    StartedOpeningDB,
    StartedOpeningImmutableDB,
    StartedOpeningLgrDB,
    StartedOpeningVolatileDB,
    TraceOpenEvent,
)
from vibe.cardano.storage.immutable_db.api import (
    BlockComponent,
    SeekBlockError,
    StreamFromExclusive,
    StreamToInclusive,
    get_tip_anchor,
    iterator_to_list,
    stream_all,
)
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.ledger_db.api import LedgerDbCfg, VolatileTip
from vibe.cardano.storage.ledger_db.args import LedgerDbArgs
from vibe.cardano.storage.ledger_db.v2 import forker as v2_forker
from vibe.cardano.storage.ledger_db.v2.in_memory import InMemoryArgs
from vibe.cardano.storage.ledger_db.v2.locks import LockLevel, held_levels, ordered
from vibe.cardano.storage.volatile_db.api import get_is_member
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.types import mk_blocks_per_file
from vibe.cardano.testing.chain_db_test_block import (
    ImmTestBlockCodec,
    TestBlock,
    TestBlockConfig,
    TestBody,
    TestExtLedger,
    TestHeader,
    VolTestBlockCodec,
    chain_sel_config,
    encode_test_header,
    first_block,
    mk_next_block,
    test_block_is_valid,
    test_ext_genesis,
)
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.core.resource_registry import (
    AsyncCancelled,
    ExceptionInLinkedThread,
    ResourceRegistry,
    with_registry,
)

#: ``k`` and the chunk size of the unit tests (Unit.hs:379-380).
K = 2
CHUNK = 100
S = bg.PICOSECONDS_PER_SECOND


def _unnest(hdr: TestHeader) -> tuple[object, bytes]:
    return "CtxtTestBlock", encode_test_header(hdr)


def pt(b: TestBlock) -> Point:
    return Point(slot=b.header.slot, hash=b.header.hash)


def rp(b: TestBlock) -> RealPoint:
    return RealPoint(slot=b.header.slot, hash=b.header.hash)


def chain(n: int, *, step: int = 1, start: TestBlock | None = None) -> list[TestBlock]:
    """``n`` valid blocks, ``step`` slots apart, from genesis (or after ``start``)."""
    out: list[TestBlock] = []
    prev = start
    for _ in range(n):
        b = (
            first_block(0, TestBody(0, True))
            if prev is None
            else mk_next_block(prev, prev.header.slot + step, TestBody(0, True))
        )
        out.append(b)
        prev = b
    return out


class Fs:
    """The three databases' file systems, kept across a close and a reopen (``NodeDBs``)."""

    def __init__(self) -> None:
        self.imm = SimHasFS()
        self.vol = SimHasFS()
        self.lgr = SimHasFS()


def mk_args(
    registry: Any,
    fs: Fs,
    trace: list[Any],
    *,
    gc_delay: int = 60 * S,
    gc_interval: int = 10 * S,
    blocks_to_add_size: int = 2,
    blocks_per_file: int = 1,
) -> ChainDbArgs:
    """``mkArgs`` of the q-s-m (StateMachine.hs:2599-2634) over the storage ``TestBlock``."""
    tb_cfg = TestBlockConfig(k=K, epoch_size=CHUNK, ebbs_allowed=True)
    return ChainDbArgs(
        imm_db_args=ImmutableDbArgs(
            has_fs=fs.imm,
            chunk_info=simple_chunk_info(CHUNK),
            codec_config=ImmTestBlockCodec(),
            check_integrity=test_block_is_valid,
            spawn=lambda _fn: None,
        ),
        vol_db_args=VolatileDbArgs(
            check_integrity=test_block_is_valid,
            codec=VolTestBlockCodec(),
            has_fs=fs.vol,
            # One block per file, so that a GC removes exactly the blocks below its slot.
            max_blocks_per_file=mk_blocks_per_file(blocks_per_file),
        ),
        lgr_db_args=LedgerDbArgs(
            lgr_config=LedgerDbCfg(
                ledger_db_cfg_sec_param=K,
                ledger_db_cfg=TestExtLedger(tb_cfg),
                ledger_db_cfg_compute_ledger_events=None,
            ),
            lgr_genesis=test_ext_genesis,
            lgr_backend_args=InMemoryArgs(),
            lgr_has_fs=fs.lgr,
        ),
        specific=ChainDbSpecificArgs(
            blocks_to_add_size=blocks_to_add_size,
            gc_delay=gc_delay,
            gc_interval=gc_interval,
            registry=registry,
            tracer=trace.append,
            top_level_config=chain_sel_config(tb_cfg),
            # ``cdbsSnapshotDelayRNG = mkStdGen 0`` of the q-s-m's
            # ``fromMinimalChainDbArgs`` (Test/Util/ChainDB.hs:153).
            snapshot_delay_rng=random.Random(0),
        ),
    )


def open_internal(args: ChainDbArgs, launch: bool = False) -> tuple[impl.ChainDbRecord, Any]:
    return impl.open_db_internal(args, launch, unnest=_unnest)


def env_of(db: impl.ChainDbRecord) -> ChainDbEnv[Any, Any]:
    return db._get_env()


def run_runner(reg: ResourceRegistry, internal: Any) -> Any:
    """``async (intAddBlockRunner internal) >>= link`` (StateMachine.hs:446-451)."""
    return reg.fork_linked_thread("addBlockRunner", internal.int_add_block_runner)


def add_all(db: impl.ChainDbRecord, blocks: list[TestBlock]) -> list[Any]:
    async def go() -> list[Any]:
        return [await add_block(db, no_punishment(), b) for b in blocks]

    return asyncio.run(go())


def imm_hashes(db: impl.ChainDbRecord) -> list[bytes]:
    imm = env_of(db).cdb_immutable_db
    return iterator_to_list(stream_all(imm, BlockComponent.GET_HASH))


def wait_until(cond: Callable[[], bool], timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        time.sleep(0.005)


def ledger_tip(state: Any) -> Any:
    """``getTip`` of a TestBlock ``ExtLedgerState``: ``lastAppliedPoint``."""
    return state.ledger_state.last_applied_point


# ---------------------------------------------------------------------------
# One environment for every consumer (Types.hs:295-389)
# ---------------------------------------------------------------------------


def test_the_one_env_satisfies_chain_selection() -> None:
    """``ChainDbEnv`` is the record ``ChainSel`` reads (``CDB {..}``, Types.hs:295-410)."""
    fs = Fs()
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, []))
        env = env_of(db)
        _: ChainSelDb = env
        assert isinstance(env, ChainDbEnv)
        assert env.cdb_chain.env is env.follower_env


# ---------------------------------------------------------------------------
# openDBInternal and closeDB (Impl.hs:141-466)
# ---------------------------------------------------------------------------


def _open_events(trace: list[Any]) -> list[Any]:
    return [e for e in trace if isinstance(e, TraceOpenEvent | InitChainSelTraceEvent)]


def test_open_traces_in_haskell_order_and_close_traces_the_last_chain() -> None:
    """``openDBInternal``'s traces (Impl.hs:165-231, :364-368) and ``closeDB``'s ``ClosedDB`` (:459-466).

    Empty databases first; then a reopen over ``k + 3`` blocks in the
    VolatileDB and none in the ImmutableDB: ``OpenedImmutableDB`` names the
    genesis point and chunk 0 (``chunkIndexOfPoint``, :472-477),
    ``OpenedVolatileDB`` the highest slot, ``OpenedDB`` the selected chain's
    anchor and head.
    """
    fs = Fs()
    blocks = chain(K + 3)
    trace: list[Any] = []
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, trace))
        runner = run_runner(reg, internal)
        assert _open_events(trace) == [
            TraceOpenEvent(StartedOpeningDB()),
            TraceOpenEvent(StartedOpeningImmutableDB()),
            TraceOpenEvent(OpenedImmutableDB(ORIGIN, 0)),
            TraceOpenEvent(StartedOpeningVolatileDB()),
            TraceOpenEvent(OpenedVolatileDB(NO_MAX_SLOT_NO)),
            TraceOpenEvent(StartedOpeningLgrDB()),
            TraceOpenEvent(OpenedLgrDB()),
            InitChainSelTraceEvent(StartedInitChainSelection()),
            InitChainSelTraceEvent(InitialChainSelected()),
            TraceOpenEvent(OpenedDB(ORIGIN, ORIGIN)),
        ]
        add_all(db, blocks)
        runner.cancel_thread()
        trace.clear()
        impl.close_db(db.handle)
        assert _open_events(trace) == [TraceOpenEvent(ClosedDB(ORIGIN, pt(blocks[-1])))]

        trace.clear()
        db2, _ = open_internal(mk_args(reg, fs, trace))
        events = _open_events(trace)
        assert events[2] == TraceOpenEvent(OpenedImmutableDB(ORIGIN, 0))
        assert events[4] == TraceOpenEvent(OpenedVolatileDB(MaxSlotNo(blocks[-1].header.slot)))
        assert events[-1] == TraceOpenEvent(OpenedDB(ORIGIN, pt(blocks[-1])))
        # Copy three blocks, then reopen: the ImmutableDB tip is named.
        db2_internal_copy = env_of(db2)
        bg.copy_to_immutable_db(db2_internal_copy)
        impl.close_db(db2.handle)
        trace.clear()
        db3, _ = open_internal(mk_args(reg, fs, trace))
        events = _open_events(trace)
        assert events[2] == TraceOpenEvent(OpenedImmutableDB(pt(blocks[2]), 0))
        assert events[-1] == TraceOpenEvent(OpenedDB(pt(blocks[2]), pt(blocks[-1])))
        impl.close_db(db3.handle)


def test_chunk_index_of_point() -> None:
    """``chunkIndexOfPoint``: ``firstChunkNo`` for genesis, else the slot's chunk (Impl.hs:472-477)."""
    ci = simple_chunk_info(10)
    assert impl.chunk_index_of_point(ci, ORIGIN) == 0
    assert impl.chunk_index_of_point(ci, Point(slot=9, hash=b"\x00" * 32)) == 0
    assert impl.chunk_index_of_point(ci, Point(slot=10, hash=b"\x00" * 32)) == 1


async def _call(f: Callable[..., Any], *a: Any) -> Any:
    r = f(*a)
    if asyncio.iscoroutine(r):
        return await r
    return r


def _record_entries(db: impl.ChainDbRecord, blk: TestBlock) -> list[tuple[str, tuple[Any, ...]]]:
    """Every ``ChainDB`` field but ``closeDB`` and ``isOpen``, with arguments."""
    p = rp(blk)
    return [
        ("add_block_async", (no_punishment(), blk)),
        ("chain_sel_async", ()),
        ("get_current_chain", ()),
        ("get_current_chain_with_time", ()),
        ("get_current_ledger", ()),
        ("get_immutable_ledger", ()),
        ("get_past_ledger", (ORIGIN,)),
        ("get_header_state_history", ()),
        ("alloc_in_registry_read_only_forker_at_point", (VolatileTip(), None)),
        ("open_read_only_forker_at_point", (VolatileTip(),)),
        ("with_read_only_forker_at_point", (VolatileTip(),)),
        ("get_tip_block", ()),
        ("get_tip_header", ()),
        ("get_tip_point", ()),
        ("get_block_component", (BlockComponent.GET_HASH, p)),
        ("get_is_fetched", ()),
        ("get_is_valid", ()),
        ("get_max_slot_no", ()),
        (
            "stream",
            (None, BlockComponent.GET_HASH, StreamFromExclusive(ORIGIN), StreamToInclusive(p)),
        ),
        ("new_follower", (None, ChainType.SelectedChain, BlockComponent.GET_HASH)),
        ("get_is_invalid_block", ()),
        ("get_chain_sel_starvation", ()),
        ("get_statistics", ()),
        ("wait_for_immutable_block", (p,)),
    ]


def test_closed_db_is_idempotent_and_every_entry_raises_closed_db_error() -> None:
    """``closeDB`` is idempotent (Impl.hs:436-441); after it ``isOpen`` is False and ``getEnv`` throws.

    ``getEnv`` and its variants throw ``ClosedDBError`` for every field of the
    record (Types.hs:170-245), and for every ``Internal`` field.
    """
    fs = Fs()
    trace: list[Any] = []
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, trace))
        assert db.is_open()
        asyncio.run(db.close_db())
        assert not db.is_open()
        n = len(trace)
        impl.close_db(db.handle)  # Idempotent: nothing closed, nothing traced
        assert len(trace) == n
        blk = chain(1)[0]
        for name, a in _record_entries(db, blk):
            with pytest.raises(ClosedDBError):
                asyncio.run(_call(getattr(db, name), *a))
        for f, a in [
            (internal.int_copy_to_immutable_db, ()),
            (internal.int_garbage_collect, (1,)),
            (internal.int_try_take_snapshot, ()),
            (internal.int_add_block_runner, ()),
        ]:
            with pytest.raises(ClosedDBError):
                f(*a)


def test_closing_the_registry_closes_the_chain_db() -> None:
    """``allocate cdbsRegistry (\\_ -> return chainDB) API.closeDB`` (Impl.hs:379)."""
    fs = Fs()
    trace: list[Any] = []
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, trace), launch=True)
        assert db.is_open()
    assert not db.is_open()
    assert isinstance(trace[-1], TraceOpenEvent) and isinstance(trace[-1].event, ClosedDB)


def test_open_failure_after_the_ledger_db_closes_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """``runWithTempRegistry`` tracks the LedgerDB (Impl.hs:186-190): a failure after it opened closes it."""
    from vibe.cardano.storage.chain_db import chain_sel

    closed: list[bool] = []
    real_open = impl.open_ledger_db

    def open_and_spy(*a: Any, **kw: Any) -> Any:
        ldb = real_open(*a, **kw)
        orig = ldb.close_db

        def close() -> None:
            closed.append(True)
            orig()

        ldb.close_db = close
        return ldb

    async def boom(*_a: Any) -> Any:
        raise RuntimeError("initial chain selection failed")

    monkeypatch.setattr(impl, "open_ledger_db", open_and_spy)
    monkeypatch.setattr(chain_sel, "initial_chain_selection", boom)
    with with_registry() as reg:
        with pytest.raises(RuntimeError, match="initial chain selection failed"):
            open_internal(mk_args(reg, Fs(), []))
    assert closed == [True]


# ---------------------------------------------------------------------------
# mkLedgerDbGetVolatileSuffix (Impl.hs:392-422)
# ---------------------------------------------------------------------------


class _Seq:
    def __init__(self) -> None:
        self.calls: list[int] = []

    def anchor_newest(self, n: int) -> tuple[str, int]:
        self.calls.append(n)
        return ("newest", n)


def test_volatile_suffix_is_everything_until_the_setter_then_the_current_chain_length() -> None:
    """``Nothing -> pure id``; ``Just getCurrentChain -> anchorNewest (length curChain)`` (Impl.hs:392-422)."""
    gvs, set_chain = impl.mk_ledger_db_get_volatile_suffix()
    seq = _Seq()
    assert gvs.get_volatile_suffix()(seq) is seq
    lengths = [3]
    set_chain(lambda: type("F", (), {"length": lambda _self: lengths[0]})())
    assert gvs.get_volatile_suffix()(seq) == ("newest", 3)
    lengths[0] = 1
    assert gvs.get_volatile_suffix()(seq) == ("newest", 1)  # read at each call
    assert seq.calls == [3, 1]


def test_reopen_keeps_every_state_through_initial_selection_then_the_chain_decides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reopen over ``k + 3`` volatile blocks (Impl.hs:192-205, :213-231, :289).

    Through ``initialChainSelection`` the LedgerDB keeps every state as
    volatile (its immutable tip stays at genesis); once
    ``setGetCurrentChainForLedgerDB`` runs, its volatile suffix has the length
    of ``getCurrentChain`` (``k``), so its immutable tip is the anchor of
    ``getCurrentChain``. ``cdbChain`` holds all ``k + 3`` headers and one
    ``intCopyToImmutableDB`` copies three (STOR-IV-M4, CDB-18).
    """
    from vibe.cardano.storage.chain_db import chain_sel

    fs = Fs()
    blocks = chain(K + 3)
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, []))
        runner = run_runner(reg, internal)
        add_all(db, blocks)
        runner.cancel_thread()
        impl.close_db(db.handle)

        seen: list[Any] = []
        real = chain_sel.initial_chain_selection

        async def spy(imm: Any, vol: Any, ldb: Any, *a: Any) -> Any:
            frag = await real(imm, vol, ldb, *a)
            seen.append(ledger_tip(ldb.get_immutable_tip()))
            return frag

        monkeypatch.setattr(chain_sel, "initial_chain_selection", spy)
        db, internal = open_internal(mk_args(reg, fs, []))
        assert seen == [ORIGIN]  # ``id``: no state is immutable yet
        env = env_of(db)
        assert env.cdb_chain.read().ic_without_time.length() == K + 3
        assert db.get_current_chain().length() == K
        assert ledger_tip(db.get_immutable_ledger()) == pt(blocks[2])
        assert ledger_tip(db.get_current_ledger()) == pt(blocks[-1])
        assert internal.int_copy_to_immutable_db() == blocks[2].header.slot
        assert imm_hashes(db) == [b.header.hash for b in blocks[:3]]
        assert env.cdb_chain.read().ic_without_time.anchor == get_tip_anchor(env.cdb_immutable_db)
        assert ledger_tip(db.get_immutable_ledger()) == pt(blocks[2])
        impl.close_db(db.handle)


# ---------------------------------------------------------------------------
# Queries new in 6.7b (Query.hs:266-288, :502-534)
# ---------------------------------------------------------------------------


def test_get_is_valid() -> None:
    """``getIsValid`` (Query.hs:273-288): invalid ``Just False``, applied ``Just True``, else ``Nothing``."""
    fs = Fs()
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, []))
        runner = run_runner(reg, internal)
        good = chain(2)
        bad = mk_next_block(good[-1], 2, TestBody(0, False))
        unknown = mk_next_block(good[-1], 3, TestBody(1, True))
        add_all(db, [*good, bad])
        is_valid = db.get_is_valid()
        assert [is_valid(rp(b)) for b in good] == [True, True]
        assert is_valid(rp(bad)) is False
        assert is_valid(rp(unknown)) is None
        assert db.get_is_invalid_block().forget_fingerprint(bad.header.hash) is not None
        runner.cancel_thread()


def test_get_is_valid_reads_both_sets_by_point_and_hash() -> None:
    """The invalid set is keyed by hash, the previously applied set by point (Query.hs:281-288)."""
    fs = Fs()
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, []))
        env = env_of(db)
        b = chain(1)[0]
        env.cdb_invalid.write(
            WithFingerprint({b.header.hash: InvalidBlockInfo("bad", 0)}, Fingerprint(1))
        )
        # Another point with the same hash is still invalid: the check is by hash.
        assert db.get_is_valid()(RealPoint(slot=7, hash=b.header.hash)) is False


def test_get_chain_sel_starvation_reads_the_var() -> None:
    """``getChainSelStarvation = readTVar cdbChainSelStarvation`` (Query.hs:266-271)."""
    fs = Fs()
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, []))
        env = env_of(db)
        assert db.get_chain_sel_starvation() is env.cdb_chain_sel_starvation.read()


def test_wait_for_immutable_block() -> None:
    """``waitForImmutableBlock`` (Query.hs:502-534): retry while the tip is ``Origin`` or older, then seek.

    It returns the block at the target's slot, or the next occupied one
    (``getBlockAtOrAfterPoint``); the target's hash is not checked. A target
    at the ImmutableDB tip's slot is served (the ``>=`` of Query.hs:517-519).
    """
    fs = Fs()
    blocks = chain(K + 3, step=2)  # slots 0, 2, 4, 6, 8
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, []))
        runner = run_runner(reg, internal)

        async def go() -> None:
            early = asyncio.ensure_future(db.wait_for_immutable_block(rp(blocks[0])))
            gap = asyncio.ensure_future(
                db.wait_for_immutable_block(RealPoint(slot=3, hash=b"\x00" * 32))
            )
            late = asyncio.ensure_future(db.wait_for_immutable_block(rp(blocks[3])))
            # ``tipSlotNo tip >= realPointSlot target`` (Query.hs:517-519): a
            # target at the tip's own slot is served; with ``>`` it would wait.
            at_tip = asyncio.ensure_future(db.wait_for_immutable_block(rp(blocks[2])))
            for b in blocks:
                await add_block(db, no_punishment(), b)
            await asyncio.sleep(0.05)
            assert not early.done()  # the ImmutableDB tip is Origin
            assert not at_tip.done()
            await asyncio.to_thread(internal.int_copy_to_immutable_db)  # tip: slot 4
            assert await asyncio.wait_for(early, 5) == rp(blocks[0])
            assert await asyncio.wait_for(gap, 5) == rp(blocks[2])  # slot 3 empty: slot 4
            assert await asyncio.wait_for(at_tip, 5) == rp(blocks[2])  # the tip's slot: 4
            await asyncio.sleep(0.05)
            assert not late.done()  # slot 6 is newer than the tip
            late.cancel()

        asyncio.run(go())
        runner.cancel_thread()


def test_wait_for_immutable_block_seek_error_is_impossible(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``Left`` from ``getBlockAtOrAfterPoint`` is ``error "Impossible: ..."`` (Query.hs:520-534)."""
    fs = Fs()
    blocks = chain(K + 1)
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, []))
        runner = run_runner(reg, internal)
        add_all(db, blocks)
        internal.int_copy_to_immutable_db()
        imm = env_of(db).cdb_immutable_db
        monkeypatch.setattr(
            imm, "get_block_at_or_after_point", lambda _p: SeekBlockError.TARGET_NEWER_THAN_TIP
        )
        with pytest.raises(AssertionError, match="Impossible: waitForImmutableBlock called on"):
            asyncio.run(db.wait_for_immutable_block(rp(blocks[0])))
        runner.cancel_thread()


# ---------------------------------------------------------------------------
# withFuse and addBlockRunner (Util.hs:474-509, Background.hs:668-722)
# ---------------------------------------------------------------------------


def test_with_fuse() -> None:
    """``withFuse``: a second entry while the first runs, or after it threw, blows the fuse (Util.hs:474-509)."""
    fuse = new_fuse("f")
    assert with_fuse(fuse, lambda: 1) == 1
    assert with_fuse(fuse, lambda: 2) == 2  # put back after a normal return

    def inner() -> int:
        with pytest.raises(FuseBlownException) as e:
            with_fuse(fuse, lambda: 0)
        assert e.value.name == "f"
        return 3

    assert with_fuse(fuse, inner) == 3

    def raising() -> None:
        raise ValueError("x")

    with pytest.raises(ValueError):
        with_fuse(fuse, raising)
    with pytest.raises(FuseBlownException):  # the WARNING: it stays blown
        with_fuse(fuse, lambda: 4)


def test_two_runners_on_one_fuse_blow_it() -> None:
    """Two ``addBlockRunner`` on ``cdbChainSelFuse``: the second throws ``FuseBlownException``."""
    fs = Fs()
    trace: list[Any] = []
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, trace))
        env = env_of(db)
        reg.fork_linked_thread("first", lambda: bg.add_block_runner(env.cdb_chain_sel_fuse, env))
        wait_until(lambda: AddBlockTraceEvent(PoppingFromQueue()) in trace)
        time.sleep(0.05)  # the first runner waits for a message, holding the fuse
        with pytest.raises(FuseBlownException, match="chain selection"):
            bg.add_block_runner(env.cdb_chain_sel_fuse, env)


def test_a_cancelled_runner_leaves_no_chain_sel_lock_held(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancel of ``addBlockRunner`` mid chain selection leaves L0 neither held nor recorded.

    L0 (``cdb_chain_sel_lock``) is not masked: ChainSel awaits inside it. A
    cancel can land in the event loop's own code and leave the ChainSel task
    suspended inside L0; the runner's masked ``runner.close()`` cancels that
    task, and its ``with`` then releases L0 (``docs/specs/gaps/storage.md``,
    "LedgerDB lock sections run masked"). Without the close about half of
    such cancels leave L0 held. The runner, its ``general_bracket`` and its
    close are the node's; only ``chain_sel_sync`` is replaced, by a
    selection that holds L0 across awaits, with an L3 section inside, and
    never ends. Haskell: ``uninterruptibleCancel`` of ``addBlockRunner``
    (``cancelThread``, launched by ``launchBgTasks``, Background.hs:96-143).
    """
    rng = random.Random(11)
    leaf = threading.Lock()
    leaks = []
    for trial in range(40):
        fs = Fs()
        with with_registry() as reg:
            db, _ = open_internal(mk_args(reg, fs, []))
            env = env_of(db)
            (b0,) = chain(1)

            async def queue_one() -> Any:
                q = env.cdb_chain_sel_queue
                return await add_block_to_add(lambda _e: None, q, no_punishment(), b0)

            asyncio.run(queue_one())
            selecting = threading.Event()

            async def select_forever(cdb: Any, _msg: Any, selecting=selecting) -> None:
                selecting.set()
                while True:
                    with ordered(LockLevel.L0_CHAIN_SEL, cdb.cdb_chain_sel_lock):
                        await asyncio.sleep(0)
                        with ordered(LockLevel.L3_LEAF, leaf):
                            pass
                        await asyncio.sleep(0)

            monkeypatch.setattr(bg, "chain_sel_sync", select_forever)
            after_close: list[tuple[LockLevel, ...]] = []

            def body(env=env, after_close=after_close) -> None:
                try:
                    bg.add_block_runner(new_fuse(f"cancel {trial}"), env)
                finally:
                    after_close.append(held_levels())

            t = reg.fork_thread("addBlockRunner", body)
            assert selecting.wait(10)
            time.sleep(rng.random() * 0.002)
            t.cancel_thread()
            with pytest.raises(AsyncCancelled):
                t.wait_thread()
            if after_close != [()] or env.cdb_chain_sel_lock.locked() or leaf.locked():
                leaks.append((trial, after_close, env.cdb_chain_sel_lock.locked()))
    assert leaks == []


def test_runner_failure_fails_the_block_closes_the_queue_and_blows_the_fuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``bracketOnError``'s release (Background.hs:688-708), inside ``withFuse`` (:683).

    The block being processed gets ``False`` and ``FailedToAddBlock "Failed
    to add block synchronously"``; the queue is closed, so the block behind
    it gets ``FailedToAddBlock "Queue flushed"`` (``closeChainSelQueue``,
    Types.hs:747-759); the exception is re-raised; a restarted runner on the
    same fuse throws ``FuseBlownException``.
    """
    fs = Fs()
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, []))
        env = env_of(db)
        b0, b1 = chain(2)

        async def queue_two() -> list[Any]:
            q = env.cdb_chain_sel_queue
            return [
                await add_block_to_add(lambda _e: None, q, no_punishment(), b) for b in (b0, b1)
            ]

        p0, p1 = asyncio.run(queue_two())

        async def boom(_cdb: Any, _msg: Any) -> None:
            raise RuntimeError("chain selection failed")

        monkeypatch.setattr(bg, "chain_sel_sync", boom)
        fuse = new_fuse("test chain selection")
        with pytest.raises(RuntimeError, match="chain selection failed"):
            bg.add_block_runner(fuse, env)

        async def outcomes() -> list[Any]:
            return [
                await p0.block_written_to_disk(),
                await p0.block_processed(),
                await p1.block_processed(),
            ]

        assert asyncio.run(outcomes()) == [
            False,
            FailedToAddBlock("Failed to add block synchronously"),
            FailedToAddBlock("Queue flushed"),
        ]
        assert len(env.cdb_chain_sel_queue) == 0
        with pytest.raises(FuseBlownException):
            bg.add_block_runner(fuse, env)


def test_cancelling_a_waiting_runner_releases_nothing() -> None:
    """A cancel while ``getChainSelMessage`` waits: ``bracketOnError`` acquired nothing (Background.hs:684-688)."""
    fs = Fs()
    trace: list[Any] = []
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, trace))
        runner = run_runner(reg, internal)
        wait_until(lambda: AddBlockTraceEvent(PoppingFromQueue()) in trace)
        time.sleep(0.05)
        runner.cancel_thread()
        # The queue is still open: a block added now waits in it.
        b0 = chain(1)[0]
        env = env_of(db)
        promise = asyncio.run(
            add_block_to_add(lambda _e: None, env.cdb_chain_sel_queue, no_punishment(), b0)
        )
        assert len(env.cdb_chain_sel_queue) == 1
        del promise


# ---------------------------------------------------------------------------
# launchBgTasks (Background.hs:96-143) and the LedgerDB watcher (:321-341)
# ---------------------------------------------------------------------------


class _SpyThread:
    def __init__(self, t: Any, log: list[str]) -> None:
        self._t = t
        self._log = log

    @property
    def thread_label(self) -> str:
        return self._t.thread_label  # type: ignore[no-any-return]

    def cancel_thread(self) -> None:
        self._log.append(self._t.thread_label)
        self._t.cancel_thread()

    def wait_thread(self) -> Any:
        return self._t.wait_thread()

    def add_done_callback(self, callback: Callable[[], None]) -> None:
        self._t.add_done_callback(callback)


class _SpyRegistry:
    """The registry, recording the labels it forks and the order they are cancelled in."""

    def __init__(self, reg: ResourceRegistry) -> None:
        self._reg = reg
        self.forked: list[str] = []
        self.cancelled: list[str] = []
        self.threads: list[Any] = []

    def fork_linked_thread(self, label: str, body: Callable[[], Any]) -> _SpyThread:
        t = self._reg.fork_linked_thread(label, body)
        self.forked.append(label)
        self.threads.append(t)
        return _SpyThread(t, self.cancelled)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._reg, name)


class _RecordingLedgerDb:
    """The LedgerDB calls of the watcher, in order (``tryTakeSnapshot`` is recorded, not run)."""

    def __init__(self, ldb: Any) -> None:
        self._ldb = ldb
        self.calls: list[tuple[str, Any]] = []

    def try_take_snapshot(self) -> None:
        self.calls.append(("try_take_snapshot", None))

    def garbage_collect(self, slot: int) -> None:
        self.calls.append(("garbage_collect", slot))
        self._ldb.garbage_collect(slot)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ldb, name)


LABELS = [
    "ChainDB.addBlockRunner",
    "ChainDB.ledgerDbTaskWatcher",
    "ChainDB.gcBlocksAndPerasScheduleRunner",
    "ChainDB.copyToImmutableDBRunner",
    "ChainDB.snapshotRunner",
]


def test_launch_bg_tasks_forks_in_haskell_order_copies_collects_and_kills() -> None:
    """``launchBgTasks``: five linked threads in Haskell order, the watcher's calls, the kill (Background.hs:96-143).

    With ``gcDelay = 0``: ``k + 3`` blocks added through the runner are copied
    down to ``k``; the watcher then calls ``tryTakeSnapshot`` and
    ``garbageCollect`` at the ImmutableDB tip's slot, in that order
    (:321-341); the GC runner collects the VolatileDB below that slot
    (STOR-IV-1, CDB-04, RUN-8); ``cdbKillBgThreads`` cancels the threads in
    launch order.
    """
    fs = Fs()
    trace: list[Any] = []
    blocks = chain(K + 3)
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, trace, gc_delay=0, gc_interval=S // 10))
        env = env_of(db)
        spy = _SpyRegistry(reg)
        env.cdb_registry = spy
        rec = _RecordingLedgerDb(env.cdb_ledger_db)
        env.cdb_ledger_db = rec
        bg.launch_bg_tasks(env)
        assert spy.forked == LABELS
        add_all(db, blocks)
        tip = blocks[2].header.slot
        wait_until(lambda: bg.TraceGCEvent(bg.PerformedGC(tip)) in trace)
        wait_until(lambda: ("garbage_collect", tip) in rec.calls)
        # Each notification: ``tryTakeSnapshot``, then ``garbageCollect`` of its slot.
        calls = list(rec.calls)
        assert len(calls) % 2 == 0 and calls[-1] == ("garbage_collect", tip)
        for i in range(0, len(calls), 2):
            assert calls[i] == ("try_take_snapshot", None)
            assert calls[i + 1][0] == "garbage_collect"
        assert imm_hashes(db) == [b.header.hash for b in blocks[:3]]
        member = get_is_member(env.cdb_volatile_db)
        assert [member(b.header.hash) for b in blocks] == [False, False, True, True, True]
        env.cdb_kill_bg_threads.read()()
        assert spy.cancelled == LABELS
        for t in spy.threads:
            wait_until(lambda t=t: t._done.is_set())


class _StoreBackedLedgerDb:
    """A LedgerDB whose backend has a job (vibe-only ``backend_maintenance``): a real store's
    maintenance loop. Its ``close_db`` closes the LedgerDB and then the store, the order of
    the sqlite backend's ``release_resources`` (``closeDB``, Impl.hs:430-466).
    """

    def __init__(
        self, ldb: Any, body: Callable[[], None], close_store: Callable[[], None]
    ) -> None:
        self._ldb = ldb
        self._body = body
        self._close_store = close_store

    def backend_maintenance(self) -> Callable[[], None]:
        return self._body

    def close_db(self) -> None:
        self._ldb.close_db()
        self._close_store()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ldb, name)


def test_a_backend_job_is_a_linked_thread_that_ends_before_the_store_closes(tmp_path: Any) -> None:
    """VNODE-780: a LedgerDB backend's own job (the sqlite store's ``run_maintenance``) is
    forked after ``ChainDB.ledgerDbTaskWatcher`` as a linked thread of ``cdbRegistry`` and
    cancelled after it by ``cdbKillBgThreads``, so on ``closeDB`` the loop has ended, with
    no driver left, before the store closes: Haskell's ``closeDB`` kills the background
    threads before it closes the LedgerDB (Impl.hs:430-466), and ``closeRegistry``
    releases threads before resources (``closeRegistry``, resource-registry 0.4.0.0 src/Control/ResourceRegistry.hs:648-701).
    """
    from vibe.cardano.ledger.state_store.store import StateStore

    store = StateStore.open(tmp_path / "store")
    exited = threading.Event()
    order: list[Any] = []

    def body() -> None:
        try:
            store.run_maintenance()
        finally:
            order.append("loop ended")
            exited.set()

    def close_store() -> None:
        order.append(("store.close", exited.is_set(), bool(store._maint_drivers)))
        store.close()

    fs = Fs()
    trace: list[Any] = []
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, trace))
        env = env_of(db)
        spy = _SpyRegistry(reg)
        env.cdb_registry = spy
        env.cdb_ledger_db = _StoreBackedLedgerDb(env.cdb_ledger_db, body, close_store)
        bg.launch_bg_tasks(env)
        forked = [*LABELS[:2], "LedgerDB.storeMaintenance", *LABELS[2:]]
        assert spy.forked == forked
        wait_until(lambda: bool(store._maint_drivers))  # the loop is the store's driver
        impl.close_db(db.handle)
        assert spy.cancelled == forked
    assert order == ["loop ended", ("store.close", True, False)]


def test_a_copy_onto_a_closed_immutable_db_fails_at_the_tip_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """M7.6.9g: ``copyToImmutableDB`` reads the ImmutableDB's tip slot before each block
    (``atomically $ ImmutableDB.getTipSlot``, Background.hs:194 at 88ae3dbc; only the
    ``assert`` after it is dropped under ``-O``), so when the other writer's cancel has
    closed the ImmutableDB (``modifyOpenState``, ImmutableDB/Impl/State.hs:191-226) the
    copy fails there with ``ClosedDBError``, before it reads a block from the VolatileDB.
    """
    fs = Fs()
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, []))
        runner = run_runner(reg, internal)
        add_all(db, chain(K + 3))
        runner.cancel_thread()
        env = env_of(db)
        assert env.cdb_chain.read().ic_without_time.length() > K  # blocks to copy
        read: list[Any] = []
        real = bg.get_known_block_component

        def spy(*a: Any, **kw: Any) -> Any:
            read.append(a)
            return real(*a, **kw)

        monkeypatch.setattr(bg, "get_known_block_component", spy)
        from vibe.cardano.storage.immutable_db.api import ClosedDBError as ImmutableClosed

        try:
            env.cdb_immutable_db.close_db()
            with pytest.raises(ImmutableClosed):
                bg.copy_to_immutable_db(env)
        finally:
            impl.close_db(db.handle)
        assert read == []


def test_launch_needs_a_registry() -> None:
    fs = Fs()
    with with_registry() as reg:
        db, _ = open_internal(mk_args(reg, fs, []))
        env = env_of(db)
        env.cdb_registry = None
        with pytest.raises(ValueError, match="cdbRegistry"):
            bg.launch_bg_tasks(env)


def test_launch_needs_a_snapshot_delay_rng() -> None:
    """``cdbsSnapshotDelayRNG = noDefault`` (Args.hs:137): refused before any thread is forked.

    Haskell cannot build the complete arguments without the RNG; vibe's
    record defaults it to ``None``, so ``openDBInternal args True`` refuses
    it before opening anything and ``launch_bg_tasks`` before forking. With
    the background threads off (the q-s-m's ``openDBInternal args False``)
    no RNG is drawn from, and the ChainDB opens.
    """
    fs = Fs()
    trace: list[Any] = []
    with with_registry() as reg:
        args = mk_args(reg, fs, trace)
        no_rng = dataclasses.replace(
            args, specific=dataclasses.replace(args.specific, snapshot_delay_rng=None)
        )
        with pytest.raises(ValueError, match="cdbsSnapshotDelayRNG"):
            open_internal(no_rng, launch=True)
        assert trace == []  # not even ``StartedOpeningDB``
        db, _ = open_internal(no_rng)
        env = env_of(db)
        spy = _SpyRegistry(reg)
        env.cdb_registry = spy
        with pytest.raises(ValueError, match="cdbsSnapshotDelayRNG"):
            bg.launch_bg_tasks(env)
        assert spy.forked == []


def test_a_failing_background_thread_reaches_the_registry_owner() -> None:
    """``forkLinkedThread``: the copy runner's exception is re-raised in the owner (Background.hs:112-143).

    A block on ``cdbChain`` the VolatileDB lacks makes ``copyToImmutableDB``
    throw (Background.hs:195-197); the linked thread delivers it.
    """
    from vibe.cardano.consensus.header_validation import HeaderWithTime
    from vibe.cardano.storage.volatile_db.api import MissingBlockError

    fs = Fs()
    blocks = chain(K + 1)
    with pytest.raises(ExceptionInLinkedThread) as e:
        with with_registry() as reg:
            db, _ = open_internal(mk_args(reg, fs, []))
            env = env_of(db)
            bg.launch_bg_tasks(env)
            frag = env.cdb_chain.read().ic_without_time
            for b in blocks:
                frag = frag.add_block(b.header)
            env.cdb_chain.write(
                InternalChain(
                    frag, frag.map_anchored_fragment(lambda h: HeaderWithTime(h, h.slot))
                )
            )
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                time.sleep(0.01)
    assert e.value.label == "ChainDB.copyToImmutableDBRunner"
    assert isinstance(e.value.exception, MissingBlockError)
    assert not db.is_open()  # closing the registry closed the ChainDB


def test_bg_tasks_over_the_real_ledger_db_survive_the_watcher() -> None:
    """The watcher's first notification over the real V2 LedgerDB (Background.hs:321-341).

    ``tryTakeSnapshot`` (V2.hs:357-441, m7.6.4d) only enqueues a request, so
    the watcher goes on to garbage-collect; the ``snapshotRunner`` serves the
    queue (m7.6.7c, ``test_snapshot_runner.py``).
    """
    fs = Fs()
    blocks = chain(K + 3)
    try:
        with with_registry() as reg:
            db, _ = open_internal(mk_args(reg, fs, [], gc_delay=0, gc_interval=S // 10), True)
            add_all(db, blocks)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                time.sleep(0.01)
    except ExceptionInLinkedThread as e:
        assert e.label == "ChainDB.ledgerDbTaskWatcher"
        raise e.exception from None


def test_the_ledger_db_watcher_waits_at_origin_however_many_commits_wake_it() -> None:
    """``ledgerDbTaskWatcher``: ``wInitial = Nothing`` and a reader that blocks at ``Origin`` (Background.hs:331-335).

    ``runWatcher`` first reads with ``atomically getA`` (STM.hs:132-136), which
    blocks until the trigger leaves ``Origin`` however long that takes. Here
    1,100 writes of ``Origin`` wake the first read, past ``atomically``'s
    default of 1000 attempts; then the first slot is notified: ``tryTakeSnapshot``
    and ``garbageCollect`` of that slot (:336-340).
    """
    from dataclasses import replace
    from types import SimpleNamespace

    from vibe.core.resource_registry import fork_linked_watcher

    calls: list[tuple[str, Any]] = []
    ldb = SimpleNamespace(
        try_take_snapshot=lambda: calls.append(("try_take_snapshot", None)),
        garbage_collect=lambda slot: calls.append(("garbage_collect", slot)),
    )
    trigger = bg.new_ledger_db_tasks_trigger()
    watcher = bg.ledger_db_task_watcher(SimpleNamespace(cdb_ledger_db=ldb), trigger)  # type: ignore[arg-type]
    assert watcher.w_initial is None  # ``wInitial = Nothing``
    attempts = [0]
    woke = threading.Event()

    def counted(tx: Any) -> int:
        attempts[0] += 1
        woke.set()
        return watcher.w_reader(tx)

    with with_registry() as reg:
        fork_linked_watcher(reg, "ChainDB.ledgerDbTaskWatcher", replace(watcher, w_reader=counted))
        assert woke.wait(3.0)
        for i in range(1100):
            woke.clear()
            bg.trigger_ledger_db_tasks(trigger, ORIGIN)
            assert woke.wait(3.0), f"no new attempt after write {i} ({attempts[0]} attempts)"
        assert attempts[0] > 1000 and calls == []
        bg.trigger_ledger_db_tasks(trigger, 7)
        wait_until(lambda: calls == [("try_take_snapshot", None), ("garbage_collect", 7)])


# ---------------------------------------------------------------------------
# The switchTo race (ChainSel.hs:907-958)
# ---------------------------------------------------------------------------


class _ContendedLock:
    """``FollowerEnv.lock`` (the ``cdbChain`` lock), telling when one thread finds it taken.

    The copier's first acquire is tried without blocking; if another thread
    holds the lock (``switchTo``'s section), ``contended`` is set before the
    copier blocks. Every other use is the real lock's (a re-entrant
    ``MaskedLock`` since M7.7.12f).
    """

    def __init__(self, real: Any, copier: list[int], contended: threading.Event) -> None:
        self._real = real
        self._copier = copier
        self._contended = contended

    def __enter__(self) -> Any:
        if self._copier and threading.get_ident() == self._copier[0]:
            if not self._real.try_acquire():
                self._contended.set()
                self._real.__enter__()
            return self
        self._real.__enter__()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._real.release()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def test_a_copy_cannot_land_between_switch_to_read_and_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``switchTo`` reads and writes ``cdbChain`` in one transaction (ChainSel.hs:907-958).

    ``copyToImmutableDB`` runs on its own thread (Background.hs:161-227).
    Here a copy is started, on another thread, after ``switchTo`` read
    ``cdbChain`` and before it publishes (in ``forkerCommit``). Haskell's single
    STM transaction orders the copy wholly before or after the switch: after
    both, ``cdbChain`` is anchored at the ImmutableDB tip and holds no copied
    header, and a second copy does not throw. A switch that read the chain
    outside the copy's exclusion would write the copied headers back.

    The commit waits until the copy has either finished (a switch that does
    not exclude it) or found the ``cdbChain`` lock taken (one that does), so
    the outcome does not depend on a time window.
    """
    fs = Fs()
    blocks = chain(K + 3)
    with with_registry() as reg:
        db, internal = open_internal(mk_args(reg, fs, []))
        runner = run_runner(reg, internal)
        env = env_of(db)
        add_all(db, blocks[:-1])  # k + 2 selected: a copy would copy 2
        real_commit = v2_forker.V2Forker.forker_commit
        copier: list[threading.Thread] = []
        copier_ident: list[int] = []
        settled = threading.Event()
        errors: list[BaseException] = []
        monkeypatch.setattr(
            env.follower_env,
            "lock",
            _ContendedLock(env.follower_env.lock, copier_ident, settled),
        )

        def copy() -> None:
            copier_ident.append(threading.get_ident())
            try:
                bg.copy_to_immutable_db(env)
            except BaseException as exc:
                errors.append(exc)
            finally:
                settled.set()

        def racing_commit(self: Any, txn: Any) -> Any:
            if not copier:
                t = threading.Thread(target=copy)
                copier.append(t)
                t.start()
                assert settled.wait(10), "the copy neither finished nor met the lock"
            return real_commit(self, txn)

        monkeypatch.setattr(v2_forker.V2Forker, "forker_commit", racing_commit)
        add_all(db, blocks[-1:])
        copier[0].join(10)
        assert not copier[0].is_alive() and errors == []
        ic = env.cdb_chain.read()
        imm = env.cdb_immutable_db
        assert ic.ic_without_time.anchor == get_tip_anchor(imm)
        copied = set(imm_hashes(db))
        assert not any(h.hash in copied for h in ic.ic_without_time.to_oldest_first())
        assert internal.int_copy_to_immutable_db() == get_tip_anchor(imm).slot
        assert db.get_tip_point() == pt(blocks[-1])
        runner.cancel_thread()
