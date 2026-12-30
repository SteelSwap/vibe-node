"""The Genesis block-fetch decision: one peer at a time, rotated on ChainSel starvation.

A port of ``Ouroboros.Network.BlockFetch.Decision.Genesis`` (ouroboros-network
f4bf3dd0 = 2.1.1.0, the version cardano-node 11.2.4 links;
``DG`` = ouroboros-network/lib/Ouroboros/Network/BlockFetch/Decision/Genesis.hs).
:func:`vibe.cardano.network.blockfetch_state.fetch_decisions_for_state_snapshot`
calls it for a ``GenesisFetchMode`` snapshot (``fetchDecisionsForStateSnapshot``,
ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs:243-263), which
Haskell's node takes while it syncs with LoE/GDD on (``mkReadFetchMode``,
cardano-diffusion ``FetchMode.hs:19-32``). Nothing in vibe's node selects that
mode yet: the node kernel's mode follows ``ConsensusMode`` until M7.7.16b, and
vibe refuses GenesisMode at start-up until M7.3.19e
(``docs/development/genesis-mode.md``).

==========================================  ==========================================
Haskell (DG)                                here
==========================================  ==========================================
``fetchDecisionsGenesisM`` (DG:162-233)     :func:`fetch_decisions_genesis_m`
``alignPeersOrderWithActualPeers`` (DG:239-275)  :func:`align_peers_order_with_actual_peers`
``checkLastChainSelStarvation`` (DG:281-299)    :func:`check_last_chain_sel_starvation`
``setCurrentPeer`` (DG:301-311)             :func:`set_current_peer`
``fetchDecisionsGenesis`` (DG:315-386)      :func:`fetch_decisions_genesis`
``dropAlreadyFetchedBlocks`` (DG:388-398)   inline in :func:`fetch_decisions_genesis`
``dropAlreadyFetched`` (DG:408-421)         :func:`drop_already_fetched`
``selectTheCandidate`` (DG:427-474)         :func:`select_the_candidate`
``selectThePeer`` (DG:486-544)              :func:`select_the_peer`
``makeFetchRequest`` (DG:549-597)           :func:`make_fetch_request`
``dropAlreadyInFlightWithPeer`` (DG:608-619)  :func:`drop_already_in_flight_with_peer`
==========================================  ==========================================

What it does (the module haddock, DG:1-145):

* Among the plausible candidates that intersect our chain, pick the best one
  (``compareCandidateChains``; the first wins a tie) and drop the blocks we
  already have.
* Walk the peers in ``PeersOrder``: the first one whose candidate holds the
  oldest missing block (the "gross request") gets the request; the peers
  before it are declined ``FetchDeclineAlreadyFetched`` and the peers after
  it ``FetchDeclineConcurrencyLimit GenesisFetchMode 1``.
* The request is trimmed to that peer's candidate and sized by
  ``fetchRequestDecision`` in ``FetchModeBulkSync`` with ``0`` concurrent
  peers, which bypasses the concurrency limit whenever
  ``maxConcurrencyBulkSync >= 1`` (DG:576-583).
* When ChainSel has been starved at or after ``peersOrderStart`` plus the
  grace period (``bulkSyncGracePeriod``, 10 s by default), the current peer
  is traced ``PeerStarvedUs``, demoted from CSJ dynamo and moved to the back
  of the order (DG:281-299). The loop runs every 40 ms in this mode
  (``decisionLoopIntervalGenesis``,
  :func:`~vibe.cardano.network.blockfetch_state.fetch_logic_iterations`).

Representation:

* ``WithDeclined peer a = Writer (DList (FetchDecline, peer)) a`` (DG:157-160):
  every stage returns ``(a, declines)``, the declines in ``tell`` order.
  ``MaybeT`` is ``None``.
* ``Time`` is ``int`` picoseconds, as ``PeersOrder.start`` and the policy's
  times. ``getMonotonicTime`` is the ``clock`` argument (picoseconds).
  :class:`~vibe.cardano.network.blockfetch.consensus_interface.ChainSelStarvationEndedAt`
  carries ``time.monotonic()`` seconds as a ``float`` (ChainSel writes it,
  ``storage/chain_db/chain_sel_types.py``); it is converted exactly
  (``Fraction``) and floored to picoseconds. Both are the same monotonic
  clock; the float has sub-microsecond rounding, Haskell's ``Time`` is
  nanosecond-exact (docs/specs/gaps/networking.md, "The Genesis fetch
  decision").
* ``demoteCSJDynamo :: peer -> m ()`` is a synchronous callable here: the
  decision loop runs in its own thread, outside asyncio. A handler that
  returns an awaitable is a wiring error and raises :class:`TypeError`.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import inspect
import math
from collections.abc import Callable, Sequence
from dataclasses import replace
from fractions import Fraction
from typing import Any, TypeVar

from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import MaxSlotNo, Point, block_point
from vibe.cardano.network.blockfetch.consensus_interface import (
    GENESIS_FETCH_MODE,
    ChainComparison,
    ChainSelStarvation,
    ChainSelStarvationEndedAt,
    PraosFetchMode,
)
from vibe.cardano.network.blockfetch_client_state import FetchRequest, PeerFetchInFlight
from vibe.cardano.network.blockfetch_decision import (
    CandidateFragments,
    ChainSuffix,
    FetchDecision,
    FetchDecisionPolicy,
    FetchDecline,
    FetchDeclineAlreadyFetched,
    FetchDeclineConcurrencyLimit,
    FetchDeclineInFlightThisPeer,
    PeerInfo,
    calculate_peer_fetch_in_flight_limits,
    fetch_request_decision,
    filter_plausible_candidates,
    filter_with_max_slot_no,
    select_fork_suffixes,
)
from vibe.cardano.network.blockfetch_state import (
    PeersOrder,
    PeersOrderHandlers,
    PeerStarvedUs,
    TraceDecisionEvent,
)
from vibe.cardano.network.peer_gsv import PICO

__all__ = [
    "align_peers_order_with_actual_peers",
    "check_last_chain_sel_starvation",
    "drop_already_fetched",
    "drop_already_in_flight_with_peer",
    "fetch_decisions_genesis",
    "fetch_decisions_genesis_m",
    "make_fetch_request",
    "select_the_candidate",
    "select_the_peer",
    "set_current_peer",
    "starvation_time_pico",
]

H = TypeVar("H")
D = TypeVar("D")
X = TypeVar("X")

#: ``type WithDeclined peer = Writer (DList (FetchDecline, peer))`` (DG:157): the told declines.
type Declines[P] = list[tuple[FetchDecline, P]]

_NOT_FOUND = object()


# ---------------------------------------------------------------------------
# fetchDecisionsGenesisM: the effectful wrapper
# ---------------------------------------------------------------------------


def starvation_time_pico(time_s: float | int) -> int:
    """A ``ChainSelStarvationEndedAt`` time (monotonic seconds) as ``Time`` picoseconds.

    Exact (``Fraction`` of the float), floored. vibe-only: Haskell's
    ``Time`` is one type (see the module docstring).
    """
    return math.floor(Fraction(time_s) * PICO)


def _demote(demote_csj_dynamo: Callable[[Any], Any], peer: Any) -> None:
    """Run ``demoteCSJDynamo peer`` (DG:291); it must be synchronous."""
    result = demote_csj_dynamo(peer)
    if inspect.isawaitable(result):
        close = getattr(result, "close", None)
        if close is not None:
            close()  # never awaited: do not leave a "never awaited" coroutine behind
        raise TypeError(
            "fetchDecisionsGenesisM: demoteCSJDynamo must be synchronous (the decision "
            f"loop runs outside asyncio); {demote_csj_dynamo!r} returned an awaitable"
        )


def check_last_chain_sel_starvation(
    tracer: Callable[[TraceDecisionEvent], None],
    bulk_sync_grace_period: int,
    chain_sel_starvation: ChainSelStarvation,
    demote_csj_dynamo: Callable[[Any], Any],
    peers_order: PeersOrder,
    *,
    clock: Callable[[], int],
) -> PeersOrder:
    """Demote the current peer if ChainSel starved at or after its start plus the grace period.

    The last starvation time is the time it ended, or now (``clock``, read
    whether or not there is a current peer) while it is ongoing. When it is
    at or after ``start + grace``: trace ``PeerStarvedUs peer``, demote the
    peer from CSJ dynamo, and return the order with no current peer and the
    peer moved from the front to the back (``drop 1 all |> peer``);
    ``start`` is kept.

    Haskell: ``checkLastChainSelStarvation`` (DG:281-299).
    """
    if isinstance(chain_sel_starvation, ChainSelStarvationEndedAt):
        last_starvation_time = starvation_time_pico(chain_sel_starvation.time)
    else:  # ChainSelStarvationOngoing -> getMonotonicTime
        last_starvation_time = clock()
    peer = peers_order.current
    if peer is not None and last_starvation_time >= peers_order.start + bulk_sync_grace_period:
        tracer(PeerStarvedUs(peer))
        _demote(demote_csj_dynamo, peer)
        return PeersOrder(
            current=None,
            # INVARIANT met: there is no current peer
            all=(*peers_order.all[1:], peer),
            start=peers_order.start,
        )
    return peers_order


def align_peers_order_with_actual_peers(
    peer_of: Callable[[D], Any],
    actual_peers: Sequence[D],
    peers_order: PeersOrder,
) -> tuple[PeersOrder, list[D]]:
    """Keep the ordered peers that are still here, then append the new ones.

    Each peer of ``peers_order.all`` that some actual peer has (the first
    such, ``find``) is kept in order; the actual peers not in
    ``peers_order.all`` follow, in their own order. The current peer is kept
    only if it is now at the front.

    Haskell: ``alignPeersOrderWithActualPeers`` (DG:239-275).
    """
    aligned: list[D] = []
    for p in peers_order.all:  # foldr ... (<|): the same order
        d = next((d for d in actual_peers if p == peer_of(d)), _NOT_FOUND)
        if d is not _NOT_FOUND:
            aligned.append(d)  # type: ignore[arg-type]
    aligned.extend(d for d in actual_peers if peer_of(d) not in peers_order.all)
    current = peers_order.current
    if current is not None and not (aligned and peer_of(aligned[0]) == current):
        current = None
    return (
        PeersOrder(
            current=current,
            # INVARIANT met: Current peer is at the front if it exists
            all=tuple(peer_of(d) for d in aligned),
            start=peers_order.start,
        ),
        aligned,
    )


def set_current_peer(peer: Any | None, peers_order: PeersOrder) -> PeersOrder:
    """Make ``peer`` current and move it to the front; ``None`` (or an absent peer) clears it.

    Haskell: ``setCurrentPeer`` (DG:301-311).
    """
    if peer is None:
        return replace(peers_order, current=None)
    for i, p in enumerate(peers_order.all):  # Sequence.breakl (peer ==)
        if peer == p:
            return replace(
                peers_order,
                current=p,
                # INVARIANT met: Current peer is at the front
                all=(p, *peers_order.all[:i], *peers_order.all[i + 1 :]),
            )
    return replace(peers_order, current=None)


def fetch_decisions_genesis_m(
    tracer: Callable[[TraceDecisionEvent], None],
    policy: FetchDecisionPolicy[H],
    chain_comparison: ChainComparison[H],
    current_chain: AnchoredFragment[H],
    fetched_blocks: Callable[[Point], bool],
    fetched_max_slot_no: MaxSlotNo,
    chain_sel_starvation: ChainSelStarvation,
    peers_order_handlers: PeersOrderHandlers,
    candidates_and_peers: Sequence[tuple[AnchoredFragment[H], PeerInfo[H, Any, X]]],
    *,
    clock: Callable[[], int],
) -> list[tuple[FetchDecision[FetchRequest[H]], PeerInfo[H, Any, X]]]:
    """One Genesis decision: at most one request, every other peer declined.

    Steps, in Haskell's order of effects:

    1. :func:`check_last_chain_sel_starvation` on the loop's ``PeersOrder``
       (may trace ``PeerStarvedUs`` and call ``demote_csj_dynamo``).
    2. :func:`align_peers_order_with_actual_peers` reorders the candidates.
    3. :func:`fetch_decisions_genesis` decides.
    4. The order is written only when there is a decision: with no blocks in
       flight to the chosen peer, ``start`` becomes now (``clock``) and the
       peer current; otherwise only if the chosen peer differs from the
       order's current peer *as the loop passed it in*. With no decision
       nothing is written, so a starvation demotion of step 1 is not kept
       (the next iteration, from the same order, demotes again).

    Returns the decision first, then the declines in ``tell`` order.

    Haskell: ``fetchDecisionsGenesisM`` (DG:162-233).
    """
    peers_order0, write_peers_order, demote_csj_dynamo = peers_order_handlers
    peers_order1 = check_last_chain_sel_starvation(
        tracer,
        policy.bulk_sync_grace_period,
        chain_sel_starvation,
        demote_csj_dynamo,
        peers_order0,
        clock=clock,
    )
    peers_order, ordered_candidates_and_peers = align_peers_order_with_actual_peers(
        lambda cp: cp[1].peer, list(candidates_and_peers), peers_order1
    )
    the_decision, declines = fetch_decisions_genesis(
        policy,
        chain_comparison,
        current_chain,
        fetched_blocks,
        fetched_max_slot_no,
        ordered_candidates_and_peers,
    )
    if the_decision is not None:
        new_current_peer = the_decision[1].peer
        if not the_decision[1].in_flight.blocks_in_flight:
            # No blocks in flight: this is the first request, take a new start time.
            peers_order_start = clock()
            write_peers_order(
                set_current_peer(new_current_peer, replace(peers_order, start=peers_order_start))
            )
        elif new_current_peer != peers_order0.current:
            write_peers_order(set_current_peer(new_current_peer, peers_order))
    out: list[tuple[FetchDecision[FetchRequest[H]], PeerInfo[H, Any, X]]] = []
    if the_decision is not None:
        out.append(the_decision)
    out.extend(declines)
    return out


# ---------------------------------------------------------------------------
# fetchDecisionsGenesis: the pure decision
# ---------------------------------------------------------------------------


def fetch_decisions_genesis(
    policy: FetchDecisionPolicy[H],
    chain_comparison: ChainComparison[H],
    current_chain: AnchoredFragment[H],
    fetched_blocks: Callable[[Point], bool],
    fetched_max_slot_no: MaxSlotNo,
    candidates_and_peers: Sequence[tuple[AnchoredFragment[H], PeerInfo[H, Any, X]]],
) -> tuple[tuple[FetchRequest[H], PeerInfo[H, Any, X]] | None, Declines[PeerInfo[H, Any, X]]]:
    """Choose the candidate, drop what we have, choose the peer, make its request.

    ``candidates_and_peers`` must be in ``PeersOrder`` (the peer walk keeps
    their order). Returns the request with its peer, or ``None``, and every
    decline in ``tell`` order.

    Haskell: ``fetchDecisionsGenesis`` (DG:315-386), with
    ``dropAlreadyFetchedBlocks`` (DG:388-398) inline.
    """
    # Step 1: the candidate to sync from; the implausible and too-deep peers are declined.
    selected, declines = select_the_candidate(
        chain_comparison, current_chain, candidates_and_peers
    )
    if selected is None:
        return None, declines
    the_candidate, candidates_and_peers2 = selected

    # Step 2: drop the blocks already fetched; if nothing is left, decline everyone in the race.
    the_fragments = drop_already_fetched(fetched_blocks, fetched_max_slot_no, the_candidate)
    if isinstance(the_fragments, FetchDecline):
        declines.extend((the_fragments, info) for _, info in candidates_and_peers2)
        return None, declines

    # Step 3: the peer to sync from.
    chosen, declined3 = select_the_peer(the_fragments, candidates_and_peers2)
    declines.extend(declined3)
    if chosen is None:
        return None, declines
    the_peer_candidate, the_peer = chosen

    # Step 4: the request for that peer, possibly declined (for example, it is busy).
    request, declined4 = make_fetch_request(policy, the_fragments, the_peer, the_peer_candidate)
    declines.extend(declined4)
    return request, declines


def drop_already_fetched(
    already_downloaded: Callable[[Point], bool],
    fetched_max_slot_no: MaxSlotNo,
    candidate: ChainSuffix[H],
) -> FetchDecision[CandidateFragments[H]]:
    """The runs of the candidate's suffix that are not downloaded yet.

    Haskell: ``dropAlreadyFetched`` (DG:408-421).
    """
    fragments = filter_with_max_slot_no(
        lambda h: not already_downloaded(block_point(h)), fetched_max_slot_no, candidate.suffix
    )
    if not fragments:
        return FetchDeclineAlreadyFetched()
    return (candidate, fragments)


def select_the_candidate(
    chain_comparison: ChainComparison[H],
    current_chain: AnchoredFragment[H],
    candidates_and_peers: Sequence[tuple[AnchoredFragment[H], D]],
) -> tuple[tuple[ChainSuffix[H], list[tuple[ChainSuffix[H], D]]] | None, Declines[D]]:
    """The best plausible candidate, and every peer still in the race for it.

    Implausible candidates are declined ``FetchDeclineChainNotPlausible``,
    ones that fork too deep ``FetchDeclineChainIntersectionTooDeep``. Among
    the rest, ``foldl1'`` keeps the earlier of two equal candidates
    (``compareCandidateChains`` of the full candidates).

    Haskell: ``selectTheCandidate`` (DG:427-474).
    """
    decisions = select_fork_suffixes(
        current_chain,
        filter_plausible_candidates(
            chain_comparison.plausible_candidate_chain, current_chain, candidates_and_peers
        ),
    )
    declined: Declines[D] = []
    in_race: list[tuple[ChainSuffix[H], D]] = []
    for d, p in decisions:  # partitionEithers
        if isinstance(d, FetchDecline):
            declined.append((d, p))
        else:
            in_race.append((d, p))
    if not in_race:
        return None, declined
    best = in_race[0]
    for c in in_race[1:]:  # foldl1' (maxChainOn (getFullCandidate . fst))
        if (
            chain_comparison.compare_candidate_chains(best[0].full_candidate, c[0].full_candidate)
            < 0
        ):
            best = c
    return (best[0], in_race), declined


def _request_head_in_candidate(request: FetchRequest[H], candidate: ChainSuffix[H]) -> bool:
    """``requestHeadInCandidate`` (DG:534-544)."""
    fragments = request.fragments
    return bool(fragments) and candidate.suffix.within_fragment_bounds(fragments[-1].head_point())


def select_the_peer(
    the_fragments: CandidateFragments[H],
    candidates: Sequence[tuple[ChainSuffix[H], PeerInfo[H, Any, X]]],
) -> tuple[tuple[ChainSuffix[H], PeerInfo[H, Any, X]] | None, Declines[PeerInfo[H, Any, X]]]:
    """The first peer, in order, whose candidate holds the oldest block still to fetch.

    The gross request is that one block (``takeOldest 1`` of the first
    non-empty fragment). Peers before the chosen one are declined
    ``FetchDeclineAlreadyFetched``, peers after it
    ``FetchDeclineConcurrencyLimit GenesisFetchMode 1``.

    Haskell: ``selectThePeer`` (DG:486-544).
    """
    first = [f for f in the_fragments[1] if not f.null()][:1]
    gross_request = FetchRequest(fragments=tuple(f.take_oldest(1) for f in first))
    declines: Declines[PeerInfo[H, Any, X]] = []
    for i, c in enumerate(candidates):
        candidate, peer_info = c
        if _request_head_in_candidate(gross_request, candidate):
            declines.extend(
                (FetchDeclineConcurrencyLimit(GENESIS_FETCH_MODE, 1), p_info)
                for _, p_info in candidates[i + 1 :]
            )
            return c, declines
        declines.append((FetchDeclineAlreadyFetched(), peer_info))
    return None, declines


def make_fetch_request(
    policy: FetchDecisionPolicy[H],
    the_fragments: CandidateFragments[H],
    the_peer: PeerInfo[H, Any, X],
    the_peer_candidate: ChainSuffix[H],
) -> tuple[tuple[FetchRequest[H], PeerInfo[H, Any, X]] | None, Declines[PeerInfo[H, Any, X]]]:
    """The chosen peer's request, or its decline.

    Drop the blocks in flight with this peer
    (``FetchDeclineInFlightThisPeer``), trim each fragment to the prefix
    the peer's candidate shares (``AF.intersect``; nothing left is
    ``FetchDeclineAlreadyFetched``), then ``fetchRequestDecision`` in
    ``FetchModeBulkSync`` with ``0`` concurrent peers (the bypass) and the
    in-flight limits as a thunk.

    Haskell: ``makeFetchRequest`` (DG:549-597).
    """
    inflight = the_peer.in_flight
    decision: Any = drop_already_in_flight_with_peer(inflight, the_fragments)
    if not isinstance(decision, FetchDecline):
        trimmed: list[AnchoredFragment[H]] = []
        for fragment in decision[1]:
            r = the_peer_candidate.suffix.intersect(fragment)
            if r is not None and not r[1].null():
                trimmed.append(r[1])
        if not trimmed:
            decision = FetchDeclineAlreadyFetched()
        else:
            decision = fetch_request_decision(
                policy,
                PraosFetchMode.FetchModeBulkSync,
                0,  # bypass all concurrency limits.
                lambda: calculate_peer_fetch_in_flight_limits(the_peer.gsv),
                inflight,
                the_peer.status,
                trimmed,
            )
    if isinstance(decision, FetchDecline):
        return None, [(decision, the_peer)]
    return (decision, the_peer), []


def drop_already_in_flight_with_peer(
    inflight: PeerFetchInFlight, candidate_fragments: CandidateFragments[H]
) -> FetchDecision[CandidateFragments[H]]:
    """The runs of the fragments not in flight with this peer.

    Haskell: ``dropAlreadyInFlightWithPeer`` (DG:608-619).
    """
    candidate, chainfragments = candidate_fragments
    blocks = inflight.blocks_in_flight
    fragments = [
        f
        for frag in chainfragments
        for f in filter_with_max_slot_no(
            lambda b: block_point(b) not in blocks, inflight.max_slot_no, frag
        )
    ]
    if not fragments:
        return FetchDeclineInFlightThisPeer()
    return (candidate, fragments)
