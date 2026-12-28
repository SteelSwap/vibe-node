"""The local chain-sync server's N2C half (m7.8.14a) over Haskell-written blocks and goldens.

What the server sends is decided by the follower: ``chainSyncServerForFollower``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Server.hs:99-166,
cited as ``Server.hs``) maps every answer to one message:

* ``followerInstruction`` is ``Just (AddBlock b)``: ``MsgRollForward (withoutPoint b) tip``;
* ``Just (RollBack pt)``: ``MsgRollBackward pt tip``;
* ``Nothing``: ``MsgAwaitReply``, then the answer of ``followerInstructionBlocking``;
* ``followerForward points`` is ``Just pt``: ``MsgIntersectFound pt tip``; ``Nothing``:
  ``MsgIntersectNotFound tip`` (Server.hs:120-166).

So a scripted client session is checked here as the follower answers that
:func:`chain_sync_block_server_follower` opens give, each one the message
Haskell's server would send for it, over:

* the Haskell-written preview ImmutableDB chunks 30380 and 30381 and, in the
  VolatileDB and the in-memory chain, blocks of chunk 30382 (the next blocks of
  the same chain), with every block's bytes read independently from the chunk
  files' secondary indexes;
* a real fork of the Haskell-written VolatileDB file ``blocks-6.dat``.

The expected answers are the ones ``Impl/Follower.hs`` gives (cited per
test). The payload of every ``MsgRollForward`` is checked against Haskell's
goldens: ``SerialisedBlock_*`` and, for real blocks, the N2C ``Block_*``
encodings, which are ``tag 24`` of the disk ``Block_*`` bytes.

The message-level tests (m7.8.14b) run the whole N2C responder,
:func:`~vibe.cardano.network.node_to_client.local_chain_sync.server.run_local_chain_sync_server`,
over the same chains and check every frame it writes against bytes written
with cbor2. The byte differential against the captured 11.2.4 sessions is
``tests/conformance/network/test_local_chain_sync_session_differential.py``.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cbor2
import pytest

from vibe.cardano.network.anchored_fragment import AnchoredFragment, anchor_from_block
from vibe.cardano.network.block import (
    ORIGIN,
    TIP_GENESIS,
    AddBlock,
    Point,
    RollBack,
    encode_point,
    encode_tip,
    read_point,
    read_tip,
)
from vibe.cardano.network.node_to_client._cbor_codec import run_decoder
from vibe.cardano.network.node_to_client.local_chain_sync import server
from vibe.cardano.storage.cardano_disk import CardanoDiskHeader, decode_cardano_disk_block
from vibe.cardano.storage.chain_db.api import ClosedFollowerError, WithPoint
from vibe.cardano.storage.chain_db.follower import ChainType
from vibe.cardano.storage.chain_db.follower_impl import FollowerEnv, new_follower
from vibe.cardano.storage.fs.api import MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.storage.immutable_db.cardano_codec import CardanoImmutableCodec
from vibe.cardano.storage.immutable_db.chunks import cardano_chunk_info
from vibe.cardano.storage.immutable_db.impl import ImmutableDbArgs
from vibe.cardano.storage.immutable_db.impl import open_db as open_immutable_db
from vibe.cardano.storage.volatile_db.cardano_codec import CardanoVolatileCodec
from vibe.cardano.storage.volatile_db.impl import VolatileDbArgs
from vibe.cardano.storage.volatile_db.impl import open_db as open_volatile_db
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.core.protocols.codec import CodecError
from vibe.core.protocols.limits import DecoderFailure

REPO = Path(__file__).resolve().parents[5]
FIXTURES = Path(__file__).resolve().parents[2] / "fixtures/haskell-db/preview"
GOLDEN = REPO / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
N2C_GOLDEN = GOLDEN / "QueryVersion3/CardanoNodeToClientVersion19"
DISK_GOLDEN = GOLDEN / "disk"

#: Every era of ``SerialisedBlock_*`` at CardanoNodeToClientVersion19.
SERIALISED_ERAS = (
    "Byron_EBB",
    "Byron_regular",
    "Shelley",
    "Allegra",
    "Mary",
    "Alonzo",
    "Babbage",
    "Conway",
    "Dijkstra",
)
#: The eras with both an N2C ``Block_*`` and a disk ``Block_*`` golden.
BLOCK_ERAS = SERIALISED_ERAS[:-1]
#: Preview's security parameter (Byron and Shelley genesis): chunks of 4320 slots.
PREVIEW_K = 432


# ---------------------------------------------------------------------------
# The ChainDB around the followers
# ---------------------------------------------------------------------------


class ChainDb:
    """``newFollower`` of a ChainDB (``ChainDB.Impl.newFollower = Follower.newFollower h``)
    over vibe's real ImmutableDB and VolatileDB, recording each call.
    """

    def __init__(self, env: FollowerEnv[Any, Any]) -> None:
        self.env = env
        self.calls: list[tuple[Any, ChainType]] = []

    def get_env(self) -> FollowerEnv[Any, Any]:
        return self.env

    async def new_follower(self, registry: Any, chain_type: ChainType, component: Any) -> Any:
        self.calls.append((registry, chain_type))
        return await new_follower(self.env, self.get_env, registry, chain_type, component)

    def get_current_chain(self) -> AnchoredFragment[Any]:
        """``getCurrentChain``, which ``getCurrentTip`` reads (API.hs:207-240, :528-531)."""
        return self.env.chain


def _unnest(hdr: CardanoDiskHeader) -> tuple[object, bytes]:
    return hdr.disk_tag, hdr.raw


def _chunk_blocks(chunk: int) -> list[tuple[Point, bytes]]:
    """The points and exact bytes of a fixture chunk's blocks, sliced with the secondary index
    (56-byte entries: block offset, header offset and size, CRC, header hash, slot) read with
    ``int.from_bytes``, independently of the modules under test.
    """
    data = (FIXTURES / f"immutable/{chunk:05d}.chunk").read_bytes()
    index = (FIXTURES / f"immutable/{chunk:05d}.secondary").read_bytes()
    entries = [index[i : i + 56] for i in range(0, len(index), 56)]
    offsets = [int.from_bytes(e[0:8]) for e in entries] + [len(data)]
    return [
        (Point(slot=int.from_bytes(e[48:56]), hash=e[16:48]), data[offsets[i] : offsets[i + 1]])
        for i, e in enumerate(entries)
    ]


def _open_immutable(directory: Path | None, chunks: tuple[int, ...] = ()) -> Any:
    """Open an ImmutableDB holding copies of the fixture ``chunks`` (none: an empty one)."""
    if directory is None:
        has_fs: Any = SimHasFS()
    else:
        directory.mkdir(parents=True)
        for chunk in chunks:
            for ext in ("chunk", "primary", "secondary"):
                name = f"{chunk:05d}.{ext}"
                shutil.copyfile(FIXTURES / "immutable" / name, directory / name)
        has_fs = io_has_fs(MountPoint(str(directory)))
    return open_immutable_db(
        ImmutableDbArgs(
            has_fs=has_fs,
            chunk_info=cardano_chunk_info(PREVIEW_K),
            codec_config=CardanoImmutableCodec(),
            check_integrity=lambda _b: True,
        )
    )


@dataclass(frozen=True)
class VolBlock:
    """One block of ``blocks-6.dat``, split and read with cbor2."""

    raw: bytes
    slot: int
    hash: bytes
    prev_hash: bytes | None


def _volatile_file_blocks() -> list[VolBlock]:
    data = (FIXTURES / "volatile/blocks-6.dat").read_bytes()
    fp = io.BytesIO(data)
    out = []
    while fp.tell() < len(data):
        start = fp.tell()
        _tag, era_block = cbor2.CBORDecoder(fp).decode()
        body = era_block[0][0]
        out.append(
            VolBlock(
                raw=data[start : fp.tell()],
                slot=body[1],
                hash=hashlib.blake2b(cbor2.dumps(era_block[0]), digest_size=32).digest(),
                prev_hash=body[2],
            )
        )
    return out


def _header(raw: bytes) -> CardanoDiskHeader:
    return decode_cardano_disk_block(raw).get_header()


def _tag24(raw: bytes) -> bytes:
    """``tag 24`` around ``raw``, written by cbor2 (not by the module under test)."""
    return cbor2.dumps(cbor2.CBORTag(24, raw))


class Linear:
    """ImmutableDB: chunks 30380 and 30381. VolatileDB and the in-memory chain: the first
    ``n_mem`` blocks of chunk 30382, anchored at the ImmutableDB tip; ``spare`` is the
    block after them (in the VolatileDB, not yet selected).
    """

    def __init__(self, tmp: Path, n_mem: int = 19) -> None:
        self.imm_blocks = _chunk_blocks(30381)
        vol_blocks = _chunk_blocks(30382)[: n_mem + 1]
        assert cbor2.loads(vol_blocks[0][1])[1][0][0][2] == self.imm_blocks[-1][0].hash
        self.mem_blocks, self.spare = vol_blocks[:n_mem], vol_blocks[n_mem]
        self.imm = _open_immutable(tmp / "immutable", (0, 1, 30380, 30381))
        self.vol = open_volatile_db(
            VolatileDbArgs(check_integrity=bool, codec=CardanoVolatileCodec(), has_fs=SimHasFS())
        )
        for _pt, raw in vol_blocks:
            self.vol.put_block(decode_cardano_disk_block(raw))
        self.anchor = anchor_from_block(_header(self.imm_blocks[-1][1]))
        chain = AnchoredFragment.from_oldest_first(
            self.anchor, [_header(raw) for _, raw in self.mem_blocks]
        )
        self.env: FollowerEnv[Any, Any] = FollowerEnv(self.imm, self.vol, _unnest, chain=chain)
        self.db = ChainDb(self.env)
        # A point on no chain: an empty slot of chunk 30381, hash ``ff..ff`` (``EmptySlot``).
        filled = {pt.slot for pt, _ in self.imm_blocks}
        empty = next(
            s for s in range(self.imm_blocks[0][0].slot, self.anchor.slot) if s not in filled
        )
        self.bogus = Point(slot=empty, hash=b"\xff" * 32)

    def close(self) -> None:
        self.vol.close_db()
        self.imm.close_db()


@pytest.fixture
def linear(tmp_path: Path) -> Any:
    setup = Linear(tmp_path)
    yield setup
    setup.close()


def _add_block(pt: Point, raw: bytes) -> AddBlock:
    return AddBlock(WithPoint(raw, pt))


# ---------------------------------------------------------------------------
# chainSyncBlockServerFollower (Server.hs:54-59)
# ---------------------------------------------------------------------------


async def test_the_follower_is_a_selected_chain_follower_of_serialised_blocks(linear) -> None:
    """``newFollower chainDB registry SelectedChain getSerialisedBlockWithPoint`` (Server.hs:54-59):
    the payload is ``WithPoint`` of the stored bytes (API.hs:768-771).
    """
    registry = object()
    flr = await server.chain_sync_block_server_follower(linear.db, registry)
    assert linear.db.calls == [(registry, ChainType.SelectedChain)]
    pt, raw = linear.imm_blocks[-2]
    assert await flr.follower_forward([pt]) == pt
    assert await flr.follower_instruction() == RollBack(pt)
    assert await flr.follower_instruction() == _add_block(*linear.imm_blocks[-1])
    # Across the ImmutableDB tip into the in-memory chain (Follower.hs:379-391).
    assert await flr.follower_instruction() == _add_block(*linear.mem_blocks[0])
    await flr.follower_close()


async def test_a_tentative_header_is_never_served(linear) -> None:
    """``SelectedChain`` ignores ``cdbTentativeHeader`` (Follower.hs:293-300): at the tip of the
    selected chain the answer is ``Nothing`` even with a tentative header set.
    """
    flr = await server.chain_sync_block_server_follower(linear.db, None)
    assert await flr.follower_forward([linear.mem_blocks[-1][0]]) == linear.mem_blocks[-1][0]
    assert await flr.follower_instruction() == RollBack(linear.mem_blocks[-1][0])
    linear.env.write_tentative_header(_header(linear.spare[1]))
    assert await flr.follower_instruction() is None
    await flr.follower_close()


# ---------------------------------------------------------------------------
# A scripted client session (Server.hs:99-166 over Impl/Follower.hs)
# ---------------------------------------------------------------------------


async def test_the_first_request_next_rolls_back_to_genesis(linear) -> None:
    """A new follower is ``FollowerInit`` (Follower.hs:105), ``RollBackTo GenesisPoint``
    (:245-246): ``MsgRequestNext`` is answered ``MsgRollBackward Origin``.
    """
    flr = await server.chain_sync_block_server_follower(linear.db, None)
    assert await flr.follower_instruction() == RollBack(ORIGIN)
    await flr.follower_close()


async def test_find_intersect_with_unknown_points_leaves_the_follower(linear) -> None:
    """``findM checkIfPointOnChain`` finds none (Follower.hs:444-458): ``MsgIntersectNotFound``.
    Unknown are an empty slot (``EmptySlot``), a real slot with the wrong hash (``WrongHash``) and a slot
    after the ImmutableDB tip that the fragment does not hold (``NewerThanTip``); an empty list
    is ``Nothing`` too. The state is untouched, so the next ``MsgRequestNext`` is still the
    ``FollowerInit`` rollback.
    """
    flr = await server.chain_sync_block_server_follower(linear.db, None)
    imm_pt = linear.imm_blocks[5][0]
    unknown = [
        linear.bogus,
        Point(slot=imm_pt.slot, hash=bytes(32)),
        Point(slot=linear.spare[0].slot + 10_000, hash=bytes(32)),
    ]
    assert await flr.follower_forward(unknown) is None
    assert await flr.follower_forward([]) is None
    assert await flr.follower_instruction() == RollBack(ORIGIN)
    # After moving, an unknown point leaves the new position too.
    pt = linear.imm_blocks[-3][0]
    assert await flr.follower_forward([pt]) == pt
    assert await flr.follower_instruction() == RollBack(pt)
    assert await flr.follower_forward(unknown) is None
    assert await flr.follower_instruction() == _add_block(*linear.imm_blocks[-2])
    await flr.follower_close()


async def test_the_first_known_point_wins_and_is_the_next_rollback(linear) -> None:
    """``MsgFindIntersect [bogus, p, q, Origin]`` with ``p`` and ``q`` on the chain: the first one
    on the chain in the client's order (Follower.hs:444-458) is ``MsgIntersectFound p``, and the
    next ``MsgRequestNext`` is ``MsgRollBackward p`` (``RollBackTo``, Follower.hs:495-521).
    """
    flr = await server.chain_sync_block_server_follower(linear.db, None)
    p = linear.imm_blocks[-10][0]
    q = linear.mem_blocks[4][0]
    assert await flr.follower_forward([linear.bogus, p, q, ORIGIN]) == p
    assert await flr.follower_instruction() == RollBack(p)
    # In memory: ``RollBackTo pt`` in the fragment (Follower.hs:466-474).
    assert await flr.follower_forward([q, p]) == q
    assert await flr.follower_instruction() == RollBack(q)
    assert await flr.follower_instruction() == _add_block(*linear.mem_blocks[5])
    # Origin is always on the chain (Follower.hs:507-509).
    assert await flr.follower_forward([ORIGIN]) == ORIGIN
    assert await flr.follower_instruction() == RollBack(ORIGIN)
    await flr.follower_close()


async def test_roll_forward_payloads_are_exactly_the_stored_bytes_until_the_tip(linear) -> None:
    """From an ImmutableDB point to the tip: every ``MsgRollForward`` is ``tag 24`` of exactly the
    bytes the 11.2.4 node wrote, ImmutableDB blocks then in-memory blocks, each with its own point
    (``withoutPoint`` is what is sent, Server.hs:150). At the tip the answer is ``Nothing``:
    ``MsgAwaitReply`` (Server.hs:134-142).
    """
    flr = await server.chain_sync_block_server_follower(linear.db, None)
    start = linear.imm_blocks[-10][0]
    assert await flr.follower_forward([start]) == start
    assert await flr.follower_instruction() == RollBack(start)
    expected = linear.imm_blocks[-9:] + linear.mem_blocks
    for pt, raw in expected:
        update = await flr.follower_instruction()
        assert update == _add_block(pt, raw)
        assert server.encode_serialised_block(update.block.without_point) == _tag24(raw)
    assert await flr.follower_instruction() is None
    await flr.follower_close()


async def test_await_reply_then_the_blocking_update(linear) -> None:
    """After ``MsgAwaitReply`` the server sends what ``followerInstructionBlocking`` returns once
    the chain changes (Server.hs:134-142; ``blockUntilJust``, Follower.hs:153-157): the next
    Haskell-written block, as stored.
    """
    flr = await server.chain_sync_block_server_follower(linear.db, None)
    tip = linear.mem_blocks[-1][0]
    assert await flr.follower_forward([tip]) == tip
    assert await flr.follower_instruction() == RollBack(tip)
    assert await flr.follower_instruction() is None
    waiting = asyncio.create_task(flr.follower_instruction_blocking())
    await asyncio.sleep(0.01)
    assert not waiting.done()
    linear.env.write_chain(linear.env.chain.add_block(_header(linear.spare[1])))
    assert await asyncio.wait_for(waiting, 5) == _add_block(*linear.spare)
    await flr.follower_close()


def _fork(blocks: list[VolBlock]) -> tuple[Any, list[Any], list[Any], list[Any]]:
    """A real fork of ``blocks-6.dat``: ``(anchor block, common prefix, branch A, branch B)``.

    Every fork in the file is a slot battle: two blocks in one slot on the same predecessor,
    one of them orphaned. Branch A is the orphan (the chain a follower was on), branch B the
    first three blocks of the other successor's chain (the longer chain switched to); the
    common prefix is the three blocks up to and including the fork block.
    """
    by_hash = {b.hash: b for b in blocks}
    children: dict[bytes, list[Any]] = {}
    for b in blocks:
        assert b.prev_hash is not None
        children.setdefault(b.prev_hash, []).append(b)

    def chain_from(b: Any, n: int) -> list[Any]:
        out = [b]
        while len(out) < n and len(children.get(out[-1].hash, [])) == 1:
            out.append(children[out[-1].hash][0])
        return out

    for fork_hash, kids in children.items():
        if fork_hash not in by_hash or len(kids) != 2:
            continue
        orphan, main = sorted(kids, key=lambda k: len(chain_from(k, 3)))
        branch_a, branch_b = chain_from(orphan, 3), chain_from(main, 3)
        prefix = [by_hash[fork_hash]]
        while len(prefix) < 4 and prefix[0].prev_hash in by_hash:
            prefix.insert(0, by_hash[prefix[0].prev_hash])
        if len(branch_a) == 1 and len(branch_b) == 3 and len(prefix) == 4:
            return prefix[0], prefix[1:], branch_a, branch_b
    raise AssertionError("blocks-6.dat has no fork with a three-block branch")


async def test_a_fork_switch_is_one_rollback_then_the_new_blocks(tmp_path: Path) -> None:
    """A real fork in the Haskell-written ``blocks-6.dat``. A follower that sent branch A's block
    and waits at its tip after ``MsgAwaitReply`` gets one ``RollBack`` to the fork block when the
    chain switches to branch B (``switchFork``, Follower.hs:540-564), then branch B's blocks as
    stored, then ``Nothing``. A follower that has sent only the fork block gets branch B's blocks
    with no rollback.

    The in-memory chain is anchored at a block of the file; the ImmutableDB is empty, and
    nothing here reads it (every point is in the fragment, every block in the VolatileDB).
    """
    blocks = _volatile_file_blocks()
    anchor_b, prefix, branch_a, branch_b = _fork(blocks)

    def raw(b: Any) -> bytes:
        return b.raw

    def pt(b: Any) -> Point:
        return Point(slot=b.slot, hash=b.hash)

    imm = _open_immutable(None)
    vol = open_volatile_db(
        VolatileDbArgs(check_integrity=bool, codec=CardanoVolatileCodec(), has_fs=SimHasFS())
    )
    try:
        for b in [anchor_b, *prefix, *branch_a, *branch_b]:
            vol.put_block(decode_cardano_disk_block(raw(b)))
        anchor = anchor_from_block(_header(raw(anchor_b)))
        chain_a = AnchoredFragment.from_oldest_first(
            anchor, [_header(raw(b)) for b in prefix + branch_a]
        )
        env: FollowerEnv[Any, Any] = FollowerEnv(imm, vol, _unnest, chain=chain_a)
        db = ChainDb(env)
        at_fork = await server.chain_sync_block_server_follower(db, None)
        waiting = await server.chain_sync_block_server_follower(db, None)
        start = pt(prefix[0])
        for flr in (at_fork, waiting):
            assert await flr.follower_forward([start]) == start
            assert await flr.follower_instruction() == RollBack(start)
        for b in prefix[1:]:
            assert await at_fork.follower_instruction() == _add_block(pt(b), raw(b))
        for b in prefix[1:] + branch_a:
            assert await waiting.follower_instruction() == _add_block(pt(b), raw(b))
        assert await waiting.follower_instruction() is None
        blocked = asyncio.create_task(waiting.follower_instruction_blocking())
        await asyncio.sleep(0.01)
        assert not blocked.done()

        # ``switchTo``: ``fhSwitchFork`` with the old suffix after the fork block, then the new
        # chain, in one transaction (ChainSel.hs:946-957).
        fork_block = prefix[-1]
        old_suffix = AnchoredFragment.from_oldest_first(
            anchor_from_block(_header(raw(fork_block))), [_header(raw(b)) for b in branch_a]
        )
        chain_b = AnchoredFragment.from_oldest_first(
            anchor, [_header(raw(b)) for b in prefix + branch_b]
        )
        with env.lock:
            for h in list(env.followers.values()):
                h.switch_fork(old_suffix)
            env.write_chain(chain_b)

        assert await asyncio.wait_for(blocked, 5) == RollBack(pt(fork_block))
        # A follower at the fork block is on the new chain too: no rollback (Follower.hs:550-563).
        for flr in (at_fork, waiting):
            for b in branch_b:
                update = await flr.follower_instruction()
                assert update == _add_block(pt(b), raw(b))
                assert server.encode_serialised_block(update.block.without_point) == _tag24(raw(b))
            assert await flr.follower_instruction() is None
            await flr.follower_close()
    finally:
        vol.close_db()
        imm.close_db()


# ---------------------------------------------------------------------------
# aChainSyncServer (NodeToClient.hs:438-453): bracketWithPrivateRegistry + followerClose
# ---------------------------------------------------------------------------


async def test_the_follower_is_closed_when_the_peer_returns(linear) -> None:
    seen: list[Any] = []

    async def run_peer(flr: Any) -> str:
        seen.append(flr)
        assert len(linear.env.followers) == 1
        assert await flr.follower_instruction() == RollBack(ORIGIN)
        assert asyncio.current_task().get_name() == "LocalChainSyncServer"
        return "done"

    assert await server.a_chain_sync_server(linear.db, run_peer) == "done"
    assert linear.env.followers == {}
    ((registry, chain_type),) = linear.db.calls
    assert chain_type is ChainType.SelectedChain
    assert hasattr(registry, "close_registry")
    with pytest.raises(ClosedFollowerError):
        await seen[0].follower_instruction()


async def test_the_follower_is_closed_when_the_peer_raises(linear) -> None:
    seen: list[Any] = []

    async def run_peer(flr: Any) -> None:
        seen.append(flr)
        start = linear.imm_blocks[-5][0]
        assert await flr.follower_forward([start]) == start
        await flr.follower_instruction()
        await flr.follower_instruction()  # an ImmutableDB iterator is open now
        raise CodecError("the client sent garbage")

    with pytest.raises(CodecError):
        await server.a_chain_sync_server(linear.db, run_peer)
    assert linear.env.followers == {}
    with pytest.raises(ClosedFollowerError):
        await seen[0].follower_instruction()


async def test_the_follower_is_closed_when_the_connection_is_cancelled(linear) -> None:
    started = asyncio.Event()

    async def run_peer(flr: Any) -> None:
        tip = linear.mem_blocks[-1][0]
        assert await flr.follower_forward([tip]) == tip
        await flr.follower_instruction()
        started.set()
        await flr.follower_instruction_blocking()  # waits at the tip forever

    task = asyncio.create_task(server.a_chain_sync_server(linear.db, run_peer))
    await asyncio.wait_for(started.wait(), 5)
    assert len(linear.env.followers) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert linear.env.followers == {}


async def test_no_follower_is_left_after_many_connections(linear) -> None:
    async def run_peer(flr: Any) -> None:
        await flr.follower_instruction()
        if len(linear.db.calls) % 2:
            raise ValueError("connection lost")

    for _ in range(10):
        try:
            await server.a_chain_sync_server(linear.db, run_peer)
        except ValueError:
            pass
    assert linear.env.followers == {}
    assert linear.env.next_follower_key == 10


# ---------------------------------------------------------------------------
# The N2C codecChainSync arguments (NodeToClient.hs:199-208) against the goldens
# ---------------------------------------------------------------------------


@pytest.mark.golden
@pytest.mark.parametrize("era", SERIALISED_ERAS)
def test_serialised_block_goldens(era: str) -> None:
    """``SerialisedBlock_<era>`` is ``encodeNodeToClient (Serialised "<CARDANO_BLOCK>")``
    (Test/Util/Serialisation/Golden.hs:378; the example is ``Serialised "<CARDANO_BLOCK>"`` in
    every era, Test/Consensus/Cardano/Examples.hs:190): the payload the server writes for those
    stored bytes, and its decoder's inverse.
    """
    golden = (N2C_GOLDEN / f"SerialisedBlock_{era}").read_bytes()
    assert server.encode_serialised_block(b"<CARDANO_BLOCK>") == golden
    assert run_decoder(server.decode_serialised_block, golden) == (b"<CARDANO_BLOCK>", b"")


@pytest.mark.golden
@pytest.mark.parametrize("era", BLOCK_ERAS)
def test_stored_bytes_under_tag_24_are_the_n2c_block_encoding(era: str) -> None:
    """The bytes a client decodes as a block: the N2C ``Block_<era>`` golden is
    ``wrapCBORinCBOR (encodeDiskHfcBlock ccfg)`` (SerialiseNodeToClient.hs:340-345). The server
    sends ``tag 24`` of the stored bytes, ``encodeDiskHfcBlock`` itself, so for every era
    (Byron's EBB and regular blocks undecoded, NodeToClient.hs:178-181) the payload of the disk
    ``Block_<era>`` golden is exactly the N2C ``Block_<era>`` golden.
    """
    disk = (DISK_GOLDEN / f"Block_{era}").read_bytes()
    n2c = (N2C_GOLDEN / f"Block_{era}").read_bytes()
    assert server.encode_serialised_block(disk) == n2c
    assert run_decoder(server.decode_serialised_block, n2c) == (disk, b"")


def test_a_payload_without_tag_24_fails_to_decode() -> None:
    """``when (tag /= 24) $ fail "expected tag 24 (CBOR-in-CBOR)"``
    (ouroboros-network/api/lib/Ouroboros/Network/Block.hs:501-504).
    """
    with pytest.raises(CodecError, match="expected tag 24"):
        run_decoder(server.decode_serialised_block, cbor2.dumps(cbor2.CBORTag(25, b"x")))


def test_the_codec_arguments_are_haskells() -> None:
    """``codecChainSync enc dec (encodePoint (encodeRawHash p)) (decodePoint (decodeRawHash p))
    (encodeTip (encodeRawHash p)) (decodeTip (decodeRawHash p))`` (NodeToClient.hs:201-208), in
    ``codecChainSync``'s argument order (ChainSync/Codec.hs:79-98).
    """
    args = server.N2C_CHAIN_SYNC_CODEC_ARGS
    assert args._fields == (
        "encode_header",
        "decode_header",
        "encode_point",
        "decode_point",
        "encode_tip",
        "decode_tip",
    )
    assert tuple(args) == (
        server.encode_serialised_block,
        server.decode_serialised_block,
        encode_point,
        read_point,
        encode_tip,
        read_tip,
    )
    # ``encodeTip`` of ``TipGenesis`` is ``[[], 0]`` (Ouroboros/Network/Block.hs:302-314).
    assert args.encode_tip(TIP_GENESIS) == b"\x82\x80\x00"
    # ``decodeRawHash`` takes the 32-byte hash only (Block/Abstract.hs:307-314).
    short = b"\x82\x01\x58\x1f" + bytes(31)
    with pytest.raises(CodecError, match="unexpected size"):
        run_decoder(args.decode_point, short)


# ---------------------------------------------------------------------------
# The whole responder on the wire (m7.8.14b): aChainSyncServer over the follower
# ---------------------------------------------------------------------------


class ScriptChannel:
    """A channel the test feeds one client message at a time; records every frame sent."""

    def __init__(self) -> None:
        self.inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
        self.sent: list[bytes] = []

    async def send(self, data: bytes) -> None:
        self.sent.append(bytes(data))

    async def recv(self) -> bytes | None:
        return await self.inbox.get()


async def _until(pred: Any) -> None:
    async with asyncio.timeout(5):
        while not pred():
            await asyncio.sleep(0)


async def _ask(ch: ScriptChannel, msg: bytes, replies: int = 1) -> list[bytes]:
    """Send ``msg``; return the next ``replies`` frames the server writes."""
    n = len(ch.sent) + replies
    ch.inbox.put_nowait(msg)
    await _until(lambda: len(ch.sent) >= n)
    return ch.sent[n - replies : n]


def _cbor_pt(pt: Point) -> list[Any]:
    return [pt.slot, pt.hash]


def _cbor_tip(pt: Point, raw: bytes) -> list[Any]:
    """``encodeTip``'s ``[point, blockNo]`` (Block.hs:302-314), the block number read with cbor2
    from the header body (``[blockNo, slot, prev, ...]``).
    """
    return [_cbor_pt(pt), cbor2.loads(raw)[1][0][0][0]]


REQUEST_NEXT = cbor2.dumps([0])
AWAIT_REPLY = cbor2.dumps([1])


def _find_intersect(*pts: Point) -> bytes:
    return cbor2.dumps([4, [_cbor_pt(p) for p in pts]])


async def _stop(task: asyncio.Task[Any]) -> None:
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_the_server_streams_the_stored_bytes_under_tag_24(linear) -> None:
    """``MsgFindIntersect [p]`` with ``p`` the ImmutableDB's second-last block, then 22
    ``MsgRequestNext``: ``MsgIntersectFound p tip``, ``MsgRollBackward p tip`` (Follower.hs:495-521),
    then every block from the ImmutableDB tip on into the in-memory chain as
    ``[2, #6.24(stored bytes), tip]`` (Server.hs:144-155; ``Serialised``, Block.hs:495-499), and at
    the head ``MsgAwaitReply`` (Server.hs:134-142). The tip is the fragment's head throughout.
    """
    tip = _cbor_tip(*linear.mem_blocks[-1])
    start = linear.imm_blocks[-2][0]
    ch = ScriptChannel()
    task = asyncio.ensure_future(server.run_local_chain_sync_server(linear.db, ch))
    assert await _ask(ch, _find_intersect(start)) == [cbor2.dumps([5, _cbor_pt(start), tip])]
    assert await _ask(ch, REQUEST_NEXT) == [cbor2.dumps([3, _cbor_pt(start), tip])]
    for _pt, raw in linear.imm_blocks[-1:] + linear.mem_blocks:
        assert await _ask(ch, REQUEST_NEXT) == [cbor2.dumps([2, cbor2.CBORTag(24, raw), tip])]
    assert await _ask(ch, REQUEST_NEXT) == [AWAIT_REPLY]
    assert len(ch.sent) == 1 + 22
    for _ in range(5):
        await asyncio.sleep(0)
    assert not task.done() and len(ch.sent) == 23
    await _stop(task)
    assert linear.env.followers == {}


async def test_a_fork_switch_on_the_wire(tmp_path: Path) -> None:
    """The real fork of ``blocks-6.dat`` through the whole responder. A client at the tip of
    branch A has had ``MsgAwaitReply``; when the chain switches to branch B (``switchFork``,
    Follower.hs:540-564), the server sends exactly one ``MsgRollBackward fork_point tip'``
    (Server.hs:134-142, the blocking answer), then branch B's blocks as stored on each
    ``MsgRequestNext``, then ``MsgAwaitReply`` at the new head.
    """
    blocks = _volatile_file_blocks()
    anchor_b, prefix, branch_a, branch_b = _fork(blocks)

    def pt(b: Any) -> Point:
        return Point(slot=b.slot, hash=b.hash)

    imm = _open_immutable(None)
    vol = open_volatile_db(
        VolatileDbArgs(check_integrity=bool, codec=CardanoVolatileCodec(), has_fs=SimHasFS())
    )
    try:
        for b in [anchor_b, *prefix, *branch_a, *branch_b]:
            vol.put_block(decode_cardano_disk_block(b.raw))
        anchor = anchor_from_block(_header(anchor_b.raw))
        env: FollowerEnv[Any, Any] = FollowerEnv(
            imm,
            vol,
            _unnest,
            chain=AnchoredFragment.from_oldest_first(
                anchor, [_header(b.raw) for b in prefix + branch_a]
            ),
        )
        db = ChainDb(env)
        tip_a = _cbor_tip(pt(branch_a[-1]), branch_a[-1].raw)
        tip_b = _cbor_tip(pt(branch_b[-1]), branch_b[-1].raw)
        ch = ScriptChannel()
        task = asyncio.ensure_future(server.run_local_chain_sync_server(db, ch))
        start = pt(prefix[0])
        assert await _ask(ch, _find_intersect(start)) == [cbor2.dumps([5, _cbor_pt(start), tip_a])]
        assert await _ask(ch, REQUEST_NEXT) == [cbor2.dumps([3, _cbor_pt(start), tip_a])]
        for b in prefix[1:] + branch_a:
            want = cbor2.dumps([2, cbor2.CBORTag(24, b.raw), tip_a])
            assert await _ask(ch, REQUEST_NEXT) == [want]
        assert await _ask(ch, REQUEST_NEXT) == [AWAIT_REPLY]
        for _ in range(5):
            await asyncio.sleep(0)
        assert ch.sent[-1] == AWAIT_REPLY

        # ``switchTo``: ``fhSwitchFork`` with the old suffix, then the new chain, in one
        # transaction (ChainSel.hs:946-957).
        fork_block = prefix[-1]
        old_suffix = AnchoredFragment.from_oldest_first(
            anchor_from_block(_header(fork_block.raw)), [_header(b.raw) for b in branch_a]
        )
        n = len(ch.sent)
        with env.lock:
            for h in list(env.followers.values()):
                h.switch_fork(old_suffix)
            env.write_chain(
                AnchoredFragment.from_oldest_first(
                    anchor, [_header(b.raw) for b in prefix + branch_b]
                )
            )
        await _until(lambda: len(ch.sent) > n)
        assert ch.sent[n:] == [cbor2.dumps([3, _cbor_pt(pt(fork_block)), tip_b])]
        for b in branch_b:
            want = cbor2.dumps([2, cbor2.CBORTag(24, b.raw), tip_b])
            assert await _ask(ch, REQUEST_NEXT) == [want]
        assert await _ask(ch, REQUEST_NEXT) == [AWAIT_REPLY]
        await _stop(task)
        assert env.followers == {}
    finally:
        vol.close_db()
        imm.close_db()


@pytest.mark.parametrize("end", ["done", "decode-failure", "cancel"])
async def test_the_entry_point_names_the_thread_and_closes_the_follower(linear, end: str) -> None:
    """``aChainSyncServer``: ``labelThisThread "LocalChainSyncServer"`` and
    ``bracketWithPrivateRegistry (chainSyncBlockServerFollower ...) followerClose``
    (NodeToClient.hs:442-453). However the connection ends, ``MsgDone`` (the server returns,
    Server.hs:114), a message that does not decode (``runPeer`` throws ``DecoderFailure``,
    Driver/Simple.hs:92-101) or cancellation, the follower it opened is closed.
    """
    ch = ScriptChannel()
    task = asyncio.ensure_future(server.run_local_chain_sync_server(linear.db, ch))
    assert await _ask(ch, REQUEST_NEXT) == [
        cbor2.dumps([3, [], _cbor_tip(*linear.mem_blocks[-1])])
    ]
    assert task.get_name() == server.THREAD_LABEL == "LocalChainSyncServer"
    assert len(linear.env.followers) == 1
    ((registry, chain_type),) = linear.db.calls
    assert chain_type is ChainType.SelectedChain
    assert hasattr(registry, "close_registry")
    if end == "done":
        ch.inbox.put_nowait(cbor2.dumps([7]))
        assert await asyncio.wait_for(task, 5) is None
    elif end == "decode-failure":
        # ``MsgAwaitReply`` in ``StIdle``: ``unexpected key (1, 1)`` (ChainSync/Codec.hs:196-201).
        ch.inbox.put_nowait(AWAIT_REPLY)
        with pytest.raises(DecoderFailure):
            await asyncio.wait_for(task, 5)
    else:
        await _stop(task)
    assert len(ch.sent) == 1
    assert linear.env.followers == {}
