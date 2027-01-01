"""The Byron block and header as consensus sees them, and their codecs.

``ByronBlock`` and ``Header ByronBlock`` wrap the annotated ledger block or
header (:mod:`vibe.cardano.ledger.eras.byron.chain.block`) with the slot
and hash consensus caches. The codecs are Byron's ``SerialiseDisk`` /
``SerialiseNodeToNode`` instances: the block on disk ``[0|1, block]``
(``decCBORABlockOrBoundary``), the header with its nested context
(``[[0|1, block size], tag24(header)]``), and the binary block info.

Byron decoding needs the epoch size (an EBB's slot and a main block's flat
slot are computed from it), which Haskell takes from ``CodecConfig
ByronBlock`` (:class:`ByronCodecConfig`). :func:`register_byron_codecs`
installs the decoders for a config in the HFC's strict codecs
(``vibe.cardano.serialization.cardano_block``), where ``CardanoCodecConfig``
holds Haskell's Byron entry. Nothing checks a signature, a witness or the
body against the header's proof: Haskell's decoders do not either
(:func:`block_matches_header` does, and
:mod:`vibe.cardano.consensus.byron.integrity` checks the signature).

Haskell (``BB`` = vendor/ouroboros-consensus/ouroboros-consensus-cardano/src/byron/Ouroboros/Consensus/Byron/Ledger/Block.hs,
``BL`` = .../Byron/Ledger/Serialisation.hs, ``BC`` = .../Byron/Ledger/Config.hs,
``BS`` = .../Byron/Node/Serialisation.hs, ``SD`` =
vendor/ouroboros-consensus/ouroboros-consensus/src/ouroboros-consensus/Ouroboros/Consensus/Storage/Serialisation.hs,
``NB`` = vendor/ouroboros-network/ouroboros-network/api/lib/Ouroboros/Network/Block.hs):

* ``CodecConfig ByronBlock = ByronCodecConfig { getByronEpochSlots }``
  (BC:72-75), ``mkByronCodecConfig`` (BC:77-81: ``configEpochSlots``, i.e.
  ``10 * k``);
* ``ByronBlock`` (BB:99-104), ``mkByronBlock`` (BB:117-124), ``mkByronHash``
  (BB:72-73); ``Header ByronBlock`` (BB:141-152), ``getHeader`` (BB:154-174,
  the size hint adds 7 + 2 bytes), ``headerIsEBB`` (BB:183-189),
  ``getHeaderFields`` (BB:232-238), ``headerPrevHash``/``fromByronPrevHash``
  (BB:240-246), ``mkUnsizedHeader``/``mkRegularUnsizedHeader``/
  ``mkBoundaryUnsizedHeader`` (BB:284-318); ``blockMatchesHeader``
  (BB:180-181, ``CC.abobMatchesBody``; m7.3.8d);
* ``unnest``/``nest`` (BL:112-124); ``encodeByronBlock`` (BL:172-185),
  ``decodeByronBlock`` (BL:190-198), ``decodeByronRegularBlock``
  (BL:209-220), ``decodeByronBoundaryBlock`` (BL:231-242), the header
  codecs (BL:248-270), ``byronBinaryBlockInfo`` (BL:280-291);
* ``ReconstructNestedCtxt`` (BS:206-214), ``EncodeDiskDepIx``/``EncodeDiskDep``
  (BS:216-242), ``DecodeDiskDepIx``/``DecodeDiskDep`` (BS:244-276), the N2N
  block and header instances (BS:84-106);
* ``encodeDepPair``/``decodeDepPair`` and the ``GenDepPair`` disk codec
  (SD:182-211); ``fromSerialised`` (NB:477-486).

Created by m7.2.13a (byron-block-decode); the node's call site (reading the
epoch slots from the Byron genesis) is part b.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from vibe.cardano.binary.decoder import decode_full, enforce_size
from vibe.cardano.binary.decoding import (
    MIN_VERSION,
    Decoder,
    DecoderError,
    DecoderErrorLeftover,
    DecoderErrorUnknownTag,
)
from vibe.cardano.consensus.header_validation import TipInfoIsEBB
from vibe.cardano.ledger.eras.byron.binary import BYRON_PROT_VER
from vibe.cardano.ledger.eras.byron.chain.block.block import (
    ABlock,
    ABlockOrBoundary,
    ABlockOrBoundaryHdr,
    ABoundaryBlock,
    abob_hdr_chain_difficulty,
    abob_hdr_hash,
    abob_hdr_prev_hash,
    abob_hdr_slot_no,
    boundary_block_slot,
    decode_a_block,
    decode_a_block_or_boundary,
    decode_a_boundary_block,
)
from vibe.cardano.ledger.eras.byron.chain.block.header import (
    ABoundaryHeader,
    AHeader,
    decode_a_boundary_header,
    decode_a_header,
)
from vibe.cardano.ledger.eras.byron.chain.block.validation import abob_matches_body
from vibe.cardano.network.block import GENESIS_HASH, BlockHash, ChainHash, HeaderFields

__all__ = [
    "BYRON_BLOCK_SIZE_HINT_OVERHEAD",
    "BYRON_HEADER_OFFSET",
    "ByronBlock",
    "ByronCodecConfig",
    "ByronHeader",
    "block_matches_header",
    "byron_binary_block_info",
    "decode_byron_block",
    "decode_byron_boundary_block",
    "decode_byron_boundary_header",
    "decode_byron_n2n_block",
    "decode_byron_n2n_header",
    "decode_byron_regular_block",
    "decode_byron_regular_header",
    "decode_disk_dep",
    "decode_disk_dep_ix",
    "decode_gen_dep_pair",
    "encode_byron_block",
    "encode_byron_header",
    "encode_byron_n2n_block",
    "encode_byron_n2n_header",
    "encode_disk_dep_ix",
    "encode_gen_dep_pair",
    "get_header",
    "mk_byron_block",
    "register_byron_codecs",
]

BYRON_BLOCK_SIZE_HINT_OVERHEAD = 7 + 2
"""``overhead = 7 {- CBOR-in-CBOR -} + 2 {- EBB tag -}`` (BB:174)."""

BYRON_HEADER_OFFSET = 1 + 1 + 1
"""``byronBinaryBlockInfo``'s ``headerOffset``: the envelope list, the tag,
the block's list head (BL:283-287)."""


@dataclass(frozen=True, slots=True)
class ByronCodecConfig:
    """``ByronCodecConfig { getByronEpochSlots }`` (BC:72-75).

    Attributes:
        epoch_slots: Slots per epoch, ``10 * k`` of the Byron genesis
            (``configEpochSlots``; ``kEpochSlots``,
            cardano-ledger eras/byron/ledger/impl/src/Cardano/Chain/ProtocolConstants.hs:44-45).
    """

    epoch_slots: int

    def __post_init__(self) -> None:
        if not 0 < self.epoch_slots < 1 << 64:
            raise ValueError(f"epoch slots {self.epoch_slots} is not a positive Word64")


# ---------------------------------------------------------------------------
# Block and header
# ---------------------------------------------------------------------------


def _prev_hash(hdr: ABlockOrBoundaryHdr) -> ChainHash:
    # fromByronPrevHash . abobHdrPrevHash (BB:240-246)
    h = abob_hdr_prev_hash(hdr)
    return GENESIS_HASH if h is None else BlockHash(h)


@dataclass(frozen=True, slots=True)
class ByronHeader:
    """``Header ByronBlock`` (BB:141-152).

    Attributes:
        raw: ``byronHeaderRaw``, the annotated main or boundary header.
        slot_no: ``byronHeaderSlotNo``.
        hash: ``byronHeaderHash``, the wrapped header hash.
        block_size_hint: ``byronHeaderBlockSizeHint``, only used by block fetch.
    """

    raw: ABlockOrBoundaryHdr
    slot_no: int
    hash: bytes
    block_size_hint: int

    @property
    def is_ebb(self) -> bool:
        """``byronHeaderIsEBB`` (BB:252-257)."""
        return isinstance(self.raw, ABoundaryHeader)

    def header_is_ebb(self) -> int | None:
        """``headerIsEBB``: the EBB's epoch, ``None`` for a main header (BB:183-189)."""
        return self.raw.epoch if isinstance(self.raw, ABoundaryHeader) else None

    @property
    def annotation(self) -> bytes:
        """The header's own bytes (what ``encodeDiskDep`` writes, BS:233-242)."""
        return self.raw.annotation

    def get_header_fields(self) -> HeaderFields:
        """``getHeaderFields`` (BB:232-238): the block number is the chain difficulty."""
        return HeaderFields(self.slot_no, abob_hdr_chain_difficulty(self.raw), self.hash)

    def prev_hash(self) -> ChainHash:
        """``headerPrevHash`` (BB:240-246)."""
        return _prev_hash(self.raw)

    def get_tip_info(self) -> TipInfoIsEBB:
        """``getTipInfo b = TipInfoIsEBB (blockHash b) (byronHeaderIsEBB b)``.

        Haskell: ``HasAnnTip ByronBlock`` (ouroboros-consensus-cardano
        ``src/byron/Ouroboros/Consensus/Byron/Ledger/HeaderValidation.hs:29-32``).
        A Byron header that reaches ``validateEnvelope`` after a tip of another
        era then gets the hard fork block's ``succ`` checks and the wrong-era
        check, as Haskell's does.
        """
        return TipInfoIsEBB(self.hash, self.is_ebb)


@dataclass(frozen=True, slots=True)
class ByronBlock:
    """``ByronBlock`` (BB:99-104).

    Attributes:
        raw: ``byronBlockRaw``, the annotated main or boundary block.
        slot_no: ``byronBlockSlotNo``.
        hash: ``byronBlockHash``, the hash of the block's header.
    """

    raw: ABlockOrBoundary
    slot_no: int
    hash: bytes

    @property
    def is_ebb(self) -> bool:
        return isinstance(self.raw, ABoundaryBlock)

    @property
    def annotation(self) -> bytes:
        """The block's bytes (``blockAnnotation``/``boundaryAnnotation``)."""
        return self.raw.annotation

    def get_header_fields(self) -> HeaderFields:
        """``getHeaderFields = getBlockHeaderFields``: those of :func:`get_header`."""
        return HeaderFields(self.slot_no, abob_hdr_chain_difficulty(self.raw.header), self.hash)

    def prev_hash(self) -> ChainHash:
        return _prev_hash(self.raw.header)


def mk_byron_block(epoch_slots: int, blk: ABlockOrBoundary) -> ByronBlock:
    """``mkByronBlock`` (BB:117-124)."""
    hdr = blk.header
    return ByronBlock(blk, abob_hdr_slot_no(epoch_slots, hdr), abob_hdr_hash(hdr))


def get_header(blk: ByronBlock) -> ByronHeader:
    """``getHeader`` (BB:154-174): the size hint is the block's length plus
    :data:`BYRON_BLOCK_SIZE_HINT_OVERHEAD`.
    """
    return ByronHeader(
        blk.raw.header,
        blk.slot_no,
        blk.hash,
        len(blk.raw.annotation) + BYRON_BLOCK_SIZE_HINT_OVERHEAD,
    )


def block_matches_header(hdr: ByronHeader, blk: ByronBlock) -> bool:
    """``blockMatchesHeader hdr blk = CC.abobMatchesBody (byronHeaderRaw hdr) (byronBlockRaw blk)``
    (BB:180-181): the body against the main header's proof; an EBB header with
    an EBB is ``True`` and a mixed pair ``False``
    (:func:`~vibe.cardano.ledger.eras.byron.chain.block.validation.abob_matches_body`).
    """
    return abob_matches_body(hdr.raw, blk.raw)


def _regular_header(hdr: AHeader, size: int) -> ByronHeader:
    # mkRegularByronHeader = joinSizeHint . mkRegularUnsizedHeader (BB:207-211, 296-305)
    return ByronHeader(hdr, hdr.slot, abob_hdr_hash(hdr), size)


def _boundary_header(slot_no: int, hdr: ABoundaryHeader, size: int) -> ByronHeader:
    # mkBoundaryByronHeader = joinSizeHint . mkBoundaryUnsizedHeader (BB:213-218, 308-318)
    return ByronHeader(hdr, slot_no, abob_hdr_hash(hdr), size)


# ---------------------------------------------------------------------------
# Block codecs
# ---------------------------------------------------------------------------


def _at_byron_prot_ver(d: Decoder, f: Any) -> Any:
    """``toPlainDecoder Nothing byronProtVer`` (BL:190-242): run ``f`` at version 1."""
    enforce = getattr(d, "enforce_decoder_version", None)
    if enforce is None:
        raise TypeError("the Byron codecs need a VersionedDecoder (decode_full)")
    return enforce(BYRON_PROT_VER, f)


def decode_byron_block(cfg: ByronCodecConfig, d: Decoder) -> ByronBlock:
    """``decodeByronBlock`` (BL:190-198): ``[0|1, block]`` (``decCBORABlockOrBoundary``)."""
    es = cfg.epoch_slots
    return mk_byron_block(es, _at_byron_prot_ver(d, lambda d: decode_a_block_or_boundary(d, es)))


def decode_byron_regular_block(cfg: ByronCodecConfig, d: Decoder) -> ByronBlock:
    """``decodeByronRegularBlock`` (BL:209-220): the main block after the HFC's tag 1."""
    es = cfg.epoch_slots
    blk: ABlock = _at_byron_prot_ver(d, lambda d: decode_a_block(d, es))
    return mk_byron_block(es, blk)


def decode_byron_boundary_block(cfg: ByronCodecConfig, d: Decoder) -> ByronBlock:
    """``decodeByronBoundaryBlock`` (BL:231-242): the EBB after the HFC's tag 0."""
    blk: ABoundaryBlock = _at_byron_prot_ver(d, decode_a_boundary_block)
    return mk_byron_block(cfg.epoch_slots, blk)


def _encoder():  # type: ignore[no-untyped-def]
    from vibe.cardano.binary.encoder import Encoder

    return Encoder(MIN_VERSION)


def encode_byron_block(blk: ByronBlock) -> bytes:
    """``encodeByronBlock`` (BL:172-185): ``[0|1, annotation]``, the bytes as read."""
    e = _encoder()
    e.encode_list_len(2)
    e.encode_word(0 if blk.is_ebb else 1)
    e.encode_pre_encoded(blk.annotation)
    return e.result()


def byron_binary_block_info(blk: ByronBlock) -> tuple[int, int]:
    """``byronBinaryBlockInfo`` (BL:280-291): ``(3, len(header annotation))``.

    The slice is the header's annotation, not a serialised header (which
    has the nested context around it).
    """
    return BYRON_HEADER_OFFSET, len(blk.raw.header.annotation)


def _serialised(raw: bytes) -> bytes:
    # instance Serialise (Serialised a): tag 24, bytes (NB:495-499)
    e = _encoder()
    e.encode_tag(24)
    e.encode_bytes(raw)
    return e.result()


def _decode_serialised(d: Decoder) -> bytes:
    # decode of Serialised a (NB:501-504)
    from vibe.cardano.serialization.cardano_block import decode_serialised

    return decode_serialised(d)


def _from_serialised(d: Decoder, dec: Any, payload: bytes) -> Any:
    """``fromSerialised`` (NB:477-486): ``dec`` over all of ``payload``; a
    failure, or bytes left, fails ``d`` with the inner reason.
    """
    try:
        return decode_full(MIN_VERSION, "Serialised", dec, payload)
    except DecoderErrorLeftover as e:
        reason, inner = "trailing bytes in CBOR-in-CBOR", e
    except DecoderError as e:
        reason, inner = getattr(e, "message", str(e)), e
    try:
        d.fail(reason)
    except DecoderError as outer:
        raise outer from inner


def encode_byron_n2n_block(blk: ByronBlock) -> bytes:
    """``encodeNodeToNode = wrapCBORinCBOR encodeByronBlock`` (BS:84-86); also N2C (BS:162-164)."""
    return _serialised(encode_byron_block(blk))


def decode_byron_n2n_block(cfg: ByronCodecConfig, d: Decoder) -> ByronBlock:
    """``unwrapCBORinCBOR (decodeByronBlock epochSlots)`` (BS:84-89); also N2C (BS:162-167)."""
    return _from_serialised(d, lambda inner: decode_byron_block(cfg, inner), _decode_serialised(d))


# ---------------------------------------------------------------------------
# Header codecs: the nested context and the dependent pair
# ---------------------------------------------------------------------------


def decode_byron_regular_header(cfg: ByronCodecConfig, d: Decoder) -> AHeader:
    """``decodeByronRegularHeader`` (BL:252-258): ``decCBORAHeader epochSlots`` at version 1."""
    es = cfg.epoch_slots
    hdr: AHeader = _at_byron_prot_ver(d, lambda d: decode_a_header(d, es))
    return hdr


def decode_byron_boundary_header(d: Decoder) -> ABoundaryHeader:
    """``decodeByronBoundaryHeader`` (BL:267-270): ``decCBORABoundaryHeader`` at version 1."""
    hdr: ABoundaryHeader = _at_byron_prot_ver(d, decode_a_boundary_header)
    return hdr


def encode_byron_header(hdr: ByronHeader) -> bytes:
    """``encodeDiskDep``: the header's annotation (BS:233-242, BL:248-249, 263-264)."""
    return hdr.annotation


def encode_disk_dep_ix(is_ebb: bool, block_size: int) -> bytes:
    """``encodeDiskDepIx``: ``[word8 0|1, word32 size]`` (BS:216-231)."""
    e = _encoder()
    e.encode_list_len(2)
    e.encode_word8(0 if is_ebb else 1)
    e.encode_word32(block_size)
    return e.result()


def decode_disk_dep_ix(d: Decoder) -> tuple[bool, int]:
    """``decodeDiskDepIx`` (BS:244-254): ``(is_ebb, block_size)``.

    ``enforceSize "decodeDiskDepIx ByronBlock" 2``, a ``Word8`` 0 or 1 (else
    ``DecoderErrorUnknownTag "decodeDiskDepIx ByronBlock"``), a ``Word32``.
    """
    enforce_size(d, "decodeDiskDepIx ByronBlock", 2)
    t = d.decode_word8()
    if t > 1:
        raise DecoderErrorUnknownTag("decodeDiskDepIx ByronBlock", t)
    return t == 0, d.decode_word32()


def decode_disk_dep(
    cfg: ByronCodecConfig, is_ebb: bool, block_size: int, d: Decoder
) -> ByronHeader:
    """``nest`` of ``decodeDiskDep ccfg ctxt`` (BS:255-276, BL:120-124).

    A regular header is ``decodeByronRegularHeader``; a boundary header is
    ``decodeByronBoundaryHeader`` with the slot ``boundaryBlockSlot
    epochSlots (boundaryEpoch hdr)``. The size hint is the context's block size.
    """
    if is_ebb:
        bhdr = decode_byron_boundary_header(d)
        return _boundary_header(boundary_block_slot(cfg.epoch_slots, bhdr.epoch), bhdr, block_size)
    return _regular_header(decode_byron_regular_header(cfg, d), block_size)


def encode_gen_dep_pair(is_ebb: bool, block_size: int, raw: bytes) -> bytes:
    """``encodeDisk`` of ``GenDepPair Serialised (NestedCtxt Header ByronBlock)``
    (SD:198-204): ``[[0|1, block size], tag24(raw)]``; the Byron
    ``SerialisedHeader`` at ``ByronNodeToNodeVersion2`` (BS:113-127).
    """
    e = _encoder()
    e.encode_list_len(2)
    e.encode_pre_encoded(encode_disk_dep_ix(is_ebb, block_size))
    e.encode_pre_encoded(_serialised(raw))
    return e.result()


def decode_gen_dep_pair(d: Decoder) -> tuple[bool, int, bytes]:
    """``decodeDisk`` of the ``GenDepPair`` (SD:206-211): ``(is_ebb, block_size,
    raw)``, the header bytes not decoded; the Byron ``SerialisedHeader`` at
    ``ByronNodeToNodeVersion2`` (BS:129-140).
    """
    enforce_size(d, "DecodeDisk GenDepPair", 2)
    is_ebb, size = decode_disk_dep_ix(d)
    return is_ebb, size, _decode_serialised(d)


def encode_byron_n2n_header(hdr: ByronHeader) -> bytes:
    """``ByronNodeToNodeVersion2 -> encodeDisk ccfg . unnest`` (BS:90-96, BL:112-118):
    the ``GenDepPair`` of the size hint and the header annotation.
    """
    return encode_gen_dep_pair(hdr.is_ebb, hdr.block_size_hint, hdr.annotation)


def decode_byron_n2n_header(cfg: ByronCodecConfig, d: Decoder) -> ByronHeader:
    """``ByronNodeToNodeVersion2 -> nest <$> decodeDisk ccfg`` (BS:98-106).

    :func:`decode_gen_dep_pair`, then ``decodeDepPair``'s ``fromSerialised``
    of :func:`decode_disk_dep` (SD:190-196).
    """
    is_ebb, size, payload = decode_gen_dep_pair(d)
    return _from_serialised(d, lambda inner: decode_disk_dep(cfg, is_ebb, size, inner), payload)


# ---------------------------------------------------------------------------
# The HFC's strict codecs
# ---------------------------------------------------------------------------


def register_byron_codecs(cfg: ByronCodecConfig) -> None:
    """Install Byron's block (disk tags 0 and 1) and header decoders for ``cfg``.

    The HFC dispatch runs them where Haskell's ``decodeDiskHfcBlock`` runs
    ``decodeByronBoundaryBlock``/``decodeByronRegularBlock epochSlots``
    (Cardano/Node.hs:181-207) and where the N2N header decoder runs
    ``decodeDiskDep ccfg`` inside ``fromSerialised``. Haskell takes the
    epoch slots from the Byron entry of ``CardanoCodecConfig``; here the
    caller passes the config once per process (a second registration is a
    ``ValueError`` from ``cardano_block``).
    """
    from vibe.cardano.consensus.hardfork.cardano.eras import (
        BLOCK_TAG_BYRON_EBB,
        BLOCK_TAG_BYRON_MAIN,
        CardanoEra,
    )
    from vibe.cardano.serialization import cardano_block as cb

    def header(d: Decoder, ctxt: cb.NestedCtxt) -> ByronHeader:
        assert ctxt.byron is not None
        return decode_disk_dep(cfg, ctxt.byron.is_ebb, ctxt.byron.block_size, d)

    cb.register_block_decoder(BLOCK_TAG_BYRON_EBB, lambda d: decode_byron_boundary_block(cfg, d))
    cb.register_block_decoder(BLOCK_TAG_BYRON_MAIN, lambda d: decode_byron_regular_block(cfg, d))
    cb.register_header_decoder(int(CardanoEra.BYRON), header)
