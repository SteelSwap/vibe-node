"""The PBFT tiebreaker view and its chain order (Byron's ``TiebreakerView``).

Haskell: ``Ouroboros.Consensus.Protocol.PBFT``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/PBFT.hs,
``PB`` below), ouroboros-consensus 5.5.0.0 (88ae3dbc): ``PBftTiebreakerView``
(PB:144-149), ``mkPBftTiebreakerView`` (PB:151-155) and its ``Ord`` (PB:157-170).
Its ``ChainOrder`` is ``deriving ChainOrder via SimpleChainOrder
PBftTiebreakerView`` (PB:149), the ``SimpleChainOrder`` instance of
``Ouroboros.Consensus.Protocol.Abstract`` (Abstract.hs:296-307): switch iff
``ours < cand``, with the reason ``()``.

Only the tiebreaker view is ported (plan module 6.6b). It exists so that the
hard fork chain order and the Cardano pipelining dictionaries cover the Byron
era exactly as Haskell's do; the rest of PBFT (validation, forging, the
ledger view) and the Byron header are DEFER-LOW (gap entry "Byron headers
have no tiebreaker view or tentative header view", ``docs/specs/gaps/consensus.md``).
"""

# Haskell counterpart: Ouroboros.Consensus.Protocol.PBFT. An implementation
# module, not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from vibe.cardano.consensus.protocol.abstract import (
    ShouldNotSwitch,
    ShouldSwitch,
    ShouldSwitchOutcome,
)

__all__ = [
    "PBFT_CHAIN_ORDER",
    "PBftChainOrder",
    "PBftTiebreakerView",
    "compare_pbft_tiebreaker_views",
    "mk_pbft_tiebreaker_view",
]


@dataclass(frozen=True, slots=True)
class PBftTiebreakerView:
    """Whether the tip is an EBB: an EBB shares its block number with the block before it.

    Haskell: ``newtype PBftTiebreakerView = PBftTiebreakerView
    {pbftTiebreakerViewIsEBB :: IsEBB}`` (PB:144-149).

    Attributes:
        pbft_tiebreaker_view_is_ebb: ``pbftTiebreakerViewIsEBB`` (``IsEBB``).
    """

    pbft_tiebreaker_view_is_ebb: bool


def mk_pbft_tiebreaker_view[H](
    header_to_is_ebb: Callable[[H], bool], hdr: H
) -> PBftTiebreakerView:
    """``PBftTiebreakerView (headerToIsEBB hdr)``.

    ``header_to_is_ebb`` is the block's ``headerToIsEBB`` (``GetHeader``).

    Haskell: ``mkPBftTiebreakerView`` (PB:151-155).
    """
    return PBftTiebreakerView(header_to_is_ebb(hdr))


def compare_pbft_tiebreaker_views(a: PBftTiebreakerView, b: PBftTiebreakerView) -> int:
    """``score lIsEBB `compare` score rIsEBB`` with ``score IsEBB = 1``, ``score IsNotEBB = 0``.

    Haskell: ``instance Ord PBftTiebreakerView`` (PB:157-170).
    """
    sa, sb = int(a.pbft_tiebreaker_view_is_ebb), int(b.pbft_tiebreaker_view_is_ebb)
    return (sa > sb) - (sa < sb)


class PBftChainOrder:
    """``ChainOrder PBftTiebreakerView`` via ``SimpleChainOrder``: ``ChainOrderConfig = ()``.

    Haskell: ``deriving ChainOrder via SimpleChainOrder PBftTiebreakerView``
    (PB:149); ``instance Ord sv => ChainOrder (SimpleChainOrder sv)``
    (Abstract.hs:296-307).
    """

    __slots__ = ()

    def prefer_candidate(
        self, cfg: object, ours: PBftTiebreakerView, cand: PBftTiebreakerView
    ) -> ShouldSwitchOutcome[tuple[()]]:
        """``if ours < cand then ShouldSwitch () else ShouldNotSwitch (compare ours cand)``.

        Haskell: ``preferCandidate`` of ``SimpleChainOrder`` (Abstract.hs:304-307).
        """
        c = compare_pbft_tiebreaker_views(ours, cand)
        return ShouldSwitch(()) if c < 0 else ShouldNotSwitch(c)


PBFT_CHAIN_ORDER = PBftChainOrder()
"""The single :class:`PBftChainOrder`."""
