"""``Cardano.Chain.Update``: the block's update payload (a proposal and votes).

Decoders only, at ``byronProtVer``; no signature is checked. Haskell
(``CP`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Update):

* ``APayload`` (CP/Payload.hs:47-53, 93-98): ``enforceSize "Update.Payload" 2``,
  ``Maybe AProposal`` (``decodeMaybe``: exact length 0 or 1 below version 2)
  and ``[AVote]`` (indefinite);
* ``AProposal`` (CP/Proposal.hs:79-86, 157-172): ``enforceSize "Proposal" 7``:
  the annotated body's four fields and ``dropEmptyAttributes`` inline (no
  size check of their own), the issuer key and the signature;
* ``ProtocolVersion`` (CP/ProtocolVersion.hs:28-33, 64-67): ``[Word16, Word16, Word8]``;
* ``SoftwareVersion`` (CP/SoftwareVersion.hs:40-46, 73-76): ``[ApplicationName, Word32]``;
  ``ApplicationName`` and ``SystemTag`` are ``Text`` with no decode-time check
  (CP/ApplicationName.hs:61-62, CP/SystemTag.hs:64-65);
* ``ProtocolParametersUpdate`` (CP/ProtocolParametersUpdate.hs:35-50, 135-152):
  fourteen ``Maybe`` fields; ``SoftforkRule`` (CP/SoftforkRule.hs:41-48, 77-80);
* ``InstallerHash`` (CP/InstallerHash.hs:30-32, 58-65): ``[bytes, Hash Raw, bytes, bytes]``;
* ``AVote`` (CP/Vote.hs:87-95, 199-209): ``enforceSize "Vote" 4``, the voter
  key, the annotated ``UpId`` (``Hash Proposal``, CP/Proposal.hs:76), a
  ``Bool`` that is dropped, the signature.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from vibe.cardano.binary.decoder import decode_list, decode_map, decode_maybe, enforce_size
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.eras.byron.binary import drop_bytes
from vibe.cardano.ledger.eras.byron.chain.common import (
    TxSizeLinear,
    decode_lovelace_portion,
    decode_tx_fee_policy,
    drop_empty_attributes,
)
from vibe.cardano.ledger.eras.byron.crypto import (
    decode_hash,
    decode_signature,
    decode_verification_key,
)

__all__ = [
    "APayload",
    "AProposal",
    "AVote",
    "ProposalBody",
    "ProtocolParametersUpdate",
    "ProtocolVersion",
    "SoftforkRule",
    "SoftwareVersion",
    "decode_installer_hash",
    "decode_proposal",
    "decode_protocol_parameters_update",
    "decode_protocol_version",
    "decode_softfork_rule",
    "decode_software_version",
    "decode_update_payload",
    "decode_vote",
]


@dataclass(frozen=True, slots=True)
class ProtocolVersion:
    """``ProtocolVersion { pvMajor :: Word16, pvMinor :: Word16, pvAlt :: Word8 }``."""

    major: int
    minor: int
    alt: int


@dataclass(frozen=True, slots=True)
class SoftwareVersion:
    """``SoftwareVersion { svAppName :: ApplicationName, svNumber :: Word32 }``."""

    app_name: str
    number: int


@dataclass(frozen=True, slots=True)
class SoftforkRule:
    """``SoftforkRule { srInitThd, srMinThd, srThdDecrement }`` (``LovelacePortion``\\ s)."""

    init_thd: int
    min_thd: int
    thd_decrement: int


@dataclass(frozen=True, slots=True)
class ProtocolParametersUpdate:
    """``ProtocolParametersUpdate``: every field ``None`` when not updated."""

    script_version: int | None
    slot_duration: int | None
    max_block_size: int | None
    max_header_size: int | None
    max_tx_size: int | None
    max_proposal_size: int | None
    mpc_thd: int | None
    heavy_del_thd: int | None
    update_vote_thd: int | None
    update_proposal_thd: int | None
    update_proposal_ttl: int | None
    softfork_rule: SoftforkRule | None
    tx_fee_policy: TxSizeLinear | None
    unlock_stake_epoch: int | None


@dataclass(frozen=True, slots=True)
class ProposalBody:
    """``ProposalBody`` (CP/Proposal.hs:212-218); ``metadata`` maps a system tag to its installer hash."""

    protocol_version: ProtocolVersion
    protocol_parameters_update: ProtocolParametersUpdate
    software_version: SoftwareVersion
    metadata: Mapping[str, bytes]


@dataclass(frozen=True, slots=True)
class AProposal:
    """``AProposal { aBody, issuer, signature, annotation }``; ``body_bytes`` is ``aBody``'s annotation."""

    body: ProposalBody
    body_bytes: bytes
    issuer: bytes
    signature: bytes
    annotation: bytes


@dataclass(frozen=True, slots=True)
class AVote:
    """``UnsafeVote { voterVK, aProposalId, signature, annotation }``."""

    voter_vk: bytes
    proposal_id: bytes
    proposal_id_bytes: bytes
    signature: bytes
    annotation: bytes


@dataclass(frozen=True, slots=True)
class APayload:
    """``APayload { payloadProposal, payloadVotes, payloadAnnotation }``."""

    proposal: AProposal | None
    votes: tuple[AVote, ...]
    annotation: bytes


def decode_protocol_version(d: Decoder) -> ProtocolVersion:
    """``DecCBOR ProtocolVersion`` (CP/ProtocolVersion.hs:64-67)."""
    enforce_size(d, "ProtocolVersion", 3)
    return ProtocolVersion(d.decode_word16(), d.decode_word16(), d.decode_word8())


def decode_software_version(d: Decoder) -> SoftwareVersion:
    """``DecCBOR SoftwareVersion`` (CP/SoftwareVersion.hs:73-76)."""
    enforce_size(d, "SoftwareVersion", 2)
    return SoftwareVersion(d.decode_string(), d.decode_word32())


def decode_softfork_rule(d: Decoder) -> SoftforkRule:
    """``DecCBOR SoftforkRule`` (CP/SoftforkRule.hs:77-80)."""
    enforce_size(d, "SoftforkRule", 3)
    return SoftforkRule(
        decode_lovelace_portion(d), decode_lovelace_portion(d), decode_lovelace_portion(d)
    )


def decode_protocol_parameters_update(d: Decoder) -> ProtocolParametersUpdate:
    """``DecCBOR ProtocolParametersUpdate`` (CP/ProtocolParametersUpdate.hs:135-152).

    Field types (:35-50): ``Word16``, five ``Natural``, four ``LovelacePortion``,
    ``SlotNumber`` (``Word64``), ``SoftforkRule``, ``TxFeePolicy``,
    ``EpochNumber`` (``Word64``), each under ``decodeMaybe``.
    """
    enforce_size(d, "ProtocolParametersUpdate", 14)

    def natural(d: Decoder) -> int:
        return d.decode_natural()

    return ProtocolParametersUpdate(
        decode_maybe(d, lambda d: d.decode_word16()),
        decode_maybe(d, natural),
        decode_maybe(d, natural),
        decode_maybe(d, natural),
        decode_maybe(d, natural),
        decode_maybe(d, natural),
        decode_maybe(d, decode_lovelace_portion),
        decode_maybe(d, decode_lovelace_portion),
        decode_maybe(d, decode_lovelace_portion),
        decode_maybe(d, decode_lovelace_portion),
        decode_maybe(d, lambda d: d.decode_word64()),
        decode_maybe(d, decode_softfork_rule),
        decode_maybe(d, decode_tx_fee_policy),
        decode_maybe(d, lambda d: d.decode_word64()),
    )


def decode_installer_hash(d: Decoder) -> bytes:
    """``DecCBOR InstallerHash`` (CP/InstallerHash.hs:58-65): the second of four items."""
    enforce_size(d, "InstallerHash", 4)
    drop_bytes(d)
    h = decode_hash(d)
    drop_bytes(d)
    drop_bytes(d)
    return h


def decode_proposal(d: Decoder) -> AProposal:
    """``DecCBOR (AProposal ByteSpan)`` (CP/Proposal.hs:157-172)."""

    def proposal_body(d: Decoder) -> ProposalBody:
        pv = decode_protocol_version(d)
        ppu = decode_protocol_parameters_update(d)
        sv = decode_software_version(d)
        metadata = decode_map(d, lambda d: d.decode_string(), decode_installer_hash)
        drop_empty_attributes(d)
        return ProposalBody(pv, ppu, sv, metadata)

    def body(d: Decoder) -> tuple[ProposalBody, bytes, bytes, bytes]:
        enforce_size(d, "Proposal", 7)
        pb, pb_bytes = d.with_slice(proposal_body)
        return pb, pb_bytes, decode_verification_key(d), decode_signature(d)

    (pb, pb_bytes, vk, sig), annotation = d.with_slice(body)
    return AProposal(pb, pb_bytes, vk, sig, annotation)


def decode_vote(d: Decoder) -> AVote:
    """``DecCBOR (AVote ByteSpan)`` (CP/Vote.hs:199-209)."""

    def body(d: Decoder) -> tuple[bytes, bytes, bytes, bytes]:
        enforce_size(d, "Vote", 4)
        voter = decode_verification_key(d)
        upid, upid_bytes = d.with_slice(decode_hash)
        d.decode_bool()  # Drop the decision; it is in the signature.
        return voter, upid, upid_bytes, decode_signature(d)

    (voter, upid, upid_bytes, sig), annotation = d.with_slice(body)
    return AVote(voter, upid, upid_bytes, sig, annotation)


def decode_update_payload(d: Decoder) -> APayload:
    """``DecCBOR (APayload ByteSpan)`` (CP/Payload.hs:93-98)."""

    def body(d: Decoder) -> tuple[AProposal | None, tuple[AVote, ...]]:
        enforce_size(d, "Update.Payload", 2)
        proposal = decode_maybe(d, decode_proposal)
        return proposal, tuple(decode_list(d, decode_vote))

    (proposal, votes), annotation = d.with_slice(body)
    return APayload(proposal, votes, annotation)
