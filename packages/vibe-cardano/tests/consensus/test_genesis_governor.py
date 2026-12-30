"""The GDD's pure functions (M7.3.20a): ``stripCommonPrefix``, ``sharedCandidatePrefix``, ``densityDisconnect``.

Haskell: ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Genesis/Governor.hs`` (``G``)
and ``.../Ouroboros/Consensus/Util/AnchoredFragment.hs`` (``U``).

What the expectations here are:

* **Hand traces.** Each unit test follows the lines it cites and states the
  answer those lines give. They are vibe's reading of the Haskell code, not
  answers Haskell produced. The worked example of Note [Chain disagreement]
  (G:503-524) is Haskell's own prose, traced.
* **A property with vibe's generator.** ``prop_densityDisconnectStatic``'s
  statement (``Test/Consensus/Genesis/Tests/DensityDisconnect.hs:225-243``:
  some peer is disconnected and never the honest one) checked on a simpler
  generator than Haskell's ``genChains``: a full-density honest chain and
  strictly sparser forks.
* **Haskell answers** come from the M7.0.16 genesis-traces image
  (``gdd-static`` and ``gdd-run``, replayed by
  ``tests/conformance/consensus/test_gdd_vectors.py``).
"""

from __future__ import annotations

from fractions import Fraction

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.consensus.blockchain_time import RelativeTime
from vibe.cardano.consensus.genesis.governor import (
    DensityBounds,
    density_disconnect,
    shared_candidate_prefix,
)
from vibe.cardano.consensus.header_validation import HeaderWithTime
from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.util.anchored_fragment import strip_common_prefix
from vibe.cardano.network.anchored_fragment import (
    ANCHOR_GENESIS,
    Anchor,
    AnchoredFragment,
    anchor_from_block,
)
from vibe.cardano.network.block import ORIGIN, HeaderFields, Point
from vibe.cardano.network.chainsync_client_state import ChainSyncState

# ---------------------------------------------------------------------------
# Test chains: headers are HeaderFields wrapped in HeaderWithTime
# ---------------------------------------------------------------------------


def _hash(label: str, slot: int) -> bytes:
    return f"{label}:{slot}".encode().ljust(32, b"\0")


def hwt(label: str, slot: int, block_no: int) -> HeaderWithTime:
    return HeaderWithTime(
        HeaderFields(slot, block_no, _hash(label, slot)), RelativeTime(Fraction(slot))
    )


def chain(
    slots: list[int], label: str = "h", prefix: list[HeaderWithTime] | None = None
) -> list[HeaderWithTime]:
    """Headers at ``slots`` (ascending), after ``prefix``; block numbers count on from it."""
    out = list(prefix or [])
    for s in slots:
        out.append(hwt(label, s, len(out)))
    return out


def frag(headers: list[HeaderWithTime], anchor=ANCHOR_GENESIS) -> AnchoredFragment:
    return AnchoredFragment(anchor, headers)


def state(f: AnchoredFragment, *, latest="head", idling: bool = False) -> ChainSyncState:
    """``ChainSyncState``; ``latest="head"`` is ``SJust (headSlot frag)``, ``None`` is ``SNothing``."""
    return ChainSyncState(
        cs_candidate=f,
        cs_idling=idling,
        cs_latest_slot=f.head_slot() if latest == "head" else latest,
    )


K1 = SecurityParam(1)


def run_gdd(sgen: int, k: SecurityParam, cur_chain: AnchoredFragment, peers: dict):
    """``sharedCandidatePrefix`` then ``densityDisconnect``, as ``evaluateGDD`` chains them (G:234-264)."""
    candidates = [(p, s.cs_candidate) for p, s in peers.items()]
    loe, suffixes = shared_candidate_prefix(cur_chain, candidates)
    losing, bounds = density_disconnect(sgen, k, peers, suffixes, loe)
    return loe, suffixes, losing, dict(bounds)


# ---------------------------------------------------------------------------
# stripCommonPrefix (U:250-282)
# ---------------------------------------------------------------------------


def test_strip_common_prefix_of_nothing_is_empty_at_the_anchor() -> None:
    """``NE.nonEmpty [] = Nothing -> AF.Empty sharedAnchor`` (U:275-276)."""
    prefix, suffixes = strip_common_prefix(ANCHOR_GENESIS, [])
    assert prefix == frag([]) and suffixes == []


def test_strip_common_prefix_splits_after_the_most_recent_intersection() -> None:
    """Common prefix ``[1, 2]``; the suffixes keep their order (U:271-282)."""
    trunk = chain([1, 2])
    a = frag(chain([3, 4], "a", trunk))
    b = frag(chain([5], "b", trunk))
    c = frag(trunk)
    prefix, (sa, sb, sc) = strip_common_prefix(ANCHOR_GENESIS, [a, b, c])
    assert prefix.to_oldest_first() == trunk
    assert [h.hwt_header.slot for h in sa.to_oldest_first()] == [3, 4]
    assert [h.hwt_header.slot for h in sb.to_oldest_first()] == [5]
    assert sc.null() and sc.anchor_point() == Point(2, _hash("h", 2))


def test_strip_common_prefix_requires_the_shared_anchor() -> None:
    """``error "Not all fragments are anchored in the given anchor"`` (U:262-263).

    Anchor equality includes the block number (derived ``Eq`` of ``Anchor``).
    """
    h = hwt("h", 1, 0)
    with pytest.raises(RuntimeError, match="Not all fragments are anchored"):
        strip_common_prefix(ANCHOR_GENESIS, [frag([]), frag([], anchor_from_block(h))])
    wrong_block_no = Anchor(1, _hash("h", 1), 7)
    with pytest.raises(RuntimeError, match="Not all fragments are anchored"):
        strip_common_prefix(anchor_from_block(h), [frag([], wrong_block_no)])


# ---------------------------------------------------------------------------
# sharedCandidatePrefix (G:294-315)
# ---------------------------------------------------------------------------


def test_loe_is_the_youngest_header_in_every_candidate() -> None:
    """The LoE fragment ends where the candidates part; suffixes are per peer (G:299-315)."""
    imm = chain([1])
    trunk = chain([2, 3], prefix=imm)
    cur = frag(trunk[1:], anchor_from_block(imm[0]))  # anchored at the immutable tip
    a = frag(chain([4, 5], "a", trunk))
    b = frag(chain([6], "b", trunk))
    loe, suffixes = shared_candidate_prefix(cur, [("a", a), ("b", b)])
    assert loe.anchor == anchor_from_block(imm[0])
    assert [h.hwt_header.slot for h in loe.to_oldest_first()] == [2, 3]
    assert [(p, [h.hwt_header.slot for h in s.to_oldest_first()]) for p, s in suffixes] == [
        ("a", [4, 5]),
        ("b", [6]),
    ]


def test_candidate_missing_the_immutable_tip_counts_as_empty_there() -> None:
    """``Nothing -> (peer, AF.takeOldest 0 curChain)`` (G:306-312, Note G:317-340).

    A new peer's candidate is ``Empty AnchorGenesis`` (Client.hs:404-410). Once
    the immutable tip is past genesis it does not contain it, so it pins the
    LoE to the immutable tip.
    """
    imm = chain([1, 2])
    cur = frag(chain([3], prefix=imm)[2:], anchor_from_block(imm[1]))
    a = frag(chain([3, 4], prefix=imm))
    loe, suffixes = shared_candidate_prefix(cur, [("a", a), ("new", frag([]))])
    assert loe.null() and loe.anchor == anchor_from_block(imm[1])
    assert dict(suffixes)["new"] == frag([], anchor_from_block(imm[1]))
    assert len(dict(suffixes)["a"]) == 2


def test_no_candidates_give_an_empty_loe_at_the_immutable_tip() -> None:
    """No peers: the common prefix of nothing (U:275-276)."""
    imm = chain([1])
    cur = frag([], anchor_from_block(imm[0]))
    loe, suffixes = shared_candidate_prefix(cur, [])
    assert loe == frag([], anchor_from_block(imm[0])) and suffixes == []


# ---------------------------------------------------------------------------
# densityDisconnect (G:377-501)
# ---------------------------------------------------------------------------


def test_note_chain_disagreement_example() -> None:
    """Note [Chain disagreement] (G:503-524): k = 1, sgen = 2, two headers.

    The LoE tip is genesis, so the window is slots 0 and 1
    (``succWithOrigin Origin = 0``, G:498-501); peer2 sent headers at both.
    peer1 has sent no header past the intersection and does not idle. As the
    note says, peer2's density is 2 and peer1's upper bound is also 2, so
    guards 2 to 4 would disconnect peer1 (G:470-486); only guard 1 (G:467)
    keeps it. peer2 is not beaten either (peer1 offers no more than k and has
    density 0). Once peer1 idles it loses: ``lb1 = 2 >= lb0 = 0``.
    """
    peer2 = frag(chain([0, 1]))
    peers = {"peer1": state(frag([]), latest=ORIGIN), "peer2": state(peer2)}
    _, _, losing, bounds = run_gdd(2, K1, frag([]), peers)
    assert losing == []
    b1, b2 = bounds["peer1"], bounds["peer2"]
    assert (b1.lower_bound, b1.upper_bound, b1.has_block_after) == (0, 2, False)
    assert (b2.lower_bound, b2.upper_bound, b2.has_block_after, b2.offers_more_than_k) == (
        2,
        2,
        False,
        True,
    )
    peers["peer1"] = state(frag([]), latest=ORIGIN, idling=True)
    _, _, losing, _ = run_gdd(2, K1, frag([]), peers)
    assert losing == ["peer1"]


def bounds_of(sgen: int, k: SecurityParam, f: AnchoredFragment, **kw) -> DensityBounds:
    """``densityDisconnect`` for one peer whose suffix is ``f``, with the LoE fragment empty at genesis.

    Called directly: through ``sharedCandidatePrefix`` a lone peer's suffix
    would be empty (the LoE fragment is its whole candidate).
    """
    _, bounds = density_disconnect(sgen, k, {"p": state(f, **kw)}, [("p", f)], frag([]))
    return dict(bounds)["p"]


def test_density_bounds_fields() -> None:
    """Every ``DensityBounds`` field for one peer (G:390-446).

    LoE tip at genesis, sgen = 10: the window is slots 0-9 and
    ``firstSlotAfterGenesisWindow`` = 10. A suffix at slots 2, 5, 9 with the
    latest slot 9: three headers known; the clipped head is 9, so
    ``unknownTrailingSlots = 10 - succ 9 = 0`` and ``upperBound = 3``. With the
    head at 7 instead, ``10 - 8 = 2`` slots may still hold headers:
    ``upperBound = 5``.
    """
    f = frag(chain([2, 5, 9]))
    assert bounds_of(10, SecurityParam(2), f) == DensityBounds(
        clipped_fragment=f.map_anchored_fragment(lambda h: h.hwt_header),
        offers_more_than_k=True,
        lower_bound=3,
        upper_bound=3,
        has_block_after=False,
        latest_slot=9,
        idling=False,
    )
    b = bounds_of(10, SecurityParam(3), frag(chain([2, 5, 7])))
    assert (b.lower_bound, b.upper_bound, b.offers_more_than_k) == (3, 5, False)


def test_latest_slot_past_the_window_counts_as_a_block_after() -> None:
    """``max (AF.headSlot candidateSuffix) latestSlot >= NotOrigin first`` (G:401-403).

    A header beyond the forecast horizon is in ``csLatestSlot`` but not yet in
    the candidate (Client.hs:1497-1503): it closes the window all the same.
    """
    b = bounds_of(10, K1, frag(chain([2, 5])), latest=12)
    assert (b.has_block_after, b.lower_bound, b.upper_bound) == (True, 2, 2)
    b = bounds_of(10, K1, frag(chain([2, 5])), latest=10)  # the first slot after: ``>=``
    assert b.has_block_after is True
    b = bounds_of(10, K1, frag(chain([2, 5])), latest=9)
    assert (b.has_block_after, b.upper_bound) == (False, 6)


def test_offers_more_than_k_is_strict_over_the_whole_suffix() -> None:
    """``totalBlockCount > unNonZero k`` (G:429-433): k headers are not enough."""
    f = frag(chain([1, 2, 30]))  # one header outside a 10-slot window still counts
    assert bounds_of(10, SecurityParam(3), f).offers_more_than_k is False
    assert bounds_of(10, SecurityParam(2), f).offers_more_than_k is True


def test_one_peer_is_never_disconnected() -> None:
    """Guard 2 (G:470) needs a second peer with a different oldest point."""
    f = frag(chain([5]))  # sparse, idling, complete
    _, _, losing, _ = run_gdd(10, K1, frag([]), {"p": state(f, latest=20, idling=True)})
    assert losing == []


def test_lagging_peer_on_the_same_chain_loses_only_when_idling() -> None:
    """A peer whose candidate is a prefix of another's has an empty suffix after the LoE.

    Its clipped fragment's oldest point is the LoE tip (``lastPoint`` of an
    empty fragment is its anchor, AF:346-347), which differs from the other
    peer's first header, so guard 2 (G:470) does not protect it. Not idling,
    guard 1 does (G:467). Idling, it loses: the other offers more than k and
    ``lb1 >= lb0 = 0`` (G:476-486).
    """
    full = chain([1, 2, 3, 4, 5, 6])
    peers = {"long": state(frag(full)), "short": state(frag(full[:2]))}
    loe, _, losing, _ = run_gdd(10, K1, frag([]), peers)
    assert [h.hwt_header.slot for h in loe.to_oldest_first()] == [1, 2]
    assert losing == []
    peers["short"] = state(frag(full[:2]), idling=True)
    _, _, losing, _ = run_gdd(10, K1, frag([]), peers)
    assert losing == ["short"]


def test_peers_with_no_header_in_the_window_are_not_compared() -> None:
    """Both clipped fragments empty: the same oldest point, the LoE tip (G:470).

    Both peers fork right after the LoE tip but their first headers are past
    the window: ``lb = ub = 0`` for both, both complete; guards 3 and 4 would
    hold, guard 2 does not.
    """
    a = frag(chain([12, 13], "a"))
    b = frag(chain([14], "b"))
    _, _, losing, bounds = run_gdd(10, K1, frag([]), {"a": state(a), "b": state(b)})
    assert [(x.lower_bound, x.upper_bound) for x in bounds.values()] == [(0, 0), (0, 0)]
    assert losing == []


def test_equal_complete_density_disconnects_both() -> None:
    """``lb1 >= ub0`` with ``>=`` (G:477-486): two disagreeing chains of equal density both lose."""
    a = frag(chain([1, 3, 12], "a"))
    b = frag(chain([2, 4, 11], "b"))
    _, _, losing, bounds = run_gdd(10, K1, frag([]), {"a": state(a), "b": state(b)})
    assert (bounds["a"].lower_bound, bounds["b"].lower_bound) == (2, 2)
    assert losing == ["a", "b"]


def test_sparser_chain_loses_and_the_denser_survives() -> None:
    """The adversary has 2 headers in the window, the honest peer 4 (G:448-496)."""
    honest = frag(chain([1, 2, 3, 4, 11], "h"))
    adv = frag(chain([5, 6, 12], "a"))
    _, _, losing, _ = run_gdd(10, K1, frag([]), {"honest": state(honest), "adv": state(adv)})
    assert losing == ["adv"]


def test_incomplete_peer_survives_unless_beaten_by_its_upper_bound() -> None:
    """Not idling, no block after: compared on ``ub0`` (G:486), and needs ``offersMoreThanK`` of peer1 (G:476)."""
    honest = frag(chain([1, 2, 3, 11], "h"))  # 3 in the window, complete
    adv = frag(chain([4], "a"))  # 1 known, may fill slots 5-9: ub = 1 + 5 = 6
    peers = {"honest": state(honest), "adv": state(adv)}
    _, _, losing, bounds = run_gdd(10, K1, frag([]), peers)
    assert (bounds["adv"].lower_bound, bounds["adv"].upper_bound) == (1, 6)
    assert losing == []
    peers["adv"] = state(adv, idling=True)  # idling: compared on lb0 = 1
    _, _, losing, _ = run_gdd(10, K1, frag([]), peers)
    assert losing == ["adv"]


def test_peer_without_headers_or_state_is_skipped_but_shapes_the_loe() -> None:
    """``SNothing`` and missing states are skipped (G:394-397), yet their candidates are in the LoE (G:234-236)."""
    honest = frag(chain([1, 2, 3, 11], "h"))
    adv = frag(chain([5], "a"))
    peers = {
        "honest": state(honest),
        "adv": state(adv, idling=True),
        "fresh": state(frag([]), latest=None),
    }
    loe, suffixes, losing, bounds = run_gdd(10, K1, frag([]), peers)
    assert loe.null()
    assert "fresh" not in bounds and losing == ["adv"]
    no_state = density_disconnect(10, K1, {"honest": peers["honest"]}, suffixes, loe)
    assert [p for p, _ in no_state[1]] == ["honest"] and no_state[0] == []


def test_losing_peers_keep_the_suffix_order_without_duplicates() -> None:
    """``nubOrd`` keeps first occurrences, in ``densityBounds`` order (G:448-450)."""
    honest = frag(chain([1, 2, 3, 4, 11], "h"))
    adv1 = frag(chain([6, 12], "x"))
    adv2 = frag(chain([7, 13], "y"))
    peers = {"z-adv": state(adv2), "honest": state(honest), "a-adv": state(adv1)}
    _, _, losing, _ = run_gdd(10, K1, frag([]), peers)
    assert losing == ["z-adv", "a-adv"]


def test_window_starts_after_the_loe_tip() -> None:
    """``firstSlotAfterGenesisWindow = succWithOrigin (headSlot loeFrag) + sgen`` (G:498-501).

    Shared prefix up to slot 10; window slots 11-15 (sgen 5). The honest fork
    fills 11-15, the adversary only 14 and 15, then both go past the window.
    """
    trunk = chain(list(range(1, 11)))
    honest = frag(chain([11, 12, 13, 14, 15, 16], "h", trunk))
    adv = frag(chain([14, 15, 17], "a", trunk))
    loe, _, losing, bounds = run_gdd(
        5, SecurityParam(2), frag([]), {"h": state(honest), "a": state(adv)}
    )
    assert loe.head_slot() == 10
    assert (bounds["h"].lower_bound, bounds["a"].lower_bound) == (5, 2)
    assert losing == ["a"]


# ---------------------------------------------------------------------------
# prop_densityDisconnectStatic's statement on vibe's own generator
# ---------------------------------------------------------------------------


@st.composite
def _static_case(draw):
    """Honest headers at every slot from 0; forks after ``f`` shared headers.

    With ``f`` shared headers the LoE tip is slot ``f - 1`` (genesis when
    ``f = 0``), so the window is slots ``f`` to ``f + sgen - 1``
    (``succWithOrigin``, G:498-501). Each fork leaves at least one of them
    empty and has headers past the window.
    """
    k = draw(st.integers(1, 4))
    sgen = draw(st.integers(k + 1, 12))
    fork = draw(st.integers(0, 6))  # the earliest fork: the LoE tip
    trunk_len = fork + sgen + draw(st.integers(1, 6))
    trunk = chain(list(range(trunk_len)))
    honest = frag(trunk)
    advs = {}
    n = draw(st.integers(1, 3))
    for i in range(n):
        f = fork if i == 0 else draw(st.integers(fork, fork + 3))
        window = list(range(f, f + sgen))
        keep = draw(st.lists(st.sampled_from(window), unique=True, max_size=sgen - 1))
        tail = draw(st.integers(1, 3))
        slots = sorted(keep) + [f + sgen - 1 + j for j in range(1, tail + 1)]
        advs[f"adv{i}"] = frag(chain(slots, f"a{i}", trunk[:f]))
    return k, sgen, honest, advs


@settings(max_examples=200, deadline=None, derandomize=True)
@given(_static_case())
def test_static_candidates_disconnect_someone_never_the_honest_peer(case) -> None:
    """``prop_densityDisconnectStatic`` (DensityDisconnect.hs:225-240) on a vibe generator.

    Haskell's generator (``genChains``) builds an honest chain denser than
    every fork in every Genesis window. Here the honest chain fills every slot
    and each fork misses at least one slot of the window after its fork point
    and goes past it. With static candidates (latest slot = head, not
    idling), the GDD must disconnect some peer and never the honest one.
    """
    k, sgen, honest, advs = case
    peers = {"honest": state(honest)} | {p: state(f) for p, f in advs.items()}
    _, _, losing, _ = run_gdd(sgen, SecurityParam(k), frag([]), peers)
    assert losing, "it should disconnect some node"
    assert "honest" not in losing
