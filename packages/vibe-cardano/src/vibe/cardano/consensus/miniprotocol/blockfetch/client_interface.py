"""The consensus side of the block-fetch consensus interface.

Haskell: ``Ouroboros.Consensus.MiniProtocol.BlockFetch.ClientInterface``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/MiniProtocol/BlockFetch/ClientInterface.hs,
``CI`` below), ouroboros-consensus 88ae3dbc. Pieces of
``mkBlockFetchConsensusInterface`` ported so far:

* for the fetch decision (m7.7.10): :class:`PraosChainComparison`
  (``readChainComparison``, CI:235-293) and :func:`read_fetch_mode_default`
  (``readFetchModeDefault``, CI:86-129, over ``mkReadFetchMode``);
* for the fetch client (m7.7.9b): :func:`block_matches_header` over
  ``HeaderWithTime`` (CI:161-164), :func:`block_fetch_size` (the node's
  ``blockFetchSize = estimateBlockSize``, Node.hs:977, applied to
  ``hwtHeader`` as at CI:159) with :func:`estimate_block_size`, the hard
  fork block value :class:`HardForkBlock` the client decodes, and the type
  of ``mkAddFetchedBlock`` (:data:`AddFetchedBlock`, CI:178-222).

The rest of the record is m7.7.12b's (VNODE-567): the block-fetch
:class:`BlockFetchChainDbView` and :func:`default_chain_db_view` (CI:63-84),
and :func:`mk_block_fetch_consensus_interface` (CI:131-303), whose
``mkAddFetchedBlock`` hands each fetched block to ``addBlockAsync`` with a
punishment that kills the fetching thread (``mkPunishThisThread``). The node
kernel builds it in :mod:`vibe.cardano.node.kernel_fetch`; the node runs it
from the m7.7.12c cutover.

This is an implementation module: it builds values of the contract types in
:mod:`vibe.cardano.network.blockfetch.consensus_interface` and may import
implementation modules (:mod:`vibe.cardano.consensus.util.anchored_fragment`).
"""

from __future__ import annotations

import dataclasses
import enum
from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime
from types import MappingProxyType
from typing import Any, Generic, TypeVar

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
from vibe.cardano.network.block import HeaderFields, MaxSlotNo, Origin, Point, PointOrOrigin
from vibe.cardano.network.blockfetch.consensus_interface import (
    ChainComparison,
    ChainSelStarvation,
    FetchMode,
    LedgerStateJudgement,
    PraosFetchMode,
    WithFingerprint,
    initial_with_fingerprint,
    mk_read_fetch_mode,
    requires_bootstrap_peers,
)
from vibe.cardano.network.chainsync_client_state import (
    ChainSyncClientHandleCollection,
    Disengaged,
    view_chain_sync_state,
)
from vibe.cardano.storage.chain_db.api import (
    InvalidBlockPunishment,
    Invalidity,
    branch,
    mk_punish_this_thread,
)
from vibe.core.stm import Transaction, atomically

__all__ = [
    "EMPTY_PERAS_WEIGHT_SNAPSHOT",
    "MAX_SLOTS_BEHIND",
    "AddFetchedBlock",
    "BlockFetchChainDbView",
    "BlockFetchConsensusInterfaceImpl",
    "DiffusionPipeliningSupport",
    "HardForkBlock",
    "PipeliningPunishment",
    "PraosChainComparison",
    "block_fetch_size",
    "block_matches_header",
    "default_chain_db_view",
    "estimate_block_size",
    "hard_fork_block",
    "mk_block_fetch_consensus_interface",
    "praos_fetch_mode",
    "punish_this_thread",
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


# ---------------------------------------------------------------------------
# The fetch client's half: blockMatchesHeader, blockFetchSize, addFetchedBlock
# ---------------------------------------------------------------------------

_WORD32 = 0xFFFFFFFF


@dataclasses.dataclass(frozen=True, slots=True)
class HardForkBlock:
    """A block of one era, as block fetch decodes it: ``HardForkBlock (OneEraBlock xs)``.

    ``block`` is the era's consensus block: for Byron the ``ByronBlock``
    (a main block or an EBB) that Byron's decoders build
    (:func:`vibe.cardano.consensus.byron.serialisation.decode_byron_regular_block`
    / ``decode_byron_boundary_block``, ``mkByronBlock``, m7.2.13a); for the
    Shelley-based eras the
    ``ShelleyBlock`` that ``mk_shelley_block`` builds from the ledger
    ``Block``, as the era's ``decCBOR`` does (``fmap mkShelleyBlock``).
    :func:`hard_fork_block` builds it when the block is decoded: Haskell's
    decoder builds the transactions with their validity flags while it
    decodes (``StrictSeq.forceToStrict`` over ``alignedValidFlags`` inside
    the ``Annotator``, cardano-ledger
    ``eras/alonzo/impl/src/Cardano/Ledger/Alonzo/BlockBody/Internal.hs:233-252``),
    so a body whose IsValid indices are not strictly ascending fails the
    decode (an ``ErrorCall``, measured by the blockfetch-client-traces
    exporter on such a block), and ``mk_shelley_block`` raises
    ``AlignedValidFlagsError`` there too.

    Haskell: ``newtype HardForkBlock xs = HardForkBlock (OneEraBlock xs)``
    (``HardFork/Combinator/Basics.hs:128``; ``OneEraBlock xs = NS I xs``,
    ``AcrossEras.hs:196``) with ``getHeaderFields = getBlockHeaderFields``
    (``HardFork/Combinator/Block.hs:85-86``). It lives here, next to its one
    consumer, until the combinator's ``block.py`` takes it.

    Attributes:
        era_index: the ``NS`` index (``CardanoEra``).
        block: the era's consensus block (a ``ByronBlock`` or a ``ShelleyBlock``).
        envelope: the HFC envelope with the era block's original bytes, for storage.
    """

    era_index: int
    block: Any
    envelope: Any = None

    def get_header_fields(self) -> HeaderFields:
        """``getBlockHeaderFields``: the fields of ``getHeader`` of the era block.

        For a ``ByronBlock`` they are those of Byron's header (``HasHeader
        (Header ByronBlock)``, ouroboros-consensus-cardano
        ``src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs:232-238``): the
        cached ``byronBlockHash`` (the wrapped hash of the main or boundary
        header, ``mkByronBlock``, Block.hs:117-124), the cached slot (an EBB's
        is ``boundaryBlockSlot epochSlots epoch``, the first slot of its
        epoch) and the block number ``fromByronBlockNo .
        abobHdrChainDifficulty``, the chain difficulty the main or boundary
        header carries. For a ``ShelleyBlock`` the hash is the
        cached ``shelleyBlockHeaderHash`` (``getHeader``,
        Shelley/Ledger/Block.hs:211-216).
        """
        from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra

        if self.era_index == CardanoEra.BYRON:
            return self.block.get_header_fields()  # type: ignore[no-any-return]
        from vibe.cardano.consensus.shelley.block import get_header, header_block_no, header_slot

        hdr = get_header(self.block)
        return HeaderFields(
            slot=header_slot(hdr), block_no=header_block_no(hdr), hash=hdr.shelley_header_hash
        )

    def get_header(self) -> Any:
        """``getHeader``: the ``HardForkHeader`` of the era block's header, in the same era.

        The extended ledger (``applyHelper``'s ``validateHeader``), the
        era ledgers, the LedgerDB forker's tick, the ImmutableDB's
        chunk parser (``blockToTip``) and ChainSel read it. The header keeps
        the block's cached hash; a Byron block's header is Byron's
        ``getHeader`` (its size hint is the block's length plus 9).

        Haskell: ``getHeader = HardForkHeader . oneEraBlockHeader .
        getHardForkBlock`` (``HardFork/Combinator/Block.hs:58-60``).
        """
        from vibe.cardano.consensus.hardfork.cardano import chain_sel as cardano_chain_sel

        return cardano_chain_sel.get_header(self)


def hard_fork_block(era_index: int, ledger_block: Any, envelope: Any = None) -> HardForkBlock:
    """The :class:`HardForkBlock` of a decoded block of one era.

    For Byron, ``ledger_block`` is already the consensus block: Byron's
    registered disk decoders (``register_byron_codecs``) return the
    ``ByronBlock`` of ``mkByronBlock``, as Haskell's
    ``decodeByronBoundaryBlock`` / ``decodeByronRegularBlock`` do, so it is
    wrapped as it is (anything else is a ``TypeError``: no decoder hands
    one over). For the Shelley-based eras it is the ledger ``Block`` and
    ``mk_shelley_block`` builds the ``ShelleyBlock``. Raises
    ``UnsupportedEra`` for Dijkstra (no consensus block yet) and
    ``AlignedValidFlagsError`` where Haskell's decode is bottom.

    Haskell: ``decodeDiskHfcBlock`` (ouroboros-consensus-cardano
    ``src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:181-207``):
    tags 0 and 1 are ``BlockByron <$> decodeByronBoundaryBlock`` /
    ``decodeByronRegularBlock epochSlots`` (``src/byron/Ouroboros/Consensus/Byron/Ledger/Serialisation.hs:209-242``),
    tags 2 to 7 the era's ``decodeDisk``, ``fmap mkShelleyBlock`` in
    ``decodeShelleyBlock`` (``src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:320-327``).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_of_index
    from vibe.cardano.consensus.shelley.block import mk_shelley_block

    if era_of_index(era_index) == CardanoEra.BYRON:
        from vibe.cardano.consensus.byron.serialisation import ByronBlock

        if not isinstance(ledger_block, ByronBlock):
            raise TypeError(f"a Byron HardForkBlock needs a ByronBlock, not {ledger_block!r}")
        return HardForkBlock(era_index, ledger_block, envelope)
    return HardForkBlock(era_index, mk_shelley_block(ledger_block), envelope)


def block_matches_header(hwt: Any, block: Any) -> Any | None:
    """``Just b`` when the block belongs to the header, else ``Nothing`` (``None``).

    ``hwt`` is a ``HeaderWithTime`` of a ``HardForkHeader``; ``block`` a
    :class:`HardForkBlock`. The check is the hard fork combinator's
    (:func:`vibe.cardano.consensus.hardfork.combinator.block.block_matches_header`):
    the body hash only.

    Haskell: ``blockMatchesHeader`` in ``mkBlockFetchConsensusInterface`` (CI:161-164).
    """
    from vibe.cardano.consensus.hardfork.combinator.block import (
        block_matches_header as hfc_block_matches_header,
    )

    return block if hfc_block_matches_header(hwt.hwt_header, block) else None


def estimate_block_size(hdr: Any) -> int:
    """The size of the block a header announces, in bytes (``SizeInBytes``).

    The Cardano instance's ``estimateHfcBlockSize`` dispatches on the era
    (it overrides the combinator's default, which adds 2 for every era):

    * Byron: ``estimateBlockSize = byronHeaderBlockSizeHint``, with **no**
      wrapper bytes added (``encodeDiskHfcBlock`` writes a Byron block as
      Byron's own ``[0|1, block]``, whose tag is already the hard fork tag,
      and the hint already counts those bytes). The hint is the block's length
      plus ``7 + 2`` for a header taken from its block (``getHeader``), or
      the size the header's nested context carried for a header decoded
      from the wire or a database (``nest``);
    * the Shelley-based eras: ``7`` (the tag-24 CBOR-in-CBOR head) ``+ 1``
      (the list length) ``+`` the header's original size ``+`` the body
      size the header claims (``hbBodySize``), then ``+ 2`` for the era
      wrapper;

    all in ``Word32``. Dijkstra raises ``UnsupportedEra``.

    Haskell: ``estimateHfcBlockSize`` of ``SerialiseHFC (CardanoEras c)``
    (ouroboros-consensus-cardano
    ``src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/Node.hs:250-260``),
    used as ``estimateBlockSize`` of the hard fork block
    (HardFork/Combinator/Serialisation/SerialiseNodeToNode.hs:42); Byron's
    ``estimateBlockSize = byronHeaderBlockSizeHint``
    (``src/byron/Ouroboros/Consensus/Byron/Node/Serialisation.hs:79-80``;
    the hint, ``src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs:154-174``
    and ``Byron/Ledger/Serialisation.hs:112-124``);
    ``estimateBlockSizeShelley``
    (``src/shelley/Ouroboros/Consensus/Shelley/Node/Serialisation.hs:129-145``).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import CardanoEra, era_of_index

    if era_of_index(hdr.era_index) == CardanoEra.BYRON:
        return hdr.header.block_size_hint & _WORD32  # type: ignore[no-any-return]
    raw = hdr.header.shelley_header_raw
    overhead = 7 + 1
    shelley = (overhead + raw.memo.original_bytes_size() + raw.body.body_size) & _WORD32
    return (shelley + 2) & _WORD32


def block_fetch_size(hwt: Any) -> int:
    """``blockFetchSize . hwtHeader`` with the node's ``blockFetchSize = estimateBlockSize``.

    Haskell: CI:159; ``Ouroboros.Consensus.Node`` (ouroboros-consensus-diffusion
    ``Ouroboros/Consensus/Node.hs:977``).
    """
    return estimate_block_size(hwt.hwt_header)


#: ``addFetchedBlock :: Point blk -> blk -> m ()``: what ``mkAddFetchedBlock``
#: (CI:178-222) allocates per client. It hands the block to
#: ``ChainDB.addBlockAsync`` with the diffusion-pipelining punishment and does
#: not wait for chain selection. Bound by m7.7.12.
type AddFetchedBlock = Callable[[Point, Any], Awaitable[None]]


# ---------------------------------------------------------------------------
# The block-fetch ChainDbView (CI:63-84)
# ---------------------------------------------------------------------------

#: The empty ``PerasWeightSnapshot`` with its initial fingerprint: what
#: ``getPerasWeightSnapshot`` always returns at 11.2.4, where no Peras
#: certificate is ever added (``isEmptyPerasWeightSnapshot`` holds; see
#: :mod:`vibe.cardano.consensus.util.anchored_fragment`). The ChainDB
#: contract has no Peras fields (they are NEW, plan §7.2).
EMPTY_PERAS_WEIGHT_SNAPSHOT: WithFingerprint[Mapping[Any, int]] = initial_with_fingerprint(
    MappingProxyType({})
)


@dataclasses.dataclass(frozen=True, slots=True)
class BlockFetchChainDbView:
    """What block fetch reads from, and hands to, the ChainDB.

    Each ``STM m`` field takes the running :class:`~vibe.core.stm.Transaction`
    (the interface's readers run inside the decision loop's transaction);
    ``add_block_async`` is a coroutine function (``m``). Named apart from
    the chain-sync client's own ``ChainDbView``
    (:class:`vibe.cardano.network.chainsync_client.ChainDbView`, C:175-185).

    Haskell: ``data ChainDbView m blk`` (CI:63-72).

    Attributes:
        get_current_chain: ``getCurrentChain``.
        get_current_chain_with_time: ``getCurrentChainWithTime``.
        get_is_fetched: ``getIsFetched``.
        get_max_slot_no: ``getMaxSlotNo``.
        add_block_async: ``addBlockAsync``: ``(punishment, blk)`` to an ``AddBlockPromise``.
        get_chain_sel_starvation: ``getChainSelStarvation``.
        get_peras_weight_snapshot: ``getPerasWeightSnapshot``.
    """

    get_current_chain: Callable[[Transaction], AnchoredFragment[Any]]
    get_current_chain_with_time: Callable[[Transaction], AnchoredFragment[Any]]
    get_is_fetched: Callable[[Transaction], Callable[[PointOrOrigin], bool]]
    get_max_slot_no: Callable[[Transaction], MaxSlotNo]
    add_block_async: Callable[[InvalidBlockPunishment, Any], Awaitable[Any]]
    get_chain_sel_starvation: Callable[[Transaction], ChainSelStarvation]
    get_peras_weight_snapshot: Callable[[Transaction], WithFingerprint[Any]] = lambda _tx: (
        EMPTY_PERAS_WEIGHT_SNAPSHOT
    )


def default_chain_db_view(chain_db: Any) -> BlockFetchChainDbView:
    """The view of a :class:`vibe.cardano.storage.chain_db.api.ChainDB`.

    The three ``cdbChain`` readers (``getCurrentChain``,
    ``getCurrentChainWithTime``, ``getMaxSlotNo``) take the decision loop's
    transaction: since m7.6.9c ``cdbChain`` is a ``vibe.core.stm`` ``TVar``,
    so a new selection on the ported ChainDB wakes the loop at its commit, as
    Haskell's ``STM`` readers do. ``getIsFetched`` and
    ``getChainSelStarvation`` take none (lock-guarded snapshots) and are
    called inside the transaction as they are. The contract has no
    ``getPerasWeightSnapshot``: it is the empty snapshot.

    Haskell: ``defaultChainDbView`` (CI:74-84).
    """
    return BlockFetchChainDbView(
        get_current_chain=lambda tx: chain_db.get_current_chain(tx),
        get_current_chain_with_time=lambda tx: chain_db.get_current_chain_with_time(tx),
        get_is_fetched=lambda _tx: chain_db.get_is_fetched(),
        get_max_slot_no=lambda tx: chain_db.get_max_slot_no(tx),
        add_block_async=chain_db.add_block_async,
        get_chain_sel_starvation=lambda _tx: chain_db.get_chain_sel_starvation(),
    )


# ---------------------------------------------------------------------------
# mkBlockFetchConsensusInterface (CI:131-303)
# ---------------------------------------------------------------------------


class DiffusionPipeliningSupport(enum.Enum):
    """Whether the node pipelines block diffusion (the 11.2.4 node does: ``On``).

    Haskell: ``data DiffusionPipeliningSupport = DiffusionPipeliningOff |
    DiffusionPipeliningOn`` (ouroboros-consensus
    ``ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/SupportsDiffusionPipelining.hs``).
    It lives here, next to its first consumer, until that module's port takes it.
    """

    DIFFUSION_PIPELINING_OFF = "DiffusionPipeliningOff"
    DIFFUSION_PIPELINING_ON = "DiffusionPipeliningOn"


#: The allocated ``mkForDiffusionPipelining`` punishment:
#: ``BlockConfig blk -> Header blk -> InvalidBlockPunishment m ->
#: InvalidBlockPunishment m``; the same type as m7.6.9c's
#: :data:`vibe.cardano.storage.chain_db.invalid_block_punishment.ForDiffusionPipelining`.
type PipeliningPunishment = Callable[[Any, Any, InvalidBlockPunishment], InvalidBlockPunishment]


def _no_csj_trace(_event: object) -> None:
    pass


def punish_this_thread(_blk: Any) -> InvalidBlockPunishment:
    """``mkPunishThisThread``, taken for each fetched block by ``mkAddFetchedBlock_``
    (CI:194-195): the default ``disconnect``.
    """
    return mk_punish_this_thread()


@dataclasses.dataclass(frozen=True, slots=True)
class BlockFetchConsensusInterfaceImpl:
    """The ``BlockFetchConsensusInterface`` record that :func:`mk_block_fetch_consensus_interface` builds.

    Satisfies :class:`vibe.cardano.network.blockfetch.consensus_interface.BlockFetchConsensusInterface`
    over ``HeaderWithTime`` headers. The fields are the ``where`` bindings
    of ``mkBlockFetchConsensusInterface``; construct it through that function.

    Haskell: ``BlockFetchConsensusInterface{blockFetchSize = blockFetchSize .
    hwtHeader, ..}`` (CI:156).
    """

    bcfg: Any
    chain_db: BlockFetchChainDbView
    cs_handles_col: ChainSyncClientHandleCollection[Any]
    header_block_fetch_size: Callable[[Any], int]
    read_fetch_mode_stm: Callable[[Transaction], FetchMode]
    pipelining: DiffusionPipeliningSupport
    mk_pipelining_punishment: Callable[[Transaction], PipeliningPunishment]
    chain_comparison: ChainComparison[Any]
    header_matches_block: Callable[[Any, Any], bool]
    get_header: Callable[[Any], Any]
    system_start: Any
    csj_tracer: Callable[[object], None]
    mk_disconnect: Callable[[Any], InvalidBlockPunishment] = punish_this_thread

    def read_candidate_chains(self, tx: Transaction) -> dict[Any, AnchoredFragment[Any]]:
        """``readCandidateChains = getCandidates``: every peer's ``csCandidate`` (CI:158-167)."""
        return view_chain_sync_state(tx, self.cs_handles_col.cschc_map, lambda s: s.cs_candidate)

    def read_current_chain(self, tx: Transaction) -> AnchoredFragment[Any]:
        """``readCurrentChain = getCurrentChainWithTime chainDB`` (CI:169-170)."""
        return self.chain_db.get_current_chain_with_time(tx)

    def read_fetch_mode(self, tx: Transaction) -> FetchMode:
        """``readFetchMode``, the argument (CI:144-145)."""
        return self.read_fetch_mode_stm(tx)

    def read_fetched_blocks(self, tx: Transaction) -> Callable[[PointOrOrigin], bool]:
        """``readFetchedBlocks = getIsFetched chainDB`` (CI:172-173)."""
        return self.chain_db.get_is_fetched(tx)

    def mk_add_fetched_block(self, tx: Transaction) -> AddFetchedBlock:
        """Allocate the pipelining punishment, then return ``mkAddFetchedBlock_`` (CI:176-180)."""
        pipelining_punishment = self.mk_pipelining_punishment(tx)

        async def add_fetched_block(pt: PointOrOrigin, blk: Any) -> None:
            await self._mk_add_fetched_block_(pipelining_punishment, pt, blk)

        return add_fetched_block

    async def _mk_add_fetched_block_(
        self, pipelining_punishment: PipeliningPunishment, _pt: PointOrOrigin, blk: Any
    ) -> None:
        """Hand the block to the ChainDB with its punishment; wait for neither promise.

        ``disconnect`` is ``mkPunishThisThread``, taken here, in the fetch
        client's own thread (``mk_disconnect`` of the block; vibe-only, see
        :func:`mk_block_fetch_consensus_interface`). An invalid prefix always disconnects
        (``BlockPrefix``); an invalid block itself (``BlockItself``)
        disconnects with pipelining off, and with it on is left to
        ``pipelining_punishment bcfg (getHeader blk) disconnect``, which
        forgives it if it is better than the last invalid block the peer
        sent. ``add_block_async`` returns once the block is queued.

        Haskell: ``mkAddFetchedBlock_`` (CI:184-230).
        """
        disconnect = self.mk_disconnect(blk)

        def by_invalidity(invalidity: Invalidity) -> InvalidBlockPunishment:
            # invalid parents always cause a disconnect
            if invalidity is Invalidity.BlockPrefix:
                return disconnect
            # when pipelining, we forgive an invalid block itself if it's
            # better than the previous invalid block this peer delivered
            if self.pipelining is DiffusionPipeliningSupport.DIFFUSION_PIPELINING_OFF:
                return disconnect
            return pipelining_punishment(self.bcfg, self.get_header(blk), disconnect)

        await self.chain_db.add_block_async(branch(by_invalidity), blk)

    def read_fetched_max_slot_no(self, tx: Transaction) -> MaxSlotNo:
        """``readFetchedMaxSlotNo = getMaxSlotNo chainDB`` (CI:232-233)."""
        return self.chain_db.get_max_slot_no(tx)

    def read_chain_comparison(self, tx: Transaction) -> WithFingerprint[ChainComparison[Any]]:
        """``fmap mkChainComparison <$> getPerasWeightSnapshot chainDB`` (CI:235-243).

        The comparison takes the snapshot's weights; at 11.2.4 the snapshot
        is always empty, so it is the one weight-free comparison, under the
        snapshot's fingerprint.
        """
        weights = self.chain_db.get_peras_weight_snapshot(tx)
        return WithFingerprint(self.chain_comparison, weights.get_fingerprint)

    def block_fetch_size(self, hwt: Any) -> int:
        """``blockFetchSize . hwtHeader`` (CI:156)."""
        return self.header_block_fetch_size(hwt.hwt_header)

    def block_matches_header(self, hwt: Any, blk: Any) -> Any | None:
        """``Just b`` when ``Block.blockMatchesHeader (hwtHeader hwt) b``, else ``Nothing`` (CI:161-164)."""
        return blk if self.header_matches_block(hwt.hwt_header, blk) else None

    def header_forge_utc_time(self, hwt: Any) -> datetime:
        """``fromRelativeTime (getSystemStart bcfg) . hwtSlotRelativeTime`` (CI:295-298).

        Raises:
            ValueError: the header has no slot time. The node's chain-sync
                header checks give every header its slot onset (M7.7.13);
                only the test stand-in ``UnvalidatedHeaderChecks``
                (``vibe.cardano.testing.fakes``) gives none, where Haskell
                always has one.
        """
        from vibe.cardano.consensus.blockchain_time import from_relative_time

        t = hwt.hwt_slot_relative_time
        if t is None:
            raise ValueError(
                "headerForgeUTCTime: the header has no slot time (the test stand-in "
                "UnvalidatedHeaderChecks gives none)"
            )
        return from_relative_time(self.system_start, t)

    def read_chain_sel_starvation(self, tx: Transaction) -> ChainSelStarvation:
        """``readChainSelStarvation = getChainSelStarvation chainDB`` (CI:300)."""
        return self.chain_db.get_chain_sel_starvation(tx)

    async def demote_chain_sync_jumping_dynamo(self, peer: Any) -> None:
        """``rotateDynamo csjTracer csHandlesCol`` (CI:302-303).

        Ported for the CSJ-disabled node only: a peer with no handle (it has
        disconnected) and a peer that is not the dynamo are no-ops; nothing
        is traced. A CSJ-disabled node has only ``Disengaged`` peers, so the
        ``Dynamo`` branch (rotate, elect a new dynamo) is unreachable and
        raises.

        Haskell: ``rotateDynamo`` (ouroboros-consensus
        ``.../MiniProtocol/ChainSync/Client/Jumping.hs:908-947``).

        Raises:
            NotImplementedError: the peer's jumping state is not ``Disengaged``.
        """

        def stm(tx: Transaction) -> object:
            handle = self.cs_handles_col.cschc_map(tx).get(peer)
            if handle is None:
                # Do not re-elect a dynamo if the peer has been disconnected.
                return None
            return tx.read(handle.csch_jumping)

        jumping = atomically(stm)
        if jumping is None or isinstance(jumping, Disengaged):
            # Do not re-elect a dynamo if the peer is not the dynamo.
            return
        raise NotImplementedError(
            f"rotateDynamo: ChainSync jumping state {jumping!r} (CSJ is not ported)"
        )


def mk_block_fetch_consensus_interface(
    bcfg: Any,
    chain_db: BlockFetchChainDbView,
    cs_handles_col: ChainSyncClientHandleCollection[Any],
    block_fetch_size: Callable[[Any], int],
    read_fetch_mode: Callable[[Transaction], FetchMode],
    pipelining: DiffusionPipeliningSupport,
    *,
    mk_pipelining_punishment: Callable[[Transaction], PipeliningPunishment],
    chain_comparison: ChainComparison[Any],
    system_start: Any,
    header_matches_block: Callable[[Any, Any], bool] | None = None,
    get_header: Callable[[Any], Any] | None = None,
    csj_tracer: Callable[[object], None] = _no_csj_trace,
    mk_disconnect: Callable[[Any], InvalidBlockPunishment] = punish_this_thread,
) -> BlockFetchConsensusInterfaceImpl:
    """Build the block-fetch consensus interface over a ChainDB view and the chain-sync handles.

    The arguments are Haskell's, in order. The class dictionaries and
    configuration projections Haskell takes from ``blk``'s instances are
    keyword arguments:

    * ``mk_pipelining_punishment``: ``InvalidBlockPunishment.mkForDiffusionPipelining``
      (CC ``Storage/ChainDB/API/Types/InvalidBlockPunishment.hs:64-87``), an
      ``STM`` allocation. For the Cardano block it binds as
      ``lambda _tx: mk_for_diffusion_pipelining(CARDANO_DIFFUSION_PIPELINING)``
      (``storage/chain_db/invalid_block_punishment.py``, m7.6.9c): a
      ``vibe.core.stm`` ``TVar`` needs no transaction to allocate. The node
      binds it in :func:`vibe.cardano.node.kernel_fetch.init_cardano_block_fetch_kernel`.
    * ``chain_comparison``: ``mkChainComparison`` of the empty weight
      snapshot (``plausibleCandidateChain`` and ``compareCandidateChains``,
      CI:245-293), for Cardano a :class:`PraosChainComparison` over
      ``HeaderWithTime``.
    * ``system_start``: ``SupportsNode.getSystemStart bcfg`` (a
      :class:`~vibe.cardano.consensus.blockchain_time.SystemStart`).
    * ``header_matches_block``: ``Block.blockMatchesHeader`` on the bare
      header; by default the hard fork combinator's body-hash check.
    * ``get_header``: ``getHeader``; by default the block's ``get_header``,
      or for a :class:`HardForkBlock` its era block's.
    * ``csj_tracer``: ``dbfTracer``; unused while CSJ is disabled.
    * ``mk_disconnect``: vibe-only. The ``disconnect`` punishment of one
      fetched block, by default ``mkPunishThisThread``, which
      ``mkAddFetchedBlock_`` takes per block (CI:194-195). The node keeps
      the default: since M7.7.12c each block-fetch client runs on a thread
      of its own (:mod:`vibe.cardano.node.n2n_apps`), so the punishment
      ends only the sending peer's client, as in Haskell. Tests pass their
      own.

    Haskell: ``mkBlockFetchConsensusInterface`` (CI:131-303).
    """
    if header_matches_block is None:
        from vibe.cardano.consensus.hardfork.combinator.block import (
            block_matches_header as hfc_block_matches_header,
        )

        header_matches_block = hfc_block_matches_header
    return BlockFetchConsensusInterfaceImpl(
        bcfg=bcfg,
        chain_db=chain_db,
        cs_handles_col=cs_handles_col,
        header_block_fetch_size=block_fetch_size,
        read_fetch_mode_stm=read_fetch_mode,
        pipelining=pipelining,
        mk_pipelining_punishment=mk_pipelining_punishment,
        chain_comparison=chain_comparison,
        header_matches_block=header_matches_block,
        get_header=get_header if get_header is not None else _get_header,
        system_start=system_start,
        csj_tracer=csj_tracer,
        mk_disconnect=mk_disconnect,
    )


def _get_header(blk: Any) -> Any:
    """``getHeader``: the block's own; for a :class:`HardForkBlock` the ``HardForkHeader`` of its era's.

    Haskell: ``getHeader`` of ``GetHeader (HardForkBlock xs)``
    (``HardFork/Combinator/Block.hs:62-71``): the era's header in the same ``NS`` position.
    """
    if isinstance(blk, HardForkBlock):
        from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader
        from vibe.cardano.consensus.shelley.block import get_header

        return HardForkHeader(blk.era_index, get_header(blk.block))
    return blk.get_header()
