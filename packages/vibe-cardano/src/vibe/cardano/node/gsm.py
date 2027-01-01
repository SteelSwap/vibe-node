"""The Genesis State Machine (GSM): ``PreSyncing``, ``Syncing``, ``CaughtUp``, and ``HasBeenCaughtUp``.

Haskell: ``Ouroboros.Consensus.Node.GSM`` (``GSM`` =
vendor/ouroboros-consensus/ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/Node/GSM.hs,
ouroboros-consensus 88ae3dbc) and ``Ouroboros.Consensus.Node.GsmState``
(``GsmState.hs:13-21``). Ported here, as a library (M7.3.19b):

======================================  =============================================
Haskell (GSM.hs)                        here
======================================  =============================================
``DurationFromNow`` (:86-92)            :class:`After`, :data:`ALREADY`
``CandidateVersusSelection`` (:94-104)  :class:`WhetherCandidateIsBetter`,
                                        :data:`CANDIDATE_DOES_NOT_INTERSECT`
``GsmView`` (:106-154)                  :class:`GsmView`
``GsmEntryPoints`` (:161-174)           :class:`GsmEntryPoints`
``initializationGsmState`` (:181-207)   :func:`initialization_gsm_state`
``gsmStateToLedgerJudgement`` (:211-215) :func:`gsm_state_to_ledger_judgement`
``realGsmEntryPoints`` (:231-437)       :func:`real_gsm_entry_points`
``TraceGsmEvent`` (:439-456)            :class:`GsmEventInitializedInCaughtUp` ...
``LogFormatting (Tip blk)``             :func:`tip_for_machine`
``WrapDurationUntilTooOld`` (:462-464)  :class:`WrapDurationUntilTooOld`
``realDurationUntilTooOld`` (:467-502)  :func:`real_duration_until_too_old`
``MarkerFileView`` (:514-524)           :class:`MarkerFileView`
``realMarkerFileView`` (:530-548)       :func:`real_marker_file_view`
``markerFile`` (:555-556)               :data:`MARKER_FILE`
``GsmNodeKernelArgs`` (:563-573)        :class:`GsmNodeKernelArgs`
``HasBeenCaughtUp`` (:575-605)          :class:`HasBeenCaughtUp` and its functions
======================================  =============================================

What is not here: the NodeKernel's ``GsmView`` instance and its
``"NodeKernel.GSM"`` thread (``NodeKernel.hs:277-334``) and the initial state
at kernel start (``NodeKernel.hs:488-496``). Those are M7.3.19c, which wires
this library into the running node once the C2 train has merged. Until then
the boot records the fixed initial state ``PreSyncing`` once (``node/run.py``),
the state :func:`initialization_gsm_state` gives without a marker file
(GSM:195-197), and nothing records a later one (docs/specs/gaps/consensus.md,
"The ChainDB never delays its snapshots: no GSM records CaughtUp").

How the Haskell shapes map onto Python:

* ``STM m a`` fields of ``GsmView`` are functions of a
  :class:`vibe.core.stm.Transaction`; ``m a`` fields are plain calls.
* The entry points never return (``m neverTerminates``); they block in
  :func:`vibe.core.stm.atomically` and in the clock's ``threadDelay``. The
  three mutually tail-recursive functions ``enterCaughtUp'``,
  ``enterPreSyncing'`` and ``enterSyncing'`` (GSM:271-315) become one loop
  with one turn per call, since Python has no tail calls.
* ``enterSyncing'``'s ``orElse`` (GSM:294-297) is one transaction body: both
  branches only read, so "HAA lost, else caught up, else retry" commits the
  same result and waits on the same ``TVar`` set (decision Q9 of the Genesis
  design).
* Time: every delay goes through a :class:`vibe.core.timer.Clock` (M7.2.14),
  the real one by default; tests use ``vibe.core.sim_clock.SimClock``.
* ``StdGen``: the anti-thundering-herd generator is a ``random.Random``, drawn
  with ``randint(0, 300)`` (``uniformR (0, 300 :: Int)``, inclusive). Its
  stream differs from SplitMix's (gap entry docs/specs/gaps/storage.md, "No
  splitGen in Python"); only the timing of leaving ``CaughtUp`` can show it,
  and it stays in the same range, drawn at the same points.

Implementation module (no contract marker).
"""

from __future__ import annotations

import enum
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from fractions import Fraction
from typing import Any, NoReturn

from vibe.cardano.consensus.blockchain_time import RelativeTime, SystemStart
from vibe.cardano.consensus.hardfork.history.caching import run_with_cached_summary
from vibe.cardano.consensus.hardfork.history.qry import PastHorizonException, slot_to_wallclock
from vibe.cardano.consensus.hardfork.history.summary import Summary
from vibe.cardano.network.block import Origin, Tip, WithOrigin
from vibe.cardano.network.blockfetch.consensus_interface import LedgerStateJudgement
from vibe.cardano.storage.fs.api import (
    AllowExisting,
    FsPath,
    HasFS,
    WriteMode,
    mk_fs_path,
    with_file,
)
from vibe.core import stm
from vibe.core.timer import Clock, register_delay, thread_delay

__all__ = [
    "ALREADY",
    "CANDIDATE_DOES_NOT_INTERSECT",
    "DEFAULT_MAX_CAUGHT_UP_AGE",
    "GSM_TRACE_NAMESPACE",
    "MARKER_FILE",
    "After",
    "Already",
    "CandidateDoesNotIntersect",
    "CandidateVersusSelection",
    "DurationFromNow",
    "GsmEntryPoints",
    "GsmEventEnterCaughtUp",
    "GsmEventInitializedInCaughtUp",
    "GsmEventInitializedInPreSyncing",
    "GsmEventLeaveCaughtUp",
    "GsmEventPreSyncingToSyncing",
    "GsmEventSyncingToPreSyncing",
    "GsmNodeKernelArgs",
    "GsmState",
    "GsmView",
    "HasBeenCaughtUp",
    "MarkerFileView",
    "TraceGsmEvent",
    "WhetherCandidateIsBetter",
    "WrapDurationUntilTooOld",
    "await_has_been_caught_up",
    "clock_system_time_current",
    "gsm_event_for_machine",
    "gsm_event_metric",
    "gsm_event_namespace",
    "gsm_event_severity",
    "gsm_state_to_ledger_judgement",
    "has_been_caught_up",
    "initialization_gsm_state",
    "new_has_been_caught_up",
    "real_duration_until_too_old",
    "real_gsm_entry_points",
    "real_marker_file_view",
    "record_gsm_state",
    "tip_for_machine",
]


class GsmState(enum.Enum):
    """The GSM's states. Haskell: ``data GsmState`` (ouroboros-consensus
    ``Ouroboros/Consensus/Node/GsmState.hs:13-21``): ``PreSyncing`` (syncing,
    the Honest Availability Assumption not satisfied), ``Syncing`` (syncing,
    HAA satisfied), ``CaughtUp``.
    """

    PRE_SYNCING = "PreSyncing"
    SYNCING = "Syncing"
    CAUGHT_UP = "CaughtUp"


# ---------------------------------------------------------------------------
# Interface (GSM:82-174)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class After:
    """``After !NominalDiffTime`` of ``data DurationFromNow`` (GSM:86-92): ``seconds`` from now.

    Invariant (GSM:87): ``seconds`` is positive.
    """

    seconds: Fraction

    def __post_init__(self) -> None:
        if self.seconds <= 0:
            raise ValueError(f"After needs a positive duration, got {self.seconds}")

    def __str__(self) -> str:
        return f"After {_show_seconds(self.seconds)}"


class Already:
    """``Already`` of ``data DurationFromNow`` (GSM:86-92): any non-positive duration. A singleton."""

    _instance: Already | None = None

    def __new__(cls) -> Already:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "Already"

    __str__ = __repr__


ALREADY = Already()

type DurationFromNow = After | Already
"""``data DurationFromNow = After !NominalDiffTime | Already`` (GSM:86-92)."""


class CandidateDoesNotIntersect:
    """``CandidateDoesNotIntersect`` of ``data CandidateVersusSelection`` (GSM:94-104). A singleton.

    The GSM assumes it is ephemeral: the ChainSync client disconnects or
    replaces the candidate (GSM:95-100).
    """

    _instance: CandidateDoesNotIntersect | None = None

    def __new__(cls) -> CandidateDoesNotIntersect:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "CandidateDoesNotIntersect"


CANDIDATE_DOES_NOT_INTERSECT = CandidateDoesNotIntersect()


@dataclass(frozen=True, slots=True)
class WhetherCandidateIsBetter:
    """``WhetherCandidateIsBetter !Bool`` of ``data CandidateVersusSelection`` (GSM:94-104)."""

    better: bool


type CandidateVersusSelection = CandidateDoesNotIntersect | WhetherCandidateIsBetter
"""``data CandidateVersusSelection`` (GSM:94-104)."""


@dataclass(frozen=True, slots=True)
class GsmView[Peer, Selection, ChainSyncState]:
    """What the GSM reads and does. Haskell: ``data GsmView m upstreamPeer selection chainSyncState`` (GSM:106-154).

    ``STM m`` fields take the transaction they run in; the others are plain
    calls.

    Attributes:
        anti_thundering_herd: ``Maybe StdGen``: the generator of the 0-300 s
            bonus added to the too-old timeout each time ``CaughtUp`` is
            entered; ``None`` (tests only) means no bonus.
        get_candidate_over_selection: ``STM m (selection -> chainSyncState
            -> CandidateVersusSelection)``.
        peer_is_idle: ``chainSyncState -> Bool``.
        duration_until_too_old: ``Maybe (selection -> m DurationFromNow)``;
            ``None`` means the selection never becomes too old.
        equivalent: ``selection -> selection -> Bool``.
        get_chain_sync_states: ``STM m (Map upstreamPeer (StrictTVar m
            chainSyncState))``.
        get_current_selection: ``STM m selection``.
        min_caught_up_duration: ``NominalDiffTime`` in seconds: how long the
            node stays in ``CaughtUp`` after entering it from ``Syncing``,
            whatever the selection's age.
        set_caught_up_persistent_mark: ``Bool -> m ()``: touch or remove the
            marker file.
        write_gsm_state: ``GsmState -> m ()``.
        is_haa_satisfied: ``STM m Bool``: whether the Honest Availability
            Assumption holds.
    """

    anti_thundering_herd: random.Random | None
    get_candidate_over_selection: Callable[
        [stm.Transaction], Callable[[Selection, ChainSyncState], CandidateVersusSelection]
    ]
    peer_is_idle: Callable[[ChainSyncState], bool]
    duration_until_too_old: Callable[[Selection], DurationFromNow] | None
    equivalent: Callable[[Selection, Selection], bool]
    get_chain_sync_states: Callable[[stm.Transaction], Mapping[Peer, stm.TVar]]
    get_current_selection: Callable[[stm.Transaction], Selection]
    min_caught_up_duration: Fraction
    set_caught_up_persistent_mark: Callable[[bool], None]
    write_gsm_state: Callable[[GsmState], None]
    is_haa_satisfied: Callable[[stm.Transaction], bool]


@dataclass(frozen=True, slots=True)
class GsmEntryPoints:
    """``data GsmEntryPoints m`` (GSM:161-174): the two ways into the state machine.

    Neither returns. ``enter_caught_up`` assumes the marker file is present,
    ``enter_pre_syncing`` that it is absent (GSM:163-173).
    """

    enter_caught_up: Callable[[], NoReturn]
    enter_pre_syncing: Callable[[], NoReturn]


# ---------------------------------------------------------------------------
# Initialization and the ledger judgement (GSM:176-215)
# ---------------------------------------------------------------------------


def initialization_gsm_state[L](
    get_current_ledger: Callable[[], L],
    get_tip_slot: Callable[[L], WithOrigin[int]],
    mb_duration_until_too_old: WrapDurationUntilTooOld | None,
    marker_file_view: MarkerFileView,
) -> GsmState:
    """The initial :class:`GsmState`; removes a marker that is too old.

    No marker: ``PreSyncing``. A marker and no age limit: ``CaughtUp``. A
    marker and an age limit: ``CaughtUp`` if the current ledger's tip is
    ``After`` the limit, else the marker is removed and ``PreSyncing``.
    ``get_tip_slot`` is ``L.getTipSlot`` (the ``GetTip`` class's method).

    Haskell: ``initializationGsmState`` (GSM:181-207).
    """
    was_caught_up = marker_file_view.has_marker_file()
    if not was_caught_up:
        return GsmState.PRE_SYNCING
    if mb_duration_until_too_old is None:
        return GsmState.CAUGHT_UP
    sno = get_tip_slot(get_current_ledger())
    if isinstance(mb_duration_until_too_old.get_duration_until_too_old(sno), After):
        return GsmState.CAUGHT_UP
    marker_file_view.remove_marker_file()
    return GsmState.PRE_SYNCING


def gsm_state_to_ledger_judgement(state: GsmState) -> LedgerStateJudgement:
    """``PreSyncing`` and ``Syncing`` are ``TooOld``; ``CaughtUp`` is ``YoungEnough``.

    Haskell: ``gsmStateToLedgerJudgement`` (GSM:211-215).
    """
    if state is GsmState.CAUGHT_UP:
        return LedgerStateJudgement.YOUNG_ENOUGH
    return LedgerStateJudgement.TOO_OLD


# ---------------------------------------------------------------------------
# Trace events (GSM:439-456) and cardano-node's rendering of them
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GsmEventInitializedInCaughtUp:
    """``GsmEventInitializedInCaughtUp`` (GSM:441): the GSM started in ``CaughtUp``."""


@dataclass(frozen=True, slots=True)
class GsmEventInitializedInPreSyncing:
    """``GsmEventInitializedInPreSyncing`` (GSM:443): the GSM started in ``PreSyncing``."""


@dataclass(frozen=True, slots=True)
class GsmEventEnterCaughtUp[S]:
    """``GsmEventEnterCaughtUp !Int !selection`` (GSM:447): ``Syncing`` to ``CaughtUp``.

    ``peer_count`` is the number of ChainSync states, ``selection`` the
    traced selection.
    """

    peer_count: int
    selection: S


@dataclass(frozen=True, slots=True)
class GsmEventLeaveCaughtUp[S]:
    """``GsmEventLeaveCaughtUp !selection !DurationFromNow`` (GSM:451): ``CaughtUp`` to ``PreSyncing``.

    ``age`` is the duration the timeout was armed with (``After``), or
    ``Already`` when the selection was too old at once.
    """

    selection: S
    age: DurationFromNow


@dataclass(frozen=True, slots=True)
class GsmEventPreSyncingToSyncing:
    """``GsmEventPreSyncingToSyncing`` (GSM:453): the HAA is now satisfied."""


@dataclass(frozen=True, slots=True)
class GsmEventSyncingToPreSyncing:
    """``GsmEventSyncingToPreSyncing`` (GSM:455): the HAA is no longer satisfied."""


type TraceGsmEvent = (
    GsmEventInitializedInCaughtUp
    | GsmEventInitializedInPreSyncing
    | GsmEventEnterCaughtUp[Any]
    | GsmEventLeaveCaughtUp[Any]
    | GsmEventPreSyncingToSyncing
    | GsmEventSyncingToPreSyncing
)
"""``data TraceGsmEvent selection`` (GSM:439-456)."""

GSM_TRACE_NAMESPACE = ("Consensus", "GSM")
"""The tracer's namespace prefix in cardano-node 11.2.4 (``Cardano/Node/Tracing/Tracers.hs:326``)."""

_EVENT_NAMES: dict[type, tuple[str, str]] = {
    GsmEventInitializedInCaughtUp: ("InitializedInCaughtUp", "Notice"),
    GsmEventInitializedInPreSyncing: ("InitializedInPreSyncing", "Notice"),
    GsmEventEnterCaughtUp: ("EnterCaughtUp", "Notice"),
    GsmEventLeaveCaughtUp: ("LeaveCaughtUp", "Warning"),
    GsmEventPreSyncingToSyncing: ("PreSyncingToSyncing", "Notice"),
    GsmEventSyncingToPreSyncing: ("SyncingToPreSyncing", "Notice"),
}


def gsm_event_namespace(ev: TraceGsmEvent) -> tuple[str, ...]:
    """The event's full trace namespace, e.g. ``("Consensus", "GSM", "EnterCaughtUp")``.

    Haskell: ``namespaceFor`` of ``instance MetaTrace (TraceGsmEvent
    selection)`` (ouroboros-consensus ``tracing/Ouroboros/Consensus/Tracing/Consensus.hs:2149-2157``)
    under the node's prefix (:data:`GSM_TRACE_NAMESPACE`).
    """
    return (*GSM_TRACE_NAMESPACE, _EVENT_NAMES[type(ev)][0])


def gsm_event_severity(ev: TraceGsmEvent) -> str:
    """``severityFor`` (``Tracing/Consensus.hs:2159-2167``): ``Warning`` for leaving ``CaughtUp``, else ``Notice``."""
    return _EVENT_NAMES[type(ev)][1]


def gsm_event_for_machine(
    ev: TraceGsmEvent, selection_for_machine: Callable[[Any], Any] = repr
) -> dict[str, Any]:
    """The event's machine-readable fields, keys as cardano-node writes them.

    Haskell: ``forMachine`` of ``instance LogFormatting (TraceGsmEvent
    selection)`` (``Tracing/Consensus.hs:2097-2132``). ``age`` is
    ``show`` of the ``DurationFromNow`` (``After 1200s``, ``Already``).
    """
    kind = "GsmEvent" + _EVENT_NAMES[type(ev)][0]
    out: dict[str, Any] = {"kind": kind}
    if isinstance(ev, GsmEventEnterCaughtUp):
        out["peerNumber"] = ev.peer_count
        out["currentSelection"] = selection_for_machine(ev.selection)
    elif isinstance(ev, GsmEventLeaveCaughtUp):
        out["currentSelection"] = selection_for_machine(ev.selection)
        out["age"] = str(ev.age)
    return out


def tip_for_machine(tip: Tip) -> dict[str, Any]:
    """A ``Tip``'s machine-readable fields, the node's selection in a GSM event.

    ``TipGenesis`` is ``{"kind": "TipGenesis"}``; ``Tip slot hash blockNo`` is
    ``kind``, ``tipSlotNo``, ``tipHash`` (``renderHeaderHash``, the lower-case
    hex of the raw hash) and ``tipBlockNo``. The kernel traces its selection
    as a ``Tip`` (``castTip . either AF.anchorToTip tipFromHeader . AF.head .
    fst``, ``NodeKernel.hs:279-282``), so this is what
    :func:`gsm_event_for_machine` takes as ``selection_for_machine`` in the
    node.

    Haskell: ``forMachine`` of ``instance LogFormatting (Tip blk)``
    (``Tracing/Consensus.hs:2336-2350``).
    """
    if isinstance(tip.point, Origin):
        return {"kind": "TipGenesis"}
    return {
        "kind": "Tip",
        "tipSlotNo": tip.point.slot,
        "tipHash": bytes(tip.point.hash).hex(),
        "tipBlockNo": tip.block_number,
    }


def gsm_event_metric(ev: TraceGsmEvent) -> int:
    """The ``GSM.state`` metric the event sets: 0 PreSyncing, 1 Syncing, 2 CaughtUp.

    Haskell: ``asMetrics`` (``Tracing/Consensus.hs:2136-2147``).
    """
    if isinstance(ev, (GsmEventEnterCaughtUp, GsmEventInitializedInCaughtUp)):
        return 2
    if isinstance(ev, GsmEventPreSyncingToSyncing):
        return 1
    return 0


def _show_seconds(s: Fraction) -> str:
    """``show`` of a ``NominalDiffTime``: the decimal and an ``s`` (``1200s``, ``0.5s``)."""
    if s.denominator == 1:
        return f"{s.numerator}s"
    # NominalDiffTime is a Pico: at most 12 decimals, trailing zeros dropped.
    whole = (s * 10**12).__floor__()
    text = f"{whole // 10**12}.{whole % 10**12:012d}".rstrip("0")
    return f"{text}s"


# ---------------------------------------------------------------------------
# The real implementation (GSM:217-437)
# ---------------------------------------------------------------------------

_MAX_BOUND_DELAY = Fraction(2**63 - 1, 10**6)
"""``threadDelay maxBound``: ``maxBound :: Int`` microseconds (GSM:354)."""

_ANTI_THUNDERING_HERD_MAX_BONUS = 300
"""``uniformR (0, 300 :: Int)`` seconds (GSM:336-337)."""


def real_gsm_entry_points[S, T](
    tracer_args: tuple[Callable[[S], T], Callable[[TraceGsmEvent], None]],
    gsm_view: GsmView[Any, S, Any],
    clock: Clock | None = None,
) -> GsmEntryPoints:
    """The GSM: ``PreSyncing`` -> ``Syncing`` -> ``CaughtUp`` -> ``PreSyncing``.

    * ``PreSyncing``: wait for the HAA, then ``write_gsm_state(Syncing)`` and
      trace ``GsmEventPreSyncingToSyncing`` (GSM:281-288, :431-433).
    * ``Syncing``: in one transaction, the HAA lost gives ``PreSyncing``
      (``GsmEventSyncingToPreSyncing``); otherwise wait until there is at
      least one ChainSync state, every peer idles and no candidate is better
      than the selection (``blockUntilCaughtUp``, GSM:377-407). Then
      ``write_gsm_state(CaughtUp)`` first, touch the marker second, trace,
      and stay at least ``min_caught_up_duration`` (GSM:290-315).
    * ``CaughtUp``: draw the bonus (0-300 s, once per stay), then arm a
      timeout at the selection's age limit plus the bonus, re-armed each
      time the selection changes (``equivalent``); when it fires, or the
      selection is already too old, remove the marker first,
      ``write_gsm_state(PreSyncing)`` second, and trace
      ``GsmEventLeaveCaughtUp`` (GSM:271-279, :317-375). ``CaughtUp`` always
      leaves to ``PreSyncing``.

    ``tracer_args`` is ``(cnvSelection, tracer)``: the selection is converted
    for the trace. Every delay uses ``clock`` (the real clock by default).

    Haskell: ``realGsmEntryPoints`` (GSM:231-437).
    """
    cnv_selection, tracer = tracer_args
    view = gsm_view

    def enter_caught_up() -> NoReturn:
        """``enterCaughtUp`` (GSM:261-264)."""
        tracer(GsmEventInitializedInCaughtUp())
        run(GsmState.CAUGHT_UP, view.anti_thundering_herd)

    def enter_pre_syncing() -> NoReturn:
        """``enterPreSyncing`` (GSM:266-269)."""
        tracer(GsmEventInitializedInPreSyncing())
        run(GsmState.PRE_SYNCING, view.anti_thundering_herd)

    def run(state: GsmState, g: random.Random | None) -> NoReturn:
        """The three mutually tail-recursive ``enter*'`` functions, one turn per call."""
        while True:
            if state is GsmState.CAUGHT_UP:
                g = enter_caught_up_(g)
                state = GsmState.PRE_SYNCING
            elif state is GsmState.PRE_SYNCING:
                enter_pre_syncing_()
                state = GsmState.SYNCING
            else:
                state = enter_syncing_()

    def enter_caught_up_(g: random.Random | None) -> random.Random | None:
        """``enterCaughtUp'`` (GSM:271-279): wait until too old, then marker off, then ``PreSyncing``."""
        g2, ev = block_while_caught_up(g)
        view.set_caught_up_persistent_mark(False)
        view.write_gsm_state(GsmState.PRE_SYNCING)
        tracer(ev)
        return g2

    def enter_pre_syncing_() -> None:
        """``enterPreSyncing'`` (GSM:281-288)."""
        block_until_honest_availability_assumption()
        view.write_gsm_state(GsmState.SYNCING)
        tracer(GsmEventPreSyncingToSyncing())

    def enter_syncing_() -> GsmState:
        """``enterSyncing'`` (GSM:290-315); returns the state it moved to."""
        mev = stm.atomically(syncing_transaction, max_retries=stm.BLOCKING)
        if mev is None:
            view.write_gsm_state(GsmState.PRE_SYNCING)
            tracer(GsmEventSyncingToPreSyncing())
            return GsmState.PRE_SYNCING
        view.write_gsm_state(GsmState.CAUGHT_UP)
        view.set_caught_up_persistent_mark(True)
        tracer(mev)
        # GSM:310-313: stay in CaughtUp for minCaughtUpDuration, whatever the selection's age.
        thread_delay(view.min_caught_up_duration, clock)
        return GsmState.CAUGHT_UP

    def syncing_transaction(tx: stm.Transaction) -> GsmEventEnterCaughtUp[T] | None:
        """``(Nothing <$ blockWhileHonestAvailabilityAssumption) `orElse` (Just <$> blockUntilCaughtUp)``.

        GSM:294-297, as one body (decision Q9). The left branch,
        ``check . not =<< isHaaSatisfied`` (GSM:435-437), only reads: it
        succeeds exactly when the HAA is not satisfied, and when it retries
        ``orElse`` keeps its reads and runs the right branch, which may retry
        in turn and then waits on both branches' reads. Reading the HAA first
        and then running ``blockUntilCaughtUp`` in the same transaction commits
        the same answer and retries on the same ``TVar``s.
        """
        if not view.is_haa_satisfied(tx):
            return None
        return block_until_caught_up(tx)

    def block_while_caught_up(
        g: random.Random | None,
    ) -> tuple[random.Random | None, GsmEventLeaveCaughtUp[T]]:
        """``blockWhileCaughtUp`` (GSM:317-342): draw the bonus once, then wait until too old."""
        if g is None:
            bonus = 0  # disabled in some tests (GSM:334)
        else:
            bonus = g.randint(0, _ANTI_THUNDERING_HERD_MAX_BONUS)
        selection = stm.atomically(view.get_current_selection, max_retries=stm.BLOCKING)
        return g, block_while_caught_up_helper(Fraction(bonus), selection)

    def block_while_caught_up_helper(bonus: Fraction, selection: S) -> GsmEventLeaveCaughtUp[T]:
        """``blockWhileCaughtUpHelper`` (GSM:344-375), its recursion as a loop."""
        while True:
            traced_selection = cnv_selection(selection)
            if view.duration_until_too_old is None:
                while True:  # forever $ threadDelay maxBound (GSM:354)
                    thread_delay(_MAX_BOUND_DELAY, clock)
            duration = view.duration_until_too_old(selection)
            if isinstance(duration, Already):
                return GsmEventLeaveCaughtUp(traced_selection, ALREADY)
            var_timeout_expired = register_delay(duration.seconds + bonus, clock)

            def wait(
                tx: stm.Transaction,
                selection: S = selection,
                duration: After = duration,
                traced: T = traced_selection,
                var: stm.TVar = var_timeout_expired,
            ) -> tuple[GsmEventLeaveCaughtUp[T] | None, S | None]:
                expired = tx.read(var)
                if expired:
                    return GsmEventLeaveCaughtUp(traced, duration), None
                selection2 = view.get_current_selection(tx)
                stm.check(not view.equivalent(selection, selection2))
                return None, selection2

            ev, selection2 = stm.atomically(wait, max_retries=stm.BLOCKING)
            if ev is not None:
                return ev
            selection = selection2  # type: ignore[assignment]

    def block_until_caught_up(tx: stm.Transaction) -> GsmEventEnterCaughtUp[T]:
        """``blockUntilCaughtUp`` (GSM:377-407).

        Stage 1: some ChainSync state exists and every peer idles. Stage 2:
        no candidate is better than the selection (``CandidateDoesNotIntersect``
        blocks as well). Stage 3 is the STM's: the transaction re-runs if any
        ``TVar`` it read changed (GSM:409-429).
        """
        vars_state = view.get_chain_sync_states(tx)
        states = [tx.read(v) for v in vars_state.values()]
        stm.check(len(states) > 0 and all(view.peer_is_idle(s) for s in states))
        selection = view.get_current_selection(tx)
        candidates = [tx.read(v) for v in vars_state.values()]
        candidate_over_selection = view.get_candidate_over_selection(tx)
        not_better = WhetherCandidateIsBetter(False)
        stm.check(all(candidate_over_selection(selection, c) == not_better for c in candidates))
        return GsmEventEnterCaughtUp(len(states), cnv_selection(selection))

    def block_until_honest_availability_assumption() -> None:
        """``blockUntilHonestAvailabilityAssumption = atomically $ check =<< isHaaSatisfied`` (GSM:431-433)."""
        stm.atomically(lambda tx: stm.check(view.is_haa_satisfied(tx)), max_retries=stm.BLOCKING)

    return GsmEntryPoints(enter_caught_up=enter_caught_up, enter_pre_syncing=enter_pre_syncing)


# ---------------------------------------------------------------------------
# A real durationUntilTooOld (GSM:458-502)
# ---------------------------------------------------------------------------

DEFAULT_MAX_CAUGHT_UP_AGE = Fraction(20 * 60)
"""``llrnMaxCaughtUpAge``: 20 minutes, the node's default (ouroboros-consensus-diffusion
``Ouroboros/Consensus/Node.hs:1142``); also its ``gsmMinCaughtUpDuration`` (Node.hs:987)."""


@dataclass(frozen=True, slots=True)
class WrapDurationUntilTooOld:
    """``newtype WrapDurationUntilTooOld m blk`` (GSM:462-464): the age check of a ledger tip slot."""

    get_duration_until_too_old: Callable[[WithOrigin[int]], DurationFromNow]


def real_duration_until_too_old[C, L](
    hard_fork_summary: Callable[[C, L], Summary],
    lcfg: C,
    get_ledger_state: Callable[[], L],
    max_caught_up_age: Fraction,
    system_time_current: Callable[[], RelativeTime],
) -> WrapDurationUntilTooOld:
    """How long until a tip slot is ``max_caught_up_age`` older than the wall clock.

    The slot's onset (``slotToWallclock``) plus ``max_caught_up_age`` is the
    limit; ``Already`` when the limit is not after now, else ``After`` the
    difference. ``Origin`` counts from the system start. A slot past the
    current ledger's horizon is ``Already``, even after the cached summary is
    refreshed (GSM:478-480). The summary is computed once now and cached
    (``runWithCachedSummary``, ``vibe.cardano.consensus.hardfork.history.caching``).

    ``hard_fork_summary`` is the ``HasHardForkHistory`` method
    (``hardForkSummary``); ``system_time_current`` is ``systemTimeCurrent``
    of the node's ``SystemTime`` (see :func:`clock_system_time_current`).

    Haskell: ``realDurationUntilTooOld`` (GSM:467-502).
    """
    runner = run_with_cached_summary(lambda: hard_fork_summary(lcfg, get_ledger_state()))

    def to_dur(now: RelativeTime, onset: RelativeTime) -> DurationFromNow:
        limit = onset.seconds + max_caught_up_age
        if limit <= now.seconds:
            return ALREADY
        return After(limit - now.seconds)

    def get(wo_slot: WithOrigin[int]) -> DurationFromNow:
        now = system_time_current()
        if isinstance(wo_slot, Origin):
            return to_dur(now, RelativeTime(Fraction(0)))
        try:
            onset, _slot_len = runner.cached_run_query(slot_to_wallclock(wo_slot))
        except PastHorizonException:
            return ALREADY
        return to_dur(now, onset)

    return WrapDurationUntilTooOld(get)


_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def clock_system_time_current(
    start: SystemStart, clock: Clock | None = None
) -> Callable[[], RelativeTime]:
    """``systemTimeCurrent = toRelativeTime start <$> getCurrentTime`` over ``clock``, synchronously.

    The GSM thread is a plain thread, and ``SystemTime``'s methods are async
    here, so the GSM takes this synchronous form. With the real clock it is
    the OS wall clock in nanoseconds; under a ``SimClock`` it is the simulated
    wall clock, as ``getCurrentTime`` is under IOSim.

    Haskell: ``defaultSystemTime`` (ouroboros-consensus
    ``Ouroboros/Consensus/BlockchainTime/WallClock/Default.hs:12-21``).
    """
    from vibe.core.timer import get_current_time_ns

    delta = start.utc - _EPOCH
    start_us = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    start_s = Fraction(start_us, 1_000_000)

    def current() -> RelativeTime:
        return RelativeTime(Fraction(get_current_time_ns(clock), 10**9) - start_s)

    return current


# ---------------------------------------------------------------------------
# The marker file (GSM:504-556)
# ---------------------------------------------------------------------------

MARKER_FILE: FsPath = mk_fs_path(["CaughtUpMarker"])
"""``markerFile = mkFsPath ["CaughtUpMarker"]`` (GSM:555-556), inside the GSM's own ``HasFS`` (``gsm/``)."""


@dataclass(frozen=True, slots=True)
class MarkerFileView:
    """``data MarkerFileView m`` (GSM:514-524): the caught-up marker file.

    ``remove_marker_file`` raises ``FsError`` (``FsResourceDoesNotExist``)
    when the file is absent; ``touch_marker_file`` is idempotent.
    """

    has_marker_file: Callable[[], bool]
    remove_marker_file: Callable[[], None]
    touch_marker_file: Callable[[], None]


def real_marker_file_view(chain_db: object, has_fs: HasFS[Any]) -> MarkerFileView:
    """The marker file ``CaughtUpMarker`` on ``has_fs`` (the ChainDB's ``gsm`` mount).

    ``touch`` creates the ``HasFS`` root if missing, then the file with
    ``WriteMode MustBeNew`` unless it exists (no fsync, as Haskell's
    ``withFile`` does none); ``remove`` is ``removeFile``, which raises when
    the file is absent. ``chain_db`` is unused, as in Haskell, where it only
    ensures one process uses the file system (GSM:526-529).

    Haskell: ``realMarkerFileView`` (GSM:530-548).
    """
    del chain_db

    def has_marker_file() -> bool:
        return has_fs.does_file_exist(MARKER_FILE)

    def remove_marker_file() -> None:
        has_fs.remove_file(MARKER_FILE)

    def touch_marker_file() -> None:
        has_fs.create_directory_if_missing(True, mk_fs_path([]))
        if not has_marker_file():
            with with_file(has_fs, MARKER_FILE, WriteMode(AllowExisting.MUST_BE_NEW)):
                pass

    return MarkerFileView(has_marker_file, remove_marker_file, touch_marker_file)


# ---------------------------------------------------------------------------
# NodeKernel arguments (GSM:558-573)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GsmNodeKernelArgs:
    """``data GsmNodeKernelArgs m blk`` (GSM:563-573): what the NodeKernel takes because of the GSM."""

    gsm_anti_thundering_herd: random.Random
    gsm_duration_until_too_old: WrapDurationUntilTooOld | None
    gsm_marker_file_view: MarkerFileView
    gsm_min_caught_up_duration: Fraction
    gsm_has_been_caught_up: HasBeenCaughtUp


# ---------------------------------------------------------------------------
# Whether the node has been caught up (GSM:575-605)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class HasBeenCaughtUp:
    """``newtype HasBeenCaughtUp m = HasBeenCaughtUp (StrictTVar m (Maybe Bool))`` (GSM:588).

    ``var`` holds ``None`` (``Nothing``: no state recorded yet), then whether
    the GSM has been in ``CaughtUp`` at any point; once ``True`` it stays
    ``True`` (a node that loses its peers has still been caught up).

    ``runWith`` (Consensus/Node.hs:481) creates it before the ChainDB opens
    (line 514) and hands it to ``delaySnapshotsOnceCaughtUp`` (Node.hs:896-907),
    whose ``cdbsDelaySnapshots`` blocks in :func:`await_has_been_caught_up`
    until the first state is recorded.
    """

    var: stm.TVar


def new_has_been_caught_up() -> HasBeenCaughtUp:
    """Haskell: ``newHasBeenCaughtUp = HasBeenCaughtUp <$> newTVarIO Nothing`` (GSM:590-591)."""
    return HasBeenCaughtUp(stm.TVar(None))


def record_gsm_state(tx: stm.Transaction, hbc: HasBeenCaughtUp, gsm_state: GsmState) -> None:
    """Record that the GSM is in ``gsm_state``, in ``tx``.

    Haskell: ``recordGsmState`` (GSM:593-597): ``modifyTVar var $ \\wasCaughtUp ->
    Just $! wasCaughtUp == Just True || gsmState == CaughtUp``.
    """
    was_caught_up = tx.read(hbc.var)
    tx.write(hbc.var, was_caught_up is True or gsm_state is GsmState.CAUGHT_UP)


def has_been_caught_up(tx: stm.Transaction, hbc: HasBeenCaughtUp) -> bool | None:
    """Whether the node has been caught up, ``None`` if not known yet. Haskell: ``hasBeenCaughtUp`` (GSM:599-601)."""
    value: bool | None = tx.read(hbc.var)
    return value


def await_has_been_caught_up(tx: stm.Transaction, hbc: HasBeenCaughtUp) -> bool:
    """Whether the node has been caught up, retrying until that is known.

    Haskell: ``awaitHasBeenCaughtUp var = hasBeenCaughtUp var >>= maybe retry pure`` (GSM:603-605).
    """
    value = has_been_caught_up(tx, hbc)
    if value is None:
        raise stm.RetryTransaction
    return value
