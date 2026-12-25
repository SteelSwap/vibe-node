"""Chain order lifted to anchored fragments: ``compareAnchoredFragments`` and ``preferAnchoredCandidate``.

Haskell: ``Ouroboros.Consensus.Util.AnchoredFragment``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Util/AnchoredFragment.hs,
``U`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc).

Both functions compare the tips of two fragments by their select views
(``selectView cfg (getHeader1 tip)``). They are generic here: the caller
passes ``select_view`` (header to ``SelectView``) and either the total order
on select views (``compare``, for :func:`compare_anchored_fragments`) or
``preferCandidate`` (for :func:`prefer_anchored_candidate`). For Praos these
are :func:`vibe.cardano.consensus.protocol.abstract.compare_select_view` over
:func:`vibe.cardano.consensus.protocol.praos_common.compare_tiebreaker_views`,
and :func:`vibe.cardano.consensus.protocol.abstract.prefer_candidate_select_view`
over :data:`vibe.cardano.consensus.protocol.praos_common.PRAOS_CHAIN_ORDER`
with the era's ``VRFTiebreakerFlavor``
(:class:`vibe.cardano.consensus.miniprotocol.blockfetch.client_interface.PraosChainComparison`
wires them for block fetch).

Not ported, with the reason:

* The Peras branch (``| otherwise``, U:143-149 and U:204-213): it runs only
  when the ``PerasWeightSnapshot`` is not empty. cardano-node 11.2.4 runs no
  Peras, so the ChainDB's snapshot is always empty and the
  ``isEmptyPerasWeightSnapshot`` branch is the one taken
  (docs/specs/gaps/networking.md, "BlockFetch decision"). The reason of a
  switch is therefore the select view's reason itself, not Haskell's
  ``Right`` of ``ReasonForSwitch'``.
* The ``precondition`` check (``assertWithMsg``, U:216-230): an assertion,
  compiled out of the release build (ouroboros-consensus is built with
  ``-asserts``), so a violated precondition is not reported.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from vibe.cardano.consensus.protocol.abstract import (
    Comparing,
    Longer,
    ShouldNotSwitch,
    ShouldSwitch,
    ShouldSwitchOutcome,
)
from vibe.cardano.network.anchored_fragment import (
    AnchoredFragment,
    anchor_to_block_no,
    anchor_to_point,
)
from vibe.cardano.network.block import HasHeader, block_no, block_point

# Haskell counterpart: Ouroboros.Consensus.Util.AnchoredFragment. An implementation module, not a
# §2.2 contract, so no ``__haskell_api__`` marker.

__all__ = ["compare_anchored_fragments", "prefer_anchored_candidate"]

H = TypeVar("H", bound=HasHeader)
SV = TypeVar("SV")
R = TypeVar("R")


def _tip(frag: AnchoredFragment[H]) -> H:
    """The newest block of a non-empty fragment (Haskell's ``_ :> tip`` pattern)."""
    return frag.head()  # type: ignore[return-value]


def compare_anchored_fragments(
    select_view: Callable[[H], SV],
    compare_select_views: Callable[[SV, SV], int],
    frag1: AnchoredFragment[H],
    frag2: AnchoredFragment[H],
) -> int:
    """Compare two (possibly empty) fragments; ``-1`` (``LT``), ``0`` (``EQ``) or ``1`` (``GT``).

    PRECONDITION: the fragments intersect.

    * Both empty: ``EQ`` (they intersect, so their anchors are equal).
    * ``frag1`` empty: ``EQ`` if ``frag2``'s tip is ``frag1``'s anchor point,
      else ``LT`` (``frag2`` strictly extends it); symmetric when ``frag2`` is
      empty.
    * Both non-empty: ``compare`` of the tips' select views.

    Haskell: ``compareAnchoredFragments`` (U:101-149), the
    ``isEmptyPerasWeightSnapshot`` branch (U:116-142).
    """
    e1, e2 = frag1.null(), frag2.null()
    if e1 and e2:
        return 0
    if e1:
        return 0 if block_point(_tip(frag2)) == anchor_to_point(frag1.anchor) else -1
    if e2:
        return 0 if block_point(_tip(frag1)) == anchor_to_point(frag2.anchor) else 1
    return compare_select_views(select_view(_tip(frag1)), select_view(_tip(frag2)))


def prefer_anchored_candidate(
    select_view: Callable[[H], SV],
    prefer_candidate: Callable[[SV, SV], ShouldSwitchOutcome[R]],
    ours: AnchoredFragment[H],
    cand: AnchoredFragment[H],
) -> ShouldSwitchOutcome[R | Longer]:
    """Should we switch from ``ours`` to ``cand``? ``preferCandidate`` lifted to fragments.

    PRECONDITION: the fragments intersect.

    * Both empty: ``ShouldNotSwitch EQ``.
    * ``cand`` empty: ``ShouldNotSwitch GT``.
    * ``ours`` empty: switch (``Longer``, comparing ``ours``'s anchor block
      number with ``cand``'s tip block number) unless ``cand``'s tip is
      ``ours``'s anchor point, then ``ShouldNotSwitch EQ``.
    * Both non-empty: ``preferCandidate`` on the tips' select views.

    ``prefer_candidate`` is ``preferCandidate (projectChainOrderConfig cfg)``
    with the config already applied.

    Haskell: ``preferAnchoredCandidate`` (U:167-213), the
    ``isEmptyPerasWeightSnapshot`` branch (U:187-203).
    """
    e_ours, e_cand = ours.null(), cand.null()
    if e_ours and e_cand:
        return ShouldNotSwitch(0)
    if e_cand:
        return ShouldNotSwitch(1)
    their_tip = _tip(cand)
    if e_ours:
        if block_point(their_tip) != anchor_to_point(ours.anchor):
            return ShouldSwitch(
                Longer(Comparing(anchor_to_block_no(ours.anchor), block_no(their_tip)))
            )
        return ShouldNotSwitch(0)
    return prefer_candidate(select_view(_tip(ours)), select_view(their_tip))
