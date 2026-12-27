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

The rest of the record, and ``mkAddFetchedBlock`` itself (``addBlockAsync``
with the pipelining punishment), is wired in by m7.7.12 (VNODE-567).

This is an implementation module: it builds values of the contract types in
:mod:`vibe.cardano.network.blockfetch.consensus_interface` and may import
implementation modules (:mod:`vibe.cardano.consensus.util.anchored_fragment`).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable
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
from vibe.cardano.network.block import HeaderFields, Origin, Point
from vibe.cardano.network.blockfetch.consensus_interface import (
    FetchMode,
    LedgerStateJudgement,
    PraosFetchMode,
    mk_read_fetch_mode,
    requires_bootstrap_peers,
)

__all__ = [
    "MAX_SLOTS_BEHIND",
    "AddFetchedBlock",
    "HardForkBlock",
    "PraosChainComparison",
    "block_fetch_size",
    "block_matches_header",
    "estimate_block_size",
    "hard_fork_block",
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
        reapply-only era ledger, the LedgerDB forker's tick, the ImmutableDB's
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
