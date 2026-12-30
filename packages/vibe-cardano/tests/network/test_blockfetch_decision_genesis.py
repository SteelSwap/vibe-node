"""The Genesis block-fetch decision against ``Ouroboros.Network.BlockFetch.Decision.Genesis``.

Haskell: ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision/Genesis.hs``
(DG). Every expectation below is read off the cited lines by hand; none is
an answer Haskell computed. Haskell's own answers come from the M7.0.16 T8
export (``fetch-decision-traces`` extended with ``fetchDecisionsGenesisM``),
replayed by ``tests/conformance/network/test_fetch_decision_genesis_vectors.py``
once it is frozen.
"""

from __future__ import annotations

import gc
import warnings
from dataclasses import dataclass
from typing import Any

import pytest

from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import NO_MAX_SLOT_NO, ORIGIN, HeaderFields, MaxSlotNo, block_point
from vibe.cardano.network.blockfetch.consensus_interface import (
    GENESIS_FETCH_MODE,
    ChainSelStarvationEndedAt,
    ChainSelStarvationOngoing,
    PraosFetchMode,
)
from vibe.cardano.network.blockfetch_client_state import (
    PEER_FETCH_STATUS_BUSY,
    PEER_FETCH_STATUS_STARTING,
    FetchRequest,
    IsIdle,
    PeerFetchInFlight,
    PeerFetchStatusReady,
)
from vibe.cardano.network.blockfetch_decision import (
    ChainSuffix,
    FetchDecisionPolicy,
    FetchDeclineAlreadyFetched,
    FetchDeclineChainIntersectionTooDeep,
    FetchDeclineChainNotPlausible,
    FetchDeclineConcurrencyLimit,
    FetchDeclineInFlightThisPeer,
    FetchDeclinePeerBusy,
    FetchDeclinePeerStarting,
    PeerInfo,
    calculate_peer_fetch_in_flight_limits,
)
from vibe.cardano.network.blockfetch_decision_genesis import (
    align_peers_order_with_actual_peers,
    check_last_chain_sel_starvation,
    drop_already_fetched,
    drop_already_in_flight_with_peer,
    fetch_decisions_genesis,
    fetch_decisions_genesis_m,
    make_fetch_request,
    select_the_candidate,
    select_the_peer,
    set_current_peer,
    starvation_time_pico,
)
from vibe.cardano.network.blockfetch_state import PeersOrder, PeerStarvedUs
from vibe.cardano.network.peer_gsv import DEFAULT_GSV, PICO

pytestmark = pytest.mark.unit

MS = PICO // 1000
GRACE = 10 * PICO


@dataclass(frozen=True, slots=True)
class Hdr:
    slot: int
    n: int
    fork: int = 0

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(
            slot=self.slot, block_no=self.n, hash=bytes([self.fork]) + self.n.to_bytes(31, "big")
        )


def frag(lo: int, hi: int, fork: int = 0, anchor: Any = None) -> AnchoredFragment[Hdr]:
    """Blocks ``lo..hi`` (slot = block number) of ``fork``, anchored at Genesis or ``anchor``."""
    return AnchoredFragment.from_oldest_first(
        AnchorGenesis() if anchor is None else anchor, [Hdr(i, i, fork) for i in range(lo, hi + 1)]
    )


def chain(n: int, fork: int = 0) -> AnchoredFragment[Hdr]:
    return frag(1, n, fork)


def anchor_at(h: Hdr) -> Anchor:
    hf = h.get_header_fields()
    return Anchor(hf.slot, hf.hash, hf.block_no)


def _bno(af: AnchoredFragment[Hdr]) -> int:
    b = af.head_block_no()
    return -1 if b is ORIGIN or not isinstance(b, int) else b


class HeadBlockNoComparison:
    """``sampleBlockFetchPolicy1``'s comparison (ouroboros-network Examples.hs:330-334)."""

    def plausible_candidate_chain(self, cur: Any, cand: Any) -> bool:
        return _bno(cand) > _bno(cur)

    def compare_candidate_chains(self, a: Any, b: Any) -> int:
        x, y = _bno(a), _bno(b)
        return (x > y) - (x < y)


class ConstEq(HeadBlockNoComparison):
    """Every pair of chains compares ``EQ``: the fold's tie rule decides."""

    def compare_candidate_chains(self, a: Any, b: Any) -> int:
        return 0


COMPARISON = HeadBlockNoComparison()


def policy(*, max_bulk: int = 1) -> FetchDecisionPolicy[Hdr]:
    return FetchDecisionPolicy(
        max_in_flight_reqs_per_peer=10,
        max_concurrency_bulk_sync=max_bulk,
        max_concurrency_deadline=2,
        decision_loop_interval_genesis=40 * MS,
        decision_loop_interval_praos=10 * MS,
        peer_salt=0,
        bulk_sync_grace_period=GRACE,
        block_fetch_size=lambda _h: 2000,
    )


READY = PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)


def info(
    peer: Any,
    *,
    status: Any = READY,
    in_flight: tuple[Hdr, ...] = (),
    reqs: int | None = None,
    gsv: Any = DEFAULT_GSV,
) -> PeerInfo:
    blocks = frozenset(block_point(h) for h in in_flight)
    max_slot = MaxSlotNo(slot=max(h.slot for h in in_flight)) if in_flight else NO_MAX_SLOT_NO
    n_reqs = (1 if in_flight else 0) if reqs is None else reqs
    return PeerInfo(
        status=status,
        in_flight=PeerFetchInFlight(n_reqs, 2000 * len(in_flight), blocks, max_slot),
        gsv=gsv,
        peer=peer,
        extra=None,
    )


def suffix(f: AnchoredFragment[Hdr]) -> ChainSuffix[Hdr]:
    """The suffix of a candidate that forks off an empty Genesis-anchored chain: itself."""
    return ChainSuffix(suffix=f, full_candidate=f)


def nothing_fetched(_p: Any) -> bool:
    return False


def blocks_of(req: FetchRequest[Hdr]) -> list[list[int]]:
    return [[h.n for h in f.to_oldest_first()] for f in req.fragments]


# ---------------------------------------------------------------------------
# checkLastChainSelStarvation (DG:281-299)
# ---------------------------------------------------------------------------


class Recorder:
    def __init__(self) -> None:
        self.trace: list[Any] = []
        self.demoted: list[Any] = []
        self.clock_reads = 0

    def clock(self, value: int) -> Any:
        def read() -> int:
            self.clock_reads += 1
            return value

        return read


def test_starvation_time_is_exact_picoseconds() -> None:
    assert starvation_time_pico(10) == 10 * PICO
    assert starvation_time_pico(1.5) == 1_500_000_000_000
    # Fraction(0.1) is a hair above 1/10; floored, it is exactly 10^11 ps.
    assert starvation_time_pico(0.1) == 100_000_000_000


def test_starvation_at_the_end_of_the_grace_period_demotes_the_current_peer() -> None:
    """``lastStarvationTime >= addTime bulkSyncGracePeriod peersOrderStart`` (DG:289): ``>=``.

    The peer is traced ``PeerStarvedUs`` (DG:290), demoted (DG:291) and moved
    from the front to the back with no current peer; ``start`` is kept (DG:292-298).
    """
    r = Recorder()
    order = PeersOrder(current=1, all=(1, 2, 3), start=5 * PICO)
    got = check_last_chain_sel_starvation(
        r.trace.append,
        GRACE,
        ChainSelStarvationEndedAt(15.0),
        r.demoted.append,
        order,
        clock=r.clock(0),
    )
    assert got == PeersOrder(current=None, all=(2, 3, 1), start=5 * PICO)
    assert r.trace == [PeerStarvedUs(1)]
    assert r.demoted == [1]
    assert r.clock_reads == 0  # ChainSelStarvationEndedAt time -> pure time (DG:285)


def test_starvation_before_the_end_of_the_grace_period_keeps_the_peer() -> None:
    r = Recorder()
    order = PeersOrder(current=1, all=(1, 2), start=5 * PICO)
    got = check_last_chain_sel_starvation(
        r.trace.append,
        GRACE,
        ChainSelStarvationEndedAt(14.999),
        r.demoted.append,
        order,
        clock=r.clock(0),
    )
    assert got is order
    assert r.trace == [] and r.demoted == []


def test_ongoing_starvation_reads_the_clock_even_without_a_current_peer() -> None:
    """``ChainSelStarvationOngoing -> getMonotonicTime`` runs before the ``case`` (DG:284-287)."""
    r = Recorder()
    order = PeersOrder(current=None, all=(1, 2), start=0)
    got = check_last_chain_sel_starvation(
        r.trace.append,
        GRACE,
        ChainSelStarvationOngoing(),
        r.demoted.append,
        order,
        clock=r.clock(100 * PICO),
    )
    assert got is order
    assert r.clock_reads == 1
    assert r.trace == [] and r.demoted == []


def test_ongoing_starvation_compares_now() -> None:
    r = Recorder()
    order = PeersOrder(current=2, all=(2, 1), start=PICO)
    got = check_last_chain_sel_starvation(
        r.trace.append,
        GRACE,
        ChainSelStarvationOngoing(),
        r.demoted.append,
        order,
        clock=r.clock(11 * PICO),
    )
    assert got == PeersOrder(current=None, all=(1, 2), start=PICO)
    assert r.demoted == [2]


def test_an_async_demote_hook_is_a_wiring_error() -> None:
    """``demoteCSJDynamo :: peer -> m ()`` runs in the loop's thread: it must be synchronous.

    The returned coroutine is closed, so no "never awaited" warning is left.
    """

    async def demote(_peer: Any) -> None:  # pragma: no cover - never run
        return None

    order = PeersOrder(current=1, all=(1,), start=0)
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        with pytest.raises(TypeError, match="must be synchronous"):
            check_last_chain_sel_starvation(
                lambda _e: None,
                GRACE,
                ChainSelStarvationEndedAt(100.0),
                demote,
                order,
                clock=lambda: 0,
            )
        gc.collect()


# ---------------------------------------------------------------------------
# alignPeersOrderWithActualPeers (DG:239-275) and setCurrentPeer (DG:301-311)
# ---------------------------------------------------------------------------


def test_align_keeps_the_order_drops_the_gone_and_appends_the_new() -> None:
    """Ordered peers that are still here, in order (DG:251-257), then the new ones in
    their input order (DG:258); the current peer stays only at the front (DG:261-267).
    """
    order = PeersOrder(current=3, all=(3, 9, 1), start=7)
    got, aligned = align_peers_order_with_actual_peers(
        lambda d: d[0], [(1, "a"), (2, "b"), (3, "c")], order
    )
    assert aligned == [(3, "c"), (1, "a"), (2, "b")]
    assert got == PeersOrder(current=3, all=(3, 1, 2), start=7)


def test_align_drops_a_current_peer_that_is_gone() -> None:
    order = PeersOrder(current=9, all=(9, 1), start=7)
    got, aligned = align_peers_order_with_actual_peers(lambda d: d, [1, 2], order)
    assert aligned == [1, 2]
    assert got == PeersOrder(current=None, all=(1, 2), start=7)


def test_align_uses_the_first_actual_peer_found() -> None:
    """``find`` returns the first match (DG:252)."""
    got, aligned = align_peers_order_with_actual_peers(
        lambda d: d[0], [(1, "x"), (1, "y")], PeersOrder(None, (1,), 0)
    )
    assert aligned == [(1, "x")]
    assert got.all == (1,)


def test_set_current_peer() -> None:
    order = PeersOrder(current=None, all=(1, 2, 3), start=4)
    assert set_current_peer(2, order) == PeersOrder(current=2, all=(2, 1, 3), start=4)
    assert set_current_peer(None, PeersOrder(1, (1, 2), 4)) == PeersOrder(None, (1, 2), 4)
    # breakl finds nothing: the order is kept, with no current peer (DG:311).
    assert set_current_peer(9, PeersOrder(1, (1, 2), 4)) == PeersOrder(None, (1, 2), 4)


# ---------------------------------------------------------------------------
# selectTheCandidate (DG:427-474)
# ---------------------------------------------------------------------------


def test_select_the_candidate_declines_and_picks_the_best() -> None:
    """Implausible and too-deep peers are told in input order (DG:458-460); the best
    full candidate wins (DG:467-473); every plausible peer stays in the race.
    """
    current = AnchoredFragment.empty(AnchorGenesis())
    deep = frag(6, 9, anchor=anchor_at(Hdr(5, 5)))  # not on our chain: too deep
    cands = [
        (chain(2), "a"),
        (AnchoredFragment.empty(AnchorGenesis()), "b"),
        (deep, "c"),
        (chain(4, 1), "d"),
    ]
    got, declines = select_the_candidate(COMPARISON, current, cands)
    assert declines == [
        (FetchDeclineChainNotPlausible(), "b"),
        (FetchDeclineChainIntersectionTooDeep(), "c"),
    ]
    assert got is not None
    best, in_race = got
    assert best.suffix == chain(4, 1)
    assert [p for _s, p in in_race] == ["a", "d"]


def test_select_the_candidate_keeps_the_first_of_equals() -> None:
    """``maxChainOn`` takes the new one only on ``LT`` (DG:467-469): the first wins a tie."""
    current = AnchoredFragment.empty(AnchorGenesis())
    got, _ = select_the_candidate(ConstEq(), current, [(chain(2), "a"), (chain(5, 1), "b")])
    assert got is not None and got[0].suffix == chain(2)


def test_select_the_candidate_with_nobody_in_the_race() -> None:
    current = chain(3)
    got, declines = select_the_candidate(COMPARISON, current, [(chain(2), "a")])
    assert got is None
    assert declines == [(FetchDeclineChainNotPlausible(), "a")]


# ---------------------------------------------------------------------------
# dropAlreadyFetched (DG:408-421) and dropAlreadyInFlightWithPeer (DG:608-619)
# ---------------------------------------------------------------------------


def test_drop_already_fetched() -> None:
    cand = suffix(chain(4))
    have = {block_point(Hdr(1, 1)), block_point(Hdr(3, 3))}
    got = drop_already_fetched(have.__contains__, MaxSlotNo(slot=3), cand)
    assert not isinstance(got, FetchDeclineAlreadyFetched)
    assert got[0] is cand
    assert [[h.n for h in f.to_oldest_first()] for f in got[1]] == [[2], [4]]
    everything = {block_point(Hdr(i, i)) for i in range(1, 5)}
    assert (
        drop_already_fetched(everything.__contains__, MaxSlotNo(slot=4), cand)
        == FetchDeclineAlreadyFetched()
    )


def test_drop_already_fetched_tests_nothing_past_the_max_slot() -> None:
    """``filterWithMaxSlotNo``: from the first block past the max slot, nothing is tested (DG:420)."""
    cand = suffix(chain(3))
    got = drop_already_fetched(lambda _p: True, MaxSlotNo(slot=1), cand)
    assert [[h.n for h in f.to_oldest_first()] for f in got[1]] == [[2, 3]]


def test_drop_already_in_flight_with_peer() -> None:
    cand = suffix(chain(4))
    inflight = info(1, in_flight=(Hdr(2, 2),)).in_flight
    got = drop_already_in_flight_with_peer(inflight, (cand, [chain(4)]))
    assert [[h.n for h in f.to_oldest_first()] for f in got[1]] == [[1], [3, 4]]
    everything = info(1, in_flight=tuple(Hdr(i, i) for i in range(1, 5))).in_flight
    assert (
        drop_already_in_flight_with_peer(everything, (cand, [chain(4)]))
        == FetchDeclineInFlightThisPeer()
    )


# ---------------------------------------------------------------------------
# selectThePeer (DG:486-544)
# ---------------------------------------------------------------------------


def test_select_the_peer_walks_the_order() -> None:
    """The gross request is the oldest missing block (DG:506-515). Peers whose candidate
    does not hold it are declined AlreadyFetched (DG:528-530); the first that holds it is
    chosen and every later one gets ``FetchDeclineConcurrencyLimit GenesisFetchMode 1``
    (DG:522-527).
    """
    the_fragments = (suffix(chain(5)), [frag(3, 5, anchor=anchor_at(Hdr(2, 2)))])
    short, fork, full, other = (
        suffix(chain(2)),
        suffix(chain(4, 1)),
        suffix(chain(4)),
        suffix(chain(5)),
    )
    peers = [(short, info("s")), (fork, info("f")), (full, info("ok")), (other, info("o"))]
    got, declines = select_the_peer(the_fragments, peers)
    assert got == peers[2]
    assert declines == [
        (FetchDeclineAlreadyFetched(), peers[0][1]),
        (FetchDeclineAlreadyFetched(), peers[1][1]),
        (FetchDeclineConcurrencyLimit(GENESIS_FETCH_MODE, 1), peers[3][1]),
    ]


def test_select_the_peer_with_nobody_holding_the_block() -> None:
    the_fragments = (suffix(chain(5)), [frag(4, 5, anchor=anchor_at(Hdr(3, 3)))])
    peers = [(suffix(chain(3)), info("a"))]
    got, declines = select_the_peer(the_fragments, peers)
    assert got is None
    assert declines == [(FetchDeclineAlreadyFetched(), peers[0][1])]


# ---------------------------------------------------------------------------
# makeFetchRequest (DG:549-597)
# ---------------------------------------------------------------------------


def test_make_fetch_request_trims_to_the_peers_candidate() -> None:
    """``AF.intersect (getChainSuffix candidate) fragment``'s second prefix (DG:588-594)."""
    the_fragments = (suffix(chain(5)), [chain(5)])
    peer = info(1)
    got, declines = make_fetch_request(policy(), the_fragments, peer, suffix(chain(3)))
    assert declines == []
    assert got is not None and got[1] is peer
    assert blocks_of(got[0]) == [[1, 2, 3]]


def test_make_fetch_request_with_nothing_the_peer_can_serve() -> None:
    """A fragment past the peer's candidate intersects at its anchor: an empty prefix,
    dropped (DG:593), so ``FetchDeclineAlreadyFetched`` (DG:595-596).
    """
    the_fragments = (suffix(chain(5)), [frag(4, 5, anchor=anchor_at(Hdr(3, 3)))])
    peer = info(1)
    got, declines = make_fetch_request(policy(), the_fragments, peer, suffix(chain(3)))
    assert got is None
    assert declines == [(FetchDeclineAlreadyFetched(), peer)]


def test_make_fetch_request_drops_the_blocks_in_flight_with_the_peer() -> None:
    the_fragments = (suffix(chain(3)), [chain(3)])
    peer = info(1, in_flight=(Hdr(1, 1), Hdr(2, 2), Hdr(3, 3)))
    got, declines = make_fetch_request(policy(), the_fragments, peer, suffix(chain(3)))
    assert got is None
    assert declines == [(FetchDeclineInFlightThisPeer(), peer)]


def test_make_fetch_request_bypasses_the_concurrency_limit() -> None:
    """``fetchRequestDecision policy FetchModeBulkSync 0`` (DG:576-583): with no requests
    in flight, Praos would decline at ``n == maxConcurrencyBulkSync`` (D:1115-1121); 0 never
    equals a limit of 1 or more.
    """
    the_fragments = (suffix(chain(2)), [chain(2)])
    peer = info(1, reqs=0)
    got, _ = make_fetch_request(policy(max_bulk=1), the_fragments, peer, suffix(chain(2)))
    assert got is not None


def test_make_fetch_request_with_a_zero_bulk_sync_limit_is_declined() -> None:
    """The bypass is Haskell's: it holds only while ``maxConcurrencyBulkSync >= 1``."""
    the_fragments = (suffix(chain(2)), [chain(2)])
    peer = info(1, reqs=0)
    got, declines = make_fetch_request(policy(max_bulk=0), the_fragments, peer, suffix(chain(2)))
    assert got is None
    assert declines == [(FetchDeclineConcurrencyLimit(PraosFetchMode.FetchModeBulkSync, 0), peer)]


def test_make_fetch_request_reports_the_peer_status() -> None:
    the_fragments = (suffix(chain(2)), [chain(2)])
    starting = info(1, status=PEER_FETCH_STATUS_STARTING, gsv=object())
    # The limits are a thunk (DG:580): a status decline never computes them.
    got, declines = make_fetch_request(policy(), the_fragments, starting, suffix(chain(2)))
    assert got is None and declines == [(FetchDeclinePeerStarting(), starting)]
    busy = info(2, status=PEER_FETCH_STATUS_BUSY)
    lim = calculate_peer_fetch_in_flight_limits(DEFAULT_GSV)
    got, declines = make_fetch_request(policy(), the_fragments, busy, suffix(chain(2)))
    assert declines == [
        (
            FetchDeclinePeerBusy(
                0, lim.in_flight_bytes_low_watermark, lim.in_flight_bytes_high_watermark
            ),
            busy,
        )
    ]


# ---------------------------------------------------------------------------
# fetchDecisionsGenesis (DG:315-398)
# ---------------------------------------------------------------------------


def test_fetch_decisions_genesis_declines_everyone_when_all_is_fetched() -> None:
    """``dropAlreadyFetchedBlocks`` tells AlreadyFetched to every peer in the race (DG:393-397),
    after the selection's declines.
    """
    current = AnchoredFragment.empty(AnchorGenesis())
    a, b, c = info("a"), info("b"), info("c")
    have = {block_point(Hdr(i, i)) for i in range(1, 4)}
    got, declines = fetch_decisions_genesis(
        policy(),
        COMPARISON,
        current,
        have.__contains__,
        MaxSlotNo(slot=3),
        [(chain(3), a), (AnchoredFragment.empty(AnchorGenesis()), b), (chain(2), c)],
    )
    assert got is None
    assert declines == [
        (FetchDeclineChainNotPlausible(), b),
        (FetchDeclineAlreadyFetched(), a),
        (FetchDeclineAlreadyFetched(), c),
    ]


def test_fetch_decisions_genesis_one_request() -> None:
    current = AnchoredFragment.empty(AnchorGenesis())
    a, b = info("a"), info("b")
    got, declines = fetch_decisions_genesis(
        policy(),
        COMPARISON,
        current,
        nothing_fetched,
        NO_MAX_SLOT_NO,
        [(chain(3), a), (chain(3), b)],
    )
    assert got is not None and got[1] is a
    assert blocks_of(got[0]) == [[1, 2, 3]]
    assert declines == [(FetchDeclineConcurrencyLimit(GENESIS_FETCH_MODE, 1), b)]


# ---------------------------------------------------------------------------
# fetchDecisionsGenesisM (DG:162-233)
# ---------------------------------------------------------------------------


class Loop:
    """The three handlers and the clock of one ``fetchDecisionsGenesisM`` call."""

    def __init__(self, order: PeersOrder, now: int = 0) -> None:
        self.order = order
        self.written: list[PeersOrder] = []
        self.trace: list[Any] = []
        self.demoted: list[Any] = []
        self.now = now
        self.clock_reads = 0

    def clock(self) -> int:
        self.clock_reads += 1
        return self.now

    def run(self, candidates: list[Any], starvation: Any = None) -> list[Any]:
        return fetch_decisions_genesis_m(
            self.trace.append,
            policy(),
            COMPARISON,
            AnchoredFragment.empty(AnchorGenesis()),
            nothing_fetched,
            NO_MAX_SLOT_NO,
            ChainSelStarvationEndedAt(0) if starvation is None else starvation,
            (self.order, self.written.append, self.demoted.append),
            candidates,
            clock=self.clock,
        )


def test_first_request_takes_a_new_start_time() -> None:
    """No blocks in flight with the chosen peer: ``start <- getMonotonicTime`` and the peer
    becomes current (DG:216-223). The decision comes first, then the declines (DG:231-233).
    """
    loop = Loop(PeersOrder(current=None, all=(2, 1), start=0), now=3 * PICO)
    a, b = info(1), info(2)
    got = loop.run([(chain(3), a), (chain(3), b)])
    # Aligned: peer 2 first (DG:196-200), so it is chosen.
    assert [i.peer for _d, i in got] == [2, 1]
    assert isinstance(got[0][0], FetchRequest)
    assert got[1][0] == FetchDeclineConcurrencyLimit(GENESIS_FETCH_MODE, 1)
    assert loop.written == [PeersOrder(current=2, all=(2, 1), start=3 * PICO)]
    assert loop.clock_reads == 1


def test_a_continuing_peer_is_not_written() -> None:
    """Blocks in flight and the same current peer as the loop's order: nothing written
    (DG:224-229).
    """
    loop = Loop(PeersOrder(current=1, all=(1, 2), start=PICO), now=2 * PICO)
    got = loop.run([(chain(4), info(1, in_flight=(Hdr(1, 1),))), (chain(4), info(2))])
    assert got[0][1].peer == 1
    assert loop.written == []
    assert loop.clock_reads == 0


def test_a_new_peer_with_blocks_in_flight_keeps_the_start() -> None:
    """``newCurrentPeer /= peersOrderCurrent peersOrder0``: ``setCurrentPeer`` only (DG:224-228)."""
    loop = Loop(PeersOrder(current=None, all=(2, 1), start=PICO), now=9 * PICO)
    got = loop.run([(chain(4), info(1)), (chain(4), info(2, in_flight=(Hdr(1, 1),)))])
    assert got[0][1].peer == 2
    assert loop.written == [PeersOrder(current=2, all=(2, 1), start=PICO)]
    assert loop.clock_reads == 0


def test_starvation_rotates_to_the_next_peer() -> None:
    """The starved peer 1 goes to the back (DG:281-299), so peer 2 leads the aligned order;
    it has blocks in flight and differs from the old current peer: written with the old start.
    """
    loop = Loop(PeersOrder(current=1, all=(1, 2), start=0))
    got = loop.run(
        [(chain(4), info(1, in_flight=(Hdr(1, 1),))), (chain(4), info(2, in_flight=(Hdr(1, 1),)))],
        starvation=ChainSelStarvationEndedAt(10.0),
    )
    assert loop.trace == [PeerStarvedUs(1)]
    assert loop.demoted == [1]
    assert [i.peer for _d, i in got] == [2, 1]
    assert isinstance(got[0][0], FetchRequest)
    assert loop.written == [PeersOrder(current=2, all=(2, 1), start=0)]


def test_without_a_decision_the_starvation_demotion_is_not_written() -> None:
    """No decision, no write (DG:229): the demoted order is dropped, so the next
    iteration starts from the same order and demotes again.
    """
    loop = Loop(PeersOrder(current=1, all=(1, 2), start=0))
    starting = [
        (chain(4), info(1, status=PEER_FETCH_STATUS_STARTING)),
        (chain(4), info(2, status=PEER_FETCH_STATUS_STARTING)),
    ]
    got = loop.run(starting, starvation=ChainSelStarvationEndedAt(10.0))
    assert loop.demoted == [1]
    assert loop.written == []
    # Peer 2 (front after the rotation) was chosen, then declined by makeFetchRequest; in
    # tell order, selectThePeer's decline of peer 1 (DG:523-526) comes first (DG:369-378).
    assert [(d, i.peer) for d, i in got] == [
        (FetchDeclineConcurrencyLimit(GENESIS_FETCH_MODE, 1), 1),
        (FetchDeclinePeerStarting(), 2),
    ]
    loop.run(starting, starvation=ChainSelStarvationEndedAt(10.0))
    assert loop.demoted == [1, 1]
