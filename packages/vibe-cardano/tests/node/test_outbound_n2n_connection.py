"""An outbound N2N connection of the static-peer connector, over real sockets.

Haskell (ouroboros-network f4bf3dd0 unless noted):

* the connection handler builds the mux after the handshake from the
  negotiated bundle (``ouroboros-network/framework/lib/Ouroboros/Network/ConnectionHandler.hs:
  380-385``): ``nodeToNodeProtocols`` with peer sharing only when it was agreed
  (``cardano-diffusion/lib/Cardano/Network/NodeToNode.hs:325-333``), each
  direction with its budget (``blockFetchProtocolLimits`` and the others,
  ``Cardano/Network/NodeToNode.hs:357-539``; the block-fetch initiator's
  23,083,962 bytes);
* the ``ConnectionId`` is the socket's local and remote address
  (``ouroboros-network/framework/lib/Ouroboros/Network/ConnectionId.hs:22-46``);
* a mini-protocol that throws fails the mux and so the whole connection
  (the mux's ``monitor``, ``network-mux/src/Network/Mux.hs:490-621``), a
  responder's exception included;
* ``mkPunishThisThread`` throws ``PeerSentAnInvalidBlockException`` to the
  fetch client's thread (ouroboros-consensus
  ``Ouroboros/Consensus/Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:49-53``):
  that ends the client's connection only, a ``ShutdownPeer`` of the rethrow
  policy, and the governor connects again later.

The remote is a responder speaking the wire protocol: the handshake on the
bearer, then a duplex mux with the node-to-node bundle.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest

from vibe.cardano.network import node_to_node as n2n
from vibe.cardano.network.connection_id import ConnectionId, connection_id_from_sockets
from vibe.cardano.network.handshake import api as hs_api
from vibe.cardano.network.handshake import server as hs_server
from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions
from vibe.cardano.node.config import PeerAddress
from vibe.cardano.node.static_peers import StaticPeer, StaticPeerConnector
from vibe.cardano.storage.chain_db.api import mk_punish_this_thread
from vibe.core.multiplexer import Bearer, MiniProtocolChannel, Multiplexer
from vibe.core.resource_registry import with_registry

from .static_peer_harness import ConnectorApps, LoopThread, Sleeps, serve, wait_until

pytestmark = pytest.mark.unit

MAGIC = 42
SEED = 11


@dataclass
class _RemoteConnection:
    """The remote's side of one accepted connection."""

    sockname: Any
    peername: Any
    mux: Multiplexer
    init: dict[int, MiniProtocolChannel]
    resp: dict[int, MiniProtocolChannel]
    closed: asyncio.Event = field(default_factory=asyncio.Event)


class _Remote:
    """A node-to-node responder: the handshake on the bearer, then a duplex mux that idles."""

    def __init__(self) -> None:
        self.connections: list[_RemoteConnection] = []
        self.server: asyncio.Server | None = None
        versions = node_to_node_versions(
            MAGIC, lambda _v, agreed: agreed, peer_sharing=PeerSharing.DISABLED
        )
        self._answer = lambda data: hs_server.run_n2n_handshake_server(data, versions)

    async def start(self) -> PeerAddress:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return PeerAddress(host="127.0.0.1", port=self.server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        for c in self.connections:
            await c.mux.close()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        bearer = Bearer(reader, writer)
        try:
            run = await hs_server.run_handshake_server_on_bearer(bearer, self._answer)
            if not isinstance(run.outcome, hs_api.HandshakeNegotiationResult):
                return
            mux = Multiplexer(bearer, is_initiator=False)
            init, resp = n2n.register_node_to_node_protocols(
                mux, n2n.node_to_node_protocols(peer_sharing=False), outbound=False, duplex=True
            )
            conn = _RemoteConnection(
                writer.get_extra_info("sockname"),
                writer.get_extra_info("peername"),
                mux,
                init,
                resp,
            )
            self.connections.append(conn)
            try:
                await mux.run()
            except Exception:
                pass
            finally:
                conn.closed.set()
                await mux.close()
        finally:
            await bearer.close()

    def open_connections(self) -> int:
        return sum(1 for c in self.connections if not c.closed.is_set())


# ---------------------------------------------------------------------------
# The connection after the handshake
# ---------------------------------------------------------------------------


@pytest.fixture
async def remote() -> AsyncIterator[_Remote]:
    r = _Remote()
    yield r
    await r.stop()


def _connector(**kw: Any) -> StaticPeerConnector:
    return StaticPeerConnector([], network_magic=MAGIC, peer_sharing=False, **kw)


async def test_outbound_registers_the_negotiated_set_with_haskell_budgets(remote: _Remote) -> None:
    """PeerSharingDisabled agreed: no protocol 10 in ``nodeToNodeProtocols``
    (NodeToNode.hs:259-334); duplex: both directions of the rest, each with Haskell's
    budget. ``outboundConnectionHandler`` ran the handshake on the bearer before the mux
    existed (ConnectionHandler.hs:316-394), so 0 is not in it. The block-fetch initiator
    has its 23,083,962 bytes: no override.
    """
    address = await remote.start()
    connector = _connector()
    conn = await connector._connect(address)
    try:
        channels = conn.mux._channels
        assert conn.duplex and not conn.peer_sharing
        assert set(channels) == {(n, d) for n in (2, 3, 4, 8) for d in (True, False)}
        defaults = n2n.DEFAULT_MINI_PROTOCOL_PARAMETERS
        for num, fn in (
            (2, n2n.chain_sync_protocol_limits),
            (3, n2n.block_fetch_protocol_limits),
            (4, n2n.tx_submission_protocol_limits),
            (8, n2n.keep_alive_protocol_limits),
        ):
            limits = fn(defaults)
            assert channels[(num, True)].max_ingress_size == limits.initiator
            assert channels[(num, False)].max_ingress_size == limits.responder
            assert conn.channels[num] is channels[(num, True)]
            assert conn.resp_channels[num] is channels[(num, False)]
        assert channels[(3, True)].max_ingress_size == 23_083_962
    finally:
        await connector._close_connection(conn)


async def test_the_connection_id_is_the_sockets(remote: _Remote) -> None:
    """``ConnectionId { localAddress, remoteAddress }`` from ``getsockname`` and
    ``getpeername``: the remote sees the same pair the other way round.
    """
    address = await remote.start()
    connector = _connector()
    conn = await connector._connect(address)
    try:
        wait = time.monotonic() + 5
        while not remote.connections and time.monotonic() < wait:
            await asyncio.sleep(0.01)
        theirs = remote.connections[0]
        assert conn.connection_id == connection_id_from_sockets(theirs.peername, theirs.sockname)
        assert isinstance(conn.connection_id, ConnectionId)
        assert conn.connection_id.remote_address.port == address.port
        assert str(conn.connection_id).endswith(f"-127.0.0.1:{address.port}")
    finally:
        await connector._close_connection(conn)


# ---------------------------------------------------------------------------
# The connection under the connector
# ---------------------------------------------------------------------------


class _Run:
    """A connector on a loop thread of the test's registry, dialling ``n`` remotes."""

    def __init__(self, reg: Any, n: int, apps: ConnectorApps, waits: int) -> None:
        self.lt = LoopThread(reg)
        self.remotes = [_Remote() for _ in range(n)]
        self.addresses = [self.lt.call(r.start()) for r in self.remotes]
        self.sleeps = Sleeps(waits)
        self.connector = StaticPeerConnector(
            [StaticPeer(a) for a in self.addresses],
            network_magic=MAGIC,
            peer_sharing=False,
            apps=apps,
            registry=reg,
            rng=random.Random(SEED),
            sleep=self.sleeps,
        )

    def start(self) -> _Run:
        self.lt.call(self.connector.start())
        return self

    def close(self) -> None:
        self.lt.call(self.connector.stop())
        for r in self.remotes:
            self.lt.call(r.stop())
        self.lt.close()


def test_a_connection_runs_the_apps_with_its_connection_id_and_trust() -> None:
    """Each app gets the negotiated version and the context of the socket's ``ConnectionId``;
    the connected log line is the one the devnet scripts parse.
    """
    apps = ConnectorApps()
    with with_registry() as reg:
        run = _Run(reg, 1, apps, waits=1).start()
        try:
            wait_until(lambda: apps.count("ka") == 1 and apps.count("bf") == 1, 5, "the apps")
            assert run.connector.connected_count == 1
            assert run.connector.peer_ids == [str(run.addresses[0])]
            conn = run.connector._peers[str(run.addresses[0])].connection
            assert conn is not None
            for _name, version, ctx in apps.calls:
                assert ctx.eic_connection_id == conn.connection_id
                assert ctx.eic_extra_flags is False
                assert version == conn.version
            assert run.sleeps.delays == []
        finally:
            run.close()
        assert run.connector.connected_count == 0


def test_a_responder_failure_closes_the_connection(caplog: pytest.LogCaptureFixture) -> None:
    """The remote's keep-alive client sends a message with a wrong key: our keep-alive
    responder fails, which fails the mux and so the connection (the mux's ``monitor``,
    ``network-mux/src/Network/Mux.hs:490-621``); the
    initiator apps end with it and the peer is dialled again after the error delay.
    """
    apps = ConnectorApps()
    with caplog.at_level(logging.INFO, logger="vibe.cardano.node.static_peers"):
        with with_registry() as reg:
            run = _Run(reg, 1, apps, waits=1).start()
            try:
                remote = run.remotes[0]
                wait_until(lambda: apps.count("ka") == 1, 5, "the first connection")
                first = remote.connections[0]
                run.lt.call(first.init[n2n.KEEP_ALIVE_MINI_PROTOCOL_NUM].send(b"\x82\x05\x07"))
                wait_until(lambda: len(remote.connections) == 2, 10, "the redial")
                assert first.closed.is_set()
                rng = random.Random(SEED)
                rng.getrandbits(64)  # the connection's own generator, split off at its start
                assert run.sleeps.delays == [10.0 + rng.uniform(0.1, 4.0)]
                wait_until(lambda: apps.count("ka") == 2, 5, "the second connection's apps")
            finally:
                run.close()
    assert "a responder failed, closing the connection" in caplog.text


def test_a_punished_fetch_client_ends_only_its_connection() -> None:
    """``mkPunishThisThread`` throws ``PeerSentAnInvalidBlockException`` to the fetch
    client's thread of the connection to remote 0: that connection ends and is dialled
    again; the connection to remote 1 is not touched.
    """
    punishments: list[Any] = []
    ports: list[int] = []

    def bf(ctx: Any, channel: Any) -> None:
        if not punishments and ctx.eic_connection_id.remote_address.port == ports[0]:
            punishments.append(mk_punish_this_thread())  # this thread is the one punished
        serve(ctx, channel)

    apps = ConnectorApps(bf=bf)
    with with_registry() as reg:
        run = _Run(reg, 2, apps, waits=1)
        ports.extend(a.port for a in run.addresses)
        run.start()
        try:
            wait_until(lambda: apps.count("bf") == 2 and punishments, 5, "both fetch clients")
            other = run.remotes[1].connections[0]
            # chain selection enacts the punishment from its own thread
            asyncio.run(punishments[0].enact(None))
            wait_until(lambda: len(run.remotes[0].connections) == 2, 10, "remote 0 redialled")
            assert run.remotes[0].connections[0].closed.is_set()
            wait_until(lambda: apps.count("bf") == 3, 5, "the new fetch client")
            assert len(run.remotes[1].connections) == 1 and not other.closed.is_set()
            rng = random.Random(SEED)
            # the two connections' own generators, split off as they started
            rng.getrandbits(64)
            rng.getrandbits(64)
            assert run.sleeps.delays == [10.0 + rng.uniform(0.1, 4.0)]
            wait_until(lambda: run.connector.connected_count == 2, 5, "both connected")
        finally:
            run.close()
