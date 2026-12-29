"""``computePeerSharingPeers``: the cap, the empty case and the sticky salt (M7.7.5f).

Haskell, ouroboros-network f4bf3dd0 (the 11.2.4 pin), ``PS`` =
vendor/ouroboros-network/ouroboros-network/lib/Ouroboros/Network/PeerSharing.hs:
``newPeerSharingAPI`` (PS:178-196) starts with the re-salt time at ``Time 0``;
``computePeerSharingPeers`` (PS:203-237) re-salts on the first request at or
after the re-salt time, setting the next one ``823 s`` later, and returns the
first ``min 10 amount`` of the shareable set ordered by the salted hash. The
re-salting request uses the salt of the old generator and every later request
of the window that of the new one.
"""

from __future__ import annotations

import pytest

from vibe.cardano.network.peer_selection.governor.types import (
    PublicPeerSelectionState,
    make_public_peer_selection_state_var,
)
from vibe.cardano.network.peersharing import PeerAddress
from vibe.cardano.network.peersharing_protocol import (
    PS_POLICY_PEER_SHARE_MAX_PEERS,
    PS_POLICY_PEER_SHARE_STICKY_TIME,
    compute_peer_sharing_peers,
    hash_with_salt,
    mk_salt,
    new_peer_sharing_api,
)
from vibe.core.stm import atomically

pytestmark = pytest.mark.unit

PEERS = [PeerAddress(f"192.0.2.{i}", 3001) for i in range(1, 16)]


class Clock:
    def __init__(self) -> None:
        self.t = 5000.0

    def __call__(self) -> float:
        return self.t


def api_with(peers: list[PeerAddress], seed: int = 11):
    var = make_public_peer_selection_state_var()
    set_peers(var, peers)
    clock = Clock()
    return new_peer_sharing_api(var, seed, clock=clock), var, clock


def set_peers(var, peers) -> None:
    public = PublicPeerSelectionState(frozenset(peers))
    atomically(lambda tx: tx.write(var, public))


def expected(peers, salt: int, n: int) -> list[PeerAddress]:
    return sorted(sorted(peers), key=lambda a: hash_with_salt(salt, a))[:n]


def test_constants_are_haskells() -> None:
    assert PS_POLICY_PEER_SHARE_STICKY_TIME == 823.0
    assert PS_POLICY_PEER_SHARE_MAX_PEERS == 10


@pytest.mark.parametrize(("amount", "n"), [(0, 0), (1, 1), (3, 3), (10, 10), (255, 10)])
def test_the_cap_is_min_max_peers_amount(amount: int, n: int) -> None:
    api, _, _ = api_with(PEERS)
    got = compute_peer_sharing_peers(api, amount)
    assert len(got) == n and len(set(got)) == n
    assert set(got) <= set(PEERS)


def test_fewer_shareable_peers_than_asked() -> None:
    api, _, _ = api_with(PEERS[:2])
    assert sorted(compute_peer_sharing_peers(api, 10)) == PEERS[:2]


def test_the_empty_case() -> None:
    api, _, _ = api_with([])
    assert compute_peer_sharing_peers(api, 10) == []
    # newPeerSharingAPI over makePublicPeerSelectionStateVar: empty until published.
    assert (
        compute_peer_sharing_peers(
            new_peer_sharing_api(make_public_peer_selection_state_var()), 10
        )
        == []
    )


def test_the_sticky_salt_and_the_first_request_quirk() -> None:
    seed = 11
    api, _, clock = api_with(PEERS, seed)
    salt0, g1 = mk_salt(seed)
    salt1, _ = mk_salt(g1)
    first = compute_peer_sharing_peers(api, 5)
    assert first == expected(PEERS, salt0, 5)  # the re-salting request: the old generator
    assert api.re_salt_at_var.value == clock.t + 823.0
    assert api.gen_var.value == g1
    # Every later request in the window: the stored generator, unchanged.
    later = [compute_peer_sharing_peers(api, 5) for _ in range(3)]
    clock.t += 822.9
    later.append(compute_peer_sharing_peers(api, 5))
    assert all(r == expected(PEERS, salt1, 5) for r in later)
    assert api.gen_var.value == g1
    # At the re-salt time (reSaltAt <= now): a new salt, lazily, from this request.
    clock.t = api.re_salt_at_var.value
    salt_next, g2 = mk_salt(g1)
    assert salt_next == salt1  # the re-salting request draws from g1 again
    assert compute_peer_sharing_peers(api, 5) == expected(PEERS, salt_next, 5)
    assert api.gen_var.value == g2
    assert api.re_salt_at_var.value == clock.t + 823.0
    assert compute_peer_sharing_peers(api, 5) == expected(PEERS, mk_salt(g2)[0], 5)


def test_one_added_peer_changes_the_answer_by_at_most_one() -> None:
    api, var, _ = api_with(PEERS[:12])
    compute_peer_sharing_peers(api, 10)  # the re-salting request
    before = compute_peer_sharing_peers(api, 10)
    set_peers(var, PEERS[:13])
    after = compute_peer_sharing_peers(api, 10)
    assert len(set(before) - set(after)) <= 1


def test_the_requester_is_not_left_out() -> None:
    api, _, _ = api_with([PEERS[0]])
    assert compute_peer_sharing_peers(api, 10) == [PEERS[0]]
