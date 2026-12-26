"""The ChainSync client's shared state: what GDD, block-fetch and CSJ read per peer.

Haskell: ``Ouroboros.Consensus.MiniProtocol.ChainSync.Client.State``,
ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/ChainSync/Client/State.hs``
(ST below).

Each ``StrictTVar`` is a :class:`vibe.core.stm.TVar`; the ``STM m`` actions of
:class:`ChainSyncClientHandleCollection` take the running
:class:`vibe.core.stm.Transaction`. ChainSync jumping (CSJ) is a Genesis
feature: the Haskell node in Praos mode, its default, runs with
``CSJDisabled`` (ouroboros-consensus ``ouroboros-consensus-diffusion/.../Node/Genesis.hs:116-117``,
``disableGenesisConfig``; cardano-node 20629111
``cardano-node/src/Cardano/Node/Configuration/POM.hs:958``), where every
handle's jumping state is ``Disengaged DisengagedDone`` and its jump info
``Nothing``. Only those values are modelled here; the dynamo, objector and
jumper states are not ported (see ``docs/specs/gaps/networking.md``).
"""

from __future__ import annotations

import enum
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from vibe.cardano.network.anchored_fragment import ANCHOR_GENESIS, AnchoredFragment
from vibe.cardano.network.block import SlotNo, WithOrigin
from vibe.core.stm import Transaction, TVar

__all__ = [
    "ChainSyncClientHandle",
    "ChainSyncClientHandleCollection",
    "ChainSyncState",
    "Disengaged",
    "DisengagedInitState",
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
    """Haskell: ``data DisengagedInitState = Disengaging | DisengagedDone`` (ST:203-208)."""

    DISENGAGING = "Disengaging"
    DISENGAGED_DONE = "DisengagedDone"


@dataclass(frozen=True, slots=True)
class Disengaged:
    """``Disengaged DisengagedInitState``: a peer CSJ does not ask to jump.

    The only ``ChainSyncJumpingState`` constructor of a CSJ-disabled node
    (``withCSJCallbacks ... CSJDisabled``, Client.hs:418-435).

    Haskell: ``ChainSyncJumpingState`` (ST:217-254).
    """

    init_state: DisengagedInitState


@dataclass(frozen=True, slots=True)
class ChainSyncClientHandle:
    """The interface other components use to talk to one peer's ChainSync client.

    Haskell: ``data ChainSyncClientHandle m blk`` (ST:88-102).

    Attributes:
        csch_gdd_kill: ``cschGDDKill``: disconnect the peer (GDD: ``DensityTooLow``).
        csch_on_gsm_state_changed: ``cschOnGsmStateChanged``: ``GsmState -> Time -> STM m ()``,
            here ``(tx, gsm_state, time)``.
        csch_state: ``cschState``: a :class:`TVar` of :class:`ChainSyncState`.
        csch_jumping: ``cschJumping``: a :class:`TVar` of the jumping state.
        csch_jump_info: ``cschJumpInfo``: a :class:`TVar` of ``Maybe (JumpInfo blk)``.
    """

    csch_gdd_kill: Callable[[], None]
    csch_on_gsm_state_changed: Callable[[Transaction, object, float], None]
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
