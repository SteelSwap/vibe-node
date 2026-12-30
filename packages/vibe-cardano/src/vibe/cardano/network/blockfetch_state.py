"""The block-fetch decision loop: wait for the state to change, decide, post the requests.

Haskell: ``Ouroboros.Network.BlockFetch.State`` (ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs``, S below), with
``PeersOrder`` from ``.../BlockFetch/ClientState.hs:795-804`` and
``TraceDecisionEvent`` from ``.../BlockFetch/Decision/Trace.hs:7-9``.

===================================  ==========================================
Haskell                              here
===================================  ==========================================
``fetchLogicIterations``             :func:`fetch_logic_iterations` (S:57-107)
``iterateForever``                   its ``while`` loop (S:110-111)
``fetchLogicIteration``              :func:`fetch_logic_iteration` (S:122-199)
``fetchDecisionsForStateSnapshot``   :func:`fetch_decisions_for_state_snapshot` (S:204-281)
``fetchLogicIterationAct``           :func:`fetch_logic_iteration_act` (S:288-304)
``FetchTriggerVariables``            :class:`FetchTriggerVariables` (S:317-322)
``FetchNonTriggerVariables``         :class:`FetchNonTriggerVariables` (S:328-335)
``FetchStateFingerprint``            :class:`FetchStateFingerprint` (S:338-352)
``updateFetchStateFingerprintPeerStatus``  :func:`update_fetch_state_fingerprint_peer_status` (S:354-364)
``FetchStateSnapshot``               :class:`FetchStateSnapshot` (S:371-383)
``readStateVariables``               :func:`read_state_variables` (S:385-441)
===================================  ==========================================

One iteration: arm the bulk-sync grace period (``registerDelay``), then one
blocking transaction reads the *trigger* variables (current chain, candidate
chains, fetch-client statuses, chain-comparison fingerprint) and waits until
their fingerprint differs from the last iteration's, or the grace period has
run out; only then does it read the *non-trigger* variables (fetched blocks,
client state, GSVs, fetch mode, max slot, starvation), so a change to those
alone never wakes the loop. The pure decision
(:func:`vibe.cardano.network.blockfetch_decision.fetch_decisions`) runs on the
snapshot, each accepted request is posted to its peer's client
(``addNewFetchRequest``), and the statuses that posting set are folded into
the fingerprint. The loop then sleeps the rest of the decision interval
(10 ms in Praos modes).

The loop runs forever in its own OS thread (consensus forks it with
``forkLinkedThread``, ``NodeKernel.hs:374``) and is ended by an
asynchronous ``AsyncCancelled`` (Haskell's ``cancel``); ``stop`` is a test
hook. Times are ``DiffTime`` as ``int`` picoseconds, as in
:class:`~vibe.cardano.network.blockfetch_decision.FetchDecisionPolicy`.

Peer order. ``Map.toList`` of an ``intersectionWith`` lists the peers in the
peer type's ``Ord``; the decision's stable ``sortBy`` keeps that order among
ties, so the order changes the result. The snapshot therefore lists the
peers ``sorted`` by their keys, never in a ``dict``'s insertion order; the
peer type must be orderable with Haskell's ``Ord`` (an ``int`` here in
tests; the node's socket-address peer needs Haskell's ``SockAddr`` order,
owed by the m7.7.12 cutover).

A ``GenesisFetchMode`` snapshot runs the Genesis decision
(:func:`vibe.cardano.network.blockfetch_decision_genesis.fetch_decisions_genesis_m`,
``fetchDecisionsGenesisM``, M7.7.16a), the only reader of the loop's
``PeersOrder`` and of ``demote_csj_dynamo``, and the loop then sleeps the
Genesis interval (40 ms). Nothing in vibe's node selects that mode yet
(M7.7.16b; ``docs/development/genesis-mode.md``).

The ``assert`` calls of S are compiled out of the node's build; they are
checked here only when ``blockfetch_client_state.ASSERTIONS`` is on.

Implementation module (a ``__haskell_api__`` marker belongs only on the
contract paths); Haskell counterpart named above.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.network import blockfetch_client_state as _client_state
from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import MaxSlotNo, Point, PointOrOrigin, block_point
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainComparison,
    ChainSelStarvation,
    FetchMode,
    Fingerprint,
    GenesisFetchMode,
    PraosFetchMode,
    WithFingerprint,
)
from vibe.cardano.network.blockfetch_client_state import (
    FetchClientStateVars,
    FetchRequest,
    PeerFetchInFlight,
    PeerFetchStatus,
    TraceLabelPeer,
    add_new_fetch_request,
    read_fetch_client_state,
)
from vibe.cardano.network.blockfetch_decision import (
    FetchDecision,
    FetchDecisionPolicy,
    FetchDecline,
    PeerInfo,
    fetch_decisions,
)
from vibe.cardano.network.peer_gsv import PICO, PeerGSV
from vibe.core.stm import BLOCKING, Transaction, TVar, atomically, check
from vibe.core.timer import get_monotonic_time_ns, register_delay

__all__ = [
    "INITIAL_FETCH_STATE_FINGERPRINT",
    "INITIAL_PEERS_ORDER",
    "FetchNonTriggerVariables",
    "FetchStateFingerprint",
    "FetchStateSnapshot",
    "FetchTriggerVariables",
    "PeerStarvedUs",
    "PeersFetch",
    "PeersOrder",
    "TraceDecisionEvent",
    "fetch_decisions_for_state_snapshot",
    "fetch_logic_iteration",
    "fetch_logic_iteration_act",
    "fetch_logic_iterations",
    "read_state_variables",
    "update_fetch_state_fingerprint_peer_status",
]


def _assert(cond: bool, what: str) -> None:
    if _client_state.ASSERTIONS and not cond:
        raise AssertionError(what)


# ---------------------------------------------------------------------------
# PeersOrder and the decision trace
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PeersOrder:
    """``data PeersOrder peer`` (ClientState.hs:795-804): the bulk-sync peer order of Genesis.

    Carried through the loop as in Haskell; only the Genesis decision reads
    and writes it (:mod:`vibe.cardano.network.blockfetch_decision_genesis`).

    Attributes:
        current: ``peersOrderCurrent``: the peer being fetched from, if any.
        all: ``peersOrderAll``: every peer, most preferred first.
        start: ``peersOrderStart``: when fetching from ``current`` began
            (``Time``, picoseconds).
    """

    current: Hashable | None
    all: tuple[Hashable, ...]
    start: int


#: The loop's starting ``PeersOrder`` (S:79-83): no current peer, ``Time 0``, no peers.
INITIAL_PEERS_ORDER = PeersOrder(current=None, all=(), start=0)


@dataclass(frozen=True, slots=True)
class PeersFetch:
    """``PeersFetch [TraceLabelPeer peer (FetchDecision [Point header])]`` (Decision/Trace.hs:8).

    One iteration's decisions in decision order: per peer, the decline or the
    points of the requested headers, oldest first.
    """

    decisions: tuple[TraceLabelPeer[Any, FetchDecline | list[Point]], ...]


@dataclass(frozen=True, slots=True)
class PeerStarvedUs:
    """``PeerStarvedUs peer`` (Decision/Trace.hs:9): traced by the Genesis decision only."""

    peer: Hashable


#: Haskell ``data TraceDecisionEvent peer header`` (Decision/Trace.hs:7-9).
type TraceDecisionEvent = PeersFetch | PeerStarvedUs


# ---------------------------------------------------------------------------
# The variables the loop reads
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FetchTriggerVariables:
    """The variables whose change re-runs the decision (S:307-322). Each is an STM read.

    A level trigger, not an edge trigger: the loop re-evaluates some time
    after one or more changes, not once per change.

    Attributes:
        read_state_current_chain: ``readStateCurrentChain``.
        read_state_candidate_chains: ``readStateCandidateChains``: peer to candidate.
        read_state_peer_status: ``readStatePeerStatus``: peer to ``PeerFetchStatus``.
        read_state_chain_comparison: ``readStateChainComparison``.
    """

    read_state_current_chain: Callable[[Transaction], AnchoredFragment[Any]]
    read_state_candidate_chains: Callable[[Transaction], Mapping[Any, AnchoredFragment[Any]]]
    read_state_peer_status: Callable[[Transaction], Mapping[Any, PeerFetchStatus]]
    read_state_chain_comparison: Callable[[Transaction], WithFingerprint[ChainComparison[Any]]]


@dataclass(frozen=True, slots=True)
class FetchNonTriggerVariables:
    """The variables the decision reads without waiting on them (S:324-335).

    Attributes:
        read_state_fetched_blocks: ``readStateFetchedBlocks``.
        read_state_peer_state_vars: ``readStatePeerStateVars``.
        read_state_peer_gsvs: ``readStatePeerGSVs``.
        read_state_fetch_mode: ``readStateFetchMode``.
        read_state_fetched_max_slot_no: ``readStateFetchedMaxSlotNo``.
        read_state_chain_sel_starvation: ``readStateChainSelStarvation``.
    """

    read_state_fetched_blocks: Callable[[Transaction], Callable[[PointOrOrigin], bool]]
    read_state_peer_state_vars: Callable[[Transaction], Mapping[Any, FetchClientStateVars]]
    read_state_peer_gsvs: Callable[[Transaction], Mapping[Any, PeerGSV]]
    read_state_fetch_mode: Callable[[Transaction], FetchMode]
    read_state_fetched_max_slot_no: Callable[[Transaction], MaxSlotNo]
    read_state_chain_sel_starvation: Callable[[Transaction], ChainSelStarvation]


@dataclass(frozen=True, slots=True)
class FetchStateFingerprint:
    """What the loop compares to see whether anything it decides on has changed (S:338-344).

    Value equality, as ``deriving Eq``: the mappings compare as mappings.

    Attributes:
        current: ``Maybe (Point block)``: the current chain's head point
            (``None`` only in the initial fingerprint).
        candidates: each peer's candidate head point.
        statuses: each peer's fetch status.
        comparison: the chain comparison's ``Fingerprint``.
    """

    current: PointOrOrigin | None
    candidates: Mapping[Any, PointOrOrigin]
    statuses: Mapping[Any, PeerFetchStatus]
    comparison: int


#: ``initialFetchStateFingerprint`` (S:346-352).
INITIAL_FETCH_STATE_FINGERPRINT = FetchStateFingerprint(
    current=None, candidates={}, statuses={}, comparison=Fingerprint(0)
)


def update_fetch_state_fingerprint_peer_status(
    statuses: Sequence[tuple[Any, PeerFetchStatus]], fingerprint: FetchStateFingerprint
) -> FetchStateFingerprint:
    """Fold the statuses the loop just set into the fingerprint.

    ``Map.union (Map.fromList statuses') statuses``: left-biased, so a new
    status overrides the old; with a peer listed twice ``Map.fromList`` keeps
    the last.

    Haskell: ``updateFetchStateFingerprintPeerStatus`` (S:354-364).
    """
    new = dict(statuses)  # Map.fromList: the last duplicate wins
    merged = {**fingerprint.statuses, **new}  # Map.union new old: left overrides right
    return FetchStateFingerprint(
        current=fingerprint.current,
        candidates=fingerprint.candidates,
        statuses=merged,
        comparison=fingerprint.comparison,
    )


@dataclass(frozen=True, slots=True)
class FetchStateSnapshot:
    """``data FetchStateSnapshot peer header block m`` (S:366-383).

    The domain of ``peer_chains`` is a subset of the domains of
    ``peer_states`` and ``peer_gsvs`` (S:368-369).

    Attributes:
        current_chain: ``fetchStateCurrentChain``.
        peer_chains: ``fetchStatePeerChains``.
        peer_states: ``fetchStatePeerStates``: peer to ``(status, in flight, state vars)``.
        peer_gsvs: ``fetchStatePeerGSVs``.
        fetched_blocks: ``fetchStateFetchedBlocks``.
        fetch_mode: ``fetchStateFetchMode``.
        fetched_max_slot_no: ``fetchStateFetchedMaxSlotNo``.
        chain_sel_starvation: ``fetchStateChainSelStarvation``.
        chain_comparison: ``fetchStateChainComparison``.
    """

    current_chain: AnchoredFragment[Any]
    peer_chains: Mapping[Any, AnchoredFragment[Any]]
    peer_states: Mapping[Any, tuple[PeerFetchStatus, PeerFetchInFlight, FetchClientStateVars]]
    peer_gsvs: Mapping[Any, PeerGSV]
    fetched_blocks: Callable[[PointOrOrigin], bool]
    fetch_mode: FetchMode
    fetched_max_slot_no: MaxSlotNo
    chain_sel_starvation: ChainSelStarvation
    chain_comparison: ChainComparison[Any]


def read_state_variables(
    tx: Transaction,
    triggers: FetchTriggerVariables,
    non_triggers: FetchNonTriggerVariables,
    grace_period_var: TVar,
    fingerprint: FetchStateFingerprint,
) -> tuple[FetchStateSnapshot, bool, FetchStateFingerprint]:
    """Wait for a trigger to change (or the grace period to end), then snapshot everything.

    Reads the four trigger variables and the grace ``TVar``, builds the new
    fingerprint, and ``retry``-es while it equals ``fingerprint`` and the
    grace period has not run out. Only then are the non-trigger variables
    read, with ``readFetchClientState`` for each client. Returns the
    snapshot, whether the grace period had run out, and the new fingerprint.

    Haskell: ``readStateVariables`` (S:385-441), an ``STM`` action.
    """
    current_chain = triggers.read_state_current_chain(tx)
    peer_chains = triggers.read_state_candidate_chains(tx)
    peer_status = triggers.read_state_peer_status(tx)
    chain_comparison = triggers.read_state_chain_comparison(tx)
    grace_period_expired = bool(tx.read(grace_period_var))

    new_fingerprint = FetchStateFingerprint(
        current=current_chain.head_point(),  # Just (castPoint (AF.headPoint current))
        candidates={p: c.head_point() for p, c in peer_chains.items()},
        statuses=dict(peer_status),
        comparison=chain_comparison.get_fingerprint,
    )

    # The fingerprint changed, or block until it does.
    check(grace_period_expired or new_fingerprint != fingerprint)

    peer_states = {
        p: read_fetch_client_state(tx, v)
        for p, v in non_triggers.read_state_peer_state_vars(tx).items()
    }
    peer_gsvs = non_triggers.read_state_peer_gsvs(tx)
    fetched_blocks = non_triggers.read_state_fetched_blocks(tx)
    fetch_mode = non_triggers.read_state_fetch_mode(tx)
    fetched_max_slot_no = non_triggers.read_state_fetched_max_slot_no(tx)
    chain_sel_starvation = non_triggers.read_state_chain_sel_starvation(tx)

    snapshot = FetchStateSnapshot(
        current_chain=current_chain,
        peer_chains=peer_chains,
        peer_states=peer_states,
        peer_gsvs=peer_gsvs,
        fetched_blocks=fetched_blocks,
        fetch_mode=fetch_mode,
        fetched_max_slot_no=fetched_max_slot_no,
        chain_sel_starvation=chain_sel_starvation,
        chain_comparison=chain_comparison.forget_fingerprint,
    )
    return snapshot, grace_period_expired, new_fingerprint


# ---------------------------------------------------------------------------
# Decisions on a snapshot, and acting on them
# ---------------------------------------------------------------------------


def _monotonic_pico() -> int:
    """``getMonotonicTime`` in picoseconds, on ``vibe.core.timer``'s real clock (M7.2.14).

    A test passes its own ``clock`` instead (a ``SimClock``'s ``monotonic_ns``
    times 1000 gives simulated time).
    """
    return get_monotonic_time_ns() * 1000


#: ``(PeersOrder, PeersOrder -> m (), peer -> m ())``: the Genesis decision's handlers.
type PeersOrderHandlers = tuple[PeersOrder, Callable[[PeersOrder], None], Callable[[Any], Any]]


def fetch_decisions_for_state_snapshot(
    decision_tracer: Callable[[TraceDecisionEvent], None],
    policy: FetchDecisionPolicy[Any],
    snapshot: FetchStateSnapshot,
    peers_order_handlers: PeersOrderHandlers,
    *,
    clock: Callable[[], int] = _monotonic_pico,
) -> list[tuple[FetchDecision[FetchRequest[Any]], PeerInfo[Any, Any, Any]]]:
    """Rearrange the snapshot into the decision's input and decide.

    The peers are those present in the candidate chains, the client states
    and the GSVs, in ascending peer order (``Map.toList`` of two
    ``Map.intersectionWith``). Each is ``(candidate, PeerInfo(status, in
    flight, gsv, peer, extra=(state vars, peer)))``. A Praos fetch mode
    runs :func:`~vibe.cardano.network.blockfetch_decision.fetch_decisions`;
    ``GenesisFetchMode`` runs
    :func:`~vibe.cardano.network.blockfetch_decision_genesis.fetch_decisions_genesis_m`
    with the tracer, the starvation, the ``PeersOrder`` handlers and
    ``clock`` (``getMonotonicTime``, picoseconds).

    Haskell: ``fetchDecisionsForStateSnapshot`` (S:204-281).
    """
    _assert(
        set(snapshot.peer_chains) <= set(snapshot.peer_states),
        "fetchDecisionsForStateSnapshot: a candidate peer has no client state",
    )
    _assert(
        set(snapshot.peer_states) <= set(snapshot.peer_gsvs),
        "fetchDecisionsForStateSnapshot: a client peer has no GSV",
    )
    chains = snapshot.peer_chains
    states = snapshot.peer_states
    gsvs = snapshot.peer_gsvs
    peer_chains_and_peer_info = []
    for peer in sorted(p for p in chains if p in states and p in gsvs):
        status, in_flight, state_vars = states[peer]
        peer_chains_and_peer_info.append(
            (
                chains[peer],
                PeerInfo(
                    status=status,
                    in_flight=in_flight,
                    gsv=gsvs[peer],
                    peer=peer,
                    extra=(state_vars, peer),
                ),
            )
        )
    mode = snapshot.fetch_mode
    if isinstance(mode, PraosFetchMode):
        return fetch_decisions(
            policy,
            snapshot.chain_comparison,
            mode,
            snapshot.current_chain,
            snapshot.fetched_blocks,
            snapshot.fetched_max_slot_no,
            peer_chains_and_peer_info,
        )
    if isinstance(mode, GenesisFetchMode):
        # Imported here: the Genesis module imports PeersOrder and the trace from this one.
        from vibe.cardano.network.blockfetch_decision_genesis import fetch_decisions_genesis_m

        return fetch_decisions_genesis_m(
            decision_tracer,
            policy,
            snapshot.chain_comparison,
            snapshot.current_chain,
            snapshot.fetched_blocks,
            snapshot.fetched_max_slot_no,
            snapshot.chain_sel_starvation,
            peers_order_handlers,
            peer_chains_and_peer_info,
            clock=clock,
        )
    raise TypeError(f"fetchDecisionsForStateSnapshot: not a FetchMode: {mode!r}")


def fetch_logic_iteration_act(
    client_state_tracer: Callable[[TraceLabelPeer[Any, Any]], None],
    policy: FetchDecisionPolicy[Any],
    decisions: Sequence[
        tuple[FetchDecision[FetchRequest[Any]], PeerGSV, FetchClientStateVars, Any]
    ],
) -> list[tuple[Any, PeerFetchStatus]]:
    """Post each accepted request to its peer's client, in decision order; declines are skipped.

    Returns ``(peer, status)`` for each request posted: the status
    ``addNewFetchRequest`` left.

    Haskell: ``fetchLogicIterationAct`` (S:288-304).
    """
    out: list[tuple[Any, PeerFetchStatus]] = []
    for decision, gsvs, state_vars, peer in decisions:
        if isinstance(decision, FetchDecline):
            continue

        def trace(event: Any, _peer: Any = peer) -> None:
            client_state_tracer(TraceLabelPeer(_peer, event))

        status = add_new_fetch_request(trace, policy.block_fetch_size, decision, gsvs, state_vars)
        out.append((peer, status))
    return out


def _fetch_request_points(request: FetchRequest[Any]) -> list[Point]:
    """``fetchRequestPoints`` (S:194-199): the points of every header, fragments in order, oldest first."""
    return [block_point(h) for fragment in request.fragments for h in fragment.to_oldest_first()]


def fetch_logic_iteration(
    decision_tracer: Callable[[TraceDecisionEvent], None],
    client_state_tracer: Callable[[TraceLabelPeer[Any, Any]], None],
    policy: FetchDecisionPolicy[Any],
    triggers: FetchTriggerVariables,
    non_triggers: FetchNonTriggerVariables,
    fingerprint: FetchStateFingerprint,
    peers_order_var: TVar,
    demote_csj_dynamo: Callable[[Any], Any],
    *,
    clock: Callable[[], int] = _monotonic_pico,
) -> tuple[FetchStateFingerprint, FetchMode]:
    """One iteration: wait for a change, decide, trace, post the requests.

    The grace period re-triggers the decision even with no change, which can
    move the download to another peer when every chain-sync client is
    blocked on the forecast horizon and the current block-fetch peer sends
    nothing. Returns the fingerprint with the posted statuses folded in, and
    the snapshot's fetch mode (which sets the loop interval). ``clock`` is
    ``getMonotonicTime`` for the Genesis decision; ``demote_csj_dynamo``
    must be synchronous (only the Genesis decision calls it).

    Haskell: ``fetchLogicIteration`` (S:122-199).
    """
    grace_period_var = register_delay(policy.bulk_sync_grace_period / PICO)
    snapshot, grace_period_expired, fingerprint2 = atomically(
        lambda tx: read_state_variables(tx, triggers, non_triggers, grace_period_var, fingerprint),
        max_retries=BLOCKING,
    )
    peers_order = peers_order_var.value  # readTVarIO

    _assert(
        grace_period_expired or fingerprint2 != fingerprint,
        "fetchLogicIteration: woke with an unchanged fingerprint",
    )

    def write_peers_order(order: PeersOrder) -> None:
        def stm(tx: Transaction) -> None:
            tx.write(peers_order_var, order)

        atomically(stm)

    decisions = fetch_decisions_for_state_snapshot(
        decision_tracer,
        policy,
        snapshot,
        (peers_order, write_peers_order, demote_csj_dynamo),
        clock=clock,
    )

    decision_tracer(
        PeersFetch(
            tuple(
                TraceLabelPeer(
                    info.peer,
                    decision
                    if isinstance(decision, FetchDecline)
                    else _fetch_request_points(decision),
                )
                for decision, info in decisions
            )
        )
    )

    # swizzleReqVar (d, (_, _, g, _, (rq, p))) = (d, g, rq, p)
    status_updates = fetch_logic_iteration_act(
        client_state_tracer,
        policy,
        [(decision, info.gsv, info.extra[0], info.extra[1]) for decision, info in decisions],
    )
    fingerprint3 = update_fetch_state_fingerprint_peer_status(status_updates, fingerprint2)
    return fingerprint3, snapshot.fetch_mode


def _sleep_pico(delay: int) -> None:
    """``threadDelay`` in picoseconds; a non-positive delay returns at once."""
    if delay > 0:
        time.sleep(delay / PICO)


def fetch_logic_iterations(
    decision_tracer: Callable[[TraceDecisionEvent], None],
    client_state_tracer: Callable[[TraceLabelPeer[Any, Any]], None],
    policy: FetchDecisionPolicy[Any],
    triggers: FetchTriggerVariables,
    non_triggers: FetchNonTriggerVariables,
    demote_csj_dynamo: Callable[[Any], Any],
    *,
    stop: Callable[[], bool] | None = None,
    clock: Callable[[], int] = _monotonic_pico,
    sleep: Callable[[int], None] = _sleep_pico,
) -> None:
    """Run :func:`fetch_logic_iteration` forever, at most once per decision interval.

    After each iteration it sleeps ``loopInterval - delta`` (``delta`` the
    iteration's own time; nothing when that is not positive), the interval
    being the policy's Genesis or Praos one by the snapshot's fetch mode.

    Runs until an exception ends it: in the node, ``AsyncCancelled`` from the
    thread's owner. ``stop`` (vibe-only, for tests) is checked after each
    iteration; ``clock`` and ``sleep`` (picoseconds) are the monotonic clock
    and ``threadDelay``; the same ``clock`` is the Genesis decision's
    ``getMonotonicTime``.

    Haskell: ``fetchLogicIterations`` (S:57-107) with ``iterateForever`` (S:110-111).
    """
    peers_order_var = TVar(INITIAL_PEERS_ORDER)
    fingerprint = INITIAL_FETCH_STATE_FINGERPRINT
    while True:
        start = clock()
        fingerprint, fetch_mode = fetch_logic_iteration(
            decision_tracer,
            client_state_tracer,
            policy,
            triggers,
            non_triggers,
            fingerprint,
            peers_order_var,
            demote_csj_dynamo,
            clock=clock,
        )
        end = clock()
        delta = end - start
        if isinstance(fetch_mode, GenesisFetchMode):
            loop_interval = policy.decision_loop_interval_genesis
        else:
            loop_interval = policy.decision_loop_interval_praos
        # Limit decision is made once every decisionLoopInterval; threadDelay of
        # a non-positive time returns at once.
        if loop_interval - delta > 0:
            sleep(loop_interval - delta)
        if stop is not None and stop():
            return
