"""The node kernel's Genesis State Machine: its arguments, its initial state and its thread.

Haskell: ``Ouroboros.Consensus.NodeKernel`` (NK below) and
``Ouroboros.Consensus.Node`` (NODE below), ouroboros-consensus 88ae3dbc,
``ouroboros-consensus-diffusion/src/ouroboros-consensus-diffusion/Ouroboros/Consensus/``.
The state machine itself is the library :mod:`vibe.cardano.node.gsm`
(M7.3.19b); this module wires it into the running node (M7.3.19c):

* ``GsmNodeKernelArgs`` as ``runWith`` builds them (NODE:565-574, :982-989;
  ``llrnMaxCaughtUpAge``, NODE:1142): :func:`node_gsm_kernel_args`;
* ``varGsmState`` of ``initInternalState`` (NK:488-496): :func:`init_gsm_state`;
* the ``GsmView`` of ``initNodeKernel`` (NK:277-330): :func:`node_gsm_view`,
  with ``writeGsmState`` (NK:318-323, :func:`mk_write_gsm_state`), the
  selection read under the ChainDB's ``cdbChain`` lock
  (:func:`chain_db_current_selection`) and the tracer's selection, a ``Tip``
  (NK:279-282, :func:`selection_tip`);
* ``forkLinkedThread registry "NodeKernel.GSM"`` (NK:331-334): :func:`fork_gsm`.

Praos mode. The HAA signal the GSM waits for is the kernel's
``varOutboundConnectionsState`` (NK:275, :324-330), which the kernel hands to
peer selection (``node/run.py`` ``_kernel_peer_selection``) and the governor
writes after every decision (M7.7.17b). A node started without the caught-up
marker waits in ``PreSyncing`` until that says ``TrustedStateWithExternalPeers``
(an Unrestricted node without bootstrap peers never does, as in Haskell). A node whose marker is young starts in
``CaughtUp`` and leaves it to ``PreSyncing`` once its tip is 20 min old plus
the 0-300 s bonus (GSM:317-375). Neither changes the selected chain in
Praos mode: the GSM's state feeds the snapshot delay (``HasBeenCaughtUp``),
the fetch mode's judgement, the chain-sync handles' (no-op) LoP update and
peer selection's judgement.

Implementation module (no contract marker).
"""

from __future__ import annotations

import json
import logging
import random
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from vibe.cardano.network.anchored_fragment import anchor_to_tip
from vibe.cardano.network.block import Tip, WithOrigin, tip_from_header
from vibe.cardano.network.peer_selection.governor.outbound_state import (
    OutboundConnectionsState,
)
from vibe.core import stm
from vibe.core.timer import REAL_CLOCK, Clock, Seconds, atomically_with_monotonic_time
from vibe.core.timer import register_delay as _register_delay

from .gsm import (
    CANDIDATE_DOES_NOT_INTERSECT,
    DEFAULT_MAX_CAUGHT_UP_AGE,
    CandidateVersusSelection,
    GsmNodeKernelArgs,
    GsmState,
    GsmView,
    HasBeenCaughtUp,
    TraceGsmEvent,
    WhetherCandidateIsBetter,
    clock_system_time_current,
    gsm_event_for_machine,
    gsm_event_namespace,
    gsm_event_severity,
    gsm_state_to_ledger_judgement,
    initialization_gsm_state,
    real_duration_until_too_old,
    real_gsm_entry_points,
    real_marker_file_view,
    record_gsm_state,
    tip_for_machine,
)

__all__ = [
    "GSM_LOGGER",
    "GSM_THREAD",
    "InterruptibleClock",
    "cardano_ledger_tip_slot",
    "chain_db_current_selection",
    "fork_gsm",
    "gsm_tracer",
    "init_gsm_state",
    "mk_write_gsm_state",
    "node_gsm_kernel_args",
    "node_gsm_view",
    "selection_tip",
    "start_cardano_gsm",
]

#: The label of the GSM's linked thread (NK:332).
GSM_THREAD = "NodeKernel.GSM"

#: The logger of the node's GSM events (``gsmTracer``).
GSM_LOGGER = "vibe.cardano.node.gsm"

_logger = logging.getLogger(GSM_LOGGER)

#: The GSM's selection in the node: ``(getCurrentChainWithTime, ledgerState <$> getCurrentLedger)``
#: (NK:310-313), the headers with their slot times and the current ledger state.
type Selection = tuple[Any, Any]


def cardano_ledger_tip_slot(lst: Any) -> WithOrigin[int]:
    """``getTipSlot`` of the hard fork ledger state: ``pointSlot . getTip``.

    Haskell: ``getTipSlot = pointSlot . getTip`` (``Ouroboros/Consensus/Ledger/Basics.hs:69-70``)
    over ``GetTip (LedgerState (HardForkBlock xs))``
    (HardFork/Combinator/Ledger.hs:136-140), here
    :func:`~vibe.cardano.storage.ledger_db.ext_ledger.hard_fork_get_tip`.
    """
    from vibe.cardano.network.block import point_slot
    from vibe.cardano.storage.ledger_db.ext_ledger import hard_fork_get_tip

    return point_slot(hard_fork_get_tip(lst))


def node_gsm_kernel_args(
    chain_db: Any,
    gsm_has_fs: Any,
    ledger_config: Any,
    system_start: Any,
    *,
    anti_thundering_herd: random.Random,
    has_been_caught_up: HasBeenCaughtUp,
    clock: Any = None,
) -> GsmNodeKernelArgs:
    """The node's ``GsmNodeKernelArgs``, as ``runWith`` builds them once the ChainDB is open.

    * ``gsmDurationUntilTooOld``: ``realDurationUntilTooOld (configLedger cfg)
      (ledgerState <$> ChainDB.getCurrentLedger chainDB) llrnMaxCaughtUpAge
      systemTime`` (NODE:566-571), with ``llrnMaxCaughtUpAge`` 20 min
      (NODE:1142) and the hard fork ``hardForkSummary``
      (:func:`~vibe.cardano.consensus.hardfork.combinator.ledger.hard_fork_summary`).
      ``systemTime`` is the node's ``defaultSystemTime systemStart``
      (NODE:506-510), read synchronously over ``clock``
      (:func:`~vibe.cardano.node.gsm.clock_system_time_current`);
    * ``gsmMarkerFileView``: ``realMarkerFileView chainDB`` of
      ``cdbsHasFSGsmDB`` of the arguments the ChainDB was opened with
      (NODE:572-574): ``gsm_has_fs``, the volatile DB's ``gsm`` mount;
    * ``gsmMinCaughtUpDuration = maxCaughtUpAge``, the same 20 min (NODE:987);
    * ``gsmAntiThunderingHerd``: the first generator ``runWith`` splits off
      (NODE:661), and ``gsmHasBeenCaughtUp``: the ``HasBeenCaughtUp`` the
      ChainDB's snapshot runner waits on (NODE:514, :542).

    Haskell: ``runWith`` (NODE:565-574) and ``mkNodeKernelArgs`` (NODE:982-989).
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary

    duration = real_duration_until_too_old(
        hard_fork_summary,
        ledger_config,
        lambda: chain_db.get_current_ledger().ledger_state,
        DEFAULT_MAX_CAUGHT_UP_AGE,
        clock_system_time_current(system_start, clock),
    )
    return GsmNodeKernelArgs(
        gsm_anti_thundering_herd=anti_thundering_herd,
        gsm_duration_until_too_old=duration,
        gsm_marker_file_view=real_marker_file_view(chain_db, gsm_has_fs),
        gsm_min_caught_up_duration=DEFAULT_MAX_CAUGHT_UP_AGE,
        gsm_has_been_caught_up=has_been_caught_up,
    )


def init_gsm_state(
    gsm_args: GsmNodeKernelArgs,
    get_current_ledger_state: Callable[[], Any],
    get_tip_slot: Callable[[Any], WithOrigin[int]],
) -> stm.TVar:
    """The kernel's ``varGsmState``: the initial state, recorded, in a new ``TVar``.

    ``initializationGsmState`` over the ChainDB's current ledger (the
    selection after initial chain selection), its age limit and the marker
    file: no marker gives ``PreSyncing``, a young one ``CaughtUp``, and one
    too old is removed first, then ``PreSyncing`` (GSM:181-207). The state is
    then recorded in ``gsmHasBeenCaughtUp``, which releases the ChainDB's
    snapshot runner (``awaitHasBeenCaughtUp``, GSM:603-605), and becomes the
    ``TVar``'s value.

    Haskell: ``initInternalState`` (NK:488-496).
    """
    state = initialization_gsm_state(
        get_current_ledger_state,
        get_tip_slot,
        gsm_args.gsm_duration_until_too_old,
        gsm_args.gsm_marker_file_view,
    )
    hbc = gsm_args.gsm_has_been_caught_up
    stm.atomically(lambda tx: record_gsm_state(tx, hbc, state))
    return stm.TVar(state)


# ---------------------------------------------------------------------------
# The kernel's GsmView (NK:277-330)
# ---------------------------------------------------------------------------


def selection_tip(selection: Selection) -> Tip:
    """The selection as the GSM's trace shows it: the tip of its header fragment.

    ``castTip . either AF.anchorToTip tipFromHeader . AF.head . fst``: the
    newest header's ``Tip``, or the anchor's when the fragment is empty.
    ``castTip`` only changes the hash's phantom type.

    Haskell: the first component of ``gsmTracerArgs`` (NK:279-282).
    """
    headers = selection[0]
    if headers.null():
        return anchor_to_tip(headers.anchor)
    return tip_from_header(headers.head())


def chain_db_current_selection(chain_db: Any) -> Callable[[stm.Transaction], Selection]:
    """``getCurrentSelection`` over the node's ChainDB, in the caller's transaction.

    Haskell reads ``getCurrentChainWithTime`` and ``getCurrentLedger`` in one
    ``STM`` transaction (NK:310-313), so the pair is always one selection.
    vibe's ``getCurrentLedger`` is no ``STM`` read, and a selection change
    publishes the LedgerDB before it writes ``cdbChain``: a lock-free pair
    could hold the new ledger with the old headers. ``switchTo`` holds the
    ``cdbChain`` lock across both writes
    (:func:`~vibe.cardano.storage.chain_db.chain_sel.switch_to`), so both are
    read under that lock (``chain_lock``) here, and the headers through the
    transaction (``cdbChain`` is a ``TVar``): a selection change after the
    read fails the commit and the transaction runs again, and one while the
    GSM waits in ``retry`` wakes it, as the ``TVar`` read does in Haskell.
    """

    def get(tx: stm.Transaction) -> Selection:
        with chain_db.chain_lock():
            headers = chain_db.get_current_chain_with_time(tx)
            lst = chain_db.get_current_ledger().ledger_state
        return headers, lst

    return get


def mk_write_gsm_state(
    var_gsm_state: stm.TVar,
    has_been_caught_up: HasBeenCaughtUp,
    handles: Any,
    clock: Clock | None = None,
) -> Callable[[GsmState], None]:
    """``writeGsmState``: one transaction that writes the state, records it and tells every handle.

    ``atomicallyWithMonotonicTime``: the monotonic time is read once, then in
    one transaction the kernel's ``varGsmState`` is written, the state is
    recorded in ``HasBeenCaughtUp`` (sticky once ``CaughtUp``; the snapshot
    runner's delay, GSM:593-597) and every chain-sync handle's
    ``cschOnGsmStateChanged`` runs with the state and that time, so every
    handle sees the same state at the same time.

    Haskell: ``GSM.writeGsmState`` of the kernel's ``GsmView`` (NK:318-323).
    """

    def write(gsm_state: GsmState) -> None:
        def body(tx: stm.Transaction, time: int) -> None:
            tx.write(var_gsm_state, gsm_state)
            record_gsm_state(tx, has_been_caught_up, gsm_state)
            for handle in handles.cschc_map(tx).values():
                handle.csch_on_gsm_state_changed(tx, gsm_state, time)

        atomically_with_monotonic_time(body, clock)

    return write


def node_gsm_view(
    gsm_args: GsmNodeKernelArgs,
    *,
    var_gsm_state: stm.TVar,
    var_outbound_connections_state: stm.TVar,
    handles: Any,
    get_current_selection: Callable[[stm.Transaction], Selection],
    prefer_candidate: Callable[[Any, Any], bool],
    get_tip_slot: Callable[[Any], WithOrigin[int]],
    clock: Clock | None = None,
) -> GsmView[Any, Selection, Any]:
    """The kernel's ``GsmView``: what the GSM reads and does in the node.

    * ``antiThunderingHerd = Just gsmAntiThunderingHerd`` (NK:288);
    * ``getCandidateOverSelection`` (NK:289-302): ``CandidateDoesNotIntersect``
      when the selection's headers and the peer's ``csCandidate`` have no
      intersection point, else whether ``shouldSwitch (preferAnchoredCandidate
      (configBlock cfg) weights headers candidate)``: ``prefer_candidate``,
      called only on intersecting fragments. The Peras weight snapshot is
      always empty at 11.2.4 (the ChainDB contract has no Peras fields), so
      it is the weight-free comparison, read once per transaction as Haskell
      reads ``getPerasWeightSnapshot`` (no ``TVar`` to read here);
    * ``peerIsIdle = csIdling`` (NK:303);
    * ``durationUntilTooOld``: ``gsmDurationUntilTooOld`` of the selection's
      ledger state's tip slot (NK:304-307);
    * ``equivalent = (==) `on` (AF.headPoint . fst)`` (NK:308);
    * ``getChainSyncStates = fmap cschState <$> cschcMap varChainSyncHandles``
      (NK:309);
    * ``getCurrentSelection`` (NK:310-313): ``get_current_selection``
      (:func:`chain_db_current_selection` in the node);
    * ``minCaughtUpDuration = gsmMinCaughtUpDuration`` (NK:314);
    * ``setCaughtUpPersistentMark``: touch the marker, or remove it (NK:315-317);
      a removal of a missing marker raises, and the linked thread takes the
      node down, as in Haskell (GSM:517-519);
    * ``writeGsmState``: :func:`mk_write_gsm_state` (NK:318-323);
    * ``isHaaSatisfied``: ``varOutboundConnectionsState`` is
      ``TrustedStateWithExternalPeers`` (NK:324-330).

    ``clock`` is the clock ``writeGsmState`` reads its time from.

    Haskell: the ``GSM.GsmView`` record of ``initNodeKernel`` (NK:284-330).
    """
    wd = gsm_args.gsm_duration_until_too_old
    marker = gsm_args.gsm_marker_file_view

    def get_candidate_over_selection(
        _tx: stm.Transaction,
    ) -> Callable[[Selection, Any], CandidateVersusSelection]:
        def over(selection: Selection, state: Any) -> CandidateVersusSelection:
            headers = selection[0]
            candidate = state.cs_candidate
            if headers.intersection_point(candidate) is None:
                return CANDIDATE_DOES_NOT_INTERSECT
            return WhetherCandidateIsBetter(prefer_candidate(headers, candidate))

        return over

    duration_until_too_old = (
        None
        if wd is None
        else (lambda selection: wd.get_duration_until_too_old(get_tip_slot(selection[1])))
    )

    def set_caught_up_persistent_mark(upd: bool) -> None:
        if upd:
            marker.touch_marker_file()
        else:
            marker.remove_marker_file()

    def is_haa_satisfied(tx: stm.Transaction) -> bool:
        ocs = tx.read(var_outbound_connections_state)
        return ocs is OutboundConnectionsState.TRUSTED_STATE_WITH_EXTERNAL_PEERS

    def get_chain_sync_states(tx: stm.Transaction) -> Mapping[Any, stm.TVar]:
        return {peer: h.csch_state for peer, h in handles.cschc_map(tx).items()}

    return GsmView(
        anti_thundering_herd=gsm_args.gsm_anti_thundering_herd,
        get_candidate_over_selection=get_candidate_over_selection,
        peer_is_idle=lambda state: bool(state.cs_idling),
        duration_until_too_old=duration_until_too_old,
        equivalent=lambda a, b: a[0].head_point() == b[0].head_point(),
        get_chain_sync_states=get_chain_sync_states,
        get_current_selection=get_current_selection,
        min_caught_up_duration=gsm_args.gsm_min_caught_up_duration,
        set_caught_up_persistent_mark=set_caught_up_persistent_mark,
        write_gsm_state=mk_write_gsm_state(
            var_gsm_state, gsm_args.gsm_has_been_caught_up, handles, clock
        ),
        is_haa_satisfied=is_haa_satisfied,
    )


# ---------------------------------------------------------------------------
# The tracer and the thread (NK:279-282, :331-334)
# ---------------------------------------------------------------------------


def gsm_tracer(ev: TraceGsmEvent) -> None:
    """``gsmTracer``: each event logged under its namespace, with its machine fields.

    ``Consensus.GSM.<event>`` (the node's namespace, ``GSM_TRACE_NAMESPACE``)
    then the ``forMachine`` JSON, the selection a ``Tip``
    (``Tracing/Consensus.hs:2097-2132``, :2336-2350). Haskell's ``Notice``
    is ``INFO`` and ``Warning`` (``GsmEventLeaveCaughtUp``) is ``WARNING``
    (``severityFor``, :2159-2167). vibe-only in form, as the other node
    traces are (``vibe.cardano.node.n2n_trace``).
    """
    level = logging.WARNING if gsm_event_severity(ev) == "Warning" else logging.INFO
    if _logger.isEnabledFor(level):
        body = gsm_event_for_machine(ev, tip_for_machine)
        _logger.log(level, "%s %s", ".".join(gsm_event_namespace(ev)), json.dumps(body))


#: The longest single wait of :meth:`InterruptibleClock.thread_delay`: one day.
_MAX_DELAY_CHUNK = Fraction(86_400)


@dataclass(frozen=True, slots=True)
class InterruptibleClock:
    """``base``'s time, with a ``threadDelay`` that a cancel interrupts.

    GHC's ``threadDelay`` is interruptible, and the registry's cancel ends the
    GSM in its 20 min ``minCaughtUpDuration`` sleep (GSM:310-313) or its
    ``threadDelay maxBound`` (GSM:354) at once. ``REAL_CLOCK.thread_delay`` is
    ``time.sleep``, which CPython's asynchronous exception cannot interrupt,
    and a ``SimClock``'s sleeps only in the threads it forks. Here the delay
    is a ``registerDelay`` ``TVar`` of ``base`` waited for in STM ``retry``,
    which the registry's ``throwTo`` wakes; a delay past one day is waited
    for one day at a time (the real timer's wait takes a bounded timeout).
    Every other method is ``base``'s.

    vibe-only in form: Haskell's IO needs no wrapper.
    """

    base: Clock = REAL_CLOCK

    def monotonic_ns(self) -> int:
        return self.base.monotonic_ns()

    def wall_clock_ns(self) -> int:
        return self.base.wall_clock_ns()

    def register_delay(self, seconds: Seconds) -> stm.TVar:
        return _register_delay(seconds, self.base)

    def thread_delay(self, seconds: Seconds) -> None:
        remaining = Fraction(seconds)
        while remaining > 0:
            chunk = min(remaining, _MAX_DELAY_CHUNK)
            var = _register_delay(chunk, self.base)
            stm.atomically(lambda tx, v=var: stm.check(tx.read(v)), max_retries=stm.BLOCKING)
            remaining -= chunk


def fork_gsm(
    registry: Any,
    view: GsmView[Any, Selection, Any],
    var_gsm_state: stm.TVar,
    *,
    tracer: Callable[[TraceGsmEvent], None] = gsm_tracer,
    clock: Clock | None = None,
) -> Any:
    """Fork the GSM as the registry's linked thread ``NodeKernel.GSM``.

    The entry point follows the judgement of the kernel's state when the
    thread is forked: ``TooOld`` (``PreSyncing``) enters ``PreSyncing``
    (``enterPreSyncing``), ``YoungEnough`` (``CaughtUp``) enters ``CaughtUp``
    (``enterCaughtUp``). Neither returns; a failure (a missing marker
    removed) is linked and ends the node. The GSM's delays run on
    :class:`InterruptibleClock` of ``clock`` (the real clock by default), so
    closing the registry interrupts them.

    Haskell: ``judgment <- GSM.gsmStateToLedgerJudgement <$> readTVarIO varGsmState``
    and ``forkLinkedThread registry "NodeKernel.GSM"`` (NK:331-334), with
    ``GSM.realGsmEntryPoints gsmTracerArgs`` (NK:278-287).
    """
    from vibe.cardano.network.blockfetch.consensus_interface import LedgerStateJudgement

    gsm = real_gsm_entry_points(
        (selection_tip, tracer),
        view,
        InterruptibleClock(REAL_CLOCK if clock is None else clock),
    )
    judgement = gsm_state_to_ledger_judgement(stm.atomically(lambda tx: tx.read(var_gsm_state)))
    if judgement is LedgerStateJudgement.TOO_OLD:
        body = gsm.enter_pre_syncing
    else:
        body = gsm.enter_caught_up
    return registry.fork_linked_thread(GSM_THREAD, body)


def start_cardano_gsm(
    registry: Any,
    kernel: Any,
    gsm_args: GsmNodeKernelArgs,
    bcfg: Any,
    *,
    tracer: Callable[[TraceGsmEvent], None] = gsm_tracer,
    clock: Clock | None = None,
) -> Any:
    """The node's GSM over its kernel: :func:`node_gsm_view` for ``CardanoBlock``, then :func:`fork_gsm`.

    The view reads the kernel's ``varGsmState``, ``varOutboundConnectionsState``
    and chain-sync handles, the ChainDB's selection
    (:func:`chain_db_current_selection`), the hard fork chain order
    (:func:`~vibe.cardano.node.kernel_fetch.cardano_prefer_candidate` of the
    block config) and the hard fork ``getTipSlot``.

    Haskell: ``initNodeKernel`` (NK:277-334), at ``blk ~ CardanoBlock c``.
    """
    from .kernel_fetch import cardano_prefer_candidate

    view = node_gsm_view(
        gsm_args,
        var_gsm_state=kernel.var_gsm_state,
        var_outbound_connections_state=kernel.get_outbound_connections_state,
        handles=kernel.get_chain_sync_handles,
        get_current_selection=chain_db_current_selection(kernel.get_chain_db),
        prefer_candidate=cardano_prefer_candidate(bcfg),
        get_tip_slot=cardano_ledger_tip_slot,
        clock=clock,
    )
    return fork_gsm(registry, view, kernel.var_gsm_state, tracer=tracer, clock=clock)
