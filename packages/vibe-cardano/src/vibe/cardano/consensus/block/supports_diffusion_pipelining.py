"""Diffusion pipelining: which headers chain selection may announce before their body is validated.

Haskell: ``Ouroboros.Consensus.Block.SupportsDiffusionPipelining``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/SupportsDiffusionPipelining.hs,
``SDP`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc). Plan module 6.6
(m7.6.6a). Generic over the block type: the Shelley and hard fork instances
are the Cardano instantiation's (plan module 6.6b).

ChainSel's ``validateCandidate`` sets the *tentative header* (the single
header extending the selection that is being validated) when
``updateTentativeHeaderState`` returns a new state, so that the ChainSync
servers of ``TentativeChain`` followers can announce it early. If the body
turns out to be invalid (a *trap header*), the returned state is kept, so the
next header is pipelined only if it is better than the trap.

Python representation of the type class: a dictionary object with the three
class methods (``initialTentativeHeaderState`` takes a ``Proxy`` in Haskell;
here it takes nothing). The two ``DerivingVia`` helpers are the two classes
below. ``TentativeHeaderState`` and ``TentativeHeaderView`` are type
parameters.
"""

# Haskell counterpart: Ouroboros.Consensus.Block.SupportsDiffusionPipelining. An
# implementation module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

__all__ = [
    "NO_LAST_INVALID_SELECT_VIEW",
    "BlockSupportsDiffusionPipelining",
    "DisableDiffusionPipelining",
    "LastInvalidSelectView",
    "NoLastInvalidSelectView",
    "SelectViewDiffusionPipelining",
    "SelectViewTentativeState",
    "update_tentative_header_state",
]


class BlockSupportsDiffusionPipelining[St, View, Hdr](Protocol):
    """The pipelining criterion of a block type.

    Haskell: ``class BlockSupportsDiffusionPipelining blk`` (SDP:145-185).
    """

    def initial_tentative_header_state(self) -> St:
        """The state on node start and for a new era.

        Haskell: ``initialTentativeHeaderState`` (SDP:159-161).
        """
        ...

    def tentative_header_view(self, bcfg: Any, hdr: Hdr) -> View:
        """The part of a header the criterion looks at.

        Haskell: ``tentativeHeaderView`` (SDP:163-167).
        """
        ...

    def apply_tentative_header_view(self, view: View, st: St) -> St | None:
        """The new state if the header may be pipelined (to keep if it is a trap), else ``None``.

        Haskell: ``applyTentativeHeaderView`` (SDP:169-185).
        """
        ...


def update_tentative_header_state[St, View, Hdr](
    pipelining: BlockSupportsDiffusionPipelining[St, View, Hdr], bcfg: Any, hdr: Hdr, st: St
) -> St | None:
    """``applyTentativeHeaderView`` of ``tentativeHeaderView``.

    Haskell: ``updateTentativeHeaderState`` (SDP:187-196).
    """
    return pipelining.apply_tentative_header_view(pipelining.tentative_header_view(bcfg, hdr), st)


class DisableDiffusionPipelining:
    """No header is ever pipelined; the state and the view are ``()`` (``None``).

    Haskell: ``DisableDiffusionPipelining`` (SDP:198-224).
    """

    __slots__ = ()

    def initial_tentative_header_state(self) -> None:
        """Haskell: ``initialTentativeHeaderState _ = ()`` (SDP:220)."""
        return None

    def tentative_header_view(self, bcfg: Any, hdr: Any) -> None:
        """Haskell: ``tentativeHeaderView _ _ = ()`` (SDP:222)."""
        return None

    def apply_tentative_header_view(self, view: None, st: None) -> None:
        """Haskell: ``applyTentativeHeaderView _ () () = Nothing`` (SDP:224)."""
        return None


@dataclass(frozen=True, slots=True)
class LastInvalidSelectView[SV]:
    """The select view of the last trap header.

    Haskell: constructor ``LastInvalidSelectView !(SelectView proto)`` of
    ``SelectViewTentativeState`` (SDP:252-253).
    """

    select_view: SV


class NoLastInvalidSelectView:
    """No trap header yet. A singleton.

    Haskell: constructor ``NoLastInvalidSelectView`` of ``SelectViewTentativeState`` (SDP:254).
    """

    __slots__ = ()
    _instance: NoLastInvalidSelectView | None = None

    def __new__(cls) -> NoLastInvalidSelectView:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "NoLastInvalidSelectView"


NO_LAST_INVALID_SELECT_VIEW = NoLastInvalidSelectView()

type SelectViewTentativeState[SV] = LastInvalidSelectView[SV] | NoLastInvalidSelectView
"""Haskell: ``data SelectViewTentativeState proto`` (SDP:252-254)."""


class SelectViewDiffusionPipelining[SV, Hdr]:
    """Pipeline a header iff its select view is better than the last trap header's.

    ``select_view`` is ``selectView bcfg`` (``Block.SupportsProtocol``,
    SupportsProtocol.hs:53-62) and ``compare_select_views`` the select view's
    total ``Ord`` (``compare``): the criterion is ``sv < sv'`` with that order,
    which must be transitive (SDP:226-242).

    Haskell: ``SelectViewDiffusionPipelining`` (SDP:226-283).
    """

    __slots__ = ("_compare", "_select_view")

    def __init__(
        self,
        select_view: Callable[[Any, Hdr], SV],
        compare_select_views: Callable[[SV, SV], int],
    ) -> None:
        self._select_view = select_view
        self._compare = compare_select_views

    def initial_tentative_header_state(self) -> SelectViewTentativeState[SV]:
        """Haskell: ``initialTentativeHeaderState _ = NoLastInvalidSelectView`` (SDP:275)."""
        return NO_LAST_INVALID_SELECT_VIEW

    def tentative_header_view(self, bcfg: Any, hdr: Hdr) -> SV:
        """Haskell: ``tentativeHeaderView = coerce selectView`` (SDP:277)."""
        return self._select_view(bcfg, hdr)

    def apply_tentative_header_view(
        self, view: SV, st: SelectViewTentativeState[SV]
    ) -> SelectViewTentativeState[SV] | None:
        """Pipelineable unless a trap header's view is not strictly below ``view``.

        Haskell: ``applyTentativeHeaderView _ sv' st`` (SDP:279-283):
        ``NoLastInvalidSelectView`` passes; ``LastInvalidSelectView sv`` needs
        ``guard (sv < sv')``; the new state is ``LastInvalidSelectView sv'``.
        """
        if isinstance(st, LastInvalidSelectView) and not self._compare(st.select_view, view) < 0:
            return None
        return LastInvalidSelectView(view)
