"""The Shelley-based block in consensus: contract for ``Ouroboros.Consensus.Shelley.Ledger.Block``.

Contract module (M7 rework plan §2.2, S3a row; plan module 3.0a). It holds the
consensus wrappers around a ledger block and header, and the Praos instances
that read them:

* ``ShelleyBlock`` / ``ShelleyHeader`` with their cached hash, ``getHeader``,
  ``blockMatchesHeader``, the ``HasHeader`` fields and ``headerPrevHash``
  (``Ouroboros.Consensus.Shelley.Ledger.Block``);
* ``validateView``, ``tiebreakerView`` and ``projectChainOrderConfig``
  (``Ouroboros.Consensus.Shelley.Ledger.Protocol``) and ``selectView``
  (``Ouroboros.Consensus.Block.SupportsProtocol``);
* the Praos header accessors (``protocolHeaderView``, ``pTieBreakVRFValue``)
  and the Praos ``envelopeChecks``
  (``Ouroboros.Consensus.Shelley.Protocol.Praos``), with ``EnvelopeError``
  (``Ouroboros.Consensus.Shelley.Protocol.EnvelopeChecks``).

Haskell sources (ouroboros-consensus-cardano, cardano-node 11.2.4):

* ``B`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Block.hs;
* ``LP`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Protocol.hs;
* ``LC`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Config.hs;
* ``LL`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Ledger/Ledger.hs;
* ``PP`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/Praos.hs;
* ``EC`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/EnvelopeChecks.hs;
* ``SP`` = vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/SupportsProtocol.hs.

Python representation: the Praos views and envelope checks read only the
Praos protocol header (TPraos validation, Shelley to Alonzo, is DEFER-LOW;
plan module 3.18). The block functions of 3.8c (``mkShelleyBlock``,
``getHeader``, ``blockMatchesHeader``, ``pHeaderHash``, ``pHeaderBodyHash``)
take either protocol header, as Haskell's ``ShelleyProtocolHeader proto``
does, and so do the chain-order views (``pHeaderIssuer``,
``pHeaderIssueNo``, ``pTieBreakVRFValue``, ``tiebreakerView``,
``selectView``; plan module 6.6b, ``m7.6.6b-chainsel-cardano``). ``era`` is not a type parameter: the raw block is the era's ledger
block value (``vibe.cardano.ledger.eras.block.Block``).

Types named only in annotations are imported under ``TYPE_CHECKING``:
``Header`` (the Praos protocol header, ``protocol.praos.header``),
``ChainHash``/``HeaderFields`` (``network.block``), ``ChainChecksPParams``
(``ledger.eras.shelley.api.validation``) and ``TopLevelConfig``
(``consensus.ledger.extended``).

The Praos views are implemented by plan module 3.5
(``m7.3.5-praos-chain-order``). Plan module 3.8 fills the rest; Elder split it
into three parts (2026-12-24):

* 3.8a (``m7.3.8a-header-validation``): the header accessors and the
  ``HasHeader``/``GetPrevHash``/``HasAnnTip`` fields;
* 3.8b (``m7.3.8b-envelope-checks``): ``EnvelopeError``, ``envelopeCheck``,
  the Praos ``envelopeChecks`` and the ``ValidateEnvelope`` instance's
  ``additionalEnvelopeChecks``;
* 3.8c (``m7.3.8c-block-integrity``, after the body hash of plan module 1.12a):
  ``mkShelleyBlock``, ``getHeader`` and ``blockMatchesHeader``, with the
  ``pHeaderHash`` and ``pHeaderBodyHash`` they read for both protocol
  headers, which storage 2.2/2.7 wait on (rework plan §2.3 #9).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from vibe.cardano.consensus.header_validation import BasicEnvelopeValidationDefaults
from vibe.cardano.consensus.protocol.abstract import SelectView
from vibe.cardano.consensus.protocol.praos import HeaderView, PraosConfig, PraosLedgerView
from vibe.cardano.consensus.protocol.praos_common import (
    UNRESTRICTED_VRF_TIEBREAKER,
    PraosTiebreakerView,
    RestrictedVRFTiebreaker,
    VRFTiebreakerFlavor,
)

if TYPE_CHECKING:
    from vibe.cardano.consensus.ledger.extended import TopLevelConfig
    from vibe.cardano.ledger.core.keys import VKey
    from vibe.cardano.ledger.eras.shelley.api.validation import ChainChecksPParams
    from vibe.cardano.network.block import ChainHash, HeaderFields
    from vibe.cardano.protocol.praos.header import Header

__haskell_api__ = "Ouroboros.Consensus.Shelley.Ledger.Block"

__all__ = [
    "BlockSizeTooLarge",
    "EnvelopeError",
    "EnvelopeHeaderView",
    "HeaderSizeTooLarge",
    "ObsoleteNode",
    "ShelleyBlock",
    "ShelleyHeader",
    "block_matches_header",
    "envelope_check",
    "envelope_checks",
    "get_header",
    "header_block_no",
    "header_hash",
    "header_prev_hash",
    "header_slot",
    "mk_shelley_block",
    "mk_shelley_header",
    "p_header_body_hash",
    "p_header_hash",
    "p_header_issue_no",
    "p_header_issuer",
    "p_tie_break_vrf_value",
    "protocol_header_view",
    "select_view",
    "shelley_vrf_tiebreaker_flavor",
    "tiebreaker_view",
    "validate_view",
]


# ---------------------------------------------------------------------------
# Block and header
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ShelleyBlock:
    """A ledger block with its header hash cached.

    Haskell: ``data ShelleyBlock proto era`` (B:158-161).

    Attributes:
        shelley_block_raw: ``shelleyBlockRaw``: the ledger block (``SL.Block``),
            header and body.
        shelley_block_header_hash: ``shelleyBlockHeaderHash``: Blake2b-256 of the
            header's original bytes.
    """

    shelley_block_raw: object
    shelley_block_header_hash: bytes


def mk_shelley_block(raw: object) -> ShelleyBlock:
    """Wrap a ledger block, caching ``pHeaderHash`` of its header.

    ``raw`` is a ``vibe.cardano.ledger.eras.block.Block`` (``SL.Block h era``)
    whose header is the era's protocol header: a TPraos ``BHeader`` for
    Shelley to Alonzo, a Praos ``Header`` for Babbage and Conway.

    Haskell's ``ShelleyBlock`` fields are strict (B:158-161), and so are
    ``SL.Block``'s and ``AlonzoBlockBody``'s ``abbTxs``: a Haskell block value
    exists only once the transactions' validity flags are built. For an
    Alonzo-family body whose IsValid indices are in range but not strictly
    ascending, ``alignedValidFlags`` throws there (``Seq.replicate`` of a
    negative count), so no check on that block (``blockMatchesHeader``,
    ``verifyBlockIntegrity``) ever answers. The flags are built here for the
    same reason, so that this wrapper raises where Haskell's value is bottom.

    Haskell: ``mkShelleyBlock`` (B:172-180).

    Raises:
        AlignedValidFlagsError: the IsValid indices are not strictly
            ascending (``vibe.cardano.ledger.eras.alonzo.block_body``).
    """
    from vibe.cardano.ledger.eras.alonzo.block_body import AlonzoBlockBody, aligned_valid_flags

    body = raw.block_body  # type: ignore[attr-defined]
    if isinstance(body, AlonzoBlockBody):
        aligned_valid_flags(len(body.abb_tx_bodies), body.abb_is_valid_indices)
    return ShelleyBlock(
        shelley_block_raw=raw,
        shelley_block_header_hash=p_header_hash(raw.block_header),  # type: ignore[attr-defined]
    )


def p_header_hash(raw: object) -> bytes:
    """Blake2b-256 of the protocol header's original bytes.

    ``raw`` is a Praos ``Header`` or a TPraos ``BHeader`` (annotated
    ``object``: the TPraos header module is not a contract module).

    Haskell: ``pHeaderHash`` of ``ProtocolHeaderSupportsHeader``: TPraos
    ``ShelleyHash . unHashHeader . bhHash``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/TPraos.hs:56),
    Praos ``ShelleyHash $ headerHash hdr`` (PP:49).
    """
    from vibe.cardano.protocol.tpraos.header import BHeader, bh_hash

    if isinstance(raw, BHeader):
        return bytes(bh_hash(raw))
    from vibe.cardano.protocol.praos.header import header_hash as praos_header_hash

    return bytes(praos_header_hash(raw))


def p_header_body_hash(raw: object) -> bytes:
    """The body hash the protocol header claims.

    Haskell: ``pHeaderBodyHash``: TPraos ``SL.bhash . SL.bhbody`` (TPraos.hs:58),
    Praos ``hbBodyHash body`` (PP:51).
    """
    return raw.body.body_hash  # type: ignore[attr-defined, no-any-return]


@dataclass(frozen=True, slots=True)
class ShelleyHeader(BasicEnvelopeValidationDefaults):
    """A protocol header with its hash cached (``Header (ShelleyBlock proto era)``).

    It carries the Shelley block's instances that header validation uses
    (``vibe.cardano.consensus.header_validation.ValidateEnvelope`` and
    ``BlockSupportsProtocol``): ``HasHeader``, ``GetPrevHash``, ``HasAnnTip``
    with ``TipInfo = HeaderHash`` (B:241-257) and the ``BasicEnvelopeValidation``
    defaults (``-- defaults all OK``, LL:742-744).

    Haskell: ``data instance Header (ShelleyBlock proto era) = ShelleyHeader`` (B:197-200).

    Attributes:
        shelley_header_raw: ``shelleyHeaderRaw``: the Praos protocol header.
        shelley_header_hash: ``shelleyHeaderHash``.
    """

    shelley_header_raw: Header
    shelley_header_hash: bytes

    def get_header_fields(self) -> HeaderFields:
        """Slot, block number and ``pHeaderHash`` of the raw header.

        Haskell: ``getHeaderFields`` of ``instance HasHeader (Header (ShelleyBlock proto era))`` (B:241-247).
        """
        from vibe.cardano.network.block import HeaderFields

        return HeaderFields(
            slot=header_slot(self), block_no=header_block_no(self), hash=header_hash(self)
        )

    def header_prev_hash(self) -> ChainHash:
        """Haskell: ``headerPrevHash`` of ``instance GetPrevHash (ShelleyBlock proto era)`` (B:249-253)."""
        return header_prev_hash(self)

    def get_tip_info(self) -> bytes:
        """``getTipInfo = blockHash`` (the ``HasAnnTip`` default, ``TipInfo = HeaderHash``).

        Haskell: ``instance HasAnnTip (ShelleyBlock proto era)`` (B:257).
        """
        return header_hash(self)

    @classmethod
    def other_header_envelope_error(cls) -> type[Exception]:
        """``OtherHeaderEnvelopeError (ShelleyBlock proto era) = EnvelopeCheckError proto``,
        for Praos ``EnvelopeError`` (LL:746-749).
        """
        return EnvelopeError

    def additional_envelope_checks(
        self, cfg: TopLevelConfig, ledger_view: PraosLedgerView
    ) -> None:
        """``envelopeChecks (configConsensus cfg) lv (shelleyHeaderRaw hdr)``.

        ``cfg`` is the era's ``TopLevelConfig``, whose ``protocol`` is the
        complete ``PraosConfig`` (``configConsensus``).

        Haskell: ``additionalEnvelopeChecks`` of ``instance ValidateEnvelope
        (ShelleyBlock proto era)`` (LL:746-752).

        Raises:
            EnvelopeError: from :func:`envelope_checks`.
        """
        envelope_checks(cfg.protocol, ledger_view, self.shelley_header_raw)

    @classmethod
    def block_protocol(cls) -> object:
        """``BlockProtocol (ShelleyBlock (Praos c) era) = Praos c``: the ``Praos`` instance.

        Haskell: ``instance BlockSupportsProtocol (ShelleyBlock proto era)`` (LP:29-30).
        """
        from vibe.cardano.consensus.protocol.praos import Praos

        return Praos()

    @classmethod
    def protocol_validation_err(cls) -> type[Exception]:
        """``ValidationErr (Praos c) = PraosValidationErr c``.

        Haskell: ``instance BlockSupportsProtocol (ShelleyBlock proto era)`` (LP:29-30).
        """
        from vibe.cardano.consensus.protocol.praos import PraosValidationErr

        return PraosValidationErr

    def validate_view(self, block_cfg: object) -> HeaderView:
        """``validateView _ = protocolHeaderView . shelleyHeaderRaw`` (the block config is unused).

        Haskell: ``validateView`` of ``instance BlockSupportsProtocol (ShelleyBlock proto era)`` (LP:29-30).
        """
        return validate_view(self)


def mk_shelley_header(raw: Header) -> ShelleyHeader:
    """``ShelleyHeader raw (pHeaderHash raw)``: the hash of the header's original bytes.

    Haskell: ``mkShelleyHeader`` (B:228-236).
    """
    from vibe.cardano.protocol.praos.header import header_hash as praos_header_hash

    return ShelleyHeader(shelley_header_raw=raw, shelley_header_hash=bytes(praos_header_hash(raw)))


def get_header(block: ShelleyBlock) -> ShelleyHeader:
    """The block's protocol header with the block's cached hash (not recomputed).

    For a Shelley to Alonzo block ``shelley_header_raw`` is the TPraos
    ``BHeader``: the header fields, :func:`p_header_hash` and
    :func:`block_matches_header` and the chain-order views
    (:func:`tiebreaker_view`, :func:`select_view`, plan module 6.6b) read it,
    but :func:`validate_view` and the envelope checks do not (TPraos is plan
    module 3.18).

    Haskell: ``getHeader`` of ``instance GetHeader (ShelleyBlock proto era)`` (B:211-216).
    """
    return ShelleyHeader(
        shelley_header_raw=block.shelley_block_raw.block_header,  # type: ignore[attr-defined]
        shelley_header_hash=block.shelley_block_header_hash,
    )


def block_matches_header(hdr: ShelleyHeader, block: ShelleyBlock) -> bool:
    """``SL.hashBlockBody body == pHeaderBodyHash header``.

    The body hash is the era's ``hashBlockBody`` over the body's original
    segment bytes (``hashShelleySegWits`` / ``hashAlonzoSegWits``, plan module
    1.12a); nothing is re-encoded. Only the header's claimed hash is compared:
    the body size and the header hash are not looked at.

    Haskell: ``blockMatchesHeader`` of ``instance GetHeader (ShelleyBlock proto era)``
    (B:218-223); class method at
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/Abstract.hs:162-169;
    ``hashBlockBody`` (vendor/cardano-ledger/libs/cardano-ledger-core/src/Cardano/Ledger/Core.hs:665).
    """
    from vibe.cardano.ledger.eras.block import hash_block_body

    body = block.shelley_block_raw.block_body  # type: ignore[attr-defined]
    return hash_block_body(body) == p_header_body_hash(hdr.shelley_header_raw)


def header_hash(hdr: ShelleyHeader) -> bytes:
    """``pHeaderHash . shelleyHeaderRaw``: Blake2b-256 of the raw header's original bytes.

    Haskell: ``headerFieldHash`` of ``instance HasHeader (Header (ShelleyBlock proto era))`` (B:241-247).
    """
    from vibe.cardano.protocol.praos.header import header_hash as praos_header_hash

    return bytes(praos_header_hash(hdr.shelley_header_raw))


def header_slot(hdr: ShelleyHeader) -> int:
    """``pHeaderSlot``: ``hbSlotNo``.

    Haskell: ``headerFieldSlot`` of ``instance HasHeader (Header (ShelleyBlock proto era))`` (B:241-247).
    """
    return hdr.shelley_header_raw.body.slot_no  # type: ignore[no-any-return]


def header_block_no(hdr: ShelleyHeader) -> int:
    """``pHeaderBlock``: ``hbBlockNo``.

    Haskell: ``headerFieldBlockNo`` of ``instance HasHeader (Header (ShelleyBlock proto era))`` (B:241-247).
    """
    return hdr.shelley_header_raw.body.block_no  # type: ignore[no-any-return]


def header_prev_hash(hdr: ShelleyHeader) -> ChainHash:
    """``fromShelleyPrevHash . pHeaderPrevHash``: ``GenesisHash``, or ``BlockHash`` of ``hbPrev``.

    Haskell: ``headerPrevHash`` of ``instance GetPrevHash (ShelleyBlock proto era)`` (B:249-253);
    ``fromShelleyPrevHash`` (B:268-271).
    """
    from vibe.cardano.network.block import GENESIS_HASH, BlockHash

    prev = hdr.shelley_header_raw.body.prev_hash
    return GENESIS_HASH if prev is None else BlockHash(prev)


# ---------------------------------------------------------------------------
# Praos views of the header
# ---------------------------------------------------------------------------


def protocol_header_view(raw: Header) -> HeaderView:
    """Haskell: ``protocolHeaderView`` of ``instance ProtocolHeaderSupportsProtocol (Praos c)`` (PP:123-133)."""
    raw_header = raw.memo.raw_type
    body = raw_header.body
    return HeaderView(
        hv_prev_hash=body.prev_hash,
        hv_vk=body.issuer_vk,
        hv_vrf_vk=body.vrf_vk,
        hv_vrf_res=body.vrf_res,
        hv_ocert=body.ocert,
        hv_slot_no=body.slot_no,
        hv_signed=body,
        hv_signature=raw_header.sig,
    )


def p_header_issuer(raw: object) -> VKey:
    """The issuer's cold verification key of a Praos ``Header`` or a TPraos ``BHeader``.

    Haskell: ``pHeaderIssuer`` of ``ProtocolHeaderSupportsProtocol``: Praos
    ``hbVk . headerBody`` (PP:134), TPraos ``SL.bheaderVk . SL.bhbody``
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Protocol/TPraos.hs:131).
    Both bodies call the field ``issuer_vk``.
    """
    return raw.body.issuer_vk  # type: ignore[attr-defined, no-any-return]


def p_header_issue_no(raw: object) -> int:
    """The operational certificate's issue number (``ocertN``) of either protocol header.

    Haskell: ``pHeaderIssueNo``: Praos ``ocertN . hbOCert . headerBody``
    (PP:135), TPraos ``SL.ocertN . SL.bheaderOCert . SL.bhbody`` (TPraos.hs:132).
    """
    return raw.body.ocert.n  # type: ignore[attr-defined, no-any-return]


def p_tie_break_vrf_value(raw: object) -> bytes:
    """The VRF output that breaks ties: Praos's single ``hbVrfRes``, TPraos's *leader* VRF.

    For a TPraos ``BHeader`` (Shelley to Alonzo) it is
    ``certifiedOutput . bheaderL . bhbody``, the leader value (``BHBody.leader``),
    not the nonce VRF ``bheaderEta``; Haskell notes that this was not an
    intentional choice (the comment on ``pTieBreakVRFValue``, TPraos.hs:133-139). For a
    Praos ``Header`` its ``pTieBreakVRFValue`` is ``certifiedOutput . hbVrfRes`` (PP:137-142).

    Haskell: ``pTieBreakVRFValue`` (TPraos.hs:139, PP:142).
    """
    from vibe.cardano.protocol.tpraos.header import BHeader

    if isinstance(raw, BHeader):
        return raw.body.leader.output
    return raw.memo.raw_type.body.vrf_res.output  # type: ignore[attr-defined, no-any-return]


def validate_view(hdr: ShelleyHeader) -> HeaderView:
    """Haskell: ``validateView`` of ``instance BlockSupportsProtocol (ShelleyBlock proto era)`` (LP:29-30)."""
    return protocol_header_view(hdr.shelley_header_raw)


def tiebreaker_view(hdr: ShelleyHeader) -> PraosTiebreakerView:
    """Slot, issuer, opcert issue number and tiebreak VRF of the header, for either protocol.

    ``ptvSlotNo = blockSlot hdr``, ``ptvIssuer = pHeaderIssuer``,
    ``ptvIssueNo = pHeaderIssueNo``, ``ptvTieBreakVRF = pTieBreakVRFValue``:
    for a Praos header (Babbage, Conway) ``hbVk``, ``ocertN . hbOCert`` and
    ``hbVrfRes`` (PP:134-142); for a TPraos ``BHeader`` (Shelley to Alonzo)
    ``bheaderVk``, ``ocertN . bheaderOCert`` and the leader VRF ``bheaderL``
    (``ProtocolHeaderSupportsProtocol (TPraos c)``, TPraos.hs:127-139). Every Shelley-based era has ``TiebreakerView =
    PraosTiebreakerView`` (``HasPraosTiebreakerView``), which is what lets the
    hard fork combinator compare them across eras.

    Haskell: ``tiebreakerView`` of ``instance BlockSupportsProtocol (ShelleyBlock proto era)`` (LP:32-41).
    """
    raw = hdr.shelley_header_raw
    return PraosTiebreakerView(
        ptv_slot_no=header_slot(hdr),
        ptv_issuer=p_header_issuer(raw),
        ptv_issue_no=p_header_issue_no(raw),
        ptv_tie_break_vrf=p_tie_break_vrf_value(raw),
    )


def select_view(hdr: ShelleyHeader) -> SelectView[PraosTiebreakerView]:
    """``SelectView (blockNo hdr) (tiebreakerView hdr)``, for either protocol header.

    Haskell: ``selectView`` (SP:53-62).
    """
    return SelectView(sv_block_no=header_block_no(hdr), sv_tiebreaker_view=tiebreaker_view(hdr))


def shelley_vrf_tiebreaker_flavor(is_before_conway: bool) -> VRFTiebreakerFlavor:
    """``UnrestrictedVRFTiebreaker`` before Conway, ``RestrictedVRFTiebreaker 5`` from Conway.

    Haskell: ``projectChainOrderConfig = shelleyVRFTiebreakerFlavor`` (LP:43);
    ``shelleyVRFTiebreakerFlavor`` (LC:86-93). ``is_before_conway`` is
    ``isBeforeConway (Proxy @era)``: the era's lowest protocol version is
    below Conway's
    (vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/shelley/Ouroboros/Consensus/Shelley/Eras.hs:150-152).
    """
    if is_before_conway:
        return UNRESTRICTED_VRF_TIEBREAKER
    return RestrictedVRFTiebreaker(max_dist=5)


# ---------------------------------------------------------------------------
# Envelope checks
# ---------------------------------------------------------------------------


class EnvelopeError(Exception):
    """A Praos envelope failure (``OtherHeaderEnvelopeError`` of a Shelley block).

    Haskell: ``data EnvelopeError`` (EC:19-63). One subclass per constructor.
    """


@dataclass(eq=True)
class ObsoleteNode(EnvelopeError):
    """The **ledger's** major protocol version exceeds ``MaxMajorProtVer``.

    Haskell: constructor ``ObsoleteNode Version Version`` (EC:20-60).
    """

    ledger_major_version: int
    max_major_prot_ver: int


@dataclass(eq=True)
class HeaderSizeTooLarge(EnvelopeError):
    """Haskell: constructor ``HeaderSizeTooLarge Int Word16`` (EC:61)."""

    header_size: int
    max_header_size: int


@dataclass(eq=True)
class BlockSizeTooLarge(EnvelopeError):
    """The body size declared in the header exceeds ``maxBlockBodySize``.

    Haskell: constructor ``BlockSizeTooLarge Word32 Word32`` (EC:62).
    """

    body_size: int
    max_body_size: int


@dataclass(frozen=True, slots=True)
class EnvelopeHeaderView:
    """Haskell: ``data EnvelopeHeaderView`` (EC:67-72)."""

    ehv_prot_ver: int
    ehv_header_size: int
    ehv_body_size: int


def envelope_check(max_pv: int, ccd: ChainChecksPParams, view: EnvelopeHeaderView) -> None:
    """Protocol version, then header size, then body size; raises :class:`EnvelopeError`.

    The shared check of Praos and TPraos. ``max_pv`` is the node's
    ``MaxMajorProtVer`` (a major version); only ``ccMaxBHSize`` and
    ``ccMaxBBSize`` of ``ccd`` are read.

    Haskell: ``envelopeCheck`` (EC:77-91).

    Raises:
        ObsoleteNode: ``ehvProtVer > maxpv``.
        HeaderSizeTooLarge: ``ehvHeaderSize > ccMaxBHSize``.
        BlockSizeTooLarge: ``ehvBodySize > ccMaxBBSize``.
    """
    if not view.ehv_prot_ver <= max_pv:
        raise ObsoleteNode(view.ehv_prot_ver, max_pv)
    if not view.ehv_header_size <= ccd.cc_max_b_h_size:
        raise HeaderSizeTooLarge(view.ehv_header_size, ccd.cc_max_b_h_size)
    if not view.ehv_body_size <= ccd.cc_max_b_b_size:
        raise BlockSizeTooLarge(view.ehv_body_size, ccd.cc_max_b_b_size)


def envelope_checks(cfg: PraosConfig, ledger_view: PraosLedgerView, raw: Header) -> None:
    """``envelopeCheck`` with the ledger view's protocol-version major and size limits.

    The protocol version compared with ``praosMaxMajorPV`` is the **ledger
    view's** (``plvProtocolVersion``), not the header's ``hbProtVer``: a
    header announcing a higher version than the node supports is accepted
    while the ledger itself is still within it. The header size is the length
    of the header's original bytes (``headerSize = originalBytesSize``); the
    body size is the one the header claims (``hbBodySize``).

    Haskell: ``envelopeChecks`` of ``instance ProtocolHeaderSupportsEnvelope (Praos c)``
    (PP:58-75); wired as ``additionalEnvelopeChecks`` (LL:747-752).

    Raises:
        EnvelopeError: from :func:`envelope_check`.
    """
    from vibe.cardano.ledger.eras.shelley.api.validation import ChainChecksPParams
    from vibe.cardano.protocol.praos.header import header_size

    max_pv = int(cfg.praos_params.praos_max_major_pv.get_max_major_prot_ver)
    pv = ledger_view.plv_protocol_version
    ccd = ChainChecksPParams(
        cc_max_b_h_size=ledger_view.plv_max_header_size,
        cc_max_b_b_size=ledger_view.plv_max_body_size,
        cc_protocol_version=pv,
    )
    envelope_check(
        max_pv,
        ccd,
        EnvelopeHeaderView(
            ehv_prot_ver=int(pv.major),
            ehv_header_size=header_size(raw),
            ehv_body_size=raw.body.body_size,
        ),
    )
