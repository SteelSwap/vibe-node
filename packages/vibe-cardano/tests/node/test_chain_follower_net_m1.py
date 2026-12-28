"""M7.7.7d: the live (legacy) chain-sync server always replies, with the stored header (NET-M1).

The live node still serves chain-sync from
``chainsync_protocol.run_chain_sync_server`` over the legacy
``storage/chain_follower.ChainFollower`` until the C2 cutover (M7.7.12). These
tests pin the guarantees of Haskell's server on that path:

* every ``MsgRequestNext`` gets exactly one ``MsgRollForward`` or
  ``MsgRollBackward``, at once or after exactly one ``MsgAwaitReply``
  (``chainSyncServerForFollower``, ouroboros-consensus 88ae3dbc,
  ``Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:126-155``);
* a ``MsgRollForward`` carries the block's stored header bytes, read from the
  VolatileDB or the ImmutableDB when the fragment entry has none
  (``getBlockComponentFromHeader``/``getAnyKnownBlockComponent``,
  ``Storage/ChainDB/Impl/Follower.hs:313-345``, ``Storage/ChainDB/Impl/Query.hs:558-626``);
* on a fork switch only a follower on the orphaned suffix (anchor excluded) is
  sent back to the intersection (``switchFork``, ``Follower.hs:540-564``),
  atomically with the fragment write (``switchTo``, ``Storage/ChainDB/Impl/ChainSel.hs:908-957``);
* exceptions end the server (the mux's ``Left e``), they are not swallowed.

Blocks are synthetic Conway disk blocks (:mod:`vibe.cardano.testing.chain_blocks`)
in the in-memory Haskell-format VolatileDB. Every server reply is decoded with
the Haskell-ported codec (``codec_chain_sync_serialised``,
``Ouroboros/Network/Protocol/ChainSync/Codec.hs:79-214``) in the state the
client awaits it in, and applied to a client model built on the
``AnchoredFragment`` port: a rollback that ``AF.rollback`` refuses is the
client's ``RolledBackPastIntersection`` (``MiniProtocol/ChainSync/Client.hs:1549-1582``,
``attemptRollback`` :2079-2082), and a roll-forward whose header does not
extend the model's head is ``validateEnvelope``'s ``UnexpectedPrevHash`` /
``UnexpectedBlockNo`` (``HeaderValidation.hs:368-390``), which the client
reports as ``InvalidRollForward``. Both disconnect.

The header lookup is also checked against the Haskell ``disk/Block_*`` and
``CardanoNodeToNodeVersion2/Header_*`` goldens of the vendored consensus
submodule (skipped locally without it, a failure on CI).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import threading
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import GENESIS_HASH, ORIGIN, BlockHash, HeaderFields, Point
from vibe.cardano.network.chainsync_codec import codec_chain_sync_serialised
from vibe.cardano.network.chainsync_protocol import (
    ChainSyncStateToken,
    CsMsgAwaitReply,
    CsMsgRequestNext,
    CsMsgRollBackward,
    CsMsgRollForward,
    run_chain_sync_server,
)
from vibe.cardano.serialization import legacy_cbor
from vibe.cardano.storage.cardano_disk import decode_cardano_disk_block
from vibe.cardano.storage.chain_db.api import ChainDbMissingBlock
from vibe.cardano.storage.chain_follower import ChainFollower
from vibe.cardano.storage.chaindb import ChainDB, FragmentEntry
from vibe.cardano.storage.ledger import LedgerDB
from vibe.cardano.testing.chain_blocks import (
    SynthBlock,
    open_immutable_db,
    open_volatile_db,
    synth_block,
)
from vibe.core.protocols.agency import PeerRole

T = ChainSyncStateToken

#: The N2N ``CardanoEras`` index of a Conway header (disk tag 7).
CONWAY_INDEX = 6


# ---------------------------------------------------------------------------
# A ChainDB and named blocks
# ---------------------------------------------------------------------------


def _new_db(tmp: Path, *, k: int = 10) -> ChainDB:
    db = ChainDB(open_immutable_db(tmp / "imm"), open_volatile_db(), LedgerDB(), k=k)
    db.start_chain_sel_runner()
    return db


class Chain:
    """Blocks by name: ``add("3", parent="1")`` builds block ``3`` on block ``1``
    (``None`` is genesis), one block number and one slot after its parent.
    """

    def __init__(self, db: ChainDB) -> None:
        self.db = db
        self.blocks: dict[str, SynthBlock] = {}
        self.names: dict[bytes, str] = {}

    def make(self, name: str, parent: str | None) -> SynthBlock:
        p = self.blocks[parent] if parent is not None else None
        blk = synth_block(
            (p.slot if p else 0) + 1,
            (p.block_no if p else 0) + 1,
            p.hash if p else None,
            salt=name,
        )
        self.blocks[name] = blk
        self.names[blk.hash] = name
        return blk

    def add(self, name: str, parent: str | None, *, header: bool = True) -> Any:
        kw = self.make(name, parent).add_kwargs()
        if not header:
            kw["header_cbor"] = None
        return self.db.add_block(**kw)

    def hash(self, name: str) -> bytes:
        return self.blocks[name].hash

    def point(self, name: str) -> Point:
        b = self.blocks[name]
        return Point(slot=b.slot, hash=b.hash)

    def tip_name(self) -> str | None:
        tip = self.db._tip
        return None if tip is None else self.names[tip.block_hash]

    def parent_name(self, name: str) -> str | None:
        return self.names.get(self.blocks[name].prev_hash)


@pytest.fixture
def chain(tmp_path):
    db = _new_db(tmp_path)
    yield Chain(db)
    db.stop_chain_sel_runner()


# ---------------------------------------------------------------------------
# The Haskell client model
# ---------------------------------------------------------------------------


class RolledBackPastIntersection(Exception):
    """Client.hs:1549-1582: ``attemptRollback`` failed; the client disconnects."""


class InvalidRollForward(Exception):
    """HeaderValidation.hs:368-390 ``UnexpectedPrevHash``/``UnexpectedBlockNo``."""


class ClientModel:
    """The candidate fragment of a Haskell chain-sync client, from genesis."""

    def __init__(self) -> None:
        self.frag: AnchoredFragment[HeaderFields] = AnchoredFragment(ANCHOR_GENESIS)

    def roll_forward(self, raw: bytes) -> None:
        body = legacy_cbor.loads(raw)[0]
        block_no, slot, prev = body[0], body[1], body[2]
        actual_prev = GENESIS_HASH if prev is None else BlockHash(prev)
        if actual_prev != self.frag.head_hash():
            raise InvalidRollForward(f"UnexpectedPrevHash {self.frag.head_hash()} {actual_prev}")
        head_no = self.frag.head_block_no()
        # The synthetic chains start at block number 1, so the number is
        # checked from the second header on (expectedFirstBlockNo is not).
        if isinstance(head_no, int) and block_no != head_no + 1:
            raise InvalidRollForward(f"UnexpectedBlockNo {head_no + 1} {block_no}")
        h = hashlib.blake2b(raw, digest_size=32).digest()
        self.frag = self.frag.add_block(HeaderFields(slot=slot, block_no=block_no, hash=h))

    def roll_backward(self, point: Any) -> None:
        new = self.frag.rollback(point)
        if new is None:
            raise RolledBackPastIntersection(point)
        self.frag = new


class Feed:
    """A mux channel: the client's bytes in, the server's bytes recorded."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue()
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    async def recv(self) -> bytes:
        return await self.queue.get()


class Peer:
    """A Haskell chain-sync client driving ``run_chain_sync_server`` for ``follower``."""

    def __init__(self, follower: Any) -> None:
        self.feed = Feed()
        self.codec = codec_chain_sync_serialised(PeerRole.Initiator)
        self.model = ClientModel()
        self.must_reply = False
        self.replies: list[Any] = []
        self._read = 0
        self.task = asyncio.ensure_future(
            run_chain_sync_server(self.feed, follower=follower, idle_timeout=None)
        )

    async def _next(self, token: ChainSyncStateToken, timeout: float) -> Any:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while len(self.feed.sent) <= self._read:
            if self.task.done():
                self.task.result()
                raise AssertionError("the server ended without replying")
            if loop.time() > deadline:
                raise TimeoutError(f"no reply in {token.value}")
            await asyncio.sleep(0.002)
        data = self.feed.sent[self._read]
        self._read += 1
        return self.codec.decode_in(token, data)

    def _apply(self, msg: Any) -> None:
        if isinstance(msg, CsMsgRollForward):
            assert msg.header.era_index == CONWAY_INDEX
            self.model.roll_forward(msg.header.raw)
        else:
            assert isinstance(msg, CsMsgRollBackward), msg
            self.model.roll_backward(msg.point)
        self.replies.append(msg)

    async def request_next(self, timeout: float = 2.0) -> Any:
        """Send ``MsgRequestNext``; the reply, or ``MsgAwaitReply``."""
        assert not self.must_reply
        self.feed.queue.put_nowait(self.codec.encode(CsMsgRequestNext()))
        msg = await self._next(T.StNextCanAwait, timeout)
        if isinstance(msg, CsMsgAwaitReply):
            self.must_reply = True
        else:
            self._apply(msg)
        return msg

    async def await_reply(self, timeout: float = 2.0) -> Any:
        """The one reply in ``StNext StMustReply``."""
        assert self.must_reply
        msg = await self._next(T.StNextMustReply, timeout)
        self.must_reply = False
        self._apply(msg)
        return msg

    async def close(self) -> None:
        self.task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self.task


def _forward_raw(msg: Any) -> bytes:
    assert isinstance(msg, CsMsgRollForward), msg
    return msg.header.raw


async def _add(chain: Chain, name: str, parent: str | None, **kw: Any) -> Any:
    return await asyncio.to_thread(chain.add, name, parent, **kw)


async def _initial_rollback(peer: Peer) -> None:
    """``FollowerInit`` (ouroboros-consensus 88ae3dbc,
    Storage/ChainDB/Impl/Follower.hs:108, 245-246, 286-289): a new follower's
    first reply is ``MsgRollBackward Origin`` (M7.7.7e).
    """
    r = await peer.request_next()
    assert isinstance(r, CsMsgRollBackward) and r.point == ORIGIN


# ---------------------------------------------------------------------------
# T1/T2: the header of an entry without header data is read from the DB
# ---------------------------------------------------------------------------


async def test_missing_header_is_read_from_the_volatile_db(chain: Chain) -> None:
    """Server.hs:126-133 (``Just update`` → ``sendNext``), Follower.hs:320
    (``GetRawHeader``): ``RollForward 2`` carries block 2's stored header even
    though the fast path stored its fragment entry without one.
    """
    await _add(chain, "1", None)
    await _add(chain, "2", "1", header=False)
    peer = Peer(chain.db.new_follower())
    try:
        await _initial_rollback(peer)
        r1 = await peer.request_next()
        r2 = await peer.request_next()
        assert _forward_raw(r1) == chain.blocks["1"].raw_header
        assert _forward_raw(r2) == chain.blocks["2"].raw_header
        assert peer.model.frag.head_point() == chain.point("2")
        assert isinstance(await peer.request_next(), CsMsgAwaitReply)
    finally:
        await peer.close()


async def test_missing_header_in_must_reply_gets_exactly_one_reply(chain: Chain) -> None:
    """Server.hs:134-142: after ``MsgAwaitReply`` the blocking instruction gives
    exactly one update, sent with the stored header; the server is then back in
    ``StIdle`` and takes the next ``MsgRequestNext``.
    """
    await _add(chain, "1", None)
    peer = Peer(chain.db.new_follower())
    try:
        await _initial_rollback(peer)
        await peer.request_next()
        assert isinstance(await peer.request_next(), CsMsgAwaitReply)
        await _add(chain, "2", "1", header=False)
        r = await peer.await_reply()
        assert _forward_raw(r) == chain.blocks["2"].raw_header
        assert isinstance(await peer.request_next(), CsMsgAwaitReply)
        assert not peer.task.done()
    finally:
        await peer.close()


async def test_fork_switch_rebuild_without_header_data(chain: Chain, monkeypatch) -> None:
    """Follower.hs:430-439, :550-564: a fork switch whose rebuilt fragment has
    no header data (the ``ChainDB.RebuildMissingHeader`` condition) still serves
    ``RollBackward 1``, ``RollForward 3``, ``RollForward 4`` with the stored
    headers, and the client accepts each.
    """
    await _add(chain, "1", None)
    await _add(chain, "2", "1")
    peer = Peer(chain.db.new_follower())
    try:
        await _initial_rollback(peer)
        await peer.request_next()
        await peer.request_next()
        with monkeypatch.context() as m:
            m.setattr(ChainDB, "_extract_header_from_block", staticmethod(lambda _b: None))
            m.setattr(ChainDB, "_stored_wrapped_header", lambda *_a: None, raising=False)
            # 4 first (its parent is missing, so it is only stored), then 3:
            # one switch from 2 to 4, intersection 1, orphaning {2}.
            chain.make("3", "1")
            await _add(chain, "4", "3", header=False)
            await _add(chain, "3", "1", header=False)
        assert chain.tip_name() == "4"
        r = await peer.request_next()
        assert isinstance(r, CsMsgRollBackward) and r.point == chain.point("1")
        assert _forward_raw(await peer.request_next()) == chain.blocks["3"].raw_header
        assert _forward_raw(await peer.request_next()) == chain.blocks["4"].raw_header
        assert peer.model.frag.head_point() == chain.point("4")
    finally:
        await peer.close()


# ---------------------------------------------------------------------------
# T4/T6: switchFork moves only the followers on the orphaned suffix
# ---------------------------------------------------------------------------


async def test_a_follower_behind_the_intersection_is_not_rolled_back(chain: Chain) -> None:
    """``switchFork`` (Follower.hs:550-564); ``prop_switchFork`` "points only
    move backward" (ouroboros-network ``protocols/tests-lib/Test/ChainProducerState.hs:153-173``).
    The follower has served only 1 of 1-2-3; the switch to 2-3'-4'
    (intersection 2, orphaning {3}) leaves it where it is: it is sent 2, 3', 4'
    and no rollback, which its client could not apply.
    """
    for n, p in (("1", None), ("2", "1"), ("3", "2")):
        await _add(chain, n, p)
    peer = Peer(chain.db.new_follower())
    try:
        await _initial_rollback(peer)
        await peer.request_next()
        chain.make("3'", "2")
        await _add(chain, "4'", "3'")
        await _add(chain, "3'", "2")
        assert chain.tip_name() == "4'"
        for name in ("2", "3'", "4'"):
            assert _forward_raw(await peer.request_next()) == chain.blocks[name].raw_header
        assert not any(isinstance(r, CsMsgRollBackward) for r in peer.replies[1:])
    finally:
        await peer.close()


async def test_a_pending_rollback_survives_an_unrelated_second_switch(chain: Chain) -> None:
    """Follower.hs:556-557: ``FollowerInMem (RollBackTo pt)`` is retargeted only
    when ``pt`` is on the old suffix. The follower has served 1-2-3-4. Switch A
    (to 2-3'-4'-5') leaves ``RollBackTo 2``; switch B (to 4'-5''-6'',
    orphaning {5'}) does not touch it, so the client is sent ``RollBackward 2``
    and then 3', 4', 5'', 6''.
    """
    for n, p in (("1", None), ("2", "1"), ("3", "2"), ("4", "3")):
        await _add(chain, n, p)
    peer = Peer(chain.db.new_follower())
    try:
        await _initial_rollback(peer)
        for _ in range(4):
            await peer.request_next()
        chain.make("3'", "2")
        chain.make("4'", "3'")
        await _add(chain, "5'", "4'")
        await _add(chain, "4'", "3'")
        await _add(chain, "3'", "2")
        assert chain.tip_name() == "5'"
        chain.make("5''", "4'")
        await _add(chain, "6''", "5''")
        await _add(chain, "5''", "4'")
        assert chain.tip_name() == "6''"
        r = await peer.request_next()
        assert isinstance(r, CsMsgRollBackward) and r.point == chain.point("2")
        for name in ("3'", "4'", "5''", "6''"):
            assert _forward_raw(await peer.request_next()) == chain.blocks[name].raw_header
    finally:
        await peer.close()


async def test_a_pending_rollback_on_the_old_suffix_is_retargeted(chain: Chain) -> None:
    """Follower.hs:556-557, the other branch: switch A leaves ``RollBackTo 2``;
    switch B (to 1-2''-…-6'', intersection 1) orphans 2 itself, so the pending
    rollback moves to 1.
    """
    for n, p in (("1", None), ("2", "1"), ("3", "2"), ("4", "3")):
        await _add(chain, n, p)
    peer = Peer(chain.db.new_follower())
    try:
        await _initial_rollback(peer)
        for _ in range(4):
            await peer.request_next()
        chain.make("3'", "2")
        chain.make("4'", "3'")
        await _add(chain, "5'", "4'")
        await _add(chain, "4'", "3'")
        await _add(chain, "3'", "2")
        names = ["2''", "3''", "4''", "5''", "6''"]
        parent = "1"
        for name in names:
            chain.make(name, parent)
            parent = name
        for name in reversed(names):
            await _add(chain, name, chain.parent_name(name))
        assert chain.tip_name() == "6''"
        r = await peer.request_next()
        assert isinstance(r, CsMsgRollBackward) and r.point == chain.point("1")
        for name in names:
            assert _forward_raw(await peer.request_next()) == chain.blocks[name].raw_header
    finally:
        await peer.close()


# ---------------------------------------------------------------------------
# T7: prop_switchFork on the follower state
# ---------------------------------------------------------------------------


class _NoDB:
    pass


def _slot(p: Any) -> int:
    return -1 if p is ORIGIN or p == ORIGIN else p.slot


@settings(max_examples=200, deadline=None, derandomize=True)
@given(
    n=st.integers(1, 12),
    data=st.data(),
)
def test_prop_switch_fork(n: int, data: st.DataObject) -> None:
    """``prop_switchFork`` (ouroboros-network ``Test/ChainProducerState.hs:153-173``)
    over ``switchFork`` (Follower.hs:540-564):

    1. the follower's point never moves forward;
    2. a point that moves back comes with a pending rollback (``FollowerBackTo``);
    3. an unchanged point keeps its pending state;

    and consensus's exact rule: the point moves (to the intersection, as a
    pending rollback) iff it is on the orphaned suffix, the anchor excluded.
    The follower's point is its pending rollback target if it has one
    (``RollBackTo pt``), else its client point (``RollForwardFrom pt``).
    """
    chain = [Point(slot=2 * i + 1, hash=bytes([i]) * 32) for i in range(n)]
    i = data.draw(st.integers(0, n - 1), label="intersection")
    removed = {p.hash for p in chain[i + 1 :]}
    ipoint = chain[i]
    pos = data.draw(st.integers(-1, n - 1), label="position")
    point = ORIGIN if pos < 0 else chain[pos]
    pending = data.draw(st.booleans(), label="pending") and pos >= 0
    f = ChainFollower(0, _NoDB())  # type: ignore[arg-type]
    # switchFork acts on FollowerInMem only (Follower.hs:556-560).
    f._state = "mem"
    if pending:
        # A follower with RollBackTo pt; its old client point is past pt.
        f.client_point = chain[-1]
        f._pending_rollback = point  # type: ignore[assignment]
    else:
        f.client_point = point
    before = f._pending_rollback
    f.notify_fork_switch(removed, ipoint)
    after_point = f._pending_rollback if f._pending_rollback is not None else f.client_point
    assert _slot(after_point) <= _slot(point)
    if _slot(after_point) < _slot(point):
        assert f._pending_rollback is not None
    if after_point == point:
        assert f._pending_rollback == before
    on_suffix = isinstance(point, Point) and point.hash in removed
    assert (
        (after_point == ipoint and f._pending_rollback == ipoint)
        if on_suffix
        else (after_point == point and f._pending_rollback == before)
    )


# ---------------------------------------------------------------------------
# T8: chainSyncForkExperiment through the live server
# ---------------------------------------------------------------------------

_OPS = st.lists(
    st.one_of(
        st.just(("ext",)),
        st.just(("req",)),
        st.tuples(st.just("fork"), st.integers(1, 3), st.integers(1, 4)),
    ),
    min_size=1,
    max_size=14,
)


async def _fork_experiment(tmp: Path, ops: list[tuple]) -> None:
    db = _new_db(tmp, k=64)
    chain = Chain(db)
    peer = Peer(db.new_follower())
    counter = 0
    try:
        for op in ops:
            if op[0] == "req":
                if not peer.must_reply:
                    await peer.request_next()
                continue
            parent = chain.tip_name()
            count = 1
            if op[0] == "fork":
                _, depth, count = op
                for _ in range(depth):
                    if parent is None:
                        break
                    parent = chain.parent_name(parent)
            for _ in range(count):
                counter += 1
                name = f"b{counter}"
                before = db._tip
                await _add(chain, name, parent)
                parent = name
                if peer.must_reply and db._tip != before:
                    await peer.await_reply()
        while not peer.must_reply:
            await peer.request_next()
        tip = db._tip
        expected = ORIGIN if tip is None else Point(slot=tip.slot, hash=tip.block_hash)
        assert peer.model.frag.head_point() == expected
    finally:
        await peer.close()
        db.stop_chain_sel_runner()


@settings(
    max_examples=25,
    deadline=None,
    derandomize=True,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(ops=_OPS)
# The T4 shape: a follower behind the intersection.
@example(ops=[("ext",), ("ext",), ("ext",), ("req",), ("fork", 1, 2)])
# The T6 shape: a pending rollback, then a switch above it.
@example(
    ops=[("ext",)] * 4 + [("req",)] * 4 + [("fork", 2, 3), ("fork", 1, 2)],
)
def test_chain_sync_fork_experiment(tmp_path_factory, ops: list[tuple]) -> None:
    """``chainSyncForkExperiment`` (ouroboros-network
    ``protocols/tests-lib/Ouroboros/Network/Protocol/ChainSync/Test.hs:130-155``):
    random interleavings of extensions, forks within k and client requests
    through ``run_chain_sync_server``. The client never disconnects, and once it
    is caught up its head is the server's tip.
    """
    asyncio.run(_fork_experiment(tmp_path_factory.mktemp("fork"), ops))


# ---------------------------------------------------------------------------
# T9: the fragment write and the follower update are one step
# ---------------------------------------------------------------------------


def test_fork_switch_is_atomic_for_a_reading_follower(chain: Chain, monkeypatch) -> None:
    """``switchTo`` (ChainSel.hs:908-957) writes ``cdbChain`` and runs
    ``fhSwitchFork`` in one ``atomically``. A follower reading while the switch
    is in progress sees either the old chain with its old position or the new
    chain with its rollback, never the rollback with the old chain: its answers
    never name an orphaned block.
    """
    chain.add("1", None)
    chain.add("2", "1")
    f = chain.db.new_follower()
    assert f._try_advance()[:3] == ("roll_backward", None, ORIGIN)
    assert f._try_advance()[2] == chain.point("1")
    assert f._try_advance()[2] == chain.point("2")

    entered = threading.Event()
    release = threading.Event()
    original = ChainDB._rebuild_fragment_from_tip

    def slow_rebuild(self: ChainDB, *a: Any, **kw: Any) -> Any:
        entered.set()
        release.wait(2.0)
        return original(self, *a, **kw)

    monkeypatch.setattr(ChainDB, "_rebuild_fragment_from_tip", slow_rebuild)
    chain.make("3", "1")
    chain.add("4", "3")
    switch = threading.Thread(target=chain.add, args=("3", "1"))
    switch.start()
    assert entered.wait(2.0)
    answers: list[Any] = []

    def read() -> None:
        answers.append(f._try_advance())
        answers.append(f._try_advance())

    reader = threading.Thread(target=read)
    reader.start()
    reader.join(0.3)
    release.set()
    switch.join(5.0)
    reader.join(5.0)
    assert not reader.is_alive() and not switch.is_alive()
    assert chain.tip_name() == "4"
    assert [a[0] for a in answers] == ["roll_backward", "roll_forward"]
    assert answers[0][2] == chain.point("1")
    assert answers[1][2] == chain.point("3")


# ---------------------------------------------------------------------------
# T10: exceptions end the server
# ---------------------------------------------------------------------------


async def test_a_missing_block_raises_chain_db_missing_block(chain: Chain) -> None:
    """Query.hs:568-574, 621-626: a block that must exist and is in neither
    database is ``ChainDbMissingBlock``, thrown (``throwIO``) out of the server.
    The follower has not moved past it.
    """
    ghost = synth_block(1, 1, None, salt="ghost")
    entry = FragmentEntry(
        slot=ghost.slot,
        block_hash=ghost.hash,
        block_number=1,
        predecessor_hash=ghost.prev_hash,
        header_cbor=None,
    )
    chain.db.fragment_tvar._write(([entry], {ghost.hash: 0}))
    follower = chain.db.new_follower()
    feed = Feed()
    codec = codec_chain_sync_serialised(PeerRole.Initiator)
    for _ in range(2):
        feed.queue.put_nowait(codec.encode(CsMsgRequestNext()))
    with pytest.raises(ChainDbMissingBlock) as info:
        await asyncio.wait_for(run_chain_sync_server(feed, follower=follower), 2)
    assert info.value.point.hash == ghost.hash
    assert follower.client_point == ORIGIN
    # Only the initial MsgRollBackward Origin (FollowerInit) went out.
    assert len(feed.sent) == 1
    assert isinstance(codec.decode_in(T.StNextCanAwait, feed.sent[0]), CsMsgRollBackward)


class _BrokenFollower:
    id = 0

    async def instruction(self) -> tuple:
        return ("await", None, None, None)

    async def instruction_blocking(self) -> tuple:
        raise RuntimeError("follower failed")


async def test_a_failing_blocking_instruction_ends_the_server() -> None:
    """The server runs in the mux's thread for the protocol; an exception in it
    is the mux's ``Left e`` (``network-mux/src/Network/Mux.hs:607-621``), not a
    clean return that ``_restarting`` would restart in ``StIdle``.
    """
    feed = Feed()
    feed.queue.put_nowait(
        codec_chain_sync_serialised(PeerRole.Initiator).encode(CsMsgRequestNext())
    )
    with pytest.raises(RuntimeError, match="follower failed"):
        await asyncio.wait_for(run_chain_sync_server(feed, follower=_BrokenFollower()), 2)
    assert len(feed.sent) == 1  # MsgAwaitReply


async def test_cancellation_in_must_reply_propagates(chain: Chain) -> None:
    """Cancelling the server while it waits in ``StMustReply`` cancels it; the
    cancellation is not turned into a clean return.
    """
    peer = Peer(chain.db.new_follower())
    await _initial_rollback(peer)
    assert isinstance(await peer.request_next(), CsMsgAwaitReply)
    peer.task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await peer.task
    assert peer.task.cancelled()


# ---------------------------------------------------------------------------
# T11: the header lookup against the Haskell goldens
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[4]
GOLDEN = REPO_ROOT / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
DISK = GOLDEN / "disk"
N2N = GOLDEN / "CardanoNodeToNodeVersion2"


def _goldens() -> list[Path]:
    if not DISK.is_dir():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell goldens {DISK}: check out submodules")
        return []
    return [p for p in sorted(DISK.glob("Block_*")) if "Byron" not in p.name]


def _n2n_header(path: Path) -> bytes:
    return (N2N / f"Header_{path.name.split('_', 1)[1]}").read_bytes()


@pytest.mark.golden
@pytest.mark.parametrize("path", _goldens(), ids=lambda p: p.name)
def test_volatile_header_lookup_matches_the_n2n_golden(tmp_path: Path, path: Path) -> None:
    """``GetNestedCtxt``/``GetRawHeader`` from the VolatileDB (Follower.hs:320,
    330, 342-345; Query.hs:588-596): a Shelley-based ``disk/Block_*`` golden
    put in the VolatileDB is served as exactly the bytes of the matching
    ``CardanoNodeToNodeVersion2/Header_*`` golden (``[era index, #6.24(header)]``,
    ``serialisedHeaderFromPair``/``encodeNodeToNode``).
    """
    blk = decode_cardano_disk_block(path.read_bytes())
    vol = open_volatile_db()
    vol.put_block(blk)
    db = ChainDB(open_immutable_db(tmp_path / "imm"), vol, LedgerDB(), k=10)
    wrapped = db._stored_wrapped_header(blk.header.hash, blk.header.slot)
    assert wrapped is not None
    assert legacy_cbor.dumps(wrapped) == _n2n_header(path)


@pytest.mark.golden
@pytest.mark.parametrize("path", _goldens(), ids=lambda p: p.name)
async def test_immutable_header_lookup_matches_the_n2n_golden(tmp_path: Path, path: Path) -> None:
    """``getAnyBlockComponent`` (Query.hs:597-620): a block not in the
    VolatileDB whose slot is at or below the ImmutableDB tip is read from the
    ImmutableDB, with the same bytes as the N2N header golden.
    """
    blk = decode_cardano_disk_block(path.read_bytes())
    imm = open_immutable_db(tmp_path / "imm", first_chunk=blk.header.slot // 100)
    imm.append_block(blk)
    db = ChainDB(imm, open_volatile_db(), LedgerDB(), k=10)
    wrapped = db._stored_wrapped_header(blk.header.hash, blk.header.slot)
    assert wrapped is not None
    assert legacy_cbor.dumps(wrapped) == _n2n_header(path)


async def test_header_lookup_misses(tmp_path: Path) -> None:
    """Query.hs:597-620, every ``Nothing``: not in the VolatileDB and the
    ImmutableDB empty (``NotOrigin slot > Origin``); past the ImmutableDB tip;
    at or below it but not there (``eitherToMaybe`` of the ImmutableDB's
    ``Left``).
    """
    imm = open_immutable_db(tmp_path / "imm")
    db = ChainDB(imm, open_volatile_db(), LedgerDB(), k=10)
    stored = synth_block(5, 1, None, salt="stored")
    other = synth_block(3, 1, None, salt="other")
    assert db._stored_wrapped_header(stored.hash, stored.slot) is None
    imm.append_block(decode_cardano_disk_block(stored.raw))
    assert db._stored_wrapped_header(stored.hash, stored.slot) == [
        CONWAY_INDEX,
        legacy_cbor.CBORTag(24, stored.raw_header),
    ]
    assert db._stored_wrapped_header(other.hash, 6) is None
    assert db._stored_wrapped_header(other.hash, other.slot) is None


@pytest.mark.golden
@pytest.mark.parametrize("name", ["Block_Byron_regular", "Block_Byron_EBB"])
async def test_immutable_byron_header_keeps_its_bytes(tmp_path: Path, name: str) -> None:
    """A Byron block from the ImmutableDB: the header bytes are Haskell's (the
    tag-24 payload of the ``Header_Byron_*`` golden), at era index 0. The
    legacy wrapper has no Byron context (``[[0 | 1, size], ...]``, Byron's
    ``encodeNodeToNode`` for ``Header ByronBlock``, ouroboros-consensus-cardano
    ``Ouroboros/Consensus/Byron/Node/Serialisation.hs:90-96``), a known gap of
    the legacy server that the new server (``chainsync_server.py``) does not
    have.
    """
    path = DISK / name
    if not path.is_file():
        if os.environ.get("CI"):
            pytest.fail(f"missing Haskell golden {path}: check out submodules")
        pytest.skip("goldens not checked out")
    # The goldens are written with ``mkByronCodecConfig CC.dummyConfig``
    # (Test/Consensus/Byron/Examples.hs:110-111): 100 slots per epoch.
    blk = decode_cardano_disk_block(path.read_bytes(), byron_epoch_slots=100)
    imm = open_immutable_db(tmp_path / "imm", first_chunk=blk.header.slot // 100)
    imm.append_block(blk)
    db = ChainDB(imm, open_volatile_db(), LedgerDB(), k=10)
    wrapped = db._stored_wrapped_header(blk.header.hash, blk.header.slot)
    assert wrapped is not None
    index, payload = legacy_cbor.loads((N2N / name.replace("Block", "Header")).read_bytes())
    assert wrapped[0] == index == 0
    assert wrapped[1].value == payload[1].value
