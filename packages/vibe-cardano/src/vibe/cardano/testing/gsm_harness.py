"""The ``Test.Consensus.GSM`` rig: ``setupGsm`` and ``perform`` over vibe's GSM (M7.3.19b).

Haskell: ``ouroboros-consensus-diffusion/test/consensus-test/Test/Consensus/GSM.hs``
at ouroboros-consensus 88ae3dbc (T below). The rig mirrors ``SystemStateVars``
(T:394-401), ``initVars`` (T:422-437), ``setupGsm`` (T:160-185) and
``perform`` (T:445-490) under :class:`vibe.core.sim_clock.SimClock`, the
io-sim stand-in of M7.2.14. ``perform`` ends every action with
``yieldSeveralTimes`` (T:453, :978-986): here, run the GSM thread until it
blocks.

Used by the hand-traced unit tests (``packages/vibe-cardano/tests/node/
test_gsm_state_machine.py``) and the M7.0.16 vectors consumer
(``tests/conformance/genesis/test_gsm_vectors.py``). Only test code imports it.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Any

from vibe.cardano.network.blockfetch.consensus_interface import LedgerStateJudgement
from vibe.cardano.node.gsm import (
    ALREADY,
    After,
    CandidateVersusSelection,
    GsmState,
    GsmView,
    WhetherCandidateIsBetter,
    real_gsm_entry_points,
)
from vibe.core import stm
from vibe.core.sim_clock import SimClock

__all__ = [
    "ABSENT",
    "AGE_LIMIT",
    "PEERS",
    "PRESENT",
    "THRASH_LIMIT",
    "PeerState",
    "Rig",
    "Selection",
]

PEERS = ("Amara", "Bao", "Cait", "Dhani", "Eric")  # data UpstreamPeer (T:908)
AGE_LIMIT = Fraction(10)  # ageLimit (T:1060-1061)
THRASH_LIMIT = Fraction(8)  # thrashLimit (T:1063-1064)
PRESENT, ABSENT = "Present", "Absent"  # MarkerState (T:924)


@dataclass(frozen=True)
class Selection:
    """``Selection !B !S`` (T:915): block count and slot onset (seconds from the start)."""

    b: int
    s: int


@dataclass(frozen=True)
class PeerState:
    """``PeerState {psCandidate, psIdling}`` (T:972): the candidate's block count, idling."""

    candidate: int
    idling: bool


@dataclass
class Rig:
    """T's ``SystemStateVars`` (T:394-401) and the GSM under a SimClock."""

    sim: SimClock
    is_haa: Callable[[frozenset[str], stm.Transaction], bool]
    initial: LedgerStateJudgement
    herd: random.Random | None = None
    duration: Callable[[Selection], Any] | None = None
    candidate_over_selection: Callable[[Selection, PeerState], CandidateVersusSelection] | None = (
        None
    )
    min_caught_up: Fraction = THRASH_LIMIT
    events: list[Any] = field(default_factory=list)
    #: ``(simulated time in seconds, event)`` for every traced event: T's
    #: ``push`` reads ``getMonotonicTime`` as it records (T:388-391).
    timed_events: list[tuple[Fraction, Any]] = field(default_factory=list)
    calls: list[tuple[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        caught_up = self.initial is LedgerStateJudgement.YOUNG_ENOUGH
        # initialSelection (T:599-604) and initVars (T:422-437)
        self.var_selection = stm.TVar(Selection(0, 0 if caught_up else -11))
        self.var_states: stm.TVar = stm.TVar({})
        self.var_gsm_state = stm.TVar(GsmState.CAUGHT_UP if caught_up else GsmState.PRE_SYNCING)
        self.var_marker = stm.TVar(PRESENT if caught_up else ABSENT)

    # -- the GsmView of setupGsm (T:164-185) -------------------------------------------

    def _duration_until_too_old(self, sel: Selection) -> Any:
        """``durationUntilTooOld`` (T:1066-1079): ``Already`` at or after onset + 10 s."""
        expiry = AGE_LIMIT + sel.s
        now = self.sim.now
        if expiry > now:
            return After(expiry - now)
        return ALREADY

    def view(self) -> GsmView[str, Selection, PeerState]:
        def cos(
            _tx: stm.Transaction,
        ) -> Callable[[Selection, PeerState], CandidateVersusSelection]:
            if self.candidate_over_selection is not None:
                return self.candidate_over_selection
            return lambda sel, ps: WhetherCandidateIsBetter(sel.b < ps.candidate)

        def set_mark(b: bool) -> None:
            self.calls.append(("mark", b))
            stm.atomically(lambda tx: tx.write(self.var_marker, PRESENT if b else ABSENT))

        def write_state(st: GsmState) -> None:
            self.calls.append(("write", st))
            stm.atomically(lambda tx: tx.write(self.var_gsm_state, st))

        return GsmView(
            anti_thundering_herd=self.herd,
            get_candidate_over_selection=cos,
            peer_is_idle=lambda ps: ps.idling,
            duration_until_too_old=self.duration or self._duration_until_too_old,
            equivalent=lambda a, b: a == b,
            get_chain_sync_states=lambda tx: tx.read(self.var_states),
            get_current_selection=lambda tx: tx.read(self.var_selection),
            min_caught_up_duration=self.min_caught_up,
            set_caught_up_persistent_mark=set_mark,
            write_gsm_state=write_state,
            is_haa_satisfied=lambda tx: self.is_haa(frozenset(tx.read(self.var_states)), tx),
        )

    def _trace(self, ev: Any) -> None:
        """The rig's tracer (``mkTracer $ push varEvents . EvGsm``, T:165): the event and its time."""
        self.timed_events.append((self.sim.now, ev))
        self.events.append(ev)

    def start(self) -> None:
        gsm = real_gsm_entry_points((lambda s: s, self._trace), self.view(), self.sim)
        entry = (
            gsm.enter_pre_syncing
            if self.initial is LedgerStateJudgement.TOO_OLD
            else gsm.enter_caught_up
        )
        self.thread = self.sim.fork(entry, "NodeKernel.GSM")
        self.sim.run_until_quiescent()

    # -- perform (T:457-490), each followed by yieldSeveralTimes ----------------------

    def _settle(self) -> None:
        """``yieldSeveralTimes``: let the GSM thread run until it blocks; it must not have died."""
        self.sim.run_until_quiescent()
        assert not self.thread.done, self.thread.exception

    def disconnect(self, peer: str) -> None:
        def tx(t: stm.Transaction) -> None:
            states = dict(t.read(self.var_states))
            del states[peer]
            t.write(self.var_states, states)

        stm.atomically(tx)
        self._settle()

    def extend_selection(self, sdel: int) -> None:
        def tx(t: stm.Transaction) -> None:
            sel = t.read(self.var_selection)
            t.write(self.var_selection, Selection(sel.b + 1, sel.s + sdel))

        stm.atomically(tx)
        self._settle()

    def modify_candidate(self, peer: str, bdel: int) -> None:
        def tx(t: stm.Transaction) -> None:
            v = t.read(self.var_states)[peer]
            t.write(v, PeerState(t.read(v).candidate + bdel, False))

        stm.atomically(tx)
        self._settle()

    def new_candidate(self, peer: str, bdel: int) -> None:
        def tx(t: stm.Transaction) -> None:
            sel = t.read(self.var_selection)
            states = dict(t.read(self.var_states))
            states[peer] = stm.TVar(PeerState(sel.b + bdel, False))
            t.write(self.var_states, states)

        stm.atomically(tx)
        self._settle()

    def start_idling(self, peer: str) -> None:
        def tx(t: stm.Transaction) -> None:
            v = t.read(self.var_states)[peer]
            t.write(v, PeerState(t.read(v).candidate, True))

        stm.atomically(tx)
        self._settle()

    def time_passes(self, tenths: int) -> None:
        self.sim.advance(Fraction(tenths, 10))
        self._settle()

    def perform(self, action: tuple[Any, ...]) -> Any:
        """``perform`` (T:445-490) on an action tuple, e.g. ``("NewCandidate", "Amara", 2)``.

        ``ReadGsmState`` and ``ReadMarker`` return what they read; the rest return ``None``.
        """
        kind, *args = action
        if kind == "ReadGsmState":
            out: Any = self.state
            self._settle()
            return out
        if kind == "ReadMarker":
            out = self.marker
            self._settle()
            return out
        step: dict[str, Callable[..., None]] = {
            "Disconnect": self.disconnect,
            "ExtendSelection": self.extend_selection,
            "ModifyCandidate": self.modify_candidate,
            "NewCandidate": self.new_candidate,
            "StartIdling": self.start_idling,
            "TimePasses": self.time_passes,
        }
        step[kind](*args)
        return None

    @property
    def state(self) -> GsmState:
        return self.var_gsm_state.value  # type: ignore[no-any-return]

    @property
    def marker(self) -> str:
        return self.var_marker.value  # type: ignore[no-any-return]

    def kinds(self) -> list[str]:
        return [type(e).__name__ for e in self.events]
