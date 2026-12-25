"""The consensus side of the block-fetch consensus interface.

Haskell: ``Ouroboros.Consensus.MiniProtocol.BlockFetch.ClientInterface``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs,
``CI`` below), ouroboros-consensus 88ae3dbc. Two pieces of
``mkBlockFetchConsensusInterface`` are ported, for the fetch decision
(m7.7.10): :class:`PraosChainComparison` (``readChainComparison``,
CI:235-293) and :func:`read_fetch_mode_default` (``readFetchModeDefault``,
CI:86-129, over ``mkReadFetchMode``). The rest of the record is wired in by
m7.7.12 (VNODE-567).

This is an implementation module: it builds values of the contract types in
:mod:`vibe.cardano.network.blockfetch.consensus_interface` and may import
implementation modules (:mod:`vibe.cardano.consensus.util.anchored_fragment`).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable
from typing import Generic, TypeVar

from vibe.cardano.consensus.protocol.abstract import (
    ChainOrder,
    compare_select_view,
    prefer_candidate_select_view,
    should_switch,
)
from vibe.cardano.consensus.util.anchored_fragment import (
    compare_anchored_fragments,
    prefer_anchored_candidate,
)
from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import Origin
from vibe.cardano.network.blockfetch.consensus_interface import (
    FetchMode,
    LedgerStateJudgement,
    PraosFetchMode,
    mk_read_fetch_mode,
    requires_bootstrap_peers,
)

__all__ = [
    "MAX_SLOTS_BEHIND",
    "PraosChainComparison",
    "praos_fetch_mode",
    "read_fetch_mode_default",
]

Header = TypeVar("Header")
SV = TypeVar("SV")
Cfg = TypeVar("Cfg")
Reason = TypeVar("Reason")


@dataclasses.dataclass(frozen=True, slots=True)
class PraosChainComparison(Generic[Header, SV, Cfg, Reason]):
    """The ``ChainComparison`` consensus hands block fetch, with no Peras weights.

    ``plausible_candidate_chain ours cand`` is ``False`` when the fragments do
    not intersect (our chain may have moved since chain-sync checked the
    candidate), else ``shouldSwitch (preferAnchoredCandidate bcfg weights ours
    cand)``. ``compare_candidate_chains`` is ``compareAnchoredFragments bcfg
    weights``: the total ``Ord`` of the tips' select views.

    ``select_view`` is ``selectView bcfg . getHeader1``, ``tiebreaker_order``
    and ``chain_order_config`` are the ``ChainOrder`` instance of the
    tiebreaker view and ``projectChainOrderConfig bcfg`` (for Praos
    :data:`~vibe.cardano.consensus.protocol.praos_common.PRAOS_CHAIN_ORDER` and
    the era's ``VRFTiebreakerFlavor``), ``compare_tiebreaker`` the tiebreaker
    view's ``Ord`` (for Praos
    :func:`~vibe.cardano.consensus.protocol.praos_common.compare_tiebreaker_views`).
    The Peras weight snapshot is always empty at 11.2.4 (see
    :mod:`vibe.cardano.consensus.util.anchored_fragment`).

    Haskell: ``readChainComparison`` / ``mkChainComparison``,
    ``plausibleCandidateChain`` and ``compareCandidateChains`` in
    ``mkBlockFetchConsensusInterface`` (CI:235-293).
    """

    select_view: Callable[[Header], SV]
    tiebreaker_order: ChainOrder[object, Cfg, Reason]
    chain_order_config: Cfg
    compare_tiebreaker: Callable[[object, object], int]

    def _prefer(self, ours: object, cand: object) -> object:
        return prefer_candidate_select_view(
            self.tiebreaker_order,
            self.chain_order_config,
            ours,  # type: ignore[arg-type]
            cand,  # type: ignore[arg-type]
        )

    def _compare(self, a: object, b: object) -> int:
        return compare_select_view(self.compare_tiebreaker, a, b)  # type: ignore[arg-type]

    def plausible_candidate_chain(
        self, current: AnchoredFragment[Header], candidate: AnchoredFragment[Header]
    ) -> bool:
        """``plausibleCandidateChain`` (CI:258-286)."""
        if current.intersection_point(candidate) is None:
            return False
        return should_switch(
            prefer_anchored_candidate(self.select_view, self._prefer, current, candidate)  # type: ignore[arg-type]
        )

    def compare_candidate_chains(
        self, a: AnchoredFragment[Header], b: AnchoredFragment[Header]
    ) -> int:
        """``compareCandidateChains = compareAnchoredFragments bcfg`` (CI:288-293)."""
        return compare_anchored_fragments(self.select_view, self._compare, a, b)


# ---------------------------------------------------------------------------
# Fetch mode (readFetchModeDefault)
# ---------------------------------------------------------------------------


#: ``maxSlotsBehind = 1000`` (CI:123).
MAX_SLOTS_BEHIND: int = 1000

_WORD64 = (1 << 64) - 1


def praos_fetch_mode(
    using_bootstrap_peers: bool,
    current_slot: int | None,
    current_chain_head_slot: int | Origin,
) -> PraosFetchMode:
    """The Praos fetch mode: deadline within 1000 slots of now, else bulk sync.

    Bulk sync when bootstrap peers are required or the current slot is
    unknown (``current_slot`` is ``None``, ``CurrentSlotUnknown``). Otherwise
    ``slotsBehind`` is ``curSlot + 1`` for an empty chain and
    ``curSlot - headSlot`` otherwise, in ``Word64`` (a chain head after the
    current slot wraps to a huge number, hence bulk sync, as in Haskell).

    Haskell: ``praosFetchMode`` in ``readFetchModeDefault`` (CI:102-129).
    """
    if using_bootstrap_peers or current_slot is None:
        return PraosFetchMode.FetchModeBulkSync
    if isinstance(current_chain_head_slot, Origin):
        slots_behind = (current_slot + 1) & _WORD64
    else:
        slots_behind = (current_slot - current_chain_head_slot) & _WORD64
    if slots_behind < MAX_SLOTS_BEHIND:
        return PraosFetchMode.FetchModeDeadline
    return PraosFetchMode.FetchModeBulkSync


def read_fetch_mode_default(
    genesis_mode: bool,
    current_slot: int | None,
    current_chain_head_slot: int | Origin,
    bootstrap_peers_enabled: bool,
    judgement: LedgerStateJudgement,
) -> FetchMode:
    """``readFetchModeDefault``, as one read of its inputs.

    ``genesis_mode`` is ``consensusMode == GenesisMode``
    (:class:`vibe.cardano.node.configuration.ConsensusMode`); the node runs
    Praos mode.

    Haskell: ``readFetchModeDefault`` (CI:86-129).
    """
    return mk_read_fetch_mode(
        genesis_mode,
        lambda: judgement,
        lambda: praos_fetch_mode(
            requires_bootstrap_peers(bootstrap_peers_enabled, judgement),
            current_slot,
            current_chain_head_slot,
        ),
    )
