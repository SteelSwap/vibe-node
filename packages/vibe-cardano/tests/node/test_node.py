"""Tests for vibe.cardano.node -- node main loop orchestration.

Tests cover:
- NodeConfig construction
- PoolKeys dataclass (decoded credentials, no cold signing key)
- SlotClock timing (with short slot_length for fast tests)
- StaticPeerConnector's peer list and the static peers of a config
- N2N and N2C miniprotocol bundle registration
- Forge loop structure (mock leadership check)
- run_node entering the run shell
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from vibe.cardano.consensus.slot_arithmetic import SlotConfig
from vibe.cardano.network.node_to_node import node_to_node_protocols
from vibe.cardano.node.config import NodeConfig, PeerAddress, PoolKeys
from vibe.cardano.node.inbound_server import (
    N2C_PROTOCOL_IDS,
)
from vibe.cardano.node.inbound_server import (
    setup_n2c_mux as _setup_n2c_mux,
)
from vibe.cardano.node.run import SlotClock
from vibe.cardano.node.static_peers import StaticPeer, StaticPeerConnector, static_peers
from vibe.core.multiplexer import Bearer

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def fast_slot_config() -> SlotConfig:
    """SlotConfig with 10ms slots for fast testing."""
    return SlotConfig(
        system_start=datetime.now(UTC),
        slot_length=0.01,
        epoch_length=100,
    )


def _make_pool_keys() -> PoolKeys:
    """Real decoded credentials: a KES key and an opcert signed by a test cold key.

    Only the test signs a certificate; the node never does.
    """
    import os

    from vibe.cardano.crypto.dsign import (
        SignKeyDSIGN,
        ed25519_derive_vk,
        ed25519_sign,
        gen_key_dsign,
    )
    from vibe.cardano.crypto.kes import CARDANO_KES_DEPTH, kes_derive_vk, kes_keygen
    from vibe.cardano.protocol.praos.header import OCert, ocert_signable

    cold_sk = gen_key_dsign(os.urandom(32))
    kes_sk = kes_keygen(CARDANO_KES_DEPTH)
    kes_vk = kes_derive_vk(kes_sk)
    cold_sig = ed25519_sign(SignKeyDSIGN(cold_sk), ocert_signable(kes_vk, 0, 0))
    return PoolKeys(
        cold_vk=ed25519_derive_vk(cold_sk),
        kes_sk=kes_sk,
        ocert=OCert(vk_hot=kes_vk, n=0, kes_period=0, sigma=cold_sig),
        vrf_sk=b"\x05" * 64,
        vrf_vk=b"\x05" * 32,
    )


@pytest.fixture
def sample_pool_keys() -> PoolKeys:
    """PoolKeys for testing."""
    return _make_pool_keys()


@pytest.fixture
def sample_config(sample_pool_keys: PoolKeys) -> NodeConfig:
    """A NodeConfig for testing."""
    return NodeConfig(
        network_magic=2,  # preview
        slot_length=0.01,
        epoch_length=100,
        security_param=10,
        active_slot_coeff=0.05,
        system_start=datetime.now(UTC),
        host="127.0.0.1",
        port=13001,
        socket_path="/tmp/test-node.sock",
        pool_keys=sample_pool_keys,
        peers=[
            PeerAddress(host="127.0.0.1", port=3001),
            PeerAddress(host="127.0.0.1", port=3002),
        ],
    )


@pytest.fixture
def relay_config() -> NodeConfig:
    """A relay-only NodeConfig (no pool keys)."""
    return NodeConfig(
        network_magic=2,
        host="127.0.0.1",
        port=13002,
        pool_keys=None,
    )


# ---------------------------------------------------------------------------
# NodeConfig tests
# ---------------------------------------------------------------------------


class TestNodeConfig:
    """Tests for NodeConfig and PoolKeys data structures."""

    def test_pool_keys_construction(self, sample_pool_keys: PoolKeys) -> None:
        """PoolKeys holds decoded credentials and no cold signing key."""
        assert len(sample_pool_keys.cold_vk) == 32
        assert len(sample_pool_keys.vrf_sk) == 64
        assert not hasattr(sample_pool_keys, "cold_sk")

    def test_config_is_block_producer(self, sample_config: NodeConfig) -> None:
        """Node with pool_keys is a block producer."""
        assert sample_config.is_block_producer is True

    def test_config_is_relay(self, relay_config: NodeConfig) -> None:
        """Node without pool_keys is a relay."""
        assert relay_config.is_block_producer is False

    def test_peer_address_str(self) -> None:
        """PeerAddress.__str__ returns host:port."""
        addr = PeerAddress(host="10.0.0.1", port=3001)
        assert str(addr) == "10.0.0.1:3001"


# ---------------------------------------------------------------------------
# SlotClock tests
# ---------------------------------------------------------------------------


class TestSlotClock:
    """Tests for the SlotClock timing mechanism."""

    def test_current_slot(self, fast_slot_config: SlotConfig) -> None:
        """current_slot returns slot 0 immediately after system_start."""
        clock = SlotClock(fast_slot_config)
        slot = clock.current_slot()
        # With 10ms slots and system_start=now, we should be at slot 0 or 1.
        assert slot >= 0

    @pytest.mark.asyncio
    async def test_wait_for_next_slot(self, fast_slot_config: SlotConfig) -> None:
        """wait_for_next_slot returns the next slot after a short wait."""
        clock = SlotClock(fast_slot_config)
        before = clock.current_slot()
        slot = await clock.wait_for_next_slot()
        assert slot >= before + 1

    @pytest.mark.asyncio
    async def test_wait_for_slot_past(self, fast_slot_config: SlotConfig) -> None:
        """wait_for_slot returns immediately for a past slot."""
        clock = SlotClock(fast_slot_config)
        result = await clock.wait_for_slot(0)
        assert result == 0

    @pytest.mark.asyncio
    async def test_wait_for_slot_fires_at_boundary(self, fast_slot_config: SlotConfig) -> None:
        """wait_for_slot with a near-future slot completes quickly."""
        clock = SlotClock(fast_slot_config)
        current = clock.current_slot()
        target = current + 2

        import time

        start = time.monotonic()
        result = await clock.wait_for_slot(target)
        elapsed = time.monotonic() - start

        assert result == target
        # With 10ms slots, waiting 2 slots should take ~20ms.
        # Allow generous tolerance for CI.
        assert elapsed < 0.5

    def test_stop(self, fast_slot_config: SlotConfig) -> None:
        """stop() sets the stopped flag."""
        clock = SlotClock(fast_slot_config)
        assert clock._stopped is False
        clock.stop()
        assert clock._stopped is True

    def test_slot_config_property(self, fast_slot_config: SlotConfig) -> None:
        """slot_config property exposes the underlying config."""
        clock = SlotClock(fast_slot_config)
        assert clock.slot_config is fast_slot_config


# ---------------------------------------------------------------------------
# StaticPeerConnector tests
# ---------------------------------------------------------------------------


def _connector(config: NodeConfig, peers: list[StaticPeer] | None = None) -> StaticPeerConnector:
    return StaticPeerConnector(
        peers if peers is not None else static_peers(config),
        network_magic=config.network_magic,
        peer_sharing=config.peer_sharing,
    )


class TestStaticPeerConnector:
    """The static-peer connector's peer list (the connections: test_resilience.py and
    test_outbound_n2n_connection.py).
    """

    def test_add_peer(self, relay_config: NodeConfig) -> None:
        """add_peer registers a peer."""
        connector = _connector(relay_config, [])
        connector.add_peer(PeerAddress(host="192.0.2.1", port=3001))
        assert "192.0.2.1:3001" in connector.peer_ids

    def test_add_peer_deduplicate(self, relay_config: NodeConfig) -> None:
        """Adding the same peer twice doesn't create duplicates."""
        addr = PeerAddress(host="192.0.2.1", port=3001)
        connector = _connector(relay_config, [StaticPeer(addr), StaticPeer(addr)])
        connector.add_peer(addr)
        assert connector.peer_ids == ["192.0.2.1:3001"]

    def test_initial_connected_count(self, relay_config: NodeConfig) -> None:
        """No peers are connected initially."""
        connector = _connector(
            relay_config, [StaticPeer(PeerAddress(host="192.0.2.1", port=3001))]
        )
        assert connector.connected_count == 0

    @pytest.mark.asyncio
    async def test_stop_without_start(self, relay_config: NodeConfig) -> None:
        """stop() is safe to call even if start() was never called."""
        connector = _connector(
            relay_config, [StaticPeer(PeerAddress(host="192.0.2.1", port=3001))]
        )
        await connector.stop()  # Should not raise.

    def test_static_peers_are_the_config_peers_with_isPeerTrustable(self) -> None:
        """Every ``config.peers`` address once, in order; trustable only for a local root of
        an ``IsTrustable`` group (``isPeerTrustable``, cardano-diffusion
        ``Cardano/Network/PeerSelection/State/LocalRootPeers.hs:46-54``): the first group
        listing a peer decides, and a group whose valency comes to 0 is dropped
        (``fromGroups``, ``Ouroboros/Network/PeerSelection/State/LocalRootPeers.hs:159-180``).
        Public roots and bootstrap peers are never trustable.
        """
        import json

        from vibe.cardano.node.__main__ import topology_peers
        from vibe.cardano.node.topology_json import either_decode

        ap = lambda host: {"address": host, "port": 3001}  # noqa: E731
        topology = either_decode(
            json.dumps(
                {
                    "localRoots": [
                        {
                            "accessPoints": [ap("192.0.2.1"), ap("192.0.2.2")],
                            "advertise": False,
                            "trustable": True,
                            "valency": 2,
                        },
                        {
                            "accessPoints": [ap("192.0.2.2"), ap("192.0.2.3")],
                            "advertise": False,
                            "trustable": False,
                            "valency": 2,
                        },
                        {
                            "accessPoints": [ap("192.0.2.4")],
                            "advertise": False,
                            "trustable": True,
                            "valency": 0,
                        },
                    ],
                    "publicRoots": [{"accessPoints": [ap("192.0.2.5")], "advertise": False}],
                    "bootstrapPeers": [ap("192.0.2.6")],
                    "useLedgerAfterSlot": -1,
                }
            ).encode()
        )
        assert not isinstance(topology, str), topology
        config = NodeConfig(network_magic=42, peers=topology_peers(topology), topology=topology)
        got = {str(p.address): p.trustable for p in static_peers(config)}
        assert list(got) == [f"192.0.2.{i}:3001" for i in range(1, 7)]
        assert got == {
            "192.0.2.1:3001": True,
            "192.0.2.2:3001": True,
            "192.0.2.3:3001": False,
            "192.0.2.4:3001": False,
            "192.0.2.5:3001": False,
            "192.0.2.6:3001": False,
        }
        # no topology (a peers list from the command line): nothing is trustable
        bare = NodeConfig(network_magic=42, peers=config.peers + config.peers)
        assert [p.trustable for p in static_peers(bare)] == [False] * 6


# ---------------------------------------------------------------------------
# Miniprotocol bundle tests
# ---------------------------------------------------------------------------


class TestMiniprotocolBundles:
    """Tests for N2N and N2C miniprotocol registration."""

    def test_n2c_protocol_ids(self) -> None:
        """The N2C mux runs local chain-sync, tx-submission, state-query and tx-monitor.

        ``nodeToClientProtocols`` (cardano-diffusion/lib/Cardano/Network/NodeToClient.hs:121-189);
        the handshake runs on the bearer before the mux (ConnectionHandler.hs:429-474).
        """
        assert N2C_PROTOCOL_IDS == [5, 6, 7, 9]

    def test_n2c_mux_setup(self) -> None:
        """_setup_n2c_mux registers all N2C protocols on the multiplexer."""
        reader = MagicMock()
        writer = MagicMock()
        bearer = Bearer(reader, writer)
        mux, channels = _setup_n2c_mux(bearer)

        for proto_id in N2C_PROTOCOL_IDS:
            assert (proto_id, False) in mux._channels
            assert channels[proto_id] is mux._channels[(proto_id, False)]
        assert (0, False) not in mux._channels

        # N2C is always responder-side.
        assert mux.is_initiator is False

    def test_n2n_and_n2c_no_overlap(self) -> None:
        """N2N and N2C mini-protocol numbers do not overlap (NodeToClient.hs:142-145).

        Neither mux carries the handshake (0): it runs on the bearer before the mux
        (ConnectionHandler.hs:429-474), and ``nodeToNodeProtocols`` lists only the
        established mini-protocols.
        """
        n2n = {p.num for p in node_to_node_protocols(peer_sharing=True, peras_support=True)}
        shared = n2n & set(N2C_PROTOCOL_IDS)
        assert shared == set(), f"Unexpected shared protocols: {shared}"


# ---------------------------------------------------------------------------
# Forge loop tests
# ---------------------------------------------------------------------------


class TestForgeLoop:
    """Tests for the forge loop structure."""

    def test_forge_loop_skips_relay(self) -> None:
        """Forge loop returns immediately if no pool keys."""
        import threading

        from vibe.cardano.node.forge_loop import forge_loop

        config = NodeConfig(network_magic=2, pool_keys=None)
        slot_config = SlotConfig(
            system_start=datetime.now(UTC),
            slot_length=0.01,
            epoch_length=100,
        )
        shutdown = threading.Event()
        block_received = threading.Event()

        # Should return immediately (no pool keys).
        forge_loop(config, slot_config, shutdown, block_received, chain_db=None)

    def test_forge_loop_respects_shutdown(self) -> None:
        """Forge loop exits when shutdown_event is set."""
        import threading

        from vibe.cardano.node.forge_loop import forge_loop

        from .forge_harness import FakeChainDb, loop_config

        config = loop_config(_make_pool_keys())
        slot_config = SlotConfig(
            system_start=config.system_start,
            slot_length=config.slot_length,
            epoch_length=config.epoch_length,
        )
        shutdown = threading.Event()
        # Set shutdown immediately — forge loop should exit promptly.
        shutdown.set()
        forge_loop(
            config, slot_config, shutdown, threading.Event(), chain_db=FakeChainDb(lambda: 100)
        )
        # If we get here, the forge loop exited cleanly.

    def test_forge_loop_refuses_without_protocol_info(self) -> None:
        """No ``pInfoConfig``: no ledger view, no nonce; the loop refuses to start."""
        import threading

        from vibe.cardano.node.forge_loop import forge_loop

        config = NodeConfig(network_magic=2, pool_keys=_make_pool_keys())
        slot_config = SlotConfig(
            system_start=datetime.now(UTC), slot_length=0.01, epoch_length=100
        )
        with pytest.raises(ValueError, match="protocol_info"):
            forge_loop(config, slot_config, threading.Event(), threading.Event(), chain_db=None)


# ---------------------------------------------------------------------------
# Run shell
# ---------------------------------------------------------------------------


class TestRunNode:
    """``run_node`` is the shell around ``_open_node`` (the shell itself runs
    in a subprocess in ``test_run_shell.py``).
    """

    def test_run_node_enters_the_shell(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        import threading

        from vibe.cardano.node import run
        from vibe.cardano.serialization import legacy_cbor

        calls: list[tuple] = []

        def fake_shell(db_path, magic, open_node):
            # run_node sized the thread stacks before the shell starts any thread.
            calls.append((db_path, magic, threading.stack_size()))
            assert callable(open_node)
            raise SystemExit(0)

        monkeypatch.setattr(run, "run_shell", fake_shell)
        config = NodeConfig(network_magic=2, db_path=tmp_path / "db")
        # run_node sets the process-wide thread stack size; restore it so later
        # tests in this worker see the default.
        previous = threading.stack_size()
        try:
            with pytest.raises(SystemExit):
                run.run_node(config)
        finally:
            threading.stack_size(previous)
        assert calls == [(tmp_path / "db", 2, legacy_cbor.NODE_THREAD_STACK_SIZE)]
