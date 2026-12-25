"""The Praos block-fetch decision against Haskell's properties and code paths.

Haskell (ouroboros-network f4bf3dd0 = 2.1.1.0, ``vendor/ouroboros-network``):

* ``prop_comparePeerGSV`` and ``prop_comparePeerGSVEq``
  (ouroboros-network/tests/lib/Test/Ouroboros/Network/BlockFetch.hs:992-1011),
  over the ``PeerGSVT`` generator (:975-990): ``Delay`` G in and out at size
  1000, ``ballisticGSV g 2e-6 (degenerateDistribution 0)``, ``Time 0``.
  ``Delay`` is ``genDelayWithPrecision 10``
  (ouroboros-network/tests-lib/lib/Test/Ouroboros/Network/Utils.hs:90-101):
  ``b <- choose (1, 10); a <- choose (0, n * b); fromRational (a % b)``, and
  ``fromRational`` on ``Pico`` floors.
* Every guard of ``fetchRequestDecision``
  (ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision.hs:1044-1135),
  ``selectBlocksUpToLimits`` (:1144-1186), the stage filters (:405-729),
  ``probabilityBand`` (:888-892) and the DeltaQ helpers
  (ouroboros-network/lib/Ouroboros/Network/BlockFetch/DeltaQ.hs:38-182),
  transcribed case by case with the line they come from.
* ``readFetchModeDefault``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs:86-129)
  and ``mkReadFetchMode``
  (cardano-diffusion/api/lib/Cardano/Network/FetchMode.hs:19-32).
* ``compareAnchoredFragments`` and ``preferAnchoredCandidate``
  (ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/AnchoredFragment.hs:101-149, :167-213).

The full pipeline is checked against Haskell's own ``fetchDecisions`` by
``tests/conformance/network/test_fetch_decision_vectors.py``.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from vibe.cardano.consensus.miniprotocol.blockfetch.client_interface import (
    PraosChainComparison,
    praos_fetch_mode,
    read_fetch_mode_default,
)
from vibe.cardano.consensus.protocol.abstract import (
    Comparing,
    Longer,
    SelectView,
    ShouldNotSwitch,
    ShouldSwitch,
    compare_select_view,
    prefer_candidate_select_view,
)
from vibe.cardano.consensus.protocol.praos_common import (
    PRAOS_CHAIN_ORDER,
    UNRESTRICTED_VRF_TIEBREAKER,
    PraosTiebreakerView,
    compare_tiebreaker_views,
)
from vibe.cardano.consensus.util.anchored_fragment import (
    compare_anchored_fragments,
    prefer_anchored_candidate,
)
from vibe.cardano.ledger.core.keys import VKey
from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import NO_MAX_SLOT_NO, ORIGIN, HeaderFields, MaxSlotNo, Point
from vibe.cardano.network.blockfetch.consensus_interface import (
    GENESIS_FETCH_MODE,
    LedgerStateJudgement,
    PraosFetchMode,
    requires_bootstrap_peers,
)
from vibe.cardano.network.blockfetch_client_state import (
    INITIAL_PEER_FETCH_IN_FLIGHT,
    PEER_FETCH_STATUS_ABERRANT,
    PEER_FETCH_STATUS_BUSY,
    PEER_FETCH_STATUS_SHUTDOWN,
    PEER_FETCH_STATUS_STARTING,
    FetchRequest,
    IsIdle,
    PeerFetchInFlight,
    PeerFetchInFlightLimits,
    PeerFetchStatusReady,
)
from vibe.cardano.network.blockfetch_decision import (
    FetchDeclineAlreadyFetched,
    FetchDeclineBytesInFlightLimit,
    FetchDeclineChainIntersectionTooDeep,
    FetchDeclineChainNotPlausible,
    FetchDeclineConcurrencyLimit,
    FetchDeclineInFlightOtherPeer,
    FetchDeclineInFlightThisPeer,
    FetchDeclinePeerBusy,
    FetchDeclinePeerShutdown,
    FetchDeclinePeerSlow,
    FetchDeclinePeerStarting,
    FetchDeclineReqsInFlightLimit,
    ProbabilityBand,
    calculate_peer_fetch_in_flight_limits,
    compare_peer_gsv,
    compare_peer_gsv_prime,
    default_fetch_decision_policy,
    estimate_expected_response_duration,
    estimate_response_deadline_probability,
    fetch_request_decision,
    fetch_request_decisions,
    filter_not_already_fetched,
    filter_not_already_in_flight_with_other_peers,
    filter_not_already_in_flight_with_peer,
    filter_plausible_candidates,
    filter_with_max_slot_no,
    hash_with_salt,
    probability_band,
    select_blocks_up_to_limits,
    select_fork_suffixes,
)
from vibe.cardano.network.peer_gsv import GSV, PICO, PeerGSV

MS = 10**9


# ---------------------------------------------------------------------------
# A test header: hash, slot, block number, size and a Praos tiebreaker view
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Hdr:
    hash: int
    slot: int
    block_no: int
    size: int = 1000
    issuer: int = 1
    issue_no: int = 0
    vrf: int = 0

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(slot=self.slot, block_no=self.block_no, hash=self.hash)


def select_view(h: Hdr) -> SelectView[PraosTiebreakerView]:
    return SelectView(
        sv_block_no=h.block_no,
        sv_tiebreaker_view=PraosTiebreakerView(
            ptv_slot_no=h.slot,
            ptv_issuer=VKey(h.issuer.to_bytes(32, "big")),
            ptv_issue_no=h.issue_no,
            ptv_tie_break_vrf=h.vrf.to_bytes(64, "big"),
        ),
    )


COMPARISON = PraosChainComparison(
    select_view=select_view,
    tiebreaker_order=PRAOS_CHAIN_ORDER,
    chain_order_config=UNRESTRICTED_VRF_TIEBREAKER,
    compare_tiebreaker=compare_tiebreaker_views,
)


def chain(n: int, first_hash: int = 100, start_slot: int = 1, size: int = 1000) -> list[Hdr]:
    return [Hdr(first_hash + i, start_slot + i, i, size) for i in range(n)]


def frag(anchor: Hdr | None, hdrs: list[Hdr]) -> AnchoredFragment[Hdr]:
    a = AnchorGenesis() if anchor is None else Anchor(anchor.slot, anchor.hash, anchor.block_no)
    return AnchoredFragment(a, hdrs)


def size_of(h: Hdr) -> int:
    return h.size


POLICY = default_fetch_decision_policy(salt=7, block_fetch_size=size_of)


def gsv(g_ms: int, s: int = 2 * 10**6, v: int = 0) -> PeerGSV:
    x = GSV(g=g_ms * MS, s=s, v=v)
    return PeerGSV(sample_time=0, outbound=x, inbound=x)


# ---------------------------------------------------------------------------
# prop_comparePeerGSV / prop_comparePeerGSVEq (BlockFetch.hs:992-1011)
# ---------------------------------------------------------------------------


@st.composite
def delays(draw: st.DrawFn) -> int:
    """``Delay`` at size 1000 (Utils.hs:90-101), as picoseconds (``fromRational`` floors)."""
    b = draw(st.integers(1, 10))
    a = draw(st.integers(0, 1000 * b))
    return (a * PICO) // b


@st.composite
def peer_gsvts(draw: st.DrawFn) -> PeerGSV:
    """``instance Arbitrary PeerGSVT`` (BlockFetch.hs:978-983)."""
    g_in = draw(delays())
    g_out = draw(delays())
    return PeerGSV(
        sample_time=0,
        outbound=GSV(g=g_out, s=2 * 10**6, v=0),
        inbound=GSV(g=g_in, s=2 * 10**6, v=0),
    )


INTS = st.integers(-(2**63), 2**63 - 1)


@settings(max_examples=500, deadline=None)
@given(INTS, INTS, INTS, peer_gsvts(), peer_gsvts(), st.booleans(), st.booleans())
def test_prop_compare_peer_gsv_antisymmetric(
    salt: int, pa: int, pb: int, a: PeerGSV, b: PeerGSV, a_active: bool, b_active: bool
) -> None:
    """Haskell's prop_comparePeerGSV (BlockFetch.hs:992-1005): swapping the arguments flips the order."""
    peer_set = {p for p, act in ((pa, a_active), (pb, b_active)) if act}
    ab = compare_peer_gsv(frozenset(peer_set), salt, (a, pa), (b, pb))
    ba = compare_peer_gsv(frozenset(peer_set), salt, (b, pb), (a, pa))
    assert ba == -ab


@settings(max_examples=300, deadline=None)
@given(INTS, INTS, peer_gsvts(), st.booleans())
def test_prop_compare_peer_gsv_eq(salt: int, p: int, a: PeerGSV, a_active: bool) -> None:
    """Haskell's prop_comparePeerGSVEq (BlockFetch.hs:1007-1011): a peer equals itself."""
    peer_set = frozenset({p}) if a_active else frozenset()
    assert compare_peer_gsv(peer_set, salt, (a, p), (a, p)) == 0


def test_compare_peer_gsv_active_advantage_and_band() -> None:
    """Haskell's comparePeerGSV (DeltaQ.hs:38-67): active G counts 0.8 times; within 5%, the salted hash."""
    a, b = gsv(100), gsv(90)
    # 200 ms vs 180 ms: 10% apart, the lower G first.
    assert compare_peer_gsv_prime(0, (a, 1), (b, 2)) == 1
    # a active: 160 ms vs 180 ms, more than 5% apart: a first.
    assert compare_peer_gsv(frozenset({1}), 0, (a, 1), (b, 2)) == -1
    # 200 ms vs 196 ms: 2% apart, so the hashes of the peers decide.
    c = gsv(98)
    want = (hash_with_salt(5, 1) > hash_with_salt(5, 2)) - (
        hash_with_salt(5, 1) < hash_with_salt(5, 2)
    )
    assert compare_peer_gsv_prime(5, (a, 1), (c, 2)) == want


def test_hash_with_salt_needs_an_int_peer() -> None:
    """Only hashable's ``Int`` instance is ported; another peer type needs its own."""
    with pytest.raises(TypeError):
        hash_with_salt(0, "peer")


def test_hash_with_salt_is_a_signed_int() -> None:
    """``hashInt`` returns ``fromIntegral`` of a ``Word``: an ``Int`` in [-2^63, 2^63)."""
    for s, x in ((0, 0), (1, -1), (-(2**63), 2**63 - 1), (12345, 678)):
        h = hash_with_salt(s, x)
        assert -(2**63) <= h < 2**63


# ---------------------------------------------------------------------------
# DeltaQ helpers (DeltaQ.hs:82-182)
# ---------------------------------------------------------------------------


def test_in_flight_limits_minimum() -> None:
    """Haskell's calculatePeerFetchInFlightLimits (DeltaQ.hs:82-138): low is at least 3 * 64 KiB."""
    lim = calculate_peer_fetch_in_flight_limits(gsv(10))
    # (10 + 10 + 20) ms / 2e-6 s per byte = 20000 bytes < 196608.
    assert lim == PeerFetchInFlightLimits(
        in_flight_bytes_high_watermark=2 * 196608, in_flight_bytes_low_watermark=196608
    )


def test_in_flight_limits_bandwidth_delay_product() -> None:
    """In Haskell, low = ceiling ((g_out + g_in + 0.02) / s_in 1); high = 2 * low."""
    lim = calculate_peer_fetch_in_flight_limits(gsv(500))
    # (0.5 + 0.5 + 0.02) s / 2e-6 s = 510000 bytes.
    assert lim.in_flight_bytes_low_watermark == 510_000
    assert lim.in_flight_bytes_high_watermark == 1_020_000
    # A slope that does not divide: ceiling, after Pico's floor division.
    odd = PeerGSV(0, GSV(g=0, s=3 * 10**6, v=0), GSV(g=PICO, s=3 * 10**6, v=0))
    # (1.02 s / 3e-6 s) = 340000 exactly; and with s = 7e-6: 145714.28... -> 145715 -> min.
    assert calculate_peer_fetch_in_flight_limits(odd).in_flight_bytes_low_watermark == 340_000
    odd7 = PeerGSV(0, GSV(g=0, s=7 * 10**5, v=0), GSV(g=PICO, s=7 * 10**5, v=0))
    # 1.02 / 7e-7 = 1457142.857... -> 1457143.
    assert calculate_peer_fetch_in_flight_limits(odd7).in_flight_bytes_low_watermark == 1_457_143


def test_in_flight_limits_word32_wrap() -> None:
    """``ceiling`` to ``SizeInBytes`` (``Word32``) and ``* 2`` wrap modulo 2^32."""
    slow = PeerGSV(0, GSV(g=0, s=1, v=0), GSV(g=PICO, s=1, v=0))
    # (1.02 s) / 1 ps = 1.02e12 bytes; mod 2^32.
    low = (1_020_000_000_000) % 2**32
    lim = calculate_peer_fetch_in_flight_limits(slow)
    assert lim.in_flight_bytes_low_watermark == max(196608, low)
    assert lim.in_flight_bytes_high_watermark == (2 * max(196608, low)) % 2**32


def test_response_estimates() -> None:
    """Haskell's estimateExpectedResponseDuration / estimateResponseDeadlineProbability (DeltaQ.hs:148-182).

    ``gsvTrailingEdgeArrive outbound 100 <> gsvTrailingEdgeArrive inbound
    (inflight + requested)``; the probability of a degenerate distribution is
    1 or 0 (DeltaQ.hs:85-90 of the network library: ``t < deadline``).
    """
    p = gsv(500)
    t = estimate_expected_response_duration(p, 100_000, 400_000)
    # 0.5 + 100 * 2e-6 + 0.5 + 500000 * 2e-6 = 2.0002 s.
    assert t == 500 * MS + 200 * 10**6 + 500 * MS + PICO
    assert estimate_response_deadline_probability(p, 100_000, 400_000, 2 * PICO) == 0.0
    assert estimate_response_deadline_probability(p, 0, 0, 2 * PICO) == 1.0
    # respSize is Word32: 2^32 - 1 + 2 wraps to 1.
    assert estimate_expected_response_duration(p, 2**32 - 1, 2) == (
        500 * MS + 200 * 10**6 + 500 * MS + 2 * 10**6
    )


@pytest.mark.parametrize(
    ("p", "band"),
    [
        (1.0, ProbabilityBand.PROBABILITY_HIGH),
        (0.981, ProbabilityBand.PROBABILITY_HIGH),
        (0.98, ProbabilityBand.PROBABILITY_MODERATE),
        (0.76, ProbabilityBand.PROBABILITY_MODERATE),
        (0.75, ProbabilityBand.PROBABILITY_LOW),
        (0.0, ProbabilityBand.PROBABILITY_LOW),
    ],
)
def test_probability_band(p: float, band: ProbabilityBand) -> None:
    """Haskell's probabilityBand (Decision.hs:888-892): strict ``>`` at 0.98 and 0.75."""
    assert probability_band(p) is band


def test_default_policy() -> None:
    """Haskell's defaultBlockFetchConfiguration (Configuration.hs:89-99) via blockFetchLogic (BlockFetch.hs:219-232)."""
    assert POLICY.max_in_flight_reqs_per_peer == 100  # blockFetchPipeliningMax, NodeToNode.hs:222
    assert POLICY.max_concurrency_bulk_sync == 1
    assert POLICY.max_concurrency_deadline == 1
    assert POLICY.decision_loop_interval_genesis == 40 * MS
    assert POLICY.decision_loop_interval_praos == 10 * MS
    assert POLICY.bulk_sync_grace_period == 10 * PICO
    assert POLICY.peer_salt == 7


# ---------------------------------------------------------------------------
# fetchRequestDecision guards (Decision.hs:1044-1135)
# ---------------------------------------------------------------------------

LIMITS = PeerFetchInFlightLimits(
    in_flight_bytes_high_watermark=2000, in_flight_bytes_low_watermark=1000
)
READY = PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)
FRAGS = [frag(None, chain(3))]
BULK = PraosFetchMode.FetchModeBulkSync
DEADLINE = PraosFetchMode.FetchModeDeadline


def inflight(reqs: int = 0, nbytes: int = 0) -> PeerFetchInFlight:
    return PeerFetchInFlight(reqs, nbytes, frozenset(), NO_MAX_SLOT_NO)


def decide(status=READY, reqs=0, nbytes=0, n=0, mode=BULK, frags=FRAGS):
    return fetch_request_decision(POLICY, mode, n, LIMITS, inflight(reqs, nbytes), status, frags)


def test_guard_left_passes_through() -> None:
    """``Left decline`` stays (Decision.hs:1056-1057)."""
    assert decide(frags=FetchDeclineAlreadyFetched()) == FetchDeclineAlreadyFetched()


@pytest.mark.parametrize(
    ("status", "decline"),
    [
        (PEER_FETCH_STATUS_SHUTDOWN, FetchDeclinePeerShutdown()),
        (PEER_FETCH_STATUS_STARTING, FetchDeclinePeerStarting()),
        (PEER_FETCH_STATUS_ABERRANT, FetchDeclinePeerSlow()),
    ],
)
def test_guard_status(status, decline) -> None:
    """Shutdown, Starting, Aberrant (Decision.hs:1059-1066), before any limit."""
    assert decide(status=status, reqs=500, nbytes=10**6, n=9) == decline


def test_guard_reqs_limit_before_bytes() -> None:
    """The guard reqs >= maxInFlightReqsPerPeer (Decision.hs:1087-1089) comes before the bytes check."""
    assert decide(reqs=100, nbytes=5000) == FetchDeclineReqsInFlightLimit(100)


def test_guard_bytes_limit_before_busy() -> None:
    """The guard bytes >= high (Decision.hs:1091-1095) comes before PeerBusy."""
    got = decide(status=PEER_FETCH_STATUS_BUSY, reqs=1, nbytes=2000)
    assert got == FetchDeclineBytesInFlightLimit(2000, 1000, 2000)


def test_guard_busy() -> None:
    """PeerFetchStatusBusy (Decision.hs:1100-1104)."""
    got = decide(status=PEER_FETCH_STATUS_BUSY, reqs=1, nbytes=1500)
    assert got == FetchDeclinePeerBusy(1500, 1000, 2000)


def test_guard_concurrency() -> None:
    """The guards: n > max (Decision.hs:1107-1112); idle and n == max (:1115-1121); else select."""
    assert decide(n=2, reqs=1) == FetchDeclineConcurrencyLimit(BULK, 1)
    assert decide(n=1, reqs=0, mode=DEADLINE) == FetchDeclineConcurrencyLimit(DEADLINE, 1)
    got = decide(n=1, reqs=1)
    assert isinstance(got, FetchRequest)
    assert isinstance(decide(n=0, reqs=0), FetchRequest)


def test_limits_are_lazy() -> None:
    """``calculatePeerFetchInFlightLimits gsvs`` is passed lazily (Decision.hs:962): a
    zero inbound slope only divides by zero once the limits are needed.
    """
    zero = PeerGSV(0, GSV(g=0, s=0, v=0), GSV(g=0, s=0, v=0))
    peers = [
        (FetchDeclineAlreadyFetched(), READY, INITIAL_PEER_FETCH_IN_FLIGHT, zero, 1, "a"),
        (FRAGS, PEER_FETCH_STATUS_SHUTDOWN, INITIAL_PEER_FETCH_IN_FLIGHT, zero, 2, "b"),
    ]
    out = fetch_request_decisions(POLICY, BULK, peers)
    assert [d for d, _ in out] == [FetchDeclineAlreadyFetched(), FetchDeclinePeerShutdown()]
    with pytest.raises(ZeroDivisionError):
        fetch_request_decisions(
            POLICY, BULK, [(FRAGS, READY, INITIAL_PEER_FETCH_IN_FLIGHT, zero, 3, "c")]
        )


# ---------------------------------------------------------------------------
# selectBlocksUpToLimits (Decision.hs:1144-1186)
# ---------------------------------------------------------------------------


def test_select_takes_the_block_that_crosses_the_limit() -> None:
    """Haskell's goFrag adds the block, then stops if ``nbytes' >= maxbytes`` (Decision.hs:1179-1183)."""
    hs = chain(5, size=400)
    got = select_blocks_up_to_limits(size_of, 0, 100, 0, 1000, [frag(None, hs)])
    assert [h.hash for h in got.fragments[0].to_oldest_first()] == [100, 101, 102]
    assert len(got.fragments) == 1


def test_select_one_request_per_fragment() -> None:
    """Haskell's goFrags stops before ``nreqs + 1 > maxreqs`` (Decision.hs:1166-1168)."""
    a, b, c = chain(1, 100, 1), chain(1, 200, 10), chain(1, 300, 20)
    frs = [frag(None, a), frag(None, b), frag(None, c)]
    got = select_blocks_up_to_limits(size_of, 98, 100, 0, 10**6, frs)
    assert [f.to_oldest_first() for f in got.fragments] == [a, b]


def test_select_byte_sum_is_word32() -> None:
    """``nbytes + blockFetchSize b`` is ``SizeInBytes`` (``Word32``) and wraps."""
    hs = chain(2, size=10)
    got = select_blocks_up_to_limits(size_of, 0, 100, 2**32 - 5, 2**32 - 1, [frag(None, hs)])
    # 2^32 - 5 + 10 wraps to 5 < max: both blocks are taken.
    assert len(got.fragments[0].to_oldest_first()) == 2


def test_select_keeps_the_anchor() -> None:
    """``AF.Empty (AF.anchor c)`` then ``:>`` (Decision.hs:1168, :1178-1181)."""
    base = chain(4)
    got = select_blocks_up_to_limits(size_of, 0, 100, 0, 1, [frag(base[1], base[2:])])
    assert got.fragments[0].anchor == Anchor(base[1].slot, base[1].hash, base[1].block_no)
    assert got.fragments[0].to_oldest_first() == [base[2]]


# ---------------------------------------------------------------------------
# The stage filters (Decision.hs:405-729)
# ---------------------------------------------------------------------------


def test_filter_with_max_slot_no_stops_testing_past_the_max() -> None:
    """Haskell's filterWithMaxSlotNo (Decision.hs:722-729): past ``maxSlotNo`` every block is kept."""
    hs = chain(6)  # slots 1..6
    drop_all = filter_with_max_slot_no(lambda _: False, MaxSlotNo(slot=3), frag(None, hs))
    assert [f.to_oldest_first() for f in drop_all] == [hs[3:]]
    # NoMaxSlotNo: every slot is past it, so nothing is tested and all is kept.
    keep_all = filter_with_max_slot_no(lambda _: False, NO_MAX_SLOT_NO, frag(None, hs))
    assert [f.to_oldest_first() for f in keep_all] == [hs]
    # Below the max, kept runs split around dropped blocks.
    odd = filter_with_max_slot_no(lambda h: h.slot % 2 == 1, MaxSlotNo(slot=6), frag(None, hs))
    assert [f.to_oldest_first() for f in odd] == [[hs[0]], [hs[2]], [hs[4]]]


def test_plausible_and_fork_suffix() -> None:
    """Haskell's filterPlausibleCandidates (Decision.hs:405-417) and selectForkSuffixes (:524-558)."""
    ours = chain(5)
    longer = [*ours, Hdr(500, 6, 5), Hdr(501, 7, 6)]
    fork = [*ours[:2], Hdr(600, 3, 2), Hdr(601, 4, 3), Hdr(602, 5, 4), Hdr(603, 9, 5)]
    shorter = ours[:3]
    cur = frag(None, ours)
    s1 = filter_plausible_candidates(
        COMPARISON.plausible_candidate_chain,
        cur,
        [(frag(None, longer), "l"), (frag(None, fork), "f"), (frag(None, shorter), "s")],
    )
    assert s1[2][0] == FetchDeclineChainNotPlausible()
    s2 = select_fork_suffixes(cur, s1)
    assert s2[0][0].suffix.to_oldest_first() == longer[5:]
    assert s2[0][0].full_candidate.to_oldest_first() == longer
    assert s2[1][0].suffix.to_oldest_first() == fork[2:]
    assert s2[1][0].suffix.anchor == Anchor(ours[1].slot, ours[1].hash, ours[1].block_no)
    assert s2[2][0] == FetchDeclineChainNotPlausible()


def test_fork_suffix_too_deep() -> None:
    """Haskell's chainForkSuffix is Nothing without an intersection (Decision.hs:524-544)."""
    ours = chain(5)
    other = [Hdr(900 + i, 1 + i, i) for i in range(7)]
    got = select_fork_suffixes(frag(ours[1], ours[2:]), [(frag(None, other), "x")])
    assert got[0][0] == FetchDeclineChainIntersectionTooDeep()


def test_not_already_fetched_and_in_flight() -> None:
    """Haskell's filterNotAlreadyFetched (:599-618), ...WithPeer (:621-640), ...WithOtherPeers (:651-692)."""
    ours = chain(2)
    cand = [*ours, *[Hdr(700 + i, 10 + i, 2 + i) for i in range(4)]]
    cur = frag(None, ours)
    suffixes = select_fork_suffixes(cur, [(frag(None, cand), "p")])
    fetched_pts = {Point(10, 700)}
    s3 = filter_not_already_fetched(lambda p: p in fetched_pts, MaxSlotNo(slot=10), suffixes)
    _, frs = s3[0][0]
    assert [f.to_oldest_first() for f in frs] == [cand[3:]]
    every = {Point(h.slot, h.hash) for h in cand}
    s3b = filter_not_already_fetched(lambda p: p in every, MaxSlotNo(slot=13), suffixes)
    assert s3b[0][0] == FetchDeclineAlreadyFetched()
    infl = PeerFetchInFlight(1, 0, frozenset({Point(12, 702)}), MaxSlotNo(slot=12))
    s4 = filter_not_already_in_flight_with_peer([(s3[0][0], infl, "p")])
    _, frs4 = s4[0][0]
    assert [f.to_oldest_first() for f in frs4] == [[cand[3]], [cand[5]]]
    all_in = PeerFetchInFlight(
        1, 0, frozenset(Point(h.slot, h.hash) for h in cand[3:]), MaxSlotNo(slot=13)
    )
    assert filter_not_already_in_flight_with_peer([(s3[0][0], all_in, "p")])[0][0] == (
        FetchDeclineInFlightThisPeer()
    )
    # Other peers: deadline keeps everything; bulk drops what live peers have in flight
    # (not an aberrant peer's, but its max slot still counts).
    frs6 = [frag(cand[2], cand[3:])]
    other = PeerFetchInFlight(1, 0, frozenset({Point(11, 701)}), MaxSlotNo(slot=11))
    rows = [
        (frs6, READY, INITIAL_PEER_FETCH_IN_FLIGHT, "me"),
        (FetchDeclineAlreadyFetched(), READY, other, "o"),
    ]
    assert filter_not_already_in_flight_with_other_peers(DEADLINE, rows)[0][0] == frs6
    bulk = filter_not_already_in_flight_with_other_peers(BULK, rows)[0][0]
    assert [f.to_oldest_first() for f in bulk] == [cand[4:]]
    rows_ab = [rows[0], (FetchDeclineAlreadyFetched(), PEER_FETCH_STATUS_ABERRANT, other, "o")]
    bulk_ab = filter_not_already_in_flight_with_other_peers(BULK, rows_ab)[0][0]
    assert [f.to_oldest_first() for f in bulk_ab] == [cand[3:]]
    every_other = PeerFetchInFlight(
        1, 0, frozenset(Point(h.slot, h.hash) for h in cand[3:]), MaxSlotNo(slot=13)
    )
    rows_all = [rows[0], (FetchDeclineAlreadyFetched(), READY, every_other, "o")]
    assert filter_not_already_in_flight_with_other_peers(BULK, rows_all)[0][0] == (
        FetchDeclineInFlightOtherPeer()
    )


def test_bulk_round_does_not_fetch_twice() -> None:
    """Haskell's fetchRequestDecisions in bulk sync (Decision.hs:967-1008): a block given to an earlier
    peer this round is declined (FetchDeclineInFlightOtherPeer) for a later one; and
    the preferred peer by comparePeerGSV skips the concurrency limit.
    """
    hs = chain(3)
    frs = [frag(None, hs)]
    policy = default_fetch_decision_policy(salt=0, block_fetch_size=size_of)
    rows = [
        (frs, READY, INITIAL_PEER_FETCH_IN_FLIGHT, gsv(10), 1, "fast"),
        (frs, READY, INITIAL_PEER_FETCH_IN_FLIGHT, gsv(300), 2, "slow"),
    ]
    out = fetch_request_decisions(policy, BULK, rows)
    assert isinstance(out[0][0], FetchRequest)
    assert out[1][0] == FetchDeclineInFlightOtherPeer()
    out_d = fetch_request_decisions(policy, DEADLINE, rows)
    assert isinstance(out_d[0][0], FetchRequest)
    # deadline: no round filter; the second, idle peer is at the concurrency limit.
    assert out_d[1][0] == FetchDeclineConcurrencyLimit(DEADLINE, 1)
    # The preferred (fastest) peer passes n = 0 even when listed second, so
    # both get a request: the slow one first (n = 0 < 1), then the fast one.
    out_r = fetch_request_decisions(policy, DEADLINE, rows[::-1])
    assert isinstance(out_r[0][0], FetchRequest)
    assert isinstance(out_r[1][0], FetchRequest)


# ---------------------------------------------------------------------------
# readFetchModeDefault (ClientInterface.hs:86-129) and mkReadFetchMode
# ---------------------------------------------------------------------------


def test_praos_fetch_mode() -> None:
    """Haskell's praosFetchMode (ClientInterface.hs:102-129): deadline when fewer than 1000 slots behind."""
    assert praos_fetch_mode(False, 1999, 1000) is DEADLINE
    assert praos_fetch_mode(False, 2000, 1000) is BULK
    assert praos_fetch_mode(False, 998, ORIGIN) is DEADLINE  # curSlot + 1 = 999
    assert praos_fetch_mode(False, 999, ORIGIN) is BULK
    assert praos_fetch_mode(False, None, 5) is BULK  # CurrentSlotUnknown
    assert praos_fetch_mode(True, 5, 5) is BULK  # bootstrap peers required
    # A head after the current slot: Word64 subtraction wraps, so bulk sync.
    assert praos_fetch_mode(False, 5, 6) is BULK


def test_read_fetch_mode_default() -> None:
    """Haskell's mkReadFetchMode (FetchMode.hs:19-32) and requiresBootstrapPeers (Bootstrap.hs:31-46)."""
    yes, old = LedgerStateJudgement.YOUNG_ENOUGH, LedgerStateJudgement.TOO_OLD
    assert read_fetch_mode_default(True, None, 0, True, yes) is DEADLINE
    assert read_fetch_mode_default(True, 10, 9, False, old) is GENESIS_FETCH_MODE
    assert read_fetch_mode_default(False, 10, 9, True, yes) is DEADLINE
    assert read_fetch_mode_default(False, 10, 9, True, old) is BULK
    assert read_fetch_mode_default(False, 10, 9, False, old) is DEADLINE
    assert requires_bootstrap_peers(True, old) and not requires_bootstrap_peers(True, yes)
    assert not requires_bootstrap_peers(False, old)


# ---------------------------------------------------------------------------
# compareAnchoredFragments / preferAnchoredCandidate (Util/AnchoredFragment.hs)
# ---------------------------------------------------------------------------


def _cmp_sv(a, b):
    return compare_select_view(compare_tiebreaker_views, a, b)


def _prefer(a, b):
    return prefer_candidate_select_view(PRAOS_CHAIN_ORDER, UNRESTRICTED_VRF_TIEBREAKER, a, b)


def test_compare_anchored_fragments_cases() -> None:
    """Haskell's compareAnchoredFragments (Util/AnchoredFragment.hs:101-149), empty Peras snapshot."""
    hs = chain(4)
    empty_g = frag(None, [])
    assert compare_anchored_fragments(select_view, _cmp_sv, empty_g, frag(None, [])) == 0
    at3 = frag(hs[2], [])
    # frag1 empty: EQ iff frag2's tip is frag1's anchor, else LT.
    assert compare_anchored_fragments(select_view, _cmp_sv, at3, frag(None, hs[:3])) == 0
    assert compare_anchored_fragments(select_view, _cmp_sv, at3, frag(None, hs)) == -1
    assert compare_anchored_fragments(select_view, _cmp_sv, frag(None, hs), at3) == 1
    assert compare_anchored_fragments(select_view, _cmp_sv, frag(None, hs[:3]), at3) == 0
    # Both non-empty: the tips' select views (block number first).
    assert (
        compare_anchored_fragments(select_view, _cmp_sv, frag(None, hs[:2]), frag(None, hs)) == -1
    )


def test_prefer_anchored_candidate_cases() -> None:
    """Haskell's preferAnchoredCandidate (Util/AnchoredFragment.hs:167-213), empty Peras snapshot."""
    hs = chain(4)
    e = frag(None, [])
    assert prefer_anchored_candidate(select_view, _prefer, e, frag(None, [])) == ShouldNotSwitch(0)
    assert prefer_anchored_candidate(select_view, _prefer, frag(None, hs), e) == ShouldNotSwitch(1)
    ours = frag(hs[3], [])
    assert prefer_anchored_candidate(select_view, _prefer, ours, frag(None, hs)) == (
        ShouldNotSwitch(0)
    )
    got = prefer_anchored_candidate(select_view, _prefer, frag(hs[1], []), frag(None, hs))
    assert got == ShouldSwitch(Longer(Comparing(hs[1].block_no, hs[3].block_no)))
    # Our empty fragment anchored at genesis: anchorToBlockNo is Origin.
    got_g = prefer_anchored_candidate(select_view, _prefer, e, frag(None, hs))
    assert isinstance(got_g, ShouldSwitch)
    assert got_g.reason == Longer(Comparing(ORIGIN, hs[3].block_no))


def test_praos_chain_comparison_plausible_needs_intersection() -> None:
    """Haskell's plausibleCandidateChain (ClientInterface.hs:258-286): False without an intersection."""
    ours = chain(3)
    longer_disjoint = [Hdr(900 + i, 50 + i, 10 + i) for i in range(3)]
    assert not COMPARISON.plausible_candidate_chain(
        frag(None, ours), frag(Hdr(899, 49, 9), longer_disjoint)
    )
    assert COMPARISON.plausible_candidate_chain(
        frag(None, ours), frag(None, [*ours, Hdr(950, 9, 3)])
    )
