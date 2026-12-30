"""The block-fetch decision loop's pieces against ``Ouroboros.Network.BlockFetch.State``.

Haskell: ouroboros-network f4bf3dd0,
``ouroboros-network/lib/Ouroboros/Network/BlockFetch/State.hs`` (S):

* ``readStateVariables`` (S:385-441): waits (``check``) until the trigger
  variables' fingerprint changes or the grace period ends; the non-trigger
  variables are read only after the check, so their changes do not wake it
  (S:307-335).
* ``updateFetchStateFingerprintPeerStatus`` (S:354-364): ``Map.union
  (Map.fromList new) old``, left-biased.
* ``fetchDecisionsForStateSnapshot`` (S:204-281): ``Map.toList`` of two
  ``Map.intersectionWith``, so the peers present in all three maps in
  ascending ``Ord``, and the Praos ``fetchDecisions``.
* ``fetchLogicIterationAct`` (S:288-304): a list comprehension over ``Right``
  decisions, in decision order.
* ``fetchLogicIteration`` (S:122-199): ``registerDelay bulkSyncGracePeriod``,
  the ``PeersFetch`` trace, the posted statuses folded into the fingerprint.
* ``fetchLogicIterations`` (S:85-107): ``threadDelay (loopInterval - delta)``.
* The ``GenesisFetchMode`` branch (S:254-263) runs ``fetchDecisionsGenesisM``,
  tested in ``test_blockfetch_decision_genesis.py``; here only the dispatch.

``registerDelay`` and ``timeout`` (io-classes ``MonadTimer.SI``) are
:mod:`vibe.core.timer`, tested at the end.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Any

import pytest

from vibe.cardano.network import blockfetch_client_state
from vibe.cardano.network.anchored_fragment import Anchor, AnchoredFragment, AnchorGenesis
from vibe.cardano.network.block import NO_MAX_SLOT_NO, ORIGIN, HeaderFields, Origin, block_point
from vibe.cardano.network.blockfetch.consensus_interface import (
    GENESIS_FETCH_MODE,
    ChainSelStarvationEndedAt,
    Fingerprint,
    PraosFetchMode,
    WithFingerprint,
    initial_with_fingerprint,
)
from vibe.cardano.network.blockfetch_client_state import (
    PEER_FETCH_STATUS_BUSY,
    PEER_FETCH_STATUS_SHUTDOWN,
    AddedFetchRequest,
    FetchRequest,
    IsIdle,
    PeerFetchStatusReady,
    TraceLabelPeer,
    new_fetch_client_state_vars,
)
from vibe.cardano.network.blockfetch_decision import (
    FetchDecisionPolicy,
    FetchDeclineChainNotPlausible,
    FetchDeclineConcurrencyLimit,
    FetchDeclineInFlightOtherPeer,
    FetchDeclinePeerStarting,
    fetch_decisions,
)
from vibe.cardano.network.blockfetch_state import (
    INITIAL_FETCH_STATE_FINGERPRINT,
    INITIAL_PEERS_ORDER,
    FetchNonTriggerVariables,
    FetchStateFingerprint,
    FetchStateSnapshot,
    FetchTriggerVariables,
    PeersFetch,
    PeersOrder,
    fetch_decisions_for_state_snapshot,
    fetch_logic_iteration,
    fetch_logic_iteration_act,
    fetch_logic_iterations,
    read_state_variables,
    update_fetch_state_fingerprint_peer_status,
)
from vibe.cardano.network.peer_gsv import DEFAULT_GSV, PICO
from vibe.core.stm import BLOCKING, Transaction, TVar, atomically
from vibe.core.timer import register_delay, timeout

pytestmark = pytest.mark.unit

MS = PICO // 1000


@dataclass(frozen=True, slots=True)
class Hdr:
    slot: int
    n: int
    fork: int = 0

    def get_header_fields(self) -> HeaderFields:
        return HeaderFields(
            slot=self.slot,
            block_no=self.n,
            hash=bytes([self.fork]) + self.n.to_bytes(31, "big"),
        )


def chain(n: int, fork: int = 0, anchor: Any = None) -> AnchoredFragment[Hdr]:
    return AnchoredFragment.from_oldest_first(
        AnchorGenesis() if anchor is None else anchor, [Hdr(i, i, fork) for i in range(1, n + 1)]
    )


def _bno(af: AnchoredFragment[Hdr]) -> int:
    b = af.head_block_no()
    return -1 if isinstance(b, Origin) else b


class HeadBlockNoComparison:
    """``sampleBlockFetchPolicy1``'s chain comparison (Examples.hs:330-334)."""

    def plausible_candidate_chain(self, cur: Any, cand: Any) -> bool:
        return _bno(cand) > _bno(cur)

    def compare_candidate_chains(self, a: Any, b: Any) -> int:
        x, y = _bno(a), _bno(b)
        return (x > y) - (x < y)


COMPARISON = HeadBlockNoComparison()


def policy(*, peer_hash: Any = None, grace: int = 10 * PICO) -> FetchDecisionPolicy[Hdr]:
    """The ``blockFetchExample1`` configuration (Examples.hs:267-277) as a policy."""
    kw: dict[str, Any] = {} if peer_hash is None else {"peer_hash": peer_hash}
    return FetchDecisionPolicy(
        max_in_flight_reqs_per_peer=10,
        max_concurrency_bulk_sync=1,
        max_concurrency_deadline=2,
        decision_loop_interval_genesis=40 * MS,
        decision_loop_interval_praos=10 * MS,
        peer_salt=0,
        bulk_sync_grace_period=grace,
        block_fetch_size=lambda _h: 2000,
        **kw,
    )


class Vars:
    """Every variable the loop reads, as plain ``TVar`` s."""

    def __init__(self) -> None:
        self.current = TVar(chain(0))
        self.candidates = TVar({1: chain(3)})
        self.statuses = TVar({1: PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)})
        self.comparison = TVar(initial_with_fingerprint(COMPARISON))
        self.fetched = TVar(frozenset({ORIGIN}))
        self.state_vars = TVar({1: new_fetch_client_state_vars()})
        self.gsvs = TVar({1: DEFAULT_GSV})
        self.mode = TVar(PraosFetchMode.FetchModeBulkSync)
        self.max_slot = TVar(NO_MAX_SLOT_NO)
        self.starvation = TVar(ChainSelStarvationEndedAt(0))
        self.reads: list[str] = []

    def triggers(self) -> FetchTriggerVariables:
        return FetchTriggerVariables(
            read_state_current_chain=lambda tx: tx.read(self.current),
            read_state_candidate_chains=lambda tx: tx.read(self.candidates),
            read_state_peer_status=lambda tx: tx.read(self.statuses),
            read_state_chain_comparison=lambda tx: tx.read(self.comparison),
        )

    def non_triggers(self) -> FetchNonTriggerVariables:
        def fetched(tx: Transaction) -> Any:
            s = tx.read(self.fetched)
            return lambda p: p in s

        return FetchNonTriggerVariables(
            read_state_fetched_blocks=fetched,
            read_state_peer_state_vars=lambda tx: tx.read(self.state_vars),
            read_state_peer_gsvs=lambda tx: tx.read(self.gsvs),
            read_state_fetch_mode=lambda tx: tx.read(self.mode),
            read_state_fetched_max_slot_no=lambda tx: tx.read(self.max_slot),
            read_state_chain_sel_starvation=lambda tx: tx.read(self.starvation),
        )


def _write(var: TVar, value: Any) -> None:
    atomically(lambda tx: tx.write(var, value))


def _fingerprint(v: Vars) -> FetchStateFingerprint:
    _, _, fp = atomically(
        lambda tx: read_state_variables(
            tx, v.triggers(), v.non_triggers(), TVar(False), INITIAL_FETCH_STATE_FINGERPRINT
        )
    )
    return fp


class _Waiter:
    """``atomically (readStateVariables ...)`` in its own thread."""

    def __init__(self, v: Vars, grace: TVar, fp: FetchStateFingerprint) -> None:
        self.result: Any = None
        self.done = threading.Event()

        def run() -> None:
            self.result = atomically(
                lambda tx: read_state_variables(tx, v.triggers(), v.non_triggers(), grace, fp),
                max_retries=BLOCKING,
            )
            self.done.set()

        threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------------------
# readStateVariables (S:385-441)
# ---------------------------------------------------------------------------


def test_initial_fingerprint_always_differs() -> None:
    """``initialFetchStateFingerprint`` has ``Nothing`` for the current chain (S:346-352), and
    ``readStateVariables`` sets ``Just (headPoint current)`` (S:410), so the first read never waits.
    """
    v = Vars()
    snapshot, expired, fp = atomically(
        lambda tx: read_state_variables(
            tx, v.triggers(), v.non_triggers(), TVar(False), INITIAL_FETCH_STATE_FINGERPRINT
        )
    )
    assert not expired
    assert fp == FetchStateFingerprint(
        current=ORIGIN,
        candidates={1: block_point(Hdr(3, 3))},
        statuses={1: PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)},
        comparison=Fingerprint(0),
    )
    assert INITIAL_FETCH_STATE_FINGERPRINT.current is None
    # The snapshot: client states via readFetchClientState (S:419-420), the comparison
    # without its fingerprint (S:438).
    sv = v.state_vars.value[1]
    assert snapshot.peer_states == {
        1: (blockfetch_client_state.PEER_FETCH_STATUS_STARTING, sv.in_flight_var.value, sv)
    }
    assert snapshot.chain_comparison is COMPARISON
    assert snapshot.fetch_mode is PraosFetchMode.FetchModeBulkSync
    assert snapshot.fetched_blocks(ORIGIN) and not snapshot.fetched_blocks(block_point(Hdr(1, 1)))


def _move_current(v: Vars) -> None:
    _write(v.current, chain(1))


def _move_candidate_head(v: Vars) -> None:
    _write(v.candidates, {1: chain(4)})


def _add_candidate(v: Vars) -> None:
    _write(v.candidates, {1: chain(3), 2: chain(2, fork=1)})


def _change_status(v: Vars) -> None:
    _write(v.statuses, {1: PEER_FETCH_STATUS_BUSY})


def _bump_comparison(v: Vars) -> None:
    _write(v.comparison, WithFingerprint(COMPARISON, Fingerprint(1)))


@pytest.mark.parametrize(
    "change",
    [_move_current, _move_candidate_head, _add_candidate, _change_status, _bump_comparison],
    ids=["current head", "candidate head", "new candidate", "status", "comparison fingerprint"],
)
def test_waits_until_a_trigger_changes(change: Any) -> None:
    """``check (gracePeriodExpired || fetchStateFingerprint' /= fetchStateFingerprint)`` (S:416)."""
    v = Vars()
    fp = _fingerprint(v)
    w = _Waiter(v, TVar(False), fp)
    time.sleep(0.1)
    assert not w.done.is_set()
    change(v)
    assert w.done.wait(2)
    _snapshot, expired, fp2 = w.result
    assert not expired
    assert fp2 != fp
    assert fp2 == _fingerprint(v)


def test_non_triggers_do_not_wake_it() -> None:
    """The non-trigger variables are read after the check (S:418-425): changing them,
    or a candidate fragment without moving its head (S:411 keeps only ``headPoint``),
    leaves the loop waiting.
    """
    v = Vars()
    fp = _fingerprint(v)
    w = _Waiter(v, TVar(False), fp)
    time.sleep(0.05)
    _write(v.gsvs, {1: DEFAULT_GSV, 2: DEFAULT_GSV})
    _write(v.fetched, frozenset({ORIGIN, block_point(Hdr(1, 1))}))
    _write(v.mode, PraosFetchMode.FetchModeDeadline)
    _write(v.max_slot, blockfetch_client_state.MaxSlotNo(1))
    _write(v.starvation, ChainSelStarvationEndedAt(5))
    _write(v.state_vars, {1: new_fetch_client_state_vars()})
    # Same head point, different anchor: the fingerprint is unchanged.
    h1 = Hdr(1, 1).get_header_fields()
    _write(
        v.candidates,
        {
            1: AnchoredFragment.from_oldest_first(
                Anchor(h1.slot, h1.hash, h1.block_no), [Hdr(2, 2), Hdr(3, 3)]
            )
        },
    )
    time.sleep(0.2)
    assert not w.done.is_set()
    _move_current(v)  # release the waiter
    assert w.done.wait(2)
    snapshot, _, _ = w.result
    # Once woken it reads the non-triggers' current values.
    assert snapshot.fetch_mode is PraosFetchMode.FetchModeDeadline
    assert set(snapshot.peer_gsvs) == {1, 2}


def test_grace_period_expiry_wakes_it_with_an_unchanged_fingerprint() -> None:
    """The grace ``TVar`` (S:146-150, S:405, S:416): on expiry it returns ``True`` and the same fingerprint."""
    v = Vars()
    fp = _fingerprint(v)
    grace = TVar(False)
    w = _Waiter(v, grace, fp)
    time.sleep(0.1)
    assert not w.done.is_set()
    _write(grace, True)
    assert w.done.wait(2)
    _snapshot, expired, fp2 = w.result
    assert expired
    assert fp2 == fp


# ---------------------------------------------------------------------------
# updateFetchStateFingerprintPeerStatus (S:354-364)
# ---------------------------------------------------------------------------


def test_status_update_is_left_biased_and_the_last_duplicate_wins() -> None:
    ready = PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)
    fp = FetchStateFingerprint(
        current=ORIGIN, candidates={1: ORIGIN}, statuses={1: ready, 2: ready}, comparison=7
    )
    got = update_fetch_state_fingerprint_peer_status(
        [(2, PEER_FETCH_STATUS_SHUTDOWN), (3, ready), (2, PEER_FETCH_STATUS_BUSY)], fp
    )
    assert got.statuses == {1: ready, 2: PEER_FETCH_STATUS_BUSY, 3: ready}
    assert (got.current, got.candidates, got.comparison) == (ORIGIN, {1: ORIGIN}, 7)
    assert fp.statuses == {1: ready, 2: ready}  # the old fingerprint is unchanged


# ---------------------------------------------------------------------------
# fetchDecisionsForStateSnapshot (S:204-281)
# ---------------------------------------------------------------------------


def _snapshot(
    chains: dict[Any, Any], states: dict[Any, Any], gsvs: dict[Any, Any], mode: Any
) -> FetchStateSnapshot:
    return FetchStateSnapshot(
        current_chain=chain(0),
        peer_chains=chains,
        peer_states=states,
        peer_gsvs=gsvs,
        fetched_blocks=lambda p: p == ORIGIN,
        fetch_mode=mode,
        fetched_max_slot_no=NO_MAX_SLOT_NO,
        chain_sel_starvation=ChainSelStarvationEndedAt(0),
        chain_comparison=COMPARISON,
    )


def _state() -> tuple[Any, Any, Any]:
    sv = new_fetch_client_state_vars()
    return (PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE), sv.in_flight_var.value, sv)


def test_snapshot_uses_the_peers_in_all_three_maps_in_peer_order() -> None:
    """``Map.toList (intersectionWith (intersectionWith chains states) gsvs)`` (S:274-281).

    Peers 1 and 2 have equal GSVs and, with a constant peer hash, compare
    ``EQ`` (``comparePeerGSV``'s 5% band falls back to the hash); the stable
    ``sortBy`` then keeps the input order, and bulk sync's concurrency of 1
    gives the request to the first. Inserted as 2 then 1, only the key order
    gives Haskell's answer. Peer 3 has no GSV, peer 4 no candidate: both dropped.
    """
    pol = policy(peer_hash=lambda _salt, _p: 0)
    s2, s1, s3, s4 = _state(), _state(), _state(), _state()
    snapshot = _snapshot(
        chains={2: chain(3), 1: chain(3), 3: chain(3)},
        states={2: s2, 1: s1, 3: s3, 4: s4},
        gsvs={2: DEFAULT_GSV, 1: DEFAULT_GSV, 4: DEFAULT_GSV},
        mode=PraosFetchMode.FetchModeBulkSync,
    )
    got = fetch_decisions_for_state_snapshot(
        lambda _e: None, pol, snapshot, (INITIAL_PEERS_ORDER, lambda _o: None, lambda _p: None)
    )

    def run(order: list[int]) -> Any:
        from vibe.cardano.network.blockfetch_decision import PeerInfo

        states = {1: s1, 2: s2}
        return fetch_decisions(
            pol,
            COMPARISON,
            PraosFetchMode.FetchModeBulkSync,
            snapshot.current_chain,
            snapshot.fetched_blocks,
            NO_MAX_SLOT_NO,
            [
                (
                    chain(3),
                    PeerInfo(states[p][0], states[p][1], DEFAULT_GSV, p, (states[p][2], p)),
                )
                for p in order
            ],
        )

    assert got == run([1, 2])
    assert got != run([2, 1])
    assert [info.peer for _d, info in got] == [1, 2]
    assert isinstance(got[0][0], FetchRequest)
    # Bulk sync: the same blocks were requested from peer 1 this round (D:968-979).
    assert isinstance(got[1][0], FetchDeclineInFlightOtherPeer)
    # extra = (state vars, peer) (S:281)
    assert got[0][1].extra == (s1[2], 1)


def test_genesis_snapshot_runs_the_genesis_decision() -> None:
    """``GenesisFetchMode -> fetchDecisionsGenesisM tracer policy ... peersOrderHandlers
    peerChainsAndPeerInfo`` (S:254-263): the same rearranged peers, the handlers and the clock.

    Peers 1 and 2 serve the same chain; the order is empty, so both are appended
    in key order, peer 1 gets the request and peer 2 the Genesis concurrency
    decline (DG:521-527). No block was in flight, so the order is written with
    ``start`` from the clock and peer 1 current (DG:216-223).
    """
    s1, s2 = _state(), _state()
    snapshot = _snapshot(
        chains={2: chain(3), 1: chain(3)},
        states={2: s2, 1: s1},
        gsvs={2: DEFAULT_GSV, 1: DEFAULT_GSV},
        mode=GENESIS_FETCH_MODE,
    )
    written: list[PeersOrder] = []
    got = fetch_decisions_for_state_snapshot(
        lambda _e: None,
        policy(),
        snapshot,
        (INITIAL_PEERS_ORDER, written.append, lambda _p: None),
        clock=lambda: 7 * MS,
    )
    assert [info.peer for _d, info in got] == [1, 2]
    assert isinstance(got[0][0], FetchRequest)
    assert [h.n for h in got[0][0].fragments[0].to_oldest_first()] == [1, 2, 3]
    assert got[1][0] == FetchDeclineConcurrencyLimit(GENESIS_FETCH_MODE, 1)
    assert got[0][1].extra == (s1[2], 1)
    assert written == [PeersOrder(current=1, all=(1, 2), start=7 * MS)]


def test_snapshot_subset_assertions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The two ``assert``s (S:237-241), checked only with ``ASSERTIONS`` on (the node is ``-asserts``)."""
    snapshot = _snapshot({1: chain(1)}, {}, {}, PraosFetchMode.FetchModeBulkSync)
    handlers = (INITIAL_PEERS_ORDER, lambda _o: None, lambda _p: None)
    assert fetch_decisions_for_state_snapshot(lambda _e: None, policy(), snapshot, handlers) == []
    monkeypatch.setattr(blockfetch_client_state, "ASSERTIONS", True)
    with pytest.raises(AssertionError):
        fetch_decisions_for_state_snapshot(lambda _e: None, policy(), snapshot, handlers)
    snapshot = _snapshot({}, {1: _state()}, {}, PraosFetchMode.FetchModeBulkSync)
    with pytest.raises(AssertionError):
        fetch_decisions_for_state_snapshot(lambda _e: None, policy(), snapshot, handlers)


# ---------------------------------------------------------------------------
# fetchLogicIterationAct (S:288-304)
# ---------------------------------------------------------------------------


def test_act_posts_requests_in_decision_order_and_skips_declines() -> None:
    events: list[Any] = []
    v1, v2, v3 = (new_fetch_client_state_vars() for _ in range(3))
    r2 = FetchRequest((chain(2),))
    r3 = FetchRequest((chain(1, fork=1),))
    out = fetch_logic_iteration_act(
        events.append,
        policy(),
        [
            (FetchDeclineChainNotPlausible(), DEFAULT_GSV, v1, 1),
            (r3, DEFAULT_GSV, v3, 3),
            (r2, DEFAULT_GSV, v2, 2),
        ],
    )
    assert [p for p, _ in out] == [3, 2]
    assert [(e.peer, type(e.event)) for e in events] == [
        (3, AddedFetchRequest),
        (2, AddedFetchRequest),
    ]
    assert events[0].event.request == r3 and events[1].event.request == r2
    assert atomically(lambda tx: v1.request_var.peek(tx)) is None
    assert atomically(lambda tx: v2.request_var.peek(tx)) == r2
    # The returned status is what addNewFetchRequest left (busyIfOverHighWatermark).
    assert out[1][1] == atomically(lambda tx: tx.read(v2.status_var))


# ---------------------------------------------------------------------------
# fetchLogicIteration (S:122-199) and fetchLogicIterations (S:57-107)
# ---------------------------------------------------------------------------


def test_iteration_traces_posts_and_folds_the_statuses() -> None:
    """One iteration over two peers on two forks (bulk sync, concurrency 1)."""
    v = Vars()
    sv1, sv2 = new_fetch_client_state_vars(), new_fetch_client_state_vars()
    ready = PeerFetchStatusReady(frozenset(), IsIdle.IS_IDLE)
    _write(v.candidates, {2: chain(2, fork=1), 1: chain(3)})
    _write(v.statuses, {1: ready, 2: ready})
    _write(v.state_vars, {2: sv2, 1: sv1})
    atomically(lambda tx: (tx.write(sv1.status_var, ready), tx.write(sv2.status_var, ready)))
    _write(v.gsvs, {1: DEFAULT_GSV, 2: DEFAULT_GSV})
    decisions: list[Any] = []
    client: list[Any] = []
    order = TVar(INITIAL_PEERS_ORDER)
    fp, mode = fetch_logic_iteration(
        decisions.append,
        client.append,
        policy(),
        v.triggers(),
        v.non_triggers(),
        INITIAL_FETCH_STATE_FINGERPRINT,
        order,
        lambda _p: None,
    )
    assert mode is PraosFetchMode.FetchModeBulkSync
    (trace,) = decisions
    assert isinstance(trace, PeersFetch)
    # Bulk sync orders by compareCandidateChains ascending, then duration (D:805-818):
    # peer 2's shorter chain first; peer 1 is then over the concurrency limit of 1.
    assert [d.peer for d in trace.decisions] == [2, 1]
    assert trace.decisions[0].event == [block_point(h) for h in chain(2, fork=1).to_oldest_first()]
    assert isinstance(trace.decisions[1].event, FetchDeclineConcurrencyLimit)
    assert [(e.peer, type(e.event)) for e in client] == [(2, AddedFetchRequest)]
    # The posted status is folded into the fingerprint (S:187-188).
    assert fp.statuses[2] == atomically(lambda tx: tx.read(sv2.status_var))
    assert fp.statuses[1] == ready
    assert order.value == INITIAL_PEERS_ORDER


def test_iteration_wakes_on_the_grace_period() -> None:
    """``registerDelay (bulkSyncGracePeriod ...)`` (S:150): with nothing changed, the
    iteration returns once the grace period has run out, with the same fingerprint.
    """
    v = Vars()
    fp = _fingerprint(v)
    start = time.monotonic()
    fp2, _ = fetch_logic_iteration(
        lambda _e: None,
        lambda _e: None,
        policy(grace=150 * MS),
        v.triggers(),
        v.non_triggers(),
        fp,
        TVar(INITIAL_PEERS_ORDER),
        lambda _p: None,
    )
    elapsed = time.monotonic() - start
    assert 0.14 <= elapsed < 2
    assert fp2.current == fp.current and fp2.candidates == fp.candidates


@pytest.mark.parametrize(
    ("mode", "delta", "slept"),
    [
        (PraosFetchMode.FetchModeBulkSync, 3 * MS, [7 * MS]),
        (PraosFetchMode.FetchModeDeadline, 1 * MS, [9 * MS]),
        (PraosFetchMode.FetchModeBulkSync, 10 * MS, []),
        (PraosFetchMode.FetchModeBulkSync, 25 * MS, []),
    ],
)
def test_loop_sleeps_the_rest_of_the_interval(mode: Any, delta: int, slept: list[int]) -> None:
    """``threadDelay (loopInterval - delta)`` with the Praos interval (S:100-106); a
    non-positive delay is no sleep.
    """
    v = Vars()
    _write(v.mode, mode)
    ticks = iter([0, delta])
    sleeps: list[int] = []
    fetch_logic_iterations(
        lambda _e: None,
        lambda _e: None,
        policy(),
        v.triggers(),
        v.non_triggers(),
        lambda _p: None,
        stop=lambda: True,
        clock=lambda: next(ticks),
        sleep=sleeps.append,
    )
    assert sleeps == slept


def test_loop_with_a_genesis_snapshot_sleeps_the_genesis_interval() -> None:
    """A ``GenesisFetchMode`` snapshot runs ``fetchDecisionsGenesisM`` and the loop sleeps
    ``decisionLoopIntervalGenesis - delta`` (S:95-106; 40 ms in the policy).

    The client has not started (``PeerFetchStatusStarting``), so the request is
    declined and no ``PeersOrder`` is written; the clock is read only at the start
    and end of the iteration (the starvation ended, so ``checkLastChainSelStarvation``
    does not read it, DG:284-286).
    """
    v = Vars()
    _write(v.mode, GENESIS_FETCH_MODE)
    ticks = iter([0, 3 * MS])
    sleeps: list[int] = []
    events: list[Any] = []
    fetch_logic_iterations(
        events.append,
        lambda _e: None,
        policy(),
        v.triggers(),
        v.non_triggers(),
        lambda _p: None,
        stop=lambda: True,
        clock=lambda: next(ticks),
        sleep=sleeps.append,
    )
    assert sleeps == [37 * MS]
    assert events == [PeersFetch((TraceLabelPeer(1, FetchDeclinePeerStarting()),))]


def test_peers_order_starts_empty() -> None:
    """``PeersOrder { Nothing, Time 0, Empty }`` (S:79-83)."""
    assert INITIAL_PEERS_ORDER == PeersOrder(current=None, all=(), start=0)


def test_trace_label_peer() -> None:
    assert TraceLabelPeer(1, "x") == TraceLabelPeer(1, "x") != TraceLabelPeer(2, "x")


# ---------------------------------------------------------------------------
# registerDelay and timeout (io-classes MonadTimer.SI)
# ---------------------------------------------------------------------------


def test_register_delay_becomes_true_and_wakes_waiters() -> None:
    var = register_delay(0.1)
    assert var.value is False
    start = time.monotonic()

    def wait(tx: Transaction) -> bool:
        if not tx.read(var):
            from vibe.core.stm import RetryTransaction

            raise RetryTransaction
        return True

    assert atomically(wait, max_retries=BLOCKING)
    assert 0.09 <= time.monotonic() - start < 1.5


def test_register_delay_of_zero_is_already_true() -> None:
    assert register_delay(0).value is True
    assert register_delay(-1).value is True


def test_timeout_expires_or_returns_the_result() -> None:
    gate = TVar(None)

    def read_gate(tx: Transaction) -> Any:
        x = tx.read(gate)
        if x is None:
            from vibe.core.stm import RetryTransaction

            raise RetryTransaction
        return x

    start = time.monotonic()
    assert timeout(0.1, read_gate) is None
    assert 0.09 <= time.monotonic() - start < 1.5
    assert timeout(0, read_gate) is None  # timeout 0 is Nothing at once

    threading.Timer(0.05, lambda: _write(gate, "open")).start()
    assert timeout(5, read_gate) == "open"
    assert timeout(-1, read_gate) == "open"  # a negative limit waits without bound
