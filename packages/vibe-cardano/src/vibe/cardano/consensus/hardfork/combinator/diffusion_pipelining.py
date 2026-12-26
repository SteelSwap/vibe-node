"""Diffusion pipelining of the hard fork block: the era's criterion, restarted at a new era.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Node.DiffusionPipelining``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Node/DiffusionPipelining.hs,
``HDP`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc): the
``BlockSupportsDiffusionPipelining (HardForkBlock xs)`` instance (HDP:61-123)
and its explanation (HDP:22-60). Plan module 6.6b (``m7.6.6b-chainsel-cardano``).

* The state is ``OneEraTentativeHeaderState`` and the view
  ``OneEraTentativeHeaderView``, the n-ary sums of the era's own
  (``(era_index, value)`` here); the initial state is the first era's
  (HDP:66-71).
* ``tentativeHeaderView`` delegates to the header's era (HDP:73-78).
* ``applyTentativeHeaderView`` (HDP:80-123): a view and a state of the same
  era use the era's own; a view of a **later** era pairs with that era's
  ``initialTentativeHeaderState`` and then applies (``mismatchNotFirst`` is
  ``Left``, HDP:114-123); a view of an **earlier** era is refused
  (``mismatchNotFirst`` is ``Right``, HDP:112).

This keeps "consistent validity under subsequences" if every era keeps it
(HDP:47-48). The per-era dictionaries are a parameter: a sequence indexed by
era (the Cardano one is in :mod:`vibe.cardano.consensus.hardfork.cardano.chain_sel`).
"""

# Haskell counterpart: Ouroboros.Consensus.HardFork.Combinator.Node.DiffusionPipelining.
# An implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
    BlockSupportsDiffusionPipelining,
)

__all__ = [
    "HardForkDiffusionPipelining",
    "OneEraTentativeHeaderState",
    "OneEraTentativeHeaderView",
]


@dataclass(frozen=True, slots=True)
class OneEraTentativeHeaderState:
    """The ``TentativeHeaderState`` of one era: ``NS WrapTentativeHeaderState xs``.

    Haskell: ``newtype OneEraTentativeHeaderState xs`` (AcrossEras.hs).
    """

    era_index: int
    state: Any


@dataclass(frozen=True, slots=True)
class OneEraTentativeHeaderView:
    """The ``TentativeHeaderView`` of one era: ``NS WrapTentativeHeaderView xs``.

    Haskell: ``newtype OneEraTentativeHeaderView xs`` (AcrossEras.hs).
    """

    era_index: int
    view: Any


class HardForkDiffusionPipelining:
    """``BlockSupportsDiffusionPipelining (HardForkBlock xs)`` over the per-era dictionaries.

    ``per_era[i]`` is era ``i``'s ``BlockSupportsDiffusionPipelining``
    dictionary; the block config passed to :meth:`tentative_header_view` is
    the per-era block configs (``getPerEraBlockConfig``), or ``None`` when no
    era reads one.

    Haskell: the instance at HDP:61-123.
    """

    __slots__ = ("per_era",)

    def __init__(self, per_era: Sequence[BlockSupportsDiffusionPipelining[Any, Any, Any]]) -> None:
        self.per_era = per_era

    def initial_tentative_header_state(self) -> OneEraTentativeHeaderState:
        """The first era's initial state, ``Z``.

        Haskell: ``initialTentativeHeaderState`` (HDP:66-71).
        """
        return OneEraTentativeHeaderState(0, self.per_era[0].initial_tentative_header_state())

    def tentative_header_view(
        self, bcfg: Sequence[Any] | None, hdr: Any
    ) -> OneEraTentativeHeaderView:
        """The era's ``tentativeHeaderView`` of the era header (``hdr`` is a ``HardForkHeader``).

        Haskell: ``tentativeHeaderView`` (HDP:73-78).
        """
        i = hdr.era_index
        era_bcfg = None if bcfg is None else bcfg[i]
        return OneEraTentativeHeaderView(
            i, self.per_era[i].tentative_header_view(era_bcfg, hdr.header)
        )

    def apply_tentative_header_view(
        self, view: OneEraTentativeHeaderView, st: OneEraTentativeHeaderState
    ) -> OneEraTentativeHeaderState | None:
        """Same era: the era's own; a later-era view: from that era's initial state; an earlier one: ``None``.

        Haskell: ``applyTentativeHeaderView`` (HDP:80-123): ``Match.matchNS thv
        st``, else ``fromMismatch`` (``mismatchNotFirst``: ``Right`` is the view
        in an earlier era, ``Left`` in a later one, paired ``withInitialSt``).
        """
        i = view.era_index
        if i < st.era_index:
            return None
        era = self.per_era[i]
        era_st = st.state if i == st.era_index else era.initial_tentative_header_state()
        new = era.apply_tentative_header_view(view.view, era_st)
        return None if new is None else OneEraTentativeHeaderState(i, new)
