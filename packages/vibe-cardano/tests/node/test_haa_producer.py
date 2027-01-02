"""The kernel's outbound-connections state, kept by the governor as the node wires it (M7.7.17b).

Haskell (the 11.2.4 pins):

* ``CGT`` = ouroboros-network f4bf3dd0, cardano-diffusion
  ``Cardano/Network/PeerSelection/Governor/Types.hs``: ``updateWithState``
  (:150-159) runs ``readAssociationMode`` (:179-203) and
  ``outboundConnectionsState`` (:59-118) after every governor decision
  (``Governor.hs:618-631``);
* ``CMO`` = cardano-diffusion ``Cardano/Network/PeerSelection/Governor/Monitor.hs``:
  ``monitorBootstrapPeersFlag`` (:392-458), skipped in GenesisMode (:427);
* ``NK`` = ouroboros-consensus 88ae3dbc, ``Ouroboros/Consensus/NodeKernel.hs``:
  the variable starts ``UntrustedState`` (:275);
* ``NODE`` = the same tree's ``Ouroboros/Consensus/Node.hs``: the node's
  ``updateOutboundConnectionsState`` writes only on change (:621-625).

Each test builds the node's :func:`~vibe.cardano.node.run.new_node_peer_selection`
from a topology, feeds its governor through a
:class:`~vibe.cardano.node.static_peers.StaticPeerConnector` over the same
topology (the roots, a handshake per connected peer, a connection going warm),
runs the governor until its queue is empty and reads the variable. One test
per row of ``outboundConnectionsState``; the big-ledger set is empty until
M7.7.18.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.peer_selection.governor.outbound_state import OutboundConnectionsState
from vibe.cardano.network.peersharing import PeerAddress
from vibe.cardano.node import config as node_config
from vibe.cardano.node.configuration import ConsensusMode
from vibe.cardano.node.n2n_connection import PeerStatus
from vibe.cardano.node.run import NodePeerSelection, new_node_peer_selection
from vibe.cardano.node.static_peers import StaticPeerConnector, static_peers
from vibe.cardano.node.topology import DontUseBootstrapPeers, UseBootstrapPeers
from vibe.cardano.node.topology_json import either_decode

pytestmark = pytest.mark.unit

TRUSTED = OutboundConnectionsState.TRUSTED_STATE_WITH_EXTERNAL_PEERS
UNTRUSTED = OutboundConnectionsState.UNTRUSTED_STATE
PRAOS = ConsensusMode.PRAOS_MODE
GENESIS = ConsensusMode.GENESIS_MODE
MAGIC = 42
REPO = Path(__file__).resolve().parents[4]
PREVIEW_TOPOLOGY = REPO / "infra/preview-deploy/haskell-preview/config/topology.book.json"

T1 = ("192.0.2.1", 3001)  # a trustable local root
T2 = ("192.0.2.2", 3001)  # a trustable local root
U1 = ("192.0.2.3", 3001)  # a local root that is not trustable
P1 = ("198.51.100.1", 3001)  # a public root
BS = ("198.51.100.9", 3001)  # a bootstrap peer


def _ap(hp: tuple[str, int]) -> dict:
    return {"address": hp[0], "port": hp[1]}


def _group(peers: list[tuple[str, int]], *, trustable: bool) -> dict:
    return {
        "accessPoints": [_ap(p) for p in peers],
        "advertise": False,
        "trustable": trustable,
        "valency": max(1, len(peers)),
    }


def _topology(
    local: list[dict],
    public: list[tuple[str, int]] | None = None,
    bootstrap: list[tuple[str, int]] | None = None,
    use_ledger_after_slot: int = -1,
):
    obj: dict = {
        "localRoots": local,
        "publicRoots": [{"accessPoints": [_ap(p) for p in public or []], "advertise": False}],
        "useLedgerAfterSlot": use_ledger_after_slot,
    }
    if bootstrap is not None:
        obj["bootstrapPeers"] = [_ap(p) for p in bootstrap]
    nt = either_decode(json.dumps(obj).encode())
    assert not isinstance(nt, str), nt
    return nt


@dataclass
class _Conn:
    """What the connector's success report reads of a connection."""

    peername: Any = None
    agreed_peer_sharing: Any = PeerSharing.DISABLED


class _Node:
    """The node's peer selection and connector over one topology."""

    def __init__(
        self, nt: Any, *, peer_sharing: bool = False, consensus_mode: ConsensusMode = PRAOS
    ) -> None:
        from vibe.cardano.node.__main__ import topology_peers

        cfg = node_config.NodeConfig(
            network_magic=MAGIC,
            peer_sharing=peer_sharing,
            topology=nt,
            peers=topology_peers(nt),
            consensus_mode=consensus_mode,
        )
        self.ps: NodePeerSelection = new_node_peer_selection(cfg)
        self.connector = StaticPeerConnector(
            static_peers(cfg),
            network_magic=MAGIC,
            peer_sharing=peer_sharing,
            governor=self.ps.governor,
            topology=nt,
        )
        self.connector._report_initial_roots()

    def up(self, hp: tuple[str, int], peername: Any = None) -> None:
        """The peer's handshake succeeded: cold to warm to hot."""
        state = self.connector._peers[f"{hp[0]}:{hp[1]}"]
        self.connector._report_connection_success(state, _Conn(peername))

    def warm(self, hp: tuple[str, int]) -> None:
        """The peer's connection went warm (its hot protocols returned)."""
        state = self.connector._peers[f"{hp[0]}:{hp[1]}"]
        self.connector._report_peer_status(state, PeerStatus.HOT, PeerStatus.WARM)

    def hot_again(self, hp: tuple[str, int]) -> None:
        state = self.connector._peers[f"{hp[0]}:{hp[1]}"]
        self.connector._report_peer_status(state, PeerStatus.WARM, PeerStatus.HOT)

    def settle(self) -> OutboundConnectionsState:
        gov = self.ps.governor
        gov.step()  # at least one decision
        while not gov._completions.empty():
            gov.step()
        return self.ps.outbound_connections_state.value


def _pa(hp: tuple[str, int]) -> PeerAddress:
    return PeerAddress.from_socket(*hp)


# ---------------------------------------------------------------------------
# the variable itself
# ---------------------------------------------------------------------------


def test_the_variable_starts_untrusted() -> None:
    """NK:275: ``newTVarIO UntrustedState``, before any decision."""
    node = _Node(_topology([_group([T1], trustable=True)]))
    assert node.ps.outbound_connections_state.value is UNTRUSTED


def test_the_variable_is_written_only_when_the_state_changes() -> None:
    """NODE:621-625: ``when (newOcs /= oldOcs) $ writeTVar varOcs newOcs``."""
    node = _Node(_topology([_group([T1], trustable=True)]))
    var = node.ps.outbound_connections_state
    assert node.settle() is TRUSTED
    version = var._read()[1]
    for _ in range(5):
        node.ps.governor.step()
    node.up(T1)
    assert node.settle() is TRUSTED
    assert var._read()[1] == version


def _cfg(nt: Any, consensus_mode: ConsensusMode) -> node_config.NodeConfig:
    from vibe.cardano.node.__main__ import topology_peers

    return node_config.NodeConfig(
        network_magic=MAGIC,
        peer_sharing=False,
        topology=nt,
        peers=topology_peers(nt),
        consensus_mode=consensus_mode,
    )


def test_the_governor_writes_the_state_as_it_starts_before_any_event() -> None:
    """GOV:618-631: Haskell's governor has decisions ready as it starts, so
    ``updateWithState`` runs at once over no established peer. A GenesisMode
    LocalRootsOnly node queues no first decision (CMO:427) and its connector
    has not reported yet, yet the running governor writes the empty-set verdict
    (trusted, CGT:85-92) before its first wait.
    """
    import threading
    import time

    ps = new_node_peer_selection(_cfg(_topology([_group([T1], trustable=True)]), GENESIS))
    assert ps.governor._completions.empty()
    assert ps.outbound_connections_state.value is UNTRUSTED
    shutdown = threading.Event()
    t = threading.Thread(target=ps.governor.run, args=(shutdown,), kwargs={"poll": 0.05})
    t.start()
    try:
        deadline = time.monotonic() + 5
        while ps.outbound_connections_state.value is UNTRUSTED and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ps.outbound_connections_state.value is TRUSTED
        assert ps.governor._completions.empty()
    finally:
        shutdown.set()
        t.join(10)
    assert not t.is_alive()


def test_a_variable_the_kernel_owns_is_the_one_written() -> None:
    """The node kernel (M7.3.19c) may own ``varOutboundConnectionsState`` (NK:275)
    and hand it in; the governor's hook writes that variable.
    """
    from vibe.core.stm import TVar

    var = TVar(UNTRUSTED)
    ps = new_node_peer_selection(
        _cfg(_topology([_group([T1], trustable=True)]), PRAOS),
        var_outbound_connections_state=var,
    )
    assert ps.outbound_connections_state is var
    ps.governor.step()
    assert var.value is TRUSTED


# ---------------------------------------------------------------------------
# (LocalRootsOnly, _, _): established ⊆ trustable local roots (CGT:85-92)
# ---------------------------------------------------------------------------


def test_local_roots_only_with_only_trustable_local_roots_established_is_trusted() -> None:
    node = _Node(_topology([_group([T1, T2], trustable=True), _group([U1], trustable=False)]))
    node.up(T1)
    node.up(T2)
    assert node.settle() is TRUSTED


def test_local_roots_only_with_a_non_trustable_local_root_established_is_untrusted() -> None:
    node = _Node(_topology([_group([T1, T2], trustable=True), _group([U1], trustable=False)]))
    node.up(T1)
    node.up(U1)
    assert node.settle() is UNTRUSTED


def test_local_roots_only_with_no_established_peers_is_trusted() -> None:
    """The empty set is a subset of the trustable local roots."""
    node = _Node(_topology([_group([T1], trustable=True), _group([U1], trustable=False)]))
    assert node.settle() is TRUSTED


def test_local_roots_only_trust_follows_the_connections() -> None:
    node = _Node(_topology([_group([T1], trustable=True), _group([U1], trustable=False)]))
    node.up(U1)
    assert node.settle() is UNTRUSTED
    node.connector._report_connection_failure(
        node.connector._peers["192.0.2.3:3001"], was_connected=True
    )
    assert node.settle() is TRUSTED


def test_a_peer_listed_in_two_groups_takes_the_first_groups_trustable_flag() -> None:
    """``LocalRootPeers.fromGroups`` keeps a peer in the first group that lists it."""
    node = _Node(_topology([_group([U1], trustable=False), _group([U1, T1], trustable=True)]))
    node.up(U1)
    assert node.settle() is UNTRUSTED
    st = node.ps.governor.state
    assert set(st.local_root_configs) == {_pa(U1), _pa(T1)}


def test_peer_sharing_makes_the_node_unrestricted() -> None:
    """CGT:195-203: ``LocalRootsOnly`` needs ``PeerSharingDisabled``; Unrestricted with no
    bootstrap peers in PraosMode is never trusted (CGT:107-108).
    """
    node = _Node(_topology([_group([T1], trustable=True)]), peer_sharing=True)
    node.up(T1)
    assert node.settle() is UNTRUSTED


# ---------------------------------------------------------------------------
# (Unrestricted, UseBootstrapPeers, _): established ⊆ bootstrap ∪ trustable, an active
# bootstrap peer (CGT:95-104)
# ---------------------------------------------------------------------------


def _bootstrap_topology():
    return _topology([_group([T1], trustable=True)], public=[P1], bootstrap=[BS])


def test_bootstrap_flag_is_the_topologys_in_praos_mode() -> None:
    """CMO:392-458: the governor's first decision adopts ``readUseBootstrapPeers``."""
    node = _Node(_bootstrap_topology())
    node.settle()
    assert isinstance(node.ps.governor.state.bootstrap_peers_flag, UseBootstrapPeers)


def test_only_a_hot_bootstrap_peer_is_trusted() -> None:
    node = _Node(_bootstrap_topology())
    node.up(BS)
    assert node.settle() is TRUSTED


def test_a_hot_bootstrap_peer_and_a_trustable_local_root_are_trusted() -> None:
    node = _Node(_bootstrap_topology())
    node.up(BS)
    node.up(T1)
    assert node.settle() is TRUSTED


def test_a_bootstrap_peer_established_but_only_warm_is_untrusted() -> None:
    node = _Node(_bootstrap_topology())
    node.up(BS)
    node.warm(BS)
    assert node.settle() is UNTRUSTED
    node.hot_again(BS)
    assert node.settle() is TRUSTED


def test_no_established_peer_with_bootstrap_peers_is_untrusted() -> None:
    """No active bootstrap peer."""
    node = _Node(_bootstrap_topology())
    assert node.settle() is UNTRUSTED


def test_a_public_root_established_with_a_hot_bootstrap_peer_is_untrusted() -> None:
    node = _Node(_bootstrap_topology())
    node.up(BS)
    node.up(P1)
    assert node.settle() is UNTRUSTED


# ---------------------------------------------------------------------------
# (Unrestricted, DontUseBootstrapPeers, PraosMode): never (CGT:107-108)
# ---------------------------------------------------------------------------


def test_unrestricted_praos_without_bootstrap_peers_is_never_trusted() -> None:
    node = _Node(_topology([_group([T1], trustable=True)], use_ledger_after_slot=0))
    assert node.settle() is UNTRUSTED
    node.up(T1)
    assert node.settle() is UNTRUSTED


# ---------------------------------------------------------------------------
# (Unrestricted, DontUseBootstrapPeers, GenesisMode): active big ledger peers >= the
# minimum (CGT:111-116); none until M7.7.18
# ---------------------------------------------------------------------------


def test_genesis_mode_with_no_big_ledger_peers_is_untrusted() -> None:
    node = _Node(
        _topology([_group([T1], trustable=True)], use_ledger_after_slot=0), consensus_mode=GENESIS
    )
    node.up(T1)
    assert node.settle() is UNTRUSTED


def test_genesis_mode_keeps_the_bootstrap_flag_dont_use() -> None:
    """CMO:427: ``monitorBootstrapPeersFlag`` is skipped in GenesisMode, so the flag stays
    ``DontUseBootstrapPeers`` even for a topology that lists bootstrap peers (a Genesis
    topology parse drops them anyway, cardano-node TopologyP2P), and a hot bootstrap peer
    does not make the node trusted.
    """
    node = _Node(_bootstrap_topology(), consensus_mode=GENESIS)
    node.up(BS)
    assert node.settle() is UNTRUSTED
    assert node.ps.governor.state.bootstrap_peers_flag == DontUseBootstrapPeers()


def test_genesis_mode_local_roots_only_is_the_local_roots_row() -> None:
    """LocalRootsOnly holds in every mode (CGT:85-92)."""
    node = _Node(_topology([_group([T1], trustable=True)]), consensus_mode=GENESIS)
    node.up(T1)
    assert node.settle() is TRUSTED


# ---------------------------------------------------------------------------
# the official preview topology
# ---------------------------------------------------------------------------


def test_the_official_preview_topology_is_trusted_once_the_bootstrap_peer_is_hot() -> None:
    """One bootstrap peer (a domain), empty local and public roots, ``useLedgerAfterSlot``:
    Unrestricted with ``UseBootstrapPeers``. The domain is known from its first connect, by
    the address it resolved to; once that connection is hot the node is trusted.
    """
    nt = either_decode(PREVIEW_TOPOLOGY.read_bytes())
    assert not isinstance(nt, str), nt
    node = _Node(nt, peer_sharing=True)
    assert node.settle() is UNTRUSTED
    (key,) = node.connector._peers
    host, port = key.rsplit(":", 1)
    node.up((host, int(port)), peername=("192.0.2.9", int(port)))
    assert node.settle() is TRUSTED
    st = node.ps.governor.state
    resolved = PeerAddress("192.0.2.9", int(port))
    assert st.bootstrap_peers == {resolved}
    assert st.active_peers == {resolved}
