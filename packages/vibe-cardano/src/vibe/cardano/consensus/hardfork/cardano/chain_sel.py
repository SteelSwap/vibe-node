"""ChainSel's Cardano instances: the chain order, select view and pipelining of ``CardanoBlock``.

Plan module 6.6b (``m7.6.6b-chainsel-cardano``). The generic ChainSel
(:mod:`vibe.cardano.storage.chain_db.chain_sel`, 6.6a) takes the block type's
dictionaries as a :class:`~vibe.cardano.storage.chain_db.chain_sel.ChainSelConfig`;
:func:`cardano_chain_sel_config` builds it for the Cardano hard fork block,
from these Haskell instances (ouroboros-consensus 5.5.0.0, 88ae3dbc):

* ``hardForkChainSel`` of ``CanHardFork (CardanoEras c)``:
  ``TCons (hpure NoTiebreakerAcrossEras)`` for Byron against every later era,
  then ``SameTiebreakerAcrossEras`` between all Shelley-based eras
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/ouroboros-consensus-cardano/Ouroboros/Consensus/Cardano/CanHardFork.hs:178-183).
  It is kept here rather than in ``can_hard_fork.py``.
* ``BlockSupportsProtocol (HardForkBlock xs)``: ``tiebreakerView`` and
  ``projectChainOrderConfig``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Protocol.hs:170-183),
  with ``selectView`` (Block/SupportsProtocol.hs:53-62) and the
  ``HardForkTiebreakerView`` order (Protocol.hs:80-106), in
  :mod:`vibe.cardano.consensus.hardfork.combinator.protocol_chain_sel`.
* Per era: Byron's ``PBftTiebreakerView`` with ``SimpleChainOrder``
  (:mod:`vibe.cardano.consensus.protocol.pbft`); the Shelley-based eras'
  ``PraosTiebreakerView`` (``tiebreakerView``, Shelley/Ledger/Protocol.hs:32-41,
  over both the TPraos and the Praos header) with ``comparePraos`` under the
  era's ``shelleyVRFTiebreakerFlavor`` (Shelley/Ledger/Config.hs:86-93: the
  ``ChainOrderConfig`` the era's block config holds is a function of the era
  alone, so it is projected from the era index).
* ``BlockSupportsDiffusionPipelining (HardForkBlock xs)``
  (:mod:`vibe.cardano.consensus.hardfork.combinator.diffusion_pipelining`)
  over Byron's ``SelectViewDiffusionPipelining``
  (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Node.hs:346-349)
  and the Shelley instance
  (:mod:`vibe.cardano.consensus.shelley.diffusion_pipelining`).
* ``GetHeader (HardForkBlock xs)``: ``getHeader`` and ``headerIsEBB``
  (vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Block.hs:58-76);
  a Shelley-based header is never an EBB (``headerIsEBB = const Nothing``,
  Shelley/Ledger/Block.hs:226), a Byron boundary header always is
  (Byron/Ledger/Block.hs:183-189).

Byron headers are DEFER-LOW for chain selection (gap entry "Byron headers
have no tiebreaker view or tentative header view",
``docs/specs/gaps/consensus.md``): the PBFT order and the across-era rule are
ported, but ``tiebreakerView`` and ``tentativeHeaderView`` of a real Byron
header raise
:class:`~vibe.cardano.consensus.hardfork.cardano.eras.ByronBlockNotSupported`.
``getHeader`` and ``headerIsEBB`` of a Byron block answer (M7.7.9c).
Dijkstra (era 7) raises ``UnsupportedEra``, as elsewhere.

``inspect_ledger`` keeps ChainSel's default (no events): the Cardano
``InspectLedger`` (protocol-update and era-transition warnings) changes no
verdict and belongs to the tracing port.
"""

# Haskell counterpart: the Cardano instantiation of ChainSel's classes (CanHardFork
# CardanoEras' hardForkChainSel, BlockSupportsProtocol / GetHeader /
# BlockSupportsDiffusionPipelining of HardForkBlock). An implementation module,
# not a plan §2.2 contract, so no ``__haskell_api__`` marker.

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any, overload

from vibe.cardano.consensus.block.supports_diffusion_pipelining import (
    SelectViewDiffusionPipelining,
)
from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    era_of_index,
)
from vibe.cardano.consensus.hardfork.combinator.diffusion_pipelining import (
    HardForkDiffusionPipelining,
)
from vibe.cardano.consensus.hardfork.combinator.protocol_chain_sel import (
    NO_TIEBREAKER_ACROSS_ERAS,
    SAME_TIEBREAKER_ACROSS_ERAS,
    AcrossEraTiebreaker,
    HardForkChainOrder,
    HardForkTiebreakerView,
    OneEraReasonForSwitch,
    PerEraChainOrderConfig,
)
from vibe.cardano.consensus.hardfork.combinator.protocol_chain_sel import (
    project_chain_order_config as hf_project_chain_order_config,
)
from vibe.cardano.consensus.hardfork.combinator.protocol_chain_sel import (
    tiebreaker_view as hf_tiebreaker_view,
)
from vibe.cardano.consensus.protocol.abstract import (
    SelectView,
    SelectViewReasonForSwitch,
    ShouldSwitchOutcome,
    compare_select_view,
    prefer_candidate_select_view,
)
from vibe.cardano.consensus.protocol.pbft import (
    PBFT_CHAIN_ORDER,
    PBftTiebreakerView,
    compare_pbft_tiebreaker_views,
)
from vibe.cardano.consensus.protocol.praos_common import (
    PRAOS_CHAIN_ORDER,
    PraosTiebreakerView,
    compare_tiebreaker_views,
)
from vibe.cardano.consensus.shelley import block as shelley
from vibe.cardano.consensus.shelley.diffusion_pipelining import SHELLEY_DIFFUSION_PIPELINING

__all__ = [
    "CARDANO_CHAIN_ORDER",
    "CARDANO_DIFFUSION_PIPELINING",
    "CARDANO_ERA_CHAIN_SEL",
    "CARDANO_ERA_PIPELINING",
    "ByronEraChainSel",
    "ShelleyEraChainSel",
    "byron_select_view",
    "cardano_chain_sel_config",
    "cardano_hard_fork_chain_sel",
    "compare_byron_select_views",
    "compare_select_views",
    "get_header",
    "header_to_is_ebb",
    "prefer_candidate",
    "project_chain_order_config",
    "select_view",
]


class _CardanoEras[T](Sequence[T]):
    """A per-era table of ``CardanoEras`` 0..6; index 7 (Dijkstra) raises ``UnsupportedEra``."""

    __slots__ = ("_items",)

    def __init__(self, items: Sequence[T]) -> None:
        assert len(items) == CardanoEra.CONWAY + 1
        self._items = tuple(items)

    @overload
    def __getitem__(self, i: int) -> T: ...
    @overload
    def __getitem__(self, i: slice) -> Sequence[T]: ...
    def __getitem__(self, i: int | slice) -> T | Sequence[T]:
        if isinstance(i, slice):
            return self._items[i]
        return self._items[era_of_index(i)]

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self) -> Iterator[T]:
        return iter(self._items)


# ---------------------------------------------------------------------------
# The per-era chain-selection dictionaries
# ---------------------------------------------------------------------------


class ByronEraChainSel:
    """Byron's ``TiebreakerView`` dictionaries: ``PBftTiebreakerView`` and ``SimpleChainOrder``.

    ``projectChainOrderConfig`` is ``()`` (``None``). The Byron header is
    DEFER-LOW, so :meth:`tiebreaker_view` raises.
    """

    __slots__ = ()

    def compare_tiebreaker_views(self, a: PBftTiebreakerView, b: PBftTiebreakerView) -> int:
        """Haskell: ``instance Ord PBftTiebreakerView`` (PBFT.hs:157-170)."""
        return compare_pbft_tiebreaker_views(a, b)

    def prefer_candidate(
        self, cfg: Any, ours: PBftTiebreakerView, cand: PBftTiebreakerView
    ) -> ShouldSwitchOutcome[tuple[()]]:
        """Haskell: ``SimpleChainOrder`` (Abstract.hs:296-307)."""
        return PBFT_CHAIN_ORDER.prefer_candidate(cfg, ours, cand)

    def tiebreaker_view(self, bcfg: Any, hdr: Any) -> PBftTiebreakerView:
        """``mkPBftTiebreakerView`` of a Byron header: DEFER-LOW.

        Raises:
            ByronBlockNotSupported: always (no Byron header, module 2.13).
        """
        raise ByronBlockNotSupported("tiebreakerView (mkPBftTiebreakerView)")

    def project_chain_order_config(self, bcfg: Any) -> None:
        """``ChainOrderConfig (SimpleChainOrder sv) = ()`` (Abstract.hs:301)."""
        return None


class ShelleyEraChainSel:
    """A Shelley-based era's ``TiebreakerView`` dictionaries: ``PraosTiebreakerView``.

    Haskell: ``BlockSupportsProtocol (ShelleyBlock proto era)``
    (Shelley/Ledger/Protocol.hs:29-43) and ``Ord``/``ChainOrder
    (PraosTiebreakerView c)`` (Praos/Common.hs:181-185, 267-270).
    """

    __slots__ = ("era",)

    def __init__(self, era: CardanoEra) -> None:
        self.era = era

    def compare_tiebreaker_views(self, a: PraosTiebreakerView, b: PraosTiebreakerView) -> int:
        """Haskell: ``instance Ord (PraosTiebreakerView c)`` (Common.hs:181-185)."""
        return compare_tiebreaker_views(a, b)

    def prefer_candidate(
        self, cfg: Any, ours: PraosTiebreakerView, cand: PraosTiebreakerView
    ) -> ShouldSwitchOutcome[Any]:
        """Haskell: ``preferCandidate cfg = comparePraos cfg`` (Common.hs:267-270)."""
        return PRAOS_CHAIN_ORDER.prefer_candidate(cfg, ours, cand)

    def tiebreaker_view(self, bcfg: Any, hdr: shelley.ShelleyHeader) -> PraosTiebreakerView:
        """Haskell: ``tiebreakerView _ hdr`` (Shelley/Ledger/Protocol.hs:32-41); ``bcfg`` is unused."""
        return shelley.tiebreaker_view(hdr)

    def project_chain_order_config(self, bcfg: Any) -> Any:
        """``shelleyVRFTiebreakerFlavor``: ``Unrestricted`` before Conway, else ``Restricted 5``.

        Haskell: ``projectChainOrderConfig = shelleyVRFTiebreakerFlavor``
        (Shelley/Ledger/Protocol.hs:43), set by ``mkShelleyBlockConfig`` from
        ``isBeforeConway`` (Shelley/Ledger/Config.hs:86-93).
        """
        return shelley.shelley_vrf_tiebreaker_flavor(self.era < CardanoEra.CONWAY)


CARDANO_ERA_CHAIN_SEL: Sequence[Any] = _CardanoEras(
    [ByronEraChainSel()]
    + [ShelleyEraChainSel(CardanoEra(e)) for e in range(CardanoEra.SHELLEY, CardanoEra.CONWAY + 1)]
)
"""Every Cardano era's :class:`~vibe.cardano.consensus.hardfork.combinator.protocol_chain_sel.SingleEraChainSel`."""


def cardano_hard_fork_chain_sel(i: int, j: int) -> AcrossEraTiebreaker:
    """``hardForkChainSel`` of ``CardanoEras``, for eras ``i < j``.

    ``TCons (hpure NoTiebreakerAcrossEras)`` (Byron against every later era),
    then ``Tails.hcpure SameTiebreakerAcrossEras`` (all Shelley-based pairs).

    Haskell: CanHardFork.hs:178-183.
    """
    era_of_index(i)
    era_of_index(j)
    if not i < j:
        raise ValueError(f"hardForkChainSel is defined for i < j, not ({i}, {j})")
    if i == CardanoEra.BYRON:
        return NO_TIEBREAKER_ACROSS_ERAS
    return SAME_TIEBREAKER_ACROSS_ERAS


CARDANO_CHAIN_ORDER = HardForkChainOrder(CARDANO_ERA_CHAIN_SEL, cardano_hard_fork_chain_sel)
"""``Ord`` and ``ChainOrder (HardForkTiebreakerView (CardanoEras c))`` (Protocol.hs:80-106)."""


# ---------------------------------------------------------------------------
# BlockSupportsProtocol (CardanoBlock): selectView and the chain order
# ---------------------------------------------------------------------------


def _block_no(hdr: Any) -> int:
    """``blockNo`` of a ``HardForkHeader``: the era header's (``HasHeader``, Block.hs:88-108)."""
    i = era_of_index(hdr.era_index)
    if i == CardanoEra.BYRON:
        raise ByronBlockNotSupported("blockNo of a Byron header")
    return shelley.header_block_no(hdr.header)


def select_view(bcfg: Sequence[Any] | None, hdr: Any) -> SelectView[HardForkTiebreakerView]:
    """``SelectView (blockNo hdr) (tiebreakerView bcfg hdr)`` of a ``HardForkHeader``.

    Computed from the header alone, every time: a restart reads the same
    view from the stored header (CDB-M1). ``bcfg`` is the per-era block
    configs or ``None`` (no Cardano era's ``tiebreakerView`` reads it).

    Haskell: ``selectView`` (Block/SupportsProtocol.hs:53-62) with the hard
    fork ``tiebreakerView`` (Protocol.hs:170-177).
    """
    return SelectView(_block_no(hdr), hf_tiebreaker_view(CARDANO_ERA_CHAIN_SEL, bcfg, hdr))


def compare_select_views(
    a: SelectView[HardForkTiebreakerView], b: SelectView[HardForkTiebreakerView]
) -> int:
    """The total ``Ord`` of hard fork select views (block number, then ``HardForkTiebreakerView``).

    Used only to sort candidates (``compareAnchoredFragments``), never to decide a switch.

    Haskell: ``Ord (SelectView p)`` (Abstract.hs:358-363) over Protocol.hs:80-88.
    """
    return compare_select_view(CARDANO_CHAIN_ORDER.compare, a, b)


def project_chain_order_config(bcfg: Sequence[Any] | None) -> PerEraChainOrderConfig:
    """``projectChainOrderConfig``: every era's ``ChainOrderConfig`` (Protocol.hs:179-183)."""
    return hf_project_chain_order_config(CARDANO_ERA_CHAIN_SEL, bcfg)


def prefer_candidate(
    cfg: PerEraChainOrderConfig,
    ours: SelectView[HardForkTiebreakerView],
    cand: SelectView[HardForkTiebreakerView],
) -> ShouldSwitchOutcome[SelectViewReasonForSwitch[OneEraReasonForSwitch]]:
    """``preferCandidate`` on hard fork select views: longer first, then ``acrossEraSelection``.

    Haskell: ``ChainOrder (SelectView p)`` (Abstract.hs:376-385) over
    ``ChainOrder (HardForkTiebreakerView xs)`` (Protocol.hs:90-106).
    """
    return prefer_candidate_select_view(CARDANO_CHAIN_ORDER, cfg, ours, cand)


# ---------------------------------------------------------------------------
# BlockSupportsDiffusionPipelining (CardanoBlock)
# ---------------------------------------------------------------------------


def byron_select_view(bcfg: Any, hdr: Any) -> SelectView[PBftTiebreakerView]:
    """``selectView`` of a Byron header: DEFER-LOW.

    Raises:
        ByronBlockNotSupported: always (no Byron header, module 2.13).
    """
    raise ByronBlockNotSupported("selectView (tentativeHeaderView)")


def compare_byron_select_views(
    a: SelectView[PBftTiebreakerView], b: SelectView[PBftTiebreakerView]
) -> int:
    """``Ord (SelectView (PBft c))``: block number, then the PBFT score (Abstract.hs:358-363)."""
    return compare_select_view(compare_pbft_tiebreaker_views, a, b)


CARDANO_ERA_PIPELINING: Sequence[Any] = _CardanoEras(
    [SelectViewDiffusionPipelining(byron_select_view, compare_byron_select_views)]
    + [SHELLEY_DIFFUSION_PIPELINING] * (CardanoEra.CONWAY - CardanoEra.BYRON)
)
"""Byron's ``SelectViewDiffusionPipelining`` (Byron/Node.hs:346-349) and the Shelley
instance for Shelley to Conway (Shelley/Node/DiffusionPipelining.hs:70-111)."""

CARDANO_DIFFUSION_PIPELINING = HardForkDiffusionPipelining(CARDANO_ERA_PIPELINING)
"""``BlockSupportsDiffusionPipelining (CardanoBlock c)`` (HardFork/Combinator/Node/DiffusionPipelining.hs:61-123)."""


# ---------------------------------------------------------------------------
# GetHeader (CardanoBlock)
# ---------------------------------------------------------------------------


def header_to_is_ebb(hdr: Any) -> bool:
    """``headerToIsEBB``: whether the era header's ``headerIsEBB`` is ``Just``.

    A Byron boundary header is an EBB, a Byron main header is not (Byron's
    ``headerIsEBB``, Byron/Ledger/Block.hs:183-189, through
    :meth:`~vibe.cardano.consensus.hardfork.combinator.block.HardForkHeader.header_is_ebb`);
    a Shelley-based header never is.

    Haskell: ``headerToIsEBB = toIsEBB . isJust . headerIsEBB``
    (Block/Abstract.hs:175-176) over ``headerIsEBB`` of ``GetHeader
    (HardForkBlock xs)`` (Block.hs:73-76); the Shelley instance is ``const
    Nothing`` (Shelley/Ledger/Block.hs:226).
    """
    if era_of_index(hdr.era_index) == CardanoEra.BYRON:
        return hdr.header.header_is_ebb() is not None  # type: ignore[no-any-return]
    return False


def get_header(blk: Any) -> Any:
    """``HardForkHeader`` of the era block's ``getHeader``.

    ``blk`` is a hard fork block of one era: an object with ``era_index`` and
    ``block``, the era's consensus block (a ``ByronBlock`` for Byron, for the
    Shelley-based eras a ``ShelleyBlock``, as
    :func:`~vibe.cardano.consensus.miniprotocol.blockfetch.client_interface.hard_fork_block`
    builds it). The header keeps the block's cached hash. A Byron block's
    header is Byron's ``getHeader`` (ouroboros-consensus-cardano
    ``src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs:154-174``,
    :func:`vibe.cardano.consensus.byron.serialisation.get_header`): the
    block's header, slot and hash, and the size hint ``len(block) + 7 + 2``.

    Haskell: ``getHeader = HardForkHeader . oneEraBlockHeader . getHardForkBlock`` (Block.hs:58-60).
    """
    from vibe.cardano.consensus.hardfork.combinator.block import HardForkHeader

    if era_of_index(blk.era_index) == CardanoEra.BYRON:
        from vibe.cardano.consensus.byron.serialisation import get_header as byron_get_header

        return HardForkHeader(blk.era_index, byron_get_header(blk.block))
    return HardForkHeader(blk.era_index, shelley.get_header(blk.block))


# ---------------------------------------------------------------------------
# The ChainSelConfig of CardanoBlock
# ---------------------------------------------------------------------------


def cardano_chain_sel_config(top_level_config: Any) -> Any:
    """The :class:`~vibe.cardano.storage.chain_db.chain_sel.ChainSelConfig` of ``CardanoBlock``.

    ``top_level_config`` is the node's ``TopLevelConfig``
    (:class:`vibe.cardano.consensus.ledger.extended.TopLevelConfig`):
    ``protocol`` the ``HardForkConsensusConfig`` (``k``), ``ledger`` the
    ``HardForkLedgerConfig`` and ``block`` the per-era block configs (or
    ``None``). The chain-order config is projected once. The ledger callbacks
    take the ``ExtLedgerState`` ChainSel holds:

    * ``mk_header_with_time``: ``mkHeaderWithTime lcfg (ledgerState st)``
      (HeaderValidation.hs:649-666) through the ledger state's ``hardForkSummary``;
    * ``slot_to_epoch``: ``History.runQueryPure (History.slotToEpoch' slot)
      (hardForkSummary lcfg (ledgerState st))``, as ``switchTo``'s
      ``mkSelectionChangedInfo`` does (ChainSel.hs:1009-1023).

    Haskell: the ``TopLevelConfig (CardanoBlock c)`` and the class instances
    ChainSel's functions are run at.
    """
    from vibe.cardano.consensus.hardfork.combinator.ledger import hard_fork_summary
    from vibe.cardano.consensus.hardfork.history.qry import run_query, slot_to_epoch_
    from vibe.cardano.consensus.header_validation import mk_header_with_time
    from vibe.cardano.storage.chain_db.chain_sel import ChainSelConfig

    lcfg = top_level_config.ledger
    bcfg = top_level_config.block
    order_cfg = project_chain_order_config(bcfg)

    def prefer(
        ours: SelectView[HardForkTiebreakerView], cand: SelectView[HardForkTiebreakerView]
    ) -> ShouldSwitchOutcome[Any]:
        return prefer_candidate(order_cfg, ours, cand)

    def header_with_time(st: Any, hdr: Any) -> Any:
        return mk_header_with_time(lcfg, st.ledger_state, hdr)

    def slot_to_epoch(st: Any, slot: int) -> tuple[int, int]:
        return run_query(slot_to_epoch_(slot), hard_fork_summary(lcfg, st.ledger_state))

    return ChainSelConfig(
        k=top_level_config.protocol.k,
        block_config=bcfg,
        select_view=select_view,
        compare_select_views=compare_select_views,
        prefer_candidate=prefer,
        header_to_is_ebb=header_to_is_ebb,
        get_header=get_header,
        pipelining=CARDANO_DIFFUSION_PIPELINING,
        mk_header_with_time=header_with_time,
        slot_to_epoch=slot_to_epoch,
    )
