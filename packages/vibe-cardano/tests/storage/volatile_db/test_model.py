"""Stateful property test against a port of Haskell's VolatileDB test model.

The model is ``Test.Ouroboros.Storage.VolatileDB.Model``
(vendor/ouroboros-consensus/ouroboros-consensus/test/storage-test/Test/Ouroboros/Storage/VolatileDB/Model.hs):
the DB is a map from file id to the list of blocks in that file
(``DBModel``, Model.hs:76-99), ``putBlockModel`` appends to the highest file
and starts a new one when it is full (``restoreInvariants``, Model.hs:133-152;
``putBlockModel``, Model.hs:311-333), ``garbageCollectModel`` drops every file
but the current one whose highest slot is below the GC slot (Model.hs:335-350),
and a corruption truncates its file to the blocks that end at or before the
damaged byte (``runCorruption``, Model.hs:389-427). The commands follow
``StateMachine.hs``: put, GC, close and reopen, and corrupt then reopen.

Per the M7 plan this is a property test, not a verification against Haskell;
the Haskell-written fixture tests are. The Hypothesis rules are deterministic
for a given seed and run on :class:`~vibe.cardano.testing.fakes.fs.SimHasFS`.
"""

from __future__ import annotations

import random

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from vibe.cardano.network.block import NO_MAX_SLOT_NO, MaxSlotNo
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs, open_db
from vibe.cardano.storage.volatile_db.types import BlockValidationPolicy, mk_blocks_per_file
from vibe.cardano.testing.fakes.fs import SimHasFS

from .synthetic_block import synthetic_block

PER_FILE = 3


def _pool(n: int = 24, seed: int = 464):
    """Blocks with random slots and random predecessors (forks included)."""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        prev = rng.choice(out).header.hash if out and rng.random() < 0.9 else None
        out.append(synthetic_block(rng.randrange(0, 40), i, prev, filler=rng.randrange(0, 64)))
    return out


POOL = _pool()
RAWS = frozenset(b.raw for b in POOL)


class VolatileDBMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.fs = SimHasFS()
        self.model: dict[int, list] = {0: []}  # initDBModel (Model.hs:101-108)
        self.db = self._open()

    def _open(self):
        # ValidateAll with an integrity check that knows the original bytes,
        # standing in for the TestBlock check of StateMachine.hs, so that a
        # flipped byte that still decodes is caught too.
        return open_db(
            VolatileDbArgs(
                check_integrity=lambda blk: blk.raw in RAWS,
                codec=CardanoVolatileCodec(),
                has_fs=self.fs,
                max_blocks_per_file=mk_blocks_per_file(PER_FILE),
                validation_policy=BlockValidationPolicy.VALIDATE_ALL,
            )
        )

    # -- model ------------------------------------------------------------

    def _current(self) -> int:
        return max(self.model)

    def _restore_invariants(self) -> None:
        if not self.model:
            self.model[0] = []
            return
        cur = self._current()
        if len(self.model[cur]) == PER_FILE:
            self.model[cur + 1] = []

    def _stored(self) -> dict[bytes, object]:
        return {b.header.hash: b for f in self.model.values() for b in f}

    # -- commands ---------------------------------------------------------

    @rule(i=st.integers(0, len(POOL) - 1))
    def put_block(self, i: int) -> None:
        blk = POOL[i]
        self.db.put_block(blk)
        if blk.header.hash not in self._stored():
            self.model[self._current()].append(blk)
            self._restore_invariants()

    @rule(slot=st.integers(0, 45))
    def garbage_collect(self, slot: int) -> None:
        self.db.garbage_collect(slot)
        cur = self._current()
        self.model = {
            fid: blocks
            for fid, blocks in self.model.items()
            if fid == cur or not max((b.header.slot for b in blocks), default=-1) < slot
        }

    @rule()
    def reopen(self) -> None:
        self.db.close_db()
        self.db = self._open()
        self._restore_invariants()

    @rule(data=st.data(), drop=st.booleans())
    def corrupt_and_reopen(self, data: st.DataObject, drop: bool) -> None:
        fids = [fid for fid, blocks in self.model.items() if blocks]
        if not fids:
            return
        fid = data.draw(st.sampled_from(fids))
        self.db.close_db()
        f = self.fs.files[(f"blocks-{fid}.dat",)]
        size = len(f)
        if drop:  # DropLastBytes n
            n = data.draw(st.integers(1, size))
            valid = size - n
            del f[valid:]
        else:  # Corrupt offset: flip a byte
            offset = data.draw(st.integers(0, size - 1))
            f[offset] ^= 0xFF
            valid = offset
        kept, end = [], 0
        for b in self.model[fid]:  # fileTruncateTo (Model.hs:229-248)
            if end + len(b.raw) > valid:
                break
            end += len(b.raw)
            kept.append(b)
        self.model[fid] = kept
        self.db = self._open()
        self._restore_invariants()

    # -- observations -----------------------------------------------------

    @invariant()
    def agrees_with_the_model(self) -> None:
        stored = self._stored()
        info = self.db.get_block_info()
        for b in POOL:
            bi = info(b.header.hash)
            assert (bi is not None) == (b.header.hash in stored)
            if bi is not None:
                assert (bi.slot_no, bi.prev_hash) == (b.header.slot, b.header.prev_hash)
        succ = self.db.filter_by_predecessor()
        for b in POOL:
            expected = {
                x.header.hash for x in stored.values() if x.header.prev_hash == b.header.prev_hash
            }
            assert succ(b.header.prev_hash) == expected
        slots = [b.header.slot for b in stored.values()]
        assert self.db.get_max_slot_no() == (MaxSlotNo(max(slots)) if slots else NO_MAX_SLOT_NO)
        on_disk = {int(p[0][7:-4]) for p in self.fs.files}
        assert on_disk == set(self.model)
        for fid, blocks in self.model.items():
            assert bytes(self.fs.files[(f"blocks-{fid}.dat",)]) == b"".join(b.raw for b in blocks)

    def teardown(self) -> None:
        self.db.close_db()


VolatileDBMachine.TestCase.settings = settings(
    max_examples=60, stateful_step_count=40, deadline=None
)
TestVolatileDBModel = VolatileDBMachine.TestCase
