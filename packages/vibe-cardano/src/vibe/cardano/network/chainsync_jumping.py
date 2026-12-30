"""ChainSync jumping (CSJ): the dynamo/objector/jumper governor over the ChainSync handles.

Haskell: ``Ouroboros.Consensus.MiniProtocol.ChainSync.Client.Jumping``,
ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/Jumping.hs``
(J below). The state types are in :mod:`vibe.cardano.network.chainsync_client_state`
(``Client/State.hs``, ST).

CSJ lets a syncing node download the headers of one chain from one peer
(the *dynamo*) and only ask the other peers (the *jumpers*) every
``jumpSize`` slots whether they agree with it. A jumper that disagrees
bisects the disagreement with one-point ``MsgFindIntersect`` jumps; the
one with the oldest disagreement becomes the *objector* and runs ChainSync
normally, so that GDD can decide between it and the dynamo (J:12-226).
It is an engineering component of the Haskell node; the Ouroboros Genesis
paper has none. It runs only in Genesis mode (``CSJEnabled``, ``Node/Genesis.hs:136-143``)
and engages a peer only when the GSM is not ``CaughtUp`` at registration
(J:842-863).

===================================  ==========================================
Haskell (J)                          here
===================================  ==========================================
``Jumping`` hooks (239-264)          :class:`Jumping`
``noJumping`` (274-284)              :data:`NO_JUMPING`
``mkJumping`` (286-312)              :func:`mk_jumping`
``ContextWith`` (324-339)            :class:`Context`, :class:`PeerContext`
``makeContext`` (341-349)            :func:`make_context`
``stripContext`` (351-354)           :func:`strip_context`
``Instruction`` (356-366)            :data:`Instruction`
``JumpInstruction`` (378-383)        :class:`JumpTo`, :class:`JumpToGoodPoint`
``JumpResult`` (402-406)             :class:`AcceptedJump`, :class:`RejectedJump`
``nextInstruction`` (418-459)        :func:`next_instruction`
``onRollForward`` (461-511)          :func:`on_roll_forward`
``onRollBackward`` (513-540)         :func:`on_roll_backward`
``onAwaitReply`` (542-566)           :func:`on_await_reply`
``processJumpResult`` (568-735)      :func:`process_jump_result`
``updateJumpInfo`` (737-745)         :func:`update_jump_info`
``getDynamo`` (747-758)              :func:`get_dynamo`
``disengage`` & co (760-776)         :func:`disengage`, :func:`start_disengaging`
``newJumper`` (778-789)              :func:`new_jumper`
``registerClient`` (791-863)         :func:`register_client`
``engageClient`` (865-882)           :func:`engage_client`
``unregisterClient`` (884-900)       :func:`unregister_client`
``rotateDynamo`` (902-947)           :func:`rotate_dynamo`
``backfillDynamo`` (949-977)         :func:`backfill_dynamo`
``promoteToDynamo`` (979-1020)       :func:`promote_to_dynamo`
``findNonDisengaged`` (1022-1028)    :func:`find_non_disengaged`
``isDisengaged`` (1030-1032)         :func:`is_disengaged`
``findObjector`` (1034-1049)         :func:`find_objector`
``electNewObjector`` (1051-1075)     :func:`elect_new_objector`
``TraceEventDbf`` (1077-1080)        :class:`RotatedDynamo`
``TraceEventCsj`` (1082-1094)        :data:`TraceEventCsj`
``TraceCsjReason`` (1096-1099)       :class:`TraceCsjReason`
===================================  ==========================================

Representation:

* Every ``STM m`` function takes the running :class:`vibe.core.stm.Transaction`
  first; the caller runs it with :func:`vibe.core.stm.atomically`, so one
  Haskell transaction is one vibe transaction. :func:`mk_jumping` and
  :func:`rotate_dynamo` are the ``m`` actions that do so.
* ``newTVar`` inside a transaction is a fresh :class:`TVar` (a transaction
  that does not commit leaves it unreferenced).
* ``WithOrigin SlotNo`` is ``ORIGIN | int``; ``Origin`` sorts before every
  slot (the derived ``Ord``), see :func:`_wo_key`.
* ``error`` calls are :class:`CsjInvariantViolation`.
* Library only (M7.7.15a): nothing in the node calls it until M7.7.15b wires
  it into the ChainSync client (``docs/development/genesis-mode.md``).
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Generic, TypeVar

from vibe.cardano.network.block import Origin, PointOrOrigin, SlotNo, WithOrigin, point_slot
from vibe.cardano.network.chainsync_client_state import (
    DYNAMO_STARTED,
    ChainSyncClientHandle,
    ChainSyncClientHandleCollection,
    ChainSyncJumpingJumperState,
    ChainSyncJumpingState,
    ChainSyncState,
    Disengaged,
    DisengagedInitState,
    Dynamo,
    DynamoStarted,
    DynamoStarting,
    FoundIntersection,
    Happy,
    Jumper,
    JumperInitState,
    JumpInfo,
    LookingForIntersection,
    Objector,
    ObjectorInitState,
)
from vibe.cardano.node.gsm import GsmState
from vibe.core.stm import BLOCKING, RetryTransaction, Transaction, TVar, atomically

__all__ = [
    "NO_JUMPING",
    "RESTART",
    "RUN_NORMALLY",
    "AJumpInstruction",
    "AcceptedJump",
    "BecomingObjector",
    "BlockedOnJump",
    "Context",
    "CsjInvariantViolation",
    "InitializedAsDynamo",
    "Instruction",
    "JumpInstruction",
    "JumpResult",
    "JumpTo",
    "JumpToGoodPoint",
    "Jumping",
    "NoLongerDynamo",
    "NoLongerObjector",
    "PeerContext",
    "RejectedJump",
    "Restart",
    "RotatedDynamo",
    "RunNormally",
    "SentJumpInstruction",
    "TraceCsjReason",
    "TraceEventCsj",
    "backfill_dynamo",
    "disengage",
    "elect_new_objector",
    "engage_client",
    "find_non_disengaged",
    "find_objector",
    "get_dynamo",
    "is_disengaged",
    "make_context",
    "mk_jumping",
    "new_jumper",
    "next_instruction",
    "on_await_reply",
    "on_roll_backward",
    "on_roll_forward",
    "process_jump_result",
    "promote_to_dynamo",
    "register_client",
    "rotate_dynamo",
    "start_disengaging",
    "strip_context",
    "unregister_client",
    "update_jump_info",
]

P = TypeVar("P")


class CsjInvariantViolation(AssertionError):
    """A Haskell ``error`` call of J: a CSJ invariant does not hold."""


def _wo_key(slot: WithOrigin[SlotNo]) -> int:
    """The derived ``Ord (WithOrigin SlotNo)`` as an ``int``: ``Origin`` below every slot."""
    return -1 if isinstance(slot, Origin) else slot


def _succ_with_origin(slot: WithOrigin[SlotNo]) -> int:
    """``succWithOrigin``: ``Origin`` is 0, ``At s`` is ``s + 1`` (cardano-slotting)."""
    return 0 if isinstance(slot, Origin) else slot + 1


# ---------------------------------------------------------------------------
# Instructions, jump results and traces
# ---------------------------------------------------------------------------


class RunNormally:
    """``RunNormally``: run ChainSync normally. A singleton (J:358-359)."""

    __slots__ = ()
    _instance: RunNormally | None = None

    def __new__(cls) -> RunNormally:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "RunNormally"


class Restart:
    """``Restart``: restart the ChainSync protocol. A singleton (J:360-363).

    Needed when disengaging a peer for which no point is known that its
    server's intersection could be set to.
    """

    __slots__ = ()
    _instance: Restart | None = None

    def __new__(cls) -> Restart:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "Restart"


#: The ``RunNormally`` singleton.
RUN_NORMALLY = RunNormally()
#: The ``Restart`` singleton.
RESTART = Restart()


@dataclass(frozen=True, slots=True)
class JumpTo:
    """``JumpTo !(JumpInfo blk)``: a jumper's jump to the tip of the jump info's fragment (J:378-379)."""

    jump_info: JumpInfo


@dataclass(frozen=True, slots=True)
class JumpToGoodPoint:
    """``JumpToGoodPoint !(JumpInfo blk)`` (J:380-383).

    Sets the intersection of a starting objector's or dynamo's ChainSync
    server, so that it knows which headers to serve next.
    """

    jump_info: JumpInfo


#: Haskell ``data JumpInstruction blk`` (J:378-383).
type AJumpInstruction = JumpTo | JumpToGoodPoint


@dataclass(frozen=True, slots=True)
class JumpInstruction:
    """The ``Instruction`` constructor ``JumpInstruction !(JumpInstruction blk)`` (J:364-365).

    Attributes:
        jump: the :class:`JumpTo` or :class:`JumpToGoodPoint` to perform.
    """

    jump: AJumpInstruction


#: Haskell ``data Instruction blk`` (J:358-366).
type Instruction = RunNormally | Restart | JumpInstruction


@dataclass(frozen=True, slots=True)
class AcceptedJump:
    """``AcceptedJump !(JumpInstruction blk)``: the peer found the jump point (J:403-404)."""

    jump: AJumpInstruction


@dataclass(frozen=True, slots=True)
class RejectedJump:
    """``RejectedJump !(JumpInstruction blk)``: the peer does not have the jump point (J:405)."""

    jump: AJumpInstruction


#: Haskell ``data JumpResult blk`` (J:402-406).
type JumpResult = AcceptedJump | RejectedJump


class TraceCsjReason(enum.Enum):
    """``data TraceCsjReason = BecauseCsjDisengage | BecauseCsjDisconnect`` (J:1096-1099)."""

    BECAUSE_CSJ_DISENGAGE = "BecauseCsjDisengage"
    BECAUSE_CSJ_DISCONNECT = "BecauseCsjDisconnect"


@dataclass(frozen=True, slots=True)
class BecomingObjector:
    """``BecomingObjector (Maybe peer)``: the previous objector, if any (J:1084-1085)."""

    previous: Any


@dataclass(frozen=True, slots=True)
class BlockedOnJump:
    """``BlockedOnJump``: a jumper waits for its next jump (J:1086)."""


@dataclass(frozen=True, slots=True)
class InitializedAsDynamo:
    """``InitializedAsDynamo``: the peer registered as the dynamo (J:1087)."""


@dataclass(frozen=True, slots=True)
class NoLongerDynamo:
    """``NoLongerDynamo (Maybe peer) TraceCsjReason``: the new dynamo, if known (J:1088-1089)."""

    new_dynamo: Any
    reason: TraceCsjReason


@dataclass(frozen=True, slots=True)
class NoLongerObjector:
    """``NoLongerObjector (Maybe peer) TraceCsjReason``: the new objector, if known (J:1090-1091)."""

    new_objector: Any
    reason: TraceCsjReason


@dataclass(frozen=True, slots=True)
class SentJumpInstruction:
    """``SentJumpInstruction (Point blk)``: the jump target (J:1092-1093)."""

    point: PointOrOrigin


#: Haskell ``data TraceEventCsj peer blk`` (J:1082-1094).
type TraceEventCsj = (
    BecomingObjector
    | BlockedOnJump
    | InitializedAsDynamo
    | NoLongerDynamo
    | NoLongerObjector
    | SentJumpInstruction
)


@dataclass(frozen=True, slots=True)
class RotatedDynamo:
    """``RotatedDynamo peer peer``: old and new dynamo (``TraceEventDbf``, J:1077-1080)."""

    old: Any
    new: Any


# ---------------------------------------------------------------------------
# Contexts
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Context(Generic[P]):
    """``type Context = ContextWith () ()``: the peer-independent CSJ context (J:324-333).

    Invariants (J:316-323): if ``handles_col`` is not empty it holds exactly
    one dynamo; at most one objector; if a ``FoundIntersection`` jumper
    exists, an objector exists whose intersection with the dynamo is at
    least as old as the oldest of theirs.

    Attributes:
        handles_col: ``handlesCol``.
        jump_size: ``jumpSize``: slots between jumps.
        tracer: ``tracer :: Tracer m (TraceEventCsj peer blk)``.
    """

    handles_col: ChainSyncClientHandleCollection[P]
    jump_size: SlotNo
    tracer: Callable[[TraceEventCsj], None]


@dataclass(frozen=True, slots=True)
class PeerContext(Generic[P]):
    """``type PeerContext m peer blk = ContextWith peer (ChainSyncClientHandle m blk) m peer blk``.

    Invariant: ``peer`` is bound to ``handle`` in ``handles_col`` (J:335-339).
    """

    peer: P
    handle: ChainSyncClientHandle
    handles_col: ChainSyncClientHandleCollection[P]
    jump_size: SlotNo
    tracer: Callable[[TraceEventCsj], None]


def make_context(
    _tx: Transaction,
    handles_col: ChainSyncClientHandleCollection[P],
    jump_size: SlotNo,
    tracer: Callable[[TraceEventCsj], None],
) -> Context[P]:
    """``makeContext h jumpSize tracer = pure $ Context () () h jumpSize tracer`` (J:341-349)."""
    return Context(handles_col=handles_col, jump_size=jump_size, tracer=tracer)


def strip_context(context: PeerContext[P]) -> Context[P]:
    """``stripContext``: drop the peer-specific fields (J:351-354)."""
    return Context(
        handles_col=context.handles_col, jump_size=context.jump_size, tracer=context.tracer
    )


# ---------------------------------------------------------------------------
# The governor's STM functions
# ---------------------------------------------------------------------------


def next_instruction(
    tx: Transaction, context: PeerContext[P], *, block: bool
) -> Instruction | None:
    """The peer's next instruction: run normally, jump, or restart.

    Haskell's ``retry_`` argument is the action a jumper with no pending
    jump runs: ``pure ()`` (``Strict.Left ()``, here ``None`` with
    ``block=False``) or ``retry`` (``block=True``: raise
    :class:`~vibe.core.stm.RetryTransaction`, so the transaction waits until
    the jump variable changes).

    Haskell: ``nextInstruction`` (J:418-459).
    """
    jumping = tx.read(context.handle.csch_jumping)
    match jumping:
        case Disengaged(init_state=DisengagedInitState.DISENGAGED_DONE):
            return RUN_NORMALLY
        case Disengaged(init_state=DisengagedInitState.DISENGAGING):
            tx.write(context.handle.csch_jumping, Disengaged(DisengagedInitState.DISENGAGED_DONE))
            return RESTART
        case Dynamo(init_state=DynamoStarting(jump_info=good), last_jump_slot=last):
            tx.write(context.handle.csch_jumping, Dynamo(DYNAMO_STARTED, last))
            return JumpInstruction(JumpToGoodPoint(good))
        case Dynamo(init_state=DynamoStarted()):
            return RUN_NORMALLY
        case Objector(init_state=ObjectorInitState.STARTING, good_jump=good, bad_point=bad):
            tx.write(context.handle.csch_jumping, Objector(ObjectorInitState.STARTED, good, bad))
            return JumpInstruction(JumpToGoodPoint(good))
        case Objector(init_state=ObjectorInitState.STARTED):
            return RUN_NORMALLY
        case Jumper(next_jump_var=var, jumper_state=jumper_state):
            jump_info = tx.read(var)
            if jump_info is None:
                if block:
                    raise RetryTransaction
                return None
            tx.write(var, None)
            if isinstance(jumper_state, Happy) and (
                jumper_state.init_state is JumperInitState.FRESH_JUMPER
            ):
                tx.write(
                    context.handle.csch_jumping,
                    Jumper(var, Happy(JumperInitState.STARTED_JUMPER, jumper_state.last_accepted)),
                )
            return JumpInstruction(JumpTo(jump_info))
    raise CsjInvariantViolation(f"nextInstruction: not a ChainSyncJumpingState: {jumping!r}")


def on_roll_forward(
    tx: Transaction, context: PeerContext[P], point: PointOrOrigin
) -> TraceEventCsj | None:
    """Called on ``MsgRollForward``, before the header is validated.

    An objector whose rejected jump's point arrives agrees with the dynamo
    after all: it is disengaged and a new objector is elected. A dynamo
    whose header is more than ``jumpSize`` slots past the last jump
    (``succWithOrigin slot > jumpSize + succWithOrigin lastJumpSlot``) makes
    every ``Happy`` jumper jump to its jump info, which does not include
    this header yet.

    Haskell: ``onRollForward`` (J:461-511).

    Raises:
        CsjInvariantViolation: a dynamo with no jump info (J:495).
    """
    jumping = tx.read(context.handle.csch_jumping)
    match jumping:
        case Objector(bad_point=bad_point):
            if bad_point == point:
                disengage(tx, context.handle)
                return elect_new_objector(tx, strip_context(context))(
                    TraceCsjReason.BECAUSE_CSJ_DISENGAGE
                )
            return None
        case Disengaged() | Jumper():
            return None
        case Dynamo(last_jump_slot=last_jump_slot):
            jump_boundary_plus1 = context.jump_size + _succ_with_origin(last_jump_slot)
            if _succ_with_origin(point_slot(point)) > jump_boundary_plus1:
                m_jump_info = tx.read(context.handle.csch_jump_info)
                if m_jump_info is None:
                    raise CsjInvariantViolation("onRollForward: Dynamo without jump info")
                tx.write(
                    context.handle.csch_jumping,
                    Dynamo(DYNAMO_STARTED, m_jump_info.their_fragment.head_slot()),
                )
                for _peer, h in context.handles_col.cschc_seq(tx):
                    st = tx.read(h.csch_jumping)
                    if isinstance(st, Jumper) and isinstance(st.jumper_state, Happy):
                        tx.write(st.next_jump_var, m_jump_info)
                return SentJumpInstruction(m_jump_info.their_fragment.head_point())
            return None
    raise CsjInvariantViolation(f"onRollForward: not a ChainSyncJumpingState: {jumping!r}")


def on_roll_backward(
    tx: Transaction, context: PeerContext[P], slot: WithOrigin[SlotNo]
) -> TraceEventCsj | None:
    """Called on ``MsgRollBackward``, after the rollback is applied.

    An objector rolling back before its disagreement point, or a dynamo
    rolling back before its last jump, is disengaged; a new objector or
    dynamo is elected. A rollback within those bounds changes nothing.

    Haskell: ``onRollBackward`` (J:513-540).
    """
    jumping = tx.read(context.handle.csch_jumping)
    match jumping:
        case Objector(bad_point=bad_point):
            if _wo_key(slot) < _wo_key(point_slot(bad_point)):
                disengage(tx, context.handle)
                return elect_new_objector(tx, strip_context(context))(
                    TraceCsjReason.BECAUSE_CSJ_DISENGAGE
                )
            return None
        case Disengaged() | Jumper():
            return None
        case Dynamo(last_jump_slot=last_jump_slot):
            if _wo_key(slot) < _wo_key(last_jump_slot):
                disengage(tx, context.handle)
                mk_trace, _ = backfill_dynamo(tx, strip_context(context))
                return mk_trace(TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
            return None
    raise CsjInvariantViolation(f"onRollBackward: not a ChainSyncJumpingState: {jumping!r}")


def on_await_reply(tx: Transaction, context: PeerContext[P]) -> TraceEventCsj | None:
    """Called on ``MsgAwaitReply``: the peer has no more headers.

    A dynamo is disengaged and replaced; an objector is disengaged and a new
    one elected; a jumper (a former objector after a new dynamo was elected)
    is disengaged.

    Haskell: ``onAwaitReply`` (J:542-566).
    """
    jumping = tx.read(context.handle.csch_jumping)
    match jumping:
        case Dynamo():
            disengage(tx, context.handle)
            mk_trace, _ = backfill_dynamo(tx, strip_context(context))
            return mk_trace(TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
        case Objector():
            disengage(tx, context.handle)
            return elect_new_objector(tx, strip_context(context))(
                TraceCsjReason.BECAUSE_CSJ_DISENGAGE
            )
        case Jumper():
            disengage(tx, context.handle)
            return None
        case Disengaged():
            return None
    raise CsjInvariantViolation(f"onAwaitReply: not a ChainSyncJumpingState: {jumping!r}")


def _update_chain_sync_state(
    tx: Transaction, handle: ChainSyncClientHandle, jump: JumpInfo
) -> None:
    """Candidate := the jump's fragment, latest slot := its head slot, jump info := the jump.

    Haskell: ``updateChainSyncState`` in ``processJumpResult`` (J:665-670).
    """
    fragment = jump.their_fragment
    cs_state: ChainSyncState[Any] = tx.read(handle.csch_state)
    tx.write(
        handle.csch_state,
        replace(cs_state, cs_candidate=fragment, cs_latest_slot=fragment.head_slot()),
    )
    tx.write(handle.csch_jump_info, jump)


def _mk_good_jump_info(m_good: JumpInfo | None, bad: JumpInfo) -> JumpInfo:
    """The last accepted jump, or the rejected one truncated to its anchor (``AF.takeOldest 0``).

    Haskell: ``mkGoodJumpInfo`` in ``processJumpResult`` (J:672-678).
    """
    if m_good is not None:
        return m_good
    return replace(bad, their_fragment=bad.their_fragment.take_oldest(0))


def process_jump_result(
    tx: Transaction, context: PeerContext[P], jump_result: JumpResult
) -> TraceEventCsj | None:
    """Act on the result of a jump.

    The dynamo and the objector take an accepted ``JumpToGoodPoint`` as
    their candidate; a rejected one disengages them with a restart. A
    jumper takes an accepted ``JumpTo`` as its candidate; a rejection
    starts or continues the bisection (:func:`_look_for_intersection`). A
    ``Happy FreshJumper`` was reset while the jump was in flight: an
    accepted ``JumpTo`` still sets its candidate and jump info (J:618-619)
    but not its jumper state, and a rejected one changes nothing (J:632-633,
    :653-654).

    Haskell: ``processJumpResult`` (J:568-735).

    Raises:
        CsjInvariantViolation: a ``FoundIntersection`` jumper got a jump result (J:638, :656-657).
    """
    handle = context.handle
    jumping = tx.read(handle.csch_jumping)
    match jumping:
        case Dynamo():
            match jump_result:
                case AcceptedJump(jump=JumpToGoodPoint(jump_info=ji)):
                    _update_chain_sync_state(tx, handle, ji)
                    return None
                case RejectedJump(jump=JumpToGoodPoint()):
                    start_disengaging(tx, handle)
                    mk_trace, _ = backfill_dynamo(tx, strip_context(context))
                    return mk_trace(TraceCsjReason.BECAUSE_CSJ_DISENGAGE)
            return None  # AcceptedJump JumpTo{} / RejectedJump JumpTo{}
        case Disengaged():
            return None
        case Objector():
            match jump_result:
                case AcceptedJump(jump=JumpToGoodPoint(jump_info=ji)):
                    _update_chain_sync_state(tx, handle, ji)
                    return None
                case RejectedJump(jump=JumpToGoodPoint()):
                    # A sign of a rollback to earlier than the last jump.
                    start_disengaging(tx, handle)
                    return elect_new_objector(tx, strip_context(context))(
                        TraceCsjReason.BECAUSE_CSJ_DISENGAGE
                    )
            return None
        case Jumper(next_jump_var=var, jumper_state=jumper_state):
            match jump_result:
                case AcceptedJump(jump=JumpTo(jump_info=good)):
                    _update_chain_sync_state(tx, handle, good)
                    tx.write(handle.csch_jump_info, good)
                    match jumper_state:
                        case LookingForIntersection(bad=bad):
                            return _look_for_intersection(tx, context, var, good, bad)
                        case Happy(init_state=JumperInitState.STARTED_JUMPER):
                            tx.write(
                                handle.csch_jumping,
                                Jumper(var, Happy(JumperInitState.STARTED_JUMPER, good)),
                            )
                            return None
                        case Happy(init_state=JumperInitState.FRESH_JUMPER):
                            return None
                        case FoundIntersection():
                            raise CsjInvariantViolation(
                                "processJumpResult: Jumpers in state FoundIntersection "
                                "shouldn't be further jumping."
                            )
                case RejectedJump(jump=JumpTo(jump_info=bad)):
                    match jumper_state:
                        case LookingForIntersection(good=good):
                            return _look_for_intersection(tx, context, var, good, bad)
                        case Happy(
                            init_state=JumperInitState.STARTED_JUMPER, last_accepted=m_good
                        ):
                            return _look_for_intersection(
                                tx, context, var, _mk_good_jump_info(m_good, bad), bad
                            )
                        case Happy(init_state=JumperInitState.FRESH_JUMPER):
                            return None
                        case FoundIntersection():
                            raise CsjInvariantViolation(
                                "processJumpResult (rejected): Jumpers in state "
                                "FoundIntersection shouldn't be further jumping."
                            )
            return None  # AcceptedJump/RejectedJump JumpToGoodPoint{}
    raise CsjInvariantViolation(f"processJumpResult: not a ChainSyncJumpingState: {jumping!r}")


def _look_for_intersection(
    tx: Transaction, context: PeerContext[P], var: TVar, good: JumpInfo, bad: JumpInfo
) -> TraceEventCsj | None:
    """Bisect between a good jump and a bad one, or settle the intersection.

    The search fragment is ``bad``'s fragment after ``good``'s head point
    (all of it when that point is not on it). With at most one header
    left, the intersection is ``good``'s head: clear the next jump and
    (maybe) elect this jumper objector. Otherwise the next jump is ``bad``
    with its fragment's newest ``len div 2`` headers dropped (one
    ``MsgFindIntersect`` per step).

    PRECONDITION: ``good``'s head is in ``bad``'s fragment or an ancestor of it.

    Haskell: ``lookForIntersection`` in ``processJumpResult`` (J:680-710).
    """
    bad_fragment = bad.their_fragment
    split = bad_fragment.split_after_point(good.their_fragment.head_point())
    search_fragment = bad_fragment if split is None else split[1]
    length = search_fragment.length()
    if length <= 1:
        tx.write(var, None)
        return _maybe_elect_new_objector(tx, context, var, good, bad_fragment.head_point())
    their_fragment = bad_fragment.drop_newest(length // 2)
    tx.write(var, replace(bad, their_fragment=their_fragment))
    tx.write(context.handle.csch_jumping, Jumper(var, LookingForIntersection(good, bad)))
    return None


def _maybe_elect_new_objector(
    tx: Transaction, context: PeerContext[P], var: TVar, good: JumpInfo, bad_point: PointOrOrigin
) -> TraceEventCsj | None:
    """Make this jumper the objector unless the objector's disagreement is at most as late.

    With no objector, this jumper becomes ``Objector Starting``. With one
    whose bad point's slot is ``<=`` this one's, this jumper becomes
    ``FoundIntersection Starting``. Otherwise the old objector becomes a
    fresh ``FoundIntersection`` jumper (keeping its init state) and this
    jumper the objector. Ties keep the existing objector.

    Haskell: ``maybeElectNewObjector`` in ``processJumpResult`` (J:712-735).
    """
    found = find_objector(tx, strip_context(context))
    if found is None:
        tx.write(
            context.handle.csch_jumping, Objector(ObjectorInitState.STARTING, good, bad_point)
        )
        return BecomingObjector(None)
    o_peer_id, o_init_state, o_good_jump, o_bad_point, o_handle = found
    if _wo_key(point_slot(o_bad_point)) <= _wo_key(point_slot(bad_point)):
        tx.write(
            context.handle.csch_jumping,
            Jumper(var, FoundIntersection(ObjectorInitState.STARTING, good, bad_point)),
        )
        return None
    tx.write(
        o_handle.csch_jumping,
        new_jumper(tx, None, FoundIntersection(o_init_state, o_good_jump, o_bad_point)),
    )
    tx.write(context.handle.csch_jumping, Objector(ObjectorInitState.STARTING, good, bad_point))
    return BecomingObjector(o_peer_id)


def update_jump_info(tx: Transaction, context: PeerContext[P], jump_info: JumpInfo) -> None:
    """Record the peer's latest jump info, unless it is disengaged.

    The client calls it in the same transaction as it sets its candidate
    (after an intersection is found, after each validated header and after
    each rollback; Client.hs:1153-1156, :1520-1522, :1617-1620).

    Haskell: ``updateJumpInfo`` (J:737-745).
    """
    if isinstance(tx.read(context.handle.csch_jumping), Disengaged):
        return
    tx.write(context.handle.csch_jump_info, jump_info)


def get_dynamo(
    tx: Transaction, handles_col: ChainSyncClientHandleCollection[P]
) -> tuple[P, ChainSyncClientHandle] | None:
    """The first dynamo in the handle sequence, if any.

    Haskell: ``getDynamo`` (J:747-758).
    """
    for peer, handle in handles_col.cschc_seq(tx):
        if isinstance(tx.read(handle.csch_jumping), Dynamo):
            return peer, handle
    return None


def _disengage_with(
    tx: Transaction, init_state: DisengagedInitState, handle: ChainSyncClientHandle
) -> None:
    """Haskell: ``disengageWith`` (J:769-776): the state, and no jump info."""
    tx.write(handle.csch_jumping, Disengaged(init_state))
    tx.write(handle.csch_jump_info, None)


def disengage(tx: Transaction, handle: ChainSyncClientHandle) -> None:
    """Stop asking the peer to jump or to be dynamo or objector (J:760-763)."""
    _disengage_with(tx, DisengagedInitState.DISENGAGED_DONE, handle)


def start_disengaging(tx: Transaction, handle: ChainSyncClientHandle) -> None:
    """Like :func:`disengage`, and restart ChainSync (J:765-767)."""
    _disengage_with(tx, DisengagedInitState.DISENGAGING, handle)


def new_jumper(
    _tx: Transaction, jump_info: JumpInfo | None, jumper_state: ChainSyncJumpingJumperState
) -> Jumper:
    """A ``Jumper`` with a fresh next-jump variable holding ``jump_info``.

    Haskell: ``newJumper`` (J:778-789).
    """
    return Jumper(TVar(jump_info), jumper_state)


def register_client(
    tx: Transaction,
    gsm_state: GsmState,
    context: Context[P],
    peer: P,
    cs_state: TVar,
    mk_handle: Callable[[TVar], ChainSyncClientHandle],
) -> tuple[PeerContext[P], TraceEventCsj | None]:
    """Register a new ChainSync client: dynamo if there is none, else a jumper.

    ``gsm_state`` is the GSM state when the node connected to the peer, the
    only way the GSM influences CSJ: in ``CaughtUp`` the peer starts (and
    stays) ``Disengaged DisengagedDone``. The handle is appended to the
    sequence (Note [Updating the CSJ State when the GSM State Changes],
    J:795-841).

    Haskell: ``registerClient`` (J:842-863).
    """
    if gsm_state is GsmState.CAUGHT_UP:
        csj_state: ChainSyncJumpingState = Disengaged(DisengagedInitState.DISENGAGED_DONE)
        ev: TraceEventCsj | None = None
    else:  # PreSyncing, Syncing
        csj_state, ev = engage_client(tx, context, cs_state)
    csch_jumping = TVar(csj_state)
    handle = mk_handle(csch_jumping)
    context.handles_col.cschc_add_handle(tx, peer, handle)
    peer_context = PeerContext(
        peer=peer,
        handle=handle,
        handles_col=context.handles_col,
        jump_size=context.jump_size,
        tracer=context.tracer,
    )
    return peer_context, ev


def engage_client(
    tx: Transaction, context: Context[P], cs_state: TVar
) -> tuple[ChainSyncJumpingState, TraceEventCsj | None]:
    """The first engaged peer is the dynamo; later ones jump to the dynamo's jump info.

    The new dynamo's last jump slot is its candidate's anchor slot
    (``Origin`` for a fresh client). A new jumper's next jump is the
    dynamo's current jump info, so it jumps at its first instruction.

    Haskell: ``engageClient`` (J:865-882), not exported.
    """
    dynamo = get_dynamo(tx, context.handles_col)
    if dynamo is None:
        fragment = tx.read(cs_state).cs_candidate
        return Dynamo(DYNAMO_STARTED, point_slot(fragment.anchor_point())), InitializedAsDynamo()
    _, handle = dynamo
    m_jump_info = tx.read(handle.csch_jump_info)
    return new_jumper(tx, m_jump_info, Happy(JumperInitState.FRESH_JUMPER, None)), None


def unregister_client(tx: Transaction, context: PeerContext[P]) -> TraceEventCsj | None:
    """Remove the peer's handle; replace it if it was the dynamo or the objector.

    Haskell: ``unregisterClient`` (J:884-900).
    """
    context.handles_col.cschc_remove_handle(tx, context.peer)
    stripped = strip_context(context)
    jumping = tx.read(context.handle.csch_jumping)
    match jumping:
        case Disengaged() | Jumper():
            return None
        case Objector():
            return elect_new_objector(tx, stripped)(TraceCsjReason.BECAUSE_CSJ_DISCONNECT)
        case Dynamo():
            mk_trace, _ = backfill_dynamo(tx, stripped)
            return mk_trace(TraceCsjReason.BECAUSE_CSJ_DISCONNECT)
    raise CsjInvariantViolation(f"unregisterClient: not a ChainSyncJumpingState: {jumping!r}")


def _rotate_dynamo_stm(
    tx: Transaction, handles_col: ChainSyncClientHandleCollection[P], peer: P
) -> RotatedDynamo | None:
    """The transaction of :func:`rotate_dynamo` (J:918-946)."""
    old_dyn_handle = handles_col.cschc_map(tx).get(peer)
    if old_dyn_handle is None:
        # Do not re-elect a dynamo if the peer has been disconnected.
        return None
    if not isinstance(tx.read(old_dyn_handle.csch_jumping), Dynamo):
        # Do not re-elect a dynamo if the peer is not the dynamo.
        return None
    handles_col.cschc_rotate_handle(tx, peer)
    peer_states = handles_col.cschc_seq(tx)
    m_engaged = find_non_disengaged(tx, peer_states)
    if m_engaged is None:
        raise CsjInvariantViolation("rotateDynamo: no engaged peer found")
    new_dynamo_id, new_dyn_handle = m_engaged
    if new_dynamo_id == peer:
        # The old dynamo is the only engaged peer left.
        return None
    tx.write(
        old_dyn_handle.csch_jumping,
        new_jumper(tx, None, Happy(JumperInitState.FRESH_JUMPER, None)),
    )
    promote_to_dynamo(tx, peer_states, new_dynamo_id, new_dyn_handle)
    return RotatedDynamo(peer, new_dynamo_id)


def rotate_dynamo(
    tracer: Callable[[RotatedDynamo], None],
    handles_col: ChainSyncClientHandleCollection[P],
    peer: P,
) -> None:
    """Replace the dynamo ``peer`` by the next engaged peer, moving ``peer`` to the end.

    BlockFetch's Genesis decision calls it when ``peer``, the current fetch
    peer, starved ChainSel past the grace period
    (``demoteChainSyncJumpingDynamo``, ouroboros-consensus
    ``.../MiniProtocol/BlockFetch/ClientInterface.hs:302-303``). It does
    nothing if ``peer`` is gone, is not the dynamo, or is the only engaged
    peer. One transaction, then the trace.

    Haskell: ``rotateDynamo`` (J:902-947).
    """
    event = atomically(lambda tx: _rotate_dynamo_stm(tx, handles_col, peer))
    if event is not None:
        tracer(event)


def backfill_dynamo(
    tx: Transaction, context: Context[P]
) -> tuple[Callable[[TraceCsjReason], TraceEventCsj], tuple[P, ChainSyncClientHandle] | None]:
    """Elect a new dynamo: a ``Started`` objector if there is one, else the first engaged peer.

    Returns the trace builder (``NoLongerDynamo (Just new)`` or
    ``NoLongerDynamo Nothing``) and the new dynamo, if any.

    Haskell: ``backfillDynamo`` (J:949-977).
    """
    peer_states = context.handles_col.cschc_seq(tx)
    found = find_objector(tx, context)
    if found is not None and found[1] is ObjectorInitState.STARTED:
        m_dynamo: tuple[P, ChainSyncClientHandle] | None = (found[0], found[4])
    else:
        m_dynamo = find_non_disengaged(tx, peer_states)
    if m_dynamo is None:
        return (lambda reason: NoLongerDynamo(None, reason)), None
    dyn_id, dynamo = m_dynamo
    promote_to_dynamo(tx, peer_states, dyn_id, dynamo)
    return (lambda reason: NoLongerDynamo(dyn_id, reason)), (dyn_id, dynamo)


def promote_to_dynamo(
    tx: Transaction,
    peer_states: Sequence[tuple[P, ChainSyncClientHandle]],
    dyn_id: P,
    dynamo: ChainSyncClientHandle,
) -> None:
    """Make ``dyn_id`` the dynamo and every other engaged peer a fresh jumper.

    A ``Started`` objector becomes ``Dynamo DynamoStarted`` at its good
    jump's head slot, undisturbed. Any other peer (a jumper or a
    ``Starting`` objector) becomes ``DynamoStarting`` its jump info
    (``DynamoStarted`` when it has none) at its candidate's head slot. Every
    other non-disengaged peer of ``peer_states`` becomes a ``Happy
    FreshJumper`` whose next jump is the new dynamo's jump info.

    Haskell: ``promoteToDynamo`` (J:979-1020).
    """
    m_jump_info = tx.read(dynamo.csch_jump_info)
    match tx.read(dynamo.csch_jumping):
        case Objector(init_state=ObjectorInitState.STARTED, good_jump=o_good_ji):
            jumping2: ChainSyncJumpingState = Dynamo(
                DYNAMO_STARTED, o_good_ji.their_fragment.head_slot()
            )
        case _:
            fragment = tx.read(dynamo.csch_state).cs_candidate
            init_state = DYNAMO_STARTED if m_jump_info is None else DynamoStarting(m_jump_info)
            jumping2 = Dynamo(init_state, fragment.head_slot())
    tx.write(dynamo.csch_jumping, jumping2)
    for peer, st in peer_states:
        if peer != dyn_id and not is_disengaged(tx.read(st.csch_jumping)):
            tx.write(
                st.csch_jumping,
                new_jumper(tx, m_jump_info, Happy(JumperInitState.FRESH_JUMPER, None)),
            )


def find_non_disengaged(
    tx: Transaction, peer_states: Sequence[tuple[P, ChainSyncClientHandle]]
) -> tuple[P, ChainSyncClientHandle] | None:
    """The first peer of the sequence that is not disengaged (J:1022-1028)."""
    for peer, st in peer_states:
        if not is_disengaged(tx.read(st.csch_jumping)):
            return peer, st
    return None


def is_disengaged(jumping: ChainSyncJumpingState) -> bool:
    """``isDisengaged`` (J:1030-1032)."""
    return isinstance(jumping, Disengaged)


def find_objector(
    tx: Transaction, context: Context[P]
) -> tuple[P, ObjectorInitState, JumpInfo, PointOrOrigin, ChainSyncClientHandle] | None:
    """The first objector of the handle sequence, if any (J:1034-1049)."""
    for peer, handle in context.handles_col.cschc_seq(tx):
        st = tx.read(handle.csch_jumping)
        if isinstance(st, Objector):
            return peer, st.init_state, st.good_jump, st.bad_point, handle
    return None


def elect_new_objector(
    tx: Transaction, context: Context[P]
) -> Callable[[TraceCsjReason], TraceEventCsj]:
    """Promote the ``FoundIntersection`` jumper with the oldest disagreement to objector.

    ``sortOn (pointSlot . badPoint)`` is stable, so among equal slots the
    first in the handle sequence wins. Returns the trace builder
    (``NoLongerObjector (Just new)``, or ``Nothing`` when no jumper
    dissents).

    Haskell: ``electNewObjector`` (J:1051-1075).
    """
    dissenting: list[tuple[P, FoundIntersection, ChainSyncClientHandle]] = []
    for peer, handle in context.handles_col.cschc_seq(tx):
        st = tx.read(handle.csch_jumping)
        if isinstance(st, Jumper) and isinstance(st.jumper_state, FoundIntersection):
            dissenting.append((peer, st.jumper_state, handle))
    dissenting.sort(key=lambda d: _wo_key(point_slot(d[1].bad_point)))  # stable, as sortOn
    if not dissenting:
        return lambda reason: NoLongerObjector(None, reason)
    peer, fi, handle = dissenting[0]
    tx.write(handle.csch_jumping, Objector(fi.objector_init_state, fi.good, fi.bad_point))
    return lambda reason: NoLongerObjector(peer, reason)


# ---------------------------------------------------------------------------
# The hooks a ChainSync client calls
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Jumping:
    """The CSJ hooks a ChainSync client calls.

    Haskell: ``data Jumping m blk`` (J:238-264).

    Attributes:
        jg_next_instruction: ``jgNextInstruction :: m (Instruction blk)``;
            blocks a jumper until a jump is requested.
        jg_on_await_reply: ``jgOnAwaitReply :: m ()``.
        jg_on_roll_forward: ``jgOnRollForward :: Point (Header blk) -> m ()``,
            before the header is validated.
        jg_on_roll_backward: ``jgOnRollBackward :: WithOrigin SlotNo -> m ()``.
        jg_process_jump_result: ``jgProcessJumpResult :: JumpResult blk -> m ()``.
        jg_update_jump_info: ``jgUpdateJumpInfo :: JumpInfo blk -> STM m ()``,
            here ``(tx, jump_info)``.
    """

    jg_next_instruction: Callable[[], Instruction]
    jg_on_await_reply: Callable[[], None]
    jg_on_roll_forward: Callable[[PointOrOrigin], None]
    jg_on_roll_backward: Callable[[WithOrigin[SlotNo]], None]
    jg_process_jump_result: Callable[[JumpResult], None]
    jg_update_jump_info: Callable[[Transaction, JumpInfo], None]


#: ``noJumping`` (J:274-284): the hooks of a CSJ-disabled client.
NO_JUMPING = Jumping(
    jg_next_instruction=lambda: RUN_NORMALLY,
    jg_on_await_reply=lambda: None,
    jg_on_roll_forward=lambda _point: None,
    jg_on_roll_backward=lambda _slot: None,
    jg_process_jump_result=lambda _result: None,
    jg_update_jump_info=lambda _tx, _jump_info: None,
)


def mk_jumping(peer_context: PeerContext[Any]) -> Jumping:
    """The CSJ hooks of one peer's client.

    ``jgNextInstruction`` first runs :func:`next_instruction` without
    blocking; if the peer is a jumper with no pending jump it traces
    ``BlockedOnJump`` and runs it again blocking (:data:`~vibe.core.stm.BLOCKING`,
    Haskell's unbounded ``retry``). Each other hook is one transaction
    whose event, if any, is traced after the commit.

    Haskell: ``mkJumping`` (J:286-312).
    """

    def f(stm: Callable[[Transaction], TraceEventCsj | None]) -> None:
        ev = atomically(stm)
        if ev is not None:
            peer_context.tracer(ev)

    def jg_next_instruction() -> Instruction:
        instr = atomically(lambda tx: next_instruction(tx, peer_context, block=False))
        if instr is not None:
            return instr
        peer_context.tracer(BlockedOnJump())
        blocked = atomically(
            lambda tx: next_instruction(tx, peer_context, block=True), max_retries=BLOCKING
        )
        if blocked is None:  # pragma: no cover - block=True never returns Left
            raise CsjInvariantViolation("nextInstruction: blocking call returned Left")
        return blocked

    return Jumping(
        jg_next_instruction=jg_next_instruction,
        jg_on_await_reply=lambda: f(lambda tx: on_await_reply(tx, peer_context)),
        jg_on_roll_forward=lambda point: f(lambda tx: on_roll_forward(tx, peer_context, point)),
        jg_on_roll_backward=lambda slot: f(lambda tx: on_roll_backward(tx, peer_context, slot)),
        jg_process_jump_result=lambda result: f(
            lambda tx: process_jump_result(tx, peer_context, result)
        ),
        jg_update_jump_info=lambda tx, jump_info: update_jump_info(tx, peer_context, jump_info),
    )
