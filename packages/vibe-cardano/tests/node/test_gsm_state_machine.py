"""The Genesis State Machine library (M7.3.19b): ``realGsmEntryPoints`` and its helpers.

Haskell: ``Ouroboros.Consensus.Node.GSM`` (GSM =
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/GSM.hs``,
ouroboros-consensus 88ae3dbc) and its test, ``Test.Consensus.GSM`` (T =
``ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/GSM.hs``).

The rig is T's ``setupGsm`` (T:160-187) and ``perform`` (T:445-490) under
``vibe.core.sim_clock.SimClock`` (io-sim's role, M7.2.14): a selection is
``Selection b s`` (block count, slot onset in seconds from the start, T:915),
a candidate is a block count (T:920), a candidate is better when it is longer
(``candidateOverSelection``, T:1081-1088), the selection is too old
``ageLimit`` = 10 s after its onset (``durationUntilTooOld``, T:1060-1079),
``minCaughtUpDuration`` is ``thrashLimit`` = 8 s (T:1063-1064), and the
anti-thundering-herd generator is ``Nothing`` (T:169) unless a test says
otherwise. After each action the GSM thread runs until it blocks, as
``yieldSeveralTimes`` lets it (T:453, :978-986).

Each scenario's expected states are traced by hand through GSM:231-437, and
for the T actions also through T's model (``fixupModelState``, T:793-894);
each test cites the lines. They are not Haskell answers: those come from the
M7.0.16 genesis-traces image (``realGsmEntryPoints`` under IOSim on T's
generated action sequences), frozen in ``tests/conformance/vectors/genesis/gsm-{run,gen}.jsonl``
and replayed row by row by ``tests/conformance/genesis/test_gsm_vectors.py``.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as hst

from vibe.cardano.consensus.blockchain_time import (
    RelativeTime,
    SlotLength,
    SystemStart,
)
from vibe.cardano.consensus.hardfork.history.era_params import default_era_params
from vibe.cardano.consensus.hardfork.history.summary import (
    Shape,
    Summary,
    Transitions,
    never_forks_summary,
    summarize,
)
from vibe.cardano.network.block import ORIGIN
from vibe.cardano.network.blockfetch.consensus_interface import LedgerStateJudgement
from vibe.cardano.node.gsm import (
    ALREADY,
    CANDIDATE_DOES_NOT_INTERSECT,
    DEFAULT_MAX_CAUGHT_UP_AGE,
    MARKER_FILE,
    After,
    CandidateVersusSelection,
    GsmEventEnterCaughtUp,
    GsmEventInitializedInCaughtUp,
    GsmEventInitializedInPreSyncing,
    GsmEventLeaveCaughtUp,
    GsmEventPreSyncingToSyncing,
    GsmEventSyncingToPreSyncing,
    GsmState,
    MarkerFileView,
    WhetherCandidateIsBetter,
    WrapDurationUntilTooOld,
    clock_system_time_current,
    gsm_event_for_machine,
    gsm_event_metric,
    gsm_event_namespace,
    gsm_event_severity,
    gsm_state_to_ledger_judgement,
    initialization_gsm_state,
    real_duration_until_too_old,
    real_gsm_entry_points,
    real_marker_file_view,
)
from vibe.cardano.storage.fs.api import FsError, FsErrorType, MountPoint
from vibe.cardano.storage.fs.io import io_has_fs
from vibe.cardano.testing.fakes.fs import SimHasFS
from vibe.cardano.testing.gsm_harness import (
    ABSENT,
    AGE_LIMIT,
    PEERS,
    PRESENT,
    THRASH_LIMIT,
    PeerState,
    Rig,
    Selection,
)
from vibe.core import stm
from vibe.core.sim_clock import SimClock


def _always(_peers: frozenset[str], _tx: stm.Transaction) -> bool:
    return True


def _some_peer(peers: frozenset[str], _tx: stm.Transaction) -> bool:
    return len(peers) > 0


@pytest.fixture
def sim() -> Any:
    with SimClock() as s:
        yield s


# --- realGsmEntryPoints ------------------------------------------------------------


def test_yield_regression_flicker(sim: SimClock) -> None:
    """``prop_yield_regression`` (T:95-114): both flicker writes happen during ``ExtendSelection``.

    YoungEnough, HAA always. The selection (0, 0) is too old at 10 s; after
    6.1 s, ``ExtendSelection (S (-4))`` makes it (1, -4), too old since 6 s,
    so ``blockWhileCaughtUpHelper`` gives ``Already`` at once (GSM:353-357);
    the GSM leaves to ``PreSyncing`` (GSM:271-279), the HAA holds (GSM:281-288),
    Amara idles with a candidate of 1 block, not longer than the selection,
    so it is ``CaughtUp`` again (GSM:377-407). The model agrees: a flicker
    (T:820-823). ReadMarker and the final state: Present, CaughtUp.
    """
    r = Rig(sim, _always, LedgerStateJudgement.YOUNG_ENOUGH)
    r.start()
    r.new_candidate("Amara", 1)
    r.start_idling("Amara")
    r.time_passes(61)
    assert (r.state, r.marker) == (GsmState.CAUGHT_UP, PRESENT)
    r.extend_selection(-4)
    assert r.marker == PRESENT
    assert r.state is GsmState.CAUGHT_UP
    sel = Selection(1, -4)
    assert r.events == [
        GsmEventInitializedInCaughtUp(),
        GsmEventLeaveCaughtUp(sel, ALREADY),
        GsmEventPreSyncingToSyncing(),
        GsmEventEnterCaughtUp(1, sel),
    ]
    # Leaving: marker off first, then the state (GSM:275-276); entering: state first, then the
    # marker (GSM:306-307).
    assert r.calls == [
        ("mark", False),
        ("write", GsmState.PRE_SYNCING),
        ("write", GsmState.SYNCING),
        ("write", GsmState.CAUGHT_UP),
        ("mark", True),
    ]


def test_a_full_cycle_with_the_hold_and_a_disconnect(sim: SimClock) -> None:
    """TooOld start, HAA iff some peer, then PreSyncing -> Syncing -> CaughtUp -> ... -> PreSyncing.

    Hand trace (GSM:281-315, :317-375; model T:797-894 gives the same states):

    * t=0 NewCandidate Amara +2: HAA holds, Syncing; Amara is not idle (stage 1).
    * StartIdling Amara: its 2 blocks beat the selection's 0 (stage 2).
    * ExtendSelection +1 twice: selection (2, -9), Amara is not better: CaughtUp
      at t=0, marker Present, then the 8 s hold (GSM:310-313).
    * TimePasses 5 s: still in the hold.
    * TimePasses 4 s (t=9): at t=8 the hold ends; the selection was too old since
      t=1, so ``Already``: PreSyncing, the HAA, Syncing, caught up again at t=8
      (a flicker, T:820-823), hold until t=16.
    * Disconnect Amara: no HAA, but the GSM is in its hold: CaughtUp.
    * TimePasses 8 s (t=17): the hold ends at 16, too old: PreSyncing, and no HAA.
    * NewCandidate Bao +1 (3 blocks): Syncing. ModifyCandidate Bao -1 (2 blocks,
      not idling). StartIdling Bao: CaughtUp.
    """
    r = Rig(sim, _some_peer, LedgerStateJudgement.TOO_OLD)
    r.start()
    assert (r.state, r.marker) == (GsmState.PRE_SYNCING, ABSENT)
    r.new_candidate("Amara", 2)
    assert r.state is GsmState.SYNCING
    r.start_idling("Amara")
    assert r.state is GsmState.SYNCING
    r.extend_selection(1)
    assert r.state is GsmState.SYNCING
    r.extend_selection(1)
    assert (r.state, r.marker) == (GsmState.CAUGHT_UP, PRESENT)
    r.time_passes(50)
    assert r.state is GsmState.CAUGHT_UP
    r.time_passes(40)
    assert (r.state, r.marker) == (GsmState.CAUGHT_UP, PRESENT)
    r.disconnect("Amara")
    assert r.state is GsmState.CAUGHT_UP
    r.time_passes(80)
    assert (r.state, r.marker) == (GsmState.PRE_SYNCING, ABSENT)
    r.new_candidate("Bao", 1)
    assert r.state is GsmState.SYNCING
    r.modify_candidate("Bao", -1)
    assert r.state is GsmState.SYNCING
    r.start_idling("Bao")
    assert (r.state, r.marker) == (GsmState.CAUGHT_UP, PRESENT)
    assert r.kinds() == [
        "GsmEventInitializedInPreSyncing",
        "GsmEventPreSyncingToSyncing",
        "GsmEventEnterCaughtUp",
        "GsmEventLeaveCaughtUp",
        "GsmEventPreSyncingToSyncing",
        "GsmEventEnterCaughtUp",
        "GsmEventLeaveCaughtUp",
        "GsmEventPreSyncingToSyncing",
        "GsmEventEnterCaughtUp",
    ]


def test_the_hold_lasts_exactly_min_caught_up_duration(sim: SimClock) -> None:
    """``SI.threadDelay minCaughtUpDuration`` after entering CaughtUp (GSM:310-313), then ``Already``.

    The selection (2, -9) is too old from t=1; CaughtUp is entered at t=0,
    so it is left at t=8 exactly, with no HAA left: PreSyncing.
    """
    haa = stm.TVar(True)
    r = Rig(sim, lambda _p, tx: tx.read(haa), LedgerStateJudgement.TOO_OLD)
    r.start()
    r.new_candidate("Amara", 2)
    r.start_idling("Amara")
    r.extend_selection(1)
    r.extend_selection(1)
    assert r.state is GsmState.CAUGHT_UP
    stm.atomically(lambda tx: tx.write(haa, False))
    sim.advance(Fraction(7999, 1000))
    sim.run_until_quiescent()
    assert r.state is GsmState.CAUGHT_UP
    sim.advance(Fraction(1, 1000))
    sim.run_until_quiescent()
    assert (r.state, r.marker) == (GsmState.PRE_SYNCING, ABSENT)
    assert r.events[-1] == GsmEventLeaveCaughtUp(Selection(2, -9), ALREADY)


def test_leaving_caught_up_waits_age_plus_bonus_drawn_once_per_stay(sim: SimClock) -> None:
    """The anti-thundering-herd bonus (GSM:320-359).

    One ``uniformR (0, 300)`` draw per ``blockWhileCaughtUp`` call, added to
    the ``After`` timeout, and reused when the selection changes and the
    timeout is re-armed (``blockWhileCaughtUpHelper bonus selection'``,
    GSM:375). The trace carries the old selection and the unbonused ``After``.
    """
    seed = 20261229
    expected = random.Random(seed)
    bonus1 = expected.randint(0, 300)
    r = Rig(sim, lambda _p, _tx: False, LedgerStateJudgement.YOUNG_ENOUGH)
    r.herd = random.Random(seed)
    r.start()
    # Selection (0, 0): too old at 10; at t=5 it becomes (1, 3): too old at 13, re-armed with After 8.
    r.time_passes(50)
    r.extend_selection(3)
    leave = 13 + bonus1
    sim.advance(leave - Fraction(1, 1000) - sim.now)
    sim.run_until_quiescent()
    assert r.state is GsmState.CAUGHT_UP
    sim.advance(Fraction(1, 1000))
    sim.run_until_quiescent()
    assert r.state is GsmState.PRE_SYNCING
    assert r.events[-1] == GsmEventLeaveCaughtUp(Selection(1, 3), After(Fraction(8)))
    assert r.herd.getstate() == expected.getstate()  # exactly one draw so far


def test_the_next_stay_draws_a_new_bonus(sim: SimClock) -> None:
    """Each entry into ``blockWhileCaughtUp`` draws again from the advanced generator (GSM:333-342)."""
    seed = 7
    expected = random.Random(seed)
    bonus1, bonus2 = expected.randint(0, 300), expected.randint(0, 300)
    haa = stm.TVar(False)
    r = Rig(sim, lambda _p, tx: tx.read(haa), LedgerStateJudgement.YOUNG_ENOUGH)
    r.herd = random.Random(seed)
    r.start()
    sim.advance(10 + bonus1 + Fraction(1, 10))  # left at 10 + bonus1
    sim.run_until_quiescent()
    assert r.state is GsmState.PRE_SYNCING
    # Back to CaughtUp with a fresh selection: onset = now, too old 10 s later, after the 8 s hold.
    now = int(sim.now)

    def fresh(tx: stm.Transaction) -> None:
        tx.write(r.var_selection, Selection(5, now))
        tx.write(haa, True)

    stm.atomically(fresh)
    r.new_candidate("Amara", 0)
    r.start_idling("Amara")
    assert r.state is GsmState.CAUGHT_UP
    stm.atomically(lambda tx: tx.write(haa, False))
    # After the 8 s hold, the selection (onset `now`) is too old at now + 10, plus the new bonus.
    sim.advance(now + 10 + bonus2 - Fraction(1, 1000) - sim.now)
    sim.run_until_quiescent()
    assert r.state is GsmState.CAUGHT_UP
    sim.advance(Fraction(1, 500))
    sim.run_until_quiescent()
    assert r.state is GsmState.PRE_SYNCING
    assert r.herd.getstate() == expected.getstate()


def test_no_age_limit_never_leaves_caught_up(sim: SimClock) -> None:
    """``durationUntilTooOld = Nothing``: ``forever $ threadDelay maxBound`` (GSM:353-354)."""
    r = Rig(sim, lambda _p, _tx: False, LedgerStateJudgement.YOUNG_ENOUGH)
    view = r.view()
    gsm = real_gsm_entry_points(
        (lambda s: s, r.events.append), replace(view, duration_until_too_old=None), sim
    )
    r.thread = sim.fork(gsm.enter_caught_up, "NodeKernel.GSM")
    sim.advance(10**6)
    sim.run_until_quiescent()
    assert r.state is GsmState.CAUGHT_UP and r.marker == PRESENT
    assert r.events == [GsmEventInitializedInCaughtUp()]


def test_haa_loss_wins_over_caught_up_in_one_transaction(sim: SimClock) -> None:
    """``orElse``'s left branch first (GSM:294-297): HAA lost and caught up at once gives PreSyncing."""
    haa = stm.TVar(True)
    r = Rig(sim, lambda _p, tx: tx.read(haa), LedgerStateJudgement.TOO_OLD)
    r.start()
    r.new_candidate("Amara", 0)
    assert r.state is GsmState.SYNCING  # not idling (stage 1)

    def both(tx: stm.Transaction) -> None:
        tx.write(haa, False)
        v = tx.read(r.var_states)["Amara"]
        tx.write(v, PeerState(0, True))

    stm.atomically(both)
    sim.run_until_quiescent()
    assert (r.state, r.marker) == (GsmState.PRE_SYNCING, ABSENT)
    assert r.events[-1] == GsmEventSyncingToPreSyncing()
    stm.atomically(lambda tx: tx.write(haa, True))
    sim.run_until_quiescent()
    assert r.state is GsmState.CAUGHT_UP


def test_caught_up_needs_at_least_one_peer(sim: SimClock) -> None:
    """Stage 1: ``not (Map.null states)`` (GSM:382-384): HAA with no peers stays Syncing."""
    r = Rig(sim, _always, LedgerStateJudgement.TOO_OLD)
    r.start()
    sim.advance(1000)
    sim.run_until_quiescent()
    assert r.state is GsmState.SYNCING
    assert r.kinds() == ["GsmEventInitializedInPreSyncing", "GsmEventPreSyncingToSyncing"]


def test_caught_up_needs_every_peer_idle(sim: SimClock) -> None:
    """Stage 1: ``all peerIsIdle states`` (GSM:382-384)."""
    r = Rig(sim, _always, LedgerStateJudgement.TOO_OLD)
    r.start()
    r.new_candidate("Amara", 0)
    r.new_candidate("Bao", -1)
    r.start_idling("Amara")
    assert r.state is GsmState.SYNCING
    r.start_idling("Bao")
    assert r.state is GsmState.CAUGHT_UP
    assert r.events[-1] == GsmEventEnterCaughtUp(2, Selection(0, -11))


def test_a_candidate_that_does_not_intersect_blocks_caught_up(sim: SimClock) -> None:
    """Stage 2 needs ``WhetherCandidateIsBetter False``; ``CandidateDoesNotIntersect`` also blocks (GSM:396-402)."""
    verdict: list[CandidateVersusSelection] = [CANDIDATE_DOES_NOT_INTERSECT]
    r = Rig(sim, _always, LedgerStateJudgement.TOO_OLD)
    r.candidate_over_selection = lambda _s, _c: verdict[0]
    r.start()
    r.new_candidate("Amara", 0)
    r.start_idling("Amara")
    assert r.state is GsmState.SYNCING
    verdict[0] = WhetherCandidateIsBetter(False)
    r.new_candidate("Bao", 0)  # any commit re-runs the transaction; Bao is not idle yet
    r.start_idling("Bao")
    assert r.state is GsmState.CAUGHT_UP


def test_caught_up_always_leaves_to_pre_syncing(sim: SimClock) -> None:
    """``enterCaughtUp'`` goes to ``enterPreSyncing'``, never to Syncing directly (GSM:271-279)."""
    r = Rig(sim, _always, LedgerStateJudgement.YOUNG_ENOUGH)
    r.start()
    sim.advance(11)
    sim.run_until_quiescent()
    # The HAA holds, so it passes through PreSyncing to Syncing (no peers: stays there).
    assert r.state is GsmState.SYNCING
    assert r.calls[:3] == [
        ("mark", False),
        ("write", GsmState.PRE_SYNCING),
        ("write", GsmState.SYNCING),
    ]
    assert r.events[1] == GsmEventLeaveCaughtUp(Selection(0, 0), After(AGE_LIMIT))


def test_a_marker_removal_failure_ends_the_gsm_thread(sim: SimClock) -> None:
    """``removeMarkerFile`` throws when the file is absent (GSM:517-519); the thread dies with it."""
    fs = SimHasFS()
    view = real_marker_file_view(object(), fs)
    r = Rig(sim, lambda _p, _tx: False, LedgerStateJudgement.YOUNG_ENOUGH)
    gsm = real_gsm_entry_points(
        (lambda s: s, r.events.append),
        replace(
            r.view(),
            set_caught_up_persistent_mark=lambda b: (
                view.touch_marker_file() if b else view.remove_marker_file()
            ),
        ),
        sim,
    )
    t = sim.fork(gsm.enter_caught_up, "NodeKernel.GSM")  # assumes a marker that is not there
    sim.advance(11)
    sim.run_until_quiescent()
    assert t.done
    assert isinstance(t.exception, FsError)
    assert t.exception.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST


# --- initializationGsmState and the judgement --------------------------------------


def _marker_view(present: bool) -> tuple[MarkerFileView, SimHasFS]:
    fs = SimHasFS()
    view = real_marker_file_view(object(), fs)
    if present:
        view.touch_marker_file()
    return view, fs


@pytest.mark.parametrize(
    ("present", "duration", "expected", "marker_after"),
    [
        (False, None, GsmState.PRE_SYNCING, False),  # GSM:195-197
        (False, ALREADY, GsmState.PRE_SYNCING, False),  # the age is not read without a marker
        (True, None, GsmState.CAUGHT_UP, True),  # GSM:199-200
        (True, After(Fraction(1)), GsmState.CAUGHT_UP, True),  # GSM:204
        (True, ALREADY, GsmState.PRE_SYNCING, False),  # GSM:205-207
    ],
)
def test_initialization_gsm_state(
    present: bool, duration: Any, expected: GsmState, marker_after: bool
) -> None:
    view, _fs = _marker_view(present)
    asked: list[Any] = []

    def get_duration(slot: Any) -> Any:
        asked.append(slot)
        return duration

    wrap = None if duration is None else WrapDurationUntilTooOld(get_duration)
    st = initialization_gsm_state(lambda: {"tip": 42}, lambda lst: lst["tip"], wrap, view)
    assert st is expected
    assert view.has_marker_file() is marker_after
    assert asked == ([42] if present and duration is not None else [])


def test_gsm_state_to_ledger_judgement() -> None:
    """GSM:211-215."""
    assert gsm_state_to_ledger_judgement(GsmState.PRE_SYNCING) is LedgerStateJudgement.TOO_OLD
    assert gsm_state_to_ledger_judgement(GsmState.SYNCING) is LedgerStateJudgement.TOO_OLD
    assert gsm_state_to_ledger_judgement(GsmState.CAUGHT_UP) is LedgerStateJudgement.YOUNG_ENOUGH


# --- realMarkerFileView --------------------------------------------------------------


def test_real_marker_file_view_on_disk(tmp_path: Path) -> None:
    """``realMarkerFileView`` (GSM:530-548) on the ``gsm`` mount (``mkVolFS "gsm"``, Args.hs:244).

    ``touch`` creates the mount root and ``CaughtUpMarker``, idempotently;
    ``remove`` deletes it and throws ``FsResourceDoesNotExist`` when absent.
    """
    fs = io_has_fs(MountPoint(str(tmp_path / "gsm")))
    view = real_marker_file_view(object(), fs)
    assert not view.has_marker_file()
    view.touch_marker_file()
    assert (tmp_path / "gsm" / "CaughtUpMarker").is_file()
    assert (tmp_path / "gsm" / "CaughtUpMarker").read_bytes() == b""
    view.touch_marker_file()
    assert view.has_marker_file()
    view.remove_marker_file()
    assert not (tmp_path / "gsm" / "CaughtUpMarker").exists()
    with pytest.raises(FsError) as exc:
        view.remove_marker_file()
    assert exc.value.fs_error_type is FsErrorType.FS_RESOURCE_DOES_NOT_EXIST
    assert MARKER_FILE.fs_path_to_list == ("CaughtUpMarker",)


# --- realDurationUntilTooOld ----------------------------------------------------------


def _one_second_slots() -> Summary:
    return never_forks_summary(100, SlotLength(Fraction(1)), 20, None)


def test_real_duration_until_too_old_from_origin_and_slots() -> None:
    """``toDur``: limit = onset + age; ``Already`` when ``limit <= now`` (GSM:488-502)."""
    now = [RelativeTime(Fraction(100))]
    wrap = real_duration_until_too_old(
        lambda _cfg, _lst: _one_second_slots(),
        None,
        lambda: None,
        DEFAULT_MAX_CAUGHT_UP_AGE,
        lambda: now[0],
    )
    get = wrap.get_duration_until_too_old
    assert get(ORIGIN) == After(Fraction(1100))  # Origin counts from RelativeTime 0 (GSM:491)
    assert get(50) == After(Fraction(1150))  # slotToWallclock 50 = 50 s (GSM:492-497)
    now[0] = RelativeTime(Fraction(1250))
    assert get(50) is ALREADY  # limit 1250 <= now
    now[0] = RelativeTime(Fraction(12499, 10))
    assert get(50) == After(Fraction(1, 10))


def test_real_duration_until_too_old_past_the_horizon_is_already() -> None:
    """A slot past the horizon, even after one refresh, is ``Already`` (GSM:494-497, :478-480).

    The cached summary is refreshed from the current ledger on a miss
    (``runWithCachedSummary``, Caching.hs:51-58): after the ledger tip moves,
    a slot past the first horizon answers.
    """
    params = default_era_params(2, SlotLength(Fraction(1)))  # epoch 20 slots, safe zone 4
    tip = [10]
    summaries: list[int] = []

    def summary(_cfg: object, lst: int) -> Summary:
        summaries.append(lst)
        return summarize(lst, Shape((params,)), Transitions(()))

    wrap = real_duration_until_too_old(
        summary, None, lambda: tip[0], DEFAULT_MAX_CAUGHT_UP_AGE, lambda: RelativeTime(Fraction(0))
    )
    assert summaries == [10]  # computed once, at construction (Caching.hs:42-45)
    get = wrap.get_duration_until_too_old
    assert get(15) == After(Fraction(1215))
    assert get(500) is ALREADY  # past the horizon, still past after the refresh
    assert summaries == [10, 10]
    tip[0] = 496  # the horizon moves to slot 520
    assert get(500) == After(Fraction(1700))
    assert summaries == [10, 10, 496]


def test_clock_system_time_current_reads_the_clock(sim: SimClock) -> None:
    """``toRelativeTime start <$> getCurrentTime`` (Default.hs:19) over the simulated wall clock."""
    from datetime import UTC, datetime

    start = SystemStart(datetime(1970, 1, 1, 0, 0, 10, tzinfo=UTC))
    now = clock_system_time_current(start, sim)
    assert now() == RelativeTime(Fraction(-10))
    sim.advance(Fraction(25, 2))
    assert now() == RelativeTime(Fraction(5, 2))


# --- trace rendering (cardano-node 11.2.4) ----------------------------------------------


def test_trace_namespaces_severities_and_metrics() -> None:
    """``MetaTrace``/``LogFormatting (TraceGsmEvent selection)`` (consensus ``tracing/.../Consensus.hs:2097-2160``)."""
    sel = Selection(1, 2)
    cases = [
        (GsmEventInitializedInCaughtUp(), "InitializedInCaughtUp", "Notice", 2),
        (GsmEventInitializedInPreSyncing(), "InitializedInPreSyncing", "Notice", 0),
        (GsmEventEnterCaughtUp(3, sel), "EnterCaughtUp", "Notice", 2),
        (GsmEventLeaveCaughtUp(sel, ALREADY), "LeaveCaughtUp", "Warning", 0),
        (GsmEventPreSyncingToSyncing(), "PreSyncingToSyncing", "Notice", 1),
        (GsmEventSyncingToPreSyncing(), "SyncingToPreSyncing", "Notice", 0),
    ]
    for ev, name, severity, metric in cases:
        assert gsm_event_namespace(ev) == ("Consensus", "GSM", name)
        assert gsm_event_severity(ev) == severity
        assert gsm_event_metric(ev) == metric
        assert gsm_event_for_machine(ev)["kind"] == "GsmEvent" + name
    enter = gsm_event_for_machine(GsmEventEnterCaughtUp(3, sel), lambda s: [s.b, s.s])
    assert enter == {"kind": "GsmEventEnterCaughtUp", "peerNumber": 3, "currentSelection": [1, 2]}
    leave = gsm_event_for_machine(GsmEventLeaveCaughtUp(sel, After(Fraction(1200))), str)
    assert leave["age"] == "After 1200s"
    assert gsm_event_for_machine(GsmEventLeaveCaughtUp(sel, ALREADY), str)["age"] == "Already"
    assert str(After(Fraction(3, 2))) == "After 1.5s"


def test_after_is_positive() -> None:
    """``After``'s invariant (GSM:87-88)."""
    with pytest.raises(ValueError):
        After(Fraction(0))


# --- T's model, ported: a second opinion, not Haskell evidence ----------------------
#
# ``prop_sequential_iosim`` (T:144-158) checks ``realGsmEntryPoints`` against a
# pure model (``Model``, T:276-286; ``transition``, T:745-789;
# ``fixupModelState``, T:793-894) on generated action sequences. The model is
# ported here as written and run against vibe's GSM on Hypothesis-drawn
# sequences that respect T's ``precondition`` (T:613-643) and generator
# (T:645-721). The rework rule makes a port of a Haskell test model a second
# opinion only; the Haskell answers are M7.0.16's frozen runs.


@dataclass(frozen=True)
class _ModelCaughtUp:
    """``ModelCaughtUp !SI.Time`` (T:936): when the model last entered CaughtUp."""

    since: Fraction


@dataclass(frozen=True)
class Model:
    """``data Model`` (T:276-286), without ``mNotables``."""

    candidates: tuple[tuple[str, int], ...]
    clock: Fraction
    idlers: frozenset[str]
    prev_time_passes: bool
    selection: Selection
    state: GsmState | _ModelCaughtUp

    @property
    def cands(self) -> dict[str, int]:
        return dict(self.candidates)


def _onset(sel: Selection) -> Fraction:
    """``onset`` (T:1057-1058)."""
    return Fraction(sel.s)


def _init_model(judgement: LedgerStateJudgement, haa: Callable[[frozenset[str]], bool]) -> Model:
    """``initModel`` (T:289-307)."""
    if judgement is LedgerStateJudgement.TOO_OLD:
        state: GsmState | _ModelCaughtUp = (
            GsmState.SYNCING if haa(frozenset()) else GsmState.PRE_SYNCING
        )
        sel = Selection(0, -11)
    else:
        state = _ModelCaughtUp(Fraction(-10000))
        sel = Selection(0, 0)
    return Model((), Fraction(0), frozenset(), True, sel, state)


def _expiry(m: Model, since: Fraction) -> Fraction:
    """``expiry timestamp = expiryAge `max` expiryThrashing timestamp`` (T:859-861)."""
    return max(AGE_LIMIT + _onset(m.selection), since + THRASH_LIMIT)


def _boring_dur(m: Model, tenths: int) -> bool:
    """``boringDurImpl`` (T:1096-1120)."""
    clk2 = m.clock + Fraction(tenths, 10)
    if clk2 == AGE_LIMIT + _onset(m.selection):
        return False
    if isinstance(m.state, _ModelCaughtUp):
        gap = clk2 - _expiry(m, m.state.since)
        return gap < 0 or (gap % THRASH_LIMIT) != 0
    return True


def _fixup(cmd: tuple[Any, ...], m: Model, haa: Callable[[frozenset[str]], bool]) -> Model:
    """``fixupModelState`` (T:793-894)."""
    cands = m.cands
    haa_ok = haa(frozenset(cands))
    caught_up = (
        len(cands) > 0
        and m.idlers == frozenset(cands)
        and all(not (m.selection.b < c) for c in cands.values())
    )
    st = m.state
    if st is GsmState.PRE_SYNCING:
        return _fixup(cmd, replace(m, state=GsmState.SYNCING), haa) if haa_ok else m
    if st is GsmState.SYNCING:
        if not haa_ok:
            return replace(m, state=GsmState.PRE_SYNCING)
        if caught_up:
            return replace(m, state=_ModelCaughtUp(m.clock))
        return m
    assert isinstance(st, _ModelCaughtUp)
    expiry = _expiry(m, st.since)
    fell_behind = expiry < m.clock
    if fell_behind and caught_up and haa_ok:  # flicker
        if cmd[0] == "ExtendSelection" and cmd[1] < 0:
            ts = m.clock
        elif cmd[0] == "TimePasses":
            ts, x = expiry, expiry
            while x < m.clock:
                ts = max(ts, x)
                x += THRASH_LIMIT
        else:
            raise AssertionError(
                f"impossible! flicker but neither ExtendSelection < 0 nor TimePasses: {cmd}"
            )
        return replace(m, state=_ModelCaughtUp(ts))
    if fell_behind:
        return _fixup(cmd, replace(m, state=GsmState.PRE_SYNCING), haa)
    return m


def _transition(m: Model, cmd: tuple[Any, ...], haa: Callable[[frozenset[str]], bool]) -> Model:
    """``transition`` (T:745-789)."""
    cands = m.cands
    m2 = replace(m, prev_time_passes=False)
    kind = cmd[0]
    if kind == "Disconnect":
        cands.pop(cmd[1])
        m2 = replace(m2, candidates=tuple(sorted(cands.items())), idlers=m.idlers - {cmd[1]})
    elif kind == "ExtendSelection":
        m2 = replace(m2, selection=Selection(m.selection.b + 1, m.selection.s + cmd[1]))
    elif kind == "ModifyCandidate":
        cands[cmd[1]] = cands[cmd[1]] + cmd[2]
        m2 = replace(m2, candidates=tuple(sorted(cands.items())), idlers=m.idlers - {cmd[1]})
    elif kind == "NewCandidate":
        cands[cmd[1]] = m.selection.b + cmd[2]
        m2 = replace(m2, candidates=tuple(sorted(cands.items())))
    elif kind == "StartIdling":
        m2 = replace(m2, idlers=m.idlers | {cmd[1]})
    elif kind == "TimePasses":
        m2 = replace(m, clock=m.clock + Fraction(cmd[1], 10), prev_time_passes=True)
    return _fixup(cmd, m2, haa)


_WEIGHTS = {
    "Disconnect": 5,
    "ExtendSelection": 10,
    "ModifyCandidate": 20,
    "NewCandidate": 100,
    "ReadGsmState": 20,
    "ReadMarker": 20,
    "StartIdling": 50,
    "TimePasses": 100,
}
"""``QC.frequency`` weights of the generator (T:649-671)."""


def _actions(m: Model, bound: int | None) -> dict[str, list[tuple[Any, ...]]]:
    """The generator's choices by kind (T:645-721), each kept only if ``precondition`` holds (T:613-643)."""
    cands = m.cands
    old = sorted(cands)
    new = [] if bound is None else [p for p in PEERS[: bound + 1] if p not in cands]
    out: dict[str, list[tuple[Any, ...]]] = {k: [] for k in _WEIGHTS}
    out["Disconnect"] = [("Disconnect", p) for p in old]
    if any(c > m.selection.b for c in cands.values()):  # selectionIsBehind (T:581-588)
        for sdel in [d for d in range(-4, 11) if d != 0]:
            sel2 = Selection(m.selection.b + 1, m.selection.s + sdel)
            if _onset(sel2) <= m.clock and _boring_dur(replace(m, selection=sel2), 0):
                out["ExtendSelection"].append(("ExtendSelection", sdel))
    for p, c in cands.items():
        for off in range(-3, 4):
            bdel = m.selection.b + off - c
            if bdel != 0:
                out["ModifyCandidate"].append(("ModifyCandidate", p, bdel))
    out["NewCandidate"] = [("NewCandidate", p, b) for p in new for b in range(-10, 11)]
    out["ReadGsmState"] = [("ReadGsmState",)]
    out["ReadMarker"] = [("ReadMarker",)]
    out["StartIdling"] = [("StartIdling", p) for p in old if p not in m.idlers]
    if not m.prev_time_passes:
        # genTimePassesDur (T:694-702): 10 : 1-7 s, and 1 : 30-60 s while CaughtUp.
        short = [("TimePasses", d) for d in range(1, 71) if _boring_dur(m, d)]
        long_ = [("TimePasses", d) for d in range(300, 601) if _boring_dur(m, d)]
        caught_up = isinstance(m.state, _ModelCaughtUp)
        out["TimePasses"] = short * 10 + (long_ if caught_up else [])
    return {k: v for k, v in out.items() if v}


def _draw_action(data: Any, choices: dict[str, list[tuple[Any, ...]]]) -> tuple[Any, ...]:
    """``QC.frequency`` over the kinds that have a choice, then a uniform choice in the kind."""
    kinds = sorted(choices)
    total = sum(_WEIGHTS[k] for k in kinds)
    pick = data.draw(hst.integers(min_value=0, max_value=total - 1), label="kind")
    for k in kinds:
        if pick < _WEIGHTS[k]:
            return data.draw(hst.sampled_from(choices[k]), label=k)  # type: ignore[no-any-return]
        pick -= _WEIGHTS[k]
    raise AssertionError("unreachable")


def _model_state(m: Model) -> GsmState:
    """``toGsmState`` (T:1043-1047)."""
    return GsmState.CAUGHT_UP if isinstance(m.state, _ModelCaughtUp) else m.state


@settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)
@given(
    bound=hst.sampled_from([None, 0, 1, 2, 3, 4]),
    judgement=hst.sampled_from([LedgerStateJudgement.TOO_OLD, LedgerStateJudgement.YOUNG_ENOUGH]),
    haa_bits=hst.integers(min_value=0, max_value=2**32 - 1),
    data=hst.data(),
)
def test_gsm_agrees_with_the_ported_model(
    bound: int | None, judgement: LedgerStateJudgement, haa_bits: int, data: Any
) -> None:
    """``prop_sequential_iosim`` (T:144-158) with ``pIsHaaSatisfied`` a random function of the peer set."""

    def haa(peers: frozenset[str]) -> bool:
        mask = sum(1 << PEERS.index(p) for p in peers)
        return bool((haa_bits >> mask) & 1)

    with SimClock() as sim:
        r = Rig(sim, lambda peers, _tx: haa(peers), judgement)
        r.start()
        m = _init_model(judgement, haa)
        assert r.state is _model_state(m)
        steps = data.draw(hst.integers(min_value=1, max_value=25), label="steps")
        for _ in range(steps):
            cmd = _draw_action(data, _actions(m, bound))
            r.perform(cmd)
            m = _transition(m, cmd, haa)
            expected = _model_state(m)
            assert r.state is expected, (cmd, m, r.events)
            assert r.marker == (PRESENT if expected is GsmState.CAUGHT_UP else ABSENT), (cmd, m)
