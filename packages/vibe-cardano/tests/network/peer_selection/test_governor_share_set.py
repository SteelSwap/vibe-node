"""The governor's share set: which known peers the node shares, and when (M7.7.5f).

Haskell, ouroboros-network f4bf3dd0 (the 11.2.4 pin):

* ``GOV`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor.hs
* ``GKP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/KnownPeers.hs
* ``GEP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/EstablishedPeers.hs
* ``GAP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/ActivePeers.hs
* ``GMO`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/Monitor.hs
* ``CMO`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/Governor/Monitor.hs
* ``GRP`` = vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/Governor/RootPeers.hs
* ``XRP`` = vendor/ouroboros-network/cardano-diffusion/lib/Cardano/Network/PeerSelection/ExtraRootPeers.hs

Each governor step is one iteration of ``peerSelectionGovernorLoop``
(GOV:512-641): publish the state, ``setCurrentTime``, one decision. So a
completion's effect is published by the step after the one that applies it,
and a fail-count clear by the step after the one whose ``setCurrentTime``
applies it. The clock is injected.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
from vibe.cardano.network.inbound_governor_state import InboundDuplexPeersVar
from vibe.cardano.network.peer_selection.governor.governor import PeerSelectionGovernor
from vibe.cardano.network.peer_selection.governor.types import to_advertise_peers_map
from vibe.cardano.network.peer_selection.state import known_peers as kp
from vibe.cardano.network.peersharing import PeerAddress
from vibe.cardano.node.topology import PeerAdvertise

pytestmark = pytest.mark.unit

DO = PeerAdvertise.DO_ADVERTISE_PEER
DONT = PeerAdvertise.DO_NOT_ADVERTISE_PEER
ON = PeerSharing.ENABLED
OFF = PeerSharing.DISABLED

A = PeerAddress("192.0.2.1", 3001)
B = PeerAddress("192.0.2.2", 3001)
X = PeerAddress("198.51.100.7", 3001)
I1 = PeerAddress("203.0.113.1", 3001)
I2 = PeerAddress("203.0.113.2", 3001)
I3 = PeerAddress("203.0.113.3", 3001)


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def governor(
    *, peer_sharing: bool = True, target: int = 150, inbound: InboundDuplexPeersVar | None = None
) -> tuple[PeerSelectionGovernor, Clock]:
    clock = Clock()
    gov = PeerSelectionGovernor(
        peer_sharing=peer_sharing,
        target_number_of_known_peers=target,
        inbound_peers=inbound,
        clock=clock,
        seed=7,
    )
    return gov, clock


def shared(gov: PeerSelectionGovernor) -> frozenset:
    return gov.public_state().available_to_share


def apply_all(gov: PeerSelectionGovernor) -> None:
    """Step until the queued completions are applied, then once more to publish them."""
    while not gov._completions.empty():
        gov.step()
        assert kp.invariant(gov.state.known_peers)
    gov.step()
    assert kp.invariant(gov.state.known_peers)


def test_nothing_is_shared_before_the_first_iteration() -> None:
    """``makePublicPeerSelectionStateVar`` starts empty."""
    gov, _ = governor()
    assert shared(gov) == frozenset()


def test_a_local_root_with_advertise_false_is_never_shared() -> None:
    gov, clock = governor()
    gov.local_roots({A: DONT})
    gov.promote_cold_done(A, ON)
    gov.promote_warm_done(A)
    apply_all(gov)
    assert shared(gov) == frozenset()
    clock.t += 10_000
    for _ in range(3):
        gov.step()
    assert shared(gov) == frozenset()
    # The cold-to-warm alter keeps the root's flag (GEP:470-632): (Just ps, Nothing).
    assert gov.state.known_peers.all_peers[A].known_peer_advertise is DONT


def test_advertise_true_is_shared_only_after_a_successful_connection() -> None:
    gov, _ = governor()
    gov.local_roots({A: DO})
    apply_all(gov)
    assert kp.member(A, gov.state.known_peers)
    assert shared(gov) == frozenset()
    gov.promote_cold_done(A, OFF)  # the remote's PeerSharing does not matter
    gov.step()  # applied ...
    assert shared(gov) == frozenset()
    gov.step()  # ... and published at the next iteration (GOV:591)
    assert shared(gov) == {A}


def test_a_peer_that_fails_once_is_shared_again_only_after_120s_hot() -> None:
    """The only way back to fail count 0 is a due clear-fail-count time
    (``jobPromoteWarmPeer`` sets it 120 s after going hot, GAP:427-599), applied
    by ``setCurrentTime`` in the loop and published one iteration later.
    """
    gov, clock = governor()
    gov.local_roots({A: DO})
    gov.promote_cold_done(A, ON)
    gov.promote_warm_done(A)
    apply_all(gov)
    assert shared(gov) == {A}
    t0 = clock.t
    # The connection drops: the asynchronous demotion is a failure (GMO:114-257).
    clock.t = t0 + 10
    gov.demoted_to_cold(A, 10.0)
    apply_all(gov)
    assert shared(gov) == frozenset()
    assert kp.lookup_fail_count(A, gov.state.known_peers) == 1
    assert A not in gov.state.known_peers.clear_fail_count_times  # the earlier clear is cancelled
    # Reconnecting does not reset the count (GEP:470-632) ...
    clock.t = t0 + 20
    gov.promote_cold_done(A, ON)
    gov.promote_warm_done(A)
    apply_all(gov)
    assert shared(gov) == frozenset()
    assert kp.min_clear_fail_count_time(gov.state.known_peers) == t0 + 20 + 120
    # ... 120 s hot does: not before the clear time,
    clock.t = t0 + 139.9
    gov.step()
    assert shared(gov) == frozenset()
    # at it, setCurrentTime resets the count, but this iteration published the old state,
    clock.t = t0 + 140
    gov.step()
    assert kp.lookup_fail_count(A, gov.state.known_peers) == 0
    assert shared(gov) == frozenset()
    # and the next iteration publishes it.
    gov.step()
    assert shared(gov) == {A}


def test_a_peer_that_failed_and_is_never_hot_again_stays_unshared() -> None:
    gov, clock = governor()
    gov.local_roots({A: DO})
    gov.promote_cold_done(A, ON)
    apply_all(gov)
    assert shared(gov) == {A}
    gov.promote_cold_failed(A)  # a later dial that failed (GEP:470-632)
    apply_all(gov)
    clock.t += 100_000
    for _ in range(3):
        gov.step()
    assert shared(gov) == frozenset()
    assert kp.lookup_fail_count(A, gov.state.known_peers) == 1


def test_a_warm_promotion_counts_only_while_established() -> None:
    gov, _ = governor()
    gov.local_roots({A: DO})
    gov.promote_warm_done(A)  # never connected: not established
    apply_all(gov)
    assert kp.min_clear_fail_count_time(gov.state.known_peers) is None


def test_forgettable_peer_is_forgotten_on_its_sixth_failure_roots_never() -> None:
    gov, _ = governor()
    gov.local_roots({A: DO})
    gov.public_roots({}, {B})
    # An unknown peer that connects is inserted by the alter with DoAdvertise
    # (it agreed Enabled), but after setSuccessfulConnectionFlag ran on the
    # old value, where it was a no-op (GEP:470-632): not successful, not shared.
    gov.promote_cold_done(X, ON)
    apply_all(gov)
    assert gov.state.known_peers.all_peers[X] == kp.KnownPeerInfo(0, False, ON, DO, False)
    assert shared(gov) == frozenset()
    for n in range(1, 7):
        for p in (A, B, X):
            gov.promote_cold_failed(p)
        apply_all(gov)
        assert kp.member(X, gov.state.known_peers) is (n < 6)
    assert kp.lookup_fail_count(A, gov.state.known_peers) == 6
    assert kp.lookup_fail_count(B, gov.state.known_peers) == 6


def test_bootstrap_peers_are_never_shared_public_roots_by_their_flag() -> None:
    """``ExtraPeers`` keeps the bootstrap peers out of the public map
    (``fromMapAndSet``, XRP:136-142): B, a public root with ``advertise: true``
    that is also a bootstrap peer, is only a bootstrap peer and is never shared.
    """
    gov, _ = governor()
    gov.public_roots({A: DO, B: DO}, {B, X})
    for p in (A, B, X):
        gov.promote_cold_done(p, ON)
    apply_all(gov)
    assert shared(gov) == {A}
    assert gov.state.known_peers.all_peers[B].known_peer_advertise is DONT
    assert gov.state.known_peers.all_peers[X].known_peer_advertise is DONT
    assert B not in gov.state.public_config_peers
    assert gov.state.bootstrap_peers == {B, X}


def test_to_advertise_peers_map_puts_bootstrap_peers_first() -> None:
    """``toAdvertisePeersMap`` (XRP:184-188) over ``fromMapAndSet`` (XRP:136-142):
    a public root that is also a bootstrap peer gets ``DoNotAdvertisePeer``.
    """
    assert to_advertise_peers_map({A: DO, B: DO}, {A}) == {A: DONT, B: DO}


def test_a_local_root_keeps_its_flag_when_the_public_roots_are_reported_again() -> None:
    """A local root is never an extra peer: ``jobReqPublicRootPeers``' ``newPeers``
    leaves out the local roots (GRP:96-215) and ``localRoots`` drops them from
    the public roots (CMO:197-390). Reporting the roots again, with the local
    roots unchanged, keeps the local root's flag.
    """
    gov, _ = governor()
    gov.public_roots({A: DO}, frozenset())
    gov.local_roots({A: DONT})
    gov.promote_cold_done(A, ON)
    gov.promote_warm_done(A)
    apply_all(gov)
    assert shared(gov) == frozenset()
    assert A not in gov.state.public_config_peers
    # A domain public root B resolves: the roots are reported again.
    gov.public_roots({A: DO, B: DO}, frozenset())
    gov.local_roots({A: DONT})
    gov.promote_cold_done(B, ON)
    apply_all(gov)
    assert gov.state.known_peers.all_peers[A].known_peer_advertise is DONT
    assert shared(gov) == {B}
    assert gov.state.public_config_peers == {B: DO}


def test_a_local_root_that_is_a_bootstrap_peer_keeps_its_flag() -> None:
    """The mirror case: a local root with ``advertise: true`` that is also a
    bootstrap peer stays shared when the bootstrap peers are reported again.
    """
    gov, _ = governor()
    gov.public_roots({}, {A})
    gov.local_roots({A: DO})
    gov.promote_cold_done(A, ON)
    apply_all(gov)
    assert shared(gov) == {A}
    gov.public_roots({}, {A, X})
    gov.local_roots({A: DO})
    apply_all(gov)
    assert gov.state.known_peers.all_peers[A].known_peer_advertise is DO
    assert shared(gov) == {A}
    assert gov.state.bootstrap_peers == {X}
    assert gov.state.unforgettable(A)


def test_local_roots_reinsertion_overrides_the_advertise_flag() -> None:
    """``localRoots`` (CMO:197-271): every current root is reinserted with its flag; a removed
    root stays known with its last flag.
    """
    gov, _ = governor()
    gov.local_roots({A: DONT, B: DO})
    gov.promote_cold_done(A, ON)
    gov.promote_cold_done(B, ON)
    apply_all(gov)
    assert shared(gov) == {B}
    gov.local_roots({A: DO})
    apply_all(gov)
    assert shared(gov) == {A, B}
    assert B not in gov.state.local_root_peers and kp.member(B, gov.state.known_peers)


# ---------------------------------------------------------------------------
# Inbound peers (light peer sharing, GKP:56-226)
# ---------------------------------------------------------------------------


def test_mature_inbound_duplex_peers_are_inserted_shareable() -> None:
    inbound = InboundDuplexPeersVar()
    gov, clock = governor(inbound=inbound)
    t0 = clock.t
    inbound.register_duplex(I1, OFF, t0)
    inbound.register_duplex(I2, ON, t0)
    clock.t = t0 + 899
    gov.step()
    gov.step()
    assert kp.size(gov.state.known_peers) == 0  # fresh for 15 minutes
    clock.t = t0 + 900
    gov.step()  # matured; the inbound branch inserts both
    known = gov.state.known_peers
    assert kp.to_set(known) == {I1, I2}
    assert known.all_peers[I1] == kp.KnownPeerInfo(0, False, OFF, DO, True)
    assert gov.state.inbound_peers_retry_time == t0 + 900 + 60
    gov.step()
    assert shared(gov) == {I1, I2}
    # The next insert waits inboundPeersRetryDelay (60 s).
    inbound.register_duplex(I3, ON, t0 - 1000)
    clock.t = t0 + 959
    gov.step()
    assert not kp.member(I3, gov.state.known_peers)
    clock.t = t0 + 960
    gov.step()
    assert kp.member(I3, gov.state.known_peers)


def test_inbound_peers_need_peer_sharing_and_room_below_target() -> None:
    for peer_sharing, target in ((False, 150), (True, 0)):
        inbound = InboundDuplexPeersVar()
        gov, clock = governor(peer_sharing=peer_sharing, target=target, inbound=inbound)
        inbound.register_duplex(I1, ON, clock.t - 10_000)
        gov.step()
        gov.step()
        assert kp.size(gov.state.known_peers) == 0


def test_inbound_insert_is_capped_by_the_target() -> None:
    inbound = InboundDuplexPeersVar()
    gov, clock = governor(target=2, inbound=inbound)
    gov.local_roots({A: DO})
    gov.step()
    for p in (I1, I2, I3):
        inbound.register_duplex(p, ON, clock.t - 10_000)
    gov.step()
    assert kp.size(gov.state.known_peers) == 2  # min(10, target - known) = 1 inbound


def test_a_closed_inbound_connection_is_not_inserted() -> None:
    inbound = InboundDuplexPeersVar()
    gov, clock = governor(inbound=inbound)
    inbound.register_duplex(I1, ON, clock.t - 10_000)
    inbound.unregister_connection(I1)
    gov.step()
    assert kp.size(gov.state.known_peers) == 0


def test_the_stand_in_wakes_to_publish_a_clear() -> None:
    """Vibe's deviation: with no other governor activity, the loop wakes at a
    clear-fail-count time and again right after ``setCurrentTime`` changed the
    share set (gap entry, docs/specs/gaps/networking.md).
    """
    gov, clock = governor()
    gov.local_roots({A: DO})
    gov.promote_cold_done(A, ON)
    apply_all(gov)
    gov.demoted_to_cold(A, 10.0)
    gov.promote_cold_done(A, ON)
    gov.promote_warm_done(A)
    apply_all(gov)
    st = gov.state
    due = kp.min_clear_fail_count_time(st.known_peers)
    assert gov._wakeup_time(clock.t, st, {}) == due
    clock.t = due
    st1 = replace(st, known_peers=kp.set_current_time(clock.t, st.known_peers))
    assert gov._wakeup_time(clock.t, st1, {}) == clock.t
