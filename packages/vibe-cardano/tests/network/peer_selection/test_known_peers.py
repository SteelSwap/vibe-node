"""``KnownPeers`` against Haskell's semantics (M7.7.5f).

Haskell, ouroboros-network f4bf3dd0 (the 11.2.4 pin), ``KP`` =
vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSelection/State/KnownPeers.hs.
Every expectation below is read off the Haskell definition it names; the
invariant (``invariant``, KP:150-161) is checked after every operation.
"""

from __future__ import annotations

import pytest

from vibe.cardano.network.handshake.node_to_node_version import PeerSharing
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
C = PeerAddress("198.51.100.3", 3001)


def ok(k: kp.KnownPeers) -> kp.KnownPeers:
    """The ``invariant`` holds (KP:150-161); pass the value on."""
    assert kp.invariant(k), k
    return k


def info(k: kp.KnownPeers, p: PeerAddress) -> kp.KnownPeerInfo:
    return k.all_peers[p]


def connected(k: kp.KnownPeers, *ps: PeerAddress) -> kp.KnownPeers:
    return ok(kp.set_successful_connection_flag(set(ps), k))


# ---------------------------------------------------------------------------
# alterKnownPeerInfo and insert (KP:168-189, 229-247)
# ---------------------------------------------------------------------------


def test_alter_known_peer_info_new_peer_takes_the_given_values() -> None:
    i = kp.alter_known_peer_info((ON, None), None)
    assert i == kp.KnownPeerInfo(0, False, ON, None, False)


def test_alter_known_peer_info_picks_the_first_known_value() -> None:
    old = kp.KnownPeerInfo(3, True, OFF, DO, True)
    # A Just overrides, a Nothing keeps; fail count, tepid, success untouched.
    assert kp.alter_known_peer_info((None, None), old) == old
    assert kp.alter_known_peer_info((ON, None), old) == kp.KnownPeerInfo(3, True, ON, DO, True)
    assert kp.alter_known_peer_info((None, DONT), old) == kp.KnownPeerInfo(
        3, True, OFF, DONT, True
    )


def test_insert_new_peers_become_available_and_known_peers_keep_their_psq_entry() -> None:
    k = ok(kp.insert({A: (None, DO), B: (None, None)}, kp.empty()))
    assert k.available_to_connect == {A, B}
    assert info(k, A).known_peer_advertise is DO
    assert info(k, B).known_peer_advertise is None  # SNothing, not DoNotAdvertise
    # A fails: it moves to nextConnectTimes. Re-inserting it keeps it there.
    k, _ = kp.report_failures(10.0, 5, {A}, lambda _p: True, lambda _p, _f: 5.0, k)
    k = ok(kp.insert({A: (None, DONT), C: (None, None)}, ok(k)))
    assert A not in k.available_to_connect and A in k.next_connect_times
    assert info(k, A).known_peer_advertise is DONT  # re-insertion overrides
    assert info(k, A).known_peer_fail_count == 1  # and keeps the fail count
    assert C in k.available_to_connect


def test_alter_clears_the_connect_time_and_deletes_on_nothing() -> None:
    k = ok(kp.insert({A: (None, DO), B: (None, DO)}, kp.empty()))
    k, _ = kp.report_failures(10.0, 5, {A, B}, lambda _p: True, lambda _p, _f: 5.0, k)
    k = kp.set_clear_fail_count_time(B, 200.0, ok(k))
    k = ok(kp.alter(lambda x: x, {A}, k))
    assert A in k.available_to_connect and A not in k.next_connect_times
    k = ok(kp.alter(lambda _x: None, {B}, k))
    assert not kp.member(B, k) and B not in k.available_to_connect
    # alter leaves clearFailCountTimes alone, even for a deleted key (KP:249-275).
    assert B in k.clear_fail_count_times


def test_delete_forgets_from_every_field() -> None:
    k = ok(kp.insert({A: (None, DO)}, kp.empty()))
    k, _ = kp.report_failures(10.0, 5, {A}, lambda _p: True, lambda _p, _f: 5.0, k)
    k = kp.set_clear_fail_count_time(A, 50.0, ok(k))
    k = ok(kp.delete({A}, k))
    assert k == kp.empty()
    # Relearned, it starts from a fresh record.
    k = ok(kp.insert({A: (None, DO)}, k))
    assert info(k, A) == kp.KnownPeerInfo(0, False, None, DO, False)


# ---------------------------------------------------------------------------
# The sharing predicate (KP:557-565, 580-592)
# ---------------------------------------------------------------------------


def test_shared_only_with_advertise_success_and_no_failures() -> None:
    k = ok(kp.insert({A: (None, DO), B: (None, DONT), C: (None, None)}, kp.empty()))
    assert kp.get_peer_sharing_response_peers(k) == frozenset()  # no success yet
    k = connected(k, A, B, C)
    assert kp.get_peer_sharing_response_peers(k) == {A}
    assert kp.can_share_peers(A, k) and not kp.can_share_peers(B, k)
    assert not kp.can_share_peers(PeerAddress("203.0.113.9", 1), k)  # unknown
    # Tepid and the remote's PeerSharing play no part.
    k = ok(kp.set_tepid_flag(A, kp.insert({A: (OFF, None)}, k)))
    assert kp.get_peer_sharing_response_peers(k) == {A}
    k, _ = kp.report_failures(1.0, 5, {A}, lambda _p: True, lambda _p, _f: 1.0, k)
    assert kp.get_peer_sharing_response_peers(ok(k)) == frozenset()


def test_request_peers_need_peer_sharing_enabled() -> None:
    k = ok(kp.insert({A: (ON, None), B: (OFF, None), C: (None, None)}, kp.empty()))
    assert kp.get_peer_sharing_request_peers({A, B, C}, k) == {A}


# ---------------------------------------------------------------------------
# Fail counts: reportFailures, setCurrentTime, setClearFailCountTime
# ---------------------------------------------------------------------------


def test_report_failures_increments_cancels_the_clear_and_backs_off() -> None:
    k = connected(ok(kp.insert({A: (None, DO)}, kp.empty())), A)
    k = ok(kp.set_clear_fail_count_time(A, 500.0, k))
    k, forgotten = kp.report_failures(100.0, 5, {A}, lambda _p: False, lambda _p, fc: 5.0 * fc, k)
    ok(k)
    assert forgotten == frozenset()
    assert info(k, A).known_peer_fail_count == 1
    assert A not in k.clear_fail_count_times  # incrementFailCount drops it (KP:347-361)
    assert kp.lookup_connect_time(A, k) == 105.0
    assert A not in k.available_to_connect
    # A second failure replaces the connect time (PSQ.insert).
    k, _ = kp.report_failures(200.0, 5, {A}, lambda _p: False, lambda _p, fc: 5.0 * fc, k)
    assert kp.lookup_connect_time(A, ok(k)) == 210.0
    assert kp.lookup_fail_count(A, k) == 2


def test_report_failures_forgets_on_the_sixth_failure_reading_the_old_count() -> None:
    """``reportFailures``' partition reads the input's fail count (KP:452-506): with max 5 a
    forgettable peer survives its fifth failure and is forgotten on the sixth.
    """
    k = ok(kp.insert({A: (None, DO), B: (None, DO)}, kp.empty()))
    unforgettable = {B}.__contains__
    for n in range(1, 6):
        k, forgotten = kp.report_failures(
            float(n), 5, {A, B}, unforgettable, lambda _p, _f: 1.0, k
        )
        ok(k)
        assert forgotten == frozenset()
        assert kp.lookup_fail_count(A, k) == n
    k, forgotten = kp.report_failures(6.0, 5, {A, B}, unforgettable, lambda _p, _f: 1.0, k)
    assert forgotten == {A}
    assert not kp.member(A, ok(k)) and A not in k.next_connect_times
    assert kp.lookup_fail_count(B, k) == 6  # unforgettable: kept


def test_set_current_time_resets_due_fail_counts_inclusively() -> None:
    k = connected(ok(kp.insert({A: (None, DO), B: (None, DO)}, kp.empty())), A, B)
    k, _ = kp.report_failures(0.0, 5, {A, B}, lambda _p: True, lambda _p, _f: 10.0, k)
    k = ok(kp.set_clear_fail_count_time(A, 120.0, ok(k)))
    k = ok(kp.set_clear_fail_count_time(B, 130.0, k))
    assert kp.min_clear_fail_count_time(k) == 120.0
    # Nothing due: the very same value.
    early = kp.empty()
    assert kp.set_current_time(5.0, early) is early
    k1 = ok(kp.set_current_time(9.0, k))
    assert k1 is k
    # Connect times due at 10 return the peers to availableToConnect.
    k2 = ok(kp.set_current_time(10.0, k))
    assert k2.available_to_connect == {A, B} and len(k2.next_connect_times) == 0
    assert kp.get_peer_sharing_response_peers(k2) == frozenset()
    # The clear at 120 is due at exactly 120 (t <= now): A only.
    k3 = ok(kp.set_current_time(120.0, k2))
    assert kp.lookup_fail_count(A, k3) == 0 and kp.lookup_fail_count(B, k3) == 1
    assert kp.get_peer_sharing_response_peers(k3) == {A}
    assert kp.min_clear_fail_count_time(k3) == 130.0
    k4 = ok(kp.set_current_time(1000.0, k3))
    assert kp.get_peer_sharing_response_peers(k4) == {A, B}
    assert kp.min_clear_fail_count_time(k4) is None


def test_set_clear_fail_count_time_replaces_an_earlier_time() -> None:
    k = ok(kp.insert({A: (None, DO)}, kp.empty()))
    k = ok(kp.set_clear_fail_count_time(A, 100.0, k))
    k = ok(kp.set_clear_fail_count_time(A, 300.0, k))
    assert kp.min_clear_fail_count_time(k) == 300.0


def test_successful_connection_flag_is_never_cleared_and_ignores_unknown_peers() -> None:
    k = connected(ok(kp.insert({A: (None, DO)}, kp.empty())), A, B)
    assert info(k, A).known_successful_connection and not kp.member(B, k)
    k, _ = kp.report_failures(1.0, 5, {A}, lambda _p: True, lambda _p, _f: 1.0, k)
    k = ok(kp.insert({A: (ON, DONT)}, ok(k)))
    assert info(k, A).known_successful_connection


def test_tepid_flags_and_connect_time_queries() -> None:
    k = ok(kp.insert({A: (None, None), B: (None, None)}, kp.empty()))
    k = ok(kp.set_tepid_flag(A, k))
    assert kp.lookup_tepid_flag(A, k) is True
    assert kp.lookup_tepid_flag(A, ok(kp.clear_tepid_flag(A, k))) is False
    assert kp.lookup_tepid_flag(C, k) is None
    k, _ = kp.report_failures(
        0.0, 5, {A, B}, lambda _p: True, lambda p, _f: 7.0 if p == A else 3.0, k
    )
    assert kp.min_connect_time(ok(k), lambda _p: True) == 3.0
    assert kp.min_connect_time(k, lambda p: p == A) == 7.0
    assert kp.size(k) == 2 and kp.to_set(k) == {A, B}
