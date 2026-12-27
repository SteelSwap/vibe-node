"""``Cardano.Chain.Block.Header``: Byron main and boundary headers and their hashes.

Haskell (``H`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Block/Header.hs):

* ``AHeader`` (H:149-172) and ``decCBORAHeader`` (H:351-390): an annotated
  ``[protocol magic, prev hash, proof, consensus data, extra data]``;
  ``ConsensusData`` is ``[EpochAndSlotCount, genesis key, difficulty,
  block signature]``, the slot turned into a ``SlotNumber`` with the epoch
  slots (``toSlotNumber``); the extra data is ``decCBORBlockVersions``
  (H:392-395): ``[ProtocolVersion, SoftwareVersion, empty attributes, bytes]``,
  annotated as ``headerExtraAnnotation``;
* ``ABlockSignature`` (H:648-652, 691-700): ``[2, [Certificate, Signature]]``;
  tags 0 and 1 were older signature kinds and fail;
* ``wrapHeaderBytes``/``headerHashAnnotated`` (H:489-500): a main header's
  hash is Blake2b-256 of ``0x82 0x01`` (``encodeListLen 2 <> encCBOR (1 ::
  Word8)``) followed by the header's own bytes;
* ``ABoundaryHeader`` (H:506-512) and ``decCBORABoundaryHeader`` (H:613-626):
  ``[Int32 magic (dropped), prev hash, body proof (dropped), boundary
  consensus data, extra data]``; the previous hash is the genesis hash
  (``Left``) when the epoch is 0 or the extra data carries the genesis tag;
* ``boundaryHeaderHashAnnotated``/``wrapBoundaryBytes`` (H:539-540, 633-634):
  Blake2b-256 of ``0x82 0x00`` followed by the boundary header's bytes;
* ``recoverSignedBytes`` (H:707-720): the bytes the block signature signs,
  ``0x85`` (``encodeListLen 5``) and the annotations of the previous hash,
  the proof, the slot, the difficulty and the extra data. The protocol
  magic, the genesis key and the block signature are not among them.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace

from vibe.cardano.binary.decoder import enforce_size
from vibe.cardano.binary.decoding import Decoder, DecoderErrorUnknownTag
from vibe.cardano.ledger.eras.byron.binary import drop_bytes, drop_int32
from vibe.cardano.ledger.eras.byron.chain.block.boundary import (
    decode_boundary_consensus_data,
    drop_boundary_extra_header_data_retain_genesis_tag,
)
from vibe.cardano.ledger.eras.byron.chain.block.proof import Proof, decode_proof
from vibe.cardano.ledger.eras.byron.chain.common import (
    decode_chain_difficulty,
    drop_empty_attributes,
)
from vibe.cardano.ledger.eras.byron.chain.delegation import ACertificate, decode_certificate
from vibe.cardano.ledger.eras.byron.chain.slotting import (
    EpochAndSlotCount,
    decode_epoch_and_slot_count,
    to_slot_number,
)
from vibe.cardano.ledger.eras.byron.chain.update import (
    ProtocolVersion,
    SoftwareVersion,
    decode_protocol_version,
    decode_software_version,
)
from vibe.cardano.ledger.eras.byron.crypto import (
    decode_hash,
    decode_protocol_magic_id,
    decode_signature,
    decode_verification_key,
)

__all__ = [
    "ABlockSignature",
    "ABoundaryHeader",
    "AHeader",
    "boundary_header_hash_annotated",
    "decode_a_boundary_header",
    "decode_a_header",
    "decode_block_signature",
    "decode_block_versions",
    "header_hash_annotated",
    "recover_signed_bytes",
    "wrap_boundary_bytes",
    "wrap_header_bytes",
]


@dataclass(frozen=True, slots=True)
class ABlockSignature:
    """``ABlockSignature { delegationCertificate, signature }`` (H:648-652)."""

    delegation_certificate: ACertificate
    signature: bytes


@dataclass(frozen=True, slots=True)
class AHeader:
    """``AHeader`` with ``ByteString`` annotations (H:149-172).

    The ``*_bytes`` fields are the ``Annotated`` spans Haskell keeps (used to
    rebuild the signed bytes, ``recoverSignedBytes``, H:707-720).

    Attributes:
        protocol_magic_id: ``aHeaderProtocolMagicId``.
        prev_hash: ``aHeaderPrevHash``.
        slot: ``aHeaderSlot``, a flat ``SlotNumber``; ``epoch_and_slot`` is
            the encoded value it came from.
        difficulty: ``aHeaderDifficulty`` (the block number).
        protocol_version: ``headerProtocolVersion``.
        software_version: ``headerSoftwareVersion``.
        proof: ``aHeaderProof``.
        genesis_key: ``headerGenesisKey``.
        signature: ``headerSignature``.
        annotation: ``headerAnnotation``, the header's bytes.
        extra_annotation: ``headerExtraAnnotation``, the extra data's bytes.
    """

    protocol_magic_id: int
    protocol_magic_id_bytes: bytes
    prev_hash: bytes
    prev_hash_bytes: bytes
    slot: int
    epoch_and_slot: EpochAndSlotCount
    slot_bytes: bytes
    difficulty: int
    difficulty_bytes: bytes
    protocol_version: ProtocolVersion
    software_version: SoftwareVersion
    proof: Proof
    proof_bytes: bytes
    genesis_key: bytes
    signature: ABlockSignature
    annotation: bytes
    extra_annotation: bytes


@dataclass(frozen=True, slots=True)
class ABoundaryHeader:
    """``UnsafeABoundaryHeader`` with a ``ByteString`` annotation (H:506-512).

    Attributes:
        prev_hash: The bytes of ``boundaryPrevHash``, a ``GenesisHash`` when
            ``prev_is_genesis`` (``Left``), else a ``HeaderHash`` (``Right``).
        epoch: ``boundaryEpoch``.
        difficulty: ``boundaryDifficulty``.
        annotation: ``boundaryHeaderAnnotation``.
    """

    prev_hash: bytes
    prev_is_genesis: bool
    epoch: int
    difficulty: int
    annotation: bytes


def decode_block_signature(d: Decoder) -> ABlockSignature:
    """``DecCBOR (ABlockSignature ByteSpan)`` (H:691-700)."""
    enforce_size(d, "BlockSignature", 2)
    tag = d.decode_word8()
    if tag != 2:
        raise DecoderErrorUnknownTag("BlockSignature", tag)
    enforce_size(d, "BlockSignature", 2)
    cert = decode_certificate(d)
    return ABlockSignature(cert, decode_signature(d))


def decode_block_versions(d: Decoder) -> tuple[ProtocolVersion, SoftwareVersion]:
    """``decCBORBlockVersions`` (H:392-395)."""
    enforce_size(d, "BlockVersions", 4)
    pv = decode_protocol_version(d)
    sv = decode_software_version(d)
    drop_empty_attributes(d)
    drop_bytes(d)
    return pv, sv


def decode_a_header(d: Decoder, epoch_slots: int) -> AHeader:
    """``decCBORAHeader epochSlots`` (H:351-390)."""

    def body(d: Decoder) -> AHeader:
        enforce_size(d, "Header", 5)
        pm, pm_bytes = d.with_slice(decode_protocol_magic_id)
        prev, prev_bytes = d.with_slice(decode_hash)
        proof, proof_bytes = d.with_slice(decode_proof)
        enforce_size(d, "ConsensusData", 4)
        eas, slot_bytes = d.with_slice(decode_epoch_and_slot_count)
        genesis_key = decode_verification_key(d)
        difficulty, difficulty_bytes = d.with_slice(decode_chain_difficulty)
        sig = decode_block_signature(d)
        (pv, sv), extra = d.with_slice(decode_block_versions)
        return AHeader(
            pm,
            pm_bytes,
            prev,
            prev_bytes,
            to_slot_number(epoch_slots, eas),
            eas,
            slot_bytes,
            difficulty,
            difficulty_bytes,
            pv,
            sv,
            proof,
            proof_bytes,
            genesis_key,
            sig,
            b"",  # the header annotation, set once the whole header is read
            extra,
        )

    hdr, annotation = d.with_slice(body)
    return replace(hdr, annotation=annotation)


def decode_a_boundary_header(d: Decoder) -> ABoundaryHeader:
    """``decCBORABoundaryHeader`` (H:613-626)."""

    def body(d: Decoder) -> tuple[bytes, bool, int, int]:
        enforce_size(d, "BoundaryHeader", 5)
        drop_int32(d)
        hh = decode_hash(d)
        drop_bytes(d)  # BoundaryBodyProof
        epoch, difficulty = decode_boundary_consensus_data(d)
        is_gen = drop_boundary_extra_header_data_retain_genesis_tag(d)
        return hh, epoch == 0 or is_gen, epoch, difficulty

    (hh, is_genesis, epoch, difficulty), annotation = d.with_slice(body)
    return ABoundaryHeader(hh, is_genesis, epoch, difficulty, annotation)


def wrap_header_bytes(header_bytes: bytes) -> bytes:
    """``wrapHeaderBytes = mappend "\\130\\SOH"`` (H:489-490)."""
    return b"\x82\x01" + header_bytes


def wrap_boundary_bytes(header_bytes: bytes) -> bytes:
    """``wrapBoundaryBytes = mappend "\\130\\NUL"`` (H:633-634)."""
    return b"\x82\x00" + header_bytes


def header_hash_annotated(hdr: AHeader) -> bytes:
    """``headerHashAnnotated = hashDecoded . fmap wrapHeaderBytes`` (H:499-500)."""
    return hashlib.blake2b(wrap_header_bytes(hdr.annotation), digest_size=32).digest()


def boundary_header_hash_annotated(hdr: ABoundaryHeader) -> bytes:
    """``boundaryHeaderHashAnnotated = coerce . hashDecoded . fmap wrapBoundaryBytes`` (H:539-540)."""
    return hashlib.blake2b(wrap_boundary_bytes(hdr.annotation), digest_size=32).digest()


def recover_signed_bytes(hdr: AHeader) -> bytes:
    """``annotation (recoverSignedBytes es hdr)`` (H:707-720): what the block signature signs.

    ``"\\133"`` (``0x85``, the value of ``encodeListLen 5``, hard coded
    because the signed bytes included it as an implementation artifact),
    then ``aHeaderPrevHash``, ``aHeaderProof``, ``aHeaderSlot`` and
    ``aHeaderDifficulty``'s annotations and ``headerExtraAnnotation``. The
    epoch slots Haskell takes only build the unused ``ToSign`` value.
    """
    return b"".join(
        (
            b"\x85",
            hdr.prev_hash_bytes,
            hdr.proof_bytes,
            hdr.slot_bytes,
            hdr.difficulty_bytes,
            hdr.extra_annotation,
        )
    )
