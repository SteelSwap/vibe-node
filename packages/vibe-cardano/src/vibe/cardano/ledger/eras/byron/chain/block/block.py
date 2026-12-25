"""``Cardano.Chain.Block.Block``: annotated Byron main blocks and epoch boundary blocks.

Haskell (``B`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Block/Block.hs):

* ``ABlock`` (B:174-179) and ``decCBORABlock`` (B:326-334): an annotated
  ``[header, body, extra body data]``; the deprecated ``ExtraBodyData`` must
  be ``[{}]`` (``enforceSize "ExtraBodyData" 1 >> dropEmptyAttributes``);
* ``ABoundaryBody`` (B:434-437) and ``decCBORABoundaryBody`` (B:446-451):
  the body and extra body data are checked, dropped and kept as one
  annotation;
* ``ABoundaryBlock`` (B:463-471) and ``decCBORABoundaryBlock`` (B:483-498):
  an annotated ``[boundary header, body, extra body data]`` with its length;
* ``ABlockOrBoundary`` (B:377-380) and ``decCBORABlockOrBoundary`` (B:413-419):
  ``[0, boundary block]`` or ``[1, block]``, any other tag
  ``DecoderErrorUnknownTag "Block"``;
* the ``ABlockOrBoundaryHdr`` accessors (B:597-624): ``abobHdrFromBlock``,
  ``abobHdrSlotNo`` (``boundaryBlockSlot``, B:533-539, for an EBB),
  ``abobHdrChainDifficulty``, ``abobHdrHash``, ``abobHdrPrevHash``.

Every decoder takes the epoch slots (``EpochSlots``) where Haskell does;
none of them checks a signature or the body against the header proof.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoder import enforce_size
from vibe.cardano.binary.decoding import Decoder, DecoderErrorUnknownTag
from vibe.cardano.ledger.eras.byron.chain.block.body import ABody, decode_body
from vibe.cardano.ledger.eras.byron.chain.block.boundary import (
    drop_boundary_body,
    drop_boundary_extra_body_data,
)
from vibe.cardano.ledger.eras.byron.chain.block.header import (
    ABoundaryHeader,
    AHeader,
    boundary_header_hash_annotated,
    decode_a_boundary_header,
    decode_a_header,
    header_hash_annotated,
)
from vibe.cardano.ledger.eras.byron.chain.common import drop_empty_attributes
from vibe.cardano.ledger.eras.byron.chain.slotting import flatten_epoch_number

__all__ = [
    "ABlock",
    "ABlockOrBoundary",
    "ABlockOrBoundaryHdr",
    "ABoundaryBlock",
    "ABoundaryBody",
    "abob_hdr_chain_difficulty",
    "abob_hdr_from_block",
    "abob_hdr_hash",
    "abob_hdr_prev_hash",
    "abob_hdr_slot_no",
    "boundary_block_slot",
    "decode_a_block",
    "decode_a_block_or_boundary",
    "decode_a_boundary_block",
    "decode_a_boundary_body",
]


@dataclass(frozen=True, slots=True)
class ABlock:
    """``ABlock { blockHeader, blockBody, blockAnnotation }`` (B:174-179)."""

    header: AHeader
    body: ABody
    annotation: bytes


@dataclass(frozen=True, slots=True)
class ABoundaryBody:
    """``ABoundaryBody { boundaryBodyAnnotation }`` (B:434-437): the bytes of the
    dropped body and extra body data.
    """

    annotation: bytes


@dataclass(frozen=True, slots=True)
class ABoundaryBlock:
    """``ABoundaryBlock`` (B:463-471).

    Attributes:
        length: ``boundaryBlockLength``, the size of the block's bytes.
        header: ``boundaryHeader``.
        body: ``boundaryBody``.
        annotation: ``boundaryAnnotation``, the block's bytes.
    """

    length: int
    header: ABoundaryHeader
    body: ABoundaryBody
    annotation: bytes


ABlockOrBoundary = ABlock | ABoundaryBlock
"""``ABlockOrBoundary`` (B:377-380): ``ABOBBlock`` or ``ABOBBoundary``."""

ABlockOrBoundaryHdr = AHeader | ABoundaryHeader
"""``ABlockOrBoundaryHdr`` (B:545-548): ``ABOBBlockHdr`` or ``ABOBBoundaryHdr``."""


def decode_a_block(d: Decoder, epoch_slots: int) -> ABlock:
    """``decCBORABlock epochSlots`` (B:326-334)."""

    def body(d: Decoder) -> tuple[AHeader, ABody]:
        enforce_size(d, "Block", 3)
        header = decode_a_header(d, epoch_slots)
        block_body = decode_body(d)
        # Drop the deprecated ExtraBodyData
        enforce_size(d, "ExtraBodyData", 1)
        drop_empty_attributes(d)
        return header, block_body

    (header, block_body), annotation = d.with_slice(body)
    return ABlock(header, block_body, annotation)


def decode_a_boundary_body(d: Decoder) -> ABoundaryBody:
    """``decCBORABoundaryBody`` (B:446-451)."""

    def body(d: Decoder) -> None:
        drop_boundary_body(d)
        drop_boundary_extra_body_data(d)

    _, annotation = d.with_slice(body)
    return ABoundaryBody(annotation)


def decode_a_boundary_block(d: Decoder) -> ABoundaryBlock:
    """``decCBORABoundaryBlock`` (B:483-498)."""

    def body(d: Decoder) -> tuple[ABoundaryHeader, ABoundaryBody]:
        enforce_size(d, "BoundaryBlock", 3)
        hdr = decode_a_boundary_header(d)  # 1 item (list of 5)
        bod = decode_a_boundary_body(d)  # 2 items (body and extra body data)
        return hdr, bod

    (hdr, bod), annotation = d.with_slice(body)
    return ABoundaryBlock(len(annotation), hdr, bod, annotation)


def decode_a_block_or_boundary(d: Decoder, epoch_slots: int) -> ABlockOrBoundary:
    """``decCBORABlockOrBoundary epochSlots`` (B:413-419)."""
    enforce_size(d, "Block", 2)
    tag = d.decode_word()
    if tag == 0:
        return decode_a_boundary_block(d)
    if tag == 1:
        return decode_a_block(d, epoch_slots)
    raise DecoderErrorUnknownTag("Block", tag)


def boundary_block_slot(epoch_slots: int, epoch: int) -> int:
    """``boundaryBlockSlot (EpochSlots es) epoch = SlotNumber (es * epoch)`` (B:533-539)."""
    return flatten_epoch_number(epoch_slots, epoch)


def abob_hdr_from_block(blk: ABlockOrBoundary) -> ABlockOrBoundaryHdr:
    """``abobHdrFromBlock`` (B:597-599)."""
    return blk.header


def abob_hdr_slot_no(epoch_slots: int, hdr: ABlockOrBoundaryHdr) -> int:
    """``abobHdrSlotNo`` (B:604-608)."""
    if isinstance(hdr, AHeader):
        return hdr.slot
    return boundary_block_slot(epoch_slots, hdr.epoch)


def abob_hdr_chain_difficulty(hdr: ABlockOrBoundaryHdr) -> int:
    """``abobHdrChainDifficulty`` (B:610-614)."""
    return hdr.difficulty


def abob_hdr_hash(hdr: ABlockOrBoundaryHdr) -> bytes:
    """``abobHdrHash`` (B:616-618)."""
    if isinstance(hdr, AHeader):
        return header_hash_annotated(hdr)
    return boundary_header_hash_annotated(hdr)


def abob_hdr_prev_hash(hdr: ABlockOrBoundaryHdr) -> bytes | None:
    """``abobHdrPrevHash`` (B:620-624): ``None`` for an EBB whose previous hash is
    the genesis hash (``Left``).
    """
    if isinstance(hdr, AHeader):
        return hdr.prev_hash
    return None if hdr.prev_is_genesis else hdr.prev_hash
