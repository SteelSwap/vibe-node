"""The governor's active peers, local-root configs, bootstrap flag and ``updateWithState`` (M7.7.17b).

Haskell, ouroboros-network f4bf3dd0 (the 11.2.4 pin):

* ``GOV`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor.hs
* ``GAP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/ActivePeers.hs
* ``GMO`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/Monitor.hs
* ``CMO`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Monitor.hs
* ``CPS`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/PeerSelectionState.hs

``jobPromoteWarmPeer``'s completion inserts the peer into ``activePeers``
when it is still established (GAP:560-595, :573); the ``connections``
monitor removes every asynchronously demoted peer, warm or cold
(GMO:114-257). After each decision the loop runs ``updateWithState`` with
the new state in one transaction (GOV:618-631).
"""

from __future__ import annotations

import pytest

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.peer_selection.governor.governor import (
    PeerSelectionGovernor,
    PeerSelectionState,
)
from vibe.cardano.network.peer_selection.state import known_peers as kp
from vibe.cardano.network.peersharing import PeerAddress
from vibe.cardano.node.configuration import DiffusionMode
from vibe.cardano.node.topology import (
    DontUseBootstrapPeers,
    LocalRootConfig,
    PeerAdvertise,
    PeerTrustable,
    Provenance,
    RelayAccessDomain,
    UseBootstrapPeers,
)
from vibe.core.stm import Transaction, TVar

pytestmark = pytest.mark.unit

DO = PeerAdvertise.DO_ADVERTISE_PEER
ON = PeerSharing.ENABLED
A = PeerAddress("192.0.2.1", 3001)
B = PeerAddress("192.0.2.2", 3001)
BOOT = UseBootstrapPeers((RelayAccessDomain("boot.example.", 3001),))


def _gov(**kw) -> PeerSelectionGovernor:
    return PeerSelectionGovernor(
        peer_sharing=True, target_number_of_known_peers=150, clock=lambda: 1000.0, seed=7, **kw
    )


def _drain(gov: PeerSelectionGovernor) -> None:
    while not gov._completions.empty():
        gov.step()


def _cfg(trustable: bool) -> LocalRootConfig:
    return LocalRootConfig(
        peer_advertise=DO,
        diffusion_mode=DiffusionMode.INITIATOR_AND_RESPONDER_DIFFUSION_MODE,
        local_provenance=Provenance.OUTBOUND,
        extra_local_root_flags=(
            PeerTrustable.IS_TRUSTABLE if trustable else PeerTrustable.IS_NOT_TRUSTABLE
        ),
    )


def _hot(gov: PeerSelectionGovernor, *peers: PeerAddress) -> None:
    for p in peers:
        gov.promote_cold_done(p, ON)
        gov.promote_warm_done(p)
    _drain(gov)


# ---------------------------------------------------------------------------
# the active set
# ---------------------------------------------------------------------------


def test_a_warm_promotion_adds_an_established_peer_to_the_active_set() -> None:
    gov = _gov()
    gov.local_roots({A: DO})
    _hot(gov, A)
    assert gov.state.established_peers == {A}
    assert gov.state.active_peers == {A}


def test_a_warm_promotion_of_a_peer_not_established_is_aborted() -> None:
    """GAP:600-616: ``TracePromoteWarmAborted``, the state unchanged."""
    gov = _gov()
    gov.local_roots({A: DO})
    gov.promote_warm_done(A)
    _drain(gov)
    assert gov.state.active_peers == frozenset()


def test_an_asynchronous_demotion_to_warm_leaves_the_peer_established() -> None:
    gov = _gov()
    gov.local_roots({A: DO, B: DO})
    _hot(gov, A, B)
    before = gov.state.known_peers
    gov.demoted_to_warm(A)
    _drain(gov)
    assert gov.state.active_peers == {B}
    assert gov.state.established_peers == {A, B}
    assert gov.state.known_peers == before  # the warm branch leaves KnownPeers alone
    # re-promoted: hot again, and the fail-count clear is re-armed
    gov.promote_warm_done(A)
    _drain(gov)
    assert gov.state.active_peers == {A, B}


def test_a_demotion_to_warm_of_a_peer_not_hot_changes_nothing() -> None:
    gov = _gov()
    gov.local_roots({A: DO})
    gov.promote_cold_done(A, ON)
    _drain(gov)
    st = gov.state
    gov.demoted_to_warm(A)
    gov.demoted_to_warm(B)  # not established at all
    _drain(gov)
    assert gov.state.active_peers == st.active_peers == frozenset()
    assert gov.state.established_peers == st.established_peers


def test_an_asynchronous_demotion_to_cold_leaves_both_sets() -> None:
    gov = _gov()
    gov.local_roots({A: DO, B: DO})
    _hot(gov, A, B)
    gov.demoted_to_cold(A, 10.0)
    _drain(gov)
    assert gov.state.established_peers == {B}
    assert gov.state.active_peers == {B}
    assert kp.lookup_fail_count(A, gov.state.known_peers) == 1


def test_the_active_set_is_always_a_subset_of_the_established_set() -> None:
    """The ``connections`` monitor's assertion (GMO:218-219)."""
    gov = _gov()
    gov.local_roots({A: DO, B: DO})
    events = [
        lambda: gov.promote_cold_done(A, ON),
        lambda: gov.promote_warm_done(A),
        lambda: gov.promote_warm_done(B),
        lambda: gov.demoted_to_warm(A),
        lambda: gov.promote_cold_done(B, ON),
        lambda: gov.promote_warm_done(B),
        lambda: gov.demoted_to_cold(B, None),
        lambda: gov.promote_warm_done(B),
        lambda: gov.promote_warm_done(A),
        lambda: gov.demoted_to_cold(A, 0.0),
    ]
    for ev in events:
        ev()
        _drain(gov)
        assert gov.state.active_peers <= gov.state.established_peers


# ---------------------------------------------------------------------------
# the local roots' configs
# ---------------------------------------------------------------------------


def test_the_local_roots_carry_their_configs() -> None:
    gov = _gov()
    gov.local_roots({A: DO, B: DO}, {A: _cfg(True), B: _cfg(False)})
    _drain(gov)
    assert gov.state.local_root_configs == {A: _cfg(True), B: _cfg(False)}


def test_a_config_for_a_peer_that_is_no_local_root_is_dropped() -> None:
    gov = _gov()
    gov.local_roots({A: DO}, {A: _cfg(True), B: _cfg(True)})
    _drain(gov)
    assert gov.state.local_root_configs == {A: _cfg(True)}


def test_a_changed_trustable_flag_is_a_change() -> None:
    gov = _gov()
    gov.local_roots({A: DO}, {A: _cfg(False)})
    _drain(gov)
    gov.local_roots({A: DO}, {A: _cfg(True)})
    _drain(gov)
    assert gov.state.local_root_configs == {A: _cfg(True)}


def test_local_roots_without_configs_keep_the_old_behaviour() -> None:
    gov = _gov()
    gov.local_roots({A: DO})
    _drain(gov)
    assert gov.state.local_root_peers == {A: DO}
    assert gov.state.local_root_configs == {}


# ---------------------------------------------------------------------------
# the bootstrap flag: monitorBootstrapPeersFlag (CMO:392-458)
# ---------------------------------------------------------------------------


def test_the_bootstrap_flag_starts_dont_use() -> None:
    """``Cardano.PeerSelectionState.empty`` (CPS:64-73)."""
    assert PeerSelectionState().bootstrap_peers_flag == DontUseBootstrapPeers()


def test_the_flag_is_set_and_the_non_established_bootstrap_peers_are_purged() -> None:
    gov = _gov()
    gov.public_roots({}, {A, B})
    gov.promote_cold_done(A, ON)
    _drain(gov)
    gov.use_bootstrap_peers(BOOT)
    _drain(gov)
    st = gov.state
    assert st.bootstrap_peers_flag == BOOT
    assert st.bootstrap_peers == {A}
    assert kp.member(A, st.known_peers)
    assert not kp.member(B, st.known_peers)


def test_an_unchanged_flag_is_no_decision_state_change() -> None:
    gov = _gov()
    gov.public_roots({}, {A})
    _drain(gov)
    gov.use_bootstrap_peers(DontUseBootstrapPeers())
    _drain(gov)
    assert gov.state.bootstrap_peers == {A}  # the guard's ``check (ubp /= flag)``


# ---------------------------------------------------------------------------
# updateWithState (GOV:618-631)
# ---------------------------------------------------------------------------


def test_the_hook_runs_once_per_decision_with_the_new_state() -> None:
    seen: list[PeerSelectionState] = []

    def hook(_tx: Transaction, st: PeerSelectionState) -> None:
        seen.append(st)

    gov = _gov(update_with_state=hook)
    gov.local_roots({A: DO})
    gov.promote_cold_done(A, ON)
    gov.promote_warm_done(A)
    gov.step()
    assert len(seen) == 1
    assert seen[-1] is gov.state
    assert seen[-1].local_root_peers == {A: DO}
    gov.step()
    gov.step()
    assert len(seen) == 3
    assert seen[-1].active_peers == {A}
    gov.step()  # nothing queued: the wakeup decision, and the hook again
    assert len(seen) == 4
    assert seen[-1] is gov.state


def test_the_hook_runs_in_one_transaction_and_its_writes_commit() -> None:
    var = TVar(0)

    def hook(tx: Transaction, st: PeerSelectionState) -> None:
        n = len(st.active_peers)
        if tx.read(var) != n:
            tx.write(var, n)

    gov = _gov(update_with_state=hook)
    gov.local_roots({A: DO})
    _hot(gov, A)
    assert var.value == 1
    version = var._read()[1]
    gov.step()
    gov.step()
    assert var._read()[1] == version  # no change, no write
    gov.demoted_to_warm(A)
    _drain(gov)
    assert var.value == 0


def test_no_hook_is_a_no_op() -> None:
    gov = _gov()
    gov.local_roots({A: DO})
    _hot(gov, A)
    assert gov.state.active_peers == {A}
