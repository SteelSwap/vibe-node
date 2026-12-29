"""A responder that ends cleanly is run again on the same connection.

Haskell's inbound governor restarts a responder whose run returned
``Right ()`` (the peer sent MsgDone) and stops the mux only on ``Left e``
(ouroboros-network f4bf3dd0, framework/lib/Ouroboros/Network/
InboundGovernor.hs:433-475, ``TrResponderRestarted``). On the 2026-12-24
devnet run each Haskell node ended its chain-sync with vibe-node cleanly,
promoted vibe-node again about two minutes later and sent a new
MsgFindIntersect on the same connection. vibe-node's chain-sync server had
returned on MsgDone and was never started again, so Haskell's client hit
its 10 s intersect limit (ExceededTimeLimit, ServerHasAgency SingIntersect)
and closed the connection.
"""

from __future__ import annotations

import asyncio
from typing import Any, NamedTuple

import cbor2

from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.network.blockfetch.codec import BLOCK_FETCH_N2N_ID
from vibe.cardano.network.chainsync import (
    CHAIN_SYNC_N2N_ID,
    MsgIntersectNotFound,
    decode_server_message,
    encode_done,
    encode_find_intersect,
)
from vibe.cardano.network.keepalive import KEEP_ALIVE_PROTOCOL_ID
from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle
from vibe.core.multiplexer import MiniProtocolChannel, Multiplexer


class _Follower:
    """A header follower that finds no intersection (``followerForward`` gives ``Nothing``)."""

    def __init__(self, db: _ChainDB, fid: int) -> None:
        self.db, self.id = db, fid

    async def follower_forward(self, points: list[Any]) -> None:
        return None

    async def follower_close(self) -> None:
        self.db.closed.append(self.id)


class _ChainDB:
    """Only what the chain-sync responder uses: the current chain and one follower per run.

    The ported ChainDB API: ``aChainSyncServer`` opens the follower inside
    the run and closes it however the run ends (NodeToNode.hs:858-883).
    """

    def __init__(self) -> None:
        self.opened: list[int] = []
        self.closed: list[int] = []

    def get_current_chain(self) -> AnchoredFragment[Any]:
        return AnchoredFragment.empty(ANCHOR_GENESIS)

    async def new_follower(self, _registry: Any, _chain_type: Any, _component: Any) -> _Follower:
        self.opened.append(len(self.opened))
        return _Follower(self, self.opened[-1])


class _Bearer:
    """A bearer the tests never run; the mux only registers the channels."""

    async def read_segment(self):  # pragma: no cover - never called
        raise ConnectionError

    async def write_many(self, segments) -> None:  # pragma: no cover
        return None

    async def close(self) -> None:
        return None


def _channels() -> tuple[Multiplexer, dict[int, MiniProtocolChannel]]:
    """The responder channels of one connection's mux.

    The mux owns the responder runs (its job pool, network-mux
    ``withJobPool``), so the teardown closes it.
    """
    mux = Multiplexer(_Bearer(), is_initiator=False)
    channels = {
        p: mux.add_protocol(p)
        for p in (CHAIN_SYNC_N2N_ID, BLOCK_FETCH_N2N_ID, KEEP_ALIVE_PROTOCOL_ID)
    }
    return mux, channels


def _feed(ch: MiniProtocolChannel, data: bytes) -> None:
    """Queue bytes on the channel's ingress as the demuxer does, one SDU."""
    ch.ingress.queue(data, ch.ingress.length + 8 + len(data))


async def _reply(ch: MiniProtocolChannel) -> bytes:
    """Take what the channel sent, as the muxer would (its egress demand)."""

    async def _take() -> bytes:
        demand = await ch.egress_queue.get()
        return demand.wanton.take(len(demand.wanton))

    return await asyncio.wait_for(_take(), timeout=2)


class _Conn(NamedTuple):
    mux: Multiplexer
    channels: dict[int, MiniProtocolChannel]
    stop: asyncio.Event
    tasks: list[asyncio.Task[None]]


async def _start(chain_db: Any) -> _Conn:
    mux, channels = _channels()
    stop = asyncio.Event()
    tasks = await launch_responder_bundle(channels, chain_db, None, stop, peer_info="t")
    return _Conn(mux, channels, stop, tasks)


async def _stop(conn: _Conn) -> None:
    """Tear the connection down: the bundle's tasks, then the mux, which cancels the runs."""
    conn.stop.set()
    for t in conn.tasks:
        t.cancel()
    await asyncio.gather(*conn.tasks, return_exceptions=True)
    await conn.mux.close()


async def test_chain_sync_answers_a_new_find_intersect_after_msg_done() -> None:
    chain_db = _ChainDB()
    conn = await _start(chain_db)
    cs = conn.channels[CHAIN_SYNC_N2N_ID]
    try:
        for _ in range(2):
            _feed(cs, encode_find_intersect([ORIGIN]))
            assert isinstance(decode_server_message(await _reply(cs)), MsgIntersectNotFound)
            _feed(cs, encode_done())
        _feed(cs, encode_find_intersect([ORIGIN]))
        assert isinstance(decode_server_message(await _reply(cs)), MsgIntersectNotFound)
        # A follower per run; every finished run closed its own.
        assert chain_db.opened == [0, 1, 2]
        assert chain_db.closed == [0, 1]
    finally:
        await _stop(conn)
    assert chain_db.closed == [0, 1, 2]


async def test_keep_alive_answers_after_msg_done() -> None:
    conn = await _start(None)
    ka = conn.channels[KEEP_ALIVE_PROTOCOL_ID]
    try:
        _feed(ka, cbor2.dumps([0, 7]))
        assert cbor2.loads(await _reply(ka)) == [1, 7]
        _feed(ka, cbor2.dumps([2]))
        _feed(ka, cbor2.dumps([0, 8]))
        assert cbor2.loads(await _reply(ka)) == [1, 8]
    finally:
        await _stop(conn)


async def test_a_closed_channel_ends_the_responder_instead_of_restarting() -> None:
    chain_db = _ChainDB()
    conn = await _start(chain_db)
    try:
        for ch in conn.channels.values():
            ch.close()
        done, pending = await asyncio.wait(conn.tasks, timeout=2)
        assert not pending
        # The responders were waiting for their on-demand start, so no run
        # opened a follower (aChainSyncServer opens it inside the run).
        assert chain_db.opened == [] and chain_db.closed == []
    finally:
        await _stop(conn)
