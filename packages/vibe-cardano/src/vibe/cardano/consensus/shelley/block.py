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

Python representation: only the Praos protocol header is modelled (TPraos
headers, Shelley to Alonzo, are DEFER-LOW; plan module 3.18). ``era`` is not a
type parameter: the raw block is the era's ledger block value.

Forward references (contracts not on this PR's base; named in annotations only,
never imported until the branch is rebased onto them): ``Header`` (the Praos protocol header, m7.1.0
``protocol.praos.header``); ``ChainHash`` (m7.7.0 ``network.block``);
``ChainChecksPParams`` (m7.4.0a ``ledger.eras.shelley.api.validation``).

The Praos views are implemented by plan module 3.5
(``m7.3.5-praos-chain-order``); plan module 3.8
(``m7.3.8-header-envelope``) fills the block/header wrappers, envelope checks and
``blockMatchesHeader`` (rework plan §2.3 #9 gives 3.8 ``block_matches_header``,
which storage 2.2/2.7 wait on).
"""

# ruff: noqa: F821

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.consensus.header_validation import BasicEnvelopeValidationDefaults
from vibe.cardano.consensus.protocol.abstract import SelectView
from vibe.cardano.consensus.protocol.praos import HeaderView, PraosConfig, PraosLedgerView
from vibe.cardano.consensus.protocol.praos_common import (
    UNRESTRICTED_VRF_TIEBREAKER,
    PraosTiebreakerView,
    RestrictedVRFTiebreaker,
    VRFTiebreakerFlavor,
)

__haskell_api__ = "Ouroboros.Consensus.Shelley.Ledger.Block"

_ENVELOPE = "m7.3.8-header-envelope"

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
    """Haskell: ``mkShelleyBlock`` (B:172-180)."""
    raise NotImplementedError(_ENVELOPE)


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

    def additional_envelope_checks(self, cfg: object, ledger_view: object) -> None:
        """``envelopeChecks (configConsensus cfg) lv (shelleyHeaderRaw hdr)``: plan module 3.8b.

        Haskell: ``additionalEnvelopeChecks`` of ``instance ValidateEnvelope
        (ShelleyBlock proto era)`` (LL:746-752).
        """
        raise NotImplementedError(_ENVELOPE)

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
    """Haskell: ``getHeader`` of ``instance GetHeader (ShelleyBlock proto era)`` (B:211-216)."""
    raise NotImplementedError(_ENVELOPE)


def block_matches_header(hdr: ShelleyHeader, block: ShelleyBlock) -> bool:
    """``SL.hashBlockBody body == pHeaderBodyHash header``.

    Haskell: ``blockMatchesHeader`` of ``instance GetHeader (ShelleyBlock proto era)``
    (B:218-223); class method at
    vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Block/Abstract.hs:162-169.
    """
    raise NotImplementedError(_ENVELOPE)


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


def p_tie_break_vrf_value(raw: Header) -> bytes:
    """The unified VRF output of the header (``certifiedOutput . hbVrfRes``).

    Haskell: ``pTieBreakVRFValue`` (PP:137-142).
    """
    return raw.memo.raw_type.body.vrf_res.output


def validate_view(hdr: ShelleyHeader) -> HeaderView:
    """Haskell: ``validateView`` of ``instance BlockSupportsProtocol (ShelleyBlock proto era)`` (LP:29-30)."""
    return protocol_header_view(hdr.shelley_header_raw)


def tiebreaker_view(hdr: ShelleyHeader) -> PraosTiebreakerView:
    """Slot, issuer, opcert issue number and tiebreak VRF of the header.

    ``ptvSlotNo = blockSlot hdr`` (``hbSlotNo``), ``ptvIssuer = pHeaderIssuer``
    (``hbVk``, PP:134), ``ptvIssueNo = pHeaderIssueNo`` (``ocertN . hbOCert``,
    PP:135), ``ptvTieBreakVRF = pTieBreakVRFValue`` (PP:142).

    Haskell: ``tiebreakerView`` of ``instance BlockSupportsProtocol (ShelleyBlock proto era)`` (LP:32-41).
    """
    raw = hdr.shelley_header_raw
    body = raw.memo.raw_type.body
    return PraosTiebreakerView(
        ptv_slot_no=body.slot_no,
        ptv_issuer=body.issuer_vk,
        ptv_issue_no=body.ocert.n,
        ptv_tie_break_vrf=p_tie_break_vrf_value(raw),
    )


def select_view(hdr: ShelleyHeader) -> SelectView[PraosTiebreakerView]:
    """``SelectView (blockNo hdr) (tiebreakerView hdr)``.

    Haskell: ``selectView`` (SP:53-62).
    """
    return SelectView(
        sv_block_no=hdr.shelley_header_raw.memo.raw_type.body.block_no,
        sv_tiebreaker_view=tiebreaker_view(hdr),
    )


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

    Haskell: ``envelopeCheck`` (EC:77-91).
    """
    raise NotImplementedError(_ENVELOPE)


def envelope_checks(cfg: PraosConfig, ledger_view: PraosLedgerView, raw: Header) -> None:
    """``envelopeCheck`` with the ledger view's protocol-version major and size limits.

    Haskell: ``envelopeChecks`` of ``instance ProtocolHeaderSupportsEnvelope (Praos c)``
    (PP:58-75); wired as ``additionalEnvelopeChecks`` (LL:747-752).
    """
    raise NotImplementedError(_ENVELOPE)
