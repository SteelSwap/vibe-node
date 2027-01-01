"""The hard fork block's header instances: ``HasHeader``, ``GetPrevHash``, ``HasAnnTip`` and ``BasicEnvelopeValidation``.

Haskell: ``Ouroboros.Consensus.HardFork.Combinator.Block``
(vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/HardFork/Combinator/Block.hs):
``Header (HardForkBlock xs) = HardForkHeader (OneEraHeader xs)`` (:52-55), its
``HasHeader`` (:88-108) and ``GetPrevHash`` (:110-124) instances, ``HasAnnTip``
with ``TipInfo = OneEraTipInfo xs`` (:187-210), ``distribAnnTip`` /
``undistribAnnTip`` (:212-232) and ``BasicEnvelopeValidation`` (:237-279);
``OneEraTipInfo`` is from ``HardFork/Combinator/AcrossEras.hs:212``. The
``ValidateEnvelope`` instance (``HardForkEnvelopeErr``, the wrong-era check) is
in :mod:`vibe.cardano.consensus.hardfork.combinator.ledger`
(``additional_envelope_checks``), as Haskell keeps it in ``Ledger.hs``.

Every era's ``HeaderHash`` is the same 32-byte hash, so ``OneEraHash``
(``toShortRawHash``) is the era's hash bytes unchanged. Per era, the
Shelley-based eras use the class defaults of ``BasicEnvelopeValidation``
(Shelley/Ledger/Ledger.hs:742-744); Byron's ``BasicEnvelopeValidation``
over ``TipInfoIsEBB`` is DEFER-LOW (raises :class:`ByronBlockNotSupported`),
and Dijkstra raises ``UnsupportedEra`` (the 11.2.4 repair target stops there).
A Byron header's ``HasHeader``, ``GetPrevHash``, ``headerIsEBB`` (M7.7.9c) and
``getTipInfo`` (``TipInfoIsEBB``, M7.7.13) answer: they are Byron's own
(:class:`vibe.cardano.consensus.byron.serialisation.ByronHeader`), so a Byron
header after a tip of a later era reaches the ``succ`` checks and the
wrong-era check as in Haskell.

Implementation module (plan module 3.8a, ``m7.3.8a-header-validation``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.consensus.hardfork.cardano.eras import (
    ByronBlockNotSupported,
    CardanoEra,
    era_of_index,
)
from vibe.cardano.consensus.header_validation import (
    AnnTip,
    BasicEnvelopeValidationDefaults,
    expected_first_block_no,
    minimum_possible_slot_no,
)
from vibe.cardano.network.block import ChainHash, HeaderFields

__all__ = [
    "HardForkHeader",
    "OneEraTipInfo",
    "block_matches_header",
    "distrib_ann_tip",
    "get_header",
    "undistrib_ann_tip",
]


def _era_basic_envelope(era_index: int) -> type[BasicEnvelopeValidationDefaults]:
    """The era's ``BasicEnvelopeValidation`` dictionary (``proxySingle``'s ``blk``).

    Byron (``TipInfoIsEBB``) is DEFER-LOW; Dijkstra is ``UnsupportedEra``.
    """
    era = era_of_index(era_index)
    if era == CardanoEra.BYRON:
        raise ByronBlockNotSupported("header envelope (TipInfoIsEBB)")
    return BasicEnvelopeValidationDefaults


@dataclass(frozen=True, slots=True)
class OneEraTipInfo:
    """The ``TipInfo`` of one era, tagged with the era: ``NS WrapTipInfo xs``.

    For the Shelley-based eras ``tip_info`` is the 32-byte header hash
    (``TipInfo = HeaderHash``).

    Haskell: ``newtype OneEraTipInfo xs = OneEraTipInfo {getOneEraTipInfo :: NS
    WrapTipInfo xs}`` (AcrossEras.hs:212).

    Attributes:
        era_index: The ``NS`` index (``CardanoEra``).
        tip_info: The era's own ``TipInfo``.
    """

    era_index: int
    tip_info: Any

    def tip_info_hash(self) -> bytes:
        """``hcollapse . hcmap (K . OneEraHash . toShortRawHash . tipInfoHash)``.

        Byron's tip info is a ``TipInfoIsEBB`` (``tipInfoHash _ (TipInfoIsEBB h _)
        = h``, Byron/Ledger/HeaderValidation.hs:31); the Shelley-based eras' is the
        hash itself.

        Haskell: ``tipInfoHash`` of ``HasAnnTip (HardForkBlock xs)`` (Block.hs:195-210).
        """
        if era_of_index(self.era_index) == CardanoEra.BYRON:
            return self.tip_info.tip_info_hash()  # type: ignore[no-any-return]
        return bytes(self.tip_info)


def distrib_ann_tip(tip: AnnTip[OneEraTipInfo]) -> tuple[int, AnnTip[Any]]:
    """Push the era tag of the tip info out: ``(era_index, AnnTip of that era)``.

    Haskell: ``distribAnnTip`` (Block.hs:212-218).
    """
    info = tip.ann_tip_info
    return info.era_index, AnnTip(tip.ann_tip_slot_no, tip.ann_tip_block_no, info.tip_info)


def undistrib_ann_tip(era_index: int, tip: AnnTip[Any]) -> AnnTip[OneEraTipInfo]:
    """The inverse of :func:`distrib_ann_tip`: ``injectNS index`` of the era's tip info.

    Haskell: ``undistribAnnTip`` (Block.hs:220-232).
    """
    return AnnTip(
        tip.ann_tip_slot_no, tip.ann_tip_block_no, OneEraTipInfo(era_index, tip.ann_tip_info)
    )


@dataclass(frozen=True, slots=True)
class HardForkHeader:
    """A header of one era: ``HardForkHeader (OneEraHeader xs)``, an ``NS Header xs``.

    It carries the hard fork block's header instances, so it is what
    ``validate_envelope`` and ``validate_header`` take for a Cardano header.

    Haskell: ``newtype instance Header (HardForkBlock xs) = HardForkHeader
    {getHardForkHeader :: OneEraHeader xs}`` (Block.hs:52-55).

    Attributes:
        era_index: The ``NS`` index (``CardanoEra``).
        header: The era's header (``ByronHeader`` for Byron, ``ShelleyHeader``
            for the Shelley-based eras).
    """

    era_index: int
    header: Any

    def get_header_fields(self) -> HeaderFields:
        """The era header's fields, the hash as ``OneEraHash`` (the same bytes).

        For Byron: ``byronHeaderHash``, ``byronHeaderSlotNo`` and the chain
        difficulty as the block number (ouroboros-consensus-cardano
        ``src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs:232-238``).

        Haskell: ``getHeaderFields`` of ``HasHeader (Header (HardForkBlock xs))`` (Block.hs:88-108).
        """
        return self.header.get_header_fields()  # type: ignore[no-any-return]

    def header_prev_hash(self) -> ChainHash:
        """The era header's previous hash; ``BlockHash`` re-wrapped as ``OneEraHash``.

        For Byron ``fromByronPrevHash . abobHdrPrevHash``: ``GenesisHash``
        when the header names no previous header (the boundary header of
        epoch 0, whose previous hash is the genesis file's), else
        ``BlockHash`` of the previous header's hash (ouroboros-consensus-cardano
        ``src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs:240-246``).

        Haskell: ``headerPrevHash`` of ``GetPrevHash (HardForkBlock xs)`` (Block.hs:110-124).
        """
        if self.era_index == CardanoEra.BYRON:
            return self.header.prev_hash()  # type: ignore[no-any-return]
        return self.header.header_prev_hash()  # type: ignore[no-any-return]

    def header_is_ebb(self) -> int | None:
        """The era header's ``headerIsEBB``: an EBB's epoch, else ``None``.

        What the ImmutableDB's chunk parser and ``headerToTip`` read
        (``blockToTip``) when the ChainDB stores hard fork blocks. A Byron
        boundary header answers its epoch (``boundaryEpoch``), a Byron main
        header ``None`` (ouroboros-consensus-cardano
        ``src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs:183-189``); every
        Shelley-based header ``None``.

        Haskell: ``headerIsEBB`` of ``GetHeader (HardForkBlock xs)``
        (Block.hs:73-77, ``hcollapse . hcmap proxySingle (K . headerIsEBB)``);
        the Shelley instance is ``const Nothing``
        (ouroboros-consensus-cardano ``src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs:226``).
        """
        if era_of_index(self.era_index) == CardanoEra.BYRON:
            return self.header.header_is_ebb()  # type: ignore[no-any-return]
        return None

    def get_tip_info(self) -> OneEraTipInfo:
        """``OneEraTipInfo . hcmap (WrapTipInfo . getTipInfo)``.

        Haskell: ``getTipInfo`` of ``HasAnnTip (HardForkBlock xs)`` (Block.hs:187-193).
        """
        return OneEraTipInfo(self.era_index, self.header.get_tip_info())

    # --- BasicEnvelopeValidation (HardForkBlock xs) (Block.hs:237-279) ---

    @classmethod
    def expected_first_block_no(cls) -> int:
        """The first era's (Byron's) ``expectedFirstBlockNo``: ``BlockNo 0``.

        Haskell: ``expectedFirstBlockNo`` (Block.hs:238-240); Byron's is ``BlockNo 0``
        (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/HeaderValidation.hs:39).
        """
        return expected_first_block_no()

    @classmethod
    def minimum_possible_slot_no(cls) -> int:
        """The first era's (Byron's) ``minimumPossibleSlotNo``: ``SlotNo 0``.

        Haskell: ``minimumPossibleSlotNo`` (Block.hs:242-244); Byron's is ``SlotNo 0``
        (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/HeaderValidation.hs:40).
        """
        return minimum_possible_slot_no()

    @classmethod
    def expected_next_block_no(
        cls, old_tip: OneEraTipInfo, new_block: OneEraTipInfo, prev: int
    ) -> int:
        """The era's ``expectedNextBlockNo`` when the tip and the header share an era,
        else ``succ prev`` (``Match.matchNS`` fails across an era boundary).

        Haskell: ``expectedNextBlockNo`` (Block.hs:246-261).
        """
        if old_tip.era_index != new_block.era_index:
            return prev + 1
        era = _era_basic_envelope(old_tip.era_index)
        return era.expected_next_block_no(old_tip.tip_info, new_block.tip_info, prev)

    @classmethod
    def minimum_next_slot_no(
        cls, old_tip: OneEraTipInfo, new_block: OneEraTipInfo, prev: int
    ) -> int:
        """The era's ``minimumNextSlotNo`` within an era, else ``succ prev``.

        Haskell: ``minimumNextSlotNo`` (Block.hs:263-278).
        """
        if old_tip.era_index != new_block.era_index:
            return prev + 1
        era = _era_basic_envelope(old_tip.era_index)
        return era.minimum_next_slot_no(old_tip.tip_info, new_block.tip_info, prev)

    # --- ValidateEnvelope (HardForkBlock xs) (Ledger.hs:392-440) ---

    @classmethod
    def other_header_envelope_error(cls) -> type[Exception]:
        """``OtherHeaderEnvelopeError (HardForkBlock xs) = HardForkEnvelopeErr xs`` (Ledger.hs:392-393)."""
        from vibe.cardano.consensus.hardfork.combinator.ledger import HardForkEnvelopeErr

        return HardForkEnvelopeErr

    def additional_envelope_checks(self, cfg: Any, ledger_view: Any) -> None:
        """The wrong-era check, then the era's own checks (Ledger.hs:395-440)."""
        from vibe.cardano.consensus.hardfork.combinator.ledger import additional_envelope_checks

        additional_envelope_checks(cfg, ledger_view, self)

    # --- BlockSupportsProtocol (HardForkBlock xs) (Protocol.hs:161-168) ---

    @classmethod
    def block_protocol(cls) -> Any:
        """``HardForkProtocol xs``: ``tick``/``update``/``reupdate`` of the combinator (plan module 3.13)."""
        return _HARD_FORK_PROTOCOL

    @classmethod
    def protocol_validation_err(cls) -> type[Exception]:
        """``ValidationErr (HardForkProtocol xs) = HardForkValidationErr xs`` (Protocol.hs:312-317)."""
        from vibe.cardano.consensus.hardfork.combinator.protocol import HardForkValidationErr

        return HardForkValidationErr

    def validate_view(self, block_cfg: Any) -> tuple[CardanoEra, Any]:
        """``OneEraValidateView``: the era and its header's ``validateView``.

        ``block_cfg`` is the per-era block configs (``getPerEraBlockConfig``), in
        era order, or ``None`` when no era reads its config (the Shelley-based
        ``validateView`` ignores it).

        Haskell: ``validateView`` of ``BlockSupportsProtocol (HardForkBlock xs)`` (Protocol.hs:161-168).
        """
        era_cfg = None if block_cfg is None else block_cfg[self.era_index]
        return era_of_index(self.era_index), self.header.validate_view(era_cfg)


class _HardForkProtocol:
    """``ConsensusProtocol (HardForkProtocol xs)`` as an object over the combinator's functions."""

    def tick_chain_dep_state(self, cfg: Any, ledger_view: Any, slot: int, state: Any) -> Any:
        from vibe.cardano.consensus.hardfork.combinator.protocol import tick

        return tick(cfg, ledger_view, slot, state)

    def update_chain_dep_state(self, cfg: Any, view: Any, slot: int, ticked: Any) -> Any:
        from vibe.cardano.consensus.hardfork.combinator.protocol import update

        return update(cfg, view, slot, ticked)

    def reupdate_chain_dep_state(self, cfg: Any, view: Any, slot: int, ticked: Any) -> Any:
        from vibe.cardano.consensus.hardfork.combinator.protocol import reupdate

        return reupdate(cfg, view, slot, ticked)


_HARD_FORK_PROTOCOL = _HardForkProtocol()


def get_header(blk: Any) -> HardForkHeader:
    """``getHeader``: the :class:`HardForkHeader` of the era block's own ``getHeader``.

    ``blk`` is a hard fork block of one era: an object with ``era_index`` and
    ``block``, the era's consensus block, as for :func:`block_matches_header`.
    For the Shelley-based eras the era header is
    :func:`vibe.cardano.consensus.shelley.block.get_header` of the
    ``ShelleyBlock`` (its protocol header with the block's cached hash), for
    Byron :func:`vibe.cardano.consensus.byron.serialisation.get_header` of the
    ``ByronBlock``. A Dijkstra block raises ``UnsupportedEra``.

    Haskell: ``getHeader = HardForkHeader . oneEraBlockHeader . getHardForkBlock``
    of ``instance CanHardFork xs => GetHeader (HardForkBlock xs)`` (Block.hs:58-60;
    ``oneEraBlockHeader``, AcrossEras.hs:535-538).
    """
    era = era_of_index(blk.era_index)
    if era == CardanoEra.BYRON:
        from vibe.cardano.consensus.byron.serialisation import get_header as byron_get_header

        return HardForkHeader(blk.era_index, byron_get_header(blk.block))
    from vibe.cardano.consensus.shelley.block import get_header as shelley_get_header

    return HardForkHeader(blk.era_index, shelley_get_header(blk.block))


def block_matches_header(hdr: HardForkHeader, blk: Any) -> bool:
    """Does ``blk`` belong to ``hdr``? ``False`` across eras, else the era's own check.

    ``blk`` is a hard fork block of one era: an object with ``era_index`` and
    ``block``, the era's consensus block (a ``ByronBlock`` for Byron, for
    the Shelley-based eras a ``ShelleyBlock``). ``Match.matchNS`` of two
    different eras is ``Left``, hence ``False``; within an era the era's
    ``blockMatchesHeader`` answers: for Byron ``abobMatchesBody``
    (:func:`vibe.cardano.consensus.byron.serialisation.block_matches_header`,
    m7.3.8d), for the Shelley-based eras the body-hash comparison
    (:func:`vibe.cardano.consensus.shelley.block.block_matches_header`). The
    body size is not looked at (that is BBODY's check). A Dijkstra pair
    raises ``UnsupportedEra`` (no decoders yet;
    ``docs/specs/gaps/networking.md``), so no verdict is given that Haskell
    might not give.

    Haskell: ``blockMatchesHeader`` of ``instance CanHardFork xs => GetHeader
    (HardForkBlock xs)`` (Block.hs:62-71).
    """
    if hdr.era_index != blk.era_index:
        return False
    era = era_of_index(hdr.era_index)
    if era == CardanoEra.BYRON:
        from vibe.cardano.consensus.byron.serialisation import (
            block_matches_header as byron_matches,
        )

        return byron_matches(hdr.header, blk.block)
    from vibe.cardano.consensus.shelley.block import block_matches_header as shelley_matches

    return shelley_matches(hdr.header, blk.block)
