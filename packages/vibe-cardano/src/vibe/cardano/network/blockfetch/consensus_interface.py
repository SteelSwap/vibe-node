"""What the block-fetch logic needs from consensus: the BlockFetchConsensusInterface record.

Contract module (M7 rework plan §2.2, owner m7.7.0). The block-fetch decision
loop (m7.7.10) and clients (m7.7.9) read candidate chains, the current chain
and the fetch mode through this interface, and hand fetched blocks back
through ``mk_add_fetched_block``. Consensus builds it in
``Ouroboros.Consensus.MiniProtocol.BlockFetch.ClientInterface.mkBlockFetchConsensusInterface``
(the decision loop that reads it is m7.7.12a; the node's binding is m7.7.12). ``WithFingerprint`` and ``ChainSelStarvation`` are also
the ChainDB contract's types (``getIsInvalidBlock``, ``getChainSelStarvation``).

Haskell: ``Ouroboros.Network.BlockFetch.ConsensusInterface``
(vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/BlockFetch/ConsensusInterface.hs).

STM reads (``STM m x``) are synchronous methods that take the running
``vibe.core.stm.Transaction`` as ``tx`` and read inside it, so the block-fetch
decision loop composes them into its one blocking transaction
(``readStateVariables``) and wakes when a ``TVar`` they read changes. The
parameter is typed ``Any``: a contract imports only the standard library and
other contracts. Monadic actions (``m ()``) are coroutines.

Three cardano-diffusion api pieces that the fetch mode reads are here too
(m7.7.10): :class:`LedgerStateJudgement`, :func:`requires_bootstrap_peers` and
:func:`mk_read_fetch_mode`. They use only the standard library. The
consensus side of ``mkBlockFetchConsensusInterface`` (``readChainComparison``
and ``readFetchModeDefault``) is an implementation, not a contract:
:mod:`vibe.cardano.consensus.miniprotocol.blockfetch.client_interface`.
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from typing import Any, Generic, NewType, Protocol, TypeVar

from vibe.cardano.network.anchored_fragment import AnchoredFragment
from vibe.cardano.network.block import MaxSlotNo, PointOrOrigin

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
    "PraosFetchMode",
    "WithFingerprint",
    "initial_with_fingerprint",
    "mk_read_fetch_mode",
    "requires_bootstrap_peers",
]

A = TypeVar("A")
Peer = TypeVar("Peer")
Header = TypeVar("Header")
Block = TypeVar("Block")
MatchedBlock = TypeVar("MatchedBlock")
H_contra = TypeVar("H_contra", contravariant=True)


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


# ---------------------------------------------------------------------------
# The interface record
# ---------------------------------------------------------------------------


class BlockFetchConsensusInterface(Protocol[Peer, Header, Block, MatchedBlock]):
    """The consensus functionality the block-fetch logic requires.

    One method per field of Haskell's record, in the same order.

    Haskell: ``BlockFetchConsensusInterface peer header block matchedBlock m``
    (ConsensusInterface.hs:61-146).
    """

    def read_candidate_chains(self, tx: Any) -> Mapping[Peer, AnchoredFragment[Header]]:
        """``readCandidateChains``: each peer's validated candidate K-suffix."""
        ...

    def read_current_chain(self, tx: Any) -> AnchoredFragment[Header]:
        """``readCurrentChain``: the K-suffix of our current chain."""
        ...

    def read_fetch_mode(self, tx: Any) -> FetchMode:
        """``readFetchMode``: deadline near the wall-clock tip, else bulk sync."""
        ...

    def read_fetched_blocks(self, tx: Any) -> Callable[[PointOrOrigin], bool]:
        """``readFetchedBlocks``: has this block (within the last K) been fetched?"""
        ...

    def mk_add_fetched_block(
        self, tx: Any
    ) -> Callable[[PointOrOrigin, MatchedBlock], Awaitable[None]]:
        """``mkAddFetchedBlock``: allocate the per-client ``addFetchedBlock``.

        Once ``addFetchedBlock`` completes, ``read_fetched_blocks`` must
        report the block.
        """
        ...

    def read_fetched_max_slot_no(self, tx: Any) -> MaxSlotNo:
        """``readFetchedMaxSlotNo``: the highest stored or downloaded slot."""
        ...

    def read_chain_comparison(self, tx: Any) -> WithFingerprint[ChainComparison[Header]]:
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

    def read_chain_sel_starvation(self, tx: Any) -> ChainSelStarvation:
        """``readChainSelStarvation``."""
        ...

    async def demote_chain_sync_jumping_dynamo(self, peer: Peer) -> None:
        """``demoteChainSyncJumpingDynamo``: Genesis CSJ only; a no-op under Praos."""
        ...
