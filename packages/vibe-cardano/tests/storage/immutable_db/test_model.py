"""The ImmutableDB against its model: the ``AppendBlock``,
``GetBlockComponent``, ``GetTip``, ``GetBlockAtOrAfterPoint``, ``Reopen``
and ``Corruption`` commands of Haskell's state-machine test, ported to a
Hypothesis ``RuleBasedStateMachine``.

Haskell: ``Test.Ouroboros.Storage.ImmutableDB.StateMachine`` (``generateCmd``,
StateMachine.hs:551-700; ``Reopen``/``Corruption``, StateMachine.hs:269-287)
and ``Test.Ouroboros.Storage.ImmutableDB.Model`` (``lookupBlock``,
Model.hs:190-218; ``appendBlockModel``, Model.hs:521-540;
``getBlockAtOrAfterPointModel``, Model.hs:683-700; ``insertInSlot``,
Model.hs:109-122; ``reopenModel``, Model.hs:445-448;
``simulateCorruptions``, Model.hs:313-437). Streaming, ``DeleteAfter`` and
``Migrate`` come with the modules that implement them (M7.2.4). ``Reopen``
closes the DB and opens it with ``open_db`` under a random validation
policy; ``Corruption`` deletes, cuts or changes a byte of some DB files and
reopens with ``VALIDATE_ALL_CHUNKS``, and the model rolls back to the last
block before the first broken one.

The blocks form a chain (each one's previous hash is the tip's hash), as
validation checks. The integrity check accepts exactly the blocks appended
(Haskell's ``testBlockIsValid`` recomputes the hashes of the header and the
body, which a changed byte breaks).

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
from vibe.cardano.network.block import GENESIS_HASH, ORIGIN, BlockHash, ChainHash, Origin, Point
from vibe.cardano.storage.fs.api import AllowExisting, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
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
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs, open_db
from vibe.cardano.storage.immutable_db.state import DbOpen
from vibe.cardano.storage.immutable_db.types import ValidationPolicy

from .imm_db import index_of, open_db_at
from .synthetic_block import SynBlock, SynCodec, encode_header, mk_block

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
        # The disk encodings of every block appended (the integrity check).
        self.written: set[bytes] = set()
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
            check_integrity=self.is_valid,
            clock=self.clock,
        )

    def is_valid(self, blk: SynBlock) -> bool:
        """``testBlockIsValid``: the block is one that was appended, unchanged."""
        return CODEC.encode_disk(blk) in self.written

    def _open_validated(self, policy: ValidationPolicy) -> Any:
        """``open`` with ``immValidationPolicy = policy`` (StateMachine.hs:231-236)."""
        return open_db(
            ImmutableDbArgs(
                has_fs=io_has_fs(MountPoint(str(self.dir))),
                chunk_info=CHUNK_INFO,
                codec_config=CODEC,
                check_integrity=self.is_valid,
                cache_config=CACHE,
                validation_policy=policy,
                spawn=None,
            ),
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

    def next_prev_hash(self) -> ChainHash:
        b = self.tip_block
        return GENESIS_HASH if b is None else BlockHash(b.header.hash)

    def roll_back_to(self, keep: int) -> None:
        """Model.hs ``rollBackToTip``: keep the first ``keep`` blocks."""
        self.blocks = self.blocks[:keep]
        self.slots = {}
        for b in self.blocks:
            self.slots.setdefault(b.header.slot, []).append(b)

    # -- commands (StateMachine.hs:551-700) ---------------------------------

    def _append(self, blk: SynBlock) -> None:
        tip_before = self.db.get_tip()
        expected_ok = self.append_model(blk)
        event("append", "accepted" if expected_ok else "refused")
        if expected_ok:
            self.written.add(CODEC.encode_disk(blk))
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
        self._append(
            mk_block(
                slot,
                self.next_block_no(),
                body=body,
                salt=self.salt,
                prev_hash=self.next_prev_hash(),
            )
        )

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
                prev_hash=self.next_prev_hash(),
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

    @rule(policy=st.sampled_from(ValidationPolicy))
    def reopen(self, policy: ValidationPolicy) -> None:
        """``Reopen valPol``: close, then ``open_db`` validates. The model is
        unchanged (``reopenModel``).
        """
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
        self.db = self._open_validated(policy)
        assert self.db.get_tip() == self.model_tip()

    # -- Corruption (StateMachine.hs:282-287, Model.hs:313-437) --------------

    def _blocks_in_chunk(self, chunk: int) -> list[int]:
        """Indices in ``self.blocks`` of the blocks of ``chunk``, in order."""
        return [i for i, b in enumerate(self.blocks) if b.header.slot // EPOCH_SIZE == chunk]

    def _blocks_before_chunk(self, chunk: int) -> int:
        """``rollbackToLastFilledSlotBefore``: how many blocks precede ``chunk``."""
        return sum(1 for b in self.blocks if b.header.slot // EPOCH_SIZE < chunk)

    def _keep_after(self, file_name: str, corruption: tuple[str, int]) -> int:
        """``findCorruptionRollBackPoint``: how many blocks survive one
        corruption (``len(self.blocks)`` for ``DontRollBack``).
        """
        number, ext = file_name.split(".")
        chunk = int(number)
        if ext != "chunk":
            return len(self.blocks)  # index files are always recoverable
        kind, n = corruption
        if kind == "delete":
            return self._blocks_before_chunk(chunk)
        in_chunk = self._blocks_in_chunk(chunk)
        if not in_chunk:
            return len(self.blocks)
        sizes = [len(CODEC.encode_disk(self.blocks[i])) for i in in_chunk]
        total = sum(sizes)
        valid_bytes = (0 if n >= total else total - n) if kind == "drop" else n % total
        keep = self._blocks_before_chunk(chunk)
        offset = 0
        for i, size in zip(in_chunk, sizes, strict=True):
            if offset + size > valid_bytes:
                break
            offset += size
            keep = i + 1
        return keep

    @staticmethod
    def _corrupt_file(path: Path, corruption: tuple[str, int]) -> None:
        """``corruptFile`` (TestBlock.hs:924-944)."""
        kind, n = corruption
        if kind == "delete":
            path.unlink()
            return
        data = path.read_bytes()
        if kind == "drop":
            path.write_bytes(data[: max(len(data) - n, 0)])
        elif data:
            at = n % len(data)
            path.write_bytes(data[:at] + bytes([(data[at] + 1) % 256]) + data[at + 1 :])

    @rule(data=st.data())
    def corruption(self, data: st.DataObject) -> None:
        """``Corruption``: close, break some files, reopen validating every
        chunk; the tip is the last block before the earliest broken one.
        """
        files = sorted(p.name for p in self.dir.iterdir())
        chosen = data.draw(st.lists(st.sampled_from(files), min_size=1, unique=True))
        corruptions = [
            (
                f,
                data.draw(
                    st.one_of(
                        st.just(("delete", 0)),
                        st.tuples(st.just("drop"), st.integers(1, 1000)),
                        st.tuples(st.just("corrupt"), st.integers(1, 1000)),
                    )
                ),
            )
            for f in chosen
        ]
        keep = min(self._keep_after(f, c) for f, c in corruptions)
        event("corruption", "rolled back" if keep < len(self.blocks) else "recovered")
        self.db.close_db()
        for f, c in corruptions:
            self._corrupt_file(self.dir / f, c)
        self.roll_back_to(keep)
        self.db = self._open_validated(ValidationPolicy.VALIDATE_ALL_CHUNKS)
        assert self.db.get_tip() == self.model_tip()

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
