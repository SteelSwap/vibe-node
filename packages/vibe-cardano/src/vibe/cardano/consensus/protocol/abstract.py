"""The abstract consensus protocol: contract for ``Ouroboros.Consensus.Protocol.Abstract``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). It holds the
``ConsensusProtocol`` class (as a ``typing.Protocol``), the chain-order
machinery (``ChainOrder``, ``SelectView``, ``ShouldSwitch``, ``Comparing``) and
``SecurityParam``. Praos is the only instance vibe implements
(:mod:`vibe.cardano.consensus.protocol.praos`); TPraos validation is
DEFER-LOW (plan module 3.18).

Haskell sources (ouroboros-consensus 5.5.0.0, cardano-node 11.2.4), ``A`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Protocol/Abstract.hs.

Python representation: Haskell's associated type families (``ChainDepState p``,
``LedgerView p``, ``ValidateView p``, ``CanBeLeader p``, ``IsLeader p``,
``ValidationErr p``, ``TiebreakerView p``) are PEP 695 type parameters.
``Ordering`` is an ``int``: ``-1`` = ``LT``, ``0`` = ``EQ``, ``1`` = ``GT``.
``Except e a`` is "return ``a`` or raise ``e``".

Not mirrored, with the reason:

* ``SimpleChainOrder`` and ``NoTiebreaker`` (A:293-314): used only by protocols
  without a tiebreaker (Byron's PBFT, test protocols). Byron is DEFER-LOW.
* ``ChainDepStateSupportsPeras`` (A:319-334): Peras is NEW (plan §7.2).

Type-only imports: ``WithOrigin``, ``BlockNo`` (m7.7.0 ``network.block``).

Chain order implemented by plan module 3.5 (``m7.3.5-praos-chain-order``),
checked against Haskell's own answers in
tests/conformance/vectors/consensus/chain-order/ (README of
infra/ledger-oracle, "Consensus traces").
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from vibe.cardano.network.block import BlockNo, WithOrigin

__haskell_api__ = "Ouroboros.Consensus.Protocol.Abstract"

__all__ = [
    "ChainOrder",
    "Comparing",
    "ConsensusProtocol",
    "Longer",
    "SecurityParam",
    "SelectView",
    "SelectViewReasonForSwitch",
    "SelectViewTiebreak",
    "ShouldNotSwitch",
    "ShouldSwitch",
    "ShouldSwitchOutcome",
    "TranslateProto",
    "compare_select_view",
    "prefer_candidate_select_view",
    "should_switch",
    "should_switch_to_maybe",
]


# ---------------------------------------------------------------------------
# Security parameter
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SecurityParam:
    """The security parameter ``k``: the maximum number of blocks we can roll back.

    Haskell: ``Ouroboros.Consensus.Config.SecurityParam.SecurityParam``
    (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Config/SecurityParam.hs:38-40),
    re-exported by the export list of the ``module Ouroboros.Consensus.Protocol.Abstract``
    header (A:14-40).

    Attributes:
        max_rollbacks: ``maxRollbacks``: a non-zero ``Word64``.
    """

    max_rollbacks: int


# ---------------------------------------------------------------------------
# The ConsensusProtocol class
# ---------------------------------------------------------------------------


class ConsensusProtocol[
    Cfg,
    ChainDepState,
    TickedChainDepState,
    LedgerView,
    ValidateView,
    CanBeLeader,
    IsLeader,
](Protocol):
    """The static interface of a consensus protocol.

    Haskell: ``class ConsensusProtocol p`` (A:71-210). ``Cfg`` is
    ``ConsensusConfig p`` (A:65), ``TickedChainDepState`` is
    ``Ticked (ChainDepState p)``. ``update_chain_dep_state`` raises the
    protocol's ``ValidationErr p``.
    """

    def check_is_leader(
        self, cfg: Cfg, can_be_leader: CanBeLeader, slot: int, ticked: TickedChainDepState
    ) -> IsLeader | None:
        """Check if a node is the leader of ``slot``.

        Haskell: ``checkIsLeader`` (A:161-167).
        """
        ...

    def tick_chain_dep_state(
        self, cfg: Cfg, ledger_view: LedgerView, slot: int, state: ChainDepState
    ) -> TickedChainDepState:
        """Apply the passage of time (epoch changes) to the chain-dependent state.

        Haskell: ``tickChainDepState`` (A:174-179).
        """
        ...

    def update_chain_dep_state(
        self, cfg: Cfg, view: ValidateView, slot: int, ticked: TickedChainDepState
    ) -> ChainDepState:
        """Validate a header and apply it to the ticked state; raises ``ValidationErr p``.

        Haskell: ``updateChainDepState`` (A:182-188).
        """
        ...

    def reupdate_chain_dep_state(
        self, cfg: Cfg, view: ValidateView, slot: int, ticked: TickedChainDepState
    ) -> ChainDepState:
        """Re-apply a header already validated against this exact state (no checks).

        Haskell: ``reupdateChainDepState`` (A:201-207).
        """
        ...

    def protocol_security_param(self, cfg: Cfg) -> SecurityParam:
        """The protocol's security parameter.

        Haskell: ``protocolSecurityParam`` (A:210).
        """
        ...


class TranslateProto[LedgerViewFrom, LedgerViewTo, StateFrom, StateTo](Protocol):
    """Translate a protocol's ledger view and chain-dependent state to the next protocol.

    Haskell: ``class TranslateProto protoFrom protoTo`` (A:213-224). The Praos
    instance (``TPraos`` → ``Praos``) is in
    :mod:`vibe.cardano.consensus.protocol.praos` (plan module 3.15).
    """

    def translate_ledger_view(self, view: LedgerViewFrom) -> LedgerViewTo:
        """Haskell: ``translateLedgerView`` (A:215-216)."""
        ...

    def translate_chain_dep_state(self, state: StateFrom) -> StateTo:
        """Haskell: ``translateChainDepState`` (A:218-219)."""
        ...


# ---------------------------------------------------------------------------
# Chain order
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Comparing[A]:
    """The two values that were compared to decide a switch.

    Haskell: ``data Comparing a = Comparing {compareToThat, compareThis}`` (A:280-281).

    Attributes:
        compare_to_that: ``compareToThat``: our value.
        compare_this: ``compareThis``: the candidate's value.
    """

    compare_to_that: A
    compare_this: A


@dataclass(frozen=True, slots=True)
class ShouldNotSwitch:
    """Keep our chain; ``ordering`` says how ours compares with the candidate.

    Haskell: constructor ``ShouldNotSwitch Ordering`` of ``ShouldSwitch`` (A:278).
    """

    ordering: int


@dataclass(frozen=True, slots=True)
class ShouldSwitch[R]:
    """Switch to the candidate, for ``reason``.

    Haskell: constructor ``ShouldSwitch reason`` of ``ShouldSwitch`` (A:278).
    """

    reason: R


type ShouldSwitchOutcome[R] = ShouldNotSwitch | ShouldSwitch[R]
"""Haskell: ``data ShouldSwitch reason = ShouldNotSwitch Ordering | ShouldSwitch reason`` (A:278).

The type and one of its constructors share the name in Haskell; in Python the
constructor keeps the name and the sum type is ``ShouldSwitchOutcome``.
"""


def should_switch(outcome: ShouldSwitchOutcome[object]) -> bool:
    """Whether the outcome says to switch.

    Haskell: ``shouldSwitch`` (A:283-285).
    """
    return isinstance(outcome, ShouldSwitch)


def should_switch_to_maybe[R](outcome: ShouldSwitchOutcome[R]) -> R | None:
    """The reason to switch, if any.

    Haskell: ``shouldSwitchToMaybe`` (A:287-289).
    """
    return outcome.reason if isinstance(outcome, ShouldSwitch) else None


class ChainOrder[SV, Cfg, Reason](Protocol):
    """A chain order on select views: a total ``Ord`` plus ``preferCandidate``.

    Haskell: ``class Ord sv => ChainOrder sv`` (A:240-276), with
    ``ChainOrderConfig sv`` = ``Cfg`` and ``ReasonForSwitch sv`` = ``Reason``.
    The two are used for different things, exactly as in Haskell. The total
    ``Ord`` (for select views :func:`compare_select_view`) only sorts candidates
    for prioritisation (ChainSel's ``sortCandidates``, BlockFetch's
    ``compareCandidateChains`` via ``compareAnchoredFragments``).
    Whether to switch is decided by ``preferCandidate``, which must never be
    replaced by the ``Ord``: Praos with the restricted VRF tiebreaker is
    deliberately not transitive (the ``ChainOrder (PraosTiebreakerView c)`` instance and its
    Haddock note,
    vendor/ouroboros-consensus/ouroboros-consensus-protocol/src/ouroboros-consensus-protocol/Ouroboros/Consensus/Protocol/Praos/Common.hs:187-270).
    """

    def prefer_candidate(self, cfg: Cfg, ours: SV, cand: SV) -> ShouldSwitchOutcome[Reason]:
        """Should we switch from ``ours`` to ``cand``?

        Haskell: ``preferCandidate`` (A:270-276).
        """
        ...


@dataclass(frozen=True, slots=True)
class SelectView[TV]:
    """The chain-selection view of a header: block number, then the tiebreaker.

    Haskell: ``data SelectView p = SelectView {svBlockNo, svTiebreakerView}``
    (A:347-350); ``Ord`` compares ``svBlockNo`` then the tiebreaker (A:359-364).

    Attributes:
        sv_block_no: ``svBlockNo``.
        sv_tiebreaker_view: ``svTiebreakerView`` (``TiebreakerView p``; for Praos
            a ``PraosTiebreakerView``).
    """

    sv_block_no: int
    sv_tiebreaker_view: TV


@dataclass(frozen=True, slots=True)
class Longer:
    """The candidate is longer.

    Haskell: constructor ``Longer (Comparing (WithOrigin BlockNo))`` of
    ``SelectViewReasonForSwitch`` (A:367).
    """

    comparing: Comparing[WithOrigin[BlockNo]]


@dataclass(frozen=True, slots=True)
class SelectViewTiebreak[R]:
    """Equal length; the tiebreaker prefers the candidate.

    Haskell: constructor ``SelectViewTiebreak (ReasonForSwitch (TiebreakerView p))``
    of ``SelectViewReasonForSwitch`` (A:368).
    """

    reason: R


def compare_select_view[TV](
    compare_tiebreaker: Callable[[TV, TV], int], a: SelectView[TV], b: SelectView[TV]
) -> int:
    """The total order on select views: ``svBlockNo`` first, then the tiebreaker's ``Ord``.

    For Praos ``compare_tiebreaker`` is
    :func:`vibe.cardano.consensus.protocol.praos_common.compare_tiebreaker_views`
    (``comparePraos UnrestrictedVRFTiebreaker``). Used to sort candidates, never
    to decide a switch (see :class:`ChainOrder`).

    Haskell: ``instance Ord (TiebreakerView p) => Ord (SelectView p)``, ``compare`` (A:358-363).
    """
    if a.sv_block_no != b.sv_block_no:
        return -1 if a.sv_block_no < b.sv_block_no else 1
    return compare_tiebreaker(a.sv_tiebreaker_view, b.sv_tiebreaker_view)


type SelectViewReasonForSwitch[R] = Longer | SelectViewTiebreak[R]
"""Haskell: ``data SelectViewReasonForSwitch p`` (A:366-368)."""


def prefer_candidate_select_view[TV, Cfg, R](
    tiebreaker_order: ChainOrder[TV, Cfg, R],
    cfg: Cfg,
    ours: SelectView[TV],
    cand: SelectView[TV],
) -> ShouldSwitchOutcome[SelectViewReasonForSwitch[R]]:
    """Longer chain first; on equal block numbers, defer to the tiebreaker's order.

    Haskell: ``instance ChainOrder (TiebreakerView p) => ChainOrder (SelectView p)``,
    ``preferCandidate`` (A:376-385).
    """
    if ours.sv_block_no < cand.sv_block_no:
        return ShouldSwitch(Longer(Comparing(ours.sv_block_no, cand.sv_block_no)))
    if ours.sv_block_no > cand.sv_block_no:
        return ShouldNotSwitch(1)
    outcome = tiebreaker_order.prefer_candidate(
        cfg, ours.sv_tiebreaker_view, cand.sv_tiebreaker_view
    )
    if isinstance(outcome, ShouldSwitch):
        return ShouldSwitch(SelectViewTiebreak(outcome.reason))
    return outcome
