"""Every peer-sharing server of the node answers from one node-wide state (M7.7.5f).

Haskell has one ``PeerSharingAPI`` per node kernel (``newPeerSharingAPI`` in
``initNodeKernel``, ouroboros-consensus 88ae3dbc,
vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/NodeKernel.hs:229-570)
and every connection's server uses it (``mkHandlers``, the same tree's
Ouroboros/Consensus/Network/NodeToNode.hs:272-411), so a connection the remote
opened and one the node opened share the same peers. Before M7.7.5f vibe's
inbound connections answered ``[]`` and its outbound ones every connected
peer.

``CMO`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Monitor.hs,
``GRP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/RootPeers.hs,
``XRP`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/ExtraRootPeers.hs,
``LRP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/LocalRootPeers.hs,
``GAP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/ActivePeers.hs.

The harness: the node's :func:`~vibe.cardano.node.run.new_node_peer_selection`,
an inbound connection to :func:`~vibe.cardano.node.inbound_server.run_n2n_server`
and an outbound :class:`~vibe.cardano.node.static_peers.StaticPeerConnector`
connection (the node's connector since M7.7.12c; ``PeerManager`` before) to
a remote speaking the wire protocol; each side asks the node's peer-sharing
server over its mux. The connector runs on a loop thread of the test's
registry, as on the node's receive thread, and forks its ``Connection``
threads there.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import random
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import pytest

from vibe.cardano.network import node_to_node as n2n
from vibe.cardano.network.handshake import api as hs_api
from vibe.cardano.network.handshake import server as hs_server
from vibe.cardano.network.handshake.client import run_n2n_handshake_client_on_bearer
from vibe.cardano.network.handshake.codec import PeerSharing
from vibe.cardano.network.handshake.node_to_node_versions import node_to_node_versions
from vibe.cardano.network.peersharing import (
    PEER_SHARING_PROTOCOL_ID,
    MsgSharePeers,
    PeerAddress,
    decode_message,
    encode_share_request,
)
from vibe.cardano.node import config as node_config
from vibe.cardano.node.inbound_server import run_n2n_server
from vibe.cardano.node.n2n_connection import REPROMOTE_ERROR_DELAY
from vibe.cardano.node.run import NodePeerSelection, new_node_peer_selection
from vibe.cardano.node.static_peers import StaticPeer, StaticPeerConnector, _topology_root_flags
from vibe.cardano.node.topology import PeerAdvertise
from vibe.core.multiplexer import Bearer, MiniProtocolChannel, Multiplexer
from vibe.core.resource_registry import ResourceRegistry, with_registry

from .static_peer_harness import ConnectorApps, LoopThread, Sleeps

pytestmark = pytest.mark.unit

MAGIC = 42
A = PeerAddress("192.0.2.1", 3001)
B = PeerAddress("192.0.2.2", 3001)
DO = PeerAdvertise.DO_ADVERTISE_PEER


async def _remote_handshake(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> Bearer:
    """The remote's side of the handshake, on the bearer before any mux, with
    ``PeerSharingEnabled``; the bearer to build the remote's mux on.
    """
    bearer = Bearer(reader, writer)
    versions = node_to_node_versions(MAGIC, lambda _v, a: a, peer_sharing=PeerSharing.ENABLED)
    run = await hs_server.run_handshake_server_on_bearer(
        bearer, lambda data: hs_server.run_n2n_handshake_server(data, versions)
    )
    assert isinstance(run.outcome, hs_api.HandshakeNegotiationResult), run.outcome
    return bearer


def _publish(ps: NodePeerSelection) -> None:
    """Run the governor until its queued completions are applied and published."""
    gov = ps.governor
    while not gov._completions.empty():
        gov.step()
    gov.step()


async def _ask(channel: MiniProtocolChannel) -> list[PeerAddress]:
    await channel.send(encode_share_request(10))
    reply = decode_message(await asyncio.wait_for(channel.recv(), 5))
    assert isinstance(reply, MsgSharePeers)
    return sorted(reply.peers)


@contextlib.asynccontextmanager
async def _inbound(ps: NodePeerSelection) -> AsyncIterator[tuple[MiniProtocolChannel, tuple]]:
    """Connect to the node's N2N listener; the channel asks its peer-sharing server."""
    shutdown = asyncio.Event()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = asyncio.create_task(
        run_n2n_server(
            "127.0.0.1",
            port,
            MAGIC,
            None,
            None,
            shutdown,
            peer_sharing=True,
            peer_sharing_api=ps.peer_sharing_api,
            inbound_peers=ps.inbound_peers,
        )
    )
    for _ in range(200):
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            break
        except OSError:
            await asyncio.sleep(0.02)
    else:
        raise AssertionError("listener did not come up")
    bearer = Bearer(reader, writer)
    versions = node_to_node_versions(MAGIC, lambda _v, a: a, peer_sharing=PeerSharing.ENABLED)
    run = await run_n2n_handshake_client_on_bearer(bearer, versions)
    assert run.outcome.version_data.peer_sharing is PeerSharing.ENABLED
    mux = Multiplexer(bearer, is_initiator=True)
    channels, _resp = n2n.register_node_to_node_protocols(
        mux, n2n.node_to_node_protocols(peer_sharing=True), outbound=True, duplex=True
    )
    mux_task = asyncio.create_task(mux.run())
    try:
        yield channels[PEER_SHARING_PROTOCOL_ID], writer.get_extra_info("sockname")
    finally:
        await mux.close()
        mux_task.cancel()
        await asyncio.gather(mux_task, return_exceptions=True)
        shutdown.set()
        await asyncio.wait_for(server, 5)


@contextlib.asynccontextmanager
async def _outbound(
    ps: NodePeerSelection, registry: ResourceRegistry
) -> AsyncIterator[MiniProtocolChannel]:
    """A connector connection to a remote; the channel is the remote's
    peer-sharing initiator, which asks the node's outbound connection.
    """
    channel_box: list[MiniProtocolChannel] = []
    ready = asyncio.Event()
    done = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        mux = Multiplexer(await _remote_handshake(reader, writer), is_initiator=False)
        init, _resp = n2n.register_node_to_node_protocols(
            mux, n2n.node_to_node_protocols(peer_sharing=True), outbound=False, duplex=True
        )
        task = asyncio.create_task(mux.run())
        try:
            channel_box.append(init[PEER_SHARING_PROTOCOL_ID])
            ready.set()
            await done.wait()
        finally:
            await mux.close()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    connector = StaticPeerConnector(
        [StaticPeer(node_config.PeerAddress(host="127.0.0.1", port=port))],
        network_magic=MAGIC,
        peer_sharing=True,
        governor=ps.governor,
        peer_sharing_api=ps.peer_sharing_api,
        apps=ConnectorApps(),
        registry=registry,
        rng=random.Random(0),
        sleep=Sleeps(0),
    )
    await connector.start()
    try:
        await asyncio.wait_for(ready.wait(), 5)
        yield channel_box[0]
    finally:
        await connector.stop()
        done.set()
        server.close()
        await server.wait_closed()


def _on_loop_thread(scenario: Any) -> None:
    """Run ``scenario(registry)`` on a loop thread of a fresh registry."""
    with with_registry() as reg:
        lt = LoopThread(reg)
        try:
            lt.call(scenario(reg), timeout=30)
        finally:
            lt.close()


def test_inbound_and_outbound_servers_share_the_node_wide_state() -> None:
    _on_loop_thread(_both_servers_share)


async def _both_servers_share(reg: ResourceRegistry) -> None:
    ps = new_node_peer_selection(
        node_config.NodeConfig(network_magic=MAGIC, peer_sharing=True, pool_keys=None)
    )
    gov = ps.governor
    gov.local_roots({A: DO, B: DO})
    gov.promote_cold_done(A, PeerSharing.ENABLED)
    _publish(ps)
    async with (
        _inbound(ps) as (inbound_channel, our_addr),
        _outbound(ps, reg) as outbound_channel,
    ):
        assert await _ask(inbound_channel) == [A]
        assert await _ask(outbound_channel) == [A]
        # The inbound connection is registered with the node's duplex peers.
        fresh = ps.inbound_peers.var.value.fresh_duplex_peers
        assert PeerAddress.from_socket(our_addr[0], our_addr[1]) in fresh
        # One governor change, seen by both servers.
        gov.promote_cold_done(B, PeerSharing.ENABLED)
        _publish(ps)
        assert await _ask(inbound_channel) == [A, B]
        assert await _ask(outbound_channel) == [A, B]
    # The closed inbound connection is unregistered.
    for _ in range(100):
        if not ps.inbound_peers.var.value.fresh_duplex_peers:
            break
        await asyncio.sleep(0.01)
    assert not ps.inbound_peers.var.value.fresh_duplex_peers


# ---------------------------------------------------------------------------
# The connector's events: roots from the topology, connections, failures
# ---------------------------------------------------------------------------

DONT = PeerAdvertise.DO_NOT_ADVERTISE_PEER


def _topology(local: list, public: list | None = None, bootstrap: list | None = None):
    from vibe.cardano.node.topology_json import either_decode

    obj: dict = {"localRoots": local, "publicRoots": public or [], "useLedgerAfterSlot": -1}
    if bootstrap is not None:
        obj["bootstrapPeers"] = bootstrap
    nt = either_decode(json.dumps(obj).encode())
    assert not isinstance(nt, str), nt
    return nt


def _ap(host: str, port: int) -> dict:
    return {"address": host, "port": port}


def _manager(
    nt, ps: NodePeerSelection, peers: list[tuple[str, int]], **kw: Any
) -> StaticPeerConnector:
    return StaticPeerConnector(
        [StaticPeer(node_config.PeerAddress(h, p)) for h, p in peers],
        network_magic=MAGIC,
        peer_sharing=True,
        governor=ps.governor,
        peer_sharing_api=ps.peer_sharing_api,
        topology=nt,
        **kw,
    )


@dataclass
class _Conn:
    """What the connector's success report reads of a connection."""

    peername: Any = None
    agreed_peer_sharing: Any = PeerSharing.ENABLED


def _info(ps: NodePeerSelection, addr: PeerAddress):
    return ps.governor.state.known_peers.all_peers.get(addr)


def test_roots_enter_the_known_peers_with_their_advertise_flag() -> None:
    """The roots enter with their flags: ``localRoots`` (CMO:197-271) for
    the local roots, ``jobReqPublicRootPeers`` (GRP:96-215) with
    ``toAdvertisePeersMap`` (XRP:184-188) for the public roots and bootstrap
    peers. An address that is both a local and a public root ends with the
    local flag. A domain root is known from its first connect, by the address
    it resolved to.
    """
    nt = _topology(
        [
            {"accessPoints": [_ap("192.0.2.1", 3001)], "advertise": False, "valency": 1},
            {
                "accessPoints": [_ap("relay.example", 3002), _ap("192.0.2.5", 3001)],
                "advertise": True,
                "valency": 2,
            },
        ],
        [{"accessPoints": [_ap("192.0.2.5", 3001), _ap("192.0.2.6", 3001)], "advertise": False}],
        [_ap("198.51.100.1", 3001), _ap("192.0.2.6", 3001)],
    )
    peers = [
        ("192.0.2.1", 3001),
        ("relay.example", 3002),
        ("192.0.2.5", 3001),
        ("192.0.2.6", 3001),
        ("198.51.100.1", 3001),
    ]
    ps = new_node_peer_selection(
        node_config.NodeConfig(network_magic=MAGIC, peer_sharing=True, pool_keys=None)
    )
    pm = _manager(nt, ps, peers)
    pm._report_initial_roots()
    _publish(ps)
    st = ps.governor.state
    assert _info(ps, PeerAddress("192.0.2.1", 3001)).known_peer_advertise is DONT
    assert _info(ps, PeerAddress("192.0.2.5", 3001)).known_peer_advertise is DO
    assert _info(ps, PeerAddress("192.0.2.6", 3001)).known_peer_advertise is DONT
    assert _info(ps, PeerAddress("198.51.100.1", 3001)).known_peer_advertise is DONT
    assert len(st.known_peers.all_peers) == 4  # the domain is not resolved yet
    assert st.unforgettable(PeerAddress("198.51.100.1", 3001))
    # The domain root connects: keyed by the resolved address, with its flag.
    relay = pm._peers["relay.example:3002"]
    resolved = PeerAddress("192.0.2.9", 3002)
    pm._report_connection_success(relay, _Conn(("192.0.2.9", 3002), PeerSharing.DISABLED))
    _publish(ps)
    assert relay.share_addr == resolved
    assert resolved in ps.governor.state.local_root_peers
    assert ps.governor.public_state().available_to_share == {resolved}
    # It drops: a failure, so it leaves the share set; a failed redial too.
    pm._report_connection_failure(relay, was_connected=True)
    _publish(ps)
    assert ps.governor.public_state().available_to_share == frozenset()
    assert _info(ps, resolved).known_peer_fail_count == 1
    pm._report_connection_failure(relay, was_connected=False)
    _publish(ps)
    assert _info(ps, resolved).known_peer_fail_count == 2


def test_the_peer_loop_reports_failed_dials_and_dropped_connections() -> None:
    """``_peer_loop``: a dial that fails is a cold-to-warm failure, a
    connection the remote closes an asynchronous demotion; both raise the
    fail count. Shutdown reports nothing.
    """
    _on_loop_thread(_failed_dials_and_drops)


async def _failed_dials_and_drops(reg: ResourceRegistry) -> None:

    async def handshake_then_close(reader, writer) -> None:
        mux = Multiplexer(await _remote_handshake(reader, writer), is_initiator=False)
        n2n.register_node_to_node_protocols(
            mux, n2n.node_to_node_protocols(peer_sharing=True), outbound=False, duplex=True
        )
        task = asyncio.create_task(mux.run())
        try:
            await asyncio.sleep(0.2)
        finally:
            await mux.close()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    server = await asyncio.start_server(handshake_then_close, "127.0.0.1", 0)
    up = server.sockets[0].getsockname()[1]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        down = sock.getsockname()[1]  # closed: nothing listens
    nt = _topology(
        [
            {
                "accessPoints": [_ap("127.0.0.1", up), _ap("127.0.0.1", down)],
                "advertise": True,
                "valency": 2,
            }
        ]
    )
    ps = new_node_peer_selection(
        node_config.NodeConfig(network_magic=MAGIC, peer_sharing=True, pool_keys=None)
    )
    pm = _manager(
        nt,
        ps,
        [("127.0.0.1", up), ("127.0.0.1", down)],
        apps=ConnectorApps(),
        registry=reg,
        rng=random.Random(0),
        sleep=Sleeps(3),
    )
    a_up, a_down = PeerAddress("127.0.0.1", up), PeerAddress("127.0.0.1", down)
    # The demotion carries the ended connection's re-promote delay (the
    # ``connections`` monitor's, Monitor.hs:114-190): the remote closed the
    # bearer, so the apps raised, and an app that raised is repromoteErrorDelay.
    demotions: list[tuple[PeerAddress, float | None]] = []
    real_demoted = ps.governor.demoted_to_cold

    def record(peer: PeerAddress, delay: float | None) -> None:
        demotions.append((peer, delay))
        real_demoted(peer, delay)

    ps.governor.demoted_to_cold = record  # type: ignore[method-assign]
    await pm.start()
    try:
        async with asyncio.timeout(10):
            while True:
                _publish(ps)
                up_info, down_info = _info(ps, a_up), _info(ps, a_down)
                if (
                    up_info is not None
                    and down_info is not None
                    and up_info.known_peer_fail_count >= 1
                    and down_info.known_peer_fail_count >= 1
                ):
                    break
                await asyncio.sleep(0.05)
    finally:
        await pm.stop()
        server.close()
        await server.wait_closed()
    assert _info(ps, a_up).known_successful_connection  # it connected, then dropped
    assert not _info(ps, a_down).known_successful_connection
    counts = (_info(ps, a_up).known_peer_fail_count, _info(ps, a_down).known_peer_fail_count)
    _publish(ps)
    assert (
        _info(ps, a_up).known_peer_fail_count,
        _info(ps, a_down).known_peer_fail_count,
    ) == counts
    assert demotions and {d for _p, d in demotions} == {REPROMOTE_ERROR_DELAY}
    assert {p for p, _d in demotions} == {a_up}


def _selection() -> NodePeerSelection:
    return new_node_peer_selection(
        node_config.NodeConfig(network_magic=MAGIC, peer_sharing=True, pool_keys=None)
    )


def test_a_local_root_that_is_a_public_root_keeps_its_flag_after_a_domain_connects() -> None:
    """A local root also listed as a public root is never a public root
    (``jobReqPublicRootPeers``' ``newPeers``, GRP:96-215; ``localRoots``,
    CMO:197-390). The first connect of a domain root reports the roots again;
    the local root keeps ``advertise: false`` and is not shared.
    """
    nt = _topology(
        [{"accessPoints": [_ap("192.0.2.1", 3001)], "advertise": False, "valency": 1}],
        [
            {
                "accessPoints": [_ap("192.0.2.1", 3001), _ap("relay.example", 3002)],
                "advertise": True,
            }
        ],
    )
    ps = _selection()
    pm = _manager(nt, ps, [("192.0.2.1", 3001), ("relay.example", 3002)])
    pm._report_initial_roots()
    x = PeerAddress("192.0.2.1", 3001)
    pm._report_connection_success(pm._peers["192.0.2.1:3001"], _Conn())
    _publish(ps)
    assert _info(ps, x).known_peer_advertise is DONT
    assert ps.governor.public_state().available_to_share == frozenset()
    relay = pm._peers["relay.example:3002"]
    pm._report_connection_success(relay, _Conn(("192.0.2.9", 3002)))
    _publish(ps)
    assert _info(ps, x).known_peer_advertise is DONT
    assert ps.governor.public_state().available_to_share == {PeerAddress("192.0.2.9", 3002)}


def test_a_local_root_that_is_a_bootstrap_peer_stays_shared_after_a_domain_connects() -> None:
    """The mirror case: a local root with ``advertise: true`` that is also a
    bootstrap peer keeps ``DoAdvertisePeer`` when a bootstrap domain's first
    connect reports the roots again.
    """
    nt = _topology(
        [{"accessPoints": [_ap("192.0.2.1", 3001)], "advertise": True, "valency": 1}],
        None,
        [_ap("192.0.2.1", 3001), _ap("bootstrap.example", 3001)],
    )
    ps = _selection()
    pm = _manager(nt, ps, [("192.0.2.1", 3001), ("bootstrap.example", 3001)])
    pm._report_initial_roots()
    x = PeerAddress("192.0.2.1", 3001)
    pm._report_connection_success(pm._peers["192.0.2.1:3001"], _Conn())
    _publish(ps)
    assert ps.governor.public_state().available_to_share == {x}
    boot = pm._peers["bootstrap.example:3001"]
    pm._report_connection_success(boot, _Conn(("198.51.100.4", 3001)))
    _publish(ps)
    assert _info(ps, x).known_peer_advertise is DO
    assert ps.governor.public_state().available_to_share == {x}


def test_local_root_flags_follow_from_groups() -> None:
    """``LocalRootPeers.fromGroups`` (LRP:159-180): a peer
    listed by two groups belongs to the first, and a group whose hot valency
    comes out 0 is dropped, so its peers are no local roots.
    """
    nt = _topology(
        [
            {"accessPoints": [_ap("192.0.2.1", 3001)], "advertise": False, "hotValency": 1},
            {
                "accessPoints": [_ap("192.0.2.1", 3001), _ap("192.0.2.2", 3001)],
                "advertise": True,
                "hotValency": 1,
            },
            {"accessPoints": [_ap("192.0.2.3", 3001)], "advertise": True, "hotValency": 0},
            {"accessPoints": [_ap("192.0.2.1", 3001)], "advertise": True, "hotValency": 1},
        ],
        [{"accessPoints": [_ap("192.0.2.3", 3001)], "advertise": False}],
    )
    flags = _topology_root_flags(nt)
    assert flags["192.0.2.1:3001"].local is DONT
    assert flags["192.0.2.2:3001"].local is DO
    assert flags["192.0.2.3:3001"].local is None
    assert flags["192.0.2.3:3001"].public is DONT


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_a_dropped_peer_is_shared_again_120s_after_it_reconnects() -> None:
    """The connector's connect is also the warm-to-hot completion
    (``jobPromoteWarmPeer``, GAP:427-599): it schedules the fail-count clear 120 s on, the
    only way back to fail count 0, so a peer that dropped once is shared
    again 120 s after it reconnects.
    """
    from vibe.cardano.network.peer_selection.state import known_peers as kp

    nt = _topology([{"accessPoints": [_ap("192.0.2.1", 3001)], "advertise": True, "valency": 1}])
    ps = _selection()
    clock = _Clock()
    ps.governor._clock = clock
    pm = _manager(nt, ps, [("192.0.2.1", 3001)])
    pm._report_initial_roots()
    x = PeerAddress("192.0.2.1", 3001)
    peer = pm._peers["192.0.2.1:3001"]
    pm._report_connection_success(peer, _Conn())
    _publish(ps)
    assert ps.governor.public_state().available_to_share == {x}
    assert kp.min_clear_fail_count_time(ps.governor.state.known_peers) == clock.t + 120
    clock.t += 10
    pm._report_connection_failure(peer, was_connected=True)
    _publish(ps)
    assert ps.governor.public_state().available_to_share == frozenset()
    assert _info(ps, x).known_peer_fail_count == 1
    clock.t += 10
    t_up = clock.t
    pm._report_connection_success(peer, _Conn())
    _publish(ps)
    assert ps.governor.public_state().available_to_share == frozenset()
    assert kp.min_clear_fail_count_time(ps.governor.state.known_peers) == t_up + 120
    clock.t = t_up + 120
    ps.governor.step()
    ps.governor.step()
    assert _info(ps, x).known_peer_fail_count == 0
    assert ps.governor.public_state().available_to_share == {x}


def test_the_receive_thread_gives_the_connector_the_node_wide_state(monkeypatch) -> None:
    """``_run_receive_thread`` hands the node's governor, its one
    ``PeerSharingAPI`` and the topology to the static-peer connector, the
    same objects ``run_n2n_server`` gets (``NodePeerSelection``).
    """
    import threading
    from types import SimpleNamespace

    from vibe.cardano.node import run as node_run
    from vibe.cardano.node import static_peers as sp

    seen: dict[str, Any] = {}

    class _Connector:
        def __init__(self, peers: Any, **kw: Any) -> None:
            seen.update(kw)

        async def start(self) -> None:
            pass

        async def stop(self) -> None:
            pass

    monkeypatch.setattr(sp, "StaticPeerConnector", _Connector)
    nt = _topology([{"accessPoints": [_ap("192.0.2.1", 3001)], "advertise": True, "valency": 1}])
    cfg = node_config.NodeConfig(
        network_magic=MAGIC, peer_sharing=True, pool_keys=None, topology=nt
    )
    ps = new_node_peer_selection(cfg)
    stop = threading.Event()
    stop.set()
    node_run._run_receive_thread(
        cfg, None, None, None, stop, SimpleNamespace(registry=None), None, ps
    )
    assert seen["governor"] is ps.governor
    assert seen["peer_sharing_api"] is ps.peer_sharing_api
    assert seen["topology"] is nt
