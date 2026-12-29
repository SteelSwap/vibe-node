"""An outbound N2N connection: its negotiated protocol set, and two live stalls.

Haskell (ouroboros-network f4bf3dd0 unless noted):

* the connection handler builds the mux after the handshake from the
  negotiated bundle (``framework/lib/Ouroboros/Network/ConnectionHandler.hs:
  380-385``): ``nodeToNodeProtocols`` with peer sharing only when it was agreed
  (``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:325-333``), each
  direction with its budget (``framework/lib/Ouroboros/Network/Mux.hs:304-327``);
* LIVE-1: ``MsgNoBlocks`` runs ``rejectedFetchBatch``, which takes the range out
  of the peer's in-flight set so the decision asks for it again
  (``lib/Ouroboros/Network/BlockFetch/Client.hs:210-215``,
  ``BlockFetch/ClientState.hs:658-694``);
* LIVE-10: ``MsgBlock`` is decoded with the block decoder in ``BFStreaming``
  (``protocols/lib/Ouroboros/Network/Protocol/BlockFetch/Codec.hs:122-123``);
  a failure is the driver's ``DecoderFailure`` (``framework/lib/Ouroboros/
  Network/Driver/Limits.hs:139``), which ends the client and the connection
  (network-mux ``Mux.hs:607-621``), and the dead client's in-flight state is
  dropped (``BlockFetch/ClientRegistry.hs:155-201``).

The remote here is a vibe responder speaking the wire protocol. The block
vectors are the vendored ouroboros-consensus goldens.
"""

from __future__ import annotations

import asyncio
import io
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import cbor2
import pytest

from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra
from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import HardForkBlock
from vibe.cardano.network import node_to_node as n2n
from vibe.cardano.network.blockfetch.codec import (
    encode_batch_done,
    encode_no_blocks,
    encode_start_batch,
)
from vibe.cardano.network.chainsync import Point
from vibe.cardano.network.handshake.codec import PeerSharing
from vibe.cardano.network.handshake_protocol import run_handshake_server
from vibe.cardano.node.config import NodeConfig, PeerAddress
from vibe.cardano.node.peer_manager import (
    PeerManager,
    _DecodingBlockSink,
    _FetchedBlock,
    _PeerConnection,
    decode_fetched_block,
)
from vibe.cardano.serialization.cardano_block import encode_disk_block
from vibe.core.multiplexer import Bearer, MiniProtocolChannel, Multiplexer
from vibe.core.protocols.limits import DecoderFailure

pytestmark = pytest.mark.unit

MAGIC = 42
_GOLDEN = (
    Path(__file__).resolve().parents[4]
    / "vendor/ouroboros-consensus/ouroboros-consensus-cardano/golden/cardano"
)
#: A Conway block as MsgBlock carries it: tag 24 of ``[7, block]``
#: (``CardanoNodeToNodeVersion2/Block_Conway``).
N2N_BLOCK_CONWAY = _GOLDEN / "CardanoNodeToNodeVersion2" / "Block_Conway"
#: Tag 24 of the bytes ``<CARDANO_BLOCK>``, which no block decoder reads
#: (``CardanoNodeToNodeVersion2/SerialisedBlock_Conway``).
N2N_SERIALISED_PLACEHOLDER = _GOLDEN / "CardanoNodeToNodeVersion2" / "SerialisedBlock_Conway"

RANGE = (Point(slot=10, hash=b"\x01" * 32), Point(slot=20, hash=b"\x02" * 32))


def _goldens() -> None:
    if not N2N_BLOCK_CONWAY.exists():
        pytest.skip("vendored ouroboros-consensus goldens are not checked out")


def _messages(payload: bytes) -> list[object]:
    """The CBOR messages of one SDU payload."""
    out, buf = [], io.BytesIO(payload)
    while buf.tell() < len(payload):
        out.append(cbor2.load(buf))
    return out


Reply = Callable[[MiniProtocolChannel], Awaitable[None]]


class _Remote:
    """A responder that handshakes, then answers each MsgRequestRange with ``reply``."""

    def __init__(self, reply: Reply) -> None:
        self.reply = reply
        self.requests: list[list] = []
        self.request_seen = asyncio.Event()
        self.closed = asyncio.Event()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        mux = Multiplexer(Bearer(reader, writer), is_initiator=False)
        hs = mux.add_protocol(0)
        task = asyncio.create_task(mux.run())
        try:
            await run_handshake_server(hs, MAGIC, peer_sharing=PeerSharing.DISABLED)
            _, resp = n2n.register_node_to_node_protocols(
                mux, n2n.node_to_node_protocols(peer_sharing=False), outbound=False, duplex=True
            )
            bf = resp[n2n.BLOCK_FETCH_MINI_PROTOCOL_NUM]
            while True:
                for msg in _messages(await bf.recv()):
                    if isinstance(msg, list) and msg and msg[0] == 0:
                        self.requests.append(msg)
                        self.request_seen.set()
                        await self.reply(bf)
        except Exception:
            pass
        finally:
            self.closed.set()
            await mux.close()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.fixture
async def connect() -> AsyncIterator[Callable[[Reply], Awaitable[tuple]]]:
    """Connect a PeerManager to a :class:`_Remote`; tear both down after."""
    made: list[tuple] = []

    async def _connect(reply: Reply) -> tuple[PeerManager, _PeerConnection, _Remote]:
        remote = _Remote(reply)
        server = await asyncio.start_server(remote.handle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        cfg = NodeConfig(network_magic=MAGIC, peer_sharing=False, pool_keys=None)
        pm = PeerManager(cfg)
        peer = _PeerConnection(address=PeerAddress(host="127.0.0.1", port=port))
        await pm._connect_peer(peer)
        made.append((pm, peer, server))
        return pm, peer, remote

    yield _connect
    for pm, peer, server in made:
        await pm._disconnect_peer(peer)
        if pm._processor_task is not None:
            pm._processor_task.cancel()
            await asyncio.gather(pm._processor_task, return_exceptions=True)
        server.close()
        await server.wait_closed()


# ---------------------------------------------------------------------------
# The negotiated protocol set of an outbound connection
# ---------------------------------------------------------------------------


async def test_outbound_registers_the_negotiated_set_with_haskell_budgets(connect) -> None:
    async def _silent(_bf: MiniProtocolChannel) -> None:
        return None

    _pm, peer, _remote = await connect(_silent)
    channels = peer.mux._channels
    # PeerSharingDisabled agreed: no protocol 10 (NodeToNode.hs:332-333);
    # Duplex: both directions of the rest (Mux.hs:323-327). The handshake ran
    # on the bearer before the mux existed, so 0 is not in it
    # (ConnectionHandler.hs:380-385).
    assert set(channels) == {(n, d) for n in (2, 3, 4, 8) for d in (True, False)}
    defaults = n2n.DEFAULT_MINI_PROTOCOL_PARAMETERS
    for num, fn in (
        (2, n2n.chain_sync_protocol_limits),
        (3, n2n.block_fetch_protocol_limits),
        (4, n2n.tx_submission_protocol_limits),
        (8, n2n.keep_alive_protocol_limits),
    ):
        limits = fn(defaults)
        assert channels[(num, False)].max_ingress_size == limits.responder
        if num != 3:
            assert channels[(num, True)].max_ingress_size == limits.initiator
    # The documented deviation: vibe's fetch client has no in-flight byte
    # watermark yet, so its own block-fetch queue stays unlimited.
    assert channels[(3, True)].max_ingress_size == 0


# ---------------------------------------------------------------------------
# LIVE-1: MsgNoBlocks releases the range
# ---------------------------------------------------------------------------


async def test_no_blocks_releases_the_range_and_it_is_fetched_again(connect) -> None:
    async def _no_blocks(bf: MiniProtocolChannel) -> None:
        await bf.send(encode_no_blocks())

    pm, peer, remote = await connect(_no_blocks)
    await pm._shared_range_queue.put(RANGE)
    # The released range goes back on the shared queue and the client asks
    # for it again: a second MsgRequestRange for the same points.
    async with asyncio.timeout(5):
        while len(remote.requests) < 2:
            await asyncio.sleep(0.01)
    assert remote.requests[0] == remote.requests[1]
    assert not peer.failed.is_set()
    # Never more than the one outstanding request in flight for the peer.
    assert len(pm._range_tracker._in_flight.get(str(peer.address), [])) <= 1


def test_range_tracker_no_blocks_leaves_in_flight_and_requeues() -> None:
    from vibe.cardano.node.peer_manager import _RangeTracker

    q: asyncio.Queue = asyncio.Queue()
    tracker = _RangeTracker(q)
    tracker.on_range_sent("p", RANGE)
    tracker.on_no_blocks("p", RANGE)
    assert tracker._in_flight["p"] == []
    assert q.get_nowait() == RANGE
    # A later disconnect does not queue it a second time.
    tracker.on_peer_disconnect("p")
    assert q.empty()


# ---------------------------------------------------------------------------
# LIVE-10: an undecodable block fails the peer and releases its range
# ---------------------------------------------------------------------------


async def test_an_undecodable_block_fails_the_connection_and_requeues(connect) -> None:
    _goldens()
    bad = N2N_SERIALISED_PLACEHOLDER.read_bytes()
    assert cbor2.loads(bad).tag == 24  # the wire shape is right; the block is not

    async def _bad_block(bf: MiniProtocolChannel) -> None:
        await bf.send(encode_start_batch())
        # MsgBlock carries the tag-24 item as is: [4, tag24(bytes)].
        await bf.send(b"\x82\x04" + bad)
        await bf.send(encode_batch_done())

    pm, peer, remote = await connect(_bad_block)
    await pm._shared_range_queue.put(RANGE)
    async with asyncio.timeout(5):
        await peer.failed.wait()
    # The block-fetch client has ended; its range is back for another peer.
    await asyncio.sleep(0.05)
    assert pm._range_tracker._in_flight.get(str(peer.address), []) == []
    assert pm._shared_range_queue.get_nowait() == RANGE
    assert pm._shared_block_queue.empty()


def _sink(target: asyncio.Queue) -> _DecodingBlockSink:
    return _DecodingBlockSink(lambda b: _FetchedBlock(decode_fetched_block(b)), target)


def _inner(wire: bytes) -> bytes:
    """The bytes inside a ``MsgBlock``'s tag-24 item (the disk envelope)."""
    return cbor2.loads(wire).value


async def test_a_haskell_block_passes_the_sink() -> None:
    """The vendored N2N Conway block decodes on the connection into a HardForkBlock."""
    _goldens()
    PeerManager(NodeConfig(network_magic=MAGIC, pool_keys=None))  # registers the decoders
    target: asyncio.Queue = asyncio.Queue()
    wire = N2N_BLOCK_CONWAY.read_bytes()
    inner = _inner(wire)
    await _sink(target).put(wire)  # the MsgBlock's item, tag24(bytes), as the receiver queues it
    fetched = target.get_nowait()
    assert isinstance(fetched, _FetchedBlock)
    assert isinstance(fetched.block, HardForkBlock)
    assert fetched.block.era_index == CardanoEra.CONWAY
    assert encode_disk_block(fetched.block.envelope) == inner  # the bytes inside tag 24


def _tag24(inner: bytes) -> bytes:
    return cbor2.dumps(cbor2.CBORTag(24, inner))


@pytest.mark.parametrize(
    "wire",
    [
        _tag24(b"\xff"),  # not CBOR inside
        _tag24(cbor2.dumps([7, [1, 2]])),  # a Conway "block" [1, 2]
        _tag24(cbor2.dumps([9, []])),  # unknown block tag 9
        _tag24(cbor2.dumps([7, [1, 2]]) + b"\x00"),  # trailing bytes inside tag 24
        cbor2.dumps([7, [1, 2]]),  # no tag 24: unwrapCBORinCBOR wants one
    ],
    ids=["not-cbor", "not-a-block", "unknown-tag", "trailing", "no-tag-24"],
)
async def test_the_sink_raises_decoder_failure(wire: bytes) -> None:
    PeerManager(NodeConfig(network_magic=MAGIC, pool_keys=None))
    target: asyncio.Queue = asyncio.Queue()
    with pytest.raises(DecoderFailure):
        await _sink(target).put(wire)
    assert target.empty()


async def test_a_haskell_block_off_the_wire_reaches_the_block_queue(connect) -> None:
    """The receiver and the sink together: ``[4, tag24(block)]`` as a Haskell
    server sends it decodes on the connection and is queued, and the
    connection stays up. (M7.8.9's live check: the receiver queued the tag-24
    item while the sink read it as the bytes inside, so no block decoded.)
    """
    _goldens()
    wire = N2N_BLOCK_CONWAY.read_bytes()

    async def _good_block(bf: MiniProtocolChannel) -> None:
        await bf.send(encode_start_batch())
        await bf.send(b"\x82\x04" + wire)
        await bf.send(encode_batch_done())

    pm, peer, remote = await connect(_good_block)
    await pm._shared_range_queue.put(RANGE)
    async with asyncio.timeout(5):
        fetched = await pm._shared_block_queue.get()
    assert isinstance(fetched.block, HardForkBlock)
    assert fetched.block.era_index == CardanoEra.CONWAY
    assert encode_disk_block(fetched.block.envelope) == _inner(wire)
    assert not peer.failed.is_set()


async def test_a_byron_block_reaches_the_chain_db_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the Byron codecs registered (the node registers them at start), a
    Byron block decodes as Haskell's does: a Byron HardForkBlock, queued.

    The registries are the process's (one registration per tag), so the test
    registers into fresh copies, as the other Byron codec tests do.
    """
    _goldens()
    from vibe.cardano.consensus.byron import serialisation as bs
    from vibe.cardano.serialization import cardano_block as cb

    monkeypatch.setattr(cb, "_BLOCK_DECODERS", dict(cb._DEFAULT_BLOCK_DECODERS))
    monkeypatch.setattr(cb, "_HEADER_DECODERS", dict(cb._DEFAULT_HEADER_DECODERS))

    bs.register_byron_codecs(bs.ByronCodecConfig(100))  # the goldens' kEpochSlots
    target: asyncio.Queue = asyncio.Queue()
    wire = (_GOLDEN / "CardanoNodeToNodeVersion2" / "Block_Byron_regular").read_bytes()
    await _sink(target).put(wire)
    assert target.get_nowait().block.era_index == CardanoEra.BYRON


async def test_the_producer_inline_processor_stores_what_was_fetched_even_when_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A producer connection's fetched blocks are handed on in order, including
    those still queued when the connection's tasks are cancelled.
    """
    _goldens()
    pm = PeerManager(NodeConfig(network_magic=MAGIC, pool_keys=None))
    stored: list[_FetchedBlock] = []

    async def _record(_self: PeerManager, fetched: _FetchedBlock, _n: list[int]) -> None:
        stored.append(fetched)

    monkeypatch.setattr(PeerManager, "_process_block_inline", _record)
    queue: asyncio.Queue = asyncio.Queue()
    sink = _sink(queue)
    wire = N2N_BLOCK_CONWAY.read_bytes()
    task = asyncio.create_task(pm._inline_block_processor(queue, asyncio.Event()))
    await sink.put(wire)
    await asyncio.sleep(0.05)
    await sink.put(wire)
    await sink.put(wire)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert len(stored) == 3
