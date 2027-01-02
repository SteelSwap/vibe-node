"""The ChainSync client's shared state: what GDD, block-fetch and CSJ read per peer.

Haskell: ``Ouroboros.Consensus.MiniProtocol.ChainSync.Client.State``,
ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/State.hs``
(ST below).

Each ``StrictTVar`` is a :class:`vibe.core.stm.TVar`; the ``STM m`` actions of
:class:`ChainSyncClientHandleCollection` take the running
:class:`vibe.core.stm.Transaction`.

ChainSync jumping (CSJ) state. A CSJ-disabled node (Praos mode, and every
node until M7.7.15b wires CSJ into the client) keeps every handle at
``Disengaged DisengagedDone`` with jump info ``Nothing``
(``withCSJCallbacks ... CSJDisabled``, Client.hs:418-435). With CSJ enabled
(Genesis mode, ``mkGenesisConfig``, ouroboros-consensus
``ouroboros-consensus-diffusion/.../Node/Genesis.hs:136-143``) a handle is in
one of the four :data:`ChainSyncJumpingState` constructors (ST:176-313),
driven by :mod:`vibe.cardano.network.chainsync_jumping` (M7.7.15a, see
``docs/development/genesis-mode.md``).
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import PointOrOrigin, SlotNo, WithOrigin
from vibe.core.stm import Transaction, TVar

if TYPE_CHECKING:
    from vibe.cardano.node.gsm import GsmState

__all__ = [
    "DYNAMO_STARTED",
    "ChainSyncClientHandle",
    "ChainSyncClientHandleCollection",
    "ChainSyncJumpingJumperState",
    "ChainSyncJumpingState",
    "ChainSyncState",
    "Disengaged",
    "DisengagedInitState",
    "Dynamo",
    "DynamoInitState",
    "DynamoStarted",
    "DynamoStarting",
    "FoundIntersection",
    "Happy",
    "JumpInfo",
    "Jumper",
    "JumperInitState",
    "LookingForIntersection",
    "Objector",
    "ObjectorInitState",
    "initial_chain_sync_state",
    "new_chain_sync_client_handle_collection",
    "view_chain_sync_state",
]

A = TypeVar("A")
H = TypeVar("H")
P = TypeVar("P")


@dataclass(frozen=True, slots=True)
class ChainSyncState(Generic[H]):
    """A ChainSync client's state that other components read (GDD, CSJ, block-fetch).

    Haskell: ``data ChainSyncState blk`` (ST:57-78).

    Attributes:
        cs_candidate: ``csCandidate``: the candidate fragment, an
            ``AnchoredFragment (HeaderWithTime blk)``.
        cs_idling: ``csIdling``: whether the peer's last message was ``MsgAwaitReply``.
        cs_latest_slot: ``csLatestSlot``: a ``StrictMaybe (WithOrigin SlotNo)``;
            ``None`` is ``SNothing``.
    """

    cs_candidate: AnchoredFragment[Any]
    cs_idling: bool
    cs_latest_slot: WithOrigin[SlotNo] | None


def initial_chain_sync_state() -> ChainSyncState[Any]:
    """``ChainSyncState {csCandidate = AF.Empty AF.AnchorGenesis, csLatestSlot = SNothing, csIdling = False}``.

    Haskell: ``mkChainSyncClientHandleState`` in ``bracketChainSyncClient``
    (ouroboros-consensus ``.../MiniProtocol/ChainSync/Client.hs:404-410``).
    """
    return ChainSyncState(
        cs_candidate=AnchoredFragment.empty(ANCHOR_GENESIS), cs_idling=False, cs_latest_slot=None
    )


class DisengagedInitState(enum.Enum):
    """Haskell: ``data DisengagedInitState = Disengaging | DisengagedDone`` (ST:203-208).

    ``Disengaging``: the client must restart ChainSync (the next instruction
    is ``Restart``); ``DisengagedDone``: it runs ChainSync normally.
    """

    DISENGAGING = "Disengaging"
    DISENGAGED_DONE = "DisengagedDone"


class ObjectorInitState(enum.Enum):
    """Haskell: ``data ObjectorInitState = Starting | Started`` (ST:193-201).

    A ``Starting`` objector must first set the intersection of its ChainSync
    server (a ``JumpToGoodPoint``) before it requests headers again.
    """

    STARTING = "Starting"
    STARTED = "Started"


class JumperInitState(enum.Enum):
    """Haskell: ``data JumperInitState = FreshJumper | StartedJumper`` (ST:210-214).

    ``FreshJumper``: the jumper has not been asked to jump yet.
    """

    FRESH_JUMPER = "FreshJumper"
    STARTED_JUMPER = "StartedJumper"


@dataclass(frozen=True, slots=True, eq=False)
class JumpInfo:
    """The ChainSync state a jump needs: a snapshot of the dynamo's known intersection.

    ``their_fragment`` can be a proper prefix of the dynamo's candidate (a
    jumper looking for an intersection jumps to a prefix of a rejected jump).

    Equality (and the hash) is on ``AF.headPoint . jTheirFragment`` only,
    as Haskell's ``instance Eq (JumpInfo blk)`` (ST:276-277).

    Haskell: ``data JumpInfo blk`` (ST:260-274).

    Attributes:
        most_recent_intersection: ``jMostRecentIntersection :: Point blk``.
        our_fragment: ``jOurFragment :: AnchoredFragment (Header blk)``.
        their_fragment: ``jTheirFragment :: AnchoredFragment (HeaderWithTime blk)``.
        their_header_state_history: ``jTheirHeaderStateHistory :: HeaderStateHistory blk``.
    """

    most_recent_intersection: PointOrOrigin
    our_fragment: AnchoredFragment[Any]
    their_fragment: AnchoredFragment[Any]
    their_header_state_history: Any

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, JumpInfo):
            return NotImplemented
        return self.their_fragment.head_point() == other.their_fragment.head_point()

    def __hash__(self) -> int:
        return hash(self.their_fragment.head_point())


class DynamoStarted:
    """``DynamoStarted``: the dynamo runs ChainSync normally. A singleton.

    Haskell: ``data DynamoInitState blk = DynamoStarting !(JumpInfo blk) | DynamoStarted``
    (ST:176-184).
    """

    __slots__ = ()
    _instance: DynamoStarted | None = None

    def __new__(cls) -> DynamoStarted:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "DynamoStarted"


#: The ``DynamoStarted`` singleton.
DYNAMO_STARTED = DynamoStarted()


@dataclass(frozen=True, slots=True)
class DynamoStarting:
    """``DynamoStarting !(JumpInfo blk)``: the dynamo must first set its server's intersection.

    The pipeline may have been drained for jumps, so the server's
    intersection may differ from the candidate's tip; the dynamo's first
    instruction is ``JumpToGoodPoint`` of this jump info (ST:176-184).
    """

    jump_info: JumpInfo


#: Haskell ``DynamoInitState blk`` (ST:176-184).
type DynamoInitState = DynamoStarting | DynamoStarted


@dataclass(frozen=True, slots=True)
class Disengaged:
    """``Disengaged DisengagedInitState``: a peer CSJ does not ask to jump.

    Headers continue to be downloaded from it; it is never elected dynamo or
    objector. The only ``ChainSyncJumpingState`` constructor of a
    CSJ-disabled node (``withCSJCallbacks ... CSJDisabled``, Client.hs:418-435).

    Haskell: ``ChainSyncJumpingState`` (ST:238-240).
    """

    init_state: DisengagedInitState


@dataclass(frozen=True, slots=True)
class Dynamo:
    """``Dynamo !(DynamoInitState blk) !(WithOrigin SlotNo)``: the peer CSJ follows.

    There is exactly one unless there are no engaged peers. It runs ChainSync
    normally; every ``jumpSize`` slots it tells the jumpers to jump to its
    candidate.

    Haskell: ``ChainSyncJumpingState`` (ST:218-226).

    Attributes:
        init_state: :data:`DynamoInitState`.
        last_jump_slot: the last slot at which jumps were triggered.
    """

    init_state: DynamoInitState
    last_jump_slot: WithOrigin[SlotNo]


@dataclass(frozen=True, slots=True)
class Objector:
    """``Objector !ObjectorInitState !(JumpInfo blk) !(Point (Header blk))``.

    At most one. A former jumper that disagreed with the dynamo; it runs
    ChainSync normally so that GDD can decide between it and the dynamo.

    Haskell: ``ChainSyncJumpingState`` (ST:227-237).

    Attributes:
        init_state: :class:`ObjectorInitState`.
        good_jump: the youngest point where the objector agrees with the dynamo.
        bad_point: where it dissented from the dynamo when it was a jumper.
    """

    init_state: ObjectorInitState
    good_jump: JumpInfo
    bad_point: PointOrOrigin


@dataclass(frozen=True, slots=True)
class Happy:
    """``Happy JumperInitState !(Maybe (JumpInfo blk))``: the jumper agrees with the dynamo.

    Haskell: ``ChainSyncJumpingJumperState`` (ST:287-290).

    Attributes:
        init_state: :class:`JumperInitState`.
        last_accepted: the jump info of the last accepted jump (``None``: none yet).
    """

    init_state: JumperInitState
    last_accepted: JumpInfo | None


@dataclass(frozen=True, slots=True)
class LookingForIntersection:
    """``LookingForIntersection !(JumpInfo blk) !(JumpInfo blk)``: bisecting a disagreement.

    INVARIANT: the tip of ``good``'s fragment is in ``bad``'s fragment or an
    ancestor of it (ST:291-298).

    Attributes:
        good: a jump the jumper accepted.
        bad: a jump the jumper rejected.
    """

    good: JumpInfo
    bad: JumpInfo


@dataclass(frozen=True, slots=True)
class FoundIntersection:
    """``FoundIntersection ObjectorInitState !(JumpInfo blk) !(Point (Header blk))``.

    The jumper's latest agreement with the dynamo and the earliest
    disagreement are known; the init state is the objector's, should it be
    promoted (ST:299-305).

    Attributes:
        objector_init_state: :class:`ObjectorInitState` to use when promoted.
        good: the jump info of the latest accepted jump.
        bad_point: the point of the earliest rejected jump.
    """

    objector_init_state: ObjectorInitState
    good: JumpInfo
    bad_point: PointOrOrigin


#: Haskell ``data ChainSyncJumpingJumperState blk`` (ST:282-306).
type ChainSyncJumpingJumperState = Happy | LookingForIntersection | FoundIntersection


@dataclass(frozen=True, slots=True)
class Jumper:
    """``Jumper !(StrictTVar m (Maybe (JumpInfo blk))) !(ChainSyncJumpingJumperState blk)``.

    Any number of them. Asked regularly whether they agree with the
    dynamo's chain; one that does not becomes a candidate objector.

    Haskell: ``ChainSyncJumpingState`` (ST:241-249).

    Attributes:
        next_jump_var: a :class:`TVar` of ``Maybe (JumpInfo blk)``: the next jump to execute.
        jumper_state: :data:`ChainSyncJumpingJumperState`.
    """

    next_jump_var: TVar
    jumper_state: ChainSyncJumpingJumperState


#: Haskell ``data ChainSyncJumpingState m blk`` (ST:216-250).
type ChainSyncJumpingState = Dynamo | Objector | Disengaged | Jumper


@dataclass(frozen=True, slots=True)
class ChainSyncClientHandle:
    """The interface other components use to talk to one peer's ChainSync client.

    Haskell: ``data ChainSyncClientHandle m blk`` (ST:88-102).

    Attributes:
        csch_gdd_kill: ``cschGDDKill``: disconnect the peer (GDD: ``DensityTooLow``).
        csch_on_gsm_state_changed: ``cschOnGsmStateChanged``: ``GsmState -> Time -> STM m ()``,
            here ``(tx, gsm_state, time)``: the
            :class:`~vibe.cardano.node.gsm.GsmState` and the monotonic time in
            nanoseconds that :func:`vibe.core.timer.atomically_with_monotonic_time`
            read (the kernel's ``writeGsmState``, NodeKernel.hs:318-323).
        csch_state: ``cschState``: a :class:`TVar` of :class:`ChainSyncState`.
        csch_jumping: ``cschJumping``: a :class:`TVar` of the jumping state.
        csch_jump_info: ``cschJumpInfo``: a :class:`TVar` of ``Maybe (JumpInfo blk)``.
    """

    csch_gdd_kill: Callable[[], None]
    csch_on_gsm_state_changed: Callable[[Transaction, GsmState, int], None]
    csch_state: TVar
    csch_jumping: TVar
    csch_jump_info: TVar


@dataclass(frozen=True, slots=True)
class ChainSyncClientHandleCollection(Generic[P]):
    """The ChainSync handles of the node's peers, as a map and as a sequence.

    The sequence is the order GDD and CSJ visit the peers in; ``rotate``
    moves a peer to its end. Every field is an ``STM m`` action: here a
    function of the running :class:`Transaction`.

    Haskell: ``data ChainSyncClientHandleCollection peer m blk`` (ST:116-131),
    built by ``newChainSyncClientHandleCollection`` (ST:144-174).
    """

    _map: TVar
    _seq: TVar

    def cschc_map(self, tx: Transaction) -> dict[P, ChainSyncClientHandle]:
        """``cschcMap`` (ST:117)."""
        return dict(tx.read(self._map))

    def cschc_seq(self, tx: Transaction) -> tuple[tuple[P, ChainSyncClientHandle], ...]:
        """``cschcSeq`` (ST:119)."""
        return tuple(tx.read(self._seq))

    def cschc_add_handle(self, tx: Transaction, peer: P, handle: ChainSyncClientHandle) -> None:
        """``Map.insert peer handle`` and ``|> (peer, handle)``; PRECONDITION: ``peer`` is new (ST:159-161)."""
        tx.write(self._map, {**tx.read(self._map), peer: handle})
        tx.write(self._seq, (*tx.read(self._seq), (peer, handle)))

    def cschc_remove_handle(self, tx: Transaction, peer: P) -> None:
        """``Map.delete peer``; drop the first sequence entry of ``peer`` (ST:162-166)."""
        m = dict(tx.read(self._map))
        m.pop(peer, None)
        tx.write(self._map, m)
        xs, ys = _spanl_not(peer, tx.read(self._seq))
        tx.write(self._seq, (*xs, *ys[1:]))

    def cschc_rotate_handle(self, tx: Transaction, peer: P) -> None:
        """Move ``peer``'s entry to the end of the sequence; the map is unchanged (ST:167-170)."""
        xs, ys = _spanl_not(peer, tx.read(self._seq))
        tx.write(self._seq, (*xs, *ys[1:], *ys[:1]))

    def cschc_remove_all_handles(self, tx: Transaction) -> None:
        """Empty both views (ST:171-173)."""
        tx.write(self._map, {})
        tx.write(self._seq, ())


def _spanl_not(peer: object, s: tuple[tuple[Any, Any], ...]) -> tuple[tuple, tuple]:
    """``Seq.spanl ((/= peer) . fst) s``: the prefix before ``peer`` and the rest."""
    for i, (p, _) in enumerate(s):
        if p == peer:
            return s[:i], s[i:]
    return s, ()


def new_chain_sync_client_handle_collection() -> ChainSyncClientHandleCollection[Any]:
    """Two empty views (``newTVar mempty`` twice).

    Haskell: ``newChainSyncClientHandleCollection`` (ST:144-158).
    """
    return ChainSyncClientHandleCollection(_map=TVar({}), _seq=TVar(()))


def view_chain_sync_state(
    tx: Transaction,
    read_handles: Callable[[Transaction], dict[P, ChainSyncClientHandle]],
    f: Callable[[ChainSyncState[Any]], A],
) -> dict[P, A]:
    """``Map.map f`` over the ``ChainSyncState`` of every handle, read in ``tx``.

    ``read_handles`` is the ``STM m (Map peer handle)`` action, usually
    :meth:`ChainSyncClientHandleCollection.cschc_map`. Haskell:
    ``viewChainSyncState readHandles f = Map.map f <$> (traverse (readTVar .
    cschState) =<< readHandles)`` (ouroboros-consensus
    ``.../MiniProtocol/ChainSync/Client.hs:255-263``).
    """
    return {p: f(tx.read(h.csch_state)) for p, h in read_handles(tx).items()}
