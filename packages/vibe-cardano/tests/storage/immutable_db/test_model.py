"""The ImmutableDB against its model: the ``AppendBlock``,
``GetBlockComponent``, ``GetTip``, ``GetBlockAtOrAfterPoint`` and ``Reopen``
commands of Haskell's state-machine test, ported to a Hypothesis
``RuleBasedStateMachine``.

Haskell: ``Test.Ouroboros.Storage.ImmutableDB.StateMachine`` (``generateCmd``,
StateMachine.hs:551-700) and ``Test.Ouroboros.Storage.ImmutableDB.Model``
(``lookupBlock``, Model.hs:190-218; ``appendBlockModel``, Model.hs:521-540;
``getBlockAtOrAfterPointModel``, Model.hs:683-700; ``insertInSlot``,
Model.hs:109-122). Streaming, ``DeleteAfter``, ``Migrate`` and corruption
come with the modules that implement them (M7.2.2, M7.2.4). Reopen here
reopens at the tip's chunk without validation (validation is M7.2.2), which
is what validation finds for an uncorrupted DB.

The chunks are 5 slots with room for an EBB and the cache keeps 2 past
chunks, so the generated runs cross many chunks and evict and expire
constantly (the fake clock jumps past the expiry time on ``expire``).
Deterministic given Hypothesis' seed, as Antithesis needs.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any

from hypothesis import HealthCheck, event, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, precondition, rule

from vibe.cardano.consensus.block.real_point import RealPoint
from vibe.cardano.network.block import ORIGIN, Origin, Point
from vibe.cardano.storage.fs.api import AllowExisting
from vibe.cardano.storage.immutable_db import api
from vibe.cardano.storage.immutable_db.api import (
    AppendBlockNotNewerThanTipError,
    BlockComponent,
    EmptySlot,
    NewerThanTip,
    SeekBlockError,
    Tip,
    WrongHash,
)
from vibe.cardano.storage.immutable_db.cache import CacheConfig
from vibe.cardano.storage.immutable_db.chunks import simple_chunk_info, slot_no_of_ebb
from vibe.cardano.storage.immutable_db.state import DbOpen

from .imm_db import index_of, open_db_at
from .synthetic_block import SynBlock, SynCodec, encode_header, is_valid, mk_block

EPOCH_SIZE = 5
CHUNK_INFO = simple_chunk_info(EPOCH_SIZE)
CACHE = CacheConfig(past_chunks_to_cache=2, expire_unused_after=10)
CODEC = SynCodec()

ALL_COMPONENTS = api.tuple_component(
    BlockComponent.GET_VERIFIED_BLOCK,
    BlockComponent.GET_BLOCK,
    BlockComponent.GET_RAW_BLOCK,
    BlockComponent.GET_HEADER,
    BlockComponent.GET_RAW_HEADER,
    BlockComponent.GET_HASH,
    BlockComponent.GET_SLOT,
    BlockComponent.GET_IS_EBB,
    BlockComponent.GET_BLOCK_SIZE,
    BlockComponent.GET_HEADER_SIZE,
    BlockComponent.GET_NESTED_CTXT,
)
"""Haskell: ``allComponents`` (StateMachine.hs)."""


def all_components(blk: SynBlock) -> tuple[Any, ...]:
    """What ``ALL_COMPONENTS`` must return for ``blk``: the model's
    ``extractBlockComponent`` (Model.hs:543-559).
    """
    raw = CODEC.encode_disk(blk)
    h = blk.header
    return (
        blk,
        blk,
        raw,
        h,
        encode_header(h),
        h.hash,
        h.slot,
        h.ebb_epoch is not None,
        len(raw),
        len(encode_header(h)),
        (raw[:2], len(raw)),
    )


def block_tip(blk: SynBlock) -> Tip:
    h = blk.header
    return Tip(h.slot, h.ebb_epoch is not None, h.block_no, h.hash)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class ImmutableDBMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.dir = Path(tempfile.mkdtemp(prefix="immdb-model-"))
        self.clock = Clock()
        self.salt = 0
        # Model.hs DBModel{dbmSlots}: slot -> [ebb?, block?] in order.
        self.slots: dict[int, list[SynBlock]] = {}
        self.blocks: list[SynBlock] = []
        self.db: Any = None

    @initialize()
    def open_empty(self) -> None:
        self.db = self._open(0, ORIGIN, AllowExisting.MUST_BE_NEW)

    def _open(self, chunk: int, tip: Tip | Origin, existing: AllowExisting) -> Any:
        return open_db_at(
            self.dir,
            chunk_info=CHUNK_INFO,
            codec=CODEC,
            chunk=chunk,
            tip=tip,
            existing=existing,
            cache_config=CACHE,
            check_integrity=is_valid,
            clock=self.clock,
        )

    def teardown(self) -> None:
        if self.db is not None:
            self.db.close_db()
        shutil.rmtree(self.dir, ignore_errors=True)

    # -- the model -----------------------------------------------------------

    @property
    def tip_block(self) -> SynBlock | None:
        """Model.hs ``dbmTipBlock``."""
        return self.blocks[-1] if self.blocks else None

    def model_tip(self) -> Tip | Origin:
        b = self.tip_block
        return ORIGIN if b is None else block_tip(b)

    def last_slot(self) -> int:
        b = self.tip_block
        return 0 if b is None else b.header.slot

    def lookup(self, pt: RealPoint) -> SynBlock | Any:
        """Model.hs ``lookupBlock``: the block, or the expected MissingBlock
        constructor with its distinguishing data.
        """
        in_slot = self.slots.get(pt.slot)
        if in_slot is not None:
            for b in in_slot:
                if b.header.hash == pt.hash:
                    return b
            return ("WrongHash", tuple(b.header.hash for b in in_slot))
        tip = self.model_tip()
        if isinstance(tip, Origin) or pt.slot > tip.slot_no:
            return ("NewerThanTip", api.tip_to_point(tip))
        return ("EmptySlot",)

    def append_model(self, blk: SynBlock) -> bool:
        """Model.hs ``appendBlockModel``; ``False`` if it must be refused."""
        tip = self.model_tip()
        if not isinstance(tip, Origin) and api.CompareTip(block_tip(blk)) <= api.CompareTip(tip):
            return False
        self.slots.setdefault(blk.header.slot, []).append(blk)
        self.blocks.append(blk)
        return True

    def next_block_no(self) -> int:
        b = self.tip_block
        return 0 if b is None else b.header.block_no + 1

    # -- commands (StateMachine.hs:551-700) ---------------------------------

    def _append(self, blk: SynBlock) -> None:
        tip_before = self.db.get_tip()
        expected_ok = self.append_model(blk)
        event("append", "accepted" if expected_ok else "refused")
        if expected_ok:
            self.db.append_block(blk)
        else:
            try:
                self.db.append_block(blk)
            except AppendBlockNotNewerThanTipError as e:
                assert e.new_block == RealPoint(blk.header.slot, blk.header.hash)
                assert e.tip == api.tip_to_point(tip_before)
            else:
                raise AssertionError("append of an old block succeeded")
        assert self.db.get_tip() == self.model_tip()

    @rule(data=st.data())
    def append_regular_block(self, data: st.DataObject) -> None:
        """``genAppendRegularBlock``."""
        last = self.last_slot()
        tip = self.tip_block
        last_is_ebb = tip is not None and tip.header.ebb_epoch is not None
        choices = [
            st.integers(0, last),  # in the past: refused
            st.integers(last, last + 10),
            st.integers(last + EPOCH_SIZE, last + 4 * EPOCH_SIZE),  # a later chunk
        ]
        if last_is_ebb:
            # Haskell weighs "the EBB's slot" 7 against 6 for the others.
            choices += [st.just(last)] * 4
        slot = data.draw(st.one_of(choices))
        body = data.draw(st.binary(max_size=40))
        self.salt += 1
        self._append(mk_block(slot, self.next_block_no(), body=body, salt=self.salt))

    @rule(data=st.data())
    def append_ebb(self, data: st.DataObject) -> None:
        """``genAppendEBB``."""
        current_epoch = self.last_slot() // EPOCH_SIZE
        epoch = data.draw(
            st.one_of(st.integers(0, current_epoch), st.integers(current_epoch, current_epoch + 5))
        )
        self.salt += 1
        self._append(
            mk_block(
                slot_no_of_ebb(CHUNK_INFO, epoch),
                self.next_block_no(),
                ebb_epoch=epoch,
                salt=self.salt,
            )
        )

    def _random_point(self, data: st.DataObject, max_slot: int) -> RealPoint:
        """A random point, an existing block's point, or an occupied slot with
        a hash that is not there (``WrongHash``; most interesting for slots
        holding an EBB and a block).
        """
        hashes = st.binary(min_size=32, max_size=32)
        random = st.builds(RealPoint, st.integers(0, max_slot), hashes)
        if not self.blocks:
            return data.draw(random)
        existing = [RealPoint(b.header.slot, b.header.hash) for b in self.blocks]
        occupied = st.builds(RealPoint, st.sampled_from(sorted(self.slots)), hashes)
        options = [random, st.sampled_from(existing), occupied]
        both = sorted(s for s, in_slot in self.slots.items() if len(in_slot) == 2)
        if both:
            options.append(st.builds(RealPoint, st.sampled_from(both), hashes))
        return data.draw(st.one_of(options))

    @rule(data=st.data())
    def get_block_component(self, data: st.DataObject) -> None:
        pt = self._random_point(data, self.last_slot() + 2 * EPOCH_SIZE)
        got = self.db.get_block_component(ALL_COMPONENTS, pt)
        expected = self.lookup(pt)
        event("get_block_component", expected[0] if isinstance(expected, tuple) else "found")
        match expected:
            case SynBlock():
                assert got == all_components(expected)
                assert api.has_block(self.db, pt)
            case ("WrongHash", hashes):
                assert got == WrongHash(pt, hashes)
            case ("NewerThanTip", tip_point):
                assert got == NewerThanTip(pt, tip_point)
            case ("EmptySlot",):
                assert isinstance(got, EmptySlot) and got.point == pt
            case _:
                raise AssertionError(expected)

    @rule()
    def get_tip(self) -> None:
        tip = self.model_tip()
        assert self.db.get_tip() == tip
        assert api.get_tip_point(self.db) == (
            ORIGIN if isinstance(tip, Origin) else Point(tip.slot_no, tip.hash)
        )

    @rule(data=st.data())
    def get_block_at_or_after_point(self, data: st.DataObject) -> None:
        """Model.hs ``getBlockAtOrAfterPointModel``."""
        target = self._random_point(data, self.last_slot())
        got = self.db.get_block_at_or_after_point(target)
        later = sorted(s for s in self.slots if s >= target.slot)
        if not later:
            assert got is (
                SeekBlockError.TIP_IS_ORIGIN
                if not self.slots
                else SeekBlockError.TARGET_NEWER_THAN_TIP
            )
            return
        in_slot = self.slots[later[0]]
        event("get_block_at_or_after_point", f"slot holds {len(in_slot)}")
        found = next((b for b in in_slot if b.header.hash == target.hash), in_slot[0])
        assert got == RealPoint(found.header.slot, found.header.hash)

    @rule()
    def reopen(self) -> None:
        """``Reopen``, at the chunk validation would find: the tip's."""
        st_ = self.db.env.internal_state
        assert isinstance(st_, DbOpen)
        chunk = st_.open_state.current_chunk
        self.db.close_db()
        # Every chunk before the current one was finalised by startNewChunk:
        # its primary index has an offset for every slot (EBB slot included)
        # plus the end offset, and it ends at the secondary file's size.
        for past in range(chunk):
            primary_file = (self.dir / f"{past:05d}.primary").read_bytes()
            assert len(primary_file) == 1 + 4 * (EPOCH_SIZE + 2), past
            secondary_size = (self.dir / f"{past:05d}.secondary").stat().st_size
            assert int.from_bytes(primary_file[-4:], "big") == secondary_size
        self.db = self._open(chunk, self.model_tip(), AllowExisting.ALLOW_EXISTING)

    @rule()
    def expire(self) -> None:
        """Time passes: the background expiry drops every past chunk."""
        self.clock.now += CACHE.expire_unused_after + 1
        index_of(self.db).garbage_collect(self.clock.now)
        assert index_of(self.db).cached_chunks()[1] == ()

    @precondition(lambda self: self.db is not None)
    @invariant()
    def cache_invariants(self) -> None:
        assert index_of(self.db).check_invariants() is None


ImmutableDBMachine.TestCase.settings = settings(
    max_examples=100,
    stateful_step_count=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.filter_too_much],
)
TestImmutableDBModel = ImmutableDBMachine.TestCase
