"""What the block-fetch logic needs from consensus: the BlockFetchConsensusInterface record.

Contract module (M7 rework plan §2.2, owner m7.7.0). The block-fetch decision
loop (m7.7.10) and clients (m7.7.9) read candidate chains, the current chain
and the fetch mode through this interface, and hand fetched blocks back
through ``mk_add_fetched_block``. Consensus builds it in
``Ouroboros.Consensus.MiniProtocol.BlockFetch.ClientInterface.mkBlockFetchConsensusInterface``
(m7.7.12 wires it). ``WithFingerprint`` and ``ChainSelStarvation`` are also
the ChainDB contract's types (``getIsInvalidBlock``, ``getChainSelStarvation``).

Haskell: ``Ouroboros.Network.BlockFetch.ConsensusInterface``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/BlockFetch/ConsensusInterface.hs).

STM reads (``STM m x``) are synchronous methods returning a consistent
snapshot; monadic actions (``m ()``) are coroutines.

Two pieces of ``mkBlockFetchConsensusInterface``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs,
``CI`` below) are implemented here for the fetch decision (m7.7.10):
:class:`PraosChainComparison` (``readChainComparison``, CI:235-293) and
:func:`read_fetch_mode_default` (``readFetchModeDefault``, CI:86-129, over
``mkReadFetchMode``, cardano-diffusion/api/lib/Cardano/Network/FetchMode.hs:19-32).
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Generic, NewType, Protocol, TypeVar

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
from vibe.cardano.network.block import MaxSlotNo, Origin, PointOrOrigin

__haskell_api__ = "Ouroboros.Network.BlockFetch.ConsensusInterface"

__all__ = [
    "GENESIS_FETCH_MODE",
    "BlockFetchConsensusInterface",
    "ChainComparison",
    "ChainSelStarvation",
    "ChainSelStarvationEndedAt",
    "ChainSelStarvationOngoing",
    "FetchMode",
    "Fingerprint",
    "GenesisFetchMode",
    "LedgerStateJudgement",
    "PraosChainComparison",
    "PraosFetchMode",
    "WithFingerprint",
    "initial_with_fingerprint",
    "mk_read_fetch_mode",
    "praos_fetch_mode",
    "read_fetch_mode_default",
    "requires_bootstrap_peers",
]

A = TypeVar("A")
Peer = TypeVar("Peer")
Header = TypeVar("Header")
Block = TypeVar("Block")
MatchedBlock = TypeVar("MatchedBlock")
H_contra = TypeVar("H_contra", contravariant=True)
SV = TypeVar("SV")
Cfg = TypeVar("Cfg")
Reason = TypeVar("Reason")


# ---------------------------------------------------------------------------
# Fetch mode
# ---------------------------------------------------------------------------


class PraosFetchMode(enum.Enum):
    """Praos fetch policy: bulk sync (throughput) or deadline (latency).

    Haskell: ``PraosFetchMode`` (ConsensusInterface.hs:34-55).
    """

    FetchModeBulkSync = "FetchModeBulkSync"
    FetchModeDeadline = "FetchModeDeadline"


class GenesisFetchMode:
    """``GenesisFetchMode``: Ouroboros Genesis syncing. A singleton.

    Genesis is NEW (not built in the repair); the constructor exists so the
    type matches Haskell's.

    Haskell: ``FetchMode`` (ConsensusInterface.hs:57-59).
    """

    __slots__ = ()
    _instance: GenesisFetchMode | None = None

    def __new__(cls) -> GenesisFetchMode:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "GenesisFetchMode"


#: The ``GenesisFetchMode`` singleton.
GENESIS_FETCH_MODE = GenesisFetchMode()

#: Haskell ``FetchMode = GenesisFetchMode | PraosFetchMode PraosFetchMode``:
#: a :class:`PraosFetchMode` member stands for ``PraosFetchMode m``.
type FetchMode = GenesisFetchMode | PraosFetchMode


# ---------------------------------------------------------------------------
# ChainSel starvation
# ---------------------------------------------------------------------------


class ChainSelStarvationOngoing:
    """``ChainSelStarvationOngoing``: ChainSel is starved now. A singleton.

    Haskell: ``ChainSelStarvation`` (ConsensusInterface.hs:149-157).
    """

    __slots__ = ()
    _instance: ChainSelStarvationOngoing | None = None

    def __new__(cls) -> ChainSelStarvationOngoing:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "ChainSelStarvationOngoing"


@dataclasses.dataclass(frozen=True, slots=True)
class ChainSelStarvationEndedAt:
    """``ChainSelStarvationEndedAt !Time``: starvation ended at a monotonic time.

    Haskell: ``ChainSelStarvation`` (ConsensusInterface.hs:149-157).

    Attributes:
        time: ``Control.Monad.Class.MonadTime.SI.Time``, monotonic seconds.
    """

    time: float


#: Haskell ``ChainSelStarvation``.
type ChainSelStarvation = ChainSelStarvationOngoing | ChainSelStarvationEndedAt


# ---------------------------------------------------------------------------
# Fingerprints
# ---------------------------------------------------------------------------

#: Haskell: ``newtype Fingerprint = Fingerprint Word64`` (ConsensusInterface.hs:194-199).
Fingerprint = NewType("Fingerprint", int)


@dataclasses.dataclass(frozen=True, slots=True)
class WithFingerprint(Generic[A]):
    """A value with a fingerprint that changes whenever the value does.

    Haskell: ``WithFingerprint`` (ConsensusInterface.hs:201-207).

    Attributes:
        forget_fingerprint: ``forgetFingerprint``, the value.
        get_fingerprint: ``getFingerprint``.
    """

    forget_fingerprint: A
    get_fingerprint: Fingerprint


def initial_with_fingerprint(a: A) -> WithFingerprint[A]:
    """Attach fingerprint 0 (bump it, e.g. ``+ 1``, on every change).

    Haskell: ``initialWithFingerprint`` (ConsensusInterface.hs:209-213).
    """
    return WithFingerprint(forget_fingerprint=a, get_fingerprint=Fingerprint(0))


# ---------------------------------------------------------------------------
# Chain comparison
# ---------------------------------------------------------------------------


class ChainComparison(Protocol[H_contra]):
    """How block fetch compares candidate chains (Praos: ``comparePraos``).

    Haskell: ``ChainComparison`` record (ConsensusInterface.hs:160-188).
    """

    def plausible_candidate_chain(
        self, current: AnchoredFragment[H_contra], candidate: AnchoredFragment[H_contra]
    ) -> bool:
        """``plausibleCandidateChain``: could ``candidate`` be preferred to ``current``?"""
        ...

    def compare_candidate_chains(
        self, a: AnchoredFragment[H_contra], b: AnchoredFragment[H_contra]
    ) -> int:
        """``compareCandidateChains``: Haskell ``Ordering`` as ``-1`` (LT), ``0`` (EQ), ``1`` (GT).

        Precondition: the two fragments intersect.
        """
        ...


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


class LedgerStateJudgement(enum.Enum):
    """Whether the node is caught up or fell too far behind.

    Haskell: ``data LedgerStateJudgement = YoungEnough | TooOld``
    (cardano-diffusion/api/lib/Cardano/Network/LedgerStateJudgement.hs:10-12).
    """

    YOUNG_ENOUGH = "YoungEnough"
    TOO_OLD = "TooOld"


def requires_bootstrap_peers(
    bootstrap_peers_enabled: bool, judgement: LedgerStateJudgement
) -> bool:
    """``TooOld`` with bootstrap peers enabled; never when ``YoungEnough``.

    ``bootstrap_peers_enabled`` is ``isBootstrapPeersEnabled ubp``
    (``UseBootstrapPeers``, not ``DontUseBootstrapPeers``).

    Haskell: ``requiresBootstrapPeers`` and ``isBootstrapPeersEnabled``
    (cardano-diffusion/api/lib/Cardano/Network/PeerSelection/Bootstrap.hs:31-46).
    """
    if judgement is LedgerStateJudgement.YOUNG_ENOUGH:
        return False
    return bootstrap_peers_enabled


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


def mk_read_fetch_mode(
    genesis_mode: bool,
    judgement: Callable[[], LedgerStateJudgement],
    praos_mode: Callable[[], PraosFetchMode],
) -> FetchMode:
    """Branch on the consensus mode.

    Genesis mode: ``YoungEnough`` gives ``PraosFetchMode FetchModeDeadline``
    and ``TooOld`` gives ``GenesisFetchMode``. Praos mode: ``PraosFetchMode``
    of the Praos rule (only then is it evaluated).

    Haskell: ``mkReadFetchMode`` (cardano-diffusion/api/lib/Cardano/Network/FetchMode.hs:19-32).
    """
    if genesis_mode:
        if judgement() is LedgerStateJudgement.YOUNG_ENOUGH:
            return PraosFetchMode.FetchModeDeadline
        return GENESIS_FETCH_MODE
    return praos_mode()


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


# ---------------------------------------------------------------------------
# The interface record
# ---------------------------------------------------------------------------


class BlockFetchConsensusInterface(Protocol[Peer, Header, Block, MatchedBlock]):
    """The consensus functionality the block-fetch logic requires.

    One method per field of Haskell's record, in the same order.

    Haskell: ``BlockFetchConsensusInterface peer header block matchedBlock m``
    (ConsensusInterface.hs:61-146).
    """

    def read_candidate_chains(self) -> Mapping[Peer, AnchoredFragment[Header]]:
        """``readCandidateChains``: each peer's validated candidate K-suffix."""
        ...

    def read_current_chain(self) -> AnchoredFragment[Header]:
        """``readCurrentChain``: the K-suffix of our current chain."""
        ...

    def read_fetch_mode(self) -> FetchMode:
        """``readFetchMode``: deadline near the wall-clock tip, else bulk sync."""
        ...

    def read_fetched_blocks(self) -> Callable[[PointOrOrigin], bool]:
        """``readFetchedBlocks``: has this block (within the last K) been fetched?"""
        ...

    def mk_add_fetched_block(self) -> Callable[[PointOrOrigin, MatchedBlock], Awaitable[None]]:
        """``mkAddFetchedBlock``: allocate the per-client ``addFetchedBlock``.

        Once ``addFetchedBlock`` completes, ``read_fetched_blocks`` must
        report the block.
        """
        ...

    def read_fetched_max_slot_no(self) -> MaxSlotNo:
        """``readFetchedMaxSlotNo``: the highest stored or downloaded slot."""
        ...

    def read_chain_comparison(self) -> WithFingerprint[ChainComparison[Header]]:
        """``readChainComparison``."""
        ...

    def block_fetch_size(self, header: Header) -> int:
        """``blockFetchSize``: expected block size in bytes (``SizeInBytes``)."""
        ...

    def block_matches_header(self, header: Header, block: Block) -> MatchedBlock | None:
        """``blockMatchesHeader``: validate the body against its header.

        ``None`` means the peer sent the wrong block (``BlockFetchProtocolFailure``).
        """
        ...

    def header_forge_utc_time(self, header: Header) -> datetime:
        """``headerForgeUTCTime``: when the header's block was forged (UTC)."""
        ...

    def read_chain_sel_starvation(self) -> ChainSelStarvation:
        """``readChainSelStarvation``."""
        ...

    async def demote_chain_sync_jumping_dynamo(self, peer: Peer) -> None:
        """``demoteChainSyncJumpingDynamo``: Genesis CSJ only; a no-op under Praos."""
        ...
