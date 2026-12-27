"""Tests for ChainFollower with ChainDB-backed chain fragment.

Blocks are synthetic Conway disk blocks (:mod:`vibe.cardano.testing.chain_blocks`)
in the Haskell-format VolatileDB, in memory. A test names its blocks by
number: ``_add(db, n=…, parent=…)`` builds block ``n`` on block ``parent``
(``0`` is genesis) and ``_hash(n)`` is its real hash.
"""

from __future__ import annotations

import asyncio

import pytest

from vibe.cardano.network.chainsync import ORIGIN, Point
from vibe.cardano.storage.chaindb import ChainDB
from vibe.cardano.storage.immutable import ImmutableDB
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import ZERO_HASH, SynthBlock, open_volatile_db, synth_block

_BLOCKS: dict[int, SynthBlock] = {}


def _hash(n: int) -> bytes:
    return ZERO_HASH if n == 0 else _BLOCKS[n].hash


def _hdr(n: int) -> list:
    return [6, b"hdr" + n.to_bytes(4, "big")]


def _add(db: ChainDB, *, n: int, slot: int, block_no: int, parent: int):
    """Add block ``n`` at ``slot`` with ``block_no`` on block ``parent``."""
    blk = synth_block(slot, block_no, _hash(parent), salt=n)
    _BLOCKS[n] = blk
    return db.add_block(**(blk.add_kwargs() | {"header_cbor": _hdr(n)}))


async def _initial_rollback(f) -> None:
    """A new follower is ``FollowerInit``: its first instruction is
    ``RollBack GenesisPoint`` (ouroboros-consensus 88ae3dbc,
    Storage/ChainDB/Impl/Follower.hs:108, 245-246, 286-289; M7.7.7e).
    """
    action, header, point, _ = await f.instruction()
    assert (action, header) == ("roll_backward", None)
    assert point is ORIGIN


@pytest.fixture
def chain_db(tmp_path):
    vol = open_volatile_db()
    imm = ImmutableDB(base_dir=tmp_path / "imm")
    led = LedgerDB()
    db = ChainDB(imm, vol, led, k=10)
    db.start_chain_sel_runner()
    yield db
    db.stop_chain_sel_runner()


class TestFollowerBasic:
    def test_new_follower_at_origin(self, chain_db):
        f = chain_db.new_follower()
        assert f.client_point is ORIGIN or f.client_point == ORIGIN
        assert f._pending_rollback is None

    def test_close_follower(self, chain_db):
        f = chain_db.new_follower()
        assert f.id in chain_db._followers
        chain_db.close_follower(f.id)
        assert f.id not in chain_db._followers

    def test_multiple_followers(self, chain_db):
        f1 = chain_db.new_follower()
        f2 = chain_db.new_follower()
        assert f1.id != f2.id
        assert len(chain_db._followers) == 2


class TestFollowerInstruction:
    @pytest.mark.asyncio
    async def test_await_on_empty(self, chain_db):
        f = chain_db.new_follower()
        await _initial_rollback(f)
        action, _, _, _ = await asyncio.wait_for(f.instruction(), timeout=0.3)
        assert action == "await"

    @pytest.mark.asyncio
    async def test_roll_forward(self, chain_db):
        f = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        await _initial_rollback(f)
        action, header, point, tip = await f.instruction()
        assert action == "roll_forward"
        assert point == Point(slot=1, hash=_hash(1))
        assert header == _hdr(1)

    @pytest.mark.asyncio
    async def test_advances_through_chain(self, chain_db):
        f = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        _add(chain_db, n=2, slot=2, block_no=2, parent=1)
        await _initial_rollback(f)
        a1, _, p1, _ = await f.instruction()
        assert a1 == "roll_forward"
        assert p1 == Point(slot=1, hash=_hash(1))
        a2, _, p2, _ = await f.instruction()
        assert a2 == "roll_forward"
        assert p2 == Point(slot=2, hash=_hash(2))

    @pytest.mark.asyncio
    async def test_two_followers_independent(self, chain_db):
        f1 = chain_db.new_follower()
        f2 = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        _add(chain_db, n=2, slot=2, block_no=2, parent=1)
        await _initial_rollback(f1)
        a1, _, _, _ = await f1.instruction()
        a2, _, _, _ = await f1.instruction()
        assert a1 == "roll_forward"
        assert a2 == "roll_forward"
        await _initial_rollback(f2)
        b1, _, p1, _ = await f2.instruction()
        assert b1 == "roll_forward"
        assert p1 == Point(slot=1, hash=_hash(1))


class TestFollowerForkSwitch:
    @pytest.mark.asyncio
    async def test_rollback_on_fork(self, chain_db):
        f = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        _add(chain_db, n=2, slot=2, block_no=2, parent=1)
        await _initial_rollback(f)
        await f.instruction()  # block 1
        await f.instruction()  # block 2
        # Fork: 1 → 3 (better, block_number=3)
        _add(chain_db, n=3, slot=3, block_no=3, parent=1)
        action, _, point, _ = await f.instruction()
        assert action == "roll_backward"
        assert point == Point(slot=1, hash=_hash(1))
        action2, _, point2, _ = await f.instruction()
        assert action2 == "roll_forward"
        assert point2 == Point(slot=3, hash=_hash(3))

    @pytest.mark.asyncio
    async def test_unaffected_follower_continues(self, chain_db):
        f_affected = chain_db.new_follower()
        f_safe = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        _add(chain_db, n=2, slot=2, block_no=2, parent=1)
        await _initial_rollback(f_affected)
        await _initial_rollback(f_safe)
        await f_affected.instruction()  # block 1
        await f_affected.instruction()  # block 2
        await f_safe.instruction()  # block 1 only
        _add(chain_db, n=3, slot=3, block_no=3, parent=1)
        a_aff, _, _, _ = await f_affected.instruction()
        assert a_aff == "roll_backward"
        # f_safe sits at block 1, the intersection: the anchor of the orphaned
        # suffix, which switchFork's pointOnFragment ignores (Follower.hs:550-564,
        # AnchoredFragment.hs:428-432). It is not rolled back; it rolls forward
        # onto the new chain.
        a_safe, _, p_safe, _ = await f_safe.instruction()
        assert a_safe == "roll_forward"
        assert p_safe == Point(slot=3, hash=_hash(3))


class TestFollowerFindIntersect:
    @pytest.mark.asyncio
    async def test_intersect_with_known_point(self, chain_db):
        f = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        _add(chain_db, n=2, slot=2, block_no=2, parent=1)
        point, tip = await f.find_intersect(
            [
                Point(slot=2, hash=_hash(2)),
                Point(slot=1, hash=_hash(1)),
            ]
        )
        assert point == Point(slot=2, hash=_hash(2))
        assert f.client_point == Point(slot=2, hash=_hash(2))

    @pytest.mark.asyncio
    async def test_no_offered_point_on_our_chain_is_not_found(self, chain_db):
        """NET-9: ``forward`` is ``findM checkIfPointOnChain`` over the
        client's points (ChainDB/Impl/Follower.hs:444-489), so an unmatched
        list is ``Nothing`` (MsgIntersectNotFound) and the follower stays
        where it was. It used to answer Origin, which the client had not
        offered, and Haskell's client rejected it as InvalidIntersection.
        """
        f = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        _add(chain_db, n=2, slot=2, block_no=2, parent=1)
        point, _ = await f.find_intersect([Point(slot=1, hash=_hash(1))])
        assert point == Point(slot=1, hash=_hash(1))

        point, tip = await f.find_intersect([Point(slot=99, hash=(99).to_bytes(32, "big"))])

        assert point is None
        assert tip.point == Point(slot=2, hash=_hash(2))
        assert f.client_point == Point(slot=1, hash=_hash(1))

    @pytest.mark.asyncio
    async def test_a_known_hash_at_another_slot_is_not_on_our_chain(self, chain_db):
        """A point is a (slot, hash) pair: a matching hash with the wrong slot
        names no block of ours.
        """
        f = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        point, _ = await f.find_intersect([Point(slot=7, hash=_hash(1))])
        assert point is None

    @pytest.mark.asyncio
    async def test_offered_origin_is_found_after_unknown_points(self, chain_db):
        """Genesis is on every chain, so an offered Origin is found when no
        earlier offered point is.
        """
        f = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        point, _ = await f.find_intersect([Point(slot=99, hash=(99).to_bytes(32, "big")), ORIGIN])
        assert point is ORIGIN or point == ORIGIN

    @pytest.mark.asyncio
    async def test_the_first_offered_point_on_our_chain_wins(self, chain_db):
        f = chain_db.new_follower()
        _add(chain_db, n=1, slot=1, block_no=1, parent=0)
        _add(chain_db, n=2, slot=2, block_no=2, parent=1)
        point, _ = await f.find_intersect(
            [
                Point(slot=99, hash=(99).to_bytes(32, "big")),
                Point(slot=1, hash=_hash(1)),
                Point(slot=2, hash=_hash(2)),
            ]
        )
        assert point == Point(slot=1, hash=_hash(1))
