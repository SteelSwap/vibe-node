"""M7.6.9d: the legacy PeerManager hands fetched blocks to the ported ChainDB.

Haskell (ouroboros-consensus 88ae3dbc unless noted):

* the fetch client calls ``addFetchedBlock``, which ``mkAddFetchedBlock``
  allocates once per peer (``bracketFetchClient``, ouroboros-network
  ``BlockFetch/ClientRegistry.hs:83-117``) with a fresh
  ``mkForDiffusionPipelining`` state (``MiniProtocol/BlockFetch/ClientInterface.hs:176-180``);
  ``mkAddFetchedBlock_`` (:184-230) gives ``addBlockAsync`` the punishment
  ``branch`` over the ``Invalidity``
  (``Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:27-29, 90-92``):
  ``BlockPrefix`` disconnects, ``BlockItself`` under ``DiffusionPipeliningOn``
  (``Consensus/Config.hs:81``, which ``runWith``, ``Consensus/Node.hs:481``,
  passes at line 601) is forgiven once per better tentative header
  (``mkForDiffusionPipelining``, ``InvalidBlockPunishment.hs:64-87``);
* ``disconnect`` is ``mkPunishThisThread`` (:48-53). The legacy PeerManager
  runs every peer on one loop, so the interim punishment closes only the
  sending connection (storage gap entry "the legacy ``PeerManager`` punishes
  an invalid block by closing the peer's connection");
* ``findIntersectionTop`` offers ``AF.selectPoints (mkOffsets k (length
  ourFrag)) ourFrag`` of the current chain each time a client starts
  (``MiniProtocol/ChainSync/Client.hs:1000-1064``, ``mkOffsets`` :2045-2049):
  the anchor is among them, which the legacy points never were (M7.0.14).

Evidence: the node's own ported ChainDB over the frozen 11.2.4 devnet database
(a fetched block reaches ChainSel, which marks it invalid; the known points of
its current chain), and fake ChainDBs for the punishments.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cbor2
import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock
from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_keygen
from vibe.cardano.forge.api import BlockContext
from vibe.cardano.forge.block import disk_block_bytes
from vibe.cardano.network.anchored_fragment import (
    Anchor,
    AnchoredFragment,
    anchor_to_point,
)
from vibe.cardano.network.block import HeaderFields, Point
from vibe.cardano.node.config import NodeConfig
from vibe.cardano.node.forge_loop import get_block_context
from vibe.cardano.node.peer_manager import PeerManager, _FetchedBlock, decode_fetched_block
from vibe.cardano.node.run import known_points
from vibe.cardano.storage.chain_db.api import Invalidity

from .forge_harness import DEVNET_TIP_SLOT, forge_on, with_devnet_chain_db

_GOLDEN = (
    Path(__file__).resolve().parents[4]
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
)
N2N_BLOCK_CONWAY = _GOLDEN / "CardanoNodeToNodeVersion2" / "Block_Conway"


def _conway_block() -> HardForkBlock:
    if not N2N_BLOCK_CONWAY.exists():
        pytest.skip("vendored ouroboros-consensus goldens are not checked out")
    PeerManager(NodeConfig(network_magic=42, pool_keys=None))  # registers the decoders
    return decode_fetched_block(N2N_BLOCK_CONWAY.read_bytes())  # the wire item, tag24(bytes)


class _CapturingChainDb:
    """``addBlockAsync`` keeps the punishment; ``on_add`` may enact it."""

    def __init__(self, on_add: Any = None) -> None:
        self.added: list[tuple[Any, Any]] = []
        self.on_add = on_add

    async def add_block_async(self, punish: Any, blk: Any) -> Any:
        self.added.append((punish, blk))
        if self.on_add is not None:
            self.on_add(punish, blk)
        return SimpleNamespace()


def _enact_on_another_thread(invalidity: Invalidity) -> Any:
    """ChainSel enacts on its own thread, with its own loop."""

    def on_add(punish: Any, _blk: Any) -> None:
        t = threading.Thread(target=lambda: asyncio.run(punish.enact(invalidity)))
        t.start()
        t.join()

    return on_add


@pytest.mark.golden
def test_a_fetched_block_reaches_the_ported_chain_sel(tmp_path: Path) -> None:
    """A block decoded off the wire goes through ``addFetchedBlock`` to the node's
    ChainDB: ChainSel validates it on its own thread and marks it invalid (no
    ledger elects its issuer); the tip stays at 1812. The block extends the
    tip, so it is ``BlockItself``, and under pipelining a first invalid
    tentative header is forgiven: the connection stays up.
    """

    def body(config: NodeConfig, chain_db: Any) -> Any:
        slot = DEVNET_TIP_SLOT + 3
        ctx = get_block_context(chain_db, slot)
        assert isinstance(ctx, BlockContext)
        forged = forge_on(slot, ctx, kes_keygen(CARDANO_KES_DEPTH))
        wire = disk_block_bytes(forged.era, forged.shelley_block)
        pm = PeerManager(config, chain_db=chain_db)
        block_hash = forged.block.block_hash

        async def run() -> Any:
            failed = asyncio.Event()
            add = pm._mk_add_fetched_block("peer-a", failed)
            fetched = _FetchedBlock(
                decode_fetched_block(cbor2.dumps(cbor2.CBORTag(24, wire))), add
            )
            assert isinstance(fetched.block, HardForkBlock)
            await pm._process_block_inline(fetched, [0])
            async with asyncio.timeout(10):
                while (
                    reason := chain_db.get_is_invalid_block().forget_fingerprint(block_hash)
                ) is None:
                    await asyncio.sleep(0.02)
            await asyncio.sleep(0.2)
            return reason, failed.is_set()

        reason, failed = asyncio.run(run())
        return reason, failed, chain_db.get_tip_point()

    reason, failed, tip = with_devnet_chain_db(tmp_path, body)
    assert reason is not None
    assert failed is False
    assert tip.slot == DEVNET_TIP_SLOT


async def test_an_invalid_block_closes_only_its_peers_connection(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """ChainSel, on its own thread, punishes ``BlockPrefix``: the sending peer's
    connection fails, the other's does not, and the shared processor keeps
    handing blocks on (the receive thread survives).
    """
    blk = _conway_block()
    chain_db = _CapturingChainDb(_enact_on_another_thread(Invalidity.BlockPrefix))
    pm = PeerManager(NodeConfig(network_magic=42, pool_keys=None), chain_db=chain_db)
    _, blocks = pm._ensure_shared_queues()
    failed_a, failed_b = asyncio.Event(), asyncio.Event()
    add_a = pm._mk_add_fetched_block("peer-a", failed_a)
    add_b = pm._mk_add_fetched_block("peer-b", failed_b)
    stop = asyncio.Event()
    with caplog.at_level(logging.WARNING, logger="vibe.cardano.node.peer_manager"):
        task = pm._start_shared_block_processor(stop)
        await blocks.put(_FetchedBlock(blk, add_a))
        async with asyncio.timeout(5):
            await failed_a.wait()
        assert not failed_b.is_set()
        assert not task.done()
        chain_db.on_add = None
        await blocks.put(_FetchedBlock(blk, add_b))
        async with asyncio.timeout(5):
            while len(chain_db.added) < 2:
                await asyncio.sleep(0.01)
        assert not failed_b.is_set()
        assert not task.done()
        stop.set()
        await asyncio.wait_for(task, 5)
    [rec] = [
        r
        for r in caplog.records
        if getattr(r, "event", "") == "blockfetch.peer_sent_invalid_block"
    ]
    assert rec.peer == "peer-a"
    assert rec.invalidity == "BlockPrefix"
    assert rec.hash == blk.get_header_fields().hash.hex()


async def test_a_punishment_after_the_connections_loop_closed_does_nothing() -> None:
    """A throw to a finished thread does nothing; nor does a punishment of a closed loop."""
    blk = _conway_block()
    chain_db = _CapturingChainDb()
    pm = PeerManager(NodeConfig(network_magic=42, pool_keys=None), chain_db=chain_db)

    def connection() -> None:
        async def run() -> None:
            add = pm._mk_add_fetched_block("peer-a", asyncio.Event())
            await add(Point(slot=1, hash=b"\x01" * 32), blk)

        asyncio.run(run())

    t = threading.Thread(target=connection)
    t.start()
    t.join()
    ((punish, _),) = chain_db.added
    await punish.enact(Invalidity.BlockPrefix)  # no RuntimeError out of ChainSel


async def test_the_pipelining_punishment_forgives_one_invalid_tip_header_and_punishes_a_repeat() -> (
    None
):
    """``BlockItself`` twice with the same header from one peer: the first is the
    peer's first invalid tentative header (forgiven), the repeat is not better
    than it (punished). Each connection has its own state: another peer's
    same header is forgiven.
    """
    blk = _conway_block()
    chain_db = _CapturingChainDb()
    pm = PeerManager(NodeConfig(network_magic=42, pool_keys=None), chain_db=chain_db)
    failed_a, failed_b = asyncio.Event(), asyncio.Event()
    add_a = pm._mk_add_fetched_block("peer-a", failed_a)
    add_b = pm._mk_add_fetched_block("peer-b", failed_b)
    point = Point(slot=1, hash=b"\x01" * 32)
    await add_a(point, blk)
    await add_a(point, blk)
    await add_b(point, blk)
    (p1, _), (p2, _), (p3, _) = chain_db.added

    await p1.enact(Invalidity.BlockItself)
    await asyncio.sleep(0)
    assert not failed_a.is_set()
    await p2.enact(Invalidity.BlockItself)
    await asyncio.sleep(0)
    assert failed_a.is_set()
    await p3.enact(Invalidity.BlockItself)
    await asyncio.sleep(0)
    assert not failed_b.is_set()


async def test_an_invalid_prefix_is_never_forgiven() -> None:
    blk = _conway_block()
    chain_db = _CapturingChainDb()
    pm = PeerManager(NodeConfig(network_magic=42, pool_keys=None), chain_db=chain_db)
    failed = asyncio.Event()
    await pm._mk_add_fetched_block("peer-a", failed)(Point(slot=1, hash=b"\x01" * 32), blk)
    ((punish, _),) = chain_db.added
    await punish.enact(Invalidity.BlockPrefix)
    await asyncio.sleep(0)
    assert failed.is_set()


# ---------------------------------------------------------------------------
# The known points (M7.0.14: the legacy FindIntersect never offered the anchor)
# ---------------------------------------------------------------------------


class _Blk:
    def __init__(self, slot: int, block_no: int) -> None:
        self.f = HeaderFields(slot=slot, block_no=block_no, hash=bytes([slot]) * 32)

    def get_header_fields(self) -> HeaderFields:
        return self.f


ANCHOR = Anchor(slot=100, hash=b"\xaa" * 32, block_no=50)


def _frag(n: int) -> AnchoredFragment[Any]:
    return AnchoredFragment.from_oldest_first(ANCHOR, [_Blk(101 + i, 51 + i) for i in range(n)])


class _ChainDbView:
    def __init__(self, frag: AnchoredFragment[Any]) -> None:
        self.frag = frag

    def get_current_chain(self, _tx: Any = None) -> AnchoredFragment[Any]:
        return self.frag


def test_the_known_points_include_the_anchor_of_a_fragment_shorter_than_k() -> None:
    db = _ChainDbView(_frag(3))
    pts = known_points(db, 5)
    # mkOffsets 5 3 = [0, 1, 2, 3]: the head, its two predecessors, the anchor.
    assert pts == [
        Point(slot=103, hash=bytes([103]) * 32),
        Point(slot=102, hash=bytes([102]) * 32),
        Point(slot=101, hash=bytes([101]) * 32),
        anchor_to_point(ANCHOR),
    ]


def test_the_known_points_are_read_at_each_connect() -> None:
    """The provider is evaluated whenever chain-sync asks, so a reconnect offers
    the chain as it is then, not the boot-time fragment.
    """
    db = _ChainDbView(_frag(0))
    pm = PeerManager(
        NodeConfig(network_magic=42, pool_keys=None), known_points=lambda: known_points(db, 5)
    )
    # An empty fragment: mkOffsets k 0 = [0, 0], the anchor twice.
    assert pm.known_points == [anchor_to_point(ANCHOR)] * 2
    db.frag = _frag(2)
    assert pm.known_points[0] == Point(slot=102, hash=bytes([102]) * 32)
    assert pm.known_points[-1] == anchor_to_point(ANCHOR)


@pytest.mark.golden
def test_the_nodes_known_points_offer_the_immutable_tip(tmp_path: Path) -> None:
    """Over the devnet database the current chain is anchored at the ImmutableDB
    tip (slot 1812) with no volatile blocks: the points are that anchor.
    """

    def body(config: NodeConfig, chain_db: Any) -> Any:
        return known_points(chain_db, config.security_param), chain_db.get_tip_point()

    pts, tip = with_devnet_chain_db(tmp_path, body)
    assert tip.slot == DEVNET_TIP_SLOT
    assert pts == [tip, tip]


def test_the_era_of_a_fetched_block_is_its_hard_fork_index() -> None:
    assert _conway_block().era_index == CardanoEra.CONWAY
