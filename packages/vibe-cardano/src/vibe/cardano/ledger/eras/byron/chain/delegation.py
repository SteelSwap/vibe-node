"""``Cardano.Chain.Delegation``: heavyweight delegation certificates and the block's delegation payload.

Haskell (``CD`` = vendor/cardano-ledger/eras/byron/ledger/impl/src/Cardano/Chain/Delegation):
``ACertificate`` and its decoder (CD/Certificate.hs:93-103, 209-218):
``enforceSize "Delegation.Certificate" 4``, the annotated ``EpochNumber``,
the issuer and delegate ``VerificationKey``\\ s and the ``Signature``;
``APayload`` (CD/Payload.hs:36-41, 77-80): the annotated list of
certificates (indefinite at ``byronProtVer``). No signature is checked.
"""

from __future__ import annotations

from dataclasses import dataclass

from vibe.cardano.binary.decoder import decode_list, enforce_size
from vibe.cardano.binary.decoding import Decoder
from vibe.cardano.ledger.eras.byron.crypto import decode_signature, decode_verification_key

__all__ = ["ACertificate", "APayload", "decode_certificate", "decode_dlg_payload"]


@dataclass(frozen=True, slots=True)
class ACertificate:
    """``UnsafeACertificate`` (CD/Certificate.hs:93-103).

    Attributes:
        epoch: ``aEpoch``; ``epoch_bytes`` its annotation.
        issuer_vk: ``issuerVK``, the genesis key that delegates.
        delegate_vk: ``delegateVK``, the key that may sign blocks.
        signature: ``signature``.
        annotation: The certificate's bytes.
    """

    epoch: int
    epoch_bytes: bytes
    issuer_vk: bytes
    delegate_vk: bytes
    signature: bytes
    annotation: bytes


@dataclass(frozen=True, slots=True)
class APayload:
    """``UnsafeAPayload { getPayload, annotation }`` (CD/Payload.hs:36-41)."""

    certificates: tuple[ACertificate, ...]
    annotation: bytes


def decode_certificate(d: Decoder) -> ACertificate:
    """``DecCBOR (ACertificate ByteSpan)`` (CD/Certificate.hs:209-218)."""

    def body(d: Decoder) -> tuple[int, bytes, bytes, bytes, bytes]:
        enforce_size(d, "Delegation.Certificate", 4)
        epoch, epoch_bytes = d.with_slice(lambda d: d.decode_word64())
        return (
            epoch,
            epoch_bytes,
            decode_verification_key(d),
            decode_verification_key(d),
            decode_signature(d),
        )

    (epoch, epoch_bytes, issuer, delegate, sig), annotation = d.with_slice(body)
    return ACertificate(epoch, epoch_bytes, issuer, delegate, sig, annotation)


def decode_dlg_payload(d: Decoder) -> APayload:
    """``DecCBOR (APayload ByteSpan)`` (CD/Payload.hs:77-80)."""
    certs, annotation = d.with_slice(lambda d: tuple(decode_list(d, decode_certificate)))
    return APayload(certs, annotation)
