"""The Genesis density disconnector (GDD): its pure functions.

Haskell: ``Ouroboros.Consensus.Genesis.Governor``, ouroboros-consensus 88ae3dbc,
``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Genesis/Governor.hs``
(``G`` below). Plan module M7.3.20, part a (VNODE-790); see the
[Genesis mode page](docs/development/genesis-mode.md), §2.4 "GDD".

In GenesisMode the node does not select past ``k`` blocks beyond the youngest
header every peer's candidate agrees on (the Limit on Eagerness, LoE). The
GDD moves that point: it computes the LoE fragment from the candidates
(:func:`shared_candidate_prefix`) and disconnects the peers whose chains lose
a density comparison in the Genesis window after it
(:func:`density_disconnect`). Removing a sparser peer lets the LoE, and the
selection, advance.

Part a is the pure core: :func:`shared_candidate_prefix`,
:func:`density_disconnect` and :class:`DensityBounds` (G:287-501), on top of
:func:`vibe.cardano.consensus.util.anchored_fragment.strip_common_prefix`.
Part b (M7.3.20b) adds ``evaluateGDD``, the ``gddWatcher`` thread, its traces
and a thread-safe kill (G:94-285, :526-547). Nothing in the running node
calls this module yet.

Types. Candidates are ``AnchoredFragment (HeaderWithTime blk)``:
:class:`vibe.cardano.network.anchored_fragment.AnchoredFragment` of
:class:`vibe.cardano.consensus.header_validation.HeaderWithTime`. The
ChainSync state is
:class:`vibe.cardano.network.chainsync_client_state.ChainSyncState`, whose
``cs_latest_slot`` is ``StrictMaybe (WithOrigin SlotNo)`` with ``None`` for
``SNothing``. ``GenesisWindow`` is an ``int`` of slots
(``newtype GenesisWindow = GenesisWindow Word64``, consensus
``Ouroboros/Consensus/Block/Abstract.hs``) and ``SecurityParam`` is
:class:`vibe.cardano.consensus.protocol.abstract.SecurityParam`. Peers are any
hashable values; Haskell's ``Ord peer`` only matters for ``nubOrd`` and for
the order ``Map.toList`` gives the caller (part b sorts).
"""

# Haskell counterpart: Ouroboros.Consensus.Genesis.Governor. An implementation
# module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from vibe.cardano.consensus.protocol.abstract import SecurityParam
from vibe.cardano.consensus.util.anchored_fragment import strip_common_prefix
from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import Origin, SlotNo, WithOrigin
from vibe.cardano.network.chainsync_client_state import ChainSyncState

__all__ = ["DensityBounds", "density_disconnect", "shared_candidate_prefix"]

P = TypeVar("P", bound=Hashable)

_WORD64 = 1 << 64


def _succ_with_origin(at: WithOrigin[SlotNo]) -> SlotNo:
    """``succWithOrigin``: ``Origin`` is slot 0, ``At s`` is ``s + 1`` (cardano-slotting)."""
    return 0 if isinstance(at, Origin) else at + 1


def _max_with_origin(a: WithOrigin[SlotNo], b: WithOrigin[SlotNo]) -> WithOrigin[SlotNo]:
    """``max`` on ``WithOrigin SlotNo``: ``Origin`` is below every slot (the derived ``Ord``)."""
    if isinstance(a, Origin):
        return b
    if isinstance(b, Origin):
        return a
    return max(a, b)


def _ge_not_origin(a: WithOrigin[SlotNo], slot: SlotNo) -> bool:
    """``a >= NotOrigin slot``: ``Origin`` is below every ``NotOrigin``."""
    return not isinstance(a, Origin) and a >= slot


# ---------------------------------------------------------------------------
# sharedCandidatePrefix (G:287-341)
# ---------------------------------------------------------------------------


def shared_candidate_prefix(
    cur_chain: AnchoredFragment[Any], candidates: Sequence[tuple[P, AnchoredFragment[Any]]]
) -> tuple[AnchoredFragment[Any], list[tuple[P, AnchoredFragment[Any]]]]:
    """The LoE fragment, and each candidate's suffix after it.

    The immutable tip is ``cur_chain``'s anchor; ``cur_chain`` is used for
    nothing else. Each candidate is cut after the immutable tip
    (``AF.splitAfterPoint``); a candidate that does not reach it counts as the
    empty fragment anchored at the immutable tip (Note [CSJ truncates the
    candidate fragments], G:317-340). The common prefix of those suffixes,
    anchored at the immutable tip, is the LoE fragment: it ends at the
    youngest header present in **every** candidate, and is empty with no
    candidates. Each peer's suffix after it is returned in ``candidates``'
    order.

    Haskell: ``sharedCandidatePrefix`` (G:294-315).
    """
    immutable_tip = cur_chain.anchor_point()

    def split_after_immutable_tip(frag: AnchoredFragment[Any]) -> AnchoredFragment[Any]:
        split = frag.split_after_point(immutable_tip)
        if split is None:
            return cur_chain.take_oldest(0)  # ``AF.takeOldest 0 curChain``
        return split[1]

    peers = [peer for peer, _ in candidates]
    immutable_tip_suffixes = [split_after_immutable_tip(frag) for _, frag in candidates]
    loe_frag, suffixes = strip_common_prefix(cur_chain.anchor, immutable_tip_suffixes)
    return loe_frag, list(zip(peers, suffixes, strict=True))


# ---------------------------------------------------------------------------
# densityDisconnect (G:343-501)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DensityBounds:
    """What the GDD knows about one peer's chain in the Genesis window after the LoE tip.

    Haskell: ``data DensityBounds blk`` (G:343-352).

    Attributes:
        clipped_fragment: ``clippedFragment``: the peer's suffix headers with a
            slot before the end of the window (``AnchoredFragment (Header
            blk)``: the ``HeaderWithTime`` wrappers are dropped, ``hwtHeader``).
        offers_more_than_k: ``offersMoreThanK``: the whole suffix (not
            clipped) has strictly more than ``k`` headers.
        lower_bound: ``lowerBound``: headers known in the window.
        upper_bound: ``upperBound``: ``lowerBound`` plus the window's trailing
            slots the peer may still fill (0 once it has a header past the window).
        has_block_after: ``hasBlockAfter``: the peer has a header at or past
            the first slot after the window (in its suffix, or its latest slot).
        latest_slot: ``latestSlot``: the peer's ``csLatestSlot``.
        idling: ``idling``: the peer's ``csIdling``.
    """

    clipped_fragment: AnchoredFragment[Any]
    offers_more_than_k: bool
    lower_bound: int
    upper_bound: int
    has_block_after: bool
    latest_slot: WithOrigin[SlotNo]
    idling: bool


def density_disconnect(
    sgen: int,
    k: SecurityParam,
    states: Mapping[P, ChainSyncState[Any]],
    candidate_suffixes: Sequence[tuple[P, AnchoredFragment[Any]]],
    loe_frag: AnchoredFragment[Any],
) -> tuple[list[P], list[tuple[P, DensityBounds]]]:
    """The peers that lose a density comparison in the Genesis window after ``loe_frag``.

    The window is the ``sgen`` slots from ``succWithOrigin (headSlot loe_frag)``;
    ``first_slot_after_genesis_window`` is its exclusive end. For each peer
    of ``candidate_suffixes``, in order, a :class:`DensityBounds` is computed;
    a peer with no entry in ``states``, or whose ``cs_latest_slot`` is ``None``
    (``SNothing``: no header yet), is skipped ("disconnected by timeouts
    instead", G:395-397).

    ``peer0`` loses when some ``peer1`` (``peer0`` itself included, which the
    second guard then rules out) passes all four guards, in Haskell's order
    (G:448-496):

    1. ``idling0 or not null(frag0) or has_block_after0``: ``peer0`` has
       said something past the intersection (Note [Chain disagreement],
       G:503-524);
    2. ``lastPoint frag0 != lastPoint frag1``: the clipped fragments differ
       in their **oldest** point (the anchor when empty), so the chains
       disagree right after the LoE tip;
    3. ``offers_more_than_k1 or lb0 == ub0``;
    4. ``lb1 >= (lb0 if idling0 else ub0)``: equal density is enough to lose,
       so two disagreeing peers of equal, complete density both lose.

    The losing peers are returned without duplicates, in the order of their
    first appearance (``nubOrd``), with every peer's bounds.

    Haskell: ``densityDisconnect`` (G:377-501). ``SlotNo`` and the bounds are
    ``Word64``; their arithmetic here wraps as ``Word64`` does, though G:419
    notes the one subtraction cannot underflow.
    """
    k_value = k.max_rollbacks  # ``unNonZero k``
    first_slot_after_genesis_window = (_succ_with_origin(loe_frag.head_slot()) + sgen) % _WORD64

    density_bounds: list[tuple[P, DensityBounds]] = []
    for peer, candidate_suffix in candidate_suffixes:
        clipped_fragment, _ = candidate_suffix.split_at_slot(first_slot_after_genesis_window)
        state = states.get(peer)
        if state is None:
            continue
        latest_slot = state.cs_latest_slot
        if latest_slot is None:  # ``SNothing``
            continue
        idling = state.cs_idling
        has_block_after = _ge_not_origin(
            _max_with_origin(candidate_suffix.head_slot(), latest_slot),
            first_slot_after_genesis_window,
        )
        unknown_trailing_slots = (
            first_slot_after_genesis_window - _succ_with_origin(clipped_fragment.head_slot())
        ) % _WORD64
        potential_slots = 0 if has_block_after else unknown_trailing_slots
        lower_bound = clipped_fragment.length()
        upper_bound = (lower_bound + potential_slots) % _WORD64
        total_block_count = candidate_suffix.length()
        offers_more_than_k = total_block_count > k_value
        density_bounds.append(
            (
                peer,
                DensityBounds(
                    clipped_fragment=clipped_fragment.map_anchored_fragment(
                        lambda h: h.hwt_header
                    ),
                    offers_more_than_k=offers_more_than_k,
                    lower_bound=lower_bound,
                    upper_bound=upper_bound,
                    has_block_after=has_block_after,
                    latest_slot=latest_slot,
                    idling=idling,
                ),
            )
        )

    losing_peers: list[P] = []
    seen: set[P] = set()
    for peer0, b0 in density_bounds:
        frag0 = b0.clipped_fragment
        lb0, ub0 = b0.lower_bound, b0.upper_bound
        for _peer1, b1 in density_bounds:
            if not (b0.idling or not frag0.null() or b0.has_block_after):
                continue
            if frag0.last_point() == b1.clipped_fragment.last_point():
                continue
            if not (b1.offers_more_than_k or lb0 == ub0):
                continue
            if not (b1.lower_bound >= (lb0 if b0.idling else ub0)):
                continue
            if peer0 not in seen:  # ``nubOrd``
                seen.add(peer0)
                losing_peers.append(peer0)
    return losing_peers, density_bounds
