"""N2N responders start on demand, through the mux (M7.7.4c, VNODE-460).

Haskell: every node-to-node responder starts by ``miniProtocolStart``
(framework ``Ouroboros/Network/Mux.hs:314-317``): chain-sync, block-fetch,
tx-submission and peer sharing ``StartOnDemand``, keep-alive
``StartOnDemandAny`` (cardano-diffusion ``Cardano/Network/NodeToNode.hs:262-330``,
ouroboros-network f4bf3dd0). The inbound governor puts every responder of a
new connection in its on-demand state (``InboundGovernor.hs:338-370``) and
restarts one that returned ``Right ()`` the same way (:433-475,
``runResponder`` :793-827 -> ``runMiniProtocolSTM``). The mux's monitor forks
the responder thread only once the peer's first SDU for it is queued
(network-mux ``Network/Mux.hs:581-606``), keep-alive also when any
``StartOnDemand`` responder starts (:747-765). The thread is what runs
``runPeerWithLimits`` and opens the chain-sync follower (ouroboros-consensus
88ae3dbc, ``Ouroboros/Consensus/Network/NodeToNode.hs:858-880``,
``bracketWithPrivateRegistry``; keep-alive :1113-1127), so an idle responder
runs no time limit and holds no follower.

Measured on the M7.7.4b devnet run (2026-12-25): vibe started its chain-sync
responder on each duplex outbound connection at once; the Haskell node ran no
chain-sync client there, so after 3373 s vibe closed the connection with
``ExceededTimeLimit (StIdle)`` and redialled.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.network.chainsync import (
    MsgIntersectNotFound,
    decode_server_message,
    encode_done,
    encode_find_intersect,
)
from vibe.cardano.network.keepalive import KeepAliveState
from vibe.cardano.network.node_to_node import (
    BLOCK_FETCH_MINI_PROTOCOL_NUM,
    CHAIN_SYNC_MINI_PROTOCOL_NUM,
    KEEP_ALIVE_MINI_PROTOCOL_NUM,
    TX_SUBMISSION_MINI_PROTOCOL_NUM,
    node_to_node_protocols,
    register_node_to_node_protocols,
)
from vibe.cardano.node.miniprotocol_bundle import launch_responder_bundle
from vibe.core.multiplexer import MiniProtocolChannel, MiniProtocolStatus, Multiplexer

CS = CHAIN_SYNC_MINI_PROTOCOL_NUM
BF = BLOCK_FETCH_MINI_PROTOCOL_NUM
TS = TX_SUBMISSION_MINI_PROTOCOL_NUM
KA = KEEP_ALIVE_MINI_PROTOCOL_NUM

#: Test-scale ``ChainSyncIdleTimeout`` (Haskell's is 3373 s,
#: Diffusion/Configuration.hs:80-81).
_IDLE = 0.05


class _Bearer:
    """A bearer the tests never run; the mux only registers the channels."""

    async def read_segment(self):  # pragma: no cover - never called
        raise ConnectionError

    async def write_many(self, segments) -> None:  # pragma: no cover
        return None

    async def close(self) -> None:
        return None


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

    The ported ChainDB API (``newFollower``, ``getCurrentChain``):
    ``aChainSyncServer`` opens the follower inside the run
    (NodeToNode.hs:858-883) and closes it however the run ends.
    """

    def __init__(self) -> None:
        self.opened: list[int] = []
        self.closed: list[int] = []

    def get_current_chain(self) -> AnchoredFragment[Any]:
        return AnchoredFragment.empty(ANCHOR_GENESIS)

    async def new_follower(self, _registry: Any, _chain_type: Any, _component: Any) -> _Follower:
        self.opened.append(len(self.opened))
        return _Follower(self, self.opened[-1])


class _KaLimits:
    """``timeLimitsKeepAlive`` at test scale: StClient ``client``, StServer 60 s."""

    def __init__(self, client: float | None) -> None:
        self._client = client

    def time_limit_for_state(self, state: KeepAliveState) -> float | None:
        return self._client if state is KeepAliveState.StClient else 60.0


def _feed(ch: MiniProtocolChannel, data: bytes) -> None:
    """Queue bytes on the channel's ingress as the demuxer does, one SDU."""
    ch.ingress.queue(data, ch.ingress.length + 8 + len(data))


async def _reply(ch: MiniProtocolChannel) -> bytes:
    """Take what ``ch`` sent, as the muxer would (its egress demand)."""

    async def _take() -> bytes:
        while True:
            demand = await ch.egress_queue.get()
            if (demand.num, demand.is_initiator) == (ch.protocol_id, ch.is_initiator):
                return demand.wanton.take(len(demand.wanton))

    return await asyncio.wait_for(_take(), timeout=2)


class _Conn:
    """A duplex N2N connection's responders, as the inbound server launches them."""

    def __init__(
        self,
        chain_db: _ChainDB,
        *,
        ka_client_limit: float | None,
        cs_idle: float | None = _IDLE,
    ) -> None:
        self.mux = Multiplexer(_Bearer(), is_initiator=False)
        _init, self.resp = register_node_to_node_protocols(
            self.mux, node_to_node_protocols(peer_sharing=False), outbound=False, duplex=True
        )
        self.chain_db = chain_db
        self.stop = asyncio.Event()
        self.failed = asyncio.Event()
        self._ka_client_limit = ka_client_limit
        self._cs_idle = cs_idle
        self.tasks: list[asyncio.Task[None]] = []

    async def __aenter__(self) -> _Conn:
        self.tasks = await launch_responder_bundle(
            self.resp,
            self.chain_db,
            object(),  # building the tx-submission reader and writer does not touch it
            self.stop,
            peer_info="t",
            failed=self.failed,
            tx_submission_init_delay=None,
            chain_sync_idle_timeout=self._cs_idle,
            keep_alive_time_limits=_KaLimits(self._ka_client_limit),
        )
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.stop.set()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.mux.close()


async def test_idle_duplex_connection_is_not_timed_out() -> None:
    """No ingress: no responder runs, so no limit fires and no follower is open.

    Six chain-sync idle limits and six keep-alive StClient limits pass.
    """
    chain_db = _ChainDB()
    async with _Conn(chain_db, ka_client_limit=_IDLE) as conn:
        await asyncio.sleep(6 * _IDLE)
        assert not conn.failed.is_set()
        assert chain_db.opened == []
        status = {n: conn.resp[n].status for n in (CS, BF, TS, KA)}
        assert status == {
            CS: MiniProtocolStatus.START_ON_DEMAND,
            BF: MiniProtocolStatus.START_ON_DEMAND,
            TS: MiniProtocolStatus.START_ON_DEMAND,
            KA: MiniProtocolStatus.START_ON_DEMAND_ANY,
        }


async def test_first_message_starts_chain_sync_then_idle_limit_applies() -> None:
    """Once running, ``timeLimitsChainSync``'s StIdle limit applies (NodeToNode.hs:875-880)."""
    chain_db = _ChainDB()
    async with _Conn(chain_db, ka_client_limit=None) as conn:
        cs = conn.resp[CS]
        _feed(cs, encode_find_intersect([ORIGIN]))
        assert isinstance(decode_server_message(await _reply(cs)), MsgIntersectNotFound)
        assert chain_db.opened == [0]
        await asyncio.wait_for(conn.failed.wait(), 2)


async def test_chain_sync_data_starts_keep_alive_and_its_limit(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """``EventStartOnDemand`` starts keep-alive too (Mux.hs:747-765), under StClient's limit."""
    chain_db = _ChainDB()
    caplog.set_level(logging.WARNING, logger="vibe.cardano.node.miniprotocol_bundle")
    async with _Conn(chain_db, ka_client_limit=_IDLE, cs_idle=None) as conn:
        cs, ka = conn.resp[CS], conn.resp[KA]
        _feed(cs, encode_find_intersect([ORIGIN]))
        assert isinstance(decode_server_message(await _reply(cs)), MsgIntersectNotFound)
        assert ka.status is MiniProtocolStatus.RUNNING
        assert not ka.ingress  # no ping of its own
        await asyncio.wait_for(conn.failed.wait(), 2)
    msgs = [r.getMessage() for r in caplog.records]
    assert any("keep-alive" in m and "ExceededTimeLimit" in m for m in msgs), msgs


async def test_msg_done_restarts_on_demand() -> None:
    """After MsgDone the responder waits on demand again; the next run opens a new follower."""
    chain_db = _ChainDB()
    async with _Conn(chain_db, ka_client_limit=None) as conn:
        cs = conn.resp[CS]
        _feed(cs, encode_find_intersect([ORIGIN]))
        assert isinstance(decode_server_message(await _reply(cs)), MsgIntersectNotFound)
        _feed(cs, encode_done())
        for _ in range(200):
            if cs.status is MiniProtocolStatus.START_ON_DEMAND:
                break
            await asyncio.sleep(0.005)
        assert cs.status is MiniProtocolStatus.START_ON_DEMAND
        assert chain_db.opened == [0] and chain_db.closed == [0]
        await asyncio.sleep(6 * _IDLE)
        assert not conn.failed.is_set()
        assert chain_db.opened == [0]
        _feed(cs, encode_find_intersect([ORIGIN]))
        assert isinstance(decode_server_message(await _reply(cs)), MsgIntersectNotFound)
        assert chain_db.opened == [0, 1]
